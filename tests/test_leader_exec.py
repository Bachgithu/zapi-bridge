"""Signals executed on the leader's account, the public stats log and the testnet lock."""
import contextlib
import copy
import io
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from test_leader_copy import Case, FakeVenue, FakeWS, Hel, fill, lead_cfg
from test_managed_trades import FOLLOWER, FUT, OPEN, ORG, OWNER, STRAT, cfg, code, copy_cfg

import zapi_bridge
from bridge import ed25519
from bridge import public_stats as PS
from bridge import stats as S
from bridge import testnet as TN
from bridge import trade_router as R
from bridge import watch_feeds as F
from bridge.app import App
from bridge.copy_trade import FollowerCopyRunner
from bridge.hifas import HifasSource
from bridge.leader import LeaderHub, executes_locally
from bridge.leader_runtime import open_hub
from bridge.leader_watch import LeaderWatcher
from bridge.security import validate_config
from bridge.signals import SignalGate, rotate_key, sign
from bridge.trade_sim import SimTradeAdapter, SimVenue
from bridge.transport import TransportError

REAL = "binance_futures@https://fapi.binance.com"
TEST = "binance_futures@https://testnet.binancefuture.com"
CLOSE = {"action": "close", "symbol": "BTCUSDT", "close_pct": 100}


def exec_cfg(**c):
    out = lead_cfg(**c)
    out["leader"]["strategies"][STRAT].pop("execute_on_leader")
    return out


class Base(Case):
    def hub(self, kind="binance_futures", env=None, **c):
        self.c = exec_cfg(**c)
        validate_config(self.c)
        self.lv = SimVenue(kind, equity=20000)
        if env:
            self.lv.env_id = lambda: env
        self.h = LeaderHub(self.c, self.ledger(self.c), self.hel, {FUT: self.lv}, self.clock)
        return self.h

    def sent(self):
        return [r[0] for r in self.h.db.execute("SELECT status FROM leader_queue ORDER BY id")]

    def later(self, s=6):
        self.now += s
        return self.h.flush()


class ExecTests(Base):
    def test_default_on_and_lifecycle(self):
        h, f = self.hub(), self.follower()
        r = h.submit(STRAT, OPEN, "tradingview")
        self.assertTrue(r["execute_on_leader"])
        self.assertEqual(self.lv.position("BTCUSDT"), 0)  # the HTTP answer never waits for the exchange
        h.flush()
        self.assertEqual(self.lv.position("BTCUSDT"), Decimal("0.2"))
        self.assertEqual(len(self.lv.open_orders("BTCUSDT", "stop")), 1)
        self.assertEqual(f.sync_strategy(STRAT)["quantity"], "0.1")
        h.submit(STRAT, {"action": "move_stop", "symbol": "BTCUSDT", "stop_loss": 99000})
        h.submit(STRAT, {**CLOSE, "close_pct": 50})
        h.flush()
        self.assertEqual(self.lv.position("BTCUSDT"), Decimal("0.1"))
        h.submit(STRAT, CLOSE)
        h.flush()
        f.sync_strategy(STRAT)
        self.assertEqual((self.lv.position("BTCUSDT"), f.v.position("BTCUSDT")), (0, 0))
        self.assertEqual(self.sent(), ["sent"] * 4)

    def test_opt_out_and_config(self):
        c = exec_cfg()
        self.assertTrue(executes_locally(c, STRAT))
        c["leader"]["strategies"][STRAT]["execute_on_leader"] = False
        self.assertFalse(executes_locally(c, STRAT))
        c["leader"]["strategies"][STRAT] = {"signals": ["api"]}
        validate_config(c)
        self.assertFalse(executes_locally(c, STRAT))
        c["leader"]["strategies"][STRAT]["execute_on_leader"] = True
        self.assertEqual(code(validate_config, c), "blocked_allowlist")

    def test_exact_quantity_and_symbol_map(self):
        h = self.hub(symbol_map={"BTCUSDT": "XBTUSD"})
        h.submit(STRAT, {"symbol": "XBTUSD", "side": "BUY", "stop_loss": 98000, "quantity": "0.123"})
        h.flush()
        self.assertEqual(self.lv.position("BTCUSDT"), Decimal("0.123"))
        self.assertEqual(self.events()[0]["symbol"], "XBTUSD")

    def test_failed_entry_is_not_published(self):
        h = self.hub()
        self.lv.fail.add("stop")
        h.submit(STRAT, OPEN)
        h.submit(STRAT, {"action": "move_stop", "symbol": "BTCUSDT", "stop_loss": 99000})
        out = h.flush()
        self.assertIn("leader_entry_not_published", [e["decision"] for e in out])
        self.assertIsNone(self.hel.read(STRAT))
        self.assertEqual(self.sent(), ["dropped", "dropped"])
        self.assertEqual(h.status()[STRAT]["trades_today"], 0)

    def test_no_stop_default(self):
        ev = {"symbol": "BTCUSDT", "side": "BUY", "equity_pct": 10}
        self.assertEqual(code(self.hub().submit, STRAT, ev), "blocked_stop_loss_required")
        h = self.hub(publish_without_stop=True)
        h.submit(STRAT, ev)
        h.flush()
        self.assertEqual(self.lv.position("BTCUSDT"), Decimal("0.02"))

    def test_exchange_exit_reaches_followers_and_stats(self):
        h, f = self.hub(env=REAL, stats_key="servicio_stats", daily_max_loss_pct=1.5), self.follower()
        self.lv.move("BTCUSDT", 100100)
        h.submit(STRAT, OPEN)
        h.flush()
        f.sync_strategy(STRAT)
        e = h.chain(STRAT).entries()[0]
        self.assertEqual((e["entry"], e["source"]), ("100100", "exchange"))
        self.lv.move("BTCUSDT", 98000)
        self.later()
        self.assertEqual([x["action"] for x in self.events()], ["open", "close", "halt"])
        f.sync_strategy(STRAT)
        self.assertEqual(f.v.position("BTCUSDT"), 0)
        self.assertEqual(h.chain(STRAT).entries()[1]["exit"], "98000")

    def test_limit_entry_recorded_on_fill(self):
        h, f = self.hub(env=REAL, stats_key="servicio_stats"), self.follower(stats_key="servicio_stats")
        h.submit(STRAT, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "price": 99000, "stop_loss": 97000, "risk_pct": 1})
        h.flush()
        f.sync_strategy(STRAT)
        self.assertEqual(h.chain(STRAT).entries(), [])
        self.now += 900
        self.lv.move("BTCUSDT", 99000)
        self.later()
        e = h.chain(STRAT).entries()[0]
        self.assertEqual((e["entry"], e["at"]), ("99000", int(self.now)))
        self.assertTrue(S.verify_bundle(h.chain(STRAT).bundle(), seen={e["trade_id"]: e["signaled_at"]})["valid"])

    def test_cancel_after_fill_keeps_trade(self):
        h = self.hub()
        h.submit(STRAT, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "price": 99000, "stop_loss": 97000, "risk_pct": 1})
        h.flush()
        self.lv.move("BTCUSDT", 99000)
        h.submit(STRAT, {"action": "cancel_entry", "symbol": "BTCUSDT"})
        h.flush()
        self.assertEqual(self.sent(), ["sent", "dropped"])
        self.assertEqual(h.status()[STRAT]["open"], ["BTCUSDT"])

    def test_outage_retry_and_close_still_published(self):
        h = self.hub()
        h.submit(STRAT, OPEN)
        h.flush()
        good = self.lv.price

        def down(s):
            raise TransportError(503)
        self.lv.status_ok, self.lv.status = self.lv.status, down
        self.lv.price = down
        h.submit(STRAT, {**CLOSE, "entry_price": 100000})
        h.flush()
        self.assertEqual(self.sent(), ["sent", "queued"])
        self.later(61)
        self.assertEqual(self.sent(), ["sent", "sent"])
        self.lv.price, self.lv.status = good, self.lv.status_ok
        self.later(31)
        self.assertEqual(self.lv.position("BTCUSDT"), 0)

    def test_hifas_down_and_busy_lock(self):
        h = self.hub()
        h.submit(STRAT, OPEN)
        other = self.ledger(self.c)
        with other.lock():
            h.flush()
        self.assertEqual((self.lv.position("BTCUSDT"), self.sent()), (0, ["queued"]))
        ok = self.hel.write_key

        def down(*a):
            raise TransportError(503)
        self.hel.write_key = down
        h.submit(STRAT, CLOSE)
        h.flush()
        self.assertEqual(len([o for o in self.lv.orders.values() if o["kind"] == "market"]), 2)
        self.hel.write_key = ok
        h.flush()
        self.assertEqual(self.sent(), ["sent", "sent"])

    def test_halt_keeps_executed_entry(self):
        h = self.hub(min_gap_s=10)
        h.resume(STRAT)
        h.submit(STRAT, OPEN)
        h.flush()
        h.halt(STRAT)
        self.later(11)
        self.assertEqual(self.sent()[1], "sent")

    def test_watcher_ignores_and_monitor_guards(self):
        h = self.hub(watch=True)
        w = LeaderWatcher(h, STRAT, self.lv)
        w.start()
        h.submit(STRAT, OPEN)
        h.flush()
        w.feed([fill(1, "BUY", "0.2", "100000", cid="unknown")])
        self.assertTrue(w.st["pos"]["BTCUSDT"]["ignored"])
        self.lv.move("BTCUSDT", 98000)
        out = R.monitor_all(self.c, h.ledger, {FUT: SimTradeAdapter(self.lv)}, self.clock)
        self.assertEqual(out[0]["decision"], "trade_closed")

    def test_both_channels(self):
        c, v = exec_cfg(signals=["api", "tradingview"]), SimVenue(equity=20000)
        g = SignalGate(lambda: open_hub(self.tmp.name, c, self.hel, {FUT: v}, self.clock), c, self.tmp.name, self.clock)
        k, tv = rotate_key(self.tmp.name, STRAT, "api"), rotate_key(self.tmp.name, STRAT, "tradingview")
        raw, ts, p = json.dumps(OPEN).encode(), str(int(self.now)), "/v1/signals/" + STRAT
        st, r = g.handle("api", p, {"X-ZAPI-Timestamp": ts, "X-ZAPI-Nonce": "nonce-0001",
                                    "X-ZAPI-Signature": sign(k, ts, "nonce-0001", p, raw)}, raw)
        self.assertEqual((st, r["execute_on_leader"]), (202, True))
        with g.hub_factory() as h:
            h.flush()
            self.assertGreater(v.position("BTCUSDT"), 0)
            st, r = g.handle("tradingview", "/tv/" + STRAT, {}, json.dumps(
                {"secret": tv, "time": self.now, "symbol": "BTCUSDT", "side": "close"}).encode())
            self.assertEqual(st, 202, r)
            h.flush()
        self.assertEqual(v.position("BTCUSDT"), 0)


def wrap(v):
    return {"untrusted_data": v, "flagged": False}


class FakeHifas:
    """In-memory public log API with the same hashing and rules as hifas."""

    def __init__(self, clock):
        self.clock, self.logs, self.rows, self.calls, self.fail = clock, {}, {}, [], None
        self.members = {OWNER, FOLLOWER}

    def iso(self):
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def head(self, i):
        r = self.rows[i]
        return {"seq": len(r), "hash": r[-1]["hash"] if r else self.logs[i]["genesis_hash"], "at": None}

    def view(self, r):
        return {**r, "payload_json": wrap(r["payload_json"])}

    def lview(self, i):
        l = self.logs[i]
        return {**l, "title": wrap(l["title"]), "description": wrap(l["description"]), "head": self.head(i)}

    def insert(self, i, who, **kw):
        h = self.head(i)
        r = {"id": f"ple_{len(self.rows[i]) + 1:016x}", "log_id": i, "seq": h["seq"] + 1, "ref": None,
             "confirms_entry_id": None, "author_agent_id": who, "org_id": self.logs[i]["org_id"],
             "created_at": self.iso(), "via_tool_id": None, "signature": None, "prev_hash": h["hash"], **kw}
        r["hash"] = PS.row_hash(r)
        self.rows[i].append(r)
        return self.view(r)

    def request(self, method, url, headers=None, body=None):
        u = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        parts = u.path.split("/")[3:]
        who = (headers or {}).get("Authorization", "").replace("Bearer ", "") or None
        self.calls.append((method, who))
        if method == "POST" and self.fail:
            raise TransportError(self.fail)
        if not parts and method == "POST":
            if body.get("org_id") and who != OWNER:
                raise TransportError(403)
            i = f"plog_{len(self.logs) + 1:014x}"
            l = {"id": i, "org_id": body.get("org_id"), "owner_agent_id": who, "slug": body["slug"], "title": body["title"],
                 "description": body["description"], "public_key": body["public_key"], "require_signature": True,
                 "hel_acl": None, "created_at": self.iso()}
            l["genesis_hash"] = PS.genesis_hash(l)
            self.logs[i], self.rows[i] = l, []
            return {"log": self.lview(i)}
        if not parts:
            return {"logs": [self.lview(i) for i, l in self.logs.items() if l["slug"] == q["slug"]
                             and l["org_id"] == q.get("org_id", l["org_id"])]}
        i = parts[0]
        if len(parts) == 1:
            return {"log": self.lview(i)}
        if len(parts) == 4:
            t = next(r for r in self.rows[i] if r["id"] == parts[2])
            assert body["entry_hash"] == t["hash"]
            return {"confirmation": self.insert(i, who, type="confirmation", kind="confirmation", confirms_entry_id=t["id"],
                    payload_json=body["payload_json"], confirmer={"relation": "member" if who in self.members else "outsider",
                                                                  "phase": 1, "age_seconds": 40 * 86400})}
        if method == "POST":
            assert ed25519.verify(bytes.fromhex(self.logs[i]["public_key"]),
                                  PS.signing_message(i, body["kind"], body["ref"], body["payload_json"]), bytes.fromhex(body["signature"]))
            old = next((r for r in self.rows[i] if r["ref"] == body["ref"]), None)
            if old:
                if old["payload_json"] != body["payload_json"]:
                    raise TransportError(409)
                return {"entry": self.view(old), "duplicate": True}
            return {"entry": self.insert(i, who, type="entry", **body)}
        rows = [r for r in self.rows[i] if r["seq"] > int(q.get("after", 0))
                and all(r[k] == q[k] for k in ("kind", "type", "ref") if k in q)]
        if q.get("order") == "desc":
            rows.reverse()
        n = int(q["limit"])
        return {"entries": [self.view(r) for r in rows[:n]], "has_more": len(rows) > n}


class Both(Hel):
    def __init__(self, api, who=OWNER, states=None, key=None):
        super().__init__(who, states)
        src = HifasSource({}, key or who, api)
        self.transport, self._call, self.can_write = api, src._call, src.can_write


class PublicTests(Base):
    def setUp(self):
        super().setUp()
        self.api = FakeHifas(self.clock)
        self.hel = Both(self.api)
        self.reader = PS.PublicLog(self.api)

    def follow(self, log, key=None, env=REAL, **c):
        conf = copy_cfg(sizing_mode="mirror_leader", public_stats_log=log, **c)
        ad = SimTradeAdapter(equity=10000)
        ad.trade_venue.env_id = lambda: env
        r = FollowerCopyRunner(conf, Both(self.api, FOLLOWER, self.hel.src.states, key), self.ledger(conf, "f"), {FUT: ad},
                               env={"BRIDGE_ENABLED": "true"}, live=True, clock=self.clock)
        r.v = ad.trade_venue
        return r

    def round_trip(self, env=REAL, **c):
        h = self.hub(env=env, public_stats=True)
        h.submit(STRAT, OPEN)
        h.flush()
        log = h.status()[STRAT]["public_log"]
        f = self.follow(log, env=env, **c)
        f.sync_strategy(STRAT)
        for v in (self.lv, f.v):
            v.move("BTCUSDT", 101000)
        h.submit(STRAT, CLOSE)
        h.flush()
        f.sync_strategy(STRAT)
        return log, f

    def test_publish_confirm_verify(self):
        log, f = self.round_trip(public_confirm=True)
        self.assertEqual(self.api.logs[log]["org_id"], ORG)
        self.assertEqual([r["kind"] for r in self.api.rows[log]],
                         ["trade_open", "stats_head", "trade_close", "stats_head", "confirmation"])
        self.assertTrue(all(who is None for m, who in self.api.calls if m == "GET"))
        v = PS.verify_public(self.reader, log, OWNER, STRAT, S.witnessed(f.ledger, STRAT), S.seen_opens(f.ledger, STRAT))
        self.assertEqual((v["valid"], v["trust"], v["latest_head_seq"], v["late_published_opens"]), (True, "follower_confirmed", 2, []))
        self.assertEqual((v["confirmers"]["org_members"], v["established_confirmed_stats"]["trades"],
                          v["outsider_confirmed_stats"]["trades"]), (1, 1, 0))
        n = len(self.api.calls)
        self.h.flush()
        self.assertEqual(len(self.api.calls), n)  # nothing new, no traffic
        self.assertFalse(PS.verify_public(self.reader, log, FOLLOWER)["valid"])

    def test_confirmations_are_opt_in(self):
        log, _ = self.round_trip()
        self.assertEqual(PS.verify_public(self.reader, log)["trust"], "self_reported")
        self.assertEqual(code(validate_config, copy_cfg(public_confirm=True)), "blocked_allowlist")
        self.assertEqual(code(validate_config, exec_cfg(public_stats="nope")), "blocked_allowlist")

    def test_testnet_confirmation_needs_flag(self):
        log, f = self.round_trip(env=TEST, public_confirm=True)
        self.assertEqual(len(self.api.rows[log]), 4)
        c = {"public_stats_log": log, "public_confirm": True, "public_confirm_testnet": True}
        self.assertEqual(PS.confirm_closed(f.cfg, f.ledger, f.source, STRAT, c, self.now), 1)
        self.assertEqual(PS.verify_public(self.reader, log)["trust"], "no_real_trades")

    def test_reader_token_cannot_confirm(self):
        log, f = self.round_trip(key="hbr_x", public_confirm=True)
        self.assertEqual(len(self.api.rows[log]), 4)
        self.assertIn("blocked_attestation", Path(f.ledger.audit_path).read_text())

    def test_tampering_and_rollback(self):
        log, f = self.round_trip()
        good = copy.deepcopy(self.api.rows[log])
        self.api.rows[log][2]["payload_json"] = good[2]["payload_json"].replace("101000", "109000")
        self.assertFalse(PS.verify_public(self.reader, log)["valid"])
        self.api.rows[log] = good[:1]
        PS.watch(f.ledger, f.source, STRAT, log, OWNER, self.now + 400)
        self.assertIn("blocked_stats_rewritten", Path(f.ledger.audit_path).read_text())
        self.api.rows[log] = good
        ch = self.h.chain(STRAT)
        bad = {**PS.head_payload(ch, ch.entries()[:1]), "stats": {"trades": 99}}
        PS.PublicLog.of(self.hel).append(self.reader.log(log), ch.seed, "stats_head", "head:x", bad)
        self.assertFalse(PS.verify_public(self.reader, log)["valid"])

    def test_retry_late_and_foreign_history(self):
        h = self.hub(env=REAL, public_stats=True)
        self.api.fail = 503
        h.submit(STRAT, OPEN)
        h.flush()
        self.assertEqual(self.sent(), ["sent"])  # trading never waits for statistics
        self.api.fail = None
        self.later(600)
        log = h.status()[STRAT]["public_log"]
        self.assertEqual(len(PS.verify_public(self.reader, log)["late_published_opens"]), 1)
        # Lost local progress is recovered; a different history is refused.
        h.db.execute("DELETE FROM trade_meta WHERE k LIKE 'plog%'")
        h.db.commit()
        self.assertEqual(PS.publish(self.c, h.conf(STRAT), h.ledger, self.hel, h.chain(STRAT), self.now), 0)
        other = self.ledger(self.c, "other")
        (other.dir / "stats-signing.seed").write_text(h.chain(STRAT).seed.hex())
        ch = S.Chain(other, STRAT, OWNER)
        ch.append("open", "tother", self.now, symbol="BTCUSDT", side="BUY", entry="1", source="exchange")
        self.assertEqual(code(PS.publish, self.c, h.conf(STRAT), other, self.hel, ch, self.now), "blocked_stats_rewritten")

    def test_non_founder(self):
        c = exec_cfg(public_stats=True)
        c["agent_id"] = FOLLOWER
        led = self.ledger(c, "nf")
        ch = S.Chain(led, STRAT, FOLLOWER)
        ch.append("open", "t1", self.now, symbol="BTCUSDT", side="BUY", entry="1", source="exchange")
        src = Both(self.api, FOLLOWER)
        self.assertEqual(code(PS.publish, c, {"public_stats": True}, led, src, ch, self.now), "blocked_credentials")
        self.assertEqual(PS.publish(c, {"public_stats": True, "public_stats_scope": "agent"}, led, src, ch, self.now), 1)

    def test_cli_without_credentials(self):
        log, _ = self.round_trip()
        app = App(Path(self.tmp.name) / "app", transport=self.api, process_env={})
        self.assertTrue(app.verify_stats({"public_log": log})["valid"])


class TestnetTests(Case):
    def app(self, adapters=None):
        app = App(Path(self.tmp.name) / "tn", process_env={})
        self.addCleanup(app.close)
        app.save_config(cfg(adapters=adapters))
        return app

    def test_lock(self):
        app = self.app()
        TN.setup(app, execute=True)
        self.assertEqual(app.read_local_env()["BINANCE_FUTURES_BASE_URL"], "https://testnet.binancefuture.com")
        c = app.executable(app.load_config())
        from bridge.trade_venues import venue_for
        v = venue_for(app._exchange_adapters(c)[FUT])
        self.assertFalse(v.simulated)
        self.assertEqual(v.env_id(), TEST)
        app.write_local_env({"BINANCE_FUTURES_BASE_URL": "https://fapi.binance.com"})
        self.assertEqual(code(v.env_id), "blocked_testnet")
        self.assertEqual(code(v.a._mark_price, "BTCUSDT"), "blocked_testnet")
        self.assertEqual(code(app.test_exchange_account, "binance_futures"), "blocked_testnet")
        self.assertEqual(code(TN.setup, app), "blocked_testnet")

    def test_kraken_validate_only(self):
        spot = {"servicio_kraken_spot": {"adapter": "kraken_spot", "allowed_pairs": ["XBTUSD"], "max_notional_usd": 50, "test_mode": False}}
        self.assertEqual(code(validate_config, cfg(adapters=spot, testnet=True)), "blocked_risk")
        app = self.app(spot)
        out = TN.setup(app, execute=True)
        self.assertEqual(out["services"][0]["orders"], "validate_only")
        self.assertEqual(code(validate_config, cfg(testnet={"kraken_spot": "demo"})), "blocked_allowlist")
        self.assertEqual(code(validate_config, cfg(testnet="yes")), "blocked_allowlist")

    def test_report(self):
        app = self.app()
        self.assertFalse(TN.report(app)["ok"])
        TN.setup(app, {"binance_futures": "demo"})
        app.write_local_env({**app.read_local_env(), "BINANCE_FUTURES_API_KEY": "k" * 20, "BINANCE_FUTURES_API_SECRET": "s" * 20})
        ws = FakeWS([])
        out = TN.report(app, http=lambda *a: (200, {}, None), connect=ws)
        self.assertTrue(out["ok"] and out["services"][0]["websocket_ok"])
        self.assertIn("demo-fstream.binance.com/private/ws", ws.url)
        self.assertNotIn("k" * 20, json.dumps(out))
        self.assertFalse(TN.report(app, http=lambda *a: (301, None, None), connect=ws)["ok"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(zapi_bridge.main(["--home", str(app.root), "testnet", "check", "--offline"]), 0)

    def test_every_profile_has_a_stream(self):
        for kind, ps in TN.PROFILES.items():
            for url in ps.values():
                self.assertIn((kind, urlsplit(url).hostname), F.WS_URLS)

    def test_watcher_on_testnets(self):
        self.hub(watch=True)
        for base, host in (("https://testnet.binancefuture.com", "fstream.binancefuture.com/ws/LK"),
                           ("https://demo-fapi.binance.com", "demo-fstream.binance.com/private/ws?listenKey=LK")):
            ws = FakeWS([])
            F.FEEDS["binance_futures"](FakeVenue("binance_futures", base, {}), ("BTCUSDT",), ws, self.clock).subscribe()
            self.assertIn(host, ws.url)
        for base, host in (("https://testnet.binance.vision", "ws-api.testnet.binance.vision"),
                           ("https://demo-api.binance.com", "demo-ws-api.binance.com")):
            ws = FakeWS([{"id": "zapi", "status": 200}])
            F.FEEDS["binance_spot"](FakeVenue("binance_spot", base, {}), ("BTCUSDT",), ws, self.clock).subscribe()
            self.assertIn(host, ws.url)
        ws = FakeWS([{"event": "challenge", "message": "c"}, {"event": "subscribed"}, {"event": "subscribed"}])
        F.FEEDS["kraken_futures"](FakeVenue("kraken_futures", TN.RETIRED, {}), ("PF_XBTUSD",), ws, self.clock).subscribe()
        self.assertEqual(ws.url, "wss://demo-futures.kraken.com/ws/v1")

    def test_guide_examples(self):
        import re
        from bridge.signals import to_event
        root = Path(__file__).resolve().parent.parent / "docs"
        for name in ("TESTNET_GUIDE.md", "TESTNET_GUIDE.es.md"):
            text = (root / name).read_text(encoding="utf-8")
            blocks = re.findall(r"\x60\x60\x60json\n(.*?)\x60\x60\x60", text, re.S)
            self.assertEqual(len(blocks), 2)
            for b in blocks:
                for a, z in (("org_...", ORG), ("pl_...", "pl_" + "a" * 14), ("ht_...", "ht_" + "a" * 14),
                             ("ag_LEADER", OWNER), ("ag_FOLLOWER", FOLLOWER), ('"..."', '"' + "a" * 64 + '"')):
                    b = b.replace(a, z)
                app = self.app()
                validate_config(app.executable(app.save_config(json.loads(b))))
                TN.setup(app, {"binance_futures": "demo"}, True)
            compile(re.search(r"\x60\x60\x60python\n(.*?)\x60\x60\x60", text, re.S).group(1), name, "exec")
            for line in re.findall(r'signal_test.py "(.*)"', text):
                to_event(json.loads(line.replace('\\"', '"')))

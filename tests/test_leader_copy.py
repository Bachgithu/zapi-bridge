"""Leader watcher, exchange feeds, signal inputs, mirrored sizing, slippage, stop/resume, halts, stats."""
import base64
import copy
import hashlib
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from test_managed_trades import FOLLOWER, FUT, OPEN, OWNER, STRAT, Source, cfg, code, copy_cfg

from bridge import stats as S
from bridge import trade_spec as T
from bridge import watch_feeds as F
from bridge.app import App
from bridge.copy_trade import FollowerCopyRunner
from bridge.hifas import HifasSource
from bridge.leader import LeaderHub, leader_sizing
from bridge.leader_runtime import LeaderRuntime, open_hub
from bridge.leader_watch import LeaderWatcher
from bridge.ledger import Ledger
from bridge.security import validate_config
from bridge.signals import SignalGate, SignalServer, rotate_key, sign, to_event
from bridge.trade_sim import SimTradeAdapter, SimVenue
from bridge.ws_client import GUID, WebSocket


class Hel:
    """In-memory HEL org state; each writer is stamped by the 'server'."""
    def __init__(self, who=OWNER, states=None):
        self.src, self.who = Source(), who
        if states is not None:
            self.src.states = states

    def read(self, k):
        return self.src.read(k)

    read_key = read

    def write_key(self, k, req, rec, rev, slot=None):
        self.src.put(rec, req, self.who, k, skip=rev - (self.read(k) or {}).get("revision", 0))

    def as_(self, who):
        return Hel(who, self.src.states)


def lead_cfg(**c):
    # These cases cover publishing alone; tests/test_leader_exec.py covers execution on the leader.
    out = cfg(OWNER, leader={"tradingview_port": 8790, "strategies": {STRAT: {"service": FUT, "execute_on_leader": False, **c}}})
    out["services"].append(STRAT)
    return out


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1800000000.0
        self.clock = lambda: self.now
        self.hel = Hel()
        self.n = 0

    def ledger(self, c, name="lead"):
        l = Ledger(Path(self.tmp.name) / name, "live", c)
        self.addCleanup(l.close)
        return l

    def hub(self, kind="binance_futures", **c):
        self.c = lead_cfg(**c)
        self.lv = SimVenue(kind, equity=20000)
        self.h = LeaderHub(self.c, self.ledger(self.c), self.hel, {FUT: self.lv}, self.clock)
        return self.h

    def follower(self, equity=10000, **c):
        self.n += 1
        conf = copy_cfg(**{"sizing_mode": "mirror_leader", **c})
        ad = SimTradeAdapter(equity=equity)
        r = FollowerCopyRunner(conf, self.hel.as_(FOLLOWER), self.ledger(conf, f"f{self.n}"), {FUT: ad},
                               env={"BRIDGE_ENABLED": "true"}, live=True, clock=self.clock)
        r.v = ad.trade_venue
        return r

    def events(self):
        return [T.parse(r[0]) for r in self.h.db.execute("SELECT record FROM leader_queue ORDER BY id")]


class SizingAndControlTests(Case):
    def test_leader_sizing(self):
        self.assertEqual(leader_sizing(100000, Decimal("0.2"), 20000, 98000), {"risk_pct": "2"})
        self.assertEqual(leader_sizing(100000, Decimal("0.2"), 20000, None, 5), {"equity_pct": "20"})
        self.assertEqual(leader_sizing(100, 1, 300, 99)["risk_pct"], "0.333")
        self.assertEqual(code(leader_sizing, 100, 100, 100, 50), "blocked_risk")

    def test_mirror_ignores_fixed_pct_and_respects_caps(self):
        f = self.follower(risk_pct=0.5)
        self.hel.write_key(STRAT, "t1", T.encode(OPEN), 0)
        self.assertEqual(f.sync_strategy(STRAT)["quantity"], "0.1")
        g = self.follower(max_risk_pct=1)
        self.assertTrue(g.sync_strategy(STRAT)["decision"].startswith("blocked"))
        h = self.follower(require_stop_loss=False, max_equity_pct=50)
        self.hel.write_key(STRAT, "t2", T.encode({"symbol": "BTCUSDT", "side": "BUY", "equity_pct": 10, "leverage": 2}), 1)
        self.assertEqual(h.sync_strategy(STRAT).get("quantity"), "0.02")
        i = self.follower(require_stop_loss=False)
        self.hel.write_key(STRAT, "t3", T.encode({"symbol": "BTCUSDT", "side": "BUY", "quantity": 1}), 2)
        self.assertEqual(i.sync_strategy(STRAT)["decision"], "blocked_risk")

    def test_slippage(self):
        self.hel.write_key(STRAT, "t1", T.encode(OPEN), 0)
        ok, skip, loose, lim = (self.follower(), self.follower(), self.follower(max_entry_deviation_pct=2),
                                self.follower(slippage_policy="limit", slippage_limit_tolerance_pct=0.2, slippage_limit_ttl_s=60))
        ok.v.move("BTCUSDT", 100400)
        for f in (skip, loose, lim):
            f.v.move("BTCUSDT", 101000)
        self.assertEqual(ok.sync_strategy(STRAT)["decision"], "applied")
        r = skip.sync_strategy(STRAT)
        self.assertEqual(r["decision"], "blocked_price_deviation")
        self.assertIn("1%", r["reason"])
        self.assertEqual(loose.sync_strategy(STRAT)["decision"], "applied")
        self.assertEqual(lim.sync_strategy(STRAT)["trade_status"], "pending")
        self.assertEqual(lim.v.open_orders("BTCUSDT", "limit")[0]["price"], "100200")
        self.now += 61
        self.assertEqual(lim.monitor()[0]["decision"], "trade_cancelled")
        self.assertEqual(code(validate_config, copy_cfg(slippage_policy="chase")), "blocked_risk")

    def test_stop_and_resume(self):
        f = self.follower()
        self.hel.write_key(STRAT, "t1", T.encode(OPEN), 0)
        f.sync_strategy(STRAT)
        f.stop(STRAT)
        self.hel.write_key(STRAT, "t2", T.encode({"action": "move_stop", "ref": "t1", "stop_loss": 99000}), 1)
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "applied")
        f.stop(STRAT, "close_all")
        self.assertEqual(f.v.position("BTCUSDT"), 0)
        self.hel.write_key(STRAT, "t3", T.encode(OPEN), 2)
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "skipped_copy_stopped")
        f.resume(STRAT)
        self.hel.write_key(STRAT, "t4", T.encode(OPEN), 3)
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "applied")
        self.assertEqual(code(f.stop, STRAT, "x"), "blocked_allowlist")

    def test_daily_limits_and_history(self):
        h, f = self.hub(daily_max_loss_pct=1.5), self.follower()
        h.submit(STRAT, OPEN)
        h.flush()
        f.sync_strategy(STRAT)
        h.submit(STRAT, {"action": "close", "symbol": "BTCUSDT", "close_pct": 100, "price": 98000})
        self.assertEqual([e["action"] for e in self.events()], ["open", "close", "halt"])
        self.assertEqual(code(h.submit, STRAT, OPEN), "blocked_leader_halted")
        self.assertEqual(code(h.resume, STRAT), "blocked_leader_halted")
        h.flush()
        # The close was overwritten by the halt but is recovered from the history ring.
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "copy_halted")
        self.assertEqual(f.v.position("BTCUSDT"), 0)
        self.hel.write_key(STRAT, "zz", T.encode(OPEN), 3)
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "skipped_leader_halted")
        self.now += 86400
        self.assertTrue(h.submit(STRAT, OPEN)["request_id"])

    def test_max_trades_and_manual(self):
        h, f = self.hub(daily_max_trades=1), self.follower()
        h.submit(STRAT, OPEN)
        h.flush()
        self.assertEqual([e.get("halt_reason") for e in self.events()], [None, "daily_trades"])
        self.assertEqual(code(h.submit, STRAT, {"action": "resume"}), "blocked_risk")
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "copy_halted")

    def test_manual_halt_resume(self):
        h, f = self.hub(), self.follower()
        h.halt(STRAT)
        h.flush()
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "copy_halted")
        h.resume(STRAT)
        h.submit(STRAT, OPEN)
        h.flush()
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "applied")

    def test_config(self):
        validate_config(lead_cfg(watch=True, signals=["api", "tradingview"], stats_key="servicio_stats"))
        for bad in ({"signals": ["x"]}, {"watch": "y"}, {"service": "servicio_nope"}, {"stats_key": STRAT},
                    {"daily_max_loss_pct": 0}, {"secret": 1}):
            self.assertEqual(code(validate_config, lead_cfg(**bad)), "blocked_allowlist", bad)


def order(i, side, kind="market", **kw):
    return {"id": str(i), "symbol": "BTCUSDT", "side": side, "kind": kind, "state": "open", **kw}


def fill(i, side, q, px, kind="market", **kw):
    return order(i, side, kind, state="filled", qty=q, filled=q, avg=px, **kw)


class WatcherTests(Case):
    def watch(self, kind="binance_futures", **c):
        self.hub(kind, watch=True, **c)
        self.w = LeaderWatcher(self.h, STRAT, self.lv)
        self.w.start()
        return self.w

    def step(self, *u, wait=3):
        self.w.feed(u)
        out = self.w.tick()
        self.now += wait
        return [r["event"] for r in out + self.w.tick()]

    def opened(self, **c):
        self.watch(**c)
        self.step(fill(1, "BUY", "0.2", "100000"), wait=1)
        ev = self.step(order(2, "SELL", "stop", stop="98000", close_all=True, trigger="mark"),
                       order(3, "SELL", "tp", stop="102000", qty="0.1"), order(4, "SELL", "tp", stop="104000", qty="0.1"))
        self.assertEqual(len(ev), 1)
        return ev[0]

    def test_lifecycle(self):
        e = self.opened()
        self.assertEqual((e["risk_pct"], e["stop_loss"], e["trigger_type"], len(e["take_profits"])), ("2", "98000", "mark", 2))
        self.assertEqual(self.step(fill(1, "BUY", "0.2", "100000")), [])  # duplicate
        self.w.feed([{"id": "2", "state": "cancelled"}])
        self.assertEqual(self.w.tick(), [])
        ev = self.step(order(5, "SELL", "stop", stop="99000", close_all=True))
        self.assertEqual((ev[0]["action"], ev[0]["stop_loss"]), ("move_stop", "99000"))
        ev = self.step({"id": "4", "stop": "105000"})
        self.assertEqual((ev[0]["tp_index"], ev[0]["price"]), (2, "105000"))
        ev = self.step(fill(3, "SELL", "0.1", "102000", "tp"))
        self.assertEqual((ev[0]["close_pct"], ev[0]["price"]), ("50", "102000"))
        ev = self.step({"id": "4", "stop": "106000"})
        self.assertEqual(ev[0]["take_profits"], [{"price": "106000", "pct": "100"}])
        ev = self.step(fill(6, "SELL", "0.1", "103000"))
        self.assertEqual(ev[0]["close_pct"], "100")
        self.assertEqual(self.h.status()[STRAT]["open"], [])

    def test_no_stop_and_ignored(self):
        self.watch()
        self.assertEqual(self.step(fill(1, "BUY", "0.2", "100000"), wait=11), [])
        self.assertEqual(self.step(fill(2, "SELL", "0.2", "100000")), [])
        self.assertEqual(self.step(fill(3, "BUY", "0.2", "100000", cid="z_abc"), wait=11), [])

    def test_without_stop_uses_margin(self):
        self.watch(publish_without_stop=True)
        self.lv.margin_info = lambda s: (5, "isolated")
        e = self.step(fill(1, "SELL", "0.2", "100000"), wait=11)[0]
        self.assertEqual((e["equity_pct"], e["leverage"], e["margin_mode"]), ("20", 5, "isolated"))

    def test_baseline_and_restart(self):
        self.hub(watch=True)
        self.w = LeaderWatcher(self.h, STRAT, self.lv)
        self.w.start({"BTCUSDT": "1"})
        self.assertEqual(self.step(fill(1, "SELL", "1", "100000")), [])
        self.step(fill(2, "BUY", "0.2", "100000"), order(3, "SELL", "stop", stop="98000", qty="0.2"), wait=11)
        self.w = LeaderWatcher(self.h, STRAT, self.lv)
        self.w.reconcile({})
        self.now += 6
        self.w.reconcile({})
        self.assertEqual(self.step()[0]["close_pct"], "100")

    def test_catch_up_after_downtime(self):
        self.opened()
        self.w.feed([fill(9, "SELL", "0.2", "100500"), fill(10, "BUY", "0.2", "100500", ) | {"symbol": "ETHUSDT"}], stale=True)
        self.assertEqual([e["action"] for e in self.step(wait=20)], ["close"])

    def test_spot(self):
        self.watch("binance_spot")
        e = self.step(fill(1, "BUY", "0.1", "100000"), order(2, "SELL", "stop", stop="97000", qty="0.1"),
                      order(3, "SELL", "limit", price="106000", qty="0.1"))[0]
        self.assertEqual(e["risk_pct"], "1")  # 300 / (20000 + 10000)
        self.assertNotIn("leverage", e)
        self.assertEqual(self.step(fill(3, "SELL", "0.0999", "106000", "limit"))[0]["close_pct"], "100")

    def test_mirrored_tp_not_taken_twice(self):
        self.opened()
        a, b = self.follower(), self.follower()
        self.h.flush()
        a.sync_strategy(STRAT), b.sync_strategy(STRAT)
        a.v.move("BTCUSDT", 102000)
        self.step(fill(3, "SELL", "0.1", "102000", "tp"))
        self.h.flush()
        self.assertEqual(a.sync_strategy(STRAT)["decision"], "skipped_tp_already_hit")
        self.assertEqual(b.sync_strategy(STRAT)["decision"], "applied")
        self.assertEqual(a.v.position("BTCUSDT"), b.v.position("BTCUSDT"))
        self.assertEqual([o["stop"] for o in b.v.open_orders("BTCUSDT", "take_profit")], ["104000"])


class FakeVenue:
    def __init__(self, kind, base, routes):
        self.kind, self.base, self.routes, self.calls = kind, base, routes, []
        self.limits = None

    def _guard(self): pass
    def _env(self): return {}
    def _base(self, env): return self.base
    def _creds(self, env): return "KEY", base64.b64encode(b"s" * 32).decode()
    def http(self, *a): return 200, {"listenKey": "LK"}, None
    def _public(self, path, params=None, ttl=0): return self.routes[path]
    def price(self, s): return Decimal(100000)
    def equity(self, s): return Decimal(20000)

    def _send(self, m, path, p):
        self.calls.append(path)
        return self.routes[path]


class FakeWS:
    def __init__(self, replies):
        self.replies, self.sent, self.url = list(replies), [], None

    def __call__(self, url, proxy=None):
        self.url = url
        return self

    def send(self, o): self.sent.append(o)
    def recv(self, t): return json.dumps(self.replies.pop(0)) if self.replies else None
    def close(self): pass


class FeedTests(Case):
    def feed(self, kind, base, routes, replies, syms=("BTCUSDT",)):
        self.hub(kind, watch=True)
        v = FakeVenue(kind, base, routes)
        self.ws = FakeWS(replies)
        f = F.FEEDS[kind](v, syms, self.ws, self.clock)
        self.h.venues[FUT] = f
        self.w = LeaderWatcher(self.h, STRAT, f)
        self.loop = F.WatchLoop(self.w, f, self.clock)
        self.loop.step()
        return f

    def drain(self):
        while self.ws.replies:
            self.loop.step()
        self.now += 3
        return [r["event"] for r in self.loop.step()]

    def test_binance_futures(self):
        routes = {"/fapi/v2/account": {"positions": []}, "/fapi/v1/openOrders": [], "/fapi/v1/openAlgoOrders": [],
                  "/fapi/v1/allOrders": []}
        f = self.feed("binance_futures", "https://fapi.binance.com", routes, [])
        self.assertIn("private/ws?listenKey=LK", self.ws.url)
        routes["/fapi/v2/account"] = {"positions": [{"symbol": "BTCUSDT", "positionAmt": "0.2", "leverage": "5", "isolated": True}]}
        o = {"s": "BTCUSDT", "c": "web", "S": "BUY", "o": "MARKET", "q": "0.2", "p": "0", "ap": "100000", "sp": "0",
             "X": "FILLED", "i": 11, "z": "0.2", "R": False, "ps": "BOTH", "cp": False}
        a = {"caid": "x", "aid": 7, "o": "STOP_MARKET", "s": "BTCUSDT", "S": "SELL", "ps": "BOTH", "q": "0", "X": "NEW",
             "ai": "", "tp": "98000", "p": "0", "wt": "MARK_PRICE", "cp": True, "R": True}
        t = {**a, "aid": 8, "o": "TAKE_PROFIT_MARKET", "tp": "104000", "q": "0.1", "cp": False}
        self.ws.replies += [{"e": "ORDER_TRADE_UPDATE", "o": o}, {"e": "ALGO_UPDATE", "o": a}, {"e": "ALGO_UPDATE", "o": t}]
        e = self.drain()[0]
        self.assertEqual((e["risk_pct"], e["leverage"], e["margin_mode"]), ("2", 5, "isolated"))
        # Same fill over REST is not counted again.
        routes["/fapi/v1/allOrders"] = [{"symbol": "BTCUSDT", "orderId": 11, "side": "BUY", "type": "MARKET", "status": "FILLED",
                                         "origQty": "0.2", "executedQty": "0.2", "avgPrice": "100000"}]
        routes["/fapi/v1/openAlgoOrders"] = [
            {"algoId": 7, "symbol": "BTCUSDT", "side": "SELL", "orderType": "STOP_MARKET", "algoStatus": "NEW", "triggerPrice": "99000", "closePosition": True},
            {"algoId": 8, "symbol": "BTCUSDT", "side": "SELL", "orderType": "TAKE_PROFIT_MARKET", "algoStatus": "NEW", "triggerPrice": "104000", "quantity": "0.1"}]
        self.ws.replies.append({"e": "listenKeyExpired"})
        self.loop.step()
        self.assertEqual(self.loop.transport, "poll")
        self.assertEqual(self.drain()[0]["stop_loss"], "99000")
        # Child fill arrives before the link.
        self.w.feed(f.parse({"e": "ORDER_TRADE_UPDATE", "o": {**o, "S": "SELL", "i": 12, "q": "0.1", "z": "0.1", "ap": "103990", "R": True}})
                    + f.parse({"e": "ALGO_UPDATE", "o": {**t, "X": "TRIGGERED", "ai": "12"}}))
        self.now += 2
        self.assertEqual(self.w.tick()[0]["event"]["price"], "104000")
        self.assertEqual(code(f.get, "POST", "/fapi/v1/order"), "blocked_allowlist")
        self.assertFalse(hasattr(f, "place"))

    def test_binance_spot(self):
        routes = {"/api/v3/openOrders": [], "/api/v3/allOrders": []}
        self.feed("binance_spot", "https://api.binance.com", routes, [{"id": "zapi", "status": 200}])
        self.assertEqual(self.ws.sent[0]["method"], "userDataStream.subscribe.signature")
        e = {"e": "executionReport", "s": "BTCUSDT", "c": "m", "S": "BUY", "o": "MARKET", "q": "0.1", "p": "0", "P": "0",
             "X": "FILLED", "i": 1, "z": "0.1", "Z": "10000", "C": ""}
        s = {**e, "S": "SELL", "o": "STOP_LOSS_LIMIT", "X": "NEW", "i": 2, "z": "0", "Z": "0", "P": "97000", "p": "96900"}
        t = {**s, "o": "LIMIT_MAKER", "i": 3, "P": "0", "p": "106000"}
        self.ws.replies += [{"subscriptionId": 0, "event": x} for x in (e, s, t)]
        self.assertEqual(self.drain()[0]["stop_loss"], "97000")
        u = F.binance_spot_rest({"symbol": "BTCUSDT", "orderId": 4, "side": "SELL", "type": "STOP_LOSS", "status": "NEW", "trailingDelta": 150})
        self.assertEqual((u["kind"], u["callback"]), ("trailing", "1.5"))

    def test_kraken_spot(self):
        routes = {"/0/public/AssetPairs": {"result": {"XXBTZUSD": {"altname": "XBTUSD", "wsname": "XBT/USD"}}},
                  "/0/private/OpenOrders": {"open": {}}, "/0/private/ClosedOrders": {"closed": {}},
                  "/0/private/GetWebSocketsToken": {"token": "tok"}}
        f = self.feed("kraken_spot", "https://api.kraken.com", routes, [{"method": "subscribe", "success": True}], ("XBTUSD",))
        base = {"symbol": "BTC/USD", "order_qty": 0.1}
        self.ws.replies.append({"channel": "executions", "type": "update", "data": [
            {**base, "order_id": "A", "side": "buy", "order_type": "market", "order_status": "pending_new"},
            {"order_id": "A", "exec_type": "trade", "cum_qty": 0.1, "avg_price": 100000, "order_status": "filled"},
            {**base, "order_id": "T", "side": "sell", "order_type": "stop-loss", "group_role": "template", "order_status": "new"},
            {**base, "order_id": "B", "side": "sell", "order_type": "stop-loss", "order_status": "new",
             "triggers": {"reference": "last", "price": 97000, "price_type": "static"}},
            {**base, "order_id": "C", "side": "sell", "order_type": "take-profit", "order_status": "new",
             "triggers": {"reference": "last", "price": 106000, "price_type": "static"}}]})
        e = self.drain()[0]
        self.assertEqual((e["symbol"], e["stop_loss"]), ("XBTUSD", "97000"))
        u = F.kraken_spot_rest("B", {"status": "open", "vol": "0.1", "vol_exec": "0", "stopprice": "98000.0",
                                     "descr": {"pair": "XBTUSD", "type": "sell", "ordertype": "stop-loss", "price": "98000", "leverage": "none"}}, f.symbol)
        self.assertEqual((u["stop"], u["foreign"]), ("98000", False))

    def test_kraken_futures(self):
        P = "/derivatives/api/v3/"
        routes = {P + "openpositions": {"openPositions": []}, P + "openorders": {"openOrders": []},
                  P + "fills": {"fills": [{"fill_id": "old", "order_id": "o", "symbol": "pf_xbtusd", "side": "buy", "size": 1,
                                           "price": 1, "fillTime": "2020-01-01T00:00:00.000Z"}]}}
        self.feed("kraken_futures", "https://futures.kraken.com", routes,
                  [{"event": "challenge", "message": "c"}, {"event": "subscribed"}, {"event": "subscribed"}], ("PF_XBTUSD",))
        self.assertEqual([m.get("feed") for m in self.ws.sent[1:]], ["open_orders", "fills"])
        ms = int(self.now * 1000)
        fl = {"instrument": "PF_XBTUSD", "time": ms, "price": 100000, "buy": True, "qty": 0.2, "remaining_order_qty": 0,
              "order_id": "e1", "fill_id": "f1", "fill_type": "taker"}
        st = {"instrument": "PF_XBTUSD", "qty": 0.2, "filled": 0, "stop_price": 98000, "type": "stop", "order_id": "s1",
              "direction": 1, "reduce_only": True, "triggerSignal": "mark"}
        self.ws.replies += [{"feed": "fills", "fills": [fl]}, {"feed": "open_orders", "order": st, "is_cancel": False},
                            {"feed": "open_orders", "order": {**st, "order_id": "t1", "type": "take_profit", "stop_price": 104000}}]
        self.assertEqual(self.drain()[0]["risk_pct"], "2")
        iso = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(self.now))
        routes[P + "fills"]["fills"] += [{"fill_id": "f1", "order_id": "e1", "symbol": "pf_xbtusd", "side": "buy", "size": 0.2, "price": 100000, "fillTime": iso},
                                         {"fill_id": "f2", "order_id": "e2", "symbol": "pf_xbtusd", "side": "sell", "size": 0.2, "price": 101000, "fillTime": iso}]
        self.loop._poll()
        self.assertEqual(self.w.tick()[0]["event"]["close_pct"], "100")

    def test_websocket_client(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        self.addCleanup(srv.close)
        got = []

        def serve():
            c, _ = srv.accept()
            with c:
                req = c.recv(4096).decode()
                key = req.split("Sec-WebSocket-Key: ")[1].split("\r\n")[0].encode()
                acc = base64.b64encode(hashlib.sha1(key + GUID).digest())
                c.sendall(b"HTTP/1.1 101 OK\r\nSec-WebSocket-Accept: " + acc + b"\r\n\r\n" + b"\x89\x00\x01\x02he\x80\x03llo")
                b = c.recv(100)
                while len(b) < 19:
                    b += c.recv(100)
                b = b[6:]
                got.append(bytes(x ^ b[2 + i % 4] for i, x in enumerate(b[6:6 + b[1] & 127])))
        th = threading.Thread(target=serve)
        th.start()
        ws = WebSocket(f"ws://127.0.0.1:{srv.getsockname()[1]}/x")
        self.assertEqual(ws.recv(2), "hello")
        ws.send({"a": 1})
        th.join(3)
        ws.close()
        self.assertEqual(got, [b'{"a":1}'])


class SignalTests(Case):
    def setUp(self):
        super().setUp()
        self.c = lead_cfg(signals=["api", "tradingview"], max_signals_per_minute=5)
        self.factory = lambda: open_hub(self.tmp.name, self.c, self.hel, {FUT: SimVenue()}, self.clock)
        self.g = SignalGate(self.factory, self.c, self.tmp.name, self.clock)
        self.k, self.tv = rotate_key(self.tmp.name, STRAT, "api"), rotate_key(self.tmp.name, STRAT, "tradingview")

    def api(self, body, nonce="nonce-0001", ts=None, key=None):
        raw, ts, p = json.dumps(body).encode(), str(int(ts or self.now)), "/v1/signals/" + STRAT
        return self.g.handle("api", p, {"X-ZAPI-Timestamp": ts, "X-ZAPI-Nonce": nonce,
                                        "X-ZAPI-Signature": sign(key or self.k, ts, nonce, p, raw)}, raw)

    def tvpost(self, body):
        return self.g.handle("tradingview", "/tv/" + STRAT, {}, json.dumps(body).encode())

    def test_api(self):
        self.assertEqual(self.api(OPEN, key="wrong")[0], 401)
        self.assertEqual(self.api(OPEN, ts=self.now - 500)[0], 409)
        st, r = self.api({**OPEN, "id": "one"})
        self.assertEqual(st, 202, r)
        self.assertEqual(self.api(OPEN)[0], 409)
        self.assertEqual(self.api({**OPEN, "id": "one"}, "nonce-0002")[1]["error"], "blocked_replay")
        self.assertEqual(self.api({"action": "halt", "until": 1900000000}, "nonce-0003")[0], 400)
        self.assertEqual(self.api({"action": "close", "ref": r["request_id"]}, "nonce-0004")[0], 202)
        self.api(OPEN, "nonce-0005")
        self.assertEqual(self.api(OPEN, "nonce-0006")[0], 429)

    def test_tradingview(self):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now))
        b = {"secret": self.tv, "time": now, "symbol": "BINANCE:BTCUSDT.P", "side": "buy", "type": "market",
             "price": "100000", "sl": "98000", "tp": "104000", "qty": "0.1", "leverage": "5"}
        self.assertEqual(self.tvpost({**b, "secret": self.k})[0], 401)
        st, r = self.tvpost(b)
        self.assertEqual(st, 202, r)
        self.assertEqual((r["event"]["symbol"], r["event"]["risk_pct"], r["event"]["entry_price"]), ("BTCUSDT", "2", "100000"))
        self.assertEqual(self.tvpost(b)[1]["error"], "blocked_replay")
        self.assertEqual(self.tvpost({**b, "time": "2020-01-01T00:00:00Z"})[0], 409)
        self.assertEqual(to_event({"symbol": "X", "side": "buy", "type": "limit", "price": 5})["price"], 5)

    def test_http(self):
        srv = SignalServer(self.g, "tradingview", 0).start()
        self.addCleanup(srv.stop)

        def post(path, headers={}):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
            c.request("POST", path, json.dumps({**OPEN, "secret": self.tv, "time": self.now}), headers)
            r = c.getresponse().status
            c.close()
            return r
        self.assertEqual(post("/v1/signals/" + STRAT), 404)
        self.assertEqual(post("/tv/" + STRAT, {"Origin": "http://evil"}), 403)
        self.assertEqual(post("/tv/" + STRAT), 202)


class StatsTests(Case):
    def test_chain_and_confirmation(self):
        h = self.hub(watch=True, stats_key="servicio_stats")
        self.lv.env_id = lambda: "binance_futures@https://fapi.binance.com"
        f = self.follower(stats_key="servicio_stats", attest_key="servicio_att1")
        f.v.env_id = self.lv.env_id
        r = h.submit(STRAT, OPEN, "watch", facts={"source": "exchange", "qty": "0.2", "equity": "20000"})
        h.flush()
        f.sync_strategy(STRAT)
        f.v.move("BTCUSDT", 103000)
        h.submit(STRAT, {"action": "close", "ref": r["request_id"], "close_pct": 100}, "watch", facts={"exit": "103000"})
        h.flush()
        f.sync_strategy(STRAT)
        b = h.chain(STRAT).bundle()
        self.assertEqual(b["entries"][1]["r"], "1.5")
        self.assertLessEqual(len(self.hel.read("servicio_stats")["record"]), 200)
        S.observe_head(f.ledger, STRAT, OWNER, self.hel.read("servicio_stats"), self.now)
        att = S.collect_attestations(self.hel, ["servicio_att1"])
        heads, seen = S.witnessed(f.ledger, STRAT), S.seen_opens(f.ledger, STRAT)
        v = S.verify_bundle(b, heads, att, seen)
        self.assertEqual((v["trust"], v["stats"]["trades"], v["stats"]["equity_return_pct"]), ("follower_confirmed", 1, "3"))
        self.assertEqual(S.verify_bundle(b, heads)["trust"], "self_reported")
        self.assertFalse(S.verify_bundle(b, heads, att, {"tmissing": self.now})["valid"])
        bad = copy.deepcopy(b)
        bad["entries"][1]["exit"] = "110000"
        self.assertFalse(S.verify_bundle(bad)["valid"])
        self.assertFalse(S.verify_bundle({**b, "entries": b["entries"][:1]}, heads)["valid"])
        self.hel.as_(FOLLOWER).write_key("servicio_stats", "x", S.encode_head(b["entries"]), 2)
        self.assertEqual(code(S.observe_head, f.ledger, STRAT, OWNER, self.hel.read("servicio_stats"), 0), "blocked_untrusted_leader")

    def test_signals_excluded(self):
        h = self.hub(stats_key="servicio_stats")
        h.submit(STRAT, OPEN)
        h.submit(STRAT, {"action": "close", "symbol": "BTCUSDT", "close_pct": 100, "entry_price": 101000})
        v = S.verify_bundle(h.chain(STRAT).bundle())
        self.assertEqual((v["trust"], v["stats"]["excluded_non_real"]), ("no_real_trades", 1))


class RuntimeTests(Case):
    def test_runtime_publishes(self):
        c = lead_cfg(signals=["api"])
        c["leader"]["signal_port"] = 0
        k = rotate_key(self.tmp.name, STRAT, "api")
        rt = LeaderRuntime(self.tmp.name, c, self.hel, {FUT: SimVenue()}).start()
        self.addCleanup(rt.stop)
        conn = http.client.HTTPConnection("127.0.0.1", rt.servers[0].server_port, timeout=5)
        raw, ts, p = json.dumps(OPEN).encode(), str(int(time.time())), "/v1/signals/" + STRAT
        conn.request("POST", p, raw, {"X-ZAPI-Timestamp": ts, "X-ZAPI-Nonce": "abcdefgh", "X-ZAPI-Signature": sign(k, ts, "abcdefgh", p, raw)})
        self.assertEqual(conn.getresponse().status, 202)
        conn.close()
        for _ in range(100):
            if self.hel.read(STRAT):
                break
            time.sleep(0.05)
        self.assertIsNotNone(self.hel.read(STRAT))

    def test_hifas_write(self):
        calls = []

        class Tr:
            def request(s, m, url, headers=None, body=None):
                calls.append(body["input"])
                return {"ok": True, "place_id": "p", "fee_paid_esporas": 0, "output": {"state_writes": 1, "result": {
                    "service": STRAT, "organization_id": cfg()["organization_id"]}}}
        src = HifasSource(cfg(), "agentkey", Tr())
        src._has_slot, src._verified = True, (time.time(), True)
        with patch("bridge.hifas.check_pin"):
            src.write_key(STRAT, "t1", "zt1;g", 4)
        self.assertEqual((calls[0]["mode"], calls[0]["revision"], calls[0]["slot"]), ("execute", 4, STRAT))
        self.assertEqual(code(HifasSource(cfg(), "hbr_x", Tr()).write_key, STRAT, "t", "r", 0), "blocked_credentials")

    def test_app_controls(self):
        app = App(Path(self.tmp.name) / "app", process_env={})
        self.addCleanup(app.close)
        self.assertEqual(app.copy_overview()["copies"], [])
        app.save_config(copy_cfg())
        app.copy_control({"strategy": STRAT, "action": "stop", "mode": "new_entries"})
        self.assertEqual(app.copy_overview()["copies"][0]["stopped"]["mode"], "new_entries")
        app.copy_control({"strategy": STRAT, "action": "resume"})
        self.assertIsNone(app.copy_overview()["copies"][0]["stopped"])
        app.save_copy_trading(None)
        app.save_leader({"strategies": {STRAT: {"signals": ["api"], "stats_key": "servicio_stats"}}})
        self.assertTrue(app.leader_control({"strategy": STRAT, "action": "rotate_key", "channel": "api"})["key"])
        app.leader_control({"strategy": STRAT, "action": "halt"})
        row = app.copy_overview()["leader"][STRAT]
        self.assertEqual((row["halted"]["reason"], row["keys_set"]), ("manual", ["api"]))
        b = app.leader_control({"strategy": STRAT, "action": "stats"})["bundle"]
        self.assertTrue(app.verify_stats({"bundle": b})["valid"])

"""Mandatory expiry for new managed entries."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from bridge import trade_spec as T
from bridge.core import Bridge
from bridge.hifas import HifasSource
from bridge.ledger import Ledger
from bridge.policy import attach_approval
from bridge.copy_trade import FollowerCopyRunner
from bridge.trade_engine import Store, TradeEngine
from bridge.trade_router import compose
from bridge.trade_sim import SimTradeAdapter, SimVenue
from bridge.transport import TransportError
import test_managed_trades as M


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


class ComposeExpiryTests(unittest.TestCase):
    def test_new_entries_default_to_30_minutes(self):
        limit = {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "price": 99000,
                 "stop_loss": 98000, "risk_pct": 1}
        for order in (M.OPEN, limit, T.encode(M.OPEN)):
            r = compose({}, {"order": order}, clock=lambda: 1700000000)
            self.assertEqual(r["event"]["expires_at"], 1700001800)
            self.assertIn("x=1700001800", r["record"])

    def test_explicit_expiry_is_preserved(self):
        r = compose({}, {"order": {**M.OPEN, "expires_at": 1700000600}}, clock=lambda: 1700000000)
        self.assertEqual(r["event"]["expires_at"], 1700000600)

    def test_expiry_cannot_be_disabled_or_be_in_the_past(self):
        for value in (None, 0, -1, "", False, "never"):
            with self.subTest(value=value):
                self.assertEqual(M.code(compose, {}, {"order": {**M.OPEN, "expires_at": value}}), "blocked_risk")
        r = M.code(lambda: compose({}, {"order": {**M.OPEN, "expires_at": 1699999999}}, clock=lambda: 1700000000))
        self.assertEqual(r, "blocked_expired")

    def test_management_events_do_not_get_default_expiry(self):
        for event in ({"action": "close", "ref": "t1", "close_pct": 100},
                      {"action": "move_stop", "ref": "t1", "stop_loss": "breakeven"},
                      {"action": "cancel_entry", "ref": "t1"}):
            self.assertNotIn("expires_at", compose({}, {"order": event})["event"])


class ExpiryFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = M.Source()
        self.now = 1700000000.0
        self.count = 0

    def ledger(self, c):
        self.count += 1
        l = Ledger(Path(self.tmp.name) / str(self.count), "live", c)
        self.addCleanup(l.db.close)
        return l

    def follower(self):
        c = M.copy_cfg()
        return FollowerCopyRunner(c, self.src, self.ledger(c), {M.FUT: SimTradeAdapter()},
                                  env={"BRIDGE_ENABLED": "true"}, live=True, clock=lambda: self.now)

    def publish(self, event, req="t1", age=None, service=M.STRAT):
        self.src.put(event, req, service=service)
        st = self.src.states[service]
        meta = dict(st.approval)
        if age is not None:
            meta["updated_at"] = iso(self.now - age)
        self.src.states[service] = attach_approval(dict(st), meta)

    def stored(self, ledger, strategy, account, req="t1"):
        return Store(ledger).get(strategy, req, account)

    def test_default_stored_and_position_can_be_closed_later(self):
        f = self.follower()
        self.publish(M.OPEN, age=600)
        self.assertEqual(f.sync_strategy(M.STRAT)["decision"], "applied")
        t = self.stored(f.ledger, M.STRAT, "follower_self")
        self.assertEqual(t["spec"]["expires_at"], 1700001200)
        self.now += 7200
        self.publish({"action": "close", "ref": "t1", "close_pct": 100}, "t2")
        self.assertEqual(f.sync_strategy(M.STRAT)["trade_status"], "closed")

    def test_all_routes_reject_stale_entries_and_store_default(self):
        routing = M.RoutingTests("test_direct_and_mirror")
        for route in ("copy", "mirror", "direct"):
            for stale in (False, True):
                with self.subTest(route=route, stale=stale):
                    self.src = M.Source()
                    if route == "copy":
                        f = self.follower()
                        ledger, strategy, account = f.ledger, M.STRAT, "follower_self"
                        sync = lambda: f.sync_strategy(M.STRAT)
                    else:
                        c = routing.sub_cfg()
                        ledger = self.ledger(c)
                        strategy = M.STRAT if route == "mirror" else "servicio_a"
                        account = "a" if route == "mirror" else "direct"
                        ads = {s: SimTradeAdapter() for s in ("servicio_a", "servicio_b")}
                        br = Bridge(c, self.src, ledger, ads, env={"BRIDGE_ENABLED": "true"}, live=True,
                                    clock=lambda: self.now)
                        sync = lambda: br.sync(strategy)
                    self.publish(M.OPEN, age=1801 if stale else 1800, service=strategy)
                    out = sync()
                    if route == "mirror":
                        out = out["results"][0]
                    t = self.stored(ledger, strategy, account)
                    if stale:
                        self.assertEqual(out["decision"], "blocked_expired", out)
                        self.assertIsNone(t)
                    else:
                        self.assertEqual(out["decision"], "applied", out)
                        self.assertEqual(t["spec"]["expires_at"], self.now)

    def test_explicit_expiry(self):
        for delta, expected in ((-1, "blocked_expired"), (60, "applied")):
            with self.subTest(delta=delta):
                f = self.follower()
                self.publish({**M.OPEN, "expires_at": int(self.now) + delta}, age=0)
                self.assertEqual(f.sync_strategy(M.STRAT)["decision"], expected)
                t = self.stored(f.ledger, M.STRAT, "follower_self")
                if expected == "applied":
                    self.assertEqual(t["spec"]["expires_at"], int(self.now) + delta)

    def test_retry_does_not_extend_default(self):
        f = self.follower()
        v = f.adapters[M.FUT].trade_venue
        self.publish(M.OPEN)
        with patch.object(v, "equity", side_effect=TransportError(None, "down")):
            self.assertEqual(f.sync_strategy(M.STRAT)["decision"], "blocked_source")
        self.now += 1801
        self.assertEqual(f.sync_strategy(M.STRAT)["decision"], "blocked_expired")
        self.assertIsNone(self.stored(f.ledger, M.STRAT, "follower_self"))

    def test_expires_during_preparation(self):
        f = self.follower()
        v = f.adapters[M.FUT].trade_venue
        self.publish(M.OPEN)
        real = v.price

        def slow(*a, **kw):
            self.now += 1801
            return real(*a, **kw)
        with patch.object(v, "price", side_effect=slow):
            self.assertEqual(f.sync_strategy(M.STRAT)["decision"], "blocked_expired")
        self.assertIsNone(self.stored(f.ledger, M.STRAT, "follower_self"))

    def test_invalid_server_time_blocks_default_entry(self):
        f = self.follower()
        self.publish(M.OPEN)
        st = self.src.states[M.STRAT]
        self.src.states[M.STRAT] = attach_approval(dict(st), {**st.approval, "updated_at": "invalid"})
        self.assertEqual(f.sync_strategy(M.STRAT)["decision"], "blocked_integrity")

    def test_direct_engine_applies_default_and_leaves_management_available(self):
        c = M.copy_cfg()
        l = self.ledger(c)
        v = SimVenue("binance_futures")
        e = TradeEngine(l, v, M.STRAT, "acct", M.FUT, {}, {"mode": "risk_pct"}, {}, lambda: self.now)
        self.assertEqual(e.execute("t1", T.normalize(M.OPEN))["decision"], "applied")
        self.assertEqual(Store(l).get(M.STRAT, "t1", "acct")["spec"]["expires_at"], 1700001800)

    def test_hifas_sources_provide_publication_time(self):
        c = M.copy_cfg()
        self.publish(M.OPEN)
        value = dict(self.src.states[M.STRAT])
        published = iso(self.now)

        class Reader:
            def request(s, method, url, headers=None, body=None):
                return {**{k: c[k] for k in ("organization_id", "place_id", "tool_id", "tool_version", "definition_hash")},
                        "semantic_version": "5.0.0", "fee_esporas": 0, "read_only": True,
                        "state": {M.STRAT: {"value": value, "updated_at": published,
                                           "proposed_by": M.OWNER, "confirmed_by": M.OWNER, "approvals": [M.OWNER]}}}
        src = HifasSource(c, "hbr_" + "T" * 43, Reader())
        self.assertEqual(src.read(M.STRAT).published_at, self.now)

        class Agent:
            def request(s, method, url, headers=None, body=None):
                return {"ok": True, **{k: c[k] for k in ("place_id",)},
                        "output": {"result": {"service": M.STRAT, "version": "5.0.0", "organization_id": M.ORG,
                                              "state_scope": "organization", "current_state": value},
                                   "fee_paid_esporas": 0, "state_writes": 0, "updated_at": published,
                                   "proposed_by": M.OWNER, "confirmed_by": M.OWNER},
                        "fee_paid_esporas": 0}
        src = HifasSource(c, "agent-test-key", Agent())
        with patch.object(src, "verify", return_value=True), patch("bridge.hifas.check_pin"):
            self.assertEqual(src.read(M.STRAT).published_at, self.now)


if __name__ == "__main__":
    unittest.main()

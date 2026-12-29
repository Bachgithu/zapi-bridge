"""Exchange-side SL/TP, leader modifications, trading profiles and follower guards."""
import copy
import http.client
import json
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bridge import trade_spec as T
from bridge.adapters import DryRunAdapter
from bridge.app import App
from bridge.copy_trade import FollowerCopyRunner
from bridge.core import Bridge
from bridge.hifas import HifasSource
from bridge.ledger import Ledger
from bridge.policy import attach_approval
from bridge.security import Blocked, check_pin, sanitize_record, validate_config
from bridge.trade_engine import TradeEngine
from bridge.trade_router import compose
from bridge.trade_sim import SimTradeAdapter, SimVenue
from bridge.transport import TransportError
from bridge.web import LocalServer

OWNER, TRADER, TRADER2, FOLLOWER = ("ag_" + c * 16 for c in "1234")
ORG, STRAT, FUT = "org_1234567890abcd", "servicio_strat", "servicio_binance_futures"
OPEN = {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "entry_price": 100000, "stop_loss": 98000,
        "risk_pct": 2, "take_profits": [[102000, 50], [104000, 30], [106000, 20]]}


class Source:
    def __init__(self):
        self.states = {}

    def put(self, record, req, who=OWNER, service=STRAT, skip=0, objective="crear"):
        raw = record if isinstance(record, str) else T.encode(record)
        prev = (self.states.get(service) or {}).get("revision", 0) + skip
        ob = {"service": service, "revision": prev + 1, "request_id": req, "objective": objective, "record": raw,
              "present": True, "previous_revision": prev, "previous_record": "(ausente)", "action_applied": "crear"}
        self.states[service] = attach_approval(
            {"service": service, "present": True, "revision": prev + 1, "record": raw,
             "last_confirmed_request_id": req, "outbox": ob},
            {"proposed_by": who, "confirmed_by": who, "approvals": [who]})

    def read(self, s):
        return self.states.get(s)


def cfg(agent=FOLLOWER, adapters=None, **extra):
    adapters = adapters or {FUT: {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"],
                                  "max_notional_usdt": 100000, "max_leverage": 10, "test_mode": True}}
    return {"packaged": True, "agent_id": agent, "organization_id": ORG, "place_id": "pl_1234567890abcd",
            "tool_id": "ht_1234567890abcd", "tool_version": 1, "definition_hash": "a" * 64,
            "services": list(adapters), "service_adapters": adapters, "max_writes_per_minute": 10, **extra}


def copy_cfg(profiles=None, **c):
    out = cfg(copy_trading={"leader_agent_id": OWNER, "strategies": {STRAT: {
        "target_service": FUT, "sizing_mode": "risk_pct", "max_risk_pct": 3, **c}}})
    out["services"].append(STRAT)
    if profiles:
        out["trading_profiles"] = profiles
    return out


def code(fn, *a, **kw):
    try:
        r = fn(*a, **kw)
        return r["decision"] if isinstance(r, dict) and "decision" in r else r
    except Blocked as e:
        return e.decision


class SpecTests(unittest.TestCase):
    def test_roundtrip_all_actions_fit_hel(self):
        evs = [{**OPEN, "type": "LIMIT", "price": "100000.5", "entry_price": None, "post_only": True,
                "time_in_force": "GTC", "leverage": 5, "margin_mode": "isolated", "trigger_type": "mark",
                "auto_breakeven": 1, "trailing": {"callback_pct": 1.5, "activation_price": 103000},
                "on_unsupported": "skip", "expires_at": 1800000000},
               {"action": "close", "ref": "t1", "close_pct": 50}, {"action": "cancel_entry", "ref": "t1"},
               {"action": "modify_entry", "ref": "t1", "price": 99000, "take_profits": []},
               {"action": "move_stop", "symbol": "PF_XBTUSD", "stop_loss": "breakeven", "breakeven_offset_bps": 5},
               {"action": "modify_tp", "ref": "t1", "tp_index": 2, "price": 1},
               {"action": "set_trailing", "ref": "t1", "trailing": False}]
        for e in evs:
            w = T.encode(e)
            self.assertLessEqual(len(w), 200)
            self.assertEqual(T.parse(w), T.normalize(e))

    def test_aliases_and_validation(self):
        e = T.normalize({**OPEN, "workingType": "MARK_PRICE", "margin_mode": "CROSSED"})
        self.assertEqual((e["trigger_type"], e["margin_mode"]), ("mark", "cross"))
        e = T.normalize({"symbol": "X/USD", "side": "buy", "timeInForce": "GTX", "price": 5, "take_profit": 6})
        self.assertEqual((e["post_only"], e["take_profits"]), (True, [{"price": "6", "pct": "100"}]))
        for bad in ({**OPEN, "take_profits": [[1, 60], [2, 50]]}, {**OPEN, "x": 1}, {**OPEN, "action": []},
                    {**OPEN, "stop_loss": "NaN"}, {**OPEN, "trigger_type": "mid"}, {"action": "close", "close_pct": 5},
                    {"action": "modify_tp", "ref": "a"}, {**OPEN, "post_only": True, "time_in_force": "IOC"}):
            self.assertEqual(code(T.normalize, bad), "blocked_risk", bad)
        for bad in ("zt1;q", "zt1;o;s=AA;s=BB", "zt1;o;zz=1", "zt1;o;<x>", "{" + " " * 300 + "}"):
            self.assertEqual(code(T.parse, bad), "blocked_sanitizer")

    def test_split_sums_exactly(self):
        for total in ("0.007", "1", "123.457"):
            parts = T.split_quantities(total, [33, 33, 34], "0.001")
            self.assertEqual(sum(q for _, q in parts), Decimal(total))
        parts = T.split_quantities("0.004", [50, 25, 25], "0.001", lambda i, q: q < Decimal("0.002"))
        self.assertEqual(sum(q for _, q in parts), Decimal("0.004"))
        self.assertEqual(T.split_quantities("1", [50], "0.1"), [(0, Decimal("0.5"))])

    def test_profile_order_of_precedence(self):
        c = {"trading_profiles": {STRAT: {"leverage": 2, "margin_mode": "cross", "trigger_type": "last"},
                                  OWNER: {"leverage": 4, "trigger_type": "mark", "entry_type": "LIMIT",
                                          "post_only": True, "tp_split": [60, 40]}}}
        p = T.profile_for(c, STRAT, OWNER)
        e = T.apply_profile(T.normalize({"symbol": "BTCUSDT", "side": "BUY", "entry_price": 10,
                                         "take_profits": [11, 12], "trigger_type": "index"}), p)
        self.assertEqual([e[k] for k in ("leverage", "margin_mode", "trigger_type", "type", "price", "post_only")],
                         [4, "cross", "index", "LIMIT", "10", True])
        self.assertEqual([t["pct"] for t in e["take_profits"]], ["60", "40"])
        e = T.apply_profile(T.normalize({"symbol": "BTCUSDT", "side": "BUY", "price": 10, "time_in_force": "IOC"}), p)
        self.assertNotIn("post_only", e)
        for bad in ({"tp_split": [80, 30]}, {"trailing": {"callback_pct": 1, "activation_price": 5}}, {"api": 1}):
            self.assertEqual(code(T.check_profile, bad), "blocked_risk")
        self.assertEqual(code(validate_config, cfg(trading_profiles={"bob": {}})), "blocked_allowlist")

    def test_guards_only_tighten(self):
        g = {"breakeven_after_tp": 1, "max_trailing_pct": 1, "fallback_trailing_pct": 0.8}
        T.check_guards(g, "x")
        for extra in ({"auto_breakeven": 0, "trailing": False}, {"auto_breakeven": 3, "trailing": 5}):
            e = T.apply_profile(T.normalize({**OPEN, **extra}), {})
            T.apply_guards(e, g, "futures")
            self.assertEqual(e["auto_breakeven"], 1)
            self.assertLessEqual(Decimal(e["trailing"]["callback_pct"]), 1)
        e = T.apply_profile(T.normalize({**OPEN, "trailing": 0.5}), {})
        T.apply_guards(e, g, "futures")
        self.assertEqual(e["trailing"]["callback_pct"], "0.5")

    def test_compose_bakes_profile(self):
        c = {"trading_profiles": {OWNER: {"leverage": 5, "margin_mode": "isolated", "trigger_type": "mark",
                                          "auto_breakeven": 1}}}
        r = compose(c, {"order": {"symbol": "BTCUSDT", "side": "BUY", "risk_pct": 1, "stop_loss": 9},
                        "trader": OWNER, "adapter": "binance_spot"})
        self.assertEqual(r["event"]["margin_mode"], "isolated")
        self.assertNotIn("auto_breakeven", r["event"])
        self.assertEqual(len(r["warnings"]), 3)
        self.assertIn("leverage", T.apply_profile(r["event"], {})["_from_profile"])


class EngineCase(unittest.TestCase):
    kind = "binance_futures"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Ledger(self.tmp.name, "live", cfg())
        self.addCleanup(self.ledger.db.close)
        self.now = 1700000000.0
        self.n = 0
        self.make()

    def make(self, kind=None, guards=None, caps=None):
        self.v = SimVenue(kind or self.kind)
        self.e = TradeEngine(self.ledger, self.v, STRAT, "acct", FUT, {"_follower": True} if guards is None else guards,
                             {"mode": "risk_pct", "max_pct": 3}, caps, lambda: self.now)

    def run_ev(self, ev, req=None, profile=None):
        self.n += 1
        return self.e.execute(req or f"r{self.n}", T.normalize(ev), profile)

    def fails(self, ev):
        return code(self.run_ev, ev)

    def open(self, **kw):
        r = self.run_ev({k: v for k, v in {**OPEN, **kw}.items() if v is not None}, "t1")
        self.assertEqual(r["decision"], "applied", r)
        return r

    def live(self, kind):
        return self.v.open_orders("BTCUSDT", kind)

    def stop(self):
        s = self.live("stop")
        self.assertEqual(len(s), 1)
        return s[0]["stop"]

    def mon(self):
        return [m["decision"] for m in self.e.monitor()]


class FuturesTests(EngineCase):
    def test_open_places_protection(self):
        r = self.open(leverage=5, margin_mode="isolated", trigger_type="mark")
        self.assertEqual(r["quantity"], "0.1")  # 2% of 10000 / 2000
        self.assertEqual(self.v.margin["BTCUSDT"], ("isolated", 5))
        self.assertEqual(self.stop(), "98000")
        self.assertEqual(sum(Decimal(o["qty"]) for o in self.live("take_profit")), Decimal("0.1"))
        algo = [p for _, path, p in self.v.requests if path == "/fapi/v1/algoOrder"]
        self.assertEqual({p["workingType"] for p in algo}, {"MARK_PRICE"})
        self.assertEqual(self.fails(OPEN), "blocked_trade_active")
        self.assertEqual(code(self.run_ev, OPEN, "t1"), "blocked_replay")
        legs = self.ledger.db.execute("SELECT leg FROM trade_legs WHERE strategy=? AND request_id='t1'", (STRAT,))
        self.assertEqual({x[0] for x in legs}, {"entry", "sl", "tp1", "tp2", "tp3"})

    def test_short(self):
        self.open(side="SELL", stop_loss=102000, take_profits=[98000])
        self.v.move("BTCUSDT", 99000)
        self.run_ev({"action": "move_stop", "ref": "t1", "stop_loss": "be"})
        self.assertEqual(self.stop(), "100000")
        self.assertEqual(self.fails({"action": "move_stop", "ref": "t1", "stop_loss": 101000}), "blocked_stop_loosening")

    def test_stop_failure_closes(self):
        self.v.fail.add("stop")
        self.assertEqual(self.run_ev(OPEN)["decision"], "blocked_protection_failed")
        self.assertEqual(self.v.position("BTCUSDT"), 0)
        self.assertEqual(self.v.open_orders(), [])

    def test_failed_emergency_is_retried(self):
        self.v.fail |= {"stop", lambda o: o.get("role") == "exit"}
        self.assertEqual(self.run_ev(OPEN)["decision"], "blocked_emergency_close_failed")
        self.v.fail.clear()
        self.assertEqual(self.mon(), ["blocked_protection_failed"])
        self.assertEqual(self.v.position("BTCUSDT"), 0)

    def test_missing_stop_on_exchange_closes(self):
        self.open()
        self.live("stop")[0]["state"] = "cancelled"
        self.assertEqual(self.mon(), ["blocked_protection_failed"])
        self.assertEqual(self.v.open_orders(), [])

    def test_stop_hit_cleans_up(self):
        self.open()
        self.v.move("BTCUSDT", 97000)
        self.assertEqual(self.mon(), ["trade_closed"])
        self.assertEqual(self.v.open_orders(), [])

    def test_checks(self):
        self.make(caps={"codes": {"risk": "blocked_follower_risk_cap", "leverage": "lev"}, "leverage": 3})
        self.assertEqual(self.fails({**OPEN, "stop_loss": None}), "blocked_stop_loss_required")
        self.assertEqual(self.fails({**OPEN, "risk_pct": 4}), "blocked_follower_risk_cap")
        self.assertEqual(self.fails({**OPEN, "leverage": 4}), "lev")
        self.assertEqual(code(self.run_ev, OPEN, None, {"leverage": 9}), "lev")
        self.assertEqual(self.fails({**OPEN, "entry_price": 110000}), "blocked_price_deviation")
        self.assertEqual(self.fails({**OPEN, "expires_at": 1000}), "blocked_expired")
        self.assertEqual(self.fails({**OPEN, "stop_loss": 101000}), "blocked_risk")
        self.assertEqual(self.fails({**OPEN, "trigger_type": "index"}), "blocked_unsupported")
        self.v.positions["BTCUSDT"] = Decimal(1)
        self.assertEqual(self.fails(OPEN), "blocked_foreign_position")
        self.assertEqual(self.v.requests, [])

    def test_unsupported_skip(self):
        r = self.run_ev(T.normalize(OPEN), "t1", {"trigger_type": "index"})
        self.assertEqual(r["decision"], "applied")
        self.assertIn("trigger_type", r["notes"][0])

    def test_pending_entry_lifecycle(self):
        r = self.open(type="LIMIT", price=99500, entry_price=None, post_only=True)
        self.assertEqual(r["trade_status"], "pending")
        self.assertEqual(self.live("stop"), [])
        self.run_ev({"action": "modify_entry", "ref": "t1", "price": 99000})
        self.assertEqual([o["price"] for o in self.live("limit")], ["99000"])
        self.run_ev({"action": "move_stop", "ref": "t1", "stop_loss": 98500})
        self.v.move("BTCUSDT", 99000)
        self.assertEqual(self.mon(), ["trade_opened"])
        self.assertEqual(self.stop(), "98500")
        self.assertEqual(self.live("stop")[0]["qty"], "0.2")
        self.assertEqual(self.fails({"action": "cancel_entry", "ref": "t1"}), "skipped_not_pending")

    def test_cancel_and_ioc(self):
        self.open(type="LIMIT", price=99000, entry_price=None)
        self.assertEqual(self.run_ev({"action": "cancel_entry", "symbol": "BTCUSDT"})["trade_status"], "cancelled")
        r = self.run_ev({**OPEN, "type": "LIMIT", "price": 99000, "time_in_force": "IOC"})
        self.assertEqual(r["decision"], "skipped_not_filled")

    def test_partial_fill_protected(self):
        self.open(type="LIMIT", price=99000, entry_price=None)
        o = self.live("limit")[0]
        o.update(filled="0.05", avg="99000")
        self.v.positions["BTCUSDT"] = Decimal("0.05")
        self.assertEqual(self.mon(), ["trade_opened"])
        self.assertEqual(self.live("stop")[0]["qty"], "0.05")
        self.assertEqual(self.live("limit"), [])

    def test_auto_breakeven_and_moves(self):
        self.open(auto_breakeven=1, breakeven_offset_bps=10)
        self.v.move("BTCUSDT", 102000)
        self.assertEqual(self.mon(), ["trade_breakeven"])
        self.assertEqual((self.stop(), self.live("stop")[0]["qty"]), ("100100", "0.05"))
        self.assertEqual(self.fails({"action": "move_stop", "ref": "t1", "stop_loss": 103000}), "blocked_risk")
        self.v.fail.add("stop")
        r = self.run_ev({"action": "move_stop", "ref": "t1", "stop_loss": 101000})
        self.assertEqual((r["decision"], self.stop()), ("blocked_exchange_rejected", "100100"))

    def test_loosening_opt_in(self):
        self.make(guards={"allow_stop_loosening": True}, caps={"max_risk_pct": 3})
        self.open()
        self.assertEqual(self.fails({"action": "move_stop", "ref": "t1", "stop_loss": 96000}), "blocked_risk")
        self.run_ev({"action": "move_stop", "ref": "t1", "stop_loss": 97500})
        self.assertEqual(self.stop(), "97500")

    def test_close_position_mode(self):
        self.open(sl_mode="close_position", take_profits=None)
        self.assertTrue(self.live("stop")[0]["close_position"])
        self.run_ev({"action": "move_stop", "ref": "t1", "stop_loss": 99000})
        self.assertEqual(self.stop(), "99000")
        self.assertEqual(self.mon(), [])

    def test_modify_tp(self):
        self.open()
        self.run_ev({"action": "modify_tp", "ref": "t1", "tp_index": 2, "price": 105000})
        self.assertEqual(sorted(o["stop"] for o in self.live("take_profit")), ["102000", "105000", "106000"])
        self.run_ev({"action": "modify_tp", "ref": "t1", "take_profits": [110000]})
        self.assertEqual([(o["stop"], o["qty"]) for o in self.live("take_profit")], [("110000", "0.1")])

    def test_trailing(self):
        self.open(trailing={"callback_pct": 1, "activation_price": 103000})
        self.assertEqual(self.live("trailing")[0]["activation"], "103000")
        self.run_ev({"action": "set_trailing", "ref": "t1", "trailing": 0.5})
        self.assertEqual([o["callback"] for o in self.live("trailing")], ["0.5"])
        self.assertEqual(self.fails({"action": "set_trailing", "ref": "t1", "trailing": False}), "blocked_stop_loosening")
        self.assertEqual(self.fails({"action": "set_trailing", "ref": "t1", "trailing": 30}), "blocked_unsupported")
        self.v.move("BTCUSDT", 101000)
        self.v.move("BTCUSDT", 100400)
        self.assertEqual(self.mon(), ["trade_closed"])

    def test_close(self):
        self.open()
        self.assertEqual(self.run_ev({"action": "close", "ref": "t1", "close_pct": 50})["quantity"], "0.05")
        self.assertEqual(self.live("stop")[0]["qty"], "0.05")
        self.assertEqual(sum(Decimal(o["qty"]) for o in self.live("take_profit")), Decimal("0.05"))
        self.run_ev({"action": "close", "ref": "t1", "close_pct": 100})
        self.assertEqual((self.v.position("BTCUSDT"), self.v.open_orders()), (0, []))
        self.assertEqual(self.fails({"action": "close", "ref": "t1", "close_pct": 100}), "skipped_no_position")

    def test_uncertain_entry_reconciled(self):
        real = self.v.place

        def flaky(o):
            r = real(o)
            if o["leg"] == "entry":
                raise TransportError(None, "timeout")
            return r
        self.v.place = flaky
        self.assertEqual(self.run_ev(OPEN)["decision"], "blocked_uncertain")
        self.assertEqual(self.mon(), ["trade_protected"])
        self.assertEqual(self.stop(), "98000")

    def test_kraken_limits(self):
        self.make("kraken_futures")
        self.assertEqual(self.fails({**OPEN, "trailing": {"callback_pct": 1, "activation_price": 103000}}),
                         "blocked_unsupported")
        self.open(trigger_type="index", margin_mode="cross", leverage=3, trailing=1)
        puts = [p for m, _, p in self.v.requests if m == "PUT"]
        self.assertEqual(puts, [{"symbol": "BTCUSDT", "maxLeverage": 3, "marginMode": "cross"}])
        self.assertIn("index", {p.get("triggerSignal") for _, _, p in self.v.requests})


class SpotTests(EngineCase):
    kind = "binance_spot"

    def run_ev(self, ev, req=None, profile=None):
        if "risk_pct" in ev:
            ev = {**ev, "risk_pct": 1}
        return super().run_ev(ev, req, profile)

    def flow(self):
        r = self.open(auto_breakeven=1)
        self.assertEqual(sum(Decimal(o["qty"]) for o in self.live("oco")), Decimal(r["quantity"]))
        self.v.move("BTCUSDT", 102000)
        self.assertEqual(self.mon(), ["trade_breakeven"])
        self.assertEqual({o["stop"] for o in self.live("oco")}, {"100000"})
        self.assertEqual(self.run_ev({"action": "close", "ref": "t1", "close_pct": 40})["decision"], "applied")
        self.assertEqual(self.v.base_free("BTCUSDT"), 0)
        self.assertEqual(self.run_ev({"action": "modify_tp", "ref": "t1", "take_profits": [[110000, 50]]})["decision"], "applied")
        self.assertEqual(len(self.live("stop")), 1)
        self.run_ev({"action": "close", "ref": "t1", "close_pct": 100})
        self.assertEqual((self.v.position("BTCUSDT"), self.v.open_orders()), (0, []))

    def test_binance(self):
        self.flow()

    def test_kraken(self):
        self.make("kraken_spot")
        self.flow()

    def test_limits(self):
        self.assertEqual(self.fails({**OPEN, "side": "SELL"}), "blocked_unsupported")
        self.assertEqual(self.fails({**OPEN, "leverage": 3}), "blocked_unsupported")
        self.assertEqual(self.fails({**OPEN, "trailing": 5}), "blocked_unsupported")  # wider than the 2% stop
        r = self.run_ev(OPEN, "t1", {"leverage": 3, "margin_mode": "cross", "trigger_type": "mark"})
        self.assertEqual((r["decision"], len(r["notes"])), ("applied", 3))

    def test_trailing_and_failure(self):
        self.v.fail |= {"oco", "stop"}
        self.assertEqual(self.run_ev(OPEN)["decision"], "blocked_protection_failed")
        self.v.fail = {"oco"}
        self.open()
        self.assertEqual(self.live("stop")[0]["qty"], "0.05")
        self.run_ev({"action": "set_trailing", "ref": "t1", "trailing": 1})
        self.assertEqual(len(self.live("trailing")), 1)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Source()

    def ledger(self, c, name="a", mode="live"):
        l = Ledger(Path(self.tmp.name) / name, mode, c)
        self.addCleanup(l.db.close)
        return l

    def follower(self, c, name="a", ad=None):
        ad = ad or SimTradeAdapter()
        return FollowerCopyRunner(c, self.src, self.ledger(c, name), {FUT: ad}, env={"BRIDGE_ENABLED": "true"}, live=True)

    def test_profile_and_guards_per_follower(self):
        prof = {OWNER: {"margin_mode": "cross", "trigger_type": "mark", "leverage": 5, "tp_split": [70, 30]}}
        a = self.follower(copy_cfg(prof), "a")
        b = self.follower(copy_cfg(prof, allowed_margin_modes=["isolated"]), "b")
        c = self.follower(copy_cfg(prof, max_leverage=3), "c")
        self.src.put({**OPEN, "take_profits": [102000, 104000]}, "t1")
        r = a.sync_strategy(STRAT)
        v = a.adapters[FUT].trade_venue
        self.assertEqual(v.margin["BTCUSDT"], ("cross", 5))
        self.assertIn("margin_mode", r["from_profile"])
        self.assertEqual([o["qty"] for o in v.open_orders(kind="take_profit")], ["0.07", "0.03"])
        self.assertEqual(b.sync_strategy(STRAT)["decision"], "blocked_follower_guard")
        self.assertEqual(c.sync_strategy(STRAT)["decision"], "blocked_follower_leverage_cap")
        self.assertEqual(a.sync_strategy(STRAT)["decision"], "skipped_already_copied")
        self.src.put({"action": "move_stop", "ref": "t1", "stop_loss": 99000}, "t2")
        self.assertEqual(a.sync_strategy(STRAT)["stop_loss"], "99000")
        self.assertEqual(b.sync_strategy(STRAT)["decision"], "skipped_no_position")
        self.src.put({"action": "close", "ref": "t1", "close_pct": 100}, "t3", skip=2)
        a.sync_strategy(STRAT)
        self.assertIn("blocked_gap", a.ledger.audit_path.read_text())

    def test_unprotected_adapter_fails_closed(self):
        self.src.put(OPEN, "t1")
        r = self.follower(copy_cfg(), ad=object())
        self.assertEqual(r.sync_strategy(STRAT)["decision"], "blocked_risk")

    def test_transient_error_retried(self):
        f = self.follower(copy_cfg())
        v = f.adapters[FUT].trade_venue
        self.src.put(OPEN, "t1")
        with patch.object(v, "equity", side_effect=TransportError(None, "down")):
            self.assertEqual(f.sync_strategy(STRAT)["decision"], "blocked_source")
        self.assertEqual(f.sync_strategy(STRAT)["decision"], "applied")

    def sub_cfg(self):
        a = {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100000, "max_leverage": 10}
        agents = {TRADER: {"role": "trader", "max_leverage": 4, "allowed_sides": ["BUY"]}, TRADER2: {"role": "trader"}}
        return cfg(OWNER, {"servicio_a": a, "servicio_b": dict(a), STRAT: dict(a)}, owner_agent_id=OWNER,
                   trading_profiles={TRADER: {"margin_mode": "isolated", "trigger_type": "mark", "leverage": 3},
                                     TRADER2: {"margin_mode": "cross", "trigger_type": "last", "leverage": 2}},
                   subaccounts={"a": {"services": ["servicio_a"], "managed_trades": True, "agents": agents,
                                      "mirror_strategies": {STRAT: {"target_service": "servicio_a", "sizing_mode": "risk_pct",
                                                                    "risk_pct": 1, "max_trailing_pct": 1}}},
                                "b": {"services": ["servicio_b"], "agents": agents}})

    def test_direct_and_mirror(self):
        c = self.sub_cfg()
        ads = {s: SimTradeAdapter() for s in ("servicio_a", "servicio_b")}
        br = Bridge(c, self.src, self.ledger(c), ads, env={"BRIDGE_ENABLED": "true"}, live=True)
        va, vb = ads["servicio_a"].trade_venue, ads["servicio_b"].trade_venue
        send = lambda s, ev, req, who: (self.src.put(ev, req, who, s), br.sync(s))[1]
        self.assertEqual(send("servicio_a", json.dumps({"symbol": "BTCUSDT", "side": "BUY", "quantity": "0.01"}), "d0", TRADER)
                         ["decision"], "blocked_stop_loss_required")
        self.assertEqual(send("servicio_a", {**OPEN, "leverage": 6}, "d1", TRADER)["decision"], "blocked_trader_leverage_cap")
        self.assertEqual(send("servicio_a", OPEN, "d2", TRADER)["decision"], "applied")
        self.assertEqual(va.margin["BTCUSDT"], ("isolated", 3))
        self.assertEqual(send("servicio_b", {**OPEN, "trigger_type": "mark"}, "d3", TRADER2)["decision"], "applied")
        self.assertEqual(vb.margin["BTCUSDT"], ("cross", 2))
        self.assertEqual(vb.open_orders(kind="stop")[0]["trigger"], "mark")
        r = send("servicio_a", {"action": "close", "ref": "d2", "side": "SELL", "close_pct": 100}, "d4", TRADER)
        self.assertEqual(r["trade_status"], "closed")
        self.assertEqual(br.sync("servicio_a")["decision"], "skipped_already_synced")
        r = send(STRAT, {**OPEN, "auto_breakeven": 1, "trailing": 3}, "m1", TRADER)
        self.assertEqual(r["results"][0]["quantity"], "0.05")
        self.assertEqual(va.open_orders(kind="trailing")[0]["callback"], "1")
        va.move("BTCUSDT", 102500)
        self.assertEqual([m["decision"] for m in br.monitor()], ["trade_breakeven"])

    def test_classic_orders_untouched(self):
        c = cfg()
        raw = '{"symbol":"BTCUSDT","side":"BUY","type":"MARKET","quantity":"0.1"}'
        self.assertNotIn("action", sanitize_record(FUT, raw, c))
        self.assertEqual(sanitize_record(FUT, raw[:-1] + ',"stop_loss":1}', c)["action"], "open")
        k = cfg(adapters={"servicio_k": {"adapter": "kraken_futures", "allowed_symbols": ["PF_XBTUSD"]}})
        e = sanitize_record("servicio_k", '{"symbol":"PF_XBTUSD","side":"buy","orderType":"mkt","size":1,"stop_loss":5}', k)
        self.assertEqual((e["type"], e["quantity"]), ("MARKET", "1"))
        check_pin(c, c["place_id"], {**c, "semantic_version": "5.0.0"})

    def test_dry_run_preview(self):
        c = copy_cfg()
        ad = DryRunAdapter(FUT, c)
        br = Bridge(c, self.src, self.ledger(c, mode="dry-run"), {FUT: ad}, env={}, live=False)
        self.src.put({**OPEN, "type": "LIMIT", "price": 99000, "margin_mode": "isolated"}, "t1")
        self.assertEqual(br.sync(STRAT)["trade_status"], "open")
        self.assertIn("/fapi/v1/marginType", [o["url"] for o in ad.operations])
        self.src.put({"action": "move_stop", "ref": "t1", "stop_loss": "breakeven"}, "t2")
        self.assertEqual(br.sync(STRAT)["decision"], "applied")


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Source()
        self.c = copy_cfg()
        c, src = self.c, self.src

        class Reader:
            def request(s, method, url, headers=None, body=None):
                svc = parse_qs(urlsplit(url).query).get("service", [""])[0]
                st = src.read(svc)
                return {**{k: c[k] for k in ("organization_id", "place_id", "tool_id", "tool_version", "definition_hash")},
                        "semantic_version": "5.0.0", "fee_esporas": 0, "read_only": True,
                        "state": {svc: {"value": dict(st), **st.approval}} if st else {}}
        self.app = App(Path(self.tmp.name), transport=Reader(), process_env={})
        self.addCleanup(self.app.close)

    def test_cycle(self):
        c = copy.deepcopy(self.c)
        ct = c.pop("copy_trading")
        c["services"].remove(STRAT)
        self.app.save_config(c)
        self.app.save_copy_trading(ct)
        self.assertIn(STRAT, self.app.load_config()["services"])
        self.app.set_secret("hifas", "hbr_" + "T" * 43)
        self.app.set_secret("binance_key", "A" * 40)
        self.app.set_secret("binance_secret", "B" * 40)
        self.src.put(OPEN, "t1")
        out = self.app.run_once(live=False)
        self.assertIn("applied", [r["decision"] for r in out["results"]], out)
        self.assertTrue(out["operations"])
        self.app.activate()
        v = SimVenue()
        with patch("bridge.trade_router.venue_for", return_value=v):
            self.app.run_once(live=True)
            v.move("BTCUSDT", 90000)
            self.assertEqual(self.app.run_once(live=True)["results"][0]["decision"], "trade_closed")
        self.assertEqual(self.app.trades()["trades"][0]["status"], "closed")
        self.app.save_copy_trading(None)
        self.assertEqual(self.app.load_config()["services"], [FUT])

    def test_http_routes(self):
        self.app.save_config(self.c)
        server = LocalServer(self.app, 0)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(p, d):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("POST", p, json.dumps(d), {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json",
                                                    "X-ZAPI-CSRF": server.csrf})
            r = conn.getresponse()
            out = r.status, json.loads(r.read())
            conn.close()
            return out
        self.assertEqual(post("/api/subaccounts", {"owner_agent_id": OWNER})[0], 200)
        self.assertEqual(post("/api/copy-trading", {"copy_trading": self.c["copy_trading"]})[0], 200)
        self.assertEqual(post("/api/trading-profiles", {"trading_profiles": {OWNER: {"margin_mode": "isolated"}}})[0], 200)
        self.assertEqual(post("/api/trading-profiles", {"trading_profiles": {OWNER: {"margin_mode": "x"}}})[0], 400)
        s, out = post("/api/trades/compose", {"order": OPEN, "trader": OWNER})
        self.assertEqual((s, out["event"]["margin_mode"]), (200, "isolated"))

    def test_hifas_slot(self):
        sent = []

        class Tr:
            def request(s, m, url, headers=None, body=None):
                sent.append(body)
                return {"ok": False}
        src = HifasSource(self.c, "k", Tr())
        src._has_slot = True
        with patch.object(src, "verify", return_value=True):
            code(src.read, STRAT)
        self.assertEqual(sent[0]["input"]["slot"], STRAT)


if __name__ == "__main__":
    unittest.main()

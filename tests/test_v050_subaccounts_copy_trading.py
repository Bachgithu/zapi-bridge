"""Tests for v0.5.0: per-subaccount roles/scopes, fail-closed credentials, per-subaccount rate limits,
local subaccount mirroring, and True Copy-Trading Follower Mode (non-custodial).
"""
import json
import tempfile
import unittest
from pathlib import Path

from bridge.app import App
from bridge.binance import BinanceAdapter
from bridge.binance_futures import credentials as bf_credentials
from bridge.copy_trade import FollowerCopyRunner
from bridge.core import Bridge
from bridge.exchanges import read_env_file
from bridge.kraken_futures import credentials as kf_credentials
from bridge.kraken_spot import credentials as ks_credentials
from bridge.ledger import Ledger
from bridge.policy import ApprovedState, PolicyBlocked, attach_approval, check_policy
from bridge.security import Blocked, validate_config
from bridge.subaccounts import export_hifas_acl

OWNER = "ag_1111111111111111"
READER_A = "ag_2222222222222222"
TRADER_B_SPOT = "ag_3333333333333333"
TRADER_B_FUT = "ag_4444444444444444"
PARTNER_3 = "ag_5555555555555555"
OUTSIDER = "ag_9999999999999999"


class FakeSource:
    def __init__(self):
        self.states = {}

    def put(self, service, rev, req_id, record, proposed_by=None, confirmed_by=None, approvals=None, prev_rev=0):
        raw = record if isinstance(record, str) else json.dumps(record, separators=(",", ":"))
        val = {
            "service": service,
            "present": True,
            "revision": rev,
            "record": raw,
            "last_confirmed_request_id": req_id,
            "outbox": {
                "service": service,
                "revision": rev,
                "request_id": req_id,
                "objective": "crear",
                "record": raw,
                "present": True,
                "previous_revision": prev_rev,
                "previous_record": "(ausente)",
                "action_applied": "crear",
            },
        }
        self.states[service] = attach_approval(val, {
            "proposed_by": proposed_by,
            "confirmed_by": confirmed_by,
            "approvals": approvals,
        })

    def read(self, service):
        return self.states.get(service)


class SimSubaccountAdapter:
    """Simulated exchange adapter with independent equity, open position, exchange filters, and order log."""

    def __init__(self, equity, position_qty=0, step_size="0.001", tick_size="0.1", min_notional="5.0",
                 fail_on_create=False, label="sim"):
        self.equity = equity
        self.position_qty = position_qty
        self.filters = {"step_size": step_size, "tick_size": tick_size, "min_notional": min_notional}
        self.fail_on_create = fail_on_create
        self.label = label
        self.orders = []
        self.message = None

    def get_equity(self, symbol=None):
        return self.equity

    def get_position(self, symbol):
        return self.position_qty

    def exchange_filters(self, symbol):
        return dict(self.filters)

    def preflight_order(self, action, external_id, record, ob, state):
        return None

    def create(self, record, ob):
        if self.fail_on_create:
            raise RuntimeError(f"Simulated exchange outage on {self.label}")
        parsed = json.loads(record)
        self.orders.append(parsed)
        qty = float(parsed.get("quantity", 0))
        if parsed.get("reduceOnly"):
            self.position_qty = max(0.0, self.position_qty - qty)
        else:
            self.position_qty += qty
        return f"sim_{self.label}_{len(self.orders)}"


def base_cfg(services, service_adapters, **extra):
    cfg = {
        "packaged": True,
        "agent_id": OWNER,
        "organization_id": "org_1234567890abcd",
        "place_id": "pl_1234567890abcd",
        "tool_id": "ht_1234567890abcd",
        "tool_version": 1,
        "definition_hash": "a" * 64,
        "allowed_agents": [OWNER],
        "allowed_organizations": ["org_1234567890abcd"],
        "services": services,
        "service_adapters": service_adapters,
    }
    cfg.update(extra)
    return cfg


class TestSubaccountRolesAndCredentials(unittest.TestCase):
    def _multi_sub_cfg(self):
        return base_cfg(
            ["servicio_sub_a_spot", "servicio_sub_b_spot", "servicio_sub_b_fut"],
            {
                "servicio_sub_a_spot": {"adapter": "binance_spot", "allowed_symbols": ["BTCUSDT", "ETHUSDT"], "max_notional_usdt": 500.0, "test_mode": True},
                "servicio_sub_b_spot": {"adapter": "binance_spot", "allowed_symbols": ["BTCUSDT", "ETHUSDT"], "max_notional_usdt": 500.0, "test_mode": True},
                "servicio_sub_b_fut": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT", "ETHUSDT"], "max_notional_usdt": 500.0, "max_leverage": 10, "test_mode": True},
            },
            owner_agent_id=OWNER,
            subaccounts={
                "sub_a": {
                    "label": "Client A",
                    "services": ["servicio_sub_a_spot"],
                    "credential_prefix": "SUB_CLIENT_A",
                    "approval_rule": {"min_approvals": 2, "require_owner": True, "owner_bypass": True},
                    "agents": {
                        READER_A: {"role": "reader"},
                    },
                },
                "sub_b": {
                    "label": "Client B (2 Traders)",
                    "services": ["servicio_sub_b_spot", "servicio_sub_b_fut"],
                    "credential_prefix": "SUB_CLIENT_B",
                    "approval_rule": {"min_approvals": 1, "require_owner": False, "owner_bypass": True},
                    "agents": {
                        TRADER_B_SPOT: {
                            "role": "trader",
                            "markets": ["spot"],
                            "allowed_symbols": ["BTCUSDT", "ETHUSDT"],
                            "allowed_sides": ["BUY", "SELL"],
                            "max_notional_usdt": 200.0,
                        },
                        TRADER_B_FUT: {
                            "role": "trader",
                            "markets": ["futures"],
                            "allowed_symbols": ["BTCUSDT"],
                            "allowed_sides": ["BUY", "SELL"],
                            "max_notional_usdt": 150.0,
                            "max_leverage": 3,
                        },
                    },
                },
            },
        )

    def test_owner_reader_and_scoped_traders(self):
        cfg = validate_config(self._multi_sub_cfg())

        # Owner bypasses on sub_a
        check_policy(cfg, "servicio_sub_a_spot", {"proposed_by": OWNER, "confirmed_by": OWNER, "approvals": [OWNER]},
                     order={"symbol": "BTCUSDT", "side": "BUY", "quoteOrderQty": 100})

        # Reader on sub_a is blocked from proposing/executing
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_a_spot", {"proposed_by": READER_A, "confirmed_by": OWNER, "approvals": [READER_A, OWNER]})
        self.assertEqual(ctx.exception.code, "role_read_only")

        # Trader B (spot) CANNOT touch sub_a
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_a_spot", {"proposed_by": TRADER_B_SPOT, "confirmed_by": OWNER, "approvals": [TRADER_B_SPOT, OWNER]})
        self.assertEqual(ctx.exception.code, "agent_not_in_subaccount")

        # Trader B (spot) CAN trade spot on sub_b within 200 USDT
        check_policy(cfg, "servicio_sub_b_spot", {"proposed_by": TRADER_B_SPOT, "confirmed_by": TRADER_B_SPOT, "approvals": [TRADER_B_SPOT]},
                     order={"symbol": "ETHUSDT", "side": "BUY", "quoteOrderQty": 150})

        # Trader B (spot) CANNOT trade futures on sub_b
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_SPOT, "confirmed_by": TRADER_B_SPOT, "approvals": [TRADER_B_SPOT]},
                         order={"symbol": "BTCUSDT", "side": "BUY", "notional_usdt": 50, "leverage": 2})
        self.assertEqual(ctx.exception.code, "market_not_allowed")

        # Trader B (futures BTC-only) CAN trade BTCUSDT futures at 3x
        check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_FUT, "confirmed_by": TRADER_B_FUT, "approvals": [TRADER_B_FUT]},
                     order={"symbol": "BTCUSDT", "side": "BUY", "notional_usdt": 100, "leverage": 3})

        # Trader B (futures BTC-only) CANNOT trade ETHUSDT
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_FUT, "confirmed_by": TRADER_B_FUT, "approvals": [TRADER_B_FUT]},
                         order={"symbol": "ETHUSDT", "side": "BUY", "notional_usdt": 50, "leverage": 2})
        self.assertEqual(ctx.exception.code, "symbol_not_allowed")

        # Trader B (futures BTC-only) CANNOT exceed 3x leverage
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_FUT, "confirmed_by": TRADER_B_FUT, "approvals": [TRADER_B_FUT]},
                         order={"symbol": "BTCUSDT", "side": "BUY", "notional_usdt": 50, "leverage": 5})
        self.assertEqual(ctx.exception.code, "trader_leverage_cap")

        # Export hifas ACL payload
        acl = export_hifas_acl(cfg)
        self.assertTrue(acl["acl_enforced"])
        self.assertEqual(len(acl["entries"]), 5)  # 1 on sub_a_spot + 2 on sub_b_spot + 2 on sub_b_fut

    def test_n_of_m_approval_rule(self):
        cfg = self._multi_sub_cfg()
        cfg["subaccounts"]["sub_b"]["approval_rule"] = {
            "min_approvals": 3,
            "require_owner": True,
            "owner_bypass": False,
        }
        cfg["subaccounts"]["sub_b"]["agents"][PARTNER_3] = {"role": "trader", "markets": ["futures"]}
        validate_config(cfg)

        # 2 approvals insufficient
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_FUT, "confirmed_by": OWNER, "approvals": [TRADER_B_FUT, OWNER]},
                         order={"symbol": "BTCUSDT", "side": "BUY", "notional_usdt": 50, "leverage": 2})
        self.assertEqual(ctx.exception.code, "insufficient_approvals")

        # 3 approvals without owner -> blocked
        with self.assertRaises(PolicyBlocked) as ctx:
            check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_FUT, "confirmed_by": PARTNER_3, "approvals": [TRADER_B_FUT, TRADER_B_SPOT, PARTNER_3]},
                         order={"symbol": "BTCUSDT", "side": "BUY", "notional_usdt": 50, "leverage": 2})
        self.assertEqual(ctx.exception.code, "owner_approval_required")

        # 3 approvals WITH owner -> allowed
        check_policy(cfg, "servicio_sub_b_fut", {"proposed_by": TRADER_B_FUT, "confirmed_by": OWNER, "approvals": [TRADER_B_FUT, PARTNER_3, OWNER]},
                     order={"symbol": "BTCUSDT", "side": "BUY", "notional_usdt": 50, "leverage": 2})

    def test_credential_prefix_fail_closed_never_falls_back_to_global(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join([
                    "BINANCE_API_KEY=GLOBAL_KEY_1234567890",
                    "BINANCE_API_SECRET=GLOBAL_SECRET_1234567890",
                    "SUB_CLIENT_A_BINANCE_API_KEY=CLIENT_A_KEY_1234567890",
                    "SUB_CLIENT_A_BINANCE_API_SECRET=CLIENT_A_SECRET_1234567890",
                ]) + "\n",
                encoding="utf-8",
            )
            cfg = self._multi_sub_cfg()
            # Subaccount A has SUB_CLIENT_A keys -> loads CLIENT_A key
            ad_a = BinanceAdapter(cfg, service="servicio_sub_a_spot", env_path=env_path)
            _, key_a, sec_a = ad_a._credentials()
            self.assertEqual(key_a, "CLIENT_A_KEY_1234567890")
            self.assertEqual(sec_a, "CLIENT_A_SECRET_1234567890")

            # Subaccount B has NO SUB_CLIENT_B keys -> MUST FAIL CLOSED, NEVER use GLOBAL_KEY!
            ad_b = BinanceAdapter(cfg, service="servicio_sub_b_spot", env_path=env_path)
            with self.assertRaises(Blocked) as ctx:
                ad_b._credentials()
            self.assertEqual(ctx.exception.decision, "blocked_credentials")
            self.assertIn("SUB_CLIENT_B", ctx.exception.reason)

            # Binance Futures / Kraken Spot / Kraken Futures fail-closed checks
            env = read_env_file(env_path)
            with self.assertRaises(Blocked):
                bf_credentials(env, prefix="SUB_CLIENT_B")
            with self.assertRaises(Blocked):
                ks_credentials(env, prefix="SUB_CLIENT_B")
            with self.assertRaises(Blocked):
                kf_credentials(env, prefix="SUB_CLIENT_B")


class TestMirroredOrdersAndCopyTrading(unittest.TestCase):
    def test_local_subaccount_mirroring_risk_pct_skip_and_proportional_close(self):
        cfg = base_cfg(
            ["servicio_master_btc", "servicio_sub_1", "servicio_sub_2", "servicio_sub_3", "servicio_sub_4"],
            {
                "servicio_master_btc": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100000.0, "max_leverage": 10, "test_mode": True},
                "servicio_sub_1": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 50000.0, "max_leverage": 10, "test_mode": True},
                "servicio_sub_2": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 50000.0, "max_leverage": 10, "test_mode": True},
                "servicio_sub_3": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 50000.0, "max_leverage": 10, "test_mode": True},
                "servicio_sub_4": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 50000.0, "max_leverage": 10, "test_mode": True},
            },
            owner_agent_id=OWNER,
            rate_limit_scope="per_subaccount",
            max_writes_per_minute=5,
            max_writes_per_hour=60,
            subaccounts={
                "sub_1": {
                    "label": "Large Sub (10k)",
                    "services": ["servicio_sub_1"],
                    "mirror_strategies": {"servicio_master_btc": {"enabled": True, "target_service": "servicio_sub_1", "sizing_mode": "risk_pct", "risk_pct": 3.0}},
                },
                "sub_2": {
                    "label": "Medium Sub (2k)",
                    "services": ["servicio_sub_2"],
                    "mirror_strategies": {"servicio_master_btc": {"enabled": True, "target_service": "servicio_sub_2", "sizing_mode": "risk_pct", "risk_pct": 3.0}},
                },
                "sub_3": {
                    "label": "Tiny Sub (20 USDT -> skip)",
                    "services": ["servicio_sub_3"],
                    "mirror_strategies": {"servicio_master_btc": {"enabled": True, "target_service": "servicio_sub_3", "sizing_mode": "risk_pct", "risk_pct": 3.0}},
                },
                "sub_4": {
                    "label": "Failing Sub (isolated)",
                    "services": ["servicio_sub_4"],
                    "mirror_strategies": {"servicio_master_btc": {"enabled": True, "target_service": "servicio_sub_4", "sizing_mode": "risk_pct", "risk_pct": 3.0}},
                },
            },
        )
        src = FakeSource()
        # Master order: BTCUSDT BUY @ 100,000, SL @ 98,000 (dist = 2,000), 3% risk
        # sub_1 (10k): risk = 300 USDT -> qty = 300/2000 = 0.15 BTC (notional 15,000)
        # sub_2 (2k):  risk = 60 USDT  -> qty = 60/2000  = 0.03 BTC (notional 3,000)
        # sub_3 (20):  risk = 0.6 USDT -> raw qty = 0.0003 < step 0.001 -> qty = 0 -> skipped_below_min_notional!
        # sub_4 (5k):  adapter fails -> failed_subaccount, does NOT affect sub_1..3!
        src.put("servicio_master_btc", 1, "req_m_1", {
            "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET",
            "entry_price": 100000, "stop_loss": 98000, "leverage": 5,
        }, proposed_by=OWNER, confirmed_by=OWNER, approvals=[OWNER])

        ad1 = SimSubaccountAdapter(equity=10000, label="sub1")
        ad2 = SimSubaccountAdapter(equity=2000, label="sub2")
        ad3 = SimSubaccountAdapter(equity=20, label="sub3")
        ad4 = SimSubaccountAdapter(equity=5000, fail_on_create=True, label="sub4")

        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(tmp, "live", cfg)
            br = Bridge(cfg, src, ledger, {
                "servicio_master_btc": SimSubaccountAdapter(equity=0, label="master"),
                "servicio_sub_1": ad1,
                "servicio_sub_2": ad2,
                "servicio_sub_3": ad3,
                "servicio_sub_4": ad4,
            }, env={"BRIDGE_ENABLED": "true"}, live=True, clock=lambda: 1700000000.0)

            res = br.sync("servicio_master_btc")
            self.assertEqual(res["decision"], "mirrored")
            by_sub = {r["subaccount"]: r for r in res["results"]}
            self.assertEqual(by_sub["sub_1"]["decision"], "applied")
            self.assertEqual(by_sub["sub_1"]["quantity"], "0.15")
            self.assertEqual(by_sub["sub_2"]["decision"], "applied")
            self.assertEqual(by_sub["sub_2"]["quantity"], "0.03")
            self.assertEqual(by_sub["sub_3"]["decision"], "skipped_below_min_notional")
            self.assertEqual(by_sub["sub_4"]["decision"], "failed_subaccount")

            # Re-running sync is idempotent (no duplicate orders, no retry storm!)
            res2 = br.sync("servicio_master_btc")
            self.assertTrue(all(r["decision"] == "skipped_already_mirrored" for r in res2["results"]))
            self.assertEqual(len(ad1.orders), 1)
            self.assertEqual(len(ad2.orders), 1)

            # Proportional 50% close mirrors to 50% of each subaccount's own position!
            src.put("servicio_master_btc", 2, "req_m_close50", {
                "symbol": "BTCUSDT", "side": "SELL", "type": "MARKET",
                "entry_price": 104000, "close_pct": 50, "reduceOnly": True,
            }, proposed_by=OWNER, confirmed_by=OWNER, approvals=[OWNER], prev_rev=1)
            res3 = br.sync("servicio_master_btc")
            by_sub3 = {r["subaccount"]: r for r in res3["results"]}
            self.assertEqual(by_sub3["sub_1"]["quantity"], "0.075")
            self.assertEqual(by_sub3["sub_2"]["quantity"], "0.015")
            self.assertEqual(by_sub3["sub_3"]["decision"], "skipped_no_position")
            ledger.db.close()

    def test_true_copy_trading_follower_bridges(self):
        """Leader posts 1 BTC futures order (3% risk + SL); 4 independent follower bridges react independently."""
        leader_src = FakeSource()
        leader_src.put("servicio_strat_btc_fut", 1, "req_leader_1", {
            "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET",
            "entry_price": 100000, "stop_loss": 98000, "risk_pct": 3.0, "leverage": 5,
        }, proposed_by=OWNER, confirmed_by=OWNER, approvals=[OWNER])

        reports = []

        def run_follower(follower_id, equity, caps, reporting="anonymized", pos_qty=0):
            cfg = base_cfg(
                ["servicio_binance_futures", "servicio_strat_btc_fut"],
                {
                    "servicio_binance_futures": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100000.0, "max_leverage": 10, "test_mode": True},
                    "servicio_strat_btc_fut": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100000.0, "max_leverage": 10, "test_mode": True},
                },
                agent_id=follower_id,
                allowed_agents=[follower_id],
                copy_trading={
                    "leader_organization_id": "org_1234567890abcd",
                    "leader_agent_id": OWNER,
                    "strategies": {
                        "servicio_strat_btc_fut": {
                            "enabled": True,
                            "target_service": "servicio_binance_futures",
                            "sizing_mode": "risk_pct",
                            "status_reporting": reporting,
                            **caps,
                        }
                    },
                },
            )
            ad = SimSubaccountAdapter(equity=equity, position_qty=pos_qty, label=follower_id[-4:])
            tmp = tempfile.TemporaryDirectory()
            ledger = Ledger(tmp.name, "live", cfg)
            runner = FollowerCopyRunner(
                cfg, leader_src, ledger, {"servicio_binance_futures": ad},
                env={"BRIDGE_ENABLED": "true"}, live=True,
                reporter=lambda p: reports.append(p),
                clock=lambda: 1700000000.0,
            )
            return tmp, ledger, runner, ad

        f1 = run_follower("ag_a111111111111111", 10000, {"max_risk_pct": 3.0, "max_notional_usdt": 20000.0, "max_leverage": 5}, "anonymized")
        f2 = run_follower("ag_b222222222222222", 2000, {"max_risk_pct": 3.0, "max_notional_usdt": 5000.0, "max_leverage": 5}, "leader_visible")
        f3 = run_follower("ag_c333333333333333", 20, {"max_risk_pct": 3.0, "max_notional_usdt": 1000.0, "max_leverage": 5}, "anonymized")
        f4 = run_follower("ag_d444444444444444", 10000, {"max_risk_pct": 3.0, "max_notional_usdt": 2000.0, "max_leverage": 5}, "none")

        try:
            r1 = f1[2].sync_strategy("servicio_strat_btc_fut")
            r2 = f2[2].sync_strategy("servicio_strat_btc_fut")
            r3 = f3[2].sync_strategy("servicio_strat_btc_fut")
            r4 = f4[2].sync_strategy("servicio_strat_btc_fut")

            self.assertEqual(r1["decision"], "applied")
            self.assertEqual(r1["quantity"], "0.15")
            self.assertEqual(r2["decision"], "applied")
            self.assertEqual(r2["quantity"], "0.03")
            self.assertEqual(r3["decision"], "skipped_below_min_notional")
            self.assertEqual(r4["decision"], "blocked_follower_notional_cap")

            # Verify reports: 3 reports (f4 chose "none"), anonymized hides agent_id, NO equity/keys leaked!
            self.assertEqual(len(reports), 3)
            self.assertTrue(reports[0]["follower"].startswith("flw_"))
            self.assertEqual(reports[1]["follower"], "ag_b222222222222222")
            for rep in reports:
                self.assertNotIn("equity", rep)
                self.assertNotIn("quantity", rep)

            # Untrusted/spoofed leader is blocked
            leader_src.put("servicio_strat_btc_fut", 2, "req_spoof", {
                "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET",
                "entry_price": 100000, "stop_loss": 98000, "risk_pct": 3.0, "leverage": 5,
            }, proposed_by=OUTSIDER, confirmed_by=OUTSIDER, approvals=[OUTSIDER], prev_rev=1)
            r_spoof = f1[2].sync_strategy("servicio_strat_btc_fut")
            self.assertEqual(r_spoof["decision"], "blocked_untrusted_leader")

            # Proportional 50% close across followers
            leader_src.put("servicio_strat_btc_fut", 3, "req_leader_close50", {
                "symbol": "BTCUSDT", "side": "SELL", "type": "MARKET",
                "entry_price": 105000, "close_pct": 50, "reduceOnly": True,
            }, proposed_by=OWNER, confirmed_by=OWNER, approvals=[OWNER], prev_rev=2)
            rc1 = f1[2].sync_strategy("servicio_strat_btc_fut")
            rc2 = f2[2].sync_strategy("servicio_strat_btc_fut")
            self.assertEqual(rc1["quantity"], "0.075")
            self.assertEqual(rc2["quantity"], "0.015")
        finally:
            for tmp, ledger, _, _ in (f1, f2, f3, f4):
                ledger.db.close()
                tmp.cleanup()

    def test_app_api_subaccounts_copy_trading_and_isolated_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = App(Path(tmp))
            cfg = base_cfg(
                ["servicio_binance", "servicio_binance_futures"],
                {
                    "servicio_binance": {"adapter": "binance_spot", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100.0, "test_mode": True},
                    "servicio_binance_futures": {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100.0, "max_leverage": 5, "test_mode": True},
                },
            )
            app.save_config(cfg)
            app.save_subaccounts({
                "owner_agent_id": OWNER,
                "rate_limit_scope": "per_subaccount",
                "max_writes_per_minute": 10,
                "max_writes_per_hour": 120,
                "subaccounts": {
                    "alpha": {
                        "label": "Alpha",
                        "services": ["servicio_binance"],
                        "credential_prefix": "SUB_ALPHA",
                        "approval_rule": {"min_approvals": 2, "require_owner": True, "owner_bypass": True},
                        "agents": {READER_A: {"role": "reader"}},
                    }
                },
            })
            app.set_secret("subaccount:SUB_ALPHA:binance_spot:key", "A" * 40)
            app.set_secret("subaccount:SUB_ALPHA:binance_spot:secret", "B" * 40)
            env = app.read_local_env()
            self.assertEqual(env["SUB_ALPHA_BINANCE_API_KEY"], "A" * 40)
            acl = app.hifas_acl_export()
            self.assertEqual(len(acl["entries"]), 1)
            self.assertEqual(acl["entries"][0]["role"], "reader")


if __name__ == "__main__":
    unittest.main()

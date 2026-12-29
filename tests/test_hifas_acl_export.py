"""Export of server-enforced hifas trader scopes, local checks and release contents."""
import copy
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import package_release
from bridge import __version__
from bridge.app import App
from bridge.core import Bridge
from bridge.ledger import Ledger
from bridge.security import Blocked, validate_config
from bridge.subaccounts import export_hifas_acl
from bridge.trade_sim import SimTradeAdapter
from test_managed_trades import OPEN, OWNER, TRADER, TRADER2, Source, cfg

SPOT = "servicio_a_spot"
FUT = "servicio_a_fut"
KSPOT = "servicio_a_kspot"
KFUT = "servicio_a_kfut"


def config(trader=None):
    adapters = {
        SPOT: {"adapter": "binance_spot", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100000, "test_mode": True},
        FUT: {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"], "max_notional_usdt": 100000,
              "max_leverage": 10, "test_mode": True},
        KSPOT: {"adapter": "kraken_spot", "allowed_pairs": ["XBTUSD"], "max_notional_usd": 100000, "test_mode": True},
        KFUT: {"adapter": "kraken_futures", "allowed_symbols": ["PF_XBTUSD"], "max_notional_usd": 100000,
               "max_leverage": 10, "test_mode": True},
    }
    return cfg(OWNER, adapters, owner_agent_id=OWNER, subaccounts={"a": {
        "services": list(adapters),
        "agents": {
            TRADER: trader if trader is not None else {
                "role": "trader", "markets": ["futures"], "allowed_symbols": ["BTCUSDT"],
                "allowed_sides": ["BUY"], "max_notional_usdt": 1500, "max_leverage": 3,
                "allowed_actions": ["open", "close", "move_stop"], "require_stop_loss": True},
            TRADER2: {"role": "reader"},
        },
    }})


def scopes(c, service=FUT, agent=TRADER):
    return next(e["scopes"] for e in export_hifas_acl(c)["entries"]
                if e["key_prefix"] == service and e["agent_id"] == agent)


class AclExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_market_per_service_and_binance_kraken(self):
        c = validate_config(config({"role": "trader"}))
        self.assertEqual({s: scopes(c, s) for s in (SPOT, FUT, KSPOT, KFUT)}, {
            SPOT: {"key_market": "spot"}, FUT: {"key_market": "futures"},
            KSPOT: {"key_market": "spot"}, KFUT: {"key_market": "futures"}})
        for s in (SPOT, FUT, KSPOT, KFUT):
            self.assertEqual(scopes(c, s, TRADER2), {})

    def test_full_notional_scope_and_app_export(self):
        c = config()
        before = copy.deepcopy(c)
        expected = {"markets": ["futures"], "key_market": "futures", "allowed_symbols": ["BTCUSDT"],
                    "allowed_sides": ["BUY"], "allowed_actions": ["open", "close", "move_stop"],
                    "max_notional_usdt": 1500, "max_leverage": 3, "require_stop_loss": True}
        self.assertEqual(scopes(validate_config(c)), expected)
        # The actual market of another slot is still exported, so hifas rejects trading there.
        self.assertEqual(scopes(c, SPOT)["key_market"], "spot")
        self.assertEqual(scopes(c, SPOT)["markets"], ["futures"])
        app = App(self.root, process_env={})
        self.addCleanup(app.close)
        app.save_config(c)
        acl = app.hifas_acl_export()
        self.assertEqual(acl, export_hifas_acl(c))
        self.assertTrue(acl["acl_enforced"] and acl["replace"])
        self.assertNotIn("credential", json.dumps(acl))
        acl["entries"][0]["scopes"]["markets"].append("spot")
        self.assertEqual(c, before)

    def test_risk_scope_and_unset_values(self):
        c = validate_config(config({"role": "trader", "markets": ["spot", "futures"], "max_risk_pct": 2.5,
                                    "allowed_symbols": [], "allowed_sides": None, "require_stop_loss": False}))
        self.assertEqual(scopes(c, SPOT), {"markets": ["spot", "futures"], "key_market": "spot", "max_risk_pct": 2.5})

    def test_streams_use_target_market(self):
        c = config({"role": "trader", "markets": ["futures"]})
        c["services"].append("servicio_master")
        c["subaccounts"]["a"]["services"].append("servicio_master")
        c["subaccounts"]["a"]["mirror_strategies"] = {
            "servicio_master": {"target_service": KFUT, "sizing_mode": "risk_pct", "risk_pct": 1}}
        self.assertEqual(scopes(validate_config(c), "servicio_master"),
                         {"markets": ["futures"], "key_market": "futures"})
        c["subaccounts"]["b"] = {"services": [SPOT], "agents": {}, "mirror_strategies": {
            "servicio_master": {"target_service": SPOT, "sizing_mode": "risk_pct", "risk_pct": 1}}}
        c["subaccounts"]["a"]["services"].remove(SPOT)
        # Mixed targets have no single market; do not invent one.
        self.assertNotIn("key_market", scopes(validate_config(c), "servicio_master"))

    def test_default_fixed_services_and_non_trading_services(self):
        c = config({"role": "trader"})
        c["subaccounts"]["a"]["services"] = ["servicio_binance", "servicio_kraken_futures", "servicio_rest"]
        c["service_adapters"] = {"servicio_rest": {"adapter": "rest_api"}}
        self.assertEqual(scopes(c, "servicio_binance")["key_market"], "spot")
        self.assertEqual(scopes(c, "servicio_kraken_futures")["key_market"], "futures")
        self.assertNotIn("key_market", scopes(c, "servicio_rest"))

    def test_invalid_scopes_are_rejected(self):
        bad = [
            {"allowed_actions": []}, {"allowed_actions": ["withdraw"]},
            {"allowed_actions": ["open", "open"]}, {"allowed_actions": [{}]},
            {"max_risk_pct": 0}, {"max_risk_pct": 101}, {"max_risk_pct": True}, {"max_risk_pct": "2"},
            {"max_risk_pct": float("nan")}, {"require_stop_loss": "true"},
            {"max_risk_pct": 2, "max_notional_usdt": 100},
        ]
        for fields in bad:
            with self.subTest(fields=fields):
                c = config({"role": "trader", **fields})
                with self.assertRaises(Blocked):
                    validate_config(c)
                with self.assertRaises(Blocked):
                    export_hifas_acl(c)
        for fields in ({"allowed_actions": ["open"]}, {"max_risk_pct": 2}, {"require_stop_loss": True}):
            with self.assertRaises(Blocked):
                validate_config(config({"role": "reader", **fields}))

    def bridge(self, trader):
        c = validate_config(config(trader))
        src = Source()
        ledger = Ledger(self.root / "ledger", "live", c)
        self.addCleanup(ledger.db.close)
        ads = {s: SimTradeAdapter() for s in (SPOT, FUT)}
        br = Bridge(c, src, ledger, ads, env={"BRIDGE_ENABLED": "true"}, live=True)

        def send(ev, req, who=TRADER, service=FUT):
            src.put(ev, req, who, service)
            try:
                return br.sync(service)["decision"]
            except Blocked as e:
                return e.decision
        return send

    def test_bridge_enforces_new_trader_scopes(self):
        send = self.bridge({"role": "trader", "allowed_actions": ["open", "close"],
                            "max_risk_pct": 2, "require_stop_loss": True})
        self.assertEqual(send({**OPEN, "risk_pct": 3}, "a1"), "blocked_trader_risk_cap")
        fixed = {k: v for k, v in OPEN.items() if k != "risk_pct"}
        self.assertEqual(send({**fixed, "quantity": "0.01"}, "a2"), "blocked_trader_risk_cap")
        no_stop = {k: v for k, v in OPEN.items() if k != "stop_loss"}
        self.assertEqual(send(no_stop, "a3"), "blocked_stop_loss_required")
        self.assertEqual(send(json.dumps({"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET",
                                          "quantity": "0.01"}), "a4"), "blocked_stop_loss_required")
        self.assertEqual(send(OPEN, "a5"), "applied")
        self.assertEqual(send({"action": "move_stop", "ref": "a5", "stop_loss": 99000}, "a6"),
                         "blocked_action_not_allowed")
        self.assertEqual(send({"action": "move_stop", "ref": "a5", "stop_loss": 99000}, "a7", OWNER), "applied")
        self.assertEqual(send({"action": "close", "ref": "a5", "close_pct": 100}, "a8"), "applied")


class ReleaseContentsTests(unittest.TestCase):
    def test_release_includes_docs_and_excludes_private_files(self):
        self.assertEqual(__version__, "0.5.0")
        source = Path(package_release.ROOT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "src"
            for p in package_release.files():
                dest = root / p.relative_to(source)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(p.read_bytes())
            private = ["docs/.env", "docs/config.local.json", "docs/runtime/notes.md", "docs/.hidden/a.md",
                       ".env", "config.local.json", "runtime/log.md"]
            for name in private:
                p = root / name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("private")
            outside = Path(tmp) / "outside"
            outside.mkdir()
            (outside / "secret.md").write_text("private")
            (root / "docs" / "linked.md").symlink_to(outside / "secret.md")
            (root / "docs" / "linked_dir").symlink_to(outside, target_is_directory=True)
            out = Path(tmp) / "release.zip"
            with patch.object(package_release, "ROOT", root):
                package_release.build(out)
            with zipfile.ZipFile(out) as z:
                names = set(z.namelist())
            for doc in ("MANAGED_TRADES.md", "SUBACCOUNTS_AND_COPY_TRADING.md"):
                self.assertIn("zapi-bridge/docs/" + doc, names)
            for name in private + ["docs/linked.md", "docs/linked_dir/secret.md"]:
                self.assertNotIn("zapi-bridge/" + name, names)


if __name__ == "__main__":
    unittest.main()

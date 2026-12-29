"""v0.5.0 ships with Bybit, KuCoin and Coinbase disabled (pending real-money verification)."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from bridge import check_keys as CK
from bridge import exchanges as EX
from bridge.app import App
from bridge.exchanges import UNVERIFIED_ADAPTERS, adapter_class
from bridge.security import Blocked

from test_managed_trades import cfg

KINDS = ("bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot")
ROOT = Path(__file__).parents[1]


def code_of(fn, *a, **k):
    try:
        fn(*a, **k)
    except Blocked as e:
        return e.decision, e.reason
    return None, None


class DisabledExchangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def app(self, kinds=KINDS, extra_services=()):
        app = App(self.root / "home", process_env={})
        self.addCleanup(app.close)
        example = json.loads((ROOT / "config.example.json").read_text())["service_adapters"]
        adapters = {"servicio_" + k: dict(example["servicio_" + k]) for k in kinds}
        adapters["servicio_binance_futures"] = {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT"],
                                                "max_notional_usdt": 15, "test_mode": True}
        app.save_config(cfg(adapters=adapters))
        return app

    def test_constant_lists_exactly_the_five_unverified_adapters(self):
        self.assertEqual(tuple(UNVERIFIED_ADAPTERS), KINDS)
        for k in ("binance_spot", "binance_futures", "kraken_spot", "kraken_futures"):
            self.assertFalse(EX.adapter_disabled(k))

    def test_no_environment_override(self):
        # Setting environment variables must not enable a disabled adapter.
        names = ["ZAPI_ENABLE_EXCHANGES", "ENABLED_EXCHANGES", "UNVERIFIED_ADAPTERS", "ZAPI_UNVERIFIED_ADAPTERS",
                 "ZAPI_ENABLE_BYBIT", "ZAPI_EXPERIMENTAL_EXCHANGES"]
        saved = {n: os.environ.get(n) for n in names}
        try:
            for n in names:
                os.environ[n] = "bybit_spot,bybit_futures,kucoin_spot,kucoin_futures,coinbase_spot,all,1,true"
            for k in KINDS:
                self.assertTrue(EX.adapter_disabled(k))
                self.assertEqual(code_of(adapter_class(k), {}, "servicio_" + k)[0], "blocked_unavailable")
        finally:
            for n, v in saved.items():
                if v is None:
                    os.environ.pop(n, None)
                else:
                    os.environ[n] = v

    def test_adapter_construction_is_refused_with_clear_message(self):
        app = self.app()
        cfg = app.load_config()
        for k in KINDS:
            decision, reason = code_of(adapter_class(k), cfg, "servicio_" + k)
            self.assertEqual(decision, "blocked_unavailable", k)
            self.assertIn("not yet available, pending real-money verification", reason)
            self.assertIn("aún no está disponible", reason)

    def test_dry_run_refuses_disabled_services_and_keeps_others(self):
        from bridge.adapters import DryRunAdapter
        from bridge.core import Bridge
        from bridge.ledger import Ledger
        app = self.app()
        cfg_ = app.load_config()
        ledger = Ledger(self.root / "dry", "dry-run", cfg_)
        self.addCleanup(ledger.close)

        class NoSource:
            def read(self, service):
                raise AssertionError("dry run of a disabled exchange must not need hifas")

        adapters = {s: DryRunAdapter(s, cfg_, ledger=ledger, env_path=app.env_path) for s in cfg_["services"]}
        bridge = Bridge(cfg_, NoSource(), ledger, adapters, env={}, live=False)
        for k in KINDS:
            a = adapters["servicio_" + k]
            decision, reason = code_of(a.preflight_order, "crear", None, "{}", {"objective": "crear"}, {})
            self.assertEqual(decision, "blocked_unavailable", (k, decision, reason))
            self.assertIn("pending real-money verification", reason)
        b = adapters["servicio_binance_futures"]
        self.assertNotEqual(code_of(b.preflight_order, "crear", None, "{}", {"objective": "crear"}, {})[0],
                            "blocked_unavailable")

    def test_live_run_refuses_disabled_services(self):
        app = self.app()
        adapters = {}
        from bridge.exchanges import UnavailableAdapter, adapter_disabled
        cfg = app.load_config()
        for s in cfg["services"]:
            kind = cfg.get("service_adapters", {}).get(s, {}).get("adapter")
            if adapter_disabled(kind):
                adapters[s] = UnavailableAdapter(kind, s)
        self.assertEqual(len(adapters), 5)
        for s, a in adapters.items():
            for method in ("preflight_order", "create", "update", "delete", "restore"):
                self.assertEqual(code_of(getattr(a, method), None, None, None)[0], "blocked_unavailable", (s, method))
            self.assertEqual(code_of(a.trade_venue)[0], "blocked_unavailable")

    def test_activation_does_not_require_keys_for_disabled_exchanges(self):
        app = self.app()
        try:
            app.activate()
        except Blocked as e:
            self.assertNotIn("servicio_bybit", e.reason)
            self.assertNotIn("servicio_kucoin", e.reason)
            self.assertNotIn("servicio_coinbase", e.reason)

    def test_panel_connection_test_is_refused(self):
        app = self.app()
        for k in KINDS:
            decision, reason = code_of(app.test_exchange_account, k)
            self.assertEqual(decision, "blocked_unavailable", k)
            self.assertIn("pending real-money verification", reason)
        self.assertEqual(app.status()["disabled_adapters"], list(KINDS))

    def test_check_keys_says_not_available_and_makes_no_request(self):
        env = self.root / ".env"
        env.write_text("BYBIT_API_KEY=k\nBYBIT_API_SECRET=s\n")
        calls = []

        def http(*a, **k):
            calls.append(a)
            raise AssertionError("network call")

        for g in ("bybit", "kucoin", "coinbase", "all"):
            rows = CK.run(g, env, http=http)
            self.assertTrue(rows)
            for r in rows:
                self.assertFalse(r["ok"])
                self.assertTrue(r.get("disabled"))
                self.assertIn("not yet available, pending real-money verification", r["error"])
            self.assertEqual(CK.exit_code(rows), 2)
            self.assertIn("pending real-money verification", CK.render(rows))
        self.assertEqual(calls, [])
        for k in KINDS:
            self.assertTrue(CK.check_account(k, env, http=http).get("disabled"))
        import zapi_bridge
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = zapi_bridge.main(["--home", str(self.root / "home2"), "check-keys", "--exchange", "all"])
        self.assertEqual(rc, 2)
        self.assertIn("pending real-money verification", out.getvalue())

    def test_leader_watcher_does_not_start_for_disabled_exchange(self):
        from bridge.exchanges import UnavailableAdapter
        from bridge.leader_runtime import LeaderRuntime
        app = self.app()
        cfg = app.load_config()
        started = []
        rt = LeaderRuntime(self.root / "rt", cfg, None, {"servicio_bybit_futures": UnavailableAdapter("bybit_futures")})
        rt._spawn = lambda fn, *a: started.append(getattr(fn, "__name__", ""))
        rt._publish = lambda: None
        lead = {"strategies": {"servicio_lead": {"service": "servicio_bybit_futures", "watch": True, "enabled": True}}}
        cfg["leader"] = lead
        from bridge import leader_runtime as LR
        saved = LR.leader_strategies
        LR.leader_strategies = lambda c: lead["strategies"]
        try:
            rt.start()
            self.assertEqual(rt.transports.get("servicio_lead"), "disabled")
            self.assertEqual(len(started), 1, started)  # only the publisher thread, no watcher
        finally:
            LR.leader_strategies = saved
            rt.stop()

    def test_panel_marks_them_coming_soon(self):
        js = (ROOT / "bridge" / "web" / "app.js").read_text()
        self.assertIn("disabled_adapters", js)
        self.assertIn("COMING SOON", js)
        self.assertIn("toggle.disabled = true", js)

    def test_docs_say_disabled(self):
        for name in ("README.md", "docs/BYBIT_KUCOIN_COINBASE.md", "docs/VPS_DEPLOY.md", "docs/VPS_DEPLOY.es.md",
                     "docs/PRUEBA_REAL_MONTO_BAJO.es.md", "CHANGELOG.md"):
            text = (ROOT / name).read_text().lower()
            self.assertTrue("coming soon" in text or "próximamente" in text or "disabled" in text
                            or "desactivad" in text, name)
        self.assertIn("UNVERIFIED_ADAPTERS", (ROOT / "docs" / "BYBIT_KUCOIN_COINBASE.md").read_text())


if __name__ == "__main__":
    unittest.main()

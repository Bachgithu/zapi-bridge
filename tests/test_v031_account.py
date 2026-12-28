import copy
import hashlib
import hmac
import http.client
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bridge.app import App
from bridge.binance import BinanceAdapter, check_account
from bridge.web import LocalServer
from test_v03 import Base, BIN

KEY = "fake-binance-key"
SECRET = "fake-binance-secret"


class AccountMock:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.response = None
        self.raw = None
        # Respuestas por ruta para GET /sapi/v1/account/apiRestrictions.
        self.restrictions_status = 200
        self.restrictions = {"enableWithdrawals": False, "enableSpotAndMarginTrading": True}
        self.restrictions_raw = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parsed = urlsplit(self.path)
                headers = {k.lower(): v for k, v in self.headers.items()}
                query, _, signature = parsed.query.rpartition("&signature=")
                expected = hmac.new(SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
                params = {k: v[0] for k, v in parse_qs(query).items()}
                valid = (hmac.compare_digest(signature, expected) and headers.get("x-mbx-apikey") == KEY)
                owner.calls.append({"method": "GET", "path": parsed.path, "params": params,
                                    "signature_ok": valid, "signature": signature})
                if not valid:
                    status, body = 401, {"code": -1022, "msg": "Signature for this request is not valid."}
                elif parsed.path == "/sapi/v1/account/apiRestrictions":
                    status, body = owner.restrictions_status, owner.restrictions
                else:
                    status, body = owner.status, owner.response
                if valid and parsed.path == "/sapi/v1/account/apiRestrictions" and owner.restrictions_raw is not None:
                    data = owner.restrictions_raw
                else:
                    data = owner.raw if owner.raw is not None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = do_DELETE = do_GET

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def account(balances, **extra):
    out = {"makerCommission": 10, "canTrade": True, "canWithdraw": False, "canDeposit": True,
           "accountType": "SPOT", "balances": balances, "permissions": ["SPOT"]}
    out.update(extra)
    return out


class AccountBase(Base):
    def setUp(self):
        super().setUp()
        self.acct = AccountMock()
        self.write_env(BINANCE_BASE_URL=self.acct.url)

    def tearDown(self):
        self.acct.close()
        super().tearDown()

    def assert_no_secrets(self, value):
        text = json.dumps(value, ensure_ascii=False)
        for s in (KEY, SECRET):
            self.assertNotIn(s, text)
        for call in self.acct.calls:
            if call["signature"]:
                self.assertNotIn(call["signature"], text)


class CheckAccountTests(AccountBase):
    def test_signed_request_and_nonzero_balances(self):
        self.acct.response = account([
            {"asset": "BTC", "free": "0.00000000", "locked": "0.00000000"},
            {"asset": "USDT", "free": "12.50000000", "locked": "0.00000000"},
            {"asset": "ETH", "free": "0.00000000", "locked": "0.01000000"},
            {"asset": "BNB", "free": "0.00000000", "locked": "0.00000000"},
        ])
        out = check_account(self.env_path, clock=lambda: 1700000000)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["base_url"], self.acct.url)
        self.assertEqual(out["account_type"], "SPOT")
        self.assertTrue(out["can_trade"])
        self.assertFalse(out["can_withdraw"])
        self.assertNotIn("warning", out)
        self.assertEqual(out["total_assets_checked"], 4)
        self.assertEqual([b["asset"] for b in out["nonzero_balances"]], ["USDT", "ETH"])
        self.assertEqual(out["nonzero_balances"][0], {"asset": "USDT", "free": "12.50000000", "locked": "0.00000000"})
        call = self.acct.calls[0]
        self.assertEqual(call["method"], "GET")
        self.assertEqual(call["path"], "/api/v3/account")
        self.assertTrue(call["signature_ok"])
        self.assertEqual(call["params"]["recvWindow"], "5000")
        self.assertEqual(call["params"]["timestamp"], "1700000000000")
        self.assertEqual(set(call["params"]), {"recvWindow", "timestamp"})
        self.assert_no_secrets(out)

    def test_zero_balance_account(self):
        self.acct.response = account([{"asset": "BTC", "free": "0.00000000", "locked": "0.00000000"},
                                      {"asset": "USDT", "free": "0.00000000", "locked": "0.00000000"}])
        out = check_account(self.env_path)
        self.assertTrue(out["ok"])
        self.assertEqual(out["nonzero_balances"], [])
        self.assertEqual(out["total_assets_checked"], 2)

    def test_account_can_withdraw_is_informational_only(self):
        # canWithdraw de /api/v3/account describe la cuenta, no el permiso de la clave API.
        self.acct.response = account([], canWithdraw=True)
        self.acct.restrictions = {"enableWithdrawals": False, "enableSpotAndMarginTrading": True}
        out = check_account(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["can_withdraw"])
        self.assertTrue(out["account_can_withdraw"])
        self.assertIs(out["api_key_can_withdraw"], False)
        self.assertNotIn("warning", out)
        self.assertNotIn("warning_en", out)

    def test_api_key_withdrawals_disabled_no_warning(self):
        self.acct.response = account([], canWithdraw=True)
        self.acct.restrictions = {"ipRestrict": False, "enableWithdrawals": False,
                                  "enableSpotAndMarginTrading": True, "enableReading": True}
        out = check_account(self.env_path, clock=lambda: 1700000000)
        self.assertTrue(out["ok"], out)
        self.assertIs(out["api_key_can_withdraw"], False)
        self.assertIs(out["api_key_can_spot_trade"], True)
        self.assertTrue(out["api_key_restrictions_available"])
        self.assertNotIn("warning", out)
        paths = [c["path"] for c in self.acct.calls]
        self.assertEqual(paths, ["/api/v3/account", "/sapi/v1/account/apiRestrictions"])
        call = self.acct.calls[1]
        self.assertEqual(call["method"], "GET")
        self.assertTrue(call["signature_ok"])
        self.assertEqual(call["params"]["recvWindow"], "5000")
        self.assertEqual(call["params"]["timestamp"], "1700000000000")
        self.assertEqual(set(call["params"]), {"recvWindow", "timestamp"})
        self.assert_no_secrets(out)

    def test_api_key_withdrawals_enabled_warning(self):
        self.acct.response = account([], canWithdraw=False)
        self.acct.restrictions = {"enableWithdrawals": True, "enableSpotAndMarginTrading": True}
        out = check_account(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertIs(out["api_key_can_withdraw"], True)
        self.assertIn("retiro", out["warning"])
        self.assertIn("enableWithdrawals", out["warning"])
        self.assertIn("withdrawal", out["warning_en"])
        self.assertNotIn("canWithdraw", out["warning"])
        self.assert_no_secrets(out)

    def test_api_restrictions_404_on_testnet_no_false_warning(self):
        self.acct.response = account([], canWithdraw=True)
        self.acct.restrictions_status = 404
        self.acct.restrictions = {"code": -1000, "msg": "Not found."}
        out = check_account(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertIsNone(out["api_key_can_withdraw"])
        self.assertIsNone(out["api_key_can_spot_trade"])
        self.assertFalse(out["api_key_restrictions_available"])
        self.assertNotIn("warning", out)
        self.assertNotIn("warning_en", out)
        self.assertEqual(self.acct.calls[1]["path"], "/sapi/v1/account/apiRestrictions")
        self.assert_no_secrets(out)

    def test_api_restrictions_invalid_body_no_false_warning(self):
        self.acct.response = account([], canWithdraw=True)
        self.acct.restrictions_raw = b"<html>not json</html>"
        out = check_account(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertIsNone(out["api_key_can_withdraw"])
        self.assertNotIn("warning", out)

    def test_api_restrictions_without_flag_no_false_warning(self):
        self.acct.response = account([], canWithdraw=True)
        self.acct.restrictions = {"enableReading": True}
        out = check_account(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertIsNone(out["api_key_can_withdraw"])
        self.assertNotIn("warning", out)

    def test_balances_capped_to_top_20(self):
        self.acct.response = account([{"asset": f"A{i}", "free": str(i + 1), "locked": "0"} for i in range(30)])
        out = check_account(self.env_path)
        self.assertEqual(len(out["nonzero_balances"]), 20)
        self.assertEqual(out["nonzero_total"], 30)
        self.assertEqual(out["nonzero_balances"][0]["asset"], "A29")

    def test_adapter_method(self):
        self.acct.response = account([])
        adapter = BinanceAdapter(self.cfg, BIN, env_path=self.env_path, env={}, live=False,
                                 stop_file=str(self.stop), ledger=self.ledger)
        out = adapter.check_account()
        self.assertTrue(out["ok"], out)
        self.assertEqual([c["path"] for c in self.acct.calls],
                         ["/api/v3/account", "/sapi/v1/account/apiRestrictions"])

    def test_invalid_signature_error(self):
        self.write_env(BINANCE_BASE_URL=self.acct.url, BINANCE_API_SECRET="wrong-secret-value")
        out = check_account(self.env_path)
        self.assertFalse(out["ok"])
        self.assertEqual(out["http_status"], 401)
        self.assertEqual(out["binance_code"], -1022)
        self.assertIn("firma", out["error"])
        self.assertIn("HTTP 401", out["error"])
        text = json.dumps(out)
        self.assertNotIn("wrong-secret-value", text)
        self.assertNotIn(KEY, text)

    def test_invalid_api_key_or_ip(self):
        self.acct.status = 401
        self.acct.response = {"code": -2015, "msg": "Invalid API-key, IP, or permissions for action."}
        out = check_account(self.env_path)
        self.assertFalse(out["ok"])
        self.assertEqual(out["binance_code"], -2015)
        self.assertIn("IP", out["error"])
        self.assert_no_secrets(out)

    def test_bad_request_error(self):
        self.acct.status = 400
        self.acct.response = {"code": -1021, "msg": "Timestamp for this request was 1000ms ahead of the server's time."}
        out = check_account(self.env_path)
        self.assertFalse(out["ok"])
        self.assertIn("HTTP 400", out["error"])
        self.assertIn("código Binance -1021", out["error"])
        self.assert_no_secrets(out)

    def test_error_message_echoing_secret_is_scrubbed(self):
        self.acct.status = 400
        self.acct.response = {"code": -1100, "msg": "Illegal characters found in parameter; " + KEY + " " + SECRET}
        out = check_account(self.env_path)
        self.assertFalse(out["ok"])
        self.assert_no_secrets(out)

    def test_missing_credentials(self):
        self.write_env(BINANCE_BASE_URL=self.acct.url, BINANCE_API_KEY=None)
        out = check_account(self.env_path)
        self.assertFalse(out["ok"])
        self.assertIn("BINANCE_API_KEY", out["error"])
        self.assertEqual(self.acct.calls, [])

    def test_network_failure(self):
        self.acct.close()
        out = check_account(self.env_path, timeout=2)
        self.acct = AccountMock()
        self.assertFalse(out["ok"])
        self.assertIn("No se pudo conectar", out["error"])
        self.assert_no_secrets(out)

    def test_response_echoing_secret_is_discarded(self):
        self.acct.response = account([{"asset": KEY, "free": "1", "locked": "0"}])
        out = check_account(self.env_path)
        self.assertEqual(out["nonzero_balances"][0]["asset"], "[oculto]")
        self.assert_no_secrets(out)


class UiAccountTests(AccountBase):
    def setUp(self):
        super().setUp()
        self.app = App(self.root / "app", process_env={})
        self.addCleanup(self.app.close)
        self.app.root.mkdir(parents=True, exist_ok=True)
        cfg = copy.deepcopy(self.cfg)
        self.app.save_config(cfg)
        self.app.set_secret("binance_key", KEY)
        self.app.set_secret("binance_secret", SECRET)
        self.app.set_binance_url(self.acct.url)
        self.server = LocalServer(self.app, 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        super().tearDown()

    def post(self, path, data=None, csrf=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}", "Origin": f"http://127.0.0.1:{self.port}",
             "Content-Type": "application/json"}
        if csrf:
            h["X-ZAPI-CSRF"] = self.server.csrf
        try:
            conn.request("POST", path, body=json.dumps(data or {}), headers=h)
            r = conn.getresponse()
            return r.status, r.read().decode("utf-8")
        finally:
            conn.close()

    def test_ui_endpoint_reads_account_while_paused(self):
        self.acct.response = account([{"asset": "USDT", "free": "0.00000000", "locked": "0.00000000"}])
        status, raw = self.post("/api/binance/test-account")
        self.assertEqual(status, 200, raw)
        out = json.loads(raw)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["account_type"], "SPOT")
        self.assertEqual(out["nonzero_balances"], [])
        self.assertTrue(self.acct.calls[0]["signature_ok"])
        self.assertNotIn(KEY, raw)
        self.assertNotIn(SECRET, raw)

    def test_ui_endpoint_reports_error_without_secrets(self):
        self.acct.status = 401
        self.acct.response = {"code": -2014, "msg": "API-key format invalid."}
        status, raw = self.post("/api/binance/test-account")
        self.assertEqual(status, 200, raw)
        out = json.loads(raw)
        self.assertFalse(out["ok"])
        self.assertIn("formato", out["error"])
        self.assertNotIn(KEY, raw)
        self.assertNotIn(SECRET, raw)

    def test_ui_endpoint_requires_csrf(self):
        status, _ = self.post("/api/binance/test-account", csrf=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.acct.calls, [])

    def test_ui_contains_button_in_both_languages(self):
        js = (Path(__file__).resolve().parents[1] / "bridge" / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Probar conexión / leer cuenta Binance", js)
        self.assertIn("Test Binance connection / read account", js)
        self.assertIn("/api/binance/test-account", js)
        self.assertIn("Permiso de retiro de la API key: ", js)
        self.assertIn("API key withdrawal permission: ", js)
        self.assertIn("Activo (recomendado desactivar)", js)
        self.assertIn("keyWithdraw === true) box.append", js)
        self.assertNotIn("canWithdraw: ", js)
        html = (Path(__file__).resolve().parents[1] / "bridge" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('data-i18n="localHttpNote"'), 2)
        self.assertIn("Este panel corre solo en tu computador (127.0.0.1, sin salir a internet).", js)
        self.assertIn("This panel runs strictly on your computer (127.0.0.1, no internet traffic).", js)
        self.assertEqual(self.app.status()["version"], "0.3.2")


if __name__ == "__main__":
    unittest.main()

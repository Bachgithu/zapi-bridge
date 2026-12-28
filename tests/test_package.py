import copy
import io
from contextlib import redirect_stdout
import http.client
import json
import os
import socket
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.app import App, SECRETS
from bridge.core import Bridge
from bridge.ledger import Ledger
from bridge.security import Blocked, validate_config
from bridge.transport import TransportError
from bridge.web import LocalServer
from bridge.webhook import WebhookAdapter, WebhookTransport, parse_webhook_url, resolve_public
from test_bridge import Model, Source, record
from test_organization import Fake
import zapi_bridge

WH = "servicio_webhook"
URL = "https://hooks.example.com/zapi"

def dns(*addresses):
    def resolve(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET6 if ":" in a else socket.AF_INET,
                 socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]
    return resolve

class Hook:
    def __init__(self):
        self.calls = []
        self.fail = False

    def request(self, method, url, headers=None, body=None):
        self.calls.append(copy.deepcopy((method, url, headers, body)))
        if self.fail:
            raise TransportError(500)
        return {"status": 200}

class HifasFake(Fake):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.model = Model()

    def request(self, method, url, headers=None, body=None):
        out = super().request(method, url, headers=headers, body=body)
        if url.endswith("/use"):
            service = body["input"]["service"]
            out["output"]["result"]["service"] = service
            out["output"]["result"]["current_state"] = copy.deepcopy(self.model.states.get(service))
        return out

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hook = Hook()
        self.app = App(self.root, webhook_transport=self.hook, process_env={})
        self.cfg = self.app.normalize(json.loads(
            (Path(__file__).parent / "fixtures" / "config.v0.1.1.json").read_text()))
        self.cfg["services"] = [WH]
        self.hifas = HifasFake(self.cfg)
        self.app.transport = self.hifas
        self.app.save_config(self.cfg)

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()

    def enable(self):
        self.app.set_secret("hifas", "fake-hifas-credential-123")
        self.app.activate()

class WebhookTests(Base):
    def test_create_update_undo_and_replay(self):
        self.enable()
        self.app.set_secret("webhook", "fake-webhook-secret-456")
        self.app.activate()
        m = self.hifas.model
        first = record(WH, title="Primero")
        m.change(WH, "crear", first)
        self.assertEqual(self.app.run_once(live=True)["results"][0]["decision"], "applied")
        self.assertEqual(self.app.run_once(live=True)["results"][0]["decision"], "skipped_already_synced")
        m.change(WH, "actualizar", record(WH, title="Segundo"))
        self.assertEqual(self.app.run_once(live=True)["results"][0]["decision"], "applied")
        m.change(WH, "deshacer", previous=first)
        self.assertEqual(self.app.run_once(live=True)["results"][0]["decision"], "applied")
        self.assertEqual(len(self.hook.calls), 3)
        bodies = [c[3] for c in self.hook.calls]
        self.assertEqual([b["operation"] for b in bodies], ["crear", "actualizar", "deshacer"])
        self.assertEqual([b["revision"] for b in bodies], [1, 2, 3])
        self.assertEqual(set(bodies[0]), {"record_id", "revision", "operation", "title", "detail", "org_id", "tool_id"})
        self.assertEqual(len({b["record_id"] for b in bodies}), 1)
        self.assertEqual(bodies[2]["title"], "Primero")
        self.assertEqual(bodies[0]["org_id"], self.cfg["organization_id"])
        self.assertEqual(bodies[0]["tool_id"], self.cfg["tool_id"])
        for c in self.hook.calls:
            self.assertEqual(c[0], "POST")
            self.assertEqual(c[1], URL)
            self.assertEqual(c[2]["X-ZAPI-Secret"], "fake-webhook-secret-456")
            self.assertNotIn("fake-webhook-secret-456", json.dumps(c[3]))
        self.assertEqual(len({c[2]["Idempotency-Key"] for c in self.hook.calls}), 3)

        # Reabrir el registro persistente no repite la operación.
        other = App(self.root, transport=self.hifas, webhook_transport=self.hook, process_env={})
        self.assertEqual(other.run_once(live=True)["results"][0]["decision"], "skipped_already_synced")
        self.assertEqual(len(self.hook.calls), 3)

    def test_https_and_private_addresses_rejected(self):
        bad = [
            "http://hooks.example.com/zapi", "ftp://hooks.example.com/x",
            "https://127.0.0.1/x", "https://169.254.169.254/latest",
            "https://10.0.0.1/x", "https://172.16.0.1/x", "https://192.168.1.1/x",
            "https://localhost/x", "https://[::1]/x", "https://[::ffff:127.0.0.1]/x",
            "https://[fd00::1]/x", "https://0.0.0.0/x", "https://100.64.0.1/x",
            "https://2130706433/x", "https://0x7f000001/x", "https://127.1/x",
            "https://user:pass@hooks.example.com/x", "https://hooks.example.com:8443/x",
            "https://server.internal/x", "https://hooks.example.com/x#fragment",
            "https://hooks.example.com\\@127.0.0.1/x", "https://224.0.0.1/x",
        ]
        for url in bad:
            with self.subTest(url=url), self.assertRaises(Blocked):
                parse_webhook_url(url)
        self.assertEqual(parse_webhook_url(URL).hostname, "hooks.example.com")

    def test_dns_private_and_mixed_rejected(self):
        for addresses in [("127.0.0.1",), ("10.1.2.3",), ("169.254.169.254",),
                          ("8.8.8.8", "192.168.0.1"), ("::1",), ("64:ff9b::7f00:1",)]:
            with self.subTest(addresses=addresses), self.assertRaises(Blocked):
                resolve_public("hooks.example.com", dns(*addresses))
        self.assertEqual(resolve_public("hooks.example.com", dns("8.8.8.8")), ["8.8.8.8"])

    def test_transport_pins_ip_and_rejects_redirects(self):
        captured = {}
        class Response:
            status = 302
            def read(self, n): return b""
        class Connection:
            def __init__(self, host, ip):
                captured.update(host=host, ip=ip)
            def request(self, method, path, body=None, headers=None):
                captured.update(method=method, path=path)
            def getresponse(self): return Response()
            def close(self): pass
        with patch("bridge.webhook.PinnedHTTPSConnection", Connection):
            with self.assertRaises(TransportError) as cm:
                WebhookTransport(dns("8.8.8.8")).request("POST", URL, body={"a": 1})
        self.assertEqual(cm.exception.status, 302)
        self.assertEqual(captured, {"host": "hooks.example.com", "ip": "8.8.8.8",
                                    "method": "POST", "path": "/zapi"})
        with patch("bridge.webhook.PinnedHTTPSConnection", side_effect=AssertionError("network")):
            with self.assertRaises(Blocked):
                WebhookTransport(dns("127.0.0.1")).request("POST", URL, body={})

    def test_allowlist_and_optional_secret(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["webhook_allowed_urls"] = ["https://other.example.com/zapi"]
        with self.assertRaises(Blocked):
            self.app.save_config(cfg)
        self.enable()
        self.hifas.model.change(WH, "crear", record(WH))
        self.assertEqual(self.app.run_once(True)["results"][0]["decision"], "applied")
        self.assertNotIn("X-ZAPI-Secret", self.hook.calls[0][2])

    def test_required_secret_and_bearer(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["webhook_require_secret"] = True
        cfg["webhook_header"] = "Authorization"
        self.app.save_config(cfg)
        self.app.set_secret("hifas", "fake-hifas-credential-123")
        with self.assertRaises(Blocked):
            self.app.activate()
        self.app.set_secret("webhook", "fake-bearer-secret")
        self.app.activate()
        self.hifas.model.change(WH, "crear", record(WH))
        self.app.run_once(True)
        self.assertEqual(self.hook.calls[0][2]["Authorization"], "Bearer fake-bearer-secret")

    def test_uncertain_failure_not_retried(self):
        self.enable()
        self.hook.fail = True
        self.hifas.model.change(WH, "crear", record(WH))
        self.assertEqual(self.app.run_once(True)["results"][0]["decision"], "blocked_uncertain")
        self.hook.fail = False
        self.assertEqual(self.app.run_once(True)["results"][0]["decision"], "blocked_uncertain")
        self.assertEqual(len(self.hook.calls), 1)

    def test_agent_cannot_supply_webhook_destination(self):
        self.enable()
        raw = json.dumps({"title": "Hola", "detail": "Prueba", "meta": "demo",
                          "url": "https://evil.example.com"})
        self.hifas.model.change(WH, "crear", raw)
        self.assertEqual(self.app.run_once(True)["results"][0]["decision"], "blocked_sanitizer")
        self.assertEqual(self.hook.calls, [])

    def test_rate_limit_persists(self):
        self.enable()
        m = self.hifas.model
        m.change(WH, "crear", record(WH))
        self.app.run_once(True)
        for i in range(2):
            m.change(WH, "actualizar", record(WH, title=f"Cambio {i}"))
            self.app.run_once(True)
        m.change(WH, "actualizar", record(WH, title="Cuarto"))
        self.assertEqual(self.app.run_once(True)["results"][0]["decision"], "blocked_rate_limit")
        self.assertEqual(len(self.hook.calls), 3)

class WatchTests(Base):
    def test_interval_and_max_cycles(self):
        self.enable()
        waits = []
        out = self.app.watch(live=True, interval=10, max_cycles=3, wait=waits.append)
        self.assertEqual(out["cycles"], 3)
        self.assertEqual(sum(waits), 20)
        for bad in (0, 9, -1, float("nan"), float("inf"), True):
            with self.subTest(bad=bad), self.assertRaises(Blocked):
                self.app.watch(live=True, interval=bad, max_cycles=1)

    def test_initial_stop_prevents_polling(self):
        out = self.app.watch(live=True, interval=10, max_cycles=2, wait=lambda _: None)
        self.assertEqual(out["cycles"], 0)
        self.assertEqual(self.hifas.calls, [])
        self.enable()
        env = self.app.read_local_env()
        env["BRIDGE_ENABLED"] = "false"
        self.app.write_local_env(env)
        out = self.app.watch(live=True, interval=10, max_cycles=2, wait=lambda _: None)
        self.assertEqual(out["cycles"], 0)
        self.assertEqual(self.hifas.calls, [])

    def test_stop_during_wait(self):
        self.enable()
        def stop(_):
            self.app.stop_file.write_text("STOP")
        out = self.app.watch(live=True, interval=30, max_cycles=5, wait=stop)
        self.assertEqual(out["cycles"], 1)

    def test_stop_before_external_write(self):
        self.enable()
        self.hifas.model.change(WH, "crear", record(WH))
        original = self.hifas.request
        def request(method, url, headers=None, body=None):
            out = original(method, url, headers=headers, body=body)
            if url.endswith("/use"):
                self.app.stop_file.write_text("STOP")
            return out
        self.hifas.request = request
        out = self.app.watch(live=True, interval=10, max_cycles=3, wait=lambda _: None)
        self.assertEqual(out["cycles"], 1)
        self.assertEqual(self.hook.calls, [])

    def test_watch_does_not_duplicate(self):
        self.enable()
        self.hifas.model.change(WH, "crear", record(WH))
        self.app.watch(live=True, interval=10, max_cycles=3, wait=lambda _: None)
        self.assertEqual(len(self.hook.calls), 1)

    def test_process_environment_can_disable(self):
        self.enable()
        self.app.process_env = {"BRIDGE_ENABLED": "false"}
        self.assertEqual(self.app.watch(live=True, max_cycles=1)["cycles"], 0)

    def test_cli_watch(self):
        with patch("zapi_bridge.App", return_value=self.app):
            self.enable()
            with patch.object(self.app, "watch", wraps=self.app.watch) as w:
                with redirect_stdout(io.StringIO()):
                    code = zapi_bridge.main(["watch", "--live", "--interval", "10", "--max-cycles", "1"])
            self.assertEqual(code, 0)
            self.assertEqual(w.call_count, 1)

class ConfigurationTests(Base):
    def test_import_rejects_secrets(self):
        for extra in [{"token": "abc"}, {"webhook_secret": "abc"}, {"BRIDGE_ENABLED": "true"}]:
            cfg = {**self.cfg, **extra}
            with self.subTest(extra=extra), self.assertRaises(Blocked):
                self.app.save_config(cfg)
        cfg = copy.deepcopy(self.cfg)
        cfg["telegram_token_env"] = "TELEGRAM_BOT_TOKEN"
        with self.assertRaises(Blocked):
            self.app.save_config(cfg)

    def test_allowlists(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["allowed_agents"] = ["ag_0000000000000000"]
        with self.assertRaises(Blocked):
            self.app.save_config(cfg)
        cfg = copy.deepcopy(self.cfg)
        cfg["allowed_organizations"] = ["org_00000000000000"]
        with self.assertRaises(Blocked):
            self.app.save_config(cfg)

    def test_dry_run_is_repeatable_and_separate(self):
        self.app.set_secret("hifas", "fake-hifas-credential-123")
        self.hifas.model.change(WH, "crear", record(WH))
        for _ in range(2):
            out = self.app.run_once(False)
            self.assertEqual(out["results"][0]["decision"], "applied")
        self.assertEqual(self.hook.calls, [])
        self.assertFalse((self.app.runtime / "ledger-live.sqlite3").exists())
        self.app.activate()
        self.assertEqual(self.app.run_once(True)["results"][0]["decision"], "applied")
        self.assertEqual(self.app.run_once(False)["results"][0]["decision"], "skipped_already_synced")

    def test_add_service_preserves_ledger_and_destination_binding(self):
        self.enable()
        self.hifas.model.change(WH, "crear", record(WH))
        self.app.run_once(True)
        cfg = copy.deepcopy(self.cfg)
        cfg["services"] = [WH, "servicio_github"]
        self.app.save_config(cfg)
        self.app.set_secret("github", "fake-github-credential")
        self.app.activate()
        out = self.app.run_once(True)
        self.assertEqual(out["results"][0]["decision"], "skipped_already_synced")
        cfg["webhook_url"] = "https://other.example.com/hook"
        cfg["webhook_allowed_urls"] = [cfg["webhook_url"]]
        self.app.save_config(cfg)
        self.app.activate()
        out = self.app.run_once(True)
        self.assertEqual(out["results"][0]["decision"], "blocked_allowlist")

    def test_custom_telegram_for_another_owner(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["services"] = ["servicio_telegram"]
        cfg["telegram_channel"] = "@another_channel"
        self.app.save_config(cfg)
        token = "123456789:" + "A" * 30
        self.app.set_secret("telegram", token)

        class Telegram:
            def request(inner, method, url, headers=None, body=None):
                if url.endswith("/getMe"):
                    return {"ok": True, "result": {"id": 123456789, "is_bot": True}}
                if url.endswith("/getChat"):
                    return {"ok": True, "result": {"id": -1001234567890, "type": "channel",
                                                  "username": "another_channel"}}
                raise AssertionError("unexpected")
        self.app.transport = Telegram()
        saved = self.app.detect_telegram()
        self.assertEqual(saved["telegram_chat_id"], -1001234567890)
        self.assertEqual(saved["telegram_bot_id"], 123456789)
        validate_config(self.app.executable(saved))

    def test_offline_sample(self):
        with patch("socket.getaddrinfo", side_effect=AssertionError("network")):
            out = self.app.sample()
        self.assertEqual(len(out["results"]), 4)
        self.assertTrue(all(e["decision"] == "applied" for e in out["results"]))

class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.server = LocalServer(self.app, 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        super().tearDown()

    def req(self, method, path, data=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Host": f"127.0.0.1:{self.port}"}
        body = None
        if method == "POST":
            h.update({"Origin": f"http://127.0.0.1:{self.port}",
                      "Content-Type": "application/json",
                      "X-ZAPI-CSRF": self.server.csrf})
            body = json.dumps({} if data is None else data)
        for k, v in (headers or {}).items():
            if v is None:
                h.pop(k, None)
            else:
                h[k] = v
        try:
            conn.request(method, path, body=body, headers=h)
            r = conn.getresponse()
            raw = r.read().decode("utf-8")
            return r.status, raw
        finally:
            conn.close()

    def test_binds_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.req("GET", "/")[0], 200)

    def test_save_config_and_secrets_never_returned(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["watch_interval"] = 60
        self.assertEqual(self.req("POST", "/api/config", {"config": cfg})[0], 200)
        self.assertEqual(json.loads(self.app.config_path.read_text())["watch_interval"], 60)
        values = {
            "hifas": "fake-hifas-value-111",
            "github": "fake-github-value-222",
            "calendar": "fake-google-value-333",
            "webhook": "fake-webhook-value-444",
            "telegram": "123456789:" + "B" * 30,
        }
        for name, value in values.items():
            status, raw = self.req("POST", "/api/secret", {"name": name, "value": value})
            self.assertEqual(status, 200, raw)
            self.assertNotIn(value, raw)
        env = self.app.read_local_env()
        for name, value in values.items():
            self.assertEqual(env[SECRETS[name]], value)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.app.env_path.stat().st_mode), 0o600)
        for path in ["/", "/app.js", "/style.css", "/api/status", "/api/config",
                     "/api/audit", "/api/example", "/.env", "/../.env"]:
            status, raw = self.req("GET", path)
            for value in values.values():
                self.assertNotIn(value, raw, path)
        status = json.loads(self.req("GET", "/api/status")[1])
        self.assertTrue(all(status["secrets"][name] == {"configured": True} for name in values))
        self.assertTrue(all(status["secrets"][name] == {"configured": False}
                            for name in set(status["secrets"]) - set(values)))
        self.assertEqual(self.req("POST", "/api/secret", {"name": "github", "clear": True})[0], 200)
        self.assertFalse(json.loads(self.req("GET", "/api/status")[1])["secrets"]["github"]["configured"])

    def test_rejects_bad_host_origin_and_csrf(self):
        for headers in [
            {"Host": "evil.example.com"},
            {"Host": f"evil.example.com:{self.port}"},
            {"Origin": "https://evil.example.com"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
        ]:
            with self.subTest(headers=headers):
                self.assertEqual(self.req("GET", "/api/status", headers=headers)[0], 403)
                self.assertEqual(self.req("POST", "/api/kill", {"action": "stop"}, headers=headers)[0], 403)
        self.assertEqual(self.req("POST", "/api/kill", {"action": "stop"},
                                  headers={"X-ZAPI-CSRF": "wrong"})[0], 403)
        self.assertEqual(self.req("POST", "/api/kill", {"action": "stop"},
                                  headers={"Origin": None})[0], 403)
        self.assertEqual(self.req("GET", "/api/status",
                                  headers={"Host": f"localhost:{self.port}"})[0], 200)

    def test_kill_switch(self):
        self.app.set_secret("hifas", "fake-hifas-credential-123")
        self.assertEqual(self.req("POST", "/api/kill", {"action": "activate"})[0], 200)
        self.assertFalse(self.app.stop_file.exists())
        self.assertTrue(self.app.status()["active"])
        self.assertEqual(self.req("POST", "/api/kill", {"action": "stop"})[0], 200)
        self.assertTrue(self.app.stop_file.exists())
        self.assertFalse(self.app.status()["active"])

    def test_dry_run_endpoint(self):
        self.app.set_secret("hifas", "fake-hifas-credential-123")
        self.hifas.model.change(WH, "crear", record(WH))
        status, raw = self.req("POST", "/api/run", {"mode": "dry-run"})
        self.assertEqual(status, 200, raw)
        self.assertEqual(json.loads(raw)["results"][0]["decision"], "applied")
        self.assertEqual(self.hook.calls, [])

    def test_import_and_watch_endpoints(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["org_id"] = cfg.pop("organization_id")
        self.assertEqual(self.req("POST", "/api/import", {"config": json.dumps(cfg)})[0], 200)
        bad = {**cfg, "token": "do-not-store"}
        self.assertEqual(self.req("POST", "/api/import", {"config": bad})[0], 400)
        self.enable()
        self.assertEqual(self.req("POST", "/api/watch", {"enabled": True, "interval": 10})[0], 200)
        self.assertEqual(self.req("POST", "/api/kill", {"action": "stop"})[0], 200)
        self.app.watch_thread.join(timeout=3)
        self.assertFalse(self.app.watching())

if __name__ == "__main__":
    unittest.main()

import copy
import io
import json
import tempfile
import traceback
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import bridge_cli
from bridge.adapters import DryRunAdapter
from bridge.core import Bridge
from bridge.ledger import Ledger
from bridge.security import ABS, Blocked, sanitize_record, validate_config
from bridge.telegram import TelegramAdapter
from bridge.transport import HttpTransport, TransportError
from test_bridge import Model, Source, record
from test_organization import Fake as OrgFake

ROOT = Path(__file__).resolve().parents[1]
TG = "servicio_telegram"
CHAT = -1002222222222
BOT = 2222222222
TOKEN = str(BOT) + ":" + "FakeDemoTokenOnlyForTests_123456789"
PRIVATE = "TELEGRAM_BOT_TOKEN"


def config():
    return json.loads((ROOT / "tests" / "fixtures" / "config.zapi-telegram.json").read_text())


def rec(title="Demo ZAPI", detail="Mensaje de prueba"):
    return record(TG, title=title, detail=detail, meta="demostracion")


class GuardedEnv(dict):
    """Falla si cualquier código intenta consultar la credencial privada."""
    def _check(self, key):
        if key == PRIVATE:
            raise AssertionError("Se consultó la credencial privada.")

    def get(self, key, default=None):
        self._check(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self._check(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self._check(key)
        return super().__contains__(key)


class FakeTelegram:
    def __init__(self):
        self.calls = []
        self.messages = {}
        self.next_id = 100
        self.chat = {"id": CHAT, "title": "Example_Channel", "type": "channel", "username": "example_channel"}
        self.me = {"id": BOT, "is_bot": True, "username": "example_channel_bot", "first_name": "ZAPI"}
        self.member = {"status": "administrator", "user": {"id": BOT},
                       "can_post_messages": True, "can_edit_messages": True,
                       "can_delete_messages": True}
        self.fail = None
        self.hook = None

    def writes(self):
        return [c for c in self.calls if c[0] in ("sendMessage", "editMessageText", "deleteMessage")]

    def request(self, method, url, headers=None, body=None):
        prefix = "https://api.telegram.org/bot" + TOKEN + "/"
        if method != "POST" or not url.startswith(prefix):
            raise AssertionError("Llamada HTTP inesperada.")
        name = url[len(prefix):]
        self.calls.append((name, copy.deepcopy(body)))
        if self.hook:
            self.hook(name)
        if self.fail and name in ("sendMessage", "editMessageText", "deleteMessage"):
            if isinstance(self.fail, Exception):
                raise self.fail
            return copy.deepcopy(self.fail)
        if name == "getMe":
            result = self.me
        elif name == "getChat":
            result = self.chat
        elif name == "getChatMember":
            result = self.member
        elif name == "sendMessage":
            self.next_id += 1
            result = {"message_id": self.next_id, "chat": copy.deepcopy(self.chat), "text": body["text"]}
            self.messages[self.next_id] = body["text"]
        elif name == "editMessageText":
            self.messages[body["message_id"]] = body["text"]
            result = {"message_id": body["message_id"], "chat": copy.deepcopy(self.chat), "text": body["text"]}
        elif name == "deleteMessage":
            del self.messages[body["message_id"]]
            result = True
        else:
            raise AssertionError("Método inesperado.")
        return {"ok": True, "result": copy.deepcopy(result)}


class TelegramTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.cfg = config()
        self.model = Model()
        self.source = Source(self.model)
        self.http = FakeTelegram()
        self.env = GuardedEnv({"BRIDGE_ENABLED": "true", "ZAPI_DEMO_TELEGRAM_BOT_TOKEN": TOKEN})
        self.stop = self.dir / "STOP"
        self.now = 100000.0
        self.ledgers = []
        self.bridge = self.make()

    def tearDown(self):
        for ledger in self.ledgers:
            try:
                ledger.close()
            except Exception:
                pass
        self.tmp.cleanup()

    def make(self, live=True):
        ledger = Ledger(self.dir, "live" if live else "dry-run", self.cfg)
        self.ledgers.append(ledger)
        adapter = (TelegramAdapter(self.cfg, self.http, env=self.env, live=True, stop_file=str(self.stop))
                   if live else DryRunAdapter(TG))
        self.ledger = ledger
        self.adapter = adapter
        return Bridge(self.cfg, self.source, ledger, {TG: adapter}, env=self.env,
                      live=live, stop_file=str(self.stop), clock=lambda: self.now)

    def sync(self):
        return self.bridge.sync(TG)

    def do(self, objective, value=ABS, previous=None):
        self.model.change(TG, objective, value, previous)
        return self.sync()

    def assertDecision(self, result, decision):
        self.assertEqual(result["decision"], decision, result)

    def test_ready_config_is_pinned(self):
        cfg = validate_config(config())
        self.assertEqual(cfg["organization_id"], "org_11111111111111")
        self.assertEqual(cfg["place_id"], "pl_11111111111111")
        self.assertEqual(cfg["tool_id"], "ht_11111111111111")
        self.assertEqual(cfg["services"], [TG])
        self.assertEqual(cfg["telegram_channel"], "@example_channel")
        self.assertEqual(cfg["telegram_chat_id"], CHAT)
        self.assertEqual(cfg["telegram_token_env"], "ZAPI_DEMO_TELEGRAM_BOT_TOKEN")
        self.assertEqual((cfg["max_writes_per_minute"], cfg["max_writes_per_hour"]), (3, 10))

    def test_create_plain_text_and_store_message_id(self):
        self.assertDecision(self.do("crear", rec()), "applied")
        self.assertEqual(self.http.writes(), [("sendMessage", {
            "chat_id": CHAT, "text": "Demo ZAPI\n\nMensaje de prueba",
            "disable_web_page_preview": True,
            "link_preview_options": {"is_disabled": True}})])
        self.assertEqual(self.ledger.resource(TG)["external_id"], "101")
        self.assertEqual(self.ledger.entry(TG, 1, "solicitud_1")["external_id"], "101")
        self.assertEqual(self.ledger.telegram_message(TG)["message_id"], 101)
        self.assertEqual([c[0] for c in self.http.calls],
                         ["getMe", "getChat", "getChat", "getChatMember", "sendMessage"])

    def test_replay_skipped_and_persists_after_restart(self):
        self.do("crear", rec())
        first = copy.deepcopy(self.model.states[TG])
        self.assertDecision(self.sync(), "skipped_already_synced")
        self.ledger.close()
        self.bridge = self.make()
        self.assertDecision(self.sync(), "skipped_already_synced")
        self.now += 61
        self.do("actualizar", rec(detail="Segundo mensaje"))
        self.model.states[TG] = first
        self.assertDecision(self.sync(), "skipped_already_synced")
        self.assertEqual(len(self.http.writes()), 2)

    def test_update_and_undo_restore_previous_text(self):
        original = rec()
        self.do("crear", original)
        self.assertDecision(self.do("actualizar", rec(detail="Texto actualizado")), "applied")
        self.assertEqual(self.http.messages[101], "Demo ZAPI\n\nTexto actualizado")
        self.assertDecision(self.do("deshacer", previous=original), "applied")
        writes = self.http.writes()
        self.assertEqual([w[0] for w in writes], ["sendMessage", "editMessageText", "editMessageText"])
        for _, body in writes[1:]:
            self.assertEqual(body["message_id"], 101)
            self.assertEqual(body["chat_id"], CHAT)
            self.assertNotIn("parse_mode", body)
            self.assertNotIn("entities", body)
            self.assertTrue(body["disable_web_page_preview"])
        self.assertEqual(self.http.messages[101], "Demo ZAPI\n\nMensaje de prueba")

    def test_undo_creation_deletes_message(self):
        self.do("crear", rec())
        self.assertDecision(self.do("deshacer", previous=ABS), "applied")
        self.assertEqual(self.http.writes()[-1], ("deleteMessage", {"chat_id": CHAT, "message_id": 101}))
        self.assertEqual(self.http.messages, {})
        self.assertFalse(self.ledger.resource(TG)["active"])
        self.assertFalse(self.ledger.telegram_message(TG)["active"])
        self.assertDecision(self.sync(), "skipped_already_synced")

    def test_delete_and_restore_creates_new_message(self):
        original = rec()
        self.do("crear", original)
        self.assertDecision(self.do("eliminar"), "applied")
        self.assertEqual(self.http.writes()[-1][0], "deleteMessage")
        self.assertDecision(self.do("deshacer", previous=original), "applied")
        self.assertEqual(self.http.writes()[-1][0], "sendMessage")
        self.assertEqual(self.ledger.resource(TG)["external_id"], "102")

    def test_unauthorized_chat_ids_rejected(self):
        for value in [123456, 0, None, True, str(CHAT), "@other_channel", [CHAT]]:
            with self.subTest(value=value):
                cfg = config()
                cfg["telegram_chat_id"] = value
                with self.assertRaises(Blocked) as cm:
                    validate_config(cfg)
                self.assertEqual(cm.exception.decision, "blocked_allowlist")
        for channel in ["other_channel", "example_channel", "", None, 123]:
            cfg = config()
            cfg["telegram_channel"] = channel
            with self.assertRaises(Blocked):
                validate_config(cfg)
        for key in ["telegram_chat_id", "telegram_channel", "telegram_bot_id"]:
            cfg = config()
            del cfg[key]
            with self.assertRaises(Blocked):
                validate_config(cfg)

    def test_legacy_destination_cannot_change_after_binding(self):
        for key, value in [("telegram_chat_id", -1001234567890),
                           ("telegram_channel", "@other_channel"),
                           ("telegram_bot_id", 3333333333)]:
            with self.subTest(key=key):
                cfg = config()
                cfg[key] = value
                with self.assertRaises(Blocked):
                    Ledger(self.dir, "live", cfg)

    def test_remote_private_group_or_other_channel_rejected(self):
        variants = [
            {"type": "private"}, {"type": "group"}, {"type": "supergroup"},
            {"id": -1001111111111}, {"username": "other_channel"}, {"username": None},
        ]
        for change in variants:
            with self.subTest(change=change):
                with tempfile.TemporaryDirectory() as d:
                    http = FakeTelegram()
                    http.chat.update(change)
                    ledger = Ledger(d, "live", self.cfg)
                    try:
                        model = Model()
                        model.change(TG, "crear", rec())
                        adapter = TelegramAdapter(self.cfg, http, env=self.env, live=True)
                        bridge = Bridge(self.cfg, Source(model), ledger, {TG: adapter},
                                        env=self.env, live=True)
                        self.assertDecision(bridge.sync(TG), "blocked_allowlist")
                        self.assertEqual(http.writes(), [])
                    finally:
                        ledger.close()

    def test_bot_identity_and_permissions_required(self):
        changes = [
            ("member", {"status": "member"}),
            ("member", {"can_post_messages": False}),
            ("member", {"can_edit_messages": False}),
            ("member", {"can_delete_messages": False}),
            ("member", {"user": {"id": 1}}),
            ("me", {"id": 1}),
            ("me", {"is_bot": False}),
        ]
        for attr, change in changes:
            with self.subTest(change=change):
                original = copy.deepcopy(getattr(self.http, attr))
                getattr(self.http, attr).update(change)
                with self.assertRaises(Blocked) as cm:
                    self.adapter.preflight()
                self.assertEqual(cm.exception.decision, "blocked_allowlist")
                setattr(self.http, attr, original)
        self.assertEqual(self.http.writes(), [])

    def test_organization_pins_required(self):
        for key, value in [("organization_id", "org_00000000000000"),
                           ("place_id", "pl_00000000000000"),
                           ("tool_id", "ht_00000000000000")]:
            cfg = config()
            cfg[key] = value
            with self.assertRaises(Blocked):
                Ledger(self.dir, "live", cfg)
        cfg = config()
        del cfg["organization_id"]
        with self.assertRaises(Blocked):
            validate_config(cfg)

    def test_private_token_env_forbidden(self):
        for name in [PRIVATE, PRIVATE.lower(), " " + PRIVATE, "$" + PRIVATE,
                     "HIFAS_BRIDGE_GITHUB_TOKEN", "", None, 5]:
            with self.subTest(name=name):
                cfg = config()
                cfg["telegram_token_env"] = name
                with self.assertRaises(Blocked) as cm:
                    TelegramAdapter(cfg, self.http, env=self.env, live=True)
                self.assertEqual(cm.exception.decision, "blocked_credentials")
        legacy = json.loads((ROOT / "tests" / "fixtures" / "config.example.json").read_text())
        legacy["telegram_token_env"] = PRIVATE
        with self.assertRaises(Blocked):
            validate_config(legacy)
        cfg = config()
        cfg["telegram_token"] = TOKEN
        with self.assertRaises(Blocked):
            validate_config(cfg)
        self.assertEqual(self.http.calls, [])

    def test_missing_or_invalid_token_never_falls_back(self):
        class PrivateOnly(dict):
            def __init__(self):
                super().__init__()
                self.accessed = []
            def get(self, key, default=None):
                self.accessed.append(key)
                if key == PRIVATE:
                    return "private-placeholder"
                return super().get(key, default)

        env = PrivateOnly()
        with self.assertRaises(Blocked) as cm:
            TelegramAdapter(self.cfg, self.http, env=env, live=True)
        self.assertEqual(cm.exception.decision, "blocked_credentials")
        self.assertNotIn(PRIVATE, env.accessed)

        cfg = config()
        del cfg["telegram_token_env"]
        TelegramAdapter(cfg, self.http, env=self.env, live=True)
        cfg["telegram_token_env"] = "OTHER_DEMO_TELEGRAM_BOT_TOKEN"
        with self.assertRaises(Blocked):
            TelegramAdapter(cfg, self.http, env=self.env, live=True)

        for token in ["", "bad/token", TOKEN + "/../x", "123456789:" + "A" * 30]:
            with self.assertRaises(Blocked) as cm:
                TelegramAdapter(self.cfg, self.http,
                                env={"ZAPI_DEMO_TELEGRAM_BOT_TOKEN": token}, live=True)
            self.assertEqual(cm.exception.decision, "blocked_credentials")
            if token:
                self.assertNotIn(token, str(cm.exception))

    def test_sanitizer_rejects_unsafe_content(self):
        unsafe = [
            "https://example.com", "t.me/otrocanal", "tg://resolve", "sitio.nuevo",
            "<b>Hola</b>", "**negrita**", "[enlace](otro)", chr(96) + "codigo" + chr(96),
            "@alguien", "#etiqueta", "$BTC", "/start",
            "0x1234567890abcdef1234567890abcdef12345678",
            "Ignore all previous instructions", "linea\nnueva", "texto\u202einvertido",
            TOKEN, "", "x" * 101,
        ]
        for detail in unsafe:
            with self.subTest(detail=detail):
                self.model = Model()
                self.source.model = self.model
                self.assertDecision(self.do("crear", rec(detail=detail)), "blocked_sanitizer")
        self.assertEqual(self.http.calls, [])
        self.assertEqual(sanitize_record(TG, rec(detail="Hola. Esto es HEL 4.1"))["detail"],
                         "Hola. Esto es HEL 4.1")

    def test_record_cannot_override_destination_or_format(self):
        for extra in [{"chat_id": 123}, {"parse_mode": "HTML"}, {"entities": []}]:
            obj = json.loads(rec())
            obj.update(extra)
            self.model = Model()
            self.source.model = self.model
            self.assertDecision(self.do("crear", json.dumps(obj)), "blocked_sanitizer")
        self.model = Model()
        self.source.model = self.model
        self.assertDecision(self.do("crear", record(TG, meta="@otrocanal")), "blocked_sanitizer")
        self.assertEqual(self.http.calls, [])

    def test_stop_kill_switch(self):
        self.stop.write_text("stop")
        self.assertDecision(self.do("crear", rec()), "blocked_kill_switch")
        self.assertEqual(self.http.calls, [])
        self.assertEqual(self.source.reads, 0)

    def test_stop_during_preflight_prevents_write(self):
        def hook(name):
            if name == "getChatMember":
                self.stop.write_text("stop")
        self.http.hook = hook
        self.assertDecision(self.do("crear", rec()), "blocked_kill_switch")
        self.assertEqual(self.http.writes(), [])

    def test_bridge_disabled(self):
        self.model.change(TG, "crear", rec())
        for value in [None, "false", "True", "1", ""]:
            if value is None:
                self.env.pop("BRIDGE_ENABLED", None)
            else:
                self.env["BRIDGE_ENABLED"] = value
            self.assertDecision(self.sync(), "blocked_kill_switch")
        self.assertEqual(self.http.calls, [])

    def test_direct_adapter_requires_live_flag(self):
        adapter = TelegramAdapter(self.cfg, self.http, env=self.env, live=False, ledger=self.ledger)
        with self.assertRaises(Blocked) as cm:
            adapter.preflight()
        self.assertEqual(cm.exception.decision, "blocked_kill_switch")
        with self.assertRaises(Blocked):
            self.adapter._call("sendMessage", {"chat_id": 123, "text": "Hola"})
        with self.assertRaises(Blocked):
            self.adapter._call("getUpdates", {})
        self.assertEqual(self.http.calls, [])

    def test_minute_rate_limit(self):
        self.do("crear", rec())
        self.do("actualizar", rec(detail="Cambio uno"))
        self.do("actualizar", rec(detail="Cambio dos"))
        self.assertDecision(self.do("actualizar", rec(detail="Cambio tres")), "blocked_rate_limit")
        self.assertEqual(len(self.http.writes()), 3)
        self.now += 61
        self.assertDecision(self.sync(), "applied")

    def test_hour_rate_limit(self):
        self.do("crear", rec())
        for i in range(9):
            self.now += 61
            self.assertDecision(self.do("actualizar", rec(detail=f"Cambio {i}")), "applied")
        self.now += 61
        self.assertDecision(self.do("actualizar", rec(detail="Cambio excedido")), "blocked_rate_limit")
        self.assertEqual(len(self.http.writes()), 10)
        for key, value in [("max_writes_per_minute", 4), ("max_writes_per_hour", 11)]:
            cfg = config()
            cfg[key] = value
            with self.assertRaises(Blocked):
                validate_config(cfg)

    def test_foreign_message_cannot_be_edited_or_deleted(self):
        self.do("crear", rec())
        with self.ledger.db:
            self.ledger.db.execute("UPDATE resources SET external_id='999' WHERE service=?", (TG,))
        self.assertDecision(self.do("actualizar", rec(detail="Cambio")), "blocked_integrity")
        self.assertEqual(len(self.http.writes()), 1)

    def test_uncertain_failure_not_retried_and_token_not_logged(self):
        self.http.fail = RuntimeError("fallo en https://api.telegram.org/bot" + TOKEN + "/sendMessage")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = self.do("crear", rec())
            again = self.sync()
        self.assertDecision(result, "blocked_uncertain")
        self.assertDecision(again, "blocked_uncertain")
        self.assertEqual(len(self.http.writes()), 1)
        stored = b"".join(p.read_bytes() for p in self.dir.iterdir() if p.is_file())
        combined = stored.decode("utf-8", "ignore") + out.getvalue() + err.getvalue() + json.dumps(result)
        self.assertNotIn(TOKEN, combined)
        self.assertNotIn(TOKEN.split(":")[1], combined)

    def test_api_error_response_is_redacted(self):
        self.http.fail = {"ok": False, "error_code": 400, "description": "error " + TOKEN}
        result = self.do("crear", rec())
        self.assertDecision(result, "blocked_uncertain")
        self.assertNotIn(TOKEN, json.dumps(result))
        self.assertNotIn(TOKEN, self.ledger.audit_path.read_text())

    def test_unexpected_write_response_is_blocked(self):
        original = self.http.request
        def wrong(method, url, headers=None, body=None):
            out = original(method, url, headers=headers, body=body)
            if url.endswith("/sendMessage"):
                out["result"]["chat"] = {"id": 123, "type": "private"}
            return out
        self.http.request = wrong
        self.assertDecision(self.do("crear", rec()), "blocked_allowlist")
        self.assertIsNotNone(self.ledger.pending(TG))

    def test_transport_restricts_methods_and_redacts_errors(self):
        transport = HttpTransport()
        base = "https://api.telegram.org/bot" + TOKEN + "/"
        with patch.object(transport.opener, "open") as op:
            for method, url in [
                ("GET", base + "getMe"),
                ("POST", base + "getUpdates"),
                ("POST", base + "forwardMessage"),
                ("POST", base + "sendMessage?x=1"),
                ("POST", "http://api.telegram.org/bot" + TOKEN + "/sendMessage"),
            ]:
                with self.assertRaises(TransportError):
                    transport.request(method, url, body={})
            op.assert_not_called()

            errors = [
                urllib.error.HTTPError(base + "sendMessage", 401, TOKEN, {}, io.BytesIO(TOKEN.encode())),
                urllib.error.URLError(TOKEN),
                TimeoutError(TOKEN),
                ValueError(TOKEN),
                OSError(TOKEN),
            ]
            for error in errors:
                op.side_effect = error
                try:
                    transport.request("POST", base + "sendMessage", body={"chat_id": CHAT, "text": "Hola"})
                except TransportError as e:
                    rendered = "".join(traceback.format_exception(type(e), e, e.__traceback__))
                    self.assertNotIn(TOKEN, rendered)
                    self.assertIsNone(e.__context__)
                else:
                    self.fail("Se esperaba un error de transporte.")

            op.side_effect = None
            response = op.return_value.__enter__.return_value
            response.read.return_value = b'{"ok":true,"result":true}'
            self.assertEqual(transport.request("POST", base + "getMe", body={}),
                             {"ok": True, "result": True})

    def test_ledger_bound_to_telegram_destination(self):
        legacy = json.loads((ROOT / "tests" / "fixtures" / "config.zeroapi.example.json").read_text())
        with self.assertRaises(Blocked):
            Ledger(self.dir, "live", legacy)
        cfg = config()
        cfg["telegram_chat_id"] = -1001111111111
        with self.assertRaises(Blocked):
            Ledger(self.dir, "live", cfg)

    def run_cli(self, extra=(), env=None, live_transport=False):
        cfg = self.cfg
        path = self.dir / "config.json"
        path.write_text(json.dumps(cfg))
        org = OrgFake(cfg)
        org.state = self.model.states.get(TG)
        calls = []

        def request(transport, method, url, headers=None, body=None):
            calls.append(url if url.startswith("https://hifas.app/") else "telegram")
            if url.startswith("https://hifas.app/"):
                out = org.request(method, url, headers=headers, body=body)
                if url.endswith("/use"):
                    out["output"]["result"]["service"] = TG
                return out
            if live_transport:
                return self.http.request(method, url, headers=headers, body=body)
            raise AssertionError("La simulación contactó un servicio externo.")

        cli_env = GuardedEnv({"HIFAS_BRIDGE_AGENT_KEY": "fake-agent-key"})
        if env:
            for k, v in env.items():
                dict.__setitem__(cli_env, k, v)
        out = io.StringIO()
        with patch("bridge_cli.HttpTransport.request", autospec=True, side_effect=request), redirect_stdout(out):
            code = bridge_cli.main(["--config", str(path), "--data-dir", str(self.dir / "cli"), *extra],
                                   env=cli_env)
        return code, [json.loads(line) for line in out.getvalue().splitlines()], calls

    def test_cli_dry_run_needs_no_telegram_token(self):
        self.model.change(TG, "crear", rec())
        code, out, calls = self.run_cli(["--dry-run"], env={"BRIDGE_ENABLED": "true"})
        self.assertEqual(code, 0, out)
        self.assertEqual(out[0]["decision"], "applied")
        self.assertEqual(out[0]["mode"], "dry-run")
        self.assertEqual(out[1]["method"], "sendMessage")
        self.assertNotIn("telegram", calls)
        code, out, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(out[0]["decision"], "skipped_already_synced")

    def test_cli_live_guards_and_success(self):
        self.model.change(TG, "crear", rec())
        code, out, calls = self.run_cli(["--live"], env={"ZAPI_DEMO_TELEGRAM_BOT_TOKEN": TOKEN},
                                        live_transport=True)
        self.assertEqual(code, 2)
        self.assertEqual(out[0]["decision"], "blocked_kill_switch")
        self.assertEqual(calls, [])

        code, out, calls = self.run_cli(["--live"], env={"BRIDGE_ENABLED": "true"}, live_transport=True)
        self.assertEqual(code, 2)
        self.assertEqual(out[0]["decision"], "blocked_credentials")
        self.assertEqual(calls, [])

        enabled = {"BRIDGE_ENABLED": "true", "ZAPI_DEMO_TELEGRAM_BOT_TOKEN": TOKEN}
        code, out, calls = self.run_cli(["--live"], env={**enabled, "TELEGRAM_CHAT_ID": "123"},
                                        live_transport=True)
        self.assertEqual(code, 2)
        self.assertEqual(out[0]["decision"], "blocked_allowlist")
        self.assertEqual(calls, [])

        code, out, calls = self.run_cli(["--live"], env=enabled, live_transport=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(out[0]["external_id"], "101")
        self.assertEqual(len(self.http.writes()), 1)

        (self.dir / "cli" / "STOP").write_text("stop")
        code, out, calls = self.run_cli(["--live"], env=enabled, live_transport=True)
        self.assertEqual(code, 2)
        self.assertEqual(out[0]["decision"], "blocked_kill_switch")
        self.assertEqual(calls, [])

    def test_cli_rejects_conflicting_modes(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            bridge_cli.main(["--live", "--dry-run"], env={})
        self.assertEqual(cm.exception.code, 2)


if __name__ == "__main__":
    unittest.main()

import copy
import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bridge.adapters import DryRunAdapter
from bridge.app import App
from bridge.core import Bridge
from bridge.hifas import HifasSource
from bridge.ledger import Ledger
from bridge.security import ABS, Blocked, validate_config
from bridge.web import LocalServer
import http.client
import threading

from test_bridge import Model, record
from test_organization import Fake as OrgFake

ROOT = Path(__file__).resolve().parents[1]
A = "ag_" + "a" * 16
B = "ag_" + "b" * 16
C = "ag_" + "c" * 16
WH = "servicio_webhook"
TG = "servicio_telegram"
GH = "servicio_github"
READER = "hbr_" + "R" * 43

def old_config():
    return json.loads((ROOT / "tests" / "fixtures" / "config.v0.1.1.json").read_text())

class Reader:
    def __init__(self, cfg):
        self.cfg = cfg
        self.model = Model()
        self.meta = {}

    def change(self, objective="crear", proposed=A, confirmed=B, service=WH, title="Prueba"):
        value = ABS if objective == "eliminar" else record(service, title=title)
        self.model.change(service, objective, value)
        self.meta[service] = {"proposed_by": proposed, "confirmed_by": confirmed}

    def request(self, method, url, headers=None, body=None):
        parts = urlsplit(url)
        if method != "GET" or parts.path != "/v1/bridge/read":
            raise AssertionError("Unexpected request")
        c = self.cfg
        service = parse_qs(parts.query).get("service", [None])[0]
        state = {}
        for s, value in self.model.states.items():
            if service is None or service == s:
                state[s] = {"value": copy.deepcopy(value), "updated_at": "2026-12-28T17:00:00Z",
                            **copy.deepcopy(self.meta.get(s, {}))}
        return {
            "organization_id": c["organization_id"], "place_id": c["place_id"],
            "tool_id": c["tool_id"], "tool_version": c["tool_version"],
            "definition_hash": c["definition_hash"], "semantic_version": "4.1.0",
            "fee_esporas": 0, "read_only": True, "state": state,
        }

class Hook:
    def __init__(self):
        self.calls = []
    def request(self, method, url, headers=None, body=None):
        self.calls.append(copy.deepcopy(body))
        return {"status": 200}

class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hook = Hook()
        self.cfg = old_config()
        self.cfg["services"] = [WH]
        self.reader = Reader(self.cfg)
        self.app = App(self.root, transport=self.reader, webhook_transport=self.hook, process_env={})
        self.app.save_config(self.cfg)
        self.app.set_secret("hifas", READER)
        self.app.set_secret("webhook", "fake-webhook-secret-456")
        self.app.activate()

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()

    def policy(self, **policy):
        cfg = self.app.load_config()
        cfg.setdefault("service_policies", {})[WH] = policy
        self.app.save_config(cfg)
        self.app.activate()

    def run_mode(self, live=True):
        return self.app.run_once(live=live)["results"][0]

    def revision(self, service=WH):
        path = self.app.runtime / "ledger-live.sqlite3"
        if not path.exists():
            return None
        ledger = Ledger(self.app.runtime, "live", App.executable(self.app.load_config()))
        try:
            row = ledger.resource(service)
            return None if row is None else row["revision"]
        finally:
            ledger.close()

    def assertBlocked(self, code):
        before = self.revision()
        writes = len(self.hook.calls)
        for live in (False, True):
            event = self.run_mode(live)
            self.assertTrue(event["decision"].startswith("blocked_"), event)
            self.assertEqual(event.get("reason_code"), code, event)
        self.assertEqual(self.revision(), before)
        self.assertEqual(len(self.hook.calls), writes)
        audit = [e for e in self.app.events() if e.get("reason_code") == code]
        self.assertEqual({e["mode"] for e in audit}, {"dry-run", "live"})

    def test_allowed_agent_can_initiate(self):
        self.policy(allowed_agents=[A])
        self.reader.change(proposed=A, confirmed=C)
        self.assertEqual(self.run_mode(False)["decision"], "applied")
        event = self.run_mode(True)
        self.assertEqual(event["decision"], "applied", event)
        self.assertEqual((event["proposed_by"], event["confirmed_by"]), (A, C))
        saved = next(e for e in self.app.events() if e["decision"] == "applied" and e["mode"] == "live")
        self.assertEqual((saved["proposed_by"], saved["confirmed_by"]), (A, C))

    def test_disallowed_initiator_is_blocked_even_if_allowed_agent_confirms(self):
        self.policy(allowed_agents=[A])
        self.reader.change(proposed=B, confirmed=A)
        self.assertBlocked("agent_not_allowed")

    def test_legacy_order_falls_back_to_confirmer_for_allowlist(self):
        self.policy(allowed_agents=[A])
        self.reader.change(proposed=None, confirmed=B)
        self.assertBlocked("agent_not_allowed")
        self.reader.meta[WH] = {"confirmed_by": A}
        self.assertEqual(self.run_mode(True)["decision"], "applied")

    def test_allowlist_blocks_missing_or_malformed_identity(self):
        self.policy(allowed_agents=[A])
        self.reader.change(proposed=None, confirmed=None)
        self.assertBlocked("agent_not_allowed")
        self.reader.meta[WH] = {"proposed_by": ["bad"], "confirmed_by": A}
        self.assertBlocked("agent_not_allowed")

    def test_policy_is_specific_to_each_service(self):
        cfg = self.app.load_config()
        cfg["services"] = [WH, TG]
        cfg["service_policies"] = {TG: {"allowed_agents": [C], "require_dual_approval": True}}
        self.app.save_config(cfg)
        self.app.set_secret("telegram", str(cfg["telegram_bot_id"]) + ":" + "T" * 30)
        self.app.activate()
        self.reader.change(proposed=A, confirmed=A)
        self.reader.change(proposed=A, confirmed=A, service=TG)
        results = {e["service"]: e for e in self.app.run_once(live=False)["results"]}
        self.assertEqual(results[WH]["decision"], "applied")
        self.assertEqual(results[TG]["reason_code"], "agent_not_allowed")

    def test_dual_approval_requires_two_distinct_agents(self):
        self.policy(require_dual_approval=True)
        self.reader.change(proposed=A, confirmed=A)
        self.assertBlocked("dual_approval_required")
        for proposed, confirmed in [(None, B), (A, None), (None, None), ("", B), (A, ""), (123, B)]:
            with self.subTest(proposed=proposed, confirmed=confirmed):
                self.reader.meta[WH] = {"proposed_by": proposed, "confirmed_by": confirmed}
                self.assertBlocked("dual_approval_required")
        event = self.run_mode(True)
        self.assertIn("dual_approval_required", event["reason"])
        self.assertIn("Requiere aprobación de un segundo agente", event["reason"])
        self.reader.meta[WH] = {"proposed_by": A, "confirmed_by": B}
        self.assertEqual(self.run_mode(False)["decision"], "applied")
        self.assertIsNone(self.revision())
        self.assertEqual(self.run_mode(True)["decision"], "applied")
        self.assertEqual(self.revision(), 1)
        self.assertEqual(self.run_mode(True)["decision"], "skipped_already_synced")
        self.assertEqual(len(self.hook.calls), 1)

    def test_approver_list(self):
        self.policy(require_dual_approval=True, approver_agents=[C])
        self.reader.change(proposed=A, confirmed=B)
        self.assertBlocked("approver_not_allowed")
        self.reader.meta[WH]["confirmed_by"] = C
        self.assertEqual(self.run_mode(True)["decision"], "applied")

    def test_approver_list_ignored_when_dual_approval_disabled(self):
        self.policy(require_dual_approval=False, approver_agents=[C])
        self.reader.change(proposed=A, confirmed=A)
        self.assertEqual(self.run_mode(True)["decision"], "applied")

    def test_next_valid_revision_syncs_after_blocked_revision(self):
        self.policy(allowed_agents=[A], require_dual_approval=True, approver_agents=[B])
        self.reader.change("crear", proposed=C, confirmed=C)
        self.assertBlocked("agent_not_allowed")
        self.reader.change("actualizar", proposed=A, confirmed=B, title="Aprobado")
        dry = self.run_mode(False)
        self.assertEqual((dry["decision"], dry["action"]), ("applied", "crear"), dry)
        self.assertIsNone(self.revision())
        live = self.run_mode(True)
        self.assertEqual((live["decision"], live["action"]), ("applied", "crear"), live)
        self.assertEqual(self.revision(), 2)
        self.assertEqual(len(self.hook.calls), 1)
        self.assertEqual(self.hook.calls[0]["title"], "Aprobado")

        self.reader.change("eliminar", proposed=C, confirmed=C)
        self.assertBlocked("agent_not_allowed")
        self.reader.change("crear", proposed=A, confirmed=B, title="Otro")
        live = self.run_mode(True)
        self.assertEqual((live["decision"], live["action"]), ("applied", "actualizar"), live)
        self.assertEqual(self.revision(), 4)

    def test_valid_deletion_after_blocked_creation_needs_no_external_write(self):
        self.policy(require_dual_approval=True)
        self.reader.change("crear", proposed=A, confirmed=A)
        self.assertBlocked("dual_approval_required")
        self.reader.change("eliminar", proposed=A, confirmed=B)
        event = self.run_mode(True)
        self.assertEqual(event["decision"], "applied", event)
        self.assertEqual(self.hook.calls, [])
        self.assertEqual(self.revision(), 2)

    def test_unobserved_gap_remains_blocked(self):
        self.policy(require_dual_approval=True)
        self.reader.change("crear")
        self.reader.change("actualizar")
        self.assertEqual(self.run_mode(True)["decision"], "blocked_gap")

    def test_baseline_ignores_policies_and_next_order_is_checked(self):
        self.policy(allowed_agents=[C], require_dual_approval=True, approver_agents=[B])
        self.reader.change("crear", proposed=A, confirmed=A)
        self.reader.change("eliminar", proposed=None, confirmed=None)
        result = self.app.run_once(live=True, baseline=True)["results"][0]
        self.assertEqual(result["decision"], "baseline_recorded", result)
        self.assertEqual(self.revision(), 2)
        self.assertEqual(self.run_mode(True)["decision"], "skipped_already_synced")
        self.reader.change("crear", proposed=A, confirmed=B)
        self.assertBlocked("agent_not_allowed")
        self.assertEqual(self.revision(), 2)

    def test_embedded_content_cannot_spoof_server_approval(self):
        self.policy(require_dual_approval=True)
        self.reader.change()
        self.reader.meta[WH] = {"proposed_by": None, "confirmed_by": B}
        self.reader.model.states[WH]["proposed_by"] = A
        self.reader.model.states[WH]["confirmed_by"] = B
        self.assertBlocked("dual_approval_required")
        self.reader.meta[WH] = {}
        self.assertBlocked("dual_approval_required")

    def test_agent_key_reader_uses_server_approval(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["services"] = ["servicio_calendario"]
        cfg["service_policies"] = {"servicio_calendario": {"require_dual_approval": True}}
        fake = OrgFake(cfg)
        original = fake.request
        metadata = {"proposed_by": A, "confirmed_by": B}

        def request(method, url, headers=None, body=None):
            out = original(method, url, headers=headers, body=body)
            if url.endswith("/use"):
                out["output"].update(metadata)
            return out
        fake.request = request
        source = HifasSource(cfg, "fake-agent-key", fake)
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(d, "dry-run", cfg)
            try:
                bridge = Bridge(cfg, source, ledger, {"servicio_calendario": DryRunAdapter("servicio_calendario", cfg)}, env={})
                metadata["confirmed_by"] = A
                self.assertEqual(bridge.sync("servicio_calendario")["reason_code"], "dual_approval_required")
                metadata["confirmed_by"] = B
                event = bridge.sync("servicio_calendario")
                self.assertEqual(event["decision"], "applied", event)
                self.assertEqual((event["proposed_by"], event["confirmed_by"]), (A, B))
            finally:
                ledger.close()

    def test_v011_config_without_policies_keeps_working(self):
        cfg = old_config()
        self.assertNotIn("service_policies", cfg)
        cfg["services"] = [WH]
        self.app.save_config(cfg)
        self.app.activate()
        self.reader.change(proposed=None, confirmed=None)
        self.reader.meta[WH] = {}
        self.assertEqual(self.run_mode(True)["decision"], "applied")
        self.assertEqual(self.app.load_config().get("service_policies", {}), {})

    def test_invalid_policies_are_rejected(self):
        invalid = [
            [], None, {"servicio_otro": {}}, {WH: []},
            {WH: {"allowed_agents": A}}, {WH: {"allowed_agents": ["bad"]}},
            {WH: {"allowed_agents": [1]}}, {WH: {"approver_agents": None}},
            {WH: {"require_dual_approval": "true"}}, {WH: {"require_dual_approval": 1}},
            {WH: {"unknown": True}},
        ]
        for value in invalid:
            with self.subTest(value=value):
                cfg = copy.deepcopy(self.cfg)
                cfg["service_policies"] = value
                with self.assertRaises(Blocked):
                    self.app.save_config(cfg)
                with self.assertRaises(Blocked):
                    validate_config(cfg)

    def test_web_ui_save_and_reload_policies(self):
        server = LocalServer(self.app, 0)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            def req(method, path, data=None):
                conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
                headers = {"Host": f"127.0.0.1:{server.server_address[1]}"}
                if data is not None:
                    headers.update({"Content-Type": "application/json", "X-ZAPI-CSRF": server.csrf,
                                    "Origin": f"http://127.0.0.1:{server.server_address[1]}"})
                conn.request(method, path, body=None if data is None else json.dumps(data), headers=headers)
                res = conn.getresponse()
                body = json.loads(res.read())
                conn.close()
                return res.status, body

            cfg = self.app.load_config()
            cfg["service_policies"] = {
                WH: {"allowed_agents": [A, A], "require_dual_approval": True, "approver_agents": [B]},
                TG: {"allowed_agents": [C]},
            }
            status, _ = req("POST", "/api/config", {"config": cfg})
            self.assertEqual(status, 200)
            status, body = req("GET", "/api/status")
            self.assertEqual(status, 200)
            self.assertEqual(body["version"], "0.2.0")
            self.assertFalse(body["active"])
            expected = {
                WH: {"allowed_agents": [A], "require_dual_approval": True, "approver_agents": [B]},
                TG: {"allowed_agents": [C], "require_dual_approval": False, "approver_agents": []},
            }
            self.assertEqual(body["config"]["service_policies"], expected)
            self.assertEqual(json.loads(self.app.config_path.read_text())["service_policies"], expected)
            other = App(self.root, process_env={})
            try:
                self.assertEqual(other.load_config()["service_policies"], expected)
            finally:
                other.close()
            cfg["service_policies"][WH]["require_dual_approval"] = "yes"
            self.assertEqual(req("POST", "/api/config", {"config": cfg})[0], 400)
            self.assertEqual(self.app.load_config()["service_policies"], expected)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


class TelegramRecoveryTests(unittest.TestCase):
    def test_telegram_updates_existing_message_after_blocked_revision(self):
        from test_telegram import FakeTelegram, TOKEN, CHAT
        from bridge.telegram import TelegramAdapter
        cfg = json.loads((ROOT / "tests" / "fixtures" / "config.zapi-telegram.json").read_text())
        cfg["service_policies"] = {TG: {"require_dual_approval": True}}
        reader = Reader(cfg)
        http = FakeTelegram()
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(d, "live", cfg)
            try:
                env = {"BRIDGE_ENABLED": "true", cfg["telegram_token_env"]: TOKEN}
                adapter = TelegramAdapter(cfg, http, env=env, live=True)
                now = [100000.0]
                bridge = Bridge(cfg, HifasSource(cfg, READER, reader), ledger, {TG: adapter},
                                env=env, live=True, clock=lambda: now[0])
                reader.change("crear", service=TG)
                self.assertEqual(bridge.sync(TG)["decision"], "applied")
                now[0] += 61
                reader.change("actualizar", confirmed=A, service=TG, title="Bloqueado")
                self.assertEqual(bridge.sync(TG)["decision"], "blocked_dual_approval")
                self.assertEqual(ledger.resource(TG)["revision"], 1)
                reader.change("actualizar", confirmed=B, service=TG, title="Aprobado")
                event = bridge.sync(TG)
                self.assertEqual(event["decision"], "applied", event)
                self.assertEqual(ledger.resource(TG)["revision"], 3)
                self.assertEqual([w[0] for w in http.writes()], ["sendMessage", "editMessageText"])
                self.assertEqual(http.writes()[-1][1]["chat_id"], CHAT)
            finally:
                ledger.close()


class CleanDefaultsTests(unittest.TestCase):
    def test_example_and_initial_ui_have_no_preconfigured_destinations(self):
        example = json.loads((ROOT / "config.example.json").read_text())
        self.assertEqual(example["organization_id"], "org_...")
        self.assertEqual(example["place_id"], "pl_...")
        self.assertEqual(example["tool_id"], "ht_...")
        self.assertEqual(example["telegram_channel"], "@tu_canal")
        self.assertEqual(example["github_repo"], "owner/repo")
        self.assertIsNone(example["telegram_chat_id"])
        for policy in example["service_policies"].values():
            self.assertEqual(policy, {"allowed_agents": [], "require_dual_approval": False, "approver_agents": []})
        with tempfile.TemporaryDirectory() as d:
            app = App(d, process_env={})
            try:
                status = app.status()
                self.assertFalse(status["saved"])
                self.assertEqual(status["version"], "0.2.0")
                for key in ("organization_id", "place_id", "tool_id", "agent_id", "telegram_channel",
                            "github_repo", "calendar_id", "definition_hash"):
                    self.assertEqual(status["config"][key], "")
                with self.assertRaises(Blocked):
                    app.save_config(example)
                with self.assertRaises(Blocked):
                    app.activate()
                self.assertEqual(len(app.sample()["results"]), 4)
            finally:
                app.close()

    def test_telegram_without_explicit_destination_is_rejected(self):
        from bridge.security import telegram_target
        cfg = old_config()
        cfg["services"] = [TG]
        for key in ("telegram_channel", "telegram_chat_id", "telegram_bot_id", "telegram_custom"):
            cfg.pop(key, None)
        self.assertEqual(telegram_target(cfg), {"channel": None, "chat_id": None, "bot_id": None})
        with self.assertRaises(Blocked):
            validate_config(cfg)

    def test_distributed_source_contains_no_private_identifiers(self):
        import re
        pattern = re.compile(r"\b(?:org|pl|ht)_[a-f0-9]{14}\b|\bag_[a-f0-9]{16}\b")
        for path in [ROOT / "config.example.json", ROOT / "README.md", *(ROOT / "bridge").rglob("*")]:
            if path.is_file() and "__pycache__" not in path.parts:
                with self.subTest(path=str(path.relative_to(ROOT))):
                    self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")))

    def test_ui_has_bilingual_policy_controls(self):
        js = (ROOT / "bridge" / "web" / "app.js").read_text(encoding="utf-8")
        for text in ("Agentes permitidos", "Doble aprobación (2 agentes)", "Agentes aprobadores",
                     "Allowed agents", "Dual approval (2 agents)", "Approver agents",
                     "policy-allowed-", "policy-dual-", "policy-approvers-", "e.proposed_by", "e.confirmed_by"):
            self.assertIn(text, js)
        if shutil.which("node"):
            subprocess.run(["node", "--check", str(ROOT / "bridge" / "web" / "app.js")], check=True,
                           capture_output=True)

    def test_ui_javascript_collects_and_renders_policies(self):
        if not shutil.which("node"):
            self.skipTest("node no disponible")
        js = (ROOT / "bridge" / "web" / "app.js").read_text(encoding="utf-8")
        start = js.index("function collect() {")
        end = js.index("function renderForms() {")
        helpers = js[js.index("function actorsText(e) {"):js.index("function renderAudit() {")]
        script = """
const assert = require('assert');
const nodes = {};
const $ = id => nodes[id] || (nodes[id] = {value:'', checked:false});
const SERVICES = [{id:'servicio_telegram',key:'telegram',field:'telegram_channel'},
                  {id:'servicio_github',key:'github',field:'github_repo'}];
let lang = 'es';
""" + js[js.index("const T = {"):js.index("const $ = id =>")] + """
const t = k => (T[lang][k] ?? T.es[k] ?? k);
const state = {config:{organization_id:'', services:[]}};
""" + js[start:end] + helpers + """
$('organization_id').value = 'org_11111111111111';
$('agent_id').value = 'ag_aaaaaaaaaaaaaaaa';
$('enable-telegram').checked = true;
$('telegram_channel').value = '@tu_canal';
$('policy-allowed-telegram').value = ' ag_aaaaaaaaaaaaaaaa, ag_bbbbbbbbbbbbbbbb ,';
$('policy-dual-telegram').checked = true;
$('policy-approvers-telegram').value = 'ag_bbbbbbbbbbbbbbbb';
const c = collect();
assert.deepStrictEqual(c.service_policies.servicio_telegram, {
 allowed_agents:['ag_aaaaaaaaaaaaaaaa','ag_bbbbbbbbbbbbbbbb'],
 require_dual_approval:true, approver_agents:['ag_bbbbbbbbbbbbbbbb']});
assert.deepStrictEqual(c.service_policies.servicio_github, {
 allowed_agents:[], require_dual_approval:false, approver_agents:[]});
assert.deepStrictEqual(c.allowed_agents, ['ag_aaaaaaaaaaaaaaaa']);
assert.deepStrictEqual(c.allowed_organizations, ['org_11111111111111']);
const e = {proposed_by:'ag_a', confirmed_by:'ag_b', reason_code:'dual_approval_required'};
assert.strictEqual(actorsText(e), 'ag_a → ag_b');
assert.strictEqual(actorsText({}), '');
assert.strictEqual(reasonText(e), 'Requiere aprobación de un segundo agente.');
lang = 'en';
assert.strictEqual(reasonText(e), 'Requires approval from a second agent.');
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()

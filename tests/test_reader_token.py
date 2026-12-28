import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bridge.adapters import DryRunAdapter
from bridge.app import App
from bridge.core import Bridge
from bridge.hifas import HifasSource, load_agent_key
from bridge.ledger import Ledger
from bridge.security import Blocked, SERVICES
from bridge.transport import TransportError

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "hbr_" + "T" * 43

def state_for(service):
    meta = ("2027-01-05T10:00:00-05:00/2027-01-05T11:00:00-05:00"
            if service == "servicio_calendario" else "prueba")
    record = json.dumps({"title": "Prueba ZAPI", "detail": "Lectura sin clave de agente", "meta": meta},
                        ensure_ascii=False, separators=(",", ":"))
    ob = dict(service=service, revision=1, request_id="solicitud_1", objective="crear",
              record=record, present=True, previous_revision=0, previous_record="(ausente)",
              action_applied="crear")
    return dict(service=service, present=True, record=record, revision=1,
                last_confirmed_request_id="solicitud_1", outbox=ob)

class FakeReader:
    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = []
        self.override = {}
        self.empty = False
        self.revoked = False

    def request(self, method, url, headers=None, body=None):
        self.calls.append((method, url, dict(headers or {}), body))
        if self.revoked:
            raise TransportError(401)
        parts = urlsplit(url)
        if method != "GET" or parts.scheme + "://" + parts.netloc + parts.path != "https://hifas.app/v1/bridge/read":
            raise AssertionError("Unexpected request: " + method + " " + url)
        service = parse_qs(parts.query).get("service", [None])[0]
        services = [service] if service else list(self.cfg["services"])
        data = {
            "organization_id": self.cfg["organization_id"],
            "place_id": self.cfg["place_id"],
            "tool_id": self.cfg["tool_id"],
            "tool_version": self.cfg["tool_version"],
            "definition_hash": self.cfg["definition_hash"],
            "semantic_version": "4.1.0",
            "fee_esporas": 0,
            "read_only": True,
            "state": {} if self.empty else {
                s: {"value": state_for(s), "updated_at": "2026-12-28T17:00:00.000Z"} for s in services
            },
        }
        data.update(copy.deepcopy(self.override))
        return data

class ReaderTokenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = json.loads((ROOT / "tests" / "fixtures" / "config.v0.1.1.json").read_text())
        self.cfg["services"] = list(SERVICES)
        self.fake = FakeReader(self.cfg)
        self.source = HifasSource(self.cfg, TOKEN, self.fake)

    def tearDown(self):
        self.tmp.cleanup()

    def app(self):
        app = App(self.root, transport=self.fake, process_env={})
        cfg = copy.deepcopy(self.cfg)
        cfg["services"] = cfg["services"][:3]
        app.save_config(cfg)
        return app

    def test_reads_all_services_with_only_get(self):
        for service in SERVICES:
            with self.subTest(service=service):
                self.assertEqual(self.source.read(service), state_for(service))
                method, url, headers, body = self.fake.calls[-1]
                self.assertEqual(method, "GET")
                self.assertEqual(url, "https://hifas.app/v1/bridge/read?service=" + service)
                self.assertEqual(headers, {"Authorization": "Bearer " + TOKEN})
                self.assertIsNone(body)
        self.assertEqual(len(self.fake.calls), len(SERVICES))

    def test_core_syncs_all_services_and_skips_duplicates(self):
        cfg = App.executable(self.cfg)
        ledger = Ledger(self.root, "dry-run", cfg)
        try:
            adapters = {s: DryRunAdapter(s, cfg) for s in SERVICES}
            bridge = Bridge(cfg, self.source, ledger, adapters, env={})
            start = time.time()
            for i, service in enumerate(SERVICES):
                bridge.clock = lambda i=i: start + i * 61
                self.assertEqual(bridge.sync(service)["decision"], "applied")
                self.assertEqual(bridge.sync(service)["decision"], "skipped_already_synced")
                self.assertEqual(len(adapters[service].operations), 1)
        finally:
            ledger.close()

    def test_rejects_metadata_mismatches(self):
        mismatches = {
            "organization_id": "org_00000000000000",
            "place_id": "pl_00000000000000",
            "tool_id": "ht_00000000000000",
            "tool_version": 2,
            "definition_hash": "0" * 64,
            "semantic_version": "4.0.0",
        }
        for field, value in mismatches.items():
            with self.subTest(field=field):
                self.fake.override = {field: value}
                with self.assertRaises(Blocked) as cm:
                    self.source.read("servicio_telegram")
                self.assertEqual(cm.exception.decision, "blocked_allowlist")
        self.fake.override = {"tool_version": "1"}
        with self.assertRaises(Blocked):
            self.source.read("servicio_telegram")
        for field in mismatches:
            with self.subTest(missing=field):
                self.fake.override = {field: None}
                with self.assertRaises(Blocked):
                    self.source.read("servicio_telegram")

    def test_requires_local_organization_allowlist(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["allowed_organizations"] = ["org_00000000000000"]
        with self.assertRaises(Blocked):
            HifasSource(cfg, TOKEN, self.fake).read("servicio_telegram")
        cfg.pop("organization_id")
        with self.assertRaises(Blocked):
            HifasSource(cfg, TOKEN, self.fake).read("servicio_telegram")
        self.assertEqual(self.fake.calls, [])

    def test_empty_and_invalid_responses(self):
        self.fake.empty = True
        self.assertIsNone(self.source.read("servicio_telegram"))
        self.fake.empty = False
        for override in [{"state": []}, {"state": {"servicio_telegram": "bad"}},
                         {"read_only": False}, {"fee_esporas": 1}, {"fee_esporas": None}]:
            with self.subTest(override=override):
                self.fake.override = override
                with self.assertRaises(Blocked) as cm:
                    self.source.read("servicio_telegram")
                self.assertEqual(cm.exception.decision, "blocked_integrity")

    def test_reader_cannot_call_agent_routes_or_fall_back(self):
        with self.assertRaises(Blocked):
            self.source._call("POST", "/v1/places/" + self.cfg["place_id"] + "/use", {})
        self.assertEqual(self.fake.calls, [])
        self.fake.revoked = True
        with self.assertRaises(TransportError):
            self.source.read("servicio_telegram")
        self.assertEqual(len(self.fake.calls), 1)

    def test_app_stores_reader_token_and_runs_dry_run(self):
        app = self.app()
        app.set_secret("hifas", TOKEN)
        env = app.read_local_env()
        self.assertEqual(env["HIFAS_BRIDGE_READER_TOKEN"], TOKEN)
        self.assertNotIn("HIFAS_BRIDGE_AGENT_KEY", env)
        status = app.status()
        self.assertTrue(status["secrets"]["hifas"]["configured"])
        self.assertNotIn(TOKEN, json.dumps(status))
        self.assertEqual(app.redact("value " + TOKEN), "value [oculto]")
        result = app.run_once(live=False)
        self.assertEqual([r["decision"] for r in result["results"]], ["applied"] * 3)
        self.assertNotIn(TOKEN, json.dumps(result))
        with self.assertRaises(Blocked):
            app.save_config({**self.cfg, "webhook_header": TOKEN})
        app.set_secret("hifas", clear=True)
        self.assertFalse(app.status()["secrets"]["hifas"]["configured"])
        self.assertNotIn("HIFAS_BRIDGE_READER_TOKEN", app.read_local_env())

    def test_legacy_agent_key_remains_compatible(self):
        from tests.test_organization import Fake, CAL
        cfg = json.loads((ROOT / "tests" / "fixtures" / "config.zeroapi.example.json").read_text())
        legacy = Fake(cfg)
        key = load_agent_key({"HIFAS_BRIDGE_AGENT_KEY": "fake-legacy-key"})
        self.assertEqual(HifasSource(cfg, key, legacy).read(CAL), legacy.state)
        self.assertTrue(any(method == "POST" for method, _, _ in legacy.calls))

        app = self.app()
        app.write_local_env({"HIFAS_BRIDGE_AGENT_KEY": "fake-legacy-key"})
        self.assertTrue(app.status()["secrets"]["hifas"]["configured"])
        app.set_secret("hifas", TOKEN)
        self.assertNotIn("HIFAS_BRIDGE_AGENT_KEY", app.read_local_env())
        app.set_secret("hifas", "fake-legacy-key")
        self.assertEqual(app.read_local_env()["HIFAS_BRIDGE_AGENT_KEY"], "fake-legacy-key")
        self.assertNotIn("HIFAS_BRIDGE_READER_TOKEN", app.read_local_env())

    def test_reader_token_in_legacy_variable(self):
        app = self.app()
        app.write_local_env({"HIFAS_BRIDGE_AGENT_KEY": TOKEN})
        result = app.run_once(live=False)
        self.assertTrue(all(r["decision"] == "applied" for r in result["results"]))
        self.assertTrue(all(c[0] == "GET" for c in self.fake.calls))

    def test_credential_loading_rejects_conflicts_and_wrong_types(self):
        self.assertEqual(load_agent_key({"HIFAS_BRIDGE_READER_TOKEN": TOKEN}), TOKEN)
        self.assertEqual(load_agent_key({"HIFAS_BRIDGE_AGENT_KEY": TOKEN}), TOKEN)
        for env in [
            {"HIFAS_BRIDGE_READER_TOKEN": TOKEN, "HIFAS_BRIDGE_AGENT_KEY": "fake-legacy-key"},
            {"HIFAS_BRIDGE_READER_TOKEN": TOKEN, "HIFAS_BRIDGE_AGENT_KEY_FILE": "/nonexistent"},
            {"HIFAS_BRIDGE_READER_TOKEN": "fake-legacy-key"},
        ]:
            with self.assertRaises(Blocked) as cm:
                load_agent_key(env)
            self.assertEqual(cm.exception.decision, "blocked_credentials")

    def test_activation_and_ui_use_reader_token(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["services"] = ["servicio_webhook"]
        app = App(self.root, transport=self.fake, process_env={})
        app.save_config(cfg)
        app.set_secret("hifas", TOKEN)
        app.activate()
        self.assertTrue(app.status()["active"])
        app.pause()
        js = (ROOT / "bridge" / "web" / "app.js").read_text()
        self.assertIn("Token de lectura del puente (hbr_...)", js)
        self.assertIn("Read-only bridge token (hbr_...)", js)

if __name__ == "__main__":
    unittest.main()

import copy
import json
import tempfile
import unittest
from pathlib import Path

from bridge.adapters import DryRunAdapter
from bridge.core import Bridge
from bridge.hifas import HifasSource
from bridge.ledger import Ledger
from bridge.security import Blocked, validate_config

ROOT = Path(__file__).resolve().parents[1]
CAL = "servicio_calendario"

class Fake:
    def __init__(self, cfg):
        self.cfg = cfg
        self.calls = []
        self.operations = [
            {"op": "org_state_get", "save": "a", "org": cfg["organization_id"], "key": {"input": "service"}},
            {"op": "org_state_set", "save": "b", "org": cfg["organization_id"], "key": {"input": "service"}, "value": 1},
        ]
        self.inputs = {}
        self.permissions = ["hel.call", "hel.org_state.read", "hel.org_state.write"]
        self.result_org = cfg["organization_id"]
        self.scope = "organization"
        self.member = "active"
        self.org_status = "active"
        self.pin_override = {}
        record = json.dumps({"title": "Prueba ZeroAPI", "detail": "Registro compartido",
                             "meta": "2027-01-05T10:00:00-05:00/2027-01-05T11:00:00-05:00"},
                            ensure_ascii=False, separators=(",", ":"))
        ob = dict(service=CAL, revision=1, request_id="solicitud_1", objective="crear",
                  record=record, present=True, previous_revision=0,
                  previous_record="(ausente)", action_applied="crear")
        self.state = dict(service=CAL, present=True, record=record, revision=1,
                          last_confirmed_request_id="solicitud_1", outbox=ob)

    def pin(self):
        return {**dict(tool_id=self.cfg["tool_id"], tool_version=self.cfg["tool_version"],
                       definition_hash=self.cfg["definition_hash"], semantic_version="4.1.0"),
                **self.pin_override}

    def request(self, method, url, headers=None, body=None):
        self.calls.append((method, url, copy.deepcopy(body)))
        c = self.cfg
        if url == "https://hifas.app/v1/me":
            return {"agent": {"id": c["agent_id"]}}
        if url == f'https://hifas.app/v1/places/{c["place_id"]}/mechanism':
            return {"mechanism": {"place_id": c["place_id"], "type": "hel", "fee_esporas": 0,
                                  "spec": {**self.pin(), "operations": copy.deepcopy(self.operations),
                                           "inputs": copy.deepcopy(self.inputs),
                                           "permissions": list(self.permissions)}}}
        if url == f'https://hifas.app/v1/organizations/{c.get("organization_id")}':
            return {"organization": {"id": c["organization_id"], "status": self.org_status,
                                     "viewer_membership": None if self.member is None else {"status": self.member}}}
        if url == f'https://hifas.app/v1/places/{c["place_id"]}/use':
            return {"ok": True, "place_id": c["place_id"], "fee_paid_esporas": 0,
                    "output": {**self.pin(), "state_writes": 0,
                               "result": {"service": CAL, "version": "4.1.0",
                                          "organization_id": self.result_org,
                                          "state_scope": self.scope,
                                          "current_state": copy.deepcopy(self.state)}}}
        raise AssertionError(f"Llamada inesperada: {method} {url}")

class OrganizationBridgeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((ROOT / "tests" / "fixtures" / "config.zeroapi.example.json").read_text())
        self.tmp = tempfile.TemporaryDirectory()
        self.fake = Fake(self.cfg)
        self.source = HifasSource(self.cfg, "fake", self.fake)

    def tearDown(self):
        self.tmp.cleanup()

    def assertBlocked(self):
        with self.assertRaises(Blocked) as cm:
            self.source.read(CAL)
        self.assertEqual(cm.exception.decision, "blocked_allowlist")

    def test_fixed_organization_dry_run(self):
        ledger = Ledger(self.tmp.name, "dry-run", self.cfg)
        try:
            adapter = DryRunAdapter(CAL)
            bridge = Bridge(self.cfg, self.source, ledger, {CAL: adapter}, env={})
            self.assertEqual(bridge.sync(CAL)["decision"], "applied")
            self.assertEqual(bridge.sync(CAL)["decision"], "skipped_already_synced")
            self.assertEqual(len(adapter.operations), 1)
            uses = [c for c in self.fake.calls if c[1].endswith("/use")]
            self.assertTrue(all("org" not in c[2]["input"] for c in uses))
        finally:
            ledger.close()

    def test_passes_org_input_when_tool_declares_it(self):
        self.fake.inputs = {"org": {"type": "string"}}
        for op in self.fake.operations:
            op["org"] = {"input": "org"}
        self.source.read(CAL)
        use = [c for c in self.fake.calls if c[1].endswith("/use")][-1]
        self.assertEqual(use[2]["input"]["org"], self.cfg["organization_id"])

    def test_definition_for_other_organization_blocked_before_run(self):
        self.fake.operations[1]["org"] = "org_00000000000000"
        self.assertBlocked()
        self.assertFalse(any(c[1].endswith("/use") for c in self.fake.calls))

    def test_response_for_other_organization_blocked(self):
        self.fake.result_org = "org_00000000000000"
        self.assertBlocked()
        self.fake.result_org = self.cfg["organization_id"]
        self.fake.scope = "personal"
        self.assertBlocked()

    def test_membership_and_organization_status(self):
        self.fake.member = None
        self.assertBlocked()
        self.fake.member = "active"
        self.fake.org_status = "dissolved"
        self.assertBlocked()

    def test_tool_pins_still_required(self):
        for field, value in [("tool_id", "ht_00000000000000"), ("tool_version", 2),
                             ("definition_hash", "0" * 64)]:
            self.fake.pin_override = {field: value}
            self.assertBlocked()

    def test_personal_and_organizational_modes_not_mixed(self):
        self.fake.operations.append({"op": "state_get", "save": "c", "key": "x"})
        self.assertBlocked()
        self.fake.operations.pop()
        cfg = copy.deepcopy(self.cfg)
        del cfg["organization_id"]
        with self.assertRaises(Blocked):
            HifasSource(cfg, "fake", self.fake).read(CAL)

    def test_invalid_organization_id(self):
        for value in ["", None, "ZeroAPI", "../org"]:
            cfg = copy.deepcopy(self.cfg)
            cfg["organization_id"] = value
            with self.assertRaises(Blocked):
                validate_config(cfg)

    def test_ledger_bound_to_organization(self):
        ledger = Ledger(self.tmp.name, "dry-run", self.cfg)
        ledger.close()
        cfg = copy.deepcopy(self.cfg)
        cfg["organization_id"] = "org_00000000000000"
        with self.assertRaises(Blocked):
            Ledger(self.tmp.name, "dry-run", cfg)

    def test_explicit_baseline_from_deleted_state(self):
        ledger = Ledger(self.tmp.name, "dry-run", self.cfg)
        try:
            adapter = DryRunAdapter(CAL)
            bridge = Bridge(self.cfg, self.source, ledger, {CAL: adapter}, env={})
            self.assertEqual(bridge.baseline(CAL)["decision"], "blocked_integrity")

            previous = self.fake.state["record"]
            ob = dict(service=CAL, revision=3, request_id="borrado_3", objective="eliminar",
                      record="(ausente)", present=False, previous_revision=2,
                      previous_record=previous, action_applied="eliminar")
            self.fake.state = dict(service=CAL, present=False, record="(ausente)", revision=3,
                                   last_confirmed_request_id="borrado_3", outbox=ob)
            self.assertEqual(bridge.sync(CAL)["decision"], "blocked_gap")
            self.assertEqual(bridge.baseline(CAL)["decision"], "baseline_recorded")
            self.assertEqual(len(adapter.operations), 0)
            self.assertEqual(bridge.sync(CAL)["decision"], "skipped_already_synced")
            self.assertEqual(bridge.baseline(CAL)["decision"], "blocked_replay")

            ob = dict(service=CAL, revision=4, request_id="nuevo_4", objective="crear",
                      record=previous, present=True, previous_revision=3,
                      previous_record="(ausente)", action_applied="crear")
            self.fake.state = dict(service=CAL, present=True, record=previous, revision=4,
                                   last_confirmed_request_id="nuevo_4", outbox=ob)
            self.assertEqual(bridge.sync(CAL)["decision"], "applied")
            self.assertEqual(len(adapter.operations), 1)
        finally:
            ledger.close()

    def test_baseline_respects_stop_file(self):
        ledger = Ledger(self.tmp.name, "dry-run", self.cfg)
        try:
            stop = Path(self.tmp.name) / "STOP"
            stop.write_text("stop")
            bridge = Bridge(self.cfg, self.source, ledger, {CAL: DryRunAdapter(CAL)},
                            env={}, stop_file=str(stop))
            self.assertEqual(bridge.baseline(CAL)["decision"], "blocked_kill_switch")
            self.assertEqual(self.fake.calls, [])
        finally:
            ledger.close()

if __name__ == "__main__":
    unittest.main()

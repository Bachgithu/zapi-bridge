import base64
import copy
import hashlib
import hmac
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bridge.adapters import DryRunAdapter
from bridge.app import App, sample_config
from bridge.binance import BinanceAdapter, client_order_id
from bridge.core import Bridge
from bridge.ledger import Ledger
from bridge.policy import attach_approval
from bridge.rest import RestAdapter
from bridge.security import Blocked, validate_config
from test_bridge import Model

A = "ag_" + "0" * 16
B = "ag_" + "1" * 16
C = "ag_" + "2" * 16
REST = "servicio_rest"
BIN = "servicio_binance"


def js(value):
    return json.dumps(value, separators=(",", ":"))


class MockServer:
    def __init__(self):
        self.calls = []
        self.status = 200
        self.response = {"data": {"id": "item/1"}}
        self.raw = None
        self.orders = {}
        self.query_status = "NEW"
        self.signature_errors = []
        self.on_query = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def handle_any(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                parsed = urlsplit(self.path)
                headers = {k.lower(): v for k, v in self.headers.items()}
                call = {"method": self.command, "path": parsed.path, "query": parsed.query,
                        "headers": headers, "body": None}
                if raw and not parsed.path.startswith("/api/v3/"):
                    call["body"] = json.loads(raw.decode())
                owner.calls.append(call)
                status = owner.status
                response = copy.deepcopy(owner.response)
                if parsed.path.startswith("/api/v3/"):
                    signed = raw.decode() if self.command == "POST" else parsed.query
                    query, _, signature = signed.rpartition("&signature=")
                    expected = hmac.new(b"fake-binance-secret", query.encode(), hashlib.sha256).hexdigest()
                    if not hmac.compare_digest(signature, expected) or headers.get("x-mbx-apikey") != "fake-binance-key":
                        owner.signature_errors.append(signed)
                        status, response = 401, {"code": -1022, "msg": "invalid signature"}
                    params = {k: v[0] for k, v in parse_qs(query).items()}
                    call["params"] = params
                    if status == 200:
                        if self.command == "POST" and parsed.path == "/api/v3/order/test":
                            response = {}
                        elif self.command == "POST" and parsed.path == "/api/v3/order":
                            oid = 100 + len(owner.orders)
                            order = {"symbol": params["symbol"], "orderId": oid,
                                     "clientOrderId": params["newClientOrderId"],
                                     "status": "FILLED" if params["type"] == "MARKET" else "NEW"}
                            owner.orders[str(oid)] = order
                            response = order
                        elif self.command == "GET":
                            order = owner.find(params)
                            response = dict(order, status=owner.query_status) if order else {"code": -2013}
                            if owner.on_query:
                                owner.on_query()
                        elif self.command == "DELETE":
                            order = owner.find(params)
                            response = dict(order, status="CANCELED") if order else {"code": -2011}
                if owner.raw is not None:
                    data = owner.raw
                else:
                    data = b"" if response is None else json.dumps(response).encode()
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", owner.url + "/redirected")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def find(self, params):
        if "orderId" in params:
            return self.orders.get(params["orderId"])
        for order in self.orders.values():
            if order["clientOrderId"] == params.get("origClientOrderId"):
                return order
        return None

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.mock = MockServer()
        self.model = Model()
        self.actors = {"proposed_by": A, "confirmed_by": B}
        self.stop = self.root / "STOP"
        self.env_path = self.root / ".env"
        self.env = {"BRIDGE_ENABLED": "true", "REST_API_SECRET": "fake-rest-secret"}
        self.write_env()
        self.cfg = sample_config()
        self.cfg.pop("watch_interval", None)
        self.cfg["allowed_agents"] = [A, B, C]
        self.cfg["services"] = [REST, BIN]
        self.cfg["service_adapters"] = {
            REST: {"adapter": "rest_api", "endpoint_url": self.mock.url + "/items",
                   "update_url": self.mock.url + "/items/{{external_id}}",
                   "delete_url": self.mock.url + "/items/{{external_id}}",
                   "auth_type": "bearer", "id_json_path": "data.id", "allow_local": True},
            BIN: {"adapter": "binance_spot", "allowed_symbols": ["BTCUSDT", "ETHUSDT"]},
        }
        self.ledger = Ledger(self.root / "runtime", "live", self.cfg)
        self.tick = 1000

    def tearDown(self):
        self.ledger.close()
        self.mock.close()
        self.tmp.cleanup()

    def write_env(self, **extra):
        values = {"BINANCE_API_KEY": "fake-binance-key", "BINANCE_API_SECRET": "fake-binance-secret",
                  "BINANCE_BASE_URL": self.mock.url, "BRIDGE_ENABLED": "true"}
        values.update(extra)
        self.env_path.write_text("".join(k + "=" + json.dumps(v) + chr(10) for k, v in values.items() if v is not None))
        os.chmod(self.env_path, 0o600)

    @property
    def rest(self):
        return self.cfg["service_adapters"][REST]

    @property
    def binance(self):
        return self.cfg["service_adapters"][BIN]

    def source(self):
        owner = self

        class Src:
            def read(inner, service):
                state = owner.model.states.get(service)
                return None if state is None else attach_approval(copy.deepcopy(state), owner.actors)
        return Src()

    def sync(self, service=REST, dry=False):
        self.tick += 61
        if dry:
            with tempfile.TemporaryDirectory() as tmp:
                import sqlite3
                src = sqlite3.connect(str(self.ledger.path))
                dst = sqlite3.connect(str(Path(tmp) / "ledger-dry-run.sqlite3"))
                src.backup(dst)
                src.close()
                dst.close()
                ledger = Ledger(tmp, "dry-run", self.cfg)
                try:
                    adapter = DryRunAdapter(service, self.cfg, ledger=ledger, env_path=self.env_path)
                    bridge = Bridge(self.cfg, self.source(), ledger, {service: adapter},
                                    env={}, live=False, clock=lambda: self.tick)
                    return bridge.sync(service), adapter.operations
                finally:
                    ledger.close()
        if service == BIN or self.cfg["service_adapters"][service]["adapter"] == "binance_spot":
            adapter = BinanceAdapter(self.cfg, service, env_path=self.env_path, env=self.env,
                                     live=True, stop_file=str(self.stop), ledger=self.ledger)
        else:
            adapter = RestAdapter(self.cfg, service, env=self.env, live=True, stop_file=str(self.stop))
        bridge = Bridge(self.cfg, self.source(), self.ledger, {service: adapter}, env=self.env,
                        live=True, stop_file=str(self.stop), clock=lambda: self.tick)
        return bridge.sync(service)

    def change(self, objective="crear", value=None, service=REST, previous=None):
        if value is None:
            value = {"demo": "ok"}
        raw = value if isinstance(value, str) else js(value)
        prev = previous if previous is None or isinstance(previous, str) else js(previous)
        return self.model.change(service, objective, raw, prev)

    def order(self, kind="MARKET", **changes):
        if kind == "MARKET":
            order = {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quoteOrderQty": "10"}
        else:
            order = {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT",
                     "quantity": "0.0002", "price": "50000", "timeInForce": "GTC"}
        order.update(changes)
        return order

    def place(self, kind="MARKET", **changes):
        self.change("crear", self.order(kind, **changes), BIN)
        return self.sync(BIN)

    def cancel(self, objective="eliminar"):
        self.change(objective, "(ausente)", BIN, previous="(ausente)")
        return self.sync(BIN)


class RestTests(Base):

    def test_bearer_create_update_delete_and_replay(self):
        self.rest["static_headers"] = {"Notion-Version": "2022-06-28"}
        self.change()
        out = self.sync()
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(out["external_id"], "item/1")
        call = self.mock.calls[0]
        self.assertEqual((call["method"], call["path"]), ("POST", "/items"))
        self.assertEqual(call["headers"]["authorization"], "Bearer fake-rest-secret")
        self.assertEqual(call["headers"]["notion-version"], "2022-06-28")
        self.assertEqual(call["body"]["record"], {"demo": "ok"})
        self.assertEqual(call["body"]["proposed_by"], A)
        self.assertEqual(call["body"]["confirmed_by"], B)
        self.assertEqual(call["body"]["revision"], 1)
        self.assertEqual(self.sync()["decision"], "skipped_already_synced")

        self.change("actualizar", {"demo": "changed"})
        out = self.sync()
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual((self.mock.calls[-1]["method"], self.mock.calls[-1]["path"]),
                         ("PUT", "/items/item%2F1"))

        self.change("eliminar")
        out = self.sync()
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual((self.mock.calls[-1]["method"], self.mock.calls[-1]["path"]),
                         ("DELETE", "/items/item%2F1"))
        self.assertEqual(len(self.mock.calls), 3)

    def test_api_key_header_and_custom_env(self):
        self.rest.update(auth_type="api_key_header", auth_header_name="X-Custom-Key",
                         secret_env_var="NOTION_API_KEY")
        self.env["NOTION_API_KEY"] = "fake-notion-key"
        self.change()
        self.assertEqual(self.sync()["decision"], "applied")
        h = self.mock.calls[0]["headers"]
        self.assertEqual(h["x-custom-key"], "fake-notion-key")
        self.assertNotIn("authorization", h)

    def test_basic_auth(self):
        self.rest["auth_type"] = "basic"
        self.env["REST_API_SECRET"] = "user:fake pass"
        self.change()
        self.assertEqual(self.sync()["decision"], "applied")
        expected = "Basic " + base64.b64encode(b"user:fake pass").decode()
        self.assertEqual(self.mock.calls[0]["headers"]["authorization"], expected)

    def test_no_auth_and_custom_methods(self):
        self.rest.update(auth_type="none", create_method="PUT", update_method="PATCH",
                         delete_method="POST")
        self.rest.pop("update_url")
        self.change()
        self.assertEqual(self.sync()["decision"], "applied")
        self.change("actualizar", {"demo": 2})
        self.assertEqual(self.sync()["decision"], "applied")
        self.change("eliminar")
        self.assertEqual(self.sync()["decision"], "applied")
        self.assertEqual([c["method"] for c in self.mock.calls], ["PUT", "PATCH", "POST"])
        self.assertEqual(self.mock.calls[1]["path"], "/items")
        self.assertNotIn("authorization", self.mock.calls[0]["headers"])

    def test_payload_template_escapes_values(self):
        self.rest["payload_template"] = (
            '{"data":{{record}},"text":"Registro: {{record}}","revision":{{revision}},'
            '"action":"{{objective}}","service":"{{service}}","request":"{{request_id}}",'
            '"proposer":"{{proposed_by}}","approver":"{{confirmed_by}}"}')
        value = {"text": 'Comillas " y barra ' + chr(92)}
        self.change(value=value)
        out = self.sync()
        self.assertEqual(out["decision"], "applied", out)
        body = self.mock.calls[0]["body"]
        self.assertEqual(body["data"], value)
        self.assertEqual(body["text"], "Registro: " + js(value))
        self.assertEqual(body["revision"], 1)
        self.assertEqual(body["action"], "crear")
        self.assertEqual(body["service"], REST)
        self.assertEqual(body["proposer"], A)
        self.assertEqual(body["approver"], B)

    def test_send_raw_record_json(self):
        self.rest["send_raw_record_json"] = True
        self.change(value=[1, 2, {"a": True}])
        self.assertEqual(self.sync()["decision"], "applied")
        self.assertEqual(self.mock.calls[0]["body"], [1, 2, {"a": True}])
        self.change("eliminar")
        self.assertEqual(self.sync()["decision"], "applied")
        self.assertIsNone(self.mock.calls[-1]["body"])

    def test_raw_mode_rejects_plain_text_before_request(self):
        self.rest["send_raw_record_json"] = True
        self.change(value="texto simple")
        self.assertEqual(self.sync()["decision"], "blocked_sanitizer")
        self.assertEqual(self.mock.calls, [])
        self.assertIsNone(self.ledger.pending(REST))

    def test_dry_run_shows_request_without_network_or_secret(self):
        self.change()
        out, ops = self.sync(dry=True)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls, [])
        self.assertEqual(len(ops), 1)
        self.assertEqual(ops[0]["url"], self.mock.url + "/items")
        self.assertEqual(ops[0]["method"], "POST")
        self.assertEqual(ops[0]["auth_type"], "bearer")
        self.assertEqual(ops[0]["payload"]["record"], {"demo": "ok"})
        self.assertNotIn("fake-rest-secret", json.dumps(ops))
        self.assertIsNone(self.ledger.resource(REST))

    def test_http_errors_do_not_leak_response_or_retry(self):
        self.mock.status = 500
        self.mock.response = {"error": "fake-rest-secret internal details"}
        self.change()
        out = self.sync()
        self.assertEqual(out["decision"], "blocked_uncertain")
        self.assertIn("500", out["reason"])
        self.assertNotIn("fake-rest-secret", json.dumps(out))
        self.assertEqual(self.sync()["decision"], "blocked_uncertain")
        self.assertEqual(len(self.mock.calls), 1)

    def test_redirect_is_not_followed(self):
        self.mock.status = 302
        self.change()
        out = self.sync()
        self.assertEqual(out["decision"], "blocked_uncertain")
        self.assertEqual(len(self.mock.calls), 1)

    def test_missing_response_id_is_uncertain(self):
        self.mock.response = {"other": 1}
        self.change()
        out = self.sync()
        self.assertEqual(out["decision"], "blocked_uncertain")
        self.assertIn("identificador", out["reason"])

    def test_empty_response_without_id_path(self):
        self.rest.pop("id_json_path")
        self.mock.status = 204
        self.mock.response = None
        self.change()
        out = self.sync()
        self.assertEqual(out["decision"], "applied", out)
        self.assertTrue(out["external_id"].startswith("rest_"))

    def test_missing_credentials_blocks_before_request(self):
        self.env.pop("REST_API_SECRET")
        self.change()
        self.assertEqual(self.sync()["decision"], "blocked_credentials")
        self.assertEqual(self.mock.calls, [])
        self.assertIsNone(self.ledger.pending(REST))

    def test_secret_in_payload_is_blocked(self):
        self.change(value={"text": "fake-rest-secret"})
        self.assertEqual(self.sync()["decision"], "blocked_sanitizer")
        self.assertEqual(self.mock.calls, [])

    def test_invalid_configurations(self):
        cases = [
            {"endpoint_url": "http://example.com/items"},
            {"endpoint_url": "https://user:pass@example.com/items"},
            {"endpoint_url": "https://127.0.0.1/items", "allow_local": False},
            {"endpoint_url": "https://api.binance.com/api/v3/order"},
            {"update_url": "https://{{external_id}}.example.com/items"},
            {"create_url": "https://example.com/{{external_id}}"},
            {"create_method": "TRACE"},
            {"auth_type": "oauth"},
            {"secret_env_var": "TELEGRAM_BOT_TOKEN"},
            {"secret_env_var": "BINANCE_API_SECRET"},
            {"static_headers": {"Authorization": "Bearer x"}},
            {"static_headers": {"X-Test": "a" + chr(13) + chr(10) + "b"}},
            {"payload_template": '{"x":{{unknown}}}'},
            {"payload_template": "not json"},
            {"id_json_path": "data..id"},
        ]
        for case in cases:
            with self.subTest(case=case):
                cfg = copy.deepcopy(self.cfg)
                cfg["service_adapters"][REST].update(case)
                with self.assertRaises(Blocked):
                    validate_config(cfg)

    def test_dual_approval_and_kill_switch(self):
        self.cfg["service_policies"] = {REST: {"require_dual_approval": True}}
        self.actors = {"proposed_by": A, "confirmed_by": A}
        self.change()
        self.assertEqual(self.sync()["decision"], "blocked_dual_approval")
        self.actors = {"proposed_by": A, "confirmed_by": B}
        self.stop.write_text("STOP")
        self.assertEqual(self.sync()["decision"], "blocked_kill_switch")
        self.stop.unlink()
        self.assertEqual(self.sync()["decision"], "applied")
        self.assertEqual(len(self.mock.calls), 1)

    def test_multiple_custom_rest_services(self):
        custom = "servicio_notion"
        self.cfg["services"].append(custom)
        self.cfg["service_adapters"][custom] = {
            "adapter": "rest_api", "endpoint_url": self.mock.url + "/notion", "auth_type": "none", "allow_local": True}
        # El registro se creó antes de añadir el servicio; se abre de nuevo para fijar el destino.
        self.ledger.close()
        self.ledger = Ledger(self.root / "runtime", "live", self.cfg)
        self.change(service=custom)
        self.assertEqual(self.sync(custom)["decision"], "applied")
        self.assertEqual(self.mock.calls[0]["path"], "/notion")


class BinanceTests(Base):
    def test_default_test_mode_signs_request(self):
        out = self.place()
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(len(self.mock.calls), 1)
        call = self.mock.calls[0]
        self.assertEqual((call["method"], call["path"]), ("POST", "/api/v3/order/test"))
        self.assertEqual(self.mock.signature_errors, [])
        self.assertEqual(call["params"]["symbol"], "BTCUSDT")
        self.assertEqual(call["params"]["quoteOrderQty"], "10")
        self.assertEqual(call["params"]["newClientOrderId"], client_order_id(BIN, 1))
        self.assertIn("timestamp", call["params"])
        self.assertNotIn("fake-binance", json.dumps(out))

    def test_live_mode_places_limit_order(self):
        self.binance["test_mode"] = False
        out = self.place("LIMIT")
        self.assertEqual(out["decision"], "applied", out)
        call = self.mock.calls[0]
        self.assertEqual((call["method"], call["path"]), ("POST", "/api/v3/order"))
        self.assertEqual(call["params"]["quantity"], "0.0002")
        self.assertEqual(call["params"]["price"], "50000")
        self.assertEqual(call["params"]["timeInForce"], "GTC")
        self.assertEqual(self.mock.signature_errors, [])

    def test_default_base_url_is_testnet(self):
        from bridge.binance import base_url
        self.assertEqual(base_url({}), "https://testnet.binance.vision")

    def test_credentials_only_from_local_env_file(self):
        self.write_env(BINANCE_API_KEY=None, BINANCE_API_SECRET=None)
        with patch.dict(os.environ, {"BINANCE_API_KEY": "fake-binance-key",
                                     "BINANCE_API_SECRET": "fake-binance-secret"}):
            self.env.update(BINANCE_API_KEY="fake-binance-key", BINANCE_API_SECRET="fake-binance-secret")
            out = self.place()
        self.assertEqual(out["decision"], "blocked_credentials", out)
        self.assertEqual(self.mock.calls, [])

    def assert_order_blocked(self, order, decision="blocked_risk"):
        self.change("crear", order, BIN)
        out = self.sync(BIN)
        self.assertEqual(out["decision"], decision, out)
        self.assertEqual(self.mock.calls, [])
        self.assertIsNone(self.ledger.pending(BIN))

    def test_disallowed_symbol(self):
        self.assert_order_blocked(self.order(symbol="SOLUSDT"))

    def test_market_over_limit(self):
        self.assert_order_blocked(self.order(quoteOrderQty="15.01"))

    def test_limit_over_limit(self):
        self.assert_order_blocked(self.order("LIMIT", quantity="1", price="15.01"))

    def test_exact_limit_is_allowed(self):
        self.assertEqual(self.place(quoteOrderQty="15")["decision"], "applied")

    def test_missing_allowed_symbols(self):
        for value in (None, []):
            with self.subTest(value=value):
                cfg = copy.deepcopy(self.cfg)
                if value is None:
                    cfg["service_adapters"][BIN].pop("allowed_symbols")
                else:
                    cfg["service_adapters"][BIN]["allowed_symbols"] = value
                with self.assertRaises(Blocked):
                    validate_config(cfg)
        self.assertEqual(self.mock.calls, [])

    def test_unverifiable_notional(self):
        self.assert_order_blocked({"symbol": "BTCUSDT", "side": "SELL", "type": "MARKET", "quantity": "1"})

    def test_invalid_numbers(self):
        self.assert_order_blocked(self.order(quoteOrderQty="NaN"))

    def test_negative_amount(self):
        self.assert_order_blocked(self.order(quoteOrderQty=-1))

    def test_boolean_amount(self):
        self.assert_order_blocked(self.order(quoteOrderQty=True))

    def test_disallowed_side(self):
        self.binance["allowed_sides"] = ["BUY"]
        self.assert_order_blocked(self.order(side="SELL"))

    def test_disallowed_order_type(self):
        self.binance["allowed_order_types"] = ["LIMIT"]
        self.assert_order_blocked(self.order())

    def test_unknown_fields_cannot_override_endpoint(self):
        self.assert_order_blocked(self.order(endpoint="/sapi/v1/capital/withdraw/apply"))

    def test_invalid_config_values(self):
        for changes in (
            {"test_mode": "false"}, {"max_notional_usdt": float("inf")},
            {"max_notional_usdt": 0}, {"max_notional_usdt": True},
            {"allowed_symbols": ["ETHBTC"]}, {"allowed_order_types": ["STOP_LOSS"]},
            {"allowed_sides": []},
        ):
            with self.subTest(changes=changes):
                cfg = copy.deepcopy(self.cfg)
                cfg["service_adapters"][BIN].update(changes)
                with self.assertRaises(Blocked):
                    validate_config(cfg)

    def test_forbidden_endpoints_are_never_called(self):
        adapter = BinanceAdapter(self.cfg, BIN, env_path=self.env_path, env=self.env, live=True)
        adapter.approval_state = {}
        for method, path in (
            ("POST", "/sapi/v1/capital/withdraw/apply"),
            ("POST", "/sapi/v1/asset/transfer"),
            ("POST", "/sapi/v1/margin/order"),
            ("POST", "/fapi/v1/order"),
        ):
            with self.subTest(path=path), self.assertRaises(Blocked):
                adapter._request(method, path, {})
        self.assertEqual(self.mock.calls, [])

    def test_single_agent_blocked_when_dual_approval_required(self):
        self.cfg["service_policies"] = {BIN: {"require_dual_approval": True, "approver_agents": [B]}}
        self.actors = {"proposed_by": A, "confirmed_by": A}
        out = self.place()
        self.assertEqual(out["decision"], "blocked_dual_approval")
        self.assertEqual(self.mock.calls, [])
        self.actors = {"proposed_by": A, "confirmed_by": C}
        self.assertEqual(self.sync(BIN)["decision"], "blocked_approver_not_allowed")
        self.assertEqual(self.mock.calls, [])
        self.actors = {"proposed_by": A, "confirmed_by": B}
        self.assertEqual(self.sync(BIN)["decision"], "applied")
        self.assertEqual(len(self.mock.calls), 1)

    def test_allowed_agents(self):
        self.cfg["service_policies"] = {BIN: {"allowed_agents": [C]}}
        self.assertEqual(self.place()["decision"], "blocked_agent_not_allowed")
        self.assertEqual(self.mock.calls, [])

    def test_kill_switch(self):
        self.stop.write_text("STOP")
        self.assertEqual(self.place()["decision"], "blocked_kill_switch")
        self.assertEqual(self.mock.calls, [])

    def test_idempotent_client_order_id(self):
        first = client_order_id(BIN, 1)
        self.assertEqual(first, client_order_id(BIN, 1))
        self.assertNotEqual(first, client_order_id(BIN, 2))
        self.assertNotEqual(first, client_order_id("servicio_otro", 1))
        self.assertLessEqual(len(first), 36)
        self.assertEqual(self.place()["external_id"], first)
        self.assertEqual(self.sync(BIN)["decision"], "skipped_already_synced")
        self.assertEqual(len(self.mock.calls), 1)

        adapter = BinanceAdapter(self.cfg, BIN, env_path=self.env_path, env=self.env,
                                 live=True, ledger=self.ledger)
        state = self.source().read(BIN)
        adapter.approval_state = state
        ob = state["outbox"]
        with self.assertRaises(Blocked):
            adapter.create(json.loads(ob["record"]), ob)
        self.assertEqual(len(self.mock.calls), 1)

    def test_cancel_open_limit_order(self):
        self.binance["test_mode"] = False
        self.assertEqual(self.place("LIMIT")["decision"], "applied")
        out = self.cancel()
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual([(c["method"], c["path"]) for c in self.mock.calls],
                         [("POST", "/api/v3/order"), ("GET", "/api/v3/order"), ("DELETE", "/api/v3/order")])
        self.assertEqual(self.mock.calls[-1]["params"]["orderId"], "100")
        self.assertIn("cancelada", out["reason"])
        self.assertEqual(self.mock.signature_errors, [])

    def test_undo_cancels_open_order(self):
        self.binance["test_mode"] = False
        self.place("LIMIT")
        out = self.cancel("deshacer")
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls[-1]["method"], "DELETE")

    def test_filled_limit_order_is_not_canceled(self):
        self.binance["test_mode"] = False
        self.place("LIMIT")
        self.mock.query_status = "FILLED"
        out = self.cancel()
        self.assertEqual(out["decision"], "applied", out)
        self.assertIn("completamente ejecutada", out["reason"])
        self.assertNotIn("DELETE", [c["method"] for c in self.mock.calls])

    def test_market_order_is_not_canceled(self):
        self.binance["test_mode"] = False
        self.place("MARKET")
        out = self.cancel()
        self.assertEqual(out["decision"], "applied", out)
        self.assertIn("Orden de mercado", out["reason"])
        self.assertEqual(len(self.mock.calls), 1)

    def test_test_mode_cancel_sends_nothing(self):
        self.place("LIMIT")
        out = self.cancel()
        self.assertEqual(out["decision"], "applied", out)
        self.assertIn("Orden de prueba", out["reason"])
        self.assertEqual(len(self.mock.calls), 1)

    def test_cancel_requires_dual_approval(self):
        self.binance["test_mode"] = False
        self.cfg["service_policies"] = {BIN: {"require_dual_approval": True}}
        self.place("LIMIT")
        self.actors = {"proposed_by": A, "confirmed_by": A}
        self.assertEqual(self.cancel()["decision"], "blocked_dual_approval")
        self.assertEqual(len(self.mock.calls), 1)

    def test_kill_switch_between_query_and_cancel(self):
        self.binance["test_mode"] = False
        self.place("LIMIT")
        self.mock.on_query = lambda: self.stop.write_text("STOP")
        out = self.cancel()
        self.assertEqual(out["decision"], "blocked_kill_switch", out)
        self.assertNotIn("DELETE", [c["method"] for c in self.mock.calls])

    def test_mode_change_prevents_canceling_live_order(self):
        self.binance["test_mode"] = False
        self.place("LIMIT")
        self.binance["test_mode"] = True
        self.assertEqual(self.cancel()["decision"], "blocked_risk")
        self.assertEqual(len(self.mock.calls), 1)

    def test_update_is_rejected(self):
        self.place("LIMIT")
        self.change("actualizar", self.order("LIMIT", price="40000"), BIN)
        self.assertEqual(self.sync(BIN)["decision"], "blocked_risk")
        self.assertEqual(len(self.mock.calls), 1)

    def test_undo_does_not_recreate_order(self):
        self.place("LIMIT")
        self.cancel()
        self.change("deshacer", service=BIN, previous=self.order("LIMIT"))
        self.assertEqual(self.sync(BIN)["decision"], "blocked_risk")
        self.assertEqual(len(self.mock.calls), 1)

    def test_dry_run(self):
        self.change("crear", self.order("LIMIT"), BIN)
        out, ops = self.sync(BIN, dry=True)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(ops[0]["url"], self.mock.url + "/api/v3/order/test")
        self.assertEqual(ops[0]["auth_type"], "hmac_sha256")
        self.assertEqual(ops[0]["notional_usdt"], "10")
        self.assertEqual(self.mock.calls, [])
        self.assertNotIn("fake-binance", json.dumps(ops))

    def test_dry_run_enforces_risk(self):
        self.change("crear", self.order(quoteOrderQty=100), BIN)
        out, ops = self.sync(BIN, dry=True)
        self.assertEqual(out["decision"], "blocked_risk")
        self.assertEqual(ops, [])

    def test_exchange_error_is_reported_without_secrets(self):
        self.mock.status = 400
        self.mock.response = {"code": -1013, "msg": "fake-binance-secret"}
        out = self.place()
        self.assertEqual(out["decision"], "blocked_uncertain")
        self.assertIn("-1013", out["reason"])
        self.assertNotIn("fake-binance", json.dumps(out))

    def test_redirect_is_not_followed(self):
        self.mock.status = 307
        out = self.place()
        self.assertEqual(out["decision"], "blocked_uncertain")
        self.assertEqual(len(self.mock.calls), 1)

    def test_configured_proxy(self):
        # El servidor simulado actúa como proxy HTTP y recibe la URL absoluta.
        proxy = MockServer()
        try:
            self.write_env(BINANCE_PROXY_URL=proxy.url)
            # El proxy no reconoce /api/v3 porque la ruta es absoluta; devolverá su respuesta REST.
            out = self.place()
            self.assertEqual(len(proxy.calls), 1)
            self.assertEqual(self.mock.calls, [])
            self.assertEqual(out["decision"], "applied", out)
        finally:
            proxy.close()


class AppV03Tests(Base):
    def make_app(self):
        app = App(self.root / "app", process_env={})
        self.addCleanup(app.close)
        return app

    def test_save_config_and_masked_secrets(self):
        app = self.make_app()
        cfg = copy.deepcopy(self.cfg)
        cfg["service_adapters"][REST]["secret_env_var"] = "NOTION_API_KEY"
        app.save_config(cfg)
        app.set_secret("rest", "fake-rest-ui-secret")
        app.set_secret("binance_key", "fake-binance-key")
        app.set_secret("binance_secret", "fake-binance-secret")
        app.set_secret("binance_proxy", "http://user:fakepass@127.0.0.1:8080")
        app.set_binance_url(self.mock.url)
        env = app.read_local_env()
        self.assertEqual(env["NOTION_API_KEY"], "fake-rest-ui-secret")
        self.assertEqual(env["BINANCE_BASE_URL"], self.mock.url)
        status = app.status()
        text = json.dumps(status)
        for secret in ("fake-rest-ui-secret", "fake-binance-key", "fake-binance-secret", "fakepass"):
            self.assertNotIn(secret, text)
        for name in ("rest", "binance_key", "binance_secret", "binance_proxy"):
            self.assertEqual(status["secrets"][name], {"configured": True})
        self.assertNotIn("fake-rest-ui-secret", app.config_path.read_text())

    def test_config_rejects_inline_secrets(self):
        app = self.make_app()
        cfg = copy.deepcopy(self.cfg)
        cfg["service_adapters"][REST]["api_key"] = "inline"
        with self.assertRaises(Blocked):
            app.save_config(cfg)

    def test_app_runs_rest_and_binance(self):
        app = self.make_app()
        app.save_config(copy.deepcopy(self.cfg))
        app.set_secret("hifas", "fake-hifas-credential-123")
        app.set_secret("rest", "fake-rest-secret")
        app.set_secret("binance_key", "fake-binance-key")
        app.set_secret("binance_secret", "fake-binance-secret")
        app.set_binance_url(self.mock.url)
        app.activate()
        self.change()
        self.change("crear", self.order(), BIN)
        with patch("bridge.app.HifasSource", return_value=self.source()):
            dry = app.run_once(live=False)
            self.assertEqual([r["decision"] for r in dry["results"]], ["applied", "applied"], dry)
            self.assertEqual(self.mock.calls, [])
            live = app.run_once(live=True)
            self.assertEqual([r["decision"] for r in live["results"]], ["applied", "applied"], live)
        self.assertEqual(len(self.mock.calls), 2)
        app.pause()
        self.assertEqual(app.run_once(live=True)["results"][0]["decision"], "blocked_kill_switch")


if __name__ == "__main__":
    unittest.main()

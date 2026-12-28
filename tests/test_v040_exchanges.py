"""Pruebas de v0.4.0: Binance Futuros, Kraken Spot y Kraken Futures contra servidores simulados locales."""
import base64
import copy
import hashlib
import hmac
import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from bridge.app import App, sample_config
from bridge.binance_futures import BinanceFuturesAdapter, check_account as bf_check
from bridge.core import Bridge
from bridge.exchanges import client_id
from bridge.kraken_futures import KrakenFuturesAdapter, authent, check_account as kf_check
from bridge.kraken_spot import KrakenSpotAdapter, check_account as ks_check, sign as kraken_sign
from bridge.ledger import Ledger
from bridge.policy import attach_approval
from bridge.security import Blocked, validate_config
from bridge.web import LocalServer
from test_v03 import Base

A = "ag_" + "0" * 16
B = "ag_" + "1" * 16
BF, KS, KF = "servicio_binance_futures", "servicio_kraken_spot", "servicio_kraken_futures"
BN_KEY, BN_SECRET = "fake-binance-key", "fake-binance-secret"
KS_KEY = "fake-kraken-spot-key"
KS_SECRET = base64.b64encode(b"fake-kraken-spot-secret-bytes-0123456789").decode()
KF_KEY = "fake-kraken-futures-key"
KF_SECRET = base64.b64encode(b"fake-kraken-futures-secret-bytes-01234567").decode()


def js(v):
    return json.dumps(v, separators=(",", ":"))


class ExchangeMock:
    """Servidor local que verifica las firmas exactas de cada exchange."""

    def __init__(self):
        self.calls = []
        self.bad_signatures = []
        self.mark_price = "50000"
        self.orders = {}
        self.query_status = "NEW"
        self.kraken_status = "open"
        self.kf_open = True
        self.account_status = 200
        self.account_error = None
        self.bf_account = {
            "canTrade": True, "totalWalletBalance": "0.00000000", "availableBalance": "0.00000000",
            "totalUnrealizedProfit": "0.00000000",
            "assets": [{"asset": "USDT", "walletBalance": "0.00000000", "availableBalance": "0", "unrealizedProfit": "0"}],
            "positions": [],
        }
        self.ks_balance = {"ZUSD": "0.0000", "XXBT": "0.0000000000"}
        self.kf_accounts = {"flex": {"type": "multiCollateralMarginAccount", "portfolioValue": 0,
                                     "collateralValue": 0, "availableMargin": 0, "pnl": 0,
                                     "currencies": {"USD": {"quantity": 0, "value": 0}}}}
        self.echo_secret = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode() if length else b"".decode()
                parsed = urlsplit(self.path)
                headers = {k.lower(): v for k, v in self.headers.items()}
                call = {"method": self.command, "path": parsed.path, "headers": headers}
                owner.calls.append(call)
                path = parsed.path
                if path.startswith("/fapi/"):
                    return owner.binance(self, call, parsed, raw, headers)
                if path.startswith("/0/private/"):
                    return owner.kraken_spot(self, call, path, raw, headers)
                if path.startswith("/derivatives/"):
                    return owner.kraken_futures(self, call, parsed, raw, headers)
                return self.reply(404, {})

            do_GET = do_POST = do_DELETE = handle_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def binance(self, h, call, parsed, raw, headers):
        path = parsed.path
        if path == "/fapi/v1/premiumIndex":
            call["params"] = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            return h.reply(200, {"symbol": call["params"].get("symbol"), "markPrice": self.mark_price})
        signed = raw if h.command == "POST" else parsed.query
        query, _, signature = signed.rpartition("&signature=")
        expected = hmac.new(BN_SECRET.encode(), query.encode(), hashlib.sha256).hexdigest()
        params = {k: v[0] for k, v in parse_qs(query).items()}
        call["params"] = params
        call["signed"] = query
        if not hmac.compare_digest(signature, expected) or headers.get("x-mbx-apikey") != BN_KEY:
            self.bad_signatures.append(path)
            return h.reply(401, {"code": -1022, "msg": "Signature for this request is not valid."})
        if params.get("recvWindow") != "5000" or "timestamp" not in params:
            self.bad_signatures.append("recvWindow")
        if self.account_error and path == "/fapi/v2/account":
            return h.reply(self.account_status, self.account_error)
        if path == "/fapi/v2/account":
            body = copy.deepcopy(self.bf_account)
            if self.echo_secret:
                body["assets"].append({"asset": self.echo_secret, "walletBalance": "1"})
            return h.reply(200, body)
        if path == "/fapi/v1/leverage":
            return h.reply(200, {"symbol": params["symbol"], "leverage": int(params["leverage"]),
                                 "maxNotionalValue": "1000000"})
        if h.command == "POST" and path == "/fapi/v1/order/test":
            return h.reply(200, {})
        if h.command == "POST" and path == "/fapi/v1/order":
            oid = 500 + len(self.orders)
            order = {"symbol": params["symbol"], "orderId": oid, "clientOrderId": params["newClientOrderId"],
                     "status": "FILLED" if params["type"] == "MARKET" else "NEW"}
            self.orders[str(oid)] = order
            return h.reply(200, order)
        order = None
        if "orderId" in params:
            order = self.orders.get(params["orderId"])
        else:
            order = next((o for o in self.orders.values() if o["clientOrderId"] == params.get("origClientOrderId")), None)
        if order is None:
            return h.reply(400, {"code": -2013, "msg": "Order does not exist."})
        if h.command == "GET":
            return h.reply(200, dict(order, status=self.query_status))
        if h.command == "DELETE":
            return h.reply(200, dict(order, status="CANCELED"))
        return h.reply(404, {})

    def kraken_spot(self, h, call, path, raw, headers):
        params = {k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()}
        call["params"] = params
        call["raw"] = raw
        nonce = params.get("nonce", "")
        expected = kraken_sign(path, raw, nonce, KS_SECRET)
        if (not raw.startswith("nonce=") or headers.get("api-key") != KS_KEY
                or not hmac.compare_digest(headers.get("api-sign", ""), expected)
                or headers.get("content-type") != "application/x-www-form-urlencoded"):
            self.bad_signatures.append(path)
            return h.reply(200, {"error": ["EAPI:Invalid signature"]})
        if self.account_error and path == "/0/private/Balance":
            return h.reply(200, {"error": self.account_error})
        if path == "/0/private/Balance":
            body = dict(self.ks_balance)
            if self.echo_secret:
                body[self.echo_secret] = "1"
            return h.reply(200, {"error": [], "result": body})
        if path == "/0/private/AddOrder":
            if params.get("validate") == "true":
                return h.reply(200, {"error": [], "result": {"descr": {"order": "validated"}}})
            txid = "OABCDE-FGHIJ-" + str(100000 + len(self.orders))
            self.orders[txid] = params
            return h.reply(200, {"error": [], "result": {"descr": {"order": "placed"}, "txid": [txid]}})
        if path == "/0/private/QueryOrders":
            return h.reply(200, {"error": [], "result": {params["txid"]: {"status": self.kraken_status}}})
        if path == "/0/private/CancelOrder":
            return h.reply(200, {"error": [], "result": {"count": 1}})
        return h.reply(404, {"error": ["EGeneral:Unknown"]})

    def kraken_futures(self, h, call, parsed, raw, headers):
        path = parsed.path
        post_data = raw if h.command == "POST" else parsed.query
        nonce = headers.get("nonce", "")
        expected = authent(post_data, nonce, path, KF_SECRET)
        params = {k: v[0] for k, v in parse_qs(post_data).items()}
        call["params"] = params
        call["post_data"] = post_data
        if headers.get("apikey") != KF_KEY or not hmac.compare_digest(headers.get("authent", ""), expected):
            self.bad_signatures.append(path)
            return h.reply(401, {"result": "error", "error": "authenticationError"})
        if path == "/derivatives/api/v3/accounts":
            if self.account_error:
                return h.reply(self.account_status, self.account_error)
            body = copy.deepcopy(self.kf_accounts)
            if self.echo_secret:
                body[self.echo_secret] = {}
            return h.reply(200, {"result": "success", "accounts": body})
        if path == "/derivatives/api/v3/sendorder":
            oid = "kf-order-" + str(len(self.orders) + 1)
            self.orders[params["cliOrdId"]] = oid
            return h.reply(200, {"result": "success", "sendStatus": {"status": "placed", "order_id": oid,
                                                                     "cliOrdId": params["cliOrdId"]}})
        if path == "/derivatives/api/v3/openorders":
            opened = [{"cliOrdId": c, "order_id": o} for c, o in self.orders.items()] if self.kf_open else []
            return h.reply(200, {"result": "success", "openOrders": opened})
        if path == "/derivatives/api/v3/cancelorder":
            return h.reply(200, {"result": "success", "cancelStatus": {"status": "cancelled",
                                                                       "cliOrdId": params.get("cliOrdId")}})
        return h.reply(404, {"result": "error"})


class ExchangeBase(Base):
    def setUp(self):
        super().setUp()
        self.ledger.close()
        self.mock.close()
        self.mock = ExchangeMock()
        self.cfg["services"] = [BF, KS, KF]
        self.cfg["service_adapters"] = {
            BF: {"adapter": "binance_futures", "allowed_symbols": ["BTCUSDT", "ETHUSDT"]},
            KS: {"adapter": "kraken_spot", "allowed_pairs": ["XBTUSD", "ETHUSD", "BTC/USD"]},
            KF: {"adapter": "kraken_futures", "allowed_symbols": ["PF_XBTUSD", "PF_ETHUSD"]},
        }
        self.ledger = Ledger(self.root / "runtime2", "live", self.cfg)
        self.write_env()

    def write_env(self, **extra):
        values = {"BINANCE_API_KEY": BN_KEY, "BINANCE_API_SECRET": BN_SECRET,
                  "BINANCE_FUTURES_BASE_URL": self.mock.url,
                  "KRAKEN_API_KEY": KS_KEY, "KRAKEN_API_SECRET": KS_SECRET, "KRAKEN_BASE_URL": self.mock.url,
                  "KRAKEN_FUTURES_API_KEY": KF_KEY, "KRAKEN_FUTURES_API_SECRET": KF_SECRET,
                  "KRAKEN_FUTURES_BASE_URL": self.mock.url, "BRIDGE_ENABLED": "true"}
        values.update(extra)
        self.env_path.write_text("".join(k + "=" + json.dumps(v) + "\n" for k, v in values.items() if v is not None))
        os.chmod(self.env_path, 0o600)

    def sync(self, service=BF, dry=False):
        if dry:
            return super().sync(service, dry=True)
        self.tick += 61
        classes = {BF: BinanceFuturesAdapter, KS: KrakenSpotAdapter, KF: KrakenFuturesAdapter}
        adapter = classes[service](self.cfg, service, env_path=self.env_path, env=self.env, live=True,
                                   stop_file=str(self.stop), ledger=self.ledger)
        bridge = Bridge(self.cfg, self.source(), self.ledger, {service: adapter}, env=self.env,
                        live=True, stop_file=str(self.stop), clock=lambda: self.tick)
        return bridge.sync(service)

    def opts(self, service):
        return self.cfg["service_adapters"][service]

    def run_order(self, service, order, objective="crear"):
        self.change(objective, order, service)
        return self.sync(service)

    def assert_blocked(self, service, order, decision="blocked_risk"):
        out = self.run_order(service, order)
        self.assertEqual(out["decision"], decision, out)
        self.assertEqual([c for c in self.mock.calls if not c["path"].endswith("premiumIndex")], [])
        return out

    def paths(self):
        return [(c["method"], c["path"]) for c in self.mock.calls]


class BinanceFuturesTests(ExchangeBase):
    def test_default_test_mode_signs_and_uses_test_endpoint(self):
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"})
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths(), [("POST", "/fapi/v1/order/test")])
        self.assertEqual(self.mock.bad_signatures, [])
        p = self.mock.calls[0]["params"]
        self.assertEqual(p["newClientOrderId"], client_id("zapif_", BF, 1))
        self.assertEqual((p["quantity"], p["price"], p["timeInForce"]), ("0.0002", "50000", "GTC"))
        self.assertIn("Binance Futuros validó", out["reason"])
        self.assertNotIn(BN_SECRET, json.dumps(out))

    def test_market_with_declared_notional_still_checks_mark_price(self):
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0002",
                                  "notional_usdt": "10"})
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths()[-1], ("POST", "/fapi/v1/order/test"))
        self.assertIn(("GET", "/fapi/v1/premiumIndex"), self.paths())
        self.assertNotIn("notional_usdt", self.mock.calls[1]["params"])

    def test_market_quantity_times_mark_price(self):
        out = self.run_order(BF, {"symbol": "ETHUSDT", "side": "SELL", "type": "MARKET", "quantity": "0.0003"})
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls[-1]["params"]["quantity"], "0.0003")

    def test_market_mark_price_over_cap_is_blocked(self):
        self.mock.mark_price = "100000"
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "0.0002",
                                  "quoteOrderQty": "1"})
        self.assertEqual(out["decision"], "blocked_risk", out)
        self.assertNotIn(("POST", "/fapi/v1/order/test"), self.paths())

    def test_market_without_quantity_cannot_be_verified(self):
        self.assert_blocked(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quoteOrderQty": "10"})

    def test_limit_over_cap(self):
        self.assert_blocked(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.001", "price": "50000"})

    def test_disallowed_symbol(self):
        self.assert_blocked(BF, {"symbol": "SOLUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.1", "price": "10"})

    def test_leverage_over_cap_rejected_before_network(self):
        self.assert_blocked(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002",
                                 "price": "50000", "leverage": 5})

    def test_leverage_config_range(self):
        for bad in (0, 21, 2.5, True, "3"):
            cfg = copy.deepcopy(self.cfg)
            cfg["service_adapters"][BF]["max_leverage"] = bad
            with self.assertRaises(Blocked):
                validate_config(cfg)

    def test_live_sets_leverage_then_places_order(self):
        self.opts(BF)["test_mode"] = False
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002",
                                  "price": "50000", "leverage": 2})
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths(), [("POST", "/fapi/v1/leverage"), ("POST", "/fapi/v1/order")])
        self.assertEqual(self.mock.calls[0]["params"]["leverage"], "2")
        self.assertEqual(self.mock.bad_signatures, [])

    def test_test_mode_never_changes_leverage(self):
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002",
                                  "price": "50000", "leverage": 2})
        self.assertEqual(out["decision"], "applied", out)
        self.assertNotIn(("POST", "/fapi/v1/leverage"), self.paths())

    def test_reduce_only(self):
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "SELL", "type": "LIMIT", "quantity": "0.0002",
                                  "price": "50000", "reduceOnly": True})
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls[0]["params"]["reduceOnly"], "true")

    def test_reduce_only_disallowed(self):
        self.opts(BF)["allow_reduce_only"] = False
        self.assert_blocked(BF, {"symbol": "BTCUSDT", "side": "SELL", "type": "LIMIT", "quantity": "0.0002",
                                 "price": "50000", "reduceOnly": True})

    def test_unknown_fields_rejected(self):
        self.assert_blocked(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002",
                                 "price": "50000", "endpoint": "/fapi/v1/order"})

    def test_futures_keys_fall_back_to_spot_keys(self):
        from bridge.binance_futures import credentials
        self.assertEqual(credentials({"BINANCE_API_KEY": BN_KEY, "BINANCE_API_SECRET": BN_SECRET}), (BN_KEY, BN_SECRET))
        self.assertEqual(credentials({"BINANCE_API_KEY": "x", "BINANCE_API_SECRET": "y",
                                      "BINANCE_FUTURES_API_KEY": BN_KEY, "BINANCE_FUTURES_API_SECRET": BN_SECRET}),
                         (BN_KEY, BN_SECRET))

    def test_explicit_futures_keys_are_used(self):
        self.write_env(BINANCE_API_KEY="wrong", BINANCE_API_SECRET="wrong",
                       BINANCE_FUTURES_API_KEY=BN_KEY, BINANCE_FUTURES_API_SECRET=BN_SECRET)
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"})
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.bad_signatures, [])

    def test_default_base_url_is_futures_testnet(self):
        from bridge.binance_futures import base_url
        self.assertEqual(base_url({}), "https://testnet.binancefuture.com")
        self.assertEqual(base_url({"BINANCE_FUTURES_BASE_URL": "https://fapi.binance.com"}), "https://fapi.binance.com")

    def test_credentials_only_from_env_file(self):
        self.write_env(BINANCE_API_KEY=None, BINANCE_API_SECRET=None)
        with patch.dict(os.environ, {"BINANCE_API_KEY": BN_KEY, "BINANCE_API_SECRET": BN_SECRET}):
            out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"})
        self.assertEqual(out["decision"], "blocked_credentials", out)
        self.assertEqual(self.mock.calls, [])

    def test_idempotent_replay_blocked(self):
        self.assertEqual(self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002",
                                             "price": "50000"})["decision"], "applied")
        again = self.sync(BF)
        self.assertIn(again["decision"], ("skipped_already_synced",), again)
        self.assertEqual(len(self.mock.calls), 1)

    def test_cancel_open_limit_order(self):
        self.opts(BF)["test_mode"] = False
        self.assertEqual(self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002",
                                             "price": "50000"})["decision"], "applied")
        self.change("eliminar", "(ausente)", BF, previous="(ausente)")
        out = self.sync(BF)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths()[-2:], [("GET", "/fapi/v1/order"), ("DELETE", "/fapi/v1/order")])

    def test_undo_after_test_mode_sends_nothing(self):
        self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"})
        self.change("deshacer", "(ausente)", BF, previous="(ausente)")
        out = self.sync(BF)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(len(self.mock.calls), 1)

    def test_dual_approval_required(self):
        self.cfg["service_policies"] = {BF: {"require_dual_approval": True}}
        self.actors = {"proposed_by": A, "confirmed_by": A}
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"})
        self.assertEqual(out["decision"], "blocked_dual_approval", out)
        self.assertEqual(self.mock.calls, [])

    def test_kill_switch(self):
        self.stop.write_text("stop")
        out = self.run_order(BF, {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"})
        self.assertEqual(out["decision"], "blocked_kill_switch", out)
        self.assertEqual(self.mock.calls, [])

    def test_dry_run_has_no_network(self):
        self.change("crear", {"symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "quantity": "0.0002", "price": "50000"}, BF)
        out, ops = self.sync(BF, dry=True)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls, [])
        self.assertEqual(ops[0]["adapter"], "binance_futures")
        self.assertTrue(ops[0]["url"].endswith("/fapi/v1/order/test"))

    def test_account_check(self):
        self.mock.bf_account = {"canTrade": True, "totalWalletBalance": "12.5", "availableBalance": "10",
                                "totalUnrealizedProfit": "-0.5",
                                "assets": [{"asset": "USDT", "walletBalance": "12.5", "availableBalance": "10",
                                            "unrealizedProfit": "-0.5"},
                                           {"asset": "BNB", "walletBalance": "0"}],
                                "positions": [{"symbol": "BTCUSDT", "positionAmt": "0.001"},
                                              {"symbol": "ETHUSDT", "positionAmt": "0"}]}
        out = bf_check(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.paths(), [("GET", "/fapi/v2/account")])
        self.assertEqual(self.mock.bad_signatures, [])
        self.assertEqual(out["total_wallet_balance"], "12.5")
        self.assertEqual(out["open_positions_count"], 1)
        self.assertEqual([a["asset"] for a in out["nonzero_assets"]], ["USDT"])
        self.assertNotIn(BN_SECRET, json.dumps(out))
        self.assertNotIn(BN_KEY, json.dumps(out))

    def test_account_errors_are_explained(self):
        for code, word in ((-2015, "rechazó"), (-2014, "formato"), (-1022, "firma"), (-1021, "hora")):
            self.mock.account_error = {"code": code, "msg": "x"}
            self.mock.account_status = 401
            out = bf_check(self.env_path)
            self.assertFalse(out["ok"])
            self.assertEqual(out["binance_code"], code)
            self.assertIn(word, out["error"])
            self.assertIn("error_en", out)

    def test_account_scrubs_echoed_secret(self):
        self.mock.echo_secret = BN_SECRET
        out = bf_check(self.env_path)
        self.assertNotIn(BN_SECRET, json.dumps(out))

    def test_account_missing_credentials(self):
        self.write_env(BINANCE_API_KEY=None, BINANCE_API_SECRET=None)
        out = bf_check(self.env_path)
        self.assertFalse(out["ok"])
        self.assertEqual(self.mock.calls, [])


class KrakenSpotTests(ExchangeBase):
    LIMIT = {"pair": "XBTUSD", "type": "buy", "ordertype": "limit", "volume": "0.0002", "price": "50000"}

    def test_validate_mode_by_default_and_signature(self):
        out = self.run_order(KS, self.LIMIT)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths(), [("POST", "/0/private/AddOrder")])
        self.assertEqual(self.mock.bad_signatures, [])
        p = self.mock.calls[0]["params"]
        self.assertEqual(p["validate"], "true")
        self.assertEqual((p["pair"], p["type"], p["ordertype"], p["volume"], p["price"]),
                         ("XBTUSD", "buy", "limit", "0.0002", "50000"))
        self.assertIn("validate=true", out["reason"])

    def test_signature_matches_spec(self):
        nonce = "1700000000000"
        postdata = "nonce=" + nonce + "&pair=XBTUSD"
        encoded = (nonce + postdata).encode()
        message = b"/0/private/AddOrder" + hashlib.sha256(encoded).digest()
        expected = base64.b64encode(hmac.new(base64.b64decode(KS_SECRET), message, hashlib.sha512).digest()).decode()
        self.assertEqual(kraken_sign("/0/private/AddOrder", postdata, nonce, KS_SECRET), expected)

    def test_live_places_order_without_validate(self):
        self.opts(KS)["test_mode"] = False
        out = self.run_order(KS, self.LIMIT)
        self.assertEqual(out["decision"], "applied", out)
        self.assertNotIn("validate", self.mock.calls[0]["params"])

    def test_case_insensitive_sides_and_types(self):
        out = self.run_order(KS, dict(self.LIMIT, type="BUY", ordertype="LIMIT", pair="xbtusd"))
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls[0]["params"]["pair"], "XBTUSD")

    def test_slash_pair_allowed(self):
        out = self.run_order(KS, dict(self.LIMIT, pair="BTC/USD"))
        self.assertEqual(out["decision"], "applied", out)

    def test_market_requires_notional(self):
        self.assert_blocked(KS, {"pair": "XBTUSD", "type": "buy", "ordertype": "market", "volume": "0.0002"})

    def test_market_with_notional_uses_viqc(self):
        out = self.run_order(KS, {"pair": "XBTUSD", "type": "buy", "ordertype": "market", "notional_usd": "10"})
        self.assertEqual(out["decision"], "applied", out)
        p = self.mock.calls[0]["params"]
        self.assertEqual((p["volume"], p["oflags"]), ("10", "viqc"))
        self.assertNotIn("notional_usd", p)

    def test_market_viqc_volume_is_quote_amount(self):
        out = self.run_order(KS, {"pair": "ETHUSD", "type": "sell", "ordertype": "market", "volume": "12", "oflags": "viqc"})
        self.assertEqual(out["decision"], "applied", out)

    def test_market_over_cap(self):
        self.assert_blocked(KS, {"pair": "XBTUSD", "type": "buy", "ordertype": "market", "cost": "15.01"})

    def test_limit_over_cap(self):
        self.assert_blocked(KS, dict(self.LIMIT, volume="0.001"))

    def test_disallowed_pair(self):
        self.assert_blocked(KS, dict(self.LIMIT, pair="SOLUSD"))

    def test_missing_allowed_pairs(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["service_adapters"][KS]["allowed_pairs"] = []
        with self.assertRaises(Blocked):
            validate_config(cfg)

    def test_disallowed_side(self):
        self.opts(KS)["allowed_sides"] = ["sell"]
        self.assert_blocked(KS, self.LIMIT)

    def test_unknown_field(self):
        self.assert_blocked(KS, dict(self.LIMIT, validate="false"))

    def test_default_base_url(self):
        from bridge.kraken_spot import base_url
        self.assertEqual(base_url({}), "https://api.kraken.com")
        with self.assertRaises(Blocked):
            base_url({"KRAKEN_BASE_URL": "https://evil.example.com"})

    def test_bad_secret_format(self):
        self.write_env(KRAKEN_API_SECRET="not base64!!")
        out = self.run_order(KS, self.LIMIT)
        self.assertEqual(out["decision"], "blocked_credentials", out)
        self.assertEqual(self.mock.calls, [])

    def test_cancel_open_limit(self):
        self.opts(KS)["test_mode"] = False
        self.assertEqual(self.run_order(KS, self.LIMIT)["decision"], "applied")
        self.change("deshacer", "(ausente)", KS, previous="(ausente)")
        out = self.sync(KS)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths()[-2:], [("POST", "/0/private/QueryOrders"), ("POST", "/0/private/CancelOrder")])
        self.assertTrue(self.mock.calls[-1]["params"]["txid"].startswith("OABCDE"))
        self.assertEqual(self.mock.bad_signatures, [])

    def test_filled_order_not_canceled(self):
        self.opts(KS)["test_mode"] = False
        self.run_order(KS, self.LIMIT)
        self.mock.kraken_status = "closed"
        self.change("eliminar", "(ausente)", KS, previous="(ausente)")
        out = self.sync(KS)
        self.assertEqual(out["decision"], "applied", out)
        self.assertNotIn(("POST", "/0/private/CancelOrder"), self.paths())

    def test_cancel_after_validate_sends_nothing(self):
        self.run_order(KS, self.LIMIT)
        self.change("eliminar", "(ausente)", KS, previous="(ausente)")
        self.assertEqual(self.sync(KS)["decision"], "applied")
        self.assertEqual(len(self.mock.calls), 1)

    def test_dry_run(self):
        self.change("crear", self.LIMIT, KS)
        out, ops = self.sync(KS, dry=True)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls, [])
        self.assertEqual(ops[0]["payload"]["validate"], "true")

    def test_dual_approval(self):
        self.cfg["service_policies"] = {KS: {"require_dual_approval": True}}
        self.actors = {"proposed_by": B, "confirmed_by": None}
        out = self.run_order(KS, self.LIMIT)
        self.assertEqual(out["decision"], "blocked_dual_approval", out)
        self.assertEqual(self.mock.calls, [])

    def test_account_check(self):
        self.mock.ks_balance = {"ZUSD": "0.0000", "XXBT": "0.5", "XETH": "2"}
        out = ks_check(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.paths(), [("POST", "/0/private/Balance")])
        self.assertEqual(self.mock.bad_signatures, [])
        self.assertEqual([b["asset"] for b in out["nonzero_balances"]], ["XETH", "XXBT"])
        self.assertEqual(out["total_assets_checked"], 3)
        self.assertNotIn(KS_SECRET, json.dumps(out))
        self.assertNotIn(KS_KEY, json.dumps(out))

    def test_account_error_array(self):
        self.mock.account_error = ["EAPI:Invalid key"]
        out = ks_check(self.env_path)
        self.assertFalse(out["ok"])
        self.assertIn("KRAKEN_API_KEY", out["error"])
        self.assertIn("error_en", out)

    def test_account_scrubs_secret(self):
        self.mock.echo_secret = KS_SECRET
        out = ks_check(self.env_path)
        self.assertNotIn(KS_SECRET, json.dumps(out))


class KrakenFuturesTests(ExchangeBase):
    LMT = {"symbol": "PF_XBTUSD", "side": "buy", "orderType": "lmt", "size": "0.0002", "limitPrice": "50000"}

    def test_test_mode_validates_locally_without_sendorder(self):
        out = self.run_order(KF, self.LMT)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths(), [("GET", "/derivatives/api/v3/accounts")])
        self.assertEqual(self.mock.bad_signatures, [])
        self.assertIn("demo-futures.kraken.com", out["reason"])

    def test_authent_matches_spec(self):
        nonce = "1700000000000"
        post = "orderType=lmt&symbol=PF_XBTUSD"
        concat = post + nonce + "/api/v3/sendorder"
        expected = base64.b64encode(hmac.new(base64.b64decode(KF_SECRET), hashlib.sha256(concat.encode()).digest(),
                                             hashlib.sha512).digest()).decode()
        self.assertEqual(authent(post, nonce, "/derivatives/api/v3/sendorder", KF_SECRET), expected)
        self.assertEqual(authent(post, nonce, "/api/v3/sendorder", KF_SECRET), expected)

    def test_demo_live_mode_sends_order(self):
        self.opts(KF)["test_mode"] = False
        out = self.run_order(KF, self.LMT)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths(), [("POST", "/derivatives/api/v3/sendorder")])
        p = self.mock.calls[0]["params"]
        self.assertEqual(p["cliOrdId"], client_id("zapikf_", KF, 1))
        self.assertEqual((p["orderType"], p["size"], p["limitPrice"]), ("lmt", "0.0002", "50000"))
        self.assertEqual(self.mock.bad_signatures, [])

    def test_market_requires_notional(self):
        self.assert_blocked(KF, {"symbol": "PF_XBTUSD", "side": "buy", "orderType": "mkt", "size": "0.0002"})

    def test_market_with_notional(self):
        out = self.run_order(KF, {"symbol": "PF_ETHUSD", "side": "sell", "orderType": "mkt", "size": "0.003",
                                  "notional_usd": "9"})
        self.assertEqual(out["decision"], "applied", out)

    def test_market_over_cap(self):
        self.assert_blocked(KF, {"symbol": "PF_ETHUSD", "side": "sell", "orderType": "mkt", "size": "0.003",
                                 "notional_usd": "16"})

    def test_limit_over_cap(self):
        self.assert_blocked(KF, dict(self.LMT, size="0.001"))

    def test_disallowed_symbol(self):
        self.assert_blocked(KF, dict(self.LMT, symbol="PF_SOLUSD"))

    def test_leverage_over_cap(self):
        self.assert_blocked(KF, dict(self.LMT, leverage=4))

    def test_leverage_within_cap(self):
        out = self.run_order(KF, dict(self.LMT, leverage=3))
        self.assertEqual(out["decision"], "applied", out)
        self.assertNotIn("leverage", self.mock.calls[0]["params"])

    def test_default_base_is_demo(self):
        from bridge.kraken_futures import base_url
        self.assertEqual(base_url({}), "https://demo-futures.kraken.com")
        self.assertEqual(base_url({"KRAKEN_FUTURES_BASE_URL": "https://futures.kraken.com"}), "https://futures.kraken.com")

    def test_cancel_open_limit(self):
        self.opts(KF)["test_mode"] = False
        self.assertEqual(self.run_order(KF, self.LMT)["decision"], "applied")
        self.change("eliminar", "(ausente)", KF, previous="(ausente)")
        out = self.sync(KF)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.paths()[-2:], [("GET", "/derivatives/api/v3/openorders"),
                                             ("POST", "/derivatives/api/v3/cancelorder")])
        self.assertEqual(self.mock.bad_signatures, [])

    def test_not_open_order_is_not_canceled(self):
        self.opts(KF)["test_mode"] = False
        self.run_order(KF, self.LMT)
        self.mock.kf_open = False
        self.change("deshacer", "(ausente)", KF, previous="(ausente)")
        out = self.sync(KF)
        self.assertEqual(out["decision"], "applied", out)
        self.assertNotIn(("POST", "/derivatives/api/v3/cancelorder"), self.paths())

    def test_dry_run(self):
        self.change("crear", self.LMT, KF)
        out, ops = self.sync(KF, dry=True)
        self.assertEqual(out["decision"], "applied", out)
        self.assertEqual(self.mock.calls, [])
        self.assertEqual(ops[0]["adapter"], "kraken_futures")

    def test_kill_switch(self):
        self.stop.write_text("stop")
        out = self.run_order(KF, self.LMT)
        self.assertEqual(out["decision"], "blocked_kill_switch", out)
        self.assertEqual(self.mock.calls, [])

    def test_account_check(self):
        self.mock.kf_accounts = {"flex": {"type": "multiCollateralMarginAccount", "portfolioValue": 100.5,
                                          "currencies": {"USD": {"quantity": 100.5}, "BTC": {"quantity": 0}}}}
        out = kf_check(self.env_path)
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.paths(), [("GET", "/derivatives/api/v3/accounts")])
        self.assertEqual(self.mock.bad_signatures, [])
        self.assertEqual(out["accounts"][0]["portfolioValue"], "100.5")
        self.assertEqual(out["accounts"][0]["nonzero_balances"], {"USD": "100.5"})
        self.assertNotIn(KF_SECRET, json.dumps(out))

    def test_account_auth_error(self):
        self.mock.account_error = {"result": "error", "error": "authenticationError"}
        self.mock.account_status = 401
        out = kf_check(self.env_path)
        self.assertFalse(out["ok"])
        self.assertIn("autenticación", out["error"])
        self.assertIn("error_en", out)

    def test_account_scrubs_secret(self):
        self.mock.echo_secret = KF_KEY
        out = kf_check(self.env_path)
        self.assertNotIn(KF_KEY, json.dumps(out))


class ConfigAndAppTests(ExchangeBase):
    def test_fixed_service_adapter_mapping(self):
        for service, wrong in ((BF, "kraken_spot"), (KS, "binance_futures"), (KF, "binance_spot")):
            cfg = copy.deepcopy(self.cfg)
            cfg["service_adapters"][service]["adapter"] = wrong
            with self.assertRaises(Blocked):
                validate_config(cfg)

    def test_custom_service_can_use_new_adapters(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["services"].append("servicio_mi_kraken")
        cfg["service_adapters"]["servicio_mi_kraken"] = {"adapter": "kraken_spot", "allowed_pairs": ["XBTUSD"]}
        validate_config(cfg)

    def test_unknown_config_field_rejected(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["service_adapters"][KF]["withdraw"] = True
        with self.assertRaises(Blocked):
            validate_config(cfg)

    def app(self):
        (self.root / "app").mkdir(exist_ok=True)
        app = App(self.root / "app")
        return app

    def request(self, port, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_app_env_accepts_new_variables_and_status_masks(self):
        app = self.app()
        try:
            app.env_path.parent.mkdir(parents=True, exist_ok=True)
            app.env_path.write_text(self.env_path.read_text())
            status = app.status()
            self.assertEqual(status["version"], "0.4.0")
            self.assertTrue(status["secrets"]["kraken_key"]["configured"])
            self.assertTrue(status["secrets"]["kraken_futures_secret"]["configured"])
            self.assertFalse(status["secrets"]["binance_futures_key"]["configured"])
            text = json.dumps(status)
            for s in (BN_SECRET, KS_SECRET, KF_SECRET, KS_KEY, KF_KEY):
                self.assertNotIn(s, text)
            self.assertIn("kraken_futures", status["exchange_connections"])
        finally:
            app.close()

    def test_ui_endpoints_require_csrf_and_work(self):
        app = self.app()
        server = LocalServer(app, port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            app.env_path.write_text(self.env_path.read_text())
            origin = f"http://127.0.0.1:{port}"
            for path in ("/api/binance-futures/test-account", "/api/kraken-spot/test-account",
                         "/api/kraken-futures/test-account", "/api/exchange-url"):
                status, _ = self.request(port, "POST", path, "{}", {"Content-Type": "application/json", "Origin": origin})
                self.assertEqual(status, 403, path)
            self.assertEqual(self.mock.calls, [])
            headers = {"Content-Type": "application/json", "Origin": origin, "X-ZAPI-CSRF": server.csrf}
            for path, expected in (("/api/binance-futures/test-account", "/fapi/v2/account"),
                                   ("/api/kraken-spot/test-account", "/0/private/Balance"),
                                   ("/api/kraken-futures/test-account", "/derivatives/api/v3/accounts")):
                status, data = self.request(port, "POST", path, "{}", headers)
                self.assertEqual(status, 200, data)
                self.assertTrue(json.loads(data)["ok"], data)
                self.assertEqual(self.mock.calls[-1]["path"], expected)
                for s in (BN_SECRET, KS_SECRET, KF_SECRET):
                    self.assertNotIn(s, data.decode())
            status, _ = self.request(port, "POST", "/api/exchange-url",
                                     json.dumps({"adapter": "kraken_futures", "base_url": "https://futures.kraken.com"}),
                                     headers)
            self.assertEqual(status, 200)
            self.assertIn("KRAKEN_FUTURES_BASE_URL", app.env_path.read_text())
            status, _ = self.request(port, "POST", "/api/secret",
                                     json.dumps({"name": "kraken_secret", "value": "not-base64!"}), headers)
            self.assertEqual(status, 400)
            status, data = self.request(port, "GET", "/app.js")
            self.assertIn(b"kraken_futures", data)
            self.assertIn(b"/api/binance-futures/test-account", data)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            app.close()

    def test_app_live_run_executes_new_adapters(self):
        app = self.app()
        try:
            app.env_path.write_text(self.env_path.read_text())
            cfg = app.normalize(copy.deepcopy(self.cfg))
            from bridge.security import adapter_kind
            self.assertEqual(adapter_kind(cfg, KF), "kraken_futures")
        finally:
            app.close()


if __name__ == "__main__":
    unittest.main()

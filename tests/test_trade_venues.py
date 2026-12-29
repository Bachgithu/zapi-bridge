"""Request builders and live venue clients against scripted HTTP (no network)."""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from bridge import trade_venues as V
from bridge.binance import BinanceAdapter
from bridge.exchanges import adapter_class
from bridge.ledger import Ledger
from bridge.security import Blocked, validate_config
from bridge.trade_engine import TradeEngine
from bridge.trade_spec import normalize
from bridge.transport import TransportError

SEC = base64.b64encode(b"fake-secret-bytes-for-tests-0123456789").decode()
BIN_INFO = {"symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "ocoAllowed": True, "allowTrailingStop": True,
            "orderTypes": ["LIMIT", "STOP_LOSS"], "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001"},
                {"filterType": "PRICE_FILTER", "tickSize": "0.1"}, {"filterType": "MIN_NOTIONAL", "notional": "5"},
                {"filterType": "TRAILING_DELTA", "minTrailingBelowDelta": 10, "maxTrailingBelowDelta": 2000}]}
OPEN = normalize({"symbol": "BTCUSDT", "side": "BUY", "risk_pct": 1, "stop_loss": 49000, "take_profits": [52000]})
LEG = {"symbol": "BTCUSDT", "side": "SELL", "qty": "0.1", "cid": "z_" + "a" * 30, "reduce_only": True, "trigger": "mark"}


def build(venue, kind, test=False, **kw):
    return V.BUILDERS[venue]({**LEG, "kind": kind, **kw}, test)


class BuilderTests(unittest.TestCase):
    def test_binance_futures(self):
        _, path, p = build("binance_futures", "stop", stop="90")
        self.assertEqual(path, "/fapi/v1/algoOrder")
        self.assertEqual((p["type"], p["triggerPrice"], p["workingType"], p["reduceOnly"]),
                         ("STOP_MARKET", "90", "MARK_PRICE", "true"))
        self.assertEqual(build("binance_futures", "take_profit", stop="1", trigger="last")[2]["workingType"], "CONTRACT_PRICE")
        p = build("binance_futures", "stop", stop="90", close_position=True)[2]
        self.assertNotIn("quantity", p)
        self.assertEqual(build("binance_futures", "trailing", callback="1", activation="5")[2]["activatePrice"], "5")
        _, path, p = build("binance_futures", "stop", True, stop="90")
        self.assertEqual((path, p["stopPrice"]), ("/fapi/v1/order/test", "90"))
        self.assertEqual(build("binance_futures", "limit", price="1", post_only=True)[2]["timeInForce"], "GTX")
        self.assertEqual(V.build_margin("binance_futures", "X", "cross", 4)[0][2]["marginType"], "CROSSED")

    def test_binance_spot(self):
        _, path, p = build("binance_spot", "oco", stop="90", tp="110", stop_limit="89")
        self.assertEqual((path, p["belowType"], p["belowPrice"]), ("/api/v3/orderList/oco", "STOP_LOSS_LIMIT", "89"))
        self.assertEqual(build("binance_spot", "oco", callback="1.5", tp="110")[2]["belowTrailingDelta"], "150")
        self.assertEqual(build("binance_spot", "limit", price="1", post_only=True)[2]["type"], "LIMIT_MAKER")
        self.assertEqual({r[1] for r in V.test_requests("binance_spot", {**LEG, "kind": "oco", "stop": "9", "tp": "11"})},
                         {"/api/v3/order/test"})

    def test_kraken(self):
        self.assertEqual(build("kraken_futures", "take_profit", stop="9", trigger="index")[2],
                         {"symbol": "BTCUSDT", "side": "sell", "size": "0.1", "orderType": "take_profit", "stopPrice": "9",
                          "triggerSignal": "index", "reduceOnly": "true", "cliOrdId": LEG["cid"]})
        self.assertEqual([build("kraken_futures", "limit", price="1", **k)[2]["orderType"]
                          for k in ({"tif": "FOK"}, {"post_only": True})], ["fok", "post"])
        self.assertEqual(build("kraken_futures", "trailing", callback="2")[2]["trailingStopMaxDeviation"], "2")
        g = build("kraken_spot", "oco", callback="2", tp="11", trigger="last")[2]
        self.assertEqual((g["group_type"], g["orders"][1]["price"]), ("oco", "+2%"))
        for _, _, p in V.test_requests("kraken_spot", {**LEG, "kind": "oco", "stop": "9", "tp": "11"}):
            self.assertEqual(p["validate"], "true")


class Fake:
    def __init__(self):
        self.calls, self.pos, self.orders, self.override = [], "0", {}, {}

    def __call__(self, method, url, headers, data, proxies):
        u = urlsplit(url)
        body = data.decode() if data else u.query
        p = json.loads(body) if body.startswith("{") else dict(parse_qsl(body))
        path = u.path
        self.calls.append((method, path, p))
        if (method, path) in self.override:
            st, r = self.override[(method, path)]
            return (st, r, None) if st is not None and st < 400 else (st, None, r)  # same shape as http_request
        return 200, self.route(method, path, p), None

    def route(self, m, path, p):
        name = path.rsplit("/", 1)[1]
        if name == "exchangeInfo":
            return {"symbols": [BIN_INFO]}
        if path == "/fapi/v1/premiumIndex":
            return {"markPrice": "50000"}
        if path == "/api/v3/ticker/price":
            return {"price": "50000"}
        if name == "dual":
            return {"dualSidePosition": False}
        if path.endswith("/test"):
            return {}
        if path == "/fapi/v2/account":
            return {"totalMarginBalance": "5000", "positions": [{"symbol": "BTCUSDT", "positionAmt": self.pos}]}
        if path == "/api/v3/account":
            return {"balances": [{"asset": "USDT", "free": "5000"}, {"asset": "BTC", "free": self.pos}]}
        if name == "leverage":
            return {"leverage": int(p["leverage"])}
        if name == "marginType":
            return {"code": -4046, "msg": "No need to change margin type."}
        if name == "oco":
            for k in ("aboveClientOrderId", "belowClientOrderId"):
                self.orders[p[k]] = {"status": "NEW", "executedQty": "0", "clientOrderId": p[k]}
            return {"listClientOrderId": p["listClientOrderId"], "orderListId": 7}
        if name == "orderList":
            for o in self.orders.values():
                if o["status"] == "NEW":
                    o["status"] = "CANCELED"
            return {}
        if name == "algoOrder":
            cid = p["clientAlgoId"]
            if m == "POST":
                self.orders[cid] = {"clientAlgoId": cid, "algoId": len(self.orders) + 1, "algoStatus": "NEW"}
            if m == "DELETE":
                self.orders[cid]["algoStatus"] = "CANCELED"
            return self.orders[cid]
        if name == "order" and m == "POST":
            q = p["quantity"]
            self.pos = q if p["side"] == "BUY" else "0"
            r = {"clientOrderId": p["newClientOrderId"], "orderId": 1, "status": "FILLED", "executedQty": q,
                 "cummulativeQuoteQty": str(float(q) * 50000), "fills": []}
            self.orders[p["newClientOrderId"]] = r
            return r
        if name == "order":
            return self.orders[p["origClientOrderId"]]
        return self.kraken(name, p)

    def kraken(self, name, p):
        ok = lambda r: {"error": [], "result": r}
        if name == "AssetPairs":
            return ok({"XXBTZUSD": {"wsname": "XBT/USD", "lot_decimals": 8, "pair_decimals": 1, "tick_size": "0.1",
                                    "ordermin": "0.0001", "costmin": "0.5", "base": "XXBT", "quote": "ZUSD"}})
        if name == "Ticker":
            return ok({"XXBTZUSD": {"c": ["50000", "1"]}})
        if name == "BalanceEx":
            return ok({"ZUSD": {"balance": "5000", "hold_trade": "0"}, "XXBT": {"balance": self.pos, "hold_trade": "0"}})
        if name == "AddOrder":
            if p.get("validate"):
                return ok({"descr": {}})
            self.pos = p["volume"] if p["type"] == "buy" else "0"
            xid = f"O{len(self.orders)}"
            self.orders[xid] = {"status": "closed", "vol_exec": p["volume"], "cost": str(float(p["volume"]) * 50000)}
            return ok({"txid": [xid]})
        if name == "AddGroup":
            for i, o in enumerate(p["orders"]):
                self.orders[f"G{i}"] = {"status": "open", "vol_exec": "0", "cl_ord_id": o["cl_ord_id"]}
            return ok({"group_id": "GRP", "order_ids": ["G0", "G1"]})
        if name == "CancelGroup":
            for i in ("G0", "G1"):
                self.orders[i]["status"] = "canceled"
            return ok({"order_ids": ["G0", "G1"]})
        if name == "QueryOrders":
            return ok({x: self.orders[x] for x in p["txid"].split(",")})
        ok = lambda **r: {"result": "success", **r}
        if name == "instruments":
            return ok(instruments=[{"symbol": "PF_XBTUSD", "type": "flexible_futures", "contractSize": 1,
                                    "contractValueTradePrecision": 4, "tickSize": 1, "tradeable": True}])
        if name == "PF_XBTUSD":
            return ok(ticker={"markPrice": 50000})
        if name == "accounts":
            return ok(accounts={"flex": {"portfolioValue": 5000}})
        if name == "openpositions":
            return ok(openPositions=[{"symbol": "PF_XBTUSD", "side": "long", "size": float(self.pos)}] if self.pos != "0" else [])
        if name == "leveragepreferences":
            return ok()
        if name == "sendorder":
            cid, evs = p["cliOrdId"], []
            if p["orderType"] == "mkt":
                self.pos = p["size"] if p["side"] == "buy" else "0"
                evs = [{"type": "EXECUTION", "amount": float(p["size"]), "price": 50000}]
            else:
                self.orders[cid] = {"cliOrdId": cid, "order_id": cid, "filledSize": 0}
            return ok(sendStatus={"status": "placed", "order_id": cid, "orderEvents": evs})
        if name == "openorders":
            return ok(openOrders=list(self.orders.values()))
        if name == "fills":
            return ok(fills=[])
        if name == "cancelorder":
            self.orders.pop(p["cliOrdId"], None)
            return ok(cancelStatus={"status": "cancelled"})
        if name == "triggers":
            return {"elements": []}
        raise AssertionError(name)

    def paths(self):
        return [f"{m} {p}" for m, p, _ in self.calls]


SYM = {"binance_futures": "BTCUSDT", "binance_spot": "BTCUSDT", "kraken_spot": "XBTUSD", "kraken_futures": "PF_XBTUSD"}


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = self.root / ".env"
        self.env.write_text("".join(f"{k}_API_{n}=v\n".replace("v", "K" * 30 if n == "KEY" else SEC)
                                    for k in ("BINANCE", "KRAKEN", "KRAKEN_FUTURES") for n in ("KEY", "SECRET")))
        os.chmod(self.env, 0o600)

    def venue(self, kind, test=False, live=True):
        k = kind.startswith("kraken")
        a = {"adapter": kind, ("allowed_pairs" if kind == "kraken_spot" else "allowed_symbols"): [SYM[kind]],
             ("max_notional_usd" if k else "max_notional_usdt"): 10000, "test_mode": test}
        cfg = validate_config({"packaged": True, "agent_id": "ag_" + "1" * 16, "organization_id": "org_" + "1" * 14,
                               "place_id": "pl_" + "1" * 14, "tool_id": "ht_" + "1" * 14, "tool_version": 1,
                               "definition_hash": "a" * 64, "services": ["servicio_x"], "service_adapters": {"servicio_x": a}})
        cls = BinanceAdapter if kind == "binance_spot" else adapter_class(kind)
        ledger = Ledger(self.root / kind / str(test), "live", cfg)
        self.addCleanup(ledger.db.close)
        v = V.venue_for(cls(cfg, "servicio_x", env_path=self.env, env={"BRIDGE_ENABLED": "true"}, live=live, ledger=ledger))
        self.http = Fake()
        v.http, v.sleep = self.http, lambda s: None
        return v, TradeEngine(ledger, v, "s", "a", "servicio_x")

    def flow(self, kind, test=False):
        v, e = self.venue(kind, test)
        r = e.execute("t1", {**OPEN, "symbol": SYM[kind]})
        self.assertEqual((r["decision"], len(r["orders"])), ("applied", 2 if kind.endswith("futures") else 1), r)
        self.assertEqual(e.monitor(), [])
        r = e.execute("t2", {"action": "close", "ref": "t1", "close_pct": "100"})
        self.assertEqual(r["trade_status"], "closed", r)
        self.assertEqual(float(self.http.pos), 0)
        return self.http.paths()

    def test_live_flows(self):
        want = {"binance_futures": "DELETE /fapi/v1/algoOrder", "binance_spot": "DELETE /api/v3/orderList",
                "kraken_spot": "POST /0/private/CancelGroup", "kraken_futures": "PUT /derivatives/api/v3/leveragepreferences"}
        for kind, w in want.items():
            self.assertIn(w, self.flow(kind))

    def test_test_mode_never_writes(self):
        for kind, cls in V.VENUES.items():
            if kind not in SYM:
                continue  # covered in test_more_exchanges.py
            paths = self.flow(kind, True)
            self.assertFalse({f"{m} {p}" for m, p in cls.writes} - {"POST /0/private/AddOrder"} & set(paths), kind)
            for _, p, q in self.http.calls:
                if p.endswith("AddOrder"):
                    self.assertEqual(q["validate"], "true")

    def test_guards(self):
        v, _ = self.venue("binance_futures", test=True)
        with self.assertRaises(Blocked):
            v.call("POST", "/fapi/v1/algoOrder", {})
        v, _ = self.venue("binance_futures", live=False)
        with self.assertRaises(Blocked):
            v.equity("BTCUSDT")
        v, _ = self.venue("kraken_futures")
        with self.assertRaises(Blocked):
            v.call("POST", "/derivatives/api/v3/withdrawal", {})

    def test_error_mapping(self):
        v, e = self.venue("binance_futures")
        self.http.override[("POST", "/fapi/v1/algoOrder")] = (400, {"code": -2021, "msg": "would trigger"})
        self.assertEqual(e.execute("t1", OPEN)["decision"], "blocked_protection_failed")
        self.http.override[("POST", "/fapi/v1/order")] = (503, {"msg": "x"})
        self.assertEqual(e.execute("t2", OPEN)["decision"], "blocked_uncertain")
        self.http.override[("GET", "/fapi/v1/order")] = (400, {"code": -2013, "msg": "Order does not exist."})
        self.assertEqual(v.status({"kind": "market", "symbol": "BTCUSDT", "cid": "c"})["state"], "missing")
        self.http.override[("GET", "/fapi/v2/account")] = (None, None)
        with self.assertRaises(TransportError):
            v.equity("BTCUSDT")

    def test_kraken_trigger_history(self):
        v, _ = self.venue("kraken_futures")
        self.http.override[("GET", v.TRIGGERS)] = (200, {"elements": [{"event": {"OrderTriggerActivated": {"order": {"clientId": "c"}}}}]})
        self.assertEqual(v.status({"kind": "take_profit", "cid": "c", "xid": "x", "qty": "1", "stop": "9"})["state"], "filled")
        self.http.override[("POST", "/derivatives/api/v3/sendorder")] = (200, {"result": "success", "sendStatus": {"status": "insufficientAvailableFunds"}})
        with self.assertRaises(V.Rejected):
            v.place({**LEG, "kind": "stop", "stop": "9"})

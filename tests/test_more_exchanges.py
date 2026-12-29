"""Bybit, KuCoin and Coinbase: signing, builders, managed trades, feeds and check-keys (no network)."""
import base64
import contextlib
import copy
import hashlib
import hmac
import io
import json
import os
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from test_leader_copy import Case, FakeWS, lead_cfg
from test_managed_trades import OWNER, STRAT, Source, cfg, code, copy_cfg

from bridge import check_keys as CK
from bridge import es256
from bridge import testnet as TN
from bridge import trade_spec as T
from bridge import trade_venues as V
from bridge import watch_feeds as F
from bridge import xapi as X
from bridge import xfeeds as XF
from bridge.app import App
from bridge.copy_trade import FollowerCopyRunner
from bridge.exchanges import adapter_class, read_env_file
from bridge.leader import LeaderHub
from bridge.leader_watch import LeaderWatcher
from bridge.ledger import Ledger
from bridge.security import Blocked, validate_config
from bridge.trade_sim import SimTradeAdapter
from bridge.transport import TransportError

PUB = json.loads((Path(__file__).parent / "fixtures" / "more_exchanges_public.json").read_text())
# RFC 6979 A.2.5 test key (public).
EC = 0xC9AFA9D845BA75166B5C215767B1D6934E50C3DB36E89B127B8A622B120F6721
PEM = es256.to_pem(EC)
KEY, SEC, PHRASE = "testkey0123456789", "testsecret0123456789abcdef", "test-phrase-99"
CBKEY = "organizations/org-test/apiKeys/key-test"
ENV = {"BYBIT_API_KEY": KEY, "BYBIT_API_SECRET": SEC, "KUCOIN_API_KEY": KEY, "KUCOIN_API_SECRET": SEC,
       "KUCOIN_API_PASSPHRASE": PHRASE, "COINBASE_API_KEY": CBKEY, "COINBASE_API_SECRET": PEM.replace("\n", "\\n")}
CB = "/api/v3/brokerage"
FUT = "servicio_x"
KINDS = tuple(X.KINDS)
LEG = {"symbol": "BTCUSDT", "side": "SELL", "qty": "0.1", "cid": "z_" + "a" * 30, "reduce_only": True, "trigger": "mark"}


def sym(kind):
    return "BTCUSD" if kind == "coinbase_spot" else "BTCUSDT"


def fut(kind):
    return kind.endswith("futures")


def ev(kind, **kw):
    e = {"symbol": sym(kind), "side": "BUY", "risk_pct": 1, "stop_loss": 49000, **kw}
    return T.normalize({k: v for k, v in e.items() if v is not None})


def build(venue, kind, test=False, **kw):
    return V.BUILDERS[venue]({**LEG, "kind": kind, **kw}, test)


def unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


from bridge import exchanges as EX


def setUpModule():
    """These tests exercise the Bybit, KuCoin and Coinbase code, which ships disabled in v0.5.0.
    Enable it here the way a maintainer would (UNVERIFIED_ADAPTERS); tests/test_disabled_exchanges.py
    checks the shipped, disabled behaviour."""
    global _saved_unverified
    _saved_unverified = EX.UNVERIFIED_ADAPTERS
    EX.UNVERIFIED_ADAPTERS = ()


def tearDownModule():
    EX.UNVERIFIED_ADAPTERS = _saved_unverified


class SignatureTests(unittest.TestCase):
    def test_kucoin_official_vector(self):
        sec = "f03a5284-5c39-4aaa-9b20-dea10bdcf8e3"
        url, h, body, _ = X.build_request("kucoin_spot", "https://api.kucoin.com", ("k", sec, "pass"), "POST",
                                          "/api/v1/deposit-addresses", {"currency": "BTC"}, 1547015186.5325)
        self.assertEqual((h["KC-API-SIGN"], body, h["KC-API-KEY-VERSION"]),
                         ("7QP/oM0ykidMdrfNEUmng8eZjg/ZvPafjIqmxiVfYu4=", b'{"currency":"BTC"}', "3"))
        mac = lambda m: base64.b64encode(hmac.new(sec.encode(), m, hashlib.sha256).digest()).decode()
        self.assertEqual(h["KC-API-PASSPHRASE"], mac(b"pass"))
        _, h, body, _ = X.build_request("kucoin_futures", "https://x", ("k", sec, "pass"), "GET", "/api/v1/a",
                                        {"currency": "XBT"}, 1, {"KUCOIN_API_KEY_VERSION": "2"})
        self.assertEqual((h["KC-API-SIGN"], body, h["KC-API-KEY-VERSION"]), (mac(b"1000GET/api/v1/a?currency=XBT"), None, "2"))
        self.assertEqual(code(X.build_request, "kucoin_spot", "https://x", ("k", sec, "p"), "GET", "/", {}, 1,
                              {"KUCOIN_API_KEY_VERSION": "1"}), "blocked_credentials")

    def test_bybit_official_prehash(self):
        url, h, _, _ = X.build_request("bybit_futures", "https://api.bybit.com", ("XXXXXXXXXX", "s"), "GET", "/v5/order/realtime",
                                       {"category": "option", "symbol": "BTC-29JUL22-25000-C"}, 1658384314.7915)
        want = "1658384314791XXXXXXXXXX5000category=option&symbol=BTC-29JUL22-25000-C"
        self.assertEqual(h["X-BAPI-SIGN"], hmac.new(b"s", want.encode(), hashlib.sha256).hexdigest())
        self.assertEqual(h["X-BAPI-RECV-WINDOW"], "5000")

    def test_es256_rfc6979(self):
        self.assertEqual(es256.sign(EC, b"sample").hex().upper(),
                         "EFD48B2AACB6A8FD1140DD9CD45E81D69D2C877B56AAF991C34D0EA84EAF3716"
                         "F7CB1C942D657C41D436C7A1B6E29F65F3E900DBB9AFF4064DC4AB2F843ACDA8")

    def test_pem_forms(self):
        for form in (PEM, PEM.replace("\n", "\\n"), '"' + PEM.replace("\n", "\\n") + '\\n"', PEM.replace("\n", " ")):
            self.assertEqual(es256.load_key(form), EC)
        self.assertEqual(code(X.credentials, "coinbase_spot", {"COINBASE_API_KEY": "k", "COINBASE_API_SECRET":
                              base64.b64encode(b"e" * 64).decode()}), "blocked_credentials")

    def test_coinbase_jwt(self):
        _, h, _, _ = X.build_request("coinbase_spot", "https://api.coinbase.com", (CBKEY, PEM), "GET", CB + "/accounts",
                                     {"limit": 5}, 1800000000)
        head, claims, sig = h["Authorization"].split()[1].split(".")
        head_d, c = json.loads(unb64(head)), json.loads(unb64(claims))
        self.assertEqual((head_d["alg"], head_d["kid"]), ("ES256", CBKEY))
        self.assertEqual(c, {"sub": CBKEY, "iss": "cdp", "nbf": 1800000000, "exp": 1800000120,
                             "uri": "GET api.coinbase.com/api/v3/brokerage/accounts"})
        self.assertTrue(es256.verify(es256.public_key(EC), (head + "." + claims).encode(), unb64(sig)))

    def test_symbols_hosts_and_fallback(self):
        self.assertEqual(X.native("kucoin_futures", "BTCUSDT"), "XBTUSDTM")
        for k in KINDS:
            self.assertEqual(X.canonical(k, X.native(k, sym(k))), sym(k))
        self.assertIsNone(X.canonical("kucoin_futures", "XBTUSDM"))
        self.assertEqual(code(X.native, "bybit_futures", "BTCUSDC"), "blocked_risk")
        self.assertEqual(X.credentials("kucoin_futures", ENV), (KEY, SEC, PHRASE))
        self.assertEqual(code(X.credentials, "kucoin_futures", ENV, "SUB"), "blocked_credentials")
        t = {"BYBIT_BASE_URL": "https://api-testnet.bybit.com"}
        self.assertEqual(code(X.base_url, "bybit_spot", t), "blocked_testnet")
        self.assertEqual(X.base_url("bybit_spot", t, True), t["BYBIT_BASE_URL"])
        with self.assertRaises(Blocked):
            X.base_url("coinbase_spot", {"COINBASE_BASE_URL": "https://evil.example"})
        self.assertNotIn("coinbase_futures", V.CAPS)

    def test_error_classes(self):
        def go(kind, status, r, m="POST"):
            creds = X.credentials(kind, ENV)
            return X.send(kind, "https://h", creds, m, "/p", {}, 1, lambda *a: (status, r, None) if status and status < 400 else (status, None, r))
        with self.assertRaises(X.ApiError) as e:
            go("bybit_spot", 200, {"retCode": 10003, "retMsg": "bad " + KEY})
        self.assertNotIn(KEY, str(e.exception))
        with self.assertRaises(X.ApiError):
            go("kucoin_spot", 200, {"code": "200004", "msg": "Balance insufficient!"})
        with self.assertRaises(X.ApiError):
            go("coinbase_spot", 401, {})
        for args in (("bybit_spot", 200, {"retCode": 10016}), ("kucoin_spot", 200, {"code": "500000"}),
                     ("coinbase_spot", 503, {}), ("bybit_spot", None, None)):
            with self.assertRaises(TransportError):
                go(*args)


class BuilderTests(unittest.TestCase):
    def test_bybit(self):
        p = build("bybit_futures", "stop", stop="90")[2]
        self.assertEqual((p["triggerDirection"], p["triggerBy"], p["reduceOnly"], p["positionIdx"]), (2, "MarkPrice", True, 0))
        self.assertEqual(build("bybit_futures", "stop", stop="9", side="BUY", trigger="last")[2]["triggerDirection"], 1)
        self.assertEqual(build("bybit_futures", "limit", price="1", post_only=True)[2]["timeInForce"], "PostOnly")
        p = build("bybit_spot", "stop", stop="90")[2]
        self.assertEqual((p["orderFilter"], p["marketUnit"], p["isLeverage"]), ("tpslOrder", "baseCoin", 0))
        self.assertEqual(V.build_margin("bybit_futures", "BTCUSDT", "cross", 4)[0][2], {"setMarginMode": "REGULAR_MARGIN"})

    def test_kucoin(self):
        _, path, p = build("kucoin_spot", "stop", stop="90")
        self.assertEqual((path, p["stop"], p["symbol"]), ("/api/v1/stop-order", "loss", "BTC-USDT"))
        self.assertEqual(build("kucoin_spot", "market", True)[1], "/api/v1/hf/orders/test")
        p = build("kucoin_futures", "stop", stop="90", close_position=True, lots=3)[2]
        self.assertEqual((p["closeOrder"], p["stop"], p["stopPriceType"], "size" in p), (True, "down", "MP", False))
        p = build("kucoin_futures", "market", reduce_only=False, lots=3, leverage=5)[2]
        self.assertEqual((p["size"], p["leverage"], p["marginMode"]), (3, 5, "ISOLATED"))
        self.assertEqual(V.build_margin("kucoin_futures", "BTCUSDT", "cross", 4)[1][2], {"symbol": "XBTUSDTM", "leverage": "4"})

    def test_coinbase(self):
        c = build("coinbase_spot", "oco", stop="90", tp="110")[2]["order_configuration"]
        self.assertEqual(c, {"trigger_bracket_gtc": {"base_size": "0.1", "limit_price": "110", "stop_trigger_price": "90"}})
        c = build("coinbase_spot", "stop", stop="90", stop_limit="89.1")[2]["order_configuration"]["stop_limit_stop_limit_gtc"]
        self.assertEqual((c["limit_price"], c["stop_direction"]), ("89.1", "STOP_DIRECTION_STOP_DOWN"))
        self.assertIn("sor_limit_ioc", build("coinbase_spot", "limit", price="1", tif="IOC")[2]["order_configuration"])
        _, path, p = build("coinbase_spot", "market", True)
        self.assertEqual((path, "client_order_id" in p), (CB + "/orders/preview", False))

    def test_no_trailing(self):
        for k in KINDS:
            self.assertEqual(code(build, k, "trailing", callback="1"), "blocked_unsupported")


class Fake:
    """Stateful stand-in for the three exchanges. Market data comes from recorded public responses."""

    def __init__(self, kind):
        self.kind, self.calls, self.pos, self.orders, self.override = kind, [], D(0), {}, {}
        self.mode, self.lev, self.danger, self.refuse_stop, self.refuse_reduce = "REGULAR_MARGIN", "10", False, False, False
        self.kmode = "ISOLATED"
        self.pub = copy.deepcopy(PUB)
        self.pub["by_tick"]["result"]["list"][0].update(lastPrice="50000", markPrice="50000")
        self.pub["ku_tick"]["data"]["price"] = "50000"
        self.pub["kf_mark"]["data"]["value"] = 50000
        self.pub["cb_p"]["price"] = "50000"

    def __call__(self, method, url, headers, data, proxies):
        u = urlsplit(url)
        p = json.loads(data) if data else dict(parse_qsl(u.query))
        self.calls.append((method, u.path, p))
        if (method, u.path) in self.override:
            st, r = self.override[(method, u.path)]
            return (st, r, None) if st < 400 else (st, None, r)
        r = getattr(self, X.family(self.kind))(method, u.path, p, u.hostname)
        return r if isinstance(r, tuple) else (200, r, None)

    def new(self, cid, side, qty, market):
        o = {"id": f"o{len(self.orders) + 1}", "cid": cid, "qty": D(str(qty)), "state": "filled" if market else "open"}
        if market:
            self.pos += o["qty"] if side.upper() == "BUY" else -o["qty"]
        self.orders[o["id"]] = o
        return o

    def find(self, k):
        return self.orders.get(k) or next((o for o in self.orders.values() if o["cid"] == k), None)

    def filled(self, o):
        return o["qty"] if o["state"] == "filled" else D(0)

    def cancel(self, k):
        o = self.find(k)
        if o["state"] == "open":
            o["state"] = "cancelled"

    def bybit(self, m, path, p, host):
        ok = lambda r=None: {"retCode": 0, "retMsg": "OK", "result": r or {}}
        if path == "/v5/market/instruments-info":
            return self.pub["by_spot" if p["category"] == "spot" else "by_lin"]
        if path == "/v5/market/tickers":
            return self.pub["by_tick"]
        if path == "/v5/user/query-api":
            return ok({"readOnly": 0, "uta": 1, "ips": ["*"], "permissions": {
                "Spot": ["SpotTrade"], "ContractTrade": ["Order"], "Wallet": ["Withdraw"] if self.danger else []}})
        if path == "/v5/account/wallet-balance":
            coins = [{"coin": c, "walletBalance": str(v), "equity": str(v), "locked": "0"} for c, v in (("USDT", 5000), ("BTC", self.pos))]
            return ok({"list": [{"coin": coins}]})
        if path == "/v5/account/info":
            return ok({"marginMode": self.mode})
        if path == "/v5/account/set-margin-mode":
            self.mode = p["setMarginMode"]
            return ok({"reasons": []})
        if path == "/v5/position/set-leverage":
            self.lev = p["buyLeverage"]
            return ok()
        if path == "/v5/position/list":
            return ok({"list": [{"symbol": "BTCUSDT", "positionIdx": 0, "size": str(abs(self.pos)),
                                 "side": "Buy" if self.pos > 0 else "Sell" if self.pos else "", "leverage": self.lev}]})
        if path == "/v5/order/create":
            if "triggerPrice" in p and self.refuse_stop:
                return {"retCode": 110092, "retMsg": "expect Rising"}
            o = self.new(p["orderLinkId"], p["side"], p["qty"], p["orderType"] == "Market" and "triggerPrice" not in p)
            return ok({"orderId": o["id"], "orderLinkId": o["cid"]})
        if path == "/v5/order/cancel":
            self.cancel(p["orderLinkId"])
            return ok()
        if path in ("/v5/order/realtime", "/v5/order/history"):
            o = self.find(p.get("orderLinkId"))
            if not o:
                return ok({"list": []})
            return ok({"list": [{"orderId": o["id"], "orderLinkId": o["cid"], "cumExecQty": str(self.filled(o)),
                                 "avgPrice": "50000" if self.filled(o) else "",
                                 "orderStatus": {"open": "New", "filled": "Filled", "cancelled": "Cancelled"}[o["state"]]}]})
        raise AssertionError(path)

    def kucoin(self, m, path, p, host):
        ok = lambda d=None: {"code": "200000", "data": d}
        gone = {"code": "400100", "msg": "order_not_exist"}
        last = path.rsplit("/", 1)[1]
        if path == "/api/v2/symbols/BTC-USDT":
            return self.pub["ku_sym"]
        if path == "/api/v1/market/orderbook/level1":
            return self.pub["ku_tick"]
        if path == "/api/v1/contracts/XBTUSDTM":
            return self.pub["kf_c"]
        if path == "/api/v1/contracts/active":
            return ok([self.pub["kf_c"]["data"]])
        if path.endswith("/current"):
            return self.pub["kf_mark"]
        if path.endswith("/test"):
            return ok({"orderId": "t"})
        if path == "/api/v1/user/api-key":
            return ok({"permission": "General,Spot,Futures" + (",InnerTransfer" if self.danger else ""), "ipWhitelist": "1.2.3.4"})
        if path == "/api/ua/v2/account/mode":
            return ok({"selfAccountMode": "CLASSIC"})
        if path == "/api/v1/accounts":
            return ok([{"currency": c, "balance": str(v), "available": str(v)} for c, v in (("USDT", 5000), ("BTC", self.pos))])
        if path == "/api/v1/account-overview":
            return ok({"accountEquity": 5000, "availableBalance": 5000})
        if last == "getPositionMode":
            return ok({"positionMode": 0})
        if last == "getMarginMode":
            return ok({"marginMode": self.kmode})
        if last == "changeMarginMode":
            self.kmode = p["marginMode"]
            return ok(p)
        if last == "changeCrossUserLeverage":
            return ok(True)
        if path in ("/api/v2/position", "/api/v1/positions"):
            return ok([{"symbol": "XBTUSDTM", "currentQty": int(self.pos * 1000), "leverage": 5, "marginMode": "CROSS"}] if self.pos else [])
        if path == "/api/v1/bullet-private":
            return ok({"token": "tk", "instanceServers": [{"endpoint": "wss://ws-api-spot.kucoin.com/", "pingInterval": 18000}]})
        if m == "POST" and path in ("/api/v1/hf/orders/sync", "/api/v1/stop-order", "/api/v1/orders"):
            if "stop" in p and self.refuse_stop:
                return {"code": "300000", "msg": "refused"}
            if p.get("reduceOnly") and "stop" not in p and self.refuse_reduce and any(o["state"] == "open" for o in self.orders.values()):
                return {"code": "300009", "msg": "No open positions to close."}
            mult = D("0.001") if path == "/api/v1/orders" else 1
            o = self.new(p["clientOid"], p.get("side", "sell"), D(str(p.get("size", 0))) * mult, p["type"] == "market" and "stop" not in p)
            o["stop"] = path == "/api/v1/stop-order"
            return ok({"orderId": o["id"], "clientOid": o["cid"]})
        if path in ("/api/v1/stop-order", "/api/v1/stopOrders", "/api/v1/orders", "/api/v1/hf/orders/done"):
            return ok({"items": []})
        if path == "/api/v1/hf/orders/active/symbols":
            return ok({"symbols": []})
        if path == "/api/v1/recentDoneOrders":
            return ok([])
        o = self.find(p.get("clientOid") or last)
        if m == "DELETE":
            self.cancel(o["id"])
            return ok({})
        if path.startswith("/api/v1/stop-order"):
            return ok({"id": o["id"], "status": {"open": "NEW", "filled": "TRIGGERED", "cancelled": "CANCEL"}[o["state"]],
                       "stopTriggerTime": 1800000000000}) if o else gone
        if not o or (o.get("stop") and o["state"] != "filled"):
            return gone
        f = self.filled(o)
        if host == "api-futures.kucoin.com":
            return ok({"id": o["id"], "status": "open" if o["state"] == "open" else "done", "dealSize": int(f * 1000),
                       "avgDealPrice": "50000" if f else "0", "cancelExist": o["state"] == "cancelled"})
        return ok({"id": o["id"], "active": o["state"] == "open", "dealSize": str(f), "dealFunds": str(f * 50000),
                   "cancelExist": o["state"] == "cancelled"})

    def coinbase(self, m, path, p, host):
        path = path[len(CB):]
        row = lambda o: {"order_id": o["id"], "client_order_id": o["cid"], "filled_size": str(self.filled(o)),
                         "average_filled_price": "50000" if self.filled(o) else "0",
                         "status": {"open": "OPEN", "filled": "FILLED", "cancelled": "CANCELLED"}[o["state"]]}
        if path == "/market/products/BTC-USD":
            return self.pub["cb_p"]
        if path == "/key_permissions":
            return {"can_view": True, "can_trade": True, "can_transfer": self.danger}
        if path == "/accounts":
            return {"accounts": [{"currency": c, "available_balance": {"value": str(v)}, "hold": {"value": "0"}}
                                 for c, v in (("USD", 5000), ("BTC", self.pos))], "has_next": False}
        if path == "/orders/preview":
            return {"errs": []}
        if path == "/orders":
            name, c = next(iter(p["order_configuration"].items()))
            if "stop" in name and self.refuse_stop:
                return {"success": False, "error_response": {"error": "INVALID_STOP_PRICE"}}
            o = self.new(p["client_order_id"], p["side"], c["base_size"], name.startswith("market"))
            return {"success": True, "success_response": {"order_id": o["id"], "client_order_id": o["cid"]}}
        if path == "/orders/batch_cancel":
            self.cancel(p["order_ids"][0])
            return {"results": [{"success": True}]}
        if path == "/orders/historical/batch":
            return {"orders": [row(o) for o in self.orders.values()]}
        if path.startswith("/orders/historical/"):
            return {"order": row(self.orders[path.rsplit("/", 1)[1]])}
        raise AssertionError(path)

    def writes(self):
        return [p for m, p, _ in self.calls if m != "GET"]

    def sent(self, path):
        return [q for m, p, q in self.calls if p == path and m == "POST"]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root, self.n = Path(self.tmp.name), 0
        self.env = self.write_env(ENV)

    def write_env(self, env):
        f = self.root / ".env"
        f.write_text("".join(f"{k}={v}\n" for k, v in env.items()))
        os.chmod(f, 0o600)
        return f

    def venue(self, kind, test=False, **guards):
        self.n += 1
        c = validate_config(cfg(adapters={FUT: {"adapter": kind, "allowed_symbols": [sym(kind)],
                                                "max_notional_usdt": 10000, "test_mode": test}}))
        ledger = Ledger(self.root / f"l{self.n}", "live", c)
        self.addCleanup(ledger.close)
        a = adapter_class(kind)(c, FUT, env_path=self.env, env={"BRIDGE_ENABLED": "true"}, live=True, ledger=ledger)
        self.http = Fake(kind)
        v = V.venue_for(a)
        v.http, v.sleep = self.http, lambda s: None
        a._venue = lambda: v
        return v, TradeEngine_(ledger, v, guards)


def TradeEngine_(ledger, v, guards):
    from bridge.trade_engine import TradeEngine
    return TradeEngine(ledger, v, "s", "a", FUT, guards=guards)


class VenueTests(Base):
    def test_recorded_market_data(self):
        want = {"bybit_spot": ("0.000001", "0.1"), "bybit_futures": ("0.001", "0.1"), "kucoin_spot": ("0.00000001", "0.1"),
                "kucoin_futures": ("0.001", "0.1"), "coinbase_spot": ("0.00000001", "0.01")}
        for k in KINDS:
            v, _ = self.venue(k)
            self.http.pub = copy.deepcopy(PUB)
            f = v.filters(sym(k))
            self.assertEqual((f["step_size"], f["tick_size"]), want[k])
            self.assertTrue(40000 < v.price(sym(k)) < 60000)

    def flow(self, k, test=False):
        v, e = self.venue(k, test)
        both = not v.caps.get("no_oco")
        r = e.execute("t1", ev(k, take_profits=[52000] if both else None))
        self.assertEqual((r["decision"], len(r["orders"])), ("applied", 2 if fut(k) else 1), r)
        self.assertEqual(e.monitor(), [])
        r = e.execute("t2", T.normalize({"action": "move_stop", "ref": "t1", "stop_loss": 49500}))
        self.assertEqual(r["decision"], "applied", r)
        r = e.execute("t3", {"action": "close", "ref": "t1", "close_pct": "100"})
        self.assertEqual(r["trade_status"], "closed", r)
        self.assertEqual(self.http.pos, 0)
        self.assertFalse([o for o in self.http.orders.values() if o["state"] == "open"])
        return self.http

    def test_live_flows(self):
        for k in KINDS:
            with self.subTest(k):
                self.flow(k)

    def test_test_mode_never_places(self):
        for k in KINDS:
            with self.subTest(k):
                self.assertTrue(all(p.endswith(("/test", "/preview")) for p in self.flow(k, True).writes()))
                v, _ = self.venue(k, True)
                m, path = sorted(v.writes)[0]
                self.assertEqual(code(v.call, m, path, {}), "blocked_risk")

    def test_allowlist(self):
        for k in KINDS:
            v, _ = self.venue(k)
            self.assertEqual(code(v.call, "POST", "/api/v1/withdrawals", {}), "blocked_allowlist")

    def test_limit_entry(self):
        for k in KINDS:
            with self.subTest(k):
                v, e = self.venue(k)
                r = e.execute("t1", ev(k, type="LIMIT", price=49800, stop_loss=49000))
                self.assertEqual(r["trade_status"], "pending", r)
                self.assertEqual(e.execute("t2", {"action": "cancel_entry", "ref": "t1"})["decision"], "applied")

    def test_failed_stop_closes(self):
        for k in KINDS:
            with self.subTest(k):
                v, e = self.venue(k)
                self.http.refuse_stop = True
                self.assertEqual(code(e.execute, "t1", ev(k)), "blocked_protection_failed")
                self.assertEqual(self.http.pos, 0)

    def test_unsupported_explicit_vs_inherited(self):
        for k in KINDS:
            with self.subTest(k):
                v, e = self.venue(k)
                self.assertEqual(code(e.execute, "t1", ev(k, trailing={"callback_pct": 1.5})), "blocked_unsupported")
                self.assertEqual(self.http.writes(), [])
                r = e.execute("t2", ev(k), profile={"trailing": {"callback_pct": "1.5"}})
                self.assertEqual((r["decision"], len(r["orders"])), ("applied", 1), r)

    def test_spot_without_oco(self):
        for k in ("bybit_spot", "kucoin_spot"):
            v, e = self.venue(k)
            self.assertEqual(code(e.execute, "t1", ev(k, take_profits=[52000])), "blocked_unsupported")
            v, e = self.venue(k, _follower=True)
            r = e.execute("t1", ev(k, take_profits=[52000]))
            self.assertEqual((r["decision"], len(r["orders"])), ("applied", 1), r)

    def test_bybit_margin(self):
        v, e = self.venue("bybit_futures")
        e.execute("t1", ev("bybit_futures", leverage=2, trigger_type="mark"))
        self.assertEqual((self.http.mode, self.http.lev), ("REGULAR_MARGIN", "2"))
        self.assertEqual(self.http.sent("/v5/order/create")[1]["triggerBy"], "MarkPrice")
        v, e = self.venue("bybit_futures")
        e.execute("t1", ev("bybit_futures", margin_mode="isolated"))
        self.assertEqual(self.http.mode, "ISOLATED_MARGIN")
        v, e = self.venue("bybit_futures")
        self.http.override[("GET", "/v5/order/realtime")] = (200, {"retCode": 0, "result": {"list": [{"orderId": "x"}]}})
        self.assertEqual(code(e.execute, "t1", ev("bybit_futures", margin_mode="isolated")), "blocked_unsupported")

    def test_kucoin_futures_specifics(self):
        v, e = self.venue("kucoin_futures")
        self.assertEqual(code(e.execute, "t0", ev("kucoin_futures", sl_mode="reduce_only")), "blocked_unsupported")
        r = e.execute("t1", ev("kucoin_futures", margin_mode="cross", leverage=2, take_profits=[52000]))
        self.assertEqual(r["decision"], "applied", r)
        sent = self.http.sent("/api/v1/orders")
        self.assertEqual((self.http.kmode, sent[0]["size"], sent[0]["marginMode"]), ("CROSS", 50, "CROSS"))
        self.assertTrue(sent[1]["closeOrder"])
        self.http.refuse_reduce = True
        r = e.execute("t2", {"action": "close", "ref": "t1", "close_pct": "50"})
        self.assertEqual((r["decision"], self.http.pos), ("applied", D("0.025")), r)
        self.assertTrue([o for o in self.http.orders.values() if o["state"] == "open"])

    def test_kucoin_triggered_stop(self):
        v, e = self.venue("kucoin_spot")
        e.execute("t1", ev("kucoin_spot"))
        self.http.orders["o2"]["state"] = "filled"
        self.http.pos = D(0)
        e.monitor()
        self.assertEqual(e.store._q("1", ())[0]["status"], "closed")

    def test_coinbase_bracket_hit(self):
        v, _ = self.venue("coinbase_spot")
        o = {**LEG, "kind": "oco", "stop": "90", "tp": "110"}
        s = v._state({"status": "FILLED", "filled_size": "0.1", "average_filled_price": "89.9"}, o)
        self.assertEqual((s["hit"], s["tp_filled"]), ("stop", "0"))

    def test_auto_breakeven(self):
        v, e = self.venue("bybit_futures")
        r = e.execute("t1", ev("bybit_futures", take_profits=[[52000, 50], [54000, 50]], auto_breakeven=1))
        self.assertEqual(r["decision"], "applied", r)
        o = self.http.orders["o3"]
        o["state"] = "filled"
        self.http.pos -= o["qty"]
        self.http.pub["by_tick"]["result"]["list"][0]["markPrice"] = "52000"
        e.monitor()
        self.assertIn("50000", [q.get("triggerPrice") for q in self.http.sent("/v5/order/create")])

    def test_guide_example(self):
        v, e = self.venue("bybit_futures")
        v.limits.update(types=["MARKET"], max_leverage=1)
        r = e.execute("t1", T.parse('{"symbol":"BTCUSDT","side":"BUY","type":"MARKET","quantity":"0.01","stop_loss":"49000"}'))
        self.assertEqual(r["decision"], "applied", r)
        r = e.execute("t2", T.parse('{"action":"close","symbol":"BTCUSDT","close_pct":100}'))
        self.assertEqual(r["trade_status"], "closed", r)

    def test_classic_adapter(self):
        for k in KINDS:
            with self.subTest(k):
                v, _ = self.venue(k)
                src = Source()
                rec = {"symbol": sym(k), "side": "BUY", "type": "LIMIT", "quantity": "0.01", "price": "49000"}
                src.put(json.dumps(rec), "r1", OWNER, FUT)
                st = src.read(FUT)
                v.a.preflight_order("crear", None, rec, st["outbox"], st)
                cid = v.a.create(rec, st["outbox"])
                self.assertLessEqual(len(cid), 36 if k.startswith("bybit") else 40)
                v.a.delete(cid, {**st["outbox"], "objective": "eliminar"})
                self.assertEqual(self.http.orders["o1"]["state"], "cancelled")


class FollowerTests(Base):
    def test_mirror_and_slippage(self):
        for k in KINDS:
            with self.subTest(k):
                v, _ = self.venue(k)
                c = copy_cfg(sizing_mode="mirror_leader")
                c["service_adapters"] = {FUT: v.c}
                c["services"] = [FUT, STRAT]
                src = Source()
                c["copy_trading"]["strategies"][STRAT]["target_service"] = FUT
                r = FollowerCopyRunner(c, src, self.ledger(c), {FUT: SimTradeAdapter(v)},
                                       env={"BRIDGE_ENABLED": "true"}, live=True)
                src.put(T.encode(ev(k, entry_price=48000, stop_loss=47000)), "t1")
                self.assertEqual(r.sync_strategy(STRAT)["decision"], "blocked_price_deviation")
                src.put(T.encode(ev(k, entry_price=50000, take_profits=[52000])), "t2")
                out = r.sync_strategy(STRAT)
                self.assertEqual((out["decision"], out.get("quantity")), ("applied", "0.05"), out)

    def ledger(self, c):
        l = Ledger(self.root / f"f{self.n}", "live", c)
        self.addCleanup(l.close)
        return l


class FeedTests(Case):
    def feed(self, kind, replies):
        b = Base()
        b.setUp()
        self.addCleanup(b.doCleanups)
        v, _ = b.venue(kind)
        self.http = b.http
        self.c = lead_cfg(watch=True, service=FUT)
        self.c["services"] = [FUT, STRAT]
        self.c["service_adapters"] = {FUT: v.c}
        self.ws = FakeWS(replies)
        f = F.FEEDS[kind](v, [sym(kind)], self.ws, self.clock)
        self.h = LeaderHub(self.c, self.ledger(self.c), self.hel, {FUT: f}, self.clock)
        self.w = LeaderWatcher(self.h, STRAT, f)
        self.loop = F.WatchLoop(self.w, f, self.clock)
        self.loop.step()
        self.loop.step()
        self.assertEqual(self.loop.transport, "stream")
        return f

    def drain(self, *msgs):
        self.ws.replies += list(msgs)
        out = self.loop.step()
        while self.ws.replies:
            out += self.loop.step()
        self.now += 3
        return [r["event"] for r in out + self.loop.step()]

    def bybit(self, kind, cat):
        f = self.feed(kind, [{"op": "auth", "success": True}, {"op": "subscribe", "success": True}])
        self.assertEqual(self.ws.url, "wss://stream.bybit.com/v5/private")
        self.assertEqual(self.ws.sent[1]["args"], ["order." + cat])
        self.http.pos = D("0.1")
        o = {"category": cat, "orderId": "a", "symbol": "BTCUSDT", "side": "Buy", "orderType": "Market", "qty": "0.1",
             "cumExecQty": "0.1", "avgPrice": "50000", "orderStatus": "Filled", "stopOrderType": ""}
        s = {**o, "orderId": "b", "side": "Sell", "cumExecQty": "0", "avgPrice": "", "orderStatus": "Untriggered",
             "triggerPrice": "49000", "stopOrderType": "StopLoss", "triggerBy": "MarkPrice", "reduceOnly": True}
        t = {**s, "orderId": "c", "triggerPrice": "52000", "stopOrderType": "TakeProfit"}
        e = self.drain({"topic": "order." + cat, "data": [o, s, t]})[0]
        self.assertEqual(e["stop_loss"], "49000")
        self.assertEqual(code(f.get, "POST", "/v5/order/create"), "blocked_allowlist")
        return e

    def test_bybit(self):
        e = self.bybit("bybit_futures", "linear")
        self.assertEqual((e["risk_pct"], e["margin_mode"]), ("2", "cross"))

    def test_bybit_spot(self):
        self.bybit("bybit_spot", "spot")

    def ku(self, kind, native, qty, stop):
        self.feed(kind, [{"type": "welcome"}, {"id": "z0", "type": "ack"}, {"id": "z1", "type": "ack"}])
        self.assertIn("token=tk", self.ws.url)
        self.http.pos = D("0.1")
        msg = lambda **d: {"type": "message", "data": {"symbol": native, **d}}
        return self.drain(msg(orderId="a", side="buy", orderType="market", type="match", tradeId="1", size=qty, matchSize=qty, matchPrice="50000"),
                          msg(orderId="a", side="buy", orderType="market", type="filled", size=qty, filledSize=qty),
                          msg(orderId="b", side="sell", type="open", stop=stop, stopPrice="49000", size=qty),
                          msg(orderId="c", side="sell", type="open", stop={"down": "up", "loss": "entry"}[stop], stopPrice="52000", size=qty))[0]

    def test_kucoin_futures(self):
        e = self.ku("kucoin_futures", "XBTUSDTM", 100, "down")
        self.assertEqual((e["symbol"], e["stop_loss"], e["risk_pct"], e["leverage"]), ("BTCUSDT", "49000", "2", 5))

    def test_kucoin_spot(self):
        self.assertEqual(self.ku("kucoin_spot", "BTC-USDT", "0.1", "loss")["stop_loss"], "49000")

    def test_coinbase(self):
        ch = lambda t, *o: {"channel": "user", "events": [{"type": t, "orders": list(o)}]}
        self.feed("coinbase_spot", [ch("snapshot")])
        self.assertNotIn("uri", json.loads(unb64(self.ws.sent[1]["jwt"].split(".")[1])))
        o = {"order_id": "a", "product_id": "BTC-USD", "order_side": "BUY", "order_type": "Market", "status": "FILLED",
             "cumulative_quantity": "0.1", "avg_price": "50000", "leaves_quantity": "0"}
        b = {**o, "order_id": "b", "order_side": "SELL", "order_type": "Bracket", "status": "OPEN", "cumulative_quantity": "0",
             "avg_price": "0", "leaves_quantity": "0.1", "stop_price": "49000", "limit_price": "52000"}
        e = self.drain(ch("update", o, b))[0]
        self.assertEqual((e["symbol"], e["stop_loss"], e["take_profits"][0]["price"]), ("BTCUSD", "49000", "52000"))

    def test_rest_fallback(self):
        self.feed("bybit_futures", [{"op": "auth", "success": True}, {"op": "subscribe", "success": True}])
        self.loop._down(self.now)
        self.http.pos = D("0.1")
        o = {"orderId": "a", "symbol": "BTCUSDT", "side": "Buy", "orderType": "Market", "qty": "0.1", "cumExecQty": "0.1",
             "avgPrice": "50000", "orderStatus": "Filled", "updatedTime": "1"}
        s = {**o, "orderId": "b", "side": "Sell", "cumExecQty": "0", "orderStatus": "Untriggered", "triggerPrice": "49000",
             "stopOrderType": "StopLoss", "updatedTime": "2"}
        t = {**s, "orderId": "c", "triggerPrice": "52000", "stopOrderType": "TakeProfit"}
        for path, rows in (("/v5/order/history", [o]), ("/v5/order/realtime", [s, t])):
            self.http.override[("GET", path)] = (200, {"retCode": 0, "result": {"list": rows}})
        self.assertEqual(self.drain()[0]["stop_loss"], "49000")
        self.assertEqual(self.loop.transport, "poll")

    def test_rest_parsers(self):
        u = XF.bybit_order({"orderId": "1", "symbol": "BTCUSDT", "side": "Sell", "stopOrderType": "Stop", "triggerDirection": 1,
                            "triggerPrice": "9", "orderStatus": "Untriggered", "positionIdx": 1}, "bybit_futures")
        self.assertEqual((u["kind"], u["state"], u["foreign"]), ("tp", "open", True))
        u = XF.kucoin_spot_rest({"id": "1", "symbol": "BTC-USDT", "side": "sell", "stop": "loss", "stopPrice": "9", "status": "NEW", "size": "1"})
        self.assertEqual((u["kind"], u["state"]), ("stop", "open"))
        u = XF.kucoin_futures_rest({"id": "1", "symbol": "ETHUSDTM", "side": "sell", "stop": "up", "stopPrice": "9", "status": "open",
                                    "size": 5, "stopPriceType": "MP"}, lambda s: D("0.01"))
        self.assertEqual((u["kind"], u["qty"], u["trigger"]), ("tp", "0.05", "mark"))
        s, t = XF.coinbase_rest({"order_id": "1", "product_id": "BTC-USD", "side": "SELL", "status": "OPEN", "order_configuration": {
            "trigger_bracket_gtc": {"base_size": "1", "limit_price": "11", "stop_trigger_price": "9"}}})
        self.assertEqual((s["kind"], s["stop"], t["kind"], t["stop"]), ("stop", "9", "tp", "11"))
        self.assertEqual(XF.kucoin_ws({"orderId": "1", "symbol": "BTC-USDT", "side": "sell", "stop": "loss", "type": "triggered",
                                       "triggerSuccess": False}, "kucoin_spot")["state"], "cancelled")


class CheckKeysTests(Base):
    def setUp(self):
        super().setUp()
        # The read-only check itself is tested with the adapters enabled (as after verification).
        saved = EX.UNVERIFIED_ADAPTERS
        EX.UNVERIFIED_ADAPTERS = ()
        self.addCleanup(setattr, EX, "UNVERIFIED_ADAPTERS", saved)

    def test_read_only_and_warnings(self):
        for g, k in (("bybit", "bybit_spot"), ("kucoin", "kucoin_spot"), ("coinbase", "coinbase_spot")):
            h = Fake(k)
            rows = CK.run(g, self.env, http=h)
            self.assertEqual(CK.exit_code(rows), 0, rows)
            h.danger = True
            rows = CK.run(g, self.env, http=h)
            text = CK.render(rows) + json.dumps(rows)
            self.assertEqual(CK.exit_code(rows), 3)
            self.assertIn("PELIGRO", text)
            self.assertEqual(h.writes(), [])
            for s in (KEY, SEC, PHRASE, CBKEY, PEM.splitlines()[1]):
                self.assertNotIn(s, text)
            self.assertIn("PELIGRO", CK.check_account(k, self.env, http=h)["warnings"][0])

    def test_errors_are_scrubbed(self):
        h = Fake("bybit_spot")
        h.override[("GET", "/v5/account/wallet-balance")] = (200, {"retCode": 10003, "retMsg": "invalid " + SEC})
        rows = CK.run("bybit", self.env, http=h)
        self.assertEqual(CK.exit_code(rows), 2)
        self.assertNotIn(SEC, CK.render(rows))
        r = CK.Reader("bybit_spot", ENV, None, h, lambda: 0, False)
        self.assertEqual(code(r.get, "/v5/order/create"), "blocked_allowlist")

    def test_cli_without_keys(self):
        import zapi_bridge
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = zapi_bridge.main(["--home", str(self.root / "home"), "check-keys", "--exchange", "bybit"])
        self.assertEqual(rc, 2)
        self.assertIn("BYBIT_API_KEY", out.getvalue())


class AppTests(Base):
    def app(self, kind):
        app = App(self.root / kind, process_env={})
        self.addCleanup(app.close)
        app.save_config(cfg(adapters={"servicio_" + kind: {"adapter": kind, "allowed_symbols": [sym(kind)], "test_mode": True}}))
        return app

    def test_secrets_and_multiline_pem(self):
        app = self.app("coinbase_spot")
        app.set_secret("coinbase_key", CBKEY)
        app.set_secret("coinbase_secret", PEM.replace("\n", ""))
        app.set_secret("kucoin_passphrase", PHRASE)
        app.set_secret("subaccount:SUBA:kucoin_spot:passphrase", PHRASE)
        env = read_env_file(app.env_path)
        self.assertEqual(es256.load_key(env["COINBASE_API_SECRET"]), EC)
        self.assertEqual(env["SUBA_KUCOIN_API_PASSPHRASE"], PHRASE)
        self.assertNotIn(PEM.splitlines()[1], json.dumps(app.status()))
        f = self.root / "multi.env"
        f.write_text(f'COINBASE_API_SECRET="{PEM}"\nBYBIT_API_KEY={KEY}\n')
        os.chmod(f, 0o600)
        self.assertEqual(es256.load_key(read_env_file(f)["COINBASE_API_SECRET"]), EC)

    def test_testnet(self):
        app = self.app("bybit_futures")
        TN.setup(app, {"bybit_futures": "demo"}, True)
        self.assertEqual(app.read_local_env()["BYBIT_BASE_URL"], "https://api-demo.bybit.com")
        for k in ("kucoin_spot", "kucoin_futures", "coinbase_spot"):
            self.assertEqual(TN.setup(self.app(k), execute=True)["services"][0]["orders"], "validate_only")

    def test_example_config(self):
        c = json.loads((Path(__file__).parents[1] / "config.example.json").read_text())
        for k in KINDS:
            self.assertTrue(c["service_adapters"]["servicio_" + k]["test_mode"])


if __name__ == "__main__":
    unittest.main()

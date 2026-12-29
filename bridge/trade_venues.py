"""Exchange request builders and venue clients for managed trades.

Builders are pure: they turn a normalized leg into (method, path, params). Clients reuse the
credentials, proxy and base URL rules of the existing adapters but keep their own endpoint
allowlist, so the classic single-order path is unchanged.
"""
import hashlib
import hmac
import json
import time
from decimal import Decimal
from urllib.parse import urlencode

from .exchanges import USER_AGENT, balance_number, http_request, next_nonce, proxy_map, read_env_file, scrub
from .security import Blocked, deny, require_live
from .testnet import guard_env
from .trade_spec import D0, txt
from .transport import TransportError

CAPS = {
    "binance_futures": {"market": "futures", "tif": ("GTC", "IOC", "FOK"), "post_only": True, "oco": False,
                        "triggers": ("last", "mark"), "default_trigger": "last", "margin_modes": ("isolated", "cross"),
                        "trailing": ("0.1", "20"), "trailing_activation": True, "close_position": True,
                        "default_margin": "cross"},
    "binance_spot": {"market": "spot", "tif": ("GTC", "IOC", "FOK"), "post_only": True, "oco": True,
                     "triggers": ("last",), "default_trigger": "last", "margin_modes": (),
                     "trailing": ("0.1", "20"), "trailing_activation": False, "close_position": False},
    "kraken_futures": {"market": "futures", "tif": ("GTC", "IOC", "FOK"), "post_only": True, "oco": False,
                       "triggers": ("mark", "last", "index"), "default_trigger": "mark",
                       "margin_modes": ("isolated", "cross"), "trailing": ("0.1", "50"),
                       "trailing_activation": False, "close_position": False, "default_margin": "isolated"},
    "kraken_spot": {"market": "spot", "tif": ("GTC", "IOC", "FOK"), "post_only": True, "oco": True,
                    "triggers": ("last", "index"), "default_trigger": "last", "margin_modes": (),
                    "trailing": ("0.1", "20"), "trailing_activation": False, "close_position": False},
}
CONDITIONAL = ("stop", "take_profit", "trailing", "oco")


class Rejected(Exception):
    """The exchange definitely did not accept the request."""

    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


def D(v):
    if isinstance(v, Decimal):
        return v
    d = balance_number(v) if v not in (None, "") else None
    return D0 if d is None else d


def sub_id(cid, suffix):
    """Derive a sibling id of the same length (Kraken accepts 32-hex short UUIDs)."""
    if cid.startswith("z_"):
        return cid[:34] + suffix
    return hashlib.sha256((cid + suffix).encode()).hexdigest()[:32]


def client_id(kind, *parts):
    h = hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()
    return h[:32] if kind == "kraken_spot" else "z_" + h[:30]


# ---------------------------------------------------------------- pure builders
def build_binance_futures(o, test=False):
    k = o["kind"]
    p = {"symbol": o["symbol"], "side": o["side"]}
    if k in ("market", "limit"):
        p.update(type=k.upper(), quantity=o["qty"])
        if k == "limit":
            p.update(price=o["price"], timeInForce="GTX" if o.get("post_only") else o.get("tif", "GTC"))
        if o.get("reduce_only"):
            p["reduceOnly"] = "true"
        p.update(newClientOrderId=o["cid"], newOrderRespType="RESULT")
        return "POST", "/fapi/v1/order/test" if test else "/fapi/v1/order", p
    kind = {"stop": "STOP_MARKET", "take_profit": "TAKE_PROFIT_MARKET", "trailing": "TRAILING_STOP_MARKET"}.get(k)
    if not kind:
        deny("blocked_unsupported", f"Binance Futuros no admite órdenes {k}.")
    p["type"] = kind
    p["workingType"] = "MARK_PRICE" if o.get("trigger") == "mark" else "CONTRACT_PRICE"
    if o.get("close_position") and k != "trailing":
        p["closePosition"] = "true"
    else:
        p.update(quantity=o["qty"], reduceOnly="true")
    if k == "trailing":
        p["callbackRate"] = o["callback"]
        if o.get("activation"):
            p["activationPrice" if test else "activatePrice"] = o["activation"]
    else:
        p["stopPrice" if test else "triggerPrice"] = o["stop"]
    if test:
        p["newClientOrderId"] = o["cid"]
        return "POST", "/fapi/v1/order/test", p
    return "POST", "/fapi/v1/algoOrder", {"algoType": "CONDITIONAL", **p, "clientAlgoId": o["cid"]}


def _bips(cb):
    return str(int(Decimal(cb) * 100))


def _spot_tpsl(o):
    """Returns list of (type, params) for the above and below legs of a spot SELL protection."""
    below = {}
    if o.get("callback"):
        below = {"stopLoss": True, "trailing": _bips(o["callback"])}
    elif o.get("stop"):
        below = {"stopLoss": True, "stop": o["stop"]}
    return below


def _spot_stop_fields(o, prefix, below):
    """SPOT market stop when the pair lists STOP_LOSS; otherwise STOP_LOSS_LIMIT."""
    name = (lambda f: prefix + f[0].upper() + f[1:]) if prefix else (lambda f: f)
    out = {"trailingDelta": below["trailing"]} if "trailing" in below else {"stopPrice": below["stop"]}
    kind = "STOP_LOSS"
    if o.get("stop_limit"):
        kind = "STOP_LOSS_LIMIT"
        out.update(price=o["stop_limit"], timeInForce="GTC")
    return kind, {name(k): v for k, v in out.items()}


def build_binance_spot(o, test=False):
    k = o["kind"]
    path = "/api/v3/order/test" if test else "/api/v3/order"
    p = {"symbol": o["symbol"], "side": o["side"], "quantity": o["qty"]}
    if k == "oco":
        kind, below = _spot_stop_fields(o, "below", _spot_tpsl(o))
        p.update(listClientOrderId=o["cid"], aboveType="LIMIT_MAKER", aboveClientOrderId=sub_id(o["cid"], "t"),
                 abovePrice=o["tp"], belowType=kind, belowClientOrderId=sub_id(o["cid"], "s"), **below,
                 newOrderRespType="RESULT")
        return "POST", "/api/v3/orderList/oco", p
    if k == "market":
        p.update(type="MARKET", newOrderRespType="FULL")
    elif k == "limit":
        if o.get("post_only"):
            p.update(type="LIMIT_MAKER", price=o["price"])
        else:
            p.update(type="LIMIT", price=o["price"], timeInForce=o.get("tif", "GTC"))
        p["newOrderRespType"] = "FULL"
    elif k == "take_profit":
        p.update(type="LIMIT", price=o["stop"], timeInForce="GTC")
    elif k in ("stop", "trailing"):
        kind, f = _spot_stop_fields(o, "", _spot_tpsl(o))
        p.update(type=kind, **f)
    else:
        deny("blocked_unsupported", f"Binance Spot no admite órdenes {k}.")
    p["newClientOrderId"] = o["cid"]
    return "POST", path, p


def build_kraken_futures(o, test=False):
    k = o["kind"]
    p = {"symbol": o["symbol"], "side": o["side"].lower(), "size": o["qty"]}
    if k == "market":
        p["orderType"] = "mkt"
    elif k == "limit":
        p["orderType"] = "post" if o.get("post_only") else {"GTC": "lmt", "IOC": "ioc", "FOK": "fok"}[o.get("tif", "GTC")]
        p["limitPrice"] = o["price"]
    elif k in ("stop", "take_profit"):
        p.update(orderType="stp" if k == "stop" else "take_profit", stopPrice=o["stop"])
    elif k == "trailing":
        p.update(orderType="trailing_stop", trailingStopMaxDeviation=o["callback"], trailingStopDeviationUnit="PERCENT")
    else:
        deny("blocked_unsupported", f"Kraken Futures no admite órdenes {k}.")
    if k in CONDITIONAL:
        p["triggerSignal"] = o.get("trigger") or "mark"
    if o.get("reduce_only") or k in CONDITIONAL:
        p["reduceOnly"] = "true"
    p["cliOrdId"] = o["cid"]
    if test:
        return "GET", "/derivatives/api/v3/accounts", {}
    return "POST", "/derivatives/api/v3/sendorder", p


def _kraken_stop(o, cid):
    b = {"pair": o["symbol"], "type": o["side"].lower(), "volume": o["qty"], "cl_ord_id": cid}
    if o.get("callback"):
        b.update(ordertype="trailing-stop", price="+" + o["callback"] + "%")
    else:
        b.update(ordertype="stop-loss", price=o["stop"])
    b["trigger"] = o.get("trigger") or "last"
    return b


def build_kraken_spot(o, test=False):
    k = o["kind"]
    p = {"pair": o["symbol"], "type": o["side"].lower(), "volume": o["qty"], "cl_ord_id": o["cid"]}
    if k == "oco":
        tp = {"pair": o["symbol"], "type": o["side"].lower(), "volume": o["qty"], "ordertype": "take-profit",
              "price": o["tp"], "trigger": o.get("trigger") or "last", "cl_ord_id": sub_id(o["cid"], "t")}
        return "POST", "/0/private/AddGroup", {"group_type": "oco", "orders": [tp, _kraken_stop(o, sub_id(o["cid"], "s"))]}
    if k == "market":
        p["ordertype"] = "market"
    elif k == "limit":
        p.update(ordertype="limit", price=o["price"], timeinforce=o.get("tif", "GTC"))
        if o.get("post_only"):
            p["oflags"] = "post"
    elif k == "take_profit":
        p.update(ordertype="take-profit", price=o["stop"], trigger=o.get("trigger") or "last")
    elif k in ("stop", "trailing"):
        p = _kraken_stop(o, o["cid"])
    else:
        deny("blocked_unsupported", f"Kraken Spot no admite órdenes {k}.")
    if test:
        p["validate"] = "true"
    return "POST", "/0/private/AddOrder", p


BUILDERS = {"binance_futures": build_binance_futures, "binance_spot": build_binance_spot,
            "kraken_futures": build_kraken_futures, "kraken_spot": build_kraken_spot}


def test_requests(kind, o):
    """Requests used in test mode. OCO has no test endpoint, so each half is validated alone."""
    if o["kind"] == "oco" and kind not in _X_KINDS:
        lower = {k: v for k, v in o.items() if k != "tp"}
        lower["kind"] = "trailing" if o.get("callback") else "stop"
        upper = {k: v for k, v in o.items() if k not in ("tp", "callback", "stop_limit")}
        upper.update(kind="take_profit", stop=o["tp"])
        return [BUILDERS[kind](lower, True), BUILDERS[kind](upper, True)]
    return [BUILDERS[kind](o, True)]


def build_margin(kind, symbol, mode, leverage):
    if kind == "binance_futures":
        out = []
        if mode:
            out.append(("POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": "ISOLATED" if mode == "isolated" else "CROSSED"}))
        if leverage is not None:
            out.append(("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": int(leverage)}))
        return out
    if kind in _X_KINDS:
        from . import xvenues
        return xvenues.build_margin(kind, symbol, mode, leverage)
    if kind == "kraken_futures" and (mode or leverage is not None):
        p = {"symbol": symbol}
        if leverage is not None:
            p.update(maxLeverage=int(leverage), marginMode=mode or "isolated")
        return [("PUT", "/derivatives/api/v3/leveragepreferences", p)]
    return []


def st(state, filled=D0, avg=None, **extra):
    return {"state": state, "filled": txt(filled), "avg": None if not avg else txt(avg), **extra}


def local_limits(kind, c):
    """The service's own limits, which every managed entry must also satisfy."""
    kraken = kind.startswith("kraken")
    syms = c.get("allowed_pairs") if kind == "kraken_spot" else c.get("allowed_symbols")
    sides = [s.upper() for s in c.get("allowed_sides", ["BUY", "SELL"])]
    m = {"market": "MARKET", "mkt": "MARKET", "limit": "LIMIT", "lmt": "LIMIT"}
    types = [m[t.lower()] for t in c.get("allowed_order_types", ["market", "limit"])]
    return {"symbols": [s.upper() for s in (syms or [])], "sides": sides, "types": types,
            "max_notional": c.get("max_notional_usd" if kraken else "max_notional_usdt", 15.0),
            "max_leverage": c.get("max_leverage", 3) if CAPS[kind]["market"] == "futures" else 1}


# ---------------------------------------------------------------- live clients
_cache = {}


class Venue:
    kind = ""
    reads = ()
    writes = ()
    tests = ()

    def __init__(self, adapter, http=None, sleep=time.sleep):
        self.a = adapter
        self.c = adapter._config()
        self.simulated = bool(self.c.get("test_mode", True))
        self.caps = CAPS[self.kind]
        self.limits = local_limits(self.kind, self.c)
        self.http = http or http_request
        self.sleep = sleep
        self.notes = []

    def _guard(self):
        require_live(self.a.env, self.a.live, self.a.stop_file)

    def _check(self, method, path, params):
        self._guard()
        e = (method, path)
        if e in self.reads:
            return
        if self.simulated:
            if e not in self.tests or (self.kind == "kraken_spot" and params.get("validate") != "true"):
                deny("blocked_risk", "El modo de prueba no envía órdenes reales.")
        elif e not in self.writes:
            deny("blocked_allowlist", f"Endpoint no permitido: {method} {path}.")

    def _public(self, path, params=None, ttl=0):
        env = self._env()
        url = self._base(env) + path + ("?" + urlencode(params) if params else "")
        hit = _cache.get(url)
        if ttl and hit and time.time() - hit[0] < ttl and self.http is http_request:
            return hit[1]
        kw = {"max_bytes": 16 * 1024 * 1024} if self.http is http_request else {}  # exchangeInfo is large
        status, res, _ = self.http("GET", url, {"Accept": "application/json", "User-Agent": USER_AGENT}, None,
                                   proxy_map(env), **kw)
        if status is None or not 200 <= status < 300 or not isinstance(res, dict):
            raise TransportError(status, f"{self.kind}: no se pudieron leer datos de mercado.")
        if ttl:
            _cache[url] = (time.time(), res)
        return res

    def call(self, method, path, params=None):
        params = dict(params or {})
        self._check(method, path, params)
        return self._send(method, path, params)

    def env_id(self):
        return self.kind + "@" + self._base(self._env())

    def protective_allowed(self):
        return self.c.get("allow_reduce_only", True)

    def caps_for(self, f):
        caps = dict(self.caps)
        caps.update(f.get("caps", {}))
        return caps

    def place(self, o):
        if self.simulated:
            for m, path, p in test_requests(self.kind, o):
                try:
                    self.call(m, path, p)
                except Rejected as e:
                    # No test endpoint exists for Binance Algo orders; -4120 means the legacy test
                    # endpoint refuses conditional types, -2021/-2022 depend on live market/position.
                    if self.kind == "binance_futures" and (o["kind"] in CONDITIONAL or o.get("reduce_only")) \
                            and e.code in (-4120, -1102, -1106, -1116, -2021, -2022):
                        self.notes.append(f"{o['kind']}: validada solo localmente (código {e.code} en order/test)")
                    elif self.caps["market"] == "spot" and o["side"] == "SELL" and \
                            (e.code == -2010 or "Insufficient funds" in str(e)):
                        self.notes.append(f"{o['kind']}: salida no validable en prueba sin saldo del activo")
                    else:
                        raise
            return {"xid": o["cid"], **simulated_fill(o)}
        return self._place(o)

    def status(self, o):
        return st(o["state"], D(o.get("filled")), D(o.get("avg"))) if self.simulated else self._status(o)

    def cancel(self, o):
        return st("cancelled", D(o.get("filled")), D(o.get("avg"))) if self.simulated else self._cancel(o)

    def setup_margin(self, symbol, mode, leverage):
        for m, path, p in build_margin(self.kind, symbol, mode, leverage):
            if self.simulated:
                self.notes.append(f"{path} simulado")
                continue
            try:
                r = self.call(m, path, p)
            except Rejected as e:
                if e.code == -4046:  # margin type already set
                    continue
                raise
            if path.endswith("/leverage") and r.get("leverage") != int(leverage):
                raise TransportError(None, "Binance Futuros no confirmó el apalancamiento.")


def simulated_fill(o):
    if o["kind"] == "market":
        return st("filled", D(o["qty"]), D(o.get("ref_price")))
    return st("open")


class _Binance(Venue):
    def _base(self, env):
        return self.mod.base_url(env)

    def _send(self, method, path, params):
        env = self._env()
        key, secret = self._creds(env)
        q = urlencode({**params, "recvWindow": 5000, "timestamp": int(self.a.clock() * 1000)})
        q += "&signature=" + hmac.new(secret.encode(), q.encode(), hashlib.sha256).hexdigest()
        headers = {"X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": USER_AGENT}
        url, data = self._base(env) + path, None
        if method == "POST":
            data, headers["Content-Type"] = q.encode("ascii"), "application/x-www-form-urlencoded"
        else:
            url += "?" + q
        status, r, err = self.http(method, url, headers, data, proxy_map(env))
        r = err if r is None else r
        code = r.get("code") if isinstance(r, dict) and type(r.get("code")) is int else None
        msg = scrub(r.get("msg", ""), [key, secret])[:120] if isinstance(r, dict) else ""
        text = f"Binance {code if code is not None else ''} {msg}".strip()
        if code in (-1006, -1007):
            raise TransportError(status, text)
        if code is not None and code < 0 and (status is None or status < 500):
            raise Rejected(text, code)
        if status is not None and 400 <= status < 500 and status != 408:
            raise Rejected(f"{text} (HTTP {status})", code)
        if status is None or not 200 <= status < 300 or not isinstance(r, (dict, list)):
            raise TransportError(status, "Binance no completó la operación.")
        return r

    def _filters(self, s):
        f = {x.get("filterType"): x for x in s.get("filters", [])}
        lot = f.get("LOT_SIZE", {})
        mn = f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}
        out = {"step_size": txt(D(lot.get("stepSize"))), "min_qty": txt(D(lot.get("minQty"))),
               "tick_size": txt(D((f.get("PRICE_FILTER") or {}).get("tickSize"))),
               "min_notional": txt(D(mn.get("minNotional", mn.get("notional")))), "base": s.get("baseAsset")}
        if s.get("status") != "TRADING" or D(out["step_size"]) <= 0 or D(out["tick_size"]) <= 0:
            deny("blocked_risk", "El símbolo no está disponible para operar.")
        return out, f


def _binance_state(r):
    status = r.get("status")
    filled = D(r.get("executedQty"))
    quote = D(r.get("cumQuote", r.get("cummulativeQuoteQty")))
    avg = (quote / filled).quantize(Decimal("0.000000000001")) if filled and quote else D(r.get("avgPrice"))
    state = {"NEW": "open", "PARTIALLY_FILLED": "open", "PENDING_NEW": "open", "FILLED": "filled",
             "CANCELED": "cancelled", "EXPIRED": "cancelled", "EXPIRED_IN_MATCH": "cancelled",
             "REJECTED": "cancelled"}.get(status)
    if state is None:
        raise TransportError(None, "Estado de orden de Binance desconocido.")
    return st(state, filled, avg)


class BinanceFuturesVenue(_Binance):
    kind = "binance_futures"
    reads = {("GET", "/fapi/v2/account"), ("GET", "/fapi/v1/positionSide/dual"), ("GET", "/fapi/v1/order"),
             ("GET", "/fapi/v1/algoOrder")}
    writes = {("POST", "/fapi/v1/order"), ("DELETE", "/fapi/v1/order"), ("POST", "/fapi/v1/algoOrder"),
              ("DELETE", "/fapi/v1/algoOrder"), ("POST", "/fapi/v1/leverage"), ("POST", "/fapi/v1/marginType")}
    tests = {("POST", "/fapi/v1/order/test")}

    def __init__(self, adapter, **kw):
        from . import binance_futures
        self.mod = binance_futures
        super().__init__(adapter, **kw)

    def _env(self):
        return guard_env(self.a, read_env_file(self.a.env_path))

    def _creds(self, env):
        return self.mod.credentials(env, prefix=self.a._prefix())

    def filters(self, symbol):
        r = self._public("/fapi/v1/exchangeInfo", ttl=3600)
        s = next((x for x in r.get("symbols", []) if x.get("symbol") == symbol), None)
        if not s:
            deny("blocked_risk", f"{symbol} no existe en Binance Futuros.")
        out, f = self._filters(s)
        mlot = D((f.get("MARKET_LOT_SIZE") or {}).get("stepSize"))
        if mlot > D(out["step_size"]):
            out["step_size"] = txt(mlot)
        return out

    def price(self, symbol):
        p = D(self._public("/fapi/v1/premiumIndex", {"symbol": symbol}).get("markPrice"))
        if p <= 0:
            raise TransportError(None, "Precio de marca no válido.")
        return p

    def _account(self):
        return self.call("GET", "/fapi/v2/account")

    def equity(self, symbol):
        return D(self._account().get("totalMarginBalance"))

    def position(self, symbol):
        if self.call("GET", "/fapi/v1/positionSide/dual").get("dualSidePosition") is True:
            deny("blocked_unsupported", "Las operaciones gestionadas requieren modo One-way en Binance Futuros.")
        return sum((D(p.get("positionAmt")) for p in self._account().get("positions", []) if p.get("symbol") == symbol), D0)

    def _place(self, o):
        m, path, p = build_binance_futures(o)
        r = self.call(m, path, p)
        if path.endswith("algoOrder"):
            if r.get("clientAlgoId") != o["cid"] or r.get("algoId") is None:
                raise TransportError(None, "Binance devolvió una orden condicional inesperada.")
            return {"xid": str(r["algoId"]), **st("open")}
        if r.get("clientOrderId") != o["cid"]:
            raise TransportError(None, "Binance devolvió una orden inesperada.")
        s = _binance_state(r)
        if o["kind"] == "market" and s["state"] == "open":
            self.sleep(0.5)
            s = self._status(o)
        return {"xid": str(r.get("orderId")), **s}

    def _status(self, o):
        try:
            if o["kind"] not in CONDITIONAL:
                return _binance_state(self.call("GET", "/fapi/v1/order", {"symbol": o["symbol"], "origClientOrderId": o["cid"]}))
            r = self.call("GET", "/fapi/v1/algoOrder", {"clientAlgoId": o["cid"]})
        except Rejected as e:
            if e.code == -2013:
                return st("missing")
            raise
        status, actual = r.get("algoStatus"), r.get("actualOrderId")
        if status in ("NEW", "TRIGGERING"):
            return st("open")
        if status in ("TRIGGERED", "FINISHED"):
            if actual:
                s = _binance_state(self.call("GET", "/fapi/v1/order", {"symbol": o["symbol"], "orderId": actual}))
                return {**s, "actual": str(actual)} if s["state"] == "open" else s
            return st("open") if status == "TRIGGERED" else st("cancelled")
        if status in ("CANCELED", "EXPIRED", "REJECTED"):
            return st("cancelled")
        raise TransportError(None, "Estado condicional de Binance desconocido.")

    def _cancel(self, o):
        algo = o["kind"] in CONDITIONAL
        try:
            if algo:
                self.call("DELETE", "/fapi/v1/algoOrder", {"clientAlgoId": o["cid"]})
            else:
                return _binance_state(self.call("DELETE", "/fapi/v1/order", {"symbol": o["symbol"], "origClientOrderId": o["cid"]}))
        except Rejected as e:
            if e.code not in (-2011, -2013):
                raise
            s = self._status(o)
            if s.get("actual"):
                return _binance_state(self.call("DELETE", "/fapi/v1/order", {"symbol": o["symbol"], "orderId": s["actual"]}))
            if s["state"] == "open":
                raise TransportError(None, "La orden sigue abierta tras intentar cancelarla.")
            return st("cancelled") if s["state"] == "missing" else s
        return self._status(o)


class BinanceSpotVenue(_Binance):
    kind = "binance_spot"
    reads = {("GET", "/api/v3/account"), ("GET", "/api/v3/order")}
    writes = {("POST", "/api/v3/order"), ("DELETE", "/api/v3/order"), ("POST", "/api/v3/orderList/oco"),
              ("DELETE", "/api/v3/orderList")}
    tests = {("POST", "/api/v3/order/test")}

    def __init__(self, adapter, **kw):
        from . import binance
        self.mod = binance
        super().__init__(adapter, **kw)

    def _env(self):
        return guard_env(self.a, self.mod.read_env_file(self.a.env_path))

    def _creds(self, env):
        return self.a._credentials()[1:]

    def filters(self, symbol):
        r = self._public("/api/v3/exchangeInfo", {"symbol": symbol}, ttl=3600)
        s = next((x for x in r.get("symbols", []) if x.get("symbol") == symbol), None)
        if not s:
            deny("blocked_risk", f"{symbol} no existe en Binance Spot.")
        out, f = self._filters(s)
        types = s.get("orderTypes", [])
        out["stop_limit"] = "STOP_LOSS" not in types
        caps = {"oco": "STOP_LOSS" in types or "STOP_LOSS_LIMIT" in types, "oco_allowed": bool(s.get("ocoAllowed"))}
        td = f.get("TRAILING_DELTA")
        if not s.get("allowTrailingStop") or not td or out["stop_limit"]:
            caps["trailing"] = None
        else:
            caps["trailing"] = (txt(Decimal(td["minTrailingBelowDelta"]) / 100), txt(Decimal(td["maxTrailingBelowDelta"]) / 100))
        out["caps"] = caps
        return out

    def price(self, symbol):
        p = D(self._public("/api/v3/ticker/price", {"symbol": symbol}).get("price"))
        if p <= 0:
            raise TransportError(None, "Precio no válido.")
        return p

    def _bal(self, asset):
        for b in self.call("GET", "/api/v3/account").get("balances", []):
            if b.get("asset") == asset:
                return D(b.get("free")), D(b.get("locked"))
        return D0, D0

    def equity(self, symbol):
        return sum(self._bal("USDT"), D0)

    def available(self, symbol):
        return self._bal("USDT")[0]

    def base_free(self, symbol):
        return self._bal(self.filters(symbol)["base"])[0]

    def _place(self, o):
        m, path, p = build_binance_spot(o)
        r = self.call(m, path, p)
        if o["kind"] == "oco":
            if r.get("listClientOrderId") != o["cid"] or r.get("orderListId") is None:
                raise TransportError(None, "Binance devolvió una OCO inesperada.")
            return {"xid": str(r["orderListId"]), **st("open")}
        if r.get("clientOrderId") != o["cid"]:
            raise TransportError(None, "Binance devolvió una orden inesperada.")
        base = self.filters(o["symbol"]).get("base")
        fee = sum((D(f.get("commission")) for f in r.get("fills") or [] if f.get("commissionAsset") == base), D0)
        return {"xid": str(r.get("orderId")), **_binance_state(r), "fee": txt(fee)}

    def _one(self, symbol, cid):
        try:
            return _binance_state(self.call("GET", "/api/v3/order", {"symbol": symbol, "origClientOrderId": cid}))
        except Rejected as e:
            if e.code == -2013:
                return st("missing")
            raise

    def _status(self, o):
        if o["kind"] == "oco":
            return oco_state(self._one(o["symbol"], sub_id(o["cid"], "t")), self._one(o["symbol"], sub_id(o["cid"], "s")))
        return self._one(o["symbol"], o["cid"])

    def _cancel(self, o):
        try:
            if o["kind"] == "oco":
                self.call("DELETE", "/api/v3/orderList", {"symbol": o["symbol"], "listClientOrderId": o["cid"]})
            else:
                return _binance_state(self.call("DELETE", "/api/v3/order", {"symbol": o["symbol"], "origClientOrderId": o["cid"]}))
        except Rejected as e:
            if e.code not in (-2011, -2013):
                raise
        s = self._status(o)
        if s["state"] == "open":
            raise TransportError(None, "La orden sigue abierta tras intentar cancelarla.")
        return st("cancelled") if s["state"] == "missing" else s


def oco_state(t, s):
    if "missing" in (t["state"], s["state"]) and t["state"] == s["state"]:
        return st("missing")
    tf, sf = D(t["filled"]), D(s["filled"])
    extra = {"tp_filled": txt(tf), "hit": "stop" if sf > tf else "tp"}
    avg = D(s["avg"] if sf > tf else t["avg"])
    if "open" in (t["state"], s["state"]):
        return st("open", tf + sf, avg, **extra)
    if "filled" in (t["state"], s["state"]):
        return st("filled", tf + sf, avg, **extra)
    return st("cancelled", tf + sf, avg, **extra)


class _Kraken(Venue):
    def _env(self):
        return guard_env(self.a, read_env_file(self.a.env_path))

    def _base(self, env):
        return self.mod.base_url(env)

    def _creds(self, env):
        from .subaccounts import credential_prefix_for_service
        return self.mod.credentials(env, prefix=credential_prefix_for_service(self.a.cfg, self.a.service))


def _kspot_pub(r):
    if r.get("error") or not isinstance(r.get("result"), dict) or not r["result"]:
        raise TransportError(None, "Kraken no devolvió datos del par.")
    return next(iter(r["result"]))


class KrakenSpotVenue(_Kraken):
    kind = "kraken_spot"
    reads = {("POST", "/0/private/" + x) for x in ("BalanceEx", "QueryOrders", "OpenOrders", "ClosedOrders")}
    writes = {("POST", "/0/private/" + x) for x in ("AddOrder", "CancelOrder", "AddGroup", "CancelGroup")}
    tests = {("POST", "/0/private/AddOrder")}

    def __init__(self, adapter, **kw):
        from . import kraken_spot
        self.mod = kraken_spot
        super().__init__(adapter, **kw)


    def _send(self, method, path, params):
        env = self._env()
        key, secret = self._creds(env)
        nonce = next_nonce(self.a.clock)
        if path.endswith("Group"):
            body, ctype = json.dumps({"nonce": int(nonce), **params}, separators=(",", ":")), "application/json"
        else:
            body, ctype = urlencode({"nonce": nonce, **params}), "application/x-www-form-urlencoded"
        sig = self.mod.sign(path, body, nonce, secret)
        status, r, _ = self.http("POST", self._base(env) + path, {"API-Key": key, "API-Sign": sig, "Accept": "application/json",
                                                                  "Content-Type": ctype, "User-Agent": USER_AGENT},
                                 body.encode("ascii"), proxy_map(env))
        if status is None or not 200 <= status < 300 or not isinstance(r, dict):
            raise TransportError(status, "Kraken Spot no completó la operación.")
        errs = [str(e) for e in (r.get("error") or []) if not str(e).startswith("W")]
        if errs:
            text = "Kraken: " + scrub("; ".join(errs[:3]), [key, secret, sig])
            if any(e.startswith(("EService:Unavailable", "EService:Timeout", "EGeneral:Internal")) for e in errs):
                raise TransportError(None, text)
            raise Rejected(text, errs[0])
        return r.get("result") or {}

    def _c(self, name, params=None):
        return self.call("POST", "/0/private/" + name, params)

    def filters(self, symbol):
        r = self._public("/0/public/AssetPairs", {"pair": symbol}, ttl=3600)
        key = _kspot_pub(r)
        s = r["result"][key]
        if s.get("status", "online") != "online":
            deny("blocked_risk", f"{symbol} no está disponible en Kraken.")
        quote = (s.get("wsname") or "/").split("/")[1]
        if quote not in ("USD", "USDT", "USDC"):
            deny("blocked_unsupported", "Las operaciones gestionadas en Kraken Spot requieren cotización en USD, USDT o USDC.")
        return {"step_size": txt(Decimal(1).scaleb(-int(s["lot_decimals"]))),
                "tick_size": s.get("tick_size") or txt(Decimal(1).scaleb(-int(s["pair_decimals"]))),
                "min_qty": txt(D(s.get("ordermin"))), "min_notional": txt(D(s.get("costmin"))),
                "base": s["base"], "quote": s["quote"]}

    def price(self, symbol):
        r = self._public("/0/public/Ticker", {"pair": symbol})
        return D(r["result"][_kspot_pub(r)]["c"][0])

    def _bal(self, asset):
        b = self._c("BalanceEx").get(asset) or {}
        return D(b.get("balance")), D(b.get("hold_trade"))

    def equity(self, symbol):
        return self._bal(self.filters(symbol)["quote"])[0]

    def available(self, symbol):
        b, h = self._bal(self.filters(symbol)["quote"])
        return b - h

    def base_free(self, symbol):
        b, h = self._bal(self.filters(symbol)["base"])
        return b - h

    def _state(self, r):
        filled, cost = D(r.get("vol_exec")), D(r.get("cost"))
        avg = (cost / filled).quantize(Decimal("0.000000000001")) if filled and cost else None
        state = {"pending": "open", "open": "open", "closed": "filled", "canceled": "cancelled",
                 "expired": "cancelled"}.get(r.get("status"))
        if state is None:
            raise TransportError(None, "Estado de orden de Kraken desconocido.")
        return st(state, filled, avg)

    def _find(self, cid, xid=None):
        if xid:
            r = self._c("QueryOrders", {"txid": xid}).get(xid)
            return self._state(r) if r else st("missing")
        for name, box in (("OpenOrders", "open"), ("ClosedOrders", "closed")):
            for r in (self._c(name, {"cl_ord_id": cid}).get(box) or {}).values():
                return self._state(r)
        return st("missing")

    def _place(self, o):
        m, path, p = build_kraken_spot(o)
        r = self.call(m, path, p)
        if o["kind"] == "oco":
            ids = r.get("order_ids")
            if not r.get("group_id") or not isinstance(ids, list) or len(ids) != 2:
                raise TransportError(None, "Kraken devolvió un grupo inesperado.")
            return {"xid": r["group_id"], "children": ids, **st("open")}
        ids = r.get("txid")
        if not isinstance(ids, list) or len(ids) != 1:
            raise TransportError(None, "Kraken devolvió una orden inesperada.")
        o2 = {**o, "xid": ids[0]}
        s = self._status(o2)
        for _ in range(5):
            if s["state"] != "open" or not (o["kind"] == "market" or o.get("tif") in ("IOC", "FOK")):
                break
            self.sleep(1)
            s = self._status(o2)
        return {"xid": ids[0], **s}

    def _status(self, o):
        if o["kind"] != "oco":
            return self._find(o["cid"], o.get("xid"))
        t, s = sub_id(o["cid"], "t"), sub_id(o["cid"], "s")
        if o.get("children"):
            rows = {r.get("cl_ord_id"): r for r in self._c("QueryOrders", {"txid": ",".join(o["children"])}).values()}
            if t in rows and s in rows:
                return oco_state(self._state(rows[t]), self._state(rows[s]))
        return oco_state(self._find(t), self._find(s))

    def _cancel(self, o):
        try:
            if o["kind"] == "oco":
                if o.get("xid"):
                    self._c("CancelGroup", {"group_id": o["xid"]})
                else:
                    self._c("CancelOrder", {"cl_ord_id": sub_id(o["cid"], "s")})
            else:
                self._c("CancelOrder", {"txid": o["xid"]} if o.get("xid") else {"cl_ord_id": o["cid"]})
        except Rejected as e:
            if "nknown" not in str(e) and "not found" not in str(e).lower():
                raise
        s = self._status(o)
        if s["state"] == "open":
            raise TransportError(None, "La orden sigue abierta tras intentar cancelarla.")
        return st("cancelled") if s["state"] == "missing" else s


class KrakenFuturesVenue(_Kraken):
    kind = "kraken_futures"
    API = "/derivatives/api/v3/"
    TRIGGERS = "/api/history/v3/triggers"
    reads = {("GET", "/derivatives/api/v3/" + x) for x in ("accounts", "openorders", "openpositions", "fills")} | \
        {("GET", "/api/history/v3/triggers")}
    writes = {("POST", "/derivatives/api/v3/sendorder"), ("POST", "/derivatives/api/v3/cancelorder"),
              ("PUT", "/derivatives/api/v3/leveragepreferences")}
    tests = set()

    def __init__(self, adapter, **kw):
        from . import kraken_futures
        self.mod = kraken_futures
        super().__init__(adapter, **kw)

    def _send(self, method, path, params):
        env = self._env()
        key, secret = self._creds(env)
        nonce = next_nonce(self.a.clock)
        q = urlencode(params)
        sig = self.mod.authent(q, nonce, path, secret)
        headers = {"APIKey": key, "Nonce": nonce, "Authent": sig, "Accept": "application/json", "User-Agent": USER_AGENT}
        url, data = self._base(env) + path, None
        if method == "POST":
            data, headers["Content-Type"] = q.encode("ascii"), "application/x-www-form-urlencoded"
        elif q:
            url += "?" + q
        status, r, err = self.http(method, url, headers, data, proxy_map(env))
        r = err if r is None else r
        if status is not None and (status >= 500 or status in (408, 429)):
            raise TransportError(status, "Kraken Futures no completó la operación.")
        if isinstance(r, dict) and r.get("result") == "error":
            raise Rejected("Kraken Futures: " + scrub(r.get("error", "error"), [key, secret, sig]), r.get("error"))
        if status is None or not 200 <= status < 300 or not isinstance(r, dict) or \
                (path != self.TRIGGERS and r.get("result") != "success"):
            raise TransportError(status, "Kraken Futures no completó la operación.")
        return r

    def filters(self, symbol):
        r = self._public(self.API + "instruments", ttl=3600)
        s = next((x for x in r.get("instruments", []) if str(x.get("symbol", "")).upper() == symbol), None)
        if not s or not s.get("tradeable", True):
            deny("blocked_risk", f"{symbol} no está disponible en Kraken Futures.")
        if s.get("type") != "flexible_futures" or D(s.get("contractSize")) != 1:
            deny("blocked_unsupported", "Las operaciones gestionadas solo admiten contratos lineales PF_ de Kraken.")
        step = txt(Decimal(1).scaleb(-int(s.get("contractValueTradePrecision", 0))))
        return {"step_size": step, "tick_size": txt(D(s.get("tickSize"))), "min_qty": step, "min_notional": "0"}

    def price(self, symbol):
        p = D((self._public(self.API + "tickers/" + symbol).get("ticker") or {}).get("markPrice"))
        if p <= 0:
            raise TransportError(None, "Precio no válido.")
        return p

    def equity(self, symbol):
        flex = (self.call("GET", self.API + "accounts").get("accounts") or {}).get("flex") or {}
        return D(flex.get("portfolioValue"))

    def position(self, symbol):
        total = D0
        for p in self.call("GET", self.API + "openpositions").get("openPositions", []):
            if str(p.get("symbol", "")).upper() == symbol:
                total += D(p.get("size")) * (1 if p.get("side") == "long" else -1)
        return total

    def _place(self, o):
        m, path, p = build_kraken_futures(o)
        s = self.call(m, path, p).get("sendStatus") or {}
        if s.get("status") != "placed" and s.get("status") != "partiallyFilled":
            if not s.get("status"):
                raise TransportError(None, "Kraken Futures no confirmó la orden.")
            if s["status"] in ("iocWouldNotExecute", "postWouldExecute") and o["kind"] in ("market", "limit"):
                return {"xid": o["cid"], **st("cancelled")}
            raise Rejected(f"Kraken Futures rechazó la orden ({scrub(s['status'], [])}).", s["status"])
        events = [e for e in s.get("orderEvents") or [] if e.get("type") == "EXECUTION"]
        filled = sum((D(e.get("amount")) for e in events), D0)
        cost = sum((D(e.get("amount")) * D(e.get("price")) for e in events), D0)
        avg = (cost / filled).quantize(Decimal("0.000000000001")) if filled else None
        resting = o["kind"] in CONDITIONAL or (o["kind"] == "limit" and o.get("tif", "GTC") == "GTC")
        state = "filled" if filled >= D(o["qty"]) else ("open" if resting else "cancelled")
        return {"xid": s.get("order_id") or o["cid"], **st(state, filled, avg)}

    def _fills(self, o):
        rows = [f for f in self.call("GET", self.API + "fills").get("fills", [])
                if f.get("cliOrdId") == o["cid"] or (o.get("xid") and f.get("order_id") == o.get("xid"))]
        q = sum((D(f.get("size")) for f in rows), D0)
        c = sum((D(f.get("size")) * D(f.get("price")) for f in rows), D0)
        return q, ((c / q).quantize(Decimal("0.000000000001")) if q else None)

    def _status(self, o, known_cancelled=False):
        for r in self.call("GET", self.API + "openorders").get("openOrders", []):
            if r.get("cliOrdId") == o["cid"] or r.get("order_id") == o.get("xid"):
                q, avg = (self._fills(o) if D(r.get("filledSize")) else (D0, None))
                return st("open", max(q, D(r.get("filledSize"))), avg or D(r.get("limitPrice")))
        q, avg = self._fills(o)
        if q:
            return st("filled" if q >= D(o["qty"]) else "cancelled", q, avg)
        if known_cancelled:
            return st("cancelled", D(o.get("filled")), D(o.get("avg")))
        if o["kind"] in CONDITIONAL:
            since = int(max(0, float(o.get("created", 0)) - 60) * 1000)
            seen, activated = False, False
            for el in self.call("GET", self.TRIGGERS, {"since": since, "count": 1000}).get("elements", []):
                for name, ev in (el.get("event") or {}).items():
                    order = ev.get("order") or {}
                    if order.get("clientId") == o["cid"] or order.get("uid") == o.get("xid"):
                        seen = True
                        activated = activated or name == "OrderTriggerActivated"
            if activated:
                return st("filled", D(o["qty"]), D(o.get("stop")))
            if not seen and not o.get("xid"):
                return st("missing")
        elif not o.get("xid"):
            return st("missing")
        return st("cancelled", D(o.get("filled")), D(o.get("avg")))

    def _cancel(self, o):
        s = (self.call("POST", self.API + "cancelorder", {"cliOrdId": o["cid"]}).get("cancelStatus") or {}).get("status")
        if s not in ("cancelled", "filled", "notFound"):
            raise TransportError(None, "Kraken Futures no confirmó la cancelación.")
        if o["kind"] in CONDITIONAL and s == "cancelled":
            return st("cancelled")
        return self._status(o, known_cancelled=(s == "cancelled"))


VENUES = {"binance_futures": BinanceFuturesVenue, "binance_spot": BinanceSpotVenue,
          "kraken_futures": KrakenFuturesVenue, "kraken_spot": KrakenSpotVenue}


def venue_for(adapter):
    """Returns the managed-trade venue for an adapter, or None when it cannot protect trades."""
    if getattr(adapter, "trade_venue", None) is not None:
        v = adapter.trade_venue
        return v() if callable(v) else v
    kind = getattr(adapter, "kind", None) or ("binance_spot" if type(adapter).__name__ == "BinanceAdapter" else None)
    if kind in VENUES and type(adapter).__module__.startswith(__package__ + "."):
        return VENUES[kind](adapter)
    return None


_X_KINDS = ()


def _register_more():
    global _X_KINDS
    from . import xvenues
    if not hasattr(xvenues, "VENUES"):
        return  # xvenues was imported first and registers itself
    _X_KINDS = tuple(xvenues.CAPS)
    CAPS.update(xvenues.CAPS)
    BUILDERS.update(xvenues.BUILDERS)
    VENUES.update(xvenues.VENUES)


_register_more()

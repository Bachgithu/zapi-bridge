"""Managed-trade venues for Bybit V5, KuCoin (classic) and Coinbase Advanced Trade."""
import re
import time
from decimal import Decimal

from . import xapi as X
from .exchanges import read_env_file
from .security import deny
from .testnet import enabled as testnet_on, guard_env
from .trade_spec import D0, txt
from .trade_venues import CONDITIONAL, D, Rejected, Venue, simulated_fill, st
from .transport import TransportError

_SPOT = {"market": "spot", "tif": ("GTC", "IOC", "FOK"), "post_only": True, "oco": False, "triggers": ("last",),
         "default_trigger": "last", "margin_modes": (), "trailing": None, "trailing_activation": False,
         "close_position": False, "no_oco": True}
_FUT = {"market": "futures", "tif": ("GTC", "IOC", "FOK"), "post_only": True, "oco": False,
        "triggers": ("last", "mark", "index"), "default_trigger": "last", "margin_modes": ("isolated", "cross"),
        "trailing": None, "trailing_activation": False, "close_position": False, "default_margin": "isolated"}
CAPS = {
    "bybit_spot": dict(_SPOT),
    # Bybit's margin mode is account-wide: keep the account's own mode unless one is requested.
    "bybit_futures": {**_FUT, "default_margin": None},
    "kucoin_spot": dict(_SPOT),
    # KuCoin caps the sum of reduce-only orders at the position size, so the stop closes the whole position.
    "kucoin_futures": {**_FUT, "tif": ("GTC", "IOC"), "close_position": True, "force_close_position": True,
                       "release_to_close": True},
    "coinbase_spot": {**_SPOT, "oco": True, "no_oco": False},
}
BY_TRIG = {"last": "LastPrice", "mark": "MarkPrice", "index": "IndexPrice"}
KU_TRIG = {"last": "TP", "mark": "MP", "index": "IP"}
CB = "/api/v3/brokerage"


def _up(o):
    """True when the conditional order fires on a rising price."""
    return (o["kind"] == "take_profit") == (o["side"] == "SELL")


def _no(kind, o):
    deny("blocked_unsupported", f"{X.label(kind)} no admite órdenes {o['kind']}.")


# ------------------------------------------------------------------ builders
def build_bybit(kind, o, test=False):
    spot, k = kind == "bybit_spot", o["kind"]
    p = {"category": "spot" if spot else "linear", "symbol": o["symbol"], "side": o["side"].capitalize(),
         "orderType": "Market", "qty": o["qty"], "orderLinkId": o["cid"]}
    if k == "limit":
        p.update(orderType="Limit", price=o["price"], timeInForce="PostOnly" if o.get("post_only") else o.get("tif", "GTC"))
    elif k in ("stop", "take_profit"):
        p["triggerPrice"] = o["stop"]
    elif k != "market":
        _no(kind, o)
    cond = k in ("stop", "take_profit")
    if spot:
        p["isLeverage"] = 0
        if p["orderType"] == "Market":
            p["marketUnit"] = "baseCoin"
        if cond:
            p["orderFilter"] = "tpslOrder"
    else:
        p["positionIdx"] = 0
        if cond:
            p.update(triggerDirection=1 if _up(o) else 2, triggerBy=BY_TRIG[o.get("trigger") or "last"],
                     reduceOnly=True, closeOnTrigger=True)
        elif o.get("reduce_only"):
            p["reduceOnly"] = True
    return "POST", "/v5/order/create", p


def build_kucoin_spot(o, test=False):
    k = o["kind"]
    p = {"clientOid": o["cid"], "symbol": X.native("kucoin_spot", o["symbol"]), "side": o["side"].lower(),
         "type": "market", "size": o["qty"]}
    path = "/api/v1/hf/orders/sync"
    if k == "limit":
        p.update(type="limit", price=o["price"], timeInForce=o.get("tif", "GTC"))
        if o.get("post_only"):
            p["postOnly"] = True
    elif k in ("stop", "take_profit"):
        path = "/api/v1/stop-order"
        p.update(stop="entry" if _up(o) else "loss", stopPrice=o["stop"])
    elif k != "market":
        _no("kucoin_spot", o)
    return "POST", "/api/v1/hf/orders/test" if test else path, p


def build_kucoin_futures(o, test=False):
    k = o["kind"]
    mode = o.get("margin_mode") or "isolated"
    p = {"clientOid": o["cid"], "symbol": X.native("kucoin_futures", o["symbol"]), "side": o["side"].lower(),
         "type": "market", "marginMode": mode.upper()}
    if o.get("lots"):
        p["size"] = int(o["lots"])
    else:
        p["qty"] = o["qty"]
    if k == "limit":
        p.update(type="limit", price=o["price"], timeInForce=o.get("tif", "GTC"))
        if o.get("post_only"):
            p["postOnly"] = True
    elif k in ("stop", "take_profit"):
        p.update(stop="up" if _up(o) else "down", stopPrice=o["stop"], stopPriceType=KU_TRIG[o.get("trigger") or "last"])
    elif k != "market":
        _no("kucoin_futures", o)
    if k == "stop" and o.get("close_position"):
        p.pop("size", None), p.pop("qty", None), p.pop("side")
        p["closeOrder"] = True
    elif o.get("reduce_only") or k in CONDITIONAL:
        p["reduceOnly"] = True
    elif mode == "isolated":
        p["leverage"] = int(o.get("leverage") or 1)
    return "POST", "/api/v1/orders/test" if test else "/api/v1/orders", p


def build_coinbase(o, test=False):
    k, q = o["kind"], o["qty"]
    if k == "market":
        c = {"market_market_ioc": {"base_size": q}}
    elif k in ("limit", "take_profit"):
        px = o["price"] if k == "limit" else o["stop"]
        tif = o.get("tif", "GTC") if k == "limit" else "GTC"
        body = {"base_size": q, "limit_price": px}
        if tif == "GTC":
            if o.get("post_only"):
                body["post_only"] = True
            c = {"limit_limit_gtc": body}
        else:
            c = {"sor_limit_ioc" if tif == "IOC" else "limit_limit_fok": body}
    elif k == "stop":
        lim = o.get("stop_limit") or txt((D(o["stop"]) * Decimal("0.99")).quantize(Decimal("0.00000001")))
        c = {"stop_limit_stop_limit_gtc": {"base_size": q, "limit_price": lim, "stop_price": o["stop"],
                                           "stop_direction": "STOP_DIRECTION_STOP_DOWN"}}
    elif k == "oco" and o.get("stop"):
        c = {"trigger_bracket_gtc": {"base_size": q, "limit_price": o["tp"], "stop_trigger_price": o["stop"]}}
    else:
        _no("coinbase_spot", o)
    p = {"product_id": X.native("coinbase_spot", o["symbol"]), "side": o["side"], "order_configuration": c}
    if test:
        return "POST", CB + "/orders/preview", p
    return "POST", CB + "/orders", {"client_order_id": o["cid"], **p}


BUILDERS = {"bybit_spot": lambda o, test=False: build_bybit("bybit_spot", o, test),
            "bybit_futures": lambda o, test=False: build_bybit("bybit_futures", o, test),
            "kucoin_spot": build_kucoin_spot, "kucoin_futures": build_kucoin_futures, "coinbase_spot": build_coinbase}


def build_margin(kind, symbol, mode, leverage):
    out = []
    if kind == "bybit_futures":
        if mode:
            out.append(("POST", "/v5/account/set-margin-mode",
                        {"setMarginMode": "ISOLATED_MARGIN" if mode == "isolated" else "REGULAR_MARGIN"}))
        if leverage is not None:
            out.append(("POST", "/v5/position/set-leverage", {"category": "linear", "symbol": symbol,
                                                               "buyLeverage": str(int(leverage)), "sellLeverage": str(int(leverage))}))
    elif kind == "kucoin_futures":
        s = X.native(kind, symbol)
        if mode:
            out.append(("POST", "/api/v2/position/changeMarginMode", {"symbol": s, "marginMode": mode.upper()}))
        if mode == "cross" and leverage is not None:
            out.append(("POST", "/api/v2/changeCrossUserLeverage", {"symbol": s, "leverage": str(int(leverage))}))
    return out


# ------------------------------------------------------------------ helpers
def avg(cost, qty):
    return (cost / qty).quantize(Decimal("0.000000000001")) if qty > 0 and cost > 0 else None


def _filters(kind, step, tick, min_qty, min_notional, base, **kw):
    step, tick = D(step), D(tick)
    if step <= 0 or tick <= 0:
        deny("blocked_risk", f"{X.label(kind)}: filtros del símbolo no válidos.")
    return {"step_size": txt(step), "tick_size": txt(tick), "min_qty": txt(max(D(min_qty), step)),
            "min_notional": txt(D(min_notional)), "base": base, **kw}


def _price(v):
    p = D(v)
    if p <= 0:
        raise TransportError(None, "Precio no válido.")
    return p


def _immediate(o):
    return o["kind"] == "market" or (o["kind"] == "limit" and o.get("tif") in ("IOC", "FOK"))


def template(path):
    """Collapse the order id inside a path so the allowlist can name the endpoint."""
    for rx, tpl in TEMPLATES:
        if rx.fullmatch(path):
            return tpl
    return path


_ID = "[A-Za-z0-9_-]{1,80}"
TEMPLATES = [(re.compile(t.replace("{}", _ID)), t) for t in (
    "/api/v1/hf/orders/sync/client-order/{}", "/api/v1/hf/orders/sync/{}", "/api/v1/hf/orders/client-order/{}",
    "/api/v1/hf/orders/{}", "/api/v1/stop-order/{}", "/api/v1/orders/client-order/{}", "/api/v1/orders/{}",
    CB + "/orders/historical/{}")]


class XVenue(Venue):
    def __init__(self, adapter, **kw):
        super().__init__(adapter, **kw)
        self.lev = {}

    def _env(self):
        return guard_env(self.a, read_env_file(self.a.env_path))

    def _base(self, env):
        return X.base_url(self.kind, env, testnet_on(getattr(self.a, "cfg", None)))

    def _creds(self, env):
        return X.credentials(self.kind, env, self.a._prefix())

    def _check(self, method, path, params):
        known = (method, path) in self.reads or (method, path) in self.writes or (method, path) in self.tests
        super()._check(method, path if known else template(path), params)

    def _send(self, method, path, params):
        env = self._env()
        try:
            return X.send(self.kind, self._base(env), self._creds(env), method, path, params, self.a.clock(), self.http, env)
        except X.ApiError as e:
            r = Rejected(str(e), e.code)
            r.status = e.status
            raise r

    def _build(self, o, test=False):
        return BUILDERS[self.kind](o, test)

    def _testable(self, o):
        return True

    def _test(self, m, path, p):
        self.call(m, path, p)

    def place(self, o):
        if not self.simulated:
            return self._place(o)
        self._guard()
        m, path, p = self._build(o, True)
        if not self._testable(o):
            self._creds(self._env())
            self.notes.append(f"{o['kind']}: validada solo localmente ({X.label(self.kind)} no tiene endpoint de prueba)")
        else:
            try:
                self._test(m, path, p)
            except Rejected as e:
                low = str(e).lower()
                exit_leg = o.get("reduce_only") or o["kind"] in CONDITIONAL or \
                    (self.caps["market"] == "spot" and o["side"] == "SELL")
                if not exit_leg or not (o["kind"] in CONDITIONAL or o.get("reduce_only") or "insufficient" in low
                                        or "balance" in low):
                    raise
                self.notes.append(f"{o['kind']}: salida no validable en prueba sin posición ({e})")
        return {"xid": o["cid"], **simulated_fill(o)}

    def _settle(self, o, xid):
        """The order was accepted: read its state, waiting briefly for immediate orders."""
        o2 = {**o, "xid": xid}
        s = st("missing")
        for i in range(8):
            try:
                s = self._status(o2)
            except (Rejected, TransportError):
                s = st("missing")
            if s["state"] not in ("missing", "open") or (s["state"] == "open" and not _immediate(o)):
                return {"xid": xid, **s}
            self.sleep(0.25 if i < 4 else 0.75)
        if s["state"] == "missing":
            if _immediate(o):
                raise TransportError(None, f"{X.label(self.kind)} aceptó la orden pero no confirmó su ejecución.")
            s = st("open")
        return {"xid": xid, **s}

    def _after_cancel(self, o, accepted):
        s = st("open")
        o = {**o, "created": 0}  # after a cancel attempt an absent order counts as closed
        for i in range(8):
            s = self._status(o)
            if s["state"] != "open":
                break
            self.sleep(0.25 if i < 4 else 0.75)
        if s["state"] == "open":
            raise TransportError(None, "La orden sigue abierta tras intentar cancelarla.")
        if s["state"] == "missing":
            return st("cancelled", D(o.get("filled")), D(o.get("avg")))
        return s

    def _gone(self, o, keep=None):
        """An order that is not listed. One the exchange acknowledged stays open for 'keep' seconds,
        so a lagging read is not mistaken for a vanished stop."""
        if not o.get("xid"):
            return st("missing")
        held = (D(o.get("filled")), D(o.get("avg")))
        if keep and self.a.clock() - float(o.get("created") or 0) < keep:
            return st("open", *held)
        return st("cancelled", *held)


# ------------------------------------------------------------------ Bybit
BY_STATE = {"New": "open", "PartiallyFilled": "open", "Untriggered": "open", "Triggered": "open", "Filled": "filled",
            "Cancelled": "cancelled", "PartiallyFilledCanceled": "cancelled", "Rejected": "cancelled",
            "Deactivated": "cancelled"}
BY_GONE = {110001, 110008, 110010, 170213, 170142}
BY_MARGIN = {"ISOLATED_MARGIN": "isolated", "REGULAR_MARGIN": "cross"}


def bybit_pages(get, path, params, pages=5):
    out, cur = [], None
    for _ in range(pages):
        r = get("GET", path, {**params, **({"cursor": cur} if cur else {})})
        out += r.get("list") or []
        cur = r.get("nextPageCursor")
        if not cur or not r.get("list"):
            break
    return out


def bybit_pos(p):
    return D(p.get("size")) * (-1 if p.get("side") == "Sell" else 1)


class _Bybit(XVenue):
    cat = ""
    reads = {("GET", x) for x in ("/v5/order/realtime", "/v5/order/history", "/v5/account/wallet-balance")}
    writes = {("POST", "/v5/order/create"), ("POST", "/v5/order/cancel")}
    tests = set()

    def _testable(self, o):
        return False

    def _pub(self, path, params, ttl=0):
        r = self._public(path, {"category": self.cat, **params}, ttl)
        if r.get("retCode") != 0:
            deny("blocked_risk", f"{params.get('symbol')} no está disponible en {X.label(self.kind)}.")
        rows = (r.get("result") or {}).get("list") or []
        return next((x for x in rows if x.get("symbol") == params["symbol"]), None)

    def _inst(self, symbol):
        s = self._pub("/v5/market/instruments-info", {"symbol": symbol}, 3600)
        if not s or s.get("status") != "Trading":
            deny("blocked_risk", f"{symbol} no está disponible en {X.label(self.kind)}.")
        return s

    def _coin(self, coin):
        rows = self.call("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": coin}).get("list") or []
        return next((c for c in (rows[0].get("coin") or []) if c.get("coin") == coin), {}) if rows else {}

    def equity(self, symbol):
        # Per-coin equity works in both cross and isolated mode (totalEquity is empty when isolated).
        return D(self._coin(X.split_symbol(self.kind, symbol)[1]).get("equity"))

    def _state(self, r, o):
        state = BY_STATE.get(r.get("orderStatus"))
        if state is None:
            raise TransportError(None, "Estado de orden de Bybit desconocido.")
        filled = D(r.get("cumExecQty"))
        extra = {}
        if self.cat == "spot" and o["side"] == "BUY" and filled:
            base = X.split_symbol(self.kind, o["symbol"])[0]
            fees = r.get("cumFeeDetail")
            fee = D(fees.get(base)) if isinstance(fees, dict) else D(r.get("cumExecFee"))
            if fee > 0:
                extra["fee"] = txt(fee)
        return st(state, filled, D(r.get("avgPrice")) or avg(D(r.get("cumExecValue")), filled), **extra)

    def _find(self, o):
        q = {"category": self.cat, "symbol": o["symbol"], "orderLinkId": o["cid"]}
        for path in ("/v5/order/realtime", "/v5/order/history"):
            try:
                rows = self.call("GET", path, q).get("list") or []
            except Rejected as e:
                if e.code in BY_GONE:
                    continue
                raise
            for r in rows:
                if r.get("orderLinkId") == o["cid"]:
                    return r
        return None

    def _place(self, o):
        m, path, p = self._build(o)
        r = self.call(m, path, p)
        if not r.get("orderId") or r.get("orderLinkId") != o["cid"]:
            raise TransportError(None, "Bybit devolvió una orden inesperada.")
        return self._settle(o, str(r["orderId"]))

    def _status(self, o):
        r = self._find(o)
        if r:
            return self._state(r, o)
        # Unfilled cancelled orders leave Bybit's history after 24 hours.
        return self._gone(o, 23 * 3600)

    def _cancel(self, o):
        p = {"category": self.cat, "symbol": o["symbol"], "orderLinkId": o["cid"]}
        if self.cat == "spot" and o["kind"] in CONDITIONAL:
            p["orderFilter"] = "tpslOrder"
        try:
            self.call("POST", "/v5/order/cancel", p)
        except Rejected as e:
            if e.code not in BY_GONE:
                raise
        r = None
        for i in range(8):
            r = self._find(o)
            if r is None or BY_STATE.get(r.get("orderStatus")) != "open":
                break
            self.sleep(0.25 if i < 4 else 0.75)
        return self._gone({**o, "xid": True}) if r is None else self._checked(self._state(r, o))

    def _checked(self, s):
        if s["state"] == "open":
            raise TransportError(None, "La orden sigue abierta tras intentar cancelarla.")
        return s


class BybitSpotVenue(_Bybit):
    kind, cat = "bybit_spot", "spot"

    def filters(self, symbol):
        s = self._inst(symbol)
        lot = s.get("lotSizeFilter") or {}
        return _filters(self.kind, lot.get("basePrecision"), (s.get("priceFilter") or {}).get("tickSize"),
                        lot.get("minOrderQty"), lot.get("minOrderAmt"), s.get("baseCoin"))

    def price(self, symbol):
        return _price((self._pub("/v5/market/tickers", {"symbol": symbol}) or {}).get("lastPrice"))

    def _free(self, coin):
        c = self._coin(coin)
        used = sum((D(c.get(k)) for k in ("locked", "totalOrderIM", "totalPositionIM", "spotBorrow")), D0)
        return max(D0, D(c.get("walletBalance")) - used)

    def available(self, symbol):
        return self._free(X.split_symbol(self.kind, symbol)[1])

    def base_free(self, symbol):
        return self._free(X.split_symbol(self.kind, symbol)[0])


class BybitFuturesVenue(_Bybit):
    kind, cat = "bybit_futures", "linear"
    reads = _Bybit.reads | {("GET", "/v5/position/list"), ("GET", "/v5/account/info")}
    writes = _Bybit.writes | {("POST", "/v5/position/set-leverage"), ("POST", "/v5/account/set-margin-mode")}

    def filters(self, symbol):
        s = self._inst(symbol)
        if s.get("contractType") != "LinearPerpetual" or s.get("settleCoin") != "USDT":
            deny("blocked_unsupported", "Solo se admiten perpetuos lineales USDT de Bybit.")
        lot = s.get("lotSizeFilter") or {}
        return _filters(self.kind, lot.get("qtyStep"), (s.get("priceFilter") or {}).get("tickSize"),
                        lot.get("minOrderQty"), lot.get("minNotionalValue"), s.get("baseCoin"))

    def price(self, symbol):
        return _price((self._pub("/v5/market/tickers", {"symbol": symbol}) or {}).get("markPrice"))

    def _rows(self, symbol):
        return self.call("GET", "/v5/position/list", {"category": "linear", "symbol": symbol}).get("list") or []

    def position(self, symbol):
        rows = self._rows(symbol)
        if any(p.get("positionIdx") not in (0, None) for p in rows):
            deny("blocked_unsupported", "Las operaciones gestionadas requieren modo One-way en Bybit Futuros.")
        return sum((bybit_pos(p) for p in rows), D0)

    def margin_problem(self, mode):
        """Why the account-wide margin mode cannot be changed, or None."""
        cur = self.call("GET", "/v5/account/info").get("marginMode")
        if cur not in BY_MARGIN:
            return "la cuenta de Bybit usa margen de cartera (portfolio), no admitido"
        if not mode or BY_MARGIN[cur] == mode:
            return None
        busy = any(D(p.get("size")) for p in bybit_pages(self.call, "/v5/position/list",
                                                          {"category": "linear", "settleCoin": "USDT", "limit": 200}))
        busy = busy or bool(self.call("GET", "/v5/order/realtime",
                                      {"category": "linear", "settleCoin": "USDT", "limit": 1}).get("list"))
        if busy:
            return (f"en Bybit el modo de margen es de toda la cuenta (ahora {BY_MARGIN[cur]}) y hay posiciones "
                    "u órdenes abiertas")
        return None

    def setup_margin(self, symbol, mode, leverage):
        if self.simulated:
            self.notes.append("margen/apalancamiento de Bybit simulado")
            return None
        why = self.margin_problem(mode)
        if why:
            raise Rejected(why)
        cur = BY_MARGIN[self.call("GET", "/v5/account/info").get("marginMode")]
        for m, path, p in build_margin(self.kind, symbol, mode if mode != cur else None, leverage):
            try:
                r = self.call(m, path, p)
            except Rejected as e:
                if e.code in (110043, 110026):
                    continue
                raise
            if r.get("reasons"):
                raise Rejected("Bybit no cambió el modo de margen: " + str(r["reasons"][0].get("reasonMsg"))[:120])
        if leverage is not None:
            rows = self._rows(symbol)
            if not rows or any(D(p.get("leverage")) != int(leverage) for p in rows):
                raise TransportError(None, "Bybit no confirmó el apalancamiento.")
        return mode or cur


# ------------------------------------------------------------------ KuCoin
def ku_missing(e):
    t = str(e).lower()
    return e.code in ("100001", "102436") or any(x in t for x in (
        "order not exist", "order does not exist", "order_not_exist", "order not found", "ordernotexist",
        "order is not exist", "not exist or not allow"))


def ku_state(r, mult=Decimal(1)):
    active = r.get("active", r.get("isActive"))
    if r.get("status") in ("open", "done"):
        active = r["status"] == "open"
    if not isinstance(active, bool):
        raise TransportError(None, "Estado de orden de KuCoin desconocido.")
    filled = D(r.get("dealSize", r.get("filledSize"))) * mult
    px = D(r.get("avgDealPrice")) or avg(D(r.get("dealFunds", r.get("dealValue"))), filled)
    if active:
        return st("open", filled, px)
    return st("filled" if filled > 0 and not r.get("cancelExist") else "cancelled", filled, px)


class _KuCoin(XVenue):
    def _pub(self, path, params=None, ttl=0):
        try:
            r = self._public(path, params, ttl)
        except TransportError as e:
            if e.status == 404:
                deny("blocked_risk", "Símbolo no disponible en KuCoin.")
            raise
        if str(r.get("code")) != "200000" or not isinstance(r.get("data"), dict):
            deny("blocked_risk", f"Símbolo no disponible en {X.label(self.kind)}.")
        return r["data"]

    def _maybe(self, path, params=None):
        try:
            r = self.call("GET", path, params)
        except Rejected as e:
            if ku_missing(e):
                return None
            raise
        if isinstance(r, list):
            r = r[0] if r else None
        return r or None

    def _try_cancel(self, path, params=None):
        try:
            self.call("DELETE", path, params)
            return True
        except Rejected as e:
            if ku_missing(e) or e.code == "100004" or "cancel" in str(e).lower():
                return False
            raise

    def _place(self, o):
        m, path, p = self._build(o)
        r = self.call(m, path, p) or {}
        if not r.get("orderId") or r.get("clientOid") not in (None, "", o["cid"]):
            raise TransportError(None, "KuCoin devolvió una orden inesperada.")
        return self._settle(o, X.safe_id(r["orderId"]))


class KuCoinSpotVenue(_KuCoin):
    kind = "kucoin_spot"
    reads = {("GET", x) for x in ("/api/v1/accounts", "/api/v1/hf/orders/{}", "/api/v1/hf/orders/client-order/{}",
                                  "/api/v1/hf/orders/done", "/api/v1/stop-order/{}", "/api/v1/stop-order/queryOrderByClientOid")}
    writes = {("POST", "/api/v1/hf/orders/sync"), ("POST", "/api/v1/stop-order"),
              ("DELETE", "/api/v1/hf/orders/sync/{}"), ("DELETE", "/api/v1/hf/orders/sync/client-order/{}"),
              ("DELETE", "/api/v1/stop-order/{}"), ("DELETE", "/api/v1/stop-order/cancelOrderByClientOid")}
    tests = {("POST", "/api/v1/hf/orders/test")}

    def _testable(self, o):
        return o["kind"] not in CONDITIONAL

    def filters(self, symbol):
        s = self._pub("/api/v2/symbols/" + X.native(self.kind, symbol), ttl=3600)
        if not s.get("enableTrading"):
            deny("blocked_risk", f"{symbol} no está disponible en KuCoin.")
        return _filters(self.kind, s.get("baseIncrement"), s.get("priceIncrement"), s.get("baseMinSize"),
                        max(D(s.get("minFunds")), D(s.get("quoteMinSize"))), s.get("baseCurrency"))

    def price(self, symbol):
        return _price(self._pub("/api/v1/market/orderbook/level1", {"symbol": X.native(self.kind, symbol)}).get("price"))

    def _bal(self, coin):
        rows = [a for a in self.call("GET", "/api/v1/accounts", {"currency": coin, "type": "trade"}) or []
                if a.get("currency") == coin]
        return sum((D(a.get("available")) for a in rows), D0), sum((D(a.get("balance")) for a in rows), D0)

    def equity(self, symbol):
        return self._bal(X.split_symbol(self.kind, symbol)[1])[1]

    def available(self, symbol):
        return self._bal(X.split_symbol(self.kind, symbol)[1])[0]

    def base_free(self, symbol):
        return self._bal(X.split_symbol(self.kind, symbol)[0])[0]

    def _order(self, o, xid=None):
        q = {"symbol": X.native(self.kind, o["symbol"])}
        if xid:
            return self._maybe("/api/v1/hf/orders/" + X.safe_id(xid), q)
        return self._maybe("/api/v1/hf/orders/client-order/" + X.safe_id(o["cid"]), q)

    def _stop(self, o):
        if o.get("xid"):
            return self._maybe("/api/v1/stop-order/" + X.safe_id(o["xid"]))
        return self._maybe("/api/v1/stop-order/queryOrderByClientOid",
                           {"clientOid": o["cid"], "symbol": X.native(self.kind, o["symbol"])})

    def _child(self, o, s):
        """The order a triggered stop created. KuCoin does not document the link, so try the id,
        the client id and finally a matching market sell placed at the trigger time."""
        r = self._order(o, s.get("id") or o.get("xid")) or self._order(o)
        if r:
            return r
        t = int(D(s.get("stopTriggerTime")))
        if t > 10 ** 14:
            t //= 10 ** 6
        if not t:
            return None
        rows = (self.call("GET", "/api/v1/hf/orders/done", {"symbol": X.native(self.kind, o["symbol"]),
                                                             "side": o["side"].lower(), "type": "market",
                                                             "startAt": t - 5000, "endAt": t + 60000, "limit": 20}) or {}).get("items") or []
        hits = [x for x in rows if D(x.get("size")) == D(o["qty"]) and not str(x.get("clientOid") or "").startswith("z_")]
        return hits[0] if len(hits) == 1 else None

    def _status(self, o):
        if o["kind"] not in CONDITIONAL:
            r = self._order(o, o.get("xid"))
            return ku_state(r) if r else self._gone(o, 47 * 3600)
        s = self._stop(o)
        if s is None:
            r = self._order(o, o.get("xid")) if o.get("xid") else None
            r = r or self._order(o)
            return ku_state(r) if r else self._gone(o)
        status = str(s.get("status", "")).upper()
        if status == "NEW":
            return st("open")
        if status in ("CANCEL", "CANCELED", "CANCELLED"):
            return st("cancelled")
        if status != "TRIGGERED":
            raise TransportError(None, "Estado de stop de KuCoin desconocido.")
        r = self._child(o, s)
        if r:
            return ku_state(r)
        # Triggered but the resulting order is not identifiable: if the coins are gone it sold.
        if self.base_free(o["symbol"]) < D(o["qty"]):
            return st("filled", D(o["qty"]), D(o.get("stop")))
        return st("open")

    def _cancel(self, o):
        sym = {"symbol": X.native(self.kind, o["symbol"])}
        if o["kind"] in CONDITIONAL:
            ok = self._try_cancel("/api/v1/stop-order/" + X.safe_id(o["xid"])) if o.get("xid") else \
                self._try_cancel("/api/v1/stop-order/cancelOrderByClientOid", {**sym, "clientOid": o["cid"]})
            s = self._stop(o)
            if s and str(s.get("status", "")).upper() == "TRIGGERED":
                r = self._child(o, s)
                if r and r.get("active"):
                    self._try_cancel("/api/v1/hf/orders/sync/" + X.safe_id(r["id"]), sym)
                return self._after_cancel(o, False)
            if ok:
                return st("cancelled")
            return self._after_cancel(o, False)
        path = "/api/v1/hf/orders/sync/" + (X.safe_id(o["xid"]) if o.get("xid") else "client-order/" + X.safe_id(o["cid"]))
        return self._after_cancel(o, self._try_cancel(path, sym))


class KuCoinFuturesVenue(_KuCoin):
    kind = "kucoin_futures"
    reads = {("GET", x) for x in ("/api/v1/account-overview", "/api/v2/position", "/api/v2/position/getPositionMode",
                                  "/api/v2/position/getMarginMode", "/api/v1/orders/{}", "/api/v1/orders/byClientOid")}
    writes = {("POST", "/api/v1/orders"), ("DELETE", "/api/v1/orders/{}"), ("DELETE", "/api/v1/orders/client-order/{}"),
              ("POST", "/api/v2/position/changeMarginMode"), ("POST", "/api/v2/changeCrossUserLeverage")}
    tests = {("POST", "/api/v1/orders/test")}

    def _n(self, symbol):
        return X.native(self.kind, symbol)

    def filters(self, symbol):
        s = self._pub("/api/v1/contracts/" + self._n(symbol), ttl=3600)
        if s.get("status") != "Open":
            deny("blocked_risk", f"{symbol} no está disponible en KuCoin Futuros.")
        if s.get("isInverse") or s.get("settleCurrency") != "USDT" or s.get("type") != "FFWCSX" or s.get("expireDate"):
            deny("blocked_unsupported", "Solo se admiten perpetuos USDT de KuCoin.")
        mult = D(s.get("multiplier"))
        return _filters(self.kind, mult * (D(s.get("lotSize")) or 1), s.get("tickSize"), mult, 0, s.get("baseCurrency"),
                        multiplier=txt(mult))

    def _mult(self, symbol):
        return D(self._pub("/api/v1/contracts/" + self._n(symbol), ttl=3600).get("multiplier")) or Decimal(1)

    def price(self, symbol):
        return _price(self._pub(f"/api/v1/mark-price/{self._n(symbol)}/current").get("value"))

    def equity(self, symbol):
        return D((self.call("GET", "/api/v1/account-overview", {"currency": "USDT"}) or {}).get("accountEquity"))

    def position(self, symbol):
        if (self.call("GET", "/api/v2/position/getPositionMode") or {}).get("positionMode") not in (0, "0"):
            deny("blocked_unsupported", "Las operaciones gestionadas requieren modo One-way en KuCoin Futuros.")
        try:
            rows = self.call("GET", "/api/v2/position", {"symbol": self._n(symbol)}) or []
        except Rejected as e:
            if "position does not exist" in str(e).lower():
                return D0
            raise
        rows = [rows] if isinstance(rows, dict) else rows
        return sum((D(r.get("currentQty")) for r in rows), D0) * self._mult(symbol)

    def _mode(self, symbol):
        m = (self.call("GET", "/api/v2/position/getMarginMode", {"symbol": self._n(symbol)}) or {}).get("marginMode")
        if m not in ("ISOLATED", "CROSS"):
            raise TransportError(None, "KuCoin no informó el modo de margen.")
        return m.lower()

    def setup_margin(self, symbol, mode, leverage):
        mode = mode or "isolated"
        self.lev[symbol] = (mode, leverage)
        if self.simulated:
            self.notes.append("margen/apalancamiento de KuCoin simulado")
            return mode
        cur = self._mode(symbol)
        s = self._n(symbol)
        if cur != mode:
            r = self.call("POST", "/api/v2/position/changeMarginMode", {"symbol": s, "marginMode": mode.upper()}) or {}
            if r.get("marginMode") != mode.upper():
                raise TransportError(None, "KuCoin no confirmó el modo de margen.")
        if mode == "cross" and leverage is not None:
            if self.call("POST", "/api/v2/changeCrossUserLeverage", {"symbol": s, "leverage": str(int(leverage))}) is not True:
                raise TransportError(None, "KuCoin no confirmó el apalancamiento.")
        return mode

    def _build(self, o, test=False):
        lots = D(o["qty"]) / self._mult(o["symbol"])
        if lots != lots.to_integral_value() or lots <= 0:
            raise Rejected("La cantidad no es múltiplo del contrato de KuCoin.")
        mode, lev = self.lev.get(o["symbol"], (None, None))
        if mode is None:
            mode = "isolated" if test else self._mode(o["symbol"])
        return build_kucoin_futures({**o, "lots": int(lots), "margin_mode": mode, "leverage": lev}, test)

    def _status(self, o):
        r = self._maybe("/api/v1/orders/" + X.safe_id(o["xid"])) if o.get("xid") else \
            self._maybe("/api/v1/orders/byClientOid", {"clientOid": o["cid"]})
        return ku_state(r, self._mult(o["symbol"])) if r else self._gone(o, 6 * 86400)

    def _cancel(self, o):
        if o.get("xid"):
            ok = self._try_cancel("/api/v1/orders/" + X.safe_id(o["xid"]))
        else:
            ok = self._try_cancel("/api/v1/orders/client-order/" + X.safe_id(o["cid"]), {"symbol": self._n(o["symbol"])})
        return self._after_cancel(o, ok)


# ------------------------------------------------------------------ Coinbase
CB_STATE = {"PENDING": "open", "OPEN": "open", "QUEUED": "open", "CANCEL_QUEUED": "open", "EDIT_QUEUED": "open",
            "FILLED": "filled", "CANCELLED": "cancelled", "EXPIRED": "cancelled", "FAILED": "cancelled"}


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(0, t)))


def cb_pages(get, path, key, params, pages=5):
    out, cur = [], None
    for _ in range(pages):
        r = get("GET", CB + path, {**params, **({"cursor": cur} if cur else {})})
        out += r.get(key) or []
        cur = r.get("cursor")
        if not r.get("has_next") or not cur:
            break
    return out


def cb_balances(get):
    out = {}
    for a in cb_pages(get, "/accounts", "accounts", {"limit": 250}):
        c = a.get("currency")
        if not c or a.get("type") == "ACCOUNT_TYPE_VAULT":
            continue
        free, held = out.get(c, (D0, D0))
        out[c] = (free + D((a.get("available_balance") or {}).get("value")), held + D((a.get("hold") or {}).get("value")))
    return out


def cb_error(r):
    e = r.get("error_response") or {}
    code = next((e[k] for k in ("new_order_failure_reason", "preview_failure_reason", "error")
                 if e.get(k) and not str(e[k]).startswith("UNKNOWN")), "REJECTED")
    return Rejected(f"Coinbase {code} {str(e.get('error_details') or e.get('message') or '')[:140]}".strip(), code)


class CoinbaseSpotVenue(XVenue):
    kind = "coinbase_spot"
    reads = {("GET", CB + x) for x in ("/accounts", "/orders/historical/{}", "/orders/historical/batch")}
    writes = {("POST", CB + "/orders"), ("POST", CB + "/orders/batch_cancel")}
    tests = {("POST", CB + "/orders/preview")}

    def _test(self, m, path, p):
        errs = self.call(m, path, p).get("errs") or []
        if errs:
            raise Rejected("Coinbase " + ", ".join(map(str, errs))[:140], errs[0])

    def _prod(self, symbol, ttl=0):
        try:
            return self._public(f"{CB}/market/products/{X.native(self.kind, symbol)}", ttl=ttl)
        except TransportError as e:
            if e.status in (400, 404):
                deny("blocked_risk", f"{symbol} no existe en Coinbase.")
            raise

    def filters(self, symbol):
        s = self._prod(symbol, 3600)
        if s.get("product_type") != "SPOT" or s.get("status") != "online" or any(
                s.get(k) for k in ("is_disabled", "trading_disabled", "cancel_only", "view_only", "auction_mode")):
            deny("blocked_risk", f"{symbol} no está disponible en Coinbase.")
        return _filters(self.kind, s.get("base_increment"), s.get("price_increment") or s.get("quote_increment"),
                        s.get("base_min_size"), s.get("quote_min_size"), s.get("base_currency_id"), stop_limit=True)

    def price(self, symbol):
        return _price(self._prod(symbol).get("price"))

    def _bal(self, coin):
        return cb_balances(self.call).get(coin, (D0, D0))

    def equity(self, symbol):
        return sum(self._bal(X.split_symbol(self.kind, symbol)[1]), D0)

    def available(self, symbol):
        return self._bal(X.split_symbol(self.kind, symbol)[1])[0]

    def base_free(self, symbol):
        return self._bal(X.split_symbol(self.kind, symbol)[0])[0]

    def _place(self, o):
        m, path, p = self._build(o)
        r = self.call(m, path, p)
        if r.get("success") is False:
            raise cb_error(r)
        s = r.get("success_response") or {}
        if r.get("success") is not True or not s.get("order_id") or s.get("client_order_id") not in (None, "", o["cid"]):
            raise TransportError(None, "Coinbase devolvió una orden inesperada.")
        return self._settle(o, X.safe_id(s["order_id"]))

    def _find(self, o):
        if o.get("xid"):
            try:
                return self.call("GET", f"{CB}/orders/historical/{X.safe_id(o['xid'])}").get("order")
            except Rejected as e:
                if getattr(e, "status", None) == 404:
                    return None
                raise
        rows = cb_pages(self.call, "/orders/historical/batch", "orders",
                        {"product_ids": X.native(self.kind, o["symbol"]),
                         "start_date": iso(float(o.get("created") or 0) - 300), "limit": 250}, 4)
        return next((r for r in rows if r.get("client_order_id") == o["cid"]), None)

    def _state(self, r, o):
        state = CB_STATE.get(r.get("status"))
        if state is None:
            raise TransportError(None, "Estado de orden de Coinbase desconocido.")
        filled = D(r.get("filled_size"))
        px = D(r.get("average_filled_price")) or avg(D(r.get("filled_value")), filled)
        if o["kind"] == "oco":
            stopped = r.get("trigger_status") == "STOP_TRIGGERED" or (
                filled > 0 and px and abs(px - D(o["stop"])) < abs(px - D(o["tp"])))
            return st(state, filled, px, tp_filled=txt(D0 if stopped else filled), hit="stop" if stopped else "tp")
        return st(state, filled, px)

    def _status(self, o):
        r = self._find(o)
        return self._state(r, o) if r else self._gone(o, 10 ** 12)

    def _cancel(self, o):
        xid = o.get("xid")
        if not xid:
            r = self._find(o)
            if not r:
                return st("cancelled")
            xid = r.get("order_id")
        res = (self.call("POST", CB + "/orders/batch_cancel", {"order_ids": [xid]}).get("results") or [{}])[0]
        if not res.get("success") and res.get("failure_reason") == "NOT_ALLOWED_TO_CANCEL":
            raise Rejected("Coinbase: la clave no puede cancelar órdenes.")
        return self._after_cancel({**o, "xid": xid}, bool(res.get("success")))


VENUES = {c.kind: c for c in (BybitSpotVenue, BybitFuturesVenue, KuCoinSpotVenue, KuCoinFuturesVenue, CoinbaseSpotVenue)}


from . import trade_venues as _tv  # noqa: E402
_tv._register_more()

"""Leader watcher feeds for Bybit, KuCoin and Coinbase (read-only)."""
import secrets
from decimal import Decimal
from urllib.parse import quote, urlsplit

from . import xapi as X
from .exchanges import proxy_map
from .trade_spec import txt
from .trade_venues import D, Rejected
from .transport import TransportError
from .watch_feeds import Feed, _avg, _bool, _n, iso_ts
from .ws_client import WSClosed
from .xvenues import BY_MARGIN, BY_STATE, BY_TRIG, CB, CB_STATE, KU_TRIG, bybit_pages, bybit_pos, cb_pages, iso

WS_URLS = {("kucoin_spot", "api.kucoin.com"): "wss://ws-api-spot.kucoin.com/",
           ("kucoin_futures", "api-futures.kucoin.com"): "wss://ws-api-futures.kucoin.com/",
           ("coinbase_spot", "api.coinbase.com"): "wss://advanced-trade-ws-user.coinbase.com"}
for _k in ("bybit_spot", "bybit_futures"):
    for _h, _w in (("api.bybit.com", "stream"), ("api.bytick.com", "stream"), ("api-testnet.bybit.com", "stream-testnet"),
                   ("api-demo.bybit.com", "stream-demo")):
        WS_URLS[(_k, _h)] = f"wss://{_w}.bybit.com/v5/private"

_BY_T = {v: k for k, v in BY_TRIG.items()}
_KU_T = {v: k for k, v in KU_TRIG.items()}


def _cond(side, up):
    """Classify a conditional order by the direction that fires it."""
    return "tp" if up == (side == "SELL") else "stop"


def _ts(v):
    """Epoch in s, ms, us or ns -> seconds."""
    t = float(D(v))
    while t > 1e11:
        t /= 1000
    return t


# ------------------------------------------------------------------ parsers
def bybit_order(r, kind):
    sym = X.canonical(kind, r.get("symbol"))
    if not sym or not r.get("orderId"):
        return None
    side = str(r.get("side", "")).upper()
    st_type = r.get("stopOrderType") or ""
    stop, filled = D(r.get("triggerPrice")), D(r.get("cumExecQty"))
    k = "limit" if r.get("orderType") == "Limit" else "market"
    if "Trailing" in st_type:
        k = "trailing"
    elif "TakeProfit" in st_type:
        k = "tp"
    elif "StopLoss" in st_type:
        k = "stop"
    elif st_type not in ("", "UNKNOWN") and stop > 0:
        d, base = r.get("triggerDirection"), D(r.get("basePrice"))
        if d in (1, 2):
            k = _cond(side, d == 1)
        elif base > 0:
            k = _cond(side, stop > base)
        else:
            k = "stop"
    qty = D(r.get("qty"))
    if r.get("marketUnit") == "quoteCoin":
        qty = filled
    ct = str(r.get("createType") or "")
    return {"id": str(r["orderId"]), "symbol": sym, "side": side, "kind": k, "state": BY_STATE.get(r.get("orderStatus")),
            "qty": _n(qty), "filled": _n(filled), "avg": _n(r.get("avgPrice")) or _avg(D(r.get("cumExecValue")), filled),
            "price": _n(r.get("price")) if k == "limit" else None, "stop": _n(stop) if k in ("stop", "tp") else None,
            "reduce_only": _bool(r.get("reduceOnly")) or _bool(r.get("closeOnTrigger")),
            "close_all": kind == "bybit_futures" and st_type in ("TakeProfit", "StopLoss", "TrailingStop"),
            "trigger": _BY_T.get(r.get("triggerBy")) if k in ("stop", "tp") else None, "cid": r.get("orderLinkId"),
            "foreign": r.get("positionIdx") in (1, 2) or str(r.get("isLeverage")) == "1" or st_type == "MmRateClose"
            or any(x in ct for x in ("Liq", "TakeOver", "Adl", "AdminClosing", "Block", "Settle"))}


def _ku_kind(side, stop, typ):
    if stop in ("up", "down", "loss", "entry"):
        return _cond(side, stop in ("up", "entry"))
    return "limit" if "limit" in str(typ) else "market"


def kucoin_spot_rest(r):
    sym = X.canonical("kucoin_spot", r.get("symbol"))
    if not sym or not r.get("id"):
        return None
    side, filled = str(r.get("side", "")).upper(), D(r.get("dealSize"))
    k = _ku_kind(side, r.get("stop"), r.get("type"))
    if r.get("stop"):
        state = {"NEW": "open", "TRIGGERED": "filled"}.get(str(r.get("status")).upper(), "cancelled")
    else:
        state = "open" if r.get("active") else "filled" if filled > 0 and not r.get("cancelExist") else "cancelled"
    return {"id": str(r["id"]), "symbol": sym, "side": side, "kind": k, "state": state, "qty": _n(r.get("size")),
            "filled": _n(filled), "avg": _avg(D(r.get("dealFunds")), filled),
            "price": _n(r.get("price")) if k == "limit" else None, "stop": _n(r.get("stopPrice")),
            "cid": r.get("clientOid"), "foreign": r.get("tradeType") not in (None, "", "TRADE")}


def kucoin_futures_rest(r, mult):
    sym = X.canonical("kucoin_futures", r.get("symbol"))
    m = mult(r.get("symbol")) if sym else None
    if not m or not r.get("id"):
        return None
    side = str(r.get("side", "")).upper()
    filled = D(r.get("dealSize", r.get("filledSize"))) * m
    k = _ku_kind(side, r.get("stop"), r.get("type"))
    active = r.get("status") == "open" if r.get("status") else bool(r.get("isActive"))
    state = "open" if active else "filled" if filled > 0 and not r.get("cancelExist") else "cancelled"
    return {"id": str(r["id"]), "symbol": sym, "side": side, "kind": k, "state": state, "qty": _n(D(r.get("size")) * m),
            "filled": _n(filled), "avg": _n(r.get("avgDealPrice")) or _avg(D(r.get("dealValue")), filled),
            "price": _n(r.get("price")) if k == "limit" else None, "stop": _n(r.get("stopPrice")),
            "reduce_only": _bool(r.get("reduceOnly")), "close_all": _bool(r.get("closeOrder")),
            "trigger": _KU_T.get(r.get("stopPriceType")), "cid": r.get("clientOid"),
            "foreign": r.get("positionSide") in ("LONG", "SHORT")}


def kucoin_ws(d, kind, m=Decimal(1)):
    sym = X.canonical(kind, d.get("symbol"))
    if not sym or not d.get("orderId"):
        return None
    side, ev = str(d.get("side", "")).upper(), d.get("type")
    u = {"id": str(d["orderId"]), "symbol": sym, "side": side, "cid": d.get("clientOid")}
    tt = d.get("tradeType")
    u["foreign"] = tt not in (None, "", "TRADE", "trade") or d.get("positionSide") in ("LONG", "SHORT")
    if d.get("stop"):
        u.update(kind=_ku_kind(side, d["stop"], ""), qty=_n(D(d.get("size")) * m), stop=_n(d.get("stopPrice")),
                 trigger=_KU_T.get(d.get("stopPriceType")),
                 state={"open": "open", "triggered": "filled", "cancel": "cancelled"}.get(ev))
        if ev == "triggered" and d.get("triggerSuccess") is False:
            u["state"] = "cancelled"
        return u
    u["kind"] = _ku_kind(side, None, d.get("orderType")) if d.get("orderType") else None
    u["state"] = {"filled": "filled", "canceled": "cancelled"}.get(ev, "open")
    u["qty"] = _n(D(d.get("originSize") or d.get("size")) * m)
    if u["kind"] != "market":
        u["price"] = _n(d.get("price"))
    if ev == "match" and d.get("tradeId"):
        u.update(fill_id=str(d["tradeId"]), fill_qty=_n(D(d.get("matchSize")) * m), fill_px=_n(d.get("matchPrice")))
    elif ev in ("filled", "canceled"):
        u["filled"] = _n(D(d.get("filledSize")) * m)
    return u


def _cb_pair(u, tp):
    """A bracket is one exchange order; the watcher sees its take profit as a sibling."""
    sib = {"id": u["id"] + "#tp", "symbol": u["symbol"], "side": u["side"], "kind": "tp", "stop": _n(tp),
           "qty": u.get("qty"), "cid": u.get("cid"), "state": "open" if u.get("state") == "open" else "cancelled"}
    if u.get("state") == "filled" and D(u.get("avg")) > 0 and abs(D(u["avg"]) - D(tp)) < abs(D(u["avg"]) - D(u.get("stop"))):
        u = {**u, "kind": "tp", "stop": _n(tp)}
    return [u, sib]


def coinbase_rest(r):
    sym = X.canonical("coinbase_spot", r.get("product_id"))
    if not sym or not r.get("order_id") or r.get("product_type") not in (None, "", "SPOT"):
        return []
    side = r.get("side")
    name, c = next(iter((r.get("order_configuration") or {}).items()), ("", {}))
    c = c or {}
    filled = D(r.get("filled_size"))
    u = {"id": str(r["order_id"]), "symbol": sym, "side": side, "state": CB_STATE.get(r.get("status")),
         "qty": _n(c.get("base_size")) or _n(filled), "filled": _n(filled),
         "avg": _n(r.get("average_filled_price")) or _avg(D(r.get("filled_value")), filled),
         "cid": r.get("client_order_id"), "foreign": bool(r.get("is_liquidation"))}
    if "bracket" in name:
        u.update(kind="stop", stop=_n(c.get("stop_trigger_price")))
        return _cb_pair(u, c.get("limit_price"))
    if "stop" in name:
        u.update(kind=_cond(side, c.get("stop_direction") == "STOP_DIRECTION_STOP_UP"), stop=_n(c.get("stop_price")))
    elif "market" in name:
        u["kind"] = "market"
    else:
        u.update(kind="limit", price=_n(c.get("limit_price")))
    return [u]


def coinbase_ws(o):
    sym = X.canonical("coinbase_spot", o.get("product_id"))
    if not sym or not o.get("order_id") or o.get("product_type") not in (None, "", "SPOT"):
        return []
    t = str(o.get("order_type", "")).upper().replace(" ", "_")
    filled = D(o.get("cumulative_quantity"))
    u = {"id": str(o["order_id"]), "symbol": sym, "side": o.get("order_side"), "state": CB_STATE.get(o.get("status")),
         "filled": _n(filled), "avg": _n(o.get("avg_price")) or _avg(D(o.get("filled_value")), filled),
         "cid": o.get("client_order_id")}
    if t == "MARKET":
        u.update(kind="market", qty=_n(filled))
        return [u]
    u["qty"] = _n(filled + D(o.get("leaves_quantity")))
    if "BRACKET" in t or "TAKE_PROFIT" in t:
        u.update(kind="stop", stop=_n(o.get("stop_price")))
        return _cb_pair(u, o.get("limit_price"))
    if "STOP" in t:
        u.update(kind="stop", stop=_n(o.get("stop_price")))
    else:
        u.update(kind="limit", price=_n(o.get("limit_price")))
    return [u]


# ------------------------------------------------------------------ feeds
class _XFeed(Feed):
    ping_every = 0

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.pinged, self.backlog = 0, []

    def _start(self, watcher):
        now, s = self.clock(), watcher.st["started"]
        return max(s, (self.since or s) - 120, now - 86400 + 60)

    def _syms(self, watcher):
        return sorted(set(self.symbols) | set(watcher.st["pos"]) | {o["symbol"] for o in self._tracked(watcher)})

    def _ping(self):
        pass

    def _wait(self, pred):
        def keep(m):
            if pred(m):
                return True
            self.backlog.append(m)
            return False
        return self._await(keep)

    def _lookup(self, path, params=None):
        try:
            return self.get("GET", path, params)
        except Rejected:
            return None

    def receive(self, timeout=1.0):
        if self.backlog:
            m = self.backlog.pop(0)
            return [u for u in self.parse(m) if u]
        if self.ping_every and self.clock() - self.pinged >= self.ping_every:
            self._ping()
            self.pinged = self.clock()
        try:
            return super().receive(timeout)
        except (TransportError, Rejected):
            raise WSClosed("lookup failed")

    def subscribe(self):
        self.backlog = []
        super().subscribe()
        self.pinged = self.clock()


class _BybitFeed(_XFeed):
    cat, ping_every = "", 20
    reads = {("GET", "/v5/order/realtime"), ("GET", "/v5/order/history")}

    def _scope(self):
        return {"category": self.cat, **({"settleCoin": "USDT"} if self.cat == "linear" else {})}

    def poll(self, watcher):
        rows = {r["orderId"]: r for r in bybit_pages(self.get, "/v5/order/realtime", {**self._scope(), "limit": 50})}
        if watcher.started:
            start = self._start(watcher)
            for r in bybit_pages(self.get, "/v5/order/history", {**self._scope(), "startTime": int(start * 1000), "limit": 50}, 4):
                rows[r["orderId"]] = r
            for o in self._tracked(watcher):
                if o["id"] not in rows:
                    q = {"category": self.cat, "symbol": o["symbol"], "orderId": o["id"]}
                    hit = []
                    for path in ("/v5/order/realtime", "/v5/order/history"):
                        hit = (self._lookup(path, q) or {}).get("list") or []
                        if hit:
                            break
                    rows[o["id"]] = hit[0] if hit else {"orderId": o["id"], "symbol": o["symbol"], "side": o["side"],
                                                        "orderStatus": "Cancelled"}
            self.since = self.clock()
        ordered = sorted(rows.values(), key=lambda r: _ts(r.get("updatedTime") or r.get("createdTime")))
        return [u for u in (bybit_order(r, self.kind) for r in ordered) if u]

    def _subscribe(self):
        key, secret = self.v._creds(self.v._env())
        self._open()
        exp = int((self.clock() + 10) * 1000)
        self.ws.send({"op": "auth", "args": [key, exp, X.bybit_sign(secret, f"GET/realtime{exp}")]})
        if not self._wait(lambda m: m.get("op") == "auth").get("success"):
            raise WSClosed("auth refused")
        self.ws.send({"op": "subscribe", "args": ["order." + self.cat]})
        if not self._wait(lambda m: m.get("op") == "subscribe").get("success"):
            raise WSClosed("subscription refused")

    def _ping(self):
        self.ws.send({"op": "ping"})

    def parse(self, m):
        if not str(m.get("topic", "")).startswith("order"):
            return []
        return [bybit_order(r, self.kind) for r in m.get("data") or [] if r.get("category", self.cat) == self.cat]


class BybitSpotFeed(_BybitFeed):
    cat = "spot"

    def positions(self):
        return None


class BybitFuturesFeed(_BybitFeed):
    cat = "linear"
    reads = _BybitFeed.reads | {("GET", "/v5/position/list"), ("GET", "/v5/account/info")}

    def positions(self):
        out = {}
        for p in bybit_pages(self.get, "/v5/position/list", {**self._scope(), "limit": 200}):
            s = X.canonical(self.kind, p.get("symbol"))
            if s and D(p.get("size")):
                out[s] = txt(D(out.get(s)) + bybit_pos(p))
        return out

    def margin_info(self, sym):
        rows = self.get("GET", "/v5/position/list", {"category": "linear", "symbol": sym}).get("list") or [{}]
        mode = BY_MARGIN.get(self.get("GET", "/v5/account/info").get("marginMode"))
        return max(1, int(D(rows[0].get("leverage")))), mode


class _KuCoinFeed(_XFeed):
    topics = ()
    ping_every = 15

    def _subscribe(self):
        r = self.get("POST", "/api/v1/bullet-private") or {}
        srv = (r.get("instanceServers") or [{}])[0]
        ep = str(srv.get("endpoint") or "")
        u = urlsplit(ep)
        if not r.get("token") or u.scheme != "wss" or not (u.hostname or "").endswith(".kucoin.com"):
            raise WSClosed("no stream token")
        env = self.v._env()
        url = f"{ep}?token={quote(r['token'], safe='')}&connectId={secrets.token_hex(8)}"
        self.ws = self.connect(url, proxy=env.get("BINANCE_PROXY_URL") if proxy_map(env) else None)
        self.alive = self.opened = self.clock()
        self.ping_every = max(5, min(30, (srv.get("pingInterval") or 18000) / 1000 * 0.8))
        self._wait(lambda m: m.get("type") == "welcome")
        for i, t in enumerate(self.topics):
            sid = f"z{i}"
            self.ws.send({"id": sid, "type": "subscribe", "topic": t, "privateChannel": True, "response": True})
            if self._wait(lambda m: m.get("id") == sid and m.get("type") in ("ack", "error")).get("type") != "ack":
                raise WSClosed("subscription refused")

    def _ping(self):
        self.ws.send({"id": str(int(self.clock() * 1000)), "type": "ping"})

    def _data(self, m):
        if m.get("type") == "error":
            raise WSClosed("stream error")
        d = m.get("data")
        return d if m.get("type") == "message" and isinstance(d, dict) else None


class KuCoinSpotFeed(_KuCoinFeed):
    topics = ("/spotMarket/tradeOrdersV2", "/spotMarket/advancedOrders")
    reads = {("POST", "/api/v1/bullet-private")} | {("GET", x) for x in (
        "/api/v1/hf/orders/active/symbols", "/api/v1/hf/orders/active", "/api/v1/hf/orders/done",
        "/api/v1/hf/orders/{}", "/api/v1/stop-order", "/api/v1/stop-order/{}")}

    def get(self, method, path, params=None):
        return _templated(self, method, path, params)

    def positions(self):
        return None

    def poll(self, watcher):
        stops = (self.get("GET", "/api/v1/stop-order", {"pageSize": 100}) or {}).get("items") or []
        rows = {r["id"]: r for r in stops}
        active = (self.get("GET", "/api/v1/hf/orders/active/symbols") or {}).get("symbols") or []
        for s in active:
            if X.canonical(self.kind, s):
                for r in self.get("GET", "/api/v1/hf/orders/active", {"symbol": s}) or []:
                    rows[r["id"]] = r
        if watcher.started:
            start = int(self._start(watcher) * 1000)
            for s in self._syms(watcher):
                n = X.native(self.kind, s)
                for r in (self.get("GET", "/api/v1/hf/orders/done", {"symbol": n, "startAt": start, "limit": 100}) or {}).get("items") or []:
                    rows[r["id"]] = r
            for o in self._tracked(watcher):
                if o["id"] in rows:
                    continue
                r = self._lookup("/api/v1/hf/orders/" + X.safe_id(o["id"]), {"symbol": X.native(self.kind, o["symbol"])})
                if not r and o["kind"] in ("stop", "tp"):
                    r = self._lookup("/api/v1/stop-order/" + X.safe_id(o["id"]))
                rows[o["id"]] = r or {"id": o["id"], "symbol": X.native(self.kind, o["symbol"]), "side": o["side"], "active": False}
            self.since = self.clock()
        ordered = sorted(rows.values(), key=lambda r: _ts(r.get("lastUpdatedAt") or r.get("createdAt")))
        return [u for u in map(kucoin_spot_rest, ordered) if u]

    def parse(self, m):
        d = self._data(m)
        return [kucoin_ws(d, self.kind)] if d else []


def _templated(feed, method, path, params):
    from .security import deny
    from .xvenues import template
    feed.v._guard()
    if (method, path) not in feed.reads and (method, template(path)) not in feed.reads:
        deny("blocked_allowlist", f"Endpoint no permitido para el vigilante: {method} {path}.")
    return feed.v._send(method, path, dict(params or {}))


class KuCoinFuturesFeed(_KuCoinFeed):
    topics = ("/contractMarket/tradeOrders", "/contractMarket/advancedOrders")
    reads = {("POST", "/api/v1/bullet-private")} | {("GET", x) for x in (
        "/api/v1/positions", "/api/v1/orders", "/api/v1/stopOrders", "/api/v1/recentDoneOrders", "/api/v1/orders/{}")}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.mults = {}

    def get(self, method, path, params=None):
        return _templated(self, method, path, params)

    def mult(self, native):
        if native not in self.mults:
            r = self.v._public("/api/v1/contracts/active", ttl=3600)
            for c in r.get("data") or []:
                if c.get("settleCurrency") == "USDT" and not c.get("isInverse") and D(c.get("multiplier")) > 0:
                    self.mults[c.get("symbol")] = D(c["multiplier"])
            self.mults.setdefault(native, None)
        return self.mults[native]

    def _pos(self):
        return self.get("GET", "/api/v1/positions") or []

    def positions(self):
        out = {}
        for p in self._pos():
            s = X.canonical(self.kind, p.get("symbol"))
            m = self.mult(p["symbol"]) if s else None
            if m and D(p.get("currentQty")):
                out[s] = txt(D(out.get(s)) + D(p["currentQty"]) * m)
        return out

    def margin_info(self, sym):
        n = X.native(self.kind, sym)
        p = next((p for p in self._pos() if p.get("symbol") == n), {})
        if not p:
            return 1, None
        cross = p.get("marginMode") == "CROSS" or p.get("crossMode") is True
        return max(1, int(D(p.get("leverage")))), "cross" if cross else "isolated"

    def poll(self, watcher):
        rows = {}
        for r in (self.get("GET", "/api/v1/stopOrders", {"pageSize": 200}) or {}).get("items") or []:
            rows[str(r["id"])] = {**r, "status": "open"}
        for r in (self.get("GET", "/api/v1/orders", {"status": "active", "pageSize": 200}) or {}).get("items") or []:
            rows[str(r["id"])] = r
        if watcher.started:
            start = self._start(watcher)
            for r in self.get("GET", "/api/v1/recentDoneOrders") or []:
                if _ts(r.get("endAt") or r.get("updatedAt") or r.get("createdAt")) >= start:
                    rows[str(r["id"])] = r
            for o in self._tracked(watcher):
                if o["id"] not in rows:
                    rows[o["id"]] = self._lookup("/api/v1/orders/" + X.safe_id(o["id"])) or {
                        "id": o["id"], "symbol": X.native(self.kind, o["symbol"]), "side": o["side"], "status": "done"}
            self.since = self.clock()
        ordered = sorted(rows.values(), key=lambda r: _ts(r.get("updatedAt") or r.get("createdAt")))
        return [u for u in (kucoin_futures_rest(r, self.mult) for r in ordered) if u]

    def parse(self, m):
        d = self._data(m)
        if not d or not X.canonical(self.kind, d.get("symbol")):
            return []
        mult = self.mult(d["symbol"])
        return [kucoin_ws(d, self.kind, mult)] if mult else []


class CoinbaseSpotFeed(_XFeed):
    reads = {("GET", CB + "/orders/historical/batch"), ("GET", CB + "/orders/historical/{}")}

    def get(self, method, path, params=None):
        return _templated(self, method, path, params)

    def positions(self):
        return None

    def _list(self, **q):
        return cb_pages(self.get, "/orders/historical/batch", "orders", {"limit": 250, **q}, 4)

    def poll(self, watcher):
        rows = {r["order_id"]: r for r in self._list(order_status="OPEN")}
        if watcher.started:
            for r in self._list(start_date=iso(self._start(watcher))):
                rows[r["order_id"]] = r
            for o in self._tracked(watcher):
                oid = o["id"].split("#")[0]
                if oid not in rows:
                    rows[oid] = (self._lookup(f"{CB}/orders/historical/{X.safe_id(oid)}") or {}).get("order") or {
                        "order_id": oid, "product_id": X.native(self.kind, o["symbol"]), "side": o["side"], "status": "CANCELLED"}
            self.since = self.clock()
        out = []
        for r in sorted(rows.values(), key=lambda r: r.get("last_fill_time") or r.get("created_time") or ""):
            ups = coinbase_rest(r)
            if len(ups) == 1 and r.get("status") == "CANCELLED":
                ups.append({"id": ups[0]["id"] + "#tp", "state": "cancelled"})
            out += ups
        return out

    def _subscribe(self):
        from . import es256
        key, secret = self.v._creds(self.v._env())
        token = es256.jwt(key, es256.load_key(secret), None, self.clock())
        self._open()
        self.ws.send({"type": "subscribe", "channel": "heartbeats"})
        self.ws.send({"type": "subscribe", "channel": "user", "jwt": token})
        m = self._wait(lambda m: m.get("type") == "error" or m.get("channel") == "user")
        if m.get("type") == "error":
            raise WSClosed("subscription refused")
        self.backlog.append(m)

    def parse(self, m):
        if m.get("type") == "error":
            raise WSClosed("stream error")
        if m.get("channel") != "user":
            return []
        out = []
        for e in m.get("events") or []:
            for o in e.get("orders") or []:
                ups = coinbase_ws(o)
                # Fills of orders created before watching began are baseline.
                if e.get("type") == "snapshot" and self.started and iso_ts(o.get("creation_time")) < int(self.started):
                    ups = [{k: v for k, v in u.items() if k not in ("filled", "avg")} for u in ups]
                out += ups
        return out


FEEDS = {"bybit_spot": BybitSpotFeed, "bybit_futures": BybitFuturesFeed, "kucoin_spot": KuCoinSpotFeed,
         "kucoin_futures": KuCoinFuturesFeed, "coinbase_spot": CoinbaseSpotFeed}


from . import watch_feeds as _wf  # noqa: E402
_wf._register_more()

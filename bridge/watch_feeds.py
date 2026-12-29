"""Read-only account feeds for the leader watcher: WebSocket streams with a REST fallback.

Each feed turns exchange messages into normalized order updates for LeaderWatcher. Feeds have
their own allowlist of read endpoints (plus the calls that open a user stream) and can never
place, change or cancel an order.
"""
import base64
import calendar
import hashlib
import hmac
import json
import time
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

from .exchanges import USER_AGENT, proxy_map
from .security import deny
from .trade_spec import D0, txt
from .trade_venues import D, Rejected
from .transport import TransportError
from .ws_client import WebSocket, WSClosed

WS_URLS = {
    ("binance_futures", "fapi.binance.com"): "wss://fstream.binance.com/private/ws?listenKey={key}&events=ORDER_TRADE_UPDATE/ALGO_UPDATE",
    ("binance_futures", "testnet.binancefuture.com"): "wss://fstream.binancefuture.com/ws/{key}",
    ("binance_futures", "demo-fapi.binance.com"): "wss://demo-fstream.binance.com/private/ws?listenKey={key}&events=ORDER_TRADE_UPDATE/ALGO_UPDATE",
    ("binance_spot", "testnet.binance.vision"): "wss://ws-api.testnet.binance.vision/ws-api/v3",
    ("binance_spot", "api1.testnet.binance.vision"): "wss://ws-api.testnet.binance.vision/ws-api/v3",
    ("binance_spot", "demo-api.binance.com"): "wss://demo-ws-api.binance.com/ws-api/v3",
    ("kraken_spot", "api.kraken.com"): "wss://ws-auth.kraken.com/v2",
    ("kraken_futures", "futures.kraken.com"): "wss://futures.kraken.com/ws/v1",
    ("kraken_futures", "demo-futures.kraken.com"): "wss://demo-futures.kraken.com/ws/v1",
}
for _h in ("api.binance.com", "api1.binance.com", "api2.binance.com", "api3.binance.com", "api4.binance.com", "api-gcp.binance.com"):
    WS_URLS[("binance_spot", _h)] = "wss://ws-api.binance.com:443/ws-api/v3"


def _n(v):
    d = D(v)
    return txt(d) if d > 0 else None


def _avg(cost, qty):
    return txt((cost / qty).quantize(Decimal("0.000000000001"))) if qty > 0 and cost > 0 else None


def _bool(v):
    return v is True or (isinstance(v, str) and v.lower() == "true")


def iso_ts(s):
    try:
        return calendar.timegm(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


# ------------------------------------------------------------------ Binance parsers
B_STATE = {"NEW": "open", "PARTIALLY_FILLED": "open", "PENDING_NEW": "open", "FILLED": "filled",
           "CANCELED": "cancelled", "EXPIRED": "cancelled", "EXPIRED_IN_MATCH": "cancelled", "REJECTED": "cancelled"}
B_TRIG = {"MARK_PRICE": "mark", "CONTRACT_PRICE": "last"}


def _b_kind(t):
    t = str(t or "")
    if t.startswith("TRAILING"):
        return "trailing"
    if t.startswith("STOP"):
        return "stop"
    if t.startswith("TAKE_PROFIT"):
        return "tp"
    return "limit" if t.startswith("LIMIT") else "market"


def _binance(oid, sym, side, typ, status, qty, filled, avg, price, stop, cid, cb=None, ro=False, cp=False, wt=None, ps=None):
    kind = _b_kind(typ)
    if cb and kind == "stop":
        kind = "trailing"
    cid = str(cid or "")
    return {"id": f"{sym}:{oid}", "symbol": sym, "side": side, "kind": kind, "state": B_STATE.get(status),
            "qty": _n(qty), "filled": _n(filled), "avg": _n(avg), "price": _n(price), "stop": _n(stop),
            "callback": cb, "reduce_only": _bool(ro), "close_all": _bool(cp), "trigger": B_TRIG.get(wt), "cid": cid,
            # Hedge mode and liquidations are not copied.
            "foreign": ps in ("LONG", "SHORT") or cid.startswith(("autoclose-", "adl_autoclose"))}


def binance_futures_rest(r):
    filled, quote = D(r.get("executedQty")), D(r.get("cumQuote"))
    return _binance(r.get("orderId"), r.get("symbol"), r.get("side"), r.get("origType") or r.get("type"), r.get("status"),
                    r.get("origQty"), r.get("executedQty"), r.get("avgPrice") if D(r.get("avgPrice")) else _avg(quote, filled),
                    r.get("price"), r.get("stopPrice"), r.get("clientOrderId"), _n(r.get("priceRate")),
                    r.get("reduceOnly"), r.get("closePosition"), r.get("workingType"), r.get("positionSide"))


def binance_futures_ws(o):
    return _binance(o.get("i"), o.get("s"), o.get("S"), o.get("ot") or o.get("o"), o.get("X"), o.get("q"), o.get("z"),
                    o.get("ap"), o.get("p"), o.get("sp"), o.get("c"), _n(o.get("cr")), o.get("R"), o.get("cp"),
                    o.get("wt"), o.get("ps"))


def _algo(aid, sym, side, typ, status, qty, stop, price, cid, actual, ro, cp, wt, ps, cb):
    u = _binance(aid, sym, side, typ, "NEW", qty, None, None, price, stop, cid, _n(cb), ro, cp, wt, ps)
    u["id"] = f"a:{aid}"
    if status in ("NEW", "TRIGGERING"):
        u["state"] = "open"
    elif status in ("TRIGGERED", "FINISHED"):
        u["state"] = "filled"  # the fill itself arrives on the order it created
    else:
        u["state"] = "cancelled"
    if actual not in (None, "", "0", 0):
        u["link"] = f"{sym}:{actual}"
    return u


def binance_algo_rest(r):
    return _algo(r.get("algoId"), r.get("symbol"), r.get("side"), r.get("orderType"), r.get("algoStatus"), r.get("quantity"),
                 r.get("triggerPrice"), r.get("price"), r.get("clientAlgoId"), r.get("actualOrderId"), r.get("reduceOnly"),
                 r.get("closePosition"), r.get("workingType"), r.get("positionSide"), r.get("callbackRate"))


def binance_algo_ws(o):
    return _algo(o.get("aid"), o.get("s"), o.get("S"), o.get("o"), o.get("X"), o.get("q"), o.get("tp"), o.get("p"),
                 o.get("caid"), o.get("ai"), o.get("R"), o.get("cp"), o.get("wt"), o.get("ps"), o.get("cr"))


def _bips(v):
    return txt(D(v) / 100) if D(v) > 0 else None


def binance_spot_rest(r):
    return _binance(r.get("orderId"), r.get("symbol"), r.get("side"), r.get("type"), r.get("status"), r.get("origQty"),
                    r.get("executedQty"), _avg(D(r.get("cummulativeQuoteQty")), D(r.get("executedQty"))), r.get("price"),
                    r.get("stopPrice"), r.get("origClientOrderId") or r.get("clientOrderId"), _bips(r.get("trailingDelta")))


def binance_spot_ws(e):
    return _binance(e.get("i"), e.get("s"), e.get("S"), e.get("o"), e.get("X"), e.get("q"), e.get("z"),
                    _avg(D(e.get("Z")), D(e.get("z"))), e.get("p"), e.get("P"), e.get("C") or e.get("c"), _bips(e.get("d")))


# ------------------------------------------------------------------ Kraken parsers
def _k_kind(t):
    t = str(t or "")
    if not t:
        return None
    if t.startswith("trailing"):
        return "trailing"
    if t.startswith("stop") or t == "stp":
        return "stop"
    if t.startswith("take"):
        return "tp"
    return "limit" if t in ("limit", "lmt", "post", "iceberg") else "market"


KS_STATE = {"pending": "open", "open": "open", "closed": "filled", "canceled": "cancelled", "expired": "cancelled",
            "pending_new": "open", "new": "open", "partially_filled": "open", "filled": "filled"}


def kraken_spot_rest(oid, r, symbol):
    d = r.get("descr") or {}
    kind = _k_kind(d.get("ordertype"))
    raw = str(d.get("price") or "")
    u = {"id": oid, "symbol": symbol(d.get("pair")), "side": str(d.get("type", "")).upper(), "kind": kind,
         "state": KS_STATE.get(r.get("status")), "qty": _n(r.get("vol")), "filled": _n(r.get("vol_exec")),
         "avg": _avg(D(r.get("cost")), D(r.get("vol_exec"))), "cid": r.get("cl_ord_id"),
         "reduce_only": _bool(r.get("reduce_only")), "foreign": D(d.get("leverage")) > 0}
    if kind == "limit":
        u["price"] = _n(raw)
    elif kind == "trailing":
        u["callback"] = _n(raw.strip("+-%")) if raw.endswith("%") else None
    elif kind in ("stop", "tp"):
        u["stop"] = _n(r.get("stopprice")) or (_n(raw) if raw[:1].isdigit() else None)
    return u


def kraken_spot_ws(e, symbol):
    if e.get("group_role") == "template" or not e.get("order_id"):
        return None
    kind = _k_kind(e.get("order_type"))
    u = {"id": e["order_id"], "symbol": symbol(e["symbol"]) if e.get("symbol") else None,
         "side": str(e.get("side") or "").upper() or None, "kind": kind, "state": KS_STATE.get(e.get("order_status")),
         "qty": _n(e.get("order_qty")), "filled": _n(e.get("cum_qty")), "avg": _n(e.get("avg_price")),
         "cid": e.get("cl_ord_id"), "foreign": bool(e.get("margin"))}
    if "reduce_only" in e:
        u["reduce_only"] = bool(e["reduce_only"])
    if kind in (None, "limit") and e.get("limit_price_type", "static") == "static":
        u["price"] = _n(e.get("limit_price"))
    t = e.get("triggers") or {}
    if t.get("reference") in ("last", "index"):
        u["trigger"] = t["reference"]
    if kind == "trailing":
        if t.get("price_type") == "pct":
            u["callback"] = _n(abs(D(t.get("price"))))
    elif t:
        u["stop"] = _n(t.get("actual_price")) or (_n(t.get("price")) if t.get("price_type", "static") == "static" else None)
    return u


def _kf_symbol(s):
    s = str(s or "").upper()
    return s if s.startswith("PF_") else None


def _kf_trig(v):
    v = {"spot": "index"}.get(v, v)
    return v if v in ("mark", "last", "index") else None


def kraken_futures_rest(r):
    sym = _kf_symbol(r.get("symbol"))
    if not sym:
        return None
    kind = _k_kind(r.get("orderType"))
    cb = None
    if kind == "trailing" and str(r.get("trailingStopDeviationUnit", "")).upper() == "PERCENT":
        cb = _n(r.get("trailingStopMaxDeviation"))
    return {"id": r.get("order_id"), "symbol": sym, "side": str(r.get("side", "")).upper(), "kind": kind, "state": "open",
            "qty": _n(D(r.get("unfilledSize")) + D(r.get("filledSize"))), "price": _n(r.get("limitPrice")),
            "stop": _n(r.get("stopPrice")), "callback": cb, "reduce_only": _bool(r.get("reduceOnly")),
            "trigger": _kf_trig(r.get("triggerSignal")), "cid": r.get("cliOrdId")}


def kraken_futures_ws(o):
    sym = _kf_symbol(o.get("instrument"))
    if not sym:
        return None
    kind = _k_kind(o.get("type"))
    t = o.get("trailing_stop_options") or {}
    return {"id": o.get("order_id"), "symbol": sym, "side": "BUY" if o.get("direction") == 0 else "SELL", "kind": kind,
            "state": "open", "qty": _n(D(o.get("qty")) + D(o.get("filled"))), "price": _n(o.get("limit_price")),
            "stop": _n(o.get("stop_price")), "callback": _n(t.get("max_deviation")) if t.get("unit") == "percent" else None,
            "reduce_only": _bool(o.get("reduce_only")), "trigger": _kf_trig(o.get("triggerSignal")), "cid": o.get("cli_ord_id")}


def kraken_futures_fill(f):
    sym = _kf_symbol(f.get("instrument") or f.get("symbol"))
    if not sym or not f.get("fill_id"):
        return None
    side = ("BUY" if f["buy"] else "SELL") if "buy" in f else str(f.get("side", "")).upper()
    ftype = f.get("fill_type") or f.get("fillType")
    u = {"id": f.get("order_id"), "symbol": sym, "side": side, "fill_id": f["fill_id"],
         "fill_qty": _n(f.get("qty", f.get("size"))), "fill_px": _n(f.get("price")),
         "cid": f.get("cli_ord_id") or f.get("cliOrdId"),
         "foreign": ftype in ("liquidation", "assignee", "assignor", "unwindBankrupt", "unwindCounterparty")}
    if "remaining_order_qty" in f and D(f["remaining_order_qty"]) == 0:
        u["state"] = "filled"
    return u


# ------------------------------------------------------------------ feeds
class Feed:
    reads = ()

    def __init__(self, venue, symbols=(), connect=WebSocket, clock=time.time):
        self.v, self.kind, self.symbols = venue, venue.kind, sorted(symbols)
        self.connect, self.clock = connect, clock
        self.ws, self.alive, self.opened = None, 0, 0
        self.since = None

    def get(self, method, path, params=None):
        self.v._guard()
        if (method, path) not in self.reads:
            deny("blocked_allowlist", f"Endpoint no permitido para el vigilante: {method} {path}.")
        return self.v._send(method, path, dict(params or {}))

    # The watcher reads equity and prices through the feed, so margin_info lives here too.
    def __getattr__(self, name):
        if name in ("v", "place", "cancel", "setup_margin", "call"):
            raise AttributeError(name)
        return getattr(self.v, name)

    def _open(self, **kw):
        env = self.v._env()
        url = WS_URLS.get((self.kind, urlsplit(self.v._base(env)).hostname))
        if not url:
            raise WSClosed("no stream for this host")
        proxy = env.get("BINANCE_PROXY_URL") if proxy_map(env) else None
        self.ws = self.connect(url.format(**kw), proxy=proxy)
        self.alive = self.opened = self.clock()

    def _recv(self, timeout):
        raw = self.ws.recv(timeout)
        if raw is None:
            return None
        self.alive = self.clock()
        try:
            m = json.loads(raw)
        except ValueError:
            return {}
        return m if isinstance(m, dict) else {}

    def _await(self, pred):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            m = self._recv(1.0)
            if m and pred(m):
                return m
        raise WSClosed("subscription timed out")

    def subscribe(self):
        self.v._guard()
        try:
            self._subscribe()
        except Exception:
            self.close()
            raise

    def close(self):
        if self.ws:
            self.ws.close()
        self.ws = None

    def receive(self, timeout=1.0):
        if self.clock() - self.opened > 23 * 3600 or self.clock() - self.alive > 600:
            raise WSClosed("stale stream")
        m = self._recv(timeout)
        return [u for u in self.parse(m) if u] if m else []

    def _tracked(self, watcher):
        return [o for o in watcher.st["orders"].values() if o["state"] == "open"]


class _BinanceFeed(Feed):
    def _orders(self, watcher):
        now = self.clock()
        start = max(watcher.st["started"] or now, (self.since or watcher.st["started"] or now) - 120)
        start = max(start, now - 6 * 86400)
        live = self.get("GET", self.P + "openOrders")
        rows = {(r["symbol"], r["orderId"]): r for r in live}
        syms = set(self.symbols) | set(watcher.st["pos"]) | {o["symbol"] for o in self._tracked(watcher)}
        if watcher.started:
            for s in sorted(syms):
                for r in self.get("GET", self.P + "allOrders", {"symbol": s, "startTime": int(start * 1000), "limit": 500}):
                    rows[(r["symbol"], r["orderId"])] = r
            for o in self._tracked(watcher):  # older resting orders that left the book
                if o["id"].startswith("a:"):
                    continue
                key = (o["symbol"], int(o["id"].split(":")[1]))
                if key not in rows:
                    try:
                        rows[key] = self.get("GET", self.P + "order", {"symbol": key[0], "orderId": key[1]})
                    except Rejected:
                        rows[key] = {"symbol": key[0], "orderId": key[1], "side": o["side"], "status": "CANCELED"}
        out = [self.rest(r) for r in sorted(rows.values(), key=lambda r: r.get("updateTime") or r.get("time") or 0)]
        self.since = now
        return out


class BinanceFuturesFeed(_BinanceFeed):
    P = "/fapi/v1/"
    reads = {("GET", "/fapi/v1/" + x) for x in ("openOrders", "allOrders", "order", "openAlgoOrders", "algoOrder")} | \
        {("GET", "/fapi/v2/account")}
    rest = staticmethod(binance_futures_rest)

    def _account(self):
        return self.get("GET", "/fapi/v2/account").get("positions", [])

    def positions(self):
        out = {}
        for p in self._account():
            if D(p.get("positionAmt")):
                out[p["symbol"]] = txt(D(out.get(p["symbol"])) + D(p["positionAmt"]))
        return out

    def margin_info(self, sym):
        p = next((p for p in self._account() if p.get("symbol") == sym), {})
        return int(D(p.get("leverage")) or 1), ("isolated" if _bool(p.get("isolated")) else "cross") if p else None

    def poll(self, watcher):
        algos = [binance_algo_rest(r) for r in self.get("GET", self.P + "openAlgoOrders")]
        ids = {u["id"] for u in algos}
        for o in self._tracked(watcher):
            if o["id"].startswith("a:") and o["id"] not in ids:
                try:
                    algos.append(binance_algo_rest(self.get("GET", self.P + "algoOrder", {"algoId": o["id"][2:]})))
                except Rejected:
                    algos.append({"id": o["id"], "state": "cancelled"})
        return algos + self._orders(watcher)

    def _subscribe(self):
        env = self.v._env()
        key, _ = self.v._creds(env)
        status, r, _ = self.v.http("POST", self.v._base(env) + "/fapi/v1/listenKey",
                                   {"X-MBX-APIKEY": key, "User-Agent": USER_AGENT}, b"", proxy_map(env))
        if status != 200 or not isinstance(r, dict) or not r.get("listenKey"):
            raise WSClosed("no listen key")
        self._open(key=r["listenKey"])

    def receive(self, timeout=1.0):
        if self.clock() - self.opened > 3000:  # listen keys last an hour
            raise WSClosed("renew listen key")
        return super().receive(timeout)

    def parse(self, m):
        m = m.get("data") if isinstance(m.get("data"), dict) else m
        e = m.get("e")
        if e == "listenKeyExpired":
            raise WSClosed("listen key expired")
        if e == "ORDER_TRADE_UPDATE":
            return [binance_futures_ws(m.get("o") or {})]
        if e == "ALGO_UPDATE":
            return [binance_algo_ws(m.get("o") or {})]
        return []


class BinanceSpotFeed(_BinanceFeed):
    P = "/api/v3/"
    reads = {("GET", "/api/v3/" + x) for x in ("openOrders", "allOrders", "order")}
    rest = staticmethod(binance_spot_rest)

    def positions(self):
        return None

    def poll(self, watcher):
        return self._orders(watcher)

    def _subscribe(self):
        key, secret = self.v._creds(self.v._env())
        self._open()
        p = {"apiKey": key, "timestamp": int(self.clock() * 1000)}
        p["signature"] = hmac.new(secret.encode(), urlencode(sorted(p.items())).encode(), hashlib.sha256).hexdigest()
        self.ws.send({"id": "zapi", "method": "userDataStream.subscribe.signature", "params": p})
        if self._await(lambda m: m.get("id") == "zapi").get("status") != 200:
            raise WSClosed("subscription refused")

    def parse(self, m):
        e = m.get("event") if isinstance(m.get("event"), dict) else m
        if e.get("e") in ("eventStreamTerminated", "serverShutdown"):
            raise WSClosed("stream ended")
        return [binance_spot_ws(e)] if e.get("e") == "executionReport" else []


class KrakenSpotFeed(Feed):
    P = "/0/private/"
    reads = {("POST", "/0/private/" + x) for x in ("OpenOrders", "ClosedOrders", "QueryOrders", "GetWebSocketsToken")}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.names = {}

    def _load(self):
        for key, p in (self.v._public("/0/public/AssetPairs", ttl=3600).get("result") or {}).items():
            alt, ws = p.get("altname", key), p.get("wsname") or ""
            mine = next((s for s in self.symbols if s in (key, alt, ws)), alt)
            for n in (key, alt, ws, ws.replace("XBT", "BTC").replace("XDG", "DOGE")):
                if n:
                    self.names[n] = mine

    def symbol(self, s):
        if s and s not in self.names and not self.names:
            self._load()
        return self.names.get(s) or (str(s).replace("/", "") if s else None)

    def positions(self):
        return None

    def poll(self, watcher):
        rows = dict(self.get("POST", self.P + "OpenOrders").get("open") or {})
        if watcher.started:
            now = self.clock()
            start = max(watcher.st["started"], (self.since or watcher.st["started"]) - 120)
            rows.update(self.get("POST", self.P + "ClosedOrders", {"start": int(start) - 1}).get("closed") or {})
            gone = [o["id"] for o in self._tracked(watcher) if o["id"] not in rows][:20]
            if gone:
                rows.update(self.get("POST", self.P + "QueryOrders", {"txid": ",".join(gone)}))
            self.since = now
        order = sorted(rows.items(), key=lambda x: x[1].get("closetm") or x[1].get("opentm") or 0)
        return [kraken_spot_rest(k, r, self.symbol) for k, r in order]

    def _subscribe(self):
        self._load()
        token = self.get("POST", self.P + "GetWebSocketsToken").get("token")
        if not token:
            raise WSClosed("no token")
        self._open()
        self.ws.send({"method": "subscribe", "params": {"channel": "executions", "token": token,
                                                         "snap_orders": False, "snap_trades": False}})
        if not self._await(lambda m: m.get("method") == "subscribe").get("success"):
            raise WSClosed("subscription refused")

    def parse(self, m):
        if m.get("channel") != "executions":
            return []
        return [kraken_spot_ws(e, self.symbol) for e in m.get("data") or []]


class KrakenFuturesFeed(Feed):
    P = "/derivatives/api/v3/"
    reads = {("GET", "/derivatives/api/v3/" + x) for x in ("openorders", "openpositions", "fills")}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.started = None
        self.triggered, self.known = {}, {}

    def _pos(self):
        return self.get("GET", self.P + "openpositions").get("openPositions", [])

    def positions(self):
        return {s: txt(D(p.get("size")) * (1 if p.get("side") == "long" else -1))
                for p in self._pos() if (s := _kf_symbol(p.get("symbol")))}

    def margin_info(self, sym):
        p = next((p for p in self._pos() if _kf_symbol(p.get("symbol")) == sym), {})
        lev = D(p.get("maxFixedLeverage"))
        return (max(1, int(lev)), "isolated") if lev > 0 else (1, "cross")

    def poll(self, watcher):
        live = [u for u in map(kraken_futures_rest, self.get("GET", self.P + "openorders").get("openOrders", [])) if u]
        if not watcher.started:
            return live
        self.started = watcher.st["started"]
        fills = sorted(self.get("GET", self.P + "fills").get("fills", []), key=lambda f: f.get("fillTime", ""))
        fills = [u for f in fills if iso_ts(f.get("fillTime")) >= int(self.started) and (u := kraken_futures_fill(f))]
        ids = {u["id"] for u in live}
        gone = [{"id": o["id"], "state": "cancelled"} for o in self._tracked(watcher) if o["id"] not in ids]
        gone += [{"id": u["id"], "state": "filled"} for u in fills if u["id"] not in ids]
        return fills + live + gone

    def _subscribe(self):
        key, secret = self.v._creds(self.v._env())
        self._open()
        self.ws.send({"event": "challenge", "api_key": key})
        ch = self._await(lambda m: m.get("event") in ("challenge", "error")).get("message")
        if not ch:
            raise WSClosed("no challenge")
        sig = base64.b64encode(hmac.new(base64.b64decode(secret), hashlib.sha256(ch.encode()).digest(), hashlib.sha512).digest()).decode()
        for feed in ("open_orders", "fills"):
            self.ws.send({"event": "subscribe", "feed": feed, "api_key": key, "original_challenge": ch, "signed_challenge": sig})
            if self._await(lambda m: m.get("event") in ("subscribed", "subscribed_failed", "error")).get("event") != "subscribed":
                raise WSClosed("subscription refused")

    def parse(self, m):
        feed = m.get("feed")
        if feed in ("fills", "fills_snapshot"):
            rows = sorted(m.get("fills") or [], key=lambda f: f.get("time", 0))
            out = []
            for f in rows:
                if self.started is None or f.get("time", 0) / 1000 < self.started - 1:
                    continue
                u = kraken_futures_fill(f)
                if u:
                    src = self.triggered.get((u["symbol"], u["side"]))
                    if src and self.clock() - src[1] < 5:
                        out.append({"id": src[0], "link": u["id"]})
                    out.append(u)
            return out
        if feed == "open_orders_snapshot":
            return [self._remember(kraken_futures_ws(o)) for o in m.get("orders") or []]
        if feed != "open_orders":
            return []
        if m.get("is_cancel"):
            oid = m.get("order_id") or (m.get("order") or {}).get("order_id")
            known = self.known.pop(oid, None)
            if m.get("reason") == "stop_order_triggered" and known:
                self.triggered[known] = (oid, self.clock())
            return [{"id": oid, "state": "filled" if m.get("reason") == "full_fill" else "cancelled"}]
        return [self._remember(kraken_futures_ws(m.get("order") or {}))]

    def _remember(self, u):
        if u and u["kind"] in ("stop", "tp", "trailing"):
            self.known[u["id"]] = (u["symbol"], u["side"])
        return u


FEEDS = {"binance_futures": BinanceFuturesFeed, "binance_spot": BinanceSpotFeed,
         "kraken_spot": KrakenSpotFeed, "kraken_futures": KrakenFuturesFeed}


def _register_more():
    from . import xfeeds
    if not hasattr(xfeeds, "FEEDS"):
        return
    FEEDS.update(xfeeds.FEEDS)
    WS_URLS.update(xfeeds.WS_URLS)


_register_more()


class WatchLoop:
    """Drives one watcher: stream when possible, REST polling otherwise and as a safety net."""
    SAFETY_POLL = 30

    def __init__(self, watcher, feed, clock=time.time):
        self.w, self.f, self.clock = watcher, feed, clock
        self.mode = watcher.c.get("watch_transport", "auto")
        self.every = watcher.c.get("poll_interval_s", 5)
        self.next_poll = self.next_try = 0
        self.backoff = 5
        self.transport = "starting"

    def _poll(self):
        pos = self.f.positions()
        rows = self.f.poll(self.w)
        if not self.w.started:
            self.w.start(pos, rows)
            return
        last = self.w.st.get("polled", self.w.st["started"])
        self.w.st["polled"] = self.clock()
        self.w.feed(rows, stale=self.clock() - last > max(300, 3 * self.every))
        if pos is not None:
            self.w.reconcile(pos)

    def step(self, timeout=1.0):
        now = self.clock()
        if not self.w.started:
            self._poll()
        self.f.started = self.w.st["started"]
        if self.mode == "auto" and self.f.ws is None and now >= self.next_try:
            try:
                self.f.subscribe()
                self.transport, self.backoff, self.next_poll = "stream", 5, 0
            except (OSError, WSClosed, TransportError, Rejected):
                self._down(now)
        elif self.mode == "poll":
            self.transport = "poll"
        if self.f.ws is not None:
            try:
                rows = self.f.receive(timeout)
                if rows:
                    self.w.feed(rows)
            except (OSError, WSClosed):
                self._down(now)
        if self.clock() >= self.next_poll:
            self._poll()
            self.next_poll = self.clock() + (max(self.every, self.SAFETY_POLL) if self.f.ws is not None else self.every)
        return self.w.tick()

    def _down(self, now):
        self.f.close()
        if self.transport != "poll":
            self.w._log("leader_watch_fallback", "Flujo en tiempo real no disponible; se usa consulta periódica.")
        self.transport, self.next_poll = "poll", 0
        self.next_try = now + self.backoff
        self.backoff = min(300, self.backoff * 2)

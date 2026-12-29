"""Deterministic in-memory exchange for managed trades (tests, demos and offline dry runs)."""
from decimal import Decimal

from .trade_spec import D0, txt
from .trade_venues import BUILDERS, CAPS, Rejected, build_margin, oco_state, st


class SimVenue:
    def __init__(self, kind="binance_futures", equity=10000, price=100000, step="0.001", tick="0.1",
                 min_notional="5", limits=None, simulated=False):
        self.kind, self.caps, self.simulated = kind, CAPS[kind], simulated
        self.cash = Decimal(str(equity))
        self.prices = {}
        self.default_price = Decimal(str(price))
        self.f = {"step_size": step, "tick_size": tick, "min_notional": min_notional, "min_qty": step}
        self.limits = limits
        self.orders, self.positions, self.margin, self.requests = {}, {}, {}, []
        self.fail = set()  # kinds (or callables) whose placement is rejected
        self.notes = []

    def protective_allowed(self):
        return True

    def caps_for(self, f):
        return dict(self.caps)

    def filters(self, s):
        return dict(self.f)

    def price(self, s):
        return self.prices.get(s, self.default_price)

    def equity(self, s):
        return self.cash

    def available(self, s):
        return self.cash

    def position(self, s):
        return self.positions.get(s, D0)

    def base_free(self, s):
        held = sum((Decimal(o["qty"]) for o in self.open_orders(s) if o["side"] == "SELL"), D0)
        return self.position(s) - held

    def setup_margin(self, s, mode, lev):
        self.requests += build_margin(self.kind, s, mode, lev)
        self.margin[s] = (mode, lev)

    def open_orders(self, s=None, kind=None):
        return [o for o in self.orders.values() if o["state"] == "open" and (s is None or o["symbol"] == s)
                and (kind is None or o["kind"] == kind)]

    def _fill(self, o, px, q=None):
        q = Decimal(o["qty"]) if q is None else q
        sign = 1 if o["side"] == "BUY" else -1
        pos = self.position(o["symbol"])
        if o.get("reduce_only") and self.kind.endswith("futures"):
            q = min(q, max(D0, -pos * sign))
        self.positions[o["symbol"]] = pos + q * sign
        o.update(st("filled", q, px))

    def place(self, o):
        self.requests.append(BUILDERS[self.kind](dict(o)))
        for f in self.fail:
            if f == o["kind"] or (callable(f) and f(o)):
                raise Rejected(f"simulated rejection of {o['kind']}")
        if self.kind.endswith("spot") and o["side"] == "SELL" and Decimal(o["qty"]) > self.base_free(o["symbol"]):
            raise Rejected("Insufficient funds")
        rec = {**o, **st("open"), "xid": "sim" + str(len(self.orders) + 1)}
        self.orders[o["cid"]] = rec
        px = self.price(o["symbol"])
        if o["kind"] == "market":
            self._fill(rec, px)
        elif o["kind"] == "limit":
            lim = Decimal(o["price"])
            if (o["side"] == "BUY") == (lim >= px):
                if o.get("post_only"):
                    del self.orders[o["cid"]]
                    raise Rejected("post-only would cross")
                self._fill(rec, px)
            elif o.get("tif") in ("IOC", "FOK"):
                rec.update(st("cancelled"))
        elif o["kind"] == "trailing":
            rec["best"] = px
        elif o.get("callback"):
            rec["best"] = px
        return {"xid": rec["xid"], **self._view(rec)}

    def _view(self, o):
        if o["kind"] == "oco":
            none = st("cancelled")
            me = st(o["state"], Decimal(o["filled"]), Decimal(o["avg"] or 0))
            if o["state"] == "open":
                return oco_state(me, me)
            return oco_state(me, none) if o.get("hit") == "tp" else oco_state(none, me)
        return st(o["state"], Decimal(o["filled"]), Decimal(o["avg"] or 0))

    def status(self, o):
        r = self.orders.get(o["cid"])
        return self._view(r) if r else st("missing")

    def cancel(self, o):
        r = self.orders.get(o["cid"])
        if r and r["state"] == "open":
            r["state"] = "cancelled"
            r["cancelled_by_bridge"] = True
        return self._view(r) if r else st("cancelled")

    def move(self, symbol, px):
        """Drive the market to px and trigger resting orders."""
        px = Decimal(str(px))
        self.prices[symbol] = px
        for o in self.open_orders(symbol):
            up_fills_tp = o["side"] == "SELL"
            reached_up = lambda level: px >= Decimal(level) if up_fills_tp else px <= Decimal(level)
            reached_dn = lambda level: px <= Decimal(level) if up_fills_tp else px >= Decimal(level)
            k, hit = o["kind"], None
            stop = Decimal(o["stop"]) if o.get("stop") else None
            if o.get("callback"):
                act = o.get("activation")
                if act and not o.get("active") and not reached_up(act):
                    o["best"] = px
                    continue
                o["active"] = True
                o["best"] = max(o["best"], px) if up_fills_tp else min(o["best"], px)
                cb = Decimal(o["callback"]) / 100
                stop = o["best"] * (1 - cb) if up_fills_tp else o["best"] * (1 + cb)
            if k == "limit" and reached_up(o["price"]):
                self._fill(o, Decimal(o["price"]))
            elif k == "take_profit" and reached_up(o["stop"]):
                self._fill(o, Decimal(o["stop"]))
            elif k in ("stop", "trailing") and reached_dn(stop):
                self._fill(o, stop)
            elif k == "oco":
                if reached_up(o["tp"]):
                    hit, level = "tp", Decimal(o["tp"])
                elif reached_dn(stop):
                    hit, level = "stop", stop
                if hit:
                    o["hit"] = hit
                    self._fill(o, level)


class SimTradeAdapter:
    """Adapter wrapper so a SimVenue can stand in for a real exchange adapter."""

    def __init__(self, venue=None, **kw):
        self.trade_venue = venue or SimVenue(**kw)
        self.message = None

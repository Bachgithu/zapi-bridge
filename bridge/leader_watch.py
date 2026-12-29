"""Turns the leader's own exchange activity into master events. Read-only toward the exchange.

Input is a stream of normalized order updates (see watch_feeds). Fills are tracked as cumulative
quantities per order, so the same fill seen over WebSocket and REST is counted once.
"""
import json
from decimal import Decimal, ROUND_DOWN

from . import trade_spec as T
from .leader import leader_sizing, source_kind
from .security import Blocked
from .trade_spec import D0, HUNDRED, txt
from .trade_venues import CAPS, D, Rejected
from .transport import TransportError

KEEP_ORDERS = 400
DUST = Decimal("0.005")  # spot: fees paid in the base asset leave a sliver


def _px(v):
    v = Decimal(v)
    return txt(v.quantize(Decimal(1).scaleb(max(-12, min(0, v.adjusted() - 9)))))


class LeaderWatcher:
    def __init__(self, hub, strategy, venue, clock=None):
        self.hub, self.s, self.v = hub, strategy, venue
        self.c = hub.conf(strategy)
        self.clock = clock or hub.clock
        self.kind = venue.kind
        self.market = CAPS[self.kind]["market"]
        self.group = self.c.get("group_window_s", 10)
        self.settle = self.c.get("settle_window_s", 2)
        syms = self.c.get("symbols") or (venue.limits or {}).get("symbols") or []
        self.symbols = {x.upper() for x in syms}
        self.key = f"watch:{strategy}:{self.c.get('service')}"
        raw = hub.store.meta(self.key)
        self.st = json.loads(raw) if raw else {"orders": {}, "pos": {}, "fills": [], "started": None}

    def save(self):
        orders = self.st["orders"]
        if len(orders) > KEEP_ORDERS:
            done = [k for k, o in orders.items() if o["state"] != "open"]
            for k in done[:len(orders) - KEEP_ORDERS]:
                del orders[k]
        self.st["fills"] = self.st["fills"][-1000:]
        self.hub.store.meta(self.key, json.dumps(self.st))

    def _log(self, decision, reason):
        self.hub.ledger.audit(decision, service=self.s, reason=reason, action="leader_watch")

    # ---------------------------------------------------------- startup
    @property
    def started(self):
        return self.st["started"] is not None

    def start(self, positions=None, orders=()):
        """First run: whatever already exists is baseline and is never copied."""
        if self.started:
            return
        self.st["started"] = self.clock()
        for u in orders:
            self._merge(u, baseline=True)
        for sym, qty in (positions or {}).items():
            if D(qty) != 0:
                self.st["pos"][sym] = {"side": "BUY" if D(qty) > 0 else "SELL", "qty": txt(abs(D(qty))), "ignored": True}
        self.save()

    # ---------------------------------------------------------- input
    def _own(self, cid):
        """Orders placed by this same bridge are never re-published."""
        if not cid:
            return False
        if str(cid).startswith("z_"):
            return True
        return bool(self.hub.db.execute("SELECT 1 FROM trade_legs WHERE cid=?", (str(cid),)).fetchone())

    def _managed(self, sym):
        """A signal trade of this bridge holds the symbol: its fills are never re-published as manual."""
        return bool(self.hub.store.active(target=self.c.get("service"), symbol=sym, account="leader_self"))

    def feed(self, updates, stale=False):
        """stale: fills caught up after downtime. Exits apply, but no new entry is published."""
        self.stale = stale
        try:
            for u in updates:
                self._merge(u)
        finally:
            self.stale = False
        self.save()

    def _merge(self, u, baseline=False):
        oid = str(u["id"])
        o = self.st["orders"].get(oid)
        if u.get("link"):  # an exchange order created when a conditional order triggered
            self.st.setdefault("links", {})[str(u["link"])] = oid
            child = self.st["orders"].get(str(u["link"]))
            if child and o:
                child["parent"] = o["kind"]
                self._reclass(child)
        if o is None:
            if not u.get("symbol") or not u.get("side"):
                return
            o = {"id": oid, "symbol": u["symbol"].upper(), "side": u["side"], "kind": u.get("kind") or "market",
                 "state": "open", "qty": "0", "filled": "0", "cost": "0", "seen": self.clock()}
            parent = self.st["orders"].get(self.st.get("links", {}).get(oid, ""))
            if parent:
                o["parent"] = parent["kind"]
                o["reduce_only"] = True
            if self._own(u.get("cid")) or u.get("foreign"):
                o["own"] = True
            self.st["orders"][oid] = o
        for k in ("kind", "qty", "price", "stop", "callback", "reduce_only", "close_all", "trigger", "group"):
            if u.get(k) not in (None, ""):
                if k == "kind" and o["kind"] in ("stop", "tp", "trailing") and u[k] in ("market", "limit"):
                    continue  # a triggered conditional keeps its meaning
                o[k] = u[k] if isinstance(u[k], (bool, str)) else txt(D(u[k]))
        if u.get("cid") and not o.get("own") and self._own(u["cid"]):
            o["own"] = True
        prev = D(o["filled"])
        delta, px = D0, D0
        if u.get("fill_id"):
            fid = str(u["fill_id"])
            if fid not in self.st["fills"]:
                self.st["fills"].append(fid)
                delta, px = D(u.get("fill_qty")), D(u.get("fill_px"))
        else:
            cum = D(u.get("filled"))
            if cum > prev:
                delta = cum - prev
                avg = D(u.get("avg")) or D(o.get("price")) or D(o.get("stop"))
                px = (avg * cum - D(o["cost"])) / delta
                if px <= 0:
                    px = avg
        if delta > 0:
            o["filled"] = txt(prev + delta)
            o["cost"] = txt(D(o["cost"]) + delta * px)
        state = u.get("state")
        if state and (o["state"] == "open" or state == "filled"):
            o["state"] = state
        if delta > 0 and not baseline and (not self.symbols or o["symbol"] in self.symbols):
            self._fill(o, delta, px)

    def _reclass(self, child):
        """The child's fill arrived before we learned which conditional order produced it."""
        p = self.st["pos"].get(child["symbol"])
        if p and p.get("exit") and child["id"] in p["exit"].get("orders", []) and child["parent"] == "tp":
            src = self.st["orders"][self.st["links"][child["id"]]]
            p["exit"]["tp"] = src.get("stop") or True

    # ---------------------------------------------------------- position tracking
    def _fill(self, o, qty, px):
        sym, now = o["symbol"], self.clock()
        p = self.st["pos"].get(sym)
        kind = o.get("parent") or o["kind"]
        if p is None:
            if o.get("reduce_only") or o.get("close_all") or (self.market == "spot" and o["side"] != "BUY"):
                return
            p = self.st["pos"][sym] = {"side": o["side"], "qty": txt(qty), "cost": txt(qty * px), "in": txt(qty),
                                       "first": now, "last": now, "order": o["id"], "ignored": bool(o.get("own")) or getattr(self, "stale", False) or self._managed(sym)}
            return
        if o["side"] == p["side"]:
            p["qty"] = txt(D(p["qty"]) + qty)
            if p.get("ignored"):
                return
            if p.get("trade"):
                # Adding to a published position is not mirrored; keep the added size apart.
                p["extra"] = txt(D(p.get("extra")) + qty)
                self._log("skipped_scale_in", f"{sym}: aumentar una posición ya publicada no se replica.")
                return
            p["cost"], p["in"], p["last"] = txt(D(p["cost"]) + qty * px), txt(D(p["in"]) + qty), now
            return
        held = D(p["qty"])
        used = min(qty, held)
        rest = qty - used
        p["qty"] = txt(held - used)
        flat = held - used <= 0 or (self.market == "spot" and held - used <= D(p.get("in") or held) * DUST)
        if flat:
            p["qty"] = "0"
        if p.get("trade"):
            ex = p.setdefault("exit", {"before": txt(held), "qty": "0", "cost": "0", "orders": [], "tp": False})
            ex["qty"], ex["cost"], ex["at"] = txt(D(ex["qty"]) + used), txt(D(ex["cost"]) + used * px), now
            if o["id"] not in ex["orders"]:
                ex["orders"].append(o["id"])
            if kind == "tp" or (kind == "limit" and (o.get("reduce_only") or self.market == "spot")):
                src = self.st["orders"].get(self.st.get("links", {}).get(o["id"], ""), o)
                lvl = src.get("stop") if kind == "tp" and D(src.get("stop")) > 0 else src.get("price")
                ex["tp"] = txt(D(lvl) if D(lvl) > 0 else px)
            ex["flat"] = flat
        elif flat:
            del self.st["pos"][sym]
            if not p.get("ignored"):
                self._log("skipped_too_short", f"{sym}: la posición se cerró antes de publicarse.")
        if rest > 0 and self.market == "futures" and not o.get("reduce_only") and not o.get("close_all"):
            flip = {"side": o["side"], "qty": txt(rest), "cost": txt(rest * px), "in": txt(rest), "first": now,
                    "last": now, "order": o["id"] + "f", "ignored": bool(o.get("own")) or getattr(self, "stale", False) or self._managed(sym)}
            if sym in self.st["pos"]:
                p["flip"] = flip
            else:
                self.st["pos"][sym] = flip

    # ---------------------------------------------------------- protections
    def _protections(self, sym, p, ref):
        side, held = p["side"], D(p["qty"])
        stops, tps, trail, trig = [], {}, None, None
        for o in self.st["orders"].values():
            if o["symbol"] != sym or o["state"] != "open" or o["side"] == side or o.get("own"):
                continue
            left = D(o["qty"]) - D(o["filled"])
            k = o["kind"]
            if k == "stop" and D(o.get("stop")) > 0:
                stops.append(D(o["stop"]))
                trig = o.get("trigger") or trig
            elif k == "trailing" and D(o.get("callback")) > 0:
                trail = txt(D(o["callback"]))
            elif k == "tp" and D(o.get("stop") or o.get("price")) > 0:
                lvl = D(o.get("stop") or o.get("price"))
                tps[lvl] = tps.get(lvl, D0) + (held if o.get("close_all") or left <= 0 else left)
                trig = trig or o.get("trigger")
            elif k == "limit" and D(o.get("price")) > 0 and left > 0 and (o.get("reduce_only") or self.market == "spot"):
                lvl = D(o["price"])
                if T.tp_ok(lvl, ref, side):
                    tps[lvl] = tps.get(lvl, D0) + left
        sl = (max(stops) if side == "BUY" else min(stops)) if stops else None
        levels = sorted(tps, reverse=side == "SELL")[:T.MAX_TPS]
        total = max(held, sum((tps[l] for l in levels), D0))
        out = []
        for l in levels:
            pct = (tps[l] / total * 100).quantize(Decimal("0.1"), rounding=ROUND_DOWN) if total > 0 else D0
            if pct > 0:
                out.append({"price": txt(l), "pct": txt(pct)})
        if out:
            s = sum(D(x["pct"]) for x in out)
            if s >= Decimal("99"):
                out[-1]["pct"] = txt(D(out[-1]["pct"]) + 100 - s)
        return (txt(sl) if sl else None), out, trail, trig

    # ---------------------------------------------------------- output
    def _submit(self, ev, req=None, facts=None):
        try:
            return self.hub.submit(self.s, ev, origin="watch", req=req, facts=facts)
        except Blocked as e:
            self._log(e.decision, f"{ev.get('symbol') or ev.get('ref')}: {e.reason}")
            return None

    def tick(self):
        """Emit whatever has settled. Returns the queued events."""
        out = []
        now = self.clock()
        for sym in list(self.st["pos"]):
            p = self.st["pos"][sym]
            if p.get("ignored"):
                continue
            try:
                if not p.get("trade"):
                    r = self._maybe_open(sym, p, now)
                    if r:
                        out.append(r)
                    continue
                if p.get("exit"):
                    if now - p["exit"]["at"] < min(self.settle, 1) and not p["exit"].get("flat"):
                        continue
                    r = self._emit_exit(sym, p)
                    if r:
                        out.append(r)
                    if sym not in self.st["pos"] or self.st["pos"][sym] is not p:
                        continue
                out += self._emit_changes(sym, p, now)
            except (TransportError, Rejected) as e:
                if now - p.get("err", 0) > 60:
                    p["err"] = now
                    self._log("blocked_source", f"{sym}: {e}")
        self.save()
        return out

    def _maybe_open(self, sym, p, now):
        qty = D(p["qty"])
        entry = D(_px(D(p["cost"]) / D(p["in"])))
        sl, tps, trail, trig = self._protections(sym, p, entry)
        waited = now - p["first"]
        ready = sl and tps and now - p["last"] >= self.settle
        if not ready and waited < self.group:
            return None
        if sl and not T.stop_ok(sl, entry, p["side"]):
            sl = None
        tps = [t for t in tps if T.tp_ok(t["price"], entry, p["side"])]
        if not sl and not self.c.get("publish_without_stop"):
            p["ignored"] = True
            self._log("skipped_no_stop", f"{sym}: no se detectó stop loss en {self.group} s; la operación no se publica.")
            return None
        try:
            equity = self.hub.equity(self.s, sym)
            if self.market == "spot" and not self.c.get("equity_override"):
                equity += sum((D(x["qty"]) * D(x["cost"]) / D(x["in"]) for x in self.st["pos"].values()
                               if x.get("in") and not x.get("ignored")), D0)
            lev, mode = 1, None
            if self.market == "futures" and hasattr(self.v, "margin_info"):
                lev, mode = self.v.margin_info(sym)
                lev = max(1, min(125, int(lev or 1)))
            size = leader_sizing(entry, qty, equity, sl, lev, self.c.get("include_equity_pct", False))
        except Blocked as e:
            p["ignored"] = True
            self._log(e.decision, f"{sym}: {e.reason}")
            return None
        ev = {"action": "open", "symbol": sym, "side": p["side"], "type": "MARKET", "entry_price": txt(entry), **size}
        if sl:
            ev["stop_loss"] = sl
        if tps:
            ev["take_profits"] = tps
        soft = []
        if self.market == "futures":
            ev["leverage"] = lev
            if "equity_pct" not in ev:
                soft.append("leverage")
            if mode:
                ev["margin_mode"] = mode
                soft.append("margin_mode")
        if trig:
            ev["trigger_type"] = trig
            soft.append("trigger_type")
        if trail and D(trail) <= 50:
            ev["trailing"] = {"callback_pct": trail}
            soft.append("trailing")
        if soft:
            ev["profile_defaults"] = soft
        r = self._submit(ev, req=self.hub.new_id(self.s, f"{sym}:{p['order']}"),
                         facts={"source": source_kind(self.v), "qty": txt(qty), "equity": txt(equity)})
        if not r:
            p["ignored"] = True
            return None
        p.update(trade=r["request_id"], entry=txt(entry), sl=sl, tps=tps, trail=trail)
        return r

    def _emit_exit(self, sym, p):
        ex = p.pop("exit")
        avg = _px(D(ex["cost"]) / D(ex["qty"]))
        pct = HUNDRED if ex.get("flat") else (D(ex["qty"]) / D(ex["before"]) * 100).quantize(Decimal("0.01"))
        if pct <= 0:
            return None
        ev = {"action": "close", "ref": p["trade"], "close_pct": txt(min(pct, HUNDRED))}
        if ex.get("tp") and pct < HUNDRED:
            # 'price' on a mirrored close names the take-profit level, so followers don't take it twice.
            ev["price"] = avg if ex["tp"] is True else _px(D(ex["tp"]))
        r = self._submit(ev, facts={"exit": avg})
        if ex.get("flat"):
            del self.st["pos"][sym]
            if p.get("flip"):
                self.st["pos"][sym] = p["flip"]
            return r
        # Followers rescale their own targets after a close; adopt the leader's remaining set.
        _, tps, _, _ = self._protections(sym, p, self._ref(p))
        p["tps"], p["reindexed"] = tps, True
        return r

    def _ref(self, p):
        return D(p["entry"])

    def _emit_changes(self, sym, p, now):
        sl, tps, trail, _ = self._protections(sym, p, self._ref(p))
        if any(o["symbol"] == sym and o["state"] == "open" and o["side"] != p["side"] and D(o["filled"]) > 0
               for o in self.st["orders"].values()):
            tps = p["tps"]  # a target is filling; its shrinking size is not an edit
        cur = [sl, [t["price"] for t in tps], [t["pct"] for t in tps], trail]
        old = [p.get("sl"), [t["price"] for t in p["tps"]], [t["pct"] for t in p["tps"]], p.get("trail")]
        if cur == old:
            p.pop("change", None)
            return []
        # Cancel-and-replace looks like a removal for a moment: wait until the book is stable.
        ch = p.get("change")
        if not ch or ch["v"] != cur:
            p["change"] = {"v": cur, "at": now}
            if self.settle:
                return []
        elif now - ch["at"] < self.settle:
            return []
        p.pop("change", None)
        ref, out = p["trade"], []

        def emit(ev):
            r = self._submit({**ev, "ref": ref})
            if r:
                out.append(r)

        if sl and sl != p.get("sl"):
            emit({"action": "move_stop", "stop_loss": sl})
            p["sl"] = sl
        elif not sl and p.get("sl") and not p.get("warned"):
            p["warned"] = True
            self._log("skipped_stop_removed", f"{sym}: el líder retiró su stop; los seguidores conservan el suyo.")
        if sl:
            p.pop("warned", None)
        if cur[1:3] != old[1:3]:
            diff = [i for i, (a, b) in enumerate(zip(cur[1], old[1])) if a != b]
            if len(cur[1]) == len(old[1]) and len(diff) == 1 and cur[2] == old[2] and not p.get("reindexed"):
                emit({"action": "modify_tp", "tp_index": diff[0] + 1, "price": cur[1][diff[0]]})
            else:
                emit({"action": "modify_tp", "take_profits": tps})
            p["tps"] = tps
        if trail != p.get("trail"):
            if trail and D(trail) <= 50:
                emit({"action": "set_trailing", "trailing": {"callback_pct": trail}})
            p["trail"] = trail
        return out

    def reconcile(self, positions):
        """Futures safety net: a tracked position the exchange no longer shows is closed."""
        for sym, p in list(self.st["pos"].items()):
            if self.market != "futures" or D(p["qty"]) <= 0:
                continue
            live = D(positions.get(sym))
            signed = live if p["side"] == "BUY" else -live
            if signed > 0:
                p.pop("gone", None)
                continue
            if not p.get("gone"):
                p["gone"] = self.clock()
                continue
            if self.clock() - p["gone"] < 5:
                continue
            if p.get("trade"):
                px = self.v.price(sym)
                ex = p.setdefault("exit", {"before": p["qty"], "qty": "0", "cost": "0", "orders": [], "tp": False})
                ex.update(qty=txt(D(ex["qty"]) + D(p["qty"])), cost=txt(D(ex["cost"]) + D(p["qty"]) * px),
                          at=self.clock(), flat=True)
                p["qty"] = "0"
            else:
                del self.st["pos"][sym]
        self.save()

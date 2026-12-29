"""Managed trade lifecycle: entry, exchange-side protection, leader modifications and safety exits.

Every exchange write is a leg stored under (strategy, request_id, account, leg) before it is sent,
with a deterministic client id, so replaying an event never duplicates an order.
"""
import copy
import json
import time
from decimal import Decimal

from . import copy_control as C
from . import trade_spec as T
from .trade_spec import D0, HUNDRED, bad, txt
from .trade_venues import CONDITIONAL, D, Rejected
from .trade_venues import client_id as make_cid
from .security import Blocked, deny
from .transport import TransportError

ACTIVE = ("pending", "open", "uncertain", "closing")
ORDER_KEYS = ("xid", "children", "state", "filled", "avg", "fee", "tp_filled", "hit")


def entry_expiry(store, strategy, req, ev, now, state=None):
    """Every new entry expires. Default: 30 minutes after publication, never extended by retries."""
    if "expires_at" in ev:
        return T._field("expires_at", ev["expires_at"], "open")
    from .policy import ApprovedState
    key = "expiry:" + json.dumps([strategy, req], separators=(",", ":"))
    saved = store.meta(key)
    candidates = [int(saved)] if saved is not None else []
    if isinstance(state, ApprovedState):
        if state.publication_error:
            deny("blocked_integrity", "hifas devolvió una fecha de publicación no válida (updated_at).")
        if state.published_at is not None:
            candidates.append(T.default_expiry(min(now, state.published_at)))
    if not candidates:
        candidates.append(T.default_expiry(now))
    expiry = min(candidates)
    if saved is None or expiry != int(saved):
        store.meta(key, expiry)
    return expiry


class Store:
    def __init__(self, ledger):
        self.db = ledger.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS trades(strategy TEXT, trade_id TEXT, account TEXT, target TEXT, symbol TEXT,
            status TEXT, data TEXT NOT NULL, PRIMARY KEY(strategy, trade_id, account));
        CREATE TABLE IF NOT EXISTS trade_legs(strategy TEXT, request_id TEXT, account TEXT, leg TEXT,
            cid TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(strategy, request_id, account, leg));
        CREATE TABLE IF NOT EXISTS trade_meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        """)

    def save(self, t):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO trades VALUES(?,?,?,?,?,?,?)",
                            (t["strategy"], t["id"], t["account"], t["target"], t["symbol"], t["status"], json.dumps(t)))

    def _q(self, where, args):
        rows = self.db.execute(f"SELECT data FROM trades WHERE {where} ORDER BY rowid", args).fetchall()
        return sorted((json.loads(r[0]) for r in rows), key=lambda t: t["created"])

    def get(self, strategy, tid, account):
        r = self._q("strategy=? AND trade_id=? AND account=?", (strategy, tid, account))
        return r[0] if r else None

    def active(self, target=None, symbol=None, strategy=None, account=None):
        out = self._q("status IN ('pending','open','uncertain','closing')", ())
        for k, v in (("target", target), ("symbol", symbol), ("strategy", strategy), ("account", account)):
            if v is not None:
                out = [t for t in out if t[k] == v]
        return out

    def recent(self, n=50):
        return self._q("1=1", ())[-n:][::-1]

    def leg(self, key, data=None):
        if data is not None:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO trade_legs VALUES(?,?,?,?,?,?)", (*key, data["cid"], json.dumps(data)))
            return data
        r = self.db.execute("SELECT data FROM trade_legs WHERE strategy=? AND request_id=? AND account=? AND leg=?", key).fetchone()
        return json.loads(r[0]) if r else None

    def meta(self, k, v=None):
        if v is not None:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO trade_meta VALUES(?,?)", (k, str(v)))
            return str(v)
        r = self.db.execute("SELECT v FROM trade_meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else None


def summary(t):
    return {"trade_id": t["id"], "strategy": t["strategy"], "account": t["account"], "target": t["target"],
            "symbol": t["symbol"], "side": t["side"], "status": t["status"], "simulated": t["simulated"],
            "entry": t.get("avg") or t["entry"], "quantity": t["qty"], "open_quantity": t["remaining"],
            "stop_loss": t.get("sl"), "margin_mode": t["spec"].get("margin_mode"), "leverage": t["spec"].get("leverage"),
            "trigger_type": t["spec"].get("trigger_type"),
            "orders": [{"leg": o["leg"], "kind": o["kind"], "qty": o["qty"], "state": o["state"],
                        **{k: o[k] for k in ("price", "stop", "tp", "callback", "activation") if o.get(k)}}
                       for o in t["orders"]]}


class ProtectionFailed(Exception):
    pass


class TradeEngine:
    def __init__(self, ledger, venue, strategy, account, target, guards=None, sizing=None, caps=None,
                 clock=time.time, rate=None, audit=None):
        self.ledger, self.store, self.v = ledger, Store(ledger), venue
        self.strategy, self.account, self.target = strategy, account, target
        self.g, self.sizing, self.caps = guards or {}, sizing or {}, caps or {}
        self.clock, self.rate = clock, rate
        self._audit = audit or (lambda d, **kw: None)
        self.notes = []
        self.market = venue.caps["market"]
        self.req = None

    # ------------------------------------------------------------ legs
    def _send(self, t, leg, kind, side, qty, **kw):
        """Place one leg idempotently. Raises Rejected or TransportError (uncertain)."""
        key = (t["strategy"], self.req, t["account"], leg)
        prev = self.store.leg(key)
        if prev:
            if prev["state"] == "rejected":
                raise Rejected(prev.get("error", "rechazada"))
            if prev["state"] == "sending":
                raise TransportError(None, f"La pata {leg} quedó en estado incierto; no se reenvía.")
            return prev
        f = t["f"]
        o = {"leg": leg, "req": self.req, "kind": kind, "symbol": t["symbol"], "side": side, "qty": txt(qty),
             "cid": make_cid(self.v.kind, self.strategy, self.req, self.account, self.target, leg, t["simulated"]),
             "created": self.clock(), "state": "sending", "filled": "0", "counted": "0"}
        o.update({k: (txt(v) if isinstance(v, Decimal) else v) for k, v in kw.items() if v is not None})
        if kind in CONDITIONAL:
            o["trigger"] = t["spec"].get("trigger_type")
            if f.get("stop_limit") and o.get("stop") and kind in ("stop", "oco"):
                o["stop_limit"] = txt(T.floor_tick(D(o["stop"]) * Decimal("0.99"), f["tick_size"]))
        self.store.leg(key, o)
        t["orders"].append(o)
        self.store.save(t)
        try:
            r = self.v.place(dict(o))
        except (Rejected, Blocked) as e:
            o.update(state="rejected", error=str(e)[:200])
            self.store.leg(key, o)
            t["orders"].remove(o)
            self.store.save(t)
            raise Rejected(str(e)[:200])
        if kind in CONDITIONAL and r.get("state") in ("cancelled", "missing") and not D(r.get("filled")):
            o.update(state="rejected", error="cancelada al colocarla")
            self.store.leg(key, o)
            t["orders"].remove(o)
            self.store.save(t)
            raise Rejected(o["error"])
        self._absorb(t, o, r)
        return o

    def _key(self, t, o):
        return (t["strategy"], o["req"], t["account"], o["leg"])

    def _absorb(self, t, o, r):
        for k in ORDER_KEYS:
            if r.get(k) is not None:
                o[k] = r[k]
        if o["state"] == "missing":
            o["state"] = "cancelled"
        delta = D(o["filled"]) - D(o["counted"])
        if delta > 0:
            o["counted"] = o["filled"]
            if o["leg"] == "entry" or o.get("role") == "entry":
                held = D(t["remaining"])
                avg = D(o.get("avg")) or D(t["entry"])
                t["avg"] = txt(avg)
                t["remaining"] = txt(held + delta - D(o.get("fee")))
                t["filled"] = txt(D(t.get("filled")) + delta)
            else:
                t["remaining"] = txt(max(D0, D(t["remaining"]) - delta))
                if o["state"] == "filled" and o.get("tp_index") and (o["kind"] == "take_profit" or o.get("hit") == "tp"):
                    if o["tp_index"] not in t["hits"]:
                        t["hits"].append(o["tp_index"])
                    t["tps"] = [x for x in t["tps"] if x["i"] != o["tp_index"]]
        self.store.leg(self._key(t, o), o)
        self.store.save(t)

    def _cancel(self, t, o):
        if o["state"] in ("open", "sending"):
            r = self.v.cancel(dict(o))
            if r.get("state") == "open":
                raise TransportError(None, f"La orden {o['leg']} sigue abierta.")
            self._absorb(t, o, r)
        return o

    def _live(self, t, kinds=CONDITIONAL):
        return [o for o in t["orders"] if o["state"] in ("open", "sending") and o["kind"] in kinds]

    def _name(self, t, base):
        t["seq"] = t.get("seq", 0) + 1
        return f"{base}#{t['seq']}" if self.req.endswith("~m") or self._used(t, base) else base

    def _used(self, t, base):
        return self.store.leg((t["strategy"], self.req, t["account"], base)) is not None

    def _rem(self, t):
        return T.floor_tick(D(t["remaining"]), t["f"]["step_size"])

    # ------------------------------------------------------------ entry checks
    def _unsupported(self, spec, field, why, drop=True):
        if drop and (spec.get("on_unsupported") == "skip" or field in spec.get("_from_profile", [])) \
                and not (field == "trailing" and spec.get("trailing_forced")):
            spec.pop(field, None)
            self.notes.append(f"No admitido y omitido ({field}): {why}")
            return
        deny("blocked_unsupported", f"{self.v.kind}: {why}")

    def _check_trailing(self, tr, caps, side, ref, sl):
        rng = caps.get("trailing")
        if not rng:
            return "trailing stop nativo no disponible para este símbolo"
        cb = Decimal(tr["callback_pct"])
        if not Decimal(rng[0]) <= cb <= Decimal(rng[1]):
            return f"callback del trailing debe estar entre {rng[0]}% y {rng[1]}%"
        if (cb * 100) % 1:
            return "el callback del trailing admite como máximo dos decimales"
        act = tr.get("activation_price")
        if act and not caps["trailing_activation"]:
            return "el trailing nativo no admite precio de activación"
        if act and not T.tp_ok(act, ref, side):
            return "el precio de activación del trailing debe estar del lado de ganancia"
        if self.market == "spot" and sl is not None:
            if cb > abs(ref - Decimal(sl)) / ref * 100:
                return "en spot el trailing reemplaza al stop fijo y su distancia es mayor que la del stop loss"
        return None

    def _check_caps(self, spec, caps, entry):
        if spec.get("type") == "LIMIT" and spec["time_in_force"] not in caps["tif"]:
            self._unsupported(spec, "time_in_force", "time in force no disponible", False)
        if self.market == "spot":
            if spec.get("leverage", 1) > 1:
                self._unsupported(spec, "leverage", "spot no admite apalancamiento")
            if spec.get("margin_mode"):
                self._unsupported(spec, "margin_mode", "el modo de margen solo existe en futuros")
            if spec.get("take_profits") and spec.get("stop_loss") and not caps.get("oco_allowed", True):
                self._unsupported(spec, "oco", "el par no admite órdenes OCO", False)
            if spec.get("take_profits") and spec.get("stop_loss") and caps.get("no_oco"):
                # Followers still exit when the leader's take profit fills.
                if self.g.get("_follower"):
                    spec.pop("take_profits")
                    spec["auto_breakeven"] = 0
                    self.notes.append("take profit omitidos: este exchange no combina SL y TP en spot; se mantiene el stop")
                else:
                    self._unsupported(spec, "take_profits", "este exchange no combina stop loss y take profit en spot "
                                      "(usa on_unsupported=skip para conservar solo el stop)")
                    spec["auto_breakeven"] = 0
        if spec.get("sl_mode") == "close_position" and not caps["close_position"]:
            self._unsupported(spec, "sl_mode", "closePosition solo existe en Binance Futuros")
        if spec.get("trigger_type") and spec["trigger_type"] not in caps["triggers"]:
            self._unsupported(spec, "trigger_type", f"disparador '{spec['trigger_type']}' no disponible (usa {', '.join(caps['triggers'])})")
        spec.setdefault("trigger_type", caps["default_trigger"])
        if spec.get("trailing"):
            why = self._check_trailing(spec["trailing"], caps, spec["side"], entry, spec.get("stop_loss"))
            if why:
                self._unsupported(spec, "trailing", why)
        if (spec.get("stop_loss") or spec.get("take_profits") or spec.get("trailing")) and not self.v.protective_allowed():
            bad("allow_reduce_only está desactivado en el servicio; no se pueden colocar protecciones.")

    def _levels(self, side, entry, sl, tps, tick):
        if sl is not None:
            sl = T.toward_entry(sl, side, tick)
            if not T.stop_ok(sl, entry, side):
                bad("stop_loss está del lado equivocado del precio de entrada.")
        out = []
        for i, tp in enumerate(tps, 1):
            p = T.tp_round(tp["price"], side, tick)
            if not T.tp_ok(p, entry, side):
                bad(f"TP{i} está del lado equivocado del precio.")
            if out and not T.tp_ok(p, out[-1]["price"], side):
                bad("Los take profit deben ir ordenados del más cercano al más lejano.")
            out.append({"i": i, "price": txt(p), "w": tp["pct"]})
        return (None if sl is None else txt(sl)), out

    def _cap_error(self, name, default, msg):
        deny(self.caps.get("codes", {}).get(name, default), msg)

    def _check_limits(self, spec):
        if self.market == "spot" and spec["side"] != "BUY":
            deny("blocked_unsupported", "En spot solo se abren compras (BUY); no hay cortos.")
        lim = self.v.limits
        sym, side = spec["symbol"], spec["side"]
        if self.caps.get("symbols") and sym not in self.caps["symbols"]:
            self._cap_error("symbol", "blocked_symbol_not_allowed", f"{sym} no está en la lista permitida.")
        if self.caps.get("sides") and side not in self.caps["sides"]:
            self._cap_error("side", "blocked_side_not_allowed", f"Lado {side} no permitido.")
        if lim:
            if sym not in lim["symbols"]:
                bad(f"{sym} no está permitido en el servicio {self.target}.")
            if side not in lim["sides"]:
                self._cap_error("side", "blocked_risk", f"Lado {side} no permitido en {self.target}.")
            if spec["type"] not in lim["types"]:
                bad(f"Tipo {spec['type']} no permitido en {self.target}.")
        lev = spec.get("leverage")
        if lev is not None:
            if self.caps.get("leverage") is not None and lev > self.caps["leverage"]:
                self._cap_error("leverage", "blocked_risk", f"Apalancamiento {lev}x supera el tope local ({self.caps['leverage']}x).")
            if lim and self.market == "futures" and lev > lim["max_leverage"]:
                bad(f"Apalancamiento {lev}x supera el máximo del servicio ({lim['max_leverage']}x).")

    def _size(self, spec, entry, f):
        step, tick = Decimal(f["step_size"]), Decimal(f["tick_size"])
        mode = self.sizing.get("mode")
        cap = self.sizing.get("max_pct")
        pct = self.sizing.get("pct")
        mirror = mode == "mirror_leader"
        if mirror:
            # Use exactly the fraction the leader published; local fixed percentages never apply.
            pct = None
            if spec.get("stop_loss") is not None and spec.get("risk_pct"):
                mode, cap = "risk_pct", self.sizing.get("max_risk_pct")
            elif spec.get("equity_pct"):
                mode, cap = "equity_pct", self.sizing.get("max_equity_pct")
            else:
                bad("mirror_leader: la orden del líder no trae su tamaño (risk_pct con stop_loss, o equity_pct).")
        elif mode is None:
            mode = "fixed" if spec.get("quantity") else "risk_pct" if spec.get("risk_pct") else \
                "equity_pct" if spec.get("equity_pct") else None
        meta = {"mode": mode}
        if mirror:
            meta["sizing"] = "mirror_leader"
        if mode is None:
            bad("Indica quantity, risk_pct o equity_pct.")
        if mode != "fixed" and spec.get("quantity"):
            bad("Las órdenes replicadas se dimensionan por porcentaje, no por quantity.")
        if mode == "fixed":
            qty = T.floor_tick(spec["quantity"], step)
        else:
            eq = self.v.equity(spec["symbol"])
            if eq <= 0:
                bad("Capital (equity) no disponible.")
            pct = Decimal(str(pct)) if pct is not None else D(spec.get(mode))
            if pct <= 0:
                bad(f"Falta {mode} en la orden maestra o en la configuración local.")
            if cap is not None and pct > Decimal(str(cap)):
                self._cap_error("risk", "blocked_risk", f"{mode} {txt(pct)}% supera el tope del seguidor ({cap}%).")
            meta.update({mode: float(pct), "equity": txt(eq)})
            if mode == "risk_pct":
                if spec.get("stop_loss") is None:
                    bad("risk_pct requiere stop_loss en la orden maestra.")
                dist = abs(entry - T.toward_entry(spec["stop_loss"], spec["side"], tick))
                if not dist:
                    bad("entry_price y stop_loss no pueden ser iguales.")
                qty = T.floor_tick(eq * pct / HUNDRED / dist, step)
            else:
                lev = spec.get("leverage") or 1
                qty = T.floor_tick(eq * pct / HUNDRED * lev / entry, step)
                meta["margin_usdt"] = txt(eq * pct / HUNDRED)
        notional = qty * entry
        if qty < Decimal(f.get("min_qty", "0")) or qty <= 0 or notional < Decimal(f["min_notional"]):
            return qty, notional, meta, (f"Omitida por importe mínimo: capital {meta.get('equity', '-')} USDT produce "
                                         f"{txt(qty)} ({txt(notional)} USDT < mínimo {f['min_notional']} USDT).")
        if spec.get("stop_loss") is not None:
            sl = T.toward_entry(spec["stop_loss"], spec["side"], tick)
            if notional and qty * sl < Decimal(f["min_notional"]) and self.market == "spot":
                return qty, notional, meta, "Omitida: el stop loss quedaría por debajo del importe mínimo del exchange."
            risk = qty * abs(entry - sl)
            meta["risk_usdt"] = txt(risk)
            mx = self.caps.get("max_risk_pct")
            if mx is not None and (mode != "risk_pct" or cap is None):
                eq = D(meta.get("equity")) or self.v.equity(spec["symbol"])
                if risk > eq * Decimal(str(mx)) / HUNDRED:
                    self._cap_error("risk", "blocked_risk", f"El riesgo implícito supera el tope ({mx}%).")
        if self.caps.get("notional") is not None and notional > Decimal(str(self.caps["notional"])):
            self._cap_error("notional", "blocked_risk",
                            f"Importe calculado {txt(notional)} USDT supera el tope local ({self.caps['notional']} USDT).")
        lim = self.v.limits
        if lim and notional > Decimal(str(lim["max_notional"])):
            bad(f"Importe calculado {txt(notional)} supera el máximo del servicio ({lim['max_notional']}).")
        if self.market == "spot" and hasattr(self.v, "available") and notional * Decimal("1.002") > self.v.available(spec["symbol"]):
            bad(f"Saldo disponible insuficiente para comprar {txt(notional)}.")
        if self.caps.get("trader"):
            self.caps["trader"]({"symbol": spec["symbol"], "side": spec["side"], "notional_usdt": float(notional),
                                 **({"leverage": spec["leverage"]} if spec.get("leverage") else {})})
        return qty, notional, meta, None

    # ------------------------------------------------------------ dispatch
    def execute(self, req, ev, profile=None, trader=None):
        self.req, self.notes = req, []
        self.v.notes = []
        if ev["action"] in T.CONTROL_ACTIONS:
            if self.account == "direct":
                deny("blocked_unsupported", f"{ev['action']} solo aplica a estrategias copiadas o espejadas.")
            if ev["action"] == "resume" and self.caps.get("trader_event"):  # a halt only removes exposure
                self.caps["trader_event"](ev, self.sizing)
            return getattr(self, "_do_" + ev["action"])(ev)
        C.gate(self.store, self.strategy, self.account, ev["action"], self.clock())
        if self.caps.get("trader_event"):
            checked = T.apply_profile(ev, profile) if ev["action"] == "open" else ev
            self.caps["trader_event"](checked, self.sizing)
        if ev["action"] == "open":
            expiry = entry_expiry(self.store, self.strategy, req, ev, self.clock(), getattr(self, "source_state", None))
            ev = {**ev, "expires_at": expiry}
        self._check_expiry(ev)
        fn = getattr(self, "_do_" + ev["action"])
        out = fn(ev, profile, trader) if ev["action"] == "open" else fn(ev)
        notes = self.notes + list(self.v.notes)
        if notes:
            out["notes"] = notes
            out["reason"] = "; ".join(([out["reason"]] if out.get("reason") else []) + notes)[:600]
        return out

    def _do_halt(self, ev):
        now = self.clock()
        if ev["until"] <= now:
            return {"decision": "skipped_halt_expired", "reason": "La pausa del líder ya terminó."}
        until = min(ev["until"], int(now) + 7 * 86400)
        C.set_halt(self.store, self.strategy, self.account, until, ev.get("halt_reason"))
        return {"decision": "copy_halted", "reason": f"El líder detuvo nuevas entradas ({ev.get('halt_reason', 'manual')}); "
                "las operaciones abiertas siguen gestionándose."}

    def _do_resume(self, ev):
        self._check_expiry(ev)
        C.clear_halt(self.store, self.strategy, self.account)
        return {"decision": "copy_resumed", "reason": "El líder reanudó la estrategia."}

    def close_everything(self, attempt):
        """Close every copied trade of this strategy on this account. Returns (results, remaining)."""
        out = []
        for t in self.store.active(strategy=self.strategy, account=self.account, target=self.target):
            try:
                r = self.execute(f"{t['id'][:30]}~x{attempt}", {"action": "close", "ref": t["id"], "close_pct": "100"})
            except (Blocked, TransportError, Rejected) as e:
                r = {"decision": getattr(e, "decision", "blocked_monitor"), "reason": str(e)[:200]}
            r["trade_id"] = t["id"]
            out.append(r)
        return out, len(self.store.active(strategy=self.strategy, account=self.account, target=self.target))

    def _slippage(self, spec, live, tick):
        """Returns (entry, expiry_of_converted_limit)."""
        ref = D(spec.get("entry_price"))
        follower = bool(self.g.get("_follower"))
        dev = Decimal(str(self.g.get("max_entry_deviation_pct") or (T.DEFAULT_SLIPPAGE_PCT if follower else 1)))
        if not ref:
            return live, None
        moved = abs(live - ref) / ref * 100
        if moved <= dev:
            return live, None
        shown = txt(moved.quantize(Decimal("0.01")))
        why = f"Deslizamiento: el precio actual {txt(T.floor_tick(live, tick))} se aleja {shown}% del precio del líder {txt(ref)} (máximo {txt(dev)}%)"
        if str(self.g.get("slippage_policy") or "skip").lower() != "limit":
            deny("blocked_price_deviation", why + "; entrada omitida.")
        allowed = self.g.get("allowed_entry_types")
        if allowed and "LIMIT" not in allowed:
            deny("blocked_price_deviation", why + "; entrada omitida porque las órdenes LIMIT no están permitidas localmente.")
        tol = Decimal(str(self.g.get("slippage_limit_tolerance_pct") or 0)) / 100
        side = spec["side"]
        entry = T.entry_round(ref * (1 + tol) if side == "BUY" else ref * (1 - tol), side, tick)
        ttl = int(self.g.get("slippage_limit_ttl_s") or T.DEFAULT_SLIPPAGE_TTL)
        spec.update(type="LIMIT", price=txt(entry), time_in_force="GTC")
        spec.pop("post_only", None)
        self._check_limits(spec)
        self.notes.append(why + f"; convertida en LIMIT a {txt(entry)} válida {ttl} s")
        return entry, self.clock() + ttl

    def _check_expiry(self, ev):
        if ev.get("action") == "open" and not ev.get("expires_at"):
            deny("blocked_risk", "La entrada nueva requiere expires_at.")
        if ev.get("expires_at") and self.clock() > ev["expires_at"]:
            deny("blocked_expired", "El evento del líder expiró (expires_at).")

    def _result(self, t, decision, **kw):
        s = summary(t)
        out = {"decision": decision, "trade_id": t["id"], "trade_status": t["status"], "stop_loss": s["stop_loss"],
               "orders": [o for o in s["orders"] if o["state"] == "open"]}
        if t["simulated"]:
            out["simulated"] = True
            out.setdefault("reason", "Modo de prueba: validado sin colocar órdenes reales.")
            if kw.get("reason"):
                kw["reason"] = "Modo de prueba: " + kw["reason"]
        out.update(kw)
        return out

    def _entry_order(self, t):
        s = t["spec"]
        if s["type"] == "MARKET":
            return self._send(t, "entry", "market", t["side"], D(t["qty"]), ref_price=t["entry"], role="entry")
        return self._send(t, "entry", "limit", t["side"], D(t["qty"]), price=t["entry"], tif=s.get("time_in_force", "GTC"),
                          post_only=s.get("post_only") or None, ref_price=t["entry"], role="entry")

    def _find_entry(self, t):
        return [o for o in t["orders"] if o.get("role") == "entry"][-1]

    def _do_open(self, ev, profile, trader):
        if self.store.get(self.strategy, self.req, self.account):
            deny("blocked_replay", "Esta operación ya fue procesada.")
        if self.sizing.get("mode") == "mirror_leader" and profile and "risk_pct" in profile:
            profile = {k: v for k, v in profile.items() if k != "risk_pct"}
        spec = T.apply_profile(ev, profile)
        self._check_limits(spec)
        self.notes += T.apply_guards(spec, self.g, self.market)
        sym, side = spec["symbol"], spec["side"]
        if any(True for _ in self.store.active(target=self.target, symbol=sym)):
            deny("blocked_trade_active", f"Ya hay una operación gestionada activa en {sym}.")
        f = self.v.filters(sym)
        caps, tick = self.v.caps_for(f), Decimal(f["tick_size"])
        live = self.v.price(sym)
        entry_deadline = None
        if spec["type"] == "LIMIT":
            entry = T.entry_round(spec["price"], side, tick)
        else:
            entry, entry_deadline = self._slippage(spec, live, tick)
        sl, tps = self._levels(side, entry, spec.get("stop_loss"), spec.get("take_profits") or [], tick)
        self._check_caps(spec, caps, entry)
        if caps.get("no_oco") and not spec.get("take_profits"):
            tps = []
        if caps.get("force_close_position"):
            if spec.get("sl_mode") == "reduce_only":
                self._unsupported(spec, "sl_mode", "el stop loss de este exchange cierra toda la posición (close_position)")
            spec["sl_mode"] = "close_position"
        if spec.get("margin_mode") and hasattr(self.v, "margin_problem") and not self.v.simulated:
            try:
                why = self.v.margin_problem(spec["margin_mode"])
            except Rejected as e:
                deny("blocked_margin_setup", f"No se pudo leer el modo de margen: {e}")
            if why:
                if self.g.get("allowed_margin_modes"):
                    deny("blocked_margin_setup", f"No se pudo configurar el margen: {why}")
                self._unsupported(spec, "margin_mode", why)
        allowed = self.g.get("allowed_trigger_types")
        if allowed and spec["trigger_type"] not in allowed:
            deny("blocked_follower_guard", f"trigger_type={spec['trigger_type']} no está permitido localmente.")
        qty, notional, meta, skip = self._size(spec, entry, f)
        if skip:
            return {"decision": "skipped_below_min_notional", "reason": skip, "quantity": txt(qty),
                    "notional_usdt": txt(notional), **meta}
        budget = {"mode": meta["mode"], "pct": meta.get(meta["mode"])}
        if self.market == "futures" and not self.v.simulated and self.v.position(sym) != 0:
            deny("blocked_foreign_position", f"Ya existe una posición en {sym} que este puente no abrió.")
        if self.rate:
            self.rate()
        if self.market == "futures" and (spec.get("margin_mode") or spec.get("leverage") or self.v.limits):
            # Always pin leverage so an old exchange setting cannot exceed local caps.
            lev = spec.get("leverage") or min([c for c in (self.caps.get("leverage"), self.caps.get("trader_leverage"),
                                                          (self.v.limits or {}).get("max_leverage")) if c] or [1])
            mode = spec.get("margin_mode") or caps["default_margin"]
            spec.update(leverage=lev, margin_mode=mode)
            try:
                used = self.v.setup_margin(sym, mode, lev)
                if not mode and isinstance(used, str):
                    spec["margin_mode"] = used
            except Rejected as e:
                deny("blocked_margin_setup", f"No se pudo configurar margen/apalancamiento: {e}")
        # Preparation may have crossed the deadline: never send a late entry.
        self._check_expiry(spec)
        t = {"strategy": self.strategy, "id": self.req, "account": self.account, "target": self.target,
             "symbol": sym, "side": side, "venue": self.v.env_id() if hasattr(self.v, "env_id") else self.v.kind,
             "status": "uncertain", "simulated": bool(self.v.simulated), "created": self.clock(), "trader": trader,
             "entry": txt(entry), "qty": txt(qty), "remaining": "0", "sl": sl, "max_risk_dist": None,
             "tps": tps, "hits": [], "split_total": txt(min(HUNDRED, sum((D(x["w"]) for x in tps), D0))),
             "spec": spec, "f": {k: v for k, v in f.items() if k != "caps"}, "caps": caps, "orders": [],
             "max_risk": meta.get("risk_usdt"), "budget": budget, "sl0": sl}
        if entry_deadline:
            t["entry_deadline"] = entry_deadline
        self.store.save(t)
        try:
            o = self._entry_order(t)
        except Rejected as e:
            t["status"] = "rejected"
            self.store.save(t)
            deny("blocked_exchange_rejected", f"El exchange rechazó la entrada: {e}")
        except Exception as e:
            return self._result(t, "blocked_uncertain", reason=f"Resultado de la entrada incierto; se reconciliará: {e}",
                                quantity=txt(qty))
        out = self._after_entry(t, o)
        out.update({"quantity": txt(qty), "notional_usdt": txt(notional), "external_id": o["cid"], **meta})
        if spec.get("_from_profile"):
            out["from_profile"] = spec["_from_profile"]
        return out

    def _after_entry(self, t, o):
        if o["state"] == "open" and D(o["filled"]) == 0 and o["kind"] == "limit":
            t["status"] = "pending"
            self.store.save(t)
            return self._result(t, "applied", reason="Entrada límite pendiente; la protección se coloca al ejecutarse.")
        return self._settle_entry(t, o)

    def _settle_entry(self, t, o):
        if o["state"] == "open":
            # Never carry a partially filled, unprotected entry: keep and protect what filled.
            try:
                self._cancel(t, o)
            except Exception as e:
                if D(o["filled"]) == 0:
                    t["status"] = "uncertain"
                    self.store.save(t)
                    return self._result(t, "blocked_uncertain", reason=f"Entrada sin confirmar: {e}")
                t["cancel_entry_later"] = True
        if D(t["remaining"]) <= 0:
            t["status"] = "cancelled"
            self.store.save(t)
            return self._result(t, "skipped_not_filled", reason="La entrada no se ejecutó.")
        t["status"] = "open"
        self.store.save(t)
        try:
            self._protect(t, first=True)
        except ProtectionFailed as e:
            return self._emergency(t, str(e))
        return self._result(t, "applied")

    # ------------------------------------------------------------ protection
    def _alloc(self, t, qty):
        tps = t["tps"]
        total = D(t["split_total"])
        if not tps:
            return []
        wsum = sum(D(x["w"]) for x in tps)
        pcts = [x and D(x["w"]) * total / wsum for x in tps]
        pcts[-1] += total - sum(pcts)
        f = t["f"]

        def small(i, q):
            px = D(t["sl"]) if (self.market == "spot" and t["sl"]) else D(tps[i]["price"])
            return q < D(f.get("min_qty")) or q * px < D(f["min_notional"])
        alloc = [(tps[i], q) for i, q in T.split_quantities(qty, pcts, f["step_size"], small)]
        if len(alloc) < len(tps):
            self.notes.append(f"{len(tps) - len(alloc)} take profit fusionado(s) u omitido(s) por el mínimo del exchange")
        return alloc

    def _sellable(self, t):
        q = self._rem(t)
        if self.market == "spot" and not t["simulated"]:
            q = min(q, T.floor_tick(self.v.base_free(t["symbol"]), t["f"]["step_size"]))
        elif self.market == "futures" and not t["simulated"]:
            pos = self.v.position(t["symbol"]) * (1 if t["side"] == "BUY" else -1)
            q = min(q, T.floor_tick(max(pos, D0), t["f"]["step_size"]))
        return q

    def _send_stop(self, t, qty):
        close_all = t["spec"].get("sl_mode") == "close_position"
        return self._send(t, self._name(t, "sl"), "stop", T.opposite(t["side"]), qty, stop=t["sl"],
                          reduce_only=True, close_position=close_all or None)

    def _send_trailing(self, t, qty):
        tr = t["spec"]["trailing"]
        act = tr.get("activation_price")
        if act:
            act = T.tp_round(act, t["side"], t["f"]["tick_size"])
            if not T.tp_ok(act, self.v.price(t["symbol"]), t["side"]):
                act = None  # activation level already passed: trail from here
        return self._send(t, self._name(t, "trail"), "trailing", T.opposite(t["side"]), qty,
                          callback=tr["callback_pct"], activation=act, reduce_only=True)

    def _send_tps(self, t, qty):
        for tp, q in self._alloc(t, qty):
            try:
                self._send(t, self._name(t, f"tp{tp['i']}"), "take_profit", T.opposite(t["side"]), q,
                           stop=tp["price"], tp_index=tp["i"], reduce_only=True)
            except (Rejected, TransportError, Blocked) as e:
                self.notes.append(f"TP{tp['i']} no colocado: {e}")

    def _protect(self, t, first=False):
        spec = t["spec"]
        try:
            qty = self._sellable(t)
        except Exception as e:
            raise ProtectionFailed(f"no se pudo leer la posición ({e})")
        if qty <= 0:
            raise ProtectionFailed("no hay saldo disponible para proteger")
        if self.market == "spot":
            # Fees charged in the base asset slightly shrink the sellable amount.
            if qty >= D(t["remaining"]) * Decimal("0.99"):
                t["remaining"] = txt(qty)
            elif t["sl"]:
                raise ProtectionFailed("saldo base insuficiente para proteger toda la posición")
            return self._protect_spot(t, qty)
        if t["sl"]:
            try:
                self._send_stop(t, qty)
            except Exception as e:
                raise ProtectionFailed(str(e))
        self._send_tps(t, qty)
        if spec.get("trailing") and not self._live(t, ("trailing",)):
            try:
                self._send_trailing(t, qty)
            except Exception as e:
                if not t["sl"]:
                    raise ProtectionFailed(f"trailing: {e}")
                self.notes.append(f"Trailing no colocado; sigue activo el stop fijo: {e}")

    def _protect_spot(self, t, qty):
        tr = t["spec"].get("trailing") or {}
        cb = tr.get("callback_pct")
        stop = {} if cb else ({"stop": t["sl"]} if t["sl"] else {})
        if cb:
            stop = {"callback": cb}
        left = qty
        for tp, q in self._alloc(t, qty):
            if stop:
                try:
                    self._send(t, self._name(t, f"oco{tp['i']}"), "oco", "SELL", q, tp=tp["price"], tp_index=tp["i"], **stop)
                except Exception as e:
                    # Fall back to the plain stop for this slice rather than dropping protection.
                    self.notes.append(f"OCO de TP{tp['i']} rechazada; se protege solo con stop: {e}")
                    if not isinstance(e, Rejected):
                        raise ProtectionFailed(str(e))
                    continue
            else:
                try:
                    self._send(t, self._name(t, f"tp{tp['i']}"), "take_profit", "SELL", q, stop=tp["price"], tp_index=tp["i"])
                except Exception as e:
                    self.notes.append(f"TP{tp['i']} no colocado: {e}")
            left -= q
        if left > 0 and stop:
            try:
                self._send(t, self._name(t, "trail" if cb else "sl"), "trailing" if cb else "stop", "SELL", left, **stop)
            except Exception as e:
                raise ProtectionFailed(str(e))

    def _cancel_all(self, t):
        errs = []
        # Take profits first so the stop is the last protection removed.
        for o in sorted(self._live(t), key=lambda o: o["kind"] in ("stop", "trailing", "oco")):
            try:
                self._cancel(t, o)
            except Exception as e:
                errs.append(f"{o['leg']}: {e}")
        return errs

    def _exit(self, t, qty, name):
        if not t["simulated"] and self.market == "futures" and self.v.limits:
            pos = self.v.position(t["symbol"]) * (1 if t["side"] == "BUY" else -1)
            qty = min(qty, T.floor_tick(max(pos, D0), t["f"]["step_size"]))
            if qty <= 0:
                return None
        ref = t.get("avg") or t["entry"]
        if t["simulated"]:
            ref = txt(self.v.price(t["symbol"]))
        return self._send(t, name, "market", T.opposite(t["side"]), qty, reduce_only=True, ref_price=ref, role="exit")

    def _flat(self, t):
        if self._rem(t) <= 0:
            return True
        if self.market == "spot":
            return self._rem(t) < D(t["f"].get("min_qty")) or self._rem(t) * D(t.get("avg") or t["entry"]) < D(t["f"]["min_notional"])
        return not t["simulated"] and self.v.position(t["symbol"]) * (1 if t["side"] == "BUY" else -1) <= 0

    def _finish(self, t):
        errs = self._cancel_all(t)
        if errs:
            t["status"], t["closing"] = "closing", True
            self.store.save(t)
            return errs
        t["status"] = "closed"
        t.pop("closing", None)
        self.store.save(t)
        return []

    def _emergency(self, t, why):
        """Safety rule: an entry whose stop could not be placed is closed at market at once."""
        t["status"], t["emergency"] = "closing", why[:200]
        self.store.save(t)
        self._cancel_all(t)
        try:
            for o in t["orders"]:
                if o.get("role") == "entry" and o["state"] == "open":
                    self._cancel(t, o)
            qty = self._sellable(t) if self.market == "spot" else self._rem(t)
            if qty > 0:
                self._exit(t, qty, self._name(t, "emergency"))
            if not self._flat(t):
                raise TransportError(None, "quedó cantidad abierta")
        except Exception as e:
            return self._result(t, "blocked_emergency_close_failed", quantity=t["remaining"],
                                reason=f"URGENTE: sin stop loss ({why}) y falló el cierre de emergencia ({e}). Se reintentará; revisa la posición.")
        self._finish(t)
        return self._result(t, "blocked_protection_failed",
                            reason=f"No se pudo colocar el stop loss ({why}); la posición se cerró de inmediato a mercado.")

    def _reprotect(self, t):
        try:
            if self._flat(t):
                self._finish(t)
                return None
            self._protect(t)
        except ProtectionFailed as e:
            return self._emergency(t, str(e))
        self.store.save(t)
        return None

    # ------------------------------------------------------------ leader events
    def _target(self, ev, required=True):
        if "ref" in ev:
            t = self.store.get(self.strategy, ev["ref"], self.account)
            if t and ev.get("symbol") and ev["symbol"] != t["symbol"]:
                bad("ref y symbol no corresponden a la misma operación.")
        else:
            rows = self.store.active(strategy=self.strategy, account=self.account, symbol=ev["symbol"])
            t = rows[-1] if rows else None
        if not t or t["status"] not in ACTIVE:
            if required:
                deny("skipped_no_position", "No hay una operación activa en esta cuenta para ese evento.")
            return None
        self.refresh(t)
        if t["status"] not in ACTIVE:
            deny("skipped_no_position", "La operación ya estaba cerrada.")
        if t["status"] != "open" and t["status"] != "pending":
            deny("blocked_uncertain", "La operación está en revisión; espera al siguiente ciclo.")
        if self.caps.get("trader"):
            self.caps["trader"]({"symbol": t["symbol"], "side": t["side"]})
        return t

    def _need_protection(self):
        if not self.v.protective_allowed():
            bad("allow_reduce_only está desactivado.")

    def _tick(self, t):
        return Decimal(t["f"]["tick_size"])

    def _ref_price(self, t):
        return D(t["entry"]) if t["status"] == "pending" else self.v.price(t["symbol"])

    def _do_cancel_entry(self, ev):
        t = self._target(ev)
        if t["status"] != "pending":
            deny("skipped_not_pending", "La entrada ya se ejecutó; usa close para cerrar.")
        o = self._cancel(t, self._find_entry(t))
        if D(t["remaining"]) > 0:
            return self._settle_entry(t, o)
        t["status"] = "cancelled"
        self.store.save(t)
        return self._result(t, "applied", reason="Entrada pendiente cancelada.")

    def _do_modify_entry(self, ev):
        t = self._target(ev)
        if t["status"] != "pending":
            deny("skipped_not_pending", "La entrada ya se ejecutó; no se puede modificar.")
        spec = copy.deepcopy(t["spec"])
        for k in ("price", "time_in_force", "post_only", "stop_loss", "take_profits"):
            if k in ev:
                spec[k] = ev[k]
        if "time_in_force" in ev and ev["time_in_force"] != "GTC" and "post_only" not in ev:
            spec.pop("post_only", None)
        if spec.get("post_only") and spec.get("time_in_force", "GTC") != "GTC":
            bad("post_only solo se admite con GTC.")
        self._check_limits(spec)
        spec["_from_profile"] = ["auto_breakeven"]
        spec.pop("trailing_forced", None)
        self.notes += T.apply_guards(spec, self.g, self.market)
        tick, f = self._tick(t), t["f"]
        entry = T.entry_round(spec["price"], t["side"], tick)
        sl, tps = self._levels(t["side"], entry, spec.get("stop_loss"), spec.get("take_profits") or [], tick)
        self._check_caps(spec, t["caps"], entry)
        saved = self.sizing
        if self.sizing.get("mode") is None and t["budget"]["mode"] != "fixed":
            self.sizing = {"mode": t["budget"]["mode"], "pct": t["budget"]["pct"]}
        o = self._find_entry(t)
        if self.market == "spot":
            avail = getattr(self.v, "available", None)
            if avail:  # funds held by the old order are released when it is replaced
                self.v.available = lambda s: avail(s) + D(t["qty"]) * D(t["entry"])
        try:
            qty, notional, meta, skip = self._size(spec, entry, f)
        finally:
            self.sizing = saved
            if self.market == "spot" and "available" in vars(self.v):
                del self.v.available
        if skip:
            deny("skipped_below_min_notional", skip + " Se mantiene la entrada anterior.")
        if self.rate:
            self.rate()
        self._cancel(t, o)
        if D(t["remaining"]) > 0:
            self.notes.append("la entrada se ejecutó antes de modificarla; se protegió la original")
            return self._settle_entry(t, o)
        t.update(spec=spec, entry=txt(entry), qty=txt(qty), sl=sl, tps=tps, max_risk=meta.get("risk_usdt"),
                 split_total=txt(min(HUNDRED, sum((D(x["w"]) for x in tps), D0))), status="uncertain")
        self.store.save(t)
        try:
            o = self._entry_order(t)
        except Rejected as e:
            t["status"] = "cancelled"
            self.store.save(t)
            return self._result(t, "blocked_exchange_rejected", reason=f"Entrada anterior cancelada y la nueva fue rechazada: {e}")
        except Exception as e:
            return self._result(t, "blocked_uncertain", reason=f"Resultado incierto: {e}")
        return {**self._after_entry(t, o), "quantity": txt(qty), "notional_usdt": txt(notional), **meta}

    def _new_stop(self, t, value, bps=None):
        side = t["side"]
        base = D(t.get("avg") or t["entry"])
        if value == T.BREAKEVEN:
            new = T.breakeven_price(base, side, bps if bps is not None else t["spec"].get("breakeven_offset_bps"), self._tick(t))
        else:
            new = T.toward_entry(value, side, self._tick(t))
        old = D(t["sl"]) if t["sl"] else None
        if not T.stop_ok(new, self._ref_price(t), side):
            bad("El nuevo stop quedaría cruzado con el precio actual; usa close si quieres salir.")
        if old is not None and T.tighter(old, new, side) and not self.g.get("allow_stop_loosening", False):
            deny("blocked_stop_loosening", f"Se mantiene el stop {txt(old)}: moverlo a {txt(new)} aumentaría el riesgo.")
        if old is not None and T.tighter(old, new, side):
            risk = max(D0, (base - new) if side == "BUY" else (new - base)) * (self._rem(t) or D(t["qty"]))
            mx = self.caps.get("max_risk_pct")
            if mx is not None and risk > self.v.equity(t["symbol"]) * Decimal(str(mx)) / 100:
                self._cap_error("risk", "blocked_risk", f"El nuevo stop supera el riesgo máximo local ({mx}%).")
        return new

    def _replace_stop(self, t, new):
        """Futures: new stop first, then drop the old one. Spot: funds are locked, so cancel and rebuild."""
        old = t["sl"]
        if old and D(old) == new:
            return self._result(t, "applied", reason="El stop ya estaba en ese precio.")
        if t["status"] == "pending":
            t["sl"] = t["spec"]["stop_loss"] = txt(new)
            self.store.save(t)
            return self._result(t, "applied", reason="Stop actualizado para cuando se ejecute la entrada.")
        if self.market == "spot":
            return self._rebuild_spot(t, {"sl": txt(new)}, {"trailing": None} if t["spec"].get("trailing") else {})
        olds = self._live(t, ("stop",))
        qty = self._sellable(t)
        t["sl"] = txt(new)
        swap = t["spec"].get("sl_mode") == "close_position"
        if swap:  # Binance allows one closePosition stop per direction
            for o in olds:
                self._cancel(t, o)
        try:
            self._send_stop(t, qty)
        except Exception as e:
            if swap or any(o["state"] == "sending" for o in t["orders"]) or not olds:
                return self._emergency(t, str(e))
            t["sl"] = old
            self.store.save(t)
            return self._result(t, "blocked_exchange_rejected", reason=f"No se pudo mover el stop; sigue el anterior ({old}): {e}")
        for o in olds:
            try:
                self._cancel(t, o)
            except Exception:
                o["stale"] = True
        self.store.save(t)
        return self._result(t, "applied", reason=f"Stop movido de {old} a {txt(new)}.")

    def _rebuild_spot(self, t, fields, spec_fields):
        if t["spec"].get("trailing") and "trailing" in spec_fields and not spec_fields["trailing"] and "sl" in fields:
            self.notes.append("en spot el stop fijo sustituye al trailing")
        if t["caps"].get("no_oco") and fields.get("sl") and t["tps"]:
            fields = {**fields, "tps": [], "split_total": "0"}
            spec_fields = {**spec_fields, "take_profits": []}
            self.notes.append("take profit retirados para colocar el stop loss")
        if self._cancel_all(t):
            return self._emergency(t, "no se pudieron reemplazar las protecciones")
        t.update(fields)
        t["spec"].update(spec_fields)
        return self._reprotect(t) or self._result(t, "applied")

    def _do_move_stop(self, ev):
        t = self._target(ev)
        self._need_protection()
        return self._replace_stop(t, self._new_stop(t, ev["stop_loss"], ev.get("breakeven_offset_bps")))

    def _do_modify_tp(self, ev):
        t = self._target(ev)
        self._need_protection()
        if t["caps"].get("no_oco") and t["sl"]:
            deny("skipped_no_tp" if self.g.get("_follower") else "blocked_unsupported",
                 f"{self.v.kind}: no combina stop loss y take profit en spot.")
        ref, tick, side = self._ref_price(t), self._tick(t), t["side"]
        total = t["split_total"]
        if "tp_index" in ev:
            tps = copy.deepcopy(t["tps"])
            hit = next((x for x in tps if x["i"] == ev["tp_index"]), None)
            if not hit:
                deny("skipped_no_tp", f"TP{ev['tp_index']} no está activo (ya ejecutado o inexistente).")
            hit["price"] = txt(T.tp_round(ev["price"], side, tick))
            self._levels(side, ref, None, [{"price": x["price"], "pct": x["w"]} for x in tps], tick)
        else:
            start = max(t["hits"], default=0)
            _, tps = self._levels(side, ref, None, ev["take_profits"], tick)
            for x in tps:
                x["i"] += start
            total = txt(min(HUNDRED, sum((D(x["w"]) for x in tps), D0)))
        spec_tps = [{"price": x["price"], "pct": x["w"]} for x in tps]
        if t["status"] == "pending":
            t.update(tps=tps, split_total=total)
            t["spec"]["take_profits"] = spec_tps
            self.store.save(t)
            return self._result(t, "applied")
        if self.market == "spot":
            return self._rebuild_spot(t, {"tps": tps, "split_total": total}, {"take_profits": spec_tps})
        todo = [o for o in self._live(t, ("take_profit",)) if "tp_index" not in ev or o.get("tp_index") == ev["tp_index"]]
        qty_one = sum((D(o["qty"]) - D(o["filled"]) for o in todo), D0)
        n_before = self._rem(t)
        for o in todo:
            self._cancel(t, o)
        moved = n_before - self._rem(t)
        self.notes.clear()
        if "tp_index" in ev:
            if ev["tp_index"] in t["hits"]:
                return self._result(t, "skipped_no_tp", reason="El take profit se ejecutó antes del cambio.")
            t["tps"] = tps
            self.store.save(t)
            if qty_one - moved > 0:
                try:
                    self._send(t, f"tp{ev['tp_index']}", "take_profit", T.opposite(side), qty_one - moved,
                               stop=hit["price"], tp_index=ev["tp_index"], reduce_only=True)
                except (Rejected, TransportError) as e:
                    self.notes.append(f"TP{ev['tp_index']} no colocado: {e}")
        else:
            t.update(tps=tps, split_total=total)
            self.store.save(t)
            self._send_tps(t, self._sellable(t))
        return self._result(t, "applied" if not any("no colocado" in n for n in self.notes) else "blocked_exchange_rejected")

    def _do_set_trailing(self, ev):
        t = self._target(ev)
        self._need_protection()
        tr = T.guard_trailing(ev["trailing"] or None, self.g)
        old_tr = t["spec"].get("trailing")
        if ev["trailing"] is False and old_tr and self.g.get("_follower"):
            deny("blocked_stop_loosening", "Un seguidor no retira protecciones: se mantiene el trailing.")
        ref = self._ref_price(t)
        if tr:
            why = self._check_trailing(tr, t["caps"], t["side"], ref, t["sl"])
            if why:
                deny("blocked_unsupported", f"{self.v.kind}: {why}")
        elif self.market == "spot" and self.g.get("require_stop_loss", True) and not T.stop_ok(t["sl"] or 0, ref, t["side"]):
            bad("No se puede quitar el trailing sin un stop válido.")
        if t["status"] == "pending":
            t["spec"]["trailing"] = tr
            self.store.save(t)
            return self._result(t, "applied")
        if self.market == "spot":
            return self._rebuild_spot(t, {}, {"trailing": tr})
        olds = self._live(t, ("trailing",))
        t["spec"]["trailing"] = tr
        if tr:
            try:
                self._send_trailing(t, self._sellable(t))
            except (Rejected, TransportError) as e:
                t["spec"]["trailing"] = old_tr
                self.store.save(t)
                deny("blocked_exchange_rejected", f"No se pudo colocar el trailing: {e}")
        for o in olds:
            self._cancel(t, o)
        self.store.save(t)
        return self._result(t, "applied")

    def _mirrored_tp(self, t, level):
        """The leader's take profit at 'level' filled. Never take the same profit twice."""
        level = T.tp_round(level, t["side"], self._tick(t))

        def near(o):
            px = D(o.get("tp") if o["kind"] == "oco" else o.get("stop"))
            return o.get("tp_index") and (o["kind"] in ("take_profit", "oco")) and px and abs(px - level) / level <= Decimal("0.001")

        mine = [o for o in t["orders"] if near(o)]
        if any(o["tp_index"] in t["hits"] for o in mine):
            return self._result(t, "skipped_tp_already_hit", reason=f"El take profit en {txt(level)} ya se ejecutó en esta cuenta.")
        live = [o for o in mine if o["state"] == "open"]
        if live:
            idx = live[0]["tp_index"]
            gone = next((x for x in t["tps"] if x["i"] == idx), None)
            if gone:
                rest = [x for x in t["tps"] if x["i"] != idx]
                wsum = sum((D(x["w"]) for x in t["tps"]), D0)
                share = D(t["split_total"]) * D(gone["w"]) / wsum
                left = HUNDRED - share
                t["split_total"] = txt(min(HUNDRED, (D(t["split_total"]) - share) * 100 / left)) if rest and left > 0 else "0"
                t["tps"] = rest
                t["hits"].append(idx)
                self.store.save(t)
        return None

    def _do_close(self, ev):
        t = self._target(ev)
        if ev.get("side") and ev["side"] != T.opposite(t["side"]):
            bad(f"Para cerrar esta operación el lado debe ser {T.opposite(t['side'])}.")
        pct = D(ev["close_pct"])
        if ev.get("price") and self.g.get("_follower") and t["status"] == "open" and pct < HUNDRED:
            before = {k: t[k] for k in ("tps", "split_total")} | {"hits": list(t["hits"])}
            done = self._mirrored_tp(t, D(ev["price"]))
            if done:
                return done
            try:
                r = self._close(t, pct)
            except Blocked:
                t.update(before)
                self.store.save(t)
                raise
            if r.get("decision") == "blocked_exchange_rejected":
                t.update(before)
                self.store.save(t)
                if self.market == "spot":
                    return self._rebuild_spot(t, before, {"take_profits": [{"price": x["price"], "pct": x["w"]} for x in before["tps"]]}) or r
            return r
        return self._close(t, pct)

    def _close(self, t, pct):
        if t["status"] == "pending":
            if pct < HUNDRED:
                deny("skipped_no_position", "La entrada sigue pendiente; no hay posición que cerrar parcialmente.")
            o = self._cancel(t, self._find_entry(t))
            if D(t["remaining"]) <= 0:
                t["status"] = "cancelled"
                self.store.save(t)
                return self._result(t, "applied", reason="Entrada pendiente cancelada.", quantity="0")
            t["status"] = "open"
        rem = self._rem(t)
        qty = T.floor_tick(rem * pct / HUNDRED, t["f"]["step_size"])
        if qty <= 0:
            deny("skipped_no_position", "La cantidad a cerrar redondea a 0.")
        if self.market == "spot" and pct < HUNDRED and (rem - qty) * D(t["sl"] or t.get("avg")) < D(t["f"]["min_notional"]):
            deny("skipped_below_min_notional", "El remanente quedaría por debajo del mínimo protegible; cierra el 100%.")
        if self.market == "spot" and self._cancel_all(t):
            return self._emergency(t, "no se pudieron liberar las protecciones")
        try:
            qty = min(qty, self._sellable(t))
            o = self._exit(t, qty, "close") if qty > 0 else None
        except Rejected as e:
            if t["caps"].get("release_to_close") and self._live(t):
                return self._close_released(t, qty, pct)
            if self.market == "spot":
                r = self._reprotect(t)
                if r:
                    return r
            return self._result(t, "blocked_exchange_rejected", reason=f"Cierre rechazado; la protección sigue activa: {e}")
        except Exception as e:
            t["status"] = "uncertain"
            self.store.save(t)
            return self._result(t, "blocked_uncertain", reason=f"Resultado del cierre incierto; se reconciliará: {e}")
        done = D(o["filled"]) if o else D0
        res = {"quantity": txt(done), "mode": "proportional_close", "close_pct": float(pct),
               "external_id": o["cid"] if o else None}
        if self._flat(t):
            errs = self._finish(t)
            if errs:
                self.notes.append("cancelación pendiente: " + "; ".join(errs))
            return self._result(t, "applied", reason="Posición cerrada y protecciones canceladas.", **res)
        if self.market == "spot":
            r = self._reprotect(t)
            return {**r, **res} if r else self._result(t, "applied", **res)
        r = self._resize(t)
        return {**r, **res} if r else self._result(t, "applied", **res)

    def _close_released(self, t, qty, pct):
        """Venues that count resting protections against a new reduce order: free them, close, protect again."""
        if self._cancel_all(t):
            return self._emergency(t, "no se pudieron liberar las protecciones")
        try:
            qty = min(qty, self._sellable(t))
            o = self._exit(t, qty, "close2") if qty > 0 else None
        except Rejected as e:
            return self._reprotect(t) or self._result(t, "blocked_exchange_rejected",
                                                      reason=f"Cierre rechazado; la protección sigue activa: {e}")
        except Exception as e:
            t["status"] = "uncertain"
            self.store.save(t)
            return self._result(t, "blocked_uncertain", reason=f"Resultado del cierre incierto; se reconciliará: {e}")
        res = {"quantity": o["filled"] if o else "0", "mode": "proportional_close", "close_pct": float(pct),
               "external_id": o["cid"] if o else None}
        if self._flat(t):
            self._finish(t)
            return self._result(t, "applied", reason="Posición cerrada y protecciones canceladas.", **res)
        return {**(self._reprotect(t) or self._result(t, "applied")), **res}

    def _resize(self, t, stop_too=True):
        rem = self._sellable(t)
        if t["sl"] and stop_too and t["spec"].get("sl_mode") != "close_position":
            olds = self._live(t, ("stop",))
            try:
                self._send_stop(t, rem)
                for o in olds:
                    self._cancel(t, o)
            except (Rejected, TransportError) as e:
                if not [o for o in self._live(t, ("stop",)) if o["state"] == "open"]:
                    return self._emergency(t, str(e))
        for o in self._live(t, ("take_profit",)):
            self._cancel(t, o)
        self._send_tps(t, self._sellable(t))
        if stop_too and self._live(t, ("trailing",)):
            olds = self._live(t, ("trailing",))
            try:
                self._send_trailing(t, rem)
                for o in olds:
                    self._cancel(t, o)
            except (Rejected, TransportError) as e:
                self.notes.append(f"trailing no redimensionado: {e}")
        return None

    # ------------------------------------------------------------ monitoring
    def monitor(self):
        out = []
        for t in self.store.active(strategy=self.strategy, account=self.account, target=self.target):
            try:
                self.notes = []
                r = self.refresh(t)
                if r:
                    out.append(r)
            except Exception as e:
                if not isinstance(e, (TransportError, Rejected, Blocked)):
                    raise
                out.append(self._result(t, "blocked_monitor", reason=f"No se pudo revisar la operación: {e}"))
        return out

    def refresh(self, t):
        env = self.v.env_id() if hasattr(self.v, "env_id") else self.v.kind
        if not getattr(self.v, "preview", False) and (env != t["venue"] or bool(self.v.simulated) != t["simulated"]):
            deny("blocked_risk", "La operación pertenece a otro modo o servidor del exchange.")
        outer, self.req = self.req, t["id"][:38] + "~m"
        try:
            return self._refresh(t)
        finally:
            self.req = outer

    def _refresh(self, t):
        before, hits = t["status"], len(t["hits"])
        for o in list(t["orders"]):
            if o["state"] in ("open", "sending"):
                if o.get("stale"):
                    self._cancel(t, o)
                    continue
                r = self.v.status(dict(o))
                if r["state"] == "missing" and o["state"] == "sending" and self.clock() - o["created"] < 60:
                    return None  # give the exchange time to show it
                self._absorb(t, o, r)
        entries = [o for o in t["orders"] if o.get("role") == "entry"]
        if t["status"] == "closing" and t.get("emergency") :
            return self._emergency(t, t["emergency"])
        if t["status"] == "closing":
            self._finish(t)
            return self._result(t, "trade_closed", reason="Limpieza de protecciones completada.") if t["status"] == "closed" else None
        if before == "uncertain":
            if not entries or (D(t.get("filled")) == 0 and entries[-1]["state"] != "open"):
                t["status"] = "cancelled"
                self.store.save(t)
                return self._result(t, "trade_cancelled", reason="La entrada incierta no existe en el exchange.")
        if before in ("pending", "uncertain") and entries and entries[-1]["state"] == "open" and not D(t.get("filled")):
            if t.get("entry_deadline") and self.clock() >= t["entry_deadline"]:
                o = self._cancel(t, entries[-1])
                if D(t["remaining"]) > 0:
                    return self._settle_entry(t, o)
                t["status"] = "cancelled"
                self.store.save(t)
                return self._result(t, "trade_cancelled", reason="La entrada límite por deslizamiento venció sin ejecutarse.")
            t["status"] = "pending"
            self.store.save(t)
            return None
        if D(t["remaining"]) > 0 and self._flat(t) or (D(t.get("filled")) and D(t["remaining"]) <= 0):
            self._finish(t)
            return self._result(t, "trade_closed", reason="Operación cerrada en el exchange; protecciones restantes canceladas.")
        if before == "pending":
            r = self._settle_entry(t, entries[-1])
            if r["decision"] == "applied":
                r = self._result(t, "trade_opened", reason="Entrada ejecutada y protegida.", quantity=t.get("filled"))
            return r
        if t["status"] not in ("open", "uncertain"):
            return None
        t["status"] = "open"
        self.store.save(t)
        # Protection must still cover the position.
        rem, covered = self._rem(t), D0
        for o in self._live(t):
            if o["kind"] in ("stop", "oco") or (o["kind"] == "trailing" and (self.market == "spot" or not t["sl"])):
                covered += rem if o.get("close_position") else D(o["qty"]) - D(o["filled"])
        if (t["sl"] or (t["spec"].get("trailing") and self.market == "spot")) and covered + D(t["f"]["step_size"]) <= rem:
            if before == "uncertain" or self.market == "spot":
                self._cancel_all(t)
                r = self._reprotect(t)
                return r or self._result(t, "trade_protected", reason="Protecciones restablecidas.")
            return self._emergency(t, "el stop loss desapareció del exchange")
        n = t["spec"].get("auto_breakeven") or 0
        if n and not t.get("be_done") and any(h >= n for h in t["hits"]):
            be = T.breakeven_price(t.get("avg") or t["entry"], t["side"], t["spec"].get("breakeven_offset_bps"), self._tick(t))
            if t["sl"] and not T.tighter(be, t["sl"], t["side"]):
                t["be_done"] = True
                self.store.save(t)
            elif self.market == "spot" and t["spec"].get("trailing"):
                t["be_done"] = True
                self.store.save(t)
            elif not T.stop_ok(be, self.v.price(t["symbol"]), t["side"]):
                return self._emergency(t, "el precio volvió por debajo del breakeven antes de mover el stop")
            else:
                r = self._replace_stop(t, be)
                if r["decision"] != "applied":
                    return r
                t["be_done"] = True
                self.store.save(t)
                r.update(decision="trade_breakeven", reason=f"TP{n} alcanzado; stop movido a breakeven ({txt(be)}).")
                return r
        if len(t["hits"]) > hits:
            return self._result(t, "trade_tp_hit", reason="Take profit ejecutado: " + ", ".join(f"TP{h}" for h in t["hits"][hits:]))
        return None

"""Leader side of copy trading: turns manual trades and strategy signals into master events.

Every source (the account watcher, TradingView alerts, the local signal API) goes through
LeaderHub.submit, which applies the strategy's daily limits, validates and encodes the event and
queues it. flush() publishes the queue to HEL in order. HEL only records and distributes.
"""
import hashlib
import json
import math
import threading
import time
from decimal import Decimal, ROUND_DOWN

from . import public_stats as PS
from . import trade_spec as T
from .copy_trade import DEFAULT_HISTORY, check_history, check_side_key
from .security import FIXED_ADAPTERS, Blocked, adapter_kind, custom_service_name, deny
from .stats import Chain, calc_raw, encode_head, outcome, production, q, read_key, write_key
from .leader_exec import LocalExec
from .trade_engine import Store
from .trade_router import compose, copy_strategies, history_key
from .trade_spec import D0, txt
from .trade_venues import CAPS, D
from .transport import TransportError

TOP_KEYS = {"strategies", "signal_port", "tradingview_port"}
KEYS = {"enabled", "service", "watch", "signals", "symbols", "symbol_map", "group_window_s", "settle_window_s",
        "publish_without_stop", "watch_transport", "poll_interval_s", "entry_ttl_s", "daily_max_loss_pct",
        "daily_max_trades", "day_utc_offset_min", "history_slots", "min_gap_s", "stats_key", "equity_override",
        "max_signals_per_minute", "include_equity_pct", "default_risk_pct", "execute_on_leader",
        "max_entry_deviation_pct", "public_stats", "public_stats_scope"}
CHANNELS = ("tradingview", "api")
DEFAULT_PORT = 8788
MAX_QUEUE = 50
LOCK = threading.RLock()  # watcher, signals and panel share one process


def _no(msg):
    deny("blocked_allowlist", msg)


def _int(c, k, lo, hi, where):
    if k in c and (type(c[k]) is not int or not lo <= c[k] <= hi):
        _no(f"{where}.{k} debe ser un entero entre {lo} y {hi}.")


def _num(c, k, hi, where):
    v = c.get(k)
    if v is not None and (type(v) not in (int, float) or not math.isfinite(v) or v <= 0 or (hi and v > hi)):
        _no(f"{where}.{k} debe ser un número positivo" + (f" de hasta {hi}." if hi else "."))


def leader_strategies(cfg):
    lead = cfg.get("leader") if isinstance(cfg, dict) else None
    s = lead.get("strategies") if isinstance(lead, dict) else None
    return s if isinstance(s, dict) else {}


def _mirrors_itself(cfg, name, svc):
    return any(((sub.get("mirror_strategies") or {}).get(name) or {}).get("target_service") == svc
               for sub in (cfg.get("subaccounts") or {}).values() if isinstance(sub, dict))


def executes_locally(cfg, name):
    """Signals also trade on the leader's own account unless turned off. Needs an account to trade on."""
    c = leader_strategies(cfg).get(name) or {}
    svc = c.get("service")
    if not svc:
        return False
    if "execute_on_leader" in c:
        return c["execute_on_leader"] is True
    return not _mirrors_itself(cfg, name, svc)


def keeps_stats(c):
    return bool(c.get("stats_key") or c.get("public_stats"))


def validate_leader(cfg):
    lead = cfg.get("leader")
    if lead is None:
        return cfg
    if not isinstance(lead, dict) or set(lead) - TOP_KEYS:
        _no("Configuración de leader no válida.")
    _int(lead, "signal_port", 1024, 65535, "leader")
    _int(lead, "tradingview_port", 1024, 65535, "leader")
    if lead.get("tradingview_port") and lead["tradingview_port"] == lead.get("signal_port", DEFAULT_PORT):
        _no("tradingview_port debe ser distinto de signal_port.")
    strategies = lead.get("strategies", {})
    if not isinstance(strategies, dict) or len(strategies) > 10:
        _no("leader.strategies admite hasta 10 estrategias.")
    watched, side_keys = set(), set()
    for name, c in strategies.items():
        w = f"leader.{name}"
        if not custom_service_name(name) or name in FIXED_ADAPTERS or name in (cfg.get("service_adapters") or {}):
            _no(f"Nombre de estrategia de líder no válido: {str(name)[:40]}.")
        if name in copy_strategies(cfg):
            _no(f"{w}: no puedes liderar y copiar la misma estrategia.")
        if not isinstance(c, dict) or set(c) - KEYS:
            _no(f"{w}: campos no permitidos.")
        for k in ("enabled", "watch", "publish_without_stop", "include_equity_pct", "execute_on_leader"):
            if k in c and type(c[k]) is not bool:
                _no(f"{w}.{k} debe ser booleano.")
        svc = c.get("service")
        if svc is not None and (adapter_kind(cfg, svc) not in CAPS or svc not in cfg.get("services", [])):
            _no(f"{w}.service debe ser un servicio de exchange habilitado.")
        if c.get("watch"):
            if not svc:
                _no(f"{w}: watch requiere service.")
            if svc in watched:
                _no(f"{w}: {svc} ya está vigilado por otra estrategia.")
            watched.add(svc)
            for sub in (cfg.get("subaccounts") or {}).values():
                if ((sub.get("mirror_strategies") or {}).get(name) or {}).get("target_service") == svc:
                    _no(f"{w}: la cuenta vigilada no puede espejar su propia estrategia.")
        if c.get("execute_on_leader"):
            if not svc:
                _no(f"{w}: execute_on_leader requiere service.")
            if _mirrors_itself(cfg, name, svc):
                _no(f"{w}: {svc} ya espeja esta estrategia; desactiva execute_on_leader o ese espejo.")
        _num(c, "max_entry_deviation_pct", 20, w)
        ps = c.get("public_stats", False)
        if type(ps) is not bool:
            PS.check_log_id(ps, f"{w}.public_stats")
            if ps in side_keys:
                _no(f"{w}.public_stats: cada estrategia necesita su propio registro público.")
            side_keys.add(ps)
        if c.get("public_stats_scope", "org") not in ("org", "agent"):
            _no(f"{w}.public_stats_scope: org o agent.")
        ch = c.get("signals", [])
        if not isinstance(ch, list) or any(x not in CHANNELS for x in ch):
            _no(f"{w}.signals: usa tradingview y/o api.")
        if "tradingview" in ch and not lead.get("tradingview_port"):
            _no(f"{w}: tradingview requiere leader.tradingview_port.")
        syms = c.get("symbols")
        if syms is not None and (not isinstance(syms, list) or len(syms) > 50 or
                                 any(not isinstance(s, str) or not T.SYMBOL_RE.fullmatch(s) for s in syms)):
            _no(f"{w}.symbols no válido.")
        smap = c.get("symbol_map", {})
        if not isinstance(smap, dict) or len(smap) > 50 or any(
                not isinstance(v, str) or not T.SYMBOL_RE.fullmatch(v) for v in [*smap, *smap.values()]):
            _no(f"{w}.symbol_map no válido.")
        if c.get("watch_transport", "auto") not in ("auto", "poll"):
            _no(f"{w}.watch_transport: auto o poll.")
        for k, lo, hi in (("group_window_s", 0, 300), ("settle_window_s", 0, 60), ("poll_interval_s", 2, 300),
                          ("entry_ttl_s", 30, 86400), ("daily_max_trades", 1, 1000), ("day_utc_offset_min", -720, 840),
                          ("min_gap_s", 0, 600), ("max_signals_per_minute", 1, 120)):
            _int(c, k, lo, hi, w)
        _num(c, "daily_max_loss_pct", 100, w)
        _num(c, "default_risk_pct", 25, w)
        _num(c, "equity_override", None, w)
        n = check_history(c, w)
        if n and len(name) > 36:
            _no(f"{w}: nombre demasiado largo para history_slots.")
        if c.get("stats_key") is not None:
            check_side_key(cfg, c["stats_key"], f"{w}.stats_key")
            if c["stats_key"] in side_keys:
                _no(f"{w}.stats_key repetida.")
            side_keys.add(c["stats_key"])
    return cfg


def pct_text(v, cap):
    """Round a percentage down so followers never take more than the leader did."""
    v = Decimal(v)
    if v > cap:
        T.bad(f"El tamaño {txt(v.quantize(Decimal('0.01')))}% supera el máximo publicable ({cap}%).")
    r = v.quantize(Decimal("0.001"), rounding=ROUND_DOWN)
    if r <= 0:
        T.bad("El tamaño de la operación es demasiado pequeño para publicarse.")
    return txt(r)


def leader_sizing(entry, qty, equity, sl=None, leverage=1, both=False):
    """The fraction of equity the leader actually used."""
    entry, qty, equity = Decimal(entry), Decimal(qty), Decimal(equity)
    if equity <= 0:
        T.bad("Capital del líder no disponible.")
    margin = entry * qty / Decimal(leverage or 1) / equity * 100
    out = {}
    if sl is not None:
        out["risk_pct"] = pct_text(abs(entry - Decimal(sl)) * qty / equity * 100, 25)
        if both and margin <= 100:
            out["equity_pct"] = pct_text(margin, 100)
    else:
        out["equity_pct"] = pct_text(margin, 100)
    return out


def source_kind(venue):
    if venue is None or not hasattr(venue, "env_id"):
        return "simulated"
    return "exchange" if production(venue.env_id()) else "testnet"


class LeaderHub:
    def __init__(self, cfg, ledger, source, venues=None, clock=time.time):
        self.cfg, self.ledger, self.source, self.clock = cfg, ledger, source, clock
        self.venues = venues or {}
        self.store = Store(ledger)
        self.db = ledger.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS leader_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, strategy TEXT, req TEXT,
            record TEXT, status TEXT, created REAL, revision INTEGER, UNIQUE(strategy, req));
        CREATE TABLE IF NOT EXISTS leader_trades(strategy TEXT, trade_id TEXT, symbol TEXT, status TEXT, data TEXT,
            PRIMARY KEY(strategy, trade_id));
        CREATE TABLE IF NOT EXISTS leader_days(strategy TEXT, day INTEGER, trades INTEGER, pnl TEXT,
            PRIMARY KEY(strategy, day));
        """)
        self.local = LocalExec(self, LOCK)

    # ---------------------------------------------------------- helpers
    def conf(self, s):
        c = leader_strategies(self.cfg).get(s)
        if c is None:
            _no("Estrategia de líder desconocida.")
        return c

    def venue(self, s):
        return self.venues.get(self.conf(s).get("service"))

    def _meta(self, k, v=...):
        if v is ...:
            raw = self.store.meta("lead:" + k)
            return json.loads(raw) if raw else None
        self.store.meta("lead:" + k, json.dumps(v))

    def _log(self, decision, s, req=None, reason=None, **kw):
        return self.ledger.audit(decision, service=s, request_id=req, reason=reason, **kw)

    def new_id(self, s, seed=None):
        if seed is None:
            n = (self._meta("seq") or 0) + 1
            self._meta("seq", n)
            seed = f"{n}:{self.clock()}"
        return "t" + hashlib.sha256(f"{self.cfg['agent_id']}:{s}:{seed}".encode()).hexdigest()[:11]

    def equity(self, s, symbol):
        c = self.conf(s)
        if c.get("equity_override"):
            return D(c["equity_override"])
        v = self.venue(s)
        if v is None:
            T.bad("Para convertir quantity en porcentaje configura service o equity_override.")
        return v.equity(symbol)

    # ---------------------------------------------------------- daily limits
    def day(self, s):
        off = self.conf(s).get("day_utc_offset_min", 0) * 60
        d = int((self.clock() + off) // 86400)
        return d, (d + 1) * 86400 - off

    def today(self, s):
        d, _ = self.day(s)
        r = self.db.execute("SELECT trades, pnl FROM leader_days WHERE strategy=? AND day=?", (s, d)).fetchone()
        return (r[0], Decimal(r[1])) if r else (0, D0)

    def _bump(self, s, trades=0, pnl=D0):
        d, _ = self.day(s)
        n, p = self.today(s)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO leader_days VALUES(?,?,?,?)", (s, d, n + trades, txt(p + pnl)))

    def halted(self, s):
        h = self._meta("halt:" + s)
        return h if h and self.clock() < h["until"] else None

    def _limit_hit(self, s):
        c = self.conf(s)
        n, pnl = self.today(s)
        if c.get("daily_max_loss_pct") is not None and -pnl >= D(c["daily_max_loss_pct"]):
            return "daily_loss"
        if c.get("daily_max_trades") is not None and n >= c["daily_max_trades"]:
            return "daily_trades"
        return None

    def check_limits(self, s):
        why = self._limit_hit(s)
        if why and not self.halted(s):
            self.halt(s, why)
        return self.halted(s)

    def halt(self, s, why="manual", until=None):
        until = int(until or self.day(s)[1])
        self._meta("halt:" + s, {"until": until, "reason": why})
        # Entries still waiting in the queue must not go out after the limit was hit.
        for row in self.db.execute("SELECT id, req, record FROM leader_queue WHERE strategy=? AND status='queued'", (s,)).fetchall():
            if T.parse(row[2])["action"] == "open" and not self.local.started(s, row[1]):
                self._mark(row[0], "dropped")
                self._drop_trade(s, row[1])
        self._enqueue(s, self.new_id(s), T.encode({"action": "halt", "until": until, "halt_reason": why}))
        self._log("leader_halted", s, reason=f"Estrategia detenida ({why}) hasta {until}.")

    def resume(self, s):
        h = self.halted(s)
        if h and h["reason"] != "manual":
            deny("blocked_leader_halted", "El límite diario de la estrategia sigue vigente hasta el próximo día.")
        self._meta("halt:" + s, None)
        self._enqueue(s, self.new_id(s), T.encode({"action": "resume"}))

    # ---------------------------------------------------------- trades
    def trade(self, s, tid):
        r = self.db.execute("SELECT data FROM leader_trades WHERE strategy=? AND trade_id=?", (s, tid)).fetchone()
        return json.loads(r[0]) if r else None

    def active(self, s, symbol):
        r = self.db.execute("SELECT data FROM leader_trades WHERE strategy=? AND symbol=? AND status='open'", (s, symbol)).fetchone()
        return json.loads(r[0]) if r else None

    def _save(self, s, t):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO leader_trades VALUES(?,?,?,?,?)",
                            (s, t["id"], t["symbol"], t["status"], json.dumps(t)))

    def _drop_trade(self, s, tid):
        t = self.trade(s, tid)
        if t:
            t["status"] = "dropped"
            self._save(s, t)

    # ---------------------------------------------------------- submit
    def _enqueue(self, s, req, record):
        with self.db:
            self.db.execute("INSERT INTO leader_queue(strategy,req,record,status,created) VALUES(?,?,?,'queued',?)",
                            (s, req, record, self.clock()))

    def _mark(self, i, status, rev=None):
        with self.db:
            self.db.execute("UPDATE leader_queue SET status=?, revision=COALESCE(?, revision) WHERE id=?", (status, rev, i))

    def _fit(self, ev):
        """Drop optional soft fields, least important first, if the record exceeds 200 characters."""
        ev = dict(ev)
        for drop in (None, "on_unsupported", "margin_mode", "trigger_type", "equity_pct", "profile_defaults"):
            if drop:
                if drop == "equity_pct" and "risk_pct" not in ev:
                    continue
                ev.pop(drop, None)
                if "profile_defaults" in ev:
                    ev["profile_defaults"] = [k for k in ev["profile_defaults"] if k in ev]
            try:
                return T.encode(ev)
            except Blocked as e:
                err = e
        raise err

    def submit(self, s, event, origin="api", req=None, facts=None):
        """Validate and queue one master event. facts: real fill data from the watcher."""
        with LOCK:
            return self._submit(s, event, origin, req, facts)

    def _submit(self, s, event, origin, req, facts):
        c = self.conf(s)
        if c.get("enabled", True) is not True:
            deny("blocked_strategy_disabled", "La estrategia está desactivada.")
        facts = facts or {}
        ev = dict(event) if isinstance(event, dict) else T.parse(event)
        ev = dict(ev)
        req = req or self.new_id(s)
        if not T.REF_RE.fullmatch(req):
            T.bad("request_id no válido.")
        if self.db.execute("SELECT 1 FROM leader_queue WHERE strategy=? AND req=?", (s, req)).fetchone():
            deny("blocked_replay", "Esa señal ya fue recibida.")
        if self.db.execute("SELECT COUNT(*) FROM leader_queue WHERE strategy=? AND status='queued'", (s,)).fetchone()[0] >= MAX_QUEUE:
            deny("blocked_rate_limit", "Demasiados eventos pendientes de publicar.")
        action = ev.get("action") or ("close" if ev.get("close_pct") is not None else "open")
        if action in T.CONTROL_ACTIONS:
            T.bad("halt y resume no se aceptan como señal.")
        ev["action"] = action
        if isinstance(ev.get("symbol"), str):
            sym = ev["symbol"].upper()
            if c.get("symbols") and sym not in c["symbols"] and origin != "watch":
                deny("blocked_symbol_not_allowed", f"{sym} no está permitido en esta estrategia.")
            ev["symbol"] = (c.get("symbol_map") or {}).get(sym, sym)
        now = self.clock()
        local_qty = None
        if action == "open":
            local = origin in CHANNELS and executes_locally(self.cfg, s)
            if local and ev.get("quantity") is not None:
                local_qty = txt(D(T.num(ev["quantity"], "quantity")))
            h = self.check_limits(s)
            if h:
                deny("blocked_leader_halted", f"Estrategia detenida ({h['reason']}); no se publican entradas nuevas.")
            ev = self._prepare_open(s, c, ev, origin, now)
            if local and "stop_loss" not in ev and not c.get("publish_without_stop"):
                deny("blocked_stop_loss_required", "La señal no trae stop loss; no se ejecuta ni se publica (publish_without_stop).")
            if self.active(s, ev["symbol"]):
                deny("blocked_trade_active", f"Ya hay una operación abierta en {ev['symbol']}.")
            t = None
        else:
            ev = T.normalize(ev)
            if action == "close" and origin != "watch" and "price" in ev:
                ev.setdefault("entry_price", ev.pop("price"))  # 'price' marks mirrored take profits
            t = self.trade(s, ev["ref"]) if "ref" in ev else self.active(s, ev["symbol"])
            if not t or t["status"] != "open":
                deny("skipped_no_position", "No hay una operación publicada activa para ese evento.")
            ev["ref"] = t["id"]
            ev.pop("symbol", None)
            local = bool(t.get("local")) and origin in CHANNELS
            if action == "modify_entry" and self.check_limits(s):
                deny("blocked_leader_halted", "Estrategia detenida; no se modifican entradas.")
        record = self._fit(ev)
        if local:  # registered before the event is visible to the publisher
            self.local.queue(s, req, req if action == "open" else t["id"], c["service"] if action == "open" else t["target"])
        self._enqueue(s, req, record)
        if action == "open":
            t = {"id": req, "symbol": ev["symbol"], "side": ev["side"], "status": "open", "origin": origin,
                 "entry": ev.get("price") or ev.get("entry_price"), "sl0": ev.get("stop_loss"),
                 "risk_pct": ev.get("risk_pct"), "equity_pct": ev.get("equity_pct"), "leverage": ev.get("leverage", 1),
                 "left": "100", "opened": now, "source": facts.get("source", "signal"),
                 "limit": ev.get("type") == "LIMIT"}
            if facts.get("qty") and facts.get("equity"):
                t["exposure"] = txt((D(facts["qty"]) * D(t["entry"]) / D(facts["equity"])).quantize(Decimal("0.000001")))
            elif t.get("risk_pct") and t.get("sl0") and t.get("entry") and D(t["entry"]) != D(t["sl0"]):
                t["exposure"] = txt((D(t["risk_pct"]) / (abs(D(t["entry"]) - D(t["sl0"])) / D(t["entry"]) * 100)).quantize(Decimal("0.000001")))
            elif t.get("equity_pct"):
                t["exposure"] = txt(D(t["equity_pct"]) * t["leverage"] / 100)
            if local:
                t.update(local=True, target=c["service"])
                if local_qty:
                    t["qty"] = local_qty
            self._save(s, t)
            self._bump(s, trades=1)
            if not local:
                self._chain_open(s, t)
            # The entry that reaches the trade limit is published; the halt follows it.
            if self._limit_hit(s) == "daily_trades":
                until = self.day(s)[1]
                self._meta("halt:" + s, {"until": until, "reason": "daily_trades"})
                self._enqueue(s, self.new_id(s), T.encode({"action": "halt", "until": until, "halt_reason": "daily_trades"}))
                self._log("leader_halted", s, reason="Máximo diario de operaciones alcanzado.")
        elif action == "close" and t.get("local"):
            t["left"] = txt(D(t["left"]) * (100 - D(ev["close_pct"])) / 100)
            if D(ev["close_pct"]) >= 100:
                t["status"], t["ended"] = "closed", True
            self._save(s, t)
        elif action == "close":
            self._apply_close(s, t, ev, facts)
        elif action == "cancel_entry":
            t["status"] = "cancelled"
            if t.get("local"):
                t["ended"] = True
            self._save(s, t)
        elif action == "modify_entry":
            t["entry"] = ev["price"]
            if ev.get("stop_loss"):
                t["sl0"] = ev["stop_loss"]
            self._save(s, t)
        return {"request_id": req, "record": record, "event": T.parse(record), "execute_on_leader": local}

    def _prepare_open(self, s, c, ev, origin, now):
        ev.setdefault("expires_at", int(now) + c.get("entry_ttl_s", T.DEFAULT_ENTRY_TTL))
        if origin == "watch":
            return T.normalize(ev)
        qty = ev.pop("quantity", None)
        kind = adapter_kind(self.cfg, c.get("service"))
        native = next((k for k, v in (c.get("symbol_map") or {}).items() if v == ev.get("symbol")), ev.get("symbol"))
        v = self.venue(s)
        if ev.get("price") is None and ev.get("entry_price") is None and v is not None and isinstance(native, str):
            ev["entry_price"] = txt(v.price(native.upper()))
        if qty is not None:
            if ev.get("risk_pct") is not None or ev.get("equity_pct") is not None:
                T.bad("Usa quantity o un porcentaje, no ambos.")
            pre = T.normalize(ev)
            ref = pre.get("price") or pre.get("entry_price")
            if not ref:
                T.bad("quantity requiere price o entry_price.")
            lev = pre.get("leverage") or T.profile_for(self.cfg, s, self.cfg["agent_id"]).get("leverage") or 1
            ev.update(leader_sizing(D(ref), D(T.num(qty, "quantity")), self.equity(s, native.upper()),
                                    pre.get("stop_loss"), lev, c.get("include_equity_pct", False)))
            if "equity_pct" in ev and kind and CAPS[kind]["market"] == "futures":
                ev["leverage"] = lev
        elif ev.get("risk_pct") is None and ev.get("equity_pct") is None and c.get("default_risk_pct"):
            ev["risk_pct"] = c["default_risk_pct"]
        out = compose(self.cfg, {"order": ev, "trader": self.cfg["agent_id"], "strategy": s}, clock=self.clock)["event"]
        if "risk_pct" not in out and "equity_pct" not in out:
            T.bad("La señal necesita risk_pct, equity_pct o quantity.")
        if "risk_pct" in out and "stop_loss" not in out:
            T.bad("risk_pct requiere stop_loss.")
        ref = out.get("price") or out.get("entry_price")
        if ref and out.get("stop_loss") and not T.stop_ok(out["stop_loss"], ref, out["side"]):
            T.bad("stop_loss está del lado equivocado del precio de entrada.")
        return out

    def _apply_close(self, s, t, ev, facts):
        left = D(t["left"])
        part = left * D(ev["close_pct"]) / 100
        px = facts.get("exit") or ev.get("entry_price")
        if px is None and t["origin"] != "watch" and self.venue(s) is not None:
            c = self.conf(s)
            native = next((k for k, v in (c.get("symbol_map") or {}).items() if v == t["symbol"]), t["symbol"])
            try:
                px = txt(self.venue(s).price(native))
            except (Blocked, TransportError):
                px = None
        if px and t.get("entry"):
            t["exit_cost"] = txt(D(t.get("exit_cost")) + D(px) * part)
            t["exit_w"] = txt(D(t.get("exit_w")) + part)
            if t.get("exposure"):
                self._bump(s, pnl=calc_raw(t, {"exit": px}) * D(t["exposure"]) * part / 100)
        t["left"] = txt(left - part)
        if D(ev["close_pct"]) >= 100:
            t["status"] = "closed"
            if D(t.get("exit_w")) > 0:
                t["exit"] = txt((D(t["exit_cost"]) / D(t["exit_w"])).quantize(Decimal("0.00000001")))
                self._chain_close(s, t)
        self._save(s, t)
        self.check_limits(s)

    # ---------------------------------------------------------- statistics
    def chain(self, s):
        return Chain(self.ledger, s, self.cfg["agent_id"])

    def _chain_open(self, s, t):
        if not keeps_stats(self.conf(s)) or not t.get("entry"):
            return
        self.chain(s).append("open", t["id"], t["opened"], symbol=t["symbol"], side=t["side"], entry=t["entry"],
                             stop_loss=t.get("sl0"), source=t["source"], exposure=t.get("exposure"),
                             signaled_at=t.get("signaled_at"))
        self._meta("stats_dirty:" + s, True)

    def _chain_close(self, s, t):
        if not keeps_stats(self.conf(s)):
            return
        ch = self.chain(s)
        o = next((e for e in ch.entries() if e["kind"] == "open" and e["trade_id"] == t["id"]), None)
        if not o:
            return
        res = outcome(o["side"], o["entry"], t["exit"], o.get("stop_loss"))
        if o.get("exposure") is not None:
            res["equity_return_pct"] = q(calc_raw(o, t) * Decimal(o["exposure"]))
        ch.append("close", t["id"], self.clock(), symbol=o["symbol"], side=o["side"], entry=o["entry"],
                  stop_loss=o.get("stop_loss"), source=o["source"], exit=t["exit"], **res)
        self._meta("stats_dirty:" + s, True)

    def _publish_public(self, s):
        c = self.conf(s)
        if not c.get("public_stats") or self.source is None:
            return
        n = self.db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='stats_chain'").fetchone()[0] and \
            self.db.execute("SELECT COUNT(*) FROM stats_chain WHERE strategy=?", (s,)).fetchone()[0]
        mark = [c["public_stats"], n]
        if not n or self._meta("plog_ok:" + s) == mark:
            return
        now, retry = self.clock(), self._meta("plog_retry:" + s) or 0
        if now < retry <= now + PS.RETRY_S:
            return
        try:
            ch = self.chain(s)
            PS.publish(self.cfg, c, self.ledger, self.source, ch, now)
            log_id = PS.log_id_for(self.store, s, c)
            if self.store.meta(f"plog_head:{log_id}:{s}") == str(n):
                self._meta("plog_ok:" + s, mark)
            self._meta(f"err:plog:{s}", None)
        except (Blocked, TransportError, KeyError, TypeError, ValueError, AttributeError) as e:
            self._meta("plog_retry:" + s, now + PS.RETRY_S)
            msg = str(e) if isinstance(e, (Blocked, TransportError)) else "respuesta inesperada"
            self._once(s, "plog", f"No se pudieron publicar las estadísticas públicas: {msg}")

    def _anchor(self, s):
        self._publish_public(s)
        key = self.conf(s).get("stats_key")
        if not key or not self._meta("stats_dirty:" + s):
            return
        entries = self.chain(s).entries()
        try:
            write_key(self.source, key, f"s{len(entries)}", encode_head(entries))
            self._meta("stats_dirty:" + s, False)
        except (Blocked, TransportError) as e:
            self._once(s, "stats", f"No se pudieron anclar las estadísticas: {e}")

    def _once(self, s, what, msg):
        k = f"err:{what}:{s}"
        if self._meta(k) != msg:
            self._meta(k, msg)
            self._log("blocked_publish", s, reason=msg[:240])

    # ---------------------------------------------------------- publish
    def flush(self, only=None):
        out = []
        for s, c in leader_strategies(self.cfg).items():
            if only and s != only:
                continue
            out += self.local.run(s, c)
            rows = self.db.execute("SELECT id, req, record, revision FROM leader_queue WHERE strategy=? AND status='queued' ORDER BY id", (s,)).fetchall()
            for i, req, record, tried in rows:
                now = self.clock()
                ev = T.parse(record)
                if self.local.pending(s, req):
                    break
                if ev["action"] == "open" and now > ev.get("expires_at", now):
                    self._mark(i, "expired")
                    if self.local.started(s, req):
                        # Followers never saw it; the leader's position stays managed locally.
                        self.local._merge(s, req, ended=True)
                    else:
                        self._drop_trade(s, req)
                    out.append(self._log("blocked_expired", s, req, "La entrada expiró antes de publicarse."))
                    continue
                if ev.get("ref") and (self.trade(s, ev["ref"]) or {}).get("status") == "dropped":
                    self._mark(i, "dropped")
                    continue
                if ev["action"] == "halt" and now >= ev["until"]:
                    self._mark(i, "expired")
                    continue
                last = self._meta("last:" + s) or 0
                if c.get("min_gap_s") and now - last < c["min_gap_s"]:
                    break
                try:
                    cur = read_key(self.source, s)
                    rev = cur.get("revision", 0) if isinstance(cur, dict) else 0
                    if not (isinstance(cur, dict) and cur.get("last_confirmed_request_id") == req):
                        self._mark(i, "queued", rev + 1)
                        slots = c.get("history_slots", DEFAULT_HISTORY)
                        if slots:
                            try:
                                self.source.write_key(history_key(s, rev + 1, slots), req, record, rev)
                            except (Blocked, TransportError) as e:
                                self._once(s, "hist", f"Historial de eventos no disponible: {e}")
                        self.source.write_key(s, req, record, rev)
                        rev += 1
                except TransportError as e:
                    if e.status in (400, 403, 422) and ev["action"] in T.CONTROL_ACTIONS:
                        self._mark(i, "rejected")
                        out.append(self._log("blocked_publish", s, req, "hifas rechazó el evento de control; el líder sigue sin publicar entradas."))
                        continue
                    self._once(s, "pub", f"No se pudo publicar en hifas (HTTP {e.status}); se reintentará.")
                    break
                except Blocked as e:
                    self._once(s, "pub", e.reason)
                    break
                self._mark(i, "sent", rev)
                self._meta("last:" + s, now)
                self._meta(f"err:pub:{s}", None)
                out.append(self._log("leader_published", s, req, record, revision=rev, action="lead_" + ev["action"]))
            self._anchor(s)
        return out

    def status(self):
        out = {}
        for s, c in leader_strategies(self.cfg).items():
            n, pnl = self.today(s)
            out[s] = {"enabled": c.get("enabled", True), "watch": bool(c.get("watch")), "signals": c.get("signals", []),
                      "trades_today": n, "pnl_today_pct": q(pnl, "0.01"), "halted": self.halted(s),
                      "execute_on_leader": executes_locally(self.cfg, s), "stats": keeps_stats(c),
                      "public_log": PS.log_id_for(self.store, s, c),
                      "queued": self.db.execute("SELECT COUNT(*) FROM leader_queue WHERE strategy=? AND status='queued'", (s,)).fetchone()[0],
                      "open": [r[0] for r in self.db.execute("SELECT symbol FROM leader_trades WHERE strategy=? AND status='open'", (s,))]}
        return out

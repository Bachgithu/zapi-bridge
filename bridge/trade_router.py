"""Connects copy trading, subaccount mirroring and direct subaccount orders to the trade engine."""
from decimal import Decimal
import time

from . import copy_control as C
from . import trade_spec as T
from .policy import PolicyBlocked, approval_data, audit_actors
from .security import Blocked, adapter_kind, deny
from .subaccounts import (check_trader_scope, find_subaccount_for_service, rate_limit_scope_for_service,
                          service_market, valid_agent)
from .trade_engine import Store, TradeEngine
from .trade_preview import SimulatedPreview
from .trade_venues import CAPS, Rejected, venue_for
from .transport import TransportError

RETRY = {"blocked_rate_limit", "blocked_source", "blocked_kill_switch"}
EXCHANGES = tuple(CAPS)


def copy_strategies(cfg):
    ct = cfg.get("copy_trading") if isinstance(cfg, dict) else None
    s = ct.get("strategies") if isinstance(ct, dict) else None
    return s if isinstance(s, dict) else {}


def is_stream(cfg, service):
    """A service carrying an append-only stream of master events."""
    if not isinstance(cfg, dict):
        return False
    if service in copy_strategies(cfg):
        return True
    lead = cfg.get("leader")
    if isinstance(lead, dict) and isinstance(lead.get("strategies"), dict) and service in lead["strategies"]:
        return True
    subs = cfg.get("subaccounts")
    return any(isinstance(s, dict) and isinstance(s.get("mirror_strategies"), dict) and service in s["mirror_strategies"]
               for s in (subs.values() if isinstance(subs, dict) else ()))


def is_managed(cfg, service, raw):
    if is_stream(cfg, service):
        return True
    if adapter_kind(cfg, service) not in EXCHANGES or not isinstance(raw, str):
        return False
    _, sub = find_subaccount_for_service(cfg, service)
    return T.is_managed_record(raw) or bool(sub and sub.get("managed_trades") is True)


def _from_native(kind, raw):
    """Accept the exchange's own field names when a classic-shaped order carries a stop or % sizing."""
    if kind not in ("kraken_spot", "kraken_futures") or raw.startswith(T.PREFIX) or len(raw) > T.MAX_RECORD:
        return raw
    from .rest import strict_json
    try:
        o = strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        return raw
    if not isinstance(o, dict):
        return raw
    names = ({"pair": "symbol", "type": "side", "ordertype": "type", "volume": "quantity"} if kind == "kraken_spot"
             else {"orderType": "type", "size": "quantity", "limitPrice": "price"})
    if not (set(names) - {"type"}) & set(o):
        return raw
    o = {names.get(k, k): v for k, v in o.items()}
    o["type"] = {"mkt": "MARKET", "lmt": "LIMIT"}.get(str(o.get("type")).lower(), o.get("type"))
    return o


def sanitize(cfg, service, raw):
    if not is_managed(cfg, service, raw):
        return None
    if isinstance(raw, str) and not is_stream(cfg, service):
        raw = _from_native(adapter_kind(cfg, service), raw)
    return T.parse(raw)


def stream_services(cfg):
    """Services whose state is never executed by a classic adapter of their own."""
    return {s for s in cfg.get("services", []) if is_stream(cfg, s)}


def _rate(cfg, ledger, target, now):
    """Entries consume the normal write budget; exits and protective changes never wait on it."""
    def take():
        scope, minute, hour = rate_limit_scope_for_service(cfg, target)
        ledger.check_rate(cfg, now, scope=scope, max_per_minute=minute, max_per_hour=hour)
        ledger.record_write(now, scope=scope)
    return take


def _venue(adapter, target, ev=None, ledger=None, who=None):
    if adapter is None:
        deny("blocked_allowlist", f"No hay adaptador local para {target}.")
    from .adapters import DryRunAdapter
    if isinstance(adapter, DryRunAdapter):
        ref = None
        if ev and ev.get("action") != "open" and ledger is not None:
            rows = [t for t in Store(ledger).active(strategy=who, target=target)
                    if t["id"] == ev.get("ref") or t["symbol"] == ev.get("symbol")]
            ref = rows[-1] if rows else None
        return SimulatedPreview(adapter, ev, ref)
    v = venue_for(adapter)
    if v is None:
        deny("blocked_risk", f"El adaptador de {target} no puede colocar stop loss/take profit en el exchange.")
    return v


def _sizing(c, mode_default="risk_pct"):
    mode = c.get("sizing_mode", mode_default)
    if mode == "mirror_leader":
        return {"mode": mode, "pct": None, "max_pct": None, "max_risk_pct": c.get("max_risk_pct"),
                "max_equity_pct": c.get("max_equity_pct")}
    return {"mode": mode, "pct": c.get(mode), "max_pct": c.get("max_" + mode)}


def follower_engine(cfg, ledger, adapters, strategy, clock, ev=None):
    c = copy_strategies(cfg)[strategy]
    target = c["target_service"]
    caps = {"symbols": c.get("allowed_symbols"), "sides": c.get("allowed_sides"), "leverage": c.get("max_leverage"),
            "notional": c.get("max_notional_usdt"), "max_risk_pct": c.get("max_risk_pct"),
            "codes": {k: f"blocked_follower_{k}_cap" for k in ("symbol", "side", "leverage", "notional", "risk")}}
    g = {k: c[k] for k in T.GUARD_KEYS if c.get(k) is not None}
    g["_follower"] = True
    return TradeEngine(ledger, _venue(adapters.get(target), target, ev, ledger, strategy), strategy, "follower_self", target, g,
                       _sizing(c), caps, clock, _rate(cfg, ledger, target, clock()))


def initiator(state):
    a = approval_data(state)
    for who in (a.get("proposed_by"), *(a.get("approvals") or []), a.get("confirmed_by")):
        if valid_agent(who):
            return who
    return None


def _trader_caps(cfg, sub, target, state):
    owner = cfg.get("owner_agent_id")
    who = initiator(state)
    if not who or (owner and who == owner):
        return {}
    ag = (sub.get("agents") or {}).get(who)
    if not ag or ag.get("role") != "trader":
        raise PolicyBlocked("blocked_agent_not_in_subaccount", f"El agente {who} no es trader autorizado.",
                            "agent_not_in_subaccount")
    from .subaccounts import check_trader_event, has_trader_event_limits
    caps = {"trader": lambda order: check_trader_scope(ag, service_market(cfg, target), order, target),
            "trader_leverage": ag.get("max_leverage")}
    if has_trader_event_limits(ag):
        def event_check(ev, sizing):
            check_trader_event(ag, ev, target)
            if ev.get("action") == "open" and ag.get("max_risk_pct") is not None and sizing.get("mode"):
                # A mirror strategy can override the percentage carried by the master event.
                mode = sizing["mode"]
                if mode == "mirror_leader":
                    mode = "risk_pct" if ev.get("stop_loss") is not None and ev.get("risk_pct") else "equity_pct"
                pct = sizing.get("pct")
                actual = pct if pct is not None else ev.get(mode)
                effective = {k: v for k, v in ev.items() if k not in ("risk_pct", "equity_pct", "quantity")}
                if mode == "risk_pct":
                    effective["risk_pct"] = actual
                check_trader_event(ag, effective, target)
        caps["trader_event"] = event_check
    return caps


def mirror_engine(cfg, ledger, adapters, strategy, sub_id, clock, state=None, ev=None):
    sub = cfg["subaccounts"][sub_id]
    c = sub["mirror_strategies"][strategy]
    target = c["target_service"]
    g = {k: sub[k] for k in T.GUARD_KEYS if sub.get(k) is not None}
    g.update({k: c[k] for k in T.GUARD_KEYS if c.get(k) is not None})
    g["_follower"] = True
    risks = [x for x in (c.get("max_risk_pct"), sub.get("max_risk_pct")) if x is not None]
    caps = {"symbols": c.get("allowed_symbols"), "sides": c.get("allowed_sides"), "leverage": c.get("max_leverage"),
            "notional": c.get("max_notional_usdt"), "max_risk_pct": min(risks) if risks else None}
    if state is not None and cfg.get("owner_agent_id"):
        caps.update(_trader_caps(cfg, sub, target, state))
    return TradeEngine(ledger, _venue(adapters.get(target), target, ev, ledger, strategy), strategy, sub_id, target, g, _sizing(c),
                       caps, clock, _rate(cfg, ledger, target, clock()))


def direct_engine(cfg, ledger, adapters, service, clock, state=None, ev=None):
    sub_id, sub = find_subaccount_for_service(cfg, service)
    sub = sub or {}
    g = {k: sub[k] for k in T.GUARD_KEYS if sub.get(k) is not None}
    g.setdefault("allow_stop_loosening", True)
    caps = {"max_risk_pct": sub.get("max_risk_pct")}
    v = _venue(adapters.get(service), service, ev, ledger, service)
    if state is not None and sub:
        caps.update(_trader_caps(cfg, sub, service, state))
    return TradeEngine(ledger, v, service, "direct", service, g, {}, caps, clock, _rate(cfg, ledger, service, clock()))


LEADER_ACCOUNT = "leader_self"


def leader_engine(cfg, ledger, venue, strategy, target, clock):
    """The leader's own account executing the leader's own signals."""
    from .leader import leader_strategies
    c = leader_strategies(cfg).get(strategy) or {}
    _, sub = find_subaccount_for_service(cfg, target)
    sub = sub or {}
    g = {k: sub[k] for k in T.GUARD_KEYS if sub.get(k) is not None}
    g.setdefault("allow_stop_loosening", True)
    if c.get("publish_without_stop"):
        g.setdefault("require_stop_loss", False)
    if c.get("max_entry_deviation_pct") is not None:
        g["max_entry_deviation_pct"] = c["max_entry_deviation_pct"]
    if venue is None:
        deny("blocked_allowlist", f"No hay adaptador local para {target}.")
    return TradeEngine(ledger, venue, strategy, LEADER_ACCOUNT, target, g, {}, {"max_risk_pct": sub.get("max_risk_pct")},
                       clock, _rate(cfg, ledger, target, clock()))


def remember_expiry(ledger, strategy, req, ev, now, state):
    from .trade_engine import entry_expiry
    ev = T.parse(ev)
    if ev["action"] == "open":
        entry_expiry(Store(ledger), strategy, req, ev, now, state)


def run_event(eng, cfg, strategy, req, ev, trader, extra_profile=None, state=None):
    try:
        eng.source_state = state
        return eng.execute(req, T.parse(ev),
                           T.profile_for(cfg, strategy, trader, extra_profile), trader)
    except (TransportError, Rejected) as e:
        # Raised only before an entry is committed or inside a modification.
        if eng.store.db.execute("SELECT 1 FROM trade_legs WHERE strategy=? AND request_id=? AND account=?",
                                (strategy, req, eng.account)).fetchone():
            return {"decision": "blocked_uncertain", "reason": f"Cambio aplicado parcialmente: {e}"}
        deny("blocked_source", f"Error del exchange: {e}")


def block(e):
    return {"decision": e.decision, "reason": e.reason}


def record(ledger, strategy, req, account, target, out, now):
    if out["decision"] in RETRY:
        return
    ledger.record_mirror(strategy, req, account, target, out["decision"], out.get("quantity"),
                         out.get("external_id"), out.get("reason"), now)


def log(ledger, out, target, ob, **extra):
    out = dict(out)
    d = out.pop("decision")
    return ledger.audit(d, service=target, revision=ob["revision"], request_id=ob["request_id"], **out, **extra)


def log_updates(ledger, eng, target):
    store, evs = eng.store, []
    for r in eng.monitor():
        r = dict(r)
        d, tid = r.pop("decision"), r.pop("trade_id")
        k = "last:" + target + ":" + tid
        if d in ("blocked_monitor", "blocked_emergency_close_failed", "blocked_exchange_rejected") and store.meta(k) == d:
            continue
        store.meta(k, d)
        evs.append(ledger.audit(d, service=target, request_id=tid, action="monitor", trade_id=tid, **r))
    return evs


def check_gap(store, ledger, strategy, ob):
    """HEL keeps only the latest event per key; report when one was overwritten before we read it."""
    k = "rev:" + strategy
    last = store.meta(k)
    rev = ob["revision"]
    if last is not None:
        if rev < int(last):
            deny("blocked_replay", "Revisión anterior a la última procesada.")
        if rev > int(last) + 1:
            ledger.audit("blocked_gap", service=strategy, revision=rev, request_id=ob["request_id"],
                         reason=f"Se perdieron eventos {int(last) + 1}..{rev - 1}; las protecciones en el exchange siguen activas.")
    store.meta(k, rev)


def copy_targets(cfg):
    """(strategy, account, target) of every copied or mirrored strategy."""
    out = [(s, "follower_self", c.get("target_service")) for s, c in copy_strategies(cfg).items() if isinstance(c, dict)]
    subs = cfg.get("subaccounts") if isinstance(cfg.get("subaccounts"), dict) else {}
    for sub_id, sub in subs.items():
        for s, c in ((sub.get("mirror_strategies") or {}) if isinstance(sub, dict) else {}).items():
            if isinstance(c, dict):
                out.append((s, sub_id, c.get("target_service")))
    return out


def _copy_target(cfg, strategy, account):
    for s, a, t in copy_targets(cfg):
        if s == strategy and a == account:
            return t
    deny("blocked_allowlist", "Esa estrategia no está configurada en esta cuenta.")


def run_close_all(cfg, ledger, adapters, strategy, account, clock):
    """Carry out a pending 'stop and close all'. Retried on every monitor cycle until flat."""
    store = Store(ledger)
    st = C.stop_state(store, strategy, account)
    if not st or not st.get("close_pending"):
        return []
    out, left = [], 0
    targets = {t["target"] for t in store.active(strategy=strategy, account=account)}
    st["attempt"] = st.get("attempt", 0) + 1
    C.update_stop(store, strategy, account, st)
    for target in sorted(targets):
        rows = store.active(strategy=strategy, account=account, target=target)
        try:
            venue = _venue(adapters.get(target), target, {"action": "close", "ref": rows[0]["id"]}, ledger, strategy)
            eng = TradeEngine(ledger, venue, strategy, account, target, {"_follower": True}, clock=clock)
            res, n = eng.close_everything(st["attempt"])
        except (Blocked, TransportError) as e:
            res, n = [{"decision": "blocked_monitor", "reason": str(e)[:200]}], len(rows)
        left += n
        for r in res:
            r = dict(r)
            d = r.pop("decision")
            out.append(ledger.audit(d, service=target, strategy=strategy, action="copy_stop_close",
                                    request_id=r.get("trade_id"), **r))
    if not left:
        st["close_pending"] = False
        C.update_stop(store, strategy, account, st)
    return out


def stop_copying(cfg, ledger, adapters, strategy, mode, clock=time.time, account="follower_self"):
    target = _copy_target(cfg, strategy, account)
    st = C.set_stop(Store(ledger), strategy, account, mode, clock())
    out = [ledger.audit("copy_stopped", service=target, strategy=strategy, action="copy_stop",
                        reason="Copia detenida: " + ("se cierran todas las posiciones copiadas." if mode == "close_all"
                                                     else "sin entradas nuevas; las abiertas se siguen gestionando."))]
    if adapters is not None:
        out += run_close_all(cfg, ledger, adapters, strategy, account, clock)
    return out


def resume_copying(cfg, ledger, strategy, account="follower_self"):
    target = _copy_target(cfg, strategy, account)
    C.clear_stop(Store(ledger), strategy, account)
    return [ledger.audit("copy_resumed", service=target, strategy=strategy, action="copy_resume",
                         reason="Copia reanudada manualmente.")]


MAX_HISTORY = 8
LEGACY_HISTORY = 3  # default of earlier builds


def _ring_order(r, slots, adaptive, known):
    """Slot keys where revision r may be, most likely first."""
    sizes = [known, slots, MAX_HISTORY, LEGACY_HISTORY, *range(MAX_HISTORY, 0, -1)] if adaptive else [slots]
    return list(dict.fromkeys(n for n in sizes if n))


def missed_events(source, ledger, strategy, state, slots, adaptive=False):
    """Older events kept in the leader's history ring, oldest first, when revisions were skipped.

    With adaptive, a leader using another ring size (for example the old default of 3) is still followed:
    every slot is read at most once and an event counts only if it carries the exact revision sought.
    """
    if not slots or not isinstance(state, dict) or type(state.get("revision")) is not int:
        return []
    last = Store(ledger).meta("rev:" + strategy)
    rev = state["revision"]
    if last is None or rev <= int(last) + 1:
        return []
    reader = getattr(source, "read_key", None) or source.read
    out = []
    from .policy import ApprovedState
    cache, known = {}, None
    span = MAX_HISTORY if adaptive else slots

    def fetch(key):
        if key not in cache:
            try:
                cache[key] = reader(key)
            except (Blocked, TransportError):
                cache[key] = None
        return cache[key]

    for r in range(max(int(last) + 1, rev - span + 1), rev):
        for n in _ring_order(r, slots, adaptive, known):
            key = history_key(strategy, r, n)
            old = fetch(key)
            if (isinstance(old, ApprovedState) and old.get("revision") == r and old.get("service") == key
                    and isinstance(old.get("outbox"), dict) and old["outbox"].get("service") == key):
                known = n
                break
        else:
            continue
        # HEL stamps the slot's own name; provenance stays the one hifas recorded for the slot.
        fixed = ApprovedState(old)
        fixed.update(service=strategy, outbox={**old["outbox"], "service": strategy})
        fixed.approval, fixed.published_at, fixed.publication_error = old.approval, old.published_at, old.publication_error
        out.append(fixed)
    return out


def history_key(strategy, rev, slots):
    return f"{strategy}__h{rev % slots}"


def monitor_all(cfg, ledger, adapters, clock):
    if not ledger.db.execute("SELECT 1 FROM sqlite_master WHERE name='trades'").fetchone():
        return []
    out = []
    store = Store(ledger)
    for strategy, account, _ in copy_targets(cfg):
        out += run_close_all(cfg, ledger, adapters, strategy, account, clock)
    trades = store.active()
    seen = set()
    for t in trades:
        key = (t["strategy"], t["account"], t["target"])
        if key in seen:
            continue
        seen.add(key)
        try:
            if t["target"] not in adapters:
                continue
            if t["account"] == "follower_self" and copy_strategies(cfg).get(t["strategy"], {}).get("target_service") == t["target"]:
                eng = follower_engine(cfg, ledger, adapters, t["strategy"], clock)
            elif t["account"] == LEADER_ACCOUNT:
                eng = leader_engine(cfg, ledger, _venue(adapters[t["target"]], t["target"]), t["strategy"], t["target"], clock)
            elif t["account"] == "direct":
                eng = direct_engine(cfg, ledger, adapters, t["target"], clock)
            elif ((cfg.get("subaccounts") or {}).get(t["account"], {}).get("mirror_strategies") or {}
                  ).get(t["strategy"], {}).get("target_service") == t["target"]:
                eng = mirror_engine(cfg, ledger, adapters, t["strategy"], t["account"], clock)
            else:
                # Configuration was removed: keep guarding the existing position anyway.
                eng = TradeEngine(ledger, _venue(adapters[t["target"]], t["target"]), *key, {"_follower": True}, clock=clock)
            out += log_updates(ledger, eng, t["target"])
        except (Blocked, TransportError) as e:
            out.append(ledger.audit("blocked_monitor", service=t["target"], reason=str(e)))
    return out


def sync_direct(bridge, service, state, ob, record_):
    cfg, ledger = bridge.cfg, bridge.ledger
    actors = audit_actors(state)
    req = ob["request_id"]
    if ledger.mirror_entry(service, req, "direct") is not None:
        return ledger.audit("skipped_already_synced", service=service, revision=ob["revision"], request_id=req, **actors)
    store = Store(ledger)
    check_gap(store, ledger, service, ob)
    trader = initiator(state)
    try:
        ev = T.parse(record_)
        remember_expiry(ledger, service, req, ev, bridge.clock(), state)
        out = run_event(direct_engine(cfg, ledger, bridge.adapters, service, bridge.clock, state, ev),
                        cfg, service, req, ev, trader, state=state)
    except Blocked as e:
        out = block(e)
    record(ledger, service, req, "direct", service, out, bridge.clock())
    return log(ledger, out, service, ob, action="managed_" + record_["action"], **actors)


def compose(cfg, payload, clock=None):
    """Build the record a leader publishes: profile defaults baked in, explicit fields win."""
    if not isinstance(payload, dict) or set(payload) - {"order", "trader", "strategy", "adapter", "bake_profile", "profile"}:
        deny("blocked_allowlist", "Solicitud de composición no válida.")
    now = (clock or time.time)()
    ev = T.parse(payload.get("order"))
    if ev["action"] == "open":
        ev.setdefault("expires_at", T.default_expiry(now))
        if now > ev["expires_at"]:
            deny("blocked_expired", "La entrada ya expiró (expires_at).")
    prof = T.profile_for(cfg, payload.get("strategy"), payload.get("trader"))
    if payload.get("profile"):
        prof.update(T.check_profile(payload["profile"]))
    applied = []
    if ev["action"] == "open" and payload.get("bake_profile", True):
        ev = T.apply_profile(ev, prof)
        applied = ev.pop("_from_profile")
        if ev.get("auto_breakeven", 0) > len(ev.get("take_profits") or []) and "auto_breakeven" in applied:
            ev.pop("auto_breakeven")
            applied.remove("auto_breakeven")
        # Remember which optional settings came from the profile so followers on another venue skip them.
        soft = [k for k in applied if k in T.SOFT_FIELDS]
        if soft:
            ev["profile_defaults"] = soft
        if ev.get("post_only") is False:
            ev.pop("post_only")
    warnings = []
    kind = payload.get("adapter")
    if kind in CAPS and ev["action"] == "open":
        c = CAPS[kind]
        if ev.get("trigger_type") and ev["trigger_type"] not in c["triggers"]:
            warnings.append(f"trigger_type={ev['trigger_type']}: N/A ({kind}: {', '.join(c['triggers'])})")
        if c["market"] == "spot":
            if ev.get("margin_mode"):
                warnings.append(f"margin_mode: N/A ({kind})")
            if ev.get("leverage", 1) > 1:
                warnings.append(f"leverage: N/A ({kind})")
        if ev.get("trailing"):
            if not c["trailing"] or not Decimal(c["trailing"][0]) <= Decimal(ev["trailing"]["callback_pct"]) <= Decimal(c["trailing"][1]):
                warnings.append(f"trailing: {c['trailing']} ({kind})")
            if ev["trailing"].get("activation_price") and not c["trailing_activation"]:
                warnings.append(f"trailing.activation_price: N/A ({kind})")
        if c.get("no_oco") and ev.get("take_profits") and ev.get("stop_loss"):
            warnings.append(f"stop_loss + take_profits: N/A ({kind})")
        if ev.get("sl_mode") == "close_position" and not c["close_position"]:
            warnings.append(f"closePosition: N/A ({kind})")
    wire = T.encode(ev)
    return {"record": wire, "length": len(wire), "max_length": T.MAX_RECORD, "event": T.decode(wire),
            "from_profile": applied, "warnings": warnings}

"""Connects copy trading, subaccount mirroring and direct subaccount orders to the trade engine."""
from decimal import Decimal
import time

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


def monitor_all(cfg, ledger, adapters, clock):
    if not ledger.db.execute("SELECT 1 FROM sqlite_master WHERE name='trades'").fetchone():
        return []
    trades = Store(ledger).active()
    seen, out = set(), []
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
        if ev.get("sl_mode") == "close_position" and not c["close_position"]:
            warnings.append(f"closePosition: N/A ({kind})")
    wire = T.encode(ev)
    return {"record": wire, "length": len(wire), "max_length": T.MAX_RECORD, "event": T.decode(wire),
            "from_profile": applied, "warnings": warnings}

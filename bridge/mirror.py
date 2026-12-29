"""Mirrored order replication across enrolled subaccounts with percentage-based sizing.

Supports:
  - sizing_mode == "risk_pct":   qty = floor_to_step((equity * risk_pct / 100) / |entry - stop_loss|, step_size)
                                 Requires stop_loss on the master order.
  - sizing_mode == "equity_pct": qty = floor_to_step((equity * equity_pct / 100 * leverage) / entry, step_size)
  - Proportional close/modify:   close_pct (e.g. 50) closes the same % of each subaccount's own open position.

Every mirrored trade carries exchange-side protection and follows later leader events (see trade_engine).
Each subaccount executes independently using its own API key, exchange filters, caps,
rate limits, and idempotency record keyed by (master_service, master_request_id, subaccount_id).
"""
import json
from decimal import Decimal, InvalidOperation, ROUND_DOWN, localcontext

from . import trade_router as R
from .policy import audit_actors, check_policy
from .security import deny

def _dec(value, field):
    if value is None or isinstance(value, bool):
        deny("blocked_risk", f"{field}: número requerido.")
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        deny("blocked_risk", f"{field}: número decimal no válido.")
    if not d.is_finite():
        deny("blocked_risk", f"{field}: número no finito.")
    return d


def _dec_text(d):
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def floor_to_step(value, step):
    """Rounds value DOWN to an exact multiple of step (never exceeds risk/notional caps)."""
    with localcontext() as ctx:
        ctx.prec = 28
        if step <= 0:
            deny("blocked_risk", "step_size debe ser mayor que cero.")
        units = (value / step).to_integral_value(rounding=ROUND_DOWN)
        return units * step


def size_risk_pct(equity, risk_pct, entry_price, stop_loss, step_size):
    """Size by % of equity risked between entry and stop_loss."""
    eq = _dec(equity, "equity")
    rp = _dec(risk_pct, "risk_pct")
    entry = _dec(entry_price, "entry_price")
    sl = _dec(stop_loss, "stop_loss")
    step = _dec(step_size, "step_size")
    if eq <= 0 or rp <= 0 or entry <= 0 or sl <= 0:
        deny("blocked_risk", "equity, risk_pct, entry_price y stop_loss deben ser mayores que cero.")
    dist = abs(entry - sl)
    if dist == 0:
        deny("blocked_risk", "entry_price y stop_loss no pueden ser iguales.")
    with localcontext() as ctx:
        ctx.prec = 28
        risk_usdt = eq * (rp / Decimal("100"))
        raw_qty = risk_usdt / dist
        qty = floor_to_step(raw_qty, step)
        notional = qty * entry
        actual_risk = qty * dist
    return {
        "quantity": qty,
        "notional_usdt": notional,
        "risk_usdt": actual_risk,
        "target_risk_usdt": risk_usdt,
    }


def size_equity_pct(equity, equity_pct, entry_price, leverage, step_size):
    """Size by % of equity used as margin, multiplied by leverage."""
    eq = _dec(equity, "equity")
    ep = _dec(equity_pct, "equity_pct")
    entry = _dec(entry_price, "entry_price")
    lev = _dec(leverage, "leverage")
    step = _dec(step_size, "step_size")
    if eq <= 0 or ep <= 0 or entry <= 0 or lev <= 0:
        deny("blocked_risk", "equity, equity_pct, entry_price y leverage deben ser mayores que cero.")
    with localcontext() as ctx:
        ctx.prec = 28
        margin = eq * (ep / Decimal("100"))
        target_notional = margin * lev
        raw_qty = target_notional / entry
        qty = floor_to_step(raw_qty, step)
        notional = qty * entry
    return {
        "quantity": qty,
        "notional_usdt": notional,
        "margin_usdt": margin,
    }


def size_proportional_close(position_qty, close_pct, step_size):
    """Close close_pct% of a subaccount's own open position."""
    pos = abs(_dec(position_qty, "position_qty"))
    pct = _dec(close_pct, "close_pct")
    step = _dec(step_size, "step_size")
    if pct <= 0 or pct > Decimal("100"):
        deny("blocked_risk", "close_pct debe estar entre 0 y 100.")
    if pos == 0:
        return Decimal("0")
    with localcontext() as ctx:
        ctx.prec = 28
        raw = pos * (pct / Decimal("100"))
        return floor_to_step(raw, step)


def enrolled_subaccounts(cfg, master_service):
    """Returns [(sub_id, sub_cfg, mirror_cfg)] enrolled in master_service."""
    subs = cfg.get("subaccounts") if isinstance(cfg, dict) else None
    if not isinstance(subs, dict):
        return []
    out = []
    for sub_id, sub in subs.items():
        mirrors = sub.get("mirror_strategies") if isinstance(sub, dict) else None
        if not isinstance(mirrors, dict):
            continue
        mcfg = mirrors.get(master_service)
        if isinstance(mcfg, dict) and mcfg.get("enabled", True) is True:
            out.append((sub_id, sub, mcfg))
    return out


parse_master_order = R.T.parse


def execute_mirror_fanout(cfg, ledger, adapters, master_service, master_state, master_ob, master_record, clock):
    """Replicates a master event across all enrolled subaccounts independently and idempotently."""
    enrolled = enrolled_subaccounts(cfg, master_service)
    if not enrolled:
        return None
    actors = audit_actors(master_state)
    master_req, master_rev = master_ob["request_id"], master_ob["revision"]
    ev = R.T.parse(master_record)
    # Master order itself must satisfy any policy configured on master_service
    check_policy(cfg, master_service, master_state, order=ev if ev["action"] == "open" else None)
    if any(ledger.mirror_entry(master_service, master_req, s) is None for s, _, _ in enrolled):
        R.check_gap(R.Store(ledger), ledger, master_service, master_ob)
    results = []
    for sub_id, _, mcfg in enrolled:
        target = mcfg["target_service"]
        base = {"subaccount": sub_id, "target_service": target}
        existing = ledger.mirror_entry(master_service, master_req, sub_id)
        if existing is not None:
            results.append({**base, "decision": "skipped_already_mirrored", "status": existing["status"],
                            "quantity": existing["quantity"], "external_id": existing["external_id"]})
            continue
        try:
            if master_ob.get("objective", "crear") != "crear":
                deny("blocked_integrity", "Los eventos maestros deben publicarse con objective=crear.")
            R.remember_expiry(ledger, master_service, master_req, ev, clock(), master_state)
            eng = R.mirror_engine(cfg, ledger, adapters, master_service, sub_id, clock, master_state, ev)
            out = R.run_event(eng, cfg, master_service, master_req, ev, R.initiator(master_state), state=master_state)
        except R.Blocked as e:
            out = R.block(e)
        except Exception as e:  # one failing subaccount never stops the others
            out = {"decision": "failed_subaccount", "reason": str(e)[:240]}
        R.record(ledger, master_service, master_req, sub_id, target, out, clock())
        R.log(ledger, out, target, master_ob, subaccount=sub_id, action="mirror_" + ev["action"], **actors)
        results.append({**base, **out})
    return {"decision": "mirrored", "service": master_service, "revision": master_rev,
            "request_id": master_req, "results": results}

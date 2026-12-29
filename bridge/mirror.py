"""Mirrored order replication across enrolled subaccounts with percentage-based sizing.

Supports:
  - sizing_mode == "risk_pct":   qty = floor_to_step((equity * risk_pct / 100) / |entry - stop_loss|, step_size)
                                 Requires stop_loss on the master order.
  - sizing_mode == "equity_pct": qty = floor_to_step((equity * equity_pct / 100 * leverage) / entry, step_size)
  - Proportional close/modify:   close_pct (e.g. 50) closes the same % of each subaccount's own open position.

Each subaccount executes independently using its own API key, exchange filters, caps,
rate limits, and idempotency record keyed by (master_service, master_request_id, subaccount_id).
"""
import json
from decimal import Decimal, InvalidOperation, ROUND_DOWN, localcontext

from .policy import PolicyBlocked, audit_actors, check_policy
from .security import Blocked, adapter_kind, deny
from .subaccounts import check_trader_scope, rate_limit_scope_for_service, service_market
from .transport import TransportError

DEFAULT_FILTERS = {
    "step_size": "0.001",
    "tick_size": "0.1",
    "min_notional": "5.0",
}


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


def parse_master_order(raw_record):
    if isinstance(raw_record, dict):
        return dict(raw_record)
    if not isinstance(raw_record, str) or not raw_record.strip():
        deny("blocked_sanitizer", "Registro de orden maestra vacío.")
    try:
        obj = json.loads(raw_record)
    except ValueError:
        deny("blocked_sanitizer", "Registro de orden maestra no es JSON válido.")
    if not isinstance(obj, dict):
        deny("blocked_sanitizer", "La orden maestra debe ser un objeto JSON.")
    return obj


def _adapter_filters(adapter, symbol):
    if hasattr(adapter, "exchange_filters"):
        f = adapter.exchange_filters(symbol)
        if isinstance(f, dict):
            return {**DEFAULT_FILTERS, **f}
    return dict(DEFAULT_FILTERS)


def _adapter_equity(adapter, symbol):
    if hasattr(adapter, "get_equity"):
        return adapter.get_equity(symbol=symbol)
    deny("blocked_risk", "El adaptador de destino no expone lectura de capital (equity) para órdenes espejo.")


def _adapter_position(adapter, symbol):
    if hasattr(adapter, "get_position"):
        return adapter.get_position(symbol)
    deny("blocked_risk", "El adaptador de destino no expone lectura de posición para cierres proporcionales.")


def _adapter_price(adapter, symbol, master_order):
    for key in ("entry_price", "price"):
        if master_order.get(key) is not None:
            return _dec(master_order[key], key)
    if hasattr(adapter, "get_price"):
        return _dec(adapter.get_price(symbol), "mark_price")
    deny("blocked_risk", "Falta entry_price o price en la orden maestra (o lectura de precio en el adaptador).")


def execute_mirror_fanout(cfg, ledger, adapters, master_service, master_state, master_ob, master_record, clock):
    """Replicates a master order across all enrolled subaccounts independently and idempotently."""
    enrolled = enrolled_subaccounts(cfg, master_service)
    if not enrolled:
        return None

    actors = audit_actors(master_state)
    master_req = master_ob["request_id"]
    master_rev = master_ob["revision"]
    master_order = parse_master_order(master_record)

    # Master order itself must satisfy any policy configured on master_service
    check_policy(cfg, master_service, master_state, order=master_order)

    symbol = master_order.get("symbol")
    side = master_order.get("side")
    order_type = master_order.get("type", "MARKET")
    if not isinstance(symbol, str) or not symbol:
        deny("blocked_risk", "La orden maestra requiere symbol.")
    if side not in ("BUY", "SELL"):
        deny("blocked_risk", "La orden maestra requiere side BUY o SELL.")

    is_close = (master_order.get("close_pct") is not None) or (master_order.get("reduceOnly") is True and master_order.get("close_pct") is not None)
    results = []

    for sub_id, sub_cfg, mcfg in enrolled:
        target_service = mcfg["target_service"]
        existing = ledger.mirror_entry(master_service, master_req, sub_id)
        if existing is not None:
            results.append({
                "subaccount": sub_id,
                "target_service": target_service,
                "decision": "skipped_already_mirrored",
                "status": existing["status"],
                "quantity": existing["quantity"],
                "external_id": existing["external_id"],
            })
            continue

        try:
            adapter = adapters.get(target_service)
            if adapter is None:
                deny("blocked_allowlist", f"No hay adaptador configurado para {target_service}.")

            # Per-subaccount symbol & leverage & trader-scope checks
            allowed_syms = mcfg.get("allowed_symbols")
            if allowed_syms and symbol not in allowed_syms:
                deny("blocked_symbol_not_allowed", f"{symbol} no está permitido en la estrategia espejo de {sub_id}.")

            svc_opts = (cfg.get("service_adapters") or {}).get(target_service, {})
            if svc_opts.get("allowed_symbols") and symbol not in svc_opts["allowed_symbols"]:
                deny("blocked_symbol_not_allowed", f"{symbol} no está permitido en {target_service}.")
            if svc_opts.get("allowed_sides") and side not in svc_opts["allowed_sides"]:
                deny("blocked_side_not_allowed", f"Lado {side} no permitido en {target_service}.")

            leverage = master_order.get("leverage")
            if leverage is not None:
                max_lev = mcfg.get("max_leverage") or svc_opts.get("max_leverage")
                if max_lev is not None and int(leverage) > int(max_lev):
                    deny("blocked_risk", f"Apalancamiento {leverage}x supera el límite de {sub_id} ({max_lev}x).")

            # If initiated by a non-owner trader, also enforce that trader's scope on this subaccount
            owner = cfg.get("owner_agent_id")
            initiator = actors.get("proposed_by") or actors.get("confirmed_by")
            if initiator and owner and initiator != owner:
                ag_cfg = (sub_cfg.get("agents") or {}).get(initiator)
                if not ag_cfg or ag_cfg.get("role") != "trader":
                    raise PolicyBlocked(
                        "blocked_agent_not_in_subaccount",
                        f"El agente {initiator} no es trader en {sub_id}.",
                        "agent_not_in_subaccount",
                    )
                check_trader_scope(ag_cfg, service_market(cfg, target_service), master_order, target_service)

            filters = _adapter_filters(adapter, symbol)
            step_size = _dec(filters["step_size"], "step_size")
            tick_size = _dec(filters["tick_size"], "tick_size")
            min_notional = _dec(filters["min_notional"], "min_notional")
            entry_price = _adapter_price(adapter, symbol, master_order)

            if is_close:
                close_pct = master_order["close_pct"]
                pos_qty = _adapter_position(adapter, symbol)
                qty = size_proportional_close(pos_qty, close_pct, step_size)
                if qty <= 0:
                    reason = f"Sin posición abierta o cantidad redondeada a 0 para cerrar {close_pct}% en {sub_id}."
                    ledger.record_mirror(master_service, master_req, sub_id, target_service, "skipped_no_position", "0", None, reason, clock())
                    ev = ledger.audit("skipped_no_position", service=target_service, revision=master_rev,
                                      request_id=master_req, subaccount=sub_id, reason=reason, **actors)
                    results.append({"subaccount": sub_id, "target_service": target_service, "decision": "skipped_no_position", "reason": reason})
                    continue
                notional = qty * entry_price
                child_order = {
                    "symbol": symbol,
                    "side": side,
                    "type": order_type,
                    "quantity": _dec_text(qty),
                    "reduceOnly": True,
                }
                if order_type == "LIMIT":
                    child_order["price"] = _dec_text(floor_to_step(entry_price, tick_size))
                    child_order["timeInForce"] = master_order.get("timeInForce", "GTC")
                if notional < min_notional and not master_order.get("reduceOnly", True):
                    reason = f"Importe {_dec_text(notional)} USDT menor al mínimo {_dec_text(min_notional)} USDT."
                    ledger.record_mirror(master_service, master_req, sub_id, target_service, "skipped_below_min_notional", _dec_text(qty), None, reason, clock())
                    results.append({"subaccount": sub_id, "target_service": target_service, "decision": "skipped_below_min_notional", "reason": reason})
                    continue
                equity = None
                sizing_meta = {"mode": "proportional_close", "close_pct": close_pct, "position_qty": str(pos_qty)}
            else:
                equity = _dec(_adapter_equity(adapter, symbol), "equity")
                sizing_mode = mcfg["sizing_mode"]
                if sizing_mode == "risk_pct":
                    sl = master_order.get("stop_loss")
                    if sl is None:
                        deny("blocked_risk", f"La estrategia {sub_id} usa risk_pct y la orden maestra no incluye stop_loss.")
                    sized = size_risk_pct(equity, mcfg["risk_pct"], entry_price, sl, step_size)
                    sizing_meta = {
                        "mode": "risk_pct",
                        "risk_pct": mcfg["risk_pct"],
                        "equity": _dec_text(equity),
                        "risk_usdt": _dec_text(sized["risk_usdt"]),
                    }
                else:
                    eff_lev = leverage if leverage is not None else 1
                    sized = size_equity_pct(equity, mcfg["equity_pct"], entry_price, eff_lev, step_size)
                    sizing_meta = {
                        "mode": "equity_pct",
                        "equity_pct": mcfg["equity_pct"],
                        "equity": _dec_text(equity),
                        "margin_usdt": _dec_text(sized["margin_usdt"]),
                    }

                qty = sized["quantity"]
                notional = sized["notional_usdt"]
                if qty <= 0 or notional < min_notional:
                    reason = (
                        f"Subcuenta {sub_id} omitida: capital {_dec_text(equity)} USDT produce "
                        f"cantidad {_dec_text(qty)} ({_dec_text(notional)} USDT) por debajo del mínimo "
                        f"{_dec_text(min_notional)} USDT."
                    )
                    ledger.record_mirror(master_service, master_req, sub_id, target_service, "skipped_below_min_notional", _dec_text(qty), None, reason, clock())
                    ledger.audit("skipped_below_min_notional", service=target_service, revision=master_rev,
                                 request_id=master_req, subaccount=sub_id, reason=reason, **sizing_meta, **actors)
                    results.append({
                        "subaccount": sub_id,
                        "target_service": target_service,
                        "decision": "skipped_below_min_notional",
                        "quantity": _dec_text(qty),
                        "notional_usdt": _dec_text(notional),
                        "equity": _dec_text(equity),
                        "reason": reason,
                    })
                    continue

                # Enforce per-subaccount / mirror / adapter max_notional_usdt cap
                caps = [x for x in (mcfg.get("max_notional_usdt"), svc_opts.get("max_notional_usdt")) if x is not None]
                if caps:
                    max_cap = _dec(min(caps), "max_notional_usdt")
                    if notional > max_cap:
                        deny("blocked_risk", f"Importe calculado {_dec_text(notional)} USDT supera el límite de {sub_id} ({_dec_text(max_cap)} USDT).")

                child_order = {
                    "symbol": symbol,
                    "side": side,
                    "type": order_type,
                    "quantity": _dec_text(qty),
                    "notional_usdt": _dec_text(notional),
                }
                if order_type == "LIMIT":
                    child_order["price"] = _dec_text(floor_to_step(entry_price, tick_size))
                    child_order["timeInForce"] = master_order.get("timeInForce", "GTC")
                if leverage is not None:
                    child_order["leverage"] = int(leverage)
                if master_order.get("stop_loss") is not None:
                    child_order["stop_loss"] = _dec_text(floor_to_step(_dec(master_order["stop_loss"], "stop_loss"), tick_size))

            # Per-subaccount rate limit check
            now = clock()
            scope, max_min, max_hr = rate_limit_scope_for_service(cfg, target_service)
            ledger.check_rate(cfg, now, scope=scope, max_per_minute=max_min, max_per_hour=max_hr)

            # Execute on this subaccount's own adapter
            child_ob = dict(master_ob)
            child_ob["service"] = target_service
            child_record = json.dumps(child_order, separators=(",", ":"))
            ledger.record_write(now, scope=scope)
            ext_id = adapter.create(child_record, child_ob)
            ext_str = None if ext_id is None else str(ext_id)
            ledger.record_mirror(master_service, master_req, sub_id, target_service, "applied", _dec_text(qty), ext_str, None, now)
            ledger.audit("applied", service=target_service, revision=master_rev, request_id=master_req,
                         subaccount=sub_id, action="mirror_create", external_id=ext_str,
                         quantity=_dec_text(qty), notional_usdt=_dec_text(notional), **sizing_meta, **actors)
            results.append({
                "subaccount": sub_id,
                "target_service": target_service,
                "decision": "applied",
                "quantity": _dec_text(qty),
                "notional_usdt": _dec_text(notional),
                "external_id": ext_str,
                **sizing_meta,
            })

        except (PolicyBlocked, Blocked) as e:
            ledger.record_mirror(master_service, master_req, sub_id, target_service, e.decision, None, None, e.reason, clock())
            ledger.audit(e.decision, service=target_service, revision=master_rev, request_id=master_req,
                         subaccount=sub_id, reason=e.reason, **actors)
            results.append({
                "subaccount": sub_id,
                "target_service": target_service,
                "decision": e.decision,
                "reason": e.reason,
            })
        except (TransportError, Exception) as e:
            reason = str(e)[:240]
            ledger.record_mirror(master_service, master_req, sub_id, target_service, "failed_subaccount", None, None, reason, clock())
            ledger.audit("failed_subaccount", service=target_service, revision=master_rev, request_id=master_req,
                         subaccount=sub_id, reason=reason, **actors)
            results.append({
                "subaccount": sub_id,
                "target_service": target_service,
                "decision": "failed_subaccount",
                "reason": reason,
            })

    return {
        "decision": "mirrored",
        "service": master_service,
        "revision": master_rev,
        "request_id": master_req,
        "results": results,
    }

"""True Copy-Trading Follower Mode for ZAPI Bridge (non-custodial, generic for any hifas org).

Architecture:
  - Leader (owner agent) publishes master orders with % sizing (risk_pct + stop_loss, or equity_pct)
    to a strategy key in the generic HEL v5.0.0 tool.
  - Each Follower runs their OWN ZAPI Bridge on their OWN computer with their OWN exchange account
    and trade-only API keys (no withdrawal). The leader NEVER holds follower keys or funds.
  - Follower subscribes to the leader's strategy, opts in locally, sets their own risk caps
    (max_risk_pct, max_notional_usdt, max_leverage, allowed_symbols, allowed_sides, pause/kill),
    reads their own equity, sizes and executes, and optionally reports anonymized or leader-visible
    execution status back to HEL (never keys or balances).
"""
import hashlib
import json
import math
import re
import time
from decimal import Decimal

from .mirror import (
    _adapter_equity,
    _adapter_filters,
    _adapter_position,
    _adapter_price,
    _dec,
    _dec_text,
    floor_to_step,
    parse_master_order,
    size_equity_pct,
    size_proportional_close,
    size_risk_pct,
)
from .policy import PolicyBlocked, approval_data, audit_actors
from .security import Blocked, configured_services, deny, require_live, validate_outbox
from .subaccounts import (
    SIDES,
    SIZING_MODES,
    SYMBOL_RE,
    rate_limit_scope_for_service,
    valid_agent,
)
from .transport import TransportError

ORG_RE = re.compile(r"org_[a-f0-9]{14}")
REPORTING_MODES = ("none", "anonymized", "leader_visible")
COPY_KEYS = {"leader_organization_id", "leader_agent_id", "strategies"}
STRATEGY_KEYS = {
    "enabled",
    "target_service",
    "sizing_mode",
    "risk_pct",
    "max_risk_pct",
    "equity_pct",
    "max_equity_pct",
    "max_notional_usdt",
    "max_leverage",
    "allowed_symbols",
    "allowed_sides",
    "status_reporting",
}


def _check_pos(v, field, maximum=None):
    if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
        deny("blocked_risk", f"{field} debe ser un número positivo y finito.")
    if maximum is not None and v > maximum:
        deny("blocked_risk", f"{field} supera el máximo permitido ({maximum}).")
    return float(v)


def validate_copy_trading(cfg):
    ct = cfg.get("copy_trading")
    if ct is None:
        return cfg
    if not isinstance(ct, dict):
        deny("blocked_allowlist", "copy_trading debe ser un objeto.")
    unknown = set(ct) - COPY_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos no permitidos en copy_trading: " + ", ".join(sorted(map(str, unknown))))

    leader_org = ct.get("leader_organization_id")
    if leader_org is not None and (not isinstance(leader_org, str) or not ORG_RE.fullmatch(leader_org)):
        deny("blocked_allowlist", "copy_trading.leader_organization_id no válido.")
    leader_ag = ct.get("leader_agent_id")
    if not valid_agent(leader_ag):
        deny("blocked_allowlist", "copy_trading.leader_agent_id debe ser un identificador ag_... válido.")

    strategies = ct.get("strategies", {})
    if not isinstance(strategies, dict) or len(strategies) > 50:
        deny("blocked_allowlist", "copy_trading.strategies debe ser un objeto con hasta 50 estrategias.")

    known_services = set(configured_services(cfg))
    for strat_key, scfg in strategies.items():
        if not isinstance(strat_key, str) or not re.fullmatch(r"servicio_[a-z0-9_]{1,31}", strat_key):
            deny("blocked_allowlist", f"Nombre de estrategia no válido: {strat_key!r}.")
        if not isinstance(scfg, dict):
            deny("blocked_allowlist", f"copy_trading.strategies.{strat_key} debe ser un objeto.")
        if set(scfg) - STRATEGY_KEYS:
            deny("blocked_allowlist", f"Campos no permitidos en copy_trading.strategies.{strat_key}.")
        if "enabled" in scfg and type(scfg["enabled"]) is not bool:
            deny("blocked_allowlist", f"{strat_key}.enabled debe ser booleano.")
        target = scfg.get("target_service")
        if not isinstance(target, str) or target not in known_services:
            deny("blocked_allowlist", f"{strat_key}.target_service no es un servicio configurado.")
        mode = scfg.get("sizing_mode", "risk_pct")
        if mode not in SIZING_MODES:
            deny("blocked_risk", f"{strat_key}.sizing_mode debe ser 'risk_pct' o 'equity_pct'.")
        if "risk_pct" in scfg and scfg["risk_pct"] is not None:
            _check_pos(scfg["risk_pct"], f"{strat_key}.risk_pct", maximum=25.0)
        if "max_risk_pct" in scfg and scfg["max_risk_pct"] is not None:
            _check_pos(scfg["max_risk_pct"], f"{strat_key}.max_risk_pct", maximum=25.0)
        if "equity_pct" in scfg and scfg["equity_pct"] is not None:
            _check_pos(scfg["equity_pct"], f"{strat_key}.equity_pct", maximum=100.0)
        if "max_equity_pct" in scfg and scfg["max_equity_pct"] is not None:
            _check_pos(scfg["max_equity_pct"], f"{strat_key}.max_equity_pct", maximum=100.0)
        if "max_notional_usdt" in scfg and scfg["max_notional_usdt"] is not None:
            _check_pos(scfg["max_notional_usdt"], f"{strat_key}.max_notional_usdt")
        if "max_leverage" in scfg and scfg["max_leverage"] is not None:
            lev = scfg["max_leverage"]
            if type(lev) is not int or not 1 <= lev <= 125:
                deny("blocked_risk", f"{strat_key}.max_leverage debe ser un entero entre 1 y 125.")
        if "allowed_symbols" in scfg and scfg["allowed_symbols"] is not None:
            syms = scfg["allowed_symbols"]
            if (not isinstance(syms, list) or len(syms) > 50
                    or any(not isinstance(s, str) or not SYMBOL_RE.fullmatch(s) for s in syms)):
                deny("blocked_risk", f"{strat_key}.allowed_symbols no válido.")
        if "allowed_sides" in scfg and scfg["allowed_sides"] is not None:
            sides = scfg["allowed_sides"]
            if not isinstance(sides, list) or not sides or any(s not in SIDES for s in sides):
                deny("blocked_risk", f"{strat_key}.allowed_sides no válido.")
        rep = scfg.get("status_reporting", "none")
        if rep not in REPORTING_MODES:
            deny("blocked_allowlist", f"{strat_key}.status_reporting debe ser none, anonymized o leader_visible.")
    return cfg


def follower_alias(agent_id, strategy_service):
    digest = hashlib.sha256(f"{agent_id}:{strategy_service}".encode("utf-8")).hexdigest()
    return "flw_" + digest[:12]


class FollowerCopyRunner:
    """Runs on the FOLLOWER's own computer with the follower's own exchange keys."""

    def __init__(self, cfg, source, ledger, adapters, env=None, live=False, stop_file=None,
                 reporter=None, clock=time.time):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.source = source
        self.ledger = ledger
        self.adapters = adapters
        self.env = {} if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.reporter = reporter  # Optional callable(report_dict) -> posts status back to HEL
        self.clock = clock

    def _emit_report(self, strategy_service, scfg, master_req, decision, reason=None):
        mode = scfg.get("status_reporting", "none")
        if mode == "none" or self.reporter is None:
            return None
        agent_id = self.cfg.get("agent_id", "")
        payload = {
            "strategy": strategy_service,
            "request_id": master_req,
            "decision": decision,
            "visibility": mode,
            "follower": follower_alias(agent_id, strategy_service) if mode == "anonymized" else agent_id,
            "at": int(self.clock()),
        }
        if reason:
            payload["reason"] = str(reason)[:160]
        # Never include keys, equity, or exact quantities in status reports!
        self.reporter(payload)
        return payload

    def sync_strategy(self, strategy_service):
        ct = self.cfg.get("copy_trading") or {}
        strategies = ct.get("strategies") or {}
        scfg = strategies.get(strategy_service)
        if not isinstance(scfg, dict):
            deny("blocked_allowlist", f"Estrategia no suscrita localmente: {strategy_service}.")

        leader_id = ct.get("leader_agent_id")
        target_service = scfg["target_service"]
        revision = request_id = None
        actors = {}

        with self.ledger.lock():
            try:
                if scfg.get("enabled", True) is not True:
                    return self.ledger.audit("skipped_paused", service=target_service,
                                             strategy=strategy_service, reason="Estrategia pausada por el seguidor.")
                if self.stop_file:
                    import os
                    if os.path.exists(self.stop_file):
                        deny("blocked_kill_switch", "Existe el archivo local de parada de emergencia.")
                if self.live:
                    require_live(self.env, self.live, self.stop_file)

                state = self.source.read(strategy_service)
                actors = audit_actors(state)
                checked = validate_outbox(self.cfg, strategy_service, state)
                if checked is None:
                    return self.ledger.audit("skipped_empty", service=target_service, strategy=strategy_service)

                ob, record = checked["outbox"], checked["record"]
                revision, request_id = ob["revision"], ob["request_id"]

                # Idempotency per (strategy_service, master_request_id)
                existing = self.ledger.mirror_entry(strategy_service, request_id, "follower_self")
                if existing is not None:
                    return self.ledger.audit("skipped_already_copied", service=target_service,
                                             strategy=strategy_service, revision=revision,
                                             request_id=request_id, **actors)

                # Verify master order was actually signed by the subscribed leader_agent_id
                adata = approval_data(state)
                signers = adata.get("approvals") or [
                    a for a in (adata.get("proposed_by"), adata.get("confirmed_by")) if valid_agent(a)
                ]
                if not leader_id or leader_id not in signers:
                    raise PolicyBlocked(
                        "blocked_untrusted_leader",
                        f"untrusted_leader: La orden maestra no está firmada por el líder configurado ({leader_id}).",
                        "untrusted_leader",
                    )

                master_order = parse_master_order(record)
                symbol = master_order.get("symbol")
                side = master_order.get("side")
                order_type = master_order.get("type", "MARKET")
                if not isinstance(symbol, str) or not symbol:
                    deny("blocked_risk", "La orden maestra requiere symbol.")
                if side not in ("BUY", "SELL"):
                    deny("blocked_risk", "La orden maestra requiere side BUY o SELL.")

                # Follower's OWN caps (independent defense in depth)
                allowed_syms = scfg.get("allowed_symbols")
                if allowed_syms and symbol not in allowed_syms:
                    deny("blocked_follower_symbol_cap", f"{symbol} no está en la lista permitida del seguidor.")
                allowed_sides = scfg.get("allowed_sides")
                if allowed_sides and side not in allowed_sides:
                    deny("blocked_follower_side_cap", f"Lado {side} no permitido por el seguidor.")

                leverage = master_order.get("leverage")
                max_lev = scfg.get("max_leverage")
                if leverage is not None and max_lev is not None and int(leverage) > int(max_lev):
                    deny("blocked_follower_leverage_cap",
                         f"Apalancamiento del líder ({leverage}x) supera el tope del seguidor ({max_lev}x).")

                adapter = self.adapters.get(target_service)
                if adapter is None:
                    deny("blocked_allowlist", f"No hay adaptador local para {target_service}.")

                filters = _adapter_filters(adapter, symbol)
                step_size = _dec(filters["step_size"], "step_size")
                tick_size = _dec(filters["tick_size"], "tick_size")
                min_notional = _dec(filters["min_notional"], "min_notional")
                entry_price = _adapter_price(adapter, symbol, master_order)

                is_close = master_order.get("close_pct") is not None
                if is_close:
                    close_pct = master_order["close_pct"]
                    pos_qty = _adapter_position(adapter, symbol)
                    qty = size_proportional_close(pos_qty, close_pct, step_size)
                    if qty <= 0:
                        reason = f"Sin posición abierta para cerrar {close_pct}%."
                        self.ledger.record_mirror(strategy_service, request_id, "follower_self",
                                                  target_service, "skipped_no_position", "0", None, reason, self.clock())
                        report = self._emit_report(strategy_service, scfg, request_id, "skipped_no_position", reason)
                        return self.ledger.audit("skipped_no_position", service=target_service,
                                                 strategy=strategy_service, revision=revision,
                                                 request_id=request_id, reason=reason, report=report, **actors)
                    notional = qty * entry_price
                    child_order = {
                        "symbol": symbol,
                        "side": side,
                        "type": order_type,
                        "quantity": _dec_text(qty),
                        "reduceOnly": True,
                    }
                    sizing_meta = {"mode": "proportional_close", "close_pct": close_pct}
                else:
                    equity = _dec(_adapter_equity(adapter, symbol), "equity")
                    sizing_mode = scfg.get("sizing_mode", "risk_pct")
                    if sizing_mode == "risk_pct":
                        req_risk = master_order.get("risk_pct")
                        eff_risk = scfg.get("risk_pct") if scfg.get("risk_pct") is not None else req_risk
                        if eff_risk is None:
                            deny("blocked_risk", "Falta risk_pct en la orden maestra o en la configuración del seguidor.")
                        max_risk = scfg.get("max_risk_pct")
                        if max_risk is not None and float(eff_risk) > float(max_risk):
                            deny("blocked_follower_risk_cap",
                                 f"Riesgo {eff_risk}% supera el tope del seguidor ({max_risk}%).")
                        sl = master_order.get("stop_loss")
                        if sl is None:
                            deny("blocked_risk", "risk_pct requiere stop_loss en la orden maestra.")
                        sized = size_risk_pct(equity, eff_risk, entry_price, sl, step_size)
                        sizing_meta = {
                            "mode": "risk_pct",
                            "risk_pct": float(eff_risk),
                            "equity": _dec_text(equity),
                            "risk_usdt": _dec_text(sized["risk_usdt"]),
                        }
                    else:
                        req_eq = master_order.get("equity_pct")
                        eff_eq = scfg.get("equity_pct") if scfg.get("equity_pct") is not None else req_eq
                        if eff_eq is None:
                            deny("blocked_risk", "Falta equity_pct en la orden maestra o en la configuración del seguidor.")
                        max_eq = scfg.get("max_equity_pct")
                        if max_eq is not None and float(eff_eq) > float(max_eq):
                            deny("blocked_follower_risk_cap",
                                 f"Porcentaje de capital {eff_eq}% supera el tope del seguidor ({max_eq}%).")
                        eff_lev = leverage if leverage is not None else 1
                        sized = size_equity_pct(equity, eff_eq, entry_price, eff_lev, step_size)
                        sizing_meta = {
                            "mode": "equity_pct",
                            "equity_pct": float(eff_eq),
                            "equity": _dec_text(equity),
                            "margin_usdt": _dec_text(sized["margin_usdt"]),
                        }

                    qty = sized["quantity"]
                    notional = sized["notional_usdt"]
                    if qty <= 0 or notional < min_notional:
                        reason = (
                            f"Omitida por importe mínimo: capital {_dec_text(equity)} USDT produce "
                            f"{_dec_text(qty)} ({_dec_text(notional)} USDT < mínimo {_dec_text(min_notional)} USDT)."
                        )
                        self.ledger.record_mirror(strategy_service, request_id, "follower_self",
                                                  target_service, "skipped_below_min_notional",
                                                  _dec_text(qty), None, reason, self.clock())
                        report = self._emit_report(strategy_service, scfg, request_id, "skipped_below_min_notional", reason)
                        return self.ledger.audit("skipped_below_min_notional", service=target_service,
                                                 strategy=strategy_service, revision=revision,
                                                 request_id=request_id, quantity=_dec_text(qty),
                                                 notional_usdt=_dec_text(notional), reason=reason,
                                                 report=report, **sizing_meta, **actors)

                    max_notional = scfg.get("max_notional_usdt")
                    if max_notional is not None and notional > _dec(max_notional, "max_notional_usdt"):
                        deny("blocked_follower_notional_cap",
                             f"Importe calculado {_dec_text(notional)} USDT supera el tope del seguidor ({max_notional} USDT).")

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

                now = self.clock()
                rl_scope, rl_min, rl_hr = rate_limit_scope_for_service(self.cfg, target_service)
                self.ledger.check_rate(self.cfg, now, scope=rl_scope, max_per_minute=rl_min, max_per_hour=rl_hr)
                self.ledger.record_write(now, scope=rl_scope)

                child_ob = dict(ob)
                child_ob["service"] = target_service
                ext_id = adapter.create(json.dumps(child_order, separators=(",", ":")), child_ob)
                ext_str = None if ext_id is None else str(ext_id)
                self.ledger.record_mirror(strategy_service, request_id, "follower_self",
                                          target_service, "applied", _dec_text(qty), ext_str, None, now)
                report = self._emit_report(strategy_service, scfg, request_id, "applied")
                return self.ledger.audit("applied", service=target_service, strategy=strategy_service,
                                         revision=revision, request_id=request_id, action="copy_trade",
                                         external_id=ext_str, quantity=_dec_text(qty),
                                         notional_usdt=_dec_text(notional), report=report,
                                         **sizing_meta, **actors)

            except (PolicyBlocked, Blocked) as e:
                if request_id:
                    self.ledger.record_mirror(strategy_service, request_id, "follower_self",
                                              target_service, e.decision, None, None, e.reason, self.clock())
                    self._emit_report(strategy_service, scfg, request_id, e.decision, e.reason)
                return self.ledger.audit(e.decision, service=target_service, strategy=strategy_service,
                                         revision=revision, request_id=request_id, reason=e.reason, **actors)
            except TransportError as e:
                return self.ledger.audit("blocked_source", service=target_service, strategy=strategy_service,
                                         revision=revision, request_id=request_id, reason=str(e), **actors)

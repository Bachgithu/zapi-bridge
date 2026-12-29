"""Per-subaccount roles, scopes, approval rules, and credential isolation for ZAPI Bridge.

Generic for any organization on hifas (no hardcoded org or agent IDs).
"""
import math
import re

from .security import Blocked, adapter_kind, configured_services, deny

AGENT_RE = re.compile(r"ag_[a-f0-9]{16}")
SUBACCOUNT_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
CRED_PREFIX_RE = re.compile(r"[A-Z][A-Z0-9_]{0,31}")
SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9_/]{1,29}")  # includes PF_XBTUSD and XBT/USD

ROLES = ("reader", "trader")
MARKETS = ("spot", "futures")
SIDES = ("BUY", "SELL")
SIZING_MODES = ("risk_pct", "equity_pct", "mirror_leader")

SUBACCOUNT_KEYS = {
    "label", "services", "credential_prefix", "approval_rule",
    "agents", "mirror_strategies", "max_writes_per_minute", "max_writes_per_hour",
    "managed_trades", "max_risk_pct",
}
APPROVAL_RULE_KEYS = {"min_approvals", "require_owner", "owner_bypass"}
AGENT_RULE_KEYS = {
    "role", "markets", "allowed_symbols", "allowed_sides",
    "max_notional_usdt", "max_leverage",
    "allowed_actions", "max_risk_pct", "require_stop_loss",
}
TRADE_ACTIONS = ("open", "close", "cancel_entry", "modify_entry", "move_stop", "modify_tp", "set_trailing")
MIRROR_STRATEGY_KEYS = {
    "enabled", "target_service", "sizing_mode", "risk_pct", "equity_pct",
    "max_notional_usdt", "max_leverage", "allowed_symbols", "max_risk_pct", "allowed_sides",
    "max_equity_pct", "history_slots",
}

SPOT_ADAPTERS = {"binance_spot", "kraken_spot", "bybit_spot", "kucoin_spot", "coinbase_spot"}
FUTURES_ADAPTERS = {"binance_futures", "kraken_futures", "bybit_futures", "kucoin_futures"}


def valid_agent(value):
    return isinstance(value, str) and AGENT_RE.fullmatch(value) is not None


def service_market(cfg, service):
    kind = adapter_kind(cfg, service)
    if kind in SPOT_ADAPTERS:
        return "spot"
    if kind in FUTURES_ADAPTERS:
        return "futures"
    return None


def _check_positive_num(value, field, maximum=None):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        deny("blocked_risk", f"{field} debe ser un número positivo y finito.")
    if maximum is not None and value > maximum:
        deny("blocked_risk", f"{field} supera el máximo permitido ({maximum}).")
    return float(value)


def validate_subaccounts(cfg):
    """Valida owner_agent_id, rate_limit_scope y subaccounts en la configuración local."""
    if "owner_agent_id" in cfg and cfg["owner_agent_id"] is not None:
        if not valid_agent(cfg["owner_agent_id"]):
            deny("blocked_allowlist", "owner_agent_id no válido; usa un identificador ag_...")

    scope_mode = cfg.get("rate_limit_scope")
    if scope_mode is not None and scope_mode not in ("global", "per_subaccount"):
        deny("blocked_allowlist", "rate_limit_scope debe ser 'global' o 'per_subaccount'.")

    subs = cfg.get("subaccounts")
    if subs is None:
        return cfg
    if not isinstance(subs, dict) or len(subs) > 200:
        deny("blocked_allowlist", "subaccounts debe ser un objeto con hasta 200 subcuentas.")

    from .trade_spec import GUARD_KEYS, check_guards
    known_services = set(configured_services(cfg))
    service_owner_sub = {}
    used_prefixes = {}

    for sub_id, sub in subs.items():
        if not isinstance(sub_id, str) or not SUBACCOUNT_ID_RE.fullmatch(sub_id):
            deny("blocked_allowlist", f"Identificador de subcuenta no válido: {sub_id!r}.")
        if not isinstance(sub, dict):
            deny("blocked_allowlist", f"subaccounts.{sub_id} debe ser un objeto.")
        unknown = set(sub) - SUBACCOUNT_KEYS - GUARD_KEYS
        if unknown:
            deny("blocked_allowlist", f"Campos no permitidos en subaccounts.{sub_id}: " + ", ".join(sorted(map(str, unknown))))

        check_guards(sub, sub_id)
        if "managed_trades" in sub and type(sub["managed_trades"]) is not bool:
            deny("blocked_allowlist", f"subaccounts.{sub_id}.managed_trades debe ser booleano.")
        if sub.get("max_risk_pct") is not None:
            _check_positive_num(sub["max_risk_pct"], f"{sub_id}.max_risk_pct", maximum=25.0)

        label = sub.get("label", sub_id)
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            deny("blocked_allowlist", f"subaccounts.{sub_id}.label no válido.")

        services = sub.get("services", [])
        if (not isinstance(services, list) or len(services) > 20
                or any(not isinstance(s, str) or s not in known_services for s in services)
                or len(set(services)) != len(services)):
            deny("blocked_allowlist", f"subaccounts.{sub_id}.services contiene servicios no válidos o duplicados.")
        for s in services:
            if s in service_owner_sub:
                deny("blocked_allowlist", f"El servicio {s} ya está asignado a la subcuenta {service_owner_sub[s]}.")
            service_owner_sub[s] = sub_id

        prefix = sub.get("credential_prefix")
        if prefix is not None and prefix != "":
            if not isinstance(prefix, str) or not CRED_PREFIX_RE.fullmatch(prefix):
                deny("blocked_credentials", f"subaccounts.{sub_id}.credential_prefix no válido; usa MAYUSCULAS_GUION_BAJO.")
            if prefix in used_prefixes:
                deny("blocked_credentials", f"credential_prefix {prefix} está duplicado entre {used_prefixes[prefix]} y {sub_id}.")
            used_prefixes[prefix] = sub_id

        for rk, rmax in (("max_writes_per_minute", 30), ("max_writes_per_hour", 300)):
            if rk in sub and sub[rk] is not None:
                v = sub[rk]
                if type(v) is not int or not 1 <= v <= rmax:
                    deny("blocked_allowlist", f"subaccounts.{sub_id}.{rk} debe ser un entero entre 1 y {rmax}.")

        rule = sub.get("approval_rule", {})
        if not isinstance(rule, dict):
            deny("blocked_allowlist", f"subaccounts.{sub_id}.approval_rule debe ser un objeto.")
        if set(rule) - APPROVAL_RULE_KEYS:
            deny("blocked_allowlist", f"Campos no permitidos en subaccounts.{sub_id}.approval_rule.")
        min_app = rule.get("min_approvals", 1)
        if type(min_app) is not int or not 1 <= min_app <= 20:
            deny("blocked_allowlist", f"subaccounts.{sub_id}.approval_rule.min_approvals debe estar entre 1 y 20.")
        for bk in ("require_owner", "owner_bypass"):
            if bk in rule and type(rule[bk]) is not bool:
                deny("blocked_allowlist", f"subaccounts.{sub_id}.approval_rule.{bk} debe ser verdadero o falso.")

        agents = sub.get("agents", {})
        if not isinstance(agents, dict) or len(agents) > 500:
            deny("blocked_allowlist", f"subaccounts.{sub_id}.agents debe ser un objeto con hasta 500 agentes.")
        for ag_id, ag in agents.items():
            if not valid_agent(ag_id):
                deny("blocked_allowlist", f"Agente no válido en subaccounts.{sub_id}.agents: {ag_id!r}.")
            if not isinstance(ag, dict):
                deny("blocked_allowlist", f"Configuración de agente no válida para {ag_id}.")
            if set(ag) - AGENT_RULE_KEYS:
                deny("blocked_allowlist", f"Campos no permitidos en subaccounts.{sub_id}.agents.{ag_id}.")
            role = ag.get("role")
            if role not in ROLES:
                deny("blocked_allowlist", f"Rol no válido para {ag_id}: usa 'reader' o 'trader'.")
            if role == "reader":
                extra = set(ag) - {"role"}
                if extra:
                    deny("blocked_allowlist", f"Un agente 'reader' ({ag_id}) no puede tener campos de trader.")
            else:
                if "markets" in ag:
                    mkts = ag["markets"]
                    if (not isinstance(mkts, list) or not mkts
                            or any(m not in MARKETS for m in mkts)
                            or len(set(mkts)) != len(mkts)):
                        deny("blocked_allowlist", f"markets no válido para {ag_id}; usa 'spot' y/o 'futures'.")
                if "allowed_symbols" in ag and ag["allowed_symbols"] is not None:
                    syms = ag["allowed_symbols"]
                    if (not isinstance(syms, list) or len(syms) > 50
                            or any(not isinstance(x, str) or not SYMBOL_RE.fullmatch(x) for x in syms)
                            or len(set(syms)) != len(syms)):
                        deny("blocked_risk", f"allowed_symbols no válido para {ag_id}.")
                if "allowed_sides" in ag and ag["allowed_sides"] is not None:
                    sides = ag["allowed_sides"]
                    if (not isinstance(sides, list) or not sides
                            or any(s not in SIDES for s in sides)
                            or len(set(sides)) != len(sides)):
                        deny("blocked_risk", f"allowed_sides no válido para {ag_id}.")
                if "max_notional_usdt" in ag and ag["max_notional_usdt"] is not None:
                    _check_positive_num(ag["max_notional_usdt"], f"{ag_id}.max_notional_usdt")
                if "max_leverage" in ag and ag["max_leverage"] is not None:
                    lev = ag["max_leverage"]
                    if type(lev) is not int or not 1 <= lev <= 125:
                        deny("blocked_risk", f"{ag_id}.max_leverage debe ser un entero entre 1 y 125.")
                if ag.get("allowed_actions") is not None:
                    actions = ag["allowed_actions"]
                    if (not isinstance(actions, list) or not actions
                            or any(not isinstance(x, str) or x not in TRADE_ACTIONS for x in actions)
                            or len(set(actions)) != len(actions)):
                        deny("blocked_risk", f"allowed_actions no válido para {ag_id}; usa " + ", ".join(TRADE_ACTIONS) + ".")
                if ag.get("max_risk_pct") is not None:
                    _check_positive_num(ag["max_risk_pct"], f"{ag_id}.max_risk_pct", maximum=100.0)
                    if ag.get("max_notional_usdt") is not None:
                        deny("blocked_risk", f"{ag_id}: max_risk_pct y max_notional_usdt no se pueden combinar; "
                             "hifas no puede calcular el importe de una orden por porcentaje.")
                if ag.get("require_stop_loss") is not None and type(ag["require_stop_loss"]) is not bool:
                    deny("blocked_risk", f"{ag_id}.require_stop_loss debe ser verdadero o falso.")

        mirrors = sub.get("mirror_strategies", {})
        if not isinstance(mirrors, dict) or len(mirrors) > 20:
            deny("blocked_allowlist", f"subaccounts.{sub_id}.mirror_strategies debe ser un objeto.")
        for strat_svc, mcfg in mirrors.items():
            if not isinstance(strat_svc, str) or strat_svc not in known_services:
                deny("blocked_allowlist", f"Estrategia maestra no válida en {sub_id}: {strat_svc!r}.")
            if not isinstance(mcfg, dict):
                deny("blocked_allowlist", f"mirror_strategies.{strat_svc} debe ser un objeto.")
            if set(mcfg) - MIRROR_STRATEGY_KEYS - GUARD_KEYS:
                deny("blocked_allowlist", f"Campos no permitidos en mirror_strategies.{strat_svc}.")
            check_guards(mcfg, f"{sub_id}.{strat_svc}")
            if mcfg.get("max_risk_pct") is not None:
                _check_positive_num(mcfg["max_risk_pct"], f"{sub_id}.{strat_svc}.max_risk_pct", maximum=25.0)
            sides = mcfg.get("allowed_sides")
            if sides is not None and (not isinstance(sides, list) or not sides or any(x not in SIDES for x in sides)):
                deny("blocked_risk", f"{sub_id}.{strat_svc}.allowed_sides no válido.")
            if "enabled" in mcfg and type(mcfg["enabled"]) is not bool:
                deny("blocked_allowlist", f"mirror_strategies.{strat_svc}.enabled debe ser booleano.")
            target = mcfg.get("target_service")
            if not isinstance(target, str) or target not in services:
                deny("blocked_allowlist", f"mirror_strategies.{strat_svc}.target_service debe estar en subaccounts.{sub_id}.services.")
            mode = mcfg.get("sizing_mode")
            if mode not in SIZING_MODES:
                deny("blocked_risk", f"sizing_mode debe ser 'risk_pct', 'equity_pct' o 'mirror_leader' en {sub_id}.{strat_svc}.")
            from .copy_trade import check_history
            check_history(mcfg, f"{sub_id}.{strat_svc}")
            if mcfg.get("max_equity_pct") is not None:
                _check_positive_num(mcfg["max_equity_pct"], f"{sub_id}.{strat_svc}.max_equity_pct", maximum=100.0)
            if mode == "mirror_leader":
                pass
            elif mode == "risk_pct":
                _check_positive_num(mcfg.get("risk_pct"), f"{sub_id}.{strat_svc}.risk_pct", maximum=25.0)
            else:
                _check_positive_num(mcfg.get("equity_pct"), f"{sub_id}.{strat_svc}.equity_pct", maximum=100.0)
            if "max_notional_usdt" in mcfg and mcfg["max_notional_usdt"] is not None:
                _check_positive_num(mcfg["max_notional_usdt"], f"{sub_id}.{strat_svc}.max_notional_usdt")
            if "max_leverage" in mcfg and mcfg["max_leverage"] is not None:
                lev = mcfg["max_leverage"]
                if type(lev) is not int or not 1 <= lev <= 125:
                    deny("blocked_risk", f"{sub_id}.{strat_svc}.max_leverage debe ser un entero entre 1 y 125.")
            if "allowed_symbols" in mcfg and mcfg["allowed_symbols"] is not None:
                syms = mcfg["allowed_symbols"]
                if (not isinstance(syms, list) or len(syms) > 50
                        or any(not isinstance(x, str) or not SYMBOL_RE.fullmatch(x) for x in syms)):
                    deny("blocked_risk", f"{sub_id}.{strat_svc}.allowed_symbols no válido.")

    return cfg


def find_subaccount_for_service(cfg, service):
    subs = cfg.get("subaccounts") if isinstance(cfg, dict) else None
    if not isinstance(subs, dict):
        return None, None
    for sub_id, sub in subs.items():
        if isinstance(sub, dict) and service in (sub.get("services") or ()):
            return sub_id, sub
    return None, None


def credential_prefix_for_service(cfg, service):
    adapters = cfg.get("service_adapters", {}) if isinstance(cfg, dict) else {}
    if isinstance(adapters, dict) and isinstance(adapters.get(service), dict):
        p = adapters[service].get("credential_prefix")
        if p:
            return p
    _, sub = find_subaccount_for_service(cfg, service)
    if sub and sub.get("credential_prefix"):
        return sub["credential_prefix"]
    return None


def rate_limit_scope_for_service(cfg, service):
    mode = cfg.get("rate_limit_scope")
    subs = cfg.get("subaccounts")
    if mode is None:
        mode = "per_subaccount" if isinstance(subs, dict) and subs else "global"
    if mode == "global":
        return "global", cfg.get("max_writes_per_minute", 3), cfg.get("max_writes_per_hour", 10)
    sub_id, sub = find_subaccount_for_service(cfg, service)
    scope = f"sub:{sub_id}" if sub_id else f"svc:{service}"
    default_min = cfg.get("max_writes_per_minute", 10)
    default_hr = cfg.get("max_writes_per_hour", 120)
    if sub:
        return (
            scope,
            sub.get("max_writes_per_minute", default_min),
            sub.get("max_writes_per_hour", default_hr),
        )
    return scope, default_min, default_hr


def _estimate_notional(order):
    if not isinstance(order, dict):
        return None
    for key in ("notional_usdt", "quoteOrderQty"):
        if key in order and order[key] is not None:
            try:
                return float(order[key])
            except (TypeError, ValueError):
                return None
    if "quantity" in order and "price" in order and order["quantity"] is not None and order["price"] is not None:
        try:
            return float(order["quantity"]) * float(order["price"])
        except (TypeError, ValueError):
            return None
    return None


def check_trader_scope(trader_cfg, market, order, service):
    """Enforce per-trader market, symbol, side, notional, and leverage scopes."""
    from .policy import PolicyBlocked

    markets = trader_cfg.get("markets")
    if markets and market and market not in markets:
        raise PolicyBlocked(
            "blocked_market_not_allowed",
            f"market_not_allowed: El trader no tiene permiso para operar en {market} en {service}.",
            "market_not_allowed",
        )
    if not isinstance(order, dict):
        return
    symbol = order.get("symbol")
    allowed_symbols = trader_cfg.get("allowed_symbols")
    if allowed_symbols and symbol and symbol not in allowed_symbols:
        raise PolicyBlocked(
            "blocked_symbol_not_allowed",
            f"symbol_not_allowed: El trader no tiene permiso para operar {symbol}.",
            "symbol_not_allowed",
        )
    side = order.get("side")
    allowed_sides = trader_cfg.get("allowed_sides")
    if allowed_sides and side and side not in allowed_sides:
        raise PolicyBlocked(
            "blocked_side_not_allowed",
            f"side_not_allowed: El trader no tiene permiso para el lado {side}.",
            "side_not_allowed",
        )
    max_notional = trader_cfg.get("max_notional_usdt")
    if max_notional is not None:
        notional = _estimate_notional(order)
        if notional is not None and notional > float(max_notional):
            raise PolicyBlocked(
                "blocked_trader_notional_cap",
                f"trader_notional_cap: Importe {notional} supera el límite del trader ({max_notional} USDT).",
                "trader_notional_cap",
            )
    max_lev = trader_cfg.get("max_leverage")
    if max_lev is not None and "leverage" in order and order["leverage"] is not None:
        try:
            lev = int(order["leverage"])
        except (TypeError, ValueError):
            lev = None
        if lev is not None and lev > int(max_lev):
            raise PolicyBlocked(
                "blocked_trader_leverage_cap",
                f"trader_leverage_cap: Apalancamiento {lev}x supera el límite del trader ({max_lev}x).",
                "trader_leverage_cap",
            )


def check_subaccount_policy(cfg, service, approval_info, order=None):
    """Defense-in-depth enforcement of per-subaccount owner/reader/trader roles and approval rules."""
    from .policy import PolicyBlocked

    sub_id, sub = find_subaccount_for_service(cfg, service)
    if sub is None:
        return False

    owner = cfg.get("owner_agent_id")
    rule = sub.get("approval_rule") or {}
    min_approvals = int(rule.get("min_approvals", 1))
    require_owner = bool(rule.get("require_owner", False))
    owner_bypass = bool(rule.get("owner_bypass", True))
    agents = sub.get("agents") or {}

    proposed = approval_info.get("proposed_by")
    confirmed = approval_info.get("confirmed_by")
    raw_approvals = approval_info.get("approvals")
    if isinstance(raw_approvals, list) and raw_approvals:
        approvals = list(dict.fromkeys(a for a in raw_approvals if valid_agent(a)))
    else:
        approvals = list(dict.fromkeys(a for a in (proposed, confirmed) if valid_agent(a)))

    if not approvals:
        raise PolicyBlocked(
            "blocked_agent_not_in_subaccount",
            f"agent_not_in_subaccount: No hay agentes autenticados en la orden para {sub_id}.",
            "agent_not_in_subaccount",
        )

    initiator = proposed if valid_agent(proposed) else approvals[0]

    # Owner bypass: owner acting directly has full permissions on every subaccount
    if owner and owner_bypass and initiator == owner and all(a == owner for a in approvals):
        return True

    # Validate every signing agent is either owner or a trader on this subaccount
    for actor in approvals:
        if owner and actor == owner:
            continue
        ag_cfg = agents.get(actor)
        if not ag_cfg:
            raise PolicyBlocked(
                "blocked_agent_not_in_subaccount",
                f"agent_not_in_subaccount: El agente {actor} no está asignado a la subcuenta {sub_id}.",
                "agent_not_in_subaccount",
            )
        if ag_cfg.get("role") == "reader":
            raise PolicyBlocked(
                "blocked_role_read_only",
                f"role_read_only: El agente {actor} solo tiene permiso de lectura en la subcuenta {sub_id}.",
                "role_read_only",
            )

    if len(approvals) < min_approvals:
        raise PolicyBlocked(
            "blocked_insufficient_approvals",
            f"insufficient_approvals: La subcuenta {sub_id} requiere {min_approvals} aprobaciones (recibidas: {len(approvals)}).",
            "insufficient_approvals",
        )

    if require_owner and (not owner or owner not in approvals):
        raise PolicyBlocked(
            "blocked_owner_approval_required",
            f"owner_approval_required: La subcuenta {sub_id} requiere la firma del agente propietario.",
            "owner_approval_required",
        )

    # Check initiator's trader scope (owner is unrestricted)
    if not (owner and initiator == owner):
        trader_cfg = agents.get(initiator, {})
        check_trader_scope(trader_cfg, service_market(cfg, service), order, service)

    return True


def check_trader_event(trader_cfg, event, service):
    """Second barrier for per-trader action, risk and stop-loss restrictions."""
    from .policy import PolicyBlocked

    def block(code, message):
        raise PolicyBlocked("blocked_" + code, f"{code}: {message} ({service}).", code)

    if not isinstance(event, dict):
        block("trader_scope", "No se puede verificar la orden del trader")
    action = event.get("action")
    if action is None:
        action = "close" if event.get("close_pct") is not None else "open"
    allowed = trader_cfg.get("allowed_actions")
    if allowed is not None and action not in allowed:
        block("action_not_allowed", f"El trader no tiene permiso para {action}")
    if action != "open":
        if action == "modify_entry" and trader_cfg.get("require_stop_loss") and "stop_loss" in event and event["stop_loss"] is None:
            block("stop_loss_required", "El trader no puede quitar el stop loss")
        return
    if trader_cfg.get("require_stop_loss") and event.get("stop_loss") is None:
        block("stop_loss_required", "La entrada del trader requiere stop_loss")
    limit = trader_cfg.get("max_risk_pct")
    if limit is not None:
        risk = event.get("risk_pct")
        try:
            value = float(risk)
        except (TypeError, ValueError):
            value = float("nan")
        if isinstance(risk, bool) or not math.isfinite(value) or value <= 0 or value > float(limit):
            block("trader_risk_cap", f"La entrada requiere risk_pct de hasta {limit}%")
        if event.get("quantity") is not None or event.get("equity_pct") is not None:
            block("trader_risk_cap", "Con max_risk_pct solo se permite dimensionar por risk_pct")


def has_trader_event_limits(trader_cfg):
    return (trader_cfg.get("allowed_actions") is not None
            or trader_cfg.get("max_risk_pct") is not None
            or bool(trader_cfg.get("require_stop_loss")))


def check_classic_trader_event(cfg, service, approval_info, ob, record):
    """Check the newer trader restrictions on classic (non-managed) writes."""
    import json
    _, sub = find_subaccount_for_service(cfg, service)
    if sub is None:
        return
    owner = cfg.get("owner_agent_id")
    proposed = approval_info.get("proposed_by")
    approvals = approval_info.get("approvals") or []
    initiator = proposed if valid_agent(proposed) else next(
        (a for a in [*approvals, approval_info.get("confirmed_by")] if valid_agent(a)), None)
    if not initiator or (owner and initiator == owner):
        return
    trader = (sub.get("agents") or {}).get(initiator) or {}
    if trader.get("role") != "trader" or not has_trader_event_limits(trader):
        return
    objective = ob.get("objective")
    if isinstance(record, str):
        try:
            record = json.loads(record)
        except ValueError:
            record = None
    if objective in ("eliminar", "deshacer"):
        event = {"action": "cancel_entry"}
    else:
        event = dict(record) if isinstance(record, dict) else record
        if isinstance(event, dict) and objective == "actualizar":
            event["action"] = "modify_entry"
    check_trader_event(trader, event, service)


def _export_market(cfg, service, seen=None):
    """Market actually traded by a service; a mirror/copy stream takes the market of its targets."""
    from .security import FIXED_ADAPTERS
    seen = set() if seen is None else seen
    if service in seen:
        return None
    seen = seen | {service}

    targets = []
    is_stream = False
    for sub in (cfg.get("subaccounts") or {}).values():
        if isinstance(sub, dict):
            mirrors = sub.get("mirror_strategies") or {}
            if service in mirrors:
                is_stream = True
                targets.append((mirrors[service] or {}).get("target_service"))
    ct = cfg.get("copy_trading") or {}
    strategies = ct.get("strategies") if isinstance(ct, dict) else None
    if isinstance(strategies, dict) and service in strategies:
        is_stream = True
        targets.append((strategies[service] or {}).get("target_service"))
    if is_stream:
        markets = {_export_market(cfg, t, seen) if isinstance(t, str) else None for t in targets}
        return next(iter(markets)) if len(markets) == 1 else None

    kind = adapter_kind(cfg, service)
    if kind is None:
        kind = FIXED_ADAPTERS.get(service)
    if kind in SPOT_ADAPTERS:
        return "spot"
    if kind in FUTURES_ADAPTERS:
        return "futures"
    return None


def _export_scopes(cfg, service, agent_id, ag):
    """Normalize one trader's restrictions to the exact format hifas accepts."""
    out = {}
    market = _export_market(cfg, service)

    def invalid(field):
        deny("blocked_risk", f"{field} no válido para {agent_id} en {service}; no se puede exportar la ACL.")

    lists = {
        "markets": (MARKETS, str.lower, 2),
        "allowed_symbols": (None, str.upper, 50),
        "allowed_sides": (SIDES, str.upper, 2),
        "allowed_actions": (TRADE_ACTIONS, lambda x: x, len(TRADE_ACTIONS)),
    }
    for field in ("markets", "key_market", "allowed_symbols", "allowed_sides", "allowed_actions",
                  "max_notional_usdt", "max_leverage", "max_risk_pct", "require_stop_loss"):
        if field == "key_market":
            if market is not None:
                out[field] = market
            continue
        value = ag.get(field)
        if value is None:
            continue
        if field in lists:
            allowed, fold, maximum = lists[field]
            if not isinstance(value, list) or len(value) > maximum or any(not isinstance(x, str) for x in value):
                invalid(field)
            values = [fold(x) for x in value]
            if len(set(values)) != len(values):
                invalid(field)
            if allowed is not None:
                if any(x not in allowed for x in values) or not values:
                    invalid(field)
            elif any(not SYMBOL_RE.fullmatch(x) for x in values):
                invalid(field)
            if values:  # an empty symbol list means unrestricted in hifas
                out[field] = values
        elif field == "require_stop_loss":
            if type(value) is not bool:
                invalid(field)
            if value:
                out[field] = True
        elif field == "max_leverage":
            if type(value) is not int or not 1 <= value <= 125:
                invalid(field)
            out[field] = value
        else:
            _check_positive_num(value, f"{agent_id}.{field}", maximum=100.0 if field == "max_risk_pct" else None)
            out[field] = value
    if "max_risk_pct" in out and "max_notional_usdt" in out:
        deny("blocked_risk", f"{agent_id}: max_risk_pct y max_notional_usdt no se pueden combinar; "
             "hifas no puede calcular el importe de una orden por porcentaje.")
    return out


def export_hifas_acl(cfg):
    """Genera el payload JSON para PUT /v1/organizations/:org/hel-tools/:tool/acl."""
    subs = cfg.get("subaccounts") or {}
    entries = []
    for sub_id, sub in subs.items():
        services = sub.get("services") or []
        agents = sub.get("agents") or {}
        for svc in services:
            for ag_id, ag in agents.items():
                role = ag.get("role", "reader")
                scopes = _export_scopes(cfg, svc, ag_id, ag) if role == "trader" else {}
                entries.append({
                    "key_prefix": svc,
                    "agent_id": ag_id,
                    "role": role,
                    "scopes": scopes,
                })
    return {
        "acl_enforced": True,
        "replace": True,
        "entries": entries,
    }

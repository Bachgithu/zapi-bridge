"""Managed trade events: schema, compact HEL wire format, trading profiles and follower guards.

HEL string inputs are limited to 200 characters, so besides readable JSON every event can be
carried in the compact form "zt1;<action>;<key>=<value>;...". Nothing here is tied to an
organization, agent or symbol.
"""
import copy
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR

from .exchanges import DECIMAL_RE, decimal_text
from .rest import strict_json
from .security import deny

PREFIX = "zt1;"
MAX_RECORD = 200
DEFAULT_ENTRY_TTL = 30 * 60
MAX_TPS = 5
SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9_/]{1,29}")
REF_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
AGENT_RE = re.compile(r"ag_[a-f0-9]{16}")
STRAT_RE = re.compile(r"servicio_[a-z0-9_]{1,31}")
ACTIONS = ("open", "close", "cancel_entry", "modify_entry", "move_stop", "modify_tp", "set_trailing")
# Strategy-wide controls published by a leader. Kept apart from ACTIONS, which mirrors hifas scopes.
CONTROL_ACTIONS = ("halt", "resume")
HALT_REASONS = ("daily_loss", "daily_trades", "manual")
BREAKEVEN = "breakeven"
HUNDRED = Decimal(100)
D0 = Decimal(0)

FIELDS = {
    "open": {"symbol", "side", "type", "price", "entry_price", "time_in_force", "post_only", "stop_loss",
             "take_profits", "risk_pct", "equity_pct", "quantity", "leverage", "margin_mode", "trigger_type",
             "auto_breakeven", "breakeven_offset_bps", "trailing", "on_unsupported", "sl_mode", "expires_at",
             "profile_defaults"},
    "close": {"ref", "symbol", "side", "close_pct", "expires_at", "type", "price", "entry_price"},
    "cancel_entry": {"ref", "symbol", "expires_at"},
    "modify_entry": {"ref", "symbol", "price", "time_in_force", "post_only", "stop_loss", "take_profits",
                     "expires_at"},
    "move_stop": {"ref", "symbol", "stop_loss", "breakeven_offset_bps", "expires_at"},
    "modify_tp": {"ref", "symbol", "tp_index", "price", "take_profits", "expires_at"},
    "set_trailing": {"ref", "symbol", "trailing", "expires_at"},
    "halt": {"until", "halt_reason"},
    "resume": {"expires_at"},
}
# Fields introduced by managed trades; seeing one routes a direct subaccount order to the engine.
NEW_FIELDS = {"action", "ref", "take_profits", "take_profit", "trailing", "margin_mode", "trigger_type",
              "workingType", "auto_breakeven", "post_only", "time_in_force", "on_unsupported", "sl_mode",
              "breakeven_offset_bps", "tp_index", "expires_at", "profile_defaults",
              "stop_loss", "risk_pct", "equity_pct", "close_pct"}
# Optional settings that, when inherited from a profile, are skipped on venues that lack them.
SOFT_FIELDS = {"leverage": "l", "margin_mode": "m", "trigger_type": "w", "trailing": "t", "sl_mode": "s",
               "auto_breakeven": "b"}
ALIASES = {"timeInForce": "time_in_force", "workingType": "trigger_type", "take_profit": "take_profits"}
TRIGGERS = {"mark": "mark", "last": "last", "index": "index", "MARK_PRICE": "mark",
            "CONTRACT_PRICE": "last", "mark_price": "mark", "last_price": "last", "index_price": "index"}


def bad(msg):
    deny("blocked_risk", msg)


def txt(d):
    return decimal_text(Decimal(d))


def num(v, field, maximum=None, allow_zero=False):
    if type(v) is Decimal:
        v = txt(v)
    if type(v) is float:
        v = format(Decimal(repr(v)), "f")
    if type(v) not in (int, str) or not DECIMAL_RE.fullmatch(str(v)):
        bad(f"{field}: número decimal no válido.")
    d = Decimal(str(v))
    if d < 0 or (d == 0 and not allow_zero):
        bad(f"{field}: debe ser mayor que cero.")
    if maximum is not None and d > Decimal(str(maximum)):
        bad(f"{field}: supera el máximo permitido ({maximum}).")
    return txt(d)


def integer(v, field, lo, hi):
    if isinstance(v, str) and re.fullmatch(r"\d{1,12}", v):
        v = int(v)
    if type(v) is not int or not lo <= v <= hi:
        bad(f"{field}: entero entre {lo} y {hi} requerido.")
    return v


def boolean(v, field):
    if type(v) is not bool:
        bad(f"{field}: debe ser verdadero o falso.")
    return v


def choice(v, field, options, fold=str.lower):
    if not isinstance(v, str) or fold(v) not in options:
        bad(f"{field}: usa {', '.join(options)}.")
    return fold(v)


def trigger(v):
    if not isinstance(v, str) or (v not in TRIGGERS and v.lower() not in TRIGGERS):
        bad("trigger_type: usa mark, last o index.")
    return TRIGGERS.get(v) or TRIGGERS[v.lower()]


def _tps(v):
    if isinstance(v, str) and ":" in v:
        v = split_tps_text(v)
    elif type(v) in (int, float, str, Decimal):
        v = [{"price": v, "pct": "100"}]
    if not isinstance(v, list) or len(v) > MAX_TPS:
        bad(f"take_profits: lista de hasta {MAX_TPS} objetivos.")
    out, total, seen = [], D0, set()
    for item in v:
        if type(item) in (int, float, str, Decimal):
            item = {"price": item}
        if isinstance(item, (list, tuple)) and len(item) == 2:
            item = {"price": item[0], "pct": item[1]}
        if not isinstance(item, dict) or "price" not in item or set(item) - {"price", "pct"}:
            bad("take_profits: cada objetivo requiere price y opcionalmente pct.")
        tp = {"price": num(item["price"], "take_profits.price")}
        if tp["price"] in seen:
            bad("take_profits: precios repetidos.")
        seen.add(tp["price"])
        if item.get("pct") is not None:
            tp["pct"] = num(item["pct"], "take_profits.pct", 100)
            total += Decimal(tp["pct"])
        out.append(tp)
    missing = [t for t in out if "pct" not in t]
    if missing and len(missing) != len(out):
        bad("take_profits: indica pct en todos los objetivos o en ninguno.")
    if total > HUNDRED:
        bad("take_profits: la suma de porcentajes supera 100.")
    return out


def split_tps_text(v):
    if v == "-":
        return []
    out = []
    for part in v.split(","):
        bits = part.split(":")
        if len(bits) > 2:
            bad("take_profits: usa precio:pct,precio:pct.")
        out.append({"price": bits[0].strip(), **({"pct": bits[1].strip()} if len(bits) == 2 else {})})
    return out


def _trailing(v):
    if v is False:
        return False
    if type(v) in (int, float, str):
        v = {"callback_pct": v}
    if not isinstance(v, dict) or "callback_pct" not in v or set(v) - {"callback_pct", "activation_price"}:
        bad("trailing: requiere callback_pct y opcionalmente activation_price (o false).")
    out = {"callback_pct": num(v["callback_pct"], "trailing.callback_pct", 50)}
    if v.get("activation_price") is not None:
        out["activation_price"] = num(v["activation_price"], "trailing.activation_price")
    return out


def _auto_be(v):
    if v is True:
        return 1
    if v is False or v == 0 and type(v) is int or v == "0":
        return 0
    return integer(v, "auto_breakeven", 0, MAX_TPS)


def _field(k, v, action):
    if k == "symbol":
        if not isinstance(v, str) or not SYMBOL_RE.fullmatch(v.upper()):
            bad("symbol no válido.")
        return v.upper()
    if k == "profile_defaults":
        if not isinstance(v, list) or any(x not in tuple(SOFT_FIELDS) for x in v):
            bad("profile_defaults no válido.")
        return list(dict.fromkeys(v))
    if k == "ref":
        if not isinstance(v, str) or not REF_RE.fullmatch(v):
            bad("ref debe ser el request_id de la orden original.")
        return v
    if k == "side":
        return choice(v, k, ("BUY", "SELL"), str.upper)
    if k == "type":
        return choice(v, k, ("MARKET", "LIMIT"), str.upper)
    if k == "time_in_force":
        return choice(v, k, ("GTC", "IOC", "FOK"), str.upper)
    if k == "post_only":
        return boolean(v, k)
    if k == "stop_loss":
        if action == "move_stop" and isinstance(v, str) and v.lower() in ("breakeven", "be"):
            return BREAKEVEN
        return num(v, k)
    if k == "take_profits":
        return _tps(v)
    if k == "trailing":
        return _trailing(v)
    if k == "leverage":
        return integer(v, k, 1, 125)
    if k == "margin_mode":
        return choice("cross" if isinstance(v, str) and v.lower() == "crossed" else v, k, ("isolated", "cross"))
    if k == "trigger_type":
        return trigger(v)
    if k == "auto_breakeven":
        return _auto_be(v)
    if k == "breakeven_offset_bps":
        return num(v, k, 500, allow_zero=True)
    if k == "on_unsupported":
        return choice(v, k, ("reject", "skip"))
    if k == "sl_mode":
        return choice(v, k, ("reduce_only", "close_position"))
    if k == "risk_pct":
        return num(v, k, 25)
    if k in ("equity_pct", "close_pct"):
        return num(v, k, 100)
    if k == "tp_index":
        return integer(v, k, 1, MAX_TPS)
    if k == "halt_reason":
        return choice(v, k, HALT_REASONS)
    if k in ("expires_at", "until"):
        return integer(v, k, 1, 9999999999)
    return num(v, k)


def normalize(obj):
    """Validate shape of a master event. Keeps only fields that were given, so profiles can fill the rest."""
    if not isinstance(obj, dict):
        bad("La orden maestra debe ser un objeto.")
    raw = {}
    for k, v in obj.items():
        if k == "reduceOnly":
            boolean(v, k)
            continue
        key = ALIASES.get(k, k)
        if key in raw:
            bad(f"Campo repetido: {key}.")
        raw[key] = v
    action = raw.pop("action", "close" if raw.get("close_pct") is not None else "open")
    if not isinstance(action, str) or action not in ACTIONS + CONTROL_ACTIONS:
        bad("action no válida; usa " + ", ".join(ACTIONS) + ".")
    if obj.get("reduceOnly") is True and action == "open":
        bad("Para cerrar usa action=close con close_pct.")
    unknown = set(raw) - FIELDS[action]
    if unknown:
        bad(f"Campos no permitidos para {action}: " + ", ".join(sorted(map(str, unknown))))
    ev = {"action": action}
    for k, v in raw.items():
        if v is None:
            if k == "expires_at" and action == "open":
                bad("expires_at es obligatorio en las entradas nuevas y no puede ser nulo; omítelo para usar 30 minutos.")
            continue
        if k == "post_only" and raw.get("time_in_force") == "GTX" and v is False:
            bad("post_only contradice GTX.")
        if k == "time_in_force" and v == "GTX":
            ev[k], ev["post_only"] = "GTC", True
            continue
        ev[k] = _field(k, v, action)
    need = {"open": ("symbol", "side"), "close": ("close_pct",), "modify_entry": ("price",),
            "move_stop": ("stop_loss",), "set_trailing": ("trailing",), "halt": ("until",)}.get(action, ())
    for k in need:
        if k not in ev:
            bad(f"{action} requiere {k}.")
    if action != "open" and action not in CONTROL_ACTIONS and "ref" not in ev and "symbol" not in ev:
        bad(f"{action} requiere ref o symbol.")
    if action == "close" and ev.get("type") == "LIMIT":
        deny("blocked_unsupported", "Los cierres gestionados solo se ejecutan a mercado (MARKET).")
    if action == "modify_tp":
        one = "tp_index" in ev or "price" in ev
        if one == ("take_profits" in ev) or (one and not {"tp_index", "price"} <= set(ev)):
            bad("modify_tp requiere tp_index y price, o bien take_profits.")
    if ev.get("post_only") and ev.get("time_in_force", "GTC") != "GTC":
        bad("post_only solo se admite con time_in_force GTC.")
    if action in ("modify_entry", "modify_tp") and any("pct" not in t for t in ev.get("take_profits", [])):
        fill_split(ev["take_profits"], None)
    return ev


def default_expiry(now):
    return int(now) + DEFAULT_ENTRY_TTL


def is_managed_record(raw):
    if not isinstance(raw, str):
        return False
    if raw.startswith(PREFIX):
        return True
    try:
        obj = strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        return False
    return isinstance(obj, dict) and bool(NEW_FIELDS & set(obj))


def parse(raw):
    if isinstance(raw, dict):
        return normalize(raw)
    if not isinstance(raw, str) or not raw.strip():
        deny("blocked_sanitizer", "Registro de orden maestra vacío.")
    if len(raw) > MAX_RECORD:
        deny("blocked_sanitizer", f"El registro supera {MAX_RECORD} caracteres; usa el formato compacto zt1.")
    if raw.startswith(PREFIX):
        return decode(raw)
    try:
        obj = strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        deny("blocked_sanitizer", "Registro de orden maestra no es JSON válido ni formato zt1.")
    return normalize(obj)


# ---------------------------------------------------------------- compact wire format
CODES = {"open": "o", "close": "c", "cancel_entry": "x", "modify_entry": "m", "move_stop": "s",
         "modify_tp": "t", "set_trailing": "r", "halt": "h", "resume": "g"}
KEYS = {"symbol": "s", "side": "d", "type": "t", "price": "p", "entry_price": "e", "time_in_force": "f",
        "post_only": "o", "stop_loss": "sl", "take_profits": "tp", "risk_pct": "r", "equity_pct": "q",
        "quantity": "n", "leverage": "l", "margin_mode": "mm", "trigger_type": "w", "auto_breakeven": "b",
        "breakeven_offset_bps": "bo", "trailing": "tr", "on_unsupported": "u", "sl_mode": "sm",
        "expires_at": "x", "ref": "i", "close_pct": "c", "tp_index": "ti", "profile_defaults": "pd", "until": "hu", "halt_reason": "hr"}
SHORT = {"side": {"BUY": "b", "SELL": "s"}, "type": {"MARKET": "m", "LIMIT": "l"},
         "time_in_force": {"GTC": "g", "IOC": "i", "FOK": "f"}, "margin_mode": {"isolated": "i", "cross": "c"},
         "trigger_type": {"mark": "m", "last": "l", "index": "x"},
         "on_unsupported": {"reject": "r", "skip": "s"}, "sl_mode": {"reduce_only": "r", "close_position": "c"},
         "halt_reason": {"daily_loss": "l", "daily_trades": "t", "manual": "m"}}


def encode(ev):
    ev = normalize(ev)
    parts = ["zt1", CODES[ev["action"]]]
    for k, code in KEYS.items():
        if k not in ev:
            continue
        v = ev[k]
        if k == "profile_defaults":
            if not v:
                continue
            v = "".join(SOFT_FIELDS[x] for x in v)
        elif k in SHORT:
            v = SHORT[k][v]
        elif k == "post_only":
            v = "1" if v else "0"
        elif k == "stop_loss" and v == BREAKEVEN:
            v = "be"
        elif k == "take_profits":
            v = ",".join(t["price"] + (":" + t["pct"] if "pct" in t else "") for t in v) or "-"
        elif k == "trailing":
            v = "-" if v is False else v["callback_pct"] + (":" + v["activation_price"] if "activation_price" in v else "")
        parts.append(f"{code}={v}")
    out = ";".join(parts)
    if len(out) > MAX_RECORD:
        bad(f"La orden ocupa {len(out)} caracteres y HEL admite {MAX_RECORD}. Quita campos opcionales o mueve valores a un perfil.")
    return out


def decode(raw):
    if not re.fullmatch(r"[A-Za-z0-9;/_.:,=-]+", raw):
        deny("blocked_sanitizer", "Caracteres no válidos en el registro zt1.")
    parts = raw.split(";")
    actions = {v: k for k, v in CODES.items()}
    keys = {v: k for k, v in KEYS.items()}
    if len(parts) < 2 or parts[0] != "zt1" or parts[1] not in actions:
        deny("blocked_sanitizer", "Acción zt1 desconocida.")
    out = {"action": actions[parts[1]]}
    for part in parts[2:]:
        code, sep, v = part.partition("=")
        if not sep or code not in keys or not v:
            deny("blocked_sanitizer", f"Campo zt1 no válido: {code[:8]}.")
        k = keys[code]
        if k in out:
            deny("blocked_sanitizer", "Campo zt1 repetido.")
        if k == "profile_defaults":
            rev = {b: a for a, b in SOFT_FIELDS.items()}
            v = [rev.get(ch, "?") for ch in v]
        elif k in SHORT:
            rev = {b: a for a, b in SHORT[k].items()}
            if v not in rev:
                bad(f"{k}: valor zt1 no válido.")
            v = rev[v]
        elif k == "post_only":
            v = choice(v, k, ("0", "1")) == "1"
        elif k == "take_profits":
            v = split_tps_text(v)
        elif k == "trailing":
            if v == "-":
                v = False
            else:
                cb, _, act = v.partition(":")
                v = {"callback_pct": cb, **({"activation_price": act} if act else {})}
        out[k] = v
    return normalize(out)


# ---------------------------------------------------------------- profiles
PROFILE_KEYS = {"entry_type", "time_in_force", "post_only", "leverage", "margin_mode", "trigger_type",
                "tp_split", "auto_breakeven", "breakeven_offset_bps", "trailing", "on_unsupported",
                "sl_mode", "risk_pct"}


def check_profile(p, where="perfil"):
    if not isinstance(p, dict):
        bad(f"{where}: el perfil debe ser un objeto.")
    if set(p) - PROFILE_KEYS:
        bad(f"{where}: campos no permitidos: " + ", ".join(sorted(map(str, set(p) - PROFILE_KEYS))))
    out = {}
    for k, v in p.items():
        if v is None:
            continue
        if k == "tp_split":
            if not isinstance(v, list) or not 1 <= len(v) <= MAX_TPS:
                bad(f"{where}.tp_split: lista de 1 a {MAX_TPS} porcentajes.")
            out[k] = [num(x, "tp_split", 100) for x in v]
            if sum(Decimal(x) for x in out[k]) > HUNDRED:
                bad(f"{where}.tp_split suma más de 100.")
        elif k == "trailing":
            out[k] = _trailing(v)
            if out[k] and "activation_price" in out[k]:
                bad(f"{where}.trailing: el precio de activación depende de cada orden.")
        else:
            out[k] = _field("type" if k == "entry_type" else k, v, "open")
    if out.get("post_only") and out.get("time_in_force", "GTC") != "GTC":
        bad(f"{where}: post_only solo con GTC.")
    return out


def validate_profiles(cfg):
    profiles = cfg.get("trading_profiles")
    if profiles is None:
        return cfg
    if not isinstance(profiles, dict) or len(profiles) > 500:
        deny("blocked_allowlist", "trading_profiles debe ser un objeto.")
    for key, p in profiles.items():
        if not isinstance(key, str) or not (AGENT_RE.fullmatch(key) or STRAT_RE.fullmatch(key)):
            deny("blocked_allowlist", "Cada perfil se asocia a un agente ag_... o a una estrategia servicio_...")
        check_profile(p, key)
    return cfg


def profile_for(cfg, strategy=None, trader=None, extra=None):
    """Strategy defaults first, then the trader's own profile overrides them."""
    profiles = (cfg or {}).get("trading_profiles") or {}
    out = {}
    for p in (profiles.get(strategy), extra, profiles.get(trader)):
        if p:
            out.update(check_profile(p))
    return out


def fill_split(tps, split):
    if not tps or all("pct" in t for t in tps):
        return tps
    if split:
        if len(split) != len(tps):
            bad(f"El perfil reparte {len(split)} objetivos y la orden trae {len(tps)}; indica pct en la orden.")
        values = list(split)
    else:
        each = (HUNDRED / len(tps)).quantize(Decimal("0.01"), rounding=ROUND_FLOOR)
        values = [txt(each)] * (len(tps) - 1) + [txt(HUNDRED - each * (len(tps) - 1))]
    for t, v in zip(tps, values):
        t["pct"] = v
    return tps


def apply_profile(ev, profile):
    """Explicit per-order fields win; the profile only fills what the order omitted."""
    ev = copy.deepcopy(ev)
    if ev["action"] != "open":
        return ev
    p = profile or {}
    applied = [k for k in ev.pop("profile_defaults", []) if k in ev]

    def put(k, v):
        ev[k] = copy.deepcopy(v)
        applied.append(k)

    if "type" not in ev:
        if ev.get("price") is None and ("time_in_force" in ev or ev.get("post_only")):
            bad("time_in_force y post_only solo aplican a órdenes LIMIT.")
        if p.get("entry_type"):
            put("type", p["entry_type"])
        else:
            ev["type"] = "LIMIT" if "price" in ev else "MARKET"
    if ev["type"] == "LIMIT":
        if "price" not in ev:
            if "entry_price" not in ev:
                bad("Una orden LIMIT requiere price.")
            ev["price"] = ev["entry_price"]
        for k in ("time_in_force", "post_only"):
            if k not in ev and k in p:
                if k == "time_in_force" and ev.get("post_only") and p[k] != "GTC":
                    continue
                if k == "post_only" and p[k] and ev.get("time_in_force", "GTC") != "GTC":
                    continue
                put(k, p[k])
        ev.setdefault("time_in_force", "GTC")
    elif "price" in ev or "time_in_force" in ev or ev.get("post_only"):
        bad("Una orden MARKET no admite price, time_in_force ni post_only; usa entry_price como referencia.")
    for k in ("leverage", "margin_mode", "trigger_type", "auto_breakeven", "breakeven_offset_bps",
              "trailing", "on_unsupported", "sl_mode"):
        if k not in ev and k in p:
            put(k, p[k])
    if "risk_pct" not in ev and "risk_pct" in p and "quantity" not in ev and "equity_pct" not in ev:
        put("risk_pct", p["risk_pct"])
    fill_split(ev.get("take_profits") or [], p.get("tp_split"))
    ev["_from_profile"] = applied
    return ev


# ---------------------------------------------------------------- follower / subaccount guards
GUARD_KEYS = {"require_stop_loss", "allow_stop_loosening", "allowed_margin_modes", "allowed_trigger_types",
              "allowed_entry_types", "breakeven_after_tp", "max_trailing_pct", "fallback_trailing_pct",
              "max_entry_deviation_pct", "slippage_policy", "slippage_limit_tolerance_pct",
              "slippage_limit_ttl_s"}
DEFAULT_SLIPPAGE_PCT = Decimal("0.5")
DEFAULT_SLIPPAGE_TTL = 300


def check_guards(c, where):
    for k in ("require_stop_loss", "allow_stop_loosening"):
        if k in c:
            boolean(c[k], f"{where}.{k}")
    for k, opts in (("allowed_margin_modes", ("isolated", "cross")),
                    ("allowed_trigger_types", ("mark", "last", "index")),
                    ("allowed_entry_types", ("MARKET", "LIMIT"))):
        v = c.get(k)
        if v is not None and (not isinstance(v, list) or not v or any(x not in opts for x in v)):
            bad(f"{where}.{k}: usa {', '.join(opts)}.")
    if c.get("breakeven_after_tp") is not None:
        integer(c["breakeven_after_tp"], f"{where}.breakeven_after_tp", 1, MAX_TPS)
    for k in ("max_trailing_pct", "fallback_trailing_pct"):
        if c.get(k) is not None:
            v = Decimal(num(c[k], f"{where}.{k}", 20))
            if v < Decimal("0.1"):
                bad(f"{where}.{k}: mínimo 0.1.")
    if c.get("max_entry_deviation_pct") is not None:
        num(c["max_entry_deviation_pct"], f"{where}.max_entry_deviation_pct", 20)
    if c.get("slippage_policy") is not None:
        choice(c["slippage_policy"], f"{where}.slippage_policy", ("skip", "limit"))
    if c.get("slippage_limit_tolerance_pct") is not None:
        num(c["slippage_limit_tolerance_pct"], f"{where}.slippage_limit_tolerance_pct", 20, allow_zero=True)
    if c.get("slippage_limit_ttl_s") is not None:
        integer(c["slippage_limit_ttl_s"], f"{where}.slippage_limit_ttl_s", 10, 86400)


def guard_trailing(tr, g):
    """Tighter-only: cap the callback distance and add a fallback when the leader has none."""
    if not tr:
        fb = g.get("fallback_trailing_pct")
        if fb is None:
            return None
        tr = {"callback_pct": num(fb, "fallback_trailing_pct")}
    tr = dict(tr)
    cap = g.get("max_trailing_pct")
    if cap is not None and Decimal(tr["callback_pct"]) > Decimal(str(cap)):
        tr["callback_pct"] = txt(Decimal(str(cap)))
    return tr


def apply_guards(ev, g, market):
    notes = []
    if g.get("allowed_entry_types") and ev["type"] not in g["allowed_entry_types"]:
        deny("blocked_follower_guard", f"Tipo de entrada {ev['type']} no permitido localmente.")
    for k, gk in (("margin_mode", "allowed_margin_modes"), ("trigger_type", "allowed_trigger_types")):
        allowed = g.get(gk)
        if not allowed or (k == "margin_mode" and market == "spot"):
            continue
        if k not in ev:
            ev[k] = allowed[0]
            notes.append(f"{k}={allowed[0]} fijado por la configuración local")
        elif ev[k] not in allowed:
            deny("blocked_follower_guard", f"{k}={ev[k]} no está permitido localmente ({', '.join(allowed)}).")
    if (ev.get("stop_loss") is None) and g.get("require_stop_loss", True):
        deny("blocked_stop_loss_required", "Esta cuenta exige stop_loss (require_stop_loss) y la orden no lo incluye.")
    n = len(ev.get("take_profits") or [])
    if ev.get("auto_breakeven") and "auto_breakeven" not in ev.get("_from_profile", []) and ev["auto_breakeven"] > n:
        bad(f"auto_breakeven apunta a TP{ev['auto_breakeven']} pero la orden tiene {n} objetivos.")
    if ev.get("auto_breakeven", 0) > n:
        ev["auto_breakeven"] = 0
    force = g.get("breakeven_after_tp")
    if force is not None and int(force) <= n and (not ev.get("auto_breakeven") or int(force) < ev["auto_breakeven"]):
        ev["auto_breakeven"] = int(force)
        notes.append(f"breakeven automático local tras TP{force}")
    before = ev.get("trailing") or None
    after = guard_trailing(before, g)
    if after != before:
        notes.append(f"trailing local {after['callback_pct']}%")
        ev["trailing_forced"] = True
    ev["trailing"] = after
    return notes


# ---------------------------------------------------------------- arithmetic
def floor_tick(v, t):
    v, t = Decimal(v), Decimal(t)
    return (v / t).to_integral_value(rounding=ROUND_FLOOR) * t


def ceil_tick(v, t):
    v, t = Decimal(v), Decimal(t)
    return (v / t).to_integral_value(rounding=ROUND_CEILING) * t


def toward_entry(v, side, tick):
    """Round a stop toward the position so rounding never adds risk."""
    return ceil_tick(v, tick) if side == "BUY" else floor_tick(v, tick)


def tp_round(v, side, tick):
    return floor_tick(v, tick) if side == "BUY" else ceil_tick(v, tick)


def entry_round(v, side, tick):
    return floor_tick(v, tick) if side == "BUY" else ceil_tick(v, tick)


def opposite(side):
    return "SELL" if side == "BUY" else "BUY"


def tighter(new, old, side):
    return Decimal(new) > Decimal(old) if side == "BUY" else Decimal(new) < Decimal(old)


def stop_ok(stop, ref, side):
    return Decimal(stop) < Decimal(ref) if side == "BUY" else Decimal(stop) > Decimal(ref)


def tp_ok(tp, ref, side):
    return Decimal(tp) > Decimal(ref) if side == "BUY" else Decimal(tp) < Decimal(ref)


def breakeven_price(entry, side, bps, tick):
    off = Decimal(bps or 0) / Decimal(10000)
    entry = Decimal(entry)
    return toward_entry(entry * (1 + off) if side == "BUY" else entry * (1 - off), side, tick)


def split_quantities(total, pcts, step, too_small=lambda i, q: False):
    """Split total by percentages in whole steps. Rounding remainder goes to the last target, so
    percentages adding to 100 give back exactly total. Targets below exchange minimums are folded
    into a neighbour. Returns [(index, qty)] for kept targets."""
    total, step = floor_tick(total, step), Decimal(step)
    pcts = [Decimal(p) for p in pcts]
    if not pcts or total <= 0:
        return []
    pct_sum = min(sum(pcts), HUNDRED)
    budget = total if pct_sum == HUNDRED else floor_tick(total * pct_sum / HUNDRED, step)
    qtys = [floor_tick(total * p / HUNDRED, step) for p in pcts]
    qtys[-1] += budget - sum(qtys)
    carry, out = D0, []
    for i, q in enumerate(qtys):
        q += carry
        if q <= 0 or too_small(i, q):
            carry = q
            continue
        out.append((i, q))
        carry = D0
    if carry > 0 and out:
        i, q = out[-1]
        out[-1] = (i, q + carry)
    return out

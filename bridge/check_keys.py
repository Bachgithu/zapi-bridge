"""Read-only credential check for Bybit, KuCoin and Coinbase. Only signed GET requests on a fixed allowlist."""
import time
from urllib.parse import unquote, urlsplit

from . import xapi as X
from .exchanges import CRED_PREFIX_RE, decimal_text, http_request, read_env_file, scrub, scrub_result
from .security import Blocked, deny
from .transport import TransportError

CB = "/api/v3/brokerage"
ALLOWED = {
    "bybit": {"/v5/user/query-api", "/v5/account/wallet-balance", "/v5/account/info", "/v5/position/list"},
    "kucoin_spot": {"/api/v1/user/api-key", "/api/v1/accounts", "/api/ua/v2/account/mode"},
    "kucoin_futures": {"/api/v1/account-overview", "/api/v2/position/getPositionMode"},
    "coinbase": {CB + "/key_permissions", CB + "/accounts"},
}
GROUPS = {"bybit": ("bybit_spot",), "kucoin": ("kucoin_spot",), "coinbase": ("coinbase_spot",)}
CHOICES = ("bybit", "kucoin", "coinbase", "all")


class Reader:
    def __init__(self, kind, env, prefix, http, clock, testnet):
        self.kind, self.env, self.http, self.clock = kind, env, http, clock
        self.base = X.base_url(kind, env, testnet)
        self.creds = X.credentials(kind, env, prefix)
        self.allowed = ALLOWED.get(kind) or ALLOWED[X.family(kind)]

    def get(self, path, params=None):
        if path not in self.allowed:
            deny("blocked_allowlist", f"Endpoint no permitido en la comprobación de claves: {path}.")
        return X.send(self.kind, self.base, self.creds, "GET", path, params or {}, self.clock(), self.http, self.env)

    def maybe(self, path, params=None):
        try:
            return self.get(path, params)
        except (X.ApiError, TransportError):
            return None


def _num(v):
    from .trade_venues import D
    return D(v)


def _row(asset, total, free=None):
    return {"asset": str(asset)[:20], "balance": decimal_text(_num(total)),
            "available": None if free in (None, "") else decimal_text(_num(free))}


def _bybit(r, out):
    info = r.maybe("/v5/user/query-api")
    if info is None:
        out["warnings"].append("No se pudieron leer los permisos de la clave (normal en Bybit Demo). Revísalos en Bybit.")
    else:
        perms = info.get("permissions") or {}
        flat = [f"{g}.{p}" for g, ps in perms.items() if isinstance(ps, list) for p in ps]
        out["permissions"] = flat
        out["can_trade"] = info.get("readOnly") == 0 and any(p in flat for p in (
            "Spot.SpotTrade", "ContractTrade.Order", "Derivatives.DerivativesTrade"))
        out["dangerous"] = [p for p in flat if p.startswith("Wallet.") or "withdraw" in p.lower() or "transfer" in p.lower()]
        ips = [i for i in info.get("ips") or [] if i and i != "*"]
        out["ip_restricted"] = bool(ips)
        if info.get("uta") == 0:
            out["warnings"].append("La cuenta no es Unified Trading Account; el puente requiere una cuenta unificada.")
        if not out["can_trade"]:
            out["warnings"].append("La clave no tiene permiso de trading: solo sirve para leer.")
    rows = r.get("/v5/account/wallet-balance", {"accountType": "UNIFIED"}).get("list") or []
    acct = rows[0] if rows else {}
    out["balances"] = [_row(c.get("coin"), c.get("walletBalance"), _num(c.get("walletBalance")) - _num(c.get("locked")))
                       for c in acct.get("coin") or [] if _num(c.get("walletBalance"))]
    a = r.maybe("/v5/account/info") or {}
    if a.get("marginMode"):
        out["margin_mode"] = a["marginMode"]
        if a["marginMode"] == "PORTFOLIO_MARGIN":
            out["warnings"].append("Margen de cartera no admitido para futuros.")
    pos = r.maybe("/v5/position/list", {"category": "linear", "symbol": "BTCUSDT"}) or {}
    if any(p.get("positionIdx") for p in pos.get("list") or []):
        out["warnings"].append("BTCUSDT está en modo Hedge; cambia a One-way para operar futuros.")


def _kucoin(r, out, env, prefix, http, clock, testnet):
    info = r.get("/api/v1/user/api-key") or {}
    perms = [p.strip() for p in str(info.get("permission") or "").split(",") if p.strip()]
    out["permissions"] = perms
    out["can_trade"] = bool({"Spot", "Futures"} & set(perms))
    out["dangerous"] = [p for p in perms if "transfer" in p.lower() or "withdraw" in p.lower()]
    out["ip_restricted"] = bool(info.get("ipWhitelist"))
    if not out["can_trade"]:
        out["warnings"].append("La clave no tiene permiso Spot ni Futures: solo sirve para leer.")
    mode = (r.maybe("/api/ua/v2/account/mode") or {}).get("selfAccountMode")
    if mode and str(mode).upper() != "CLASSIC":
        out["warnings"].append(f"Cuenta KuCoin en modo {mode}; el puente usa la API clásica (CLASSIC).")
    rows = r.get("/api/v1/accounts", {"type": "trade"}) or []
    out["balances"] = [_row(a.get("currency"), a.get("balance"), a.get("available")) for a in rows if _num(a.get("balance"))]
    try:
        f = Reader("kucoin_futures", env, prefix, http, clock, testnet)
        a = f.get("/api/v1/account-overview", {"currency": "USDT"}) or {}
        out["futures_balance"] = _row("USDT", a.get("accountEquity"), a.get("availableBalance"))
        pm = (f.maybe("/api/v2/position/getPositionMode") or {}).get("positionMode")
        if pm in (1, "1"):
            out["warnings"].append("Futuros en modo Hedge; cambia a One-way.")
    except (X.ApiError, TransportError, Blocked) as e:
        out["warnings"].append(f"Cuenta de futuros no disponible: {getattr(e, 'reason', e)}")


def _coinbase(r, out):
    from .xvenues import cb_balances
    p = r.get(CB + "/key_permissions")
    out["permissions"] = [k for k in ("can_view", "can_trade", "can_transfer") if p.get(k) is True]
    out["can_trade"] = p.get("can_trade") is True
    out["dangerous"] = ["can_transfer"] if p.get("can_transfer") is True else []
    if not out["can_trade"]:
        out["warnings"].append("La clave no tiene permiso Trade: solo sirve para leer.")
    bal = cb_balances(lambda m, path, q: r.get(path, q))
    out["balances"] = [_row(c, a + h, a) for c, (a, h) in bal.items() if a + h]


def _secrets(env):
    from .es256 import normalize_pem
    out = []
    for k, v in env.items():
        if not v or k.endswith("_BASE_URL") or k in X.PUBLIC_ENVS:
            continue
        out.append(v)
        if "COINBASE" in k:
            out += [x for x in normalize_pem(v).split() if len(x) > 16 and "PRIVATE" not in x]
        if k == "BINANCE_PROXY_URL":
            try:
                pw = urlsplit(v).password
                if pw:
                    out += [pw, unquote(pw)]
            except ValueError:
                pass
    return out


def check(group, env_path, prefix=None, http=None, clock=time.time, testnet=False):
    kind = GROUPS[group][0]
    out = {"exchange": group, "ok": False, "base_url": None, "warnings": [], "dangerous": []}
    from .exchanges import adapter_disabled, disabled_message
    if adapter_disabled(kind):
        out.update(error=disabled_message(kind), disabled=True, balances=[])
        return out
    hidden = []
    try:
        env = read_env_file(env_path)
        hidden = _secrets(env)
        out["base_url"] = X.base_url(kind, env, testnet)
        r = Reader(kind, env, prefix, http or http_request, clock, testnet)
        if group == "bybit":
            _bybit(r, out)
        elif group == "kucoin":
            _kucoin(r, out, env, prefix, http or http_request, clock, testnet)
        else:
            _coinbase(r, out)
        out["ok"] = True
        if out.get("ip_restricted") is False:
            out["warnings"].append("La clave no está restringida por IP.")
    except Blocked as e:
        out["error"] = e.reason
    except (X.ApiError, TransportError) as e:
        out["error"] = str(e)
    except (AttributeError, TypeError, KeyError, IndexError):
        out["error"] = "Respuesta inesperada del exchange."
    out["warnings"] = [scrub(w, hidden) for w in out["warnings"]]
    if "error" in out:
        out["error"] = scrub(out["error"], hidden)
    out["balances"] = sorted(out.get("balances", []), key=lambda b: -abs(_num(b["balance"])))[:20]
    return scrub_result(out, hidden)


def run(which, env_path, prefix=None, http=None, clock=time.time, testnet=False):
    if which not in CHOICES:
        deny("blocked_allowlist", "Exchange no válido.")
    if prefix and not CRED_PREFIX_RE.fullmatch(prefix):
        deny("blocked_credentials", "Prefijo no válido.")
    groups = list(GROUPS) if which == "all" else [which]
    if which == "all":
        env = read_env_file(env_path)
        groups = [g for g in groups if X.has_keys(GROUPS[g][0], env, prefix)] or groups
    return [check(g, env_path, prefix, http, clock, testnet) for g in groups]


def exit_code(rows):
    if any(r.get("dangerous") for r in rows):
        return 3
    return 0 if all(r.get("ok") for r in rows) else 2


def render(rows):
    lines = ["Comprobación de solo lectura: no se coloca ninguna orden."]
    for r in rows:
        lines += ["", f"== {str(r.get('exchange', '?')).upper()}  {r.get('base_url') or ''}"]
        if r.get("dangerous"):
            bar = "!" * 72
            lines += [bar, "!!! PELIGRO: ESTA CLAVE PUEDE RETIRAR O TRANSFERIR FONDOS: " + ", ".join(r["dangerous"]),
                      "!!! DANGER: THIS KEY HAS WITHDRAW/TRANSFER PERMISSION.",
                      "!!! No la uses en el puente. Crea otra clave solo con lectura y trading.", bar]
        if not r.get("ok"):
            lines.append(f"ERROR: {r.get('error')}")
            continue
        lines.append("Claves válidas.")
        if "permissions" in r:
            lines.append("Permisos: " + (", ".join(r["permissions"]) or "(ninguno)"))
            lines.append("Puede operar: " + ("sí" if r.get("can_trade") else "no"))
        if "ip_restricted" in r:
            lines.append("Restringida por IP: " + ("sí" if r["ip_restricted"] else "no"))
        if r.get("margin_mode"):
            lines.append("Modo de margen: " + r["margin_mode"])
        for b in r["balances"] or []:
            lines.append(f"  {b['asset']}: {b['balance']}" + (f" (disponible {b['available']})" if b["available"] is not None else ""))
        if not r["balances"]:
            lines.append("  Sin saldo.")
        if r.get("futures_balance"):
            b = r["futures_balance"]
            lines.append(f"  Futuros {b['asset']}: {b['balance']}")
        lines += ["Aviso: " + w for w in r["warnings"]]
    return "\n".join(lines)


def check_account(kind, env_path, clock=time.time, http=None, testnet=False):
    """Same check in the shape the panel expects."""
    r = check(X.family(kind), env_path, None, http, clock, testnet)
    if r.get("dangerous"):
        r["warnings"] = ["PELIGRO / DANGER: la clave puede retirar o transferir fondos / key can withdraw or transfer: "
                         + ", ".join(r["dangerous"])] + r.get("warnings", [])
    if kind == "kucoin_futures" and r.get("ok"):
        r["base_url"] = X.base_url(kind, read_env_file(env_path))
        r["balances"] = [r["futures_balance"]] if r.get("futures_balance") else []
    return r

"""Registry, credentials and signed requests for Bybit, KuCoin and Coinbase."""
import base64
import hashlib
import hmac
import json
import re
from urllib.parse import quote, urlencode, urlsplit

from .exchanges import USER_AGENT, check_base_url, proxy_map, scrub, valid_credential
from .security import deny
from .transport import TransportError

# kind -> family, env family, default host, label, quotes, client id prefix
KINDS = {
    "bybit_spot": ("bybit", "BYBIT", "https://api.bybit.com", "Bybit Spot", ("USDT", "USDC"), "zapib_"),
    "bybit_futures": ("bybit", "BYBIT", "https://api.bybit.com", "Bybit Futuros", ("USDT",), "zapiy_"),
    "kucoin_spot": ("kucoin", "KUCOIN", "https://api.kucoin.com", "KuCoin Spot", ("USDT", "USDC"), "zapic_"),
    "kucoin_futures": ("kucoin", "KUCOIN_FUTURES", "https://api-futures.kucoin.com", "KuCoin Futuros", ("USDT",), "zapicf_"),
    "coinbase_spot": ("coinbase", "COINBASE", "https://api.coinbase.com", "Coinbase Spot", ("USDT", "USDC", "USD"), "zapicb_"),
}
URL_ENV = {"bybit_spot": "BYBIT_BASE_URL", "bybit_futures": "BYBIT_BASE_URL", "kucoin_spot": "KUCOIN_BASE_URL",
           "kucoin_futures": "KUCOIN_FUTURES_BASE_URL", "coinbase_spot": "COINBASE_BASE_URL"}
HOSTS = {"bybit_spot": ("api.bybit.com", "api.bytick.com"), "bybit_futures": ("api.bybit.com", "api.bytick.com"),
         "kucoin_spot": ("api.kucoin.com",), "kucoin_futures": ("api-futures.kucoin.com",),
         "coinbase_spot": ("api.coinbase.com",)}
TEST_HOSTS = {"bybit_spot": ("api-testnet.bybit.com", "api-demo.bybit.com"),
              "bybit_futures": ("api-testnet.bybit.com", "api-demo.bybit.com")}
FAMILIES = ("BYBIT", "KUCOIN", "KUCOIN_FUTURES", "COINBASE")
ENVS = {f"{f}_API_{s}" for f in FAMILIES for s in ("KEY", "SECRET")} | \
    {"KUCOIN_API_PASSPHRASE", "KUCOIN_FUTURES_API_PASSPHRASE", "KUCOIN_API_KEY_VERSION"} | set(URL_ENV.values())
PUBLIC_ENVS = {"KUCOIN_API_KEY_VERSION"}
SYMBOL_RE = re.compile(r"[A-Z0-9]{3,24}")
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")


def label(kind):
    return KINDS[kind][3]


def family(kind):
    return KINDS[kind][0]


def fields(fam):
    return ("KEY", "SECRET", "PASSPHRASE") if fam.startswith("KUCOIN") else ("KEY", "SECRET")


def env_names(kind, prefix=None):
    fam = KINDS[kind][1]
    pre = f"{prefix}_" if prefix else ""
    return [f"{pre}{fam}_API_{s}" for s in fields(fam)]


def split_symbol(kind, symbol):
    if isinstance(symbol, str) and SYMBOL_RE.fullmatch(symbol):
        for q in KINDS[kind][4]:
            if symbol.endswith(q) and len(symbol) > len(q):
                return symbol[:-len(q)], q
    deny("blocked_risk", f"Símbolo no válido para {label(kind)}: usa el formato BTC{KINDS[kind][4][0]} "
                         f"(cotizado en {', '.join(KINDS[kind][4])}).")


def native(kind, symbol):
    base, q = split_symbol(kind, symbol)
    if kind in ("kucoin_spot", "coinbase_spot"):
        return f"{base}-{q}"
    if kind == "kucoin_futures":
        return ("XBT" if base == "BTC" else base) + q + "M"
    return symbol


def canonical(kind, sym):
    """Exchange symbol -> bridge symbol, or None when it is outside the supported market."""
    s = str(sym or "").upper()
    if kind in ("kucoin_spot", "coinbase_spot"):
        parts = s.split("-")
        if len(parts) != 2:
            return None
        base, q = parts
    elif kind == "kucoin_futures":
        if not s.endswith("USDTM"):
            return None
        base, q = s[:-5], "USDT"
        base = "BTC" if base == "XBT" else base
    else:
        q = next((q for q in KINDS[kind][4] if s.endswith(q)), None)
        base = s[:-len(q)] if q else ""
    out = base + (q or "")
    return out if q in KINDS[kind][4] and base and SYMBOL_RE.fullmatch(out) else None


def safe_id(v):
    v = str(v) if v is not None else ""
    if not ID_RE.fullmatch(v):
        raise TransportError(None, "Identificador de orden no válido.")
    return v


def base_url(kind, env, testnet=False):
    """testnet=True admits Bybit's test hosts; callers pass it only under the testnet lock."""
    name = URL_ENV[kind]
    url = env.get(name) or KINDS[kind][2]
    hosts = set(HOSTS[kind]) | (set(TEST_HOSTS.get(kind, ())) if testnet else set())
    host = (urlsplit(url).hostname or "").lower() if isinstance(url, str) else ""
    if not testnet and host in TEST_HOSTS.get(kind, ()):
        deny("blocked_testnet", f"{host} solo se usa con el modo testnet ('zapi_bridge.py testnet enable').")
    return check_base_url(url, name, hosts)


def has_keys(kind, env, prefix=None):
    return any(env.get(n) for n in _names(kind, env, prefix))


def _names(kind, env, prefix):
    names = env_names(kind, prefix)
    if kind == "kucoin_futures" and not any(env.get(n) for n in names):
        return env_names("kucoin_spot", prefix)
    return names


def credentials(kind, env, prefix=None):
    """Returns a tuple (key, secret[, passphrase])."""
    names = _names(kind, env, prefix)
    vals = [env.get(n) for n in names]
    missing = f"Faltan {' / '.join(names)} válidos en el archivo local .env."
    if not all(vals):
        deny("blocked_credentials", missing)
    if family(kind) == "coinbase":
        from . import es256
        if not valid_credential(vals[0]):
            deny("blocked_credentials", missing)
        try:
            es256.load_key(vals[1])
        except ValueError as e:
            if str(e) == "ed25519":
                deny("blocked_credentials", f"{names[1]} parece una clave Ed25519. Crea en Coinbase CDP una clave "
                                            "con algoritmo ECDSA.")
            deny("blocked_credentials", f"{names[1]} no es una clave privada ECDSA válida de Coinbase CDP.")
        return tuple(vals)
    for n, v in zip(names, vals):
        ok = (isinstance(v, str) and all(32 <= ord(c) <= 126 for c in v)) if n.endswith("PASSPHRASE") else valid_credential(v)
        if not ok:
            deny("blocked_credentials", missing)
    return tuple(vals)


# ------------------------------------------------------------------ signing
def bybit_prehash(ts, key, recv, payload):
    return f"{ts}{key}{recv}{payload}"


def bybit_sign(secret, msg):
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()


def kucoin_sign(secret, msg):
    return base64.b64encode(hmac.new(secret.encode(), msg.encode(), hashlib.sha256).digest()).decode()


def _json(p):
    return json.dumps(p, separators=(",", ":"))


def build_request(kind, base, creds, method, path, params, now, env=None):
    """Returns (url, headers, body, secrets_to_scrub)."""
    fam = family(kind)
    params = params or {}
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    ts = str(int(now * 1000))
    get = method in ("GET", "DELETE")
    q = urlencode(params, doseq=True, safe="%") if get and params else ""
    body = "" if get else (_json(params) if params or fam != "kucoin" else "")
    url = base + path + ("?" + q if q else "")
    if not get:
        headers["Content-Type"] = "application/json"
    if fam == "bybit":
        key, secret = creds
        sig = bybit_sign(secret, bybit_prehash(ts, key, "5000", q if get else body))
        headers.update({"X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": ts, "X-BAPI-RECV-WINDOW": "5000", "X-BAPI-SIGN": sig})
        hidden = [key, secret, sig]
    elif fam == "kucoin":
        key, secret, phrase = creds
        raw_q = "&".join(f"{k}={v}" for k, v in params.items()) if get else ""
        target = path + ("?" + raw_q if raw_q else "")
        url = base + path + ("?" + urlencode(params, quote_via=quote) if raw_q else "")
        sig, enc = kucoin_sign(secret, ts + method + target + body), kucoin_sign(secret, phrase)
        ver = (env or {}).get("KUCOIN_API_KEY_VERSION") or "3"
        if ver not in ("2", "3"):
            deny("blocked_credentials", "KUCOIN_API_KEY_VERSION debe ser 2 o 3.")
        headers.update({"KC-API-KEY": key, "KC-API-SIGN": sig, "KC-API-TIMESTAMP": ts, "KC-API-PASSPHRASE": enc,
                        "KC-API-KEY-VERSION": ver, "Content-Type": "application/json"})
        hidden = [key, secret, phrase, sig, enc]
    else:
        from . import es256
        key, secret = creds
        host = urlsplit(base).netloc
        token = es256.jwt(key, es256.load_key(secret), f"{method} {host}{path}", now)
        headers["Authorization"] = "Bearer " + token
        hidden = [key, secret, token] + [x for x in es256.normalize_pem(secret).split() if len(x) > 20]
    return url, headers, (None if get else body.encode()), hidden


class ApiError(Exception):
    def __init__(self, msg, code=None, status=None):
        super().__init__(msg)
        self.code, self.status = code, status


BYBIT_UNSURE = {10000, 10016, 170001, 170007, 170032, 170234, 170146, 170212, 110079, 110072, 170141}
KUCOIN_UNSURE = {"500000", "230005", "102426", "300018", "102428"}


def send(kind, base, creds, method, path, params, now, http, env=None):
    """Signed call. Returns the unwrapped payload; ApiError = refused, TransportError = unknown outcome."""
    url, headers, data, hidden = build_request(kind, base, creds, method, path, params, now, env)
    status, r, err = http(method, url, headers, data, proxy_map(env or {}))
    r = err if r is None else r
    fam, name = family(kind), label(kind)
    write = method != "GET"
    if status is None or status >= 500 or status == 408:
        raise TransportError(status, f"{name} no completó la operación.")
    if fam == "bybit":
        if isinstance(r, dict) and type(r.get("retCode")) is int:
            code = r["retCode"]
            if code == 0 and 200 <= status < 300:
                return r.get("result") if isinstance(r.get("result"), dict) else {}
            text = f"{name} {code} {scrub(r.get('retMsg', ''), hidden)[:140]}"
            if code in BYBIT_UNSURE or (code == 10006 and not write):
                raise TransportError(status, text)
            raise ApiError(text, code, status)
    elif fam == "kucoin":
        if isinstance(r, dict) and r.get("code") is not None:
            code = str(r["code"])
            if code == "200000" and 200 <= status < 300:
                return r.get("data")
            text = f"{name} {code} {scrub(r.get('msg', ''), hidden)[:140]}"
            if code in KUCOIN_UNSURE or (code == "429000" and not write):
                raise TransportError(status, text)
            raise ApiError(text, code, status)
    else:
        if 200 <= status < 300 and isinstance(r, dict):
            return r
        if 400 <= status < 500:
            if status == 429 and not write:
                raise TransportError(status, f"{name}: demasiadas solicitudes.")
            r = r if isinstance(r, dict) else {}
            code = r.get("error") if isinstance(r.get("error"), str) else str(status)
            msg = r.get("message") or r.get("error_details") or ("clave o firma rechazada" if status == 401 else "")
            raise ApiError(f"{name} {scrub(code, hidden)[:60]} {scrub(msg, hidden)[:140]}".strip(), code, status)
    if 400 <= status < 500:
        if status == 429 and not write:
            raise TransportError(status, f"{name}: demasiadas solicitudes.")
        hint = " (acceso denegado: revisa la clave, la IP permitida o restricciones regionales)" if status in (401, 403) else ""
        raise ApiError(f"{name}: HTTP {status}{hint}", status, status)
    raise TransportError(status, f"{name} devolvió una respuesta no válida.")

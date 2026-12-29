"""Utilidades compartidas por los adaptadores de exchanges de v0.5.0 (solo biblioteca estándar)."""
import base64
import binascii
import hashlib
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from .rest import parse_url, strict_json
from .security import Blocked, deny
from .transport import NoRedirect

USER_AGENT = "zapi-bridge/0.5.0"
DECIMAL_RE = re.compile(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,18})?")
BALANCE_RE = re.compile(r"-?[0-9]{1,30}(?:\.[0-9]{1,30})?")

MORE_KINDS = ("bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot")

# ---------------------------------------------------------------------------
# Adapters disabled in this release (for maintainers).
# Bybit, KuCoin and Coinbase are in the source tree but have not passed a
# real-money test yet, so v0.5.0 ships with them turned off: their services
# refuse to run, the panel shows them as "coming soon", check-keys does not
# contact them and their leader watchers do not start.
# To enable one after its real-money verification, remove it from
# UNVERIFIED_ADAPTERS below. This is deliberately the only switch: there is no
# environment variable, config key or panel option that turns them on.
UNVERIFIED_ADAPTERS = ("bybit_spot", "bybit_futures", "kucoin_spot", "kucoin_futures", "coinbase_spot")
_DISABLED_NAMES = {"bybit_spot": "Bybit Spot", "bybit_futures": "Bybit Futures", "kucoin_spot": "KuCoin Spot",
                   "kucoin_futures": "KuCoin Futures", "coinbase_spot": "Coinbase Spot"}


def adapter_disabled(kind):
    return kind in UNVERIFIED_ADAPTERS


def disabled_message(kind):
    name = _DISABLED_NAMES.get(kind, str(kind))
    return (f"{name} aún no está disponible, pendiente de verificación con dinero real. / "
            f"{name} is not yet available, pending real-money verification.")


def require_enabled(kind):
    if adapter_disabled(kind):
        from .security import deny
        deny("blocked_unavailable", disabled_message(kind))


class UnavailableAdapter:
    """Stands in for a disabled exchange adapter: every operation is refused with a clear message."""
    unavailable = True

    def __init__(self, kind, service=None):
        self.kind, self.service = kind, service
        self.operations = []
        self.message = None

    def _refuse(self, *args, **kwargs):
        require_enabled(self.kind)

    preflight_order = preview = create = update = delete = restore = check_account = _refuse

    def trade_venue(self):
        require_enabled(self.kind)
# ---------------------------------------------------------------------------
EXCHANGE_KINDS = ("binance_futures", "kraken_spot", "kraken_futures") + MORE_KINDS
EXCHANGE_ENVS = {
    "BINANCE_FUTURES_API_KEY", "BINANCE_FUTURES_API_SECRET", "BINANCE_FUTURES_BASE_URL",
    "KRAKEN_API_KEY", "KRAKEN_API_SECRET", "KRAKEN_BASE_URL",
    "KRAKEN_FUTURES_API_KEY", "KRAKEN_FUTURES_API_SECRET", "KRAKEN_FUTURES_BASE_URL",
}
MORE_ENVS = {f"{f}_API_{s}" for f in ("BYBIT", "KUCOIN", "KUCOIN_FUTURES", "COINBASE") for s in ("KEY", "SECRET")} | {
    "KUCOIN_API_PASSPHRASE", "KUCOIN_FUTURES_API_PASSPHRASE", "KUCOIN_API_KEY_VERSION",
    "BYBIT_BASE_URL", "KUCOIN_BASE_URL", "KUCOIN_FUTURES_BASE_URL", "COINBASE_BASE_URL"}
EXCHANGE_ENVS = EXCHANGE_ENVS | MORE_ENVS
ALL_ENVS = EXCHANGE_ENVS | {"BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_BASE_URL", "BINANCE_PROXY_URL"}


def number(value, field):
    if type(value) not in (int, float, str):
        deny("blocked_risk", f"{field}: se requiere un número positivo.")
    if type(value) is float and not math.isfinite(value):
        deny("blocked_risk", f"{field}: número no finito.")
    text = format(Decimal(str(value)), "f") if type(value) is float else str(value)
    if not DECIMAL_RE.fullmatch(text):
        deny("blocked_risk", f"{field}: número decimal no válido.")
    try:
        d = Decimal(text)
    except InvalidOperation:
        deny("blocked_risk", f"{field}: número no válido.")
    if not d.is_finite() or d <= 0:
        deny("blocked_risk", f"{field}: debe ser mayor que cero.")
    return d


def decimal_text(d):
    text = format(d, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def balance_number(value):
    if type(value) in (int, float) and not isinstance(value, bool):
        if type(value) is float and not math.isfinite(value):
            return None
        return Decimal(str(value))
    if isinstance(value, str) and BALANCE_RE.fullmatch(value):
        try:
            return Decimal(value)
        except InvalidOperation:
            return None
    return None


def balance_text(value):
    d = balance_number(value)
    return decimal_text(d) if d is not None else None


def client_id(prefix, service, revision):
    if not isinstance(service, str) or type(revision) is not int or revision < 1:
        deny("blocked_integrity", "Servicio o revisión no válidos para la orden.")
    digest = hashlib.sha256(json.dumps([service, revision], separators=(",", ":")).encode()).hexdigest()
    return prefix + digest[:30]


def parse_record(raw, label):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 200:
        deny("blocked_sanitizer", f"Registro de {label} ausente o demasiado largo.")
    try:
        obj = strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        deny("blocked_sanitizer", f"La orden de {label} debe ser un objeto JSON válido.")
    if not isinstance(obj, dict):
        deny("blocked_sanitizer", f"La orden de {label} debe ser un objeto JSON.")
    return obj



SUBACCOUNT_ENV_RE = re.compile(
    r"^[A-Z][A-Z0-9_]{0,31}_(?:(?:BINANCE|BINANCE_FUTURES|KRAKEN|KRAKEN_FUTURES|BYBIT|KUCOIN|KUCOIN_FUTURES|COINBASE)"
    r"_API_(?:KEY|SECRET)|(?:KUCOIN|KUCOIN_FUTURES)_API_PASSPHRASE)$"
)
CRED_PREFIX_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,31}$")


def _is_subaccount_exchange_env(name):
    return isinstance(name, str) and SUBACCOUNT_ENV_RE.fullmatch(name) is not None


def check_credential_prefix(c):
    prefix = c.get("credential_prefix")
    if prefix is not None and prefix != "":
        if not isinstance(prefix, str) or not CRED_PREFIX_RE.fullmatch(prefix):
            deny("blocked_credentials", "credential_prefix no válido; usa MAYUSCULAS_GUION_BAJO.")
    return prefix or None

def join_pem_lines(lines):
    """Fold a multi-line PEM value pasted into .env onto one line with escaped newlines."""
    out, i = [], 0
    while i < len(lines):
        line = lines[i].strip()
        k, _, v = line.partition("=")
        if k.strip().endswith("COINBASE_API_SECRET") and "-----BEGIN" in v and "-----END" not in v:
            parts = [v.strip().strip("\"'")]
            j = i + 1
            while j < len(lines) and j - i < 40:
                parts.append(lines[j].strip().strip("\"'"))
                if "-----END" in lines[j]:
                    break
                j += 1
            else:
                deny("blocked_credentials", "La clave PEM de Coinbase en .env está incompleta.")
            if "-----END" not in parts[-1]:
                deny("blocked_credentials", "La clave PEM de Coinbase en .env está incompleta.")
            out.append(k.strip() + "=" + "\\n".join(p for p in parts if p))
            i = j + 1
            continue
        out.append(lines[i])
        i += 1
    return out


def read_env_file(path, wanted=ALL_ENVS):
    """Lee exclusivamente el archivo local .env; nunca usa el entorno del proceso."""
    if path is None:
        return {}
    p = Path(path)
    if p.is_symlink():
        deny("blocked_credentials", "El archivo .env no puede ser un enlace simbólico.")
    if not p.exists():
        return {}
    try:
        lines = p.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        deny("blocked_credentials", "No se pudo leer el archivo local .env.")
    lines = join_pem_lines(lines)
    out = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k not in wanted and not _is_subaccount_exchange_env(k):
            continue
        if k in out:
            deny("blocked_credentials", "El archivo local .env contiene variables duplicadas.")
        if v.startswith('"'):
            try:
                v = json.loads(v)
            except ValueError:
                deny("blocked_credentials", "El archivo local .env tiene un valor no válido.")
        elif len(v) >= 2 and v[0] == v[-1] == "'":
            v = v[1:-1]
        if not isinstance(v, str):
            deny("blocked_credentials", "El archivo local .env tiene un valor no válido.")
        out[k] = v
    return out


def check_base_url(url, name, allowed_hosts=None):
    p = parse_url(url, allow_local=True)
    if p.query or p.path not in ("", "/"):
        deny("blocked_allowlist", f"{name} debe ser solo el servidor, sin ruta ni consulta.")
    host = p.hostname.lower()
    if allowed_hosts is not None and p.scheme == "https" and host not in allowed_hosts:
        deny("blocked_allowlist", f"{name} debe apuntar a {', '.join(sorted(allowed_hosts))} (o a un servidor local de pruebas).")
    return url.rstrip("/")


def proxy_map(env):
    proxy = env.get("BINANCE_PROXY_URL")
    if not proxy:
        return {}
    try:
        pp = urlsplit(proxy)
        valid = pp.scheme in ("http", "https") and bool(pp.hostname) and not pp.query and not pp.fragment
        _ = pp.port
    except ValueError:
        valid = False
    if not valid:
        deny("blocked_allowlist", "BINANCE_PROXY_URL no es un proxy HTTP válido.")
    return {"http": proxy, "https": proxy}


def valid_credential(value):
    return bool(value) and isinstance(value, str) and all(33 <= ord(ch) <= 126 for ch in value)


def decode_b64_secret(secret, name):
    if not valid_credential(secret):
        deny("blocked_credentials", f"Falta {name} válido en el archivo local .env.")
    try:
        raw = base64.b64decode(secret, validate=True)
    except (binascii.Error, ValueError):
        deny("blocked_credentials", f"{name} debe estar codificado en base64, tal como lo entrega Kraken.")
    if not raw:
        deny("blocked_credentials", f"{name} no es válido.")
    return raw


_nonce_lock = threading.Lock()
_last_nonce = 0


def next_nonce(clock=time.time):
    """Nonce estrictamente creciente en milisegundos (Kraken rechaza nonces repetidos)."""
    global _last_nonce
    with _nonce_lock:
        value = max(int(clock() * 1000), _last_nonce + 1)
        _last_nonce = value
    return str(value)


def http_request(method, url, headers, data=None, proxies=None, timeout=30, max_bytes=4 * 1024 * 1024):
    """Solicitud HTTP sin redirecciones. Devuelve (status, json, raw_error_body).

    status es None si no hubo conexión. Nunca lanza excepciones con datos sensibles.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies or {}), NoRedirect())
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as response:
            status = response.status
            raw = response.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return status, None, None
            try:
                return status, strict_json(raw.decode("utf-8")), None
            except (ValueError, UnicodeError, RecursionError):
                return status, None, None
    except urllib.error.HTTPError as e:
        status = e.code if type(e.code) is int else None
        body = None
        try:
            raw = e.read(65536)
            try:
                body = strict_json(raw.decode("utf-8"))
            except (ValueError, UnicodeError, RecursionError):
                body = None
        except Exception:
            pass
        finally:
            e.close()
        return status, body, body
    except Exception:
        return None, None, None


def scrub(text, secrets):
    text = str(text)
    for s in secrets:
        if s:
            text = text.replace(s, "[oculto]")
    return text[:300]


def scrub_result(out, secrets, signatures=()):
    text = json.dumps(out, ensure_ascii=False)
    if any(s and s in text for s in secrets) or any(sig and sig in text for sig in signatures):
        return {"ok": False, "base_url": out.get("base_url"),
                "error": "La respuesta contenía datos sensibles y fue descartada.",
                "error_en": "The response contained sensitive data and was discarded."}
    return out


def check_list(c, key, default, possible, label, lower=False):
    values = c.get(key, default)
    if not isinstance(values, list) or not values:
        deny("blocked_risk", f"{key} no válido; valores admitidos: {', '.join(possible)}.")
    norm = []
    for v in values:
        if not isinstance(v, str):
            deny("blocked_risk", f"{key} no válido; valores admitidos: {', '.join(possible)}.")
        n = v.lower() if lower else v.upper()
        if n not in possible:
            deny("blocked_risk", f"{key} no válido; valores admitidos: {', '.join(possible)}.")
        norm.append(n)
    if len(set(norm)) != len(norm):
        deny("blocked_risk", f"{key} contiene duplicados.")
    return norm


def check_cap(c, key, default):
    cap = c.get(key, default)
    if type(cap) not in (int, float) or not math.isfinite(cap) or cap <= 0:
        deny("blocked_risk", f"{key} debe ser un número positivo y finito.")
    return Decimal(str(cap))


def check_bool(c, key, default):
    v = c.get(key, default)
    if type(v) is not bool:
        deny("blocked_risk", f"{key} debe ser verdadero o falso.")
    return v


def check_leverage_cap(c, default=3):
    v = c.get("max_leverage", default)
    if type(v) is not int or not 1 <= v <= 20:
        deny("blocked_risk", "max_leverage debe ser un entero entre 1 y 20.")
    return v


def check_order_leverage(order, cap):
    if "leverage" not in order:
        return None
    lev = order["leverage"]
    if type(lev) is not int or lev < 1:
        deny("blocked_risk", "leverage debe ser un entero mayor o igual que 1.")
    if lev > cap:
        deny("blocked_risk", f"El apalancamiento solicitado ({lev}x) supera el máximo local de {cap}x.")
    return lev


class OrderStore:
    """Registro local de órdenes por identificador determinista (idempotencia y cancelación)."""

    def __init__(self, ledger, table):
        self.ledger = ledger
        self.table = table
        self.memory = {}

    def _db(self):
        db = self.ledger.db
        db.execute(f"""CREATE TABLE IF NOT EXISTS {self.table} (
            client_order_id TEXT PRIMARY KEY,
            service TEXT NOT NULL,
            data TEXT NOT NULL)""")
        return db

    def get(self, cid, service):
        if not cid:
            return None
        if self.ledger is None:
            item = self.memory.get((str(cid), service))
            return dict(item) if item else None
        row = self._db().execute(f"SELECT data FROM {self.table} WHERE client_order_id=? AND service=?",
                                 (str(cid), service)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, data, service):
        if self.ledger is None:
            self.memory[(data["client_order_id"], service)] = dict(data)
            return
        db = self._db()
        with db:
            db.execute(f"""INSERT INTO {self.table}(client_order_id,service,data) VALUES(?,?,?)
                ON CONFLICT(client_order_id) DO UPDATE SET data=excluded.data""",
                       (data["client_order_id"], service, json.dumps(data, sort_keys=True)))


def adapter_class(kind):
    if kind == "binance_futures":
        from .binance_futures import BinanceFuturesAdapter
        return BinanceFuturesAdapter
    if kind == "kraken_spot":
        from .kraken_spot import KrakenSpotAdapter
        return KrakenSpotAdapter
    if kind == "kraken_futures":
        from .kraken_futures import KrakenFuturesAdapter
        return KrakenFuturesAdapter
    if kind in MORE_KINDS:
        from .xadapter import ADAPTERS
        return ADAPTERS[kind]
    return None


def validate_kind(kind, options):
    if kind == "binance_futures":
        from .binance_futures import validate_config_options
    elif kind == "kraken_spot":
        from .kraken_spot import validate_config_options
    elif kind == "kraken_futures":
        from .kraken_futures import validate_config_options
    elif kind in MORE_KINDS:
        from .xadapter import validate_config_options
    else:
        deny("blocked_allowlist", "Adaptador de exchange no válido.")
    return validate_config_options(options)


def sanitize_kind(kind, raw):
    if kind in MORE_KINDS:
        from .xadapter import sanitize_order as more
        return more(kind, raw)
    if kind == "binance_futures":
        from .binance_futures import sanitize_order
    elif kind == "kraken_spot":
        from .kraken_spot import sanitize_order
    else:
        from .kraken_futures import sanitize_order
    return sanitize_order(raw)


def kind_keys(kind):
    if kind in MORE_KINDS:
        from .xadapter import config_keys
        return config_keys(kind)
    if kind == "binance_futures":
        from .binance_futures import CONFIG_KEYS
    elif kind == "kraken_spot":
        from .kraken_spot import CONFIG_KEYS
    else:
        from .kraken_futures import CONFIG_KEYS
    return CONFIG_KEYS

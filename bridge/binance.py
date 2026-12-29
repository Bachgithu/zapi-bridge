import hashlib
import hmac
import json
import math
import re
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .rest import loopback, parse_url, strict_json
from .security import Blocked, deny, require_live
from .testnet import guard_env
from .transport import NoRedirect, TransportError

DEFAULT_BASE_URL = "https://testnet.binance.vision"
BINANCE_KEYS = {"adapter", "allowed_symbols", "allowed_sides", "allowed_order_types",
                "max_notional_usdt", "test_mode", "credential_prefix"}
ENDPOINTS = {
    ("POST", "/api/v3/order/test"),
    ("POST", "/api/v3/order"),
    ("GET", "/api/v3/order"),
    ("DELETE", "/api/v3/order"),
}
SYMBOL_RE = re.compile(r"[A-Z0-9]{2,20}")
DECIMAL_RE = re.compile(r"(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,18})?")


def client_order_id(service, revision):
    if not isinstance(service, str) or type(revision) is not int or revision < 1:
        deny("blocked_integrity", "Servicio o revisión no válidos para Binance.")
    digest = hashlib.sha256(json.dumps([service, revision], separators=(",", ":")).encode()).hexdigest()
    return "zapi_" + digest[:30]


def number(value, field):
    if type(value) not in (int, float, str):
        deny("blocked_risk", f"{field}: se requiere un número positivo.")
    if type(value) is float and not math.isfinite(value):
        deny("blocked_risk", f"{field}: número no finito.")
    if type(value) is float:
        text = format(Decimal(str(value)), "f")
    else:
        text = str(value)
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


def validate_binance(c):
    if not isinstance(c, dict):
        deny("blocked_allowlist", "Configuración de Binance no válida.")
    unknown = set(c) - BINANCE_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos de Binance no permitidos: " + ", ".join(sorted(map(str, unknown))))
    symbols = c.get("allowed_symbols")
    if not isinstance(symbols, list) or not symbols or len(symbols) > 50:
        deny("blocked_risk", "Binance requiere una lista allowed_symbols no vacía.")
    for s in symbols:
        if not isinstance(s, str) or not SYMBOL_RE.fullmatch(s):
            deny("blocked_risk", "Símbolo de Binance no válido.")
        if not s.endswith("USDT") or len(s) <= 4:
            deny("blocked_risk", "Solo se permiten pares cotizados en USDT para verificar el límite de importe.")
    if len(set(symbols)) != len(symbols):
        deny("blocked_risk", "allowed_symbols contiene duplicados.")
    for key, default, possible in (
        ("allowed_sides", ["BUY", "SELL"], ("BUY", "SELL")),
        ("allowed_order_types", ["MARKET", "LIMIT"], ("MARKET", "LIMIT")),
    ):
        values = c.get(key, default)
        if (not isinstance(values, list) or not values
                or any(not isinstance(v, str) or v not in possible for v in values)
                or len(set(values)) != len(values)):
            deny("blocked_risk", f"{key} no válido; valores admitidos: {', '.join(possible)}.")
    cap = c.get("max_notional_usdt", 15.0)
    if type(cap) not in (int, float) or not math.isfinite(cap) or cap <= 0:
        deny("blocked_risk", "max_notional_usdt debe ser un número positivo y finito.")
    if type(c.get("test_mode", True)) is not bool:
        deny("blocked_risk", "test_mode debe ser verdadero o falso.")
    prefix = c.get("credential_prefix")
    if prefix is not None and prefix != "":
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", prefix):
            deny("blocked_credentials", "credential_prefix no válido; usa MAYUSCULAS_GUION_BAJO.")
    return c


def sanitize_order(raw):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 200:
        deny("blocked_sanitizer", "Registro de Binance ausente o demasiado largo.")
    try:
        obj = strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        deny("blocked_sanitizer", "La orden de Binance debe ser un objeto JSON válido.")
    if not isinstance(obj, dict):
        deny("blocked_sanitizer", "La orden de Binance debe ser un objeto JSON.")
    allowed = {"symbol", "side", "type", "quoteOrderQty", "quantity", "price", "timeInForce",
               "entry_price", "stop_loss", "risk_pct", "equity_pct", "close_pct"}
    if set(obj) - allowed:
        deny("blocked_risk", "La orden de Binance contiene campos no permitidos.")
    return obj


def validate_order(c, order, service, revision):
    validate_binance(c)
    if not isinstance(order, dict):
        deny("blocked_risk", "Orden de Binance no válida.")
    allowed = {"symbol", "side", "type", "quoteOrderQty", "quantity", "price", "timeInForce"}
    if set(order) - allowed:
        deny("blocked_risk", "La orden de Binance contiene campos no permitidos.")
    symbol, side, kind = order.get("symbol"), order.get("side"), order.get("type")
    if not isinstance(symbol, str) or symbol not in c["allowed_symbols"]:
        deny("blocked_risk", "Símbolo no permitido por la configuración local de Binance.")
    if not isinstance(side, str) or side not in c.get("allowed_sides", ["BUY", "SELL"]):
        deny("blocked_risk", "Lado de la orden no permitido por la configuración local de Binance.")
    if not isinstance(kind, str) or kind not in c.get("allowed_order_types", ["MARKET", "LIMIT"]):
        deny("blocked_risk", "Tipo de orden no permitido por la configuración local de Binance.")

    params = {"symbol": symbol, "side": side, "type": kind}
    if kind == "MARKET":
        if set(order) != {"symbol", "side", "type", "quoteOrderQty"}:
            deny("blocked_risk", "No se puede verificar el importe: una orden MARKET requiere únicamente quoteOrderQty.")
        qty = number(order["quoteOrderQty"], "quoteOrderQty")
        notional = qty
        params["quoteOrderQty"] = decimal_text(qty)
    elif kind == "LIMIT":
        required = {"symbol", "side", "type", "quantity", "price"}
        if not required <= set(order) or set(order) - (required | {"timeInForce"}):
            deny("blocked_risk", "No se puede verificar el importe: una orden LIMIT requiere quantity y price.")
        qty = number(order["quantity"], "quantity")
        price = number(order["price"], "price")
        tif = order.get("timeInForce", "GTC")
        if tif not in ("GTC", "IOC", "FOK"):
            deny("blocked_risk", "timeInForce no válido; usa GTC, IOC o FOK.")
        with localcontext() as ctx:
            ctx.prec = 100
            notional = qty * price
        params.update({"quantity": decimal_text(qty), "price": decimal_text(price), "timeInForce": tif})
    else:
        deny("blocked_risk", "Tipo de orden no admitido.")
    cap = Decimal(str(c.get("max_notional_usdt", 15.0)))
    if notional > cap:
        deny("blocked_risk", f"El importe de la orden ({decimal_text(notional)} USDT) supera el máximo local de {decimal_text(cap)} USDT.")
    params["newClientOrderId"] = client_order_id(service, revision)
    return params, notional


def read_env_file(path):
    """Lee exclusivamente el archivo local .env; nunca usa el entorno del proceso."""
    if path is None:
        deny("blocked_credentials", "Binance requiere el archivo local .env.")
    p = Path(path)
    if p.is_symlink():
        deny("blocked_credentials", "El archivo .env no puede ser un enlace simbólico.")
    if not p.exists():
        return {}
    try:
        lines = p.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        deny("blocked_credentials", "No se pudo leer el archivo local .env.")
    out = {}
    wanted = {"BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_BASE_URL", "BINANCE_PROXY_URL"}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip()
        if k not in wanted and not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}_BINANCE_API_(?:KEY|SECRET)", k):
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


def base_url(env):
    url = env.get("BINANCE_BASE_URL") or DEFAULT_BASE_URL
    p = parse_url(url, allow_local=True)
    if p.query:
        deny("blocked_allowlist", "BINANCE_BASE_URL no puede contener una consulta.")
    host = p.hostname.lower()
    if host.startswith(("fapi.", "dapi.", "eapi.", "papi.")) or any(
            x in p.path.lower() for x in ("/fapi", "/dapi", "/sapi", "/margin", "/futures")):
        deny("blocked_allowlist", "Solo se permite Binance Spot.")
    return url.rstrip("/")


class BinanceAdapter:
    def __init__(self, cfg, service="servicio_binance", env_path=None, env=None, live=False,
                 stop_file=None, ledger=None, clock=time.time):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.service = service
        if service not in cfg["services"] or cfg.get("service_adapters", {}).get(service, {}).get("adapter") != "binance_spot":
            deny("blocked_allowlist", "Servicio Binance no habilitado.")
        self.env_path = env_path
        # env solo controla el interruptor de ejecución; las credenciales vienen de env_path.
        self.env = {} if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.ledger = ledger
        self.clock = clock
        self.memory = {}
        self.message = None
        self.approval_state = None

    def _config(self):
        return validate_binance(self.cfg["service_adapters"][self.service])

    def _guard(self):
        require_live(self.env, self.live, self.stop_file)
        if self.approval_state is None:
            deny("blocked_integrity", "Falta verificar la aprobación de la orden de Binance.")
        from .policy import check_policy
        check_policy(self.cfg, self.service, self.approval_state)

    def _table(self):
        db = self.ledger.db
        db.execute("""CREATE TABLE IF NOT EXISTS binance_orders (
            client_order_id TEXT PRIMARY KEY,
            service TEXT NOT NULL,
            data TEXT NOT NULL)""")
        return db

    def _get(self, cid):
        if not cid:
            return None
        if self.ledger is None:
            return self.memory.get(cid)
        db = self._table()
        row = db.execute("SELECT data FROM binance_orders WHERE client_order_id=? AND service=?",
                         (str(cid), self.service)).fetchone()
        return json.loads(row[0]) if row else None

    def _put(self, data):
        if self.ledger is None:
            self.memory[data["client_order_id"]] = dict(data)
            return
        db = self._table()
        with db:
            db.execute("""INSERT INTO binance_orders(client_order_id,service,data) VALUES(?,?,?)
                ON CONFLICT(client_order_id) DO UPDATE SET data=excluded.data""",
                       (data["client_order_id"], self.service, json.dumps(data, sort_keys=True)))

    def check_account(self):
        """Prueba de conexión de solo lectura (GET /api/v3/account); no requiere aprobación ni modo activo."""
        return check_account(self.env_path, clock=self.clock)

    def _credentials(self):
        from .subaccounts import credential_prefix_for_service
        env = guard_env(self, read_env_file(self.env_path))
        prefix = credential_prefix_for_service(self.cfg, self.service)
        if prefix:
            k_name, s_name = f"{prefix}_BINANCE_API_KEY", f"{prefix}_BINANCE_API_SECRET"
            key, secret = env.get(k_name), env.get(s_name)
        else:
            k_name, s_name = "BINANCE_API_KEY", "BINANCE_API_SECRET"
            key, secret = env.get(k_name), env.get(s_name)
        for v in (key, secret):
            if not v or any(ord(ch) < 33 or ord(ch) > 126 for ch in v):
                deny("blocked_credentials", f"Faltan {k_name} o {s_name} válidos en el archivo local .env.")
        return env, key, secret

    def _request(self, method, path, params):
        self._guard()
        if (method, path) not in ENDPOINTS:
            deny("blocked_allowlist", "Endpoint de Binance no permitido.")
        c = self._config()
        test = c.get("test_mode", True)
        if method == "POST" and path != ("/api/v3/order/test" if test else "/api/v3/order"):
            deny("blocked_risk", "El endpoint no corresponde al modo de Binance configurado.")
        if test and method in ("GET", "DELETE"):
            deny("blocked_risk", "El modo de prueba no consulta ni cancela órdenes reales.")

        env, key, secret = self._credentials()
        base = base_url(env)
        signed = dict(params)
        signed["recvWindow"] = 5000
        signed["timestamp"] = int(self.clock() * 1000)
        query = urlencode(signed)
        signature = hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        query += "&signature=" + signature
        headers = {"X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": "zapi-bridge/0.5.0"}
        url = base + path
        data = None
        if method == "POST":
            data = query.encode("ascii")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            url += "?" + query

        proxy = env.get("BINANCE_PROXY_URL")
        proxies = {}
        if proxy:
            try:
                pp = urlsplit(proxy)
                valid = pp.scheme in ("http", "https") and bool(pp.hostname) and not pp.query and not pp.fragment
                _ = pp.port
            except ValueError:
                valid = False
            if not valid:
                deny("blocked_allowlist", "BINANCE_PROXY_URL no es un proxy HTTP válido.")
            proxies = {"http": proxy, "https": proxy}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), NoRedirect())
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        self._guard()
        status = None
        code = None
        failed = False
        result = None
        try:
            with opener.open(req, timeout=30) as response:
                status = response.status
                raw = response.read(1024 * 1024 + 1)
                if len(raw) > 1024 * 1024:
                    raise ValueError("too large")
                result = strict_json(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            failed = True
            status = e.code if type(e.code) is int else None
            try:
                body = json.loads(e.read(8192).decode("utf-8"))
                if isinstance(body, dict) and type(body.get("code")) is int:
                    code = body["code"]
            except Exception:
                pass
            finally:
                e.close()
        except Exception:
            failed = True
        if failed:
            suffix = f"; código Binance {code}" if code is not None else ""
            raise TransportError(status, "Binance no completó la operación" + suffix) from None
        if status is None or not 200 <= status < 300 or not isinstance(result, dict):
            raise TransportError(status, "Binance devolvió una respuesta no válida.")
        if type(result.get("code")) is int and result["code"] < 0:
            raise TransportError(status, f"Binance rechazó la operación; código Binance {result['code']}.")
        return result

    def _check_ob(self, ob):
        if not isinstance(ob, dict) or ob.get("service") != self.service:
            deny("blocked_integrity", "Operación de Binance incoherente.")

    def _order(self, ob):
        self._check_ob(ob)
        if ob.get("objective") != "crear" or ob.get("action_applied") != "crear":
            deny("blocked_risk", "Binance solo crea órdenes con crear; para cancelar usa eliminar o deshacer.")
        order = sanitize_order(ob.get("record"))
        return validate_order(self._config(), order, self.service, ob.get("revision"))

    def _cancel_target(self, external_id, ob):
        self._check_ob(ob)
        if ob.get("objective") not in ("eliminar", "deshacer"):
            deny("blocked_risk", "Operación de cancelación de Binance no válida.")
        stored = self._get(external_id)
        if stored is None:
            deny("blocked_integrity", "No hay una orden local de Binance que corresponda a esta cancelación.")
        if stored["symbol"] not in self._config()["allowed_symbols"]:
            deny("blocked_risk", "El símbolo de la orden que se desea cancelar ya no está permitido.")
        return stored

    def preflight_order(self, action, external_id, record, ob, state):
        self.approval_state = state
        self.message = None
        self.preflight(action, external_id, record, ob)

    def preflight(self, action, external_id, record, ob):
        self._guard()
        if action == "crear":
            params, _ = self._order(ob)
            if self._get(params["newClientOrderId"]) is not None:
                deny("blocked_replay", "Esta orden de Binance ya fue enviada; no se repite.")
            self._credentials()
            base_url(guard_env(self, read_env_file(self.env_path)))
        elif action == "eliminar":
            stored = self._cancel_target(external_id, ob)
            if not stored["test_mode"] and stored["type"] == "LIMIT":
                self._check_cancel_environment(stored)
                self._credentials()
        else:
            deny("blocked_risk", "Binance no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def _check_cancel_environment(self, stored):
        c = self._config()
        if c.get("test_mode", True) != stored["test_mode"]:
            deny("blocked_risk", "La orden se creó en otro modo de Binance; restaura ese modo para cancelarla.")
        if base_url(guard_env(self, read_env_file(self.env_path))) != stored["base_url"]:
            deny("blocked_risk", "La orden pertenece a otro servidor de Binance; no se cancela.")

    def create(self, record, ob):
        self._guard()
        params, notional = self._order(ob)
        if record != sanitize_order(ob["record"]):
            deny("blocked_integrity", "La orden de Binance no coincide con HEL.")
        cid = params["newClientOrderId"]
        if self._get(cid) is not None:
            deny("blocked_replay", "Esta orden de Binance ya fue enviada; no se repite.")
        env, _, _ = self._credentials()
        test = self._config().get("test_mode", True)
        stored = {
            "client_order_id": cid, "order_id": None, "symbol": params["symbol"],
            "side": params["side"], "type": params["type"], "test_mode": test,
            "base_url": base_url(env), "status": "SENDING", "notional_usdt": decimal_text(notional),
        }
        self._put(stored)
        path = "/api/v3/order/test" if test else "/api/v3/order"
        result = self._request("POST", path, params)
        if test:
            stored["status"] = "TESTED"
            self.message = "Binance validó la orden de prueba; no se colocó ninguna orden."
        else:
            oid = result.get("orderId")
            if (type(oid) is not int or oid < 0 or result.get("symbol") != params["symbol"]
                    or result.get("clientOrderId") != cid):
                raise TransportError(None, "Binance devolvió una orden con identificadores inesperados.")
            stored["order_id"] = oid
            status = result.get("status")
            stored["status"] = status if isinstance(status, str) else "UNKNOWN"
            self.message = f"Orden Binance Spot enviada; estado: {stored['status']}."
        self._put(stored)
        return cid

    def update(self, external_id, record, ob):
        deny("blocked_risk", "Binance no admite actualizar órdenes; cancela la orden y crea una nueva.")

    def restore(self, external_id, record, ob):
        deny("blocked_risk", "Binance no vuelve a crear una orden mediante deshacer; crea una orden nueva.")

    def delete(self, external_id, ob):
        self._guard()
        stored = self._cancel_target(external_id, ob)
        if stored["test_mode"]:
            self.message = "Orden de prueba: solo fue validada; no existe una orden abierta que cancelar."
            return external_id
        if stored["type"] == "MARKET":
            self.message = "Orden de mercado: no se cancela ni se revierte automáticamente. Para operar en sentido contrario se requiere una nueva orden."
            return external_id
        self._check_cancel_environment(stored)
        ident = {"symbol": stored["symbol"]}
        if stored.get("order_id") is not None:
            ident["orderId"] = stored["order_id"]
        else:
            ident["origClientOrderId"] = stored["client_order_id"]
        current = self._request("GET", "/api/v3/order", ident)
        if (current.get("symbol") != stored["symbol"]
                or (stored.get("order_id") is not None and current.get("orderId") != stored["order_id"])):
            raise TransportError(None, "Binance devolvió una orden diferente al consultar su estado.")
        status = current.get("status")
        if status == "FILLED":
            stored["status"] = "FILLED"
            self._put(stored)
            self.message = "La orden ya está completamente ejecutada; no se canceló ni se revirtió."
            return external_id
        if status in ("CANCELED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"):
            stored["status"] = status
            self._put(stored)
            self.message = f"La orden ya estaba cerrada ({status}); no se envió una cancelación."
            return external_id
        if status not in ("NEW", "PARTIALLY_FILLED"):
            raise TransportError(None, "No se pudo verificar si la orden de Binance sigue abierta.")
        result = self._request("DELETE", "/api/v3/order", ident)
        if result.get("status") != "CANCELED" or result.get("symbol") != stored["symbol"]:
            raise TransportError(None, "Binance no confirmó la cancelación.")
        stored["status"] = "CANCELED"
        self._put(stored)
        self.message = ("Se canceló la parte pendiente de la orden parcialmente ejecutada; la parte ejecutada no se revierte."
                        if status == "PARTIALLY_FILLED" else "Orden abierta de Binance cancelada.")
        return external_id

    def preview(self, action, external_id, ob):
        c = self._config()
        env = guard_env(self, read_env_file(self.env_path)) if self.env_path is not None else {}
        base = base_url(env)
        test = c.get("test_mode", True)
        if action == "crear":
            params, notional = self._order(ob)
            path = "/api/v3/order/test" if test else "/api/v3/order"
            return {"adapter": "binance_spot", "url": base + path, "method": "POST",
                    "auth_type": "hmac_sha256", "test_mode": test,
                    "notional_usdt": decimal_text(notional), "payload": params}
        if action == "eliminar":
            stored = self._get(external_id)
            if stored is None:
                deny("blocked_integrity", "No hay una orden local de Binance que corresponda a esta cancelación.")
            self._cancel_target(external_id, ob)
            if stored["test_mode"] or stored["type"] == "MARKET":
                msg = ("Orden de prueba: no existe una orden abierta que cancelar." if stored["test_mode"]
                       else "Orden de mercado: no se cancela ni se revierte automáticamente.")
                return {"adapter": "binance_spot", "url": None, "method": None,
                        "auth_type": "hmac_sha256", "test_mode": test, "message": msg, "payload": None}
            if test != stored["test_mode"] or base != stored["base_url"]:
                deny("blocked_risk", "La orden pertenece a otro modo o servidor de Binance.")
            payload = {"symbol": stored["symbol"]}
            if stored.get("order_id") is not None:
                payload["orderId"] = stored["order_id"]
            else:
                payload["origClientOrderId"] = stored["client_order_id"]
            return {"adapter": "binance_spot", "url": base + "/api/v3/order", "method": "DELETE",
                    "auth_type": "hmac_sha256", "test_mode": test, "payload": payload,
                    "message": "Antes de cancelar se consultará el estado de la orden."}
        deny("blocked_risk", "Binance no admite actualizar órdenes; cancela la orden y crea una nueva.")


ACCOUNT_PATH = "/api/v3/account"
RESTRICTIONS_PATH = "/sapi/v1/account/apiRestrictions"
# El aviso depende solo de enableWithdrawals de la propia clave API (/sapi/v1/account/apiRestrictions).
# canWithdraw de GET /api/v3/account indica si la cuenta puede retirar, no el permiso de la clave.
WITHDRAW_WARNING = ("La clave API de Binance tiene permiso de retiro (enableWithdrawals = true). "
                    "Por seguridad, desactiva los retiros en esa clave API desde Binance.")
WITHDRAW_WARNING_EN = ("The Binance API key has withdrawal permission (enableWithdrawals = true). "
                       "For safety, disable withdrawals on that API key in Binance.")
BALANCE_RE = re.compile(r"[0-9]{1,30}(?:\.[0-9]{1,30})?")


def _scrub(text, secrets):
    text = str(text)
    for s in secrets:
        if s:
            text = text.replace(s, "[oculto]")
    return text[:200]


def _account_error(status, code, msg, secrets):
    parts = []
    if status is not None:
        parts.append(f"HTTP {status}")
    if code is not None:
        parts.append(f"código Binance {code}")
    detail = "; ".join(parts)
    if code == -2014:
        reason = "La clave API de Binance no tiene un formato válido."
    elif code == -2015:
        reason = ("Binance rechazó la clave API: revisa que la clave sea correcta, que la IP esté permitida "
                  "y que la clave tenga permiso de lectura.")
    elif code == -1022:
        reason = "La firma no es válida: revisa BINANCE_API_SECRET."
    elif code == -1021:
        reason = "La hora del computador está desfasada respecto a Binance; sincroniza el reloj."
    elif code == -1003 or status in (418, 429):
        reason = "Binance limitó temporalmente las solicitudes; espera unos minutos."
    elif status in (401, 403):
        reason = "Binance no autorizó la consulta: revisa la clave API, sus permisos y la restricción de IP."
    elif status is None:
        reason = "No se pudo conectar con el servidor de Binance; revisa BINANCE_BASE_URL, el proxy y la conexión."
    else:
        reason = "Binance no completó la consulta de la cuenta."
    if detail:
        reason += f" ({detail})"
    if isinstance(msg, str) and msg.strip():
        reason += ": " + _scrub(msg.strip(), secrets)
    return reason


def _proxy_map(env):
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


def _balance_number(value):
    if isinstance(value, str) and BALANCE_RE.fullmatch(value):
        try:
            return Decimal(value)
        except InvalidOperation:
            return None
    return None


def _api_key_restrictions(base, key, secret, proxies, clock, timeout):
    """Mejor esfuerzo: GET /sapi/v1/account/apiRestrictions firmado. Nunca lanza errores.

    Devuelve (api_key_can_withdraw, api_key_can_spot_trade, signature); None si no está disponible.
    """
    signature = ""
    try:
        signed = {"recvWindow": 5000, "timestamp": int(clock() * 1000)}
        query = urlencode(signed)
        signature = hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
        url = base + RESTRICTIONS_PATH + "?" + query + "&signature=" + signature
        headers = {"X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": "zapi-bridge/0.5.0"}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), NoRedirect())
        req = urllib.request.Request(url, headers=headers, method="GET")
        with opener.open(req, timeout=timeout) as response:
            status = response.status
            raw = response.read(1024 * 1024 + 1)
        if status is None or not 200 <= status < 300 or len(raw) > 1024 * 1024:
            return None, None, signature
        data = strict_json(raw.decode("utf-8"))
    except Exception:
        return None, None, signature
    if not isinstance(data, dict) or type(data.get("enableWithdrawals")) is not bool:
        return None, None, signature
    spot = data.get("enableSpotAndMarginTrading")
    return data["enableWithdrawals"], (spot if type(spot) is bool else None), signature


def check_account(env_path, clock=time.time, timeout=20):
    """Consulta de solo lectura GET /api/v3/account y, si está disponible, GET /sapi/v1/account/apiRestrictions.

    Nunca crea, modifica ni cancela órdenes.

    Devuelve un resumen saneado: jamás incluye la clave, el secreto ni la firma.
    """
    out = {"ok": False, "base_url": None}
    secrets = []
    try:
        env = read_env_file(env_path)
        key, secret = env.get("BINANCE_API_KEY"), env.get("BINANCE_API_SECRET")
        secrets = [v for v in (key, secret, env.get("BINANCE_PROXY_URL")) if v]
        if env.get("BINANCE_PROXY_URL"):
            try:
                pw = urlsplit(env["BINANCE_PROXY_URL"]).password
                if pw:
                    secrets.append(pw)
            except ValueError:
                pass
        for v in (key, secret):
            if not v or any(ord(ch) < 33 or ord(ch) > 126 for ch in v):
                out["error"] = "Faltan BINANCE_API_KEY o BINANCE_API_SECRET válidos en el archivo local .env."
                return out
        base = base_url(env)
        out["base_url"] = base
        proxies = _proxy_map(env)
    except Blocked as e:
        out["error"] = _scrub(e.reason, secrets)
        return out

    signed = {"recvWindow": 5000, "timestamp": int(clock() * 1000)}
    query = urlencode(signed)
    signature = hmac.new(secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
    url = base + ACCOUNT_PATH + "?" + query + "&signature=" + signature
    headers = {"X-MBX-APIKEY": key, "Accept": "application/json", "User-Agent": "zapi-bridge/0.5.0"}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), NoRedirect())
    req = urllib.request.Request(url, headers=headers, method="GET")
    status = None
    result = None
    code = None
    msg = None
    failed = False
    try:
        with opener.open(req, timeout=timeout) as response:
            status = response.status
            raw = response.read(4 * 1024 * 1024 + 1)
            if len(raw) > 4 * 1024 * 1024:
                raise ValueError("too large")
            result = strict_json(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        failed = True
        status = e.code if type(e.code) is int else None
        try:
            body = json.loads(e.read(8192).decode("utf-8"))
            if isinstance(body, dict):
                if type(body.get("code")) is int:
                    code = body["code"]
                if isinstance(body.get("msg"), str):
                    msg = body["msg"]
        except Exception:
            pass
        finally:
            e.close()
    except Exception:
        failed = True
    if failed:
        out["error"] = _account_error(status, code, msg, secrets)
        if status is not None:
            out["http_status"] = status
        if code is not None:
            out["binance_code"] = code
        return out
    if status is None or not 200 <= status < 300 or not isinstance(result, dict):
        out["error"] = _account_error(status, None, None, secrets)
        return out
    if type(result.get("code")) is int and result["code"] < 0:
        out["error"] = _account_error(status, result["code"], result.get("msg"), secrets)
        out["binance_code"] = result["code"]
        return out
    balances = result.get("balances")
    if not isinstance(balances, list):
        out["error"] = "Binance devolvió una respuesta de cuenta no válida."
        return out
    nonzero = []
    checked = 0
    for b in balances:
        if not isinstance(b, dict) or not isinstance(b.get("asset"), str):
            continue
        checked += 1
        free = b.get("free") if isinstance(b.get("free"), str) else "0"
        locked = b.get("locked") if isinstance(b.get("locked"), str) else "0"
        f, l = _balance_number(free), _balance_number(locked)
        if (f is not None and f > 0) or (l is not None and l > 0):
            total = (f or Decimal(0)) + (l or Decimal(0))
            nonzero.append((total, {"asset": _scrub(b["asset"][:20], secrets), "free": free, "locked": locked}))
    nonzero.sort(key=lambda x: x[0], reverse=True)
    account_type = result.get("accountType")
    # canWithdraw de /api/v3/account: estado de la cuenta, solo informativo.
    account_can_withdraw = result.get("canWithdraw") is True
    key_withdraw, key_spot, restrictions_signature = _api_key_restrictions(
        base, key, secret, proxies, clock, timeout)
    out.update({
        "ok": True,
        "account_type": _scrub(account_type[:20], secrets) if isinstance(account_type, str) else None,
        "can_trade": result.get("canTrade") is True,
        "can_withdraw": account_can_withdraw,
        "account_can_withdraw": account_can_withdraw,
        "api_key_can_withdraw": key_withdraw,
        "api_key_can_spot_trade": key_spot,
        "api_key_restrictions_available": key_withdraw is not None,
        "nonzero_balances": [item for _, item in nonzero[:20]],
        "nonzero_total": len(nonzero),
        "total_assets_checked": checked,
    })
    if key_withdraw is True:
        out["warning"] = WITHDRAW_WARNING
        out["warning_en"] = WITHDRAW_WARNING_EN
    text = json.dumps(out, ensure_ascii=False)
    signatures = [sig for sig in (signature, restrictions_signature) if sig]
    if any(s and s in text for s in secrets) or any(sig in text for sig in signatures):
        return {"ok": False, "base_url": base, "error": "La respuesta contenía datos sensibles y fue descartada."}
    return out

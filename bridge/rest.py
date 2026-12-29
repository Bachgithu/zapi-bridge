import base64
import copy
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import unicodedata
from pathlib import Path
from urllib.parse import quote, urlsplit

from .security import Blocked, deny, require_live
from .transport import TransportError

FIELDS = ("record", "objective", "revision", "service", "request_id", "proposed_by", "confirmed_by")
PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
METHODS = ("POST", "PUT", "PATCH", "DELETE")
REST_KEYS = {
    "adapter", "endpoint_url", "create_url", "update_url", "delete_url",
    "create_method", "update_method", "delete_method", "auth_type", "auth_header_name",
    "secret_env_var", "static_headers", "payload_template", "send_raw_record_json",
    "id_json_path", "allow_local",
}
RESERVED_ENVS = {
    "BRIDGE_ENABLED", "TELEGRAM_BOT_TOKEN", "ZAPI_TELEGRAM_BOT_TOKEN", "ZAPI_DEMO_TELEGRAM_BOT_TOKEN",
    "HIFAS_BRIDGE_AGENT_KEY", "HIFAS_BRIDGE_AGENT_KEY_FILE", "HIFAS_BRIDGE_READER_TOKEN", "HIFAS_BRIDGE_CONFIRM_TOKEN",
    "HIFAS_BRIDGE_GITHUB_TOKEN", "HIFAS_BRIDGE_GOOGLE_ACCESS_TOKEN", "ZAPI_WEBHOOK_SECRET",
    "BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_BASE_URL", "BINANCE_PROXY_URL",
    "BINANCE_SUB_API_KEY", "BINANCE_SUB_API_SECRET",
}
FORBIDDEN_HEADERS = {
    "host", "content-length", "content-type", "transfer-encoding", "connection", "cookie",
    "proxy-authorization", "proxy-connection", "authorization", "upgrade", "te", "trailer",
    "x-http-method-override", "x-http-method", "x-method-override", "idempotency-key",
}
HEADER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,99}")


def strict_json(raw):
    def pairs(items):
        out = {}
        for k, v in items:
            if k in out:
                raise ValueError("duplicate")
            out[k] = v
        return out

    def constant(_):
        raise ValueError("constant")

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def rest_env_name(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,80}", name):
        deny("blocked_credentials", "Nombre de variable de credencial REST no válido.")
    if (name in RESERVED_ENVS or name.startswith(("BINANCE_", "HIFAS_", "TELEGRAM_"))
            or re.search(r"(?:^|_)(?:BYBIT|KUCOIN|KUCOIN_FUTURES|COINBASE)_API_", name)
            or name.endswith("_TELEGRAM_BOT_TOKEN")):
        deny("blocked_credentials", "La API REST debe usar una credencial dedicada, distinta de las de otros servicios.")
    return name


def parse_url(url, allow_local=False):
    if not isinstance(url, str) or not url or len(url) > 2048:
        deny("blocked_allowlist", "URL no válida.")
    if any(ord(c) <= 32 or ord(c) >= 127 for c in url) or "\\" in url or "#" in url:
        deny("blocked_allowlist", "La URL contiene caracteres no permitidos.")
    try:
        p = urlsplit(url)
        port = p.port
        host = p.hostname
    except ValueError:
        deny("blocked_allowlist", "URL no válida.")
    if not host or p.username is not None or p.password is not None or "@" in p.netloc:
        deny("blocked_allowlist", "La URL no puede contener credenciales y debe indicar un servidor.")
    if port is not None and not 1 <= port <= 65535:
        deny("blocked_allowlist", "Puerto no válido.")
    if allow_local and loopback(host) and p.scheme in ("http", "https"):
        return p
    if p.scheme != "https":
        deny("blocked_allowlist", "Se requiere HTTPS; HTTP solo se permite en loopback local habilitado explícitamente.")
    from .webhook import BLOCKED_SUFFIXES, public_ip
    h = host.lower()
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        ip = None
    if ip is not None:
        if not public_ip(str(ip)):
            deny("blocked_allowlist", "No se permiten direcciones privadas o locales.")
    elif (h == "localhost" or h.endswith(BLOCKED_SUFFIXES) or "." not in h or h.endswith(".")
          or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", h)):
        deny("blocked_allowlist", "Servidor no permitido.")
    return p


def is_binance_host(host):
    h = (host or "").lower().rstrip(".")
    return any(h == d or h.endswith("." + d) for d in (
        "binance.com", "binance.vision", "binance.us", "binance.me", "binance.info"))


def sanitize_generic(service, raw):
    if not isinstance(raw, str) or not raw.strip() or len(raw) > 200:
        deny("blocked_sanitizer", "Registro ausente o demasiado largo.")
    from .security import TELEGRAM_TOKEN_RE
    secret_re = re.compile(
        r"(?:hbr_[A-Za-z0-9_-]{8,}|hct_[A-Za-z0-9_-]{8,}|msl_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|"
        r"github_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9_-]{16,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----)")

    def check(v, depth=0):
        if depth > 10:
            deny("blocked_sanitizer", "El registro tiene demasiados niveles.")
        if isinstance(v, str):
            for ch in v:
                if unicodedata.category(ch).startswith("C") or unicodedata.category(ch) in ("Zl", "Zp"):
                    deny("blocked_sanitizer", "El registro contiene caracteres de control o invisibles.")
            if secret_re.search(v) or TELEGRAM_TOKEN_RE.search(v):
                deny("blocked_sanitizer", "El contenido contiene un secreto.")
        elif isinstance(v, dict):
            for k, item in v.items():
                check(k, depth + 1)
                check(item, depth + 1)
        elif isinstance(v, list):
            for item in v:
                check(item, depth + 1)
        elif isinstance(v, float):
            import math
            if not math.isfinite(v):
                deny("blocked_sanitizer", "Número no válido en el registro.")

    check(raw)
    try:
        value = strict_json(raw)
    except (ValueError, TypeError, RecursionError):
        # Rechazar JSON ambiguo o no finito en lugar de tratarlo como texto.
        if raw.lstrip().startswith(("{", "[")):
            deny("blocked_sanitizer", "El registro JSON no es válido o contiene campos duplicados.")
        return raw
    check(value)
    return value


def _template_parts(template):
    """Divide la plantilla e indica si cada marcador está dentro de una cadena JSON."""
    parts = []
    i = 0
    in_string = False
    escaped = False
    start = 0
    while i < len(template):
        m = PLACEHOLDER.match(template, i)
        if m:
            name = m.group(1)
            if name not in FIELDS:
                deny("blocked_allowlist", f"Marcador de plantilla no permitido: {name}.")
            if escaped:
                deny("blocked_allowlist", "Marcador de plantilla con escape no válido.")
            parts.append((False, template[start:i], False))
            parts.append((True, name, in_string))
            i = m.end()
            start = i
            continue
        if template.startswith("{{", i) or template.startswith("}}", i):
            deny("blocked_allowlist", "Marcador de plantilla no válido.")
        c = template[i]
        if in_string:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        i += 1
    parts.append((False, template[start:], False))
    return parts


def context(ob):
    raw = ob.get("record")
    if ob.get("present") is False:
        record = None
    else:
        try:
            record = strict_json(raw)
        except (ValueError, TypeError):
            record = raw
    return {
        "record": record,
        "objective": ob.get("objective"),
        "revision": ob.get("revision"),
        "service": ob.get("service"),
        "request_id": ob.get("request_id"),
        "proposed_by": ob.get("proposed_by"),
        "confirmed_by": ob.get("confirmed_by"),
    }


def render_template(template, ob):
    ctx = context(ob)
    out = []
    for marker, value, quoted in _template_parts(template):
        if not marker:
            out.append(value)
            continue
        v = ctx[value]
        if quoted:
            if value == "record" and ob.get("present") is not False:
                text = ob.get("record", "")
            else:
                text = "" if v is None else (v if isinstance(v, str) else dumps(v))
            out.append(json.dumps(text, ensure_ascii=False)[1:-1])
        else:
            out.append(dumps(v))
    try:
        return strict_json("".join(out))
    except (ValueError, TypeError, RecursionError):
        deny("blocked_allowlist", "La plantilla no produce un JSON válido.")


def validate_rest(c):
    if not isinstance(c, dict):
        deny("blocked_allowlist", "Configuración REST no válida.")
    unknown = set(c) - REST_KEYS
    if unknown:
        deny("blocked_allowlist", "Campos REST no permitidos: " + ", ".join(sorted(map(str, unknown))))
    local = c.get("allow_local", False)
    if type(local) is not bool:
        deny("blocked_allowlist", "allow_local debe ser verdadero o falso.")
    for action in ("create", "update", "delete"):
        url = c.get(action + "_url") or c.get("endpoint_url")
        if not url:
            deny("blocked_allowlist", f"Falta la URL REST para {action}.")
        method = c.get(action + "_method", {"create": "POST", "update": "PUT", "delete": "DELETE"}[action])
        if method not in METHODS:
            deny("blocked_allowlist", f"Método HTTP no permitido para {action}.")
    for key in ("endpoint_url", "create_url", "update_url", "delete_url"):
        if key not in c or c[key] in (None, ""):
            continue
        url = c[key]
        if not isinstance(url, str):
            deny("blocked_allowlist", f"{key} debe ser una URL.")
        if "{{external_id}}" in url:
            if key == "create_url":
                deny("blocked_allowlist", "La URL de creación no puede usar {{external_id}}.")
            prefix = url.split("{{external_id}}", 1)[0]
            # El marcador solo puede aparecer después del servidor.
            if not re.match(r"^https?://[^/?#]+[/?]", prefix):
                deny("blocked_allowlist", "{{external_id}} solo se permite en la ruta o la consulta.")
        sample = url.replace("{{external_id}}", "example")
        if "{{" in sample or "}}" in sample:
            deny("blocked_allowlist", "Marcador de URL no permitido.")
        p = parse_url(sample, local)
        if is_binance_host(p.hostname):
            deny("blocked_allowlist", "Usa el adaptador Binance Spot para Binance; REST genérico no puede omitir sus límites.")

    auth = c.get("auth_type", "bearer")
    if auth not in ("bearer", "api_key_header", "basic", "none"):
        deny("blocked_allowlist", "Tipo de autenticación REST no válido.")
    rest_env_name(c.get("secret_env_var", "REST_API_SECRET"))
    header = c.get("auth_header_name", "X-API-Key")
    if not isinstance(header, str) or not HEADER_RE.fullmatch(header):
        deny("blocked_allowlist", "Nombre de encabezado de autenticación no válido.")
    if header.lower() in (FORBIDDEN_HEADERS - {"authorization"}):
        deny("blocked_allowlist", "Encabezado de autenticación no permitido.")

    headers = c.get("static_headers", {})
    if not isinstance(headers, dict) or len(headers) > 20:
        deny("blocked_allowlist", "static_headers debe ser un objeto con hasta 20 encabezados.")
    seen = set()
    for k, v in headers.items():
        if not isinstance(k, str) or not HEADER_RE.fullmatch(k):
            deny("blocked_allowlist", "Encabezado estático no válido.")
        low = k.lower()
        if low in seen:
            deny("blocked_allowlist", "Encabezado estático duplicado.")
        seen.add(low)
        if (low in FORBIDDEN_HEADERS or re.search(r"auth|token|secret|password|api-?key|cookie|credential", low)
                or (auth != "none" and low == (header.lower() if auth == "api_key_header" else "authorization"))):
            deny("blocked_credentials", "Los encabezados estáticos no pueden contener credenciales ni controlar el transporte.")
        if not isinstance(v, str) or len(v) > 1024 or any(ord(ch) < 32 or ord(ch) > 126 for ch in v):
            deny("blocked_allowlist", "Valor de encabezado estático no válido.")

    raw = c.get("send_raw_record_json", False)
    if type(raw) is not bool:
        deny("blocked_allowlist", "send_raw_record_json debe ser verdadero o falso.")
    template = c.get("payload_template")
    if template not in (None, ""):
        if not isinstance(template, str) or len(template) > 10000:
            deny("blocked_allowlist", "payload_template debe ser una cadena JSON.")
        if raw:
            deny("blocked_allowlist", "Usa payload_template o send_raw_record_json, no ambos.")
        render_template(template, {
            "record": "{}", "present": True, "objective": "crear", "revision": 1,
            "service": "servicio_rest", "request_id": "ejemplo", "proposed_by": None, "confirmed_by": None})
    path = c.get("id_json_path")
    if path not in (None, ""):
        if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", path):
            deny("blocked_allowlist", "id_json_path debe ser una ruta separada por puntos.")
    return c


class PinnedConnection(http.client.HTTPConnection):
    def __init__(self, host, port, ip, secure):
        super().__init__(host, port=port, timeout=30)
        self.ip = ip
        self.secure = secure

    def connect(self):
        sock = socket.create_connection((self.ip, self.port), self.timeout)
        try:
            if self.secure:
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
            self.sock = sock
        except Exception:
            sock.close()
            raise


class RestTransport:
    def request(self, method, url, headers=None, body=None, allow_local=False):
        p = parse_url(url, allow_local)
        secure = p.scheme == "https"
        port = p.port or (443 if secure else 80)
        local = allow_local and loopback(p.hostname)
        try:
            infos = socket.getaddrinfo(p.hostname, port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError):
            raise TransportError(None, "No se pudo resolver el servidor REST.") from None
        from .webhook import public_ip
        addresses = []
        for info in infos:
            addr = info[4][0]
            if local:
                if not loopback(addr):
                    deny("blocked_allowlist", "El servidor local no resuelve a loopback.")
            elif not public_ip(addr):
                deny("blocked_allowlist", "La API REST resuelve a una dirección privada, local o reservada.")
            if addr not in addresses:
                addresses.append(addr)
        if not addresses:
            raise TransportError(None, "No se pudo resolver el servidor REST.")
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        conn = PinnedConnection(p.hostname, port, addresses[0], secure)
        try:
            data = None if body is None else dumps(body).encode("utf-8")
            h = {"Accept": "application/json", "User-Agent": "zapi-bridge/0.5.0", **(headers or {})}
            if data is not None:
                h["Content-Type"] = "application/json"
            conn.request(method, path, body=data, headers=h)
            response = conn.getresponse()
            status = response.status
            raw = response.read(1024 * 1024 + 1)
        except Exception:
            raise TransportError(None, "Error de comunicación con la API REST.") from None
        finally:
            conn.close()
        if not 200 <= status < 300:
            raise TransportError(status, "La API REST no aceptó la operación.")
        if len(raw) > 1024 * 1024:
            raise TransportError(status, "La respuesta de la API REST es demasiado grande.")
        if not raw.strip():
            return {}
        try:
            return strict_json(raw.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            return _Unparsed()


class _Unparsed:
    pass


def extract_id(data, path):
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    if type(cur) is int:
        cur = str(cur)
    if not isinstance(cur, str) or not cur or len(cur) > 200 or cur in (".", ".."):
        return None
    if any(unicodedata.category(ch).startswith("C") for ch in cur):
        return None
    return cur


def stable_id(cfg, ob):
    raw = "|".join(str(x) for x in (cfg.get("tool_id"), ob["service"], ob["revision"], ob["request_id"]))
    return "rest_" + hashlib.sha256(raw.encode()).hexdigest()[:24]


def build_request(cfg, service, action, external_id, ob):
    c = validate_rest(cfg["service_adapters"][service])
    if not isinstance(ob, dict) or ob.get("service") != service:
        deny("blocked_integrity", "Operación REST incoherente.")
    url = c.get(action + "_url") or c.get("endpoint_url")
    method = c.get(action + "_method", {"create": "POST", "update": "PUT", "delete": "DELETE"}[action])
    if action in ("update", "delete"):
        if "{{external_id}}" in url:
            if external_id is None or str(external_id) == "":
                deny("blocked_integrity", "Falta el identificador externo para esta operación REST.")
            eid = str(external_id)
            if eid in (".", ".."):
                deny("blocked_integrity", "Identificador externo no válido.")
            url = url.replace("{{external_id}}", quote(eid, safe=""))
    parse_url(url, c.get("allow_local", False))
    template = c.get("payload_template")
    if template not in (None, ""):
        payload = render_template(template, ob)
    elif c.get("send_raw_record_json", False):
        if action == "delete":
            payload = None
        else:
            try:
                payload = strict_json(ob["record"])
            except (ValueError, TypeError, KeyError):
                deny("blocked_sanitizer", "send_raw_record_json requiere un registro JSON válido.")
    else:
        payload = context(ob)
        if action in ("update", "delete"):
            payload["external_id"] = external_id
    return {
        "adapter": "rest_api",
        "url": url,
        "method": method,
        "auth_type": c.get("auth_type", "bearer"),
        "payload": payload,
        "headers": dict(c.get("static_headers", {})),
    }


class RestAdapter:
    def __init__(self, cfg, service="servicio_rest", env=None, live=False, stop_file=None, transport=None):
        from .security import validate_config
        self.cfg = validate_config(cfg)
        self.service = service
        if service not in cfg["services"] or cfg.get("service_adapters", {}).get(service, {}).get("adapter") != "rest_api":
            deny("blocked_allowlist", "Servicio REST no habilitado.")
        self.env = os.environ if env is None else env
        self.live = live
        self.stop_file = stop_file
        self.transport = RestTransport() if transport is None else transport
        self._pinned = copy.deepcopy(cfg["service_adapters"][service])
        self.message = None

    def _prepare(self, action, external_id, ob, dry=False):
        c = self.cfg["service_adapters"][self.service]
        if c != self._pinned:
            deny("blocked_allowlist", "La configuración REST cambió durante la ejecución.")
        req = build_request(self.cfg, self.service, action, external_id, ob)
        if dry:
            return req, {}
        auth = req["auth_type"]
        headers = dict(req["headers"])
        if auth != "none":
            secret = self.env.get(c.get("secret_env_var", "REST_API_SECRET"))
            if not secret:
                deny("blocked_credentials", "Falta la credencial local de la API REST.")
            if not isinstance(secret, str) or any(ord(ch) < 32 or ord(ch) > 126 for ch in secret):
                deny("blocked_credentials", "La credencial REST tiene un formato no válido.")
            if auth == "bearer":
                headers["Authorization"] = "Bearer " + secret
            elif auth == "api_key_header":
                headers[c.get("auth_header_name", "X-API-Key")] = secret
            elif auth == "basic":
                if ":" not in secret or not secret.split(":", 1)[0]:
                    deny("blocked_credentials", "La autenticación Basic requiere usuario:contraseña.")
                headers["Authorization"] = "Basic " + base64.b64encode(secret.encode()).decode()
            encoded = base64.b64encode(secret.encode()).decode()
            outgoing = req["url"] + dumps(req["payload"]) + dumps(req["headers"])
            if secret in outgoing or (auth == "basic" and encoded in outgoing):
                deny("blocked_sanitizer", "El contenido contiene una credencial.")
        idem = hashlib.sha256(
            f'{self.cfg["tool_id"]}:{self.service}:{ob["revision"]}:{ob["request_id"]}'.encode()).hexdigest()
        headers["Idempotency-Key"] = idem
        return req, headers

    def preflight_order(self, action, external_id, record, ob, state):
        require_live(self.env, self.live, self.stop_file)
        from .policy import check_policy
        check_policy(self.cfg, self.service, state)
        self._prepare(_name(action), external_id, ob)

    def _send(self, action, external_id, ob):
        require_live(self.env, self.live, self.stop_file)
        req, headers = self._prepare(action, external_id, ob)
        c = self.cfg["service_adapters"][self.service]
        require_live(self.env, self.live, self.stop_file)
        try:
            data = self.transport.request(req["method"], req["url"], headers=headers,
                                          body=req["payload"], allow_local=c.get("allow_local", False))
        except TransportError as e:
            raise TransportError(e.status, "Error de comunicación con la API REST.") from None
        except Blocked:
            raise
        except Exception:
            raise TransportError(None, "Error de comunicación con la API REST.") from None
        if action == "delete":
            return external_id
        path = c.get("id_json_path")
        if path:
            found = extract_id(data, path)
            if found is None:
                if action == "update":
                    return external_id
                raise TransportError(None, "La API REST respondió, pero no devolvió el identificador configurado.")
            secret = self.env.get(c.get("secret_env_var", "REST_API_SECRET")) if c.get("auth_type", "bearer") != "none" else None
            if secret and secret in found:
                raise TransportError(None, "La API REST devolvió un identificador no seguro.")
            return found
        if action == "update":
            return external_id
        return extract_id(data, "id") or stable_id(self.cfg, ob)

    def create(self, record, ob):
        return self._send("create", None, ob)

    def update(self, external_id, record, ob):
        return self._send("update", external_id, ob)

    def delete(self, external_id, ob):
        return self._send("delete", external_id, ob)

    def restore(self, external_id, record, ob):
        return self._send("create", None, ob)


def _name(action):
    return {"crear": "create", "actualizar": "update", "eliminar": "delete"}.get(action, action)

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
from urllib.parse import urlsplit

from .security import deny, require_live, sanitize_record, validate_config
from .transport import TransportError

HEADERS = ("X-ZAPI-Secret", "Authorization", "X-API-Key", "X-Webhook-Secret")
BLOCKED_SUFFIXES = (".localhost", ".local", ".localdomain", ".internal", ".intranet",
                    ".lan", ".home", ".corp", ".home.arpa", ".onion")
TRANSITION_NETS = tuple(ipaddress.ip_network(n) for n in (
    "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32", "::/96", "100.64.0.0/10",
    "192.0.0.0/24", "198.18.0.0/15",
))

def public_ip(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.scope_id:
            return False
    if any(ip.version == n.version and ip in n for n in TRANSITION_NETS):
        return False
    return bool(ip.is_global and not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified))

def parse_webhook_url(url):
    if not isinstance(url, str) or not url or len(url) > 2048:
        deny("blocked_allowlist", "URL de webhook no válida.")
    if any(ord(c) <= 32 or ord(c) >= 127 for c in url) or "\\" in url or "#" in url:
        deny("blocked_allowlist", "La URL de webhook contiene caracteres no permitidos.")
    try:
        p = urlsplit(url)
        port = p.port
        host = p.hostname
    except ValueError:
        deny("blocked_allowlist", "URL de webhook no válida.")
    if p.scheme != "https" or not url.startswith("https://"):
        deny("blocked_allowlist", "El webhook solo admite HTTPS.")
    if not host or p.username is not None or p.password is not None or "@" in p.netloc:
        deny("blocked_allowlist", "La URL de webhook no puede contener credenciales.")
    if port not in (None, 443):
        deny("blocked_allowlist", "El webhook solo admite el puerto HTTPS 443.")
    host = host.lower()
    if host.endswith(".") or "%" in host:
        deny("blocked_allowlist", "Nombre de servidor de webhook no permitido.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not public_ip(str(literal)):
            deny("blocked_allowlist", "El webhook no puede apuntar a direcciones privadas o locales.")
    else:
        if (host == "localhost" or host.endswith(BLOCKED_SUFFIXES) or "." not in host
                or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host)):
            deny("blocked_allowlist", "El webhook debe apuntar a un servidor público.")
        labels = host.split(".")
        if any(not x or len(x) > 63 or x.startswith("-") or x.endswith("-") for x in labels):
            deny("blocked_allowlist", "Nombre de servidor de webhook no válido.")
        # Rechazar formas numéricas alternativas de direcciones IP.
        if re.fullmatch(r"(?:0x[0-9a-f]*|[0-9]+)", labels[-1]):
            deny("blocked_allowlist", "Dirección IP de webhook no válida.")
    return p

def validate_webhook_config(cfg):
    url = cfg.get("webhook_url")
    allowed = cfg.get("webhook_allowed_urls")
    parse_webhook_url(url)
    if not isinstance(allowed, list) or not allowed or len(allowed) > 10:
        deny("blocked_allowlist", "Falta la lista local de URLs permitidas para el webhook.")
    for item in allowed:
        parse_webhook_url(item)
    if url not in allowed:
        deny("blocked_allowlist", "La URL del webhook no está en la lista local de permitidos.")
    if cfg.get("webhook_header", "X-ZAPI-Secret") not in HEADERS:
        deny("blocked_allowlist", "Encabezado de webhook no permitido.")
    if cfg.get("webhook_require_secret", False) not in (True, False) or type(cfg.get("webhook_require_secret", False)) is not bool:
        deny("blocked_allowlist", "Opción de secreto de webhook no válida.")

def resolve_public(host, resolver=None):
    resolver = socket.getaddrinfo if resolver is None else resolver
    try:
        infos = resolver(host, 443, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise TransportError(None, "No se pudo resolver el servidor del webhook.") from None
    addresses = []
    for info in infos:
        addr = info[4][0]
        if not public_ip(addr):
            deny("blocked_allowlist", "El webhook resuelve a una dirección privada, local o reservada.")
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise TransportError(None, "No se pudo resolver el servidor del webhook.")
    return addresses

class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, ip, timeout=30):
        self._tls = ssl.create_default_context()
        super().__init__(host, port=443, timeout=timeout, context=self._tls)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, 443), self.timeout)
        try:
            peer = sock.getpeername()[0]
            if ipaddress.ip_address(peer) != ipaddress.ip_address(self._ip) or not public_ip(peer):
                raise OSError("Destino inesperado")
            self.sock = self._tls.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise

class WebhookTransport:
    """Conecta solo a la IP pública verificada; no usa proxies ni sigue redirecciones."""
    def __init__(self, resolver=None):
        self.resolver = resolver

    def request(self, method, url, headers=None, body=None):
        p = parse_webhook_url(url)
        if method != "POST":
            deny("blocked_allowlist", "Método de webhook no permitido.")
        addresses = resolve_public(p.hostname, self.resolver)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        conn = PinnedHTTPSConnection(p.hostname, addresses[0])
        status = None
        failed = False
        try:
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            conn.request("POST", path, body=data, headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "zapi-bridge/0.2.0",
                **(headers or {}),
            })
            response = conn.getresponse()
            status = response.status
            response.read(65536)
        except Exception:
            failed = True
        finally:
            conn.close()
        if failed:
            raise TransportError(None, "Error de comunicación con el webhook.") from None
        if status is None or not 200 <= status < 300:
            raise TransportError(status, "El webhook no aceptó la operación.") from None
        return {"status": status}

def stable_record_id(cfg, ob):
    raw = "|".join(str(x) for x in (
        cfg.get("organization_id", ""), cfg["place_id"], cfg["tool_id"],
        cfg["definition_hash"], ob["service"], ob["revision"], ob["request_id"]))
    return "rec_" + hashlib.sha256(raw.encode()).hexdigest()[:24]

class WebhookAdapter:
    service = "servicio_webhook"

    def __init__(self, cfg, transport=None, env=None, live=False, stop_file=None):
        self.cfg = validate_config(cfg)
        if self.service not in cfg["services"]:
            deny("blocked_allowlist", "Webhook no habilitado.")
        self.transport = WebhookTransport() if transport is None else transport
        self.env = os.environ if env is None else env
        self.live = live
        self.stop_file = stop_file
        self._pinned_url = cfg["webhook_url"]

    def _send(self, record_id, record, ob):
        require_live(self.env, self.live, self.stop_file)
        validate_config(self.cfg)
        url = self.cfg["webhook_url"]
        if url != self._pinned_url or url not in self.cfg["webhook_allowed_urls"]:
            deny("blocked_allowlist", "El destino del webhook cambió.")
        if not isinstance(ob, dict) or ob.get("service") != self.service:
            deny("blocked_integrity", "Operación de webhook incoherente.")
        if not isinstance(record_id, str) or not re.fullmatch(r"rec_[a-f0-9]{24}", record_id):
            deny("blocked_integrity", "Identificador de webhook no válido.")
        if ob.get("present"):
            current = sanitize_record(self.service, ob.get("record"))
            if record != current:
                deny("blocked_integrity", "El contenido del webhook no coincide con HEL.")
        else:
            current = {"title": None, "detail": None}
        payload = {
            "record_id": record_id,
            "revision": ob["revision"],
            "operation": ob["objective"],
            "title": current["title"],
            "detail": current["detail"],
            "org_id": self.cfg.get("organization_id"),
            "tool_id": self.cfg["tool_id"],
        }
        idem = hashlib.sha256(
            f'{record_id}:{ob["revision"]}:{ob["request_id"]}'.encode()).hexdigest()
        headers = {"Idempotency-Key": idem}
        secret = self.env.get("ZAPI_WEBHOOK_SECRET")
        if not secret and self.cfg.get("webhook_require_secret", False):
            deny("blocked_credentials", "Falta el secreto local del webhook.")
        if secret:
            if not isinstance(secret, str) or any(ord(c) < 33 or ord(c) > 126 for c in secret):
                deny("blocked_credentials", "El secreto del webhook no tiene un formato válido.")
            if secret in json.dumps(payload, ensure_ascii=False):
                deny("blocked_sanitizer", "El contenido contiene una credencial.")
            header = self.cfg.get("webhook_header", "X-ZAPI-Secret")
            headers[header] = ("Bearer " + secret) if header == "Authorization" else secret
        require_live(self.env, self.live, self.stop_file)
        try:
            self.transport.request("POST", url, headers=headers, body=payload)
        except TransportError as e:
            raise TransportError(e.status, "Error de comunicación con el webhook.") from None
        except Exception as e:
            from .security import Blocked
            if isinstance(e, Blocked):
                raise
            raise TransportError(None, "Error de comunicación con el webhook.") from None
        return record_id

    def create(self, record, ob):
        return self._send(stable_record_id(self.cfg, ob), record, ob)

    def update(self, external_id, record, ob):
        return self._send(external_id, record, ob)

    def delete(self, external_id, ob):
        return self._send(external_id, None, ob)

    def restore(self, external_id, record, ob):
        return self._send(external_id or stable_record_id(self.cfg, ob), record, ob)

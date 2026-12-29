import json
import re
import urllib.error
import urllib.request

class TransportError(Exception):
    def __init__(self, status, message="Error de comunicación", code=None):
        super().__init__(f"{message} (HTTP {status})" if status else message)
        self.status = status
        self.code = code

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class HttpTransport:
    """Transporte HTTPS con destinos fijos y sin redirecciones."""
    ALLOWED = ("https://hifas.app/", "https://api.github.com/", "https://www.googleapis.com/")

    def __init__(self):
        self.opener = urllib.request.build_opener(NoRedirect())
        self.device_dir = None

    TELEGRAM_RE = re.compile(
        r"https://api\.telegram\.org/bot[1-9][0-9]{4,19}:[A-Za-z0-9_-]{20,200}/"
        r"(?:getMe|getChat|getChatMember|sendMessage|editMessageText|deleteMessage)"
    )

    def _telegram_request(self, method, url, body):
        if method != "POST" or not isinstance(url, str) or not self.TELEGRAM_RE.fullmatch(url):
            raise TransportError(None, "Destino HTTP no permitido.")
        status = None
        failed = False
        result = None
        try:
            data = json.dumps(body, ensure_ascii=False).encode()
            req = urllib.request.Request(url, data=data, method="POST", headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "hifas-hel-bridge",
            })
            with self.opener.open(req, timeout=30) as r:
                result = json.loads(r.read(1024 * 1024).decode())
        except urllib.error.HTTPError as e:
            failed = True
            status = e.code if type(e.code) is int else None
        except Exception:
            failed = True
        if failed:
            # La URL contiene el token: nunca incluir excepciones ni cuerpos de respuesta.
            raise TransportError(status, "Error de comunicación con Telegram.") from None
        return result

    def request(self, method, url, headers=None, body=None):
        if isinstance(url, str) and url.startswith("https://api.telegram.org/"):
            return self._telegram_request(method, url, body)
        if not any(url.startswith(p) for p in self.ALLOWED):
            raise TransportError(None, "Destino HTTP no permitido.")
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        h = {"Accept": "application/json", "User-Agent": "hifas-hel-bridge", **(headers or {})}
        if data is not None:
            h["Content-Type"] = "application/json"
        if self.device_dir is not None:
            from .device import sign_request
            h = sign_request(self.device_dir, method, url, h, data)
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with self.opener.open(req, timeout=30) as r:
                raw = r.read(1024 * 1024)
                return json.loads(raw.decode()) if raw else {}
        except urllib.error.HTTPError as e:
            # No incluir cuerpos de respuesta, que podrían contener datos sensibles.
            message = "Error de comunicación"
            if e.code == 451 and isinstance(url, str) and url.startswith("https://hifas.app/"):
                # hifas answers 451 when copy trading is not available from the client's country.
                message = ("hifas bloqueó esta acción de copy trading por el país de esta conexión. "
                           "El exchange de la estrategia restringe ese país para este producto; revisa los términos del exchange")
            if isinstance(url, str) and url.startswith("https://hifas.app/v1/bridge/read"):
                if e.code == 428:
                    message = ("hifas pausó la lectura: los términos de copy trading cambiaron y el agente debe "
                               "aceptarlos de nuevo (POST /v1/copy-trading/attestations). Este token volverá a funcionar")
                elif e.code == 402:
                    message = ("hifas detuvo la lectura: la suscripción de pago de esta estrategia no está pagada "
                               "o venció. Revisa /v1/follow-requests/<id>/subscription con tu agente")
            code = None
            if url.startswith("https://hifas.app/v1/") and e.code in (401, 402, 403, 404, 409, 423, 428, 429):
                from .device import ERRORS
                try:
                    found = json.loads(e.read(8192).decode("utf-8"))["error"]["code"]
                except Exception:
                    found = None
                if isinstance(found, str) and found in ERRORS:
                    code = found
                    if message == "Error de comunicación" and (found.startswith("device_") or found == "follow_suspended"
                                                              or url.startswith("https://hifas.app/v1/follow-requests/")):
                        message = ERRORS[found]
            if url.startswith("https://api.github.com/"):
                try:
                    raw_error = e.read(8192).decode("utf-8", "replace").lower()
                except Exception:
                    raw_error = ""
                if "resource not accessible by personal access token" in raw_error:
                    message = "GitHub: el token de acceso personal no tiene permiso para este recurso"
                elif "resource not accessible by integration" in raw_error:
                    message = "GitHub: la integración no tiene permiso para este recurso"
                elif "rate limit" in raw_error or "abuse detection" in raw_error:
                    message = "GitHub: límite de solicitudes"
                elif "repository rule" in raw_error:
                    message = "GitHub: bloqueado por una regla del repositorio"
            raise TransportError(e.code, message, code) from None
        except (urllib.error.URLError, TimeoutError, ValueError):
            raise TransportError(None) from None

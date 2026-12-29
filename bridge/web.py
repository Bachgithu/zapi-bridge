import json
import secrets
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .bind import bind_host
from .security import Blocked, deny
from .transport import TransportError
from .exchanges import MORE_KINDS

MORE_TEST_PATHS = {f"/api/{k.replace('_', '-')}/test-account": k for k in MORE_KINDS}

ASSETS = Path(__file__).resolve().parent / "web"

class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, app, port=8787, host=None):
        self.app = app
        self.csrf = secrets.token_urlsafe(32)
        super().__init__((bind_host() if host is None else host, port), Handler)

    def server_bind(self):
        # Evitar resoluciones DNS inversas y mantener el enlace exclusivamente local.
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name = "127.0.0.1"
        self.server_port = self.server_address[1]

class Handler(BaseHTTPRequestHandler):
    server_version = "ZAPI"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, format, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def _send(self, status, body, content_type="application/json; charset=utf-8"):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                         "form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _guard(self, write=False):
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        host_values = self.headers.get_all("Host") or []
        if len(host_values) != 1 or host_values[0] not in hosts:
            self._send(403, {"error": "Host no permitido."})
            return False
        host = host_values[0]
        origins = self.headers.get_all("Origin") or []
        if origins and (len(origins) != 1 or origins[0] != "http://" + host):
            self._send(403, {"error": "Origen no permitido."})
            return False
        site = self.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            self._send(403, {"error": "Solicitud de otro sitio bloqueada."})
            return False
        if write:
            token = self.headers.get("X-ZAPI-CSRF", "")
            if not origins:
                self._send(403, {"error": "Falta el origen de la solicitud."})
                return False
            if not secrets.compare_digest(token.encode("utf-8"), self.server.csrf.encode("utf-8")):
                self._send(403, {"error": "Solicitud no autorizada. Recarga el panel."})
                return False
        return True

    def do_GET(self):
        if not self._guard():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/":
                html = (ASSETS / "index.html").read_text(encoding="utf-8")
                html = html.replace("__ZAPI_CSRF__", self.server.csrf)
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/app.js":
                return self._send(200, (ASSETS / "app.js").read_bytes(), "text/javascript; charset=utf-8")
            if path == "/style.css":
                return self._send(200, (ASSETS / "style.css").read_bytes(), "text/css; charset=utf-8")
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            if path in ("/api/status", "/api/config"):
                status = self.server.app.status()
                if path == "/api/config":
                    status = {"config": status["config"], "secrets": status["secrets"]}
                return self._send(200, status)
            if path == "/api/audit":
                return self._send(200, {"events": self.server.app.events()})
            if path == "/api/example":
                return self._send(200, {"config": self.server.app.example()})
            if path == "/api/hifas-acl-export":
                return self._send(200, self.server.app.hifas_acl_export())
            if path == "/api/copy-control":
                return self._send(200, self.server.app.copy_overview())
            if path == "/api/trades":
                return self._send(200, self.server.app.trades())
            return self._send(404, {"error": "No encontrado."})
        except Blocked as e:
            return self._send(400, {"error": self.server.app.redact(e.reason)})
        except Exception:
            return self._send(500, {"error": "Error interno del panel local."})

    def do_POST(self):
        if not self._guard(write=True):
            return
        app = self.server.app
        try:
            if self.headers.get("Transfer-Encoding"):
                return self._send(400, {"error": "Transferencia no permitida."})
            if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
                return self._send(415, {"error": "Se requiere application/json."})
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1 or not lengths[0].isdigit():
                return self._send(400, {"error": "Tamaño de solicitud no válido."})
            size = int(lengths[0])
            if size > 65536:
                return self._send(413, {"error": "Solicitud demasiado grande."})
            from .app import parse_json
            data = parse_json(self.rfile.read(size).decode("utf-8"))
            if not isinstance(data, dict):
                deny("blocked_allowlist", "Se requiere un objeto JSON.")
            path = urlsplit(self.path).path

            if path == "/api/config":
                app.save_config(data.get("config"))
                result = {"ok": True}
            elif path == "/api/import":
                imported = data.get("config")
                if isinstance(imported, str):
                    imported = parse_json(imported)
                app.save_config(imported)
                result = {"ok": True}
            elif path == "/api/secret":
                if set(data) - {"name", "value", "clear", "env_var"}:
                    deny("blocked_credentials", "Solicitud de credencial no válida.")
                clear = data.get("clear", False)
                if type(clear) is not bool:
                    deny("blocked_credentials", "Solicitud de credencial no válida.")
                app.set_secret(data.get("name"), data.get("value"), clear=clear, env_var=data.get("env_var"))
                result = {"ok": True}
            elif path == "/api/binance-url":
                if set(data) != {"base_url"}:
                    deny("blocked_allowlist", "Solicitud de servidor Binance no válida.")
                app.set_binance_url(data.get("base_url"))
                result = {"ok": True}
            elif path == "/api/kill":
                action = data.get("action")
                if action == "stop":
                    app.pause()
                elif action == "activate":
                    app.activate()
                else:
                    deny("blocked_allowlist", "Acción no válida.")
                result = {"ok": True}
            elif path == "/api/run":
                mode = data.get("mode")
                if mode == "dry-run":
                    result = app.run_once(live=False)
                elif mode == "live":
                    if data.get("confirm") is not True:
                        deny("blocked_allowlist", "Confirma la ejecución real.")
                    result = app.run_once(live=True)
                elif mode == "sample":
                    result = app.sample()
                elif mode == "baseline":
                    if data.get("confirm") is not True:
                        deny("blocked_allowlist", "Confirma el punto de partida.")
                    result = app.run_once(live=True, baseline=True)
                else:
                    deny("blocked_allowlist", "Modo no válido.")
            elif path == "/api/watch":
                enabled = data.get("enabled")
                if type(enabled) is not bool:
                    deny("blocked_allowlist", "Estado de vigilancia no válido.")
                if enabled:
                    live = data.get("live", True)
                    if type(live) is not bool:
                        deny("blocked_allowlist", "Modo no válido.")
                    app.start_watch(live=live, interval=data.get("interval"))
                else:
                    app.stop_watch()
                result = {"ok": True}
            elif path == "/api/interval":
                app.set_interval(data.get("interval"))
                result = {"ok": True}
            elif path == "/api/exchange-url":
                if set(data) != {"adapter", "base_url"}:
                    deny("blocked_allowlist", "Solicitud de servidor de exchange no válida.")
                app.set_exchange_url(data.get("adapter"), data.get("base_url"))
                result = {"ok": True}
            elif path in ("/api/binance-futures/test-account", "/api/kraken-spot/test-account",
                          "/api/kraken-futures/test-account", *MORE_TEST_PATHS):
                if set(data) - {"service"}:
                    deny("blocked_allowlist", "Solicitud de prueba de conexión no válida.")
                adapter = {"/api/binance-futures/test-account": "binance_futures",
                           "/api/kraken-spot/test-account": "kraken_spot",
                           "/api/kraken-futures/test-account": "kraken_futures", **MORE_TEST_PATHS}[path]
                result = app.test_exchange_account(adapter)
            elif path == "/api/binance/test-account":
                if set(data) - {"service"}:
                    deny("blocked_allowlist", "Solicitud de prueba de Binance no válida.")
                result = app.test_binance_account()
            elif path == "/api/subaccounts":
                app.save_subaccounts(data)
                result = {"ok": True}
            elif path == "/api/copy-trading":
                if set(data) != {"copy_trading"}:
                    deny("blocked_allowlist", "Solicitud de copy trading no válida.")
                app.save_copy_trading(data["copy_trading"])
                result = {"ok": True}
            elif path == "/api/trading-profiles":
                if set(data) != {"trading_profiles"}:
                    deny("blocked_allowlist", "Solicitud de perfiles no válida.")
                app.save_trading_profiles(data["trading_profiles"])
                result = {"ok": True}
            elif path == "/api/copy-control":
                result = app.copy_control(data)
            elif path == "/api/leader":
                if set(data) != {"leader"}:
                    deny("blocked_allowlist", "Solicitud de líder no válida.")
                app.save_leader(data["leader"])
                result = {"ok": True}
            elif path == "/api/leader/control":
                result = app.leader_control(data)
            elif path == "/api/stats/verify":
                result = app.verify_stats(data)
            elif path == "/api/trades/compose":
                result = app.compose_trade(data)
            elif path == "/api/telegram/detect":
                app.detect_telegram()
                result = {"ok": True}
            else:
                return self._send(404, {"error": "No encontrado."})
            return self._send(200, app.redact(result))
        except Blocked as e:
            return self._send(400, {"error": app.redact(e.reason), "decision": e.decision})
        except TransportError:
            return self._send(502, {"error": "Error de comunicación con el servicio externo."})
        except UnicodeError:
            return self._send(400, {"error": "Codificación no válida."})
        except Exception:
            return self._send(500, {"error": "Error interno del panel local."})

    def do_OPTIONS(self):
        self._send(403, {"error": "Solicitud no permitida."})

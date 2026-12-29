"""Signal inputs for a leader strategy: TradingView alerts and a signed local HTTP API.

Both listeners bind to 127.0.0.1 only. The TradingView listener is a separate port that serves
nothing but /tv/<strategy>, so it can be exposed through the trader's own HTTPS tunnel without
exposing the local API or the control panel. Accepted signals are queued; publishing to hifas
happens in the background, well inside TradingView's 3 second limit.
"""
import calendar
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import trade_spec as T
from .bind import bind_host
from .leader import leader_strategies
from .rest import strict_json
from .security import Blocked, deny
from .trade_venues import Rejected
from .transport import TransportError

MAX_BODY = 8192
SKEW_S = 120
ALIASES = {"ticker": "symbol", "sl": "stop_loss", "tp": "take_profits", "tps": "take_profits", "risk": "risk_pct",
           "size_pct": "equity_pct", "qty": "quantity", "order_type": "type"}
SIDES = {"long": "BUY", "buy": "BUY", "short": "SELL", "sell": "SELL"}
STATUS = {"blocked_auth": 401, "blocked_replay": 409, "blocked_rate_limit": 429, "blocked_leader_halted": 423,
          "blocked_trade_active": 409, "skipped_no_position": 409, "blocked_strategy_disabled": 423,
          "blocked_kill_switch": 503, "blocked_unknown": 404}


def _keys_path(d):
    return Path(d) / "signal-keys.json"


def load_keys(d):
    p = _keys_path(d)
    return json.loads(p.read_text()) if p.exists() else {}


def rotate_key(d, strategy, channel):
    """Create or replace the secret of one strategy and channel. Returned once to the owner."""
    keys = load_keys(d)
    key = secrets.token_urlsafe(32)
    keys[f"{channel}:{strategy}"] = key
    p = _keys_path(d)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(keys, f)
    os.replace(tmp, p)
    return key


def sign(key, ts, nonce, path, body):
    return hmac.new(key.encode(), f"{ts}\n{nonce}\n{path}\n".encode() + body, hashlib.sha256).hexdigest()


def _time(v):
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", v):
        try:
            return calendar.timegm(time.strptime(v[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            return None
    if isinstance(v, str) and re.fullmatch(r"\d{9,13}", v):
        v = int(v)
    if type(v) in (int, float):
        return v / 1000 if v > 1e11 else v
    return None


def to_event(body):
    """Map the friendly signal format onto a master event."""
    ev = {}
    for k, v in body.items():
        if v in (None, "", "NaN", "na"):
            continue  # unfilled TradingView placeholders
        k2 = ALIASES.get(k, k)
        if k2 in ev:
            T.bad(f"Campo repetido: {k2}.")
        ev[k2] = v
    if isinstance(ev.get("symbol"), str):
        s = ev["symbol"].upper().split(":")[-1]
        ev["symbol"] = s[:-2] if s.endswith(".P") else s
    side = ev.get("side")
    if isinstance(side, str):
        if side.lower() in ("close", "exit", "flat"):
            ev.pop("side")
            ev.setdefault("action", "close")
        else:
            ev["side"] = SIDES.get(side.lower(), side)
    action = ev.get("action", "open")
    if action == "close":
        ev.setdefault("close_pct", 100)
        ev.pop("side", None)  # TradingView reports the closing side inconsistently
        px = ev.pop("price", None)
        if px is not None:
            ev.setdefault("entry_price", px)
        ev.pop("type", None)
    elif action == "open" and "price" in ev and str(ev.get("type", "MARKET")).upper() == "MARKET":
        ev.setdefault("entry_price", ev.pop("price"))
        ev.pop("price", None)
    if "ttl_s" in ev:
        ev["_ttl"] = T.integer(ev.pop("ttl_s"), "ttl_s", 10, 86400)
    return ev


class SignalGate:
    """Authentication, replay protection and rate limiting in front of LeaderHub.submit."""

    def __init__(self, hub_factory, cfg, keydir, clock=time.time, active=lambda: True, on_accept=lambda: None):
        self.hub_factory, self.cfg, self.keydir = hub_factory, cfg, keydir
        self.clock, self.active, self.on_accept = clock, active, on_accept
        self.lock = threading.Lock()
        self.hits, self.fails = {}, deque()

    def _limit(self, bucket, n, now):
        q = bucket
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= n:
            deny("blocked_rate_limit", "Demasiadas solicitudes; espera un minuto.")
        q.append(now)

    def handle(self, channel, path, headers, raw):
        """Returns (http_status, body)."""
        try:
            with self.lock:
                out = self._handle(channel, path, headers, raw)
            self.on_accept()
            return 202, out
        except Blocked as e:
            return STATUS.get(e.decision, 400), {"ok": False, "error": e.decision, "message": e.reason}
        except (TransportError, Rejected):
            return 503, {"ok": False, "error": "blocked_source", "message": "No se pudieron leer datos del exchange."}

    def _deny_auth(self, now):
        self.fails.append(now)
        deny("blocked_auth", "Señal no autorizada.")

    def _handle(self, channel, path, headers, raw):
        now = self.clock()
        prefix = "/tv/" if channel == "tradingview" else "/v1/signals/"
        if not path.startswith(prefix):
            deny("blocked_unknown", "Ruta desconocida.")
        while self.fails and now - self.fails[0] > 60:
            self.fails.popleft()
        if len(self.fails) >= 30:
            deny("blocked_rate_limit", "Demasiados intentos fallidos.")
        s = path[len(prefix):]
        c = leader_strategies(self.cfg).get(s)
        key = load_keys(self.keydir).get(f"{channel}:{s}")
        if not c or channel not in c.get("signals", []) or not key:
            self._deny_auth(now)
        sig = headers.get("X-ZAPI-Signature")
        if sig or channel == "api":
            ts, nonce = headers.get("X-ZAPI-Timestamp") or "", headers.get("X-ZAPI-Nonce") or ""
            if not re.fullmatch(r"\d{9,11}", ts) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", nonce) or \
                    not hmac.compare_digest(sign(key, ts, nonce, path, raw).encode(), (sig or "").encode()):
                self._deny_auth(now)
            sent = int(ts)
        else:
            sent = nonce = None
        try:
            body = strict_json(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            if nonce is None:
                self._deny_auth(now)
            T.bad("El cuerpo debe ser JSON válido.")
        if not isinstance(body, dict):
            if nonce is None:
                self._deny_auth(now)
            T.bad("El cuerpo debe ser un objeto JSON.")
        given = body.pop("secret", None)
        stamp = body.pop("time", None)
        sid = body.pop("id", None)
        if nonce is None:  # TradingView cannot sign or set headers
            if not isinstance(given, str) or not hmac.compare_digest(given.encode(), key.encode()):
                self._deny_auth(now)
            sent = _time(stamp)
            if sent is None:
                T.bad("Falta 'time' (usa {{timenow}} en TradingView).")
            nonce = hashlib.sha256(json.dumps([stamp, body, sid], sort_keys=True).encode()).hexdigest()
        if abs(now - sent) > SKEW_S:
            deny("blocked_replay", f"Señal fuera de la ventana de {SKEW_S} s.")
        if not self.active():
            deny("blocked_kill_switch", "El puente está detenido.")
        self._limit(self.hits.setdefault(s, deque()), c.get("max_signals_per_minute", 20), now)
        if sid is not None and (not isinstance(sid, str) or not 0 < len(sid) <= 100):
            T.bad("id debe ser un texto de hasta 100 caracteres.")
        with self.hub_factory() as hub:
            hub.db.execute("CREATE TABLE IF NOT EXISTS signal_nonces(k TEXT PRIMARY KEY, at REAL)")
            with hub.db:
                hub.db.execute("DELETE FROM signal_nonces WHERE at<?", (now - 4 * SKEW_S,))
                if not hub.db.execute("INSERT OR IGNORE INTO signal_nonces VALUES(?,?)", (f"{channel}:{s}:{nonce}", now)).rowcount:
                    deny("blocked_replay", "Esa señal ya fue recibida.")
            ev = to_event(body)
            ttl = ev.pop("_ttl", None)
            if ttl:
                ev["expires_at"] = int(now) + ttl
            req = hub.new_id(s, f"{channel}:{sid if sid is not None else nonce}")
            r = hub.submit(s, ev, origin=channel, req=req)
        return {"ok": True, "queued": True, "request_id": r["request_id"], "event": r["event"],
                "execute_on_leader": r.get("execute_on_leader", False)}


class SignalServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, gate, channel, port, host=None):
        self.gate, self.channel = gate, channel
        super().__init__((bind_host() if host is None else host, port), _Handler)

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def start(self):
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True).start()
        return self

    def stop(self):
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "ZAPI", ""

    def log_message(self, *a):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def _send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(405, {"ok": False, "error": "method_not_allowed"})

    def do_POST(self):
        try:
            port = self.server.server_port
            if self.headers.get("Origin"):  # never callable from a web page
                return self._send(403, {"ok": False, "error": "forbidden"})
            if self.server.channel == "api" and self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return self._send(403, {"ok": False, "error": "forbidden"})
            n = self.headers.get("Content-Length", "")
            if self.headers.get("Transfer-Encoding") or not n.isdigit() or len(n) > 6 or int(n) > MAX_BODY:
                return self._send(413, {"ok": False, "error": "bad_size"})
            self._send(*self.server.gate.handle(self.server.channel, self.path, self.headers, self.rfile.read(int(n))))
        except (OSError, TimeoutError):
            pass
        except Exception:
            self._send(500, {"ok": False, "error": "internal"})

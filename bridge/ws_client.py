"""Minimal RFC 6455 WebSocket client (standard library only) for exchange user streams."""
import base64
import hashlib
import json
import os
import socket
import ssl
import struct
from urllib.parse import unquote, urlsplit

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MSG = 8 * 1024 * 1024


class WSClosed(Exception):
    pass


class WebSocket:
    def __init__(self, url, proxy=None, timeout=15):
        u = urlsplit(url)
        if u.scheme not in ("ws", "wss") or not u.hostname:
            raise WSClosed("bad url")
        if u.scheme == "ws" and u.hostname not in ("127.0.0.1", "localhost"):
            raise WSClosed("plain ws only on localhost")
        port = u.port or (443 if u.scheme == "wss" else 80)
        self.buf, self.parts = b"", []
        sock = self._open(u.hostname, port, proxy, timeout)
        try:
            if u.scheme == "wss":
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
            self.sock = sock
            key = base64.b64encode(os.urandom(16))
            path = (u.path or "/") + ("?" + u.query if u.query else "")
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: {u.netloc}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Key: {key.decode()}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: zapi-bridge\r\n\r\n".encode())
            head = self._head()
            lines = head.decode("latin-1").split("\r\n")
            hdr = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:])}
            want = base64.b64encode(hashlib.sha1(key + GUID).digest()).decode()
            if " 101" not in lines[0] or hdr.get("sec-websocket-accept") != want:
                raise WSClosed("handshake refused")
        except Exception:
            sock.close()
            raise

    def _open(self, host, port, proxy, timeout):
        if not proxy:
            return socket.create_connection((host, port), timeout)
        p = urlsplit(proxy)
        sock = socket.create_connection((p.hostname, p.port or (443 if p.scheme == "https" else 80)), timeout)
        try:
            if p.scheme == "https":
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=p.hostname)
            self.sock = sock
            auth = ""
            if p.username:
                cred = f"{unquote(p.username)}:{unquote(p.password or '')}".encode()
                auth = "Proxy-Authorization: Basic " + base64.b64encode(cred).decode() + "\r\n"
            sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth}\r\n".encode())
            if " 200" not in self._head().decode("latin-1").split("\r\n")[0]:
                raise WSClosed("proxy refused")
            return sock
        except Exception:
            sock.close()
            raise

    def _head(self):
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk or len(self.buf) > 65536:
                raise WSClosed("no handshake")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        return head

    def _frame(self, op, data):
        n, mask = len(data), os.urandom(4)
        head = bytes([0x80 | op])
        head += bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack(">H", n) if n < 65536 else bytes([0xFF]) + struct.pack(">Q", n)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def send(self, obj):
        self._frame(1, json.dumps(obj, separators=(",", ":")).encode())

    def ping(self):
        self._frame(9, b"")

    def _parse(self):
        b = self.buf
        if len(b) < 2:
            return None
        n, i = b[1] & 0x7F, 2
        if n == 126:
            if len(b) < 4:
                return None
            n, i = struct.unpack(">H", b[2:4])[0], 4
        elif n == 127:
            if len(b) < 10:
                return None
            n, i = struct.unpack(">Q", b[2:10])[0], 10
        if n > MAX_MSG:
            raise WSClosed("message too large")
        if len(b) < i + n:
            return None
        self.buf = b[i + n:]
        return bool(b[0] & 0x80), b[0] & 0x0F, b[i:i + n]

    def recv(self, timeout=1.0):
        """Next text message, or None on timeout. Partial frames stay buffered."""
        while True:
            f = self._parse()
            if f is None:
                self.sock.settimeout(timeout)
                try:
                    chunk = self.sock.recv(65536)
                except (socket.timeout, TimeoutError):
                    return None
                if not chunk:
                    raise WSClosed("closed")
                self.buf += chunk
                continue
            fin, op, data = f
            if op == 8:
                raise WSClosed("closed")
            if op == 9:
                self._frame(10, data)
            elif op in (0, 1, 2):
                self.parts.append(data)
                if sum(map(len, self.parts)) > MAX_MSG:
                    raise WSClosed("message too large")
                if fin:
                    msg, self.parts = b"".join(self.parts), []
                    return msg.decode("utf-8", "replace")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

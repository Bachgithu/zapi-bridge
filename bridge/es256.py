"""Pure-Python ECDSA P-256 (ES256) with RFC 6979 nonces, for Coinbase CDP JWTs.

The bridge has no third-party dependencies. Keys are read from SEC1 or PKCS#8 PEM.
"""
import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time

P = 2 ** 256 - 2 ** 224 + 2 ** 192 + 2 ** 96 - 1
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296,
     0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)
OID_P256 = bytes.fromhex("2a8648ce3d030107")
OID_EC = bytes.fromhex("2a8648ce3d0201")


class KeyError_(ValueError):
    pass


def _double(pt):
    x, y, z = pt
    if z == 0 or y == 0:
        return (0, 1, 0)
    d = z * z % P
    g = y * y % P
    b = x * g % P
    a = 3 * (x - d) * (x + d) % P
    x3 = (a * a - 8 * b) % P
    z3 = ((y + z) ** 2 - g - d) % P
    y3 = (a * (4 * b - x3) - 8 * g * g) % P
    return (x3, y3, z3)


def _add(p1, p2):
    x1, y1, z1 = p1
    x2, y2, z2 = p2
    if z1 == 0:
        return p2
    if z2 == 0:
        return p1
    z1z1, z2z2 = z1 * z1 % P, z2 * z2 % P
    u1, u2 = x1 * z2z2 % P, x2 * z1z1 % P
    s1, s2 = y1 * z2 * z2z2 % P, y2 * z1 * z1z1 % P
    if u1 == u2:
        return _double(p1) if s1 == s2 else (0, 1, 0)
    h = (u2 - u1) % P
    i = 4 * h * h % P
    j = h * i % P
    r = 2 * (s2 - s1) % P
    v = u1 * i % P
    x3 = (r * r - j - 2 * v) % P
    y3 = (r * (v - x3) - 2 * s1 * j) % P
    z3 = ((z1 + z2) ** 2 - z1z1 - z2z2) * h % P
    return (x3, y3, z3)


def _affine(pt):
    x, y, z = pt
    zi = pow(z, P - 2, P)
    return x * zi * zi % P, y * zi * zi * zi % P


def _mul(k, pt=G):
    acc, add = (0, 1, 0), (pt[0], pt[1], 1)
    while k:
        if k & 1:
            acc = _add(acc, add)
        add = _double(add)
        k >>= 1
    return acc


def public_key(d):
    return _affine(_mul(d))


def _b32(i):
    return i.to_bytes(32, "big")


def sign(d, msg):
    """Return the 64-byte r||s signature used by JWS ES256."""
    h = hashlib.sha256(msg).digest()
    e = int.from_bytes(h, "big")
    mac = lambda k, m: hmac.new(k, m, hashlib.sha256).digest()
    seed = _b32(d) + _b32(e % N)
    v, k = b"\x01" * 32, b"\x00" * 32
    k = mac(k, v + b"\x00" + seed)
    v = mac(k, v)
    k = mac(k, v + b"\x01" + seed)
    v = mac(k, v)
    while True:
        v = mac(k, v)
        nonce = int.from_bytes(v, "big")
        if 1 <= nonce < N:
            r = _affine(_mul(nonce))[0] % N
            s = pow(nonce, N - 2, N) * (e + r * d) % N
            if r and s:
                return _b32(r) + _b32(s)
        k = mac(k, v + b"\x00")
        v = mac(k, v)


def verify(pub, msg, sig):
    r, s = int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")
    if not (1 <= r < N and 1 <= s < N):
        return False
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    w = pow(s, N - 2, N)
    pt = _add(_mul(e * w % N), _mul(r * w % N, pub))
    return pt[2] != 0 and _affine(pt)[0] % N == r


# ------------------------------------------------------------------ DER / PEM
def _tlv(buf, i=0):
    if i + 2 > len(buf):
        raise KeyError_("der")
    tag, ln = buf[i], buf[i + 1]
    i += 2
    if ln & 0x80:
        n = ln & 0x7F
        if not 1 <= n <= 2 or i + n > len(buf):
            raise KeyError_("der")
        ln = int.from_bytes(buf[i:i + n], "big")
        i += n
    if i + ln > len(buf):
        raise KeyError_("der")
    return tag, buf[i:i + ln], i + ln


def _items(buf):
    out, i = [], 0
    while i < len(buf):
        t, v, i = _tlv(buf, i)
        out.append((t, v))
    return out


def _sec1(der, curve=None):
    tag, body, _ = _tlv(der)
    items = _items(body) if tag == 0x30 else []
    if len(items) < 2 or items[0] != (0x02, b"\x01") or items[1][0] != 0x04:
        raise KeyError_("sec1")
    for t, v in items[2:]:
        if t == 0xA0:
            curve = _tlv(v)[1]
    if curve is not None and curve != OID_P256:
        raise KeyError_("curve")
    raw = items[1][1]
    d = int.from_bytes(raw, "big")
    if len(raw) > 33 or not 1 <= d < N:
        raise KeyError_("scalar")
    return d


def _der(der):
    tag, body, _ = _tlv(der)
    if tag != 0x30:
        raise KeyError_("der")
    items = _items(body)
    if len(items) >= 3 and items[0] == (0x02, b"\x00") and items[1][0] == 0x30 and items[2][0] == 0x04:
        alg = _items(items[1][1])
        if len(alg) < 2 or alg[0][1] != OID_EC:
            raise KeyError_("alg")
        return _sec1(items[2][1], alg[1][1])
    return _sec1(der)


PEM_RE = re.compile(r"-{5}BEGIN ((?:EC )?PRIVATE KEY)-{5}(.*?)-{5}END \1-{5}", re.S)


def normalize_pem(value):
    """Accept real newlines, literal \\n escapes, or a single line with spaces."""
    if not isinstance(value, str):
        return ""
    v = value.strip().strip('"').strip("'")
    return v.replace("\\\\n", "\n").replace("\\r", "").replace("\\n", "\n").replace("\r", "")


def load_key(value):
    v = normalize_pem(value)
    m = PEM_RE.search(v)
    body = m.group(2) if m else v
    body = re.sub(r"\s+", "", body)
    try:
        der = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError):
        raise KeyError_("base64")
    if not m and len(der) in (32, 64):
        raise KeyError_("ed25519")
    return _der(der)


def to_pem(d):
    """Canonical one-line SEC1 PEM (newlines kept as real characters)."""
    der = bytes.fromhex("30310201010420") + _b32(d) + bytes.fromhex("a00a0608") + OID_P256
    b = base64.b64encode(der).decode()
    label = "EC PRIVATE" + " KEY"
    lines = [b[i:i + 64] for i in range(0, len(b), 64)]
    return "\n".join([f"-----BEGIN {label}-----", *lines, f"-----END {label}-----"])


def _b64u(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def jwt(key_name, d, uri=None, now=None, nonce=None):
    """Coinbase CDP JWT. REST needs uri='METHOD host/path'; WebSocket omits it."""
    now = int(time.time() if now is None else now)
    head = {"alg": "ES256", "typ": "JWT", "kid": key_name, "nonce": nonce or secrets.token_hex(16)}
    claims = {"sub": key_name, "iss": "cdp", "nbf": now, "exp": now + 120}
    if uri:
        claims["uri"] = uri
    enc = lambda o: _b64u(json.dumps(o, separators=(",", ":")).encode())
    msg = enc(head) + "." + enc(claims)
    return msg + "." + _b64u(sign(d, msg.encode()))

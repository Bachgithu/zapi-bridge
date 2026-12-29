"""Pure-Python Ed25519 (RFC 8032), so signed statistics need no third-party package.

Used only to sign and verify trade statistics. It is not constant-time.
"""
import hashlib

P = 2 ** 255 - 19
Q = 2 ** 252 + 27742317777372353535851937790883648493
D = -121665 * pow(121666, P - 2, P) % P
I = pow(2, (P - 1) // 4, P)


def _h(m):
    return hashlib.sha512(m).digest()


def _hq(m):
    return int.from_bytes(_h(m), "little") % Q


def _add(a, b):
    A, B = (a[1] - a[0]) * (b[1] - b[0]) % P, (a[1] + a[0]) * (b[1] + b[0]) % P
    C, E2 = 2 * a[3] * b[3] * D % P, 2 * a[2] * b[2] % P
    E, F, G, H = B - A, E2 - C, E2 + C, B + A
    return (E * F % P, G * H % P, F * G % P, E * H % P)


def _mul(s, pt):
    r = (0, 1, 1, 0)
    while s > 0:
        if s & 1:
            r = _add(r, pt)
        pt = _add(pt, pt)
        s >>= 1
    return r


def _rx(y, sign):
    if y >= P:
        return None
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * I % P
    if (x * x - x2) % P:
        return None
    return P - x if (x & 1) != sign else x


_gy = 4 * pow(5, P - 2, P) % P
_gx = _rx(_gy, 0)
G = (_gx, _gy, 1, _gx * _gy % P)


def _enc(pt):
    z = pow(pt[2], P - 2, P)
    x, y = pt[0] * z % P, pt[1] * z % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _dec(b):
    y = int.from_bytes(b, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _rx(y, sign)
    return None if x is None else (x, y, 1, x * y % P)


def _expand(seed):
    if len(seed) != 32:
        raise ValueError("seed")
    h = _h(seed)
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed):
    return _enc(_mul(_expand(seed)[0], G))


def sign(seed, msg):
    a, prefix = _expand(seed)
    A = _enc(_mul(a, G))
    r = _hq(prefix + msg)
    R = _enc(_mul(r, G))
    s = (r + _hq(R + A + msg) * a) % Q
    return R + s.to_bytes(32, "little")


def verify(pub, msg, sig):
    if len(pub) != 32 or len(sig) != 64:
        return False
    A, R = _dec(pub), _dec(sig[:32])
    s = int.from_bytes(sig[32:], "little")
    if not A or not R or s >= Q:
        return False
    h = _hq(sig[:32] + pub + msg)
    return _enc(_mul(s, G)) == _enc(_add(R, _mul(h, A)))

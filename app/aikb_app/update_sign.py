"""Strict Ed25519 verification for release manifests (RFC 8032)."""
from hashlib import sha512

# FrA0oWmjj7T3IHdOdVomW1hT7onw4ju3EW+9AxO1X9c=
PUBLIC_KEY = bytes.fromhex("16b034a169a38fb4f720774e755a265b5853ee89f0e23bb7116fbd0313b55fd7")

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, -1, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_IDENTITY = (0, 1, 1, 0)


def _decode(encoded):
    value = int.from_bytes(encoded, "little")
    sign, y = value >> 255, value & (2**255 - 1)
    if y >= _P:
        return None
    y2 = y * y % _P
    x2 = (y2 - 1) * pow((_D * y2 + 1) % _P, _P - 2, _P) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P or (x == 0 and sign):
        return None
    if x % 2 != sign:
        x = _P - x
    return x, y, 1, x * y % _P


_BASE = _decode(bytes.fromhex("58" + "66" * 31))


def _add(first, second):
    # Complete addition in extended Edwards coordinates (X:Y:Z:T).
    x1, y1, z1, t1 = first
    x2, y2, z2, t2 = second
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * _D * t1 * t2 % _P
    d = 2 * z1 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _multiply(point, scalar):
    result = _IDENTITY
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _equal(first, second):
    x1, y1, z1, _ = first
    x2, y2, z2, _ = second
    return (x1 * z2 - x2 * z1) % _P == (y1 * z2 - y2 * z1) % _P == 0


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    if len(public_key) != 32 or len(signature) != 64:
        return False
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        return False
    a, r = _decode(public_key), _decode(signature[:32])
    if a is None or r is None or any(_equal(_multiply(p, 8), _IDENTITY) for p in (a, r)):
        return False
    challenge = int.from_bytes(sha512(signature[:32] + public_key + message).digest(), "little")
    return _equal(_multiply(_BASE, s), _add(r, _multiply(a, challenge)))

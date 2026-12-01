"""Ed25519 signatures. Callers supply the key; this module has no key store."""
import hashlib


P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
I = pow(2, (P - 1) // 4, P)
BASE_BYTES = bytes.fromhex("5866666666666666666666666666666666666666666666666666666666666666")


def _sha512(data):
    return hashlib.sha512(data).digest()


def _decompress(data):
    if len(data) != 32:
        raise ValueError("Invalid Ed25519 point.")
    y = int.from_bytes(data, "little") & ((1 << 255) - 1)
    sign = data[31] >> 7
    y2 = y * y % P
    u = (y2 - 1) % P
    v = (D * y2 + 1) % P
    x = pow(u * pow(v, P - 2, P), (P + 3) // 8, P)
    if (v * x * x - u) % P != 0:
        x = x * I % P
    if (v * x * x - u) % P != 0:
        raise ValueError("Invalid Ed25519 point.")
    if x == 0 and sign:
        raise ValueError("Invalid Ed25519 point.")
    if (x & 1) != sign:
        x = (-x) % P
    return x, y


def _compress(point):
    x, y = point
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _add(p, q):
    x1, y1 = p
    x2, y2 = q
    product = D * x1 * x2 * y1 * y2
    x = (x1 * y2 + y1 * x2) * pow(1 + product, P - 2, P) % P
    y = (y1 * y2 + x1 * x2) * pow(1 - product, P - 2, P) % P
    return x, y


def _scale(scalar, point):
    result = (0, 1)
    addend = point
    while scalar:
        if scalar & 1:
            result = _add(result, addend)
        addend = _add(addend, addend)
        scalar >>= 1
    return result


BASE = _decompress(BASE_BYTES)


def _expand(seed):
    if len(seed) != 32:
        raise ValueError("Invalid Ed25519 seed.")
    digest = _sha512(seed)
    scalar = int.from_bytes(digest[:32], "little")
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return scalar, digest[32:]


def public_key(seed):
    scalar, _prefix = _expand(seed)
    return _compress(_scale(scalar, BASE))


def sign(seed, message):
    if not isinstance(message, bytes):
        raise ValueError("Ed25519 signs bytes.")
    scalar, prefix = _expand(seed)
    public = public_key(seed)
    nonce = int.from_bytes(_sha512(prefix + message), "little") % L
    commitment = _compress(_scale(nonce, BASE))
    challenge = int.from_bytes(_sha512(commitment + public + message), "little") % L
    signature = (nonce + challenge * scalar) % L
    return commitment + signature.to_bytes(32, "little")


def verify(public, message, signature):
    if not isinstance(message, bytes) or len(public) != 32 or len(signature) != 64:
        return False
    scalar = int.from_bytes(signature[32:], "little")
    if scalar >= L:
        return False
    try:
        commitment = _decompress(signature[:32])
        point = _decompress(public)
    except ValueError:
        return False
    challenge = int.from_bytes(_sha512(signature[:32] + public + message), "little") % L
    left = _scale(scalar, BASE)
    right = _add(commitment, _scale(challenge, point))
    return left == right

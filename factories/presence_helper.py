# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Presence helper for this user on this machine.

The private key is not exported and is not written into the journal directory.
A same-user program can still run this helper or replace it. Windows Hello, when
JARVIS_AUTHENTICATOR=windows-hello, is one platform-authenticator backend for
this same user; it is not a different person.
"""
import hashlib
import hmac
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kit import ed25519
from kit.presence import durable_write, home, statement


SEAL_MAGIC = b"JVH1"


def _seed_path():
    return home() / "authenticator.seed"


def _load_seed():
    path = _seed_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    if not path.is_file():
        durable_write(path, os.urandom(32))
        os.chmod(path, 0o600)
    seed = path.read_bytes()
    if len(seed) != 32:
        raise ValueError("The authenticator key is unusable.")
    os.chmod(path, 0o600)
    return seed


def _windows_requested():
    return os.environ.get("JARVIS_AUTHENTICATOR") == "windows-hello"


def _require_windows():
    if sys.platform != "win32":
        raise OSError(
            "Windows Hello is a platform authenticator for this user on Windows. "
            "It is not available here, and it would still be this user, not a different user."
        )


def _ncrypt():
    _require_windows()
    import ctypes
    from ctypes import wintypes

    ncrypt = ctypes.WinDLL("ncrypt.dll")

    class UiPolicy(ctypes.Structure):
        _fields_ = [
            ("dwVersion", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("pszCreationTitle", wintypes.LPCWSTR),
            ("pszFriendlyName", wintypes.LPCWSTR),
            ("pszDescription", wintypes.LPCWSTR),
        ]

    def ok(status, action):
        if status != 0:
            raise OSError(f"Windows authenticator could not {action} (status {status}).")

    return ncrypt, ctypes, UiPolicy, ok


def _windows_key():
    ncrypt, ctypes, UiPolicy, ok = _ncrypt()
    provider = ctypes.c_void_p()
    # This provider's keys stay on this machine for the current user and are not exportable.
    ok(ncrypt.NCryptOpenStorageProvider(ctypes.byref(provider), "Microsoft Platform Crypto Provider", 0),
       "open the platform provider")
    key = ctypes.c_void_p()
    if ncrypt.NCryptOpenKey(provider, ctypes.byref(key), "JarvisPresence", 0, 0) != 0:
        ok(ncrypt.NCryptCreatePersistedKey(
            provider, ctypes.byref(key), "ECDSA_P256", "JarvisPresence", 0, 0), "create the presence key")
        policy = ctypes.c_uint32(0)
        ok(ncrypt.NCryptSetProperty(
            key, "Export Policy", ctypes.byref(policy), ctypes.sizeof(policy), 0), "keep the key non-exportable")
        ui = UiPolicy(1, 0x1, "Jarvis approval", "Jarvis presence",
                      "Confirm this approval for the current user on this machine.")
        ok(ncrypt.NCryptSetProperty(key, "UI Policy", ctypes.byref(ui), ctypes.sizeof(ui), 0),
           "require this user's presence")
        ok(ncrypt.NCryptFinalizeKey(key, 0), "finalize the presence key")
    return ncrypt, ctypes, provider, key


def _windows_public():
    ncrypt, ctypes, provider, key = _windows_key()
    try:
        needed = ctypes.c_uint32()
        ncrypt.NCryptExportKey(key, None, "ECCPUBLICBLOB", None, None, 0, ctypes.byref(needed), 0)
        blob = ctypes.create_string_buffer(needed.value)
        status = ncrypt.NCryptExportKey(
            key, None, "ECCPUBLICBLOB", None, blob, needed.value, ctypes.byref(needed), 0)
        if status != 0:
            raise OSError(f"Windows authenticator could not read the public key (status {status}).")
        return blob.raw[:needed.value]
    finally:
        ncrypt.NCryptFreeObject(key)
        ncrypt.NCryptFreeObject(provider)


def _windows_sign(message):
    ncrypt, ctypes, provider, key = _windows_key()
    try:
        digest = hashlib.sha256(message).digest()
        needed = ctypes.c_uint32()
        ncrypt.NCryptSignHash(key, None, digest, len(digest), None, 0, ctypes.byref(needed), 0)
        signature = ctypes.create_string_buffer(needed.value)
        # No NCRYPT_SILENT_FLAG: the platform may ask this user for a gesture.
        status = ncrypt.NCryptSignHash(
            key, None, digest, len(digest), signature, needed.value, ctypes.byref(needed), 0)
        if status != 0:
            raise OSError(f"Windows authenticator declined to sign (status {status}).")
        return signature.raw[:needed.value]
    finally:
        ncrypt.NCryptFreeObject(key)
        ncrypt.NCryptFreeObject(provider)


def _windows_verify(message, signature):
    ncrypt, _ctypes, provider, key = _windows_key()
    try:
        digest = hashlib.sha256(message).digest()
        return ncrypt.NCryptVerifySignature(
            key, None, digest, len(digest), signature, len(signature), 0) == 0
    finally:
        ncrypt.NCryptFreeObject(key)
        ncrypt.NCryptFreeObject(provider)


def _dpapi_key():
    _require_windows()
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt = ctypes.WinDLL("crypt32.dll")
    kernel = ctypes.WinDLL("kernel32.dll")
    path = home() / "seal.dpapi"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        raw = path.read_bytes()
        incoming = Blob(len(raw), ctypes.cast(ctypes.create_string_buffer(raw), ctypes.POINTER(ctypes.c_char)))
        outgoing = Blob()
        if not crypt.CryptUnprotectData(ctypes.byref(incoming), None, None, None, None, 0, ctypes.byref(outgoing)):
            raise OSError("The Windows seal key could not be opened for this user.")
        try:
            return ctypes.string_at(outgoing.pbData, outgoing.cbData)
        finally:
            kernel.LocalFree(outgoing.pbData)
    material = os.urandom(32)
    incoming = Blob(len(material), ctypes.cast(ctypes.create_string_buffer(material), ctypes.POINTER(ctypes.c_char)))
    outgoing = Blob()
    if not crypt.CryptProtectData(ctypes.byref(incoming), "Jarvis holdout", None, None, None, 0, ctypes.byref(outgoing)):
        raise OSError("The Windows seal key could not be protected for this user.")
    try:
        protected = ctypes.string_at(outgoing.pbData, outgoing.cbData)
    finally:
        kernel.LocalFree(outgoing.pbData)
    durable_write(path, protected)
    return material


def _root_key():
    if _windows_requested():
        return _dpapi_key()
    return _load_seed()


def _stream(key, nonce, size):
    output = bytearray()
    counter = 0
    while len(output) < size:
        output += hmac.new(key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest()
        counter += 1
    return bytes(output[:size])


def seal(plaintext):
    root = _root_key()
    nonce = os.urandom(16)
    encrypt = hmac.new(root, b"jarvis-holdout-enc", hashlib.sha256).digest()
    mac = hmac.new(root, b"jarvis-holdout-mac", hashlib.sha256).digest()
    body = bytes(left ^ right for left, right in zip(plaintext, _stream(encrypt, nonce, len(plaintext))))
    tag = hmac.new(mac, nonce + body, hashlib.sha256).digest()
    return SEAL_MAGIC + nonce + body + tag


def unseal(ciphertext):
    if len(ciphertext) < 4 + 16 + 32 or not ciphertext.startswith(SEAL_MAGIC):
        raise ValueError("The sealed holdout is incomplete or was not durably committed.")
    nonce, body, tag = ciphertext[4:20], ciphertext[20:-32], ciphertext[-32:]
    root = _root_key()
    encrypt = hmac.new(root, b"jarvis-holdout-enc", hashlib.sha256).digest()
    mac = hmac.new(root, b"jarvis-holdout-mac", hashlib.sha256).digest()
    if not hmac.compare_digest(tag, hmac.new(mac, nonce + body, hashlib.sha256).digest()):
        raise ValueError("The sealed holdout is incomplete or was not durably committed.")
    return bytes(left ^ right for left, right in zip(body, _stream(encrypt, nonce, len(body))))


def _public_line():
    if _windows_requested():
        return "ecdsa-p256 " + _windows_public().hex()
    return "ed25519 " + ed25519.public_key(_load_seed()).hex()


def _sign_statement(draft, fingerprint, reviewer):
    message = statement(draft, fingerprint, reviewer)
    if _windows_requested():
        return _windows_sign(message)
    return ed25519.sign(_load_seed(), message)


def main(argv):
    command = argv[1] if len(argv) > 1 else ""
    try:
        if command == "public-key":
            sys.stdout.buffer.write((_public_line() + "\n").encode("ascii"))
            return 0
        if command == "sign-presence":
            options = dict(zip(argv[2::2], argv[3::2]))
            signature = _sign_statement(options["--draft"], options["--hash"], options["--reviewer"])
            sys.stdout.buffer.write((signature.hex() + "\n").encode("ascii"))
            return 0
        if command == "verify-presence":
            options = dict(zip(argv[2::2], argv[3::2]))
            message = statement(options["--draft"], options["--hash"], options["--reviewer"])
            signature = bytes.fromhex(options["--signature"])
            if _windows_requested():
                ok = _windows_verify(message, signature)
            else:
                ok = ed25519.verify(ed25519.public_key(_load_seed()), message, signature)
            return 0 if ok else 1
        if command == "seal":
            sys.stdout.buffer.write(seal(sys.stdin.buffer.read()))
            return 0
        if command == "unseal":
            sys.stdout.buffer.write(unseal(sys.stdin.buffer.read()))
            return 0
    except (KeyError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print("Unknown presence helper command.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

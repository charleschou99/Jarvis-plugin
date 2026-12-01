"""Check a platform-authenticator signature.

The private key stays in the presence helper. This module can verify a signature
and ask the helper to seal or open bytes. It cannot mint or copy that key.
A same-user program can still invoke the helper or replace it.
"""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import ed25519


HELPER = Path(__file__).resolve().parents[1] / "presence_helper.py"
CANNOT_BIND = (
    "This command cannot bind approval. A platform authenticator signature "
    "over the staged brief hash is required."
)
SIGNATURE_ERROR = "The approval hash or authenticator signature does not match the staged draft."
_DRAFT = re.compile(r"[0-9a-f]{32}\Z")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_FRAME = b"JVS1"


def home():
    raw = os.environ.get("JARVIS_PRESENCE_HOME")
    if raw:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            raise ValueError("Set JARVIS_PRESENCE_HOME to an absolute path.")
        return path
    return Path.home() / ".local" / "share" / "jarvis-presence"


def refuse_key_in_state(state):
    """The authenticator key must not sit in the journal directory."""
    directory = Path(state).resolve()
    key_home = home().resolve()
    if key_home == directory or directory in key_home.parents:
        raise ValueError("The authenticator key must not be stored in the journal directory.")


def statement(draft_id, brief_sha256, reviewer):
    if not isinstance(draft_id, str) or not _DRAFT.fullmatch(draft_id):
        raise ValueError("The staged draft is invalid.")
    if not isinstance(brief_sha256, str) or not _HASH.fullmatch(brief_sha256):
        raise ValueError("The approval hash differs from the displayed draft.")
    if not isinstance(reviewer, str) or not 1 <= len(reviewer.strip()) <= 100:
        raise ValueError("Enter a reviewer name of 1 to 100 characters.")
    return f"jarvis-presence-v1\n{draft_id}\n{brief_sha256}\n{reviewer.strip()}\n".encode()


def _helper(*args, payload=None):
    result = subprocess.run(
        [sys.executable, "-B", str(HELPER), *args],
        input=payload, capture_output=True, timeout=60,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(detail or "The presence helper could not complete the request.")
    return result.stdout


def public_identity():
    text = _helper("public-key").decode("ascii").strip()
    kind, encoded = text.split()
    if kind not in ("ed25519", "ecdsa-p256") or len(encoded) % 2:
        raise ValueError("The presence helper returned an unexpected public key.")
    return kind, bytes.fromhex(encoded)


def sign(draft_id, brief_sha256, reviewer):
    # Invoking the helper is the remaining same-user hole.
    signature = _helper(
        "sign-presence", "--draft", draft_id, "--hash", brief_sha256, "--reviewer", reviewer.strip(),
    ).decode("ascii").strip()
    verify(draft_id, brief_sha256, reviewer, signature)
    return signature


def verify(draft_id, brief_sha256, reviewer, signature):
    try:
        message = statement(draft_id, brief_sha256, reviewer)
        raw = bytes.fromhex(signature)
        kind, key = public_identity()
    except (TypeError, ValueError):
        raise ValueError(SIGNATURE_ERROR) from None
    if kind == "ed25519" and ed25519.verify(key, message, raw):
        return
    if kind == "ecdsa-p256":
        result = subprocess.run(
            [sys.executable, "-B", str(HELPER), "verify-presence", "--draft", draft_id,
             "--hash", brief_sha256, "--reviewer", reviewer.strip(), "--signature", signature],
            capture_output=True, timeout=60,
        )
        if result.returncode == 0:
            return
    raise ValueError(SIGNATURE_ERROR)


def seal(plaintext):
    if not isinstance(plaintext, bytes):
        raise ValueError("Holdout plaintext must be bytes.")
    return _helper("seal", payload=plaintext)


def open_seal(ciphertext):
    if not isinstance(ciphertext, bytes):
        raise ValueError("The sealed holdout is incomplete or was not durably committed.")
    return _helper("unseal", payload=ciphertext)


def frame(payload):
    digest = hashlib.sha256(payload).digest()
    return _FRAME + len(payload).to_bytes(8, "big") + payload + digest


def read_frame(blob):
    if not isinstance(blob, bytes) or len(blob) < 4 + 8 + 32 or not blob.startswith(_FRAME):
        raise ValueError("The sealed holdout is incomplete or was not durably committed.")
    length = int.from_bytes(blob[4:12], "big")
    if length < 0 or len(blob) != 12 + length + 32:
        raise ValueError("The sealed holdout is incomplete or was not durably committed.")
    payload, digest = blob[12:12 + length], blob[12 + length:]
    if hashlib.sha256(payload).digest() != digest:
        raise ValueError("The sealed holdout is incomplete or was not durably committed.")
    return payload


def durable_write(path, data):
    """Install bytes by writing a temporary file, fsyncing it, and renaming it into place."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
    temporary = Path(temporary)
    try:
        view = memoryview(data)
        while view:
            wrote = os.write(fd, view)
            if wrote <= 0:
                raise OSError("The seal write was incomplete.")
            view = view[wrote:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temporary, destination)
        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        directory = os.open(destination.parent, flags)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except Exception:
        if fd >= 0:
            os.close(fd)
        temporary.unlink(missing_ok=True)
        raise

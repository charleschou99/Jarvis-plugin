"""Bind a staged brief only after a confirmation read from the controlling terminal.

An agent tool, a CLI flag, and the loopback review page cannot construct the grant.
A same-user program that can allocate a pseudo-terminal, attach to this process, or
write the journal can still complete or forge the gesture. This module does not claim
otherwise.
"""
import hmac
import os
import re
import secrets


REFUSAL = (
    "An agent tool, a CLI flag, or the loopback review page cannot bind approval. "
    "Confirm the staged brief_sha256 from the controlling terminal."
)

_NONCE = secrets.token_bytes(32)


class Grant:
    def __init__(self, nonce):
        if not isinstance(nonce, bytes) or not hmac.compare_digest(nonce, _NONCE):
            raise ValueError(REFUSAL)
        self._nonce = nonce


def accepted(grant):
    return isinstance(grant, Grant) and hmac.compare_digest(getattr(grant, "_nonce", b""), _NONCE)


class _PosixTerminal:
    """Read and write the controlling terminal without seeking it."""

    def __init__(self, fd):
        self.fd = fd

    def write(self, text):
        data = text.encode()
        while data:
            written = os.write(self.fd, data)
            data = data[written:]

    def flush(self):
        pass

    def readline(self):
        chunks = []
        while True:
            byte = os.read(self.fd, 1)
            if not byte or byte in (b"\n", b"\r"):
                if byte == b"\r":
                    extra = os.read(self.fd, 1)
                    if extra not in (b"", b"\n"):
                        chunks.append(extra)
                break
            chunks.append(byte)
        return b"".join(chunks).decode()

    def close(self):
        os.close(self.fd)


def open_controlling_terminal():
    """Open the terminal attached to this process, not stdin and not a pipe."""
    if os.name == "nt":
        # CONIN$/CONOUT$ are the process console. A redirected stdin is not accepted.
        return _WindowsConsole()
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError as exc:
        raise ValueError("Approval can only be bound from the controlling terminal.") from exc
    return _PosixTerminal(fd)


class _WindowsConsole:
    def __init__(self):
        try:
            self._read = open("CONIN$", "r", encoding="utf-8", newline="\n")
            self._write = open("CONOUT$", "w", encoding="utf-8", newline="\n")
        except OSError as exc:
            raise ValueError("Approval can only be bound from the controlling terminal.") from exc

    def write(self, text):
        self._write.write(text)

    def flush(self):
        self._write.flush()

    def readline(self):
        return self._read.readline()

    def close(self):
        self._read.close()
        self._write.close()


def confirm(draft_id, fingerprint):
    """Read the staged hash back from the controlling terminal and return a one-process grant."""
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("The stored brief or its hash is invalid.")
    challenge = secrets.token_hex(8)
    terminal = open_controlling_terminal()
    try:
        terminal.write(
            f"Staged draft {draft_id}\n"
            f"brief_sha256 {fingerprint}\n"
            f"Type the staged brief_sha256 and the confirmation code {challenge} to bind approval.\n"
        )
        terminal.flush()
        typed = terminal.readline()
    finally:
        terminal.close()
    expected = f"{fingerprint} {challenge}"
    typed = typed.strip()
    if len(typed) != len(expected) or not hmac.compare_digest(
        typed.encode(), expected.encode()
    ):
        raise ValueError(
            "The terminal confirmation did not match the staged brief hash. Approval was not bound."
        )
    return Grant(_NONCE)

"""Bounded, process-local cache for read-only projections of saved research.

SQLite takes the read lock and supplies the snapshot. On a miss we query those
same bytes. A new tool call always takes a fresh snapshot, even when the file
size and timestamps are unchanged. No cache or verdict is loaded from disk.
"""
import hashlib
import os
import pickle
import sqlite3
from collections import OrderedDict
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Lock

from .store import forgiving

_LIMIT_BYTES = 256 * 1024 * 1024
_BUDGET_BYTES = 128 * 1024 * 1024
_MEMO = OrderedDict()
_LOCK = Lock()


def enabled():
    return os.environ.get("JARVIS_VERIFY_CACHE", "1") != "0"


def clear():
    with _LOCK:
        _MEMO.clear()


def digest(*parts):
    # Preserve types, ordering and boundaries, including None versus the string "None".
    return hashlib.sha256(pickle.dumps(parts, protocol=pickle.HIGHEST_PROTOCOL)).digest()


_SCOPE = ContextVar("jarvis_read_snapshots", default=None)


@contextmanager
def scope():
    """One tool call reads each journal file once, so every layer in it sees the same bytes.

    A new call opens a new scope and reads the files again.
    """
    if _SCOPE.get() is not None:
        yield
        return
    token = _SCOPE.set({})
    try:
        yield
    finally:
        _SCOPE.reset(token)


def image(path):
    """The exact bytes of a quiescent SQLite file, or None when it cannot be reused safely."""
    path = Path(path)
    seen = _SCOPE.get()
    if seen is None:
        return _read_image(path)
    if path not in seen:
        seen[path] = _read_image(path)
    return seen[path]


def sha(raw):
    """SHA-256 of image bytes, computed once per scope."""
    seen = _SCOPE.get()
    if seen is None:
        return hashlib.sha256(raw).digest()
    held = seen.get(("sha", id(raw)))
    if held is None or held[0] is not raw:
        held = seen[("sha", id(raw))] = (raw, hashlib.sha256(raw).digest())
    return held[1]


def _read_image(path):
    if not hasattr(sqlite3.Connection, "serialize") or not hasattr(sqlite3.Connection, "deserialize"):
        return None
    try:
        if not path.is_file() or path.stat().st_size > _LIMIT_BYTES:
            return None
        for suffix in ("-journal", "-wal"):
            side = Path(str(path) + suffix)
            if side.exists() and side.stat().st_size:
                return None
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            if db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                return None
            raw = db.serialize()
        if len(raw) < 100 or len(raw) > _LIMIT_BYTES or raw[24:28] != raw[92:96]:
            return None
        return raw
    except (OSError, sqlite3.Error, OverflowError, MemoryError):
        return None


def memory_database(raw):
    """A private, read-only in-memory copy of exactly these bytes."""
    conn = forgiving(sqlite3.connect(":memory:"))
    try:
        conn.deserialize(raw)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchall()
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def get(key):
    with _LOCK:
        blob = _MEMO.get(key)
        if blob is None:
            return None
        _MEMO.move_to_end(key)
    # Only blobs created below are deserialized. Callers can freely mutate their copy.
    return pickle.loads(blob)


def put(key, value):
    blob = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    if len(blob) > _BUDGET_BYTES:
        return
    with _LOCK:
        _MEMO[key] = blob
        _MEMO.move_to_end(key)
        while len(_MEMO) > 512 or sum(map(len, _MEMO.values())) > _BUDGET_BYTES:
            _MEMO.popitem(last=False)

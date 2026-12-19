"""Append-only daily notes and immutable briefing snapshots in daily.sqlite3.

Separate from the research journal and the offline preview. Does not check
whether a profile exists. notes() is the latest row per profile, kind and key;
older rows remain stored. A repeated briefing operation returns its first snapshot.
publish stores items built from those notes in the same write.
"""

import json
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from kit.store import clean, encode, now

_DB = "daily.sqlite3"
_KINDS = frozenset({"priority", "preference", "correction"})
_PRIORITIES = frozenset({"high", "normal", "low", "paused"})
_PROFILE_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_NOTE_SQL = "SELECT seq, operation_id, profile_id, kind, key, value, created FROM notes"
_BRIEF_SQL = "SELECT briefing_id, operation_id, items, notes, created, previous_id FROM briefings"
_NOTES = """
CREATE TABLE IF NOT EXISTS notes (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_id TEXT NOT NULL UNIQUE,
    profile_id TEXT,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    created TEXT NOT NULL
)
"""
_BRIEFINGS = """
CREATE TABLE IF NOT EXISTS briefings (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    briefing_id TEXT NOT NULL UNIQUE,
    operation_id TEXT NOT NULL UNIQUE,
    items TEXT NOT NULL,
    notes TEXT NOT NULL,
    created TEXT NOT NULL,
    previous_id TEXT
)
"""


def remember(state, *, operation_id, kind, key, value, profile_id=None):
    operation_id = _operation_id(operation_id)
    kind = _kind(kind)
    profile_id = _profile_id(profile_id, kind)
    key = _note_key(key, kind)
    value = _note_value(value, kind)
    with _write(state) as db:
        saved = _find_note(db, operation_id)
        if saved is not None:
            if (saved["kind"], saved["key"], saved["value"], saved["profile_id"]) != (kind, key, value, profile_id):
                raise ValueError("Conflicting operation ID.")
            return saved
        created = now()
        cursor = db.execute(
            "INSERT INTO notes(operation_id, profile_id, kind, key, value, created) VALUES (?,?,?,?,?,?)",
            (operation_id, profile_id, kind, key, value, created),
        )
        return _note((cursor.lastrowid, operation_id, profile_id, kind, key, value, created))


def notes(state):
    path = _readable(state)
    if path is None:
        return []
    with closing(_read_only(path)) as db:
        if not _has(db, "notes"):
            return []
        return _latest_notes(db)


def paused_profile_ids(state):
    """Profiles whose latest priority note is paused."""
    latest = {}
    for note in notes(state):
        if note["kind"] == "priority" and note["profile_id"]:
            latest.setdefault(note["profile_id"], note["value"])
    return {profile_id for profile_id, value in latest.items() if value == "paused"}


def save_briefing(state, *, operation_id, items, notes):
    operation_id = _operation_id(operation_id)
    stored_items = _json_list(items, "items")
    stored_notes = _json_list(notes, "notes")
    with _write(state) as db:
        saved = _find_briefing(db, operation_id)
        if saved is not None:
            return saved
        return _insert_briefing(db, operation_id, stored_items, stored_notes)


def publish(state, *, operation_id, build_items, context=None):
    """Save items built from the current notes in the same write.

    A repeated operation_id returns the saved snapshot and does not call
    build_items. Otherwise build_items(notes) runs once under the write lock.
    It must return a list and must not write daily.sqlite3. Failure rolls back.
    """
    operation_id = _operation_id(operation_id)
    if not callable(build_items):
        raise ValueError("Supply a callable for build_items.")
    with _write(state) as db:
        saved = _find_briefing(db, operation_id)
        if saved is None:
            stored_notes = _json_list(_latest_notes(db), "notes")
            items = build_items(json.loads(stored_notes))
            saved = _insert_briefing(db, operation_id, _json_list(items, "items"), stored_notes)
            if context is not None:
                db.execute("CREATE TABLE IF NOT EXISTS briefing_context (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
                db.execute("INSERT INTO briefing_context VALUES (?,?)", (saved["briefing_id"], encode(clean(context()))))
        if context is not None and _has(db, "briefing_context"):
            def stored(key):
                row = db.execute("SELECT data FROM briefing_context WHERE id=?", (key,)).fetchone()
                return json.loads(row[0]) if row else None
            current = stored(saved["briefing_id"])
            if current and current != stored(saved["previous_id"]):
                saved["reflection"] = current
        return saved


def briefing(state, briefing_id=None):
    if briefing_id is not None and not isinstance(briefing_id, str):
        raise ValueError("Invalid briefing ID.")
    path = _readable(state)
    if path is None:
        return None
    with closing(_read_only(path)) as db:
        if not _has(db, "briefings"):
            return None
        if briefing_id is None:
            row = db.execute(_BRIEF_SQL + " ORDER BY seq DESC LIMIT 1").fetchone()
        else:
            row = db.execute(_BRIEF_SQL + " WHERE briefing_id=?", (briefing_id,)).fetchone()
    return _briefing(row) if row else None


def by_operation(state, operation_id):
    operation_id = _operation_id(operation_id)
    path = _readable(state)
    if path is None:
        return None
    with closing(_read_only(path)) as db:
        if not _has(db, "briefings"):
            return None
        row = db.execute(_BRIEF_SQL + " WHERE operation_id=?", (operation_id,)).fetchone()
    return _briefing(row) if row else None


def _note(row):
    seq, operation_id, profile_id, kind, key, value, created = row
    return {
        "operation_id": operation_id,
        "kind": kind,
        "key": key,
        "value": value,
        "profile_id": profile_id,
        "seq": seq,
        "created": created,
    }


def _briefing(row):
    briefing_id, operation_id, items, notes, created, previous_id = row
    return {
        "briefing_id": briefing_id,
        "operation_id": operation_id,
        "items": json.loads(items),
        "notes": json.loads(notes),
        "created": created,
        "previous_id": previous_id,
    }


def _operation_id(value):
    if not isinstance(value, str) or "\x00" in value or not value.strip() or len(value) > 128:
        raise ValueError("Supply an operation ID of 1 to 128 characters and reuse it on retries.")
    return value


def _kind(value):
    if value not in _KINDS:
        raise ValueError("kind must be priority, preference, or correction.")
    return value


def _profile_id(value, kind):
    if value is None:
        if kind == "priority":
            raise ValueError("Priority requires profile_id.")
        return None
    if not isinstance(value, str) or len(value) > 64 or _PROFILE_ID.fullmatch(value) is None:
        raise ValueError("Use an ID of up to 64 lowercase letters, digits, and hyphen-separated words.")
    return value


def _note_key(value, kind):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Supply text for key.")
    if kind == "priority":
        if value != "priority":
            raise ValueError("Priority notes use the key 'priority'.")
        return value
    cleaned = clean(value).strip()
    if not cleaned:
        raise ValueError("Supply nonblank text for key.")
    return cleaned


def _note_value(value, kind):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Supply text for value.")
    if kind == "priority":
        if value not in _PRIORITIES:
            raise ValueError("Priority value must be high, normal, low, or paused.")
        return value
    cleaned = clean(value).strip()
    if not cleaned:
        raise ValueError("Supply nonblank text for value.")
    return cleaned


def _json_list(value, label):
    if not isinstance(value, list):
        raise ValueError(f"Supply a list for {label}.")
    try:
        return encode(clean(value))
    except (TypeError, ValueError):
        raise ValueError(f"Invalid {label}.") from None


def _find_note(db, operation_id):
    row = db.execute(_NOTE_SQL + " WHERE operation_id=?", (operation_id,)).fetchone()
    return _note(row) if row else None


def _find_briefing(db, operation_id):
    row = db.execute(_BRIEF_SQL + " WHERE operation_id=?", (operation_id,)).fetchone()
    return _briefing(row) if row else None


def _latest_notes(db):
    rows = db.execute(
        _NOTE_SQL + " WHERE seq IN (SELECT MAX(seq) FROM notes GROUP BY profile_id, kind, key) ORDER BY seq"
    ).fetchall()
    return [_note(row) for row in rows]


def _insert_briefing(db, operation_id, stored_items, stored_notes):
    previous = db.execute("SELECT briefing_id FROM briefings ORDER BY seq DESC LIMIT 1").fetchone()
    briefing_id = uuid.uuid4().hex
    created = now()
    previous_id = previous[0] if previous else None
    db.execute(
        """INSERT INTO briefings(briefing_id, operation_id, items, notes, created, previous_id)
           VALUES (?,?,?,?,?,?)""",
        (briefing_id, operation_id, stored_items, stored_notes, created, previous_id),
    )
    return _briefing((briefing_id, operation_id, stored_items, stored_notes, created, previous_id))


def _has(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _directory(state, *, write):
    try:
        path = Path(state)
    except TypeError:
        raise ValueError("state must be an existing directory.") from None
    if path.exists() and not path.is_dir():
        raise ValueError("state must be an existing directory.")
    if path.is_dir():
        return path
    if write:
        path.mkdir(parents=True, exist_ok=True)
        return path
    return None


def _database(directory):
    path = directory / _DB
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Refusing to open daily.sqlite3.")
    return path


def _readable(state):
    directory = _directory(state, write=False)
    if directory is None:
        return None
    path = _database(directory)
    return path if path.is_file() else None


@contextmanager
def _write(state):
    path = _database(_directory(state, write=True))
    with closing(sqlite3.connect(path, timeout=30)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(_NOTES)
        db.execute(_BRIEFINGS)
        yield db


def _read_only(path):
    return sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)

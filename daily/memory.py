"""Append-only daily notes and immutable briefing snapshots in daily.sqlite3.

Separate from the research journal and the offline preview. Does not check
whether a profile exists. notes() is the latest row per profile, kind and key;
older rows remain stored. Each owner and workspace that the host names has a file
of its own, see kit.identity. A repeated briefing operation returns its first snapshot.
publish stores items built from those notes in the same write.

A person can also forget a note, see graph/personal.py. Then all its versions and its copies in briefings go, and what stays is a
mark without text that keeps a repeated request from bringing it back.
"""

from hashlib import sha256
import json
import re
import secrets
import sqlite3
import uuid
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from kit import gate, identity
from kit.store import MALFORMED, Unreadable, clean, digest, encode, forgiving, loads, now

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
# Beside the notes, so that a note and what belongs to it change and vanish together. Earlier versions do not look at these tables.
_ASIDE = ("CREATE TABLE IF NOT EXISTS note_marks (seq INTEGER PRIMARY KEY, salt TEXT NOT NULL, said_by TEXT, reported_by TEXT, confirmed INTEGER, about TEXT, request TEXT)",
          "CREATE TABLE IF NOT EXISTS note_words (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL)",  # The kind that was asked for, where the item has the other one.
          "CREATE TABLE IF NOT EXISTS forgotten (operation_sha256 TEXT PRIMARY KEY, at TEXT NOT NULL, seq INTEGER, version TEXT)")

STORE, SCHEMA = "memory.sqlite3", 1
IN_CHAT, AT_HOST = 1, 2  # Where the person confirmed a note, 0 for nowhere.
MODES = ("temporary", "manual", "suggest", "automatic")
TEMPORARY = "Personal memory is off in temporary mode, or its setting cannot be read. Nothing personal is shown here, except whether an idea has priority or is paused."
UNFINISHED = "A forgetting is unfinished: its text can still be in {}. Each call tries again."


class MemoryProblem(ValueError):
    """A refusal with a code. Its text never repeats what a person wrote."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _look(state):
    """(settings, IDs of the items being forgotten, files that could not be changed for it), see graph/personal.py."""
    found, leaving, files = {}, set(), set()
    path = None if gate.configured() or _directory(state, write=False) is None else identity.personal(state) / STORE
    try:
        if path is not None and (path.exists() or path.is_symlink()):
            if path.is_symlink() or not path.is_file():
                raise MemoryProblem("storage_unavailable", "Refusing to open memory.sqlite3.")
            with closing(existing(path)) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] > SCHEMA:
                    raise MemoryProblem("storage_unavailable", "A newer version of Jarvis wrote the personal memory. Use that version.")
                if _has(db, "settings"):
                    found = dict(db.execute("SELECT name, value FROM settings"))
                if _has(db, "operations"):
                    for item_id, data in db.execute("SELECT item_id, data FROM operations WHERE outcome IS NULL AND action IN ('forget', 'dismiss')"):
                        leaving.add(item_id)
                        with suppress(*MALFORMED):  # The item stays hidden all the same.
                            files.update(loads(data).get("left") or ())
        highest, mode = found.get("highest", "suggest"), found.get("mode", "suggest")
        return {"mode": MODES[min(MODES.index(mode), MODES.index(highest))], "highest_mode": highest}, leaving, files
    except MemoryProblem:
        raise
    except (sqlite3.Error, OSError, ValueError):
        raise MemoryProblem("storage_unavailable", "The setting for personal memory cannot be read.") from None


def settings(state):
    """The mode in force and the highest one the person allows."""
    return _look(state)[0]


def unfinished(state):
    """Two sentences if a forgetting is not finished, else an empty text."""
    _, leaving, files = _look(state)
    return UNFINISHED.format(", ".join(sorted(files)) or "a file of the personal memory") if leaving else ""


def private(state):
    """Why nothing personal may be shown now, or an empty text. A setting that cannot be read counts as a reason."""
    try:
        found = unfinished(state)
        return TEMPORARY if settings(state)["mode"] == "temporary" else found and f"{found} Until then nothing personal is shown here, except whether an idea has priority or is paused."
    except MemoryProblem:
        return TEMPORARY


def remember(state, *, operation_id, kind, key, value, profile_id=None):
    operation_id = _operation_id(operation_id)
    kind = _kind(kind)
    profile_id = _profile_id(profile_id, kind)
    key = _note_key(key, kind)
    value = _note_value(value, kind)
    if settings(state)["mode"] == "temporary":
        raise MemoryProblem("mode_refuses", "Temporary mode saves nothing about the person. They can choose another mode first.")
    _refuse_leaving(state, profile_id, kind, key)
    with _write(state) as db:
        _refuse_forgotten(db, operation_id)
        saved = _find_note(db, operation_id)
        if saved is not None:
            if _asked(db).get(saved["seq"], saved["kind"]) != kind or (saved["key"], saved["value"], saved["profile_id"]) != (key, value, profile_id):
                raise ValueError("Conflicting operation ID.")
            return saved
        return _insert_note(db, operation_id, _kind_there(db, profile_id, kind, key), key, value, profile_id, asked=kind)


def notes(state):
    """In temporary mode, or while a forgetting is unfinished, only the priorities, which are a state of the research agenda."""
    return shown(state, _all_notes(state))


def shown(state, found):
    """Those of the notes that may be shown now."""
    if not found or not private(state):
        return found
    try:
        leaving = _look(state)[1]
    except MemoryProblem:
        leaving = set()
    return [note for note in found if note["kind"] == "priority" and note_id(note["profile_id"], note["kind"], note["key"]) not in leaving]


def _all_notes(state):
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
    for note in _all_notes(state):
        if note["kind"] == "priority" and note["profile_id"]:
            latest.setdefault(note["profile_id"], note["value"])
    return {profile_id for profile_id, value in latest.items() if value == "paused"}


def unsure_ideas(state, ideas):
    """Those of the ideas that a priority note which cannot be read may have paused. One that names none of them may be about any."""
    named, known, nameless = {}, {}, 0
    for note in _all_notes(state):
        lost, idea = "unreadable" in note, note["profile_id"]
        if note["kind"] in _WISH or lost and note["kind"] != "priority" and note["key"] not in ("priority", ""):
            continue
        if not isinstance(idea, str) or not _PROFILE_ID.fullmatch(idea) or not (Path(state) / "profiles" / idea).is_dir():
            nameless = max(nameless, note["seq"])
        else:
            (named if lost else known)[idea] = note["seq"]
    return {idea for idea in ideas if max(named.get(idea, 0), nameless) > known.get(idea, 0)}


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
            items = build_items(loads(stored_notes))
            saved = _insert_briefing(db, operation_id, _json_list(items, "items"), stored_notes)
            if context is not None:
                db.execute("CREATE TABLE IF NOT EXISTS briefing_context (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
                db.execute("INSERT INTO briefing_context VALUES (?,?)", (saved["briefing_id"], encode(clean(context()))))
        if context is not None and _has(db, "briefing_context"):
            def stored(key):
                row = db.execute("SELECT data FROM briefing_context WHERE id=?", (key,)).fetchone()
                try:
                    return loads(row[0]) if row else None
                except MALFORMED:
                    saved["unreadable"] = [{"record": "research review", "what": "The change of the research review that belongs to this briefing or the one before it cannot be read."}]
                    return None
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
        row = _by_id(db, _BRIEF_SQL, operation_id)
    return _briefing(row) if row else None


# ---------------------------------------------------------------- items that can be corrected and forgotten, for graph/personal.py

def note_id(profile_id, kind, key):
    """Survives a new value."""
    return "note:" + digest([profile_id, kind, key])[:32]


def without_id(names, gone):
    """IDs of records and items, where the ones for which gone is true make place for a random one. Each place gets its own, so that no two can be compared."""
    return ["forgotten:" + secrets.token_hex(16) if gone(name) else name for name in names]


def _own_id(note):
    """The item ID of a note. One whose name cannot be read is known by its number."""
    if "unreadable" in note and not (note["key"] and note["kind"] in _KINDS):
        return note_id(None, "unreadable", str(note["seq"]))
    return note_id(note["profile_id"], note["kind"], note["key"])


def damaged_version(*parts):
    """The version of an item that cannot be read, short enough for the sentence that names the item."""
    return "damaged-" + digest([repr(part) for part in parts])[:16]


def readable(*texts, or_none=False):
    """Whether all of these are texts that can be shown."""
    try:
        return all(text is None and or_none or isinstance(text, str) and text.encode() is not None for text in texts)
    except UnicodeError:
        return False


def origin_kept(found):
    """Whether this is who reported an item, as ``identity.origin`` gave it."""
    return isinstance(found, dict) and found.keys() == {"client", "model"} and readable(*found.values(), or_none=True)


def _note_ids(db):
    return {_own_id(note) for note in _latest_notes(db)}


def operation_digest(operation_id):
    return sha256(b"jarvis operation\0" + operation_id.strip().encode("utf-8", "surrogatepass")).hexdigest()


def _aside(db):
    for statement in _ASIDE:
        db.execute(statement)


def _insert_note(db, operation_id, kind, key, value, profile_id, *, said_by="person", confirmed=0, about=None, request=None, asked=None):
    created = now()
    seq = db.execute("INSERT INTO notes(operation_id, profile_id, kind, key, value, created) VALUES (?,?,?,?,?,?)",
                     (operation_id, profile_id, kind, key, value, created)).lastrowid
    _aside(db)
    origin = identity.origin()
    db.execute("INSERT INTO note_marks VALUES (?,?,?,?,?,?,?)", (seq, secrets.token_hex(16), said_by, encode({name: origin[name] for name in ("client", "model")}),
                                                                 confirmed, encode(about) if about else None, request))
    if asked not in (None, kind):
        db.execute("INSERT INTO note_words VALUES (?,?)", (seq, asked))
    return _note((seq, operation_id, profile_id, kind, key, value, created))


_WISH = ("preference", "correction")  # Two words for what the person wants under one key.


def _kind_there(db, profile_id, kind, key):
    """The kind under which this is saved. What stands under the same key and scope goes on with the new value, whichever of the two words is used,
    so that one item holds every text and forgetting it leaves nothing. Where an earlier version saved both, each goes on by itself."""
    if kind not in _WISH:
        return kind
    kinds = {found for found, in db.execute("SELECT DISTINCT kind FROM notes WHERE profile_id IS ? AND key=?", (profile_id, key))} & set(_WISH)
    return kind if kind in kinds or not kinds else kinds.pop()


def _asked(db):
    return dict(map(tuple, db.execute("SELECT seq, kind FROM note_words"))) if _has(db, "note_words") else {}


def corrections(state, found):
    """Those of the notes that correct something: items of that kind, and preferences whose present value was given as a correction."""
    path = _readable(state)
    if path is None:
        return []
    with closing(_read_only(path)) as db:
        asked = _asked(db)
    return [note for note in found if note["kind"] == "correction" or asked.get(note["seq"], "preference") != "preference"]


def _refuse_forgotten(db, operation_id):
    if _has(db, "forgotten") and db.execute("SELECT 1 FROM forgotten WHERE operation_sha256=?", (operation_digest(operation_id),)).fetchone():
        raise MemoryProblem("forgotten", "What this request saved was forgotten, so it is not saved again. Use a new operation ID if the person wants it back.")


def _refuse_leaving(state, profile_id, kind, key):
    if {note_id(profile_id, one, key) for one in (_WISH if kind in _WISH else (kind,))} & _look(state)[1]:
        raise MemoryProblem("storage_unavailable", "This note is still being forgotten, because a file could not be changed. Try again later.")


def _version(item_id, seq, salt):
    return digest([salt, item_id, seq])


def _marks(db):
    return {row[0]: row[1:] for row in db.execute("SELECT seq, salt, said_by, reported_by, confirmed, about, request FROM note_marks")} if _has(db, "note_marks") else {}


def _items(db):
    """(the current notes as items, {ID: version} of those that cannot be read). Notes of an earlier version get their random value here."""
    latest, marks = _latest_notes(db), _marks(db)
    new = [note["seq"] for note in latest if note["seq"] not in marks]
    if new:
        own = not db.in_transaction
        if own:
            db.execute("BEGIN IMMEDIATE")
        _aside(db)
        # The note may be forgotten by now, then it needs no value.
        db.executemany("INSERT OR IGNORE INTO note_marks(seq, salt) SELECT seq, ? FROM notes WHERE seq=?", [(secrets.token_hex(16), seq) for seq in new])
        if own:
            db.execute("COMMIT")
        latest, marks = _latest_notes(db), _marks(db)
    first = {tuple(row[:3]): row[3:] for row in db.execute("SELECT profile_id, kind, key, MIN(created), COUNT(*) FROM notes GROUP BY profile_id, kind, key")}
    found, damaged = [], {}
    for note in latest:
        if note["seq"] not in marks:  # Saved between the two reads by an earlier version.
            continue
        salt, said_by, by, confirmed, about, _ = marks[note["seq"]]
        item_id, own = _own_id(note), [f"idea:{note['profile_id']}"] if note["profile_id"] else []
        try:
            about, by = loads(about) if about is not None else own, loads(by) if by is not None else {"client": None, "model": None}
            sound = ("unreadable" not in note and readable(salt) and said_by in (None, "person", "model") and confirmed in (None, 0, IN_CHAT, AT_HOST)
                     and isinstance(about, list) and readable(*about) and origin_kept(by))
        except MALFORMED:
            sound = False
        if not sound:
            damaged[item_id] = damaged_version(item_id, note["seq"])
            continue
        since, count = first[note["profile_id"], note["kind"], note["key"]]
        found.append({"item_id": item_id, "version": _version(item_id, note["seq"], salt), "kind": note["kind"], "key": note["key"], "value": note["value"],
                      "about": about, "relation": None, "start": None, "end": None, "status": "active", "said_by": said_by or "person",
                      "confirmed_by_person": bool(confirmed) and said_by == "model", "confirmed_at_host": confirmed == AT_HOST, "reported_by": by, "source": None,
                      "created_at": since if isinstance(since, str) else note["created"], "updated_at": note["created"], "earlier": count - 1})
    return found, damaged


def note_parts(state):
    """(items, {ID: version} of the notes that cannot be read)"""
    path = _readable(state)
    if path is None:
        return [], {}
    with closing(existing(path)) as db:
        return _items(db) if _has(db, "notes") else ([], {})


def note_items(state):
    return note_parts(state)[0]


def note_operation(state, operation_id):
    """(request digest, item ID) of the note that an operation saved, or None. Refuses one that was forgotten.
    The digest is empty if the request named something that was forgotten since."""
    path = _readable(state)
    if path is None:
        return None
    with closing(existing(path)) as db:
        _refuse_forgotten(db, operation_id)
        note = _find_note(db, operation_id) if _has(db, "notes") else None
        return note and (_marks(db).get(note["seq"], (None,) * 6)[5], _own_id(note))


def note_versions(state):
    """{item ID: every text the note ever had, oldest first}"""
    path = _readable(state)
    if path is None:
        return {}
    found = {}
    with closing(existing(path)) as db:
        marks = _marks(db)
        for note in map(_note, db.execute(_NOTE_SQL + " ORDER BY seq")) if _has(db, "notes") else ():
            said_by = marks.get(note["seq"], (None, None))[1] or "person"
            said_by = said_by if said_by in ("person", "model") else None
            found.setdefault(_own_id(note), []).append({"value": note["value"], "at": note["created"], "said_by": said_by})
    return found


def save_note(state, operation_id, kind, key, value, profile_id=None, *, request, said_by, confirmed=0, about=None, item_id=None, version=None, by_model=False):
    """Save a value for graph/personal.py. Returns (item ID, whether it was saved before). With a version, only over exactly that one.
    With by_model, returns None if the key has a value that the person said or confirmed."""
    operation_id, kind = _operation_id(operation_id), _kind(kind)
    profile_id, key, value = _profile_id(profile_id, kind), _note_key(key, kind), _note_value(value, kind)
    _refuse_leaving(state, profile_id, kind, key)
    with _write(state) as db:
        _refuse_forgotten(db, operation_id)
        saved = _find_note(db, operation_id)
        asked, kind = kind, saved["kind"] if saved is not None else _kind_there(db, profile_id, kind, key)
        own = note_id(profile_id, kind, key)
        if saved is not None:
            if _marks(db).get(saved["seq"], (None,) * 6)[5] not in (request, ""):
                raise MemoryProblem("operation_conflict", "This operation ID was used for a different request.")
            return own, True
        if version is not None:
            _same_version(db, item_id, version)
        if by_model:
            current, marks = next((note for note in _latest_notes(db) if note_id(note["profile_id"], note["kind"], note["key"]) == own), None), _marks(db)
            if current is not None and (current["seq"] not in marks or marks[current["seq"]][1] != "model" or marks[current["seq"]][3]):
                return None
        there = _note_ids(db) | {own}  # A note that this one is about may have been forgotten since it was read.
        kept = without_id(about or [], lambda name: name.startswith("note:") and name not in there)
        _insert_note(db, operation_id, kind, key, value, profile_id, said_by=said_by, confirmed=confirmed, about=kept, request=request if kept == (about or []) else "", asked=asked)
        return own, False


def _same_version(db, item_id, version):
    found, damaged = _items(db)
    current = {**{item["item_id"]: item["version"] for item in found}, **damaged}.get(item_id)
    if current is None:
        raise MemoryProblem("unknown_item", "No such item exists now.")
    if current != version:
        raise MemoryProblem("changed", "The item changed since it was read. Read it again before you decide.")


def erase_note(state, item_id, version):
    """Erase every version of a note and its copies in saved briefings. Does nothing if exactly this was done before."""
    if _readable(state) is None:
        return
    with _write(state) as db:
        _aside(db)
        if db.execute("SELECT 1 FROM forgotten WHERE version=?", (version,)).fetchone():
            return
        _same_version(db, item_id, version)
        rows = [(row[0], str(row[1]), *row[2:5]) for row in db.execute(_NOTE_SQL).fetchall() if _own_id(_note(row)) == item_id]
        for seq, operation_id, *_ in rows:
            # An earlier version can have saved a forgotten request again, and two IDs can differ by spaces only. A mark in use stays.
            mark = operation_digest(operation_id)
            if db.execute("SELECT 1 FROM forgotten WHERE operation_sha256=? AND seq IS NOT NULL", (mark,)).fetchone():
                mark = secrets.token_hex(32)
            db.execute("INSERT OR REPLACE INTO forgotten VALUES (?,?,?,?)", (mark, now(), seq, version))
            db.execute("DELETE FROM notes WHERE seq=?", (seq,))
            db.execute("DELETE FROM note_marks WHERE seq=?", (seq,))
            db.execute("DELETE FROM note_words WHERE seq=?", (seq,))
        for seq, about in db.execute("SELECT seq, about FROM note_marks WHERE about IS NOT NULL").fetchall():
            if item_id not in str(about):
                continue
            try:
                kept = encode(without_id(loads(about), item_id.__eq__))
            except MALFORMED:
                kept = ""  # It stays one that cannot be read, without the ID.
            db.execute("UPDATE note_marks SET about=?, request='' WHERE seq=?", (kept, seq))  # The digest of that request would confirm a guess of the ID, which is a digest itself.
        _erase_copies(db, *rows[0][2:], {row[0] for row in rows})


def _erase_copies(db, profile_id, kind, key, numbers):
    for seq, items, copies in db.execute("SELECT seq, items, notes FROM briefings").fetchall():
        try:
            kept = encode([note for note in loads(copies) if (note["profile_id"], note["kind"], note["key"]) != (profile_id, kind, key) and note.get("seq") not in numbers])
        except MALFORMED + (ValueError,):
            kept = "[]"  # No version can show damaged notes, but the text may be in them.
        ranked = items
        if kind == "priority":
            try:
                ranked = encode([{**item, "priority": "normal"} if item.get("profile_id") == profile_id and "priority" in item else item for item in loads(items)])
            except MALFORMED + (ValueError,):
                ranked = "[]"
        if (kept, ranked) != (copies, items):
            db.execute("UPDATE briefings SET items=?, notes=? WHERE seq=?", (ranked, kept, seq))


def close_marks(state, unfinished):
    """Keep only the operation and the time of what was forgotten, except where the work is not finished."""
    if _readable(state) is not None:
        with _write(state) as db:
            _aside(db)
            db.execute(f"UPDATE forgotten SET seq=NULL, version=NULL WHERE version IS NOT NULL AND version NOT IN ({','.join('?' * len(unfinished))})", unfinished)


def forgotten_notes(state):
    """Numbers of the notes being erased, which reviews name as their source."""
    path = _readable(state)
    if path is None:
        return []
    with closing(existing(path)) as db:
        return [row[0] for row in db.execute("SELECT seq FROM forgotten WHERE seq IS NOT NULL ORDER BY seq")] if _has(db, "forgotten") else []


def existing(path):
    """Open a database that exists, able to finish what a stopped process left half written. Deleted text is overwritten."""
    gate.entered()
    db = forgiving(sqlite3.connect(Path(path).absolute().as_uri() + "?mode=rw", uri=True, timeout=30, isolation_level=None))
    try:
        db.execute("PRAGMA secure_delete=ON")
    except BaseException:
        db.close()
        raise
    return db


def compact(path):
    """Write the file anew. Rows that moved between pages can leave copies in the unused part of a page, also from earlier versions."""
    with closing(existing(path)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("VACUUM")
        if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:  # Does nothing without a write-ahead log.
            raise sqlite3.OperationalError("The write-ahead log is in use.")


def _note(row):
    seq, operation_id, profile_id, kind, key, value, created = row
    if not (all(isinstance(text, str) for text in (operation_id, kind, key, value, created)) and isinstance(profile_id, str | None)
            and kind in _KINDS and (kind != "priority" or profile_id and key == "priority" and value in _PRIORITIES)):
        # Leaving it out would bring back what it replaced, for example make a paused idea active, and tell nobody.
        words = {name: text if isinstance(text, str) else None for name, text in (("operation_id", operation_id), ("kind", kind), ("key", key), ("profile_id", profile_id), ("created", created))}
        return {**words, "kind": words["kind"] or "unreadable", "key": words["key"] or "", "value": "", "seq": seq,
                "unreadable": "This note cannot be read, so it has no effect. Ask the person for it and save it again."}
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
    try:
        items, notes = loads(items), loads(notes)
        if not all(isinstance(text, str) for text in (briefing_id, operation_id, created)) or not isinstance(previous_id, str | None) or not (
                isinstance(items, list) and isinstance(notes, list)):
            raise TypeError
    except MALFORMED:
        raise Unreadable("This saved briefing cannot be read. Request a new one with a new operation_id. Nothing may rely on the old one.") from None
    return {
        "briefing_id": briefing_id,
        "operation_id": operation_id,
        "items": items,
        "notes": notes,
        "created": created,
        "previous_id": previous_id,
    }


def _operation_id(value):
    if not isinstance(value, str) or "\x00" in value or not value.strip() or len(value.strip()) > 128:
        raise ValueError("Supply an operation ID of 1 to 128 characters and reuse it on retries.")
    return value.strip()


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


def _by_id(db, query, operation_id):
    """The row that this operation saved. Earlier versions kept spaces at the ends."""
    found = db.execute(query + " WHERE operation_id=?", (operation_id,)).fetchone()
    if found:
        return found
    names = db.execute("SELECT operation_id FROM " + query.rpartition(" ")[2])  # The IDs only: a briefing can be large.
    old = next((name for name, in names if name.strip() == operation_id.strip()), None)
    return db.execute(query + " WHERE operation_id=?", (old,)).fetchone() if old else None


def _find_note(db, operation_id):
    row = _by_id(db, _NOTE_SQL, operation_id)
    return _note(row) if row else None


def _find_briefing(db, operation_id):
    row = _by_id(db, _BRIEF_SQL, operation_id)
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
    gate.entered()
    path = identity.personal(directory) / _DB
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
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(forgiving(sqlite3.connect(path, timeout=30))) as db, db:
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        db.execute(_NOTES)
        db.execute(_BRIEFINGS)
        yield db


def _read_only(path):
    gate.entered()
    return forgiving(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=30))

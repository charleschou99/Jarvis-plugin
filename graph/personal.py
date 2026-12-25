"""What a person can see, correct and forget: notes, questions, excerpts of chats, links and suggestions.

Preferences, priorities and corrections live in ``daily.sqlite3``, conversations of reviews in ``reflection.sqlite3``, the rest and all
suggestions in ``memory.sqlite3`` of the owner's folder, see ``kit/identity.py``. Nothing here is evidence or permission.

Every change returns ``{"item": item or None, "outcome": text, "replayed": bool}``. ``forget`` adds ``not_reached`` (texts) and ``also_in``
(IDs of other items with the same text), ``set_mode`` adds ``settings``. Outcomes: suggested, saved, linked, confirmed, dismissed,
corrected, forgotten, deleted, set.

Whose words an item holds: ``said_by`` person; ``said_by`` model and ``confirmed_by_person``; ``status`` suggested, so still waiting; else a
model's own, saved in automatic mode, or for the kind conversation given to a review by a client. Give ``at_host=True`` only when the person acts at the host. In temporary mode ``items`` is empty.

Several databases cannot change together. So the intention is saved first, every step can be repeated, and the next call finishes what a
stopped process left. What stays of a forgotten item are the operations as digests of their IDs, and their times. The ID of a note is a digest
that could be guessed, so it goes as well: where a link or another item named it, ``forgotten:<random>`` takes its place.
"""
from contextlib import closing, contextmanager, suppress
from datetime import date
from functools import wraps
import json
import re
import secrets
import sqlite3

from daily import lessons, memory, reflection
from daily.memory import MODES, MemoryProblem
from graph import query
from kit import gate, identity, profiles
from kit.store import MALFORMED, clean, digest, encode, forgiving, loads, now

NOTES = ("preference", "correction", "priority")
KINDS = (*NOTES, "excerpt", "summary", "question")
LOW_RISK = frozenset({"language", "units", "number_format", "date_format", "time_zone", "answer_length", "detail_level", "chart_style"})
RELATIONS = ("related_to", "may_explain", "may_contradict", "question_about", "follow_up_of", "note_about")
_ITEMS = "SELECT rowid AS place, * FROM items"
NODE = re.compile(r"(study|decision|conclusion|job|formula|note|memory|review|forgotten):[0-9a-f]{32}|experiment:[0-9a-f]{32}/[1-9][0-9]{0,5}|"
                  r"idea:(?=.{1,64}$)[a-z0-9]+(-[a-z0-9]+)*|(lesson|dataset|method|market):[A-Za-z0-9_][A-Za-z0-9_.:@+-]{0,127}|discovery:[0-9a-f]{32}/[A-Za-z0-9._-]{1,100}")
LAYOUT = re.compile(r"[a-z0-9-]{1,40}")
SHORT, LONG, KEY = 1000, 4000, 200
MOST_ITEMS, MOST_WAITING, MOST_LAYOUTS, MOST_PLACES, MOST_TEXTS = 2000, 200, 50, 1000, 100
NOT_REACHED = (
    "Chats with a model, and what a client or model provider keeps of them. A new request can bring the text in again.",
    "Backups and earlier versions of the files, and deleted blocks on the disk.",
    "Copies made by import-notes: the notes of the unnamed owner, and the folder that was set aside.",
    "Research records, such as ideas, briefs, conclusions and job objectives, also where they repeat the text.",
    "Notes written on a lesson decision, and other items that say the same.")
GONE = "What this request made was forgotten or dismissed, so it is not made again. Use a new operation ID if the person wants it back."
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS items (item_id TEXT PRIMARY KEY, salt TEXT NOT NULL, kind TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, about TEXT NOT NULL,
       relation TEXT, start TEXT, "end" TEXT, status TEXT NOT NULL, said_by TEXT NOT NULL, confirmed INTEGER NOT NULL, reported_by TEXT NOT NULL, source TEXT,
       created_at TEXT NOT NULL, updated_at TEXT NOT NULL, text_at TEXT NOT NULL, earlier TEXT NOT NULL)""",
    # No outcome yet: an intention that is not finished, which data describes. No request digest: the item is gone.
    # An empty one: the request named a note that is gone, so it is known by its ID and action only.
    "CREATE TABLE IF NOT EXISTS operations (operation_sha256 TEXT PRIMARY KEY, request_sha256 TEXT, action TEXT NOT NULL, item_id TEXT, outcome TEXT, data TEXT, at TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS layouts (name TEXT PRIMARY KEY, value TEXT NOT NULL)")


def _guarded(function):
    """No error repeats what a person wrote, and a database error never looks like success."""
    @wraps(function)
    def call(state, *given, **named):
        if gate.configured():
            raise MemoryProblem("mode_refuses", "Personal memory of this kind is switched off under an access policy.")
        try:
            return function(state, *given, **named)
        except (MemoryProblem, identity.IdentityError):
            raise
        except (sqlite3.Error, OSError, ValueError, RecursionError):
            raise MemoryProblem("storage_unavailable", "Personal memory could not be read or written. Repeat the request with the same operation ID.") from None
    return call


# ---------------------------------------------------------------- memory.sqlite3

def _path(state):
    path = identity.personal(state) / memory.STORE
    if path.is_symlink() or path.exists() and not path.is_file():
        raise MemoryProblem("storage_unavailable", "Refusing to open memory.sqlite3.")
    return path


def _known(db):
    if db.execute("PRAGMA user_version").fetchone()[0] > memory.SCHEMA:
        raise MemoryProblem("storage_unavailable", "A newer version of Jarvis wrote the personal memory. Use that version.")


@contextmanager
def _write(state):
    gate.entered()
    path = _path(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(forgiving(sqlite3.connect(path, timeout=30, isolation_level=None))) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        db.execute("BEGIN IMMEDIATE")
        try:
            _known(db)
            for statement in _SCHEMA:
                db.execute(statement)
            db.execute(f"PRAGMA user_version={memory.SCHEMA}")
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise


def _rows(state, query, *given):
    path = _path(state)
    if not path.is_file():
        return []
    with closing(memory.existing(path)) as db:
        db.row_factory = sqlite3.Row
        _known(db)
        return db.execute(query, given).fetchall() if db.execute("SELECT 1 FROM sqlite_master WHERE name='operations'").fetchone() else []


def _item(row):
    shown = {name: row[name] for name in ("item_id", "kind", "key", "value", "relation", "start", "end", "status", "said_by", "created_at", "updated_at")}
    shown.update(about=loads(row["about"]), confirmed_by_person=bool(row["confirmed"]) and row["said_by"] == "model", confirmed_at_host=row["confirmed"] == memory.AT_HOST, reported_by=loads(row["reported_by"]),
                 source=loads(row["source"]) if row["source"] else None, earlier=len(loads(row["earlier"])))
    # The salt goes with the item, so that nobody can test a guess of its text against a version they kept.
    return {**shown, "version": digest([row["salt"], shown])}


def _kept(row):
    """The item, or None if a field of it no longer has the form it was written with."""
    try:
        item, earlier, source = _item(row), loads(row["earlier"]), loads(row["source"]) if row["source"] is not None else {"chat": "", "date": ""}
        texts = [row["item_id"], row["salt"], item["key"], item["value"], item["created_at"], item["updated_at"], row["text_at"], *item["about"], *source.values()]
        for one in earlier:
            texts += one["value"], one["at"], one["said_by"]
        link = item["kind"] == "link"
        sound = (memory.readable(*texts) and NODE.fullmatch(row["item_id"]) and item["kind"] in (*KINDS, "link") and item["status"] in ("active", "suggested")
                 and item["said_by"] in ("person", "model") and row["confirmed"] in (0, memory.IN_CHAT, memory.AT_HOST) and isinstance(item["about"], list) and isinstance(earlier, list)
                 and source.keys() == {"chat", "date"} and memory.origin_kept(item["reported_by"])
                 and (memory.readable(item["start"], item["end"]) and item["relation"] in RELATIONS if link else item["start"] is item["end"] is item["relation"] is None))
        return item if sound else None
    except MALFORMED + (ValueError,):
        return None


def _name_of(row):
    """The ID of an item. One that lost it is called by its place in the file, so that it can be forgotten all the same."""
    name = row["item_id"]
    return name if isinstance(name, str) and name.startswith("memory:") and NODE.fullmatch(name) else "memory:" + digest(["without an ID", row["place"]])[:32]


def _version(row):
    item = _kept(row)
    return item["version"] if item else memory.damaged_version(*tuple(row)[1:])


def _by():
    found = identity.origin()
    return {name: found[name] for name in ("client", "model")}


def _pending(db):
    return {row["item_id"] for row in db.execute("SELECT item_id FROM operations WHERE outcome IS NULL")}


# ---------------------------------------------------------------- what is there

def _parts(state):
    """(every item except the ones on their way out, the files that cannot be read, {ID: version} of the items that cannot be read)"""
    # First where suggestions come from, then where they go to: one that moves in between is seen twice, not missed.
    found, away, damaged = {}, [], {}
    for row in _rows(state, _ITEMS):
        name, item = _name_of(row), _kept(row)
        if item is not None and name == row["item_id"]:
            found[name] = item
        else:
            damaged[name] = _version(row)
    for name, call in (("daily.sqlite3", memory.note_parts), ("reflection.sqlite3", lambda state: (reflection.conversation_items(state), reflection.broken_conversations(state)))):
        try:
            whole, broken = call(state)
            found.update((item["item_id"], item) for item in whole)
            damaged.update(broken)
        except MALFORMED + (sqlite3.Error, OSError, ValueError):
            away.append(name)
    leaving = {row["item_id"] for row in _rows(state, "SELECT item_id FROM operations WHERE outcome IS NULL")}
    return {name: item for name, item in found.items() if name not in leaving}, away, {name: version for name, version in damaged.items() if name not in leaving}


def _refuse_unreadable(item_id, away, damaged=()):
    if item_id in damaged:
        raise MemoryProblem("storage_unavailable", "This item cannot be read. It can only be forgotten, with the version that the list of memory names under missing.")
    if {"note": "daily.sqlite3", "review": "reflection.sqlite3"}.get(item_id.partition(":")[0]) in away:
        raise MemoryProblem("storage_unavailable", "The file that holds this item cannot be read now.")


@_guarded
def unreadable(state):
    """What the list of items lacks now, one sentence for each file."""
    line, folder = "{} cannot be read now, so what it holds about the person is missing here.", identity.personal(state)
    blocked = [name for name in identity.PERSONAL if (folder / name).exists() and not (folder / name).is_file()]
    if memory.STORE in blocked:  # The mode is unknown as well.
        return [line.format(name) for name in blocked]
    if memory.settings(state)["mode"] == "temporary":
        return []
    settle(state)
    _, away, damaged = _parts(state)
    lines = [line.format(name) for name in dict.fromkeys([*away, *blocked])]
    lines += [f"The item {name} cannot be read whole, so it is left out here. Ask the person for it and save it again. To erase it, forget this item_id with the version {version}."
              for name, version in sorted(damaged.items())]
    unfinished = memory.unfinished(state)
    # Only these three are ever saved before they are done. Any other without an outcome is damaged.
    open_ones = {row["action"] for row in _rows(state, "SELECT action FROM operations WHERE outcome IS NULL")}
    if "confirm" in open_ones:
        lines.append("A suggestion that the person confirmed is not saved yet, so it is left out here. Each call tries again.")
    if open_ones - {"confirm", "forget", "dismiss"}:
        lines.append("An entry of memory.sqlite3 cannot be read, so the item it belongs to is missing here. Restore the state folder from a backup.")
    return [*lines, *([f"{unfinished} This answer leaves that item out."] if unfinished else [])]


@_guarded
def earlier(state, item_id):
    """The texts an item had before, oldest first."""
    if memory.settings(state)["mode"] == "temporary":
        return []
    found, away, damaged = _parts(state)
    if item_id not in found:
        _refuse_unreadable(str(item_id), away, damaged)
        raise MemoryProblem("unknown_item", "No such item exists now. It may have been forgotten.")
    return _texts(state, item_id)[:-1]


def _texts(state, item_id):
    """All texts of an item, the present one last."""
    if item_id.startswith("note:"):
        return memory.note_versions(state).get(item_id, [])
    row = next(iter(_rows(state, "SELECT * FROM items WHERE item_id=?", item_id)), None)
    if row is None:
        return [{"value": item["value"], "at": item["created_at"], "said_by": item["said_by"]} for item in reflection.conversation_items(state) if item["item_id"] == item_id]
    return [*loads(row["earlier"]), {"value": row["value"], "at": row["text_at"], "said_by": row["said_by"]}]


@_guarded
def items(state, *, status=None, limit=None, before=None):
    """Active and suggested items, the newest first, also after a correction: all, or up to ``limit`` that come after the item ``before``. ``unreadable`` tells what is missing."""
    if status not in (None, "active", "suggested"):
        raise MemoryProblem("invalid_request", "status is active or suggested.")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 200) or before is not None and not isinstance(before, str):
        raise MemoryProblem("invalid_request", "limit is a number from 1 to 200, and before is the item_id of the last item seen.")
    if memory.settings(state)["mode"] == "temporary":
        return []
    settle(state)
    found = [item for item in _parts(state)[0].values() if status in (None, item["status"])]
    found = sorted(found, key=lambda item: (item["created_at"] or "", item["item_id"]), reverse=True)
    if before is not None:
        place = next((number for number, item in enumerate(found, 1) if item["item_id"] == before), None)
        if place is None:
            raise MemoryProblem("unknown_item", "The item named in before is not in this list now. Start again without it.")
        found = found[place:]
    return found[:limit]


def _find(state, item_id, version, erase=False):
    """The item, exactly as the reader saw it. One that cannot be read is found only to erase it."""
    if not isinstance(item_id, str) or not isinstance(version, str):
        raise MemoryProblem("invalid_request", "Name the item_id and the version that came with the item.")
    found, away, damaged = _parts(state)
    item = found.get(item_id)
    if item is None and erase and item_id in damaged:
        item = {"item_id": item_id, "version": damaged[item_id], "status": None}
    if item is None:
        _refuse_unreadable(item_id, away, damaged)
        raise MemoryProblem("unknown_item", "No such item exists now. It may have been forgotten.")
    if item["version"] != version:
        raise MemoryProblem("changed", "The item changed since it was read. Read it again before you decide.")
    return item


# ---------------------------------------------------------------- requests

def _operation(value):
    if not isinstance(value, str) or "\x00" in value or not value.strip() or len(value.strip()) > 128:
        raise MemoryProblem("invalid_request", "Supply an operation ID of 1 to 128 characters and reuse it on retries.")
    return value.strip()


def _text(value, name, limit, *, blank=False):
    if not isinstance(value, str) or "\x00" in value:
        raise MemoryProblem("invalid_request", f"Supply text for {name}.")
    value = clean(value).strip()
    if not value and not blank or len(value) > limit:
        raise MemoryProblem("invalid_request", f"{name} takes {0 if blank else 1} to {limit} characters.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise MemoryProblem("invalid_request", f"{name} holds characters that cannot be saved.") from None
    return value


def _nameable(name):
    """Whether a new item may name this node. Saved links to findings of a discovery agent stay readable when its folders are not named any more."""
    return isinstance(name, str) and bool(NODE.fullmatch(name)) and (not query.is_finding(name) or query.findings_named())


def _nodes(value, name):
    if not isinstance(value, (list, tuple)) or len(value) > 10 or not all(_nameable(item) for item in value):
        raise MemoryProblem("invalid_request", f"{name} takes up to 10 IDs of records or items, as the graph shows them.")
    return list(dict.fromkeys(value))


def _source(value, needed):
    if value is None and not needed:
        return None
    if not isinstance(value, dict) or set(value) != {"chat", "date"} or not isinstance(value["date"], str):
        raise MemoryProblem("invalid_request", "source names the chat and its date: {\"chat\": text, \"date\": \"YYYY-MM-DD\"}.")
    try:
        day = date.fromisoformat(value["date"].strip()).isoformat()
    except ValueError:
        raise MemoryProblem("invalid_request", "The date of the source is not a date like 2026-12-31.") from None
    return {"chat": _text(value["chat"], "chat", KEY), "date": day}


def _before(state, operation_id, request, outcome=None, action=None):
    """What this operation did before, or None. ``outcome`` is what it is called if it saved a note."""
    row = next(iter(_rows(state, "SELECT * FROM operations WHERE operation_sha256=?", memory.operation_digest(operation_id))), None)
    if row is not None:
        if row["request_sha256"] is None:
            raise MemoryProblem("forgotten", GONE)
        if row["request_sha256"] != request and (row["request_sha256"] or row["action"] != action):
            raise MemoryProblem("operation_conflict", "This operation ID was used for a different request.")
        return dict(row)
    try:
        saved = memory.note_operation(state, operation_id)
    except MemoryProblem:
        raise
    except (sqlite3.Error, OSError, ValueError):
        if action in ("suggest", "correct"):  # Only these save notes. A damaged file does not stop the others.
            raise
        return None
    if saved is None:
        return None
    if saved[0] != request and (saved[0] != "" or action not in ("suggest", "correct", "confirm")):
        raise MemoryProblem("operation_conflict", "This operation ID was used for a different request.")
    return {"item_id": saved[1], "outcome": outcome, "action": "note", "data": None}


def _claim(db, operation_id, request, action, item_id=None, outcome=None, data=None):
    """Write the operation down. Another process may have done so since ``_before``."""
    key = memory.operation_digest(operation_id)
    if db.execute("SELECT 1 FROM operations WHERE operation_sha256=?", (key,)).fetchone():
        raise _Again
    db.execute("INSERT INTO operations VALUES (?,?,?,?,?,?,?)", (key, request, action, item_id, outcome, encode(data) if data else None, now()))


class _Again(Exception):
    """Somebody else recorded this operation in the meantime."""


def _once(state, operation_id, request, act, outcome=None, action=None):
    """Do something once for each operation ID."""
    for _ in range(3):
        found = _before(state, operation_id, request, outcome, action)
        if found is not None:
            if found["outcome"] is None:
                _finish(state, memory.operation_digest(operation_id))
                found = _before(state, operation_id, request, outcome, action)
                if found is None:
                    raise MemoryProblem("changed", "The item changed since it was read. Read it again before you decide.")
            return _done(state, found["item_id"], found["outcome"], True)
        try:
            return _done(state, *act(), False)
        except _Again:
            pass
        except MemoryProblem as problem:
            # The same request in another process may have taken the item away before this one looked at it.
            if problem.code == "storage_unavailable" or _before(state, operation_id, request, outcome, action) is None:
                raise
    raise MemoryProblem("storage_unavailable", "Personal memory is busy. Repeat the request with the same operation ID.")


def _done(state, item_id, outcome, replayed):
    item = None
    if item_id is not None and outcome not in ("forgotten", "dismissed"):
        found, away, damaged = _parts(state)
        item = found.get(item_id)
        if item is None:
            _refuse_unreadable(item_id, away, damaged)
            raise MemoryProblem("forgotten", GONE)
    return {"item": item, "outcome": outcome, "replayed": replayed}


# ---------------------------------------------------------------- modes

@_guarded
def settings(state):
    return memory.settings(state)


@_guarded
def mode(state):
    """The mode in force, as text."""
    return memory.settings(state)["mode"]


@_guarded
def known(state, operation_id):
    """Whether this operation ID was used before, whatever for, also if what it made was forgotten since."""
    operation_id = _operation(operation_id)
    if _rows(state, "SELECT 1 FROM operations WHERE operation_sha256=?", memory.operation_digest(operation_id)):
        return True
    try:
        return memory.note_operation(state, operation_id) is not None
    except MemoryProblem:  # Forgotten.
        return True
    except (sqlite3.Error, OSError, ValueError):
        return False


def _mode(state, change):
    """The mode, if it allows a change of this kind."""
    mode = memory.settings(state)["mode"]
    if mode == "temporary":
        raise MemoryProblem("mode_refuses", "Temporary mode saves nothing about the person. They can choose another mode first.")
    if change == "model" and mode == "manual":
        raise MemoryProblem("mode_refuses", "Manual mode takes no suggestions of a model. Only what the person says is saved.")
    return mode


@_guarded
def set_mode(state, operation_id, mode=None, *, at_host=False, highest=None):
    """Choose a mode up to the highest one. Only at the host can that limit change. ``mode`` may be None there, to change the limit only."""
    operation_id = _operation(operation_id)
    if highest is not None and not at_host:
        raise MemoryProblem("mode_too_high", "Only the person at the host can change the highest mode.")
    if any(value not in MODES for value in (mode, highest) if value is not None) or mode is None and highest is None:
        raise MemoryProblem("invalid_request", f"The modes are {', '.join(MODES)}.")

    def act():
        with _write(state) as db:
            limit = highest or dict(db.execute("SELECT name, value FROM settings").fetchall()).get("highest", "suggest")
            if mode is not None and MODES.index(mode) > MODES.index(limit):
                raise MemoryProblem("mode_too_high", f"The person allows modes up to {limit}. They can change that at the host.")
            _claim(db, operation_id, request, "set_mode", outcome="set")
            chosen = mode or memory.settings(state)["mode"]  # A lower limit takes the mode down with it, and a higher one later does not take it up.
            for name, value in (("mode", MODES[min(MODES.index(chosen), MODES.index(limit))]), ("highest", limit)):
                db.execute("INSERT INTO settings VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, value))
        return None, "set"
    request = digest(["set_mode", mode, highest, bool(at_host)])
    return {**_once(state, operation_id, request, act), "settings": memory.settings(state)}


# ---------------------------------------------------------------- saving

def _insert(db, kind, key, value, about, *, status, said_by, confirmed=0, relation=None, start=None, end=None, source=None):
    waiting, total = db.execute("SELECT count(*) FILTER (WHERE status='suggested'), count(*) FROM items").fetchone()
    if total >= MOST_ITEMS or status == "suggested" and waiting >= MOST_WAITING:
        raise MemoryProblem("too_many", f"There is room for {MOST_ITEMS} items and {MOST_WAITING} waiting suggestions. The person can decide on some or forget some first.")
    item_id, at = "memory:" + secrets.token_hex(16), now()
    db.execute("INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'[]')",
               (item_id, secrets.token_hex(16), kind, key, value, encode(about), relation, start, end, status, said_by, confirmed, encode(_by()),
                encode(source) if source else None, at, at, at))
    return item_id


def _present(state, db, names):
    """Whether something else exists is for the service to say. The ID of a forgotten note must not come back into a file.
    Under the write lock, so that a forgetting that starts later finds what is saved now."""
    notes = {name for name in names if name.startswith("note:")}
    if notes and not notes <= {item["item_id"] for item in memory.note_items(state)} - _pending(db):
        raise MemoryProblem("unknown_item", "A note named here does not exist now. It may have been forgotten.")


def _idea(state, kind, about):
    """The idea a note belongs to: the one that ``about`` names, if it names exactly one."""
    ideas = [item.removeprefix("idea:") for item in about if item.startswith("idea:")]
    if len(ideas) != 1:
        if kind == "priority":
            raise MemoryProblem("invalid_request", "A priority belongs to one idea. Name it in about, as idea:<profile_id>.")
        return None
    try:
        profiles.get_profile(state, ideas[0])
    except (ValueError, LookupError, OSError):
        raise MemoryProblem("invalid_request", "The idea in about cannot be read here.") from None
    return ideas[0]


@_guarded
def suggest(state, operation_id, kind, key, value, *, about=None, source=None, said_by="model", at_host=False):
    """What a model proposes to keep. It waits for the person, except a small display preference in automatic mode.
    With said_by="person" the person gave these words and asked to keep them, so a question or excerpt is active at once."""
    operation_id = _operation(operation_id)
    if kind not in KINDS:
        raise MemoryProblem("invalid_request", f"kind is one of {', '.join(KINDS)}.")
    if said_by not in ("model", "person"):
        raise MemoryProblem("invalid_request", "said_by is model or person.")
    if said_by == "person" and kind not in ("question", "excerpt"):
        raise MemoryProblem("invalid_request", "A summary is always the words of a model, so it waits for the person: use said_by model." if kind == "summary" else
                            "Save a preference, correction or priority that the person said with jarvis_remember.")
    _mode(state, "person")
    long = kind in ("excerpt", "summary")
    key = _text("" if key is None and kind not in NOTES else key, "key", KEY, blank=kind not in NOTES)
    value, about, source = _text(value, "value", LONG if long else SHORT), _nodes(about or [], "about"), _source(source, long)
    if kind == "priority" and (key != "priority" or value not in memory._PRIORITIES):
        raise MemoryProblem("invalid_request", "A priority has the key 'priority' and the value high, normal, low or paused.")
    request = digest(["suggest", kind, key, value, about, source, said_by])

    def act():
        mode, idea = _mode(state, said_by), _idea(state, kind, about) if kind in NOTES else None
        if mode == "automatic" and kind == "preference" and key in LOW_RISK and len(value) <= 100:
            saved = memory.save_note(state, operation_id, kind, key, value, idea, request=request, said_by="model", about=about, by_model=True)
            if saved:  # A value of the person stays in force, and this waits.
                return saved[0], "saved"
        with _write(state) as db:
            _present(state, db, about)
            status, outcome = ("active", "saved") if said_by == "person" else ("suggested", "suggested")
            item_id = _insert(db, kind, key, value, about, status=status, said_by=said_by, confirmed=memory.AT_HOST if at_host and said_by == "person" else 0, source=source)
            _claim(db, operation_id, request, "suggest", item_id, outcome)
        return item_id, outcome
    settle(state)
    return _once(state, operation_id, request, act, "saved", action="suggest")


@_guarded
def link(state, operation_id, start, end, relation, note="", *, by_model, at_host=False):
    """An opinion about how two records or items belong together. It is never evidence."""
    operation_id = _operation(operation_id)
    if relation not in RELATIONS:
        raise MemoryProblem("invalid_request", f"relation is one of {', '.join(RELATIONS)}.")
    start, end, note = *_nodes([start], "start"), *_nodes([end], "end"), _text(note or "", "note", SHORT, blank=True)
    if start == end:
        raise MemoryProblem("invalid_request", "A link connects two different things.")
    _mode(state, "person")
    request = digest(["link", start, end, relation, note, bool(by_model)])

    def act():
        _mode(state, "model" if by_model else "person")
        outcome = "suggested" if by_model else "linked"
        with _write(state) as db:
            _present(state, db, [start, end])
            item_id = _insert(db, "link", "", note, [], status="suggested" if by_model else "active", said_by="model" if by_model else "person",
                              confirmed=memory.AT_HOST if at_host and not by_model else 0, relation=relation, start=start, end=end)
            _claim(db, operation_id, request, "link", item_id, outcome)
        return item_id, outcome
    settle(state)
    return _once(state, operation_id, request, act, action="link")


def _same(db, item_id, version):
    """The row of an item of ``memory.sqlite3``, under the write lock."""
    row = next((row for row in db.execute(_ITEMS) if _name_of(row) == item_id), None)
    if row is None or item_id in _pending(db):
        raise MemoryProblem("unknown_item", "No such item exists now. It may have been forgotten.")
    if _version(row) != version:
        raise MemoryProblem("changed", "The item changed since it was read. Read it again before you decide.")
    return row


@_guarded
def decide(state, operation_id, item_id, version, decision, *, at_host=False):
    """The person's answer to a suggestion. Dismissing erases it."""
    operation_id = _operation(operation_id)
    if decision not in ("confirm", "dismiss"):
        raise MemoryProblem("invalid_request", "decision is confirm or dismiss.")
    _mode(state, "person")
    if decision == "dismiss":
        return _erase(state, operation_id, item_id, version, "dismiss")
    request = digest(["confirm", item_id, version])

    def act():
        item = _find(state, item_id, version)
        if item["status"] != "suggested":
            raise MemoryProblem("invalid_request", "Only a suggestion waits for a decision.")
        if item["kind"] in NOTES:  # It moves to the notes, which is a second database.
            _idea(state, item["kind"], item["about"])
            with _write(state) as db:
                _same(db, item_id, version)
                _claim(db, operation_id, request, "confirm", item_id, data={"operation_id": operation_id, "at_host": bool(at_host)})
            return _finish(state, memory.operation_digest(operation_id))
        with _write(state) as db:
            _same(db, item_id, version)
            db.execute("UPDATE items SET status='active', confirmed=?, updated_at=? WHERE item_id=?", (memory.AT_HOST if at_host else memory.IN_CHAT, now(), item_id))
            _claim(db, operation_id, request, "confirm", item_id, "confirmed")
        return item_id, "confirmed"
    settle(state)
    return _once(state, operation_id, request, act, action="confirm")


@_guarded
def correct(state, operation_id, item_id, version, value, *, at_host=False):
    """Give an item another text on the person's word. A suggestion still waits for the decision. The earlier text stays until the item is forgotten."""
    operation_id = _operation(operation_id)
    _mode(state, "person")
    value = _text(value, "value", LONG, blank=True)
    request = digest(["correct", item_id, version, value])

    def act():
        item = _find(state, item_id, version)
        if item["kind"] == "conversation":
            raise MemoryProblem("invalid_request", "A conversation that a review used can be forgotten, not corrected.")
        _text(value, "value", LONG if item["kind"] in ("excerpt", "summary") else SHORT, blank=item["kind"] == "link")
        if item["kind"] == "priority" and value not in memory._PRIORITIES:
            raise MemoryProblem("invalid_request", "A priority is high, normal, low or paused.")
        if item_id.startswith("note:"):
            idea = next((note["profile_id"] for note in memory._all_notes(state) if memory.note_id(note["profile_id"], note["kind"], note["key"]) == item_id), None)
            memory.save_note(state, operation_id, item["kind"], item["key"], value, idea, request=request, said_by="person", confirmed=memory.AT_HOST if at_host else 0,
                             about=item["about"], item_id=item_id, version=version)
            return item_id, "corrected"
        with _write(state) as db:
            row, at = _same(db, item_id, version), now()
            texts = [*loads(row["earlier"]), {"value": row["value"], "at": row["text_at"], "said_by": row["said_by"]}]
            if len(texts) > MOST_TEXTS:
                raise MemoryProblem("too_many", "This item was corrected too often. The person can forget it and say it anew.")
            said_by, confirmed = "person", memory.AT_HOST if at_host else 0
            if row["kind"] == "summary":  # Still the words of a model. The person stands behind an active one.
                said_by, confirmed = "model", 0 if row["status"] == "suggested" else memory.AT_HOST if at_host else memory.IN_CHAT
            db.execute("UPDATE items SET value=?, said_by=?, confirmed=?, reported_by=?, updated_at=?, text_at=?, earlier=? WHERE item_id=?",
                       (value, said_by, confirmed, encode(_by()), at, at, encode(texts), item_id))
            _claim(db, operation_id, request, "correct", item_id, "corrected")
        return item_id, "corrected"
    settle(state)
    return _once(state, operation_id, request, act, "corrected", action="correct")


# ---------------------------------------------------------------- forgetting

@_guarded
def forget(state, operation_id, item_id, version):
    """Erase an item for good, with every earlier text and every copy that Jarvis made. Allowed in every mode."""
    return {"also_in": [], **_erase(state, _operation(operation_id), item_id, version, "forget"), "not_reached": list(NOT_REACHED)}


def _erase(state, operation_id, item_id, version, action):
    also = []

    def act():
        item = _find(state, item_id, version, erase=True)
        if action == "dismiss" and item["status"] != "suggested":
            raise MemoryProblem("invalid_request", "Only a suggestion waits for a decision. An item can be forgotten.")
        also[:] = _also(state, item_id)
        with _write(state) as db:
            if item_id.startswith("memory:"):
                row = _same(db, item_id, version)
                if row["item_id"] != item_id:
                    db.execute("UPDATE items SET item_id=? WHERE rowid=?", (item_id, row["place"]))
            _claim(db, operation_id, request, action, item_id, data={"version": version})
            _place(db, item_id)
        return _finish(state, memory.operation_digest(operation_id))
    request = digest([action, item_id, version])
    settle(state)
    done = _once(state, operation_id, request, act, action=action)
    return {**done, "also_in": also} if action == "forget" else done


def _also(state, item_id):
    """Other items that say the same, now or in an earlier text."""
    found, *_ = _parts(state)
    texts = {name: [item["value"] or ""] for name, item in found.items()}
    with suppress(sqlite3.Error, OSError, ValueError):  # Where the notes cannot be read, the others are still compared.
        texts |= {name: [one["value"] for one in versions] for name, versions in memory.note_versions(state).items() if name in found}
    for row in _rows(state, "SELECT item_id, earlier FROM items"):
        if row["item_id"] in found:
            texts[row["item_id"]].extend(one["value"] for one in loads(row["earlier"]))
    own = [text for text in texts.pop(item_id, ()) if len(text) > 3]
    return sorted(name for name, others in texts.items() if any(text in other for text in own for other in others))


def _place(db, item_id, new=None):
    """Take an item out of the layouts, or give its place to another."""
    for row in db.execute("SELECT name, value FROM layouts").fetchall():
        try:
            value = loads(row["value"])
            place = (value.get("positions") or {}).pop(item_id, None)
        except MALFORMED:
            if item_id in str(row["value"]):  # The ID has to go, and the places of a layout that cannot be read are lost anyway.
                db.execute("UPDATE layouts SET value='{}' WHERE name=?", (row["name"],))
            continue
        if place is not None:
            if new is not None:
                value["positions"].setdefault(new, place)
            db.execute("UPDATE layouts SET value=? WHERE name=?", (encode(value), row["name"]))
            db.execute("UPDATE operations SET request_sha256='' WHERE action='layout'")  # Its digest would confirm a guess of the ID.


def settle(state):
    """Finish what a stopped process began. What cannot be finished now stays hidden and is tried again at the next call."""
    with suppress(MemoryProblem, sqlite3.Error, OSError, ValueError):
        for row in _rows(state, "SELECT operation_sha256 FROM operations WHERE outcome IS NULL"):
            with suppress(MemoryProblem, sqlite3.Error, OSError, ValueError, *MALFORMED):
                _finish(state, row[0])


def _finish(state, key):
    """Carry out a recorded intention. Two processes may do it at once, and it may have been half done before."""
    row = next(iter(_rows(state, "SELECT * FROM operations WHERE operation_sha256=?", key)), None)
    if row is None:
        raise MemoryProblem("changed", "The item changed since it was read. Read it again before you decide.")
    if row["request_sha256"] is None:
        raise MemoryProblem("forgotten", GONE)
    if row["outcome"] is not None:
        return row["item_id"], row["outcome"]
    try:
        return (_move if row["action"] == "confirm" else _wipe)(state, row, loads(row["data"]))
    except MemoryProblem:
        done = next(iter(_rows(state, "SELECT * FROM operations WHERE operation_sha256=?", key)), None)
        if done is None or done["outcome"] in (None, "gone"):
            raise
        return done["item_id"], done["outcome"]  # Another process finished it in the meantime.


def _move(state, row, data):
    """A confirmed suggestion becomes a note."""
    found = next(iter(_rows(state, "SELECT * FROM items WHERE item_id=?", row["item_id"])), None)
    if found is None:
        raise MemoryProblem("storage_unavailable", "The suggestion could not be moved to the notes.")
    item = _item(found)
    ideas = [name.removeprefix("idea:") for name in item["about"] if name.startswith("idea:")]
    try:
        note, _ = memory.save_note(state, data["operation_id"], item["kind"], item["key"], item["value"], ideas[0] if len(ideas) == 1 else None,
                                   request=row["request_sha256"], said_by=item["said_by"], confirmed=memory.AT_HOST if data["at_host"] else memory.IN_CHAT, about=item["about"])
    except MemoryProblem as problem:
        with _write(state) as db:
            if problem.code == "forgotten":  # The note was saved before the stop and forgotten since, so its suggestion goes too.
                db.execute("DELETE FROM items WHERE item_id=?", (row["item_id"],))
                db.execute("UPDATE operations SET request_sha256=NULL, item_id=NULL, outcome='gone', data=NULL WHERE item_id=?", (row["item_id"],))
            else:  # The ID was used in between. The suggestion waits again.
                db.execute("DELETE FROM operations WHERE operation_sha256=? AND outcome IS NULL", (row["operation_sha256"],))
        raise
    with _write(state) as db:
        db.execute("DELETE FROM items WHERE item_id=?", (row["item_id"],))
        _place(db, row["item_id"], note)
        db.execute("UPDATE operations SET item_id=? WHERE item_id=?", (note, row["item_id"]))
        db.execute("UPDATE operations SET outcome='confirmed', data=NULL WHERE operation_sha256=? AND outcome IS NULL", (row["operation_sha256"],))
    return note, "confirmed"


def _wipe(state, row, data):
    """Erase the item, then its copies, then compact every file, and only then say so."""
    item_id, version, key = row["item_id"], data["version"], row["operation_sha256"]
    folder, failed = identity.personal(state), []

    def step(name, call, *given):
        try:
            return call(*given)
        except MemoryProblem as problem:
            if problem.code not in ("changed", "unknown_item"):
                raise
            if problem.code == "unknown_item":  # Nothing is left to erase there.
                return None
            with _write(state) as db:  # Nothing was erased, so there is nothing to finish.
                db.execute("DELETE FROM operations WHERE operation_sha256=? AND outcome IS NULL", (key,))
            raise
        except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, KeyError):
            failed.append(name)

    # The note goes first: a review that is being written looks for it under its own lock before it copies it.
    copies = ()  # An item of memory.sqlite3 has no copies elsewhere.
    if item_id.startswith("note:"):
        step("daily.sqlite3", memory.erase_note, state, item_id, version)
        notes = step("daily.sqlite3", memory.forgotten_notes, state) or ()
        quoting, copies = step("reflection.sqlite3", reflection.forget, state, notes), identity.PERSONAL[:3]
    elif item_id.startswith("review:"):
        quoting, copies = step("reflection.sqlite3", reflection.forget, state, (), item_id, version), identity.PERSONAL[1:3]
    if copies:
        step("lesson_decisions.sqlite3", lessons.forget_evidence, state, quoting)
    for name in copies:
        if (folder / name).exists():  # A folder in its place fails here.
            step(name, memory.compact, folder / name)

    def own():
        with _write(state) as db:
            db.execute("DELETE FROM items WHERE item_id=?", (item_id,))
            db.execute("UPDATE operations SET request_sha256=NULL, item_id=NULL, outcome='gone', data=NULL WHERE item_id=? AND outcome IS NOT NULL", (item_id,))
            if item_id.startswith("note:"):
                _unlink(state, db, item_id)
        memory.compact(_path(state))
    if not failed:
        step(memory.STORE, own)
    if failed:
        left = list(dict.fromkeys(failed))
        with suppress(MemoryProblem, sqlite3.Error, OSError), _write(state) as db:
            db.execute("UPDATE operations SET data=? WHERE operation_sha256=? AND outcome IS NULL", (encode({"version": version, "left": left}), key))
        raise MemoryProblem("storage_unavailable", f"Not finished: {', '.join(left)} could not be changed, so the text can still be there. "
                                                   "No answer shows it, and the next call tries again. Repeat the request with the same operation ID to learn how it ended.")
    outcome = "dismissed" if row["action"] == "dismiss" else "forgotten"
    with _write(state) as db:
        db.execute("UPDATE operations SET outcome=?, item_id=NULL, data=NULL WHERE operation_sha256=? AND outcome IS NULL", (outcome, key))
        unfinished = [loads(one["data"]).get("version") or "" for one in db.execute("SELECT data FROM operations WHERE outcome IS NULL")]
    with suppress(sqlite3.Error, OSError, ValueError):  # The text is gone. A mark that stays longer holds a random value and a number, and the next call takes it.
        memory.close_marks(state, unfinished)
        reflection.close_marks(state, unfinished)
    return None, outcome


def _unlink(state, db, item_id):
    """Take the ID of a forgotten note out of links and other items. The digest of a request that named it would confirm a guess."""
    changed = [item["item_id"] for item in memory.note_items(state) if any(name.startswith("forgotten:") for name in item["about"])]
    for row in db.execute('SELECT rowid AS place, item_id, start, "end", about FROM items').fetchall():
        ends = [row["start"] or "", row["end"] or ""]
        if item_id in ends or item_id in str(row["about"]):
            start, end = memory.without_id(ends, item_id.__eq__)
            try:
                about = encode(memory.without_id(loads(row["about"]), item_id.__eq__))
            except MALFORMED:
                about = ""  # It stays one that cannot be read, without the ID.
            db.execute('UPDATE items SET start=?, "end"=?, about=? WHERE rowid=?', (start or None, end or None, about, row["place"]))
            changed.append(row["item_id"])
    db.executemany("UPDATE operations SET request_sha256='' WHERE item_id=? AND action IN ('suggest', 'link') AND request_sha256 IS NOT NULL", [(name,) for name in changed])


# ---------------------------------------------------------------- layouts

def _name(value):
    if not isinstance(value, str) or not LAYOUT.fullmatch(value):
        raise MemoryProblem("invalid_request", "The name of a layout has 1 to 40 lowercase letters, digits and hyphens.")
    return value


def _fields(value, names, what):
    if not isinstance(value, dict) or not value.keys() <= set(names):
        raise MemoryProblem("invalid_request", f"{what} is an object with no other fields than {', '.join(names)}.")
    return value


def _numbers(value, names, what):
    for name in names:
        if type(value.get(name)) not in (int, float) or not abs(value[name]) <= 1e9:  # Not a number fails too.
            raise MemoryProblem("invalid_request", f"{what} needs {' and '.join(names)} as numbers from -1e9 to 1e9.")


def _checked(value):
    """A layout holds places and choices from fixed lists, so it has no room for a text of the person."""
    value = _fields(value, ("positions", "filters", "view"), "A layout")
    found = {}
    if "positions" in value:
        places = value["positions"]
        if not isinstance(places, dict) or len(places) > MOST_PLACES or not all(map(_nameable, places)):
            raise MemoryProblem("invalid_request", f"positions names up to {MOST_PLACES} nodes by their IDs.")
        for place in places.values():
            _numbers(_fields(place, ("x", "y", "pinned"), "A position"), ("x", "y"), "A position")
            if type(place.get("pinned", False)) is not bool:
                raise MemoryProblem("invalid_request", "pinned is true or false.")
        found["positions"] = {name: {"pinned": False, **place} for name, place in places.items()}
    if "filters" in value:
        filters = {name: item for name, item in _fields(value["filters"], ("kinds", "states", "evidence", "since", "until"), "filters").items() if item is not None}
        for name, item in filters.items():
            try:
                query.day(item, name) if name in ("since", "until") else query.chosen(item, {"kinds": (*query.KINDS, *query.FOUND_KINDS) if query.findings_named() else query.KINDS, "states": query.STATES, "evidence": query.EVIDENCE}[name], name)
            except query.QueryError as problem:
                raise MemoryProblem("invalid_request", str(problem)) from None
        found["filters"] = filters
    if "view" in value:
        _numbers(_fields(value["view"], ("x", "y", "zoom"), "view"), ("x", "y", "zoom"), "view")
        found["view"] = value["view"]
    return found


def _drop_gone(state, db, value):
    """A view may still show an item that is gone. Its ID must not come back into a file."""
    places = value.get("positions") or {}
    there = {row["item_id"] for row in db.execute("SELECT item_id FROM items")}
    for kind, call in (("note:", memory.note_items), ("review:", reflection.conversation_items)):
        if any(name.startswith(kind) for name in places):
            with suppress(sqlite3.Error, OSError, ValueError):
                there |= {item["item_id"] for item in call(state)}
    there -= _pending(db)
    for name in [name for name in places if name.startswith(("note:", "review:", "memory:", "forgotten:")) and name not in there]:
        del places[name]
    return value


@_guarded
def layouts(state):
    """The names of the saved layouts."""
    if memory.settings(state)["mode"] == "temporary":
        return []
    return [row["name"] for row in _rows(state, "SELECT name FROM layouts ORDER BY name")]


@_guarded
def layout(state, name):
    """A saved arrangement of the graph, or None."""
    name = _name(name)
    if memory.settings(state)["mode"] == "temporary":
        return None
    row = next(iter(_rows(state, "SELECT value FROM layouts WHERE name=?", name)), None)
    return loads(row["value"]) if row else None


@_guarded
def save_layout(state, operation_id, name, value, *, exists=None):
    """``exists`` holds the IDs of the nodes there are now. A place for any other is left out."""
    operation_id, name = _operation(operation_id), _name(name)
    _mode(state, "person")
    stored = encode(_checked(value))
    request = digest(["layout", name, stored])

    def act():
        with _write(state) as db:
            if db.execute("SELECT count(*) FROM layouts WHERE name<>?", (name,)).fetchone()[0] >= MOST_LAYOUTS:
                raise MemoryProblem("too_many", f"There is room for {MOST_LAYOUTS} layouts.")
            kept = _drop_gone(state, db, loads(stored))
            if exists is not None and "positions" in kept:
                kept["positions"] = {name: place for name, place in kept["positions"].items() if name in exists}
            kept = encode(kept)
            _claim(db, operation_id, request if kept == stored else "", "layout", outcome="saved")
            db.execute("INSERT INTO layouts VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, kept))
        return None, "saved"
    return _once(state, operation_id, request, act, action="layout")


@_guarded
def delete_layout(state, operation_id, name):
    """Allowed in every mode, like forgetting."""
    operation_id, name = _operation(operation_id), _name(name)

    def act():
        with _write(state) as db:
            if not db.execute("DELETE FROM layouts WHERE name=?", (name,)).rowcount:
                raise MemoryProblem("unknown_item", "No layout has this name.")
            _claim(db, operation_id, request, "delete_layout", outcome="deleted")
        return None, "deleted"
    request = digest(["delete_layout", name])
    return _once(state, operation_id, request, act, action="delete_layout")

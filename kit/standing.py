"""Whether a saved record may still be relied on: withdrawals, what depends on them, exports and incidents.

One append-only journal table, ``standing_log``, holds every entry. A result is never edited or deleted, and its hash
never changes: standing is worked out from the log and from what the journal already stores, each time a result is read.

What can be withdrawn or suspended: a dataset, a method version, a model configuration, a build or a run. It reaches
every record that rests on it: data or method -> study -> the holdout study of a frozen training run -> conclusions,
lessons, reflections, briefings and exports, and model configuration -> discovery -> ideas, briefs, orders, studies.
``affected`` lists them and names the links that cannot be followed.

Each entry leaves a mark in the exposure register: a digest of the journal and an ID. When an older journal is put
back, the marks show that entries are missing, and nothing in it counts as support until a person repeats them.
Without an independently retained exposure checkpoint, restoring both files together can still look complete.
"""
from contextlib import closing, suppress
import csv
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
import uuid

from . import archive, authority, exposure, gate, history, methods, warm
from .store import MALFORMED, Journal, Unreadable, clean, coded, digest, encode, loads, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS standing_log (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, at TEXT NOT NULL, kind TEXT NOT NULL, ref TEXT, record TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS standing_log_by_kind ON standing_log(kind, ref);
""" + "".join(f"""
CREATE TRIGGER IF NOT EXISTS standing_log_no_{action.lower()} BEFORE {action} ON standing_log
BEGIN SELECT RAISE(ABORT, 'The standing log is append-only.'); END;
""" for action in ("UPDATE", "DELETE")) + """
CREATE TRIGGER IF NOT EXISTS standing_log_keep BEFORE INSERT ON standing_log
WHEN EXISTS (SELECT 1 FROM standing_log WHERE id=NEW.id OR seq=NEW.seq)
BEGIN SELECT RAISE(ABORT, 'The standing log is append-only.'); END;
"""
KINDS = ("dataset", "method", "configuration", "build", "run")
STATES = {"withdraw": "withdrawn", "suspend": "suspended"}
MONITOR = "jarvis-monitoring"
UNCLEAR = "not_in_good_standing"
HELD = (*STATES.values(), UNCLEAR)
NOTE = ("Something this record depends on is not in good standing. It stays readable as history and cannot be validated, frozen, "
        "exported or counted as support.")
LOST = ("This journal is older than the exposure register: standing entries recorded for it are missing here. Until they are recorded "
        "again, nothing in it can be counted as support.")
DAMAGED = ("An entry about withdrawals in this journal cannot be read, so it is unknown what it withdrew. Until it is recorded again, "
           "nothing in it can be counted as support.")
OUTSIDE = (
    "A copy, screenshot, note or trade that somebody made outside Jarvis.",
    "A file after it was exported. The list gives the place it was first written to.",
    "Another journal or computer that uses the same data, method or model. Record the withdrawal there too.",
    "An answer that a chat already shows.",
)
SHA = re.compile(r"[0-9a-f]{64}")
_KEYS = ("run_id", "case_id", "attempt_id")
ENTRIES = (*STATES, "lift", "export", "incident", "incident_step", "incident_close", "build", "alert", "alert_over", "alert_delivery", "acknowledge", "policy_mark_removed", "policy_mark_kept")


# ---------------------------------------------------------------- the log

def _entry(row):
    """One entry of the log, or None if it does not have the form it was written with."""
    try:
        record = loads(row["record"])
        found = {"id": row["id"], "at": row["at"], "log": row["kind"], "ref": row["ref"], **record}
        right = isinstance(row["id"], str) and isinstance(row["at"], str) and isinstance(row["ref"], str | None)
        if row["kind"] in STATES:
            right = right and found["kind"] in KINDS and all(isinstance(found[name], str) for name in ("subject", "by", "reason", "lifted_when", "identity")) and (
                isinstance(found.get("sha256", []), list) and all(isinstance(name, str) for name in (*found.get("sha256", ()), *found["caused_by"])) and isinstance(found.get("data"), str | None) and isinstance(found.get("replaces"), str | None))
        return found if right else None
    except MALFORMED:
        return None


def read(conn, *kinds):
    """(entries of these kinds in order, IDs of those that cannot be read). A journal from an older version has none."""
    try:
        found = conn.execute(f"SELECT * FROM standing_log WHERE kind IN ({','.join('?' * len(kinds))}) ORDER BY seq", kinds).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return [], []
    entries = [(row, _entry(row)) for row in found]
    return [entry for _, entry in entries if entry], [_name(row) for row, entry in entries if not entry]


def _name(row):
    return row["id"] if isinstance(row["id"], str) and gate._ID.fullmatch(row["id"]) else f"entry-{row['seq']}"


def rows(conn, *kinds):
    """The entries of these kinds in order, where one that cannot be read would change the answer."""
    found, damaged = read(conn, *kinds)
    if damaged:
        raise Unreadable(f"These entries of the standing log cannot be read, so nothing can be decided with it: {', '.join(damaged)}. Restore the state folder from a backup.")
    return found


def withdrawn(conn):
    """(every withdrawal and suspension, those that nobody lifted, IDs of entries that may be one and cannot be read)."""
    found, damaged = read(conn, *STATES)
    if _table(conn, "standing_log"):
        damaged += [_name(row) for row in conn.execute(f"SELECT seq, id FROM standing_log WHERE kind NOT IN ({','.join('?' * len(ENTRIES))})", ENTRIES)]
    lifted = {item["ref"] for item in read(conn, "lift")[0]}  # A lift that cannot be read lifts nothing.
    return found, [item for item in found if item["id"] not in lifted], sorted(set(damaged) - {item.get("replaces") for item in found})


def append(db, kind, record, ref=None):
    """Add one entry inside the caller's transaction. Returns its ID."""
    identifier = uuid.uuid4().hex
    db.db.execute("INSERT INTO standing_log(id,at,kind,ref,record) VALUES (?,?,?,?,?)", (identifier, now(), kind, ref, encode(clean(record))))
    return identifier


def write(state, action):
    db = Journal(state)
    try:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            return action(db)
    finally:
        db.db.close()


def active(conn):
    """Every withdrawal and suspension that nobody lifted."""
    _, found, damaged = withdrawn(conn)
    if damaged:
        raise Unreadable(f"{DAMAGED} Entries: {', '.join(damaged)}.")
    return found


def person(by, reason):
    """Who acts and why, as stored. Without a policy the name is typed and says so."""
    by = gate.person(by)
    if not all(isinstance(text, str) and text.strip() for text in (by, reason)):
        raise coded("person_missing", "Give your name and a reason.")
    who = gate.identity()
    return {"by": by.strip(), "reason": reason.strip(), "identity": "host_supplied" if who else authority.LOCAL,
            **({"host_identity": who} if who else {})}


# ---------------------------------------------------------------- the same person under another spelling

# Letters of other alphabets that look like Latin ones.
_ALIKE = str.maketrans("асеорхуіјѕԁһкмтвнαοερνικτυχ", "aceopxyijsdhkmtbhaoepviktux")


def _words(name):
    text = unicodedata.normalize("NFKD", str(name)).casefold().partition("@")[0].translate(_ALIKE)
    return ["".join(re.findall(r"\w", word)) for word in re.split(r"[\W_]+", "".join(c for c in text if not unicodedata.combining(c))) if word]


def same_person(one, other):
    """Whether two names could be one person: case, spacing, order, accents, initials, look-alike letters and a login
    such as ``aortiz`` for Ana Ortiz do not count.

    A name that is part of another also counts as the same. It can refuse two people with alike names, who then ask a third.
    """
    first, second = sorted((_words(one), _words(other)), key=len)
    if not first or "".join(first) == "".join(second):
        return True
    if len(first) == 1 and any(first[0] in (one[0] + other, other + one[0]) for one, other in permutations(second, 2) if len(other) > 1):
        return True
    left = list(second)
    for word in first:
        match = next((item for item in left if item == word or 1 in (len(item), len(word)) and item[0] == word[0]), None)
        if match is None:
            return False
        left.remove(match)
    return any(len(word) > 1 for word in first)


# ---------------------------------------------------------------- marks in the exposure register

def _journal_key(conn):
    row = conn.execute("SELECT id FROM runs ORDER BY rowid LIMIT 1").fetchone()
    if row and not (isinstance(row[0], str) and row[0]):
        raise Unreadable("The first run of the journal has no readable ID, so the journal cannot be recognised.")
    return digest(["standing", row[0]]) if row else None


def _mark(state, identifier):
    """Leave a trace of an entry outside the journal. Returns what went wrong, or None."""
    db = Journal.reader(state)
    try:
        key = _journal_key(db.db)
        if key is None:
            return "The journal has no run yet, so there is nothing to recognise it by."
        with exposure._register(db) as (register, _):
            register.execute("CREATE TABLE IF NOT EXISTS standing_marks (id TEXT PRIMARY KEY, journal TEXT NOT NULL) WITHOUT ROWID")
            register.execute("INSERT INTO standing_marks VALUES (?,?)", (identifier, key))
        return None
    except (sqlite3.Error, OSError, ValueError) as exc:
        return str(exc)
    finally:
        db.db.close()


def _lost(db, found):
    """IDs of entries that the register knows and this journal does not have, or None when the register cannot be read."""
    try:
        path, shared = exposure._location(db)
        if path.is_file():
            reader = exposure._reading(path, db=db) if history.configured() else closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15))
            with reader as register:
                if not register.execute("SELECT 1 FROM sqlite_master WHERE name='standing_marks'").fetchone():
                    return []
                try:
                    marked = {row[0] for row in register.execute("SELECT id FROM standing_marks WHERE journal=? OR typeof(journal)!='text' OR length(journal)!=64", (_journal_key(db.db),))}
                except Unreadable:
                    if shared:
                        raise
                    marked = {row[0] for row in register.execute("SELECT id FROM standing_marks")}  # All of them are this journal's.
            if marked:
                return sorted({name if isinstance(name, str) else "unreadable" for name in marked} - {item["id"] for item in found} - {item.get("replaces") for item in found})
        return []
    except (sqlite3.Error, OSError, ValueError):
        return None


# ---------------------------------------------------------------- what depends on what

_FACTS = """SELECT id, action, parent, created, status,
 CASE WHEN json_valid(input) THEN json_extract(input,'$.arguments.dataset_id','$.arguments.ledger_dataset_id','$.arguments.marks_dataset_id',
  '$.arguments.from_run','$.training_run_id','$.profile_snapshot.discovery.discovery_run','$.input_provenance') END AS given,
 CASE WHEN json_valid(output) THEN json_extract(output,'$.training_run_id','$.analysis_method','$.recipe','$.configuration.sha256',
  '$.input_provenance') END AS made,
 CASE WHEN json_valid(telemetry) THEN json_extract(telemetry,'$.configuration.sha256') END AS model, output IS NULL AS open FROM runs"""


def _part(text):
    try:
        return loads(text or "[]")
    except MALFORMED:
        return []  # Then the run is not readable, and what it rests on is unknown.


def _fact(row):
    given, made = _part(row["given"]), _part(row["made"])
    model = row["model"] if isinstance(row["model"], str) else None
    fact = {"id": row["id"], "action": row["action"], "created": row["created"], "status": row["status"], "up": set(), "datasets": set(),
            "sha256": set(), "methods": set(), "model": model,
            "readable": bool(given) and (bool(made) or bool(row["open"]))}
    if row["parent"] and isinstance(row["parent"], str):
        fact["up"].add(row["parent"])
    if given:
        fact["datasets"] |= {name for name in given[:3] if isinstance(name, str)}
        fact["up"] |= {name for name in given[3:6] if isinstance(name, str)}
    if made:
        fact["up"] |= {made[0]} if isinstance(made[0], str) else set()
        for method in made[1:3]:
            if isinstance(method, dict):
                fact["methods"] |= {name for name in (method.get("module"), method.get("implementation_sha256")) if isinstance(name, str)}
        fact["model"] = fact["model"] or (made[3] if isinstance(made[3], str) else None)
    for provenance in (given[6:7] + made[4:5]):
        for item in provenance.values() if isinstance(provenance, dict) else ():
            if isinstance(item, dict):
                fact["datasets"] |= {item["dataset_id"]} if isinstance(item.get("dataset_id"), str) else set()
                fact["sha256"] |= {item["sha256"]} if isinstance(item.get("sha256"), str) else set()
    fact["role"] = next((item.get("role") for provenance in given[6:7] + made[4:5] if isinstance(provenance, dict)
                         for item in provenance.values() if isinstance(item, dict)), None)
    return fact


def _table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


class Standing:
    """The current standing of one journal. Reads only what a question needs, and nothing when nothing was ever withdrawn."""

    def __init__(self, state, db=None):
        self.state, self.own, self.db = Path(state), db is None, db
        self.unmarked = False  # The register cannot say whether entries are missing.
        self.items, self.lost, self.facts, self.known, self._all = [], [], {}, {}, None
        self.damaged = []  # IDs of entries that may be a withdrawal and cannot be read. Nothing counts as support, as with lost ones.
        self.sharing = {}  # {dataset ID: withdrawn datasets that hold some of its rows}
        if db is None and (self.state / "journal.sqlite3").is_file():
            self.db = Journal.reader(state)
        if self.db is None:
            return
        try:
            everything, self.items, self.damaged = withdrawn(self.db.db)
            lost = _lost(self.db, everything)
            self.lost, self.unmarked = sorted({*(lost or ()), *self.damaged}), lost is None
            if self.items:
                self._prepare()
        except BaseException:
            # Failure precedes __enter__. A damaged journal must still be replaceable on Windows.
            if self.own:
                self.db.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.own and self.db is not None:
            self.db.db.close()

    def __bool__(self):
        return bool(self.items or self.lost)

    def _prepare(self):
        """Look up once what each item stands for: every ID of the same data, and every closure that contains a file."""
        conn = self.db.db
        lineage, stored = [], {}
        for name, key, text in conn.execute("SELECT dataset_id, data, record FROM dataset_lineage").fetchall() if _table(conn, "dataset_lineage") else ():
            lineage.append((name, key))
            with suppress(ValueError, TypeError):
                stored[name] = loads(text)
        self.sharing, overlaps = {}, _overlaps(conn) if any(item["kind"] == "dataset" for item in self.items) else {}
        archived = _table(conn, "method_archive")
        for item in self.items:
            if item["kind"] == "dataset":
                data = {key for name, key in lineage if name == item["subject"]} | {item.get("data")} - {None, ""}
                item["names"] = {item["subject"], *(name for name, key in lineage if key in data)}
                item["tables"] = [item["table"]] if isinstance(item.get("table"), dict) else []
                # Saved again in another form, the same table has another file hash. Before a split only its columns show that.
                item["names"] |= {name for name, table in stored.items() if any(_same(known, table) for known in item["tables"])}
                item["tables"] += [stored[name] for name in item["names"] if name in stored]
                item["hashes"] = set(item.get("sha256") or ())
                for (text,) in conn.execute("SELECT record FROM dataset_splits WHERE dataset_id IN (SELECT value FROM json_each(?))",
                                            (json.dumps(sorted(item["names"])),)):
                    with suppress(ValueError, KeyError, TypeError):
                        item["hashes"].add(loads(text)["source"]["sha256"])
                for name in _sharing(overlaps, item["names"]):
                    self.sharing.setdefault(name, []).append(item)
            elif item["kind"] == "method":
                item["closures"] = {row[0] for row in conn.execute("SELECT sha256 FROM method_archive WHERE kind='manifest' AND instr(body, ?)",
                                    (json.dumps(item["subject"] if SHA.fullmatch(item["subject"]) else f"recipes/{item['subject']}.py").encode(),))} if archived else set()
        self.linked = any(item.get("closures") for item in self.items)
        self.built = any(item["kind"] == "build" for item in self.items)

    def _reaches(self, item, fact):
        kind, subject = item["kind"], item["subject"]
        if kind == "run":
            return fact["id"] == subject
        if kind == "dataset":
            return bool(item["names"] & fact["datasets"] or item["hashes"] & fact["sha256"])
        if kind == "method":
            return subject in fact["methods"] or fact.get("closure") in item["closures"]
        return subject == (fact["model"] if kind == "configuration" else fact.get("build"))

    def _load(self, where="", values=()):
        conn, found = self.db.db, {}
        for row in conn.execute(_FACTS + where, values):
            found[row["id"]] = _fact(row)
        single = len(found) == 1 and where
        if self.linked:
            query = "SELECT run_id, closure_sha256 FROM method_archive_links" + (" WHERE run_id=?" if single else "")
            for run_id, closure in conn.execute(query, values if single else ()):
                if run_id in found:
                    found[run_id]["closure"] = closure
        if self.built:
            for run_id, text in conn.execute("SELECT ref, record FROM standing_log WHERE kind='build'" + (" AND ref=?" if single else ""), values if single else ()):
                if run_id in found:
                    try:
                        found[run_id]["build"] = loads(text)["build"]
                    except MALFORMED:
                        raise Unreadable(f"The build that made the run {run_id} cannot be read, so it is unknown whether the run is still in good standing. "
                                         "Restore the state folder from a backup.") from None
        return found

    def of(self, run_id):
        """The items that reach one record, found by following what it rests on."""
        if not self.items:
            return []
        if self._all is not None:
            return self._all.get(run_id, [])
        if run_id not in self.known:
            found, waiting, seen = {}, [run_id], set()
            while waiting:
                name = waiting.pop()
                if name in seen:
                    continue
                seen.add(name)
                if name not in self.facts:
                    self.facts.update(self._load(" WHERE id=?", (name,)))
                fact = self.facts.get(name)
                if fact:
                    found.update((item["id"], item) for item in self.items if self._reaches(item, fact))
                    waiting += fact["up"]
            self.known[run_id] = [item for item in self.items if item["id"] in found]
        return self.known[run_id]

    def every(self):
        """{run ID: items} for all affected records, in one pass over the journal."""
        if not self.items:
            return {}
        if self._all is None:
            conn = self.db.db
            key = None
            if warm.enabled():
                counted = [conn.execute(f"SELECT count(*), max({'seq' if name in ('events', 'standing_log') else 'rowid'}) FROM {name}").fetchone()
                           for name in ("runs", "events", "standing_log", "dataset_lineage", "method_archive_links") if _table(conn, name)]
                ends = conn.execute("SELECT (SELECT id FROM runs ORDER BY rowid LIMIT 1), (SELECT id FROM runs ORDER BY rowid DESC LIMIT 1)").fetchone()
                key = warm.digest("standing", str(self.state.resolve()), [tuple(row) for row in counted], tuple(ends), [item["id"] for item in self.items])
            stored = warm.get(key) if key else None
            if stored is None:
                facts, children = self._load(), {}
                for fact in facts.values():
                    for name in fact["up"]:
                        children.setdefault(name, []).append(fact["id"])
                stored = {}
                for item in self.items:
                    waiting = [name for name, fact in facts.items() if self._reaches(item, fact)]
                    seen = set(waiting)
                    while waiting:
                        for name in children.get(waiting.pop(), ()):
                            if name not in seen:
                                seen.add(name)
                                waiting.append(name)
                    for name in seen:
                        stored.setdefault(name, []).append(item["id"])
                if key:
                    warm.put(key, stored)
            by_id = {item["id"]: item for item in self.items}
            self._all = {name: [by_id[identifier] for identifier in found] for name, found in stored.items()}
        return self._all

    def data(self, identifiers, hashes=(), rows=None):
        """The items that reach data which a new study wants to use. ``rows`` gives its table, for data that was never split: it can be the same in another form."""
        fact, items = {"datasets": set(identifiers), "sha256": set(hashes)}, [item for item in self.items if item["kind"] == "dataset"]
        table = exposure._lineage(rows) if rows and items else None
        return [item for item in items if self._reaches(item, fact) or table and any(_same(known, table) for known in item["tables"])]

    def shared_rows(self, run_id=None, names=()):
        """{} or a sentence about data that is not withdrawn itself and holds rows of a dataset that is. It may be used."""
        if self.sharing and run_id is not None:
            if run_id not in self.facts:
                self.facts.update(self._load(" WHERE id=?", (run_id,)))
            names = self.facts[run_id]["datasets"] if run_id in self.facts else ()
        items = {item["id"]: item for name in names for item in self.sharing.get(name, ())}.values()
        if not items:
            return {}
        # One hidden dataset is enough to name none.
        what = (", ".join(sorted({f"{item['subject']}, which is {STATES[item['log']]}" for item in items})) if all(map(visible, items))
                else "another dataset that is not in good standing")
        return {"shared_rows": f"This data shares rows with {what}. It is not withdrawn itself. Check whether the shared rows are the problem."}

    @property
    def why(self):
        return DAMAGED if self.damaged else LOST

    def note(self, items):
        """What a reader is told: the fixed sentence, and the causes this request may know."""
        if self.lost:
            return {"state": UNCLEAR, "note": self.why, "missing_entries": self.lost}
        shown = [item for item in items if visible(item)]
        state = UNCLEAR if len(shown) < len(items) else "withdrawn" if any(item["log"] == "withdraw" for item in items) else "suspended"
        return {"state": state, "note": NOTE, "causes": [described(item) for item in shown]}

    def notes(self, run_id):
        """{} for a record in good standing. Otherwise the field to show with it."""
        if run_id is None or not self:
            return {}
        items = self.of(run_id)
        return {"standing": self.note(items)} if items or self.lost else {}

    def method(self, method):
        """The items about a method that is installed now: its name, its hash or any program file it would run."""
        wanted = {item["subject"]: item for item in self.items if item["kind"] == "method"}
        method = method if wanted and isinstance(method, dict) else {}
        module, present = method.get("module"), {method.get("module"), method.get("implementation_sha256")}
        if source := methods.installed(module, archive.ROOT):
            files = archive.closure(module, source)
            present |= {sha256(source).hexdigest() for source in files.values()} | {Path(name).stem for name in files if name.startswith("recipes/")}
        return [item for name, item in wanted.items() if name in present]

    def idea(self, profile_id, profile=None, method=True):
        """The notes of an idea: the discovery run it came from and the method it would be tested with."""
        key = profile_id, (profile or {}).get("revision"), method
        if key not in self.known:
            from . import profiles
            items = []
            with suppress(ValueError, OSError, KeyError, TypeError):
                profile = profile or profiles.get_profile(self.state, profile_id)
                source = (profile.get("discovery") or {}).get("discovery_run")
                items = [*(self.of(source) if source else []), *(self.method(profile["research"].get("analysis_method")) if method else [])]
            self.known[key] = items
        items = self.known[key]
        return {"standing": self.note(items)} if items else {}


def _overlaps(conn):
    """{dataset ID: IDs recorded as sharing rows with it when it was split}."""
    found = {}
    for name, text in conn.execute("SELECT dataset_id, record FROM dataset_lineage") if _table(conn, "dataset_lineage") else ():
        with suppress(ValueError, TypeError):
            found[name] = set(loads(text).get("overlaps") or ())
    return found


def _same(one, other):
    with suppress(KeyError, TypeError, AttributeError):
        return exposure._same_table(one, other)
    return False


def _sharing(overlaps, names):
    """The other datasets that share rows with these, whichever of the two was split first."""
    found = set()
    for name, others in overlaps.items():
        found |= others if name in names else {name} if others & names else set()
    return found - names


def visible(item):
    """Whether this request may know what was withdrawn. A method, model or build is not data."""
    operation = gate.current()
    if operation is None:
        return True
    if item["kind"] == "dataset":
        return operation.visible("boundary:use_cached_result", [(item["subject"],)])[(item["subject"],)]
    return item["kind"] != "run" or bool(gate.readable([item], lambda found: [found["subject"]]))


def described(item):
    # Under a policy the reason for a method, model or build is kept back: free text can name data this request may not know.
    reason = item["reason"] if gate.current() is None or item["kind"] in ("dataset", "run") else "Ask the person who recorded it."
    return {"item_id": item["id"], "state": STATES[item["log"]], "kind": item["kind"], "subject": item["subject"], "at": item["at"], "by": item["by"],
            "reason": reason, "lifted_when": item["lifted_when"], "identity": item["identity"]}


# ---------------------------------------------------------------- what readers and writers call

def notes(state, run_id):
    """{} for a record in good standing. Otherwise the field to show with it."""
    with Standing(state) as found:
        return found.notes(run_id)


def shown(state, run_id):
    """The same for a reader, who is also told when the data only shares rows with withdrawn data."""
    with Standing(state) as found:
        return found.notes(run_id) or found.shared_rows(run_id)


def catalog(state, entries):
    """The standing beside each dataset of a list."""
    with Standing(state) as found:
        for entry in entries if found else ():
            items = found.data([entry["dataset_id"]], [entry["sha256"]])
            entry.update({"standing": found.note(items)} if items or found.lost else found.shared_rows(names=[entry["dataset_id"]]))
    return entries


def weighed_with(state, runs):
    """What stands beside a validated result when other holdouts of its family are no longer in good standing.

    ``runs`` maps the run ID of each to its holdout. Returns (sentence, whether the causes may be known), or None.
    """
    with Standing(state) as found:
        bad = [name for name in runs if found.notes(name)]
        if not bad:
            return None
        out = {runs[name] for name in bad}
        if found.lost or not all(visible(item) for name in bad for item in found.of(name)) or len(gate.readable(bad, lambda name: [name])) < len(bad):
            return "Something it was weighed with is no longer in good standing.", False
        return (f"{len(out)} of the other holdouts {'is' if len(out) == 1 else 'are'} no longer in good standing and "
                f"{'counts' if len(out) == 1 else 'count'} as support no longer."), True


def require(state, run_id, *, db=None):
    """Refuse new use of a record that is not in good standing."""
    with Standing(state, db) as found:
        refuse(found.notes(run_id))


def refuse(noted):
    if noted:
        causes = "; ".join(f"{cause['kind']} {cause['subject']} is {cause['state']} (item {cause['item_id']})" for cause in noted["standing"].get("causes", ()))
        raise coded("not_in_good_standing", noted["standing"]["note"] + (f" {causes}." if causes else "")
                                            + (" Record each missing entry again with withdraw --replaces: " + ", ".join(noted["standing"]["missing_entries"]) + "."
                                               if noted["standing"].get("missing_entries") else " A person other than the one who caused it can lift it with lift-standing."))


def overlay(state, findings, run_id=None):
    """Put the standing on recalled findings. Such a finding is no longer evidence, whatever its numbers verify to."""
    if not findings:
        return findings
    with Standing(state) as found:
        if not found:
            return findings
        if run_id is None:
            found.every()
        for finding in findings:
            noted = found.notes(finding.get("run_id"))
            if not noted:
                finding.update(found.shared_rows(finding.get("run_id")))
            else:
                finding.update(noted, verification=finding.get("evidence_status"))
                if finding["verification"] == "verified":
                    finding.update(evidence_status=noted["standing"]["state"], evidence_reason=noted["standing"]["note"],
                                   conclusion=noted["standing"]["state"], revisit=None)
    return findings


def ideas(state, statuses):
    """Put the standing on ideas whose discovery run or method is not in good standing."""
    with Standing(state) as found:
        for status in statuses if found.items else ():
            noted = {} if "standing" in status else found.idea(status.get("profile_id"))
            if noted:
                status.update(noted, next_step="Do not start work on this idea. Read its standing for the cause and for what lifts it.")
    return statuses


def require_sources(state, value):
    """Refuse a decision that would count records as support when one of them is not in good standing."""
    with Standing(state) as found:
        for name in gate.mentioned(value) if found else ():
            refuse(found.notes(name))


_CLAIMS = ("conclusion", "evidence_status", "verification_status")


def marked(state, value):
    """A saved document, such as a briefing or a reflection, with today's standing on every record it speaks of."""
    if not isinstance(value, dict | list) or not value:
        return value
    try:
        found = Standing(state)
    except (sqlite3.Error, OSError):
        # The journal cannot say whether anything was withdrawn. That is not the same as nothing.
        return {**value, "standing": {"state": "unknown", "note": "The journal cannot be read, so the standing of the records named here is unknown."}} if (
            isinstance(value, dict) and gate.mentioned(value)) else value
    with found:
        if not found:
            return value
        named = set(gate.mentioned(value))
        if len(named) > 50:
            found.every()
        bad = {name: noted for name in named if (noted := found.notes(name))}

        def renewed(item):
            """A number of attempts that was saved before other holdouts of the family were withdrawn says so."""
            run_id = next((part[key] for part in (item, item.get("latest_outcome") or {}) for key in _KEYS if isinstance(part.get(key), str)), None)
            if run_id is None or run_id in bad or "no longer in good standing" in item["attempts_note"]:
                return item["attempts_note"]
            from . import attempts
            now_ = attempts.weighed_now(state, run_id)
            return item["attempts_note"] + (f" Since then: {now_} Recall this result for its assessment now." if now_ else "")

        def walk(item):
            if isinstance(item, list):
                return [walk(part) for part in item]
            if not isinstance(item, dict):
                return item
            result = {key: walk(part) for key, part in item.items() if key != "standing"}
            noted = next((bad[item[key]] for key in _KEYS if isinstance(item.get(key), str) and item[key] in bad), None)
            if isinstance(item.get("attempts_note"), str):
                result["attempts_note"] = renewed(item)
            outcome = result.get("latest_outcome")
            if noted is None and isinstance(outcome, dict) and "standing" in outcome:
                noted = {"standing": outcome["standing"]}
                if "research_status" in result:
                    result["research_status"] = outcome["standing"]["state"]
                    result["next_step"] = "Do not rely on this result. Review its standing before considering further work."
            if noted is None and isinstance(item.get("profile_id"), str):
                # An idea that would run a withdrawn method now can have an older study that ran another one.
                recorded = any(isinstance(item.get(key), str) for key in _KEYS)
                noted = found.idea(item["profile_id"], item if isinstance(item.get("research"), dict) and "revision" in item else None, method=not recorded) or None
            if noted:
                claims = {key: noted["standing"]["state"] for key in _CLAIMS if key in result}
                if "evidence_status" in claims and "conclusion" in claims:
                    result.setdefault("recorded_evidence_status", (result.get("when_saved") or result)["evidence_status"])
                    result.pop("rationale", None)
                    if "revisit" in result:
                        result["revisit"] = None
                if claims.get("conclusion", result.get("conclusion")) != result.get("conclusion"):
                    result.setdefault("recorded_conclusion", result["conclusion"])
                result.update(claims, **noted)
            elif "lesson_id" in item and '"standing":' in encode(result):
                result["standing"] = {"state": UNCLEAR, "note": "A source of this lesson is not in good standing. It cannot be counted as support."}
            elif "standing" in item and item["standing"] is not None:
                result["standing"] = item["standing"]
            return result

        result = walk(value)
        if bad and isinstance(result, dict) and "standing" not in result:
            result["standing"] = {"state": UNCLEAR, "note": found.why if found.lost else
                                  "Some records named here are not in good standing. They cannot be counted as support.", "runs": sorted(bad)}
        return result


# ---------------------------------------------------------------- withdrawing and lifting

def _subject(state, kind, subject, *, ask=True):
    """Check that a subject exists where Jarvis can know that, and note what recognises it under another ID."""
    if kind not in KINDS:
        raise coded("request_invalid", f"Choose what to withdraw: {', '.join(KINDS)}.")
    if not isinstance(subject, str) or not subject.strip():
        raise coded("request_invalid", "Name what is withdrawn.")
    subject, extra = subject.strip(), {}
    if kind == "run" and ask:
        gate.record(subject)
    if kind == "dataset":
        if ask and gate.current():
            gate.current().data("boundary:use_cached_result", [subject])
        from . import datasets
        entry = None
        with suppress(OSError, ValueError):
            entry = datasets.registry(datasets.ROOT).get(subject)
        extra["sha256"] = [entry["sha256"]] if entry else []
        with suppress(OSError, ValueError, KeyError, IndexError, csv.Error):  # Without the file only its hash and its splits say what is the same.
            if entry and (rows := datasets._snapshot({subject: entry}, subject)[1]):
                extra["table"] = exposure._lineage(rows)
    if kind in ("configuration", "build") and not SHA.fullmatch(subject) or kind == "method" and not (SHA.fullmatch(subject) or subject.isidentifier()):
        raise coded("request_invalid", "Give the SHA-256 of the " + ("method version, or its module name for every version." if kind == "method" else
                                       "model configuration, from server.py configuration or the run." if kind == "configuration" else "build, from preflight."))
    return subject, extra


def enter(db, action, kind, subject, extra, record, *, lifted_when=None, caused_by=None, replaces=None):
    """Append a withdrawal inside the caller's transaction."""
    if kind == "run" and not db.contains(subject):
        raise coded("record_unknown", "Unknown run ID.")
    if kind == "dataset":
        extra = {**extra, "data": exposure.data_key(db, subject)}
        if not extra.get("sha256") and not db.db.execute("SELECT 1 FROM dataset_splits WHERE dataset_id=?", (subject,)).fetchone():
            raise coded("dataset_unknown", f"Unknown dataset ID: {subject}. Nothing was withdrawn.")
    who = record.get("host_identity") and gate.authors(gate.current().state, subject) if kind == "run" else ()
    return append(db, action, {**record, "kind": kind, "subject": subject, **extra, "caused_by": list(dict.fromkeys([*([caused_by.strip()] if caused_by else []), *(who or ())])),
                               "lifted_when": lifted_when or "A different person records why it can be relied on again.",
                               **({"replaces": replaces} if replaces else {})})


def withdraw(state, kind, subject, *, reason, by, suspend=False, caused_by=None, lifted_when=None, replaces=None):
    """Stop the use of something. Nothing is changed or deleted. Returns the item and all it reaches."""
    record = person(by, reason)
    subject, extra = _subject(state, kind, subject)
    action = "suspend" if suspend else "withdraw"
    identifier = write(state, lambda db: enter(db, action, kind, subject, extra, record, lifted_when=lifted_when, caused_by=caused_by, replaces=replaces))
    problem = _mark(state, identifier)
    return {**affected(state, identifier), **({"mark": f"This entry is only in the journal. An older journal put back would not show that it is missing. {problem}"} if problem else {})}


def lift(state, item_id, *, reason, by):
    """End one withdrawal or suspension. Needs a person who did not cause it, and under a policy a signed decision."""
    record = person(by, reason)

    def item_of(db):
        item = next((item for item in withdrawn(db.db)[0] if item["id"] == item_id), None)
        # A hidden item and an unknown one give the same answer.
        if item is None or not visible(item):
            raise coded("standing_unknown", "Unknown standing item.")
        if any(row["ref"] == item_id for row in read(db.db, "lift")[0]):
            raise coded("standing_lifted", "This item was already lifted.")
        involved = [item["by"], *item["caused_by"]]
        if item["by"] != MONITOR and same_person(record["by"], item["by"]) or any(same_person(record["by"], name) for name in item["caused_by"]):
            raise coded("needs_another_person", "The person who caused this item, or who recorded it, cannot lift it. Ask somebody else.")
        return item, involved

    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("standing_unknown", "Unknown standing item.")
    db = Journal.reader(state)
    try:
        item, involved = item_of(db)
    finally:
        db.db.close()
    operation = gate.current()
    if operation:
        operation.signed("boundary:lift_standing", "rely_on_result", authority.Subject("lift", digest({"kind": "lift", "item": item}), tuple(involved)))

    def end(db):
        item_of(db)  # Again under the lock: somebody else may have been first.
        return append(db, "lift", record, item_id)

    return {"lift_id": write(state, end), "item_id": item_id, **record, "standing": listed(state)}


def listed(state):
    """Every item that is active now, as far as this request may know."""
    with Standing(state) as found:
        shown = [described(item) for item in found.items if visible(item)]
        return {"items": shown, **({"missing_entries": found.lost, "note": found.why} if found.lost else {})}


# ---------------------------------------------------------------- everything an item reaches

def _stored(path, query):
    """Rows of another Jarvis file: (rows, problem)."""
    if not path.is_file():
        return [], None
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            return db.execute(query).fetchall(), None
    except sqlite3.Error as exc:
        return [], None if "no such table" in str(exc) else f"{path.name} cannot be read, so what it holds is unknown."


def affected(state, item_id):
    """All records that rest on one item, and what cannot be followed. Changes nothing."""
    state = Path(state)
    if not (state / "journal.sqlite3").is_file():
        raise coded("standing_unknown", "Unknown standing item.")
    with Standing(state) as found:
        everything, _, damaged = withdrawn(found.db.db)
        item = next((item for item in everything if item["id"] == item_id), None)
        if item is None or not visible(item):
            raise coded("standing_unknown", "Unknown standing item.")
        lifted = item_id not in {row["id"] for row in found.items}
        found.items, found._all, found.known = [item], None, {}
        found._prepare()
        reached = set(found.every())
        facts = found._load() if reached or item["kind"] == "dataset" else {}
        runs = [{"run_id": name, "action": fact["action"], "status": fact["status"], "created": fact["created"],
                 **({"dataset_ids": sorted(fact["datasets"])} if fact["datasets"] else {}), **({"partition": fact["role"]} if fact["role"] else {})}
                for name, fact in facts.items() if name in reached]
        missing = _not_followed(found, item, facts)
        exports = _exports(found.db.db, facts, reached)
    related = _related(state, found, reached, missing)
    groups = {"runs": gate.readable(runs, lambda run: [run["run_id"]]), "exports": gate.readable(exports, lambda entry: [entry["run_id"]]),
              **{name: gate.readable(entries, lambda entry: entry["run_ids"]) for name, entries in related.items()}}
    groups = {name: [{key: value for key, value in entry.items() if key != "run_ids"} for entry in entries] for name, entries in groups.items()}
    return {"item": described(item), "lifted": lifted, "affected": groups, "counts": {name: len(entries) for name, entries in groups.items()},
            "cannot_be_followed": [*([f"{DAMAGED} Entries: {', '.join(damaged)}."] if damaged else []), *missing, *OUTSIDE]}


def _exports(conn, facts, reached):
    """Every way a record left Jarvis: files, packets for an independent calculation or a review, and delivered traces."""
    found = [{"export_id": row["id"], "run_id": row["ref"], "what": row["what"], "destination": row["destination"], "at": row["at"]}
             for row in rows(conn, "export") if row["ref"] in reached]
    for kind, what, to in (("blind_packet", "blind-packet", "an independent calculation"), ("review_packet", "review-packet", "a review")):
        found += [{"export_id": loads(text)["packet_id"], "run_id": run_id, "what": what, "destination": f"handed out for {to}", "at": at}
                  for at, run_id, text in conn.execute("SELECT at, run_id, details FROM events WHERE kind=?", (kind,)) if run_id in reached]
    found += [{"export_id": "trace-" + run_id, "run_id": run_id, "what": "trace", "destination": "trace service", "at": facts[run_id]["created"]}
              for (run_id,) in conn.execute("SELECT id FROM runs WHERE json_valid(telemetry) AND json_extract(telemetry,'$.trace_id') IS NOT NULL") if run_id in reached]
    return found


def _related(state, found, reached, missing):
    """Conclusions, lessons, reflections, briefings and ideas that name an affected run."""
    from . import profiles
    result = {name: [] for name in ("ideas", "conclusions", "lessons", "reflections", "briefings")}

    def named(text):
        return sorted(set(gate._ID.findall(text)) & reached)

    sources = (("interpretations.sqlite3", "SELECT operation_id, payload FROM interpretations ORDER BY seq", "conclusions", "operation_id"),
               ("reflection.sqlite3", "SELECT revision, payload FROM revisions ORDER BY revision", "reflections", "revision"),
               ("daily.sqlite3", "SELECT briefing_id, items FROM briefings ORDER BY seq", "briefings", "briefing_id"))
    ideas = {}
    for directory in sorted((state / "profiles").glob("*")):
        with suppress(ValueError, OSError, KeyError, TypeError):
            source = (profiles.get_profile(state, directory.name).get("discovery") or {}).get("discovery_run")
            if source in reached:
                ideas[directory.name] = source
                result["ideas"].append({"profile_id": directory.name, "run_ids": [source]})
    lessons = {}
    from . import identity
    personal = identity.personal(state)
    for filename, query, name, label in sources:
        stored, problem = _stored((state if name == "conclusions" else personal) / filename, query)
        missing += [problem] if problem else []
        for identifier, text in stored:
            names = named(text)
            if names or name == "briefings" and any(idea in text for idea in ideas):
                entry = {label: identifier, "run_ids": sorted(set(gate._ID.findall(text)) - set(ideas))}
                if name == "conclusions":
                    payload = loads(text)
                    entry.update(run_id=payload["run_id"], conclusion=payload["conclusion"], recorded_at=payload["recorded_at"])
                result[name].append(entry)
            if name == "reflections":
                for lesson in loads(text).get("proposed_lessons") or ():
                    if isinstance(lesson, dict) and named(encode(lesson.get("sources"))):
                        lessons[lesson["lesson_id"]] = named(encode(lesson["sources"]))
    result["lessons"] = [{"lesson_id": name, "run_ids": ids} for name, ids in lessons.items()]
    conn = Journal.reader(state)
    try:
        result["lessons"] += [{"lesson_id": str(seq), "run_ids": [run_id]} for seq, run_id in
                              conn.db.execute("SELECT seq, run_id FROM events WHERE kind='lesson_draft'") if run_id in reached]
    finally:
        conn.db.close()
    return result


def _not_followed(found, item, facts):
    """What this journal shows it cannot answer for this item."""
    conn, missing = found.db.db, []
    if any(not fact["readable"] for fact in facts.values()):
        missing.append("A saved record that cannot be read. Run rebuild-memory and look at findings with evidence_status unreadable.")
    if item["kind"] == "dataset" and _table(conn, "dataset_lineage"):
        shares = _sharing(_overlaps(conn), item["names"])
        # Under a policy the sentence is always the same, because a name could be one this request may not know.
        named = "" if gate.current() else ": " + (", ".join(sorted(shares)) or "none known")
        if not item["tables"]:
            missing.append("The same data saved in another form, because its file could not be read when it was withdrawn.")
        missing.append(f"A dataset that shares only some rows with this one{named}. Withdraw it separately if those rows are the problem.")
    if item["kind"] == "configuration" and conn.execute("SELECT 1 FROM runs WHERE action='discovery' AND json_valid(output) AND json_extract(output,'$.mode')='live' "
                                                        "AND json_extract(output,'$.configuration') IS NULL").fetchone():
        missing.append("Discovery runs from before the model configuration was recorded.")
    if item["kind"] == "configuration":
        missing.append("What a chat client or an outside model wrote. Jarvis does not see which model that was.")
    if item["kind"] == "build":
        missing.append("Runs made while the host named no approved build. Their build was not recorded.")
    return missing


# ---------------------------------------------------------------- exports

def exporting(state, what, run_id, destination):
    """Before a file is written: refuse a record that is not in good standing, and keep where it goes. No entry means no file."""
    def add(db):
        if db.contains(run_id):
            require(state, run_id, db=db)
            append(db, "export", {"what": what, "destination": str(destination)}, run_id)
    if (Path(state) / "journal.sqlite3").is_file():
        write(state, add)


# ---------------------------------------------------------------- incidents

_LABEL = {"runs": ("run", "run_id"), "ideas": ("idea", "profile_id"), "conclusions": ("conclusion", "operation_id"), "lessons": ("lesson", "lesson_id"),
          "reflections": ("reflection", "revision"), "briefings": ("briefing", "briefing_id"), "exports": ("export", "export_id")}


def _references(groups):
    return [f"{_LABEL[name][0]}:{entry[_LABEL[name][1]]}" for name, entries in groups.items() for entry in entries]


def open_incident(state, kind, subject, *, reason, by, caused_by=None):
    """Suspend something and list everything and everybody concerned. Jarvis tells nobody by itself."""
    from . import monitoring
    record = person(by, reason)
    subject, extra = _subject(state, kind, subject)
    roles = monitoring.roles()

    def add(db):
        item = enter(db, "suspend", kind, subject, extra, record, caused_by=caused_by, lifted_when="The incident is closed and a different person lifts it.")
        return item, append(db, "incident", {**record, "item_id": item, "tell": roles}, item)
    item, incident = write(state, add)
    problem = _mark(state, item)
    return {**show_incident(state, incident), **({"mark": problem} if problem else {})}


def _incident(state, incident_id):
    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("incident_unknown", "Unknown incident.")
    db = Journal.reader(state)
    try:
        found = next((row for row in rows(db.db, "incident") if row["id"] == incident_id), None)
        item = next((row for row in withdrawn(db.db)[0] if found and row["id"] == found["item_id"]), None)
        if item is None or not visible(item):
            raise coded("incident_unknown", "Unknown incident.")
        return found, [row for row in rows(db.db, "incident_step", "incident_close") if row["ref"] == incident_id]
    finally:
        db.db.close()


def _told(entry):
    return {key: entry[key] for key in ("at", "by", "reason", "identity", "affected", "outcome") if key in entry}


def show_incident(state, incident_id):
    found, steps = _incident(state, incident_id)
    reach = affected(state, found["item_id"])
    outcomes = {name: step["outcome"] for step in steps for name in step.get("affected") or ()}
    references = _references(reach["affected"])
    closed = next((step for step in steps if step["log"] == "incident_close"), None)
    return {"incident_id": incident_id, "state": "closed" if closed else "open", "opened": _told(found), **reach,
            "people_to_tell": found["tell"], "nobody_was_told": "Jarvis sends nothing. Tell these roles yourself and record it as a step.",
            "steps": [_told(step) for step in steps if step["log"] == "incident_step" and set(step.get("affected") or ()) <= set(references)],
            "outcomes": {name: outcomes[name] for name in references if name in outcomes},
            "without_outcome": [name for name in references if name not in outcomes],
            **({"closed": _told(closed)} if closed else {})}


def step_incident(state, incident_id, *, note, by, affected_items=(), outcome=None):
    """Write down what was done. With an outcome it settles the affected items it names."""
    record = person(by, note)
    shown = show_incident(state, incident_id)
    if shown["state"] == "closed":
        raise coded("incident_closed", "This incident is closed. Open a new one.")
    if bool(affected_items) != bool(outcome and outcome.strip()):
        raise coded("request_invalid", "Name the affected items and their outcome together.")
    unknown = set(affected_items) - set(_references(shown["affected"]))
    if unknown:
        raise coded("request_invalid", "Not affected by this incident: " + ", ".join(sorted(unknown)) + ". Use the names in without_outcome.")

    def add(db):
        if any(row["ref"] == incident_id for row in rows(db.db, "incident_close")):
            raise coded("incident_closed", "This incident is closed. Open a new one.")
        append(db, "incident_step", {**record, **({"affected": sorted(set(affected_items)), "outcome": outcome.strip()} if affected_items else {})}, incident_id)
    write(state, add)
    return show_incident(state, incident_id)


def close_incident(state, incident_id, *, reason, by):
    """Close an incident once every affected item has an outcome. The suspension stays until somebody lifts it."""
    record = person(by, reason)
    shown = show_incident(state, incident_id)
    if shown["without_outcome"]:
        raise coded("incident_open", f"{len(shown['without_outcome'])} affected item(s) have no outcome yet: " + ", ".join(shown["without_outcome"][:20])
                                     + ". Record one for each with incident step.")
    if gate.current() and not _settled(state, incident_id):
        raise coded("incident_open", "Not every affected item has an outcome. Ask a person who may use all data concerned to close it.")

    def add(db):
        if any(row["ref"] == incident_id for row in rows(db.db, "incident_close")):
            raise coded("incident_closed", "This incident is already closed.")
        append(db, "incident_close", record, incident_id)
    write(state, add)
    return show_incident(state, incident_id)


def _settled(state, incident_id):
    """Whether every affected item has an outcome, also those this request may not see."""
    found, steps = _incident(state, incident_id)
    done = {name for step in steps for name in step.get("affected") or ()}
    with Standing(state) as standing:
        standing.items = [item for item in rows(standing.db.db, *STATES) if item["id"] == found["item_id"]]
        standing._all = None
        standing._prepare()
        reached = set(standing.every())
        groups = {"runs": [{"run_id": name} for name in reached], "exports": _exports(standing.db.db, standing._load(), reached)}
    groups.update(_related(Path(state), None, reached, []))
    return set(_references(groups)) <= done

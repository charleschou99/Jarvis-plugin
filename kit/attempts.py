"""The register of attempts: how many things were tried before a result was picked.

``Journal.start`` writes one entry for every study in the transaction that creates its run, so it exists before any row
is read and before anything can fail. ``Journal.finish`` appends how it ended. A process that dies leaves an entry
without an ending. The tables are append-only and live in the journal:

  attempts         one row per study, or one per declaration of work done outside Jarvis
  attempt_events   endings, notes by a person, links
  attempt_keys     what an attempt has in common with others. Attempts that share a key, directly or through others, are
                   one economic family. A key is only ever added, so a link cannot be undone

Keys come from the profile (all its revisions), the ideas it was declared distinct from, the discovery run behind it, the
same method, measure, benchmark, universe and event definition, the dataset and every dataset with the same data or
shared rows, the family named in a locked protocol, and links made by a person.

``assess`` reads all of it and changes nothing. It compares the register with the runs, the exposure register and the
recorded model calls. What does not add up is a gap, and a gap makes the history incomplete.

An evidence plan adds what was tried elsewhere, as its person states it, and the tries of the research job the idea comes from. Every
revision of an idea states the whole number again, so the highest one counts. The number has to cover what Jarvis has on record beside the
study, see ``kit/checks``. Those that were on record when the plan was approved are counted already, so only what goes beyond them is added, and the
statement says how many were taken to be the same. What was tried after the approval no plan can have stated, so it always adds to the number. After
a search the plan names the chosen attempt, and ``attempts_elsewhere`` holds the later ones of that job: they are on record too. The tries of a job are read when a study is registered
and kept with it, because a job folder can go away and what was tried before the choice is what matters. A job that searched the
dataset of a study counts also when the plan does not name it. ``known`` answers how much is known in one number.

Without a locked protocol a result can be validated only if nothing else in its family was a search or contradicts it.
``_search`` holds that rule. Known limits: work outside
Jarvis is counted only if somebody declares it, and someone who can rewrite the whole state folder can remove an entry
together with every trace of it. An idea reworded in its question and hypothesis and tested on unrelated data is a new
family until a person links it. The duplicate check lists related ideas that are not counted, and it can miss such an idea.

Under an access policy the whole family still decides. If the request may not know all of it, the only answer is
``CLOSED``: no count, no decision and no validated result. See ``History.closed_to``.
"""
from collections import Counter
from contextlib import closing, suppress
import json
import math
import os
from pathlib import Path
import platform
import re
import sqlite3
import uuid

from .store import MALFORMED, Journal, Unreadable, cause, clean, coded, digest, encode, loads, now

SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, at TEXT NOT NULL, source TEXT NOT NULL, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attempt_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, attempt INTEGER NOT NULL REFERENCES attempts(seq), at TEXT NOT NULL,
    kind TEXT NOT NULL, details TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS attempt_events_by_attempt ON attempt_events(attempt, kind);
CREATE TABLE IF NOT EXISTS attempt_keys (
    key TEXT NOT NULL, attempt INTEGER NOT NULL REFERENCES attempts(seq), PRIMARY KEY (key, attempt)) WITHOUT ROWID;
""" + "".join(f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table}
BEGIN SELECT RAISE(ABORT, 'The register of attempts is append-only.'); END;
""" for table in ("attempts", "attempt_events", "attempt_keys") for action in ("UPDATE", "DELETE")) + """
CREATE TRIGGER IF NOT EXISTS attempts_keep BEFORE INSERT ON attempts
WHEN EXISTS (SELECT 1 FROM attempts WHERE id=NEW.id OR seq=NEW.seq)
BEGIN SELECT RAISE(ABORT, 'This attempt is already registered.'); END;
CREATE TRIGGER IF NOT EXISTS attempt_events_keep BEFORE INSERT ON attempt_events
WHEN EXISTS (SELECT 1 FROM attempt_events WHERE seq=NEW.seq)
BEGIN SELECT RAISE(ABORT, 'The register of attempts is append-only.'); END;
"""
ENDINGS = ("completed", "failed", "refused", "aborted", "unfinished", "declared")
# What the status of a study in the journal and the ending of its attempt can be together. Both are written at once.
_TOGETHER = {"ok": ("completed",), "failed": ("failed", "refused"), "running": ("aborted", "unfinished")}
NOTES = ("discarded", "used_for_selection")
# A confirmation is a holdout of its own: rows that did not exist when the design was approved.
HELD = ("holdout", "confirmation")
SHOWN = 50
UNVERIFIED = "Jarvis cannot check work done outside it. This is what a person stated."
# The one answer about a family that this request may not fully see. It must not depend on what is closed, or on how much.
CLOSED = ("Some of what may count for this research family is outside what this request may use. So no number of attempts and no decision "
          "is given here, and this result cannot count as validated. Only a request that may use all data of this workspace at once can assess it.")
UNREADABLE = "The records that say how much was tried cannot be read, so this result cannot count as validated. Restore the state folder from a backup."
WORDS = re.compile(r"[^\w]+")


# ---------------------------------------------------------------- one attempt

def _plain(value):
    return " ".join(WORDS.sub(" ", str(value or "")).casefold().split())


def _worker():
    """Enough to tell later whether the process that registered an attempt is still there."""
    return {"host": digest(platform.node())[:16], "pid": os.getpid(), "started": _started(os.getpid())}


def _started(pid):
    """When a process started, "unknown" if it exists and cannot say, or None if there is no such process."""
    if os.name == "nt":
        # os.kill(pid, 0) would send a console event on Windows.
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return "unknown" if ctypes.get_last_error() == 5 else None
        try:
            code, times = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
            if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:
                return None
            if not kernel.GetProcessTimes(handle, *map(ctypes.byref, times)):
                return "unknown"
            return str(times[0].dwHighDateTime << 32 | times[0].dwLowDateTime)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        return "unknown"
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as stat:
            return stat.read().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return "unknown"


def _died(worker):
    """True only when it is certain. Another machine, or a process that will not say, leaves the attempt unfinished."""
    if not isinstance(worker, dict) or worker.get("host") != digest(platform.node())[:16] or type(worker.get("pid")) is not int:
        return False
    started = _started(worker["pid"])
    return started is None or "unknown" not in (started, worker.get("started")) and started != worker.get("started")


def alive(db, run_id):
    """True only when it is certain that the process of a study runs on this computer. ``_died`` is as careful in the other direction."""
    row = db.db.execute("SELECT CASE WHEN json_valid(record) THEN json_extract(record, '$.worker') END FROM attempts WHERE id=?", (run_id,)).fetchone()
    worker = loads(row[0]) if row and row[0] else None
    if not isinstance(worker, dict) or worker.get("host") != digest(platform.node())[:16] or type(worker.get("pid")) is not int:
        return False
    return _started(worker["pid"]) == worker.get("started") not in (None, "unknown")


def _output(db, run_id, action):
    """A parent record, or an empty one. An unreadable record must not stop an attempt from being written down."""
    try:
        run = db.get(run_id) if run_id else None
        if run and run["action"] == action:
            return {**run, "input": run["input"] or {}, "output": run["output"] or {}}
    except (ValueError, KeyError, TypeError):
        pass
    return {"id": None, "parent": None, "created": None, "input": {}, "output": {}}


def _ancestors(state, profile):
    """The profiles an idea was declared distinct from, and the ones those were declared distinct from."""
    from . import profiles
    found, waiting = [], list(profile.get("acknowledged_distinct_from") or [])
    while waiting:
        name = waiting.pop(0)
        if name not in found:
            found.append(name)
            with suppress(ValueError, OSError, KeyError, TypeError):
                waiting += profiles.get_profile(state, name, whole=True).get("acknowledged_distinct_from") or []
    return found


def _closed_repeats(state, profile):
    """Closed ideas with the same hypothesis. The duplicate check could not name them, so nobody was asked about them."""
    from . import design, gate, profiles
    stated, found = (profile.get("research") or {}).get("hypothesis") or "", []
    for name in sorted(gate.closed_ideas()) if stated.strip() else ():
        with suppress(ValueError, OSError, KeyError, TypeError):
            other = profiles.get_profile(state, name, whole=True)
            if other["topic_id"] == profile.get("topic_id") and design.agrees("hypothesis", stated, other["research"]["hypothesis"]):
                found.append(name)
    return found


def _settings(method):
    return {key: value for key, value in method.items()
            if key not in ("name", "method", "calculation", "implementation_sha256", "module", "checks", "required_inputs", "implementation_requirements")}


def _idea_keys(state, profile, research, method, protocol):
    keys = []
    if profile.get("profile_id"):
        keys += ["profile:" + name for name in dict.fromkeys((profile["profile_id"], *_ancestors(state, profile), *_closed_repeats(state, profile)))]
    if run := (profile.get("discovery") or {}).get("discovery_run"):
        keys.append("discovery:" + run)
    if method:
        # The same calculation for the same universe and events, whatever the idea is called.
        keys.append("idea:" + digest([method.get("module") or _plain(method.get("name")), _settings(method), research.get("metric"),
                                      research.get("benchmark"), _plain(research.get("universe")), _plain(research.get("event_definition"))]))
    if protocol and protocol.get("family"):
        keys.append("family:" + _plain(protocol["family"]))
    return keys


def _data_keys(db, identifiers):
    """The datasets themselves, their data under any other name, and every dataset that shares rows with them."""
    keys = ["dataset:" + name for name in identifiers]
    lineage = db.db.execute("SELECT 1 FROM sqlite_master WHERE name='dataset_lineage'").fetchone()
    for name in identifiers if lineage else ():
        row = db.db.execute("SELECT data, record FROM dataset_lineage WHERE dataset_id=?", (name,)).fetchone()
        if row:
            keys.append("data:" + row[0])
            for other in loads(row[1]).get("overlaps", ()):
                keys.append("dataset:" + other)
                match = db.db.execute("SELECT data FROM dataset_lineage WHERE dataset_id=?", (other,)).fetchone()
                keys += ["data:" + match[0]] if match else []
    return list(dict.fromkeys(keys))


def _models(db, profile):
    """The model calls behind an idea, from the run that proposed it."""
    run = _output(db, (profile.get("discovery") or {}).get("discovery_run"), "discovery")
    calls = (run.get("telemetry") or {}).get("generations") or []
    return [{"run_id": run["id"], "stage": call.get("name"), "model": call.get("model"), "prompt_sha256": call.get("prompt_hash")} for call in calls]


def _copies(db, identifiers):
    """These datasets and every other one that holds the same data or shares rows with it."""
    found = db.db.execute("SELECT dataset_id, data, record FROM dataset_lineage").fetchall() if _table(db, "dataset_lineage") else ()
    tables = {name: (data, loads(record).get("overlaps", ())) for name, data, record in found}
    own = [(name, *tables[name]) for name in identifiers if name in tables]
    return {*identifiers, *(other for other, (data, shared) in tables.items() for name, mine, overlaps in own if data == mine or other in overlaps or name in shared)}


def _searched(db, named, identifiers, approved=None):
    """{"jobs": {job ID: tries}, "before_approval": {job ID: tries}} of the research job an idea comes from, of every other job on the same prices, and
    of every job that searched the data of these datasets, under whatever ID. ``approved`` is when the plan was approved. Without it nothing is shown to be earlier.

    None if a named job cannot be counted: it is not here, it has no such attempt, or a record that may hold more tries is damaged.
    Without a named job, damaged records and closed ones are left alone, because most of them have nothing to do with this study.
    """
    from . import gate, identity, scope
    state = scope.folder(db)
    if named is None and (not (Path(state) / "research").is_dir() or gate.unmet(state)):
        return {}
    from lab import report
    from lab.engine import Lab, LabError
    try:
        jobs, damaged = Lab(state).jobs()
        cited = next((job for job in jobs if named and job.id == named["job_id"]), None)
        if named and (damaged or cited is None or named["attempt"] not in {attempt["attempt"] for attempt in cited.of("attempt")}):
            return None
        same = _copies(db, identifiers)
        found = [job for job in jobs if cited and report._prices(job) == report._prices(cited) or (job.entries[0].get("study") or {}).get("dataset_id") in same]
        return {"jobs": {job.id: len(job.of("attempt")) for job in found}, "before_approval": {
            job.id: sum(approved is not None and entry["at"] < approved for entry in job.of("attempt")) for job in found}} if found else {}
    except (LabError, identity.IdentityError, OSError, AttributeError, *MALFORMED):
        return None if named else {}


def _carried(db, approved):
    """The approval in which a person decided about the design, for one that was only carried to other code. Otherwise the approval itself."""
    return _output(db, (approved["output"].get("carried") or {}).get("approval_id"), "approve") if "carried" in approved["output"] else approved


def _seen_at(db, approval_id):
    """When an approval was written down, by the clock of its event. Whoever approved then can have known what was on record before."""
    row = db.db.execute("SELECT at FROM events WHERE run_id=? AND kind='eval' ORDER BY seq LIMIT 1", (approval_id,)).fetchone()
    return row and row[0]


def repeats(db, run_id):
    """The training runs that tried the same design on the same rows, this one included, in order. Code that was attached to an unchanged design is no other
    design. For a study on a holdout or on later data it is that study alone: neither is used twice. What was found about one of them, such as an
    objection, stands against each: training again takes nothing back."""
    if not _table(db, "attempt_keys"):
        return [run_id]
    found = [row[0] for row in db.db.execute(
        "SELECT DISTINCT o.id FROM attempts a JOIN attempt_keys k ON k.attempt=a.seq JOIN attempt_keys s ON s.key=k.key JOIN attempts o ON o.seq=s.attempt "
        "WHERE a.id=? AND k.key LIKE 'same:%' AND CASE WHEN json_valid(a.record) THEN coalesce(json_extract(a.record, '$.partition'), 'training')='training' END ORDER BY o.seq", (run_id,))]
    return found if run_id in found else [run_id]


def describe(db, state, parent, arguments):
    """What is known about a study before it starts: (record, keys). It reads the approved order and never a data row."""
    from . import datasets
    order = _output(db, parent, "order")
    approved = _output(db, order["parent"], "approve")
    brief = order["output"].get("approved") or {}
    profile = order["input"].get("profile_snapshot") or {}
    method = brief.get("analysis_method") or order["output"].get("recipe") or {}
    protocol, plan = brief.get("protocol"), brief.get("evidence_plan")
    stated = brief.get("specification") or {}
    identifiers = [name for name in (arguments.get(key) for key in ("dataset_id", "ledger_dataset_id", "marks_dataset_id")) if isinstance(name, str)]
    try:
        split = (datasets.split_record(db, identifiers[0]) or {}).get("rule") if identifiers else None
    except ValueError:
        split = None
    # Two attempts with one design differ in nothing but their data. The cutoff belongs to the data. Code that was attached to an approved design
    # leaves the design as it was, so it stands under the code that the person approved.
    decided = ((_carried(db, approved)["output"].get("brief") or {}).get("analysis_method") or {}) if "carried" in approved["output"] else method
    design = digest([decided.get("module"), decided.get("implementation_sha256"), _settings(decided), brief.get("metric"), brief.get("benchmark"),
                     order["output"].get("unit"), brief.get("round_trip_cost"), brief.get("validation_criteria"),
                     {name: clause for name, clause in stated.items() if name not in ("mechanism", "falsifier", "assumptions", "splits")}])
    data = _data_keys(db, identifiers)
    partition = arguments.get("partition") or "training"
    direction = stated.get("direction") or {}
    record = {
        "idea": {"profile_id": profile.get("profile_id"), "revision": profile.get("revision"), "profile_sha256": profile.get("profile_sha256")},
        "order_id": order["id"], "draft_id": approved["parent"], "brief_sha256": order["output"].get("brief_sha256"), "approved_at": (approved["output"].get("carried") or {}).get("approved_at") or approved["created"],
        "method": {"module": method.get("module"), "implementation_sha256": method.get("implementation_sha256")},
        "parameters": _settings(method), "universe": brief.get("universe"),
        "direction": " ".join(filter(None, (direction.get("kind"), direction.get("expected")))) or None,
        "datasets": identifiers, "split": split, "partition": partition, "models": _models(db, profile),
        # No installed method draws random numbers. One that does names its seed in its settings.
        "seed": method.get("seed"), "design_sha256": design,
        **({"protocol": protocol, "protocol_sha256": digest(protocol)} if protocol else {}),
        **({"plan": {"attempts_elsewhere": plan["attempts_elsewhere"]["count"], "search": plan["search"]}} if plan else {})}
    keys = _idea_keys(state, profile, brief, method, protocol) + data if order["id"] else data
    if order["id"] and identifiers:
        keys.append("same:" + digest([design, next((key for key in data if key.startswith("data:")), data[0]), split, identifiers[1:], partition]))
    return record, list(dict.fromkeys(keys))


def _nearest(db, keys, last=False):
    """(seq, id, record) of the first or latest attempt that has one of the keys."""
    pick = "MAX" if last else "MIN"
    found = [row[0] for key in keys if (row := db.db.execute(f"SELECT {pick}(attempt) FROM attempt_keys WHERE key=?", (key,)).fetchone())[0]]
    if not found:
        return None
    row = db.db.execute("SELECT seq, id, record FROM attempts WHERE seq=?", ((max if last else min)(found),)).fetchone()
    return (row[0], row[1], loads(row[2])) if row else None


def _family_name(identifier):
    return "family-" + identifier[:12]


def _insert(db, identifier, source, record, keys):
    first = _nearest(db, keys)
    record = {"family": first[2].get("family") if first else _family_name(identifier), **record}
    seq = db.db.execute("INSERT INTO attempts(id,at,source,record) VALUES (?,?,?,?)", (identifier, now(), source, encode(clean(record)))).lastrowid
    db.db.executemany("INSERT INTO attempt_keys VALUES (?,?)", [(key, seq) for key in keys])
    return seq


def _append(db, seq, kind, details):
    db.db.execute("INSERT INTO attempt_events(attempt,at,kind,details) VALUES (?,?,?,?)", (seq, now(), kind, encode(clean(details))))


def register(db, run_id, parent, arguments):
    """Write down an attempt. ``Journal.start`` calls this inside the transaction that creates the run."""
    from . import datasets, scope
    _sweep(db)
    try:
        record, keys = describe(db, scope.folder(db), parent, arguments)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        # The study itself will refuse a record it cannot read. The attempt is on record either way.
        record, keys = {"idea": {"profile_id": None, "revision": None}, "datasets": [], "partition": arguments.get("partition"), "unreadable_order": True}, []
    decided = _carried(db, _output(db, _output(db, parent, "order")["parent"], "approve"))["id"]
    if (found := _searched(db, (record.get("plan") or {}).get("search"), record["datasets"], _seen_at(db, decided))) or found is None:
        record["searched"] = found or {"jobs": None}
    own = "profile:" + str(record["idea"]["profile_id"])
    earlier = _nearest(db, [key for key in keys if key.startswith("same:")])
    before = _nearest(db, [own], last=True) or _nearest(db, [key for key in keys if key.startswith("profile:")], last=True)
    stated = arguments.get("variation_reason")
    if record["partition"] in HELD and record["datasets"] and (freeze := datasets.frozen_training(db, record["datasets"][0])):
        reason, parent_attempt = "Holdout run of the frozen training choices.", freeze.get("training_run_id")
    else:
        parent_attempt = before[1] if before else None
        reason = ("The work order could not be read." if record["idea"]["profile_id"] is None else
                  "First attempt of this idea." if before is None else
                  "First attempt of an idea recorded as distinct from a saved one." if own not in _keys_of(db, before[0]) else
                  "Exact retry." if earlier else
                  "New revision of the idea." if before[2]["idea"]["revision"] != record["idea"]["revision"] else
                  "The same revision with another dataset or partition.")
    _insert(db, run_id, "study", {**record, "reason": {"text": stated, "stated_by": "caller"} if stated else {"text": reason, "stated_by": "Jarvis"},
                                  "parent_attempt": parent_attempt, "retry_of": earlier[1] if earlier else None, "worker": _worker()}, keys)


def _keys_of(db, seq):
    return {row[0] for row in db.db.execute("SELECT key FROM attempt_keys WHERE attempt=?", (seq,))}


def _open_attempts(db):
    return db.db.execute("SELECT seq, id, record FROM attempts a WHERE source='study' AND NOT EXISTS "
                         "(SELECT 1 FROM attempt_events e WHERE e.attempt=a.seq AND e.kind='ended')").fetchall()


def running(db, run_id):
    """Whether a study is not over: its process is still there, or nobody can tell that it is gone."""
    row = db.db.execute("SELECT r.status, CASE WHEN json_valid(a.record) THEN json_extract(a.record, '$.worker') END FROM runs r LEFT JOIN attempts a ON a.id=r.id WHERE r.id=?", (run_id,)).fetchone()
    return row is not None and row[0] == "running" and not _died(loads(row[1] or "null"))


def _sweep(db):
    """Record the end of attempts whose process is gone."""
    for seq, _, text in _open_attempts(db):
        if _died(loads(text).get("worker")):
            _append(db, seq, "ended", {"ending": "aborted", "result_seen": False, "note": "The process stopped before it recorded an ending."})


def stopped(db, run_id, person):
    """Record the end of an attempt that a person says has stopped, inside the caller's transaction."""
    row = db.db.execute("SELECT seq FROM attempts WHERE id=?", (run_id,)).fetchone()
    if row is not None:
        _append(db, row[0], "ended", {"ending": "aborted", "result_seen": False, **person})


def close(db, run_id, status):
    """Record how an attempt ended. ``Journal.finish`` calls this in the transaction that stores the result."""
    row = db.db.execute("SELECT seq FROM attempts WHERE id=?", (run_id,)).fetchone()
    if row is None:
        return  # An older Jarvis started this run. It is reported as unregistered.
    given = db.db.execute("SELECT json_array_length(input, '$.rows') FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    opened = db.db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='holdout_opened'", (run_id,)).fetchone()
    ending = "completed" if status == "ok" else "failed" if given or opened else "refused"
    # Jarvis returns every completed result to its caller, so it counts as seen.
    _append(db, row[0], "ended", {"ending": ending, "rows_read": ending != "refused", "result_seen": ending == "completed"})
    # Splits from an older version get their lineage only when a study first uses them.
    known = _keys_of(db, row[0])
    late = _data_keys(db, [key.partition(":")[2] for key in known if key.startswith("dataset:")])
    db.db.executemany("INSERT INTO attempt_keys VALUES (?,?)", [(key, row[0]) for key in late if key not in known])


# ---------------------------------------------------------------- what a person adds

def _person(by, note):
    if not all(isinstance(text, str) and text.strip() for text in (by, note)):
        raise coded("person_missing", "Give your name and a note.")
    from . import gate
    who = gate.identity()
    return {"by": gate.person(by.strip()), "note": note.strip(), **({"host_identity": who} if who else {})}


def _write(state, action):
    db = Journal(state)
    try:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            return action(db)
    finally:
        db.db.close()


def _known(db, identifier):
    row = db.db.execute("SELECT seq FROM attempts WHERE id=?", (identifier,)).fetchone()
    if row is None:
        raise coded("record_unknown", f"Unknown attempt {identifier}. Use a study run ID or a declaration ID from the assessment.")
    return row[0]


def declare(state, profile_id, count, by, note):
    """Add attempts made outside Jarvis to the family of an idea. ``count`` is None when nobody knows how many."""
    from . import profiles
    if count is not None and (type(count) is not int or count < 1):
        raise coded("request_invalid", "Give the number of attempts as a whole number of at least 1, or say that it is unknown.")
    person = _person(by, note)
    profile = profiles.get_profile(state, profile_id)

    def add(db):
        identifier = uuid.uuid4().hex
        research = profile["research"]
        _insert(db, identifier, "declared", {
            "idea": {key: profile[key] for key in ("profile_id", "revision", "profile_sha256")}, "count": count, **person, "verified": False},
            list(dict.fromkeys(_idea_keys(state, profile, research, research.get("analysis_method") or {}, research.get("protocol")))))
        return {"attempt_id": identifier, "count": count, **person, "verification": UNVERIFIED}
    return _write(state, add)


def link(state, first, second, by, note):
    """Say that two attempts belong to one family. Nothing removes a link."""
    person = _person(by, note)
    if first == second:
        raise coded("request_invalid", "Name two different attempts.")
    from . import gate
    for name in (first, second):
        gate.attempt(name)

    def add(db):
        pair = [_known(db, name) for name in (first, second)]
        key = "link:" + uuid.uuid4().hex
        db.db.executemany("INSERT INTO attempt_keys VALUES (?,?)", [(key, seq) for seq in pair])
        for seq in pair:
            _append(db, seq, "linked", {"attempts": [first, second], **person})
        return {"linked": [first, second], **person}
    return _write(state, add)


def note(state, attempt, kind, by, text):
    """Say that an attempt was discarded, or that its result was used to choose. It stays counted."""
    if kind not in NOTES:
        raise coded("request_invalid", f"Choose {' or '.join(NOTES)}.")
    person = _person(by, text)
    from . import gate
    gate.attempt(attempt)

    def add(db):
        _append(db, _known(db, attempt), kind, person)
        return {"attempt_id": attempt, kind: True, **person, "counted": True}
    return _write(state, add)


# ---------------------------------------------------------------- reading a family

def _types(path, *names):
    return f"coalesce(json_type(record, '$.{path}'), 'null') IN ({','.join(repr(name) for name in ('null', *names))})"


# Whether an entry still has the form it was written with. SQLite looks, so a count need not load every record.
_FORMED = "CASE WHEN typeof(id)='text' AND typeof(at)='text' AND typeof(record)='text' AND json_valid(record) THEN " + " AND ".join((
    "json_type(record)='object'", "coalesce(json_type(record, '$.idea')='object', 0)", _types("idea.profile_id", "text"), _types("idea.revision", "integer"),
    "CASE source WHEN 'declared' THEN " + _types("count", "integer") + " AND coalesce(json_extract(record, '$.count'), 1) > 0 WHEN 'study' THEN " + " AND ".join((
        "coalesce(json_type(record, '$.datasets')='array', 0)", "NOT EXISTS (SELECT 1 FROM json_each(record, '$.datasets') WHERE type <> 'text')",
        "coalesce(json_extract(record, '$.partition'), 'training') IN ('training', 'holdout', 'confirmation')", _types("models", "array"),
        "NOT EXISTS (SELECT 1 FROM json_each(record, '$.models') WHERE type <> 'object')", _types("design_sha256", "text"), _types("method", "object"),
        _types("method.module", "text"), _types("split", "object"), _types("split.training_through", "text"), _types("retry_of", "text"), _types("approved_at", "text"),
        _types("plan", "object"), _types("plan.attempts_elsewhere", "integer"), _types("plan.search", "object"), "coalesce(json_extract(record, '$.plan.attempts_elsewhere'), 0) >= 0",
        "coalesce(json_type(record, '$.plan'), 'null')='null' = (coalesce(json_type(record, '$.plan.attempts_elsewhere'), 'null')='null')",
        _types("searched", "object"), *(rule for name in ("jobs", "before_approval") for rule in (
            _types(f"searched.{name}", "object"), f"NOT EXISTS (SELECT 1 FROM json_each(record, '$.searched.{name}') WHERE key IS NOT NULL AND (type <> 'integer' OR value < 0))")),
        _types("protocol", "object"), "coalesce(json_type(record, '$.protocol'), 'null')='null' = (coalesce(json_type(record, '$.protocol_sha256'), 'null')='null')",
    )) + " ELSE 0 END")) + " ELSE 0 END"


def _whole(source, text):
    """The record of an entry that SQLite found well formed, or None. A locked protocol has to be the one its digest was made of."""
    try:
        record = loads(text)
        return record if "protocol" not in record or source == "declared" or digest(record["protocol"]) == record["protocol_sha256"] else None
    except MALFORMED:
        return None


def kept(value):
    """Whether a count stored with a conclusion still has the form ``summary`` gave it."""
    try:
        return (type(value["raw_attempts"]) is int and all(type(count) is int for name in ("by_ending", "other_holdouts", "gaps") for count in value.get(name, {}).values())
                and all(isinstance(idea["profile_id"], str) for idea in value.get("related_ideas") or ()))
    except MALFORMED:
        return False


def _table(db, name):
    return db.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _told(at, kind, details):
    """Whether an event of an attempt has the form it was written with."""
    try:
        found = loads(details)
        return isinstance(at, str) and isinstance(found, dict) and (kind in (*NOTES, "linked") or kind == "ended" and found["ending"] in ENDINGS)
    except MALFORMED:
        return False


class History:
    """One consistent look at the register and at everything it can be compared with.

    With ``counts_only`` the records stay in the database, which is enough to count a family and find its gaps.
    """

    def __init__(self, state, counts_only=False):
        from . import gate, scope
        self.state, self.checked = state, {}
        with closing(Journal.reader(state).db) as connection:
            connection.execute("BEGIN")
            self.db = db = Journal.__new__(Journal)
            db.db, db.deadline = connection, None
            present = _table(db, "attempts")
            self.rows = {row[0]: row[1:] for row in db.db.execute(
                f"SELECT seq, id, at, source, {'NULL' if counts_only else 'record'} FROM attempts ORDER BY seq")} if present else {}
            self.damaged, self.declared, self.holdouts = set(), {}, {}
            for seq, source, text in db.db.execute(
                    f"WITH entries AS MATERIALIZED (SELECT seq, source, CASE WHEN {_FORMED} THEN record END AS record FROM attempts) SELECT seq, source, record FROM entries "
                    "WHERE source='declared' OR record IS NULL OR json_extract(record, '$.partition') IN ('holdout', 'confirmation') OR json_type(record, '$.protocol')='object'").fetchall() if present else ():
                record = _whole(source, text) if text is not None else None
                if record is None:
                    self.damaged.add(seq)
                    # It stays a study that may have been anything.
                    identifier, at, _, kept_ = self.rows[seq]
                    self.rows[seq] = (identifier if isinstance(identifier, str) else f"unreadable-{seq}", at if isinstance(at, str) else "",
                                      "declared" if source == "declared" else "study", kept_)
                    continue
                if source == "declared":
                    self.declared[seq] = record.get("count")
                elif record.get("partition") in HELD:
                    self.holdouts[seq] = record
            self.plans = {seq: tuple(loads(text or "null") for text in found) for seq, *found in db.db.execute(
                "SELECT seq, json_quote(json_extract(record, '$.idea.profile_id')), json_extract(record, '$.plan'), json_extract(record, '$.searched') FROM attempts "
                "WHERE json_valid(record) AND (json_type(record, '$.plan')='object' OR json_type(record, '$.searched')='object')").fetchall()
                if seq not in self.damaged} if present else {}
            # The design, data and cutoff of every entry, where a stated number has to be compared with what is on record.
            self.placed = {seq: loads(text) for seq, text in db.db.execute(
                "SELECT seq, json_object('design_sha256', json_extract(record, '$.design_sha256'), 'datasets', json_extract(record, '$.datasets'), 'split', json_extract(record, '$.split')) "
                "FROM attempts WHERE json_valid(record)").fetchall() if seq not in self.damaged} if any((found[1] or {}).get("attempts_elsewhere") for found in self.plans.values()) else {}
            self.workers = {row[0]: loads(row[1] or "null") for row in db.db.execute(
                "SELECT seq, json_extract(record, '$.worker') FROM attempts a WHERE source='study' AND json_valid(record) AND NOT EXISTS "
                "(SELECT 1 FROM attempt_events e WHERE e.attempt=a.seq AND e.kind='ended')")} if present else {}
            self.events, self.keys, orphans = {}, {}, set()
            for seq, at, kind, details in db.db.execute("SELECT attempt, at, kind, details FROM attempt_events ORDER BY seq") if present else ():
                if seq in self.rows and _told(at, kind, details):
                    self.events.setdefault(seq, []).append((at, kind, details))
                elif seq in self.rows:
                    self.damaged.add(seq)  # How the attempt ended may stand here, so it counts as one that did not end.
                else:
                    orphans.add(seq)
            for key, seq in db.db.execute("SELECT CASE WHEN typeof(key)='text' THEN key END, attempt FROM attempt_keys") if present else ():
                if key and ":" in key and seq in self.rows:
                    self.keys.setdefault(seq, set()).add(key)
                elif seq in self.rows:
                    self.damaged.add(seq)  # It may have joined the attempt to another family.
                else:
                    orphans.add(seq)
            # An entry is joined to its family by its keys. Without the key of its own idea or data it would leave the count.
            for seq, idea, data in db.db.execute(
                    "SELECT * FROM (SELECT seq, 'profile:' || json_extract(record, '$.idea.profile_id') AS idea, 'dataset:' || json_extract(record, '$.datasets[0]') AS data "
                    "FROM attempts WHERE json_valid(record)) WHERE idea IS NOT NULL AND NOT EXISTS (SELECT 1 FROM attempt_keys WHERE key=idea AND attempt=seq) "
                    "OR data IS NOT NULL AND NOT EXISTS (SELECT 1 FROM attempt_keys WHERE key=data AND attempt=seq)").fetchall() if present else ():
                self.keys.setdefault(seq, set()).update(key for key in (idea, data) if key is not None)
                self.damaged.add(seq)
            # Neither table loses a row, so its highest number is also its count.
            self.missing = sum(row[0] - db.db.execute(f"SELECT COUNT(*) FROM {row[1]}").fetchone()[0] for row in db.db.execute(
                "SELECT seq, name FROM sqlite_sequence WHERE name IN ('attempts', 'attempt_events')").fetchall()) if present else 0
            self.missing = self.missing or len(orphans)  # Events and keys of an attempt that is not there. If one is known to be gone, they add nothing.
            # {study: (number of the entry that ended it, that of the approval of its design, when that was written)}. The journal numbers its entries, so the
            # order holds whatever a clock says. What is not known is None.
            self.order_of = {row[0]: tuple(row[1:]) for row in db.db.execute(
                "WITH ends AS (SELECT run_id, MIN(seq) AS seq, MIN(at) AS at FROM events WHERE kind='eval' GROUP BY run_id), approvals AS (SELECT id, "
                "CASE WHEN json_valid(output) THEN coalesce(json_extract(output, '$.carried.approval_id'), id) ELSE id END AS decided FROM runs WHERE action='approve') "
                "SELECT r.id, own.seq, made.seq, made.at FROM runs r LEFT JOIN ends own ON own.run_id=r.id LEFT JOIN runs o ON o.id=r.parent "
                "LEFT JOIN approvals p ON p.id=o.parent LEFT JOIN ends made ON made.run_id=p.decided WHERE r.action='study'")}
            self.runs = {row["id"]: dict(row) for row in db.db.execute("SELECT id, parent, created, status FROM runs WHERE action='study' ORDER BY rowid")}
            self.frozen = {}
            for (text,) in db.db.execute("SELECT receipt FROM dataset_freezes") if _table(db, "dataset_freezes") else ():
                with suppress(ValueError, KeyError, TypeError):
                    self.frozen[loads(text)["training_run_id"]] = None
            for run_id, at in db.db.execute("SELECT run_id, at FROM events WHERE kind='training_frozen'"):
                self.frozen[run_id] = at
            self.lineage = {}
            for name, data, text in db.db.execute("SELECT dataset_id, data, record FROM dataset_lineage") if _table(db, "dataset_lineage") else ():
                try:
                    overlaps = loads(text).get("overlaps") or []
                    if not (isinstance(name, str) and isinstance(data, str) and isinstance(overlaps, list) and all(isinstance(other, str) for other in overlaps)):
                        raise TypeError
                except MALFORMED:
                    raise Unreadable(f"The record of which data the dataset {name!r:.80} holds cannot be read, so attempts on the same data cannot be counted. "
                                     "Nothing can count as validated until the state folder is restored from a backup.") from None
                self.lineage[name] = (data, overlaps)
            self.unplaced = 0
            self._add_unregistered(db, state)
            self.doubtful = {seq for seq, row in self.rows.items() if row[2] == "study" and row[0] in self.runs
                             and self.ended(seq)[1]["ending"] not in _TOGETHER.get(self.runs[row[0]]["status"], ())}
            # Keep disputed holdouts in the attempt count, outside verified successes and misses.
            self.holdouts = {seq: (self.unit(record), self.ended(seq)[1]["ending"]) for seq, record in self.holdouts.items()
                             if self.ended(seq)[1]["ending"] != "refused" or seq in self.doubtful}
            self._read_looks(db, scope)
            self._read_calls(db)
            entries = self._classified(db) if gate.governed() else []
        shut = gate.closed_attempts(entry for _, entry in entries)
        self.closed = {seq for seq, entry in entries if entry[0] in shut}
        self.partial = bool(self.closed or entries and gate.closed_ideas())
        self._group()

    def _classified(self, db):
        """[(seq, (ID, datasets on record, idea))] for every entry."""
        placed = {row[0]: row[1:] for row in db.db.execute(
            "SELECT seq, json_extract(record, '$.datasets'), json_extract(record, '$.idea.profile_id') FROM attempts WHERE json_valid(record)")} if _table(db, "attempts") else {}
        for seq in self.unregistered:
            record = loads(self.rows[seq][3])
            placed[seq] = encode(record["datasets"]), record["idea"].get("profile_id")
        found = []
        for seq, (identifier, _, source, _) in self.rows.items():
            data, idea = placed.get(seq, (None, None))
            declared = source == "declared" and seq in placed  # It names an idea and no data.
            found.append((seq, (identifier, [] if declared else loads(data or "null"), idea)))
        return found

    def closed_to(self, members):
        """Whether the request may not know everything that counts for a family.

        A study whose idea and data cannot be read may belong to any family. A family named in words may be the name of a closed one.
        Saying which would confirm the name, so such a family is open only to a request that may see every entry.
        """
        if any(seq in self.closed for seq in members) or any(seq < 0 and not self.keys[seq] for seq in self.closed):
            return True
        return self.partial and any(key.startswith("family:") for seq in members for key in self.keys.get(seq, ()))

    def _add_unregistered(self, db, state):
        """Studies the journal holds and the register does not: from an older Jarvis, or whose entry is gone."""
        known = {row[0] for row in self.rows.values()}
        self.unregistered = set()
        for number, run in enumerate((run for name, run in self.runs.items() if name not in known), 1):
            try:
                given = db.db.execute("SELECT json_extract(input,'$.arguments'), json_extract(input,'$.input_provenance.observations'), "
                                      "json_type(input,'$.rows') FROM runs WHERE id=?", (run["id"],)).fetchone()
                arguments, source = (loads(text) if text else {} for text in given[:2])
                arguments = {"dataset_id": source.get("dataset_id"), "partition": source.get("role"), **{k: v for k, v in arguments.items() if v is not None}}
                record, keys = describe(db, state, run["parent"], arguments)
            except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, IndexError):
                record, keys, given = {"idea": {}, "datasets": []}, [], (None, None, "unknown")
            ending = {"ok": "completed", "failed": "failed" if given[2] else "refused"}.get(run["status"], "unfinished")
            seq = -number
            self.unregistered.add(seq)
            self.unplaced += not keys and ending != "refused"
            self.rows[seq] = (run["id"], run["created"], "study", encode({**record, "reason": {"text": "Not on record.", "stated_by": "Jarvis"}}))
            self.events[seq] = [(run["created"], "ended", encode({"ending": ending, "result_seen": ending == "completed"}))]
            self.keys[seq] = set(keys)
            if record.get("partition") in HELD:
                self.holdouts[seq] = record
            if record.get("plan"):
                self.plans[seq] = (record["idea"].get("profile_id"), record["plan"], None)

    def unit(self, record):
        """One design on one split of the same data, whatever the dataset ID. None if the design is not known. Later data has no split of its own:
        a try that stopped before the data was pinned is the same one."""
        if not record.get("design_sha256") or not record.get("datasets"):
            return None
        return (record["design_sha256"], *(self.lineage.get(name, (None,))[0] or name for name in record["datasets"]),
                None if record.get("partition") == "confirmation" else (record.get("split") or {}).get("training_through"))

    def corrects(self, record, other):
        """Whether a study runs the design of another one on a corrected version of its file, as the registration of that file says, while the holdout of the
        first version was never used. The person approved the design, and a file that could not be used is no result to choose from."""
        from . import register
        own, earlier = self.unit(record), self.unit(other)
        if not own or not earlier or own[0] != earlier[0] or earlier in {unit for unit, _ in self.holdouts.values()}:
            return False
        name, before = record["datasets"][0], []
        while name and name not in before:
            before.append(name)
            try:
                name = (register.recorded(name) or {}).get("replaces")
            except (ValueError, OSError):  # A registry that cannot be read shows no correction.
                name = None
        return other["datasets"][0] in before[1:]

    def stated(self, members):
        """What the evidence plans of a family add: (attempts elsewhere, {research job: tries}, entries that name a job that was never counted,
        stated attempts that were taken to be on record already)."""
        elsewhere, jobs, named, most = {}, {}, {}, {}
        for seq in members:
            idea, plan, searched = self.plans.get(seq, (None, None, None))
            if plan:
                beyond = plan["attempts_elsewhere"] and max(0, plan["attempts_elsewhere"] - self._on_record_when_approved(seq, members, plan, searched))
                elsewhere[idea or seq] = max(beyond, elsewhere.get(idea or seq, 0))
                most[idea or seq] = max(plan["attempts_elsewhere"], most.get(idea or seq, 0))
                if plan.get("search"):
                    named.setdefault(plan["search"].get("job_id"), []).append(seq)
            for job, tries in ((searched or {}).get("jobs") or {}).items():
                jobs[job] = max(tries, jobs.get(job, 0))
        return (sum(elsewhere.values()), jobs, [seq for job, found in named.items() if job not in jobs for seq in found],
                sum(most.values()) - sum(elsewhere.values()))

    def _on_record_when_approved(self, seq, members, plan, searched):
        """What Jarvis had on record of a family when the plan of a study was approved, beside its own design on its own data. The person can have
        meant only that. What came later, or at a time that nobody knows, is not taken to be what they stated."""
        def unit(entry):
            return self.unit(loads(self.rows[entry][3]) if entry < 0 else self.placed.get(entry, {})) or entry
        _, approved, at = self.order_of.get(self.rows[seq][0], (None, None, None))
        if approved is None:
            return 0

        def before(other):
            if self.rows[other][2] == "declared":
                return self.rows[other][1] < at
            ended = self.order_of.get(self.rows[other][0], (None,))[0]
            return ended is not None and ended < approved
        earlier = [other for other in members if other != seq and before(other)]
        seen = {unit(other) for other in earlier if self.rows[other][2] == "study" and (
            other in self.damaged or other in self.doubtful or self.ended(other)[1].get("result_seen"))} - {unit(seq)}
        chosen = plan.get("search") or {}
        return len(seen) + sum(self.declared.get(other) or 1 for other in earlier if self.rows[other][2] == "declared") + sum(
            # The plan names the chosen attempt by its number, which stands for the tries up to it. Only the later ones are stated in attempts_elsewhere.
            max(0, tries - (chosen["attempt"] if job == chosen.get("job_id") else 0)) for job, tries in ((searched or {}).get("before_approval") or {}).items())

    def _reviewed(self, run_id):
        """Reconcile one family member at first use. The initial count needs no observations."""
        if self.runs.get(run_id, {}).get("status") != "ok":
            return "unverifiable"
        if run_id not in self.checked:
            from . import outcomes, validation
            with closing(Journal.reader(self.state).db) as connection:
                db = Journal.__new__(Journal)
                db.db, db.deadline = connection, None
                try:
                    run = db.get(run_id)
                    if outcomes.refused(db, run) is not None:
                        decision = "unverifiable"
                    else:
                        brief = db.get(run["parent"])["output"]["approved"]
                        output = run["output"]
                        if not brief.get("validation_criteria") or output.get("n") is None or output.get("mean_excess_change") is None:
                            decision = "no_criteria"
                        else:
                            decision = "met" if validation.study_meets(brief, run) else "missed"
                except (ValueError, KeyError, AttributeError, TypeError, ArithmeticError):
                    decision = "unverifiable"
                self.checked[run_id] = decision
        return self.checked[run_id]

    def unsound(self, run_id):
        """Whether recall or the calculation refuses a completed result."""
        return self._reviewed(run_id) == "unverifiable"

    def outcomes(self, members):
        """{unit: outcome} for the holdouts of a family. A miss outweighs a repeat that met, and a result outweighs a failed run.
        A result that recall refuses is unverifiable: nobody knows whether it met or missed."""
        found = {}
        for seq in members:
            if seq in self.holdouts:
                unit, ending = self.holdouts[seq]
                run_id = self.rows[seq][0]
                if seq in self.doubtful:
                    outcome = "unverifiable"
                elif ending != "completed" and self.runs.get(run_id, {}).get("status") != "ok":
                    outcome = "no_result"
                else:
                    outcome = self._reviewed(run_id)
                found.setdefault(unit or seq, set()).add(outcome)
        return {unit: next(name for name in ("missed", "unverifiable", "met", "no_criteria", "no_result") if name in seen) for unit, seen in found.items()}

    def _read_looks(self, db, scope):
        """Looks in the exposure register that no study in this journal and no research job of this folder made."""
        from . import exposure
        self.looks_problem, self.strange_looks, self.shared_looks = None, [], False
        try:
            path, self.shared_looks = exposure._location(db)
            if not path.is_file():
                # A study can only have been given rows after its look was recorded.
                if any('"rows_read":true' in event[2] for events in self.events.values() for event in events):
                    self.looks_problem = "The exposure register is missing, although studies were given data."
                return
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as register:
                looks = register.execute(f"SELECT look, role, data FROM looks WHERE {exposure._LOOK}").fetchall()
                if exposure.damaged(register):
                    self.looks_problem = "An entry of the exposure register cannot be read."
        except (exposure.Unavailable, sqlite3.Error, OSError):
            self.looks_problem = "The exposure register cannot be read."
            return
        jobs = (path.name.partition("-")[2] for path in (scope.folder(db) / "research").glob("*/*-*") if path.is_dir())
        own = {exposure._key("look", name) for name in (*self.runs, *map(exposure.search_look, jobs))}
        self.strange_looks = [(role, data) for look, role, data in looks if look not in own]

    def _read_calls(self, db):
        self.calls, self.unread_calls = {}, 0
        for run_id, text in db.db.execute("SELECT id, telemetry FROM runs WHERE action IN ('discovery', 'framing')"):
            try:
                if made := len(loads(text).get("generations") or ()) if text is not None else 0:
                    self.calls[run_id] = made
            except MALFORMED:
                self.unread_calls += 1

    def _group(self):
        root = {}

        def find(item):
            while root.setdefault(item, item) != item:
                root[item] = item = root[root[item]]
            return item
        for seq, keys in self.keys.items():
            for key in keys:
                root[find(key)] = find(seq)
        self.find, self.families = find, {}
        for seq in sorted(self.rows, key=lambda seq: (seq > 0, abs(seq))):
            self.families.setdefault(find(seq), []).append(seq)

    def members(self, *, run_id=None, profile_id=None):
        """The entries of one family, oldest first."""
        if run_id is not None:
            seq = next((seq for seq, row in self.rows.items() if row[0] == run_id), None)
            if seq is None:
                raise coded("record_unknown", f"Unknown attempt {run_id}.")
            return self.families[self.find(seq)]
        return self.families.get(self.find("profile:" + profile_id), [])

    def holdout_keys(self, protocol):
        """The data behind the final holdout a protocol names, whatever dataset ID it is under."""
        name = (protocol.get("final_holdout") or {}).get("dataset_id")
        data, overlaps = self.lineage.get(name, (None, []))
        return {("dataset", name), ("data", data), *(("dataset", other) for other in overlaps),
                *(("data", self.lineage[other][0]) for other in overlaps if other in self.lineage)} - {("dataset", None), ("data", None)}

    def ended(self, seq):
        """(when, details) of how an attempt ended. A process that is gone is aborted, also before that is written down."""
        for when, kind, details in reversed(self.events.get(seq, ())):
            if kind == "ended":
                return when, loads(details)
        return None, {"ending": "declared" if self.rows[seq][2] == "declared" else "aborted" if _died(self.workers.get(seq)) else "unfinished"}

    def attempt(self, seq):
        """One entry with everything that was later added to it."""
        identifier, at, source, text = self.rows[seq]
        if seq in self.damaged:
            raise Unreadable(f"The entry of attempt {identifier} cannot be read.")
        record = loads(text)
        finished, last = self.ended(seq)
        ending, seen = last["ending"], bool(last.get("result_seen"))
        notes = [{"kind": kind, "at": when, **loads(details)} for when, kind, details in self.events.get(seq, ()) if kind != "ended"]
        record.pop("worker", None)
        return {"attempt_id": identifier, "registered_at": at if seq > 0 else None, "started_at": at, "source": source, "registered": seq > 0,
                "ending": ending, "ended_at": finished, "result_seen": seen, "discarded": any(item["kind"] == "discarded" for item in notes),
                "chosen": identifier in self.frozen or any(item["kind"] == "used_for_selection" for item in notes), "notes": notes, **record}

    def run(self, run_id):
        """A stored study, or None if its record cannot be read."""
        with closing(Journal.reader(self.state).db) as connection:
            db = Journal.__new__(Journal)
            db.db, db.deadline = connection, None
            try:
                return db.get(run_id)
            except ValueError:
                return None

    def order(self, run):
        parent = self.run(run["parent"]) if run["parent"] else None
        return (parent or {}).get("output") or {}

    def rows_of(self, run_id):
        return ((self.run(run_id) or {}).get("input") or {}).get("rows") if run_id else None

    def related_ideas(self, known):
        """Saved ideas that were declared distinct from one of these, or the other way round, tried or not."""
        from . import profiles
        links = {}
        for path in (Path(self.state) / "profiles").glob("*/1.json"):
            with suppress(ValueError, OSError, KeyError, TypeError):
                links[path.parent.name] = set(profiles.get_profile(self.state, path.parent.name, 1, whole=True).get("acknowledged_distinct_from") or ())
        found = set(known)
        while more := {name for name, others in links.items() if name not in found and others & found} | {
                other for name in found for other in links.get(name, ()) if other not in found}:
            found |= more
        return found

    def gaps(self, members):
        """What the register cannot account for, for one family. Each gap makes the history incomplete."""
        found = []

        def gap(kind, count, words, ids=()):
            if count:
                found.append({"kind": kind, "count": count, "what": words, **({"attempts": list(ids)[:SHOWN]} if ids else {})})
        old = [self.rows[seq][0] for seq in members if seq < 0]
        gap("unregistered_studies", len(old), "Studies in the journal that were never registered, for example from before the register existed. "
            "They are counted, and what else was tried then is not on record.", old)
        gap("unplaced_studies", self.unplaced, "Unregistered studies whose idea and data cannot be read, so they may belong to this family.")
        gap("missing_entries", self.missing, "Entries that were written to the register and are no longer there. They may belong to this family.")
        lost = [self.rows[seq][0] for seq in members if seq > 0 and self.rows[seq][2] == "study" and self.rows[seq][0] not in self.runs]
        gap("missing_runs", len(lost), "Registered attempts whose study is no longer in the journal.", lost)
        doubtful = [self.rows[seq][0] for seq in members if seq in self.doubtful]
        gap("doubtful_endings", len(doubtful), "Studies whose status in the journal is unknown or does not fit the recorded ending of their attempt. They are counted, "
            "and a disputed holdout is neither a success nor a failure.", doubtful)
        data = {key[5:] for seq in members for key in self.keys.get(seq, ()) if key.startswith("data:")}
        # Another journal can use the shared register for other research. In a register of its own every look is this journal's.
        looks = [look for look in self.strange_looks if not self.shared_looks or look[1] in data]
        gap("looks_without_a_study", len(looks), "Looks at data in the exposure register that no study in this journal explains" + (
            ", for example studies of the same data in another journal." if self.shared_looks else "."))
        gap("model_calls_not_read", self.unread_calls, "Recorded model calls that cannot be read, so they are missing from the number of model calls.")
        gap("looks_not_checked", int(bool(self.looks_problem)), f"{self.looks_problem} So looks at the data cannot be compared with the register.")
        return found


def _tally(history, members, subject_seq):
    """(gaps, totals) of a family. An entry that cannot be read is still counted. The other holdouts are those beside the subject's own."""
    gaps = history.gaps(members)
    if damaged := [history.rows[seq][0] for seq in members if seq in history.damaged]:
        gaps.append({"kind": "unreadable_entries", "count": len(damaged), "what": "Entries of the register that cannot be read. They are counted.", "attempts": damaged[:SHOWN]})
    if unknown := [history.rows[seq][0] for seq in members if history.declared.get(seq, 1) is None]:
        gaps.append({"kind": "declared_without_a_count", "count": len(unknown), "what": "Work outside Jarvis was declared and nobody knows how many attempts it was. "
                     "Each is counted as one.", "attempts": unknown[:SHOWN]})
    elsewhere, jobs, uncounted, recorded = history.stated(members)
    if uncounted:
        gaps.append({"kind": "searches_not_counted", "count": len(uncounted), "what": "The evidence plan names a research job whose tries could not be counted: the job or its attempt is not "
                     "in this workspace, or a job record is damaged.", "attempts": [history.rows[seq][0] for seq in uncounted][:SHOWN]})
    endings = Counter(declared=elsewhere)
    for seq in members:
        endings[history.ended(seq)[1]["ending"]] += history.declared.get(seq) or 1
    searched = sum(jobs.values())
    own = history.holdouts[subject_seq][0] if subject_seq in history.holdouts else None
    others = Counter(outcome for unit, outcome in history.outcomes(members).items() if own is None or unit != own)
    # A count stored before research jobs were counted has no such line, so it is left out where there is nothing to count.
    return gaps, {"raw_attempts": sum(endings.values()) + searched, "by_ending": {**{name: endings[name] for name in ENDINGS}, **({"in_research_jobs": searched} if searched else {})},
                  "other_holdouts": {"evaluated": others["met"] + others["missed"] + others["no_criteria"], "did_not_meet_their_criteria": others["missed"],
                                     "had_no_criteria": others["no_criteria"], "gave_no_result": others["no_result"],
                                     # Left out where there is none, so that a count that was stored before stays the same.
                                     **({"unverifiable": others["unverifiable"]} if others["unverifiable"] else {})},
                  "declared_and_not_verifiable": endings["declared"], **({"stated_and_on_record": recorded} if recorded else {})}


def _counted(history, members, subject_seq):
    """Read a family: (attempts, gaps, totals)."""
    attempts = []
    for seq in members:
        try:
            attempts.append(history.attempt(seq))
        except MALFORMED + (ValueError,):
            attempts.append({"attempt_id": history.rows[seq][0], "started_at": history.rows[seq][1], "source": history.rows[seq][2], "registered": seq > 0,
                             "ending": history.ended(seq)[1]["ending"], "ended_at": None, "result_seen": False, "discarded": False, "chosen": False, "idea": {}, "unreadable": True})
    gaps, totals = _tally(history, members, subject_seq)
    return attempts, gaps, {**totals, "discarded": sum(item["discarded"] for item in attempts), "exact_retries": sum(bool(item.get("retry_of")) for item in attempts),
                            "distinct_designs": len({item["design_sha256"] for item in attempts if item.get("design_sha256")})}


def _unaccepted(gaps, protocol):
    accepted = {item["kind"]: item["count"] for item in (protocol or {}).get("accepted_gaps") or ()}
    return [gap for gap in gaps if gap["count"] > accepted.get(gap["kind"], 0)]


SEARCH = {
    "another_design": "{} tried another design",
    "contradicted": "{} used the same design on other data, and that holdout did not meet its criteria",
    "not_judged": "{} used the same design on other data, and that holdout gave no result that can be judged",
    "training_only": "{} used the same design on other data, and that holdout was never evaluated",
    "withdrawn": "{} used the same design on other data, and that holdout met its criteria but is no longer in good standing"}


def _search(history, members, attempts, subject, subject_seq):
    """The attempts that make a result without a protocol a pick from several, or that contradict it.

    An attempt that was given data does not count here in two cases: it is the same design on the same data as the
    result, or the same design on other data whose own holdout was evaluated and met the same criteria.
    """
    from . import standing
    own, outcomes, found = history.unit(subject), history.outcomes(members), {}
    # The training behind a confirmation is on the first dataset. It is no other pick, whether or not the holdout there was opened.
    trained = {history.unit(item) for item in attempts if subject.get("partition") == "confirmation" and item.get("partition") == "training"
               and item.get("order_id") and item["order_id"] == subject.get("order_id")}
    for seq, item in zip(members, attempts):
        if seq == subject_seq or item["source"] != "study" or item["ending"] == "refused":
            continue
        unit = history.unit(item)
        if own is None or unit is None or unit[0] != own[0]:
            kind = "another_design"
        elif unit not in outcomes and (unit in trained or history.corrects(subject, item)):
            continue
        elif unit == own or outcomes.get(unit) == "met":
            if unit == own or not standing.notes(history.state, item["attempt_id"]):
                continue
            kind = "withdrawn"
        else:
            kind = {"missed": "contradicted", None: "training_only"}.get(outcomes.get(unit), "not_judged")
        found.setdefault(kind, []).append(item["attempt_id"])
    return [{"kind": kind, "count": len(found[kind]), "what": words.format(_number(len(found[kind]))), "attempts": found[kind]}
            for kind, words in SEARCH.items() if kind in found]


def _number(count):
    return f"{count} attempt{'' if count == 1 else 's'}"


def _names(identifiers, shown=10):
    return ", ".join(identifiers[:shown]) + (f" and {len(identifiers) - shown} more" if len(identifiers) > shown else "")


def _shares_data(one, other):
    return bool({key for key in one if key.startswith(("data:", "dataset:"))} & {key for key in other if key.startswith(("data:", "dataset:"))})


def _lock(history, members, attempts, subject, subject_seq):
    """How the protocol of a study stands to the rest of its family: (report, reasons it cannot count).

    ``problems`` in the report says the same as the reasons in a few words.
    """
    protocol = subject.get("protocol")
    others = [(seq, item) for seq, item in zip(members, attempts) if seq != subject_seq]
    if protocol is None:
        locked = [item["attempt_id"] for _, item in others if item.get("protocol")]
        reasons = []
        if locked:
            reasons.append("Other attempts in this family ran under a locked protocol, and this study has none. Leaving the protocol out does not lift its limits.")
        stated, jobs, *_ = history.stated(members)
        elsewhere, tries = stated or [item for item in attempts if item["source"] == "declared"], sum(jobs.values())
        search = _search(history, members, attempts, subject, subject_seq)
        problems = [item["what"] for item in search] + ["attempts outside Jarvis were declared"] * bool(elsewhere) + [
            f"{tries} formula{' was' if tries == 1 else 's were'} tried in research jobs"] * bool(tries)
        if problems:
            what = "; ".join([f"{item['what']} ({_names(item['attempts'])})" for item in search] + problems[len(search):])
            reason = ("Check whether this result was picked from a search or conflicts with another study. " + what[:1].upper() + what[1:]
                      if search else "Earlier work counts toward the trial budget because " + what)
            reasons.append(f"{reason}. Only a trial budget and limits that a person "
                           "locked can judge that. Lock a protocol in a new profile revision, approve its brief and test it on a final holdout nobody has seen.")
        return {"status": "none", "note": "No protocol was locked, so no limit exists to judge the number of attempts.",
                "search": [{**item, "attempts": item["attempts"][:SHOWN]} for item in search],
                "problems": ["other attempts ran under a locked protocol"] * bool(locked) + problems}, reasons
    from . import protocol as rules
    approved = min((item["approved_at"] for item in attempts if item.get("protocol_sha256") == subject["protocol_sha256"] and item.get("approved_at")), default=None)
    seen = [item for _, item in others if item["result_seen"] and approved and (item["ended_at"] or item["started_at"]) < approved]
    report = {"status": "locked", "protocol_sha256": subject["protocol_sha256"], "protocol": protocol, "approved_at": approved, "results_seen_before_the_lock": len(seen),
              "note": ("It was locked before any result of this family was on record." if not seen else
                       "Results of this family were seen before it was locked, so this is a new exploration linked to them. They count toward its budget.")}
    reasons, earlier = [], {}
    for _, item in others:
        if item.get("protocol") and item["protocol_sha256"] != subject["protocol_sha256"] and item["result_seen"] and (item["ended_at"] or "") < subject["started_at"]:
            earlier.setdefault(item["protocol_sha256"], item)
    if earlier:
        report["changed_after_results"] = [{"earlier_protocol_sha256": key, "first_result": item["attempt_id"], "changes": rules.changes(item["protocol"], protocol)}
                                           for key, item in earlier.items()]
        mine = history.holdout_keys(protocol)
        if any(mine & history.holdout_keys(item["protocol"]) for item in earlier.values()):
            reasons.append("The protocol was changed after a result under the earlier one was seen. This is a new exploration, and the final holdout of the "
                           "earlier protocol is not available to it. Name another final holdout that nobody has seen.")
    return {**report, "problems": ["the protocol was changed after a result was seen"] * bool(reasons)}, reasons


# ---------------------------------------------------------------- diagnostics

def _measure(attempt):
    """What the result of an attempt is, for the diagnostics that need returns."""
    from . import scope
    module = (attempt.get("method") or {}).get("module")
    entry = scope.METHODS.get(module)
    if entry is None:
        return {"kind": None}
    study_type, parameters = scope.capabilities(module)["study_type"], attempt.get("parameters") or {}
    if study_type == "portfolio":
        # Without a charged cost the series is gross, and no ratio of it is judged.
        return {"kind": "periodic_strategy_return", "unit": "percent_of_capital", "capital_base": "The capital that the weights of the method are shares of.",
                "net_of_costs": any(parameters.get(name) for name in ("trade_cost_column", "exit_cost_column", "hold_cost_column"))}
    if study_type == "prediction":
        return {"kind": "rank_correlation"}
    return {"kind": "point_difference" if any("points" in unit for unit in entry.get("units", ())) else "event_mean"}


def return_diagnostics(returns, raw, protocol, measured=None, expected=0):
    """Deflated Sharpe, overfitting and effective trials. ``raw`` counts every attempt, also those without returns.

    ``expected`` counts the attempts that could have a series. Without a series the answer is why none applies to ``measured``, the subject's own result.
    """
    from . import validity
    settings = (protocol or {}).get("returns")
    none = {"status": "insufficient", "reason": "No comparable net return series is recorded or supplied, so every attempt counts as independent."}
    if returns is None:
        refused = validity.return_ratio_applicability(measured or {})
        if refused["status"] == "ok":
            refused = none
        return {"deflated_sharpe": refused, "probability_of_overfitting": refused, "effective_trials": {**none, "raw_trials": raw}}
    measure, series, selected = returns["measure"], returns["series"], returns["selected"]
    refused = validity.return_ratio_applicability(measure)
    if refused["status"] == "ok" and settings is None:
        refused = {"status": "insufficient", "reason": "The settings of the return diagnostics were not locked in the protocol field returns, and Jarvis has no default for them."}
    if refused["status"] != "ok":
        return {"deflated_sharpe": refused, "probability_of_overfitting": refused, "effective_trials": {**refused, "raw_trials": raw}}
    effective = validity.effective_trial_estimate(series, raw_trials=raw)
    if effective["status"] == "refused":
        return {"deflated_sharpe": effective, "probability_of_overfitting": effective, "effective_trials": effective}
    sharpes = [stats.get("sharpe_per_period") for stats in (validity.sharpe_statistics([value for _, value in rows]) for rows in series.values())]
    spread = validity.sharpe_dispersion([*sharpes, *[None] * (raw - len(series))])
    sharpe = validity.deflated_sharpe(
        [value for _, value in series[selected]], measure=measure, frequency=returns["frequency"], trial_sharpe_variance=spread.get("variance"),
        raw_trials=raw, effective_trials=effective.get("effective_trials_estimate"), minimum_observations=settings["minimum_observations"],
        periods_per_year=returns.get("periods_per_year"), minimum_lags=settings["minimum_lags"])
    overfit = validity.backtest_overfitting(series, measure=measure, blocks=settings["blocks"], sensitivity_blocks=settings["sensitivity_blocks"], metric=settings["metric"])
    overfit.pop("detail", None)
    absent = max(0, expected - len(series)) + len(overfit.get("excluded") or ())
    if absent and overfit["status"] == "ok":
        # The diagnostic is about every configuration that was tried. A chosen few would flatter the winner.
        overfit = {"status": "insufficient", "reason": f"{absent} attempts have no complete return series here, and this diagnostic needs every configuration that was tried."}
    return {"deflated_sharpe": {**sharpe, "sharpe_dispersion": spread}, "probability_of_overfitting": overfit,
            "effective_trials": {**effective, **({"value": effective["effective_trials_estimate"]} if effective["status"] == "ok" else {})}}


def _supplied(returns, attempts):
    """Check a file of return series. Each series has to be an attempt on record, so none can be left out of the count."""
    from . import validity
    if (not isinstance(returns, dict) or set(returns) - {"periods_per_year"} != {"measure", "frequency", "selected", "series"} or not isinstance(returns["measure"], dict)
            or not isinstance(returns["series"], dict) or not returns["series"] or not all(
                isinstance(rows, list) and rows and all(isinstance(row, list) and len(row) == 2 for row in rows) for rows in returns["series"].values())):
        raise coded("request_invalid", "Supply returns as an object with measure, frequency, selected and series, and optionally periods_per_year. "
                                       "Each series is a list of [date, net return].")
    if returns["selected"] not in returns["series"]:
        raise coded("request_invalid", "selected must name one of the supplied series.")
    by_id = {item["attempt_id"]: item for item in attempts}
    for name in returns["series"]:
        owner, _, number = name.partition("/")
        item = by_id.get(owner)
        if item and item["source"] == "declared":
            if number.isdecimal() and 1 <= int(number) <= (item.get("count") or 0):
                continue
        elif item and not number:
            refused = validity.return_ratio_applicability(_measure(item))
            if refused["status"] == "ok":
                raise coded("series_not_taken", f"Jarvis recorded the return series of the attempt {name} itself, so none can be supplied for it.")
            if _measure(item)["kind"] is not None:
                raise coded("series_not_taken", f"The attempt {name} has no return series. {refused['reason']}")
            continue
        raise coded("series_not_taken", f"The series {name[:80]} is not an attempt of this family. Name it after its attempt ID, or DECLARATION_ID/1, "
                                        "DECLARATION_ID/2 and so on up to the declared count. Declare work done outside Jarvis first.")
    return returns


def _series(output):
    """[[date, return], ...] as a study recorded it, or None if it has none that can be read."""
    try:
        found = [[day, float(value)] for day, value in output["return_series"]]
        right = all(isinstance(day, str) and math.isfinite(value) for day, value in found) and all(one[0] < other[0] for one, other in zip(found, found[1:]))
        return found if found and right else None
    except (ValueError, *MALFORMED):
        return None


def _recorded(history, attempts, subject, output):
    """The return series that the studies of this family recorded, in the form of a supplied file, or None.

    A search picks among training results, so the training series are what a deflated Sharpe ratio is about: the one behind this result against
    every other on the same dates. An attempt on other dates cannot be compared and stays in the raw count without a series.
    """
    from . import standing, validity
    measure = _measure(subject)
    if validity.return_ratio_applicability(measure)["status"] != "ok":
        return None
    chosen = subject["attempt_id"] if subject.get("partition") == "training" else output.get("training_run_id")
    found = {item["attempt_id"]: series for item in attempts if item.get("partition") == "training" and item["ending"] == "completed" and _measure(item) == measure
             and not history.unsound(item["attempt_id"]) and not standing.notes(history.state, item["attempt_id"])
             and (series := _series((history.run(item["attempt_id"]) or {}).get("output") or {}))}
    if chosen not in found:
        return None
    days = [day for day, _ in found[chosen]]
    return {"measure": measure, "frequency": "rebalancing", "selected": chosen, "periods_per_year": (subject.get("parameters") or {}).get("periods_per_year"),
            "series": {name: series for name, series in found.items() if [day for day, _ in series] == days}}


def _folds(protocol, order, rows):
    """The locked walk-forward folds of the training rows, with every row removed and why."""
    from . import datasets, specification, validity
    folds, embargo = (protocol or {}).get("folds"), (protocol or {}).get("embargo")
    if protocol is None:
        return {"status": "insufficient", "reason": "No folds were locked, and Jarvis has no default for them."}
    if folds and "not_applicable" in folds:
        return {"status": "not_applicable", "reason": folds["not_applicable"]}
    if not folds or not embargo:
        return {"status": "insufficient", "reason": "The protocol leaves the folds or the embargo undecided."}
    if rows is None:
        return {"status": "insufficient", "reason": "The training rows of this study are not available."}
    gap = {"embargo_days": 0, "embargo_basis": embargo["not_applicable"]} if "not_applicable" in embargo else {
        "embargo_days": embargo["days"], "embargo_basis": embargo["basis"]}
    method = order.get("analysis_method") or {}
    periods = datasets._interval_columns(method)
    try:
        used = specification.used_rows(order, rows)
        session = periods or (((order["approved"].get("specification") or {}).get("splits") or {}).get("column") or method.get("session_column") or "date",) * 2
        names = [str(row.get("event_id") or "").strip() for row in used]
        unique = len(set(names)) == len(names) and all(names)
        observations = sorted(({"id": names[number] if unique else f"row {number + 1}", "decision": row[session[0]].strip(), "start": row[session[0]].strip(),
                                "end": row[session[1]].strip()} for number, row in enumerate(used)), key=lambda item: item["decision"])
        found = validity.purged_walk_forward(observations, **gap, **({"folds": folds["count"]} if "count" in folds else {"test_windows": folds["windows"]}))
    except (ValueError, KeyError, TypeError, AttributeError) as problem:
        return {"status": "insufficient", "reason": f"The locked folds cannot be formed. {problem}"}
    return {**found, "stitched_test": len(found["stitched_test"]),
            "folds": [{**fold, "training": len(fold["training"]), "test": len(fold["test"])} for fold in found["folds"]],
            "rows_removed": sum(len(fold["removed"]) for fold in found["folds"])}


def _cutoff(attempts, subject, protocol, rows):
    """Where the events of the study stand to what a model could have known."""
    from . import validity
    calls = [call for item in attempts for call in item.get("models") or ()]
    models = sorted({str(call["model"]) for call in calls})
    stated = (protocol or {}).get("model_cutoff")
    cohorts = Counter()
    for row in rows or ():
        day = row.get("date") or None
        decision, resolution = row.get("entry_at") or day, row.get("exit_at") or day
        try:
            # Jarvis records no forecast before an event yet, and an approved brief is not one. So nothing is prospective.
            cohort = validity.cutoff_cohort(decision=decision, resolution=resolution, cutoff=[stated["earliest"], stated["latest"]] if stated else None)["cohort"]
        except (ValueError, TypeError):
            cohort = "uncertain"
        cohorts[cohort] += 1
    return {"models_on_record": models, "cutoff": stated, "events": sum(cohorts.values()), "events_by_cohort": dict(cohorts), "note": (
        ("" if models else "No model call is on record for this family. ") + "A chat model that proposed or worded the idea is not visible to Jarvis."
        + ("" if stated else " No model cutoff was locked, so no event can count as after it.")
        + " An event without a usable date is uncertain. No event counts as prospective, because no forecast is on record: approving a brief is not a forecast.")}


# ---------------------------------------------------------------- the assessment

def _holdouts(found):
    """The evidence of the other holdouts in words."""
    count, missed, open_ended = found["evaluated"], found["did_not_meet_their_criteria"], found["had_no_criteria"]
    words = ("" if found.get("unverifiable") or found.get("set_aside") else " No other holdout of this family was evaluated.") if not count else (
        f" {count} other holdout{' of this family was' if count == 1 else 's of this family were'} evaluated: "
        f"{missed} did not meet the criteria of {'its' if count == 1 else 'their'} own brief, {count - missed - open_ended} did"
        + (f", {open_ended} had none" if open_ended else "") + ".")
    if found["gave_no_result"]:
        words += f" {found['gave_no_result']} more {'was' if found['gave_no_result'] == 1 else 'were'} opened and gave no result."
    if doubt := found.get("unverifiable"):
        words += f" {doubt} other holdout{' of this family has a result' if doubt == 1 else 's of this family have results'} that cannot be verified. {'It counts' if doubt == 1 else 'They count'} as tried, and neither as met nor as missed."
    if removed := found.get("set_aside"):
        words += f" {removed} other holdout{' is' if removed == 1 else 's are'} no longer in good standing. The attempts still count. Their original results are excluded from current support."
    return words


def _uncounted(related):
    from . import gate
    return _listed(related) + gate.limited("", " That check compares only the saved ideas that this request may use.")


def _listed(related):
    return f" The duplicate check calls {len(related)} saved idea{'' if len(related) == 1 else 's'} related that {'is' if len(related) == 1 else 'are'} not counted here." if related else ""


def statement(totals, gaps, locked, decision=None, related=()):
    """The sentence that has to stand beside a validated result."""
    count = totals["raw_attempts"]
    if not count:
        from . import gate
        return gate.limited("No attempt is on record in this research family.",
                            "No attempt that this request may use is on record in this research family.") + _uncounted(related)
    others = count - 1
    details = ", ".join(f"{number} {name.replace('_', ' ')}" for name, number in totals["by_ending"].items() if number)
    words = f"{'At least ' if gaps else ''}{count} attempt{'s' if count != 1 else ''} on record in this research family ({details}), so {others} besides this result."
    if totals["declared_and_not_verifiable"]:
        words += f" {totals['declared_and_not_verifiable']} of them are only declared, and Jarvis cannot check them."
    if recorded := totals.get("stated_and_on_record"):
        words += f" {_number(recorded)} that an evidence plan states {'was' if recorded == 1 else 'were'} taken to be on record already. If not, there were more."
    words += _holdouts(totals["other_holdouts"]) + _uncounted(related)
    if gaps:
        words += " The history is incomplete: " + ", ".join(f"{gap['count']} {gap['kind'].replace('_', ' ')}" for gap in gaps) + "."
    if not locked:
        words += " No protocol was locked, so no limit judged this number and the assessment is HOLD."
    elif decision:
        words += f" Assessment under the locked protocol: {decision}."
    return words


def _subject(history, members, run_id):
    """The study an assessment is about: the one named, or the family's latest finished holdout, or its latest study."""
    studies = [seq for seq in members if history.rows[seq][2] == "study"]
    if run_id is not None:
        named = next((seq for seq in studies if history.rows[seq][0] == run_id), None)
        if named is None:
            raise coded("request_invalid", "That is a declaration of work outside Jarvis. Assess the idea by its profile_id instead.")
        return named
    ranked = []
    for seq in studies:
        with suppress(ValueError, KeyError, TypeError):
            item = history.attempt(seq)
            ranked.append((item["ending"] == "completed" and item["partition"] in HELD, item["ending"] == "completed", seq > 0, abs(seq), seq))
    return max(ranked)[-1] if ranked else None


def _no_study():
    from . import gate
    return gate.limited("No study is on record.", "No study that this request may use is on record.")


def _judge(history, members, subject_seq, run, returns=None):
    """Everything about one family that a decision needs, and the decision."""
    from . import protocol as rules, validity
    attempts, gaps, totals = _counted(history, members, subject_seq)
    subject = attempts[members.index(subject_seq)] if subject_seq is not None else {}
    protocol = subject.get("protocol")
    output = (run or {}).get("output") or {}
    completed = subject.get("ending") == "completed"
    held = completed and subject.get("partition") in HELD
    from . import standing
    unsound = held and (subject_seq in history.doubtful or history.unsound(subject["attempt_id"])
                        or bool(standing.notes(history.state, subject["attempt_id"])))
    if unsound:
        output = {}
    lock, lock_reasons = _lock(history, members, attempts, subject, subject_seq) if subject else (
        {"status": "none", "note": _no_study(), "problems": []}, [])
    own = _recorded(history, attempts, subject, output) if subject else None
    if own and returns is not None:
        raise coded("series_not_taken", "Jarvis recorded the return series of this study and its family itself. Assess it again without a file.")
    returns = own if returns is None else _supplied(returns, attempts)
    # Declared work and tries in research jobs may have a series somewhere. A refused study and a mean of events have none.
    expected = totals["declared_and_not_verifiable"] + totals["by_ending"].get("in_research_jobs", 0) + sum(
        item["source"] == "study" and item["ending"] != "refused" and _measure(item)["kind"] in (None, "periodic_strategy_return") for item in attempts)
    if own:
        # A holdout tries nothing new: its configuration is the one of its training run, whose series is here.
        expected -= sum(item.get("partition") in HELD and item["ending"] == "completed"
                        and ((history.run(item["attempt_id"]) or {}).get("output") or {}).get("training_run_id") in own["series"] for item in attempts)
    diagnostics = {
        "raw_attempts": {"status": "ok", "value": totals["raw_attempts"]},
        "holdout_sample": {"status": "ok", "value": output.get("n")} if held and not unsound else {
            "status": "insufficient", "reason": "The result of this holdout cannot be verified." if unsound else "The holdout has not been evaluated."},
        "mean_excess_change": {"status": "ok", "value": float(output["mean_excess_change"])} if held and not unsound and "mean_excess_change" in output else {
            "status": "insufficient", "reason": "The result of this holdout cannot be verified." if unsound else "There is no holdout mean."},
        **return_diagnostics(returns, totals["raw_attempts"], protocol, _measure(subject), expected)}
    limits, reasons = {}, []
    if unsound:
        reasons.append("The original holdout is no longer available as verified evidence.")
    if protocol:
        limits = {"raw_attempts": {"maximum": protocol["trial_budget"]} if protocol["trial_budget"] else {},
                  "holdout_sample": {"minimum": protocol["minimum_sample"]} if protocol["minimum_sample"] else {}, **(protocol["limits"] or {})}
        reasons += [f"The protocol leaves {name} undecided." for name in rules.undecided(protocol) if name not in ("trial_budget", "minimum_sample")]
        final = protocol["final_holdout"]
        # Nobody can name the dataset of a confirmation in advance: its rows did not exist when the protocol was locked.
        if held and final and subject["partition"] == "holdout" and (not history.holdout_keys(protocol) & {("dataset", name) for name in subject["datasets"][:1]}
                               or (subject.get("split") or {}).get("training_through") != final["after"]):
            reasons.append(f"This study did not use the final holdout the protocol names, {final['dataset_id']} after {final['after']}.")
    if not held:
        reasons.append("The final holdout has not been evaluated.")
    freshness = (output.get("exposure") or {}).get("holdout_freshness")
    if held and freshness != "fresh":
        reasons.append(f"The holdout is not shown to be new. {(output.get('exposure') or {}).get('note') or 'Earlier looks at it were not tracked when it was used.'}")
    unaccepted = _unaccepted(gaps, protocol)
    reasons += [f"The history of this family is incomplete and the protocol does not accept it. {gap['kind']} ({gap['count']}): {gap['what']}" for gap in unaccepted]
    reasons += lock_reasons
    order, rows, training = {}, None, None
    if run is not None:
        order, rows = history.order(run), (run["input"] or {}).get("rows")
        training = rows if subject.get("partition") not in HELD else history.rows_of(output.get("training_run_id"))
    folds = _folds(protocol, order, training)
    if protocol and folds["status"] == "insufficient":
        reasons.append(folds["reason"])
    final = validity.final_assessment(limits, diagnostics)
    reasons = [*final["reasons"], *reasons]
    return {"attempts": attempts, "totals": totals, "gaps": gaps, "unaccepted_gaps": unaccepted, "lock": lock, "lock_reasons": lock_reasons, "diagnostics": diagnostics,
            "folds": folds, "cutoff_cohort": _cutoff(attempts, subject, protocol, rows if held else None), "subject": subject, "freshness": freshness,
            "exposure": output.get("exposure"), "recorded_series": sorted(own["series"]) if own else None,
            "assessment": {"decision": "HOLD" if reasons else "limits met", "reasons": reasons, "checks": final["checks"], "note": final["note"]}}


def _related(history, members, subject, subject_seq):
    """Saved ideas that the duplicate check calls related to this one and that are not in its family. Nothing joins them but a person."""
    from . import gate, profiles
    idea = subject.get("idea") or {}
    try:
        profile = profiles.get_profile(history.state, idea.get("profile_id"), idea.get("revision"))
        near = profiles.related_candidates(history.state, profile, limit=None)
    except (ValueError, OSError, KeyError, TypeError) as problem:
        return {"status": "not checked", "ideas": [], "note": f"The duplicate check could not run. {cause(problem)}"}
    counted = history.related_ideas({history.attempt(seq)["idea"].get("profile_id") for seq in members if seq not in history.damaged} - {None})
    found = []
    for row in near:
        if row["profile_id"] in counted:
            continue
        tried = [history.rows[seq][0] for seq in history.members(profile_id=row["profile_id"]) if seq not in history.closed]
        found.append({**row, "attempts": len(tried), "link_command": (
            f"python run.py link-attempts {history.rows[subject_seq][0]} {tried[-1]} --by NAME --note REASON" if tried else None)})
    return {"status": "checked", "ideas": found, "note": (
        "These are not counted, because similar wording does not prove that two ideas are one search. If they are, run link_command. "
        "An idea without an attempt has nothing to link yet. The check compares the wording of saved ideas and gives at most ten, "
        "so it can miss an idea whose question and hypothesis were both reworded."
        + gate.limited("", " The ideas and their attempts are those that this request may use. Others may exist."))}


def _active_counts(history, members, subject_seq, totals):
    """Exclude withdrawn outcomes from present support. Preserve the historical attempt budget."""
    from . import standing
    own = history.holdouts[subject_seq][0] if subject_seq in history.holdouts else None
    results = history.outcomes(members)
    units = {history.rows[seq][0]: unit or seq for seq in members if seq in history.holdouts
             for unit, outcome in [history.holdouts[seq]] if outcome != "no_result" and (own is None or unit != own)
             and results.get(unit or seq) in ("met", "missed", "no_criteria")}
    if not units:
        return
    with standing.Standing(history.state) as reader:
        aside = {unit for rid, unit in units.items() if reader.notes(rid)}
    if aside:
        removed = Counter(results[unit] for unit in aside)
        kept = totals["other_holdouts"]
        totals["historical_other_holdouts"] = kept.copy()
        kept["set_aside"] = len(aside)
        kept["evaluated"] -= len(aside)
        kept["did_not_meet_their_criteria"] -= removed["missed"]
        kept["had_no_criteria"] -= removed["no_criteria"]


def _current_basis(state, attempts, run, decision):
    """An old criterion can still be met while its recommendation has lost support."""
    from . import interpretations, revisions
    try:
        stored = interpretations._stored(state)
    except (OSError, sqlite3.Error):
        stored = None
    current = {}
    for item in attempts:
        if item["source"] != "study" or item["ending"] != "completed":
            continue
        rid = item["attempt_id"]
        subject = run is not None and rid == run["id"]
        required = subject and bool(run["input"].get("prerequisites"))
        if not required and (stored is None or rid not in stored[0]):
            continue
        change = revisions.support(state, rid, stored=stored, required=required)
        if change and change["status"] in ("suspended", "refreshed"):
            current[rid] = item["support"] = change
            if subject and change["status"] == "suspended":
                decision["decision"] = "HOLD"
                decision["reasons"].append(change["reason"])
    return current


def assess(state, *, profile_id=None, run_id=None, returns=None, shown=SHOWN):
    """How much was tried in one research family, what is missing from that history, and whether the locked limits are met."""
    from . import gate, outcomes, profiles
    if (profile_id is None) == (run_id is None):
        raise coded("request_invalid", "Name either an idea by profile_id or one study by run_id.")
    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("record_unknown", "There is no journal here yet, so no attempt is on record.")
    if profile_id is not None:
        profiles.get_profile(state, profile_id)
    else:
        gate.known(run_id)
    history = History(state)
    members = history.members(run_id=run_id, profile_id=profile_id)
    if history.closed_to(members):
        return {"history": {"status": "not available to this request"}, "statement": CLOSED, "assessment": {"decision": "HOLD", "reasons": [CLOSED]}}
    subject_seq = _subject(history, members, run_id)
    run = history.run(history.rows[subject_seq][0]) if subject_seq is not None else None
    found = _judge(history, members, subject_seq, run, returns)
    attempts, decision, shows = found["attempts"], found["assessment"], None
    _active_counts(history, members, subject_seq, found["totals"])
    if run is not None and run["status"] == "ok":
        finding = next(iter(outcomes.findings(state, run_id=run["id"])), {})
        shows = finding.get("shows")
        if finding.get("evidence_status") != "verified":
            decision["reasons"].append((finding.get("standing") or {}).get("note") or "The stored result of this study could not be verified again, so nothing can rest on it.")
            decision["decision"] = "HOLD"
    _mark_use(history, members, attempts)
    updates = _current_basis(state, attempts, run, decision)
    ideas = {item["idea"].get("profile_id") for item in attempts} - {None}
    untried = sorted(name for name in history.related_ideas(ideas | ({profile_id} - {None})) if gate.idea_open(name) and name not in {
        item["idea"].get("profile_id") for item in attempts if item["source"] == "study"})
    calls_on_record = gate.readable(history.calls, lambda name: [name])
    calls = {call["run_id"] for item in attempts for call in item.get("models") or ()}
    related = _related(history, members, found["subject"], subject_seq) if found["subject"] else {"status": "not checked", "ideas": [], "note": _no_study()}
    text = statement(found["totals"], found["gaps"], found["lock"]["status"] == "locked", decision["decision"], related["ideas"])
    if updates:
        text += " These counts describe the original calculations. Check the revised support before relying on a recommendation."
        for rid, update in list(updates.items())[-shown:]:
            text += f" Study {rid} has {update['status']} support. {update['reason']}"
    return {
        "family": {"family_id": _family_name(attempts[0]["attempt_id"]) if attempts else None, "ideas": sorted(ideas), "ideas_without_an_attempt": untried,
                   "names": sorted({item["protocol"]["family"] for item in attempts if (item.get("protocol") or {}).get("family")})},
        "assessed_attempt": found["subject"].get("attempt_id"),
        **({"shows": shows} if shows else {}),
        "history": {"status": "incomplete" if found["gaps"] else "complete as far as Jarvis can tell", **found["totals"], "gaps": found["gaps"],
                    "gaps_not_accepted": [gap["kind"] for gap in found["unaccepted_gaps"]],
                    "model_calls": {"behind_these_attempts": len(calls), "that_led_to_no_attempt_here": sum(name not in calls for name in calls_on_record)},
                    "note": "Work outside Jarvis that nobody declared is not visible here. " + UNVERIFIED},
        "statement": text,
        "related_ideas": related, "protocol": {key: value for key, value in found["lock"].items() if key != "problems"}, "diagnostics": found["diagnostics"],
        **({"returns_note": "The return series are those that Jarvis recorded for the training studies of this family on the same dates.", "return_series_of": found["recorded_series"]}
           if found["recorded_series"] else {} if returns is None else {"returns_note": "The return series were supplied by the caller. Jarvis checked their form and did not calculate them."}),
        "folds": found["folds"], "cutoff_cohort": found["cutoff_cohort"], "exposure": found["exposure"], "assessment": decision,
        "attempts": [{key: value for key, value in item.items() if key not in ("protocol", "started_at", "order_id", "draft_id")} for item in attempts[-shown:]],
        "attempts_not_shown": max(0, len(attempts) - shown)}


def _mark_use(history, members, attempts):
    """Say for each attempt whether its result was used to choose, as far as the journal shows."""
    chosen = [(seq, history.frozen.get(item["attempt_id"])) for seq, item in zip(members, attempts) if item["attempt_id"] in history.frozen]
    for seq, item in zip(members, attempts):
        compared = item["result_seen"] and item.get("partition") == "training" and any(
            other != seq and (at is None or (item["ended_at"] or "") <= at) and _shares_data(history.keys[seq], history.keys[other]) for other, at in chosen)
        item["used_for_selection"] = ("chosen" if item.pop("chosen") else "seen before the choice was frozen" if compared else "not on record")


def summary(found, related):
    """What is kept with a validated conclusion and shown beside it."""
    locked, decision = found["lock"]["status"] == "locked", found["assessment"]["decision"]
    return {"counted_at": now(), **_count_of(found["gaps"], found["totals"]), "related_ideas": related["ideas"], "related_ideas_note": related["note"],
            "history": "incomplete" if found["gaps"] else "complete as far as Jarvis can tell", "protocol_sha256": found["lock"].get("protocol_sha256"),
            "assessment": decision, "statement": statement(found["totals"], found["gaps"], locked, decision, related["ideas"])}


def _count_of(gaps, totals):
    """The part of a count that decides. If it is what was stored, so is the decision."""
    return {**{key: totals[key] for key in ("raw_attempts", "by_ending", "other_holdouts", "stated_and_on_record") if key in totals}, "gaps": {gap["kind"]: gap["count"] for gap in gaps}}


def _standing(history, members, subject_seq, gaps, totals):
    """What stands against a validated result now, in a few words. The rest of its assessment cannot change after it was recorded."""
    attempts = _counted(history, members, subject_seq)[0]
    subject = attempts[members.index(subject_seq)]
    protocol = subject.get("protocol")
    budget = (protocol or {}).get("trial_budget")
    return [*([f"{_number(totals['raw_attempts'])} {'is' if totals['raw_attempts'] == 1 else 'are'} above the locked budget of {budget}"]
              if budget and totals["raw_attempts"] > budget else []),
            *[f"{gap['count']} {gap['kind'].replace('_', ' ')} {'is' if gap['count'] == 1 else 'are'} not accepted" for gap in _unaccepted(gaps, protocol)],
            *_lock(history, members, attempts, subject, subject_seq)[0]["problems"]]


def _then_and_now(recorded, gaps, totals, related, against):
    """What was decided with the number at the time, and what holds for the number now."""
    locked = bool(recorded.get("protocol_sha256"))
    then = f"When this was recorded: {_number(recorded['raw_attempts'])}, " + (
        f"{recorded.get('assessment')}." if locked else "and no protocol was locked, so no limit judged that number.")
    now_ = statement(totals, gaps, locked, "HOLD" if against else recorded.get("assessment"), related)
    return f"{then} Now: {now_}" + (f" {'Reason' if locked else 'It could not be recorded as validated now'}: {'; '.join(against)}." if against else "")


def require_counted(state, run_id):
    """Refuse a new validated conclusion unless its family's history is on record and its locked limits are met."""
    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("attempts_unknown", "There is no journal here, so no attempt is on record.")
    history = History(state)
    seq = next((seq for seq, row in history.rows.items() if row[0] == run_id), None)
    if seq is None or seq < 0:
        raise coded("attempts_unknown", "This study was never registered as an attempt, so how much was tried before it is unknown. It cannot be recorded as validated.")
    members = history.members(run_id=run_id)
    if history.closed_to(members):
        raise coded("not_allowed_to_count", f"This result cannot be recorded as validated. {CLOSED}")
    found = _judge(history, members, seq, history.run(run_id))
    if found["lock"]["status"] == "locked":
        problems = found["assessment"]["reasons"]
    else:
        # Nobody set a limit, so none can be missed. What is left is whether the number is known and whether there was a search.
        problems = [f"The history of this research family is incomplete. {gap['what']} Only a locked protocol can accept that." for gap in found["unaccepted_gaps"]]
        problems += found["lock_reasons"]
    if problems:
        raise coded("not_countable", "This result cannot be recorded as validated. " + " ".join(problems)
                                     + f" {statement(found['totals'], found['gaps'], found['lock']['status'] == 'locked', found['assessment']['decision'])}")
    return summary(found, _related(history, members, found["subject"], seq))


def not_judged(state, run_id, *, dataset_id=None):
    """The reasons of ``unjudged``."""
    return unjudged(state, run_id, dataset_id=dataset_id)[0]


def unjudged(state, run_id, *, dataset_id=None):
    """(reasons, counted): why no result of this study could be recorded as validated, whatever it shows: the reasons that lie in the protocol, or its absence.

    A study that runs right now has shown nothing yet, so it is left out. It counts as soon as a result is judged. ``dataset_id`` is later data for
    the same design: a study of it that stopped before it was given rows is the same try, and one that was given rows used its only one.
    ``counted`` is true if the only reason is that other things were tried and no protocol was locked. Each of them then stands in the number of
    attempts and raises the mark. It is false if a limit was broken, or if another result speaks against this one: also a holdout of the same idea that missed its criteria or had none, however small the difference in design.
    """
    history = History(state)
    seq = next((seq for seq, row in history.rows.items() if row[0] == run_id), None)
    if seq is None or seq < 0:
        return [], False
    members = history.members(run_id=run_id)
    if history.closed_to(members):
        return [], False  # ``known`` says that it may not be counted.
    attempts, _, totals = _counted(history, members, seq)
    budget = (attempts[members.index(seq)].get("protocol") or {}).get("trial_budget")
    # The study this is asked for is one more attempt. If it is running already, it is among them.
    number = totals["raw_attempts"] - totals["by_ending"]["unfinished"] + 1
    over = [f"The locked protocol allows {_number(budget)} for this family, and this would be number {number}."] if budget and number > budget else []
    # Declarations belong to the idea, with no dataset of their own.
    # A damaged record has no reliable membership. Keep both for review.
    ended = [(other, item) for other, item in zip(members, attempts)
             if other == seq or item["ending"] != "unfinished" and
              (dataset_id is None or item.get("unreadable") or item["source"] == "declared" or dataset_id not in item["datasets"])]
    report, reasons = _lock(history, *map(list, zip(*ended)), attempts[members.index(seq)], seq)
    counted = report["status"] == "none" and len(reasons) == 1 and "other attempts ran under a locked protocol" not in report["problems"] and all(item["kind"] == "another_design" for item in report["search"]) and not (totals["other_holdouts"]["did_not_meet_their_criteria"] or totals["other_holdouts"]["had_no_criteria"] or totals["other_holdouts"].get("unverifiable"))
    return over + reasons, bool(counted and not over)


def _tries(history, members, seq, records):
    """How many different things were tried until this result, itself included. It sets the mark of ``kit/power.pass_mark``.

    Each design on each dataset counts once, however often it ran and also if it failed, with declared work, what the plans state beyond that and
    the tries of research jobs. A result on a holdout or on later data is judged by what was known when it was made, so what is tried afterwards changes
    no earlier verdict. The holdout of a design is the test of that try and no other one. Its confirmation on later data is a second chance and counts.
    """
    own = records[seq].get("partition") in HELD
    until = [other for other in members if not own or (other > 0, abs(other)) <= (seq > 0, abs(seq))]
    # A study that is running now gives no result to choose from yet. It counts for its own result, and for every later one.
    left_out = ("refused",) if own else ("refused", "unfinished")
    units = {history.unit(records[other]) or other for other in until if history.rows[other][2] == "study" and (
        other == seq or other in history.damaged or other in history.doubtful or history.ended(other)[1]["ending"] not in left_out)}
    elsewhere, jobs, *_ = history.stated(until)
    return len(units) + sum(history.declared.get(other) or 1 for other in members if history.rows[other][2] == "declared") + elsewhere + sum(jobs.values())


def known(state, run_id):
    """How much is known to have been tried in the family of a study: {"attempts", "on_record", "tries", "counted", "in_research_jobs", "unnamed_jobs", "gaps", "statement"}.

    ``attempts`` counts the studies on record, declared work, what the evidence plans state and the tries of research jobs. It is None, and
    ``counted`` false, if this request may not know it. ``counted`` is also false while the history has a gap that no protocol accepts.
    ``unnamed_jobs`` are the jobs that searched the data of this study, or the prices of the job its plan names, and that the plan does not name.

    ``on_record`` is what ``kit/checks`` compares with the plan, this study included: what Jarvis knows without the plan. It holds each design
    on each dataset whose result was seen, declared work and the tries of unnamed jobs. Repeating a run shows nothing new, so it adds nothing. A run of
    the same design on the version of a file that this one corrects adds nothing here either, and counts in ``tries``.
    ``tries`` is what the mark of a result counts, see ``_tries``.
    """
    history = History(state)
    seq = next((seq for seq, row in history.rows.items() if row[0] == run_id), None)
    nothing = {"attempts": None, "on_record": None, "tries": None, "counted": False, "in_research_jobs": None, "unnamed_jobs": [], "gaps": []}
    if seq is None or seq < 0:
        return {**nothing, "statement": "This study was never registered as an attempt, so how much was tried before it is unknown."}
    members = history.members(run_id=run_id)
    if history.closed_to(members):
        return {**nothing, "statement": CLOSED}
    gaps, totals = _tally(history, members, seq)
    _, plan, searched = history.plans.get(seq, (None, None, None))
    records = {seq: {} if seq in history.damaged else loads(history.rows[seq][3]) for seq in members}
    seen = {history.unit(records[other]) or other for other in members if history.rows[other][2] == "study" and not history.corrects(records[seq], records[other])
            and (other == seq or other in history.damaged or other in history.doubtful or history.ended(other)[1].get("result_seen"))}
    named, jobs = ((plan or {}).get("search") or {}).get("job_id"), history.stated(members)[1]
    on_record = len(seen) + sum(history.declared.get(other) or 1 for other in members if history.rows[other][2] == "declared") + sum(
        tries for job, tries in jobs.items() if job != named)
    return {"attempts": totals["raw_attempts"], "on_record": on_record, "tries": _tries(history, members, seq, records), "counted": not _unaccepted(gaps, records[seq].get("protocol")), "in_research_jobs": sum(jobs.values()),
            "unnamed_jobs": sorted({*((searched or {}).get("jobs") or ())} - {named}), "gaps": gaps, "statement": statement(totals, gaps, True)}


def _weighed_with(state, history, members, seq):
    from . import standing
    own = history.holdouts[seq][0] if seq in history.holdouts else None
    others = {history.rows[other][0]: unit or other for other in members if other != seq and other in history.holdouts
              for unit, outcome in [history.holdouts[other]] if (own is None or unit != own) and outcome != "no_result"}
    found = standing.weighed_with(state, others) if others else None
    return found and (" " + found[0], found[1])


def disputed_history(state, run_id, recorded):
    """Did a registered study present for this decision disappear or change status?

    Keep a protocol's accepted gaps and disregard work registered after the
    count. A missing study still occupies an attempt slot, so comparing just
    the before/after totals cannot detect this loss.
    """
    when = recorded.get("counted_at")
    if not isinstance(when, str) or not when:
        return False  # Older summaries lack this point of comparison.
    history = History(state, counts_only=True)
    family = history.members(run_id=run_id)
    prior = [seq for seq in family if seq > 0 and history.rows[seq][2] == "study" and history.rows[seq][1] <= when]
    absent = sum(history.rows[seq][0] not in history.runs for seq in prior)
    doubtful = sum(seq in history.doubtful for seq in prior)
    allowed = recorded.get("gaps", {})
    return absent > allowed.get("missing_runs", 0) or doubtful > allowed.get("doubtful_endings", 0)


def weighed_now(state, run_id):
    """The sentence of ``annotate`` about other holdouts, for a document that was saved earlier. Empty when all stand."""
    with suppress(ValueError, AttributeError, sqlite3.Error):
        history = History(state, counts_only=True)
        members = history.members(run_id=run_id)
        if history.closed_to(members):
            return ""  # CLOSED already says that the result cannot count as validated. More would tell that something closed was withdrawn.
        found = _weighed_with(state, history, members, next(seq for seq in members if history.rows[seq][0] == run_id))
        return found[0].strip() if found else ""
    return ""


def annotate(state, findings):
    """Put the number of attempts beside every validated conclusion. Other findings are left as they are."""
    wanted = [item for item in findings if item.get("conclusion") == "validated" or any(
        entry.get("conclusion") == "validated" for entry in item.get("interpretation_history") or ())]
    try:
        history = History(state, counts_only=True) if wanted and (Path(state) / "journal.sqlite3").is_file() else None
    except (Unreadable, *MALFORMED) as problem:
        for item in wanted:
            item.update(attempts_note=str(problem) if isinstance(problem, Unreadable) else UNREADABLE, attempts_unreadable=True)
        return findings
    full = None
    for item in wanted:
        try:
            members = history.members(run_id=item["run_id"])
        except (ValueError, AttributeError):
            item["attempts_note"] = "This study is not in the journal, so how much was tried before it is unknown."
            continue
        seq = next(seq for seq in members if history.rows[seq][0] == item["run_id"])
        if "interpretation_history" in item:
            item["interpretation_history"] = [_entry(history, entry, item["run_id"]) for entry in item["interpretation_history"]]
        if history.closed_to(members):
            item["attempts_note"] = CLOSED
            continue
        gaps, totals = _tally(history, members, seq)
        note, known = _weighed_with(state, history, members, seq) or ("", True)
        recorded = next((entry["attempts"] for entry in reversed(item.get("interpretation_history") or ())
                         if entry.get("conclusion") == "validated" and entry.get("attempts")), None)
        if recorded is None:
            item["attempts_note"] = statement(totals, gaps, False) + note
            continue
        related = [idea for idea in recorded.get("related_ideas") or () if history.find("profile:" + idea["profile_id"]) != history.find(seq)]
        if not note and all(recorded.get(key) == value for key, value in _count_of(gaps, totals).items()):
            item["attempts_note"] = statement(totals, gaps, bool(recorded.get("protocol_sha256")), recorded.get("assessment"), related)
            continue
        full = full or History(state)
        against = _standing(full, full.members(run_id=item["run_id"]), seq, gaps, totals)
        if against and not known:  # A reason would count what this request may not know.
            against, note = [note.strip(" .")], ""
        item["attempts_note"] = _then_and_now(recorded, gaps, totals, related, against) + note
        if totals["raw_attempts"] < recorded["raw_attempts"]:
            item["attempts_lost"] = recorded["raw_attempts"] - totals["raw_attempts"]
    return findings


# ---------------------------------------------------------------- what was stored for another reader

def _closed(history, run_id):
    try:
        return history.closed_to(history.members(run_id=run_id))
    except ValueError:
        return True


def _entry(history, entry, run_id):
    """A stored conclusion. Its summary was made for the person who recorded it, who may have been allowed more."""
    found = entry.get("attempts")
    if not history.partial or not isinstance(found, dict) or "raw_attempts" not in found:
        return entry
    if _closed(history, run_id) or not all(name in found for name in ("by_ending", "other_holdouts", "gaps")) or "declared" not in found["by_ending"]:
        return {**entry, "attempts": {"statement": CLOSED}}
    from . import gate
    related = [{key: idea.get(key) for key in ("profile_id", "revision", "question", "differences")}
               for idea in found.get("related_ideas") or () if gate.idea_open(idea["profile_id"])]
    gaps = [{"kind": kind, "count": count} for kind, count in found["gaps"].items()]
    totals = {**found, "declared_and_not_verifiable": found["by_ending"]["declared"]}
    return {**entry, "attempts": {**found, "related_ideas": related, "statement": statement(
        totals, gaps, bool(found.get("protocol_sha256")), found.get("assessment"), related)}}


def shown(state, value):
    """A saved document, such as a briefing or a review, with what it says about attempts as this request may see it."""
    from . import gate
    if gate.current() is None or not (Path(state) / "journal.sqlite3").is_file() or not re.search('"attempts|"untested"|No study run is', encode(value)):
        return value
    history = History(state, counts_only=True)

    def walk(item, run_id):
        if isinstance(item, list):
            return [walk(part, run_id) for part in item]
        if not isinstance(item, dict):
            return item
        inner = [part for part in (item.get("latest_outcome"), item.get("details")) if isinstance(part, dict)]
        run_id = next((part[key] for part in (item, *inner) for key in ("run_id", "case_id") if part.get(key)), run_id)
        item = {key: walk(part, run_id) for key, part in item.items()}
        for key in ("research_status", "conclusion", "study_status"):
            if item.get(key) == "untested":
                item[key] = gate.NO_STUDY  # Saved before the policy, like the sentence below.
        if isinstance(item.get("next_step"), str):
            item["next_step"] = item["next_step"].replace(*gate.NO_RUN)
        if "attempts_note" in item and _closed(history, run_id):
            item["attempts_note"] = CLOSED
        return _entry(history, item, run_id)
    return walk(value, None)

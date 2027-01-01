"""Asks for permission at every point where Jarvis starts work, reads data, answers or exports.

``authority`` decides. This module supplies what the decision needs: who is asking, from the environment the
host set before the start; which data is touched, from the dataset registry and the journal; who wrote the
item, from its stored record; and the signed decision, from a folder the host names. None of it comes from a
tool argument. Without a policy every function here returns at once and nothing is checked.

One ``Operation`` covers one tool call, command or page request. It is found through a context variable, so
code that reads rows or saved results asks the operation it runs in, and is refused when there is none. A
refusal cannot be swallowed: once a required step is refused, the whole operation ends without an answer.

This runs as the same user as the caller. It guards the product's own paths and cannot stop code that
edits this module or opens the files directly.
"""
import argparse
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout, suppress
from contextvars import ContextVar
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
import uuid

from . import authority, methods
from .authority import Decision, Denied, Request, SignedDecision, Subject
from .store import digest, encode, loads, now

HISTORY = "authority.sqlite3"
MARK = "policy-mark.json"
DECISIONS_ENV, EXPORT_ENV = "JARVIS_DECISIONS_DIR", "JARVIS_EXPORT_DIR"
IDENTITY = {"principal": "JARVIS_PRINCIPAL", "service": "JARVIS_SERVICE", "desk": "JARVIS_DESK", "purpose": "JARVIS_PURPOSE"}
WORKSPACE_ENV, CLASS_ENV = "JARVIS_WORKSPACE", "JARVIS_WORKSPACE_DATA_CLASS"
DESTINATION_ENV, EXPORT_DESTINATION_ENV = "JARVIS_DESTINATION", "JARVIS_EXPORT_DESTINATION"
# Only the environment Jarvis was started with may set these. An .env file is a file the model could write.
HOST_NAMES = (authority.POLICY_ENV, authority.SIGNERS_ENV, *IDENTITY.values(), WORKSPACE_ENV, CLASS_ENV, DESTINATION_ENV,
              EXPORT_DESTINATION_ENV, DECISIONS_ENV, EXPORT_ENV, "JARVIS_DATASETS_FILE", "JARVIS_EXPOSURE_FILE", "JARVIS_EXPOSURE_AUTHORITY",
              "JARVIS_HISTORY_ANCHOR", "JARVIS_PORTABLE_LATEST", "JARVIS_IMPORT_DIR", "JARVIS_STATE_DIR", "JARVIS_APPROVED_BUILD",
              "JARVIS_LIMITS_FILE", "JARVIS_ALERT_DIR", *methods.SETTINGS, "PATH")

# Said by every answer that leaves things out, also when nothing was left out. So it reveals nothing.
COVERAGE = "This answer covers only what this request may use. Other records may exist."
# Said instead of a denial such as "untested", which would be false when a study exists that this request may not use.
NO_STUDY = "no study that this request may use"
NO_RUN = " No study run is recorded for that work order.", " No study run that this request may use is recorded for that work order."
# The tools and commands that take out what the request may not use, or show a list made that way. Others refuse as a whole.
FILTERED = frozenset(
    ["mcp:jarvis_" + name for name in (
        "list_runs", "list_datasets", "list_lessons", "list_profiles", "assess_family", "recall", "search_studies", "view_evidence", "daily", "investigate",
        "create_profile", "frame_brief", "monitoring")]
    + ["cli:list-datasets", "cli:journal", "cli:create-profile", "cli:list-profiles", "cli:assess-family", "cli:standing", "cli:monitor", "cli:withdraw", "cli:incident"])

REASONS = {
    "session_missing": "This call did not come through a tool, command or page that asked for permission.",
    "wrong_workspace": "This step belongs to another state folder than the one the operation was opened for.",
    "data_unavailable": "No record or dataset with that ID is available for this request.",
    "registry_unusable": "The dataset registry cannot be read, so the data cannot be classified.",
    "register_missing": "A holdout needs the shared exposure register under a policy, and it is not set up.",
    "decision_unreadable": "A signed decision for this item cannot be read, and it may be a refusal.",
    "export_outside": "Files can only be written inside the export folder that the host names.",
    "monitoring_open": "A result can be used for a position only while monitoring is complete and within its limits.",
    "export_unidentified": "This file does not belong to one saved record, so nobody can sign for its export.",
    "policy_required": "This state folder is governed by an access policy, and this program was started without one. Nothing was read or changed.",
    "mark_unavailable": "The state folder could not be marked as governed, so a program without the policy could still open it.",
}
_FIX = {
    "context_missing": "The host must set " + ", ".join((*IDENTITY.values(), WORKSPACE_ENV, CLASS_ENV, DESTINATION_ENV))
                       + " before Jarvis starts.",
    "session_missing": "Use a Jarvis tool or command.",
    "wrong_workspace": "Start a separate operation for that folder.",
    "data_unavailable": "Check the ID. If it is right, ask the data owner whether the registry entry has a collection and a "
                        "data_class, and the policy issuer whether a grant covers them.",
    "registry_unusable": "Ask the host to correct the file named by JARVIS_DATASETS_FILE.",
    "register_missing": "Ask the host to set JARVIS_EXPOSURE_FILE and create the register with python -m kit.gate setup.",
    "decision_unreadable": f"Ask the host to correct the files for this item in the folder named by {DECISIONS_ENV}.",
    "policy_required": f"Start it with {authority.POLICY_ENV} and {authority.SIGNERS_ENV} as the host set them. If the policy no longer applies here, "
                       "only the person at this computer can say so. docs/authority.md tells how.",
    "mark_unavailable": f"Ask the host to let Jarvis write {MARK} in the state folder.",
    "export_outside": f"Ask the host to set {EXPORT_ENV} and {EXPORT_DESTINATION_ENV}, and write inside that folder.",
    "monitoring_open": "Run monitor and settle everything it lists under why.",
    "export_unidentified": "Show the result without --output.",
    "store_unavailable": "Ask the host to prepare the decision history with python -m kit.gate setup and name it in the policy.",
    "history_not_accepted": "Ask the host to restore the decision history, or the issuer to sign a policy for the new one.",
    "log_unavailable": "Ask the host to make the decision history writable, then try again.",
    "action_prohibited": "There is no permission to ask for. This feature works only without a policy.",
    "action_unregistered": "Report this: a Jarvis feature has no entry in kit/authority.py.",
    "mode_changed": "Start the operation again.",
    "subject_invalid": "Save the item again under this policy, so that its authors are recorded.",
    "subject_mismatch": "Ask for a new signed decision on the item as it is now.",
    "self_review": "Ask an authorised person who did not write or request this item.",
}
_ISSUER = "Ask the policy issuer for a current policy and a grant that covers this action."
_SIGNER = "Ask an authorised person for a new signed decision."
_CURRENT = ContextVar("jarvis_operation", default=None)
_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])")


class _Session(authority.Session):
    needs_history = True


def configured():
    """Whether a policy applies. An empty value counts: it is a broken policy, not local mode."""
    return authority.POLICY_ENV in os.environ or authority.SIGNERS_ENV in os.environ


def current():
    """The operation this code runs in, or None."""
    return _CURRENT.get()


def governed():
    return current() is not None or configured()


def refusal(code, action, detail=""):
    message = " ".join(filter(None, (f"Denied: {action}.", REASONS.get(code) or authority.REASONS[code], detail)))
    return _explained(Denied(Decision(False, code, message, action, "governed")))


def _explained(denied):
    """Add the reason code and what to do. The text names no person, no dataset and no row."""
    decision = denied.decision
    fix = _FIX.get(decision.code) or (_SIGNER if decision.code.startswith(("decision_", "sign", "authorisation_", "typed_", "already_",
                                                                           "declined", "superseded", "scope_too")) else _ISSUER)
    if "Reason code:" in decision.message:
        return denied
    return Denied(replace(decision, message=f"{decision.message} Reason code: {decision.code}. {fix}"))


# ---------------------------------------------------------------- the mark of a governed folder

def marked(state):
    """Whether a policy governs this folder. One look at one name: what is in the file does not matter, so a damaged mark still counts.

    The folders of one owner and workspace, personal/<key> and research/<key>, are parts of the state folder above them."""
    above, name = os.path.split(os.path.dirname(os.path.abspath(state)))
    return _mark_in(state) or os.path.normcase(name) in ("personal", "research") and _mark_in(above)


def _mark_in(state):
    try:
        os.lstat(os.path.join(state, MARK))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):  # It cannot be said, so the folder stays closed.
        return True
    return True


def unmet(state):
    """What a program without a policy is told about a governed folder, or None."""
    if current() or configured() or not marked(state):
        return None
    return f"{REASONS['policy_required']} {_FIX['policy_required']}"


def require_policy(state, action):
    """Before anything of a folder is read or written by a program that has no policy."""
    if unmet(state):
        raise refusal("policy_required", action)


def _read_mark(path):
    """(since, digest of the policy) or None. Everything else in the file is ignored."""
    try:
        with open(path, "rb") as source:
            value = loads(source.read(4096))
        since, policy = value["since"], value["policy_sha256"]
        return (since, policy) if isinstance(since, str) and re.fullmatch(authority.SHA256, policy) else None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def _leave_mark(state, policy):
    """Say in the folder that a policy governs it. Only an operation that a valid policy allowed gets here, and the policy named this folder's history."""
    path = state / MARK
    found = _read_mark(path)
    if found and found[1] == policy:
        return
    value = {"note": "An access policy governs this folder. See docs/authority.md.", "since": found[0] if found else now(), "policy_sha256": policy}
    temporary = state / f"{MARK}.{uuid.uuid4().hex}.new"  # Its own name, since two programs can arrive here at once. Both would write the same.
    try:
        try:
            with open(temporary, "x", encoding="utf-8", newline="\n") as out:
                out.write(encode(value) + "\n")
                out.flush()
                os.fsync(out.fileno())
            for wait in (0.02, 0.1, 0.3, None):
                try:
                    return os.replace(temporary, path)
                except PermissionError:  # Windows: another program has the file open for a moment.
                    if wait is None:
                        raise
                    time.sleep(wait)
        finally:
            with suppress(OSError):
                os.unlink(temporary)
    except OSError:
        # An older mark protects the folder just as well. It only names an older policy.
        if not _mark_in(state):
            raise refusal("mark_unavailable", "opening the state folder") from None


def remove_mark(state, *, by, reason):
    """End the rule that this folder needs a policy. For the person at the computer: no tool gets here."""
    from . import standing
    if configured() or current():
        raise ValueError("A policy is configured, so Jarvis would mark the folder again. Run this from an environment without it.")
    path = Path(state) / MARK
    if not _mark_in(state):
        raise ValueError("This state folder has no policy mark, so nothing was removed.")
    found = _read_mark(path)
    record = {**standing.person(by, reason), "since": found[0] if found else None, "policy_sha256": found[1] if found else None}
    # The record comes first. If the file then stays, the folder stays closed and the command can be repeated.
    identifier = standing.write(state, lambda db: standing.append(db, "policy_mark_removed", record))
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        said = "The journal says so too."
        try:
            standing.write(state, lambda db: standing.append(db, "policy_mark_kept", {**record, "entry": identifier, "note": "The mark could not be removed, so the folder still needs a policy."}))
        except (OSError, ValueError, sqlite3.Error):
            said = f"The journal still says that it was removed, in entry {identifier}."
        raise ValueError(f"The mark could not be removed, so the folder still needs a policy. {exc.strerror}: {MARK}. {said}") from None
    return {"removed": True, "record_id": identifier, **record}


def entered():
    """Refuse a direct call that no operation covers. Journals, saved ideas and notes are opened only behind this."""
    if current() is None and configured():
        raise refusal("session_missing", "direct call")


# ---------------------------------------------------------------- what the host says

def _host(name):
    return os.environ.get(name) or None


def _request(action):
    workspace, data_class = _host(WORKSPACE_ENV), _host(CLASS_ENV)
    return Request(action, **{field: _host(name) for field, name in IDENTITY.items()},
                   data_classes=(data_class,) if data_class else (), resources=("workspace:" + workspace,) if workspace else (),
                   destination=_outward(action))


def _outward(action):
    entry = authority.REGISTRY.get(action)
    return _host(DESTINATION_ENV) if entry and entry.effect == "egress" else None


@contextmanager
def host_settings():
    """Keep a file that is loaded into the environment from answering for the host. It never names code that would run, with or without a policy."""
    before = {name: os.environ.get(name) for name in HOST_NAMES}
    try:
        yield
    finally:
        for name, value in before.items():
            if not current() and name not in methods.SETTINGS and name not in ("JARVIS_PORTABLE_LATEST", "JARVIS_HISTORY_ANCHOR"):
                continue
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def person(typed):
    """The name to record for a decision: the host's under a policy, otherwise the typed one."""
    operation = current()
    if operation:
        return operation.session.request.principal
    return _host(IDENTITY["principal"]) if configured() else typed


def identity():
    """Who the host says is asking, for a new record. None without a policy, so such records stay as they were."""
    operation = current()
    if operation is None:
        return None
    request = operation.session.request
    return {**{field: getattr(request, field) for field in IDENTITY}, "policy_sha256": operation.session.decision.policy_sha256}


def approval_identity(run=None):
    """What is known about the person behind a recorded approval. Never more than a claim."""
    return "host_supplied" if ((run or {}).get("input") or {}).get("host_identity") else authority.LOCAL


# ---------------------------------------------------------------- what is touched

def _catalog():
    from . import datasets
    try:
        return datasets.registry(datasets.ROOT)
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _labels(identifiers, catalog):
    """(data classes, collections) of datasets, or None when one is unknown or has no labels."""
    entries = [(catalog or {}).get(name) for name in identifiers]
    if any(not entry or not entry.get("collection") or not entry.get("data_class") for entry in entries):
        return None
    return (tuple(sorted({entry["data_class"] for entry in entries})),
            tuple(sorted({"collection:" + entry["collection"] for entry in entries})))


def _connect(state):
    path = Path(state).resolve() / "journal.sqlite3"
    if not path.is_file():
        return None
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    return db


_NAMED = ("$.arguments.dataset_id", "$.arguments.ledger_dataset_id", "$.arguments.marks_dataset_id")


def _touched(state, run_ids):
    """The datasets behind each of these runs that used data. An unreadable record maps to None: nobody can classify it."""
    db = _connect(state) if run_ids else None
    if db is None:
        return {}
    found = {}
    with closing(db):
        rows = db.execute("SELECT id FROM runs WHERE action IN ('study', 'recipe-review') AND id IN (SELECT value FROM json_each(?))",
                          (json.dumps(sorted(run_ids)),)).fetchall()
        for (run_id,) in rows:
            try:
                row = db.execute("SELECT json_extract(input,?,?,?), json_extract(input,'$.input_provenance'), "
                                 "json_extract(output,'$.input_provenance'), json_type(input,'$.rows') FROM runs WHERE id=?", (*_NAMED, run_id)).fetchone()
                names = {name for name in loads(row[0]) if name is not None}
                for text in row[1:3]:
                    names |= {item["dataset_id"] for item in loads(text or "{}").values()}
                # Rows without a dataset came from an old inline study. Nobody can say what they are.
                found[run_id] = tuple(sorted(names)) if names or row[3] is None else None
            except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
                found[run_id] = None
    return found


def closed_ideas():
    """The saved ideas this request may not know of: their protocol names a final holdout that it may not use.

    A dataset that is not registered counts as closed, as everywhere. An idea stays open to a person who is its only author.
    """
    operation = current()
    if operation is None:
        entered()
        return frozenset()
    if operation.closed is None:
        named = {}
        for path in (operation.state / "profiles").glob("*/*.json"):
            try:
                value = loads(path.read_text(encoding="utf-8"))
                protocol = value["research"].get("protocol") or {}
                holdout = (protocol.get("final_holdout") or {}).get("dataset_id")
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            if holdout and (value.get("authors") != [operation.session.request.principal] or value.get("unidentified_author")):
                named.setdefault(path.parent.name, set()).add((str(holdout),))
        allowed = operation.visible("boundary:use_cached_result", set().union(*named.values())) if named else {}
        operation.closed = frozenset(name for name, groups in named.items() if not all(allowed[group] for group in groups))
    return operation.closed


def idea_open(profile_id):
    return profile_id not in closed_ideas()


def distinct_shown(profile):
    """A saved idea without the closed ideas its author declared it distinct from. Only for an answer: the register needs them all."""
    named = profile.get("acknowledged_distinct_from") if isinstance(profile, dict) and current() else None
    return {**profile, "acknowledged_distinct_from": [name for name in named if idea_open(name)]} if named else profile


_IDEA = "CASE WHEN json_valid({0}) THEN json_extract({0}, '{1}') END"
_IDEA_OF = ("SELECT r.id, COALESCE(" + ", ".join(_IDEA.format(*place) for place in (
    ("r.output", "$.profile_id"), ("r.output", "$.brief.profile_id"), ("r.output", "$.approved.profile_id"),
    ("r.input", "$.profile_snapshot.profile_id"), ("o.output", "$.profile_id"))) + ") FROM runs r LEFT JOIN runs o ON o.id=r.parent ")


def _of_closed_ideas(operation, identifiers):
    """Which of these IDs are a closed idea, or a record or declaration that belongs to one."""
    closed = closed_ideas() if identifiers else ()
    if not closed:
        return set()
    found, wanted = set(identifiers) & closed, (json.dumps(sorted(identifiers)),)
    db = _connect(operation.state)
    if db is None:
        return found
    with closing(db):
        rows = db.execute(_IDEA_OF + "WHERE r.id IN (SELECT value FROM json_each(?))", wanted).fetchall()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='attempts'").fetchone():
            rows += db.execute(f"SELECT id, {_IDEA.format('record', '$.idea.profile_id')} FROM attempts "
                               "WHERE id IN (SELECT value FROM json_each(?))", wanted).fetchall()
    return found | {row[0] for row in rows if row[1] in closed}


# ---------------------------------------------------------------- who wrote it

def _run(db, run_id, action=None):
    row = db.execute("SELECT id, action, parent, status, input, output FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None or action and (row["action"], row["status"]) != (action, "ok"):
        raise ValueError("no such record")
    return {**dict(row), "input": loads(row["input"]), "output": loads(row["output"]) if row["output"] else None}


def _authors(db, run_id):
    """Everyone who wrote or requested a record, from the record and those it came from. Empty when one is not identified."""
    found = []
    while run_id:
        run = _run(db, run_id)
        asked = (run["input"].get("host_identity") or {}).get("principal")
        if not asked:
            return ()
        # Approving is deciding, not writing.
        found += [asked] if run["action"] != "approve" else []
        if run["action"] == "framing":
            profile = run["input"].get("profile_snapshot") or {}
            if not profile.get("authors") or profile.get("unidentified_author"):
                return ()
            found += profile["authors"]
        run_id = run["parent"]
    return tuple(dict.fromkeys(found))


def authors(state, run_id):
    db = _connect(state)
    if db is None:
        return ()
    with closing(db):
        try:
            return _authors(db, run_id)
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
            return ()


def require_authors(state, run_id, action):
    """Under a policy, refuse to approve or order from a record that does not say who wrote it."""
    if current() and not authors(state, run_id):
        raise current().ended(refusal("subject_invalid", action))


def written(value, current_profile=None):
    """Name the author in a new profile or revision. Without a policy a profile gets no such field."""
    before, who = current_profile or {}, person(None)
    if who is None:
        # An edit nobody is named for, on a profile that names its authors, must not pass as theirs.
        return {**value, "unidentified_author": True} if "authors" in before else value
    known = [*before.get("authors", ()), who]
    return {**value, "authors": list(dict.fromkeys(known)),
            **({"unidentified_author": True} if before and "authors" not in before else {})}


# ---------------------------------------------------------------- what a person signs

def _inputs(db, catalog, names, role):
    """The data contract: each dataset as registered and labelled now, with its recorded split."""
    from . import datasets
    contract = {}
    for kind, name in names.items():
        entry = catalog[name]
        contract[kind] = {"registered": datasets.metadata(name, entry), "collection": entry["collection"], "data_class": entry["data_class"]}
        if role != "confirmation":  # The rows of one are pinned by the hash of the registered file. It gets its record when it is used.
            record = loads(db.execute("SELECT record FROM dataset_splits WHERE dataset_id=?", (name,)).fetchone()[0])
            contract[kind].update(split=record["rule"], partition=record["partitions"][role])
    return contract


def _study_subject(state, wanted):
    """The exact study a person signs for: brief, method, data and limits. None when it cannot be identified."""
    order_id, names, role = wanted
    db = _connect(state)
    if db is None:
        return None
    with closing(db):
        try:
            order = _run(db, order_id, "order")
            brief = order["output"]["approved"]
            value = {"kind": "study", "order_run_id": order_id, "brief_sha256": order["output"]["brief_sha256"],
                     "method": order["output"].get("analysis_method") or order["output"]["recipe"], "partition": role,
                     "inputs": _inputs(db, _catalog(), names, role),
                     "limits": {"executions": 1, "round_trip_cost": brief.get("round_trip_cost"),
                                "validation_criteria": brief.get("validation_criteria")}}
            if role == "holdout":
                # The frozen training run supplies the fitted parameters.
                value["frozen"] = {kind: loads(db.execute("SELECT receipt FROM dataset_freezes WHERE dataset_id=?", (name,)
                                                               ).fetchone()[0]) for kind, name in names.items()}
            elif role == "confirmation":
                receipts = [loads(row[0]) for row in db.execute("SELECT receipt FROM dataset_freezes ORDER BY dataset_id")]
                value["frozen"] = next(receipt for receipt in receipts if receipt.get("order_id") == order_id)
            return Subject("study", digest(value), _authors(db, order_id))
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, StopIteration):
            return None


def _freeze_subject(state, run_id):
    db = _connect(state)
    if db is None:
        return None
    with closing(db):
        try:
            run = _run(db, run_id, "study")
            names = {kind: item["dataset_id"] for kind, item in run["output"]["input_provenance"].items()}
            return Subject("freeze", digest({"kind": "freeze", "training_run_id": run_id, "order_run_id": run["parent"],
                                             "training_output_sha256": digest(run["output"]),
                                             "inputs": _inputs(db, _catalog(), names, "holdout")}), _authors(db, run_id))
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
            return None


def _export_subject(state, what, run_id):
    db = _connect(state)
    if db is None or not run_id:
        return None
    with closing(db):
        try:
            run = _run(db, run_id)
            return Subject("export", digest({"kind": "export", "what": what, "run_id": run_id,
                                             "record_sha256": digest([run["input"], run["output"]])}), _authors(db, run_id))
        except (sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
            return None


def _files(authorisation, subject):
    folder, prefix = _host(DECISIONS_ENV), f"{authorisation}-{subject.sha256}"
    if folder is None:
        return ()
    if not os.path.isabs(folder):
        raise OSError("relative")
    with os.scandir(folder) as entries:
        return tuple(sorted(entry.path for entry in entries if entry.name.startswith(prefix) and entry.name.endswith(".json")))


def _evidence(operation, authorisation, subject, action):
    """The newest signed decision about exactly this item, or None. A refusal is recorded, so it counts from now on.

    A file that cannot be read or verified is refused outright: it may be the refusal somebody signed.
    """
    try:
        found = []
        for path in _files(authorisation, subject):
            document = authority._read_plain(path, authority.MAX_DECISION, "decision_malformed")
            signature = authority._read_plain(path + ".sig", authority.MAX_SIGNATURE, "signature_missing")
            value = authority._parse_decision(document)
            found.append(((value["issued"], value["decision"] == "decline"), SignedDecision(document, signature)))
    except authority._Refused as problem:
        raise refusal("signature_missing" if problem.code == "signature_missing" else "decision_unreadable", action) from None
    except (OSError, ValueError, TypeError):
        raise refusal("decision_unreadable", action) from None
    skipped = None
    for _, evidence in sorted(found, key=lambda item: item[0], reverse=True):
        try:
            authority.record_decision(authorisation, subject, evidence, operation.db)
            return evidence
        except Denied as problem:
            # An expired one still replaced those before it. One by an author was never a decision.
            if problem.decision.code != "self_review":
                raise refusal(problem.decision.code, action) from None
            skipped = skipped or refusal("self_review", action)
    if skipped:
        raise skipped
    return None


# ---------------------------------------------------------------- one operation

class Operation:
    """One tool call, command or page request, with the one session that covers it."""

    def __init__(self, state, action, study=None):
        self.state, self.refused, self.seen, self.closed = Path(state).resolve(), None, {}, None
        self.db = self.session = self.study = self.subject = None
        request, evidence = _request(action), None
        path = self.state / HISTORY
        try:
            self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=15)
            self.db.execute("SELECT 1 FROM sqlite_master").fetchone()
        except (sqlite3.Error, OSError):
            self.close()
            # Say first whether the policy works and covers this person at all.
            decision = authority.decide(request)
            raise (refusal("store_unavailable", action) if decision or decision.code == "authorisation_required"
                   else _explained(Denied(decision))) from None
        try:
            if study is not None:
                self.study, problem = _wanted(study), None
                labels = _labels(self.study[1].values(), _catalog())
                full = replace(request, data_classes=tuple(dict.fromkeys((*request.data_classes, *labels[0]))),
                               resources=(*request.resources, *labels[1])) if labels else request
                self.subject = _study_subject(self.state, self.study) if labels else None
                try:
                    evidence = _evidence(self, "run_study", self.subject, action) if self.subject else None
                except Denied as exc:
                    problem = exc
                if labels is None or problem or evidence is None:
                    # Permission is answered first, so nobody learns about a decision or a dataset they may not use.
                    self._permission(request, None)
                    self._permission(full, refusal("data_unavailable", action))
                    if labels is None:
                        raise refusal("data_unavailable", action)
                    if problem:
                        raise problem
                    raise self._unsigned("run_study", self.subject, action)
                if self.study[2] in ("holdout", "confirmation"):
                    # Asked before the run approval is spent, because a missing one would waste it.
                    _register(action)
                    if _evidence(self, "expose_holdout", self.subject, action) is None:
                        self._permission(replace(full, action="boundary:release_holdout_rows", destination=None), None)
                        raise self._unsigned("expose_holdout", self.subject, "boundary:release_holdout_rows")
                try:
                    self.session = _Session(full, self.db, subject=self.subject, evidence=evidence)
                except Denied:
                    self._permission(request, None)
                    self._permission(full, refusal("data_unavailable", action))
                    raise
                self._watch("run_study", self.subject)
            else:
                self.session = _Session(request, self.db)
            _leave_mark(self.state, self.session.decision.policy_sha256)
        except Denied as exc:
            self.close()
            raise _explained(exc) from None
        except BaseException:
            self.close()
            raise

    def _permission(self, request, instead):
        """Raise when permission, apart from any signature, is missing. `instead` hides which part of the data was refused."""
        decision = authority.decide(request, self.db)
        if not decision and decision.code != "authorisation_required":
            raise instead or Denied(decision)

    @staticmethod
    def _unsigned(authorisation, subject, action):
        if subject is None:
            return refusal("authorisation_required", action, "The item to sign for could not be identified. Check the IDs and "
                           "that every dataset has a recorded split.")
        if not subject.authors:
            return refusal("subject_invalid", action)
        return refusal("authorisation_required", action, f"To sign for it: action {authorisation}, subject_kind {subject.kind}, "
                       f"subject_sha256 {subject.sha256}. The host saves the decision and its .sig file as "
                       f"{authorisation}-{subject.sha256}-NAME.json in the folder named by {DECISIONS_ENV}.")

    def close(self):
        if self.db is not None:
            self.db.close()

    def ended(self, denied):
        """Remember a refusal, so that code which catches it cannot go on to answer."""
        self.refused = self.refused or denied
        return denied

    def _watch(self, authorisation, subject):
        self.seen[authorisation, subject.kind, subject.sha256] = (authorisation, subject, _files(authorisation, subject))

    def _later_decisions(self, action):
        """Record a refusal that arrived after an approval was used. The session then finds it."""
        for key, (authorisation, subject, before) in list(self.seen.items()):
            try:
                now = _files(authorisation, subject)
            except OSError:
                raise refusal("decision_unreadable", action) from None
            if now != before:
                try:
                    _evidence(self, authorisation, subject, action)
                except Denied as exc:
                    if exc.decision.code != "self_review":
                        raise
                self.seen[key] = authorisation, subject, now

    def _step(self, action, labels=((), ()), destination=None, subject=None, evidence=None):
        if self.refused:
            raise self.refused
        self._later_decisions(action)
        if action == "boundary:rely_on_result":
            from . import monitoring
            try:
                monitoring.require_within(self.state)
            except (OSError, ValueError, sqlite3.Error) as problem:
                raise refusal("monitoring_open", action, str(problem)) from None
        return self.session.recheck(action, destination=destination or _outward(action), subject=subject, evidence=evidence,
                                    data_classes=labels[0], resources=labels[1])

    def check(self, action, **options):
        """Ask for one required step. A refusal ends the operation."""
        try:
            return self._step(action, **options)
        except Denied as exc:
            raise self.ended(_explained(exc)) from None

    def may(self, action, labels=((), ())):
        """Ask for one optional step. A refusal leaves that part out and the operation goes on."""
        try:
            return bool(self._step(action, labels))
        except Denied:
            return False

    def data(self, action, identifiers):
        """Ask for a step that touches these datasets. Unknown, unlabelled and refused data give the same answer."""
        catalog = _catalog()
        if catalog is None:
            raise self.ended(refusal("registry_unusable", action))
        labels = _labels(identifiers, catalog)
        if labels is None or not self.may(action, labels):
            self.check(action)  # When the step itself is refused, that is the reason to give.
            raise self.ended(refusal("data_unavailable", action))

    def visible(self, action, groups):
        """Which of these dataset groups the step may touch: {group: bool}. None stands for data nobody can classify."""
        catalog, answer = _catalog(), {}
        self.check(action)
        if catalog is None:
            raise self.ended(refusal("registry_unusable", action))
        for group in sorted(set(groups) - {None}):
            labels = _labels(group, catalog)
            held = labels and set(labels[0]) <= set(self.session.request.data_classes) and set(labels[1]) <= set(self.session.request.resources)
            answer[group] = bool(labels) and (held or self.may(action, labels))
        return {**answer, None: False}

    def signed(self, action, authorisation, subject):
        """Ask for a step that needs its own signed decision about this item."""
        try:
            evidence = _evidence(self, authorisation, subject, action) if subject and subject.authors else None
        except Denied as exc:
            try:
                self.session.recheck(action, destination=_outward(action))  # Permission is answered first.
            except Denied as first:
                exc = exc if first.decision.code == "authorisation_required" else _explained(first)
            raise self.ended(exc) from None
        destination = _host(EXPORT_DESTINATION_ENV) if authorisation == "publish_result" else None
        try:
            self._step(action, destination=destination, subject=subject, evidence=evidence)
        except Denied as exc:
            missing = exc.decision.code == "authorisation_required"
            raise self.ended(self._unsigned(authorisation, subject, action) if missing else _explained(exc)) from None
        self._watch(authorisation, subject)

    def returned(self, text):
        """The last question before an answer leaves: may this destination have it, with all the data it mentions?"""
        if self.refused:
            raise self.refused
        self.closed = None  # Ask again. The policy may have changed since.
        named = set(_ID.findall(text))
        if _of_closed_ideas(self, named):
            raise self.ended(refusal("data_unavailable", "boundary:return_result"))
        names = _touched(self.state, named)
        if names:
            if None in names.values():
                raise self.ended(refusal("data_unavailable", "boundary:return_result"))
            self.data("boundary:use_cached_result", sorted(set().union(*names.values())))
        self.check("boundary:return_result")


def _wanted(values):
    """(order, datasets, partition) of a study request, or nothing to sign for when it brings rows of its own."""
    names = {"observations": values.get("dataset_id"), "ledger": values.get("ledger_dataset_id"), "marks": values.get("marks_dataset_id")}
    if names["observations"] is None or any(values.get(field) is not None for field in ("data", "rows", "ledger", "marks")):
        names = {"observations": ""}  # Rows from outside the registry have no owner and no class. This name matches nothing.
    return (values.get("order_id") or values.get("parent"), {kind: name for kind, name in names.items() if name is not None},
            values.get("partition") or "training")


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return json.dumps(value, default=lambda item: item.model_dump(mode="json") if hasattr(item, "model_dump") else str(item))


def run(state, action, call, *, study=None, text=_text):
    """Run one entry point. Without a policy this is a plain call. Inside another operation it is one more step of it."""
    operation = current()
    if operation is None and not configured():
        require_policy(state, action)
        return call()
    if operation:
        same_state(state)
        operation.check(action)
        return call()
    operation = Operation(state, action, study)
    token = _CURRENT.set(operation)
    try:
        try:
            result = call()
        except Exception as exc:
            # An error message is an answer too.
            operation.returned(str(exc))
            raise
        operation.returned(text(result))
        return result
    finally:
        _CURRENT.reset(token)
        operation.close()


def command(state, action, call, *, study=None):
    """Run one command line. Under a policy its output is held back until the last question is answered."""
    if not governed():
        try:
            if action != "cli:remove-policy-mark":  # The one command that is meant for a folder with a mark.
                require_policy(state, action)
        except Denied as exc:
            print(exc, file=sys.stderr)
            return 1
        return call()
    out, err = io.StringIO(), io.StringIO()

    def held():
        with redirect_stdout(out), redirect_stderr(err):
            try:
                return call()
            except SystemExit as exc:
                return exc.code

    try:
        code = run(state, action, held, study=study, text=lambda _: out.getvalue() + err.getvalue())
    except Denied as exc:
        print(exc, file=sys.stderr)
        return 1
    sys.stdout.write(out.getvalue())
    sys.stderr.write(err.getvalue())
    if code and action in FILTERED:
        print(COVERAGE, file=sys.stderr)
    return code


# ---------------------------------------------------------------- the points inside the product

def same_state(state):
    if Path(state).resolve() != current().state:
        raise current().ended(refusal("wrong_workspace", "engine"))


def engine(session, state, action, options):
    """The engine's own question. It takes the operation as an argument, so a call from elsewhere cannot borrow one."""
    operation, name = current(), "engine:" + action
    if operation is None and not configured():
        require_policy(state, name)
        return
    if operation is None or session is not operation:
        problem = refusal("session_missing", name)
        raise operation.ended(problem) if operation else problem
    same_state(state)
    if _catalog() is None:
        # The registry's own error names the entry that is wrong, which may be one this request may not know.
        raise operation.ended(refusal("registry_unusable", name))
    if action != "study":
        operation.check(name)
        return
    wanted = _wanted(options)
    if operation.study is not None and (wanted != operation.study or _study_subject(state, wanted) != operation.subject):
        raise operation.ended(refusal("subject_mismatch", name))
    operation.check(name)


def same_study():
    """After the inputs were read: they are still the ones a person signed for."""
    operation = current()
    if operation and _study_subject(operation.state, operation.study) != operation.subject:
        raise operation.ended(refusal("subject_mismatch", "boundary:read_rows"))


def rows(*identifiers):
    """Before rows of these datasets leave the code that read them."""
    entered()
    if current():
        current().data("boundary:read_rows", identifiers)


def _register(action):
    path = os.environ.get("JARVIS_EXPOSURE_FILE", "").strip()
    # A missing file would be created empty, and an empty register calls everything new.
    if not path or not os.path.isabs(path) or not os.path.isfile(path):
        problem = refusal("register_missing", action)
        raise current().ended(problem) if current() else problem


def require_freeze_register():
    """Check the selected register without requesting rows or spending a decision."""
    if current():
        _register("boundary:release_holdout_rows")


def release_holdout():
    """Before a holdout study gets rows, and before its look goes on record."""
    operation, action = current(), "boundary:release_holdout_rows"
    if operation:
        _register(action)
        operation.signed(action, "expose_holdout", operation.subject)


def release_freeze(run_id):
    """Before a freeze opens a holdout."""
    entered()
    operation, action = current(), "boundary:release_holdout_rows"
    if operation:
        names = _touched(operation.state, {run_id}).get(run_id)
        if not names:
            raise operation.ended(refusal("data_unavailable", action))
        operation.data("boundary:read_rows", names)
        _register(action)
        operation.signed(action, "expose_holdout", _freeze_subject(operation.state, run_id))


def cached():
    """Before a result is reused."""
    entered()
    if current():
        current().check("boundary:use_cached_result")


def record(run_id):
    """Before one saved record is shown or changed. A record that is absent and one that is refused look the same."""
    entered()
    operation, action = current(), "boundary:use_cached_result"
    if operation is None:
        return
    db = _connect(operation.state)
    if db is None:
        raise operation.ended(refusal("data_unavailable", action))
    with closing(db):
        known = db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone()
    names = _touched(operation.state, {run_id}).get(run_id, ())
    if not known or names is None or _of_closed_ideas(operation, {run_id}):
        raise operation.ended(refusal("data_unavailable", action))
    operation.data(action, names) if names else operation.check(action)


def readable(items, run_ids, *, studies=False):
    """Keep the items whose saved runs may be used now. `run_ids` gives the runs an item comes from or mentions.

    With `studies`, every one of them must be a study whose data is known.
    """
    entered()
    operation, items = current(), list(items)
    if operation is None:
        return items
    named = [set(run_ids(item)) for item in items]
    touched = _touched(operation.state, set().union(*named))
    allowed = operation.visible("boundary:use_cached_result", touched.values())
    closed = _of_closed_ideas(operation, set().union(*named))
    return [item for item, ids in zip(items, named)
            if not ids & closed and all(allowed[touched.get(run)] for run in ids if studies or run in touched)]


def closed_attempts(entries):
    """Which entries of the register this request may not know of.

    Each is (ID, datasets on record, idea). An entry that nobody can classify has None for its datasets.
    """
    operation, entries = current(), list(entries)
    if operation is None:
        entered()
        return set()
    names = {entry[0] for entry in entries}
    touched, ideas = _touched(operation.state, names), closed_ideas()
    groups = {name: touched.get(name, None if data is None else tuple(sorted(data))) for name, data, _ in entries}
    allowed = operation.visible("boundary:use_cached_result", groups.values())
    return _of_closed_ideas(operation, names) | {name for name, _, idea in entries if idea in ideas or not allowed[groups[name]]}


def attempt(identifier):
    """Before an attempt gets a link or a note. One that is absent and one that is closed look the same."""
    entered()
    operation = current()
    if operation is None:
        return
    db, row = _connect(operation.state), None
    if db is not None:
        with closing(db), suppress(sqlite3.Error):
            row = db.execute("SELECT json_extract(record, '$.datasets'), json_extract(record, '$.idea.profile_id'), source FROM attempts WHERE id=?",
                             (identifier,)).fetchone()
    if row is None or closed_attempts([(identifier, loads(row[0] or ("[]" if row[2] == "declared" else "null")), row[1])]):
        raise operation.ended(refusal("data_unavailable", "boundary:use_cached_result"))


def known(identifier):
    """Before an answer about one study or declaration. An older study has a record in the journal and none in the register."""
    entered()
    if current():
        db = _connect(current().state)
        with closing(db) if db else suppress():
            old = db is not None and db.execute("SELECT 1 FROM runs WHERE id=? AND action='study'", (identifier,)).fetchone()
        record(identifier) if old else attempt(identifier)


def limited(plain, words):
    """A sentence that denies something, or what may be said of it under a policy. It does not depend on what is hidden."""
    return words if governed() else plain


def covered(result):
    """The same answer with the coverage sentence. Without a policy it is unchanged."""
    return {**result, "coverage_note": COVERAGE} if current() else result


def mentioned(value):
    """Every run a stored document could be about."""
    return _ID.findall(encode(value))


def stored(value):
    """Before a saved document is used again, such as a reflection."""
    if value is not None and governed() and not readable([value], mentioned):
        raise current().ended(refusal("data_unavailable", "boundary:use_cached_result"))
    return value


def datasets_shown(catalog):
    """The registry entries that may be listed. The others are left out without a word."""
    operation = current()
    if operation is None:
        entered()
        return catalog
    allowed = operation.visible("boundary:read_rows", [(name,) for name in catalog])
    return {name: entry for name, entry in catalog.items() if allowed[name,]}


def about_other(identifier, message):
    """A message that speaks of another dataset, when this request may know of it. Otherwise one that does not."""
    operation = current()
    if operation is None or operation.visible("boundary:read_rows", [(identifier,)])[identifier,]:
        return message
    return "This step is not available for this dataset. Ask the data owner which split and which partition apply to it."


def replay_allowed():
    """Whether recall may run archived code. Its own action, so a grant to recall does not include it."""
    entered()
    return current() is None or current().may("boundary:run_archived_code")


def provider(url):
    """Before a model provider is chosen, and before each call. The policy names the exact host and port."""
    entered()
    if current():
        parts = urlsplit(url)
        port = parts.port or {"https": 443, "http": 80}.get(parts.scheme)
        current().check("boundary:call_model_provider", destination=f"{(parts.hostname or '').lower()}:{port}")


def unavailable(action):
    """A feature that no policy can permit."""
    if current():
        current().check(action)
    elif configured():
        raise _explained(Denied(authority.decide(Request(action))))


def export(path, what, run_id):
    """Before a result is written to a file. The host names the folder and what the policy calls it."""
    entered()
    operation, action = current(), "boundary:export"
    if operation is None:
        return
    folder, target = _host(EXPORT_ENV), Path(path).resolve()
    if (folder is None or _host(EXPORT_DESTINATION_ENV) is None or not os.path.isabs(folder)
            or not target.is_relative_to(Path(folder).resolve())):
        raise operation.ended(refusal("export_outside", action))
    if not run_id:
        raise operation.ended(refusal("export_unidentified", action))
    record(run_id)
    operation.signed(action, "publish_result", _export_subject(operation.state, what, run_id))


# ---------------------------------------------------------------- for the host, before a policy exists

def setup(state):
    """Prepare a state folder for a policy. Returns the identity to put in it as history_id."""
    state = Path(state)
    if marked(state):
        raise ValueError("An access policy already governs this folder, so nothing was prepared. The identity of its history stands in that policy as history_id. "
                         "To end the old policy first, use run.py remove-policy-mark. See docs/authority.md.")
    state.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(state / HISTORY, timeout=15)) as db:
        authority.setup(db)
        history = authority.history_identity(db)
    if os.environ.get("JARVIS_EXPOSURE_FILE", "").strip():
        from . import exposure
        folder = SimpleNamespace(db=None)
        with exposure._register(folder):
            pass
    return history


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m kit.gate", description="Host setup for access policies. See docs/authority.md.")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("setup", help="Create the decision history, and the exposure register if JARVIS_EXPOSURE_FILE is set")
    prepare.add_argument("--state", type=Path, required=True)
    commands.add_parser("describe", help="Say which mode is active and what is off")
    args = parser.parse_args(argv)
    if args.command == "describe":
        print(json.dumps(authority.describe(), indent=2))
        return 0
    if configured():
        parser.exit(1, "A policy is configured. Prepare the state folder before that, from an environment without it.\n")
    try:
        print(json.dumps({"history_id": setup(args.state)}, indent=2))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

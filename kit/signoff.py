"""A decision only a person can record, on a page that shows what they are vouching for.

Two functions are the interface for chat tools::

    request(state, kind, subject_id, *, choices=None)   # freeze: no choices asks about the freeze on record
        -> {"request_id": str, "sha256": str, "url": str | None, "shows": [{"part": str, "count": int}],
            "browser": "opened" | "not_opened"}
    status(state, request_id)
        -> {"request_id", "kind", "subject_id", "decision": None | "approved" | "declined",
            "channel": None | "review_page", "by": None | "person", "current": bool, "url": str | None}

and three are for the claim-receipt core::

    decision_standing(state, kind, subject_id, *, notes=None) -> standing   # who a decision rests on
    decisions(state, kind, subject_id, *, notes=None) -> [decision, ...]      # the raw records, oldest first
    record_chat(state, kind, subject_id, *, sha256=None, decision="approved") -> decision

A decision is ``{"request_id": str | None, "kind", "subject_id", "sha256": str | None,
"decision": "approved" | "declined", "channel": "review_page" | "chat", "by": "person" |
"assistant", "at": str, "basis": str | None, "answers": {flag_id: str}}``; ``decisions`` adds
``"current"``: for a review-page decision, whether it still covers what is there now (``None``
for chat).

A decision on a dataset or a source is about a file and the name it was proposed under (the
dataset id, the source's locator), not about one proposal: ``decisions`` and
``decision_standing`` read the decisions on every proposal of the same bytes under the same
name. Proposing a file again does not give it a clean record, so a person's decline cannot
be left behind by a new proposal, and a person's approval is found whichever proposal a claim
came through. A decision about other bytes or another name is another subject.

For a dataset or source, ``basis`` is the proposal hash the person approved, and the
decision stays current while the proposal is unchanged: the approval binds to those bytes, so
re-saving or moving the original file does not undo it. For a freeze or a claim, current means
what Jarvis would show now has exactly the hash the person was shown.

How decisions combine is decided here and only here, by ``decision_standing``::

    {"kind": str, "subject_id": str,
     "rests_on": "person" | "assistant" | None,    # whose approval the subject stands on now
     "channel": "review_page" | "chat" | None, "at": str | None, "request_id": str | None,
     "person": None | {"decision": "approved" | "declined", "at": str, "request_id": str,
                       "subject_id": str,          # the proposal (or subject) the person decided on
                       "current": bool, "answers": {flag_id: str}},   # the person's latest decision
     "declined_at": str | None,                    # set when the person's latest decision is a decline
     "first_holdout_read_at": str | None,          # freeze only: the first read of the part kept aside
     "person_after_holdout_read": bool | None}     # freeze only: the person decided after that read

Rules:
  1. A chat record never overrides or hides a person's decision: chat records are consulted
     only when the person's latest decision does not carry the subject.
  2. A person's later decision replaces their earlier one (``person`` is the latest).
  3. A person's decline is always reported (``declined_at``) and never reads as an approval:
     ``rests_on`` is then the assistant's chat approval if there is one, else None.
  4. A person's approval rests the subject on the person only while it is current.
  5. Freeze: the first holdout read time is ``exploration.first_read_at``. A person's
     approval made after that read is reported (``person_after_holdout_read``) and does not
     rest the freeze on the person: the choices were final before the read only on the word of
     whoever froze them then (the assistant in chat, or nobody this module knows of).
  6. ``rests_on`` None with ``person`` None means this module knows of no decision: the caller
     may use the approval record's own channel (``command_line`` from ``run.py``). With a
     person decision on record and ``rests_on`` None, nobody's approval carries the subject now.

Kinds and subjects: ``dataset`` (a dataset proposal id), ``source`` (a source proposal id),
``freeze`` (a dataset id, with ``choices``: the choices to make final) and ``claim`` (a
computed claim id whose grade is recalculated). What each kind shows, and what ``sha256``
covers, is built by ``_material``; the hash is ``store.digest`` of exactly that dict, and the
page renders exactly that dict. If it changes after the request (the file, the proposal, the
claim, a new second-calculation attempt, the split), the request is stale and a decision is
refused (``stale_request``).

Dataset sample rows: the first 3 and last 3 rows plus 14 rows drawn with ``secrets`` when the
request is made, so neither the assistant nor the order of the file picks them. The draw is
stored with the request (it is part of what was shown) and the whole file is one link away.

Who can record what. ``channel`` and ``by`` are set here from the surface, never by a caller:
``review_page``/``person`` only by ``_decide_from_page``, which the page calls after checking the
form secret; ``chat``/``assistant`` by ``record_chat``. No chat tool returns the secret, and it
is never written to disk: it lives in this process's memory, one per state folder, made when
the page server starts. After a restart the server starts again on the next ``request`` or
``status`` with a new secret and port; an old tab is refused (``bad_token``) and the person
reopens the link. The form is also refused unless its Host is the loopback address and port,
its Origin is that same address, and a ``Sec-Fetch-Site`` header, when sent, is same-origin,
so a page on another site cannot post to it. GET never records anything.

What this does not stop, and the page says the first of these to the person:
  * any program on the same computer (an assistant that can run commands, a script, another
    user) can fetch the page, read the form secret from it (it must be in the form for the
    person's browser), and post the form with the right Origin; an assistant that drives a
    browser can click Approve itself;
  * code inside the Jarvis process can call the page handler's decision function. It takes the
    live HTTP request handler of this state's page server, so it is not called by accident, but
    that is not a security boundary;
  * a row can be inserted into the journal by hand (the triggers stop only UPDATE and DELETE).
This channel proves a decision came through the page, not that a person read it.

Warnings a person must answer: every flag Jarvis raised on a dataset or source, even when the
assistant already answered it in chat (its answers are shown, marked as the assistant's), and,
for a saved source holding any style sheet, style attribute or script, ``display_unknown``:
Jarvis cannot tell which of the text a browser would show, so the person compares with the page
as their browser shows it. Their answers are recorded with the decision. Every saved web page
(``signoff_page.is_markup``) is also shown with the sentence that no number can be quoted from
it: Jarvis does not read a page the way a browser shows it, so ``receipts.record_sourced``
quotes numbers from plain-text copies only.

Reason codes (``kit.refusals.Refused``): unknown_kind, unknown_request, invalid_choices,
not_computed, not_recalculated, material_missing, stale_request, already_decided,
bad_token, invalid_decision, signing_needs_review_page; reasons from the approval functions
(hash_mismatch, unacknowledged_flag, dataset_exists, already_frozen, ...) pass through.
"""
from hashlib import sha256 as _sha256
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import uuid
import webbrowser

from . import dataset_proposals, datasets, exploration, receipts, recompute, source_approvals
from .refusals import Refused
from .store import Journal, digest, encode, now


KINDS = ("dataset", "source", "freeze", "claim")
DECISIONS = ("approved", "declined")
SIGNABLE = ("recalculated", "signed")
SAMPLE_EDGE = 3
SAMPLE_RANDOM = 14
PAGE_LABEL = "review page"  # the reviewer label the page passes to approval functions
PAGE = object()  # the channel the page passes to approval functions; receipts.who stores review_page for it
DISPLAY_UNKNOWN = "display_unknown"  # flag id of the page's own warning for a styled or scripted source

_TABLES = """
CREATE TABLE IF NOT EXISTS signoff_requests (request_id TEXT PRIMARY KEY, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signoff_decisions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, request_id TEXT UNIQUE,
    kind TEXT NOT NULL, subject_id TEXT NOT NULL, record TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS signoff_requests_no_update BEFORE UPDATE ON signoff_requests
    BEGIN SELECT RAISE(ABORT, 'sign-off requests are append-only'); END;
CREATE TRIGGER IF NOT EXISTS signoff_requests_no_delete BEFORE DELETE ON signoff_requests
    BEGIN SELECT RAISE(ABORT, 'sign-off requests are append-only'); END;
CREATE TRIGGER IF NOT EXISTS signoff_decisions_no_update BEFORE UPDATE ON signoff_decisions
    BEGIN SELECT RAISE(ABORT, 'sign-off decisions are append-only'); END;
CREATE TRIGGER IF NOT EXISTS signoff_decisions_no_delete BEFORE DELETE ON signoff_decisions
    BEGIN SELECT RAISE(ABORT, 'sign-off decisions are append-only'); END;
"""
_servers = {}  # resolved state folder -> {"server", "secret", "url"}; process memory only
_lock = threading.RLock()


# ---------------------------------------------------------------- storage

def _write(state, sql, params):
    db = Journal(state)
    try:
        db.db.executescript(_TABLES)
        with db.db:
            db.db.execute(sql, params)
    finally:
        db.db.close()


def _rows(state, sql, params=()):
    if not (Path(state) / "journal.sqlite3").exists():
        return []
    db = Journal.reader(state)
    try:
        return [json.loads(row["record"]) for row in db.db.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        db.db.close()


def _request_record(state, request_id):
    found = (_rows(state, "SELECT record FROM signoff_requests WHERE request_id=?", (request_id,))
             if isinstance(request_id, str) else [])
    if not found:
        raise Refused("unknown_request", "Unknown sign-off request.", subject=str(request_id))
    return found[0]


def _decision_for(state, request_id):
    found = _rows(state, "SELECT record FROM signoff_decisions WHERE request_id=?", (request_id,))
    return found[0] if found else None


def _append_decision(state, record):
    try:
        _write(state, "INSERT INTO signoff_decisions(request_id, kind, subject_id, record) VALUES (?, ?, ?, ?)",
               (record["request_id"], record["kind"], record["subject_id"], encode(record)))
    except sqlite3.IntegrityError:
        raise Refused("already_decided", "This request already has a decision.",
                      subject=record["request_id"]) from None
    return record


# ---------------------------------------------------------------- what a person is shown

def _grade_and_notes(state, claim_id, notes):
    standing = getattr(receipts, "standing", None)
    if notes is not None:
        return None, list(notes)
    if standing is not None:
        found = standing(state, claim_id)
        return found["grade"], found.get("notes", [])
    return receipts.grade(state, claim_id), []


def _program(state, sha256, path=None):
    candidates = [Path(path)] if path else []
    candidates.append(Path(state) / "claims" / "programs" / (sha256 + ".py"))
    for candidate in candidates:
        try:
            data = candidate.read_bytes()
        except OSError:
            continue
        if _sha256(data).hexdigest() == sha256:
            return data.decode("utf-8", "replace")
    raise Refused("material_missing", "A calculation's stored text is missing or changed.", subject=sha256)


def _dataset_material(state, proposal_id, sample):
    proposal = dataset_proposals.get_proposal(state, proposal_id)
    try:
        content = dataset_proposals._snapshot_file(state, proposal_id).read_bytes()
    except OSError:
        raise Refused("material_missing", "The stored copy of the data file is missing.", subject=proposal_id) from None
    if _sha256(content).hexdigest() != proposal["sha256"]:
        raise Refused("stale_request", "The stored copy of the data file changed.", subject=proposal_id)
    columns, rows = datasets.read_csv(content, proposal["dataset_id"])
    if sample is None:
        edges = set(range(min(SAMPLE_EDGE, len(rows)))) | set(range(max(0, len(rows) - SAMPLE_EDGE), len(rows)))
        rest = [index for index in range(len(rows)) if index not in edges]
        drawn = secrets.SystemRandom().sample(rest, min(SAMPLE_RANDOM, len(rest)))
        sample = sorted(edges | set(drawn))
    summary = []
    for column in columns:
        filled = [cell for cell in (row[column].strip() for row in rows) if cell]
        try:
            numeric = bool(filled) and all(float(cell) == float(cell) for cell in filled)
        except ValueError:
            numeric = False
        summary.append({"column": column, "blank": len(rows) - len(filled), "distinct": len(set(filled)),
                        "smallest": min(filled, key=float) if numeric else None,
                        "largest": max(filled, key=float) if numeric else None})
    material = {
        "kind": "dataset", "subject_id": proposal_id,
        "assistant_says": {key: proposal[key] for key in ("dataset_id", "kind", "source", "version", "proposed_by")},
        "file": {"sha256": proposal["sha256"], "byte_count": len(content), "row_count": len(rows),
                 "columns": list(columns), "proposal_sha256": proposal["proposal_sha256"]},
        "flags": proposal["flags"], "declared": proposal["declared"], "notes": proposal["notes"],
        "assistant_answers": _chat_answers(dataset_proposals.approval(state, proposal["dataset_id"]), proposal_id),
        "columns": summary,
        "sample_rows": [{"row": index + 1, "cells": [rows[index][column] for column in columns]}
                        for index in sample if index < len(rows)],
    }
    return material, {"sample": sample}


def _source_material(state, proposal_id):
    from .signoff_page import is_markup, reveal
    proposal = source_approvals.get_proposal(state, proposal_id)
    try:
        data = Path(proposal["path"]).read_bytes()
    except OSError:
        raise Refused("material_missing", "The saved copy is no longer where it was proposed.",
                      subject=proposal_id) from None
    if _sha256(data).hexdigest() != proposal["sha256"]:
        raise Refused("stale_request", "The saved copy changed after it was proposed.", subject=proposal_id)
    text = data.decode("utf-8")
    shown = reveal(text)
    flags = list(proposal["flags"])
    if _STYLED.search(text):
        flags.append({"flag_id": DISPLAY_UNKNOWN, "check": DISPLAY_UNKNOWN,
                      "detail": "The saved page carries a style sheet, a style attribute or a script, so Jarvis "
                                "cannot tell which of its text a browser would show."})
    return {"kind": "source", "subject_id": proposal_id,
            "assistant_says": {"locator": proposal["locator"], "proposed_by": proposal["proposed_by"]},
            "file": {"file_name": proposal["file_name"], "sha256": proposal["sha256"],
                     "byte_count": proposal["byte_count"], "proposal_sha256": proposal["proposal_sha256"]},
            "flags": flags, "text": shown,
            **({"web_page": True} if is_markup(text) else {}),  # shown with: no number is quoted from one
            "assistant_answers": _chat_answers(source_approvals.approval(state, proposal_id), proposal_id),
            "hidden": sorted({item["hidden"] for item in shown if item["hidden"]})}


def _freeze_material(state, dataset_id, choices):
    if not exploration._valid_choices(choices):
        raise Refused("invalid_choices", "Name the choices to make final.", subject=str(dataset_id))
    split = None
    if (Path(state) / "journal.sqlite3").exists():
        db = Journal.reader(state)
        try:
            split = datasets.split_record(db, dataset_id)
        except sqlite3.OperationalError:
            split = None
        finally:
            db.db.close()
    if split is None:
        raise Refused("split_missing", f"Record a dataset split first: {dataset_id}.", subject=str(dataset_id))
    stored = exploration.frozen(state, dataset_id)
    if stored is not None and stored["choices_sha256"] != digest(choices):
        raise Refused("already_frozen", f"Other choices for {dataset_id} are already final.", subject=dataset_id)
    return {"kind": "freeze", "subject_id": dataset_id, "choices": json.loads(encode(choices)),
            "split": {"rule": split["rule"], "source": split["source"],
                      "parts": {role: {key: part.get(key) for key in ("partition_id", "sha256", "row_count")}
                                for role, part in split["partitions"].items()}}}


def _claim_material(state, claim_id, notes, check_grade):
    record = receipts.claim(state, claim_id)
    if record["kind"] != "computed":
        raise Refused("not_computed", "Only a calculated number can be signed.", subject=claim_id)
    grade, notes = _grade_and_notes(state, claim_id, notes)
    if check_grade and grade not in SIGNABLE:
        raise Refused("not_recalculated", "A number can be signed only after Jarvis reran it and a second "
                      "calculation agreed.", subject=claim_id)
    attempts = recompute.status(state, claim_id)["attempts"]
    # The attempt the receipt stands on, as the core reads it: the first one.
    second = recompute.standing_attempt(state, claim_id)
    if second is None or second.get("outcome") != "agreed":
        raise Refused("not_recalculated", "No second calculation agreed.", subject=claim_id)
    data = []
    catalog = dataset_proposals.catalog(state)
    for name, pinned in sorted(record["inputs"].items()):
        entry = catalog.get(pinned["dataset_id"], {})
        data.append({"input": name, **{key: pinned[key] for key in ("dataset_id", "role", "partition_id", "sha256")},
                     "row_count": exploration.get_read(state, pinned["read_id"])["row_count"],
                     "source": entry.get("source"), "version": entry.get("version"),
                     "evidence": entry.get("evidence")})
    return {"kind": "claim", "subject_id": claim_id, "assistant_says": {"definition": record["definition"]},
            "value": record["value"], "unit": record["unit"], "decimals": record["decimals"],
            "tolerance": record["tolerance"], "receipt_sha256": record["receipt_sha256"],
            "first_calculation": {"sha256": record["script_sha256"],
                                  "text": _program(state, record["script_sha256"], record["script_path"])},
            "second_calculation": {"sha256": second["script_sha256"], "attempt": second["attempt"],
                                   "value": second["value"], "label": second["submitted_by"],
                                   "text": _program(state, second["script_sha256"], second.get("script_path"))},
            "attempts": [{key: item[key] for key in ("attempt", "script_sha256", "outcome")} for item in attempts],
            "notes": notes, "data": data}


_STYLED = re.compile(r"<\s*(?:style|script|link)\b|\sstyle\s*=|\son[a-z]+\s*=", re.IGNORECASE)


def _chat_answers(approved, proposal_id):
    """The assistant's answers to the warnings, when an approval of this proposal came from chat."""
    if not approved or approved.get("proposal_id", proposal_id) != proposal_id or approved.get("channel") != "chat":
        return {}
    return dict(approved.get("acknowledged_flags") or {})


def _material(state, record, *, notes=None, check_grade=True):
    """(material, extra) for a stored request record, or for a new one (record without sha256)."""
    kind, subject = record["kind"], record["subject_id"]
    try:
        if kind == "dataset":
            return _dataset_material(state, subject, record.get("sample"))
        if kind == "source":
            return _source_material(state, subject), {}
        if kind == "freeze":
            return _freeze_material(state, subject, record.get("choices")), {"choices": record.get("choices")}
        return _claim_material(state, subject, notes, check_grade), {}
    except Refused:
        raise
    except (UnicodeDecodeError, ValueError, KeyError) as error:
        raise Refused("material_missing", f"What would be shown cannot be read: {error}", subject=subject) from None


def _shows(material):
    return [{"part": key, "count": len(value) if isinstance(value, (list, dict)) else 1}
            for key, value in material.items() if key not in ("kind", "subject_id")]


def current_material(state, request_id):
    """For the page: (request record, material, decision or None). Raises stale_request when
    what would be shown now differs from what was requested."""
    record = _request_record(state, request_id)
    try:
        material, _ = _material(state, record)
    except Refused as error:
        raise Refused("stale_request", f"What this request showed is no longer current: {error}",
                      subject=request_id) from None
    if digest(material) != record["sha256"]:
        raise Refused("stale_request", "What this request showed has changed.", subject=request_id)
    return record, material, _decision_for(state, request_id)


# ---------------------------------------------------------------- the page server (process memory)

def _key(state):
    return str(Path(state).resolve())


def _serve(state):
    """Start this process's page server for ``state`` once; return its entry. Never writes the secret."""
    from .signoff_page import start
    with _lock:
        entry = _servers.get(_key(state))
        if entry is None:
            entry = {"secret": secrets.token_bytes(32)}
            configured = os.environ.get("JARVIS_SIGNOFF_PORT", "")
            port = int(configured) if configured.isdecimal() and 0 < int(configured) < 65536 else 0
            entry["server"] = start(Path(state), port)
            entry["url"] = f"http://127.0.0.1:{entry['server'].server_port}"
            _servers[_key(state)] = entry
        return entry


def _url(state, request_id):
    try:
        return f"{_serve(state)['url']}/signoff/{request_id}"
    except OSError:
        return None


def _stop(state=None):
    """Shut down page servers (tests and process exit); forgets their secrets."""
    with _lock:
        keys = [_key(state)] if state is not None else list(_servers)
        for key in keys:
            entry = _servers.pop(key, None)
            if entry is not None:
                entry["server"].shutdown()
                entry["server"].server_close()


def form_token(state, request_id, sha256):
    """The form secret for one request, as this process's page server puts it in the form."""
    return hmac.new(_serve(state)["secret"], f"{request_id}:{sha256}".encode(), "sha256").hexdigest()


# ---------------------------------------------------------------- the interface

def request(state, kind, subject_id, *, choices=None):
    """Ask a person to decide on the page. Returns the request id, the hash of what is shown,
    the page address and the parts shown (names and sizes, never the secret). A pending
    request for the same subject that still shows the same thing is returned again."""
    if kind not in KINDS:
        raise Refused("unknown_kind", f"kind must be one of {KINDS}.", subject=str(kind))
    if not isinstance(subject_id, str) or not subject_id:
        raise Refused("unknown_request", "Name what is to be decided.", subject=str(subject_id))
    if kind == "freeze" and choices is None and exploration.frozen(state, subject_id) is not None:
        choices = exploration.frozen(state, subject_id)["choices"]  # ask about the freeze already recorded
    for earlier in reversed(_rows(state, "SELECT record FROM signoff_requests ORDER BY rowid")):
        if (earlier["kind"], earlier["subject_id"]) != (kind, subject_id) or _decision_for(state, earlier["request_id"]):
            continue
        if kind == "freeze" and encode(earlier.get("choices")) != encode(choices):
            continue
        try:
            _, material, _ = current_material(state, earlier["request_id"])
        except Refused:
            continue
        return {"request_id": earlier["request_id"], "sha256": earlier["sha256"],
                "url": _url(state, earlier["request_id"]), "shows": _shows(material), "browser": "not_opened"}
    material, extra = _material(state, {"kind": kind, "subject_id": subject_id, "choices": choices})
    record = {"request_id": uuid.uuid4().hex, "kind": kind, "subject_id": subject_id,
              "sha256": digest(material), "requested_at": now(), **extra}
    _write(state, "INSERT INTO signoff_requests(request_id, record) VALUES (?, ?)",
           (record["request_id"], encode(record)))
    url = _url(state, record["request_id"])
    opened = False
    if url and os.environ.get("JARVIS_SIGNOFF_BROWSER", "1") != "0":
        try:
            opened = bool(webbrowser.open(url, new=2))
        except webbrowser.Error:
            opened = False
    return {"request_id": record["request_id"], "sha256": record["sha256"], "url": url,
            "shows": _shows(material), "browser": "opened" if opened else "not_opened"}


def status(state, request_id):
    """Where a request stands. Starts the page server again if this process has none."""
    record = _request_record(state, request_id)
    decided = _decision_for(state, request_id)
    current = True
    if decided is None:
        try:
            current_material(state, request_id)
        except Refused:
            current = False
    return {"request_id": request_id, "kind": record["kind"], "subject_id": record["subject_id"],
            "decision": decided["decision"] if decided else None,
            "channel": decided["channel"] if decided else None, "by": decided["by"] if decided else None,
            "current": current, "url": _url(state, request_id) if decided is None and current else None}


def _same_subject(state, kind, subject_id):
    """Ids of every proposal of the same file under the same name, this one included (module
    docstring). A freeze or a claim is its own subject."""
    module, name = {"dataset": (dataset_proposals, "dataset_id"),
                    "source": (source_approvals, "locator")}.get(kind, (None, None))
    if module is None:
        return [subject_id]
    try:
        mine = module.get_proposal(state, subject_id)
    except Refused:
        return [subject_id]
    return [item["proposal_id"] for item in module.proposals(state)
            if item.get("sha256") == mine["sha256"] and item.get(name) == mine[name]] or [subject_id]


def decisions(state, kind, subject_id, *, notes=None):
    """Every recorded decision on one subject, oldest first, each with ``current``. For a
    dataset or a source the subject is the file under its name (``_same_subject``).

    For a claim, pass the notes ``receipts.standing`` computed, so this never calls back into
    standing. To learn who a subject rests on, use ``decision_standing``, not these records.
    """
    found = []
    subjects = _same_subject(state, kind, subject_id)
    for item in _rows(state, "SELECT record FROM signoff_decisions WHERE kind=? AND subject_id IN (%s) ORDER BY seq"
                      % ",".join("?" * len(subjects)), (kind, *subjects)):
        current = None
        if item["channel"] == "review_page":
            try:
                if item.get("basis") and kind in ("dataset", "source"):
                    getter = dataset_proposals.get_proposal if kind == "dataset" else source_approvals.get_proposal
                    current = getter(state, item["subject_id"])["proposal_sha256"] == item["basis"]
                else:
                    record = _request_record(state, item["request_id"])
                    material, _ = _material(state, record, notes=notes, check_grade=False)
                    current = digest(material) == item["sha256"]
            except Refused:
                current = False
        found.append({**item, "current": current})
    return found


def decision_standing(state, kind, subject_id, *, notes=None):
    """Who a dataset, source, freeze or claim decision rests on now. The rules are in the
    module docstring; callers trust this result and keep no rule of their own."""
    records = decisions(state, kind, subject_id, notes=notes)
    person = [item for item in records if item["channel"] == "review_page"]
    chat = [item for item in records if item["channel"] == "chat" and item["decision"] == "approved"]
    latest = person[-1] if person else None
    first_read = exploration.first_read_at(state, subject_id, "holdout") if kind == "freeze" else None
    after = None
    if kind == "freeze" and latest is not None:
        after = first_read is not None and latest["at"] > first_read
    rests = None
    if latest is not None and latest["decision"] == "approved" and latest["current"] and not after:
        rests = {"by": "person", "channel": "review_page", "at": latest["at"], "request_id": latest["request_id"]}
    elif chat:
        rests = {"by": "assistant", "channel": "chat", "at": chat[0]["at"], "request_id": None}
    return {"kind": kind, "subject_id": subject_id,
            "rests_on": rests["by"] if rests else None, "channel": rests["channel"] if rests else None,
            "at": rests["at"] if rests else None, "request_id": rests["request_id"] if rests else None,
            "person": None if latest is None else {
                "decision": latest["decision"], "at": latest["at"], "request_id": latest["request_id"],
                "subject_id": latest["subject_id"], "current": bool(latest["current"]),
                "answers": dict(latest.get("answers") or {})},
            "declined_at": latest["at"] if latest is not None and latest["decision"] == "declined" else None,
            "first_holdout_read_at": first_read, "person_after_holdout_read": after}


def record_chat(state, kind, subject_id, *, sha256=None, decision="approved"):
    """Record a decision the assistant made in chat on the researcher's behalf.

    Always channel ``chat`` and by ``assistant``. Signing a claim is refused
    (``signing_needs_review_page``): only the page can sign.
    """
    if kind not in KINDS:
        raise Refused("unknown_kind", f"kind must be one of {KINDS}.", subject=str(kind))
    if kind == "claim":
        raise Refused("signing_needs_review_page", "A number can be signed only on the review page.",
                      subject=str(subject_id))
    if decision not in DECISIONS or not isinstance(subject_id, str) or not subject_id:
        raise Refused("invalid_decision", "decision must be approved or declined.", subject=str(subject_id))
    return _append_decision(state, {"request_id": None, "kind": kind, "subject_id": subject_id,
                                    "sha256": sha256 if isinstance(sha256, str) else None, "decision": decision,
                                    "channel": "chat", "by": "assistant", "at": now()})


# ---------------------------------------------------------------- the page's only way in

def _perform(state, record, material, answers):
    """Carry out an approval through the existing functions, so chat has nothing left to do.
    Only the proposal's own flags go to the approval functions; ``display_unknown`` is the
    page's warning and is recorded with the decision."""
    kind, subject = record["kind"], record["subject_id"]
    channel = {"channel": PAGE}
    if kind in ("dataset", "source"):
        answers = {key: value for key, value in answers.items() if key != DISPLAY_UNKNOWN}
    if kind == "dataset":
        proposal = dataset_proposals.get_proposal(state, subject)
        approved = dataset_proposals.approval(state, proposal["dataset_id"])
        if not (approved and approved["proposal_id"] == subject):
            dataset_proposals.approve(state, subject, proposal["proposal_sha256"], reviewer=PAGE_LABEL,
                                      acknowledged_flags=answers, **channel)
    elif kind == "source":
        if source_approvals.approval(state, subject) is None:
            source_approvals.approve(state, subject, material["file"]["proposal_sha256"], reviewer=PAGE_LABEL,
                                     acknowledged_flags=answers, **channel)
    elif kind == "freeze":
        if exploration.frozen(state, subject) is None:
            exploration.freeze(state, subject, choices=record["choices"], frozen_by=PAGE_LABEL, **channel)


def _decide_from_page(state, request_id, *, token, decision, answers, handler):
    """Record a person's decision. Only the page handler calls this, passing itself: ``handler``
    must be a live request on this state's page server, and ``token`` the form's secret. This
    keeps it from being called by accident; it is not a security boundary (module docstring)."""
    with _lock:
        entry = _servers.get(_key(state))
        if entry is None or getattr(handler, "server", None) is not entry["server"]:
            raise Refused("bad_token", "Decisions are recorded only by the review page.", subject=request_id)
        record = _request_record(state, request_id)
        expected = hmac.new(entry["secret"], f"{request_id}:{record['sha256']}".encode(), "sha256").hexdigest()
        if not isinstance(token, str) or not hmac.compare_digest(token.encode(), expected.encode()):
            raise Refused("bad_token", "The form is from another session. Reopen the link.", subject=request_id)
        if _decision_for(state, request_id) is not None:
            raise Refused("already_decided", "This request already has a decision.", subject=request_id)
        record, material, _ = current_material(state, request_id)
        if decision not in DECISIONS:
            raise Refused("invalid_decision", "Choose Approve or Decline.", subject=request_id)
        answers = {key: value.strip() for key, value in (answers or {}).items()
                   if isinstance(value, str) and value.strip()}
        if decision == "approved":
            for flag in material.get("flags") or []:
                if flag["flag_id"] not in answers:
                    raise Refused("unacknowledged_flag", "Answer every warning before approving.",
                                  subject=flag["flag_id"])
            _perform(state, record, material, answers)
        basis = material["file"]["proposal_sha256"] if record["kind"] in ("dataset", "source") else None
        return _append_decision(state, {"request_id": request_id, "kind": record["kind"],
                                        "subject_id": record["subject_id"], "sha256": record["sha256"],
                                        "decision": decision, "channel": "review_page", "by": "person",
                                        "at": now(), "basis": basis,
                                        "answers": answers if decision == "approved" else {}})

"""Saved outside sources that a researcher approves by exact hash before they can be quoted.

Owner: the source-approvals implementer. No other new module writes this module's state.

A sourced claim proves only that an excerpt occurs in a file. Without this module Jarvis
could not tell a saved copy of an outside source from a file the assistant wrote itself (a
figure it exported, its own code comment). Saved sources are now treated like datasets
(``kit/dataset_proposals.py``):

1. ``propose`` - the assistant names a saved file and its locator (where it came from).
   Jarvis hashes the bytes (sha256), runs deterministic checks and records an immutable
   proposal with a ``proposal_sha256``. Some checks refuse the proposal outright; others
   become warnings ("flags") the researcher must answer after looking at the real source.
2. ``approve`` - the researcher approves that exact proposal by ``proposal_id`` and
   ``proposal_sha256``, answering every warning. The approval binds to the bytes and the
   locator.
3. ``approval_for`` - ``kit/receipts.py`` asks whether a capture's sha256 and locator are
   approved. ``record_sourced`` refuses an outside capture that is not
   (``source_not_approved`` / ``locator_not_approved``) and ``check_claim`` reports a sourced
   claim recorded before this rule as ``source_not_approved``. The ``jarvis:split/<id>``
   locator, where Jarvis writes the capture itself, is not affected.

Refusals at proposal (Jarvis has proof the bytes are not an outside source):
  capture_missing           the file does not exist or cannot be read
  source_not_text           the bytes are not UTF-8 text, so no excerpt could ever match
  invalid_option            the locator is empty, or proposed_by is not text
  unsupported_locator       the locator starts with ``jarvis:`` (Jarvis writes those captures)
  input_not_gated           the bytes equal a dataset in the default catalog (raw, CRLF->LF or
                            LF->CRLF): dataset values reach a page only through a computed claim
  source_written_by_jarvis  the file lies inside the state directory, its bytes equal a file
                            Jarvis stored there (a captured split, a stored calculation, a
                            dataset snapshot), or it is a page Jarvis built (it carries the
                            Receipts legend or a receipt line)
  source_is_calculation     its bytes, or its program form (``program_identity.form``), equal
                            the script of a recorded computed claim or of a second-check attempt

Warnings at proposal (``FLAG_CHECKS``; each needs the researcher's answer at approval, never
blocks it). They are shapes that a genuine outside source can have, so only a person who
looked at the real source can decide:
  looks_like_code           Python that defines or assigns something, text that is valid
                            Python made only of comments (lines cut from a script), JavaScript
                            that assigns a value or defines a function (not inside a saved web
                            page), or a program file extension. Comments in code are the
                            author's words.
  looks_like_data_export    a whole-file JSON value, a delimited table (at least 3 lines, each
                            with the same count, at least 2, of commas or tabs) or a data file
                            extension. A figure in an export was usually calculated by someone.
  contains_calculated_value the text holds, as a whole number token, the value of a recorded
                            computed claim whose value has already been shown (its second
                            check was sent). Values still hidden are not compared, so this
                            check is never a way to learn a hidden value. Integers with fewer
                            than 3 digits are skipped: they occur by coincidence everywhere.
  locator_is_local          the locator is a ``file:`` address or a path on this computer, so
                            it names no outside origin.

Refusal reasons for ``approve`` (``subject`` = proposal id):
  unknown_source_proposal, hash_mismatch, invalid_reviewer, unknown_flag,
  unacknowledged_flag, source_already_approved (this proposal was approved with different
  details), and the proposal-time refusals input_not_gated and source_is_calculation re-run
  on the stored hashes (a calculation or dataset recorded since the proposal).

Storage: immutable JSON under ``<state>/source_proposals/`` (``proposals/<id>.json`` and
``approvals/approval-<id>.json``). No copy of the source is kept: the approval binds to the
sha256, and ``record_sourced`` hashes the capture it is given.
"""
import ast
from hashlib import sha256 as _sha256
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from . import program_identity
from .refusals import Refused  # noqa: F401  (re-exported for callers)
from .store import digest, encode, now


FLAG_CHECKS = ("looks_like_code", "looks_like_data_export", "contains_calculated_value", "locator_is_local")
CODE_EXTENSIONS = (".py", ".pyw", ".ipynb", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".r", ".jl", ".m",
                   ".sql", ".sh", ".bash", ".ps1", ".bat", ".cmd", ".rb", ".go", ".java", ".c", ".cpp", ".rs")
DATA_EXTENSIONS = (".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".parquet", ".feather", ".xlsx", ".xls",
                   ".pkl", ".pickle", ".npy", ".npz")
MIN_VALUE_DIGITS = 3

_PROPOSAL_ID = re.compile(r"[0-9a-f]{32}")
_JS = re.compile(r"^[ \t]*(?:(?:var|let|const)\s+[A-Za-z_$][\w$]*\s*=|(?:window|globalThis|self|module|exports)"
                 r"(?:\.[\w$]+)+\s*=|export\s+(?:default|const|let|var|function)\b|function\s+[\w$]+\s*\()",
                 re.MULTILINE)
_HTML = re.compile(r"<!doctype\s+html|<html[\s>]", re.IGNORECASE)
_RECEIPT_LINE = re.compile(r"^- (?:\[[a-z][a-z_-]{0,63}\] (?:computed|sourced|judgment), grade "
                           r"|\*\*&lsqb;[a-z][a-z_-]{0,63}&rsqb;\*\* )", re.MULTILINE)
_LOCAL_LOCATOR = re.compile(r"^(?:file:|[A-Za-z]:[\\/]|/|\\\\|\.{1,2}[\\/]|~[\\/])", re.IGNORECASE)
_CODE_NODES = (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Import, ast.ImportFrom, ast.FunctionDef,
               ast.AsyncFunctionDef, ast.ClassDef)


def _dir(state):
    return Path(state) / "source_proposals"


def _proposal_file(state, proposal_id):
    return _dir(state) / "proposals" / (proposal_id + ".json")


def _approval_file(state, proposal_id):
    return _dir(state) / "approvals" / ("approval-" + proposal_id + ".json")


def _write_once(path, data):
    """Write bytes so the final name appears complete or not at all; never overwrite."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temp.write_bytes(data)
        os.link(temp, path)
    finally:
        try:
            temp.unlink()
        except OSError:
            pass


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- refusal checks

def _calculation_hashes(state):
    """(script sha256s, program sha256s) of every recorded computed claim and second-check attempt."""
    from . import receipts, recompute
    scripts, programs = set(), set()
    for record in receipts.claims(state):
        if record["kind"] != "computed":
            continue
        scripts.add(record["script_sha256"])
        code = receipts._intact_bytes(record["script_path"], record["script_sha256"])
        program = program_identity.form(code) if code else record.get("program_sha256")
        if program:
            programs.add(program)
        for attempt in recompute.status(state, record["claim_id"])["attempts"]:
            scripts.add(attempt["script_sha256"])
    return scripts, programs


def _stored_hashes(state):
    """sha256 of every file Jarvis keeps under the state directory for claims and datasets."""
    found = set()
    for folder in (Path(state) / "claims", Path(state) / "dataset_proposals" / "snapshots"):
        if not folder.is_dir():
            continue
        for path in folder.rglob("*"):
            try:
                if path.is_file():
                    found.add(_sha256(path.read_bytes()).hexdigest())
            except OSError:
                continue
    return found


def _is_built_page(text):
    collapsed = re.sub(r"\s+", " ", text)
    from .page import LEGEND
    return LEGEND in collapsed or "## *Receipts*" in text or _RECEIPT_LINE.search(text) is not None


def _inside(path, folder):
    try:
        return Path(path).resolve().is_relative_to(Path(folder).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _refuse_calculation_or_dataset(state, sha256, program, data=None):
    from . import receipts
    scripts, programs = _calculation_hashes(state)
    if sha256 in scripts or (program is not None and program in programs):
        raise Refused("source_is_calculation", "These bytes are the program behind a recorded calculation; a "
                      "calculation's own text is not an outside source.")
    if data is not None and receipts._is_catalog_dataset(state, data):
        raise Refused("input_not_gated", "The file is a registered dataset; dataset values reach a page only "
                      "through a computed claim on a gated read.")


# ---------------------------------------------------------------- warnings

def _code_signals(path, text):
    signals = []
    if Path(path).suffix.lower() in CODE_EXTENSIONS:
        signals.append(f"the file name ends in {Path(path).suffix.lower()}")
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        tree = None
    if tree is not None and any(isinstance(node, _CODE_NODES) for node in ast.walk(tree)):
        signals.append("it is valid Python that defines or assigns something")
    elif tree is not None and re.search(r"^[ \t]*#", text, re.MULTILINE):
        signals.append("it is valid Python made only of comments")
    if not _HTML.search(text) and _JS.search(text):
        signals.append("it holds JavaScript that assigns a value or defines a function")
    return signals


def _data_signals(path, text):
    signals = []
    if Path(path).suffix.lower() in DATA_EXTENSIONS:
        signals.append(f"the file name ends in {Path(path).suffix.lower()}")
    stripped = text.strip()
    if stripped[:1] in ("{", "["):
        try:
            json.loads(stripped)
            signals.append("the whole file is one JSON value")
        except (ValueError, RecursionError):
            pass
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) >= 3:
        for separator, name in ((",", "commas"), ("\t", "tabs")):
            counts = {line.count(separator) for line in lines}
            if len(counts) == 1 and min(counts) >= 2:
                signals.append(f"every line has the same number of {name}, like a table")
    return signals


def _value_tokens(record):
    from . import receipts
    value = record["value"]
    if not receipts._is_number(value):
        return set()
    shown = {str(value), receipts._format_value(record)}
    tokens = set()
    for text in shown:
        for token in receipts._tokens(text):
            if "." in token or "," in token or sum(ch.isdigit() for ch in token) >= MIN_VALUE_DIGITS:
                tokens.add(token)
    return tokens


def _calculated_values(state, text):
    """Ids of shown (no longer hidden) computed claims whose value is a whole number token of the text."""
    from . import receipts
    tokens = set(receipts._tokens(text))
    found = []
    for record in receipts.claims(state):
        if record["kind"] != "computed" or receipts.value_hidden(state, record["claim_id"]):
            continue
        if _value_tokens(record) & tokens:
            found.append(record["claim_id"])
    return found


def _flags(state, path, text, locator, sha256):
    found = []
    code = _code_signals(path, text)
    if code:
        found.append({"check": "looks_like_code", "signals": code,
                      "detail": "The file looks like program code: " + "; ".join(code) + "."})
    data = _data_signals(path, text)
    if data:
        found.append({"check": "looks_like_data_export", "signals": data,
                      "detail": "The file looks like a data export: " + "; ".join(data) + "."})
    claim_ids = _calculated_values(state, text)
    if claim_ids:
        found.append({"check": "contains_calculated_value", "claim_ids": claim_ids,
                      "detail": "The file contains the value of recorded calculation(s): " + ", ".join(claim_ids)
                                + "."})
    if _LOCAL_LOCATOR.match(locator.strip()):
        found.append({"check": "locator_is_local",
                      "detail": "The locator names a file on this computer, not an outside origin."})
    return [{"flag_id": digest({"sha256": sha256, "check": flag["check"], "locator": locator})[:16], **flag}
            for flag in found]


# ---------------------------------------------------------------- the three steps

def propose(state, *, path, locator, proposed_by=None):
    """Record an immutable proposal for a saved outside source.

    ``path`` is the saved copy; ``locator`` says where it came from (a web address, a
    document reference). Returns::

        {"proposal_id": str, "proposal_sha256": str, "status": "proposed",
         "locator": str, "file_name": str, "path": str,   # absolute path as given
         "sha256": str, "byte_count": int, "program_sha256": str | None,
         "flags": [{"flag_id": str, "check": str, "detail": str, ...}, ...],
         "proposed_by": str | None, "proposed_at": str}

    ``flag_id`` is stable for the same bytes, check and locator. ``proposal_sha256`` is a
    digest of every field above except ``proposal_sha256`` and ``status``. Raises
    ``Refused`` with capture_missing, source_not_text, invalid_option, unsupported_locator,
    input_not_gated, source_written_by_jarvis or source_is_calculation (see the module
    docstring). A flag does NOT refuse the proposal; it is answered at approval.
    """
    from . import receipts
    if not isinstance(locator, str) or not locator.strip() or receipts._CONTROL.search(locator):
        raise Refused("invalid_option", "locator must be nonempty single-line text.")
    if locator.startswith("jarvis:"):
        raise Refused("unsupported_locator", "Jarvis writes the capture for a jarvis: locator; it needs no approval.")
    if proposed_by is not None and not isinstance(proposed_by, str):
        raise Refused("invalid_option", "proposed_by must be text.")
    if not isinstance(path, (str, os.PathLike)) or not Path(path).is_file():
        raise Refused("capture_missing", "The saved copy does not exist.")
    try:
        data = Path(path).read_bytes()
    except OSError:
        raise Refused("capture_missing", "The saved copy could not be read.") from None
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("source_not_text", "The saved copy is not UTF-8 text.") from None
    sha256 = _sha256(data).hexdigest()
    program = program_identity.form(data)
    _refuse_calculation_or_dataset(state, sha256, program, data)
    if _inside(path, state):
        raise Refused("source_written_by_jarvis", "The file is inside Jarvis's own state folder.")
    if sha256 in _stored_hashes(state):
        raise Refused("source_written_by_jarvis", "The file is a copy of a file Jarvis stored for a claim or dataset.")
    if _is_built_page(text):
        raise Refused("source_written_by_jarvis", "The file is a page Jarvis built; it carries a Receipts section.")
    proposal = {"proposal_id": uuid4().hex, "locator": locator, "file_name": Path(path).name,
                "path": str(Path(path).absolute()), "sha256": sha256, "byte_count": len(data),
                "program_sha256": program, "flags": _flags(state, path, text, locator, sha256),
                "proposed_by": proposed_by, "proposed_at": now()}
    proposal["proposal_sha256"] = digest(proposal)
    _write_once(_proposal_file(state, proposal["proposal_id"]), encode(proposal).encode("utf-8"))
    return {**proposal, "status": "proposed"}


def get_proposal(state, proposal_id):
    """The proposal as ``propose`` returned it, with ``status`` "proposed" or "approved".
    Raises ``Refused("unknown_source_proposal")``."""
    if not isinstance(proposal_id, str) or not _PROPOSAL_ID.fullmatch(proposal_id):
        raise Refused("unknown_source_proposal", "Unknown source proposal.", subject=str(proposal_id))
    try:
        proposal = _load(_proposal_file(state, proposal_id))
    except OSError:
        raise Refused("unknown_source_proposal", "Unknown source proposal.", subject=proposal_id) from None
    return {**proposal, "status": "approved" if approval(state, proposal_id) else "proposed"}


def proposals(state):
    """Every stored proposal, as recorded (no ``status``); ``[]`` when there are none."""
    folder = _dir(state) / "proposals"
    found = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        try:
            found.append(_load(path))
        except (OSError, ValueError):
            continue
    return found


def approve(state, proposal_id, proposal_sha256, *, reviewer, acknowledged_flags=None, channel="command_line"):
    """Approve the exact proposal, so its bytes can back sourced claims under its locator.

    ``acknowledged_flags`` maps each ``flag_id`` to the researcher's answer (nonempty).
    ``reviewer`` is a label kept as typed; who recorded the approval is decided by
    ``channel``, the surface the call came in on (``receipts.who``).
    Checks run in this order and the first failure is raised: unknown_source_proposal,
    hash_mismatch, invalid_reviewer, unknown_flag, unacknowledged_flag,
    source_is_calculation / input_not_gated (re-run on the stored hashes),
    source_already_approved. Returns::

        {"proposal_id": str, "proposal_sha256": str, "sha256": str, "locator": str,
         "reviewer": str, "acknowledged_flags": {flag_id: answer, ...}, "by": str,
         "channel": str, "approved_at": str}

    Approving again with the same hash, reviewer, answers and channel returns the stored
    approval.
    """
    from . import receipts
    caller = receipts.who(channel)
    proposal = get_proposal(state, proposal_id)
    if proposal_sha256 != proposal["proposal_sha256"]:
        raise Refused("hash_mismatch", "The hash does not match this proposal.", subject=proposal_id)
    if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 100:
        raise Refused("invalid_reviewer", "reviewer must be 1 to 100 non-blank characters.", subject=proposal_id)
    acknowledged = dict(acknowledged_flags or {})
    known = {flag["flag_id"] for flag in proposal["flags"]}
    unknown = [key for key in acknowledged if key not in known]
    if unknown:
        raise Refused("unknown_flag", f"The proposal has no flag {unknown[0]!r}.", subject=proposal_id)
    for flag in proposal["flags"]:
        note = acknowledged.get(flag["flag_id"])
        if not isinstance(note, str) or not note.strip():
            raise Refused("unacknowledged_flag", f"Flag {flag['flag_id']} needs the researcher's answer.",
                          subject=proposal_id)
    try:
        _refuse_calculation_or_dataset(state, proposal["sha256"], proposal["program_sha256"])
    except Refused as error:
        raise Refused(error.reason, str(error), subject=proposal_id) from None
    from . import dataset_proposals
    if proposal["sha256"] in {entry.get("sha256") for entry in dataset_proposals.catalog(state).values()}:
        raise Refused("input_not_gated", "The file has since been registered as a dataset.", subject=proposal_id)
    existing = approval(state, proposal_id)
    if existing is not None:
        if (existing["proposal_sha256"] == proposal_sha256 and existing["reviewer"] == reviewer
                and existing["acknowledged_flags"] == acknowledged and existing.get("channel") == channel):
            return existing
        raise Refused("source_already_approved", "This proposal is already approved.", subject=proposal_id)
    record = {"proposal_id": proposal_id, "proposal_sha256": proposal_sha256, "sha256": proposal["sha256"],
              "locator": proposal["locator"], "reviewer": reviewer, "acknowledged_flags": acknowledged,
              **caller, "approved_at": now()}
    try:
        _write_once(_approval_file(state, proposal_id), encode(record).encode("utf-8"))
    except FileExistsError:
        raise Refused("source_already_approved", "This proposal is already approved.", subject=proposal_id) from None
    return record


def approval(state, proposal_id):
    """The approval dict for a proposal id, or ``None``."""
    if not isinstance(proposal_id, str) or not _PROPOSAL_ID.fullmatch(proposal_id):
        return None
    try:
        return _load(_approval_file(state, proposal_id))
    except OSError:
        return None


def approvals(state):
    """Every stored approval, oldest file name first (``[]`` when there are none; creates nothing)."""
    folder = _dir(state) / "approvals"
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("approval-*.json")):
        try:
            found.append(_load(path))
        except (OSError, ValueError):
            continue
    return found


def locator_matches(approved, locator):
    """A claim's locator matches an approved one only when it is exactly equal."""
    return isinstance(locator, str) and locator == approved


def _genuine(state, item):
    """True when an approval file has the proposal it names behind it: same proposal hash,
    same bytes, same locator. A hand-written approval file is not an approval."""
    try:
        proposal = _load(_proposal_file(state, item.get("proposal_id", "")))
    except (OSError, ValueError, TypeError):
        return False
    return (proposal.get("proposal_sha256") == item.get("proposal_sha256") and proposal.get("sha256") == item.get("sha256")
            and proposal.get("locator") == item.get("locator"))


def approval_for(state, sha256, locator):
    """``(approval, reason)`` for a capture: an approval of these bytes whose locator matches,
    with reason None; else ``(None, "locator_not_approved")`` when the bytes are approved
    only under other locators, or ``(None, "source_not_approved")``. When the same bytes and
    locator were approved more than once, a person's approval on the review page comes
    first, then the oldest: the answer never depends on the random proposal ids."""
    same_bytes = [item for item in approvals(state) if item.get("sha256") == sha256 and _genuine(state, item)]
    same_bytes.sort(key=lambda item: (item.get("channel") != "review_page", str(item.get("approved_at") or ""),
                                      str(item.get("proposal_id") or "")))
    for item in same_bytes:
        if locator_matches(item["locator"], locator):
            return item, None
    return None, ("locator_not_approved" if same_bytes else "source_not_approved")

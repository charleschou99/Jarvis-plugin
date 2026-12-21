"""Agent-proposed dataset registrations that a human approves by exact id and hash.

Owner: the dataset-proposals implementer. No other new module writes this module's state.

Today datasets enter Jarvis only through the operator JSON (``JARVIS_DATASETS_FILE``),
which is out of the agent's reach. This module adds a second, reviewed path:

1. ``propose`` - the agent names an id, kind, source, version and a CSV path. Jarvis
   snapshots the bytes into the state directory, computes the sha256, and runs integrity
   checks: the declared checks the agent asked for, plus default heuristics that need no
   hints. The proposal is immutable and has a ``proposal_sha256``.
2. ``approve`` - a human approves that exact proposal by ``proposal_id`` and
   ``proposal_sha256`` (the same shape as ``jarvis_approve_brief``). A violated declared
   check always blocks. Every heuristic flag must be acknowledged, with a note, in the
   approval or the approval is refused.
3. ``catalog`` - the dataset catalog the rest of Jarvis can use: the existing
   ``datasets.registry`` plus every approved proposal, in the same entry shape, so
   ``datasets.split``, ``datasets.split_users``, ``datasets.require_split`` and
   ``datasets.snapshot`` work on approved datasets without changes.

Approved entries carry ``evidence == APPROVED_EVIDENCE``, which is distinct from
``"operator_registered"`` and ``"synthetic"``; ``kit/validation.py`` keeps requiring
``"operator_registered"`` for qualification, so its meaning does not change.

Storage: the module creates its own state lazily (its own SQLite tables via
``CREATE TABLE IF NOT EXISTS`` on the journal connection, or immutable JSON files under
``<state>/dataset_proposals/``). It never edits existing tables or the operator registry.

Refusal reasons (``kit.refusals.Refused.reason``):
  invalid_id              id does not match ``[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}`` or starts with ``synthetic-``
  dataset_exists          the id is already in the registry or already approved, or the proposed
                          bytes equal (sha256, also after CRLF -> LF) a dataset already in the
                          catalog: bundled, operator-registered or approved
  invalid_kind            kind is not one of ``datasets.KINDS``
  invalid_field           source or version is not a nonempty string
  unreadable              the path is missing or is not a UTF-8 CSV ``datasets.read_csv`` accepts
  unknown_check           a declared check name is not in ``DECLARED_CHECKS``
  unknown_column          a declared check names a column the CSV does not have
  unknown_proposal        approve() was given a proposal id that does not exist
  hash_mismatch           approve() was given a hash other than the proposal's ``proposal_sha256``
  declared_check_violated a declared check failed; no acknowledgement can override it
  unacknowledged_flag     a heuristic flag was not acknowledged with a nonempty note
  unknown_flag            an acknowledgement names a flag id the proposal does not have
  invalid_reviewer        reviewer is not a string of 1 to 100 non-blank characters
  snapshot_changed        the stored snapshot bytes no longer match the proposal hash
"""
import csv
from collections import Counter, defaultdict
from datetime import date
from hashlib import sha256 as _sha256
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from . import datasets
from .refusals import Refused  # noqa: F401  (re-exported for callers)
from .store import digest, encode, now


ROOT = Path(__file__).resolve().parents[1]
APPROVED_EVIDENCE = "proposal_approved"

# Declared checks the agent may request at proposal time.
#   {"check": "unique_key", "columns": [col, ...]}
#       violated when two rows share the same values in all of those columns; values are
#       compared with surrounding whitespace stripped.
DECLARED_CHECKS = ("unique_key",)

# Default heuristics. They run on every proposal and need no hints.
#   constant_column        in a table of at least 3 rows, a column whose every row holds the
#                          same value. If that value is empty, a MISSING_MARKERS spelling
#                          (N/A, NA, null, None, NaN, a lone hyphen, #N/A) or numeric (Python
#                          ``float()`` accepts it), it is a measure that was never filled in: a FLAG
#                          (acknowledgement required). If it is any other text (an identifier
#                          such as one ticker, one currency or one snapshot date), it goes to
#                          the proposal's ``notes`` instead: shown to the reviewer, never needs
#                          acknowledgement, never blocks approval.
#   duplicate_entity_rows  partial overlap between entities.
#     candidate entity column: a text column; its nonempty values are not all ISO dates
#       and not all numbers (empty cells are ignored when deciding).
#     eligibility: the candidate is compared only if the OTHER columns include at least one
#       value column, meaning a column that is neither constant (one distinct value across
#       all rows, empty counting as a value) nor made only of dates (all nonempty values ISO
#       dates). With no value column (e.g. a membership snapshot of date, member id and a
#       constant weight) the heuristic does not run for that column and produces nothing.
#     shared row: for two different values a and b, a row of a and a row of b that are
#       identical in every other column (empty cells compare as empty strings), counted as
#       matched pairs with each row used at most once.
#     floor: flag the pair only when shared_rows >= MIN_SHARED_ROWS AND
#       shared_rows / (row count of the smaller of the two entities) >= MIN_SHARED_FRACTION,
#       whether or not either entity has other rows.
#     cap: if more than MAX_PAIR_FLAGS pairs pass the floor for one entity column, emit
#       exactly one summary flag for that column instead of the pair flags. It carries the
#       total pair count and the SUMMARY_EXAMPLES pairs with the most shared rows (ties in
#       order of first appearance), and needs acknowledgement like any flag.
# MISSING_MARKERS are the text spellings of "no value" (compared after stripping whitespace,
# case-insensitively). For ``constant_column`` a column holding only one of them, or only
# empty or blank cells, counts as empty: it is a FLAG, never a note.
HEURISTICS = ("constant_column", "duplicate_entity_rows")
MIN_SHARED_ROWS = 3
MIN_SHARED_FRACTION = 0.05
MAX_PAIR_FLAGS = 20
SUMMARY_EXAMPLES = 5
MISSING_MARKERS = ("n/a", "na", "null", "none", "nan", "-", "#n/a")
# Work bound per entity column (pair increments). Past it the summary flag is emitted with
# "pair_count_at_least": True instead of finishing an exact count.
_PAIR_WORK_BUDGET = 1_000_000


_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
_PROPOSAL_ID = re.compile(r"[0-9a-f]{32}")


def _dir(state):
    return Path(state) / "dataset_proposals"


def _proposal_file(state, proposal_id):
    return _dir(state) / "proposals" / (proposal_id + ".json")


def _snapshot_file(state, proposal_id):
    return _dir(state) / "snapshots" / (proposal_id + ".csv")


def _approval_file(state, dataset_id):
    return _dir(state) / "approvals" / ("approval-" + dataset_id + ".json")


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


def _is_date(value):
    try:
        return str(date.fromisoformat(value)) == value
    except (TypeError, ValueError):
        return False


def _is_number(value):
    try:
        float(value)
        return True
    except ValueError:
        return False


def _constant_findings(columns, rows):
    flags, notes = [], []
    if len(rows) < 3:
        return flags, notes
    for column in columns:
        values = {row[column] for row in rows}
        if len(values) != 1:
            continue
        value, = values
        if value.strip().lower() in ("", *MISSING_MARKERS) or _is_number(value):
            shown = repr(value) if value else "an empty cell"
            flags.append({"check": "constant_column", "columns": [column],
                          "detail": f"Every one of the {len(rows)} rows holds {shown} in column {column!r}."})
        else:
            notes.append({"check": "constant_column", "columns": [column], "value": value,
                          "detail": f"Every one of the {len(rows)} rows holds {value!r} in column {column!r}."})
    return flags, notes


def _pair_findings(entity, others, entity_values, other_values):
    """Entity pairs that share rows. Work and output stay bounded however many entities clone each other."""
    order, totals, groups = {}, Counter(), defaultdict(Counter)
    for value, key in zip(entity_values, zip(*other_values)):
        if value == "":
            continue
        order.setdefault(value, len(order))
        totals[value] += 1
        groups[key][value] += 1
    # Entities with identical per-key row counts behave identically: handle them as one class.
    signature = defaultdict(list)
    for key, counts in groups.items():
        for value, count in counts.items():
            signature[value].append((key, count))
    classes, class_of = {}, {}
    for value in sorted(order, key=order.__getitem__):
        sig = frozenset(signature.get(value, ()))
        cid = classes.setdefault(sig, len(classes))
        class_of[value] = cid
    members = defaultdict(list)
    for value in sorted(order, key=order.__getitem__):
        members[class_of[value]].append(value)
    shared, work, truncated = Counter(), 0, False
    for counts in groups.values():
        by_class = {}
        for value, count in counts.items():
            by_class.setdefault(class_of[value], count)
        if len(by_class) < 2:
            continue
        work += len(by_class) ** 2
        if work > _PAIR_WORK_BUDGET:
            truncated = True
            break
        ids = sorted(by_class)
        for i, first in enumerate(ids):
            for second in ids[i + 1:]:
                shared[(first, second)] += min(by_class[first], by_class[second])
    limit = max(MAX_PAIR_FLAGS, SUMMARY_EXAMPLES)

    def passes(count, left, right):
        smaller = min(totals[left], totals[right])
        return count >= MIN_SHARED_ROWS and count / smaller >= MIN_SHARED_FRACTION

    total, kept = 0, []

    def add(count, left, right):
        nonlocal kept
        first, second = sorted((left, right), key=order.__getitem__)
        fraction = round(count / min(totals[left], totals[right]), 4)
        kept.append((-count, order[first], order[second], first, second, fraction))
        if len(kept) > 400:
            kept = sorted(kept)[:limit]

    for cid, names in members.items():
        if len(names) > 1:
            count = totals[names[0]]
            if passes(count, names[0], names[1]):
                total += len(names) * (len(names) - 1) // 2
                head = names[:limit]
                for i, left in enumerate(head):
                    for right in head[i + 1:]:
                        add(count, left, right)
    for (first, second), count in shared.items():
        left, right = members[first], members[second]
        if passes(count, left[0], right[0]):
            total += len(left) * len(right)
            for a in left[:limit]:
                for b in right[:limit]:
                    add(count, a, b)
    kept = sorted(kept)[:limit] if len(kept) > limit else sorted(kept)
    if not total and not truncated:
        return []
    if total <= MAX_PAIR_FLAGS and not truncated:
        pairs = sorted(kept, key=lambda item: (item[1], item[2]))
        return [{"check": "duplicate_entity_rows", "columns": [entity], "entities": [a, b],
                 "shared_rows": -neg, "shared_fraction": fraction,
                 "detail": f"{entity} values {a!r} and {b!r} share {-neg} rows that are identical in every "
                           f"other column."} for neg, _, _, a, b, fraction in pairs]
    examples = [{"entities": [a, b], "shared_rows": -neg, "shared_fraction": fraction}
                for neg, _, _, a, b, fraction in kept[:SUMMARY_EXAMPLES]]
    flag = {"check": "duplicate_entity_rows", "columns": [entity], "summary": True, "pair_count": total,
            "examples": examples,
            "detail": f"{total} pairs of {entity} values share rows that are identical in every other column; "
                      f"the largest overlaps are listed."}
    if truncated:
        flag["pair_count_at_least"] = True
    return [flag]


def _duplicate_flags(columns, rows):
    cells = {column: [row[column] for row in rows] for column in columns}
    constant = {column for column in columns if len(set(cells[column])) <= 1}
    dated = {column for column in columns if all(_is_date(v) for v in cells[column] if v != "")}
    flags = []
    for entity in columns:
        values = [v for v in cells[entity] if v != ""]
        if not values or all(_is_date(v) for v in values) or all(_is_number(v) for v in values):
            continue
        others = [column for column in columns if column != entity]
        if all(column in constant or column in dated for column in others):
            continue
        flags.extend(_pair_findings(entity, others, cells[entity], [cells[column] for column in others]))
    return flags


def _content_exists(state, root, content):
    """True when these bytes equal a catalog dataset (compared by sha256, raw or with CRLF -> LF)."""
    known = {entry["sha256"] for entry in catalog(state, root=root).values()}
    return bool(known & {_sha256(content).hexdigest(), _sha256(content.replace(b"\r\n", b"\n")).hexdigest()})


def _declared(raw, columns, rows, dataset_id):
    result = []
    for item in raw:
        name = item.get("check") if isinstance(item, dict) else None
        if name not in DECLARED_CHECKS:
            raise Refused("unknown_check", f"Unknown declared check {name!r}.", subject=dataset_id)
        keys = item.get("columns")
        if (not isinstance(keys, (list, tuple)) or not keys
                or not all(isinstance(key, str) and key in columns for key in keys)):
            raise Refused("unknown_column", "A declared check names a column the CSV does not have.",
                          subject=dataset_id)
        keys = list(keys)
        seen = Counter(tuple(row[key].strip() for key in keys) for row in rows)
        repeated = [key for key, count in seen.items() if count > 1]
        if repeated:
            detail = f"{len(repeated)} key value(s) repeat, for example {list(repeated[0])!r}."
            status = "violated"
        else:
            detail = f"All {len(rows)} rows have a distinct key."
            status = "passed"
        result.append({"check": name, "columns": keys, "status": status, "detail": detail})
    return result


def propose(state, *, dataset_id, kind, source, version, path, checks=(), proposed_by=None, root=None):
    """Record an immutable registration proposal and run its integrity checks.

    ``path`` is a CSV file the agent pulled. Jarvis reads its bytes once, stores a copy
    under the state directory, and computes ``sha256`` over those bytes; later edits to
    ``path`` have no effect on the proposal or on the approved dataset.
    ``checks`` is a sequence of declared checks, e.g.
    ``[{"check": "unique_key", "columns": ["contract_id", "date"]}]``.
    ``root`` is the repository root used for ``datasets.registry`` (default ``ROOT``).

    Returns::

        {"proposal_id": str, "proposal_sha256": str, "status": "proposed",
         "dataset_id": str, "kind": str, "source": str, "version": str,
         "sha256": str,                 # sha256 of the CSV bytes
         "columns": [str, ...], "row_count": int,
         "declared": [{"check": str, "columns": [str, ...],
                       "status": "passed" | "violated", "detail": str}, ...],
         "flags": [{"flag_id": str, "check": str,      # one of HEURISTICS
                    "columns": [str, ...],             # the column(s) the flag is about
                    "detail": str, ...}, ...],
         "notes": [{"check": "constant_column", "columns": [str], "value": str, "detail": str}, ...],
         "proposed_by": str | None, "proposed_at": str}

    A pair ``duplicate_entity_rows`` flag also carries ``"entities": [value_a, value_b]`` (in
    order of first appearance in the file), ``"shared_rows": int`` and ``"shared_fraction": float``
    (shared_rows divided by the smaller entity's row count, rounded to 4 decimal places). A summary
    ``duplicate_entity_rows`` flag instead carries ``"summary": True``, ``"pair_count": int`` and
    ``"examples": [{"entities": [a, b], "shared_rows": int, "shared_fraction": float}, ...]`` (at
    most ``SUMMARY_EXAMPLES``), and has no ``entities`` key of its own. Notes have no ``flag_id`` and
    cannot be acknowledged; an acknowledgement naming one is ``unknown_flag``. ``notes`` is part of
    the hashed proposal. ``flag_id`` is stable for
    the same bytes and checks. ``proposal_sha256`` is a digest of every field above except
    ``proposal_sha256`` and ``status``.

    Declared ``unique_key`` values are compared with surrounding whitespace stripped. A constant
    column holding only empty cells or a ``MISSING_MARKERS`` spelling is a flag, not a note.
    Bytes equal to a dataset already in the catalog (bundled, operator-registered or approved;
    sha256 compared raw and after CRLF -> LF) are refused with dataset_exists.

    Raises ``Refused`` with invalid_id, dataset_exists, invalid_kind, invalid_field,
    unreadable, unknown_check or unknown_column. A violated check or a flag does NOT refuse
    the proposal; it is recorded and decided at approval.
    """
    if (not isinstance(dataset_id, str) or not _ID.fullmatch(dataset_id)
            or dataset_id.startswith("synthetic-")):
        raise Refused("invalid_id", "Invalid or reserved dataset id.", subject=str(dataset_id))
    if dataset_id in datasets.registry(Path(root) if root else ROOT) or _approval_file(state, dataset_id).exists():
        raise Refused("dataset_exists", f"Dataset {dataset_id} already exists.", subject=dataset_id)
    if kind not in datasets.KINDS:
        raise Refused("invalid_kind", f"kind must be one of {datasets.KINDS}.", subject=dataset_id)
    for value in (source, version):
        if not isinstance(value, str) or not value.strip():
            raise Refused("invalid_field", "source and version must be nonempty strings.", subject=dataset_id)
    try:
        content = Path(path).read_bytes()
        columns, rows = datasets.read_csv(content, str(dataset_id))
    except (OSError, ValueError, TypeError, csv.Error) as error:
        raise Refused("unreadable", f"Cannot read the CSV: {error}", subject=dataset_id) from None
    if _content_exists(state, root, content):
        raise Refused("dataset_exists", "These bytes already exist as a catalogued dataset.", subject=dataset_id)
    declared = _declared(list(checks or ()), columns, rows, dataset_id)
    file_hash = _sha256(content).hexdigest()
    constant_flags, notes = _constant_findings(columns, rows)
    found = constant_flags + _duplicate_flags(columns, rows)
    flags = []
    for flag in found:
        flag_id = digest({"sha256": file_hash, "check": flag["check"], "columns": flag["columns"],
                          "entities": flag.get("entities"), "summary": flag.get("summary", False)})[:16]
        flags.append({"flag_id": flag_id, **flag})
    proposal = {"proposal_id": uuid4().hex, "dataset_id": dataset_id, "kind": kind, "source": source,
                "version": version, "sha256": file_hash, "columns": list(columns), "row_count": len(rows),
                "declared": declared, "flags": flags, "notes": notes, "proposed_by": proposed_by, "proposed_at": now()}
    proposal["proposal_sha256"] = digest(proposal)
    _write_once(_snapshot_file(state, proposal["proposal_id"]), content)
    _write_once(_proposal_file(state, proposal["proposal_id"]), encode(proposal).encode("utf-8"))
    return {**proposal, "status": "proposed"}


def get_proposal(state, proposal_id):
    """Return the proposal dict exactly as ``propose`` returned it, with ``status`` set to
    ``"proposed"`` or ``"approved"``. Raises ``Refused("unknown_proposal")``."""
    if not isinstance(proposal_id, str) or not _PROPOSAL_ID.fullmatch(proposal_id):
        raise Refused("unknown_proposal", "Unknown proposal.", subject=str(proposal_id))
    try:
        proposal = _load(_proposal_file(state, proposal_id))
    except OSError:
        raise Refused("unknown_proposal", "Unknown proposal.", subject=proposal_id) from None
    approved = approval(state, proposal["dataset_id"])
    status = "approved" if approved and approved["proposal_id"] == proposal_id else "proposed"
    return {**proposal, "status": status}


def approve(state, proposal_id, proposal_sha256, *, reviewer, acknowledged_flags=None, root=None,
            channel="command_line"):
    """Approve the exact proposal, making the dataset available in ``catalog``.

    ``reviewer`` is a label kept as typed; who recorded the approval is decided by
    ``channel``, the surface the call came in on (``receipts.who``).

    ``acknowledged_flags`` maps ``flag_id`` to a nonempty note saying why the flag is
    acceptable. Every flag of the proposal must be acknowledged.

    Checks run in this order and the first failure is raised as ``Refused``:
    unknown_proposal, hash_mismatch, invalid_reviewer, declared_check_violated,
    unknown_flag, unacknowledged_flag, dataset_exists (the id was registered or approved
    since the proposal, or its bytes now equal another catalogued dataset: bundled,
    operator-registered or approved), snapshot_changed. ``subject`` is the dataset id (or the proposal
    id for unknown_proposal).

    Returns::

        {"dataset_id": str, "proposal_id": str, "proposal_sha256": str,
         "sha256": str, "reviewer": str,
         "acknowledged_flags": {flag_id: note, ...}, "by": str, "channel": str,
         "evidence": APPROVED_EVIDENCE, "approved_at": str}

    Approving the same proposal again with the same hash, reviewer and acknowledgements
    returns the stored approval; anything else for an approved id raises dataset_exists.
    """
    from . import receipts
    caller = receipts.who(channel)
    proposal = get_proposal(state, proposal_id)
    dataset_id = proposal["dataset_id"]
    if proposal_sha256 != proposal["proposal_sha256"]:
        raise Refused("hash_mismatch", "The hash does not match this proposal.", subject=dataset_id)
    if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 100:
        raise Refused("invalid_reviewer", "reviewer must be 1 to 100 non-blank characters.", subject=dataset_id)
    violated = [item for item in proposal["declared"] if item["status"] == "violated"]
    if violated:
        raise Refused("declared_check_violated", "A declared check failed: " + violated[0]["detail"],
                      subject=dataset_id)
    acknowledged = dict(acknowledged_flags or {})
    known = {flag["flag_id"] for flag in proposal["flags"]}
    unknown = [key for key in acknowledged if key not in known]
    if unknown:
        raise Refused("unknown_flag", f"The proposal has no flag {unknown[0]!r}.", subject=dataset_id)
    for flag in proposal["flags"]:
        note = acknowledged.get(flag["flag_id"])
        if not isinstance(note, str) or not note.strip():
            raise Refused("unacknowledged_flag", f"Flag {flag['flag_id']} needs an acknowledgement note.",
                          subject=dataset_id)
    existing = approval(state, dataset_id)
    if existing is not None:
        if (existing["proposal_id"] == proposal_id and existing["proposal_sha256"] == proposal_sha256
                and existing["reviewer"] == reviewer and existing["acknowledged_flags"] == acknowledged
                and existing.get("channel") == channel):
            return existing
        raise Refused("dataset_exists", f"Dataset {dataset_id} is already approved.", subject=dataset_id)
    if dataset_id in datasets.registry(Path(root) if root else ROOT):
        raise Refused("dataset_exists", f"Dataset {dataset_id} is already registered.", subject=dataset_id)
    try:
        snapshot = _snapshot_file(state, proposal_id).read_bytes()
        current = _sha256(snapshot).hexdigest()
    except OSError:
        snapshot, current = b"", None
    if current != proposal["sha256"]:
        raise Refused("snapshot_changed", "The stored snapshot no longer matches the proposal.", subject=dataset_id)
    if _content_exists(state, root, snapshot):
        raise Refused("dataset_exists", "These bytes already exist as a catalogued dataset.", subject=dataset_id)
    record = {"dataset_id": dataset_id, "proposal_id": proposal_id, "proposal_sha256": proposal_sha256,
              "sha256": proposal["sha256"], "reviewer": reviewer, "acknowledged_flags": acknowledged,
              **caller, "evidence": APPROVED_EVIDENCE, "approved_at": now()}
    try:
        _write_once(_approval_file(state, dataset_id), encode(record).encode("utf-8"))
    except FileExistsError:
        raise Refused("dataset_exists", f"Dataset {dataset_id} is already approved.", subject=dataset_id) from None
    return record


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


def approval(state, dataset_id):
    """Return the approval dict for an approved dataset id, or ``None``."""
    if not isinstance(dataset_id, str) or not _ID.fullmatch(dataset_id):
        return None
    try:
        return _load(_approval_file(state, dataset_id))
    except OSError:
        return None


def catalog(state, *, root=None, bundled_only=False):
    """Return ``datasets.registry(root, bundled_only=...)`` merged with approved proposals.

    Each approved entry has exactly the registry entry shape::

        {"kind": str, "path": Path,   # the stored snapshot copy, not the proposed path
         "source": str, "version": str, "sha256": str, "evidence": APPROVED_EVIDENCE}

    Approved ids never shadow registry ids. Reading is side-effect free: calling this on a
    state directory with no proposals creates no files.
    """
    entries = datasets.registry(Path(root) if root else ROOT, bundled_only=bundled_only)
    folder = _dir(state) / "approvals"
    if not folder.is_dir():
        return entries
    for file in sorted(folder.glob("approval-*.json")):
        record = _load(file)
        dataset_id = record["dataset_id"]
        if dataset_id in entries:
            continue
        proposal = _load(_proposal_file(state, record["proposal_id"]))
        entries[dataset_id] = {"kind": proposal["kind"], "path": _snapshot_file(state, record["proposal_id"]),
                               "source": proposal["source"], "version": proposal["version"],
                               "sha256": record["sha256"], "evidence": APPROVED_EVIDENCE}
    return entries

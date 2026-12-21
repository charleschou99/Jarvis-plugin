"""Blind independent recompute of computed claims.

Owner: the recompute implementer. No other new module writes this module's state.

Protocol:
  1. ``packet`` issues a packet for some computed claims. It carries, per claim, the
     plain-language definition, the input partitions and the tolerance, and nothing that
     reveals the primary result: no value, no value-derived hash (``receipt_sha256``), no
     script path or script hash, no read ids.
  2. A second party writes its own script from the definition and submits it with
     ``submit``. Jarvis runs it with ``receipts.run_script`` (same contract as the primary
     script; ``request.json`` also carries ``"claim_id"``), feeding the rows of the
     packet's partitions, and takes ``values[claim_id]``.
  3. Jarvis compares with the primary value: numbers agree when
     ``abs(submitted - primary) <= tolerance``; strings agree when equal; a number against
     a string disagrees. Each submission is recorded as a numbered attempt.
  4. A submission that is the primary program is refused and not recorded
     (``primary_script_reused``). The check runs on the bytes that ran (``_refuse_copy``):
     the same script sha256 is refused; otherwise both programs are reduced to their form
     (``receipts.program_form``: ``kit/program_identity.py`` with the result label left
     out). The primary's form is the one pinned on the claim when it was made by the same
     ``program_identity.VERSION`` on the same Python minor version, else worked out again
     from the script file while it still matches its pinned sha256; if that is impossible
     the submission is refused with script_missing (the claim is already invalid). A
     submission whose form cannot be worked out is refused with script_not_checkable,
     never treated as different. Equal forms are refused when the larger size is above
     ``program_identity.SMALL_PROGRAM_SIZE``. Equal small forms (one formula, where two
     writers are expected to coincide) are accepted and recorded with
     ``identical_form: true`` and ``form_size``, and the receipt line says so; unless the
     submission holds lines its form drops (``receipts.has_dead_code``), which is refused.
  4a. Before it runs, the submission must pass the script-constant rule of
     ``kit/receipts.py`` against the definition in the packet: every number in it is
     trivial or written in that definition. Otherwise unstated_constant, input_not_gated,
     script_not_checkable or script_failed, with one finding per item, and nothing is
     recorded, so a refused submission never becomes the first attempt.
  4b. After it runs, Jarvis runs it once more with every row of every input removed. If
     it still exits cleanly with the same value, the value does not come from the data:
     value_not_from_data, and nothing is recorded.
  5. The first submission stands. A later attempt is recorded but never erases a
     disagreement: a claim is "agreed" only if its first attempt agreed and no attempt
     disagreed; it is "disagreed" as soon as any attempt disagreed.

``kit/receipts.py`` reads ``status`` to grade claims ("confirmed" / "disputed") and to
block builds on any disagreement.

Storage: the module creates its own tables lazily (``CREATE TABLE IF NOT EXISTS`` on the
journal connection) or immutable JSON under ``<state>/recompute/``. Attempts are append-only.

Refusal reasons (``kit.refusals.Refused.reason``; ``subject`` = claim id, or packet id for
unknown_packet):
  unknown_claim, not_computed, empty_packet, unknown_packet, claim_not_in_packet,
  primary_script_reused, script_missing (also: the primary's program is gone), script_failed,
  unstated_constant, input_not_gated,
  script_not_checkable (the script-constant rule, step 4a), value_missing, invalid_value,
  value_not_from_data (step 4b), invalid_option (submitted_by is not a nonempty string).
"""
from hashlib import sha256 as _sha256
import json
import math
import os
from pathlib import Path
import sqlite3
import uuid

from . import exploration, receipts
from .refusals import Refused  # noqa: F401  (re-exported for callers)
from .store import Journal, encode, now


STATES = ("pending", "agreed", "disagreed")

CONTRACT = """\
Write one Python script from the claim's plain-language definition alone. Jarvis copies
the script bytes into a fresh temporary directory, hashes exactly the bytes it will
execute, writes request.json next to it and runs
    <python> -I -B <script copy> <request.json> <result.json>
with that directory as the working directory. request.json is
    {"inputs": {"<input name>": [ {column: str, ...}, ... ], ...}, "claim_id": "<claim id>"}
(rows are exactly the partition rows listed in the packet; every value is a string, as
read from the CSV). The script must exit 0 and write result.json as
    {"values": {"<claim id>": <finite JSON number or string>, ...}}
Jarvis takes values[<claim id>]. stdout/stderr are captured for diagnostics only. No
network access is needed or given. Every number in the script other than 0, 1 and 2,
digits in text included, must be written in the claim's definition; read nothing but
request.json and write nothing but result.json. The first submission for a claim stands."""

_TABLES = """
CREATE TABLE IF NOT EXISTS recompute_packets (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, packet_id TEXT NOT NULL UNIQUE, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recompute_attempts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL, attempt INTEGER NOT NULL,
    record TEXT NOT NULL, UNIQUE (claim_id, attempt));
CREATE TRIGGER IF NOT EXISTS recompute_packets_no_update BEFORE UPDATE ON recompute_packets
    BEGIN SELECT RAISE(ABORT, 'recompute packets are immutable'); END;
CREATE TRIGGER IF NOT EXISTS recompute_packets_no_delete BEFORE DELETE ON recompute_packets
    BEGIN SELECT RAISE(ABORT, 'recompute packets are immutable'); END;
CREATE TRIGGER IF NOT EXISTS recompute_attempts_no_update BEFORE UPDATE ON recompute_attempts
    BEGIN SELECT RAISE(ABORT, 'recompute attempts are append-only'); END;
CREATE TRIGGER IF NOT EXISTS recompute_attempts_no_delete BEFORE DELETE ON recompute_attempts
    BEGIN SELECT RAISE(ABORT, 'recompute attempts are append-only'); END;
"""


def _writer(state):
    db = Journal(state)
    try:
        db.db.executescript(_TABLES)
    except sqlite3.Error:
        db.db.close()
        raise
    return db


def _query(state, sql, params=()):
    if not (Path(state) / "journal.sqlite3").exists():
        return []
    db = Journal.reader(state)
    try:
        return [json.loads(row["record"]) for row in db.db.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        db.db.close()


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _computed(state, claim_id):
    record = receipts.claim(state, claim_id)  # Refused("unknown_claim")
    if record["kind"] != "computed":
        raise Refused("not_computed", f"Only computed claims can be recomputed: {claim_id}.", subject=claim_id)
    return record


def _agrees(submitted, primary, tolerance):
    if _is_number(submitted) and _is_number(primary):
        return abs(submitted - primary) <= tolerance
    if isinstance(submitted, str) and isinstance(primary, str):
        return submitted == primary
    return False


def _refuse_copy(ran, primary, claim_id):
    """The copy check on the verifier bytes that ran. Returns the size of the shared form
    when the second program has the same form as the first and is small enough that two
    writers are expected to coincide; None when the forms differ. Refuses otherwise."""
    from . import program_identity
    if ran["script_sha256"] == primary["script_sha256"]:
        raise Refused("primary_script_reused", "A blind recompute must use an independently written script.",
                      subject=claim_id)
    mine = receipts.program_form(ran["code"], claim_id)
    if mine is None:
        raise Refused("script_not_checkable", "Jarvis cannot work out the form of this program (it is nested too "
                      "deeply), so it cannot check that it is not a copy of the first.", subject=claim_id)
    theirs = receipts.pinned_form(primary)
    if theirs is None:
        raise Refused("script_missing", "The first calculation's program is missing or has changed, so the "
                      "second cannot be checked against it.", subject=claim_id)
    if mine["sha256"] != theirs["sha256"]:
        return None
    size = max(mine["size"], theirs["size"])
    if size > program_identity.SMALL_PROGRAM_SIZE:
        raise Refused("primary_script_reused", "The second program is the first one up to changes that cannot "
                      "affect its result.", subject=claim_id)
    if receipts.has_dead_code(ran["code"]):
        raise Refused("primary_script_reused", "The second program has the same form as the first plus lines "
                      "that do nothing; send it without them.", subject=claim_id)
    return size


def identical_form(state, claim_id):
    """The shared form size when the first submitted second calculation for ``claim_id`` has
    the same form as the primary (accepted because it is small); None otherwise."""
    rows = _query(state, "SELECT record FROM recompute_attempts WHERE claim_id=? ORDER BY attempt LIMIT 1",
                  (claim_id,))
    for item in rows:
        if item.get("identical_form"):
            return item.get("form_size")
    return None


def packet(state, claim_ids):
    """Issue a blind recompute packet for computed claims.

    Returns (and stores)::

        {"packet_id": str, "issued_at": str,
         "contract": str,   # the script contract text, as in receipts' docstring
         "claims": [{"claim_id": str, "definition": str, "tolerance": number,
                     "decimals": int | None, "unit": str | None,
                     "inputs": {name: {"dataset_id": str, "role": str,
                                       "partition_id": str, "sha256": str,
                                       "row_count": int}, ...}}, ...]}

    No key named ``value``, ``value_key``, ``script``, ``script_path``, ``script_sha256``,
    ``receipt_sha256`` or ``read_id`` appears anywhere in the packet, and neither the
    primary value nor the script hash or file name appears in its text.

    Raises ``Refused`` with empty_packet, unknown_claim or not_computed.
    """
    if isinstance(claim_ids, str):
        claim_ids = [claim_ids]
    claim_ids = list(dict.fromkeys(claim_ids or ()))
    if not claim_ids:
        raise Refused("empty_packet", "Name at least one computed claim.")
    entries = []
    for claim_id in claim_ids:
        record = _computed(state, claim_id)
        inputs = {}
        for name, pinned in record["inputs"].items():
            read = exploration.get_read(state, pinned["read_id"])
            inputs[name] = {"dataset_id": pinned["dataset_id"], "role": pinned["role"],
                            "partition_id": pinned["partition_id"], "sha256": pinned["sha256"],
                            "row_count": read["row_count"]}
        entries.append({"claim_id": claim_id, "definition": record["definition"],
                        "tolerance": record["tolerance"], "decimals": record["decimals"],
                        "unit": record["unit"], "inputs": inputs})
    issued = {"packet_id": uuid.uuid4().hex, "issued_at": now(), "contract": CONTRACT, "claims": entries}
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("INSERT INTO recompute_packets(packet_id, record) VALUES (?, ?)",
                          (issued["packet_id"], encode(issued)))
    finally:
        db.db.close()
    return json.loads(encode(issued))


def get_packet(state, packet_id):
    """Return the stored packet dict. Raises ``Refused("unknown_packet")``."""
    found = (_query(state, "SELECT record FROM recompute_packets WHERE packet_id=?", (packet_id,))
             if isinstance(packet_id, str) else [])
    if not found:
        raise Refused("unknown_packet", f"Unknown packet: {packet_id!r}.",
                      subject=packet_id if isinstance(packet_id, str) else None)
    return found[0]


def submit(state, packet_id, claim_id, script, *, submitted_by):
    """Run a verifier script for one claim of a packet and record the attempt.

    Returns::

        {"packet_id": str, "claim_id": str,
         "attempt": int,                 # 1 for the first submission for this claim
         "script_sha256": str, "value": number | str,   # the verifier's own value
         "outcome": "agreed" | "disagreed",
         "state": "agreed" | "disagreed"}  # status(...)["state"] after this attempt

    The primary value is never returned. Raises ``Refused`` with unknown_packet,
    claim_not_in_packet, primary_script_reused, script_missing, script_not_checkable, script_failed,
    unstated_constant, input_not_gated, script_not_checkable (the script-constant rule,
    checked against the packet's definition before the script runs), value_missing,
    invalid_value, value_not_from_data (step 4b) or invalid_option; a refused submission
    is not recorded.
    """
    if not isinstance(submitted_by, str) or not submitted_by.strip():
        raise Refused("invalid_option", "submitted_by must be a nonempty string.",
                      subject=claim_id if isinstance(claim_id, str) else None)
    issued = get_packet(state, packet_id)
    entry = next((item for item in issued["claims"] if item["claim_id"] == claim_id), None)
    if entry is None:
        raise Refused("claim_not_in_packet", "This claim is not in the packet.",
                      subject=claim_id if isinstance(claim_id, str) else None)
    primary = _computed(state, claim_id)
    if not isinstance(script, (str, os.PathLike)) or not Path(script).is_file():
        raise Refused("script_missing", "The verifier script is not a file.", subject=claim_id)
    try:
        code = Path(script).read_bytes()
    except OSError:
        raise Refused("script_missing", "The verifier script could not be read.", subject=claim_id) from None
    if _sha256(code).hexdigest() == primary["script_sha256"]:
        raise Refused("primary_script_reused", "A blind recompute must use an independently written script.",
                      subject=claim_id)
    rows = {}
    for name, pinned in primary["inputs"].items():
        expected = entry["inputs"].get(name)
        if expected is None or (expected["partition_id"], expected["sha256"]) != (pinned["partition_id"],
                                                                                   pinned["sha256"]):
            raise Refused("claim_not_in_packet", "The packet's inputs do not match the claim.", subject=claim_id)
        rows[name] = exploration.read_rows(state, pinned["read_id"])  # Refused("partition_changed") passes
    if set(rows) != set(entry["inputs"]):
        raise Refused("claim_not_in_packet", "The packet's inputs do not match the claim.", subject=claim_id)
    try:
        ran = receipts.run_script(script, rows, extra={"claim_id": claim_id}, with_program=True,
                                  screen=lambda ran_code: receipts.refuse_unstated_constants(
                                      ran_code, entry["definition"], claim_id))
    except Refused as error:
        raise Refused(error.reason, str(error), subject=claim_id, findings=error.findings) from None
    same_form = _refuse_copy(ran, primary, claim_id)  # on the bytes that ran
    if claim_id not in ran["values"]:
        raise Refused("value_missing", f"The script produced no value named {claim_id!r}.", subject=claim_id)
    value = ran["values"][claim_id]
    if not (_is_number(value) or isinstance(value, str)):
        raise Refused("invalid_value", "The value must be a finite number or a string.", subject=claim_id)
    receipts.refuse_value_without_data(script, rows, claim_id, value, claim_id, extra={"claim_id": claim_id},
                                       sha256=ran["script_sha256"])
    outcome = "agreed" if _agrees(value, primary["value"], primary["tolerance"]) else "disagreed"
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            row = db.db.execute("SELECT COALESCE(MAX(attempt), 0) AS last FROM recompute_attempts WHERE claim_id=?",
                                (claim_id,)).fetchone()
            attempt = {"attempt": row["last"] + 1, "packet_id": issued["packet_id"], "claim_id": claim_id,
                       "script_sha256": ran["script_sha256"], "value": value, "outcome": outcome,
                       "submitted_by": submitted_by, "at": now(),
                       "identical_form": same_form is not None, "form_size": same_form}
            db.db.execute("INSERT INTO recompute_attempts(claim_id, attempt, record) VALUES (?, ?, ?)",
                          (claim_id, attempt["attempt"], encode(attempt)))
    finally:
        db.db.close()
    return {"packet_id": issued["packet_id"], "claim_id": claim_id, "attempt": attempt["attempt"],
            "script_sha256": ran["script_sha256"], "value": value, "outcome": outcome,
            "state": status(state, claim_id)["state"]}


def status(state, claim_id):
    """Return the recompute status of a claim::

        {"claim_id": str, "state": "pending" | "agreed" | "disagreed",
         "attempts": [{"attempt": int, "packet_id": str, "script_sha256": str,
                       "value": number | str, "outcome": "agreed" | "disagreed",
                       "submitted_by": str, "at": str}, ...]}

    ``state`` is "pending" with no attempts. Works for any recorded claim id (non-computed
    claims are always pending with no attempts). Raises ``Refused("unknown_claim")``.
    """
    record = receipts.claim(state, claim_id)  # Refused("unknown_claim")
    attempts = []
    if record["kind"] == "computed":
        for item in _query(state, "SELECT record FROM recompute_attempts WHERE claim_id=? ORDER BY attempt",
                           (claim_id,)):
            attempts.append({key: item[key] for key in ("attempt", "packet_id", "script_sha256", "value",
                                                        "outcome", "submitted_by", "at")})
    if not attempts:
        current = "pending"
    elif any(item["outcome"] == "disagreed" for item in attempts):
        current = "disagreed"
    elif attempts[0]["outcome"] == "agreed":
        current = "agreed"
    else:
        current = "pending"
    return {"claim_id": claim_id, "state": current, "attempts": attempts}

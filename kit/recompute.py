"""The second calculation of a computed claim, written from its description alone.

Protocol:
  1. ``packet`` issues a packet for some computed claims: per claim the description, the
     input partitions, the tolerance, decimals and unit, and nothing that reveals the first
     result (no value, receipt hash, script, script hash or read id).
  2. A second party writes its own script from the description and sends it with
     ``submit``. Jarvis runs it with ``receipts.run_script`` (``request.json`` also carries
     ``"claim_id"``) on the packet's partitions and takes ``values[claim_id]``.
  3. Numbers agree when ``abs(second - first) <= tolerance``; text agrees when equal; a
     number against text disagrees. Each submission is a numbered, append-only attempt.
  4. Refused, and not recorded: the first calculation's exact bytes
     (``primary_script_reused``), a first calculation whose script is gone or changed
     (``script_missing``), and anything ``run_script`` refuses.
  5. Recorded on the attempt, for the notes on the claim (``receipts.standing``):
     ``same_form`` (the same ``program_identity.form`` as the first, result labels left
     out) and ``same_without_data`` (which of the two calculations gives its value again
     with every row removed). Jarvis keeps a copy of the script it ran under
     ``<state>/claims/programs/`` so a person can read it.
  6. The first submission stands (``standing_attempt``): a claim is "agreed" only if its
     first attempt agreed and no attempt disagreed; "disagreed" as soon as any attempt
     disagreed.

Refusal reasons (``subject`` = claim id, or packet id for unknown_packet): unknown_claim,
not_computed, empty_packet, unknown_packet, claim_not_in_packet, primary_script_reused,
script_missing, script_failed, value_missing, invalid_value, invalid_option.
"""
from hashlib import sha256 as _sha256
import json
import math
import os
from pathlib import Path
import sqlite3
import uuid

from . import exploration, program_identity, receipts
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
network access is needed or given. Read nothing but request.json and write nothing but
result.json. Any number or word the script uses that the definition does not mention is
listed for the person who signs the claim. The first submission for a claim stands."""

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


def standing_attempt(state, claim_id):
    """The second calculation a claim's receipt stands on, as stored, or None: the first one
    sent. It is the only one written before the value was shown (the value stays hidden until
    a second calculation is sent), so later attempts can dispute a claim but never stand for
    it. Its ``script_path`` is the copy Jarvis kept and ran. Receipts, the review page and a
    signature all use this attempt."""
    rows = _query(state, "SELECT record FROM recompute_attempts WHERE claim_id=? ORDER BY attempt LIMIT 1",
                  (claim_id,))
    return rows[0] if rows else None


def packet(state, claim_ids):
    """Issue a recompute packet for computed claims, without their values.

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


def submit(state, packet_id, claim_id, script, *, submitted_by, channel="command_line"):
    """Run a second calculation for one claim of a packet and record the attempt.

    ``submitted_by`` is a label kept as typed; ``channel`` is the surface the call came in
    on (``receipts.who``). Returns ``{"packet_id", "claim_id", "attempt", "script_sha256",
    "value" (the second calculation's own), "outcome", "state"}``; the first value is never
    returned. A refused submission is not recorded.
    """
    caller = receipts.who(channel)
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
    rows = {}
    for name, pinned in primary["inputs"].items():
        expected = entry["inputs"].get(name)
        if expected is None or (expected["partition_id"], expected["sha256"]) != (pinned["partition_id"],
                                                                                   pinned["sha256"]):
            raise Refused("claim_not_in_packet", "The packet's inputs do not match the claim.", subject=claim_id)
        rows[name] = exploration.read_rows(state, pinned["read_id"])  # Refused("partition_changed") passes
    if set(rows) != set(entry["inputs"]):
        raise Refused("claim_not_in_packet", "The packet's inputs do not match the claim.", subject=claim_id)
    first_code = receipts._intact_bytes(primary["script_path"], primary["script_sha256"])
    if first_code is None:
        raise Refused("script_missing", "The first calculation's program is missing or has changed, so the "
                      "second cannot be checked against it.", subject=claim_id)
    try:
        if _sha256(Path(script).read_bytes()).hexdigest() == primary["script_sha256"]:
            raise Refused("primary_script_reused", "A second calculation must be a separately written script.")
        ran = receipts.run_script(script, rows, extra={"claim_id": claim_id}, with_program=True)
    except OSError:
        raise Refused("script_missing", "The verifier script could not be read.", subject=claim_id) from None
    except Refused as error:
        raise Refused(error.reason, str(error), subject=claim_id, findings=error.findings) from None
    if ran["script_sha256"] == primary["script_sha256"]:
        raise Refused("primary_script_reused", "A second calculation must be a separately written script.",
                      subject=claim_id)
    if claim_id not in ran["values"]:
        raise Refused("value_missing", f"The script produced no value named {claim_id!r}.", subject=claim_id)
    value = ran["values"][claim_id]
    if not (_is_number(value) or isinstance(value, str)):
        raise Refused("invalid_value", "The value must be a finite number or a string.", subject=claim_id)
    outcome = "agreed" if _agrees(value, primary["value"], primary["tolerance"]) else "disagreed"
    first_rows = {name: rows[name] for name in primary["inputs"]}
    empty = [which for which, ran_script, key, result, extra in (
        ("first", primary["script_path"], primary["value_key"], primary["value"], None),
        ("second", script, claim_id, value, {"claim_id": claim_id}))
        if receipts.same_without_data(ran_script, first_rows, key, result, extra=extra)]
    kept = _keep(state, ran["code"])
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            row = db.db.execute("SELECT COALESCE(MAX(attempt), 0) AS last FROM recompute_attempts WHERE claim_id=?",
                                (claim_id,)).fetchone()
            attempt = {"attempt": row["last"] + 1, "packet_id": issued["packet_id"], "claim_id": claim_id,
                       "script_sha256": ran["script_sha256"], "script_path": kept, "value": value,
                       "outcome": outcome, "submitted_by": submitted_by, **caller, "at": now(),
                       "same_form": program_identity.form(ran["code"], claim_id) == program_identity.form(
                           first_code, primary["value_key"]),
                       "same_without_data": empty}
            db.db.execute("INSERT INTO recompute_attempts(claim_id, attempt, record) VALUES (?, ?, ?)",
                          (claim_id, attempt["attempt"], encode(attempt)))
    finally:
        db.db.close()
    return {"packet_id": issued["packet_id"], "claim_id": claim_id, "attempt": attempt["attempt"],
            "script_sha256": ran["script_sha256"], "value": value, "outcome": outcome,
            "state": status(state, claim_id)["state"]}


def _keep(state, code):
    """A copy of the second calculation Jarvis ran, under ``<state>/claims/programs``; its path."""
    path = (Path(state) / "claims" / "programs" / (_sha256(code).hexdigest() + ".py")).absolute()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
        temporary.write_bytes(code)
        os.replace(temporary, path)
    return str(path)


def status(state, claim_id):
    """Return the recompute status of a claim::

        {"claim_id": str, "state": "pending" | "agreed" | "disagreed",
         "attempts": [{"attempt": int, "packet_id": str, "script_sha256": str,
                       "value": number | str, "outcome": "agreed" | "disagreed",
                       "submitted_by": str, "at": str, "by": str, "channel": str | None}, ...]}

    ``state`` is "pending" with no attempts. Works for any recorded claim id (non-computed
    claims are always pending with no attempts). Raises ``Refused("unknown_claim")``.
    """
    record = receipts.claim(state, claim_id)  # Refused("unknown_claim")
    attempts = []
    if record["kind"] == "computed":
        for item in _query(state, "SELECT record FROM recompute_attempts WHERE claim_id=? ORDER BY attempt",
                           (claim_id,)):
            attempts.append({key: item.get(key) for key in ("attempt", "packet_id", "script_sha256", "value",
                                                            "outcome", "submitted_by", "at")}
                            | receipts.recorded_by(item))
    if not attempts:
        current = "pending"
    elif any(item["outcome"] == "disagreed" for item in attempts):
        current = "disagreed"
    elif attempts[0]["outcome"] == "agreed":
        current = "agreed"
    else:
        current = "pending"
    return {"claim_id": claim_id, "state": current, "attempts": attempts}

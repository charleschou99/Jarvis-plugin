"""Resolve server-configured CSV snapshots and hash the bytes consumed by the study."""
import csv
from datetime import date
from hashlib import sha256
import hmac
import io
import json
import os
from pathlib import Path
import re
import secrets

from .store import digest, encode, now, read


KINDS = ("observations", "ledger", "marks")
EVIDENCE_LABELS = ("synthetic", "operator_registered", "live")
EXAMPLES = {
    "synthetic-index-events": ("observations", "index-events-split.csv",
                               "806370f1c8d479eaf9019c5b594976c24b5edf8701189328732515a7ba814fce"),
    "synthetic-equity-events": ("observations", "equity-events-split.csv",
                                "2df3bf10cfe316081dd5c273d2b07aa73f21b6c2c5484e462ff5848a2c67fde8"),
    "synthetic-range-gap": ("observations", "range-gap.csv", "8cf59fd4b10378402d6bf72e18cf61ef849ebca9b13af2a425ce8b7032361a0e"),
    "synthetic-ledger": ("ledger", "ledger-split.csv",
                         "835cc35e3206ca562c4d61eb9788eb71651b3a4a298c5ad2d3a21923f965eac3"),
    "synthetic-marks": ("marks", "marks-split.csv",
                        "340e2e8ee757a24c83d5b897970dc4f38b87d10a7ffd5cd6675d43cc86cf1b62"),
}


def registry(root):
    datasets = {}
    for identifier, (kind, filename, fingerprint) in EXAMPLES.items():
        path = root / "examples" / filename
        datasets[identifier] = {"kind": kind, "path": path, "source": f"Jarvis bundled example/{filename}",
                                "version": "1" if identifier == "synthetic-range-gap" else "2", "sha256": fingerprint,
                                "evidence": "synthetic"}
    config = os.environ.get("JARVIS_DATASETS_FILE")
    if not config:
        return datasets
    manifest = Path(config)
    if not manifest.is_absolute():
        raise ValueError("Set JARVIS_DATASETS_FILE to an absolute path.")
    entries = read(manifest)
    if not isinstance(entries, dict):
        raise ValueError("The dataset registry must map IDs to snapshot metadata.")
    for identifier, entry in entries.items():
        if identifier.startswith("synthetic-") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", identifier):
            raise ValueError("Invalid or reserved dataset ID.")
        fields = {"kind", "path", "source", "version", "sha256", "evidence"}
        if not isinstance(entry, dict) or "evidence" not in entry or entry.get("evidence") not in EVIDENCE_LABELS:
            choices = ", ".join(EVIDENCE_LABELS)
            raise ValueError(
                f"Dataset {identifier} requires an evidence label. Set evidence to one of: {choices}."
            )
        if (set(entry) != fields
                or not all(isinstance(entry[field], str) and entry[field].strip() for field in fields)
                or entry["kind"] not in KINDS or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError(f"Invalid snapshot metadata for dataset {identifier}.")
        datasets[identifier] = {**entry, "path": manifest.parent / entry["path"], "evidence": entry["evidence"]}
    return datasets


def metadata(identifier, entry):
    return {"dataset_id": identifier, **{key: value for key, value in entry.items() if key != "path"}}


def read_csv(content, label):
    with io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError(f"Missing or duplicate CSV headers in {label}.")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"CSV row ending on line {reader.line_num} in {label} has an unexpected column count.")
            rows.append(row)
        return reader.fieldnames, rows


def snapshot(registry, identifier):
    entry = registry.get(identifier)
    if entry is None:
        raise ValueError(f"Unknown dataset ID: {identifier}.")
    content = entry["path"].read_bytes()
    if identifier in EXAMPLES:
        # Git may check out bundled CSVs with CRLF. Pin the LF representation.
        content = content.replace(b"\r\n", b"\n")
    if sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError(f"Snapshot hash mismatch for dataset {identifier}.")
    return read_csv(content, identifier)


DEMO_CUTOFF = "2026-06-04"


def session_date(value):
    try:
        parsed = date.fromisoformat(value)
        if str(parsed) == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise ValueError("Chronological split keys and cutoff must be valid YYYY-MM-DD session dates.")


def _stream(key, nonce, length):
    output = bytearray()
    counter = 0
    while len(output) < length:
        output += hmac.new(key, nonce + counter.to_bytes(8, "big"), sha256).digest()
        counter += 1
    return bytes(output[:length])


def _seal_bytes(key, plaintext):
    nonce = secrets.token_bytes(16)
    body = bytes(left ^ right for left, right in zip(plaintext, _stream(key, nonce, len(plaintext))))
    tag = hmac.new(key, b"holdout-seal\0" + nonce + body, sha256).digest()
    return nonce + body + tag


def _open_bytes(key, blob):
    if len(blob) < 16 + 32:
        raise ValueError("The sealed holdout is unreadable.")
    nonce, tag, body = blob[:16], blob[-32:], blob[16:-32]
    expected = hmac.new(key, b"holdout-seal\0" + nonce + body, sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("The sealed holdout is unreadable.")
    return bytes(left ^ right for left, right in zip(body, _stream(key, nonce, len(body))))


def _seal_dir(db):
    return Path(db.directory) / "holdout-seals"


def _seal_paths(db, identifier):
    directory = _seal_dir(db)
    return directory / f"{identifier}.key", directory / f"{identifier}.bin"


def _write_exclusive(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, content)
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def _store_holdout(db, identifier, payload):
    """Keep holdout bytes outside the sqlite journal until a freeze reveals them.

    The key is stored next to the ciphertext in the state directory. A same-user
    reader of that directory can decrypt the file. Journal reads and Jarvis tools cannot.
    """
    key = secrets.token_bytes(32)
    blob = _seal_bytes(key, encode(payload).encode())
    key_path, blob_path = _seal_paths(db, identifier)
    _write_exclusive(key_path, key)
    _write_exclusive(blob_path, blob)


def _load_holdout(db, identifier):
    key_path, blob_path = _seal_paths(db, identifier)
    try:
        key = key_path.read_bytes()
        blob = blob_path.read_bytes()
    except OSError as exc:
        raise ValueError("The sealed holdout is unavailable.") from exc
    return json.loads(_open_bytes(key, blob))


def _discard_holdout(db, identifier):
    for path in _seal_paths(db, identifier):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def public_split(record):
    """Return the split fields tools may show. Holdout stays out until it is revealed."""
    shown = {"source": record["source"], "rule": record["rule"], "created": record["created"],
             "partitions": {"training": record["partitions"]["training"]}}
    if "holdout" in record["partitions"]:
        shown["partitions"]["holdout"] = record["partitions"]["holdout"]
    else:
        shown["holdout_seal"] = "sealed"
    return shown


def split(db, catalog, identifier, date_column, cutoff):
    end = session_date(cutoff)
    rule = {"kind": "chronological", "date_column": date_column, "training_through": cutoff}
    if identifier not in catalog:
        raise ValueError(f"Unknown dataset ID: {identifier}.")
    source = metadata(identifier, catalog[identifier])
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        existing = split_record(db, identifier)
        if existing:
            if existing["source"] != source or existing["rule"] != rule:
                raise ValueError("This snapshot already has an immutable split. Use its recorded rule and source.")
            return public_split(existing)
        columns, rows = snapshot(catalog, identifier)
        if date_column not in columns:
            raise ValueError(f"The split column {date_column!r} is missing from the snapshot.")
        grouped = {"training": [], "holdout": []}
        sessions = {"training": set(), "holdout": set()}
        dated = sorted(((session_date(row[date_column]), row) for row in rows), key=lambda item: item[0])
        for session, row in dated:
            role = "training" if session <= end else "holdout"
            grouped[role].append(row)
            sessions[role].add(session)
        if not all(grouped.values()):
            raise ValueError("The cutoff must leave at least one session in both training and holdout.")
        record = {"source": source, "rule": rule, "created": now(), "partitions": {}, "holdout_seal": "sealed"}
        for role, selected in grouped.items():
            fingerprint = digest(selected)
            partition_id = digest({"source": source, "rule": rule, "role": role, "sha256": fingerprint})
            stats = {"partition_id": partition_id, "sha256": fingerprint,
                     "row_count": len(selected), "session_count": len(sessions[role])}
            if role == "holdout":
                _store_holdout(db, identifier, {**stats, "rows": selected})
                continue
            record["partitions"][role] = stats
            db.db.execute("INSERT INTO dataset_partitions VALUES (?, ?)", (partition_id, encode(selected)))
        db.db.execute("INSERT INTO dataset_splits VALUES (?, ?)", (identifier, encode(record)))
    return public_split(record)


def split_record(db, identifier):
    match = db.db.execute("SELECT record FROM dataset_splits WHERE dataset_id=?", (identifier,)).fetchone()
    return json.loads(match["record"]) if match else None


def require_split(db, catalog, identifier, kind):
    entry = catalog.get(identifier)
    if entry is None or entry["kind"] != kind:
        raise ValueError(f"Unknown {kind} dataset ID: {identifier}.")
    record = split_record(db, identifier)
    if record is None:
        raise ValueError(f"Record a dataset split before analysis: {identifier}.")
    if record["source"] != metadata(identifier, entry):
        raise ValueError(f"Registered snapshot metadata changed after splitting {identifier}. Use a new dataset ID.")
    return record


def input_provenance(source, partition):
    return {**source, **{key: value for key, value in partition.items() if key != "sha256"},
            "partition_sha256": partition["sha256"]}


def partition_rows(db, partition):
    match = db.db.execute("SELECT rows FROM dataset_partitions WHERE id=?",
                          (partition["partition_id"],)).fetchone()
    if match is None:
        raise ValueError("The recorded dataset partition is unavailable.")
    rows = json.loads(match["rows"])
    if digest(rows) != partition["sha256"]:
        raise ValueError("The recorded dataset partition hash does not match.")
    return rows


def reveal_holdout(db, identifier):
    """Copy a sealed holdout into the journal only after a freeze is recorded for that dataset."""
    record = split_record(db, identifier)
    if record is None:
        raise ValueError(f"Record a dataset split before analysis: {identifier}.")
    if "holdout" in record.get("partitions", {}):
        return record
    if frozen_training(db, identifier) is None:
        raise ValueError("Holdout stays sealed until training choices are frozen.")
    payload = _load_holdout(db, identifier)
    rows = payload.get("rows")
    stats = {key: payload.get(key) for key in ("partition_id", "sha256", "row_count", "session_count")}
    dates = {row.get(record["rule"]["date_column"]) for row in rows} if isinstance(rows, list) else set()
    if (not isinstance(rows, list) or not isinstance(stats["partition_id"], str) or not stats["partition_id"]
            or not isinstance(stats["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", stats["sha256"])
            or type(stats["row_count"]) is not int or stats["row_count"] != len(rows)
            or type(stats["session_count"]) is not int or stats["session_count"] != len(dates)
            or digest(rows) != stats["sha256"]):
        raise ValueError("The sealed holdout does not match the recorded split.")
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        current = split_record(db, identifier)
        if current is None or frozen_training(db, identifier) is None:
            raise ValueError("Holdout stays sealed until training choices are frozen.")
        if "holdout" not in current.get("partitions", {}):
            db.db.execute("INSERT INTO dataset_partitions VALUES (?, ?)", (stats["partition_id"], encode(rows)))
            current["partitions"]["holdout"] = stats
            current.pop("holdout_seal", None)
            db.db.execute("UPDATE dataset_splits SET record=? WHERE dataset_id=?", (encode(current), identifier))
        record = current
    _discard_holdout(db, identifier)
    return record


def freeze_training(db, run):
    if run["action"] != "study" or run["status"] != "ok":
        raise ValueError("Freeze choices from a successful training study run.")
    provenance = run["output"].get("input_provenance", {})
    if not provenance or any(item.get("role") != "training" for item in provenance.values()):
        raise ValueError("Freeze choices from a successful split training study run.")
    partition_ids = {kind: item["partition_id"] for kind, item in provenance.items()}
    receipt = {"training_run_id": run["id"], "order_id": run["parent"], "training_partitions": partition_ids,
               "training_output_sha256": digest(run["output"])}
    identifiers = []
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        for item in provenance.values():
            identifier = item["dataset_id"]
            record = split_record(db, identifier)
            if not record or record["partitions"]["training"]["partition_id"] != item["partition_id"]:
                raise ValueError("A training input no longer matches its recorded partition.")
            previous = frozen_training(db, identifier)
            if previous is not None and previous != receipt:
                raise ValueError(f"Training choices for {identifier} are already frozen.")
            db.db.execute("INSERT OR IGNORE INTO dataset_freezes VALUES (?, ?)", (identifier, encode(receipt)))
            identifiers.append(identifier)
    for identifier in identifiers:
        reveal_holdout(db, identifier)
    return receipt


def frozen_training(db, identifier):
    match = db.db.execute("SELECT receipt FROM dataset_freezes WHERE dataset_id=?", (identifier,)).fetchone()
    return json.loads(match["receipt"]) if match else None

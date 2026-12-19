"""Resolve server-configured CSV snapshots and hash the bytes consumed by the study."""
import ast
import csv
from datetime import date
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re

from .store import digest, encode, now, read


KINDS = ("observations", "ledger", "marks")
EXAMPLES = {
    "synthetic-software-ab": ("observations", "software-ab.csv", "a9d574ca5e1e0746005667cbf2b9f3eefc4223c12529f1460628c099c3c1827e"),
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

def registry(root, *, bundled_only=False):
    datasets = {}
    for identifier, (kind, filename, fingerprint) in EXAMPLES.items():
        path = root / "examples" / filename
        datasets[identifier] = {"kind": kind, "path": path, "source": f"Jarvis bundled example/{filename}",
                                "version": "1" if identifier == "synthetic-range-gap" else "2", "sha256": fingerprint,
                                "evidence": "synthetic"}
    config = os.environ.get("JARVIS_DATASETS_FILE")
    if bundled_only or not config:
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
        fields = {"kind", "path", "source", "version", "sha256"}
        if (not isinstance(entry, dict) or set(entry) - {"evidence"} != fields
                or entry.get("evidence", "synthetic") != "synthetic"
                or not all(isinstance(entry[field], str) and entry[field].strip() for field in fields)
                or entry["kind"] not in KINDS or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError(f"Invalid snapshot metadata for dataset {identifier}.")
        datasets[identifier] = {**entry, "path": manifest.parent / entry["path"],
                                "evidence": entry.get("evidence", "operator_registered")}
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

def validate_method_split(method, rule, root):
    """Read the installed recipe's declared split capability; legacy recipes are chronological."""
    module = method.get("module") or ("paired_event_change" if method.get("id") == "paired-event-change" else None)
    if not isinstance(module, str) or not module.isidentifier():
        raise ValueError("Select an installed analysis method.")
    path = root / "recipes" / (module + ".py")
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        declarations = [node for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "SPLIT_KIND" for target in node.targets)]
        capability = ast.literal_eval(declarations[0].value) if len(declarations) == 1 else "chronological"
    except (OSError, SyntaxError, ValueError):
        raise ValueError("Unable to determine the recipe's split capability.") from None
    if len(declarations) > 1 or capability not in ("chronological", "user_hash") or rule.get("kind") != capability:
        raise ValueError("The dataset split does not match the installed recipe's split capability.")
    if capability == "user_hash" and (not method.get("user_column") or method["user_column"] != rule.get("user_column")):
        raise ValueError("Split observations by the approved recipe's user column.")
    if capability == "chronological" and method.get("session_column") and method["session_column"] != rule.get("date_column"):
        raise ValueError("Split observations by the approved recipe's session column.")
    return capability

def _save_split(db, identifier, source, rule, grouped, counts=None):
    record = {"source": source, "rule": rule, "created": now(), "partitions": {}}
    for role, selected in grouped.items():
        fingerprint = digest(selected)
        partition_id = digest({"source": source, "rule": rule, "role": role, "sha256": fingerprint})
        partition = {"partition_id": partition_id, "sha256": fingerprint, "row_count": len(selected)}
        if counts is not None:
            partition["session_count"] = len(counts[role])
        record["partitions"][role] = partition
        db.db.execute("INSERT INTO dataset_partitions VALUES (?, ?)", (partition_id, encode(selected)))
    db.db.execute("INSERT INTO dataset_splits VALUES (?, ?)", (identifier, encode(record)))
    return record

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
            return existing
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
        record = _save_split(db, identifier, source, rule, grouped, sessions)
    return record


def split_users(db, catalog, identifier, user_column, training_percent):
    if not isinstance(user_column, str) or not user_column.strip():
        raise ValueError("Specify a user column.")
    if isinstance(training_percent, bool) or not isinstance(training_percent, int) or not 1 <= training_percent <= 99:
        raise ValueError("Training percent must be an integer from 1 to 99.")
    if identifier not in catalog:
        raise ValueError(f"Unknown dataset ID: {identifier}.")
    source = metadata(identifier, catalog[identifier])
    rule = {"kind": "user_hash", "user_column": user_column, "training_percent": training_percent}
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        existing = split_record(db, identifier)
        if existing:
            if existing["source"] != source or existing["rule"] != rule:
                raise ValueError("This snapshot already has an immutable split. Use its recorded rule and source.")
            return existing
        columns, rows = snapshot(catalog, identifier)
        if user_column not in columns:
            raise ValueError("The user split column is missing.")
        grouped = {"training": [], "holdout": []}
        seen = set()
        for row in rows:
            user = row[user_column].strip()
            if not user or user in seen:
                raise ValueError("Each observation requires a unique nonempty user ID.")
            seen.add(user)
            bucket = int.from_bytes(sha256(user.encode("utf-8")).digest(), "big") % 100
            grouped["training" if bucket < training_percent else "holdout"].append(row)
        if not all(grouped.values()):
            raise ValueError("The user split must leave observations in both partitions.")
        record = _save_split(db, identifier, source, rule, grouped)
    return record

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

def partition_provenance(record, role):
    rule = record["rule"]
    detail = {"training_through": rule["training_through"]} if rule["kind"] == "chronological" else {"split_rule": rule}
    return {**input_provenance(record["source"], record["partitions"][role]), "role": role, **detail}

def partition_rows(db, partition):
    match = db.db.execute("SELECT rows FROM dataset_partitions WHERE id=?",
                          (partition["partition_id"],)).fetchone()
    if match is None:
        raise ValueError("The recorded dataset partition is unavailable.")
    rows = json.loads(match["rows"])
    if digest(rows) != partition["sha256"]:
        raise ValueError("The recorded dataset partition hash does not match.")
    return rows

def freeze_training(db, run):
    if run["action"] != "study" or run["status"] != "ok":
        raise ValueError("Freeze choices from a successful training study run.")
    provenance = run["output"].get("input_provenance", {})
    if not provenance or any(item.get("role") != "training" for item in provenance.values()):
        raise ValueError("Freeze choices from a successful split training study run.")
    partition_ids = {kind: item["partition_id"] for kind, item in provenance.items()}
    receipt = {"training_run_id": run["id"], "order_id": run["parent"], "training_partitions": partition_ids,
               "training_output_sha256": digest(run["output"])}
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        new_freeze = True
        for item in provenance.values():
            identifier = item["dataset_id"]
            record = split_record(db, identifier)
            if not record or record["partitions"]["training"]["partition_id"] != item["partition_id"]:
                raise ValueError("A training input no longer matches its recorded partition.")
            previous = frozen_training(db, identifier)
            new_freeze &= previous is None
            if previous is not None and previous != receipt:
                raise ValueError(f"Training choices for {identifier} are already frozen.")
            db.db.execute("INSERT OR IGNORE INTO dataset_freezes VALUES (?, ?)", (identifier, encode(receipt)))
        if new_freeze:
            # Preserve the ordering of new freezes without changing historical receipts.
            db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                          (now(), run["id"], "training_frozen", encode({"receipt_sha256": digest(receipt)})))
    return receipt

def frozen_training(db, identifier):
    match = db.db.execute("SELECT receipt FROM dataset_freezes WHERE dataset_id=?", (identifier,)).fetchone()
    return json.loads(match["receipt"]) if match else None

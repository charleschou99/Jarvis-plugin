"""Resolve server-configured CSV snapshots and hash the bytes consumed by the study."""
import ast
import csv
from datetime import date, datetime
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re

from . import exposure, scope, validity
from .store import digest, encode, loads, now, read


ROOT = Path(__file__).resolve().parents[1]
KINDS = ("observations", "ledger", "marks")
# Who may use the data. They are not part of what the data is, so no split, receipt or hash contains them.
LABELS = {"collection": "collection:", "data_class": "", "asset_class": ""}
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
    from . import authority, scope
    datasets = {}
    for identifier, (kind, filename, fingerprint) in EXAMPLES.items():
        path = root / "examples" / filename
        datasets[identifier] = {"kind": kind, "path": path, "source": f"Jarvis bundled example/{filename}",
                                "version": "1" if identifier == "synthetic-range-gap" else "2", "sha256": fingerprint,
                                "evidence": "synthetic", "collection": "jarvis-examples", "data_class": "synthetic"}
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
        if (not isinstance(entry, dict) or set(entry) - {"evidence", *LABELS} != fields
                or entry.get("evidence", "synthetic") not in ("synthetic", "operator_registered")
                or not all(isinstance(entry[field], str) and entry[field].strip() for field in fields)
                or entry["kind"] not in KINDS or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError(f"Invalid snapshot metadata for dataset {identifier}.")
        if "asset_class" in entry and entry["asset_class"] not in list(scope.ASSET_CLASSES):
            raise ValueError(f"Invalid asset_class for dataset {identifier}. Say what trades in it: {', '.join(scope.ASSET_CLASSES)}.")
        for label, prefix in LABELS.items():
            if label in entry and not (isinstance(entry[label], str) and re.fullmatch(
                    authority.RESOURCE if prefix else authority.NAME, prefix + entry[label])):
                raise ValueError(f"Invalid {label} for dataset {identifier}. Use a plain name of letters, digits, dots, hyphens and underscores.")
        datasets[identifier] = {**entry, "path": manifest.parent / entry["path"],
                                "evidence": entry.get("evidence", "operator_registered")}
    return datasets

def metadata(identifier, entry):
    return {"dataset_id": identifier, **{key: value for key, value in entry.items() if key not in ("path", *LABELS)}}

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
    from . import gate
    gate.rows(identifier)
    return _snapshot(registry, identifier)

def _snapshot(registry, identifier):
    """The rows for this module's own comparisons, which release none of them."""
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

def _divide(columns, rows, rule):
    """Apply a split rule. The same rows and rule always give the same two groups."""
    grouped = {"training": [], "holdout": []}
    if rule["kind"] == "chronological":
        column, end = rule["date_column"], session_date(rule["training_through"])
        if column not in columns:
            raise ValueError(f"The split column {column!r} is missing from the snapshot.")
        for session, row in sorted(((session_date(row[column]), row) for row in rows), key=lambda item: item[0]):
            grouped["training" if session <= end else "holdout"].append(row)
        if not all(grouped.values()):
            raise ValueError("The cutoff must leave at least one session in both training and holdout.")
        return grouped
    column = rule["user_column"]
    if column not in columns:
        raise ValueError("The user split column is missing.")
    seen = set()
    for row in rows:
        user = row[column].strip()
        if not user or user in seen:
            raise ValueError("Each observation requires a unique nonempty user ID.")
        seen.add(user)
        bucket = int.from_bytes(sha256(user.encode("utf-8")).digest(), "big") % 100
        grouped["training" if bucket < rule["training_percent"] else "holdout"].append(row)
    if not all(grouped.values()):
        raise ValueError("The user split must leave observations in both partitions.")
    return grouped

def _interval_columns(method):
    """(entry, exit) columns of a method whose observations are holding periods, or None."""
    entry, exit_ = method.get("entry_column"), method.get("exit_column") or method.get("session_column")
    return (entry, exit_) if isinstance(entry, str) and isinstance(exit_, str) and entry != exit_ else None

def _moment(value):
    """(day, time or None). A message never quotes the value: the row may belong to a sealed holdout."""
    try:
        if len(value) == 10:
            return date.fromisoformat(value), None
        moment = datetime.fromisoformat(value)
        return moment.date(), moment
    except ValueError:
        raise ValueError("A decision, availability, entry or exit time in this file is not a valid date or timestamp. Correct the "
                         "file and register it as a new version.") from None

def _later(first, second):
    (day, at), (other_day, other_at) = first, second
    if at and other_at and bool(at.tzinfo) == bool(other_at.tzinfo):
        return at > other_at
    return day > other_day

def _crossing(columns, rows, periods, cutoff):
    """Row numbers of holding periods open across the cutoff. Refuse rows whose times are out of order."""
    crossing = set()
    for entry, exit_ in periods:
        steps = [("availability", next((name for name in ("available_at", "availability_time") if name in columns), None)),
                 ("decision", next((name for name in ("decision_at", "decision_time", "decision_date") if name in columns), None)),
                 ("entry", entry), ("exit", exit_)]
        steps = [(label, name) for label, name in steps if name]
        intervals = []
        for number, row in enumerate(rows, 1):
            times = [(label, _moment(row[name].strip())) for label, name in steps]
            for (label, first), (following, second) in zip(times, times[1:]):
                if _later(first, second):
                    raise ValueError(f"At least one row has its {label} after its {following}. Information, decision, entry and "
                                     "exit must follow each other. Correct the file and register it as a new version.")
            intervals.append({"id": number, "start": times[-2][1][0], "end": times[-1][1][0]})
        crossing |= set(validity.rows_crossing(intervals, session_date(cutoff))["ids"])
    return sorted(crossing)

def _periods(root, columns, rule):
    """The holding periods in this file that an installed method declares. The split may come before the work order."""
    found = []
    for path in sorted((root / "recipes").glob("*.json")) if rule["kind"] == "chronological" else ():
        try:
            periods = _interval_columns(read(path))
        except (OSError, ValueError, AttributeError):
            continue
        if periods and rule["date_column"] in periods and set(periods) <= set(columns) and periods not in found:
            found.append(periods)
    return found

def _keep(rows, intervals):
    left_out = {item["source_row"] for item in (intervals or {}).get("purged", ())}
    return [row for number, row in enumerate(rows, 1) if number not in left_out]

def _record_split(db, catalog, identifier, rule):
    from . import gate
    gate.rows(identifier)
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
        record = {"source": source, "rule": rule, "created": now(), "partitions": {}}
        if periods := _periods(ROOT, columns, rule):
            # Such a row would put one outcome on both sides, so it is on neither. Naming it by its place shows no value.
            record["intervals"] = {"columns": [list(pair) for pair in periods], "rule": "start <= cutoff < end", "purged": [
                {"source_row": number, "reason": "The holding period crosses the cutoff."}
                for number in _crossing(columns, rows, periods, rule["training_through"])]}
        grouped = _divide(columns, _keep(rows, record.get("intervals")), rule)
        exposure.update_lineage(db)
        first, own = exposure.add_lineage(db, record, rows)
        if first:
            column = "date_column" if rule["kind"] == "chronological" else "user_column"
            # Compare the split columns by content: renaming one does not make a new rule.
            if ({**rule, column: own[rule[column]]} != {**first["rule"], column: first["columns"].get(first["rule"].get(column))}
                    and rule != first["rule"]):
                same = ", ".join(f"{name}={value}" for name, value in first["rule"].items() if name != "kind")
                raise ValueError(gate.about_other(first["source"]["dataset_id"],
                                 f"{identifier} holds the same data as {first['source']['dataset_id']}, which already has a split. "
                                 f"The same data keeps one split under every dataset ID, so that no study trains on held-out rows. Use {same}."))
        for role, selected in grouped.items():
            fingerprint = digest(selected)
            partition = {"partition_id": digest({"source": source, "rule": rule, "role": role, "sha256": fingerprint}),
                         "sha256": fingerprint, "row_count": len(selected)}
            if rule["kind"] == "chronological":
                partition["session_count"] = len({row[rule["date_column"]] for row in selected})
            record["partitions"][role] = partition
        # The holdout is sealed: its digest pins the rows, and the rows stay out of the journal until the freeze.
        _store_rows(db, record["partitions"]["training"], grouped["training"])
        db.db.execute("INSERT INTO dataset_splits VALUES (?, ?)", (identifier, encode(record)))
    return record

def _store_rows(db, partition, rows):
    db.db.execute("INSERT INTO dataset_partitions VALUES (?, ?)", (partition["partition_id"], encode(rows)))

def split(db, catalog, identifier, date_column, cutoff):
    session_date(cutoff)
    return _record_split(db, catalog, identifier, {"kind": "chronological", "date_column": date_column, "training_through": cutoff})


def split_users(db, catalog, identifier, user_column, training_percent):
    with scope.guard(scope.folder(db), "split-dataset", dataset_id=identifier):
        scope.check_split("user_hash")
    if not isinstance(user_column, str) or not user_column.strip():
        raise ValueError("Specify a user column.")
    if isinstance(training_percent, bool) or not isinstance(training_percent, int) or not 1 <= training_percent <= 99:
        raise ValueError("Training percent must be an integer from 1 to 99.")
    return _record_split(db, catalog, identifier, {"kind": "user_hash", "user_column": user_column, "training_percent": training_percent})

def split_record(db, identifier):
    match = db.db.execute("SELECT record FROM dataset_splits WHERE dataset_id=?", (identifier,)).fetchone()
    return loads(match["record"]) if match else None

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
    if "intervals" in record:
        detail["purged_rows"] = len(record["intervals"]["purged"])
    return {**input_provenance(record["source"], record["partitions"][role]), "role": role, **detail}

def partition_rows(db, partition):
    from . import gate
    if gate.governed():
        gate.rows(*_partition_datasets(db, partition))
    return _partition_rows(db, partition)

def _partition_datasets(db, partition):
    """The datasets this partition belongs to, or a name nobody can have when the split is gone."""
    return [name for name, record in db.db.execute("SELECT dataset_id, record FROM dataset_splits").fetchall()
            if partition["partition_id"] in record] or [""]

def _partition_rows(db, partition):
    """The rows for comparisons that keep digests only."""
    match = db.db.execute("SELECT rows FROM dataset_partitions WHERE id=?",
                          (partition["partition_id"],)).fetchone()
    if match is None:
        raise ValueError("The recorded dataset partition is unavailable. If this is a holdout, freeze the training run again to open it.")
    rows = loads(match["rows"])
    if digest(rows) != partition["sha256"]:
        raise ValueError("The recorded dataset partition hash does not match.")
    return rows

def _stored(db, partition):
    return db.db.execute("SELECT 1 FROM dataset_partitions WHERE id=?", (partition["partition_id"],)).fetchone() is not None

def _open_rows(catalog, record):
    """Read the original file once and return the holdout that the split pinned."""
    columns, rows = snapshot(catalog, record["source"]["dataset_id"])
    held = _divide(columns, _keep(rows, record.get("intervals")), record["rule"])["holdout"]
    if digest(held) != record["partitions"]["holdout"]["sha256"]:
        raise ValueError("The file no longer gives the recorded holdout.")
    return held

def _crosses(db, catalog, record, periods):
    """Whether a split recorded without these holding periods has rows open across its cutoff."""
    if periods is None or list(periods) in record.get("intervals", {}).get("columns", ()):
        return False
    if all(_stored(db, part) for part in record["partitions"].values()):
        rows = [row for part in record["partitions"].values() for row in _partition_rows(db, part)]
    else:
        rows = _snapshot(catalog, record["source"]["dataset_id"])[1]
    return set(periods) <= set(rows[0]) and bool(_crossing(list(rows[0]), rows, [periods], record["rule"]["training_through"]))

def require_intervals(db, catalog, method, record):
    if _crosses(db, catalog, record, _interval_columns(method)):
        raise ValueError(f"The split of {record['source']['dataset_id']} was recorded without checking holding periods, and some of them "
                         "cross its cutoff. Register the same file under a new dataset ID and record the same split. The rows that "
                         "cross will be left out and listed.")

def frozen_alias(db, catalog, identifier, method):
    """Another dataset ID with the same data whose training choices are frozen, or None. Link old splits first."""
    for other in exposure.aliases(db, identifier):
        if frozen_training(db, other) is None:
            continue
        record = split_record(db, other)
        # A split that holding periods made unusable is replaced under a new ID, unless its holdout was already used.
        replaced = _crosses(db, catalog, record, _interval_columns(method)) and not any(
            loads(row["input"]).get("rows") for row in db.db.execute(
                "SELECT input FROM runs WHERE action='study' AND instr(input, ?)", (record["partitions"]["holdout"]["partition_id"],)))
        if not replaced:
            return other
    return None

def freeze_training(db, run, load_catalog):
    """Pin the training choices and open every holdout together, or do neither."""
    from . import gate
    if run["action"] != "study" or run["status"] != "ok":
        raise ValueError("Freeze choices from a successful training study run.")
    provenance = run["output"].get("input_provenance", {})
    if not provenance or any(item.get("role") != "training" for item in provenance.values()):
        raise ValueError("Freeze choices from a successful split training study run.")
    gate.release_freeze(run["id"])
    partition_ids = {kind: item["partition_id"] for kind, item in provenance.items()}
    receipt = {"training_run_id": run["id"], "order_id": run["parent"], "training_partitions": partition_ids,
               "training_output_sha256": digest(run["output"])}
    method = (((db.get(run["parent"])["output"] or {}).get("approved") or {}).get("analysis_method") or {}) if run["parent"] else {}
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        exposure.update_lineage(db)
        records, first, closed = [], [], []
        for item in provenance.values():
            identifier = item["dataset_id"]
            record = split_record(db, identifier)
            if not record or record["partitions"]["training"]["partition_id"] != item["partition_id"]:
                raise ValueError("A training input no longer matches its recorded partition.")
            previous = frozen_training(db, identifier)
            if previous is not None and previous != receipt:
                raise ValueError(f"Training choices for {identifier} are already frozen.")
            records.append(record)
            first += [record] if previous is None else []
            closed += [record] if not _stored(db, record["partitions"]["holdout"]) else []
        new_freeze = len(first) == len(records)
        catalog = load_catalog() if first or closed else {}
        # Check every input before reading any holdout, and read every holdout before writing any.
        for record in records if first or closed else ():
            identifier = record["source"]["dataset_id"]
            if identifier not in catalog or metadata(identifier, catalog[identifier]) != record["source"]:
                raise ValueError(f"The registry entry of {identifier} changed after its split. Its hash, version, source, kind and evidence "
                                 "label must stay the same. Nothing was frozen and every holdout is still sealed. Put the entry back, then freeze again.")
        for record in first:
            if other := frozen_alias(db, catalog, record["source"]["dataset_id"], method):
                raise ValueError(gate.about_other(other, f"Training choices for this data are already frozen under dataset {other}. "
                                                         "Another dataset ID does not reopen them."))
        opened = []
        for record in closed:
            try:
                opened.append((record["partitions"]["holdout"], _open_rows(catalog, record)))
            except (OSError, ValueError, KeyError):
                raise ValueError(f"The data file of {record['source']['dataset_id']} is missing or has changed. Nothing was frozen and every "
                                 "holdout is still sealed. Put the original file back, then freeze again.") from None
        for record in first:
            require_intervals(db, catalog, method, record)
        for partition, rows in opened:
            _store_rows(db, partition, rows)
        for record in records:
            db.db.execute("INSERT OR IGNORE INTO dataset_freezes VALUES (?, ?)", (record["source"]["dataset_id"], encode(receipt)))
        if new_freeze:
            # Preserve the ordering of new freezes without changing historical receipts.
            db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                          (now(), run["id"], "training_frozen", encode({"receipt_sha256": digest(receipt)})))
    named = dict(zip(provenance, records))
    held = {kind: partition_rows(db, record["partitions"]["holdout"]) for kind, record in named.items()}
    # Say now whether the holdout is new, before the researcher spends it. The study asks again and records its look.
    looked = compare(db, named, held, "holdout")
    if new_freeze:
        db.event(run["id"], "holdout_checked", looked)
    return {**receipt, "exposure": looked}

def compare(db, records, rows, role, *, look=None):
    """Compare a study's inputs with every earlier look. Without the register no holdout is used, and training goes on."""
    parts = {kind: (rows[kind], record["rule"].get("date_column")) for kind, record in records.items()}
    try:
        return exposure.check(db, records["observations"]["source"]["dataset_id"], role, parts, look=look)
    except exposure.Unavailable as problem:
        if role == "holdout" and look is not None:
            raise
        return exposure.unknown(problem)

def _text(content):
    return content.decode("utf-16" if content.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig", errors="replace")

def _line(text):
    """One line without the marks that surround it when it is copied into code."""
    return exposure.plain(text).strip(" \t\"',;")

def require_no_sealed_rows(db, catalog, files):
    """Refuse to journal a code change that holds any row whose holdout is still sealed.

    Before a split every row may become a holdout row. After it only the held-out rows count. The refusal names the file
    and dataset only. An extra column, another order or added rows do not matter, because rows are compared one by one.
    """
    with db.db:
        exposure.update_lineage(db)
    splits = {row["dataset_id"]: split_record(db, row["dataset_id"]) for row in db.db.execute("SELECT dataset_id FROM dataset_splits").fetchall()}
    opened = {record["source"]["sha256"] for name, record in splits.items()
              if any(frozen_training(db, other) for other in (name, *exposure.aliases(db, name)))}
    sealed = []
    for name in {**catalog, **splits}:
        sha = splits[name]["source"]["sha256"] if name in splits else catalog[name]["sha256"]
        if sha in opened:
            continue
        training = partition_rows(db, splits[name]["partitions"]["training"]) if name in splits else []
        try:
            rows = snapshot({name: {**catalog[name], "sha256": sha}}, name)[1]
            seen = {encode(row) for row in training}
            rows = [row for row in rows if encode(row) not in seen]
        except (OSError, ValueError, KeyError, csv.Error):
            rows = training  # The file is gone. Its training rows still give a copy of it away.
        if rows:
            columns = list(rows[0])
            sealed.append((name, columns, {tuple(exposure.plain(row[column]) for column in columns) for row in rows},
                           {_line(",".join(row[column] for column in columns)) for row in rows} if len(columns) > 1 else set()))
    for path, content in files:
        text = _text(content)
        lines = {_line(line) for line in text.splitlines()}
        reader = csv.DictReader(io.StringIO(text, newline=""))
        rows, header = [], []
        try:
            header = reader.fieldnames or []
            for row in reader:
                rows.append(row)
        except csv.Error:
            pass  # Not a table from here on. The lines are still compared.
        for name, columns, values, joined in sealed:
            if lines & joined or set(columns) <= set(header) and any(
                    tuple(exposure.plain(row[column] or "") for column in columns) in values for row in rows):
                raise ValueError(f"{path} holds rows of {name}, whose holdout is still sealed. Saving it with this change would show "
                                 "held-out rows. Leave it out and give the tests a small example file of their own.")

def frozen_training(db, identifier):
    match = db.db.execute("SELECT receipt FROM dataset_freezes WHERE dataset_id=?", (identifier,)).fetchone()
    return loads(match["receipt"]) if match else None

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

from . import exposure, methods, scope, validity
from .store import clean, coded, digest, encode, loads, now, read


ROOT = Path(__file__).resolve().parents[1]
KINDS = ("observations", "ledger", "marks")
# Who may use the data. They are not part of what the data is, so no split, receipt or hash contains them.
LABELS = {"collection": "collection:", "data_class": "", "asset_class": ""}
OPTIONAL = ("evidence", "custody", *LABELS)
EXAMPLES = {
    "synthetic-software-ab": ("observations", "software-ab.csv", "a9d574ca5e1e0746005667cbf2b9f3eefc4223c12529f1460628c099c3c1827e"),
    "synthetic-index-events": ("observations", "index-events-split.csv",
                               "806370f1c8d479eaf9019c5b594976c24b5edf8701189328732515a7ba814fce"),
    "synthetic-equity-events": ("observations", "equity-events-split.csv",
                                "2df3bf10cfe316081dd5c273d2b07aa73f21b6c2c5484e462ff5848a2c67fde8"),
    # Its rows say which observation they are, so its holdout can be opened. kit/readiness.py asks for that.
    "synthetic-drift-events": ("observations", "drift-events-split.csv", "936aacf6c204c10925bc9b9598bc0fc30104075476a4b66992d62090647b2e3c"),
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
        raise coded("registry_invalid", "Set JARVIS_DATASETS_FILE to an absolute path.")
    entries = read(manifest)
    if not isinstance(entries, dict):
        raise coded("registry_invalid", "The dataset registry must map IDs to snapshot metadata.")
    for identifier, entry in entries.items():
        if identifier.startswith("synthetic-") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", identifier):
            raise coded("registry_invalid", "Invalid or reserved dataset ID.")
        fields = {"kind", "path", "source", "version", "sha256"}
        if (not isinstance(entry, dict) or set(entry) - set(OPTIONAL) != fields
                or "custody" in entry and not (isinstance(entry["custody"], str) and re.fullmatch(r"[0-9a-f]{64}", entry["custody"]))
                or entry.get("evidence", "synthetic") not in ("synthetic", "operator_registered")
                or not all(isinstance(entry[field], str) and entry[field].strip() for field in fields)
                or entry["kind"] not in KINDS or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise coded("registry_invalid", f"Invalid snapshot metadata for dataset {identifier}.")
        if "asset_class" in entry and entry["asset_class"] not in list(scope.ASSET_CLASSES):
            raise coded("registry_invalid", f"Invalid asset_class for dataset {identifier}. Say what trades in it: {', '.join(scope.ASSET_CLASSES)}.")
        for label, prefix in LABELS.items():
            if label in entry and not (isinstance(entry[label], str) and re.fullmatch(
                    authority.RESOURCE if prefix else authority.NAME, prefix + entry[label])):
                raise coded("registry_invalid", f"Invalid {label} for dataset {identifier}. Use a plain name of letters, digits, dots, hyphens and underscores.")
        datasets[identifier] = {**entry, "path": manifest.parent / entry["path"],
                                "evidence": entry.get("evidence", "operator_registered")}
    return datasets

def metadata(identifier, entry):
    return {"dataset_id": identifier, **{key: value for key, value in entry.items() if key not in ("path", *LABELS)}}

def read_csv(content, label):
    with io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise coded("file_invalid", f"Missing or duplicate CSV headers in {label}.")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise coded("file_invalid", f"CSV row ending on line {reader.line_num} in {label} has an unexpected column count.")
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
        raise coded("dataset_unknown", f"Unknown dataset ID: {identifier}.")
    content = entry["path"].read_bytes()
    if identifier in EXAMPLES:
        # Git may check out bundled CSVs with CRLF. Pin the LF representation.
        content = content.replace(b"\r\n", b"\n")
    if sha256(content).hexdigest() != entry["sha256"]:
        raise coded("dataset_changed", f"Snapshot hash mismatch for dataset {identifier}.")
    return read_csv(content, identifier)


DEMO_CUTOFF = "2026-06-04"

def session_date(value):
    try:
        parsed = date.fromisoformat(value)
        if str(parsed) == value:
            return parsed
    except (TypeError, ValueError):
        pass
    raise coded("date_invalid", "Chronological split keys and cutoff must be valid YYYY-MM-DD session dates.")

def validate_method_split(method, rule, root):
    """Read the installed recipe's declared split capability; legacy recipes are chronological."""
    module = method.get("module") or ("paired_event_change" if method.get("id") == "paired-event-change" else None)
    if not isinstance(module, str) or not module.isidentifier():
        raise coded("method_missing", "Select an installed analysis method.")
    try:
        tree = ast.parse(methods.source(module, root).decode("utf-8-sig"))
        declarations = [node for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(target, ast.Name) and target.id == "SPLIT_KIND" for target in node.targets)]
        capability = ast.literal_eval(declarations[0].value) if len(declarations) == 1 else "chronological"
    except (OSError, SyntaxError, ValueError):
        raise coded("method_missing", "Unable to determine the recipe's split capability.") from None
    if len(declarations) > 1 or capability not in ("chronological", "user_hash") or rule.get("kind") != capability:
        raise coded("split_does_not_fit", "The dataset split does not match the installed recipe's split capability.")
    if capability == "user_hash" and (not method.get("user_column") or method["user_column"] != rule.get("user_column")):
        raise coded("split_does_not_fit", "Split observations by the approved recipe's user column.")
    if capability == "chronological" and (end := method.get("session_column") or method.get("outcome_end_column")) and end != rule.get("date_column"):
        raise coded("split_does_not_fit", f"Split observations by the approved recipe's session column. The dataset has to be split by {end}, the last day of each observation.")
    return capability

def _divide(columns, rows, rule):
    """Apply a split rule. The same rows and rule always give the same two groups."""
    grouped = {"training": [], "holdout": []}
    if rule["kind"] == "chronological":
        column, end = rule["date_column"], session_date(rule["training_through"])
        if column not in columns:
            raise coded("columns_missing", f"The split column {column!r} is missing from the snapshot.")
        for session, row in sorted(((session_date(row[column]), row) for row in rows), key=lambda item: item[0]):
            grouped["training" if session <= end else "holdout"].append(row)
        if not all(grouped.values()):
            raise coded("split_one_sided", "The cutoff must leave at least one session in both training and holdout.")
        return grouped
    column = rule["user_column"]
    if column not in columns:
        raise coded("columns_missing", "The user split column is missing.")
    seen = set()
    for row in rows:
        user = row[column].strip()
        if not user or user in seen:
            raise coded("not_identified", "Each observation requires a unique nonempty user ID.")
        seen.add(user)
        bucket = int.from_bytes(sha256(user.encode("utf-8")).digest(), "big") % 100
        grouped["training" if bucket < rule["training_percent"] else "holdout"].append(row)
    if not all(grouped.values()):
        raise coded("split_one_sided", "The user split must leave observations in both partitions.")
    return grouped

def _interval_columns(method):
    """(entry, exit) columns of a method whose observations are holding periods, or None. A prediction calls them the outcome window."""
    entry = method.get("entry_column") or method.get("outcome_start_column")
    exit_ = method.get("exit_column") or method.get("session_column") or method.get("outcome_end_column")
    return (entry, exit_) if isinstance(entry, str) and isinstance(exit_, str) and entry != exit_ else None

def _moment(value):
    """(day, time or None). A message never quotes the value: the row may belong to a sealed holdout.

    Only 2025-01-31 or a full time such as 2025-01-31T16:00:00+00:00. Newer versions of Python read more forms, such as 24:00 for the
    next day, and one file must mean the same everywhere.
    """
    try:
        moment = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
        if value[:10] == moment.isoformat()[:10]:
            return (moment, None) if len(value) == 10 else (moment.date(), moment)
    except (TypeError, ValueError):
        pass
    raise coded("time_invalid", "A decision, availability, entry or exit time in this file is not a valid date or timestamp. Write 2025-01-31 or "
                                "2025-01-31T16:00:00+00:00, correct the file and register it as a new version.")

def _later(first, second):
    (day, at), (other_day, other_at) = first, second
    if at and other_at and bool(at.tzinfo) == bool(other_at.tzinfo):
        return at > other_at
    return day > other_day

def _crossing(columns, rows, periods, cutoff):
    """Row numbers of holding periods open across the cutoff. Refuse rows whose times are out of order."""
    crossing, wrong, first_wrong = set(), {}, None
    for entry, exit_ in periods:
        steps = [("availability", next((name for name in ("available_at", "availability_time") if name in columns), None)),
                 ("decision", next((name for name in ("decision_at", "decision_time", "decision_date") if name in columns), None)),
                 ("entry", entry), ("exit", exit_)]
        steps = [(label, name) for label, name in steps if name]
        intervals = []
        for number, row in enumerate(rows, 1):
            times = [_moment(row[name].strip()) for _, name in steps]
            for (label, column), (following, other), first, second in zip(steps, steps[1:], times, times[1:]):
                if _later(first, second):
                    first_wrong = first_wrong or (label, following)
                    wrong.setdefault(f"{column} ({label}) is after {other} ({following})", set()).add(number)
            intervals.append({"id": number, "start": times[-2][0], "end": times[-1][0]})
        if not wrong:  # An interval that ends before it starts crosses nothing.
            crossing |= set(validity.rows_crossing(intervals, session_date(cutoff))["ids"])
    if wrong:
        raise _out_of_order(*first_wrong, wrong, len(rows))
    return sorted(crossing)

def _out_of_order(label, following, wrong, total):
    """The refusal of a file whose times do not follow each other, with the finding that kit/checks.py would make of it. It names rows by their place and quotes no value."""
    from . import checks
    said = "; ".join(f"{what} in {len(numbers)} of {total} rows" for what, numbers in wrong.items())
    return coded("future_data", f"At least one row has its {label} after its {following}. Information, decision, entry and exit must follow each other. "
                                "Correct the file and register it as a new version.",
                 [checks._finding("future_data", checks.BLOCKER, f"The times of the file do not follow each other, so something would be used before it was known: {said}.",
                                  "Correct the times if they are wrong. Otherwise decide only after the information was public and enter only after the decision. Take out the rows "
                                  "that cannot be corrected, say so in the brief, and register the file as a new version.",
                                  rows={what: sorted(numbers)[:checks.SHOWN] for what, numbers in wrong.items()}, counts={what: len(numbers) for what, numbers in wrong.items()})])

def _periods(root, columns, rule):
    """The holding periods in this file that an installed method declares. The split may come before the work order."""
    found = []
    for settings in methods.settings_files(root) if rule["kind"] == "chronological" else ():
        periods = _interval_columns(settings) if isinstance(settings, dict) else None
        if periods and rule["date_column"] in periods and set(periods) <= set(columns) and periods not in found:
            found.append(periods)
    return found

def _keep(rows, intervals):
    left_out = {item["source_row"] for item in (intervals or {}).get("purged", ())}
    return [row for number, row in enumerate(rows, 1) if number not in left_out]

def _left_out(columns, rows, rule, entry_column):
    """The holding periods of this file and the rows that are open across the cutoff, for the split record. None if it states no period.

    It is the custodian's own rule. A file may be split by another day than the end, such as the decision. Then a training row could hold an
    outcome from after the cutoff, so the time from that day to each end counts as a holding period too.
    """
    from . import custody
    if rule["kind"] != "chronological":
        return None
    periods, crossing = custody._left_out(columns, rows, rule, entry_column)
    # Such a row would put one outcome on both sides, so it is on neither. Naming it by its place shows no value.
    return {"columns": [list(pair) for pair in periods], "rule": "start <= cutoff < end",
            "purged": [{"source_row": number, "reason": "The holding period crosses the cutoff."} for number in crossing]} if periods else None

def _record_split(db, catalog, identifier, rule, entry_column=None):
    from . import custody, gate
    gate.rows(identifier)
    if identifier not in catalog:
        raise coded("dataset_unknown", f"Unknown dataset ID: {identifier}.")
    source = metadata(identifier, catalog[identifier])
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        existing = split_record(db, identifier)
        if existing:
            _trainable(identifier, existing)
            if existing["source"] != source or existing["rule"] != rule:
                raise coded("split_recorded", "This snapshot already has an immutable split. Use its recorded rule and source.")
            return existing
        columns, rows = snapshot(catalog, identifier)
        record = {"source": source, "rule": rule, "created": now(), "partitions": {}}
        receipt = custody.of(catalog[identifier])
        # The custodian divided the file already, so every row here is a training row and the held-out ones are known by their digest only.
        intervals, kept = custody.division(receipt, rows, rule) if receipt else (_left_out(columns, rows, rule, entry_column), None)
        if intervals:
            record["intervals"] = intervals
        grouped = {"training": rows, "holdout": None} if receipt else _divide(columns, _keep(rows, intervals), rule)
        exposure.update_lineage(db)
        first, own = exposure.add_lineage(db, record, rows)
        if first and not _divided_later(db, identifier, record, own, first):
            column = "date_column" if rule["kind"] == "chronological" else "user_column"
            # Compare the split columns by content: renaming one does not make a new rule.
            if ({**rule, column: own[rule[column]]} != {**first["rule"], column: first["columns"].get(first["rule"].get(column))}
                    and rule != first["rule"]):
                same = ", ".join(f"{name}={value}" for name, value in first["rule"].items() if name != "kind")
                raise coded("same_data", gate.about_other(first["source"]["dataset_id"],
                                         f"{identifier} holds the same data as {first['source']['dataset_id']}, which already has a split. "
                                         f"The same data keeps one split under every dataset ID, so that no study trains on held-out rows. Use {same}. For a later training_through, "
                                         "register the file under a new ID with replaces. That is possible while nobody opened a holdout of this data."))
        for role, selected in grouped.items():
            record["partitions"][role] = _partition(source, rule, role, selected) if selected is not None else {
                "partition_id": _partition_id(source, rule, role, kept["sha256"]), **kept}
        # The holdout is sealed: its digest pins the rows, and the rows stay out of the journal until the freeze.
        _store_rows(db, record["partitions"]["training"], encode(grouped["training"]))
        db.db.execute("INSERT INTO dataset_splits VALUES (?, ?)", (identifier, encode(record)))
    return record

def _divided_later(db, identifier, record, own, first):
    """Whether data that a person registered again, as the replacement of an earlier ID, may have another cutoff than the first one: no earlier one than under any ID, and only while no holdout of it was opened.

    The rows between the cutoffs become training rows, and the ones after the last cutoff stay unseen. So a holdout that somebody looked into can be
    given up for a shorter one. Nothing is changed: the earlier split stays as it is, and only one ID of the same data can open its holdout.
    """
    from . import register
    if (register.recorded(identifier) or {}).get("replaces") not in exposure.aliases(db, identifier):
        return False
    rule, others = record["rule"], [split_record(db, name) for name in exposure.aliases(db, identifier)]
    if any(name in one for name in ("custody",) for one in (record["source"], first["source"])) or rule["kind"] != "chronological":
        return False
    return (own[rule["date_column"]] == first["columns"].get(first["rule"].get("date_column")) and not any(frozen_training(db, name) for name in exposure.aliases(db, identifier))
            and all(one and "training" in one["partitions"] and one["rule"]["training_through"] <= rule["training_through"] for one in others))

def _partition_id(source, rule, role, fingerprint):
    return digest({"source": source, "rule": rule, "role": role, "sha256": fingerprint})

def _partition(source, rule, role, rows):
    fingerprint = digest(rows)
    return {"partition_id": _partition_id(source, rule, role, fingerprint), "sha256": fingerprint, "row_count": len(rows),
            **({"session_count": len({row[rule["date_column"]] for row in rows})} if rule["kind"] == "chronological" else {})}

def _store_rows(db, partition, text):
    """``text`` are the encoded rows. Encoding takes long for a large table, so it is done before the journal is locked where it can be."""
    db.db.execute("INSERT INTO dataset_partitions VALUES (?, ?)", (partition["partition_id"], text))

def split(db, catalog, identifier, date_column, cutoff, entry_column=None):
    """``entry_column`` names the day on which a holding period starts, when it has none of the usual names."""
    session_date(cutoff)
    return _record_split(db, catalog, identifier, {"kind": "chronological", "date_column": date_column, "training_through": cutoff}, entry_column)


def split_users(db, catalog, identifier, user_column, training_percent):
    with scope.guard(scope.folder(db), "split-dataset", dataset_id=identifier):
        scope.check_split("user_hash")
    if not isinstance(user_column, str) or not user_column.strip():
        raise coded("request_invalid", "Specify a user column.")
    if isinstance(training_percent, bool) or not isinstance(training_percent, int) or not 1 <= training_percent <= 99:
        raise coded("request_invalid", "Training percent must be an integer from 1 to 99.")
    return _record_split(db, catalog, identifier, {"kind": "user_hash", "user_column": user_column, "training_percent": training_percent})

def split_record(db, identifier):
    match = db.db.execute("SELECT record FROM dataset_splits WHERE dataset_id=?", (identifier,)).fetchone()
    return loads(match["record"]) if match else None

def _trainable(identifier, record):
    if "training" not in record["partitions"]:
        raise coded("dataset_used", f"{identifier} was recorded as the data of a confirmation, so it has no training part. Use other data for a new study.")

def _registered(catalog, identifier, kind):
    entry = catalog.get(identifier)
    if entry is None or entry["kind"] != kind:
        raise coded("dataset_unknown", f"Unknown {kind} dataset ID: {identifier}.")
    return entry

def require_registered(catalog, identifiers):
    """Every named input of a study exists and is of its kind. ``identifiers`` follow ``KINDS``, and None names no input."""
    for kind, identifier in zip(KINDS, identifiers):
        if identifier is not None:
            _registered(catalog, identifier, kind)

def require_split(db, catalog, identifier, kind):
    entry = _registered(catalog, identifier, kind)
    record = split_record(db, identifier)
    if record is None:
        raise coded("split_missing", f"Record a dataset split before analysis: {identifier}.")
    if record["source"] != metadata(identifier, entry):
        raise coded("dataset_changed", f"Registered snapshot metadata changed after splitting {identifier}. Use a new dataset ID.")
    _trainable(identifier, record)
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
        raise coded("record_unreadable", "The recorded dataset partition is unavailable. If this is a holdout, freeze the training run again to open it.")
    rows = loads(match["rows"])
    if digest(rows) != partition["sha256"]:
        raise coded("record_changed", "The recorded dataset partition hash does not match.")
    return rows

def _stored(db, partition):
    return db.db.execute("SELECT 1 FROM dataset_partitions WHERE id=?", (partition["partition_id"],)).fetchone() is not None

def _open_rows(catalog, record, frozen):
    """Read the original file once and return the holdout that the split pinned. A custodian gives it out for exactly this ``frozen`` design."""
    from . import custody
    identifier = record["source"]["dataset_id"]
    if "custody" in catalog[identifier]:
        held = read_csv(custody.custody_rows(catalog[identifier], frozen), identifier)[1]
        if digest(held) != record["partitions"]["holdout"]["sha256"]:
            raise custody.CustodyError("The released rows are not the recorded holdout.")
        return held
    columns, rows = snapshot(catalog, identifier)
    held = _divide(columns, _keep(rows, record.get("intervals")), record["rule"])["holdout"]
    if digest(held) != record["partitions"]["holdout"]["sha256"]:
        raise coded("dataset_changed", "The file no longer gives the recorded holdout.")
    return held

def _misses_periods(db, catalog, record, method):
    """Whether a split recorded without the holding periods of this method has rows open across its cutoff. ``method`` is that of a brief."""
    stated = _interval_columns(method)
    if _crosses(db, catalog, record, stated):
        return True
    # A brief can name other columns than the reviewed settings of a private method, and the split may come from a program without its settings.
    reviewed = _interval_columns(methods.reviewed_settings(method.get("module")) or {})
    if reviewed in (None, stated) or "training" not in record["partitions"] or not _stored(db, record["partitions"]["training"]):
        return False
    return set(reviewed) <= set(_partition_rows(db, record["partitions"]["training"])[0]) and _crosses(db, catalog, record, reviewed)

def _crosses(db, catalog, record, periods):
    """Whether a split recorded without these holding periods has rows open across its cutoff."""
    day, checked = record["rule"].get("date_column"), record.get("intervals", {}).get("columns", ())
    # Split by an earlier day than the end, a training row could hold an outcome from after the cutoff.
    late = [day, periods[1]] if periods and day and periods[1] != day else None
    if periods is None or list(periods) in checked and (late is None or late in checked):
        return False
    if "custody" in record["source"] and not _stored(db, record["partitions"]["holdout"]):
        return True  # The custodian did not check these holding periods, and nobody here can.
    if all(_stored(db, part) for part in record["partitions"].values()):
        rows = [row for part in record["partitions"].values() for row in _partition_rows(db, part)]
    else:
        rows = _snapshot(catalog, record["source"]["dataset_id"])[1]
    cutoff = record["rule"]["training_through"]
    if late and set(late) <= set(rows[0]) and any(row[day] <= cutoff < _moment(row[periods[1]].strip())[0].isoformat() for row in rows):
        return True
    return set(periods) <= set(rows[0]) and bool(_crossing(list(rows[0]), rows, [periods], cutoff))

def require_intervals(db, catalog, method, record):
    if _misses_periods(db, catalog, record, method):
        raise coded("holding_periods_unchecked", f"The split of {record['source']['dataset_id']} was recorded without checking holding periods, and some of them "
                                                 "cross its cutoff. Register the same file under a new dataset ID and record the same split, with entry_column if the "
                                                 "start of a holding period has a name of its own. The rows that cross will be left out and listed.")

def frozen_alias(db, catalog, identifier, method):
    """Another dataset ID with the same data whose training choices are frozen, or None. Link old splits first."""
    for other in exposure.aliases(db, identifier):
        if frozen_training(db, other) is None:
            continue
        record = split_record(db, other)
        # A split that holding periods made unusable is replaced under a new ID, unless its holdout was already used.
        replaced = _misses_periods(db, catalog, record, method) and not any(
            loads(row["input"]).get("rows") for row in db.db.execute(
                "SELECT input FROM runs WHERE action='study' AND instr(input, ?)", (record["partitions"]["holdout"]["partition_id"],)))
        if not replaced:
            return other
    return None

class Sealed(ValueError):
    """The rows of these datasets are with a custodian who has not given them out. ``frozen`` is what they have to be given out for."""
    code = "waiting_for_custodian"

    def __init__(self, identifiers, frozen):
        self.identifiers, self.frozen = identifiers, frozen
        super().__init__("The custodian has not released the holdout yet, so nothing was opened.")

def _read_ahead(db, provenance, receipt, frozen, method, order, load_catalog, decision):
    """Everything about the holdouts that takes long, worked out before the journal is locked, so that other processes need not wait for it.

    It decides nothing. The transaction asks every question again and takes from here only what belongs to a digest that it finds in the journal
    itself. Whatever is missing here, or refused, is read there, where the refusal has its words. Only a decision that stands reads a holdout.
    """
    found = {"rows": {}, "texts": {}, "keys": None, "periods": set()}
    records = {kind: split_record(db, item["dataset_id"]) for kind, item in provenance.items()}
    if any(not record or record["partitions"]["training"]["partition_id"] != provenance[kind]["partition_id"]
           or frozen_training(db, provenance[kind]["dataset_id"]) not in (None, receipt) for kind, record in records.items()):
        return found
    closed = [record for record in records.values() if not _stored(db, record["partitions"]["holdout"])]
    first = [record for record in records.values() if frozen_training(db, record["source"]["dataset_id"]) is None]
    if not first and not closed:
        return found
    if decision:
        decision.made()
    try:
        catalog = load_catalog()
        if any(name not in catalog or metadata(name, catalog[name]) != record["source"] for record in records.values() for name in (record["source"]["dataset_id"],)):
            return found
        if any(frozen_alias(db, catalog, record["source"]["dataset_id"], method) for record in first):
            return found
        for record in closed:
            name = record["partitions"]["holdout"]["partition_id"]
            found["rows"][name] = _open_rows(catalog, record, frozen)
            found["texts"][name] = encode(found["rows"][name])
        for record in first:
            if "custody" not in record["source"] and not _misses_periods(db, catalog, record, method):
                found["periods"].add(digest(record))
        if decision:
            rows = {kind: found["rows"].get(part["partition_id"]) or _partition_rows(db, part) for kind, part in ((kind, record["partitions"]["holdout"]) for kind, record in records.items())}
            found["keys"] = [record["partitions"]["holdout"]["partition_id"] for record in records.values()], exposure._keys(_parts(records, rows), order), decision.stops(records, rows)
    except (OSError, ValueError, KeyError):
        pass
    return found

def freeze_training(db, run, load_catalog, *, decision=None):
    """Pin the training choices and open every holdout together, or do neither.

    ``decision`` is the second decision of a person, see kit/readiness.py. It is asked before a holdout is read, and twice inside the one
    transaction: ``made()`` again, because something can have changed, and ``accepts(exposure, stops)`` before a row of the holdout is kept. What the first
    returns is recorded with the freeze, with the findings that the second returns.
    """
    from . import approval, custody, gate
    if run["action"] != "study" or run["status"] != "ok":
        raise coded("study_required", "Freeze choices from a successful training study run.")
    provenance = run["output"].get("input_provenance", {})
    if not provenance or any(item.get("role") != "training" for item in provenance.values()):
        raise coded("study_required", "Freeze choices from a successful split training study run.")
    gate.release_freeze(run["id"])
    partition_ids = {kind: item["partition_id"] for kind, item in provenance.items()}
    receipt = {"training_run_id": run["id"], "order_id": run["parent"], "training_partitions": partition_ids,
               "training_output_sha256": digest(run["output"])}
    order = (db.get(run["parent"])["output"] or {}) if run["parent"] else {}
    method = (order.get("approved") or {}).get("analysis_method") or {}
    looked, frozen = None, {**receipt, "design_sha256": approval.design_sha256(order.get("approved") or {})}
    with db.db:
        exposure.update_lineage(db)
    ahead = _read_ahead(db, provenance, receipt, frozen, method, order, load_catalog, decision)
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        exposure.update_lineage(db)
        records, first, closed = [], [], []
        for item in provenance.values():
            identifier = item["dataset_id"]
            record = split_record(db, identifier)
            if not record or record["partitions"]["training"]["partition_id"] != item["partition_id"]:
                raise coded("training_changed", "A training input no longer matches its recorded partition.")
            previous = frozen_training(db, identifier)
            if previous is not None and previous != receipt:
                if decision:
                    decision.made()  # It refuses with this reason and every other one.
                raise coded("already_frozen", f"Training choices for {identifier} are already frozen.")
            records.append(record)
            first += [record] if previous is None else []
            closed += [record] if not _stored(db, record["partitions"]["holdout"]) else []
        new_freeze = len(first) == len(records)
        decided = decision.made() if decision and (first or closed) else None
        catalog = load_catalog() if first or closed else {}
        # Check every input before reading any holdout, and read every holdout before writing any.
        for record in records if first or closed else ():
            identifier = record["source"]["dataset_id"]
            if identifier not in catalog or metadata(identifier, catalog[identifier]) != record["source"]:
                raise coded("dataset_changed", f"The registry entry of {identifier} changed after its split. Its hash, version, source, kind and evidence "
                                               "label must stay the same. Nothing was frozen and every holdout is still sealed. Put the entry back, then freeze again.")
        for record in first:
            if other := frozen_alias(db, catalog, record["source"]["dataset_id"], method):
                raise coded("already_frozen", gate.about_other(other, f"Training choices for this data are already frozen under dataset {other}. "
                                                                      "Another dataset ID does not reopen them."))
        opened, waiting = {}, []
        for record in closed:
            name = record["partitions"]["holdout"]["partition_id"]
            try:
                opened[name] = ahead["rows"][name] if name in ahead["rows"] else _open_rows(catalog, record, frozen)
            except custody.NotReleased:
                waiting.append(record["source"]["dataset_id"])
            except custody.CustodyError:
                raise  # It says what is wrong and quotes no row.
            except (OSError, ValueError, KeyError):
                raise coded("dataset_changed", f"The data file of {record['source']['dataset_id']} is missing or has changed. Nothing was frozen and every "
                                               "holdout is still sealed. Put the original file back, then freeze again.") from None
        if waiting:
            raise Sealed(waiting, frozen)
        for record in first:
            if digest(record) not in ahead["periods"]:
                require_intervals(db, catalog, method, record)
        for name, rows in opened.items():
            _store_rows(db, {"partition_id": name}, ahead["texts"].get(name) or encode(rows))
        if decided is not None:
            # Whether the holdout is new can only be told from its rows. Nothing of it is kept if this decides against opening.
            parts = [record["partitions"]["holdout"] for record in records]
            known = ahead["keys"] and ahead["keys"][0] == [part["partition_id"] for part in parts]
            held = {kind: opened.get(part["partition_id"]) or ([] if known else _partition_rows(db, part)) for kind, part in zip(provenance, parts)}
            looked = compare(db, dict(zip(provenance, records)), held, "holdout", order=order, keys=ahead["keys"][1] if known else None)
            findings = decision.accepts(looked, ahead["keys"][2] if known else decision.stops(dict(zip(provenance, records)), held))
            _event(db, run["id"], "holdout_opening", {**decided, "findings": findings, "exposure": looked, "receipt_sha256": digest(receipt)})
        for record in records:
            db.db.execute("INSERT OR IGNORE INTO dataset_freezes VALUES (?, ?)", (record["source"]["dataset_id"], encode(receipt)))
        if new_freeze:
            # Preserve the ordering of new freezes without changing historical receipts.
            _event(db, run["id"], "training_frozen", {"receipt_sha256": digest(receipt)})
    named = dict(zip(provenance, records))
    held = {kind: partition_rows(db, record["partitions"]["holdout"]) for kind, record in named.items()}
    # Say now whether the holdout is new, before the researcher spends it. The study asks again and records its look.
    looked = looked or compare(db, named, held, "holdout", order=order)
    if new_freeze:
        db.event(run["id"], "holdout_checked", looked)
    return {**receipt, "exposure": looked}

def _event(db, run_id, kind, details):
    """An event inside the caller's transaction."""
    db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)", (now(), run_id, kind, encode(clean(details))))

def frozen_orders(db, order_id):
    """{dataset ID: freeze receipt} of the training run that was frozen for a work order."""
    found = {row["dataset_id"]: loads(row["receipt"]) for row in db.db.execute("SELECT dataset_id, receipt FROM dataset_freezes").fetchall()}
    return {name: receipt for name, receipt in found.items() if receipt.get("order_id") == order_id}

def confirmation_holder(db, order_id, run_id=None):
    """(study, whether it was given its rows) that keeps every other study from the one confirmation of a design, or None.

    A study that failed before its rows were opened used nothing. One whose process is gone used nothing either, and where nobody can see
    that, a person can say so with ``release_confirmation``.
    """
    from . import attempts
    found = db.db.execute("SELECT e.run_id, e.kind='holdout_opened' FROM events e JOIN runs r ON r.id=e.run_id WHERE r.parent=? AND e.run_id IS NOT ? AND "
                          "(e.kind='confirmation_claimed' OR e.kind='holdout_opened' AND json_extract(e.details, '$.partition')='confirmation') ORDER BY e.kind='holdout_opened' DESC, e.seq",
                          (order_id, run_id)).fetchall()
    return next(((other, bool(given)) for other, given in found if given or attempts.running(db, other) and not _released(db, other)), None)

def _claim(db, order_id, run_id, decide):
    """One study at a time may use the one confirmation of a design. ``decide`` asks once more whether the data may be used, because an objection, another
    attempt or a warning can have come in since. It refuses by raising."""
    if holder := confirmation_holder(db, order_id, run_id):
        if holder[1]:
            raise coded("confirmation_used", "This data was not used. This frozen design had its one confirmation already.")
        raise coded("confirmation_running", f"This data was not used. {in_use(holder[0])}")
    decide()
    _event(db, run_id, "confirmation_claimed", {"order_id": order_id})

def in_use(run_id):
    return (f"Another study is using the one confirmation of this design right now: {run_id}. Look at its result. If it stopped on another computer and nobody saw a result, "
            f"a person can say so with run.py release-confirmation {run_id}.")

def _released(db, run_id):
    return db.db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='confirmation_released'", (run_id,)).fetchone() is not None

def require_claim(db, run_id):
    """Refuse a study whose claim a person released: it was said to have stopped, and another one may be using the confirmation by now."""
    if _released(db, run_id):
        raise coded("confirmation_not_claimed", "A person recorded that this study had stopped, so it no longer holds the confirmation of this design. It gives no result.")

def open_confirmation(db, run_id, details):
    """Record that the rows go to the calculation now. In one transaction with the claim, so a release comes either before it or not at all."""
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        require_claim(db, run_id)
        _event(db, run_id, "holdout_opened", {**details, "partition": "confirmation"})

def release_confirmation(state, run_id, by, note):
    """Record that a person says a confirmation study stopped before anybody saw a result, so that the design can still have its one confirmation.

    It is for a study whose process nobody here can examine, as on another computer. It never frees data whose rows were given out: the
    journal and the exposure register both say whether they were, and the word of a person does not outweigh them.
    """
    from . import attempts, gate
    person = attempts._person(by, note)
    gate.record(run_id)

    def add(db):
        claim = db.db.execute("SELECT r.status, r.parent FROM events e JOIN runs r ON r.id=e.run_id WHERE e.run_id=? AND e.kind='confirmation_claimed'", (run_id,)).fetchone()
        if claim is None:
            raise coded("confirmation_not_claimed", "This is no study that holds the confirmation of a design. Nothing was released. Take the run ID from the refusal.")
        if (db.db.execute("SELECT 1 FROM events WHERE run_id=? AND kind='holdout_opened'", (run_id,)).fetchone()
                or db.db.execute("SELECT 1 FROM runs WHERE id=? AND json_array_length(input, '$.rows') > 0", (run_id,)).fetchone() or exposure.looked(db, run_id)):
            raise coded("confirmation_used", "The rows of this confirmation were given out, so it stays used, whether or not anybody saw a result. Nothing was released.")
        if claim[0] != "running" or _released(db, run_id):
            raise coded("confirmation_not_claimed", "This study no longer holds the confirmation of its design. Nothing had to be released.")
        if attempts.alive(db, run_id):
            raise coded("confirmation_running", "The process of this study is still running on this computer. Nothing was released. Wait for its result, or stop it first.")
        _event(db, run_id, "confirmation_released", {"order_id": claim[1], **person})
        attempts.stopped(db, run_id, person)
        return {"released": run_id, "order_id": claim[1], **person, "verification": attempts.UNVERIFIED,
                "next_action": "Ask check-study with the later dataset again. The study that stopped stays on record as an attempt."}
    return attempts._write(state, add)

def record_confirmation(db, catalog, identifier, rule, order_id, run_id, decide):
    """Pin the rows of a dataset as the confirmation of one frozen design. It has no training part, and its rule is the one of the training data.

    kit/readiness.py decides before this whether the data may be used. Two studies can pass there together, so the one use is claimed here, and ``decide`` is
    that question again.
    """
    from . import gate
    gate.rows(identifier)
    source = metadata(identifier, catalog[identifier])
    # Everything about the rows is worked out before the journal is locked. The file is pinned by its hash, so nothing of it can change until then.
    rows = [row for _, row in sorted(((session_date(row[rule["date_column"]]), row) for row in snapshot(catalog, identifier)[1]), key=lambda item: item[0])]
    partition, text, prints = _partition(source, rule, "confirmation", rows), encode(rows), exposure.fingerprints(rows, rule["date_column"])
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        _claim(db, order_id, run_id, decide)
        record = {"source": source, "rule": rule, "created": now(), "confirms": order_id, "partitions": {"confirmation": partition}}
        if existing := split_record(db, identifier):
            if {**existing, "created": None} != {**record, "created": None}:
                raise coded("dataset_used", f"{identifier} already has a split or confirms another design, so it is no new data for this one. Register data that nobody has used.")
            return existing
        exposure.update_lineage(db)
        first, _ = exposure.add_lineage(db, record, rows, prints)
        if first and (used := touched(db, exposure.aliases(db, identifier))):
            raise coded("dataset_used", gate.about_other(used, f"{identifier} holds the same data as {used}, which was used before. "
                                                         "Another dataset ID does not make it new."))
        _store_rows(db, partition, text)
        db.db.execute("INSERT INTO dataset_splits VALUES (?, ?)", (identifier, encode(record)))
    return record

def touched(db, names):
    """The first of these datasets that a study was given, whose training was frozen or that confirms a design, or None. A split alone shows nobody a row."""
    for name in names:
        if ((split_record(db, name) or {}).get("confirms") or frozen_training(db, name)
                or db.db.execute("SELECT 1 FROM runs WHERE action='study' AND CASE WHEN json_valid(input) THEN json_extract(input,'$.input_provenance.observations.dataset_id')=? "
                                 "ELSE 1 END", (name,)).fetchone()):
            return name
    return None

def _parts(records, rows):
    return {kind: (rows[kind], record["rule"].get("date_column")) for kind, record in records.items()}

def compare(db, records, rows, role, *, look=None, order=None, keys=None):
    """Compare a study's inputs with every earlier look. A study, given with ``look``, stops without the register. Only a question ahead of one is told "unknown"."""
    try:
        return exposure.check(db, records["observations"]["source"]["dataset_id"], role, _parts(records, rows), look=look, order=order, keys=keys)
    except exposure.Unavailable as problem:
        if look is None:
            return exposure.unknown(problem)
        raise exposure.Unavailable(exposure.for_training(problem)) if role == "training" else problem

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
    # The rows of a confirmation were given out when it was recorded.
    opened = {record["source"]["sha256"] for name, record in splits.items()
              if "training" not in record["partitions"] or any(frozen_training(db, other) for other in (name, *exposure.aliases(db, name)))}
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
                raise coded("holdout_rows_exposed", f"{path} holds rows of {name}, whose holdout is still sealed. Saving it with this change would show "
                                                    "held-out rows. Leave it out and give the tests a small example file of their own.")

def frozen_training(db, identifier):
    match = db.db.execute("SELECT receipt FROM dataset_freezes WHERE dataset_id=?", (identifier,)).fetchone()
    return loads(match["receipt"]) if match else None

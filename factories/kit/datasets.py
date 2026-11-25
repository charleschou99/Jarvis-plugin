"""Resolve server-configured CSV snapshots and hash the bytes consumed by the study."""
import csv
from hashlib import sha256
import io
import os
from pathlib import Path
import re

from kit.store import read


KINDS = ("observations", "ledger", "marks")
EXAMPLES = {
    "synthetic-index-events": ("observations", "index-events.csv",
                               "c02197f441197418149c66c8d9160b1655e0091290447b31f9110bb380220968"),
    "synthetic-equity-events": ("observations", "equity-events.csv",
                                "92c061b6829a1ddc404ceee904832d80135900b7c4153c6a2bf0eb9de9d3383d"),
    "synthetic-ledger": ("ledger", "ledger.csv",
                         "878f11113d24d00d73846405b03b53231c75d456eb62046866bbc787a77c1009"),
    "synthetic-marks": ("marks", "marks.csv",
                        "5ac4638154091928232224e6f7c46cdf973f57cb2f1f8ce53603e29d140d937a"),
}


def registry(root):
    datasets = {}
    for identifier, (kind, filename, fingerprint) in EXAMPLES.items():
        path = root / "examples" / filename
        datasets[identifier] = {"kind": kind, "path": path, "source": f"Jarvis bundled example/{filename}",
                                "version": "1", "sha256": fingerprint,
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
        fields = {"kind", "path", "source", "version", "sha256"}
        if (not isinstance(entry, dict) or set(entry) != fields
                or not all(isinstance(entry[field], str) and entry[field].strip() for field in fields)
                or entry["kind"] not in KINDS or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            raise ValueError(f"Invalid snapshot metadata for dataset {identifier}.")
        datasets[identifier] = {**entry, "path": manifest.parent / entry["path"],
                                "evidence": "operator_registered"}
    return datasets


def metadata(identifier, entry):
    return {"dataset_id": identifier, **{key: value for key, value in entry.items() if key != "path"}}


def parse_rows(content, label):
    with io.TextIOWrapper(io.BytesIO(content), encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError(f"Missing or duplicate CSV headers in {label}.")
        rows = []
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"CSV row ending on line {reader.line_num} in {label} has an unexpected column count.")
            rows.append(row)
        return rows


def snapshot(registry, identifier, kind):
    entry = registry.get(identifier)
    if entry is None or entry["kind"] != kind:
        raise ValueError(f"Unknown {kind} dataset ID: {identifier}.")
    content = entry["path"].read_bytes()
    if entry["evidence"] == "synthetic":
        # Git may check out bundled CSVs with CRLF. Pin the LF representation.
        content = content.replace(b"\r\n", b"\n")
    if sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError(f"Snapshot hash mismatch for dataset {identifier}.")
    return parse_rows(content, identifier), metadata(identifier, entry)


def unregistered(path, kind, source):
    content = path.read_bytes()
    return parse_rows(content, kind), {"kind": kind, "source": source, "evidence": "unverified",
                                       "version": None, "sha256": sha256(content).hexdigest()}

"""Writes a Qlib binary store from a panel CSV. Standard library and numpy.

Layout read by qlib.data.storage.file_storage: calendars/day.txt, instruments/all.txt and
features/<instrument in lower case>/<field>.day.bin, where each .bin is little-endian float32:
first the calendar position of the first value, then one value per calendar day.
"""
import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path

import numpy as np

FIELDS = ("open", "high", "low", "close", "volume", "quote_volume")
TRAIN_LAST_DATE = "2024-12-31"


class StoreError(ValueError):
    pass


def _day(text):
    day = dt.date.fromisoformat(text)
    if day.isoformat() != text:
        raise ValueError(text)
    return day


def _read_panel(panel_csv):
    rows, digest = {}, hashlib.sha256(Path(panel_csv).read_bytes()).hexdigest()
    with open(panel_csv, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        missing = {"date", "instrument", *FIELDS} - set(reader.fieldnames or ())
        if missing:
            raise StoreError(f"panel has no column {sorted(missing)}")
        for number, row in enumerate(reader, 2):
            name = row["instrument"]
            if not re.fullmatch(r"\w+", name):
                raise StoreError(f"line {number}: bad instrument name {name!r}")
            try:
                day, values = _day(row["date"]), [float(row[f]) for f in FIELDS]
            except (TypeError, ValueError):
                raise StoreError(f"line {number}: unreadable date or number") from None
            if not all(math.isfinite(v) for v in values) or min(values[:4]) <= 0 or min(values[4:]) < 0:
                raise StoreError(f"line {number}: a price is not above 0 or a volume is below 0")
            if day in rows.setdefault(name, {}):
                raise StoreError(f"line {number}: {name} appears twice on {day}")
            rows[name][day] = values
    if not rows:
        raise StoreError("panel is empty")
    if len({name.lower() for name in rows}) != len(rows):
        raise StoreError("two instruments differ only in upper and lower case")
    return rows, digest


def build(panel_csv, folder):
    """Write the store and return its description. Refuses a folder that already holds anything."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        raise StoreError(f"{folder} is not empty; build into a new folder")
    rows, digest = _read_panel(panel_csv)
    first = min(min(days) for days in rows.values())
    last = max(max(days) for days in rows.values())
    calendar = [first + dt.timedelta(n) for n in range((last - first).days + 1)]
    for part in ("calendars", "instruments", "features"):
        (folder / part).mkdir(parents=True, exist_ok=True)
    listing = []
    for name in sorted(rows):
        days = rows[name]
        start, end = min(days), max(days)
        # A missing day stays NaN; nothing is carried forward.
        table = np.full(((end - start).days + 1, len(FIELDS)), np.nan, dtype="<f4")
        for day, values in days.items():
            table[(day - start).days] = values
        target = folder / "features" / name.lower()
        target.mkdir()
        for column, field in enumerate(FIELDS):
            head = np.array([(start - first).days], dtype="<f4")
            (target / f"{field}.day.bin").write_bytes(head.tobytes() + table[:, column].tobytes())
        listing.append(f"{name}\t{start}\t{end}\n")
    (folder / "instruments" / "all.txt").write_text("".join(listing), encoding="utf-8", newline="\n")
    about = {
        "panel_sha256": digest,
        "first_date": str(first),
        "last_date": str(last),
        "instruments": len(rows),
        "rows": sum(len(d) for d in rows.values()),
    }
    (folder / "store.json").write_text(json.dumps(about, sort_keys=True), encoding="utf-8", newline="\n")
    # Written last: a store without a calendar is an unfinished build and is refused.
    text = "".join(f"{day}\n" for day in calendar)
    (folder / "calendars" / "day.txt").write_text(text, encoding="utf-8", newline="\n")
    return about


def calendar(folder):
    path = Path(folder) / "calendars" / "day.txt"
    if not path.is_file():
        raise StoreError(f"{folder} is not a finished store")
    days = [_day(line) for line in path.read_text(encoding="utf-8").split()]
    if not days or any(b - a != dt.timedelta(1) for a, b in zip(days, days[1:])):
        raise StoreError("the calendar is not a run of consecutive days")
    return days


def instruments(folder):
    lines = (Path(folder) / "instruments" / "all.txt").read_text(encoding="utf-8").splitlines()
    return [line.split("\t")[0] for line in lines]


def inspect(folder):
    """Return (calendar, sha256 of every file) after checking no value lies outside the calendar."""
    folder = Path(folder)
    days = calendar(folder)
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        content = path.read_bytes()
        name = path.relative_to(folder).as_posix()
        if path.suffix == ".bin":
            values = np.frombuffer(content, dtype="<f4")
            if values.size < 2 or values[0] < 0 or values[0] + values.size - 1 > len(days):
                raise StoreError(f"{name} holds values outside the calendar")
        digest.update(f"{name}\0{len(content)}\0".encode())
        digest.update(content)
    return days, digest.hexdigest()


def require_training_only(days):
    if str(days[-1]) > TRAIN_LAST_DATE:
        raise StoreError(f"the store holds dates after {TRAIN_LAST_DATE}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python -m lab.store PANEL_CSV NEW_FOLDER")
    print(json.dumps(build(*sys.argv[1:])))

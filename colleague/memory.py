"""Append-only daily memory for an offline colleague preview."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

from kit import gate
from kit.store import digest, encode

_DB = "colleague.sqlite3"
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS days (date TEXT PRIMARY KEY, input_sha256 TEXT NOT NULL, "
    "input TEXT NOT NULL, receipt TEXT NOT NULL)"
)


def append(state: Path, day: dict, decide: Callable) -> dict:
    directory = _guard(state)
    if not directory.is_dir():
        raise ValueError("state must be an existing directory.")
    day_date, payload, fingerprint = _iso_day(day), encode(day), digest(day)
    with closing(_connect(directory / _DB)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        return _write(db, day, day_date, payload, fingerprint, decide)


def latest(state: Path) -> dict | None:
    path = _guard(state) / _DB
    if not path.is_file():
        return None
    with closing(_connect(path)) as db:
        db.execute("PRAGMA query_only=ON")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='days'").fetchone():
            return None
        row = db.execute("SELECT receipt FROM days ORDER BY date DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None


def _write(db, day, day_date, payload, fingerprint, decide):
    db.execute(_SCHEMA)
    saved = db.execute("SELECT input_sha256, receipt FROM days WHERE date=?", (day_date,)).fetchone()
    if saved:
        if saved[0] != fingerprint:
            raise ValueError(f"Conflicting input for {day_date}.")
        return json.loads(saved[1])
    newest = db.execute("SELECT date, receipt FROM days ORDER BY date DESC LIMIT 1").fetchone()
    if newest is not None and day_date < newest[0]:
        raise ValueError(f"Out-of-order day {day_date}.")
    receipt = decide(json.loads(newest[1]) if newest else None, day)
    if not isinstance(receipt, dict) or receipt.get("date") != day_date:
        raise ValueError(f"Receipt date must match {day_date}.")
    stored = encode(receipt)
    db.execute(
        "INSERT INTO days(date, input_sha256, input, receipt) VALUES (?,?,?,?)",
        (day_date, fingerprint, payload, stored),
    )
    return json.loads(stored)


def _guard(state: Path) -> Path:
    path = Path(state).resolve()
    reserved = {"journal.sqlite3", "reviews.sqlite3", "profiles"}
    if (
        reserved.intersection(part.casefold() for part in path.parts)
        or any((path / name).exists() for name in reserved)
        or (path / _DB).is_symlink()
    ):
        raise ValueError("Refusing plugin journal, reviews, or profiles state.")
    return path


def _iso_day(day: dict) -> str:
    value = day.get("date") if isinstance(day, dict) else None
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Invalid ISO day.") from None
    return value


def _connect(path: Path) -> sqlite3.Connection:
    gate.unavailable("boundary:run_colleague_preview")
    return sqlite3.connect(path, timeout=30, isolation_level=None)

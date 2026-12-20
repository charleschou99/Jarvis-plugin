"""Local run evidence and a single append-only, transactional event journal."""
import hashlib
import json
import math
import os
import sqlite3
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic


def now():
    return datetime.now(timezone.utc).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def read(path):
    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError(f"Non-finite JSON number in {path}.")
        return value

    return json.loads(Path(path).read_text(encoding="utf-8-sig"),
                      parse_float=finite_float, parse_constant=finite_float)


settings = ContextVar("jarvis_settings")


def masked_values():
    return tuple(v for k, v in settings.get(os.environ).items()
                 if v and k.endswith(("_API_KEY", "_PUBLIC_KEY", "_SECRET_KEY")))


def clean(value, secrets=None):
    """Mask configured credentials in both local evidence and telemetry."""
    if secrets is None:
        secrets = masked_values()
    if isinstance(value, dict):
        return {k: clean(v, secrets) for k, v in value.items() if k != "reasoning_content"}
    if isinstance(value, list):
        return [clean(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
    return value


class Journal:
    def __init__(self, directory, *, timeout=None):
        self.timeout = timeout
        self.deadline = monotonic() + timeout if timeout is not None else None
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(directory / "journal.sqlite3", timeout=0.05 if timeout else 15)
        self.db.row_factory = sqlite3.Row
        try:
            self._wait(self.db.executescript, """
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, factory TEXT NOT NULL, action TEXT NOT NULL,
                created TEXT NOT NULL, parent TEXT, status TEXT NOT NULL,
                input TEXT NOT NULL, output TEXT, telemetry TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, at TEXT NOT NULL, run_id TEXT NOT NULL REFERENCES runs(id),
                kind TEXT NOT NULL, details TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trial_prompts (
                hash TEXT PRIMARY KEY, factory TEXT NOT NULL, task TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS dataset_splits (dataset_id TEXT PRIMARY KEY, record TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS dataset_partitions (id TEXT PRIMARY KEY, rows TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS dataset_freezes (dataset_id TEXT PRIMARY KEY, receipt TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outcome_index (run_id TEXT PRIMARY KEY, snapshot TEXT NOT NULL, evidence_sha256 TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS outcome_receipts (run_id TEXT PRIMARY KEY, source_sha256 TEXT NOT NULL);
            """)
            self.db.execute("PRAGMA foreign_keys=ON")
        except (sqlite3.Error, TimeoutError):
            self.db.close()
            raise

    def remaining(self):
        if self.deadline is None:
            return None
        seconds = self.deadline - monotonic()
        if seconds <= 0:
            raise TimeoutError(f"Approval timed out after {self.timeout} seconds")
        return seconds

    @classmethod
    def reader(cls, directory, *, snapshot=None):
        """Open an existing journal without creating or modifying any files."""
        instance = cls.__new__(cls)
        instance.timeout = instance.deadline = None
        if snapshot is not None:
            from .warm import memory_database
            instance.db = memory_database(snapshot)
            return instance
        instance.db = sqlite3.connect((Path(directory) / 'journal.sqlite3').resolve().as_uri() + '?mode=ro', uri=True)
        instance.db.row_factory = sqlite3.Row
        return instance

    def _wait(self, execute, *args):
        # SQLite counts requested sleeps, which can be much shorter than elapsed time on Windows.
        while True:
            self.remaining()
            try:
                return execute(*args)
            except sqlite3.OperationalError as exc:
                if self.deadline is None or exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise

    @contextmanager
    def write(self):
        """Budget all approval writes together, including lock acquisition before commit."""
        with self.db:
            if self.deadline is not None:
                self._wait(self.db.execute, "BEGIN EXCLUSIVE")
                self.remaining()
            yield
            self.remaining()

    def save_prompt(self, factory, task):
        key = task.get("prompt_sha256", task["case_sha256"])
        shown = json.dumps(task, ensure_ascii=False, indent=2)
        with self.db:
            self.db.execute("INSERT INTO trial_prompts VALUES (?,?,?) ON CONFLICT(hash) DO NOTHING",
                            (key, factory, shown))
            return self.db.execute("SELECT task FROM trial_prompts WHERE hash=?", (key,)).fetchone()["task"]

    def load_prompt(self, factory, key, required=True):
        row = self.db.execute("SELECT task FROM trial_prompts WHERE factory=? AND hash=?", (factory, key)).fetchone()
        if row is None:
            if required:
                raise ValueError("Unknown trial prompt. Use the same factory and --state as trial-prompt.")
            return None
        return json.loads(row["task"])

    def start(self, factory, action, parent, payload, telemetry):
        run_id = uuid.uuid4().hex
        with self.write():
            if parent:
                self.get(parent)
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                            (run_id, factory, action, now(), parent, "running", encode(clean(payload)), None, encode(telemetry)))
        return run_id

    def event(self, run_id, kind, details):
        with self.db:
            entry = self.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                                    (now(), run_id, kind, encode(clean(details))))
        return entry.lastrowid

    def finish(self, run_id, status, output, telemetry, checks):
        with self.write():
            self.db.execute("UPDATE runs SET status=?,output=?,telemetry=? WHERE id=?",
                            (status, encode(clean(output)), encode(clean(telemetry)), run_id))
            self.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                            (now(), run_id, "eval", encode(clean(checks))))
            issues = []
            if status == "failed":
                issues.append({"detector": "factory", "stage": checks["criteria"].split("/")[0],
                               "expected": "Operation satisfies its checks", "observed": output["error"],
                               "affected": "This run and its requested output", "status": "open"})
            if telemetry["status"] == "error":
                issues.append({"detector": "telemetry", "stage": "trace", "expected": "Trace delivery",
                               "observed": "Tracing initialization or export failed", "affected": "Trace evidence",
                               "status": "open"})
            self.db.executemany("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                                [(now(), run_id, "issue", encode(clean(item))) for item in issues])
            from . import outcomes
            outcomes.index_run(self, run_id)

    def contains(self, run_id):
        return self._wait(self.db.execute, "SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is not None

    def get(self, run_id):
        row = self._wait(self.db.execute, "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown run ID.")
        result = dict(row)
        for key in ("input", "output", "telemetry"):
            result[key] = json.loads(result[key]) if result[key] else None
        return result

    def entries(self, run_id=None):
        query = """SELECT e.*,r.factory,r.telemetry FROM events e JOIN runs r ON r.id=e.run_id"""
        rows = self.db.execute(query + (" WHERE e.run_id=?" if run_id else "") + " ORDER BY seq",
                               (run_id,) if run_id else ())
        for row in rows:
            record = dict(row)
            record["trace_id"] = json.loads(record.pop("telemetry")).get("trace_id")
            record["details"] = json.loads(record["details"])
            yield record

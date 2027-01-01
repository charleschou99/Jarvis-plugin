"""Research jobs: record a proposed formula, evaluate it on research days, and never evaluate or count it twice.

Adapted from proto/loop.py of the prototype. A job is a folder with ``ledger.jsonl`` and ``head.json``. Each line holds
the hash of the line before it and the head holds the length and last hash, so a changed or shortened ledger is noticed.
The ledger is the only store. Job IDs, operation IDs and counts are read from it, so nothing can drift from it.

An attempt is written before it is evaluated. One operating system lock covers each step that writes. It ends with the
process, so an attempt without a result under that lock was interrupted: it is closed as such and still counts.

A job can have a second ledger in ``activity``: pause, resume and stop, and what the background worker did. It has its own
lock, which is held for moments only, so that a stop is recorded while a calculation runs. An attempt is written while both
locks are held, so none can follow a stop.
A job can also search on the training part of a registered dataset. Then its first line holds ``study``, and ``lab/panel.py`` evaluates
its formulas instead of the evaluator of the host. Everything about counting, locks and records is the same.
Known limit: whoever rewrites a ledger and its head together, or deletes a job folder or its ``activity`` folder, is not noticed here.
Without ``activity`` a stopped job is open again.
"""
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import random
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

from kit import gate, identity, runtime
from kit.store import loads

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

ROOT = Path(__file__).resolve().parents[1]
MAX_ATTEMPTS, MAX_UNCOUNTED, MAX_OPEN = 10, 20, 5
MAX_STUDY = 50_000  # Every answer about a job repeats these settings.
TIMEOUT, WAIT = 900, 20
MAX_MINUTES, MAX_CALLS, MAX_CONTROLS = 1440, 500, 200
DEFAULT_MINUTES, DEFAULT_CALLS = 60, 60
# No step takes longer than this many seconds. A longer gap in the record means that the computer slept.
LONGEST_STEP = TIMEOUT + 300
LIMITS = {"objective": 500, "hypothesis": 1000, "formula": 1000, "operation_id": 128, "reason": 500}
YEARS = (2020, 2023)
# What lab/evaluate.py does with every formula, recorded with the job before any work.
PLAN = {"data": "Synthetic daily prices of crypto coins", "research_days": ["2020-01-01", "2023-12-29"], "later_days": "Never used or shown in a research job. The last positions are sold at the open of 2023-12-31",
        "portfolio": "Each day the 6 coins with the highest values, equal weights", "benchmark": "All eligible coins with a price, equal weights, the same for every formula", "cost_per_traded_value": 0.001}
# What may leave the evaluator. Anything else in its answer is dropped.
METRICS = ("n_days", "mean_excess_net_pp", "t_stat", "t_stat_careful", "beta", "alpha_pp", "alpha_t", "alpha_t_yearly_beta", "rank_ic_mean", "rank_ic_t", "turnover_daily", "cagr", "sharpe",
           "max_drawdown", "avg_recovery_days", "max_recovery_days", "unrecovered_days", "yearly", "counts")
CODE = ("formula.py", "store.py", "evaluate.py")
TRAINING = ("train/panel.csv", "train/universe.csv")
STORE, STORE_RECORD = "train/store", "train/store.record.json"
DATA_ENV, PYTHON_ENV = "JARVIS_RESEARCH_DATA", "JARVIS_RESEARCH_PYTHON"
JOB = re.compile(r"[0-9a-f]{32}")
FOLDER = re.compile(r"(\d{6})-([0-9a-f]{32})")
# Control characters and invisible ones that can hide words or their order. The joiners U+200C and U+200D are needed by scripts and emoji.
UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u061c\u115f\u1160\u180e\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\u3164\ud800-\udfff\ufeff\uffa0\U000e0000-\U000e007f]")


class LabError(ValueError):
    """The request is refused. ``code`` is part of the contract and the message says what to do."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(data):
    return sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


def file_digest(path):
    with open(path, "rb") as source:
        found = sha256()
        while part := source.read(1 << 20):
            found.update(part)
    return found.hexdigest()


def tree_digest(folder):
    """The same digest of a store as ``inspect`` in lab/store.py, without its libraries."""
    found = sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        content = path.read_bytes()
        found.update(f"{path.relative_to(folder).as_posix()}\0{len(content)}\0".encode())
        found.update(content)
    return found.hexdigest()


def write_new(path, text):
    """Replace a file in one step, so a crash leaves the old one or the new one."""
    temporary = path.with_name(path.name + ".new")
    with open(temporary, "w", encoding="utf-8", newline="\n") as out:
        out.write(text)
        out.flush()
        os.fsync(out.fileno())
    for wait in (0.05, 0.2, 1, 2):
        try:
            return os.replace(temporary, path)
        except PermissionError:  # Windows: a virus scanner or a reader has the file open for a moment.
            time.sleep(wait)
    os.replace(temporary, path)


@contextmanager
def locked(path, wait):
    """Hold a lock that the operating system releases when the process ends, however it ends."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        def take():
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        deadline = time.monotonic() + wait
        while True:
            try:
                take()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LabError("busy", "Another request is still running in this workspace. Nothing was recorded for this one. "
                                           "Repeat it with the same operation_id.") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


# ---------------------------------------------------------------- the ledger

class Ledger:
    def __init__(self, folder, first="start"):
        """``first`` is the kind that the first line must have, or None."""
        self.path, self.head, self.first = folder / "ledger.jsonl", folder / "head.json", first

    def read(self):
        """Every line, after checking the chain."""
        content = self.path.read_bytes() if self.path.is_file() else b""
        *lines, rest = content.split(b"\n")
        self.whole = len(content) - len(rest)
        entries, before = [], ""
        for number, line in enumerate(lines, 1):
            try:
                entry = loads(line)
                right = entry["seq"] == number and entry["prev"] == before
            except (ValueError, KeyError, TypeError):
                right = False
            if not right:
                raise LabError("record_damaged", f"The record of this job was changed at line {number}. Tell the person.")
            entries.append(entry)
            before = digest(line)
        hashes = ["", *map(digest, lines)]
        try:
            head = loads(self.head.read_text(encoding="utf-8")) if self.head.is_file() else {"count": 0, "last": ""}
            # A crash between the line and the head leaves one line the head does not know. Nothing else is accepted.
            # A line that was cut off while it was written was never answered, so it is not part of the record.
            right = len(lines) in ((head["count"],) if rest else (head["count"], head["count"] + 1)) and hashes[head["count"]] == head["last"]
            right = right and (not entries or self.first is None or entries[0]["kind"] == self.first and JOB.fullmatch(entries[0]["job_id"]) is not None)
        except (ValueError, KeyError, TypeError):
            right = False
        if not right:
            raise LabError("record_damaged", "The record of this job was changed or shortened. Tell the person.")
        self.hashes, self.behind = hashes, bool(lines) and head["count"] < len(lines)
        return entries

    def append(self, kind, **fields):
        entries = self.confirm()  # The head may lack one line, never two. If it cannot be written, nothing else is.
        line = encode({"seq": len(entries) + 1, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "kind": kind,
                       **fields, "prev": self.hashes[-1]}).encode("utf-8")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "ab") as out:
            out.truncate(self.whole)
            out.write(line + b"\n")
            out.flush()
            os.fsync(out.fileno())
        # If this fails the line is recorded, but nobody may get it as an answer yet: only the head shows that a line is missing.
        # The caller repeats its request, finds the line, and ``confirm`` completes it.
        write_new(self.head, encode({"count": len(entries) + 1, "last": digest(line)}))
        return loads(line)

    def confirm(self):
        """Read, and make sure that the head knows the last line."""
        entries = self.read()
        if self.behind:
            write_new(self.head, encode({"count": len(entries), "last": self.hashes[-1]}))
        return entries


def patiently(call):
    """Read without the lock. A file that is written at this moment can look changed, so look again before saying so."""
    for pause in (0.05, 0.2, 0.7):
        try:
            return call()
        except (LabError, PermissionError):
            time.sleep(pause)
    return call()


def confirm_search(state, job_id):
    """Link an already reserved job to its journal before returning the saved job or a replay.

    The first registration precedes creation of the job folder, so the participant's scan
    cannot yet find it. Re-enter the managed transaction once the job's durable ID exists.
    """
    from contextlib import closing
    from kit import exposure, history
    from kit.store import Journal
    if not history.configured():
        return
    try:
        db = Journal.reader(state)
        with closing(db.db), exposure._register(db) as (register, _):
            member = history._member(db)
            look = exposure._key("look", exposure.search_look(job_id))
            if (not member or not any(key == look for key, _ in exposure._own_looks(db, searches_only=True))
                    or not register.execute("SELECT 1 FROM looks WHERE look=?", (look,)).fetchone()):
                history.stop("The search reservation or its job is missing. Reconnect the current records.")
            register.execute("INSERT OR IGNORE INTO reservations VALUES (?,?)", (member[1], look))
    except (exposure.Unavailable, sqlite3.Error, OSError) as problem:
        raise LabError("engine_unavailable", "The saved job could not be linked to its history. Restore the current files and retry the same request.") from problem


class Job:
    """One job as read: its lines and the hash after each."""

    def __init__(self, folder, read=patiently):
        self.ledger = Ledger(folder)
        self.state, self._today = folder.parents[2], None
        self.entries = read(self.ledger.read)
        self.id = self.entries[0]["job_id"] if self.entries else None
        self.activity = Ledger(folder / "activity", first=None)
        self.look(read)

    def look(self, read=patiently):
        """Read again what people and the worker did."""
        self.done = read(self.activity.read)
        self.progress = progress(self.done)

    @property
    def background(self):
        return self.entries[0].get("mode") == "background"

    @property
    def study(self):
        """What a search on a registered dataset works with, or None for a job on the host's research data."""
        return self.entries[0].get("study")

    def today(self, current):
        """The hashes that this job would start with now. ``current`` are those of the host's research data, which a study does not use."""
        if not self.study:
            return current
        if self._today is None:
            from . import panel
            self._today = [panel.today(self.state, self.study)]
        return self._today[0]

    def of(self, *kinds):
        return [entry for entry in self.entries if entry["kind"] in kinds]

    def append(self, kind, **fields):
        self.ledger.append(kind, **fields)
        self.entries = self.ledger.read()
        return self.entries[-1]

    def results(self):
        return {entry["attempt"]: entry for entry in self.of("result")}


def between(before, after):
    """Seconds of work between two times of the record."""
    return min(max((after - before).total_seconds(), 0), LONGEST_STEP)


def progress(entries):
    """Where a job stands by its activity ledger."""
    found = {"paused": False, "stopped": False, "ended": None, "failed": None, "waiting": None, "at_work": False, "seconds": 0, "calls": 0,
             "tokens": {"input": 0, "output": 0}, "phase": None, "round": None, "provider": None, "components": None, "last_at": None}
    before = None
    for entry in entries:
        at, kind = datetime.fromisoformat(entry["at"]), entry["kind"]
        event = entry.get("event")
        if kind == "control":
            found["paused"] = entry["action"] == "pause" or found["paused"] and entry["action"] != "resume"
            found["stopped"] = found["stopped"] or entry["action"] == "stop"
            if entry["action"] == "resume":
                found["failed"] = found["waiting"] = None
            continue
        # Working time only, from one line of the worker to its next. After a worker was killed the time until somebody noticed does not count.
        if found["at_work"] and event != "begun" and not entry.get("killed"):
            found["seconds"] += between(before, at)
        before, found["last_at"] = at, entry["at"]
        if kind == "call":
            found["calls"] += 1
        elif kind == "tokens":
            for name in found["tokens"]:
                found["tokens"][name] += entry[name]
        elif event == "begun":
            found.update(at_work=True, waiting=None, failed=None, provider=entry["provider"], components=entry["components"])
        elif event == "step":
            found.update(phase=entry["phase"], round=entry["round"])
        elif event in ("left", "waiting", "failed", "ended"):
            found["at_work"] = False
            found["phase"] = found["waiting"] = None
            if event != "left":
                found[event] = entry["because"]
    return found


# ---------------------------------------------------------------- the evaluator

class Stopped(Exception):
    """The person stopped the job during its calculation."""


def child(command, scratch, timeout, stopped=lambda: False):
    """Run one command from this code. Return its JSON answer, or raise RuntimeError with a short reason, or Stopped."""
    scratch.mkdir(parents=True, exist_ok=True)
    kept = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS") if name in os.environ}
    system = kept.get("SYSTEMROOT", r"C:\Windows")
    # Settings, keys and the user's own folders stay out.
    environment = {**kept, "PATH": f"{system}\\System32;{system}" if sys.platform == "win32" else "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", **runtime.environment(),
                   **dict.fromkeys(("TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "MPLCONFIGDIR"), str(scratch))}
    deadline = time.monotonic() + timeout
    with subprocess.Popen(command, cwd=ROOT, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          encoding="utf-8", errors="replace", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as done:
        try:
            while True:
                try:
                    answer, _ = done.communicate(timeout=max(min(1, deadline - time.monotonic()), 0))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f"The calculation did not finish within {timeout} seconds.") from None
                    if stopped():
                        raise Stopped from None
        except BaseException:
            done.kill()
            raise
    if done.returncode == runtime.CHILD_REFUSED:
        raise LabError("restart_needed", runtime.CHANGED)
    if done.returncode:
        raise RuntimeError(f"The calculation ended with code {done.returncode}.")
    try:
        found = loads(answer.strip().splitlines()[-1], parse_constant=lambda _: None)  # NaN is not JSON.
        if not isinstance(found, dict):
            raise ValueError
        return found
    except (ValueError, IndexError):
        raise RuntimeError("The calculation gave no usable answer.") from None


STORE_CODE = "import json, sys; from lab import store; print(json.dumps(store.build(*sys.argv[1:])))"
CHANGED = "The research data or its calculation changed since this job started. Start a new job."
MISMATCH = "The prepared research data does not match its source. Tell the person."


class Evaluator:
    """The evaluator that the host configured. It sees the training folder only."""
    stopped = staticmethod(lambda: False)  # ``Lab.propose`` sets it: whether the person stopped the job meanwhile.

    def __init__(self):
        data, python = os.environ.get(DATA_ENV), os.environ.get(PYTHON_ENV)
        self.data = Path(data) if data else None
        self.python = python

    def ready(self):
        if not self.data or not self.python:
            raise LabError("engine_unavailable", "No research data is set up for this connection. Earlier jobs stay readable. The person sets it up.")
        if not self.data.is_absolute() or any(not (self.data / name).is_file() for name in (*TRAINING, "manifest.json")) or not Path(self.python).is_file():
            raise LabError("engine_unavailable", "The research data or its calculation program is missing. Earlier jobs stay readable. Tell the person.")
        try:
            evidence = loads((self.data / "manifest.json").read_text(encoding="utf-8"))["evidence"]
        except (ValueError, KeyError, TypeError):
            raise LabError("engine_unavailable", "The description of the research data cannot be read. Earlier jobs stay readable. Tell the person.") from None
        if evidence != "synthetic":
            raise LabError("engine_unavailable", "This version searches synthetic data only.")

    def inputs(self):
        """The hashes of the training data and of the code that computes on it."""
        # LF newlines, so that a checkout and the packaged extension with the same code have the same digest.
        return {f"data/{name}": file_digest(self.data / name) for name in TRAINING} | {
            f"lab/{name}": digest((ROOT / "lab" / name).read_bytes().replace(b"\r\n", b"\n")) for name in CODE}

    def record(self):
        """What the prepared store was when it was last compared with a fresh one, or None."""
        try:
            found = loads((self.data / STORE_RECORD).read_text(encoding="utf-8"))
            return found if isinstance(found, dict) and {"panel_sha256", "store_sha256"} <= found.keys() else None
        except (ValueError, FileNotFoundError):
            return None

    def prepared(self):
        """Whether the store is there and is the recorded one. False if nobody compared it yet."""
        store, record = self.data / STORE, self.record()
        if not store.exists() or not record:
            return False
        if record != {"panel_sha256": file_digest(self.data / TRAINING[0]), "store_sha256": tree_digest(store)}:
            raise LabError("engine_unavailable", MISMATCH)
        return True

    def build(self):
        """Build the Qlib store from the training panel. One that is there without a record is compared with a fresh one."""
        try:
            if self.prepared():
                return
            # Several workspaces can share the data, so this lock lies beside the data.
            with locked(self.data / "work" / "store.lock", WAIT):
                if not self.prepared():
                    self.prepare()
        except OSError as problem:
            raise LabError("engine_unavailable", f"The research data could not be prepared. {type(problem).__name__}. Tell the person.") from None

    def prepare(self):
        store, panel = self.data / STORE, self.data / TRAINING[0]
        for left in store.parent.glob("store.*"):
            if JOB.fullmatch(left.name[6:]):  # Left by a process that was stopped.
                shutil.rmtree(left, ignore_errors=True)
        # Only this process moves the new store into place. A calculation that outlives its server cannot.
        fresh, source = store.with_name(f"store.{uuid.uuid4().hex}"), file_digest(panel)
        try:
            try:
                built = child([self.python, "-c", STORE_CODE, str(panel), str(fresh)], self.data / "work", TIMEOUT)
            except RuntimeError as problem:
                raise LabError("engine_unavailable", f"The research data could not be prepared. {problem}") from None
            found = tree_digest(fresh)
            if built.get("panel_sha256") != source or store.exists() and tree_digest(store) != found:
                raise LabError("engine_unavailable", MISMATCH)
            if not store.exists():
                os.rename(fresh, store)
            write_new(self.data / STORE_RECORD, encode({"panel_sha256": source, "store_sha256": found}))
        finally:
            shutil.rmtree(fresh, ignore_errors=True)

    def __call__(self, formula):
        """The permitted numbers on the research days. Raise RuntimeError for anything that is not such an answer."""
        found = child([self.python, "-m", "lab.evaluate", f"--formula={formula}", f"--store={self.data / STORE}",
                       f"--universe={self.data / TRAINING[1]}", "--segment=research"], self.data / "work", TIMEOUT, self.stopped)
        if found.get("store_sha256") != (self.record() or {}).get("store_sha256"):
            raise RuntimeError("The prepared research data changed during the calculation.")
        years = found.get("yearly") or {}
        if found.get("segment") != "research" or any(not str(year).isdecimal() or not YEARS[0] <= int(year) <= YEARS[1] for year in years):
            raise RuntimeError("The calculation answered for days outside the research period.")
        mean = found.get("mean_excess_net_pp")
        if isinstance(mean, bool) or not isinstance(mean, (int, float)) or mean != mean or abs(mean) == float("inf"):
            raise RuntimeError("The calculation gave no mean net excess.")
        return {name: found[name] for name in METRICS if name in found}


# ---------------------------------------------------------------- the jobs of one workspace

def text(name, value):
    if not isinstance(value, str) or not value.strip():
        raise LabError("invalid_request", f"Supply text for {name}.")
    value = value.replace("\r\n", "\n")
    if len(value) > LIMITS[name] or UNSEEN.search(value):
        raise LabError("invalid_request", f"{name} is longer than {LIMITS[name]} characters or holds control characters that cannot be seen.")
    return value.strip()


class Lab:
    """The jobs of the binding that the host set. Another binding's jobs do not exist for it."""

    def __init__(self, state, evaluator=None, wait=WAIT):
        self.state = Path(state)
        self.require_policy()
        self.folder = self.state / "research" / identity.key()
        self.evaluator, self.wait = evaluator or Evaluator(), wait

    def require_policy(self):
        """A folder that an access policy governs is closed here, also when the mark appears while a worker runs."""
        if problem := gate.unmet(self.state):
            raise LabError("policy_required", problem)

    def lock(self, wait=None):
        return locked(self.folder / "lock", self.wait if wait is None else wait)

    def activity_lock(self):
        """Held for moments. Taken after ``lock`` where both are needed, never before it."""
        return locked(self.folder / "activity.lock", max(self.wait, 5))

    def worker_lock(self, wait=0):
        """One background worker per workspace holds this as long as it lives."""
        return locked(self.folder / "worker.lock", wait)

    def folders(self):
        """(folder, number, job ID) of every job, oldest first. Anything else in the folder is not a job."""
        for path in sorted(self.folder.iterdir()) if self.folder.is_dir() else ():
            if (name := FOLDER.fullmatch(path.name)) and path.is_dir():
                yield path, int(name[1]), name[2]

    def jobs(self):
        """(readable jobs, IDs of damaged ones), oldest first."""
        self.require_policy()
        found, left = {}, list(self.folders())
        damaged = {}
        for pause in (0, 0.05, 0.2, 0.7):  # The same patience as ``patiently``, but once for all jobs and not for each damaged one.
            time.sleep(pause)
            damaged = {}
            for path, number, job_id in left:
                try:
                    job = Job(path, read=lambda call: call())
                    if job.id == job_id:
                        found[number, job_id] = job
                    elif job.id:  # A process killed at the start leaves an empty folder, which holds nothing.
                        damaged[path, number, job_id] = None
                except (LabError, PermissionError) as problem:
                    damaged[path, number, job_id] = problem
            left = list(damaged)
            if not left:
                break
        for problem in damaged.values():
            if isinstance(problem, PermissionError):
                raise problem
        return [found[key] for key in sorted(found)], [job_id for _, _, job_id in damaged]

    def current(self):
        """The hashes a new job would get, or None if this connection cannot say."""
        try:
            self.evaluator.ready()
            return self.evaluator.inputs()
        except (LabError, OSError):
            return None

    def job(self, job_id, found):
        jobs, damaged = found
        if job_id in damaged:
            raise LabError("record_damaged", "The record of this job was changed or cut off. Tell the person.")
        for job in jobs:
            if job.id == job_id:
                return job
        raise LabError("unknown_job", "No job with that ID exists in this workspace.")

    def held(self, name):
        """Whether a process holds this lock now. Reading creates nothing."""
        if not (self.folder / name).is_file():
            return False
        # Another reader may hold it for an instant while it looks. A worker or a calculation keeps it.
        for pause in (0.01, 0.03, 0.02, 0.05, 0):
            try:
                with locked(self.folder / name, 0):
                    return False
            except LabError:
                time.sleep(pause * (1 + random.random()))
        return True

    def busy(self):
        return self.held("lock")

    def worker_alive(self):
        return self.held("worker.lock")

    @staticmethod
    def sweep(jobs):
        """Under the lock no evaluation runs, so an attempt without a result was interrupted. It is never run again."""
        for job in jobs:
            for attempt in job.of("attempt"):
                if attempt["attempt"] not in job.results():
                    job.append("result", attempt=attempt["attempt"], status="interrupted",
                               reason="Jarvis stopped before the calculation ended. The attempt counts and is not run again.")

    def pending(self, operation_id):
        return self.folder / (".start." + digest(operation_id))

    def panel_start(self, operation_id, request, inputs=None):
        """Keep a panel start's random ID across the gap between reserving rows and saving the first line.

        The workspace lock serializes starts. A completed ledger supersedes this small intent file.
        """
        path = self.pending(operation_id)
        if path.is_file():
            try:
                saved = loads(path.read_text(encoding="utf-8"))
                if not JOB.fullmatch(saved["id"]) or not all(isinstance(saved[k], str) for k in ("request", "inputs")):
                    raise ValueError()
            except (ValueError, TypeError, KeyError):
                raise LabError("record_damaged", "The record of an interrupted search is damaged. Restore it before retrying.") from None
            if request != saved["request"]:
                raise LabError("operation_conflict", "This operation_id belongs to an interrupted search. Use a different ID for a new request.")
            if inputs is not None and digest(encode(inputs)) != saved["inputs"]:
                raise LabError("inputs_changed", CHANGED)
            return saved["id"]
        if inputs is not None:
            job_id = uuid.uuid4().hex
            write_new(path, encode({"id": job_id, "request": request, "inputs": digest(encode(inputs))}))
            return job_id

    def earlier(self, jobs, operation_id, request):
        """(job, line) of the same request made before, or None."""
        for job in jobs:
            for entry in [*job.of("start", "attempt", "refused", "duplicate"), *(entry for entry in job.done if entry["kind"] == "control")]:
                if entry["operation_id"] == operation_id:
                    if entry["request_sha256"] != request:
                        raise LabError("operation_conflict", "This operation_id was used for a different request. Use a new one for a new request.")
                    return job, entry
        self.panel_start(operation_id, request)  # Neither a control nor a proposal can reuse a pending ID.
        return None

    @staticmethod
    def intact(damaged):
        """An operation or an attempt could be in the record that cannot be read, so nothing new is counted."""
        if damaged:
            raise LabError("record_damaged", "A job record in this workspace was changed or cut off, so attempts cannot be counted. Tell the person.")

    def evaluator_of(self, job):
        """What calculates the formulas of this job, and what checks them first."""
        if job.study:
            from . import panel
            found = panel.Study(self.state, job.study)
            return found, found.check
        from .formula import check
        return self.evaluator, check

    def start(self, operation_id, objective, max_attempts, mode="interactive", max_minutes=None, max_model_calls=None, study=None):
        operation_id, objective = text("operation_id", operation_id), text("objective", objective)
        if type(max_attempts) is not int or not 1 <= max_attempts <= MAX_ATTEMPTS:
            raise LabError("invalid_request", f"Choose from 1 to {MAX_ATTEMPTS} attempts.")
        request, limits = ["start", objective, max_attempts], {}
        if mode == "background":
            limits = {"max_minutes": DEFAULT_MINUTES if max_minutes is None else max_minutes, "max_model_calls": DEFAULT_CALLS if max_model_calls is None else max_model_calls}
            for (name, value), most in zip(limits.items(), (MAX_MINUTES, MAX_CALLS)):
                if type(value) is not int or not 1 <= value <= most:
                    raise LabError("invalid_request", f"Choose {name} from 1 to {most}.")
            request += [mode, *limits.values()]
        elif mode != "interactive" or max_minutes is not None or max_model_calls is not None:
            raise LabError("invalid_request", "The mode is interactive or background. Only a background job has limits for minutes and model calls.")
        if study is not None:
            try:
                written = encode(study)
                request += ["study", loads(written)]
                size = len(written.encode("utf-8"))
            except (TypeError, ValueError, RecursionError):
                raise LabError("invalid_request", "study is not readable. It needs dataset_id and method.") from None
            if size > MAX_STUDY:
                raise LabError("invalid_request", f"study is longer than {MAX_STUDY} bytes. Shorten the texts in study.method.")
        request = digest(encode(request))
        with self.lock():
            jobs, damaged = self.jobs()
            self.intact(damaged)
            if same := self.earlier(jobs, operation_id, request):
                same[0].ledger.confirm()
                if same[0].study:
                    confirm_search(self.state, same[0].id)
                    self.pending(operation_id).unlink(missing_ok=True)
                return *same, True
            self.installed()
            if study is None:
                evaluator = self.evaluator
                evaluator.ready()
                current = evaluator.inputs()
                about = {"plan": PLAN, "evidence": "synthetic", "inputs": current}
            else:
                from . import panel
                evaluator, current = panel.begin(self.state, study), self.current()
                about = evaluator.about
            if sum(state(job, current) == "open" for job in jobs) >= MAX_OPEN:
                raise LabError("too_many_jobs", f"{MAX_OPEN} jobs still take proposals. Waiting and paused ones count. Finish one, or stop one if the person wants that.")
            evaluator.build()
            if study is not None:
                with self.writing(jobs, operation_id, request):
                    job_id = self.panel_start(operation_id, request, about["inputs"])
                evaluator.look(job_id)
            else:
                job_id = uuid.uuid4().hex
            folders = list(self.folders())
            number = 1 + max((number for _, number, _ in folders), default=0)
            folder = next((path for path, _, key in folders if key == job_id), self.folder / f"{number:06d}-{job_id}")
            owner, workspace = identity.binding()
            with self.writing(jobs, operation_id, request):
                Ledger(folder).append("start", job_id=job_id, owner=owner, workspace=workspace, objective=objective, max_attempts=max_attempts,
                                      max_uncounted=MAX_UNCOUNTED, mode=mode, **limits, **about,
                                      operation_id=operation_id, request_sha256=request, by=identity.origin())
            job = Job(folder)
            if study is not None:
                confirm_search(self.state, job_id)
                self.pending(operation_id).unlink(missing_ok=True)
            return job, job.entries[0], False

    def control(self, operation_id, job_id, action, reason=""):
        """Pause, resume or stop a job. This never waits for a calculation. Returns (job, line, whether it was a repeat)."""
        operation_id, reason = text("operation_id", operation_id), text("reason", reason) if reason else ""
        if action not in ("pause", "resume", "stop"):
            raise LabError("invalid_request", "The action is pause, resume or stop.")
        request = digest(encode(["control", job_id, action, reason]))
        with self.activity_lock():
            found = self.jobs()
            if same := self.earlier(found[0], operation_id, request):
                same[0].activity.confirm()
                return *same, True
            job = self.job(job_id, found)
            # During its last attempt a job has no attempts left, but there is still a calculation to stop.
            last = unfinished([job]) and not job.progress["stopped"]
            if ended(job) and last and action != "stop":
                raise LabError("job_ended", "The last attempt of this job is running, so there is nothing left to pause or resume. Wait for it, or stop the job if the person wants that.")
            if ended(job) and not last:
                raise LabError("job_ended", "This job has ended. Its results stay. Start a new job for more work.")
            if action == "resume":
                self.installed()
            if action != "stop" and sum(entry["kind"] == "control" for entry in job.done) >= MAX_CONTROLS:
                raise LabError("invalid_request", "This job was paused and resumed too often. It can only be stopped.")
            job.activity.append("control", action=action, reason=reason, operation_id=operation_id, request_sha256=request, by=identity.origin())
            job.look()
            return job, job.done[-1], False

    @contextmanager
    def writing(self, jobs, operation_id, request):
        """Before a request is written: neither a control nor a change of the job can come in between."""
        with self.activity_lock():
            for job in jobs:
                job.look()
            self.earlier(jobs, operation_id, request)  # Refuses if a control took this operation_id since.
            yield

    @staticmethod
    def installed():
        """No research starts or goes on with other files than this process loaded."""
        if runtime.status() != "current":
            raise LabError("restart_needed", runtime.CHANGED)

    @staticmethod
    def permitted(job, worker):
        """Refuse a proposal for a job that ended or rests, and one that comes from outside a background job."""
        if job.progress["stopped"] or job.progress["ended"]:
            raise LabError("job_ended", "This job has ended. Its results stay. Start a new job for more work.")
        if job.progress["paused"]:
            raise LabError("job_paused", "This job is paused. Resume it first, if the person wants that.")
        if job.background and not worker:
            raise LabError("worker_owns_job", "The background worker makes the proposals of this job. Follow its status, or start an interactive job.")

    def propose(self, operation_id, job_id, hypothesis, formula, worker=False):
        from .formula import FormulaError
        operation_id, hypothesis, formula = text("operation_id", operation_id), text("hypothesis", hypothesis), text("formula", formula)
        request = digest(encode(["propose", job_id, hypothesis, formula]))
        with self.lock():
            found = self.jobs()
            jobs, damaged = found
            self.intact(damaged)
            self.sweep(jobs)
            if same := self.earlier(jobs, operation_id, request):
                same[0].ledger.confirm()
                if same[0].study:
                    confirm_search(self.state, same[0].id)
                return *same, True
            job = self.job(job_id, found)
            start, attempts = job.entries[0], job.of("attempt")
            # The person's budget first: a finished job answers the same whatever is proposed.
            if len(attempts) >= start["max_attempts"]:
                raise LabError("attempts_exhausted", f"All {start['max_attempts']} attempts of this job are used.")
            if len(job.of("refused", "duplicate")) >= start["max_uncounted"]:
                raise LabError("proposals_exhausted", "This job had too many refused or repeated formulas and takes no more.")
            common = {"operation_id": operation_id, "request_sha256": request, "hypothesis": hypothesis, "by": identity.origin()}
            self.installed()
            self.permitted(job, worker)
            if job.today(None if job.study else self.current()) not in (None, start["inputs"]):
                raise LabError("inputs_changed", CHANGED)
            evaluator, check = self.evaluator_of(job)
            try:
                canonical = check(formula)
            except FormulaError as problem:
                with self.writing(jobs, operation_id, request):
                    return job, job.append("refused", text=formula, reason=str(problem)[:500], **common), False
            evaluator.ready()
            try:
                inputs = evaluator.inputs()
            except (sqlite3.Error, ValueError, TypeError) as problem:  # Only a study reads the journal.
                raise LabError("engine_unavailable", f"The dataset of this job cannot be read. {type(problem).__name__}. Tell the person.") from None
            if inputs != start["inputs"]:
                raise LabError("inputs_changed", CHANGED)
            for other in jobs:
                for attempt in other.of("attempt") if other.entries[0]["inputs"] == inputs else ():
                    if attempt["formula"] == canonical and other.results()[attempt["attempt"]]["status"] == "ok":
                        with self.writing(jobs, operation_id, request):
                            return job, job.append("duplicate", text=formula, formula=canonical, same_as={"job_id": other.id, "number": attempt["attempt"]}, **common), False
            evaluator.build()
            if job.study:
                evaluator.look(job.id)  # Again, because the register can have been replaced since the job began.
                # The folder can survive an interrupted start before the reservation was confirmed.
                confirm_search(self.state, job.id)
            with self.writing(jobs, operation_id, request):
                self.permitted(job, worker)  # A pause or stop may have come since.
                attempt = job.append("attempt", attempt=len(attempts) + 1, formula=canonical, **common)
            def stopped():
                with suppress(LabError, OSError):  # Not readable at this moment. The next look will tell.
                    return progress(job.activity.read())["stopped"]
            evaluator.stopped = stopped
            try:
                result = {"status": "ok", "metrics": evaluator(canonical)}
            except Stopped:
                result = {"status": "interrupted", "reason": "The job was stopped during this calculation. The attempt counts."}
            except (RuntimeError, OSError, sqlite3.Error) as problem:
                result = {"status": "failed", "reason": str(problem) if isinstance(problem, RuntimeError) else "The calculation could not be started."}
            job.append("result", attempt=attempt["attempt"], **result)
            job.look()
            return job, attempt, False

    # ------------------------------------------------ for the background worker, which holds ``worker_lock``

    def tidy(self):
        """Close the sessions that an earlier worker left open when it was killed."""
        with self.activity_lock():
            for job in self.jobs()[0]:
                if job.progress["at_work"]:
                    job.activity.append("worker", event="left", because="The worker stopped before it could say so.", killed=True)

    def next_job(self):
        """The oldest job that waits for the worker, or None."""
        jobs = [job for job in self.jobs()[0] if job.background and not ended(job) and not job.progress["paused"] and not job.progress["failed"]]
        current = self.current() if jobs else None
        ready = [job for job in jobs if state(job, current) == "open"]
        # Without the host's research data only a study can be calculated, so it does not wait behind a job that cannot.
        return next((job for job in ready if job.study or current is not None), next(iter(ready), None))

    def note(self, job_id, kind, **fields):
        """Write what the worker did: ``worker`` with an event, or ``tokens``. A call is asked for with ``call``."""
        with self.activity_lock():
            job = self.job(job_id, self.jobs())
            job.activity.append(kind, **fields)
            job.look()
            return job

    @staticmethod
    def halt(job):
        """Why the worker must leave this job now, or None: stop, pause, attempts, minutes or calls."""
        start, now = job.entries[0], job.progress
        seconds = now["seconds"] + (between(datetime.fromisoformat(now["last_at"]), datetime.now(timezone.utc)) if now["at_work"] else 0)
        return ("stop" if now["stopped"] else "pause" if now["paused"] else "attempts" if state(job) == "exhausted" else
                "minutes" if seconds >= 60 * start["max_minutes"] else None)

    def call(self, job_id, purpose):
        """Count one model call before it is made. Returns the reason if it must not be made, otherwise None."""
        with self.activity_lock():
            job = self.job(job_id, self.jobs())
            if reason := self.halt(job):
                return reason
            if job.progress["calls"] >= job.entries[0]["max_model_calls"]:
                return "calls"
            job.activity.append("call", purpose=purpose)


def unfinished(jobs):
    """Attempts without a result: running now, or interrupted."""
    return {(job.id, attempt["attempt"]) for job in jobs for attempt in job.of("attempt") if attempt["attempt"] not in job.results()}


def ended(job):
    """Whether nothing can be added to the job any more."""
    return bool(job.progress["stopped"] or job.progress["ended"]) or state(job) == "exhausted"


def state(job, current=None):
    """Whether the job takes proposals. ``current`` are the hashes of today, where they are known."""
    start = job.entries[0]
    used, uncounted = len(job.of("attempt")), len(job.of("refused", "duplicate"))
    if used >= start["max_attempts"] or uncounted >= start["max_uncounted"]:
        return "exhausted"
    if job.progress["stopped"] or job.progress["ended"]:
        return "ended"
    return "open" if job.today(current) in (None, start["inputs"]) else "outdated"

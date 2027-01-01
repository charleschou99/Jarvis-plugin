"""Checks before a run, and counts over what the journal already holds.

``before_study`` answers "may this run start?" from checks that exist elsewhere. Each is ``ok``, ``failed`` or
``not checked`` with a reason, and one that failed stops the run before a row is read.

``report`` counts eight things for a time window and changes nothing. Every limit comes from a file the host names in
JARVIS_LIMITS_FILE. Jarvis has no limits of its own: what is missing reads ``not set``, what cannot be read reads
``unknown``, and neither is ``within limits``. ``record_alerts`` writes one alert for each breach and suspends what the
host marked for that. Jarvis tells nobody: a person or a program of the host has to look.
"""
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from . import archive, authority, configuration, datasets, exposure, gate, methods, profiles, standing
from .store import MALFORMED, Journal, Unreadable, coded, encode, loads, read, told

ROOT = Path(__file__).resolve().parents[1]
BUILD_ENV, LIMITS_ENV, ALERTS_ENV = "JARVIS_APPROVED_BUILD", "JARVIS_LIMITS_FILE", "JARVIS_ALERT_DIR"
METRICS = {
    "failed_calls": "Runs that failed, of all runs",
    "denied_calls": "Requests the access policy denied, of all requests it decided",
    "refused_and_aborted_studies": "Studies refused before they read data or stopped without an ending, of all studies that ended",
    "blind_disagreements": "Independent calculations that disagreed, of all that were compared",
    "exposure_conflicts": "Holdout studies on data that was not shown to be new, of all holdout studies",
    "unverified_results": "Study results that no longer verify, of all study results",
    "missing_sources": "Datasets in use whose source file is missing or changed, of all datasets in use. As of now, whatever the window",
    "unknown_model_revisions": "Model calls whose exact revision is unknown, of all runs that called a model",
    "run_time": "Average seconds from start to end of a study",
}
WITHIN, BREACH, UNSET, UNKNOWN = "within limits", "breach", "not set", "unknown"
SKEW = timedelta(minutes=5)
HIDDEN = "This state also counts records that this answer does not cover."


# ---------------------------------------------------------------- the build that runs

# Folders directly in the installation that never run and are never shown.
NOT_RUN = {".git", ".github", ".claude", ".codex", "var", "tests", "behavior_tests", "docs", "clients", "release"}
CODE = {".py", ".pyw", ".pyc", ".pyd", ".so", ".dll"}

def build_digest(root=ROOT, state=None):
    """One digest of every file of this installation: each path with the SHA-256 of its content with LF line endings.

    Left out are the folders in NOT_RUN, compiled copies, notes and settings directly in the root (``*.md`` and names without an
    ending, such as ``.env``), and the records in ``state``. Code in a state folder counts. A module that was loaded before its
    file changed counts as it was loaded, so replacing files under a running server does not change what it is.

    Private methods run too, so where the computer names a folder of them its pin counts. Without them this is the digest of the plugin alone.
    """
    root, entries = Path(root), []
    state = Path(state).resolve() if state else None

    def unreadable(problem):
        raise problem

    for folder, inner, names in os.walk(root, onerror=unreadable, followlinks=True):
        folder = Path(folder)
        here = folder.resolve()
        if folder != root and any(here == parent.resolve() for parent in folder.parents if parent == root or root in parent.parents):
            raise OSError(f"{folder} is a link that leads back to a folder above it")
        inner[:] = [name for name in inner if name != "__pycache__" and not (folder == root and name in NOT_RUN)]
        records = state and here != root.resolve() and (here == state or state in here.parents)
        for path in (folder / name for name in names):
            if not (folder == root and path.suffix in ("", ".md") or records and path.suffix not in CODE):
                entries.append((path.relative_to(root).as_posix(), sha256(archive._LOADED.get(path) or archive._normal(path.read_bytes())).hexdigest()))
    own = methods.private()
    if own.configured:
        entries.append(("<private methods>", own.pin))
    return sha256(json.dumps(sorted(entries), separators=(",", ":")).encode()).hexdigest()


def build_check(found=None):
    """Whether the running files are the approved ones, and whether their build was withdrawn."""
    signed, named = authority.approved_build(), os.environ.get(BUILD_ENV, "").strip()
    withdrawn = {item["subject"] for item in found.items if item["kind"] == "build"} if found else set()
    if not (signed or named or withdrawn):
        return _check("not checked", f"The host named no approved build in {BUILD_ENV}.")
    try:
        running = build_digest(state=found.state if found is not None else None)
    except OSError as exc:
        return _check("failed", f"The running files cannot be read: {exc}")
    for source, wanted in (("the access policy", signed), (BUILD_ENV, named)):
        if wanted and wanted != running:
            return _check("failed", f"This is build {running}. {source[0].upper() + source[1:]} approves {wanted}. Install the approved build, or have this one approved.")
    if running in withdrawn:
        return _check("failed", f"Build {running} is withdrawn or suspended. Install another approved build.")
    return _check("ok" if signed or named else "not checked", f"Build {running}" + ("" if signed or named else f". The host named no approved build in {BUILD_ENV}."))


def require_build(state):
    with standing.Standing(state) as found:
        checked = build_check(found)
    if checked["status"] == "failed":
        raise coded("build_not_approved", checked["reason"])


# ---------------------------------------------------------------- may this run start?

def _check(status, reason):
    return {"status": status, "reason": reason}


def _writable(path, what):
    """Whether a database can take an entry now. Changes nothing and creates nothing."""
    if not path.exists():
        return _check("ok", f"{what} is created on first use.") if os.access(path.parent, os.W_OK) else _check("failed", f"{what} cannot be created: its folder is missing or read-only.")
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=15, isolation_level=None)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("SELECT 1 FROM sqlite_master").fetchone()
            db.execute("ROLLBACK")
        return _check("ok", f"{what} can be written.")
    except (sqlite3.Error, OSError) as exc:
        return _check("failed", f"{what} cannot be written: {exc}. Correct the file or its permissions, then try again.")


def _source(catalog, names):
    """Whether each registered file still is the one its hash names."""
    if not names:
        return _check("not checked", "No registered dataset was named.")
    absent = []
    for name in names:
        entry = catalog.get(name)
        if entry is None:
            return _check("failed", f"Unknown dataset ID: {name}.")
        try:
            with open(entry["path"], "rb") as stream:
                # Git may check out bundled CSVs with CRLF. Their hash is that of the LF text.
                found = sha256(archive._normal(stream.read())).hexdigest() if name in datasets.EXAMPLES else file_digest(stream, "sha256").hexdigest()
        except FileNotFoundError:
            absent.append(name)
            continue
        except OSError as exc:
            return _check("failed", f"The source file of {name} cannot be read: {exc}")
        if found != entry["sha256"]:
            return _check("failed", f"The source file of {name} is not the registered one. Put the original file back, or register the new one under a new ID.")
    if absent:
        return _check("not checked", f"The source file of {', '.join(absent)} is not there. The study uses the rows recorded at the split, whose digest is checked.")
    return _check("ok", "Every source file has its registered hash.")


def _source_check(catalog, names, partition):
    """For protected data even hashing the file must wait for eligibility."""
    if partition == "training":
        return _source(catalog, names)
    for name in names:
        if name not in catalog:
            return _check("failed", f"Unknown dataset ID: {name}.")
    return _check("not checked", "Source hashing waits for the opening and the history checks.")


def require_source(catalog, names):
    checked = _source(catalog, names)
    if checked["status"] == "failed":
        raise coded("preflight_failed", "This study was not started. " + checked["reason"])


def _model(db, order_id):
    """The model configuration behind the idea of an order, when a model proposed it."""
    row = db.db.execute("""WITH RECURSIVE up(id, parent) AS (SELECT id, parent FROM runs WHERE id=? UNION SELECT r.id, r.parent FROM runs r JOIN up ON r.id=up.parent)
        SELECT r.id FROM runs r JOIN up USING (id) WHERE r.action='framing'""", (order_id,)).fetchone()
    try:
        source = (((db.get(row[0])["input"] or {}).get("profile_snapshot") or {}).get("discovery") or {}).get("discovery_run") if row else None
    except (Unreadable, *MALFORMED):
        return _check("failed", "The draft behind this order cannot be read. Restore the state folder from a backup.")
    if row is None:
        return _check("not checked", "The draft behind this order was not found, so the model configuration is unknown.")
    if source is None:
        return _check("not checked", "No recorded model call led to this idea.")
    receipt = (db.get(source)["telemetry"] or {}).get("configuration")
    if receipt is None:
        return _check("not checked", "The model configuration behind this idea was not recorded.")
    if receipt["unknown"]:
        return _check("not checked", f"Configuration {receipt['sha256']} has unknown parts: {', '.join(receipt['unknown'])}.")
    return _check("ok", f"Configuration {receipt['sha256']}.")


def _holdout(db, order_id, names, partition):
    if partition not in ("holdout", "confirmation"):
        return _check("ok", "This is a training run. It does not open the holdout.")
    # The data of a confirmation is never frozen itself. It confirms the design that was frozen for this order.
    try:
        missing = not datasets.frozen_orders(db, order_id) if partition == "confirmation" else any(datasets.frozen_training(db, name) is None for name in names)
    except MALFORMED + (ValueError, sqlite3.Error):
        return _check("failed", "The training freeze cannot be verified.")
    if missing:
        return _check("failed", "The training choices are not frozen, so the holdout stays closed.")
    # A writable file need not be readable as a valid history. Fail before
    # checking any source, with both the consequence and the recovery advice.
    try:
        used, _ = exposure.used(db, names)
        if not exposure._location(db)[0].is_file():
            return _check("ok", "No earlier look at this holdout is on record.")
        return _check("ok", f"This holdout was used {used} time(s) before, so the result will be exploratory." if used else "No earlier look at this holdout is on record by its data. The study compares its events too.")
    except exposure.Unavailable as problem:
        return _check("failed", "Earlier looks at this holdout are unknown. " + told(problem))


def _standing(found, items, good):
    try:
        standing.refuse({"standing": found.note(items)} if items or found.lost else {})
    except ValueError as exc:
        return _check("failed", str(exc))
    return _check("ok", good)


def _data(found, db, names):
    """What is said about data that may be used, also when some of its rows are in withdrawn data."""
    shared, words = found.shared_rows(names=names), "None of these datasets is withdrawn."
    if any(item["kind"] == "dataset" for item in found.items) and not all(exposure.data_key(db, name) for name in names):
        words += " Whether one shares rows with a withdrawn dataset is known after split-dataset."
    return " ".join([words, *shared.values()])


def study_checks(state, db, order_id, names, partition, *, bundled_only=False, writing=False):
    """Every check, by name. With ``writing`` the journal has just taken the entry of this run."""
    catalog = datasets.registry(ROOT, bundled_only=bundled_only)
    who = gate.identity()
    with standing.Standing(state, db) as found:
        hashes = [catalog[name]["sha256"] for name in names if name in catalog]
        checks = {
            "identity_and_policy": _check("ok", "The access policy allowed this request.") if who else _check("not checked", "No access policy is configured. Nobody was identified."),
            "approved_build": build_check(found),
            "method_and_order": _standing(found, [*found.of(order_id), *found.method(profiles.analysis_method(db.get(order_id)["output"] or {}))] if found.items else [], "Nothing this work order rests on is withdrawn."),
            "data": _standing(found, found.data(names, hashes) if found.items else [], _data(found, db, names)),
            "source_file": _source_check(catalog, names, partition), "model": _model(db, order_id), "holdout": _holdout(db, order_id, names, partition)}
    checks["journal"] = _check("ok", "The journal took the entry of this run.") if writing else _writable(Path(state) / "journal.sqlite3", "The journal")
    try:
        register = _writable(exposure._location(db)[0], "The exposure register")
    except exposure.Unavailable as exc:
        register = _check("failed", str(exc))
    if register["status"] == "failed" and "No holdout is opened without" not in register["reason"]:
        register["reason"] += " No holdout is opened without it."
    if register["status"] == "failed" and partition == "training":
        register["reason"] = exposure.for_training(register["reason"])
    checks["exposure_register"] = register
    checks["decision_history"] = _writable(Path(state) / gate.HISTORY, "The decision history") if who else _check("not checked", "Without an access policy there is no decision history.")
    return checks


def before_study(args, db, run_id):
    """Stop a study that may not start. Called before any row is read."""
    names = [name for field in ("dataset_id", "ledger_dataset_id", "marks_dataset_id") if (name := getattr(args, field, None)) is not None]
    checks = study_checks(args.state, db, args.parent, names, args.partition, bundled_only=args.bundled_only, writing=True)
    # Holdout status is decided with the inputs, where the message says what to do next.
    failed = [found["reason"] for name, found in checks.items() if found["status"] == "failed" and name != "holdout"]
    if failed:
        raise coded("preflight_failed", "This study was not started. " + " ".join(failed))
    if checks["approved_build"]["status"] == "ok":
        with db.db:
            standing.append(db, "build", {"build": build_digest(state=args.state)}, run_id)


def _would_refuse(state, db, order, order_id, partition, checks, names):
    """What the study itself would refuse beside the checks above: a method or rules that are not those of the work order, and a holdout without its opening."""
    from . import readiness
    try:
        stops = [item["statement"] for item in readiness.cannot_run(state, db, order_id, order["output"])]
    except MALFORMED:
        stops = ["The records behind this work order cannot be read, so nothing shows that the study would run."]
    if stops and checks["method_and_order"]["status"] != "failed":
        checks["method_and_order"] = _check("failed", stops[0])
    if partition != "training" and checks["holdout"]["status"] != "failed":
        try:
            frozen = datasets.frozen_orders(db, order_id)
            if partition == "holdout" and names:
                frozen = readiness._training_freeze(frozen, frozen[names[0]]["training_run_id"])
            if not frozen or (partition == "holdout" and (set(frozen) != set(names) or len(names) != len(frozen))):
                checks["holdout"] = _check("failed", "This design was not frozen for these inputs.")
                return
            # require_opened verifies every copy of the receipt as one freeze.
            readiness.require_opened(db, next(iter(frozen.values())))
            if any(item["status"] == "failed" for item in checks.values()):
                return
            catalog = datasets.registry(ROOT)
            if partition == "holdout":
                for name in names:
                    if datasets.metadata(name, catalog[name]) != datasets.split_record(db, name)["source"]:
                        checks["holdout"] = _check("failed", "The registration no longer matches the split of a frozen dataset.")
                        return
            else:
                if len(names) != 1:
                    checks["holdout"] = _check("failed", "A confirmation takes one dataset with observations.")
                    return
                proposed = readiness._confirmation(state, db, order_id, names[0], catalog, {}, metadata_only=True)
                if proposed["blockers"]:
                    checks["holdout"] = _check("failed", " ".join(item["statement"] for item in proposed["blockers"]))
                    return
            checks["source_file"] = _source(catalog, names)
        except authority.Denied:
            raise
        except ValueError as problem:
            checks["holdout"] = _check("failed", told(problem))
        except MALFORMED + (sqlite3.Error,):
            checks["holdout"] = _check("failed", "The opening or its supporting records cannot be verified.")


def preflight(state, order_id, names, partition="training"):
    """The same question for a person who wants the answer first. Changes nothing."""
    gate.record(order_id)
    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("record_unknown", "Unknown run ID.")
    if gate.current():
        gate.current().data("boundary:use_cached_result", names)
    db = Journal.reader(state)
    try:
        order = db.get(order_id)
        if order["action"] != "order" or order["status"] != "ok":
            raise coded("request_invalid", "Give the run ID of a work order.")
        checks = study_checks(state, db, order_id, names, partition)
        _would_refuse(state, db, order, order_id, partition, checks, names)
    finally:
        db.db.close()
    try:
        running = build_digest(state=state)
    except OSError as exc:
        running = f"{UNKNOWN}: the running files cannot be read. {exc}"
    return {"may_start": all(found["status"] != "failed" for found in checks.values()), "running_build": running, "checks": checks}


# ---------------------------------------------------------------- the model configuration

def _parts(receipt):
    # Only an answer names the exact revision, so it cannot be compared before the call.
    return {name: value for name, value in receipt["parts"].items() if name != "model_revision"}


def require_model(state, current):
    """Before Jarvis calls a model: refuse a configuration that was withdrawn, whatever its answers will say about its revision.

    ``current`` is a function, so that nothing is read when no configuration was ever withdrawn.
    """
    if not (Path(state) / "journal.sqlite3").is_file():
        return
    with standing.Standing(state) as found:
        items = [item for item in found.items if item["kind"] == "configuration"]
        receipt = configuration.receipt(current()) if items else None
        for item in items:
            row = found.db.db.execute("SELECT json_extract(telemetry,'$.configuration') FROM runs WHERE json_valid(telemetry) AND "
                                      "json_extract(telemetry,'$.configuration.sha256')=? LIMIT 1", (item["subject"],)).fetchone()
            if item["subject"] == receipt["sha256"] or row and _parts(loads(row[0])) == _parts(receipt):
                standing.refuse({"standing": found.note([item])})


def model_change(db, run_id):
    """Say when a run used another model configuration than the model run before it. Nothing switches quietly."""
    found = db.db.execute("SELECT json_extract(telemetry,'$.configuration') FROM runs WHERE rowid <= (SELECT rowid FROM runs WHERE id=?) AND json_valid(telemetry) "
                          "AND json_extract(telemetry,'$.configuration') IS NOT NULL ORDER BY rowid DESC LIMIT 2", (run_id,)).fetchall()
    own = (db.get(run_id)["telemetry"] or {}).get("configuration")
    if own is None or len(found) < 2:
        return {}
    before = loads(found[1][0])
    parts = [name for name in own["parts"] if own["parts"][name] != before["parts"].get(name)]
    return {"model_change": f"This run used another model configuration than the one before it. Changed: {', '.join(parts)}."} if parts else {}


# ---------------------------------------------------------------- what the host set

def _limits():
    """The limits file, or {} when none is named. A file with a mistake is refused as a whole, so a typing error is no missing limit."""
    named = os.environ.get(LIMITS_ENV, "").strip()
    if not named:
        return {}
    if not os.path.isabs(named):
        raise coded("limits_invalid", f"Set {LIMITS_ENV} to an absolute path.")
    value = read(named)
    if not isinstance(value, dict) or value.get("schema") != "jarvis-limits/1" or set(value) - {"schema", "window_days", "metrics", "tell", "drill"}:
        raise coded("limits_invalid", "It needs schema jarvis-limits/1 and takes window_days, metrics, tell and drill.")
    if "window_days" in value and (type(value["window_days"]) is not int or value["window_days"] < 1):
        raise coded("limits_invalid", "window_days is a whole number of days.")
    metrics = value.get("metrics", {})
    if not isinstance(metrics, dict) or set(metrics) - set(METRICS):
        raise coded("limits_invalid", f"metrics takes {', '.join(METRICS)}.")
    for name, entry in metrics.items():
        if not isinstance(entry, dict) or set(entry) - {"limit", "owner", "response", "suspend"}:
            raise coded("limits_invalid", f"{name} takes limit, owner, response and suspend.")
        if "limit" in entry:
            if _number(entry["limit"], name) > 1 and name != "run_time":
                raise coded("limits_invalid", f"The limit of {name} is a share from 0 to 1. Write 0.05 for 5 percent.")
        if "suspend" in entry and (not isinstance(entry["suspend"], dict) or set(entry["suspend"]) != {"kind", "subject"} or entry["suspend"]["kind"] not in ("method", "dataset", "configuration")):
            raise coded("limits_invalid", f"suspend of {name} takes kind (method, dataset or configuration) and subject.")
    for name, limit in (value.get("drill") or {}).items():
        _number(limit, name)
    if not isinstance(value.get("tell", []), list) or not all(isinstance(role, str) and role.strip() for role in value.get("tell", [])):
        raise coded("limits_invalid", "tell is a list of roles.")
    return value


def _number(value, name):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        number = Decimal("NaN")
    if isinstance(value, bool) or not number.is_finite() or number < 0:
        raise coded("limits_invalid", f"The limit of {name} is a number of at least 0.")
    return number


def roles():
    """Who has to be told about an incident, as the host's file says."""
    try:
        return _limits().get("tell") or UNSET
    except (OSError, ValueError) as exc:
        return f"{UNKNOWN}: the limits file cannot be used. {exc}"


# ---------------------------------------------------------------- the counts

def _when(text):
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise coded("values_invalid", "a time without a zone")
    return moment


class _Counts:
    """Entries of one metric as (what it is about, whether it counts, amount). It is about a run ID, a dataset as a tuple, or
    a row of the decision history as a number. An error in one source is that metric's own."""

    def __init__(self, state, start, end):
        self.state, self.start, self.end = Path(state), start, end

    def inside(self, text):
        return self.start <= _when(text) <= self.end

    def journal(self, query, values=()):
        path = self.state / "journal.sqlite3"
        if not path.is_file():
            raise coded("record_unknown", "There is no journal here.")
        db = Journal.reader(self.state)
        try:
            return [tuple(row) for row in db.db.execute(query, values)]
        finally:
            db.db.close()

    def failed_calls(self):
        return [(run_id, status == "failed", 1) for run_id, created, status in self.journal("SELECT id, created, status FROM runs") if self.inside(created)]

    def denied_calls(self):
        path = self.state / gate.HISTORY
        if not path.is_file():
            raise coded("record_unknown", "There is no access policy history here, so no denial was recorded.")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            return [(number, not allow, 1) for number, at, allow in db.execute("SELECT rowid, at, allow FROM authority_log") if self.inside(at)]

    def _endings(self):
        # The last ending counts. A study that a person said had stopped can come back and be refused.
        return [(run_id, at, loads(details)["ending"]) for run_id, at, details in self.journal(
            "SELECT a.id, e.at, e.details FROM attempt_events e JOIN attempts a ON a.seq=e.attempt WHERE e.kind='ended' AND a.source='study' "
            "AND NOT EXISTS (SELECT 1 FROM attempt_events later WHERE later.attempt=e.attempt AND later.kind='ended' AND later.seq>e.seq)")]

    def refused_and_aborted_studies(self):
        from . import attempts
        found = [(run_id, ending in ("refused", "aborted"), 1) for run_id, at, ending in self._endings() if self.inside(at)]
        # A process that died is written down only by the next study.
        dead = self.journal("SELECT a.id, a.at, a.record FROM attempts a WHERE a.source='study' AND NOT EXISTS (SELECT 1 FROM attempt_events e WHERE e.attempt=a.seq AND e.kind='ended')")
        return found + [(run_id, True, 1) for run_id, at, text in dead if self.inside(at) and attempts._died(loads(text).get("worker"))]

    def blind_disagreements(self):
        return [(run_id, loads(details)["outcome"] == "disagreed", 1) for run_id, at, details in
                self.journal("SELECT run_id, at, details FROM events WHERE kind='blind_comparison'") if self.inside(at)]

    def exposure_conflicts(self):
        return [(run_id, fresh != "fresh", 1) for run_id, created, fresh in self.journal(
            "SELECT id, created, json_extract(output,'$.exposure.holdout_freshness') FROM runs WHERE action='study' AND status='ok' "
            "AND json_extract(output,'$.input_provenance.observations.role')='holdout'") if self.inside(created)]

    def unverified_results(self):
        from . import outcomes
        self.journal("SELECT 1 FROM runs LIMIT 1")
        found = [(item["run_id"], item["evidence_status"] != "verified", 1) for item in outcomes.findings(self.state, everything=True)
                 if not item["created"] or self.inside(item["created"])]
        # A conclusion about a run that is not here: an older journal was put back, or the run was removed.
        known, path = {row[0] for row in self.journal("SELECT id FROM runs")}, self.state / "interpretations.sqlite3"
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
                gone = {loads(text)["run_id"] for (text,) in db.execute("SELECT payload FROM interpretations")} - known
            found += [(run_id, True, 1) for run_id in gone]
        return found

    def missing_sources(self):
        catalog = datasets.registry(ROOT)
        used = [row[0] for row in self.journal("SELECT dataset_id FROM dataset_splits")]
        return [((name,), name not in catalog or _source(catalog, [name])["status"] != "ok", 1) for name in used]

    def unknown_model_revisions(self):
        return [(run_id, "model_revision" in loads(unknown), 1) for run_id, created, unknown in self.journal(
            "SELECT id, created, json_extract(telemetry,'$.configuration.unknown') FROM runs WHERE json_extract(telemetry,'$.configuration') IS NOT NULL") if self.inside(created)]

    def run_time(self):
        started = dict(self.journal("SELECT id, created FROM runs WHERE action='study'"))
        found = []
        for run_id, at, ending in self._endings():
            if ending in ("completed", "failed") and self.inside(at):
                seconds = (_when(at) - _when(started[run_id])).total_seconds()
                if seconds < 0:
                    raise coded("values_invalid", "a study ended before it started")
                found.append((run_id, True, Decimal(str(round(seconds, 3)))))
        return found


def _newest(counts):
    """The latest time on record. When it lies ahead of the clock, no window can be trusted."""
    times = [row[0] for row in counts.journal("SELECT max(created) FROM runs UNION ALL SELECT max(at) FROM events") if row[0]]
    return max(map(_when, times), default=None)


def _shown(entries):
    """The entries this request may know about."""
    if gate.current() is None:
        return entries
    data = [entry for entry in entries if isinstance(entry[0], tuple)]
    kept = gate.current().visible("boundary:use_cached_result", [entry[0] for entry in data]) if data else {}
    runs = [entry for entry in entries if not isinstance(entry[0], tuple)]
    return [entry for entry in data if kept[entry[0]]] + gate.readable(runs, lambda entry: [entry[0]] if isinstance(entry[0], str) else [])


def _judged(name, entries, problem, limit, unusable):
    """One line of the report. Only a complete, readable count under a set limit is within limits."""
    numerator = sum((amount for _, counts, amount in entries if counts), 0)
    value = Decimal(numerator) / len(entries) if entries else None
    missing = [part for part in ("limit", "owner", "response") if limit.get(part) in (None, "")] + ([] if entries or problem else ["denominator: nothing to count in this window"])
    state, reason = WITHIN, None
    if problem or unusable:
        state, reason = UNKNOWN, unusable or f"This could not be counted: {problem}"
    elif value is not None and "limit" in limit and value > _number(limit["limit"], name):
        state, reason = BREACH, limit.get("response") or "No response is set."
    elif missing:
        state, reason = UNSET, "Not set: " + ", ".join(missing) + "."
    return {"measure": METRICS[name], "state": state, **({"reason": reason} if reason else {}),
            "numerator": UNKNOWN if problem else str(numerator), "denominator": UNKNOWN if problem else len(entries),
            "value": None if value is None or problem else str(round(value, 6)), "limit": str(limit["limit"]) if "limit" in limit else UNSET,
            "owner": limit.get("owner") or UNSET, "response": limit.get("response") or UNSET}


def _evaluate(state, days):
    """(window, limits, {metric: (entries, line)}) over everything on record."""
    unusable, limits, moment = None, {}, datetime.now(timezone.utc)
    try:
        limits = _limits()
    except (OSError, ValueError) as exc:
        unusable = f"The file named by {LIMITS_ENV} cannot be used. {exc}"
    days = days or limits.get("window_days")
    window = {"from": (moment - timedelta(days=days)).isoformat() if days else UNSET, "to": moment.isoformat()}
    counts = _Counts(state, moment - timedelta(days=days or 0), moment)
    try:
        newest = _newest(counts)
        if newest and newest > moment + SKEW:
            unusable = f"The clock of this computer is behind the newest record ({newest.isoformat()}), so no time window can be trusted. Correct the clock."
    except (OSError, ValueError, sqlite3.Error, TypeError) as exc:
        unusable = f"The journal cannot be read: {exc}"
    found = {}
    for name in METRICS:
        entries, problem = [], None
        if days:
            try:
                entries = getattr(counts, name)()
            except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
                problem = str(exc) or type(exc).__name__
        found[name] = entries, problem, limits.get("metrics", {}).get(name, {})
    return window, unusable, limits, {name: (entries, _judged(name, entries, problem, limit, unusable), limit) for name, (entries, problem, limit) in found.items()}


def report(state, *, days=None):
    """Count, compare with the host's limits and say what stands against relying on results. Changes nothing."""
    if days is not None and (type(days) is not int or days < 1):
        raise coded("request_invalid", "Give the window as a whole number of days.")
    window, unusable, _, found = _evaluate(state, days)
    lines, against = {}, []
    for name, (entries, line, limit) in found.items():
        shown = _shown(entries)
        if len(shown) != len(entries):
            own = _judged(name, shown, None, limit, unusable)
            line = own if own["state"] == line["state"] else {**own, "state": line["state"], "reason": HIDDEN}
        lines[name] = line
        if line["state"] != WITHIN:
            against.append(f"{name}: {line['state']}")
    alerts, problem = open_alerts(state)
    against += [f"alert {alert['alert_id']} is open" for alert in alerts] + ([problem] if problem else [])
    against += [] if problem else _missing_entries(state)
    return {"overall": "not within limits" if against else WITHIN, "why": against, "window": window, "limits_file": "named" if os.environ.get(LIMITS_ENV, "").strip() else UNSET,
            "metrics": lines, "open_alerts": alerts, "position_use": "blocked" if against else "not blocked by monitoring",
            "note": "This says nothing about whether a result is right. A breach that nobody recorded yet becomes an alert with record-alerts. Jarvis tells nobody by itself."}


def _missing_entries(state):
    with standing.Standing(state) as held:
        return [held.why] if held.lost else ["The exposure register cannot be read, so it is unknown whether withdrawals are missing."] if held.unmarked else []


def require_within(state):
    """Before a result is used for a position: everything is counted, set and within its limit, and no alert is open."""
    window, unusable, _, found = _evaluate(state, None)
    against = [f"{name}: {line['state']}" for name, (_, line, _) in found.items() if line["state"] != WITHIN]
    alerts, problem = open_alerts(state)
    if alerts or problem:
        against.append(problem or f"{len(alerts)} open alert(s)")
    against += _missing_entries(state)
    if against:
        raise coded("limits_exceeded", "Monitoring is not within limits. " + "; ".join(against) + ". Run monitor to see what is missing.")


# ---------------------------------------------------------------- alerts

def _alerts(conn):
    done = {row["ref"] for row in standing.rows(conn, "acknowledge")}
    return [row for row in standing.rows(conn, "alert") if row["id"] not in done]


def open_alerts(state):
    """(open alerts, problem). An alert shows its measure. Its counts may cover data this request may not know."""
    if not (Path(state) / "journal.sqlite3").is_file():
        return [], None
    try:
        db = Journal.reader(state)
        try:
            delivered = {row["ref"]: row for row in standing.rows(db.db, "alert_delivery")}
            return [{"alert_id": row["id"], "at": row["at"], "metric": row["metric"], "owner": row["owner"], "response": row["response"],
                     **({} if gate.current() else {key: row[key] for key in ("numerator", "denominator", "limit", "window")}),
                     "suspended_item": row.get("item_id"), "file": (delivered.get(row["id"]) or {}).get("status", "no alert folder was named")} for row in _alerts(db.db)], None
        finally:
            db.db.close()
    except (sqlite3.Error, OSError, ValueError, KeyError) as exc:
        return [], f"The alerts on record cannot be read: {exc}"


def _counted(entries, limit=None):
    """Digests of what counts against a limit, by which a later run knows it again. An average only gets worse with an amount above its limit."""
    return {sha256(encode(subject).encode()).hexdigest()[:20] for subject, counts, amount in entries if counts and (limit is None or amount > limit)}


def _accepted(conn, metric):
    """(what counted when a person last acknowledged a breach of this metric, the limit it was compared with), or None."""
    limits = {row["id"]: row["limit"] for row in standing.rows(conn, "alert") if row["metric"] == metric}
    last = next((row for row in reversed(standing.rows(conn, "acknowledge")) if row["ref"] in limits), None)
    if last is None:
        return None
    over = {name for row in standing.rows(conn, "alert_over") if row["ref"] == last["id"] for name in row["counted"]}
    return last["id"], set(last["counted"]) - over, Decimal(limits[last["ref"]])


def _suspend(db, state, wanted, metric, alert):
    for item in standing.active(db.db):
        if (item["kind"], item["subject"]) == (wanted["kind"], wanted["subject"]):
            return item["id"], False  # It is stopped already. A second entry would only need a second person to lift it.
    record = {"by": standing.MONITOR, "reason": f"The limit of {metric} was exceeded. See alert {alert}.", "identity": "Jarvis monitoring, not a person"}
    subject, extra = standing._subject(state, wanted["kind"], wanted["subject"], ask=False)
    return standing.enter(db, "suspend", wanted["kind"], subject, extra, record, lifted_when="A person finds the cause and records why it can be used again."), True


def record_alerts(state, *, days=None):
    """Write one alert for each breach that has none, suspend what the host marked, and put a file in the alert folder.

    A breach that a person acknowledged stays a breach. It makes a new alert only when something counts that did not count
    then, or when the limit is stricter.

    Whatever fails is in the answer, in ``failed``. An alert whose file could not be written is tried again next time.
    """
    window, _, _, found = _evaluate(state, days)
    breaches = {name: (line, limit, entries) for name, (entries, line, limit) in found.items() if line["state"] == BREACH}
    failed, made, marks = [], [], []

    def add(db):
        already = {row["metric"] for row in _alerts(db.db)}
        # Only these can recover and fail again without a new entry. Then the acknowledgement no longer covers them.
        for name in ("missing_sources", "unverified_results"):
            accepted = _accepted(db.db, name)
            fine = _counted((subject, not counts, amount) for subject, counts, amount in found[name][0])
            if accepted and (over := accepted[1] & fine):
                standing.append(db, "alert_over", {"counted": sorted(over)}, accepted[0])
        for name, (line, limit, entries) in breaches.items():
            if name in already:
                continue
            accepted, value = _accepted(db.db, name), _number(limit["limit"], name)
            if accepted and value >= accepted[2] and _counted(entries, value if name == "run_time" else None) <= accepted[1]:
                continue
            body = {"metric": name, "numerator": line["numerator"], "denominator": line["denominator"], "limit": line["limit"], "window": window,
                    "owner": line["owner"], "response": line["response"]}
            if "suspend" in limit:
                try:
                    body["item_id"], new = _suspend(db, state, limit["suspend"], name, "of " + window["to"])
                    marks.extend([body["item_id"]] if new else ())
                except (OSError, ValueError, sqlite3.Error) as exc:
                    body["suspension_failed"] = True
                    failed.append(f"{name}: what the limits file marks could not be suspended. {exc}")
            made.append(standing.append(db, "alert", body))
        return _alerts(db.db)

    try:
        waiting = standing.write(state, add) if breaches or (Path(state) / "journal.sqlite3").is_file() else []
    except (sqlite3.Error, OSError) as exc:
        # The journal does not take it. The file is then the only trace, so it is still written.
        failed.append(f"The alert could not be recorded in the journal: {exc}")
        waiting, made = [{"id": "unrecorded-" + sha256(encode([name, window]).encode()).hexdigest()[:16], "at": window["to"], "metric": name,
                          **{key: line[key] for key in ("numerator", "denominator", "limit", "owner", "response")}, "window": window} for name, (line, *_) in breaches.items()], []
    failed += [f"Item {item}: {problem}" for item in marks if (problem := standing._mark(state, item))]
    failed += _deliver(state, waiting)
    return {"recorded": made, "open_alerts": open_alerts(state)[0], "failed": failed}


def _deliver(state, waiting):
    """Put each open alert that has no file yet in the host's folder. Returns what went wrong."""
    folder = os.environ.get(ALERTS_ENV, "").strip()
    if not folder:
        return []
    failed, done = [], {}
    with suppress(sqlite3.Error, OSError, ValueError):
        db = Journal.reader(state)
        try:
            done = {row["ref"]: row["status"] for row in standing.rows(db.db, "alert_delivery")}
        finally:
            db.db.close()
    for alert in waiting:
        if done.get(alert["id"]) == "written":
            continue
        problem = None
        try:
            if not os.path.isabs(folder) or not Path(folder).is_dir():
                raise OSError(f"The folder named by {ALERTS_ENV} does not exist or is not an absolute path")
            body = {"schema": "jarvis-alert/1", "alert_id": alert["id"], **{key: alert[key] for key in (
                "at", "metric", "numerator", "denominator", "limit", "window", "owner", "response", "item_id", "suspension_failed") if key in alert}}
            with NamedTemporaryFile("w", encoding="utf-8", dir=folder, prefix=".jarvis-", delete=False) as stream:
                stream.write(json.dumps(body, indent=2) + "\n")
            os.replace(stream.name, Path(folder) / f"alert-{alert['id']}.json")
        except OSError as exc:
            problem = str(exc)
            failed.append(f"Alert {alert['id']} has no file: {problem}. Correct the folder and run record-alerts again.")
        if not alert["id"].startswith("unrecorded-") and done.get(alert["id"]) != ("failed" if problem else "written"):
            try:
                standing.write(state, lambda db: standing.append(db, "alert_delivery", {"status": "failed" if problem else "written"}, alert["id"]))
            except (sqlite3.Error, OSError) as exc:
                failed.append(f"The delivery of alert {alert['id']} could not be recorded: {exc}")
    return failed


def acknowledge(state, alert_id, *, reason, by):
    """A named person takes an alert on. What it suspended stays suspended.

    What counts at this moment is kept with it, over all time, so that the same entries make no second alert.
    """
    record = standing.person(by, reason)

    def add(db):
        if alert_id not in {row["id"] for row in _alerts(db.db)}:
            raise coded("alert_unknown", "No open alert has this ID.")
        return standing.append(db, "acknowledge", {**record, "counted": counted}, alert_id)
    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("alert_unknown", "No open alert has this ID.")
    db = Journal.reader(state)
    try:
        metric = next((row["metric"] for row in _alerts(db.db) if row["id"] == alert_id), None)
    finally:
        db.db.close()
    if metric is None:
        raise coded("alert_unknown", "No open alert has this ID.")
    try:
        counted = sorted(_counted(getattr(_Counts(state, datetime.min.replace(tzinfo=timezone.utc), datetime.now(timezone.utc)), metric)()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
        raise coded("record_unreadable", f"The alert stays open: what counts for {metric} cannot be read now, so nobody can say what is acknowledged. {exc}") from None
    return {"alert_id": alert_id, "acknowledged": standing.write(state, add), **record}

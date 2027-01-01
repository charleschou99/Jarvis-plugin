"""Local run evidence and a single append-only, transactional event journal."""
import hashlib
import json
import math
import os
import re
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


# An escape: a whole pair, half of one, or any other.
_ESCAPES = re.compile(r"\\(?:u[dD][89abAB]..\\u[dD][c-fC-F]..|(u[dD][89a-fA-F])|.)", re.DOTALL)


def loads(text, **options):
    """JSON. A record with too many lists inside each other or with half a character is none, like any other that was damaged: nothing can save or send it."""
    try:
        value = json.loads(text, **options)
    except RecursionError:
        raise json.JSONDecodeError("Too deeply nested", "", 0) from None
    if isinstance(text, str) and ("\\ud" in text or "\\uD" in text) and any(found[1] for found in _ESCAPES.finditer(text)):
        raise json.JSONDecodeError("Half a character", "", 0)
    return value


def read(path):
    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise coded("number_out_of_range", f"Non-finite JSON number in {Path(path).name}.")
        return value

    return loads(Path(path).read_text(encoding="utf-8-sig"), parse_float=finite_float, parse_constant=finite_float)


# What Python raises when a stored record lacks a field, holds another type or is no JSON.
MALFORMED = (KeyError, IndexError, TypeError, AttributeError, RecursionError, json.JSONDecodeError, UnicodeError)


class Unreadable(ValueError):
    """A stored record does not have the form it was written with."""
    code = "record_unreadable"


# Every refusal between the brief and the verdict carries one of these codes, for a program that has to decide what comes next. The words
# beside a code may be improved at any time. A code keeps its meaning. The findings of kit/checks.py and kit/readiness.py have codes of their
# own, and so do kit/scope.py, kit/register.py and the access policy. Where one of those already names the matter, it is used here too.
REFUSALS = {
    # The request itself.
    "request_invalid": "A value of the call is missing, malformed or does not go together with another one.",
    "person_missing": "The name of the person who decides, or their reason, is missing.",
    "needs_another_person": "This person may not decide this alone.",
    "secret_given": "The text holds a configured secret.",
    "operation_id_used": "This operation ID belongs to another request.",
    "record_unknown": "There is no record with this ID.",
    "step_missing": "The step that comes before this one is not on record as finished.",
    "record_exists": "Another record is already in this place.",
    "record_changed": "A stored record is not the one that its hash or its successor names.",
    "record_unreadable": "A stored record is damaged. Only a backup repairs it.",
    "file_invalid": "A file does not have the form it needs.",
    "file_unavailable": "A file cannot be opened.",
    "journal_busy": "Another process is writing. Try again.",
    "policy_required": "Only an access policy can allow this.",
    "limits_invalid": "The limits for monitoring are wrong.",
    "limits_exceeded": "A limit for monitoring is exceeded or cannot be judged.",
    "alert_unknown": "There is no open alert with this ID.",
    "standing_unknown": "There is no withdrawal or suspension with this ID.",
    "standing_lifted": "The withdrawal or suspension has ended already.",
    "incident_unknown": "There is no incident with this ID.",
    "incident_open": "The incident is still open.",
    "incident_closed": "The incident is closed.",
    "model_not_configured": "No model provider is set up.",
    "model_answer_invalid": "The answer of the model does not have the form that was asked for.",
    "packet_invalid": "The packet of sources is incomplete or malformed.",
    "configuration_invalid": "The configuration of this installation is wrong.",
    "malformed": "A stored record or a value of the request does not have the expected form.",
    "unexpected": "The step failed for a reason that Jarvis did not foresee.",
    # The idea, its brief and its approval.
    "topic_unknown": "There is no topic with this ID.", "topic_invalid": "The topic file cannot be used.",
    "topic_mismatch": "The records belong to different topics.",
    "question_missing": "The research question is missing.",
    "settings_invalid": "A setting of the idea is malformed.",
    "specification_invalid": "The typed specification is incomplete or malformed.",
    "specification_missing": "The brief has no typed specification.",
    "specification_conflict": "The specification says something else than what would run.",
    "evidence_plan_invalid": "The evidence plan is incomplete or malformed.",
    "protocol_invalid": "The locked protocol is incomplete or malformed.",
    "brief_conflict": "Two parts of the brief contradict each other.",
    "tolerance_too_wide": "Within the stated tolerance a result that passes and one that fails would count as agreement.",
    "duplicate_idea": "The idea repeats saved research.",
    "revision_outdated": "A newer revision of the idea exists.",
    "profile_not_revised": "The request differs from the saved idea.",
    "open_questions": "The brief still has open questions.",
    "brief_changed": "The hash is not the one of the brief that was shown.",
    "review_conflict": "The state of the review does not allow this.",
    "draft_superseded": "A newer draft replaced this one, or changes were requested.",
    "not_approved": "There is no valid approval of exactly this brief.",
    "changed_design": "The design is not the approved one.",
    "not_promising": "The result is exploratory, or it did not meet its criteria clearly, so it cannot be recorded as promising.",
    "training_against_claim": "The training data shows the opposite of what the plan claims.",
    "earlier_rules": "The approval is from before the evidence rules of 0.8.1.",
    "method_missing": "No installed method calculates this.",
    "method_changed": "The code of the method changed since it was bound.",
    "opening_missing": "The holdout was frozen without the checks and the decision of a person that its design needs.",
    "costs_unreconciled": "The period costs that the method reports do not agree with the rows.",
    "costs_missing": "A charge required by the approved schedule was omitted.",
    "costs_wrong": "The charges or returns do not match the approved cost schedule.",
    "method_not_loaded": "A private method of this computer is missing, changed or not set up, so its code does not run.",
    "restart_needed": "The files of Jarvis changed after this program started, so it has to be started again.",
    "method_not_verified": "Nobody verified this method for this idea.",
    "method_does_not_fit": "The method does not calculate what the brief asks for.",
    "method_settings_invalid": "The settings of the method cannot be carried out.",
    "method_cannot_confirm": "This method can never confirm anything.",
    "benchmark_missing": "The brief has no benchmark rule.",
    # The data.
    "registry_invalid": "The list of datasets is wrong.",
    "dataset_unknown": "There is no dataset with this ID and kind.",
    "dataset_mismatch": "The registered observations do not match the approved evidence plan.",
    "dataset_changed": "The registered file or its entry is not the one that was recorded.",
    "dataset_used": "This data was used before, so it is not new.",
    "same_data": "The same data is on record under another dataset ID.",
    "asset_class_missing": "The list of datasets does not say what trades in the file.",
    "rows_not_registered": "Rows were given without a registered dataset.",
    "columns_missing": "The data does not have a column that is needed.",
    "values_missing": "A value that is needed is blank.",
    "file_not_written": "The packet could not be written into the import folder.",
    "values_invalid": "A value is no number, date or other kind that is needed.",
    "number_out_of_range": "A number is not finite, or too large or too small for this data.",
    "date_invalid": "A date is not written as YYYY-MM-DD.",
    "time_invalid": "A date or time is not valid, or cannot be compared.",
    "future_data": "Something was known, decided or entered later than its use needs it.",
    "not_identified": "A row does not say which observation it is, or two rows say the same.",
    "duplicate_observation": "An observation stands in the data twice.",
    "periods_inconsistent": "The rows of one period do not share their times.",
    "periods_overlap": "A period starts before the one before it ended.",
    "no_rows": "Nothing is left to calculate with.",
    "too_few_instruments": "A period has fewer instruments than the rule needs.",
    "too_little_data": "There are too few observations for this.",
    "ledger_invalid": "The trades and the daily marks do not agree.",
    "split_missing": "The dataset has no recorded split.",
    "split_recorded": "The dataset already has another split, and a split is final.",
    "split_one_sided": "The split leaves one side empty.",
    "split_does_not_fit": "The recorded split is not the one that this study needs.",
    "holding_periods_unchecked": "The split was recorded without holding periods, and some cross it.",
    # The study, its second calculation and its review.
    "study_required": "This step needs a finished study of the right partition.",
    "study_failed": "A failed study supports no conclusion.",
    "preflight_failed": "The checks before a study found a reason not to start it.",
    "build_not_approved": "This build of Jarvis may not be used here.",
    "not_in_good_standing": "Something this rests on was withdrawn or suspended.",
    "calculation_refused": "The method cannot calculate with these rows.",
    "not_fitted": "The parameters of the training run are missing.",
    "result_differs": "The method and the approved specification give different results.",
    "evidence_not_verified": "The stored result could not be reproduced.",
    "log_missing": "Nothing was said about earlier work.", "log_invalid": "The log of earlier work is malformed.",
    "answer_invalid": "The answer to a packet does not have the form that the packet asks for.",
    "packet_unknown": "This packet was not handed out for this study.",
    "packet_stale": "The study changed after the packet was handed out.",
    "packet_answered": "This packet was answered already.",
    "no_failed_comparison": "There is no failed comparison to decide about.",
    "independent_calculation_disagrees": "A second calculation gave another result.",
    "rounds_used": "The study had all its rounds of objections.",
    "objection_unknown": "There is no open objection with this ID.",
    # The holdout, the confirmation and the verdict.
    "already_opened": "The holdout is open, so this comes too late.",
    "already_frozen": "The choices for this data were frozen by another training run.",
    "not_frozen": "The training run was not frozen for exactly these inputs.",
    "training_changed": "The training run or its data is not what was recorded.",
    "readiness_stale": "The check of the study that was decided on is not the current one.",
    "warnings_open": "A warning is open that the person did not accept, or something was accepted that is no open warning.",
    "waiting_for_custodian": "The custodian has not given out the held-out rows.",
    "custody": "The custody of the held-out rows cannot be shown.",
    "holdout_rows_exposed": "A file holds rows of a holdout that is still sealed.",
    "one_dataset_only": "A confirmation takes one dataset.",
    "confirmation_used": "The design had its one confirmation.",
    "confirmation_running": "Another study holds the one confirmation of this design.",
    "confirmation_not_claimed": "This study does not hold the confirmation of its design, or no longer.",
    "looks_not_recorded": "The study is from before looks at data were recorded.",
    "register_not_shared": "Only this records folder was searched for earlier looks.",
    "register_unavailable": "The register of earlier looks cannot be used.",
    "uncertain_history": "The available history cannot establish independence.",
    "incomplete_history": "The register lacks part of the original shared history.",
    "overlap": "Another history contains observations from this holdout.",
    "anchor_missing": "This study requires the independently retained history reference.",
    "anchor_damaged": "The saved history requirement is missing or inconsistent.",
    "holdout_used": "The holdout was seen before.",
    "evidence_incomplete": "What a conclusion needs is not on record.",
    "no_criteria": "The approved brief has no structured validation criteria.",
    "criteria_not_met": "The result misses the approved criteria.",
    "not_independent": "The result is from training or synthetic data.",
    "not_confirmed": "The result does not reach the grade confirmed.",
    "attempts_unknown": "How much was tried before is not on record.",
    "not_countable": "The number of attempts is unknown or above a limit.",
    "not_allowed_to_count": "This request may not see everything that has to be counted.",
    "series_not_taken": "This return series cannot be supplied.",
}


def coded(code, text, findings=()):
    """The error of a refusal: a ValueError with its words, its code and, where there are any, findings as in kit/checks.py.

    It is a plain ValueError on purpose. Its words are written for a person, unlike those of the errors that Python derives from ValueError,
    and several places tell the two apart by the type.
    """
    problem = ValueError(text)
    problem.code = code
    if findings:
        problem.findings = list(findings)
    return problem


@contextmanager
def coding(code):
    """Give a refusal from code that knows no codes, such as an installed method, this one."""
    try:
        yield
    except ValueError as problem:
        if type(problem) is ValueError and not hasattr(problem, "code"):
            problem.code = code
        raise


def described(problem):
    """What a program needs to know about an error: {"code"} and, if there are any, {"findings"}. {} for an error without a known kind.

    An error that was wrapped on its way keeps the code of the one that caused it.
    """
    seen = problem
    while seen is not None:
        findings = [item for item in getattr(seen, "findings", None) or getattr(seen, "problems", None) or () if isinstance(item, dict) and "code" in item]
        code = getattr(seen, "code", None) or getattr(getattr(seen, "decision", None), "code", None)
        if not isinstance(code, str):  # The number of an HTTP answer is no code of Jarvis.
            code = findings[0]["code"] if findings else None
        if code:
            return {"code": code, **({"findings": findings} if findings else {})}
        problem, seen = seen, seen.__cause__
    if isinstance(problem, sqlite3.OperationalError) and getattr(problem, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or isinstance(problem, TimeoutError):
        return {"code": "journal_busy"}
    if isinstance(problem, MALFORMED):
        return {"code": "malformed"}
    if isinstance(problem, LookupError):
        return {"code": "record_unknown"}
    return {"code": "file_unavailable"} if isinstance(problem, OSError) else {}


def forgiving(db):
    """A letter that is no longer Unicode damages its own record, not every record that is read with it."""
    db.text_factory = lambda raw: raw.decode("utf-8", "replace")
    return db


def told(exc):
    """What a person is told about an error. Python's own words for a damaged record, such as 'revisit', say nothing to them."""
    if isinstance(exc, MALFORMED) or isinstance(exc, sqlite3.OperationalError) and any(words in str(exc) for words in ("malformed JSON", "Could not decode")):
        return ("Jarvis stopped, because a stored record that this needs, or a value in the request, does not have the expected form "
                f"({type(exc).__name__}). Nothing may rely on it. Check the request. If it is right, restore the state folder from a backup.")
    return clean(str(exc))


def cause(exc):
    """The same beside the name of the record that cannot be read. It holds no path and none of Python's own words."""
    if isinstance(exc, MALFORMED):
        return "It does not have the form it was written with. Restore the state folder from a backup."
    if isinstance(exc, OSError):
        return f"The file cannot be opened ({type(exc).__name__})."
    return clean(str(exc))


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


TRACE_ISSUE = {"detector": "telemetry", "stage": "trace", "expected": "Trace delivery",
               "observed": "Tracing initialization or export failed", "affected": "Trace evidence", "status": "open"}


def damaged_runs(conn):
    """The rows of the journal that no list can show, because an ID or another plain field is missing or of another kind."""
    wrong = " OR ".join([*(f"typeof({name})<>'text'" for name in ("id", "factory", "action", "created", "status", "input", "telemetry")), "id=''",
                         "typeof(parent) NOT IN ('text', 'null')", "typeof(output) NOT IN ('text', 'null')"])
    return [{"record": f"row {number} of the journal", "run_id": run_id if isinstance(run_id, str) and run_id else None,
             "what": "This run cannot be read, so it counts for nothing here. Restore the state folder from a backup."}
            for number, run_id in conn.execute(f"SELECT rowid, id FROM runs WHERE {wrong} ORDER BY rowid")]


class Journal:
    def __init__(self, directory, *, timeout=None):
        self.timeout = timeout
        self.replays = None
        from . import gate
        gate.entered()
        self.deadline = monotonic() + timeout if timeout is not None else None
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.db = forgiving(sqlite3.connect(directory / "journal.sqlite3", timeout=0.05 if timeout else 15))
        self.db.row_factory = sqlite3.Row
        # Only deliberately enrolled journals ask their writer for this capability.
        self.db.create_function("jarvis_history_writer_084", 0, lambda: 1)
        from . import archive, attempts, standing
        try:
            self._wait(self.db.executescript, archive.SCHEMA + attempts.SCHEMA + standing.SCHEMA + """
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
        from . import gate
        gate.entered()
        instance = cls.__new__(cls)
        instance.timeout = instance.deadline = instance.replays = None
        instance._records_folder = Path(directory).resolve()
        if snapshot is not None:
            from .warm import memory_database
            instance.db = memory_database(snapshot)
            return instance
        instance.db = forgiving(sqlite3.connect((Path(directory) / 'journal.sqlite3').resolve().as_uri() + '?mode=ro', uri=True))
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
                raise coded("record_unknown", "Unknown trial prompt. Use the same factory and --state as trial-prompt.")
            return None
        return loads(row["task"])

    def start(self, factory, action, parent, payload, telemetry):
        run_id = uuid.uuid4().hex
        with self.write():
            if parent:
                self.get(parent)
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                            (run_id, factory, action, now(), parent, "running", encode(clean(payload)), None, encode(telemetry)))
            if action == "study":
                # In the same transaction, so there is no study without an attempt on record.
                from . import attempts
                attempts.register(self, run_id, parent, payload.get("arguments") or {})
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
                issues.append(TRACE_ISSUE)
            self.db.executemany("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                                [(now(), run_id, "issue", encode(clean(item))) for item in issues])
            from . import attempts, outcomes
            attempts.close(self, run_id, status)
            outcomes.archive_study(self, run_id)
            outcomes.index_run(self, run_id)
            if status == "ok":
                outcomes.witness(self, run_id)

    def trace_finished(self, run_id, telemetry):
        """Store how trace delivery ended, after the output itself was recorded."""
        from . import outcomes
        with self.write():
            reported = self.get(run_id)["telemetry"]["status"] == "error"
            # The receipt covers the telemetry, so the two change together.
            with outcomes.resealed(self, run_id):
                self.db.execute("UPDATE runs SET telemetry=? WHERE id=?", (encode(clean(telemetry)), run_id))
            if telemetry["status"] == "error" and not reported:
                self.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                                (now(), run_id, "issue", encode(TRACE_ISSUE)))

    def contains(self, run_id):
        return self._wait(self.db.execute, "SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone() is not None

    def get(self, run_id):
        row = self._wait(self.db.execute, "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise coded("record_unknown", "Unknown run ID.")
        result = dict(row)
        if not all(isinstance(result[key], str) for key in ("factory", "action", "created", "status")) or not isinstance(result["parent"], str | None):
            raise Unreadable(f"The run {run_id} cannot be read. Nothing may rely on this run. Restore the state folder from a backup.")
        for key in ("input", "output", "telemetry"):
            try:
                result[key] = loads(result[key]) if result[key] else None
            except MALFORMED:
                raise Unreadable(f"The {key} of the run {run_id} cannot be read. Nothing may rely on this run. Restore the state folder from a backup.") from None
        return result

    def entries(self, run_id=None, tolerant=False):
        """The events in order. With ``tolerant`` an event that cannot be read says so, for a list that shows the rest."""
        query = """SELECT e.*,r.factory,r.telemetry FROM events e JOIN runs r ON r.id=e.run_id"""
        rows = self.db.execute(query + (" WHERE e.run_id=?" if run_id else "") + " ORDER BY seq",
                               (run_id,) if run_id else ())
        for row in rows:
            record = dict(row)
            telemetry = record.pop("telemetry")
            try:
                shown = {"trace_id": loads(telemetry).get("trace_id"), "details": loads(record["details"])}
                encode({**record, **shown})
            except MALFORMED:
                if not tolerant:
                    raise Unreadable(f"Event {record['seq']} of the journal, or the run it belongs to, cannot be read. Restore the state folder from a backup.") from None
                record, shown = {name: value for name, value in record.items() if not isinstance(value, bytes)}, {"trace_id": None, "details": None, "unreadable": True}
            record.update(shown)
            yield record

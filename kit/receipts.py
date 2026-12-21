"""Claim receipts: what is established about each claim, and the document gate.

Every figure and factual sentence on a Jarvis page carries a receipt of exactly one kind,
recorded here as an immutable *claim* with a unique ``claim_id`` (``CLAIM_ID``: lowercase
letters, ``_`` and ``-``, no digits, because every ``[[id]]`` renders as visible text):

``computed``  a script produced the value from journaled reads of registered data. The
              receipt pins the script bytes (sha256), the inputs (dataset, role, partition
              and its sha256), the plain-language definition and the value. Jarvis runs
              the script itself; the author never types the value.
``sourced``   a capture on disk backs the statement: a locator, the capture (path and
              sha256) and the excerpt, which must occur in the capture. ``jarvis:split/<id>``
              points at a recorded split, whose rule Jarvis writes as the capture. Any other
              capture must be a saved source approved by hash under the same locator.
``judgment``  the author's opinion, labelled on the page; it may depend on other claims.

``standing(state, claim_id)`` is the one place anything learns how far a claim can be
trusted: its grade, the facts behind it (who did what, through which channel), the notes a
person should look at before signing, and the problems that break it. ``grade``,
``check_claim``, the chat tools and the page all read it.

Grades, lowest first:
  computed: invalid       the script or an input partition no longer matches the receipt
            disputed      a second calculation disagreed, or the latest rerun of the
                          unchanged script on unchanged inputs gave another value
            recorded      the receipt exists and its bytes match
            regenerated   the latest rerun gave the identical value
            recalculated  regenerated, and a second calculation agreed
            signed        recalculated, and a person signed it on the review page
  sourced:  invalid, unapproved, excerpt_matched;   judgment: judgment

Facts carry ``by`` (``jarvis``, ``assistant``, ``command_line`` or ``person``) and
``channel`` (None, ``chat``, ``command_line`` or ``review_page``). Both are decided by the
surface a call came in on (``who``: the chat tools pass ``chat``, ``run.py`` passes
``command_line``), never by a name the caller types. A name such as ``reviewer`` or
``submitted_by`` is kept as a ``label`` and never shown as if Jarvis knew it. Records made
before channels were kept read as the assistant's, with ``recorded_before_channels``.

Refusals are kept only for what Jarvis can establish: a changed hash, an approval that does
not exist, an excerpt that is not in its capture, a script that fails, a value that is
neither a number nor a cell of the data, an input that was not read through a recorded
split, and recording a byte-identical script on the same data again after it was disputed.
What only looks suspicious (a number the description does not state, a filter on a word,
a second program of the same form, the same value with every row removed) is a note.

Script contract (``run_script``, for first and second calculations): Jarvis copies the
script into a fresh temporary directory, writes ``request.json`` (``{"inputs": {name:
[row, ...]}, **extra}``, every cell a string) and runs ``python -I -B script request.json
result.json`` there. The script exits 0 and writes ``{"values": {key: number-or-string}}``.

Storage: tables created lazily on the journal, append-only by trigger; split captures
under ``<state>/claims/captures``.
"""
import ast
from hashlib import sha256 as _sha256
import html
import json
import math
import unicodedata
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

from . import datasets, exploration, plain_words, program_identity, script_constants
from .refusals import Refused, finding  # noqa: F401  (Refused re-exported for callers)
from .store import Journal, digest, encode, now


CLAIM_ID = r"[a-z][a-z_-]{0,63}"
KINDS = ("computed", "sourced", "judgment")
JUDGMENT_LABEL = "Judgment:"
NUMBER_TOKEN = r"\d+(?:[.,]\d+)*"
COMPUTED_GRADES = ("invalid", "disputed", "recorded", "regenerated", "recalculated", "signed")
SOURCED_GRADES = ("invalid", "unapproved", "excerpt_matched")
JUDGMENT_GRADES = ("judgment",)
MINIMUM_GRADES = ("recorded", "regenerated", "recalculated", "signed")
# The surfaces that call this module, and who a call through each is recorded as. The
# review page records a person's decision through the sign-off module, never through here.
CHANNELS = {"chat": "assistant", "command_line": "command_line"}

_TABLES = """
CREATE TABLE IF NOT EXISTS claim_receipts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claim_regenerations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL, record TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS claim_receipts_no_update BEFORE UPDATE ON claim_receipts
    BEGIN SELECT RAISE(ABORT, 'claim receipts are append-only'); END;
CREATE TRIGGER IF NOT EXISTS claim_receipts_no_delete BEFORE DELETE ON claim_receipts
    BEGIN SELECT RAISE(ABORT, 'claim receipts are append-only'); END;
CREATE TRIGGER IF NOT EXISTS claim_regenerations_no_update BEFORE UPDATE ON claim_regenerations
    BEGIN SELECT RAISE(ABORT, 'claim regenerations are append-only'); END;
CREATE TRIGGER IF NOT EXISTS claim_regenerations_no_delete BEFORE DELETE ON claim_regenerations
    BEGIN SELECT RAISE(ABORT, 'claim regenerations are append-only'); END;
"""

_CLAIM_RE = re.compile(CLAIM_ID)
_TOKEN_RE = re.compile(NUMBER_TOKEN)
_VALUE_MARKER = re.compile(r"\{\{([^{}]*)\}\}")
_CITE_MARKER = re.compile(r"\[\[([^\[\]]*)\]\]")
_ANY_MARKER = re.compile(r"\{\{([^{}]*)\}\}|\[\[([^\[\]]*)\]\]")
_SPLIT_LOCATOR = re.compile(r"jarvis:split/(.+)", re.DOTALL)
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")
_INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_STDERR_TAIL = 2000


# ---------------------------------------------------------------- who and how

def who(channel):
    """``{"by", "channel"}`` for a call that came in on ``channel`` (a key of ``CHANNELS``).
    Raises ``Refused("invalid_option")`` for anything else, ``review_page`` included."""
    if channel not in CHANNELS:
        raise Refused("invalid_option", f"channel must be one of {', '.join(CHANNELS)}.")
    return {"by": CHANNELS[channel], "channel": channel}


def recorded_by(record):
    """``by`` and ``channel`` of a stored record (a claim, an approval, a second calculation).
    A record made before channels were kept reads as the assistant's, with no channel."""
    if record.get("channel") in CHANNELS:
        return {"by": CHANNELS[record["channel"]], "channel": record["channel"]}
    return {"by": "assistant", "channel": None, "recorded_before_channels": True}


# ---------------------------------------------------------------- storage helpers

def _writer(state):
    db = Journal(state)
    try:
        db.db.executescript(_TABLES)
    except sqlite3.Error:
        db.db.close()
        raise
    return db


def _query(state, sql, params=()):
    """Records for a read-only query; an absent journal or table yields no rows."""
    if not (Path(state) / "journal.sqlite3").exists():
        return []
    db = Journal.reader(state)
    try:
        return [json.loads(row["record"]) for row in db.db.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        db.db.close()


def _insert_claim(state, record):
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("INSERT INTO claim_receipts(claim_id, kind, record) VALUES (?, ?, ?)",
                          (record["claim_id"], record["kind"], encode(record)))
    except sqlite3.IntegrityError:
        raise Refused("claim_exists", f"Claim already recorded: {record['claim_id']}.",
                      subject=record["claim_id"]) from None
    finally:
        db.db.close()
    return json.loads(encode(record))


def _seal(record):
    return {**record, "receipt_sha256": digest(record)}


def _check_new_id(state, claim_id):
    if not isinstance(claim_id, str) or not _CLAIM_RE.fullmatch(claim_id):
        raise Refused("invalid_claim_id", f"Claim ids must match {CLAIM_ID}.",
                      subject=claim_id if isinstance(claim_id, str) else None)
    if _query(state, "SELECT record FROM claim_receipts WHERE claim_id=?", (claim_id,)):
        raise Refused("claim_exists", f"Claim already recorded: {claim_id}.", subject=claim_id)


def _split_record(state, dataset_id):
    if not (Path(state) / "journal.sqlite3").exists():
        return None
    db = Journal.reader(state)
    try:
        return datasets.split_record(db, dataset_id)
    except sqlite3.OperationalError:
        return None
    finally:
        db.db.close()


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_value(value):
    return _is_number(value) or isinstance(value, str)


def _sha_file(path):
    return _sha256(Path(path).read_bytes()).hexdigest()


def _intact_bytes(path, sha256):
    """The bytes at ``path`` when they still hash to ``sha256``; otherwise None."""
    try:
        code = Path(path).read_bytes()
    except (OSError, TypeError):
        return None
    return code if _sha256(code).hexdigest() == sha256 else None


def _collapse(text):
    return re.sub(r"\s+", " ", text)


def _normalise(text):
    """What a reader sees: HTML entities unescaped, then Unicode NFKC (so "&half;", "½",
    "¹²" and "⑫" become plain digits)."""
    return unicodedata.normalize("NFKC", html.unescape(text))


def _tokens(text):
    return _TOKEN_RE.findall(_normalise(text))


def program_sha256(code):
    """The form of a program with no result label (``program_identity.form``)."""
    return program_identity.form(code)


# ---------------------------------------------------------------- script runner

def _child_env(directory):
    """A minimal environment: no inherited credentials, temp files inside the run directory."""
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
    env.update({"TEMP": directory, "TMP": directory, "TMPDIR": directory})
    return env


def _kill_tree(process):
    try:
        if os.name == "nt":
            taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
            if taskkill.is_file():
                subprocess.run([str(taskkill), "/F", "/T", "/PID", str(process.pid)],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=30, check=False)
        else:
            import signal
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        process.kill()
    except OSError:
        pass


def _tail(path):
    try:
        text = Path(path).read_bytes()[-_STDERR_TAIL:].decode("utf-8", "replace")
    except OSError:
        return ""
    return text.strip()


def run_script(script, inputs, *, extra=None, timeout=60, with_program=False):
    """Run a script under the contract in the module docstring.

    ``script`` is a path; ``inputs`` maps input names to row lists; ``extra`` is merged
    into ``request.json`` (``kit/recompute.py`` passes ``{"claim_id": ...}``).

    Returns ``{"script_sha256": str, "values": {key: value, ...}}``; with
    ``with_program=True`` also ``"code"``, the exact bytes that ran.
    Raises ``Refused("script_missing")`` if the path is not a file and
    ``Refused("script_failed")`` on a non-zero exit, timeout, missing or malformed
    ``result.json``, or a value that is not a finite number or a string.
    """
    if not isinstance(script, (str, os.PathLike)) or not Path(script).is_file():
        raise Refused("script_missing", "The script is not a file.")
    if not _is_number(timeout) or timeout <= 0:
        raise ValueError("timeout must be a positive finite number of seconds.")
    if not isinstance(inputs, dict) or not all(isinstance(name, str) for name in inputs):
        raise ValueError("inputs must map input names to row lists.")
    if extra is not None and not isinstance(extra, dict):
        raise ValueError("extra must be a dict.")
    try:
        code = Path(script).read_bytes()
    except OSError:
        raise Refused("script_missing", "The script could not be read.") from None
    script_sha256 = _sha256(code).hexdigest()
    request = dict(extra or {})
    request["inputs"] = inputs  # extra can never replace the gated inputs
    request_bytes = encode(request).encode("utf-8")

    directory = tempfile.mkdtemp(prefix="jarvis-run-")
    try:
        copy = os.path.join(directory, "script.py")
        request_path = os.path.join(directory, "request.json")
        result_path = os.path.join(directory, "result.json")
        stdout_path = os.path.join(directory, "stdout.txt")
        stderr_path = os.path.join(directory, "stderr.txt")
        with open(copy, "xb") as handle:
            handle.write(code)
        with open(request_path, "xb") as handle:
            handle.write(request_bytes)
        options = {}
        if os.name == "nt":
            options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            options["start_new_session"] = True
        with open(stdout_path, "xb") as out, open(stderr_path, "xb") as err:
            process = subprocess.Popen([sys.executable, "-I", "-B", copy, request_path, result_path],
                                       cwd=directory, env=_child_env(directory), stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=err, shell=False, **options)
            try:
                code_ = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_tree(process)
                process.wait()
                raise Refused("script_failed", f"The script did not finish within {timeout} seconds.") from None
            except BaseException:
                _kill_tree(process)
                process.wait()
                raise
        if code_ != 0:
            detail = _tail(stderr_path)
            raise Refused("script_failed", f"The script exited with status {code_}."
                          + (f" stderr: {detail}" if detail else ""))
        if not os.path.isfile(result_path) or os.path.islink(result_path):
            raise Refused("script_failed", "The script wrote no result.json.")
        try:
            with open(result_path, "rb") as handle:
                raw = handle.read()

            def finite(token):
                number = float(token)
                if not math.isfinite(number):
                    raise ValueError("non-finite number")
                return number

            result = json.loads(raw.decode("utf-8"), parse_float=finite, parse_constant=finite)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise Refused("script_failed", "result.json is not valid UTF-8 JSON with finite numbers.") from None
        values = result.get("values") if isinstance(result, dict) else None
        if not isinstance(values, dict):
            raise Refused("script_failed", 'result.json must be {"values": {...}}.')
        for key, value in values.items():
            if not _is_value(value):
                raise Refused("script_failed", f"Value {key!r} is not a finite number or a string.")
            if isinstance(value, str):
                try:
                    value.encode("utf-8")
                except UnicodeEncodeError:  # a lone surrogate would break every later write of the value
                    raise Refused("script_failed", f"Value {key!r} is not valid text.") from None
        if with_program:
            return {"script_sha256": script_sha256, "code": code, "values": values}
        return {"script_sha256": script_sha256, "values": values}
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------- recording


def record_computed(state, claim_id, *, script, inputs, definition, value_key=None, decimals=None,
                    unit=None, tolerance=0, channel="command_line"):
    """Run ``script`` on journaled reads and record a computed claim.

    ``inputs`` maps an input name to ``{"read_id": str}`` (a read journaled by
    ``exploration.read_partition``); anything else is ``input_not_gated``. ``value_key``
    (default ``claim_id``) selects the value. ``decimals`` (None or 0-12) is display only.
    ``tolerance`` is the absolute tolerance of the second calculation: nonzero only with
    ``decimals`` and at most half a unit of the last decimal shown. ``unit`` is optional
    single-line text of at most 40 characters. ``channel`` is the surface the call came in
    on (``who``); the chat tools pass ``chat``.

    Refusals: invalid_claim_id, claim_exists, definition_missing, invalid_option,
    input_not_gated, unknown_read, source_changed (a read's dataset registration changed
    since its split), script_missing, script_failed, value_missing, invalid_value,
    text_value_not_in_data (a text value that is not exactly a cell of the input rows) and
    recompute_disagreed (these exact script bytes on these partitions were already
    disputed under another claim).

    Returns (and stores) the claim: ``claim_id``, ``kind``, ``definition``, ``script_path``,
    ``script_sha256``, ``program_sha256`` and ``program_form`` (``program_identity.form``
    without and with the result label), ``inputs`` ({name: {read_id, dataset_id, role,
    partition_id, sha256}}), ``value_key``, ``value``, ``decimals``, ``unit``,
    ``tolerance``, ``by``, ``channel``, ``recorded_at`` and ``receipt_sha256``.
    """
    caller = who(channel)
    _check_new_id(state, claim_id)
    if not isinstance(definition, str) or not definition.strip():
        raise Refused("definition_missing", "A computed claim needs a plain-language definition.",
                      subject=claim_id)
    if value_key is None:
        value_key = claim_id
    if not isinstance(value_key, str) or not value_key:
        raise Refused("invalid_option", "value_key must be a nonempty string.", subject=claim_id)
    if decimals is not None and (not isinstance(decimals, int) or isinstance(decimals, bool)
                                 or not 0 <= decimals <= 12):
        raise Refused("invalid_option", "decimals must be None or an integer from 0 to 12.", subject=claim_id)
    if unit is not None and (not isinstance(unit, str) or not unit.strip() or _CONTROL.search(unit)
                             or len(unit) > 40):
        raise Refused("invalid_option", "unit must be None or nonempty single-line text of at most 40 characters.",
                      subject=claim_id)
    if not _is_number(tolerance) or tolerance < 0:
        raise Refused("invalid_option", "tolerance must be a finite number >= 0.", subject=claim_id)
    if tolerance and (decimals is None or tolerance > _tolerance_limit(decimals)):
        raise Refused("invalid_option", "A tolerance must be no wider than half a unit of the last decimal the page "
                      "shows: give decimals, and a tolerance of at most 0.5 at 0 decimals, 0.05 at 1, and so on.",
                      subject=claim_id)
    if not isinstance(inputs, dict) or not inputs:
        raise Refused("input_not_gated", "A computed claim needs at least one journaled read as input.",
                      subject=claim_id)
    for name, spec in inputs.items():
        if (not isinstance(name, str) or not _INPUT_NAME.fullmatch(name) or not isinstance(spec, dict)
                or set(spec) != {"read_id"} or not isinstance(spec["read_id"], str)):
            raise Refused("input_not_gated", f"Input {name!r} must be exactly {{'read_id': <journaled read>}}.",
                          subject=claim_id)
    pinned, rows = {}, {}
    for name, spec in inputs.items():
        try:
            read = exploration.get_read(state, spec["read_id"])
        except Refused:
            raise Refused("unknown_read", f"Unknown read for input {name!r}.", subject=claim_id) from None
        try:
            rows[name] = exploration.read_rows(state, spec["read_id"])
        except Refused as error:
            if error.reason == "unknown_read":
                raise Refused("unknown_read", f"Unknown read for input {name!r}.", subject=claim_id) from None
            raise Refused("input_not_gated", f"Input {name!r} no longer matches its recorded partition.",
                          subject=claim_id) from None
        pinned[name] = {"read_id": read["read_id"], "dataset_id": read["dataset_id"], "role": read["role"],
                        "partition_id": read["partition_id"], "sha256": read["sha256"]}
    _require_current_sources(state, pinned, claim_id)
    try:
        ran = run_script(script, rows, with_program=True)
    except Refused as error:
        raise Refused(error.reason, str(error), subject=claim_id, findings=error.findings) from None
    values = ran["values"]
    if value_key not in values:
        raise Refused("value_missing", f"The script produced no value named {value_key!r}.", subject=claim_id)
    value = values[value_key]
    if not _is_value(value) or (isinstance(value, str) and (not value.strip() or _CONTROL.search(value))):
        raise Refused("invalid_value", "The value must be a finite number or nonempty single-line text.",
                      subject=claim_id)
    if isinstance(value, str) and decimals is not None:
        raise Refused("invalid_option", "decimals applies to numeric values only.", subject=claim_id)
    if isinstance(value, str) and not any(value == cell for table in rows.values() for row in table
                                          for cell in row.values()):
        raise Refused("text_value_not_in_data", "A calculated text value must be a label that occurs, exactly, as "
                      "a cell of the input rows (a ticker, a date, a category).", subject=claim_id)
    _refuse_disputed_twin(state, claim_id, ran["script_sha256"], pinned)
    record = {"claim_id": claim_id, "kind": "computed", "definition": definition,
              "script_path": str(Path(script).absolute()), "script_sha256": ran["script_sha256"],
              "program_sha256": program_identity.form(ran["code"]),
              "program_form": program_identity.form(ran["code"], value_key),
              "inputs": pinned, "value_key": value_key, "value": value, "decimals": decimals,
              "unit": unit, "tolerance": tolerance, **caller, "recorded_at": now()}
    return _insert_claim(state, _seal(record))


def _tolerance_limit(decimals):
    """The widest tolerance for a value shown with ``decimals``: half a unit of the last shown digit."""
    return 0.5 * 10 ** (-decimals)


def same_without_data(script, rows, value_key, value, *, extra=None):
    """True when ``script``, run once more with every input row removed, exits cleanly and
    gives ``value`` again under ``value_key``: the value need not come from the data. A
    true count of zero does this too, so it is only ever a note."""
    try:
        again = run_script(script, {name: [] for name in rows}, extra=extra)
    except Refused:
        return False
    return value_key in again["values"] and encode(again["values"][value_key]) == encode(value)


def _require_current_sources(state, pinned, claim_id):
    """Refuse source_changed when a read's dataset is in the default catalog and its current
    metadata no longer equals the source of the split the read was taken under."""
    from . import dataset_proposals
    catalog = dataset_proposals.catalog(state)
    for name, item in pinned.items():
        entry = catalog.get(item["dataset_id"])
        if entry is None:
            continue  # not checkable: the dataset is not in the default catalog
        record = _split_record(state, item["dataset_id"])
        if record is None or record["source"] != datasets.metadata(item["dataset_id"], entry):
            raise Refused("source_changed", f"Input {name!r}: the registration of {item['dataset_id']} changed "
                          "after this read's split was recorded.", subject=claim_id)


def _partitions(pinned):
    return sorted((item["partition_id"], item["sha256"]) for item in pinned.values())


def _refuse_disputed_twin(state, claim_id, script_sha256, pinned):
    """Refuse recompute_disagreed when these exact script bytes on these partitions already back a
    disputed claim. A program of the same form is a note instead (``same_form_as_disputed``)."""
    from . import recompute
    for other in claims(state):
        if (other["kind"] == "computed" and other["script_sha256"] == script_sha256
                and _partitions(other["inputs"]) == _partitions(pinned)
                and recompute.status(state, other["claim_id"])["state"] == "disagreed"):
            raise Refused("recompute_disagreed", f"The same script on the same inputs was disputed as "
                          f"{other['claim_id']}; fix the script instead of recording it again.", subject=claim_id)


def form_of(record):
    """The result-label form of a computed claim's program: stored, or worked out from the
    script while its bytes still match. None when neither is possible."""
    if record.get("program_form"):
        return record["program_form"]
    code = _intact_bytes(record.get("script_path"), record["script_sha256"])
    return program_identity.form(code, record["value_key"]) if code is not None else None


def _is_catalog_dataset(state, data):
    """True when these bytes are a dataset in the default catalog (raw, CRLF->LF or LF->CRLF)."""
    from . import dataset_proposals
    known = {entry.get("sha256") for entry in dataset_proposals.catalog(state).values()}
    lf = data.replace(b"\r\n", b"\n")
    return bool(known & {_sha256(variant).hexdigest() for variant in (data, lf, lf.replace(b"\n", b"\r\n"))})


def _word_char(char):
    return char.isalnum() or char == "_"


def _occurs_on_boundaries(excerpt, text):
    """True when ``excerpt`` occurs in ``text`` starting and ending on word boundaries: not
    inside a run of letters and digits (``31`` is not in ``2031``) and not strictly inside
    a number token (``05`` is not in ``0.05``)."""
    spans = [match.span() for match in _TOKEN_RE.finditer(text)]
    start = text.find(excerpt)
    while start != -1:
        end = start + len(excerpt)
        inside_word = ((start > 0 and _word_char(text[start - 1]) and _word_char(text[start]))
                       or (end < len(text) and _word_char(text[end - 1]) and _word_char(text[end])))
        if not inside_word and not any(a < start < b or a < end < b for a, b in spans):
            return True
        start = text.find(excerpt, start + 1)
    return False


def split_capture(record):
    """The capture Jarvis writes for ``jarvis:split/<id>``: the split's rule only
    (``kit.store.encode`` of ``record["rule"]``), never its hashes, counts or proposal text."""
    return encode(record["rule"]).encode("utf-8")


def record_sourced(state, claim_id, *, locator, excerpt, capture=None):
    """Record a sourced claim backed by a capture on disk.

    For ``locator == "jarvis:split/<dataset_id>"`` the capture is omitted and Jarvis writes
    the split's rule (``split_capture``) under the state directory; other ``jarvis:``
    locators are ``unsupported_locator``. Otherwise ``capture`` is the path of a saved copy
    whose bytes must be an approved source under ``locator`` (equal, or plus a ``#``
    fragment; ``source_approvals.approval_for``).

    ``excerpt`` must occur in the capture, whitespace runs collapsed and case kept, on word
    boundaries (``_occurs_on_boundaries``). Refusals: invalid_claim_id, claim_exists,
    invalid_option, unsupported_locator, capture_missing, input_not_gated (the capture is a
    catalogued dataset), excerpt_not_in_capture, source_not_approved, locator_not_approved.

    Returns (and stores) ``claim_id``, ``kind``, ``locator``, ``capture_path``,
    ``capture_sha256``, ``excerpt``, ``recorded_at`` and ``receipt_sha256``.
    """
    _check_new_id(state, claim_id)
    if not isinstance(locator, str) or not locator.strip():
        raise Refused("invalid_option", "locator must be a nonempty string.", subject=claim_id)
    if locator.startswith("jarvis:"):
        match = _SPLIT_LOCATOR.fullmatch(locator)
        if match is None:
            raise Refused("unsupported_locator", "Only jarvis:split/<dataset_id> is supported.", subject=claim_id)
        if capture is not None:
            raise Refused("invalid_option", "Jarvis writes the capture for a jarvis:split locator; omit it.",
                          subject=claim_id)
        record = _split_record(state, match.group(1))
        if record is None:
            raise Refused("capture_missing", f"No recorded split for {match.group(1)!r}.", subject=claim_id)
        data = split_capture(record)
        capture_path = None
    else:
        if capture is None:
            raise Refused("capture_missing", "An outside source needs a capture on disk.", subject=claim_id)
        if not isinstance(capture, (str, os.PathLike)) or not Path(capture).is_file():
            raise Refused("capture_missing", "The capture file does not exist.", subject=claim_id)
        try:
            data = Path(capture).read_bytes()
        except OSError:
            raise Refused("capture_missing", "The capture file could not be read.", subject=claim_id) from None
        capture_path = str(Path(capture).absolute())
        if _is_catalog_dataset(state, data):
            raise Refused("input_not_gated", "The capture is a registered dataset file; dataset values reach a "
                          "page only through a computed claim on a gated read.", subject=claim_id)
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise Refused("excerpt_not_in_capture", "The excerpt is empty.", subject=claim_id)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise Refused("excerpt_not_in_capture", "The capture is not UTF-8 text.", subject=claim_id) from None
    if not _occurs_on_boundaries(_collapse(excerpt), _collapse(text)):
        raise Refused("excerpt_not_in_capture", "The excerpt does not occur in the capture, or it starts or ends "
                      "inside a number of the capture.", subject=claim_id)
    capture_sha256 = _sha256(data).hexdigest()
    if capture_path is not None:
        from . import source_approvals
        _, missing = source_approvals.approval_for(state, capture_sha256, locator)
        if missing == "locator_not_approved":
            raise Refused("locator_not_approved", "These bytes are an approved source, but under another locator.",
                          subject=claim_id)
        if missing is not None:
            raise Refused("source_not_approved", "The capture is not a source the researcher approved; propose it "
                          "and have the researcher approve it first.", subject=claim_id)
    if capture_path is None:
        folder = Path(state) / "claims" / "captures"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"split-{capture_sha256}.json"
        if not target.is_file() or _sha_file(target) != capture_sha256:
            temporary = folder / f".{capture_sha256}.{os.getpid()}.tmp"
            temporary.write_bytes(data)
            os.replace(temporary, target)
        capture_path = str(target.absolute())
    record = {"claim_id": claim_id, "kind": "sourced", "locator": locator, "capture_path": capture_path,
              "capture_sha256": capture_sha256, "excerpt": excerpt, "recorded_at": now()}
    return _insert_claim(state, _seal(record))


def record_judgment(state, claim_id, *, rationale, depends_on=()):
    """Record a judgment claim: the author's opinion, leaning on other claims by id.

    Returns (and stores) ``claim_id``, ``kind``, ``rationale``, ``depends_on``,
    ``recorded_at`` and ``receipt_sha256``. Refusals: invalid_claim_id, claim_exists,
    invalid_option (empty rationale) and unknown_dependency.
    """
    _check_new_id(state, claim_id)
    if not isinstance(rationale, str) or not rationale.strip():
        raise Refused("invalid_option", "A judgment needs a nonempty rationale.", subject=claim_id)
    if isinstance(depends_on, (str, bytes)) or not isinstance(depends_on, (list, tuple)):
        raise Refused("invalid_option", "depends_on must be a list of claim ids.", subject=claim_id)
    for dependency in depends_on:
        if not isinstance(dependency, str) or not _query(
                state, "SELECT record FROM claim_receipts WHERE claim_id=?", (dependency,)):
            raise Refused("unknown_dependency", f"Unknown dependency: {dependency!r}.", subject=claim_id)
    record = {"claim_id": claim_id, "kind": "judgment", "rationale": rationale,
              "depends_on": list(depends_on), "recorded_at": now()}
    return _insert_claim(state, _seal(record))


def claim(state, claim_id):
    """Return the stored claim dict. Raises ``Refused("unknown_claim")``."""
    found = (_query(state, "SELECT record FROM claim_receipts WHERE claim_id=?", (claim_id,))
             if isinstance(claim_id, str) else [])
    if not found:
        raise Refused("unknown_claim", f"Unknown claim: {claim_id!r}.",
                      subject=claim_id if isinstance(claim_id, str) else None)
    return found[0]


def claims(state):
    """Return every stored claim dict in recording order (``[]`` for an empty state)."""
    return _query(state, "SELECT record FROM claim_receipts ORDER BY seq")


# ---------------------------------------------------------------- standing


def standing(state, claim_id):
    """How far a claim can be trusted, live from disk and journal. Runs no script.

    Returns::

        {"claim_id": str, "kind": "computed" | "sourced" | "judgment",
         "grade": str,                                    # module docstring
         "facts": [{"fact": str, "by": str, "channel": str | None, ...}],
         "notes": [{"note": str, ...}],                   # for a person to look at; never refuse
         "problems": [{"reason": str, "subject": str, "line": None, "detail": str}]}

    Fact codes: ``calculated`` (who sent the first calculation), ``rerun_identical``
    (Jarvis reran it and got the same value), ``second_calculation_agreed`` (who sent it),
    ``data_approved`` / ``data_not_approved`` (one per input dataset, with ``dataset_id``
    and, when not approved, ``origin``), ``source_approved``, ``split_rule`` (Jarvis wrote
    the capture from a recorded split) and ``signed``. A fact's ``label`` is a name the
    caller typed, kept as typed and never vouched for.

    Note codes: ``number_not_in_description``, ``word_not_in_description`` and
    ``reads_outside_inputs`` (``kit/script_constants.py``; ``calculation`` says first or
    second), ``same_form_as_first``, ``same_form_as_disputed`` (with ``claim_id``),
    ``same_value_without_data`` (with ``calculation``), ``value_in_description`` (only once
    the value is shown, so the note cannot be used to test a guess), ``bundled_example_data``
    and ``split_rule_chosen_by_author``.

    Problem reasons: computed script_changed, input_changed (grade invalid),
    recompute_disagreed, value_changed, script_failed (grade disputed); sourced
    capture_missing, capture_changed, capture_not_split_rule (grade invalid),
    source_not_approved (grade unapproved). Raises ``Refused("unknown_claim")``.
    """
    record = claim(state, claim_id)
    found = {"claim_id": claim_id, "kind": record["kind"], "grade": "judgment", "facts": [], "notes": [],
             "problems": []}
    if record["kind"] == "computed":
        found["grade"] = _computed_standing(state, record, found)
    elif record["kind"] == "sourced":
        found["grade"] = _sourced_standing(state, record, found)
    return found


def _computed_standing(state, record, found):
    from . import recompute
    claim_id, facts, notes, problems = record["claim_id"], found["facts"], found["notes"], found["problems"]
    problems += _integrity(state, record)
    invalid = bool(problems)
    status = recompute.status(state, claim_id)
    first = recompute.first_attempt(state, claim_id)
    if status["state"] == "disagreed":
        problems.append(finding("recompute_disagreed", claim_id, "A second calculation disagreed."))
    if not invalid:
        problems += _rerun_findings(record, state)
    regenerated = not invalid and _regenerated(state, record)

    facts.append({"fact": "calculated", **recorded_by(record), "script_sha256": record["script_sha256"]})
    if regenerated:
        facts.append({"fact": "rerun_identical", "by": "jarvis", "channel": None})
    if status["state"] == "agreed":
        facts.append({"fact": "second_calculation_agreed", **recorded_by(first),
                      "script_sha256": first["script_sha256"], "label": first.get("submitted_by")})
    facts += _data_facts(state, record, notes)

    notes += _program_notes(_intact_bytes(record["script_path"], record["script_sha256"]), record, "first")
    if first is not None:
        notes += _program_notes(_intact_bytes(first.get("script_path"), first["script_sha256"]), record, "second")
        if first.get("same_form") or first.get("identical_form"):
            notes.append({"note": "same_form_as_first"})
        notes += [{"note": "same_value_without_data", "calculation": which}
                  for which in first.get("same_without_data", ())]
    notes += [{"note": "same_form_as_disputed", "claim_id": other} for other in _disputed_twins(state, record)]
    if (status["state"] != "pending" and _is_number(record["value"])  # never before the value is shown
            and {str(record["value"]), _format_value(record)} & set(_tokens(record["definition"]
                                                                            + " " + (record["unit"] or "")))):
        notes.append({"note": "value_in_description"})

    signature = _signature(state, record)
    if signature is not None:
        facts.append(signature)
    if invalid:
        return "invalid"
    if problems:
        return "disputed"
    if not regenerated:
        return "recorded"
    if status["state"] != "agreed":
        return "regenerated"
    return "signed" if signature is not None else "recalculated"


def _signature(state, record):
    """The ``signed`` fact for a recalculated claim, or None.

    The one place the sign-off module's decisions are read (phase 2: ``kit/signoff.py``).
    Only a decision recorded on the review page, covering exactly what the claim shows now,
    can be returned here. Until then nothing is signed."""
    return None


def _data_facts(state, record, notes):
    from . import dataset_proposals
    facts, bundled = [], False
    for dataset_id in dict.fromkeys(item["dataset_id"] for item in record["inputs"].values()):
        approved = dataset_proposals.approval(state, dataset_id)
        if approved is not None:
            facts.append({"fact": "data_approved", **recorded_by(approved), "dataset_id": dataset_id,
                          "label": approved.get("reviewer")})
        else:
            origin = "bundled_example" if dataset_id in datasets.EXAMPLES else "operator_registry"
            bundled = bundled or origin == "bundled_example"
            facts.append({"fact": "data_not_approved", "by": "jarvis", "channel": None, "dataset_id": dataset_id,
                          "origin": origin})
    if bundled:
        notes.append({"note": "bundled_example_data"})
    return facts


def _program_notes(code, record, which):
    if code is None:
        return []
    from . import calc_programs
    header = calc_programs.HEADER.encode("utf-8")
    offset = calc_programs.HEADER.count("\n") if code.startswith(header) else 0
    return [{**item, "calculation": which}
            for item in script_constants.unstated(code, record["definition"], offset)]


def _disputed_twins(state, record):
    """Other claims on the same partitions, already disputed, whose program has the same form."""
    from . import recompute
    mine = form_of(record)
    if mine is None:
        return []
    return [other["claim_id"] for other in claims(state)
            if other["kind"] == "computed" and other["claim_id"] != record["claim_id"]
            and _partitions(other["inputs"]) == _partitions(record["inputs"])
            and form_of(other) == mine and recompute.status(state, other["claim_id"])["state"] == "disagreed"]


def _sourced_standing(state, record, found):
    claim_id, problems = record["claim_id"], found["problems"]
    path = Path(record["capture_path"])
    split = _SPLIT_LOCATOR.fullmatch(record["locator"])
    try:
        changed = path.is_file() and _sha_file(path) != record["capture_sha256"]
        missing = not path.is_file()
    except OSError:
        changed, missing = False, True
    if missing:
        problems.append(finding("capture_missing", claim_id, "The capture file is gone."))
    elif changed:
        problems.append(finding("capture_changed", claim_id, "The capture file's sha256 changed."))
    elif split is not None:
        rule = _split_record(state, split.group(1))
        if rule is None or _sha256(split_capture(rule)).hexdigest() != record["capture_sha256"]:
            problems.append(finding("capture_not_split_rule", claim_id, "The capture holds more of the split record "
                                    "than its rule; it was quoted before captures were limited to the rule."))
    if split is not None:
        found["facts"].append({"fact": "split_rule", "by": "jarvis", "channel": None})
        found["notes"].append({"note": "split_rule_chosen_by_author"})
    else:
        approved = _source_approval(state, record)
        if approved is not None:
            found["facts"].append({"fact": "source_approved", **recorded_by(approved),
                                   "label": approved.get("reviewer")})
        elif not problems:
            problems.append(finding("source_not_approved", claim_id, "The capture is not a source the researcher "
                                    "approved under this locator; it was probably quoted before source approval "
                                    "existed."))
    if problems and problems[0]["reason"] != "source_not_approved":
        return "invalid"
    return "unapproved" if problems else "excerpt_matched"


def check_claim(state, claim_id):
    """The problems of a claim (``standing(...)["problems"]``): ``[]`` for an intact claim."""
    return standing(state, claim_id)["problems"]


def grade(state, claim_id):
    """The claim's current grade (``standing(...)["grade"]``). Raises ``Refused("unknown_claim")``."""
    return standing(state, claim_id)["grade"]


def _source_approval(state, record):
    from . import source_approvals
    return source_approvals.approval_for(state, record["capture_sha256"], record["locator"])[0]


def _integrity(state, record):
    """script_changed / input_changed findings for a computed claim, live from disk and journal."""
    claim_id = record["claim_id"]
    found = []
    if _intact_bytes(record["script_path"], record["script_sha256"]) is None:
        found.append(finding("script_changed", claim_id, "The script is missing or its sha256 changed."))
    db = Journal.reader(state) if (Path(state) / "journal.sqlite3").exists() else None
    try:
        for name, pinned in record["inputs"].items():
            try:
                if db is None:
                    raise ValueError("no journal")
                datasets.partition_rows(db, {"partition_id": pinned["partition_id"], "sha256": pinned["sha256"]})
            except (ValueError, sqlite3.Error):
                found.append(finding("input_changed", claim_id,
                                     f"Input {name!r} no longer hashes to its pinned partition sha256."))
    finally:
        if db is not None:
            db.db.close()
    return found


def _latest_rerun(state, record):
    """The latest recorded rerun of the pinned script on the pinned inputs, or None."""
    pinned_inputs = {name: pinned["sha256"] for name, pinned in record["inputs"].items()}
    latest = None
    for item in _query(state, "SELECT record FROM claim_regenerations WHERE claim_id=? ORDER BY seq",
                       (record["claim_id"],)):
        if (item.get("script_sha256") == record["script_sha256"] and item.get("inputs") == pinned_inputs
                and not {"script_changed", "input_changed"} & set(item.get("reasons", ()))):
            latest = item
    return latest


def _rerun_findings(record, state):
    """value_changed / script_failed while the latest rerun of the unchanged script was not identical."""
    latest = _latest_rerun(state, record)
    if latest is None or latest.get("identical") is True:
        return []
    found = [finding(reason, record["claim_id"], "The latest rerun of the unchanged script on unchanged "
                     "inputs did not reproduce the value; an identical rerun clears this.")
             for reason in ("value_changed", "script_failed") if reason in latest.get("reasons", ())]
    return found or [finding("value_changed", record["claim_id"], "The latest rerun was not identical.")]


def _regenerated(state, record):
    latest = _latest_rerun(state, record)
    return (latest is not None and latest.get("identical") is True
            and encode(latest.get("value")) == encode(record["value"]))


def regenerate(state, claim_id):
    """Rerun a computed claim's pinned script on its pinned inputs and append the result.

    When the script or an input changed, nothing runs and those problems are returned.
    Otherwise a different value gives value_changed and a failure script_failed. The grade
    follows the latest rerun of the unchanged script on unchanged inputs.

    Returns ``{"claim_id", "identical": bool, "findings": [...], "grade"}``. Raises
    ``Refused`` with unknown_claim, not_computed or source_changed (nothing recorded).
    """
    record = claim(state, claim_id)
    if record["kind"] != "computed":
        raise Refused("not_computed", f"Only computed claims can be regenerated: {claim_id}.", subject=claim_id)
    findings = _integrity(state, record)
    if findings:
        return {"claim_id": claim_id, "identical": False, "findings": findings, "grade": grade(state, claim_id)}
    rows = {}
    for name, pinned in record["inputs"].items():
        try:
            rows[name] = exploration.read_rows(state, pinned["read_id"])
        except Refused:
            findings.append(finding("input_changed", claim_id, f"Input {name!r} could not be re-read intact."))
    value, ran = None, None
    if not findings:
        _require_current_sources(state, record["inputs"], claim_id)
        try:
            ran = run_script(record["script_path"], rows)
        except Refused as error:
            if error.reason == "script_missing":
                findings.append(finding("script_changed", claim_id, "The script disappeared before the rerun."))
            else:
                findings.append(finding("script_failed", claim_id, str(error)))
    if ran is not None:
        if ran["script_sha256"] != record["script_sha256"]:
            findings.append(finding("script_changed", claim_id, "The script changed before the rerun."))
        elif record["value_key"] not in ran["values"]:
            findings.append(finding("script_failed", claim_id,
                                    f"The rerun produced no value named {record['value_key']!r}."))
        else:
            value = ran["values"][record["value_key"]]
            if encode(value) != encode(record["value"]):
                findings.append(finding("value_changed", claim_id, "The rerun produced a different value."))
    identical = not findings
    reasons = {item["reason"] for item in findings}
    if ran is not None:
        ran_sha = ran["script_sha256"]
    elif reasons <= {"script_failed"}:
        ran_sha = record["script_sha256"]  # the unchanged, integrity-checked script ran and failed
    else:
        ran_sha = None
    entry = {"claim_id": claim_id, "identical": identical, "at": now(), "script_sha256": ran_sha,
             "inputs": {name: pinned["sha256"] for name, pinned in record["inputs"].items()},
             "value": value if identical else None, "reasons": sorted(reasons)}
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("INSERT INTO claim_regenerations(claim_id, record) VALUES (?, ?)",
                          (claim_id, encode(entry)))
    finally:
        db.db.close()
    return {"claim_id": claim_id, "identical": identical, "findings": findings, "grade": grade(state, claim_id)}


def check_document(state, source, *, require="recalculated"):
    """Check a document source (str, format in the module docstring); return findings.

    Reports every document finding and, for each distinct claim the document uses (and
    every claim a used judgment depends on, transitively), the
    ``check_claim`` findings plus grade_below_minimum when a used computed claim's grade is
    below ``require`` (one of ``MINIMUM_GRADES``). A recompute disagreement is always a
    finding, whatever ``require`` is. Document findings carry the 1-based ``line``; claim
    findings carry the line of the claim's first use. Returns ``[]`` when the document
    may be built. Raises ``Refused("invalid_option")`` for an unknown ``require``.
    """
    return _analyse(state, source, require)["findings"]


def _analyse(state, source, require):
    """Document findings, claim findings and the used claims (first-use order, with grades)."""
    if not isinstance(require, str) or require not in MINIMUM_GRADES:
        raise Refused("invalid_option", f"require must be one of {', '.join(MINIMUM_GRADES)}.")
    if not isinstance(source, str):
        raise Refused("invalid_option", "The document source must be a string.")
    cache = {}

    def lookup(claim_id):
        if claim_id not in cache:
            try:
                cache[claim_id] = claim(state, claim_id)
            except Refused:
                cache[claim_id] = None
        return cache[claim_id]

    # Split on line ends only: a chat window does not break a line at U+2028 or the other
    # characters str.splitlines() treats as line ends, so they stay in the line and are found.
    lines = re.split(r"\r\n|\n|\r", source)
    if lines and lines[-1] == "":
        lines.pop()
    findings, first_use = [], {}
    last_ordered = None
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        heading = _ATX_HEADING.match(line) is not None
        if _reserved_title(line):
            findings.append(finding("reserved_heading", None, "Jarvis appends the only Receipts section; "
                                    "rename this line.", number))
        for reason, detail in dict.fromkeys(text_problems(line)):
            findings.append(finding(reason, None, detail, number))
        ordered = _ORDERED_ITEM.match(line)
        list_number = None
        if ordered:
            value = int(ordered.group(1))
            if value == 1 or (last_ordered is not None and value == last_ordered + 1):
                list_number = ordered  # rendered as list numbering, not as a figure
                last_ordered = value
            else:
                last_ordered = None
        elif heading or (not _joins(lines, number - 1) and not _BULLET.match(line)):
            last_ordered = None
        markers = [(match.group(1) is not None, match.group(1) if match.group(1) is not None else match.group(2))
                   for match in _ANY_MARKER.finditer(line)]
        value_ids = [claim_id for is_value, claim_id in markers if is_value]
        cited_ids = [claim_id for is_value, claim_id in markers if not is_value]
        reported = set()
        for _, claim_id in markers:
            record = lookup(claim_id)
            if record is None:
                if claim_id not in reported:
                    reported.add(claim_id)
                    findings.append(finding("unknown_claim", claim_id, "No claim with this id was recorded.",
                                            number))
            else:
                first_use.setdefault(claim_id, number)
        for claim_id in dict.fromkeys(value_ids):
            record = lookup(claim_id)
            if record is not None and record["kind"] != "computed":
                findings.append(finding("value_marker_not_computed", claim_id,
                                        f"{{{{{claim_id}}}}} names a {record['kind']} claim.", number))
        if not heading and not markers:
            findings.append(finding("unreceipted_statement", None, "This statement carries no receipt marker.",
                                    number))
        cited = [lookup(claim_id) for claim_id in dict.fromkeys(cited_ids)]
        cited = [record for record in cited if record is not None]
        judgments = [record for record in cited if record["kind"] == "judgment"]
        if judgments:
            body = line[_body_start(line):]
            if not _JUDGMENT_START.match(body):
                for record in judgments:
                    findings.append(finding("judgment_unlabelled", record["claim_id"],
                                            f"A statement citing a judgment must start with {JUDGMENT_LABEL!r}.",
                                            number))
        units = {}
        for claim_id in value_ids:
            record = lookup(claim_id)
            if record is not None and record.get("unit"):
                units[claim_id] = _normalise(record["unit"]).casefold().strip()
        altered = _value_problems(lines, number - 1, units)
        if altered:
            findings.append(finding("value_altered", None, "Text right next to a calculated value changes the "
                                    "number a reader sees (a sign, a bracket, a scale word, markup, another "
                                    "number or a character other than a plain space): " + ", ".join(altered),
                                    number))
        counted = line[list_number.end():] if list_number else line
        tokens = _tokens(_ANY_MARKER.sub(" ", counted))
        if tokens:
            sources = [record for record in cited if record["kind"] == "sourced"]
            if sources and not judgments and not value_ids:
                excerpts = [_tokens(record["excerpt"]) for record in sources]
                covered = set().union(*excerpts)
                uncovered = [token for token in tokens if token not in covered]
                if not uncovered and not _in_excerpt_order(tokens, excerpts):
                    findings.append(finding("hand_typed_number", None,
                                            "Every number occurs in a cited excerpt, but in a different order "
                                            "than the excerpt gives them; reorder the sentence to follow the "
                                            "excerpt: " + ", ".join(tokens), number))
            else:
                uncovered = tokens
            if uncovered:
                findings.append(finding("hand_typed_number", None,
                                        "Numbers not covered by an excerpt cited on this line: "
                                        + ", ".join(uncovered), number))
    used = []
    for claim_id, number in first_use.items():
        found = standing(state, claim_id)
        for item in found["problems"]:
            findings.append({**item, "line": number})
        current = found["grade"]
        if (found["kind"] == "computed" and current not in ("invalid", "disputed")
                and MINIMUM_GRADES.index(current) < MINIMUM_GRADES.index(require)):
            findings.append(finding("grade_below_minimum", claim_id,
                                    f"Grade {current!r} is below the required {require!r}.", number))
        used.append({"claim_id": claim_id, "kind": found["kind"], "grade": current, "record": cache[claim_id],
                     "standing": found})
    # Judgments: every claim reachable through depends_on (transitively) is checked too.
    reported = set(first_use)
    for item in used:
        if item["kind"] != "judgment":
            continue
        line_no, pending = first_use[item["claim_id"]], list(item["record"]["depends_on"])
        while pending:
            dependency = pending.pop(0)
            if dependency in reported:
                continue
            reported.add(dependency)
            record = lookup(dependency)
            if record is None:
                findings.append(finding("unknown_claim", dependency, "A judgment depends on an unrecorded claim.",
                                        line_no))
                continue
            for problem in check_claim(state, dependency):
                findings.append({**problem, "line": line_no,
                                 "detail": f"Dependency of judgment {item['claim_id']}: {problem['detail']}"})
            if record["kind"] == "judgment":
                pending.extend(record["depends_on"])
    return {"findings": findings, "used": used, "lines": lines}


_ATX_HEADING = re.compile(r"#{1,6}(?=[ \t]|$)")
_ORDERED_ITEM = re.compile(r"(\d{1,9})([.)])[ \t]")
_BULLET = re.compile(r"[-*+][ \t]")
_JUDGMENT_START = re.compile(r"Judgment:|(\*\*|__|\*|_)Judgment(?::\1|\1:)")
# Anything a chat window would treat as markup rather than text: an HTML tag, comment or
# declaration, a character reference, an image, or a Markdown link bracket.
_HTML_TAG = re.compile(r"<[A-Za-z!/?]")
_ENTITY = re.compile(r"&#|&[A-Za-z][A-Za-z0-9]{0,31};")
# Signs and operators that change a number's sign or size when written next to it: every
# dash (Unicode Pd), every minus and plus form, multiplication, division and power signs,
# and, before a value, every opening bracket (Unicode Ps, the accounting negative).
_SIGN_CHARS = "+*/^\\\u2212\u00b1\u2213\u00d7\u00f7\u2052\u2215\u2217\u22c5\uff0b\uff0d\u207a\u207b\u208a\u208b"
_SIGN_WORDS = frozenset({"minus", "negative"})
# Words that rescale a number when written after it. A word equal to the claim's own unit
# is allowed: the unit is recorded with the claim and shown on its receipt line.
_SCALE_WORDS = frozenset({
    "%", "\u2030", "\u2031", "percent", "per-cent", "pct", "percentage", "permille", "bp", "bps", "pp",
    "hundred", "hundreds", "thousand", "thousands", "k", "m", "mm", "mn", "mio", "million", "millions",
    "b", "bn", "billion", "billions", "t", "tn", "trillion", "trillions", "quadrillion", "lakh", "lakhs",
    "crore", "crores", "dozen", "dozens", "x", "fold", "-fold", "squared", "cubed"})
_SCALE_PAIRS = frozenset({("per", "cent"), ("basis", "point"), ("basis", "points"), ("per", "mille"),
                          ("percentage", "point"), ("percentage", "points")})
# Characters that may close a value (sentence punctuation and a closing bracket).
_CLOSERS = ".,;:!?)"


def _hidden(char):
    """True for a character a reader cannot see or that is not an ordinary space: control,
    format (zero-width, joiners, bidi controls, soft hyphen), private-use, surrogate or
    unassigned code points, and every separator other than the plain space (no-break and
    narrow spaces, line and paragraph separators). A tab counts as an ordinary space."""
    if char in " \t":
        return False
    category = unicodedata.category(char)
    return category in ("Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp") or category == "Zs"


def text_problems(text, *, brackets=True):
    """Plain-language problems with author text that a chat window would render: hidden
    characters or markup (see ``_hidden``, ``_HTML_TAG``, ``_ENTITY``, images and link
    brackets). Used for statements and for every author field of a receipt line."""
    problems = []
    hidden = sorted({f"U+{ord(char):04X}" for char in text if _hidden(char)})
    if hidden:
        problems.append(("hidden_character", "Characters a reader cannot see, or spaces other than a plain "
                         "space: " + ", ".join(hidden)))
    if _HTML_TAG.search(text) or _ENTITY.search(text):
        problems.append(("markup_in_statement", "HTML or an HTML character reference."))
    bare = _ANY_MARKER.sub(" ", text)
    if brackets and ("[" in bare or "]" in bare or re.search(r"\]\][(\[:]", text)):
        problems.append(("markup_in_statement", "Square brackets outside a [[label]] marker, a link or an "
                         "image."))
    return problems


def _body_start(line):
    """Index where a statement's text starts: after an ATX heading's marks, a bullet, an
    ordered-list number or a block-quote mark, and the spaces after them."""
    index = 0
    while True:
        rest = line[index:]
        match = (_ATX_HEADING.match(rest) if index == 0 else None) or _BULLET.match(rest) \
            or _ORDERED_ITEM.match(rest) or re.match(r">[ \t]?", rest)
        if match is None or not match.group(0):
            break
        index += match.end()
        while index < len(line) and line[index] in " \t":
            index += 1
    return index


def _starts_block(line):
    return (_ATX_HEADING.match(line) is not None or _BULLET.match(line) is not None
            or _ORDERED_ITEM.match(line) is not None or line.startswith(">"))


def _joins(lines, index):
    """True when line ``index`` continues the paragraph of line ``index - 1``: a chat window
    renders them as one paragraph, the line break as a space."""
    if index <= 0 or index >= len(lines):
        return False
    previous, line = lines[index - 1], lines[index]
    return (bool(previous.strip()) and bool(line.strip()) and _ATX_HEADING.match(previous) is None
            and not _starts_block(line))


def _words(text):
    """The first two words of ``text`` as a reader sees them (casefolded, NFKC), and
    whether it starts with a value marker or a digit."""
    rest = _normalise(text).lstrip(" \t")
    if rest.startswith("{{") or rest[:1].isdigit():
        return [], True
    tokens = re.findall(r"[^\s.,;:!?()\[\]\"']+", rest)[:2]
    return [token.casefold() for token in tokens], False


def _value_problems(lines, index, units):
    """Value markers on line ``index`` whose surroundings change the number a reader sees.

    Principle: a calculated value must read as a word of its own. Right before it there is
    the start of the statement or an ordinary space, and before that space no sign, dash,
    opening bracket, digit or the word minus/negative. Right after it there is the end of
    the statement, an ordinary space, or closing punctuation (``_CLOSERS``) followed by a
    space or the end; then no digit or value marker after spaces alone, and no scale word
    (``_SCALE_WORDS``) unless it is the claim's own unit. A line the chat window joins to
    the one before or after (``_joins``) is read across the break."""
    line = lines[index]
    body = _body_start(line)
    before_text = (lines[index - 1] + " ") if _joins(lines, index) else ""
    after_text = (" " + lines[index + 1]) if _joins(lines, index + 1) else ""
    bad = []
    for match in _VALUE_MARKER.finditer(line):
        start, end = match.span()
        label = match.group(0)
        # Left side. An opening parenthesis may touch the value only when the value is not
        # closed right after it: "(4 days)" reads as 4, "(4)" reads as minus 4.
        opened = start > body and line[start - 1] == "(" and not re.match(
            r"\s*(" + re.escape(units.get(match.group(1)) or "\0") + r")?\s*\)",
            _normalise(line[end:]).casefold())
        if start > body:
            if line[start - 1] not in " \t" and not opened:
                bad.append(label)
                continue
            left = line[:start - 1] if opened else line[:start]
        else:
            left = before_text
        left = _normalise(left).rstrip(" \t")
        if left:
            last = left[-1]
            word = re.findall(r"[^\s]+$", left)
            if (last in _SIGN_CHARS or unicodedata.category(last) in ("Pd", "Ps") or last.isdigit()
                    or (word and word[0].casefold().strip(".,;:") in _SIGN_WORDS)):
                bad.append(label)
                continue
        # Right side: the claim's own unit, written right after the value, is skipped first.
        rest = line[end:] + after_text
        unit = units.get(match.group(1))
        if unit:
            shown = _normalise(rest).casefold()
            for candidate in (unit, " " + unit):
                if shown.startswith(candidate) and not shown[len(candidate):len(candidate) + 1].isalnum():
                    rest = _normalise(rest)[len(candidate):]
                    break
        closers = re.match(r"[" + re.escape(_CLOSERS) + r"]*", rest).group(0)
        after = rest[len(closers):]
        if after and after[0] not in " \t":
            bad.append(label)
            continue
        words, numeric = _words(after)
        # An operator after a value joins it to what follows. A dash or plus/minus sign is
        # refused when a number or value follows it ("{{a}} - {{b}}", a range or a
        # difference); in prose ("{{a}} - a lot") it is a pause. Other operators always.
        stripped = after.lstrip(" \t")
        operator = stripped[:1]
        if operator and (operator in _SIGN_CHARS or unicodedata.category(operator) == "Pd"):
            if operator in "*/^\\\u00d7\u00f7\u2215\u2217\u22c5" or _words(stripped[1:])[1]:
                bad.append(label)
                continue
        if numeric and not closers:
            bad.append(label)
            continue
        if words and not numeric and (words[0] in _SCALE_WORDS or tuple(words[:2]) in _SCALE_PAIRS
                                      or words[0].lstrip("-") in _SCALE_WORDS) and words[0] != unit:
            bad.append(label)
    return bad


def _reserved_title(line):
    """True when a line reads as a Receipts heading: its letters alone are "receipts"."""
    letters = "".join(char for char in _normalise(_ANY_MARKER.sub("", line)) if char.isalnum()).casefold()
    return letters in ("receipts", "receipt")


def _in_excerpt_order(tokens, excerpts):
    """True when the line's tokens can be read off the cited excerpts left to right, each
    excerpt in its own order (a token may repeat the one just used)."""
    from functools import lru_cache

    @lru_cache(maxsize=None)
    def fits(index, positions):
        if index == len(tokens):
            return True
        token = tokens[index]
        for which, excerpt in enumerate(excerpts):
            for at in range(positions[which], len(excerpt)):
                if excerpt[at] == token:
                    if fits(index + 1, positions[:which] + (at,) + positions[which + 1:]):
                        return True
                    break  # the earliest match leaves the most room in this excerpt
        return False

    return fits(0, (0,) * len(excerpts))


def _format_value(record):
    value = record["value"]
    if record["decimals"] is not None and _is_number(value):
        return f"{value:.{record['decimals']}f}"
    return str(value)


def _one_line(text):
    return _collapse(str(text)).strip()


def _shown(text):
    """Author text as a receipt line shows it: one line, every hidden character written out
    as its code point, and HTML and Markdown link syntax escaped, so the rendered line
    reads exactly as recorded and nothing in it can hide the rest of the line."""
    text = _one_line(text)
    text = "".join(f"(U+{ord(char):04X})" if _hidden(char) else char for char in text)
    for raw, escaped in (("\\", "\\\\"), ("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("[", "\\["),
                         ("]", "\\]"), ("`", "\\`"), ("*", "\\*"), ("_", "\\_"), ("~", "\\~")):
        text = text.replace(raw, escaped)
    return text


def _receipt_line(item):
    """One receipt line from the claim's standing. Fixed facts (grade, who did what and how,
    hashes, notes) come before the author's free text, which goes through ``_shown``."""
    record, found = item["record"], item["standing"]
    head = f"- [{item['claim_id']}] {item['kind']}, grade {item['grade']}"
    said = " ".join(_shown(plain_words.fact(fact)) for fact in found["facts"])
    notes = " ".join(_shown(plain_words.note(note)) for note in found["notes"])
    notes = f" To look at: {notes}" if notes else ""
    if item["kind"] == "computed":
        unit = f" {_shown(record['unit'])}" if record.get("unit") else ""
        inputs = "; ".join(f"{_shown(name)} = {_shown(pinned['dataset_id'])} {pinned['role']} partition "
                           f"{pinned['partition_id']} (sha256 {pinned['sha256']})"
                           for name, pinned in record["inputs"].items())
        tolerance = (f" Second calculation tolerance {record['tolerance']} (agreement means within this)."
                     if record.get("tolerance") else "")
        return (f"{head}: {said}{notes}{tolerance} Value {_shown(_format_value(record))}{unit}. Script sha256 "
                f"{record['script_sha256']}. {_shown(record['definition'])} Inputs: {inputs}.")
    if item["kind"] == "sourced":
        return (f"{head}: {said}{notes} Capture sha256 {record['capture_sha256']}; locator "
                f"{_shown(record['locator'])}; excerpt \"{_shown(record['excerpt'])}\".")
    depends = ", ".join(record["depends_on"]) or "none"
    return f"{head}: Depends on: {depends}. {_shown(record['rationale'])}"


def build_document(state, source, *, require="recalculated"):
    """Build the output document, or refuse.

    Raises ``Refused("build_refused", findings=check_document(...))`` when there is any
    finding. Otherwise returns::

        {"output": str,                       # built Markdown, see the module docstring
         "claims": [{"claim_id": str, "kind": str, "grade": str}, ...],  # first-use order
         "source_sha256": str, "output_sha256": str}   # sha256 of the UTF-8 text
    """
    analysis = _analyse(state, source, require)
    if analysis["findings"]:
        raise Refused("build_refused", f"The document has {len(analysis['findings'])} finding(s).",
                      findings=analysis["findings"])
    records = {item["claim_id"]: item["record"] for item in analysis["used"]}

    def render(match):
        if match.group(1) is not None:
            return _format_value(records[match.group(1)])
        return f"[{match.group(2)}]"

    body = [_ANY_MARKER.sub(render, line) for line in analysis["lines"]]
    receipt_lines = [_receipt_line(item) for item in analysis["used"]]
    output = ("\n".join(body).rstrip("\n") + "\n\n## Receipts\n\n" + plain_words.LEGEND + "\n\n"
              + "\n".join(receipt_lines) + "\n")
    return {"output": output,
            "claims": [{"claim_id": item["claim_id"], "kind": item["kind"], "grade": item["grade"]}
                       for item in analysis["used"]],
            "source_sha256": _sha256(source.encode("utf-8")).hexdigest(),
            "output_sha256": _sha256(output.encode("utf-8")).hexdigest()}

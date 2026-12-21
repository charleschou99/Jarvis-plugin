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
            disputed      a second calculation disagreed, or a rerun of the unchanged
                          script on unchanged inputs gave another value (for good)
            recorded      the receipt exists and its bytes match
            regenerated   Jarvis reran it, and every rerun gave the identical value
            recalculated  regenerated, and a second calculation agreed
            signed        recalculated, and a person signed it on the review page
  sourced:  invalid, unapproved, excerpt_matched;   judgment: judgment

Facts carry ``by`` (``jarvis``, ``assistant``, ``command_line`` or ``person``) and
``channel`` (None, ``chat``, ``command_line`` or ``review_page``). Both are decided by the
surface a call came in on (``who``: the chat tools pass ``chat``, ``run.py`` passes
``command_line``, and only the review page passes the object ``signoff.PAGE``), never by a
name the caller types. A name such as ``reviewer`` or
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

from . import datasets, exploration, page, program_identity, script_constants
from .refusals import Refused, finding  # noqa: F401  (Refused re-exported for callers)
from .store import Journal, digest, encode, now


CLAIM_ID = r"[a-z][a-z_-]{0,63}"
KINDS = ("computed", "sourced", "judgment")
COMPUTED_GRADES = ("invalid", "disputed", "recorded", "regenerated", "recalculated", "signed")
SOURCED_GRADES = ("invalid", "unapproved", "excerpt_matched")
JUDGMENT_GRADES = ("judgment",)
MINIMUM_GRADES = ("recorded", "regenerated", "recalculated", "signed")
# The surfaces that call this module, and who a call through each is recorded as. A person
# on the review page is not among them: only the object ``signoff.PAGE`` stands for that.
CHANNELS = {"chat": "assistant", "command_line": "command_line"}
_NOT_THE_PAGE = object()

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
_SPLIT_LOCATOR = re.compile(r"jarvis:split/(.+)", re.DOTALL)
_CONTROL = re.compile(r"[\x00-\x1f\x7f\u0085\u2028\u2029]")
_INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_STDERR_TAIL = 2000


# ---------------------------------------------------------------- who and how

def who(channel):
    """``{"by", "channel"}`` for a call that came in on ``channel``: a key of ``CHANNELS``, or
    the object ``signoff.PAGE`` itself (compared by identity), which only the review page
    passes and which gives ``{"by": "person", "channel": "review_page"}``. Raises
    ``Refused("invalid_option")`` for anything else, every string included: no text a chat
    tool or a command passes, ``"review_page"`` among them, can make a call a person's."""
    from . import signoff
    if channel is getattr(signoff, "PAGE", _NOT_THE_PAGE):
        return {"by": "person", "channel": "review_page"}
    if not isinstance(channel, str) or channel not in CHANNELS:
        raise Refused("invalid_option", f"channel must be one of {', '.join(CHANNELS)}.")
    return {"by": CHANNELS[channel], "channel": channel}


def recorded_by(record):
    """``by`` and ``channel`` of a stored record (a claim, an approval, a second calculation).
    A record made before channels were kept reads as the assistant's, with no channel."""
    if record.get("channel") in CHANNELS:
        return {"by": CHANNELS[record["channel"]], "channel": record["channel"]}
    if record.get("channel") == "review_page":
        return {"by": "person", "channel": "review_page"}
    return {"by": "assistant", "channel": None, "recorded_before_channels": True}


def value_hidden(state, claim_id):
    """True while a computed claim's value is kept from the chat tools: until the first
    second calculation has been sent (``recompute.standing_attempt``). Before then nothing
    the chat tools return may contain the value or anything computed from it."""
    from . import recompute
    record = claim(state, claim_id)
    return record["kind"] == "computed" and recompute.standing_attempt(state, claim_id) is None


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


def _sealed(record):
    """True while a stored claim still hashes to the ``receipt_sha256`` it was sealed with."""
    body = {key: value for key, value in record.items() if key != "receipt_sha256"}
    return isinstance(record.get("receipt_sha256"), str) and digest(body) == record["receipt_sha256"]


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
    """The numbers a reader sees in ``text`` (``page.numbers_seen``, after ``_normalise``), each
    also without the spaces that group its digits, for comparing with a recorded value."""
    text = _normalise(text)
    found = []
    for start, end in page.numbers_seen(text):
        token = text[start:end]
        found.append(token)
        compact = "".join(char for char in token if unicodedata.category(char) != "Zs")
        if compact != token:
            found.append(compact)
    return found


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
    ``decimals`` and at most half a unit of the last decimal shown. ``unit`` is optional and
    must pass ``page.unit_problem`` (it is printed in bold with the value). ``channel`` is the surface the call came in
    on (``who``); the chat tools pass ``chat``.

    Refusals: invalid_claim_id, claim_exists, definition_missing, invalid_option,
    unit_not_allowed, input_not_gated, unknown_read, source_changed (a read's dataset registration changed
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
    if unit is not None and (not isinstance(unit, str) or page.unit_problem(unit)):
        raise Refused("unit_not_allowed", page.unit_problem(unit) if isinstance(unit, str) else "A unit must be text.",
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
    a number a reader sees (``page.numbers_seen``: ``500`` is not in ``1 500``, ``5`` not in
    ``-5``, ``05`` not in ``0.05``)."""
    spans = page.numbers_seen(text)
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
    whose bytes must be an approved source under exactly ``locator``
    (``source_approvals.approval_for``). A plain-text copy is matched character for
    character. In a saved web page (``signoff_page.is_markup``) the excerpt is matched
    against the text Jarvis takes a browser to show (``signoff_page.reveal``), never hidden
    text; Jarvis does not read a page the way a browser shows it (superscripts, table cells,
    line breaks and style sheets all differ), so an excerpt that holds a number is refused
    there (``number_from_web_page``): a number is quoted from a plain-text copy only.

    ``excerpt`` must occur in the capture, whitespace runs collapsed and case kept, on word
    boundaries (``_occurs_on_boundaries``). Refusals: invalid_claim_id, claim_exists,
    invalid_option, unsupported_locator, capture_missing, input_not_gated (the capture is a
    catalogued dataset), number_from_web_page, excerpt_not_in_capture, source_not_approved,
    locator_not_approved.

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
    if capture_path is not None:
        from . import page
        from .signoff_page import is_markup, reveal
        if is_markup(text):  # a saved web page: only words Jarvis takes a browser to show can be quoted
            if page.numbers_seen(excerpt):
                raise Refused("number_from_web_page", "This saved copy is a web page, and Jarvis cannot tell how a "
                              "browser shows a number in one. Save the text of the source as a plain-text file, "
                              "propose that file, and quote the number from it.", subject=claim_id)
            text = "".join(item["text"] for item in reveal(text) if not item["hidden"])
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
    caller typed, kept as typed and never vouched for. ``choices_frozen`` (with
    ``dataset_id``) is added for every input read from a part kept aside. ``data_approved``,
    ``source_approved`` and ``choices_frozen`` take ``by`` and ``channel`` from
    ``signoff.decision_standing`` (``_decision``), the only rule for combining decisions:
    whoever the subject rests on now; ``rests_on_nobody`` (``by`` None) when a person decided
    and nobody's approval carries it; the record's own channel when no decision is known. A
    person's latest decision is added as ``person`` (``decision``, ``current``, ``at``), and
    ``choices_frozen`` carries ``after_holdout_read``: True when the person decided only
    after the first read of the part kept aside. ``declined`` (by person, review_page;
    ``about`` the kind, ``subject_id``: what the person decided on, ``request_id``, ``at``,
    ``current``: whether that is still what is there now, and ``dataset_id`` for data and
    choices) is added when a person's latest decision was a decline. For data and sources a
    decision follows the file and its name across proposals (``kit/signoff.py``).
    ``second_calculation_agreed`` stands on ``recompute.standing_attempt`` and carries its
    ``attempt`` and ``printed_same``; when the two values print differently it also carries
    ``first_value``, ``second_value``, ``tolerance`` and ``decimals``. ``signed`` carries the
    ``attempt`` and ``second_script_sha256`` it was given for.

    Note codes: ``number_not_in_description``, ``word_not_in_description`` and
    ``reads_outside_inputs`` (``kit/script_constants.py``; ``calculation`` says first or
    second), ``same_form_as_first``, ``same_form_as_disputed`` (with ``claim_id``),
    ``same_value_without_data`` (with ``calculation``), ``value_in_description`` (only once
    the value is shown, so the note cannot be used to test a guess), ``bundled_example_data``
    and ``split_rule_chosen_by_author``.

    Problem reasons: computed script_changed, input_changed (grade invalid),
    recompute_disagreed, value_changed, script_failed (grade disputed; one rerun that
    differed is enough, for good); sourced
    capture_missing, capture_changed, capture_not_split_rule (grade invalid),
    source_not_approved (grade unapproved). Raises ``Refused("unknown_claim")``.
    """
    record = claim(state, claim_id)
    found = {"claim_id": claim_id, "kind": record["kind"], "grade": "judgment", "facts": [], "notes": [],
             "problems": []}
    if not _sealed(record):
        found["problems"].append(finding("receipt_changed", claim_id, "The stored receipt no longer matches its "
                                         "own hash: it was edited after it was recorded."))
        found["grade"] = "judgment" if record["kind"] == "judgment" else "invalid"
        return found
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
    first = recompute.standing_attempt(state, claim_id)
    second_code = None if first is None else (
        _intact_bytes(first.get("script_path"), first["script_sha256"])
        or _intact_bytes(Path(state) / "claims" / "programs" / (first["script_sha256"] + ".py"), first["script_sha256"]))
    if status["state"] == "agreed" and second_code is None:
        # An agreement whose program Jarvis cannot find is not a second calculation.
        notes.append({"note": "second_calculation_missing"})
        status = {**status, "state": "pending"}
    if status["state"] == "disagreed":
        problems.append(finding("recompute_disagreed", claim_id, "A second calculation disagreed."))
    if not invalid:
        problems += _rerun_findings(record, state)
    regenerated = not invalid and _regenerated(state, record)

    facts.append({"fact": "calculated", **recorded_by(record), "script_sha256": record["script_sha256"]})
    if regenerated:
        facts.append({"fact": "rerun_identical", "by": "jarvis", "channel": None})
    if status["state"] == "agreed":
        facts.append(_agreement(record, first))
    facts += _data_facts(state, record, notes)

    notes += _program_notes(_intact_bytes(record["script_path"], record["script_sha256"]), record, "first")
    if first is not None:
        notes += _program_notes(second_code, record, "second")
        if first.get("same_form") or first.get("identical_form"):
            notes.append({"note": "same_form_as_first"})
        notes += [{"note": "same_value_without_data", "calculation": which}
                  for which in first.get("same_without_data", ())]
    notes += [{"note": "same_form_as_disputed", "claim_id": other} for other in _disputed_twins(state, record)]
    if (status["state"] != "pending" and _is_number(record["value"])  # never before the value is shown
            and {str(record["value"]), _format_value(record)} & set(_tokens(record["definition"]
                                                                            + " " + (record["unit"] or "")))):
        notes.append({"note": "value_in_description"})

    signature, declined = None, []
    if not invalid and not problems and regenerated and status["state"] == "agreed":
        signature, declined = _signature(state, record, notes, first)
    if signature is not None:
        facts.append(signature)
    facts += declined
    if invalid:
        return "invalid"
    if problems:
        return "disputed"
    if not regenerated:
        return "recorded"
    if status["state"] != "agreed":
        return "regenerated"
    return "signed" if signature is not None else "recalculated"


def _agreement(record, attempt):
    """The ``second_calculation_agreed`` fact for the attempt the receipt stands on.

    ``printed_same`` says whether the two values print the same at the recorded decimals
    (equal values when no decimals are recorded). When they do not, the second value only
    fell within the tolerance the author set, and the fact carries ``first_value``,
    ``second_value``, ``tolerance`` and ``decimals`` so the page can say so."""
    second = attempt["value"]
    if record["decimals"] is None or not (_is_number(second) and _is_number(record["value"])):
        printed_same = encode(second) == encode(record["value"]) or second == record["value"]
    else:
        printed_same = _format_value(record) == _format_value({**record, "value": second})
    fact = {"fact": "second_calculation_agreed", **recorded_by(attempt), "script_sha256": attempt["script_sha256"],
            "label": attempt.get("submitted_by"), "attempt": attempt["attempt"], "printed_same": printed_same}
    if not printed_same:
        fact.update(first_value=record["value"], second_value=second, tolerance=record["tolerance"],
                    decimals=record["decimals"])
    return fact


def _decision(state, kind, subject_id, record=None, *, notes=None, **extra):
    """``(who, extra_facts)`` for one decided subject, read from ``signoff.decision_standing``,
    which holds the only rule for combining decisions (its module docstring).

    ``who`` is ``{"by", "channel"}`` of whoever the subject rests on now, ``{"by": None,
    "channel": None, "rests_on_nobody": True}`` when a person decided and nobody's approval
    carries it now, or ``recorded_by(record)`` when no decision is known (a ``run.py``
    approval; None when there is no record). A person's latest decision is added as
    ``person``: ``{"decision", "current", "at"}``. ``extra_facts`` is a ``declined`` fact
    when the person's latest decision was a decline; its ``subject_id`` is what the person
    decided on and ``current`` says whether that is still what is there now (a decline of
    other final choices is not a decline of these)."""
    from . import signoff
    found = signoff.decision_standing(state, kind, subject_id, notes=notes)
    if found["rests_on"] is not None:
        who = {"by": found["rests_on"], "channel": found["channel"], "at": found["at"]}
    elif found["person"] is None:
        who = recorded_by(record) if record is not None else None
    else:
        who = {"by": None, "channel": None, "rests_on_nobody": True}
    if who is not None and found["person"] is not None:
        who["person"] = {key: found["person"][key] for key in ("decision", "current", "at")}
    if kind == "freeze" and who is not None:
        who["after_holdout_read"] = found["person_after_holdout_read"] is True
    declined = []
    if found["declined_at"] is not None:
        declined.append({"fact": "declined", "by": "person", "channel": "review_page", "about": kind,
                         "subject_id": found["person"]["subject_id"], **extra,
                         "request_id": found["person"]["request_id"], "current": found["person"]["current"],
                         "at": found["declined_at"]})
    return who, declined


def _signature(state, record, notes, attempt):
    """``(signed fact or None, extra_facts)`` for a recalculated claim: signed only when the
    claim rests on a person's current approval on the review page (``_decision``). What the
    page showed, and so what the person signed, includes the second calculation the receipt
    stands on (``recompute.standing_attempt``), so a signature binds to that program."""
    who, declined = _decision(state, "claim", record["claim_id"], notes=notes)
    if who is None or who.get("by") != "person":
        return None, declined
    return {"fact": "signed", "by": "person", "channel": "review_page", "at": who["at"],
            "attempt": attempt["attempt"], "second_script_sha256": attempt["script_sha256"]}, declined


def _approval_fact(state, code, kind, subject_id, record, **fields):
    who, declined = _decision(state, kind, subject_id, record, **{key: value for key, value in fields.items()
                                                                  if key == "dataset_id"})
    return [{"fact": code, **who, **fields}] + declined


def _data_facts(state, record, notes):
    from . import dataset_proposals
    facts, bundled = [], False
    for dataset_id in dict.fromkeys(item["dataset_id"] for item in record["inputs"].values()):
        approved = dataset_proposals.approval(state, dataset_id)
        if approved is not None:
            facts += _approval_fact(state, "data_approved", "dataset", approved["proposal_id"], approved,
                                    dataset_id=dataset_id, label=approved.get("reviewer"))
        else:
            origin = "bundled_example" if dataset_id in datasets.EXAMPLES else "operator_registry"
            bundled = bundled or origin == "bundled_example"
            facts.append({"fact": "data_not_approved", "by": "jarvis", "channel": None, "dataset_id": dataset_id,
                          "origin": origin})
    for dataset_id in dict.fromkeys(item["dataset_id"] for item in record["inputs"].values()
                                    if item["role"] == "holdout"):
        facts += _approval_fact(state, "choices_frozen", "freeze", dataset_id, exploration.frozen(state, dataset_id) or {},
                                dataset_id=dataset_id)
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
            found["facts"] += _approval_fact(state, "source_approved", "source", approved["proposal_id"], approved,
                                             label=approved.get("reviewer"))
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


def _reruns(state, record):
    """Every recorded rerun of the pinned script on the pinned inputs, oldest first."""
    pinned_inputs = {name: pinned["sha256"] for name, pinned in record["inputs"].items()}
    return [item for item in _query(state, "SELECT record FROM claim_regenerations WHERE claim_id=? ORDER BY seq",
                                    (record["claim_id"],))
            if item.get("script_sha256") == record["script_sha256"] and item.get("inputs") == pinned_inputs
            and not {"script_changed", "input_changed"} & set(item.get("reasons", ()))]


def _rerun_findings(record, state):
    """value_changed / script_failed once any rerun of the unchanged script on unchanged
    inputs was not identical. Permanent: later identical reruns do not clear it."""
    found = []
    for item in _reruns(state, record):
        if item.get("identical") is not True:
            reasons = [reason for reason in ("value_changed", "script_failed") if reason in item.get("reasons", ())]
            found += [finding(reason, record["claim_id"], "A rerun of the unchanged script on unchanged inputs did "
                              "not reproduce the value; record a new claim with a fixed program.")
                      for reason in reasons or ["value_changed"] if reason not in {f["reason"] for f in found}]
    return found


def _regenerated(state, record):
    reruns = _reruns(state, record)
    return bool(reruns) and all(item.get("identical") is True and encode(item.get("value")) == encode(record["value"])
                                for item in reruns)


def regenerate(state, claim_id):
    """Rerun a computed claim's pinned script on its pinned inputs and append the result.

    When the script or an input changed, nothing runs and those problems are returned.
    Otherwise a different value gives value_changed and a failure script_failed. One rerun of
    the unchanged script on unchanged inputs that differs makes the claim disputed for good.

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
            elif value_hidden(state, claim_id):
                # The program's own messages could print the hidden value.
                findings.append(finding("script_failed", claim_id, "The rerun failed. Its messages are kept back "
                                        "until the second calculation has been sent, as they could show the value."))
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


def _view(state, claim_id, blind=False):
    """What ``kit/page.py`` needs about one claim: its standing plus the fields a receipt
    line prints. None for a claim that was never recorded. With ``blind``, a value that is
    still hidden (``value_hidden``) is ``page.KEPT_BACK``: no value at all, the same for every
    hidden value, so nothing the page builder finds, notes or prints can depend on it, and
    the page cannot format it."""
    try:
        record = claim(state, claim_id)
    except Refused:
        return None
    view = standing(state, claim_id)
    if record["kind"] == "computed":
        value = record["value"]
        if blind and value_hidden(state, claim_id):
            value = page.KEPT_BACK
        view.update(value=value, unit=record["unit"], decimals=record["decimals"],
                    description=record["definition"])
    elif record["kind"] == "sourced":
        view.update(excerpt=record["excerpt"], origin=record["locator"])
    else:
        view.update(reasoning=record["rationale"], depends_on=list(record["depends_on"]))
    return view


def _page(state, source, require, blind):
    if blind and require not in ("recalculated", "signed"):
        raise Refused("invalid_option", "A check or build that keeps hidden values hidden needs at least the grade "
                      "recalculated, which no hidden value has.")
    cache = {}

    def lookup(claim_id):
        if claim_id not in cache:
            cache[claim_id] = _view(state, claim_id, blind) if isinstance(claim_id, str) else None
        return cache[claim_id]

    return page.build(source, lookup, require=require)


def check_document(state, source, *, require="recalculated", blind=True):
    """Check a page source without building it (``kit/page.py`` has the rules).

    Returns ``{"buildable": bool, "findings": [...], "standing": {"grade", "by_person",
    "typed", "notes"}, "claims": [...]}``. Findings carry the 1-based ``line``; a claim's
    problems carry the line of its first use, and a judgment's dependencies are checked
    too. ``blind`` (the default; it needs ``require`` recalculated or signed) treats every
    value that is still hidden as kept back (``page.KEPT_BACK``), so no finding can show or
    depend on it.
    Raises ``Refused("invalid_option")`` for an unknown ``require`` (one of
    ``MINIMUM_GRADES``) or a source that is not text.
    """
    built = _page(state, source, require, blind and require in ("recalculated", "signed"))
    return {"buildable": not built["findings"], "findings": built["findings"], "standing": built["standing"],
            "claims": built["claims"]}


def build_document(state, source, *, require="recalculated", blind=False):
    """Build the page Jarvis prints, or refuse.

    Raises ``Refused("build_refused", findings=...)`` when there is any finding (the same
    findings ``check_document`` returns). Otherwise returns ``{"markdown": str, "standing":
    {...}, "findings": [], "claims": [...]}``. The chat tools pass ``blind``: findings never
    show a hidden value, and ``require`` must be recalculated or signed.
    """
    built = _page(state, source, require, blind)
    if built["findings"]:
        raise Refused("build_refused", f"The document has {len(built['findings'])} finding(s).",
                      findings=built["findings"])
    return {"markdown": built["markdown"], "standing": built["standing"], "findings": [], "claims": built["claims"]}


def _format_value(record):
    return page._format_value(record)

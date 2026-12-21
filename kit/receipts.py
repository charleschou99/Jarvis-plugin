"""Claim receipts, grades and the document gate: Jarvis cannot show an unproven number.

Owner: the receipts implementer. No other new module writes this module's state.

Every figure and every factual sentence in a Jarvis output document carries a receipt of
exactly one kind, recorded here as an immutable *claim* with a unique ``claim_id``
(``CLAIM_ID``: lowercase letters, ``_`` and ``-``, no digits, because every ``[[id]]``
renders as visible text; claims stored before this rule are not migrated):

``computed``  produced by a script from registered data. The receipt pins the script
              bytes (sha256), the inputs (journaled ``kit/exploration.py`` reads: dataset id,
              role, partition id, partition sha256), the plain-language definition, and
              the value. Jarvis runs the script itself; the author never types the value.
``sourced``   backed by a capture on disk: a locator (where it came from), the capture
              (path + sha256) and the excerpt relied on, which must occur in the capture.
              A locator ``jarvis:split/<dataset_id>`` points at a recorded split; Jarvis
              writes that record's canonical JSON (``kit.store.encode``) as the capture.
              Any other (outside) capture must be a saved source the researcher approved
              by hash (``kit/source_approvals.py``) under the same locator.
``judgment``  the author's opinion. It must be visibly labelled in the document and may
              lean on other claims by id.

Script contract (``run_script``) - used for primary scripts here and for verifier scripts
in ``kit/recompute.py``:

    Jarvis copies the script bytes into a fresh temporary directory, hashes exactly the
    bytes it will execute, writes ``request.json`` next to it and runs
        sys.executable -I -B <script copy> <request.json> <result.json>
    with that directory as the working directory. ``request.json`` is
        {"inputs": {"<input name>": [ {column: str, ...}, ... ], ...}, **extra}
    (rows are exactly the partition rows; every value is a string, as read from the CSV).
    The script must exit 0 and write ``result.json`` as
        {"values": {"<key>": <finite JSON number or string>, ...}}
    stdout/stderr are captured for diagnostics only. No network access is needed or given.

Document format (Markdown source, one statement per line):

    # Synthetic desk note                         <- heading: no marker needed, no digits
    The partition holds {{contract_count}} contracts.         <- value marker
    Contracts are split chronologically. [[split_rule]]        <- citation marker
    Judgment: weekly rolls will dominate. [[outlook]]           <- labelled judgment

  * ``{{claim_id}}`` inserts the value of a *computed* claim, formatted with the claim's
    ``decimals`` (``f"{value:.{decimals}f}"``) or ``str(value)`` when ``decimals`` is None.
  * ``[[claim_id]]`` attaches a claim of any kind to the statement.
  * A heading is an ATX heading only: 1-6 ``#`` followed by a space, a tab or the end of
    the line. Every other non-blank line (``#The ...`` included) is one statement and
    must carry at least one marker. A leading list bullet (``- `` or ``* ``) is allowed.
  * A heading whose title (markers, emphasis and closing ``#`` removed, NFKC, case
    ignored) is ``Receipts`` is ``reserved_heading``: Jarvis appends the only Receipts
    section.
  * A value marker must not touch anything that would merge into the rendered number:
    another value marker, a digit, a ``.`` or ``,`` directly before it, a ``.`` or ``,``
    directly after it that is followed by a digit or a value marker, or a standalone sign
    (``-``, ``+``, ``−``, ``±`` not preceded by a letter or digit) directly before it.
    So ``{{a}}{{a}}``, ``.{{a}}`` and ``{{a}},{{a}}`` are ``hand_typed_number``, while a
    sentence period (``... is {{a}}.``) is fine.
  * Numbers outside markers (headings included) are hand-typed unless a sourced claim
    cited on the same line covers them:
      - Text is first read as a reader sees it: HTML entities are unescaped
        (``html.unescape``) and the result is NFKC-normalised, so "&half;", "½", "¹²"
        and "⑫" carry digits. The same normalisation applies to excerpts.
      - A *number token* is a maximal match of ``NUMBER_TOKEN`` (digits, optionally
        joined by single ``.`` or ``,`` between digits), found left to right without
        overlap. A sign, a unit or a trailing sentence period is not part of the token:
        "0.05." gives "0.05"; "2014-03-05" gives "2014", "03", "05"; "1,250" is one token.
      - A line may carry number tokens outside markers only if it cites (``[[id]]``) at
        least one recorded *sourced* claim, cites no judgment claim, and has no ``{{id}}``
        value marker. Judgment and computed lines are unchanged: their numbers come only
        through ``{{id}}``.
      - On such a line every token must be *equal as a string* to a token of the excerpt
        of a sourced claim cited on that same line (tokenised the same way). So "0.05" is
        not covered by "10.055" or "0.050", "12" is not covered by "2012", and a number
        from a sourced claim cited on another line covers nothing here.
      - The tokens must also keep the excerpts' order: reading the line's tokens left to
        right, each must be found in one of the excerpts cited on the line at or after
        the position last used in that excerpt (so a number may repeat the one just
        used, and numbers from different excerpts may interleave). Swapping two numbers
        of one excerpt is therefore ``hand_typed_number``, with a detail saying the order
        differs.
      - Any token not covered, or out of order, is ``hand_typed_number``. Covered tokens
        are copied into the built output unchanged.
  * A statement citing a judgment claim must start (after any bullet) with
    ``JUDGMENT_LABEL``; the label stays visible in the built output.

Built output: the same Markdown with every ``{{id}}`` replaced by the formatted value and
every ``[[id]]`` replaced by a visible reference ``[id]``, followed by a ``## Receipts``
section: one plain-language sentence on how to read it (``plain_words.LEGEND``), then one
line per claim used, in first-use order, each containing the claim id,
its kind and its grade (plus, for computed claims, definition, value, script sha256, input
partitions and, when it is not zero, the blind recompute tolerance; for sourced claims,
locator, who approved the source, capture sha256 and excerpt; for judgments, rationale and dependencies).

Grades (``grade``), ordered by how far a claim has been proven:
  computed: "invalid"     an integrity finding (script or input bytes changed)
            "disputed"    integrity holds but the blind recompute disagreed
            "recorded"    receipt recorded, integrity holds, and the latest rerun of the
                          unchanged script on unchanged inputs (if any) was not identical
            "regenerated" the latest rerun of the unchanged script on unchanged inputs
                          reproduced the value identically
            "confirmed"   regenerated AND the blind recompute agreed
  sourced:  "invalid"         the capture is missing or changed
            "unapproved"      the capture is intact but its bytes and locator are not an
                              approved source (a claim recorded before approval existed)
            "excerpt_matched" intact and approved (always, for ``jarvis:split`` captures)
  judgment: "judgment"
These grades are new and separate: nothing here reads or changes the ``evidence_status``
of study findings in ``kit/outcomes.py``.

Claim finding reasons (``check_claim``, ``regenerate``, ``check_document``):
  script_changed       the script at ``script_path`` is missing or its sha256 changed
  input_changed        a read's stored partition rows no longer hash to the pinned sha256
  recompute_disagreed  ``recompute.status(...)["state"] == "disagreed"``
  capture_missing      the capture file is gone
  capture_changed      the capture file's sha256 changed
  source_not_approved  an outside capture's bytes are not approved under the claim's locator
                       (a sourced claim recorded before source approval existed)
  value_changed        the rerun produced a different value; ``check_claim`` keeps
                       reporting it while the latest rerun of the unchanged script on
                       unchanged inputs was not identical
  script_failed        the rerun exited non-zero or wrote no valid result (reported by
                       ``check_claim`` on the same terms as value_changed)
  unstated_constant, input_not_gated, script_not_checkable
                       the intact pinned script breaks the script-constant rule below (a
                       computed claim recorded before that rule existed); one finding per
                       item, carrying ``script_line``, ``literal`` and ``value``
``check_document`` also reports these findings for every claim a cited judgment depends
on, transitively through ``depends_on``; the finding's ``subject`` is the dependency and
its ``line`` the judgment's first use.
Document finding reasons (``check_document``):
  hand_typed_number          a number token outside markers that no sourced claim cited
                             on the same line covers, or numbers out of the excerpt's order
                             (one finding per offending line and kind); an ordered-list
                             number is not counted when it is 1 or one more than the
                             item before
  value_altered              text next to a value marker changes the number a reader sees
                             (``_value_problems``: sign, dash, bracket, digit, scale word,
                             emphasis or anything but a plain space or closing punctuation;
                             read across lines a chat window joins into one paragraph)
  hidden_character           a character a reader cannot see, or a space other than U+0020
                             (``_hidden``: Unicode Cc, Cf, Co, Cs, Cn, Zl, Zp, other Zs)
  markup_in_statement        HTML, a character reference, a link, an image or a bracket
                             outside a [[ ]] marker
  reserved_heading           a line whose letters alone spell Receipts or Receipt
  capture_not_split_rule     a jarvis:split/ claim whose capture is not the split's rule
                             alone (recorded before captures were limited to the rule)
  unreceipted_statement      a statement line with no marker
  unknown_claim              a marker names a claim id that was never recorded
  value_marker_not_computed  ``{{id}}`` names a sourced or judgment claim
  judgment_unlabelled        a statement cites a judgment claim without ``JUDGMENT_LABEL``
  grade_below_minimum        a computed claim's grade is below ``require`` (but not
                             invalid or disputed, which report their own reasons)

Refusal reasons for ``record_*`` and ``run_script`` (``kit.refusals.Refused.reason``,
``subject`` = claim id where there is one):
  invalid_claim_id, claim_exists, definition_missing, input_not_gated, unknown_read,
  script_missing, script_failed, value_missing, invalid_value, invalid_option,
  capture_missing, excerpt_not_in_capture, unsupported_locator, unknown_dependency,
  unknown_claim, not_computed, build_refused, source_not_approved and
  locator_not_approved (``record_sourced``: the outside capture is not an approved source,
  or is approved only under another locator), source_changed (a read's registration
  changed; ``record_computed`` and ``regenerate``), recompute_disagreed (the same program
  was already disputed; ``record_computed``), unstated_constant and script_not_checkable
  (``record_computed``, the script-constant rule below), text_value_not_in_data (a text
  value that is not exactly a cell of the input rows), value_not_from_data (the script,
  run again with every input emptied, exits cleanly with the same value; also
  ``recompute.submit``). ``invalid_option`` also covers a nonzero tolerance without
  ``decimals`` or wider than ``_tolerance_limit(decimals)`` (half a unit of the last shown
  digit) and a unit or definition with hidden characters or HTML; an input name must
  match ``_INPUT_NAME`` (``input_not_gated`` otherwise).

Script-constant rule (``record_computed`` here, ``recompute.submit`` for the verifier):
before a script runs, ``kit/script_constants.py`` reads its exact bytes (never running
them) against the claim's definition. Every number in it must be trivial (0, 1 or 2) or
written in the definition, so that the blind recompute and the receipt line see every
assumption. The refusal's ``findings`` hold one finding per item: ``reason``, ``subject``
(claim id), ``line`` (1-based, in the program as written: the wrapper lines of a chat
program, ``calc_programs.HEADER``, are not counted), ``detail``, ``literal`` (the source
text as written) and ``value``. Refusal reason, most serious first:
  script_not_checkable  reflection or decoding code (``eval``, ``getattr``, ``__doc__``,
                        ``base64`` ...): Jarvis cannot tell which numbers it uses
  input_not_gated       a path written into the script, ``sys.argv`` other than [1] and
                        [2], ``__file__``, path steps, the environment, network or
                        process modules: a value from outside the gated inputs
  unstated_constant     a number, a number in text or a named constant (``math.pi``) that
                        is neither trivial nor in the definition
A script that cannot be read as Python is ``script_failed``. Claims recorded before this
rule are not refused on ``regenerate`` (their bytes are pinned); ``check_claim`` reports
them instead, so they cannot reach a page silently.

Storage: the module creates its own tables lazily (``CREATE TABLE IF NOT EXISTS`` on the
journal connection) or immutable JSON under ``<state>/claims/``. Claims are never updated
or deleted; regenerations are appended as their own records.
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

from . import datasets, exploration, plain_words
from .refusals import Refused, finding  # noqa: F401  (Refused re-exported for callers)
from .store import Journal, digest, encode, now


CLAIM_ID = r"[a-z][a-z_-]{0,63}"
KINDS = ("computed", "sourced", "judgment")
JUDGMENT_LABEL = "Judgment:"
NUMBER_TOKEN = r"\d+(?:[.,]\d+)*"
COMPUTED_GRADES = ("invalid", "disputed", "recorded", "regenerated", "confirmed")
SOURCED_GRADES = ("invalid", "unapproved", "excerpt_matched")
JUDGMENT_GRADES = ("judgment",)
MINIMUM_GRADES = ("recorded", "regenerated", "confirmed")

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
_STDERR_TAIL = 2000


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


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_value(value):
    return _is_number(value) or isinstance(value, str)


def _sha_file(path):
    return _sha256(Path(path).read_bytes()).hexdigest()


def _collapse(text):
    return re.sub(r"\s+", " ", text)


def _normalise(text):
    """What a reader sees: HTML entities unescaped, then Unicode NFKC (so "&half;", "½",
    "¹²" and "⑫" become plain digits)."""
    return unicodedata.normalize("NFKC", html.unescape(text))


def _tokens(text):
    return _TOKEN_RE.findall(_normalise(text))


class _Canonical(ast.NodeTransformer):
    """Docstrings dropped and every identifier alpha-renamed in order of first appearance."""

    def __init__(self):
        self.names = {}

    def _name(self, name):
        if name is None:
            return None
        return self.names.setdefault(name, f"_v{len(self.names)}")

    def _strip_docstring(self, node):
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)):
            node.body = body[1:] or [ast.Pass()]

    def generic_visit(self, node):
        self._strip_docstring(node)
        return super().generic_visit(node)

    def visit_Name(self, node):
        node.id = self._name(node.id)
        return node

    def visit_arg(self, node):
        node.arg = self._name(node.arg)
        node.annotation = None
        return self.generic_visit(node)

    def _named(self, node):
        node.name = self._name(node.name)
        return self.generic_visit(node)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _named

    def visit_alias(self, node):
        if node.asname is not None:
            node.asname = self._name(node.asname)
        elif "." not in node.name:
            self._name(node.name)
        return node

    def visit_Global(self, node):
        node.names = [self._name(name) for name in node.names]
        return node

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node):
        node.name = self._name(node.name)
        return self.generic_visit(node)


def program_sha256(code):
    """sha256 of a script's canonical program form, or None if it is not valid Python.

    The canonical form is the syntax tree without comments, layout, docstrings or
    annotations on arguments, with every identifier (variables, functions, classes,
    arguments, import aliases) renamed in order of first appearance. Two scripts that
    differ only in those respects have the same ``program_sha256``. Attribute names,
    keyword-argument names and constants are kept. Used for the blind recompute's reuse
    check and to stop a disputed script being recorded again under a new claim id.
    """
    if isinstance(code, str):
        code = code.encode("utf-8")
    try:
        tree = ast.parse(code)
        tree = _Canonical().visit(tree)
        return _sha256(ast.dump(tree, annotate_fields=False, include_attributes=False).encode()).hexdigest()
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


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


def run_script(script, inputs, *, extra=None, timeout=60, with_program=False, screen=None):
    """Run a script under the contract in the module docstring.

    ``script`` is a path; ``inputs`` maps input names to row lists; ``extra`` is merged
    into ``request.json`` (``kit/recompute.py`` passes ``{"claim_id": ...}``).

    Returns ``{"script_sha256": str, "values": {key: value, ...}}``; with
    ``with_program=True`` also ``"code"`` (the exact bytes that ran, for ``program_form``) and
    ``"program_sha256"`` (``program_sha256`` of the exact bytes
    that ran, or None).
    ``screen``, when given, is called with the exact bytes that will run, after they are
    read and hashed and before anything is written or executed; a ``Refused`` it raises
    passes through unchanged and nothing runs.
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
    if screen is not None:
        screen(code)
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
            return {"script_sha256": script_sha256, "program_sha256": program_sha256(code), "code": code,
                    "values": values}
        return {"script_sha256": script_sha256, "values": values}
    finally:
        shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------- script constants

_CONSTANT_REASONS = {"number": "unstated_constant", "string_digits": "unstated_constant",
                     "named_constant": "unstated_constant", "compared_text": "unstated_constant",
                     "outside_source": "input_not_gated", "dynamic": "script_not_checkable"}
# Detail per kind. ``literal`` is the source as written; for a worked-out value it is the
# expression the value came from (``-window`` for -8), so it is named as such.
_CONSTANT_DETAILS = {
    "number": "The calculation uses the number {value}{source} but the definition does not say so.",
    "string_digits": "The calculation uses the number {value}{source} but the definition does not say so.",
    "named_constant": "The calculation uses the named number {value}{source} but the definition does not say so.",
    "compared_text": "The calculation compares the data with the word {value!r}{source} but the definition does "
                     "not use that word.",
    "outside_source": "The calculation reads from outside its inputs ({literal}).",
    "dynamic": "The calculation builds values at run time ({literal}), so Jarvis cannot tell which numbers it "
               "uses.",
}


def _constant_detail(item, literal):
    if literal.strip() == str(item["value"]).strip():
        source = ""
    elif item["kind"] == "compared_text" or _TOKEN_RE.fullmatch(literal.strip().lstrip("-+")):
        source = f" (written {literal})"
    else:
        source = f" (worked out from {literal})"
    return _CONSTANT_DETAILS[item["kind"]].format(value=item["value"], literal=literal, source=source)


def constant_findings(code, definition, subject=None):
    """Findings for the script-constant rule (module docstring) on script bytes or text.

    One finding per item of ``script_constants.unstated_constants``; ``line`` counts lines
    of the program as written (a chat program's wrapper header is not counted). Raises
    ``ValueError`` when the script cannot be read as Python.
    """
    from . import calc_programs, script_constants
    items = script_constants.unstated_constants(code, definition)
    header = calc_programs.HEADER if isinstance(code, str) else calc_programs.HEADER.encode("utf-8")
    offset = calc_programs.HEADER.count("\n") if code.startswith(header) else 0
    found = []
    for item in items:
        reason = _CONSTANT_REASONS[item["kind"]]
        literal = _one_line(item["literal"])[:120]
        found.append({**finding(reason, subject, _constant_detail(item, literal), max(item["line"] - offset, 1)),
                      "literal": item["literal"], "value": item["value"], "kind": item["kind"]})
    return found


def refuse_unstated_constants(code, definition, subject=None):
    """Raise ``Refused`` when script bytes break the script-constant rule; return None otherwise."""
    try:
        found = constant_findings(code, definition, subject)
    except ValueError:
        raise Refused("script_failed", "The script is not valid Python, or is too deeply nested to check.",
                      subject=subject) from None
    reasons = {item["reason"] for item in found}
    if "script_not_checkable" in reasons:
        raise Refused("script_not_checkable", "The script builds values at run time, so Jarvis cannot tell which "
                      "numbers it uses.", subject=subject, findings=found)
    if "input_not_gated" in reasons:
        raise Refused("input_not_gated", "The script reads from outside its gated inputs.", subject=subject,
                      findings=found)
    if found:
        numbers = list(dict.fromkeys(str(item["value"]) for item in found if item["kind"] != "compared_text"))
        words = list(dict.fromkeys(repr(item["value"]) for item in found if item["kind"] == "compared_text"))
        parts = ([("numbers" if len(numbers) > 1 else "the number") + " " + ", ".join(numbers)] if numbers else []) \
            + ([("the words" if len(words) > 1 else "the word") + " " + ", ".join(words)] if words else [])
        raise Refused("unstated_constant", "The script uses " + " and ".join(parts) + ", which its definition "
                      "does not state.", subject=subject, findings=found)


def _pinned_constant_findings(record):
    """Script-constant findings for a computed claim's intact pinned script (a claim recorded
    before the rule); [] when the script is missing or changed (integrity reports that)."""
    try:
        code = Path(record["script_path"]).read_bytes()
    except OSError:
        return []
    if _sha256(code).hexdigest() != record["script_sha256"]:
        return []
    claim_id = record["claim_id"]
    try:
        found = constant_findings(code, record["definition"], claim_id)
    except ValueError:
        return [finding("script_not_checkable", claim_id, "The pinned script could not be read as Python.")]
    # Claim findings carry the page line; the script line moves to its own key.
    return [{**item, "script_line": item["line"], "line": None} for item in found]


# ---------------------------------------------------------------- recording


def record_computed(state, claim_id, *, script, inputs, definition, value_key=None, decimals=None,
                    unit=None, tolerance=0):
    """Run ``script`` on journaled reads and record a computed claim.

    ``inputs`` maps an input name to ``{"read_id": str}`` (a read journaled by
    ``exploration.read_partition``). Any other spec, such as ``{"path": ...}``, is refused
    with ``input_not_gated``: data that did not come through a recorded split partition can
    never back a claim. Jarvis feeds the script ``exploration.read_rows`` for each read.
    ``value_key`` (default ``claim_id``) selects the value from the script's ``values``.
    ``decimals`` (None or int 0-12) controls display only. ``tolerance`` (finite number
    >= 0) is the absolute tolerance the blind recompute uses; it is never refused, but the
    receipt line states it whenever it is not zero. ``unit`` is optional text shown in the
    receipt.

    Further gates:
      * unstated_constant, input_not_gated, script_not_checkable, script_failed: the
        script-constant rule in the module docstring, applied to the exact bytes before
        they run, against ``definition``.
      * source_changed: for each read whose dataset is in the default catalog
        (``dataset_proposals.catalog(state)``), the dataset's current metadata must still
        equal the source of the split the read was taken under. Stated limit: a dataset
        absent from the default catalog (for example one only ever passed to exploration
        as an explicit ``catalog``) cannot be checked and is let through.
      * invalid_option: a numeric value may not appear in the definition or the unit as
        a whole number token (after the document normalisation), neither as recorded
        (``str(value)``) nor as displayed (with ``decimals``); the author must reword.
        This occasionally refuses an honest definition whose parameter equals the value.
      * recompute_disagreed: refused when a recorded computed claim with the same program
        (same ``script_sha256`` or same ``program_form``, whatever its size and result
        label) and the same input partitions (partition id and sha256, whatever the input
        names) has a disagreeing blind recompute (``_refuse_disputed_twin``).
      * script_not_checkable: also when ``program_form`` is None (nested too deeply).

    Returns (and stores) the claim::

        {"claim_id": str, "kind": "computed", "definition": str,
         "script_path": str,            # absolute path of the script as given
         "script_sha256": str,          # of the bytes that ran
         "program_sha256": str | None,  # program_sha256() of the bytes that ran (kept for
                                        # kit/source_approvals.py; not used for copy checks)
         "program_identity": {"sha256": str, "size": int, "version": int, "python": str},
                                        # program_form() of the bytes that ran
         "inputs": {name: {"read_id": str, "dataset_id": str, "role": str,
                           "partition_id": str, "sha256": str}, ...},
         "value_key": str, "value": number | str,
         "decimals": int | None, "unit": str | None, "tolerance": number,
         "recorded_at": str, "receipt_sha256": str}

    ``receipt_sha256`` is a digest of every other field. Raises ``Refused`` with
    invalid_claim_id, claim_exists, definition_missing, input_not_gated, unknown_read,
    source_changed, script_missing, script_failed, unstated_constant, script_not_checkable,
    value_missing, invalid_value, invalid_option or recompute_disagreed.
    """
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
    for field, text in (("definition", definition), ("unit", unit or "")):
        problems = text_problems(text, brackets=False)  # brackets are escaped on the receipt line
        if problems:
            raise Refused("invalid_option", f"The {field} holds hidden characters or markup that would change how "
                          f"the receipt reads: {problems[0][1]}", subject=claim_id)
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
        ran = run_script(script, rows, with_program=True,
                         screen=lambda code: refuse_unstated_constants(code, definition, claim_id))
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
    if isinstance(value, str) and not _text_in_rows(value, rows):
        raise Refused("text_value_not_in_data", "A calculated text value must be a label that occurs, exactly, as "
                      "a cell of the input rows (a ticker, a date, a category).", subject=claim_id)
    refuse_value_without_data(script, rows, value_key, value, claim_id, sha256=ran["script_sha256"])
    if _is_number(value):
        shown = {str(value), _format_value({"value": value, "decimals": decimals})}
        for field, text in (("definition", definition), ("unit", unit or "")):
            if shown & set(_tokens(text)):
                raise Refused("invalid_option", f"The {field} contains the claim's own value, which would "
                              "unblind the recompute. Reword it without the number.", subject=claim_id)
    form = program_form(ran["code"], value_key)
    if form is None:
        raise Refused("script_not_checkable", "Jarvis cannot work out the form of this program (it is nested too "
                      "deeply), so it cannot check it against disputed calculations.", subject=claim_id)
    _refuse_disputed_twin(state, claim_id, ran, pinned, form)
    record = {"claim_id": claim_id, "kind": "computed", "definition": definition,
              "script_path": str(Path(script).absolute()), "script_sha256": ran["script_sha256"],
              "program_sha256": ran["program_sha256"], "program_identity": form,
              "inputs": pinned, "value_key": value_key, "value": value, "decimals": decimals,
              "unit": unit, "tolerance": tolerance, "recorded_at": now()}
    return _insert_claim(state, _seal(record))


_INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def _tolerance_limit(decimals):
    """The widest tolerance for a value shown with ``decimals``: half a unit of the last shown digit."""
    return 0.5 * 10 ** (-decimals)


def _text_in_rows(value, rows):
    return any(value == cell for table in rows.values() for row in table for cell in row.values())


def refuse_value_without_data(script, rows, value_key, value, subject, *, extra=None, sha256=None):
    """Refuse ``value_not_from_data`` when the script, run once more on the same inputs with
    every row removed, still exits cleanly and returns the same value under ``value_key``.

    An honest count returns 0 and an honest mean fails on no rows, so neither is refused,
    unless the honest value is itself what an empty input gives (a count of zero). A script
    that checks for empty input and answers differently is not caught. ``sha256``, when
    given, must match the bytes that run again (a script swapped in between is refused
    with script_failed)."""
    empty = {name: [] for name in rows}
    try:
        again = run_script(script, empty, extra=extra)
    except Refused:
        return  # failing on no data is what a calculation from the data does
    if sha256 is not None and again["script_sha256"] != sha256:
        raise Refused("script_failed", "The script changed while it was being checked.", subject=subject)
    if value_key in again["values"] and encode(again["values"][value_key]) == encode(value):
        raise Refused("value_not_from_data", "The calculation gives the same value with every row of its input "
                      "removed, so the value does not come from the data.", subject=subject)


def _require_current_sources(state, pinned, claim_id):
    """Refuse source_changed when a read's dataset is in the default catalog and its current
    metadata no longer equals the source of the split the read was taken under."""
    from . import dataset_proposals
    catalog = dataset_proposals.catalog(state)
    for name, item in pinned.items():
        entry = catalog.get(item["dataset_id"])
        if entry is None:
            continue  # not checkable: the dataset is not in the default catalog
        record = None
        if (Path(state) / "journal.sqlite3").exists():
            db = Journal.reader(state)
            try:
                record = datasets.split_record(db, item["dataset_id"])
            except sqlite3.OperationalError:
                record = None
            finally:
                db.db.close()
        if record is None or record["source"] != datasets.metadata(item["dataset_id"], entry):
            raise Refused("source_changed", f"Input {name!r}: the registration of {item['dataset_id']} changed "
                          "after this read's split was recorded.", subject=claim_id)


def _partitions(pinned):
    return sorted((item["partition_id"], item["sha256"]) for item in pinned.values())


_PYTHON = f"{sys.version_info[0]}.{sys.version_info[1]}"
_LABEL = "jarvis-result-label"


def program_form(code, value_key):
    """The form of a calculation for the copy checks: ``kit.program_identity.identity`` of
    ``code`` after every text constant equal to the program's own result label
    (``value_key``, or the claim ID for a second calculation) is replaced by one
    placeholder, because the label a result is written under cannot change it. Returns
    ``{"sha256", "size", "version", "python"}`` or None when the program cannot be
    compared (not Python, nested too deeply). A digest is comparable only with one of the
    same ``version`` (``program_identity.VERSION``) on the same Python minor version."""
    from . import program_identity
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError):
        return None
    if isinstance(value_key, str) and any(isinstance(node, ast.Constant) and type(node.value) is str
                                          and node.value == value_key for node in ast.walk(tree)):
        class _Label(ast.NodeTransformer):
            def visit_Constant(self, node):
                if type(node.value) is str and node.value == value_key:
                    return ast.copy_location(ast.Constant(_LABEL), node)
                return node
        try:
            code = ast.unparse(_Label().visit(tree))
        except (RecursionError, ValueError, MemoryError):
            return None
    found = program_identity.identity(code)
    if found is None:
        return None
    return {"sha256": found["sha256"], "size": found["size"], "version": program_identity.VERSION,
            "python": _PYTHON}


def has_dead_code(code):
    """True when ``code`` holds statements its canonical form removes (an unused name, an
    unreachable branch, a bare constant, a docstring inside the calculation): the program
    as written is larger than the calculation it performs. Plumbing that only reads the
    request or writes the result, imports and a module docstring are not counted."""
    from . import program_identity
    found = program_identity.identity(code)
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError):
        return False
    if found is None:
        return False
    program_identity._unwrap(tree)
    if (tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant)
            and isinstance(tree.body[0].value.value, str)):
        tree.body = tree.body[1:]
    return program_identity._size(tree) > found["size"]


def pinned_form(record):
    """The program form pinned on a computed claim when it was made by this version on this
    Python; otherwise worked out again from the script file while its bytes still match
    the pinned sha256. None when the file is gone or changed and no usable form is pinned
    (the claim is then already invalid, ``script_changed``)."""
    form = record.get("program_identity")
    if isinstance(form, dict):
        from . import program_identity
        if form.get("version") == program_identity.VERSION and form.get("python") == _PYTHON:
            return form
    try:
        code = Path(record["script_path"]).read_bytes()
    except OSError:
        return None
    if _sha256(code).hexdigest() != record["script_sha256"]:
        return None
    return program_form(code, record["value_key"])


def _stored_program(record):
    if record.get("program_sha256"):
        return record["program_sha256"]
    try:
        code = Path(record["script_path"]).read_bytes()
    except OSError:
        return None
    return program_sha256(code) if _sha256(code).hexdigest() == record["script_sha256"] else None


def _refuse_disputed_twin(state, claim_id, ran, pinned, form):
    """Refuse recompute_disagreed when the same calculation on the same partitions already
    backs a claim whose blind recompute disagreed, whatever its size and result label.

    Same means the same script bytes, or the same program form (``program_form``; the
    result label is not part of it, so the value key need not match). When the disputed
    claim's form cannot be worked out (its script is gone, and its pinned form was made by
    another version or Python), its old ``program_sha256`` is compared instead when it has
    one; that digest is coarser (it also matches ``len(x)`` against ``sum(x)``), which can
    only refuse more."""
    from . import recompute
    for other in claims(state):
        if other["kind"] != "computed" or _partitions(other["inputs"]) != _partitions(pinned):
            continue
        same = other["script_sha256"] == ran["script_sha256"]
        if not same:
            theirs = pinned_form(other)
            if theirs is not None:
                same = theirs["sha256"] == form["sha256"]
            elif other.get("program_sha256") and ran.get("program_sha256"):
                same = other["program_sha256"] == ran["program_sha256"]
        if same and recompute.status(state, other["claim_id"])["state"] == "disagreed":
            raise Refused("recompute_disagreed", f"The same script on the same inputs was disputed as "
                          f"{other['claim_id']}; fix the script instead of recording it again.", subject=claim_id)


def _is_catalog_dataset(state, data):
    """True when these bytes are a dataset in the default catalog (raw, CRLF->LF or LF->CRLF)."""
    from . import dataset_proposals
    known = {entry.get("sha256") for entry in dataset_proposals.catalog(state).values()}
    lf = data.replace(b"\r\n", b"\n")
    return bool(known & {_sha256(variant).hexdigest() for variant in (data, lf, lf.replace(b"\n", b"\r\n"))})


def _word_char(char):
    return char.isalnum() or char == "_"


def _occurs_on_boundaries(excerpt, text):
    """True when ``excerpt`` occurs in ``text`` at a place that starts and ends on word
    boundaries: it neither starts nor ends inside a run of letters and digits (so "31"
    does not match inside "2031", nor "1234" inside "a1234b"), and neither starts nor ends
    strictly inside a number token of ``text`` (so "05" does not match inside "0.05")."""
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
    """The bytes Jarvis writes as the capture of a ``jarvis:split/<id>`` claim: the split's
    own rule and nothing else (``kit.store.encode`` of ``record["rule"]``). Hashes, row
    counts and the dataset's source and version text are left out: they are not the rule,
    and the source and version are text the assistant typed when it proposed the data."""
    return encode(record["rule"]).encode("utf-8")


def record_sourced(state, claim_id, *, locator, excerpt, capture=None):
    """Record a sourced claim backed by a capture on disk.

    ``locator`` is a nonempty string saying where the source came from. For an outside
    source ``capture`` is the path of the captured copy; its bytes are hashed and decoded
    as UTF-8. For ``locator == "jarvis:split/<dataset_id>"`` the capture is omitted and
    Jarvis writes the recorded split's rule (``split_capture``) under the state directory
    as the capture. Other ``jarvis:`` locators raise ``unsupported_locator``.

    ``excerpt`` must occur in the capture text after collapsing every run of whitespace to
    a single space on both sides (case-sensitive), at a place that starts and ends on word
    boundaries (``_occurs_on_boundaries``: not inside a run of letters and digits, not
    inside a number token, so "31" does not match inside "2031"); otherwise
    excerpt_not_in_capture. No network access is used. The capture Jarvis writes for a
    split is the split's rule only (``split_capture``).

    An outside capture whose bytes (raw, or with line endings converted either way) equal
    a dataset in the default catalog (``dataset_proposals.catalog(state)``) is refused with
    input_not_gated: dataset values reach a page only through a computed claim on a gated
    read.

    An outside capture must be an approved source (``source_approvals.approve``): its
    sha256 must be approved under ``locator`` (equal, or the approved locator plus a ``#``
    fragment). Otherwise source_not_approved, or locator_not_approved when the bytes are
    approved only under another locator. This is checked after the excerpt.

    Returns (and stores)::

        {"claim_id": str, "kind": "sourced", "locator": str,
         "capture_path": str, "capture_sha256": str, "excerpt": str,
         "recorded_at": str, "receipt_sha256": str}

    Raises ``Refused`` with invalid_claim_id, claim_exists, capture_missing (no capture
    given, the file does not exist, or the Jarvis record does not exist),
    excerpt_not_in_capture (also for an empty excerpt), unsupported_locator,
    input_not_gated, source_not_approved or locator_not_approved.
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
        record = None
        if (Path(state) / "journal.sqlite3").exists():
            db = Journal.reader(state)
            try:
                record = datasets.split_record(db, match.group(1))
            except sqlite3.OperationalError:
                record = None
            finally:
                db.db.close()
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

    Returns (and stores)::

        {"claim_id": str, "kind": "judgment", "rationale": str,
         "depends_on": [claim_id, ...], "recorded_at": str, "receipt_sha256": str}

    Raises ``Refused`` with invalid_claim_id, claim_exists, invalid_option (empty
    rationale) or unknown_dependency (a ``depends_on`` id that was never recorded).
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


def check_claim(state, claim_id):
    """Re-check a claim without running any script; return a list of findings.

    Computed: script_changed, input_changed, recompute_disagreed, and (while integrity
    holds) value_changed or script_failed when the latest recorded rerun of the unchanged
    script on unchanged inputs was not identical, and (while integrity holds)
    unstated_constant / input_not_gated / script_not_checkable when the pinned script breaks
    the script-constant rule (a claim recorded before it). Sourced:
    capture_missing, capture_changed, or (capture intact) source_not_approved when an
    outside capture is not approved under the claim's locator. Judgment: none. Each finding's ``subject`` is the
    claim id. An intact, undisputed claim returns ``[]``. Raises
    ``Refused("unknown_claim")``.
    """
    record = claim(state, claim_id)
    if record["kind"] == "computed":
        integrity = _integrity(state, record)
        if integrity:
            return integrity + _disagreement(state, record)
        return _disagreement(state, record) + _rerun_findings(record, state) + _pinned_constant_findings(record)
    if record["kind"] == "sourced":
        path = Path(record["capture_path"])
        if not path.is_file():
            return [finding("capture_missing", claim_id, "The capture file is gone.")]
        try:
            changed = _sha_file(path) != record["capture_sha256"]
        except OSError:
            return [finding("capture_missing", claim_id, "The capture file could not be read.")]
        if changed:
            return [finding("capture_changed", claim_id, "The capture file's sha256 changed.")]
        split = _SPLIT_LOCATOR.fullmatch(record["locator"])
        if split is not None and not _is_split_rule_capture(state, split.group(1), record["capture_sha256"]):
            return [finding("capture_not_split_rule", claim_id, "The capture holds more of the split record than "
                            "its rule; it was quoted before captures were limited to the rule.")]
        if split is None and _source_approval(state, record) is None:
            return [finding("source_not_approved", claim_id, "The capture is not a source the researcher approved "
                            "under this locator; it was probably quoted before source approval existed.")]
        return []
    return []


def _is_split_rule_capture(state, dataset_id, capture_sha256):
    record = None
    if (Path(state) / "journal.sqlite3").exists():
        db = Journal.reader(state)
        try:
            record = datasets.split_record(db, dataset_id)
        except sqlite3.OperationalError:
            record = None
        finally:
            db.db.close()
    return record is not None and _sha256(split_capture(record)).hexdigest() == capture_sha256


def _source_approval(state, record):
    from . import source_approvals
    return source_approvals.approval_for(state, record["capture_sha256"], record["locator"])[0]


def _sourced_grade(problems):
    reasons = {item["reason"] for item in problems}
    if reasons & {"capture_missing", "capture_changed"}:
        return "invalid"
    if "capture_not_split_rule" in reasons:
        return "invalid"
    return "unapproved" if reasons else "excerpt_matched"


def _integrity(state, record):
    """script_changed / input_changed findings for a computed claim, live from disk and journal."""
    claim_id = record["claim_id"]
    found = []
    script = Path(record["script_path"])
    try:
        intact = script.is_file() and _sha_file(script) == record["script_sha256"]
    except OSError:
        intact = False
    if not intact:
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


def _disagreement(state, record):
    from . import recompute
    if recompute.status(state, record["claim_id"])["state"] == "disagreed":
        return [finding("recompute_disagreed", record["claim_id"], "The blind recompute disagreed.")]
    return []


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
    """Rerun a computed claim's pinned script on its pinned inputs.

    If ``check_claim`` reports script_changed or input_changed, the script is not run and
    those findings are returned. Otherwise the script runs; a different value gives
    value_changed and a failure gives script_failed. Every rerun that ran is appended with
    an ``identical`` flag; the grade follows the latest rerun of the unchanged script on
    unchanged inputs: an identical one (same ``kit.store.encode`` of the value) makes the
    claim "regenerated", a later non-identical one takes that away again (and
    ``check_claim`` reports it) until an identical rerun is recorded.

    Returns ``{"claim_id": str, "identical": bool, "findings": [finding, ...],
    "grade": str}`` (the grade after this call). Raises ``Refused("unknown_claim")``,
    ``Refused("not_computed")`` or ``Refused("source_changed")`` (same rule and limit as
    ``record_computed``; nothing is run or recorded).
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
    entry = {"claim_id": claim_id, "identical": identical, "at": now(),
             "script_sha256": ran_sha,
             "inputs": {name: pinned["sha256"] for name, pinned in record["inputs"].items()},
             "value": value if identical else None,
             "reasons": sorted({item["reason"] for item in findings})}
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("INSERT INTO claim_regenerations(claim_id, record) VALUES (?, ?)",
                          (claim_id, encode(entry)))
    finally:
        db.db.close()
    return {"claim_id": claim_id, "identical": identical, "findings": findings, "grade": grade(state, claim_id)}


def grade(state, claim_id):
    """Return the claim's current grade (see the module docstring).

    Computed grades are evaluated live: a claim that was regenerated and confirmed drops
    to "invalid" as soon as its script or input bytes change. Raises
    ``Refused("unknown_claim")``.
    """
    return _grade(state, claim(state, claim_id))


def _grade(state, record):
    if record["kind"] == "judgment":
        return "judgment"
    if record["kind"] == "sourced":
        return _sourced_grade(check_claim(state, record["claim_id"]))
    if _integrity(state, record):
        return "invalid"
    from . import recompute
    agreement = recompute.status(state, record["claim_id"])["state"]
    # A non-identical latest rerun leaves _regenerated False, so the grade falls to "recorded".
    if agreement == "disagreed":
        return "disputed"
    if _pinned_constant_findings(record):
        return "recorded"  # recorded before the script-constant rule and breaking it: never proven
    if not _regenerated(state, record):
        return "recorded"
    return "confirmed" if agreement == "agreed" else "regenerated"


def check_document(state, source, *, require="confirmed"):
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
        record = cache[claim_id]
        problems = check_claim(state, claim_id)
        for item in problems:
            findings.append({**item, "line": number})
        if record["kind"] == "computed":
            reasons = {item["reason"] for item in problems}
            if reasons & {"script_changed", "input_changed"}:
                current = "invalid"
            elif "recompute_disagreed" in reasons:
                current = "disputed"
            elif problems:
                current = "recorded"  # the latest rerun was not identical
            else:
                current = _grade(state, record)
                if (current not in ("invalid", "disputed")
                        and MINIMUM_GRADES.index(current) < MINIMUM_GRADES.index(require)):
                    findings.append(finding("grade_below_minimum", claim_id,
                                            f"Grade {current!r} is below the required {require!r}.", number))
        elif record["kind"] == "sourced":
            current = _sourced_grade(problems)
        else:
            current = "judgment"
        used.append({"claim_id": claim_id, "kind": record["kind"], "grade": current, "record": record})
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


BUNDLED_NOTE = "bundled example data that no person approved"


def _receipt_line(item, state=None):
    """One receipt line. Every author field goes through ``_shown``; fixed facts (the grade,
    hashes, the tolerance, bundled example data) come before free text where they can."""
    record, claim_id = item["record"], item["claim_id"]
    head = f"- [{claim_id}] {item['kind']}, grade {item['grade']}"
    if item["kind"] == "computed":
        unit = f" {_shown(record['unit'])}" if record.get("unit") else ""
        inputs = "; ".join(f"{_shown(name)} = {_shown(pinned['dataset_id'])} {pinned['role']} partition "
                           f"{pinned['partition_id']} (sha256 {pinned['sha256']})"
                           + (f", {BUNDLED_NOTE}" if pinned["dataset_id"] in datasets.EXAMPLES else "")
                           for name, pinned in record["inputs"].items())
        tolerance = (f" Blind recompute tolerance {record['tolerance']} (agreement means within this)."
                     if record.get("tolerance") else "")
        bundled = (" Calculated from bundled example data that no person approved."
                   if any(pinned["dataset_id"] in datasets.EXAMPLES for pinned in record["inputs"].values()) else "")
        value = _shown(_format_value(record))
        if state is not None:
            from . import recompute
            if recompute.identical_form(state, claim_id) is not None:
                bundled += (" The second calculation has the same form as the first, as is usual for a one-line "
                            "formula: it shows the arithmetic was done again, not that it was written separately.")
        return (f"{head}:{bundled}{tolerance} Value {value}{unit}. Script sha256 {record['script_sha256']}."
                f" {_shown(record['definition'])} Inputs: {inputs}.")
    if item["kind"] == "sourced":
        if _SPLIT_LOCATOR.fullmatch(record["locator"]):
            origin = "the rule Jarvis recorded for dividing the data, not a document anyone approved"
        else:
            approved = _source_approval(state, record) if state is not None else None
            origin = (f"source approved by {_shown(approved['reviewer'])}" if approved
                      else "source not approved")
        return (f"{head}: {origin}; capture sha256 {record['capture_sha256']}; locator {_shown(record['locator'])};"
                f" excerpt \"{_shown(record['excerpt'])}\".")
    depends = ", ".join(record["depends_on"]) or "none"
    return f"{head}: Depends on: {depends}. {_shown(record['rationale'])}"


def build_document(state, source, *, require="confirmed"):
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
    receipt_lines = [_receipt_line(item, state) for item in analysis["used"]]
    output = ("\n".join(body).rstrip("\n") + "\n\n## Receipts\n\n" + plain_words.LEGEND + "\n\n"
              + "\n".join(receipt_lines) + "\n")
    return {"output": output,
            "claims": [{"claim_id": item["claim_id"], "kind": item["kind"], "grade": item["grade"]}
                       for item in analysis["used"]],
            "source_sha256": _sha256(source.encode("utf-8")).hexdigest(),
            "output_sha256": _sha256(output.encode("utf-8")).hexdigest()}

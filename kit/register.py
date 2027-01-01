"""Add a dataset to the registry without showing a row of it.

``register(path, meta, state=...)`` reads one CSV in the folder JARVIS_IMPORT_DIR, runs fixed checks and adds one entry to the file
named by JARVIS_DATASETS_FILE. If anything is wrong it adds nothing and raises ``Refused``: its text lists every problem with what
to do, and ``problems`` has them as findings. A refusal says how many rows are wrong, the numbers of the first ones and their
column, so that somebody can find them. It quotes no value, and no column name as long as the first line may be a row itself.

``meta``: dataset_id, source, version, asset_class, date_column (the split column), by (the person) and request (the idea, brief or
message that asked for the data), all required. Optional: kind, evidence, collection, data_class as in the registry; replaces, the ID
of the entry whose revised file this is; custody: true for a training file that a custodian handed out (kit/custody.py).

Nobody can prove that a file was chosen before anybody looked at it. So each registration is written down for good in
``<registry>.log.sqlite3``: when, by whom, from which request, the hash of the file, and that its rows were not shown.
The same data under another name is refused with the earlier name, so that no second name gives a second holdout. There is one exception: named as
``replaces``, a file whose holdout nobody opened can be registered again, to give it a later cutoff or to leave it whole for a confirmation. kit/datasets.py
decides then whether that is still possible.
"""
from array import array
from contextlib import closing, contextmanager
import csv
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat

from . import authority, custody, datasets, exposure, gate, identity, scope
from .store import Journal, encode, loads, now

IMPORT_ENV, REGISTRY_ENV = "JARVIS_IMPORT_DIR", "JARVIS_DATASETS_FILE"
REQUIRED = ("dataset_id", "source", "version", "asset_class", "date_column", "by", "request")
OPTIONAL = ("kind", "evidence", "collection", "data_class", "replaces", "custody")
LENGTHS = {"dataset_id": 128, "by": 100}
# Columns of the usual names that hold a date or a time. A method may name others, and checks them itself.
DATED = {*exposure.AVAILABLE, *(name for pair in custody.WINDOWS for name in pair), "decision_at", "decision_time", "decision_date"}
# Names, not measurements. A company can have the ticker NAN or INF.
NAMED = {*exposure.WHO, *exposure.SOURCE, "event_id", "event_type", "cohort", "source_ledger_id", "source_entry_id"}
_NOT_FINITE = re.compile(r"[+-]?(?:nan|inf|infinity)", re.I)
_NOTHING = re.compile(r"n/?a|null|none", re.I)
_BROKEN = re.compile(r"#(?:n/?a|div/0!|value!|ref!|num!|name\?|null!|spill!|calc!)", re.I)
# A note may begin with @ or a sign, such as "-5% (estimate)". A formula then calls a function, another sheet or another program.
_FORMULA = re.compile(r"=.|@\w+\(|[+-]\S.*(?:\w\(|!\$?[A-Za-z]|\|')", re.DOTALL)


class Refused(ValueError):
    """Nothing was added. ``problems`` lists every reason."""

    def __init__(self, problems, opening="Nothing was registered."):
        self.problems = problems
        super().__init__(" ".join([opening, *(f"({number}) {item['statement']} {item['fix']}" for number, item in enumerate(problems, 1))]))


def problem(code, statement, fix, **evidence):
    return {"code": code, "severity": "blocker", "statement": statement, "fix": fix, "evidence": evidence}


SHOWN = 5  # Row numbers and columns that a refusal names.


def _rows(count):
    return "1 row" if count == 1 else f"{count} rows"


def _where(numbers, column=None):
    """Which rows are meant: the numbers of the first ones, and the column if there is one."""
    first, more = ", ".join(map(str, numbers[:SHOWN])), len(numbers) - SHOWN
    place = f"Row{'' if len(numbers) == 1 else 's'} {first}{f' and {more} more' if more > 0 else ''}"
    return f" {place}{f', column {column}' if column else ''}. Row 1 is the first one below the column names."


# ---------------------------------------------------------------- the table

def _number(text):
    """The finite number in a cell, or None."""
    try:
        value = float(text)
        return value if math.isfinite(value) else None
    except ValueError:
        return None


def _dated(text):
    try:
        datasets._moment(text)
        return True
    except ValueError:
        return False


def _decoded(content):
    """(text, None) or (None, problem)."""
    save = "Save the file as CSV in UTF-8 with commas."
    if not content.strip():
        return None, problem("file_empty", "The file is empty.", "Export the data again.")
    if content.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\0" in content:
        return None, problem("encoding", "The file is not UTF-8 text. It looks like UTF-16 or a spreadsheet.", save)
    try:
        return content.decode("utf-8-sig"), None
    except UnicodeDecodeError:
        return None, problem("encoding", "The file has bytes that are not UTF-8.", save)


def _header(names):
    found = []
    plain = [exposure._name(name) for name in names]
    if len(names) == 1 and re.search(r"[;\t|]", names[0]):
        return [problem("header", "The first line has no commas, so the columns are separated by another sign.", "Save the file with commas between the columns.")]
    if not names or not all(plain) or any(not name.isprintable() for name in names):
        found.append(problem("header", "A column has no name, or a name with a hidden character.", "Give every column a plain name in the first line."))
    if len(set(plain)) != len(plain):
        found.append(problem("header_duplicate", "Two columns have the same name, apart from case and spaces.", "Give every column its own name.", duplicates=len(plain) - len(set(plain))))
    if any(_number(name) is not None or _dated(name.strip()) for name in names):
        found.append(problem("header_missing", "The first line holds a number or a date, so it seems to be a row and not the names of the columns.", "Add a first line with column names."))
    if any(_FORMULA.match(name.strip()) for name in names):
        found.append(problem("formula", "A column name is a formula.", "Save the results as plain text and numbers.", cells=1))
    return found


def _parsed(content):
    """(columns, rows, problems). Rows are None when the file is no table."""
    text, wrong = _decoded(content)
    if wrong:
        return [], None, [wrong]
    uneven, number = [], 0
    try:
        # Strict, because an unclosed quotation mark would otherwise swallow the rest of the file without a word.
        reader = csv.reader(io.StringIO(text, newline=""), strict=True)
        names = next(reader, [])
        found = _header(names)
        for cells in reader:
            number += bool(cells)
            if cells and len(cells) != len(names):
                uneven.append(number)
    except csv.Error:
        return [], None, [problem("csv", "The file is no readable CSV. A quotation mark may be open, or a cell is very long.", "Export the data again as plain CSV.")]
    if uneven:
        found.append(problem("columns", (f"{len(uneven)} rows have more or fewer cells than the first line." if len(uneven) > 1 else "1 row has more or fewer cells than the first line.") + _where(uneven),
                             "Correct the rows. A comma inside a cell needs quotation marks around the cell.", rows=len(uneven)))
    if found:
        return names, None, found
    columns, rows = datasets.read_csv(content, "the file")
    return (columns, rows, []) if rows else (columns, None, [problem("file_empty", "The file has column names and no rows.", "Export the data again.")])


def _number_problems(columns, rows):
    """Cells that stand where a number belongs and are none. A blank cell is missing and says so, so the method decides about it."""
    lost, formulas = {}, {}
    for name in columns:
        cells = [(number, text) for number, text in enumerate((row[name].strip() for row in rows), 1) if text]
        formula = [number for number, text in cells if _number(text) is None and _FORMULA.match(text)]
        broken = [number for number, text in cells if _BROKEN.fullmatch(text)]
        endless = [number for number, text in cells if _NOT_FINITE.fullmatch(text) or _infinite(text)]
        nothing = endless + [number for number, text in cells if _NOTHING.fullmatch(text)]
        numbers = sum(1 for _, text in cells if _number(text) is not None)
        # A word such as "none" is a value in a column of words. It is a lost number only where the others are numbers.
        measured = exposure._name(name) not in NAMED and (2 * numbers >= len(cells) - len(nothing) - len(broken) > 0 or len(endless) == len(cells) > 0)
        for kept, wrong in ((lost, broken + (nothing if measured else [])), (formulas, formula)):
            if wrong:
                kept[name] = sorted(wrong)

    def said(kept, one, more):
        count, name = sum(map(len, kept.values())), next(iter(kept))
        return (one if count == 1 else f"{count} {more}") + _where(kept[name], name) + (f" The same holds in column {', '.join(list(kept)[1:SHOWN + 1])}." if len(kept) > 1 else ""), count
    found = []
    if lost:
        text, count = said(lost, "1 cell is infinite, not a number or an error of a spreadsheet.", "cells are infinite, not a number or an error of a spreadsheet.")
        found.append(problem("not_finite", text, "Find out why the number is missing. Correct it, leave the cell empty, or leave the row out and say so in the "
                             "source.", cells=count))
    if formulas:
        text, count = said(formulas, "1 cell holds a formula.", "cells hold a formula.")
        found.append(problem("formula", text, "Save the results as plain text and numbers.", cells=count))
    return found


def _infinite(text):
    """A number too large for a calculation, such as 1e999."""
    try:
        return math.isinf(float(text))
    except ValueError:
        return False


def faults(columns, rows, date_column, kind="observations"):
    """Everything wrong with a readable table: dates, observations and numbers."""
    found = []
    if date_column not in columns:
        found.append(problem("date_column", "The date column that you named is not in the file.", "Name the column with the last day of each observation, exactly as in the first line."))
    else:
        bad = []
        for number, row in enumerate(rows, 1):
            try:
                datasets.session_date(row[date_column])
            except ValueError:
                bad.append(number)
        if bad:
            found.append(problem("date_invalid", f"{_rows(len(bad))} without a valid date in the date column." + _where(bad, date_column), "Write every date as YYYY-MM-DD, without a time.", rows=len(bad)))
    if kind == "observations":
        times = [name for name in columns if exposure._name(name) in DATED and name != date_column]
        bad = [(number, name) for number, row in enumerate(rows, 1) if (name := next((name for name in times if not _dated(row[name].strip())), None))]
        if bad:
            found.append(problem("time_invalid", f"{_rows(len(bad))} without a valid decision, availability, entry, exit or outcome time." + _where([number for number, _ in bad], bad[0][1]),
                                 "Write YYYY-MM-DD, or a full time with its UTC offset such as 2031-01-31T14:30:00Z.", rows=len(bad)))
        # The rule by which a used holdout is recognised. Two rows that it takes for one observation would count twice.
        known, repeated, unnamed = set(), [], []
        for number, row in enumerate(rows, 1):
            stored, same, _, identified = exposure.event_keys(row, date_column)
            repeated += [number] * (not known.isdisjoint(same))
            unnamed += [number] * (not identified)
            known.update(stored)
        if repeated:
            found.append(problem("duplicate_observation", (f"{len(repeated)} rows state an observation that an earlier row states already." if len(repeated) > 1 else
                                 "1 row states an observation that an earlier row states already.") + _where(repeated),
                                 "Keep one row per observation. If they are different, add a column that says so: another event_type, source_event_id or holding period.", rows=len(repeated)))
        if unnamed:
            found.append(problem("not_identified", (f"{len(unnamed)} rows do not say which observation they are, so a used holdout could not be recognised." if len(unnamed) > 1 else
                                 "1 row does not say which observation it is, so a used holdout could not be recognised.") + _where(unnamed),
                                 "Add an instrument or issuer, and either a source_event_id, or an event_type with an available_at that states its time zone, or entry_date and exit_date.",
                                 rows=len(unnamed)))
    else:
        known, repeated = set(), []
        for number, row in enumerate(rows, 1):
            repeated += [number] * ((stored := exposure._row(row)) in known)
            known.add(stored)
        if repeated:
            found.append(problem("duplicate_observation", (f"{len(repeated)} rows repeat an earlier row in every column." if len(repeated) > 1 else "1 row repeats an earlier row in every column.") + _where(repeated),
                                 "Keep each entry once. If two entries are really equal, tell them apart by an ID.", rows=len(repeated)))
    return found + _number_problems(columns, rows)


def table(content, date_column):
    """(columns, rows) of an observation file without a fault. Raises Refused with every problem."""
    columns, rows, found = _parsed(content)
    found += faults(columns, rows, date_column) if rows is not None else []
    if found:
        raise Refused(found, "The file cannot be used.")
    return columns, rows


# ---------------------------------------------------------------- what the caller says about it

def _stated(meta):
    """Problems of the description. It is the caller's own text, so it may be named."""
    found = []

    def wrong(name, fix):
        found.append(problem("meta_" + name, f"{name} is missing or cannot be used.", fix, field=name))

    if not isinstance(meta, dict):
        return [problem("meta", "The description of the dataset is missing.", f"Give {', '.join(REQUIRED)}.")]
    if extra := sorted(str(name) for name in set(meta) - {*REQUIRED, *OPTIONAL}):
        found.append(problem("meta", f"The description has fields that nobody reads: {', '.join(extra)}.", f"Use only {', '.join((*REQUIRED, *OPTIONAL))}."))
    for name in REQUIRED:
        text, most = meta.get(name), LENGTHS.get(name, 500)
        if not isinstance(text, str) or not text.strip() or len(text) > most or name != "date_column" and not text.isprintable():
            wrong(name, f"State it in one line of at most {most} characters.")
    if isinstance(name := meta.get("dataset_id"), str) and name.strip() and (name.startswith("synthetic-") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name)):
        wrong("dataset_id", "Use letters, digits, dots, hyphens and underscores. Names that begin with synthetic- are reserved.")
    if isinstance(meta.get("asset_class"), str) and meta["asset_class"] not in scope.ASSET_CLASSES:
        wrong("asset_class", f"Say what trades in it: {', '.join(scope.ASSET_CLASSES)}.")
    for name, allowed in (("kind", datasets.KINDS), ("evidence", ("synthetic", "operator_registered"))):
        if name in meta and meta[name] not in list(allowed):
            wrong(name, f"Use one of {', '.join(allowed)}.")
    for name, prefix in (("collection", "collection:"), ("data_class", "")):
        if name in meta and not (isinstance(meta[name], str) and re.fullmatch(authority.RESOURCE if prefix else authority.NAME, prefix + meta[name])):
            wrong(name, "Use a plain name of letters, digits, dots, hyphens and underscores.")
        elif name not in meta and gate.configured():
            wrong(name, "An access policy is configured, so nobody could use a dataset without it.")
    if "replaces" in meta and not isinstance(meta["replaces"], str):
        wrong("replaces", "Name the dataset ID of the earlier version.")
    if "custody" in meta and not isinstance(meta["custody"], bool):
        wrong("custody", "Say true for a training file from a custodian, or leave it out.")
    return found


def folder():
    """The one folder that the host set for files of the person."""
    named = os.environ.get(IMPORT_ENV, "").strip()
    if not named:
        raise custody.CustodyError(f"No import folder is set. Set {IMPORT_ENV} to the full path of one folder for data files, then start Jarvis again.")
    return custody.folder(named, "import folder").resolve()


def _file(path):
    """(real path, bytes) of a file inside the import folder. CustodyError says what is wrong with the place."""
    home = folder()
    if not isinstance(path, (str, os.PathLike)) or "\0" in os.fspath(path):
        raise custody.CustodyError("Give the path of the data file.")
    path = Path(path)
    real = custody.place(path if path.is_absolute() else home / path, "data file").resolve()
    if not real.is_relative_to(home) or real == home:
        raise custody.CustodyError("The data file is outside the import folder. Copy it into the folder first.")
    return real, custody.take(real, "data file")


# ---------------------------------------------------------------- the registry and its log

_TABLE = "CREATE TABLE registrations (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, event TEXT NOT NULL, dataset_id TEXT NOT NULL, record TEXT NOT NULL)"
_TRIGGER = "CREATE TRIGGER registrations_{0} BEFORE {1} ON registrations BEGIN SELECT RAISE(ABORT, 'The registration log is append-only.'); END"


def _log(manifest):
    return manifest.with_name(manifest.name + ".log.sqlite3")


@contextmanager
def _held(manifest):
    """The log, while no other process registers anything, so that two registrations never read the same list."""
    refusal = "The registration log beside the dataset registry cannot be written, or another program holds it. Try again, or correct its permissions."
    try:
        with (custody.locked(manifest.with_name(manifest.name + ".lock.sqlite3"), refusal),
              closing(sqlite3.connect(_log(manifest), timeout=30, isolation_level=None)) as log):
            log.execute("PRAGMA synchronous=FULL")
            log.execute("BEGIN IMMEDIATE")
            if not log.execute("SELECT 1 FROM sqlite_master WHERE name='registrations'").fetchone():
                log.execute(_TABLE)
                for change in ("UPDATE", "DELETE"):
                    log.execute(_TRIGGER.format(change.lower(), change))
            log.execute("COMMIT")
            yield log
    except sqlite3.Error:
        raise custody.CustodyError(refusal) from None


def _note(log, event, identifier, record):
    log.execute("INSERT INTO registrations(at,event,dataset_id,record) VALUES (?,?,?,?)", (record["registered"], event, identifier, encode(record)))


def recorded(identifier):
    """When, by whom and from which request a dataset was registered, or None: an entry that a person wrote by hand has no record."""
    manifest = Path(os.environ.get(REGISTRY_ENV, "").strip() or "-")
    if not manifest.is_absolute() or not _log(manifest).is_file():
        return None
    entry = datasets.registry(datasets.ROOT).get(identifier) or {}
    try:
        with closing(sqlite3.connect(_log(manifest).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as log:
            for (text,) in log.execute("SELECT record FROM registrations WHERE dataset_id=? AND event='registered' ORDER BY seq DESC", (identifier,)):
                record = loads(text)
                if record["sha256"] == entry.get("sha256") and record["version"] == entry.get("version"):
                    return record
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        raise custody.CustodyError("The registration log cannot be read, so nobody can say when this dataset was registered. Restore it from a backup.") from None
    return None


def _manifest():
    """(path, bytes or None, entries as written). The list is refused as a whole when any part of it is unclear, because it is written again."""
    named = os.environ.get(REGISTRY_ENV, "").strip()
    if not named or not Path(named).is_absolute():
        raise custody.CustodyError(f"No dataset registry is set. Set {REGISTRY_ENV} to the full path of a JSON file, then start Jarvis again.")
    path = Path(named)
    custody.folder(path.parent.resolve(), "folder of the dataset registry")
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return path, None, {}
    except OSError as wrong:
        raise custody.CustodyError(f"The dataset registry cannot be opened ({type(wrong).__name__}).") from None
    if not stat.S_ISREG(found.st_mode):
        raise custody.CustodyError(f"The dataset registry is a link or no ordinary file. Set {REGISTRY_ENV} to the file itself.")
    content = custody.take(path.parent.resolve() / path.name, "dataset registry")
    try:
        entries = authority._strict_json(content.removeprefix(b"\xef\xbb\xbf"))
        if not isinstance(entries, dict):
            raise ValueError
    except ValueError:
        raise custody.CustodyError("The dataset registry is no JSON list of datasets in UTF-8, or it names something twice. It was left as it is. Correct it first.") from None
    return path, content, entries


# ---------------------------------------------------------------- whether Jarvis has this data already

def _known(state):
    """{dataset ID: (lineage, digests)} of every split in this journal, also of data that is no longer registered."""
    if not (Path(state) / "journal.sqlite3").is_file():
        return {}
    db, found = Journal.reader(state), {}
    try:
        if exposure._has_lineage(db):
            for name, text, keys in db.db.execute("SELECT dataset_id, record, keys FROM dataset_lineage ORDER BY rowid").fetchall():
                try:
                    found[name] = loads(text), set(array("Q", keys))
                except (ValueError, TypeError):
                    continue
    finally:
        db.db.close()
    return found


def _given_out(entry, receipt):
    try:
        return custody._released(entry, receipt) is not None
    except custody.CustodyError:
        return False


def _related(rows, date_column, digests, catalog, state, receipt):
    """(ID with the same bytes, IDs with the same table, IDs that share observations, IDs that could not be compared, problems of custody, ID that the custodian replaced,
    IDs whose rows have the same few numbers on the same days under other names)."""
    own, keys, known = exposure._lineage(rows), exposure._short(rows, date_column, 1), _known(state)
    equal, tables, shared, unclear, open_to_all, alike, kept = None, [], [], [], [], [], {}
    for name, entry in catalog.items():
        try:
            kept[name] = custody.of(entry)
        except custody.CustodyError:
            unclear.append(name)
    replaced, versions = {one["replaces"] for one in kept.values() if one}, {one["custody_id"]: one["replaces"] for one in kept.values() if one}
    # The versions before this file, by the custodian, who compared the whole files. If only later rows were revised, the training rows are the same.
    before, step, revised = set(), receipt and receipt["replaces"], None
    while step in versions and step not in before:
        before.add(step)
        step = versions[step]
    for name in dict.fromkeys((*catalog, *known)):
        entry, held = catalog.get(name), kept.get(name)
        given = {entry["sha256"], *((held["source_sha256"], held["holdout"]["file_sha256"]) if held else ())} if entry else set()
        if held and held["custody_id"] in before:
            revised = name if held["custody_id"] == receipt["replaces"] else revised
            shared.append(name)
            continue
        if digests & given:
            equal = equal or name
            continue
        try:
            other = datasets._snapshot(catalog, name)[1]
            lineage, theirs = exposure._lineage(other), None
        except (OSError, ValueError, KeyError, IndexError, csv.Error):
            if name not in known:
                unclear += [name] if name not in unclear else []
                continue
            lineage, theirs = known[name]
        try:
            same, count = exposure._same_table(own, lineage), lineage["rows"]
        except (KeyError, TypeError, AttributeError):
            unclear += [name] if name not in unclear else []
            continue
        if theirs is None:
            # The split column of the other file is unknown before its split. Where it has the same name it is the same.
            theirs = exposure._short(other, date_column, 0)
        if same:
            tables.append((name, own == lineage or set(own["columns"].values()) == set(lineage["columns"].values())))
        elif keys & theirs:
            shared.append(name)
            if held:
                # A replaced division is left to the one that replaced it.
                if held["custody_id"] not in replaced and not _given_out(entry, held) and any(row[date_column] > held["rule"]["training_through"] for row in rows):
                    open_to_all.append((name, f"The file has observations of {name} and also later rows. The later rows of {name} are with a custodian, and this file could show them.",
                                        "Let the custodian divide this file, or leave out every row after the training_through date there."))
            elif receipt and count == _count(receipt) and all(theirs & exposure._short([row], date_column, 1) for row in rows):
                open_to_all.append((name, f"The whole data is already registered as {name}, where this account can read it, so its later rows are no secret any more.",
                                    f"Use {name}. A custodian must have the file before Jarvis does."))
        elif exposure.few_agree(rows, date_column, theirs):
            alike.append(name)
    return equal, tables, shared, unclear, open_to_all, revised, alike


def _count(receipt):
    """The rows of the file that the custodian divided."""
    return receipt["training"]["row_count"] + receipt["holdout"]["row_count"] + len((receipt["intervals"] or {"purged": ()})["purged"])


def _sameness(meta, related, catalog, receipt):
    """Refuse the same data under a second name, and a replacement that is none."""
    equal, tables, shared, unclear, open_to_all, revised, _ = related
    earlier, found = meta.get("replaces"), []
    again = [name for name, whole in tables if whole or earlier not in dict(tables)]
    renewed = earlier is not None and earlier in (equal, *again) and not receipt and "custody" not in catalog.get(earlier, {})
    if (equal or again) and not renewed:
        name = equal or again[0]
        fix = (f"Use {name}. " + ("If it" if equal or dict(tables).get(name) else "If this is a revised file of it, or if it") + " needs a later cutoff or has to stay whole for a "
               "confirmation, and nobody opened its holdout, name that one as replaces and give a new version.")
        return [problem("same_data", gate.about_other(name, f"This data is already registered as {name}, also if its rows or columns are in another order or have other names."), gate.about_other(name, fix),
                        dataset_id=gate.about_other(name, name))]
    # An earlier version with a custodian has its own rule below.
    found += [problem("held_back", gate.about_other(name, statement), gate.about_other(name, fix), dataset_id=gate.about_other(name, name))
              for name, statement, fix in open_to_all if receipt or name != earlier]
    if revised and earlier is None:
        found.append(problem("replaces", gate.about_other(revised, f"The custodian divided this file as a revision of {revised}."), gate.about_other(revised, f"Name {revised} as replaces and give a new version.")))
    if earlier is None or found:
        return found
    if earlier not in catalog or gate.about_other(earlier, earlier) != earlier:
        return [problem("replaces", "The dataset named as replaces is not registered.", "Name the dataset ID of the earlier version.")]
    before = catalog[earlier]
    if before["version"] == meta["version"]:
        found.append(problem("replaces", "The replacement has the same version as the earlier file.", "Give the version of the revised file, such as the date of the revision."))
    if before["kind"] != meta.get("kind", "observations"):
        found.append(problem("replaces", "The replacement is another kind of file than the earlier one.", "Leave replaces out."))
    if earlier in unclear:
        found.append(problem("replaces", f"The file of {earlier} is missing or changed, so nobody can tell whether this is a revision of it.",
                             "Put the earlier file back. A revised file gets its own name and never overwrites the earlier one."))
    elif not renewed and earlier not in shared and earlier not in dict(tables):
        found.append(problem("replaces", f"The file shares no observation with {earlier}, so it is no revision of it.", "Leave replaces out."))
    if before.get("custody"):
        try:
            held = custody.of(before)
        except custody.CustodyError:
            held = None
        if receipt and earlier != revised:
            found.append(problem("replaces", f"The custodian did not divide this file as a revision of {earlier}.", "Let the custodian repeat the division with --replaces."))
        elif not receipt and not (held and _given_out(before, held)):  # After the release everybody has seen the rows, and the custodian takes no revision.
            found.append(problem("replaces", f"The holdout of {earlier} is with a custodian, and a revised file without custody would show it.", "Let the custodian divide the revised file."))
    return found


# ---------------------------------------------------------------- registering

def register(path, meta, *, state):
    """Add one dataset, or raise Refused with every problem and add nothing. No row is shown, stored or sent anywhere."""
    gate.entered()
    gate.require_policy(state, "registering a dataset")
    problems, rows, receipt = _stated(meta), None, None
    stated = meta if isinstance(meta, dict) else {}
    kind = stated.get("kind", "observations")
    try:
        real, content = _file(path)
        _, rows, found = _parsed(content)
        problems += found
        if rows is not None:
            if isinstance(stated.get("date_column"), str) and stated["date_column"].strip():
                problems += faults(list(rows[0]), rows, stated["date_column"], kind)
            else:
                problems += _number_problems(list(rows[0]), rows)
    except custody.CustodyError as wrong:
        problems.append(problem("file", str(wrong), "Then register again."))
    if problems:
        raise Refused(problems)
    fingerprint = sha256(content).hexdigest()
    entry = {"kind": kind, "path": str(real), "source": meta["source"].strip(), "version": meta["version"].strip(), "sha256": fingerprint,
             **{name: meta[name] for name in ("evidence", "asset_class", "collection", "data_class") if name in meta}}
    if meta.get("custody"):
        entry, receipt = _with_custody(entry, meta)
    elif os.path.lexists(f"{real}.custody.json"):
        raise Refused([problem("custody", "A custody receipt lies beside this file, and the description does not say so.", "Add custody: true. Otherwise nobody could see that the later rows are kept apart.")])
    try:
        manifest = _manifest()[0]
        with _held(manifest) as log:
            return _add(log, meta, entry, rows, receipt, state)
    except custody.CustodyError as wrong:
        raise Refused([problem("registry", str(wrong), "Then register again.")]) from None


def _with_custody(entry, meta):
    try:
        if "custody" not in getattr(datasets, "OPTIONAL", ()):
            # An entry that this version cannot read would close the whole list.
            raise custody.CustodyError("This version of Jarvis cannot read a registry entry with custody.")
        if entry["kind"] != "observations":
            raise custody.CustodyError("Only observations can be kept by a custodian.")
        receipt = custody.take(f"{entry['path']}.custody.json", "custody receipt", custody.MAX_RECORD)
        entry = {**entry, "custody": sha256(receipt).hexdigest()}
        receipt = custody.of(entry)
        if receipt["rule"]["date_column"] != meta["date_column"]:
            raise custody.CustodyError(f"The custodian divided the file by {receipt['rule']['date_column']}. Name that as date_column.")
        return entry, receipt
    except custody.CustodyError as wrong:
        raise Refused([problem("custody", str(wrong), "Then register again.")]) from None


def _add(log, meta, entry, rows, receipt, state):
    # Read again under the lock: another registration may have ended a moment ago.
    path, before, entries = _manifest()
    try:
        catalog = datasets.registry(datasets.ROOT, bundled_only=before is None)
    except (OSError, ValueError, TypeError, AttributeError) as wrong:
        raise custody.CustodyError(f"The dataset registry cannot be used as it is, so nothing was added to it. {wrong if isinstance(wrong, ValueError) else ''}".rstrip()) from None
    identifier = meta["dataset_id"]
    if taken := next((name for name in catalog if name.casefold() == identifier.casefold()), None):
        raise Refused([problem("dataset_id_taken", "That dataset ID is already used, apart from upper and lower case.", "An entry is never changed. Choose a new ID, for example with the version in it.",
                               same_file=catalog[taken]["sha256"] == entry["sha256"] and gate.about_other(taken, taken) == taken)])
    digests = {entry["sha256"], *((receipt["source_sha256"],) if receipt else ())}
    related = _related(rows, meta["date_column"], digests, catalog, state, receipt)
    if problems := _sameness(meta, related, catalog, receipt):
        raise Refused(problems)
    who = gate.identity()
    record = {"registered": now(), "dataset_id": identifier, **{name: entry[name] for name in ("sha256", "kind", "source", "version")}, "row_count": len(rows),
              "date_column": meta["date_column"], "by": gate.person(meta["by"]).strip(), "identity": "host_supplied" if who else authority.LOCAL, **({"host_identity": who} if who else {}),
              "client": identity.origin(), "request": meta["request"].strip(), "replaces": meta.get("replaces"), "custody": entry.get("custody"), "rows_shown": False,
              "shares_observations_with": _named(related[2]), "may_share_observations_with": _named(related[6]), "not_compared": _named(related[3])}
    content = (json.dumps({**entries, identifier: entry}, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    # The record comes first. If the list then stays as it was, a second record says so and the command can be repeated.
    _note(log, "registered", identifier, record)
    try:
        if _manifest()[1] != before:
            raise custody.CustodyError("Somebody changed the dataset registry at the same moment, so nothing was added. Register again.")
        # Whoever could not read the list before must not be able to now. On Windows the folder decides that.
        custody.replace(path, content, 0o644 if before is None else stat.S_IMODE(os.stat(path).st_mode))
    except (OSError, custody.CustodyError) as wrong:
        _note(log, "not_added", identifier, record)
        raise wrong if isinstance(wrong, custody.CustodyError) else custody.CustodyError(
            f"The dataset registry cannot be written ({type(wrong).__name__}), so nothing was added. Correct its permissions.") from None
    return {"registered": True, "dataset_id": identifier, "sha256": entry["sha256"], "row_count": len(rows), "record": record, "notes": [*_notes(record), *_size(rows)],
            "custody": custody.status({**entry, "path": Path(entry["path"])}),
            "next_action": _next(meta, receipt)}


LONG_PACKET = 300_000  # Characters. More than this no chat carries well.


def _size(rows):
    """Say before anything is framed that the second calculation and the review get every training row, and how much that is."""
    size = sum(sum(len(value or "") + 3 for value in row.values()) + 8 for row in rows)
    if size > LONG_PACKET:
        yield (f"The independent calculation and the reviewer of a study each get every training row. All {len(rows)} rows are about {size // 1000} thousand characters with every column, which is long for a chat. "
               f"The calculation gets only the columns that the specification names. Give to_file to jarvis_blind_packet or jarvis_review_packet, and the packet is written as one file into the folder {IMPORT_ENV}.")


def _next(meta, receipt):
    """Two ways lead on, and the wrong one costs the data: a file that is divided is no later data for a design any more."""
    split = "Split the dataset before anybody looks at it: jarvis_split_dataset with this dataset ID"
    if receipt:
        return f"{split}, date_column {receipt['rule']['date_column']} and training_through {receipt['rule']['training_through']}."
    if meta.get("kind", "observations") != "observations":
        return f"{split} and date_column {meta['date_column']}."
    return (f"For a new study: {split[0].lower()}{split[1:]} and date_column {meta['date_column']}. If this is later data for a design whose holdout was opened, do not split it: "
            "call jarvis_check_study with the training run and confirmation_dataset_id.")


def _named(names):
    """Other datasets that this request may know of. The rest are told without a name."""
    shown = [name for name in names if gate.about_other(name, name) == name]
    return shown + ["another dataset"] * (len(shown) < len(names))


def _notes(record):
    found = ["No row or value was shown. The file must stay where it is and may not change."]
    if record["shares_observations_with"]:
        found.append(f"It shares observations with {', '.join(record['shares_observations_with'])}. A holdout that was used there does not count as new here.")
    if record["may_share_observations_with"]:
        found.append(f"Its numbers and days are those of {', '.join(record['may_share_observations_with'])}, with other names of the instruments. A holdout that was used there will not count as new here.")
    if record["not_compared"]:
        found.append(f"The files of these datasets are missing or changed, so nobody can tell whether the data is the same: {', '.join(record['not_compared'])}.")
    return found

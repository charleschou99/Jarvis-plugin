"""What has been looked at before: dataset lineage, event identity and the append-only exposure register.

The register is one SQLite file. `looks` has a row for every study and every research job that was given data. `seen` has the digests of the
rows and events in it. It holds digests and three fixed words only: no identifier, instrument, date, time or value.
A later register, such as one for trials, can add its own tables to the same file: this module only touches these two.
A digest hides nothing from someone who holds the file and can guess the event, so treat the file as confidential.

A row is a repeat when it, or the event it states, is on record. It may be one, and is then never called new, when a row
on record has the same instrument or issuer on the same day, whatever its type, source or time, or the same measured
values on the same day or for the same instrument. Equal measurements can be chance, the more so the coarser they are, so those
of one look count only when more rows agree with it than rows with slightly other numbers do (``_beyond``). One or two equal
numbers say even less, so rows with so few are compared as a file (``_alike``). ``RUN`` rows in a row of one instrument with the
same numbers count whatever their days and names. Known limits: rows that are moved in time or renamed and are so coarse that
other data agrees as often pass as new, unless they keep ``RUN`` rows in a row that an earlier look of this version holds. An
event whose instrument was renamed and whose values were also altered, or got another column of numbers, passes as new. So does
one that was moved to another day with altered values. Looks that Jarvis 0.8 recorded hold nothing about rows with one or two numbers.
"""
from array import array
from collections import Counter
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
import json
from math import exp, lgamma, log, log1p
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

from . import scope, validity
from .store import digest, encode, loads

FILE = "exposure.sqlite3"
# Format 1 lacked the digests of measured values. It was never released, and is refused because it would miss repeats.
APPLICATION_ID, FORMAT = 0x4A524558, 2

# Columns that state a stable fact about an event. `event_id` is not one: anyone can renumber a file.
WHO = ("instrument", "instrument_id", "ticker", "symbol", "security", "contract", "isin", "cusip", "figi",
       "issuer", "issuer_id", "company", "cik")
SOURCE = ("source_event_id", "source_event", "source_event_lineage", "event_lineage", "source_lineage", "lineage_id", "lineage")
AVAILABLE = ("available_at", "availability_time", "actual_availability_time", "first_available_at")
WINDOWS = (("window_start", "window_end"), ("entry_date", "exit_date"), ("entry_at", "exit_at"), ("outcome_start", "outcome_end"))
# Fewer equal numbers than this can be chance.
MEASURED = 3
# For rows with fewer numbers: how many have to agree with one look, which share of the file, and how many times what chance gives.
ALIKE, ALIKE_SHARE, ALIKE_TIMES = 3, 0.1, 3
# How unlikely chance has to make so many equal measurements, and how far above the measured chance they have to be.
ALPHA, SLACK = 1e-4, 1.5
# Rows of one instrument that follow each other, how many of them have to differ, and how many rows with other numbers show what chance gives.
# Coarse numbers repeat, so there a run is longer: two runs of other data may be equal with a chance of ``RUN_CHANCE`` at most.
RUN, LONG_RUN, RUN_DIFFERENT, RUN_CHANCE, PROBES, FEW_CONTROLS = 12, 48, 6, 1e-15, 100_000, 1000

JOURNAL_ONLY = " The check covered this journal only, because no shared register outside this records folder is configured. A result can only be marked validated if JARVIS_EXPOSURE_FILE was set before its holdout was opened."
# Said, and no reason to doubt the rest: data that was never seen has such rows too.
EQUAL = " {equal} of its rows hold the same numbers as rows of an earlier look with another date or name. Chance explains as many, and a few copied rows with new dates would look the same."
NOTES = {
    "fresh": "No earlier look at these events is on record.",
    "repeated": "This is a repeat look: these events were already seen in an earlier study. The result is exploratory and "
                "cannot be marked validated.",
    "missing": "The data does not identify its events well enough to tell whether they are new, so the result is "
               "exploratory. To identify an event, give the instrument or issuer, and either a source_event_id, or an "
               "event_type with an available_at that states its time zone, or a holding period.",
    "ambiguous": "An earlier study used an event that may be the same one or a revision of it, and the data does not tell "
                 "them apart, so the result is exploratory.",
    "training_rows": "A training run on this same data used an event that may be the same one as a holdout event, or a revision of "
                     "it, and the data does not tell them apart, so the result is exploratory.",
    "unreadable": "An earlier study in this journal, or an entry of the exposure register, cannot be read, so it is not possible to show that this data is new. "
                  "The result is exploratory.",
    "training": "The holdout is still closed to this study. It is compared with earlier studies when training is frozen.",
    "spent": "The holdout of this data was already used in an earlier study.",
}


class Unavailable(ValueError):
    """The register cannot be used, so nothing can be shown to be new."""
    code = "register_unavailable"


# ---------------------------------------------------------------- identity

def plain(value):
    """Text compared by what it says: not by its case, spacing or Unicode form."""
    return " ".join(unicodedata.normalize("NFKC", str(value)).split()).casefold()


def _name(column):
    return re.sub(r"[\s-]+", "_", plain(column))


def _key(*parts):
    return digest(list(parts))


def _instant(text):
    """One spelling for one moment: a date, or a time in UTC. A time without a zone could be many moments, so it is None."""
    try:
        moment = date.fromisoformat(text) if len(text) == 10 else datetime.fromisoformat(text)
        if text[:10] != moment.isoformat()[:10]:  # Another form, such as 2025-W01-1 or 24:00. Not every version of Python reads it alike.
            return None
        if len(text) == 10:
            return text
        return moment.astimezone(timezone.utc).isoformat() if moment.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _row(row):
    return _key("row", sorted((_name(column), plain(value)) for column, value in row.items()))


def _numbers(named, session):
    """(column, number as text) of every measurement in a row, so that 4 and 4.0 are equal.

    Names, IDs and times are not measurements, even as numbers.
    """
    skip = {*WHO, *SOURCE, *AVAILABLE, "event_id", _name(session or ""), *(name for pair in WINDOWS for name in pair)}
    found = []
    for name, values in named.items():
        for value in values if name not in skip else ():
            try:
                number = Decimal(value)
                if number.is_finite():
                    found.append((name, str(number.normalize() + 0)))  # Adding 0 turns -0 into 0.
            except ArithmeticError:
                continue
    return found


def _measured(named, session):
    """The numbers in a row as sorted text. Column names do not count, since anyone can rename them."""
    return sorted(number for _, number in _numbers(named, session))


def _few(row, session):
    """(day, numbers) of a row whose numbers are too few to compare alone, or None."""
    named, day = {}, str(row.get(session) or "").strip()
    for column, value in row.items():
        named.setdefault(_name(column), []).append(plain(value))
    measured = _measured(named, session)
    return (day, measured) if day and 0 < len(measured) < MEASURED else None


def _few_keys(rows, session):
    """Digests of the numbers of each such row with its day, and with the next day in the file. The second set is on no record except by
    chance, so it shows how often chance alone makes two rows agree."""
    found = [one for one in (_few(row, session) for row in rows) if one]
    days = sorted({day for day, _ in found})
    after = dict(zip(days, [*days[1:], *days[:1]]))
    return {_key("few", measured, day) for day, measured in found}, {_key("few", measured, after[day]) for day, measured in found} if len(days) > 1 else set()


def _alike(agree, chance, rows):
    """Whether so many of ``rows`` agree with one look that they may be the same rows under other names."""
    return agree >= max(ALIKE, ALIKE_SHARE * rows, ALIKE_TIMES * chance)


def event_keys(row, session, soft=None):
    """Digests of one row: (stored, same, maybe, identified).

    `stored` goes in the register. A later row was seen before when one of its `same` digests is there, and may have
    been when one of its `maybe` digests is. The author of a file controls its types, sources and times, so they can
    show that two events are the same and never that two on one day are different. ``soft`` collects (day, names, days, numbers) of a
    row whose numbers are enough to compare.
    """
    named = {}
    for column, value in row.items():
        named.setdefault(_name(column), []).append(plain(value))

    def fact(*names):
        # Two columns with one name contradict each other, so neither is used.
        return next((named[name][0] for name in names if len(named.get(name, ())) == 1 and named[name][0]), None)

    who = [value for value in map(fact, WHO) if value]
    kind, source, label = fact("event_type"), fact(*SOURCE), fact("event_id")
    available = _instant((fact(*AVAILABLE) or "").upper())
    window = next(([start, end] for start, end in ([_instant((fact(name) or "").upper()) for name in pair] for pair in WINDOWS)
                   if start and end), None)
    day = str(row.get(session) or "").strip()
    days = [["session", day]] * bool(day) + ([["start", window[0][:10]]] if window else [])
    sourced, measured = bool(source), _measured(named, session)

    def strong(role, name, had_source):
        return ([_key("event", role, had_source, name, kind, available)] if kind and available else []) + (
            [_key("window", role, had_source, name, kind, window)] if window else [])

    stored, same, maybe = [_row(row)], [_row(row)], []
    for position, name in enumerate(who):
        # A second name, such as the issuer beside the instrument, only counts against rows that lack the first.
        role = "also" if position else "main"
        stored += ([_key("source", role, name, source)] if source else []) + strong(role, name, sourced)
    for role, name in [("main", name) for name in who] + [("also", name) for name in who[:1]]:
        same += [_key("source", role, name, source)] if source else []
        for had_source in (False,) if source else (False, True):
            same += strong(role, name, had_source)
    # One instrument on one day has one set of prices, and equal measurements are likely one observation under another name.
    near = [_key("day", name, at) for name in who for at in days]
    if soft is not None and len(measured) >= MEASURED:
        soft.append((day, who, days, _numbers(named, session)))
    if len(measured) >= MEASURED:
        near += [_key("measured", measured, at) for at in days] + [_key("measured-who", measured, name) for name in who]
    stored += near
    maybe += near
    if day and 0 < len(measured) < MEASURED:
        stored.append(_key("few", measured, day))
    if label and day:
        # Without an instrument the event_id and day are all there is. They can show a repeat and never that a row is new.
        stored.append(_key("label", bool(who), day, label))
        (maybe if who else same).append(_key("label", False, day, label))
        same += [] if who else [_key("label", True, day, label)]
    return stored, same, maybe, bool(who and (source or (kind and available) or window))


def _identified(order, row):
    """The row with the columns of its method under the names known here. A row without them stays as it is: the calculation refuses it."""
    from . import checks
    try:
        return checks.identity_row(order, row)
    except (KeyError, TypeError, AttributeError):
        return row


def _keys(parts, order=None):
    """(stored, same, maybe, identified, loose) of every input of a study: `parts` maps observations, ledger and marks to (rows, session column).

    `order` is the work order. Its method says which columns hold the instrument and the holding period when they have other names.
    ``loose`` is what can also agree by chance and is therefore counted: rows with few numbers, rows with their numbers, and runs.
    """
    stored, same, maybe, identified, few, soft, chance = set(), set(), set(), True, (set(), set()), [], set()
    for kind, (rows, session) in parts.items():
        if kind != "observations":
            # Two strategies can share one day's amount, so P&L inputs are compared whole.
            whole = _key(kind, sorted(map(_row, rows)))
            stored.add(whole), same.add(whole)
            continue
        few = _few_keys(rows, session)
        for row in rows:
            named = _identified(order, row) if order else row
            found = len(soft)
            one = event_keys(named, session, soft)
            for _, who, days, numbers in soft[found:]:
                measured = sorted(number for _, number in numbers)
                chance.update(_key("measured", measured, at) for at in days)
                chance.update(_key("measured-who", measured, name) for name in who)
            if named is not row:  # The same file may be used by a method that names its columns otherwise.
                stored.add(_row(row)), same.add(_row(row))
            stored.update(one[0]), same.update(one[1]), maybe.update(one[2])
            identified &= one[3]
    runs = _runs(soft)
    stored |= runs
    return stored, same, maybe - chance, identified, (*few, soft, runs)


def _runs(soft):
    """Digests of the numbers of ``RUN`` or ``LONG_RUN`` rows that follow each other for one instrument. Days and names are left out."""
    held, found = {}, set()
    for day, who, _, numbers in soft:
        if who and day:
            held.setdefault(who[0], []).append((day, sorted(number for _, number in numbers)))
    for rows in held.values():
        rows = [numbers for _, numbers in sorted(rows)]
        texts = [" ".join(numbers) for numbers in rows]
        # How often two rows of this instrument have the same numbers.
        same = (sum(count * (count - 1) for count in Counter(texts).values()) + 6) / max(1, len(texts) * (len(texts) - 1))  # Three pairs more, for what a short file cannot show.
        for length in (RUN, LONG_RUN):
            if same ** length <= RUN_CHANCE:
                found.update(_key("run", rows[at:at + length]) for at in range(len(rows) - length + 1) if len(set(texts[at:at + length])) >= RUN_DIFFERENT)
    return found


# ---------------------------------------------------------------- equal measurements that chance can explain

def _channels(who, days, measured):
    """(place, digest) under which the numbers of a row are compared: by each of its names and on each of its days."""
    return ([(("who", position), _key("measured-who", measured, name)) for position, name in enumerate(who)] +
            [(("day", position), _key("measured", measured, at)) for position, at in enumerate(days)])


def _controls(soft, budget):
    """(columns to change, [(shift, value, weight)]) for rows that are on record only by chance.

    The finest column is changed, with those that always equal it. When its values repeat often, it takes the other values of the
    file, as often as they occur there. Otherwise it is moved by less than a quarter of its middle range, where data is about as dense.
    """
    columns, within = {}, {}
    for _, who, _, numbers in soft:
        for name, number in numbers:
            columns.setdefault(name, []).append(number)
            within.setdefault(name, set()).add((tuple(who[:1]), number))
    # A column that is one number for each instrument, such as a cost, has many values and no variety.
    finest = max(sorted(columns), key=lambda name: (len(within[name]), len(set(columns[name]))))
    moving = {name for name, values in columns.items() if values == columns[finest]}
    values = sorted(map(Decimal, columns[finest]))
    seen = Counter(values)
    most = max(2, min(2000, budget // len(soft)))
    if len(seen) * 4 <= len(values):
        if len(seen) <= most:
            return moving, [(None, value, weight) for value, weight in sorted(seen.items())]
        return moving, [(None, values[(2 * number + 1) * len(values) // (2 * most)], 1) for number in range(most)]
    step = Decimal(1).scaleb(min(value.as_tuple().exponent for value in values))  # One unit of the finest rounding.
    middle = values[len(values) * 3 // 4] - values[len(values) // 4] or values[-1] - values[0]
    reach, half = max(1, int(middle / step) // 4), max(1, most // 2)
    offsets = range(1, reach + 1) if reach <= half else [1 + number * reach // half for number in range(half)]
    return moving, [(sign * offset * step, None, 1) for offset in offsets for sign in (1, -1)]


def _at_most(count, controls, place, half):
    """How many of the controls may agree on average when ``count`` do: ``FEW_CONTROLS`` that find nothing do not show that chance never does.
    Rows of the same day, and data of which half agrees, are held to what was found."""
    return count + 2 * count ** 0.5 + 3 if controls < FEW_CONTROLS and place[0] == "who" and not half else count


def _beyond(agree, chance, rows):
    """Whether ``agree`` of ``rows`` rows are more than chance explains, when rows with other numbers agree ``chance`` times."""
    share = min(1.0, SLACK * chance / rows)
    if share <= 0:
        return agree > 0
    if agree <= share * rows or share >= 1:
        return False
    term = exp(lgamma(rows + 1) - lgamma(agree + 1) - lgamma(rows - agree + 1) + agree * log(share) + (rows - agree) * log1p(-share))
    tail = 0.0
    for number in range(agree, rows + 1):
        tail += term
        if tail >= ALPHA or term < tail * 1e-9:
            break
        term *= (rows - number) / (number + 1) * share / (1 - share)
    return tail < ALPHA


def _measured_alike(register, soft):
    """(the looks with which more rows agree in their numbers than chance gives, the most rows that agree with one look)."""
    own, rows = {}, Counter()
    for _, who, days, numbers in soft:
        for place, key in _channels(who, days, sorted(number for _, number in numbers)):
            own.setdefault(key, Counter())[place] += 1
            rows[place] += 1
    agree = Counter()
    for key, part in register.execute("SELECT digest, part FROM seen WHERE digest IN (SELECT value FROM json_each(?))", (json.dumps(sorted(own)),)):
        for place, count in own[key].items():
            agree[part, place] += count
    if not agree:
        return set(), 0
    matched = json.dumps(sorted({part for part, _ in agree}))
    # A few agreeing rows can be chance that too few other rows did not show, so then many more are asked.
    for budget in (PROBES, 20 * PROBES):
        chance, total = _chance(register, soft, matched, budget)
        found = {(part, place): count for (part, place), count in agree.items() if _beyond(count, _at_most(chance[part, place], total * rows[place], place, 2 * count >= rows[place]) / total, rows[place])}
        if not found or min(found.values()) > 20:
            break
    return {part for part, _ in found}, max(agree.values())


def _chance(register, soft, matched, budget):
    """(how often rows with other numbers agree with each matched look, by (look, place); how many such rows stood for each row)."""
    moving, controls = _controls(soft, budget)
    other = {}
    for _, who, days, numbers in soft:
        for shift, value, weight in controls:
            changed = sorted(str(((Decimal(number) + shift) if value is None else value).normalize() + 0) if name in moving else number
                             for name, number in numbers)
            for place, key in _channels(who, days, changed):
                other.setdefault(key, Counter())[place] += weight
    chance = Counter()
    for key, part in register.execute("SELECT digest, part FROM seen WHERE digest IN (SELECT value FROM json_each(?)) "
                                      "AND part IN (SELECT value FROM json_each(?))", (json.dumps(sorted(other)), matched)):
        for place, count in other[key].items():
            chance[part, place] += count
    return chance, sum(weight for *_, weight in controls)


# ---------------------------------------------------------------- one dataset under several IDs

def _lineage(rows):
    """The same table whatever its row and column order, quoting, line endings or column names."""
    return {"rows": len(rows), "columns": {name: _key("column", sorted(plain(row[name]) for row in rows)) for name in rows[0]}}


def _same_table(one, other):
    first, second = set(one["columns"].values()), set(other["columns"].values())
    return bool(first and second) and one["rows"] == other["rows"] and (first <= second or second <= first)


def _short(rows, session, position):
    """Row and event digests cut to 8 bytes: enough to notice that two datasets share rows."""
    return {int(key[:16], 16) for row in rows for key in event_keys(row, session)[position]}


def few_agree(rows, session, theirs):
    """Whether rows with one or two numbers may be those of another dataset under other names. ``theirs`` are its stored short digests."""
    own, moved = ({int(key[:16], 16) for key in keys} for keys in _few_keys(rows, session))
    return _alike(len(own & theirs), len(moved & theirs), len(own))


def fingerprints(rows, session):
    """What ``add_lineage`` compares of a table. It takes seconds for a large one, so it is calculated before the journal is locked."""
    return (_lineage(rows) if rows else {"rows": None, "columns": {}}), _short(rows, session, 1), _short(rows, session, 0)


def add_lineage(db, record, rows, prints=None):
    """Link a dataset to the first one with the same data. Return that one's split record, or None. Call in a transaction.

    ``prints`` are the ``fingerprints`` of these rows, if the caller has them already.
    """
    db.db.execute("CREATE TABLE IF NOT EXISTS dataset_lineage (dataset_id TEXT PRIMARY KEY, data TEXT NOT NULL, "
                  "record TEXT NOT NULL, keys BLOB NOT NULL)")
    identifier, sha = record["source"]["dataset_id"], record["source"]["sha256"]
    own, same, short = prints or fingerprints(rows, record["rule"].get("date_column"))
    data, first, overlaps = _key("data", own) if rows else _key("bytes", sha), None, []
    for other, key, text, keys, split in db.db.execute(
            "SELECT l.dataset_id, l.data, l.record, l.keys, s.record FROM dataset_lineage l "
            "JOIN dataset_splits s USING (dataset_id) ORDER BY l.rowid").fetchall():
        table = loads(text)
        try:
            split = loads(split)
            linked = split["source"]["sha256"] == sha or _same_table(own, table)
        except (ValueError, KeyError, TypeError):
            continue  # A damaged record must not stop work on other datasets.
        if linked and first is None:
            data, first = key, {**split, "columns": table["columns"]}
        elif not linked and same & set(array("Q", keys)):
            overlaps.append(other)
    db.db.execute("INSERT INTO dataset_lineage VALUES (?,?,?,?)", (
        identifier, data, encode({**own, "overlaps": overlaps}), array("Q", sorted(short)).tobytes()))
    return first, own["columns"]


def update_lineage(db):
    """Link the splits an older version recorded. It stored the rows of both sides, so they can be compared."""
    known = {row[0] for row in db.db.execute("SELECT dataset_id FROM dataset_lineage")} if _has_lineage(db) else set()
    if all(row[0] in known for row in db.db.execute("SELECT dataset_id FROM dataset_splits").fetchall()):
        return
    splits = []
    for identifier, text in db.db.execute("SELECT dataset_id, record FROM dataset_splits").fetchall():
        try:
            record = loads(text)
            if identifier not in known and record["source"]["dataset_id"] == identifier and record["source"]["sha256"]:
                splits.append((str(record["created"]), record))
        except (ValueError, KeyError, TypeError):
            continue  # A damaged record must not stop work on other datasets.
    from . import datasets
    for _, record in sorted(splits, key=lambda item: item[0]):
        try:
            rows = [row for part in record["partitions"].values() for row in datasets._partition_rows(db, part)]
        except (ValueError, KeyError, TypeError, AttributeError):
            rows = []
        add_lineage(db, record, rows)


def _has_lineage(db):
    return db.db.execute("SELECT 1 FROM sqlite_master WHERE name='dataset_lineage'").fetchone() is not None


def data_key(db, identifier):
    row = db.db.execute("SELECT data FROM dataset_lineage WHERE dataset_id=?", (identifier,)).fetchone() if _has_lineage(db) else None
    return row[0] if row else ""


def aliases(db, identifier):
    """The other dataset IDs that hold the same data."""
    return [row[0] for row in db.db.execute("SELECT dataset_id FROM dataset_lineage WHERE dataset_id!=? AND data=? ORDER BY rowid",
                                            (identifier, data_key(db, identifier)))] if _has_lineage(db) else []


def related(db, identifier, seen_rows, session):
    """The other dataset IDs that hold this data, or share rows with it and may do so apart from ``seen_rows``. One instrument on one day counts, because a
    look at it shows its prices."""
    if not _has_lineage(db):
        return []
    held = {row[0]: row[1:] for row in db.db.execute("SELECT dataset_id, data, record, keys FROM dataset_lineage ORDER BY rowid").fetchall()}
    if identifier not in held:
        return []
    data, record, keys = held.pop(identifier)
    found, linked, rest = [name for name, (other, _, _) in held.items() if data and other == data], loads(record).get("overlaps", ()), None
    for name, (_, text, theirs) in held.items():
        if name not in found and (name in linked or identifier in loads(text).get("overlaps", ())):
            rest = rest if rest is not None else set(array("Q", keys)) - _short(seen_rows, session, 0)
            found += [name] if rest & set(array("Q", theirs)) else []
    return found


# ---------------------------------------------------------------- the register

def _location(db):
    """(path, whether it is shared)."""
    configured = os.environ.get("JARVIS_EXPOSURE_FILE", "").strip()
    if not configured:
        return scope.folder(db) / FILE, False
    path = Path(configured)
    if not path.is_absolute():
        raise Unavailable("Set JARVIS_EXPOSURE_FILE to an absolute path. No holdout is opened without the exposure register.")
    if not path.parent.is_dir():
        # A missing folder is often a drive that is not connected. A new, empty register there would call everything new.
        raise Unavailable("The folder of the exposure register named by JARVIS_EXPOSURE_FILE does not exist. No holdout is "
                          "opened without the register. Connect or create the folder, then try again.")
    # Without a journal the register is only being set up. One inside the records folder is this folder's own, whatever it is called.
    return path, db.db is None or not path.resolve().is_relative_to(scope.folder(db).resolve())


@contextmanager
def _register(db):
    """Hold the register for one atomic change. Yields (connection, shared). Nothing is kept if anything fails."""
    path, shared = _location(db)
    problem = Unavailable(("The shared exposure register named by JARVIS_EXPOSURE_FILE" if shared else
                           f"The exposure register {FILE} in the state folder") + " cannot be opened or written, or it is another "
                          "kind of file or from another version. No holdout is opened without it. Correct the file or its permissions, then try again.")
    try:
        # A full sync on commit: a look is on disk before the caller gets any row.
        register = sqlite3.connect(path, timeout=30, isolation_level=None)
    except (sqlite3.Error, OSError):
        raise problem from None
    with closing(register):
        try:
            register.execute("PRAGMA synchronous=FULL")
            register.execute("BEGIN IMMEDIATE")
            found = [register.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")]
            if found == [0, 0] and not register.execute("SELECT 1 FROM sqlite_master").fetchone():
                register.execute("CREATE TABLE looks (seq INTEGER PRIMARY KEY, look TEXT NOT NULL UNIQUE, role TEXT NOT NULL, "
                                 "data TEXT NOT NULL, part TEXT NOT NULL, status TEXT NOT NULL)")
                register.execute("CREATE TABLE seen (digest TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (digest, part)) WITHOUT ROWID")
                for table in ("looks", "seen"):
                    for change in ("UPDATE", "DELETE"):
                        register.execute(f"CREATE TRIGGER {table}_{change.lower()} BEFORE {change} ON {table} "
                                         "BEGIN SELECT RAISE(ABORT, 'The exposure register is append-only.'); END")
                register.execute(f"PRAGMA application_id={APPLICATION_ID}")
                register.execute(f"PRAGMA user_version={FORMAT}")
            elif found != [APPLICATION_ID, FORMAT]:
                raise problem
            yield register, shared
            register.execute("COMMIT")
        except (sqlite3.Error, OSError):
            raise problem from None


_LOOKS = ("SELECT EXISTS (SELECT 1 FROM looks WHERE NOT (typeof(look)='text' AND length(look)=64 AND typeof(part)='text' AND length(part)=64 "
          "AND typeof(data)='text' AND length(data) IN (0, 64) AND role IN ('training', 'holdout'))) "
          "OR (SELECT count(*) <> coalesce(max(seq), 0) FROM looks)")
_NO_ROWS = digest(["part", []])
_sound = {}  # {path: how the file looked when every part in it was found whole}


def damaged(register):
    """Whether an entry was changed or lost. It matches nothing, so a comparison would miss it in silence.

    The ID of a part is the digest of all its digests, so a lost or changed one shows. Reading them all takes about a second for a million, so a
    file that was found whole is read again only after it changed. What this transaction added to it is always read.
    """
    path = register.execute("PRAGMA database_list").fetchone()[2]
    look = os.stat(path)  # Before the reading: a change in between makes the next call read again.
    look = (look.st_mtime_ns, look.st_size, look.st_ino)
    if register.total_changes == 0 and _sound.get(path) == look:
        return False
    own = not register.in_transaction
    if own:  # Both tables as they were at one moment.
        register.execute("BEGIN")
    try:
        found = register.execute(_LOOKS).fetchone()[0] == 1 or not _whole(register)
    finally:
        if own:
            register.execute("ROLLBACK")
    if not found and register.total_changes == 0:
        _sound[path] = look
    return found


def _whole(register):
    parts = {}
    try:
        for key, part in register.execute("SELECT digest, part FROM seen ORDER BY digest, part"):
            if part in parts:
                parts[part].update(b',"' + key.encode() + b'"')
            else:
                parts[part] = sha256(b'["part",["' + key.encode() + b'"')
    except (AttributeError, UnicodeError, sqlite3.OperationalError):  # Not text.
        return False
    known = {row[0] for row in register.execute("SELECT DISTINCT part FROM looks")} - {_NO_ROWS}
    if known != parts.keys():
        return False
    for part, whole in parts.items():
        whole.update(b"]]")
        if whole.hexdigest() != part:
            return False
    return True


def _sound_look(register, look, role, data, part):
    """Whether one look of a damaged register is whole, with all its digests."""
    def key(value):
        return isinstance(value, str) and len(value) == 64
    digests = [row[0] for row in register.execute("SELECT digest FROM seen WHERE part=?", (part,))]
    return (key(look) and key(part) and role in ("training", "holdout") and (data == "" or key(data)) and all(isinstance(one, str) for one in digests)
            and _key("part", sorted(digests)) == part)


def _add(register, look, role, data, stored, status):
    part = _key("part", sorted(stored))
    known = register.execute("SELECT 1 FROM looks WHERE part=?", (part,)).fetchone()
    register.execute("INSERT INTO looks(look,role,data,part,status) VALUES (?,?,?,?,?)", (look, role, data, part, status))
    if not known:
        # Its digests are there already if only the entry of the look was lost.
        register.executemany("INSERT OR IGNORE INTO seen VALUES (?,?)", [(key, part) for key in sorted(stored)])


def _catch_up(register, db, current):
    """Add looks made before this register was in use: by an older Jarvis, or while only the local one was configured.

    Return whether an earlier study could not be read, which leaves every freshness claim unproven.
    """
    from . import datasets
    known, unreadable = {row[0] for row in register.execute("SELECT look FROM looks")}, False
    local = scope.folder(db) / FILE
    if local.is_file() and not local.samefile(_location(db)[0]):
        with closing(sqlite3.connect(local.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as earlier:
            if [earlier.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")] != [APPLICATION_ID, FORMAT]:
                raise Unavailable(f"The exposure register {FILE} in the state folder is another kind of file or from another version, so "
                                  "its earlier looks cannot be added to the shared register. No holdout is opened without them.")
            # A damaged look must not enter the shared register: nothing can be removed there, so it would count against everybody for good.
            # Without it only this journal calls nothing new, until its own register is restored.
            unreadable = damaged(earlier)
            for look, role, data, part, status in earlier.execute("SELECT look,role,data,part,status FROM looks ORDER BY seq").fetchall():
                if look not in known and (not unreadable or _sound_look(earlier, look, role, data, part)):
                    known.add(look)
                    register.execute("INSERT INTO looks(look,role,data,part,status) VALUES (?,?,?,?,?)", (look, role, data, part, status))
                    register.executemany("INSERT OR IGNORE INTO seen VALUES (?,?)",
                                         earlier.execute("SELECT digest, part FROM seen WHERE part=?", (part,)))
    for (run_id,) in db.db.execute("SELECT id FROM runs WHERE action='study' ORDER BY rowid").fetchall():
        look = _key("look", run_id)
        if look in known or run_id == current:
            continue
        try:
            given = loads(db.db.execute("SELECT input FROM runs WHERE id=?", (run_id,)).fetchone()[0])
            if not given.get("rows"):
                continue  # It stopped before it was given any data.
            parent = db.db.execute("SELECT output FROM runs WHERE id=(SELECT parent FROM runs WHERE id=?)", (run_id,)).fetchone()
            order = loads(parent[0]) if parent and parent[0] else None
            source = (given.get("input_provenance") or {}).get("observations") or {}
            split = datasets.split_record(db, source["dataset_id"]) if source else None
            session = split["rule"].get("date_column") if split else "date"
            stored = _keys({kind: (given[name], session) for kind, name in
                            (("observations", "rows"), ("ledger", "ledger"), ("marks", "marks")) if given.get(name)}, order)[0]
            _add(register, look, _side(source.get("role", "training")), data_key(db, source.get("dataset_id")), stored, "earlier")
        except (ValueError, KeyError, TypeError, AttributeError):
            unreadable = True
    return unreadable


def _side(role):
    """The data of a confirmation is held out like a holdout, and the register has two words only."""
    return "holdout" if role == "confirmation" else role


def used(db, names):
    """How often the holdout of these datasets was used, by their data alone, and whether the register is shared. It changes nothing.

    Returns (times, shared). Raises ``Unavailable`` when the register cannot be read, because then nothing shows that it is new.
    """
    path, shared = _location(db)
    if not path.is_file():
        return 0, shared
    with _reading(path) as register:
        return sum(register.execute("SELECT count(*) FROM looks WHERE role='holdout' AND data=? AND data!=''", (data_key(db, name),)).fetchone()[0] for name in names), shared


@contextmanager
def _reading(path, without="No holdout is opened without it."):
    """The register for reading only, if every part of it is whole."""
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as register:
            if [register.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")] != [APPLICATION_ID, FORMAT] or damaged(register):
                raise Unavailable(f"The exposure register is damaged, or another kind of file. {without} Restore it from a backup.")
            yield register
    except (sqlite3.Error, OSError):
        raise Unavailable(f"The exposure register cannot be read. {without} Correct the file or its permissions, then try again.") from None


def looked(db, run_id):
    """Whether a study recorded its look: from then on it may have been given its rows. Raises ``Unavailable`` if the register cannot say."""
    path, _ = _location(db)
    if not path.is_file():
        return False
    with _reading(path, "So nothing shows whether this study was given its rows.") as register:
        return register.execute("SELECT 1 FROM looks WHERE look=?", (_key("look", run_id),)).fetchone() is not None


def search_look(job_id):
    """The name under which a research job on a dataset stands in the register."""
    return "search:" + job_id


def record_search(db, job_id, identifier, rows, session, method):
    """Record that a research job is given these rows. Its proposers see a number for each formula, so for later work it is a look like any other.

    Call it before any number is returned. A job that is recorded already stays as it is. Raises ``Unavailable`` when it cannot be written.
    """
    look, path = search_look(job_id), _location(db)[0]
    if path.is_file():
        with _reading(path, "No search on a dataset runs without it.") as register:
            if register.execute("SELECT 1 FROM looks WHERE look=?", (_key("look", look),)).fetchone():
                return
    check(db, identifier, "training", {"observations": (rows, session)}, look=look, order={"approved": {"analysis_method": method}})


def check(db, identifier, role, parts, *, look=None, order=None, keys=None):
    """Compare data with every earlier look and, given the study's run ID, record this look before returning.

    The caller must not hand rows to a calculation before this returns. ``keys`` are the ``_keys`` of the same parts, calculated before.
    """
    role, keys, data = _side(role), keys or _keys(parts, order), data_key(db, identifier)
    with _register(db) as (register, shared):
        unreadable = _catch_up(register, db, look) or role == "holdout" and damaged(register)
        found = _compared(register, shared, data, role, keys, unreadable)
        if look is not None:
            _add(register, _key("look", look), role, data, keys[0], found["holdout_freshness"] if role == "holdout" else "training")
    return found


def _compared(register, shared, data, role, keys, unreadable):
    """What the register says about the digests ``keys`` of some data."""
    _, same, maybe, identified, (own, moved, soft, runs) = keys
    given = {"data": data, "same": json.dumps(sorted(same)), "maybe": json.dumps(sorted(maybe))}
    match = "part IN (SELECT part FROM seen WHERE digest IN (SELECT value FROM json_each(:{})))"

    def count(where):
        return register.execute(f"SELECT COUNT(*) FROM looks WHERE {where}", given).fetchone()[0]

    this_data = "(data=:data AND data!='')"
    equal = 0
    looks, held = count(f"{this_data} OR {match.format('same')}"), count(f"{this_data} AND role='holdout'")
    if role == "holdout":
        held = count(f"{this_data} AND role='holdout' OR {match.format('same')}")
        near = set() if held else {part for part, in register.execute("SELECT part FROM seen WHERE digest IN (SELECT value FROM json_each(?))",
                                                                     (json.dumps(sorted(maybe | runs)),))}
        beyond, equal = (set(), 0) if held else _measured_alike(register, soft)
        near |= beyond | (set() if held else _agrees(register, (own, moved)))
        reason = ("repeated" if held else "ambiguous" if near else "missing" if not identified else "unreadable" if unreadable else "fresh")
        if near and all(found == data != "" and role_ == "training" for found, role_, part in register.execute("SELECT data, role, part FROM looks")
                        if part in near):
            reason = "training_rows"
    else:
        reason = "spent" if held else "training"
    return {"holdout_freshness": {"spent": "repeated", "repeated": "repeated", "fresh": "fresh"}.get(reason, "unknown"),
            "earlier_looks_at_this_data": looks, "earlier_looks_at_this_holdout": held, "checked_against": "shared register" if shared else "this journal only",
            "note": NOTES[reason] + (EQUAL.format(equal=equal) if reason == "fresh" and equal else "") + ("" if shared else JOURNAL_ONLY)}


def _agrees(register, few):
    """The looks with which rows with one or two numbers agree far more often than chance."""
    def agree(keys):
        return dict(register.execute("SELECT part, count(*) FROM seen WHERE digest IN (SELECT value FROM json_each(?)) GROUP BY part", (json.dumps(sorted(keys)),)).fetchall())
    own, moved = few
    found = agree(own) if len(own) >= ALIKE else {}
    chance = agree(moved) if found else {}
    return {part for part, count in found.items() if _alike(count, chance.get(part, 0), len(own))}


def compared(db, identifier, keys):
    """What opening a holdout will say about its rows, asked before and without recording anything. ``keys`` are their ``_keys``.

    Raises ``Unavailable`` when the register cannot be read. Looks that only opening adds to the register, from an older Jarvis, are not seen here.
    """
    path, shared = _location(db)
    if not path.is_file():
        return {"holdout_freshness": "fresh" if keys[3] else "unknown", "note": NOTES["fresh" if keys[3] else "missing"]}
    with _reading(path) as register:
        return _compared(register, shared, data_key(db, identifier), "holdout", keys, False)


def add_earlier(state):
    """Add the looks of one records folder to the shared register, so that every other folder knows of them."""
    from .store import Journal
    db = Journal.reader(state)
    try:
        with _register(db) as (register, shared):
            if not shared:
                raise Unavailable("Set JARVIS_EXPOSURE_FILE to one file outside every records folder first.")
            before = register.execute("SELECT count(*) FROM looks").fetchone()[0]
            unreadable = _catch_up(register, db, None)
            added = register.execute("SELECT count(*) FROM looks").fetchone()[0] - before
    finally:
        db.db.close()
    return {"added": added, "complete": not unreadable,
            "note": "Every look of this folder is in the shared register now." if not unreadable else
                    "An earlier study or look of this folder cannot be read, so it is not in the shared register. Other folders cannot know of it."}


def unknown(problem):
    """The same fields when the register cannot be used. Training goes on; the look is added when the register is back."""
    return {"holdout_freshness": "unknown", "earlier_looks_at_this_data": None, "earlier_looks_at_this_holdout": None,
            "checked_against": "nothing", "note": str(problem)}


# ---------------------------------------------------------------- what a result may be counted as

def independence(result, method):
    """Report trades that share holding periods, and a signal that trades at the price it was computed from."""
    report, trades = {}, result.get("trades")
    if isinstance(trades, dict) and trades.get("triggered") and trades.get("fixed_windows"):
        # Both sets come from one snapshot, so contracts of different months still move together.
        fixed, triggered = ([{"id": f"{name}-{number}", "start": trade["entry"], "end": trade["exit"], "instrument": "snapshot"}
                             for number, trade in enumerate(trades[name])] for name in ("fixed_windows", "triggered"))
        shared = validity.shared_exposure(triggered, fixed)
        report["shared_exposure"] = {
            "triggered_trades": len(triggered), "triggered_sharing_a_fixed_window": shared["first_trades_sharing"],
            "fixed_windows": len(fixed), "fixed_windows_sharing_a_trade": shared["second_trades_sharing"],
            "independent_samples_at_most": validity.non_overlapping_count(fixed + triggered)["non_overlapping"],
            "note": shared["independence"]}
    if method.get("entry_column") and "entry_close" in method.get("required_inputs", ()) and not method.get("decision_column"):
        report["timing_limitation"] = ("The signal uses the closing prices of the entry session and the trade enters at that same "
                                       "close. Nobody could have traded at that price after seeing the signal, so real results "
                                       "would differ.")
    return report

"""What has been looked at before: dataset lineage, event identity and the append-only exposure register.

The register is one SQLite file. `looks` has a row for every study and every research job that was given data. `seen` has the digests of the
rows and events in it. It holds digests and three fixed words only: no identifier, instrument, date, time or value.
A row of `looks` whose status is a digest is no look of its own. It adds to an older look, named by that digest, what an earlier version did not
record (``_older``). So old entries stay as they are.
Study receipts also hold original evidence digests. Managed histories have a second independent copy (kit.history).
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

An instrument that only a brief names (no column of ``WHO``) is not trusted to tell two looks apart: with a look at other data on the same days, or
one that records no days, the rows are not called new (``_unplaced``). Known limit: a look that an earlier build recorded does not say that its
instrument was named that way, so it does not count in this way against later rows that have a standard name.
"""
from array import array
from collections import Counter, OrderedDict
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
from threading import Lock
import unicodedata

from . import profit_identity, scope, validity
from .store import digest, encode, loads

FILE = "exposure.sqlite3"
INCOMPLETE_SHARED = "imported without original register"
# Format 1 lacked the digests of measured values. It was never released, and is refused because it would miss repeats.
# Older readers compare profit rows as text. Format 3 keeps the same tables but requires a reader
# that compares amounts numerically. Never lower it, even after a switch back to an older build.
APPLICATION_ID, FORMAT, PROFIT_FORMAT = 0x4A524558, 2, 3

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
    "fresh": "Fresh in this register: no earlier look at these events is on record in it.",
    "incomplete_shared": "An earlier import cannot establish the full history. Reconcile the original records folder "
                         "or reconnect the original shared register before relying on freshness.",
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
    "unplaced": "An earlier look may have been at these events: it covers some of the same days, or records none, and an instrument that only a "
                "brief names cannot tell them apart. The result is exploratory. If that look was a study by an older version, run add-looks once for its records folder.",
    "training": "The holdout is still closed to this study. It is compared with earlier studies when training is frozen.",
    "profit_repeat": "This counts as a repeat look: an earlier study used these observations, this whole ledger or these daily marks, or a trade with the same day, "
                     "distinctive trade ID and amount. The result is exploratory and cannot be marked validated.",
    "profit_days": "An earlier look shares trade IDs, gross contributions or a pattern of daily profits. A fee, a booking date or a label may differ. "
                   "This is possible reuse. Check the original trades before relying on it. The result is exploratory.",
    "profit_history": "The register holds {older} by an older version that did not record which trades and daily profits it used, and whose rows are not in this "
                      "records folder. So the ledger and daily marks cannot be shown to be new. The result is exploratory. "
                      "To repair it, run add-looks once for the records folder of each older study, or a new study in that folder.",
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


def _place(rows, session):
    """(digests to record, whether a brief alone names an instrument, the days) of rows, each given as (in the file, as the register reads it).

    A column that only a brief calls the instrument proves nothing: another brief may name another one. So such a look is told apart from another by
    days alone, and every look records them, one by an older version once its rows are explained (``_older``). The days are None when a row has none.
    """
    days, brief, whole = set(), False, True
    for row, named in rows:
        found = [str(value).strip() for column, value in named.items() if column == session]
        found += [start for start in (_instant(plain(named.get(name)).upper()) for name, _ in WINDOWS if named.get(name)) if start]
        found = {text[:10] if re.match(r"\d{4}-\d{2}-\d{2}", text) else text for text in found if text}
        whole &= bool(found)
        days |= found
        if "instrument" in named and "instrument" not in row and not any(_name(column) in WHO for column in row):
            brief = True
    record = {_key("at", day) for day in days} | ({_key("briefed", day) for day in days} | {_key("briefed")} if brief else set())
    return record | ({_key("placed")} if whole else set()), brief, days if whole else None


def _unplaced(register, data, where):
    """Whether an earlier look at other data may have been at these events, and an instrument that only a brief names cannot tell."""
    brief, days = where
    if brief:  # Any look on one of these days, or of unknown days.
        may = "1" if days is None else (f"({_LOOK} AND part NOT IN (SELECT part FROM seen WHERE digest=:placed) AND look NOT IN (SELECT status FROM looks WHERE "
                                        "part IN (SELECT part FROM seen WHERE digest=:placed)) OR part IN (SELECT part FROM seen WHERE digest IN (SELECT value FROM json_each(:days))))")
        keys = {_key("at", day) for day in days or ()}
    else:  # A look whose instrument only its brief named, on one of these days.
        may = f"part IN (SELECT part FROM seen WHERE digest IN (SELECT value FROM json_each(:days)))"
        keys = {_key("briefed", day) for day in days} if days is not None else {_key("briefed")}
    return register.execute(f"SELECT 1 FROM looks WHERE NOT (data=:data AND data!='') AND part!=:none AND {may} LIMIT 1",
                            {"data": data, "none": _NO_ROWS, "placed": _key("placed"), "days": json.dumps(sorted(keys))}).fetchone() is not None


def _identified(order, row):
    """The row with the columns of its method under the names known here. A row without them stays as it is: the calculation refuses it."""
    from . import checks
    try:
        return checks.identity_row(order, row)
    except (KeyError, TypeError, AttributeError):
        return row


# A marker for each nonempty part, included in its digest. No marker ever matches a look. The last one says that single trades and days are recorded too.
_WITH_PROFIT = _key("profit-inputs-v1", True)
_WITHOUT_PROFIT = _key("profit-inputs-v1", False)
_PROFIT_ROWS = _key("profit-rows-v1")
_PROFILE = _key("profit-lineage-v2")
_MONEY = ("net_pnl", "price_pnl", "fees", "carry_cost", "dividends")


def _amount(value):
    """Exact decimal spelling independent of the working precision. Never expand an unbounded exponent."""
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        return value  # The study will refuse an invalid amount.
    if not number.is_finite():
        return value
    if not number:
        return "0"
    sign, digits, exponent = number.as_tuple()
    fraction = "".join(map(str, digits)).rstrip("0")
    exponent += len(digits) - len(fraction)
    if abs(exponent) > 128:
        return ("-" if sign else "") + fraction + "e" + str(exponent)
    return format(Decimal((sign, digits[:len(fraction)], exponent)), "f")


def _profit_keys(kind, rows):
    """One digest for the entire input used by study.pnl_report. Two strategies can share a day's amount.
    Keep whole-table keys for legacy inputs with usual spellings. Never round or change trade IDs.
    """
    amounts = []
    for row in rows:
        # Unallocated net marks use no components. A blank column and an absent one mean the same thing.
        fields = _MONEY if kind == "ledger" and row.get("basis") != "net_mark" else ("net_pnl",)
        amounts.append({k: _amount(row[k]) for k in fields if k in row})
    keys = []
    for row, values in zip(rows, amounts):
        day = row.get("date")
        try:
            day = date.fromisoformat(day).isoformat()
        except (TypeError, ValueError):
            pass
        trade = [plain(row.get("trade_id")), row.get("lifecycle"), row.get("basis") == "net_mark"] if kind == "ledger" else []
        keys.append(_key(day, trade, values))
    yield _key("profit-inputs-v1", kind, sorted(keys))
    # Old records hold text digests. Match common exports directly even without the original journal.
    def alias(row, values, cents, net_only, keep_zero):
        changed = {}
        for k, value in values.items():
            if net_only and k != "net_pnl":
                continue
            if cents and not (keep_zero and value == "0") and isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d)?", value):
                value += "0" if "." in value else ".00"
            changed[k] = value
        return _row({**row, **changed})

    for cents in (False, True):
        for net_only in ((False, True) if kind == "ledger" else (False,)):
            for keep_zero in ((False, True) if cents and not net_only else (False,)):
                yield _key(kind, sorted(alias(row, values, cents, net_only, keep_zero) for row, values in zip(rows, amounts)))


def _profit(parts):
    """(stored, same, profiles): exact repeats are separated from statistical evidence."""
    stored, same, days = set(), set(), []
    rows, session = parts.get("observations", ([], "date"))
    books = {kind: parts[kind][0] for kind in ("ledger", "marks") if kind in parts}
    observed = {str(row.get(session, ""))[:10] for row in rows} if books else set()
    if not books and rows and "net_pnl" in rows[0]:
        # A table of daily net amounts can be registered as observations as well as marks.
        books["observations"] = [{"net_pnl": row.get("net_pnl"), "date": row.get(session)} for row in rows]
    for kind, book in books.items():
        trades, own, profile = profit_identity.profile(kind, book, observed, _amount, plain)
        if kind != "observations":
            whole = set(_profit_keys(kind, book))
            stored.update(whole)
            if profile.amounts:
                same.update(whole, trades)
        stored |= own
        days.append(profile)
    return stored | same | {_PROFILE} | ({_WITH_PROFIT, _PROFIT_ROWS} if books.keys() & {"ledger", "marks"} else {_WITHOUT_PROFIT}), same, days


def _keys(parts, order=None):
    """(stored, same, maybe, identified, loose) of every input of a study: `parts` maps observations, ledger and marks to (rows, session column).

    `order` is the work order. Its method says which columns hold the instrument and the holding period when they have other names.
    ``loose`` is what can also agree by chance and is therefore counted: rows with few numbers, rows with their numbers, runs, and days of profit.
    """
    stored, same, maybe, identified, loose = _original_keys(parts, order)
    if stored:
        profit, known, days = _profit(parts)
        for kind, (rows, _) in parts.items():
            if kind in ("ledger", "marks") and not any(_amount(r.get("net_pnl")) not in (None, "", "0") for r in rows):
                same.discard(_key(kind, sorted(map(_row, rows))))
        stored, same, loose = stored | profit, same | known, (*loose, *days)
    return stored, same, maybe, identified, loose


def _original_keys(parts, order=None, *, placement=True):
    """The original version 2 digests, also used to verify earlier looks against the journal."""
    stored, same, maybe, identified, few, soft, chance = set(), set(), set(), True, (set(), set()), [], set()
    where = False, None
    for kind, (rows, session) in parts.items():
        if kind != "observations":
            # Two strategies can share one day's amount, so P&L inputs are compared whole.
            whole = _key(kind, sorted(map(_row, rows)))
            stored.add(whole), same.add(whole)
            continue
        few = _few_keys(rows, session)
        if placement:
            record, *where = _place([(row, _identified(order, row) if order else row) for row in rows], session)
            stored |= record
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
    return stored, same, maybe - chance, identified, (*few, soft, runs, tuple(where))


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


def _split_fingerprints(db):
    """Available identities from the split records themselves. Never rebuild lineage from rows here."""
    for name, text in db.db.execute("SELECT dataset_id, record FROM dataset_splits ORDER BY rowid"):
        try:
            record = loads(text)
            source = record["source"]
            if source.get("kind") in ("marks", "ledger"):
                continue
            held = record.get("partitions", {}).get("holdout", {})
            # For segregated data the file digest identifies only the training
            # file. The custodian also supplies a digest of the withheld rows.
            yield name, source.get("sha256"), held.get("sha256")
        except (KeyError, ValueError, AttributeError, TypeError):
            yield name, None, None


def _indexed(data, record, keys):
    """A migrated file digest alone says nothing about overlapping events."""
    count = record.get("rows")
    return bool(data and type(count) is int and count > 0 and isinstance(keys, bytes) and keys and len(keys) % 8 == 0)


def related(db, identifier, seen_rows, session, *, unresolved=None):
    """The other dataset IDs that hold this data, or share rows with it and may do so apart from ``seen_rows``. One instrument on one day counts, because a
    look at it shows its prices."""
    held = {row[0]: row[1:] for row in db.db.execute(
        "SELECT dataset_id, data, record, keys FROM dataset_lineage ORDER BY rowid")} if _has_lineage(db) else {}
    data, record, keys = held.pop(identifier, (None, "{}", b""))
    found = [name for name, (other, _, _) in held.items() if data and other == data]
    own = loads(record)
    linked, rest = own.get("overlaps", ()), None
    fingerprints = {name: (source, holdout) for name, source, holdout in _split_fingerprints(db)}
    source, holdout = fingerprints.pop(identifier, (None, None))
    for name, (other, withheld) in fingerprints.items():
        if name in found:
            continue
        if (source and source == other) or (holdout and holdout == withheld):
            found.append(name)
        elif unresolved is not None and (not _indexed(data, own, keys) or name not in held
                                         or not _indexed(held[name][0], loads(held[name][1]), held[name][2])):
            # Different bytes do not rule out a re-serialized table or shared
            # events. A failed migration records rows=None and bytes alone.
            unresolved.add(name)
    for name, (_, text, theirs) in held.items():
        if name not in found and (name in linked or identifier in loads(text).get("overlaps", ())):
            if not keys or not theirs:
                if unresolved is not None:
                    unresolved.add(name)
                continue
            rest = rest if rest is not None else set(array("Q", keys)) - _short(seen_rows, session, 0)
            found += [name] if rest & set(array("Q", theirs)) else []
    if unresolved is not None:
        unresolved.update(set(linked) - set(held) - set(found))
    return found


# ---------------------------------------------------------------- the register

def _folder(db):
    # An in-memory snapshot has no SQLite filename. It still belongs to its source folder.
    return getattr(db, "_records_folder", None) or scope.folder(db)


def _location(db):
    """(path, whether it is shared)."""
    from . import history
    configured = os.environ.get("JARVIS_EXPOSURE_FILE", "").strip()
    if not configured:
        path = _folder(db) / FILE
        history.require(db, path, False)
        return path, False
    path = Path(configured)
    if not path.is_absolute():
        raise Unavailable("Set JARVIS_EXPOSURE_FILE to an absolute path. No holdout is opened without the exposure register.")
    if not path.parent.is_dir():
        # A missing folder is often a drive that is not connected. A new, empty register there would call everything new.
        raise Unavailable("The folder of the exposure register named by JARVIS_EXPOSURE_FILE does not exist. No holdout is "
                          "opened without the register. Connect or create the folder, then try again.")
    # Without a journal the register is only being set up. One inside the records folder is this folder's own, whatever it is called.
    shared = db.db is None or not path.resolve().is_relative_to(_folder(db).resolve())
    history.require(db, path, shared)
    return path, shared


def _format(register):
    if register.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID:
        return register.execute("PRAGMA user_version").fetchone()[0]
    return None


def _protect_profit_history(register):
    """Run inside the write transaction, including catch-up and standing marks. No earlier row changes.
    Version 2 may contain older parts with no indication of whether they include profit. Require a
    numeric-aware reader unless every nonempty part explicitly excludes profit. A read never upgrades.
    """
    uncertain = register.execute(
        "SELECT 1 FROM looks WHERE part!=? AND part NOT IN (SELECT part FROM seen WHERE digest=?) "
        "AND look NOT IN (SELECT status FROM looks WHERE part IN (SELECT part FROM seen WHERE digest=?)) LIMIT 1",
        (_NO_ROWS, _WITHOUT_PROFIT, _WITHOUT_PROFIT)).fetchone()
    if uncertain or register.execute("SELECT 1 FROM seen WHERE digest=? LIMIT 1", (_WITH_PROFIT,)).fetchone():
        register.execute(f"PRAGMA user_version={PROFIT_FORMAT}")


def _initialize(register, schema="main"):
    """Create the original digest tables inside the caller's transaction."""
    register.execute(f"CREATE TABLE {schema}.looks (seq INTEGER PRIMARY KEY, look TEXT NOT NULL UNIQUE, role TEXT NOT NULL, "
                     "data TEXT NOT NULL, part TEXT NOT NULL, status TEXT NOT NULL)")
    register.execute(f"CREATE TABLE {schema}.seen (digest TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (digest, part)) WITHOUT ROWID")
    for table in ("looks", "seen"):
        for change in ("UPDATE", "DELETE"):
            register.execute(f"CREATE TRIGGER {schema}.{table}_{change.lower()} BEFORE {change} ON {table} "
                             "BEGIN SELECT RAISE(ABORT, 'The exposure register is append-only.'); END")
    register.execute(f"PRAGMA {schema}.application_id={APPLICATION_ID}")
    register.execute(f"PRAGMA {schema}.user_version={FORMAT}")


def _prior_shared(db):
    """Unbound legacy journals can still identify earlier reservations by run ID.

    An unavailable, empty or unrelated register cannot silently become the first
    register for a previously participating journal.
    """
    from . import history
    if db.db is None or history.configured() or history._ordinary(db) or not history._exists(db.db, "main", "runs"):
        return ()
    return _shared_studies(db)


def _shared_studies(db):
    return tuple(_key("look", row[0]) for row in db.db.execute(
        "SELECT id FROM runs WHERE action='study' AND (CASE WHEN json_valid(input) THEN "
        "json_extract(input,'$.exposure.checked_against')='shared register' END OR CASE WHEN json_valid(output) THEN "
        "json_extract(output,'$.exposure.checked_against')='shared register' END)"))


def _pending_imports(register):
    """Before the source was recorded, 'earlier' could describe a partial shared import."""
    from . import history
    unresolved = " AND look NOT IN (SELECT look FROM resolved_imports)" if history._exists(register, "main", "resolved_imports") else ""
    return register.execute(f"SELECT look,part,status FROM looks WHERE status IN ('earlier', ?){unresolved}", (INCOMPLETE_SHARED,))


def _incomplete_shared(register):
    return _pending_imports(register).fetchone() is not None


def _prove_profiles(db, conflicts):
    """Rebuild both entire partitions from the same original saved study."""
    shared = set(_shared_studies(db))
    for look, run in _own_looks(db):
        if look not in conflicts or look not in shared or isinstance(run, Path):
            continue
        saved = _study_inputs(db, run)
        if not saved:
            continue
        parts, order, source = saved
        role, data, recent, original = conflicts[look]
        if (role != _side(source.get("role", "training")) or data != data_key(db, source.get("dataset_id"))
                or recent != _key("part", sorted(_keys(parts, order)[0]))):
            continue
        # Earlier releases predate the numeric profit profile. The oldest
        # supported ones also predate the placement keys.
        for placement in (True, False):
            older = _original_keys(parts, order, placement=placement)[0]
            if _key("part", sorted(older)) == original:
                del conflicts[look]
                break


def _reconcile_local(register, db):
    """An old local import can clear its own ambiguity by presenting its original input."""
    from . import history
    pending = {look: part for look, part, status in _pending_imports(register) if status == "earlier"}
    if not pending:
        return
    shared = set(_shared_studies(db))
    resolved = []
    for look, run_id in _own_looks(db):
        if look not in pending or look in shared:
            continue
        try:
            if isinstance(run_id, Path):
                inputs = _search_inputs(db, run_id)
            else:
                raw = loads(db.db.execute("SELECT input FROM runs WHERE id=?", (run_id,)).fetchone()[0])
                if raw.get("exposure", {}).get("checked_against") not in ("this journal only", "nothing"):
                    continue
                inputs = _study_inputs(db, run_id)
            if not inputs or _key("part", sorted(_keys(*inputs[:2])[0])) != pending[look]:
                continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            continue
        register.execute("CREATE TABLE IF NOT EXISTS main.resolved_imports(look TEXT PRIMARY KEY) WITHOUT ROWID")
        register.execute("INSERT OR IGNORE INTO main.resolved_imports VALUES (?)", (look,))
        resolved.append(look)
    history.reconciled_imports(register, resolved)


def _prior_present(register, prior):
    if prior and (register is None or any(not register.execute(
            "SELECT 1 FROM looks WHERE look=?", (look,)).fetchone() for look in prior)):
        raise Unavailable("The earlier shared history is missing here. Reconnect the original shared register. "
                          "Importing a folder with add-looks can identify repeats but cannot establish freshness.")


@contextmanager
def _register(db, *, reconcile=False):
    """Hold the register for one atomic change. Yields (connection, shared). Nothing is kept if anything fails."""
    from . import history
    path, shared = _location(db)
    problem = Unavailable(("The shared exposure register named by JARVIS_EXPOSURE_FILE" if shared else
                           f"The exposure register {FILE} in the state folder") + " cannot be opened or written, or it is another "
                          "kind of file or from another version. No holdout is opened without it. Correct the file or its permissions, then try again.")
    try:
        # A full sync on commit: a look is on disk before the caller gets any row.
        prior = () if reconcile else _prior_shared(db)
        if prior and (not shared or not path.is_file() or path.stat().st_size == 0):
            _prior_present(None, prior)
        existing = history.configured() or shared and (history.ordinary_path(path).exists() or history._ordinary(db))
        target = path.resolve().as_uri() + ("?mode=rw" if existing else "?mode=rwc")
        register = sqlite3.connect(target, uri=True, timeout=30, isolation_level=None)
    except (sqlite3.Error, OSError):
        raise problem from None
    with closing(register):
        try:
            register.execute("PRAGMA synchronous=FULL")
            managed = history.attach(register, path, writing=True, db=db)
            ordinary = None
            watch = not managed and db.db is not None and history.ordinary_attach(register, path, db, shared, writing=True)
            register.execute("BEGIN IMMEDIATE")
            found = [register.execute(f"PRAGMA {name}").fetchone()[0] for name in ("application_id", "user_version")]
            if managed:
                cursor = history.verify(register, db)
            elif found == [0, 0] and not register.execute("SELECT 1 FROM sqlite_master").fetchone():
                _initialize(register)
            elif found[0] == APPLICATION_ID and found[1] in (history.ACTIVE, history.WITNESS, history.RETIRED):
                history.stop("This register uses a managed history. Reconnect the active register and its JARVIS_EXPOSURE_AUTHORITY.")
            elif found[0] != APPLICATION_ID or found[1] not in (FORMAT, PROFIT_FORMAT):
                raise problem
            _prior_present(register, prior)
            if watch:
                ordinary = history.ordinary_check(register, db, writing=True)
                history.begin_append(register)
            before = register.total_changes  # Register metadata alone does not add profit evidence.
            if watch and history._exists(register, "main", "prior_origins") and history._ordinary(db):
                history._identify_prior(register, db.db.execute("SELECT token,look,part FROM shared_history"), managed=False)
            yield register, shared
            if managed:
                history.replicate(register, cursor, db)
            elif register.total_changes > before and found[1] != PROFIT_FORMAT:
                _protect_profit_history(register)
            history.advance(register, ordinary, changed=register.total_changes > before)
            register.execute("COMMIT")
        except (sqlite3.Error, OSError):
            raise problem from None


_LOOKS = ("SELECT EXISTS (SELECT 1 FROM looks WHERE NOT (typeof(look)='text' AND length(look)=64 AND typeof(part)='text' AND length(part)=64 "
          "AND typeof(data)='text' AND length(data) IN (0, 64) AND role IN ('training', 'holdout'))) "
          "OR (SELECT count(*) <> coalesce(max(seq), 0) FROM looks)")
_NO_ROWS = digest(["part", []])
_LOOK = "length(status)!=64"  # A look, and no later addition to one.
_sound = {}  # {path: how the file looked when every part in it was found whole}


def _file_stamp(path):
    stat = os.stat(path)
    # On Windows ctime is the creation time. Include SQLite's file change counter.
    # On Unix use inode change time. Closing a second file descriptor there could
    # release SQLite's process-scoped locks on this database.
    change = stat.st_ctime_ns
    if os.name == "nt":
        with open(path, "rb") as source:
            change = source.read(100)
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size, change


def damaged(register):
    """Whether an entry was changed or lost. It matches nothing, so a comparison would miss it in silence.

    The ID of a part is the digest of all its digests, so a lost or changed one shows. Reading them all takes about a second for a million, so a
    file that was found whole is read again only after it changed. What this transaction added to it is always read, and so is a file with a
    write-ahead file beside it: a change that is still in there does not show on the register itself.
    """
    path = register.execute("PRAGMA database_list").fetchone()[2]
    look = _file_stamp(path)  # Before the reading: a change in between makes the next call read again.
    try:
        ahead = os.stat(path + "-wal").st_size > 0
    except FileNotFoundError:
        ahead = False
    if register.total_changes == 0 and not ahead and _sound.get(path) == look:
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


def _study_inputs(db, run_id):
    """Read only inputs kept with the study. Never open a source file for a historical comparison."""
    from . import datasets
    given = loads(db.db.execute("SELECT input FROM runs WHERE id=?", (run_id,)).fetchone()[0])
    if not given.get("rows"):
        return None  # It stopped before it was given any data.
    order = _order(db, run_id)
    provenance = given.get("input_provenance") or {}
    source = provenance.get("observations") or {}
    split = datasets.split_record(db, source["dataset_id"]) if source else None
    session = split["rule"].get("date_column") if split else "date"
    parts = {kind: (given[name], session) for kind, name in
             (("observations", "rows"), ("ledger", "ledger"), ("marks", "marks")) if given.get(name)}
    # Never turn a local edit into a newly trusted look during recovery of an old journal.
    for kind in ("observations", "ledger", "marks"):
        expected = (provenance.get(kind) or {}).get("partition_sha256")
        if expected and (kind not in parts or expected != digest(parts[kind][0])):
            raise ValueError("The saved observations no longer match this partition.")
    return parts, order, source


def _order(db, run_id):
    parent = db.db.execute("SELECT output FROM runs WHERE id=(SELECT parent FROM runs WHERE id=?)", (run_id,)).fetchone()
    return loads(parent[0]) if parent and parent[0] else None


def _closed_inputs(db, run_id):
    """The same for a study that was closed after its look and before it kept its rows: they are a part of its datasets in this folder."""
    from . import datasets
    asked, parts = loads(db.db.execute("SELECT input FROM runs WHERE id=?", (run_id,)).fetchone()[0])["arguments"], {}
    for kind, name in (("observations", "dataset_id"), ("ledger", "ledger_dataset_id"), ("marks", "marks_dataset_id")):
        if asked.get(name):
            split = datasets.split_record(db, asked[name])
            parts[kind] = datasets._partition_rows(db, split["partitions"][asked["partition"]]), split["rule"].get("date_column")
    return parts, _order(db, run_id), None


def _search_inputs(db, path):
    """A prior panel search is evidence only for the training partition named in its checked log."""
    from lab.engine import Ledger, PLAN
    from . import datasets
    folder = _folder(db).resolve()
    if not all((path / name).resolve().is_relative_to(folder) for name in ("ledger.jsonl", "head.json")):
        raise ValueError("The search log is outside this records folder.")
    ledger = Ledger(path)
    # Formula jobs run on a separate synthetic price feed. A damaged attempt
    # still matters for counting tries, but cannot expose a study partition.
    # Recognize the original, linked start record independently of the tail.
    if ledger.path.is_file():
        with ledger.path.open("rb") as source:
            start, following = source.readline(), source.readline()
        if start.endswith(b"\n") and following.endswith(b"\n"):
            header, next_line = loads(start), loads(following)
            if (header.get("kind") == "start" and header.get("seq") == 1 and header.get("prev") == ""
                    and header.get("job_id") == path.name.partition("-")[2] and "study" not in header
                    and header.get("evidence") == "synthetic" and header.get("plan") == PLAN
                    and "training_rows" not in (header.get("inputs") or {})
                    and next_line.get("seq") == 2 and next_line.get("prev") == sha256(start[:-1].removesuffix(b"\r")).hexdigest()):
                return None
    entries = ledger.read()
    if not entries:
        return None
    first = entries[0]
    if first["job_id"] != path.name.partition("-")[2]:
        raise ValueError("Wrong job folder.")
    study, inputs = first.get("study"), first.get("inputs") or {}
    if not study:
        if "training_rows" in inputs:
            raise ValueError("The search has training observations but lost its study.")
        return None
    name = study["dataset_id"]
    # A declaration of attempts may name the dataset without ever opening
    # it. Only a job with a training split or evaluated output can add rows.
    if (set(study) == {"dataset_id"} and inputs == {"study": name}
            and all(item.get("kind") == "attempt" for item in entries[1:])):
        return None
    split = datasets.split_record(db, name)
    saved = split["partitions"]["training"]
    if (not all(saved[field] == study["partition"][field] for field in ("partition_id", "sha256"))
            or "training_rows" in inputs and inputs["training_rows"] != saved["sha256"]):
        raise ValueError("The training rows no longer agree with the search.")
    rows = datasets._partition_rows(db, saved)
    return {"observations": (rows, split["rule"]["date_column"])}, {"analysis_method": study["method"]}, {"dataset_id": name}


# Never cache the rows. The key binds both the original register entry and all current inputs.
# A changed journal cannot inherit the verdict of an earlier one with the same run ID.
_explained, _cache_lock = OrderedDict(), Lock()


def _explain(register, marker, parts, order):
    part = marker[0]
    with _cache_lock:
        if marker in _explained:
            return _explained[marker]
    recorded = {row[0] for row in register.execute("SELECT digest FROM seen WHERE part=?", (part,))}
    rows = {_key(kind, sorted(map(_row, given))) for kind, (given, _) in parts.items() if kind != "observations"} | set(map(_row, parts["observations"][0]))
    if not rows <= recorded or _key("part", sorted(recorded)) != part:
        return None
    # Rebuild the current evidence explicitly. The writer may have used an older digest format.
    profit = _profit(parts)[0]
    known = _original_keys(parts, order)[0] | profit
    if not (recorded <= known or recorded <= known | _original_keys(parts)[0]):
        return None
    # Include the day, event and window digests earlier search writers omitted.
    # Keep the amounts, active days and chance controls together in one part.
    extra = frozenset((known - recorded) | profit)
    if len(extra) <= 10000:
        with _cache_lock:
            _explained[marker] = extra
            if len(_explained) > 32:
                _explained.popitem(last=False)
    return extra


def _older(register, db, prepared=None, *, searches_only=False):
    """({look: (its part, its digests as recorded today)}, the looks that stay open) for looks that do not say which trades and days they held.

    Versions recorded different digests of the same rows. So a look is explained by the rows that its study still holds in this folder when they
    account for all of it: every row is in it, and nothing in it comes from elsewhere. Rows that are lost, changed or in another folder explain nothing.
    A search never has a ledger or marks. No old entry is changed.
    """
    records = register.execute("SELECT look, part, status FROM looks WHERE typeof(look)='text' AND part!=?", (_NO_ROWS,)).fetchall()
    markers = {tag: {row[0] for row in register.execute("SELECT part FROM seen WHERE digest=?", (tag,))}
               for tag in (_PROFILE, _WITHOUT_PROFIT, _PROFIT_ROWS)}
    done = {status for _, part, status in records if part in markers[_PROFILE]}
    pending = {look: part for look, part, status in records if isinstance(status, str) and len(status) != 64 and
               part not in markers[_PROFILE] and look not in done}
    if not pending:
        return {}, {}
    accounted = markers[_PROFIT_ROWS] | markers[_WITHOUT_PROFIT]
    explained = {status for _, part, status in records if part in accounted}
    left = {look: part for look, part in pending.items() if part not in accounted and look not in explained}
    found = {}
    for look, run_id in _own_looks(db, searches_only=searches_only) if db is not None else ():
        if look not in pending:
            continue
        try:
            part = pending[look]
            if isinstance(run_id, Path):
                inputs = _search_inputs(db, run_id)
                if not inputs:  # Closed between reserving the training look and writing the job.
                    if look in left:
                        found[look] = left.pop(look), {_WITHOUT_PROFIT}
                    continue
            elif part in markers[_WITHOUT_PROFIT]:
                continue
            else:
                inputs = _study_inputs(db, run_id) or _closed_inputs(db, run_id)
            marker = (part, digest(inputs[:2]))
            extra = (prepared or {}).get(marker) or _explain(register, marker, *inputs[:2])
            if extra:
                if prepared is not None:
                    prepared[marker] = extra
                found[look] = part, extra
                left.pop(look, None)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            continue
    return found, {} if searches_only else left


def _own_looks(db, *, searches_only=False):
    """(look, run ID or job folder) of everything in this records folder that can stand in a register."""
    if not searches_only:
        for run_id, in db.db.execute("SELECT id FROM runs WHERE action='study' ORDER BY rowid").fetchall():
            yield _key("look", run_id), run_id
    for path in (_folder(db) / "research").glob("*/*-*"):
        if path.is_dir():
            yield _key("look", search_look(path.name.partition("-")[2])), path


def _complete(register, db, prepared=None):
    """Record what older looks of this folder held, so that every other folder can compare with it. Return how many."""
    found, _ = _older(register, db, prepared)
    for look, (_, digests) in found.items():
        role, data = register.execute("SELECT role, data FROM looks WHERE look=?", (look,)).fetchone()
        later = _key("later", look)
        if register.execute("SELECT 1 FROM looks WHERE look=?", (later,)).fetchone():
            later = _key("lineage-084", look)
        _add(register, later, role, data, digests, look)
    return len(found)


def _prepare(db):
    """Derive old digests before asking SQLite for the writer lock.

    _complete checks the current inputs and register entry again under the lock.
    The preparation is optional, with no side effects on disk.
    """
    path, _ = _location(db)
    prepared = {}
    if path.is_file():
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.25)) as register:
                if _format(register) in (FORMAT, PROFIT_FORMAT):
                    _older(register, db, prepared)
        except (OSError, sqlite3.Error):
            pass  # The actual write below supplies the definite result and its error.
    return prepared


def _catch_up(register, db, current, *, include_local=True):
    """Add looks made before this register was in use: by an older Jarvis, or while only the local one was configured.

    Return whether an earlier study could not be read, which leaves every freshness claim unproven.
    """
    from . import history
    known = {look: (role, data, part) for look, role, data, part in register.execute("SELECT look,role,data,part FROM looks")}
    before = history._position(register)[0]
    prior = []
    _, unreadable, looks = _kept_before(db, known, prior) if include_local else (True, False, [])
    history.reconciled_imports(register, prior)
    for entry, digests in looks:
        known[entry[0]] = entry[1:4]
        register.execute("INSERT INTO looks(look,role,data,part,status) VALUES (?,?,?,?,?)", entry)
        register.executemany("INSERT OR IGNORE INTO seen VALUES (?,?)", digests)
    if looks:
        with closing(sqlite3.connect((_folder(db) / FILE).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as local:
            if local.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_receipts'").fetchone():
                for look, source in local.execute("SELECT look, source FROM study_receipts"):
                    if look in known and _receipt(register, look, source, True) != "matched":
                        raise Unavailable("The two registers disagree on this study's original result. Restore the current records before retrying.")
    reserved = _key("look", current) if current is not None else None
    _reconcile_local(register, db)
    shared_studies = None
    for look, run_id in _own_looks(db):
        if look in known or look == reserved:
            continue
        try:
            inputs = _search_inputs(db, run_id) if isinstance(run_id, Path) else _study_inputs(db, run_id)
            if not inputs:
                continue
            parts, order, source = inputs
            stored = _keys(parts, order)[0]
            # A saved study can prove a repeat. It cannot vouch for all the
            # other writers on its missing shared register. Keep this distinction
            # in the look itself so merge, restart and enrollment preserve it.
            if shared_studies is None:
                shared_studies = set(_shared_studies(db))
            status = INCOMPLETE_SHARED if look in shared_studies else "local import"
            _add(register, look, _side(source.get("role", "training")), data_key(db, source.get("dataset_id")), stored, status)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            unreadable = True
    history.imported(register, before)
    return unreadable


def _usable(register):
    """(whether it is a register that this version can read, whether something in it is damaged)."""
    try:
        return (True, damaged(register)) if _format(register) in (FORMAT, PROFIT_FORMAT) else (False, True)
    except sqlite3.DatabaseError:
        return False, True


def _kept_before(db, known=None, matched=None):
    """(whether it can be read, whether something in it is damaged, its sound looks that are not ``known``) of the register that this folder kept before the shared one."""
    path, local = _location(db)[0], _folder(db) / FILE
    if not local.is_file() or path.is_file() and local.samefile(path):
        return True, False, []
    try:
        with closing(sqlite3.connect(local.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as earlier:
            from . import history
            if _format(earlier) == history.RETIRED:
                return (True, False, []) if history.retired_here(earlier, db) else (False, True, [])
            # A damaged look must not enter the shared register: nothing can be removed there, so it would count against everybody for good.
            # Without it only this journal calls nothing new, until its own register is restored.
            usable, harmed = _usable(earlier)
            if known is None and harmed:
                known = ()  # Only reading it all shows whether the rest of a damaged file can be read.
            looks = earlier.execute("SELECT look,role,data,part,status FROM looks ORDER BY seq").fetchall() if usable and known is not None else ()
            if isinstance(known, dict) and any(entry[0] in known and known[entry[0]] != entry[1:4] for entry in looks):
                harmed = True
            if not harmed and matched is not None:
                matched.extend(entry[0] for entry in looks if entry[0] in known)
            return usable, harmed, [(entry, earlier.execute("SELECT digest, part FROM seen WHERE part=?", (entry[3],)).fetchall())
                                    for entry in looks if entry[0] not in known and (not harmed or _sound_look(earlier, *entry[:4]))]
    except (sqlite3.Error, OSError):
        return False, True, []


def _require_own(db):
    """No holdout counts as new while the register that this folder kept before cannot be read. A training study needs the shared one only: it takes its look."""
    if not _kept_before(db)[0]:
        raise Unavailable(f"The exposure register {FILE} in the state folder cannot be read, so its earlier looks cannot be added to the shared register. "
                          "No holdout is opened without them. It is damaged, in use, another kind of file or from another version. Try again, or restore that file from a backup.")


def _side(role):
    """The data of a confirmation is held out like a holdout, and the register has two words only."""
    return "holdout" if role == "confirmation" else role


def confirmation_register(db):
    """Check shared history for an unfinished import before inspecting any proposed rows."""
    path, shared = _location(db)
    if not path.is_file():
        return shared, False
    with _reading(path, db=db) as register:
        return shared, _incomplete_shared(register)


def used(db, names):
    """How often the holdout of these datasets was used, by their data alone, and whether the register is shared. It changes nothing.

    Returns (times, shared). Raises ``Unavailable`` when the register cannot be read, because then nothing shows that it is new.
    """
    path, shared = _location(db)
    if not path.is_file():
        return 0, shared
    with _reading(path, db=db) as register:
        return sum(register.execute(f"SELECT count(*) FROM looks WHERE {_LOOK} AND role='holdout' AND data=? AND data!=''", (data_key(db, name),)).fetchone()[0] for name in names), shared


@contextmanager
def _reading(path, without="No holdout is opened without it.", db=None):
    """The register for reading only, if every part of it is whole."""
    from . import history
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as register:
            if history.attach(register, path, writing=False, db=db):
                register.execute("BEGIN")
                history.verify(register, db)
            elif _format(register) in (history.ACTIVE, history.WITNESS, history.RETIRED):
                history.stop("This register uses a managed history. Reconnect the active register and its JARVIS_EXPOSURE_AUTHORITY.")
            elif _format(register) not in (FORMAT, PROFIT_FORMAT) or damaged(register):
                raise Unavailable(f"The exposure register is damaged, another kind of file or from another version. {without} Restore it from a backup.")
            elif db is not None and history.ordinary_attach(register, path, db, _location(db)[1]):
                register.execute("BEGIN")
                history.ordinary_check(register, db)
            yield register
    except (sqlite3.Error, OSError):
        raise Unavailable(f"The exposure register cannot be read. {without} Correct the file or its permissions, then try again.") from None


def looked(db, run_id):
    """Whether a study recorded its look: from then on it may have been given its rows. Raises ``Unavailable`` if the register cannot say."""
    path, _ = _location(db)
    if not path.is_file():
        return False
    with _reading(path, "So nothing shows whether this study was given its rows.", db) as register:
        return register.execute("SELECT 1 FROM looks WHERE look=?", (_key("look", run_id),)).fetchone() is not None


def accounting(db, run_id):
    """Whether this recorded study has a look here. A read never creates or changes a register."""
    try:
        if looked(db, run_id):
            return "registered", "This study has a look in the selected exposure register."
        return ("unregistered", "This study has no look in the selected register. Other folders may still count the data as new. "
                "Run add-looks once for this records folder with the shared register selected.")
    except (Unavailable, OSError, sqlite3.Error, TypeError, AttributeError):
        return "unknown", "This study's look could not be checked. Restore the exposure register or reconnect it and try again."


def _receipts(register, schema="main"):
    register.execute(f"CREATE TABLE IF NOT EXISTS {schema}.study_receipts (look TEXT PRIMARY KEY, source TEXT NOT NULL) WITHOUT ROWID")
    for action in ("DELETE", "UPDATE"):
        register.execute(f"CREATE TRIGGER IF NOT EXISTS {schema}.study_receipts_{action.lower()} BEFORE {action} ON study_receipts "
                         "BEGIN SELECT RAISE(ABORT, 'Study receipts are append-only.'); END")


def _receipt(register, look, source, save=False):
    if not register.execute("SELECT 1 FROM looks WHERE look=?", (look,)).fetchone():
        return "missing"
    if save:
        _receipts(register)
    elif not register.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_receipts'").fetchone():
        return "missing"
    if save:
        register.execute("INSERT OR IGNORE INTO study_receipts VALUES (?,?)", (look, source))
    row = register.execute("SELECT source FROM study_receipts WHERE look=?", (look,)).fetchone()
    return "missing" if not row else "matched" if row[0] == source else "changed"


HISTORY_SCOPE = ("Independence was checked only against the selected register. "
                 "Earlier use in missing or separate histories cannot be ruled out.")
REVIEW = {
    "incomplete_history": NOTES["incomplete_shared"],
    "overlap": "Records supplied later contain the same observations in a separate history. This holdout cannot establish independence.",
    "uncertain_history": "The restored history cannot establish that this holdout was independent. Treat the result as exploratory.",
    "anchor_missing": "This study used a history anchor. Reconnect the independently retained reference.",
    "anchor_damaged": "The saved scope of this validation is unreadable. Restore the original decision before relying on it.",
}


def history_check(look, receipt="matched"):
    """One decision about independence only. A good history cannot certify the calculation."""
    from . import history
    look = look if isinstance(look, dict) else {}
    freshness, checked_against = look.get("holdout_freshness"), look.get("checked_against")
    shared = checked_against == "shared register"
    if receipt in ("overlap", "changed") or freshness == "repeated":
        status = "invalid"
        message = REVIEW.get(receipt, "The original evidence changed." if receipt == "changed" else
                             "An earlier study used these observations. Treat the result as exploratory.")
    elif receipt != "matched" or freshness != "fresh" or not shared:
        status = "uncertain"
        message = REVIEW.get(receipt, "The available history cannot establish independence. Reconcile the original records.")
    else:
        status, message = "verified", HISTORY_SCOPE
    scope = "selected_register" if shared else "journal" if checked_against == "this journal only" else "unknown"
    return {"status": status, "scope": scope, "anchor_supplied": history.ANCHOR in os.environ,
            "statement": message}


def _history_review(c, db, run_id, look):
    """Check a saved freshness claim against imports it could not have seen.

    Imports are contiguous. A result imported in a batch also needs checking
    against the destination as it stood immediately before that batch. Its own
    study and later uses within the same history cannot count against it.
    """
    from . import history
    row = c.execute("SELECT seq,status FROM main.looks WHERE look=? AND role='holdout' "
                    "AND status IN ('fresh','earlier','local import',?)", (look, INCOMPLETE_SHARED)).fetchone()
    if not row:
        return None
    if row[1] != "fresh":
        # For a reconstructed reservation the disposition lives in the study.
        run = db.get(run_id)
        if not any(((run.get(side) or {}).get("exposure") or {}).get("holdout_freshness") == "fresh"
                   for side in ("input", "output")):
            return None
    if _incomplete_shared(c):
        return "incomplete_history"
    earlier = history._earlier_ordinary(c)
    if not earlier and not history._exists(c, "main", "import_ranges"):
        return None
    seq = int(row[0])
    if earlier:
        # An old ordinary register has no import order yet. A read cannot
        # enroll a journal or turn unexplained use into proof of independence.
        independent = f"l.seq<>{seq} AND l.role='holdout' AND l.status='fresh'"
    else:
        cutoff = int(c.execute("SELECT coalesce(max(first),1) FROM main.import_ranges WHERE ? BETWEEN first AND last",
                               (seq,)).fetchone()[0])
        independent = (f"l.seq<{cutoff} OR EXISTS (SELECT 1 FROM main.import_ranges i "
                       f"WHERE i.first>{seq} AND l.seq BETWEEN i.first AND i.last)")
    unknown = None
    migrated = (history._exists(c, "main", "prior_origins") and
                c.execute("SELECT 1 FROM main.prior_origins WHERE seq=?", (seq,)).fetchone())
    if migrated:
        # In an already consolidated register, sequence alone does not tell
        # which training records the holdout writer could see. A later repeat
        # within the same register leaves the first-use claim intact.
        origins = (f"SELECT 1 FROM main.prior_origins a,main.prior_origins b "
                   f"WHERE a.seq={seq} AND b.seq=l.seq AND b.seq<>a.seq")
        independent += (f" OR EXISTS ({origins} AND (a.token<>b.token OR "
                        "(l.role='holdout' AND l.status='fresh')))")
        unknown = f"l.role='training' AND EXISTS ({origins} AND (a.token IS NULL OR b.token IS NULL))"
    elif earlier:
        unknown = "l.role='training'"
    elif cutoff == 1 and not c.execute("SELECT 1 FROM main.import_ranges WHERE first>?", (seq,)).fetchone():
        return None
    try:
        saved = _study_inputs(db, run_id)
        if not saved:
            return "uncertain_history"
        parts, order, source = saved
        data, keys = data_key(db, source.get("dataset_id")), _keys(parts, order)
        for selection, result in ((independent, "overlap"), (unknown, "uncertain_history")):
            if not selection:
                continue
            # Reuse the ordinary comparison on private, read-only views.
            c.execute(f"CREATE TEMP VIEW looks AS SELECT * FROM main.looks l WHERE {selection}")
            c.execute("CREATE TEMP VIEW seen AS SELECT * FROM main.seen WHERE part IN (SELECT part FROM temp.looks)")
            try:
                freshness = _compared(c, True, data, "holdout", keys, False, db)["holdout_freshness"]
                if freshness != "fresh":
                    return result if freshness == "repeated" else "uncertain_history"
            finally:
                c.execute("DROP VIEW temp.seen")
                c.execute("DROP VIEW temp.looks")
        return None
    except (ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError):
        return "uncertain_history"


def anchor_missing(record):
    look = record.get("exposure", record.get("history_check", record))
    if not isinstance(look, dict) or not look.get("anchor_required"):
        return False
    from . import history
    return history.ANCHOR not in os.environ


def check_opening(db, stored):
    """Check before releasing a frozen partition. The reservation repeats this under its write lock."""
    from . import history
    if stored and anchor_missing(stored):
        raise Unavailable(REVIEW["anchor_missing"])
    if history.ANCHOR in os.environ:
        used(db, ())


def _active_receipt(register, db, run_id, look, proof):
    value = _receipt(register, look, proof)
    if value == "changed":
        return value
    return _history_review(register, db, run_id, look) or value


def _attestation(db, run_id, source_sha256, save, *, current=False):
    if not isinstance(source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        return "unknown"
    try:
        path, _ = _location(db)
        if not path.is_file():
            return "unknown" if save else "missing"
        look = _key("look", run_id)
        if save:
            with _register(db) as (register, _):
                return _receipt(register, look, source_sha256, True)
        with _reading(path, db=db) as register:
            return _active_receipt(register, db, run_id, look, source_sha256) if current else _receipt(register, look, source_sha256)
    except (Unavailable, OSError, sqlite3.Error, TypeError, AttributeError):
        return "unknown"


def attest(db, run_id, source_sha256):
    """Store one immutable digest per registered look. Idempotent for the same study and facts."""
    return _attestation(db, run_id, source_sha256, True)


def attestation(db, run_id, source_sha256, *, current=False):
    """Compare without writing. An older result can predate the introduction of a receipt."""
    return _attestation(db, run_id, source_sha256, False, current=current)


def local_original(db, run, proof):
    """Read the original local receipt before an ordinary shared register first imports it.

    This can verify a calculation. It does not enlarge the scope of the original look.
    Never substitute a local receipt for a missing shared one.
    """
    from . import history
    stored = (run.get("input") or {}).get("exposure") or {}
    if not isinstance(stored, dict) or stored.get("checked_against") != "this journal only" or history.configured():
        return False
    try:
        path, shared = _location(db)
        own = _folder(db) / FILE
        if not shared or not own.is_file() or path.is_file() and path.samefile(own):
            return False
        with _reading(own) as local:
            return _receipt(local, _key("look", run["id"]), proof) == "matched"
    except (Unavailable, sqlite3.Error, OSError, ValueError, AttributeError):
        return False


def search_look(job_id):
    """The name under which a research job on a dataset stands in the register."""
    return "search:" + job_id


def record_search(db, job_id, identifier, rows, session, method):
    """Record that a research job is given these rows. Its proposers see a number for each formula, so for later work it is a look like any other.

    Call it before any number is returned. A job that is recorded already stays as it is. Raises ``Unavailable`` when it cannot be written.
    """
    from . import history
    look = search_look(job_id)
    path, shared = _location(db)
    if path.is_file():
        name = _key("look", look)
        with _reading(path, "No search on a dataset runs without it.", db) as register:
            recorded = register.execute("SELECT part FROM looks WHERE look=?", (name,)).fetchone()
            token = history.register_id(register) if recorded and shared else None
        if recorded:
            # A stop after the shared commit may have left this journal's receipt unfinished.
            if token:
                history.bind(db, token, name, recorded[0])
            return
    check(db, identifier, "training", {"observations": (rows, session)}, look=look, order={"analysis_method": method})


def check(db, identifier, role, parts, *, look=None, order=None, keys=None):
    """Compare data with every earlier look and, given the study's run ID, record this look before returning.

    The caller must not hand rows to a calculation before this returns. ``keys`` are the ``_keys`` of the same parts, calculated before.
    """
    from . import history
    link = None
    if look is not None and parts and "ledger" in parts:
        profit_identity.require_entries(parts["ledger"][0], plain)
    role, keys, data = _side(role), keys or _keys(parts, order), data_key(db, identifier)
    if role == "holdout":
        _require_own(db)
    prepared = _prepare(db) if look is not None or role == "holdout" and _WITH_PROFIT in keys[0] else {}
    with _register(db) as (register, shared):
        unreadable = _catch_up(register, db, look) or role == "holdout" and damaged(register)
        if look is not None and not unreadable:
            _complete(register, db, prepared)
        found = _compared(register, shared, data, role, keys, unreadable, db, prepared)
        if shared and role == "holdout" and history.ANCHOR in os.environ:
            found["anchor_required"] = True
        if look is not None:
            name = _key("look", look)
            _add(register, name, role, data, keys[0], found["holdout_freshness"] if role == "holdout" else "training")
            if shared and (token := history.register_id(register)):
                link = (token, name, register.execute("SELECT part FROM looks WHERE look=?", (name,)).fetchone()[0])
    if link:
        try:
            history.bind(db, *link)
        except sqlite3.Error:
            raise Unavailable("The journal could not retain the shared register identity. No holdout is opened without it. Restore access and try again.") from None
    return found


def _compared(register, shared, data, role, keys, unreadable, db=None, prepared=None):
    """What the register says about the digests ``keys`` of some data."""
    stored, same, maybe, identified, (own, moved, soft, runs, where, *days) = keys
    older, left = (_older(register, db, prepared, searches_only=_WITH_PROFIT not in stored) if role == "holdout" else ({}, {}))
    given = {"data": data, "same": json.dumps(sorted(same)), "maybe": json.dumps(sorted(maybe)),
             "older": json.dumps([part for part, digests in older.values() if same & digests])}
    match = "(part IN (SELECT part FROM seen WHERE digest IN (SELECT value FROM json_each(:{}))) OR part IN (SELECT value FROM json_each(:older)))"

    def count(where):
        return register.execute(f"SELECT COUNT(DISTINCT CASE WHEN {_LOOK} THEN look ELSE status END) FROM looks WHERE {where}", given).fetchone()[0]

    this_data = "(data=:data AND data!='')"
    equal = 0
    looks, held = count(f"{this_data} OR {match.format('same')}"), count(f"{this_data} AND role='holdout'")
    if role == "holdout":
        held = count(f"{this_data} AND role='holdout' OR {match.format('same')}")
        near = set() if held else {part for part, in register.execute("SELECT part FROM seen WHERE digest IN (SELECT value FROM json_each(?))",
                                                                     (json.dumps(sorted(maybe | runs)),))}
        beyond, equal = (set(), 0) if held else _measured_alike(register, soft)
        alike = set() if held else profit_identity.overlaps(register, days, older.values(), ALIKE, ALIKE_TIMES, ALIKE_SHARE, _beyond)
        near |= beyond | alike | (set() if held else _agrees(register, (own, moved)))
        reason = ("repeated" if held else "ambiguous" if near else "missing" if not identified else "unreadable" if unreadable
                  else "incomplete_shared" if _incomplete_shared(register)
                  else "unplaced" if _unplaced(register, data, where) else "profit_history" if left else "fresh")
        if near and all(found == data != "" and role_ == "training" for found, role_, part in register.execute("SELECT data, role, part FROM looks")
                        if part in near):
            reason = "training_rows"
    else:
        reason = "spent" if held else "training"
    note = NOTES["profit_repeat" if reason == "repeated" and _WITH_PROFIT in stored else "profit_days" if reason == "ambiguous" and near == alike else reason]
    if reason == "profit_history":
        note = note.format(older=f"{len(left)} {'study' if len(left) == 1 else 'studies'}")
    return {"holdout_freshness": {"spent": "repeated", "repeated": "repeated", "fresh": "fresh"}.get(reason, "unknown"),
            "earlier_looks_at_this_data": looks, "earlier_looks_at_this_holdout": held, "checked_against": "shared register" if shared else "this journal only",
            "note": note + (EQUAL.format(equal=equal) if reason == "fresh" and equal else "") + ("" if shared else JOURNAL_ONLY)}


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
    prior = _prior_shared(db)
    if prior and (not shared or not path.is_file()):
        _prior_present(None, prior)
    if not path.is_file():
        return {"holdout_freshness": "fresh" if keys[3] else "unknown", "note": NOTES["fresh" if keys[3] else "missing"]}
    with _reading(path, db=db) as register:
        _prior_present(register, prior)
        return _compared(register, shared, data_key(db, identifier), "holdout", keys, False, db)


def add_earlier(state):
    """Add the looks of one records folder to the shared register, so that every other folder knows of them."""
    from . import history
    from .store import Journal
    links, token = [], None
    db = Journal.reader(state)
    try:
        _require_own(db)
        prepared = _prepare(db)
        with _register(db, reconcile=True) as (register, shared):
            if not shared:
                raise Unavailable("Set JARVIS_EXPOSURE_FILE to one file outside every records folder first.")
            before = register.execute("SELECT count(*) FROM looks").fetchone()[0]
            unreadable = _catch_up(register, db, None)
            added = register.execute("SELECT count(*) FROM looks").fetchone()[0] - before
            completed = _complete(register, db, prepared)
            mine = {look for look, _ in _own_looks(db)}
            left = _older(register, db, prepared)[1].keys() & mine
            _prior_present(register, _prior_shared(db))
            incomplete = _incomplete_shared(register)
            if not history.configured() and not unreadable and not left and not incomplete:
                token = history._identity(register)
                links = register.execute("SELECT look,part FROM looks WHERE look IN (SELECT value FROM json_each(?)) ORDER BY seq",
                                         (json.dumps(sorted(mine)),)).fetchall()
    finally:
        db.db.close()
    history.bind_import(state, token, links)
    if incomplete:
        return {"added": added, **({"completed": completed} if completed else {}),
                "complete": not unreadable and not left, "shared_history_complete": False,
                "note": NOTES["incomplete_shared"]}
    return {"added": added, **({"completed": completed} if completed else {}), "complete": not unreadable and not left,
            "note": "An earlier study or look of this folder cannot be read, so it is not in the shared register. Other folders cannot know of it." if unreadable else
                    f"The rows of {len(left)} older {'study' if len(left) == 1 else 'studies'} of this folder are no longer what the register recorded. New studies with a ledger or daily marks stay unknown." if left else
                    "Every look of this folder is in the shared register now."}


def for_training(said):
    """The refusal of a register in the words of a training study. It stops as well: with a look on no record its data could count as new later."""
    return (str(said).replace("No holdout is opened", "No study is run") +
            " If the register is damaged or gone, put its backup back. No row of the data is used before that, and the same study can run after it.")


def unknown(problem):
    """The same fields when the register cannot be used, for a question ahead of a study."""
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

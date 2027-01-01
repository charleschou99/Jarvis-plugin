"""What the two panel methods share: reading rows into periods, and describing a series with one number per period.

A panel has one row per instrument and period. The independent unit is the period, never the row: instruments of one period
share that period's news, so ten times as many instruments are not ten times as much evidence.

Standard error and t. The plain one takes the periods as independent. The careful one is the larger of the plain one and that of
Newey and West (1987): the variance of the mean is (g0 + 2 * sum over l = 1..L of (1 - l / (L + 1)) * g_l) / (n - 1), with the
autocovariances g_l = sum over t of (x_t - mean) * (x_(t-l) - mean) / n. The lag is fixed before any data is seen and never
searched: L = 4 * (n / 100) ^ (2 / 9), rounded down (Newey and West, 1994), at least 2 * (w - 1) when w outcome windows are open at
once, and at most n - 1. An estimate from so few periods is itself uncertain, so its t distribution has 1.5 * n / (L + 1) degrees of
freedom, rounded down and at most n - 1 (the equivalent degrees of freedom of these weights). Known limit: it is still too optimistic
when periods depend strongly on each other. With an autocorrelation of 0.4 or with outcome windows that overlap, the 95% interval misses
the true mean in about 10% of samples instead of 5% (up to 13% with few periods). behavior_tests/test_panels.py measures it.

Bets. A book that never changes is one decision that was observed many times. Its periods can still be independent draws of the
return, so the t-statistic is not wrong, but they say nothing about the skill of choosing: any other fixed book that did well in
these years would look the same. ``concentration`` counts decisions:

    effective_bets = sum over periods of the share of the book that was not held in the same direction in the period before

The first book counts 1, a book held unchanged adds 0, one that is replaced or reversed as a whole adds 1, and a period without
positions adds 0. So a book that never changes is 1 bet and one renewed in each period is n bets. It counts decisions over
time only. It cannot see that different instruments move together, or that every book is the same idea under other names, so it is
never too low for those reasons and often too high.
"""
from bisect import bisect_right
from datetime import date, datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from fractions import Fraction
import math

from . import validity
from .store import coded
from .datasets import session_date
from .study import number as _finite

DIGITS, WORK = 28, 60
LARGEST = 40  # Powers of ten.
LAG_RULE = "Newey-West with lag 4 * (n / 100) ^ (2 / 9), rounded down, at least 2 * (open windows - 1), and never below the plain standard error"


# --- Numbers ------------------------------------------------------------------------------------

def exact():
    """Arithmetic that does not depend on what the caller has set."""
    return localcontext(Context(prec=WORK, rounding=ROUND_HALF_EVEN))


def number(value):
    """A finite number from a cell. One cell such as 1e999999 would keep exact arithmetic busy for hours."""
    found = _finite(value)
    if found and abs(found.adjusted()) > LARGEST:
        raise coded("number_out_of_range", "A number in this data is far too large or too small to be a return, a cost or a score. Correct the file and register it as a new version.")
    return found


def decimal(value):
    return Decimal(value.numerator) / Decimal(value.denominator) if isinstance(value, Fraction) else Decimal(value)


def text(value):
    """A number as plain decimal text with 28 significant digits. None stays None: it means that there is no such number."""
    if value is None:
        return None
    with exact():
        value = decimal(value)
    with localcontext(Context(prec=DIGITS, rounding=ROUND_HALF_EVEN)):
        value = (+value).normalize()
    return format(value, "f") if value else "0"


def _share_inside(t, degrees):
    """The probability that a t variable lies between -t and t (Abramowitz and Stegun 26.7.3 and 26.7.4)."""
    angle = math.atan(t / math.sqrt(degrees))
    square, odd = math.cos(angle) ** 2, degrees % 2
    term = math.cos(angle) if odd else 1.0
    total = term if degrees > 1 else 0.0
    for step in range(3 if odd else 2, degrees - 1, 2):
        term *= square * (step - 1) / step
        total += term
    inside = math.sin(angle) * total
    return 2 / math.pi * (angle + inside) if odd else inside


def critical(degrees):
    """The two-sided 5% limit of the t distribution. Four decimals, so that every machine gives the same text."""
    low, high = 0.0, 20.0
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if _share_inside(middle, degrees) < 0.95 else (low, middle)
    return Decimal(f"{high:.4f}")


def _lag(count):
    """4 * (n / 100) ^ (2 / 9), rounded down. In whole numbers, because a power in floating point can fall on either side of one."""
    lag = 0
    while (lag + 1) ** 9 * 100 ** 2 <= 4 ** 9 * count ** 2:
        lag += 1
    return lag


def freedom(count, open_windows=1):
    """(lag, degrees of freedom) of the careful standard error for so many periods."""
    lag = min(max(_lag(count), 2 * (open_windows - 1)), count - 1)
    return lag, max(1, min(count - 1, 3 * count // (2 * (lag + 1))))


def describe(values, open_windows=1):
    """Mean, spread, both t-statistics and the interval of one number per period. What cannot be computed is None."""
    count = len(values)
    with exact():
        # Equal allocations can be recurring fractions. Centre those payments
        # before Decimal conversion so an exact cancellation stays zero.
        if isinstance(values[0], Fraction):
            centre = sum(values) / count
            mean = decimal(centre)
            apart = [decimal(value - centre) for value in values]
        else:
            values = [decimal(value) for value in values]
            mean = sum(values) / count
            apart = [value - mean for value in values]
        found = {"n": count, "mean": mean, **dict.fromkeys(("standard_deviation", "t_statistic", "t_statistic_careful", "interval_95", "newey_west_lag", "degrees_of_freedom"))}
        if count < 2:
            return found
        spread = sum(one * one for one in apart) if min(values) != max(values) else Decimal(0)
        lag, degrees = freedom(count, open_windows)
        found.update(standard_deviation=(spread / (count - 1)).sqrt(), newey_west_lag=lag, degrees_of_freedom=degrees)
        if not spread:
            return found  # Every period gave the same number. A ratio to a spread of 0 means nothing.
        plain = spread / count / (count - 1)
        shared = sum((1 - Decimal(step) / (lag + 1)) * sum(a * b for a, b in zip(apart[step:], apart)) for step in range(1, lag + 1))
        careful = max(plain, (spread + 2 * shared) / count / (count - 1)).sqrt()
        reach = critical(degrees) * careful
        found.update(t_statistic=mean / plain.sqrt(), t_statistic_careful=mean / careful, interval_95=[mean - reach, mean + reach])
        return found


def drawdown(values):
    """The deepest fall of the running sum below its earlier highest point, starting at 0. Stakes are constant, nothing compounds."""
    with exact():
        total = peak = worst = Decimal(0)
        for value in values:
            total += decimal(value)
            peak = max(peak, total)
            worst = max(worst, peak - total)
        return worst


def concentration(books, limit=None):
    """How many different decisions the books hold. ``books`` has {instrument: weight as a Fraction} for each period, in order.

    ``limit`` is the number of periods whose windows do not overlap: there cannot be more independent bets than that.
    """
    before, bets, seen, held = {}, Fraction(0), {}, {}
    for book in books:
        gross = sum(map(abs, book.values()))
        if gross:
            kept = sum(min(abs(weight), abs(before.get(name, 0))) for name, weight in book.items() if weight * before.get(name, 0) > 0)
            bets += 1 - kept / gross
        shape = tuple(sorted((name, weight > 0) for name, weight in book.items() if weight))
        seen[shape] = seen.get(shape, 0) + 1
        for name, weight in book.items():
            held[name] = held.get(name, 0) + abs(weight)
        before = book
    total = sum(held.values())
    return {"distinct_books": len(seen), "largest_share_of_gross_exposure": text(max(held.values()) / total) if total else None,
            "periods_with_same_book_share": text(Fraction(max(seen.values()), len(books))),
            "effective_bets": text(bets if limit is None else min(bets, limit))}


# --- Rows ---------------------------------------------------------------------------------------

def moment(value):
    """(day, time or None). The message never quotes the value."""
    try:
        found = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
        # Newer versions of Python read more forms, such as 24:00 for the next day. The same file must mean the same everywhere.
        if value[:10] == found.isoformat()[:10]:
            return (found, None) if len(value) == 10 else (found.date(), found)
    except (TypeError, ValueError):
        pass
    raise coded("time_invalid", "A decision, availability, entry or exit in this data is not a valid date or time. Write 2025-01-31 or "
                                "2025-01-31T16:00:00+00:00, correct the file and register it as a new version.")


def later(first, second):
    """Whether one moment is after another. Without a time on both sides only another calendar day shows it."""
    (day, at), (other_day, other_at) = first, second
    if at and other_at and (at.tzinfo is None) == (other_at.tzinfo is None):
        return at > other_at
    return day > other_day


def scores(rows, method, language):
    """The score of every row, or None where it has none, and how many first periods a formula needs before it has a value.

    ``language`` gives ``lab/panel_formula.py``. The recipe imports it, because only what a recipe imports is archived with a study.
    """
    rule = method["score"]
    if rule["kind"] == "column":
        return [number(row[rule["column"]]) if row[rule["column"]].strip() else None for row in rows], 0
    panel_formula = language()
    found = panel_formula.evaluate(rule["formula"], rows, method)
    return [found[position] for position in range(1, len(rows) + 1)], panel_formula.lookback(rule["formula"], method["score_inputs"])


def periods(rows, method, columns, language):
    """The panel as a list of periods in the order of their exits, after every check of its form.

    ``columns`` maps "entry" and "exit" to the names of those columns. Returns (periods, facts). A period is
    {"exit", "entry", "rows": {instrument: row}, "scores": {instrument: Decimal}}. A date that comes too late does not stop
    the calculation: it is counted in ``facts["timing"]``, and the fixed checks block the holdout for it.
    """
    if not rows:
        raise coded("no_rows", "A panel method needs at least one row.")
    found, warm = scores(rows, method, language)
    grouped, late = {}, {"scores_known_after_the_decision": 0, "decisions_after_the_entry": 0}
    for row, score in zip(rows, found):
        name, end = row[method["instrument_column"]].strip(), row[columns["exit"]].strip()
        session_date(end)
        decided, entered = row[method["decision_column"]].strip(), row[columns["entry"]].strip()
        period = grouped.setdefault(end, {"exit": end, "entry": entered, "decision": decided, "rows": {}, "scores": {}})
        if not name:
            raise coded("not_identified", f"A row of the period that ends on {end} names no instrument.")
        if name in period["rows"]:
            raise coded("duplicate_observation", f"The period that ends on {end} has more than one row for {name}. Every period needs each instrument at most once.")
        if (period["entry"], period["decision"]) != (entered, decided):
            raise coded("periods_inconsistent", f"The rows of the period that ends on {end} do not share one decision and one entry. The instruments of a period "
                                                "are compared with each other, so they need the same dates.")
        if later(moment(entered), moment(end)):
            raise coded("future_data", f"The period that ends on {end} has its entry after its end.")
        late["decisions_after_the_entry"] += later(moment(decided), moment(entered))
        if method.get("available_column"):
            late["scores_known_after_the_decision"] += later(moment(row[method["available_column"]].strip()), moment(decided))
        period["rows"][name] = row
        if score is not None:
            period["scores"][name] = score
    ordered = [grouped[end] for end in sorted(grouped)]
    for before, after in zip(ordered, ordered[1:]):
        if not later(moment(after["entry"]), moment(before["entry"])):
            raise coded("periods_overlap", f"The period that ends on {after['exit']} does not start after the one before it. Each period needs its own entry.")
    # All of them, also those in which the formula has a value already: the search leaves out the same ones, and half a window is another score.
    ordered = ordered[warm:]
    if not ordered:
        raise coded("too_little_data", f"The formula needs {warm} earlier periods, and there are no more than that. Supply more periods or use a shorter window.")
    names = {name for period in ordered for name in period["rows"]}
    missing = 0
    for period in ordered:
        absent = sorted(names - period["scores"].keys())
        missing += len(absent)
        if absent and method.get("allow_missing") is not True:
            why = "no row" if absent[0] not in period["rows"] else "no score"
            raise coded("values_missing", f"{absent[0]} has {why} in the period that ends on {period['exit']}, and {len(absent)} of {len(names)} instruments are missing "
                                          "there. Supply them, or set allow_missing to true if they could not be known or traded at the decision.")
    return ordered, {"timing": {**late, "availability_shown": bool(method.get("available_column"))}, "instruments": len(names),
                     "missing_instrument_periods": missing, "periods_before_the_first_score": warm}


def apart(before, after):
    """Whether nothing was held between two periods: the later one is entered on another day than the earlier one ends.

    The file says when a book was held, from each entry to its exit, and it has no return for the days in between. Which of those were trading
    days no column says. So a weekend is no exception: a book that is held through it ends on the day on which the next period starts.
    """
    return later(moment(after["entry"]), moment(before["exit"]))


def gaps(ordered):
    """How often the panel has days between an exit and the next entry, and the most of them at once, for a method that holds a book."""
    found = [(moment(after["entry"])[0] - moment(before["exit"])[0]).days for before, after in zip(ordered, ordered[1:]) if apart(before, after)]
    return {"count": len(found), "longest_in_days": max(found, default=0)}


def windows(ordered):
    """(the most windows open at once, the most windows that do not overlap)."""
    spans = [{"id": period["exit"], "start": str(moment(period["entry"])[0]), "end": period["exit"]} for period in ordered]
    alone = validity.non_overlapping_count(spans)["non_overlapping"]
    starts, ends = (sorted(span[side] for span in spans) for side in ("start", "end"))
    return max(1, *(bisect_right(starts, at) - bisect_right(ends, at) for at in starts)), alone


def by_year(ordered, values):
    """{year of the exit: the values of its periods}, in order."""
    found = {}
    for period, value in zip(ordered, values):
        found.setdefault(period["exit"][:4], []).append(value)
    return found


def mean(values):
    with exact():
        if isinstance(values[0], Fraction):
            return decimal(sum(values) / len(values))
        return sum(map(decimal, values)) / len(values)


def notes(facts):
    """The limits that follow from the rows themselves, for the result."""
    timing, found = facts["timing"], []
    if late := timing["scores_known_after_the_decision"]:
        found.append(f"FUTURE DATA: {late} rows have a score that was known only after the decision. Nobody could have acted on it, so nothing may rely on this result.")
    if late := timing["decisions_after_the_entry"]:
        found.append(f"FUTURE DATA: {late} rows have their decision after the entry. Nothing may rely on this result.")
    if not timing["availability_shown"]:
        found.append("No column says when the score was known, so this calculation cannot show that it was known at the decision.")
    if missing := facts["missing_instrument_periods"]:
        found.append(f"{missing} instrument periods have no row or no score and were left out. If something is missing because of what happened later, such as a "
                     "bankruptcy, the result is too good.")
    if early := facts["periods_before_the_first_score"]:
        found.append(f"The first {early} periods are not counted, because the formula needs so many earlier periods. The holdout loses as many.")
    return found


# --- The parts of a result that both methods name alike -----------------------------------------

def statistics(found):
    bounds = found["interval_95"]
    interval = [text(value) for value in bounds] if bounds else None
    if interval:
        centre = Decimal(text(found["mean"]))
        if not Decimal(interval[0]) < centre < Decimal(interval[1]):
            # Do not print a point as a range. Retain the working precision if
            # the published centre still falls inside those limits.
            interval = [format(value, "f") for value in bounds] if bounds[0] < centre < bounds[1] else None
    return {**{key: text(found[key]) for key in ("standard_deviation", "t_statistic", "t_statistic_careful")},
            "interval_95": interval,
            "newey_west": {"rule": LAG_RULE, "lag": found["newey_west_lag"], "degrees_of_freedom": found["degrees_of_freedom"]}}


def cohorts(years):
    return {year: {"events": len(values), "mean_excess_change": text(mean(values))} for year, values in years.items()}


def shown(value):
    """A number of a result with one decimal, for a sentence."""
    return f"{Decimal(value):.1f}"

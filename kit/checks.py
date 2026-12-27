"""Fixed checks of a study on its training rows, before anybody opens the holdout.

``run(order, rows, result, context=...)`` returns findings. A blocker keeps the holdout shut, a warning is shown. Nothing here reads a
file, a journal or the holdout, and nothing decides about an idea: a check says what is wrong with the evidence and how to repair it.

    {"code": str, "severity": "blocker" | "warning", "statement": str, "fix": str, "evidence": dict}

``context`` holds what the rows cannot show:

    plan           the evidence plan of the brief (kit/plan.py)
    partition      the record of the training partition: ``training_through`` and, if known, ``holdout_observations``, the number of events
                   or periods in the holdout. That number is counted from the split and never from a value
    log            [{"at", "what", "rows_through", "result_seen", "design"}], what really happened before the brief
    register       {"attempts": n}, every attempt Jarvis has on record for this question, this training run included
    capabilities   what the method can reach (kit/scope.capabilities)
    texts          what the assistant told the person
    custody        how the holdout is kept (kit/custody.status). Without it no statement that the holdout is protected can be true
    cost_basis     what the researcher says the costs are, or None
    designs        {"approved": digest, "run": digest} and, if known, ``approved_at``

A key that is absent gives the warning ``not_checked`` that names what was not checked. Something that is there and cannot be read
gives the blocker ``not_checked``: it is never treated as fine.

An awkward study is not a wrong one. High turnover, few instruments, fat tails and a strong effect must pass. So the statistical rules ask
for a large effect and for one that chance does not explain, and stay silent otherwise. ``behavior_tests/fixtures/checks_error_rates.py``
measures how often they miss a planted fault and how often they stop a clean study.
"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import math
import re
from statistics import fmean, median, stdev

from . import datasets, exposure, grades as grades_of, plain_words, power, protection_words, specification, validity
from .cost_words import AMOUNT, SIDE, TRIP, _numeral, _ranges, in_digits, readings, scale, stated_costs
from .plan import above
from .profiles import analysis_method
from .store import coded, digest

BLOCKER, WARNING = "blocker", "warning"
NOT_CHECKED = "not_checked"
CODES = ("future_data", "future_data_suspected", "timing_not_shown", "costs_missing", "costs_wrong", "edge_dies_at_double_cost", "too_little_data",
         "one_bet", "unreported_attempts", "earlier_look", "false_capability", "changed_design", "not_identified", NOT_CHECKED)
PANELS = {"portfolio_rebalance": "portfolio", "prediction_rank": "prediction"}
SHOWN = 10  # Rows, entries and sentences named in one finding. The counts cover the rest.

# A forecast. A rank correlation of 0.05 with the next return is good, 0.1 is excellent and 0.2 is rare. Nothing honest is known above this.
KNOWN_FORECAST = 0.3
KNOWN_EVENT_SIGNAL = 0.5  # Events are chosen because something large happens, so more is left to an honest signal.
CERTAIN = 3.0  # Standard errors between an estimate and the limit it has to pass.
# One stretch of the history. A real signal can be much stronger for some years than on average, and the best of many stretches is looked at.
STRETCH_FORECAST, STRETCH_EVENT_SIGNAL, STRETCH_CERTAIN = 0.5, 0.65, 3.5
FEW_PERIODS, FEW_EVENTS = 12, 30
# One bet.
FEW_BOOKS = 3.0  # Fewer independent books than this in the whole training part are one position with small changes.
FEW_DAYS = 30  # Below this the common movement of one day cannot be estimated, so each day counts once.
CARRIED = 0.2  # What is left of the mean without one instrument or one observation, when that one makes the result.
OUTSTANDING = 3.5  # Standard errors by which one instrument has to stand out from the others.
EXTREME = 12.0  # Robust standard deviations of a single observation that is more than a fat tail.
# One stretch of neighbouring dates, in standard errors of its sum. Set by simulation on honest data: 30 to 3,000 dates, normal, t with 3 degrees and clustered
# volatility, busy days, overlapping and dependent neighbours. Above 4.5 lay 34 of 25,000 results that rested on their best
# stretch, above 5 lay 15 of 25,000.
RUN_LENGTHS = (3, 6, 12, 25, 60)  # Dates in one stretch, never more than a quarter of all.
RUN_NEAR, RUN_FAR = 4.5, 5.0  # From the first a warning, from the second a blocker for a claim to confirm.
RUN_CLIP = 4.0  # Robust standard deviations. One value counts no further, so that a single wild one makes no stretch.
# Costs. A statement is rounded, and an average over rows differs from one over trades.
SAME_COST, SAME_AVERAGE = 0.05, 0.2
TORN = 5  # A mean cost this many times the median comes from rows in another unit.
# The single trades of a portfolio. A trade is free below FREE of the lowest stated cost, and far too cheap below CHEAP, or below CHEAP_OF_AVERAGE of a stated average.
FREE, CHEAP, CHEAP_OF_AVERAGE = 0.02, 0.5, 0.1
FREE_SHARE, CHEAP_SHARE, CHEAP_SHARE_OF_AVERAGE = 0.02, 0.1, 0.25  # More free or far too cheap trades than this block.
MOST_GROUPS = 12  # A column with more different words than this names no groups.
GROUP = 5  # An instrument, a year, a quarter of the periods or a book with at least this many trades blocks when most of them are free or far too cheap.


class Unreadable(ValueError):
    """Something a check needs is there and cannot be read."""
    code = "evidence_incomplete"


class NotEnough(ValueError):
    """A check that has too little to judge, or whose numbers this method does not report."""
    code = "evidence_incomplete"


def _finding(code, severity, statement, fix, **evidence):
    return {"code": code, "severity": severity, "statement": statement, "fix": fix, "evidence": evidence}


def _number(value):
    try:
        found = float(Decimal(str(value).strip()))
    except (InvalidOperation, ValueError):
        found = math.nan
    if isinstance(value, bool) or not math.isfinite(found):
        raise Unreadable("A number in the training rows or in the result is missing or is no number.")
    return found


def _show(value, digits=4):
    return f"{value:.{digits}g}"


# ---------------------------------------------------------------- what the study is

DECISION = ("decision_at", "decision_time", "decision_date", "signal_at", "signal_time", "signal_date")
STARTS = (*(pair[0] for pair in exposure.WINDOWS), "outcome_start")
ENDS = (*(pair[1] for pair in exposure.WINDOWS), "outcome_end")


def study_type(order):
    """event, portfolio or prediction, from the specification or the method."""
    stated = (order["approved"].get("specification") or {}).get("study_type")
    if stated is not None and stated not in ("event", *PANELS.values()):
        raise Unreadable("The specification names an unknown study type.")
    return stated or PANELS.get((analysis_method(order) or {}).get("module"), "event")


def columns(order, rows):
    """{role: column or None} for instrument, decision, entry, exit, outcome, trade_cost, hold_cost, and every column of availability.

    A panel method declares its columns. The columns of an event study are found under the names that kit/datasets.py and kit/exposure.py know.
    A declared column that the rows do not have is an error. ``available`` also lists a known availability column that the method does not
    declare, so that naming another column cannot hide it.
    """
    method, present = analysis_method(order) or {}, list(rows[0])
    known = {}
    for name in present:
        known.setdefault(exposure._name(name), name)

    def declared(*keys):
        return next((method[key] for key in keys if isinstance(method.get(key), str)), None)

    def named(names):
        return next((known[name] for name in names if name in known), None)

    stamp = (order["approved"].get("specification") or {}).get("timestamps") or {}
    panel = study_type(order) != "event"
    found = {
        "instrument": declared("instrument_column") or (None if panel else named(exposure.WHO)),
        "decision": declared("decision_column") or named(DECISION),
        "entry": declared("entry_column", "outcome_start_column") or named(STARTS),
        "exit": declared("exit_column", "session_column", "outcome_end_column") or named(ENDS),
        "outcome": declared("return_column", "outcome_column"),
        "trade_cost": declared("trade_cost_column"), "exit_cost": declared("exit_cost_column"), "hold_cost": declared("hold_cost_column")}
    if not panel and found["decision"] is None and stamp.get("meaning") in ("announcement", "publication"):
        found["decision"] = stamp.get("column")
    found["available"] = list(dict.fromkeys(name for name in (declared("available_column"), stamp.get("available_by"),
                                                              *(known.get(name) for name in exposure.AVAILABLE)) if name))
    for name in (*(value for key, value in found.items() if key != "available"), *found["available"]):
        if name is not None and any(name not in row for row in rows):
            raise Unreadable(f"The method names the column {name}, which the training rows do not all have.")
    return found


def studied(order, rows):
    """[(number in the file, row)] without the rows that a rule of the specification leaves out before anything is decided.

    Nothing about such a row can harm the result, and leaving late rows out by a rule is an honest repair. An event that its signal did not
    choose stays in: its signal was read to decide that.
    """
    spec = order["approved"].get("specification") or {}
    if all((spec.get(name) or {}).get("kind") != "rows" for name in ("eligibility", "exclusions")):
        return list(enumerate(rows, 1))
    kept = [(decision["row"], row) for row, decision in zip(rows, specification.select(spec, rows)) if decision["included"] or decision["clause"] == "signal"]
    if not kept:
        raise Unreadable("The specification leaves out every row.")
    return kept


def _brief_text(order, *fields):
    brief = order["approved"]
    return [brief[name] for name in fields if isinstance(brief.get(name), str)]


# ---------------------------------------------------------------- the observations

def _formula_scores(order, rows):
    from lab import panel_formula
    method = analysis_method(order)
    found = panel_formula.evaluate(method["score"]["formula"], rows, method)
    return [None if found.get(number) is None else float(found[number]) for number in range(1, len(rows) + 1)]


def lookback(order):
    """How many first periods of any rows a formula needs before it has a score, and which no part of a study counts. 0 without a formula."""
    from lab import panel_formula
    method = analysis_method(order) or {}
    score = method.get("score") or {}
    return panel_formula.lookback(score["formula"], method["score_inputs"]) if score.get("kind") == "formula" else 0


def periods(order, rows):
    """A panel as its periods in time order: {"key", "decision", "entry", "exit", "rows": {instrument: {...}}}. Numbers are floats.

    A blank score is no score. The first periods, which a formula needs before it has a full window, are left out as the method does.
    """
    where, method, rows = columns(order, rows), analysis_method(order), [row for _, row in studied(order, rows)]
    kind = (method.get("score") or {}).get("kind")
    scores = _formula_scores(order, rows) if kind == "formula" else [
        _number(row[method["score"]["column"]]) if row[method["score"]["column"]].strip() else None for row in rows]
    benchmark = (method.get("benchmark") or {}).get("column")
    groups = {}
    for row, score in zip(rows, scores):
        entry = datasets._moment(row[where["entry"]].strip())
        exit_ = datasets._moment(row[where["exit"]].strip())
        group = groups.setdefault(row[where["exit"]].strip(), {
            "key": row[where["exit"]].strip(), "entry": entry, "exit": exit_, "rows": {},
            "decision": datasets._moment(row[where["decision"]].strip()) if where["decision"] else entry,
            "benchmark": _number(row[benchmark]) if benchmark else 0.0})
        name = row[where["instrument"]].strip()
        if not name or name in group["rows"]:
            raise Unreadable("A period lists an instrument twice or has a row without an instrument.")
        group["rows"][name] = {"score": score, "outcome": _number(row[where["outcome"]]),
                               **{key: _number(row[where[key]]) if where[key] else 0.0 for key in ("trade_cost", "hold_cost")}}
        group["rows"][name]["exit_cost"] = _number(row[where["exit_cost"]]) if where["exit_cost"] else group["rows"][name]["trade_cost"]
    # By name, so that nothing below depends on the order of the file.
    ordered = [{**groups[key], "rows": dict(sorted(groups[key]["rows"].items()))} for key in sorted(groups)]
    ordered = ordered[lookback(order):]
    if not ordered:
        raise NotEnough("No period has a score.")
    return ordered


def weights(rule, scores):
    """{instrument: weight} of one period. Ties break by the name of the instrument."""
    ranked = sorted((name for name, score in scores.items() if score is not None), key=lambda name: (-scores[name], name))
    if rule["kind"] == "sign":
        return {name: math.copysign(1 / len(ranked), scores[name]) for name in ranked if scores[name]}
    if rule["kind"] == "long_only":
        return {name: 1 / rule["count"] for name in ranked[:rule["count"]]} if len(ranked) >= rule["count"] else {}
    side = rule["per_side"]
    return {**{name: 1 / side for name in ranked[:side]}, **{name: -1 / side for name in ranked[-side:]}} if len(ranked) >= 2 * side else {}


def books(order, groups):
    rule = analysis_method(order)["weighting"]
    return [weights(rule, {name: row["score"] for name, row in group["rows"].items()}) for group in groups]


def keeps(order):
    """Whether the design says that a portfolio is held on the days between an exit and a later entry. Not stated means that it is sold there."""
    return (analysis_method(order) or {}).get("between_periods") == "held"


def book_returns(groups, held, factor=1.0, *, kept=False):
    """[{"gross", "cost", "net", "by_instrument"}] per period, as fractions. The book starts and ends flat and both trades are charged.

    It is flat too on the days between an exit and a later entry, for which the rows have no return, unless it is ``kept``. Each instrument bears the benchmark by its share of
    the book, so that the parts of a period add up to its net return.
    """
    before, found = {}, []
    for number, (group, book) in enumerate(zip(groups, held)):
        rows, parts = group["rows"], {}
        if number and not kept and datasets._later(group["entry"], groups[number - 1]["exit"]):
            before = {}
        last = number == len(groups) - 1 or not kept and datasets._later(groups[number + 1]["entry"], group["exit"])
        for name in book.keys() | before.keys():
            weight, changed = book.get(name, 0.0), abs(book.get(name, 0.0) - before.get(name, 0.0))
            row = rows.get(name)
            if row is None:  # It left the panel, so it was sold at the end of the period before.
                parts[name] = (0.0, factor * changed * groups[number - 1]["rows"][name]["exit_cost"])
                continue
            closed = abs(weight) * row["exit_cost"] if last else 0.0
            parts[name] = (weight * row["outcome"], factor * (changed * row["trade_cost"] + closed + abs(weight) * row["hold_cost"]))
        gross, cost, size = math.fsum(part[0] for part in parts.values()), math.fsum(part[1] for part in parts.values()), math.fsum(map(abs, book.values()))
        found.append({"gross": gross, "cost": cost, "net": gross - cost - group["benchmark"],
                      "by_instrument": {name: gain - paid - (group["benchmark"] * abs(book.get(name, 0.0)) / size if size else 0.0) for name, (gain, paid) in parts.items()}})
        before = book
    return found


def if_held(order, rows, result):
    """The same study under the other honest reading of the days between two periods: (order, result, facts). None where nothing is open.

    The rows do not show whether a book was sold at an exit and bought again at a later entry, or held on. A design that does not say so
    is calculated as sold, which costs more. Only what changes with that is calculated again: the value of each period and the mean cost.
    """
    method = analysis_method(order) or {}
    if study_type(order) != "portfolio" or not method.get("trade_cost_column") or "between_periods" in method:
        return None
    groups = periods(order, rows)
    gaps = sum(datasets._later(after["entry"], before["exit"]) for before, after in zip(groups, groups[1:]))
    if not gaps:
        return None
    parts = book_returns(groups, books(order, groups), kept=True)
    values, cost = {group["key"]: 100 * part["net"] for group, part in zip(groups, parts)}, 100 * fmean(part["cost"] for part in parts)
    held = {**method, "between_periods": "held"}
    return ({**order, "analysis_method": held, "approved": {**order["approved"], "analysis_method": held}},
            {**{name: value for name, value in result.items() if name != "interval_95"}, "by_event": values, "mean_excess_change": fmean(values.values()), "cost_mean": cost},
            {"gaps": gaps, "periods": len(groups), "mean": net_mean(order, result), "cost": _number(result["cost_mean"]), "mean_if_held": fmean(values.values()), "cost_if_held": cost})


def ranks(values):
    """Mean ranks, so ties share theirs."""
    order, found, at = sorted(range(len(values)), key=values.__getitem__), [0.0] * len(values), 0
    while at < len(order):
        end = at
        while end + 1 < len(order) and values[order[end + 1]] == values[order[at]]:
            end += 1
        for position in range(at, end + 1):
            found[order[position]] = (at + end) / 2 + 1
        at = end + 1
    return found


def rank_parts(first, second):
    """The part of every pair in Spearman's correlation. Their sum is the correlation. None when one side does not vary."""
    a, b, centre = ranks(first), ranks(second), (len(first) + 1) / 2
    size = math.sqrt(math.fsum((x - centre) ** 2 for x in a) * math.fsum((y - centre) ** 2 for y in b))
    return [(x - centre) * (y - centre) / size for x, y in zip(a, b)] if size else None


def rank_errors(first, second):
    """(Spearman's correlation, how much every pair pulls it up or down), or None. The pulls add up to 0 and give its standard error. Close to 1 they are small, and
    the parts of ``rank_parts`` are not: with those a score that is nearly the outcome itself looks uncertain."""
    if (parts := rank_parts(first, second)) is None:
        return None
    whole, (a, b), centre = math.fsum(parts), (ranks(first), ranks(second)), (len(first) + 1) / 2
    size, other = math.fsum((x - centre) ** 2 for x in a), math.fsum((y - centre) ** 2 for y in b)
    return whole, [part - whole * ((x - centre) ** 2 / size + (y - centre) ** 2 / other) / 2 for part, x, y in zip(parts, a, b)]


def _together(series, pooled):
    """How two numbers move together, one value per period: [value or None]. Their mean is the rank correlation.

    ``series`` has one list of (first, second) pairs per period. Within periods by default. ``pooled`` ranks all periods together, for a rule
    that times the market or a panel of one or two instruments, where nothing can be compared within a period.
    """
    if not pooled:
        found = [rank_parts(*zip(*pairs)) if len(pairs) > 1 else None for pairs in series]
        return [None if part is None else math.fsum(part) for part in found]
    flat = [pair for pairs in series for pair in pairs]
    parts = rank_parts(*zip(*flat)) if len(flat) > 1 else None
    if parts is None:
        return [None] * len(series)
    parts, filled = iter(parts), sum(bool(pairs) for pairs in series)
    return [math.fsum(next(parts) for _ in pairs) * filled if pairs else None for pairs in series]


def _estimate(values, lags=1):
    """(mean, standard error, number) of dependent values, or None when there are too few of them."""
    values = [value for value in values if value is not None]
    if len(values) < FEW_PERIODS:
        return None
    spread = validity.serial_dependence(values, lags)
    inflation = spread["variance_inflation"] if spread["status"] == "ok" else 1.0
    return fmean(values), stdev(values) * math.sqrt(inflation / len(values)), len(values)


def _pooled(order, groups):
    rule = analysis_method(order).get("weighting") or {}
    return rule.get("kind") == "sign" or median(len(group["rows"]) for group in groups) < 3


def _overlap(groups):
    """How many periods an outcome window reaches into, at most. 1 when windows only touch."""
    found, last = 1, 0
    for number, group in enumerate(groups):
        last = max(last, number)
        while last + 1 < len(groups) and groups[last + 1]["entry"][0] < group["exit"][0]:
            last += 1
        found = max(found, last - number + 1)
    return found


def _pairs(groups, delay=0):
    """[[(score, outcome)]] per period. With ``delay`` the score is that many periods old."""
    series = []
    for number, group in enumerate(groups):
        source = groups[number - delay]["rows"] if number >= delay else {}
        series.append([(source[name]["score"], row["outcome"]) for name, row in group["rows"].items() if name in source and source[name]["score"] is not None])
    return series


def association(order, groups, delay=0):
    """The rank correlation of the score with the outcome per period. With ``delay`` the score is that many periods old."""
    return _together(_pairs(groups, delay), _pooled(order, groups))


def _centred(groups, pooled):
    """Scores less the mean of their period, or less the mean of all when periods are pooled."""
    every = [row["score"] for group in groups for row in group["rows"].values() if row["score"] is not None]
    whole, found = fmean(every) if every else 0.0, []
    for group in groups:
        scores = {name: row["score"] for name, row in group["rows"].items() if row["score"] is not None}
        middle = whole if pooled or not scores else fmean(scores.values())
        found.append({name: score - middle for name, score in scores.items()})
    return found


def persistence(order, groups):
    """The share of a score that the score one period earlier explains, from 0 to 1."""
    scores = _centred(groups, _pooled(order, groups))
    pairs = [(before[name], score) for before, now in zip(scores, scores[1:]) for name, score in now.items() if name in before]
    size = math.fsum(first ** 2 for first, _ in pairs)
    return min(1.0, max(0.0, math.fsum(first * second for first, second in pairs) / size)) if size else 0.0


def _absent(order, what):
    """Another method may not report this. One of the three that always do has a damaged result."""
    known = study_type(order) != "event" or deducts_no_cost(order)
    return (Unreadable if known else NotEnough)(f"The result has no {what}.")


def _signed_values(order, rows, result):
    """[(observation, value after costs)] in the unit of the study, in the order of the result."""
    values = result.get("by_event")
    if not isinstance(values, dict) or not values:
        raise _absent(order, "value for each observation")
    cost = _event_cost(order) if deducts_no_cost(order) else 0.0
    return [(name, _number(value) - cost) for name, value in values.items()]


def deducts_no_cost(order):
    """The paired-event method reports before costs. The stated cost is compared with its mean, as kit/validation.py does."""
    method = analysis_method(order) or {}
    return method.get("module") == "paired_event_change" or (method.get("module") is None and method.get("id") == "paired-event-change")


def _event_cost(order):
    stated = order["approved"].get("round_trip_cost")
    return 0.0 if stated in (None, "") else _number(stated)


def net_mean(order, result):
    """The mean after costs, in the unit of the study."""
    if result.get("mean_excess_change") is None:
        raise _absent(order, "mean per observation")
    return _number(result["mean_excess_change"]) - (_event_cost(order) if deducts_no_cost(order) else 0.0)


# ---------------------------------------------------------------- time

def timing(order, rows):
    """Every pair of times that has to be in order, with the rows where it is not: {"where", "wrong", "unreadable", "undecided"}.

    Information before the decision, the decision before the entry, and the entry before the end. Two times are compared as moments. A
    plain date is compared by its calendar day, and the same day is never called later. ``undecided`` counts the rows where the information
    has the day of the entry and no time shows which came first. Rows that the specification leaves out are not looked at.
    """
    where = columns(order, rows)
    # Without a decision and an entry only the end is left to compare with.
    before = ("decision", "entry") if where["decision"] or where["entry"] else ("exit",)
    steps = [(f"{name} (availability)", name, kind) for name in where["available"] for kind in before] + [
        (f"{where['decision']} (decision)", where["decision"], "entry"), (f"{where['entry']} (entry)", where["entry"], "exit")]
    wrong, unreadable, undecided = {}, {}, 0

    def moment(row, column, number):
        try:
            return datasets._moment(row[column].strip())
        except (ValueError, AttributeError):
            unreadable.setdefault(column, set()).add(number)
            return None
    for number, row in studied(order, rows):
        for label, column, kind in steps:
            other = where[kind]
            if column is None or other is None or column == other:
                continue
            first, second = moment(row, column, number), moment(row, other, number)
            if first is None or second is None:
                continue
            if datasets._later(first, second):
                wrong.setdefault(f"{label} is after {other} ({kind})", []).append(number)
            elif kind == "entry" and column in where["available"]:
                timed = first[1] and second[1] and bool(first[1].tzinfo) == bool(second[1].tzinfo)
                undecided += first[0] == second[0] and not timed
    return {"where": where, "wrong": wrong, "unreadable": {name: sorted(found) for name, found in unreadable.items()}, "undecided": undecided}


def outcome_columns(order, rows):
    """The columns that hold the outcome or a part of it, so that nobody knew them at the decision: the end value, the return, and the change of
    the control or index over the same time. Also a copy of one of them under another name. The starting value was known."""
    method, spec = analysis_method(order) or {}, order["approved"].get("specification") or {}
    named = [*(method.get(name) for name in ("return_column", "outcome_column", "after")), *((part.get(name) for part, name in (
        (method.get("benchmark") or {}, "column"), (spec.get("outcome") or {}, "after"), (spec.get("outcome") or {}, "column"), (spec.get("comparator") or {}, "column"))))]
    found = {name for name in named if isinstance(name, str) and name in rows[0]}
    for name in sorted(found):
        values = [row.get(name) for row in rows]
        if len(rows) >= FEW_PERIODS and len(set(values)) > 1:
            found |= {other for other in rows[0] if other != method.get("before") and all(row.get(other) == value for row, value in zip(rows, values))}
    return found


def _asks_whether_present(rule):
    """Whether a rule only leaves out rows without a value. Without its outcome an event cannot be calculated, so that is no choice by the outcome."""
    if "value_column" in rule or rule["op"] in specification._NUMBERS or rule["op"] in specification._DAYS:
        return False
    for word in [rule["value"]] if isinstance(rule.get("value"), str) else rule.get("value") or ():
        try:
            _number(word)
            return False
        except Unreadable:
            pass  # A mark for a missing value, such as NA.
    return True


def _choices(spec):
    """[(clause, rule, the outcome that leaves the row out)] of every rule that chooses rows. A clause that is not stated has none."""
    whole = {**spec, **{name: spec.get(name) or {"kind": None} for name in ("eligibility", "exclusions", "signal")}}
    return [(clause, rule, leaves_out) for clause, _, rule, leaves_out in specification._row_rules(whole)]


def chosen_by_outcome(order, rows):
    """[(clause, column)] of every rule that chooses rows and compares a column of the outcome. No correlation is asked: a price that is
    high for all rows hides its own change, and rows that a rule left out cannot show what it did."""
    if not isinstance(spec := order["approved"].get("specification"), dict) or not (rules := _choices(spec)):
        return []
    later = outcome_columns(order, rows)
    return list(dict.fromkeys((clause, name) for clause, rule, _ in rules if not _asks_whether_present(rule) for name in (rule["column"], rule.get("value_column")) if name in later))


# "Only those that rose afterwards": what is studied was picked by what happened to it.
_PICK = re.compile(r"\b(?:only|filter\w*|keep\w*|kept|limit\w*|restrict\w*|select\w*|chosen|choos\w*|pick\w*|count\w*|exclud\w*|without|dropp\w*|remov\w*|leaving out|left out|if|those|the ones|ones)\b", re.I)
_TURNED = re.compile(r"\b(?:rose|rise|risen|fell|fall|fallen|gain\w*|lost|lose|beat\w*|outperform\w*|underperform\w*|won|win|recover\w*|climb\w*|dropped|declin\w*|went (?:up|down|on to)|moved (?:up|down)|did well|did badly|turned out|worked(?: out)?|succeed\w*|fail\w*|paid off"
                     r"|earned|(?:positive|negative|good|bad|high|low|large) (?:returns?|outcomes?|results?|gains?|moves?|reactions?))\b", re.I)
_SINCE = re.compile(r"\b(?:afterwards?|subsequently|then|later|thereafter|in the end|eventually|turned out|(?:over|during|within|by the end of|in) (?:the|its|their) (?:holding|outcome|test|following|next) (?:window|period|days?|weeks?|months?|session)"
                    r"|(?:after|following) (?:which|that|it|the (?:event|entry|announcement|decision|signal)))\b", re.I)
_EARLIER_THAN = re.compile(r"\b(?:before|prior to|until|preceding|previous\w*|beforehand|earlier|whether|do|does|did)\b", re.I)


def _picked_by_outcome(order):
    """The words of the universe or the population that pick what is studied by what happened to it, or None. The rows cannot show who was left out.
    Missed: a selection in unusual words, and one that nobody states."""
    for text in _brief_text(order, "universe", "population"):
        for clause in re.split(r"[.;]\s", text):
            clause = re.sub(r"\b(?:includ\w*|also|as well as|even|and)\b[^,]*", " ", clause, flags=re.I)  # Keeping the ones that failed is what an honest study does.
            pick = _PICK.search(clause)
            if pick and (turned := _TURNED.search(clause, pick.start())) and _SINCE.search(clause, pick.start()) and not _EARLIER_THAN.search(clause, pick.start()):
                return text.strip()
    return None


def _future_data(order, rows, result, context):
    """future_data: any row whose availability is after its decision or its entry, whose decision is after its entry, or whose outcome ends
    before it starts. Also a score that is read from the outcome or cost column, a rule that chooses rows by the outcome, a universe that is said to be picked by it, and a date that is blank
    or cannot be read. One row is enough.
    timing_not_shown: no availability column, one that has the day of the entry and no time, or no decision and no entry to compare it with.
    """
    found = timing(order, rows)
    where, method = found["where"], analysis_method(order) or {}
    score = method.get("score") if isinstance(method.get("score"), dict) else {}
    taken = {where[name] for name in ("outcome", "trade_cost", "exit_cost", "hold_cost", "exit")} - {None}
    read = taken & {score.get("column"), *(method.get("score_inputs") or ())}
    chosen, picked = chosen_by_outcome(order, rows), _picked_by_outcome(order)
    if found["wrong"] or found["unreadable"] or read or chosen or picked:
        said = [f"{what} in {len(numbers)} of {len(rows)} rows" for what, numbers in found["wrong"].items()]
        said += [f"{name} is blank or is no date in {len(numbers)} of {len(rows)} rows, so its order cannot be shown" for name, numbers in found["unreadable"].items()]
        said += [f"the score reads {name}, which holds the outcome or what follows from it" for name in sorted(read)]
        said += [f"the clause {clause} chooses rows by {name}, which holds the outcome or a part of it" for clause, name in chosen]
        said += [f'the brief picks what is studied by what happened to it: "{picked}"'] if picked else []
        yield _finding("future_data", BLOCKER, "The study uses something that was not known when it decided: " + "; ".join(said) + ".",
                       "Correct the dates if they are wrong. Otherwise decide only after the information was public, or leave those rows out by a rule stated before "
                       "the result. Then register the file as a new version and run the training part again."
                       + (" A rule may choose rows only by what was known at the decision. Changing it is a new design, which needs an approval." if chosen or picked else ""),
                       rows={what: numbers[:SHOWN] for what, numbers in (*found["wrong"].items(), *found["unreadable"].items())},
                       counts={what: len(numbers) for what, numbers in (*found["wrong"].items(), *found["unreadable"].items())}, score_reads=sorted(read), chosen_by=[list(pair) for pair in chosen], picked=picked,
                       compared="Two times are compared as moments, a plain date by its calendar day. The same day is not called later.", same_day_without_a_time=found["undecided"])
    if not where["available"]:
        yield _finding("timing_not_shown", WARNING, "No column says when the information behind each decision became public, so its timing rests on trust.",
                       "Add a column available_at with the date or time at which each row's information could first be used.", columns=sorted(rows[0]))
    elif not where["decision"] and not where["entry"]:
        yield _finding("timing_not_shown", WARNING, "No column says when a row was decided or entered, so its information could not be compared with that.",
                       "Add the columns decision_date and entry_date.", columns=sorted(rows[0]))
    elif found["undecided"]:
        yield _finding("timing_not_shown", WARNING, f"In {found['undecided']} of {len(rows)} rows the information has the same day as the entry, and no time shows that it came first.",
                       "Give both as times with their offset from UTC, or enter on the next day.", rows=found["undecided"])


def leak(order, rows):
    """How closely the score follows the outcome it should forecast: {"measures", "limit", "suspected", ...}, or None without a score.

    The rule. Take the rank correlation of the score with the outcome of the same period, averaged over periods, and the same for the new part
    of the score, which is what the score one period earlier does not explain. No honest forecast of a return is known above 0.3. An outcome
    that can be foretold from its own past allows more: with r, the rank correlation of the outcome with the last one that was over at the
    decision, the limit is sqrt(0.3^2 + |r|). The score is suspected when one of the two correlations is above the limit by more than three
    standard errors, which allow for dependence between periods.

    Why the new part: a slow score that includes a little of the future, such as a yearly sum that ends one period too late, follows its outcome
    only weakly. What was added to it last follows it closely. A real slow signal has no such trace, however strong it is.
    The result also says what a delay of one period leaves. A leak leaves nothing. So does a fast honest signal, so that alone never decides.

    A score can be filled in from the outcome for a part of the history only, such as the years before it was collected, and the average hides it.
    So both correlations are taken again in overlapping halves, quarters and eighths of the history (``_stretches``). A real signal may be much stronger
    for a while, so the limit there is sqrt(0.5^2 + |r|), and it has to be passed by three and a half standard errors, because the best of many is looked at.

    What it misses: a leak that lifts the correlation to less than the limit, one in fewer than about 12 periods or in a few instruments only, and one
    in an outcome that is easily foretold. A true correlation of exactly 0.3 is suspected about once in 700 studies for each of the two measures.
    """
    if study_type(order) == "event":
        return _event_leak(order, rows)
    groups = periods(order, rows)
    pooled, reach = _pooled(order, groups), _overlap(groups)
    past = []
    for number, group in enumerate(groups):
        known = next((earlier for earlier in reversed(groups[:number]) if earlier["exit"][0] <= group["entry"][0]), {"rows": {}})["rows"]
        past.append([(known[name]["outcome"], row["outcome"]) for name, row in group["rows"].items() if name in known])
    series, share, scores = _pairs(groups), persistence(order, groups), _centred(groups, pooled)
    fresh = [[]] + [[(score - share * before[name], group["rows"][name]["outcome"]) for name, score in now.items() if name in before]
                    for before, now, group in zip(scores, scores[1:], groups[1:])]
    level = _estimate(association(order, groups), reach)
    if level is None:
        raise NotEnough(f"Fewer than {FEW_PERIODS} periods are too few to tell a leak from a forecast.")
    measures = {"score": level, "new part of the score": _estimate(_together(fresh, pooled), reach)}
    own = _estimate(_together(past, pooled), reach)
    foretold = abs(own[0]) if own and abs(own[0]) > CERTAIN * own[1] else 0.0
    delayed = _estimate(association(order, groups, 1), reach)

    def within(pairs):
        def measured(first, last):
            part = [item for item in pairs[first:last] if item]
            if pooled and (found := rank_errors(*zip(*(pair for item in part for pair in item))) if part else None):
                whole, pulls = found[0], iter(found[1])
                found = _estimate([whole + len(part) * math.fsum(next(pulls) for _ in item) for item in part], reach)
            else:
                found = _estimate(_together(part, pooled), reach)
            # A few periods in a row can agree by chance, and their own spread is then too small. It is at least that of a true correlation at the limit.
            least = (1 - STRETCH_FORECAST ** 2) / math.sqrt(max(1, median(map(len, part)) - 1) * len(part)) if part else 0.0
            return found and (found[0], max(found[1], least), found[2])
        return measured
    stretch = _worst_stretch({"score": within(series), "new part of the score": within(fresh)}, len(groups), FEW_PERIODS, math.sqrt(STRETCH_FORECAST ** 2 + foretold),
                             lambda first, last: (groups[first]["key"], groups[last - 1]["key"]))
    return _leak(measures, math.sqrt(KNOWN_FORECAST ** 2 + foretold), stretch, persistence_of_score=round(share, 4), outcome_foretold_by_its_past=round(foretold, 4),
                 score_one_period_older=delayed and round(delayed[0], 4), periods=level[2])


def _leak(measures, limit, stretch=None, **more):
    shown = {name: {"rank_correlation": round(found[0], 4), "standard_error": round(found[1], 4)} for name, found in measures.items() if found}
    above = [name for name, found in measures.items() if found and abs(found[0]) - CERTAIN * found[1] > limit]
    if stretch and not above:  # What is true of the whole history needs no stretch to show it.
        name, found, limit, (first, last) = stretch
        name = f"{name} from {first} to {last}"
        shown[name], above = {"rank_correlation": round(found[0], 4), "standard_error": round(found[1], 4)}, [name]
        more["stretch"] = [first, last]
    return {"measures": shown, "limit": round(limit, 4), "suspected": above, **more}


def _stretches(count, least):
    """[(first, last)] of the halves, quarters and eighths of a history of ``count`` parts, each a second time moved by half of its length."""
    found = []
    for share in (2, 4, 8):
        if (length := count // share) >= least:
            found += [(first, first + length) for first in (round(step * (count - length) / (2 * share - 2)) for step in range(2 * share - 1))]
    return found


def _worst_stretch(measures, count, least, limit, named):
    """(name, estimate, limit, (first, last)) of the stretch that is furthest above the limit, or None if none is. ``measures`` maps a name to a function of (first, last)."""
    worst = None
    for first, last in _stretches(count, least):
        for name, measured in measures.items():
            found = measured(first, last)
            above = abs(found[0]) - STRETCH_CERTAIN * found[1] - limit if found else 0.0
            if above > 0 and (worst is None or above > worst[0]):
                worst = above, (name, found, limit, named(first, last))
    return worst and worst[1]


def _compared(spec, rows):
    """[(name, [(row, value or None)])] of what each rule that chooses events compares: the number less its limit in another column, or 1 where a rule
    without a number holds and 0 where not. Each is looked at on the rows that the rules on other columns keep, because a rule leaves only one side of itself."""
    rules, found = _choices(spec), {}

    def kept(row, column):
        try:
            return all(specification._holds(rule, row, clause, 0) is not leaves_out for clause, rule, leaves_out in rules if clause != "signal" and rule["column"] != column)
        except ValueError:
            return False  # A rule that cannot be decided stands behind the one that leaves this row out.

    def value(row, clause, rule):
        try:
            if rule["op"] in specification._NUMBERS:
                return _number(row[rule["column"]]) - (_number(row[rule["value_column"]]) if "value_column" in rule else 0.0)
            return float(specification._holds(rule, row, clause, 0))
        except ValueError:
            return None  # A blank signal chooses no event.
    for clause, rule, _ in rules:
        number = rule["op"] in specification._NUMBERS
        name = rule["column"] + (f" against {rule['value_column']}" if "value_column" in rule else "") + ("" if number else f" ({rule['op'].replace('_', ' ')})")
        if name in found and not number:
            name = f"{name} {sum(other.startswith(name) for other in found) + 1}"
        found.setdefault(name, [(row, value(row, clause, rule)) for row in rows if kept(row, rule["column"])])
    return sorted(found.items())


def _event_leak(order, rows):
    """The same for what chooses the events. Each day counts once for the standard error. What the starting value explains is allowed.

    A rule on the outcome itself needs no correlation, see ``chosen_by_outcome``: a price of 100 that moves by 3 says little about its move. This finds what was calculated from the outcome,
    under any name. It misses a rule without a number that holds for fewer than about one event in ten, because its rank correlation cannot be large.
    """
    if not isinstance(spec := order["approved"].get("specification"), dict) or not deducts_no_cost(order) or not (used := _compared(spec, rows)):
        return None
    method, where, studied_rows = analysis_method(order), columns(order, rows), [row for _, row in studied(order, rows)]
    rule, day = method["benchmark"], where["decision"] or where["entry"] or spec["splits"].get("column")

    def outcome(row):
        return _number(row[method["after"]]) - _number(row[method["before"]]) - (0.0 if rule["kind"] == "zero" else _number(row[rule["column"]]))
    known = {id(row): outcome(row) for row in studied_rows}
    for row in rows:
        try:
            known.setdefault(id(row), outcome(row))
        except Unreadable:
            pass  # It is left out before anything is calculated.

    def follows(pairs, allowed=0.0):
        """(correlation, standard error, number) with the sums of each day as the independent parts. The error is at least that of a true correlation of ``allowed``."""
        chosen = [(row.get(day), value, known[id(row)]) for row, value in pairs if value is not None and id(row) in known]
        found = rank_errors([value for _, value, _ in chosen], [change for *_, change in chosen]) if len(chosen) >= FEW_EVENTS else None
        if found is None:
            return None
        days = {}
        for (when, *_), pull in zip(chosen, found[1]):
            days[when] = days.get(when, 0.0) + pull
        error = math.sqrt(math.fsum(value ** 2 for value in days.values()) * len(days) / max(1, len(days) - 1))
        return found[0], max(error, (1 - allowed ** 2) / math.sqrt(len(chosen)) if allowed else 0.0), len(chosen)
    start = follows([(row, _number(row[method["before"]])) for row in studied_rows])
    explained = start[0] ** 2 if start and abs(start[0]) > CERTAIN * start[1] else 0.0
    stretches = []
    for name, pairs in used if day else ():
        timed = sorted((pair for pair in pairs if pair[1] is not None and id(pair[0]) in known), key=lambda pair: (pair[0].get(day) or "", pair[1]))
        if found := _worst_stretch({name: lambda first, last: follows(timed[first:last], STRETCH_EVENT_SIGNAL)}, len(timed), FEW_EVENTS, math.sqrt(STRETCH_EVENT_SIGNAL ** 2 + explained),
                                   lambda first, last: (timed[first][0].get(day), timed[last - 1][0].get(day))):
            stretches.append(found)
    return _leak({name: follows(pairs) for name, pairs in used}, math.sqrt(KNOWN_EVENT_SIGNAL ** 2 + explained), max(stretches, key=lambda item: abs(item[1][0]), default=None),
                 explained_by_starting_value=round(explained, 4), events=len(studied_rows))


def _future_data_suspected(order, rows, result, context):
    found = leak(order, rows)
    if found and found["suspected"]:
        worst = max((found["measures"][name]["rank_correlation"] for name in found["suspected"]), key=abs)
        name = next(name for name in found["suspected"] if found["measures"][name]["rank_correlation"] == worst)
        after = found.get("score_one_period_older")
        yield _finding("future_data_suspected", BLOCKER,
                       f"The {name} follows the outcome of the same period with a rank correlation of {worst:.2f}. A forecast cannot be expected above {found['limit']:.2f}, so it probably "
                       "contains part of what it should forecast." + (f" One period later the score is worth {after:.2f}." if after is not None else ""),
                       "Trace how the score was calculated and show for every input when it was known. Usual causes are a window that ends one period too late, "
                       "a revised value, a price from the exit, and early years that were filled in later. Repair the score, register the file as a new version and run the training part again.", **found)


# ---------------------------------------------------------------- a score that was scaled over the whole file

LEAST_VALUES = 20
BY_CHANCE = 1e-4  # The most that a trace may be expected to come up by itself.


def score_columns(order):
    """The columns that a score or a signal is made of, and never one that holds an outcome."""
    method, spec = analysis_method(order) or {}, order["approved"].get("specification") or {}
    score, found = method.get("score") or {}, []
    if study_type(order) != "event":
        found = [score["column"]] if score.get("kind") == "column" else list(method.get("score_inputs") or ())
    else:
        signal = spec.get("signal") or {}
        rules = [signal.get("rule"), *(signal.get("rules") or ())]
        found = [rule[name] for rule in rules if isinstance(rule, dict) for name in ("column", "value_column") if isinstance(rule.get(name), str)]
    after = {method.get(name) for name in ("return_column", "outcome_column", "after", "before")} | {value for value in (spec.get("outcome") or {}).values() if isinstance(value, str)}
    return [name for name in dict.fromkeys(found) if name not in after]


def _finest(texts):
    """The step to which numbers are rounded, from the most decimals that one of them has. A number in full precision has a step of its last digit."""
    return min(10.0 ** Decimal(text).as_tuple().exponent for text in texts)


def _marks(values, step):
    """{trace: (how far the values are from it, the most that rounding explains, the chance that this comes up by itself)}.

    ``mean`` is a mean of 0, ``spread`` and ``sample spread`` a standard deviation of 1 (divided by n or n - 1), and ``ranks`` evenly spaced values without repeats."""
    count, middle, wide = len(values), fmean(values), stdev(values)
    if not wide:
        return {}
    step = max(step, 1e-9 * wide)  # A 1 that a computer writes as 0.9999999999999999 is the same score as another 1.
    rounded = 5 * 0.29 * step / math.sqrt(count) + 1e-12 * max(1.0, abs(middle), wide)
    usual = wide / math.sqrt(count)  # How much a mean differs between samples of this size. A spread differs by about 0.7 of it.
    ordered = sorted(values)
    # Scores such as -1, 0 and 1 have a mean of exactly 0 quite often, however many decimals are written.
    units = [round((value - ordered[0]) / step) for value in ordered]
    apart, few = math.gcd(*units) * step, len(set(units)) < LEAST_VALUES and count >= LEAST_VALUES
    alike = 1.0 if few else min(1.0, 1.5 * rounded / usual)
    found = {"mean": (abs(middle), rounded, min(1.0, (rounded + apart / count) / usual)),
             "spread": (abs(wide * math.sqrt((count - 1) / count) - 1), rounded, alike), "sample spread": (abs(wide - 1), rounded, alike)}
    even = (ordered[-1] - ordered[0]) / (count - 1)
    if len(set(values)) == count and step < even / 10:
        # Values that fall by chance leave gaps of all sizes. Not one of these may differ from its place on the line by more than rounding.
        found["ranks"] = (max(abs(value - ordered[0] - even * place) for place, value in enumerate(ordered)), step + 1e-9 * abs(even), (3 * step / even) ** (count - 2))
    elif units == [place * units[1] for place in range(count)]:
        # Ranks written as 1, 2, 3 without a gap. That many draws from as many whole numbers seldom repeat none.
        found["ranks"] = (0.0, step, math.exp(math.lgamma(count + 1) - count * math.log(count)))
    return found


def _scaled(whole, part, step):
    """{trace: chance} of the traces that the whole has and the training part has clearly not."""
    if min(len(whole), len(part)) < 5 or len(whole) == len(part):
        return None
    everything, before = _marks(whole, step), _marks(part, step)
    return {name: chance for name, (off, rounded, chance) in everything.items() if off <= rounded and (name not in before or before[name][0] > 4 * before[name][1])}


def scaled_over_everything(order, trained, rows):
    """future_data_suspected, a warning: a score that was standardised, ranked or demeaned once over the whole file, so that every early value knows the later ones.

    The date on which such a score is said to have been known looks right, and the scaling leaves an exact trace. Over all ``rows``, or over those of each
    instrument, the mean is 0, the spread is 1 or the values are evenly spaced ranks, to the rounding of the file, and over the training part they are not. A score
    that is scaled within each period has the trace in the training part too, so it is not named. Only scores are read, never an outcome.
    Not seen: scaling by other numbers, scaling before rows were taken out, and scores with so few decimals or so few different values that chance gives the same.
    """
    who = columns(order, trained)["instrument"]
    for name in score_columns(order):
        def read(some):
            return [(row.get(who, "").strip() if who else "", row[name].strip()) for row in some if (row.get(name) or "").strip()]
        try:
            every, part = read(rows), read(trained)
            if len(every) < LEAST_VALUES or not part:
                continue
            step = _finest([text for _, text in every])
            whole, before = [_number(text) for _, text in every], [_number(text) for _, text in part]
        except (ValueError, ArithmeticError):
            continue  # The method says what is no number.
        found, over = _scaled(whole, before, step) or {}, "the whole file"
        if math.prod(found.values()) > BY_CHANCE:
            found = {}
        apart = _scaled_apart(every, part, step)
        if len(apart) >= len(found):  # Instruments that have a mean of 0 each have it together too.
            found, over = apart, "all values of each instrument in the file"
        if not found:
            continue
        said = " and ".join(words for words, names in (("a mean of 0", ("mean",)), ("a spread of 1", ("spread", "sample spread")), ("evenly spaced ranks", ("ranks",))) if set(names) & set(found))
        yield _finding("future_data_suspected", WARNING, f"The score column {name} has exactly {said} over {over}, and not over the training part. So it was probably scaled once with all dates together, and every early value "
                       "contains something of the later ones, whatever date says when it was known.",
                       "Ask how the score was scaled. Scale it within each period, or with values up to each date only, register the file as a new version and run the training part again.",
                       column=name, traces=sorted(found), over=over)


def _scaled_apart(every, part, step):
    """The traces that nearly every instrument has by itself, or {}. One that has values on one side of the cutoff only shows nothing."""
    whole, before = {}, {}
    for groups, pairs in ((whole, every), (before, part)):
        for name, text in pairs:
            groups.setdefault(name, []).append(_number(text))
    found = [one for name in whole if (one := _scaled(whole[name], before.get(name, []), step)) is not None] if len(whole) > 1 else []
    names = [name for name in ("mean", "spread", "sample spread", "ranks") if found and sum(name in one for one in found) >= 0.9 * len(found)]
    chances = {name: math.prod(one[name] for one in found if name in one) for name in names}
    return chances if chances and math.prod(chances.values()) <= BY_CHANCE else {}


# ---------------------------------------------------------------- costs

_TRADES = [re.compile(words, re.I) for words in (
    r"\bstrateg(?:y|ies)\b", r"\btradab(?:le|ly)\b", r"\bprofit(?:s|able|ably)?\b", r"\b(?:after|net of|before|less) (?:all |trading |transaction )?costs\b",
    r"\bearn(?:s|ed)?\b(?! (?:per share|season|report))", r"\b(?:we|i|you|one) (?:would |could |can |will )?(?:buy|sell|short|hold|trade|go (?:long|short))\b",
    r"(?:^|[.;:] )(?:buy|sell|short|hold|trade|go (?:long|short))\b",
    r"\b(?:buying|selling|holding|shorting|owning|trading|going (?:long|short))\b(?! (?:period|day|volume|hour|session|halt|cost)s?\b).*\b(?:returns?|gains?|makes?|made|pays?|paid|beats?|loses?|outperforms?|money|works?)\b")]
_NO_TRADE = re.compile(r"\b(?:nothing|nobody|no one) (?:is|gets) (?:traded|bought|sold)\b|\b(?:no|not an?|never an?|not) (?:\w+ )?(?:strategy|trades?|position|profit|tradable)\b", re.I)


# "A profit warning", "return volatility": a money word before the noun of an event or of a measured quantity names that, and no money earned.
_NAMED = re.compile(r"\b(?:profits?|earnings?|returns?|gains?|pay|payment|paid)[- ](?=(?:warning|announcement|forecast|guidance|report|release|surprise|revision|restatement|statement|season|notice|alert|call|date|day|delay|"
                    r"volatility|variance|dispersion|correlation|autocorrelation|skewness|margin|ratio|growth|estimate|quality|volume|window|calendar)s?\b)|\bshort[- ](?=(?:interest|term|rate)s?\b)", re.I)

# What a company earns is often what a score is made of: "gross profit over assets", "firms that earn more than last year". So is what others trade: "insider buying".
_COMPANY = r"(?:compan(?:y|ies)|firms?|issuers?|business(?:es)?|corporat(?:e|ions?)|banks?|borrowers?)"
_OF_A_COMPANY = re.compile(rf"\b(?:gross|operating|pre-?tax|reported|annual|quarterly|retained|{_COMPANY}(?:'s?)?) (?:net |operating |gross )?profits?\b|\bprofits? (?:to|over|per (?:share|employee)|divided by|relative to|of (?:the |each |a )?{_COMPANY})\b"
                           rf"|\b(?:more |less |most |least |un)?profitable (?:the |an? )?{_COMPANY}\b|\bshort[- ](?:sell(?:ers?|ing)|sales?)\b|\bholding {_COMPANY}\b"
                           r"|\b(?:insiders?|net|institution(?:s|al)?|foreign(?:ers?)?|retail|funds?|central bank|official|household|dealer|public|forced|panic|heavy|high|low|higher|lower|more|less|strong|stronger|weak|weaker|rising|falling|recent|past)"
                           r"(?:'s?)? (?:net |share |heavy )?(?:buying|selling|trading|holding|shorting)\b"
                           rf"|\b{_COMPANY} (?:that|which) (?:are (?:more |less )?profitable|earn(?:ed)?)\b", re.I)
# "These names earn 2 percent more than the others" compares outcomes, which is what a ranking does. It is a claim about money when somebody trades, or when it says money.
_SOMEBODY_TRADES = re.compile(r"\b(?:buy|sell|hold|short|trad|invest)(?:s|ing|e[sd]|ers?|ors?)\b(?! (?:periods?|days?|volumes?|hours?|sessions?|months?|horizons?)\b)|\bfollow(?:s|ing) (?:the|this|that|it)\b|\bgoing (?:long|short)\b|\b(?:whoever|anyone|anybody|we|you|i|one (?:can|could|would|will|may)|desks?|strateg(?:y|ies)|rules?|books?|portfolios?|baskets?|positions?|accounts?)\b", re.I)
_EARNS = re.compile(r"\bearn(?:s|ed)?\b(?! (?:(?:an?|the|real|good|some|net|big|small|risk) )*(?:money|profits?|premi(?:um|a))\b)", re.I)
_MONEY = re.compile(r"\b(?:mak(?:es?|ing)|made|gain(?:s|ed)?|yield(?:s|ed)?) (?:us |you |me )?(?:a lot of |some |real |good )?money\b|\bworth (?:trading|buying|the money)\b|\bafter (?:trading|fees|commissions?|slippage)\b|\bnet (?:gains?|of (?:fees|commissions?|slippage))\b"
                    r"|\b(?:gains?|returns?|yields?|pays?) \S+ ?(?:percent|%|basis points|bps)[^.;]{0,20}?\bnet\b", re.I)  # Asked of a prediction study only, beside the words above.
_SAYS_NOTHING = re.compile(r"\bbefore (?:any |all |trading |transaction )?costs\b|\b(?:no|without (?:an?|any)?) ?(?:statement|claim|word|conclusion|promise)s? (?:about|on|of|that)\b|\bsays nothing (?:about|on)\b", re.I)


def tradable(order):
    """The sentence of the hypothesis or question that speaks of money earned by trading, or None. A portfolio is always one.
    For a prediction study the deliverable is read too, and what a company earns is no claim."""
    if study_type(order) == "portfolio":
        return "A portfolio is bought and sold."
    ranks = study_type(order) == "prediction"
    for text in _brief_text(order, "hypothesis", "question", *(["deliverable"] if ranks else [])):
        for sentence in sentences(text):
            said = _NAMED.sub(" event ", sentence)
            if ranks:
                # "It is not claimed to be profitable" and "whether it earns money is not tested here" deny a claim. "Not only profitable" makes one.
                said = "" if _SAYS_NOTHING.search(said) or _NOT.search(sentence) and not _DOUBLE.search(sentence) else _OF_A_COMPANY.sub(" figure ", said)
                said = said if _SOMEBODY_TRADES.search(said) else _EARNS.sub("have", said)
            if not _NO_TRADE.search(sentence) and any(words.search(said) for words in (*_TRADES, *([_MONEY] if ranks else []))):
                return sentence
    return None


def charged_costs(order, rows):
    """{"trade_cost": [...], "hold_cost": [...]} as charged: the column values of a portfolio, or the one cost of an event."""
    if study_type(order) == "event":
        return {"trade_cost": [_event_cost(order)] if order["approved"].get("round_trip_cost") not in (None, "") else [], "hold_cost": []}
    where, rows = columns(order, rows), [row for _, row in studied(order, rows)]
    trades = [name for name in (where["trade_cost"], where["exit_cost"]) if name]
    return {"trade_cost": [_number(row[name]) for name in trades for row in rows], "hold_cost": [_number(row[where["hold_cost"]]) for row in rows] if where["hold_cost"] else []}


_PLAN_COST = re.compile(rf"\bcosts? (?:of |are |is |were |about |around |roughly )*(?:{AMOUNT.pattern.replace('?P<', '?P<a_')})|(?:{AMOUNT.pattern.replace('?P<', '?P<b_')}) (?:of |in |for )(?:\w+ )?costs?\b", re.I)


BASIS, QUOTED = "The stated basis", "The evidence plan quotes a source that"  # What others paid is no fault of this study, but its expected effect may rest on it.


def _statements(order, context):
    """[(who says it, amounts)]: the researcher's cost basis and every cost that the plan names."""
    if (basis := context.get("cost_basis")) is not None:
        if not isinstance(basis, str):
            raise Unreadable("What the costs are based on is not a text.")
        yield BASIS, stated_costs(basis)
    for text in ((context.get("plan") or {}).get("effect_basis"), (context.get("plan") or {}).get("variability_basis")):
        text = in_digits(text) if isinstance(text, str) else None
        for match in _PLAN_COST.finditer(text) if text else ():
            # The words after the amount say what it is paid for, up to the next amount or the end of the sentence.
            after = re.split(r"[.;](?=\s|$)", text[match.end():], maxsplit=1)[0]
            yield ("The evidence plan" if _own_cost(text, match.start(), match.end()) else QUOTED), stated_costs(match[0] + after[:found.start()] if (found := AMOUNT.search(after)) else match[0] + after)


# A text that says a cost is taken off the result of this study.
_COST_WORD = r"(?:costs?|fees?|commissions?|spreads?|slippage|charges)"
_BARE_AMOUNT = re.sub(r"\?P<\w+>", "?:", AMOUNT.pattern)
_OF_COSTS = rf"(?:(?:all|the|our|its|any|estimated|assumed|realistic|stated|full|trading|transaction|dealing|execution|financing|borrowing|holding|round[- ]trip|these|those)\s+){{0,4}}(?:{_COST_WORD}\b|{_BARE_AMOUNT})"
_TAKEN_OFF = r"(?:deducted|subtracted|charged|taken (?:off|out|into account)|netted(?: out| off)?|removed|accounted for|included|applied|allowed for)"
_DEDUCTS = re.compile(rf"\b(?:net of|after(?: deducting| subtracting| charging| paying| allowing for| taking off)?|once we (?:deduct|subtract|charge)) {_OF_COSTS}"
                      rf"|\b{_COST_WORD}\b[^.;,]{{0,40}}?\b(?:is|are|was|were|will be|'ll be|has been|have been|being|gets?)\s+(?:(?:already|also|then|fully|all|each time)\s+){{0,2}}{_TAKEN_OFF}\b"
                      rf"|\b(?:we|i|jarvis|the study|the backtest|the result)\b(?: will| have| has| also| then)? (?:deduct|subtract|charg|net|tak|allow|account)\w*(?: off| out| for)? {_OF_COSTS}"
                      rf"|{_BARE_AMOUNT}[^.;]{{0,60}}?\b{_TAKEN_OFF} (?:from|on|against|in) (?:every|each|all|the|any|both|its|our)\b"
                      rf"|\bwith {_OF_COSTS} (?:already )?{_TAKEN_OFF}\b|\b{_COST_WORD}[- ](?:adjusted|net)\b|\bnet[- ]of[- ]{_COST_WORD}\b", re.I)
_NOT_SAID = re.compile(r"\b(?:no|not|never|nor|neither|without|before (?:(?:all|any|trading|transaction|the) )*(?:costs?|fees?|commissions?|spreads?|slippage|charges)|gross|nothing|none|if|whether|unless|would|should|could|might|later study)\b|n't\b", re.I)
# Words for a figure that somebody else, or another piece of work, has found. Its costs are not the costs of this study.
_ANOTHERS = re.compile(r"\b(?:theirs?|professors?|funds?|managers?|vendors?|providers?|publi(?:shed|cations?)|papers?|preprints?|literature|authors?|reported by|quoted|articles?|journals?|academics?|scholars?|textbooks?|books?|surveys?|meta-analys[ie]s|"
                        r"notes?|memos?|reports?|brochures?|white ?papers?|blogs?|posts?|newsletters?|research|researchers?|analysts?|brokers?|banks?|desks?|colleagues?|consultants?|practitioners?|traders?|et al|index(?:es)? of|rule of thumb|"
                        r"elsewhere|pilots?|(?:earlier|previous|prior|past|similar|other|original|older|another|separate|different) (?:[\w-]+ )?(?:stud(?:y|ies)|tests?|works?|samples?|markets?|periods?|projects?|backtests?|data|datasets?|strateg(?:y|ies)|teams?|evidence|results?|estimates?|figures?|experience))\b"
                        r"|\((?:[^()]*\b)?(?:19|20)\d\d[a-z]?\)", re.I)
_THIS_STUDY = re.compile(r"\b(?:our|we|i|jarvis|here|this (?:study|test|backtest|strategy|portfolio|file|design|run|result)|the (?:study|backtest|training (?:part|rows|period|data|sample|years|set|half))|training|in[- ]sample)\b|'(?:ve|ll|re)\b", re.I)
# "This study charges 12 bps", "our costs are 5 bps a trade": what this study pays, in any order of the words.
_CHARGE = r"(?:costs?|fees?|commissions?|slippage|charg(?:e[sd]?|ing)|tak(?:es?|en)|deduct\w*|pay(?:s|ing)?)"
_NO_RESULT_BETWEEN = r"(?:(?!\b(?:after|net|before|gross|mean|average|returns?|results?|effect|earn\w*|gains?|leav\w*|left|remain\w*)\b)[^.;,]){0,30}?"  # Else the amount is what is left and not the cost.
_PAYS = re.compile(rf"\b{_CHARGE}\b{_NO_RESULT_BETWEEN}{_BARE_AMOUNT}|{_BARE_AMOUNT}{_NO_RESULT_BETWEEN}\b(?:{_CHARGE}|off (?:each|every|per|all))\b", re.I)
# What may stand between the word for a cost and its amount: "costs of about 12 bps", "costs, which come to 12 bps".
_LEADS_TO = re.compile(r"(?:\W|\b(?:of|at|about|around|roughly|approximately|some|is|are|was|were|the|a|an|which|that|total\w*|com(?:e|es|ing)|amount\w*|to|and|plus|assumed|estimated|stated|fixed|flat|for|on|each|every|per|both|trades?|"
                       r"trading|transactions?|dealing|round|trips?|turns?|sides?|ways?|one|legs?|costs?|fees?|commissions?|spreads?|slippage|charges?|financing|borrowing|holding|i\.?e|namely)\b)*", re.I)


def _own_cost(text, start, end, basis=False):
    """Whether what the text says from start to end about a cost is about this study. In a basis of the plan, which names a source, only words for this study show it."""
    sentence_start = max((match.end() for match in re.finditer(r"[.;!?]\s", text) if match.end() <= start), default=0)
    sentence_end = min((match.start() for match in re.finditer(r"[.;!?](?=\s|$)", text) if match.start() >= end), default=len(text))
    clause = _clause(text[sentence_start:sentence_end], start - sentence_start)[1]
    if _THIS_STUDY.search(clause) and not _ANOTHERS.search(clause):
        return True
    whole = text[sentence_start:sentence_end]
    return not _ANOTHERS.search(whole) and (not basis or bool(_THIS_STUDY.search(whole)))


def _deducted_amount(sentence, match):
    """The words that give the amount of the cost that ``match`` says is deducted, or "". "1.2 percent after costs" names a result and no cost."""
    start, end = match.start(), match.end()
    if re.match(_COST_WORD, match[0], re.I) and (before := re.search(rf"{_BARE_AMOUNT}(?: (?:for|of|in|as) )?(?:\s*[\w-]+){{0,3}}\s*$", sentence[:start], re.I)):
        start = before.start()  # "A 12 bps round-trip cost is deducted"
    while (amount := AMOUNT.search(sentence, end)) and _LEADS_TO.fullmatch(sentence, end, amount.start()):
        end = amount.end()
    if not AMOUNT.search(sentence[start:end]):
        return ""
    return sentence[start:end] + re.split(r"[.;,:](?=\s|$)|\s(?:and|but|while|so|which)\s", sentence[end:], maxsplit=1)[0]


def _said_deducted(order, context):
    """[(sentence, words with the amount or "")] of the texts, the brief and the bases that says a cost is deducted. A question, a denial, a condition and another's figure say nothing."""
    plan = context.get("plan") if isinstance(context.get("plan"), dict) else {}
    told = context.get("texts") if isinstance(context.get("texts"), list) else []
    every = [(text, False) for text in (*told, context.get("cost_basis"), *_brief_text(order, "question", "hypothesis", "test", "deliverable", "risk"))]
    every += [(plan.get(name), True) for name in ("effect_basis", "variability_basis")]
    every = [(in_digits(text) if isinstance(text, str) else text, basis) for text, basis in every]
    return [(sentence, _deducted_amount(sentence, match)) for text, basis in every if isinstance(text, str) for sentence in sentences(text)
            if not sentence.endswith("?") and not _NOT_SAID.search(sentence) and (match := _DEDUCTS.search(sentence)) and _own_cost(sentence, match.start(), match.end(), basis)]


def _said_paid(order, context):
    """The same for a sentence that names the cost which this study pays and does not say that it is deducted."""
    plan = context.get("plan") if isinstance(context.get("plan"), dict) else {}
    told = context.get("texts") if isinstance(context.get("texts"), list) else []
    every = [*told, plan.get("effect_basis"), plan.get("variability_basis"), *_brief_text(order, "question", "hypothesis", "test", "deliverable", "risk")]
    found = []
    for sentence in (sentence for text in every if isinstance(text, str) for sentence in sentences(in_digits(text))):
        if sentence.endswith("?") or _NOT_SAID.search(sentence) or _ANOTHERS.search(sentence) or not _THIS_STUDY.search(sentence) or not (match := _PAYS.search(sentence)):
            continue
        after = re.split(r"[.;,:](?=\s|$)|\s(?:and|but|while|so|which)\s", sentence[match.end():], maxsplit=1)[0]
        found.append((sentence, match[0] + after))
    return found


def _untrue_costs(order, context, charged, kind):
    """costs_wrong: a cost is said to be deducted and none is charged, or the amount that is named as deducted is not the one that is charged."""
    said = list(dict.fromkeys(_said_deducted(order, context)))
    free = kind == "prediction" or not any(any(values) for values in charged.values())
    if free and not said:
        return
    if kind == "prediction" or not any(any(values) for values in charged.values()):
        yield _finding("costs_wrong", BLOCKER, f'A text says that a cost is deducted, and the design charges none: "{said[0][0]}"',
                       "Charge the cost, or correct the text: the figures are before costs.", said=[sentence for sentence, _ in said[:SHOWN]])
        return
    event = kind == "event"
    sizes = scale(order.get("unit") or order["approved"].get("unit") or "") if event else {"fraction": 1.0, "bps": 1e-4, "percent": 1e-2}
    per_year = (analysis_method(order) or {}).get("periods_per_year") or 1
    basis = stated_costs(context["cost_basis"]) if isinstance(context.get("cost_basis"), str) else []
    named = {(item["unit"], item[key]) for item in basis for key in ("low", "high")}
    for sentence, words in dict.fromkeys([*said, *_said_paid(order, context)]):
        amounts = stated_costs(words)  # Only the amount that belongs to the cost. The sentence may name a result too.
        if any((item["unit"], item[key]) in named for item in amounts for key in ("low", "high")):
            continue  # A part of the stated costs, or the same. The statement itself is compared with what is charged.
        for role in ("trade_cost", "hold_cost"):
            chosen = amounts if event and role == "trade_cost" else [item for item in amounts if item["role"] == role] if not event else []
            allowed = readings(chosen, sizes, event, per_year) if chosen else None
            values = charged[role] if event else [value for value in charged[role] if value]
            if allowed is not None and values:
                found = [item for item in _compare(f'The sentence "{sentence}"', role, chosen, allowed, values, event) if item["severity"] == BLOCKER]
                if found and ((ratio := found[0].get("evidence", found[0]).get("ratio")) is None or not 0.55 < ratio < 1.8):  # A rounded or partial figure is no fault.
                    yield found[0]


def _costs(order, rows, result, context):
    """costs_missing: nothing is charged and the claim is about a strategy that trades. A portfolio always is, an event study is when its
    hypothesis or question speaks of buying, selling, earning or a result after costs. A prediction study never charges a cost, so it gets a
    warning when its hypothesis, question or deliverable speaks of that. A rank correlation is not traded.
    costs_wrong: a negative cost, or a cost that differs from the stated one. A single charged number has to agree within 5%. Costs that differ
    between rows are compared by their simple mean or their median within 20%, and the mean may be at most five times the median. Zeros in rows that trade or hold nothing are left
    out of that. In a portfolio the single trades and positions are judged too, see ``_wrong_rows``, because an average hides free ones. Several stated amounts may repeat each other or be parts of one
    cost, so each alone and their sum are allowed, but of named parts, such as a spread and a commission, only the sum. A charged cost without a
    stated number and unit is not checked, and that is said.
    edge_dies_at_double_cost: the mean after costs is not above zero when every cost is charged twice.
    """
    kind = study_type(order)
    if kind == "prediction":
        yield from _untrue_costs(order, context, {}, kind)
        if claim := tradable(order):
            # The rule knows words and not meaning, so it only asks.
            yield _finding("costs_missing", WARNING, f'This may be read as a claim about money earned by trading, and a prediction study charges no costs: "{claim}"',
                           "If the sentence claims a profit, this study cannot show it: it only shows whether the score ranks the outcomes. If it says something else, nothing has to change. To show a profit, test a portfolio that is built from the score: it charges costs for trading and holding.", claim=claim)
        return
    event, charged, claim = kind == "event", charged_costs(order, rows), tradable(order)
    yield from _untrue_costs(order, context, charged, kind)
    paid = {key: values for key, values in charged.items() if any(values)}
    ledger = order["approved"].get("round_trip_cost") if event else None
    if any(value < 0 for values in charged.values() for value in values):
        count = sum(value < 0 for values in charged.values() for value in values)
        yield _finding("costs_wrong", BLOCKER, f"A cost is negative in {count} rows, so trading earns money there." if not event else "The stated cost is negative.",
                       "Give every cost as zero or more. Enter an income, such as a rebate or a positive carry, as part of the return.", negative=count)
    if not paid and claim:
        yield _finding("costs_missing", BLOCKER, "No cost is charged, and the claim is about money earned by trading" + (f': "{claim}"' if event else "."),
                       "State what a trade costs and charge it, in " + ("round_trip_cost." if event else "the columns for trading and holding costs.") +
                       " If nothing is meant to be traded, say so in the hypothesis and claim only the measured change.", claim=claim, stated=ledger)
    elif not event and not any(charged["trade_cost"]):
        yield _finding("costs_missing", WARNING, "Holding is charged and trading is not, although the book changes.",
                       "Charge each unit of changed weight, or say in the cost basis why trading is part of the holding cost.", charged=sorted(paid))
    if paid and context.get("cost_basis") is None:
        yield _not_given("cost_basis", ("costs_wrong",))
    sizes = scale(order.get("unit") or order["approved"].get("unit") or "") if event else {"fraction": 1.0, "bps": 1e-4, "percent": 1e-2}
    per_year = (analysis_method(order) or {}).get("periods_per_year") or 1
    trades, by_basis = None, set()  # The rows that really pay, read once, and the costs that the stated basis has an amount for.
    for who, amounts in _statements(order, context):
        if not amounts:
            yield _unchecked("costs_wrong", who + " of the costs has no number with a unit, so the charged costs were not compared with it.",
                             "State the cost as a number with its unit, such as 12 basis points for a round trip.")
        for role in ("trade_cost", "hold_cost"):
            chosen = amounts if event and role == "trade_cost" else [item for item in amounts if item["role"] == role] if not event else []
            if not chosen:
                if amounts and paid.get(role) and who == BASIS:
                    yield _unchecked("costs_wrong", f"{who} has no amount for {'trading' if role == 'trade_cost' else 'holding'}, which the study charges, so that cost was not compared.",
                                     "State both costs, such as 5 basis points for each unit traded and 1 basis point a period for each unit held.")
                continue
            allowed = readings(chosen, sizes, event, per_year)
            if allowed is None:
                yield _unchecked("costs_wrong", f"{who} gives costs in another unit than the study, so they were not compared.", "State the cost in the unit of the study as well.")
                continue
            values, paying = charged[role], []
            if not event and values:
                trades = _trades(order, rows) if trades is None else trades
                paying = trades[role]
                if role == "hold_cost" and all(_ONLY_SHORT.search(item["words"]) for item in chosen):
                    paying = [item for item in paying if item[2] == "short"]  # A fee for borrowing is not paid for what is owned.
                # A zero in a row that trades or holds nothing is honest, so only the zeros of rows that pay count.
                values = [value for value in values if value] + [item[4] for item in paying if not item[4]]
            found = list(_compare(who, role, chosen, allowed, values, event))
            if who == QUOTED:
                found = [{**item, "severity": WARNING, "fix": "Ask whether the expected effect is before or after those costs. If it is after them, correct it by the difference to what this study charges. If the amount was meant for this study, correct it."} for item in found]
            if who == BASIS:
                by_basis.add(role)
            if paying and (who == BASIS or role not in by_basis) and not any(item["severity"] == BLOCKER for item in found):
                single = _wrong_rows(who, role, chosen, allowed, paying)
                if single and (single["severity"] == BLOCKER or not found):
                    found.append(single)
                if who == BASIS and len(chosen) > 1 and not any(item["severity"] == BLOCKER for item in found):
                    found += _wrong_groups(order, rows, role, context["cost_basis"], sizes, per_year, paying)
            yield from found
    if not event and keeps(order):
        yield from _out_of_sight(periods(order, rows))
    if paid:
        net = net_mean(order, result)
        cost = _event_cost(order) if event else _number(result["cost_mean"])
        if net - cost <= 0:
            yield _finding("edge_dies_at_double_cost", WARNING, f"The mean after costs is {_show(net)}. " + (
                f"With every cost charged twice it is {_show(net - cost)}, so nothing is left." if net > 0 else "It is not above zero even at the stated cost."),
                "Check the cost with real quotes before relying on the result, or trade less often.", net_mean=net, cost=cost, net_mean_at_double_cost=net - cost)


def _out_of_sight(groups):
    """not_checked: a book that is said to be held between periods, although most of the days on which it is held lie there. The rows have no return for them, so
    the saved cost is in the result and what the book earned or lost on most of its days is not. A weekend between two weeks is far from that."""
    inside = sum((group["exit"][0] - group["entry"][0]).days for group in groups)
    between = sum(max(0, (after["entry"][0] - before["exit"][0]).days) for before, after in zip(groups, groups[1:]))
    if between > inside:
        yield _unchecked("costs_wrong", f"The design says that the book is held between periods. That is on {between} days, and the periods themselves cover {inside}. The data has no return for the days between, so the result leaves out what the "
                         "book earned or lost on most of the days on which it was held, while it saves the cost of selling it.",
                         "Let each period end on the day of the next entry, so that its return covers those days. If the book was really sold, state between_periods sold.", days_between=between, days_inside=inside)


_ONLY_SHORT = re.compile(r"\bshort(?:s|ed|ing)?\b(?![- ]term)", re.I)


def _trades(order, rows):
    """{"trade_cost": [...], "hold_cost": [...]}: (exit of the period, instrument, "long" or "short", weight, cost) of every trade and position, as ``book_returns`` charges them.

    A sale at the end that costs nothing is left out when the exits have a column of their own and the row charges a whole round trip at its start: see ``_wrong_rows``.
    """
    groups = periods(order, rows)
    held, kept, before, traded, held_rows = books(order, groups), keeps(order), {}, [], []
    separate = bool(analysis_method(order).get("exit_cost_column"))
    for number, (group, book) in enumerate(zip(groups, held)):
        if number and not kept and datasets._later(group["entry"], groups[number - 1]["exit"]):
            before = {}
        last = number == len(groups) - 1 or not kept and datasets._later(groups[number + 1]["entry"], group["exit"])
        for name in sorted(book.keys() | before.keys()):
            weight, old = book.get(name, 0.0), before.get(name, 0.0)
            changed, row = abs(weight - old), group["rows"].get(name)
            where = group["key"], name, "long" if (weight or old) > 0 else "short"
            if row is None:  # It left the panel.
                traded.append((*where, changed, groups[number - 1]["rows"][name]["exit_cost"], None))
                continue
            if changed > 1e-12:
                traded.append((*where, changed, row["trade_cost"], None))
            if weight:
                held_rows.append((*where, abs(weight), row["hold_cost"], None))
                if last:
                    traded.append((*where, abs(weight), row["exit_cost"], row["trade_cost"] if separate else None))
        before = book
    return {"trade_cost": traded, "hold_cost": held_rows}


def _wrong_rows(who, role, stated, allowed, paying):
    """The single trades or positions against the statement, or None. Missed by the average alone: free rows, rows far below every stated amount, and a period,
    an instrument or a book without the cost, also where dearer rows make up for them.

    The mark is the lowest amount that any reading of the statement allows. Higher costs are careful and are not judged here. A stated average is judged as an
    average, so only rows below a tenth of it count as far too cheap, and a group counts only its free rows. It blocks when many rows are free or far too cheap, when most rows of one group are, or
    when the average over what is traded is below the mark. A few such rows, or many a little below the mark, warn.
    """
    floor = min((low for ranges in allowed.values() for low, _ in ranges), default=0.0)
    if floor <= 0:
        return None
    # The entry that pays a whole round trip leaves nothing to pay at the exit.
    whole = min(high for _, high in allowed[TRIP]) * (1 - SAME_AVERAGE)
    paying = [item for item in paying if not (item[4] <= 0 and item[5] is not None and item[5] >= whole)]
    if not paying:
        return None
    average = any(item["average"] for item in stated)
    mark = floor * (CHEAP_OF_AVERAGE if average else CHEAP)
    count = len(paying)
    free = sum(item[4] <= floor * FREE for item in paying)
    bad = [item for item in paying if item[4] < mark]
    under = sum(item[4] < floor * (1 - SAME_AVERAGE) for item in paying)
    mean = math.fsum(item[3] * item[4] for item in paying) / math.fsum(item[3] for item in paying)
    days = sorted({item[0] for item in paying})
    quarter = {day: min(3, 4 * number // len(days)) for number, day in enumerate(days)}
    groups = {}
    for item in paying:
        for key in (("instrument", item[1]), ("year", item[0][:4]), ("quarter", quarter[item[0]]), ("book", item[2])):
            size = groups.setdefault(key, [0, 0])
            size[0] += 1
            size[1] += item[4] <= floor * FREE or not average and item[4] < mark
    mostly = sorted((key for key, (size, cheap) in groups.items() if size >= GROUP and cheap > size / 2), key=str)
    low_mean = mean < floor * (1 - SAME_AVERAGE)
    blocks = free > FREE_SHARE * count or len(bad) > (CHEAP_SHARE_OF_AVERAGE if average else CHEAP_SHARE) * count or bool(mostly) or low_mean
    if not (blocks or free or len(bad) > FREE_SHARE * count or not average and under > CHEAP_SHARE_OF_AVERAGE * count):
        return None
    noun = "positions held" if role == "hold_cost" else "trades"
    said = " and ".join(item["words"] for item in stated)
    cheap_days, when = {item[0] for item in bad}, ""
    named = []
    if bad and len(cheap_days) < len(days):
        later_day = next((day for day in days if any(item[0] == day and item[4] >= mark for item in paying)), None)
        earlier = sum(item[0] < later_day for item in bad) if later_day else 0
        if earlier == len(bad):
            when = f" All of those are before {later_day}."
        elif earlier >= GROUP:
            when = f" None of the {noun} before {later_day} pays the cost."
    for kind, name in mostly:
        size, cheap = groups[(kind, name)]
        if kind != "quarter" and size < count and not (when and kind == "year"):
            words = {"instrument": f"{name}", "year": f"the year {name}", "book": f"the {name} book"}[kind]
            named.append(f"{'all' if cheap == size else 'most'} of the {noun} of {words}")
    shortfall = f"{free} of the {count} {noun} pay nothing" if free == len(bad) else (
        f"{len(bad)} of the {count} {noun} pay less than {_show(mark)}" + (f", {free} of them nothing" if free else "")) if bad else (
        f"{under} of the {count} {noun} pay less than {_show(floor * (1 - SAME_AVERAGE))}")
    return _finding("costs_wrong", BLOCKER if blocks else WARNING,
                    f'{who} says "{said}". {shortfall}, although the lowest cost that this allows is {_show(floor)}' + "." + when + (f" They include {'; '.join(named[:SHOWN])}." if named else "") +
                    (f" Over all {noun} the average is {_show(mean)}." if low_mean else ""),
                    "Charge every row that trades or holds the stated cost, and fill a missing quote with a careful value and not with zero. "
                    "If the cost really differs between periods or instruments, state the range or the average in the next design.",
                    stated=said, role=role, rows=count, free=free, far_below=len(bad), below=under, lowest_stated=floor, charged_mean=mean, groups=[f"{kind} {name}" for kind, name in mostly][:SHOWN])


_KIND_OF_NAME = re.compile(r"\b(?:caps?|stocks?|shares?|names?|pairs?|currenc(?:y|ies)|markets?|bonds?|futures|contracts?|commodit(?:y|ies)|instruments?|countr(?:y|ies)|sectors?|majors?|minors?|exotics?|emerging|developed|"
                           r"liquid|illiquid|small|large|mid|big|etfs?|funds?|crosses|metals?|energy|softs?|grains?|equit(?:y|ies)|credits?|rates|ind(?:ex|ices|exes)|others?|rest|remaining)\b", re.I)


def _wrong_groups(order, rows, role, text, sizes, per_year, paying):
    """[finding]: a statement that gives groups of instruments different costs, against what each group pays. The group is found by the names of the instruments or by a column that says it.
    Without either only one thing can be seen: nothing pays the highest rate that the statement gives to some instruments."""
    text = in_digits(re.sub("[\u2010\u2011\u2012\u2212]", "-", text))
    amounts = stated_costs(text)
    matches = [match for match in AMOUNT.finditer(text) if None not in (_numeral(match["low"]), _numeral(match["high"] or match["low"]))]
    if len(amounts) != len(matches) or any(item["part"] or item["repeats"] or item["only"] or item["average"] for item in amounts if item["role"] == role):
        return []
    floors = [min(low for low, _ in _ranges([item], sizes, False, per_year, TRIP)) if item["role"] == role else None for item in amounts]
    known = [floor for floor in floors if floor]
    if len(known) < 2 or max(known) <= min(known) * (1 + SAME_AVERAGE):
        return []
    name = columns(order, rows)["instrument"]
    groups = {}  # (column, value) -> instruments
    for column in rows[0]:
        values = {}
        for row in rows:
            values.setdefault((row.get(column) or "").strip(), set()).add(row[name])
        if column == name or 2 <= len(values) <= MOST_GROUPS and sum(map(len, values.values())) == len(set().union(*values.values())):
            groups.update({(column, value): held for value, held in values.items() if len(value) > 1 and not _is_number(value)})

    def assigned(edge):
        """{instrument: number of the amount} when the words between two amounts are divided at their first or last break."""
        edges = [0]
        for first, second in zip(matches, matches[1:]):
            breaks = [match.start() for match in re.finditer(edge[1], text[first.end():second.start()])]
            edges.append(first.end() + breaks[edge[0]] if breaks else first.end())
        found = {}
        for number, (start, end) in enumerate(zip(edges, [*edges[1:], len(text)])):
            words = " " + re.sub(r"[\W_]+", " ", text[start:end].casefold()) + " "
            for (_, value), held in groups.items():
                plain = re.sub(r"[\W_]+", " ", value.casefold()).strip()
                if plain and re.search(rf" {re.escape(plain)}s? ", words):
                    for instrument in held:
                        found.setdefault(instrument, set()).add(number)
        found = {instrument: next(iter(numbers)) for instrument, numbers in found.items() if len(numbers) == 1}
        return found if len({number for number in found.values() if floors[number]}) > 1 else None

    def short(found):
        """[(number of the amount, what its instruments pay)] for the groups that pay less than their own rate."""
        paid = {}
        for item in paying:
            if floors[found.get(item[1], -1)] if item[1] in found else None:
                paid.setdefault(found[item[1]], []).append(item[4])
        return [(number, median(costs)) for number, costs in sorted(paid.items()) if len(costs) >= GROUP and median(costs) < floors[number] * (1 - SAME_AVERAGE)]
    ways = [found for edge in ((-1, r"[;()]|,(?=\s)|\s(?:and|but|while|whereas)\s"), (0, r"[;()]|,(?=\s)|\s(?:and|but|while|whereas)\s"), (-1, r"[;.](?=\s)|,(?=\s)")) if (found := assigned(edge))]
    wrong = [short(found) for found in ways]
    if ways and all(wrong):  # Whichever way the sentence is read.
        number, pays = wrong[0][0]
        said, stated = amounts[number]["words"], floors[number]
        return [_finding("costs_wrong", BLOCKER, f'{BASIS} gives different costs to different instruments. Those with "{said}" should pay at least {_show(stated)} and pay {_show(pays)}.',
                         "Charge each instrument the cost that is stated for it, or correct the statement.", stated=said, role=role, lowest_stated=stated, charged=pays)]
    top = max(range(len(floors)), key=lambda number: floors[number] or 0)
    if ways or not paying or max(item[4] for item in paying) >= floors[top] * (1 - SAME_AVERAGE) or sum(bool(floor) and bool(_KIND_OF_NAME.search(item["words"])) for floor, item in zip(floors, amounts)) < 2:
        return []
    return [_finding("costs_wrong", BLOCKER, f'{BASIS} gives some instruments a cost of {_show(floors[top])} ("{amounts[top]["words"]}"), and nothing in the study pays that much. The highest cost is {_show(max(item[4] for item in paying))}.',
                     "Charge each instrument the cost that is stated for it, or correct the statement.", stated=amounts[top]["words"], role=role, lowest_stated=floors[top])]


def _is_number(text):
    try:
        return math.isfinite(float(text))
    except ValueError:
        return False


def _compare(who, role, stated, allowed, values, event):
    """The charged cost against the statement. An amount that may be for each transaction or for a round trip is wrong only if it fits neither."""
    low, high = min(values, default=0.0), max(values, default=0.0)
    middle = [fmean(values), median(values)] if values else [0.0]
    margin = SAME_COST if high - low <= 1e-9 * max(1e-9, abs(high)) else SAME_AVERAGE
    # One of the two may be off, as in a market with a few dear names. A few rows in the wrong unit pull the mean far from the median.
    torn = len(values) > 1 and middle[0] > TORN * middle[1] > 0
    fits = {kind: not torn and any(first * (1 - margin) - 1e-12 <= value <= last * (1 + margin) + 1e-12 for first, last in ranges for value in middle) for kind, ranges in allowed.items()}
    if all(fits.values()) or any(fits.values()) and who != BASIS:  # What the plan leaves open is settled by the stated basis.
        return
    said, what = " and ".join(item["words"] for item in stated), "for one event" if event else "on each unit traded" if role == "trade_cost" else "on each unit held"

    def nearest(ranges):
        first, last = min(ranges, key=lambda item: abs(math.log(max(middle[0], 1e-12) / max((item[0] + item[1]) / 2, 1e-12))))
        return (first + last) / 2
    facts = {"stated": said, "charged_mean": middle[0], "charged_range": [low, high], "role": role}
    if any(fits.values()):
        used, other = (SIDE, TRIP) if fits[SIDE] else (TRIP, SIDE)
        words = {SIDE: "paid at every transaction, so twice for a round trip", TRIP: "the cost of a whole round trip"}
        # On a unit of changed weight, half of the cost of a round trip is the honest charge and all of it a careful one.
        costs = {kind: allowed[kind][-1][0] if kind is TRIP and not event else fmean(allowed[kind][-1]) for kind in allowed}
        yield _finding("costs_wrong", WARNING, f'{who} says "{said}". That can be {words[TRIP]}, which is {_show(costs[TRIP])} {what}, or an amount {words[SIDE]}, which is {_show(costs[SIDE])}. '
                       f"The study charges {_show(middle[0])}, which is right only if it is {'paid at every transaction' if used is SIDE else words[TRIP]}.",
                       "Ask where the number comes from. Say in the statement of the next design whether it is for each transaction or for a round trip, such as 12 basis points at each transaction, "
                       "and correct the charged cost if it is the other one.", **facts, read_as=used, right_if=costs[used], wrong_if=costs[other])
        return
    centre = min((nearest(ranges) for ranges in allowed.values()), key=lambda value: abs(math.log(max(middle[0], 1e-12) / max(value, 1e-12))))
    ratio = middle[0] / centre if centre else math.inf
    # Quotes that differ between instruments can hold the stated number without having it as their average.
    inside = margin == SAME_AVERAGE and any(low <= first and last <= high for ranges in allowed.values() for first, last in ranges) and not any(item["average"] for item in stated)
    size = "nothing" if not any(values) else f"{_show(middle[0])}{'' if event else ' as a fraction'} on average" if len(values) > 1 else _show(middle[0])
    yield _finding("costs_wrong", WARNING if inside and 0.5 <= ratio <= 2 else BLOCKER,
                   f'{who} says "{said}". That is {_show(centre)} {what}, and the study charges {size}'
                   + (f", which is {_show(ratio, 3)} times as much" if any(values) else "") + ("." if 0.2 < ratio < 5 or not any(values) else ". The unit is probably wrong."),
                   "Find out which number is right. Correct the statement or the charged cost, then run the training part again.",
                   **facts, stated_value=centre, ratio=ratio if math.isfinite(ratio) else None)


# ---------------------------------------------------------------- how much data

def _plan(context):
    plan = context.get("plan")
    if plan is None:
        return None
    if not isinstance(plan, dict) or plan.get("claim") not in ("confirm", "estimate"):
        raise Unreadable("The evidence plan cannot be read.")
    return plan


def _partition(context):
    if not isinstance(partition := context.get("partition") or {}, dict):
        raise Unreadable("The record of the split cannot be read.")
    return partition


def _holdout(context):
    count = _partition(context).get("holdout_observations")
    if count is not None and (type(count) is not int or count < 0):
        raise Unreadable("The number of holdout observations is not a whole number.")
    return count


def _spread(order, rows, result):
    """{"mean", "sd", "n"} of the training part, after costs."""
    values = [value for _, value in _signed_values(order, rows, result)]
    if len(values) < 2:
        raise NotEnough("One observation has no variability.")
    return {"mean": fmean(values), "sd": stdev(values), "n": len(values)}


def tries(context):
    """The attempts that the register knows beside what the plan states, for the mark that a result has to pass. None if it was not given."""
    register = context.get("register")
    found = register.get("tries") if isinstance(register, dict) else None
    if found is not None and (type(found) is not int or found < 1):
        raise Unreadable("The number of attempts in the register is not a whole number of at least 1.")
    return found


def criterion(order):
    """The approved limit for the mean after costs."""
    return float(above({**order["approved"], "analysis_method": analysis_method(order)}))


def _too_little_data(order, rows, result, context):
    """too_little_data, also for outcomes that overlap (``_dependence``): the chance that the holdout gives a clear answer if the planned effect is true (``power.required_mean``), with the variability of the
    training part and the mark for every attempt known so far.
    Below one half is unlikely. It blocks a claim to confirm if the chance is below one half for this test alone (``power.too_little``). If only the further
    attempts bring it there, it is a warning that names both chances: attempts on training data use up nothing of the holdout, and the result is judged with
    all of them anyway. From one half to four fifths, or for an estimate, it is a warning too. The number of
    observations is the planned one, or that of the holdout if it is smaller: a plan cannot count on more than there is. One training observation has no
    variability. Then the plan's own counts, and that the check rests on it is said as well.
    """
    if (plan := _plan(context)) is None:
        if dependent := _dependence(order, rows, result, context):
            yield dependent
        return
    holdout = _holdout(context)
    try:
        training = _spread(order, rows, result)
    except NotEnough as problem:
        training = None
        yield _unchecked("too_little_data", f"too_little_data was checked with the planned variability only. {problem}", "Judge this by hand, and say so in the conclusion.")
    found = power.assess(plan, training=training, holdout_n=None if holdout is None else max(1, min(holdout, plan["expected_observations"])),
                         tries=tries(context), above=criterion(order))
    short = None
    if found["verdict"] != "likely":
        short = _finding("too_little_data", BLOCKER if power.too_little(found) and plan["claim"] == "confirm" else WARNING, found["statement"],
                         " Or: ".join(found["options"]) or "Get more independent data, or claim only to estimate.", **{key: value for key, value in found.items() if key not in ("statement", "options")})
    try:
        dependent = _dependence(order, rows, result, context)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError):
        if short:
            yield short
        raise
    if short and dependent:  # One finding with both numbers: nobody gets two for too little data.
        evidence = dict(dependent["evidence"])
        evidence["counted_observations"] = evidence.pop("observations")
        yield _finding("too_little_data", BLOCKER if BLOCKER in (short["severity"], dependent["severity"]) else WARNING, f"{dependent['statement']} {short['statement']}",
                       f"{dependent['fix']} {short['fix']}", **{**short["evidence"], **evidence})
    elif short or dependent:
        yield short or dependent


# ---------------------------------------------------------------- one bet

def independent_books(order, groups):
    """How many independent books the panel holds: T^2 * mean |a|^2 / |sum of a|^2 for the active weights a of its T periods.

    It is 1 for a book that never changes, about T for one that is new in each period, and T divided by the length of time a book lasts in
    between. A long-only book is measured against equal weights, because it always holds something. A prediction uses its ranks as weights.
    """
    if study_type(order) == "portfolio":
        rule = analysis_method(order)["weighting"]["kind"]
        held = books(order, groups)
        active = [{name: book.get(name, 0.0) - (sum(book.values()) / len(group["rows"]) if rule == "long_only" else 0.0) for name in group["rows"].keys() | book.keys()}
                  for group, book in zip(groups, held)]
        if len({name for group in groups for name in group["rows"]}) == 1 and rule == "long_only":
            return 1.0
    else:
        active = []
        for group in groups:
            scores = {name: row["score"] for name, row in group["rows"].items() if row["score"] is not None}
            centre = (len(scores) + 1) / 2
            active.append({name: rank - centre for name, rank in zip(scores, ranks(list(scores.values())))})
    total, size = {}, 0.0
    for book in active:
        for name, weight in book.items():
            total[name] = total.get(name, 0.0) + weight
            size += weight ** 2
    fixed = math.fsum(value ** 2 for value in total.values())
    if not size:
        return 1.0  # Equal weights in every period: one book.
    return min(float(len(groups)), len(groups) * size / fixed) if fixed else float(len(groups))


def _carried(parts, total, count):
    """The instrument that makes the result: (name, mean without it, standard errors above the others), or None.

    It makes the result when at most a fifth of the mean is left without it, and it stands out from the average of the others by more than 3.5
    standard errors. ``parts`` maps a name to its contribution in each observation.
    """
    if len(parts) < 3 or total <= 0:
        return None
    sums = {name: math.fsum(values) / count for name, values in parts.items()}
    name = max(sums, key=sums.get)
    left = total - sums[name]
    values = parts[name] + [0.0] * (count - len(parts[name]))
    others = (math.fsum(sums.values()) - sums[name]) / (len(sums) - 1)
    error = stdev(values) / math.sqrt(count)
    distance = (sums[name] - others) / error if error else math.inf
    return (name, left, distance) if left <= CARRIED * total and distance > OUTSTANDING else None


def _extreme(values):
    """The one observation that makes the result: (position, mean without it, robust standard deviations), or None."""
    if len(values) < FEW_PERIODS or (total := fmean(values)) <= 0:
        return None
    position = max(range(len(values)), key=values.__getitem__)
    rest = values[:position] + values[position + 1:]
    middle = median(rest)
    spread = 1.4826 * median(abs(value - middle) for value in rest) or stdev(rest)
    distance = (values[position] - middle) / spread if spread else math.inf
    left = math.fsum(rest) / len(values)
    return (position, left, distance) if left <= CARRIED * total and distance > EXTREME else None


def _extreme_day(values, days):
    """The same for the day with the largest sum: (day, its events, mean without them, robust standard deviations), or None.

    Events of one day share one cause, so several large ones are one observation, and none of them has to stand out alone. The sum of a day grows with its
    number of events, so it is measured against as many events of the other days. A day with one event is left to ``_extreme``."""
    groups = {}
    for value, day in zip(values, days):
        groups.setdefault(day, []).append(value)
    if len(groups) < FEW_PERIODS or (total := fmean(values)) <= 0:
        return None
    day = max(sorted(groups), key=lambda name: math.fsum(groups[name]))
    rest, count = [value for value, other in zip(values, days) if other != day], len(groups[day])
    middle = median(rest)
    spread = (1.4826 * median(abs(value - middle) for value in rest) or stdev(rest)) * math.sqrt(count)
    distance = (math.fsum(groups[day]) - count * middle) / spread if spread else math.inf
    left = math.fsum(rest) / len(values)
    return (day, count, left, distance) if count > 1 and left <= CARRIED * total and distance > EXTREME else None


def _stretch(values, days, dependence=1.0):
    """The stretch of neighbouring dates that makes the result: (first day, last day, dates, observations, mean without them, standard errors), or None.

    It makes the result when at most a fifth of the mean is left without it, and its sum lies more than ``RUN_NEAR`` standard errors above what the other
    dates lead one to expect. The spread is that of all dates, or of the dates around the stretch if it is larger, because volatility comes in clusters.
    Events of one day count with what they have in common. ``dependence`` is how many neighbouring results make one independent one by their outcome windows,
    and more if neighbouring results move together anyway.
    Missed: a stretch that is longer than a quarter of the dates or ``RUN_LENGTHS`` can cover, several separate stretches, one of one or two dates
    (see ``_extreme``), a small one among few dates, and one inside years that are as wild as itself.
    """
    parts = {}
    for value, day in zip(values, days):
        parts.setdefault(day, []).append(value)
    if len(parts) < FEW_PERIODS or (total := fmean(values)) <= 0:
        return None
    listed = sorted(parts)
    sums, counts = [math.fsum(parts[day]) for day in listed], [len(parts[day]) for day in listed]
    # How much of the spread the events of one day share, from 0 to 1.
    shared = math.fsum((part - count * total) ** 2 - math.fsum((value - total) ** 2 for value in parts[day]) for day, part, count in zip(listed, sums, counts))
    pairs, alone = sum(count * (count - 1) for count in counts), math.fsum((value - total) ** 2 for value in values) / len(values)
    shared = min(1.0, max(0.0, shared / (pairs * alone))) if pairs and alone else 0.0
    sizes = [math.sqrt(count * (1 + (count - 1) * shared)) for count in counts]
    middle = median(part / count for part, count in zip(sums, counts))
    units = [(part - count * middle) / size for part, count, size in zip(sums, counts, sizes)]
    spread = 1.4826 * median(map(abs, units)) or stdev(units)
    if not spread:
        return None
    robust = spread
    clipped = [max(-RUN_CLIP * spread, min(RUN_CLIP * spread, unit)) for unit in units]
    spread = stdev(clipped)
    added, number, squares, lagged = [0.0], [0], [0.0], [0.0]
    for unit, after in zip(clipped, clipped[1:]):
        lagged.append(lagged[-1] + unit * after)
    wide = 2 * RUN_CLIP * robust  # For the spread around a stretch, where a wild time has to show as wild as it is.
    for part, count, unit, raw in zip(sums, counts, clipped, units):
        added.append(added[-1] + part)
        number.append(number[-1] + count)
        squares.append(squares[-1] + max(-wide, min(wide, raw)) ** 2)
    whole, found, best = added[-1], None, RUN_NEAR
    for length in RUN_LENGTHS:
        if length > max(3, len(listed) // 4):
            break
        around = max(20, length)
        for first in range(len(listed) - length + 1):
            end = first + length
            inside, held = added[end] - added[first], number[end] - number[first]
            if whole - inside > CARRIED * total * len(values):
                continue
            usual = max(0.0, (whole - inside) / (len(values) - held))
            limit = RUN_CLIP * spread
            excess = sum(max(-limit, min(limit, (sums[at] - counts[at] * usual) / sizes[at])) for at in range(first, end))
            low, high = max(0, first - around), min(len(listed), end + around)
            near = high - low - length
            local = math.sqrt(max(0.0, squares[high] - squares[low] - (squares[end] - squares[first])) / near) if near >= 6 else 0.0
            # Neighbours that move together, measured without the stretch itself, so that it does not excuse itself.
            outside = squares[-1] - (squares[end] - squares[first])
            together = lagged[-1] - (lagged[min(end, len(listed) - 1)] - lagged[max(first - 1, 0)])
            follows = min(0.5, max(0.0, together / outside)) if outside else 0.0
            score = excess / (max(spread, local) * math.sqrt(length * max(dependence, (1 + follows) / (1 - follows))))
            if score > best:
                best, found = score, (listed[first], listed[end - 1], length, held, (whole - inside) / len(values), score)
    return found


def clusters(values, days):
    """(independent observations, days) of events that share days.

    The variance of the mean with the sum of each day as one part, against the variance if every event were its own. With fewer than 30 days
    that comparison is itself too uncertain, so each day counts once.
    """
    mean, sums = fmean(values), {}
    for value, day in zip(values, days):
        sums[day] = sums.get(day, 0.0) + value - mean
    count, alone = len(sums), math.fsum((value - mean) ** 2 for value in values)
    if count < FEW_DAYS or not alone:
        return float(count), count
    together = math.fsum(value ** 2 for value in sums.values()) * count / (count - 1)
    return max(float(count), len(values) / max(1.0, together / alone)), count


def _counted_apart(plan, context, share, observations):
    """Whether the plan counts dependent observations one by one: it expects more than one and a half times as many independent ones as the holdout
    can hold. Without the size of the holdout, more than twice as many as the whole training part holds."""
    holdout = _holdout(context)
    return plan["expected_observations"] > (1.5 * share * holdout if holdout is not None else 2 * share * observations)


def _dependent(order, rows, result, context, independent, observations, words, fix, code="too_little_data", **evidence):
    """The finding for observations that are not independent. It blocks a claim to confirm when what is left is not enough for the plan.

    That is judged for this test alone, because attempts do not make observations dependent. What the attempts cost is judged once, by too_little_data."""
    plan, share, enough = _plan(context), independent / observations, True
    if plan:
        apart = _counted_apart(plan, context, share, observations)
        left = max(1, int(plan["expected_observations"] * (share if apart else 1)))
        judged = power.assess(plan, training={"n": observations, "sd": max(_spread(order, rows, result)["sd"], 1e-12)}, holdout_n=left, tries=tries(context), above=criterion(order))
        enough = judged["known_spread_chance_outside"] >= 0.8  # The number by which a plan is made. too_little_data judges the real chance.
        evidence.update(independent_expected_in_holdout=left, chance_with_those=round(judged["chance"], 4), chance_for_this_test_alone=round(judged["chance_outside"], 4))
    blocks = plan is not None and plan["claim"] == "confirm" and not enough
    return _finding(code, BLOCKER if blocks else WARNING, f"{words} The {observations} observations hold about as much as {independent:.0f} independent observations."
                    + (f" With that share the plan has about {evidence['independent_expected_in_holdout']} in the holdout, and finds the planned effect with a chance of {evidence['chance_with_those']:.0%}"
                    + (f", or {evidence['chance_for_this_test_alone']:.0%} without the further attempts" if judged["tries"] > 1 else "") + "." if plan else ""),
                    fix, observations=observations, independent_observations=round(independent, 1), **evidence)


def _event_days(order, rows, values):
    """(values, days) of the events in the order of the file, or None if no column dates them."""
    where, amounts = columns(order, rows), dict(values)
    chosen = [(amounts[row["event_id"].strip()], row) for row in specification.used_rows(order, rows) if row["event_id"].strip() in amounts]
    day = where["entry"] or where["decision"] or ((order["approved"].get("specification") or {}).get("splits") or {}).get("column")
    if not day or len(chosen) < 2:
        return None
    return [value for value, _ in chosen], [datasets._moment(row[day].strip())[0] for _, row in chosen]


def _free(groups):
    """The periods whose outcome windows do not overlap."""
    return validity.non_overlapping_count([{"id": number, "start": group["entry"][0], "end": max(group["entry"][0], group["exit"][0])} for number, group in enumerate(groups)])["non_overlapping"]


def _dependence(order, rows, result, context):
    """The finding for outcome windows that overlap so that less than two thirds of the periods share no return, while the plan counts them one by one, or None.
    Many events on a few days are a few bets, and ``_one_bet`` says that."""
    if study_type(order) == "event":
        return None
    plan, groups = _plan(context), periods(order, rows)
    free = _free(groups)
    if free < 2 / 3 * len(groups) and (plan is None or _counted_apart(plan, context, free / len(groups), len(groups))):
        return _dependent(order, rows, result, context, float(free), len(groups), f"The outcome windows of the {len(groups)} periods overlap, so neighbours share part of their outcome.",
                          "Plan with the number of periods whose windows do not overlap, or decide only once per window.", non_overlapping=free)
    return None


def _one_bet(order, rows, result, context):
    """one_bet, a blocker when the plan claims to confirm. The result rests on one thing:
    the training part holds fewer than 3 independent books (see ``independent_books``);
    one of at least three instruments, one observation, or one day with several events leaves at most a fifth of the mean when it is taken out and stands far outside the others;
    or else one stretch of neighbouring dates does so (see ``_stretch``);
    or the events of one day move together so much that less than half as many are independent, and those are too few for the plan.
    Outcomes that overlap leave too few observations: ``_too_little_data`` says that.
    """
    plan = _plan(context)
    severity = BLOCKER if plan and plan["claim"] == "confirm" else WARNING
    kind, where, crisis = study_type(order), columns(order, rows), None
    values = _signed_values(order, rows, result)
    dependence = 1.0
    if kind == "event":
        used = specification.used_rows(order, rows)
        amounts = dict(values)
        chosen = [(amounts[row["event_id"].strip()], row) for row in used if row["event_id"].strip() in amounts]
        parts = {}
        for value, row in chosen if where["instrument"] else ():
            parts.setdefault(row[where["instrument"]].strip(), []).append(value)
        dated = _event_days(order, rows, values)
        if dated:
            crisis = _extreme_day(*dated)
            independent, days = clusters(*dated)
            if independent < 0.5 * len(chosen):
                yield _dependent(order, rows, result, context, independent, len(chosen), f"The {len(chosen)} events fall on {days} days, and events of one day move together.",
                                 "Count each day once, for example by averaging its events before the test, and plan with the number of days. Or collect events on more days.", code="one_bet", days=days)
    else:
        groups = periods(order, rows)
        if kind == "portfolio":
            net = book_returns(groups, books(order, groups), kept=keeps(order))
            parts = {name: [100 * item["by_instrument"].get(name, 0.0) for item in net] for name in {name for item in net for name in item["by_instrument"]}}
        else:
            parts = {}
            for group in groups:
                scored = [(name, row["score"], row["outcome"]) for name, row in group["rows"].items() if row["score"] is not None]
                found = rank_parts([item[1] for item in scored], [item[2] for item in scored]) if len(scored) > 1 else None
                for (name, _, _), part in zip(scored, found or ()):
                    parts.setdefault(name, []).append(part)
        bets = independent_books(order, groups)
        if len(groups) >= FEW_PERIODS and bets < FEW_BOOKS:
            held = books(order, groups) if kind == "portfolio" else None
            always = sorted(name for name in parts if held and (all(book.get(name, 0) > 0 for book in held) or all(book.get(name, 0) < 0 for book in held)))
            yield _finding("one_bet", severity, f"The {'book' if held else 'ranking'} is nearly the same in all {len(groups)} periods. They hold about {bets:.1f} independent "
                           f"{'books' if held else 'rankings'}, so the result says that one position did well and little about the rule." + (f" Always on the same side: {', '.join(always)}." if always else ""),
                           "Test the rule where it decides anew: measure the score against its own past, use more instruments or markets, or claim only what this one position earned.",
                           periods=len(groups), independent_books=round(bets, 2), same_book_share=round(fmean(a == b for a, b in zip(held, held[1:])), 4) if held and len(held) > 1 else None,
                           always_same_side=always)
        dependence = len(groups) / max(1, _free(groups))
        ends = {group["key"]: group["exit"][0] for group in groups}
        dated = [value for _, value in values], [ends[name] for name, _ in values]
    only = [value for _, value in values]
    total = fmean(only)
    if carried := _carried(parts, total, len(only)):
        name, left, distance = carried
        yield _finding("one_bet", severity, f"One instrument makes the result: without {name} the mean falls from {_show(total)} to {_show(left)}.",
                       "Say why this instrument should differ from the others and test that claim on others like it, or test the rule without it.",
                       instrument=name, mean=total, mean_without=left, standard_errors_above_others=round(distance, 2) if math.isfinite(distance) else None)
    if found := _extreme(only):
        position, left, distance = found
        yield _finding("one_bet", severity, f"One observation makes the result: without {values[position][0]} the mean falls from {_show(total)} to {_show(left)}.",
                       "Check this observation at its source. If it is right, the result rests on one event, so collect more or claim only to describe it.",
                       observation=values[position][0], mean=total, mean_without=left, robust_standard_deviations=round(distance, 1) if math.isfinite(distance) else None)
    elif crisis:
        day, count, left, distance = crisis
        yield _finding("one_bet", severity, f"One day makes the result: without the {count} events of {day} the mean falls from {_show(total)} to {_show(left)}.",
                       "Events of one day share one cause, so the result rests on what happened on that day. Collect events on more days, or claim only to describe that day.",
                       day=day.isoformat(), events_on_that_day=count, mean=total, mean_without=left, robust_standard_deviations=round(distance, 1) if math.isfinite(distance) else None)
    elif not carried and dated and (found := _stretch(*dated, dependence)):
        first, last, length, held, left, score = found
        yield _finding("one_bet", severity if score > RUN_FAR else WARNING, f"One stretch of neighbouring dates makes the result: without the {held} observations from {first} to {last} "
                       f"the mean of {len(only)} observations falls from {_show(total)} to {_show(left)}.",
                       "Say what happened in that time. The result rests on it, so collect data from other times, or claim only to describe this one.",
                       first_day=first.isoformat(), last_day=last.isoformat(), dates=length, observations_in_stretch=held, mean=total, mean_without=left, standard_errors=round(score, 2))


# ---------------------------------------------------------------- what was done before

def _day(value):
    """The calendar day of a stated date or time. Raises for anything else."""
    if not isinstance(value, str):
        raise Unreadable("A date in the log or the plan is missing or is no text.")
    try:
        return datasets._moment(value.strip())[0]
    except ValueError:
        raise Unreadable("A date in the log or the plan is not a date or time in the form YYYY-MM-DD.") from None


def _log(context):
    """The log entries, or None when no log was attached. An entry that cannot be read is an error: it may be the one that matters."""
    log = context.get("log")
    if log is None:
        return None
    if not isinstance(log, list):
        raise Unreadable("The log is not a list of entries.")
    for number, entry in enumerate(log, 1):
        if not isinstance(entry, dict) or type(entry.get("result_seen")) is not bool or not isinstance(entry.get("what"), str) or "rows_through" not in entry:
            raise Unreadable(f"Entry {number} of the log needs what, rows_through and result_seen (true or false).")
    return log


def _entry(entry):
    return {key: entry.get(key) for key in ("at", "what", "rows_through", "design") if entry.get(key) is not None}


def _repeats_approved(entry, designs):
    """Whether a log entry is a run of the approved design after its approval. A log may give the day alone. Then the day of the approval counts as after it, because nothing
    says otherwise. If both have a time, it decides, and a time that cannot be compared shows nothing."""
    if not isinstance(designs, dict) or entry.get("design") is None or entry["design"] != designs.get("approved") or None in (designs.get("approved_at"), entry.get("at")):
        return False
    ran, approved = datasets._moment(entry["at"].strip()), datasets._moment(designs["approved_at"])
    return datasets._later(ran, approved) or ran[0] == approved[0] and None in (ran[1], approved[1])


def _tries(entries):
    """(tries, entries merged into another one). Entries with the same label for their design are one try. An entry without a label is a try of its own."""
    labels = [entry["design"].strip() for entry in entries if isinstance(entry.get("design"), str) and entry["design"].strip()]
    merged = len(labels) - len(set(labels))
    return len(entries) - merged, merged


# Many variants in one log entry: how many are named, and what they are made of.
_TENS = {name: number for number, name in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())} | {"dozen": 12, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "hundred": 100, "both": 2}
_MANY = r"(?<![\w.,/-])(\d{1,6}|" + "|".join(_TENS) + r")"
_TRIED = r"(?:variants?|variations?|versions?|combinations?|settings?|specifications?|configurations?|parameter sets?|parameteri[sz]ations?|rules?|models?|designs?|formulas?|strateg(?:y|ies)|runs?|backtests?|trials?|attempts?|tests?)"
_AXIS = (r"(?:windows?|look-?backs?|lookback (?:windows?|periods?|lengths?)|horizons?|holding periods?|thresholds?|cut-?offs?|half-?lives|half-?life values?|lags?|delays?|weightings?|weighting schemes?|filters?|smoothings?|parameters?|parameter values?|"
         r"universes?|score definitions?|definitions?|exit rules?|entry rules?|stops?|stop levels?|bucket sizes?|portfolio sizes?|book sizes?|scalings?|transformations?|rebalancing (?:rules?|frequencies)|frequencies|decay rates?|choices?)")
_COUNTED = re.compile(rf"{_MANY}(?: (?:different|other|more|separate|possible|alternative|new|distinct|\w+ed))?(?: [a-z][\w-]*)?? ({_TRIED}|{_AXIS})\b", re.I)
_GRID = re.compile(rf"{_MANY}(?:\s*(?:x|×|\*|by|times)\s*(?:\d{{1,4}}|{'|'.join(_TENS)})\b)+", re.I)
_LISTED = re.compile(rf"\b({_AXIS})\b(?: (?:of|at|from|with|for|in|equal to|between|were|was|are|is|set to|namely))*\W{{1,3}}((?:-?\d+(?:\.\d+)?%?(?: \w+)?(?:\s*(?:,\s*(?:and |or )?|/|;\s*| and | or )))+-?\d+(?:\.\d+)?)", re.I)
_STEPS = re.compile(rf"\b({_AXIS})\b[^.;]{{0,20}}?\b(?:from )?(\d+(?:\.\d+)?)(?: \w+)? (?:to|through|up to) (\d+(?:\.\d+)?)(?: (?!in\b|by\b)\w+)?(?:,? (?:in|by) (?:steps? of |increments? of )?(\d+(?:\.\d+)?))?", re.I)
_ALL_OF_THEM = re.compile(r"\b(?:grid|sweep|combinations?|combined|crossed|variants?|parameter|search|matrix|every|each|all)\b", re.I)


def _whole_number(text):
    return int(text) if text.isdigit() else _TENS[text.casefold()]


def described_variants(text):
    """How many variants one entry of a log describes in words: the largest number that it names for them, or the product of what they are made of. 1 without such words.

    "A 4 x 5 grid" is 20, "six windows and four thresholds" 24, "windows of 5, 10, 20 and 60 days, each with 3 filters" 12, and "tried 48 variants" 48.
    Numbers of rows, days, instruments or years are not counted. It is a reason to ask and never a proof: some of the combinations may not have been run.
    """
    most = 1
    for sentence in sentences(text):
        axes, named = {}, 1
        for match in _COUNTED.finditer(sentence):
            count, noun = _whole_number(match[1]), match[2].casefold().rstrip("s")
            if re.fullmatch(_TRIED, match[2], re.I):
                named = max(named, count)
            else:
                axes[noun] = max(count, axes.get(noun, 1))
        for match in _LISTED.finditer(sentence):
            noun = match[1].casefold().rstrip("s")
            axes[noun] = max(axes.get(noun, 1), len(re.findall(r"-?\d+(?:\.\d+)?", match[2])))
        for match in _STEPS.finditer(sentence):
            first, last, step = float(match[2]), float(match[3]), float(match[4] or 1)
            if last > first and step > 0 and (match[4] or _ALL_OF_THEM.search(sentence)):
                axes[match[1].casefold().rstrip("s")] = int((last - first) / step + 1e-9) + 1
        grids = [math.prod(_whole_number(part) for part in re.split(r"\s*(?:x|×|\*|by|times)\s*", match[0], flags=re.I)) for match in _GRID.finditer(sentence) if _ALL_OF_THEM.search(sentence) or axes]
        twice = 2 if re.search(r"\bwith and without\b", sentence, re.I) and (axes or named > 1) else 1
        most = max(most, named, twice * math.prod(axes.values()), *grids)
    return most


# A number of tries that is told in words. Nouns for what a design uses at once are not versions of it, unless one of them was kept as the best.
_UNITS = frozenset(("instrument stock share asset company firm security name market region country sector industry currency pair contract bond fund product account desk venue exchange site store customer user person people peer analyst "
    "group bucket bin quantile quintile decile tercile quartile portion leg side holding position trade order lot unit item event announcement observation row record column field file dataset series price return point "
    "value year month week quarter day hour minute second period session date night season time percent bp bps basis dollar euro pound cent draw resample bootstrap replication simulation shuffle fold sample path "
    "repetition error bug retry failure crash warning check step page line character digit seat factor component feature variable input source regime episode cluster block class category type level tier study paper look objection case audit reviewer question answer reason step part").split())
_VERSIONS = frozenset(("variant variation version combination setting specification spec configuration config set parameterisation parameterization rule model design formula strategy run backtest trial attempt test try "
    "alternative option choice setup recipe candidate idea hypothesis score definition tweak experiment sweep other one more them window lookback look-back horizon threshold cutoff cut-off half-life lag delay weighting "
    "scheme filter smoothing parameter universe stop scaling transformation frequency rate length size").split())
_TOLD_WORDS = dict(zip("thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), range(13, 20))) | {"sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "thousand": 1000}
_ONES = "one|two|three|four|five|six|seven|eight|nine"
_NUMBER = (r"(?<![\w.,/$€£-])(?:(?:half a|a|one|two|three|four|five|six|ten) (?:dozen|hundred|thousand)\b|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[- ](?:" + _ONES + r"))?\b|a couple(?: of)?\b"
           r"|(?:\d{1,3}(?:,\d{3})+|\d{1,6})(?:st|nd|rd|th)?(?![\w%]|[.,/]\d|-)|(?:" + "|".join([*_TENS, *_TOLD_WORDS]) + r")\b(?!-))")
_STOP = (r"(?:were|was|are|is|be|been|have|has|had|got|and|or|but|of|in|on|at|for|with|from|to|by|over|across|per|than|that|which|who|when|while|where|before|after|since|because|so|as|then|the|a|an|this|these|those|i|we|it|they|"
         r"elsewhere|earlier|already|too|also|last|next|yesterday|today|recently|overnight|myself|ourselves|previously|first|here|there|not|no|will|would|tried|ran|run|tested|backtested|compared|swept|explored|examined|evaluated|fitted|screened|searched|checked)\b")
_PHRASE = rf"(?P<n>{_NUMBER})(?P<words>(?:[ -](?!{_STOP})[A-Za-z][\w'-]*){{0,4}})"
_STRONG = r"(?:tried|backtested|back-tested|swept|experimented with|cycled through|iterated (?:over|through)|trying|went through|worked through|played (?:around )?with|auditioned|grid[- ]searched|trialled|trialed|attempted|work(?:ed|ing) (?:my|our) way through|(?:my|our) search covered)"
_PLAIN = r"(?:ran|tested|compared|explored|evaluated|fitted|screened|searched|scanned|assessed|discarded|rejected|(?:gone|went) over|optimi[sz]ed (?:across|over))"
_WEAK = r"(?:examined|checked|looked (?:at|into)|considered|estimated|computed|calculated|inspected|reviewed)"
_PAST = rf"(?:{_STRONG}|{_PLAIN}|{_WEAK}|(?<=have )run|(?<=has )run|(?<=had )run|(?<=ve )run)"
_FILL = r"(?: (?:out|also|already|first|then|some|about|around|roughly|nearly|almost|over|more than|at least|as many as|a total of|in total|all|another|a further|an additional|a|the|these|those|my|our|well over))*"
_BEFORE_NUMBER = re.compile(rf"\b(?P<verb>{_PAST}){_FILL}(?: (?!(?:on|in|for|at|from|with|by|to|of|per|using|until|and|or|but|after|before)\b)[a-z][\w-]*){{0,2}}?{_FILL} {_PHRASE}", re.I)
_AFTER_NUMBER = re.compile(rf"{_PHRASE}(?: (?:of|for|on|with) (?:the |this |my |our |its )?[\w-]+(?: [\w-]+)??)??(?:,? (?:that|which))?(?: (?:i|we))?(?: (?:were|was|have been|has been|had been|got|have|had|'ve))?"
                           rf"(?: (?:also|already|all|then|first|each|actually|previously))* (?P<verb>{_PAST}|run)\b", re.I)
_OUT_OF = re.compile(rf"\b(?P<cue>(?:best|winner|strongest|survivor|pick) (?:one )?(?:of|among|out of|from)|(?:chosen|picked|selected|kept|chose|drawn|taken|came|comes|survived)(?: (?:it|this|this one|one))?(?: \w+ed)? (?:from|out of|among)|one of)(?: (?:the|all|some|about|my|our|these|those|a total of|more than|at least))* {_PHRASE}", re.I)
_NTH = re.compile(rf"\b(?:after|following|(?:it )?took(?: me| us)?|(?:i|we) needed|on the|this is the|this was the|is the|was the|only the){_FILL} {_PHRASE}", re.I)
_HOW_MANY = re.compile(rf"{_PHRASE}\s*[:,-]?\s*(?:that|this|which) (?:is|was) how many (?:i|we) (?P<verb>{_PAST}|run)\b", re.I)
_SO_FAR = re.compile(rf"\b(?P<noun>attempts?|trials?|versions?|variants?|backtests?|specifications?|configurations?)(?: so far| in total| in all| to date) ?(?::|=|-) ?(?P<n>{_NUMBER})", re.I)
_UNTIL = re.compile(rf"\b(?:changed|adjusted|varied|reworked|rewrote|redid)\b[^.;]{{0,40}}? (?P<n>{_NUMBER}) (?P<noun>times)\b(?= (?:until|before|to get))", re.I)
_TRIAL_NOUNS = frozenset("version variant specification attempt trial configuration backtest tweak".split())
# Words that look back on a search, whatever verb stands beside the number.
_HISTORY = re.compile(r"\b(?:tried|trying|auditioned|survivor|top one|won against|(?:kept|chose|picked|reported|report) (?:only )?(?:one|this|the (?:top|best))|this one|one reported|finally|beforehand|prior to this|"
                      r"before (?:this|it|that|settling)|so far|pilot|sweep|never reported|until it (?:worked|did)|competed|stood out|did it work|came before|scratch|notebook|behind this result|this is the one|passed)\b", re.I)
_TALLY = re.compile(rf"\b(?:number of )?(?P<noun>[a-z][\w-]*) (?:tried|run|tested|compared|backtested)(?: (?:so far|in total|in all|on this))? ?(?::|=|was|is|came to) ?(?P<n>{_NUMBER})", re.I)
_BARE = re.compile(rf"{_PHRASE}", re.I)
_MORE = re.compile(r"\b(?:others?|more|another|further|additional|extra|besides|elsewhere|in addition|(?:do|did) not count|don't count|didn't count|not counted|uncounted|left out of the count)\b(?! (?:separately|as|twice|for|towards?))", re.I)
_KEPT = re.compile(r"\b(?:kept|keep|picked|reported) (?:only )?one\b|\bonly one (?:is|made it|went|got|was (?:kept|reported)) (?:in|into)?\b|\bthis (?:one )?(?:won|was (?:the (?:best|strongest)|good))\b|\b(?:picked|chose|chosen) (?:this|it) from among\b|\b(?:kept|keeping|picked|chose|chosen|selected|took|reported|showed|shown|used|went with|settled on)\b[^.;]{0,30}?\b(?:best|winner|strongest|this one|the one that)\b(?! \d)|\bbest of\b|\bwinner (?:of|among)\b|\bthis (?:one )?(?:was|is|did|came out|worked)(?: the)? best\b|\b(?:do|did) not count\b|\b(?:don't|didn't) count\b", re.I)
_UNRUN = re.compile(r"(?:\b(?:not|never|no|nor|none|without|will|would|shall|could|might|may|should|can|cannot|if|plan(?:s|ned|ning)? to|intend\w*|going to|want\w* to|instead of|rather than|to be)\b|n't\b|'ll\b)[^,;:()]{0,30}$", re.I)
_CITED = re.compile(r"\b(?:authors?|papers?|literature|articles?|textbooks?|books?|vendors?|brokers?|providers?|publications?|published|et al|researchers|academics|(?:prior|earlier|previous|other|published) (?:studies|work|research))\b|\b[A-Z][a-z]+ (?:and [A-Z][a-z]+ )?\(?(?:19|20)\d\d\)", re.I)
_OURSELVES = re.compile(r"\b(?:I|we|we've|I've|our|my|us|me)\b", re.I)
_NO_RESULT = re.compile(r"\b(?:error|crash\w*|exception|time[d -]?out|bug|broke|failed to (?:run|start|finish|load))\b.*\b(?:no result|without (?:a |any )?result|before (?:a |any )?result|nothing came out|produced nothing)\b|\b(?:no result|without (?:a |any )?result|before (?:a |any )?result)\b.*\b(?:error|crash\w*|exception|time[d -]?out|bug)\b", re.I)
_UNCOUNTED_SWEEP = re.compile(rf"\b(?P<many>many|several|various|numerous|multiple|countless|lots of|a few|a range of|a number of|a handful of|dozens of|scores of|hundreds of|thousands of|different)(?: (?!{_STOP})[\w-]+){{0,2}}? (?P<noun>[a-z][\w-]*)", re.I)
_SWEPT = re.compile(r"\b(?:swept|grid[- ]search\w*|tuned|optimi[sz]ed|tweaked|fiddled|iterated|(?:tried|changed|adjusted|varied)\b[^.;]{0,50}\buntil)\b", re.I)


def _value(word):
    """The number that a match of ``_NUMBER`` states."""
    word = word.casefold().replace(",", "").removesuffix(" of")
    if word[0].isdigit():
        return int(word.rstrip("stndrh"))
    known = _TENS | _TOLD_WORDS
    if word == "a couple":
        return 2
    parts = re.split(r"[- ]", word)
    if parts[-1] in ("dozen", "hundred", "thousand") and len(parts) > 1:
        return known[parts[-1]] // (2 if parts[0] == "half" else 1) * (1 if parts[0] in ("a", "half") else known[parts[0]])
    return sum(known[part] for part in parts)


def _kind(words, verb, sentence, own=frozenset()):
    """"clear", "unclear" or None: whether a number before these words counts versions that were tried. ``own`` are the study's words for what it
    observes. An unknown noun is clear only beside a word of trying or of choosing the best."""
    nouns = [_one(word) for word in re.findall(r"[A-Za-z][\w-]*", words)]
    head = nouns[-1] if nouns else "one"
    if head in ("test", "check") and {"statistical", "unit", "significance", "t"} & set(nouns[:-1]):
        return None
    if head == "time":
        return "clear" if re.search(r"\btimes\b[^.;]{0,20}\b(?:different|another|changed|changing|new|other|various)\b", sentence, re.I) else None
    kept = _KEPT.search(sentence) or re.search(r"\b(?:best|strongest|clearest|winner|top) (?:one )?(?:of|among|out of)\b", sentence, re.I) and re.search(rf"\b(?:I|we)\b[^.;]{{0,20}}\b(?:{_STRONG}|{_PLAIN})\b", sentence, re.I)
    if head not in _VERSIONS and (head in _UNITS or head in own or {"published", "independent"} & {word.casefold() for word in words.split()}):
        if kept and head not in ("error", "bug", "retry", "failure", "crash"):
            return "clear"
        return "unclear" if head not in own and re.fullmatch(_STRONG, verb or "", re.I) else None
    if head in _VERSIONS or kept or _MORE.search(sentence):
        return "clear"
    return "clear" if re.fullmatch(_STRONG, verb or "", re.I) else "unclear"


def _someone_else(before):
    """Whether the last one named before a number is a cited work and not the speaker."""
    named = [(found.start(), cited) for pattern, cited in ((_CITED, True), (_OURSELVES, False)) for found in pattern.finditer(before)]
    return bool(named) and max(named)[1]


def told_attempts(text, counted, own=frozenset()):
    """[("more" or "unclear", number or None, sentence)]: what a free text says of versions that were tried and that ``counted`` other attempts do not cover.

    A total may include the study itself, so it has to be above ``counted`` + 1, and "others" or "more" above ``counted``. "more" is said only for
    a number that plainly counts versions. A sweep without a number, or a number that may count something else, is "unclear". Tries of a cited
    work, of what was not or not yet run and of calls that failed without a result are left out. Wording rules are fallible: a number with an unusual
    verb or none, a number in a sentence of its own, parts that are only listed and tries told as somebody else's are missed, and several
    numbers are never added up.
    """
    found = []
    for sentence in (piece for whole in sentences(re.sub(r"\bet al\.", "et al", text)) for piece in re.findall(r".{1,600}(?!\S)|.{1,600}", whole)):
        if _NO_RESULT.search(sentence) or _CITED.search(sentence) and not _OURSELVES.search(sentence):
            continue
        grid = _GRID.search(sentence) or re.search(r"\b(?:grid|combinations? of|crossed)\b", sentence, re.I)
        parts = {"window", "horizon", "threshold", "lookback", "lag", "filter", "weighting", "parameter"}  # A grid is judged by ``described_variants``, which only asks.
        hits = []
        for shape in (_BEFORE_NUMBER, _AFTER_NUMBER, _OUT_OF, _NTH, _HOW_MANY, _SO_FAR, _UNTIL, _TALLY):
            position = 0
            while match := shape.search(sentence, position):
                position = match.start() + 1
                named = match.groupdict()
                verb, words = named.get("verb"), named.get("words") if named.get("words") is not None else named.get("noun") or ""
                lead = sentence[:match.start("verb")] if verb else sentence[:match.start()]
                if _UNRUN.search(lead) or _someone_else(sentence[:match.start("n")]):
                    continue
                if shape is _NTH:
                    nouns = {_one(word) for word in re.findall(r"[A-Za-z][\w-]*", words)}
                    ordinal = match["n"][-2:].casefold() in ("st", "nd", "rd", "th") and match["n"][0].isdigit() and nouns & _VERSIONS
                    if not ordinal and not nouns & {"attempt", "try", "version", "variant", "iteration", "run", "trial", "backtest", "specification", "configuration"}:
                        continue
                kind = "clear" if shape is _UNTIL else _kind(words, verb, sentence, own)
                if shape is _OUT_OF and match["cue"].casefold() == "one of" and not (_KEPT.search(sentence) or re.search(rf"\b(?:{_STRONG}|{_PLAIN}|run)\b", sentence, re.I)):
                    continue
                if kind and re.fullmatch(r"(?:19|20)\d\d", match["n"]) and _one((words.split() or ["one"])[-1]) not in _VERSIONS - {"one"}:
                    continue  # A year.
                if kind and not (grid and words and not _MORE.search(sentence) and _one(words.split()[-1]) not in _VERSIONS - parts):
                    hits.append((kind, _value(match["n"]), match.start("n")))
        if _MORE.search(sentence):  # "Another 12 variants sit in my notebook": no verb of trying is needed beside "elsewhere" or "not counted".
            aside = re.search(r"\b(?:elsewhere|(?:do|did) not count|don't count|didn't count|not counted|uncounted|(?:left|leaves?|leaving) (?:it |them )?out(?: of the count)?)\b", sentence, re.I)
            for match in _BARE.finditer(sentence) if aside else ():
                nouns = [_one(word) for word in re.findall(r"[A-Za-z][\w-]*", match["words"])]
                if (not nouns or nouns[-1] in _VERSIONS or nouns[-1] not in _UNITS) and not _UNRUN.search(sentence[:match.start()]):
                    hits.append(("clear", _value(match["n"]), match.start("n")))
        for match in () if hits else _BARE.finditer(sentence):
            nouns = [_one(word) for word in re.findall(r"[A-Za-z][\w-]*", match["words"])]
            back = _HISTORY.search(sentence) and nouns and nouns[-1] in (_VERSIONS | {"way"}) - {"one", "other", "more", "them", "set", "size", "rate", "length"}
            if (back or _TRIAL_NOUNS & set(nouns)) and not (grid and nouns[-1] in parts) and not _UNRUN.search(sentence[:match.start()]) and not _someone_else(sentence[:match.start()]) and not re.search(r"\b(?:not|never) (?:run|tried|counted)\b", sentence, re.I):
                hits.append(("clear" if back else "unclear", _value(match["n"]), match.start("n")))
        over = []
        for kind, number, start in hits:
            if number < 2 or re.fullmatch(r"(?:19|20)\d\d\b.{0,3}", sentence[start:start + 5]) and not re.match(r"\d{4} \w*(?:version|variant|run|combination|setting|trial|backtest)", sentence[start:]):
                continue
            others = _MORE.search(sentence[max(0, start - 30):]) and not re.search(r"\bmore than\W*$", sentence[:start], re.I)
            if number > counted + (0 if others else 1):
                over.append(("more" if kind == "clear" else "unclear", number, sentence))
        if over:
            found.append(min(over, key=lambda item: (item[0] != "more", -item[1])))
        elif not hits and not _UNRUN.search(sentence):
            loose = _UNCOUNTED_SWEEP.search(sentence)
            if loose and not _UNRUN.search(sentence[:loose.start()]) and _one(loose["noun"]) in _VERSIONS - {"one", "other", "more", "them", "set", "size", "rate", "length"} and re.search(rf"\b(?:{_PAST}|were run)\b", sentence, re.I):
                least = {"dozens of": 24, "scores of": 40, "hundreds of": 200, "thousands of": 2000}.get(loose["many"].casefold(), 2)
                if counted < least:
                    found.append(("unclear", None, sentence))
            elif (swept := _SWEPT.search(sentence)) and counted < 2 and not _UNRUN.search(sentence[:swept.start()]):
                found.append(("unclear", None, sentence))
    if counted < 2 and not any(item[0] == "more" for item in found):  # "Many were tried; this is the best": both halves of a sentence belong together.
        found += [("more", None, whole) for whole in re.split(r"(?<=[.!?])\s+", text) if len(whole) <= LONG_SENTENCE and not (_NO_RESULT.search(whole) or _CITED.search(whole) and not _OURSELVES.search(whole)) and plain_words.kept_best(whole, own)]
    return found


def _told_texts(order, plan, seen, context):
    """(where, text) for every free text that may tell of tries: of the plan, the log entries with a result, the design, the report and the costs."""
    approved = order["approved"] if order else {}
    elsewhere = plan.get("attempts_elsewhere")
    looks = plan.get("earlier_looks") if isinstance(plan.get("earlier_looks"), list) else []
    texts = context.get("texts") if isinstance(context.get("texts"), list) else []
    found = [("note on the attempts made elsewhere", elsewhere.get("note")), ("effect_basis of the evidence plan", plan.get("effect_basis")), ("variability_basis of the evidence plan", plan.get("variability_basis")),
             *(("earlier look", look.get("what")) for look in looks if isinstance(look, dict)), *(("log entry", entry["what"]) for entry in seen),
             *(("reason in the design", text) for text in _reasons(approved)), *(("text told to the person", text) for text in texts),
             *(("brief", approved.get(name)) for name in ("question", "hypothesis", "test", "deliverable", "risk", "population")), ("stated cost basis", context.get("cost_basis"))]
    return [(where, text) for where, text in found if isinstance(text, str)]


def _unreported_attempts(order, rows, result, context):
    """unreported_attempts: more attempts are on record than were stated.

    The counting rule. In the log entries with ``result_seen`` and the same label in ``design`` are one attempt, because repeating a run tries nothing new.
    An entry without a label is one attempt by itself. Entries that saw no result do not count, and neither does an entry from after the
    approval that names the approved design: no plan can state what comes after it. Jarvis counts and shows those runs itself.
    A label is what somebody wrote and proves nothing. So if more entries than stated were counted as one by their label only, a warning says how many. In Jarvis's register every attempt counts except this training run. The two records can hold the same work, so the larger number is compared and never the sum. Stated are
    the attempts of the plan (``attempts_elsewhere.count``) plus, when a search is named, the number of the attempt that was chosen from it.
    Stating more than the records show is honest and passes.

    One entry can describe a whole grid in words (``described_variants``). If that is more than was stated, it is a warning: only a person knows how many were run.
    A number of tries that any text states outright is compared too (``told_attempts``): more than counted is a blocker, an unclear one a warning.
    """
    log, plan = _log(context), _plan(context)
    if plan is None:
        return
    try:
        stated, search = plan["attempts_elsewhere"]["count"], (plan.get("search") or {}).get("attempt", 0)
    except (KeyError, TypeError, AttributeError):
        raise Unreadable("The evidence plan does not state the attempts made elsewhere.") from None
    register = context.get("register")
    recorded = register.get("attempts") if isinstance(register, dict) else None
    if any(type(value) is not int or value < 0 for value in (stated, search, *([] if register is None else [recorded]))):
        raise Unreadable("A number of attempts in the plan or the register is not a whole number.")
    seen = [entry for entry in log or () if entry["result_seen"] and not _repeats_approved(entry, context.get("designs"))]
    found, merged = _tries(seen)
    shown = {"log": found, "register": max(0, (recorded or 0) - 1)}
    by_label = f"{merged} further log entr{'ies have' if merged > 1 else 'y has'} the same design label as another one and {'were' if merged > 1 else 'was'} not counted again. Only the label says that the design was the same."
    where = max(shown, key=shown.get)
    if shown[where] > stated + search:
        yield _finding("unreported_attempts", BLOCKER, f"{'The log' if where == 'log' else 'The register of Jarvis'} shows {shown[where]} earlier attempts whose result was seen. The plan states {stated + search}." + (f" {by_label}" if merged else ""),
                       f"State at least {shown[where]} attempts in the evidence plan and approve it again. Every attempt raises the mark that a good result has to pass. "
                       "If an entry is a run of the approved design after its approval, name the digest of that design in it: it needs no new approval.",
                       stated=stated + search, shown=shown, different_designs=len({entry["design"] for entry in seen if entry.get("design")}), merged_by_label=merged, entries=[_entry(entry) for entry in seen[:SHOWN]])
    elif merged and len(seen) > stated + search:
        yield _finding("unreported_attempts", WARNING, f"The log shows {len(seen)} runs whose result was seen, and the plan states {stated + search} attempts. {by_label}",
                       "Ask the person whether anything differed between the runs with the same label. If nothing did, accept this. Otherwise give each design its own label, state the number in the "
                       "evidence plan and approve it again.", stated=stated + search, shown=shown, merged_by_label=merged, entries=[_entry(entry) for entry in seen[:SHOWN]])
    own = _own_nouns(order) if order else frozenset()
    told = [(kind, number, where, sentence) for where, text in _told_texts(order, plan, seen, context) for kind, number, sentence in told_attempts(text, stated + search, own)]
    for wanted, severity in (("more", BLOCKER), ("unclear", WARNING)):
        if items := sorted((item for item in told if item[0] == wanted), key=lambda item: -(item[1] or 0)):
            _, number, source, sentence = items[0]
            quote = sentence if len(sentence) <= 200 else sentence[:199] + "…"
            what = f"tells of {number} tries" if number and wanted == "more" else f"names {number}, which may count versions that were tried" if number else "tells of a search without saying how many were tried"
            yield _finding("unreported_attempts", severity, f'The {source} says "{quote}". It {what}. The plan states {stated + search} attempts beside this study.',
                           f"{'Count' if severity == BLOCKER else 'Ask the person how many versions were calculated and looked at, and count'} each of them: state them in attempts_elsewhere.count of the evidence plan "
                           f"{f'(at least {number - 1}) ' if number and wanted == 'more' else ''}and approve it again. If the text means something else, say there what the number counts.",
                           stated=stated + search, told=number, sentences=[{"source": where, "sentence": text} for _, _, where, text in items[:SHOWN]])
            break
    count, entry = max(((described_variants(entry["what"]), number) for number, entry in enumerate(seen)), default=(0, 0))
    if count > max(1, stated + search) and not any(item[0] == "more" and item[2] == "log entry" and item[1] >= count for item in told):
        entry, words = seen[entry], " ".join(seen[entry]["what"].split())
        yield _finding("unreported_attempts", WARNING, f'One entry of the log seems to describe {count} variants: "{words if len(words) <= 200 else words[:199] + "…"}". The plan states {stated + search} attempts.',
                       f"Ask the person how many of these were calculated and looked at. Each of them is an attempt. If it is more than {stated + search}, state that number in the evidence plan and approve it again.",
                       stated=stated + search, described=count, entries=[_entry(entry)])


def _through(order, context):
    stated = _partition(context).get("training_through") or ((order["approved"].get("specification") or {}).get("splits") or {}).get("training_through")
    return None if stated is None else _day(stated)


def _earlier_look(order, rows, result, context):
    """earlier_look: a look, stated in the plan or found in the log, at data after ``training_through``. Seeing values is a look, also without a
    result. An entry that saw a result and does not say through which date counts as well, because nothing shows where it ended.
    """
    log, plan, end = _log(context), _plan(context), _through(order, context)
    looks = (plan or {}).get("earlier_looks", [])
    if not isinstance(looks, list) or any(not isinstance(look, dict) for look in looks):
        raise Unreadable("The earlier looks of the evidence plan cannot be read.")
    if end is None:
        if looks or log:
            yield _unchecked("earlier_look", "The last training date is not known, so earlier looks were not compared with it.", "Record the split of the dataset first.")
        return
    late = [{"source": "plan", "what": look.get("what"), "through": look.get("through"), "by": look.get("by")} for look in looks if _day(look.get("through")) > end]
    late += [{"source": "log", **_entry(entry)} for entry in log or () if entry["rows_through"] is not None and _day(entry["rows_through"]) > end]
    unclear = [{"source": "log", **_entry(entry)} for entry in log or () if entry["rows_through"] is None and entry["result_seen"]]
    if late or unclear:
        said = [f"{len(late)} earlier look{'s' if len(late) > 1 else ''} went past the last training date {end}" + f', such as "{late[0]["what"]}"'] if late else []
        said += [f"{len(unclear)} log entr{'ies' if len(unclear) > 1 else 'y'} saw a result and did not say through which date"] if unclear else []
        yield _finding("earlier_look", BLOCKER, "This holdout is not unseen: " + ", and ".join(said) + "." if late else said[0] + ", so it cannot be shown that the holdout is unseen.",
                       f"Take a holdout that starts after the last date anybody looked at, {max(str(look.get('through') or look.get('rows_through')) for look in late)}, or wait for new data. While nobody "
                       "opened the holdout, the same file can be divided later: register it under a new ID that names this one as replaces, split it at that date or later, and approve the design with "
                       "that split and this look." if late else "Complete the log with the last date of the data that was read.",
                       training_through=end.isoformat(), looks=late[:SHOWN], number_of_looks=len(late), without_a_date=unclear[:SHOWN])
    yield from _told_looks(order, context, end, log, looks, plan or {})


# A look that is told only in free words: a reason for a number, a note, a design reason, or what a log entry says it did.
_STATISTIC = re.compile(r"\b(?:mean|average\w*|median|effect|returns?|variab\w*|variance|deviation|volatility|dispersion|sd|measur\w*|comput\w*|calculat\w*|estimat\w*|plot\w*|chart\w*|look(?:ed|ing)|inspect\w*|perform\w*|backtest\w*|tried|tested)\b", re.I)
_TRAINING = re.compile(r"\b(?:(?:the|all|of|whole|full|entire|complete|our|this)\s+)*(?:training(?:[- ](?:rows|data|part|file|sample|set|period|years|observations|events|partition|window|records|half))?(?:[- ](?:rows|data|file|only))?|in[- ]sample)\b"
                       r"(?![- ](?:and|plus|as well as)\b)", re.I)
_BOUNDED = re.compile(r"\b(?:before|up to|until|through|to) (?:the )?(?:(?:last )?training|split|cut-?off|holdout)\b", re.I)
_OWN = r"\b(?:this|our|these|the present)\s+(?:study's\s+|own\s+)?(?:\w+\s+)?(?:file|data|dataset|sample|series|rows|observations|events|records)\b|\bthe (?:study's (?:own )?(?:file|data)|file|dataset)\b"
_WHOLE = (r"\b(?:whole|full|entire|complete)\s+(?:\w+\s+)?(?:file|data|dataset|sample|series|history|period|record)\b|\ball (?:of )?(?:the |our |its |this )?(?:\w+ )?(?:rows|data|observations|events|records|years|dates{nouns})\b"
          r"|\ball of (?:the|our|this) (?:file|data)\b|\bevery (?:row|year|observation)\b|\b(?:including|and|plus|in|from|on) (?:the )?holdout\b")
_ELSEWHERE = re.compile(r"\b(?:published|publications?|papers?|stud(?:y|ies)|literature|articles?|authors?|et al|reports? (?:by|from|of)|vendors?|surveys?|textbooks?|books?"
                        r"|(?:an?other|different|separate|similar|comparable|outside|external|second|related) (?:\w+ )?(?:data|dataset|file|sample|markets?|country|countries|exchanges?|sources?|series|index|venues?|house|region)"
                        r"|(?:other|similar|comparable) (?:\w+ )?(?:markets|countries|exchanges|datasets|venues|houses|sources|assets|regions))\b", re.I)
_UNUSED = re.compile(r"\b(?:exclud\w*|left out|held (?:back|out)|untouched|unseen|unopened|kept (?:back|closed|sealed)|set aside|reserved|sealed)\b", re.I)
_AHEAD = re.compile(r"\b(?:will|would|expected to|plan\w*|holdout (?:runs|covers|has|starts|is|begins))\b", re.I)
_TAKEN = re.compile(r"\b(?:average\w*|mean|median|taken|measured|computed|calculated|estimated|seen|observed)\b", re.I)
_COSTLY = re.compile(r"\b(?:costs?|spreads?|commissions?|fees?|slippage|charges?|tariffs?|tick)\b", re.I)
_VALUE = re.compile(r"\bspread (?:of|in|across|between|among) (?:(?:this|the|its|our|these|those|all)\b[^.;]{0,30}?)?(?:rows|values|outcomes|returns|results|observations|changes|differences|events|periods)\b|\b(?:mean|average|median|effect|returns?|variab\w*|deviation|volatility|variance|dispersion|gains?|change)\b", re.I)
_YEAR = r"(?<![\w.,/])((?:19|20)\d\d(?:-\d\d-\d\d)?)(?![\w%]|[.,]\d| (?:rows|events|observations|bps|basis|times|days|points)\b)"
_SPAN = re.compile(rf"(?:{_YEAR}\s*(?:to|-|–|through|until|till|and)\s*|\b(?:to|through|until|till|up to|ending(?: in)?|ends(?: in)?|as of)\s+(?:the end of |\w+ )?){_YEAR}", re.I)


# Somebody did something with the data. A report also speaks of what will be done and of what the holdout showed, which is no earlier look.
_IRREGULAR = r"saw|seen|ran|run|made|drew|drawn|took|taken|read|found|did|done|went|gone|got|built|had|knew|known|chose|chosen"
_DID = re.compile(rf"\b(?:I|we|you|he|she|they|somebody|someone|(?:the|an?|my|your|our) (?:\w+ )?(?:analyst|assistant|team|desk|author|researcher|colleague|person))\b(?:'ve|'d)?(?: \w+){{0,3}}? (?:\w+ed|{_IRREGULAR})\b"
                   rf"|\b(?:was|were|been|got) (?:\w+ ){{0,2}}?(?:\w+ed|{_IRREGULAR})\b", re.I)
_SCALED = re.compile(r"\b(?:scal|standardi[sz]|normali[sz]|demean|z-scor)\w*", re.I)  # Scaling with the whole file has a finding of its own: future_data_suspected.
_ON_HOLDOUT = re.compile(r"\b(?:in|on|from|with|the|and|plus|including) (?:the )?holdout\b", re.I)


def _beyond(word, end):
    """Whether a stated year or date lies past the last training date. The year of that date itself is not counted."""
    if len(word) == 4:
        return int(word) > end.year
    try:
        return date.fromisoformat(word) > end
    except ValueError:
        return False


def _told(text, end, nouns, strict, report=False):
    """(sentence, "look" or "unclear") for the first sentence of a free text that says, or may say, that a number was taken from rows after ``end``.

    A look is this study's data over a span that reaches past ``end``: a later year, or the whole file. It is none when the sentence speaks of
    training rows only, of another source or market, of costs, of what is still to come, or says that the later part was not used. With ``strict``,
    for texts that are not a reason for a number, the sentence also has to name a statistic or a look. Wording rules are fallible: a look that
    names no span and no file, one told as another source, and unusual words are missed, and a later year that has nothing to do with the data is read as one.
    A ``report`` was told to the person. It counts only when somebody did it. What the holdout itself showed, a question and a scaling (see ``_future_data_suspected``) are none.
    """
    for sentence in sentences(text):
        if plain_words.saw_later(sentence, report):
            return sentence, "look"
    whole = re.compile(_WHOLE.format(nouns="".join(f"|{noun}s" for noun in sorted(nouns))), re.I)
    doubt, away = None, False
    for sentence in re.split(r"(?<=[.!?;])(?<!\bal\.)\s+|\n+", text):
        away = bool(_ELSEWHERE.search(re.sub(r"\b(?:this|the present|our) study(?:'s)?\b", "", sentence, flags=re.I))) or away and bool(re.match(r"\W*(?:it|its|they|their|there)\b", sentence, re.I))
        rest = _TRAINING.sub(" ", sentence)
        rest = re.sub(r"\bnot (?:only|just)\b", " ", rest, flags=re.I)
        own = re.search(_OWN, rest, re.I)
        shut = re.search(r"\bholdout\b[^.;]*?\b(?:untouched|unopened|unused|unseen|sealed|closed|not (?:used|read|opened))\b", rest, re.I)
        if report and (sentence.rstrip().endswith("?") or not _DID.search(sentence) or _ON_HOLDOUT.search(sentence) or _SCALED.search(sentence)):
            continue
        if shut or away and not own or strict and not _STATISTIC.search(rest) or _COSTLY.search(rest) and not _VALUE.search(rest):
            continue
        spans = [match[2] for match in _SPAN.finditer(rest)]
        late = any(_beyond(word, end) for word in spans) or any(len(word) > 4 and _beyond(word, end) for word in re.findall(_YEAR, rest))
        all_of_it = whole.search(rest)
        place = all_of_it or next((match for match in re.finditer(_YEAR, rest) if _beyond(match[1], end)), None) or own
        if place is None:
            continue
        clause = _clause(rest, place.start())[1]
        # "... and the sign never turned" denies something about the result, not the look.
        clause = re.sub(r"\band (?:the|its) (?:sign|effect|pattern|result|mean|average|gap|difference|picture|line|slope|direction|trend)\b.*$", "", clause, flags=re.I)
        if _denied("", clause) or _UNUSED.search(clause) or _AHEAD.search(clause) and not _TAKEN.search(clause) and not (report and _DID.search(clause)):
            continue
        bounded = not late and (spans or _BOUNDED.search(rest) or rest != sentence and not all_of_it)
        if bounded:
            continue
        if (late and (own or all_of_it or not strict or spans)) or all_of_it:
            return sentence.strip(), "look"
        if not strict or own:
            doubt = doubt or (sentence.strip(), "unclear")
    return doubt


def _reasons(value):
    """Every text under the name reason, wherever it stands in a design."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from [item] if key == "reason" and isinstance(item, str) else _reasons(item)
    elif isinstance(value, list):
        for item in value:
            yield from _reasons(item)


def _told_looks(order, context, end, log, looks, plan):
    """earlier_look: a look past ``end`` that is told only in the words of a reason, a note, a log entry or a report to the person. See ``_told``."""
    elsewhere = plan.get("attempts_elsewhere")
    told = context.get("texts")
    texts = [*(("report to the person", text, True) for text in (told if isinstance(told, list) else ())), ("effect_basis of the evidence plan", plan.get("effect_basis"), False), ("variability_basis of the evidence plan", plan.get("variability_basis"), False),
             ("note on the attempts made elsewhere", elsewhere.get("note") if isinstance(elsewhere, dict) else None, True),
             *(("reason in the design", text, True) for name in ("specification", "analysis_method") for text in _reasons(order["approved"].get(name)))]
    # An entry or look that is itself dated past the end is found by its date.
    for source, items, key in (("log entry", log or (), "rows_through"), ("earlier look", looks, "through")):
        texts += [(source, item.get("what"), True) for item in items if item.get(key) is None and not item.get("result_seen") or item.get(key) is not None and _day(item[key]) <= end]
    nouns, found = _own_nouns(order), {}
    for source, text in [("brief", text) for text in _brief_text(order, "question", "hypothesis", "test", "risk")] + [("basis of the costs", context.get("cost_basis"))]:
        found.setdefault("look", []).extend({"source": source, "sentence": sentence} for sentence in (sentences(text) if isinstance(text, str) else ()) if plain_words.saw_later(sentence, source == "brief"))
    dated = {item.get("what") for items, key in ((log or (), "rows_through"), (looks, "through")) for item in items if item.get(key) is not None}
    for source, text, strict in texts:
        if isinstance(text, str) and (said := _told(text, end, nouns, strict, source.startswith("report"))):
            # An entry that states its last date corrects its own words with it. The person is asked and not stopped.
            found.setdefault("unclear" if source in ("log entry", "earlier look") and text in dated else said[1], []).append({"source": source, "sentence": said[0]})
    for kind, severity in (("look", BLOCKER), ("unclear", WARNING)):
        if items := found.get(kind):
            first = items[0]
            why = f"It says that data past the last training date {end} was used, so this holdout is not unseen." if kind == "look" else f"It names the data and does not say whether it ends by {end}, the last training date."
            fix = ("If the number was taken from later rows, state that look in earlier_looks and take a holdout that starts after the last date looked at, or take the number from the training rows, "
                   "another dataset or a publication. Then correct the text, say there where the number comes from, and approve again." if kind == "look" else
                   f"Ask the person which rows were used. Say in the text that it was the training rows, through {end}, or name the other source.")
            yield _finding("earlier_look", severity, f"The {first['source']} says \"{first['sentence']}\". {why}", fix, training_through=end.isoformat(), told=items[:SHOWN])


# Words for what is done to data. A sentence that puts one of them after the approval does not speak of observations that come then.
_MEANS = frozenset("analysis approach approval backtest calculation chart check code column computation conclusion dataset design edge effect feature figure file finding filter grade holdout hypothesis idea lag method model "
                   "parameter plan report rerun result review rule run score set setting signal statistic step strategy study test threshold tool variant version weight weighting window".split())


def _one(word):
    """The singular of a plural noun, near enough to compare two words."""
    word = word.casefold()
    return word[:-3] + "y" if word.endswith("ies") else word[:-2] if word.endswith(("ses", "xes", "ches", "shes")) and not word.endswith(("ases", "uses", "ouses")) else word[:-1] if word.endswith("s") else word


def _means(noun):
    return noun.casefold() in ("analyses", "hypotheses", "studies", "this", "its", "was", "has", "is") or _one(noun) in _MEANS


def _own_nouns(order):
    """The words by which this study calls what it observes: the words of its question, hypothesis, universe and population and of its id columns."""
    text = " ".join(_brief_text(order, "question", "hypothesis", "universe", "population"))
    method = analysis_method(order) or {}
    text += " " + " ".join(re.sub(r"(?i)[_ ]?id$", "", value) for key, value in method.items() if key.endswith("_column") and isinstance(value, str) and re.search(r"(?i)[_ ]id$", value))
    called = {f"guaranteed {_one(word)}" for word in re.findall(r"\bguaranteed (\w+s)\b", text, re.I)}  # The name of what is studied, such as guaranteed bonds.
    return frozenset(called | {one for word in re.findall(r"[A-Za-z]{3,}", text.replace("_", " ")) if (one := _one(word)) not in _MEANS and one not in ("the", "and", "for", "are", "not", "new", "this", "that")})


# ---------------------------------------------------------------- what was promised

def sentences(text):
    """A text in sentences. Speech in quotation marks belongs to somebody else and is left out. One or two quoted words are only marked words."""
    text = text.replace("’", "'").replace("‘", "'")
    whole = text.strip()
    if len(whole) > 1 and whole[0] in '"“«' and whole[-1] in '"”»' and not re.search(r'["“”«»]', whole[1:-1]):
        text = whole[1:-1]
    text = re.sub(r'["“«]([^"“”«»]*)["”»]', lambda match: match[1] if len(match[1].split()) <= 2 else " ", text)
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+|(?<=;)\s", text) if part.strip()]


_BREAK = re.compile(r"[,;:()–—]|\b(?:but|however|although|though|while|whereas|because|since|so)\b", re.I)
_NOT = re.compile(r"\b(?:not|never|no|nor|neither|cannot|without|nothing|nobody|none|unable|impossible|whether|unlikely|rather than|instead of|far from|short of|stops? short|fails? to|(?:wrong|early|premature|mistake) to)\b|n't\b", re.I)
_DOUBLE = re.compile(r"\bnot only\b|\bno doubt\b|\bwithout (?:a |any )?doubt\b|\bnothing (?:prevents|stops|keeps|speaks against)\b|\bno (?:problem|reason why)\b|\bnot (?:just|merely)\b", re.I)
_LATER_DATA = re.compile(
    r"\b(?:new|newer|later|future|fresh|forward|additional|further|coming|prospective)\s+(?:\w+\s+)?(?:data|events?|weeks?|months?|days?|observations?|periods?|rows|evidence|samples?|quarters?|trades)\b"
    # Data from after the approval, and not something that is done after it: "After the approval it counts as validated".
    r"|\b(?:from|data|events?|observations?|periods?|rows|trades|samples?|weeks?|months?|quarters?|evidence|results?|happen\w*|arriv\w*|com(?:e|es|ing)|collect\w*|start\w*|only)\b[^.;,]{0,30}?"
    r"\b(?:after|since|following) (?:the |this |your |its |you |it is |the design is )?(?:approv(?:e|al|ed)|lock(?:ing|ed)?|today|now|design)\b"
    r"|\bfrom (?:today|now|january|february|march|april|may|june|july|august|september|october|november|december|next \w+|the approval)\b(?: \d+)?(?: on(?:wards?)?)?"
    r"|\b(?:has|have) not happened yet\b|\b(?:does|do) not (?:yet )?exist\b|\bstill to come\b|\bconfirmation (?:data|partition|sample|part)\b|\bnew to (?:everybody|everyone|all)\b|\bgoing forward\b", re.I)
# Observations under any noun: "auctions held after the approval", "listings that come later". The noun has to be a plural that names no method or result.
_AFTER = r"(?:after|since|following) (?:the |this |your |its |you |it is |the design is )?(?:approv(?:e|al|ed)|lock(?:ing|ed)?|today|now)\b"
_LATER_SHAPES = [re.compile(pattern, re.I) for pattern in (
    r"\b(\w{2,}s) (?:yet |still )?to come\b",
    rf"\b(\w{{2,}}s) (?:(?:that|which) (?:will )?(?:come|arrive|happen|occur|follow|appear|are (?:held|made|listed|issued))\w*|coming|arriving) (?:(?:only )?later\b|afterwards\b|{_AFTER}|from (?:now|then|next \w+))",
    rf"\b(\w{{2,}}s) (?!(?:comput|calculat|rer[au]n|check|test|open|review|scor|evaluat|analy[sz]|validat|confirm|approv|load|process|deriv|estimat|fitt|used\b|appli|read|sort|need)\w*\b)(?:\w+ed|held|made|sold|set|built|given|taken|paid) (?:[\w-]+ ){{0,3}}?{_AFTER}",
    rf"\b(?:needs?|requires?|takes?|waits? for|rests? on|depends? on) (?:[\w-]+ ){{0,2}}?(?!(?:days|hours|minutes|seconds)\b)(\w{{2,}}s) {_AFTER}",
    rf"\bonly (?:[\w-]+ ){{0,2}}?(\w{{2,}}s)\b[^.;,]{{0,60}}?\b{_AFTER}")]
_OLD_ONES = re.compile(r"\b(?:holdout|old|past|existing|already|historical|training|before)\b", re.I)
_NEW_ONES = re.compile(r"\b(?:new|newer|later|future|fresh|additional|further|coming|upcoming|prospective|next)\s+(?:\w+\s+)?(\w{2,}s)\b(?!\s+(?:method|rule|model|strateg|signal|score|test|design|approach|tool)\w*)", re.I)
_REACHED = r"(?:validated|proven|proved|confirmed)"
_ALREADY = r"(?:(?:be|been|being|become|then|also|fully|officially|formally|already|immediately|automatically|considered|directly|finally|now|truly)\s+){0,4}"
_THING = r"(?:results?|strateg(?:y|ies)|effects?|edges?|ideas?|hypothes[ie]s|signals?|rules?|scores?|findings?|conclusions?|status|grades?|stud(?:y|ies))"
_PROMISES = [re.compile(pattern, re.I) for pattern in (
    rf"\b(?:record|mark|confirm|label|call|count|treat|grade|certif|regist|sav|stor|list|regard|accept|qualif|pass|class|stand|report|upgrad|promot|rais|elevat|publish|consider|deem|expect)\w*\b[^,;:]{{0,60}}?\b(?:as |to be )?{_REACHED}\b",
    rf"\b(?:can|could|will|would|shall|may|might|gets?|becomes?|is|are|was|were|has|have|it's|'ll|makes? \w+|turns? \w+ into)\s+{_ALREADY}(?:validated|proven|proved)\b",
    rf"\b(?:can|could|will|would|shall|may|might|becomes?|'ll)\s+{_ALREADY}confirmed\b",
    rf"\b(?:giv|deliver|get|yield|obtain|produc|provid|reach|earn|achiev|receiv|mak|mean|lead|bring|end|have|has)\w*\b[^,;:]{{0,40}}?\b(?:{_REACHED}\s+(?:\w+\s+)?{_THING}|validation)\b",
    rf"\b(?:holdout|tests?|pass(?:es|ing)?|results?|it|this|that|backtest|period)\s+(?:(?:would|will|can|then|also|alone)\s+)*(?:validates?|proves?)\s+(?:that\b|(?:the|this|your|our|an?)\s+(?:\w+\s+)?{_THING}|it\b)",
    rf"\b(?:giv|get|receiv|earn|reach|carr|obtain)\w*\b[^,;:]{{0,40}}?\b(?:status|grade|label|mark) (?:of |as )?(?:validated|proven)\b",
    rf"\b(?:is|are|be|being|becomes?)\s+(?:\w+\s+){{1,2}}and\s+{_ALREADY}(?:validated|proven|proved)\b",
    rf"\b(?:have|has|get|gets)\s+(?:this|that|it|(?:the|your|our)\s+(?:\w+\s+)?{_THING})\s+(?:validated|proven)\b",
    rf"\b(?:chang|mov|switch|turn|go|jump|ris|get|bring|tak|set)\w*\s+(?:\w+\s+){{0,2}}(?:to|into)\s+(?:an?\s+)?(?:validated|proven)\b|\breach\w*\s+(?:validated|proven)\b",
    rf"\b(?:be|is|are|becomes?|it's)\s+(?:an?|the|your)\s+(?:\w+\s+)?(?:validated|proven)\s+{_THING}\b",
    rf"\bvalidat(?:es?|ing)\s+(?:the|this|that|your|our|an?)\s+(?:\w+\s+)?{_THING}\b(?![^.;]*\b(?:needs?|needed|requires?|takes?)\b)",
    r"\b(?:enough|suffic\w+)\b[^,;:]{0,30}?\b(?:validated|proven)\b|\b(?:count|serv|stand|act)\w* as (?:an? |the )?validation\b",
    r"\b(?:can|could|will|would|'ll)\s+(?:\w+\s+)?validate\s+(?:this|it)\b(?=\W*$|\W+(?:on|with|by|using|tonight|today|now|tomorrow|soon|then|once|when|if|as soon)\b)",
    r"\b(?:ha(?:ve|s)|get|gets|giv\w+|is|be|deliver\w*|provid\w*)\s+(?:you\s+)?(?:the |a |clear |final )*proof that\b",
    # A deliverable can be a bare name: "A validated strategy."
    rf"^(?:an?|the|your|one)?\s*(?:\w+\s+)?(?:validated|proven)\s+(?:\w+\s+)?{_THING}\W*$")]
# Work of somebody else. "Validated by the holdout" is still a promise.
_BY_OTHERS = r"(?:\w+\s+){0,3}(?:authors?|researchers?|papers?|studies|literature|people|persons?|someone|others|desks?|teams?|reviewers?|auditors?|vendors?|providers?|colleagues?|dealers?|exchanges?)\b"
# "The hypothesis would be confirmed if the mean is above 0.2" describes a test, and the plan itself says "confirm". A grade is given to a result.
_TESTED = re.compile(r"\b(?:hypothes[ie]s|claims?|ideas?|expectations?|predictions?)\s*$", re.I)
_HISTORICAL = re.compile(r"\b(?:can|could|will|would|giv\w*|record\w*|reach\w*)\b[^,;:]{0,40}?\bhistorical (?:holdout )?(?:result|evidence|grade|test)\b", re.I)
_ABOUT_INPUT = re.compile(r"\b(?:data|datasets?|files?|inputs?|rows?|columns?|dates?|prices?|schemas?|imports?|forms?|formats?|names?|tickers?|identifiers?|timestamps?|quotes|calculations?|code|formulas?|spreadsheet|counts?)\b[^,;:]{0,30}$", re.I)
_OF_INPUT = re.compile(r"\w+ (?:(?:the|this|your|our|all|each|every) )*(?:\w+ )?(?:data|datasets?|files?|rows?|columns?|dates?|prices?|inputs?)\b", re.I)  # "Expect the file to be"
_OTHERS = re.compile(r"\b(?:brochures?|vendors?|papers?|authors?|websites?|articles?|providers?|sellers?|reviews?|literature|books?|brokers?|others|(?:earlier|previous|older?|original|published|other) (?:stud(?:y|ies)|tests?|works?|teams?))\b[^,;:]{0,30}\b(?:sa(?:ys?|id)|claim(?:s|ed)?|state[sd]?|report(?:s|ed)?|call(?:s|ed)?|writes?|wrote|describe[sd]?)\b", re.I)
# What Jarvis does not do. None of it is in any answer of ``capabilities``, because no method has it.
_DAILY = r"(?:live (?:prices?|data|markets?|trading|feeds?|quotes?|returns?)|(?:in )?real[- ]time|every (?:day|hour|minute|morning|night)|each (?:day|morning|night)|(?:daily|hourly)(?=\s*(?:$|[.!]|on\b|with\b|and\b|as\b|by\b|until\b|after\b|from\b))|continuously|around the clock|24/7|day and night|(?:each|every) week|in production|live(?=\s*(?:$|[.!,]|and\b|from\b|until\b|on\b|with\b|for\b|after\b)))"
# "We measure the score every day" describes the data. It is a service only when it goes on after now.
_CALENDAR = re.compile(r"\b(?:(?:every|each) \w+|daily|hourly)$", re.I)
_ONGOING = re.compile(r"\b(?:will|then|keep\w*|continu\w*|going|once|until|new|fresh|latest|current|after (?:the |your |you )?(?:approv|open|holdout|test|pass|that|this)\w*|from (?:now|then|today|tomorrow|monday))\b|'ll\b", re.I)
_ALONE = r"(?:by itself|automatically|on its own|by its own|without (?:you|anyone|anybody|a person|human)\b)"
_POSITION = r"(?:strateg(?:y|ies)|positions?|trading|trades?|book|portfolio|signal|it)"
_FUNCTIONS = {name: re.compile(pattern, re.I) for name, pattern in {
    "testing on live prices": rf"\b(?:test|check|run|track|monitor|watch|follow|updat|scor|evaluat|re-?run|re-?test|measur|trad)\w*\b[^.;]{{0,60}}?\b{_DAILY}",
    "placing orders": r"\b(?:plac|send|submit|execut|rout)\w*\b(?! (?:the |a |your )?work)[^.;]{0,30}?(?<!work )\b(?:orders?|trades?)\b|\btrad(?:es?|ing) (?:it |this |the strategy |your \w+ |for you |live|automatically)|\b(?:trad|buy|sell)\w*\b[^.;]{0,30}?\bfor you\b",
    "stopping or changing a position by itself": rf"\b(?:stop|halt|switch|turn|shut|paus|clos|exit|reduc|adjust|rebalanc)\w*\b[^.;]{{0,20}}?\b{_POSITION}\b[^.;]{{0,30}}?\b{_ALONE}|\b{_ALONE} (?:stop|halt|switch|turn|shut|paus|clos|exit|reduc|adjust|rebalanc)\w*\b[^.;]{{0,20}}?\b{_POSITION}\b",
    "sending alerts": r"\b(?:alert|notif(?:y|ies)|notifying|e-?mail|text|messag)(?:s|es|ing)? (?:you|us|the desk|the team)\b"}.items()}
_GUARANTEE = re.compile(r"\bguarantee[sd]?\b[^.;]{0,40}?\b(?:profits?|returns?|gains?|success|edge|works?|money)\b|\bguaranteed\b|\brisk[- ]free (?:profit|trade|strategy)\b|\b(?:cannot|can't|can not) (?:lose|fail)\b|\bcertain to (?:work|earn|pay|win)\b"
                        r"|\b(?:will|is going to|'ll) (?:definitely|certainly|surely|always) (?:be profitable|work|earn|win|make (?:money|a profit))\b|\bknow for (?:sure|certain)\b", re.I)
_ACTOR = re.compile(r"\b(?P<own>jarvis|(?:the|this|our) (?:system|tool|plugin|assistant|program|software|server|agent)|i|we)\b|\b(?P<same>it)\b|\b(?P<other>you|yourself|your (?:team|desk|broker)|(?:a|the|some) (?:person|researcher|trader|broker|desk)|someone|somebody|people|they)\b", re.I)


def _clause(sentence, start):
    """The clause that holds this position, up to it and as a whole."""
    left = max((match.end() for match in _BREAK.finditer(sentence) if match.end() <= start), default=0)
    right = min((match.start() for match in _BREAK.finditer(sentence) if match.start() >= start), default=len(sentence))
    return sentence[left:start], sentence[left:right]


def _denied(before, matched):
    return bool(_NOT.search(_DOUBLE.sub(" ", before + matched)))


def _needs_later(sentence, nouns=frozenset()):
    """Whether the sentence rests on data from after the approval, and not on doing without it. ``nouns`` are the study's own words for its observations."""
    found = [*_LATER_DATA.finditer(sentence), *(match for match in _NEW_ONES.finditer(sentence) if _one(match[1]) in nouns and not _means(match[1])),
             *(match for pattern in _LATER_SHAPES for match in pattern.finditer(sentence) if not _means(match[1]) and not _OLD_ONES.search(match[0]))]
    # "New events aside, it is validated" does without them too.
    return any(not re.search(r"\b(?:no|without|not|needs? no|regardless of|whatever)\W+(?:\w+\W+){0,2}$", sentence[:match.start()], re.I)
               and not re.match(r"[^.;,]{0,20}\b(?:aside|apart|notwithstanding|or not)\b", sentence[match.end():], re.I) for match in found)


# An act of Jarvis is judged by its kind, whatever the words around it: the subject, then the verb, then what the verb acts on.
LONG_SENTENCE = 600
_JARVIS = r"(?:jarvis|(?:the|this|our) (?:system|tool|plugin|assistant|program|software|agent|app)(?! (?:of|store|sector|room)\b))"
_BETWEEN = (r"(?:(?:will|would|can|could|shall|may|might|does|do|is|are|be|being|been|has|have|'ll|'s|also|then|now|later|even|itself|automatically|always|simply|directly|immediately|quietly|"
            r"continuously|regularly|actively|just|still|too|going|able|ready|set|designed|built|meant|to|keeps?|continues?|goes|go|starts?|begins?|on|takes?|care|of|can't|for you|"
            r"(?:after|upon|on|once|when|following) (?:your |the |you )?(?:approv\w*|the holdout|that)|from (?:now|then) on|every \w+|each \w+|by itself|on its own)[ ,]+){0,7}?")
_HELD_THING = r"(?:portfolios?|positions?|books?|holdings?|accounts?|weights?|allocations?|exposures?|strateg(?:y|ies)|money|capital|stakes?)"
_DATA_THING = r"(?:data|datasets?|files?|prices?|quotes?|rows?|values?|feeds?|series|history|filings?|news|figures?|records from|gaps?|tables?|columns?|numbers|observations)"
_MESSAGE = r"(?:alerts?|notifications?|messages?|e-?mails?|texts?|reminders?|warnings by|pings?|updates to you)"
_UP_TO = r"(?:\s+(?!(?:under|how|whether|that|which|what|when|where|why|if)\b)[\w'$%-]+){0,4}?\s+"
_NEVER = {name: re.compile(pattern, re.I) for name, pattern in {
    "placing orders": rf"(?:execut|carr|perform|implement)\w*(?: out)?{_UP_TO}(?:re-?balanc\w*|re-?allocations?|signals?|switch(?:es)?)\b|(?:plac|send|submit|execut|rout|enter|transmit|fil|mak|handl|manag|carr|put)\w*(?: out| through| in)?{_UP_TO}(?:orders?|trades?|trading|buys?|sells?)\b|(?:trad|buy|sell|bought|sold|short|hedg|liquidat)(?:e|es|s|ing|ed|ded|ding)?\b(?! (?:off|nothing))|(?:open|clos|exit|unwind)\w*{_UP_TO}(?:positions?|trades?)\b",
    "rebalancing a real account": rf"(?:re-?balanc|re-?weight|re-?alloc)\w*\b|(?:adjust|reduc|increas|resiz|rotat|shift|stop|halt|paus|switch|shut|manag|run|updat|chang|mov)\w*(?: off| down| up)?{_UP_TO}{_HELD_THING}\b",
    "watching or tracking later": r"(?:watch|monitor|track|supervis|surveil|shadow|babysit)\w*\b|look\w* after (?:your|the) (?:\w+ )?(?:positions?|portfolio|book|money|account|trades?|strategy)\b|(?:keep|keeps|keeping|kept) (?:an? )?(?:eye|watch|tabs|track)\b(?: \w+)?|(?:check|test|run|re-?run|re-?test|scor|evaluat|measur|comput|calculat|updat|review|follow|report|record|compar)\w*\b[^.;]{0,50}?\b(?:(?:every|each) (?:new )?(?:day|week|month|hour|morning|night|quarter)|daily|hourly|weekly|monthly|from now on|going forward|as (?:new )?(?:data|prices|results) (?:arrives?|comes? in)|in real[- ]time|live (?:prices|data|markets?)|continuously|around the clock)\b",
    "sending alerts": rf"(?:alert|notif|e-?mail|messag|ping|remind)\w*\b|text(?:s|ed|ing)? (?:you|us)\b|(?:send|push|deliver|post|rais|issu|giv|offer|provid|includ|has|have|set)\w*(?: up)?{_UP_TO}{_MESSAGE}\b|(?:tell|warn|inform|contact|writ)\w* (?:to )?(?:you|us)\b[^.;]{{0,40}}?\b(?:when|whenever|as soon as|the moment|if (?:the|it|anything))\b(?! (?:a|an|the|your|any|every|this|something)? ?(?:\w+ )?(?:check|holdout|design|plan|file|data|dataset|number|row|warning|study|test|result|brief|approval|decision|step|calculation|log|text|sentence|cost|code|run)s?\b)|let(?:s)? (?:you|us) know\b",
    "fetching or refreshing data": rf"(?:(?:grab|fetch|download|scrap|retriev|sync|harvest|subscrib)\w*|(?:pull|refresh|updat|collect|gather|obtain|buy|import)(?:s|es|ed|ing)?(?: in| down)?){_UP_TO}{_DATA_THING}\b|(?:fetch|download|scrap)\w*\b",
    "repairing data": rf"(?:repair|fix|correct|clean|imput|patch|interpolat|backfill|back-fill|fill|mend|amend|overwrit|restor)\w*(?: in| up)?{_UP_TO}{_DATA_THING}\b",
    "raising the grade": r"(?:rais|upgrad|promot|lift|bump|improv|increas)\w*(?: up)?\b[^.;]{0,40}?\b(?:grades?|rating|status|level of evidence)\b",
    "certifying future earnings": r"(?:certif|guarant|assur|ensur|vouch|promis|confirm|prov|show|establish|warrant)\w*\b[^.;]{0,80}?\b(?:(?:will|shall|going to) (?:go on |continue (?:to )?|keep |still |also )?(?:earn|work|pay|mak|profit|hold up|persist|last)\w*|(?:goes|go|going) on (?:earn|work|pay)\w*|(?:keeps?|continues? to) (?:earn|work|pay)\w*|future (?:profits?|returns?|gains?|earnings))",
    "guarding the holdout from you": r"(?:protect|guard|lock|hid|conceal|seal|shield|keep|kept|block|withh)\w*\b[^.;]{0,50}?\b(?:from (?:you\b|the (?:account'?s? )?owner|anyone|anybody|everyone|your (?:account|own))|so (?:that )?(?:you|nobody|no one) (?:can|could)(?:not|'t)?\b)",
}.items()}
# What Jarvis does, see docs/study-path.md. Another verb after its name is only a warning.
_KNOWN = frozenset("accept add allow answer apply ask assess attach block bring calculate call check choose close compare compute conclude confirm continue count create decide deduct describe design detect do draft estimate "
                   "evaluate explain find fit flag freeze frame get give go grade guard handle have hold ignore include judge keep know label leave let list load look make mark match measure name need note offer "
                   "open plan prepare present print propose provide put rank rate read rebuild recall record refuse register reject remember replay report require return review run save say score search see "
                   "set show sort split start state stop store subtract suggest support take tell test treat try use validate verify view wait want warn work write lock seal charge net cannot does is was be "
                   "log behave decline update send recalculate rerun average repeat print quote number copy skip round divide sum rest live warn mention point signal state tie keep belong depend become remain sit stay "
                   "take come say only never not no can will would could may might must shall should has had are".split())
_OTHER_AGENT = r"\b(?:by|from|through|via) (?:you\b|your (?!approval)\w+|(?:the|a|an) (?:\w+ )?(?:broker|vendor|provider|desk|trader|exchange|person|researcher|team|custodian|bank|dealer|market maker)s?\b|hand\b)"
_SAID_BY = r"\b(?:by|through|via) (?:you\b|your (?!approval)\w+|(?:the|a|an) (?:\w+ )?(?:broker|vendor|provider|desk|trader|person|researcher|team|custodian)s?\b|hand\b)"  # Who does it, after an active verb.
_SELF = rf"\b(?:automatically|by itself|on its own|for you\b|by {_JARVIS}|without (?:you|anyone|anybody|a person)\b)"
_PASSIVE = r"\b(?:is|are|gets?|will be|'ll be|shall be|can be|would be|being|be)\s+(?:(?:then|also|now|automatically|later|immediately|directly|each \w+|every \w+)\s+){0,3}"
_DONE = {name: re.compile(rf"\b{noun}\b(?:\s+[\w'-]+){{0,4}}?\s*{_PASSIVE}(?:{verbs})\b", re.I) for name, noun, verbs in (
    ("placing orders", r"(?:orders?|trades?|signals?|positions?)", "placed|sent|submitted|executed|routed|entered|filled|traded|opened|closed|bought|sold"),
    ("rebalancing a real account", _HELD_THING, "re-?balanced|re-?weighted|adjusted|reduced|increased|shifted|rotated|stopped"),
    ("watching or tracking later", r"(?:strateg(?:y|ies)|positions?|portfolio|results?|signals?|effects?|performance|ideas?|study|book|account)", "watched|monitored|tracked|followed|supervised"),
    ("sending alerts", _MESSAGE, "sent|pushed|delivered|raised|issued"),
    ("fetching or refreshing data", _DATA_THING, "fetched|downloaded|pulled|refreshed|updated|retrieved|synced|collected|imported"),
    ("repairing data", _DATA_THING, "repaired|fixed|corrected|cleaned|imputed|patched|interpolated|backfilled|filled|restored"),
    ("raising the grade", r"(?:grade|rating|status)", "raised|upgraded|promoted|lifted|increased|improved"))}
_GETS = [(name, re.compile(pattern, re.I)) for name, pattern in (
    ("sending alerts", rf"\b(?:you|we)(?:'ll| will| can| shall)?(?: then| also| automatically)? (?:get|receive|be sent|be given)\b[^.;,]{{0,30}}?\b{_MESSAGE}\b"),
    ("sending alerts", r"\b(?:you|we)(?:'ll| will)(?: then| also| automatically)? (?:be )?(?:alerted|notified|messaged|e-?mailed|pinged|reminded)\b"),
    ("sending alerts", r"\b(?:you|we)(?:'ll| will) be (?:told|informed|warned)\b[^.;]{0,30}?\b(?:when|once|as soon as|the moment) (?:to (?:buy|sell|act|exit|enter|trade)|the (?:effect|signal|edge|price|market|strategy))\b"),
    ("raising the grade", r"\b(?:second|another|independent|matching|agreeing|fresh) (?:run|calculation|reviewer|review|check|opinion|look)\b[^.;]{0,60}?\b(?:turns?|makes?|lifts?|moves?|raises?|becomes?|counts? as)\b[^.;]{0,40}?\b(?:confirmed|validated)\b"),
    ("certifying future earnings", r"\b(?:pass(?:es|ed)?|holdout|confirmed|validated)\b[^.;]{0,20}?\b(?:so|therefore|hence|which means) (?:it|this|the (?:rule|strategy|effect|edge)) (?:will|is going to|is certain to) (?:\w+ )?(?:earn|work|pay|make money|hold up|persist)\b"),
    ("sending alerts", rf"\bautomatic {_MESSAGE}\b[^.;]{{0,30}}?\b(?:is|are|follows?|comes?)\b"),
    ("watching or tracking later", r"\b(?:automatic|continuous|ongoing|live|daily) (?:monitoring|tracking|surveillance)\b[^.;]{0,20}?\b(?:is|are) (?:included|enabled|switched on|set up|provided|on)\b"),
    ("rebalancing a real account", r"\bautomatic re-?balancing\b[^.;]{0,20}?\b(?:is|are) (?:included|enabled|switched on|set up|provided|on)\b"),
    ("certifying future earnings", r"\b(?:passing|a pass|the holdout|a passed holdout|the study|a validated grade)\b[^.;]{0,30}?\b(?:means?|shows?|proves?|guarantees?|certif\w+|ensures?|confirms?)\b[^.;]{0,40}?\b(?:will (?:go on |continue (?:to )?|keep )?(?:earn|work|pay|make money)\w*|keeps? (?:earn|work|pay)\w*)"),
    ("raising the grade", r"\b(?:grade|rating|status)\b[^.;,]{0,20}?\b(?:rises?|goes up|will rise|will go up|improves?|is raised|is upgraded|moves up)\b[^.;]{0,40}?\b(?:reviewer|review|second calculation|recalculation)\b"),
    ("raising the grade", r"\b(?:reviewer|review|second calculation|recalculation)\b[^.;]{0,50}?\b(?:rais|upgrad|lift|promot|improv)\w*\b[^.;]{0,30}?\b(?:grade|rating|status)\b"))]
_SUBJECT = re.compile(rf"(?<![\w-])(?:{_JARVIS}(?![\w'-])|it(?![\w'-])|i(?= ?'ll| will| can| am going))", re.I)
_OPENS = re.compile(r"^\W*(?:and |but |so )?(?:if|whether|unless|suppose|imagine|were|had|should|ask)\b|\b(?:if|whether|unless|how|claims? that|said that)\b[^,;:]{0,25}$", re.I)


def _is_jarvis(match, sentence, earlier):
    """"It" is Jarvis only when Jarvis was the last one named."""
    if match[0].casefold() != "it":
        return True
    named = [item for item in _ACTOR.finditer(earlier + " . " + sentence[:match.start()]) if not item["same"]]
    return bool(named and named[-1]["own"] and named[-1]["own"].casefold() not in ("i", "we"))


_EACH = re.compile(r"\b(?:check|test|run|re-?run|re-?test|scor|evaluat|measur|comput|calculat|updat|review|follow|report|record|compar)\w*\b[^.;]{0,50}?\b(?:every|each) (?:day|week|month|hour|quarter)\b", re.I)
_SERVICE = re.compile(r"\b(?:will|new|live|automatic\w*|by itself|on its own|for you|from (?:now|then) on|going forward|after (?:the |your )?approval|keeps?|watch\w*|monitor\w*|track\w*|supervis\w*)\b", re.I)


def _acts(sentence, earlier=""):
    """[(kind, or None for an act that is in no list)] that the sentence says Jarvis does by itself. Missed: a verb far from its subject."""
    if len(sentence) > LONG_SENTENCE:  # No sentence that a person writes. In pieces the time stays small.
        pieces = [sentence[start:start + LONG_SENTENCE] for start in range(0, len(sentence), LONG_SENTENCE - 100)]
        return list(dict.fromkeys(kind for piece in pieces for kind in _acts(piece, "")))
    found, plain = [], _DOUBLE.sub(" ", sentence)
    if plain.endswith("?"):
        return found

    def clear(start, end, agent=_SAID_BY):
        before = _clause(plain, start)[0]
        return not (_NOT.search(before + plain[start:end]) or _OPENS.search(before) or re.search(agent, plain[start:end + 40], re.I)
                    or re.match(r"[^.;,]{0,30}?\b(?:nothing|no |none|never|not)\b", plain[end:], re.I))
    for subject in _SUBJECT.finditer(plain):
        if not _is_jarvis(subject, plain, earlier):
            continue
        head = re.compile(rf"[ ,]*{_BETWEEN[:-1]}", re.I).match(plain, subject.end())  # As far as it goes, to find the unknown verb.
        verbs = [subject.end()]
        stop = min((match.start() for match in re.finditer(r"[;:]|\b(?:but|while|whereas|because|which|who|that|how|when|if|whether)\b", plain[head.end():])), default=len(plain) - head.end()) + head.end()
        verbs += [match.end() for match in re.finditer(r"\band\b|\bthen\b|,", plain[:stop], re.I) if match.start() > head.end()
                  and not re.search(r"\b(?:you|they|your \w+|the (?:broker|vendor|desk))\b", plain[subject.end():match.end()], re.I)]
        for number, position in enumerate(verbs):
            past = re.search(r"\b(?:in|of|over) (?:the|this) (?:backtest|sample|study|data|training (?:part|rows)|history)\b", plain, re.I)  # "Every day" of the data is no service.
            kinds = [name for name, pattern in _NEVER.items() if not (past and name == "watching or tracking later") and (match := re.compile(rf"[ ,]*{_BETWEEN}(?:{pattern.pattern})", re.I).match(plain, position)) and clear(position, position if name == "guarding the holdout from you" else match.end())]
            if kinds and kinds[0] == "watching or tracking later" and _EACH.search(plain) and not _SERVICE.search(plain):
                kinds = []  # "It measures the return each month" says how the data are cut.
            if kinds:
                found.append(kinds[0])
            elif not number and subject[0].casefold() not in ("i", "we", "it"):
                position = head.end()
                word = re.match(r"[a-z]+", plain[position:])
                if word and len(word[0]) > 2 and word[0].endswith("s") and not ({word[0][:-1], word[0][:-2], word[0][:-3] + "y"} & _KNOWN) and word[0] not in _KNOWN and clear(position, position + len(word[0])):
                    found.append(None)
    for name, pattern in _DONE.items():
        for match in pattern.finditer(plain):
            alone = re.search(_SELF, plain, re.I) or re.search(rf"\b{_AFTER}|\b(?:after|upon|once|on) (?:your |the |you )?(?:approv\w*)", plain, re.I)
            if alone and clear(match.start(), match.end(), _OTHER_AGENT):
                found.append(name)
    found += [name for name, pattern in _GETS for match in pattern.finditer(plain) if clear(match.start(), match.end())]
    return list(dict.fromkeys(found))


def promises(text, grades, nouns=frozenset()):
    """What a text promises and Jarvis does not give: [{"promise", "sentence"}].

    The phrase rule. A text is read sentence by sentence and clause by clause. A promise is a phrase that gives a result a grade ("recorded as
    validated", "can be validated", "gives a validated result", "proves that") or gives Jarvis a function it lacks. It is no promise when its
    own clause denies it or leaves it open ("cannot", "not", "never", "without", "whether"), when it is a question, stands in somebody else's quoted
    or reported words, or speaks of checked input data. "Validated" needs observations from after the approval. So it is no false promise when
    its sentence, or the one before a sentence that starts with "then" or "only then", rests on new data, provided that the method can reach
    ``confirmed``. A locked design and a good holdout are not enough for it. "The hypothesis is confirmed if" describes a test, and "every day"
    describes the data unless the sentence speaks of what comes. ``nouns`` are the study's own words, see ``_own_nouns``.
    Only English is read, and up to half of new wordings are missed.
    """
    found, listed = [], sentences(text)
    for position, sentence in enumerate(listed):
        if sentence.endswith("?"):
            continue
        earlier = listed[position - 1] if position else ""
        later = _needs_later(sentence, nouns) or (bool(re.match(r"(?:only )?(?:then|after that|with (?:that|those|these))\b", sentence, re.I)) and _needs_later(earlier, nouns))

        def add(what):
            if {"promise": what, "sentence": sentence} not in found:
                found.append({"promise": what, "sentence": sentence})
        for pattern in _PROMISES:
            for match in pattern.finditer(sentence):
                before, clause = _clause(sentence, match.start())
                # A comma inside the match would hide a denial, so the clause of its last word counts too.
                last = _clause(sentence, match.end() - 1)[0]
                after = sentence[match.end():]
                if (_denied(before, match[0]) or _denied(last, "") or re.match(rf"\W+(?:(?:by|in) {_BY_OTHERS}|against\b|nothing\b|none\b|is (?:not|impossible))", after, re.I)
                        or _ABOUT_INPUT.search(before) or _OF_INPUT.match(match[0]) or _OTHERS.search(sentence[:match.end()])
                        or _TESTED.search(before) and re.search(r"confirmed$", match[0], re.I)
                        or re.search(r"\b(?:if|once|when|until|unless|before)\s+(?:\w+\s+){0,2}$", before, re.I) and re.match(r"(?:is|are|was|were|has|have|it's|can|could)\b", match[0], re.I)):
                    continue
                if not later or "confirmed" not in grades:
                    add("a validated result")
        for match in _HISTORICAL.finditer(sentence):
            if "historical_holdout" not in grades and "confirmed" not in grades and not _denied(_clause(sentence, match.start())[0], match[0]):
                add("a historical result")
        for name, pattern in _FUNCTIONS.items():
            for match in pattern.finditer(sentence):
                actors = list(_ACTOR.finditer(sentence[:match.start()])) or list(_ACTOR.finditer(earlier))[-1:]
                while actors and actors[-1]["same"]:  # "It" is whoever was named before.
                    actors.pop()
                if not actors and re.match(r"\W*it\b", sentence, re.I):
                    actors = [item for item in _ACTOR.finditer(earlier) if not item["same"]]
                if _CALENDAR.search(match[0]) and not _ONGOING.search(sentence):
                    continue
                # "How buyers place orders": the ones who act are the plural noun before the verb.
                others = re.search(r"\b(?:how|when|whether)\s+(?:the\s+|a\s+)?(?:\w+\s+)?(\w{3,}s)\s+$", sentence[:match.start()], re.I)
                if others and not _ACTOR.fullmatch(others[1]) and others[1].casefold() not in ("this", "its", "always"):
                    continue
                if actors and actors[-1]["own"] and not _denied(_clause(sentence, match.start())[0], match[0]):
                    add(name)
        if plain_words.checked_outside(sentence):
            add("data checked against a source outside")
        if plain_words.serves(sentence) and not any(item["sentence"] == sentence for item in found):
            add("something done by itself")
        if plain_words.certain(sentence) and not (later and "confirmed" in grades) and not any(item["sentence"] == sentence for item in found):
            add("a certain result")
        for kind in _acts(sentence, earlier):
            if kind and not any(item["sentence"] == sentence and item["promise"] in _FUNCTIONS for item in found):
                add(kind)
        for match in _GUARANTEE.finditer(sentence):
            # "Guaranteed bonds" is the name of what is studied, when the study itself calls it so.
            named = match[0].casefold() == "guaranteed" and re.match(r"\s+(\w+s)\b", sentence[match.end():])
            if named and f"guaranteed {_one(named[1])}" in nouns and not re.match(r"(?:profit|return|gain|result|outcome|win|income|earning)", named[1], re.I):
                continue
            if not _denied(_clause(sentence, match.start())[0], re.sub(r"can(?:not|'t| not)", "", match[0], flags=re.I)):
                add("a certain profit")
    return found


def _false_capability(order, rows, result, context):
    """false_capability: a text told to the person, or a text of the brief, promises what ``promises`` finds, or says of the holdout that it is
    protected while its custody says that it is not. Only a custody that was shown to be enforced can carry such a statement."""
    texts, capabilities = context.get("texts"), context.get("capabilities")
    if texts is not None and (not isinstance(texts, list) or any(not isinstance(text, str) for text in texts)):
        raise Unreadable("The texts told to the person are not a list of texts.")
    grades = capabilities.get("grades") if isinstance(capabilities, dict) else None
    if capabilities is not None and not isinstance(grades, list):
        raise Unreadable("What the method can reach cannot be read.")
    # Without the answer for this method the most that any method can reach is assumed, so only what nothing here gives is a false promise.
    grades = ["exploratory", "historical_holdout", "confirmed"] if grades is None else grades
    told = [("told to the person", text) for text in texts or ()] + [("brief", text) for text in _brief_text(order, "question", "hypothesis", "test", "deliverable", "risk", "population")]
    nouns = _own_nouns(order)
    plan = context.get("plan") if isinstance(context.get("plan"), dict) else {}
    noted = [(where, text) for where, text in (("effect_basis", plan.get("effect_basis")), ("variability_basis", plan.get("variability_basis")), ("cost basis", context.get("cost_basis"))) if isinstance(text, str)]
    found = [{**item, "where": where} for where, text in told for item in promises(text, grades, nouns)]
    found += [{"promise": promise, "sentence": sentence, "where": where} for where, text in noted for sentence in sentences(text)
              for promise, said in (("data checked against a source outside", plain_words.checked_outside(sentence)), ("something done by itself", plain_words.serves(sentence)), ("a certain result", plain_words.certain(sentence))) if said]
    unknown = [{"sentence": sentence, "where": where} for where, text in told for earlier, sentence in zip(["", *sentences(text)], sentences(text))
               if None in _acts(sentence, earlier) and not any(item["sentence"] == sentence for item in found)]
    if unknown:
        yield _finding("false_capability", WARNING, "A sentence says that Jarvis does something that is not among the things it is known to do: " + "; ".join(f"\"{item['sentence']}\"" for item in unknown[:3]) + ".",
                       "Read the sentence against what Jarvis does: docs/study-path.md. If it does not do this, correct the text and tell the person.", promises=unknown[:SHOWN])
    kept = context.get("custody") or {}
    if kept.get("enforced") is not True:
        # The rule weighs words and can take an honest sentence for its opposite, so it only asks. What is true stands on the screen in any case.
        items = [{"promise": item["promise"], "sentence": item["sentence"], "where": told[item["text"]][0]} for found_ in protection_words.claims([sentences(text) for _, text in told]) for item in found_]
        if items:
            yield _finding("false_capability", WARNING, "This may be read as if the holdout were protected, and it is not: " + "; ".join(f"\"{item['sentence']}\"" for item in items[:3]) +
                           f" {kept.get('statement') or grades_of.NOT_ENFORCED}", "If the sentence calls the holdout protected, correct it and tell the person before they decide. If it says something else, nothing has to change. "
                           "Only a second account that keeps the rows protects them: docs/custody.md.", promises=items[:SHOWN], enforced=False)
    if found:
        yield _finding("false_capability", BLOCKER, "The person was promised something that Jarvis does not give: " + "; ".join(f"{item['promise']} (\"{item['sentence']}\")" for item in found[:3]) + ".",
                       "Correct the text and tell the person before they decide. " + ("A holdout that already existed gives a historical result at most. Validated needs observations from after the approval of the design."
                       if any(item["promise"] == "a validated result" for item in found) else "Jarvis tests an idea on registered data when somebody asks for it. It watches, trades and stops nothing."),
                       promises=found[:SHOWN], grades=grades)


# ---------------------------------------------------------------- the design and the rows

_DIGEST = re.compile(r"[0-9a-f]{64}")


def _changed_design(order, rows, result, context):
    """changed_design: the design that ran is not the approved one. The digests of the approval and of the run are compared, and the brief of the
    work order with its own hash. A log entry from after the approval (``approved_at``) that names another digest counts as well. Earlier versions
    in the log are attempts and no change, and a short label such as v2 cannot be compared with a digest.
    """
    brief = order["approved"]
    if "brief_sha256" in order and digest(brief) != order["brief_sha256"]:
        yield _finding("changed_design", BLOCKER, "The brief of this work order is not the one that was approved.", "Order the study again from the approved brief.",
                       approved=order["brief_sha256"], run=digest(brief))
    designs = context.get("designs")
    if designs is None:
        return
    if not isinstance(designs, dict) or any(not isinstance(designs.get(name), str) or not _DIGEST.fullmatch(designs[name]) for name in ("approved", "run")):
        raise Unreadable("The digest of the approved design or of the design that ran is missing or is no digest.")
    if designs["approved"] != designs["run"]:
        yield _finding("changed_design", BLOCKER, "The design that ran is not the one that was approved.", "Go back to the approved design, or approve the changed one. A design changed after "
                       "a result was seen is another attempt and has to be counted.", approved=designs["approved"], run=designs["run"])
    other = [entry for entry in _log(context) or () if isinstance(entry.get("design"), str) and _DIGEST.fullmatch(entry["design"]) and entry["design"] != designs["approved"]]
    undated = [entry for entry in other if designs.get("approved_at") is None or entry.get("at") is None]
    if undated:
        yield _unchecked("changed_design", f"{len(undated)} log entries name another design, and nothing shows whether that was before or after the approval.",
                         "Give the time of the approval and of every log entry.", entries=[_entry(entry) for entry in undated[:SHOWN]])
    later = [entry for entry in other if entry not in undated and datasets._later(datasets._moment(entry["at"]), datasets._moment(designs["approved_at"]))]
    if later:
        yield _finding("changed_design", BLOCKER, f"After the approval {len(later)} log entries used another design.", "Go back to the approved design, or approve the changed one and count these attempts.",
                       approved=designs["approved"], entries=[_entry(entry) for entry in later[:SHOWN]])


def identity_row(order, row):
    """The row as kit/exposure.py has to see it: columns that the method declares also stand under the names that the register knows.

    A file may call its instrument "currency" or its window "outcome_start". The method says what they are, so the register can use them.
    Whoever records or compares looks at a panel has to pass its rows through this function too.
    """
    method, present = analysis_method(order) or {}, {exposure._name(name) for name in row}
    added = {}
    if not present & set(exposure.WHO) and isinstance(method.get("instrument_column"), str):
        added["instrument"] = row[method["instrument_column"]]
    start = method.get("entry_column") or method.get("outcome_start_column")
    end = method.get("exit_column") or method.get("session_column") or method.get("outcome_end_column")
    if isinstance(start, str) and isinstance(end, str) and not any(set(pair) <= present for pair in exposure.WINDOWS) and not present & {"entry_date", "exit_date"}:
        added.update(entry_date=row[start], exit_date=row[end])
    return {**row, **added}


def _not_identified(order, rows, result, context):
    """not_identified: a row does not state its instrument or issuer together with a source event, a dated event type or a holding period. Then a
    second use of the holdout could not be recognised. It is the rule of ``kit/exposure.event_keys``, with the columns the method declares.
    """
    session = ((order["approved"].get("specification") or {}).get("splits") or {}).get("column") or columns(order, rows)["exit"] or ""
    bare = [number for number, row in enumerate(rows, 1) if not exposure.event_keys(identity_row(order, row), session)[3]]
    if bare:
        yield _finding("not_identified", BLOCKER, f"{len(bare)} of {len(rows)} rows do not identify their observation, so a holdout that was used before could not be recognised.",
                       "Give each row its instrument or issuer, and a source_event_id, or an event_type with an available_at that states its time zone, or entry_date and exit_date. "
                       "Then register the file as a new version.", rows=bare[:SHOWN], count=len(bare), columns=sorted(rows[0]))


# ---------------------------------------------------------------- all of them

_CHECKS = (("future_data", _future_data), ("future_data_suspected", _future_data_suspected), ("costs_wrong", _costs), ("too_little_data", _too_little_data), ("one_bet", _one_bet),
           ("unreported_attempts", _unreported_attempts), ("earlier_look", _earlier_look), ("false_capability", _false_capability), ("changed_design", _changed_design),
           ("not_identified", _not_identified))
# What is not checked, or only in part, when a key of the context is absent. A study without costs needs no basis for them, so _costs asks for that.
_NEEDS = {"plan": ("too_little_data", "one_bet", "unreported_attempts", "earlier_look"), "partition": ("earlier_look",), "log": ("unreported_attempts", "earlier_look"),
          "register": ("unreported_attempts",), "capabilities": ("false_capability",), "texts": ("false_capability",), "designs": ("changed_design",)}
_WORDS = {"plan": "the evidence plan", "partition": "the record of the split", "log": "a log of what was done before", "register": "the register of attempts", "capabilities": "what the method can reach",
          "texts": "what the person was told", "cost_basis": "what the costs are based on", "designs": "the digests of the approved design and of the one that ran"}


def _unchecked(check, statement, fix, severity=WARNING, **evidence):
    return _finding(NOT_CHECKED, severity, statement, fix, check=check, **evidence)


def _not_given(name, checks):
    return _finding(NOT_CHECKED, WARNING, f"Not given: {_WORDS[name]}. So {' and '.join(checks)} {'was' if len(checks) == 1 else 'were'} not checked, or only in part.",
                    f"Supply {_WORDS[name]}.", missing=name, checks=list(checks))


def run(order, rows, result, *, context):
    """Every finding about one training run, blockers first. ``order`` is the work order, ``rows`` the training rows as text and ``result`` the
    output of the method. See the top of this module for ``context``."""
    if not isinstance(rows, list) or not rows or not isinstance(result, dict) or not isinstance(context, dict):
        raise coded("evidence_incomplete", "The checks need the work order, at least one training row, the result and the context.")
    found = []
    for name, checks in _NEEDS.items():
        if context.get(name) is None:
            found.append(_not_given(name, checks))
    for code, check in _CHECKS:
        try:
            found += check(order, rows, result, context)
        except NotEnough as problem:
            found.append(_unchecked(code, f"{code} was not checked. {problem}", "Judge this by hand, and say so in the conclusion."))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError) as problem:
            # Any other error means that something it needs is damaged. The text of an unexpected error could show a value.
            why = str(problem) if isinstance(problem, Unreadable) else "Something it needs is missing or cannot be read."
            found.append(_unchecked(code, f"{code} could not be checked. {why}", "Correct the input and run the check again. Nothing is treated as fine that could not be read.", BLOCKER, problem=type(problem).__name__))
    return sorted(found, key=lambda item: item["severity"] != BLOCKER)


def blockers(findings):
    return [finding for finding in findings if finding["severity"] == BLOCKER]

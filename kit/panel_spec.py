"""Portfolio and prediction studies: their settings, their typed specification and a second calculation from it.

An event has one row, so its specification speaks of rows. In a panel the observation is a period with one row for each
instrument, so these two study types have clause tables of their own. ``kit/specification.py`` holds what is common and picks the
table by ``study_type``. A specification without ``study_type`` is an event specification and never comes here.

``require_settings`` refuses settings that are unknown, missing or contradict each other. A misspelled cost column would otherwise be
a cost that nobody charged. ``trace`` calculates every period again from the specification alone. It shares no calculation with
``recipes/`` or ``kit/panels.py``, except the values of a formula, which come from ``lab/panel_formula.py`` in both. An error in that
module would not show here. An independent answer (``kit/blind.py``) is what can find one.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from decimal import Context, Decimal, localcontext
from fractions import Fraction
import re

from . import specification as common
from .datasets import _moment
from .store import coded

METHODS = {"portfolio_rebalance": "portfolio", "prediction_rank": "prediction"}
UNITS = {"portfolio": "percentage points per period", "prediction": "rank correlation"}
# Two correct calculations round in different places. This is the share of a number, at least 1, that they may differ by.
ROUNDING = Decimal("1e-20")
SMALLEST = Decimal("1e-12")


# --- Settings -----------------------------------------------------------------------------------

_DESCRIBING = {"id", "module", "measure", "name", "method", "implementation_sha256", "calculation", "outputs"}
_BOTH = ("instrument_column", "decision_column", "available_column", "score", "benchmark", "required_inputs", "checks")
_NEEDED = {"portfolio": (*_BOTH, "entry_column", "session_column", "weighting", "return_column", "trade_cost_column", "hold_cost_column", "periods_per_year"),
           "prediction": (*_BOTH, "outcome_column", "outcome_start_column", "outcome_end_column")}
_OPTIONAL = {"portfolio": {"allow_missing", "score_inputs", "exit_cost_column", "between_periods"},
             "prediction": {"allow_missing", "score_inputs", "entry_column", "session_column", "periods_per_year"}}
_NULLABLE = {"available_column", "trade_cost_column", "hold_cost_column", "exit_cost_column"}
# What happens to the book on days between an exit and a later entry, for which the data has no return. Not stated is the same as sold.
BETWEEN = ("sold", "held")
# Values that are known only after the decision, or that a score must not be made of.
_NEVER_A_SCORE = ("return_column", "outcome_column", "trade_cost_column", "exit_cost_column", "hold_cost_column", "instrument_column", "decision_column",
                  "available_column", "entry_column", "session_column", "outcome_start_column", "outcome_end_column")
_SCORES = {"column": {"column": common._text}, "formula": {"formula": common._text}}
_WEIGHTINGS = {"long_short": {"per_side": common._count}, "sign": {}, "long_only": {"count": common._count}}
_BENCHMARKS = {"zero": {}, "column": {"column": common._text}}


def _fits(value, kinds):
    kind = value.get("kind") if isinstance(value, dict) else None
    return isinstance(kind, str) and kind in kinds and set(value) == {"kind", *kinds[kind]} and all(check(value[name]) for name, check in kinds[kind].items())


def _settings_problem(method, study_type):
    """The first thing that is wrong with the settings of a panel method, or None."""
    if not isinstance(method, dict):
        return "The settings are no object."
    needed = _NEEDED[study_type]
    if missing := [name for name in needed if name not in method]:
        return (f"The settings do not state {', '.join(missing)}. State each one"
                + (", with null for a column that the data does not have." if set(missing) & _NULLABLE else "."))
    if unknown := sorted(set(method) - {*needed, *_OPTIONAL[study_type], *_DESCRIBING}):
        return f"Unknown settings: {', '.join(unknown)}. Nothing would read them. Use {', '.join(sorted({*needed, *_OPTIONAL[study_type]}))}."
    named = {name: value for name, value in method.items() if name.endswith("_column") and not (value is None and name in _NULLABLE)}
    if wrong := [name for name, value in named.items() if not common._text(value)]:
        return f"{wrong[0]} must be the name of a column."
    for name, kinds in (("score", _SCORES), ("benchmark", _BENCHMARKS if study_type == "portfolio" else {"zero": {}}),
                        *([("weighting", _WEIGHTINGS)] if study_type == "portfolio" else [])):
        if not _fits(method[name], kinds):
            return f"{name} must be one of: " + "; ".join(f"{kind}" + (f" with {', '.join(fields)}" if fields else "") for kind, fields in kinds.items()) + ", and nothing else."
    if not isinstance(method.get("allow_missing", False), bool):
        return "allow_missing must be true or false."
    if "periods_per_year" in method and not common._count(method["periods_per_year"]):
        return "periods_per_year must be a whole number of at least 1."
    if method["available_column"] == method["decision_column"]:
        return "available_column and decision_column are the same column, so it does not show when the score was known. Name the column that does, or set available_column to null."
    if method.get("exit_cost_column") and not method["trade_cost_column"]:
        return "exit_cost_column needs trade_cost_column. Without it only the last exit would be charged."
    if "between_periods" in method and (method["between_periods"] not in BETWEEN or not method["trade_cost_column"]):
        return "between_periods must be sold or held, and it needs trade_cost_column. It says what is traded when the next entry comes on a later day than an exit."
    if study_type == "prediction":
        for name, same in (("entry_column", "outcome_start_column"), ("session_column", "outcome_end_column")):
            if name in method and method[name] != method[same]:
                return f"{name} and {same} name the same thing, so they must be the same column."
    return _column_problem(method, named)


def _column_problem(method, named):
    score, inputs = method["score"], method["required_inputs"]
    if not common._texts(inputs) or len(set(inputs)) != len(inputs):
        return "required_inputs must list the different columns that the calculation reads."
    read = [score["column"]] if score["kind"] == "column" else method.get("score_inputs")
    if score["kind"] == "column" and "score_inputs" in method:
        return "score_inputs belongs to a formula. The score is a column here."
    if not common._texts(read):
        return "A formula needs score_inputs, the list of the columns that it may read."
    if taken := [name for name in _NEVER_A_SCORE if method.get(name) in read]:
        return f"The score reads the column {method[taken[0]]}, which is the {taken[0]} of the method. A score cannot be made of dates, costs or what happened afterwards."
    if method["benchmark"].get("column") in read:
        return f"The score reads the column {method['benchmark']['column']}, which is the benchmark."
    amounts = [name for name in ("return_column", "outcome_column", "trade_cost_column", "exit_cost_column", "hold_cost_column") if named.get(name)]
    columns = [*(named[name] for name in amounts), *([method["benchmark"]["column"]] if "column" in method["benchmark"] else [])]
    if len(set(columns)) != len(columns):
        return "The return, the costs and the benchmark must come from different columns."
    if absent := sorted({*named.values(), *read, *columns} - set(inputs)):
        return f"required_inputs does not list {', '.join(absent)}, which the settings name."
    if score["kind"] == "formula":
        try:
            from lab import panel_formula
        except ImportError:
            return "The formula language is not installed here, so a formula cannot be a score."
        try:
            panel_formula.check(score["formula"], panel_formula.inputs(method))
        except ValueError as problem:
            return f"The formula of the score is refused: {problem}."
    return None


def require_settings(method, study_type, unit):
    """Refuse settings or a unit that the method cannot carry out exactly as they are written."""
    if problem := _settings_problem(method, study_type):
        raise coded("method_settings_invalid", problem)
    if unit != UNITS[study_type]:
        raise coded("method_settings_invalid", f"This method reports in {UNITS[study_type]}. The study asks for {unit or 'no unit'}.")


# --- The vocabulary -----------------------------------------------------------------------------

def _costs(clause):
    names = (("trade", "{} for each unit of changed weight"), ("last_exit", "{} for each unit sold at the last exit or before days without a book"), ("hold", "{} for each unit held through a period"))
    held = clause.get("between") == "held"
    names = [(name, "{} for each unit sold at the last exit, or of an instrument that has no row in the next period" if name == "last_exit" and held else words) for name, words in names]
    later = ("the book is held on, so only the change of its weights is charged. The data has no return for the days between" if held
             else "the book is sold at that exit and bought again, and both are charged")
    return "Charge column " + ", column ".join(words.format(clause[name]) for name, words in names if name in clause) + (
        f". If the next entry comes on a later day than an exit, {later}" if "trade" in clause else "")


def _decided(clause):
    return f"Decide at column {clause['decision']}. " + (f"The score was known at column {clause['available_by']}" if "available_by" in clause
                                                         else "No column shows when the score was known")


def _reads(clause):
    return f"The score is {clause['formula']}, from the columns {', '.join(clause['inputs'])}"


_SHARED = {
    **{name: common.CLAUSES[name] for name in ("mechanism", "falsifier", "eligibility", "exclusions", "units", "assumptions", "splits")},
    "identity": {"panel": ("One row for each instrument in column {instrument} and each period, named by its end in column {period}. If an instrument has no row or no score: {missing}",
                           {"instrument": common._text, "period": common._text, "missing": common._one_of("refuse", "leave_out")})},
    "timestamps": {"decision": (_decided, {"decision": common._text, "available_by?": common._text})},
    "score": {"column": ("The score is column {column}", {"column": common._text}), "formula": (_reads, {"formula": common._text, "inputs": common._texts})},
    "aggregation": {kind: (words + " over all periods, and by {by} of their end", {"by": common._one_of("year")})
                    for kind, words in (("arithmetic_mean", "Arithmetic mean"), ("median", "Median"), ("sum", "Sum"))},
    "entry_exit": {"period_dates": ("Enter at column {entry}, leave at column {exit}. Horizon: {horizon}", {"entry": common._text, "exit": common._text, "horizon": common._text})},
    "acceptance": {kind: (words + " {value}, with at least {min_sample_size} periods", {"value": common._decimal, "min_sample_size": common._count})
                   for kind, words in (("mean_above", "The mean is strictly above"), ("mean_at_least", "The mean is at least"))},
    "stopping": {"fixed_sample": ("Evaluate every period of the partition once", {}), "sequential": ("Stop early: {rule}", {"rule": common._text})},
    "tolerance": {"absolute": ("An independent calculation may differ by {per_event} per period and {total} in total", {"per_event": common._amount, "total": common._amount})},
}
_SIGN = {"expected": common._one_of("positive", "negative")}
_OWN = {
    "portfolio": {
        "direction": {kind: (words + ". The net return is expected to be {expected}", _SIGN) for kind, words in (
            ("higher_score_long", "The highest scores are held long"), ("lower_score_long", "The lowest scores are held long"))},
        "outcome": {"period_return": ("{measure}, from column {column}, a decimal fraction from entry to exit before costs", {"measure": common._text, "column": common._text})},
        "comparator": {"zero": ("Compare with fixed zero", {}), "column": ("Subtract column {column}, one return for each period", {"column": common._text})},
        "weights": {"long_short": ("Hold the {per_side} highest scores at +1/{per_side} each and the {per_side} lowest at -1/{per_side} each. Equal scores are ordered by instrument name", {"per_side": common._count}),
                    "sign": ("Hold every instrument at the sign of its score over the number of instruments with a score", {}),
                    "long_only": ("Hold the {count} highest scores at 1/{count} each. Equal scores are ordered by instrument name", {"count": common._count})},
        "costs": {"columns": (_costs, {"trade?": common._text, "last_exit?": common._text, "hold?": common._text, "between?": common._one_of(*BETWEEN)}),
                  "not_applied": ("No cost is deducted. {reason}", {"reason": common._text})}},
    "prediction": {
        "direction": {"score_with_outcome": ("The rank correlation of the score with the outcome is expected to be {expected}", _SIGN)},
        "outcome": {"later_value": ("{measure}, from column {column}", {"measure": common._text, "column": common._text})},
        "comparator": {"zero": ("Compare with fixed zero", {})},
        "weights": {"equal": ("Every instrument of a period counts once, with the mean rank for equal values, and every period has the same weight", {})},
        "costs": {"not_applied": ("No cost is deducted. {reason}", {"reason": common._text})}},
}
_ORDER = ("mechanism", "falsifier", "identity", "eligibility", "exclusions", "timestamps", "score", "direction", "outcome", "comparator", "units", "aggregation",
          "weights", "entry_exit", "assumptions", "costs", "splits", "acceptance", "stopping", "tolerance")
CLAUSES = {study_type: {name: {**_SHARED, **own}[name] for name in _ORDER} for study_type, own in _OWN.items()}


def validate(value):
    """What the clause table cannot say about one clause alone."""
    costs, limits = value["costs"], value["tolerance"]
    later = {value[name].get("column") for name in ("outcome", "comparator")} - {None}
    for name in ("eligibility", "exclusions"):
        for rule in value[name].get("rules", ()):
            if seen := later & {rule["column"], rule.get("value_column")}:
                raise coded("future_data", f"The specification clause {name} reads column {seen.pop()}, which is known only after the period. To choose rows by what happened later makes any result look good.")
    if costs["kind"] == "columns" and not {"trade", "hold"} & set(costs):
        raise coded("specification_invalid", "The specification clause costs (columns) needs trade or hold, or both. Use not_applied with a reason if nothing is charged.")
    if value["identity"]["kind"] == "panel" and value["splits"]["kind"] == "chronological" and value["identity"]["period"] != value["splits"]["column"]:
        raise coded("specification_invalid", "The specification clauses identity and splits name different columns for the end of a period. A period belongs to the side on which it ends. Name one column in identity.period and in splits.column.")
    if limits["kind"] == "absolute" and min(Decimal(limits["per_event"]), Decimal(limits["total"])) < SMALLEST:
        raise coded("specification_invalid", f"The specification clause tolerance needs at least {SMALLEST:f} for per_event and total. The numbers of a panel are rounded, so nobody can match them exactly.")


# --- What the method does -----------------------------------------------------------------------

def _applied(settings, method, study_type):
    """The clauses that the method carries out with these settings. A None says that the clause must not name such a column."""
    portfolio, score, criteria = study_type == "portfolio", method["score"], settings.get("validation_criteria")
    entry, end = (method["entry_column"], method["session_column"]) if portfolio else (method["outcome_start_column"], method["outcome_end_column"])
    outcome = {"kind": "period_return", "column": method["return_column"]} if portfolio else {"kind": "later_value", "column": method["outcome_column"]}
    trade, hold = method.get("trade_cost_column"), method.get("hold_cost_column")
    return {
        "identity": {"kind": "panel", "instrument": method["instrument_column"], "period": end, "missing": "leave_out" if method.get("allow_missing") else "refuse"},
        "timestamps": {"kind": "decision", "decision": method["decision_column"], "available_by": method["available_column"]},
        "score": {**score, **({"inputs": method["score_inputs"]} if score["kind"] == "formula" else {})},
        "direction": {"kind": "higher_score_long" if portfolio else "score_with_outcome"},
        "outcome": {**outcome, "measure": settings["metric"]},
        "comparator": dict(method["benchmark"]),
        "units": {"kind": "unit", "unit": UNITS[study_type]},
        "aggregation": {"kind": "arithmetic_mean", "by": "year"},
        "weights": dict(method["weighting"]) if portfolio else {"kind": "equal"},
        "entry_exit": {"kind": "period_dates", "entry": entry, "exit": end},
        "costs": {"kind": "columns", "trade": trade, "last_exit": method.get("exit_cost_column"), "hold": hold, "between": method.get("between_periods")} if trade or hold else {"kind": "not_applied"},
        "splits": {"kind": "chronological", "column": end},
        "acceptance": {"kind": "mean_above", "value": criteria["mean_excess_above"], "min_sample_size": criteria["min_sample_size"]} if criteria else None,
        "stopping": {"kind": "fixed_sample"},
    }


def _words(name, applied, table):
    """What the method does as a sentence. Texts that only the specification has are left out."""
    clause = {key: value for key, value in applied.items() if value is not None}
    if name == "direction":
        return {"higher_score_long": "The highest scores are held long", "score_with_outcome": "The rank correlation of the score with the outcome"}[clause["kind"]]
    if name == "costs" and clause["kind"] == "not_applied":
        return "No cost is deducted"
    if name == "splits":
        return f"A chronological split by column {clause['column']}. The recorded cutoff is compared when the study runs"
    if name == "entry_exit":
        return f"Enter at column {clause['entry']}, leave at column {clause['exit']}. The horizon is whatever the supplied rows hold"
    return common.sentence(table, name, clause)


def mapping(value, settings, method):
    """The same as ``specification.mapping`` for a method whose settings are sound."""
    study_type = value["study_type"]
    table, applied, result = CLAUSES[study_type], _applied(settings, method, study_type), []
    for name in table:
        clause, does = value[name], applied.get(name)
        untyped = clause["kind"] in common.UNTYPED
        if name in common.RECORDED:
            status, words = "recorded", "Recorded only. Jarvis cannot check it."
        elif name == "acceptance" and does is None:
            status, words = "recorded" if untyped else "conflict", "The brief has no validation_criteria, so the result cannot be validated"
        elif name in ("eligibility", "exclusions"):
            status, words = ("recorded", "No row is left out by this clause.") if untyped else (
                "checked", "Jarvis applies the rules before the method runs and records every row it leaves out.")
        elif name == "tolerance":
            status, words = ("conflict", "Jarvis needs this as typed data") if untyped else (
                "checked", "Fixed here. The comparison with an independent calculation reads it from the approved brief.")
        else:
            status = "checked" if not untyped and all(clause.get(key) == wanted for key, wanted in does.items()) else "conflict"
            words = _words(name, does, table)
        if name == "timestamps" and status == "checked":
            words = ("Jarvis compares the dates of every row. A score that was known only after its decision is reported, and it blocks the holdout." if "available_by" in clause
                     else "No column says when the score was known, so Jarvis cannot check it. It only compares the decision with the entry.")
        if name == "direction" and status == "checked" and clause["expected"] == "negative" and applied["acceptance"]:
            status, words = "conflict", "The approved criteria accept only a mean above the threshold"
        result.append({"clause": name, "status": status, "specified": common.sentence(table, name, clause), "applied": words})
    return result


def problem(value, settings, method):
    """Why this specification and method cannot run together at all, or None. Only then can the clauses be compared."""
    study_type, runs = value.get("study_type"), METHODS.get(method.get("module")) if isinstance(method.get("module"), str) else None
    if study_type is None:
        return runs and (f"study_type: the specification has none, so it describes events with one row each. What would run: \"{method['module']}\", "
                         f"a method for {runs} studies. Add \"study_type\": \"{runs}\" and the clauses of that type.")
    if runs != study_type:
        return f"study_type: the specification says \"{study_type}\". What would run: \"{method.get('module')}\", " + (
            f"a method for {runs} studies." if runs else "which is no method for a panel.")
    if wrong := _settings_problem(method, study_type):
        return "analysis_method: " + wrong
    if settings.get("unit") != UNITS[study_type]:
        return f"units: the brief says \"{settings.get('unit')}\". What would run: \"{UNITS[study_type]}\"."
    if settings.get("round_trip_cost") is not None:
        return "costs: the brief states round_trip_cost, which belongs to an event study and which this method would not charge. Use the cost columns."
    if study_type == "prediction" and not {"entry_column", "session_column"} <= set(method):
        # Without them the split does not know the outcome windows, and one outcome could be on both sides of the cutoff.
        return ("analysis_method: add entry_column and session_column with the names of outcome_start_column and outcome_end_column. "
                "The split needs them to leave out every outcome that is open across the cutoff.")
    return None


# --- Rows ---------------------------------------------------------------------------------------

def row_id(value, row, position):
    """The name of a row in the record: its instrument and the end of its period."""
    return " ".join(common.cell(row, "identity", value["identity"][part], position) for part in ("instrument", "period"))


def left_out(decisions):
    return [{key: decision[key] for key in ("row", "id", "clause", "rule", "reason")} for decision in decisions if not decision["included"]]


def same(wanted, got):
    wanted, got = Decimal(wanted), Decimal(got)
    return abs(wanted - got) <= ROUNDING * max(1, abs(wanted))


# --- The second calculation ---------------------------------------------------------------------

def _score_table(value, table, rows):
    """{(period, instrument): score} and the periods that a formula needs before it has a value."""
    clause, stamp = value["score"], value["timestamps"]
    if clause["kind"] == "column":
        return {place: common.fraction(row[clause["column"]]) for place, row in table.items() if row[clause["column"]].strip()}, 0
    from lab import panel_formula
    # Only what the specification names. The settings of the method are not known here.
    names = {"instrument_column": value["identity"]["instrument"], "decision_column": stamp["decision"], "available_column": stamp.get("available_by"),
             "score_inputs": clause["inputs"]}
    found = panel_formula.evaluate(clause["formula"], rows, names)
    places = {id(row): place for place, row in table.items()}
    return {places[id(row)]: found[number] for number, row in enumerate(rows, 1) if found[number] is not None}, panel_formula.lookback(clause["formula"], clause["inputs"])


def _positions(rule, scored):
    """({instrument: 1 or -1}, the number that each weight is divided by). ``scored`` are pairs of a score and a name."""
    if rule["kind"] == "sign":
        return {name: (score > 0) - (score < 0) for score, name in scored if score}, len(scored)
    best = [name for _, name in sorted(sorted(scored, key=lambda pair: pair[1]), key=lambda pair: pair[0], reverse=True)]
    size = rule.get("per_side") or rule["count"]
    side = dict.fromkeys(best[:size], 1)
    if rule["kind"] == "long_short":
        side.update(dict.fromkeys(best[len(best) - size:], -1))
    if len(side) != size * (2 if rule["kind"] == "long_short" else 1):
        raise coded("too_few_instruments", "The specification needs more instruments with a score than one of the periods has.")
    return side, size


def _by_period(pairs):
    """{period: {instrument: item}} from {(period, instrument): item}."""
    found = defaultdict(dict)
    for (end, name), item in pairs.items():
        found[end][name] = item
    return found


def _portfolio(value, table, scores, ends):
    """(contribution, details) of every period. Costs are summed over the days between two books, and not period by period.

    Two books that do not meet on one day have an empty one between them, so the first is sold at its end and the second bought at its entry. If the costs
    clause says that the book is held between periods, they are neighbours like any other two.
    """
    outcome, costs, against = value["outcome"]["column"], value["costs"], value["comparator"].get("column")
    cells, scored = _by_period(table), _by_period(scores)
    sides = {end: _positions(value["weights"], [(score, name) for name, score in scored[end].items()]) for end in ends}
    holding = {end: {name: Fraction(sign, size) for name, sign in side.items()} for end, (side, size) in sides.items()}
    gross = {end: sum(weight * common.fraction(cells[end][name][outcome]) for name, weight in holding[end].items()) for end in ends}
    cost = {end: sum(abs(weight) * common.fraction(cells[end][name][costs["hold"]]) for name, weight in holding[end].items()) if "hold" in costs else 0 for end in ends}
    starts, steps = {end: _moment(next(iter(cells[end].values()))[value["entry_exit"]["entry"]].strip())[0].isoformat() for end in ends}, []
    for earlier, end in zip([None, *ends], [*ends, None]):
        steps += [(earlier, None), (None, end)] if earlier and end and starts[end] > earlier and costs.get("between") != "held" else [(earlier, end)]
    for earlier, end in steps if "trade" in costs else ():
        old, new = holding.get(earlier, {}), holding.get(end, {})
        for name in old.keys() | new.keys():
            row, column = (cells[end][name], costs["trade"]) if end and name in cells[end] else (cells[earlier][name], costs.get("last_exit", costs["trade"]))
            cost[end or earlier] += abs(new.get(name, 0) - old.get(name, 0)) * common.fraction(row[column])
    compared = {end: common.fraction(next(iter(cells[end].values()))[against]) if against else Fraction(0) for end in ends}
    return {end: (100 * (gross[end] - cost[end] - compared[end]), {
        "gross": Fraction(100 * gross[end]), "cost": Fraction(100 * cost[end]), "comparator": 100 * compared[end],
        **{label: sorted(name for name, sign in sides[end][0].items() if sign == wanted) for label, wanted in (("long", 1), ("short", -1))}}) for end in ends}


def _twice_rank(values):
    """Twice the mean rank of each value: the number of values below it, plus the number at or below it, plus 1."""
    order = sorted(values)
    return [bisect_left(order, one) + bisect_right(order, one) + 1 for one in values]


def _prediction(value, table, scores, ends):
    found, outcome, scored = {}, value["outcome"]["column"], _by_period(scores)
    for end in ends:
        names = list(scored[end])
        first = _twice_rank([scores[end, name] for name in names])
        second = _twice_rank([common.fraction(table[end, name][outcome]) for name in names])
        count = len(names)
        # Pearson's formula in whole numbers: n * sum(ab) - sum(a) * sum(b), over the root of the two spreads.
        joint, *spreads = (count * sum(a * b for a, b in zip(*pair)) - sum(pair[0]) * sum(pair[1]) for pair in ((first, second), (first, first), (second, second)))
        with localcontext(Context(prec=50)):
            found[end] = Decimal(joint) / Decimal(spreads[0] * spreads[1]).sqrt(), {"instruments": count}
    return found


def trace(value, rows, decisions):
    """Every period calculated from the specification: {"rows": one entry for each period, "left_out": source rows, "totals"}."""
    who, period = value["identity"]["instrument"], value["identity"]["period"]
    used = [row for row, decision in zip(rows, decisions) if decision["included"]]
    table = {(row[period].strip(), row[who].strip()): row for row in used}
    scores, warm = _score_table(value, table, used)
    ends = sorted({end for end, _ in table})[warm:]  # A formula has no full window before.
    found = {"portfolio": _portfolio, "prediction": _prediction}[value["study_type"]](value, table, scores, ends)
    entries, groups = [], defaultdict(list)
    for number, end in enumerate(ends, 1):
        contribution, details = found[end]
        groups[end[:4]].append(contribution)
        entries.append({"row": number, "id": end, "included": True, "group": end[:4], "weight": "1", "contribution": _said(contribution),
                        **{key: _said(item) if isinstance(item, Fraction) else item for key, item in details.items()}})

    def total(values):
        with localcontext(Context(prec=50)):
            return {"n": len(values), "contribution_sum": _said(sum(values)), "value": _said(sum(values) / len(values))}
    every = total([value for values in groups.values() for value in values])
    return {"rows": entries, "left_out": left_out(decisions),
            "totals": {**every, "weight_sum": str(every["n"]), "groups": {name: total(values) for name, values in groups.items()}}}


def _said(value):
    with localcontext(Context(prec=28)):
        number = Decimal(value.numerator) / Decimal(value.denominator) if isinstance(value, Fraction) else +Decimal(value)
        return re.sub(r"(\.\d*?)0+$", r"\1", format(number, "f")).rstrip(".") if number else "0"


def positions(source):
    """{period: (long, short)} of a trace or a result, or None where the study type has no positions."""
    entries = source.get("positions", source.get("rows"))
    return {entry.get("period", entry.get("id")): (entry["long"], entry["short"]) for entry in entries} if entries and "long" in entries[0] else None

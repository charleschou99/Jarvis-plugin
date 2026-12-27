"""The typed specification of an approved idea, and what the engine and method really do with it.

A brief says in words what to test. A specification says it as data: one entry per clause in
``CLAUSES``, each with a ``kind`` from a fixed list. A clause that is not data is marked
``not_applicable`` or ``judgement`` and gives a reason. Before a study runs, ``mapping`` puts every
clause beside what the method does, and ``select`` applies the row rules. One conflict stops the study.
After it runs, ``attach`` recomputes each row from the specification alone and requires the same numbers.

The clause table describes the reviewed method. ``attach`` is what notices when the method differs from it.

This table is for events: one row is one observation. A specification with ``study_type`` "portfolio" or "prediction" has periods
as observations. Its clauses and its second calculation are in ``kit/panel_spec.py``, and the functions here pick the right ones.
"""
from decimal import Decimal, localcontext
from fractions import Fraction
import re

from .datasets import _later, _moment, session_date
from .store import coded, digest

LABEL = "No typed specification: Jarvis cannot show that this calculation tests the stated idea."
CONFLICT = "The specification does not match what would run."
# A larger trace is stored as its digest and rebuilt from the saved rows when someone asks for it.
TRACE_LIMIT = 100


# --- Values a clause can hold -------------------------------------------------------------------

def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _decimal(value):
    return isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,30}(?:\.[0-9]{1,30})?", value) is not None


def _amount(value):
    return _decimal(value) and Decimal(value) >= 0


def _day(value):
    try:
        return bool(session_date(value))
    except ValueError:
        return False


def _count(value):
    return type(value) is int and value >= 1


def _texts(value):
    return isinstance(value, list) and bool(value) and all(map(_text, value))


def _one_of(*choices):
    def check(value):
        return isinstance(value, str) and value in choices
    check.takes = f"one of {', '.join(choices)}"
    return check


_NUMBERS = {"above": lambda a, b: a > b, "at_least": lambda a, b: a >= b,
            "below": lambda a, b: a < b, "at_most": lambda a, b: a <= b}
# A cell holds a plain date or a time. Two times are compared by their moment, and everything else by its calendar day.
_DAYS = {"after": _later, "on_or_after": lambda a, b: not _later(b, a),
         "before": lambda a, b: _later(b, a), "on_or_before": lambda a, b: not _later(a, b)}
_WORDS = {"equals": lambda a, b: a == b, "not_equals": lambda a, b: a != b}
_LISTS = {"in": lambda a, b: a in b, "not_in": lambda a, b: a not in b}
_BLANKS = {"is_blank": lambda a, b: not a, "is_present": lambda a, b: bool(a)}
_OPS = {**_NUMBERS, **_DAYS, **_WORDS, **_LISTS, **_BLANKS}


def _rule(value, ops=_OPS):
    """One row condition: a column against a fixed value or, for a point-in-time check, another column."""
    if not isinstance(value, dict) or not _text(value.get("column")) or not _text(value.get("reason")):
        return False
    op = value.get("op")
    if not isinstance(op, str) or op not in ops:
        return False
    wanted = {"column", "op", "reason"}
    if op in _BLANKS:
        return set(value) == wanted
    if "value_column" in value and op not in _LISTS:
        return set(value) == wanted | {"value_column"} and _text(value["value_column"])
    fits = _decimal if op in _NUMBERS else _day if op in _DAYS else _texts if op in _LISTS else _text
    return set(value) == wanted | {"value"} and fits(value["value"])


def _rules(value):
    return isinstance(value, list) and bool(value) and all(map(_rule, value))


def _threshold(value):
    return _rule(value, _NUMBERS)


# --- The vocabulary -----------------------------------------------------------------------------
# clause: {kind: (sentence, {field: check})}. A field ending in "?" may be left out.

_STATEMENT = {"statement": ("{text}", {"text": _text})}
CLAUSES = {
    "mechanism": _STATEMENT,
    "falsifier": _STATEMENT,
    "identity": {"unique_column": ("Each row is one event, named by column {column}", {"column": _text})},
    "eligibility": {"rows": ("Keep a row only if every rule holds: {rules}", {"rules": _rules})},
    "exclusions": {"rows": ("Leave out a row if any rule holds: {rules}", {"rules": _rules})},
    "timestamps": {"session_date": ("Column {column} is the {meaning} date{available_by}", {
        "column": _text, "meaning": _one_of("announcement", "publication", "effective", "observation"), "available_by?": _text})},
    "signal": {"event_occurrence": ("Every eligible event counts", {}),
               "threshold": ("An event counts only if {rule}", {"rule": _threshold})},
    "direction": {kind: (words + ", expected to {expected}", {"expected": _one_of("increase", "decrease", "change")})
                  for kind, words in (("after_minus_before", "After minus before"), ("before_minus_after", "Before minus after"))},
    "outcome": {"paired_change": ("Change in {measure} from column {before} to column {after}",
                                  {"measure": _text, "before": _text, "after": _text})},
    "comparator": {"matched_control": ("{operation} the matched change in column {column} ({name})", {
                       "operation": _one_of("subtract", "add"), "column": _text, "name": _text}),
                   "zero": ("Compare with fixed zero", {})},
    "units": {"unit": ("{unit}", {"unit": _text})},
    "aggregation": {kind: (words + " over all included events, and by column {by}", {"by": _text}) for kind, words in (
        ("arithmetic_mean", "Arithmetic mean"), ("median", "Median"), ("sum", "Sum"))},
    "weights": {"equal": ("Every included event has the same weight", {}),
                "column": ("Weights from column {column}", {"column": _text})},
    "entry_exit": {"observation_pair": ("Enter at column {entry}, leave at column {exit}. Horizon: {horizon}",
                                        {"entry": _text, "exit": _text, "horizon": _text})},
    "assumptions": {"list": ("{items}", {"items": _texts})},
    "costs": {"not_applied": ("No cost is deducted. {reason}", {"reason": _text}),
              "deduct_per_event": ("Deduct {amount} from every event", {"amount": _amount})},
    "splits": {"chronological": ("Training through {training_through} by column {column}, holdout after it",
                                 {"column": _text, "training_through": _day})},
    "acceptance": {kind: (words + " {value}, with at least {min_sample_size} events", {"value": _decimal, "min_sample_size": _count})
                   for kind, words in (("mean_above", "The mean is strictly above"), ("mean_at_least", "The mean is at least"))},
    "stopping": {"fixed_sample": ("Evaluate every included row of the partition once", {}),
                 "sequential": ("Stop early: {rule}", {"rule": _text})},
    "tolerance": {"absolute": ("An independent calculation may differ by {per_event} per event and {total} in total",
                               {"per_event": _amount, "total": _amount})},
}
UNTYPED = {"not_applicable": "Not applicable", "judgement": "Left to judgement"}
# Clauses the engine cannot run without. Here "judgement" would hide what the method decides by itself.
_MUST_BE_TYPED = ("identity", "direction", "outcome", "comparator", "units", "aggregation", "weights", "costs", "splits", "tolerance")
RECORDED = ("mechanism", "falsifier", "assumptions")


# What a field takes, by its check. A refusal has to say it, because a client cannot see the code.
_TAKES = {_text: "text without a space at either end", _decimal: 'a decimal number written as text, such as "0.5"', _amount: 'a decimal number of at least 0 written as text, such as "0.5"',
          _day: "a date as text, such as 2020-12-31", _count: "a whole number of at least 1, without quotation marks", _texts: "a list of texts"}


def is_panel(specification):
    return "study_type" in specification


def clauses(specification):
    """The clause table for the study type of this specification."""
    return panel_spec.CLAUSES[specification["study_type"]] if is_panel(specification) else CLAUSES


def validate(value):
    """Refuse an unknown or missing clause, kind, field or value, naming it."""
    if not isinstance(value, dict):
        raise coded("specification_invalid", "Supply the specification as an object with one entry per clause.")
    if is_panel(value) and (not isinstance(value["study_type"], str) or value["study_type"] not in panel_spec.CLAUSES):
        raise coded("specification_invalid", f"study_type must be {' or '.join(panel_spec.CLAUSES)}. Leave it out for a study of events with one row each.")
    table, named = clauses(value), {name: clause for name, clause in value.items() if name != "study_type"}
    if unknown := sorted(set(named) - set(table)):
        raise coded("specification_invalid", f"Unknown specification clause: {', '.join(unknown)}. Use {', '.join(table)}.")
    if missing := [name for name in table if name not in named]:
        raise coded("specification_invalid", f"The specification does not state: {', '.join(missing)}. State each one, or mark it "
                                             "not_applicable or judgement with a reason.")
    for name, clause in named.items():
        kinds = table[name]
        kind = clause.get("kind") if isinstance(clause, dict) else None
        if not isinstance(kind, str) or kind not in (*kinds, *UNTYPED):
            raise coded("specification_invalid", f"Unknown kind for the specification clause {name}. Use {', '.join((*kinds, *UNTYPED))}.")
        fields = {"reason": _text} if kind in UNTYPED else kinds[kind][1]
        checks = {field.rstrip("?"): check for field, check in fields.items()}
        needed = {field for field in fields if not field.endswith("?")}
        given = set(clause) - {"kind"}
        if given - set(checks) or needed - given:
            raise coded("specification_invalid", f"The specification clause {name} ({kind}) takes: {', '.join(checks) or 'no other fields'}.")
        for field in sorted(given):
            if not checks[field](clause[field]):
                takes = _TAKES.get(checks[field]) or getattr(checks[field], "takes", None)
                left_out = " Leave it out if there is none." if field not in needed else ""
                raise coded("specification_invalid", f"The specification clause {name} has an invalid {field}." + (f" It takes {takes}." if takes else "") + left_out)
    if is_panel(value):
        panel_spec.validate(value)


def _say_rule(rule):
    against = "column " + rule["value_column"] if "value_column" in rule else rule.get("value", "")
    if isinstance(against, list):
        against = ", ".join(against)
    return " ".join(f"{rule['column']} {rule['op'].replace('_', ' ')} {against}".split()) + f" ({rule['reason']})"


def sentence(table, name, clause):
    """One clause as a sentence, for the brief a person approves and for conflict messages."""
    if clause["kind"] in UNTYPED:
        return f"{UNTYPED[clause['kind']]}. {clause['reason']}"
    template = table[name][clause["kind"]][0]
    if callable(template):
        return template(clause)
    words = {key: "; ".join(_say_rule(item) if isinstance(item, dict) else item for item in value) if isinstance(value, list)
             else _say_rule(value) if isinstance(value, dict) else value for key, value in clause.items()}
    if name == "timestamps":
        words["available_by"] = f". It must be known by then, per column {clause['available_by']}" if "available_by" in clause else ""
    said = template.format(**words)
    return said[:1].upper() + said[1:] if name == "comparator" else said


def say(name, clause):
    return sentence(CLAUSES, name, clause)


def lines(specification):
    table = clauses(specification)
    kind = [("Study type", specification["study_type"].capitalize())] if is_panel(specification) else []
    return kind + [(name.replace("_", " ").capitalize(), sentence(table, name, specification[name])) for name in table]


def markdown(specification):
    return "\n".join(f"- **{label}** · {sentence}" for label, sentence in lines(specification))


# --- What the method does -----------------------------------------------------------------------

def _paired_event_change(settings, method):
    """The clauses recipes/paired_event_change.py carries out, in the words of the specification."""
    rule = method["benchmark"]
    criteria = settings.get("validation_criteria")
    return {
        "identity": {"kind": "unique_column", "column": "event_id"},
        "direction": {"kind": "after_minus_before"},
        "outcome": {"kind": "paired_change", "measure": settings["metric"], "before": method["before"], "after": method["after"]},
        "comparator": {"kind": "zero"} if rule["kind"] == "zero" else {
            "kind": "matched_control", "operation": "subtract", "column": rule["column"], "name": rule["name"]},
        "units": {"kind": "unit", "unit": settings["unit"]},
        "aggregation": {"kind": "arithmetic_mean", "by": "cohort"},
        "weights": {"kind": "equal"},
        "entry_exit": {"kind": "observation_pair", "entry": method["before"], "exit": method["after"]},
        "costs": {"kind": "not_applied"},
        "splits": {"kind": "chronological"},
        "acceptance": {"kind": "mean_above", "value": criteria["mean_excess_above"],
                       "min_sample_size": criteria["min_sample_size"]} if criteria else None,
        "stopping": {"kind": "fixed_sample"},
    }


METHODS = {"paired_event_change": _paired_event_change}
_ENGINE = {"eligibility": "Jarvis applies the rules before the method runs and records every row it leaves out.",
           "exclusions": "Jarvis applies the rules before the method runs and records every row it leaves out.",
           "signal": "Jarvis applies it before the method runs and records every row it leaves out.",
           "timestamps": "Jarvis checks the dates of every included row.",
           "tolerance": "Fixed here. The comparison with an independent calculation reads it from the approved brief."}
_NO_FILTER = {name: "No row is left out by this clause." for name in ("eligibility", "exclusions", "signal")}


def _does(name, applied):
    """What the method does, for a clause where it carries fewer details than the specification."""
    if name == "direction":
        return "After minus before"
    if name == "costs":
        return "No cost is deducted"
    if name == "splits":
        return "A chronological split. The recorded cutoff is compared when the study runs"
    if name == "entry_exit":
        return f"Enter at column {applied['entry']}, leave at column {applied['exit']}. The horizon is whatever the supplied rows hold"
    return say(name, applied)


def mapping(specification, settings, method):
    """Every clause beside what will happen. ``settings`` are the brief's measure, benchmark, unit and criteria.

    Returns [{clause, status, specified, applied}]. The status is ``checked`` (the engine enforces it),
    ``recorded`` (kept for the reader, not checked) or ``conflict``.
    """
    if is_panel(specification):
        return panel_spec.mapping(specification, settings, method)
    module = "paired_event_change" if method.get("module") is None and method.get("id") == "paired-event-change" else method.get("module")
    describe = METHODS.get(module)
    applied = describe(settings, method) if describe else {}
    result = []
    for name in CLAUSES:
        clause = specification[name]
        untyped = clause["kind"] in UNTYPED
        does = applied.get(name)
        if name in RECORDED:
            status, words = "recorded", "Recorded only. Jarvis cannot check it."
        elif describe is None:
            status, words = "conflict", f"Jarvis has no clause mapping for the method {module}"
        elif name == "acceptance" and does is None:
            status = "recorded" if untyped else "conflict"
            words = "The brief has no validation_criteria, so the result cannot be validated"
        elif untyped and name in _MUST_BE_TYPED:
            status, words = "conflict", (_does(name, does) if does else "Jarvis needs this as typed data")
        elif untyped and name != "acceptance":
            status, words = "recorded", _NO_FILTER.get(name, "Recorded only. Jarvis cannot check it.")
        elif name in _ENGINE:
            status, words = "checked", _NO_FILTER[name] if clause["kind"] == "event_occurrence" else _ENGINE[name]
        else:
            same = all(clause.get(key) == value for key, value in does.items())
            status, words = "checked" if same else "conflict", _does(name, does)
        if name == "direction" and status == "checked" and clause["expected"] == "decrease" and applied["acceptance"]:
            status, words = "conflict", "The approved criteria accept only a mean above the threshold"
        result.append({"clause": name, "status": status, "specified": say(name, clause), "applied": words})
    return result


def conflicts(specification, settings, method):
    """None, or one message naming each conflicting clause with both values."""
    if problem := panel_spec.problem(specification, settings, method):
        return f"{CONFLICT} {problem}"  # The clauses cannot be compared before this is settled.
    found = [f"{item['clause']}: the specification says \"{item['specified']}\". What would run: \"{item['applied']}\"."
             for item in mapping(specification, settings, method) if item["status"] == "conflict"]
    return " ".join([CONFLICT, *found]) if found else None


def too_wide(specification, research):
    """None, or why no comparison under this tolerance could tell agreement from disagreement. Said at framing, before anything is approved.

    The gate looks again after the training, at the result itself (``readiness._about_tolerance``). Here only the plan and the criteria are known:
    the mean that is expected, and the one it has to exceed. If a calculation may miss by the whole distance between the two, then one that finds
    the planned effect agrees with one that fails the criteria. Without a plan only the limit itself is known, so it is measured from zero.
    """
    clause, plan, criteria = (value if isinstance(value, dict) else {} for value in (specification.get("tolerance"), research.get("evidence_plan"), research.get("validation_criteria")))
    if clause.get("kind") != "absolute":
        return None
    allowed, limit = Decimal(clause["total"]), criteria.get("mean_excess_above")
    limit, effect = None if limit is None else Decimal(str(limit)), Decimal(plan["expected_effect"]) if plan else None
    if effect is not None and limit is not None and 0 < limit < effect:
        least, why = effect - limit, (f"The plan expects {effect:f} and the criteria ask for more than {limit:f}, so a calculation that finds the planned effect "
                                      "would agree with one that does not meet the criteria.")
    elif effect is not None:
        least, why = effect, f"The plan expects {effect:f}, so a calculation that finds the planned effect would agree with one that finds nothing."
    elif limit is not None and limit > 0:
        least, why = limit, f"The criteria ask for more than {limit:f}, so a calculation that just meets them would agree with one that finds nothing."
    else:
        return None
    return None if allowed < least else (f"The tolerance of the specification is too wide. It lets an independent calculation differ by {clause['total']} in total. {why} "
                                         "State a tolerance that only covers rounding, such as 0.000000001.")


def check_split(specification, rule):
    """Compare the approved split with the recorded one, before any row is read into the calculation."""
    clause = specification["splits"]
    actual = {"kind": rule.get("kind"), "column": rule.get("date_column"), "training_through": rule.get("training_through")}
    if clause != actual:
        raise coded("specification_conflict", f"{CONFLICT} splits: the specification says \"{say('splits', clause)}\". What would run: \"Training through "
                                              f"{actual['training_through']} by column {actual['column']}, holdout after it\".")


# --- Rows ---------------------------------------------------------------------------------------

def cell(row, name, column, position):
    if column not in row:
        raise coded("columns_missing", f"The specification clause {name} needs the column {column}, which the data does not have.")
    return row[column].strip()


def _holds(rule, row, name, position):
    op, used = rule["op"], [rule["column"], *([rule["value_column"]] if "value_column" in rule else [])]
    cells = [cell(row, name, column, position) for column in used]
    if op in _BLANKS:
        return _BLANKS[op](cells[0], None)
    where = f"The specification clause {name} cannot be decided for row {position}"
    if not all(cells):
        # Guessing here would drop or keep an event for a reason nobody approved.
        raise coded("values_missing", f"{where}: column {used[cells.index('')]} is blank. Add an is_blank or is_present rule before this one.")
    left, right = cells[0], cells[1] if len(cells) > 1 else rule["value"]
    if op in _NUMBERS or op in _DAYS:
        try:
            parse = _moment if op in _DAYS else _number
            left, right = parse(left), parse(right)
        except ValueError:
            raise coded("values_invalid", f"{where}: column {' or '.join(used)} does not hold a "
                                          f"{'date such as 2025-01-31, or a full time with its UTC offset' if op in _DAYS else 'number'}.") from None
    return _OPS[op](left, right)


def _stamp(row, column, position):
    try:
        return _moment(cell(row, "timestamps", column, position))
    except ValueError as problem:
        if getattr(problem, "code", None) != "time_invalid":
            raise
        raise coded("time_invalid", f"The specification clause timestamps cannot be checked for row {position}: column {column} does not hold a date such as "
                                    "2025-01-31, or a full time with its UTC offset. Correct the file and register it as a new version.") from None


def _number(value):
    try:
        parsed = Decimal(value)
    except ArithmeticError:
        raise coded("values_invalid", "Not a number.") from None
    if not parsed.is_finite():
        raise coded("values_invalid", "Not a number.")
    return parsed


def fraction(value):
    return Fraction(_number(value.strip()))


def _row_rules(specification):
    """(clause, rule number, rule, the outcome that leaves the row out), in the order they apply."""
    for name, leaves_out in (("eligibility", False), ("exclusions", True)):
        if specification[name]["kind"] == "rows":
            yield from ((name, number, rule, leaves_out) for number, rule in enumerate(specification[name]["rules"], 1))
    if not is_panel(specification) and specification["signal"]["kind"] == "threshold":
        yield "signal", 1, specification["signal"]["rule"], False


def select(specification, rows):
    """Decide every row, in file order. The first clause that leaves a row out is the one recorded."""
    decisions = []
    named = panel_spec.row_id if is_panel(specification) else lambda value, row, position: cell(row, "identity", value["identity"]["column"], position)
    for position, row in enumerate(rows, 1):
        decision = {"row": position, "id": named(specification, row, position), "included": True}
        for name, number, rule, leaves_out in _row_rules(specification):
            if _holds(rule, row, name, position) is leaves_out:
                decision.update(included=False, clause=name, rule=number, reason=rule["reason"])
                break
        decisions.append(decision)
    return decisions


def used_rows(order, rows):
    """The rows a recorded study calculated on. Without a specification that is all of them."""
    specification = order["approved"].get("specification")
    if not specification:
        return rows
    return [row for row, decision in zip(rows, select(specification, rows)) if decision["included"]]


def prepare(order, rows, provenance, partition):
    """Check every clause against this run and return (decision per row, the rows the method may see)."""
    brief = order["approved"]
    specification = brief["specification"]
    validate(specification)
    method = order.get("analysis_method") or {}
    if problem := conflicts(specification, {**brief, "unit": order["unit"]}, method):
        raise coded("specification_conflict", problem)
    if not provenance:
        raise coded("split_missing", f"{CONFLICT} splits: the specification fixes a split, but these rows carry no split record.")
    if set(provenance) != {"observations"}:
        raise coded("specification_conflict", f"{CONFLICT} No clause covers a P&L ledger or marks. Run them under a brief without a specification.")
    cutoff = specification["splits"]["training_through"]
    if provenance["observations"].get("training_through") != cutoff:
        raise coded("specification_conflict", f"{CONFLICT} splits: the specification says \"Training through {cutoff}\". What would run: "
                                              f"\"Training through {provenance['observations'].get('training_through')}\".")
    decisions = select(specification, rows)
    included = [row for row, decision in zip(rows, decisions) if decision["included"]]
    if not included:
        raise coded("no_rows", "The specification leaves out every row of this partition.")
    seen, unnamed, late = set(), [], []
    stamp = specification["timestamps"]
    for row, decision in zip(rows, decisions):
        position = decision["row"]
        if (session_date(cell(row, "splits", specification["splits"]["column"], position)) <= session_date(cutoff)) != (partition == "training"):
            raise coded("split_does_not_fit", f"{CONFLICT} splits: row {position} is on the other side of the cutoff {cutoff}.")
        if not decision["included"]:
            continue
        if not decision["id"] or decision["id"] in seen:
            unnamed.append(position)
            continue
        seen.add(decision["id"])
        if stamp["kind"] == "session_date":
            day = _stamp(row, stamp["column"], position)
            if "available_by" in stamp and _later(_stamp(row, stamp["available_by"], position), day):
                late.append(position)

    def more(positions):
        return f" The same holds for {len(positions) - 1} other row{'s' * (len(positions) > 2)}." if len(positions) > 1 else ""
    if unnamed:
        one = "event" if not is_panel(specification) else "instrument and period"
        raise coded("not_identified", f"The specification clause identity needs one row per {one}. Row {unnamed[0]} repeats an {one} or has none.{more(unnamed)}")
    if late:
        raise coded("future_data", f"The specification clause timestamps fails for row {late[0]}: column {stamp['available_by']} "
                                   f"is later than column {stamp['column']}, so the event was not yet known.{more(late)}")
    return decisions, included


# --- The row-level trace ------------------------------------------------------------------------

def trace(specification, rows, decisions):
    """Each row's source values, transformations, weight and contribution, computed from the specification alone.

    A contribution is the row's amount in the sum. The reported value is that exact sum over the sum of
    the weights, so nothing is lost when the division does not end.
    """
    if is_panel(specification):
        return panel_spec.trace(specification, rows, decisions)
    outcome, comparator = specification["outcome"], specification["comparator"]
    control, by = comparator.get("column"), specification["aggregation"]["by"]
    rule_columns = [column for _, _, rule, _ in _row_rules(specification)
                    for column in (rule["column"], rule.get("value_column")) if column]
    entries, groups = [], {}
    with localcontext() as exact:
        exact.prec = 400
        for row, decision in zip(rows, decisions):
            used = dict.fromkeys([outcome["before"], outcome["after"], *([control] if control else []), by, *rule_columns])
            entry = {**decision, "values": {column: row[column] for column in used if column in row}}
            if decision["included"]:
                change = _number(row[outcome["after"]]) - _number(row[outcome["before"]])
                compared = _number(row[control]) if control else Decimal(0)
                excess = change - compared
                group = row[by] or "unspecified"
                entry.update(change=str(change), comparator=str(compared), excess=str(excess), group=group, weight="1", contribution=str(excess))
                groups.setdefault(group, []).append(excess)
            entries.append(entry)
        every = [excess for values in groups.values() for excess in values]
        sums = {None: sum(every), **{name: sum(values) for name, values in groups.items()}}
    # Divide in the ordinary context, as the method does, so the same quotient has the same digits.
    totals = {"n": len(every), "contribution_sum": str(sums[None]), "weight_sum": str(len(every)), "value": str(sums[None] / len(every)),
              "groups": {name: {"n": len(values), "contribution_sum": str(sums[name]), "value": str(sums[name] / len(values))}
                         for name, values in groups.items()}}
    return {"rows": entries, "totals": totals}


def trace_digest(traced):
    """Names the whole trace. A trace over periods keeps the rows that were left out beside them."""
    return digest({key: traced[key] for key in ("rows", "left_out")} if "left_out" in traced else traced["rows"])


def reported(result):
    """The method's own numbers, in the shape the trace and a blind answer use."""
    return {"contributions": result["by_event"], "n": result["n"], "value": result["mean_excess_change"],
            "groups": {name: {"n": group["events"], "value": group["mean_excess_change"]} for name, group in result["cohorts"].items()}}


def attach(order, rows, decisions, result):
    """Require that the method's numbers are the traced ones, then store the mapping and trace with the result."""
    brief = order["approved"]
    specification = brief["specification"]
    traced = trace(specification, rows, decisions)
    totals, method = traced["totals"], reported(result)
    expected = {entry["id"]: entry["contribution"] for entry in traced["rows"] if entry["included"]}
    same = panel_spec.same if is_panel(specification) else lambda wanted, got: Decimal(wanted) == Decimal(got)
    checks = {
        "events": expected.keys() == method["contributions"].keys(),
        "contributions": lambda: all(same(value, method["contributions"][key]) for key, value in expected.items()),
        "number of events": totals["n"] == method["n"],
        "mean": lambda: same(totals["value"], method["value"]),
        "groups": lambda: totals["groups"].keys() == method["groups"].keys() and all(
            group["n"] == method["groups"][name]["n"] and same(group["value"], method["groups"][name]["value"]) for name, group in totals["groups"].items()),
        "positions": panel_spec.positions(traced) == panel_spec.positions(result) if is_panel(specification) else True}
    for what, holds in checks.items():
        if not (holds() if callable(holds) else holds):
            raise coded("result_differs", f"The method's result differs from the approved specification in its {what}, so it is withheld.")
    left_out = {}
    for decision in decisions:
        if not decision["included"]:
            key = f"{decision['clause']} rule {decision['rule']}: {decision['reason']}"
            left_out[key] = left_out.get(key, 0) + 1
    kept = {key: traced[key] for key in ("rows", "left_out") if key in traced}
    stored = sum(map(len, kept.values())) <= TRACE_LIMIT
    notes = [f"The specification left out {count} of {len(rows)} rows. {key[:1].upper() + key[1:]}" for key, count in left_out.items()]
    return {**result, "limitations": [*notes, *result.get("limitations", [])], "specification": {
        "specification_sha256": digest(specification),
        "clauses": mapping(specification, {**brief, "unit": order["unit"]}, order["analysis_method"]),
        "excluded": left_out,
        "trace": {"row_count": len(rows), "row_limit": TRACE_LIMIT, "rows_stored": stored, "rows_sha256": trace_digest(traced),
                  "totals": totals, **(kept if stored else {})}}}


# At the end, because that module builds its clause tables from the checks above.
from . import panel_spec

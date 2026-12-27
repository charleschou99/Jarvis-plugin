"""Whether a result answers the question, or could as well be chance.

A mean above the approved criterion is not enough: with no effect at all it lies above 0 in every second study. ``read`` gives the mean after
costs, its 95% range and the one mean that it has to exceed (``kit/power.required_mean``): the criterion, and the mark for all attempts known at the
time (``kit/power.pass_mark``) in standard errors above 0. So every attempt raises it, also under a locked protocol.

The standard error is the careful one of ``kit/panels.py``. Events that start on one day share that day's news, so each day is one part, and outcome windows
that are open at once make neighbouring days depend on each other. The error is never below the one that takes every event as its own.
What cannot be calculated is no clear answer.
"""
import math
from statistics import fmean, stdev

from . import checks, datasets, panels, plan, power, specification


def charged(order, output):
    """How the numbers of a result stand to costs, in words: "after costs" only where something was deducted. A rank correlation has none."""
    method, kind = order.get("analysis_method") or order["approved"].get("analysis_method") or {}, checks.study_type(order)
    if kind == "prediction":
        return None
    if kind == "event":
        cost = checks._event_cost(order)
        # ``checks._spread`` deducts the stated cost for the paired method. Any other one has to say in its result that it did so itself.
        deducted = cost and (checks.deducts_no_cost(order) or output.get("round_trip_cost") not in (None, "") and checks._number(output["round_trip_cost"]) == cost)
        stated = order["approved"].get("round_trip_cost") not in (None, "")
        why = "the method does not deduct the stated cost" if cost else "the stated cost is 0" if stated else "the brief states none"
    else:
        stated, deducted = any(value for name, value in method.items() if name.endswith("_cost_column")), checks._number(output.get("cost_mean"))
        why = "every cost in the rows is 0" if stated else "the brief states none"
    return "after costs" if deducted else f"before costs, because {why}"


def _by_day(order, rows, result):
    """(the values of an event study with one number per day, windows open at once). The mean of these numbers is the mean of the events."""
    values, where, stated = checks._signed_values(order, rows, result), checks.columns(order, rows), order["approved"].get("specification") or {}
    amounts, day = dict(values), where["entry"] or where["decision"] or (stated.get("splits") or {}).get("column")
    chosen = [(amounts[row["event_id"].strip()], row) for row in specification.used_rows(order, rows) if row["event_id"].strip() in amounts] if day else []
    if len(chosen) != len(values):
        raise checks.Unreadable("The events of the result do not match its rows.")
    mean, days = fmean(value for value, _ in chosen), {}
    for value, row in chosen:
        start = datasets._moment(row[day].strip())
        end = datasets._moment(row[where["exit"]].strip()) if where["exit"] else start
        found = days.setdefault(start[0], {"entry": (start[0], None), "exit": (end[0], None), "apart": 0.0})
        found["apart"], found["exit"] = found["apart"] + value - mean, max(found["exit"], (end[0], None))
    ordered = [days[key] for key in sorted(days)]
    return [mean + item["apart"] * len(ordered) / len(chosen) for item in ordered], checks._overlap(ordered)


def _measured(order, rows, result):
    """(mean after costs, standard error, degrees of freedom), or None for the last two if the result has no spread."""
    mean = checks.net_mean(order, result)
    if checks.study_type(order) != "event":
        reach, degrees = result.get("interval_95"), (result.get("newey_west") or {}).get("degrees_of_freedom")
        error = (checks._number(reach[1]) - checks._number(reach[0])) / 2 / float(panels.critical(degrees)) if reach and degrees else 0.0
        return mean, error or None, degrees
    values = [value for _, value in checks._signed_values(order, rows, result)]
    if len(values) < 2:
        return mean, None, None
    found = panels.describe(*_by_day(order, rows, result))
    if not found["interval_95"]:
        return mean, None, None
    careful = float(found["interval_95"][1] - found["interval_95"][0]) / 2 / float(panels.critical(found["degrees_of_freedom"]))
    return mean, max(careful, stdev(values) / math.sqrt(len(values))), found["degrees_of_freedom"]


def read(order, rows, result, tries):
    """What a result shows after ``tries`` attempts, this one included: {"mean", "interval_95", "above", "standard_errors_above", "mark", "required_mean", "tries",
    "clear", "statement"}. ``above`` is the approved criterion after costs, and ``standard_errors_above`` is counted from 0.

    ``tries`` is None if nobody may know how many there were, and then nothing is clear.
    """
    above, unit, words = float(plan.above({**order["approved"], "analysis_method": checks.analysis_method(order)})), result.get("unit") or order.get("unit") or "", charged(order, result)
    found = {"mean": None, "interval_95": None, "above": above, "standard_errors_above": None, "mark": None, "required_mean": None, "tries": tries, "clear": False, "basis": words}
    try:
        mean, error, degrees = _measured(order, rows, result)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return {**found, "statement": "How uncertain this result is cannot be calculated from its record, so it gives no clear answer."}
    found["mean"], text = checks._show(mean), f"The mean is {checks._show(mean)} {unit}".rstrip() + (f" {words}" if words else "")
    if error is None:
        return {**found, "statement": f"{text}. It has no range, because there are too few observations or all are equal, so it gives no clear answer."}
    reach = float(panels.critical(degrees)) * error
    found.update(interval_95=[checks._show(mean - reach), checks._show(mean + reach)], standard_errors_above=round(mean / error, 4))
    text += f", with a 95% range from {found['interval_95'][0]} to {found['interval_95'][1]}."
    if mean - reach <= 0 <= mean + reach:
        text += " The range includes 0, so this result cannot be told from no effect."
    if tries is None:
        return {**found, "statement": f"{text} How much was tried before is not known, so it gives no clear answer."}
    mark = power.pass_mark(tries, degrees)
    required = power.required_mean(mark, error, above)
    found.update(mark=round(mark, 4), required_mean=checks._show(required), clear=mean > required)
    why = "the approved criterion" if required == above else f"which is {mark:.2f} standard errors above 0"
    return {**found, "statement": f"{text} {'The answer is clear' if found['clear'] else 'That is no clear answer'}: after {tries} attempt{'s' * (tries != 1)} the mean has to lie "
                                  f"above {found['required_mean']}, {why}, and it does{'' if found['clear'] else ' not'}."}

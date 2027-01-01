"""Whether a result answers the question, or could as well be chance.

A mean above the approved criterion is not enough: with no effect at all it lies above 0 in every second study. ``read`` gives the mean after
costs, its 95% range and the one mean that it has to exceed (``kit/power.required_mean``): the criterion, and the mark for all attempts known at the
time (``kit/power.pass_mark``) in standard errors above 0. So every attempt raises it, also under a locked protocol.

The standard error is the careful one of ``kit/panels.py``. Events that start on one day share that day's news, so each day is one part, and outcome windows
that are open at once make neighbouring days depend on each other. The error is never below the one that takes every event as its own.
What cannot be calculated is no clear answer.
"""
import math
from fractions import Fraction
from statistics import stdev

from . import checks, datasets, panels, period_execution, plan, power, specification


def charged(order, output, rows=None, *, inputs=None):
    """How the numbers of a result stand to costs, in words: "after costs" only where something was deducted. A rank correlation has none."""
    status = period_execution.reader_status(order, rows, output, inputs=inputs)
    if status is not None:
        return period_execution.MODELED if status else period_execution.UNVERIFIED
    method, kind = order.get("analysis_method") or order["approved"].get("analysis_method") or {}, checks.study_type(order)
    if kind == "prediction":
        return None
    if kind == "event":
        if plan.no_interval(method):
            try:
                checks._period_charges(order, rows, output)
            except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                return "costs unverified"
            return "after costs"
        cost = checks._event_cost(order)
        # ``checks._spread`` deducts the stated cost for the paired method. Any other one has to say in its result that it did so itself.
        deducted = cost and (checks.deducts_no_cost(order) or output.get("round_trip_cost") not in (None, "") and checks._number(output["round_trip_cost"]) == cost)
        stated = order["approved"].get("round_trip_cost") not in (None, "")
        why = "the method does not deduct the stated cost" if cost else "the stated cost is 0" if stated else "no round-trip cost was entered for this calculation"
    else:
        stated, deducted = any(value for name, value in method.items() if name.endswith("_cost_column")), checks._number(output.get("cost_mean"))
        why = "every cost in the rows is 0" if stated else "no cost columns were configured for this calculation"
    return "after costs" if deducted else f"before costs, because {why}"


def _by_day(order, rows, result, *, values=None):
    """(the values of an event study with one number per day, windows open at once). The mean of these numbers is the mean of the events."""
    if values is None:
        values = checks._signed_values(order, rows, result, exact=True)
    where, stated = checks.columns(order, rows), order["approved"].get("specification") or {}
    amounts, day = dict(values), where["entry"] or where["decision"] or (stated.get("splits") or {}).get("column")
    chosen = [(amounts[row["event_id"].strip()], row) for row in specification.used_rows(order, rows) if row["event_id"].strip() in amounts] if day else []
    if len(chosen) != len(values):
        raise checks.Unreadable("The events of the result do not match its rows.")
    mean, days = checks._series_mean([value for value, _ in chosen]), {}
    for value, row in chosen:
        start = datasets._moment(row[day].strip())
        end = datasets._moment(row[where["exit"]].strip()) if where["exit"] else start
        found = days.setdefault(start[0], {"entry": (start[0], None), "exit": (end[0], None), "apart": 0})
        found["apart"], found["exit"] = found["apart"] + value - mean, max(found["exit"], (end[0], None))
    ordered = [days[key] for key in sorted(days)]
    return [mean + item["apart"] * len(ordered) / len(chosen) for item in ordered], checks._overlap(ordered)


def _measured(order, rows, result, *, exact=False):
    """(mean after costs, standard error, degrees of freedom), or None for the last two if the result has no spread."""
    mean = (checks._paired_net_mean(order, result, rows=rows) if exact and checks.deducts_no_cost(order)
            else checks.net_mean(order, result, rows=rows))
    if checks.study_type(order) != "event":
        reach, degrees = result.get("interval_95"), (result.get("newey_west") or {}).get("degrees_of_freedom")
        error = (checks._number(reach[1]) - checks._number(reach[0])) / 2 / float(panels.critical(degrees)) if reach and degrees else 0.0
        return mean, error or None, degrees
    signed = checks._signed_values(order, rows, result, exact=True)
    values = [value for _, value in signed]
    if len(values) < 2:
        return mean, None, None
    found = panels.describe(*_by_day(order, rows, result, values=signed))
    if not found["interval_95"]:
        return mean, None, None
    careful = float(found["interval_95"][1] - found["interval_95"][0]) / 2 / float(panels.critical(found["degrees_of_freedom"]))
    return mean, max(careful, stdev(values) / math.sqrt(len(values))) or None, found["degrees_of_freedom"]


def modeled_values(result):
    """Keep distinct bounds and the mean distinguishable in both training views."""
    mean, interval = result["mean_excess_change"], result["interval_95"]
    shown = checks._show(checks._number(mean))
    if not interval:
        return shown, None
    lo, hi = (checks._show(checks._number(value)) for value in interval)
    if not checks._decimal(lo) < checks._decimal(shown) < checks._decimal(hi):
        if not checks._decimal(interval[0]) < checks._decimal(shown) < checks._decimal(interval[1]):
            shown = str(mean)
        return shown, [str(value) for value in interval]
    return shown, [lo, hi]


def training_values(order, mean, reach=None, *, limit=None):
    """Preserve the side of the paired decision and keep a narrow range visible."""
    if not isinstance(mean, Fraction):
        return checks._show(mean), None if reach is None else [checks._show(mean - reach), checks._show(mean + reach)]
    if limit is None:
        limit = checks.paired_limit(order)
    shown = checks.display_mean(order, mean, limit)
    if reach is None:
        return shown, None
    width = Fraction(str(reach))
    lo, hi = mean - width, mean + width
    if width and not lo < Fraction(shown) < hi:
        shown = checks._period_decimal(mean, [lo, hi, limit])
    bounds = [checks._show(float(lo)), checks._show(float(hi))]
    if width and not Fraction(bounds[0]) < Fraction(shown) < Fraction(bounds[1]):
        bounds = [checks._period_decimal(value, [mean]) for value in (lo, hi)]
    return shown, bounds


def read(order, rows, result, tries, *, inputs=None):
    """What a result shows after ``tries`` attempts, this one included: {"mean", "interval_95", "above", "standard_errors_above", "mark", "required_mean", "tries",
    "clear", "statement"}. ``above`` is the approved criterion after costs, and ``standard_errors_above`` is counted from 0.

    ``tries`` is None if nobody may know how many there were, and then nothing is clear.
    """
    words = charged(order, result, rows, inputs=inputs)
    found = {"mean": None, "interval_95": None, "above": None, "standard_errors_above": None, "mark": None, "required_mean": None, "tries": tries, "clear": False, "basis": words}
    if words == period_execution.UNVERIFIED:
        return {**found, "statement": period_execution.WITHHELD}
    criterion = plan.above({**order["approved"], "analysis_method": checks.analysis_method(order)})
    above, unit = float(criterion), result.get("unit") or order.get("unit") or ""
    found["above"] = above
    if words == period_execution.MODELED:
        # Read the independently checked endpoints directly. Subtracting two
        # rounded floats can make a narrow, nonzero range disappear.
        found["mean"], found["interval_95"] = modeled_values(result)
        text = f"The mean is {found['mean']} {unit} {words}"
        if result["interval_95"]:
            found["standard_errors_above"] = round(checks._number(result["t_statistic_careful"]), 4)
            text += f", with a 95% range from {found['interval_95'][0]} to {found['interval_95'][1]}."
            if checks._decimal(result["interval_95"][0]) <= 0 <= checks._decimal(result["interval_95"][1]):
                text += " The range includes 0, so this result cannot be told from no effect."
        elif result.get("t_statistic_careful") is not None:
            text += ". The 95% range is too narrow to report around the rounded mean."
        else:
            text += ". It has no range, because there are too few observations or all are equal."
        timing = checks._future_data(order, rows, result, {"plan": order["approved"].get("evidence_plan")})
        limits = " ".join(item["statement"] for item in timing)
        return {**found, "statement": " ".join(filter(None, (text, limits, period_execution.TRAINING_ONLY)))}
    if plan.no_interval(checks.analysis_method(order)):
        # The mean is the one of the reconciled ledger, and nothing is made of the spread of its periods, also when the result gives one.
        if checks._decimal(above) != criterion:
            found["above"] = str(criterion)
        try:
            _, mean = checks._period_charges(order, rows, result, exact=True)
        except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            return {**found, "statement": "How uncertain this result is cannot be calculated from its record, so it gives no clear answer."}
        number = checks.display_mean(order, mean)
        shown = f"{number} {unit}".rstrip()
        return {**found, "mean": number, "statement": f"The mean is {shown} {words}. {plan.NO_INTERVAL} So it gives no clear answer."}
    try:
        mean, error, degrees = _measured(order, rows, result, exact=True)
        paired = isinstance(mean, Fraction)
        limit = checks.paired_limit(order) if paired else above
        if paired:
            found["above"] = checks.evidence_number(limit, operand=True)
        mark = power.pass_mark(tries, degrees) if tries is not None and error else None
        required = power.required_mean(mark, error, limit) if mark is not None else limit
        if paired and not isinstance(required, Fraction):
            required = Fraction(str(required))
        reach = float(panels.critical(degrees)) * error if error else None
        found["mean"], found["interval_95"] = training_values(order, mean, reach, limit=required)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return {**found, "statement": "How uncertain this result is cannot be calculated from its record, so it gives no clear answer."}
    text = f"The mean is {found['mean']} {unit}".rstrip() + (f" {words}" if words else "")
    if error is None:
        return {**found, "statement": f"{text}. It has no range, because there are too few observations or all are equal, so it gives no clear answer."}
    found["standard_errors_above"] = round(float(mean) / error, 4)
    text += f", with a 95% range from {found['interval_95'][0]} to {found['interval_95'][1]}."
    if abs(mean) <= reach:
        text += " The range includes 0, so this result cannot be told from no effect."
    if tries is None:
        return {**found, "statement": f"{text} How much was tried before is not known, so it gives no clear answer."}
    boundary = checks.display_mean(order, required, mean) if paired else checks._show(required)
    found.update(mark=round(mark, 4), required_mean=boundary, clear=mean > required)
    why = "the approved criterion" if required == limit else f"which is {mark:.2f} standard errors above 0"
    return {**found, "statement": f"{text} {'The answer is clear' if found['clear'] else 'That is no clear answer'}: after {tries} attempt{'s' * (tries != 1)} the mean has to lie "
                                  f"above {found['required_mean']}, {why}, and it does{'' if found['clear'] else ' not'}."}

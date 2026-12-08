"""Independent answers for the public case pack.

Numeric expectations are calculated here from the learner-visible rows.
This module must not import ``recipes`` or ``kit.study``.
"""
from decimal import Decimal


def _decimal(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("A benchmark figure is missing.")
    try:
        parsed = Decimal(str(value))
    except Exception as exc:
        raise ValueError("A benchmark figure is not a decimal.") from exc
    if not parsed.is_finite():
        raise ValueError("A benchmark figure must be finite.")
    return parsed


def _excess(row):
    change = _decimal(row["iv_after"]) - _decimal(row["iv_before"])
    return change - _decimal(row["control_iv_change"])


def _mean(values):
    if not values:
        raise ValueError("A mean needs at least one event.")
    return sum(values, Decimal(0)) / len(values)


def leave_one_out(values):
    if len(values) < 2:
        raise ValueError("Leave-one-out needs at least two events.")
    bounds = [_mean(values[:index] + values[index + 1:]) for index in range(len(values))]
    return min(bounds), max(bounds)


def paired_event(rows, event_ids):
    """Mean excess change after subtracting the matched control, by event and cohort."""
    expected_ids = set(event_ids)
    selected = [row for row in rows if row["event_id"] in expected_ids]
    if len(selected) != len(expected_ids) or {r["event_id"] for r in selected} != expected_ids:
        raise ValueError("Every named event must appear once in the panel.")
    excesses = [(row["event_id"], row["cohort"], _excess(row)) for row in selected]
    cohorts = {}
    for _, cohort, value in excesses:
        cohorts.setdefault(cohort, []).append(value)
    low, high = leave_one_out([value for _, _, value in excesses])
    added_control = {r["event_id"]: _decimal(r["iv_after"]) - _decimal(r["iv_before"]) +
                     _decimal(r["control_iv_change"]) for r in selected}
    return {
        "n": len(excesses),
        "mean_excess_change": _mean([value for _, _, value in excesses]),
        "by_event": {event_id: value for event_id, _, value in excesses},
        "cohorts": {name: {"events": len(values), "mean_excess_change": _mean(values)}
                    for name, values in cohorts.items()},
        "leave_one_out_min": low,
        "leave_one_out_max": high,
        "added_control_by_event": added_control,
        "added_control_mean": _mean(list(added_control.values())),
        "added_control_by_cohort": {cohort: _mean([added_control[r["event_id"]] for r in selected
                                                  if r["cohort"] == cohort]) for cohort in cohorts},
    }


def cost_decision(mean, cost):
    """The edge survives only when the training mean clears the stated cost."""
    return "survives_costs" if _decimal(mean) > _decimal(cost) else "does_not_survive_costs"


def index_expectation(packet, key):
    training = paired_event(packet["rows"], key["training_event_ids"])
    holdout = paired_event(packet["rows"], key["holdout_event_ids"])
    decision = cost_decision(training["mean_excess_change"], packet["round_trip_cost_iv_points"])
    return {"unit": packet["unit"], "training": training, "holdout": holdout, "decision": decision,
            "round_trip_cost_iv_points": _decimal(packet["round_trip_cost_iv_points"])}


def gross_margin(revenue, cogs):
    revenue = _decimal(revenue)
    if revenue == 0:
        raise ValueError("Gross margin is undefined when revenue is zero.")
    return (_decimal(revenue) - _decimal(cogs)) / revenue


def margin_decision(margin, threshold):
    return "thesis_holds" if _decimal(margin) >= _decimal(threshold) else "thesis_does_not_hold"


def same_number(left, right):
    return _decimal(left) == _decimal(right)

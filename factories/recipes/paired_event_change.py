"""Paired event change.

Compute the after-minus-before change for each event, subtract its benchmark change (the matched
control column, or zero for a fixed-zero benchmark), and report the mean excess change overall
and by cohort.
"""
# The docstring above is the name and description recorded in every profile that uses this module.
from collections import defaultdict
from decimal import Decimal

from kit.study import number
from kit.profiles import analysis_method


def evaluate(order, rows):
    if not rows:
        raise ValueError("The paired-event analysis method requires observations.")
    recipe = analysis_method(order)
    rule = recipe["benchmark"]
    changes, benchmarks, excess = [], [], {}
    cohorts = defaultdict(list)
    for row in rows:
        event = row["event_id"].strip()
        if not event or event in excess:
            raise ValueError("Each observation needs a unique event_id.")
        change = number(row[recipe["after"]]) - number(row[recipe["before"]])
        benchmark = Decimal(0) if rule["kind"] == "zero" else number(row[rule["column"]])
        changes.append(change)
        benchmarks.append(benchmark)
        excess[event] = change - benchmark
        cohorts[row["cohort"] or "unspecified"].append(excess[event])
    n = len(excess)
    if sum(excess.values()) != sum(changes) - sum(benchmarks):
        raise ValueError("Paired event totals failed reconciliation.")
    mean = sum(excess.values()) / n
    result = {"question": order["question"], "unit": order["unit"], "n": n, "mean_excess_change": str(mean),
              "cohorts": {name: {"events": len(values), "mean_excess_change": str(sum(values)/len(values))}
                          for name, values in cohorts.items()},
              "by_event": {k: str(v) for k, v in excess.items()}, "risk": order["risk"],
              "interpretation": f"Across {n} supplied pairs the mean excess change was {mean:.4f} {order['unit']}.",
              "sensitivity": "One observed pair; concentration is complete." if n == 1 else
                "Leave-one-event-out mean range: %.4f to %.4f %s." % (
                    (sum(excess.values()) - max(excess.values())) / (n-1),
                    (sum(excess.values()) - min(excess.values())) / (n-1), order["unit"]),
              "limitations": ["Descriptive paired observations.", *order["data_decisions"]]}
    return result

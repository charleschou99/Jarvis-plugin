"""Compare conversion rates between control and treatment groups.

REVIEW_CALCULATION: conversion rate is conversions / users in each group;
treatment-minus-control percentage points is 100 times the difference in rates.
"""
SPLIT_KIND = "user_hash"
REVIEW_CALCULATION = {
    "quantity": "Treatment minus control conversion rate",
    "latex": r"100\left(\frac{x_T}{n_T}-\frac{x_C}{n_C}\right)",
    "symbols": {"x_T": "Treatment conversions", "n_T": "Treatment users", "x_C": "Control conversions", "n_C": "Control users"},
    "explanation": "Subtract the control conversion rate from the treatment conversion rate and multiply by 100.",
    "grouping": "One observation per user, grouped by assigned variant.",
    "aggregation": "Count conversions and users in each group.",
}

from decimal import Decimal
from kit.profiles import analysis_method


def evaluate(order, rows):
    method = analysis_method(order)
    benchmark = method["benchmark"]
    groups = {benchmark["control"]: {"count": 0, "conversions": 0},
              benchmark["treatment"]: {"count": 0, "conversions": 0}}
    if len(groups) != 2:
        raise ValueError("Control and treatment must be distinct.")
    seen = set()
    for row in rows:
        user = row[method["user_column"]].strip()
        arm = row[benchmark["column"]]
        outcome = row[method["outcome_column"]]
        if not user or user in seen:
            raise ValueError("Each observation requires a unique nonempty user ID.")
        if arm not in groups or outcome not in ("0", "1"):
            raise ValueError("Each observation needs a valid assignment and binary outcome.")
        seen.add(user)
        groups[arm]["count"] += 1
        groups[arm]["conversions"] += int(outcome)
    if any(not group["count"] for group in groups.values()):
        raise ValueError("Both control and treatment groups must be represented.")
    for group in groups.values():
        group["conversion_rate"] = str(Decimal(group["conversions"]) / group["count"])
    control_group = groups[benchmark["control"]]
    treatment_group = groups[benchmark["treatment"]]
    control = Decimal(control_group["conversions"]) / control_group["count"]
    treatment = Decimal(treatment_group["conversions"]) / treatment_group["count"]
    numerator = (treatment_group["conversions"] * control_group["count"]
                 - control_group["conversions"] * treatment_group["count"])
    difference = Decimal(100) * numerator / (treatment_group["count"] * control_group["count"])
    return {"question": order["question"], "unit": "percentage points", "n": len(rows), "groups": groups,
            "metrics": [{"key": "control_conversion_rate", "label": "Control conversion rate", "value": str(control), "unit": "proportion"},
                        {"key": "treatment_conversion_rate", "label": "Treatment conversion rate", "value": str(treatment), "unit": "proportion"},
                        {"key": "conversion_difference", "label": "Treatment minus control", "value": str(difference), "unit": "percentage points"}],
            "limitations": ["Descriptive results; random assignment and causal validity are not verified.", *order.get("data_decisions", [])]}

"""Held windows, a test method for positions that are held for several sessions.

Compare index returns over fixed consecutive holding windows that start on an odd day of the
month with those that start on an even day. The day of the month should not matter, so this
says nothing about a market. It exists to check how Jarvis treats windows that overlap.
"""
REVIEW_CALCULATION = {
    "quantity": "Mean return of odd-day windows minus mean return of even-day windows",
    "latex": r"\bar{r}_{\text{odd}} - \bar{r}_{\text{even}}, \qquad r = P_{t_0+h} - P_{t_0} - c",
    "symbols": {"P_t": "Index close on session t (entry_close, exit_close)", "t_0": "Entry session of a window",
                "h": "Holding period in sessions (hold_sessions)", "c": "Round-trip cost from the approved brief"},
    "explanation": "Sort the observations by entry session and take every hold_sessions-th one as a window, so the windows "
                   "do not overlap. Subtract the mean return of the even-day windows from that of the odd-day windows.",
    "grouping": "Fixed windows grouped by odd_day.",
    "aggregation": "Mean return per window in each group, and their difference, per partition.",
}

from kit.datasets import session_date
from kit.profiles import analysis_method
from kit.study import number


def observation(row, method, rule, cost):
    entry, exit_ = session_date(row[method["entry_column"]]), session_date(row[method["session_column"]])
    first, last, arm = number(row["entry_close"]), number(row["exit_close"]), row[rule["column"]]
    if not row["security"].strip() or exit_ <= entry or min(first, last) <= 0:
        raise ValueError("Each observation needs an index, positive closes and an exit after its entry.")
    if arm != (rule["treatment"] if entry.day % 2 else rule["control"]):
        raise ValueError(f"odd_day on {entry} does not match the date.")
    return {"entry": entry, "exit": exit_, "security": row["security"].strip(), "arm": arm, "net": last - first - cost}


def mean(windows):
    return sum(item["net"] for item in windows) / len(windows)


def table(windows):
    return [{"entry": str(item["entry"]), "exit": str(item["exit"]), "security": item["security"], "odd_day": item["arm"],
             "net": str(item["net"])} for item in windows]


def evaluate(order, rows):
    method = analysis_method(order)
    rule, hold, cost = method["benchmark"], method["hold_sessions"], number(order["approved"]["round_trip_cost"])
    if rule["treatment"] == rule["control"] or type(hold) is not int or hold < 1 or cost < 0:
        raise ValueError("The recipe needs two distinct groups, a positive whole holding period and a cost that is not negative.")
    sessions = sorted((observation(row, method, rule, cost) for row in rows), key=lambda item: item["entry"])
    if not sessions or len({item["entry"] for item in sessions}) != len(sessions):
        raise ValueError("Supply one observation per entry session.")
    for index, item in enumerate(sessions):
        later = sessions[index + hold]["entry"] if index + hold < len(sessions) else None
        if (later is not None and item["exit"] != later) or (later is None and item["exit"] <= sessions[-1]["entry"]):
            raise ValueError(f"Observations are not consecutive sessions around {item['entry']}.")
    grid = sessions[::hold]
    odd, even = ([item for item in grid if item["arm"] == rule[side]] for side in ("treatment", "control"))
    if not odd or not even:
        raise ValueError("Both odd-day and even-day windows must be present.")
    triggered, index = [], 0
    while index < len(sessions):  # The same rule without a fixed grid: enter on the next odd day once the last window has ended.
        if sessions[index]["arm"] == rule["treatment"]:
            triggered.append(sessions[index])
            index += hold
        else:
            index += 1
    unit = order["unit"]
    metrics = [("odd_mean", "Mean return, odd-day windows", mean(odd)), ("even_mean", "Mean return, even-day windows", mean(even)),
               ("mean_excess", "Odd-day minus even-day", mean(odd) - mean(even)), ("all_mean", "Mean return, all fixed windows", mean(grid))]
    return {"question": order["question"], "unit": unit, "n": len(odd), "windows": len(grid), "sessions": len(sessions),
            "hold_sessions": hold, "round_trip_cost": str(cost), "mean_excess": str(metrics[2][2]),
            "metrics": [{"key": key, "label": label, "value": str(value), "unit": unit} for key, label, value in metrics],
            "trades": {"fixed_windows": table(grid), "triggered": table(triggered)},
            "limitations": ["A test method. The day of the month is not a reason for a return.",
                            "Triggered trades overlap in time with the fixed windows.", *order.get("data_decisions", [])]}

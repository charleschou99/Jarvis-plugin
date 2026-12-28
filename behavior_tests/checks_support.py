"""Made-up studies of all three types for the fixed checks: the work order, the training rows as text and the result of the method.

The results are calculated here with separate plain code in the shape that DESIGN.md gives the methods, so the checks are not compared with
themselves. Every number is drawn from an explicit seed.
"""
from datetime import date, timedelta
import math
import random
from statistics import fmean, stdev

from kit.store import digest
from spec_support import example

CUTOFF = "2019-12-31"
TOLD = "A good result here would be one historical test. It would not show that the effect goes on."
APPROVED = "a" * 64


def weekday(day):
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def tail(draw, tails):
    """One standard normal number, or one with fat tails and the same variance: Tukey's h distribution, or Student's t with 4 degrees."""
    x = draw.gauss(0, 1)
    if tails == "fat":
        return x * math.exp(0.06 * x * x) * (1 - 0.24) ** 0.75
    if tails == "t4":
        return x / math.sqrt(draw.gammavariate(2, 0.5)) / math.sqrt(2)
    return x


def order_for(brief, method, unit):
    brief = {"question": "Does it hold?", "test": "Compare the mean with the mark on the holdout, once.", "deliverable": "The mean and its range", "risk": "Moves of the whole market.",
             "unit": unit, **brief, "analysis_method": method}
    return {"question": brief["question"], "approved": brief, "brief_sha256": digest(brief), "analysis_method": method, "unit": unit}


def rebuilt(order, **changes):
    """The same order with other fields in the brief, and its hash renewed."""
    method = changes.pop("method", {})
    return order_for({**{key: value for key, value in order["approved"].items() if key not in ("analysis_method", "unit")}, **changes},
                     {**order["analysis_method"], **method}, changes.get("unit", order["unit"]))


# ---------------------------------------------------------------- events

def events(seed, *, n=250, effect=0.8, sd=3.0, days=None, shock=0.0, cost="0.15", tails="normal", names=60, hold=2, control=True, signal=0.0, known=0.0, start="2008-01-02", **brief):
    """``effect`` is before costs. ``shock`` is the share of the movement (as a correlation) that events of one day have in common. ``signal``
    is the correlation of a number that chooses the events with the change that follows. ``known`` is how much of the change its starting value explains."""
    draw, first = random.Random(seed), date.fromisoformat(start)
    every = [first + timedelta(days=step) for step in range(4300) if (first + timedelta(days=step)).weekday() < 5]
    chosen = draw.sample(every, days or min(n, len(every)))
    dates = sorted([*chosen, *(draw.choice(chosen) for _ in range(n - len(chosen)))])
    common, rows = {day: draw.gauss(0, 1) for day in chosen}, []
    for number, day in enumerate(dates):
        level = draw.gauss(0, 1)
        noise = math.sqrt(1 - shock) * tail(draw, tails) + math.sqrt(shock) * common[day]
        noise = -known * level + math.sqrt(1 - known ** 2) * noise
        before, matched = draw.gauss(0, sd / 2) if not known else 20 + sd * level, draw.gauss(0, sd / 2) if control else 0.0
        change = effect + sd * noise
        rows.append({"date": weekday(day + timedelta(days=hold)).isoformat(), "event_id": f"E{number:04d}", "instrument": f"N{draw.randint(1, names):03d}", "cohort": draw.choice("ab"),
                     "available_at": (day - timedelta(days=draw.randint(0, 3))).isoformat(), "decision_date": day.isoformat(), "entry_date": day.isoformat(),
                     "exit_date": weekday(day + timedelta(days=hold)).isoformat(), "before": f"{before:.3f}", "after": f"{before + matched + change:.3f}", "matched": f"{matched:.3f}",
                     "surprise": f"{5 + signal * noise + math.sqrt(1 - signal ** 2) * draw.gauss(0, 1):.4f}"})
    rule = {"kind": "matched_control", "name": "Sector", "column": "matched"} if control else {"kind": "zero"}
    method = {"id": "paired-event-change", "module": "paired_event_change", "before": "before", "after": "after", "benchmark": rule,
              "required_inputs": ["event_id", "cohort", "before", "after", *(["matched"] if control else [])]}
    spec = {**example(eligible=False), "timestamps": {"kind": "session_date", "column": "decision_date", "meaning": "announcement", "available_by": "available_at"},
            "outcome": {"kind": "paired_change", "measure": "return", "before": "before", "after": "after"},
            "comparator": {"kind": "matched_control", "operation": "subtract", "column": "matched", "name": "Sector"} if control else {"kind": "zero"},
            "splits": {"kind": "chronological", "column": "date", "training_through": CUTOFF}}
    if signal:
        spec["signal"] = {"kind": "threshold", "rule": {"column": "surprise", "op": "above", "value": "4", "reason": "No surprise."}}
    order = order_for({"question": "Do shares keep rising after good news?", "hypothesis": "Buying after good news and selling two sessions later earns more than the sector.",
                       "specification": spec, **({"round_trip_cost": cost} if cost is not None else {}), **brief}, method, "percentage points")
    return order, rows, event_result(order, rows)


def event_result(order, rows):
    from kit import specification
    values = {row["event_id"]: float(row["after"]) - float(row["before"]) - (float(row["matched"]) if order["analysis_method"]["benchmark"]["kind"] != "zero" else 0)
              for row in specification.used_rows(order, rows)}
    return {"n": len(values), "mean_excess_change": repr(fmean(values.values())), "by_event": {name: repr(value) for name, value in values.items()}}


# ---------------------------------------------------------------- panels

def panel(kind, seed, *, periods=160, names=12, ic=0.1, persistence=0.5, correlation=0.3, volatility=0.04, tails="normal", rule=None, trade="0.0005", hold=None, step="month", horizon=1,
          levels=0.0, premium=0.0, change=None, moving=0.0, index=False, **brief):
    """``ic`` is the correlation of the score with the return that follows, once the movement that all instruments share is taken out. ``levels`` adds a fixed level to each instrument's score, and
    ``premium`` a return for that level. ``moving`` is the autocorrelation of a prediction's outcome, for one that is no return.
    ``index`` compares a portfolio with the mean return of all instruments, in a column of its own.
    ``change(draw, table)`` may edit the table before it is written: a list of periods of {name: {"score", "outcome"}}."""
    draw, listed = random.Random(seed), [f"M{number:02d}" for number in range(1, names + 1)]
    starts = [date(1995 + number // 12, number % 12 + 1, 1) for number in range(periods + horizon)] if step == "month" else [
        date(2008, 1, 7) + timedelta(days=(7 if step == "week" else 1) * number) for number in range(periods + horizon)]
    entries = [weekday(day) for day in starts] if step != "day" else [date(2015, 1, 1) + timedelta(days=number) for number in range(periods + horizon)]
    size = {name: volatility * draw.uniform(0.75, 1.25) for name in listed}
    fixed = {name: levels * (1 - 2 * number / (names - 1)) if names > 1 else levels for number, name in enumerate(listed)}
    state, slow, single = {name: draw.gauss(0, 1) for name in listed}, {name: draw.gauss(0, 1) for name in listed}, []
    for _ in range(periods + horizon - 1):
        common, row = tail(draw, tails), {}
        for name in listed:
            state[name] = persistence * state[name] + math.sqrt(1 - persistence ** 2) * draw.gauss(0, 1)
            own = math.sqrt(1 - correlation) * (ic * state[name] + math.sqrt(1 - ic * ic) * tail(draw, tails))
            if moving:  # The outcome is a level that moves slowly, and the score sees a part of its last value.
                known = slow[name]
                slow[name] = moving * known + math.sqrt(1 - moving ** 2) * draw.gauss(0, 1)
                row[name] = {"score": known + 0.3 * draw.gauss(0, 1), "outcome": 0.2 + 0.03 * slow[name]}
                continue
            row[name] = {"score": state[name] + fixed[name], "outcome": size[name] * (own + math.sqrt(correlation) * common) + premium * fixed[name]}
        single.append(row)
    table = [{name: {"score": single[number][name]["score"], "outcome": sum(single[number + ahead][name]["outcome"] for ahead in range(horizon))} for name in listed} for number in range(periods)]
    if change:
        table = change(draw, table) or table
    charge = {name: draw.uniform(0.8, 1.2) for name in listed}
    portfolio, rows = kind == "portfolio", []
    for number, row in enumerate(table):
        entry, end = entries[number], entries[number + horizon]
        market = {"index": f"{fmean(cell['outcome'] for cell in row.values()):.7f}"} if index else {}
        for name, cell in row.items():
            rows.append({"instrument": name, "decision_date": (entry - timedelta(days=1)).isoformat(), "available_at": (entry - timedelta(days=1)).isoformat(), "entry_date": entry.isoformat(),
                         "exit_date": end.isoformat(), "score": f"{cell['score']:.5f}", "outcome": f"{cell['outcome']:.7f}",
                         **({"trade_cost": f"{float(trade) * charge[name]:.8f}"} if portfolio and trade is not None else {}),
                         **({"hold_cost": f"{float(hold) * charge[name]:.8f}"} if portfolio and hold is not None else {}), **market})
    common = {"instrument_column": "instrument", "decision_column": "decision_date", "available_column": "available_at", "score": {"kind": "column", "column": "score"}, "periods_per_year": 12}
    method = {**common, "module": "portfolio_rebalance", "entry_column": "entry_date", "session_column": "exit_date", "return_column": "outcome", "weighting": rule or {"kind": "long_short", "per_side": 3},
              "trade_cost_column": "trade_cost" if trade is not None else None, "hold_cost_column": "hold_cost" if hold is not None else None, "benchmark": {"kind": "column", "column": "index", "name": "Mean of all instruments"} if index else {"kind": "zero"}} if portfolio else {
        **common, "module": "prediction_rank", "outcome_start_column": "entry_date", "outcome_end_column": "exit_date", "outcome_column": "outcome"}
    words = {"question": "Do markets with a high score earn more?", "hypothesis": "Holding the markets with the highest score earns a positive return after costs."} if portfolio else {
        "question": "Does the score order the returns?", "hypothesis": "Shares with a higher score have higher returns in the following period."}
    order = order_for({**words, "specification": {"study_type": kind, "splits": {"kind": "chronological", "column": "exit_date", "training_through": CUTOFF}}, **brief}, method,
                      "percentage points per period" if portfolio else "rank correlation")
    return order, rows, panel_result(order, rows)


def by_period(order, rows):
    end, groups = order["analysis_method"].get("session_column") or order["analysis_method"]["outcome_end_column"], {}
    for row in rows:
        groups.setdefault(row[end], []).append(row)
    return [(key, groups[key]) for key in sorted(groups)]


def panel_result(order, rows):
    method, groups = order["analysis_method"], by_period(order, rows)
    name, score = method["instrument_column"], method["score"]["column"]
    values, paid, compared = {}, [], []
    if method["module"] == "prediction_rank":
        for key, group in groups:
            values[key] = spearman([float(row[score]) for row in group], [float(row[method["outcome_column"]]) for row in group])
    else:
        before = {}
        for number, (key, group) in enumerate(groups):
            listed = sorted(group, key=lambda row: (-float(row[score]), row[name]))
            rule = method["weighting"]
            if rule["kind"] == "long_short":
                book = {**{row[name]: 1 / rule["per_side"] for row in listed[:rule["per_side"]]}, **{row[name]: -1 / rule["per_side"] for row in listed[len(listed) - rule["per_side"]:]}}
            elif rule["kind"] == "sign":
                book = {row[name]: (1 if float(row[score]) > 0 else -1) / len(listed) for row in listed if float(row[score])}
            else:
                book = {row[name]: 1 / rule["count"] for row in listed[:rule["count"]]}
            gain = sum(book.get(row[name], 0) * float(row[method["return_column"]]) for row in group)
            trade, hold = (0 if not method[column] else 1 for column in ("trade_cost_column", "hold_cost_column"))
            cost = sum((abs(book.get(row[name], 0) - before.get(row[name], 0)) + (abs(book.get(row[name], 0)) if number == len(groups) - 1 else 0)) * float(row["trade_cost"]) for row in group) if trade else 0
            cost += sum(abs(book.get(row[name], 0)) * float(row["hold_cost"]) for row in group) if hold else 0
            against = float(group[0][method["benchmark"]["column"]]) if method["benchmark"]["kind"] == "column" else 0.0
            values[key] = 100 * (gain - cost - against)
            paid.append(100 * cost)
            compared.append(100 * against)
            before = book
    found = list(values.values())
    result = {"n": len(found), "mean_excess_change": repr(fmean(found)), "standard_deviation": repr(stdev(found)), "by_event": {key: repr(value) for key, value in values.items()}}
    return {**result, "cost_mean": repr(fmean(paid)), "gross_mean": repr(fmean(found) + fmean(paid) + fmean(compared))} if paid else result


def spearman(first, second):
    def places(values):
        return [sum(other < value for other in values) + (sum(other == value for other in values) + 1) / 2 for value in values]
    a, b, centre = places(first), places(second), (len(first) + 1) / 2
    size = math.sqrt(sum((x - centre) ** 2 for x in a) * sum((y - centre) ** 2 for y in b))
    return sum((x - centre) * (y - centre) for x, y in zip(a, b)) / size


# ---------------------------------------------------------------- what the rows cannot show

def context(order, result, *, claim="confirm", **changes):
    """A complete and honest context. The plan fits the study: its effect is found with a chance of about 90% in a holdout as long as needed."""
    module, cost = order["analysis_method"]["module"], order["approved"].get("round_trip_cost")
    values = [float(value) - float(cost or 0) for value in result["by_event"].values()]
    spread = stdev(values)
    basis = {"paired_event_change": f"{100 * float(cost)} basis points for a round trip, from quoted spreads" if cost else None,
             "portfolio_rebalance": "On average 5 basis points for each unit traded, from quoted half-spreads", "prediction_rank": None}[module]
    plan = {"study_type": {"paired_event_change": "event", "portfolio_rebalance": "portfolio", "prediction_rank": "prediction"}[module], "claim": claim, "expected_effect": f"{spread / 4:.4f}",
            "effect_basis": "Two published studies.", "variability": f"{spread:.4f}", "variability_basis": "Returns of similar studies.", "expected_observations": 180, "earlier_looks": [],
            "attempts_elsewhere": {"count": 0, "note": "Nothing else was tried."}, "search": None}
    plan.update(changes.pop("plan", {}))
    return {"plan": plan, "partition": {"role": "training", "training_through": CUTOFF}, "register": {"attempts": 1},
            "log": [{"at": "2026-11-16T08:40:00Z", "what": "Read the column names", "rows_through": None, "result_seen": False, "design": None}],
            "capabilities": {"study_type": plan["study_type"], "grades": ["exploratory", "historical_holdout", "confirmed"], "why": "Test"}, "texts": [TOLD], "cost_basis": basis,
            "designs": {"approved": APPROVED, "run": APPROVED}, **changes}

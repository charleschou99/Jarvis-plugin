"""Portfolio rebalancing.

In each period rank the instruments by a score that was known at the decision, hold a book of fixed weights from entry to exit,
charge a cost on each unit of changed weight and on each unit of held weight, subtract the benchmark, and report the mean
result per period in percentage points with its uncertainty, by year and by instrument.
"""
REVIEW_CALCULATION = {
    "quantity": "Mean net return per period of a rebalanced book",
    "latex": r"\bar{r} = \frac{1}{T}\sum_{t=1}^{T} 100\left[\sum_i w_{i,t} r_{i,t} - \sum_i |w_{i,t} - w_{i,t-1}|\, c_{i,t} "
             r"- \sum_i |w_{i,t}|\, h_{i,t} - b_t\right] - \frac{100}{T}\sum_{t \in E}\sum_i |w_{i,t}|\, x_{i,t}",
    "symbols": {"w_(i,t)": "Weight of instrument i in period t from the rule in weighting: +1/k and -1/k (long_short), the sign of the score "
                           "over the number of instruments (sign), or 1/k (long_only). w_(i,t-1) is 0 for the first period and after a period in E",
                "r_(i,t)": "Return from entry to exit as a decimal fraction (return_column)",
                "c_(i,t)": "Cost of each unit of changed weight at the entry (trade_cost_column)",
                "E": "The periods after which the book is closed: the last one, and each one whose next period is entered on a later day than it ends, unless between_periods is held",
                "x_(i,t)": "Cost of each unit of weight sold at such an exit (exit_cost_column, or trade_cost_column of that row)",
                "h_(i,t)": "Cost of each unit of held weight per period (hold_cost_column)",
                "b_t": "Benchmark of the period (benchmark), 0 for a fixed-zero benchmark",
                "T": "Number of periods in the partition"},
    "explanation": "Sort the instruments of each period by score, highest first, and equal scores by instrument name. The rule gives the "
                   "weights. The return of the book less its costs and its benchmark is the result of the period. The book starts and ends "
                   "flat, so the first entry and the last exit are charged. If the next entry comes on a later day than an exit, nothing was held in "
                   "between, so the book is closed at the exit and opened again, and both are charged. With between_periods held the book is kept over those days, and only the "
                   "change of its weights is charged. An instrument without a row in the new period is sold at the "
                   "exit cost of the period before.",
    "grouping": "All periods, by calendar year of the exit, and by instrument.",
    "aggregation": "Unweighted arithmetic mean over periods. Every period is one observation.",
}

from fractions import Fraction

from kit import panel_spec, panels
from kit.profiles import analysis_method


def weights(rule, scores):
    """({instrument: weight}, whether equal scores at the edge of the book left the choice to the name)."""
    ranked = sorted(sorted(scores), key=scores.get, reverse=True)  # Equal scores stay in the order of the names.
    if not ranked:
        raise ValueError("A period has no instrument with a score. Leave the period out of the data and say why.")
    if rule["kind"] == "sign":
        return {name: Fraction(1 if scores[name] > 0 else -1, len(ranked)) for name in ranked if scores[name]}, False
    short = rule["kind"] == "long_short"
    size = rule["per_side"] if short else rule["count"]
    if len(ranked) < size * (2 if short else 1):
        raise ValueError(f"A period has only {len(ranked)} instruments with a score. The rule needs {size * (2 if short else 1)}.")
    book = {name: Fraction(1, size) for name in ranked[:size]}
    edges = [size]
    if short:
        book.update({name: Fraction(-1, size) for name in ranked[-size:]})
        edges.append(len(ranked) - size)
    return book, any(0 < edge < len(ranked) and scores[ranked[edge - 1]] == scores[ranked[edge]] for edge in edges)


def amount(row, column):
    return Fraction(panels.number(row[column])) if column else Fraction(0)


def exit_cost(row, method):
    return amount(row, method.get("exit_cost_column") or method["trade_cost_column"])


def benchmark(period, rule):
    if rule["kind"] == "zero":
        return Fraction(0)
    values = {panels.number(row[rule["column"]]) for row in period["rows"].values()}
    if len(values) != 1:
        raise ValueError(f"The benchmark column {rule['column']} has different values within the period that ends on {period['exit']}. It holds one return for each period.")
    return Fraction(values.pop())


def closes(before, after, method):
    """Whether the book is sold between two periods. The days between an exit and a later entry have no return in the data, and the design says what holds there."""
    return panels.apart(before, after) and method.get("between_periods") != "held"


def same_cost(before, period, method):
    """One change of weight is one trade. Two different costs for it would leave open which of them was charged."""
    if not method.get("exit_cost_column") or panels.apart(before, period):
        return
    for name in before["rows"].keys() & period["rows"].keys():
        if exit_cost(before["rows"][name], method) != amount(period["rows"][name], method["trade_cost_column"]):
            raise ValueError(f"The exit cost of {name} on {before['exit']} differs from its entry cost on the same day. A change of weight is charged once, so both must be equal.")


def language():
    from lab import panel_formula  # Here, so that the archived code of a study includes the formula language.
    return panel_formula


def evaluate(order, rows):
    method = analysis_method(order)
    panel_spec.require_settings(method, "portfolio", order["unit"])
    periods, facts = panels.periods(rows, method, {"entry": method["entry_column"], "exit": method["session_column"]}, language)
    books, results, positions, by_name, held = [], [], [], 0, {}
    earned = {}  # {instrument: [periods long, periods short, gross, cost]}
    for index, period in enumerate(periods):
        before = periods[index - 1] if index else None
        if before and panels.later(panels.moment(before["exit"]), panels.moment(period["entry"])):
            raise ValueError(f"The period that ends on {period['exit']} starts before the one before it has ended. The periods of a portfolio must not overlap.")
        if before:
            same_cost(before, period, method)
            if closes(before, period, method):
                held = {}  # Sold at the exit before, where that was charged.
        closed = index == len(periods) - 1 or closes(period, periods[index + 1], method)
        book, tied = weights(method["weighting"], period["scores"])
        by_name += tied
        # A return that is missing or no number stops the study: to skip it would use what happened after the decision.
        returns = {name: amount(row, method["return_column"]) for name, row in period["rows"].items()}
        gross = cost = Fraction(0)
        for name in sorted(book.keys() | held.keys()):
            row, weight, change = period["rows"].get(name), book.get(name, Fraction(0)), abs(book.get(name, 0) - held.get(name, 0))
            charged = change * (amount(row, method["trade_cost_column"]) if row else exit_cost(before["rows"][name], method))
            if weight:
                charged += abs(weight) * amount(row, method["hold_cost_column"])
                if closed:
                    charged += abs(weight) * exit_cost(row, method)
            gain = weight * returns[name] if weight else Fraction(0)
            gross, cost = gross + gain, cost + charged
            mine = earned.setdefault(name, [0, 0, Fraction(0), Fraction(0)])
            mine[0] += weight > 0
            mine[1] += weight < 0
            mine[2] += gain
            mine[3] += charged
        compared = benchmark(period, method["benchmark"])
        results.append({"gross": 100 * gross, "cost": 100 * cost, "benchmark": 100 * compared, "net": 100 * (gross - cost - compared)})
        positions.append({"period": period["exit"], "entry": period["entry"], **{side: sorted(name for name, weight in book.items() if weight * sign > 0)
                                                                              for side, sign in (("long", 1), ("short", -1))}})
        books.append(book)
        held = book
    return report(order, method, periods, facts, results, positions, books, earned, by_name)


def report(order, method, periods, facts, results, positions, books, earned, by_name):
    net, unit, text = [result["net"] for result in results], order["unit"], panels.text
    found = panels.describe(net)
    gross, cost, compared = (panels.mean([result[key] for result in results]) for key in ("gross", "cost", "benchmark"))
    with panels.exact():
        spread = found["standard_deviation"]
        sharpe = found["mean"] / spread * panels.decimal(method["periods_per_year"]).sqrt() if spread else None
    years = panels.by_year(periods, net)
    fall = panels.drawdown(net)
    concentration, gaps, between = panels.concentration(books), panels.gaps(periods), method.get("between_periods")
    metrics = [("mean_net", "Mean net return per period", found["mean"], unit), ("mean_gross", "Mean return per period before costs", gross, unit),
               ("mean_cost", "Mean cost per period", cost, unit), ("t_careful", "Careful t-statistic", found["t_statistic_careful"], "standard errors"),
               ("sharpe", "Sharpe ratio per year", sharpe, "ratio"), ("maximum_drawdown", "Deepest fall of the running sum", fall, "percentage points")]
    return {"question": order["question"], "unit": unit, "n": len(net), "mean_excess_change": text(found["mean"]), "gross_mean": text(gross),
            "cost_mean": text(cost), "benchmark_mean": text(compared), **panels.statistics(found), "sharpe_ratio": text(sharpe), "maximum_drawdown": text(fall),
            "by_year": [{"year": year, "periods": len(values), "mean": text(panels.mean(values)), "total": text(sum(values))} for year, values in years.items()],
            "by_instrument": {name: {"periods_long": long, "periods_short": short, "gross": text(100 * gain), "cost": text(100 * paid), "net": text(100 * (gain - paid))}
                              for name, (long, short, gain, paid) in sorted(earned.items())},
            "cohorts": panels.cohorts(years), "by_event": {period["exit"]: text(value) for period, value in zip(periods, net)}, "positions": positions,
            "concentration": concentration, "return_series": [[period["exit"], text(value)] for period, value in zip(periods, net)],
            **facts, "gaps_between_periods": gaps, "periods_chosen_by_name": by_name, "risk": order.get("risk", ""),
            "metrics": [{"key": key, "label": label, "value": text(value), "unit": measured} for key, label, value, measured in metrics if value is not None],
            "limitations": [*panels.notes(facts),
                            *([f"GAPS: after {gaps['count']} of the {len(net)} periods the next entry comes on a later day than the exit, up to {gaps['longest_in_days']} days later. The data has no return for the days "
                               "between, and no column says which of them were trading days or whether a whole period is missing. " + (
                                "The design says that the book is held on, so only the change of its weights is charged. What it earned or lost on those days is not in this result." if between == "held" else
                                "So the book counts as closed there: it is sold at the exit and bought again at the entry, and both are charged. " + (
                                    "The design says so." if between else "The design does not say which of the two holds. If the book was held on, state between_periods held in the next design, and "
                                    "better let each period end on the day of the next entry, so that its return covers those days."))] if gaps["count"] else []),
                            *([f"In {by_name} periods equal scores at the edge of the book left the choice to the instrument name."] if by_name else []),
                            *([] if method["trade_cost_column"] or method["hold_cost_column"] else ["No cost is charged, so this is not the result of a strategy that can be traded."]),
                            f"The {len(net)} periods held {concentration['distinct_books']} different books, which is {panels.shown(concentration['effective_bets'])} effective bets. A book that is held "
                            "on is one decision observed again. Its periods add evidence about its return and none about the skill of choosing it.",
                            "Weights are set anew in each period and costs are charged on the change between target weights. Trades that only bring drifted weights back are not charged.",
                            "Each partition starts and ends without positions, so its first entry and last exit are charged.",
                            "The drawdown adds period returns on a constant stake and does not see falls within a period.",
                            "Size, price impact, margin and whether a price could be traded are not modelled.", *order.get("data_decisions", [])]}

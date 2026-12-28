"""Rank prediction.

In each period compute the Spearman rank correlation between a score that was known at the decision and the outcome that followed,
with mean ranks for equal values, and report the mean correlation over periods with its uncertainty and by year.
"""
REVIEW_CALCULATION = {
    "quantity": "Mean rank correlation of score and later outcome per period",
    "latex": r"\bar{\rho} = \frac{1}{T}\sum_{t=1}^{T} \frac{\sum_i (R_{i,t} - \bar{R}_t)(S_{i,t} - \bar{S}_t)}"
             r"{\sqrt{\sum_i (R_{i,t} - \bar{R}_t)^2 \, \sum_i (S_{i,t} - \bar{S}_t)^2}}",
    "symbols": {"R_(i,t)": "Rank of the score of instrument i among the instruments of period t (score)",
                "S_(i,t)": "Rank of its outcome in the same period (outcome_column)",
                "T": "Number of periods in the partition"},
    "explanation": "Rank the scores and the outcomes of each period. Equal values share the mean of their ranks. Correlate the two "
                   "sets of ranks within the period and average the correlations over periods. A positive mean says that instruments "
                   "with a higher score tended to have a higher outcome.",
    "grouping": "All periods and by calendar year of the end of the outcome.",
    "aggregation": "Unweighted arithmetic mean over periods. Every period is one observation.",
}

from fractions import Fraction

from kit import panel_spec, panels
from kit.profiles import analysis_method


def deviations(values):
    """{instrument: its rank less the mean rank}, with the mean of the ranks for equal values."""
    order = sorted(values, key=lambda name: values[name])
    found, at = {}, 0
    while at < len(order):
        end = at
        while end + 1 < len(order) and values[order[end + 1]] == values[order[at]]:
            end += 1
        for name in order[at:end + 1]:
            found[name] = Fraction(at + end - len(order) + 1, 2)
        at = end + 1
    return found


def correlate(period, outcomes):
    """(the correlation, the share of it that comes from each instrument, the score ranks as a book)."""
    first, second = deviations(period["scores"]), deviations({name: outcomes[name] for name in period["scores"]})
    size = sum(value * value for value in first.values()) * sum(value * value for value in second.values())
    if len(first) < 3 or not size:
        raise ValueError(f"The period that ends on {period['exit']} has no rank correlation: it needs at least three instruments, and neither all scores nor all "
                         "outcomes may be equal. Leave the period out of the data and say why.")
    with panels.exact():
        root = panels.decimal(size).sqrt()
        parts = {name: panels.decimal(first[name] * second[name]) / root for name in first}
        value = panels.decimal(sum(first[name] * second[name] for name in first)) / root
    gross = sum(map(abs, first.values()))
    return value, parts, {name: rank / gross for name, rank in first.items()}


def language():
    from lab import panel_formula  # Here, so that the archived code of a study includes the formula language.
    return panel_formula


def evaluate(order, rows):
    method = analysis_method(order)
    panel_spec.require_settings(method, "prediction", order["unit"])
    periods, facts = panels.periods(rows, method, {"entry": method["outcome_start_column"], "exit": method["outcome_end_column"]}, language)
    values, books, earned = [], [], {}
    for period in periods:
        # An outcome that is missing stops the study: to skip it would use what happened after the decision.
        value, parts, book = correlate(period, {name: panels.number(row[method["outcome_column"]]) for name, row in period["rows"].items()})
        values.append(value)
        books.append(book)
        for name, part in parts.items():
            mine = earned.setdefault(name, [0, 0])
            mine[0] += 1
            with panels.exact():
                mine[1] += part
    most, alone = panels.windows(periods)
    found, unit, text, years = panels.describe(values, most), order["unit"], panels.text, panels.by_year(periods, values)
    concentration = panels.concentration(books, alone)
    overlap = [f"Up to {most} outcome windows are open at once. Only {alone} of the {len(values)} periods do not overlap, and only those are independent. The careful "
               "t-statistic allows for most of it, the plain one for none."] if most > 1 else []
    metrics = [("mean_rank_correlation", "Mean rank correlation", found["mean"], unit),
               ("t_careful", "Careful t-statistic", found["t_statistic_careful"], "standard errors")]
    return {"question": order["question"], "unit": unit, "n": len(values), "mean_excess_change": text(found["mean"]), **panels.statistics(found),
            "non_overlapping_periods": alone, "open_windows": most,
            "by_year": [{"year": year, "periods": len(some), "mean": text(panels.mean(some))} for year, some in years.items()],
            "by_instrument": {name: {"periods": count, "contribution": text(total)} for name, (count, total) in sorted(earned.items())},
            "cohorts": panels.cohorts(years), "by_event": {period["exit"]: text(value) for period, value in zip(periods, values)},
            "concentration": concentration, "return_series": [[period["exit"], text(value)] for period, value in zip(periods, values)],
            **facts, "risk": order.get("risk", ""),
            "metrics": [{"key": key, "label": label, "value": text(value), "unit": measured} for key, label, value, measured in metrics if value is not None],
            "limitations": [*panels.notes(facts), *overlap,
                            f"The order of the instruments changed as often as in {panels.shown(concentration['effective_bets'])} complete renewals over {len(values)} periods. An order that stays is one "
                            "prediction observed again. Even an order drawn anew each time keeps about a third by chance.",
                            "A rank correlation is not a return. It says nothing about costs, size or whether a trade could be made.", *order.get("data_decisions", [])]}

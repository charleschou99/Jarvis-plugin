"""Calculation descriptions for exact, reviewed tests."""
from .research import valid_benchmark


FIELDS = ("quantity", "latex", "explanation", "entry_point", "symbols", "benchmark", "window",
          "threshold", "grouping", "aggregation", "open_choices")


def paired_event_change(method):
    benchmark = method.get("benchmark")
    if not valid_benchmark(benchmark):
        benchmark_field = "Benchmark change column or fixed-zero rule to be specified"
    elif benchmark["kind"] == "zero":
        benchmark_field = "0 for every pair (fixed zero)"
    elif benchmark["kind"] != "matched_control":
        benchmark_field = "Benchmark change column or fixed-zero rule to be specified"
    else:
        benchmark_field = f"{benchmark['name']} change from the {benchmark['column']} column"
    return {
        "quantity": "Mean benchmark-adjusted change in eligible event pairs",
        "latex": r"\bar{e} = \frac{1}{n}\sum_{i=1}^{n}\left[(y_{i,\mathrm{after}} - y_{i,\mathrm{before}}) - b_i\right]",
        "explanation": "For each supplied pair, subtract the before value and the benchmark change from the after value. Average the resulting changes overall and within each cohort. The recipe reports descriptive means.",
        "symbols": {
            "e_bar": "Mean excess change (mean_excess_change)",
            "y_(i,before)": method.get("before") or "Before column to be specified",
            "y_(i,after)": method.get("after") or "After column to be specified",
            "b_i": benchmark_field,
            "i": "Pair identified by a unique event_id",
            "n": "Number of eligible pairs in the reported group",
        },
        "grouping": "Overall and by the cohort column. Empty cohorts use the unspecified group.",
        "aggregation": "Unweighted arithmetic mean within each reported group",
    }


def daily_range_gap(method):
    return {
        "quantity": "Share of qualifying opening gaps filled by each horizon",
        "latex": (
            r"\begin{aligned}"
            r"\mathrm{up}_t &:\ O_t > H_{t-1}(1+\delta) \\ "
            r"\mathrm{down}_t &:\ O_t < L_{t-1}(1-\delta) \\ "
            r"\mathrm{rate}_h &= \frac{1}{|E_h|}\sum_{t\in E_h} \mathbf{1}\{F_t\le h\}"
            r"\end{aligned}"
        ),
        "explanation": ("Compare the open with the previous session's high and low. An up gap fills when a "
                        "session low reaches the prior high. A down gap fills when a session high reaches "
                        "the prior low. The event session counts as session one. Use consecutive sessions "
                        "and supply a prior bar to score the first session. An empty eligible set has no rate."),
        "symbols": {
            "t": method.get("session_column") or "Session date column to be specified",
            "O_t": "Current session open (open column)",
            "H_(t-1)": "Prior session high (high column)",
            "L_(t-1)": "Prior session low (low column)",
            "delta": "0.003 of the corresponding prior-session boundary",
            "h": "Follow-up horizon (1, 5, or 20 sessions)",
            "F_t": "First session index that touches the prior boundary using high or low, or infinity if untouched",
            "E_h": "Qualifying gap events with at least h sessions of follow-up",
            "|E_h|": "Number of eligible gaps at horizon h",
            "1{condition}": "1 if the event fills by h, otherwise 0",
        },
        "threshold": "Strictly more than 0.30% beyond the prior-session high or low",
        "benchmark": "Previous session's high and low. The fixed-zero study setting adds no separate control.",
        "grouping": "Both directions pooled at each of 1, 5, and 20 sessions",
        "aggregation": "Filled eligible gaps divided by all eligible gaps at that horizon",
    }


# Keep shipped implementation hashes stable for existing approvals. A replacement
# recipe must declare its own REVIEW_CALCULATION or update this mapping.
BUILT_INS = {
    ("paired_event_change", "18dec6d9fce7ec45984c80967666f23157874f69f65d848100d185ad4255a57a"): paired_event_change,
    ("daily_range_gap", "d43511e33a781599b03bd6664de5a76edb2d2faec33de29b44535f11ffb9682a"): daily_range_gap,
}


def formula_fields(value):
    """Keep the calculation display fields shared by proposals and installed recipes."""
    if not isinstance(value, dict):
        return {}
    fields = {key: value[key].strip()
              for key in ("quantity", "latex", "explanation", "threshold", "grouping", "aggregation")
              if isinstance(value.get(key), str) and value[key].strip()}
    symbols = value.get("symbols")
    if isinstance(symbols, dict) and all(isinstance(k, str) and k.strip() and isinstance(v, str) and v.strip()
                                         for k, v in symbols.items()):
        fields["symbols"] = symbols
    return fields


def describe(research, installed, recipe_calculation=None, *, legacy=False):
    method = research["analysis_method"] or {}
    proposed = formula_fields(method.get("calculation"))
    description = method.get("method")
    calculation = {
        "quantity": research["metric"],
        "explanation": description if isinstance(description, str) and description.strip() else research["test"],
    }
    if installed:
        calculation.update(formula_fields(recipe_calculation))
        # A descriptive recipe can supply the statistic for a separate research decision.
        if "threshold" in proposed:
            calculation.setdefault("threshold", proposed["threshold"])
        calculation["entry_point"] = method["module"] + ".evaluate"
        if recipe_calculation and "benchmark" in recipe_calculation:
            calculation["benchmark"] = recipe_calculation["benchmark"]
    else:
        calculation.update(proposed)
        name = method.get("name")
        calculation["entry_point"] = (f"{name.strip()} (proposed, implementation pending)"
                                      if isinstance(name, str) and name.strip()
                                      else "Proposed calculation. Implementation pending.")
    unresolved = list(research["implementation_requirements"])
    if legacy or (method and (method.get("module") in ("paired_event_change", "software_ab") or proposed
                              or research.get("benchmark") or research.get("benchmark_description"))):
        if not calculation.get("latex"):
            unresolved.append("Specify the LaTeX formula for this method.")
        if not calculation.get("symbols"):
            unresolved.append("Map the formula symbols to their inputs.")
    if installed and method.get("benchmark") != research["benchmark"]:
        unresolved.append("Resolve the difference between the study benchmark and the installed recipe benchmark.")
    if unresolved:
        calculation["open_choices"] = unresolved
    return calculation


def benchmark_text(rule):
    if isinstance(rule, dict):
        if rule.get("kind") == "control_group":
            return f"Control {rule['control']}, treatment {rule['treatment']} from the {rule['column']} column"
        if rule.get("kind") == "matched_control":
            return f"Matched control {rule['name']} from the {rule['column']} column"
        if rule.get("kind") == "column":
            return f"Benchmark return of each period from the {rule['column']} column"
        if rule.get("kind") == "zero":
            return "Fixed zero"
        if rule.get("kind") == "custom":
            return rule["description"]
    return "Benchmark to be specified"


def markdown(test, calculation):
    fields = [test]
    for key in FIELDS:
        value = calculation.get(key)
        if not value:
            continue
        if key == "latex":
            fields.append("$$\n" + value + "\n$$\n\nLaTeX source\n\n```latex\n" + value + "\n```")
            continue
        if isinstance(value, dict):
            value = "\n" + "\n".join(f"- {symbol} — {mapping}" for symbol, mapping in sorted(value.items()))
        if isinstance(value, list):
            value = "\n" + "\n".join("- " + item for item in value)
        fields.append(f"**{key.replace('_', ' ').capitalize()}** {value}")
    return "\n\n".join(fields)

"""Made-up panels, their settings and their specifications, for the tests of the two panel methods."""
from datetime import date, timedelta
import json
from pathlib import Path
import random
import types

from kit import engine
from spec_support import Pipeline

ROOT = Path(__file__).resolve().parents[1]
CUTOFF = "2021-12-31"
SETTINGS = {kind: json.loads((ROOT / "recipes" / f"{name}.json").read_text(encoding="utf-8"))
            for kind, name in (("portfolio", "portfolio_rebalance"), ("prediction", "prediction_rank"))}
UNITS = {"portfolio": "percentage points per period", "prediction": "rank correlation"}
NAMES = ("ALFA", "BETA", "CEDAR", "DELTA", "ECHO", "FOXTROT")


def settings(kind="portfolio", **changes):
    """The shipped settings with changes. required_inputs follows the columns, as a careful researcher would write it."""
    method = {**SETTINGS[kind], **changes}
    if method["score"]["kind"] == "column":
        method.pop("score_inputs", None)
    if "required_inputs" not in changes:
        read = [method["score"]["column"]] if method["score"]["kind"] == "column" else method["score_inputs"]
        method["required_inputs"] = list(dict.fromkeys([*(value for name, value in method.items() if name.endswith("_column") and value), *read,
                                                        *([method["benchmark"]["column"]] if "column" in method["benchmark"] else [])]))
    return method


def panel(periods=12, names=NAMES, seed=1, *, kind="portfolio", start=date(2021, 1, 1), step=30, edge=0.0, digits=4, whole_scores=False):
    """One row for each instrument and period. ``edge`` moves the return with the score. ``whole_scores`` makes many equal scores."""
    chance, rows = random.Random(seed), []
    for number in range(periods):
        entry = start + timedelta(days=step * number)
        end = entry + timedelta(days=step)
        for name in names:
            score = chance.randint(-2, 2) if whole_scores else round(chance.gauss(0, 1), digits)
            move = round(chance.gauss(0, 0.03) + edge * score, digits + 2)
            days = {"instrument": name, "decision_date": str(entry - timedelta(days=1)), "available_at": str(entry - timedelta(days=2))}
            rows.append({**days, "entry_date": str(entry), "exit_date": str(end), "score": str(score), "period_return": f"{move:.6f}",
                         "trade_cost": f"{chance.randint(1, 20) / 10000:.4f}", "hold_cost": f"{chance.randint(0, 5) / 10000:.4f}"} if kind == "portfolio" else
                        {**days, "outcome_start": str(entry), "outcome_end": str(end), "score": str(score), "outcome": f"{move:.6f}"})
    return rows


def run(method, rows, **order):
    """The recipe alone, without a specification. ``order`` can replace what the work order says."""
    from importlib import import_module
    kind = {"portfolio_rebalance": "portfolio", "prediction_rank": "prediction"}[method["module"]]
    recipe = import_module("recipes." + method["module"])
    return recipe.evaluate({"question": "Q", "unit": UNITS[kind], "risk": "R", "analysis_method": method, **order}, rows)


def specification(method, cutoff=CUTOFF, **clauses):
    """The specification that fits these settings, written clause by clause as a person would."""
    portfolio, score, none = method["module"] == "portfolio_rebalance", method["score"], {"kind": "not_applicable", "reason": "Nothing is left out."}
    entry, end = (method["entry_column"], method["session_column"]) if portfolio else (method["outcome_start_column"], method["outcome_end_column"])
    known = {"available_by": method["available_column"]} if method["available_column"] else {}
    costs = {word: method[name] for word, name in (("trade", "trade_cost_column"), ("last_exit", "exit_cost_column"), ("hold", "hold_cost_column"), ("between", "between_periods")) if method.get(name)}
    return {
        "study_type": "portfolio" if portfolio else "prediction",
        "mechanism": {"kind": "statement", "text": "Investors are slow to use the score."},
        "falsifier": {"kind": "statement", "text": "The mean is zero or negative in the holdout."},
        "identity": {"kind": "panel", "instrument": method["instrument_column"], "period": end, "missing": "leave_out" if method.get("allow_missing") else "refuse"},
        "eligibility": none, "exclusions": none,
        "timestamps": {"kind": "decision", "decision": method["decision_column"], **known},
        "score": dict(score) if score["kind"] == "column" else {**score, "inputs": method["score_inputs"]},
        "direction": {"kind": "higher_score_long" if portfolio else "score_with_outcome", "expected": "positive"},
        "outcome": {"kind": "period_return" if portfolio else "later_value", "measure": method["measure"], "column": method["return_column" if portfolio else "outcome_column"]},
        "comparator": dict(method["benchmark"]),
        "units": {"kind": "unit", "unit": UNITS["portfolio" if portfolio else "prediction"]},
        "aggregation": {"kind": "arithmetic_mean", "by": "year"},
        "weights": dict(method["weighting"]) if portfolio else {"kind": "equal"},
        "entry_exit": {"kind": "period_dates", "entry": entry, "exit": end, "horizon": "One period, as supplied."},
        "assumptions": {"kind": "list", "items": ["Prices could be traded."]},
        "costs": {"kind": "columns", **costs} if portfolio and costs else {"kind": "not_applied", "reason": "This is no trade."},
        "splits": {"kind": "chronological", "column": end, "training_through": cutoff},
        "acceptance": {"kind": "not_applicable", "reason": "Exploratory only."},
        "stopping": {"kind": "fixed_sample"},
        "tolerance": {"kind": "absolute", "per_event": "0.000000000001", "total": "0.000000000001"}, **clauses}


def request(method, specification=None, **changes):
    kind = "portfolio" if method["module"] == "portfolio_rebalance" else "prediction"
    return {"question": "Do listed stocks with a high score return more in the next month?", "hypothesis": "A high score is followed by a high return.",
            "universe": "Listed stocks", "population": "Listed stocks with a score", "event_definition": "Each monthly decision", "window": "One month after each decision",
            "metric": method["measure"], "unit": UNITS[kind], "benchmark": method["benchmark"], "test": "Average the result over all periods.", "risk": "Few periods.",
            "deliverable": "The mean per period.", "analysis_method": method, **({"specification": specification} if specification else {}), **changes}


class PanelPipeline(Pipeline):
    def study(self, method, rows, specified=None, name="one", *, fails=None, order_fails=None, cutoff=CUTOFF, **changes):
        self.register(name, rows, asset_class="equities")
        draft = self.op("framing", request=request(method, specified, **changes), operation_id=name, topic="equity-events")
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
        order = self.op("order", parent=approved["run_id"], fails=order_fails)
        if order_fails:
            return order
        end = method["session_column" if "return_column" in method else "outcome_end_column"]
        self.op("split-dataset", dataset_id=name, training_through=cutoff, date_column=end)
        return self.op("study", parent=order["run_id"], dataset_id=name, fails=fails)

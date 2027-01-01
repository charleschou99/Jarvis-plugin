"""Synthetic checks only. Exercise the installed portfolio code and its independent specification trace in memory."""
from copy import deepcopy
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kit import checks, datasets, profiles, specification, study
from kit.store import digest, encode

ROOT = Path(__file__).resolve().parents[1]
FIELD = "period_execution_v1"
PREFIX = FIELD + ":sha256="
CUTOFF = "2018-06-30"
UNIT = "percentage points per period"
PLAN = {"study_type": "portfolio", "claim": "estimate", "expected_effect": "0.02", "effect_basis": "Synthetic.",
        "variability": "0.1", "variability_basis": "Synthetic.", "expected_observations": 12,
        "earlier_looks": [], "attempts_elsewhere": {"count": 0, "note": "Synthetic."}, "search": None}
CONTEXT = {"partition": {"role": "training", "training_through": CUTOFF},
           "cost_basis": "3 basis points per period for each unit held"}


def example():
    source = {f"{name}{i}": {"spread": "0.0002", "turnover": "0.0001"} for name in ("p", "q") for i in range(1, 4)}
    rows = []
    for i, gross in enumerate(("0.004", "0.002", "-0.003"), 1):
        start, end = f"2018-{i:02d}-01", f"2018-{i + 1:02d}-01"
        components = [{"kind": "execution", "name": key, "amount": amount, "source": f"{digest(source)}#p{i}/{key}"}
                      for key, amount in source[f"p{i}"].items()]
        evidence = {"instrument": "Basket A", "entry": start, "exit": end, "unit": "fraction", "components": components}
        rows.append({"instrument": "Basket A", "entry_date": start, "exit_date": end, "available_at": start, "decision_date": start,
                     "score": "1", "period_return": gross, "trade_cost": "0", "hold_cost": "0.0003", FIELD: encode(evidence)})
    return rows


def terms(method):
    none = {"kind": "not_applicable", "reason": "No exclusions."}
    costs = {k: method[v] for k, v in (("hold", "hold_cost_column"), ("trade", "trade_cost_column"),
                                      ("last_exit", "exit_cost_column")) if method.get(v)}
    return {
        "study_type": "portfolio", "mechanism": {"kind": "statement", "text": "Slow reversal."},
        "falsifier": {"kind": "statement", "text": "Negative mean."},
        "identity": {"kind": "panel", "instrument": "instrument", "period": "exit_date", "missing": "refuse"},
        "eligibility": none, "exclusions": none,
        "timestamps": {"kind": "decision", "decision": "decision_date", "available_by": "available_at"},
        "score": method["score"], "direction": {"kind": "higher_score_long", "expected": "positive"},
        "outcome": {"kind": "period_return", "measure": method["measure"], "column": "period_return"},
        "comparator": dict(method["benchmark"]), "units": {"kind": "unit", "unit": UNIT},
        "aggregation": {"kind": "arithmetic_mean", "by": "year"}, "weights": dict(method["weighting"]),
        "entry_exit": {"kind": "period_dates", "entry": "entry_date", "exit": "exit_date", "horizon": "One period."},
        "assumptions": {"kind": "list", "items": ["Modeled costs only."]}, "costs": {"kind": "columns", **costs},
        "splits": {"kind": "chronological", "column": "exit_date", "training_through": CUTOFF},
        "acceptance": {"kind": "not_applicable", "reason": "Estimate only."}, "stopping": {"kind": "fixed_sample"},
        "tolerance": {"kind": "absolute", "per_event": "0.000000001", "total": "0.000000001"}}


def fixture(rows, *, declared=True, typed=True, trade=None, last_exit=None, plan=PLAN):
    method = json.loads((ROOT / "recipes/portfolio_rebalance.json").read_text(encoding="utf-8"))
    method.update(weighting={"kind": "sign"}, trade_cost_column=trade)
    if not trade:
        method["required_inputs"].remove("trade_cost")
    if last_exit:
        method["exit_cost_column"] = last_exit
        method["required_inputs"].append(last_exit)
    if declared:
        method["required_inputs"].append(FIELD)
        method["checks"].append(PREFIX + digest(sorted(rows, key=encode)))
    method = profiles.bind_method(method)
    brief = {"question": "What is the net basket return?", "unit": UNIT, "metric": method["measure"],
             "benchmark": method["benchmark"], "analysis_method": deepcopy(method)}
    if typed:
        brief["specification"] = terms(method)
    if plan:
        brief["evidence_plan"] = deepcopy(plan)
    order = {"approved": brief, "brief_sha256": digest(brief), "analysis_method": method, "question": brief["question"], "unit": UNIT}
    return order, rows, study.analyze(order, rows, input_provenance={"observations": {"training_through": CUTOFF}})


def findings(case, **context):
    return list(checks._costs(*case, {**CONTEXT, **context}))


def explained(items):
    return [item for item in items if item["evidence"].get("check") == "execution_unverified"]


class Bundled(unittest.TestCase):
    def test_registered_snapshot_typed_portfolio_deducts_once_and_preserves_execution_limit(self):
        rows = example()
        with TemporaryDirectory() as folder:
            data, config = Path(folder, "training.csv"), Path(folder, "registry.json")
            with data.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
            entry = {"kind": "observations", "evidence": "synthetic", "path": data.name, "version": "1",
                     "source": "Synthetic", "sha256": sha256(data.read_bytes()).hexdigest()}
            config.write_text(encode({"fixture": entry}), encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(config)}):
                registry = datasets.registry(ROOT)
                _, received = datasets.snapshot(registry, "fixture")
            self.assertEqual(rows, received)
        order, _, result = case = fixture(received)
        brief = order["approved"]
        self.assertEqual(profiles.execution_readiness(brief), "ready")
        spec = brief["specification"]
        specification.validate(spec)
        self.assertEqual(spec["costs"], {"kind": "columns", "hold": "hold_cost"})
        self.assertTrue(all(c["status"] != "conflict" for c in result["specification"]["clauses"]))
        self.assertEqual([r["cost"] for r in result["specification"]["trace"]["rows"]], ["0.03"] * 3)
        self.assertEqual(result["gross_mean"], "0.1")
        self.assertEqual(result["cost_mean"], "0.03")
        self.assertEqual(result["mean_excess_change"], "0.07")
        self.assertEqual(result["by_event"], {"2018-02-01": "0.37", "2018-03-01": "0.17", "2018-04-01": "-0.33"})
        before = encode(case)
        items = checks.run(*case, context=CONTEXT)
        self.assertEqual(before, encode(case))
        self.assertNotIn("costs_missing", [i["code"] for i in items], findings(case))
        self.assertNotIn("costs_wrong", [i["code"] for i in items])
        notice, = explained(items)
        self.assertEqual(notice["severity"], checks.WARNING)
        self.assertEqual(notice["code"], checks.NOT_CHECKED)
        self.assertEqual(notice["evidence"][FIELD], digest(sorted(rows, key=encode)))
        self.assertIn("unverified", notice["statement"])
        self.assertEqual(findings(case), findings((order, rows[::-1], result)))
        self.assertIn("timing_not_shown", [i["code"] for i in items])

    def reject(self, case, *, missing=True, **context):
        items = findings(case, **context)
        self.assertFalse(explained(items))
        self.assertIn("costs_wrong", [item["code"] for item in checks.blockers(items)], items)
        if missing:
            self.assertIn("costs_missing", [item["code"] for item in items], items)
        self.assertNotIn("private-value", encode(items))

    def test_hold_charge_or_label_alone_keeps_the_generic_warning(self):
        rows = example()
        for row in rows:
            del row[FIELD]
        case = fixture(rows, declared=False)
        items = findings(case, cost_basis="Trading is included in the holding charge.")
        self.assertEqual([i["code"] for i in items if i["severity"] == "warning" and i["code"] != "not_checked"],
                         ["costs_missing"])
        self.assertIn("No separate trading cost is shown", next(i["statement"] for i in items if i["code"] == "costs_missing"))
        self.assertFalse(explained(items))
        self.assertFalse(checks.blockers(items))
        for row in rows:
            row["hold_cost"] = "0"
        self.assertIn("costs_missing", [i["code"] for i in checks.blockers(findings(fixture(rows, declared=False)))])

    def test_partial_evidence_and_unapproved_or_changed_declarations(self):
        self.reject(fixture(example(), declared=False))
        order, rows, result = case = fixture(example())
        rows[1].pop(FIELD)
        self.reject(case)
        for change in ("digest", "method", "source", "omitted", "duplicate", "input", "blank", "wrong"):
            with self.subTest(change=change):
                order, rows, result = case = fixture(example())
                method = order["analysis_method"]
                if change == "digest":
                    order["brief_sha256"] = "1" * 64
                elif change == "method":
                    method["checks"].append("Another check")
                else:
                    if change == "source":
                        method["implementation_sha256"] = "1" * 64
                    elif change == "omitted":
                        method["checks"].pop()
                    elif change == "duplicate":
                        method["checks"].append(method["checks"][-1])
                    elif change == "input":
                        method["required_inputs"].remove(FIELD)
                    elif change == "blank":
                        method["checks"][-1] = PREFIX
                    else:
                        method["checks"][-1] = PREFIX + "1" * 64
                    order["approved"]["analysis_method"] = deepcopy(method)
                    order["brief_sha256"] = digest(order["approved"])
                self.reject(case)

    def test_disappearing_or_changed_installed_recipe(self):
        case = fixture(example())
        for source in (None, b"replaced"):
            with self.subTest(source=source), patch("kit.methods.installed", return_value=source):
                self.reject(case)

    def test_different_rows_even_with_matching_economics_need_new_evidence(self):
        order, rows, result = case = fixture(example())
        rows[0][FIELD] = rows[0][FIELD].replace("#p1/", "#p9/")
        self.reject(case)
        order, rows, result = case = fixture(example())
        rows[0]["unused"] = "private-value"
        self.reject(case)

    def test_only_an_estimate_on_the_committed_training_partition(self):
        self.reject(fixture(example(), plan=None))
        self.reject(fixture(example(), plan={**PLAN, "claim": "confirm"}))
        case = fixture(example())
        self.reject(case, plan={**PLAN, "claim": "confirm"})
        self.reject(case, designs={"approved": "f" * 64, "run": case[0]["brief_sha256"]})
        for partition in ({}, None, {"role": "training"}, {"role": "holdout", "training_through": CUTOFF},
                          {"role": "confirmation", "training_through": CUTOFF},
                          {"role": "training", "training_through": "2018-03-31"},
                          {"role": "training", "training_through": "2018-07-31"}):
            with self.subTest(partition=partition):
                self.reject(case, partition=partition)

    def test_malformed_cells_fail_even_with_matching_committed_digest(self):
        original = example()[0][FIELD]
        for value in ("", "null", "true", "1", "{}", "[]", "private-value", None, "{" * 3000,
                      '{"unit":"fraction",' + original[1:], original.replace('"kind":', '"kind":"execution","kind":', 1)):
            with self.subTest(value=str(value)[:20]):
                rows = example()
                rows[0][FIELD] = value
                self.reject(fixture(rows))

    def test_incomplete_or_ambiguous_components_even_if_declared(self):
        for change in ("missing", "mixed", "same_name", "same_source", "across_rows", "wrong_unit", "swapped",
                       "different_entry", "different_exit", "different_instrument", "empty", "null", "extra", "pretend"):
            with self.subTest(change=change):
                rows = example()
                cell = json.loads(rows[0][FIELD])
                first, second = cell["components"]
                if change == "missing":
                    cell["components"].pop()
                    first["amount"] = "0.0003"
                elif change == "mixed":
                    first["kind"] = "holding"
                elif change == "same_name":
                    second["name"] = first["name"]
                elif change == "same_source":
                    second["source"] = first["source"]
                elif change == "across_rows":
                    first["source"] = json.loads(rows[1][FIELD])["components"][0]["source"]
                elif change == "wrong_unit":
                    cell["unit"] = "percent"
                elif change == "swapped":
                    cell = json.loads(rows[1][FIELD])
                elif change.startswith("different_"):
                    cell[change.removeprefix("different_")] = "private-value"
                elif change == "empty":
                    cell["components"] = []
                elif change == "null":
                    cell["components"][0] = None
                elif change == "extra":
                    first["filled"] = True
                else:
                    cell["verified"] = True
                rows[0][FIELD] = encode(cell)
                self.reject(fixture(rows))

    def test_finite_nonnegative_exact_amounts_and_sourced_execution_required(self):
        for field, values in (("amount", ("0", "-0.0002", "NaN", "inf", True, 0.0002, None, "2e-4", "0.0002000000000000000000000000001")),
                              ("source", ("source", "private-value", "#" * 64, "", None)),
                              ("kind", ("free", "diagnostic", "actual_fill")), ("name", ("", "a b", "unknown!"))):
            for value in values:
                with self.subTest(field=field, value=value):
                    rows = example()
                    cell = json.loads(rows[0][FIELD])
                    cell["components"][0][field] = value
                    rows[0][FIELD] = encode(cell)
                    self.reject(fixture(rows))
        rows = example()
        for row in rows:
            row[FIELD] = row[FIELD].replace('"execution"', '"holding"')
        self.reject(fixture(rows))

    def test_separate_charges_cannot_be_added_or_hidden_by_a_null_method_column(self):
        for column, trade, last_exit in (("trade_cost", None, None), ("exit_cost", None, None),
                                         ("Trade Cost", None, None), ("EXIT-COST", None, None),
                                         ("trade_cost", "trade_cost", None), ("liquidation", "trade_cost", "liquidation")):
            with self.subTest(column=column, trade=trade):
                rows = example()
                if last_exit:
                    for row in rows:
                        row[column] = "0"
                rows[-1][column] = "0.0001"
                self.reject(fixture(rows, trade=trade, last_exit=last_exit), missing=trade is None)

    def test_claimed_costs_and_result_must_agree_even_after_rounding(self):
        for path in (("cost_mean",), ("gross_mean",), ("mean_excess_change",), ("benchmark_mean",),
                     ("metrics", 2, "value"), ("by_event", "2018-03-01"), ("by_instrument", "Basket A", "cost"),
                     ("positions", 0, "entry"), ("return_series", 0, 1), ("specification", "trace", "rows", 1, "cost")):
            with self.subTest(path=path):
                order, rows, result = case = fixture(example())
                where = result
                for key in path[:-1]:
                    where = where[key]
                where[path[-1]] += "000000000000000001"
                self.reject(case)

    def test_compatible_schedule_compares_both_rates_and_a_conflicting_schedule_blocks(self):
        rates = [{"amount": rate, "basis": basis, "unit": "bps", "group": "all", "source": "Synthetic"}
                 for rate, basis in (("0", "one_side"), ("3", "per_period"))]
        case = fixture(example(), trade="trade_cost", plan={**PLAN, "costs": rates})
        self.assertEqual(len(explained(findings(case))), 1)
        rates[1]["amount"] = "4"
        self.reject(fixture(example(), trade="trade_cost", plan={**PLAN, "costs": rates}), missing=False)
        self.reject(case, plan={**PLAN, "costs": rates}, missing=False)

    def test_cost_basis_and_stress_checks_are_preserved(self):
        rows = example()
        rows[0]["period_return"] = "0.002"
        case = fixture(rows)
        self.assertIn("edge_dies_at_double_cost", [i["code"] for i in findings(case)])
        self.assertIn("costs_wrong", [i["code"] for i in checks.blockers(findings(
            case, cost_basis="30 basis points per period for each unit held"))])
        self.assertIn("cost_basis", [i["evidence"].get("missing") for i in findings(case, cost_basis=None)])

    def test_signed_weights_positive_execution_and_mixed_holding_costs(self):
        rows = example()
        for row in list(rows):
            cell = json.loads(row[FIELD])
            cell["components"][1]["kind"] = "holding"
            row[FIELD] = encode(cell)
            cell["instrument"] = "Basket B"
            for item in cell["components"]:
                item["source"] = item["source"].replace("#p", "#q")
            rows.append({**row, "instrument": "Basket B", "score": "-1", FIELD: encode(cell)})
        for typed in (False, True):
            case = fixture(rows, typed=typed, trade="trade_cost")
            self.assertEqual(len(explained(findings(case))), 1)
            self.assertEqual(case[2]["cost_mean"], "0.03")
            self.assertEqual(case[2]["mean_excess_change"], "-0.03")

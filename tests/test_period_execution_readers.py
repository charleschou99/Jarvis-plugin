"""Synthetic portfolio records only. A valid commitment can bind unusable evidence."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from kit import answer, checks, engine, outcomes, period_execution as receipt, plan, readiness, study
from kit.store import digest, encode
from test_period_execution import CUTOFF, FIELD, PLAN, UNIT, example, explained, findings, fixture


def record(case):
    order, rows, result = case
    run = {"id": "run", "status": "ok", "parent": "order", "input": {"rows": rows}, "output": result}
    db = SimpleNamespace(get={"run": run, "order": {"output": order}}.__getitem__)
    return db, run


def recorded(case):
    _, rows, result = case
    result["input_provenance"] = {"observations": {"role": "training", "training_through": CUTOFF,
                                                 "dataset_id": "basket", "partition_id": "training-a",
                                                 "partition_sha256": digest(rows)}}
    return case


class Readers(unittest.TestCase):
    def blocked(self, case, *, fixed=True):
        order, rows, result = case
        before = encode(case)
        db, run = record(case)
        if fixed:
            items = findings(case)
            self.assertIn("costs_wrong", [item["code"] for item in checks.blockers(items)])
            self.assertFalse(explained(items))
        self.assertIs(checks.stored_costs_agree(*case), False)
        self.assertEqual(answer.charged(order, result, rows), receipt.UNVERIFIED)
        words, ready = answer.read(*case, tries=1), readiness._result(run, order)
        self.assertFalse(words["clear"])
        self.assertEqual(words["basis"], receipt.UNVERIFIED)
        self.assertEqual(ready["costs"], receipt.UNVERIFIED)
        self.assertEqual(ready["unit"], UNIT)
        self.assertIsNone(ready["observations"])
        for surface in (words, ready):
            self.assertIsNone(surface["mean"])
            self.assertIsNone(surface["interval_95"])
        self.assertIn(plan.COSTS_UNVERIFIED, words["statement"])
        self.assertIn(plan.COSTS_UNVERIFIED, ready["interval_note"])
        public = outcomes.readable(db, run)
        self.assertEqual(set(public), {"withheld"})
        self.assertTrue(outcomes.left_open(db, run).startswith(plan.COSTS_UNVERIFIED))
        self.assertNotIn("private-value", encode([words, ready, public, outcomes.left_open(db, run)]))
        self.assertEqual(before, encode(case))

    def modeled(self, case):
        order, rows, result = case
        before = encode(case)
        db, run = record(case)
        self.assertEqual(len(explained(findings(case))), 1)
        self.assertIs(checks.stored_costs_agree(*case), True)
        words, ready = answer.read(*case, tries=1), readiness._result(run, order)
        self.assertFalse(words["clear"])
        self.assertEqual(words["basis"], receipt.MODELED)
        self.assertEqual(ready["costs"], receipt.MODELED)
        self.assertIn(receipt.TRAINING_ONLY, words["statement"])
        self.assertEqual(ready["interval_note"], receipt.TRAINING_ONLY)
        self.assertEqual(words["mean"], checks._show(float(result["mean_excess_change"])))
        self.assertEqual(words["mean"], ready["mean"])
        self.assertEqual(words["interval_95"], ready["interval_95"])
        public = outcomes.readable(db, run)
        self.assertIn(receipt.NOTICE, public["limitations"])
        self.assertIn(receipt.NOTICE, outcomes.left_open(db, run))
        self.assertEqual(public["metrics"], result["metrics"])
        self.assertEqual(public["by_instrument"], result["by_instrument"])
        self.assertEqual(before, encode(case))

    def test_committed_bad_components_are_withheld_across_all_readers(self):
        for bad in ("private-value", "cell_missing", "duplicate", "nonfinite", "amount", "source", "reused",
                    "negative", "unit", "holding", "double", "item", "claim"):
            with self.subTest(bad=bad):
                rows = example()
                cell = json.loads(rows[1][FIELD])
                part = cell["components"][0]
                if bad == "amount":
                    part["amount"] += "00000000000000000001"
                elif bad == "source":
                    part["source"] = "private-value"
                elif bad == "reused":
                    part["source"] = json.loads(rows[0][FIELD])["components"][0]["source"]
                elif bad == "negative":
                    part["amount"] = "-0.0002"
                elif bad == "unit":
                    cell["unit"] = "percent"
                elif bad == "holding":
                    for item in cell["components"]:
                        item["kind"] = "holding"
                elif bad == "double":
                    rows[1]["trade_cost"] = "0.0003"
                elif bad == "item":
                    cell["components"].append(None)
                rows[1][FIELD] = encode(cell)
                if bad == "duplicate":
                    rows[1][FIELD] = '{"entry":"duplicate",' + rows[1][FIELD][1:]
                if bad == "nonfinite":
                    rows[1][FIELD] = rows[1][FIELD].replace('"0.0002"', "NaN")
                if bad in ("private-value", "cell_missing"):
                    rows[1][FIELD] = bad if bad == "private-value" else "{}"
                # Bind the actual bad rows before the recipe runs.
                terms = {**PLAN, "claim": "confirm"} if bad == "claim" else PLAN
                case = recorded(fixture(rows, typed=False, plan=terms))
                self.assertEqual(case[0]["analysis_method"]["checks"][-1], receipt.PREFIX + digest(sorted(rows, key=encode)))
                self.blocked(case)

    def test_metric_units_labels_and_every_displayed_statistic_follow_the_book(self):
        base = recorded(fixture(example(), typed=False))
        self.modeled(base)
        for path in [
            ("unit",), ("benchmark_mean",), ("gross_mean",), ("cost_mean",), ("mean_excess_change",),
            ("interval_95", 1), ("newey_west", "degrees_of_freedom"), ("newey_west", "lag"), ("standard_deviation",),
            ("t_statistic",), ("t_statistic_careful",), ("maximum_drawdown",), ("sharpe_ratio",), ("n",),
            ("by_year", 0, "mean"), ("by_year", 0, "total"), ("cohorts", "2018", "mean_excess_change"),
            ("positions", 0, "entry"), ("return_series", 1, 1), ("by_event", "2018-02-01"),
            *(("metrics", i, key) for i in range(len(base[2]["metrics"])) for key in ("key", "unit", "value", "label")),
            *(("by_instrument", "Basket A", key) for key in ("cost", "gross", "net", "periods_long", "periods_short")),
        ]:
            with self.subTest(path=path):
                case = deepcopy(base)
                target = case[2]
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = "private-value"
                self.blocked(case)
        for field in ("metrics", "interval_95", "cost_mean", "by_instrument", "mean_excess_change", "limitations"):
            with self.subTest(missing=field):
                case = deepcopy(base)
                del case[2][field]
                self.blocked(case)
        case = deepcopy(base)
        case[2]["metrics"].append({**case[2]["metrics"][2], "label": "Actual fills"})
        self.blocked(case)
        case = deepcopy(base)
        case[2]["by_instrument"]["Basket A"]["periods_short"] = False
        self.blocked(case)

    def test_instrument_allocations_before_benchmark_and_balancing_offset_errors(self):
        rows = example()
        for row in list(rows):
            row["reference"] = "0.001"
            cell = json.loads(row[FIELD])
            cell["instrument"] = "Basket B"
            for part in cell["components"]:
                part["source"] = part["source"].replace("#p", "#q")
            rows.append({**row, "instrument": "Basket B", "score": "-1", FIELD: encode(cell)})
        order, _, _ = fixture(rows, typed=False)
        method = order["analysis_method"]
        method["benchmark"] = {"kind": "column", "column": "reference"}
        method["required_inputs"].append("reference")
        order["approved"].update(analysis_method=deepcopy(method), benchmark=method["benchmark"])
        order["brief_sha256"] = digest(order["approved"])
        case = recorded((order, rows, study.analyze(order, rows)))
        self.modeled(case)
        result = case[2]
        self.assertEqual((result["mean_excess_change"], result["benchmark_mean"]), ("-0.13", "0.1"))
        a, b = result["by_instrument"].values()
        self.assertEqual((a["net"], b["net"]), ("0.105", "-0.195"))
        # Preserve each net = gross - cost, and preserve the combined totals.
        a.update(gross="0.16", net="0.115")
        b.update(gross="-0.16", net="-0.205")
        self.blocked(case)

    def test_receipt_schedules_trace_and_training_evidence_are_independent(self):
        rates = [{"amount": amount, "basis": kind, "unit": "bps", "group": "all", "source": "Synthetic"}
                 for amount, kind in (("0", "one_side"), ("3", "per_period"))]
        base = recorded(fixture(example(), trade="trade_cost", plan={**PLAN, "costs": rates}))
        self.modeled(base)
        rates[1]["amount"] = "4"
        self.blocked(recorded(fixture(example(), trade="trade_cost", plan={**PLAN, "costs": rates})))
        for bad in ("trace", "changed", "expired", "role", "cutoff", "partition_digest", "provenance", "later"):
            with self.subTest(bad=bad):
                order, rows, result = case = deepcopy(base)
                obs = result["input_provenance"]["observations"]
                if bad == "trace":
                    result["specification"]["trace"]["rows"][1]["cost"] = "0.05"
                elif bad == "changed":
                    rows[-1]["extra"] = "private-value"
                elif bad == "expired":
                    order["analysis_method"]["checks"].pop()
                elif bad == "role":
                    obs["role"] = "holdout"
                elif bad == "cutoff":
                    obs["training_through"] = "2019-01-01"
                elif bad == "partition_digest":
                    obs["partition_sha256"] = "3" * 64
                elif bad == "provenance":
                    result["input_provenance"] = {}
                else:
                    result["training_run_id"] = "previous"
                self.blocked(case)

    def test_no_fallback_from_damaged_or_missing_rows_and_partition(self):
        case = recorded(fixture(example()))
        order, rows, result = case
        self.assertEqual(answer.charged(order, result), receipt.UNVERIFIED)
        for missing in (None, []):
            self.blocked((order, missing, result), fixed=False)
        self.blocked(fixture(example(), typed=False), fixed=False)
        for damaged in (3, "not a record", {"rows": 42}):
            with self.subTest(damaged=damaged):
                db, run = record(case)
                run["input"] = damaged
                self.assertIn("withheld", outcomes.readable(db, run))
                self.assertTrue(outcomes.left_open(db, run).startswith(plan.COSTS_UNVERIFIED))
                self.assertIsNone(readiness._result(run, order)["mean"])
        for given in ({"arguments": {"partition": "confirmation"}}, {"training_run_id": "previous"},
                      {"input_provenance": {"observations": {"role": "training", "training_through": "2018-07-01"}}}):
            with self.subTest(given=given):
                db, run = record(case)
                run["input"].update(given)
                self.assertIn("withheld", outcomes.readable(db, run))
                self.assertTrue(outcomes.left_open(db, run).startswith(plan.COSTS_UNVERIFIED))
                self.assertIsNone(readiness._result(run, order)["mean"])

    def test_aliases_and_partial_declarations_on_a_late_row_or_in_the_order(self):
        case = recorded(fixture(example()))
        order = case[0]
        order["checks"] = ["Another check.", *order["analysis_method"]["checks"]]
        self.modeled(case)
        order["checks"].append(FIELD + ":sha256=" + "0"*64)
        self.blocked(case)
        for key in (FIELD, " PERIOD execution-V1 ", "ＰＥＲＩＯＤ_EXECUTION_V1"):
            rows = example()
            cells = [row.pop(FIELD) for row in rows]
            rows[-1][key] = cells[-1]
            case = recorded(fixture(rows, declared=False))
            self.blocked(case)
            db, run = record(case)
            light = {**run, "input": {"rows": None}}
            self.assertIn("withheld", outcomes.readable(db, light))
            self.assertTrue(outcomes.left_open(db, light).startswith(plan.COSTS_UNVERIFIED))
            del rows[-1][key]
            base = recorded(fixture(rows, declared=False))
            for indication in ({"required_inputs": [key]}, {"checks": [key + ":sha256="]}, {"required_inputs": key}):
                for path in ((), ("analysis_method",), ("approved", "analysis_method")):
                    with self.subTest(key=key, sign=indication, path=path):
                        case = deepcopy(base)
                        location = case[0]
                        for part in path:
                            location = location[part]
                        location.update(indication)
                        self.assertTrue(receipt.requested(case[0]))
                        self.blocked(case)

    def test_healthy_short_and_constant_samples_keep_training_notice_without_a_range(self):
        rows = example()
        self.modeled(fixture(rows[:1]))
        for row in rows:
            row["period_return"] = "0.01"
        case = recorded(fixture(rows))
        self.modeled(case)
        db, run = record(case)
        light = {**run, "input": {"rows": None}}
        self.assertEqual(outcomes.readable(db, light), outcomes.readable(db, run))
        self.assertIn(receipt.NOTICE, outcomes.left_open(db, light))
        self.assertIsNone(readiness._result(run, case[0])["interval_95"])
        rows[1]["period_return"] = "0.010000000000000000001"
        narrow = recorded(fixture(rows))
        self.assertIsNotNone(narrow[2]["interval_95"])
        self.modeled(narrow)

    def test_unrelated_portfolios_keep_their_existing_answers_and_warnings(self):
        for charge, missing in (("0", True), ("0.0001", False)):
            rows = example()
            for i, row in enumerate(rows):
                del row[FIELD]
                row.update(period_return=str(0.05 + i * 0.001), trade_cost=charge)
            order, _, result = case = fixture(rows, declared=False, trade="trade_cost")
            db, run = record(case)
            with patch.object(receipt, "reconcile", side_effect=AssertionError("No receipt requested")):
                self.assertIsNone(receipt.reader_status(*case))
                self.assertIsNone(checks.stored_costs_agree(*case))
                self.assertIs(outcomes.readable(db, run), result)
                self.assertIsNone(outcomes.left_open(db, run))
                self.assertTrue(answer.read(*case, tries=1)["clear"])
                self.assertEqual(readiness._result(run, order)["costs"], "after costs")
                self.assertEqual(missing, "costs_missing" in [item["code"] for item in findings(case)])


class Publication(unittest.TestCase):
    @staticmethod
    def execute(case, *, partition="training", role="training", provenance=True):
        # Test the boundary between the returned arithmetic and its journal links.
        # There is no journal, source read, approval call, study launch or write.
        order, rows, result = case
        args = SimpleNamespace(action="study", partition=partition, parent="order", dataset_id="synthetic")
        payload = {"rows": rows}
        if provenance:
            payload["input_provenance"] = {"observations": {"role": role, "training_through": CUTOFF,
                                                           "partition_sha256": digest(rows)}}
        rule = {"kind": "chronological", "date_column": "exit_date", "training_through": CUTOFF}
        with (patch.object(engine, "verified_order", return_value=order), patch.object(engine, "decide_scope"),
              patch.object(engine.datasets, "split_record", return_value={"rule": rule}),
              patch.object(engine.study, "analyze", return_value=result)):
            return engine.execute(args, None, None, None, payload)

    def refused(self, case, **options):
        before = encode(case)
        with self.assertRaises(ValueError) as caught:
            self.execute(case, **options)
        self.assertEqual(caught.exception.code, "costs_unreconciled")
        self.assertNotIn("private-value", str(caught.exception))
        self.assertEqual(encode(case), before)

    def test_only_a_reconciled_estimate_on_the_actual_training_partition_can_be_returned(self):
        for typed in (True, False):
            case = fixture(example(), typed=typed)
            before = encode(case)
            shown = self.execute(case)
            self.assertEqual(shown["input_provenance"]["observations"]["role"], "training")
            self.assertEqual(shown["mean_excess_change"], "0.07")
            self.assertEqual(encode(case), before)
            self.refused(case, provenance=False)
            for role in ("holdout", "confirmation"):
                self.refused(case, role=role)
                self.refused(case, partition=role)
            self.refused((case[0], case[1], {**case[2], "input_provenance": {"observations": {"role": "holdout"}}}))

    def test_missing_declarations_committed_invalid_cells_and_altered_results_stop_publication(self):
        self.refused(fixture(example(), declared=False))
        rows = example()
        rows[0][FIELD] = "private-value"
        self.refused(fixture(rows))
        order, rows, result = case = fixture(example())
        result["metrics"][2]["unit"] = "USD"
        self.refused(case)
        case = fixture(example())
        case[1][1].pop(FIELD)
        self.refused(case)

    def test_ordinary_results_keep_the_previous_contract(self):
        rows = example()
        for row in rows:
            del row[FIELD]
        case = fixture(rows, declared=False)
        with patch.object(receipt, "reconcile", side_effect=AssertionError("Not a receipt")):
            checks.require_reconciled(*case)
            self.assertEqual(self.execute(case, provenance=False), case[2])
            self.assertEqual(self.execute(case, role="holdout", partition="holdout")["cost_mean"], "0.03")

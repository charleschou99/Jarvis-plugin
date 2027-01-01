"""All numbers on a training screen must describe the same checked result."""
from contextlib import ExitStack
from datetime import date, timedelta
import json
from unittest import TestCase
from unittest.mock import patch

from kit import checks, objections, period_execution as receipt, readiness, study
from kit.store import digest, encode
from test_period_execution import CONTEXT, CUTOFF, FIELD, PLAN, example, fixture


def sample(mode="outlier", fault=None):
    """A constant book, one net gain of 21 points, and spaces between periods."""
    rows = []
    for i in range(15):
        start = date(2018, 1, 1) + timedelta(days=7 * i)
        end = start + timedelta(days=6)
        gross = {"flat": "0.0003", "loss": "-0.0097", "gain": "0.0123",
                 "outlier": "0.2103" if i == 4 else "0.0003"}[mode]
        row = example()[0]
        cell = json.loads(row.pop(FIELD))
        cell.update(entry=str(start), exit=str(end))
        for part in cell["components"]:
            part["source"] = digest([i, part["name"]]) + "#item"
        row.update(entry_date=str(start), available_at=str(start), decision_date=str(start),
                   exit_date=str(end), period_return=gross)
        if fault != "ordinary":
            row[FIELD] = encode(cell)
        if fault in ("double", "ordinary"):
            row["trade_cost"] = "0.0001"
        rows.append(row)
    if fault == "malformed":
        rows[0][FIELD] = "private-value"
    plan = {**PLAN, "claim": "confirm"} if fault == "claim" else PLAN
    order, _, _ = fixture(rows, declared=fault not in ("row_only", "ordinary"), trade="trade_cost", plan=plan)
    order["approved"]["validation_criteria"] = {"min_sample_size": 20, "mean_excess_above": "0"}
    order["approved"]["specification"]["acceptance"] = {"kind": "mean_above", "value": "0", "min_sample_size": 20}
    order["brief_sha256"] = digest(order["approved"])
    output = study.analyze(order, rows, input_provenance={"observations": {"role": "training", "training_through": CUTOFF}})
    output["input_provenance"] = {"observations": {"dataset_id": "basket", "partition_id": "synthetic",
                                                  "role": "training", "training_through": CUTOFF}}
    if fault == "events":
        output["by_event"][rows[4]["exit_date"]] = "149.85"
    if fault == "trace":
        output["specification"]["trace"]["rows"][0]["cost"] = "private-value"
    if fault == "mean":
        output["mean_excess_change"] = "private-value"
    if fault == "interval":
        output["interval_95"] = ["-2", "70001"]
    inputs = {"rows": rows}
    if fault == "inputs":
        inputs["arguments"] = {"partition": "confirmation"}
    run = dict(id="training", parent="order", status="ok", created="2018-07-31T12:01:00Z",
               input=inputs, output=output)
    return order, run


def collect(order, run, *, cutoff=CUTOFF, seen=None, history=False, verified="checked"):
    """In-memory metadata only. A receipt must stop any attempt to read a source."""
    credit = dict(brief_sha256=order["brief_sha256"], approved_at="2018-07-31T11:59:00Z", reviewer="fixture")
    prior = [dict(at="2018-07-20", what="Ran four variants", rows_through="2018-07-09",
                  result_seen=True, design=order["brief_sha256"], variants_tried=4, kept_best=False)] if history else []
    disclosure = dict(log=prior, texts=[], cost_basis=CONTEXT["cost_basis"], nothing_to_add=not history, person="fixture")
    split = dict(rule={"training_through": cutoff}, partitions={"holdout": {"row_count": 11}})
    replies = {"_approved": credit, "datasets.split_record": split, "attempts.unjudged": ([], True),
               "attempts.known": dict(counted=True, tries=1, attempts=1, on_record=1, statement="Synthetic."),
               "_earlier_work": readiness._merged(run["id"], [(run["id"], run["created"], disclosure)]),
               "blind.status": None, "objections.status": None, "_looks_elsewhere": [],
               "engine.evidence": (None, "checked"), "_about_present_design": [], "_about_register": []}
    with ExitStack() as stack:
        for name, response in replies.items():
            stack.enter_context(patch("kit.readiness." + name, return_value=response))
        data = stack.enter_context(patch.object(readiness, "_about_data", return_value=[]))
        found = readiness._collect(None, None, run, order, verified, {"basket": {"sha256": "a" * 64}},
                                   {} if seen is None else seen)
        if receipt.requested(order, run["input"]["rows"]):
            data.assert_not_called()
    found["stage"] = "blocked" if found["blockers"] else "ready"
    found["next_action"] = readiness._next(found)
    found["screen"] = readiness.markdown(found)
    return found


def findings(view):
    return [*view["blockers"], *view["warnings"], *view["notes"]]


class Secondary(TestCase):
    def test_publication_compares_provenance_types_before_accepting_input_metadata(self):
        for n, changed in ((1, True), (3, 3.0)):
            order, rows, output = fixture(example()[:n])
            provenance = {"observations": {"role": "training", "training_through": CUTOFF, "row_count": n}}
            checks.require_reconciled(order, rows, output, provenance=provenance)
            output["input_provenance"] = {"observations": {**provenance["observations"], "row_count": changed}}
            self.assertEqual(output["input_provenance"], provenance)
            with self.assertRaises(ValueError) as caught:
                checks.require_reconciled(order, rows, output, provenance=provenance)
            self.assertEqual(caught.exception.code, "costs_unreconciled")

    def assertWithheld(self, view):
        self.assertEqual(view["stage"], "blocked")
        self.assertEqual(view["highest_grade"]["holdout"], "exploratory")
        self.assertTrue({"training_estimate_only", "costs_wrong"} <= {x["code"] for x in view["blockers"]})
        self.assertIn("timing_not_shown", {x["code"] for x in findings(view)})
        self.assertEqual(view["result"]["costs"], receipt.UNVERIFIED)
        for key in ("mean", "interval_95", "observations"):
            self.assertIsNone(view["result"][key])
        self.assertIsNone(view["between_periods"])
        self.assertIsNone(view["power"])
        self.assertIn(receipt.WITHHELD, view["screen"])
        self.assertIn("Keep the holdout closed", view["next_action"])
        self.assertNotIn("before you open the holdout", view["screen"])
        self.assertFalse({"one_bet", "training_against_claim", "edge_dies_at_double_cost",
                          "too_little_data", "tolerance_too_wide"} & {x["code"] for x in findings(view)})
        for key in ("mean", "mean_if_held", "mean_without", "net_mean", "required_mean", "chance"):
            self.assertFalse(any(key in item["evidence"] for item in findings(view)))
        for fragment in ("None observations", "nothing says how far", "mean falls from", "mean after costs of",
                         "95% range", "149.85", "private-value", "70001", "9.99"):
            self.assertNotIn(fragment, encode(view))

    def test_rejected_results_never_supply_concentration_power_or_alternate_estimates(self):
        for fault in ("malformed", "double", "row_only", "events", "trace", "interval", "mean", "claim", "inputs"):
            with self.subTest(fault=fault):
                order, run = sample("loss" if fault in ("claim", "inputs") else "outlier", fault)
                before = encode([order, run])
                with (patch.object(checks.power, "assess", side_effect=AssertionError("power requested")),
                      patch.object(checks, "cost_stress", side_effect=AssertionError("unverified stress"))):
                    self.assertWithheld(collect(order, run))
                self.assertEqual(before, encode([order, run]))
                case = order, run["input"]["rows"], run["output"]
                self.assertIsNone(checks.if_held(*case))
                self.assertIsNone(readiness._other_reading(run, order))
                self.assertIsNone(readiness._power(run, order, PLAN, 10, 1))
                self.assertFalse(list(readiness._about_direction(run, order, "confirm")))

    def test_history_and_cost_warnings_survive_rejection(self):
        view = collect(*sample(fault="malformed"), history=True)
        self.assertWithheld(view)
        self.assertTrue({"earlier_look", "unreported_attempts"} <= {x["code"] for x in view["blockers"]})
        self.assertIn("costs_missing", {x["code"] for x in view["warnings"]})

    def test_standalone_fixed_checks_reject_a_conflicting_partition_or_schedule(self):
        order, run = sample()
        case = order, run["input"]["rows"], run["output"]
        context = {**CONTEXT, "plan": order["approved"]["evidence_plan"]}
        self.assertTrue(list(checks._one_bet(*case, context)))
        for change in ({"partition": {"role": "holdout", "training_through": CUTOFF}},
                       {"plan": {**context["plan"], "costs": []}},
                       {"designs": {"approved": "d" * 64, "run": order["brief_sha256"]}}):
            with self.subTest(change=change):
                findings = checks.run(*case, context={**context, **change})
                self.assertIn("costs_wrong", {f["code"] for f in checks.blockers(findings)})
                self.assertFalse({"one_bet", "edge_dies_at_double_cost", "too_little_data"} & {f["code"] for f in findings})

    def test_no_reuse_of_a_healthy_warning_for_a_changed_result_or_split(self):
        order, run = sample()
        seen = {}
        self.assertTrue(collect(order, run, seen=seen)["result"]["interval_95"])
        self.assertWithheld(collect(order, run, seen=seen, cutoff="2018-06-29"))
        self.assertWithheld(collect(order, run, seen=seen, verified=None))
        run["output"]["by_event"][run["input"]["rows"][4]["exit_date"]] = "149.85"
        self.assertWithheld(collect(order, run, seen=seen))

    def test_training_scope_and_interval_are_distinct(self):
        for mode, mean in (("loss", "-1"), ("flat", "0"), ("gain", "1.2"), ("outlier", "1.4")):
            with self.subTest(mode=mode):
                view = collect(*sample(mode))
                self.assertEqual(view["result"]["mean"], mean)
                self.assertEqual(view["result"]["costs"], receipt.MODELED)
                self.assertIn(receipt.TRAINING_ONLY, view["screen"])
                self.assertIn("0 of 15 periods contribute", view["screen"])
                self.assertEqual("95% range" in view["screen"], mode == "outlier")
                self.assertIn("training", readiness._mark(view).lower())
                self.assertNotIn("nothing says how far", view["screen"])
                self.assertIsNone(view["power"])
                self.assertNotIn("too_little_data", {item["code"] for item in findings(view)})
                bets = [f for f in findings(view) if f["code"] == "one_bet"]
                self.assertNotIn("did well", encode(bets))
                self.assertIn("1.0 independent book.", bets[0]["statement"])
                self.assertEqual(bets[0]["evidence"]["independent_books"], 1)
                self.assertEqual(bets[0]["evidence"]["always_same_side"], ["Basket A"])
                self.assertEqual(len(bets), 2 if mode == "outlier" else 1)
                if mode == "outlier":
                    self.assertAlmostEqual(bets[1]["evidence"]["mean"], 1.4)
                if mode in ("loss", "flat"):
                    self.assertIn("edge_dies_at_double_cost", {f["code"] for f in findings(view)})

    def test_ordinary_estimates_keep_power_and_between_period_costs(self):
        order, run = sample(fault="ordinary")
        view = collect(order, run)
        self.assertEqual(view["result"]["costs"], "after costs")
        self.assertIn("mean after costs", view["between_periods"])
        self.assertIn("verdict", view["power"])
        self.assertIn("standard errors", readiness._mark(view))
        self.assertIn("one_bet", {item["code"] for item in findings(view)})
        self.assertNotIn("training_estimate_only", {item["code"] for item in findings(view)})

    def test_objections_keep_timing_checks_but_never_quote_an_unverified_result(self):
        for fault in ("malformed", "events", "row_only", "trace", "interval"):
            order, run = sample(fault=fault)
            args = order, run["input"]["rows"], run["output"]
            settings = {"delay_score": {"periods": 1}, "multiply_costs": {"factor": 2},
                        "drop_best_periods": {"count": 1}, "subperiods": {"count": 2},
                        "shuffle_scores": {"seed": 1, "count": 99}}
            for kind in objections.KINDS:
                with self.subTest(fault=fault, kind=kind):
                    decision = objections.run_check(*args, {"kind": kind, **settings.get(kind, {})})
                    if kind == "availability":
                        self.assertEqual(decision["outcome"], objections.REJECTED)
                        self.assertIn("same_day_without_a_time", decision["evidence"])
                    else:
                        self.assertEqual(decision["outcome"], objections.NOT_TESTABLE)
                        self.assertIn(receipt.WITHHELD, decision["statement"])
                        self.assertEqual(decision["evidence"], {})
        order, run = sample()
        good = objections.run_check(order, run["input"]["rows"], run["output"], {"kind": "recompute"})
        self.assertEqual(good["outcome"], objections.REJECTED)
        self.assertAlmostEqual(good["evidence"]["mean"], 1.4)
        self.assertIn(receipt.NOTICE, good["statement"])

    def test_objection_batch_compares_stored_partition_as_well_as_output(self):
        order, run = sample(fault="inputs")
        questions = [{"id": "costs", "claim": "Costs", "check": {"kind": "multiply_costs", "factor": 2}},
                     {"id": "timing", "claim": "Timing", "check": {"kind": "availability"}}]
        bill, timing = objections.answer_all(order, run["input"]["rows"], run["output"], questions, inputs=run["input"])
        self.assertEqual(bill["outcome"], objections.NOT_TESTABLE)
        self.assertEqual(bill["evidence"], {})
        self.assertEqual(timing["outcome"], objections.REJECTED)
        self.assertIn("same_day_without_a_time", timing["evidence"])

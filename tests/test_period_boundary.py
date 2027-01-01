"""The cost declaration describes a training estimate, even when the arithmetic looks compelling."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from kit import answer, engine, period_execution, readiness
from test_period_execution import CUTOFF, example, fixture


class TrainingOnly(TestCase):
    @staticmethod
    def strong(declared=True):
        rows = example()
        for i, row in enumerate(rows):
            if not declared:
                row.pop(period_execution.FIELD)
            row["period_return"] = str(0.05 + 0.001 * i)
        return fixture(rows, declared=declared)

    def test_statistics_do_not_certify_execution(self):
        stated = self.strong()
        other = self.strong(False)
        estimate, control = (answer.read(*case, tries=1) for case in (stated, other))
        self.assertEqual(estimate["mean"], control["mean"])
        self.assertEqual(estimate["interval_95"], control["interval_95"])
        self.assertTrue(control["clear"])
        self.assertFalse(estimate["clear"])
        self.assertIn("execution unverified", estimate["basis"])
        self.assertIn("execution unverified", answer.charged(stated[0], stated[2]))

    def test_method_is_blocked_before_any_warning_acceptance(self):
        order = self.strong()[0]
        found = list(readiness._about_method(order))
        self.assertEqual([(f["severity"], f["code"]) for f in found], [("blocker", "training_estimate_only")])
        ceiling = readiness._reach(order["approved"], None, {}, None, {}, found, {}, None)
        self.assertEqual((ceiling["holdout"], ceiling["later_data"]), ("exploratory", "exploratory"))
        self.assertIn("training", ceiling["statement"])
        self.assertFalse(list(readiness._about_method(self.strong(False)[0])))

    def test_no_input_or_confirmation_read(self):
        order = self.strong()[0]
        with patch.object(engine.datasets, "registry") as registry, patch.object(engine, "confirmation_inputs") as confirm:
            for partition in ("holdout", "confirmation"):
                with self.assertRaisesRegex(ValueError, "modeled training estimate"):
                    engine.study_inputs(SimpleNamespace(partition=partition), None, order, None)
            registry.assert_not_called()
            confirm.assert_not_called()

    def test_a_missing_method_copy_does_not_enable_later_access(self):
        order = self.strong()[0]
        del order["analysis_method"]
        with self.assertRaisesRegex(ValueError, "training"):
            engine.study_inputs(SimpleNamespace(partition="holdout"), None, order, None)

    def collected(self, mode):
        rows = example()
        if mode == "ordinary":
            for row in rows:
                row.pop(period_execution.FIELD)
        order, _, result = fixture(rows, declared=mode == "declared")
        role = dict(role="training", training_through=CUTOFF, dataset_id="s", partition_id="train")
        result["input_provenance"] = {"observations": role}
        run = dict(id="t", parent="o", created="2018-07-31T12:01:00Z", input={"rows": rows}, output=result)
        approval = dict(brief_sha256=order["brief_sha256"], approved_at="2018-07-31T11:59:00Z", reviewer="fixture")
        disclosure = dict(log=[], texts=[], cost_basis="Synthetic.", nothing_to_add=True, person="fixture")
        split = dict(rule={"training_through": CUTOFF}, partitions={"holdout": {"row_count": 11}})
        answers = {"_approved": approval, "datasets.split_record": split, "attempts.unjudged": ([], True),
                   "attempts.known": dict(counted=True, tries=1, attempts=1, on_record=1, statement="Synthetic."),
                   "_earlier_work": readiness._merged("t", [("t", run["created"], disclosure)]),
                   "blind.status": None, "objections.status": None, "_looks_elsewhere": [],
                   "engine.evidence": (None, "verified"), "_about_present_design": [], "_about_register": []}
        with ExitStack() as stack:
            for target, value in answers.items():
                stack.enter_context(patch("kit.readiness." + target, return_value=value))
            data = stack.enter_context(patch.object(readiness, "_about_data", return_value=[]))
            found = readiness._collect(None, None, run, order, "verified", {"s": {"sha256": "d"*64}}, {})
            return found, data.call_count

    def test_full_and_partial_declarations_stop_before_source_inspection(self):
        for mode in ("declared", "row only"):
            with self.subTest(mode=mode):
                found, calls = self.collected(mode)
                self.assertEqual(calls, 0)
                self.assertIn("training_estimate_only", [b["code"] for b in found["blockers"]])
                self.assertEqual(found["highest_grade"]["holdout"], "exploratory")

    def test_ordinary_training_still_checks_the_registered_source(self):
        found, calls = self.collected("ordinary")
        self.assertEqual(calls, 1)
        self.assertNotIn("training_estimate_only", [b["code"] for b in found["blockers"]])

    def test_a_row_only_receipt_cannot_use_an_older_opening(self):
        order, rows, result = fixture(example(), declared=False)
        run = dict(id="t", parent="o", input={"rows": rows}, output=result, status="ok", action="study")
        db = SimpleNamespace(get=lambda key: {"output": order})
        with (patch.object(readiness, "by_these_rules", return_value=False),
              patch.object(readiness.datasets, "freeze_training") as issue):
            with self.assertRaisesRegex(readiness.Refused, "training estimate"):
                readiness.open_holdout(None, db, run, None)
            issue.assert_not_called()
        with (patch.object(readiness, "opening", return_value=None),
              patch.object(readiness.exposure, "check_opening"),
              patch.object(readiness, "_training", return_value=(run, order))):
            with self.assertRaisesRegex(readiness.Refused, "training estimate"):
                readiness.require_opened(db, {"training_run_id": "t"})

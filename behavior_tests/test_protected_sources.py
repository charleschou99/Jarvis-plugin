"""Synthetic orders. Even a content hash is a read of the proposed file."""
from contextlib import ExitStack
from unittest.mock import patch

from kit import datasets, engine, exposure, monitoring, readiness
from test_readiness import Gate


class ProtectedSources(Gate):
    def no_rows(self):
        stack = ExitStack()
        for owner, action in ((monitoring, "_source"), (datasets, "_snapshot"),
                              (exposure, "update_lineage"), (readiness, "_later_rows")):
            stack.enter_context(patch.object(owner, action, side_effect=AssertionError(f"Too early: {action}")))
        return stack

    def refused(self, name, kind):
        before = monitoring.preflight(self.state, self.at.order, [name], kind)
        self.assertFalse(before["may_start"], before)
        self.assertEqual(before["checks"]["source_file"]["status"], "not checked")
        self.assertEqual(before["checks"]["holdout"]["status"], "failed")
        run = engine.operate(self.state, "study", parent=self.at.order, dataset_id=name, partition=kind)
        self.assertEqual(run["status"], "failed")
        return run["output"]["error"]

    def test_a_missing_opening_never_hashes_the_proposed_file(self):
        self.prepared()
        self.later()
        with self.no_rows():
            for name, kind in ((self.at.name, "holdout"), ("later", "confirmation")):
                with self.subTest(kind=kind):
                    self.assertIn("Freeze" if kind == "holdout" else "Open the holdout", self.refused(name, kind))

    def test_the_prior_opening_is_checked_before_both_source_and_legacy_lineage(self):
        self.opened()
        self.later()
        # Simulate a record created under earlier checks. Leave the journal intact.
        with self.no_rows(), patch.object(readiness, "_earlier_work", return_value=readiness._merged(self.at.training, [])):
            for name, kind in ((self.at.name, "holdout"), ("later", "confirmation")):
                with self.subTest(kind=kind):
                    self.assertIn("Nobody attached", self.refused(name, kind))

    def test_a_closed_design_distinguishes_an_exact_copy_from_unchecked_rows(self):
        self.opened()
        self.later()
        self.confirm()
        self.later(name="alias")
        self.later(self.at.later[80:], name="subset")
        self.later([{**row, "return_after": "0.011"} for row in self.at.later], name="changed")
        with self.no_rows():
            for name in ("later", "alias", "subset", "changed"):
                with self.subTest(name=name):
                    check = readiness.confirmation(self.state, self.at.order, name)
                    self.assertIsNone(check["observations"])
                    failures = {x["code"]: x for x in check["blockers"]}
                    self.assertEqual(set(failures), {"confirmation_used", "holdout_used"})
                    mode = "same_snapshot" if name in ("later", "alias") else "unassessed"
                    self.assertEqual(failures["holdout_used"]["evidence"], dict(overlap=mode, rows_checked=False))
                    self.assertIn(failures["holdout_used"]["statement"], self.refused(name, "confirmation"))

    def test_an_open_design_still_checks_the_file_and_does_not_accept_a_changed_one(self):
        self.opened()
        self.later()
        for name, kind in ((self.at.name, "holdout"), ("later", "confirmation")):
            with self.subTest(kind=kind):
                path = self.root / f"{name}.csv"
                original = path.read_bytes()
                allowed = monitoring.preflight(self.state, self.at.order, [name], kind)
                self.assertTrue(allowed["may_start"], allowed)
                self.assertEqual(allowed["checks"]["source_file"]["status"], "ok")
                try:
                    path.write_bytes(original + b"\n")
                    stopped = monitoring.preflight(self.state, self.at.order, [name], kind)
                    self.assertFalse(stopped["may_start"], stopped)
                    self.assertEqual(stopped["checks"]["source_file"]["status"], "failed")
                    run = engine.operate(self.state, "study", parent=self.at.order, dataset_id=name, partition=kind)
                    self.assertEqual(run["status"], "failed")
                    self.assertIn("not the registered one" if kind == "holdout" else "missing, changed", run["output"]["error"])
                finally:
                    path.write_bytes(original)

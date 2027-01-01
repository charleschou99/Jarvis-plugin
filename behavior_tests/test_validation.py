"""Synthetic, isolated qualification tests, including simulated operator metadata."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kit import engine, interpretations, outcomes, profiles
from kit.store import Journal, encode, read
from evidence_support import before_09, estimate, ready
from spec_support import approve_earlier, specified


class ValidationTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        data = self.state / "test.csv"
        data.write_text("date,event_id,cohort,iv_before,iv_after,control_iv_change,instrument,event_type,available_at\n"
                        "2025-01-01,a,first,2,3,0.2,AAA,addition,2025-01-01T13:30:00Z\n2025-01-02,b,second,2,3.51,0.3,BBB,addition,2025-01-02T13:30:00Z\n"
                        "2025-01-03,c,third,2,3.49,0.3,CCC,addition,2025-01-03T13:30:00Z\n")
        registry = self.state / "registry.json"
        registry.write_text(encode({"fixture": {"path": data.name, "version": "1", "source": "Operator role fixture",
                                                 "kind": "observations", "asset_class": "listed-options", "sha256": hashlib.sha256(data.read_bytes()).hexdigest()}}))
        self.enterContext(patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(registry), "JARVIS_EXPOSURE_FILE": str(Path(self.enterContext(TemporaryDirectory())) / "shared.sqlite3")}))

    def study(self, minimum=2, cost="0.30", threshold="0.5", criteria=True, synthetic=False,
              inspect_alias=False, typed=False, older=False, late_alias=False):
        def op(action, **kwargs):
            result = engine.operate(self.state, action, **kwargs)
            self.assertNotEqual(result.get("status"), "failed", result)
            return result
        request = read(engine.ROOT / "examples/index-request.json")
        request.update(round_trip_cost=cost, event_definition="Predefined matched events")
        if criteria:
            request["validation_criteria"] = {"min_sample_size": minimum, "mean_excess_above": threshold}
        if typed:
            request = specified(request, "2025-01-01")
        else:
            request["evidence_plan"] = estimate()

        def approve(draft):
            self.assertEqual(draft["output"]["brief"]["round_trip_cost"], cost)
            approved = op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
            if not inspect_alias:
                approve_earlier(self.state, approved, "2025-01-01T12:00:00+00:00")
            if older:
                before_09(self.state, approved["run_id"])
            return op("order", parent=approved["run_id"])

        def inspect(order):
            alias = self.state / "alias.csv"
            alias.write_text("session,event_id,cohort,iv_before,iv_after,control_iv_change\n"
                             "2025-01-02, b ,second,2,3.51,0.3\n2025-01-03,c,third,2,3.49,0.3\n")
            registry = self.state / "registry.json"
            entries = read(registry)
            entries["alias"] = {**entries["fixture"], "path": alias.name,
                                "sha256": hashlib.sha256(alias.read_bytes()).hexdigest()}
            registry.write_text(encode(entries))
            op("split-dataset", dataset_id="alias", date_column="session", training_through="2025-01-02")
            earlier = op("study", parent=order["run_id"], dataset_id="alias")
            earlier_id = earlier["run_id"]
            journal = Journal(self.state)
            try:
                with journal.db:
                    snapshot, = journal.db.execute(
                        "SELECT snapshot FROM outcome_index WHERE run_id=?", (earlier_id,)
                    ).fetchone()
                    legacy = {**json.loads(snapshot), "coverage": {"start": None, "end": None}}
                    journal.db.execute("UPDATE outcome_index SET snapshot=? WHERE run_id=?",
                                       (encode(legacy), earlier_id))
                finding, = outcomes.findings(self.state, run_id=earlier_id)
                self.assertEqual(finding["evidence_status"], "verified")
                self.assertEqual(finding["coverage"], {"start": "2025-01-02", "end": "2025-01-02"})
            finally:
                journal.db.close()

        draft = op("framing", request=request, operation_id="validation", topic="index-options")
        if inspect_alias:
            # The inspection already exists when the new plan states it.
            inspect(approve(draft))
            profile = draft["output"]["profile_id"]
            plan = estimate(attempts_elsewhere={
                "count": 1, "note": "One earlier training study on the same events using the session column."})
            profiles.revise_profile(self.state, profile, {"evidence_plan": plan}, 1, "count-inspection")
            draft = op("framing", profile=profile, operation_id="revised")
        order = approve(draft)
        data = "synthetic-index-events" if synthetic else "fixture"
        op("split-dataset", dataset_id=data, training_through="2026-06-04" if synthetic else "2025-01-01")
        args = dict(parent=order["run_id"], dataset_id=data)
        train = op("study", **args)
        with self.assertRaises(ValueError):
            self.declare(train)
        op("freeze-training", run=train["run_id"], **ready(self.state, train["run_id"]))
        if late_alias:
            inspect(order)
            return engine.operate(self.state, "study", partition="holdout", **args), args
        return op("study", partition="holdout", **args), args

    def declare(self, run):
        item, = outcomes.findings(self.state, run_id=run["run_id"])
        return interpretations.record(self.state, run_id=run["run_id"], evidence_sha256=item["evidence_sha256"],
                                      conclusion="validated", operation_id=run["run_id"], rationale="Criteria met",
                                      revisit="New period")

    def test_only_original_holdout_qualifies_and_requires_intact_freeze(self):
        run, args = self.study(typed=True)
        self.assertEqual(self.declare(run)["conclusion"], "validated")
        with self.assertRaisesRegex(ValueError, "exploratory"):
            self.declare(engine.operate(self.state, "study", partition="holdout", **args))
        journal = Journal(self.state)
        try:
            with journal.db:
                journal.db.execute("DELETE FROM events WHERE kind='training_frozen'")
        finally:
            journal.db.close()
        self.assertNotEqual(interpretations.recall(self.state, run_id=run["run_id"])["findings"][0]["conclusion"], "validated")

    def test_sample_too_small(self):
        with self.assertRaisesRegex(ValueError, "criteria"):
            self.declare(self.study(minimum=3)[0])

    def test_an_undeclared_alias_inspection_after_freeze_refuses_reuse(self):
        run, _ = self.study(late_alias=True)
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["output"]["code"], "unreported_attempts")
        finding, = run["output"]["findings"]
        self.assertEqual((finding["evidence"]["stated"], finding["evidence"]["shown"]), (0, {"log": 0, "register": 1}))

    def test_prior_inspection_with_an_aliased_session_column(self):
        run, _ = self.study(inspect_alias=True)
        exposure = run["output"]["exposure"]
        self.assertEqual(exposure["holdout_freshness"], "unknown")
        self.assertIn("earlier study", exposure["note"])
        with self.assertRaisesRegex(ValueError, "exploratory") as refusal:
            self.declare(run)
        self.assertEqual(refusal.exception.code, "holdout_used")

    def test_cost_tie(self):
        with self.assertRaisesRegex(ValueError, "cost"):
            self.declare(self.study(cost="1.20")[0])

    def test_no_prior_criteria(self):
        with self.assertRaisesRegex(ValueError, "Predefine"):
            self.declare(self.study(criteria=False)[0])

    def test_synthetic_holdout(self):
        with self.assertRaisesRegex(ValueError, "non-synthetic"):
            self.declare(self.study(synthetic=True, minimum=1, older=True)[0])  # The shipped file does not identify its events.

    def test_invalid_settings(self):
        for settings in ({"round_trip_cost": "-1"}, {"round_trip_cost": "inf"},
                         {"validation_criteria": {"min_sample_size": True, "mean_excess_above": "1"}}):
            with self.assertRaises(ValueError):
                profiles.settings(settings)


os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

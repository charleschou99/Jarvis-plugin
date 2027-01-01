"""Exercise the same training and approval boundaries as a local personal researcher."""
from contextlib import closing
from datetime import timedelta
import os
import sqlite3
from unittest.mock import patch

from kit import interpretations, outcomes, research_cycle as cycle
from kit.store import Journal
from readiness_support import Road, CUTOFFS, ENDS


class Operator(Road):
    def ready(self, name="planned"):
        approved = self.approved(name=name)
        self.at.order = self.op("order", parent=approved["run_id"])["run_id"]
        self.register(name, self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id=name, training_through=CUTOFFS["event"], date_column=ENDS["event"])
        return self.at.order

    def review(self, links=()):
        return cycle.preview(self.state, self.ready(), "planned", links)

    def approve(self, proposal):
        key = proposal["digest"]
        self.assertEqual(cycle.approve(self.state, proposal["experiment"], key)["status"], "approved")
        return key

    def studies(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return db.execute("SELECT id FROM runs WHERE action='study' ORDER BY created").fetchall()

    def test_restarts_replay_the_id_but_never_a_second_experiment(self):
        candidate = self.review()
        self.assertEqual(candidate["experiment"]["budget"], {"studies": 1, "holdouts": 0, "model_calls": 0, "spend": 0})
        self.assertEqual(self.studies(), [])
        with self.assertRaises(ValueError):
            cycle.dispatch(self.state, candidate["digest"])
        key = self.approve(candidate)
        result = cycle.dispatch(self.state, key)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["next_research"]["next"]["run_id"], result["run_id"])
        self.assertEqual(cycle.status(self.state, key)["status"], "completed")
        replay = cycle.dispatch(self.state, key)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["run_id"], result["run_id"])
        self.assertEqual(self.studies(), [(result["run_id"],)])
        with self.assertRaises(ValueError):
            cycle.preview(self.state, self.at.order, "planned")
        self.assertEqual(self.check(result["run_id"])["ready"], False)

    def test_expiry_clock_reversal_and_revocation(self):
        review = self.review()
        key = self.approve(review)
        now = cycle._time()
        with patch.object(cycle, "_time", return_value=now + timedelta(hours=48)):
            self.assertEqual(cycle.status(self.state, key)["status"], "expired")
            with self.assertRaises(ValueError):
                cycle.dispatch(self.state, key)
        with patch.object(cycle, "_time", return_value=now - timedelta(minutes=1)):
            with self.assertRaises(ValueError):
                cycle.dispatch(self.state, key)
        self.assertEqual(cycle.revoke(self.state, key)["status"], "revoked")
        self.assertEqual(cycle.approve(self.state, review["experiment"], key)["status"], "revoked")
        with self.assertRaises(ValueError):
            cycle.dispatch(self.state, key)
        self.assertEqual(self.studies(), [])

    def test_exact_scope_and_interrupted_claim(self):
        review = self.review()
        key = review["digest"]
        for change in ({"partition": "holdout"}, {"rows_sha256": "0"*64}, {"order_id": "1"*32}):
            with self.assertRaises(ValueError):
                cycle.approve(self.state, {**review["experiment"], **change}, key)
        self.approve(review)
        with patch.dict(os.environ, {"JARVIS_WORKSPACE": "different"}):
            with self.assertRaises(ValueError):
                cycle.dispatch(self.state, key)
        with patch.object(cycle.engine, "operate", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                cycle.dispatch(self.state, key)
        self.assertEqual(cycle.dispatch(self.state, key)["status"], "claimed")
        self.assertEqual(self.studies(), [])

    def test_an_interrupted_response_recovers_only_a_verified_training_commit(self):
        key = self.approve(self.review())
        perform = cycle.engine.operate
        def lost_reply(*args, **kwargs):
            self.assertEqual(perform(*args, **kwargs)["status"], "ok")
            raise KeyboardInterrupt
        with patch.object(cycle.engine, "operate", side_effect=lost_reply), self.assertRaises(KeyboardInterrupt):
            cycle.dispatch(self.state, key)
        (rid,), = self.studies()
        for result in (cycle.status(self.state, key), cycle.dispatch(self.state, key)):
            self.assertEqual((result["status"], result["run_id"]), ("completed", rid))
            self.assertTrue(result["recovered_from_journal"])
        self.assertEqual(self.studies(), [(rid,)])
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as c, c:
            c.execute("UPDATE runs SET output=json_set(output,'$.mean_excess_change','9') WHERE id=?", (rid,))
        self.assertEqual(cycle.dispatch(self.state, key)["status"], "claimed")
        self.assertEqual(self.studies(), [(rid,)])

    def positive(self):
        rid = self.opened("portfolio", name="source")
        self.conclude(rid, "promising")
        finding, = outcomes.findings(self.state, run_id=rid)
        return {"run_id": rid, "evidence_sha256": finding["evidence_sha256"]}

    def test_a_corrected_premise_invalidates_approval_before_use(self):
        link = self.positive()
        self.assertEqual(cycle.plan(self.state)["next"]["action"], "challenge")
        key = self.approve(self.review([link]))
        self.conclude(link["run_id"], "unsupported")
        with self.assertRaises(ValueError):
            cycle.dispatch(self.state, key)
        self.assertEqual(len(self.studies()), 2)
        retired, = [r for r in cycle.plan(self.state)["decisions"] if r["run_id"] == link["run_id"]]
        self.assertEqual(retired["action"], "retire")

    def test_the_study_keeps_its_basis_and_stops_after_a_correction(self):
        link = self.positive()
        key = self.approve(self.review([link]))
        outcome = cycle.dispatch(self.state, key)
        self.assertEqual(outcome["status"], "completed")
        rid = outcome["run_id"]
        db = Journal.reader(self.state)
        try:
            self.assertEqual(db.get(rid)["input"]["prerequisites"], [link])
        finally:
            db.db.close()
        self.conclude(link["run_id"], "unsupported")
        current, = interpretations.recall(self.state, run_id=rid)["findings"]
        self.assertEqual(current["support"]["status"], "suspended")
        self.assertEqual(cycle.plan(self.state)["next"]["action"], "revise")
        self.assertIn("premise_changed", self.codes(self.check(rid)))
        from kit import attempts
        family = attempts.assess(self.state, run_id=rid)
        self.assertEqual(family["assessment"]["decision"], "HOLD")
        self.assertIn("suspended support", family["statement"])
        self.assertIn(current["support"]["reason"], family["statement"])

    def test_governed_state_cannot_be_dispatched(self):
        self.ready()
        with patch.object(cycle.gate, "governed", return_value=True):
            with self.assertRaises(ValueError):
                cycle.preview(self.state, self.at.order, "planned")
        self.assertEqual(self.studies(), [])

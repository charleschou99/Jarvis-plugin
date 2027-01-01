"""Current support must follow the evidence, including on a repeated request."""
from contextlib import closing
import json
import os
import sqlite3
from unittest.mock import patch

from evidence_support import ready
from holdout_fixtures import CUTOFF, JournalCase, dump, known
from kit import exposure, gate, history, interpretations, outcomes, validation
from kit.store import Journal


class HistoryGate(JournalCase):
    def setUp(self):
        super().setUp()
        os.environ.pop("JARVIS_HISTORY_ANCHOR", None)
        self.real("panel", known("PANEL"))
        self.active, self.witness = self.share_register(), self.root / "witness.db"
        self.marker = self.root / "witness.db.latest"
        self.desk.state.mkdir()
        history.create(self.active, self.witness)
        history.join(self.active, self.witness, self.desk.state)
        os.environ[history.ENV] = str(self.witness)

    def check_readers(self, run, status):
        grade = self.desk.do("show", run=run["run_id"])["grade"]
        finding, = interpretations.recall(self.desk.state, run_id=run["run_id"])["findings"]
        supported = status == "verified"
        self.assertEqual(grade["grade"] == "confirmed", supported)
        self.assertEqual(finding["conclusion"] == "validated", supported)
        if not supported:
            self.assertFalse(grade.get("answer", {}).get("clear"))
        saved = next(item for item in finding["interpretation_history"] if item["conclusion"] == "validated")
        self.assertEqual(saved["history_check"]["scope"], "selected_register")
        self.assertNotIn("status", saved["history_check"])
        for item in (grade, finding):
            check = item["history_check"]
            self.assertEqual(check["status"], status)
            self.assertTrue(check["statement"].strip())
            if supported:
                self.assertEqual(check["scope"], "selected_register")

    def request(self, run):
        found, = outcomes.findings(self.desk.state, run_id=run["run_id"])
        return dict(operation_id="save", run_id=run["run_id"], evidence_sha256=found["evidence_sha256"],
                    conclusion="validated", rationale="Criteria met.", revisit="New data.")

    def check_retry(self, request):
        try:
            retry = interpretations.record(self.desk.state, **request)
        except ValueError as error:
            self.assertTrue(getattr(error, "code", None))
        else:
            self.assertNotEqual(retry["conclusion"], "validated")
            self.assertNotEqual(retry.get("grade", {}).get("grade"), "confirmed")
            self.assertEqual(retry["history_check"]["status"], "uncertain")

    def test_retained_reservation_detects_rollback_but_permits_new_work(self):
        peer = self.root / "peer"
        peer.mkdir()
        history.join(self.active, self.witness, peer)
        order = self.desk.order(typed=CUTOFF)
        self.desk.split("panel")
        training = self.desk.study(order, "panel")["run_id"]
        approved = ready(self.desk.state, training)
        files = [self.active, self.witness, self.marker, peer / history.MEMBER_FILE,
                 self.desk.state / history.MEMBER_FILE, peer / "journal.sqlite3"]
        previous = [path.read_bytes() for path in files]
        db = Journal(peer)
        with closing(db.db):
            exposure.check(db, "other", "training", {"observations": (known("OTHER")[:2], "date")}, look="other")
        current = [path.read_bytes() for path in files]
        audit = history.audit(self.active, self.witness, [peer, self.desk.state])
        os.environ["JARVIS_HISTORY_ANCHOR"] = audit["history_anchor"]
        for path, data in zip(files, previous):
            path.write_bytes(data)
        before = dump(self.desk.state)
        self.desk.refused("freeze-training", run=training, **approved)
        self.opening_refused(before)
        for path, data in zip(files, current):
            path.write_bytes(data)
        self.desk.do("freeze-training", run=training, **ready(self.desk.state, training))
        del os.environ["JARVIS_HISTORY_ANCHOR"]
        self.desk.refused("study", parent=order, dataset_id="panel", partition="holdout")
        os.environ["JARVIS_HISTORY_ANCHOR"] = audit["history_anchor"]
        run = self.desk.study(order, "panel", "holdout")
        request = self.request(run)
        self.assertEqual(interpretations.record(self.desk.state, **request)["conclusion"], "validated")
        self.check_readers(run, "verified")
        del os.environ["JARVIS_HISTORY_ANCHOR"]
        self.check_readers(run, "uncertain")
        self.check_retry(request)
        os.environ["JARVIS_HISTORY_ANCHOR"] = audit["history_anchor"]
        self.check_readers(run, "verified")

    def test_stale_marker_prevents_save_and_suspends_an_existing_validation(self):
        earlier = self.marker.read_bytes()
        run = self.desk.holdout("panel")
        current = self.marker.read_bytes()
        self.assertNotEqual(current, earlier)
        request = self.request(run)
        with patch.dict(os.environ, JARVIS_HISTORY_ANCHOR=""), self.assertRaises(ValueError):
            interpretations.record(self.desk.state, **request)
        self.marker.write_bytes(earlier)
        with self.assertRaises(ValueError):
            interpretations.record(self.desk.state, **request)
        self.marker.write_bytes(current)
        self.assertEqual(interpretations.record(self.desk.state, **request)["conclusion"], "validated")
        saved = self.desk.state / "interpretations.sqlite3"
        before = saved.read_bytes()
        self.marker.write_bytes(earlier)
        self.check_readers(run, "uncertain")
        self.check_retry(request)
        self.marker.write_bytes(current)
        self.check_readers(run, "verified")
        self.assertEqual(saved.read_bytes(), before)

    def test_reference_first_supplied_at_validation_cannot_be_dropped_on_retry(self):
        run = self.desk.holdout("panel")
        request = self.request(run)
        anchor = history.audit(self.active, self.witness, [self.desk.state])["history_anchor"]
        os.environ["JARVIS_HISTORY_ANCHOR"] = anchor
        with gate.host_settings():
            os.environ[history.ANCHOR] = "value-from-a-settings-file"
        self.assertEqual(os.environ[history.ANCHOR], anchor)
        self.assertEqual(interpretations.record(self.desk.state, **request)["conclusion"], "validated")
        saved = self.desk.state / "interpretations.sqlite3"
        before = saved.read_bytes()
        del os.environ["JARVIS_HISTORY_ANCHOR"]
        self.check_readers(run, "uncertain")
        self.check_retry(request)
        new_request = dict(request, operation_id="another")
        with self.assertRaises(ValueError) as missing:
            validation.grade(self.desk.state, run["run_id"])
        self.assertEqual(missing.exception.code, "anchor_missing")
        with self.assertRaises(ValueError):
            interpretations.record(self.desk.state, **new_request)
        self.assertEqual(saved.read_bytes(), before)
        os.environ["JARVIS_HISTORY_ANCHOR"] = anchor
        self.check_readers(run, "verified")
        del os.environ["JARVIS_HISTORY_ANCHOR"]
        neutral = dict(request, operation_id="withdraw", conclusion="inconclusive")
        self.assertEqual(interpretations.record(self.desk.state, **neutral)["conclusion"], "inconclusive")
        self.check_readers(run, "uncertain")
        self.check_retry(request)
        with self.assertRaises(ValueError):
            interpretations.record(self.desk.state, **new_request)
        os.environ["JARVIS_HISTORY_ANCHOR"] = anchor
        self.assertEqual(interpretations.record(self.desk.state, **new_request)["conclusion"], "validated")
        self.check_readers(run, "verified")

    def test_importing_a_prior_partial_overlap_invalidates_the_current_grade(self):
        other = self.root / "other.db"
        db = Journal(self.root / "other")
        rows = [known("PANEL")[-1], known("DIFFERENT")[-2]]
        with closing(db.db), patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(other), JARVIS_EXPOSURE_AUTHORITY=""):
            exposure.check(db, "earlier", "training", {"observations": (rows, "date")}, look="earlier")
        run = self.desk.holdout("panel")
        self.assertEqual(self.desk.validate(run), "validated")
        history.merge(self.active, self.witness, other)
        self.check_readers(run, "invalid")

    def test_a_damaged_saved_scope_does_not_remove_the_reference_requirement(self):
        run = self.desk.holdout("panel")
        request = self.request(run)
        anchor = history.anchor(self.active, self.witness)["history_anchor"]
        with patch.dict(os.environ, JARVIS_HISTORY_ANCHOR=anchor):
            self.assertEqual(interpretations.record(self.desk.state, **request)["conclusion"], "validated")
        path = self.desk.state / "interpretations.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            original, = db.execute("SELECT payload FROM interpretations").fetchone()
            entry = json.loads(original)
            for field, value in (("history_check", None), ("history_check", {}),
                                 ("history_check", {"scope": "selected_register", "anchor_required": 0}),
                                 ("history_check", {"scope": "selected_register", "anchor_required": False}),
                                 ("history_check", "remove"), ("saved_scope_sha256", "remove")):
                with self.subTest(field=field, value=value):
                    damaged = dict(entry)
                    if value == "remove":
                        del damaged[field]
                    else:
                        damaged[field] = value
                    with db:
                        db.execute("UPDATE interpretations SET payload=?", (json.dumps(damaged),))
                    grade = self.desk.do("show", run=run["run_id"])["grade"]
                    self.assertEqual(grade["grade"], "exploratory")
                    self.assertFalse(grade.get("answer", {}).get("clear"))
                    finding, = interpretations.recall(self.desk.state, run_id=run["run_id"])["findings"]
                    self.assertNotEqual(finding["conclusion"], "validated")
                    self.check_retry(request)
            with db:
                db.execute("UPDATE interpretations SET payload=?", (original,))
        with patch.dict(os.environ, JARVIS_HISTORY_ANCHOR=anchor):
            self.check_readers(run, "verified")

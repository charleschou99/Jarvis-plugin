"""Isolated synthetic fixtures for the read-only daily agenda projection."""
import ast
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daily import agenda
from kit import approval, profiles
from kit.store import Journal, digest, encode, read
from review_queue import ReviewQueue


REQUIRED = {"profile_id", "revision", "profile_sha256", "topic", "question", "hypothesis", "status", "next_step", "evidence"}
EVIDENCE = {
    "runs", "reviews", "issues", "human_reviews", "revisions", "current_review_id", "approval_run_id",
    "order_run_ids", "study_run_ids", "prior_change_requests", "saved_open_questions", "error",
}
FEEDBACK = "Separate the synthetic cohort before review."
OPEN_ISSUE = "Synthetic fee sign is negative."
RESOLVED_ISSUE = "Synthetic resolved marker."


def files(root):
    found = {}
    if root.exists():
        for path in root.rglob("*"):
            if path.is_file():
                found[path.relative_to(root).as_posix()] = path.read_bytes()
    return found


class DailyAgendaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = __import__("tempfile").TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.request = read(ROOT / "examples/equity-request.json")

    @contextmanager
    def journal(self):
        db = Journal(self.state)
        try:
            yield db
        finally:
            db.db.close()

    def research(self, question, **changes):
        body = dict(self.request)
        body["question"] = question
        # Each saved idea is distinct: the duplicate gate refuses a second idea with the same hypothesis.
        body["hypothesis"] = "Synthetic hypothesis for: " + question
        body.update(changes)
        return body

    def save(self, question, operation, **changes):
        return profiles.create_profile(self.state, "equity-events", self.research(question, **changes), operation)

    def framing(self, db, profile, parent=None):
        draft = profiles.frame(profile)
        run_id = db.start("framing", "framing", parent, {"profile_snapshot": profile, "arguments": {}}, {"status": "off"})
        db.finish(run_id, "ok", draft, {"status": "off"}, {"criteria": "framing/v1", "verdict": "provisional_pass"})
        return run_id, draft

    def approve(self, db, profile, draft_id, draft):
        request = approval.review_request(draft_id, draft)
        output = approval.record(request, request["brief_sha256"], "Synthetic reviewer", profile)
        run_id = db.start("framing", "approve", draft_id, {"profile_snapshot": profile}, {"status": "off"})
        db.finish(run_id, "ok", output, {"status": "off"}, {"criteria": "approve/v1", "verdict": "provisional_pass"})
        return run_id, request

    def queue_changes(self, draft_id, draft, feedback=FEEDBACK):
        request = approval.review_request(draft_id, draft)
        queue = ReviewQueue(self.state)

        def load_request(_draft_id, request=request):
            return request

        queue.submit(request)
        queue.decide(draft_id, {"brief_sha256": request["brief_sha256"], "feedback": feedback},
                     load_request, approval.validate, self.fail_approval)
        return request

    def queue_approve(self, draft_id, request):
        def load_request(_draft_id, request=request):
            return request

        def reject(*_args):
            raise AssertionError("The approval run should already be in the journal.")

        ReviewQueue(self.state).submit(request)
        ReviewQueue(self.state).decide(
            draft_id, {"brief_sha256": request["brief_sha256"], "reviewer": "Synthetic reviewer"},
            load_request, approval.validate, reject)

    @staticmethod
    def fail_approval(*_args):
        raise AssertionError("This draft should not be approved.")

    def project(self):
        before = files(self.state)
        with patch("kit.profiles.execution_readiness", side_effect=AssertionError("method readiness")), \
             patch("kit.profiles.frame", side_effect=AssertionError("reframed")), \
             patch("kit.research.frame", side_effect=AssertionError("reframed")):
            first = agenda.items(self.state)
            second = agenda.items(self.state)
        self.assertEqual(first, second)
        self.assertEqual(before, files(self.state))
        for item in first:
            self.shape(item)
        return first

    def shape(self, item):
        self.assertTrue(REQUIRED <= set(item))
        self.assertIn(item["status"], agenda.STATUSES)
        self.assertEqual(set(item["evidence"]), EVIDENCE)
        dumped = json.dumps(item)
        self.assertNotIn("execution_readiness", dumped)
        self.assertNotIn(profiles.NEEDS_IMPLEMENTATION, dumped)
        self.assertNotIn(profiles.IMPLEMENTATION_CHANGED, dumped)

    def by_id(self, items):
        return {item["profile_id"]: item for item in items}

    def test_missing_directory_is_empty_and_not_created(self):
        missing = self.state / "absent"
        self.assertEqual(agenda.items(missing), [])
        self.assertFalse(missing.exists())
        marker = self.state / "not-a-directory"
        marker.write_text("synthetic", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "state directory"):
            agenda.items(marker)

    def test_profiles_are_unranked_and_quiet_ideas_remain(self):
        later = self.save("Synthetic stock return question filed second", "synthetic-later")
        earlier = self.save("Synthetic stock return question filed first", "synthetic-earlier")
        ignored = self.state / "profiles" / "missing-first-revision"
        ignored.mkdir(parents=True)
        (ignored / "2.json").write_text("{}", encoding="utf-8")
        items = self.project()
        ids = [item["profile_id"] for item in items]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(set(ids), {earlier["profile_id"], later["profile_id"]})
        newest_first = [earlier["profile_id"], later["profile_id"]]
        if newest_first != sorted(ids):
            self.assertNotEqual(ids, newest_first)
        for item in items:
            self.assertEqual(item["status"], "saved")
            self.assertEqual(item["topic"], "Equity events")
            self.assertEqual(item["topic_id"], "equity-events")
            self.assertEqual(item["revision"], 1)
            self.assertIsNone(item["previous_sha256"])
            self.assertIn("no framed brief", item["next_step"])
            self.assertEqual(item["evidence"]["runs"], [])
            self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertFalse((self.state / "journal.sqlite3").exists())
        self.assertFalse((self.state / "reviews.sqlite3").exists())

    def test_corrupt_journal_is_not_reported_as_an_empty_agenda(self):
        self.save("Synthetic stock return question with a bad journal", "synthetic-bad-journal")
        (self.state / "journal.sqlite3").write_text("not a database", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "journal.sqlite3"):
            agenda.items(self.state)

    def test_current_changes_are_not_approval(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-changes")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
        self.queue_changes(draft_id, draft)
        item = self.project()[0]
        self.assertEqual(item["status"], "changes_requested")
        self.assertEqual(item["revision"], 1)
        self.assertEqual(item["profile_sha256"], profile["profile_sha256"])
        self.assertEqual(item["question"], profile["research"]["question"])
        self.assertEqual(item["hypothesis"], profile["research"]["hypothesis"])
        self.assertIn(FEEDBACK, item["next_step"])
        self.assertIn(draft_id, item["next_step"])
        self.assertIn("cannot be approved", item["next_step"])
        self.assertNotIn("Approval run", item["next_step"])
        review = item["evidence"]["reviews"][0]
        self.assertEqual(review["status"], "changes_requested")
        self.assertEqual(review["feedback"], FEEDBACK)
        self.assertTrue(review["matches_current"])
        self.assertEqual(item["evidence"]["current_review_id"], draft_id)
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertEqual(item["evidence"]["prior_change_requests"], [])
        self.assertEqual(item["evidence"]["runs"][0]["run_id"], draft_id)

    def test_linked_revision_keeps_requested_changes_and_does_not_inherit_them_as_status(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-chain")
        with self.journal() as db:
            first_id, first = self.framing(db, profile)
        self.queue_changes(first_id, first)
        revised = profiles.revise_profile(
            self.state, profile["profile_id"], {"hypothesis": "A revised synthetic hypothesis."}, 1, "synthetic-chain-revise")
        with self.journal() as db:
            second_id, second = self.framing(db, revised)
        request = approval.review_request(second_id, second)
        ReviewQueue(self.state).submit(request, first_id)
        item = self.project()[0]
        self.assertEqual((item["revision"], item["hypothesis"]), (2, "A revised synthetic hypothesis."))
        self.assertEqual(item["previous_sha256"], profile["profile_sha256"])
        self.assertEqual(item["status"], "pending")
        self.assertIn(second_id, item["next_step"])
        self.assertIn("Pending review is not approval", item["next_step"])
        self.assertIn(FEEDBACK, item["next_step"])
        self.assertIn("cannot be approved", item["next_step"])
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertEqual(item["evidence"]["current_review_id"], second_id)
        self.assertEqual(item["evidence"]["prior_change_requests"], [])
        reviews = {review["draft_id"]: review for review in item["evidence"]["reviews"]}
        self.assertEqual(reviews[first_id]["status"], "superseded")
        self.assertEqual(reviews[first_id]["stored_status"], "changes_requested")
        self.assertEqual(reviews[first_id]["successor_id"], second_id)
        self.assertFalse(reviews[first_id]["matches_current"])
        self.assertEqual(reviews[first_id]["feedback"], FEEDBACK)
        self.assertEqual(reviews[second_id]["status"], "pending")
        self.assertTrue(reviews[second_id]["matches_current"])
        self.assertEqual(reviews[second_id]["prior_id"], first_id)
        self.assertTrue(all(row["link_ok"] for row in item["evidence"]["revisions"]))

    def test_unsubmitted_revision_keeps_an_open_change_request_on_the_previous_draft(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-open-request")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
        self.queue_changes(draft_id, draft)
        revised = profiles.revise_profile(
            self.state, profile["profile_id"], {"hypothesis": "A revised synthetic hypothesis."}, 1, "synthetic-open-revise")
        item = self.project()[0]
        self.assertEqual(item["revision"], revised["revision"])
        self.assertEqual(item["profile_sha256"], revised["profile_sha256"])
        self.assertEqual(item["status"], "saved")
        self.assertNotEqual(item["status"], "changes_requested")
        self.assertIn(FEEDBACK, item["next_step"])
        self.assertIn(draft_id, item["next_step"])
        self.assertIn("cannot be approved", item["next_step"])
        self.assertIn("no framed brief", item["next_step"])
        self.assertEqual(item["evidence"]["prior_change_requests"], [{
            "draft_id": draft_id, "revision": 1, "feedback": FEEDBACK,
        }])
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertFalse(item["evidence"]["reviews"][0]["matches_current"])

    def test_old_approval_does_not_authorize_the_new_revision(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-old-approval")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
            approval_id, request = self.approve(db, profile, draft_id, draft)
        self.queue_approve(draft_id, request)
        revised = profiles.revise_profile(
            self.state, profile["profile_id"], {"hypothesis": "A revised synthetic hypothesis."}, 1, "synthetic-old-revise")
        item = self.project()[0]
        self.assertEqual(item["revision"], revised["revision"])
        self.assertEqual(item["status"], "saved")
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertIn(approval_id, item["next_step"])
        self.assertIn("does not approve revision 2", item["next_step"])
        runs = {run["run_id"]: run for run in item["evidence"]["runs"]}
        self.assertFalse(runs[approval_id]["matches_current"])
        self.assertEqual(runs[approval_id]["revision"], 1)
        self.assertEqual(runs[approval_id]["profile_sha256"], profile["profile_sha256"])

    def test_exact_approval_names_its_run_order_study_and_open_issue(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-approved")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
            approval_id, request = self.approve(db, profile, draft_id, draft)
            order_id = db.start("study", "order", approval_id, {"profile_snapshot": profile}, {"status": "off"})
            db.finish(order_id, "ok", {
                "question": profile["research"]["question"], "approved": draft["brief"],
                "brief_sha256": draft["brief_sha256"], "profile_id": profile["profile_id"],
                "revision": profile["revision"], "profile_sha256": profile["profile_sha256"],
            }, {"status": "off"}, {"criteria": "order/v1", "verdict": "provisional_pass"})
            failed_id = db.start("study", "study", order_id, {"profile_snapshot": profile}, {"status": "off"})
            db.finish(failed_id, "failed", {"error": OPEN_ISSUE, "type": "ValueError"}, {"status": "off"},
                      {"criteria": "study/v1", "verdict": "provisional_fail"})
            open_seq = db.db.execute("SELECT seq FROM events WHERE run_id=? AND kind='issue'", (failed_id,)).fetchone()["seq"]
            resolved_seq = db.event(failed_id, "issue", {
                "detector": "synthetic", "expected": "A recorded result", "observed": RESOLVED_ISSUE,
                "affected": "This synthetic run", "stage": "study", "status": "open",
            })
            db.event(failed_id, "resolution", {
                "issue": resolved_seq, "verification_run": order_id,
                "correction": "Synthetic correction.", "reviewer": "Synthetic reviewer",
            })
            db.event(failed_id, "human_review", {
                "hash": "ab" * 32, "decision": "approve", "reviewer": "Synthetic reviewer",
                "note": "Not a brief approval.",
            })
            done_id = db.start("study", "study", order_id, {"profile_snapshot": profile}, {"status": "off"})
            db.finish(done_id, "ok", {"unit": "points"}, {"status": "off"},
                      {"criteria": "study/v1", "verdict": "provisional_pass"})
        self.queue_approve(draft_id, request)
        item = self.project()[0]
        self.assertEqual(item["status"], "approved")
        evidence = item["evidence"]
        self.assertEqual(evidence["approval_run_id"], approval_id)
        self.assertEqual(evidence["current_review_id"], draft_id)
        self.assertEqual(evidence["order_run_ids"], [order_id])
        self.assertEqual(set(evidence["study_run_ids"]), {failed_id, done_id})
        self.assertIn(approval_id, item["next_step"])
        self.assertIn("does not approve any other revision", item["next_step"])
        self.assertIn(order_id, item["next_step"])
        self.assertIn(OPEN_ISSUE, item["next_step"])
        self.assertIn(str(open_seq), item["next_step"])
        self.assertNotIn(RESOLVED_ISSUE, item["next_step"])
        self.assertNotIn("Not a brief approval.", json.dumps(item))
        issues = {issue["event_id"]: issue for issue in evidence["issues"]}
        self.assertEqual(issues[open_seq]["status"], "open")
        self.assertEqual(issues[resolved_seq]["status"], "resolved")
        self.assertEqual(issues[resolved_seq]["verification_run"], order_id)
        self.assertEqual(evidence["human_reviews"], [{
            "event_id": evidence["human_reviews"][0]["event_id"], "run_id": failed_id, "decision": "approve",
        }])
        self.assertEqual(evidence["reviews"][0]["status"], "approved")
        self.assertEqual(evidence["reviews"][0]["approval_id"], approval_id)

    def test_approved_queue_without_a_matching_run_is_not_permission(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-conflict")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
        request = approval.review_request(draft_id, draft)
        ReviewQueue(self.state).submit(request)
        with closing(sqlite3.connect(self.state / "reviews.sqlite3")) as db, db:
            db.execute("UPDATE reviews SET status='approved', approval_id=? WHERE draft_id=?", (draft_id, draft_id))
        item = self.project()[0]
        self.assertEqual(item["status"], "review_conflict")
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertIsNone(item["evidence"]["current_review_id"])
        self.assertIn("Do not treat any of them as approval", item["next_step"])
        self.assertIn(draft_id, item["next_step"])

    def test_stored_clarify_is_reported_without_calculating_readiness(self):
        profile = self.save("Which synthetic stock return measure should we use?", "synthetic-clarify", hypothesis="")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
            db.event(draft_id, "human_review", {
                "hash": "cd" * 32, "decision": "approve", "reviewer": "Synthetic reviewer", "note": "Still not approval.",
            })
        self.assertEqual(draft["readiness"], "clarify")
        self.assertTrue(draft["brief"]["open_questions"])
        item = self.project()[0]
        self.assertEqual(item["status"], "clarify")
        self.assertIn(draft["brief"]["open_questions"][0], item["next_step"])
        self.assertIn(draft_id, item["next_step"])
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertEqual(item["evidence"]["human_reviews"][0]["decision"], "approve")
        self.assertEqual(item["evidence"]["runs"][0]["recorded_readiness"], "clarify")
        self.assertNotIn("Submitting it is not approval", item["next_step"])

    def test_disagreeing_stored_drafts_are_not_chosen(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-drafts")
        with self.journal() as db:
            first_id, draft = self.framing(db, profile)
            other = dict(draft)
            other["readiness"] = "clarify"
            other["brief_sha256"] = "ef" * 32
            second_id = db.start("framing", "framing", None, {"profile_snapshot": profile}, {"status": "off"})
            db.finish(second_id, "ok", other, {"status": "off"}, {"criteria": "framing/v1", "verdict": "provisional_pass"})
        item = self.project()[0]
        self.assertEqual(item["status"], "draft")
        self.assertIn(first_id, item["next_step"])
        self.assertIn(second_id, item["next_step"])
        self.assertIn("Do not submit", item["next_step"])
        self.assertIsNone(item["evidence"]["approval_run_id"])

    def test_many_runs_are_not_truncated_and_a_shared_parent_does_not_import_siblings(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-many")
        quiet = self.save("What is the other synthetic stock return question?", "synthetic-quiet")
        with self.journal() as db:
            draft_id, _draft = self.framing(db, profile)
            children = []
            for number in range(30):
                run_id = db.start("study", "study", draft_id, {}, {"status": "off"})
                db.finish(run_id, "failed", {"error": f"Synthetic child {number}", "type": "ValueError"},
                          {"status": "off"}, {"criteria": "study/v1", "verdict": "provisional_fail"})
                children.append(run_id)
            noise = []
            for _number in range(40):
                run_id = db.start("discovery", "discovery", None, {"packet": "synthetic"}, {"status": "off"})
                db.finish(run_id, "ok", {"candidates": {}}, {"status": "off"},
                          {"criteria": "discovery/v1", "verdict": "provisional_pass"})
                noise.append(run_id)
            shared = db.start("discovery", "discovery", None, {"packet": "synthetic-shared"}, {"status": "off"})
            db.finish(shared, "ok", {"candidates": {}}, {"status": "off"},
                      {"criteria": "discovery/v1", "verdict": "provisional_pass"})
            left_id, _left = self.framing(db, profile, shared)
            right_id, _right = self.framing(db, quiet, shared)
        items = self.by_id(self.project())
        busy = items[profile["profile_id"]]
        run_ids = {run["run_id"] for run in busy["evidence"]["runs"]}
        self.assertIn(draft_id, run_ids)
        self.assertTrue(set(children) <= run_ids)
        self.assertTrue(run_ids.isdisjoint(noise))
        self.assertGreater(len(run_ids), 20)
        self.assertEqual(len(busy["evidence"]["issues"]), 30)
        self.assertIn("more open issues", busy["next_step"])
        self.assertEqual(items[quiet["profile_id"]]["status"], "unsubmitted")
        left = {run["run_id"] for run in items[profile["profile_id"]]["evidence"]["runs"]}
        right = {run["run_id"] for run in items[quiet["profile_id"]]["evidence"]["runs"]}
        self.assertIn(shared, left)
        self.assertIn(shared, right)
        self.assertIn(left_id, left)
        self.assertNotIn(right_id, left)
        self.assertIn(right_id, right)
        self.assertNotIn(left_id, right)
        self.assertNotIn(draft_id, right)
        shared_row = next(run for run in items[quiet["profile_id"]]["evidence"]["runs"] if run["run_id"] == shared)
        self.assertEqual(shared_row["link"], "context")
        self.assertFalse(shared_row["matches_current"])

    def test_unreadable_latest_revision_is_not_replaced_by_an_older_approval(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-unreadable")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
            approval_id, request = self.approve(db, profile, draft_id, draft)
        self.queue_approve(draft_id, request)
        revised = profiles.revise_profile(
            self.state, profile["profile_id"], {"risk": "Synthetic revision"}, 1, "synthetic-unreadable-revise")
        (self.state / "profiles" / profile["profile_id"] / "2.json").write_text("{", encoding="utf-8")
        item = self.project()[0]
        self.assertEqual(item["status"], "unreadable")
        self.assertEqual(item["profile_id"], profile["profile_id"])
        self.assertIsNone(item["revision"])
        self.assertIsNone(item["profile_sha256"])
        self.assertIsNone(item["question"])
        self.assertIsNone(item["hypothesis"])
        self.assertIn("Do not substitute", item["next_step"])
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertNotEqual(item["status"], "approved")
        revisions = {row["revision"]: row for row in item["evidence"]["revisions"]}
        self.assertEqual(revisions[1]["profile_sha256"], profile["profile_sha256"])
        self.assertTrue(revisions[1]["link_ok"])
        self.assertIsNone(revisions[2]["profile_sha256"])
        self.assertFalse(revisions[2]["link_ok"])
        self.assertIn(approval_id, {run["run_id"] for run in item["evidence"]["runs"]})
        self.assertIn(draft_id, {run["run_id"] for run in item["evidence"]["runs"]})
        self.assertNotEqual(revised["profile_sha256"], profile["profile_sha256"])

    def test_broken_revision_link_is_reported_and_not_treated_as_the_old_draft(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-link")
        revised = profiles.revise_profile(
            self.state, profile["profile_id"], {"hypothesis": "A revised synthetic hypothesis."}, 1, "synthetic-link-revise")
        body = dict(revised)
        body["previous_sha256"] = "0" * 64
        body.pop("profile_sha256")
        body["profile_sha256"] = digest(body)
        path = self.state / "profiles" / profile["profile_id"] / "2.json"
        path.write_text(encode(body) + "\n", encoding="utf-8")
        item = self.project()[0]
        self.assertEqual(item["profile_sha256"], body["profile_sha256"])
        self.assertEqual(item["status"], "saved")
        self.assertIn("previous_sha256 does not match", item["next_step"])
        rows = {row["revision"]: row for row in item["evidence"]["revisions"]}
        self.assertTrue(rows[1]["link_ok"])
        self.assertFalse(rows[2]["link_ok"])
        self.assertEqual(rows[2]["previous_sha256"], "0" * 64)

    def test_queued_review_must_match_its_framing_run(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-drifted-queue")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
        request = json.loads(json.dumps(approval.review_request(draft_id, draft)))
        request["brief"]["hypothesis"] = "A different synthetic hypothesis."
        request["brief_sha256"] = digest(request["brief"])
        self.assertEqual(request["brief"]["revision"], profile["revision"])
        self.assertEqual(request["brief"]["profile_sha256"], profile["profile_sha256"])
        ReviewQueue(self.state).submit(request)
        item = self.project()[0]
        self.assertEqual(item["status"], "review_conflict")
        self.assertNotEqual(item["status"], "pending")
        self.assertNotEqual(item["status"], "approved")
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertIsNone(item["evidence"]["current_review_id"])
        self.assertIn(draft_id, item["next_step"])
        self.assertIn("does not match its framing run", item["next_step"])
        self.assertIn("Do not treat any of them as approval", item["next_step"])
        review = item["evidence"]["reviews"][0]
        self.assertFalse(review["matches_current"])
        self.assertTrue(review["consistent"])
        self.assertNotIn("_exact", review)

    def test_cli_approval_without_a_queue_matches_the_parent_framing_run(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-cli-approval")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
            approval_id, _request = self.approve(db, profile, draft_id, draft)
        self.assertFalse((self.state / "reviews.sqlite3").exists())
        item = self.project()[0]
        self.assertEqual(item["status"], "approved")
        self.assertEqual(item["revision"], profile["revision"])
        self.assertEqual(item["evidence"]["approval_run_id"], approval_id)
        self.assertIsNone(item["evidence"]["current_review_id"])
        self.assertEqual(item["evidence"]["reviews"], [])
        self.assertIn(approval_id, item["next_step"])
        self.assertIn(draft["brief_sha256"], item["next_step"])
        self.assertIn("does not approve any other revision", item["next_step"])

    def test_mismatched_parent_is_not_approval(self):
        bare = self.save("How do synthetic names move after a notice?", "synthetic-parent-missing")
        queued = self.save("What is the other synthetic stock return question?", "synthetic-parent-queued")
        with self.journal() as db:
            bare_draft, bare_framed = self.framing(db, bare)
            bare_output = approval.record(
                approval.review_request(bare_draft, bare_framed), bare_framed["brief_sha256"],
                "Synthetic reviewer", bare)
            bare_id = db.start("framing", "approve", None, {"profile_snapshot": bare}, {"status": "off"})
            db.finish(bare_id, "ok", bare_output, {"status": "off"},
                      {"criteria": "approve/v1", "verdict": "provisional_pass"})

            draft_id, draft = self.framing(db, queued)
            request = approval.review_request(draft_id, draft)
            output = approval.record(request, request["brief_sha256"], "Synthetic reviewer", queued)
            other = db.start("study", "study", None, {"profile_snapshot": queued}, {"status": "off"})
            db.finish(other, "ok", {"unit": "points"}, {"status": "off"},
                      {"criteria": "study/v1", "verdict": "provisional_pass"})
            bad_id = db.start("framing", "approve", other, {"profile_snapshot": queued}, {"status": "off"})
            db.finish(bad_id, "ok", output, {"status": "off"},
                      {"criteria": "approve/v1", "verdict": "provisional_pass"})
        self.assertEqual(output["draft_id"], draft_id)
        self.assertNotEqual(other, draft_id)
        ReviewQueue(self.state).submit(request)
        with closing(sqlite3.connect(self.state / "reviews.sqlite3")) as db, db:
            db.execute("UPDATE reviews SET status='approved', approval_id=? WHERE draft_id=?", (bad_id, draft_id))
        items = self.by_id(self.project())
        missing = items[bare["profile_id"]]
        self.assertEqual(missing["status"], "unsubmitted")
        self.assertNotEqual(missing["status"], "approved")
        self.assertIsNone(missing["evidence"]["approval_run_id"])
        self.assertNotIn(bare_id, missing["next_step"])
        conflict = items[queued["profile_id"]]
        self.assertEqual(conflict["status"], "review_conflict")
        self.assertNotEqual(conflict["status"], "approved")
        self.assertIsNone(conflict["evidence"]["approval_run_id"])
        self.assertIsNone(conflict["evidence"]["current_review_id"])
        self.assertIn("Do not treat any of them as approval", conflict["next_step"])
        self.assertIn(draft_id, conflict["next_step"])

    def test_corrupt_old_review_does_not_block_a_current_approval(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-corrupt-old")
        with self.journal() as db:
            old_draft, old_framed = self.framing(db, profile)
        ReviewQueue(self.state).submit(approval.review_request(old_draft, old_framed))
        with closing(sqlite3.connect(self.state / "reviews.sqlite3")) as db, db:
            db.execute("UPDATE reviews SET request=? WHERE draft_id=?", ("{", old_draft))
        revised = profiles.revise_profile(
            self.state, profile["profile_id"], {"hypothesis": "A revised synthetic hypothesis."}, 1,
            "synthetic-corrupt-old-revise")
        with self.journal() as db:
            draft_id, draft = self.framing(db, revised)
            approval_id, _request = self.approve(db, revised, draft_id, draft)
        item = self.project()[0]
        self.assertEqual((item["revision"], item["status"]), (2, "approved"))
        self.assertEqual(item["evidence"]["approval_run_id"], approval_id)
        self.assertIsNone(item["evidence"]["current_review_id"])
        self.assertIn(approval_id, item["next_step"])
        self.assertNotIn("cannot be read", item["next_step"])
        self.assertNotIn("Do not treat any of them as approval", item["next_step"])
        reviews = {review["draft_id"]: review for review in item["evidence"]["reviews"]}
        self.assertTrue(reviews[old_draft]["unreadable"])
        self.assertFalse(reviews[old_draft]["matches_current"])
        self.assertEqual(reviews[old_draft]["status"], "pending")
        self.assertNotIn(draft_id, reviews)

    def test_corrupt_current_review_is_not_approval(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-corrupt-current")
        with self.journal() as db:
            draft_id, draft = self.framing(db, profile)
            approval_id, request = self.approve(db, profile, draft_id, draft)
        ReviewQueue(self.state).submit(request)
        with closing(sqlite3.connect(self.state / "reviews.sqlite3")) as db, db:
            db.execute("UPDATE reviews SET request=? WHERE draft_id=?", ("{", draft_id))
        item = self.project()[0]
        self.assertEqual(item["status"], "review_conflict")
        self.assertNotEqual(item["status"], "approved")
        self.assertIsNone(item["evidence"]["approval_run_id"])
        self.assertIn("cannot be read", item["next_step"])
        self.assertIn(draft_id, item["next_step"])
        self.assertNotIn(approval_id, item["next_step"])

    def test_resolution_on_another_run_does_not_close_the_issue(self):
        profile = self.save("How do synthetic names move after a notice?", "synthetic-cross-run")
        with self.journal() as db:
            draft_id, _draft = self.framing(db, profile)
            failed_id = db.start("study", "study", draft_id, {"profile_snapshot": profile}, {"status": "off"})
            db.finish(failed_id, "failed", {"error": OPEN_ISSUE, "type": "ValueError"}, {"status": "off"},
                      {"criteria": "study/v1", "verdict": "provisional_fail"})
            open_seq = db.db.execute(
                "SELECT seq FROM events WHERE run_id=? AND kind='issue'", (failed_id,)).fetchone()["seq"]
            closed_seq = db.event(failed_id, "issue", {
                "detector": "synthetic", "expected": "A recorded result", "observed": RESOLVED_ISSUE,
                "affected": "This synthetic run", "stage": "study", "status": "open",
            })
            db.event(failed_id, "resolution", {
                "issue": closed_seq, "verification_run": failed_id,
                "correction": "Synthetic correction on the same run.", "reviewer": "Synthetic reviewer",
            })
            other_id = db.start("study", "study", draft_id, {"profile_snapshot": profile}, {"status": "off"})
            db.finish(other_id, "ok", {"unit": "points"}, {"status": "off"},
                      {"criteria": "study/v1", "verdict": "provisional_pass"})
            db.event(other_id, "resolution", {
                "issue": open_seq, "verification_run": other_id,
                "correction": "Synthetic correction on another run.", "reviewer": "Synthetic reviewer",
            })
        item = self.project()[0]
        issues = {issue["event_id"]: issue for issue in item["evidence"]["issues"]}
        self.assertEqual(issues[open_seq]["status"], "open")
        self.assertIsNone(issues[open_seq]["resolution_event_id"])
        self.assertEqual(issues[open_seq]["run_id"], failed_id)
        self.assertEqual(issues[closed_seq]["status"], "resolved")
        self.assertEqual(issues[closed_seq]["verification_run"], failed_id)
        self.assertIn(OPEN_ISSUE, item["next_step"])
        self.assertNotIn(RESOLVED_ISSUE, item["next_step"])

    def test_module_does_not_import_other_daily_pieces_or_the_preview(self):
        tree = ast.parse((ROOT / "daily" / "agenda.py").read_text(encoding="utf-8"))
        modules = set()
        called = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.add((node.module or "").split(".")[0])
            elif isinstance(node, ast.Call):
                func = node.func
                called.add(func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else "")
        self.assertTrue(modules <= {"json", "re", "sqlite3", "pathlib", "kit"})
        for banned in ("execution_readiness", "frame", "method_calculation", "work_order", "colleague", "feasibility", "memory"):
            self.assertNotIn(banned, called)
        # Discovery has already loaded the other test modules into this process.
        probe = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys, daily.agenda; print(sorted(set(sys.modules) & "
             "{'daily.memory', 'daily.feasibility', 'colleague', 'colleague.agenda'}))"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        self.assertEqual(probe.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()

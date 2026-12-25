"""Briefing comparisons, prioritization and historical references."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from daily import service
from kit import approval, engine, profiles, store
from review_queue import ReviewQueue


class DailyService(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.idea = profiles.create_profile(self.state, "equity-events",
                                            {"question": "Are supplier announcements priced in?", "market": ["equities"]}, "supplier")
        self.pid = self.idea["profile_id"]

    def priority(self, operation_id, value):
        return service.remember(self.state, operation_id=operation_id, profile_id=self.pid,
                                kind="priority", key="priority", value=value)

    def test_paused_idea_leaves_agenda_but_stays_addressable(self):
        original = service.daily(self.state, operation_id="morning")
        self.assertIsNone(original["previous_id"])
        self.priority("pause", "paused")
        paused = service.daily(self.state, operation_id="later")
        self.assertEqual(paused["items"], [])
        self.assertIn("no_longer_listed", {change["kind"] for change in paused["changes"]})
        with self.assertRaises(ValueError):
            service.investigate(self.state, position=1)
        pinned = service.investigate(self.state, position=1, briefing_id=original["briefing_id"])
        self.assertEqual(pinned["presented"], original["items"][0])
        self.assertEqual(pinned["current"]["priority"], "paused")
        self.priority("resume", "high")
        resumed = service.daily(self.state, operation_id="resumed")
        self.assertEqual(resumed["items"][0]["priority"], "high")
        self.assertIn("added", {change["kind"] for change in resumed["changes"]})

    def test_repeated_instruction_is_quiet_and_old_retry_does_not_advance_comparison(self):
        self.priority("first", "low")
        original = service.daily(self.state, operation_id="morning")
        self.priority("second", "low")
        self.assertEqual(service.daily(self.state, operation_id="repeat")["changes"], [])
        self.priority("third", "high")
        new = service.daily(self.state, operation_id="afternoon")
        self.assertIn({"priority": "low"}, [d.get("before") for d in new["changes"]])
        with patch.object(service.agenda, "items", side_effect=AssertionError("recomputed retry")):
            self.assertEqual(service.daily(self.state, operation_id="morning"), original)
        quiet = service.daily(self.state, operation_id="evening")
        self.assertEqual(quiet["previous_id"], new["briefing_id"])
        self.assertEqual(quiet["changes"], [])

    def test_unrelated_notes_are_not_investigation_context(self):
        other = profiles.create_profile(self.state, "equity-events", {"question": "Unrelated stock returns?"}, "other")
        self.priority("focus", "high")
        for key, scope in [("mine", self.pid), ("another", other["profile_id"]), ("shared", None)]:
            service.remember(self.state, operation_id=key, kind="preference", key=key,
                             value="Use plain English.", profile_id=scope)
        service.daily(self.state, operation_id="daily")
        context = service.investigate(self.state, position=1)
        self.assertEqual({n["key"] for n in context["notes"]}, {"priority", "mine", "shared"})
        with self.assertRaises(ValueError):
            service.remember(self.state, operation_id="missing", kind="correction",
                             key="expiry", value="Use monthly.", profile_id="unknown")

    def test_review_feedback_changes_the_briefing_without_a_new_run(self):
        request = store.read(Path(__file__).resolve().parents[1] / "examples/equity-request.json")
        draft = engine.operate(self.state, "framing", topic="equity-events", request=request,
                               operation_id="review-case")
        review = approval.review_request(draft["run_id"], draft["output"])
        queue = ReviewQueue(self.state)
        queue.submit(review)
        morning = service.daily(self.state, operation_id="initial")
        feedback = "Keep the original announcement timestamp."
        queue.decide(draft["run_id"], {"brief_sha256": review["brief_sha256"], "feedback": feedback},
                     lambda _: review, approval.validate, lambda *_: self.fail("Unexpected approval"))
        afternoon = service.daily(self.state, operation_id="after-review")
        pid = draft["output"]["profile_id"]
        self.assertEqual([change["profile_id"] for change in afternoon["changes"]], [pid])
        self.assertEqual(afternoon["items"][0]["profile_id"], pid)
        self.assertIn(feedback, store.encode(afternoon["items"][0]["evidence"]))
        self.assertNotIn(feedback, store.encode(morning))
        self.assertEqual(service.daily(self.state, operation_id="quiet")["changes"], [])

    def test_replacement_of_original_revision_cannot_redirect_follow_up(self):
        service.daily(self.state, operation_id="initial")
        other_state = self.state / "other"
        profiles.create_profile(other_state, "equity-events", {"question": "Different stock returns?"}, "supplier")
        relative = Path("profiles") / self.pid / "1.json"
        (self.state / relative).write_bytes((other_state / relative).read_bytes())
        with self.assertRaisesRegex(ValueError, "presented revision"):
            service.investigate(self.state, position=1)

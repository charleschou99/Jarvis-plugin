"""A new idea cannot silently duplicate a saved one, on any path that creates a profile."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daily import service
from kit import profiles
from run import main

QUESTION = "Do overnight US equity gaps persist to the next close relative to matched controls?"
HYPOTHESIS = "Overnight gaps in US equities partly persist through the next close versus matched peers."
DESIGN = {"universe": "US equities", "event_definition": "overnight gaps", "window": "next close",
          "metric": "return after the gap"}
# Pattern 2: a casual relaunch sentence for the same hypothesis.
CASUAL = "Let's relaunch that study we parked last week."
# Pattern 2, second form: a terse description of the design.
TERSE = "Gap persistence, US stocks, matched peers, next close."
RELATED = {"question": "How do US stock returns react to earnings announcements versus matched firms?",
           "hypothesis": "Earnings announcements are followed by a drift in US stock returns.",
           "universe": "US equities", "event_definition": "earnings announcements", "window": "next close"}


def request(question=QUESTION, hypothesis=HYPOTHESIS, **extra):
    return {"question": question, "hypothesis": hypothesis, **DESIGN, **extra}


class GateTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)

    def create(self, operation, body, **options):
        return profiles.create_profile(self.state, "equity-events", body, operation, **options)

    def refusal(self, operation, body, **options):
        with self.assertRaises(ValueError) as caught:
            self.create(operation, body, **options)
        return str(caught.exception)

    def saved(self):
        return sorted(path.name for path in (self.state / "profiles").glob("*"))

    def cli(self, *args, success=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state", str(self.state), "--trace", "off", *map(str, args)])
        self.assertEqual(code == 0, success, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

    def write(self, body, name="request.json"):
        path = self.state / name
        path.write_text(json.dumps(body), encoding="utf-8")
        return path

    def test_same_question_and_hypothesis_is_refused_with_both_ways_forward(self):
        first = self.create("one", request())
        message = self.refusal("two", request())
        self.assertIn(first["profile_id"], message)
        self.assertIn("revision 1", message)
        self.assertIn("jarvis_revise_profile", message)
        self.assertIn("distinct_from", message)
        self.assertEqual(self.saved(), [first["profile_id"]])

    def test_same_hypothesis_with_different_question_wording_is_refused(self):
        first = self.create("one", request())
        for operation, body in (("casual", {"question": CASUAL, "hypothesis": HYPOTHESIS}),
                                ("terse", {"question": TERSE, "hypothesis": HYPOTHESIS, **DESIGN})):
            with self.subTest(operation):
                self.assertIn(first["profile_id"], self.refusal(operation, body))
        self.assertEqual(self.saved(), [first["profile_id"]])

    def test_same_hypothesis_in_another_topic_is_not_a_duplicate(self):
        profiles.create_topic(self.state, "elsewhere", "Elsewhere", "Another area", market=["equities"])
        self.create("one", {"question": QUESTION, "hypothesis": HYPOTHESIS})
        other = profiles.create_profile(self.state, "elsewhere", {"question": CASUAL, "hypothesis": HYPOTHESIS}, "two")
        self.assertEqual(other["topic_id"], "elsewhere")

    def test_same_hypothesis_with_a_contradicting_design_setting_is_a_different_design(self):
        self.create("one", request(benchmark_description="sector matched control"))
        other = self.create("two", {"question": CASUAL, "hypothesis": HYPOTHESIS,
                                    "benchmark_description": "market matched control"})
        self.assertNotIn("acknowledged_distinct_from", other)

    def test_exact_acknowledgement_saves_and_is_recorded(self):
        first = self.create("one", request())
        second = self.create("two", request(), distinct_from=[first["profile_id"]])
        self.assertNotEqual(second["profile_id"], first["profile_id"])
        self.assertEqual(second["acknowledged_distinct_from"], [first["profile_id"]])
        profiles.validate_profile(second)

    def test_wrong_or_blanket_acknowledgement_is_refused(self):
        first = self.create("one", request())
        other = self.create("other", RELATED)
        for label, ack in (("unknown id", ["0" * 32]), ("unrelated profile", [other["profile_id"]]),
                           ("extra", [first["profile_id"], other["profile_id"]]),
                           ("empty", []), ("blanket", True), ("text", "force"), ("star", ["*"])):
            with self.subTest(label), self.assertRaises(ValueError):
                self.create("attempt-" + label.replace(" ", "-"), request(), distinct_from=ack)
        self.assertEqual(self.saved(), sorted([first["profile_id"], other["profile_id"]]))

    def test_acknowledgement_covers_every_match_not_just_one(self):
        first = self.create("one", request())
        second = self.create("two", request(), distinct_from=[first["profile_id"]])
        message = self.refusal("three", request(), distinct_from=[first["profile_id"]])
        self.assertIn(second["profile_id"], message)
        third = self.create("three", request(), distinct_from=[first["profile_id"], second["profile_id"]])
        self.assertEqual(third["acknowledged_distinct_from"], sorted([first["profile_id"], second["profile_id"]]))

    def test_retry_with_the_same_operation_id_returns_the_saved_profile(self):
        first = self.create("one", request())
        self.assertEqual(self.create("one", request()), first)
        second = self.create("two", request(), distinct_from=[first["profile_id"]])
        # The retry carries no acknowledgement and must not be blocked by itself or by the first idea.
        self.assertEqual(self.create("two", request()), second)
        self.assertEqual(len(self.saved()), 2)

    def test_related_but_different_idea_saves(self):
        self.create("one", request())
        related = self.create("two", RELATED)
        self.assertNotIn("acknowledged_distinct_from", related)
        self.assertEqual(related["research"]["hypothesis"], RELATED["hypothesis"])

    def test_revising_a_profile_is_not_gated(self):
        first = self.create("one", request())
        second = self.create("two", RELATED)
        revised = profiles.revise_profile(self.state, second["profile_id"],
                                          {"hypothesis": HYPOTHESIS, "question": QUESTION}, 1, "revise")
        self.assertEqual(revised["revision"], 2)
        self.assertNotEqual(first["profile_id"], revised["profile_id"])

    def test_cli_create_profile_refuses_then_accepts_the_named_ids(self):
        first = self.cli("--topic", "equity-events", "create-profile", self.write(request()), "--operation-id", "one")
        path = self.write(request())
        self.cli("--topic", "equity-events", "create-profile", path, "--operation-id", "two", success=False)
        self.cli("--topic", "equity-events", "create-profile", path, "--operation-id", "two",
                 "--distinct-from", "0" * 32, success=False)
        second = self.cli("--topic", "equity-events", "create-profile", path, "--operation-id", "two",
                          "--distinct-from", first["profile_id"])
        self.assertEqual(second["acknowledged_distinct_from"], [first["profile_id"]])
        self.assertEqual(self.cli("--topic", "equity-events", "create-profile", path, "--operation-id", "two")["profile_id"],
                         second["profile_id"])

    def test_cli_framing_creates_a_profile_only_past_the_gate(self):
        first = self.cli("--topic", "equity-events", "create-profile", self.write(request()), "--operation-id", "one")
        casual = self.write({"question": CASUAL, "hypothesis": HYPOTHESIS}, "casual.json")
        refused = self.cli("--topic", "equity-events", "framing", casual, "--operation-id", "frame", success=False)
        self.assertEqual(self.saved(), [first["profile_id"]])
        self.assertIn(first["profile_id"], json.dumps(refused))
        self.cli("--topic", "equity-events", "framing", casual, "--operation-id", "frame",
                 "--distinct-from", "0" * 32, success=False)
        self.assertEqual(self.saved(), [first["profile_id"]])
        done = self.cli("--topic", "equity-events", "framing", casual, "--operation-id", "frame",
                        "--distinct-from", first["profile_id"])
        self.assertEqual(done["status"], "ok")
        self.assertEqual(len(self.saved()), 2)

    def test_framing_a_saved_profile_is_not_gated(self):
        first = self.cli("--topic", "equity-events", "create-profile", self.write(request()), "--operation-id", "one")
        done = self.cli("--profile", first["profile_id"], "--revision", 1, "framing", "--operation-id", "again")
        self.assertEqual(done["status"], "ok")
        self.assertEqual(self.saved(), [first["profile_id"]])


    def pause(self, profile_id, value="paused"):
        service.remember(self.state, operation_id=f"{profile_id}-{value}", profile_id=profile_id,
                         kind="priority", key="priority", value=value)

    def test_a_duplicate_of_a_paused_idea_is_refused_and_names_it(self):
        first = self.create("one", request())
        self.pause(first["profile_id"])
        message = self.refusal("two", request())
        self.assertIn(first["profile_id"], message)
        # Wording changes do not get past the gate either, and the named ID acknowledges it.
        self.assertIn(first["profile_id"], self.refusal("three", request(question=CASUAL)))
        # Only saved-study search can catch the same design under a different hypothesis (the other
        # check reads hypotheses); it must see the paused idea too.
        no_hypothesis = {key: value for key, value in request().items() if key != "hypothesis"}
        self.assertIn(first["profile_id"], self.refusal("five", no_hypothesis))
        again = self.create("four", request(), distinct_from=[first["profile_id"]])
        self.assertEqual(again["acknowledged_distinct_from"], [first["profile_id"]])
        self.assertEqual(len(self.saved()), 2)

    def test_related_ideas_list_includes_a_paused_idea(self):
        first = self.create("one", request())
        self.pause(first["profile_id"])
        second = self.create("two", RELATED)
        listed = profiles.related_candidates(self.state, second)
        self.assertEqual([row["profile_id"] for row in listed], [first["profile_id"]])
        self.pause(first["profile_id"], "normal")
        self.assertEqual(listed[0].pop("priority"), "paused")
        again = profiles.related_candidates(self.state, second)
        self.assertEqual(again[0].pop("priority"), "normal")
        self.assertEqual(again, listed)


if __name__ == "__main__":
    unittest.main()

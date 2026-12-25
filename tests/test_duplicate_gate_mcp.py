"""The duplicate gate through the MCP tools."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402
from kit import profiles  # noqa: E402

QUESTION = "Do overnight US equity gaps persist to the next close relative to matched controls?"
HYPOTHESIS = "Overnight gaps in US equities partly persist through the next close versus matched peers."
DESIGN = {"universe": "US equities", "event_definition": "overnight gaps", "window": "next close"}
CASUAL = "Let's relaunch that study we parked last week."


def body(question=QUESTION, hypothesis=HYPOTHESIS, **extra):
    return server.ResearchRequest(question=question, hypothesis=hypothesis, **DESIGN, **extra)


class StateCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        patcher = patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def saved(self):
        return sorted(path.name for path in (self.state / "profiles").glob("*"))


class CreateProfileTool(StateCase):
    def test_both_duplicate_patterns_are_refused_and_name_the_profile(self):
        first = server.jarvis_create_profile("equity-events", body(), "one")
        for operation, request in (("same", body()), ("casual", server.ResearchRequest(question=CASUAL, hypothesis=HYPOTHESIS))):
            with self.subTest(operation), self.assertRaises(ToolError) as caught:
                server.jarvis_create_profile("equity-events", request, operation)
            self.assertIn(first["profile_id"], str(caught.exception))
            self.assertIn("distinct_from", str(caught.exception))
        self.assertEqual(self.saved(), [first["profile_id"]])

    def test_acknowledgement_must_name_the_listed_ids(self):
        first = server.jarvis_create_profile("equity-events", body(), "one")
        for ack in (["0" * 32], [], ["*"]):
            with self.subTest(ack), self.assertRaises(ToolError):
                server.jarvis_create_profile("equity-events", body(), "two", distinct_from=ack)
        second = server.jarvis_create_profile("equity-events", body(), "two", distinct_from=[first["profile_id"]])
        self.assertEqual(second["acknowledged_distinct_from"], [first["profile_id"]])
        self.assertEqual(server.jarvis_create_profile("equity-events", body(), "two")["profile_id"], second["profile_id"])
        self.assertEqual(len(self.saved()), 2)

    def test_related_idea_saves_and_lists_the_nearby_idea(self):
        first = server.jarvis_create_profile("equity-events", body(), "one")
        other = server.jarvis_create_profile("equity-events", server.ResearchRequest(
            question="How do US stock returns react to earnings announcements versus matched firms?",
            hypothesis="Earnings announcements are followed by a drift in US stock returns.",
            universe="US equities", event_definition="earnings announcements", window="next close"), "two")
        self.assertNotIn("acknowledged_distinct_from", other)
        self.assertEqual([row["profile_id"] for row in other.get("related_candidates", [])], [first["profile_id"]])
        self.assertTrue(other["related_candidates"][0]["differences"])
        saved = profiles.get_profile(self.state, other["profile_id"])
        self.assertNotIn("related_candidates", saved)
        profiles.validate_profile(saved)


class FrameBriefTool(StateCase):
    def test_framing_a_duplicate_creates_nothing_and_acknowledgement_saves(self):
        first = server.jarvis_create_profile("equity-events", body(), "one")
        for operation, request in (("same", body()), ("casual", server.ResearchRequest(question=CASUAL, hypothesis=HYPOTHESIS))):
            with self.subTest(operation), self.assertRaises(ToolError) as caught:
                server.jarvis_frame_brief(request, topic="equity-events", operation_id="frame-" + operation)
            self.assertIn(first["profile_id"], str(caught.exception))
        self.assertEqual(self.saved(), [first["profile_id"]])
        with self.assertRaises(ToolError):
            server.jarvis_frame_brief(body(), topic="equity-events", operation_id="frame-same", distinct_from=["0" * 32])
        draft = server.jarvis_frame_brief(body(), topic="equity-events", operation_id="frame-same",
                                          distinct_from=[first["profile_id"]])
        self.assertEqual(draft["status"], "ok")
        self.assertEqual(len(self.saved()), 2)
        retry = server.jarvis_frame_brief(body(), topic="equity-events", operation_id="frame-same")
        self.assertEqual(retry["run_id"], draft["run_id"])
        self.assertEqual(len(self.saved()), 2)

    def test_the_gate_does_not_touch_approval_state(self):
        server.jarvis_create_profile("equity-events", body(), "one")
        before = sorted(path.name for path in self.state.rglob("*") if path.is_file() and "review" in path.name)
        with self.assertRaises(ToolError):
            server.jarvis_frame_brief(body(), topic="equity-events", operation_id="frame")
        after = sorted(path.name for path in self.state.rglob("*") if path.is_file() and "review" in path.name)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()

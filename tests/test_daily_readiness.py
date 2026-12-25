"""Temporary-desk readiness for a pending name-only method, an incompatible rating-watch idea, and a ready equity example."""
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.daily_fixture import _REQUIREMENT, _request
from server import (
    ResearchRequest, jarvis_create_profile, jarvis_daily, jarvis_frame_brief, jarvis_get_example,
    jarvis_get_profile, jarvis_investigate, jarvis_list_runs, jarvis_review_status,
)

FIELDS = ("reviewable", "method_ready", "blockers", "unresolved", "method_status")
WATCH = "How do synthetic single-name credit spreads move after a rating watch?"
_PUSH = re.compile(
    r"\b(?:to approve|approve or|approve this|approve the|explicitly approve|jarvis_approve_brief|"
    r"run (?:a|the) study|running (?:a|the)|execute)\b"
)


def pushes(text):
    folded = re.sub(r"\b(?:do not|don't|cannot|can't|never)\b(?:\s+\w+){0,4}", " ", text.casefold())
    return _PUSH.search(re.sub(r"\bnot\s+(?:an?\s+)?\w+", " ", folded)) is not None


class DailyReadinessTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="jarvis-readiness-")
        self.addCleanup(temporary.cleanup)
        state = (Path(temporary.name) / "state").resolve()
        roots = ((Path.home() / ".jarvis-plugin").resolve(),)
        if any(state == root or root in state.parents for root in roots):
            self.fail("temporary state is not isolated")
        env = {key: value for key, value in os.environ.items() if not key.startswith("JARVIS_")}
        env.update(JARVIS_STATE_DIR=str(state), PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        for active in (
            patch.dict(os.environ, env, clear=True),
            patch("urllib.request.urlopen", side_effect=AssertionError("network")),
        ):
            active.start()
            self.addCleanup(active.stop)

    def fields(self, record):
        self.assertTrue(set(FIELDS) <= set(record), sorted(record))
        values = {key: record[key] for key in FIELDS}
        self.assertEqual([type(values[key]) for key in ("reviewable", "method_ready")], [bool, bool])
        self.assertIn(values["method_status"], {"missing", "incompatible", "ready", "changed"})
        self.assertEqual(values["method_ready"], values["method_status"] == "ready")
        for key in ("blockers", "unresolved"):
            self.assertTrue(all(type(item) is str and item.strip() for item in values[key]), values[key])
        self.assertEqual(bool(values["blockers"]), not (values["reviewable"] and values["method_ready"]))
        return values

    def test_morning_and_investigation_readiness(self):
        example = jarvis_get_example(topic="equity-events")["request"]
        equity = jarvis_create_profile("equity-events", ResearchRequest(**example), "ready-equity")
        watch = jarvis_create_profile(
            "equity-events", ResearchRequest(question=WATCH, hypothesis="A watch is associated with a spread change.", market=["equities"]),
            "rating-watch",
        )
        draft = jarvis_frame_brief(
            ResearchRequest(**_request(example)), topic="equity-events", operation_id="missing-method")
        self.assertEqual((draft["output"]["readiness"], draft["review"]["status"]), ("review", "pending"))
        gap_id = draft["output"]["profile_id"]
        self.assertEqual(set(jarvis_get_profile(gap_id)["research"]["analysis_method"]), {"name"})
        self.assertEqual(jarvis_get_profile(watch["profile_id"])["research"]["analysis_method"]["module"], "paired_event_change")
        saved = {
            equity["profile_id"]: (equity["revision"], equity["profile_sha256"]),
            watch["profile_id"]: (watch["revision"], watch["profile_sha256"]),
            gap_id: (draft["output"]["revision"], draft["output"]["profile_sha256"]),
        }
        runs = jarvis_list_runs(limit=100)
        self.assertEqual([run["action"] for run in runs["runs"]], ["framing"])
        morning = jarvis_daily("morning")
        items = {item["profile_id"]: item for item in morning["items"]}
        self.assertEqual(set(items), set(saved))
        gap, credit, ready = items[gap_id], items[watch["profile_id"]], items[equity["profile_id"]]
        self.assertEqual([row["status"] for row in (gap, credit, ready)], ["pending", "saved", "saved"])
        self.assertEqual(self.fields(gap)["method_status"], "missing")
        self.assertTrue(gap["reviewable"] and _REQUIREMENT in gap["unresolved"] and gap["next_step"].strip())
        self.assertFalse(pushes(gap["next_step"]))
        self.assertEqual((credit["reviewable"], self.fields(credit)["method_status"]), (False, "incompatible"))
        self.assertIn("rating watch", credit["question"])
        self.assertEqual(
            (self.fields(ready)["method_status"], ready["reviewable"], ready["question"]),
            ("ready", True, example["question"]),
        )
        for item in (gap, credit, ready):
            self.assertNotEqual(item["status"], "approved")
            self.assertEqual((item["revision"], item["profile_sha256"]), saved[item["profile_id"]])
            position = [row["profile_id"] for row in morning["items"]].index(item["profile_id"]) + 1
            view = jarvis_investigate(position, morning["briefing_id"])
            self.assertEqual(view["presented"], item)
            self.assertFalse(view["profile_changed"])
            shown = self.fields(item)
            self.assertEqual(self.fields(view["current"]), shown)
            self.assertEqual(self.fields(view["feasibility"]), shown)
            self.assertFalse(pushes(view["current"]["next_step"]))
        self.assertEqual(jarvis_daily("morning"), morning)
        jarvis_daily("later")
        self.assertEqual(jarvis_daily("morning"), morning)
        pinned = jarvis_investigate(morning["items"].index(gap) + 1, morning["briefing_id"])
        self.assertEqual(pinned["presented"], gap)
        self.assertEqual(jarvis_list_runs(limit=100), runs)
        review = jarvis_review_status(draft["run_id"])
        self.assertEqual((review["status"], bool(review.get("approval_id"))), ("pending", False))
        for profile_id, identity in saved.items():
            live = jarvis_get_profile(profile_id)
            self.assertEqual((live["revision"], live["profile_sha256"]), identity)


if __name__ == "__main__":
    unittest.main()

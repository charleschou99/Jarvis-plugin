"""Attempts made through the MCP tools are counted, and the assessment tool changes nothing."""
import asyncio
import json
from pathlib import Path
import sys
import unittest

from mcp import Client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "behavior_tests"))  # Last, because both folders have a test_hermetic.py.
from holdout_fixtures import CUTOFF, JournalCase, dump, known  # noqa: E402
from evidence_support import ready  # noqa: E402
from spec_support import approve_earlier, specified  # noqa: E402
import server  # noqa: E402

REQUEST = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))


class AttemptTools(JournalCase, unittest.TestCase):  # Named here, because the release gate reads this folder alone.
    def setUp(self):
        super().setUp()
        self.real("a", known("A"))

    def call(self, *calls):
        """Run tool calls in order. Each is (name, arguments), or a function of the results so far that returns that."""
        async def session():
            results = []
            async with Client(server.mcp) as client:
                for call in calls:
                    name, arguments = call(results) if callable(call) else call
                    response = await client.call_tool(name, arguments)
                    self.assertFalse(response.is_error, response.content)
                    results.append(response.structured_content or json.loads(response.content[0].text))
            return results
        return asyncio.run(session())

    def test_a_locked_study_through_the_tools(self):
        request = {**specified({**REQUEST, "round_trip_cost": "0.10", "validation_criteria": {"min_sample_size": 1, "mean_excess_above": "0.1"}}, CUTOFF),
                   "protocol": {"family": "Additions", "primary_measure": REQUEST["metric"], "baseline": REQUEST["benchmark"], "folds": {"count": 2},
                                "embargo": {"days": 0, "basis": "Each event closes on its own day."}, "costs": "0.10", "minimum_sample": 1,
                                "limits": {"mean_excess_change": {"minimum": 0.1}}, "trial_budget": 2, "stopping_rule": "One holdout run.",
                                "final_holdout": {"dataset_id": "a", "after": CUTOFF}}}
        study = lambda partition: lambda done: ("jarvis_run_study", {"order_id": done[2]["run_id"], "dataset_id": "a", "partition": partition,
                                                                      "variation_reason": "As planned."})
        results = self.call(
            ("jarvis_frame_brief", {"request": request, "topic": "index-options", "operation_id": "one"}),
            lambda done: ("jarvis_approve_brief", {"draft_id": done[0]["run_id"], "brief_sha256": done[0]["output"]["brief_sha256"], "reviewer": "TEST"}),
            lambda done: approve_earlier(self.desk.state, {"run_id": done[1]["approval_id"]}) and ("jarvis_create_work_order", {"approval_id": done[1]["approval_id"]}),
            ("jarvis_split_dataset", {"dataset_id": "a", "training_through": CUTOFF}),
            study("training"),
            lambda done: ("jarvis_freeze_training", {"training_run_id": done[4]["run_id"], **ready(self.desk.state, done[4]["run_id"])}),
            study("holdout"))
        self.assertIn("Trial budget", results[0]["output"].get("protocol_markdown") or results[0].get("protocol_markdown"))
        before = dump(self.desk.state)
        found, = self.call(("jarvis_assess_family", {"run_id": results[-1]["run_id"]}))
        self.assertEqual(dump(self.desk.state), before)
        self.assertEqual((found["history"]["raw_attempts"], found["assessment"]["decision"]), (2, "limits met"))
        self.assertEqual({item["reason"]["text"] for item in found["attempts"]}, {"As planned."})
        evidence, = self.call(("jarvis_get_run", {"run_id": results[-1]["run_id"]}))
        concluded, recalled = self.call(
            ("jarvis_record_conclusion", {"operation_id": "c", "run_id": results[-1]["run_id"], "evidence_sha256": evidence["evidence_sha256"],
                                          "conclusion": "validated", "rationale": "Limits met.", "revisit": "New data."}),
            ("jarvis_recall", {"run_id": results[-1]["run_id"]}))
        for shown in (concluded, recalled):
            self.assertIn("validated", json.dumps(shown))
            self.assertIn("2 attempts on record", json.dumps(shown))

    def test_a_family_without_an_attempt_says_so(self):
        draft = self.desk.draft()
        idea = draft["output"]["brief"]["profile_id"]
        found, = self.call(("jarvis_assess_family", {"profile_id": idea}))
        self.assertEqual((found["history"]["raw_attempts"], found["assessment"]["decision"]), (0, "HOLD"))


if __name__ == "__main__":
    unittest.main()

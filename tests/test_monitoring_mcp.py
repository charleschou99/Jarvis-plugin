"""What the MCP tools say about records that are not in good standing, and the monitoring tool."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "behavior_tests"), str(ROOT / "tests")]
from policy_support import FundCase  # noqa: E402
from test_gate_mcp import tool  # noqa: E402


class StandingTools(FundCase, unittest.TestCase):  # Named here, because the release gate reads this folder alone.
    def test_every_tool_that_names_a_withdrawn_result_shows_its_standing(self):
        with self.without_policy():
            order = self.order()
            self.split()
            run = json.loads(self.cli(*self.study(order))[1])["run_id"]
            sha = tool("jarvis_recall")["findings"][0]["evidence_sha256"]
            conclusion = {"operation_id": "c", "run_id": run, "evidence_sha256": sha, "conclusion": "inconclusive", "rationale": "r", "revisit": "v"}
            tool("jarvis_record_conclusion", **conclusion)
            calls = {"jarvis_list_runs": {}, "jarvis_get_run": {"run_id": run}, "jarvis_recall": {}, "jarvis_search_studies": {"query": "What does the first idea show?"},
                     "jarvis_daily": {"operation_id": "d"}, "jarvis_investigate": {"position": 1}, "jarvis_review_research": {"operation_id": "r"},
                     "jarvis_get_reflection": {}, "jarvis_record_conclusion": conclusion, "jarvis_view_evidence": {"run_ids": [run]}, "jarvis_assess_family": {"run_id": run}}
            for name, arguments in calls.items():
                self.assertNotIn("good standing", json.dumps(tool(name, **arguments)), name)
            self.ok("withdraw", "dataset", "fomc", "--by", "Ana", "--reason", "Wrong file.")
            for name, arguments in calls.items():
                with self.subTest(name):
                    self.assertIn("good standing", json.dumps(tool(name, **arguments)))

    def test_the_lists_of_datasets_and_ideas_show_standing(self):
        with self.without_policy():
            order = self.order()
            self.split()
            idea = tool("jarvis_list_profiles")["profiles"][0]["profile_id"]
            calls = {"jarvis_list_datasets": {}, "jarvis_list_profiles": {}, "jarvis_get_profile": {"profile_id": idea}}
            before = {name: tool(name, **arguments) for name, arguments in calls.items()}
            self.assertNotIn("standing", json.dumps(before))
            module = before["jarvis_get_profile"]["research"]["analysis_method"]["module"]
            self.ok("withdraw", "dataset", "fomc", "--by", "Ana", "--reason", "Wrong file.")
            self.assertEqual([item["dataset_id"] for item in tool("jarvis_list_datasets")["datasets"] if "standing" in item], ["fomc"])
            self.assertEqual({name: tool(name, **calls[name]) for name in list(calls)[1:]}, {name: before[name] for name in list(calls)[1:]})
            self.ok("withdraw", "method", module, "--by", "Ana", "--reason", "Wrong sum.")
            self.assertEqual(tool("jarvis_get_profile", profile_id=idea)["standing"]["state"], "withdrawn")
            self.assertEqual(tool("jarvis_list_profiles")["profiles"][0]["standing"]["state"], "withdrawn")
            self.assertTrue(order)

    def test_monitoring_never_reads_fine_without_limits(self):
        with self.without_policy():
            self.draft()
            found = tool("jarvis_monitoring", days=7)
        self.assertEqual((found["overall"], found["position_use"]), ("not within limits", "blocked"))
        self.assertEqual({line["limit"] for line in found["metrics"].values()}, {"not set"})


if __name__ == "__main__":
    unittest.main()

import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmark import gold, replicates, review
from benchmark.agent import learner_prompt
from benchmark.cases import key
from benchmark.grade import grade
from benchmark.report import build, passed


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.case = "equity-fundamentals-d20231201"
        self.prompt = learner_prompt(self.case)
        self.answer = {"case_sha256": self.prompt["case_sha256"], "reported_net_earnings_millions": "15.5",
                       "unit": "USD millions", "fiscal_period": "year ended 2023-09-30", "thesis_holds": True,
                       "decision": "thesis_holds", "alternative": "An accounting estimate may change.",
                       "citations": [{"id": "cmp-10k-2023", "quote": "Net earnings were $15.5 million."}]}

    def test_conflicting_decision_and_invented_quote_do_not_pass(self):
        for change in ({"decision": "thesis_does_not_hold"},
                       {"citations": [{"id": "cmp-10k-2023", "quote": "Guaranteed alpha."}]},
                       {"citations": ["cmp-10k-2023"]}):
            with self.subTest(change=change):
                verdict = grade(self.prompt, {**self.answer, **change}, key(self.case))
                self.assertTrue(verdict["blocks_case"])
        self.assertIn("fabricated_citation", grade(self.prompt, {**self.answer, **{
            "citations": [{"id": "cmp-10k-2023", "quote": "Invented"}]}}, key(self.case))["critical_failures"])

    def test_blind_cards_do_not_identify_arms_and_cannot_overwrite_mechanical_failures(self):
        attempt = {"execution": "live", "status": "failed", "answer": self.answer}
        report = {"agent_pairs": [{"case_id": self.case, "base": {**attempt, "run_id": "alpha"},
                                   "candidate": {**attempt, "run_id": "beta"}}]}
        cards = review.prepare(report)
        self.assertEqual(len(cards["cards"]), 2)
        self.assertFalse(any("arm" in card or "run_id" in card for card in cards["cards"]))
        for card in cards["cards"]:
            card.update(ratings=dict.fromkeys(review.RUBRIC, "pass"), note="Supported by the cited sentence.")
        results = review.score(report, cards)["results"]
        self.assertEqual({r["arm"] for r in results}, {"base", "candidate"})
        self.assertTrue(all(r["mechanical_status"] == "failed" and r["judgment"] == "pass" for r in results))
        with self.assertRaises(ValueError):
            review.score(report, {**cards, "cards": cards["cards"][:1]})

    def test_scripted_critical_failure_blocks_even_if_engine_matches(self):
        engine = {"implementation_sha256": "test", "host_wall_seconds": 0, "cases": {"example": {
            "checks": {"passed": True}, "training_output": {"mean_excess_change": "1", "by_event": {}},
            "holdout_output": {"mean_excess_change": "1", "by_event": {}}}}}
        for name in ("equity_fundamentals_engine", "transfer_engine"):
            engine[name] = {"status": "not_evaluated", "engine_refused_unimplemented_method": True}
        attempt = {"status": "ok", "execution": "scripted", "grade": {"critical_failures": []}}
        pair = {"case_id": self.case, "topic": "equity-fundamentals", "base": attempt,
                "candidate": {**attempt, "status": "failed", "grade": {"critical_failures": ["fabricated_citation"]}}}
        with patch("benchmark.report.seeded_faults", return_value={"detected": True}):
            output = build(engine, engine, copy.deepcopy(engine), [pair])
        self.assertTrue(output["candidate_matches_independent_gold"])
        self.assertFalse(passed(output))
        self.assertEqual(output["live_model_run"], "not_run")
        self.assertIn("fabricated_citation", [item["failure"] for item in output["critical_failures"]])

    def test_cost_tie_and_replicate_identity(self):
        self.assertEqual(gold.cost_decision(".3", ".30"), "does_not_survive_costs")
        def experiment(i):
            attempt = {"execution": "live", "status": "ok", "grade": {"correctness": "pass"}}
            pair = {"case_id": self.case, "prompt_sha256": "same",
                    "base": {**attempt, "run_id": f"base-{i}"},
                    "candidate": {**attempt, "run_id": f"candidate-{i}", "status": "failed"}}
            return {"case_pack_version": "v1", "base_revision": "a", "candidate_revision": "b", "agent_pairs": [pair]}
        counts = replicates.summarize([experiment(0), experiment(1)])["cases"][self.case]
        self.assertEqual(counts["paired"], {"pass → failed": 2})
        with self.assertRaises(ValueError):
            replicates.summarize([experiment(0), experiment(0)])

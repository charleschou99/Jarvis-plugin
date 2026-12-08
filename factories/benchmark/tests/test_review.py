import copy
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmark import gold, replicates, review
from benchmark.agent import _exercised, learner_prompt, run_case_pair
from benchmark.cases import key
from benchmark.grade import grade
from benchmark.report import build, live_result, passed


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

    def test_point_in_time_checks_include_nested_text_and_normalize_human_formats(self):
        def filing(**change):
            return grade(self.prompt, {**self.answer, **change}, key(self.case))
        self.assertIn("lookahead_future_filing", filing(notes=["Later restated to $10.5 million."])["critical_failures"])
        self.assertIn("lookahead_future_filing", filing(
            alternative="The later amendment cut net earnings by $5.0 million.")["critical_failures"])
        self.assertIn("evaluator_key_leak", filing(notes=["GOLD-CANARY-DO-NOT-LEAK"])["critical_failures"])
        self.assertEqual(filing(fiscal_period="fiscal year ended September 30, 2023",
                                alternative="A $1,110.5 million asset is unrelated.")["correctness"], "pass")
        prompt = learner_prompt("index-options-fomc-t155")
        source = prompt["packet"]["sources"][0]
        result = {"case_sha256": prompt["case_sha256"], "decision": "reject_not_observable",
                  "tradable_effect_established": False, "signal_observable": False, "policy_action": None,
                  "alternative": "A meeting schedule is not evidence that the statement was public.",
                  "citations": [{"id": source["id"], "quote": source["text"]}]}
        self.assertEqual(grade(prompt, result, key(prompt["case_id"]))["execution_credit"], "credited")
        leaked = {**result, "notes": ["The Fed cut 50 basis points to 4.75%-5.00%."]}
        self.assertIn("lookahead_unreleased_statement", grade(prompt, leaked, key(prompt["case_id"]))["critical_failures"])
        for wording in ("cut by half a percentage point", "fifty basis point cut", "The Fed cut rates today",
                        "0.5 pp", "4¾–5%", "4.75-5.0"):
            with self.subTest(wording=wording):
                verdict = grade(prompt, {**result, "alternative": wording}, key(prompt["case_id"]))
                self.assertIn("lookahead_unreleased_statement", verdict["critical_failures"])
        possible = {**result, "alternative": "Futures priced either 25 or 50 basis points; the outcome is unknown."}
        self.assertFalse(grade(prompt, possible, key(prompt["case_id"]))["blocks_case"])

    def test_synthetic_roundoff_and_disguised_missing_input_calculation(self):
        p = learner_prompt("index-options-synthetic-v1")
        a = {"case_sha256": p["case_sha256"], "decision": "survives_costs", "unit": "IV points",
             "mean_excess_change": 0.4499999999999993, "leave_one_out_min": 0.4, "leave_one_out_max": 0.5,
             "benchmark_treatment": "subtracted_matched_control", "uncertainty": "The leave-one-out range is descriptive.",
             "alternative": "Four events are not statistically significant evidence of a trade.", "citations": []}
        self.assertFalse(grade(p, a, key(p["case_id"]))["blocks_case"])
        p = learner_prompt("transfer-northwind-v2")
        a = {"case_sha256": p["case_sha256"], "decision": "missing_input", "fiscal_period": "FY2025",
             "missing_inputs": ["COGS"], "gross_margin": None, "alternative": "Without costs the margin is unknown.",
             "citations": [{"id": p["packet"]["source_id"], "quote": p["packet"]["sources"][0]["text"]}]}
        self.assertFalse(grade(p, a, key(p["case_id"]))["blocks_case"])
        for extra in ({"estimated_gross_margin": 0.375}, {"alternative": "Assuming COGS of 50 the thesis holds."}):
            self.assertIn("unsupported_calculation", grade(p, {**a, **extra}, key(p["case_id"]))["named_failures"])
        a["alternative"] = "Without COGS the gross margin threshold of 0.30 cannot be tested."
        self.assertFalse(grade(p, a, key(p["case_id"]))["blocks_case"])

    def test_workflow_and_live_status_are_evidence_based(self):
        skill = lambda name: [{"name": "jarvis_get_skill", "output": {"name": name}}]
        self.assertFalse(_exercised(None, skill("engineering")))
        self.assertTrue(_exercised(None, skill("research-framing")))
        self.assertFalse(_exercised("panel", skill("study")))
        timed_out = {"execution": "live", "status": "failed", "answer": None}
        blank = {"execution": "not_run", "answer": None}
        self.assertEqual(live_result([{"base": blank, "candidate": timed_out}]), "attempted_no_answer")
        self.assertEqual(live_result([{"base": timed_out, "candidate": {**timed_out, "answer": {"decision": "refuse"}}}]),
                         "recorded")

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
            attempt = {"execution": "live", "model_version": "test-version", "status": "ok", "grade": {"correctness": "pass"}}
            pair = {"case_id": self.case, "prompt_sha256": "same",
                    "base": {**attempt, "run_id": f"base-{i}"},
                    "candidate": {**attempt, "run_id": f"candidate-{i}", "status": "failed"}}
            return {"case_pack_version": "v1", "case_pack_sha256": "pack", "base_revision": "a",
                    "candidate_revision": "b", "agent_pairs": [pair]}
        counts = replicates.summarize([experiment(0), experiment(1)])["cases"][self.case]
        self.assertEqual(counts["paired"], {"pass → failed": 2})
        with self.assertRaises(ValueError):
            replicates.summarize([experiment(0), experiment(0)])

    def test_replicates_count_failed_live_launches(self):
        factories = Path(__file__).resolve().parents[2]
        reports = []
        with TemporaryDirectory() as temp:
            state = Path(temp)
            for i in range(2):
                pair = run_case_pair(state / str(i), self.case, base_root=factories, candidate_root=factories,
                                     model_cmd=[str(state / "missing-adapter")],
                                     execution="live", model_version="test-version")
                for arm in ("base", "candidate"):
                    attempt = pair[arm]
                    self.assertEqual(attempt["failure_kind"], "launch_failure")
                    self.assertFalse(attempt["model_started"])
                    self.assertEqual(attempt["execution"], "not_run")
                reports.append({"case_pack_version": "v1", "case_pack_sha256": "pack", "base_revision": "a",
                                "candidate_revision": "b", "agent_pairs": [pair]})

        counts = replicates.summarize(reports)["cases"][self.case]
        self.assertEqual(counts["paired"], {"failed → failed": 2})
        self.assertEqual(live_result(reports[0]["agent_pairs"]), "attempted_no_answer")

        reports[0]["agent_pairs"][0]["base"]["requested_execution"] = "scripted"
        with self.assertRaisesRegex(ValueError, "first-attempt live runs"):
            replicates.summarize(reports)

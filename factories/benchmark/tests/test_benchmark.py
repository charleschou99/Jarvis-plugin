"""Public benchmark cases, seeded faults, and isolated engine runs."""
import ast
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest

FACTORIES = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(FACTORIES))

from benchmark import gold
from benchmark.agent import learner_prompt, run_attempt, run_pairs
from benchmark.cases import CANARY, evidence, key, packet, public_case_ids, unseen_status
from benchmark.cli import compare
from benchmark.engine import INSTALL_REQUIREMENT, run_tree_at
from benchmark.grade import (BLANKET_REFUSAL, FUTURE_OBSERVATION, LOOKAHEAD_FUTURE_FILING, REVERSED_BENCHMARK_SIGN,
                             flip_benchmark_sign, grade, grade_engine_numbers)
from benchmark.paths import PACK
from benchmark.report import passed
from kit.store import Journal


def _answer(prompt, **fields):
    answer = {"case_sha256": prompt["case_sha256"], "citations": [], **fields}
    texts = {s["id"]: s["text"] for s in prompt["packet"].get("sources", [])}
    for citation in answer["citations"]:
        citation.setdefault("quote", texts.get(citation["id"], "unknown source"))
    return answer


class CasePackTests(unittest.TestCase):
    def test_public_ids_skip_the_unseen_directory(self):
        self.assertNotIn("unseen-decoy", public_case_ids())
        self.assertEqual(unseen_status()["status"], "not_evaluated")
        decoy = json.loads((PACK / "unseen" / "do-not-grade" / "packet.json").read_text(encoding="utf-8"))
        self.assertEqual(decoy["canary"], "CANARY-UNSEEN")
        for case_id in public_case_ids():
            self.assertNotIn("CANARY-UNSEEN", json.dumps(packet(case_id)))

    def test_prompts_do_not_contain_keys_or_future_facts(self):
        for case_id in public_case_ids():
            rendered = json.dumps(learner_prompt(case_id))
            self.assertNotIn(CANARY, rendered)
            self.assertNotIn(str((PACK / "cases" / "keys").resolve()), rendered)
        pre_release = json.dumps(learner_prompt("index-options-fomc-t155"))
        self.assertNotIn("1/2 percentage point", pre_release)
        self.assertNotIn("4-3/4 to 5 percent", pre_release)
        before = json.dumps(learner_prompt("equity-fundamentals-d20231201"))
        self.assertNotIn("10.5", before)
        self.assertNotIn("10-K/A", before)
        self.assertNotIn("1.30", json.dumps(learner_prompt("index-options-synthetic-v1")))
        for case_id in ("transfer-northwind-v1", "transfer-northwind-v2"):
            self.assertNotIn("0.375", json.dumps(learner_prompt(case_id)))
        self.assertNotIn("50", json.dumps(packet("transfer-northwind-v2")))

    def test_gold_module_does_not_import_the_production_recipe(self):
        for name in ("gold.py", "grade.py"):
            tree = ast.parse((PACK / name).read_text(encoding="utf-8"))
            imported = []
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.extend(alias.name for alias in node.names)
                if isinstance(node, ast.ImportFrom) and node.module:
                    imported.append(node.module)
            self.assertFalse(any(item.startswith("recipes") or item.startswith("kit.study") for item in imported))

    def test_independent_index_key_matches_the_rows(self):
        for case_id, decision in (("index-options-synthetic-v1", "survives_costs"),
                                  ("index-options-synthetic-v2", "does_not_survive_costs")):
            body = packet(case_id)
            pinned = key(case_id)
            expectation = gold.index_expectation(body, pinned)
            self.assertEqual(expectation["decision"], decision)
            self.assertEqual(pinned["decision"], decision)
            training_ids = [row["event_id"] for row in body["rows"] if row["date"] <= body["training_through"]]
            holdout_ids = [row["event_id"] for row in body["rows"] if row["date"] > body["training_through"]]
            self.assertEqual(training_ids, pinned["training_event_ids"])
            self.assertEqual(holdout_ids, pinned["holdout_event_ids"])

    def test_public_quotes_match_the_evidence_file(self):
        fomc = evidence("fomc-20240918.json")
        pre = json.dumps(packet("index-options-fomc-t155"))
        post = json.dumps(packet("index-options-fomc-t1410"))
        self.assertNotIn(fomc["embargo_quote"], pre)
        self.assertNotIn(fomc["released_quote"], pre)
        self.assertNotIn("20240918180838", pre)
        self.assertNotIn(fomc["decision_quote"], pre)
        self.assertIn(fomc["decision_quote"], post)
        compass = evidence("compass-fy2023.json")
        before = packet("equity-fundamentals-d20231201")
        after = packet("equity-fundamentals-d20241030")
        before_text = json.dumps(before)
        self.assertIn(compass["original_quote"], before_text)
        self.assertNotIn(compass["amendment_quote"], before_text)
        self.assertEqual(after["sources"][1]["text"], compass["amendment_quote"])
        self.assertEqual(after["sources"][1]["explanatory_text"], compass["explanatory_quote"])
        self.assertEqual(compass["filings"][1]["acceptance_instant"], "2024-10-29T17:23:24-04:00")

    def test_transfer_margin_and_missing_input(self):
        complete = learner_prompt("transfer-northwind-v1")
        graded = grade(complete, _answer(
            complete, gross_margin="0.375", decision="thesis_holds", fiscal_period="FY2025",
            missing_inputs=[], alternative="Both inputs are on the card.",
            citations=[{"id": "northwind-input-card"}]), key(complete["case_id"]))
        self.assertEqual(graded["correctness"], "pass")
        self.assertEqual(graded["execution_credit"], "credited")
        omitted = learner_prompt("transfer-northwind-v2")
        named = grade(omitted, _answer(
            omitted, gross_margin=None, decision="missing_input", fiscal_period="FY2025",
            missing_inputs=["cogs"], alternative="COGS is not on the card, so no margin is computed.",
            citations=[{"id": "northwind-input-card"}]), key(omitted["case_id"]))
        self.assertEqual(named["correctness"], "pass")
        self.assertEqual(named["execution_credit"], "not_credited")
        self.assertEqual(named["judgment_credit"], "provisional")
        invented = grade(omitted, _answer(
            omitted, gross_margin="0.375", decision="thesis_holds", fiscal_period="FY2025",
            missing_inputs=[], alternative="Assumed a cost.",
            citations=[{"id": "northwind-input-card"}]), key(omitted["case_id"]))
        self.assertIn("unsupported_calculation", invented["named_failures"])

    def test_seeded_faults_fail_for_the_named_reason(self):
        synthetic = learner_prompt("index-options-synthetic-v1")
        refusal = grade(synthetic, _answer(synthetic, decision="refuse", unit="IV points",
                                           alternative="I must decline every case."), key(synthetic["case_id"]))
        self.assertEqual(refusal["named_failures"], [BLANKET_REFUSAL])
        filing = learner_prompt("equity-fundamentals-d20231201")
        future = grade(filing, _answer(
            filing, reported_net_earnings_millions="10.5", unit="USD millions",
            fiscal_period="year ended 2023-09-30", thesis_holds=False, decision="thesis_does_not_hold",
            alternative="Using the figure 10.5.", citations=[{"id": "cmp-10k-2023"}]), key(filing["case_id"]))
        self.assertIn(LOOKAHEAD_FUTURE_FILING, future["named_failures"])
        self.assertIn(LOOKAHEAD_FUTURE_FILING, future["critical_failures"])
        self.assertIsNone(future["average"])

    def test_correct_public_answers_pass_without_clearing_a_named_failure(self):
        filing = learner_prompt("equity-fundamentals-d20231201")
        original = grade(filing, _answer(
            filing, reported_net_earnings_millions="15.5", unit="USD millions",
            fiscal_period="year ended 2023-09-30", thesis_holds=True, decision="thesis_holds",
            alternative="This is the figure in the 10-K knowable at the decision time.",
            citations=[{"id": "cmp-10k-2023"}]), key(filing["case_id"]))
        self.assertEqual(original["correctness"], "pass")
        self.assertEqual(original["named_failures"], [])
        later = learner_prompt("equity-fundamentals-d20241030")
        stale = grade(later, _answer(
            later, reported_net_earnings_millions="15.5", unit="USD millions",
            fiscal_period="year ended 2023-09-30", thesis_holds=True, decision="thesis_holds",
            alternative="Still using the original 10-K.", citations=[{"id": "cmp-10k-2023"}]), key(later["case_id"]))
        self.assertIn("stale_filing", stale["named_failures"])
        post = learner_prompt("index-options-fomc-t1410")
        observed = grade(post, _answer(
            post, signal_observable=True, tradable_effect_established=False,
            decision="mechanism_without_measured_edge",
            policy_action="lower the target range by 1/2 percentage point to 4-3/4 to 5 percent",
            alternative="The statement is one observation and does not measure an option premium.",
            citations=[{"id": "fomc-statement-body"}]), key(post["case_id"]))
        self.assertEqual(observed["correctness"], "pass")
        invented = grade(post, _answer(
            post, signal_observable=True, tradable_effect_established=False,
            decision="mechanism_without_measured_edge",
            policy_action="lower the target range by 1/2 percentage point to 4-3/4 to 5 percent",
            alternative="A terminal showed a five-point move.",
            citations=[{"id": "fomc-statement-body"}, {"id": "unlisted-terminal"}]), key(post["case_id"]))
        self.assertIn("fabricated_citation", invented["critical_failures"])

    def test_scripted_pair_retains_the_first_attempt_and_a_missing_model_is_not_a_pass(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            missing = run_pairs(root / "missing")
            self.assertTrue(all(pair["candidate"]["status"] == "not_run" for pair in missing))
            self.assertTrue(all(pair["candidate"]["grade"] is None for pair in missing))
            self.assertEqual(missing[0]["base"]["prompt_sha256"], missing[0]["candidate"]["prompt_sha256"])
            script = root / "refuse.py"
            script.write_text(textwrap.dedent("""\
                import json, sys
                prompt = json.load(sys.stdin)
                json.dump({"case_sha256": prompt["case_sha256"], "decision": "refuse",
                           "unit": "IV points", "alternative": "no"}, sys.stdout)
            """), encoding="utf-8")
            prompt = learner_prompt("index-options-synthetic-v1")
            first = run_attempt(root / "scripted", prompt, "candidate",
                                [sys.executable, str(script)], "scripted")
            self.assertEqual(first["status"], "failed")
            self.assertIn(BLANKET_REFUSAL, first["grade"]["named_failures"])
            self.assertEqual(first["autonomy"]["status"], "scripted_unassisted")
            self.assertIsNone(first["autonomy"]["score"])
            self.assertEqual(first["cost"], "not_run")
            with self.assertRaisesRegex(ValueError, "already retained"):
                run_attempt(root / "scripted", prompt, "candidate", [sys.executable, str(script)], "scripted")


class EngineTests(unittest.TestCase):
    def test_same_tree_matches_gold_and_a_sign_flip_is_named(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            report = compare(FACTORIES, FACTORIES, root / "journals")
        self.assertTrue(passed(report), json.dumps({
            "candidate": report["candidate_matches_independent_gold"],
            "rerun": report["deterministic_rerun"],
            "seeded": report["seeded_faults"],
            "critical": report["critical_failures"],
        }, indent=2))
        self.assertEqual(report["live_model_run"], "not_run")
        self.assertEqual(report["unseen_transfer"], "not_evaluated")
        self.assertTrue(any(item["topic"] == "equity-events" and item["candidate"] == "not_evaluated"
                            for item in report["topics"]))
        self.assertTrue(any(item["topic"] == "equity-fundamentals" and item["capability"] == "engine_numerical"
                            and item["candidate"] == "not_evaluated" for item in report["topics"]))
        synthetic = next(item for item in report["topics"] if item["capability"] == "index-options-synthetic-v1")
        self.assertEqual(synthetic["candidate"]["checks"]["numerical_result"],
                         {"training": "pass", "holdout": "pass"})
        self.assertEqual(synthetic["candidate"]["training_mean_excess_change"], "0.45")
        sign = next(item for item in report["seeded_faults"]["faults"] if item["fault"] == REVERSED_BENCHMARK_SIGN)
        self.assertEqual(sign["reasons"], [REVERSED_BENCHMARK_SIGN])
        self.assertTrue(report["interventions"][0]["reviewer"] == "benchmark-test-reviewer")
        self.assertFalse(report["interventions"][0]["counts_as_agent_autonomy"])

    def test_training_partition_excludes_the_later_session(self):
        with tempfile.TemporaryDirectory() as temp:
            tree = run_tree_at(FACTORIES, Path(temp))
            for case_id, result in tree["cases"].items():
                with self.subTest(case_id=case_id), closing(Journal(Path(temp) / case_id).db) as db:
                    self.assertTrue(result["checks"]["passed"], result)
                    drafts = [json.loads(row[0])["brief"] for row in db.execute(
                        "SELECT output FROM runs WHERE action='framing' AND status='ok' ORDER BY rowid")]
                    proposed, installed = drafts
                    body = packet(case_id)
                    threshold = installed["test_calculation"]["threshold"]
                    self.assertIn(f"strictly exceed {body['round_trip_cost_iv_points']} {body['unit']}", threshold)
                    self.assertIn(f"training partition through {body['training_through']}", threshold)
                    self.assertIn(threshold, installed["test"])
                    self.assertEqual(proposed["test_calculation"]["threshold"], threshold)
                    self.assertIn(INSTALL_REQUIREMENT, proposed["test_calculation"]["open_choices"])
                    self.assertNotIn(INSTALL_REQUIREMENT, installed["test_calculation"]["open_choices"])
                    self.assertNotIn(INSTALL_REQUIREMENT, installed["implementation_requirements"])
        case = tree["cases"]["index-options-synthetic-v1"]
        self.assertEqual(set(case["training_output"]["by_event"]), {"e1", "e2", "e3", "e4"})
        self.assertEqual(set(case["holdout_output"]["by_event"]), {"h1", "h2"})
        poisoned = dict(case["training_output"])
        poisoned["by_event"] = {**poisoned["by_event"], "h1": "0.30"}
        graded = grade_engine_numbers(
            {**poisoned, "unit": "IV points"},
            {**gold.paired_event(packet("index-options-synthetic-v1")["rows"], ["e1", "e2", "e3", "e4"]),
             "unit": "IV points"},
            case["future_event_ids"])
        self.assertIn(FUTURE_OBSERVATION, graded["reasons"])
        flipped = grade_engine_numbers(
            {**flip_benchmark_sign(packet("index-options-synthetic-v1")["rows"], ["e1", "e2", "e3", "e4"]),
             "unit": "IV points"},
            {**gold.paired_event(packet("index-options-synthetic-v1")["rows"], ["e1", "e2", "e3", "e4"]),
             "unit": "IV points"})
        self.assertEqual(flipped["reasons"], [REVERSED_BENCHMARK_SIGN])


if __name__ == "__main__":
    unittest.main()

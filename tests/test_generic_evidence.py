import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1] / "behavior_tests"))  # Last: both folders have a test_hermetic.py.
from kit import views
from recipes.software_ab import evaluate


class GenericEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.method = {"id": "software-ab", "module": "software_ab", "user_column": "user_id",
                       "outcome_column": "converted", "benchmark": {"kind": "control_group", "column": "variant", "control": "A", "treatment": "B"}}
        self.rows = ([{"user_id": f"a{i}", "variant": "A", "converted": "1" if i < 8 else "0"} for i in range(31)] +
                     [{"user_id": f"b{i}", "variant": "B", "converted": "1" if i < 9 else "0"} for i in range(31)])
        self.source = {"rows": self.rows, "method": self.method, "marks": None, "ledger": None}
        self.result = evaluate({"question": "Conversion", "analysis_method": self.method}, self.rows)
        self.finding = {"run_id": "study", "profile_id": "idea", "partition": "training", "evidence_status": "verified", "result": self.result}

    def build(self, findings=None):
        warnings = []
        with patch.object(views, "_load_one_input", return_value=self.source):
            models = views._models_from_findings(None, findings or [self.finding], warnings)
        return views._assemble(models, view="auto", profile=None, status=None, priority=None, warnings=warnings, stored_rows=True)

    def test_ab_metrics_are_recomputed_and_shown(self):
        view = self.build()
        self.assertEqual(view["selected_view"], "generic_metrics")
        self.assertTrue(view["reconciliation"]["independent"])
        self.assertIn("3.2258 percentage points", view["text_fallback"])
        self.assertIn("Control A: 8 conversions / 31 users", view["text_fallback"])
        self.assertNotIn("Mean excess", view["text_fallback"])
        self.assertNotIn("Idea card", view["text_fallback"])
        self.assertIn("GenericMetrics(generic_metrics)", view["openui_lang"])

    def test_bad_and_unverified_results_are_withheld(self):
        finding = copy.deepcopy(self.finding)
        finding["result"]["metrics"][2]["value"] = "999"
        view = self.build([finding])
        self.assertNotIn("999", view["text_fallback"])
        self.assertEqual(view["runs"][0]["evidence_status"], "unverifiable")
        finding["evidence_status"] = "mismatch"
        view = self.build([finding])
        self.assertNotIn("999", view["text_fallback"])

    def test_custom_metrics_are_supported_with_qualified_reconciliation(self):
        self.source["method"] = {"module": "custom_method"}
        self.finding["result"] = {"n": 4, "metrics": [{"key": "latency", "label": "95th percentile latency", "value": "1.234567", "unit": "ms"}], "limitations": ["Only 4 observations."]}
        view = self.build()
        self.assertIn("1.2346 ms", view["text_fallback"])
        self.assertFalse(view["reconciliation"]["independent"])
        self.assertTrue(view["runs"][0]["plotted"])

    def test_custom_control_group_is_not_assumed_to_measure_conversions(self):
        self.source["method"] = {"module": "latency_experiment", "benchmark": {"kind": "control_group", "control": "A", "treatment": "B"}}
        self.finding["result"] = {"n": 62, "metrics": [{"key": "latency", "label": "Latency difference", "value": "2.25", "unit": "ms"}],
                                  "groups": {"A": {"median_latency": "10"}, "B": {"median_latency": "12.25"}}, "limitations": []}
        view = self.build()
        self.assertIn("Latency difference: 2.25 ms", view["text_fallback"])
        self.assertFalse(view["reconciliation"]["independent"])
        self.assertTrue(view["runs"][0]["plotted"])

    def test_tampered_fallback_is_rejected(self):
        warnings = []
        with patch.object(views, "_load_one_input", return_value=self.source):
            models = views._models_from_findings(None, [self.finding], warnings)
        view = views._assemble(models, view="auto", profile=None, status=None, priority=None,
                               warnings=warnings, stored_rows=True)
        tampered = view["text_fallback"].replace("3.2258 percentage points", "900 percentage points")
        with self.assertRaisesRegex(ValueError, "text.generic"):
            views._reconcile(view["view_spec"], models, view["openui_lang"], tampered, stored_rows=True)

    def test_partitions_are_separate(self):
        holdout = copy.deepcopy(self.finding)
        holdout.update(run_id="holdout-study", partition="holdout")
        view = self.build([self.finding, holdout])
        self.assertIn("partition training", view["text_fallback"])
        self.assertIn("partition holdout", view["text_fallback"])
        self.assertEqual(len(view["view_spec"]["generic_metrics"]["runs"]), 2)


class GeneralResearchRetrievalTests(unittest.TestCase):
    def test_software_and_nonfinance_design_changes_are_not_equivalent(self):
        from kit import retrieval
        from behavior_tests.test_retrieval import _idea, _search_pool
        cases = [
            ("Does a new checkout improve conversion?", {"metric": "conversion rate", "benchmark": {"kind": "control_group", "control": "A", "treatment": "B"}},
             {"metric": "conversion rate", "benchmark": {"kind": "control_group", "control": "B", "treatment": "A"}}, "benchmark"),
            ("Does a new checkout improve conversion?", {"metric": "conversion rate"}, {"metric": "retention rate"}, "metric"),
            ("Does humidity reduce battery capacity?", {"metric": "capacity"}, {"metric": "cycle life"}, "metric"),
        ]
        for question, saved, request, changed in cases:
            with self.subTest(question=question, changed=changed):
                row = _idea("study", question, design=saved)
                result = _search_pool(question, [row], design=request)
                self.assertNotIn(result["match_class"], ("exact", "equivalent"))
                self.assertIn(changed, result["differences"])

    def test_real_custom_topic_recall_keeps_scientific_vocabulary(self):
        import tempfile
        from kit import retrieval
        from tests.fixtures import history
        with tempfile.TemporaryDirectory() as state:
            history.restore(state)  # holds a battery topic saved before Jarvis became finance-only
            result = retrieval.search(state, query="Have we studied whether humidity affects battery performance gap?")
            self.assertEqual(len(result["candidates"]), 1)
            self.assertEqual(result["candidates"][0]["differences"], [])
            self.assertEqual(result["match_class"], "ambiguous")  # saved idea has no verified run
            self.assertNotIn("gap", retrieval._concepts("battery performance gap")["event_definition"])
            self.assertEqual(retrieval._prepare("battery performance versus control group"), "battery performance versus control group")

    def test_gap_interpretation_depends_on_candidate_domain(self):
        from kit import retrieval
        query = "Find our gap research"
        request = retrieval._request(query, {}, [])
        battery = retrieval._request_for_candidate(request, {"question": "Does humidity affect battery performance gap?"})
        finance = retrieval._request_for_candidate(request, {"question": "Do overnight US equity gaps persist?"})
        self.assertNotIn("gap", battery.facets["event_definition"])
        self.assertIn("gap", finance.facets["event_definition"])
        self.assertNotIn("gap", request.facets["event_definition"])

    def test_control_group_is_distinct_from_matched_finance_peers(self):
        from kit import retrieval
        self.assertEqual(retrieval._benchmark_kinds({"kind": "control_group", "control": "A", "treatment": "B"}), {"control_group"})
        self.assertEqual(retrieval._benchmark_kinds_from_text("conversion versus a control group"), {"control_group"})
        self.assertEqual(retrieval._benchmark_kinds_from_text("returns versus matched controls"), {"matched"})


if __name__ == "__main__":
    unittest.main()

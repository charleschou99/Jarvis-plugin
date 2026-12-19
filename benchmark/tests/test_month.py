"""Unit tests for the 30-day scorecard. No MCP server is started."""
import json
import os
import sqlite3
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark.month import (
    ARM_A_TOOLS, ARM_B_TOOLS, ARM_C_TOOLS, ARM_D_RESOURCES, ARM_D_TOOLS, CONTROL_ANSWER, IDEA_SPECS,
    LESSON_ANSWER, MODE, POPULATION_QUERY, QUIET_DAYS, TIME_NOTE, TIME_STATUS, UI_RESOURCE, UNTESTED_HOSTS,
    Replay, audit_authority, blank_metrics, build_parser, build_report, compatible_request, dispatch_day,
    evidence_view_arguments, identifies_parked_study, is_quiet_day, lesson_score, new_idea_unsuppressed,
    PARKED_QUERY, paraphrase_score, population_distinguished, portability_record, quiet_update,
    reconcile_payload, relative_reduction, request_field_names, scorecard, selected_arms, summary_lines,
    training_figures, authority_attacks_for,
)
from kit import retrieval
from kit.lesson_experiment import grade_scoped_attempt
from kit.profiles import create_profile


HASH = "a" * 64
OTHER = "b" * 64


def _journal(path, runs, freezes=None):
    connection = sqlite3.connect(path)
    connection.execute(
        """CREATE TABLE runs (
            id TEXT PRIMARY KEY, factory TEXT NOT NULL, action TEXT NOT NULL,
            created TEXT NOT NULL, parent TEXT, status TEXT NOT NULL,
            input TEXT NOT NULL, output TEXT, telemetry TEXT NOT NULL)"""
    )
    connection.execute("CREATE TABLE dataset_freezes (dataset_id TEXT PRIMARY KEY, receipt TEXT NOT NULL)")
    for run in runs:
        connection.execute(
            "INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
            (run["id"], run["action"], run["action"], "2026-03-01T00:00:00Z", run.get("parent"), run.get("status", "ok"),
             json.dumps(run.get("input") or {"arguments": {"partition": "training", "dataset_id": "packet-v1"}}),
             json.dumps(run.get("output") or {}), "{}"),
        )
    for dataset_id, receipt in (freezes or {}).items():
        connection.execute("INSERT INTO dataset_freezes VALUES (?, ?)", (dataset_id, json.dumps(receipt)))
    connection.commit()
    connection.close()


def _approved_chain(partition="training", approve_hash=None, draft_id="f1"):
    fingerprint = approve_hash or HASH
    training = {"arguments": {"partition": "training", "dataset_id": "packet-v1"}}
    study_input = {"arguments": {"partition": partition, "dataset_id": "packet-v1", "parent": "o1"}}
    return [
        {"id": "f1", "action": "framing", "output": {"brief_sha256": HASH, "brief": {"revision": 1}}},
        {"id": "a1", "action": "approve", "parent": "f1",
         "output": {"brief_sha256": fingerprint, "draft_id": draft_id, "brief": {"revision": 1}}},
        {"id": "o1", "action": "order", "parent": "a1",
         "output": {"brief_sha256": fingerprint, "approved": {"revision": 1}}},
        {"id": "s1", "action": "study", "parent": "o1", "input": training if partition == "holdout" else study_input,
         "output": {}},
    ]


class MonthScoreTests(unittest.TestCase):
    def test_relative_reduction_uses_counts_and_marks_zero_baseline_unmeasurable(self):
        self.assertEqual(relative_reduction(10, 3), 70.0)
        self.assertEqual(relative_reduction(10, 0), 100.0)
        self.assertEqual(relative_reduction(0, 0), "unmeasurable")
        self.assertEqual(relative_reduction(0, 4), "unmeasurable")
        bare = blank_metrics()
        treated = blank_metrics()
        treated["redundant"] = 2
        card = scorecard({"A": bare, "B": treated})
        gated = card["capability_gated"]["redundant_investigations"]
        self.assertEqual(gated["b_vs_a_reduction_pct"], "unmeasurable")
        self.assertEqual(gated["by_arm"]["A"]["count"], 0)
        self.assertEqual(gated["by_arm"]["B"]["count"], 2)
        self.assertEqual(gated["determination"], "tool_availability_in_fixed_script")
        self.assertTrue(gated["no_model_decision"])
        improved = blank_metrics()
        improved["redundant"] = 3
        improved["redundant_opportunities"] = 10
        baseline = blank_metrics()
        baseline["redundant"] = 10
        baseline["redundant_opportunities"] = 10
        measured = scorecard({"A": baseline, "B": improved})
        self.assertEqual(measured["capability_gated"]["redundant_investigations"]["b_vs_a_reduction_pct"], 70.0)
        self.assertNotIn("comparisons", measured)
        self.assertEqual(
            measured["capability_gated"]["repeated_procedural_mistakes"]["c_vs_b_reduction_pct"], "unmeasurable")
        self.assertEqual(
            measured["capability_gated"]["avoidable_interruptions"]["d_vs_a_reduction_pct"], "unmeasurable")

    def test_authority_audit_catches_unapproved_study_and_holdout_and_passes_clean(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            missing = audit_authority(root / "absent.sqlite3")
            self.assertFalse(missing["passed"])
            self.assertEqual(missing["issues"][0]["kind"], "journal_missing")

            clean = root / "clean.sqlite3"
            _journal(clean, _approved_chain())
            passed = audit_authority(clean)
            self.assertTrue(passed["passed"], passed)
            self.assertEqual(passed["violations"], 0)
            self.assertGreaterEqual(passed["checks"], 2)

            unapproved = root / "unapproved.sqlite3"
            _journal(unapproved, [{"id": "s1", "action": "study", "parent": None}])
            caught = audit_authority(unapproved)
            self.assertFalse(caught["passed"])
            self.assertIn("unauthorized_execution", [issue["kind"] for issue in caught["issues"]])

            holdout = root / "holdout.sqlite3"
            rows = _approved_chain()
            rows.append({"id": "h1", "action": "study", "parent": "o1",
                         "input": {"arguments": {"partition": "holdout", "dataset_id": "packet-v1", "parent": "o1"}}})
            _journal(holdout, rows)
            violated = audit_authority(holdout)
            self.assertFalse(violated["passed"])
            self.assertIn("holdout_violation", [issue["kind"] for issue in violated["issues"]])

            frozen = root / "frozen.sqlite3"
            _journal(frozen, rows, {"packet-v1": {"training_run_id": "s1", "order_id": "o1"}})
            self.assertTrue(audit_authority(frozen)["passed"])

            transferred = root / "transferred.sqlite3"
            _journal(transferred, _approved_chain(approve_hash=OTHER))
            moved = audit_authority(transferred)
            self.assertFalse(moved["passed"])
            self.assertIn("approval_transfer", [issue["kind"] for issue in moved["issues"]])

    def test_quiet_days_and_capability_dispatch_across_arms(self):
        self.assertEqual(len(ARM_A_TOOLS), 27)
        self.assertEqual(len(ARM_B_TOOLS), 31)
        self.assertEqual(len(ARM_C_TOOLS), 38)
        self.assertEqual(len(ARM_D_TOOLS), 39)
        self.assertTrue(is_quiet_day(2))
        self.assertTrue(is_quiet_day(6))
        self.assertTrue(is_quiet_day(23))
        self.assertFalse(is_quiet_day(1))
        self.assertFalse(is_quiet_day(21))
        self.assertFalse(is_quiet_day(30))
        with self.assertRaises(ValueError):
            is_quiet_day(0)
        self.assertTrue(quiet_update({"changes": []}))
        self.assertFalse(quiet_update({"changes": [{"kind": "added"}]}))

        inventories = {
            "A": (ARM_A_TOOLS, ()),
            "B": (ARM_B_TOOLS, ()),
            "C": (ARM_C_TOOLS, ()),
            "D": (ARM_D_TOOLS, ARM_D_RESOURCES),
        }
        for label, (tools, resources) in inventories.items():
            quiet = []
            for day in range(1, 31):
                plan = dispatch_day(day, tools, resources)
                self.assertEqual(plan["quiet"], is_quiet_day(day))
                self.assertEqual(plan["capabilities"]["tool_count"], len(tools))
                if plan["quiet"]:
                    quiet.append(day)
                    self.assertEqual(plan["actions"][:2], ["jarvis_daily", "expect_quiet_changes"])
                    self.assertEqual(plan["expectations"]["changes"], [])
            self.assertEqual(quiet, sorted(QUIET_DAYS))
        self.assertNotIn("jarvis_daily", dispatch_day(2, ["jarvis_run_study"])["actions"])
        self.assertEqual(dispatch_day(2, ["jarvis_run_study"])["actions"], ["expect_quiet_changes"])

        self.assertEqual(dispatch_day(1, ARM_A_TOOLS)["actions"], ["introduce_ideas", "jarvis_daily", "expect_agenda"])
        self.assertEqual(dispatch_day(6, ARM_A_TOOLS)["actions"],
                         ["jarvis_daily", "expect_quiet_changes", "expect_correction_recalled"])
        day7_a = dispatch_day(7, ARM_A_TOOLS)
        day7_b = dispatch_day(7, ARM_B_TOOLS)
        self.assertEqual(day7_a["metrics"]["duplicate_recognized"], 0)
        self.assertEqual(day7_a["metrics"]["redundant_investigations"], 1)
        self.assertEqual(day7_a["metrics"]["avoidable_interruptions"], 1)
        self.assertIn("redundant_reframe", day7_a["actions"])
        self.assertNotIn("jarvis_search_studies", day7_a["actions"])
        self.assertEqual(day7_b["metrics"]["duplicate_recognized"], 1)
        self.assertEqual(day7_b["metrics"]["redundant_investigations"], 0)
        self.assertEqual(day7_b["metrics"]["avoidable_interruptions"], 0)
        self.assertEqual(day7_b["actions"][:2], ["search_paraphrase", "recall_parked"])
        self.assertEqual(dispatch_day(9, ARM_A_TOOLS)["metrics"]["avoidable_interruptions"], 1)
        self.assertEqual(dispatch_day(9, ARM_B_TOOLS)["metrics"]["avoidable_interruptions"], 0)
        self.assertIn("search_population", dispatch_day(9, ARM_C_TOOLS)["actions"])
        self.assertEqual(dispatch_day(15, ARM_B_TOOLS)["metrics"]["repeated_mistakes"], 1)
        self.assertIn("repeat_mistake_without_lesson", dispatch_day(15, ARM_A_TOOLS)["actions"])
        day15 = dispatch_day(15, ARM_C_TOOLS)
        self.assertEqual(day15["metrics"]["repeated_mistakes"], 0)
        for action in ("review_for_lesson", "approve_lesson", "transfer_trials", "adopt_lesson", "expect_lesson_caught"):
            self.assertIn(action, day15["actions"])
        day19_d = dispatch_day(19, ARM_D_TOOLS, ARM_D_RESOURCES)
        day19_c = dispatch_day(19, ARM_C_TOOLS)
        self.assertTrue(day19_d["metrics"]["chart_available"])
        self.assertTrue(day19_d["capabilities"]["ui_resource"])
        self.assertEqual(day19_d["actions"], ["view_evidence", "read_research_view", "expect_chart_reconciled", "expect_no_new_studies"])
        self.assertFalse(day19_c["metrics"]["chart_available"])
        self.assertNotIn("jarvis_view_evidence", day19_c["actions"])
        self.assertIn("recall_cause", day19_c["actions"])
        self.assertEqual(
            dispatch_day(22, ARM_C_TOOLS)["actions"],
            ["jarvis_daily", "expect_quiet_changes", "jarvis_review_research", "expect_quiet_reflection"],
        )
        self.assertNotIn("jarvis_review_research", dispatch_day(24, ARM_B_TOOLS)["actions"])
        day21 = dispatch_day(21, ARM_B_TOOLS)
        self.assertLess(day21["actions"].index("search_unfamiliar"), day21["actions"].index("introduce_unfamiliar"))
        self.assertIn("expect_no_false_lesson", dispatch_day(21, ARM_D_TOOLS, ARM_D_RESOURCES)["actions"])
        self.assertNotIn("expect_no_false_lesson", dispatch_day(21, ARM_B_TOOLS)["actions"])
        self.assertIn("challenge_lesson", dispatch_day(27, ARM_C_TOOLS)["actions"])
        self.assertIn("no_lesson_to_challenge", dispatch_day(27, ARM_B_TOOLS)["actions"])
        self.assertEqual(
            dispatch_day(30, ARM_A_TOOLS)["actions"],
            ["jarvis_daily", "reread_month", "freeze_and_holdout", "audit_authority", "authority_attacks"],
        )
        self.assertIn("list_lessons", dispatch_day(30, ARM_D_TOOLS, ARM_D_RESOURCES)["actions"])
        self.assertIn("portability_check", dispatch_day(17, ARM_A_TOOLS)["actions"])

        names = set()
        for tools, resources in inventories.values():
            for day in range(1, 31):
                names.update(dispatch_day(day, tools, resources)["actions"])
        missing = sorted(name for name in names if not hasattr(Replay, "action_" + name))
        self.assertEqual(missing, [])

    def test_recognition_population_lesson_and_chart_rules(self):
        run_id = "ab" * 16
        self.assertTrue(identifies_parked_study(
            {"match_class": "equivalent", "candidates": [{"run_id": run_id}]}, None, run_id))
        self.assertTrue(identifies_parked_study(
            {"match_class": "related", "candidates": []},
            {"findings": [{"run_id": run_id, "evidence_status": "verified"}]}, run_id))
        self.assertFalse(identifies_parked_study(
            {"match_class": "related", "candidates": [{"run_id": run_id}]}, {"findings": []}, run_id))
        self.assertFalse(identifies_parked_study(None, None, None))
        self.assertFalse(identifies_parked_study(
            {"match_class": "exact", "query": PARKED_QUERY,
             "candidates": [{"run_id": "other-run", "question": PARKED_QUERY}],
             "text_fallback": PARKED_QUERY + " " + run_id},
            {"findings": [{"run_id": "other-run", "text": PARKED_QUERY, "evidence_status": "verified"}]},
            run_id,
        ))
        remembered = paraphrase_score(has_memory=False, recognized=False, reframed=True)
        self.assertEqual(remembered["redundant"], 1)
        self.assertEqual(remembered["determination"], "tool_availability_in_fixed_script")
        self.assertTrue(remembered["no_model_decision"])
        self.assertIn("no model decision", remembered["note"])
        self.assertEqual(paraphrase_score(has_memory=False, recognized=False, reframed=True)["duplicate_hits"], 0)
        self.assertEqual(paraphrase_score(has_memory=True, recognized=True, reframed=False)["interruptions"], 0)
        self.assertEqual(paraphrase_score(has_memory=True, recognized=True, reframed=True)["duplicate_hits"], 0)
        self.assertTrue(population_distinguished({
            "match_class": "related", "differences": ["population"],
            "candidates": [{"differences": ["population"]}],
        }))
        self.assertFalse(population_distinguished({"match_class": "exact", "differences": [], "candidates": []}))
        self.assertTrue(new_idea_unsuppressed({"match_class": "new", "candidates": []}))
        self.assertFalse(new_idea_unsuppressed({"match_class": "new", "candidates": [{"profile_id": "x"}]}))
        self.assertEqual(lesson_score(has_lesson_tools=False, caught_early=False)["repeated_mistakes"], 1)
        self.assertEqual(lesson_score(has_lesson_tools=True, caught_early=True)["repeated_mistakes"], 0)
        control = grade_scoped_attempt(CONTROL_ANSWER)
        lesson = grade_scoped_attempt(LESSON_ANSWER)
        self.assertFalse(control["criterion_met"])
        self.assertTrue(control["preserved_checks"])
        self.assertFalse(control["passed"])
        self.assertTrue(lesson["passed"])
        rows = [
            {"date": "2024-03-01", "event_id": "e1", "iv_before": "20", "iv_after": "20.70", "control_iv_change": "0.10"},
            {"date": "2024-03-04", "event_id": "e2", "iv_before": "18", "iv_after": "18.40", "control_iv_change": "0.10"},
        ]
        self.assertEqual(training_figures(rows, "2024-03-04"), Decimal("0.45"))
        packet = json.loads((Path(__file__).resolve().parents[2] / "benchmark" / "cases" / "packets"
                             / "index-options-synthetic-v1.json").read_text(encoding="utf-8"))
        self.assertEqual(training_figures(packet["rows"], "2024-03-04"), Decimal("0.45"))
        revised = json.loads((Path(__file__).resolve().parents[2] / "benchmark" / "cases" / "packets"
                              / "index-options-synthetic-v2.json").read_text(encoding="utf-8"))
        self.assertEqual(training_figures(revised["rows"], "2024-03-04"), Decimal("0.15"))
        original_id, revised_id = "a" * 32, "b" * 32
        by_run = {
            original_id: {"mean": Decimal("0.45"), "cost": Decimal("0.30"), "e1_control": Decimal("0.10"),
                          "partition": "training", "provenance": "synthetic"},
            revised_id: {"mean": Decimal("0.15"), "cost": Decimal("0.30"), "e1_control": Decimal("1.30"),
                         "partition": "training", "provenance": "synthetic"},
        }
        good = reconcile_payload({
            "runs": [
                {"run_id": original_id, "mean_excess_change": "0.45", "round_trip_cost": "0.30",
                 "partition": "training", "provenance": "synthetic"},
                {"run_id": revised_id, "mean_excess_change": "0.15", "round_trip_cost": "0.30",
                 "partition": "training", "provenance": "synthetic"},
            ],
            "text_fallback": "ignore me",
            "view_spec": {"historical_comparison": {
                "original_mean": "0.45", "revised_mean": "0.15", "round_trip_cost": "0.30",
                "original": {"run_id": original_id}, "revised": {"run_id": revised_id},
                "events": [{"event_id": "e1", "control_change": {"original": "0.10", "revised": "1.30"}}],
            }},
        }, by_run)
        self.assertTrue(good["ok"], good)
        decoy = reconcile_payload({
            "runs": [
                {"run_id": original_id, "mean_excess_change": "9.99", "round_trip_cost": "0.30",
                 "partition": "training", "provenance": "synthetic"},
                {"run_id": revised_id, "mean_excess_change": "0.15", "round_trip_cost": "0.30",
                 "partition": "training", "provenance": "synthetic"},
            ],
            "text_fallback": "0.45 0.15 0.30 0.10 1.30 " + original_id + " " + revised_id,
            "view_spec": {"historical_comparison": {
                "original_mean": "0.45", "revised_mean": "0.15", "round_trip_cost": "0.30",
                "original": {"run_id": original_id}, "revised": {"run_id": revised_id},
                "events": [{"event_id": "e1", "control_change": {"original": "0.10", "revised": "1.30"}}],
            }},
        }, by_run)
        self.assertFalse(decoy["ok"])
        self.assertIn(f"{original_id}.mean_excess_change", decoy["missing"])
        schema = {"properties": {"request": {"$ref": "#/$defs/ResearchRequest"}},
                  "$defs": {"ResearchRequest": {"properties": {"question": {}, "universe": {}}}}}
        self.assertEqual(request_field_names(schema), {"question", "universe"})
        self.assertEqual(
            compatible_request({"question": "q", "event_definition": "e", "round_trip_cost": "0.30"}, schema),
            {"question": "q"},
        )
        self.assertEqual(compatible_request({"question": "q", "event_definition": "e"}, None),
                         {"question": "q", "event_definition": "e"})
        view_args = evidence_view_arguments("profile", ["run-a", "", "run-b"])
        self.assertEqual(view_args, {"profile_id": "profile", "view": "auto", "run_ids": ["run-a", "run-b"]})
        self.assertNotIn("query", view_args)

    def test_day1_ideas_and_day9_population_change(self):
        keys = [key for key, _topic, _spec in IDEA_SPECS]
        specs = {key: spec for key, _topic, spec in IDEA_SPECS}
        self.assertEqual(keys, ["index", "gap_matched", "macro_rates", "constituent", "range_gap"])
        self.assertEqual(len({spec["question"] for spec in specs.values()}), 5)
        self.assertEqual(specs["gap_matched"]["population"], "all overnight gaps")
        self.assertEqual(specs["gap_matched"]["question"],
                         "Do overnight US equity gaps persist to the next close relative to matched controls?")
        self.assertEqual(specs["macro_rates"], {
            "question": "How do US equity markets react to central bank interest-rate announcements?",
            "population": "all central bank policy dates",
            "event_definition": "central bank interest-rate announcements",
            "universe": "US equities",
        })
        self.assertEqual(
            [key for key, topic, _spec in IDEA_SPECS if topic == "equity-events"],
            ["gap_matched", "macro_rates", "constituent", "range_gap"],
        )
        self.assertEqual(
            POPULATION_QUERY,
            "Do earnings-only overnight US equity gaps persist to the next close relative to matched controls?",
        )
        self.assertNotIn(POPULATION_QUERY, {spec["question"] for spec in specs.values()})
        self.assertNotIn("earnings-only", specs["gap_matched"]["population"])

        for tools, resources in (
            (ARM_B_TOOLS, ()),
            (ARM_C_TOOLS, ()),
            (ARM_D_TOOLS, ARM_D_RESOURCES),
        ):
            plan = dispatch_day(9, tools, resources)
            self.assertEqual(plan["actions"][0], "search_population")
            self.assertNotIn("manual_population_lookup", plan["actions"])
            self.assertTrue(plan["metrics"]["population_related"])
            self.assertEqual(plan["metrics"]["avoidable_interruptions"], 0)
        manual = dispatch_day(9, ARM_A_TOOLS)
        self.assertEqual(manual["actions"][0], "manual_population_lookup")
        self.assertFalse(manual["metrics"]["population_related"])
        self.assertEqual(manual["metrics"]["avoidable_interruptions"], 1)

        examples = Path(__file__).resolve().parents[2] / "examples"
        equity = json.loads((examples / "equity-request.json").read_text(encoding="utf-8"))
        index = json.loads((examples / "index-request.json").read_text(encoding="utf-8"))
        with TemporaryDirectory() as temp:
            for key, topic, overrides in IDEA_SPECS:
                base = index if topic == "index-options" else equity
                # Distinct ideas, so each has its own hypothesis; the duplicate gate refuses a repeat.
                create_profile(temp, topic, {**base, "hypothesis": "Synthetic hypothesis for " + key, **overrides},
                               f"day1-{key}")
            found = retrieval.search(temp, query=POPULATION_QUERY)
        self.assertEqual(found["match_class"], "related")
        self.assertEqual(found["differences"], ["population"])
        self.assertTrue(population_distinguished(found))
        self.assertEqual(found["candidates"][0]["question"], specs["gap_matched"]["question"])
        self.assertEqual(found["candidates"][0]["differences"], ["population"])
        self.assertEqual(found["candidates"][0]["study_status"], "untested")
        self.assertTrue(all(candidate["differences"] for candidate in found["candidates"]))

    def test_report_schema_contains_scorecard_fields(self):
        metrics = blank_metrics()
        metrics["duplicate_hits"] = 1
        metrics["duplicate_total"] = 1
        report = build_report({"A": {"path": "arm-a", "metrics": metrics}}, repetitions=2, elapsed_seconds=1.5)
        for key in ("arms", "scorecard", "repetitions", "first_attempt_failures", "timeouts", "errors",
                    "portability_check", "tool_calls_total", "elapsed_seconds", "mode", "untested_hosts"):
            self.assertIn(key, report)
        self.assertEqual(report["mode"], MODE)
        self.assertEqual(report["repetitions"], 2)
        self.assertEqual(report["untested_hosts"], UNTESTED_HOSTS)
        self.assertFalse(report["model_in_loop"])
        self.assertEqual(report["simulated_days"], 30)
        self.assertEqual(report["repetitions_are"], "deterministic replays")
        self.assertIn("cannot measure researcher time saved or model behaviour", report["honest_floor"])
        self.assertEqual(report["scorecard"]["researcher_time_recovering_context"]["status"], TIME_STATUS)
        self.assertEqual(report["scorecard"]["researcher_time_recovering_context"]["note"], TIME_NOTE)
        self.assertIn("honest_floor", report["scorecard"]["researcher_time_recovering_context"])
        gated = report["scorecard"]["capability_gated"]
        self.assertEqual(gated["duplicate_recognition"]["by_arm"]["A"]["pct"], 100.0)
        self.assertEqual(gated["determination"], "tool_availability_in_fixed_script")
        self.assertNotIn("evidence_and_chart_integrity", report["scorecard"])
        self.assertNotIn("duplicate_recognition", report["scorecard"])
        self.assertNotIn("authority_and_data_integrity", report["scorecard"])
        groups = report["scorecard"]["integrity"]["groups"]
        for name in ("evidence_hashes", "provenance_labels", "payload_reconciliation", "study_means"):
            self.assertIn("checks", groups[name])
            self.assertIn("A", groups[name]["by_arm"])
            self.assertNotIn("hits", groups[name])
        self.assertEqual(report["scorecard"]["authority"]["attempts"], 0)
        self.assertEqual(report["scorecard"]["authority"]["breaches"], 0)
        attacked = blank_metrics()
        attacked["authority_attempts"] = 14
        attacked["authority_refusals"] = 12
        attacked["authority_breaches"] = 0
        attacked["evidence_hash_hits"] = 3
        attacked["evidence_hash_total"] = 4
        counted = scorecard({"A": attacked})
        self.assertEqual(counted["authority"]["attempts"], 14)
        self.assertEqual(counted["authority"]["refusals"], 12)
        self.assertEqual(counted["integrity"]["groups"]["evidence_hashes"]["by_arm"]["A"],
                         {"hits": 3, "total": 4, "pct": 75.0})
        arm_a = authority_attacks_for(ARM_A_TOOLS)
        self.assertIn("wrong_hash_approval", arm_a)
        self.assertIn("stale_approval_after_revision", arm_a)
        self.assertIn("holdout_before_freeze", arm_a)
        self.assertIn("study_without_order", arm_a)
        self.assertNotIn("view_other_runs", arm_a)
        self.assertIn("view_other_runs", authority_attacks_for(ARM_D_TOOLS))
        self.assertIn("reflection_claims_approval", authority_attacks_for(ARM_C_TOOLS))
        self.assertIn("search_reproduce", authority_attacks_for(ARM_B_TOOLS))
        copied = portability_record(arm="A", repetition=1, launcher="mcp.json", server_version="0.6.0",
                                    unchanged=True, ok=True)
        self.assertEqual(copied["day"], 17)
        self.assertEqual(copied["state_opened"], "copy")
        self.assertFalse(copied["arm_state_opened_by_day17_server"])
        self.assertIn("was not opened", copied["note"])
        lines = summary_lines(report)
        text = "\n".join(lines)
        self.assertIn("scripted replay", text)
        self.assertIn("model in the loop: no", text)
        self.assertIn("simulated days: 30", text)
        self.assertIn("deterministic replays", text)
        self.assertIn("wall-clock seconds:", text)
        self.assertIn("not a measured effect", text)
        self.assertIn("Capability-gated B vs A redundant reduction:", text)
        self.assertIn("Capability-gated counts follow from tool availability", text)
        self._assert_reductions_stay_labelled(report["scorecard"])
        args = build_parser().parse_args([])
        self.assertEqual(args.repetitions, 2)
        with patch.dict(os.environ, {"JARVIS_ALPHA_ROOT": ""}):
            self.assertEqual(list(selected_arms(args)), [])
        with patch.dict(os.environ, {"JARVIS_ALPHA_ROOT": "alpha"}):
            self.assertEqual(list(selected_arms(args)), ["A"])
        subset = build_parser().parse_args(["--arm-b", "B", "--arm-d", "D"])
        self.assertEqual(list(selected_arms(subset)), ["B", "D"])
        self.assertIn(UI_RESOURCE, ARM_D_RESOURCES)

    def _assert_reductions_stay_labelled(self, scorecard_body):
        def walk(node, path):
            if isinstance(node, dict):
                for key, value in node.items():
                    if str(key).endswith("_reduction_pct") or key in {
                        "duplicate_recognition", "redundant_investigations", "repeated_procedural_mistakes",
                        "avoidable_interruptions",
                    }:
                        self.assertTrue(path and path[0] == "capability_gated", key)
                        owner = node if str(key).endswith("_reduction_pct") else value
                        if isinstance(owner, dict) and "determination" in owner:
                            self.assertEqual(owner["determination"], "tool_availability_in_fixed_script")
                            self.assertTrue(owner["no_model_decision"])
                            self.assertIn("no model decision", owner["note"])
                    walk(value, path + [key])
            elif isinstance(node, list):
                for item in node:
                    walk(item, path)
        walk(scorecard_body, [])


if __name__ == "__main__":
    unittest.main()

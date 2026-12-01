import contextlib
import csv
from datetime import date, timedelta
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from demo_factories import FIXTURE_REVIEWER, demo
from export import export as export_starter
from kit import approval, datasets, engineering, research, study
from recipes.daily_range_gap import evaluate as evaluate_range_gap
from kit.model import DeepSeekProvider, ModelProvider, ProviderError, normalize_url
from kit.store import Journal, clean, digest, read
from kit.telemetry import credentials, matches
from run import main


class FactoryTests(unittest.TestCase):
    def setUp(self):
        tmp = engineering.CheckoutDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.journal = Journal(self.state)
        self.addCleanup(self.journal.db.close)
        self.ex = ROOT / "examples"

    def terminal_bind(self, draft_id, reviewer=FIXTURE_REVIEWER, reply=None):
        from demo_factories import drive_terminal_bind
        argv = [sys.executable, "-B", "-X", "utf8", str(ROOT / "run.py"), "--state", str(self.state),
                "--trace", "off", "bind-approval", draft_id, "--reviewer", reviewer]
        return drive_terminal_bind(argv, cwd=ROOT, env=os.environ.copy(), reply=reply)

    def bind(self, draft_id, reviewer=FIXTURE_REVIEWER):
        result = self.terminal_bind(draft_id, reviewer)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def cli(self, *args, success=True, allow_unverified=False):
        out, err = io.StringIO(), io.StringIO()
        env = dict(os.environ)
        env.pop("JARVIS_ALLOW_UNVERIFIED_ROWS", None)
        if allow_unverified:
            env["JARVIS_ALLOW_UNVERIFIED_ROWS"] = "1"
        with patch.object(os, "environ", env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = main(["--state", str(self.state), "--trace", "off", *map(str, args)])
        self.assertEqual(status == 0, success, err.getvalue() + out.getvalue())
        return json.loads(out.getvalue()) if out.getvalue().strip() else None

    def test_full_handoffs_and_independent_desk(self):
        indices = demo("index-options", self.state)
        equities = demo("equity-events", self.state)
        for runs in (indices, equities):
            self.assertEqual({self.journal.get(v["run_id"])["factory"] for v in runs.values()},
                             {"engineering", "study", "framing", "discovery"})
        report = self.journal.get(indices["study"]["run_id"])["output"]
        self.assertEqual(report["pnl"]["net"], "12")
        self.assertEqual(report["pnl"]["maximum_drawdown"], "22")
        self.assertEqual(report["cohorts"]["publication"]["mean_excess_change"], "-0.85")
        self.assertEqual(report["mean_excess_change"], "-0.275")
        order = self.journal.get(indices["order"]["run_id"])["output"]
        self.assertIn(order["approved"]["selected"]["idea"]["test"], order["checks"])
        self.assertEqual(self.journal.get(equities["study"]["run_id"])["output"]["unit"], "percentage points")
        self.assertIn("return gross - fee", self.journal.get(indices["engineering"]["run_id"])["output"]["patch"])
        self.assertTrue(all(e["trace_id"] is None for e in self.journal.entries()))

    def test_fees_fail_journal_and_verified_correction(self):
        draft = self.cli("framing", self.ex / "index-request.json")
        stale = self.cli("approve", draft["run_id"], "--hash", "0" * 64,
                         "--reviewer", FIXTURE_REVIEWER, success=False)
        self.assertIn("cannot bind", stale["output"]["error"])
        request = self.cli("approval-request", draft["run_id"])
        with self.assertRaisesRegex(ValueError, "hash"):
            approval.record(request, "0" * 64, FIXTURE_REVIEWER)
        approved = self.bind(draft["run_id"])
        order = self.cli("order", "--approval", approved["run_id"])
        bad = self.state / "bad.csv"
        bad.write_text((self.ex / "ledger-split.csv").read_text().replace("entry,12,2,0,0,10", "entry,12,-2,0,0,14"))
        denied = self.cli("study", order["run_id"], bad, success=False, allow_unverified=True)
        self.assertIn("unverified", denied["output"]["error"].lower())
        registry = self.state / "datasets.json"
        registry.write_text(json.dumps({"bad-ledger": {"kind": "ledger", "source": "Synthetic bad-fee test",
            "version": "1", "path": bad.name, "sha256": sha256(bad.read_bytes()).hexdigest(),
            "evidence": "synthetic"}}), encoding="utf-8")
        args = ("study", order["run_id"], "--dataset-id", "synthetic-index-events",
                "--marks-dataset-id", "synthetic-marks", "--ledger-dataset-id")
        with patch.object(os, "environ", {**os.environ, "JARVIS_DATASETS_FILE": str(registry)}):
            for identifier in ("bad-ledger", "synthetic-index-events", "synthetic-marks"):
                self.cli("split-dataset", identifier, "--training-through", datasets.DEMO_CUTOFF)
            failed = self.cli(*args, "bad-ledger", success=False)
        info = self.cli("show", failed["run_id"])
        self.assertIn("reconciliation", info["open_issues"][0]["details"]["observed"])
        self.cli("split-dataset", "synthetic-ledger", "--training-through", datasets.DEMO_CUTOFF)
        fixed = self.cli(*args, "synthetic-ledger")
        self.cli("resolve", info["open_issues"][0]["seq"], "--verified-by-run", fixed["run_id"],
                 "--correction", "Restored the positive fee convention.", "--reviewer", "test")
        updated = self.cli("show", failed["run_id"])
        self.assertEqual(updated["open_issues"], [])
        self.assertEqual(updated["eval"]["verdict"], "provisional_fail")
        self.cli("review", failed["run_id"], "--hash", updated["evidence_sha256"], "--decision", "verify",
                 "--reviewer", "test", "--note", "Verified the historical failure.")
        self.assertEqual(self.cli("show", failed["run_id"])["human_reviews"][0]["decision"], "verify")

    def test_range_gap_study_keeps_follow_up_inside_each_partition(self):
        draft = self.cli("framing", self.ex / "range-gap-request.json")
        preliminary = self.bind(draft["run_id"])
        order = self.cli("order", "--approval", preliminary["run_id"], success=False)
        self.assertIn("needs implementation", order["output"]["error"].lower())
        profile_id = draft["output"]["profile_id"]
        config = read(ROOT / "recipes/daily-range-gap.json")
        changes = self.state / "range-gap-method.json"
        changes.write_text(json.dumps({"analysis_method": config}), encoding="utf-8")
        self.cli("--profile", profile_id, "revise-profile", changes, "--operation-id", "install-range-gap",
                 "--expected-revision", 1)
        draft = self.cli("--profile", profile_id, "--revision", 2, "framing")
        approval = self.bind(draft["run_id"])
        order = self.cli("order", "--approval", approval["run_id"])
        args = ("study", order["run_id"], "--dataset-id", "synthetic-range-gap")
        blocked = self.cli(*args, success=False)
        self.assertIn("Record a dataset split", blocked["output"]["error"])
        self.assertNotIn("rows", self.journal.get(blocked["run_id"])["input"])
        split = self.cli("split-dataset", "synthetic-range-gap", "--training-through", "2026-06-04")
        self.assertEqual(split["partitions"]["training"]["session_count"], 4)
        self.assertNotIn("holdout", split["partitions"])
        self.assertEqual(split["holdout_seal"], "sealed")
        self.assertNotIn(b"2026-06-05", (self.state / "journal.sqlite3").read_bytes())
        with patch("kit.datasets.snapshot", side_effect=AssertionError("study reopened the raw snapshot")):
            training = self.cli(*args)
            early = self.cli(*args, "--partition", "holdout", success=False)
            self.assertIn("Freeze", early["output"]["error"])
            receipt = self.cli("freeze-training", training["run_id"])
            self.assertEqual(receipt, self.cli("freeze-training", training["run_id"]))
            holdout = self.cli(*args, "--partition", "holdout")
        train_event, = training["output"]["events"]
        self.assertEqual((train_event["session"], train_event["boundary"]), ("2026-06-03", "102"))
        self.assertEqual(train_event["observed_sessions"], 2)
        self.assertIsNone(train_event["fill_session"])
        self.assertIsNone(training["output"]["fill_rates"]["5"]["rate"])
        self.assertIsNone(training["output"]["fill_rates"]["20"]["rate"])
        self.assertEqual(holdout["output"]["reference_session"], "2026-06-04")
        first, second = holdout["output"]["events"]
        self.assertEqual((first["session"], first["prior_session"], first["boundary"], first["fill_session"]),
                         ("2026-06-05", "2026-06-04", "105", 1))
        self.assertEqual(second["session"], "2026-06-08")
        self.assertEqual(holdout["output"]["training_run_id"], training["run_id"])
        revealed = self.cli("split-dataset", "synthetic-range-gap", "--training-through", "2026-06-04")
        self.assertEqual(revealed["partitions"]["holdout"]["session_count"], 2)
        again = self.cli(*args)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            status = main(["--state", str(self.state), "--trace", "off", "freeze-training", again["run_id"]])
        self.assertEqual(status, 1)
        self.assertIn("already frozen", err.getvalue())
        tampered = dict(training["output"])
        tampered["reference_session"] = "tampered"
        with self.journal.db:
            self.journal.db.execute("UPDATE runs SET output=? WHERE id=?",
                                    (json.dumps(tampered), training["run_id"]))
        blocked = self.cli(*args, "--partition", "holdout", success=False)
        self.assertIn("no longer matches", blocked["output"]["error"])

    def test_range_gap_full_follow_up_and_strict_down_threshold(self):
        def rows(bars):
            return [{"date": str(date(2026, 1, 1) + timedelta(days=i)), "open": opening, "high": high, "low": low}
                    for i, (opening, high, low) in enumerate(bars)]

        order = {"analysis_method": {"session_column": "date"}, "question": "Fill rates?", "unit": "fraction"}
        strict = rows([(101, 102, 100), ("99.70", 100, 98)])
        self.assertEqual(evaluate_range_gap(order, strict)["events"], [])
        sample = rows([(99, 100, 98)] + [(104, 105, 103)] * 4 + [(104, 105, 100)] + [(104, 105, 103)] * 15)
        result = evaluate_range_gap(order, sample)
        event, = result["events"]
        self.assertEqual(event["fill_session"], 5)
        self.assertEqual({key: metric["rate"] for key, metric in result["fill_rates"].items()},
                         {"1": "0", "5": "1", "20": "1"})

    def test_fit_is_called_only_on_training_and_holdout_reuses_parameters(self):
        brief = {"benchmark": {"kind": "zero"}, "metric": "Example"}
        method = {"module": "example", "benchmark": brief["benchmark"], "measure": "Example", "required_inputs": ["x"]}
        order = {"approved": brief, "brief_sha256": digest(brief), "analysis_method": method}
        recipe = Mock()
        recipe.fit.return_value = {"center": 10}
        recipe.evaluate.side_effect = lambda order, rows, params: {"center": params["center"], "x": rows[0]["x"]}
        with patch("kit.study.importlib.import_module", return_value=recipe):
            training = study.analyze(order, [{"x": 10}])
            holdout = study.analyze(order, [{"x": 50}], partition="holdout",
                                    fitted_parameters=training["fitted_parameters"])
        recipe.fit.assert_called_once_with(order, [{"x": 10}])
        self.assertEqual((holdout["center"], holdout["x"]), (10, 50))

    def test_execution_requires_approval_of_the_exact_draft(self):
        draft = self.cli("framing", self.ex / "index-request.json")
        rejected = self.cli("order", "--approval", draft["run_id"], success=False)
        self.assertIn("approve", rejected["output"]["error"])
        approved = self.bind(draft["run_id"])
        self.assertNotIn("certificate", approved["output"])
        order = self.cli("order", "--approval", approved["run_id"])
        self.cli("split-dataset", "synthetic-index-events", "--training-through", datasets.DEMO_CUTOFF)
        self.cli("study", order["run_id"], "--dataset-id", "synthetic-index-events")

        # Previously recorded approvals remain usable as ordinary approval records.
        historical = {**approved["output"], "certificate": {"reviewer": "Old reviewer", "signature": "historical"}}
        with self.journal.db:
            self.journal.db.execute("UPDATE runs SET output=? WHERE id=?",
                                    (json.dumps(historical), approved["run_id"]))
        self.assertEqual(self.cli("show", approved["run_id"])["output"], historical)
        self.cli("study", order["run_id"], "--dataset-id", "synthetic-index-events")

        changed = dict(draft["output"])
        changed["brief"]["question"] += " Include another cohort."
        changed["brief_sha256"] = digest(changed["brief"])
        with self.journal.db:
            self.journal.db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(changed), draft["run_id"]))
        for args in (("order", "--approval", approved["run_id"]),
                     ("study", order["run_id"], "--dataset-id", "synthetic-index-events")):
            rejected = self.cli(*args, success=False)
            self.assertIn("hash", rejected["output"]["error"])
        rejected = self.terminal_bind(draft["run_id"])
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("profile snapshot", rejected.stderr + rejected.stdout)

    def test_approval_cannot_be_reused_for_another_draft(self):
        draft = self.cli("framing", self.ex / "index-request.json")
        other = self.cli("framing", self.ex / "index-request.json")
        request = self.cli("approval-request", draft["run_id"])
        approved = approval.record(request, request["brief_sha256"], FIXTURE_REVIEWER)
        with self.assertRaisesRegex(ValueError, "hash|exact reviewed draft"):
            approval.validate(self.cli("approval-request", other["run_id"]), approved)

    def assert_failed_input(self, failed, parent, argument, value, trace_start=None):
        self.assertEqual(failed["status"], "failed")
        run_id = failed["run_id"]
        stored = self.journal.get(run_id)
        self.assertEqual((stored["status"], stored["parent"]), ("failed", parent))
        self.assertEqual(stored["input"]["arguments"][argument], str(value))
        self.assertTrue(set(stored["input"]) <= {"arguments", "config", "profile"})
        events = {event["kind"]: event["details"] for event in self.journal.entries(run_id)}
        self.assertEqual(events["eval"]["verdict"], "provisional_fail")
        self.assertEqual(events["issue"]["status"], "open")
        if trace_start is not None:
            trace_start.assert_called_once_with(run_id, stored["input"], parent)

    def test_pre_split_csv_schema_validation(self):
        for row in ("x,y,z,", "x,y"):
            with self.subTest(row=row), self.assertRaisesRegex(ValueError, "line 2.*column count"):
                datasets.read_csv(f"a,b,c\n{row}\n".encode(), "candidate")
        self.assertEqual(datasets.read_csv(b"a,b,c\nx,y,\n", "candidate"),
                         (["a", "b", "c"], [{"a": "x", "b": "y", "c": ""}]))
        with self.assertRaisesRegex(csv.Error, "field larger than field limit"):
            datasets.read_csv(("a\n" + "x" * (csv.field_size_limit() + 1)).encode(), "candidate")

    def test_nonfinite_json_is_rejected_in_cli_input_and_configuration(self):
        parent = self.cli("discovery", self.ex / "packet.json", "--fixture",
                          self.ex / "discovery-replay.json")["run_id"]
        path = self.state / "nonfinite.json"
        for token in ("NaN", "Infinity", "-Infinity", "1e400"):
            with self.subTest(token=token):
                path.write_text(f'{{"question": "Clarify", "nested": [{token}]}}', encoding="utf-8")
                with patch("run.Trace.start") as start:
                    failed = self.cli("framing", path, "--from-run", parent, "--candidate", "lead", success=False)
                self.assertIn("Non-finite JSON number", failed["output"]["error"])
                self.assert_failed_input(failed, parent, "request", path, start)

        request = self.ex / "index-request.json"
        for option in ("--config", "--profile"):
            with self.subTest(option=option), patch("run.Trace.start") as start:
                failed = self.cli(option, path, "framing", request, "--from-run", parent,
                                  "--candidate", "lead", success=False)
                self.assertEqual(failed["output"]["type"], "configuration")
                self.assertIn("Non-finite JSON number", failed["output"]["error"])
                self.assert_failed_input(failed, parent, "request", request)
                start.assert_not_called()

    def test_unserializable_cli_payload_finalizes_with_safe_arguments(self):
        with patch("run.Trace.start") as start:
            failed = self.cli("engineering", "--repo", self.state, "--ticket", "Example",
                              "--file", "example.py", "--check", '["python", 1e400]', success=False)
        self.assert_failed_input(failed, None, "ticket", "Example", start)
        self.assertNotIn("check", self.journal.get(failed["run_id"])["input"]["arguments"])

    def test_clarification_and_source_cutoff(self):
        inp = self.state / "input.json"
        inp.write_text('{"question": "What happened?"}')
        draft = self.cli("framing", inp)
        self.assertEqual(draft["output"]["readiness"], "clarify")
        failed = self.terminal_bind(draft["run_id"])
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("open questions", failed.stderr + failed.stdout)
        packet = read(self.ex / "packet.json")
        packet["as_of"] = "2026-06-01"
        inp.write_text(json.dumps(packet))
        failed = self.cli("discovery", inp, "--fixture", self.ex / "discovery-replay.json", success=False)
        self.assertIn("cutoff", failed["output"]["error"])

    def test_evidence_label_is_required_and_not_relabeled(self):
        snapshot = self.state / "observations.csv"
        snapshot.write_bytes((self.ex / "index-events-split.csv").read_bytes())
        base = {"kind": "observations", "source": "Operator panel", "version": "1",
                "path": snapshot.name, "sha256": sha256(snapshot.read_bytes()).hexdigest()}
        registry = self.state / "datasets.json"

        def load(entry):
            registry.write_text(json.dumps({"panel": entry}), encoding="utf-8")
            with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(registry)}):
                return datasets.registry(ROOT)

        for label in ("synthetic", "operator_registered", "live"):
            catalog = load({**base, "evidence": label})
            self.assertEqual(catalog["panel"]["evidence"], label)
        for entry in (base, {**base, "evidence": "operator"}, {**base, "evidence": ""}):
            with self.assertRaisesRegex(ValueError, "Set evidence to one of: synthetic, operator_registered, live"):
                load(entry)
        catalog = load({**base, "evidence": "live"})
        recorded = datasets.split(self.journal, catalog, "panel", "date", "2026-06-04")
        self.assertEqual(recorded["source"]["evidence"], "live")
        self.assertNotIn("holdout", recorded["partitions"])
        self.assertNotIn(b"weight-holdout", (self.state / "journal.sqlite3").read_bytes())
        with self.assertRaisesRegex(ValueError, "sealed until training"):
            datasets.reveal_holdout(self.journal, "panel")

    def test_benchmark_rule_is_bound_from_approval_through_study(self):
        request = read(self.ex / "index-request.json")
        request.update(question="How did one-month ATM implied volatility change relative to zero?",
                       benchmark={"kind": "zero"})
        path = self.state / "request.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        draft = self.cli("framing", path)
        approval = self.bind(draft["run_id"])
        self.assertEqual(approval["output"]["brief"]["benchmark"], {"kind": "zero"})
        mismatch = self.cli("order", "--approval", approval["run_id"], success=False)
        self.assertIn("approved benchmark", mismatch["output"]["error"])

        desk = read(ROOT / "profiles/index-options.json")
        recipe = read(ROOT / "recipes/index-options.json")
        recipe.update(benchmark={"kind": "zero"}, method="Compute each change relative to zero.")
        recipe["required_inputs"].remove("control_iv_change")
        desk["recipe"] = recipe
        profile = self.state / "profile.json"
        profile.write_text(json.dumps(desk), encoding="utf-8")
        draft = self.cli("--profile", profile, "framing", path)
        approval = self.bind(draft["run_id"])
        order = self.cli("--profile", profile, "order", "--approval", approval["run_id"])
        self.cli("split-dataset", "synthetic-index-events", "--training-through", datasets.DEMO_CUTOFF)
        result = self.cli("--profile", profile, "study", order["run_id"], "--dataset-id", "synthetic-index-events")
        self.assertEqual(result["output"]["mean_excess_change"], "-0.175")
        # A historical or inconsistent order must also fail at the Study entry point.
        order_output = order["output"]
        order_output["analysis_method"]["benchmark"] = read(ROOT / "recipes/index-options.json")["benchmark"]
        with self.journal.db:
            self.journal.db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(order_output), order["run_id"]))
        mismatch = self.cli("--profile", profile, "study", order["run_id"], "--dataset-id", "synthetic-index-events",
                            success=False)
        self.assertIn("recorded approval", mismatch["output"]["error"])

    def test_unbound_benchmarks_require_new_framing(self):
        desk = read(ROOT / "profiles/index-options.json")
        desk["recipe"] = read(ROOT / "recipes/index-options.json")
        request = read(self.ex / "index-request.json")
        for rule in (None, "zero or matched control", {"kind": "matched_control", "name": "matched sample"},
                     {"kind": "other"}):
            with self.subTest(rule=rule):
                draft = research.frame({**request, "benchmark": rule}, desk, None)
                self.assertEqual(draft["readiness"], "clarify")
        brief = research.frame(request, desk, None)["brief"]
        brief["benchmark"] = "Matched non-event change"
        old = {"brief": brief, "brief_sha256": digest(brief), "readiness": "review", "decision": "approve"}
        with self.assertRaisesRegex(ValueError, "explicit benchmark"):
            research.approve(old, old["brief_sha256"], "test")
        with self.assertRaisesRegex(ValueError, "explicit benchmark"):
            research.work_order(old, desk)

    def test_live_framing_requires_cold_review_and_researcher_evidence(self):
        desk = read(ROOT / "profiles/index-options.json")
        desk["recipe"] = read(ROOT / "recipes/index-options.json")
        request = read(self.ex / "index-request.json")
        ready = {"readiness": "ready", "checks": dict.fromkeys(research.RUBRIC, True), "questions": []}
        selected = {"idea": {"source_text": "Weights were published on 2026-07-12."}, "as_of": "2026-07-12"}

        def frame(spec, draft, review=ready):
            trace = Mock()
            trace.generate.side_effect = [{**draft, "open_questions": []}, review]
            with patch("kit.research.provider"):
                result = research.frame(spec, desk, trace, selected, live=True)
            calls = trace.generate.call_args_list
            self.assertEqual(calls[0].args[1], "frame")
            if len(calls) == 2:
                self.assertEqual(calls[1].args[1], "review")
                self.assertEqual(set(calls[1].args[3]), {"request", "desk", "brief"})
            return result, len(calls)

        result, calls = frame(request, request)
        self.assertEqual((result["readiness"], calls), ("review", 2))
        no_window = {key: value for key, value in request.items() if key != "window"}
        dated = {**request, "window": "On 2026-07-12"}
        result, calls = frame(no_window, dated)
        self.assertEqual((result["readiness"], calls), ("clarify", 1))
        self.assertTrue(any("2026-07-12" in question for question in result["brief"]["open_questions"]))
        for spec in (dated, {**no_window, "clarifications": ["Use 2026-07-12."]}):
            result, calls = frame(spec, dated)
            self.assertEqual((result["readiness"], calls), ("review", 2))
        finding = {**request, "test": "Implied volatility fell by 1 point."}
        result, calls = frame(request, finding)
        self.assertEqual((result["readiness"], calls), ("clarify", 1))
        result, calls = frame({**request, "benchmark": None}, request)
        self.assertEqual((result["readiness"], calls), ("clarify", 1))
        result, calls = frame({**request, "benchmark": {"kind": "zero"}}, request)
        self.assertEqual((result["readiness"], calls), ("clarify", 1))
        concern = {**ready, "readiness": "clarify", "questions": ["Use zero or a matched control?"],
                   "checks": dict(ready["checks"], intent_preservation=False)}
        result, calls = frame(request, request, concern)
        self.assertEqual((result["readiness"], calls), ("clarify", 2))
        self.assertEqual(result["brief"]["open_questions"], concern["questions"])
        with self.assertRaisesRegex(ValueError, "unresolved brief ready"):
            frame(request, request, {**concern, "readiness": "ready"})

    def test_null_live_brief_fields_clarify_and_other_types_still_fail(self):
        desk = read(ROOT / "profiles/index-options.json")
        desk["recipe"] = read(ROOT / "recipes/index-options.json")
        request = read(self.ex / "index-request.json")
        request.pop("window")
        trace = Mock()
        trace.generate.return_value = {**request, "window": None, "open_questions": []}
        with patch("kit.research.provider"):
            result = research.frame(request, desk, trace, live=True)
            self.assertEqual(result["readiness"], "clarify")
            self.assertEqual(result["brief"]["window"], "")
            self.assertEqual(result["brief"]["open_questions"], ["Specify window."])
            self.assertEqual([call.args[1] for call in trace.generate.call_args_list], ["frame"])
            self.assertEqual(result["brief_sha256"], digest(result["brief"]))
            for value in (False, 0, [], {}):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "must contain text"):
                    trace.generate.return_value["window"] = value
                    research.frame(request, desk, trace, live=True)
        with self.assertRaisesRegex(ValueError, "must contain text"):
            research.frame({**request, "window": None}, desk, trace)

    def test_engineering_checks_only_selected_patch_and_preserves_new_files(self):
        repo = self.state / "repo"
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

        git("init", "-q")
        for name in ("left.txt", "right.txt"):
            (repo / name).write_bytes(b"base\n")
        git("add", ".")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "Engineering fixture")
        for name in ("left.txt", "right.txt"):
            (repo / name).write_bytes(b"changed\n")
        empty = repo / "empty file.txt"
        unterminated = repo / "no-final-newline.txt"
        empty.touch()
        unterminated.write_bytes(b"one\r\ntwo")
        check = [sys.executable, "-c", "from pathlib import Path; "
                 "assert Path('left.txt').read_text() == Path('right.txt').read_text()"]
        args = ["engineering", "--repo", repo, "--ticket", "Fixture", "--file", "left.txt"]
        result = self.cli(*args, "--check", json.dumps(check), success=False)
        self.assertIn("check exited", result["output"]["error"])
        check[2] += ("; assert Path('empty file.txt').read_bytes() == b''"
                     "; assert Path('no-final-newline.txt').read_bytes() == b'one\\r\\ntwo'")
        result = self.cli(*args, "--file", "right.txt", "--file", empty.name,
                          "--file", unterminated.name, "--check", json.dumps(check))
        self.assertEqual(result["output"]["checks"], "passed")
        self.assertIn("No newline at end of file", result["output"]["patch"])
        self.assertEqual(unterminated.read_bytes(), b"one\r\ntwo")
        for name in (".ENV", ".Env.local", ".env"):
            with self.assertRaisesRegex(ValueError, "individual source files"):
                engineering.collect_change(repo, [name], check)
        env_example = repo / ".env.example"
        env_example.write_text("JARVIS_API_KEY=\n", encoding="utf-8")
        example_change = engineering.collect_change(repo, [".env.example"], check)
        self.assertIn(".env.example", example_change["files"])
        with patch.object(os, "environ", {**os.environ, "JARVIS_API_KEY": "leaked-secret-value"}):
            env_example.write_text("JARVIS_API_KEY=leaked-secret-value\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "credential"):
                engineering.collect_change(repo, [".env.example"], check)
        mutate = [sys.executable, "-c", f"from pathlib import Path; Path({str(repo / 'left.txt')!r}).write_text('new')"]
        change = engineering.collect_change(repo, ["left.txt"], mutate)
        with self.assertRaisesRegex(ValueError, "changed during verification"):
            engineering.verify_change(repo, change)

    def test_discovery_trial_records_native_submissions_and_rejected_citations(self):
        prompt = self.cli("trial-prompt", "discovery")
        replay = read(self.ex / "discovery-replay.json")
        answer = {key: replay[key] for key in ("lead", "challenge")}
        answer["case_sha256"] = prompt["case_sha256"]
        path = self.state / "answer.json"
        path.write_text(json.dumps(answer))
        with patch("kit.research.provider", side_effect=AssertionError("Unexpected model call")):
            for harness in ("codex", "claude-code", "cursor"):
                result = self.cli("trial-discovery", path, "--harness", harness, "--model", "test")
                stored = self.journal.get(result["run_id"])
                self.assertEqual(stored["input"]["answer"], answer)
                self.assertIn("harness-" + harness, stored["telemetry"]["tags"])
                self.assertEqual(stored["telemetry"]["generations"], [])
        answer["lead"]["source_ids"] = ["missing"]
        path.write_text(json.dumps(answer))
        bad = self.cli("trial-discovery", path, "--harness", "cursor", success=False)
        self.assertIn("citations", bad["output"]["error"])
        shown = self.cli("show", bad["run_id"])
        self.assertEqual(shown["trial"]["answer"], answer)
        self.cli("review", bad["run_id"], "--hash", shown["evidence_sha256"], "--decision", "verify",
                 "--reviewer", "test", "--note", "The citation is absent from the packet.")
        results = self.cli("trial-results")
        self.assertEqual(len(results), 4)
        self.assertEqual({item["case_sha256"] for item in results}, {prompt["case_sha256"]})
        self.assertEqual(results[-1]["human_review"]["decision"], "verify")
        self.assertEqual(results[-1]["verdict"], "provisional_fail")

    def test_study_trial_checks_answer_against_recipe_and_retains_failed_attempts(self):
        prompt = self.cli("trial-prompt", "study")
        answer = {"case_sha256": prompt["case_sha256"], "mean_excess_change": -0.275,
                  "cohort_means": {"publication": -0.85, "effective-close": 0.3},
                  "interpretation": "Opposite signs in the two cohorts.", "limitation": "Four observations."}
        path = self.state / "answer.json"
        args = ("trial-study", path, "--harness", "codex")
        path.write_text(json.dumps(answer))
        self.assertEqual(self.cli(*args)["status"], "ok")
        answer["mean_excess_change"] = -0.175
        path.write_text(json.dumps(answer))
        self.assertIn("overall", self.cli(*args, success=False)["output"]["error"])
        answer["case_sha256"] = "older-case"
        path.write_text(json.dumps(answer))
        self.assertIn("case_sha256", self.cli(*args, success=False)["output"]["error"])
        path.write_text("incomplete JSON")
        failed = self.cli(*args, success=False)
        self.assertEqual(self.cli("show", failed["run_id"])["trial"]["answer"], "incomplete JSON")
        self.assertEqual(len({item["run_id"] for item in self.cli("trial-results")}), 4)

    def test_reviewed_lesson_round_trip_across_clients_with_issued_prompts(self):
        baseline = self.cli("trial-prompt", "study")
        path = self.state / "submission.json"
        answer = {"case_sha256": baseline["case_sha256"], "mean_excess_change": -0.275,
                  "cohort_means": {"publication": -0.85, "effective-close": 0.3},
                  "interpretation": "Every event saw a decrease.", "limitation": "Four observations."}
        path.write_text(json.dumps(answer))
        source = self.cli("trial-study", path, "--harness", "codex")["run_id"]
        shown = self.cli("show", source)
        instruction = "Describe the sign of the adjusted mean separately for each cohort."
        criterion = "The interpretation names both directions and limits its conclusion to the sample."
        draft_args = ["draft-lesson", source, "--instruction", instruction, "--criterion", criterion]
        self.cli(*draft_args, "--review", 0, success=False)
        self.cli("review", source, "--hash", shown["evidence_sha256"], "--decision", "reject",
                 "--reviewer", "fixture reviewer", "--note", "The positive cohort contradicts the interpretation.")
        review_id = self.cli("show", source)["human_reviews"][0]["event_id"]
        draft = self.cli(*draft_args, "--review", review_id)
        self.assertEqual(draft["lesson_id"], self.cli(*draft_args, "--review", review_id)["lesson_id"])
        self.assertEqual(draft["evidence_sha256"], shown["evidence_sha256"])
        self.assertEqual(draft["review_id"], review_id)
        lesson_id = draft["lesson_id"]
        prompt_args = ["trial-prompt", "study", "--case", "holdout"]
        self.cli(*prompt_args, "--lesson", lesson_id, success=False)
        approve = ["approve-lesson", lesson_id, "--reviewer", "fixture reviewer", "--hash"]
        self.cli(*approve, "stale-hash", success=False)
        self.cli(*approve, draft["draft_sha256"])
        self.cli("trial-prompt", "discovery", "--lesson", lesson_id, success=False)
        control = self.cli(*prompt_args)
        treatment = self.cli(*prompt_args, "--lesson", lesson_id)
        self.assertEqual(treatment["case_sha256"], control["case_sha256"])
        self.assertNotEqual(treatment["prompt_sha256"], control["prompt_sha256"])
        self.assertEqual(treatment["lesson"], {"lesson_id": lesson_id, "instruction": instruction})
        self.assertNotIn(criterion, json.dumps(treatment))
        self.assertNotIn(source, json.dumps(treatment))
        self.assertEqual(self.cli("trial-prompt", "study"), baseline)

        answer.update(case_sha256=control["case_sha256"], mean_excess_change="0.1",
                      cohort_means={"auction-announcement": 0.8, "auction-completion": -0.6})
        adopt = ["adopt-lesson", lesson_id, "--reviewer", "fixture reviewer",
                 "--note", "Both paired explanations meet the stated criterion with the lesson."]
        with patch("kit.trials.case_prompt", side_effect=AssertionError("Must grade the prompt actually issued")):
            # A copied answer to the control cannot pass as a treatment answer.
            answer["prompt_sha256"] = control["prompt_sha256"]
            path.write_text(json.dumps(answer))
            bad = self.cli("trial-study", path, "--prompt", treatment["prompt_sha256"],
                           "--harness", "claude-code", success=False)
            self.assertIn("prompt_sha256", bad["output"]["error"])
            for harness in ("codex", "cursor"):
                pairs = []
                for prompt in (control, treatment):
                    answer["prompt_sha256"] = prompt["prompt_sha256"]
                    answer["interpretation"] = ("The overall mean was positive." if prompt == control else
                        "In this panel the adjusted mean was positive at announcement and negative at completion.")
                    path.write_text(json.dumps(answer))
                    run = self.cli("trial-study", path, "--prompt", prompt["prompt_sha256"],
                                   "--harness", harness, "--model", "fixture")
                    self.assertEqual(self.cli("show", run["run_id"])["trial"]["case"], prompt)
                    pairs.append(run["run_id"])
                adopt.extend(["--pair", *pairs])
                if harness == "codex":
                    self.cli(*adopt, success=False)
        adopted = self.cli(*adopt)
        self.assertEqual(adopted["adoption"], self.cli("show-lesson", lesson_id)["adoption"])
        self.assertEqual({p["harness"] for p in adopted["adoption"]["pairs"]}, {"codex", "cursor"})
        self.assertEqual(self.cli("trial-results")[-1]["prompt_sha256"], treatment["prompt_sha256"])
        self.assertEqual(self.cli("trial-results")[-1]["lesson_id"], lesson_id)

    def test_discovery_holdout_uses_its_own_sources_and_requires_its_receipt(self):
        task = self.cli("trial-prompt", "discovery", "--case", "holdout")
        replay = read(self.ex / "discovery-replay.json")
        answer = {"case_sha256": task["case_sha256"], "prompt_sha256": task["prompt_sha256"],
                  "lead": replay["lead"], "challenge": {"assessment": "Fixture assessment", "alternative": None}}
        args = ["trial-discovery", self.state / "answer.json", "--prompt", task["prompt_sha256"], "--harness", "cursor"]
        answer["lead"]["source_ids"] = ["does-not-exist"]
        args[1].write_text(json.dumps(answer))
        self.assertIn("citations", self.cli(*args, success=False)["output"]["error"])
        answer["lead"]["source_ids"] = [task["packet"]["sources"][0]["id"]]
        args[1].write_text(json.dumps(answer))
        self.assertEqual(self.cli(*args)["status"], "ok")

    def test_project_override_is_atomic(self):
        env = {"LANGFUSE_PUBLIC_KEY":"global-pub", "LANGFUSE_SECRET_KEY":"global-sec", "LANGFUSE_BASE_URL":"https://example.invalid"}
        with patch.object(os, "environ", env):
            self.assertEqual(credentials("TEAM_LANGFUSE")["public_key"], "global-pub")
            os.environ["TEAM_LANGFUSE_PUBLIC_KEY"] = "scoped-pub"
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                credentials("TEAM_LANGFUSE")
            os.environ.update(TEAM_LANGFUSE_SECRET_KEY="scoped-sec", TEAM_LANGFUSE_BASE_URL="https://team.invalid")
            self.assertEqual(credentials("TEAM_LANGFUSE")["base_url"], "https://team.invalid")
            self.assertEqual(credentials("OTHER_LANGFUSE")["base_url"], "https://example.invalid")

    def test_trace_readback_rejects_wrong_factory_and_missing_tags(self):
        info = {"name":"jarvis.study.order", "root_id":"root", "environment":"development", "tags":["study"], "generations":[]}
        run = {"factory":"study","id":"run","input":{"a":1},"output":{"b":2},"telemetry":info}
        checks = {"verdict":"provisional_pass"}
        root = {"name":info["name"],"traceName":info["name"],"id":"root","sessionId":"run","metadata":{"factory":"study"},
                "tags":["study"],"environment":"development","input":run["input"],"output":run["output"]}
        rows = [root,{"name":"eval.contract","sessionId":"run","parentObservationId":"root","output":checks}]
        self.assertTrue(matches(rows,run,checks))
        root["tags"] = ["discovery"]
        self.assertFalse(matches(rows,run,checks))
        root.update(tags=["study"], metadata={"factory":"framing"})
        self.assertFalse(matches(rows,run,checks))

    def test_model_provider_agnostic_transport_and_redaction(self):
        self.assertEqual(normalize_url("https://api.openai.com/v1"), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(normalize_url("https://api.openai.com/v1/"), "https://api.openai.com/v1/chat/completions")
        self.assertEqual(normalize_url("  http://localhost:11434/v1/chat/completions/ "),
                         "http://localhost:11434/v1/chat/completions")
        for invalid_url in ("", "not-a-url", "file:///tmp/x", "ftp://example.invalid/v1",
                            "https://api.openai.com/v1?x=1", "https://api.openai.com/v1#frag"):
            with self.subTest(invalid_url=invalid_url):
                with self.assertRaisesRegex(ValueError, "http or https URL"):
                    normalize_url(invalid_url)

        captured = []

        def fake_opener(request, timeout):
            captured.append(request)
            return io.BytesIO(json.dumps({
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"ok": True})}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            }).encode("utf-8"))

        generic = ModelProvider("sk-generic-secret", "gpt-custom", url="https://example.invalid/v1/", opener=fake_opener)
        out = generic.complete("lead", "sys", {"x": 1}, {"ok": "bool"})
        self.assertEqual(out, {"ok": True})
        self.assertEqual(generic.last_usage, {"input": 11, "output": 7, "total": 18})
        self.assertEqual(captured[-1].full_url, "https://example.invalid/v1/chat/completions")
        self.assertEqual(captured[-1].get_header("Authorization"), "Bearer sk-generic-secret")
        generic_body = json.loads(captured[-1].data)
        self.assertEqual(generic_body["model"], "gpt-custom")
        self.assertEqual(generic_body["response_format"], {"type": "json_object"})
        self.assertNotIn("thinking", generic_body)

        # Keyless localhost provider omits Authorization header.
        local = ModelProvider("", "llama3", url="http://localhost:11434/v1", opener=fake_opener)
        local.complete("lead", "sys", {"x": 1}, {"ok": "bool"})
        self.assertEqual(captured[-1].full_url, "http://localhost:11434/v1/chat/completions")
        self.assertIsNone(captured[-1].get_header("Authorization"))

        # DeepSeekProvider subclass preserves endpoint, thinking field, and DeepSeek error prefix.
        ds = DeepSeekProvider("sk-ds", "deepseek-flash", opener=fake_opener)
        ds.complete("lead", "sys", {"x": 1}, {"ok": "bool"})
        self.assertEqual(captured[-1].full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(json.loads(captured[-1].data)["thinking"], {"type": "disabled"})

        def bad_opener(request, timeout):
            return io.BytesIO(b"not-json")

        with self.assertRaisesRegex(ProviderError, "^Model returned malformed JSON"):
            ModelProvider("sk-x", "m", opener=bad_opener).complete("lead", "s", {}, {})
        with self.assertRaisesRegex(ProviderError, "^DeepSeek returned malformed JSON"):
            DeepSeekProvider("sk-x", "m", opener=bad_opener).complete("lead", "s", {}, {})

        # research.provider() selection rules: localhost keyless, remote requires key, model required, legacy fallback.
        with patch.object(os, "environ", {"JARVIS_API_BASE_URL": "http://127.0.0.1:8000/v1", "JARVIS_MODEL": "local-m"}):
            p = research.provider()
            self.assertIsInstance(p, ModelProvider)
            self.assertNotIsInstance(p, DeepSeekProvider)
            self.assertEqual(p.url, "http://127.0.0.1:8000/v1/chat/completions")
        with patch.object(os, "environ", {"JARVIS_API_BASE_URL": "https://api.example.invalid/v1", "JARVIS_MODEL": "m"}):
            with self.assertRaisesRegex(ValueError, "JARVIS_API_KEY"):
                research.provider()
        with patch.object(os, "environ", {"JARVIS_API_KEY": "sk-test"}):
            with self.assertRaisesRegex(ValueError, "JARVIS_MODEL"):
                research.provider()
        with patch.object(os, "environ", {"JARVIS_API_KEY": "sk-test", "JARVIS_MODEL": "m"}):
            p = research.provider()
            self.assertEqual(p.url, "https://api.openai.com/v1/chat/completions")
        with patch.object(os, "environ", {"DEEPSEEK_API_KEY": "sk-legacy"}):
            self.assertIsInstance(research.provider(), DeepSeekProvider)
        with patch.object(os, "environ", {}):
            with self.assertRaisesRegex(ValueError, "JARVIS_API_KEY"):
                research.provider()

        # clean() redacts JARVIS_API_KEY, DEEPSEEK_API_KEY, and *_API_KEY / *_PUBLIC_KEY / *_SECRET_KEY.
        with patch.object(os, "environ", {
            "JARVIS_API_KEY": "secret-jarvis-1",
            "CUSTOM_API_KEY": "secret-custom-2",
            "DEEPSEEK_API_KEY": "secret-ds-3",
        }):
            redacted = clean({"a": "secret-jarvis-1", "b": ["secret-custom-2", "secret-ds-3"]})
            self.assertEqual(redacted, {"a": "[REDACTED]", "b": ["[REDACTED]", "[REDACTED]"]})

    def test_export_copies_skills_and_no_local_state(self):
        dest = self.state / "exported-desk"
        export_starter(dest)
        skills = sorted(p.parent.name for p in (dest / ".agents/skills").glob("*/SKILL.md"))
        self.assertEqual(skills, ["analysis-recipe", "engineering", "idea-discovery", "jarvis-create-profile", "jarvis-create-topic", "jarvis-start", "outsmart", "research-framing", "study"])
        self.assertTrue((dest / "export.py").is_file())
        self.assertFalse((dest / "var").exists())


if __name__ == "__main__":
    unittest.main()

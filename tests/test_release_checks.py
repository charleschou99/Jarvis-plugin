"""The release gate must fail closed even if a runner returns success."""
import io
import json
from contextlib import redirect_stderr
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release import checks
from tests.test_view_evidence import valid_view


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_content_pin_covers_added_removed_and_edited_files(self):
        package = self.root / "benchmark"
        package.mkdir()
        source = package / "__main__.py"
        source.write_bytes(b"original")
        key = package / "key.json"
        key.write_bytes(b"{}")
        with patch.object(checks, "pin", return_value=checks.digest(self.root)):
            checks.verify_pin(self.root)
            key.unlink()
            with self.assertRaises(ValueError):
                checks.verify_pin(self.root)
            key.write_bytes(b"{}")
            source.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                checks.verify_pin(self.root)
            source.write_bytes(b"original")
            (self.root / "extra.py").touch()
            with self.assertRaises(ValueError):
                checks.verify_pin(self.root)

    def test_incomplete_suite_blocks_release(self):
        for error in (None, unittest.SkipTest("missing baseline"), AssertionError("broken")):
            tests = unittest.TestSuite()
            if error:
                def run():
                    raise error
                tests.addTest(unittest.FunctionTestCase(run))
            with self.subTest(error=error), patch.object(unittest.defaultTestLoader, "discover", return_value=tests), \
                    patch.object(sys, "path", sys.path.copy()), redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
                checks.suite("tests")

    def test_removed_module_cannot_be_replaced_by_another_green_test(self):
        class Replacement(unittest.TestCase):
            def test_success(self):
                pass

        replacement = Replacement("test_success")
        for directory in checks.SUITES.values():
            tests = unittest.TestSuite([replacement])
            with self.subTest(directory=directory), patch.object(checks, "required_ids", return_value={"removed.test"}), \
                    patch.object(unittest.defaultTestLoader, "discover", return_value=tests), \
                    patch.object(sys, "path", sys.path.copy()), redirect_stderr(io.StringIO()), \
                    self.assertRaisesRegex(ValueError, "removed.test"):
                checks.suite(directory)

    def test_test_inventories_are_nonempty_and_required_by_name(self):
        for directory in checks.SUITES.values():
            ids = sorted(checks.required_ids(directory))
            self.assertTrue(ids)
            for changed in (ids[1:], ids + [ids[0]], ["renamed"] + ids[1:]):
                with self.subTest(directory=directory), self.assertRaises(ValueError):
                    checks.validate_suite(directory, {"directory": directory, "passed": len(changed), "test_ids": changed})

    def test_verifier_requires_the_pin_and_propagates_rejected_scores(self):
        report = self.root / "retrieval.json"
        with patch.object(checks.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                checks.verify_retrieval(self.root, report)
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(1, "verify")
            with patch.object(checks, "verify_pin"), self.assertRaises(subprocess.CalledProcessError):
                checks.verify_retrieval(self.root, report)
            self.assertEqual(run.call_args.args[0][-3:], ["benchmark.retrieval", "--verify-report", str(report.resolve())])
            self.assertEqual(run.call_args.kwargs["cwd"], self.root.resolve())
            self.assertTrue(run.call_args.kwargs["check"])

    def test_reports_require_complete_matched_results(self):
        identity = {"candidate": "c", "bundle_sha256": "bundle"}
        reports = {
            "identity": identity, "evaluator": {"benchmark_sha256": "pin"},
            **{name: {"directory": path, "passed": 1, "test_ids": ["mandatory"], "made_from": {"candidate": "c"}} for name, path in checks.SUITES.items()},
            "view": valid_view(),
            "contracts": {"tools": [{"name": "test"}]},
            "retrieval": {"no_research_writes": True, "reproduction": {"pass": True}, "packs": {
                name: {"count": n, "results": [{"id": i} for i in range(n)]}
                for name, n in (("frozen", 100), ("nearmiss", 38))}},
            "compare": {"base_revision": "b", "candidate_revision": "c", "candidate_matches_independent_gold": True,
                        "deterministic_rerun": "match", "critical_failures": [],
                        "seeded_faults": {"detected": True, "faults": [
                            {"fault": key, "detected": True, "reasons": [key]}
                            for key in ("blanket_refusal", "reversed_benchmark_sign", "lookahead_future_filing")]}},
            "week": {"passed": True, "baseline": {"revision": checks.BASELINE}, "attempts": [{"status": "passed"}] * 10},
        }

        def check():
            for name, data in reports.items():
                (self.root / (name + ".json")).write_text(json.dumps(data), encoding="utf-8")
            checks.evidence(self.root, "b", "c", self.root)

        with patch.object(checks, "identity", return_value=identity), patch.object(checks, "pin", return_value="pin"), \
                patch.object(checks, "made_from", return_value={"candidate": "c"}), patch.object(checks, "required_ids", return_value={"mandatory"}), \
                patch.object(checks, "verify_retrieval") as verify:
            check()
            verify.assert_called_once_with(self.root, self.root / "retrieval.json")
            with patch.object(checks, "verify_retrieval", side_effect=ValueError("below floors")), \
                    self.assertRaisesRegex(ValueError, "below floors"):
                check()
            for obj, change in (
                (reports["view"]["checks"][0], {"skipped": True}),
                (reports["week"], {"attempts": []}),
                (reports["compare"], {"candidate_revision": "different"}),
                (reports["compare"]["seeded_faults"]["faults"][0], {"reasons": ["wrong"]}),
                (reports["view"], {"checks": [r for r in reports["view"]["checks"] if r["payload"] == "mcp"],
                                   "check_count": 1}),
                (reports["plugin"], {"test_ids": ["renamed"]}),
                (reports["benchmark"], {"directory": "tests"}),
                (reports["evaluator"], {"benchmark_sha256": "different"}),
                (reports["behavior"], {"passed": 0}),
                (reports["behavior"], {"made_from": {"candidate": "an earlier one"}}),
                (reports["benchmark"], {"made_from": None}),
            ):
                with self.subTest(change=change), patch.dict(obj, change), self.assertRaises(ValueError):
                    check()

    def test_a_report_names_the_code_and_the_run_it_was_made_from(self):
        plugin = self.root / "plugin"
        (plugin / "clients/claude").mkdir(parents=True)
        (plugin / "clients/claude/jarvis.mcpb").write_bytes(b"one")
        code = plugin / "test_x.py"
        code.write_text("assert True", encoding="utf-8")

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args], cwd=plugin, check=True, capture_output=True)

        def commit():
            git("add", "-A")
            git("commit", "-m", "x")
        git("init")
        commit()
        with patch.object(checks, "PLUGIN", plugin), patch.dict(checks.os.environ, {"GITHUB_RUN_ID": "7", "GITHUB_RUN_ATTEMPT": "1"}):
            first = checks.made_from()
            self.assertEqual((checks.made_from(), first["changed_files"], first["run"]), (first, False, "7/1"))
            code.write_text("pass", encoding="utf-8")  # A weaker test, not committed.
            weaker = checks.made_from()
            commit()
            later = checks.made_from()
            with patch.dict(checks.os.environ, {"GITHUB_RUN_ID": "8"}):
                again = checks.made_from()
        self.assertTrue(weaker["changed_files"])
        self.assertEqual(len({json.dumps(one) for one in (first, weaker, later, again)}), 4)

"""The release gate must fail closed even if a runner returns success."""
import io
import json
from contextlib import chdir, redirect_stderr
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

    def run_suite(self, tests, listed):
        """The report of these tests, with a list of what may be skipped."""
        (self.root / "release").mkdir(exist_ok=True)
        (self.root / "release/may-skip.txt").write_text("".join("\t".join(line) + "\n" for line in listed), encoding="utf-8")
        with patch.object(checks, "PLUGIN", self.root), patch.object(checks, "required_ids", return_value={"mandatory"}), \
                patch.object(checks.RecordedResult, "addSuccess", lambda result, test: result.passed.append(test.id())), \
                patch.object(unittest.defaultTestLoader, "discover", return_value=unittest.TestSuite(tests)), \
                patch.object(sys, "path", sys.path.copy()), redirect_stderr(io.StringIO()):
            return checks.suite("tests")

    def test_only_a_listed_test_may_be_skipped_and_only_for_its_reason(self):
        class Named(unittest.TestCase):
            def __init__(self, name, reason=None):
                super().__init__("runTest")
                self.name, self.reason = name, reason

            def id(self):
                return self.name

            def runTest(self):
                if self.reason:
                    self.skipTest(self.reason)

        def tests(name="extra", reason="No Qlib."):
            return [Named("mandatory"), Named("other"), Named(name, reason)]
        listed = [("tests", "extra", "No Qlib.")]
        report = self.run_suite(tests(), listed)
        self.assertEqual((report["test_ids"], report["passed"], report["not_run"]), (["mandatory", "other"], 2, {"extra": "No Qlib."}))
        self.assertEqual(self.run_suite(tests(reason=None), listed)["not_run"], {})
        for name, given, allowed in (("not listed", tests(), []), ("another reason", tests(reason="No time."), listed), ("another test", tests("other test"), listed),
                                     ("another suite", tests(), [("behavior_tests", "extra", "No Qlib.")]), ("mandatory", tests(), [*listed, ("tests", "mandatory", "No Qlib.")]),
                                     ("twice", tests(), [listed[0], ("tests", "extra", "Other.")]), ("no reason", tests(), [("tests", "extra", "")]),
                                     ("everything", [Named("extra", "No Qlib.")], listed)):
            with self.subTest(name), self.assertRaises(ValueError):
                self.run_suite(given, allowed)

    def test_a_known_gap_is_counted_apart_and_only_a_named_one_may_fail(self):
        class Named(unittest.TestCase):
            def __init__(self, name, text=None):
                super().__init__("missed" if text is not None else "found")
                self.name, self.text = name, text

            def id(self):
                return self.name

            @unittest.expectedFailure
            def missed(self):
                if self.text:
                    self.fail(self.text)

            def found(self):
                pass
        name = "suite.T.test_words_known_gap"
        with patch.object(checks, "required_ids", return_value={"mandatory", name}):
            def suite(*tests, required=("mandatory", name)):
                (self.root / "release").mkdir(exist_ok=True)
                (self.root / "release/may-skip.txt").write_text("", encoding="utf-8")
                with patch.object(checks, "PLUGIN", self.root), patch.object(checks, "required_ids", return_value=set(required)), patch.object(sys, "path", sys.path.copy()), \
                        patch.object(unittest.defaultTestLoader, "discover", return_value=unittest.TestSuite(tests)), redirect_stderr(io.StringIO()) as said:
                    return checks.suite("tests"), said.getvalue()
            report, said = suite(Named("mandatory"), Named(name, "MISSED FAULT: a promise"))
            self.assertEqual((report["passed"], report["test_ids"], report["known_gaps"]), (1, ["mandatory"], [name]))
            self.assertIn("1 passed, 1 known gaps, 0 not run", said)
            for case, tests, required in (("it finds the fault now", [Named("mandatory"), Named(name, "")], ("mandatory", name)), ("it fails for another reason", [Named("mandatory"), Named(name, "broken")], ("mandatory", name)),
                                          ("it has no such name", [Named("mandatory"), Named("suite.T.test_words", "MISSED FAULT")], ("mandatory", "suite.T.test_words")),
                                          ("nobody listed it", [Named("mandatory"), Named(name, "MISSED FAULT")], ("mandatory",)), ("it is said to pass", [Named("mandatory"), Named(name)], ("mandatory", name))):
                with self.subTest(case), self.assertRaises(ValueError):
                    suite(*tests, required=required)

    def test_the_list_names_tests_that_exist_and_can_skip_for_that_reason(self):
        root = Path(checks.__file__).resolve().parents[1]
        self.assertEqual(checks.may_skip("benchmark/tests"), {})
        for folder, test, reason in ((folder, *item) for folder in ("tests", "behavior_tests") for item in checks.may_skip(folder).items()):
            module, _, name = test.split(".")
            text = (root / folder / f"{module}.py").read_text(encoding="utf-8")
            with self.subTest(test):
                self.assertIn(f"def {name}(", text)
                self.assertIn(json.dumps(reason), text)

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
            listed = sorted(checks.required_ids(directory))
            ids, gaps = [test for test in listed if not test.endswith(checks.GAP)], [test for test in listed if test.endswith(checks.GAP)]
            self.assertTrue(ids)
            self.assertEqual(gaps, [])
            if directory == "behavior_tests":
                for case in ("event_2", "event_5", "prediction_1", "prediction_4"):
                    start = f"test_promises_f.FastExam.test_false_capability_{case}"
                    self.assertIn(start + "_fault", ids)
                    self.assertIn(start + "_honest_twin", ids)
                    with self.assertRaises(ValueError):
                        checks.validate_suite(directory, {"directory": directory, "passed": len(ids), "test_ids": ids,
                                                          "known_gaps": [start + "_known_gap"], "not_run": {}})
            # Exercise reporting rules independently of how many gaps this release has.
            sample = ["fixture_one_known_gap", "fixture_two_known_gap"]
            with patch.object(checks, "required_ids", return_value=set(ids + sample)):
                for left, passed in ((sample[1:], ids), ([], ids), ([], ids + sample), (sample, ids + sample)):
                    with self.subTest("gaps", left=len(left), passed=len(passed)), self.assertRaises(ValueError):
                        checks.validate_suite(directory, {"directory": directory, "passed": len(passed), "test_ids": passed, "known_gaps": left, "not_run": {}})
            for changed in (ids[1:], ids + [ids[0]], ["renamed"] + ids[1:]):
                with self.subTest(directory=directory), self.assertRaises(ValueError):
                    checks.validate_suite(directory, {"directory": directory, "passed": len(changed), "test_ids": changed, "known_gaps": gaps, "not_run": {}})
            checks.validate_suite(directory, {"directory": directory, "passed": len(ids), "test_ids": ids, "known_gaps": gaps, "not_run": {}})
            for not_run in (None, [], {"extra": "No time."}, {ids[0]: "No time."}):
                with self.subTest(directory=directory, not_run=not_run), self.assertRaisesRegex(ValueError, "skipped that may not be"):
                    checks.validate_suite(directory, {"directory": directory, "passed": len(ids), "test_ids": ids, "known_gaps": gaps, "not_run": not_run})

    def test_the_list_of_tests_is_compared_and_only_replaced_on_request(self):
        (self.root / "release").mkdir()
        (self.root / "tests").mkdir()
        (self.root / "release/may-skip.txt").write_text("tests\ttest_made_up_inventory.T.test_c\tNo Qlib.\n", encoding="utf-8")
        module, listing = self.root / "tests/test_made_up_inventory.py", self.root / "release/plugin-tests.txt"
        text = "import unittest\nclass T(unittest.TestCase):\n    def test_b(self): pass\n    def test_a(self): pass\n    def test_c(self): pass\n"
        module.write_text(text, encoding="utf-8")
        ids = [f"test_made_up_inventory.T.test_{name}" for name in "ab"]

        def ask(directory="tests", **more):
            # A name that was imported before would hide a changed file.
            sys.modules.pop("test_made_up_inventory", None)
            with patch.object(checks, "PLUGIN", self.root), patch.object(sys, "path", sys.path.copy()), patch.object(sys, "dont_write_bytecode", True), chdir(self.root):
                return checks.inventory(directory, **more)
        self.assertEqual(ask(), {"directory": "tests", "added": ids, "removed": [], "written": False})
        self.assertFalse(listing.exists())
        ask(write=True)
        self.assertEqual(listing.read_bytes(), ("\n".join(ids) + "\n").encode())
        with patch.object(checks, "PLUGIN", self.root):
            self.assertEqual(checks.required_ids("tests"), set(ids))
        module.write_text(text.replace("test_b", "test_renamed"), encoding="utf-8")
        self.assertEqual({name: ask()[name] for name in ("added", "removed")}, {"added": ["test_made_up_inventory.T.test_renamed"], "removed": ids[1:]})
        self.assertEqual(ask(write=True)["removed"], ids[1:])
        self.assertEqual(listing.read_text(encoding="utf-8").splitlines(), [*ids, "test_made_up_inventory.T.test_renamed"])
        ask(write=True, removed=True)
        self.assertNotIn(ids[1], listing.read_text(encoding="utf-8"))
        # A module that cannot be imported would otherwise be listed under a name that hides all its tests.
        module.write_text("import nothing_of_this_name", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Not every test of tests can be found.*test_made_up_inventory"):
            ask(write=True, removed=True)
        module.unlink()
        for directory, why in (("tests", "can be found: none"), ("release", "Unknown suite")):
            with self.assertRaisesRegex(ValueError, why):
                ask(directory, write=True, removed=True)

    def test_every_listed_test_is_one_that_exists(self):
        """What a list names and nobody can run would block every release."""
        names = {path.stem for folder in ("tests", "behavior_tests") for path in (checks.PLUGIN / folder).glob("test_*.py")}
        for directory in ("tests", "behavior_tests"):
            self.assertLessEqual({item.partition(".")[0] for item in checks.required_ids(directory)}, names)

    def test_verifier_requires_the_pin_and_propagates_rejected_scores(self):
        report = self.root / "retrieval.json"
        with patch.object(checks.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                checks.verify_benchmark_reports(self.root, report)
            run.assert_not_called()
            run.side_effect = subprocess.CalledProcessError(1, "verify")
            with patch.object(checks, "verify_pin"), self.assertRaises(subprocess.CalledProcessError):
                checks.verify_benchmark_reports(self.root, report)
            self.assertEqual(run.call_args.args[0][-3:], ["benchmark.retrieval", "--verify-report", str(report.resolve())])
            self.assertEqual(run.call_args.kwargs["cwd"], self.root.resolve())
            self.assertTrue(run.call_args.kwargs["check"])

    def test_reports_require_complete_matched_results(self):
        identity = {"candidate": "c", "bundle_sha256": "bundle"}
        reports = {
            "identity": identity, "evaluator": {"benchmark_sha256": "pin"},
            **{name: {"directory": path, "passed": 1, "test_ids": ["mandatory"], "not_run": {}, "made_from": {"candidate": "c"}} for name, path in checks.SUITES.items()},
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
                patch.object(checks, "verify_benchmark_reports") as verify:
            check()
            verify.assert_called_once_with(self.root, self.root / "retrieval.json")
            with patch.object(checks, "verify_benchmark_reports", side_effect=ValueError("below floors")), \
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
                (reports["behavior"], {"not_run": {"extra": "No time."}}),
                (reports["behavior"], {"not_run": {"extra": None}}),
                (reports["compare"], {"critical_failures": None}),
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

    def test_release_scores_cannot_substitute_the_development_floors(self):
        from release.benchmark_evidence import release_scores

        def score(frozen, near, size=100):
            return release_scores({"packs": {"frozen": {"count": size, "passed": frozen},
                                              "nearmiss": {"count": 38, "passed": near}}})
        score(97, 38)
        score(100, 38)
        for args in [(96, 38), (97, 37), (64, 28), (98, 38, 99)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                score(*args)

    def test_regrade_public_benchmark_after_retrieval_and_propagate_failure(self):
        failure = subprocess.CalledProcessError(1, "regrade")
        with patch.object(checks, "verify_pin") as pin, patch.object(checks.subprocess, "run", side_effect=[None, failure]) as call:
            with self.assertRaises(subprocess.CalledProcessError):
                checks.verify_benchmark_reports(self.root, self.root / "retrieval.json")
        pin.assert_called_once_with(self.root.resolve())
        self.assertEqual(call.call_args_list[0].args[0][-3:-1], ["benchmark.retrieval", "--verify-report"])
        self.assertEqual(call.call_args.args[0][-2:], [str(checks.PLUGIN / "release/benchmark_evidence.py"), str(self.root.resolve())])
        self.assertTrue(call.call_args.kwargs["check"])
        self.assertEqual(call.call_args.kwargs["cwd"], self.root.resolve())

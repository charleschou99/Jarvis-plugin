"""Read-only feasibility context: framing review versus method execution."""
from copy import deepcopy
import json
import os
from hashlib import sha256
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from daily.feasibility import assess, summary
from kit import datasets, profiles
from kit.store import read


CAVEATS = (
    "Reviewable means the framed brief has no open questions. It is not an approval and does not mean the analysis method can run.",
    "The analysis method is not executed. Dataset entries are registry metadata only. They are not a fitness judgment. Snapshot bytes, splits, and partition contents are not read.",
    "Topic scope is not compared with the question.",
)
UNDECLARED_FIELDS = "The analysis method does not declare observation fields."
SUMMARY = ["reviewable", "method_ready", "blockers", "unresolved", "method_status"]
TOP = SUMMARY + ["profile", "framing", "method", "datasets", "host_context", "limitations"]
HOST_KEYS = ["topic_scope", "topic_rules"]
STATUSES = ("ready", "missing", "changed", "incompatible")
PROFILE_KEYS = [
    "profile_id", "revision", "profile_sha256", "topic_id", "topic_name", "question", "original_question",
]
FRAMING_KEYS = ["readiness", "open_questions", "brief_sha256"]
METHOD_KEYS = [
    "execution_readiness", "bound", "name", "module", "implementation_sha256", "installed_sha256",
    "required_inputs", "checks", "implementation_requirements", "unresolved", "metric", "measure",
    "benchmark", "method_benchmark", "session_column", "prior_session_reference",
]
DATASET_KEYS = ["available", "requirements", "registry", "data_fit", "data_fit_reason"]
REQUIREMENT_KEYS = [
    "observations_required", "observation_fields", "ledger_required", "marks_required",
    "ledger_and_marks_together", "session_column",
]
METADATA_KEYS = ["dataset_id", "kind", "source", "version", "sha256", "evidence"]


def bundled_metadata():
    catalog = datasets.registry(profiles.ROOT, bundled_only=True)
    rows = []
    for identifier in sorted(catalog):
        item = datasets.metadata(identifier, catalog[identifier])
        item.pop("path", None)
        rows.append({key: item[key] for key in METADATA_KEYS})
    return rows


class DailyFeasibilityTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self._env = patch.dict(os.environ, {}, clear=False)
        self._env.start()
        self.addCleanup(self._env.stop)
        os.environ.pop("JARVIS_DATASETS_FILE", None)
        self.equity = read(ROOT / "examples/equity-request.json")

    def tree(self):
        found = {}
        for path in self.state.rglob("*"):
            if path.is_file():
                found[path.relative_to(self.state).as_posix()] = path.read_bytes()
        return found

    def create(self, request, operation="idea"):
        return profiles.create_profile(self.state, "equity-events", request, operation)

    def assess(self, profile):
        result = assess(self.state, profile)
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(list(result), TOP)
        self.assertIsInstance(result["reviewable"], bool)
        self.assertIsInstance(result["method_ready"], bool)
        self.assertTrue(all(isinstance(item, str) and item for item in result["blockers"]))
        self.assertTrue(all(isinstance(item, str) and item for item in result["unresolved"]))
        self.assertIn(result["method_status"], STATUSES)
        self.assertEqual(result["method_ready"], result["method_status"] == "ready")
        self.assertEqual(result["unresolved"], result["method"]["unresolved"])
        self.assertEqual(list(result["profile"]), PROFILE_KEYS)
        self.assertEqual(list(result["framing"]), FRAMING_KEYS)
        self.assertEqual(list(result["method"]), METHOD_KEYS)
        self.assertEqual(list(result["datasets"]), DATASET_KEYS)
        self.assertEqual(list(result["datasets"]["requirements"]), REQUIREMENT_KEYS)
        self.assertEqual(result["limitations"][:3], list(CAVEATS))
        self.assertEqual(result["profile"]["profile_id"], profile["profile_id"])
        self.assertEqual(result["profile"]["revision"], profile["revision"])
        self.assertEqual(result["profile"]["profile_sha256"], profile["profile_sha256"])
        self.assertEqual(result["profile"]["topic_id"], profile["topic_id"])
        self.assertEqual(result["profile"]["question"], profile["research"]["question"])
        self.assertEqual(result["profile"]["original_question"], profile["original_question"])
        self.assertEqual(result["reviewable"], result["framing"]["readiness"] == "review")
        self.assertEqual(result["reviewable"], not result["framing"]["open_questions"])
        self.assertIn(result["framing"]["readiness"], ("review", "clarify"))
        self.assertEqual(result["method_ready"], result["method"]["execution_readiness"] == "ready")
        self.assertIn(
            result["method"]["execution_readiness"],
            ("ready", profiles.NEEDS_IMPLEMENTATION, profiles.IMPLEMENTATION_CHANGED),
        )
        expected = []
        if not result["reviewable"]:
            expected.extend(result["framing"]["open_questions"])
        execution = result["method"]["execution_readiness"]
        if result["method_status"] == "incompatible":
            self.assertEqual(result["blockers"][:len(expected)], expected)
            extra = result["blockers"][len(expected):]
            self.assertTrue(extra)
            self.assertTrue(all("installed" in item for item in extra))
            self.assertNotIn(profiles.NEEDS_IMPLEMENTATION, result["blockers"])
            self.assertTrue(result["method"]["bound"])
            self.assertEqual(execution, profiles.NEEDS_IMPLEMENTATION)
        else:
            if not result["method_ready"] and execution not in expected:
                expected.append(execution)
            self.assertEqual(result["blockers"], expected)
        if result["method_status"] == "changed":
            self.assertEqual(execution, profiles.IMPLEMENTATION_CHANGED)
            self.assertFalse(result["method"]["bound"])
        if result["method_status"] == "missing":
            self.assertEqual(execution, profiles.NEEDS_IMPLEMENTATION)
            self.assertIn(profiles.NEEDS_IMPLEMENTATION, result["blockers"])
        self.assertEqual(list(result["host_context"]), HOST_KEYS)
        self.assertIsInstance(result["host_context"]["topic_scope"], str)
        self.assertTrue(all(isinstance(item, str) and item.strip() for item in result["host_context"]["topic_rules"]))
        self.assertNotIn(result["host_context"]["topic_scope"], result["blockers"])
        self.assertEqual(result["datasets"]["data_fit"], "not_assessed")
        reason = result["datasets"]["data_fit_reason"]
        self.assertIn("registry metadata", reason)
        self.assertIn("not assessed", reason.lower())
        for word in ("suitable", "authorized", "succeeded", "recommended"):
            self.assertNotIn(word, reason.lower())
        if UNDECLARED_FIELDS in result["limitations"]:
            self.assertIn("does not declare observation fields", reason)
        else:
            self.assertIn("even when observation fields are declared", reason)
        requirements = result["datasets"]["requirements"]
        self.assertTrue(requirements["observations_required"])
        self.assertFalse(requirements["ledger_required"])
        self.assertFalse(requirements["marks_required"])
        self.assertTrue(requirements["ledger_and_marks_together"])
        self.assertEqual(requirements["observation_fields"], result["method"]["required_inputs"])
        self.assertEqual(requirements["session_column"], result["method"]["session_column"])
        self.assertIn(result["datasets"]["registry"], ("bundled", "operator", "operator_unreadable"))
        for item in result["datasets"]["available"]:
            self.assertEqual(list(item), METADATA_KEYS)
        blob = json.dumps(result)
        for banned in ("topic_snapshot", "rows", "partition_id", "journal.sqlite3"):
            self.assertNotIn(banned, blob)
        for key in ("approved", "approval_id", "suitable", "recommended"):
            self.assertNotIn(key, result)
        with patch("kit.datasets.registry", side_effect=AssertionError("registry")), \
                patch("kit.datasets.snapshot", side_effect=AssertionError("snapshot")), \
                patch("kit.store.Journal", side_effect=AssertionError("journal")), \
                patch("kit.profiles.get_profile", side_effect=AssertionError("state")), \
                patch("urllib.request.urlopen", side_effect=AssertionError("network")):
            compact = summary(profile)
        self.assertEqual(list(compact), SUMMARY)
        self.assertEqual(compact, {key: result[key] for key in SUMMARY})
        self.assertNotIn("synthetic-equity-events", json.dumps(compact))
        self.assertNotIn("topic_scope", compact)
        return result

    def test_ready_profile_is_reviewable_and_method_ready(self):
        profile = self.create(self.equity)
        before = self.tree()
        with patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                patch("kit.store.Journal", side_effect=AssertionError("journal")), \
                patch("kit.datasets.snapshot", side_effect=AssertionError("snapshot")):
            result = self.assess(profile)
            self.assertEqual(result, assess(self.state, profile))
        self.assertEqual(self.tree(), before)
        self.assertFalse((self.state / "journal.sqlite3").exists())
        framed = profiles.frame(profile)
        self.assertTrue(result["reviewable"])
        self.assertTrue(result["method_ready"])
        self.assertEqual(result["method_status"], "ready")
        self.assertEqual(result["unresolved"], [])
        self.assertEqual(result["blockers"], [])
        self.assertEqual(result["framing"]["readiness"], "review")
        self.assertEqual(result["framing"]["brief_sha256"], framed["brief_sha256"])
        self.assertEqual(result["method"]["execution_readiness"], "ready")
        self.assertTrue(result["method"]["bound"])
        self.assertEqual(result["method"]["module"], "paired_event_change")
        self.assertEqual(result["method"]["name"], "Paired event change")
        self.assertEqual(result["method"]["implementation_sha256"], result["method"]["installed_sha256"])
        self.assertEqual(result["method"]["required_inputs"], profile["research"]["analysis_method"]["required_inputs"])
        self.assertEqual(result["method"]["metric"], result["method"]["measure"])
        self.assertEqual(result["method"]["benchmark"], result["method"]["method_benchmark"])
        self.assertIsNone(result["method"]["session_column"])
        self.assertIsNone(result["method"]["prior_session_reference"])
        self.assertEqual(result["method"]["unresolved"], [])
        self.assertEqual(result["profile"]["topic_name"], "Equity events")
        self.assertEqual(result["datasets"]["registry"], "bundled")
        self.assertEqual(result["datasets"]["available"], bundled_metadata())
        equity = next(item for item in result["datasets"]["available"] if item["dataset_id"] == "synthetic-equity-events")
        self.assertEqual(equity["sha256"], datasets.EXAMPLES["synthetic-equity-events"][2])
        self.assertEqual(equity["kind"], "observations")
        self.assertEqual(equity["evidence"], "synthetic")
        self.assertEqual(result["limitations"], list(CAVEATS))
        self.assertEqual(result["host_context"], {
            "topic_scope": "listed equity event studies",
            "topic_rules": ["Out of scope: outside the listed-equity event desk"],
        })
        self.assertIn("even when observation fields are declared", result["datasets"]["data_fit_reason"])
        blob = json.dumps(result)
        self.assertNotIn("issuer-1", blob)
        self.assertNotIn(str(ROOT / "examples" / "equity-events-split.csv"), blob)
        self.assertNotIn("listed equity event studies", json.dumps(result["blockers"]))
        self.assertNotIn("Out of scope", json.dumps(result["limitations"]))

    def test_open_question_blocks_review_while_method_stays_ready(self):
        question = "Which announcement types are eligible?"
        profile = self.create({**self.equity, "open_questions": [question]}, "open-question")
        result = self.assess(profile)
        self.assertFalse(result["reviewable"])
        self.assertTrue(result["method_ready"])
        self.assertEqual(result["method_status"], "ready")
        self.assertEqual(result["blockers"], [question])
        self.assertEqual(result["framing"]["readiness"], "clarify")
        self.assertEqual(result["framing"]["open_questions"], [question])
        self.assertTrue(result["method"]["bound"])
        self.assertEqual(result["method"]["execution_readiness"], "ready")

    def test_unfamiliar_question_does_not_become_executable(self):
        question = "How do synthetic single-name credit spreads move after a rating watch?"
        profile = self.create({"question": question, "hypothesis": "A watch is associated with a spread change.", "market": ["equities"]}, "credit")
        result = self.assess(profile)
        self.assertEqual(result["profile"]["question"], question)
        self.assertFalse(result["reviewable"])
        self.assertFalse(result["method_ready"])
        self.assertEqual(result["method_status"], "incompatible")
        self.assertIn("Specify window.", result["blockers"])
        self.assertIn("Choose a structured benchmark rule in the research request.", result["blockers"])
        self.assertEqual(
            result["blockers"][-2:],
            [
                "Metric mismatch: research is ''; installed measure is 'cumulative equity return'.",
                "Benchmark mismatch: research is none; installed method is "
                "matched_control 'Corresponding same-window sector return change' column 'sector_change'.",
            ],
        )
        self.assertNotIn(profiles.NEEDS_IMPLEMENTATION, result["blockers"])
        self.assertEqual(result["host_context"]["topic_scope"], "listed equity event studies")
        self.assertNotIn("outside the listed-equity", json.dumps(result["blockers"]))
        self.assertTrue(result["method"]["bound"])
        self.assertEqual(result["method"]["module"], "paired_event_change")
        self.assertEqual(result["method"]["metric"], "")
        self.assertNotEqual(result["method"]["metric"], result["method"]["measure"])
        self.assertIsNone(result["method"]["benchmark"])
        self.assertEqual(result["method"]["method_benchmark"]["kind"], "matched_control")
        self.assertNotIn(profiles.NEEDS_IMPLEMENTATION, result["framing"]["open_questions"])
        self.assertNotIn(UNDECLARED_FIELDS, result["limitations"])

    def test_unbound_method_blocks_execution_for_any_question(self):
        cases = (
            (
                "How often do shares of the invented Meridian 30 index recover within ten sessions of a dividend cut, "
                "and how do hypothetical net returns compare with matched controls?",
                "Meridian 30 dividend cut recovery",
                "Read synthetic dividend cuts and calculate recoveries and matched-control returns.",
                "meridian-style",
            ),
            (
                "How do synthetic widget-index opening gaps behave versus earlier quiet sessions?",
                "Widget opening gap fills",
                "Read synthetic widget sessions and calculate prior-close fills.",
                "widget-style",
            ),
        )
        seen = []
        for question, name, requirement, operation in cases:
            request = {
                **self.equity,
                "question": question,
                "hypothesis": "Synthetic hypothesis for: " + question,
                "analysis_method": {"name": name},
                "benchmark": {
                    "kind": "matched_control",
                    "name": "Earlier synthetic same-constituent non-gap return",
                    "column": "control_net_return",
                },
                "implementation_requirements": [requirement],
                "universe": "Synthetic point-in-time constituents",
                "window": "From the prior synthetic close through each follow-up horizon",
                "metric": "synthetic constituent gap fill and matched-control net return",
                "deliverable": "Fill counts and matched-control net returns, or the missing calculation",
                "test": "Compare synthetic opening-gap fills with earlier matched non-gap controls.",
            }
            profile = self.create(request, operation)
            before = self.tree()
            with patch("kit.datasets.snapshot", side_effect=AssertionError("snapshot")):
                result = self.assess(profile)
            self.assertEqual(self.tree(), before)
            self.assertTrue(result["reviewable"])
            self.assertFalse(result["method_ready"])
            self.assertEqual(result["method_status"], "missing")
            self.assertEqual(result["blockers"], [profiles.NEEDS_IMPLEMENTATION])
            self.assertFalse(result["method"]["bound"])
            self.assertIsNone(result["method"]["module"])
            self.assertIsNone(result["method"]["measure"])
            self.assertIsNone(result["method"]["method_benchmark"])
            self.assertIsNone(result["method"]["implementation_sha256"])
            self.assertIsNone(result["method"]["installed_sha256"])
            self.assertEqual(result["method"]["name"], name)
            self.assertEqual(result["method"]["benchmark"]["column"], "control_net_return")
            self.assertEqual(result["method"]["implementation_requirements"], [requirement])
            self.assertEqual(result["method"]["required_inputs"], [])
            self.assertIn(requirement, result["unresolved"])
            self.assertIn("Specify the LaTeX formula for this method.", result["unresolved"])
            self.assertIn("Map the formula symbols to their inputs.", result["unresolved"])
            self.assertNotIn("Specify the LaTeX formula for this method.", result["blockers"])
            self.assertNotIn(requirement, result["blockers"])
            self.assertIn(UNDECLARED_FIELDS, result["limitations"])
            self.assertIn("does not declare observation fields", result["datasets"]["data_fit_reason"])
            self.assertIn("Data fit is not assessed", result["datasets"]["data_fit_reason"])
            self.assertNotIn("issuer-1", json.dumps(result))
            seen.append(result["profile"]["question"])
        self.assertEqual(len(set(seen)), 2)

    def test_replaced_implementation_blocks_execution(self):
        profile = self.create(self.equity, "installed")
        installed = profiles.implementation(profile["research"]["analysis_method"])
        forged = {**installed, "implementation_sha256": "0" * 64}
        before = self.tree()
        with patch("kit.profiles.implementation", return_value=forged):
            result = self.assess(profile)
            unresolved = profiles.frame(profile)["brief"]["test_calculation"]["open_choices"]
        self.assertEqual(self.tree(), before)
        self.assertTrue(result["reviewable"])
        self.assertFalse(result["method_ready"])
        self.assertEqual(result["method_status"], "changed")
        self.assertEqual(result["blockers"], [profiles.IMPLEMENTATION_CHANGED])
        self.assertFalse(result["method"]["bound"])
        self.assertEqual(result["method"]["installed_sha256"], "0" * 64)
        self.assertEqual(result["method"]["implementation_sha256"], installed["implementation_sha256"])
        self.assertNotEqual(result["method"]["implementation_sha256"], result["method"]["installed_sha256"])
        self.assertEqual(result["method"]["unresolved"], unresolved)
        self.assertNotIn(profiles.IMPLEMENTATION_CHANGED, result["method"]["unresolved"])

    def test_bound_recipe_reports_session_requirements_without_reading_rows(self):
        proposed = self.create(read(ROOT / "examples/range-gap-request.json"), "range-gap")
        installed = profiles.revise_profile(
            self.state, proposed["profile_id"],
            {"analysis_method": read(ROOT / "recipes/daily-range-gap.json")},
            1, "install-range-gap",
        )
        before = self.tree()
        with patch("kit.datasets.snapshot", side_effect=AssertionError("snapshot")):
            result = self.assess(installed)
        self.assertEqual(self.tree(), before)
        self.assertTrue(result["reviewable"])
        self.assertTrue(result["method_ready"])
        self.assertEqual(result["method_status"], "ready")
        self.assertEqual(result["blockers"], [])
        self.assertTrue(result["method"]["bound"])
        self.assertEqual(result["method"]["module"], "daily_range_gap")
        self.assertEqual(result["method"]["session_column"], "date")
        self.assertTrue(result["method"]["prior_session_reference"])
        self.assertEqual(result["datasets"]["requirements"]["observation_fields"], ["date", "open", "high", "low"])
        self.assertEqual(result["unresolved"], installed["research"]["implementation_requirements"])
        self.assertEqual(result["method"]["unresolved"], installed["research"]["implementation_requirements"])
        self.assertTrue(result["method"]["unresolved"])
        self.assertNotIn("100.30", json.dumps(result))
        self.assertEqual(result["profile"]["original_question"], proposed["original_question"])
        self.assertEqual(result["profile"]["revision"], 2)

    def test_registry_metadata_omits_paths_rows_and_partitions(self):
        profile = self.create(self.equity, "registry")
        snapshot = self.state / "sessions.csv"
        snapshot.write_text("date,value\n2020-01-01,SECRET_CELL\n", encoding="utf-8")
        registry = self.state / "datasets.json"
        registry.write_text(json.dumps({
            "desk-sessions": {
                "kind": "observations",
                "source": "Operator synthetic sessions",
                "version": "1",
                "path": snapshot.name,
                "sha256": sha256(snapshot.read_bytes()).hexdigest(),
            },
        }), encoding="utf-8")
        before = self.tree()
        original = Path.read_bytes

        def guarded(path):
            if path.name == "sessions.csv":
                raise AssertionError("snapshot bytes were read")
            return original(path)

        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(registry)}), \
                patch("kit.datasets.snapshot", side_effect=AssertionError("snapshot")), \
                patch.object(Path, "read_bytes", guarded):
            result = self.assess(profile)
        self.assertEqual(self.tree(), before)
        self.assertEqual(result["datasets"]["registry"], "operator")
        self.assertEqual(result["limitations"], list(CAVEATS))
        identifiers = [item["dataset_id"] for item in result["datasets"]["available"]]
        self.assertEqual(identifiers, sorted(identifiers))
        added = next(item for item in result["datasets"]["available"] if item["dataset_id"] == "desk-sessions")
        self.assertEqual(added["kind"], "observations")
        self.assertEqual(added["source"], "Operator synthetic sessions")
        self.assertEqual(added["evidence"], "operator_registered")
        self.assertNotIn("path", added)
        blob = json.dumps(result)
        self.assertNotIn("SECRET_CELL", blob)
        self.assertNotIn("sessions.csv", blob)
        self.assertNotIn(str(snapshot), blob)
        self.assertIn("synthetic-equity-events", identifiers)

    def test_unreadable_registry_keeps_bundled_metadata(self):
        profile = self.create(self.equity, "unreadable")
        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": "datasets.json"}):
            relative = self.assess(profile)
        self.assertEqual(relative["datasets"]["registry"], "operator_unreadable")
        self.assertEqual(relative["datasets"]["available"], bundled_metadata())
        self.assertIn("absolute path", relative["limitations"][-1])
        self.assertIn("Bundled example metadata is listed instead.", relative["limitations"][-1])
        missing = self.state / "absent-registry.json"
        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(missing)}):
            absent = self.assess(profile)
        self.assertEqual(absent["datasets"]["registry"], "operator_unreadable")
        self.assertEqual(absent["datasets"]["available"], bundled_metadata())
        self.assertNotIn(missing.name, absent["limitations"][-1])
        self.assertIn("Bundled example metadata is listed instead.", absent["limitations"][-1])
        self.assertTrue(relative["reviewable"] and relative["method_ready"])

    def test_supplied_profile_must_match_the_saved_revision(self):
        profile = self.create(self.equity, "identity")
        before = self.tree()
        forged = deepcopy(profile)
        forged["research"] = {**forged["research"], "question": "A different question"}
        with self.assertRaisesRegex(ValueError, "saved revision"):
            assess(self.state, forged)
        with self.assertRaisesRegex(ValueError, "full profile"):
            assess(self.state, {"profile_id": profile["profile_id"]})
        self.assertEqual(self.tree(), before)
        self.assertTrue(self.assess(profile)["method_ready"])

    def test_bound_metric_mismatch_names_the_installed_measure(self):
        metric = "synthetic rating-watch spread change"
        profile = self.create({**self.equity, "metric": metric}, "metric-mismatch")
        result = self.assess(profile)
        self.assertTrue(result["reviewable"])
        self.assertFalse(result["method_ready"])
        self.assertEqual(result["method_status"], "incompatible")
        self.assertTrue(result["method"]["bound"])
        self.assertEqual(result["blockers"], [
            f"Metric mismatch: research is {metric!r}; installed measure is 'cumulative equity return'.",
        ])
        self.assertNotIn(profiles.NEEDS_IMPLEMENTATION, result["blockers"])
        self.assertEqual(result["method"]["execution_readiness"], profiles.NEEDS_IMPLEMENTATION)
        self.assertEqual(result["method"]["benchmark"], result["method"]["method_benchmark"])

    def test_bound_benchmark_mismatch_names_the_installed_rule(self):
        profile = self.create({**self.equity, "benchmark": {"kind": "zero"}}, "benchmark-mismatch")
        result = self.assess(profile)
        self.assertTrue(result["reviewable"])
        self.assertFalse(result["method_ready"])
        self.assertEqual(result["method_status"], "incompatible")
        self.assertTrue(result["method"]["bound"])
        self.assertEqual(result["blockers"], [
            "Benchmark mismatch: research is zero; installed method is "
            "matched_control 'Corresponding same-window sector return change' column 'sector_change'.",
        ])
        self.assertNotIn(profiles.NEEDS_IMPLEMENTATION, result["blockers"])
        self.assertEqual(result["method"]["metric"], result["method"]["measure"])
        self.assertIn(
            "Resolve the difference between the study benchmark and the installed recipe benchmark.",
            result["unresolved"],
        )

    def test_summary_rejects_a_non_profile(self):
        with self.assertRaisesRegex(ValueError, "saved research profile"):
            summary(None)

    def test_module_does_not_hardcode_questions_or_external_calls(self):
        source = (ROOT / "daily" / "feasibility.py").read_text(encoding="utf-8")
        for banned in (
            "Meridian", "credit spreads", "SECRET_CELL", "urllib", "urlopen", "socket", "subprocess",
            "partition_rows", "require_split", "freeze_training", "Journal", "datasets.snapshot",
            "requests",
        ):
            self.assertNotIn(banned, source)
        self.assertIn("def summary(profile: dict) -> dict:", source)
        self.assertIn("def assess(state: Path, profile: dict) -> dict:", source)

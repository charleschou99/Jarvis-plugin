"""Research idea identity, immutable revisions, recovery, and legacy evidence."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout, redirect_stderr
from copy import deepcopy
import os
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)  # never read this machine's own data

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import profiles, research, scope
from kit.store import Journal, digest, encode, read
from run import main

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.request = read(ROOT / "examples/equity-request.json")

    def cli(self, *args, success=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state", str(self.state), "--trace", "off", *map(str, args)])
        self.assertEqual(code == 0, success, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

    def create(self, operation="idea", request=None):
        return profiles.create_profile(self.state, "equity-events", request or self.request, operation)

    def test_distinct_ideas_defaults_and_revision_files(self):
        topic = profiles.create_topic(self.state, "earnings", "Earnings", "Issuer earnings",
                                       ["Use point-in-time data"], {"risk": "Sector overlap"})
        one = profiles.create_profile(self.state, "earnings", {"question": "Original stock returns question", "risk": "Timing"}, "one")
        two = profiles.create_profile(self.state, "earnings", {"question": "Another stock returns question"}, "two")
        self.assertNotEqual(one["profile_id"], two["profile_id"])
        self.assertEqual(one["research"]["risk"], "Timing")
        self.assertEqual(two["research"]["risk"], "Sector overlap")
        topic["defaults"]["risk"] = "New default"
        (self.state / "topics/topic-earnings.json").write_text(encode(topic))
        retry = profiles.create_profile(self.state, "earnings", {"question": "Another stock returns question"}, "two")
        self.assertEqual(retry, two)
        three = profiles.create_profile(self.state, "earnings", {"question": "Third stock returns question"}, "three")
        self.assertEqual(three["research"]["risk"], "New default")
        for profile in (one, two, three):
            self.assertTrue((self.state / "profiles" / profile["profile_id"] / "1.json").is_file())
        self.assertEqual(len(profiles.list_profiles(self.state, "earnings")), 3)
        self.assertEqual(profiles.frame(one)["readiness"], "clarify")

    def test_creation_retries_and_concurrent_revisions(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            created = list(pool.map(lambda _: self.create(), range(2)))
        self.assertEqual(created[0], created[1])
        profile = created[0]
        with self.assertRaisesRegex(ValueError, "different research idea"):
            self.create(request={**self.request, "question": "Another idea"})

        def revise(label):
            try:
                return profiles.revise_profile(self.state, profile["profile_id"], {"risk": label}, 1, label)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(revise, ("First", "Second")))
        revised = next(item for item in results if item)
        self.assertEqual(sum(item is not None for item in results), 1)
        self.assertEqual(profiles.get_profile(self.state, profile["profile_id"], 1), profile)
        self.assertEqual(profiles.revise_profile(self.state, profile["profile_id"],
                                                 {"risk": revised["research"]["risk"]}, 1, revised["operation_id"]), revised)
        with self.assertRaises(ValueError):
            profiles.revise_profile(self.state, profile["profile_id"], {"risk": "stale"}, 1, "stale")

    def test_a_request_that_arrives_twice_at_once_is_no_duplicate_of_itself(self):
        """The other one is saved between the first look and the search for duplicates."""
        look = profiles.find_duplicates

        def late(*given):
            with patch.object(profiles, "find_duplicates", look):
                self.first = self.create()
            return look(*given)
        with patch.object(profiles, "find_duplicates", late):
            self.assertEqual(self.create(), self.first)
        with self.assertRaisesRegex(ValueError, "repeats saved research"):
            self.create("the same idea in another request")

    def test_profile_revision_binds_approval_and_execution(self):
        original = self.create()
        draft = profiles.frame(original)
        calculation = draft["brief"]["test_calculation"]
        self.assertEqual(calculation["entry_point"], "paired_event_change.evaluate")
        self.assertEqual(calculation["symbols"]["y_(i,before)"], "return_before")
        self.assertIn("sector_change", calculation["symbols"]["b_i"])
        self.assertEqual(calculation["window"], draft["brief"]["window"])
        # The brief names its profile revision by hash and does not repeat the profile.
        self.assertNotIn("profile_snapshot", draft["brief"])
        self.assertEqual(draft["brief"]["profile_sha256"], original["profile_sha256"])
        approval = research.approve(draft, draft["brief_sha256"], "Synthetic reviewer", original)
        for alteration in ("replace", "remove"):
            forged = deepcopy(draft)
            if alteration == "replace":
                forged["brief"]["test_calculation"]["latex"] = "0"
            else:
                forged["brief"].pop("test_calculation")
            forged["brief_sha256"] = digest(forged["brief"])
            with self.assertRaisesRegex(ValueError, "profile snapshot"):
                research.approve(forged, forged["brief_sha256"], "Synthetic reviewer", original)
        order = research.work_order(approval, original)
        revised = profiles.revise_profile(self.state, original["profile_id"],
                                          {"hypothesis": "A changed hypothesis"}, 1, "revise")
        changed = profiles.frame(revised)
        with self.assertRaisesRegex(ValueError, "hash"):
            research.approve(changed, draft["brief_sha256"], "Synthetic reviewer")
        self.assertEqual(research.work_order(approval, original), order)
        self.assertEqual(order["revision"], 1)
        tampered = deepcopy(original)
        tampered["research"]["risk"] = "Tampered"
        for other in (revised, tampered, {}):
            with self.assertRaises(ValueError):
                research.work_order(approval, other)
        with self.assertRaisesRegex(ValueError, "profile snapshot"):
            research.approve(draft, draft["brief_sha256"], "Synthetic reviewer", revised)

    def test_unsupported_analysis_and_custom_comparison_are_saved(self):
        request = {**self.request, "analysis_method": {"name": "Daily gap-fill frequency"},
                   "metric": "fraction of daily gaps filled", "benchmark": None,
                   "benchmark_description": "Historical fill frequency",
                   "implementation_requirements": ["Read daily ranges and calculate fill events"]}
        saved = self.create(request=request)
        self.assertEqual(saved["research"]["analysis_method"], {"name": "Daily gap-fill frequency"})
        draft = profiles.frame(saved)
        self.assertEqual(draft["readiness"], "review")
        self.assertEqual(draft["execution_readiness"], "Analysis method needs implementation.")
        calculation = draft["brief"]["test_calculation"]
        self.assertIn("Historical fill frequency", calculation["benchmark"])
        self.assertIn("Read daily ranges and calculate fill events", calculation["open_choices"])
        self.assertIn("Specify the LaTeX formula for this method.", calculation["open_choices"])
        self.assertEqual(profiles.get_profile(self.state, saved["profile_id"]), saved)
        approved = research.approve(draft, draft["brief_sha256"], "Synthetic reviewer", saved)
        with self.assertRaisesRegex(ValueError, "benchmark"):
            research.work_order(approved, saved)

    def test_old_profile_approval_and_new_range_gap_formula(self):
        old_profile = self.create()
        old_profile.pop("method_calculation")
        old_profile.pop("profile_sha256")
        old_profile["profile_sha256"] = digest(old_profile)
        old_draft = profiles.frame(old_profile)
        old_draft["brief"].pop("test_calculation")
        old_draft["brief_sha256"] = digest(old_draft["brief"])
        approved = research.approve(old_draft, old_draft["brief_sha256"], "Synthetic reviewer", old_profile)
        self.assertEqual(research.work_order(approved, old_profile)["approved"], old_draft["brief"])

        request = read(ROOT / "examples/range-gap-request.json")
        request["analysis_method"]["calculation"] = {
            "quantity": "Proposed fill rate", "latex": "F = f/n", "symbols": {"f": "Filled gaps", "n": "Eligible gaps"}
        }
        proposed = self.create("range-gap", request)
        formula = profiles.frame(proposed)["brief"]["test_calculation"]
        self.assertEqual(formula["latex"], "F = f/n")
        self.assertIn("pending", formula["entry_point"])
        installed = profiles.revise_profile(
            self.state, proposed["profile_id"],
            {"analysis_method": read(ROOT / "recipes/daily-range-gap.json"), "implementation_requirements": []},
            1, "install-gap-recipe",
        )
        formula = profiles.frame(installed)["brief"]["test_calculation"]
        self.assertEqual(formula["entry_point"], "daily_range_gap.evaluate")
        self.assertIn("0.30%", formula["threshold"])
        self.assertIn("1, 5, and 20", formula["grouping"])
        self.assertEqual(formula["symbols"]["t"], "date")

    def test_installed_method_describes_itself_on_every_client(self):
        relabelled = {**read(ROOT / "recipes/equity-events.json"), "name": "Difference-in-differences",
                      "method": "Estimate a regression with clustered errors.", "implementation_sha256": "0" * 64}
        saved = self.create(request={**self.request, "analysis_method": relabelled})
        bound = saved["research"]["analysis_method"]
        self.assertEqual(bound["name"], "Paired event change")
        self.assertIn("after-minus-before", bound["method"])
        self.assertEqual(profiles.frame(saved)["brief"]["analysis_method"], bound)
        # Rebinding a replacement module under the same name requires its own formula.
        replacement = {**profiles.implementation(bound), "implementation_sha256": "0" * 64}
        with (patch("kit.profiles.implementation", return_value=replacement),
              patch.dict(scope.METHODS["paired_event_change"], implementations=("0" * 64,))):
            revised = profiles.revise_profile(self.state, saved["profile_id"], {}, 1, "same-module")
            self.assertNotIn("latex", profiles.frame(revised)["brief"]["test_calculation"])
            self.assertIn("latex", profiles.frame(saved)["brief"]["test_calculation"])
        # A profile whose words differ from the module that runs cannot reach a work order.
        forged = deepcopy(saved)
        forged["research"]["analysis_method"]["name"] = "Difference-in-differences"
        self.assertEqual(profiles.execution_readiness(forged["research"]), profiles.IMPLEMENTATION_CHANGED)
        # A helper file is not a method, and a Git checkout hashes like the bundle.
        self.assertIsNone(profiles.implementation({"module": "__init__"}))
        source = (ROOT / "recipes/paired_event_change.py").read_bytes().replace(b"\r\n", b"\n")
        for ending in (b"\n", b"\r\n"):
            with self.subTest(ending=ending), TemporaryDirectory() as copy, patch.object(profiles, "ROOT", Path(copy)):
                (Path(copy) / "recipes").mkdir()
                (Path(copy) / "recipes/paired_event_change.py").write_bytes(source.replace(b"\n", ending))
                self.assertEqual(profiles.frame(saved)["execution_readiness"], "ready")

    def test_blank_settings_inherit_topic_defaults(self):
        filled = {**self.request, "analysis_method": None, "unit": "", "risk": " ", "open_questions": []}
        saved = self.create(request=filled)
        # The same idea saved twice, to compare what each inherits.
        plain = profiles.create_profile(self.state, "equity-events", self.request, "plain",
                                        distinct_from=[saved["profile_id"]])
        self.assertEqual(saved["research"], plain["research"])
        self.assertEqual(profiles.frame(saved)["execution_readiness"], "ready")
        path = self.state / "filled.json"
        path.write_text(json.dumps(filled), encoding="utf-8")
        self.cli("--profile", saved["profile_id"], "--revision", "1", "framing", path)
        cleared = profiles.revise_profile(self.state, saved["profile_id"], {"unit": ""}, 1, "clear")
        self.assertEqual(cleared["research"]["unit"], "")
        self.assertEqual(profiles.frame(cleared)["execution_readiness"], profiles.NEEDS_IMPLEMENTATION)

    def test_unusable_files_are_reported_beside_the_rest(self):
        good = profiles.create_topic(self.state, "earnings", "Earnings", "Issuer earnings")
        topics = self.state / "topics"
        (topics / "topic-My_Notes.json").write_text("{}")
        (topics / "topic-broken.json").write_text("not json")
        (topics / "topic-handmade.json").write_text(json.dumps(
            {"schema_version": 2, "topic_id": "handmade", "name": "Handmade", "scope": "Anything", "market": ["equities"]}))
        listed = profiles.list_topics(self.state)
        self.assertEqual(listed["earnings"], good)
        self.assertEqual((listed["handmade"]["rules"], listed["handmade"]["defaults"]), ([], {}))
        for name in ("My_Notes", "broken"):
            self.assertIn(f"topic-{name}.json", listed[name]["error"])
        idea = profiles.create_profile(self.state, "handmade", {"question": "A stock question"}, "handmade-idea")
        damaged = self.create()
        (self.state / "profiles" / damaged["profile_id"] / "1.json").write_text("{}")
        summaries = {item["profile_id"]: item for item in profiles.list_profiles(self.state)}
        self.assertEqual(summaries[idea["profile_id"]], {
            "profile_id": idea["profile_id"], "revision": 1, "topic_id": "handmade",
            "original_question": "A stock question", "hypothesis": "", "profile_sha256": idea["profile_sha256"]})
        self.assertIn("error", summaries[damaged["profile_id"]])
        self.assertEqual([item["profile_id"] for item in profiles.list_profiles(self.state, "handmade")],
                         [idea["profile_id"]])

    def test_records_publish_where_hard_links_are_unavailable(self):
        with patch("kit.profiles.os.link", side_effect=OSError("Hard links are not supported.")):
            saved = self.create()
            topic = profiles.create_topic(self.state, "earnings", "Earnings", "Issuer earnings")
            self.assertEqual(profiles.create_topic(self.state, "earnings", "Earnings", "Issuer earnings"), topic)
            with self.assertRaisesRegex(ValueError, "different record"):
                profiles.create_topic(self.state, "earnings", "Earnings", "Another scope")
        self.assertEqual(profiles.get_profile(self.state, saved["profile_id"]), saved)
        self.assertEqual(profiles.get_topic(self.state, "earnings"), topic)

    def test_busy_framing_lock_reports_a_retry(self):
        connect = sqlite3.connect
        with closing(connect(self.state / "framing-operations.sqlite3")) as holder:
            holder.execute("BEGIN IMMEDIATE")
            with patch("kit.profiles.sqlite3.connect", lambda path, timeout: connect(path, timeout=0)):
                message = self.cli("--topic", "equity-events", "framing", ROOT / "examples/equity-request.json",
                                   success=False)
        self.assertIn("still running", message)

    def test_interrupted_framing_recovers_profile_and_receipt(self):
        current = self.create()
        args = ("--profile", current["profile_id"], "--topic", "index-options", "framing",
                ROOT / "examples/index-request.json", "--operation-id", "retry")
        real_frame = profiles.frame

        def interrupted(profile, *rest, **named):
            # Interrupt only the new profile's framing, after it is saved; the duplicate check frames saved ideas.
            if profile["topic_id"] == "index-options":
                raise RuntimeError("Interrupted after profile save")
            return real_frame(profile, *rest, **named)

        with patch("kit.profiles.frame", side_effect=interrupted):
            failed = self.cli(*args, success=False)
        self.assertIn("Interrupted", failed["output"]["error"])
        draft = self.cli(*args)
        self.assertEqual(self.cli(*args)["run_id"], draft["run_id"])
        self.assertEqual(len(profiles.list_profiles(self.state)), 2)
        self.assertEqual(profiles.get_profile(self.state, current["profile_id"]), current)
        saved = profiles.get_profile(self.state, draft["output"]["profile_id"])
        read_back = self.cli("--profile", saved["profile_id"], "--revision", "1", "get-profile")
        self.assertEqual(read_back, saved)
        by_file = self.cli("--profile", self.state / "profiles" / saved["profile_id"] / "1.json", "framing")
        self.assertEqual(by_file["output"]["brief_sha256"], draft["output"]["brief_sha256"])

    def test_concurrent_framing_returns_one_receipt(self):
        current = self.create()
        command = [sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), "--trace", "off",
                   "--profile", current["profile_id"], "--topic", "index-options", "framing",
                   str(ROOT / "examples/index-request.json"), "--operation-id", "concurrent"]
        def invoke(_):
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            return json.loads(result.stdout)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(invoke, range(2)))
        self.assertEqual(results[0]["run_id"], results[1]["run_id"])
        self.assertNotEqual(results[0]["output"]["profile_id"], current["profile_id"])
        self.assertEqual(len(profiles.list_profiles(self.state)), 2)

    def test_discovery_candidates_get_separate_profiles_and_lineage(self):
        discovery = self.cli("--topic", "index-options", "discovery", ROOT / "examples/packet.json",
                             "--fixture", ROOT / "examples/discovery-replay.json")
        request = self.state / "lead.json"
        request.write_text(encode({"question": "Does close hedging change implied volatility?",
                                   "risk": "A risk specific to the lead idea"}), encoding="utf-8")
        lead = self.cli("--topic", "index-options", "framing", request,
                        "--from-run", discovery["run_id"], "--candidate", "lead")
        current_id = lead["output"]["profile_id"]
        current = profiles.get_profile(self.state, current_id)
        command = ("--profile", current_id, "--revision", "1", "framing",
                   "--from-run", discovery["run_id"], "--candidate", "alternative",
                   "--operation-id", "switch-candidate")
        alternative = self.cli(*command)
        self.assertEqual(self.cli(*command)["run_id"], alternative["run_id"])
        conflict = self.cli(*command[:-3], "lead", *command[-2:], success=False)
        self.assertIn("different framing settings", conflict)
        drafts = [lead, alternative]
        self.assertNotEqual(current_id, alternative["output"]["profile_id"])
        saved = profiles.get_profile(self.state, alternative["output"]["profile_id"])
        self.assertEqual(saved["original_question"], discovery["output"]["theme"])
        self.assertEqual(saved["research"]["hypothesis"], saved["discovery"]["idea"]["thesis"])
        self.assertEqual(saved["research"]["risk"], profiles.get_topic(self.state, "index-options")["defaults"]["risk"])
        self.assertEqual(profiles.get_profile(self.state, current_id), current)
        self.assertEqual(len(profiles.list_profiles(self.state)), 2)
        for draft, candidate in zip(drafts, ("lead", "alternative")):
            profile = profiles.get_profile(self.state, draft["output"]["profile_id"])
            self.assertEqual(profile["discovery"]["candidate"], candidate)
            self.assertEqual(profile["discovery"]["packet_sha256"], discovery["output"]["packet_sha256"])

    def test_framing_inherits_discovery_topic_and_rejects_conflicts(self):
        profiles.create_topic(self.state, "earnings", "Earnings", "Issuer earnings")
        # The shipped packet asks about index options, which an equity topic does not cover.
        body = {**read(ROOT / "examples/packet.json"), "theme": "How might a scheduled rebalance affect constituent stock returns?"}
        packet, fixture = self.state / "packet.json", self.state / "replay.json"
        packet.write_text(encode(body), encoding="utf-8")
        fixture.write_text(encode({**read(ROOT / "examples/discovery-replay.json"), "packet_sha256": digest(body)}), encoding="utf-8")
        discovery = self.cli("--topic", "earnings", "discovery", packet, "--fixture", fixture)
        selection = ("--from-run", discovery["run_id"], "--candidate", "lead")
        request = ROOT / "examples/equity-request.json"
        mismatch = self.cli("--topic", "equity-events", "framing", request, *selection, success=False)
        self.assertIn("another topic", mismatch["output"]["error"])
        self.assertEqual(profiles.list_profiles(self.state), [])

        draft = self.cli("framing", request, *selection)
        profile_id = draft["output"]["profile_id"]
        self.assertEqual(draft["output"]["brief"]["topic_id"], "earnings")
        resumed = self.cli("--profile", profile_id, "--revision", "1", "framing", *selection)
        self.assertEqual(resumed["output"]["brief"], draft["output"]["brief"])

        legacy = self.cli("--profile", ROOT / "profiles/equity-events.json",
                          "discovery", packet, "--fixture", fixture)
        legacy_selection = ("--from-run", legacy["run_id"], "--candidate", "lead")
        # The legacy topic repeats the idea just saved in the earnings topic, so it says so.
        legacy_draft = self.cli("framing", request, *legacy_selection, "--distinct-from", profile_id)
        self.assertEqual(legacy_draft["output"]["brief"]["topic_id"], "equity-events")
        command = ("--profile", profile_id, "--revision", "1", "framing", *legacy_selection,
                   "--operation-id", "switch-discovery-topic")
        switched = self.cli(*command)
        self.assertEqual(self.cli(*command)["run_id"], switched["run_id"])
        self.assertEqual(switched["output"]["brief"]["topic_id"], "equity-events")
        self.assertNotIn(switched["output"]["profile_id"], (profile_id, legacy_draft["output"]["profile_id"]))

        command = ("--profile", profile_id, "--revision", "1", "--topic", "equity-events",
                   "framing", "--operation-id", "switch-topic",
                   "--distinct-from", profile_id,
                   "--distinct-from", legacy_draft["output"]["profile_id"])
        switched_topic = self.cli(*command)
        self.assertEqual(self.cli(*command)["run_id"], switched_topic["run_id"])
        self.assertEqual(switched_topic["output"]["brief"]["topic_id"], "equity-events")
        self.assertNotEqual(switched_topic["output"]["profile_id"], profile_id)
        old = profiles.get_profile(self.state, profile_id)
        saved = profiles.get_profile(self.state, switched_topic["output"]["profile_id"])
        self.assertEqual(saved["original_question"], old["research"]["question"])
        self.assertIsNone(saved["discovery"])
        self.assertEqual(saved["research"]["risk"], profiles.get_topic(self.state, "equity-events")["defaults"]["risk"])
        self.assertEqual(len(profiles.list_profiles(self.state)), 4)

    def test_framing_inherits_unregistered_legacy_discovery_context(self):
        context = profiles.legacy_context(ROOT / "profiles/equity-events.json")
        context["desk"] = "Issuer earnings"
        path = self.state / "legacy-profile.json"
        path.write_text(encode(context), encoding="utf-8")
        discovery = self.cli("--profile", path, "discovery", ROOT / "examples/packet.json",
                             "--fixture", ROOT / "examples/discovery-replay.json")
        draft = self.cli("framing", ROOT / "examples/equity-request.json",
                         "--from-run", discovery["run_id"], "--candidate", "lead")
        profile = profiles.get_profile(self.state, draft["output"]["profile_id"])
        self.assertEqual(profile["topic_id"], profiles.context_topic_id(context))
        self.assertEqual(profile["topic_snapshot"]["name"], context["desk"])

    def test_changed_implementation_requires_a_new_profile_revision(self):
        original = self.create()
        draft = profiles.frame(original)
        approved = research.approve(draft, draft["brief_sha256"], "Synthetic reviewer", original)
        changed = {**profiles.implementation(original["research"]["analysis_method"]), "implementation_sha256": "0" * 64}
        # The new version has been reviewed into the catalog. Without that, scope refuses the rebinding.
        with (patch("kit.profiles.implementation", return_value=changed),
              patch.dict(scope.METHODS["paired_event_change"], implementations=("0" * 64,))):
            self.assertEqual(profiles.frame(original)["execution_readiness"], profiles.IMPLEMENTATION_CHANGED)
            with self.assertRaisesRegex(ValueError, "no longer matches its installed implementation"):
                research.work_order(approved, original)
            # A revision with no other change binds the implementation installed now.
            rebound = profiles.revise_profile(self.state, original["profile_id"], {}, 1, "rebind")
            self.assertEqual(profiles.frame(rebound)["execution_readiness"], "ready")
        self.assertEqual(profiles.frame(original)["execution_readiness"], "ready")

    def test_legacy_approval_and_topic_configuration_remain_readable(self):
        context = profiles.legacy_context(ROOT / "profiles/equity-events.json")
        legacy = research.frame(self.request, context)
        approved = research.approve(legacy, legacy["brief_sha256"], "Synthetic reviewer")
        journal = Journal(self.state)
        self.addCleanup(journal.db.close)
        info = {"status": "off", "factory": "framing"}
        draft_id = journal.start("framing", "framing", None, {"desk": context}, info)
        journal.finish(draft_id, "ok", legacy, info, {"criteria": "framing/v1"})
        approval_id = journal.start("framing", "approve", draft_id, {"desk": context}, info)
        journal.finish(approval_id, "ok", {**approved, "draft_id": draft_id}, info, {"criteria": "approve/v1"})
        order = self.cli("order", "--approval", approval_id)
        self.cli("split-dataset", "synthetic-equity-events", "--training-through", "2026-06-04")
        report = self.cli("study", order["run_id"], "--dataset-id", "synthetic-equity-events")
        self.assertEqual(report["status"], "ok")
        self.assertEqual(journal.get(draft_id)["output"], legacy)
        path = self.state / "topics/topic-old-topic.json"
        path.parent.mkdir()
        path.write_text(encode({**context, "topic_id": "old-topic"}))
        self.assertEqual(profiles.get_topic(self.state, "old-topic")["defaults"]["analysis_method"], context["recipe"])


if __name__ == "__main__":
    unittest.main()

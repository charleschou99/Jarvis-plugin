"""Jarvis takes new work about financial markets only, at every place that writes, and keeps its history."""
from contextlib import closing, redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import approval, datasets, engine, interpretations, outcomes, profiles, recipe_review, retrieval, scope, views
from kit.store import Journal, read
from review_queue import ReviewQueue
from run import main

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

FIXTURES = ROOT / "tests/fixtures"
_spec = importlib.util.spec_from_file_location("scope_history", FIXTURES / "history.py")
history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(history)

INDEX, EQUITY, AB = (read(ROOT / "examples" / f"{name}-request.json") for name in ("index", "equity", "software-ab"))
HOSPITAL = {**INDEX, "question": "Did the blood pressure of ward patients change after the new diet started?",
            "hypothesis": "Patients on the new diet have lower blood pressure than matched patients.",
            "universe": "Hospital patients with two readings", "population": "Hospital ward patients"}
STRUCTURE = read(FIXTURES / "scope-structure.json")
WORDS = ("blood pressure", "checkout", "ward patients", "variant b")
MESSAGE = "finance-only scope"


def dump(state):
    """Every stored row and file except the denial log."""
    found = {}
    for path in sorted(Path(state).rglob("*")) if Path(state).exists() else ():
        if path.name.startswith("scope-denials") or path.is_dir() or path.suffix in (".sqlite3-shm", ".sqlite3-wal"):
            continue
        if path.suffix == ".sqlite3":
            with closing(sqlite3.connect(path)) as db:
                tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                rows = {(path.name, table): db.execute(f'SELECT * FROM "{table}"').fetchall() for table in tables}
                found.update({key: value for key, value in rows.items() if value and key[1] != "sqlite_sequence"})
        else:
            found[str(path.relative_to(state))] = path.read_bytes()
    return found


def denials(state):
    path = Path(state) / "scope-denials.sqlite3"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT decision, action, reason, subject, at FROM scope_denials ORDER BY seq").fetchall()


class ScopeCase(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "state"

    def refused(self, call, reason=None):
        """The call is refused with a useful message, writes no business row and leaves one plain denial."""
        before, logged = dump(self.state), len(denials(self.state))
        with self.assertRaises(ValueError) as caught:
            result = call()
            self.fail(f"Accepted: {str(result)[:200]}")
        self.assertIn(MESSAGE, str(caught.exception))
        self.assertEqual(dump(self.state), before)
        added = denials(self.state)[logged:]
        self.assertEqual(len(added), 1, added)
        self.assertEqual(added[0][0], "denied")
        if reason:
            self.assertEqual(added[0][2], reason)
        for word in WORDS:
            self.assertNotIn(word, json.dumps(added).lower())
        return str(caught.exception)

    def run_ok(self, action, **options):
        result = engine.operate(self.state, action, **options)
        self.assertEqual(result.get("status", "ok"), "ok", result)
        return result

    def approved_order(self, request, topic, operation="idea"):
        draft = self.run_ok("framing", request=request, topic=topic, operation_id=operation)
        approved = self.run_ok("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="Synthetic reviewer")
        return self.run_ok("order", parent=approved["run_id"])["run_id"]


class NewWork(ScopeCase):
    def test_topics_need_a_market(self):
        create = profiles.create_topic
        self.refused(lambda: create(self.state, "shop", "Shop experiments", "Checkout button conversion"), "topic_subject")
        self.refused(lambda: create(self.state, "misc", "Finance", "Finance"), "market_missing")
        with self.subTest("a market label does not rescue another field"):
            self.refused(lambda: create(self.state, "ward", "Ward studies", "Blood pressure of hospital patients", market=["equities"]), "topic_subject")
        self.refused(lambda: create(self.state, "odd", "Odd", "Some market", market=["finance"]), "market_invalid")
        saved = create(self.state, "liquidity", "Trading conditions", "Execution quality", market=["etfs", "equities"])
        self.assertEqual(saved["market"], ["equities", "etfs"])
        self.assertEqual(create(self.state, "liquidity", "Trading conditions", "Execution quality", market=["equities", "etfs"]), saved)

    def test_profiles_are_refused_whatever_the_label(self):
        create = profiles.create_profile
        for name, topic, body in (("ab", "software-ab", AB), ("ab in general", "general", AB), ("ab as options", "index-options", AB),
                                  ("ward as options", "index-options", HOSPITAL), ("ward as equities", "equity-events", HOSPITAL),
                                  ("ward in general", "general", HOSPITAL), ("finance in general", "general", history.DIVIDEND)):
            with self.subTest(name):
                self.refused(lambda: create(self.state, topic, body, name.replace(" ", "-")))

    def test_every_part_must_fit_one_method(self):
        create = profiles.create_profile
        vague = {"universe": "The observed units", "population": "The observed units"}
        for part, changes, reason in (
                ("population", {"universe": "Hospital patients with two readings"}, "subject"),
                ("a vague population", vague, "securities"),
                ("measure", {"metric": "systolic reading"}, "measure"),
                ("unit", {"unit": "millimetres of mercury"}, "unit"),
                ("question", {**vague, "question": "What changed after the event?", "hypothesis": "It went up."}, "securities"),
                ("a finance label", {**vague, "question": "This is a finance study. What changed?", "hypothesis": "It went up."}, "securities"),
                ("asset class", {"universe": "Crude oil futures", "population": "Crude oil futures"}, "asset_class"),
                ("stated market", {"market": ["etfs"], "universe": "S&P 500 index options", "population": "S&P 500 index options"}, "asset_class"),
                ("market outside the topic", {"market": ["credit"]}, "market_outside_topic"),
                ("unknown market", {"market": ["finance"]}, "market_invalid"),
                ("measured quantity", {"question": "Does the diet lower blood pressure?", "hypothesis": "", "universe": "US equities", "population": "US equities"}, "subject"),
                ("measured quantity as the metric", {"metric": "conversion rate"}, "measure"),
                ("method", {"analysis_method": read(ROOT / "recipes/software-ab.json")}, "method")):
            with self.subTest(part):
                self.refused(lambda: create(self.state, "index-options", {**INDEX, **changes}, "part-" + part.replace(" ", "-")), reason)
        self.assertEqual(create(self.state, "index-options", INDEX, "whole")["revision"], 1)

    def test_a_universe_of_options_is_traded_unless_it_is_a_choice(self):
        for universe, accepted in (("Synthetic large-company options", True), ("sector options", True), ("treatment options", False), ("payment options", False)):
            with self.subTest(universe=universe):
                self.assertEqual(bool(scope._TRADED.search(universe)), accepted)

    def test_a_revision_cannot_leave_finance(self):
        saved = profiles.create_profile(self.state, "index-options", INDEX, "idea")
        changes = {key: HOSPITAL[key] for key in ("question", "hypothesis", "universe", "population")}
        self.refused(lambda: profiles.revise_profile(self.state, saved["profile_id"], changes, 1, "drift"))
        self.assertEqual(profiles.revise_profile(self.state, saved["profile_id"], {"risk": "Timing"}, 1, "fine")["revision"], 2)

    def test_framing_is_refused_before_a_run_is_recorded(self):
        for number, (topic, body) in enumerate(((None, AB), (None, HOSPITAL), ("index-options", HOSPITAL), ("equity-events", AB), ("software-ab", AB), ("general", INDEX))):
            with self.subTest(topic=topic):
                self.refused(lambda: engine.operate(self.state, "framing", request=body, topic=topic, operation_id=f"frame-{number}"))
        self.assertEqual(self.run_ok("framing", request=INDEX, operation_id="known")["output"]["brief"]["topic_id"], "index-options")

    def test_no_topic_is_never_routed_to_general(self):
        message = self.refused(lambda: engine.operate(self.state, "framing", request=history.DIVIDEND), "no_topic")
        for name in ("index-options", "equity-events"):
            self.assertIn(name, message)

    def test_the_command_line_refuses_too(self):
        path = self.state.parent / "request.json"
        path.write_text(json.dumps(HOSPITAL), encoding="utf-8")
        for args in (("--topic", "index-options", "create-profile", path, "--operation-id", "one"),
                     ("--topic", "index-options", "framing", path), ("framing", path), ("create-profile", path, "--operation-id", "two")):
            with self.subTest(args[-2]):
                before, out, err = dump(self.state), io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    status = main(["--state", str(self.state), "--trace", "off", *map(str, args)])
                self.assertNotEqual(status, 0)
                self.assertIn(MESSAGE, out.getvalue() + err.getvalue())
                self.assertEqual(dump(self.state), before)

    def test_users_cannot_be_split(self):
        self.refused(lambda: engine.operate(self.state, "split-dataset", dataset_id="synthetic-software-ab", **history.SPLIT), "split_kind")
        db = Journal(self.state)
        try:
            self.refused(lambda: datasets.split_users(db, datasets.registry(ROOT), "synthetic-software-ab", "user_id", 70), "split_kind")
        finally:
            db.db.close()

    def test_discovery_needs_a_supported_topic_and_theme(self):
        packet = read(ROOT / "examples/packet.json")
        other = {**packet, "theme": "Which checkout button converts more visitors?"}
        def discover(topic, body):
            return engine.operate(self.state, "discovery", topic=topic, packet=body, fixture=ROOT / "examples/discovery-replay.json")
        self.refused(lambda: discover("software-ab", packet), "topic_history_only")
        self.refused(lambda: discover(None, packet), "no_topic")
        self.refused(lambda: discover("index-options", other), "subject")
        self.assertEqual(discover("index-options", packet)["status"], "ok")

    def test_recipe_review_needs_a_cataloged_method(self):
        saved = profiles.create_profile(self.state, "index-options", INDEX, "idea")
        db = Journal(self.state)
        try:
            self.refused(lambda: recipe_review.prepare(ROOT, db, saved, "software-ab.json", "synthetic-software-ab", [], []), "method")
        finally:
            db.db.close()
        self.refused(lambda: engine.operate(self.state, "recipe-review", profile=saved["profile_id"], revision=1, recipe="software-ab.json",
                                            dataset_id="synthetic-software-ab", file=[], check=[]), "method")

    def test_a_changed_implementation_is_a_different_method(self):
        saved = profiles.create_profile(self.state, "index-options", INDEX, "idea")
        changed = {**profiles.implementation(saved["research"]["analysis_method"]), "implementation_sha256": "0" * 64}
        with patch("kit.profiles.implementation", return_value=changed):
            self.refused(lambda: profiles.revise_profile(self.state, saved["profile_id"], {}, 1, "rebind"), "method_version")

    def test_reading_writes_nothing(self):
        self.assertTrue(profiles.list_topics(self.state))
        self.assertEqual(profiles.list_profiles(self.state), [])
        retrieval.search(self.state, query="Did checkout conversion improve?")
        self.assertFalse(self.state.exists())

    def test_the_denial_log_only_grows(self):
        self.refused(lambda: profiles.create_profile(self.state, "general", AB, "ab"))
        self.refused(lambda: profiles.create_profile(self.state, "index-options", HOSPITAL, "ward"))
        # Text where an ID belongs is dropped, so a caller cannot store a sentence through it.
        self.refused(lambda: engine.operate(self.state, "split-dataset", dataset_id="Blood pressure of ward patients", **history.SPLIT))
        self.assertEqual(denials(self.state)[-1][3], "{}")
        with closing(sqlite3.connect(self.state / "scope-denials.sqlite3")) as db:
            for change in ("UPDATE scope_denials SET reason='x'", "DELETE FROM scope_denials"):
                with self.assertRaisesRegex(sqlite3.Error, "append-only"):
                    db.execute(change)
        self.assertTrue(all(row[4] for row in denials(self.state)))


class ChallengeMethod(ScopeCase):
    """The held windows recipe is a challenge input: synthetic rows only, and never a validated conclusion."""
    def setUp(self):
        super().setUp()
        self.config = read(ROOT / "recipes/held-windows.json")
        self.request = {"question": "Did S&P 500 index returns over five sessions depend on the day of entry?",
                        "hypothesis": "S&P 500 index returns are the same for odd and even days.",
                        "universe": "The S&P 500 index", "population": "Sessions of the S&P 500 index", "window": "Five sessions",
                        "metric": self.config["measure"], "unit": "index points", "benchmark": self.config["benchmark"],
                        "test": "Compare mean returns.", "deliverable": "Mean returns", "risk": "Few windows", "round_trip_cost": "0.10",
                        "analysis_method": self.config}

    def dataset(self, evidence):
        path = FIXTURES / "held-windows-synthetic-v1.csv"
        entry = {"kind": "observations", "path": str(path), "source": "Synthetic index", "version": "1",
                 "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), **evidence}
        manifest = self.state.parent / "datasets.json"
        manifest.write_text(json.dumps({"held": entry}), encoding="utf-8")
        patcher = patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(manifest)})
        patcher.start()
        self.addCleanup(patcher.stop)
        with path.open(encoding="utf-8") as stream:
            exits = sorted(line.split(",")[1] for line in list(stream)[1:])
        self.run_ok("split-dataset", dataset_id="held", training_through=exits[len(exits) // 2], date_column="exit_date")

    def test_real_evidence_is_refused(self):
        order = self.approved_order(self.request, "index-options")
        self.dataset({})
        self.refused(lambda: engine.operate(self.state, "study", parent=order, dataset_id="held"), "source_class")

    def test_a_synthetic_result_cannot_be_validated(self):
        order = self.approved_order(self.request, "index-options")
        self.dataset({"evidence": "synthetic"})
        study = self.run_ok("study", parent=order, dataset_id="held")
        finding, = outcomes.findings(self.state, run_id=study["run_id"])
        def record(conclusion):
            return interpretations.record(self.state, operation_id="read-" + conclusion, run_id=study["run_id"], evidence_sha256=finding["evidence_sha256"],
                                          conclusion=conclusion, rationale="Synthetic.", revisit="New data.")
        self.refused(lambda: record("validated"), "challenge_promotion")
        self.assertEqual(record("inconclusive")["conclusion"], "inconclusive")


class OldRecords(ScopeCase):
    def setUp(self):
        super().setUp()
        self.ids = history.restore(self.state)

    def test_history_reads_as_it_did(self):
        old, before = self.ids["study"], dump(self.state)
        profile_id = old["draft"]["profile_id"]
        found = json.loads(json.dumps(outcomes.findings(self.state, profile_id=profile_id)))
        # These studies predate the method archive. The finding now also says that the installed code reproduced them.
        self.assertEqual([item.pop("replay") for item in found], [{"runtime": "installed", "archive": None}] * 2)
        self.assertEqual(found, self.ids["expected"]["findings"])
        self.assertEqual({item["evidence_status"] for item in self.ids["expected"]["findings"]}, {"verified"})
        view = views.build_view(self.state, profile_id=profile_id)
        self.assertEqual((view["selected_view"], len(view["runs"])), ("generic_metrics", 2))
        recalled = interpretations.recall(self.state, run_id=old["holdout"])["findings"][0]
        self.assertEqual((recalled["evidence_status"], recalled["conclusion"]), ("verified", "promising"))
        journal = Journal.reader(self.state)
        try:
            self.assertTrue(engine.require_approval(journal, old["approval"]))
        finally:
            journal.db.close()
        for item in profiles.list_profiles(self.state):
            self.assertNotIn("error", item)
            profiles.validate_profile(profiles.get_profile(self.state, item["profile_id"]))
        self.assertLessEqual({"software-ab", "general", "field-notes", "market-structure"}, set(profiles.list_topics(self.state)))
        # Opening an older interpretation or review store may add nothing to it.
        self.assertEqual(dump(self.state), before)
        self.assertEqual(denials(self.state), [])

    def steps(self):
        draft = self.ids["draft"]["draft"]
        return {"approve": lambda: engine.operate(self.state, "approve", parent=draft["run_id"], hash=draft["brief_sha256"], reviewer="Synthetic reviewer"),
                "order": lambda: engine.operate(self.state, "order", parent=self.ids["approval"]["approval"]),
                "study": lambda: engine.operate(self.state, "study", parent=self.ids["order"]["order"], dataset_id="synthetic-software-ab")}

    def test_old_drafts_approvals_and_orders_take_no_new_step(self):
        for name, step in self.steps().items():
            with self.subTest(name):
                self.refused(step)
        with self.subTest("freeze"):
            self.refused(lambda: engine.operate(self.state, "freeze-training", run=self.ids["study"]["training"]))
        with self.subTest("frame again"):
            self.refused(lambda: engine.operate(self.state, "framing", profile=self.ids["draft"]["draft"]["profile_id"], revision=1))
        with self.subTest("revise"):
            self.refused(lambda: profiles.revise_profile(self.state, self.ids["draft"]["draft"]["profile_id"], {"risk": "Timing"}, 1, "revise"))

    def test_each_step_decides_scope_again_when_it_runs(self):
        """The check before journaling skips records it cannot read. The step itself must not."""
        # The saved study froze its data under every ID, so the old order runs against other rows with their own split.
        path = self.state.parent / "other-users.csv"
        path.write_bytes((ROOT / "examples/software-ab.csv").read_bytes().replace(b"\nuser", b"\nother"))
        manifest = self.state.parent / "datasets.json"
        manifest.write_text(json.dumps({"ab-copy": {"kind": "observations", "path": str(path), "source": "Synthetic", "version": "1", "evidence": "synthetic",
                                                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}}), encoding="utf-8")
        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(manifest)}):
            with patch.object(datasets, "scope", create=True):
                engine.operate(self.state, "split-dataset", dataset_id="ab-copy", **history.SPLIT)
            steps = self.steps()
            steps["study"] = lambda: engine.operate(self.state, "study", parent=self.ids["order"]["order"], dataset_id="ab-copy")
            self.check_steps_alone(steps)

    def check_steps_alone(self, steps):
        for name, step in steps.items():
            with self.subTest(name), patch.object(engine, "scope_check", create=True):
                result = step()
                self.assertEqual(result["status"], "failed")
                self.assertIn(MESSAGE, result["output"]["error"])

    def test_the_review_page_cannot_approve_an_old_draft(self):
        queue, draft = ReviewQueue(self.state), self.ids["draft"]["draft"]
        journal = Journal.reader(self.state)
        try:
            request = approval.review_request(draft["run_id"], journal.get(draft["run_id"])["output"])
            later = self.ids["approval"]["draft"]["run_id"]
            other = approval.review_request(later, journal.get(later)["output"])
        finally:
            journal.db.close()
        decision = {"brief_sha256": request["brief_sha256"], "reviewer": "Synthetic reviewer"}
        self.refused(lambda: queue.decide(draft["run_id"], decision, lambda _: request, lambda *_: None, lambda *_: "0" * 32))
        self.refused(lambda: queue.submit(other))
        noted = queue.decide(draft["run_id"], {"brief_sha256": request["brief_sha256"], "feedback": "Closed."}, lambda _: request, lambda *_: None, None)
        self.assertEqual(noted["status"], "changes_requested")

    def test_an_old_result_cannot_be_promoted(self):
        finding = next(item for item in self.ids["expected"]["findings"] if item["run_id"] == self.ids["study"]["holdout"])
        self.refused(lambda: interpretations.record(self.state, operation_id="promote", run_id=finding["run_id"], evidence_sha256=finding["evidence_sha256"],
                                                    conclusion="validated", rationale="It won.", revisit="Never."))

    def test_an_older_custom_topic_works_once_its_market_is_declared(self):
        idea = {"question": "Do bid-ask spreads of small caps widen into the close?"}
        create = lambda: profiles.create_profile(self.state, "market-structure", idea, "idea")
        self.assertIn("market", self.refused(create, "topic_undeclared"))
        path = self.state / "topics/topic-market-structure.json"
        original = path.read_bytes()
        declare = lambda market: profiles.create_topic(self.state, "market-structure", "Market structure", "Liquidity and execution quality", market=market)
        self.assertEqual(declare(["equities"])["market"], ["equities"])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(create()["topic_id"], "market-structure")
        self.assertEqual(profiles.get_topic(self.state, "market-structure")["market"], ["equities"])
        with self.assertRaises(ValueError):
            declare(["credit"])
        self.refused(lambda: profiles.create_topic(self.state, "field-notes", "Field notes", "Interview themes", market=["equities"]), "topic_subject")

    def test_a_general_idea_moves_by_naming_the_earlier_profile(self):
        body = history.DIVIDEND
        first = self.refused(lambda: profiles.create_profile(self.state, "general", body, "again"), "topic_history_only")
        self.assertIn("distinct_from", first)
        old, body = self.ids["dividend"]["draft"]["profile_id"], body
        try:
            moved = profiles.create_profile(self.state, "equity-events", body, "moved")
        except ValueError as exc:
            self.assertIn(old, str(exc))
            moved = profiles.create_profile(self.state, "equity-events", body, "moved", distinct_from=[old])
        self.assertEqual(moved["topic_id"], "equity-events")


class Wording(ScopeCase):
    def ask(self, topic, question, number, **settings):
        if isinstance(topic, list):
            name = "custom-" + "-".join(topic)
            profiles.create_topic(self.state, name, name, "Custom market", market=topic)
            topic = name
        # The duplicate gate is another decision, so ask each question of an empty journal.
        with patch.object(profiles, "find_duplicates", return_value=[]):
            return profiles.create_profile(self.state, topic, {"question": question, **settings}, f"q-{topic}-{number}")

    def test_ordinary_financial_questions_are_accepted(self):
        """A question that names no instrument gets one short question back, and the answer is enough."""
        for name in ("scope-questions.json", "scope-questions-unseen.json"):
            for number, (topic, question) in enumerate(json.loads((FIXTURES / name).read_text(encoding="utf-8"))["accept"]):
                with self.subTest(question):
                    key = f"{len(name)}-{number}"
                    try:
                        self.assertEqual(self.ask(topic, question, key)["revision"], 1)
                    except ValueError as exc:
                        self.assertIn("Which securities is this about?", str(exc))
                        assets = topic if isinstance(topic, list) else list(scope.TOPIC_ASSETS[topic])
                        self.assertEqual(self.ask(topic, question, key, market=assets)["revision"], 1)

    def test_a_universe_of_listed_companies_is_enough_in_any_industry(self):
        for number, (topic, question, universe) in enumerate(STRUCTURE["finance"]):
            with self.subTest(question):
                self.assertEqual(self.ask(topic, question, f"f{number}", universe=universe)["revision"], 1)

    def test_a_traded_universe_does_not_rescue_a_measured_quantity(self):
        for number, (topic, question, universe) in enumerate(STRUCTURE["measured"]):
            with self.subTest(question):
                self.refused(lambda: self.ask(topic, question, f"m{number}", universe=universe), "subject")
        for number, question in enumerate(STRUCTURE["bare"]):
            with self.subTest(question):
                self.refused(lambda: self.ask("equity-events", question, f"b{number}"))

    def test_a_stated_market_stands_in_for_the_universe_and_reaches_the_brief(self):
        question = {"question": "Do they give it back within a week?"}
        self.refused(lambda: profiles.create_profile(self.state, "equity-events", question, "bare"), "securities")
        saved = profiles.create_profile(self.state, "equity-events", {**question, "market": ["equities"]}, "stated")
        self.assertEqual(profiles.frame(saved)["brief"]["market"], ["equities"])
        plain = profiles.create_profile(self.state, "equity-events", {**question, "universe": "US-listed airlines"}, "plain",
                                        distinct_from=[saved["profile_id"]] if profiles.find_duplicates(
                                            self.state, "equity-events", {**saved["research"], "universe": "US-listed airlines"}) else None)
        self.assertNotIn("market", plain["research"])
        self.assertNotIn("market", profiles.frame(plain)["brief"])
        self.refused(lambda: profiles.revise_profile(self.state, saved["profile_id"], {"market": ["fx"]}, 1, "leave"), "market_outside_topic")
        with self.assertRaisesRegex(ValueError, "on the topic itself"):
            profiles.create_topic(self.state, "defaulted", "Defaulted", "Listed shares", defaults={"market": ["equities"]}, market=["equities"])

    def test_crypto_is_its_own_market(self):
        idea = {"question": "Does BTCUSDT return more on days after a close above its 20-day average?", "universe": "BTCUSDT spot on Binance"}
        saved = profiles.create_topic(self.state, "coins", "Bitcoin spot signals", "Daily signals on BTCUSDT spot")
        self.assertEqual(saved["market"], ["crypto"])
        self.assertEqual(profiles.create_profile(self.state, "coins", idea, "coin")["topic_id"], "coins")
        profiles.create_topic(self.state, "money", "Currencies", "Spot exchange rates", market=["fx"])
        for number, universe in enumerate(("BTCUSDT spot on Binance", "BTC/USD spot", "BTCUSD", "Bitcoin")):
            with self.subTest(universe=universe):
                self.assertEqual(scope.named(universe), {"crypto"})
                self.refused(lambda: profiles.create_profile(self.state, "money", {**idea, "universe": universe}, f"fx-{number}"), "asset_class")
        self.refused(lambda: profiles.create_profile(self.state, "equity-events", idea, "equity"), "asset_class")
        self.refused(lambda: profiles.create_profile(self.state, "coins", {**idea, "universe": "US-listed airlines", "market": ["equities"]}, "air"), "market_outside_topic")
        with self.subTest("a crypto topic does not rescue another field"):
            self.refused(lambda: profiles.create_profile(self.state, "coins", {**idea, "question": "Does the diet lower blood pressure?"}, "diet"), "subject")

    def test_other_coins_are_crypto_and_never_fx(self):
        for universe in ("SOLUSD", "SOL/USD", "XRPUSD", "BNBUSD", "ADAUSD", "XBTUSD", "BTCJPY", "WBTCUSD", "DOGE-USD", "SOLUSDT spot on Binance",
                         "PEPEUSDT", "ETH/BTC", "USDT", "Solana spot"):
            with self.subTest(universe=universe):
                self.assertEqual(scope.named(universe), {"crypto"})
        for universe in ("EURUSD", "USDJPY", "GBP/USD", "EURJPY", "USD/CNH", "USDMXN", "XAUUSD"):
            with self.subTest(universe=universe):
                self.assertEqual(scope.named(universe), {"fx"})
        with self.subTest("a pair nobody listed is not taken for a currency"):
            self.assertEqual(scope.named("QQZUSD"), set())
        profiles.create_topic(self.state, "money", "Currencies", "Spot exchange rates", market=["fx"])
        for number, universe in enumerate(("SOLUSD", "XRPUSD", "QQZUSD")):
            with self.subTest(refused=universe):
                idea = {"question": f"Does {universe} return more after a close above its 20-day average?", "universe": universe}
                self.refused(lambda: profiles.create_profile(self.state, "money", idea, f"coin-{number}"), "securities" if universe == "QQZUSD" else "asset_class")

    def test_companies_and_funds_that_deal_in_crypto_stay_equities_and_etfs(self):
        for universe, expected in (("US-listed bitcoin miners", set()), ("Listed crypto companies", set()), ("Spot bitcoin ETFs", {"etfs"}),
                                   ("US-listed BTC miners", set()), ("BTC mining companies", set()), ("Spot BTC ETFs", {"etfs"}), ("ETH funds", set()),
                                   ("EURUSD", {"fx"}), ("USD/JPY", {"fx"}), ("Cryptography textbooks", set())):
            with self.subTest(universe=universe):
                self.assertEqual(scope.named(universe), expected)
        idea = {"question": "Do bitcoin miners fall after a halving?", "universe": "US-listed bitcoin miners"}
        self.assertEqual(profiles.create_profile(self.state, "equity-events", idea, "miners")["topic_id"], "equity-events")

    def test_the_members_of_an_index_are_equities(self):
        for number, universe in enumerate(("S&P 500 constituents", "Russell 3000 companies")):
            with self.subTest(universe):
                self.assertEqual(self.ask("equity-events", "Do losers bounce?", f"i{number}", universe=universe, market=["equities"])["revision"], 1)
        self.refused(lambda: self.ask("equity-events", "Do losers bounce?", "index", universe="S&P 500 index", market=["equities"]), "asset_class")

    def test_other_and_ambiguous_questions_are_refused(self):
        for name in ("scope-questions.json", "scope-questions-unseen.json"):
            for number, question in enumerate(json.loads((FIXTURES / name).read_text(encoding="utf-8"))["refuse"]):
                for topic in ("index-options", "equity-events"):
                    with self.subTest(question, topic=topic):
                        self.refused(lambda: self.ask(topic, question, f"{len(name)}-{number}"))


EQUITY_TOPIC, RETURN, EVENT = scope.TOPIC_ASSETS["equity-events"], "Monthly return after costs", "Five-day abnormal return"
# What trades and what is measured decide. Universe, population, topic, stated market, and whether it is taken.
TRADED = (
    ("US-listed crude oil producers", "", EQUITY_TOPIC, None, True), ("Shares of crude oil shippers", "", EQUITY_TOPIC, ["equities"], True),
    ("Listed software sellers holding bitcoin", "", EQUITY_TOPIC, None, True), ("Listed landlords without corporate bonds", "", EQUITY_TOPIC, None, True),
    ("Publicly traded exporters in years of large currency moves", "", EQUITY_TOPIC, None, True), ("US-listed airlines", "Crude oil shock days", EQUITY_TOPIC, None, True),
    ("S&P 500 companies ranked by their credit spreads", "", EQUITY_TOPIC, None, True), ("Crude oil futures", "Contracts whose price follows airline stocks", ("commodities",), None, True),
    ("Orange juice futures", "", ("commodities",), None, True), ("Options on US-listed airlines", "Airlines with large crude oil bills", ("listed-options",), None, True),
    ("Crude oil futures", "", ("equities", "commodities"), ["equities"], False), ("US-listed airlines", "Front-month crude oil futures", EQUITY_TOPIC, None, False),
    ("US-listed banks", "Treasury bonds held by them", EQUITY_TOPIC, None, False), ("Contracts that are crude oil futures", "", EQUITY_TOPIC, ["equities"], False),
    ("Bitcoin and ether, ranked by their correlation with US stocks", "", EQUITY_TOPIC, ["equities"], False), ("G10 currencies, weighted by equities volatility", "", EQUITY_TOPIC, None, False),
    ("Listed commodity futures", "", EQUITY_TOPIC, None, False), ("Shares of US airlines", "", ("commodities",), ["commodities"], False),
    ("Banks sorted by the government bonds they own", "", ("rates",), None, False), ("Airlines that do not hedge crude oil", "", ("commodities",), None, False),
)
# Changes to a study of the monthly return of US-listed retailers, and whether it is taken.
OUTCOMES = (
    ({"question": "Do retailers whose websites gain visitors beat those that lose visitors?"}, True), ({"question": "Rank them by wait times and hold the shortest."}, True),
    ({"question": "Does the infection rate foretell share prices of retailers?"}, True), ({"hypothesis": "The first by children per shop return more."}, True),
    ({"hypothesis": "The market learns slowly of visitors, so returns drift."}, True), ({"test": "Regress returns on the count of visitors."}, True),
    ({"metric": "Rank correlation of page views with next-month return"}, True), ({"metric": "Return of the top third by accident rate minus the bottom third"}, True),
    ({"specification": {"mechanism": {"kind": "statement", "text": "Students buy first and tell others."}}}, True),
    ({"specification": {"assumptions": {"kind": "list", "items": ["Patients are counted the same way each year."]}}, "question": "Do clinic shares with more patients earn higher returns?"}, True),
    ({"specification": {"assumptions": {"kind": "list", "items": ["Patients keep to the diet."]}}}, False),
    ({"specification": {"mechanism": {"kind": "statement", "text": "The diet lowers the blood pressure of patients."}}}, False),
    ({"question": "Do higher share prices raise the blood pressure of traders?"}, False), ({"question": "Do stock returns predict test scores?"}, False),
    ({"question": "Do retailers' visitors stay longer when music plays?"}, False), ({"question": "Do patients return to work sooner after surgery?"}, False),
    ({"question": "Do wounds dressed by nurses heal faster?"}, False), ({"question": "Do students own more stocks after a course?"}, False),
    ({"hypothesis": "Pupils in small classes read faster."}, False), ({"test": "Compare the mean cholesterol of both groups."}, False),
    ({"metric": "Rank correlation of the monthly return with exam results"}, False), ({"metric": "Rank correlation of returns with voters' trust"}, False),
    ({"universe": "Patients of US-listed hospital operators"}, False), ({"population": "Pupils sorted by age"}, False),
    ({"specification": {"falsifier": {"kind": "statement", "text": "The heart rate of the runners does not fall."}}}, False),
)


class Structure(unittest.TestCase):
    """The signal, the reason and the way of choosing never decide whether a study is finance. The outcome and what trades do."""
    def taken(self, research, assets=tuple(scope.ASSET_CLASSES)):
        try:
            scope.check(research, assets)
        except scope.ScopeError:
            return False
        return True

    def test_the_market_is_what_trades_and_not_how_it_was_chosen(self):
        for universe, population, assets, market, expected in TRADED:
            with self.subTest(universe, population=population, market=market):
                research = {"question": "Do the first win?", "universe": universe, "population": population, "metric": EVENT, **({"market": market} if market else {})}
                self.assertEqual(self.taken(research, assets), expected)

    def test_the_outcome_has_to_be_of_a_market_and_the_signal_need_not(self):
        for changes, expected in OUTCOMES:
            with self.subTest(changes):
                self.assertEqual(self.taken({"question": "Does it pay?", "universe": "US-listed retailers", "metric": RETURN, **changes}), expected)

    def test_a_score_column_may_hold_anything_and_an_outcome_column_may_not(self):
        method = read(ROOT / "recipes/prediction_rank.json")
        for role, column, expected in (("score", "patients_in_trials", True), ("score", "latency_ms", True), ("outcome_column", "test_score", False), ("outcome_column", "sleep_hours", False)):
            with self.subTest(role, column=column):
                old = "score" if role == "score" else method[role]
                changed = {**method, role: {"kind": "column", "column": column} if role == "score" else column, "required_inputs": [column if name == old else name for name in method["required_inputs"]]}
                self.assertEqual(self.taken({"question": "Does it pay?", "universe": "US-listed retailers", "metric": method["measure"], "unit": "rank correlation", "analysis_method": changed}), expected)

    def test_a_topic_reads_its_market_from_what_trades(self):
        for about, market in (("Shares of parent companies after a spin-off", ["equities"]), ("Do bank shares drift after stress tests?", ["equities"]), ("Airline shares after fuel shocks", ["equities"]),
                              ("US-listed airlines that hedge crude oil", ["equities"]), ("Listed schools ranked by students", ["equities"]), ("Copper futures and gold futures", ["commodities"]),
                              ("Who shares a desk with whom", None), ("Vote shares of parties", None), ("Market shares of phone makers", None), ("Stocks of goods in warehouses", None),
                              ("Listed buildings in London", None), ("Do stock returns change how long traders sleep?", None), ("Do patients of listed hospitals recover?", None)):
            with self.subTest(about):
                try:
                    found = scope.declare("Topic", about)
                except scope.ScopeError:
                    found = None
                self.assertEqual(found, market)


if __name__ == "__main__":
    unittest.main()

"""Under a policy the register of attempts decides on everything and tells only what the request may know.

ana may use the sealed data and ben may not. `CLOSED` is the one answer about a family that ben may not fully see.
"""
from contextlib import closing
import io
import json
import os
import re
import sqlite3
from unittest.mock import patch

from policy_support import ANA, BEN, OPEN_DATA, ROOT, FundCase, gate, known
from spec_support import approve_earlier
from test_attempts import lock
from kit.model import ModelProvider
from daily import agenda, feasibility, reflection, service
from kit import attempts, engine, interpretations, profiles, research, retrieval, standing, views

ABSENT = "f" * 32
UNTESTED = ("untested", "No study run is recorded", "No verified study run.", "No supported match found in the searched history", "no saved matching design was found")


class FamilyCase(FundCase):
    one_class = True

    def setUp(self):
        super().setUp()
        for entry in self.entries.values():
            entry.pop("evidence", None)  # A synthetic result cannot be validated.
        if self.one_class:
            # An answer about a family rests on all its data at once. The policy never lets two data classes with their own
            # collections combine, so here both collections have the same class and ben's grant lacks the second one.
            self.entries["hidden"]["data_class"] = "internal"
            self.policy["data"] = [rule for rule in self.policy["data"] if rule["data_class"] != "sealed"]
        self.registry.write_text(json.dumps(self.entries), encoding="utf-8")
        self.allow_sealed()

    def held(self, order, name="fomc"):
        """Training, freeze and holdout. Returns the holdout run."""
        self.split(name)
        training = self.signed(*self.study(order, name))
        self.signed(self.opening(training))
        return self.signed(*self.study(order, name, "holdout"))

    def locked_order(self, idea, dataset, **changes):
        draft = self.draft(idea, protocol=lock(dataset, **changes))
        approved = self.ok("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--reviewer", "Typed Name")
        approve_earlier(self.state, approved)
        return self.ok("order", "--approval", approved["run_id"])["run_id"]

    def conclude(self, run, conclusion="validated", operation="c"):
        evidence = self.ok("show", run["run_id"])["evidence_sha256"]
        return self.inside(lambda: interpretations.record(self.state, operation_id=operation, run_id=run["run_id"], evidence_sha256=evidence,
                                                          conclusion=conclusion, rationale="Met.", revisit="New data."), "mcp:jarvis_record_conclusion")

    def recalled(self, run):
        return self.inside(lambda: interpretations.recall(self.state, run_id=run["run_id"]))["findings"][0]

    def everywhere(self, run):
        """Every answer about a validated result, as text."""
        calls = {
            "recall": lambda: interpretations.recall(self.state), "view": lambda: views.build_view(self.state, run_ids=[run["run_id"]]),
            "search": lambda: retrieval.search(self.state, query="What does the first idea show?"),
            "daily": lambda: service.daily(self.state, operation_id="morning"),
            "investigate": lambda: service.investigate(self.state, position=1)}
        found = {name: json.dumps(self.inside(call, "mcp:jarvis_daily" if name == "daily" else "mcp:jarvis_recall")) for name, call in calls.items()}
        return {**found, "assess-family": self.cli("assess-family", "--run", run["run_id"])[1]}

    def profile_of(self, draft):
        return draft["output"]["brief"]["profile_id"]

    def neutral(self, run):
        """Check that ben gets the closed answer about this result. Returns all of it."""
        with self.as_user(BEN):
            code, answer = self.cli("assess-family", "--run", run["run_id"])
            self.assertEqual(code, 0, answer)
            self.assertEqual(json.loads(answer)["assessment"], {"decision": "HOLD", "reasons": [attempts.CLOSED]})
            with self.assertRaises(ValueError) as refused:
                self.conclude(run, operation="ben-tries")
            self.assertEqual(str(refused.exception), f"This result cannot be recorded as validated. {attempts.CLOSED}")
        return answer, str(refused.exception)


class HiddenLoserTests(FamilyCase):
    def test_a_person_who_may_see_everything_gets_the_whole_count(self):
        winner = self.held(self.order())
        self.assertEqual(self.conclude(winner)["conclusion"], "validated")
        found = self.ok("assess-family", "--run", winner["run_id"])
        self.assertEqual((found["history"]["raw_attempts"], found["coverage_note"]), (2, gate.COVERAGE))
        with self.as_user(BEN):  # Nothing of this family is closed to ben either.
            self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["history"]["raw_attempts"], 2)
            self.assertEqual(self.recalled(winner)["conclusion"], "validated")
        self.trained("loser", "hidden")
        found = self.ok("assess-family", "--run", winner["run_id"])
        self.assertEqual(found["history"]["raw_attempts"], 3)
        self.assertIn("training_only", [item["kind"] for item in found["protocol"]["search"]])

    def test_a_hidden_loser_never_makes_the_winner_look_clean(self):
        winner = self.held(self.order())
        self.conclude(winner)
        self.everywhere(winner)  # ana saves a briefing that counts two attempts.
        loser = self.trained("quagga loser", "hidden")[1]
        self.neutral(winner)
        with self.as_user(BEN):
            found = self.recalled(winner)
            self.assertEqual((found["attempts_note"], found["validation_status"]), (attempts.CLOSED, "unverifiable"))
            self.assertNotEqual(found["conclusion"], "validated")
            self.assertEqual(found["interpretation_history"][0]["attempts"], {"statement": attempts.CLOSED})
            for name, text in self.everywhere(winner).items():
                with self.subTest(name):
                    self.assertIn(attempts.CLOSED, text)
                    for told in ("raw_attempts", "attempts on record", "attempt on record", "limits met", loser["run_id"]):
                        self.assertNotIn(told, text)
        self.assertIn("Now: 3 attempts", self.recalled(winner)["attempts_note"])

    def test_a_hidden_withdrawal_adds_nothing_to_the_closed_answer(self):
        winner = self.held(self.order())
        self.conclude(winner)
        self.held(self.order("quagga other", earlier=1), "hidden")
        self.everywhere(winner)  # ana saves a briefing that names the validated result.
        with self.as_user(BEN):
            before = self.everywhere(winner)
        self.inside(lambda: standing.withdraw(self.state, "dataset", "hidden", reason="The vendor restated it.", by="Cleo Marsh"), "cli:withdraw")
        self.assertIn("no longer in good standing", self.everywhere(winner)["recall"])
        with self.as_user(BEN):
            for name, text in self.everywhere(winner).items():
                with self.subTest(name):
                    self.assertEqual(attempts.CLOSED in text, name != "investigate")  # Its first idea is the other one, without a validated result.
                    self.assertNotIn("good standing", text)
                    self.assertEqual("Since then" in text, "Since then" in before[name])

    def test_one_and_five_hidden_attempts_give_the_same_answer(self):
        winner = self.held(self.order())
        order, _ = self.trained("loser", "hidden")
        one = self.neutral(winner)
        with self.as_user(BEN):
            recalled = self.recalled(winner)
        for number in range(4):
            # Each needs its own signed decision, because the first is spent.
            order = self.order(f"loser {number}")
            self.signed(*self.study(order, "hidden"))
        self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["history"]["raw_attempts"], 7)
        self.assertEqual(self.neutral(winner), one)
        with self.as_user(BEN):
            self.assertEqual(self.recalled(winner), recalled)

    def test_a_hidden_declaration(self):
        winner = self.held(self.order())
        closed = self.draft("closed", protocol=lock("hidden", family="Quagga search"))
        before = self.ok("assess-family", "--run", winner["run_id"])["history"]["raw_attempts"]
        declared = self.ok("declare-attempts", self.profile_of(closed), "--count", "7391", "--by", "Typed", "--note", "quagga notebook")
        self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["history"]["raw_attempts"], before + 7391)
        for text in self.neutral(winner):
            self.clean(text)
            self.assertNotIn(declared["attempt_id"], text)

    def test_a_hidden_locked_protocol(self):
        winner = self.held(self.order())
        order = self.locked_order("closed", "hidden", family="Quagga search")
        self.register("other", known("CCC"), OPEN_DATA, "internal", evidence="operator_registered")
        self.split("other")
        self.signed(*self.study(order, "other"))  # Its data is open. Its protocol names the sealed final holdout.
        for text in self.neutral(winner):
            self.clean(text)

    def test_a_locked_result_meets_its_limits_only_for_a_person_who_sees_all_of_it(self):
        winner = self.held(self.locked_order("first", "fomc"))
        self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["assessment"]["decision"], "limits met")
        with self.as_user(BEN):
            self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["assessment"]["decision"], "limits met")
        self.trained("loser", "hidden")
        self.neutral(winner)
        self.assertEqual(self.conclude(winner)["attempts"]["assessment"], "limits met")

    def test_a_saved_review_does_not_tell_the_count(self):
        winner = self.held(self.order())
        self.conclude(winner)
        saved = self.inside(lambda: reflection.review(self.state, operation_id="r"), "mcp:jarvis_review_research")
        self.assertIn("raw_attempts", json.dumps(saved))
        self.trained("loser", "hidden")
        with self.as_user(BEN):
            shown = json.dumps(self.inside(lambda: reflection.get_reflection(self.state)))
        self.assertIn(attempts.CLOSED, shown)
        self.assertNotIn("raw_attempts", shown)
        self.assertIn("raw_attempts", json.dumps(self.inside(lambda: reflection.get_reflection(self.state))))

    def test_a_related_idea_does_not_tell_its_hidden_attempts(self):
        """The same wording with another design is related and not in the family. Its study used sealed data."""
        winner = self.held(self.order())
        universe = {"universe": "US-listed airlines", "event_definition": "Fuel price shocks", "population": "US-listed airlines"}
        draft = self.draft("another", question="What does the first idea show?", **universe)
        approved = self.ok("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--reviewer", "Typed")
        order = self.ok("order", "--approval", approved["run_id"])["run_id"]
        self.split("hidden")
        with self.as_user(BEN):
            before = self.ok("assess-family", "--run", winner["run_id"])["related_ideas"]
        run = self.signed(*self.study(order, "hidden"))
        with self.as_user(BEN):
            after = self.ok("assess-family", "--run", winner["run_id"])["related_ideas"]
        self.assertEqual(before, after)
        self.assertEqual([(idea["attempts"], idea["link_command"]) for idea in after["ideas"]], [(0, None)])
        self.assertIn(run["run_id"], json.dumps(self.ok("assess-family", "--run", winner["run_id"])["related_ideas"]))


class TwoClassTests(FamilyCase):
    one_class = False

    def test_two_data_classes_in_one_family_close_it_to_everybody(self):
        """The policy never lets them combine in one request, so nobody can assess all of it. It fails closed."""
        winner = self.held(self.order())
        self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["history"]["raw_attempts"], 2)
        self.trained("loser", "hidden")
        self.assertEqual(self.ok("assess-family", "--run", winner["run_id"])["statement"], attempts.CLOSED)
        self.neutral(winner)


class NameTests(FamilyCase):
    def test_ids_that_are_closed_look_absent(self):
        winner = self.trained()[1]["run_id"]
        hidden = self.trained("loser", "hidden")[1]["run_id"]
        closed = self.draft("closed", protocol=lock("hidden"))
        idea = self.profile_of(closed)
        declared = self.ok("declare-attempts", idea, "--count", "2", "--by", "T", "--note", "n")["attempt_id"]
        said = "--by", "T", "--note", "n"
        before = self.rows()
        with self.as_user(BEN):
            for commands in (lambda name: ("link-attempts", winner, name, *said), lambda name: ("link-attempts", name, winner, *said),
                             lambda name: ("note-attempt", name, "--kind", "discarded", *said), lambda name: ("assess-family", "--run", name)):
                answers = {self.no("data_unavailable", *commands(name)) for name in (hidden, declared, closed["run_id"], ABSENT)}
                self.assertEqual(len(answers), 1, answers)
            for command in (lambda name: ("declare-attempts", name, "--count", "1", *said), lambda name: ("assess-family", "--idea", name),
                            lambda name: ("--profile", name, "get-profile")):
                answers = {self.cli(*command(name)) for name in (idea, ABSENT)}
                self.assertEqual(len(answers), 1, answers)
                self.assertEqual(answers.pop()[0], 1)
            self.assertEqual(self.no("data_unavailable", "show", closed["run_id"]), self.no("data_unavailable", "show", ABSENT))
            for command in ("list-profiles", "journal"):
                text = self.cli(command)[1]
                self.assertNotIn(idea, text)
                self.assertNotIn(closed["run_id"], text)
        self.assertEqual(self.rows(), before)
        self.assertIn(idea, self.cli("list-profiles")[1])  # ana wrote it.

    def test_no_list_names_a_closed_idea(self):
        self.draft("open")
        idea = self.profile_of(self.draft("closed", protocol=lock("hidden")))
        lists = {"profiles": lambda: profiles.list_profiles(self.state), "agenda": lambda: agenda.items(self.state),
                 "search": lambda: retrieval.search(self.state, query="What does the closed idea show?"),
                 "daily": lambda: service.daily(self.state, operation_id="morning")}
        for name, call in lists.items():  # ana saves the briefing that ben reads.
            self.assertIn(idea, json.dumps(self.inside(call, "mcp:jarvis_daily")), name)
        with self.as_user(BEN):
            for name, call in lists.items():
                self.assertNotIn(idea, json.dumps(self.inside(call, "mcp:jarvis_daily")), name)
            with self.assertRaises(gate.Denied) as caught:  # A feature that forgot to ask.
                self.inside(lambda: {"idea": idea})
        self.assertEqual(caught.exception.decision.code, "data_unavailable")

    def test_a_declared_difference_does_not_name_a_closed_idea(self):
        first = self.profile_of(self.draft("same"))
        request = json.loads((self.root / "request-same.json").read_text(encoding="utf-8"))

        def again(name, *others, **settings):
            path = self.root / (name + ".json")
            path.write_text(json.dumps({**request, **settings}), encoding="utf-8")
            return self.ok("create-profile", path, "--operation-id", name, *(word for other in others for word in ("--distinct-from", other)))
        closed = again("closed", first, protocol=lock("hidden"))["profile_id"]
        saved = again("last", first, closed)
        self.assertEqual(sorted(saved["acknowledged_distinct_from"]), sorted([first, closed]))
        with self.as_user(BEN):
            shown = self.ok("--profile", saved["profile_id"], "get-profile")
            self.assertEqual(shown["acknowledged_distinct_from"], [first])
            self.assertEqual(shown["profile_sha256"], saved["profile_sha256"])
            # The register still follows the closed idea to the one it came from.
            self.assertEqual(self.inside(lambda: attempts._ancestors(self.state, {"acknowledged_distinct_from": [closed]})[1:]), [first])

    def rows(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return [db.execute(f"SELECT * FROM {name}").fetchall() for name in ("attempts", "attempt_events", "attempt_keys")]

    def test_the_host_names_the_person(self):
        one, two = self.trained()[1], self.trained("second", "hidden")[1]
        said = "--by", "Somebody Else", "--note", "n"
        for found in (self.ok("link-attempts", one["run_id"], two["run_id"], *said), self.ok("note-attempt", one["run_id"], "--kind", "discarded", *said),
                      self.ok("declare-attempts", one["output"].get("profile_id") or self.idea_of(one), "--count", "1", *said)):
            self.assertEqual((found["by"], found["host_identity"]["principal"]), (ANA, ANA))
        self.assertNotIn("Somebody Else", json.dumps(self.rows()))
        with self.without_policy():
            found = self.ok("note-attempt", one["run_id"], "--kind", "discarded", *said)
            self.assertEqual((found["by"], "host_identity" in found), ("Somebody Else", False))

    def idea_of(self, run):
        return self.recalled(run)["profile_id"]

    def test_a_family_name_is_neither_confirmed_nor_denied(self):
        """ben types the name of a closed family, and one that nobody uses."""
        order = self.locked_order("closed", "hidden", family="Quagga search")
        self.split()
        self.signed(*self.study(order))
        answers = []
        with self.as_user(BEN):
            for number, name in enumerate(("Quagga search", "Nobody uses this")):
                place = ("US-listed airlines", "US-listed banks")[number]
                settings = {"universe": place, "population": place, "event_definition": "Events of " + place}
                draft = self.draft(f"own {number}", protocol=lock("fomc", family=name), **settings)
                idea = self.profile_of(draft)
                bare = self.cli("assess-family", "--idea", idea)
                self.ok("declare-attempts", idea, "--count", "1", "--by", "T", "--note", "n")
                answers.append((bare, self.cli("assess-family", "--idea", idea)))
        first, second = (re.sub("[0-9a-f]{32,}", "ID", json.dumps(answer)).replace(name, "NAME").replace(place, "PLACE") for answer, name, place in zip(
            answers, ("Quagga search", "Nobody uses this"), ("US-listed airlines", "US-listed banks")))
        self.assertEqual(first, second)
        self.assertIn(attempts.CLOSED, answers[0][1][1])
        self.assertIn("No attempt that this request may use is on record", answers[0][0][1])
        self.assertNotIn("No study is on record", answers[0][0][1])

    def test_a_closed_idea_with_the_same_hypothesis_still_counts(self):
        """The duplicate check may not name it to ben. Without a word it joins the family, so ana finds both."""
        closed = self.draft("closed", protocol=lock("hidden"), universe="US-listed airlines", population="US-listed airlines", event_definition="Fuel price shocks")
        self.ok("declare-attempts", self.profile_of(closed), "--count", "4", "--by", "T", "--note", "n")
        with self.as_user(BEN):
            code, text = self.cli("framing", self.same_words(closed), "--operation-id", "ben-1")
            self.assertEqual(code, 0, text)
            self.assertNotIn(self.profile_of(closed), text)
            idea = self.profile_of(json.loads(text))
            self.ok("declare-attempts", idea, "--count", "1", "--by", "T", "--note", "n")
            self.assertIn(attempts.CLOSED, self.cli("assess-family", "--idea", idea)[1])
        self.assertEqual(self.ok("assess-family", "--idea", idea)["history"]["raw_attempts"], 5)

    def same_words(self, draft):
        request = json.loads((self.root / "request-closed.json").read_text(encoding="utf-8"))
        request.pop("protocol")
        path = self.root / "same.json"
        path.write_text(json.dumps({**request, "universe": "US-listed banks", "population": "US-listed banks", "event_definition": "Bank stress tests"}), encoding="utf-8")
        return path

    def test_an_idea_stays_open_to_its_only_author(self):
        """ben names a dataset that is closed to him, or that does not exist. Neither tells him which it is."""
        with self.as_user(BEN):
            answers = []
            for name in ("hidden", "absent"):
                draft = self.draft("own " + name, protocol=lock(name))
                answers.append(self.ok("--profile", self.profile_of(draft), "get-profile")["research"]["protocol"]["final_holdout"]["dataset_id"])
        self.assertEqual(answers, ["hidden", "absent"])


class RawReadTests(FamilyCase):
    def test_the_register_is_not_read_or_written_without_an_operation(self):
        run = self.trained()[1]["run_id"]
        for call in (lambda: attempts.History(self.state), lambda: attempts.History(self.state, counts_only=True), lambda: attempts.assess(self.state, run_id=run),
                     lambda: attempts.require_counted(self.state, run), lambda: attempts.annotate(self.state, [{"run_id": run, "conclusion": "validated"}]),
                     lambda: attempts.link(self.state, run, ABSENT, "T", "n"), lambda: attempts.note(self.state, run, "discarded", "T", "n"),
                     lambda: gate.closed_ideas(), lambda: gate.closed_attempts([]), lambda: gate.attempt(run)):
            with self.assertRaises(gate.Denied) as caught:
                call()
            self.assertEqual(caught.exception.decision.code, "session_missing")
        self.inside(lambda: attempts.History(self.state))


class ConfigurationTests(FamilyCase):
    KEY = "sk-planted-key"

    def test_reading_the_configuration_needs_no_permission_to_call_the_provider(self):
        """research.provider asks for that permission, and the configuration only describes the address."""
        env = {"JARVIS_API_KEY": self.KEY, "JARVIS_MODEL": "model-2026-01-01", "JARVIS_API_BASE_URL": "https://model.example/v1"}
        with patch.dict(os.environ, env), patch("urllib.request.urlopen", side_effect=AssertionError("sent")), patch("socket.socket.connect", side_effect=AssertionError("sent")):
            found = self.inside(lambda: research.discovery_configuration(research.configured_provider()), "server:configuration")
            self.assertEqual(found["parts"]["model"]["value"], "model-2026-01-01")
            self.assertNotIn(self.KEY, json.dumps(found))
            with self.assertRaises(gate.Denied):
                self.inside(research.provider, "server:configuration")
            with self.assertRaises(gate.Denied):
                self.inside(lambda: research.configured_provider().complete("lead", "s", {}, {}), "server:configuration")
    def test_the_receipt_of_a_discovery_is_read_with_the_discovery(self):
        answers = iter(json.loads((ROOT / "examples/discovery-replay.json").read_text(encoding="utf-8"))[name] for name in ("lead", "challenge"))

        def opener(request, timeout):
            return io.BytesIO(json.dumps({"model": "gpt-5-2025-08-07", "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps(next(answers))}}]}).encode())
        with self.without_policy(), patch.object(research, "provider", return_value=ModelProvider("", "gpt-5", url="http://127.0.0.1:1/v1", opener=opener)):
            packet = json.loads((ROOT / "examples/packet.json").read_text(encoding="utf-8"))
            made = engine.operate(self.state, "discovery", packet=packet, fixture=None, topic="index-options")
        receipt = made["output"]["configuration"]["sha256"]
        self.assertIn(receipt, self.cli("show", made["run_id"])[1])
        self.assertNotIn(receipt, self.cli("journal")[1] + self.cli("show", ABSENT)[1])
        self.revoke("cli:show")
        self.assertNotIn(receipt, self.no("grant_missing", "show", made["run_id"]))

    def test_the_command_has_its_own_action(self):
        self.revoke("server:configuration")
        with self.assertRaises(gate.Denied):
            self.inside(lambda: "x", "server:configuration")


class DenialTests(FamilyCase):
    """An idea was studied on data that is closed to ben. No answer may say that nothing exists, or show that something does."""

    def answers(self, draft, number):
        def daily():
            found = service.daily(self.state, operation_id=f"morning-{number}")
            return {"items": found["items"], "position 1": service.investigate(self.state, position=1, briefing_id=found["briefing_id"])}
        idea = self.profile_of(draft)
        calls = {
            "recall": lambda: interpretations.recall(self.state), "recall idea": lambda: interpretations.recall(self.state, profile_id=idea),
            "search": lambda: retrieval.search(self.state, query="What does the first idea show?"),
            "search nothing": lambda: retrieval.search(self.state, query="What do airline fuel shocks show?"),
            "view": lambda: views.build_view(self.state, profile_id=idea),
            "view text": lambda: views.build_view(self.state, profile_id=idea, run_ids=[ABSENT]),
            "feasibility": lambda: feasibility.summary(profiles.get_profile(self.state, idea)),
            "assessment": lambda: attempts.assess(self.state, profile_id=idea)}
        found = {name: self.inside(call) for name, call in calls.items()}
        return {**found, "daily": self.inside(daily, "mcp:jarvis_daily"), "journal": self.cli("journal"), "review": self.cli("show", draft["run_id"])}

    def told(self, answers):
        return {name: re.sub(r"briefing_id\W+[0-9a-f]+", "", json.dumps(answer, sort_keys=True, default=str)) for name, answer in answers.items() if name != "assessment"}

    def ordered(self):
        draft = self.draft()
        approved = self.ok("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--reviewer", "Typed")
        return draft, self.ok("order", "--approval", approved["run_id"])["run_id"]

    def test_the_answers_are_the_same_with_and_without_a_hidden_study(self):
        draft, order = self.ordered()
        with self.as_user(BEN):
            before = self.told(self.answers(draft, 1))
        self.split("hidden")
        run = self.signed(*self.study(order, "hidden"))
        with self.as_user(BEN):
            after = self.told(self.answers(draft, 2))
        for name in before:
            with self.subTest(name):
                self.assertEqual(before[name], after[name])
                self.assertNotIn(run["run_id"], after[name])
                for words in UNTESTED:
                    self.assertNotIn(words, after[name])
        for name in ("recall", "daily"):
            self.assertIn(gate.NO_STUDY, after[name])
            self.assertIn(gate.NO_RUN[1].strip(), after[name])
        self.assertIn("No supported match found in the history that this request may use.", after["search nothing"])
        self.assertIn("missing or not available to this request", after["view text"])
        self.assertIn(run["run_id"], self.told(self.answers(draft, 3))["recall"])  # ana may use it.

    def test_without_a_policy_the_words_are_as_before(self):
        with self.without_policy():
            draft, _ = self.ordered()
            found = self.told(self.answers(draft, 1))
        for name, words in (("recall", UNTESTED[0]), ("daily", UNTESTED[1]), ("view", UNTESTED[2]), ("search nothing", UNTESTED[3]), ("search nothing", UNTESTED[4])):
            self.assertIn(words, found[name])
        self.assertNotIn("this request may use", "".join(found.values()))
        with self.as_user(BEN):  # A briefing that was saved before the policy.
            shown = self.inside(lambda: service.daily(self.state, operation_id="morning-1"), "mcp:jarvis_daily")
        self.assertNotIn(UNTESTED[1], json.dumps(shown))
        self.assertNotIn('"untested"', json.dumps(shown))

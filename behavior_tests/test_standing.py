"""Withdrawal, suspension, lifting and everything they reach. Each planted fault has a control that stays allowed."""
from contextlib import closing, redirect_stderr, redirect_stdout
import csv
import io
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from holdout_fixtures import JournalCase, csv_bytes, dump, known  # noqa: E402
from policy_support import BEN, OPEN_DATA, FundCase  # noqa: E402
from test_attempts import panel  # noqa: E402
from test_reflection import CONSTITUENT  # noqa: E402
from daily import lessons, reflection, service  # noqa: E402
from kit import engine, gate, interpretations, monitoring, outcomes, profiles, research, retrieval, standing, store, telemetry, views  # noqa: E402
from kit.model import ModelProvider  # noqa: E402
import run  # noqa: E402

ROOT = Path(run.__file__).resolve().parent
REPLAY = store.read(ROOT / "examples/discovery-replay.json")

WHY = {"reason": "The supplier corrected the file.", "by": "Ana Petrova"}


def cli(state, *arguments):
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        code = run.main(["--state", str(state), "--trace", "off", "--topic", "index-options", *map(str, arguments)])
    return code, out.getvalue()


def dependents(state, *, dataset):
    """Study runs that rest on a dataset ID, recounted from the raw tables without the product's code."""
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db:
        rows = db.execute("SELECT id, parent, input FROM runs").fetchall()
    direct = {run_id for run_id, _, text in rows if dataset in json.dumps(json.loads(text).get("arguments", {}))}
    while True:
        more = {run_id for run_id, parent, text in rows if parent in direct or json.loads(text).get("training_run_id") in direct}
        if more <= direct:
            return direct
        direct |= more


class StandingCase(JournalCase):
    def setUp(self):
        super().setUp()
        self.register_named("one", "AAA")
        self.state = self.desk.state

    def register_named(self, name, word):
        self.real(name, known(word))

    def finding(self, run_id):
        return outcomes.findings(self.state, run_id=run_id)[0]

    def conclude(self, run_id, conclusion="inconclusive", operation=None):
        found = outcomes.findings(self.state, run_id=run_id)[0]
        return interpretations.record(self.state, operation_id=operation or "c-" + run_id, run_id=run_id, conclusion=conclusion,
                                      evidence_sha256=found["evidence_sha256"], rationale="Recorded in a test.", revisit="New data.")


class ReachTests(StandingCase):
    def test_a_withdrawn_dataset_reaches_the_two_studies_that_used_it_and_not_the_third(self):
        self.register_named("two", "BBB")
        first, second, other = self.desk.order("first"), self.desk.order("second"), self.desk.order("other")
        for name in ("one", "two"):
            self.desk.split(name)
        used = [self.desk.study(first, "one")["run_id"], self.desk.study(second, "one")["run_id"]]
        free = self.desk.study(other, "two")
        before = dump(self.state)
        result = standing.withdraw(self.state, "dataset", "one", **WHY)
        reached = {entry["run_id"] for entry in result["affected"]["runs"]}
        self.assertEqual(reached, dependents(self.state, dataset="one"))
        self.assertLessEqual(set(used), reached)
        self.assertEqual([self.finding(name)["evidence_status"] for name in used], ["withdrawn", "withdrawn"])
        self.assertEqual(self.finding(free["run_id"])["evidence_status"], "verified")
        self.assertIsNotNone(self.finding(used[0])["result"], "the result stays readable as history")
        # Unrelated work goes on, new work on the data does not.
        self.desk.freeze(free)
        self.assertEqual(self.desk.study(other, "two", "holdout")["status"], "ok")
        self.assertIn("This study was not started. ", self.desk.refused("study", parent=second, dataset_id="one", partition="training"))
        after = dump(self.state)
        self.assertEqual(after["journal.sqlite3:runs"][:len(before["journal.sqlite3:runs"])], before["journal.sqlite3:runs"])
        self.assertEqual(after["journal.sqlite3:attempts"][:len(before["journal.sqlite3:attempts"])], before["journal.sqlite3:attempts"])

    def test_the_same_data_under_a_second_id_is_reached(self):
        self.real("copy", known("AAA"), content=csv_bytes(known("AAA"), quoting=csv.QUOTE_ALL))  # Other bytes, same data.
        order = self.desk.order()
        self.desk.split("one")
        self.desk.split("copy")
        other = self.desk.study(order, "copy")
        self.assertEqual(self.finding(other["run_id"])["evidence_status"], "verified")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        self.assertEqual(self.finding(other["run_id"])["evidence_status"], "withdrawn")

    def test_a_copy_registered_after_the_withdrawal_is_reached(self):
        order = self.desk.order()
        self.desk.split("one")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        self.real("late", known("AAA"))
        self.desk.split("late")
        self.assertIn("not in good standing", self.desk.refused("study", parent=order, dataset_id="late", partition="training"))

    def test_a_training_run_reaches_its_holdout_run(self):
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("one")
        training = self.desk.study(order, "one")
        self.desk.freeze(training)
        holdout = self.desk.study(order, "one", "holdout")
        standing.withdraw(self.state, "run", training["run_id"], **WHY)
        self.assertEqual(self.finding(holdout["run_id"])["evidence_status"], "withdrawn")

    def test_a_method_is_reached_by_name_by_its_own_hash_and_by_a_shared_file(self):
        order = self.desk.order()
        self.desk.split("one")
        done = self.desk.study(order, "one")
        method = profiles.analysis_method(self.desk.do("show", run=order)["output"])
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            manifest = json.loads(db.execute("SELECT m.body FROM method_archive m JOIN method_archive_links l ON l.closure_sha256=m.sha256 WHERE l.run_id=?",
                                             (done["run_id"],)).fetchone()[0])["files"]
        for subject in (method["module"], method["implementation_sha256"], manifest["kit/study.py"]):
            with self.subTest(subject):
                item = standing.withdraw(self.state, "method", subject, suspend=True, **WHY)["item"]["item_id"]
                self.assertEqual(self.finding(done["run_id"])["evidence_status"], "suspended")
                self.assertIn("was not started", self.desk.refused("study", parent=order, dataset_id="one", partition="training"))
                standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")
                self.assertEqual(self.finding(done["run_id"])["evidence_status"], "verified")
        standing.withdraw(self.state, "method", "some_other_method", **WHY)
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "verified")

    def discover(self, served="gpt-5-2025-08-07", model="gpt-5"):
        """A scripted provider. Nothing leaves this process."""
        answers = iter((REPLAY["lead"], REPLAY["challenge"]))
        self.calls = 0

        def opener(request, timeout):
            self.calls += 1
            choice = {"finish_reason": "stop", "message": {"content": json.dumps(next(answers))}}
            return io.BytesIO(json.dumps({"choices": [choice], "model": served}).encode())

        with patch.object(research, "provider", return_value=ModelProvider("", model, url="http://127.0.0.1:1/v1", opener=opener)):
            return engine.operate(self.state, "discovery", packet=store.read(ROOT / "examples/packet.json"), fixture=None, topic="index-options")

    def test_a_model_configuration_reaches_the_discovery_the_idea_and_its_study(self):
        found = self.discover()
        self.assertEqual(found["status"], "ok", found["output"])
        request = {name: value for name, value in store.read(ROOT / "examples/index-request.json").items() if name != "hypothesis"}
        draft = self.desk.do("framing", request=request, from_run=found["run_id"],
                             candidate="lead", operation_id="from-model", topic="index-options")
        approved = self.desk.do("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST")
        order = self.desk.do("order", parent=approved["run_id"])["run_id"]
        self.desk.split("one")
        done = self.desk.study(order, "one")
        other = self.desk.study(self.desk.order("other"), "one")
        used = found["output"]["configuration"]["sha256"]
        reach = standing.withdraw(self.state, "configuration", used, **WHY)["affected"]
        self.assertEqual({entry["run_id"] for entry in reach["runs"]}, {found["run_id"], draft["run_id"], approved["run_id"], order, done["run_id"]})
        self.assertEqual(len(reach["ideas"]), 1)
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "withdrawn")
        self.assertEqual(self.finding(other["run_id"])["evidence_status"], "verified")
        statuses = {item["profile_id"]: item for item in interpretations.recall(self.state)["profiles"]}
        self.assertEqual({name for name, status in statuses.items() if "standing" in status}, {reach["ideas"][0]["profile_id"]})
        self.assertIn('"standing"', json.dumps(service.daily(self.state, operation_id="d")))
        # The same configuration is refused before the call, whatever revision would answer. Another one is not.
        refused = self.discover("gpt-5-2025-09-01")
        self.assertEqual((refused["status"], self.calls), ("failed", 0), "the model was called")
        self.assertIn("not in good standing", refused["output"]["error"])
        moved = self.discover("gpt-6-2026-01-01", "gpt-6")
        self.assertEqual(moved["status"], "ok")
        self.assertIn("Changed: model, model_revision", moved["model_change"])


class ReaderTests(StandingCase):
    def withdrawn(self):
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("one")
        done = self.desk.study(order, "one")
        self.conclude(done["run_id"])
        return order, done

    def test_saved_documents_carry_the_standing_of_the_day_they_are_read(self):
        order, done = self.withdrawn()
        briefing = service.daily(self.state, operation_id="day")
        review = reflection.review(self.state, operation_id="review")
        self.assertNotIn('"standing"', json.dumps([briefing, review]))
        item = standing.withdraw(self.state, "dataset", "one", **WHY)
        for name, answer in {"briefing": service.daily(self.state, operation_id="day"), "reflection": reflection.review(self.state, operation_id="review"),
                             "latest reflection": reflection.get_reflection(self.state), "recall": interpretations.recall(self.state),
                             "conclusion": self.conclude(done["run_id"])}.items():
            with self.subTest(name):
                self.assertIn('"standing"', json.dumps(answer))
                for finding in answer.get("findings", ()) if name == "recall" else ():
                    self.assertEqual(finding["conclusion"], "withdrawn")
                    del finding["interpretation_history"]
                self.assertNotIn('"conclusion": "inconclusive"', json.dumps(answer))
        self.assertTrue(item["affected"]["conclusions"] and item["affected"]["briefings"] and item["affected"]["reflections"])
        standing.lift(self.state, item["item"]["item_id"], reason="Checked against the source.", by="Lea Brandt")
        self.assertEqual(service.daily(self.state, operation_id="day"), briefing)
        self.assertEqual(reflection.review(self.state, operation_id="review"), review)

    def test_every_command_that_shows_the_result_shows_its_standing(self):
        order, done = self.withdrawn()
        packet = cli(self.state, "blind-packet", done["run_id"], "--output", self.root / "before.json")
        self.assertEqual(packet[0], 0, packet[1])
        standing.withdraw(self.state, "dataset", "one", **WHY)
        self.assertIn('"standing"', json.dumps(engine.operate(self.state, "show", run=done["run_id"])))
        self.assertIn('"standing"', cli(self.state, "journal")[1])
        view = json.dumps(views.build_view(self.state, run_ids=[done["run_id"]]))
        self.assertIn("not in good standing", view)

    def test_a_study_that_was_withdrawn_is_never_called_untested(self):
        done = self.desk.holdout("one")
        self.desk.draft("other")
        profile = next(item["profile_id"] for item in profiles.list_profiles(self.state) if "The other idea" in item["hypothesis"])
        question = self.finding(done["run_id"])["question"]
        self.assertIn("untested idea", views.build_view(self.state, profile_id=profile)["text_fallback"], "control: nobody ran this one")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        for wanted in ({"run_ids": [done["run_id"]]}, {"profile_id": self.finding(done["run_id"])["profile_id"]}):
            view = views.build_view(self.state, **wanted)
            text = json.dumps([view["text_fallback"], view["view_spec"]])
            self.assertNotIn("untested", text)
            self.assertNotIn("No verified study run", text)
            self.assertIn("this idea was studied, and that study is not in good standing", view["view_spec"]["idea_card"]["headline"])
            self.assertEqual(view["view_spec"]["research_status"], "withdrawn")
        self.assertIn("untested idea", views.build_view(self.state, profile_id=profile)["text_fallback"])
        found = retrieval.search(self.state, query=question)
        self.assertEqual((found["match_class"], found["candidates"][0]["conclusion"]), ("exact", "withdrawn"))
        self.assertIn("This idea was studied, and that study is not in good standing.", found["next_step"])

    def test_datasets_and_ideas_show_their_standing(self):
        self.withdrawn()
        self.register_named("two", "BBB")
        listed = lambda: {item["dataset_id"]: item for item in json.loads(cli(self.state, "list-datasets")[1])["datasets"]}  # noqa: E731
        idea = profiles.list_profiles(self.state)[0]["profile_id"]
        commands = ("list-profiles",), ("--profile", idea, "get-profile")
        self.assertNotIn('"standing"', json.dumps(listed()) + "".join(cli(self.state, *command)[1] for command in commands))
        method = profiles.get_profile(self.state, idea)["research"]["analysis_method"]["module"]
        data = standing.withdraw(self.state, "dataset", "one", **WHY)["item"]["item_id"]
        found = listed()
        self.assertEqual(found["one"]["standing"]["state"], "withdrawn")
        self.assertEqual({name for name, item in found.items() if "standing" in item}, {"one"})
        self.assertNotIn('"standing"', cli(self.state, *commands[1])[1], "an idea does not rest on one dataset")
        standing.withdraw(self.state, "method", method, suspend=True, **WHY)
        for command in commands:
            text = cli(self.state, *command)[1]
            self.assertIn('"state": "suspended"', text)
        standing.lift(self.state, data, reason="Checked.", by="Lea Brandt")
        self.assertNotIn("standing", listed()["one"])

    def test_a_newer_method_does_not_mark_an_older_study_that_ran_another_one(self):
        """The standing of an idea's present method is about the idea, and not about a run it once had."""
        order, done = self.withdrawn()
        idea = self.finding(done["run_id"])["profile_id"]
        with patch.object(standing.Standing, "method", return_value=[{"id": "x", "log": "withdraw", "kind": "method", "subject": "m", "at": "", "by": "", "reason": "",
                                                                       "lifted_when": "", "identity": ""}]), patch.object(standing.Standing, "__bool__", return_value=True):
            answer = standing.marked(self.state, {"run": {"run_id": done["run_id"], "profile_id": idea, "conclusion": "promising"}, "idea": {"profile_id": idea}})
        self.assertEqual(answer["run"]["conclusion"], "promising")
        self.assertEqual(answer["idea"]["standing"]["state"], "withdrawn")

    def test_a_lesson_from_a_withdrawn_run_is_marked_and_not_approved(self):
        order, done = self.withdrawn()
        self.register_named("two", "BBB")
        self.desk.split("two")
        other = self.desk.study(self.desk.order("other"), "two")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            for run_id in (done["run_id"], other["run_id"]):
                db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,'issue',?)", (store.now(), run_id, json.dumps({"message": CONSTITUENT})))
        lesson, = reflection.review(self.state, operation_id="r")["proposed_lessons"]
        review = {"lesson_id": lesson["lesson_id"], "reviewer": "Lea Brandt", "note": "Checked."}
        item = standing.withdraw(self.state, "dataset", "two", **WHY)
        self.assertEqual([entry["lesson_id"] for entry in item["affected"]["lessons"]], [lesson["lesson_id"]])
        shown, = standing.marked(self.state, {"lessons": lessons.list_lessons(self.state)})["lessons"]
        self.assertIn("A source of this lesson is not in good standing", shown["standing"]["note"])
        self.assertEqual({source["case_id"]: "standing" in source for source in shown["sources"]}, {done["run_id"]: False, other["run_id"]: True})
        with self.assertRaisesRegex(ValueError, "not in good standing"):
            lessons.review(self.state, operation_id="a", decision="approve", **review)
        self.assertEqual(lessons.list_lessons(self.state)[0]["status"], "proposed")
        standing.lift(self.state, item["item"]["item_id"], reason="Checked.", by="Lea Brandt")
        lessons.review(self.state, operation_id="b", decision="approve", **review)
        self.assertEqual(lessons.list_lessons(self.state)[0]["status"], "approved")

    def test_nothing_new_can_rest_on_it(self):
        order, done = self.withdrawn()
        item = standing.withdraw(self.state, "run", done["run_id"], **WHY)["item"]["item_id"]
        target = self.root / "packet.json"
        with self.assertRaisesRegex(ValueError, "not in good standing"):
            self.conclude(done["run_id"], operation="again")
        self.assertIn("not in good standing", self.desk.refused("freeze-training", run=done["run_id"]))
        code, text = cli(self.state, "blind-packet", done["run_id"], "--output", target)
        self.assertEqual((code, target.exists()), (1, False), text)
        code, text = cli(self.state, "row-trace", done["run_id"], "--output", target)
        self.assertEqual((code, target.exists()), (1, False), text)
        standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")
        self.conclude(done["run_id"], operation="again")
        self.desk.freeze(done)
        code, text = cli(self.state, "row-trace", done["run_id"], "--output", target)
        self.assertEqual((code, target.exists()), (0, True), text)
        with standing.Standing(self.state) as found:
            self.assertEqual([row["destination"] for row in standing.rows(found.db.db, "export")], [str(target.resolve())])

    def test_an_export_that_cannot_be_recorded_is_not_written(self):
        order, done = self.withdrawn()
        target = self.root / "trace.json"
        with patch.object(standing, "append", side_effect=sqlite3.OperationalError("disk is full")):
            code, text = cli(self.state, "row-trace", done["run_id"], "--output", target)
        self.assertEqual((code, target.exists()), (1, False), text)

    def test_a_used_holdout_stays_used_and_counts_do_not_fall(self):
        def snapshot():
            tables = {name: rows for name, rows in dump(self.state).items()
                      if name.startswith("exposure.sqlite3:") or name.endswith((":runs", ":attempts", ":attempt_events", ":events"))}
            (token, revision), = tables.pop("exposure.sqlite3:history_head")
            self.assertEqual(tables["exposure.sqlite3:register_identity"], [[token]])
            self.assertRegex(revision, r"^[0-9a-f]{32}\Z")
            seq, look, _, _, part, _ = max(tables["exposure.sqlite3:looks"])
            register = self.root / "register" / "shared.sqlite3"
            for suffix, table, expected in (
                    (".checkpoint", "last_commit", (1, token, seq, look, part, register.name + ".latest", revision)),
                    (".latest", "history_head", (token, revision))):
                path = register.with_name(register.name + suffix)
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    self.assertEqual(db.execute(f"SELECT * FROM {table}").fetchall(), [expected], path.name)
            return tables, revision

        run_id = self.desk.holdout("one")["run_id"]
        before, previous = snapshot()
        self.assertFalse(before.get("exposure.sqlite3:standing_marks"))
        item = standing.withdraw(self.state, "dataset", "one", **WHY)["item"]["item_id"]
        # A withdrawal adds one external mark and advances the commit. A lift is journal-only.
        marked, current = snapshot()
        self.assertNotEqual(current, previous)
        journal = store.digest(["standing", before["journal.sqlite3:runs"][0][0]])
        self.assertEqual(marked, {**before, "exposure.sqlite3:standing_marks": [[item, journal]]})
        standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")
        self.assertEqual(snapshot(), (marked, current))
        rows = known("AAA")
        self.real("later", [*known("ZZZ")[:3], *rows[3:]])
        again = self.desk.holdout("later", "second", claim="estimate")  # A plan that claims to confirm keeps a used holdout shut.
        self.assertNotEqual(again["output"]["exposure"]["holdout_freshness"], "fresh")
        self.assertEqual(self.finding(run_id)["evidence_status"], "verified")

    def test_without_a_withdrawal_nothing_is_said(self):
        order, done = self.withdrawn()
        self.assertNotIn("standing", done)
        self.assertNotIn("standing", self.finding(done["run_id"]))
        self.assertNotIn('"standing"', cli(self.state, "journal")[1])


class SupportTests(StandingCase):
    """A validated result whose other holdouts were withdrawn afterwards."""
    def setUp(self):
        super().setUp()
        for number in range(3):
            self.real(f"d{number}", panel(number))
        self.runs = [self.desk.holdout(f"d{number}", f"idea{number}")["run_id"] for number in range(3)]
        self.assertEqual(self.desk.validate({"run_id": self.runs[2]}), "validated")

    def note(self):
        finding = self.finding(self.runs[2])
        return interpretations.recall(self.state, run_id=self.runs[2])["findings"][0]["attempts_note"], finding

    def test_it_says_then_and_now(self):
        before = self.note()[0]
        briefing = service.daily(self.state, operation_id="day")
        self.assertIn("2 other holdouts of this family were evaluated: 0 did not meet the criteria of their own brief, 2 did.", before)
        standing.withdraw(self.state, "dataset", "one", **WHY)
        self.assertEqual(self.note()[0], before, "control: data of no study in this family")
        first = standing.withdraw(self.state, "dataset", "d0", **WHY)["item"]["item_id"]
        self.assertIn("1 of the other holdouts is no longer in good standing", self.note()[0])
        second = standing.withdraw(self.state, "dataset", "d1", **WHY)["item"]["item_id"]
        note, finding = self.note()
        for words in ("When this was recorded: 6 attempts", "It could not be recorded as validated now: 4 attempts used the same design on other data, "
                      "and that holdout met its criteria but is no longer in good standing.", "2 of the other holdouts are no longer in good standing"):
            self.assertIn(words, note)
        self.assertEqual(finding["evidence_status"], "verified", "its own data is fine")
        self.assertIn("2 of the other holdouts are no longer in good standing", views.build_view(self.state, run_ids=[self.runs[2]])["text_fallback"])
        fresh = json.dumps(service.daily(self.state, operation_id="new"))
        self.assertIn("2 of the other holdouts are no longer in good standing", fresh)
        saved = json.dumps(service.daily(self.state, operation_id="day"))
        self.assertIn("Since then: 2 of the other holdouts are no longer in good standing", saved)
        for item in (first, second):
            standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")
        self.assertEqual(self.note()[0], before)
        self.assertEqual(service.daily(self.state, operation_id="day"), briefing)

    def test_a_hidden_cause_gets_no_number(self):
        for name in ("d0", "d1"):
            standing.withdraw(self.state, "dataset", name, **WHY)
        with patch.object(standing, "visible", side_effect=lambda item: item["subject"] != "d1"):
            note = self.note()[0]
        self.assertTrue(note.endswith("It could not be recorded as validated now: Something it was weighed with is no longer in good standing."), note)
        self.assertNotIn("of the other holdouts", note)
        self.assertNotIn("used the same design on other data", note)


class SharedRowsTests(StandingCase):
    def test_data_that_shares_rows_is_allowed_and_says_so(self):
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("one")
        item = standing.withdraw(self.state, "dataset", "one", **WHY)["item"]["item_id"]
        self.real("less", known("AAA")[:-1])
        self.register_named("free", "CCC")
        self.assertIn("is known after split-dataset", monitoring.preflight(self.state, order, ["less"])["checks"]["data"]["reason"])
        for name in ("less", "free"):
            self.desk.split(name)
        sentence = "This data shares rows with one, which is withdrawn. It is not withdrawn itself."
        found = monitoring.preflight(self.state, order, ["less"])
        self.assertTrue(found["may_start"])
        self.assertEqual(found["checks"]["data"]["status"], "ok")
        self.assertIn(sentence, found["checks"]["data"]["reason"])
        self.assertNotIn("shares rows", monitoring.preflight(self.state, order, ["free"])["checks"]["data"]["reason"])
        done, free = self.desk.study(order, "less"), self.desk.study(self.desk.order("other"), "free")
        self.assertNotIn("standing", done)
        self.assertNotIn("shared_rows", free)
        listed = {entry["dataset_id"]: entry for entry in engine.operate(self.state, "list-datasets")["datasets"]}
        with patch.object(telemetry.Trace, "finish", autospec=True, side_effect=telemetry.Trace.finish) as finish:
            again = self.desk.study(order, "less")
        self.assertNotIn("withheld", finish.call_args.args[1], "the result may leave for the trace service")
        for name, answer in {"study": done, "again": again, "show": engine.operate(self.state, "show", run=done["run_id"]), "recall": self.finding(done["run_id"]), "list": listed["less"]}.items():
            self.assertTrue(answer["shared_rows"].startswith(sentence), name)
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "verified")
        self.assertIn(sentence, views.build_view(self.state, run_ids=[done["run_id"]])["text_fallback"])
        self.conclude(done["run_id"])
        with patch.object(standing, "visible", return_value=False):
            hidden = self.finding(done["run_id"])["shared_rows"]
        self.assertTrue(hidden.startswith("This data shares rows with another dataset that is not in good standing."))
        standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")
        self.assertNotIn("shared_rows", self.finding(done["run_id"]))


class DuringTests(StandingCase):
    def test_a_withdrawal_while_a_study_runs(self):
        order = self.desk.order()
        self.desk.split("one")
        sent = []
        finish = store.Journal.finish

        def slow(db, *arguments, **options):
            standing.withdraw(self.state, "dataset", "one", **WHY)
            return finish(db, *arguments, **options)

        with patch.object(store.Journal, "finish", slow), patch.object(telemetry.Trace, "finish", lambda self, output, *rest: sent.append(output)):
            done = engine.operate(self.state, "study", parent=order, dataset_id="one", partition="training")
        self.assertEqual((done["status"], done["standing"]["state"]), ("ok", "withdrawn"))
        self.assertEqual(list(sent[-1]), ["withheld"])
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "withdrawn")

    def test_two_people_at_once(self):
        self.desk.split("one")
        both = self.race(*(("withdraw", "dataset", "one", "--by", who, "--reason", "Wrong file.") for who in ("Ana Petrova", "Ben Okoro")))
        self.assertEqual([code for code, _ in both], [0, 0], both)
        items = standing.listed(self.state)["items"]
        self.assertEqual({item["by"] for item in items}, {"Ana Petrova", "Ben Okoro"})
        standing.lift(self.state, items[0]["item_id"], reason="Checked.", by="Lea Brandt")
        self.assertEqual(len(standing.listed(self.state)["items"]), 1, "each item is lifted on its own")
        both = self.race(*(("lift-standing", items[1]["item_id"], "--by", who, "--reason", "Checked.") for who in ("Lea Brandt", "Tom Quist")))
        self.assertEqual(sorted(code for code, _ in both), [0, 1], both)
        self.assertEqual(standing.listed(self.state), {"items": []})

    def test_the_log_cannot_be_changed(self):
        self.desk.split("one")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            for statement in ("UPDATE standing_log SET record='{}'", "DELETE FROM standing_log", "INSERT OR REPLACE INTO standing_log SELECT * FROM standing_log"):
                with self.subTest(statement), self.assertRaisesRegex(sqlite3.Error, "append-only"):
                    db.execute(statement)


class LiftTests(StandingCase):
    def test_the_person_who_caused_it_cannot_lift_it_under_another_spelling(self):
        self.desk.split("one")
        item = standing.withdraw(self.state, "dataset", "one", reason="Wrong.", by="José García", caused_by="Ana Petrova")["item"]["item_id"]
        for name in ("Jose Garcia", "  JOSÉ  GARCÍA ", "Garcia, Jose", "J. García", "jose.garcia@fund.example", "Jоsé García", "JoseGarcia",
                     "Ana Petrova", "ana petrova", "A. Petrova", "Petrova", "Аnа Реtrоvа"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "cannot lift"):
                standing.lift(self.state, item, reason="Fine now.", by=name)
        for by, reason in (("Lea Brandt", " "), (" ", "Fine.")):
            with self.assertRaises(ValueError):
                standing.lift(self.state, item, reason=reason, by=by)
        self.assertEqual(standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")["identity"], "unauthenticated_local")

    def test_a_login_is_the_same_person_and_another_name_is_not(self):
        for login in ("aortiz", "AOrtiz@fund.example", "ortiza", "aOrtíz"):
            for name in ("Ana Ortiz", "Ortiz, Ana", "Ana María Ortiz"):
                self.assertTrue(standing.same_person(login, name) and standing.same_person(name, login), (login, name))
        for one, other in (("aortiz", "Ben Li"), ("aortiz", "Ben Ortiz"), ("bli", "Ana Ortiz"), ("aortiz", "Ana Li"), ("aortiz", "bortiz"), ("ao", "Ana Ortiz")):
            self.assertFalse(standing.same_person(one, other), (one, other))

    def test_unknown_things_are_refused(self):
        self.desk.split("one")
        for kind, subject in (("dataset", "nobody"), ("run", "f" * 32), ("configuration", "abc"), ("build", "x"), ("method", "../x")):
            with self.subTest(kind), self.assertRaises(ValueError):
                standing.withdraw(self.state, kind, subject, **WHY)
        self.assertEqual(standing.listed(self.state), {"items": []})


class OlderJournalTests(StandingCase):
    def test_a_restored_older_journal_does_not_lose_a_withdrawal(self):
        order = self.desk.order()
        self.desk.split("one")
        done = self.desk.study(order, "one")
        older = self.root / "older.sqlite3"
        shutil.copy2(self.state / "journal.sqlite3", older)
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "verified")
        item = standing.withdraw(self.state, "dataset", "one", **WHY)["item"]["item_id"]
        shutil.copy2(older, self.state / "journal.sqlite3")
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], standing.UNCLEAR)
        self.assertIn("older than the exposure register", self.desk.refused("study", parent=order, dataset_id="one", partition="training"))
        standing.withdraw(self.state, "dataset", "one", replaces=item, **WHY)
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "withdrawn")


class IncidentTests(StandingCase):
    def test_an_incident_closes_only_when_everything_has_an_outcome(self):
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("one")
        done = self.desk.study(order, "one")
        self.conclude(done["run_id"])
        cli(self.state, "row-trace", done["run_id"], "--output", self.root / "sent.json")
        code, text = cli(self.state, "incident", "open", "dataset", "one", "--by", "Ana Petrova", "--reason", "Wrong file.")
        self.assertEqual(code, 0, text)
        opened = json.loads(text)
        self.assertEqual(opened["people_to_tell"], "not set")
        self.assertEqual([entry["destination"] for entry in opened["affected"]["exports"]], [str((self.root / "sent.json").resolve())])
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "suspended")
        name, left = opened["incident_id"], opened["without_outcome"]
        self.assertGreaterEqual(len(left), 3)
        with self.assertRaisesRegex(ValueError, "no outcome yet"):
            standing.close_incident(self.state, name, reason="Done.", by="Ana Petrova")
        standing.step_incident(self.state, name, note="Recounted.", by="Ana Petrova", affected_items=left[:-1], outcome="Not used again.")
        with self.assertRaisesRegex(ValueError, "1 affected item"):
            standing.close_incident(self.state, name, reason="Done.", by="Ana Petrova")
        standing.step_incident(self.state, name, note="Told them.", by="Ana Petrova", affected_items=left[-1:], outcome="Recalled.")
        self.assertEqual(standing.close_incident(self.state, name, reason="Done.", by="Ana Petrova")["state"], "closed")
        self.assertEqual(self.finding(done["run_id"])["evidence_status"], "suspended", "closing lifts nothing")


class PolicyTests(FundCase):
    def test_a_hidden_withdrawal_is_neutral_and_never_looks_better(self):
        self.allow_sealed()
        order, training = self.trained("sealed", "hidden")
        item = self.ok("withdraw", "dataset", "hidden", "--by", "x", "--reason", "quagga is wrong")["item"]["item_id"]
        text = json.dumps(self.ok("show", training["run_id"]))
        self.assertIn("hidden", json.dumps(self.ok("standing")))
        with self.as_user(BEN):
            code, listed = self.cli("standing")
            self.clean(listed)
            self.assertEqual(json.loads(listed)["items"], [])
            self.assertIn(gate.COVERAGE, listed)
            for arguments in (("standing", item), ("lift-standing", item, "--by", "x", "--reason", "y")):
                code, answer = self.cli(*arguments)
                self.assertEqual(code, 1)
                self.assertIn("Unknown standing item", answer)
        self.assertIn(standing.NOTE, text)

    def test_a_visible_result_on_a_hidden_cause_gets_the_fixed_sentence(self):
        order, training = self.trained()
        self.ok("withdraw", "run", training["run_id"], "--by", "x", "--reason", "secret words")
        with patch.object(standing, "visible", return_value=False):
            finding = self.findings()[0]
        self.assertEqual(finding["standing"], {"state": standing.UNCLEAR, "note": standing.NOTE, "causes": []})
        self.assertNotEqual(finding["evidence_status"], "verified")

    def test_the_same_file_with_an_open_and_a_sealed_label(self):
        """Ben may see both and withdraws the sealed one. Ana sees only the open one."""
        order, training = self.trained()
        self.entries["osprey-copy"] = {**self.entries["fomc"], "collection": "project-osprey", "data_class": "sealed"}
        self.registry.write_text(json.dumps(self.entries), encoding="utf-8")
        plain = self.ok("list-datasets")["datasets"]
        self.allow_sealed(BEN)
        with self.as_user(BEN):
            item = self.ok("withdraw", "dataset", "osprey-copy", "--by", "x", "--reason", "osprey error 7391")["item"]["item_id"]
            seen, = self.ok("standing")["items"]
        self.assertEqual((seen["subject"], seen["reason"]), ("osprey-copy", "osprey error 7391"), "Ben may know the cause")
        fixed = {"state": standing.UNCLEAR, "note": standing.NOTE, "causes": []}
        code, text = self.cli("list-datasets")
        self.clean(text)
        listed = {entry["dataset_id"]: entry for entry in json.JSONDecoder().raw_decode(text)[0]["datasets"]}
        self.assertEqual(set(listed), {entry["dataset_id"] for entry in plain})
        self.assertEqual({name: entry["standing"] for name, entry in listed.items() if "standing" in entry}, {"fomc": fixed})
        shown = self.ok("show", training["run_id"])
        self.assertEqual(shown["standing"], fixed)
        self.assertNotEqual(self.findings()[0]["evidence_status"], "verified")
        code, text = self.cli("preflight", order, "--dataset-id", "fomc")
        self.clean(text)
        self.assertIn("Something this record depends on is not in good standing", text)
        for arguments in (("standing", item), ("standing", "0" * 32)):
            code, text = self.cli(*arguments)
            self.clean(text)
            self.assertIn("Unknown standing item.", text)

    def test_a_validated_result_whose_support_has_a_hidden_cause(self):
        """The other holdouts used open files. Their sealed copies are withdrawn by somebody who may see both."""
        runs = []
        for number in range(3):
            self.register(f"d{number}", panel(number), OPEN_DATA, "internal", evidence="operator_registered")
            order = self.order(f"idea{number}", earlier=number)
            self.split(f"d{number}")
            self.signed(self.opening(self.signed(*self.study(order, f"d{number}"))))
            runs.append(self.signed(*self.study(order, f"d{number}", "holdout"))["run_id"])
        last = next(item for item in self.findings() if item["run_id"] == runs[2])
        self.inside(lambda: interpretations.record(self.state, operation_id="v", run_id=runs[2], conclusion="validated", evidence_sha256=last["evidence_sha256"],
                                                   rationale="Criteria met.", revisit="New data."), "mcp:jarvis_record_conclusion")

        def note():
            return self.inside(lambda: interpretations.recall(self.state, run_id=runs[2]))["findings"][0]["attempts_note"]
        before = note()
        for number in range(2):
            self.entries[f"osprey-{number}"] = {**self.entries[f"d{number}"], "collection": "project-osprey", "data_class": "sealed"}
        self.registry.write_text(json.dumps(self.entries), encoding="utf-8")
        self.allow_sealed(BEN)
        with self.as_user(BEN):
            for number in range(2):
                self.ok("withdraw", "dataset", f"osprey-{number}", "--by", "x", "--reason", "osprey error 7391")
        self.assertIn("2 other holdouts", before)
        self.assertTrue(note().endswith("It could not be recorded as validated now: Something it was weighed with is no longer in good standing."), note())
        self.clean(note())

    def test_lifting_needs_a_signature_of_somebody_else(self):
        order, training = self.trained()
        item = self.ok("withdraw", "dataset", "fomc", "--by", "x", "--reason", "Wrong.")["item"]["item_id"]
        code, text = self.cli("lift-standing", item, "--by", "x", "--reason", "Fine.")
        self.assertEqual(code, 1)
        self.assertIn("cannot lift", text)
        with self.as_user(BEN):
            self.no("authorisation_required", "lift-standing", item, "--by", "x", "--reason", "Fine.")
            self.signed("lift-standing", item, "--by", "x", "--reason", "Fine.")
        self.assertEqual(self.findings()[0]["evidence_status"], "verified")


if __name__ == "__main__":
    unittest.main()

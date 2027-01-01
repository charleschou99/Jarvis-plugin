"""What a person and a client read and type around the two decisions: the command line, the review page, the recipe in parts and the feasibility note.

The rules behind them are tested in behavior_tests/. tests/test_study_mcp.py drives whole studies through the server.
"""
from contextlib import ExitStack, closing, redirect_stderr, redirect_stdout
from hashlib import sha256
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from threading import Thread
import unittest
from unittest.mock import patch

from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "behavior_tests"))  # After tests, where a module of the same name exists.
from daily.feasibility import assess  # noqa: E402
from evidence_support import PERSON, before_09, decided, reference  # noqa: E402
from kit import blind, datasets, engine, gate, monitoring, objections, plan, profiles, readiness  # noqa: E402
from kit.store import Journal  # noqa: E402
import panel_support  # noqa: E402
import readiness_support  # noqa: E402
from readiness_support import CUTOFFS, LOG, TOPICS  # noqa: E402
from review_http import LocalHTTPServer  # noqa: E402
import run  # noqa: E402
import server  # noqa: E402

TOPIC = "equity-events"


class Desk(readiness_support.Road):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state), "JARVIS_IMPORT_DIR": str(self.root)}))
        for name in ("JARVIS_REVIEW_UI_PORT", "JARVIS_POLICY_FILE"):
            os.environ.pop(name, None)

    def terminal(self, *arguments, code=0):
        """One command. Returns its answer as an object, or its text if it is none."""
        out, wrong = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(wrong):
            try:
                ended = run.main(["--state", str(self.state), "--trace", "off", *map(str, arguments)])
            except SystemExit as exc:
                ended = exc.code
        text = out.getvalue()
        self.assertEqual(ended or 0, code, text + wrong.getvalue())
        self.assertNotIn("Traceback", wrong.getvalue())
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text + wrong.getvalue()

    def written(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def framed(self, request, operation="frame"):
        return server.jarvis_frame_brief(request=server.ResearchRequest(**request), topic=TOPIC, operation_id=operation)


class CommandLine(Desk):
    def test_every_step_between_the_decisions(self):
        run_id = self.trained()
        found = self.terminal("check-study", run_id, code=1)
        self.assertEqual({item["code"] for item in found["blockers"]}, {"earlier_work_not_stated", "independent_calculation_missing"})
        self.assertEqual(self.terminal("check-study", run_id, "--screen", code=1).strip(), found["screen"])
        self.terminal("attach-log", run_id, "--log", self.written("log.json", {"entries": LOG, "texts": ["One historical test."], "cost_basis": "15 basis points for a round trip."}))
        packet = self.root / "packet.json"
        self.terminal("blind-packet", run_id, "-o", packet)
        answer = reference("event").answer(json.loads(packet.read_text(encoding="utf-8")))
        self.terminal("blind-compare", self.written("answer.json", answer))
        before = self.terminal("check-study", run_id)
        self.assertEqual((before["ready"], before["blockers"]), (True, []))

        self.terminal("review-packet", run_id, "-o", packet)
        given = {"packet_id": json.loads(packet.read_text(encoding="utf-8"))["packet_id"], "prepared_by": "Fresh reviewer", "objections": [{"id": "one", "claim": "No reason.", "check": None}]}
        self.assertEqual(self.terminal("review-submit", self.written("review.json", given), code=1)["review"]["open"], ["one"])
        self.assertEqual([item["code"] for item in self.terminal("check-study", run_id, code=1)["blockers"]], ["objection_open"])
        decided = self.terminal("review-resolve", run_id, "one", "--decision", "accept_study", "--reviewer", PERSON, "--note", "The brief gives it.")
        self.assertEqual(decided["review"]["state"], "answered")

        found = self.terminal("check-study", run_id)
        shut = json.dumps(self.terminal("freeze-training", run_id, code=1))
        self.assertIn("nobody has decided", shut)
        self.assertIn("Something changed", json.dumps(self.terminal("freeze-training", run_id, "--readiness-sha256", before["readiness_sha256"], "--person", PERSON, code=1)))
        self.terminal("freeze-training", run_id, "--readiness-sha256", found["readiness_sha256"], "--person", PERSON)
        held = self.terminal("study", self.at.order, "--dataset-id", "one", "--partition", "holdout")["run_id"]
        self.assertEqual(self.terminal("show", held)["opening"]["person"], PERSON)

        self.assertEqual(self.terminal("check-study", run_id, "--confirmation-dataset", "later", code=1)["blockers"][0]["code"], "dataset_unknown")
        self.later()
        ask = self.terminal("check-study", run_id, "--confirmation-dataset", "later")
        self.assertEqual((ask["ready"], ask["blockers"]), (True, []))
        self.assertTrue(self.terminal("preflight", self.at.order, "--dataset-id", "later", "--partition", "confirmation")["may_start"])
        used = self.terminal("study", self.at.order, "--dataset-id", "later", "--partition", "confirmation")
        self.assertEqual(self.terminal("show", used["run_id"])["output"]["n"], len(self.at.later))

    def test_the_person_accepts_each_warning_in_the_terminal(self):
        run_id = self.trained(plan={"claim": "estimate"})
        self.told(texts=None)
        found = self.terminal("check-study", run_id)
        decided = ("freeze-training", run_id, "--readiness-sha256", found["readiness_sha256"], "--person", PERSON)
        for left in ((), ("--accept-warning", "texts_not_attached"), ("--accept-warning", "all")):
            with self.subTest(left):
                said = json.dumps(self.terminal(*decided, *left, code=1))
                self.assertIn("warnings_open", said)
                for item in found["warnings"]:
                    self.assertIn(json.dumps(item["statement"])[1:-1], said)
        done = self.terminal(*decided, "--accept-warning", "texts_not_attached", "--accept-warning", "independent_calculation_missing")
        self.assertEqual((done["opening"]["person"], done["opening"]["accepted_warnings"]), (PERSON, ["independent_calculation_missing", "texts_not_attached"]))

    def test_the_person_accepts_a_warning_about_later_data_in_the_terminal(self):
        self.opened()
        self.later(self.at.later[:79])
        ask = self.terminal("check-study", self.at.training, "--confirmation-dataset", "later")
        self.assertEqual((ask["ready"], [item["code"] for item in ask["warnings"]]), (True, ["too_little_data"]))
        use = ("study", self.at.order, "--dataset-id", "later", "--partition", "confirmation")
        self.assertIn("nobody has decided", json.dumps(self.terminal(*use, code=1)))
        self.assertIn("until the person accepts", json.dumps(self.terminal(*use, "--readiness-sha256", ask["readiness_sha256"], "--person", PERSON, code=1)))
        used = self.terminal(*use, "--readiness-sha256", ask["readiness_sha256"], "--person", PERSON, "--accept-warning", "too_little_data")
        self.assertEqual(self.terminal("show", used["run_id"])["opening"]["later_data"]["accepted_warnings"], ["too_little_data"])

    def test_a_person_says_that_nothing_came_before(self):
        run_id = self.trained()
        self.assertIn("name of the person", self.terminal("attach-log", run_id, "--nothing-to-add", code=1))
        self.assertIn("Nothing was given", self.terminal("attach-log", run_id, code=1))
        self.terminal("attach-log", run_id, "--nothing-to-add", "--person", PERSON)
        self.assertNotIn("earlier_work_not_stated", [item["code"] for item in self.terminal("check-study", run_id, code=1)["blockers"]])

    def test_a_damaged_file_is_named_and_changes_nothing(self):
        run_id = self.trained()
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            before = list(db.iterdump())
            for name, content, words in (("list.json", [], "one JSON object with entries"), ("text.json", "x", "one JSON object with entries"), ("more.json", {"entries": LOG, "person": "Ana"}, "one JSON object with entries"),
                                         ("odd.json", {"entries": [{"at": "2016-01-01"}]}, "Entry 1")):
                with self.subTest(name):
                    self.assertIn(words, self.terminal("attach-log", run_id, "--log", self.written(name, content), code=1))
            (self.root / "broken.json").write_text("{", encoding="utf-8")
            for command in (("attach-log", run_id, "--log", self.root / "broken.json"), ("attach-log", run_id, "--log", self.root / "absent.json"), ("review-submit", self.root / "broken.json"),
                            ("review-submit", self.written("empty.json", {})), ("register-dataset", self.root / "one.csv", "--meta", self.root / "broken.json"),
                            ("check-study", self.at.order), ("check-study", "f" * 32), ("check-study", self.at.order, "--confirmation-dataset", "one"),
                            ("review-resolve", run_id, "one", "--decision", "accept_study", "--reviewer", PERSON, "--note", "x")):
                with self.subTest(command=command):
                    self.terminal(*command, code=1)
            self.assertEqual(list(db.iterdump()), before)

    def test_another_training_run_than_the_frozen_one_is_named(self):
        run_id = self.prepared()
        second = self.terminal("study", self.at.order, "--dataset-id", "one", "--variation-reason", "To see the same again.")["run_id"]
        found = self.terminal("check-study", run_id)
        self.terminal("freeze-training", run_id, "--readiness-sha256", found["readiness_sha256"], "--person", PERSON)
        self.later()
        words = f"Another training run of this work order was frozen: {run_id}. Ask about that one."
        self.assertIn(words, self.terminal("check-study", second, "--confirmation-dataset", "later", code=1))
        with self.assertRaisesRegex(ToolError, words):
            server.jarvis_check_study(second, "later")
        self.assertEqual(server.jarvis_check_study(run_id, "later")["dataset_id"], "later")

    def test_a_dataset_from_the_terminal(self):
        rows = readiness_support.study_of("event")[1]
        self.register("fresh", rows)
        del self.entries["fresh"]
        (self.root / "registry.json").write_text(json.dumps(self.entries), encoding="utf-8")
        meta = {"dataset_id": "fresh", "source": "Made-up panel", "version": "1", "asset_class": "equities", "date_column": "date", "by": PERSON, "request": "The first idea"}
        self.assertIn("asset_class", self.terminal("register-dataset", self.root / "fresh.csv", "--meta", self.written("meta.json", {**meta, "asset_class": "houses"}), code=1))
        added = self.terminal("register-dataset", self.root / "fresh.csv", "--meta", self.written("meta.json", meta))
        self.assertNotIn(rows[0]["return_after"], json.dumps(added))
        self.terminal("split-dataset", "fresh", "--training-through", CUTOFFS["event"], "--date-column", "date", "--entry-column", "decision_date")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            receipt, = db.execute("SELECT * FROM dataset_splits WHERE dataset_id='fresh'").fetchone()[1:]
        self.assertIn("decision_date", json.dumps(json.loads(receipt)["intervals"]))

    def test_an_option_that_was_left_out_is_not_recorded(self):
        """A retry of a command from before 0.8.1 has to give the same operation."""
        base, rows, _ = readiness_support.study_of("event")
        draft = self.op("framing", request=readiness_support.whole("event", base, rows), operation_id="one", topic=TOPICS["event"])
        self.terminal("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--reviewer", PERSON)
        self.register("one", rows, asset_class="equities")
        self.terminal("split-dataset", "one", "--training-through", CUTOFFS["event"], "--date-column", "date")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            stored = "\n".join(db.iterdump())
        for name in ("carries", "entry_column"):
            self.assertNotIn(name, stored)


class Carried(Desk):
    def corrected(self):
        """The approved design with another version of the installed method, which a passed recipe review covers. Returns (approval, draft)."""
        first = self.approved()["run_id"]
        brief = self.at.draft["output"]["brief"]
        method = {name: value for name, value in brief["analysis_method"].items() if name != "implementation_sha256"} | {"name": "The same calculation, faster"}
        profiles.revise_profile(self.state, brief["profile_id"], {"analysis_method": method}, 1, "again")
        draft = server.jarvis_frame_brief(profile_id=brief["profile_id"], operation_id="again")
        with closing((journal := Journal(self.state)).db):
            checked = journal.start("engineering", "recipe-review", None, {}, {"status": "off"})
            journal.finish(checked, "ok", {"profile_id": brief["profile_id"], "analysis_method": draft["output"]["brief"]["analysis_method"], "checks": "passed"}, {"status": "off"}, {"criteria": "recipe-review/v1"})
        return first, draft

    def test_the_tool_moves_an_approval_with_its_person(self):
        first, draft = self.corrected()
        given = {"draft_id": draft["run_id"], "brief_sha256": draft["output"]["brief_sha256"]}
        for wrong in ("f" * 32, draft["run_id"]):
            with self.assertRaises(ToolError):
                server.jarvis_approve_brief(**given, carries=wrong)
        moved = server.jarvis_approve_brief(**given, reviewer="Somebody else", carries=first)
        shown = server.jarvis_get_run(moved["approval_id"])["output"]
        self.assertEqual((shown["reviewer"], shown["carried"]["approval_id"]), (PERSON, first))
        self.assertNotIn("Somebody else", json.dumps(shown))
        self.assertEqual(server.jarvis_approve_brief(**given, carries=first)["approval_id"], moved["approval_id"])

    def test_the_terminal_moves_it_too_and_refuses_another_design(self):
        first, draft = self.corrected()
        moved = self.terminal("approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--carries", first)
        self.assertEqual((moved["output"]["reviewer"], moved["output"]["carried"]["approval_id"]), (PERSON, first))
        brief = self.at.draft["output"]["brief"]
        profiles.revise_profile(self.state, brief["profile_id"], {"round_trip_cost": "0.99"}, 2, "costlier")
        other = server.jarvis_frame_brief(profile_id=brief["profile_id"], operation_id="costlier")
        with self.assertRaisesRegex(ToolError, "round_trip_cost"):
            server.jarvis_approve_brief(other["run_id"], other["output"]["brief_sha256"], carries=first)


class Older(Desk):
    def test_damaged_observations_refuse_freeze_and_leave_an_audit_record(self):
        run_id = self.prepared()
        choice = decided(self.check())
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            for count, damaged in enumerate((None, {}, {"rows": []}, {"rows": [None]}, {"rows": {}}), 1):
                with self.subTest(damaged=damaged), patch.object(datasets, "_snapshot", side_effect=AssertionError("data access")):
                    with db:
                        db.execute("UPDATE runs SET input=? WHERE id=?", (json.dumps(damaged), run_id))
                    with self.assertRaises(ValueError) as check:
                        self.check()
                    self.assertEqual(check.exception.code, "record_unreadable")
                    with self.assertRaises(ValueError) as refused:
                        self.op("freeze-training", run=run_id, **choice)
                    self.assertEqual(refused.exception.code, "record_unreadable")
                    events = list(db.execute("SELECT details FROM events WHERE run_id=? AND kind=?", (run_id, readiness.REFUSED)))
                    self.assertEqual(len(events), count)
                    self.assertEqual(json.loads(events[-1][0])["codes"], ["record_unreadable"])
                    self.assertFalse(db.execute("SELECT 1 FROM events WHERE kind=?", (readiness.OPENING,)).fetchone())

    def test_confirmation_of_a_corrupt_training_record_never_loads_later_rows(self):
        run_id = self.prepared()
        self.op("freeze-training", run=run_id, **decided(self.check()))
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("UPDATE runs SET input=json_remove(input,'$.rows') WHERE id=?", (run_id,))
        with patch.object(readiness, "_later_rows", side_effect=AssertionError("later observations")):
            found = readiness.confirmation(self.state, self.at.order, "fresh")
        self.assertFalse(found["ready"])
        self.assertIsNone(found["power"])
        self.assertEqual([item["code"] for item in found["blockers"]], ["record_unreadable"])

    def test_each_step_of_a_study_that_was_approved_before_the_rules_names_the_next_tool(self):
        approval = self.approved()["run_id"]
        before_09(self.state, approval)
        self.at.order = self.op("order", parent=approval)["run_id"]
        self.register("one", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        run_id = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        check = server.jarvis_check_study(run_id)
        self.assertEqual(check["highest_grade"]["holdout"], "exploratory")
        self.assertEqual(check["next_tool"], "jarvis_freeze_training")
        self.op("freeze-training", run=run_id)
        self.assertEqual(server.jarvis_check_study(run_id)["next_tool"], "jarvis_run_study")
        self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        self.assertEqual(server.jarvis_check_study(run_id)["next_tool"], "jarvis_record_conclusion")

    def test_removing_the_rules_after_training_cannot_authorize_a_freeze_or_reuse(self):
        for opened in (False, True):
            with self.subTest(opened=opened), ExitStack() as stack:
                if opened:
                    self.setUp()
                run_id = self.prepared() if opened else self.trained()
                if opened:
                    self.op("freeze-training", run=run_id, **decided(self.check()))
                # Deliberately contradict the approval already bound to the study receipt.
                before_09(self.state, self.at.approval)
                guards = [stack.enter_context(patch.object(owner, name, side_effect=AssertionError(name)))
                          for owner, name in ((gate, "release_freeze"), (gate, "release_holdout"), (monitoring, "_source"),
                                              (datasets, "_snapshot"), (datasets, "_open_rows"), (datasets, "_partition_rows"),
                                              (datasets, "partition_rows"),
                                              (readiness, "_about_held_rows"))]
                with self.assertRaises(ValueError) as check:
                    self.check()
                self.assertEqual(check.exception.code, "record_unreadable" if opened else "training_changed")
                guards.append(stack.enter_context(patch.object(gate, "rows", side_effect=AssertionError("rows"))))
                with self.assertRaises(ValueError) as freeze:
                    self.op("freeze-training", run=run_id)
                self.assertEqual(freeze.exception.code, "training_changed")
                self.assertFalse(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])
                result = engine.operate(self.state, "study", parent=self.at.order, dataset_id="one", partition="holdout")
                self.assertEqual(result["output"]["code"], "record_unreadable" if opened else "not_frozen")
                for guard in guards:
                    guard.assert_not_called()


class Example(Desk):
    def test_the_example_of_a_whole_study_opens_its_holdout(self):
        """Everything a person can try comes from the plugin. The data is made up, so the result stays an exercise."""
        given = server.jarvis_get_example(whole_study=True)
        draft = server.jarvis_frame_brief(server.ResearchRequest(**given["request"]), topic=given["topic"])
        self.assertEqual((draft["output"]["readiness"], draft["output"]["execution_readiness"]), ("review", "ready"), draft["output"])
        approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], PERSON)["approval_id"]
        server.jarvis_split_dataset(given["dataset_id"], **given["split"])
        order = server.jarvis_create_work_order(approval)["run_id"]
        training = server.jarvis_run_study(order, given["dataset_id"])["run_id"]
        server.jarvis_attach_log(training, **given["log"], person=PERSON)
        server.jarvis_blind_compare(training, reference("event").answer(server.jarvis_blind_packet(training)))
        found = server.jarvis_check_study(training)
        self.assertEqual((found["ready"], found["blockers"]), (True, []))
        server.jarvis_freeze_training(training, found["readiness_sha256"], PERSON)
        held = server.jarvis_run_study(order, given["dataset_id"], partition="holdout")
        shown = server.jarvis_get_run(held["run_id"])["grade"]
        self.assertEqual((held["status"], shown["grade"], shown["criteria_met"]), ("ok", "exploratory", True))
        self.assertIn("synthetic", shown["statement"])
        with self.assertRaisesRegex(ToolError, "equity-events"):
            server.jarvis_get_example(topic="index-options", whole_study=True)


class Packets(Desk):
    def test_a_packet_that_no_longer_fits_its_study_is_not_handed_out_again(self):
        run_id = self.trained()
        self.told()
        for kind, hand_out, answer in (("blind_packet", server.jarvis_blind_packet, lambda given: server.jarvis_blind_compare(run_id, given)),
                                       ("review_packet", server.jarvis_review_packet, lambda given: server.jarvis_submit_objections(run_id, given))):
            with self.subTest(kind):
                packet = hand_out(run_id)
                self.assertEqual(hand_out(run_id, packet["packet_id"])["rows"], packet["rows"])
                self.journal("UPDATE events SET details=json_set(details, '$.packet_sha256', ?) WHERE kind=?", ("0" * 64, kind))
                given = reference("event").answer(packet) if kind == "blind_packet" else {"packet_id": packet["packet_id"], "prepared_by": "Reviewer", "objections": []}
                for again in (lambda: hand_out(run_id, packet["packet_id"]), lambda: answer(given)):
                    with self.assertRaisesRegex(ToolError, "no longer matches the study it was issued for. Next action: Tell the person"):
                        again()

    def test_a_long_packet_can_be_handed_on_as_a_file(self):
        run_id = self.trained()
        self.told()
        for hand_out, whole in ((server.jarvis_blind_packet, blind.reissued), (server.jarvis_review_packet, objections.reissued)):
            with self.subTest(hand_out.__name__):
                given = hand_out(run_id, to_file=True)
                self.assertEqual(json.loads(Path(given["file"]).read_text(encoding="utf-8")), whole(self.state, run_id, given["packet_id"]))
                self.assertEqual((Path(given["file"]).parent, "rows" in given and type(given["rows"])), (self.root.resolve(), int))
        with patch.dict(os.environ, {"JARVIS_IMPORT_DIR": ""}), self.assertRaisesRegex(ToolError, "No import folder is set"):
            server.jarvis_blind_packet(run_id, to_file=True)

    def journal(self, query, values=()):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute(query, values)


class Recipe(Desk):
    def setUp(self):
        super().setUp()
        self.framed({"question": "Do stocks rise after news?"})
        self.texts = {"configuration_text": '{"module": "daily_range_gap"}\n', "implementation": "# für alle: 价格 \n" * 6000, "patch": "+x\n" * 40_000}
        self.stored = {"profile_id": "p", "revision": 2, "profile_sha256": "1" * 64, "configuration": {"module": "daily_range_gap"}, **self.texts,
                       **{f"{name}_sha256": sha256(self.texts[key].encode()).hexdigest() for name, key in (("configuration", "configuration_text"), ("implementation", "implementation"), ("patch", "patch"))},
                       "checks": "passed", "configuration_file": "factories/recipes/c.json", "implementation_file": "factories/recipes/m.py", "synthetic_result": {"events": list(range(9000))}}
        self.run_id = "a" * 32
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)", (self.run_id, "engineering", "recipe-review", "", None, "ok", "{}", json.dumps(self.stored), "{}"))

    def test_a_summary_first_and_every_character_on_request(self):
        found = server.jarvis_review_recipe(self.run_id)
        self.assertLess(len(json.dumps(found)), 4000)
        self.assertEqual((found["checks"], found["implementation_file"], found["patch_sha256"]), ("passed", "factories/recipes/m.py", self.stored["patch_sha256"]))
        self.assertEqual(set(found["parts"]), {*self.texts, "synthetic_result"})
        for name, whole in {**self.texts, "synthetic_result": None}.items():
            with self.subTest(name):
                text, first, calls = "", 1, 0
                while True:
                    part = server.jarvis_review_recipe(self.run_id, part=name, first_character=first)
                    self.assertLessEqual(len(part["text"]), server.AT_ONCE)
                    text, calls = text + part["text"], calls + 1
                    if part["last_character"] == part["characters"]:
                        break
                    first = part["last_character"] + 1
                    self.assertIn(f"part {name} and first_character {first}", part["next_action"])
                self.assertEqual(found["parts"][name], {"characters": len(text), "sha256": sha256(text.encode()).hexdigest()})
                self.assertEqual(calls, -(-len(text) // server.AT_ONCE))
                if whole is None:
                    self.assertEqual(json.loads(text), self.stored["synthetic_result"])
                else:
                    self.assertEqual(text, whole)

    def test_what_does_not_exist_is_said(self):
        size = len(self.texts["configuration_text"])
        self.assertEqual(server.jarvis_review_recipe(self.run_id, "configuration_text", size)["text"], "\n")
        with self.assertRaisesRegex(ToolError, f"has {size} characters. Give first_character from 1 to {size}"):
            server.jarvis_review_recipe(self.run_id, "configuration_text", size + 1)
        with self.assertRaises(ToolError):
            server.jarvis_review_recipe("b" * 32, "patch")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("UPDATE runs SET output=json_set(output, '$.patch', 'other') WHERE id=?", (self.run_id,))
        for part in (None, "patch"):
            with self.assertRaises(ToolError):
                server.jarvis_review_recipe(self.run_id, part)


class ReviewPage(Desk):
    """The page on which a person decides about the brief."""

    def served(self, draft):
        server.jarvis_submit_review(draft["run_id"])
        with LocalHTTPServer(("127.0.0.1", 0), server.local_review_handler("Researcher")) as http:
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                with closing(HTTPConnection("127.0.0.1", http.server_port, timeout=15)) as conn:
                    conn.request("GET", f"/review/{draft['run_id']}")
                    answer = conn.getresponse()
                    self.assertEqual(answer.status, 200)
                    return answer.read().decode()
            finally:
                http.shutdown()
                thread.join()

    def request(self, kind="event", method=None, **options):
        base, rows, _ = readiness_support.study_of(kind)
        if method:
            base = panel_support.request(method, panel_support.specification(method, CUTOFFS[kind]))
        return readiness_support.whole(kind, base, rows, **options)

    def test_the_plan_stands_on_the_page_and_in_the_answer(self):
        draft = self.framed(self.request(plan={"effect_basis": "<b>Two</b> studies & a guess.", "attempts_elsewhere": {"count": 4, "note": "In a notebook."}}))
        page = self.served(draft)
        self.assertIn("&lt;b&gt;Two&lt;/b&gt; studies &amp; a guess.", page)
        self.assertNotIn("<b>Two</b>", page)
        for words in ("In a notebook.", "Evidence plan", *(name for name, _ in plan.lines(draft["output"]["brief"]["evidence_plan"]))):
            self.assertIn(words, page)
        self.assertNotIn("holdout stays shut", page)
        self.assertIn("In a notebook.", draft["evidence_plan_markdown"])
        self.assertEqual(server.jarvis_get_run(draft["run_id"])["evidence_plan_markdown"], draft["evidence_plan_markdown"])

    def test_a_missing_plan_is_said_where_the_person_decides(self):
        page = self.served(self.framed(self.request(evidence_plan=None)))
        self.assertEqual(page.count("holdout stays shut"), 1)

    def test_a_benchmark_column_is_named(self):
        method = panel_support.settings("portfolio", periods_per_year=12, return_column="outcome", hold_cost_column=None, benchmark={"kind": "column", "column": "market_return"})
        draft = self.framed(self.request("portfolio", method))
        self.assertEqual(draft["output"]["execution_readiness"], "ready", draft["output"])
        # Once for the idea and once for the installed method.
        self.assertEqual(self.served(draft).count("Benchmark return of each period · column market_return"), 2)
        found = assess(self.state, server.jarvis_get_profile(draft["output"]["profile_id"]))
        self.assertEqual((found["method_status"], found["blockers"]), ("ready", []))
        other = profiles.create_profile(self.state, TOPIC, {**self.request("portfolio", method), "specification": None, "evidence_plan": None, "validation_criteria": None, "benchmark": {"kind": "zero"}}, "zero")
        self.assertIn("Benchmark mismatch: research is zero; installed method is column 'market_return'.", assess(self.state, other)["blockers"])

    def test_a_plan_that_contradicts_the_brief_is_a_blocker_with_its_words(self):
        saved = server.jarvis_create_profile(topic=TOPIC, operation_id="odd", request=server.ResearchRequest(**self.request(plan={"study_type": "portfolio"})))
        found = assess(self.state, saved)
        self.assertEqual((found["method_ready"], found["method_status"]), (False, "incompatible"))
        self.assertTrue(any("plan" in item for item in found["blockers"]), found["blockers"])


if __name__ == "__main__":
    unittest.main()

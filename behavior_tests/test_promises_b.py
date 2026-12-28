"""Promises of docs/study-path.md, from "The second calculation" to the end, and of docs/standing.md. Every expected result comes from the guide."""
from contextlib import closing, redirect_stderr, redirect_stdout
import copy
import csv
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
from statistics import fmean, stdev
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence_support import PERSON, agree, decided
from holdout_fixtures import csv_bytes, dump, known
from kit import blind, engine, interpretations, monitoring, objections, outcomes, profiles, readiness, standing, validation
from kit.store import Journal
import readiness_support
from readiness_support import APPROVED, CUTOFFS, ENDS
import run
from test_monitoring import MonitorCase, limits_file
from test_readiness import Gate
from test_standing import WHY, StandingCase

ROOT = Path(__file__).resolve().parents[1]
OTHER = "Lea Brandt"  # Neither recorded nor caused anything.


def terminal(state, *arguments):
    """(exit code, output, error output) of one command."""
    out, wrong = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(wrong):
        try:
            code = run.main(["--state", str(state), "--trace", "off", *map(str, arguments)])
        except SystemExit as stopped:
            code = stopped.code
    return code or 0, out.getvalue(), wrong.getvalue()


def net(rows):
    return [float(row["return_after"]) - float(row["return_before"]) - float(row["sector_change"]) - 0.15 for row in rows]


def holdout_with(rows, errors):
    """The same events, where the mean of the holdout after costs lies this many standard errors above 0."""
    held = net([row for row in rows if row["date"] > CUTOFFS["event"]])
    shift = errors * stdev(held) / math.sqrt(len(held)) - fmean(held)
    return [{**row, "return_after": f"{float(row['return_after']) + shift:.6f}"} if row["date"] > CUTOFFS["event"] else row for row in rows]


class Kept(Gate):
    """A study is made once for each class of tests, and every test works on its own copy."""
    made = {}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.made, cls.store = {}, TemporaryDirectory(prefix="jarvis-promises-")
        cls.addClassCleanup(cls.store.cleanup)

    def begin(self, name, make):
        folder = Path(self.store.name) / name
        if name not in self.made:
            make()
            shutil.copytree(self.root, folder)
            self.made[name] = copy.deepcopy((self.at, self.entries))
        else:
            shutil.copytree(folder, self.root, dirs_exist_ok=True)
            self.at, self.entries = copy.deepcopy(self.made[name])

    def ask(self, name="later"):
        return readiness.confirmation(self.state, self.at.order, name)

    def finding(self, run_id):
        return outcomes.findings(self.state, run_id=run_id)[0]

    def concluded(self, run_id):
        return interpretations.recall(self.state, run_id=run_id)["findings"][0]["conclusion"]

    def refused(self, code, action, **options):
        """The operation is refused with this code."""
        try:
            result = engine.operate(self.state, action, **options)
        except ValueError as problem:
            self.assertIn(code, [getattr(problem, "code", None), *(item["code"] for item in getattr(problem, "findings", ()))], str(problem))
            return
        self.assertEqual(result["status"], "failed", "it was accepted")
        self.assertIn(code, json.dumps(result["output"]))


class SecondOpinion(Kept):
    """The second calculation and the reviewer."""

    def setUp(self):
        super().setUp()
        self.begin("prepared", self.prepared)

    def test_a_review_changes_the_line_about_it_and_no_grade(self):
        """study-path.md: "A review is never required, approves nothing and does not raise the grade. The line Challenged [...] says whether somebody looked for faults"."""
        def line(found):
            return next(line for line in found["screen"].splitlines() if "**Challenged**" in line)
        before = self.check()
        self.assertTrue(before["ready"])
        self.object(("costs", "The costs are too low.", {"kind": "multiply_costs", "factor": 1.1}))
        after = self.check()
        self.assertEqual((after["ready"], after["highest_grade"], after["blockers"], after["warnings"]), (True, before["highest_grade"], [], []))
        self.assertIn("Nobody looked for faults", line(before))
        self.assertNotIn("Nobody looked for faults", line(after))
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
        self.open_it()
        self.assertEqual(validation.grade(self.state, self.at.holdout)["grade"], "historical_holdout")

    def test_what_is_open_after_three_rounds_is_decided_by_a_person(self):
        """study-path.md: "There are at most three rounds. What stays open is decided by a person, with name and reason"."""
        for number in range(3):
            self.object((f"o{number}", "The prices are wrong.", None))
        with self.assertRaises(ValueError) as caught:
            readiness.review_packet(self.state, self.at.training)
        self.assertEqual(caught.exception.code, "rounds_used")
        for number in range(3):
            self.assertEqual(self.codes(self.check()), ["objection_open"])
            objections.resolve(self.state, self.at.training, f"o{number}", "accept_study", PERSON, "Compared with the exchange.")
        self.assertTrue(self.check()["ready"])
        self.assertEqual(self.open_it(), self.at.holdout)

    def test_the_command_ends_with_1_while_an_earlier_objection_is_open(self):
        """study-path.md: "`review-submit` ends with 1 while an objection is open"."""
        self.object(("prices", "The prices are wrong.", None))

        def submit(name, *found):
            packet = readiness.review_packet(self.state, self.at.training)
            path = self.root / "answer.json"
            path.write_text(json.dumps({"packet_id": packet["packet_id"], "prepared_by": "Fresh reviewer", "objections": list(found)}), encoding="utf-8")
            return terminal(self.state, "review-submit", path)[0]
        self.assertEqual(submit("second"), 1, "nothing new was objected, and the first objection is still open")
        objections.resolve(self.state, self.at.training, "prices", "accept_study", PERSON, "Compared with the exchange.")
        self.assertEqual(submit("third", {"id": "costs", "claim": "The costs are too low.", "check": {"kind": "multiply_costs", "factor": 1.1}}), 0)

    def test_the_checks_of_a_reviewer_are_those_of_the_guide(self):
        """study-path.md: "the fixed check that would show it: `delay_score`, `multiply_costs`, [...] or `availability`"."""
        text = (ROOT / "docs/study-path.md").read_text(encoding="utf-8").partition("## The reviewer")[2].partition("\n\n## ")[0]
        named = set(re.findall(r"`([a-z_]+)`", text)) - {"jarvis_resolve_objection"}
        self.assertEqual(set(readiness.review_packet(self.state, self.at.training)["checks"]), named)

    def test_a_long_packet_comes_in_parts_of_one_size(self):
        """study-path.md: "A long packet comes in parts of about 30,000 characters. All parts carry the same `packet_id`, and only together they are the packet"."""
        import server
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)}):
            for hand_out, whole in ((server.jarvis_blind_packet, blind.reissued), (server.jarvis_review_packet, objections.reissued)):
                with self.subTest(hand_out.__name__):
                    parts = [hand_out(self.at.training)]
                    while (at := parts[-1]["rows_in_this_part"])["last"] < at["of"]:
                        parts.append(hand_out(self.at.training, parts[0]["packet_id"], at["last"] + 1))
                    self.assertEqual({part["packet_id"] for part in parts}, {parts[0]["packet_id"]})
                    rows = whole(self.state, self.at.training, parts[0]["packet_id"])["rows"]
                    self.assertEqual([row for part in parts for row in part["rows"]], rows)

                    def size(some):
                        return len(json.dumps(some, ensure_ascii=False))
                    self.assertEqual(len(parts) > 1, size(rows) > 33_000)
                    self.assertLess(max(size(part["rows"]) for part in parts), 34_000)

    def test_nothing_of_a_withdrawn_study_leaves_jarvis_until_it_is_lifted(self):
        """standing.md: "It cannot be concluded on, frozen, exported or counted as support"."""
        item = standing.withdraw(self.state, "run", self.at.training, suspend=True, **WHY)["item"]["item_id"]
        packets = {"blind-packet": self.root / "blind.json", "review-packet": self.root / "review.json"}
        for command, path in packets.items():
            with self.subTest(command):
                self.assertEqual((terminal(self.state, command, self.at.training, "-o", path)[0], path.exists()), (1, False))
        with self.assertRaises(ValueError):
            interpretations.record(self.state, operation_id="held", run_id=self.at.training, conclusion="inconclusive", evidence_sha256=self.finding(self.at.training)["evidence_sha256"], rationale="A test.", revisit="New data.")
        with self.assertRaises(ValueError):
            engine.operate(self.state, "freeze-training", run=self.at.training, readiness_sha256="0" * 64, person=PERSON)
        self.assertEqual(self.op("show", run=self.at.training)["output"]["n"], self.finding(self.at.training)["result"]["n"])  # It stays readable.
        standing.lift(self.state, item, reason="Checked.", by=OTHER)
        for command, path in packets.items():
            self.assertEqual((terminal(self.state, command, self.at.training, "-o", path)[0], path.exists()), (0, True))
        self.assertEqual(self.conclude(self.at.training, "inconclusive")["conclusion"], "inconclusive")
        self.assertTrue(self.check()["ready"])


class Upheld(Kept):
    def test_an_objection_that_its_number_upholds_waits_for_a_person(self):
        """study-path.md: "Jarvis calculates the check, so an objection is upheld or rejected by a number", and what stays open "is decided by a person"."""
        base, rows, later = readiness_support.study_of("event")
        shift = 0.2 - fmean(value for row, value in zip(rows, net(rows)) if row["date"] <= CUTOFFS["event"])
        with patch.object(readiness_support, "study_of", return_value=(base, [{**row, "return_after": f"{float(row['return_after']) + shift:.6f}"} for row in rows], later)):
            self.trained()  # 0.2 after a cost of 0.15 is less than nothing at three times the cost, and more than nothing at 1.5 times.
        found = self.object(("dear", "The costs are far too low.", {"kind": "multiply_costs", "factor": 3}), ("dearer", "The costs are a little too low.", {"kind": "multiply_costs", "factor": 1.5}))
        self.assertEqual([item["outcome"] for item in found["objections"]], ["upheld", "rejected"])
        self.assertIn("objection_open", self.codes(self.check()))
        objections.resolve(self.state, self.at.training, "dear", "accept_study", PERSON, "Nobody pays three times as much.")
        self.assertNotIn("objection_open", self.codes(self.check()))


class Corrected(Kept):
    def test_corrected_code_keeps_the_objections_and_the_rounds_of_the_design(self):
        """study-path.md: "An objection belongs to the design", and with corrected code "the design is the same"."""
        self.prepared()
        first, approval, idea = self.at.training, self.at.approval, self.at.draft["output"]["profile_id"]
        self.object(("prices", "The prices are wrong.", None))
        method = {name: value for name, value in self.at.draft["output"]["brief"]["analysis_method"].items() if name != "implementation_sha256"}
        profiles.revise_profile(self.state, idea, {"analysis_method": {**method, "name": "The same calculation, faster"}}, 1, "again")
        draft = self.op("framing", profile=idea, operation_id="again")
        brief = draft["output"]["brief"]
        with closing((journal := Journal(self.state)).db):
            checked = journal.start("engineering", "recipe-review", None, {}, {"status": "off"})
            journal.finish(checked, "ok", {"profile_id": idea, "analysis_method": brief["analysis_method"], "checks": "passed"}, {"status": "off"}, {"criteria": "recipe-review/v1"})
        carried = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], carries=approval)["run_id"]
        order = self.op("order", parent=carried)["run_id"]
        self.at.training = self.op("study", parent=order, dataset_id="one")["run_id"]
        self.assertNotEqual(self.at.training, first)
        self.told()
        agree(self.state, self.at.training)
        self.assertIn("objection_open", self.codes(self.check()))
        self.assertEqual(readiness.review_packet(self.state, self.at.training)["round"], 2)


class Panels(Kept):
    """The packets and the later data of a study whose observations are periods."""

    def opened_with_a_note(self):
        real = readiness_support.study_of

        def noted(kind, **changes):
            base, rows, later = real(kind, **changes)
            return base, [{**row, "desk_note": f"note-{number}"} for number, row in enumerate(rows)], [{**row, "desk_note": "later"} for row in later]
        with patch.object(readiness_support, "study_of", noted):
            self.trained("portfolio")
        self.told()
        self.at.packets = blind.packet(self.state, self.at.training), readiness.review_packet(self.state, self.at.training)
        agree(self.state, self.at.training)
        self.open_it()

    def setUp(self):
        super().setUp()
        self.begin("portfolio", self.opened_with_a_note)

    def test_the_two_packets_of_a_portfolio_hold_no_result(self):
        """study-path.md: "A blind packet has only the columns that the approved specification names [...] It holds no result". The review packet "holds no result" too."""
        output = self.op("show", run=self.at.training)["output"]
        first, second = self.at.packets
        self.assertNotIn("desk_note", first["columns"])
        self.assertIn("desk_note", second["columns"])  # The training rows as they are: any column may show a fault.
        self.assertEqual({len(row) for row in first["rows"]}, {len(first["columns"]) + 1})
        results = {str(output["mean_excess_change"]), *(str(value) for value in output["by_event"].values() if len(str(value)) > 9)}  # A short one can stand in a row by chance.
        self.assertGreater(len(results), 50)
        for packet in (first, second):
            self.assertEqual([word for word in results if word in json.dumps(packet)], [])
        last = first["columns"].index(ENDS["portfolio"]) + 1  # The first value of a row is its number.
        self.assertLessEqual(max(row[last] for row in first["rows"]), CUTOFFS["portfolio"])  # The training rows, and none of the holdout.

    def test_every_day_of_a_later_period_lies_after_the_approval(self):
        """study-path.md: "Every decision, entry and exit has to lie after the approval"."""
        limit, end = APPROVED["portfolio"][:10], ENDS["portfolio"]
        periods = sorted({row[end] for row in self.at.later})
        for name in ("decision_date", "entry_date"):
            with self.subTest(name):
                rows = [{**row, "available_at": limit, "decision_date": limit, **({"entry_date": limit} if name == "entry_date" else {})} if row[end] == periods[0] else row for row in self.at.later]
                self.assertIn("dates_before_approval", self.codes(self.ask(self.later(rows, name.replace("_", "-")))))
        self.assertEqual(self.codes(self.ask(self.later())), [])

    def test_a_fault_of_later_periods_is_named_and_the_corrected_file_confirms(self):
        """study-path.md: "`dates_unreadable`, `values_missing`: Correct the file and register it under a new ID", and "a refusal costs nothing"."""
        rows, end = self.at.later, ENDS["portfolio"]
        for code, change in (("values_missing", {"outcome": ""}), ("dates_unreadable", {end: "soon"}), ("dates_not_over", {end: "2999-01-01"})):
            with self.subTest(code):
                name = self.later([*rows[:-1], {**rows[-1], **change}], code.replace("_", "-"))
                self.assertIn(code, self.codes(self.ask(name)))
                self.refused(code, "study", parent=self.at.order, dataset_id=name, partition="confirmation")
        name = self.later([{key: value for key, value in row.items() if key != "score"} for row in rows], "no-score")
        self.assertIn("columns_missing", self.codes(self.ask(name)))
        self.later(rows, "corrected")
        run_id = self.confirm("corrected")["run_id"]
        self.assertEqual(self.conclude(run_id)["conclusion"], "validated")

    def test_a_training_result_is_concluded_in_three_ways_only(self):
        """study-path.md: "A training result and an exploratory one can be concluded as `inconclusive`, `unsupported` or `superseded`, never as `promising`"."""
        for conclusion in ("inconclusive", "unsupported", "superseded"):
            with self.subTest(conclusion):
                self.assertEqual(self.conclude(self.at.training, conclusion)["conclusion"], conclusion)
        for conclusion in ("promising", "validated"):
            with self.subTest(conclusion), self.assertRaises(ValueError):
                self.conclude(self.at.training, conclusion)

    def test_an_exploratory_holdout_is_concluded_in_three_ways_only(self):
        """study-path.md: the same sentence, for a holdout result against which a check blocks."""
        self.assertEqual(validation.grade(self.state, self.at.holdout)["grade"], "historical_holdout")
        self.disagree(self.at.holdout)
        self.assertEqual(validation.grade(self.state, self.at.holdout)["grade"], "exploratory")
        for conclusion in ("promising", "validated"):
            with self.subTest(conclusion), self.assertRaises(ValueError):
                self.conclude(self.at.holdout, conclusion)
        for conclusion in ("inconclusive", "unsupported", "superseded"):
            with self.subTest(conclusion):
                self.assertEqual(self.conclude(self.at.holdout, conclusion)["conclusion"], conclusion)


class LaterData(Kept):
    """Confirming with new data."""

    def setUp(self):
        super().setUp()
        if self._testMethodName not in ("test_later_data_confirms_after_a_holdout_without_a_clear_answer", "test_a_missed_holdout_keeps_later_data_unused_under_a_protocol_too"):
            self.begin("opened", self.opened)

    def spoiled(self, errors, **options):
        """Everything up to a holdout whose mean lies this many standard errors above 0."""
        base, rows, later = readiness_support.study_of("event")
        with patch.object(readiness_support, "study_of", return_value=(base, holdout_with(rows, errors), later)):
            self.opened(**options)
        self.later()

    def test_later_data_confirms_after_a_holdout_without_a_clear_answer(self):
        """study-path.md: "If it only gave no clear answer, later data can, and the holdout counts as one more attempt"."""
        self.spoiled(1.0)
        held = [value for row, value in zip(self.at.rows, net(self.at.rows)) if row["date"] > CUTOFFS["event"]]
        self.assertTrue(fmean(held) > 0 and len(held) >= 20)  # What the brief asks for.
        self.assertFalse(validation.grade(self.state, self.at.holdout)["answer"]["clear"])
        self.assertEqual(self.codes(self.ask()), [])
        run_id = self.confirm()["run_id"]
        found = validation.grade(self.state, run_id)
        self.assertEqual((found["grade"], found["answer"]["tries"]), ("confirmed", 2))
        self.assertEqual(self.conclude(run_id)["conclusion"], "validated")

    def test_a_missed_holdout_keeps_later_data_unused_under_a_protocol_too(self):
        """study-path.md: "If the holdout missed the criteria of the brief, later data alone cannot confirm the design"."""
        from test_attempts import lock
        base = readiness_support.study_of("event")[0]
        rule = lock("one", limits={"mean_excess_change": {"minimum": 0.0}}, trial_budget=1000, costs=base["round_trip_cost"], primary_measure=base["metric"], baseline=base["benchmark"],
                    minimum_sample=20, final_holdout={"dataset_id": "one", "after": CUTOFFS["event"]})
        self.spoiled(-3.0, request={"protocol": rule})
        self.assertLess(fmean(value for row, value in zip(self.at.rows, net(self.at.rows)) if row["date"] > CUTOFFS["event"]), 0)
        codes = self.codes(self.ask())
        used = engine.operate(self.state, "study", parent=self.at.order, dataset_id="later", partition="confirmation")
        grade = validation.grade(self.state, used["run_id"])["grade"] if used["status"] == "ok" else "refused"
        self.assertEqual((codes, grade), (["holdout_missed"], "refused"))

    def test_asking_often_uses_nothing_and_says_the_same(self):
        """study-path.md: "It lists everything that stands against using the data, and uses nothing. Ask as often as you like"."""
        self.later()
        before = dump(self.state)
        answers = [self.ask() for _ in range(3)]
        self.assertEqual(answers[1:], answers[:1] * 2)
        self.assertEqual(dump(self.state), before)
        self.assertEqual(self.confirm()["status"], "ok")

    def test_a_lifted_entry_lets_the_confirmation_go_on(self):
        """study-path.md: "`not_in_good_standing`: The design or the data is withdrawn. Use another, or have the entry lifted"."""
        self.later()
        for kind, subject in (("dataset", "later"), ("run", self.at.training), ("dataset", "one")):
            with self.subTest(kind=kind, subject=subject):
                item = standing.withdraw(self.state, kind, subject, **WHY)["item"]["item_id"]
                self.assertEqual(self.codes(self.ask()), ["not_in_good_standing"])
                standing.lift(self.state, item, reason="Checked.", by=OTHER)
                self.assertEqual(self.codes(self.ask()), [])
        self.assertEqual(self.conclude(self.confirm()["run_id"])["conclusion"], "validated")

    def test_a_withdrawn_holdout_result_is_shown_without_its_answer(self):
        """standing.md: "From then on, everything that rests on the item says so". Its reading of the numbers would be quoted."""
        shown = validation.shown(self.state, self.at.holdout)
        self.assertIn("answer", shown)
        item = standing.withdraw(self.state, "dataset", "one", **WHY)["item"]["item_id"]
        now = validation.shown(self.state, self.at.holdout)
        self.assertNotIn("answer", now)
        self.assertEqual((now["grade"], now["grade_when_in_good_standing"]), ("exploratory", shown["grade"]))
        self.assertTrue(now["statement"].startswith("This result counts as exploratory now."), now["statement"])
        standing.lift(self.state, item, reason="Checked.", by=OTHER)
        self.assertEqual(validation.shown(self.state, self.at.holdout), shown)

    def test_what_is_withdrawn_reaches_the_confirmation_that_rests_on_it(self):
        """standing.md: "From then on, everything that rests on the item says so"."""
        self.later()
        run_id = self.confirm()["run_id"]
        self.conclude(run_id)
        digest = self.finding(run_id)["evidence_sha256"]
        method = self.at.draft["output"]["brief"]["analysis_method"]["module"]
        for kind, subject in (("run", self.at.training), ("dataset", "one"), ("dataset", "later"), ("method", method)):
            with self.subTest(kind=kind, subject=subject):
                made = standing.withdraw(self.state, kind, subject, **WHY)
                self.assertIn(run_id, [entry["run_id"] for entry in made["affected"]["runs"]])
                found = self.finding(run_id)
                self.assertEqual((found["evidence_status"], self.concluded(run_id), found["evidence_sha256"]), ("withdrawn", "withdrawn", digest))  # "a result keeps its hash"
                standing.lift(self.state, made["item"]["item_id"], reason="Checked.", by=OTHER)
                self.assertEqual(self.concluded(run_id), "validated")

    def test_the_same_later_data_in_another_form_is_withdrawn_too(self):
        """standing.md: "A dataset is recognised under every ID that holds the same data"."""
        self.later()
        text = csv_bytes(self.at.later, quoting=csv.QUOTE_ALL)
        (self.root / "copy.csv").write_bytes(text)
        self.entries["copy"] = {**self.entries["later"], "path": "copy.csv", "sha256": sha256(text).hexdigest()}
        (self.root / "registry.json").write_text(json.dumps(self.entries), encoding="utf-8")
        self.assertEqual(self.codes(self.ask("copy")), [])
        standing.withdraw(self.state, "dataset", "later", **WHY)
        codes = self.codes(self.ask("copy"))
        used = engine.operate(self.state, "study", parent=self.at.order, dataset_id="copy", partition="confirmation")
        said = self.finding(used["run_id"])["evidence_status"] if used["status"] == "ok" else "refused"
        self.assertEqual((codes, said), (["not_in_good_standing"], "refused"))

    def test_later_data_has_a_grade_and_a_withdrawn_one_is_not_called_confirmed(self):
        """study-path.md: "`jarvis_get_run` gives the grade of every result on a holdout or on later data"; standing.md: a withdrawn result cannot be "counted as support"."""
        self.later()
        run_id = self.confirm()["run_id"]
        shown = self.op("show", run=run_id)
        self.assertEqual(shown["grade"]["grade"], "confirmed")
        self.assertIn(shown["grade"]["custody"]["statement"], shown["grade"]["statement"])
        standing.withdraw(self.state, "dataset", "later", **WHY)
        shown = self.op("show", run=run_id)
        self.assertEqual(shown["standing"]["state"], "withdrawn")
        self.assertNotIn("This result is confirmed", shown.get("grade", {}).get("statement", ""))  # The text that an assistant is asked to quote.

    def test_a_register_that_cannot_be_read_uses_no_later_data(self):
        """study-path.md: "`register_not_shared`, `register_unavailable`: Set `JARVIS_EXPOSURE_FILE` to one file outside every records folder"."""
        self.later()
        (self.root / "broken.sqlite3").write_bytes(b"no database" * 100)
        with patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(self.root / "broken.sqlite3")}):
            self.assertIn("register_unavailable", self.codes(self.ask()))
            self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="not started")
        self.assertEqual(self.codes(self.ask()), [])
        self.assertEqual(self.confirm()["status"], "ok")

    def test_a_disagreement_about_the_later_data_ends_what_it_confirmed(self):
        """study-path.md: "`exploratory`: A check blocks", good for "An idea to look at again. It supports no conclusion"."""
        self.later()
        run_id = self.confirm()["run_id"]
        self.conclude(run_id)
        self.disagree(run_id)
        self.assertEqual(validation.grade(self.state, run_id)["grade"], "exploratory")
        self.assertNotEqual(self.concluded(run_id), "validated")

    def test_later_data_that_shares_rows_with_a_withdrawn_file_says_so(self):
        """standing.md: "A dataset that shares only some rows may be used. `preflight`, the study result and every later reading of it say that it shares rows with a withdrawn one"."""
        self.later()
        self.later([*self.at.rows[:5], *self.at.later[-40:]], "partly")
        self.op("split-dataset", dataset_id="partly", training_through=CUTOFFS["event"], date_column="date")
        standing.withdraw(self.state, "dataset", "partly", **WHY)
        self.assertEqual(self.codes(self.ask()), [])
        made = self.confirm()
        for name, answer in (("the study result", made), ("show", self.op("show", run=made["run_id"])), ("recall", self.finding(made["run_id"]))):
            with self.subTest(name):
                self.assertIn("shares rows with partly", json.dumps(answer))

    def test_an_older_journal_uses_no_later_data(self):
        """standing.md: "When an older journal is put back, nothing in it counts as support until each missing entry is recorded again"."""
        self.later()
        older = self.root / "older.sqlite3"
        shutil.copy2(self.state / "journal.sqlite3", older)
        self.register("other", self.at.later[:30], asset_class="equities")
        item = standing.withdraw(self.state, "dataset", "other", **WHY)["item"]["item_id"]
        shutil.copy2(older, self.state / "journal.sqlite3")
        self.assertIn("not_in_good_standing", self.codes(self.ask()))
        self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="not started|not used")
        standing.withdraw(self.state, "dataset", "other", replaces=item, **WHY)
        self.assertEqual(self.codes(self.ask()), [])

    def test_leaving_out_what_began_before_the_approval_is_enough(self):
        """study-path.md: "`dates_before_approval` [...]: Leave out what began before the approval, and wait for more"."""
        rows = self.at.later
        early = {**rows[0], "available_at": "2016-05-01", "decision_date": "2016-06-01"}
        self.assertEqual(self.codes(self.ask(self.later([early, *rows[1:]], "with-early"))), ["dates_before_approval"])
        self.later(rows[1:], "without")
        self.assertEqual(self.codes(self.ask("without")), [])
        self.assertEqual(self.conclude(self.confirm("without")["run_id"])["conclusion"], "validated")


class Limits(MonitorCase):
    """What the person sets in the limits file."""

    def test_a_share_above_1_is_a_mistake_and_never_within_limits(self):
        """standing.md: "A limit is the largest allowed share, from 0 to 1. For `run_time` it is seconds", and "a file with a mistake [...] read `unknown`"."""
        self.trained()
        self.desk.refused("study", parent=self.desk.order("second"), dataset_id="none", partition="training")
        for limit, state in ((0, "breach"), (1, "within limits"), (5, "unknown"), ("1.01", "unknown")):  # Somebody who means 5 percent writes 5.
            with self.subTest(limit=limit):
                limits_file(self.limits, limit=1, run_time={"limit": 1000}, failed_calls={"limit": limit})
                lines = monitoring.report(self.state)["metrics"]
                self.assertEqual(lines["failed_calls"]["state"], state)
                if state != "unknown":
                    self.assertEqual(lines["run_time"]["state"], "within limits")  # Seconds may be more than 1.

    def test_a_share_that_equals_its_limit_is_allowed(self):
        """standing.md: "A limit is the largest allowed share"."""
        order, _ = self.trained()
        self.desk.refused("study", parent=order, dataset_id="none", partition="training")
        limits_file(self.limits, limit=1)
        line = monitoring.report(self.state)["metrics"]["refused_and_aborted_studies"]
        share = int(line["numerator"]) / line["denominator"]
        self.assertEqual(share, 0.5)
        for limit, state in (("0.5", "within limits"), ("0.499", "breach")):
            limits_file(self.limits, limit=1, refused_and_aborted_studies={"limit": limit})
            self.assertEqual(monitoring.report(self.state)["metrics"]["refused_and_aborted_studies"]["state"], state, limit)

    def test_the_example_of_the_guide_suspends_the_method_after_one_disagreement(self):
        """standing.md: the example file, "`record-alerts` writes one alert for each breach [...] It suspends what `suspend` names", and an incident "lists the roles from `tell`"."""
        text = re.search(r"```json\n(\{\s*\"schema\": \"jarvis-limits/1\".*?)```", (ROOT / "docs/standing.md").read_text(encoding="utf-8"), re.S)[1]
        self.limits.write_text(text, encoding="utf-8")
        os.environ["JARVIS_LIMITS_FILE"] = str(self.limits)
        order, done = self.trained()
        self.assertEqual(monitoring.report(self.state)["metrics"]["blind_disagreements"]["state"], "not set")  # "a count of nothing"
        import blind_reference
        for shift in (0, 1):
            answer = blind_reference.answer(blind.packet(self.state, done["run_id"]))
            answer["totals"]["value"] = str(float(answer["totals"]["value"]) + shift) if shift else answer["totals"]["value"]
            blind.compare(self.state, answer)
            code, out, wrong = terminal(self.state, "record-alerts")
            self.assertEqual((code, len(json.loads(out)["recorded"])), (0, shift), out + wrong)
        self.assertEqual([(item["kind"], item["subject"]) for item in standing.listed(self.state)["items"]], [("method", "paired_event_change")])
        self.assertIn("not started", self.desk.refused("study", parent=order, dataset_id="one", partition="training"))
        self.assertEqual(standing.open_incident(self.state, "dataset", "one", **WHY)["people_to_tell"], json.loads(text)["tell"])

    def test_an_older_journal_does_not_lose_what_monitoring_suspended(self):
        """standing.md: "Each entry leaves a digest in the exposure register. When an older journal is put back, nothing in it counts as support"."""
        _, done = self.trained()
        self.desk.refused("study", parent=self.desk.order("second"), dataset_id="none", partition="training")
        older = self.root / "older.sqlite3"
        shutil.copy2(self.state / "journal.sqlite3", older)
        limits_file(self.limits, failed_calls={"limit": 0, "suspend": {"kind": "dataset", "subject": "one"}})
        self.assertEqual(monitoring.record_alerts(self.state)["failed"], [])
        item, = standing.listed(self.state)["items"]
        shutil.copy2(older, self.state / "journal.sqlite3")
        self.assertNotEqual(outcomes.findings(self.state, run_id=done["run_id"])[0]["evidence_status"], "verified")
        self.assertEqual(standing.listed(self.state)["missing_entries"], [item["item_id"]])

    def test_the_monitor_counts_its_window_and_ends_with_1(self):
        """standing.md: "`monitor [--days N]`", and "`monitor` exits with 1 unless everything is within limits"."""
        self.trained()
        self.desk.refused("study", parent=self.desk.order("second"), dataset_id="none", partition="training")
        limits_file(self.limits)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("UPDATE runs SET created='2025-06-01T12:00:00+00:00' WHERE status='failed'")
        counted = {}
        for days in (5, 3650):
            code, out, _ = terminal(self.state, "monitor", "--days", days)
            self.assertEqual(code, 1)  # Without a policy nobody records denied calls, so monitoring is never complete.
            counted[days] = json.loads(out)["metrics"]["failed_calls"]["numerator"]
        self.assertEqual(counted, {5: "0", 3650: "1"})

    def test_preflight_says_which_build_runs_when_none_is_approved(self):
        """standing.md: "`preflight` prints the digest of the running one"."""
        order, _ = self.trained()
        code, out, _ = terminal(self.state, "preflight", order, "--dataset-id", "one")
        self.assertEqual((code, json.loads(out)["running_build"]), (0, monitoring.build_digest(state=self.state)))
        code, out, _ = terminal(self.state, "preflight", order, "--dataset-id", "one", "--partition", "holdout")
        self.assertEqual((code, json.loads(out)["may_start"]), (1, False))


class Entries(StandingCase):
    """What was withdrawn, by whom, and what happens to the entries."""

    def studied(self, *names):
        order, runs = self.desk.order(typed="2025-01-31"), {}
        for name, word in zip(names, ("AAA", "BBB", "CCC")):
            if name != "one":
                self.register_named(name, word)
            self.desk.split(name)
            runs[name] = self.desk.study(order if name == "one" else self.desk.order("about " + name, typed="2025-01-31"), name)["run_id"]
        return runs

    def status(self, run_id):
        return self.finding(run_id)["evidence_status"]

    def test_the_options_of_a_withdrawal_are_shown_and_hold(self):
        """standing.md: "withdraw dataset DATASET_ID --by NAME --reason WHY [--suspend] [--caused-by NAME] [--lifted-when WHAT]"; "a person who neither recorded nor caused the item"."""
        runs = self.studied("one", "two")
        code, out, wrong = terminal(self.state, "withdraw", "dataset", "one", "--by", "Ana Petrova", "--reason", "Wrong file.", "--suspend", "--caused-by", "Tom Quist", "--lifted-when", "The supplier sends a new file.")
        self.assertEqual(code, 0, wrong)
        item = json.loads(terminal(self.state, "standing")[1])["items"][0]
        self.assertEqual((item["by"], item["lifted_when"]), ("Ana Petrova", "The supplier sends a new file."))
        self.assertEqual((self.status(runs["one"]), self.status(runs["two"])), ("suspended", "verified"))
        for name, wanted in (("Ana Petrova", 1), ("Tom Quist", 1), (OTHER, 0)):
            self.assertEqual(terminal(self.state, "lift-standing", item["item_id"], "--by", name, "--reason", "Checked.")[0], wanted, name)
        self.assertEqual(self.status(runs["one"]), "verified")

    def test_the_same_data_in_another_form_is_withdrawn_although_nobody_split_it_yet(self):
        """standing.md: "A dataset is recognised under every ID that holds the same data"."""
        self.real("copy", known("AAA"), content=csv_bytes(known("AAA"), quoting=csv.QUOTE_ALL))
        order = self.desk.order(typed="2025-01-31")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        self.desk.split("copy")
        self.assertIn("not in good standing", self.desk.refused("study", parent=order, dataset_id="copy", partition="training"))

    def test_every_missing_entry_has_to_be_recorded_again(self):
        """standing.md: "nothing in it counts as support until each missing entry is recorded again with `withdraw ... --replaces ITEM_ID`"."""
        runs = self.studied("one", "two", "three")
        older = self.root / "older.sqlite3"
        shutil.copy2(self.state / "journal.sqlite3", older)
        items = {name: standing.withdraw(self.state, "dataset", name, **WHY)["item"]["item_id"] for name in ("one", "two")}
        shutil.copy2(older, self.state / "journal.sqlite3")
        self.assertNotIn("verified", [self.status(name) for name in runs.values()])
        for name, left in (("one", True), ("two", False)):
            code, _, wrong = terminal(self.state, "withdraw", "dataset", name, "--by", "Ana Petrova", "--reason", "Wrong file.", "--replaces", items[name])
            self.assertEqual(code, 0, wrong)
            self.assertEqual(self.status(runs["three"]) == "verified", not left, name)
        self.assertEqual([self.status(name) for name in runs.values()], ["withdrawn", "withdrawn", "verified"])

    def test_an_entry_without_a_readable_id_is_named_and_can_be_recorded_again(self):
        """standing.md: "`run.py standing` names the entry. [...] record the withdrawal again with `--replaces` and that name, for example `entry-3`"."""
        runs = self.studied("one", "two")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("DROP TRIGGER standing_log_no_update")
            db.execute("UPDATE standing_log SET id=?, record='{' WHERE seq=1", (b"\xff\xfe",))
        self.assertNotIn("verified", [self.status(name) for name in runs.values()])
        code, out, _ = terminal(self.state, "standing")
        named = json.loads(out)["missing_entries"]
        self.assertIn("entry-1", named)
        for name in named:
            self.assertEqual(terminal(self.state, "withdraw", "dataset", "one", "--by", "Ana Petrova", "--reason", "Wrong file.", "--replaces", name)[0], 0)
        self.assertEqual([self.status(name) for name in runs.values()], ["withdrawn", "verified"])

    def test_an_incident_says_where_and_when_a_record_left_and_the_suspension_outlives_it(self):
        """standing.md: "lists everything it reaches with the place and time of each export", and "The suspension stays until somebody lifts it"."""
        runs = self.studied("one")
        target = self.root / "sent.json"
        self.assertEqual(terminal(self.state, "row-trace", runs["one"], "--output", target)[0], 0)
        packet = blind.packet(self.state, runs["one"])
        opened = json.loads(terminal(self.state, "incident", "open", "dataset", "one", "--by", "Ana Petrova", "--reason", "Wrong file.")[1])
        exports = {entry["what"]: entry for entry in opened["affected"]["exports"]}
        self.assertEqual(set(exports), {"row-trace", "blind-packet"})
        self.assertEqual((exports["row-trace"]["destination"], exports["blind-packet"]["export_id"]), (str(target.resolve()), packet["packet_id"]))
        self.assertTrue(all(re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", entry["at"]) for entry in exports.values()))
        affected = [word for name in opened["without_outcome"] for word in ("--affected", name)]
        name = opened["incident_id"]
        self.assertEqual(terminal(self.state, "incident", "close", name, "--by", "Ana Petrova", "--reason", "Done.")[0], 1)
        self.assertEqual(terminal(self.state, "incident", "step", name, "--by", "Ana Petrova", "--reason", "Recounted.", *affected, "--outcome", "Not used again.")[0], 0)
        self.assertEqual(terminal(self.state, "incident", "close", name, "--by", "Ana Petrova", "--reason", "Done.")[0], 0)
        self.assertEqual(json.loads(terminal(self.state, "incident", "show", name)[1])["state"], "closed")
        self.assertEqual(self.status(runs["one"]), "suspended")
        self.assertEqual(terminal(self.state, "lift-standing", opened["item"]["item_id"], "--by", OTHER, "--reason", "Checked.")[0], 0)
        self.assertEqual(self.status(runs["one"]), "verified")


if __name__ == "__main__":
    unittest.main()

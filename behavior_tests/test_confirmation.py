"""Later data confirms a frozen design once, and an approval follows its design when only the installed code changed."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from evidence_support import PERSON, agree, before_09, decided
from holdout_fixtures import dump
from kit import approval, attempts, blind, checks, datasets, engine, interpretations, monitoring, outcomes, readiness, standing, validation, views
from kit.store import Journal
import readiness_support
from readiness_support import APPROVED, CUTOFFS, LOG, study_of
from spec_support import ROOT
from test_readiness import Gate


class Later(Gate):
    def setUp(self):
        super().setUp()
        self.opened()

    def test_a_warning_that_rests_on_a_held_book_says_so(self):
        """If the chance is large enough only for a book that is held between periods, the answer about later data names both readings."""
        low, high = {"verdict": "unlikely", "chance_outside": 0.4, "observations": 50, "tries": 2, "statement": "Unlikely."}, {"verdict": "uncertain", "chance_outside": 0.6}
        other = {}, {}, {"gaps": 3, "periods": 9, "mean": 0.1, "cost": 0.4, "mean_if_held": 0.3, "cost_if_held": 0.2}
        for reading, powers, severity in ((other, [low, high], "warning"), (other, [low, low], "blocker"), (None, [low], "blocker")):
            with self.subTest(severity=severity, reading=reading is not None), patch.object(readiness, "_power", side_effect=powers), patch.object(readiness, "_other_reading", return_value=reading), \
                    patch.object(readiness, "_independent", return_value=50), patch.object(readiness.attempts, "known", return_value={"tries": 1}):
                item, = readiness._enough(self.state, None, {"id": "a", "output": {}}, {}, {"attempts_elsewhere": {"count": 0}}, {}, {"observations": 50})
                self.assertEqual((item["code"], item["severity"], "If it was held on there" in item["statement"]), ("too_little_data", severity, severity == "warning"))

    def not_used(self, *codes, name="later", rows=None):
        """The question names exactly these reasons, the study is refused with all of them, and nothing is used up."""
        if rows is not None:
            self.later(rows, name)
        found = readiness.confirmation(self.state, self.at.order, name)
        self.assertEqual((found["ready"], sorted(item["code"] for item in found["blockers"])), (False, sorted(codes)), json.dumps(found["blockers"], indent=1))
        before = dump(self.state)
        result = engine.operate(self.state, "study", parent=self.at.order, dataset_id=name, partition="confirmation")
        self.assertEqual(result["status"], "failed")
        if codes not in (("dataset_unknown",), ("dataset_unavailable",)):  # Every study is refused for these before that.
            self.assertIn("This data was not used.", result["output"]["error"])
            for item in found["blockers"]:
                self.assertIn(item["statement"], result["output"]["error"])
        after = dump(self.state)
        for table in ("dataset_splits", "dataset_partitions", "dataset_freezes"):
            self.assertEqual(after[f"journal.sqlite3:{table}"], before[f"journal.sqlite3:{table}"])
        self.assertEqual(after["exposure.sqlite3:looks"], before["exposure.sqlite3:looks"])
        text = json.dumps(found) + json.dumps(result)
        for row in rows or self.at.later:
            self.assertNotIn(row["return_after"], [word.strip('",: ') for word in text.split()])
        return found

    def test_it_can_be_used_once(self):
        self.later()
        first = self.confirm()
        self.assertEqual(self.conclude(first["run_id"])["grade"]["grade"], "confirmed")
        self.later([{**row, "date": row["date"]} for row in self.at.later[80:]], "second")
        found = self.not_used("confirmation_used", "holdout_used", name="second")
        self.assertIn("A second one would be a choice between two results", found["blockers"][0]["statement"])
        self.not_used("confirmation_used", "holdout_used")
        self.assertEqual(interpretations.recall(self.state, run_id=first["run_id"])["findings"][0]["conclusion"], "validated")

    def test_two_at_once_use_one_dataset(self):
        """Each is allowed when it asks. Only one of them gets rows."""
        half = len(self.at.later) // 2
        self.later(self.at.later[:half], "early"), self.later(self.at.later[half:], "late")
        self.assertEqual([readiness.confirmation(self.state, self.at.order, name)["ready"] for name in ("early", "late")], [True, True])
        code = ("import sys, json, time; from pathlib import Path; from kit import engine; Path(sys.argv[1]).touch()\n"
                "while not Path(sys.argv[2]).exists(): time.sleep(0.001)\n"
                "print(json.dumps(engine.operate(sys.argv[3], 'study', parent=sys.argv[4], dataset_id=sys.argv[5], partition='confirmation', **json.loads(sys.argv[6]))))")
        marks, go = [self.root / f"mark-{number}" for number in range(2)], self.root / "go"
        started = [subprocess.Popen([sys.executable, "-B", "-c", code, str(mark), str(go), str(self.state), self.at.order, name, json.dumps(decided(readiness.confirmation(self.state, self.at.order, name)))], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for mark, name in zip(marks, ("early", "late"))]
        while not all(mark.exists() for mark in marks) and all(process.poll() is None for process in started):
            pass
        go.touch()
        answers = [process.communicate(timeout=90) for process in started]
        results = [json.loads(out) for out, _ in answers]
        self.assertEqual(sorted(result["status"] for result in results), ["failed", "ok"], [result["output"] for result in results if result["status"] == "failed"])
        self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opened' AND json_extract(details, '$.partition')='confirmation'"), [(1,)])

    def test_the_claim_itself_lets_one_study_through(self):
        """Two processes seldom meet after the question and before the rows, so the second one is put there."""
        half, inner = len(self.at.later) // 2, []
        self.later(self.at.later[:half], "early"), self.later(self.at.later[half:], "late")
        asked = readiness.require_confirmation

        def overtaken(*args, **given):
            found = asked(*args, **given)
            if not inner:
                inner.append(None)
                inner[0] = self.confirm("late")
            return found
        with patch.object(readiness, "require_confirmation", overtaken):
            message = self.confirm("early", fails="had its one confirmation already")["output"]["error"]
        self.assertEqual(inner[0]["status"], "ok")
        self.assertIn("This data was not used.", message)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_splits WHERE dataset_id='early'"), [(0,)])

    def test_a_study_that_is_still_running_holds_the_claim(self):
        self.later()
        with patch.object(datasets, "compare", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.confirm()
        self.confirm(fails="right now")  # This process is still there.
        with patch.object(attempts, "_started", return_value=None):  # And now it is gone, before a row was given out.
            run_id = self.confirm()["run_id"]
        self.assertEqual(self.conclude(run_id)["conclusion"], "validated")  # The crash used nothing up, so it takes nothing away either.

    def stopped(self, where="compare"):
        """A confirmation study whose computer went away. Nobody here can ask about its process."""
        self.later()
        place = datasets if where == "compare" else engine.study
        whole = getattr(place, where)

        def stop(*given, **named):
            if where == "analyze" and not named.get("report_overlap"):
                return whole(*given, **named)  # The rehearsal before anything is used. It has no real outcome.
            raise KeyboardInterrupt
        with patch.object(attempts.platform, "node", return_value="another computer"), patch.object(place, where, side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.confirm()
        return self.journal("SELECT id FROM runs WHERE status='running'")[0][0]

    def release(self, run_id, code=0, by="Ana", note="The computer was reinstalled. No result was printed."):
        done = subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), "release-confirmation", run_id, "--by", by, "--note", note],
                              capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, code, done.stderr)
        return json.loads(done.stdout) if not code else json.loads(done.stderr.strip().rsplit("\n", 1)[1])["code"]

    def test_a_person_can_release_the_claim_of_a_study_that_stopped_elsewhere(self):
        run_id = self.stopped()
        found = self.not_used("confirmation_running")
        self.assertIn(f"run.py release-confirmation {run_id}", found["blockers"][0]["statement"])
        self.assertEqual(self.release(run_id, 1, by=" "), "person_missing")
        done = self.release(run_id)
        self.assertEqual((done["released"], done["by"], done["note"]), (run_id, "Ana", "The computer was reinstalled. No result was printed."))
        recorded, = self.journal("SELECT details FROM events WHERE kind='confirmation_released' AND run_id=?", (run_id,))
        self.assertEqual((json.loads(recorded[0])["by"], json.loads(recorded[0])["order_id"]), ("Ana", self.at.order))
        self.assertEqual(self.release(run_id, 1), "confirmation_not_claimed")  # Once is enough.
        family = attempts.assess(self.state, run_id=self.at.training)
        stopped = next(item for item in family["attempts"] if item["attempt_id"] == run_id)
        self.assertEqual((stopped["ending"], stopped["result_seen"]), ("aborted", False))
        self.assertEqual(self.conclude(self.confirm()["run_id"])["conclusion"], "validated")

    def test_rows_that_were_given_out_stay_used(self):
        """The word of a person does not outweigh the record: the rows went to the calculation, so they are gone, whoever saw what."""
        run_id = self.stopped("analyze")
        self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opened' AND run_id=?", (run_id,)), [(1,)])
        before = dump(self.state)
        self.assertEqual(self.release(run_id, 1), "confirmation_used")
        self.assertEqual(dump(self.state), before)
        self.not_used("confirmation_used", "holdout_used")

    def test_a_look_in_the_register_is_enough_to_keep_it_used(self):
        self.later()
        real = datasets.compare

        def stop(*args, **kwargs):
            real(*args, **kwargs)
            raise KeyboardInterrupt  # After the look was recorded and before the journal said so.
        with patch.object(attempts.platform, "node", return_value="another computer"), patch.object(datasets, "compare", stop), self.assertRaises(KeyboardInterrupt):
            self.confirm()
        self.assertEqual(self.release(self.journal("SELECT id FROM runs WHERE status='running'")[0][0], 1), "confirmation_used")

    def test_only_a_claim_that_stands_can_be_released(self):
        self.assertEqual(self.release(self.at.training, 1), "confirmation_not_claimed")
        self.later()
        with patch.object(datasets, "compare", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.confirm()
        self.assertEqual(self.release(self.journal("SELECT id FROM runs WHERE status='running'")[0][0], 1), "confirmation_running")  # This process is here to be asked.

    def test_a_released_study_that_comes_back_gives_no_result(self):
        self.later()
        real, looks = datasets.record_confirmation, []

        def slow(db, catalog, identifier, rule, order_id, run_id, decide):
            record = real(db, catalog, identifier, rule, order_id, run_id, decide)
            with patch.object(attempts, "alive", return_value=False):
                datasets.release_confirmation(self.state, run_id, "Ana", "It did not answer.")
            looks.append(len(dump(self.state)["exposure.sqlite3:looks"]))
            return record
        with patch.object(datasets, "record_confirmation", slow):
            back = self.confirm(fails="It gives no result")
        self.assertEqual(back["output"]["code"], "confirmation_not_claimed")
        self.assertEqual([len(dump(self.state)["exposure.sqlite3:looks"])], looks)
        line = monitoring.report(self.state, days=1)["metrics"]["refused_and_aborted_studies"]
        self.assertEqual((line["numerator"], line["denominator"]), ("1", self.journal("SELECT COUNT(*) FROM runs WHERE action='study'")[0][0]))  # One study, and not one for each ending.
        self.assertEqual(self.confirm()["status"], "ok")

    def test_dates_that_are_not_after_the_approval(self):
        rows, limit = self.at.later, APPROVED["event"][:10]

        def dated(day):
            return [{**rows[0], "available_at": "2016-05-01", "decision_date": day}, *rows[1:]]
        for name, day in (("before", "2016-06-01"), ("same-day", limit), ("same-morning", f"{limit}T08:00:00Z")):
            with self.subTest(name):
                found = self.not_used("dates_before_approval", name=name, rows=dated(day))
                self.assertIn(limit, found["blockers"][0]["statement"])
        # A time that shows it is later on the same day is enough. The news itself may be older than the approval: a forecast can use what is known.
        self.later(dated(f"{limit}T18:00:00Z"), "evening")
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "evening")["ready"])

    def test_dates_that_are_not_over_or_cannot_be_read(self):
        rows = self.at.later
        self.not_used("dates_not_over", name="future", rows=[*rows[:-1], {**rows[-1], "date": "2999-01-01", "exit_date": "2999-01-01"}])
        for name, value in {"compact": "20190105", "week": "2019-W01-6", "words": "soon", "empty": "", "a time in the split column": "2019-10-09T10:00:00Z"}.items():
            with self.subTest(name):
                self.not_used("dates_unreadable", name=name.replace(" ", "-"), rows=[*rows[:-1], {**rows[-1], "date": value}])

    def test_a_time_that_is_still_to_come_although_its_day_is_over(self):
        rows = self.at.later
        with patch.object(readiness, "now", return_value="2019-10-10T05:00:00+00:00"):
            self.not_used("dates_not_over", name="west", rows=[*rows[:-1], {**rows[-1], "exit_date": "2019-10-09T23:30:00-10:00"}])
            self.later([*rows[:-1], {**rows[-1], "exit_date": "2019-10-09T23:30:00+00:00"}], "over")
            self.assertTrue(readiness.confirmation(self.state, self.at.order, "over")["ready"])

    def test_a_number_that_is_missing(self):
        rows = self.at.later
        found = self.not_used("values_missing", rows=[*rows[:-1], {**rows[-1], "return_after": "n/a"}])
        self.assertEqual(found["blockers"][0]["evidence"], {"columns": {"return_after": 1}})

    def test_made_up_data(self):
        self.later()
        self.register("later", self.at.later, asset_class="equities", evidence="synthetic")
        self.not_used("dataset_synthetic")

    def test_a_design_against_which_something_was_found_since(self):
        self.later()
        self.disagree()
        self.object(("o1", "The prices are wrong.", None))
        self.not_used("independent_calculation_disagrees", "objection_open")

    def test_a_design_or_data_that_was_withdrawn(self):
        self.later()
        standing.withdraw(self.state, "dataset", "one", reason="The prices are wrong.", by="TEST")
        self.not_used("not_in_good_standing")
        self.setUp()
        self.later()
        standing.withdraw(self.state, "dataset", "later", reason="The prices are wrong.", by="TEST")
        self.assertEqual([item["code"] for item in readiness.confirmation(self.state, self.at.order, "later")["blockers"]], ["not_in_good_standing"])
        self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="This study was not started")

    def test_data_with_the_table_of_withdrawn_data_and_data_with_another_one(self):
        """Nobody has split either of them, so only the table shows whether they are the same."""
        self.later()
        self.later([{**row, "comment": f"line {number}"} for number, row in enumerate(self.at.later)], "with-a-column")
        self.later([{**row, "return_after": str(float(row["return_after"]) + 0.001)} for row in self.at.later], "other-numbers")
        standing.withdraw(self.state, "dataset", "later", reason="The prices are wrong.", by="TEST")
        found = {name: [item["code"] for item in readiness.confirmation(self.state, self.at.order, name)["blockers"]] for name in ("with-a-column", "other-numbers")}
        self.assertEqual(found, {"with-a-column": ["not_in_good_standing"], "other-numbers": []})

    def test_data_that_was_withdrawn_without_a_readable_file(self):
        """The table of its split is still on record, so the same data in another form is known."""
        self.later()
        self.later([{**row, "comment": f"line {number}"} for number, row in enumerate(self.at.later)], "with-a-column")
        self.op("split-dataset", dataset_id="later", training_through="2018-06-30", date_column="date")
        path = self.root / "later.csv"
        kept = path.read_bytes()
        path.unlink()
        standing.withdraw(self.state, "dataset", "later", reason="The prices are wrong.", by="TEST")
        path.write_bytes(kept)
        self.assertIn("not_in_good_standing", [item["code"] for item in readiness.confirmation(self.state, self.at.order, "with-a-column")["blockers"]])

    def test_a_training_result_that_is_not_the_frozen_one(self):
        self.later()
        self.journal("UPDATE runs SET output=json_set(output, '$.n', 5) WHERE id=?", (self.at.training,))
        self.not_used("training_changed")

    def test_a_holdout_that_missed_its_criteria(self):
        """The data would be used up for a result that cannot count."""
        self.setUp_with(lambda row: {**row, "return_after": str(float(row["return_after"]) - 3)} if row["date"] > CUTOFFS["event"] else row)
        self.later()
        self.not_used("holdout_missed")

    def test_a_holdout_whose_result_was_changed(self):
        """It says 9.9 now. What it said before is not known, so later data cannot confirm the design."""
        self.later()
        self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (self.at.holdout,))
        found = self.not_used("history_incomplete")
        self.assertIn("cannot be verified", found["blockers"][0]["statement"])
        self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '-9.9') WHERE id=?", (self.at.holdout,))
        self.not_used("history_incomplete")  # A bad number that was written later is no miss either.
        db = Journal.reader(self.state)
        source = outcomes._sources(db, db.get(self.at.holdout))[1]
        db.db.close()
        self.journal("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (source, self.at.holdout))
        self.not_used("history_incomplete")  # Its receipt was changed with it. The index entry still holds the other result.

    def setUp_with(self, change):
        super().setUp()
        base, rows, later = readiness_support.study_of("event")
        with patch.object(readiness_support, "study_of", return_value=(base, [change(row) for row in rows], later)):
            self.opened()

    def test_attempts_outside_jarvis_that_no_protocol_judges(self):
        super().setUp()
        self.opened(plan={"attempts_elsewhere": {"count": 2, "note": "Two in a spreadsheet."}})
        self.later()
        self.not_used("not_countable")

    def test_times_that_run_backwards(self):
        rows = self.at.later
        for name, changes in {"backwards": {"entry_date": rows[5]["exit_date"], "exit_date": rows[5]["entry_date"]}, "known-later": {"available_at": rows[5]["exit_date"]}}.items():
            with self.subTest(name):
                self.not_used("future_data", name=name, rows=[*rows[:5], {**rows[5], **changes}, *rows[6:]])

    def test_columns_that_are_missing(self):
        found = self.not_used("columns_missing", name="bare", rows=[{name: value for name, value in row.items() if name != "sector_change"} for row in self.at.later])
        self.assertIn("sector_change", found["blockers"][0]["statement"])

    def test_too_few_observations(self):
        self.not_used("too_little_data", name="few", rows=self.at.later[:22])
        self.not_used("sample_below_criteria", "too_little_data", name="fewer", rows=self.at.later[:12])

    def test_data_that_is_not_there_or_not_new(self):
        self.not_used("dataset_unknown", name="nothing")
        self.not_used("dataset_used", name="one")
        self.later()
        (self.root / "later.csv").write_bytes(b"changed")
        self.not_used("dataset_unavailable")
        self.later()
        self.op("split-dataset", dataset_id="later", training_through="2018-06-30", date_column="date")
        self.not_used("dataset_used")
        old = [row for row in self.at.rows if row["date"] > CUTOFFS["event"]]
        moved = [{**row, "date": new["date"], "decision_date": new["decision_date"], "entry_date": new["entry_date"], "exit_date": new["exit_date"], "available_at": new["available_at"]} for row, new in zip(old, self.at.later)]
        self.assertEqual(readiness.confirmation(self.state, self.at.order, self.later(moved, "moved"))["ready"], False)

    def test_events_that_another_folder_used(self):
        self.shared_confirmation(disjoint=True)

    def test_separately_opened_copies_of_the_original_holdout_cannot_confirm_either_design(self):
        self.shared_confirmation(disjoint=False)

    def shared_confirmation(self, *, disjoint):
        self.later()
        mine, original = self.state, self.at
        self.state = self.root / "another"
        # Isolate reuse of the later observations from a conflict on the
        # original holdout. Both designs will request the exact same later rows.
        if disjoint:
            generate = readiness_support.checks_support.events
            with patch.object(readiness_support.checks_support, "events", lambda _, **kw: generate(17, **kw)):
                _, data, _ = study_of("event")
            data = [dict(r, instrument="other-" + r["instrument"], event_id="other-" + r["event_id"]) for r in data]
        # Simulate the historical client in this scenario. A current journal refuses
        # an implicit change of register even before checking for the overlap.
        with (patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(self.root / "their-own.sqlite3")}),
              patch("kit.history.bind"), patch("kit.outcomes.witness")):
            if disjoint:
                self.opened(rows=data, name="other")
            else:
                self.opened()
        self.later()
        # A folder from a different shared register must first declare its own looks.
        from kit import exposure, history
        imported = exposure.add_earlier(self.state)
        self.assertTrue(imported["complete"])
        self.assertFalse(imported["shared_history_complete"])
        # A missing shared register leaves freshness unresolved even when
        # every study from this folder was readable.
        gaps = () if disjoint else ("history_incomplete",)
        interim = self.not_used(*gaps, "history_incomplete", "holdout_used")
        self.assertTrue(any(b["evidence"].get("study") == self.at.holdout for b in interim["blockers"]))
        with patch.object(attempts, "known", return_value={"counted": True}):
            interim = readiness.confirmation(self.state, self.at.order, "later")
            self.assertFalse(interim["ready"])
            self.assertIn("original shared register", str(interim["blockers"]))
        active, witness = self.root / "shared.sqlite3", self.root / "authority.db"
        self.assertTrue(history.create(active, witness)["incomplete_shared_history"])
        restored = history.merge(active, witness, self.root / "their-own.sqlite3")
        self.assertFalse(restored["incomplete_shared_history"])
        for state in (mine, self.state):
            history.join(active, witness, state)
        os.environ[history.ENV] = str(witness)
        if not disjoint:
            for self.state, self.at in ((self.state, self.at), (mine, original)):
                blocked = self.not_used("history_incomplete", "history_incomplete")
                reasons = [b["evidence"] for b in blocked["blockers"]]
                self.assertEqual([b["study"] for b in reasons if "study" in b], [self.at.holdout])
                self.assertTrue(any(b.get("gaps") for b in reasons))
            return
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "later")["ready"])
        self.confirm()
        self.state, self.at = mine, original
        blocked = readiness.confirmation(self.state, self.at.order, "later")
        self.assertIn("repeat look", str(blocked["blockers"]))
        self.not_used("holdout_used")

    def test_without_a_shared_register(self):
        self.later()
        with patch.dict(os.environ):
            del os.environ["JARVIS_EXPOSURE_FILE"]
            found = readiness.confirmation(self.state, self.at.order, "later")
            self.assertIn("register_not_shared", [item["code"] for item in found["blockers"]])
            self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="No shared register of looks is set")
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "later")["ready"])

    def test_a_confirmation_dataset_is_never_trained_on(self):
        self.later()
        self.confirm()
        self.op("study", parent=self.at.order, dataset_id="later", fails="recorded as the data of a confirmation")
        with self.assertRaisesRegex(ValueError, "recorded as the data of a confirmation"):
            self.op("split-dataset", dataset_id="later", training_through="2018-06-30", date_column="date")

    def test_a_study_that_failed_before_its_rows_were_opened_used_nothing(self):
        self.later()
        with patch.object(datasets, "compare", side_effect=ValueError("planted")):
            self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="planted")
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "later")["ready"])
        self.assertEqual(self.confirm()["status"], "ok")

    def test_what_only_the_rows_or_the_request_show(self):
        self.later()
        self.op("study", parent=self.at.order, dataset_id="later", ledger_dataset_id="later", marks_dataset_id="later", partition="confirmation", fails="one dataset with observations")
        known = {"checked_against": "shared register", "holdout_freshness": "repeated", "note": "Seen."}
        with patch.object(datasets, "compare", return_value=known):  # Another folder used the events after the question was asked.
            self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="not shown to be new, so it cannot confirm anything")
        self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opened' AND json_extract(details, '$.partition')='confirmation'"), [(0,)])

    def test_a_dataset_in_custody_is_no_later_data(self):
        self.later()
        self.entries["later"]["custody"] = "0" * 64
        (self.root / "registry.json").write_text(json.dumps(self.entries), encoding="utf-8")
        self.assertEqual([item["code"] for item in readiness.confirmation(self.state, self.at.order, "later")["blockers"]], ["dataset_in_custody"])

    def test_a_design_that_nothing_can_confirm(self):
        db = Journal(self.state)
        try:
            run, frozen = db.get(self.at.training), datasets.frozen_orders(db, self.at.order)
            brief = db.get(self.at.order)["output"]["approved"]

            def reasons(receipts=frozen, kind="chronological"):
                return [item["code"] for item in readiness._design_stands(self.state, db, run, brief, receipts, {"kind": kind}, "later")]
            self.assertEqual(reasons(), [])
            self.assertEqual(reasons(receipts={**frozen, "ledger": frozen["one"]}), ["one_dataset_only"])
            self.assertEqual(reasons(kind="user_hash"), ["not_chronological"])
            with patch.object(readiness.scope, "capabilities", return_value={"study_type": "event", "grades": ["exploratory"], "why": "Nobody reviewed it."}):
                self.assertEqual(reasons(), ["method_cannot_confirm"])
        finally:
            db.db.close()

    def test_the_question_before_the_study_knows_the_partition(self):
        self.later()
        before = dump(self.state)
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "later")["ready"])
        found = monitoring.preflight(self.state, self.at.order, ["later"], "confirmation")
        self.assertEqual(dump(self.state), before)
        self.assertEqual((found["may_start"], found["checks"]["holdout"]["status"]), (True, "ok"))
        self.assertIn("No earlier look", found["checks"]["holdout"]["reason"])
        with patch.object(monitoring.exposure, "_location", side_effect=monitoring.exposure.Unavailable("The register is gone.")):
            said = monitoring.preflight(self.state, self.at.order, ["later"], "confirmation")["checks"]["exposure_register"]
            self.assertEqual((said["status"], said["reason"]), ("failed", "The register is gone. No holdout is opened without it."))

    def test_a_fault_that_only_the_later_rows_have(self):
        """The dates are in order, so the data can be used. The scores follow the outcome, and that shows only afterwards."""
        self.state = self.root / "panel"
        self.opened("prediction")
        self.later([{**row, "score": row["outcome"]} for row in self.at.later], "leaking")
        run_id = self.confirm("leaking")["run_id"]
        with self.assertRaisesRegex(ValueError, "fault that the training rows did not show.*A forecast cannot be expected"):
            self.conclude(run_id)
        self.assertEqual(validation.grade(self.state, run_id)["grade"], "exploratory")
        self.conclude(run_id, "inconclusive")

    def test_the_view_names_the_partition_in_its_text(self):
        self.later()
        text = views.build_view(self.state, run_ids=[self.confirm()["run_id"]])["text_fallback"]
        self.assertIn("Partition: confirmation\n", text)

    def test_the_result_counts_as_no_other_attempt(self):
        """The training and the holdout behind it are the same design, so there was no search."""
        self.later()
        run_id = self.confirm()["run_id"]
        self.assertEqual(attempts.not_judged(self.state, run_id), [])
        self.assertEqual(validation.grade(self.state, run_id)["grade"], "confirmed")


class Accepted(Gate):
    """Later data can be used once, so an open warning about it stands in the way until a person accepts it, as before the holdout."""

    def setUp(self):
        super().setUp()
        self.opened()
        self.later(self.at.later[:79])

    def asked(self):
        found = readiness.confirmation(self.state, self.at.order, "later")
        self.assertEqual((found["ready"], [item["code"] for item in found["warnings"]]), (True, ["too_little_data"]), found)
        return found

    def refuse(self, *codes, **given):
        """The study fails with exactly these reasons, and no row and no look is used."""
        before = dump(self.state)
        result = engine.operate(self.state, "study", parent=self.at.order, dataset_id="later", partition="confirmation", **given)
        self.assertEqual((result["status"], result["output"].get("code")), ("failed", codes[0]), result["output"])
        self.assertEqual("nobody has decided" in result["output"]["error"], "decision_missing" in codes)
        self.assertEqual("until the person accepts exactly" in result["output"]["error"], "warnings_open" in codes)
        after = dump(self.state)
        for table in ("journal.sqlite3:dataset_splits", "journal.sqlite3:dataset_partitions", "exposure.sqlite3:looks"):
            self.assertEqual(after[table], before[table])
        return result["output"]["error"]

    def test_an_uncertain_chance_is_a_warning_and_a_person_decides(self):
        found = self.asked()
        self.assertEqual(found["power"]["verdict"], "uncertain")
        self.assertIn("Never accept one for them", found["next_action"])
        given = decided(found)
        said = self.refuse("decision_missing", "warnings_open")
        self.assertIn(f"`too_little_data`: {found['warnings'][0]['statement']}", said)
        self.assertTrue(said.startswith("This data was not used."), said)
        self.refuse("decision_missing", accepted_warnings=["too_little_data"])
        for left in ("person", "readiness_sha256"):
            self.refuse("decision_missing", **{name: value for name, value in given.items() if name != left})
        for codes in ([], ["values_missing"], ["too_little_data", "values_missing"], ["all"]):
            with self.subTest(codes):
                self.refuse("warnings_open", **{**given, "accepted_warnings": codes})
        self.refuse("readiness_stale", **{**given, "readiness_sha256": "0" * 64})
        self.assertEqual(self.asked()["readiness_sha256"], found["readiness_sha256"])  # The refused studies used nothing and changed nothing.
        used = self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", **given)
        shown = engine.operate(self.state, "show", run=used["run_id"])["opening"]
        self.assertEqual((shown["later_data"]["person"], shown["later_data"]["accepted_warnings"], shown["later_data"]["warnings"][0]["statement"]), (PERSON, ["too_little_data"], found["warnings"][0]["statement"]))
        self.assertNotIn("later_data", engine.operate(self.state, "show", run=self.at.holdout)["opening"])

    def test_a_warning_that_came_since_makes_the_decision_old(self):
        given = decided(self.asked())
        self.disagree()
        blind.resolve(self.state, self.at.training, "accept_primary", PERSON, "The other program read one row twice.")
        self.refuse("readiness_stale", **given)
        found = readiness.confirmation(self.state, self.at.order, "later")
        self.assertEqual(sorted(item["code"] for item in found["warnings"]), ["independent_calculation_overruled", "too_little_data"])
        self.refuse("warnings_open", **{**given, "readiness_sha256": found["readiness_sha256"]})
        self.assertEqual(self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", **decided(found))["status"], "ok")

    def test_attempts_alone_do_not_shut_later_data(self):
        """Later data is the second test outside the training part. Those two decide whether there is enough, and every attempt decides how the result is judged."""
        real = attempts.known
        with patch.object(readiness.attempts, "known", lambda *given: {**real(*given), "tries": 60}):
            found = self.asked()
        self.assertEqual((found["power"]["verdict"], found["power"]["tries"], found["power"]["outside_tries"]), ("unlikely", 61, 2))
        self.assertLess(found["power"]["chance"], 0.5)
        self.assertGreater(found["power"]["chance_outside"], 0.5)
        self.assertIn("The 59 further attempts make the difference", found["warnings"][0]["statement"])

    def test_what_comes_in_after_the_question_still_stops_the_study(self):
        """The question and the claim of the data are two steps. Whatever is recorded between them is asked about again inside the claim."""
        real, given = datasets.record_confirmation, decided(self.asked())

        def late(*args):
            self.disagree()
            return real(*args)
        with patch.object(datasets, "record_confirmation", late):
            self.assertIn("Comparison 2 with an independent calculation failed.", self.refuse("independent_calculation_disagrees", **given))
        blind.resolve(self.state, self.at.training, "accept_primary", PERSON, "The other program read one row twice.")
        self.assertEqual(self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", **decided(readiness.confirmation(self.state, self.at.order, "later")))["status"], "ok")

    def test_without_a_warning_nothing_more_is_asked(self):
        self.later(name="full")
        found = readiness.confirmation(self.state, self.at.order, "full")
        self.assertEqual((found["ready"], found["warnings"]), (True, []))
        failed = engine.operate(self.state, "study", parent=self.at.order, dataset_id="full", partition="confirmation", accepted_warnings=["too_little_data"])
        self.assertEqual((failed["status"], failed["output"]["code"]), ("failed", "warnings_open"))
        self.assertIn("The list also names what is no open warning: too_little_data.", failed["output"]["error"])
        self.assertEqual(self.op("study", parent=self.at.order, dataset_id="full", partition="confirmation")["status"], "ok")

    def test_no_other_study_takes_a_decision(self):
        """The holdout was decided about at the freeze. Given here, the names would be stored and mean nothing."""
        for partition in ("training", "holdout"):
            for given in ({"accepted_warnings": ["too_little_data"]}, {"person": PERSON}, {"readiness_sha256": "0" * 64}):
                with self.subTest(partition, given=given), self.assertRaisesRegex(ValueError, "belong to partition confirmation"):
                    engine.operate(self.state, "study", parent=self.at.order, dataset_id="one", partition=partition, **given)


class NotYet(Gate):
    def reasons(self, name="later"):
        return [item["code"] for item in readiness.confirmation(self.state, self.at.order, name)["blockers"]]

    def test_a_small_plan_sets_no_limit_for_later_data(self):
        """The plan counted 20 of the 40 holdout events as independent. Each later one counts up to 20, and beyond that the same share does. More data raises the chance: waiting has to help."""
        _, rows, _ = study_of("event")
        after = [row for row in rows if row["date"] > CUTOFFS["event"] and row["decision_date"] > CUTOFFS["event"]]
        self.opened(rows=[row for row in rows if row not in after[40:]], plan={"expected_observations": 20, "expected_effect": "1.9"})
        self.assertEqual(self.op("show", run=self.at.holdout)["output"]["n"], 40)
        chances = []
        for number, counted in ((22, 20), (len(self.at.later), len(self.at.later) // 2)):
            self.later(self.at.later[:number], f"later-{number}")
            found = readiness.confirmation(self.state, self.at.order, f"later-{number}")
            self.assertEqual((found["observations"], found["power"]["observations"]), (number, counted))
            chances.append(found["power"]["chance"])
        self.assertGreater(found["power"]["observations"], 20)
        self.assertAlmostEqual(chances[0], 0.505, places=3)
        self.assertGreater(chances[1], 0.9)
        self.assertTrue(found["ready"], found["blockers"])

    def test_nothing_is_confirmed_before_the_holdout_was_opened(self):
        self.prepared()
        self.later()
        self.assertEqual(self.reasons(), ["not_frozen"])
        self.assertFalse(monitoring.preflight(self.state, self.at.order, ["later"], "confirmation")["may_start"])
        self.op("study", parent=self.at.order, dataset_id="later", partition="confirmation", fails="Open the holdout of its training run first")

    def test_an_estimate_or_a_brief_without_criteria_uses_nothing_up(self):
        for changes, code in (({"plan": {"claim": "estimate"}}, "claim_is_no_confirmation"), ({"validation_criteria": None}, "no_criteria")):
            with self.subTest(code):
                self.setUp()
                self.opened(**changes)
                self.later()
                self.assertEqual(self.reasons(), [code])


    def test_a_design_from_before_the_rules_is_confirmed_by_nothing(self):
        approve = self.approved
        def historical(*args, **kwargs):
            result = approve(*args, **kwargs)
            before_09(self.state, result["run_id"])
            return result
        # Set the historical rules before the work order and its study receipts exist.
        with patch.object(self, "approved", historical):
            self.opened()
        self.later()
        self.assertEqual(self.reasons(), ["earlier_rules"])


class Carried(Gate):
    """The approval belongs to the design. Installed code that calculates the same design needs no second decision, and anything else does."""

    def installed(self, first=(), **changes):
        """The same idea with another version of the installed method, as prepare-recipe leaves it behind. ``first`` changes the approved brief."""
        from kit import profiles
        approved = self.approved(**dict(first))
        self.first = approved["run_id"]
        self.at.approved_at = self.journal("SELECT created FROM runs WHERE id=?", (self.first,))[0][0]
        idea = self.at.draft["output"]["profile_id"]
        method = {**self.at.draft["output"]["brief"]["analysis_method"], "name": "The same calculation, faster"}
        method.pop("implementation_sha256", None)
        profiles.revise_profile(self.state, idea, {"analysis_method": method, **changes}, 1, "again")
        self.again = self.op("framing", profile=idea, operation_id="again")
        self.reviewed(self.again["output"]["brief"])
        return self.again

    def reviewed(self, brief, checks="passed", method=None):
        db = Journal(self.state)
        try:
            run_id = db.start("engineering", "recipe-review", None, {}, {"status": "off"})
            db.finish(run_id, "ok", {"profile_id": brief["profile_id"], "analysis_method": method or brief["analysis_method"], "checks": checks}, {"status": "off"}, {"criteria": "recipe-review/v1"})
        finally:
            db.db.close()

    def carry(self, **options):
        return self.op("approve", parent=self.again["run_id"], hash=self.again["output"]["brief_sha256"], carries=self.first, **options)

    def test_the_same_design_keeps_its_person_and_its_time(self):
        again = self.installed()
        self.assertNotEqual(again["output"]["brief_sha256"], self.at.draft["output"]["brief_sha256"])
        moved = self.carry()
        self.assertEqual((moved["output"]["reviewer"], moved["output"]["carried"]["approval_id"], moved["output"]["carried"]["approved_at"]), (PERSON, self.first, self.at.approved_at))
        db = Journal(self.state)
        try:
            self.assertEqual(approval.approved_at(db, moved["run_id"]), self.at.approved_at)
        finally:
            db.db.close()
        self.at.order = self.op("order", parent=moved["run_id"])["run_id"]
        self.register("one", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        self.at.training = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        self.assertEqual(self.check()["approved_at"], self.at.approved_at)
        self.assertEqual(self.journal("SELECT json_extract(record, '$.approved_at') FROM attempts WHERE id=?", (self.at.training,)), [(self.at.approved_at,)])

    def _two_training_runs(self):
        self.installed()
        self.at.order = self.op("order", parent=self.first)["run_id"]
        self.register("one", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        first = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        self.at.order = self.op("order", parent=self.carry()["run_id"])["run_id"]
        self.at.training = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        self.assertNotEqual(first, self.at.training)
        design = self.at.draft["output"]["brief_sha256"]
        return {"at": "2026-12-01T09:00:00Z", "what": "Ran the study with the first code", "rows_through": CUTOFFS["event"], "result_seen": True, "design": design}

    def test_a_matching_hash_cannot_erase_a_report_on_the_carried_design(self):
        report = self._two_training_runs()
        self.told(entries=[*LOG, report])
        agree(self.state, self.at.training)
        found = self.check()
        self.assertFalse(found["ready"])
        self.assertEqual(self.codes(found), ["unreported_attempts"])
        self.assertEqual((found["attempts"]["attempts"], found["attempts"]["on_record"], found["power"]["tries"]), (2, 1, 2))
        self.assertEqual(self.journal("SELECT count(*) FROM dataset_freezes"), [(0,)])

    def test_corrected_code_for_the_same_design_needs_no_new_plan_and_is_no_other_design(self):
        """The first code was tried and corrected. The person decides twice in all: about the design and about the holdout."""
        report = self._two_training_runs()
        design = report["design"]
        # Preserve the original external report as a separate negative control.
        # A real corrected-code run is already on record. It needs no invented outside step.
        ctx = {"plan": self.at.draft["output"]["brief"]["evidence_plan"], "log": [report],
               "designs": {"approved": design, "run": design, "approved_at": APPROVED["event"]}}
        finding, = list(checks._unreported_attempts(None, None, None, ctx))
        self.assertEqual((finding["code"], finding["severity"], finding["evidence"]["shown"]["log"]), ("unreported_attempts", checks.BLOCKER, 1))
        self.told(entries=LOG)
        agree(self.state, self.at.training)
        found = self.check()
        self.assertEqual((found["ready"], self.codes(found), self.codes(found, "warnings")), (True, [], []), json.dumps([found["blockers"], found["warnings"]], indent=1))
        self.assertEqual(found["attempts"]["attempts"], 2)  # Both are counted and shown.
        self.op("freeze-training", run=self.at.training, readiness_sha256=found["readiness_sha256"], person=PERSON)
        self.at.holdout = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["run_id"]
        self.later()
        self.assertEqual(self.conclude(self.confirm()["run_id"])["grade"]["grade"], "confirmed")

    def test_a_run_that_the_log_does_not_tie_to_the_approved_design_has_to_be_stated(self):
        run_id = self.trained()
        agree(self.state, run_id)
        ran = {"at": "2026-12-01T09:00:00Z", "what": "Ran the study", "rows_through": CUTOFFS["event"], "result_seen": True, "design": self.at.draft["output"]["brief_sha256"]}
        for changes in ({"design": None}, {"design": "v2"}, {"at": None}, {"at": "2016-01-04T09:00:00Z"}):
            with self.subTest(changes):
                self.assertEqual([item["code"] for item in checks._unreported_attempts(None, None, None, {"plan": self.at.draft["output"]["brief"]["evidence_plan"], "log": [{**ran, **changes}],
                                                                                                           "designs": {"approved": ran["design"], "run": ran["design"], "approved_at": APPROVED["event"]}})], ["unreported_attempts"])

    def test_another_design_needs_a_person(self):
        self.installed(round_trip_cost="0.10")
        failed = self.carry(fails="Changed: round_trip_cost. Approve this draft instead")
        self.assertEqual(failed["output"]["code"], "changed_design")
        finding, = failed["output"]["findings"]
        self.assertEqual((finding["code"], finding["severity"], finding["evidence"]["changed"]), ("changed_design", "blocker", ["round_trip_cost"]))

    def test_a_changed_design_is_named_beside_every_other_reason(self):
        """The reasons do not hide each other: a person who repairs the first one would otherwise meet the next one afterwards."""
        self.installed(round_trip_cost="0.10")
        self.journal("DELETE FROM events WHERE run_id IN (SELECT id FROM runs WHERE action='recipe-review')")
        self.journal("DELETE FROM runs WHERE action='recipe-review'")
        standing.withdraw(self.state, "run", self.first, reason="It was given for another file.", by="Ana")
        failed = self.carry(fails="Changed: round_trip_cost")
        self.assertEqual((failed["output"]["code"], [item["code"] for item in failed["output"]["findings"]]), ("changed_design", ["changed_design", "not_in_good_standing"]))
        for words in ("withdrawn", "Approve this draft instead."):
            self.assertIn(words, failed["output"]["error"])
        self.assertNotIn("No recipe review", failed["output"]["error"])  # A person has to approve the changed design, and then nothing is carried.

    def test_a_method_that_nobody_verified_is_not_carried(self):
        self.installed()
        self.journal("DELETE FROM events WHERE run_id IN (SELECT id FROM runs WHERE action='recipe-review')")
        self.journal("DELETE FROM runs WHERE action='recipe-review'")
        self.carry(fails="No recipe review has verified this method")
        self.reviewed(self.again["output"]["brief"], checks="failed")
        self.carry(fails="No recipe review has verified this method")
        self.reviewed(self.again["output"]["brief"], method={**self.again["output"]["brief"]["analysis_method"], "before": "another"})
        self.carry(fails="No recipe review has verified this method")
        self.reviewed(self.again["output"]["brief"])
        self.carry()

    def test_an_approval_that_is_withdrawn_or_from_before_the_rules_is_not_carried(self):
        self.installed()
        standing.withdraw(self.state, "run", self.first, reason="It was given for another file.", by="Ana")
        self.carry(fails="withdrawn")
        self.setUp()
        self.installed()
        before_09(self.state, self.first)
        self.carry(fails="before the evidence rules of 0.8.1, so it cannot be carried over")

    def test_without_a_typed_specification_nothing_shows_that_the_code_fits(self):
        self.installed(first={"specification": None, "validation_criteria": None, "plan": {"claim": "estimate"}})
        self.carry(fails="no typed specification")

    def test_a_result_loses_its_evidence_when_the_carried_approval_is_changed(self):
        self.installed()
        moved = self.carry()
        order = self.op("order", parent=moved["run_id"])["run_id"]
        self.register("one", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        run_id = self.op("study", parent=order, dataset_id="one")["run_id"]
        self.assertEqual(outcomes.findings(self.state, run_id=run_id)[0]["evidence_status"], "verified")
        self.journal("UPDATE runs SET output=json_set(output, '$.carried.approved_at', '2001-01-01T00:00:00+00:00') WHERE id=?", (moved["run_id"],))
        db = Journal(self.state)
        try:
            self.assertIsNone(outcomes._sources(db, db.get(run_id))[1])
        finally:
            db.db.close()
        self.assertNotEqual(outcomes.findings(self.state, run_id=run_id)[0]["evidence_status"], "verified")

    def test_a_forged_carried_approval_is_refused(self):
        for change in ("json_set(output, '$.carried.approved_at', '2001-01-01T00:00:00+00:00')", "json_set(output, '$.carried.approval_id', '" + "f" * 32 + "')", "json_set(output, '$.reviewer', 'Somebody')",
                       "json_set(output, '$.carried.note', 1)", "json_set(output, '$.carried', 7)"):
            with self.subTest(change):
                self.setUp()
                self.installed()
                moved = self.carry()
                self.journal(f"UPDATE runs SET output={change} WHERE id=?", (moved["run_id"],))
                result = None
                try:
                    result = engine.operate(self.state, "order", parent=moved["run_id"])
                except (ValueError, KeyError):
                    continue
                self.assertEqual(result["status"], "failed")


if __name__ == "__main__":
    unittest.main()

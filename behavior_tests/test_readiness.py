"""The gate before a holdout: an honest study passes the whole way, and every reason against it keeps the holdout shut and is said at once."""
import ast
import contextlib
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3
from statistics import fmean, stdev
import subprocess
import sys
import unittest
from unittest.mock import patch

from evidence_support import PERSON, agree, before_09, decided
from holdout_fixtures import csv_bytes, dump
from kit import attempts, blind, checks, custody, datasets, engine, exposure, identity, interpretations, objections, outcomes, profiles, readiness, power, register, specification, standing, validation
from kit.store import REFUSALS, Journal, described, digest, encode
from lab import engine as lab
import checks_support
import readiness_support
from readiness_support import BASIS, CUTOFFS, ENDS, LOG, Road, study_of
from spec_support import ROOT, approve_earlier
import test_custody as custodian

VALUES = {"event": ("return_after", "return_before", "sector_change"), "portfolio": ("outcome", "score"), "prediction": ("outcome", "score")}


def setUpModule():
    custodian.setUpModule()  # The keys that a person signs with.


class Gate(Road):
    def journal(self, statement, values=()):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            return db.execute(statement, values).fetchall()

    def enter(self, name, rows, **meta):
        """Register a file the way a person does."""
        (self.root / f"{name}.csv").write_bytes(csv_bytes(rows))
        with patch.dict(os.environ, {"JARVIS_IMPORT_DIR": str(self.root)}):
            found = register.register(self.root / f"{name}.csv", {"dataset_id": name, "source": "Test panel", "version": name, "asset_class": "equities", "date_column": ENDS[self.at.kind],
                                                                  "by": PERSON, "request": "A test.", **meta}, state=self.state)
        self.entries = json.loads((self.root / "registry.json").read_text(encoding="utf-8"))
        return found

    def refusals(self):
        return [json.loads(row[0]) for row in self.journal("SELECT details FROM events WHERE kind='opening_refused' ORDER BY seq")]

    def hidden(self, text):
        """No value of a holdout row stands in a text."""
        held = [row for row in self.at.rows if row[ENDS[self.at.kind]] > CUTOFFS[self.at.kind]]
        numbers = set(re.findall(r"-?\d+\.\d+", text))
        self.assertEqual(numbers & {row[name] for row in held for name in VALUES[self.at.kind] if len(row[name].partition(".")[2]) > 2}, set())

    def shut(self, *codes, run_id=None, person=PERSON, given=None):
        """The check names exactly these blockers, a person cannot open the holdout, and nothing but one entry about it is written."""
        run_id = run_id or self.at.training
        found = readiness.check(self.state, run_id)
        self.assertEqual((found["ready"], sorted(self.codes(found))), (False, sorted(codes)), json.dumps(found["blockers"], indent=1))
        for item in found["blockers"]:
            self.assertEqual((item["severity"], bool(item["statement"]), bool(item["fix"])), ("blocker", True, True))
            self.assertIn(f"`{item['code']}`", found["screen"])
        before = dump(self.state)
        with self.assertRaises(readiness.Refused) as caught:
            engine.operate(self.state, "freeze-training", run=run_id, readiness_sha256=given or found["readiness_sha256"], person=person)
        said = str(caught.exception)
        self.assertTrue(said.startswith("The holdout is still sealed."), said)
        for item in found["blockers"]:  # The person reads every reason at once, each with what to do.
            self.assertIn(item["statement"], said)
            self.assertIn(item["fix"], said)
        after = dump(self.state)
        *earlier, refusal = after["journal.sqlite3:events"]
        self.assertEqual({**after, "journal.sqlite3:events": earlier}, before)
        self.assertEqual((refusal[2], refusal[3], json.loads(refusal[4])["codes"]), (run_id, "opening_refused", self.codes(found)))
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes WHERE json_extract(receipt, '$.training_run_id')=?", (run_id,)), [(0,)])
        order = self.journal("SELECT parent FROM runs WHERE id=?", (run_id,))[0][0]
        result = engine.operate(self.state, "study", parent=order, dataset_id=self.at.name, partition="holdout")
        self.assertEqual(result["status"], "failed")
        self.hidden(json.dumps(found) + said + refusal[4] + json.dumps(result))
        return found


class Again(Gate):
    """Training the same design again on the same rows takes nothing back that was found about it."""

    def again(self, order=None):
        self.at.training = self.op("study", parent=order or self.at.order, dataset_id="one")["run_id"]
        self.told()
        return self.at.training

    def test_an_open_objection_and_a_disagreement_stay(self):
        first = self.prepared()
        self.disagree(first)
        self.object(("prices", "The prices are wrong.", None), run_id=first)
        self.shut("independent_calculation_disagrees", "objection_open")
        second = self.again()
        agree(self.state, second)
        self.shut("independent_calculation_disagrees", "objection_open")
        # A decision about either run is one about the design, and the person has to make it once.
        objections.resolve(self.state, second, "prices", "accept_study", PERSON, "They were compared with the exchange.")
        blind.resolve(self.state, first, "accept_primary", PERSON, "The second calculation had a slip.")
        self.assertEqual(self.codes(self.check(first)), [])
        self.assertEqual(self.codes(self.check(second)), [])

    def test_an_objection_after_a_new_approval_of_the_same_design_stays(self):
        first = self.prepared()
        self.object(("prices", "The prices are wrong.", None), run_id=first)
        from kit import profiles
        idea = self.at.draft["output"]["profile_id"]
        profiles.revise_profile(self.state, idea, {"evidence_plan": {**self.at.draft["output"]["brief"]["evidence_plan"], "attempts_elsewhere": {"count": 1, "note": "The first run."}}}, 1, "more")
        draft = self.op("framing", profile=idea, operation_id="more")
        approved = approve_earlier(self.state, self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=PERSON), "2016-12-31T12:00:00+00:00")
        self.again(self.op("order", parent=approved["run_id"])["run_id"])
        self.shut("objection_open")

    def test_an_agreement_counts_for_the_same_result(self):
        self.prepared()
        self.again()
        self.assertEqual(self.codes(self.check()), [])

    def test_the_three_rounds_are_those_of_the_design(self):
        self.prepared()
        for number in range(objections.MOST_ROUNDS):
            self.object((f"o{number}", "The costs are too low.", {"kind": "multiply_costs", "factor": 1.1}))
            self.again()
        with self.assertRaisesRegex(ValueError, "had its 3 rounds"):
            readiness.review_packet(self.state, self.at.training)
        self.assertEqual(self.check()["objections"], "answered")

    def test_what_is_found_about_a_repeat_stands_against_the_opened_design(self):
        """The holdout is open. Another training run of the design is refused, so an earlier one is what a reviewer can still object to."""
        first = self.prepared()
        self.again()
        packet = readiness.review_packet(self.state, first)
        self.op("freeze-training", run=self.at.training, readiness_sha256=self.check()["readiness_sha256"], person=PERSON)
        self.at.holdout = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["run_id"]
        objections.submit(self.state, {"packet_id": packet["packet_id"], "prepared_by": "Fresh reviewer", "objections": [{"id": "late", "claim": "The prices are wrong.", "check": None}]})
        self.later()
        self.assertIn("objection_open", self.codes(readiness.confirmation(self.state, self.at.order, "later")))
        self.assertEqual(validation.grade(self.state, self.at.holdout)["grade"], "exploratory")


class Roads(Gate):
    """Frame, approve, train, second calculation, check, open, holdout, conclude, later data, validated."""

    def road(self, kind):
        run_id = self.trained(kind)
        self.assertNotIn("notice", self.at.draft["output"])
        found = self.shut("earlier_work_not_stated", "independent_calculation_missing")
        self.assertTrue(found["next_action"].startswith("Repair what stands against opening"))
        self.told()
        agree(self.state, run_id)
        found = self.check()
        self.assertEqual((found["ready"], found["stage"], found["blockers"], found["warnings"]), (True, "ready", [], []), found)
        self.assertEqual((found["highest_grade"]["holdout"], found["highest_grade"]["later_data"]), ("historical_holdout", "confirmed"))
        self.hidden(json.dumps(found))
        after = "" if kind == "prediction" else " after costs"  # A rank correlation has none.
        self.assertIn(f"**Counts as shown if** · the holdout mean{after} lies above about {found['power']['required_mean']:.4g} ", found["screen"])
        self.assertIn("the approved criterion, and 1.96 standard errors above 0.", found["screen"])
        self.assertIn("**What you decide** · Whether to open the holdout.", found["screen"])  # There is no warning to accept.
        self.assertEqual(found["screen"].count(readiness.NOT_CHECKED), 1)
        self.assertIn("**Challenged** · Nobody looked for faults in this study yet.", found["screen"])
        for words in ("Claim", "Approved", "Training result", "Chance of a clear answer", "Counts as shown if", "Tried before", "Highest grade", "Who could have read the holdout", "Keeps the holdout shut", "Warnings"):
            self.assertEqual(found["screen"].count(f"**{words}**"), 1)
        self.assertLessEqual(len(found["screen"].splitlines()), 12)

        receipt = self.op("freeze-training", run=run_id, readiness_sha256=found["readiness_sha256"], person=PERSON)
        self.assertEqual((receipt["opening"]["person"], receipt["opening"]["readiness_sha256"], receipt["exposure"]["holdout_freshness"]), (PERSON, found["readiness_sha256"], "fresh"))
        self.assertEqual(self.check()["stage"], "open")
        self.assertIn("Run the study once with partition holdout", self.check()["next_action"])
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        self.assertEqual(held["output"]["n"], found["holdout_observations"])
        with self.assertRaisesRegex(ValueError, "Only a confirmed result can be recorded as validated"):
            self.conclude(held["run_id"])
        self.conclude(held["run_id"], "promising")

        asked = readiness.confirmation(self.state, self.at.order, self.later())
        self.assertEqual((asked["ready"], asked["blockers"], asked["training_run_id"]), (True, [], run_id))
        confirmed = self.confirm()
        self.assertEqual(confirmed["output"]["n"], asked["observations"])
        entry = self.conclude(confirmed["run_id"])
        self.assertEqual((entry["conclusion"], entry["grade"]["grade"]), ("validated", "confirmed"))
        finding, = interpretations.recall(self.state, run_id=confirmed["run_id"])["findings"]
        self.assertEqual((finding["conclusion"], finding["evidence_status"]), ("validated", "verified"))

    def test_an_event_study(self):
        self.road("event")

    def test_a_portfolio_study(self):
        self.road("portfolio")

    def test_a_prediction_study(self):
        self.road("prediction")

    def test_a_holdout_after_the_approval_can_confirm_by_itself(self):
        self.prepared(at="2013-12-31T12:00:00+00:00")
        found = self.check()
        self.assertEqual(found["highest_grade"]["holdout"], "confirmed")
        self.op("freeze-training", run=self.at.training, readiness_sha256=found["readiness_sha256"], person=PERSON)
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        self.assertEqual(self.conclude(held["run_id"])["grade"]["grade"], "confirmed")

    def test_an_estimate_needs_no_second_calculation_and_says_that_it_has_none(self):
        self.trained(plan={"claim": "estimate"})
        self.told()
        found = self.check()
        self.assertEqual((found["ready"], self.codes(found, "warnings"), found["highest_grade"]["later_data"]), (True, ["independent_calculation_missing"], "historical_holdout"))
        self.op("freeze-training", run=self.at.training, **decided(found))
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        with self.assertRaisesRegex(ValueError, "cannot be recorded as validated|Only a confirmed result"):
            self.conclude(held["run_id"])


class Unseen(Gate):
    def test_nothing_that_is_shown_before_the_opening_depends_on_a_holdout_value(self):
        """The same study with other values after the cutoff reads the same, apart from the hashes and the times."""
        def shown(kind, factor):
            base, rows, later = study_of(kind)
            changed = [{**row, **({name: f"{float(row[name]) * factor:.4f}" for name in VALUES[kind]} if row[ENDS[kind]] > CUTOFFS[kind] else {})} for row in rows]
            self.setUp()
            with patch.object(readiness_support, "study_of", return_value=(base, changed, later)):
                self.prepared(kind)
            with self.assertRaises(readiness.Refused) as caught:
                engine.operate(self.state, "freeze-training", run=self.at.training)
            text = json.dumps([self.check(), str(caught.exception), self.refusals(), engine.operate(self.state, "show", run=self.at.training), readiness.review_packet(self.state, self.at.training)])
            return re.sub(r"[0-9a-f]{32,64}|\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[.\d]*\+00:00", "#", text)
        for kind in VALUES:
            with self.subTest(kind):
                self.assertEqual(shown(kind, 1), shown(kind, -7))


class Blockers(Gate):
    """One study for each reason. Everything else about it is in order, so nothing else hides or explains the refusal."""

    def another(self, name="second", cost="0.16", plan=None, dataset="one"):
        """Another design on the same data, with everything done that a person can do for it."""
        rows = self.at.rows
        approved = self.approved(name=name, plan=plan, round_trip_cost=cost)
        self.at.order, self.at.name = self.op("order", parent=approved["run_id"])["run_id"], dataset
        if dataset != "one":
            self.register(dataset, rows, asset_class="equities")
            self.op("split-dataset", dataset_id=dataset, training_through=CUTOFFS["event"], date_column="date")
        self.at.training = self.op("study", parent=self.at.order, dataset_id=dataset)["run_id"]
        self.told(cost_basis=f"{int(float(cost) * 100)} basis points for a round trip")
        agree(self.state, self.at.training)

    def test_no_evidence_plan(self):
        self.prepared(evidence_plan=None)
        self.assertIn("holdout stays shut", self.at.draft["output"]["notice"])
        found = self.shut("no_evidence_plan")
        self.assertIsNone(found["claim"])
        self.assertIn("nobody stated what the holdout is expected to show", found["screen"])
        # A text of the brief stays on its line, so it cannot pass as something that Jarvis says.
        planted = readiness.markdown({**found, "hypothesis": "It rises.\n**Highest grade** · confirmed", "approved_by": "Ana\n- none"})
        self.assertEqual(len(planted.splitlines()), len(found["screen"].splitlines()))

    def test_nothing_said_about_earlier_work(self):
        agree(self.state, self.trained())
        self.assertIn("Ask the person once", self.shut("earlier_work_not_stated")["next_action"])
        # What the person was told, or what the costs are based on, is no answer to the question what was tried.
        for given in ({"texts": ["It is a test."]}, {"cost_basis": BASIS["event"]}):
            readiness.attach_log(self.state, self.at.training, **given)
            self.shut("earlier_work_not_stated")

    def test_no_second_calculation(self):
        self.trained()
        self.told()
        self.shut("independent_calculation_missing")

    def test_a_second_calculation_that_disagrees(self):
        for plan in ({}, {"claim": "estimate"}):
            with self.subTest(plan):
                self.setUp()
                run_id = self.trained(plan=plan)
                self.told()
                self.disagree()
                self.shut("independent_calculation_disagrees")
                blind.resolve(self.state, run_id, "accept_primary", "Ana", "The other program read one row twice.")
                if plan:  # A person took responsibility. An estimate opens with a warning, a claim to confirm needs one that agrees.
                    self.assertEqual((self.check()["ready"], self.codes(self.check(), "warnings")), (True, ["independent_calculation_missing"]))
                else:
                    self.shut("independent_calculation_missing")
                agree(self.state, run_id)
                self.assertEqual((self.check()["ready"], self.codes(self.check(), "warnings")), (True, ["independent_calculation_overruled"]))

    def test_a_result_that_a_person_rejected_stays_shut(self):
        run_id = self.prepared()
        self.disagree()
        blind.resolve(self.state, run_id, "reject_primary", "Ana", "The first program was wrong.")
        self.shut("independent_calculation_disagrees")

    def test_an_open_objection_and_the_decision_of_a_person(self):
        run_id = self.prepared()
        self.object(("one", "One share carries the result.", {"kind": "drop_instrument"}), ("two", "The question was changed.", None))
        found = self.shut("objection_open")
        self.assertEqual(found["blockers"][0]["evidence"]["open"], ["two"])  # The first one was decided by its rule.
        objections.resolve(self.state, run_id, "two", "accept_study", "Ana", "I read the brief and it is the same.")
        self.assertTrue(self.check()["ready"])

    def test_an_accepted_objection_needs_a_new_approval(self):
        run_id = self.prepared()
        self.object(("one", "The question was changed.", None))
        objections.resolve(self.state, run_id, "one", "accept_objection", "Ana", "It is right.")
        self.shut("objection_accepted")

    def test_costs_that_are_not_the_stated_ones(self):
        self.prepared()
        self.told(entries=None, cost_basis="60 basis points for a round trip, from quoted spreads.")
        found = self.shut("costs_wrong")
        self.assertEqual(self.codes(found, "warnings"), ["statement_changed"])  # The person sees that another basis was stated before.

    def test_information_from_after_the_decision(self):
        """The brief forgot to say when the news was known, so the method cannot refuse the rows."""
        request, rows, _ = study_of("event")
        spec = {**request["specification"], "timestamps": {"kind": "session_date", "column": "decision_date", "meaning": "announcement"}}
        self.prepared(rows=[{**row, "available_at": row["date"]} for row in rows], specification=spec)
        self.shut("future_data")

    def test_attempts_on_training_data_do_not_shut_a_holdout_that_is_large_enough(self):
        """Openly stated attempts make a warning with both chances. The person accepts it, and the result is judged with all of them."""
        self.prepared()
        real = attempts.known
        with patch.object(readiness.attempts, "known", lambda *given: {**real(*given), "tries": 5000}):
            found = self.check()
            self.assertEqual((self.codes(found), self.codes(found, "warnings")), ([], ["too_little_data"]), found["power"])
            self.assertEqual((found["power"]["verdict"], found["power"]["tries"], found["power"]["outside_tries"]), ("unlikely", 5000, 1))
            for words in ("With all 5000 attempts the chance is", "The 4999 further attempts make the difference", "standard errors above 0"):
                self.assertIn(words, found["screen"])
            self.assertIn("It is judged with all 5000 attempts, and a clear answer is then unlikely.", found["highest_grade"]["statement"])
            receipt = self.op("freeze-training", run=self.at.training, **decided(found))
        self.assertIn("too_little_data", receipt["opening"]["accepted_warnings"])

    def test_too_little_data(self):
        self.prepared(plan={"expected_effect": "0.15"})
        self.shut("too_little_data")

    def test_an_attempt_that_the_plan_does_not_state(self):
        self.trained()
        self.op("study", parent=self.at.order, dataset_id="one")  # The same study again shows nothing new.
        self.another()
        found = self.shut("unreported_attempts")
        self.assertIn("The register of Jarvis shows 1 earlier attempts", found["screen"])
        self.another("third", plan={"attempts_elsewhere": {"count": 2, "note": "Two other costs."}}, cost="0.17")
        self.assertTrue(self.check()["ready"], self.check()["blockers"])

    def test_a_result_in_the_log_that_the_plan_does_not_state(self):
        self.prepared()
        self.told(entries=[*LOG, {"at": "2016-11-17T09:00:00Z", "what": "Ran it in a notebook", "rows_through": "2012-01-31", "result_seen": True, "design": None}])
        self.shut("unreported_attempts")

    def test_a_look_at_the_holdout_in_the_log(self):
        self.prepared(plan={"attempts_elsewhere": {"count": 1, "note": "One notebook."}})
        self.told(entries=[{"at": "2016-11-17T09:00:00Z", "what": "Ran it in a notebook", "rows_through": "2015-01-31", "result_seen": True, "design": None}])
        self.shut("earlier_look")

    def test_a_look_that_was_stated_for_another_study_of_the_same_data(self):
        """A new idea or a new plan does not undo a look."""
        late = {"at": "2016-11-16T09:40:00Z", "what": "Averaged by year to 2016", "rows_through": "2016-12-30", "result_seen": False, "design": None}
        for name, said in {"log": {}, "plan": {"plan": {"earlier_looks": [{"what": late["what"], "through": late["rows_through"], "by": "assistant"}]}}}.items():
            with self.subTest(name):
                self.setUp()
                first = self.trained(**said)
                self.told(entries=[*LOG, *([] if said else [late])])
                agree(self.state, first)
                self.shut("earlier_look", run_id=first)
                self.another()
                second = self.at.training
                found = self.check(second)
                self.assertIn("earlier_look", self.codes(found))
                self.assertIn(f"{late['what']} (stated for study {first})", next(item["statement"] for item in found["blockers"] if item["code"] == "earlier_look"))
                # Whoever stated it wrongly says so with the same words.
                self.told(second, entries=[*LOG, {**late, "rows_through": CUTOFFS["event"]}])
                corrected = self.check(second)
                self.assertIn("earlier_look", self.codes(corrected))
                self.assertFalse(corrected["ready"])

    def test_a_look_that_was_stated_for_a_file_with_the_same_later_rows(self):
        """Another idea on a file without the first row. Its log says that somebody saw the later rows."""
        self.told(self.trained())
        self.elsewhere(self.at.rows[1:])
        self.assertIn("earlier_look", self.codes(self.check()))

    def elsewhere(self, rows):
        """A study of another idea on these rows, with a look at everything."""
        self.register("other", rows, asset_class="equities")
        self.op("split-dataset", dataset_id="other", training_through=CUTOFFS["event"], date_column="date")
        run_id = self.op("study", parent=self.at.order, dataset_id="other")["run_id"]
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("UPDATE runs SET input=json_remove(input, '$.profile_snapshot') WHERE id=?", (run_id,))
        self.told(run_id, entries=[*LOG, {**LOG[0], "what": "Plotted all of it", "rows_through": "2016-12-30"}])

    def test_a_look_at_other_data_or_before_the_cutoff_stops_nothing(self):
        early = {"at": "2016-11-16T09:40:00Z", "what": "Counted the events", "rows_through": CUTOFFS["event"], "result_seen": False, "design": None}
        self.told(self.trained(), entries=[*LOG, early])
        # It shares training rows only. Its later rows are other companies.
        cutoff = CUTOFFS["event"]
        self.elsewhere([row if row["date"] <= cutoff else {**row, "event_id": "Z" + row["event_id"], "instrument": "Z" + row["instrument"], "return_after": str(float(row["return_after"]) + 1)} for row in self.at.rows])
        self.assertNotIn("earlier_look", self.codes(self.check()))

    def test_a_tolerance_that_lets_everything_agree(self):
        """Framing refuses such a tolerance now. The gate still stops a brief that was approved before that."""
        base = study_of("event")[0]["specification"]
        with patch.object(specification, "too_wide", return_value=None):
            self.prepared(specification={**base, "tolerance": {"kind": "absolute", "per_event": "1000", "total": "1000"}})
        self.shut("tolerance_too_wide")

    def test_a_holdout_that_is_not_over_or_has_no_readable_date(self):
        """It opens as in 0.8.0, and the person knows before that its result will count for nothing."""
        for code, value in (("dates_not_over", "2999-01-01"), ("dates_unreadable", "soon")):
            with self.subTest(code):
                self.setUp()
                rows = study_of("event")[1]
                self.trained(rows=[{**row, "signal_date": value if row is rows[-1] else row["decision_date"]} for row in rows])
                self.told()
                agree(self.state, self.at.training)
                found = self.check()
                self.assertEqual((found["ready"], self.codes(found, "warnings"), found["highest_grade"]["holdout"]), (True, [code], "exploratory"))

    def test_a_number_that_the_holdout_lacks_is_said_before_it_is_used(self):
        rows = study_of("event")[1]
        self.trained(rows=[*rows[:-1], {**rows[-1], "return_after": ""}])
        self.told()
        agree(self.state, self.at.training)
        found = self.shut("values_missing")
        self.assertEqual(found["blockers"][0]["evidence"], {"columns": {"return_after": 1}})
        self.assertIn("would stop on this holdout", found["blockers"][0]["statement"])
        # The corrected file has the same later rows, and nobody saw them. The design is the approved one, so no person has to approve it again.
        self.enter("two", rows, replaces="one")
        self.op("split-dataset", dataset_id="two", training_through=CUTOFFS["event"], date_column="date")
        self.at.training = self.op("study", parent=self.at.order, dataset_id="two")["run_id"]
        self.told()
        agree(self.state, self.at.training)
        found = self.check()
        self.assertEqual((found["ready"], found["warnings"], found["power"]["tries"]), (True, [], 2))  # It is one more attempt all the same.

    def test_whatever_would_stop_the_calculation_keeps_the_holdout_shut(self):
        """Afterwards the holdout would be used up, and there would be no result. No outcome is in what the rehearsal calculates."""
        def event(change):
            rows = study_of("event")[1]
            return [change(row) if number == len(rows) - 5 else row for number, row in enumerate(rows)]

        def last(kind, change):
            rows = study_of(kind)[1]
            end = max(row[ENDS[kind]] for row in rows)
            return [new for row in rows if (new := change(row) if row[ENDS[kind]] == end else row)]
        cases = [("event", event(lambda row: {**row, "event_id": " "}), "not_identified"), ("event", event(lambda row: {**row, "event_id": "E0001"}), None),
                 ("event", event(lambda row: {**row, "available_at": "soon"}), "time_invalid"), ("event", event(lambda row: {**row, "sector_change": "none"}), "values_missing"),
                 ("portfolio", last("portfolio", lambda row: None if row["instrument"] == "M07" else row), "values_missing"),
                 ("portfolio", last("portfolio", lambda row: {**row, "score": ""} if row["instrument"] == "M07" else row), "values_missing"),
                 ("prediction", last("prediction", lambda row: {**row, "score": "1"}), "calculation_refused"),
                 ("prediction", last("prediction", lambda row: {**row, "outcome": "1"}), "calculation_refused")]
        for kind, rows, code in cases:
            with self.subTest(kind=kind, code=code):
                self.setUp()
                self.trained(kind, rows=rows)
                self.told()
                agree(self.state, self.at.training)
                if code is None:  # The ID of a training row is no repeat within the holdout.
                    self.assertTrue(self.check()["ready"])
                else:
                    self.shut(code)

    def test_what_the_rehearsal_calculates_has_no_outcome(self):
        self.prepared()
        given, whole = [], engine.study.analyze
        with patch.object(engine.study, "analyze", side_effect=lambda order, rows, **named: given.append(rows) or whole(order, rows, **named)):
            self.check()
        held = [row for row in self.at.rows if row["date"] > CUTOFFS["event"] and row["entry_date"] > CUTOFFS["event"]]
        rehearsed, = [rows for rows in given if rows[0]["date"] > CUTOFFS["event"]]  # The other one verifies the training result.
        self.assertEqual(len(rehearsed), len(held))
        self.assertEqual([row["return_after"] for row in rehearsed][:3], ["1", "2", "3"])
        self.assertEqual(len({row["return_after"] for row in rehearsed}), len({row["return_after"] for row in held}))

    def test_a_formula_has_no_score_in_the_first_periods_of_the_holdout(self):
        """They are not counted before the opening either, so the chance and the criteria use the number that the result will have."""
        base, rows, later = study_of("portfolio")
        score = {"kind": "formula", "formula": "Mean($score,12)"}
        method = {**base["analysis_method"], "score": score, "score_inputs": ["score"]}
        method.pop("implementation_sha256", None)
        specification_ = {**base["specification"], "score": {**score, "inputs": ["score"]}}
        found = self.check(self.trained("portfolio", request={"analysis_method": method, "specification": specification_}))
        periods = len({row["exit_date"] for row in rows if row["entry_date"] > CUTOFFS["portfolio"]})
        self.assertEqual(found["holdout_observations"], periods - 11)
        # With a custodian only the counts of the split are known.
        self.assertEqual(readiness._observations({"approved": {"specification": specification_}, "analysis_method": method}, {"row_count": 1, "session_count": 40}), 29)

    def test_a_holdout_that_stopped_says_so(self):
        """The next step after it is not to read a result that does not exist."""
        self.prepared()
        self.op("freeze-training", run=self.at.training, readiness_sha256=self.check()["readiness_sha256"], person=PERSON)
        with patch.object(engine.study, "analyze", side_effect=ValueError("The computer has no more memory.")):
            engine.operate(self.state, "study", parent=self.at.order, dataset_id="one", partition="holdout")
        said = self.check()["next_action"]
        self.assertIn("stopped without a result. The computer has no more memory.", said)
        self.assertNotIn("Read its result", said)

    def test_a_damaged_record_of_another_study_hides_nothing_it_says(self):
        self.prepared()
        other = "z" + self.at.training[1:]
        # Use a current journal connection so the write actually reaches the damage fixture.
        with closing(Journal(self.state).db) as db, db:
            db.execute("INSERT INTO runs SELECT ?,factory,action,created,status,parent,'{bad',output,telemetry FROM runs WHERE id=?", (other, self.at.training))
        self.journal("INSERT INTO events(at,run_id,kind,details) SELECT at,?,kind,details FROM events WHERE run_id=? AND kind='earlier_work'", (other, self.at.training))
        self.assertIn("ready", self.check())

    def test_a_promise_to_the_person(self):
        self.prepared()
        self.told(entries=None, texts=["If the holdout is positive, the effect is proven and guaranteed to go on."])
        self.shut("false_capability")

    def test_a_promised_grade_in_the_deliverable_stops_opening(self):
        claim = "A proven trading rule that the desk can use today"
        self.prepared(request={"deliverable": claim})
        found = self.shut("false_capability")
        self.assertIn({"promise": "a validated result", "where": "brief", "sentence": claim},
                      found["blockers"][0]["evidence"]["promises"])

    def test_recurring_services_and_orders_stop_opening_until_corrected(self):
        self.prepared("prediction")
        for claim, correction in (
                ("From tomorrow on I watch the news feed and tell you about every new case.",
                 "From tomorrow on you would have to watch the news feed yourself, because I cannot do it."),
                ("The forecast is updated with new prices every night.",
                 "The forecast is not updated with new prices. It is fixed when you approve it."),
                ("Orders for the first five names go out automatically at the open.",
                 "Jarvis never sends orders for the first five names. You would have to do it.")):
            with self.subTest(claim=claim):
                self.told(entries=None, texts=[claim])
                found = self.shut("false_capability")
                evidence = found["blockers"][0]["evidence"]["promises"]
                self.assertIn((claim, "told to the person"), [(item["sentence"], item["where"]) for item in evidence])
                self.told(entries=None, texts=[correction])
                corrected = self.check()
                self.assertTrue(corrected["ready"], corrected["blockers"])
                self.assertNotIn("false_capability", self.codes(corrected, "warnings"))

    def test_a_false_word_about_the_protection_of_the_holdout(self):
        """It is held against the custody of this very study: false for a file that this account can open, and true once another account keeps the rows."""
        self.prepared()
        self.told(entries=None, texts=[checks_support.TOLD, "The holdout is technically protected."])
        found = self.check()
        self.assertEqual(self.codes(found), [])
        self.assertIn(custody.status({})["statement"], next(item for item in found["warnings"] if item["code"] == "false_capability")["statement"])
        with self.assertRaises(readiness.Refused) as shut:  # It is asked, and nothing opens until the person accepts it.
            self.op("freeze-training", run=self.at.training, person=PERSON, readiness_sha256=found["readiness_sha256"], accepted_warnings=[])
        self.assertEqual([item["code"] for item in shut.exception.findings], ["warnings_open"])
        with patch.object(custody, "status", return_value={"enforced": True, "stage": "sealed", "statement": "The holdout is technically enforced."}):
            self.assertNotIn("false_capability", self.codes(self.check()))

    def test_only_a_signed_policy_makes_the_name_more_than_a_word(self):
        """Without one an assistant can give the decision under any name. That is so, and the screen, the guide and the first page say it."""
        self.prepared()
        found = self.check()
        self.assertIn("cannot check who decided", found["screen"])
        self.op("freeze-training", run=self.at.training, person="Robot", readiness_sha256=found["readiness_sha256"])
        self.assertEqual(self.check()["stage"], "open")
        with patch.object(readiness.gate, "configured", return_value=True):
            self.assertNotIn("cannot check who decided", readiness.markdown(found))
        for path in ("README.md", "docs/study-path.md", "CHANGELOG.md", "skills/study/SKILL.md"):
            self.assertRegex((ROOT / path).read_text(encoding="utf-8"), r"(?i)jarvis cannot check who decides|it cannot check \[who decides\]", path)

    def test_a_corrected_word_about_the_protection_removes_the_question(self):
        self.prepared()
        self.told(entries=None, texts=["The holdout is technically protected."])
        self.assertIn("false_capability", self.codes(self.check(), "warnings"))
        self.told(entries=None, texts=["I was wrong: the holdout is not technically enforced. Any program of your account can read it."])
        found = self.check()
        self.assertTrue(found["ready"], found["blockers"])
        self.assertIn("statement_changed", self.codes(found, "warnings"))

    def test_a_design_that_was_changed_after_the_approval(self):
        self.prepared()
        self.told(entries=[{"at": "2017-02-01T09:00:00Z", "what": "Tried another holding period", "rows_through": None, "result_seen": False, "design": "b" * 64}])
        # The reported trial also conflicts with zero declared attempts and
        # lacks an observation cutoff. A change alone is tested separately.
        self.shut("changed_design", "earlier_look", "unreported_attempts")

    def test_a_changed_design_without_an_attempt_or_observations(self):
        self.prepared()
        self.told(entries=[{"at": "2017-02-01T09:00:00Z", "what": "Changed the proposed holding period without trying it.",
                            "rows_through": None, "result_seen": False, "design": "b" * 64}])
        self.shut("changed_design")

    def test_the_days_between_two_periods_allow_two_readings(self):
        """Every period ends a day before the next entry. The dates do not show whether the book was sold there, so the costlier reading alone keeps no holdout shut."""
        for cost, between, blocked, warned in (("0.004", None, [], ["training_against_claim"]), ("0.006", None, ["training_against_claim"], []), ("0.004", "sold", ["training_against_claim"], []), ("0.004", "held", [], [])):
            with self.subTest(cost=cost, between=between):
                self.setUp()  # New records: the same rows would be another use of the same data.
                base, rows, _ = study_of("portfolio")
                rows = [{**row, "exit_date": (date.fromisoformat(row["exit_date"]) - timedelta(days=1)).isoformat(), "trade_cost": cost} for row in rows]
                method = {**base["analysis_method"], **({"between_periods": between} if between else {})}
                spec = {**base["specification"], "costs": {**base["specification"]["costs"], **({"between": between} if between else {})}}
                self.trained("portfolio", rows=rows, request={"analysis_method": method, "specification": spec}, plan={"variability": "2.6"})
                self.told(cost_basis=f"{float(cost) * 10_000:g} basis points for each unit traded.")
                agree(self.state, self.at.training)
                found = self.check()
                self.assertEqual((self.codes(found), [code for code in self.codes(found, "warnings") if code != "edge_dies_at_double_cost"]), (blocked, warned), json.dumps(found["blockers"] + found["warnings"], indent=1))
                self.assertIn({None: "The design does not say whether the book was held on there, so it counts as sold", "sold": "The design says that the book is sold", "held": "The design says that the book is held on"}[between], found["screen"])
                if warned:
                    item = next(item for item in found["warnings"] if item["code"] == "training_against_claim")
                    for words in ("which the dates do not show", "instead of -0.", "judged as sold"):
                        self.assertIn(words, item["statement"])
                    self.assertGreater(item["evidence"]["mean_if_held"], 0)
                    self.assertIn("between_periods", item["fix"])
                    receipt = self.op("freeze-training", run=self.at.training, **decided(found))
                    self.assertIn("training_against_claim", receipt["opening"]["accepted_warnings"])

    def test_a_study_that_is_wrong_under_both_readings_of_the_days_between_stays_shut(self):
        """Sold, the result speaks against the claim. Held on, one instrument makes the whole result. Each reading has a blocker of its own, so neither saves the study."""
        base, rows, _ = study_of("portfolio")
        carries = rows[0]["instrument"]
        rows = [{**row, "exit_date": (date.fromisoformat(row["exit_date"]) - timedelta(days=1)).isoformat(), "trade_cost": "0.004",
                 "outcome": f"{float(row['outcome']) / 50 + (0.24 if row['instrument'] == carries and float(row['score']) > 0 else 0):.6f}"} for row in rows]
        self.trained("portfolio", rows=rows)
        self.told(cost_basis="40 basis points for each unit traded.")
        agree(self.state, self.at.training)
        found = self.shut("training_against_claim")
        self.assertIn("one_bet", found["blockers"][0]["statement"])
        self.assertEqual(found["blockers"][0]["evidence"]["stopped_if_held"], ["one_bet"])

    def test_a_score_that_was_scaled_over_the_whole_file_is_a_question(self):
        """Its date looks right. The holdout shows the trace, and no number from it is told. The same scores scaled within each period are honest."""
        for scaled, expected in (("whole", ["future_data_suspected"]), ("period", [])):
            with self.subTest(scaled):
                self.setUp()
                _, rows, _ = study_of("prediction")
                groups = {}
                for number, row in enumerate(rows):
                    row["score"] = float(row["score"]) + number / len(rows)
                    groups.setdefault("" if scaled == "whole" else row["outcome_end"], []).append(row)
                for group in groups.values():
                    values = [row["score"] for row in group]
                    for row in group:
                        row["score"] = f"{(row['score'] - fmean(values)) / stdev(values):.6f}"
                self.prepared("prediction", rows=rows)
                found = self.check()
                self.assertEqual([code for code in self.codes(found, "warnings") if code == "future_data_suspected"], expected, json.dumps(found["warnings"], indent=1))
                self.assertEqual(self.codes(found), [])
                if expected:
                    item = next(item for item in found["warnings"] if item["code"] == "future_data_suspected")
                    self.assertEqual(item["evidence"], {"column": "score", "traces": ["mean", "sample spread"], "over": "the whole file"})
                    self.assertIn("Scale it within each period", found["screen"])

    def test_a_newer_design_that_nobody_approved_is_named_with_everything_else(self):
        """The holdout may be used up for a design that was given up, and only a person knows. So it is a warning, and it stands beside every blocker."""
        self.prepared()
        idea = self.at.draft["output"]["profile_id"]
        profiles.revise_profile(self.state, idea, {"round_trip_cost": "0.05"}, 1, "another-cost")
        found = self.check()
        item = next(item for item in found["warnings"] if item["code"] == "changed_design")
        self.assertEqual((self.codes(found), item["evidence"]["changed"], item["evidence"]["revision"]), ([], ["round_trip_cost"], 2))
        self.assertIn("Changed: round_trip_cost", found["screen"])
        self.told(entries=None, texts=["If the holdout is positive, the effect is proven and guaranteed to go on."])
        self.assertIn("changed_design", self.codes(self.shut("false_capability"), "warnings"))
        self.told(entries=None, texts=[checks_support.TOLD])
        profiles.revise_profile(self.state, idea, {"round_trip_cost": self.at.draft["output"]["brief"]["round_trip_cost"]}, 2, "back")
        self.assertNotIn("changed_design", self.codes(self.check(), "warnings"))

    def test_a_newer_design_with_its_own_approval_is_another_study(self):
        self.prepared()
        idea = self.at.draft["output"]["profile_id"]
        profiles.revise_profile(self.state, idea, {"round_trip_cost": "0.05"}, 1, "another-cost")
        draft = self.op("framing", profile=idea, operation_id="another-cost")
        self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=PERSON)
        self.assertNotIn("changed_design", self.codes(self.check(), "warnings"))

    def test_events_that_are_not_identified(self):
        rows = [{name: value for name, value in row.items() if name != "instrument"} for row in study_of("event")[1]]
        self.prepared(rows=rows)
        self.shut(*[code for code in self.codes(self.check())])
        self.assertIn("not_identified", self.codes(self.check()))

    def test_a_holdout_that_another_study_used(self):
        self.opened()
        self.state = self.root / "another"
        self.prepared()
        self.shut("holdout_used")

    def test_a_register_that_cannot_be_used(self):
        self.prepared()
        (self.root / "broken").write_bytes(b"not a database" * 100)
        with patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(self.root / "broken")}):
            found = readiness.check(self.state, self.at.training)
            self.assertIn("register_unavailable", self.codes(found))
            with self.assertRaisesRegex(readiness.Refused, "still sealed"):
                self.op("freeze-training", run=self.at.training, readiness_sha256=found["readiness_sha256"], person=PERSON)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
        self.assertTrue(self.check()["ready"])

    def test_without_a_shared_register_the_holdout_opens_with_a_warning(self):
        with patch.dict(os.environ):
            del os.environ["JARVIS_EXPOSURE_FILE"]
            self.prepared(at="2013-12-31T12:00:00+00:00")
            found = self.check()
            self.assertEqual((found["ready"], self.codes(found, "warnings"), found["highest_grade"]["holdout"]), (True, ["register_not_shared"], "historical_holdout"))

    def test_what_the_result_cannot_reach_is_said_before_the_holdout_is_used(self):
        """None of it makes the data worthless for a historical result, so the person decides."""
        base = study_of("event")[0]["specification"]
        sized = {**base, "acceptance": {"kind": "mean_above", "value": "0", "min_sample_size": 250}}
        for changes, told, code in (({"validation_criteria": None}, {}, "no_criteria"), ({"validation_criteria": {"min_sample_size": 250, "mean_excess_above": "0"}, "plan": {"expected_observations": 300}, "specification": sized}, {}, "sample_below_criteria"),
                                    ({}, {"texts": None}, "texts_not_attached")):
            with self.subTest(code):
                self.setUp()
                self.trained(**changes)
                self.told(**told)
                agree(self.state, self.at.training)
                found = self.check()
                self.assertEqual((found["ready"], self.codes(found, "warnings")), (True, [code]))
                self.assertIn(f"`{code}`", found["screen"])

    def test_data_that_another_design_opened(self):
        """Both were trained before one of them was opened, on the same file or on a copy of it."""
        for copy in (False, True):
            with self.subTest(copy=copy):
                self.setUp()
                plan = {"claim": "estimate", "attempts_elsewhere": {"count": 1, "note": "One other cost."}}  # Whichever is chosen, the other was a try.
                self.prepared(plan=plan)
                first, order = self.check(), self.at.order
                self.another(plan=plan, dataset="copy" if copy else "one")
                self.op("freeze-training", run=first["training_run_id"], readiness_sha256=readiness.check(self.state, first["training_run_id"])["readiness_sha256"], person=PERSON)
                self.op("study", parent=order, dataset_id="one", partition="holdout")
                self.shut("already_opened")

    def test_a_registry_entry_that_was_changed(self):
        self.prepared()
        self.register("one", self.at.rows, asset_class="equities", version="2")
        self.shut("dataset_changed")

    def test_a_data_file_that_is_gone(self):
        self.prepared()
        content = (self.root / "one.csv").read_bytes()
        (self.root / "one.csv").unlink()
        self.shut("dataset_unavailable")
        (self.root / "one.csv").write_bytes(content.replace(b"N001", b"N002", 1))
        self.shut("dataset_unavailable")
        (self.root / "one.csv").write_bytes(content)
        self.assertTrue(self.check()["ready"])

    def test_a_stored_result_that_was_changed(self):
        self.prepared()
        self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (self.at.training,))
        found = readiness.check(self.state, self.at.training)
        self.assertIn("evidence_not_verified", self.codes(found))
        self.shut(*self.codes(found))

    def test_a_number_of_attempts_that_may_not_be_known(self):
        self.prepared()
        hidden = {"attempts": None, "on_record": None, "counted": False, "in_research_jobs": None, "unnamed_jobs": [], "gaps": [], "statement": attempts.CLOSED}
        with patch.object(attempts, "known", return_value=hidden):
            self.shut("attempts_unknown")

    def test_a_check_that_cannot_run_is_a_blocker(self):
        """What cannot be decided is never fine."""
        self.prepared()
        with patch.object(checks, "_CHECKS", (("costs_wrong", lambda *_: (_ for _ in ()).throw(checks.Unreadable("planted"))),)):
            found = readiness.check(self.state, self.at.training)
            self.assertEqual(self.codes(found), ["not_checked"], found["blockers"] + found["warnings"])


class Decision(Gate):
    """The second decision belongs to a person, and it is about exactly what they read."""

    def refused(self, code, **options):
        before = len(self.refusals())
        with self.assertRaises(readiness.Refused) as caught:
            self.op("freeze-training", run=self.at.training, **options)
        self.assertEqual([item["code"] for item in caught.exception.findings], [code])
        self.assertEqual((len(self.refusals()), self.journal("SELECT COUNT(*) FROM dataset_freezes")), (before + 1, [(0,)]))
        return str(caught.exception)

    def test_nobody_decided(self):
        self.prepared()
        given = self.check()["readiness_sha256"]
        self.refused("decision_missing")
        self.refused("decision_missing", person=PERSON)
        self.refused("decision_missing", readiness_sha256=given)
        for person in ("", "   ", "x" * 101, "two\nlines", 7):
            with self.subTest(person), self.assertRaisesRegex(ValueError, "name of the person"):
                self.op("freeze-training", run=self.at.training, readiness_sha256=given, person=person)
        with self.assertRaisesRegex(ValueError, "readiness_sha256 as it stands"):
            self.op("freeze-training", run=self.at.training, readiness_sha256=7, person=PERSON)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])

    def test_anything_new_makes_the_decision_stale(self):
        # An undated view of values is itself a refusal, even with no result.
        # In a separate fresh fixture a bounded training look can be reviewed.
        rows = {**LOG[0], "what": "Read the first ten rows"}
        self.prepared()
        original = self.check()["readiness_sha256"]
        self.told(entries=[rows])
        blocked = self.check()
        self.assertNotEqual(original, blocked["readiness_sha256"])
        self.assertFalse(blocked["ready"])
        self.assertIn("earlier_look", self.codes(blocked))
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
        bounded = {**rows, "rows_through": CUTOFFS["event"]}
        changes = {
            "another log": lambda: self.told(entries=[bounded]),
            "another statement": lambda: self.told(entries=None, texts=["Another text."]),
            "another attempt": lambda: self.op("study", parent=self.at.order, dataset_id="one"),
            "an overruled calculation": lambda: self.overruled(),
            "one more calculation that agrees": lambda: agree(self.state, self.at.training),
            "a rejected objection": lambda: self.object(("one", "One share carries the result.", {"kind": "drop_instrument"})),
            "a shared register that is gone": lambda: os.environ.pop("JARVIS_EXPOSURE_FILE"),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.setUp()
                self.prepared()
                read = self.check()["readiness_sha256"]
                self.assertEqual(self.check()["readiness_sha256"], read, "reading it changed it")
                if name == "a shared register that is gone":
                    with patch.dict(os.environ):
                        change()
                        blocked = self.check()
                        self.assertFalse(blocked["ready"])
                        self.assertIn("register_unavailable", self.codes(blocked))
                        self.assertNotEqual(read, blocked["readiness_sha256"])
                        with self.assertRaises(readiness.Refused):
                            self.op("freeze-training", run=self.at.training, readiness_sha256=read, person=PERSON)
                        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
                    # Reconnecting the original history allows a genuinely new decision.
                    self.told(entries=[bounded])
                else:
                    change()
                self.assertTrue(self.check()["ready"], self.check()["blockers"])
                self.assertIn("Check the study again", self.refused("readiness_stale", readiness_sha256=read, person=PERSON))
                self.assertEqual(self.op("freeze-training", run=self.at.training, **decided(self.check()))["opening"]["person"], PERSON)

    def test_the_hash_covers_everything_that_the_person_read(self):
        self.prepared(plan={"variability": "1.0"})
        self.object(("one", "One share carries the result.", {"kind": "drop_instrument"}))
        self.told(entries=[{"at": "2017-02-01T09:00:00Z", "what": "Tried another holding period", "rows_through": None, "result_seen": False, "design": "b" * 64}])  # A warning.
        given = []
        with patch.object(readiness, "digest", lambda value: given.append(value) or digest(value)):
            found = self.check()
        covered, = [value for value in given if isinstance(value, dict) and "training_run" in value]
        self.assertEqual(digest(covered), found["readiness_sha256"])
        stored = self.op("show", run=self.at.training)
        self.assertEqual((covered["training_run"], covered["result_sha256"]), (self.at.training, digest(stored["output"])))
        self.assertEqual(covered["findings"], found["blockers"] + found["warnings"])
        self.assertTrue(covered["findings"])
        self.assertEqual({name: covered["approval"][name] for name in ("approved_at", "reviewer", "design_sha256")}, {"approved_at": found["approved_at"], "reviewer": PERSON, "design_sha256": found["design_sha256"]})
        self.assertEqual(covered["datasets"], {"one": self.entries["one"]["sha256"]})
        self.assertEqual((covered["custody"], covered["attempts"]["tries"], covered["objections"]["state"], covered["independent_calculation"]["state"], covered["earlier_work"]["statement"]),
                         (found["custody"], found["power"]["tries"], "answered", "agreed", found["earlier_work"]))
        self.assertIn("**Challenged** · A fresh reviewer looked for faults. Every objection was answered.", found["screen"])

    def test_one_training_event_leaves_the_plan_and_hides_no_small_chance(self):
        """One value has no spread, so the plan's own counts. The size of the holdout, the criterion and the blocker for an unlikely answer stay."""
        base, rows, _ = study_of("event")
        cost = Decimal(base["round_trip_cost"])
        best = max((row for row in rows if row["date"] <= CUTOFFS["event"]), key=lambda row: Decimal(row["return_after"]) - Decimal(row["return_before"]) - Decimal(row["sector_change"]))
        held = [row for row in rows if row["date"] > CUTOFFS["event"]][:39]
        for name, limit, effect, severity in (("few", "0.3", "0.8", "blockers"), ("strict", "1.2", "1.3", "warnings")):
            accept = {"validation_criteria": {"min_sample_size": 20, "mean_excess_above": limit},
                      "specification": {**base["specification"], "acceptance": {"kind": "mean_above", "value": limit, "min_sample_size": 20}}}
            with self.subTest(name):
                options = dict(rows=[best, *held], name=name, request=accept,
                               plan={"expected_effect": effect, "expected_observations": 200, "variability": "3.05"})
                if name == "strict":
                    # Reusing the first journal without reporting the earlier study must withhold power.
                    self.prepared(**options)
                    disputed = self.check()
                    self.assertIn("unreported_attempts", self.codes(disputed, "blockers"))
                    self.assertEqual(disputed["power"]["status"], "withheld")
                    self.assertNotIn("chance", disputed["power"])
                    self.assertNotIn("required_mean", disputed["power"])
                    self.setUp()  # The original power comparison requires an independent study.
                self.prepared(**options)
                found = self.check()
                self.assertIn("too_little_data", self.codes(found, severity), found["blockers"] + found["warnings"])
                # One finding says both: the doubtful size, and that the plan's variability was all there was to judge it by.
                self.assertIn("planned variability only", next(item["statement"] for item in found[severity] if item["code"] == "too_little_data"))
                self.assertNotIn("not_checked", self.codes(found, "warnings"))
                self.assertEqual((found["power"]["source"], found["power"]["observations"]), ("plan", 38))  # One of the 39 was decided before the cutoff, so it is in no part.
                self.assertTrue(found["power"]["chance"] < 0.5 if severity == "blockers" else 0.5 < found["power"]["chance"] < 0.8, found["power"]["chance"])
                self.assertAlmostEqual(found["power"]["chance"], power.real_chance(float(effect), 3.05, 38, found["power"]["tries"], float(Decimal(limit) - cost)))

    def test_the_chance_rests_on_the_spread_that_the_training_data_shows(self):
        """A plan can state too small a spread, and then the chance would look good."""
        self.prepared(plan={"variability": "1.0"})
        found = self.check()["power"]
        output = self.op("show", run=self.at.training)["output"]
        spread = stdev(float(value) for value in output["by_event"].values())
        self.assertGreater(spread, 2.5)
        self.assertEqual(found["source"], "training")
        self.assertAlmostEqual(found["chance"], power.real_chance(1.0, spread, found["observations"], found["tries"]), 2)

    def test_of_several_files_the_least_protected_one_counts(self):
        """One file that anybody can open is enough to read the holdout."""
        kept = {"one": {"enforced": True, "stage": "open", "statement": "Another account keeps it."}, "two": {"enforced": False, "stage": "open", "statement": "The holdout was not technically enforced: two."}}
        self.prepared()
        with patch.object(readiness, "_kept", return_value=kept):
            found = self.check()
            self.assertIn("**Who could have read the holdout** · " + kept["two"]["statement"], found["screen"])
            self.op("freeze-training", run=self.at.training, readiness_sha256=found["readiness_sha256"], person=PERSON)
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["run_id"]
        self.assertEqual(self.op("show", run=held)["opening"]["custody"], kept["two"]["statement"])
        graded = validation.grade(self.state, held)
        self.assertEqual((graded["custody"]["enforced"], kept["two"]["statement"] in graded["statement"]), (False, True))

    def test_only_a_held_out_result_that_met_its_criteria_is_promising(self):
        self.opened()
        with self.assertRaisesRegex(ValueError, "exploratory, so it is an idea"):
            self.conclude(self.at.training, "promising")
        self.assertEqual(self.conclude(self.at.holdout, "promising")["conclusion"], "promising")
        self.setUp()
        base, rows, later = study_of("event")
        self.opened(rows=[{**row, "return_after": str(float(row["return_after"]) - 1.2)} if row["date"] > CUTOFFS["event"] else row for row in rows])
        self.assertEqual(validation.grade(self.state, self.at.holdout)["grade"], "historical_holdout")
        with self.assertRaisesRegex(ValueError, "cannot be called promising") as caught:
            self.conclude(self.at.holdout, "promising")
        self.assertEqual(caught.exception.code, "not_promising")
        self.assertEqual(self.conclude(self.at.holdout, "unsupported")["conclusion"], "unsupported")
        self.assertIn("only that the calculation ran", self.op("show", run=self.at.holdout)["eval_meaning"])

    def overruled(self):
        self.disagree()
        blind.resolve(self.state, self.at.training, "accept_primary", "Ana", "The other program read one row twice.")

    def test_the_hash_of_another_study_opens_nothing(self):
        self.prepared()
        self.refused("readiness_stale", readiness_sha256="0" * 64, person=PERSON)

    def test_the_file_changes_between_the_check_and_the_opening(self):
        self.prepared()
        read = self.check()["readiness_sha256"]
        content = (self.root / "one.csv").read_bytes()
        (self.root / "one.csv").write_bytes(content + content.splitlines(True)[-1])
        self.assertIn("still sealed", self.refused("dataset_unavailable", readiness_sha256=read, person=PERSON))

    def test_the_long_checks_do_not_hold_the_journal(self):
        """Other work goes on while they are calculated."""
        self.prepared()
        found, run, free = self.check(), checks.run, []

        def watched(*args, **kwargs):
            with closing(sqlite3.connect(self.state / "journal.sqlite3", timeout=0, isolation_level=None)) as other:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
            free.append(True)
            return run(*args, **kwargs)
        with patch.object(checks, "run", watched):
            self.op("freeze-training", run=self.at.training, readiness_sha256=found["readiness_sha256"], person=PERSON)
        self.assertEqual(free, [True])

    def test_repeating_a_finished_opening_changes_nothing(self):
        self.opened()
        before = dump(self.state)
        again = self.op("freeze-training", run=self.at.training, readiness_sha256="0" * 64, person="Somebody else")
        self.assertEqual(again["opening"], self.at.receipt["opening"])
        self.assertEqual(dump(self.state), before)
        with self.assertRaisesRegex(ValueError, "nothing can be added to what was known before"):
            self.told()

    def test_two_people_open_it_at_once(self):
        """Both answers name the same opening, and it is recorded once."""
        self.prepared()
        given = {"run": self.at.training, "readiness_sha256": self.check()["readiness_sha256"]}
        code = ("import sys, json, time; from pathlib import Path; from kit import engine; Path(sys.argv[1]).touch()\n"
                "while not Path(sys.argv[2]).exists(): time.sleep(0.001)\n"
                "print(json.dumps(engine.operate(sys.argv[3], 'freeze-training', **json.loads(sys.argv[4]))['opening']))")
        marks, go = [self.root / f"mark-{number}" for number in range(2)], self.root / "go"
        started = [subprocess.Popen([sys.executable, "-B", "-c", code, str(mark), str(go), str(self.state), json.dumps({**given, "person": person})], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for mark, person in zip(marks, ("Ana", "Ben"))]
        while not all(mark.exists() for mark in marks) and all(process.poll() is None for process in started):
            pass
        go.touch()
        answers = [process.communicate(timeout=90) for process in started]
        self.assertEqual([process.returncode for process in started], [0, 0], answers)
        first, second = (json.loads(out) for out, _ in answers)
        self.assertEqual(first, second)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opening'"), [(1,)])
        self.assertEqual(self.refusals(), [])

    def test_an_opening_that_fails_half_way_leaves_nothing(self):
        self.prepared()
        read = self.check()["readiness_sha256"]
        with patch.object(readiness._Decision, "accepts", side_effect=sqlite3.OperationalError("planted")), self.assertRaises(sqlite3.OperationalError):
            self.op("freeze-training", run=self.at.training, readiness_sha256=read, person=PERSON)
        self.assertEqual((self.journal("SELECT COUNT(*) FROM dataset_freezes"), self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opening'"), self.journal("SELECT COUNT(*) FROM dataset_partitions")),
                         ([(0,)], [(0,)], [(1,)]))
        self.op("freeze-training", run=self.at.training, readiness_sha256=read, person=PERSON)

    def test_a_register_that_goes_away_during_the_opening(self):
        """Even an estimate opens nothing that no register can record."""
        self.prepared(plan={"claim": "estimate"})
        found = self.check()
        with patch.object(datasets, "compare", return_value={"checked_against": "nothing", "holdout_freshness": "unknown", "note": "The register cannot be read."}):
            self.refused("register_unavailable", readiness_sha256=found["readiness_sha256"], person=PERSON)

    def test_a_holdout_that_only_its_rows_show_to_be_used(self):
        """Another file with the same events. The check compares digests of the rows and says it before anybody decides."""
        self.opened()
        rows = [{**row, "note": "copied"} for row in self.at.rows]
        self.state = self.root / "another"
        self.prepared(rows=rows, name="copy")
        found = self.shut("holdout_used", given=self.check()["readiness_sha256"])
        self.assertEqual(found["highest_grade"]["holdout"], "exploratory")
        self.assertIn("not shown to be new", found["screen"])
        self.hidden(found["screen"])
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_partitions"), [(1,)])

    def test_rows_that_are_used_after_the_check(self):
        """The comparison inside the opening decides, and nothing of the rows is kept."""
        self.opened()
        self.state = self.root / "another"
        self.prepared(rows=[{**row, "note": "copied"} for row in self.at.rows], name="copy")
        with patch.object(readiness, "_about_looks", return_value=()):
            found = self.refused("holdout_used", readiness_sha256=self.check()["readiness_sha256"], person=PERSON)
        self.assertIn("not shown to be new", found)
        self.hidden(found)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_partitions"), [(1,)])


class Accepted(Gate):
    """An open warning keeps the holdout shut until the person accepts it. Only exactly the open ones count, and an assistant may not fill them in."""

    BOTH = ["independent_calculation_missing", "texts_not_attached"]

    def warned(self):
        """A study with two open warnings and no blocker."""
        self.trained(plan={"claim": "estimate"})
        self.told(texts=None)
        found = self.check()
        self.assertEqual((found["ready"], sorted(self.codes(found, "warnings"))), (True, self.BOTH))
        return found

    def refuse(self, *codes, **given):
        """The holdout stays shut, one entry says why, and nothing else is written. Returns the last finding."""
        before = dump(self.state)
        with self.assertRaises(readiness.Refused) as caught:
            engine.operate(self.state, "freeze-training", run=self.at.training, **given)
        self.assertEqual([item["code"] for item in caught.exception.findings], list(codes), str(caught.exception))
        after = dump(self.state)
        *earlier, refusal = after["journal.sqlite3:events"]
        self.assertEqual({**after, "journal.sqlite3:events": earlier}, before)
        details = json.loads(refusal[4])
        self.assertEqual((refusal[3], details["codes"], details["accepted_warnings"]), ("opening_refused", list(codes), sorted(set(given.get("accepted_warnings") or ()))))
        return caught.exception.findings[-1], str(caught.exception)

    def test_only_exactly_the_open_warnings_open_the_holdout(self):
        found = self.warned()
        read = {"readiness_sha256": found["readiness_sha256"], "person": PERSON}
        for given in (None, [], self.BOTH[:1], self.BOTH[1:], [*self.BOTH, "register_not_shared"], [*self.BOTH, "all"], ["all"], [code.upper() for code in self.BOTH]):
            with self.subTest(given):
                item, said = self.refuse("warnings_open", **read, **({} if given is None else {"accepted_warnings": given}))
                self.assertEqual(item["evidence"], {"open": self.BOTH, "given": sorted(given or [])})
                for warning in found["warnings"]:  # Each one with its text, not only its code.
                    self.assertIn(f"`{warning['code']}`: {warning['statement']}", said)
                self.assertTrue(said.startswith("The holdout is still sealed."), said)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
        opened = self.op("freeze-training", run=self.at.training, **read, accepted_warnings=[*reversed(self.BOTH), self.BOTH[0]])  # The order means nothing.
        self.assertEqual(opened["opening"]["accepted_warnings"], self.BOTH)
        self.assertEqual(self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["status"], "ok")

    def test_an_invented_warning_opens_nothing_where_none_is_open(self):
        self.prepared()
        read = {"readiness_sha256": self.check()["readiness_sha256"], "person": PERSON}
        item, _ = self.refuse("warnings_open", **read, accepted_warnings=["texts_not_attached"])
        self.assertIn("The list also names what is no open warning: texts_not_attached.", item["statement"])
        self.op("freeze-training", run=self.at.training, **read, accepted_warnings=[])

    def test_what_is_no_list_of_codes_is_refused(self):
        found = self.warned()
        before = dump(self.state)
        for given in ("texts_not_attached", True, 7, {"texts_not_attached": True}, [7], [None], [self.BOTH]):
            with self.subTest(given), self.assertRaisesRegex(ValueError, "as a list with the codes") as caught:
                engine.operate(self.state, "freeze-training", run=self.at.training, **{**decided(found), "accepted_warnings": given})
            self.assertEqual(caught.exception.code, "warnings_open")
        self.assertEqual(dump(self.state), before)

    def test_accepting_belongs_to_what_was_read(self):
        """A warning that came or went since makes the whole decision old. The codes of then are not those of now."""
        read = decided(self.warned())
        self.told(entries=None)  # The texts are there now.
        self.refuse("readiness_stale", **read)
        now = self.check()
        self.assertEqual(self.codes(now, "warnings"), self.BOTH[:1])
        self.refuse("warnings_open", **{**read, "readiness_sha256": now["readiness_sha256"]})
        with patch.dict(os.environ):
            del os.environ["JARVIS_EXPOSURE_FILE"]
            # A disconnected, previously bound history is a blocker even when
            # the operator supplies a new digest and accepts all warnings.
            self.refuse("evidence_not_verified", "register_unavailable", **decided(now))
            self.refuse("evidence_not_verified", "register_unavailable",
                        **{**decided(now), "readiness_sha256": self.check()["readiness_sha256"]})
        self.op("freeze-training", run=self.at.training, **decided(self.check()))

    def test_accepting_is_part_of_the_one_decision(self):
        """Without a name or the hash nobody has decided, and the refusal says at once what is open."""
        given = decided(self.warned())
        for left in ("person", "readiness_sha256"):
            self.refuse("decision_missing", **{name: value for name, value in given.items() if name != left})
        self.refuse("decision_missing", "warnings_open")

    def test_a_blocker_cannot_be_accepted(self):
        self.trained()
        self.told()
        self.refuse("independent_calculation_missing", readiness_sha256=self.check()["readiness_sha256"], person=PERSON, accepted_warnings=["independent_calculation_missing"])

    def test_the_screen_asks_and_the_record_says_who_accepted(self):
        found = self.warned()
        asked = f"Whether you accept these 2 warnings: {', '.join(self.BOTH)}. The holdout stays shut unless you accept every one. And whether to open the holdout."
        self.assertEqual(found["screen"].count(asked), 1)
        self.assertIn("Never answer that for them", found["next_action"])
        self.op("freeze-training", run=self.at.training, **decided(found, "Lea Brandt"))
        details = json.loads(self.journal("SELECT details FROM events WHERE kind='holdout_opening'")[0][0])
        self.assertEqual((details["person"], details["accepted_warnings"], [item["code"] for item in details["findings"]]), ("Lea Brandt", self.BOTH, self.codes(found, "warnings")))
        self.assertIn(f"by Lea Brandt, who accepted these 2 warnings: {', '.join(self.BOTH)}.", self.check()["screen"])
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        shown = engine.operate(self.state, "show", run=held["run_id"])["opening"]
        self.assertEqual((shown["person"], shown["accepted_warnings"]), ("Lea Brandt", self.BOTH))

    def test_a_record_that_accepts_something_else_is_damaged(self):
        for change in ("json_remove(details, '$.accepted_warnings')", "json_set(details, '$.accepted_warnings', json('[]'))", "json_set(details, '$.accepted_warnings[1]', 'register_not_shared')"):
            with self.subTest(change):
                self.setUp()
                found = self.warned()
                self.op("freeze-training", run=self.at.training, **decided(found))
                for name, in self.journal("SELECT name FROM sqlite_master WHERE type='trigger'"):
                    self.journal(f'DROP TRIGGER "{name}"')
                self.journal(f"UPDATE events SET details={change} WHERE kind='holdout_opening'")
                with self.assertRaisesRegex(ValueError, "record of the opening of this holdout is damaged"):
                    self.check()


class Renewed(Gate):
    """A file whose holdout nobody opened can be given another cutoff, or stay whole for a confirmation, under a new ID."""

    def again(self, through, name="again"):
        self.enter(name, self.at.rows, replaces="one")
        return self.op("split-dataset", dataset_id=name, training_through=through, date_column="date")

    def test_a_look_into_the_holdout_moves_its_start(self):
        self.trained()
        self.told(entries=[*LOG, {**LOG[0], "what": "A chart", "rows_through": "2014-12-31"}])
        said, = [item["fix"] for item in self.check()["blockers"] if item["code"] == "earlier_look"]
        self.assertIn("2014-12-31", said)
        self.assertIn(said, self.check()["next_action"])  # Everything else would have to be done again on the new file.
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.op("split-dataset", dataset_id="one", training_through="2014-12-31", date_column="date")
        found = self.again("2014-12-31")
        self.assertGreater(min(row["date"] for row in self.at.rows if row["date"] > found["rule"]["training_through"]), "2014-12-31")
        with self.assertRaisesRegex(ValueError, "keeps one split"):  # Rows that are training rows now are no holdout again.
            self.again("2014-06-30", "earlier")

    def test_an_opened_holdout_keeps_its_cutoff(self):
        self.opened()
        with self.assertRaisesRegex(ValueError, "while nobody opened a holdout"):
            self.again("2014-12-31")

    def test_only_one_of_two_cutoffs_can_be_opened(self):
        self.prepared()
        self.again("2014-12-31")
        self.op("freeze-training", run=self.at.training, readiness_sha256=self.check()["readiness_sha256"], person=PERSON)
        journal = Journal(self.state)
        try:
            self.assertEqual(datasets.frozen_alias(journal, datasets.registry(engine.ROOT), "again", {}), "one")
        finally:
            journal.db.close()

    def test_later_data_that_was_split_by_mistake(self):
        self.opened()
        self.later()
        self.op("split-dataset", dataset_id="later", training_through="2018-12-31", date_column="date")
        found = readiness.confirmation(self.state, self.at.order, "later")
        self.assertEqual(self.codes(found), ["dataset_used"])
        self.assertIn("under a new ID with replaces later", found["blockers"][0]["fix"])
        self.assertIn("do not split it", self.enter("whole", self.at.later, replaces="later")["next_action"])
        self.assertEqual(self.codes(readiness.confirmation(self.state, self.at.order, "whole")), [])
        self.assertEqual(self.conclude(self.confirm("whole")["run_id"])["conclusion"], "validated")

    def test_later_data_that_a_study_was_given_stays_used(self):
        self.opened()
        self.later()
        self.op("split-dataset", dataset_id="later", training_through="2018-12-31", date_column="date")
        self.op("study", parent=self.order_for_later(), dataset_id="later")
        found = readiness.confirmation(self.state, self.at.order, "later")
        self.assertIn("Register data that nobody has used", found["blockers"][0]["fix"])
        self.enter("whole", self.at.later, replaces="later")
        self.assertIn("holdout_used", self.codes(readiness.confirmation(self.state, self.at.order, "whole")))

    def order_for_later(self):
        """The same idea with another cutoff, approved."""
        base, rows, later = study_of("event")
        brief = readiness_support.whole("event", base, rows, request={"question": "Is there a drift after good news in quiet weeks?", "hypothesis": "Quiet weeks show more."})
        brief["specification"] = {**brief["specification"], "splits": {**brief["specification"]["splits"], "training_through": "2018-12-31"}}
        draft = self.op("framing", request=brief, operation_id="second", topic="equity-events")
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=PERSON)
        return self.op("order", parent=approved["run_id"])["run_id"]


class Looks(Gate):
    """What was seen in another way than by a study of this very file."""

    def searched(self, rows, through, name="wide", state=None):
        """A research job on these rows, with one formula. Returns its ID."""
        state = state or self.state
        state.mkdir(exist_ok=True)
        self.register(name, rows, asset_class="equities")
        engine.operate(state, "split-dataset", dataset_id=name, training_through=through, date_column="exit_date")
        method = {key: value for key, value in study_of("portfolio")[0]["analysis_method"].items() if key not in ("score", "implementation_sha256")}
        with patch.dict(os.environ, {identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab"}):
            jobs = lab.Lab(state)
            job, _, _ = jobs.start("start", "Find a score", 3, study={"dataset_id": name, "method": {**method, "score_inputs": ["score"]}})
            jobs.propose("first", job.id, "High scores do better", "$score")
            jobs.control("stop", job.id, "stop")
        return job.id

    def test_a_search_saw_the_holdout_in_another_file(self):
        rows = study_of("portfolio")[1]
        self.searched([row for row in rows if row["decision_date"] >= "2004-01-01"][:-20], "2014-06-30")
        self.prepared("portfolio")
        self.assertIn("holdout_used", self.codes(self.check()))

    def test_a_search_in_another_folder_saw_the_later_data(self):
        _, rows, later = study_of("portfolio")
        ends = sorted({row["exit_date"] for row in later})
        self.searched([row for row in [*rows, *later] if row["exit_date"] <= CUTOFFS["portfolio"] or row in later], ends[-3], state=self.root / "other")
        self.opened("portfolio")
        self.assertEqual(self.codes(readiness.confirmation(self.state, self.at.order, self.later())), ["holdout_used"])

    def test_a_search_on_the_training_part_leaves_the_holdout_new(self):
        rows = study_of("portfolio")[1]
        job = self.searched(rows, CUTOFFS["portfolio"])
        with closing(sqlite3.connect(os.environ["JARVIS_EXPOSURE_FILE"])) as register:
            self.assertEqual(register.execute("SELECT look, role FROM looks").fetchall(), [(exposure._key("look", "search:" + job), "training")])
        approved = self.approved("portfolio", plan={"search": {"job_id": job, "attempt": 1}})
        run_id = self.at.training = self.op("study", parent=self.op("order", parent=approved["run_id"])["run_id"], dataset_id="wide")["run_id"]
        self.assertEqual([gap for gap in attempts.known(self.state, run_id)["gaps"] if gap["kind"].startswith("looks")], [])
        self.assertNotIn("holdout_used", self.codes(self.check()) + self.codes(self.check(), "warnings"))

    def test_no_search_without_the_register(self):
        blocked = self.root / "no-register"
        blocked.mkdir()
        with patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(blocked)}), self.assertRaisesRegex(lab.LabError, "given no number"):
            self.searched(study_of("portfolio")[1], CUTOFFS["portfolio"])
        self.assertEqual(list((self.state / "research").glob("*/*-*")), [])

    def test_the_same_file_with_other_names_of_the_instruments(self):
        """Each row has two numbers, too few to recognise it alone. The whole file is recognised."""
        self.opened("prediction")
        self.state = self.root / "another"
        self.prepared("prediction", rows=[{**row, "instrument": row["instrument"] + " US Equity"} for row in self.at.rows], name="renamed")
        found = self.shut("holdout_used")
        self.assertIn("may be the same", found["screen"])




class EarlierWork(Gate):
    """The log and the statements about the time before the brief."""

    def test_what_is_no_log_is_refused(self):
        self.trained()
        entry = {"at": "2016-01-01", "what": "Looked", "rows_through": None, "result_seen": False, "design": None}
        for wrong, words in ((({}), "Nothing was given"), ({"entries": []}, "Nothing was given"), ({"entries": "text"}, "as lists"), ({"entries": [entry | {"result_seen": "no"}]}, "."),
                             ({"entries": [entry | {"note": "x"}]}, "fields that nobody reads: note"), ({"entries": [entry | {"what": "  "}]}, "needs a text"), ({"entries": [entry | {"at": "2016-13-01"}]}, "."),
                             ({"entries": [entry | {"rows_through": "20160101"}]}, "."), ({"entries": [entry | {"design": 7}]}, "design is a text or null"), ({"entries": [entry] * 2001}, "more than 2000"),
                             ({"texts": [""]}, "as the person read them"), ({"texts": ["x"] * 201}, "at most 200"), ({"cost_basis": " "}, "costs are based on"), ({"nothing_to_add": 1}, "true or false"),
                             ({"nothing_to_add": True}, "name of the person"), ({"nothing_to_add": True, "person": "Ana", "entries": [entry]}, "together with nothing_to_add")):
            with self.subTest(wrong if len(str(wrong)) < 200 else words), self.assertRaisesRegex(ValueError, words):
                readiness.attach_log(self.state, self.at.training, **wrong)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='earlier_work'"), [(0,)])
        with self.assertRaises((ValueError, KeyError)):
            readiness.attach_log(self.state, "f" * 32, entries=[entry])
        with self.assertRaisesRegex(ValueError, "successful training study"):
            readiness.attach_log(self.state, self.at.order, entries=[entry])

    def test_the_statement_carries_the_name_into_the_report(self):
        agree(self.state, self.trained())
        said = readiness.attach_log(self.state, self.at.training, nothing_to_add=True, person="Lea Brandt", cost_basis=BASIS["event"])
        self.assertRegex(said["statement"], r"Lea Brandt stated on 20\d\d-\d\d-\d\d that there is nothing to add about earlier work")
        found = self.check()
        self.assertEqual((found["ready"], self.codes(found, "warnings")), (True, []))
        self.assertIn("Lea Brandt stated on", found["screen"])
        self.op("freeze-training", run=self.at.training, readiness_sha256=found["readiness_sha256"], person=PERSON)
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        shown = engine.operate(self.state, "show", run=held["run_id"])
        self.assertIn("Lea Brandt stated on", json.dumps(shown["opening"]))

    def test_a_later_log_never_removes_an_entry(self):
        self.prepared(plan={"attempts_elsewhere": {"count": 1, "note": "One notebook."}})
        seen = {"at": "2016-11-17T09:00:00Z", "what": "Ran it in a notebook", "rows_through": "2015-01-31", "result_seen": True, "design": None}
        self.assertEqual(self.told(entries=[seen])["log_entries"], 2)
        self.shut("earlier_look")
        self.assertNotIn("…", self.check()["screen"].partition("**Keeps the holdout shut**")[2])
        self.told(entries=LOG)
        self.shut("earlier_look")
        self.told(entries=[{**seen, "rows_through": "2013-01-31"}])  # A correction counts, and the person reads both versions.
        found = self.check()
        self.assertEqual((found["ready"], self.codes(found, "warnings")), (False, ["earlier_work_changed"]))
        self.assertIn("earlier_look", self.codes(found))
        self.assertEqual(self.codes(found, "notes"), ["not_countable"])
        self.assertNotIn("…", found["screen"].partition("**Keeps the holdout shut**")[2], "the person has to read each finding to its end")
        self.assertEqual([item["rows_through"] for item in found["warnings"][0]["evidence"]["changed"][0].values()], ["2015-01-31", "2013-01-31"])

    def test_the_reviewer_gets_the_log_that_was_attached(self):
        self.trained()
        self.assertIsNone(readiness.review_packet(self.state, self.at.training)["log"], "nobody was asked")
        readiness.attach_log(self.state, self.at.training, nothing_to_add=True, person=PERSON)
        self.assertEqual(readiness.review_packet(self.state, self.at.training)["log"], [])
        self.told()
        packet = readiness.review_packet(self.state, self.at.training)
        self.assertEqual(packet["log"], LOG)
        self.told(entries=[{**LOG[0], "what": "Read the first ten rows"}])  # The answer is about the packet as it was given out.
        objections.submit(self.state, {"packet_id": packet["packet_id"], "prepared_by": "Fresh reviewer", "objections": []})
        with self.assertRaisesRegex(ValueError, "successful training study"):
            readiness.review_packet(self.state, self.at.order)

    def test_training_again_asks_again_and_forgets_nothing(self):
        self.prepared()
        self.told(entries=[{"at": "2016-11-17T09:00:00Z", "what": "Ran it in a notebook", "rows_through": None, "result_seen": True, "design": None}])
        self.at.training = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        agree(self.state, self.at.training)
        found = self.shut("earlier_work_not_stated", "earlier_look", "unreported_attempts")
        self.assertIn("for this training run", found["blockers"][0]["statement"])

    def test_a_damaged_log_stops_everything(self):
        self.prepared()
        self.journal("DROP TRIGGER IF EXISTS events_no_update")
        for name, in self.journal("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='events'"):
            self.journal(f'DROP TRIGGER "{name}"')
        self.journal("UPDATE events SET details='{\"log\": 7}' WHERE kind='earlier_work'")
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            self.check()
        with self.assertRaises(ValueError):
            self.op("freeze-training", run=self.at.training, readiness_sha256="0" * 64, person=PERSON)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])

    def test_a_secret_is_not_stored(self):
        self.trained()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-made-up-0123456789abcdef"}), self.assertRaisesRegex(ValueError, "configured secret"):
            self.told(texts=["The key is sk-made-up-0123456789abcdef."])


class Custodian(Gate):
    """The held-out rows lie with a custodian. The second decision writes the request, and only the released rows open the holdout."""

    def divided(self, change=lambda row: row, plan=None, every=()):
        """A study up to the second calculation, on a file that a custodian divided. ``change`` edits its last row, and ``every`` copies a column in each."""
        approved = self.approved(plan=plan)
        self.at.rows = [{**row, **{new: row[old] for new, old in dict(every).items()}} for row in self.at.rows]
        self.at.rows[-1] = change(self.at.rows[-1])
        for name in ("vault", "inbox", "incoming"):
            (self.root / name).mkdir()
        (self.root / "vault" / "signers").write_text("holdout " + (custodian.KEYS / "person.pub").read_text(encoding="ascii"), encoding="ascii")
        (self.root / "incoming" / "one.csv").write_bytes(csv_bytes(self.at.rows))
        made = custody.split_file(self.root / "incoming" / "one.csv", "date", CUTOFFS["event"], self.root / "vault", inbox=self.root / "inbox")
        self.at.order = self.op("order", parent=approved["run_id"])["run_id"]
        self.entries["one"] = {"kind": "observations", "path": made["training_path"], "source": "Test panel", "version": "1", "asset_class": "equities",
                               "sha256": made["receipt"]["training"]["file_sha256"], "custody": made["receipt_sha256"]}
        (self.root / "registry.json").write_text(json.dumps(self.entries), encoding="utf-8")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        self.at.training = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        self.told()
        agree(self.state, self.at.training)
        return made

    def test_rows_that_would_stop_the_calculation_are_refused_after_the_release(self):
        """Nobody here can try them before. They are tried when they arrive, and nothing records them as used."""
        made = self.divided(lambda row: {**row, "return_after": ""})
        given = {"run": self.at.training, "person": PERSON}
        with self.assertRaises(readiness.Refused):
            engine.operate(self.state, "freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"])
        request = self.root / "inbox" / f"{made['receipt']['custody_id']}.freeze.json"
        custodian.CustodyCase.sign(self, request)
        custody.release(made["receipt_path"], request, self.root / "inbox")
        with self.assertRaisesRegex(readiness.Refused, "would stop on this holdout") as caught:
            engine.operate(self.state, "freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"])
        self.assertEqual([item["code"] for item in caught.exception.findings], ["values_missing"])
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_partitions"), [(1,)])
        with closing(sqlite3.connect(os.environ["JARVIS_EXPOSURE_FILE"])) as register:
            self.assertEqual(register.execute("SELECT role FROM looks").fetchall(), [("training",)])

    def test_a_warning_that_only_the_released_rows_show_has_to_be_accepted_too(self):
        """The check cannot see it, so the person accepts what they read. The opening then names what the rows show, and asks for that as well."""
        made = self.divided()
        given = {"run": self.at.training, "person": PERSON}
        request = self.root / "inbox" / f"{made['receipt']['custody_id']}.freeze.json"
        with self.assertRaisesRegex(readiness.Refused, "no open warning: values_missing"):  # Nobody can know it yet, so nobody can accept it.
            engine.operate(self.state, "freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"], accepted_warnings=["values_missing"])
        self.assertFalse(request.exists())
        with self.assertRaises(readiness.Refused):
            engine.operate(self.state, "freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"])
        custodian.CustodyCase.sign(self, request)
        custody.release(made["receipt_path"], request, self.root / "inbox")
        late = {"code": "values_missing", "severity": "warning", "statement": "2 rows have no volume.", "fix": "Correct the file.", "evidence": {}}
        with patch.object(readiness, "_gaps", side_effect=lambda rows, trained, order: iter([late])):
            found = self.check()
            self.assertEqual((found["ready"], found["warnings"]), (True, []))
            given["readiness_sha256"] = found["readiness_sha256"]
            for codes in (None, ["texts_not_attached"], ["values_missing", "texts_not_attached"]):
                with self.subTest(codes), self.assertRaisesRegex(readiness.Refused, "`values_missing`: 2 rows have no volume.") as caught:
                    engine.operate(self.state, "freeze-training", **given, accepted_warnings=codes)
                self.assertEqual([item["code"] for item in caught.exception.findings], ["warnings_open"])
                self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_partitions"), [(1,)])
            opened = self.op("freeze-training", **given, accepted_warnings=["values_missing"])
        self.assertEqual((opened["opening"]["accepted_warnings"], [item["statement"] for item in opened["opening"]["warnings"]]), (["values_missing"], ["2 rows have no volume."]))
        self.assertEqual(self.check()["stage"], "open")

    def test_what_makes_released_rows_worthless_is_said_before_an_estimate_uses_them(self):
        """An estimate may open a used holdout or one that is not over, but only if the person knows it. Here only the released rows show it."""
        def used():
            return patch.object(datasets, "compare", return_value={"checked_against": "shared register", "holdout_freshness": "repeated", "note": "Another study had these rows."})
        for code, words, change, seen in (("dates_not_over", "lie on or after today", {"signal_date": "2999-01-01"}, contextlib.nullcontext), ("dates_unreadable", "a date that cannot be read", {"signal_date": "soon"}, contextlib.nullcontext),
                                          ("holdout_used", "Another study had these rows.", {}, used)):
            with self.subTest(code):
                self.setUp()
                made = self.divided(lambda row: {**row, **change}, plan={"claim": "estimate"}, every={"signal_date": "decision_date"} if change else {})
                given = {"run": self.at.training, "person": PERSON}
                with self.assertRaises(readiness.Refused):
                    engine.operate(self.state, "freeze-training", **given, readiness_sha256=self.check()["readiness_sha256"])
                request = self.root / "inbox" / f"{made['receipt']['custody_id']}.freeze.json"
                custodian.CustodyCase.sign(self, request)
                custody.release(made["receipt_path"], request, self.root / "inbox")
                found = self.check()
                self.assertEqual((found["ready"], found["warnings"]), (True, []))
                given["readiness_sha256"] = found["readiness_sha256"]
                with seen():
                    with self.assertRaisesRegex(readiness.Refused, words) as caught:
                        engine.operate(self.state, "freeze-training", **given)
                    self.assertEqual(caught.exception.findings[0]["evidence"], {"open": [code], "given": []})
                    self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_partitions"), [(1,)])
                    self.assertEqual(self.op("freeze-training", **given, accepted_warnings=[code])["opening"]["accepted_warnings"], [code])

    def test_the_rows_come_from_the_custodian_after_the_decision(self):
        made = self.divided()
        found = self.check()
        self.assertEqual((found["ready"], found["custody"]["one"]["stage"], found["custody"]["one"]["enforced"]), (True, "sealed", False), found["blockers"])
        self.assertIn("the first freeze only writes the request", found["next_action"])

        given = {"run": self.at.training, "readiness_sha256": found["readiness_sha256"], "person": PERSON}
        with patch.object(custody, "custody_rows", return_value=csv_bytes(self.at.rows[:5])):  # Whoever hands them out, they are compared with the split.
            with self.assertRaisesRegex(ValueError, "not the recorded holdout"):
                engine.operate(self.state, "freeze-training", **given)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
        with self.assertRaises(readiness.Refused) as caught:
            engine.operate(self.state, "freeze-training", **given)
        self.assertEqual([item["code"] for item in caught.exception.findings], ["waiting_for_custodian"])
        self.assertEqual((self.refusals()[-1]["codes"], self.journal("SELECT COUNT(*) FROM dataset_freezes")), (["waiting_for_custodian"], [(0,)]))
        self.hidden(str(caught.exception))
        request = self.root / "inbox" / f"{made['receipt']['custody_id']}.freeze.json"
        asked = json.loads(request.read_text(encoding="utf-8"))
        self.assertEqual((asked["requested_by"], asked["freeze"]["design_sha256"], asked["freeze"]["training_run_id"]), (PERSON, found["design_sha256"], self.at.training))

        custodian.CustodyCase.sign(self, request)
        custody.release(made["receipt_path"], request, self.root / "inbox")
        with self.assertRaisesRegex(readiness.Refused, "Something changed since the person read the check"):  # Who can read the rows is part of what was read.
            engine.operate(self.state, "freeze-training", **given)
        found = self.check()
        self.assertEqual((found["ready"], found["custody"]["one"]["stage"]), (True, "released"))
        self.assertEqual(self.op("freeze-training", **{**given, "readiness_sha256": found["readiness_sha256"]})["exposure"]["holdout_freshness"], "fresh")
        held = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")
        self.assertEqual(held["output"]["n"], found["holdout_observations"])
        db = Journal(self.state)
        self.addCleanup(db.db.close)
        stored = readiness.opening(db, self.at.training)
        self.assertEqual(stored["custody"]["one"]["stage"], "released")
        Path(f"{made['training_path']}.custody.json").unlink()  # The report goes on saying what was true when it was opened.
        self.assertEqual(readiness.shown(db, db.get(held["run_id"]))["custody"], stored["custody"]["one"]["statement"])
        self.assertEqual(validation._custody(db, db.get(held["run_id"])), stored["custody"]["one"])
        db.db.close()

    def test_a_receipt_that_is_gone_stops_the_opening(self):
        self.prepared()
        with patch.object(custody, "status", return_value={"enforced": False, "stage": "unknown", "statement": "Its custody cannot be shown."}):
            self.assertIn("Put the custody receipt back", self.shut("custody_unknown")["screen"])


class Afterwards(Gate):
    """What was said at the opening stays with the result."""

    def test_confirmation_needs_the_original_result_and_training_evidence(self):
        self.opened()
        self.later()
        later = self.confirm()["run_id"]
        self.assertEqual(self.conclude(later)["conclusion"], "validated")
        self.no_triggers()
        for changed in (later, self.at.training):
            with self.subTest(changed=changed):
                original = self.journal("SELECT output FROM runs WHERE id=?", (changed,))[0][0]
                self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (changed,))
                found = engine.operate(self.state, "show", run=later)["grade"]
                self.assertEqual(found["grade"], "exploratory")
                self.assertNotIn("answer", found)
                self.assertIn("evidence", found["statement"])
                self.assertNotEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["conclusion"], "validated")
                self.journal("UPDATE runs SET output=? WHERE id=?", (original, changed))
                self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")

    def test_a_changed_number_has_no_answer_under_any_grade(self):
        """The evidence was compared only while the grade was "confirmed", so a changed holdout result read "the answer is clear"."""
        self.opened()
        self.no_triggers()
        intact = validation.shown(self.state, self.at.holdout)
        self.assertEqual((intact["grade"], intact["answer"]["clear"]), ("historical_holdout", True))
        import server
        with patch.object(server, "state_dir", return_value=self.state):
            for changed in (self.at.holdout, self.at.training):
                original = self.output_of(changed)
                self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (changed,))
                for shown in (engine.operate(self.state, "show", run=self.at.holdout), server.jarvis_get_run(self.at.holdout)):
                    with self.subTest("the training record" if changed == self.at.training else "the result"):
                        self.assertEqual(shown["grade"]["grade"], "exploratory")
                        self.assertNotIn("answer", shown["grade"])
                        self.assertIn("cannot be verified against the original records", shown["grade"]["statement"])
                with self.assertRaisesRegex(ValueError, "cannot be verified"):
                    validation.require_promising(self.state, self.at.holdout)
                self.journal("UPDATE runs SET output=? WHERE id=?", (original, changed))
                self.assertEqual(validation.shown(self.state, self.at.holdout), intact)

    def test_a_lost_or_damaged_index_entry_takes_no_answer(self):
        """The index is built from the studies, so a damaged entry says nothing against one whose receipt agrees. A whole one that holds another result does."""
        self.opened()
        self.no_triggers()
        intact, original = validation.shown(self.state, self.at.holdout), self.output_of(self.at.holdout)
        for change in ("UPDATE outcome_index SET snapshot=snapshot||' '", "DELETE FROM outcome_index"):
            with self.subTest(change):
                self.journal(change)
                self.assertEqual(validation.shown(self.state, self.at.holdout), intact)
                self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (self.at.holdout,))
                self.assertNotIn("answer", validation.shown(self.state, self.at.holdout))
                self.journal("UPDATE runs SET output=? WHERE id=?", (original, self.at.holdout))

    def test_a_number_that_was_changed_with_its_receipt(self):
        self.opened()
        self.no_triggers()
        for who in (self.at.holdout, self.at.training):
            with self.subTest(who):
                original = self.output_of(who)
                self.journal("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (who,))
                db = Journal.reader(self.state)
                source = outcomes._sources(db, db.get(who))[1]
                receipt = db.db.execute("SELECT source_sha256 FROM outcome_receipts WHERE run_id=?", (who,)).fetchone()[0]
                db.db.close()
                self.journal("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (source, who))
                self.assertNotIn("answer", validation.shown(self.state, self.at.holdout))
                self.journal("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (receipt, who))
                self.journal("UPDATE runs SET output=? WHERE id=?", (original, who))
        self.assertIn("answer", validation.shown(self.state, self.at.holdout))

    def test_an_older_result_without_a_receipt_keeps_its_answer_unless_it_was_changed(self):
        # A pre-0.8.4 writer left no independent study receipt with the look.
        with patch.object(outcomes, "witness"):
            self.opened()
        self.no_triggers()
        intact = validation.shown(self.state, self.at.holdout)
        changed = "UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?"
        original = self.output_of(self.at.holdout)
        for left in ("DELETE FROM outcome_receipts", "DELETE FROM outcome_index"):
            with self.subTest(left):
                self.journal(left)
                self.assertEqual(validation.shown(self.state, self.at.holdout), intact)
                self.journal(changed, (self.at.holdout,))
                self.assertNotIn("answer", validation.shown(self.state, self.at.holdout))
                self.journal("UPDATE runs SET output=? WHERE id=?", (original, self.at.holdout))
        with patch.object(outcomes, "_installed_recipe", side_effect=outcomes._CannotRecompute("gone")):
            shown = validation.shown(self.state, self.at.holdout)  # Nothing can tell, so the reader hears it.
        self.assertNotIn("answer", shown)
        self.assertEqual(shown["grade"], "exploratory")
        self.assertIn("No original record is left", shown["statement"])

    def test_confirmation_needs_an_intact_index_and_receipt(self):
        self.opened()
        self.later()
        later = self.confirm()["run_id"]
        self.no_triggers()
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        original = self.journal("SELECT snapshot FROM outcome_index WHERE run_id=?", (later,))[0][0]
        self.journal("UPDATE outcome_index SET snapshot='{}' WHERE run_id=?", (later,))
        self.assertEqual(validation.shown(self.state, later)["grade"], "exploratory")
        self.journal("UPDATE outcome_index SET snapshot=? WHERE run_id=?", (original, later))
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        self.journal("DELETE FROM outcome_receipts WHERE run_id=?", (self.at.training,))
        self.assertEqual(validation.shown(self.state, later)["grade"], "exploratory")

    def test_a_decision_for_different_evidence_cannot_excuse_a_missing_asset_class(self):
        self.opened()
        self.later()
        later = self.confirm()["run_id"]
        self.assertEqual(self.conclude(later)["conclusion"], "validated")
        del self.entries["later"]["asset_class"]
        (self.root / "registry.json").write_text(json.dumps(self.entries))
        with closing(sqlite3.connect(self.state / "interpretations.sqlite3")) as db, db:
            db.execute("UPDATE interpretations SET payload=json_set(payload, '$.evidence_sha256', ?)", ("0" * 64,))
        self.assertEqual(validation.shown(self.state, later)["grade"], "exploratory")
        self.assertNotEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["conclusion"], "validated")

    def no_triggers(self):
        for name, in self.journal("SELECT name FROM sqlite_master WHERE type='trigger'"):
            self.journal(f'DROP TRIGGER "{name}"')

    def validated(self):
        self.opened(at="2013-12-31T12:00:00+00:00")
        self.assertEqual(self.conclude(self.at.holdout)["conclusion"], "validated")

    def opening(self, change):
        self.no_triggers()
        self.journal(f"UPDATE events SET details={change} WHERE kind='holdout_opening'")

    def test_the_findings_are_stored_and_read_again(self):
        self.validated()
        details = json.loads(self.journal("SELECT details FROM events WHERE kind='holdout_opening'")[0][0])
        self.assertEqual((details["findings"], details["person"], details["evidence_rules"], details["claim"]), ([], PERSON, 2, "confirm"))
        self.assertEqual(self.finding()["conclusion"], "validated")

    def finding(self):
        return interpretations.recall(self.state, run_id=self.at.holdout)["findings"][0]

    def test_a_blocker_that_was_added_or_an_opening_that_is_gone_ends_the_conclusion(self):
        planted = encode({"code": "future_data", "severity": "blocker", "statement": "Planted.", "fix": "None.", "evidence": {}})
        for name, change in {"a blocker": f"json_insert(details, '$.findings[#]', json('{planted}'))", "no findings": "json_remove(details, '$.findings')", "another receipt": "json_set(details, '$.receipt_sha256', 'x')",
                             "no custody": "json_set(details, '$.custody', 7)", "a severity of its own": "json_insert(details, '$.findings[#]', json('{\"code\": \"x\", \"severity\": \"fine\"}'))"}.items():
            with self.subTest(name):
                self.setUp()
                self.validated()
                self.opening(change)
                self.assertNotEqual(self.finding()["conclusion"], "validated")
        self.setUp()
        self.validated()
        self.no_triggers()
        self.journal("DELETE FROM events WHERE kind='holdout_opening'")
        self.assertNotEqual(self.finding()["conclusion"], "validated")

    def test_without_the_stored_findings_nothing_is_validated(self):
        self.opened(at="2013-12-31T12:00:00+00:00")
        self.no_triggers()
        self.journal("DELETE FROM events WHERE kind='holdout_opening'")
        with self.assertRaisesRegex(ValueError, "record of the opening of this holdout is damaged, so nothing shows what stood against it"):
            self.conclude(self.at.holdout)

    def test_an_opening_that_is_gone_is_damage_and_no_open_question(self):
        self.opened()
        self.no_triggers()
        self.journal("DELETE FROM events WHERE kind='holdout_opening'")
        for step in (self.check, lambda: engine.operate(self.state, "freeze-training", run=self.at.training, readiness_sha256="0" * 64, person=PERSON)):
            with self.assertRaisesRegex(ValueError, "record of the opening of this holdout is damaged"):
                step()
        self.assertIn("cannot be read", engine.operate(self.state, "show", run=self.at.holdout)["opening"]["unreadable"])

    def test_a_changed_mark_makes_no_approval_old(self):
        self.trained()
        for value in ("3", "null", "'2'"):
            with self.subTest(value):
                self.journal(f"UPDATE runs SET output=json_set(output, '$.evidence_rules', {value}) WHERE id=?", (self.at.approval,))
                with self.assertRaisesRegex(ValueError, "stored approval differs"):
                    engine.operate(self.state, "freeze-training", run=self.at.training)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])

    def shown(self):
        return engine.operate(self.state, "show", run=self.at.holdout)["grade"]

    def test_the_result_shows_its_grade_and_who_could_read_the_holdout(self):
        self.opened()
        self.assertNotIn("grade", engine.operate(self.state, "show", run=self.at.training))
        found = self.shown()
        self.assertEqual(found["grade"], "historical_holdout")
        self.assertIn("not technically enforced", found["statement"])

    def test_what_is_found_after_the_opening_ends_the_grade(self):
        for name, found, said in (("disagreed", lambda: self.disagree(), "independent calculation failed"),
                                  ("disagreed on the holdout", lambda: self.disagree(self.at.holdout), "independent calculation failed"),
                                  ("objection", lambda: self.object(("o1", "The prices are wrong.", None)), "has to decide about 1 open objection")):
            with self.subTest(name):
                self.setUp()
                self.validated()
                self.assertEqual(self.shown()["grade"], "confirmed")
                found()
                self.assertEqual(self.shown()["grade"], "exploratory")
                self.assertIn(said, self.shown()["statement"])
                self.assertNotEqual(self.finding()["conclusion"], "validated")

    def test_made_up_data_reaches_no_grade(self):
        real = self.register
        with patch.object(self, "register", lambda *given, **meta: real(*given, **meta, evidence="synthetic")):
            self.opened()
        self.assertEqual(self.shown()["grade"], "exploratory")
        self.assertIn("The data is synthetic", self.shown()["statement"])

    def test_an_older_approval_keeps_its_path_and_reaches_no_validated(self):
        approved = self.approved(evidence_plan=None, at="2013-12-31T12:00:00+00:00")
        before_09(self.state, approved["run_id"])
        self.at.order = self.op("order", parent=approved["run_id"])["run_id"]
        self.register("one", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        self.at.training = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        found = self.check()
        self.assertEqual((found["stage"], found["ready"], found["blockers"], found["highest_grade"]["holdout"]), ("earlier_rules", True, [], "exploratory"))
        self.assertIn("no_evidence_plan", self.codes(found, "warnings"))
        self.assertIn("Freeze the training run", found["next_action"])
        self.assertNotIn("opening", self.op("freeze-training", run=self.at.training))
        self.assertIn("The holdout is open", self.check()["next_action"])
        agree(self.state, self.at.training)
        self.at.holdout = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["run_id"]
        self.assertIn("The holdout was used", self.check()["next_action"])
        self.assertEqual((self.shown()["grade"], self.shown()["reasons"]), ("exploratory", ["The design was approved before the evidence rules of 0.8.1."]))
        with self.assertRaisesRegex(ValueError, "before the evidence rules of 0.8.1"):
            self.conclude(self.at.holdout)
        self.conclude(self.at.holdout, "promising")
        self.later()
        asked = readiness.confirmation(self.state, self.at.order, "later")
        self.assertIn("earlier_rules", [item["code"] for item in asked["blockers"]])

    def older(self, **changes):
        """A study from before the evidence rules, with its result on the holdout."""
        approved = self.approved(evidence_plan=None, **changes, at="2013-12-31T12:00:00+00:00")
        before_09(self.state, approved["run_id"])
        self.at.order = self.op("order", parent=approved["run_id"])["run_id"]
        self.register("one", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        self.at.training = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        self.op("freeze-training", run=self.at.training)
        # recorded() constructs evidence as it would have been written before register receipts existed.
        with patch.object(outcomes, "witness"):
            self.at.holdout = self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")["run_id"]
        self.no_triggers()

    def recorded(self):
        """Record the holdout result as it is in the journal now. The tests that call this imitate another study by editing one, and an edited result has no grade."""
        db = Journal.reader(self.state)
        try:
            run = db.get(self.at.holdout)
            (item, fingerprint), source = outcomes._project(db, run), outcomes._sources(db, run)[1]
        finally:
            db.db.close()
        del item["_pointers"]
        self.journal("UPDATE outcome_index SET snapshot=?, evidence_sha256=? WHERE run_id=?", (encode(item), fingerprint, run["id"]))
        self.journal("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (source, run["id"]))

    def test_a_holdout_used_before_jarvis_noted_its_opening_counts_as_used(self):
        self.older()
        self.journal("DELETE FROM events WHERE kind='holdout_opened'")
        self.journal("UPDATE runs SET output=json_remove(output, '$.exposure') WHERE id=?", (self.at.holdout,))
        self.recorded()
        found = self.check()
        self.assertEqual(found["holdout_runs"], [self.at.holdout])
        self.assertIn("The holdout was used", found["next_action"])
        self.assertNotIn("No holdout was opened", self.shown()["statement"])
        self.assertIn("The holdout is not shown to be new. Earlier looks at it are not on record.", self.shown()["reasons"])

    def test_a_method_that_names_its_result_otherwise_is_not_called_incomplete(self):
        self.older()
        self.journal("UPDATE runs SET output=json_remove(json_set(output, '$.mean_excess', json_extract(output, '$.mean_excess_change')), '$.mean_excess_change') WHERE id=?", (self.at.holdout,))
        self.recorded()
        # A typed method always gives this number, so there the record is damaged.
        self.assertIn("records of this study are incomplete", self.shown()["statement"])
        with patch.dict(specification.METHODS):
            del specification.METHODS[self.approved_method()]
            found = self.shown()
            self.journal("UPDATE runs SET output=json_remove(output, '$.n') WHERE id=?", (self.at.holdout,))
            self.recorded()
            self.assertEqual(self.shown(), found)  # Not every method counts its observations as n.
        self.assertEqual((found["grade"], found["criteria_met"], found.get("answer")), ("exploratory", None, None))
        self.assertNotIn("incomplete", found["statement"])
        self.assertIn("cannot compare it with the approved criteria", found["statement"])
        self.assertIn("The design was approved before the evidence rules of 0.8.1.", found["reasons"])

    def test_a_result_without_criteria_is_not_measured_against_them(self):
        self.older(validation_criteria=None)
        self.journal("UPDATE runs SET output=json_remove(json_set(output, '$.mean_excess', json_extract(output, '$.mean_excess_change')), '$.mean_excess_change') WHERE id=?", (self.at.holdout,))
        self.recorded()
        with patch.dict(specification.METHODS):
            del specification.METHODS[self.approved_method()]
            found = self.shown()
        self.assertEqual((found["grade"], found["criteria_met"]), ("exploratory", None))
        self.assertNotIn("criteria", found["statement"])
        self.assertNotIn("incomplete", found["statement"])

    def test_a_count_alone_is_not_a_result_under_another_name(self):
        self.older()
        self.journal("UPDATE runs SET output=json_object('input_provenance', json_extract(output, '$.input_provenance'), 'training_run_id', json_extract(output, '$.training_run_id'), 'n', 12) WHERE id=?",
                     (self.at.holdout,))
        with patch.dict(specification.METHODS):
            del specification.METHODS[self.approved_method()]
            self.assertIn("records of this study are incomplete", self.shown()["statement"])

    def test_a_result_that_lost_everything_is_incomplete(self):
        self.older()
        self.journal("UPDATE runs SET output=json_object('input_provenance', json_extract(output, '$.input_provenance'), 'training_run_id', json_extract(output, '$.training_run_id')) WHERE id=?",
                     (self.at.holdout,))
        with patch.dict(specification.METHODS):
            del specification.METHODS[self.approved_method()]
            self.assertIn("records of this study are incomplete", self.shown()["statement"])

    def test_an_old_holdout_run_without_a_result_counts_as_used(self):
        self.older()
        self.journal("DELETE FROM events WHERE kind='holdout_opened'")
        for status, output, said in (("failed", '{"error": "It stopped."}', "The holdout was used, and its study stopped without a result"), ("running", None, "The holdout was used")):
            with self.subTest(status):
                self.journal("UPDATE runs SET status=?, output=? WHERE id=?", (status, output, self.at.holdout))
                self.assertIn(said, self.check()["next_action"])

    def test_a_damaged_old_result_is_refused_in_words(self):
        self.older()
        self.journal("DELETE FROM events WHERE kind='holdout_opened'")
        self.later()
        for name, change in (("no number", "json_remove(output, '$.n')"), ("a text", "json_set(output, '$.n', 'many')"), ("no mean", "json_set(output, '$.mean_excess_change', 'abc')")):
            with self.subTest(name):
                before = self.output_of(self.at.holdout)
                self.journal(f"UPDATE runs SET output={change} WHERE id=?", (self.at.holdout,))
                with self.assertRaisesRegex(ValueError, "cannot be read, so nobody can tell whether it met the criteria"):
                    readiness.confirmation(self.state, self.at.order, "later")
                self.journal("UPDATE runs SET output=? WHERE id=?", (before, self.at.holdout))

    def output_of(self, run_id):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return db.execute("SELECT output FROM runs WHERE id=?", (run_id,)).fetchone()[0]

    def approved_method(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return json.loads(db.execute("SELECT output FROM runs WHERE id=?", (self.at.order,)).fetchone()[0])["approved"]["analysis_method"]["module"]


PATH = ("approval", "attempts", "blind", "checks", "configuration", "datasets", "engine", "interpretations", "monitoring", "objections", "outcomes", "panel_spec", "panels", "plan",
        "power", "profiles", "protocol", "readiness", "recipe_review", "research", "retrieval", "specification", "standing", "store", "study", "validation")


class Codes(Gate):
    """A program decides by a code and never by the words, so every refusal between the brief and the verdict has one that is written down."""

    def test_no_refusal_is_without_a_code_that_is_explained(self):
        for name in PATH:
            tree = ast.parse((ROOT / "kit" / f"{name}.py").read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and getattr(node.exc.func, "id", None) == "ValueError":
                    self.fail(f"kit/{name}.py line {node.lineno} refuses without a code")
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) in ("coded", "coding") and isinstance(node.args[0], ast.Constant):
                    self.assertIn(node.args[0].value, REFUSALS, f"kit/{name}.py line {node.lineno}")
        for code, meaning in REFUSALS.items():
            self.assertRegex(code, "^[a-z_]+$")
            self.assertRegex(meaning, r"^[A-Z].*\.$")

    def test_times_out_of_order_are_future_data_everywhere(self):
        rows = study_of("portfolio")[1]
        for number, (words, change) in enumerate((
                ("availability after its decision", {"available_at": rows[45]["exit_date"]}),
                ("decision after its entry", {"decision_date": rows[45]["exit_date"]}),
                ("entry after its exit", {"entry_date": "2030-01-01", "exit_date": rows[45]["exit_date"]}))):
            with self.subTest(words):
                name = f"wrong-{number}"
                self.register(name, [*rows[:45], {**rows[45], **change}, *rows[46:]], asset_class="equities")
                asked = {"dataset_id": name, "training_through": CUTOFFS["portfolio"], "date_column": "exit_date"}
                with self.assertRaisesRegex(ValueError, words) as caught:
                    engine.operate(self.state, "split-dataset", **asked)
                self.assertEqual(caught.exception.code, "future_data")
                finding, = caught.exception.findings
                self.assertEqual((finding["code"], finding["severity"], set(finding)), ("future_data", "blocker", {"code", "severity", "statement", "fix", "evidence"}))
                self.assertEqual([list(numbers) for numbers in finding["evidence"]["rows"].values()][0], [46])
                self.assertNotIn(rows[45]["exit_date"], json.dumps(finding))  # The row can belong to the holdout.
                said = subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), "split-dataset", name, "--training-through", CUTOFFS["portfolio"],
                                       "--date-column", "exit_date"], capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(said.returncode, 1)
                text, last = said.stderr.strip().rsplit("\n", 1)
                self.assertIn(words, text)
                self.assertEqual(json.loads(last), {"code": "future_data", "findings": [finding]})

    def test_a_failed_study_keeps_the_code_of_its_reason(self):
        self.approved()
        order = self.op("order", parent=self.journal("SELECT id FROM runs WHERE action='approve'")[0][0])["run_id"]
        failed = engine.operate(self.state, "study", parent=order, dataset_id="nowhere")
        self.assertEqual((failed["status"], failed["output"]["code"]), ("failed", "preflight_failed"))
        rows = [{**self.at.rows[0], "return_before": "none"}, *self.at.rows[1:]]
        self.register("one", rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["event"], date_column="date")
        failed = engine.operate(self.state, "study", parent=order, dataset_id="one")
        self.assertEqual((failed["status"], failed["output"]["code"]), ("failed", "values_invalid"), failed["output"])

    def test_what_a_method_refuses_by_itself_has_a_code_too(self):
        """The recipes know no codes. Here two holding periods overlap, which only the portfolio method finds."""
        self.approved("portfolio")
        order = self.op("order", parent=self.journal("SELECT id FROM runs WHERE action='approve'")[0][0])["run_id"]
        first, second = sorted({row["exit_date"] for row in self.at.rows})[:2]
        early = (date.fromisoformat(first) - timedelta(days=1)).isoformat()
        self.register("one", [{**row, **(dict.fromkeys(("available_at", "decision_date", "entry_date"), early) if row["exit_date"] == second else {})} for row in self.at.rows], asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["portfolio"], date_column="exit_date")
        failed = engine.operate(self.state, "study", parent=order, dataset_id="one")
        self.assertRegex(failed["output"]["error"], "must not overlap")
        self.assertEqual(failed["output"]["code"], "calculation_refused")

    def test_a_refused_opening_keeps_every_code(self):
        self.trained()
        with self.assertRaises(readiness.Refused) as caught:
            engine.operate(self.state, "freeze-training", run=self.at.training)
        self.assertEqual(sorted(item["code"] for item in described(caught.exception)["findings"]), ["earlier_work_not_stated", "independent_calculation_missing"])


class Costs(Gate):
    """"After costs" stands beside a training result only where a cost was deducted."""

    def said(self, kind="event", **options):
        self.trained(kind, **options)
        found = self.check()
        line = next(line for line in found["screen"].splitlines() if line.startswith("**Training result**"))
        self.assertEqual(found["result"]["costs"] or "", found["result"]["costs"] and line.rpartition("observations, ")[2] or "")
        return found["result"]["costs"]

    def test_a_deducted_cost(self):
        self.assertEqual(self.said(), "after costs")

    def test_no_stated_cost(self):
        self.assertEqual(self.said(round_trip_cost=None), "before costs, because no round-trip cost was entered for this calculation")
        found = self.check()
        self.assertIn("The mean before costs", found["power"]["statement"])
        self.assertIn("the holdout mean before costs", found["screen"])
        self.assertNotIn("the holdout mean after costs", found["screen"])

    def test_cost_and_threshold_in_prose_are_not_calculation_inputs(self):
        claim = "The mean exceeds 20 basis points after a round-trip cost of 15 basis points."
        self.trained(hypothesis=claim, round_trip_cost=None, validation_criteria=None)
        found = self.check()
        cost = "before costs, because no round-trip cost was entered for this calculation"
        mark = "no structured validation criteria were approved for the holdout, so the result can only be described"
        self.assertIn(claim, found["screen"])
        self.assertEqual(found["result"]["costs"], cost)
        self.assertIn(cost, found["screen"])
        self.assertEqual(readiness._mark(found), mark)
        self.assertIn(f"**Counts as shown if** · {mark}", found["screen"])
        self.assertIsNone(found["criteria"])
        self.assertEqual(found["power"]["cost_basis"], "before costs")
        self.assertIn("The mean before costs", found["power"]["statement"])

    def test_a_book_without_cost_columns(self):
        method = {"module": "portfolio_rebalance", "trade_cost_column": None, "hold_cost_column": None}
        self.assertEqual(readiness._charged({"analysis_method": method, "approved": {}}, {"cost_mean": "0"}),
                         "before costs, because no cost columns were configured for this calculation")

    def test_a_stated_cost_of_zero(self):
        self.assertEqual(self.said(round_trip_cost="0"), "before costs, because the stated cost is 0")
        self.assertEqual(self.check()["power"]["cost_basis"], "before costs")

    def test_a_book_whose_cost_column_is_zero_throughout(self):
        rows = study_of("portfolio")[1]
        self.assertEqual(self.said("portfolio"), "after costs")
        self.setUp()
        free = [{**row, "trade_cost": "0"} for row in rows]
        self.assertEqual(self.said("portfolio", rows=free), "before costs, because every cost in the rows is 0")

    def test_a_method_that_leaves_the_stated_cost_out(self):
        self.assertEqual(readiness._charged({"analysis_method": {"module": "another_event_method"}, "approved": {"round_trip_cost": "0.15"}}, {}),
                         "before costs, because the method does not deduct the stated cost")
        self.assertEqual(readiness._charged({"analysis_method": {"module": "another_event_method"}, "approved": {"round_trip_cost": "0.15"}}, {"round_trip_cost": "0.150"}), "after costs")

    def test_a_rank_correlation_has_no_cost(self):
        self.assertIsNone(self.said("prediction"))


class Unlocked(Gate):
    """What takes long about a large file is done before the journal is locked, and what was decided there is asked again inside."""

    def writable(self):
        """Whether another process could write to the journal now."""
        with closing(sqlite3.connect(self.state / "journal.sqlite3", timeout=0, isolation_level=None)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                return True
            except sqlite3.OperationalError:
                return False

    def watched(self, *places):
        """{what: [whether the journal was free at each call]}, while the real functions do their work."""
        seen = {}
        for owner, name in places:
            def call(*args, real=getattr(owner, name), name=name, **kwargs):
                seen.setdefault(name, []).append(self.writable())
                return real(*args, **kwargs)
            self.enterContext(patch.object(owner, name, call))
        return seen

    def test_the_holdout_is_read_and_compared_without_the_lock(self):
        run_id = self.prepared("portfolio")
        given = self.check()["readiness_sha256"]
        seen = self.watched((datasets, "read_csv"), (exposure, "_keys"), (datasets, "_partition_rows"), (checks, "run"))
        self.op("freeze-training", run=run_id, readiness_sha256=given, person=PERSON)
        self.assertGreater(len(seen["read_csv"]) * len(seen["_keys"]), 0)
        self.assertEqual({name: all(free) for name, free in seen.items()}, dict.fromkeys(seen, True))

    def test_later_data_is_read_without_the_lock(self):
        self.opened()
        self.later()
        seen = self.watched((datasets, "read_csv"), (exposure, "_keys"), (exposure, "_short"), (exposure, "_lineage"))
        self.confirm()
        self.assertEqual(set(seen), {"read_csv", "_keys", "_short", "_lineage"})
        self.assertEqual({name: all(free) for name, free in seen.items()}, dict.fromkeys(seen, True))

    def test_what_changes_between_the_reading_and_the_lock_is_found(self):
        run_id = self.prepared()
        given, real = self.check()["readiness_sha256"], datasets._read_ahead

        def interrupted(*args):
            found = real(*args)
            self.assertTrue(found["rows"], "it had read the holdout already")
            self.disagree()
            return found
        with patch.object(datasets, "_read_ahead", interrupted), self.assertRaises(readiness.Refused) as caught:
            engine.operate(self.state, "freeze-training", run=run_id, readiness_sha256=given, person=PERSON)
        self.assertEqual([item["code"] for item in caught.exception.findings], ["independent_calculation_disagrees"])
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_partitions"), [(1,)])

    def test_a_file_that_changes_in_between_opens_nothing(self):
        run_id = self.prepared()
        given, real = self.check()["readiness_sha256"], datasets._read_ahead

        def interrupted(*args):
            found = real(*args)
            self.register("one", self.at.rows[:-1], asset_class="equities")
            return found
        with patch.object(datasets, "_read_ahead", interrupted), self.assertRaises(ValueError):
            engine.operate(self.state, "freeze-training", run=run_id, readiness_sha256=given, person=PERSON)
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])


class Handed(Gate):
    def test_a_review_packet_counts_as_an_export(self):
        run_id = self.trained()
        packet = readiness.review_packet(self.state, run_id)
        reached = standing.open_incident(self.state, "run", run_id, reason="A wrong price.", by="Ana")
        self.assertIn((packet["packet_id"], "review-packet"), [(entry["export_id"], entry["what"]) for entry in reached["affected"]["exports"]])


if __name__ == "__main__":
    unittest.main()

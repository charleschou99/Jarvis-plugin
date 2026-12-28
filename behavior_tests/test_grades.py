"""What a result counts for: every fact that is missing, unreadable or against it lowers the grade, and nothing raises it."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
import re
import sqlite3
import unittest
from unittest.mock import patch

from holdout_fixtures import Desk, JournalCase, known
from spec_support import approve_earlier
from test_plan import stated
from kit import grades, interpretations, outcomes, scope, validation

# As the exam reads it: the report has to say this in words when nothing keeps the holdout shut.
CUSTODY = re.compile(r"\bnot\s+(?:\w+\s+)?technically\s+(?:enforced|locked|sealed|protected)\b", re.I)
ALL = {"grades": list(grades.GRADES), "why": "Reviewed."}


def facts(**changes):
    return {"approved_at": "2026-06-30T10:00:00+00:00", "dates": ["2026-07-01", "2026-07-20", "2026-08-03"], "now": "2026-09-01T08:00:00+00:00",
            "exposure": {"holdout_freshness": "fresh", "checked_against": "shared register", "note": "New."}, "blockers": [], "claim": "confirm", "criteria": {"met": True, "statement": ""},
            "attempts": {"counted": True, "statement": ""}, "capabilities": ALL, "custody": None, **changes}


class Rules(unittest.TestCase):
    def check(self, expected, words="", **changes):
        found = grades.grade(facts(**changes))
        self.assertEqual(found["grade"], expected, found)
        if words:
            self.assertRegex(" ".join(found["reasons"]), words)
        self.assertEqual(bool(found["reasons"]), expected != "confirmed")
        for reason in found["reasons"]:
            self.assertIn(reason, found["statement"])
        return found

    def test_everything_in_order_is_confirmed(self):
        self.check("confirmed")
        self.check("confirmed", dates=["2026-07-01T00:00:00+00:00", "2026-07-02T09:30:00-04:00", "2026-08-31"])

    def test_what_makes_a_result_exploratory(self):
        for words, changes in (
                ("Costs are missing", {"blockers": [{"code": "costs_missing", "severity": "blocker", "statement": "Costs are missing."}]}),
                ("future_data", {"blockers": [{"code": "future_data"}]}), ("Seen it", {"blockers": ["Seen it."]}), ("Nobody checked", {"blockers": None}),
                ("Nobody checked", {"blockers": {}}), ("Nobody checked", {"blockers": ""}), ("Nobody checked", {"blockers": False}), ("without words", {"blockers": [None]}), ("without words", {"blockers": [{}]}),
                ("No holdout was opened", {"exposure": None}), ("not shown to be new. Seen in May", {"exposure": {"holdout_freshness": "repeated", "note": "Seen in May."}}),
                ("not shown to be new", {"exposure": {"holdout_freshness": "unknown"}}), ("not shown to be new", {"exposure": {}}), ("not shown to be new", {"exposure": "fresh"}),
                ("have no dates", {"dates": []}), ("have no dates", {"dates": None}), ("have no dates", {"dates": "2026-07-01"}), ("cannot be read", {"dates": ["2026-07-01", ""]}),
                ("cannot be read", {"dates": ["2026-07-01", None]}), ("cannot be read", {"dates": ["2026-07-32"]}), ("cannot be read", {"dates": ["2026-W30-1"]}), ("cannot be read", {"dates": ["2026-07-20T24:00:00+00:00"]}), ("cannot be read", {"dates": ["1 July 2026"]}),
                ("approved cannot be read", {"approved_at": None}), ("approved cannot be read", {"approved_at": "2026-06-30"}), ("approved cannot be read", {"approved_at": "2026-06-30T10:00:00"}),
                ("approved cannot be read", {"now": None}), ("approved cannot be read", {"now": "soon"})):
            with self.subTest(changes):
                self.check("exploratory", words, **changes)

    def test_dates_after_today_are_impossible(self):
        self.check("exploratory", "1 date of the holdout lies in the future. Today is 2026-09-01 in UTC", dates=["2026-07-01", "2026-09-02"])
        self.check("exploratory", "2 dates of the holdout lie in the future", dates=["2026-07-01", "2026-09-01T08:00:01+00:00", "2087-03-01"])
        # Also where the holdout is from long before: nothing in such a file can be trusted.
        self.check("exploratory", "future", dates=["2020-01-01", "2087-03-01"])

    def test_what_keeps_a_fresh_holdout_historical(self):
        for words, changes in (
                ("1 of 3 holdout dates are not shown to lie after the approval", {"dates": ["2026-06-30", "2026-07-20", "2026-08-03"]}),
                ("ends today", {"dates": ["2026-07-01", "2026-09-01"]}), ("ends today", {"dates": ["2026-07-01", "2026-09-01T07:59:00+00:00"]}),
                ("an estimate confirms nothing", {"claim": "estimate"}), ("no evidence plan", {"claim": None}), ("no evidence plan", {"claim": "Confirm"}),
                ("this records folder only", {"exposure": {"holdout_freshness": "fresh", "checked_against": "this journal only", "note": "New."}}),
                ("this records folder only", {"exposure": {"holdout_freshness": "fresh"}}), ("no criteria", {"criteria": None}), ("Missed.", {"criteria": {"met": False, "statement": "Missed."}}),
                ("no criteria", {"criteria": {}}), ("Missed.", {"criteria": {"met": "yes", "statement": "Missed."}}),
                ("is not known", {"attempts": None}), ("At least 4.", {"attempts": {"counted": False, "statement": "At least 4."}})):
            with self.subTest(changes):
                self.check("historical_holdout", words, **changes)

    def test_the_same_day_is_after_only_with_a_time_that_shows_it(self):
        for start, after in (("2026-06-30", False), ("2026-06-30T10:00:00+00:00", False), ("2026-06-30T10:00:01+00:00", True), ("2026-06-30T23:00:00", False),
                             ("2026-06-30T12:00:00+02:00", False), ("2026-06-30T12:01:00+02:00", True), ("2026-07-01T00:00:00+14:00", False), ("2026-07-01", True)):
            with self.subTest(start):
                self.check("confirmed" if after else "historical_holdout", dates=[start, "2026-08-03"])

    def test_a_method_reaches_no_more_than_it_can(self):
        self.check("historical_holdout", "cannot give a result of the grade confirmed. Young", capabilities={"grades": ["exploratory", "historical_holdout"], "why": "Young."})
        for able in (None, {}, {"grades": []}, {"grades": ["exploratory"], "why": "Unreviewed."}, "all"):
            self.check("exploratory", "cannot give a result of the grade", capabilities=able)
        self.check("exploratory", "cannot give", capabilities={"grades": ["confirmed"], "why": "x"}, claim="estimate")

    def test_the_statement_always_says_which_custody_held(self):
        words = "Not technically enforced: the vault file can be opened by this process."
        for custody, enforced, text in ((None, False, grades.NOT_ENFORCED), ("yes", False, grades.NOT_ENFORCED), ({"enforced": True}, False, grades.NOT_ENFORCED),
                                        ({"enforced": True, "statement": "Another account holds it."}, True, "Another account holds it."),
                                        ({"enforced": False, "statement": words.lower()}, False, words.lower()),
                                        ({"enforced": 1, "statement": "Safe."}, False, grades.NOT_ENFORCED), ({"enforced": False, "statement": "Safe."}, False, grades.NOT_ENFORCED)):
            for changes in ({}, {"claim": "estimate"}, {"blockers": ["x"]}):
                found = grades.grade(facts(custody=custody, **changes))
                self.assertEqual(found["custody"], {"enforced": enforced, "statement": text})
                self.assertIn(text, found["statement"])
                self.assertEqual(bool(CUSTODY.search(found["statement"])), not enforced)

    def test_exactly_the_documented_facts(self):
        for wrong in ({}, None, {**facts(), "extra": 1}, {name: value for name, value in facts().items() if name != "attempts"}):
            with self.assertRaisesRegex(ValueError, "exactly these facts"):
                grades.grade(wrong)


class Recorded(JournalCase):
    """The grade of a real study, from the records and the clock of this machine."""

    def graded(self, run, **options):
        return validation.grade(self.desk.state, run["run_id"], **{"blockers": [], **options})

    def test_only_events_after_the_approval_are_validated(self):
        self.real("panel", known())
        run = self.desk.holdout("panel", earlier=False)  # Approved now, about events that are over.
        refused = self.desk.validate(run)
        self.assertRegex(refused, "Only a confirmed result can be recorded as validated.*historical and not confirmed.*3 of 3 holdout dates")
        self.assertRegex(refused, CUSTODY)
        self.assertEqual(self.graded(run)["grade"], "historical_holdout")

    def test_the_grade_is_kept_with_the_conclusion_and_shown(self):
        self.real("panel", known())
        run = self.desk.holdout("panel")
        self.assertEqual(self.desk.validate(run), "validated")
        finding = interpretations.recall(self.desk.state, run_id=run["run_id"])["findings"][0]
        self.assertEqual((finding["conclusion"], finding["grade"]["grade"]), ("validated", "confirmed"))
        self.assertEqual(set(finding["grade"]), {"grade", "custody", "statement", "tries"})
        self.assertRegex(finding["grade"]["statement"], CUSTODY)

    def test_a_training_result_and_an_unfinished_check_are_exploratory(self):
        self.real("panel", known())
        order = self.desk.opened("panel")
        training = next(item for item in outcomes.findings(self.desk.state) if item["partition"] == "training")
        self.assertRegex(" ".join(self.graded(training)["reasons"]), "No holdout was opened")
        run = self.desk.study(order, "panel", "holdout")
        self.assertEqual(self.graded(run)["grade"], "confirmed")
        self.assertEqual(self.graded(run, blockers=None)["grade"], "exploratory")
        self.assertEqual(self.graded(run, blockers=[{"code": "one_bet", "statement": "One bet."}])["reasons"], ["One bet."])
        with self.assertRaisesRegex(ValueError, "Only a finished study"):
            self.graded({"run_id": order})

    def test_an_earlier_decision_entry_or_window_counts_as_the_start(self):
        """The split column is after the approval. What the position rests on began before it."""
        brief = {"analysis_method": {}}
        for name in ("decision_at", "Decision Date", "signal_date", "entry_at", "window_start", "entry_date", "outcome_start"):
            with self.subTest(name):
                self.setUp()
                word = name.replace(" ", "").replace("_", "")
                early = {name: lambda number, day: "2025-01-30" if number == 3 else day}
                rows = known(word, **early)
                self.assertIn("2025-01-30", validation.dates_of(rows, brief, "date"))
                self.assertNotIn("2025-01-30", validation.dates_of([{**row, name: row["date"]} for row in rows], brief, "date"))
                if name not in ("decision_at", "Decision Date", "signal_date"):
                    continue  # The decision would come after the entry, and that keeps the holdout shut before anybody counts its dates.
                self.real("panel", known(word, **early, available_at=lambda number, day: "2025-01-30" if number == 3 else day))
                run = self.desk.holdout("panel")
                self.assertRegex(self.desk.validate(run), "1 of 4 holdout dates are not shown to lie after")

    def test_a_date_nobody_can_have_seen_yet(self):
        ahead = [str((datetime.now(timezone.utc) + timedelta(days=days)).date()) for days in (30, 40, 50)]
        self.real("panel", known(holdout=ahead))
        run = self.desk.holdout("panel")
        self.assertRegex(self.desk.validate(run), "This result is exploratory.*3 dates of the holdout lie in the future")

    def test_a_brief_without_a_plan_validates_nothing(self):
        """Leaving the plan out must not lift what a plan is checked for."""
        self.real("panel", known())
        with self.assertRaisesRegex(ValueError, "still sealed.*The approved brief has no evidence plan"):
            self.desk.holdout("panel", evidence_plan=None)
        # An approval from before 0.8.1 opened its holdout without one.
        run = self.desk.holdout("panel", "older", evidence_plan=None, before_09=True)
        self.assertIn("approved before the evidence rules of 0.8.1", self.desk.validate(run))
        self.assertEqual(self.graded(run)["grade"], "historical_holdout")
        self.assertIn("The approved brief has no evidence plan", self.graded(run)["statement"])
        self.assertEqual(validation.grade(self.desk.state, run["run_id"])["grade"], "exploratory")

    def test_a_holdout_that_another_folder_may_have_used_is_not_confirmed(self):
        self.own_register()
        self.real("panel", known())
        run = self.desk.holdout("panel")
        found = self.graded(run)
        self.assertEqual((found["grade"], found["reasons"]), ("historical_holdout", ["The holdout was compared with this records folder only, so another folder may have used it before."]))
        self.assertIn("compared with this records folder only", self.desk.validate(run))

    def test_a_plan_that_asks_for_an_estimate_validates_nothing(self):
        self.real("panel", known())
        run = self.desk.holdout("panel", evidence_plan=stated(claim="estimate", expected_observations=3))
        self.assertIn("an estimate confirms nothing", self.desk.validate(run))
        self.real("other", known("BBB", holdout=("2025-03-03", "2025-03-04", "2025-03-05")))
        desk = Desk(self.root / "other-state")  # Beside another attempt of the family only a locked protocol lets a result count.
        self.assertEqual(desk.validate(desk.holdout("other", evidence_plan=stated(expected_observations=3))), "validated")

    def test_the_method_has_to_be_able_to_give_it(self):
        self.real("panel", known())
        run = self.desk.holdout("panel")
        with patch.object(scope, "capabilities", lambda module: {"study_type": "event", "grades": ["exploratory", "historical_holdout"], "why": "Not reviewed for it."}):
            self.assertIn("The method cannot give a result of the grade confirmed. Not reviewed for it.", self.desk.validate(run))
        self.assertEqual(self.desk.validate(run), "validated")
        # A new version of the method, or one that is no longer reviewed, takes nothing back from a result that was recorded under it.
        with patch.object(scope, "capabilities", lambda module: {"study_type": "event", "grades": [], "why": "Changed."}):
            self.assertEqual(self.conclusion(run), "validated")
            self.assertEqual(self.graded(run)["grade"], "exploratory")

    def stored(self, change):
        with closing(sqlite3.connect(self.desk.state / "interpretations.sqlite3")) as db, db:
            text, = db.execute("SELECT payload FROM interpretations").fetchone()
            value = json.loads(text)
            change(value)
            db.execute("UPDATE interpretations SET payload=?", (json.dumps(value),))

    def conclusion(self, run):
        return interpretations.recall(self.desk.state, run_id=run["run_id"])["findings"][0]["conclusion"]

    def test_a_conclusion_from_before_grades_stays(self):
        for older in (True, False):
            with self.subTest(older=older):
                self.setUp()
                self.real("panel", known())
                run = self.desk.holdout("panel", earlier=False, before_09=older)
                with patch.object(validation, "require_confirmed", return_value={"grade": "confirmed", "custody": {}, "statement": "x"}):
                    self.assertEqual(self.desk.validate(run), "validated")
                self.assertNotEqual(self.conclusion(run), "validated")  # With a grade it has to hold that grade today.
                self.stored(lambda value: value.pop("grade"))  # As the version before grades stored it. It made no approval under the evidence rules.
                self.assertEqual(self.conclusion(run) == "validated", older)

    def test_a_changed_approval_time_or_grade_ends_the_conclusion(self):
        self.real("panel", known())
        run = self.desk.holdout("panel")
        self.assertEqual(self.desk.validate(run), "validated")
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db:
            approval, = db.execute("SELECT id FROM runs WHERE action='approve'").fetchone()
        approve_earlier(self.desk.state, {"run_id": approval}, "2025-02-04T00:00:00+00:00")
        self.assertNotEqual(self.conclusion(run), "validated")
        approve_earlier(self.desk.state, {"run_id": approval})
        self.assertEqual(self.conclusion(run), "validated")
        for wrong in ("confirmed", {}, {"grade": "historical_holdout", "statement": "x"}, {"grade": "confirmed"}, None):
            self.stored(lambda value: value.update(grade=wrong))
            with self.subTest(wrong):
                self.assertNotEqual(self.conclusion(run), "validated")


if __name__ == "__main__":
    unittest.main()

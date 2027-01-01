"""Disclosure consistency at the first decision and before old evidence can be used.

All histories are in-memory fixtures. No real study, data read or decision occurs.
"""
import json
import unittest
from unittest.mock import patch

import checks_support as support
import test_history_contract as fixture
from kit import checks, readiness
from kit.store import encode


LATE = "We looked at all rows of this file through 2024."
TRIALS = "We tried 15 versions of our strategy."
META = "Read column names only."


def row(words=META, **changes):
    return fixture.step(what=words, result_seen=False, **changes)


def codes(items):
    return [item["evidence"].get("check", item["code"]) for item in items]


class Disclosures(unittest.TestCase):
    def setUp(self):
        self.review = fixture.ReadinessContract()
        self.addCleanup(self.review.doCleanups)
        self.review.setUp()

    def reset(self):
        self.review.db.execute("DELETE FROM events")
        self.review.plans.clear()

    def file(self, *entries, run="current", text=support.TOLD, basis=None, change=None):
        details = dict(log=readiness._checked_entries(list(entries)), texts=[text],
                       cost_basis=basis or self.review.basis, nothing_to_add=False)
        if change:
            change(details)
        self.review.db.execute("INSERT INTO events(run_id,kind,at,details) VALUES (?,?,?,?)",
                               (run, readiness.EARLIER, fixture.FILED, encode(details)))

    def before_use(self):
        r = self.review
        with patch.object(readiness, "_approved", return_value=r.record):
            return readiness._before_use(r, r.run_data, r.order, {})

    def blocked(self, *expected, tries=1):
        with patch.object(readiness, "_about_data", return_value=[]) as data:
            review = self.review.screen()
        data.assert_not_called()
        self.assertCountEqual(codes(review["blockers"]), expected)
        self.assertCountEqual(codes(self.before_use()), expected)
        self.assertEqual(review["power"]["tries"], tries)
        self.assertEqual(review["highest_grade"]["later_data"], "exploratory")
        return review

    def test_an_opening_does_not_make_the_old_forecast_current_when_an_attempt_is_disputed(self):
        self.file(row(TRIALS))
        r = self.review
        stored = {"findings": [readiness._warning("too_little_data", "Old forecast 28%", "Wait.", chance=0.28)],
                  "at": fixture.FILED, "person": "test reviewer", "accepted_warnings": ["too_little_data"],
                  "power": {"tries": 1, "required_mean": 0.2, "chance": 0.28},
                  "highest_grade": {"holdout": "confirmed", "statement": "Old mark 0.2"}}
        frozen = encode(stored)
        with (patch.object(readiness, "_held", return_value=[]),
              patch.object(readiness, "cannot_run", return_value=[]),
              patch.object(readiness, "_approved", return_value=r.record),
              patch.object(readiness, "_told", return_value={"highest_grade": "confirmed"})):
            shown = readiness._opened(None, r, r.run_data, r.order, stored)
            self.assertIn("unreported_attempts", codes(shown["blockers"]))
            self.assertEqual(shown["power"]["status"], "withheld")
            self.assertNotIn("required_mean", shown["power"])
            self.assertNotIn("chance", shown["warnings"][0]["evidence"])
            self.assertNotIn("Old mark", shown["screen"])
            self.assertEqual(shown["highest_grade"]["holdout"], "exploratory")
            self.assertEqual(shown["opening"]["highest_grade"], "confirmed")
            self.reset()
            self.file(row(META))
            healthy = readiness._opened(None, r, r.run_data, r.order, stored)
            self.assertEqual(healthy["power"], stored["power"])
            self.assertEqual(healthy["warnings"], stored["findings"])
        self.assertEqual(encode(stored), frozen)

    def test_disputed_attempts_never_show_power_or_a_pass_mark(self):
        for source in ("log", "text", "basis"):
            self.reset()
            if source == "log":
                self.file(row(TRIALS))
            else:
                self.file(row(), **{source: TRIALS})
            with self.subTest(source=source):
                review = self.blocked("unreported_attempts", tries=16 if source == "log" else 1)
                self.assertEqual(set(review["power"]), {"status", "statement", "tries"})
                self.assertEqual(review["power"]["status"], "withheld")
                self.assertIn("Power is withheld", review["screen"])
                self.assertIn("Reconcile the attempt count", readiness._mark(review))
                for item in review["blockers"] + review["warnings"] + review["notes"]:
                    self.assertFalse({"chance", "required_mean", "chance_with_those"} & item["evidence"].keys())

    def test_clear_numbers_count_once_with_or_without_results(self):
        for words in (TRIALS, "Executed fifteen versions.", "15 versions were tried.",
                      "I conducted 15 trials.", "We tried fifteen distinct moving average strategies.",
                      "We tried 15 versions and crashed with no result.", "We ran 15 variants. All failed."):
            for count in (None, 0, 1, 15):
                with self.subTest(words=words, declared=count):
                    self.reset()
                    fields = {} if count is None else dict(variants_tried=count, kept_best=False)
                    self.file(row(words, **fields))
                    self.file(row(words, **fields))
                    issue, = self.before_use()
                    self.assertEqual(issue["evidence"]["shown"]["log"], 15)
                    self.assertEqual("conflicting_counts" in issue["evidence"], count in (0, 1))
                    trace, = issue["evidence"]["chronology"]
                    self.assertEqual((trace["counted"], trace["variants_tried"], trace["result_seen"]), (15, count, False))
                    self.assertEqual(trace["what"], words)
        self.blocked("unreported_attempts", tries=16)

    def test_covered_counts_and_explicit_zero_are_distinct(self):
        self.review.fixture(outside=15)
        for count in (None, 0, 14, 15):
            with self.subTest(count=count):
                self.reset()
                fields = {} if count is None else dict(variants_tried=count, kept_best=False)
                self.file(row(TRIALS, **fields))
                self.assertEqual(codes(self.before_use()), ["unreported_attempts"] if count in (0, 14) else [])
                self.assertEqual(self.review.screen()["power"]["tries"], 16)
        self.reset()
        self.file(row("We tried 8 versions."))
        self.file(row("We tried eight other variants.", at="2021-01-02"))
        self.blocked("unreported_attempts", tries=17)

    def test_one_explicit_attempt_counts_and_a_described_grid_is_not_a_tally(self):
        self.file(row("I tried one version."))
        self.blocked("unreported_attempts", tries=2)
        self.reset()
        self.file(row("Designed a 5 x 4 grid of windows and thresholds."))
        self.assertEqual(self.before_use(), [])
        self.assertEqual(self.review.screen()["power"]["tries"], 1)

    def test_an_echoed_total_is_one_reported_step_and_one_dispute(self):
        self.file(row(TRIALS), text=TRIALS, basis=TRIALS)
        self.blocked("unreported_attempts", tries=16)
        self.reset()
        self.file(row("I tried 15 thresholds."))
        self.assertEqual(codes(self.before_use()), ["unreported_attempts"])

    def test_no_attempt_is_inferred_from_negations_metadata_retries_or_a_citation(self):
        for words in ("We did not try 15 versions.", "We will try fifteen variants.", "We never tested 8 models.",
                      "Would you have tested 15 versions?", "Smith et al. tried 15 versions.", "We ran 16 unit tests.",
                      "We tried three times to read the header.", "I inspected 10 rows.", "15 versions were not run.",
                      "We considered trying 15 variants.", "We ran six tests in our test suite.", "I tried 15 versions of Python."):
            with self.subTest(words=words):
                self.reset()
                self.file(row(words, variants_tried=0, kept_best=False))
                self.assertEqual(self.before_use(), [])

    def test_action_extent_disputes_survive_the_training_warning(self):
        for words in (LATE, "I viewed this file through 2024.", "Plotted returns through 2023.",
                      "Read the entire dataset.", "I inspected all observations of this file."):
            with self.subTest(words=words):
                self.reset()
                self.file(row(words))
                found = self.blocked("earlier_look")
                evidence = found["blockers"][0]["evidence"]
                self.assertEqual((evidence["extent"], evidence["told"][0]["through"]), ("conflict", fixture.CUT))
                self.assertNotIn("earlier_look", codes(found["warnings"]))

    def test_clear_access_in_reports_and_bases_needs_a_time_bound(self):
        for words in (LATE, "I viewed this file through 2024.", "Viewed prices.", "We inspected all observations.",
                      "The entire file was examined.", "We viewed this file through 2021-08-30."):
            for source in ("text", "basis"):
                with self.subTest(words=words, source=source):
                    self.reset()
                    self.file(row(), **{source: words})
                    self.assertEqual(codes(self.before_use()), ["earlier_look"])
                    self.file(row())
                    self.assertEqual(codes(self.before_use()), ["earlier_look"])
        self.blocked("earlier_look")

    def test_honest_disclosures_stay_clear_in_all_three_sources(self):
        for words in ("I did not look at all rows of this file through 2024.", "We will read the data.",
                      "Read the header and checked record counts.", "I viewed only simulated prices.",
                      "I viewed returns for a different market.", "I read 5 rows from an unrelated dataset.",
                      "I viewed data in another file.", "We inspected the training rows through 2017.",
                      "We looked at all rows of this file through 2019-12-31.", "Viewed data dictionary.",
                      "I checked the number of rows.", "I inspected synthetic observations.",
                      "I inspected 15 rows in a synthetic dataset.", "These synthetic rows were inspected.",
                      "I opened the file to read column headers only.", "Before we viewed any data, we fixed the plan."):
            with self.subTest(words=words):
                self.reset()
                self.file(row(words), text=words, basis=words)
                self.assertEqual(self.before_use(), [])

    def test_related_reports_protect_both_exposure_and_confidentiality(self):
        private = "Internal note 931"
        for source in ("text", "basis", "log", "plan", "reason"):
            with self.subTest(source=source):
                self.reset()
                self.file(row())
                words = " ".join((private, LATE, TRIALS))
                if source == "log":
                    self.file(row(words), run="other")
                elif source == "plan":
                    self.review.plans["other-order"] = {"earlier_looks": [{"what": words, "through": fixture.CUT}]}
                elif source == "reason":
                    self.review.plans["other-order"] = {"effect_basis": words}
                else:
                    self.file(run="other", **{source: words})
                    self.file(run="other", text=META)
                with patch.object(readiness.gate, "governed", return_value=True):
                    issues = self.before_use()
                self.assertEqual(codes(issues), ["earlier_look"])
                self.assertNotIn(private, json.dumps(issues))
                self.assertNotIn(TRIALS, json.dumps(issues))
                self.assertNotIn(private, json.dumps(self.blocked("earlier_look")))

    def test_assumptions_set_before_observation_do_not_report_exposure(self):
        for phrase in ("any trade return was seen", "any market prices were viewed",
                       "a single value was read", "the first sample was inspected",
                       "the observations were examined", "data were accessed"):
            with self.subTest(phrase=phrase):
                self.reset()
                self.file(row())
                before = f"An estimate made before {phrase}: an effect of 0.2 points."
                after = before.replace("before", "after")
                self.review.order = support.rebuilt(self.review.order, evidence_plan={**self.review.plan, "effect_basis": before})
                self.review.record["brief_sha256"] = self.review.order["brief_sha256"]
                self.assertEqual(self.before_use(), [])
                self.review.order = support.rebuilt(self.review.order, evidence_plan={**self.review.plan, "effect_basis": after})
                self.review.record["brief_sha256"] = self.review.order["brief_sha256"]
                self.assertEqual(codes(self.before_use()), ["earlier_look"])
        self.reset()
        self.review.fixture()
        self.file(row("Viewed all rows before approval."))
        self.assertEqual(codes(self.before_use()), ["earlier_look"])
        self.reset()
        self.file(row(rows_through="2026-12-18"), text="Assumption made before any trade return was seen.")
        stop, = self.before_use()
        self.assertEqual(stop["evidence"]["latest_reported_day"], "2026-12-18")

    def test_same_data_tries_and_unrelated_data_looks_are_separate(self):
        self.file(row())
        self.file(row(TRIALS), text=TRIALS, basis=TRIALS, run="other")
        self.assertEqual(self.before_use(), [])
        self.assertEqual(self.review.screen()["power"]["tries"], 1)
        self.review.db.execute("UPDATE runs SET output=? WHERE id='other'",
                               (encode({"input_provenance": {"observations": {"dataset_id": "unrelated"}}}),))
        self.file(row(LATE), run="other", text=LATE, basis=LATE)
        self.assertEqual(self.before_use(), [])

    def test_text_only_attachment_from_an_earlier_run_is_checked_once(self):
        self.file(run="first", text=LATE)
        self.file(row())
        found = self.blocked("earlier_look")
        item, = found["blockers"][0]["evidence"]["told"]
        self.assertEqual(item["sentence"], LATE)
        self.reset()
        self.file(row(), basis=TRIALS)
        self.file(row())
        self.blocked("unreported_attempts")

    def test_same_day_or_later_alternative_cannot_reuse_an_opening(self):
        for at in (fixture.APPROVED, fixture.APPROVED[:10], None, fixture.OCCURRED):
            with self.subTest(at=at):
                self.reset()
                self.file(row(design="b"*64, at=at))
                self.blocked("changed_design")
        self.reset()
        self.file(row(design="b"*64, at="2021-02-03T11:22:59Z"))
        self.assertEqual(self.before_use(), [])

    def test_corrupt_storage_never_grants_a_recheck(self):
        for run in ("current", "other"):
            for change in (lambda d: d.update(cost_basis=" "), lambda d: d.update(cost_basis=3),
                           lambda d: d["log"][0].update(at="bad"), lambda d: d["log"][0].update(design={}),
                           lambda d: d["log"][0].update(what=" "), lambda d: d["log"][0].pop("at"),
                           lambda d: d["log"][0].update(rows_through="2024-02-30"),
                           lambda d: d.update(nothing_to_add="false"), lambda d: d.update(nothing_to_add=True)):
                with self.subTest(run=run, change=change):
                    self.reset()
                    self.file(row())
                    self.file(row(), run=run, change=change)
                    self.assertEqual(codes(self.before_use()), ["history_incomplete"])


if __name__ == "__main__":
    unittest.main()

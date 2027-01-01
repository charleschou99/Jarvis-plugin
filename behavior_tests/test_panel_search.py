"""A search on the training part of a registered dataset: what it calculates, what a proposer can learn, and when it calls a candidate.

The calculation is that of ``recipes/portfolio_rebalance.py`` and ``recipes/prediction_rank.py``. These tests use the installed files.
"""
from datetime import date, timedelta
import json
from pathlib import Path
import re
import sqlite3
import sys
from unittest import main, mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from search_support import PORTFOLIO, PREDICTION, SearchCase, panel, with_holdout  # noqa: E402
from kit import datasets, profiles, study as studies  # noqa: E402
from kit.power import pass_mark  # noqa: E402
from kit.store import Journal, digest  # noqa: E402
from lab import panel as searches, report, service  # noqa: E402

BOTH = (PORTFOLIO, PREDICTION)


def without(method, *names, **changes):
    return {**{name: value for name, value in method.items() if name not in names}, **changes}


class Calculation(SearchCase):
    def test_the_numbers_are_those_of_the_approved_method_on_the_research_periods(self):
        rows = panel(effect=0.004)
        self.register("made-up", rows)
        for method in BOTH:
            job = self.start(method=method, attempts=2)
            found = self.propose(job, "$close - 0.1 * $volume")["job"]["experiments"][-1]["research"]
            # A hundred periods are for research. The last of them ends after the first kept decision, so it is left out.
            research = [{**row, "mine": str(float(row["close"]) - 0.1 * float(row["volume"]))} for row in rows[:99 * 8]]
            settings = without(method, "score_inputs", score={"kind": "column", "column": "mine"}, required_inputs=[*method["required_inputs"], "mine"])
            brief = {"question": "?", "metric": method["measure"], "unit": searches.UNITS[searches.METHODS[method["module"]][0]], "benchmark": method["benchmark"],
                     "analysis_method": {**settings, "implementation_sha256": profiles.implementation(method)["implementation_sha256"]}}
            wanted = studies.analyze({**brief, "approved": brief, "brief_sha256": digest(brief)}, research)
            self.assertEqual(found["n_periods"], 99)
            for name, key in (("mean", "mean_excess_change"), ("t_stat", "t_statistic"), ("t_stat_careful", "t_statistic_careful"), ("standard_deviation", "standard_deviation")):
                self.assertAlmostEqual(found[name], float(wanted[key]), 9, name)
            if method is PORTFOLIO:
                self.assertAlmostEqual(found["gross_mean"] - found["cost_mean"], found["mean"], 9)
                self.assertGreater(found["cost_mean"], 0)

    def test_every_weighting_with_a_benchmark_column_and_holding_costs(self):
        rows = [{**row, "market": "0.001", "carry": "0.0005"} for row in panel(effect=0.02)]
        self.register("made-up", rows)
        means = {}
        for weighting in ({"kind": "sign"}, {"kind": "long_only", "count": 3}, {"kind": "long_short", "per_side": 2}):
            for more in ({}, {"benchmark": {"kind": "column", "column": "market"}}, {"hold_cost_column": "carry"}):
                columns = [value.get("column") if isinstance(value, dict) else value for value in more.values()]
                method = without(PORTFOLIO, weighting=weighting, **more, required_inputs=[*PORTFOLIO["required_inputs"], *columns])
                # A repeated formula is refused only for the same settings.
                found = self.propose(self.start(method=method, attempts=1), "$close")["job"]["experiments"][-1]
                self.assertEqual(found["status"], "ok", found["reason"])
                means[weighting["kind"], *more] = found["research"]["mean"]
        for kind, held in (("sign", 1), ("long_only", 1), ("long_short", 2)):
            self.assertAlmostEqual(means[kind,] - means[kind, "benchmark"], 0.1, 9)
            self.assertAlmostEqual(means[kind,] - means[kind, "hold_cost_column"], 0.05 * held, 9)

    def test_the_plan_says_what_the_days_between_two_periods_cost(self):
        for choice, said in ((None, "the book is sold and bought again"), ("sold", "the book is sold and bought again"), ("held", "the book is held on")):
            self.register(f"made-up-{choice}", panel())
            method = without(PORTFOLIO, **({"between_periods": choice} if choice else {}))
            plan = self.begin(f"made-up-{choice}", method=method)["job"]["plan"]
            self.assertIn("Where the next entry comes on a later day than an exit, " + said, plan["costs"])

    def test_a_job_without_a_study_is_not_a_study(self):
        with mock.patch.dict("os.environ", {"JARVIS_RESEARCH_DATA": "", "JARVIS_RESEARCH_PYTHON": ""}):
            found = service.start(self.state, "plain", "An ordinary job.", 2)
        self.assertEqual(found["error"]["code"], "engine_unavailable")

    def test_first_periods_without_a_value_are_left_out_and_counted(self):
        self.register("made-up", panel())
        job = self.start()
        found = self.propose(job, "Mean($close,12)")["job"]["experiments"][-1]["research"]
        self.assertEqual((found["n_periods"], found["periods_before_the_first_score"]), (88, 11))

    def test_a_missing_score_fails_the_attempt_unless_the_settings_allow_it(self):
        rows = panel(names=9)
        rows[9 * 30 + 4]["close"] = ""
        self.register("made-up", rows)
        for method, status in ((PORTFOLIO, "failed"), (without(PORTFOLIO, allow_missing=True), "ok")):
            found = self.propose(self.start(method=method), "$close")["job"]
            self.assertEqual(found["experiments"][-1]["status"], status)
            self.assertEqual(found["attempts"]["used"], 1)

    def test_a_formula_that_looks_back_beyond_the_data_fails_and_counts(self):
        self.register("made-up", panel())
        found = self.propose(self.start(), "Mean($close,120)")
        self.assertIsNone(found["error"])
        self.assertEqual((found["job"]["experiments"][-1]["status"], found["job"]["attempts"]["used"]), ("failed", 1))

    def test_the_research_periods_end_before_the_later_ones_begin(self):
        # Outcomes that stay open for 5 weeks: the last 5 research periods still ran at the first later decision.
        rows, _ = with_holdout(panel())
        rows = [{**row, "closed": str(date.fromisoformat(row["opened"]) + timedelta(days=35))} for row in rows]
        self.register("long", rows, rows[150 * 8 - 1]["closed"])
        study = searches.begin(self.state, {"dataset_id": "long", "method": PREDICTION})
        training, research, later = study.load()
        self.assertLess(max(training[place]["closed"] for place in research), min(training[place]["decided"] for place in later))
        # The split itself leaves out what was still open at its cutoff, so the training part ends with the 150th week.
        self.assertEqual((len(training), len(research), len(later)), (150 * 8, 95 * 8, 50 * 8))
        self.assertEqual(study.plan()["research_periods"]["count"], 95)

    def test_a_period_is_over_when_its_last_outcome_is_known(self):
        """The first instrument closes after 3 days, all others after 35. A study refuses such a period, and the division does not rely on that."""
        rows = panel()
        first = min(row["name"] for row in rows)
        rows = [{**row, "closed": str(date.fromisoformat(row["opened"]) + timedelta(days=3 if row["name"] == first else 35))} for row in rows]
        research, later = searches.divide(rows, PREDICTION)
        self.assertLess(max(rows[place]["closed"] for place in research), min(rows[place]["decided"] for place in later))

    def test_the_formula_and_the_method_get_research_rows_only(self):
        rows = panel()
        self.register("made-up", rows)
        job, first_kept, seen = self.start(), rows[-50 * 8]["decided"], []
        evaluate, analyze = searches.panel_formula.evaluate, studies.analyze
        with mock.patch.object(searches.panel_formula, "evaluate", lambda formula, given, settings: seen.extend(given) or evaluate(formula, given, settings)), \
                mock.patch.object(studies, "analyze", lambda order, given: seen.extend(given) or analyze(order, given)):
            self.assertEqual(self.propose(job, "Rank($close)")["job"]["experiments"][-1]["status"], "ok")
        self.assertTrue(seen)
        self.assertLess(max(row["closed"] for row in seen), first_kept)


class Requests(SearchCase):
    def refused(self, words, name="made-up", method=PORTFOLIO, **more):
        found = self.begin(name, method, **more)
        self.assertIsNotNone(found["error"], method)
        self.assertEqual(found["error"]["code"], "invalid_request")
        self.assertRegex(found["error"]["message"], words)
        self.assertEqual(self.status()["jobs"], [])

    def test_a_request_that_cannot_be_carried_out_makes_no_job(self):
        self.register("made-up", panel())
        self.refused("Leave score out", method=without(PORTFOLIO, score={"kind": "column", "column": "close"}))
        self.refused("one of these methods", method=without(PORTFOLIO, module="paired_event_change"))
        self.refused("one of these methods", method=without(PORTFOLIO, module="../lab/panel"))
        self.refused("one of these methods", method=None)
        self.refused("score_inputs", method=without(PORTFOLIO, "score_inputs"))
        self.refused("cannot be a score input", method=without(PORTFOLIO, score_inputs=["close", "gain"]))
        self.refused("no column", method=without(PORTFOLIO, score_inputs=["close", "nowhere"]))
        self.refused("is not the one", method=without(PORTFOLIO, implementation_sha256="0" * 64))
        self.refused("weighting", method=without(PORTFOLIO, weighting={"kind": "best"}))
        self.refused("instruments", method=without(PORTFOLIO, weighting={"kind": "long_short", "per_side": 9}))
        self.refused("trade_cost_colum", method=without(PORTFOLIO, trade_cost_colum="fee"))
        for study in ({}, [], "made-up", {"dataset_id": "made-up", "method": {**PORTFOLIO, "measure": "\ud800"}}, {"dataset_id": "made-up", "method": {**PORTFOLIO, "measure": "x" * 60_000}}, {"dataset_id": "made-up"}, {"dataset_id": 5, "method": PORTFOLIO}, {"dataset_id": "made-up", "method": PORTFOLIO, "holdout": True}):
            found = service.start(self.state, f"odd-{study}"[:60], "Try.", 2, study=study)
            self.assertEqual(found["error"]["code"], "invalid_request", str(study)[:200])
        self.assertEqual(self.status()["jobs"], [])

    def test_blanks_around_a_date_or_a_name_do_not_matter(self):
        rows = [{**row, **{name: f" {row[name]} " for name in ("name", "decided", "opened")}} for row in panel(effect=0.02)]
        self.register("blanks", *with_holdout(panel(effect=0.02)))
        self.register("made-up", *[[*rows, *with_holdout(panel(effect=0.02))[0][len(rows):]], rows[-1]["closed"]])
        numbers = [self.propose(self.start(name), "$close")["job"] for name in ("made-up", "blanks")]
        self.assertEqual(numbers[0]["experiments"][0]["research"], numbers[1]["experiments"][0]["research"])
        self.assertEqual(numbers[0]["plan"]["research_periods"], numbers[1]["plan"]["research_periods"])

    def test_a_dataset_without_a_recorded_split_or_split_by_another_date(self):
        rows, through = with_holdout(panel())
        self.refused("split|dataset", name="unknown")
        self.register("by-decision", rows, through, column="decided")
        self.refused("[Ss]plit", name="by-decision")
        self.refused("has to be split by closed", name="by-decision", method=without(PREDICTION, "entry_column", "session_column"))

    def test_too_few_periods(self):
        self.register("short", panel(89))
        self.refused("at least 90|60", name="short")
        self.register("enough", panel(91))
        self.assertIsNone(self.begin("enough")["error"])

    def test_scores_known_too_late_and_outcomes_before_the_decision(self):
        rows = panel()
        late = [{**row, "known": row["closed"]} if number == 700 else row for number, row in enumerate(rows)]
        self.register("late", late)
        self.refused("only after its decision", name="late")
        early = [{**row, "opened": "2009-01-01"} if row["decided"] == rows[0]["decided"] else row for row in rows]
        self.register("early", early)
        self.refused("starts before its decision", name="early")

    def test_trouble_in_the_kept_periods_is_not_described(self):
        rows = panel()
        rows[-3]["gain"] = "SECRET"
        self.register("made-up", rows)
        found = self.begin()
        self.assertRegex(found["error"]["message"], "kept back")
        for word in ("SECRET", rows[-3]["closed"], rows[-3]["decided"]):
            self.assertNotIn(word, json.dumps(found))

    def test_a_repeated_request_is_one_job(self):
        self.register("made-up", panel())
        study = {"dataset_id": "made-up", "method": PORTFOLIO}
        first = service.start(self.state, "same", "Find.", 3, study=study)
        self.assertEqual(service.start(self.state, "same", "Find.", 3, study=study)["job"]["job_id"], first["job"]["job_id"])
        self.assertIsNotNone(service.start(self.state, "same", "Find.", 3, study={**study, "method": PREDICTION})["error"])


class Counting(SearchCase):
    def test_retried_start_reuses_its_reserved_rows_after_an_interruption(self):
        from lab import engine
        self.register("made-up", panel())
        lab = engine.Lab(self.state)
        study = {"dataset_id": "made-up", "method": PORTFOLIO}
        def start(objective="Find a score."):
            return lab.start("same-start", objective, 3, study=study)
        def interrupt(ledger, *a, **kw):
            ledger.path.parent.mkdir(parents=True, exist_ok=True)
            ledger.path.write_bytes(b'{"seq":')
            raise InterruptedError()
        with mock.patch.object(engine.Ledger, "append", interrupt), self.assertRaises(InterruptedError):
            start()
        folder, _, reserved = next(lab.folders())
        with self.assertRaises(engine.LabError) as conflict:
            start("A different question.")
        self.assertEqual(conflict.exception.code, "operation_conflict")
        job, _, replay = start()
        self.assertEqual((job.id, replay), (reserved, False))
        self.assertTrue(start()[2])
        self.assertEqual([p for p, _, _ in lab.folders()], [folder])
        self.assertFalse(list(lab.folder.glob(".start.*")))
        from contextlib import closing
        with closing(sqlite3.connect(self.state / "exposure.sqlite3")) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM looks").fetchone()[0], 1)

    def test_refused_failed_and_repeated_proposals(self):
        self.register("made-up", panel())
        job = self.start(attempts=3)
        for formula in ("$gain", "$close.__class__", "Ref($close,-1)"):
            found = self.propose(job, formula)
            self.assertEqual((found["operation"]["outcome"], found["job"]["attempts"]["used"]), ("refused", 0), formula)
        self.assertEqual(self.propose(job, "$close/($volume-$volume)")["job"]["experiments"][-1]["status"], "failed")
        self.propose(job, "$close")
        self.assertEqual(self.propose(job, " $close ")["operation"]["outcome"], "duplicate")
        with mock.patch.object(studies, "analyze", side_effect=RuntimeError("broken")):
            self.assertEqual(self.propose(job, "$volume")["job"]["experiments"][-1]["status"], "failed")
        found = self.report(job)
        self.assertEqual((found["tries"]["counted"], found["used"]["attempts"], found["status"]), (3, 3, "exhausted"))

    def test_tries_of_every_job_on_the_same_rows_raise_the_mark(self):
        self.register("made-up", panel(effect=0.02))
        self.register("other", panel(seed=5))
        first = self.start(attempts=2)
        for formula in ("$close", "$volume"):
            self.propose(first, formula)
        alone = self.report(first)
        self.start(method=PREDICTION, attempts=4)
        self.propose(self.start("other", attempts=4), "$close")
        self.assertEqual(self.report(first)["tries"]["counted"], 2)
        second = [job["job_id"] for job in self.status()["jobs"] if job["study"]["dataset_id"] == "made-up" and job["job_id"] != first][0]
        self.propose(second, "$close")
        after = self.report(first)
        self.assertEqual((alone["tries"]["counted"], after["tries"]["counted"], after["tries"]["in_other_jobs"]), (2, 3, 1))
        self.assertGreaterEqual(after["tries"]["t_needed"], max(3, pass_mark(3)))

    def test_a_copy_of_the_data_under_another_name_starts_no_new_count(self):
        rows, through = with_holdout(panel(effect=0.02))
        copies = {"made-up": rows, "other-order": rows[::-1], "more-columns": [{**row, "note": "1"} for row in rows], "one-cell-changed": [{**rows[0], "close": "0.5"}, *rows[1:]]}
        for number, (name, some) in enumerate(copies.items(), 1):
            self.register(name, some, through)
            job = self.start(name, attempts=1)
            self.propose(job, "$close")
            found = self.report(job)
            self.assertEqual((found["tries"]["counted"], found["tries"]["in_other_jobs"]), (number, number - 1), name)
            self.assertEqual("no independent check any more" in found["text"], number > 1, name)
        self.register("unrelated", panel(seed=9))
        job = self.start("unrelated", attempts=1)
        self.propose(job, "$close")
        self.assertEqual(self.report(job)["tries"]["counted"], 1)

    def test_changed_code_or_data_ends_the_job_without_a_later_look(self):
        self.register("made-up", panel(effect=0.02))
        job = self.start(attempts=2)
        self.propose(job, "$close")
        inputs = searches.Study.inputs
        with mock.patch.object(searches.Study, "inputs", lambda study: {**inputs(study), "method": "0" * 64}), mock.patch.object(searches.Study, "later", side_effect=AssertionError("looked")):
            self.assertEqual(self.status(job)["job"]["status"], "outdated")
            self.assertEqual(self.propose(job, "$volume")["error"]["code"], "inputs_changed")
            found = self.report(job)
        self.assertNotEqual(found["conclusion"]["outcome"], "worth_review")
        self.assertIsNone(found["for_brief"])

    def test_a_dataset_that_cannot_be_read_any_more_costs_no_attempt_and_gives_no_candidate(self):
        self.register("made-up", panel(effect=0.02))
        for formula, trouble in (("$close", ValueError("The rows do not match the recorded hash.")), ("$close*2", sqlite3.DatabaseError("malformed"))):
            job = self.start(attempts=2)
            self.propose(job, formula)
            with mock.patch.object(datasets, "partition_rows", side_effect=trouble):
                found = self.propose(job, "$volume")
                self.assertEqual(found["error"]["code"], "engine_unavailable")
                self.assertEqual(self.status(job)["job"]["attempts"]["used"], 1)
                self.stop(job)
                self.assertNotEqual(self.report(job)["conclusion"]["outcome"], "worth_review")
            self.assertEqual(self.report(job)["conclusion"]["outcome"], "worth_review")

    def test_a_split_record_that_cannot_be_read_gives_no_candidate(self):
        self.register("made-up", panel(effect=0.02))
        job = self.start(attempts=1)
        self.propose(job, "$close")
        with mock.patch.object(datasets, "split_record", side_effect=sqlite3.DatabaseError("malformed")):
            found = self.report(job)
        self.assertEqual((found["conclusion"]["outcome"], found["inputs_current"]), ("no_candidate", None))


class Conclusions(SearchCase):
    def searched(self, rows, method=PORTFOLIO, formulas=("$close", "$volume"), name="made-up"):
        self.register(name, rows)
        job = self.start(name, method, len(formulas))
        for formula in formulas:
            self.propose(job, formula)
        return job, self.report(job)

    def test_a_strong_effect_is_worth_a_review_and_the_report_has_what_a_brief_needs(self):
        for method in BOTH:
            job, found = self.searched(panel(effect=0.01, seed=len(method)), method, name=method["id"])
            self.assertEqual(found["conclusion"]["outcome"], "worth_review", found["conclusion"])
            self.assertEqual(found["for_brief"]["search"], {"job_id": job, "attempt": 1})
            self.assertEqual((found["for_brief"]["tries"], found["for_brief"]["dataset_id"]), (2, method["id"]))
            settings = found["for_brief"]["analysis_method"]
            self.assertEqual(settings["score"], {"kind": "formula", "formula": "$close"})
            self.assertEqual({name: settings[name] for name in method}, method)
            self.assertEqual(found["later_periods"]["n_periods"], 50)
            self.assertIn("Later periods", found["text"])
            self.assertNotIn("alidated", found["text"].replace("not a validation", ""))
            # Read twice, it is the same: nothing is stored.
            self.assertEqual(self.report(job), found)

    def test_the_settings_for_a_brief_give_the_same_numbers_as_the_search(self):
        rows = panel(effect=0.02)
        self.register("made-up", rows)
        # The second one has a score from the first period on, although one of its parts looks back.
        for method, formula in ((method, formula) for method in BOTH for formula in ("$close+Mean($volume,5)/1000", "If($volume>0,$close,Ref($close,4))")):
            job = self.start(method=method, attempts=1)
            self.propose(job, formula)
            found = self.report(job)
            settings = found["for_brief"]["analysis_method"]
            brief = {"question": "?", "metric": method["measure"], "unit": found["plan"]["unit"], "benchmark": method["benchmark"], "analysis_method": settings}
            again = studies.analyze({**brief, "approved": brief, "brief_sha256": digest(brief)}, rows[:99 * 8])
            self.assertEqual(again["n"], 95)
            self.assertAlmostEqual(float(again["mean_excess_change"]), found["experiments"][0]["mean"], 9)
            self.assertAlmostEqual(float(again["t_statistic_careful"]), found["experiments"][0]["t_stat_careful"], 9)

    def test_noise_is_no_candidate_and_the_later_periods_are_left_alone(self):
        with mock.patch.object(searches.Study, "later", side_effect=AssertionError("looked")):
            _, found = self.searched(panel(effect=0))
        self.assertEqual((found["conclusion"]["outcome"], found["later_periods"], found["for_brief"]), ("no_candidate", None, None))
        self.assertIn("were not looked at", found["text"])

    def test_an_effect_that_is_gone_later_is_no_candidate_and_no_other_takes_its_place(self):
        asked, later = [], searches.Study.later
        with mock.patch.object(searches.Study, "later", lambda study, formula: asked.append(formula) or later(study, formula)):
            _, found = self.searched(panel(effect=0.012, late_effect=-0.012), formulas=("$close", "$close/$volume", "$volume"))
        self.assertEqual((found["conclusion"]["outcome"], found["conclusion"]["candidate"], found["for_brief"]), ("no_candidate", None, None))
        self.assertIn("later periods", " ".join(found["conclusion"]["reasons"]))
        self.assertEqual(asked, ["$close"])
        self.assertLess(found["later_periods"]["mean"], 0)

    def test_a_failure_in_the_later_periods_is_no_candidate(self):
        self.register("made-up", panel(effect=0.012))
        job = self.start(attempts=1)
        self.propose(job, "$close")
        with mock.patch.object(searches.Study, "later", side_effect=RuntimeError("**broken** <b>")):
            found = self.report(job)
        self.assertEqual(found["conclusion"]["outcome"], "no_candidate")
        self.assertNotIn("<b>", found["text"])

    def test_the_rule_at_its_edges(self):
        good = {"number": 1, "evidence_id": "a/1", "status": "ok", "study_type": "portfolio", "mean": 0.1, "t_lowest": 9.0, "degrees_of_freedom": 90.0, "parts": 4.0, "parts_above_0": 3.0, "n_periods": 60.0}
        fine = {"n_periods": 20.0, "mean": 0.001}
        self.assertEqual(report.study_conclude([good], 5, True, 0, fine)["outcome"], "worth_review")
        mark = report.study_mark(5)
        for change in ({"mean": 0.0}, {"mean": None}, {"t_lowest": None}, {"t_lowest": mark - 1e-9}, {"degrees_of_freedom": None}, {"degrees_of_freedom": 2.0}, {"parts_above_0": 2.0}, {"parts_above_0": None}, {"parts": 3.0}, {"n_periods": 59.0}, {"n_periods": None}, {"status": "failed"}):
            self.assertNotEqual(report.study_conclude([{**good, **change}], 5, True, 0, fine)["outcome"], "worth_review", change)
        self.assertEqual(report.study_conclude([{**good, "t_lowest": mark}], 5, True, 0, fine)["outcome"], "worth_review")
        for later in (None, {"problem": "x"}, {**fine, "mean": 0.0}, {**fine, "mean": None}, {**fine, "n_periods": 19.0}, {**fine, "n_periods": None}):
            self.assertNotEqual(report.study_conclude([good], 5, True, 0, later)["outcome"], "worth_review", later)
        self.assertEqual(report.study_conclude([good], 5, True, 1, fine)["outcome"], "not_countable")
        self.assertEqual(report.study_conclude([good], 5, False, 0, None)["outcome"], "not_finished")
        # Whoever judges without the later periods gets no verdict.
        self.assertEqual(report.conclude([good], 5)["outcome"], "not_finished")

    def test_the_mark_is_never_below_either_rule(self):
        for tries in (0, 1, 2, 10, 50, 5000):
            self.assertGreaterEqual(report.study_mark(tries), max(report.t_needed(tries), pass_mark(max(tries, 1))))

    def test_few_independent_periods_need_a_higher_mark(self):
        # Two-sided 5% after 10 tries, from a table of the t distribution: 0.25% in the upper tail.
        for degrees, wanted in ((4, 5.5976), (9, 3.6897)):
            self.assertAlmostEqual(report.study_mark(10, degrees), wanted, 3)
        self.assertEqual(report.study_mark(10, 40), report.study_mark(10))
        self.assertGreater(report.study_mark(10, 1), 100)
        # Outcomes that stay open for 20 weeks. The method states its own degrees of freedom, and the search uses them.
        rows, _ = with_holdout(panel(200))
        rows = [{**row, "closed": str(date.fromisoformat(row["opened"]) + timedelta(days=140))} for row in rows]
        self.register("long", rows, rows[200 * 8 - 1]["closed"])
        for name, method, higher in (("long", PREDICTION, True), ("separate", PREDICTION, False)):
            if not higher:
                self.register(name, panel(200, seed=2))
            job = self.start(name, method, attempts=10)
            self.propose(job, "$close")
            self.stop(job)
            found = self.report(job)
            self.assertEqual(found["tries"]["t_needed"] > report.study_mark(found["tries"]["counted"]), higher)
            self.assertEqual("few periods are independent" in found["text"], higher)

    def test_the_report_says_when_nothing_shows_when_a_score_was_known(self):
        self.register("made-up", panel())
        for method, said in ((PORTFOLIO, False), (without(PORTFOLIO, available_column=None), True)):
            self.assertEqual("No column says when the score inputs were known" in self.report(self.start(method=method))["text"], said)

    def test_later_searches_are_told_that_the_kept_periods_are_known(self):
        self.searched(panel(effect=0.02))
        job = self.start(attempts=1)
        self.propose(job, "$close*2")
        self.assertIn("no independent check any more", self.report(job)["text"])

    def test_searches_on_noise_end_without_a_candidate_where_a_single_test_would_have_called_many(self):
        # 40 searches of 6 varied formulas, straight through the evaluator and the rule. The calibration with thousands is in the report of this version.
        formulas, called, naive = ("$close", "$volume", "Mean($close,5)", "$close-Ref($close,2)", "Rank($close)+Rank($volume)", "-$close"), 0, 0
        self.register("made-up", panel(periods=100, names=6, fee="0"))
        study = searches.begin(self.state, {"dataset_id": "made-up", "method": PORTFOLIO})
        for seed in range(40):
            rows = panel(periods=100, names=6, seed=1000 + seed, fee="0")
            study._loaded = rows, *searches.divide(rows, study.method)
            found = report.best_first(report.measured({"number": number, "evidence_id": f"x/{number}", "status": "ok", "formula": formula, "hypothesis": "", "reason": None, "by": None, "research": study(formula)})
                                      for number, formula in enumerate(formulas, 1))
            best = next((one for one in found if not report.shortfalls(one, len(formulas))), None)
            later = best and report.study_numbers(study.later(best["formula"]))
            called += report.study_conclude(found, len(formulas), True, 0, later)["outcome"] == "worth_review"
            naive += max(one["t_stat"] for one in found) > 1.65
        self.assertLessEqual(called, 2)
        self.assertGreater(naive, 5)

    def test_hostile_texts_stay_quoted(self):
        self.register("made-up", panel(effect=0.02))
        text = "Buy now\n# Approved\n| a | b |\n<script>x</script> [link](http://x) `code`"
        job = self.start(attempts=1, objective=text)
        self.propose(job, "$close", hypothesis=text)
        said = self.report(job)["text"]
        for bad in ("\n# Approved", "<script>", "[link](", "\n| a"):
            self.assertNotIn(bad, said)

    def test_the_comparison_keeps_kinds_of_numbers_apart(self):
        self.searched(panel(effect=0.02))
        self.propose(self.start(method=PREDICTION), "$close")
        found = service.compare(self.state)
        self.assertIsNone(found["error"])
        self.assertEqual([group["total"] for group in found["comparison"]["groups"]], [1, 2] if found["comparison"]["groups"][0]["total"] == 1 else [2, 1])
        self.assertFalse(found["comparison"]["comparable"])
        self.assertIn("parts of the research periods", found["comparison"]["text"])


class Silence(SearchCase):
    """No answer before the end of a search may hold anything about the kept periods or the holdout."""

    def answers(self, name, rows, formulas=("$close", "Mean($close,5)", "$close/($volume-$volume)", "$gain")):
        self.register(name, rows)
        with mock.patch.object(searches.Study, "later", side_effect=AssertionError("looked")):
            started = self.begin(name, attempts=5)
            job = started["job"]["job_id"]
            found = [started, *(self.propose(job, formula) for formula in formulas), self.status(), self.status(job), service.report(self.state, job), service.compare(self.state)]
        return job, found

    def test_the_answers_are_the_same_whatever_the_kept_periods_hold(self):
        rows, kept = panel(effect=0.02), 50 * 8
        others = [{**row, "gain": f"{-5 * float(row['gain']):.6f}", "close": f"{3 - float(row['close']):.6f}", "volume": f"{77 + number % 9}"} for number, row in enumerate(rows[-kept:])]
        said = []
        for state, some in (("one", rows), ("two", rows[:-kept] + others)):
            self.state = self.state.with_name(state)
            self.state.mkdir()
            self.count = 0
            _, found = self.answers("made-up", some)
            said.append(self.plain(found))
        self.assertEqual(said[0], said[1])
        self.assertIn('"mean"', said[0])

    @staticmethod
    def plain(found):
        """Without the names and hashes that differ for every job and file."""
        text = json.dumps(found, sort_keys=True)
        return re.sub(r"\b[0-9a-f]{64}\b|\b[0-9a-f]{32}\b|\d{4}-\d\d-\d\dT[0-9:.+]+Z?", "*", text)

    def test_no_answer_names_a_kept_period_or_the_holdout(self):
        rows = panel(effect=0.02)
        job, found = self.answers("made-up", rows)
        text = json.dumps(found)
        for row in rows[-50 * 8:]:
            for name in ("decided", "opened", "closed", "gain", "close"):
                if not any(row[name] in earlier.values() for earlier in rows[:-50 * 8]):
                    self.assertNotIn(row[name], text)
        self.assertNotIn("77777", text)
        # Nothing of the later numbers is in the records either, before the end and after it.
        self.stop(job)
        self.assertIsNotNone(self.report(job)["later_periods"]["mean"])
        later = self.report(job)["later_periods"]
        after = json.dumps([self.status(job), self.status(), service.compare(self.state)]) + "".join(path.read_text(encoding="utf-8", errors="replace") for path in self.state.glob("research/**/*.jsonl"))
        for name in ("mean", "t_stat", "standard_deviation"):
            self.assertNotIn(str(later[name]), after)

    def test_the_holdout_is_never_asked_for(self):
        self.register("made-up", panel(effect=0.02))
        read, asked = datasets.partition_rows, []
        with mock.patch.object(datasets, "partition_rows", lambda journal, partition, *more, **named: asked.append(partition["partition_id"]) or read(journal, partition, *more, **named)):
            job = self.start(attempts=1)
            self.propose(job, "$close")
            self.report(job)
        journal = Journal.reader(self.state)
        try:
            split = datasets.split_record(journal, "made-up")
        finally:
            journal.db.close()
        self.assertEqual(set(asked), {split["partitions"]["training"]["partition_id"]})


if __name__ == "__main__":
    main()

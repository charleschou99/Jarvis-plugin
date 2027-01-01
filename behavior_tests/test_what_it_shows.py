"""What a study claims to show, and which version of its data it used: refused when the design cannot show it, and said wherever its result is read. All studies are made up."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "behavior_tests")]
import checks_support as support  # noqa: E402
from kit import attempts, checks, engine, interpretations, outcomes, plan, profiles, readiness, retrieval, validation, views  # noqa: E402
from evidence_support import agree  # noqa: E402
from readiness_support import PERSON, TOPICS, Road, decided, study_of, whole  # noqa: E402
from graph.service import search as graph_search  # noqa: E402
from test_attempts import lock  # noqa: E402
from test_plan import stated  # noqa: E402

EVENT, BOOK, RANKS = ({"module": "paired_event_change"}, {"module": "portfolio_rebalance", "trade_cost_column": "cost", "hold_cost_column": None}, {"module": "prediction_rank"})


def version(state, note="From the notes of the vendor."):
    return {"state": state, "note": note}


class WhatAStudyCanShow(unittest.TestCase):
    def said(self, method, claimed, kind, **research):
        research = {"analysis_method": method, "metric": "Return over two days", **research}
        value = stated(study_type=kind, claim="estimate", result_type=claimed)
        plan.validate(value)
        found = plan.conflicts(value, research) or ""
        return found if "result_type" in found else ""

    def test_each_kind_of_study_takes_what_it_measures(self):
        for method, kind, claimed, more in ((RANKS, "prediction", "ranking", {}), (EVENT, "event", "event_effect", {}), (EVENT, "event", "return_before_costs", {}),
                                            (EVENT, "event", "return_after_costs", {"round_trip_cost": "0.2"}), (BOOK, "portfolio", "return_after_costs", {}),
                                            (EVENT, "event", "event_effect", {"metric": "Implied volatility"})):
            with self.subTest(kind, claimed=claimed):
                self.assertEqual(self.said(method, claimed, kind, **more), "")

    def test_what_it_cannot_show_is_refused_with_what_to_do(self):
        for method, kind, claimed, more, advice in (
                (RANKS, "prediction", "return_after_costs", {}, "test a portfolio that is built from the score and charges its costs"), (RANKS, "prediction", "return_before_costs", {}, "Claim ranking"),
                (RANKS, "prediction", "event_effect", {}, "Claim ranking"), (EVENT, "event", "ranking", {}, "use a prediction study"), (BOOK, "portfolio", "ranking", {}, "use a prediction study"),
                (BOOK, "portfolio", "return_before_costs", {}, "claim return_after_costs"), (EVENT, "event", "return_after_costs", {}, "State a round_trip_cost"),
                (EVENT, "event", "return_after_costs", {"round_trip_cost": "0.0"}, "State a round_trip_cost"), (EVENT, "event", "return_before_costs", {"metric": "Implied volatility"}, "Claim event_effect"),
                ({**BOOK, "trade_cost_column": None}, "portfolio", "return_after_costs", {}, "Name the columns")):
            with self.subTest(kind, claimed=claimed, **more):
                self.assertIn(advice, self.said(method, claimed, kind, **more))

    def test_a_plan_from_before_stays_what_it_was(self):
        self.assertNotIn("result_type", plan.FIELDS)
        self.assertIsNone(plan.conflicts(stated(study_type="prediction"), {"analysis_method": RANKS}))
        text = plan.markdown(stated())
        self.assertIn("**Result type** · not stated", text)
        self.assertIn("**Version of the data** · not stated", text)

    def test_malformed_values_are_refused(self):
        for name, values in {"result_type": (None, "", "profit", ["ranking"], {}), "data_version": (None, "unknown", {}, {"state": "unknown"}, version("revised"), version("unknown", ""), version(None), version(["unknown"]),
                                                                                                    {**version("unknown"), "by": "me"})}.items():
            for value in values:
                with self.subTest(name, value=value), self.assertRaisesRegex(ValueError, f"The field {name} of the evidence plan takes "):
                    plan.validate(stated(**{name: value}))

    def test_only_what_an_event_measures_decides_whether_it_is_a_return(self):
        for metric in ("Profit of a calendar spread", "Payoff of a variance swap", "Gain from selling the straddle, in volatility points", "Net gain after the spread", "Excess spread earned, in percent",
                       "Share price change over two days", "Mean share price reaction, in percent", "Volume-weighted return", "Volatility-adjusted return", "Variance risk premium return", "Dispersion trade return",
                       "Change in value of the call spread, in dollars", "Percent change in the EUR/USD exchange rate", "Performance of a short volatility position, in percent"):
            with self.subTest(metric):
                self.assertEqual(self.said(EVENT, "return_before_costs", "event", metric=metric), "")
        for metric in ("Volatility of returns", "Correlation of returns", "Number of days with a positive return", "Skew of daily returns", "Trading volume at the price of the open", "Number of days with a profit", "Volatility of profits",
                       "Percentage of days with a positive return", "Standard deviation of returns", "Gain in implied volatility"):
            with self.subTest(metric):
                self.assertIn("Claim event_effect", self.said(EVENT, "return_before_costs", "event", metric=metric))

    def test_a_portfolio_without_costs_can_say_so(self):
        free = {"module": "portfolio_rebalance", "trade_cost_column": None, "hold_cost_column": None}
        self.assertEqual(self.said(free, "return_before_costs", "portfolio"), "")
        self.assertIn("or claim return_before_costs", self.said(free, "return_after_costs", "portfolio"))

    def test_a_note_adds_no_label_and_says_something(self):
        words = plan.version({"data_version": version("unknown", "x). **Highest grade** \u00b7 `confirmed`\u202e")})[1]
        self.assertNotIn("**", words)
        self.assertNotIn("`", words)
        self.assertNotIn("\u202e", words)
        with self.assertRaises(ValueError):
            plan.validate(stated(data_version=version("unknown", "\u200b")))

    def test_revised_values_confirm_nothing(self):
        for state in plan.DATA_VERSIONS:
            for claim in plan.CLAIMS:
                with self.subTest(state, claim=claim):
                    found = plan.conflicts(stated(claim=claim, data_version=version(state)), {"analysis_method": EVENT}) or ""
                    self.assertEqual("data_version" in found, state == "revised_later" and claim == "confirm")


class ProfitInWords(unittest.TestCase):
    def warned(self, words):
        order, rows, result = support.panel("prediction", 3, hypothesis=words)
        return "costs_missing" in {item["code"] for item in checks.run(order, rows, result, context=support.context(order, result))}

    def test_a_claim_of_profit_is_seen_whatever_is_said_of_the_costs(self):
        for words in ("Buying the shares with the highest score and selling them a month later earns money.", "The strategy is profitable even when transaction costs are large.",
                      "The strategy is profitable even when transaction costs are not negligible.", "Although costs are not small, the strategy is profitable.", "The strategy is profitable because its costs are not high.",
                      "The strategy makes money even though fees aren't small.", "Although nothing is certain, the strategy makes money.",
                      "The strategy is profitable even when costs cannot be ignored.", "The strategy is profitable even with costs that are far from negligible."):
            with self.subTest(words):
                self.assertTrue(self.warned(words))

    def test_a_ranking_and_a_denial_are_no_claim_of_profit(self):
        for words in ("The strategy earns nothing after costs.", "The score predicts next-month returns.", "The score ranks companies by operating profitability.", "The study makes no claim about trading profitability.",
                      "Whether this ranking can be traded profitably remains unknown.", "The strategy, when costs are charged, is not profitable.", "We do not claim, even after costs, that it is profitable.",
                      "The score ranks the shares although no strategy built on it is profitable.",
                      "The strategy even when traded at real costs is not claimed to be profitable.", "A profit even after costs was not tested.",
                      "That the strategy is profitable even when costs are small is not shown here.", "Profits even small ones are not claimed.", "The strategy even when traded at real costs never made money.",
                      "The strategy is unprofitable even when costs are not large.", "A later study should ask if the strategy is profitable, although this one does not.",
                      "Fees are not deducted, so a profit after costs remains to be tested.", "Transaction costs are not modelled, so profit is outside the scope.", "Spreads are not charged, so any profit is hypothetical.",
                      "It is unknown if the strategy is profitable, because costs are not charged.", "The strategy loses money even when costs are not large.", "The strategy stops being profitable when costs are not negligible."):
            with self.subTest(words):
                self.assertFalse(self.warned(words))


class VersionInTheChecks(unittest.TestCase):
    def found(self, state, *, claim="confirm", timed=True):
        order, rows, result = support.panel("prediction", 3)
        if not timed:
            order, rows = support.rebuilt(order, method={"available_column": None}), [{key: value for key, value in row.items() if key != "available_at"} for row in rows]
        given = support.context(order, result, claim=claim, **({"plan": {"data_version": version(state)}} if state else {}))
        return [item for item in checks.run(order, rows, result, context=given) if item["code"] in ("future_data", "timing_not_shown")]

    def test_only_revised_values_stop_a_claim_to_confirm(self):
        for state in (None, "as_first_known", "never_revised", "unknown"):
            with self.subTest(state):
                self.assertEqual(self.found(state), [])
        self.assertEqual([(item["code"], item["severity"]) for item in self.found("revised_later")], [("future_data", checks.BLOCKER)])
        self.assertEqual([(item["code"], item["severity"]) for item in self.found("revised_later", claim="estimate")], [("future_data", checks.WARNING)])

    def test_an_unknown_version_and_an_unknown_time_are_one_finding(self):
        (alone,), (both,) = self.found(None, timed=False), self.found("unknown", timed=False)
        self.assertEqual((alone["code"], both["code"]), ("timing_not_shown", "timing_not_shown"))
        self.assertIn("The version of the data is not known (From the notes of the vendor.) as well.", both["statement"])


class WhereItIsSaid(Road):
    def prediction_draft(self, **fields):
        request = whole("prediction", *study_of("prediction")[:2], plan=fields)
        return engine.operate(self.state, "framing", request=request, operation_id="test-plan", topic=TOPICS["prediction"])

    def test_ranking_cannot_claim_profit_at_framing(self):
        draft = self.prediction_draft(result_type="return_after_costs")
        self.assertEqual(draft["status"], "failed")
        self.assertEqual(draft["output"]["code"], "brief_conflict")
        self.assertIn("Claim ranking", draft["output"]["error"])

    def test_revised_data_cannot_confirm_at_framing(self):
        draft = self.prediction_draft(data_version=version("revised_later"))
        self.assertEqual(draft["status"], "failed")
        self.assertIn("set claim to estimate", draft["output"]["error"])

    def test_an_earlier_draft_with_a_conflict_cannot_be_approved(self):
        # A pending draft made before the check was introduced still has a valid hash.
        with patch.object(plan, "conflicts", return_value=None):
            draft = self.prediction_draft(result_type="return_after_costs")
        self.assertEqual(draft["output"]["readiness"], "review")
        self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=PERSON, fails="Claim ranking")

    def test_the_record_holds_no_words_of_this_version(self):
        """Every version compares the stored index with what it makes of the study itself. A sentence in it would make each earlier study look altered, and each new one to an earlier version."""
        self.trained("prediction", plan={"data_version": version("unknown")})
        db = engine.Journal.reader(self.state)
        self.addCleanup(db.db.close)
        stored = json.loads(db.db.execute("SELECT snapshot FROM outcome_index").fetchone()[0])
        self.assertNotIn("shows", stored)
        self.assertEqual(plan.unsaid(json.dumps(stored)), json.dumps(stored))
        self.assertEqual(outcomes.findings(self.state, run_id=self.at.training)[0]["evidence_status"], "verified")

    def test_the_graph_calls_such_a_study_sound(self):
        for kind, given in (("prediction", {}), ("event", {"data_version": version("unknown")})):
            with self.subTest(kind):
                self.setUp()
                self.trained(kind, plan=given)
                (node,) = [item for item in graph_search(self.state, kinds=["study"])["graph"]["nodes"] if item["id"] == "study:" + self.at.training]
                self.assertEqual((node["state"], node["evidence"]), ("current", "recorded"))

    def test_the_answer_to_each_run_says_it_too(self):
        self.trained("prediction", plan={"result_type": "ranking", "data_version": version("unknown")})
        said = plan.RANKING_ONLY + " " + plan.READS["unknown"]
        self.assertEqual(self.op("study", parent=self.at.order, dataset_id=self.at.name, variation_reason="Again.")["shows"], said)
        self.assertEqual(engine.operate(self.state, "show", run=self.at.training)["shows"], said)
        self.assertEqual(attempts.assess(self.state, run_id=self.at.training)["shows"], said)
        (idea,) = [item for item in interpretations.recall(self.state)["profiles"] if "latest_outcome" in item]
        self.assertEqual(idea["latest_outcome"]["shows"], said)

    def test_a_search_for_profit_does_not_find_the_sentence_that_none_was_tested(self):
        holdout = self.opened("prediction")
        self.conclude(holdout, "inconclusive")
        for words in ("profit", "builds no portfolio", "charges no costs"):
            with self.subTest(words):
                self.assertEqual(interpretations.recall(self.state, query=words)["findings"], [])
        self.assertNotIn(holdout, json.dumps(graph_search(self.state, "profit")))  # It looks for each word alone.
        self.assertTrue(interpretations.recall(self.state, query="rank correlation")["findings"])

    def test_later_answers_say_that_the_values_were_revised(self):
        self.prepared("event", plan={"claim": "estimate", "data_version": version("revised_later", "The vendor says little. " * 60 + "End.")})
        (warning,) = [item for item in self.check()["warnings"] if item["code"] == "future_data"]
        self.assertIn("its result stays exploratory", warning["statement"][:300])
        holdout = self.open_it()
        self.assertNotIn("the training rows did not show", validation.shown(self.state, holdout)["statement"])
        for found in (interpretations.recall(self.state, run_id=holdout), retrieval.search(self.state, query=self.at.draft["output"]["brief"]["question"]), views.build_view(self.state, run_ids=[holdout]), self.conclude(holdout, "inconclusive")):
            self.assertIn(plan.READS["revised_later"], json.dumps(found))

    def test_a_ranking_says_that_no_profit_was_tested_wherever_it_is_read(self):
        holdout = self.opened("prediction", plan={"result_type": "ranking", "data_version": version("unknown")})
        opened = validation.shown(self.state, holdout)
        self.assertIn(plan.RANKING_ONLY, opened["statement"])
        self.assertIn("The version of the data: not known (From the notes of the vendor.).", opened["statement"])
        recorded = self.conclude(holdout, "inconclusive")
        self.assertEqual(recorded["shows"], f"{plan.RANKING_ONLY} {plan.READS['unknown']}")
        self.assertEqual(interpretations.recall(self.state, run_id=holdout)["findings"][0]["shows"], recorded["shows"])
        self.assertEqual(outcomes.findings(self.state, run_id=self.at.training)[0]["shows"], recorded["shows"])
        self.assertIn(plan.RANKING_ONLY, json.dumps(retrieval.search(self.state, query=self.at.draft["output"]["brief"]["question"])))
        self.assertIn(plan.RANKING_ONLY, json.dumps(views.build_view(self.state, run_ids=[holdout])))

    def test_the_decision_screen_says_both(self):
        self.prepared("prediction", plan={"result_type": "ranking", "data_version": version("unknown")})
        found = self.check()
        self.assertTrue(found["ready"], found["blockers"])
        self.assertIn(plan.RANKING_ONLY, found["screen"])
        self.assertIn("**Version of the data** · not known (From the notes of the vendor.)", found["screen"])
        self.assertEqual([item for item in found["warnings"] if "version" in item["statement"].lower()], [])

    def test_a_plan_that_says_nothing_is_shown_as_that(self):
        self.prepared("event")
        found = self.check()
        self.assertTrue(found["ready"], found["blockers"])
        self.assertIn("**Result type** · not stated", found["screen"])
        self.assertIn("**Version of the data** · not stated", found["screen"])
        self.assertNotIn(plan.RANKING_ONLY, found["screen"])
        self.assertIn("The version of the data: not stated.", validation.shown(self.state, self.open_it())["statement"])

    def test_revised_values_stay_exploratory_after_a_person_accepted_them(self):
        self.prepared("event", plan={"claim": "estimate", "data_version": version("revised_later")})
        found = self.check()
        self.assertTrue(found["ready"], found["blockers"])
        self.assertIn("future_data", self.codes(found, "warnings"))
        self.assertEqual(found["highest_grade"]["holdout"], "exploratory")
        self.assertEqual(found["highest_grade"]["later_data"], "exploratory")
        self.assertEqual(validation.shown(self.state, self.open_it())["grade"], "exploratory")

    def test_a_brief_that_claims_a_profit_from_a_ranking_is_not_ready(self):
        self.approved("prediction")
        research = profiles.get_profile(self.state, self.at.draft["output"]["brief"]["profile_id"])["research"]
        self.assertEqual(profiles.execution_readiness(research), "ready")
        found = profiles.execution_readiness({**research, "evidence_plan": {**research["evidence_plan"], "result_type": "return_after_costs"}})
        self.assertIn("Claim ranking, or test a portfolio", found)
        self.assertTrue(found.startswith(plan.CONFLICT))


class WhatNeedsAnAnswer(Road):
    def test_stated_attempts_are_shown_and_need_no_acceptance(self):
        self.prepared("event", plan={"attempts_elsewhere": {"count": 3, "note": "One notebook."}})
        found = self.check()
        self.assertEqual((found["ready"], found["warnings"], self.codes(found, "notes")), (True, [], ["not_countable"]))
        self.assertIn("attempts outside Jarvis were declared", found["screen"].partition("**For your information**")[2])
        self.assertIn("4 attempts are counted", found["screen"])
        self.assertIn("Later data cannot confirm the claim either.", found["screen"])
        self.assertEqual(found["highest_grade"]["later_data"], "historical_holdout")
        with self.assertRaisesRegex(ValueError, "names what is no open warning: not_countable"):
            engine.operate(self.state, "freeze-training", run=self.at.training, **{**decided(found), "accepted_warnings": ["not_countable"]})
        self.op("freeze-training", run=self.at.training, **decided(found))
        opened = self.check()
        self.assertEqual((opened["stage"], opened["warnings"], self.codes(opened, "notes")), ("open", [], ["not_countable"]))
        self.assertEqual([item["code"] for item in opened["opening"]["notes"]], ["not_countable"])
        self.assertEqual(opened["opening"]["accepted_warnings"], [])

    def test_a_holdout_that_is_too_short_for_the_criteria_is_one_warning(self):
        limit = {"validation_criteria": {"min_sample_size": 300, "mean_excess_above": "0"}, "plan": {"expected_observations": 300, "expected_effect": "0.55"}}
        base = study_of("event")[0]["specification"]
        self.prepared("event", **limit, specification={**base, "acceptance": {"kind": "mean_above", "value": "0", "min_sample_size": 300}})
        found = self.check()
        self.assertEqual((self.codes(found, "warnings"), self.codes(found, "notes")), (["sample_below_criteria"], ["too_little_data"]))
        self.assertIn("independent observations show it with a chance of about", found["screen"].partition("**For your information**")[2])


class WhatNeedsNoAnswer(Road):
    def test_display_and_new_validation_agree_when_the_catalog_changes(self):
        self.opened()
        self.later()
        later = self.confirm()["run_id"]
        catalog = self.root / "registry.json"
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        entry = self.entries["later"]
        original = entry.copy()
        for change, reason in [({"asset_class": None}, "what trades"), ({"sha256": "0" * 64}, "as this study used it")]:
            with self.subTest(change=change):
                self.entries["later"] = {k: v for k, v in (original | change).items() if v is not None}
                catalog.write_text(json.dumps(self.entries))
                with self.assertRaisesRegex(ValueError, reason):
                    self.conclude(later)
                shown = engine.operate(self.state, "show", run=later)["grade"]
                self.assertEqual(shown["grade"], "exploratory")
                self.assertIn(reason, shown["statement"])
                self.assertNotIn("This result is confirmed", shown["statement"])
        self.entries["later"] = original
        catalog.write_text(json.dumps(self.entries))
        self.assertEqual(self.conclude(later)["conclusion"], "validated")
        del self.entries["later"]["asset_class"]
        catalog.write_text(json.dumps(self.entries))
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        self.assertEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["conclusion"], "validated")

    """A note asks for nothing. What could change the decision stays a warning."""

    def criteria(self, least):
        given = study_of("event")[0]["specification"]
        return {"validation_criteria": {"min_sample_size": least, "mean_excess_above": "0"}, "specification": {**given, "acceptance": {"kind": "mean_above", "value": "0", "min_sample_size": least}}}

    def test_a_poor_chance_that_more_data_would_not_mend_is_a_second_warning(self):
        plans = {"attempts": {"expected_observations": 334, "expected_effect": "0.55", "attempts_elsewhere": {"count": 400, "note": "A grid in a notebook."}},
                 "effect": {"claim": "estimate", "expected_observations": 334, "expected_effect": "0.02"}}
        for name, given in plans.items():
            with self.subTest(name):
                self.setUp()
                self.prepared("event", **self.criteria(334), plan=given)
                found = self.check()
                self.assertIn("sample_below_criteria", self.codes(found, "warnings"))
                self.assertIn("too_little_data", self.codes(found, "warnings"))

    def test_a_finding_with_two_readings_is_never_a_note(self):
        short = {"code": "sample_below_criteria", "severity": checks.WARNING, "evidence": {"least": 100}}
        poor = {"code": "too_little_data", "severity": checks.WARNING, "evidence": {}}
        severities = lambda item, likely: [one["severity"] for one in readiness._said_once([short, item], lambda count: likely and count == 100)]  # noqa: E731
        self.assertEqual(severities(poor, True), [checks.WARNING, checks.NOTE])
        self.assertEqual(severities(poor, False), [checks.WARNING, checks.WARNING])
        for name in ("mean_if_held", "independent_expected_in_holdout"):
            self.assertEqual(severities({**poor, "evidence": {name: 1}}, True), [checks.WARNING, checks.WARNING])

    def test_a_holdout_that_cannot_meet_its_criteria_promises_no_confirmation(self):
        self.prepared("event", **self.criteria(334), plan={"expected_observations": 334})
        found = self.check()["highest_grade"]
        self.assertEqual((found["holdout"], found["later_data"]), ("historical_holdout", "historical_holdout"))
        self.assertIn("later data can then not confirm the claim. Enough later data can, if this holdout is not used.", found["statement"])

    def test_a_failed_holdout_of_nearly_the_same_design_stays_a_warning(self):
        worse = [{**row, "event_id": "Z" + row["event_id"], "return_after": f"{float(row['return_after']) + (0.0137 if row['date'] <= '2013-12-31' else -2.5):.4f}"} for row in study_of("event")[1]]
        self.trained("event", rows=worse, name="old", round_trip_cost="0.16")
        self.told(cost_basis="16 basis points for a round trip.")
        agree(self.state, self.at.training)
        self.assertFalse(validation.shown(self.state, self.open_it())["criteria_met"])
        self.prepared("event", name="one", plan={"attempts_elsewhere": {"count": 1, "note": "The other cost."}})
        self.assertIn("not_countable", self.codes(self.check(), "warnings"))

    def test_a_note_is_kept_with_the_opening_and_beside_the_findings_an_older_jarvis_reads(self):
        self.prepared("event", plan={"attempts_elsewhere": {"count": 3, "note": "One notebook."}})
        found = self.check()
        self.assertEqual(self.codes(found, "notes"), ["not_countable"])
        self.assertNotIn("contradict", found["notes"][0]["statement"])
        holdout = self.open_it()
        db = engine.Journal.reader(self.state)
        self.addCleanup(db.db.close)
        stored = readiness.opening(db, self.at.training)
        self.assertEqual([item["severity"] for item in stored["findings"] if item["severity"] == "note"], [])
        self.assertEqual([item["code"] for item in stored["notes"]], ["not_countable"])
        self.assertEqual([item["code"] for item in engine.operate(self.state, "show", run=holdout)["opening"]["notes"]], ["not_countable"])

    def test_a_result_that_was_picked_from_a_search_is_not_called_confirmed(self):
        self.prepared("event", plan={"attempts_elsewhere": {"count": 3, "note": "One notebook."}}, at="2010-01-04T12:00:00+00:00")
        found = validation.shown(self.state, self.open_it())
        self.assertEqual(found["grade"], "historical_holdout")
        self.assertNotIn("This result is confirmed", found["statement"])

    def test_a_study_made_afterwards_does_not_change_a_recorded_result(self):
        self.opened("event")
        self.later()
        later = self.confirm()["run_id"]
        self.conclude(later)
        self.trained("event", name="two", round_trip_cost="0.16", rows=[{**row, "event_id": "Z" + row["event_id"], "return_after": f"{float(row['return_after']) + 0.0137:.4f}"} for row in study_of("event")[1]])
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        self.assertEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["conclusion"], "validated")

    def test_a_result_stays_readable_beside_a_broken_file_of_conclusions(self):
        self.opened("event")
        self.later()
        later = self.confirm()["run_id"]
        (self.state / "interpretations.sqlite3").write_bytes(b"broken" * 200)
        self.assertEqual(engine.operate(self.state, "show", run=later)["grade"]["grade"], "confirmed")

    def test_the_words_about_another_study_of_the_family_are_not_said_of_this_one(self):
        self.trained("event", name="old", plan={"data_version": version("unknown")})
        rows = [{**row, "event_id": "Z" + row["event_id"], "return_after": f"{float(row['return_after']) + 0.0137:.4f}"} for row in study_of("event")[1]]
        self.trained("event", name="one", rows=rows, round_trip_cost="0.16", plan={"data_version": version("as_first_known")})
        self.assertNotIn("shows", attempts.assess(self.state, run_id=self.at.training))

    def test_a_missed_limit_of_the_protocol_is_not_called_confirmed(self):
        given = study_of("event")[0]
        self.opened("event", protocol=lock("one", family="Good news", primary_measure=given["metric"], baseline=given["benchmark"], costs="0.15", trial_budget=9, final_holdout={"dataset_id": "one", "after": "2013-12-31"},
                                           limits={"mean_excess_change": {"minimum": 50}}, minimum_sample=20))
        self.later()
        found = validation.shown(self.state, self.confirm()["run_id"])
        self.assertEqual(found["grade"], "historical_holdout")
        self.assertIn("below the required minimum of 50", found["statement"])

    def test_one_observation_gives_one_warning_about_its_size(self):
        rows = study_of("event")[1]
        best = max((row for row in rows if row["date"] <= "2013-12-31"), key=lambda row: float(row["return_after"]))
        self.prepared("event", rows=[best, *(row for row in rows if row["date"] > "2013-12-31")], plan={"claim": "estimate", "expected_effect": "0.3"})
        found = [item for item in self.check()["warnings"] if "too_little_data" in item["statement"] or item["code"] == "too_little_data"]
        self.assertEqual([item["code"] for item in found], ["too_little_data"])
        self.assertIn("planned variability only", found[0]["statement"])


if __name__ == "__main__":
    unittest.main()

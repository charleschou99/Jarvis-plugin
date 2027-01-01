"""Paired synthetic reports. No file, study, approval or real opening is required."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import test_history_contract as fixture
from kit import checks, readiness


ORDER = {"approved": {}, "analysis_method": {}}
HISTORY = (checks._earlier_look, checks._unreported_attempts)


def context(words, source, *, planned=0, through=fixture.CUT):
    plan = {"attempts_elsewhere": {"count": planned, "note": ""}, "claim": "estimate"}
    ctx = dict(plan=plan, partition=fixture.RULE, log=[])
    if source == "log":
        ctx["log"] = [fixture.step(what=words, result_seen=False, rows_through=through)]
    elif source == "plan":
        plan["earlier_looks"] = [dict(what=words, through=through)]
    elif source == "text":
        ctx["texts"] = [words]
    else:
        ctx["cost_basis"] = words
    return ctx


def decision(ctx):
    items = (item for check in HISTORY for item in check(ORDER, [], {}, ctx))
    return checks.blockers(readiness._history_decision(items))


class Decisions(unittest.TestCase):
    def test_a_day_of_the_month_does_not_count_as_a_trial(self):
        for date_text, expected in (("March 31, 2019", []), ("31 March 2019", []), ("2019-12-31", []),
                                    ("March 31, 2020", ["earlier_look"]), ("31 March 2020", ["earlier_look"])):
            for words, source in self.reports([f"I reviewed {date_text} prices."]):
                with self.subTest(source=source, words=words):
                    self.assertEqual([f["code"] for f in decision(context(words, source))], expected)
                    self.assertEqual(checks.including_log(context(words, source), 1), 1)

    def test_separate_trials_are_added_but_a_restated_trial_is_counted_once(self):
        for words, count in (
                ("We ran one prior trial on Monday and one additional trial on Friday.", 2),
                ("We tried one earlier version. Later, we tried one more version.", 2),
                ("We ran four diagnostics across four variants.", 4),
                ("We ran one other test. We ran one other test.", 1),
                ("We ran an earlier backtest and described the same backtest again.", 1),
                ("We ran a backtest, but discarded it before approval.", 1)):
            for _, source in self.reports([words]):
                with self.subTest(words=words, source=source):
                    self.assertTrue(decision(context(words, source, planned=count - 1)))
                    self.assertEqual(decision(context(words, source, planned=count)), [])

    def test_a_technical_activity_cannot_cancel_a_distinct_attempt(self):
        for words, source in self.reports((
                "We ran an earlier backtest and three smoke tests.",
                "We ran two unit tests plus one earlier backtest.",
                "We tried the same hypothesis twice before this study.",
                "My prior test of this rule failed.",
                "Before this study, we also ran one backtest.")):
            with self.subTest(source=source, words=words):
                self.assertEqual([f["code"] for f in decision(context(words, source))], ["unreported_attempts"])
                self.assertFalse(decision(context(words, source, planned=2)))

    def check_prior_count(self, words, count):
        for _, source in self.reports([words]):
            with self.subTest(words=words, source=source):
                exact = context(words, source, planned=count)
                self.assertEqual(decision(exact), [])
                if source == "log":
                    self.assertEqual(checks.including_log(exact, 1), 1 + count)
                if count:
                    blocker, = decision(context(words, source, planned=count - 1))
                    self.assertEqual(blocker["code"], "unreported_attempts")
                    evidence = blocker["evidence"]
                    if source == "log":
                        self.assertEqual(evidence["shown"]["log"], count)
                    else:
                        self.assertEqual(evidence["minimum_earlier"], count)
                        self.assertIn(evidence["sentences"][0]["sentence"], words)

    def test_a_sequence_counts_each_completed_batch_once(self):
        for first, second in (("two", "four"), ("4", "2")):
            for join in (", followed by ", " as well as ", ", along with ", " in addition to ",
                         " and later ", ", then we ran ", ". These were followed by ",
                         ". We followed those with ", "; our team then ran "):
                self.check_prior_count(f"We ran {first} earlier backtests for this study{join}"
                                       f"{second} additional backtests for this study.", 6)
        for words in (
                "We tried two previous variants, one additional variant, and three further variants.",
                "We ran two prior trials and followed them with four more trials.",
                "We ran two prior trials, followed by four more.",
                "We ran two prior trials. Four more trials followed.",
                "We ran two prior trials plus four trials.",
                "We ran two prior trials, then ran two prior trials, then ran two prior trials.",
                "We ran two earlier backtests. These were then followed by four more backtests.",
                "We ran two earlier backtests, followed by four more backtests, for a total of six.",
                "We ran two earlier backtests. Then we ran four earlier backtests."):
            self.check_prior_count(words, 6)
        self.check_prior_count("We ran one prior trial followed by one more trial.", 2)

    def test_only_the_local_completed_objects_share_the_action(self):
        first = "three prior backtests for this study"
        for other in ("four more backtests for an unrelated study", "four unit tests", "four more software tests"):
            self.check_prior_count(f"We ran {first}, followed by {other}.", 3)
            self.check_prior_count(f"We ran {other}, followed by {first}.", 3)
        for tail in (", followed by a plan for four additional backtests",
                     ", followed by four more backtest reports", ", not followed by four more backtests",
                     ". These were not followed by four more backtests",
                     ". We subsequently documented the same three backtests",
                     ". We ran three prior backtests for this study",
                     '. The paper says "We ran four more backtests."'):
            self.check_prior_count(f"We ran {first}{tail}.", 3)
        self.check_prior_count("We ran six earlier backtests, including four backtests of model B.", 6)
        self.check_prior_count("We ran two earlier trials, followed by four trials for an unrelated project.", 2)
        self.check_prior_count("We ran four trials for an unrelated project, followed by two earlier trials.", 2)

    def test_a_fragment_requires_a_completed_action_in_context(self):
        for words in (
                "Two earlier backtests for this study were followed by four more backtests for this study.",
                "Four previous variants were followed by two additional variants.",
                "After running two earlier backtests, we ran four more backtests.",
                "After testing four previous variants, I tried two more variants.",
                "We ran two earlier backtests; next, four additional backtests.",
                "We ran four previous trials. Later, two more trials."):
            self.check_prior_count(words, 6)
        for words in (
                "Two planned backtests were followed by four more backtests.",
                "Two unit tests were followed by four more software tests.",
                "After running two prior trials, we would run four additional trials.",
                "After running two unit tests, we ran four more integration tests.",
                "We planned two earlier backtests; next, four additional backtests.",
                "We reviewed two reports; next, four more reports."):
            self.check_prior_count(words, 0)
        self.check_prior_count("After running two prior trials for another study, we ran four more trials.", 4)
        self.check_prior_count("We ran two prior trials; next, four additional reports.", 2)

    def test_a_list_alone_does_not_establish_an_attempt(self):
        for words in (
                "We reviewed two reports, followed by four more reports. No backtests were run.",
                "We reviewed two earlier backtest reports followed by four additional reports.",
                "We never ran two prior trials for this study, followed by four more trials.",
                "We planned two backtests, followed by four more backtests, but cancelled them.",
                "If we ran two earlier backtests followed by four more, we would report six.",
                "We ran one backtest in total followed by four more software tests.",
                "We ran two smoke tests, followed by four more integration tests.",
                "We ran two unit tests, followed by four more.",
                "We reviewed prices through March 31, 2019, followed by four more reports.",
                'The authors wrote "We ran two earlier backtests, followed by four more backtests."'):
            self.check_prior_count(words, 0)

    def test_date_lists_exclusive_bounds_and_viewing_dates(self):
        for words, source in self.reports((
                "We looked at observations through 2019 and January 2020.",
                "I viewed 2019 and 2020 prices.", "I checked values after the training cutoff.",
                "I saw prices before 2020-01-02.", "I read prices after 2019-12-31.",
                "I had access to the holdout returns and read them.")):
            with self.subTest(source=source, words=words):
                self.assertEqual([f["code"] for f in decision(context(words, source))], ["earlier_look"])
        for words, source in self.reports((
                "I read only prices before 2020-01-01.", "I viewed the metadata for the holdout.",
                "I reviewed the training data on 2020-02-01.", "I read prices up to and including 2019-12-31.",
                "I had access to the holdout prices but I did not read them.",
                "We ran one backtest including this one.", "I ran unit tests and two integration tests.")):
            with self.subTest(source=source, words=words):
                self.assertFalse(decision(context(words, source)))

    def reports(self, samples):
        for words in samples:
            for source in ("log", "text", "plan", "basis"):
                yield words, source

    def test_explicit_access_has_the_same_decision_in_every_source(self):
        for words, source in self.reports((
                "I read prices for this study through 2020-03-31.",
                "I opened this study's dataset through 2020-03-31.",
                "We read our study's prices through 2020.",
                "I reviewed data from 2020 as part of this study.",
                "We examined the observations of our study through 2020.",
                "I viewed the holdout through 2020-03-31.", "I viewed the holdout.",
                "The held-out sample was examined.", "I checked the hold-out prices.",
                "We measured the average return on the holdout.",
                "We calculated the average return on the holdout.",
                "I viewed the holdout and did not calculate any result.",
                "I read prices for this study, up to 2020-03-31.",
                "We saw prices through March 31, 2020.",
                "I did not examine the returns but I read the holdout.",
                "I read training prices and then I read holdout data.",
                "We inspected this file through 2020 for an unrelated study.",
                "I inspected prices for another instrument but viewed our holdout.",
                "I checked only the headers and then inspected this dataset through 2020.",
                "I reviewed the training rows through 2020-03-31.")):
            with self.subTest(source=source, words=words):
                ctx = context(words, source)
                prior = deepcopy(ctx)
                item, = decision(ctx)
                self.assertEqual(item["code"], "earlier_look")
                self.assertEqual(item["evidence"]["told"][0]["sentence"], words)
                self.assertEqual(ctx, prior)

    def test_metadata_plans_negations_training_and_other_data_are_distinct(self):
        for words, source in self.reports((
                "We never viewed the holdout.", "We did not read any prices for this study.",
                "I have not seen the held-out observations.", "No holdout values were viewed.",
                "I looked at the training rows only, never at the holdout.",
                "I viewed training data and the holdout was not opened.",
                "I reviewed prices through 2019 and did not view prices through 2020.",
                "We read prices through 2019-12-31 for this study.", "Did you inspect the holdout?",
                "The holdout covers 2020.",
                "We will inspect holdout rows if approved.", "I saw only the holdout schema.",
                "I reviewed the holdout row count.", "I inspected synthetic holdout prices.",
                "I inspected the holdout's schema only.", "I only saw the dates of holdout prices.",
                "We reviewed the holdout for a different study.",
                "I inspected prices from an unrelated instrument for this study.",
                "I opened an unrelated study's dataset through 2020-03-31.",
                "I examined the prices of another market through 2020.",
                "I read the published study about the holdout.", "We tested four versions of Python.",
                "We did not try four other versions.", "We ran 4 unit tests.",
                "We ran four integration tests.", "We tried four software versions.",
                "We never ran one earlier backtest.", "One previous trial was not run.",
                "We tested four versions for an unrelated study.",
                "We would have tried another variant.", "We ran one more integration test.")):
            with self.subTest(source=source, words=words):
                self.assertEqual(decision(context(words, source)), [])

    def test_reporting_an_opened_result_is_distinct_from_using_it_as_a_basis(self):
        words = "The mean on the holdout was 0.3."
        self.assertEqual(decision(context(words, "text")), [])
        for source in ("log", "plan", "basis"):
            item, = decision(context(words, source))
            self.assertEqual(item["code"], "earlier_look")

    def test_explicit_additional_and_failed_trials_are_distinct_from_training(self):
        for words, source in self.reports((
                "We tried one other version before this study.", "We ran one earlier backtest. It failed.",
                "We tested one previous variant.", "I ran an additional backtest.",
                "One prior version was tried.", "We tried another version.",
                "I ran one backtest before this study.", "An earlier backtest failed.",
                "Prior to this study, I ran one backtest.", "We ran one backtest. It failed.",
                "We ran four unit tests and then tried one other version.",
                "We ran one unsuccessful trial.", "We previously ran one variant.",
                "We tried one other setting and got no result.")):
            with self.subTest(source=source, words=words):
                ctx = context(words, source)
                item, = decision(ctx)
                self.assertEqual(item["code"], "unreported_attempts")
                self.assertIn(words.split(".")[0].split("and then ")[-1], json.dumps(item["evidence"]))
                if source != "log":
                    self.assertEqual(item["evidence"]["minimum_earlier"], 1)
                self.assertEqual(checks.including_log(ctx, 1), 2 if source == "log" else 1)
                self.assertEqual(decision(context(words, source, planned=1)), [])

    def test_a_total_can_include_this_study(self):
        for words, source in self.reports(("We tried one version in total.", "We ran one trial including this study.")):
            with self.subTest(source=source, words=words):
                if source != "log":
                    self.assertEqual(decision(context(words, source)), [])
        for words, source in self.reports(("I ran our strategy on four different settings.",)):
            with self.subTest(source=source, words=words):
                ctx = context(words, source)
                item, = decision(ctx)
                self.assertEqual(item["code"], "unreported_attempts")
                self.assertEqual(decision(context(words, source, planned=4)), [])

    def test_incomplete_versions_of_current_and_prior_statements_are_reconciled(self):
        late = "I read prices for our study through 2020."
        earlier = "We ran one earlier backtest."
        for old, new in ((late, earlier), (earlier, late)):
            ctx = context(new, "text")
            ctx.update(history_texts=[old], earlier_basis=[new])
            self.assertCountEqual([x["code"] for x in decision(ctx)], ["earlier_look", "unreported_attempts"])
            ctx.pop("earlier_basis")
            self.assertCountEqual([x["code"] for x in decision(ctx)], ["earlier_look", "unreported_attempts"])

    def test_conflicting_counts_and_dates_keep_both_accounts(self):
        ctx = context("I ran one earlier variant and viewed holdout prices through 2020-03-31.", "log", planned=1)
        ctx["log"][0].update(variants_tried=0, kept_best=False)
        look, trials = decision(ctx)
        self.assertEqual(look["evidence"]["extent"], "conflict")
        self.assertEqual(look["evidence"]["told"][0]["through"], fixture.CUT)
        self.assertEqual(look["evidence"]["told"][0]["dates"], ["2020-03-31"])
        self.assertEqual(look["evidence"]["told"][0]["scope"], "holdout")
        entry, = trials["evidence"]["conflicting_counts"]
        self.assertEqual((entry["what"], entry["counted"], entry["variants_tried"]), (ctx["log"][0]["what"], 1, 0))

    def test_an_impossible_observation_date_is_not_a_bound(self):
        for source in ("text", "basis", "log", "plan"):
            item, = decision(context("We reviewed prices through 2020-02-31.", source))
            self.assertEqual(item["evidence"]["extent"], "conflict" if source in ("log", "plan") else "unbounded")

    def test_retries_never_remove_history_or_inflate_counts(self):
        f = fixture.ReadinessContract()
        self.addCleanup(f.doCleanups)
        f.setUp()
        words = "We ran one earlier backtest. It failed."
        entry = fixture.grid("one", what=words, result_seen=False)
        f.file(entry, told="I read prices for this study through 2020-03-31.")
        f.file(entry, told="Only the column names.")
        with patch.object(readiness, "_about_data") as data:
            review = f.screen()
        data.assert_not_called()
        self.assertCountEqual([x["code"] for x in review["blockers"]], ["unreported_attempts", "earlier_look"])
        self.assertEqual(review["power"]["tries"], 2)

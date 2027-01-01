"""Action-local scope for synthetic disclosures across the four history inputs."""
from copy import deepcopy
from datetime import date, timedelta
import unittest

from test_disclosure_decisions import context, decision
from kit import checks


class Clauses(unittest.TestCase):
    def check_statement(self, words, *expected):
        for source in ("log", "plan", "text", "basis"):
            with self.subTest(source=source, words=words):
                ctx = context(words, source)
                self.assertCountEqual([item["code"] for item in decision(ctx)], expected)
                trials = expected.count("unreported_attempts")
                self.assertEqual(checks.including_log(ctx, 1), 1 + (trials if source == "log" else 0))
                if trials:
                    declared = context(words, source, planned=trials)
                    self.assertCountEqual([item["code"] for item in decision(declared)],
                                          [code for code in expected if code != "unreported_attempts"])

    def test_the_other_project_belongs_to_its_own_action(self):
        for activity, expected in (
                ("I read prices for this study through 2020-03-31", ["earlier_look"]),
                ("We ran one additional backtest of this strategy", ["unreported_attempts"]),
                ("I reviewed only training data through 2019-12-31", []),
                ("We ran one backtest in total", [])):
            for words in (f"{activity} and filed notes for another project.",
                          f"{activity}. We filed notes for another project.",
                          f"We completed another project and then {activity}.",
                          f"After completing another project, {activity}.",
                          f"After we finished another project {activity}.",
                          f"After sorting another study {activity}.",
                          f"{activity} before starting another project.",
                          f"{activity} whilst filing a note for another project.",
                          f"{activity} and afterwards wrote a note for another study.",
                          f"{activity} and began paperwork for another project.",
                          f"{activity} after we finished another project."):
                self.check_statement(words, *expected)

    def test_adjacent_dates_and_quantities_do_not_extend_the_disclosure(self):
        for words in (
                "I reviewed only the training prices through 2019-12-31 and archived the report on 2020-03-31.",
                "I inspected training returns through 2019-12-31 before filing a summary on 2020-03-31.",
                "I read only training prices through 2019-12-31 and later sent notes on 2020-03-31.",
                "We ran one backtest in total and saved another copy of the report.",
                "We ran one backtest in total and wrote an additional report about that same backtest.",
                "We ran one backtest in total after archiving an earlier report.",
                "We ran one backtest in total and kept another copy of the result.",
                "I read prices for an unrelated study through 2020-03-31 and filed notes for this project.",
                "We ran one additional backtest for another project and wrote notes for this study.",
                "We never read prices through 2020 and never tested an additional version.",
                "Did we file notes and read prices through 2020?"):
            self.check_statement(words)

    def test_lists_and_outcomes_remain_attached_to_the_action(self):
        self.check_statement("I reviewed prices through 2019 and 2020 and saved a report.", "earlier_look")
        self.check_statement("I had access to the holdout and read it.", "earlier_look")
        self.check_statement("We ran a backtest and discarded it.", "unreported_attempts")
        self.check_statement("Before this study, I tried one version and wrote a memo.", "unreported_attempts")
        self.check_statement("We ran an earlier backtest and inspected prices through 2020-01-01.",
                             "unreported_attempts", "earlier_look")

    def test_a_discarded_result_is_part_of_the_attempt_that_produced_it(self):
        for words in (
                "I ran one backtest and discarded the result before approval.",
                "We ran a backtest of this strategy and discarded its results before approval.",
                "We ran a backtest of this strategy and did not keep its results.",
                "We ran a trial of this strategy but rejected the trial outcome.",
                "I ran a backtest of the model and subsequently rejected its result.",
                "We ran a backtest, but rejected its output.",
                "We tried one variant and then dropped that version.",
                "I ran a trial and we discarded its results and filed notes for another project.",
                "After working on another project I ran a backtest and abandoned it.",
                "I tried one other variant and rejected the output of an unrelated study."):
            self.check_statement(words, "unreported_attempts")

    def test_discarding_paperwork_does_not_create_another_trial(self):
        for words in (
                "We ran one backtest in total and discarded an earlier draft of our memo.",
                "I ran one backtest in total and rejected the result of another project.",
                "I discarded the result of another study and ran one backtest in total.",
                "I ran one backtest in total and did not discard the result.",
                "We discarded a copy of the report after filing the original."):
            self.check_statement(words)

    def test_one_log_sequence_gives_one_count_and_one_reason(self):
        words = "We tried one other version before approval, then tried one more version."
        report = context(words, "log", planned=1)
        self.assertEqual(checks.including_log(report, 1), 3)
        conflict, = decision(report)
        self.assertEqual(conflict["code"], "unreported_attempts")
        self.assertEqual(conflict["evidence"]["shown"]["log"], 2)
        self.assertEqual(decision(context(words, "log", planned=2)), [])

    def test_a_shared_verb_does_not_mix_the_dates_or_counts_of_two_projects(self):
        for verb, target, other, expected in (
                ("read", "the prices for this study through 2020-03-31",
                 "the prices for another project through 2019-12-31", ["earlier_look"]),
                ("read", "the prices for this study through 2019-12-31",
                 "the prices for another project through 2020-03-31", []),
                ("ran", "one additional backtest of this strategy",
                 "one backtest for an unrelated project", ["unreported_attempts"]),
                ("ran", "one backtest in total for this study",
                 "three backtests for a different project", [])):
            for first, second in ((target, other), (other, target)):
                words = f"We {verb} {first} and {second}."
                self.check_statement(words, *expected)
                if expected == ["unreported_attempts"]:
                    conflict, = decision(context(words, "text"))
                    self.assertIn(words, conflict["statement"])

    def test_a_trial_counts_whether_or_not_the_result_was_kept(self):
        for action in ("never kept", "never retained", "did not keep", "didn't retain"):
            self.check_statement(f"I ran a backtest and {action} its result before approval.",
                                 "unreported_attempts")
            self.check_statement(f"We ran one backtest in total and {action} a copy of the report.")
            self.check_statement(f"I ran a unit test and {action} its output before approval.")
            self.check_statement(f"We ran a backtest for another project and {action} its result.")

    def test_parallel_inputs_have_separate_dates_in_both_orders(self):
        for subject in ("stock", "security", "instrument", "asset", "study", "market", "index", "dataset"):
            for local, foreign, expected in ((2020, 2018, ["earlier_look"]), (2018, 2020, [])):
                a = f"prices for this {subject} through {local}"
                b = f"prices for another {subject} through {foreign}"
                for first, second in ((a, b), (b, a)):
                    for join in (" and ", " plus ", ", and "):
                        for verb in ("viewed", "inspected"):
                            self.check_statement(f"I {verb} {first}{join}{second}.", *expected)
        self.check_statement("I viewed prices for another stock in 2018 plus prices for this stock through 2020.",
                             "earlier_look")

    def test_prior_batches_in_one_list_add_in_either_order(self):
        for a, b, count in (
                ("one earlier backtest of strategy A for this study",
                 "one earlier backtest of strategy B for this study", 2),
                ("one earlier backtest of strategy A for this study",
                 "one additional backtest of strategy B for this study", 2),
                ("two previous variants of this strategy for this study",
                 "four previous variants of a different strategy for this study", 6),
                ("one earlier backtest of strategy A for this study",
                 "three earlier backtests of strategy B for an unrelated project", 1)):
            for first, second in ((a, b), (b, a)):
                for join in (" and ", " plus ", ", and ", " and ran ", " and we ran ", " then performed ", " plus tried "):
                    words = f"We ran {first}{join}{second}."
                    for source in ("text", "log", "plan", "basis"):
                        with self.subTest(source=source, words=words):
                            understated = context(words, source, planned=count-1)
                            self.assertEqual([i["code"] for i in decision(understated)], ["unreported_attempts"])
                            self.assertEqual(decision(context(words, source, planned=count)), [])
                            if source == "log":
                                self.assertEqual(checks.including_log(understated, 1), 1 + count)
        for words in ("We ran two earlier backtests and reported the same two earlier backtests.",
                      "We ran two earlier backtests and we did not run two more backtests.",
                      "We ran two earlier backtests and two unit tests.",
                      "We ran two earlier backtests. We ran two earlier backtests."):
            self.assertEqual(checks.including_log(context(words, "log"), 1), 3)

    def test_explicitly_separate_trials_in_one_account(self):
        for words, count in (
                ("We tried one earlier strategy V4. We tried one earlier strategy V5.", 2),
                ("We ran two earlier backtests of model A. We ran one earlier backtest of model B.", 3),
                ("We ran two earlier backtests of model A. We reported two earlier backtests of model A.", 2),
                ("We ran one earlier trial. We also ran two earlier backtests.", 3),
                ("We tried one earlier model named oak. We tried one earlier model named pine for another project.", 1)):
            for source in ("text", "log", "plan", "basis"):
                with self.subTest(words=words, source=source):
                    codes = [item["code"] for item in decision(context(words, source, planned=count-1))]
                    self.assertEqual(codes, ["unreported_attempts"])
                    self.assertEqual(decision(context(words, source, planned=count)), [])

    def test_a_planned_or_conditional_action_is_not_a_disclosure(self):
        self.check_statement("If we tried one earlier variant and ran two previous tests, we would need to count both.")
        self.check_statement("Had we run one earlier backtest and tried another model, we would have updated our plan.")
        self.check_statement("We would have to adjust our count if we tried one earlier variant and ran two previous tests.")
        self.check_statement("If anyone asks, we ran one earlier backtest.", "unreported_attempts")
        self.check_statement("If anyone asks, we read the holdout prices.", "earlier_look")
        self.check_statement("We planned to open the file and read holdout prices after approval.")
        self.check_statement("If we opened the file and read the holdout prices, we would have to replace the sample.")
        self.check_statement("We planned to open the file but we read the holdout prices.", "earlier_look")
        self.check_statement("We checked if the file existed and then we inspected the holdout prices.", "earlier_look")
        self.check_statement("We checked if the file existed and read the holdout prices.", "earlier_look")
        self.check_statement("If we opened the file and we inspected the holdout prices, the sample would be lost.")

    def test_a_plan_does_not_hide_a_subsequent_completed_action(self):
        for verb, past, obj, code in (
                ("inspect", "inspected", "the holdout prices", "earlier_look"),
                ("see", "saw", "the holdout sample", "earlier_look"),
                ("run", "ran", "one additional backtest of this strategy", "unreported_attempts")):
            self.check_statement(f"We planned to open the file and then {verb} {obj}.")
            self.check_statement(f"We planned to use the training data and later {past} {obj}.", code)
            self.check_statement(f"If we opened the file and {past} {obj}, we would have to start again.")


class CalendarAccess(unittest.TestCase):
    def test_calendar_partitions_and_exclusive_bounds(self):
        for period in ("the second quarter of 2019", "H1 2019", "2019-Q2", "the first half of 2019"):
            self.compare(f"We read prices through {period}.", "2019-06-30", False)
            self.compare(f"We read prices through {period}.", "2019-06-29", True)
        for period in ("the third quarter of 2019", "2019 H2", "Q3 2019", "the second half of 2019"):
            self.compare(f"We read prices before {period}.", "2019-06-30", False)
            self.compare(f"We read prices through {period}.", "2019-06-30", True)

    def test_observation_ranges_survive_punctuation_and_sequential_access(self):
        for words in ("I read this study's prices for 2018–2019.",
                      "I read prices through March 2019, then prices through July 2019.",
                      "We inspected prices through June 2019 and later in 2019-08-30."):
            self.compare(words, "2019-06-30", True)
            self.compare(words, "2019-12-31", False)

    def compare(self, words, cutoff, late):
        for source in ("log", "plan", "text", "basis"):
            with self.subTest(words=words, through=cutoff, source=source):
                ctx = context(words, source, through=cutoff)
                ctx["partition"] = {**ctx["partition"], "training_through": cutoff}
                before = deepcopy(ctx)
                items = decision(ctx)
                self.assertEqual(ctx, before)
                self.assertEqual([i["code"] for i in items], ["earlier_look"] if late else [])
                if late:
                    extent = "conflict" if source in ("log", "plan") else "look"
                    self.assertEqual(items[0]["evidence"]["extent"], extent)
                    self.assertEqual(items[0]["evidence"]["told"][0]["sentence"], words)

    def test_period_ends_are_inclusive(self):
        for expression in ("through the end of 2019", "through 2019", "through 2019-12-31",
                           "from 2018 to 2019", "for the full calendar year 2019",
                           "for all of 2019", "throughout 2019", "through December 2019", "from 2018-2019"):
            words = f"I read prices for this study {expression}."
            for cutoff in ("2019-06-30", "2019-12-30", "2019-12-31"):
                self.compare(words, cutoff, cutoff != "2019-12-31")
        self.compare("I computed average returns through 2019.", "2019-06-30", True)
        self.compare("I computed average returns through June 2019.", "2019-06-30", False)

    def test_calendar_months_and_leap_years(self):
        for month, last in (("June 2019", "2019-06-30"), ("July 2019", "2019-07-31"),
                            ("2019-06", "2019-06-30"), ("February 2020", "2020-02-29"),
                            ("2019-02", "2019-02-28"), ("February 1900", "1900-02-28"),
                            ("February 2000", "2000-02-29")):
            previous = (date.fromisoformat(last) - timedelta(days=1)).isoformat()
            for wording in ("through", "through the end of"):
                statement = f"We inspected prices {wording} {month}."
                self.compare(statement, last, False)
                self.compare(statement, previous, True)
        self.compare("I viewed training prices ending on July 1, 2019.", "2019-06-30", True)
        self.compare("I read June 2019 observations.", "2019-06-30", False)
        self.compare("I read July 2019 observations.", "2019-06-30", True)

    def test_exclusive_dates_are_open_at_the_start_of_the_named_period(self):
        for expression in ("before July 2019", "prior to 2019-07", "before 2019-07-01",
                           "prior to July 1, 2019", "before the first day of July 2019"):
            statement = f"I examined returns {expression}."
            self.compare(statement, "2019-06-30", False)
            self.compare(statement, "2019-06-29", True)
        for expression in ("before 2020", "before the year 2020", "prior to January 2020"):
            statement = f"I read prices {expression}."
            self.compare(statement, "2019-12-31", False)
            self.compare(statement, "2019-12-30", True)
        self.compare("I read prices after June 2019.", "2019-06-30", True)
        self.compare("I read prices through the beginning of July 2019.", "2019-07-01", False)

    def test_viewing_time_does_not_move_a_stated_bound(self):
        for words in ("I inspected training returns on 2020-01-02.",
                      "I read prices through the end of June 2019 in July 2019.",
                      "I reviewed the 2019-06-30 prices on 2020-01-02.",
                      "I reviewed returns on 2020-01-02 through June 2019.",
                      "On 2020-01-02, I read prices through June 2019.",
                      "I read June 2019 prices and archived notes in 2020.",
                      "I inspected only training data in July 2019.",
                      "I inspected only training data during 2020.",
                      "I inspected only training data at the end of 2020.",
                      "I read prices for another project through 2019 and prices for this study through June 2019.",
                      "I read prices for this study through June 2019 and prices for another project through 2019.",
                      "I read prices through June 2019 and did not inspect July 2019 prices.",
                      "We never inspected prices through December 2019.",
                      "I inspected prices for another project through December 2019.",
                      "I read prices through June 2019 and filed a report for another project."):
            self.compare(words, "2019-06-30", False)
        for words in ("I viewed training prices through July 2019.",
                      "I reviewed June 2019 prices and then checked July 2019 prices.",
                      "I read prices through June 2019 and July 2019.",
                      "I viewed prices for this study through 2019 and wrote notes for another project."):
            self.compare(words, "2019-06-30", True)

    def test_counts_and_invalid_dates_cannot_supply_a_bound(self):
        end = date(2019, 6, 30)
        for wording in ("I inspected 2019 rows.", "I inspected 2020 observations."):
            self.assertIsNone(checks._access_extent(wording, end))
        self.assertIsNone(checks._access_extent("I saw prices from the start of 2019.", end))
        for invalid in ("2019-13", "2019-02-29", "2020-04-31"):
            self.assertTrue(checks._invalid_date_mentioned(f"I viewed prices through {invalid}."))

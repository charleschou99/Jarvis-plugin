"""The fixed checks: each rule finds what it is for, stays silent on honest work, and never treats what it cannot read as fine."""
import ast
from datetime import date, timedelta
import json
import math
from pathlib import Path
import random
from statistics import fmean, stdev
import unittest

from kit import checks, exposure, power
from kit.store import encode
import checks_support as support
from fixtures import checks_error_rates as rates


def later(day, days=1):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def lifted(draw, table):
    """A market that rises: every instrument has the same return more in every period."""
    for row in table:
        for cell in row.values():
            cell["outcome"] += 0.01


class Checks(unittest.TestCase):
    def findings(self, study, *, claim="confirm", **changes):
        order, rows, result = study
        found = checks.run(order, rows, result, context=support.context(order, result, claim=claim, **changes))
        for item in found:
            self.assertEqual(set(item), {"code", "severity", "statement", "fix", "evidence"})
            self.assertIn(item["code"], checks.CODES)
            self.assertTrue(item["statement"] and item["fix"])
        json.dumps(found, allow_nan=False)
        return found

    def blocked(self, study, **changes):
        return [item["code"] for item in checks.blockers(self.findings(study, **changes))]

    def warned(self, study, **changes):
        return [item["code"] for item in self.findings(study, **changes) if item["severity"] == checks.WARNING]

    def one(self, study, code, **changes):
        found = [item for item in self.findings(study, **changes) if item["code"] == code]
        self.assertEqual(len(found), 1, found)
        return found[0]


class Whole(Checks):
    def test_honest_studies_of_every_type_have_no_blocker(self):
        for study in (support.events(1), support.panel("portfolio", 1), support.panel("prediction", 1)):
            with self.subTest(study[0]["analysis_method"]["module"]):
                self.assertEqual(self.blocked(study), [])

    def test_the_total_of_false_alarms_stays_low(self):
        """A small sample of the measurement in fixtures/checks_error_rates.py, which has 400 studies of each type. The seeds are fixed."""
        for kind in ("event", "portfolio", "prediction"):
            stopped, _, _, shown = rates.false_alarms(kind, 100)  # So many, because with 30 one draw of a wild market more or less decides.
            self.assertLessEqual(stopped, 3, shown)

    def test_what_is_absent_is_named_and_not_passed(self):
        for study in (support.events(1), support.panel("portfolio", 1), support.panel("prediction", 1)):
            order, rows, result = study
            found = checks.run(order, rows, result, context={})
            missing = {item["evidence"].get("missing") for item in found if item["code"] == checks.NOT_CHECKED}
            self.assertEqual(sum(item["evidence"].get("missing") == "cost_basis" for item in found), checks.study_type(order) != "prediction")
            wanted = {"plan", "partition", "log", "register", "capabilities", "texts", "designs"} | ({"cost_basis"} if checks.study_type(order) != "prediction" else set())
            self.assertEqual(missing, wanted)
            self.assertEqual(checks.blockers(found), [])

    def test_what_is_damaged_blocks(self):
        study = support.events(1)
        good = support.context(study[0], study[2])
        for key, value in (("plan", "yes"), ("plan", {**good["plan"], "claim": "prove"}), ("plan", {**good["plan"], "attempts_elsewhere": None}), ("plan", {**good["plan"], "attempts_elsewhere": {"count": -1}}),
                           ("plan", {**good["plan"], "attempts_elsewhere": {"count": True}}), ("plan", {**good["plan"], "earlier_looks": None}), ("plan", {**good["plan"], "earlier_looks": [{"what": "x"}]}),
                           ("plan", {**good["plan"], "expected_effect": "big"}), ("log", {}), ("log", ["ran it"]), ("log", [{"what": "x", "rows_through": None}]),
                           ("log", [{"what": "x", "rows_through": None, "result_seen": "no"}]), ("log", [{"what": "x", "rows_through": "last year", "result_seen": False}]), ("log", [{"what": "x", "result_seen": False}]),
                           ("register", {"attempts": "1"}), ("register", 3), ("capabilities", []), ("texts", "All fine"), ("texts", [None]), ("designs", {"approved": support.APPROVED}),
                           ("designs", {"approved": "v1", "run": "v1"}), ("cost_basis", 15), ("cost_basis", {}), ("partition", "2019-12-31"), ("partition", {"training_through": "soon"}), ("partition", {"training_through": support.CUTOFF, "holdout_observations": -4})):
            with self.subTest(key=key, value=value):
                order, rows, result = study
                found = checks.blockers(checks.run(order, rows, result, context={**good, key: value}))
                self.assertIn(checks.NOT_CHECKED, [item["code"] for item in found])

    def test_damaged_rows_block_without_showing_a_value(self):
        for kind, column in (("portfolio", "score"), ("portfolio", "outcome"), ("portfolio", "trade_cost"), ("prediction", "outcome")):
            order, rows, result = support.panel(kind, 2)
            for value in ("private-text", "nan", "inf", ""):
                if column == "score" and not value:
                    continue  # A blank score is a missing score.
                rows[5][column] = value
                found = self.findings((order, rows, result))
                self.assertTrue(checks.blockers(found), (kind, column, value))
                self.assertNotIn("private-text", encode(found))

    def test_a_result_without_its_values_blocks_unless_the_method_never_has_them(self):
        order, rows, result = support.events(1)
        context = support.context(order, result)
        other = support.rebuilt(order, method={"id": "other", "module": "other_method"})
        for damaged in ({"n": 250}, {**result, "by_event": {}}, {key: value for key, value in result.items() if key != "mean_excess_change"}):
            self.assertEqual({item["code"] for item in checks.blockers(checks.run(order, rows, damaged, context=context))}, {checks.NOT_CHECKED})
            self.assertEqual(checks.blockers(checks.run(other, rows, damaged, context=context)), [])

    def test_a_damaged_cost_without_a_basis_is_a_finding_and_no_crash(self):
        order, rows, result = support.panel("portfolio", 2)
        rows[5]["trade_cost"] = "nan"
        self.assertIn(checks.NOT_CHECKED, [item["code"] for item in checks.blockers(checks.run(order, rows, result, context={}))])

    def test_the_order_of_the_file_changes_nothing(self):
        for study in (support.events(1, days=60, shock=0.5), support.panel("portfolio", 1, rule={"kind": "sign"}), support.panel("prediction", 1)):
            order, rows, result = study
            self.assertEqual(self.findings((order, rows[::-1], result)), self.findings(study))

    def test_rows_or_context_of_the_wrong_kind_are_refused(self):
        order, rows, result = support.events(1)
        for wrong in ((order, [], result, {}), (order, rows, None, {}), (order, rows, result, None), (order, None, result, {})):
            with self.assertRaises(ValueError):
                checks.run(*wrong[:3], context=wrong[3])

    def test_blockers_come_first_and_the_input_is_not_changed(self):
        order, rows, result = support.events(1)
        rows[0]["available_at"] = later(rows[0]["exit_date"])
        context = support.context(order, result)
        before = encode([order, rows, result, context])
        found = checks.run(order, rows, result, context=context)
        self.assertEqual(found, sorted(found, key=lambda item: item["severity"] != checks.BLOCKER))
        self.assertEqual(encode([order, rows, result, context]), before)
        self.assertEqual(found, checks.run(order, rows, result, context=context))


class FutureData(Checks):
    def test_one_late_row_is_enough_and_is_named(self):
        for study in (support.events(3), support.panel("portfolio", 3), support.panel("prediction", 3)):
            study[1][40]["available_at"] = later(study[1][40]["decision_date"])
            found = self.one(study, "future_data")
            self.assertEqual(found["severity"], checks.BLOCKER)
            self.assertIn([41], found["evidence"]["rows"].values())

    def test_a_decision_after_the_entry_and_an_end_before_the_start(self):
        order, rows, result = support.panel("portfolio", 3)
        rows[7]["decision_date"] = later(rows[7]["entry_date"], 5)
        self.assertIn("future_data", self.blocked((order, rows, result)))
        order, rows, result = support.events(3)
        rows[7]["entry_date"] = later(rows[7]["exit_date"], 5)
        self.assertIn("future_data", self.blocked((order, rows, result)))

    def test_the_same_day_is_never_later_unless_times_show_it(self):
        order, rows, result = support.events(3)
        for row in rows:
            row["available_at"], row["decision_date"] = row["entry_date"], row["entry_date"]
        self.assertEqual(self.blocked((order, rows, result)), [])
        self.assertIn("timing_not_shown", self.warned((order, rows, result)))
        for row in rows:
            row["available_at"], row["entry_date"] = row["entry_date"] + "T06:30:00-05:00", row["entry_date"] + "T09:30:00-05:00"
            row["decision_date"] = row["entry_date"]
        self.assertNotIn("timing_not_shown", self.warned((order, rows, result)))
        self.assertEqual(self.blocked((order, rows, result)), [])
        rows[9]["available_at"] = rows[9]["entry_date"][:10] + "T14:31:00+00:00"  # One minute after half past nine in New York.
        self.assertIn("future_data", self.blocked((order, rows, result)))
        rows[9]["available_at"] = rows[9]["entry_date"][:10] + "T14:29:00+00:00"
        self.assertEqual(self.blocked((order, rows, result)), [])

    def test_a_late_row_that_the_specification_leaves_out_is_repaired(self):
        order, rows, _ = support.events(3)
        rows[40]["available_at"] = later(rows[40]["decision_date"])
        rule = {"column": "available_at", "op": "on_or_before", "value_column": "decision_date", "reason": "Known in time."}
        order = support.rebuilt(order, specification={**order["approved"]["specification"], "eligibility": {"kind": "rows", "rules": [rule]}})
        self.assertEqual(self.blocked((order, rows, support.event_result(order, rows))), [])
        # The numbers of the rows are still those of the file.
        rows[60]["entry_date"] = later(rows[60]["exit_date"], 5)
        self.assertIn([61], self.one((order, rows, support.event_result(order, rows)), "future_data")["evidence"]["rows"].values())

    def test_a_late_signal_counts_although_it_chose_no_event(self):
        order, rows, result = support.events(3, signal=0.1)
        rule = {"column": "instrument", "op": "is_present", "reason": "It has to have a name."}
        order = support.rebuilt(order, specification={**order["approved"]["specification"], "eligibility": {"kind": "rows", "rules": [rule]}})
        self.assertNotIn("future_data", self.blocked((order, rows, result)))
        left_out = next(number for number, row in enumerate(rows) if float(row["surprise"]) < 4)
        rows[left_out]["available_at"] = later(rows[left_out]["decision_date"])
        self.assertIn("future_data", self.blocked((order, rows, result)))

    def test_information_is_compared_with_the_end_when_nothing_else_is_known(self):
        order, rows, result = support.events(3)
        order = support.rebuilt(order, specification={**order["approved"]["specification"], "timestamps": {"kind": "not_applicable", "reason": "Not recorded."}})
        rows = [{key: value for key, value in row.items() if key not in ("decision_date", "entry_date")} for row in rows]
        self.assertIn("timing_not_shown", self.warned((order, rows, result)))
        self.assertNotIn("future_data", self.blocked((order, rows, result)))
        rows[9]["available_at"] = later(rows[9]["exit_date"])
        self.assertIn("future_data", self.blocked((order, rows, result)))

    def test_a_blank_or_impossible_date_blocks(self):
        for value in ("", "2015-02-30", "soon", "03/04/2015"):
            order, rows, result = support.panel("prediction", 3)
            rows[2]["available_at"] = value
            self.assertIn("future_data", self.blocked((order, rows, result)), value)

    def test_no_column_of_availability_warns(self):
        order, rows, result = support.panel("portfolio", 3)
        rows = [{key: value for key, value in row.items() if key != "available_at"} for row in rows]
        order = support.rebuilt(order, method={"available_column": None})
        self.assertIn("timing_not_shown", self.warned((order, rows, result)))
        self.assertEqual(self.blocked((order, rows, result)), [])

    def test_a_known_column_of_availability_cannot_be_hidden_by_naming_another(self):
        order, rows, result = support.panel("portfolio", 3)
        for row in rows:
            row["seen_on"], row["available_at"] = row["decision_date"], row["exit_date"]
        self.assertIn("future_data", self.blocked((support.rebuilt(order, method={"available_column": "seen_on"}), rows, result)))

    def test_a_score_read_from_the_outcome_or_the_cost(self):
        order, rows, _ = support.panel("portfolio", 3)
        for column in ("outcome", "trade_cost"):
            changed = support.rebuilt(order, method={"score": {"kind": "column", "column": column}})
            found = self.one((changed, rows, support.panel_result(changed, rows)), "future_data")
            self.assertEqual(found["evidence"]["score_reads"], [column])


    def chosen(self, *rules, clause="eligibility", rows=None):
        """The codes of the blockers of an event study that chooses its events by these rules: (column, op, more)."""
        order, made, _ = support.events(3)
        made = rows(made) if rows else made
        listed = [{"column": column, "op": op, "reason": "By rule.", **more} for column, op, more in rules]
        part = {"kind": "threshold", "rule": listed[0]} if clause == "signal" else {"kind": "rows", "rules": listed}
        order = support.rebuilt(order, specification={**order["approved"]["specification"], clause: part})
        return self.blocked((order, made, support.event_result(order, made)))

    @staticmethod
    def prices(rows):
        """Prices between 20 and 500, so that the end price says next to nothing about the change."""
        draw = random.Random(5)
        for row in rows:
            level = draw.uniform(20, 500)
            row.update(before=f"{float(row['before']) + level:.3f}", after=f"{float(row['after']) + level:.3f}")
            row.update(copied=row["after"], won="yes" if float(row["after"]) - float(row["before"]) - float(row["matched"]) > 0 else "no")
        return rows

    def test_events_that_are_chosen_by_the_outcome(self):
        above = {"value": "100"}
        for clause, rule in (("eligibility", ("after", "above", above)), ("exclusions", ("after", "below", above)), ("signal", ("after", "above", above)), ("signal", ("after", "above", {"value_column": "before"})),
                             ("eligibility", ("before", "below", {"value_column": "after"})), ("exclusions", ("matched", "above", {"value": "1"})), ("eligibility", ("copied", "above", above))):
            with self.subTest(clause, rule=rule):
                self.assertIn("future_data", self.chosen(rule, clause=clause, rows=self.prices))
        # A word that was written down afterwards is found by how closely it follows the outcome, also when it leaves only one side.
        for clause, word in (("eligibility", "yes"), ("exclusions", "no")):
            self.assertIn("future_data_suspected", self.chosen(("won", "equals", {"value": word}), clause=clause, rows=self.prices))

    def test_events_that_are_chosen_by_what_was_known(self):
        for clause, *rules in (("eligibility", ("before", "above", {"value": "50"})), ("signal", ("surprise", "above", {"value": "5"})), ("exclusions", ("cohort", "equals", {"value": "b"})),
                               ("eligibility", ("available_at", "on_or_before", {"value_column": "decision_date"})), ("eligibility", ("after", "is_present", {}), ("before", "above", {"value": "50"})),
                               ("exclusions", ("after", "equals", {"value": "NA"})), ("exclusions", ("after", "in", {"value": ["NA", "halted"]}))):
            with self.subTest(clause, rules=rules):
                self.assertEqual(self.chosen(*rules, clause=clause, rows=self.prices), [])


def filled_in(first, last, noise=0.2):
    """In this part of the periods, as shares of the history, the score was filled in from the outcome."""
    def change(draw, table):
        for row in table[int(first * len(table)):int(last * len(table))]:
            for cell in row.values():
                cell["score"] = 25 * cell["outcome"] + draw.gauss(0, noise)
    return change


def stronger(first, last, real):
    """In this part the score forecasts far better: a true correlation of ``real``."""
    def change(draw, table):
        for row in table[int(first * len(table)):int(last * len(table))]:
            for cell in row.values():
                cell["outcome"] = 0.04 * (real * cell["score"] + math.sqrt(1 - real ** 2) * draw.gauss(0, 1))
    return change


class Leak(Checks):
    def test_a_score_that_was_filled_in_for_a_part_of_the_history(self):
        for kind, settings in (("portfolio", {}), ("prediction", {}), ("portfolio", {"names": 2, "rule": {"kind": "sign"}})):
            for part in ((0, 0.4), (0.3, 0.65), (0.7, 1)):
                with self.subTest(kind, part=part, settings=settings):
                    found = self.one(support.panel(kind, 31, ic=0.05, change=filled_in(*part), **settings), "future_data_suspected")
                    self.assertEqual((found["severity"], len(found["evidence"]["stretch"]), found["evidence"]["limit"]), (checks.BLOCKER, 2, 0.5))

    def test_a_signal_of_events_that_was_filled_in_for_the_early_ones(self):
        order, rows, _ = support.events(32, signal=0.1)
        for row in rows[:100]:
            row["surprise"] = f"{5 + (float(row['after']) - float(row['before']) - float(row['matched'])) / 3:.4f}"
        self.assertIn("stretch", self.one((order, rows, support.event_result(order, rows)), "future_data_suspected")["evidence"])

    def test_a_real_signal_that_is_strong_for_a_while_is_no_leak(self):
        for seed in range(4):
            for part in ((0, 0.25), (0.4, 0.65), (0.5, 1)):
                self.assertNotIn("future_data_suspected", self.blocked(support.panel("prediction", seed, ic=0.05, change=stronger(*part, 0.45))), (seed, part))

    def test_a_score_that_holds_the_outcome(self):
        for kind in ("portfolio", "prediction"):
            for tails in rates.TAILS:
                found = self.one(support.panel(kind, 4, ic=0, change=rates.peeking(0.6), tails=tails), "future_data_suspected")
                self.assertGreater(found["evidence"]["measures"]["score"]["rank_correlation"], 0.45)

    def test_a_window_that_ends_one_period_too_late_and_one_that_does_not(self):
        self.assertIn("future_data_suspected", self.blocked(support.panel("portfolio", 5, ic=0, change=rates.yearly_sum(True))))
        self.assertNotIn("future_data_suspected", self.blocked(support.panel("portfolio", 5, ic=0, change=rates.yearly_sum(False))))

    def test_strong_real_effects_are_no_leak(self):
        for seed in range(6):
            for persistence in (0, 0.9):
                for names in (5, 12):
                    study = support.panel("prediction", seed, ic=0.28, persistence=persistence, names=names)
                    self.assertNotIn("future_data_suspected", self.blocked(study), (seed, persistence, names))

    def test_an_outcome_that_its_own_past_foretells_allows_more(self):
        study = support.panel("prediction", 6, moving=0.95)
        found = checks.leak(study[0], study[1])
        self.assertGreater(found["measures"]["score"]["rank_correlation"], 0.6)
        self.assertGreater(found["limit"], 0.8)
        self.assertEqual(found["suspected"], [])

    def test_a_negative_score_that_mirrors_the_outcome(self):
        study = support.panel("prediction", 7, ic=0, change=lambda draw, table: rates.peeking(-0.7)(draw, table))
        self.assertIn("future_data_suspected", self.blocked(study))

    def test_the_signal_of_events(self):
        self.assertIn("future_data_suspected", self.blocked(support.events(8, signal=0.85)))
        self.assertNotIn("future_data_suspected", self.blocked(support.events(8, signal=0.35)))
        # Without a number that chooses events there is no score, and a strong effect says nothing.
        self.assertIsNone(checks.leak(*support.events(8, effect=9.0)[:2]))

    def test_too_few_periods_are_said(self):
        study = support.panel("prediction", 9, periods=10)
        self.assertEqual(self.one(study, checks.NOT_CHECKED)["evidence"]["check"], "future_data_suspected")


class Between(Checks):
    def test_a_book_that_is_held_mostly_where_the_data_has_no_return(self):
        """Said to be held, a book saves its costs. If most of the days on which it is held have no return, the result is not that of the strategy."""
        for days, between, asked in ((7, "held", True), (12, "held", True), (25, "held", False), (0, "held", True), (7, "sold", False), (7, None, False)):
            with self.subTest(days=days, between=between):
                order, rows, result = support.panel("portfolio", 13, ic=0.3)
                rows = [{**row, "exit_date": (date.fromisoformat(row["entry_date"]) + timedelta(days=days)).isoformat()} for row in rows]
                order = support.rebuilt(order, method={"between_periods": between} if between else {})
                found = [item for item in checks._costs(order, rows, result, support.context(order, result)) if item["code"] == checks.NOT_CHECKED]
                self.assertEqual([item["severity"] for item in found], ["warning"] * asked)
                if asked:
                    self.assertGreater(found[0]["evidence"]["days_between"], found[0]["evidence"]["days_inside"])
                    self.assertIn("no return for the days between", found[0]["statement"])


class Costs(Checks):
    def test_no_cost_blocks_only_a_claim_about_trading(self):
        self.assertIn("costs_missing", self.blocked(support.events(10, cost=None)))
        self.assertIn("costs_missing", self.blocked(support.events(10, cost="0")))
        self.assertIn("costs_missing", self.blocked(support.panel("portfolio", 10, trade=None)))
        self.assertIn("costs_missing", self.blocked(support.panel("portfolio", 10, trade="0")))
        self.assertNotIn("costs_missing", self.blocked(support.panel("prediction", 10)))
        for words in ("Implied volatility falls after the report.", "Spreads widen when dealers hold more bonds. Nothing is traded.", "Analysts revise earnings after a surprise."):
            self.assertNotIn("costs_missing", self.blocked(support.events(10, cost=None, hypothesis=words, question="Does it change?")), words)

    def test_a_prediction_that_claims_a_profit_gets_a_warning_and_a_ranking_does_not(self):
        """A rank correlation charges no cost, so it cannot carry a claim about money. What a company earns, or who buys a share, is no such claim."""
        def codes(**brief):
            order, rows, result = support.panel("prediction", 3, **brief)
            return {item["code"]: item["severity"] for item in checks.run(order, rows, result, context=support.context(order, result))}
        for brief in ({"hypothesis": "Whoever follows the ranking makes money."}, {"question": "Is there a tradable edge in the score?"}, {"deliverable": "The yearly profit of holding the first names"}, {"deliverable": "The net profit per month of the first group"},
                      {"hypothesis": "A book of the top names gains 3 percent a year net."}, {"question": "Does going long the best names beat the index after fees?"}):
            with self.subTest(brief):
                self.assertEqual(codes(**brief).get("costs_missing"), checks.WARNING)
        for brief in ({"hypothesis": "You would earn 40 basis points a month with the first five names."}, {"hypothesis": "Buying the names with the highest score earns 3 percent a year."}, {"hypothesis": "The names with the highest score earn money."}):
            with self.subTest(brief):
                self.assertEqual(codes(**brief).get("costs_missing"), checks.WARNING)
        for brief in ({"hypothesis": "Shares of firms with a high gross profit over assets rank higher in next-month return."}, {"hypothesis": "The more profitable a firm is, the higher its later return ranks."},
                      {"hypothesis": "Short sellers are right on average: heavily shorted shares rank lower."}, {"hypothesis": "Stocks that insiders buy have a higher rank in the following month."},
                      {"deliverable": "A ranking of the names, with no statement about profit"}, {"deliverable": "The rank correlation before costs"}, {"deliverable": "The rank correlation. It is not a trading strategy."},
                      {"hypothesis": "Shares with a high score earn higher returns over the next month than the others."}, {"hypothesis": "The first tenth of the names earned about 2 percent a month in the training years, the last tenth nothing."},
                      {"hypothesis": "The names with the highest score earn more in the following month."}, {"hypothesis": "Mid caps with higher insider buying have higher returns afterwards."},
                      {"hypothesis": "Currencies with higher net buying have higher returns afterwards."}, {"hypothesis": "Heavy selling by funds in December goes with higher returns in January."}, {"hypothesis": "After one month the first names have earned more than the last, over a holding period of 20 trading days."},
                      {"hypothesis": "Net returns of the past year order the names for the next month."}):
            with self.subTest(brief):
                self.assertNotIn("costs_missing", codes(**brief))
        for words in ("Nothing here is a claim about trading profit.", "The score only ranks the outcomes. It is not claimed to be profitable.", "Whether a strategy built on it earns money is not tested here.",
                      "The rank correlation, which does not show that anybody could profit."):
            with self.subTest(words):
                self.assertNotIn("costs_missing", codes(deliverable=words))
        self.assertEqual(codes(hypothesis="The score is not only stable, it is profitable.").get("costs_missing"), checks.WARNING)

    def test_a_measurement_without_costs_needs_no_basis_for_them(self):
        study = support.events(10, cost=None, hypothesis="Implied volatility falls after the report.", question="Does it change?")
        self.assertNotIn("cost_basis", [item["evidence"].get("missing") for item in self.findings(study, cost_basis=None)])

    def test_a_holding_cost_alone_warns(self):
        self.assertIn("costs_missing", self.warned(support.panel("portfolio", 10, trade=None, hold="0.0005"), cost_basis="5 basis points a period for each unit held"))

    def test_a_negative_cost(self):
        order, rows, result = support.panel("portfolio", 11)
        rows[3]["trade_cost"] = "-0.0001"
        self.assertIn("costs_wrong", self.blocked((order, rows, result)))
        self.assertIn("costs_wrong", self.blocked(support.events(11, cost="-0.1"), cost_basis="0.1 percent"))

    def test_the_stated_and_the_charged_cost_of_an_event(self):
        study = support.events(12, cost="0.24")
        for basis in ("24 basis points for a round trip", "0.24 percent", "0.24%", "12 bps each way", "12bp one-way", "0.0024 as a decimal fraction", "2 x 12 bps", "0.24 percentage points per event",
                      "14 bps for the spread and 10 bps for the fees", "20 to 30 basis points round trip", "24\u2011bps round trip", "7 bps half-spread and 5 bps commission each way", "20 bps for the spread and 2 bps commission each way",
                      "24 bps, that is 14 bps for the spread and 10 bps for the fees", "The spread is 12 bps and it is crossed twice", "24.0 bps, taken from 1,200 quotes of 2019"):
            self.assertNotIn("costs_wrong", self.blocked(study, cost_basis=basis), basis)
        for basis in ("12 basis points for a round trip", "24 percent", "0.24 basis points", "24 bps each way", "0.0024 percent", "40 bps", "30 bps for the spread and 10 bps for the fees"):
            self.assertIn("costs_wrong", self.blocked(study, cost_basis=basis), basis)
        self.assertIn("unit", self.one(study, "costs_wrong", cost_basis="0.24 basis points")["statement"])

    def test_the_costs_of_one_instrument_in_another_unit(self):
        order, rows, _ = support.panel("portfolio", 13)
        for factor, blocked in ((100, True), (8, False)):  # One of twelve markets may be dear.
            changed = [{**row, "trade_cost": repr(float(row["trade_cost"]) * (factor if row["instrument"] == "M01" else 1))} for row in rows]
            self.assertEqual("costs_wrong" in self.blocked((order, changed, support.panel_result(order, changed))), blocked, factor)

    def priced(self, study, price):
        """The same portfolio with ``price(row, trade)`` as each trading cost. ``trade`` is what the book does with the row, or None."""
        order, rows, _ = study
        paying = {(item[0], item[1]): item for item in checks._trades(order, rows)["trade_cost"]}
        changed = [{**row, "trade_cost": repr(price(row, paying.get((row["exit_date"], row["instrument"]))))} for row in rows]
        return order, changed, support.panel_result(order, changed)

    def test_free_trades_are_not_hidden_by_the_average(self):
        study, basis = support.panel("portfolio", 13, ic=0.3), "Between 4 and 10 basis points for each unit traded"
        early = sorted({row["exit_date"] for row in study[1]})[30]
        for words, price, before in (("a period", lambda row, trade: 0.0 if row["exit_date"] < early else 0.0009, True), ("an instrument", lambda row, trade: 0.0 if row["instrument"] == "M01" else 0.0008, False),
                                     ("the short book", lambda row, trade: 0.0 if trade and trade[2] == "short" else 0.001, False), ("errors that cancel", lambda row, trade: 0.0 if row["instrument"] < "M05" else 0.0012, False)):
            with self.subTest(words):
                found = self.one(self.priced(study, price), "costs_wrong", cost_basis=basis)
                self.assertEqual(found["severity"], checks.BLOCKER)
                self.assertIn("pay nothing", found["statement"])
                if before:
                    self.assertIn(f"before {early}", found["statement"])

    def test_zeros_where_nothing_is_traded_are_honest(self):
        study = self.priced(support.panel("portfolio", 13, ic=0.3), lambda row, trade: 0.0005 if trade else 0.0)
        self.assertNotIn("costs_wrong", self.blocked(study, cost_basis="5 basis points for each unit traded"))
        self.assertNotIn("costs_wrong", self.warned(study, cost_basis="5 basis points for each unit traded"))

    def test_costs_that_differ_by_instrument_and_one_free_trade(self):
        study = support.panel("portfolio", 13, ic=0.3)
        spread = self.priced(study, lambda row, trade: 0.0001 * (1 + int(row["instrument"][1:])))
        self.assertNotIn("costs_wrong", self.blocked(spread, cost_basis="On average 7.5 basis points for each unit traded"))
        first = checks._trades(study[0], study[1])["trade_cost"][40][:2]
        one = self.priced(study, lambda row, trade: 0.0 if (row["exit_date"], row["instrument"]) == first else 0.0005)
        self.assertEqual(self.one(one, "costs_wrong", cost_basis="5 basis points for each unit traded")["severity"], checks.WARNING)

    def test_the_share_of_free_trades_decides_whether_it_blocks(self):
        study, draw = support.panel("portfolio", 13, ic=0.3, periods=60), random.Random(7)
        for _ in range(20):
            share, level = draw.choice((0.0, 0.1, 0.3)), draw.choice((3, 8, 20))
            order, rows, _ = study
            trades = checks._trades(order, rows)["trade_cost"]
            gone = set(draw.sample(sorted({item[:2] for item in trades}), round(share * len(trades))))
            _, changed, _ = self.priced(study, lambda row, trade: 0.0 if (row["exit_date"], row["instrument"]) in gone else level / 10_000)
            amounts = checks.stated_costs(f"{level} basis points for each unit traded")
            allowed = checks.readings(amounts, {"fraction": 1.0, "bps": 1e-4, "percent": 1e-2}, False, 12)
            found = checks._wrong_rows(checks.BASIS, "trade_cost", amounts, allowed, checks._trades(order, changed)["trade_cost"])
            self.assertEqual(found and found["severity"], checks.BLOCKER if share else None, (share, level))

    def test_one_part_of_the_cost_is_not_the_cost(self):
        for basis in ("24 bps for the spread and 10 bps for the fees", "10 bps commission plus 24 bps slippage", "Half-spread 24 bps + tax 12 bps"):
            self.assertIn("costs_wrong", self.blocked(support.events(12, cost="0.24"), cost_basis=basis), basis)
        self.assertNotIn("costs_wrong", self.blocked(support.events(12, cost="0.34"), cost_basis="24 bps for the spread and 10 bps for the fees"))

    def test_the_boundary_of_the_same_cost(self):
        study = support.events(12, cost="0.2")
        self.assertEqual(self.blocked(study, cost_basis="20.9 basis points for a round trip"), [])
        self.assertEqual(self.blocked(study, cost_basis="21.3 basis points for a round trip"), ["costs_wrong"])

    def test_a_basis_without_a_number_is_said(self):
        study = support.events(12)
        for basis in ("Taken from quoted spreads", "About a dozen basis points", "Quotes of 2019, 15 dealers", ""):
            found = self.findings(study, cost_basis=basis)
            self.assertIn("costs_wrong", [item["evidence"].get("check") for item in found if item["code"] == checks.NOT_CHECKED], basis)
            self.assertEqual(checks.blockers(found), [])

    def test_a_number_in_words_is_a_number(self):
        study = support.events(12, cost="0.15")
        self.assertNotIn("costs_wrong", self.blocked(study, cost_basis="About fifteen basis points for a round trip"))
        self.assertIn("costs_wrong", self.blocked(study, cost_basis="About fifty basis points for a round trip"))

    def test_an_event_in_points_is_compared_only_with_points(self):
        study = support.events(12, cost="0.4")
        study = support.rebuilt(study[0], unit="IV points"), study[1], study[2]
        self.assertNotIn("costs_wrong", self.blocked(study, cost_basis="0.4 volatility points for a round trip"))
        self.assertIn("costs_wrong", self.blocked(study, cost_basis="0.8 vol points for a round trip"))
        self.assertIn("costs_wrong", [item["evidence"].get("check") for item in self.findings(study, cost_basis="40 basis points")])

    def test_the_costs_of_a_portfolio(self):
        study = support.panel("portfolio", 13, trade="0.001", hold="0.0002", ic=0.3)
        for basis in ("10 bps on each unit traded and 2 bps a period on each unit held", "0.1% per trade; financing 0.02% per month held", "20 bps for a round trip, 2 bps holding cost a period"):
            self.assertNotIn("costs_wrong", self.blocked(study, cost_basis=basis), basis)
        for basis in ("1 bp on each unit traded and 2 bps a period on each unit held", "10 bps on each unit traded and 20 bps a period on each unit held", "10 percent on each unit traded"):
            self.assertIn("costs_wrong", self.blocked(study, cost_basis=basis), basis)

    def test_a_charged_cost_that_the_basis_does_not_name_is_said(self):
        study = support.panel("portfolio", 13, trade="0.001", hold="0.0002", ic=0.3)
        for basis, missing in (("10 bps on each unit traded", "holding"), ("2 bps a period on each unit held", "trading")):
            found = [item for item in self.findings(study, cost_basis=basis) if item["code"] == checks.NOT_CHECKED]
            self.assertEqual(len(found), 1, basis)
            self.assertIn(f"no amount for {missing}", found[0]["statement"])

    def test_a_cost_that_the_plan_names_is_compared_too(self):
        study = support.events(14, cost="0.15")
        self.assertIn("costs_wrong", self.warned(study, plan={"effect_basis": "Published studies find 0.9 points before costs of 0.45 percent."}))  # The costs of others: asked about, no fault.
        self.assertIn("costs_wrong", self.blocked(study, plan={"effect_basis": "The training rows give 0.9 points before costs of 0.45 percent."}))
        self.assertEqual(self.blocked(study, plan={"effect_basis": "Published studies find 0.9 percent before costs of 0.15 percent."}), [])

    def test_nothing_left_at_twice_the_cost(self):
        for study, basis in ((support.events(15, effect=0.5, sd=1, cost="0.3"), "30 bps round trip"), (support.panel("portfolio", 15, ic=0.05, trade="0.003"), "30 bps on each unit traded")):
            order, rows, result = study
            cost = float(order["approved"].get("round_trip_cost") or result["cost_mean"])
            for gross, expected in ((2.1 * cost, False), (1.9 * cost, True), (0.5 * cost, True)):
                shift = {**result, "mean_excess_change": repr(gross - (0 if order["approved"].get("round_trip_cost") else cost))}
                self.assertEqual("edge_dies_at_double_cost" in self.warned((order, rows, shift), cost_basis=basis), expected, (gross, cost))


class Power(Checks):
    def test_the_chance_decides_and_the_claim_sets_the_severity(self):
        study = support.panel("prediction", 16)
        spread = rates.spread_of(study[0], study[2])
        effect = f"{spread / 5:.5f}"
        for wanted, code in ((0.3, self.blocked), (0.6, self.warned)):
            number = next(count for count in range(2, 1000) if power.real_chance(float(effect), spread, count) > wanted)
            self.assertIn("too_little_data", code(study, plan={"expected_effect": effect, "expected_observations": number}))
        self.assertNotIn("too_little_data", self.blocked(study, claim="estimate", plan={"expected_effect": effect, "expected_observations": 5}))
        self.assertIn("too_little_data", self.warned(study, claim="estimate", plan={"expected_effect": effect, "expected_observations": 5}))
        enough = next(count for count in range(2, 1000) if power.real_chance(float(effect), spread, count) > 0.85)
        self.assertNotIn("too_little_data", [item["code"] for item in self.findings(study, plan={"expected_effect": effect, "expected_observations": enough})])

    def test_honest_attempts_on_training_data_make_a_warning_and_no_blocker(self):
        """A holdout that is large enough for this test stays usable. The chance with every attempt is shown, and a person has to accept it."""
        study = support.panel("prediction", 16)
        spread = rates.spread_of(study[0], study[2])
        effect = f"{spread / 5:.5f}"
        enough = next(count for count in range(2, 1000) if power.real_chance(float(effect), spread, count) > 0.6)
        plan = {"expected_effect": effect, "expected_observations": enough, "attempts_elsewhere": {"count": 30, "note": "Thirty other rules on the training part."}}
        for known in ({"plan": plan}, {"plan": {**plan, "attempts_elsewhere": {"count": 0, "note": "None."}}, "register": {"attempts": 1, "tries": 31}}):
            found = self.one(study, "too_little_data", **known)
            self.assertEqual((found["severity"], found["evidence"]["verdict"], found["evidence"]["tries"], found["evidence"]["outside_tries"]), (checks.WARNING, "unlikely", 31, 1))
            self.assertLess(found["evidence"]["chance"], 0.5)
            self.assertGreater(found["evidence"]["chance_outside"], 0.5)
            self.assertIn("The 30 further attempts make the difference", found["statement"])
        few = next(count for count in range(2, 1000) if power.real_chance(float(effect), spread, count) > 0.4)
        self.assertEqual(self.one(study, "too_little_data", plan={**plan, "expected_observations": few})["severity"], checks.BLOCKER)

    def test_the_size_of_the_holdout_counts_when_it_is_smaller_than_planned(self):
        study = support.panel("prediction", 16)
        self.assertNotIn("too_little_data", self.blocked(study))
        for size, blocked in ((0, True), (15, True), (400, False)):
            self.assertEqual("too_little_data" in self.blocked(study, partition={"training_through": support.CUTOFF, "holdout_observations": size}), blocked, size)

    def test_a_large_holdout_does_not_hide_a_small_plan(self):
        study = support.panel("prediction", 16)
        self.assertIn("too_little_data", self.blocked(study, plan={"expected_observations": 10}, partition={"training_through": support.CUTOFF, "holdout_observations": 900}))


class OneBet(Checks):
    def test_the_same_book_again_and_again(self):
        for rule in ({"kind": "long_short", "per_side": 3}, {"kind": "long_only", "count": 4}, {"kind": "sign"}):
            study = support.panel("portfolio", 17, names=9, ic=0, change=rates.static(0.05), rule=rule)
            found = self.one(study, "one_bet")
            self.assertEqual(found["severity"], checks.BLOCKER)
            self.assertLess(found["evidence"]["independent_books"], 3)
        self.assertEqual(self.one(study, "one_bet", claim="estimate")["severity"], checks.WARNING)
        self.assertIn("one_bet", self.blocked(support.panel("prediction", 17, names=9, ic=0, change=rates.static(0.05))))

    def test_a_slow_book_is_not_one_bet(self):
        def yearly(draw, table):
            for number, row in enumerate(table):
                for name, cell in row.items():
                    cell["score"] = table[number - number % 12][name]["score"]
        self.assertNotIn("one_bet", self.blocked(support.panel("portfolio", 18, change=yearly, periods=180)))
        self.assertNotIn("one_bet", self.blocked(support.panel("portfolio", 18, persistence=0.95, periods=180)))

    def test_the_number_of_independent_books_has_its_two_ends(self):
        order, rows, _ = support.panel("portfolio", 19, names=9, change=rates.static(0.0))
        self.assertAlmostEqual(checks.independent_books(order, checks.periods(order, rows)), 1)
        order, rows, _ = support.panel("portfolio", 19, names=9, persistence=0)
        self.assertGreater(checks.independent_books(order, checks.periods(order, rows)), 80)

    def test_one_instrument_or_one_event_makes_the_result(self):
        found = self.one(support.panel("portfolio", 20, ic=0, persistence=0.3, change=rates.one_name(0.1)), "one_bet")
        self.assertEqual(found["evidence"]["instrument"], "M03")
        order, rows, _ = support.events(21, effect=0.15, n=200)
        rows[100]["after"] = f"{float(rows[100]['after']) + 200:.3f}"
        found = self.one((order, rows, support.event_result(order, rows)), "one_bet")
        self.assertEqual(found["evidence"]["observation"], "E0100")

    def test_a_book_that_beats_its_index_a_little_is_not_the_work_of_one_instrument(self):
        """Each instrument earns the return of the market, which the index takes away again. Only what is left over the index makes the result."""
        stopped = []
        for seed in range(1000, 1030):
            found = self.blocked(support.panel("portfolio", seed, rule={"kind": "long_only", "count": 2}, names=8, ic=0.15, persistence=0.9, premium=0.0, index=True, change=lifted))
            stopped += [seed] * ("one_bet" in found)
        self.assertLessEqual(len(stopped), 1, stopped)

    def test_a_large_event_in_a_broad_result_is_no_alarm(self):
        order, rows, _ = support.events(21, effect=2.0, n=200)
        rows[100]["after"] = f"{float(rows[100]['after']) + 60:.3f}"
        self.assertNotIn("one_bet", self.blocked((order, rows, support.event_result(order, rows))))

    def on_one_day(self, events, gain, effect=0.15):
        """So many events in a row lie on one day, and each rises by ``gain`` more."""
        order, rows, _ = support.events(25, effect=effect)
        for row in rows[100:100 + events]:
            row.update({key: rows[100][key] for key in ("date", "available_at", "decision_date", "entry_date", "exit_date")}, after=f"{float(row['after']) + gain:.3f}")
        return order, rows, support.event_result(order, rows)

    def test_one_day_with_several_events_makes_the_result(self):
        for events, gain in ((8, 60), (25, 15)):  # In the second case no event stands out by itself.
            found = self.one(self.on_one_day(events, gain), "one_bet")
            self.assertEqual((found["severity"], found["evidence"]["events_on_that_day"]), (checks.BLOCKER, events))

    def test_a_busy_or_a_wild_day_in_a_broad_result_is_no_alarm(self):
        for events, gain, effect in ((60, 0, 0.8), (60, 0, 0.15), (8, 12, 2.0)):
            self.assertNotIn("One day", " ".join(item["statement"] for item in self.findings(self.on_one_day(events, gain, effect))), (events, gain, effect))

    def test_events_of_one_day_that_move_together(self):
        self.assertIn("one_bet", self.blocked(support.events(22, n=240, days=40, shock=0.7)))
        self.assertIn("one_bet", self.blocked(support.events(22, n=240, days=12)))
        self.assertNotIn("one_bet", self.blocked(support.events(22, n=240, days=120, shock=0)))
        # Counted by day in the plan, the same events are enough.
        study = support.events(22, n=240, days=80, shock=0.9, effect=6)
        self.assertNotIn("one_bet", self.blocked(study, plan={"expected_effect": f"{rates.spread_of(study[0], study[2]) / 2:.4f}", "expected_observations": 80}))

    def test_attempts_do_not_make_observations_dependent(self):
        """What is left of dependent observations is judged for this test alone. The attempts are judged by too_little_data, with every one of them."""
        study = support.events(22, n=240, days=80, shock=0.9, effect=6)
        plan = {"expected_effect": f"{rates.spread_of(study[0], study[2]) / 2:.4f}", "expected_observations": 40}
        for count in (0, 40):
            found = self.one(study, "one_bet", plan={**plan, "attempts_elsewhere": {"count": count, "note": "Stated."}})
            self.assertEqual(found["severity"], checks.WARNING, found)
        self.assertLess(found["evidence"]["chance_with_those"], found["evidence"]["chance_for_this_test_alone"])
        self.assertIn("one_bet", self.blocked(study, plan={**plan, "expected_observations": 12}))

    def test_overlapping_windows_counted_one_by_one(self):
        study = support.panel("prediction", 23, horizon=3, periods=180)
        known = {"training_through": support.CUTOFF, "holdout_observations": 180}
        self.assertIn("too_little_data", self.blocked(study, partition=known))
        self.assertEqual(self.blocked(study, partition={**known, "holdout_observations": 540}), [])

    def test_overlap_and_a_small_plan_are_one_finding_with_both_numbers(self):
        study = support.panel("prediction", 23, horizon=12, periods=180)
        found = self.one(study, "too_little_data", plan={"expected_effect": "0.02", "expected_observations": 180}, partition={"training_through": support.CUTOFF, "holdout_observations": 180})
        self.assertEqual(found["severity"], checks.BLOCKER)
        self.assertIn("180 observations hold about as much as 15 independent", found["statement"])
        self.assertIn("independent observations show", found["statement"])

    def panel_with(self, gains, *, seed=31, periods=240):
        """A portfolio whose long side earns ``gains[period]`` more."""
        def change(draw, table):
            for number, gain in gains.items():
                for cell in table[number].values():
                    cell["outcome"] += gain * (1 if cell["score"] > 0 else -1)
        return support.panel("portfolio", seed, ic=0, persistence=0.0, periods=periods, change=change)

    def test_one_stretch_of_neighbouring_periods_makes_the_result(self):
        study = self.panel_with({number: 0.2 for number in range(100, 106)})
        found = self.one(study, "one_bet")
        self.assertEqual((found["severity"], found["evidence"]["dates"]), (checks.BLOCKER, 6))
        self.assertLessEqual(found["evidence"]["mean_without"], 0.2 * found["evidence"]["mean"])
        self.assertEqual(self.one(study, "one_bet", claim="estimate")["severity"], checks.WARNING)

    def test_the_same_gains_spread_over_the_history_are_no_stretch(self):
        statements = " ".join(item["statement"] for item in self.findings(self.panel_with({number: 0.2 for number in range(10, 240, 40)})))
        self.assertNotIn("One stretch", statements)

    def test_a_stretch_is_found_and_honest_noise_is_not(self):
        days, false, caught = [date(2000, 1, 1) + timedelta(days=number) for number in range(500)], 0, 0
        for seed in range(100):
            draw = random.Random(seed)
            wild = 1 + 2 * (seed % 2)  # In half of them a hundred days are three times as wild.
            values = [0.1 + draw.gauss(0, wild if 200 <= number < 300 else 1) for number in range(500)]
            false += checks._stretch(values, days) is not None
            middle = fmean(values)  # The rest earns nothing, so the ten days make all of it.
            crisis = [value - middle + (3 if 50 <= number < 60 else 0) for number, value in enumerate(values)]
            caught += seed % 2 == 0 and checks._stretch(crisis, days) is not None
        self.assertLessEqual(false, 1)  # About 1 in 300 with a block this wild.
        self.assertGreaterEqual(caught, 45)


class Attempts(Checks):
    def entry(self, seen=True, design="v1", through=support.CUTOFF):
        return {"at": "2026-11-17T10:00:00Z", "what": "Ran it", "rows_through": through, "result_seen": seen, "design": design}

    def test_every_seen_design_is_an_attempt_and_a_repeat_is_said(self):
        study = support.events(24)
        plan = {"attempts_elsewhere": {"count": 1, "note": "One."}}
        self.assertNotIn("unreported_attempts", self.blocked(study, log=[self.entry()], plan=plan))
        found = self.one(study, "unreported_attempts", log=[self.entry(), self.entry(design="v2"), self.entry(), self.entry(False)], plan=plan)
        self.assertEqual((found["severity"], found["evidence"]["stated"], found["evidence"]["shown"], found["evidence"]["different_designs"], found["evidence"]["merged_by_label"]),
                         (checks.BLOCKER, 1, {"log": 3, "register": 0}, 2, 0))
        self.assertIn("does not establish when", found["statement"])
        # Same label on separate reported steps cannot establish a retry.
        found = self.one(study, "unreported_attempts", log=[self.entry()] * 3, plan=plan)
        self.assertEqual((found["severity"], found["evidence"]["merged_by_label"], found["evidence"]["shown"]["log"]), (checks.BLOCKER, 0, 3))
        self.assertEqual(self.findings(study, log=[self.entry()] * 3, plan={"attempts_elsewhere": {"count": 3, "note": "Three runs."}}), self.findings(study, log=[self.entry()], plan={"attempts_elsewhere": {"count": 3, "note": "Three runs."}}))

    def test_a_label_that_says_nothing_merges_nothing(self):
        study, plan = support.events(24), {"attempts_elsewhere": {"count": 1, "note": "One."}}
        for labels in ((None, None), ("", ""), (" ", " "), ("v1", "V1"), ("v1", None), (3, 3)):
            self.assertIn("unreported_attempts", self.blocked(study, log=[self.entry(design=label) for label in labels], plan=plan), labels)
        self.assertIn("unreported_attempts", self.blocked(study, log=[self.entry(design="v1"), self.entry(design="v1 ")], plan=plan))
        self.assertNotIn("unreported_attempts", self.blocked(study, log=[self.entry(design="v1"), self.entry(design="v1 ")], plan={"attempts_elsewhere": {"count": 2}}))

    def test_the_approved_design_on_the_day_of_its_approval(self):
        study, approved = support.events(24), "2026-11-18T09:00:00+00:00"
        designs = {"approved": support.APPROVED, "run": support.APPROVED, "approved_at": approved}
        for at, attempt in (("2026-11-18", True), ("2026-11-19", True), ("2026-11-18T09:00:01Z", True), ("2026-11-18T10:30:00-05:00", True), ("2026-11-17", True), ("2026-11-18T08:59:00+00:00", True),
                            ("2026-11-18T10:30:00+02:00", True), ("2026-11-18T10:00:00", True)):  # The last one names no zone, so it cannot be compared.
            self.assertEqual("unreported_attempts" in self.blocked(study, log=[{**self.entry(design=support.APPROVED), "at": at}], designs=designs), attempt, at)
            self.assertNotIn("unreported_attempts", self.blocked(study, log=[{**self.entry(design=support.APPROVED), "at": at}], designs=designs, plan={"attempts_elsewhere": {"count": 1}}))

    def test_the_register_counts_without_this_run_and_the_two_are_not_added(self):
        study = support.events(24)
        self.assertNotIn("unreported_attempts", self.blocked(study, register={"attempts": 1}))
        self.assertIn("unreported_attempts", self.blocked(study, register={"attempts": 2}))
        self.assertNotIn("unreported_attempts", self.blocked(study, register={"attempts": 4}, log=[self.entry()] * 3, plan={"attempts_elsewhere": {"count": 3, "note": ""}}))

    def test_a_search_states_the_number_of_the_chosen_attempt(self):
        study = support.panel("portfolio", 24)
        plan = {"search": {"job_id": "job", "attempt": 40}, "attempts_elsewhere": {"count": 2, "note": ""}}
        tried = [self.entry(design=f"v{number}") for number in range(43)]
        self.assertNotIn("unreported_attempts", self.blocked(study, log=tried[:42], plan=plan))
        self.assertIn("unreported_attempts", self.blocked(study, log=tried, plan=plan))


    def test_one_entry_can_describe_a_whole_grid(self):
        """Only a person knows how many of the combinations were run, so this is a question and no blocker."""
        study, plan = support.events(24), {"attempts_elsewhere": {"count": 3, "note": "Three."}}
        grid = {**self.entry(), "what": "Ran a grid of six windows and four thresholds on the training part and kept the best"}
        found = self.one(study, "unreported_attempts", log=[grid], plan=plan)
        self.assertEqual((found["severity"], found["evidence"]["described"], found["evidence"]["stated"]), (checks.WARNING, 24, 3))
        self.assertIn("six windows and four thresholds", found["statement"])
        for known in ({"log": [{**grid, "result_seen": False}], "plan": plan}, {"log": [grid], "plan": {"attempts_elsewhere": {"count": 24, "note": "All."}}}, {"log": [self.entry()], "plan": plan}):
            self.assertNotIn("unreported_attempts", [item["code"] for item in self.findings(study, **known)])
        both = [item["severity"] for item in self.findings(study, log=[{**grid, "design": f"v{number}"} for number in range(5)], plan=plan) if item["code"] == "unreported_attempts"]
        self.assertEqual(sorted(both), [checks.BLOCKER, checks.WARNING])

    def test_a_number_told_in_words_is_compared(self):
        study, plan = support.events(24), {"attempts_elsewhere": {"count": 3, "note": "Three."}}
        found = self.one(study, "unreported_attempts", plan={"attempts_elsewhere": {"count": 3, "note": "Another 12 flavours were run elsewhere, which I do not count."}})
        self.assertEqual((found["severity"], found["evidence"]["told"], found["evidence"]["stated"]), (checks.BLOCKER, 12, 3))
        self.assertIn("Another 12 flavours", found["statement"])
        self.assertIn("unreported_attempts", self.blocked(study, texts=["This is the best of twenty tweaks."], plan=plan))
        found = self.one(study, "unreported_attempts", texts=["I tried many thresholds and kept one."], plan={"attempts_elsewhere": {"count": 0, "note": "None."}})
        self.assertEqual(found["severity"], checks.WARNING)
        for honest in ("We compare 12 regions.", "The signal is ranked in 5 groups.", "I tried 4 versions, and this one was the best.", "Smith et al. tried 40 rules.", "We did not try 9 thresholds."):
            self.assertEqual([item for item in self.findings(study, texts=[honest], plan=plan) if item["code"] == "unreported_attempts"], [], honest)

    def test_told_numbers_over_seeded_cases(self):
        draw = random.Random(11)
        for _ in range(300):
            counted, number = draw.randrange(0, 30), draw.randrange(2, 60)
            noun = draw.choice(("versions", "settings", "shapes", "lookbacks"))
            said = draw.choice((f"I tried {number} {noun} on the training rows.", f"{number} {noun} were run and this is the best.", f"This is the best of {number} {noun}."))
            self.assertEqual([item[0] for item in checks.told_attempts(said, counted)], ["more"] if number > counted + 1 else [], (said, counted))
            self.assertEqual(checks.told_attempts(f"We compare {number} regions in {counted + 2} groups.", counted), [])

    def test_how_many_variants_an_entry_describes(self):
        for text, count in (("Ran a 4 x 5 grid of windows and thresholds", 20), ("Windows of 5, 10, 20 and 60 days, each with 3 filters", 12), ("Tried 48 variants and kept the best", 48), ("A 6 by 7 parameter sweep", 42),
                            ("Lookbacks from 5 to 60 in steps of 5, with and without the volatility filter", 24), ("Swept every threshold from 1 to 10", 10), ("Backtested all combinations of three holding periods, two weightings and five lookback windows", 30),
                            ("Threshold 0.5, 1.0, 1.5 and 2.0 by holding period 1, 5, 10", 12), ("A dozen different rules on the training rows", 12), ("Compared 3 horizons", 3), ("24 variants: 4 windows and 6 thresholds", 24),
                            ("Ran version 12 on the training part and read the mean", 1), ("Compared two ways to scale the score", 1), ("Read 12 columns and 3400 rows of 40 instruments", 1), ("Tested the rule with 250 days of data for 30 instruments", 1),
                            ("Ran the version with 20 days and a threshold of 1.5", 1), ("Ran the rule 2 times", 1), ("Used 2 x 12 bps as the cost", 1), ("Ran the study with 10 quantiles", 1), ("Read the mean of 340 signals", 1), ("Trained from 2005 to 2015", 1),
                            ("The window from 2005 to 2015 gave a mean of 0.3", 1), ("Filled 12 missing values, then ran it once", 1)):
            self.assertEqual(checks.described_variants(text), count, text)


class Scaled(unittest.TestCase):
    """A score that was scaled once over the whole file. ``rows`` are all periods, and the training part is what ends by the cutoff."""

    def found(self, change=None, *, digits=6, apart=False, kind="prediction", **options):
        draw, (order, rows, _) = random.Random(7), support.panel(kind, 40, periods=240, **{"ic": 0.1, **options})
        rows = [{**row, "score": float(row["score"]) + 0.004 * number / len(rows) * 100 + draw.gauss(0, 1e-7)} for number, row in enumerate(rows)]
        groups = {}
        for row in rows:
            groups.setdefault({None: "", True: row["instrument"], False: "", "period": row["exit_date"]}[apart], []).append(row)
        for group in groups.values():
            for row, value in zip(group, change([row["score"] for row in group]) if change else [row["score"] for row in group]):
                row["score"] = f"{value:.{digits}f}"
        return list(checks.scaled_over_everything(order, [row for row in rows if row["exit_date"] <= "2008-12-31"], rows))

    @staticmethod
    def standard(values):
        return [(value - fmean(values)) / stdev(values) for value in values]

    @staticmethod
    def centred(values):
        return [value - fmean(values) for value in values]

    @staticmethod
    def ranked(values):
        return [rank / len(values) for rank in checks.ranks(values)]

    def test_each_way_to_scale_leaves_its_trace(self):
        for name, change, traces in (("standard", self.standard, ["mean", "sample spread"]), ("centred", self.centred, ["mean"]), ("ranked", self.ranked, ["ranks"])):
            for apart in (False, True):
                with self.subTest(name, apart=apart):
                    found, = self.found(change, apart=apart)
                    self.assertEqual((found["code"], found["severity"], found["evidence"]["over"]), ("future_data_suspected", checks.WARNING, "all values of each instrument in the file" if apart else "the whole file"))
                    self.assertTrue(set(traces) <= set(found["evidence"]["traces"]), found["evidence"])

    def test_a_score_that_is_scaled_within_each_period_is_honest(self):
        for change in (self.standard, self.centred, self.ranked, None):
            for digits in (2, 4, 6):
                self.assertEqual(self.found(change, digits=digits, apart="period"), [], (change, digits))

    def test_ranks_in_whole_numbers(self):
        """1, 2, 3 over the whole file, or for each instrument, whatever number of decimals is written. A count of days since the start is no such rank."""
        for digits in (0, 1, 3):
            for apart in (False, True):
                self.assertEqual([item["evidence"]["traces"] for item in self.found(checks.ranks, digits=digits, apart=apart)], [["ranks"]], (digits, apart))
            for apart in (False, True, "period"):
                self.assertEqual(self.found(lambda values: range(len(values)), digits=digits, apart=apart), [], (digits, apart))

    def test_two_instruments_that_are_scaled_within_each_period(self):
        """Their scores are -1 and 1, as a computer writes them. With a few rows missing, as many of each remain quite often."""
        order, rows, _ = support.panel("prediction", 3, periods=60, names=2, ic=0)
        for seed in range(300):
            draw = random.Random(seed)
            scored = [{**row, "score": repr(draw.choice((1.0, 0.9999999999999999, 1.0000000000000002)) * (1 - 2 * (number % 2)))} for number, row in enumerate(rows)]
            left = [row for row in scored if draw.random() > 0.1]
            self.assertEqual(list(checks.scaled_over_everything(order, left[:70], left)), [], seed)

    def test_chance_and_coarse_numbers_give_no_alarm(self):
        for seed in range(300):
            draw = random.Random(seed)
            order, rows, _ = support.panel("prediction", 1, periods=60, names=8, ic=0)
            digits = seed % 4
            rows = [{**row, "score": f"{draw.gauss(0, 1):.{digits}f}"} for row in rows]
            self.assertEqual(list(checks.scaled_over_everything(order, rows[:320], rows)), [], (seed, digits))

    def test_scores_with_few_different_values_give_no_alarm(self):
        """The mean of -1, 0 and 1 is exactly 0 quite often, whatever number of decimals is written."""
        order, rows, _ = support.panel("prediction", 1, periods=60, names=8, ic=0)
        for seed in range(300):
            draw = random.Random(seed)
            values = [(-1, 1), (-1, 0, 1), (-2, -1, 0, 1, 2)][seed % 3]
            rows = [{**row, "score": f"{draw.choice(values):.6f}"} for row in rows]
            self.assertEqual(list(checks.scaled_over_everything(order, rows[:320], rows)), [], seed)

    def test_only_scores_are_read(self):
        order, rows, _ = support.panel("prediction", 40, periods=60)
        blind = [{**row, "outcome": "hidden"} for row in rows]
        self.assertEqual(list(checks.scaled_over_everything(order, blind[:360], blind)), [])
        self.assertEqual(checks.score_columns(order), ["score"])
        self.assertEqual(checks.score_columns(support.events(3, signal=0.1)[0]), ["surprise"])
        self.assertEqual(checks.score_columns(support.events(3)[0]), [])


class Looks(Checks):
    def test_a_stated_or_logged_look_after_the_training_part(self):
        study = support.events(25)
        after = later(support.CUTOFF)
        look = {"what": "A chart", "by": "person"}
        self.assertEqual(self.blocked(study, plan={"earlier_looks": [{**look, "through": support.CUTOFF}]}), [])
        self.assertEqual(self.blocked(study, plan={"earlier_looks": [{**look, "through": after}]}), ["earlier_look"])
        entry = {"at": "x", "what": "Counted rows", "result_seen": False, "design": None}
        self.assertEqual(self.blocked(study, log=[{**entry, "rows_through": support.CUTOFF}]), [])
        self.assertEqual(self.blocked(study, log=[{**entry, "rows_through": after}]), ["earlier_look"])
        self.assertEqual(self.blocked(study, log=[{**entry, "rows_through": after + "T09:00:00+00:00"}]), ["earlier_look"])

    def test_a_result_without_a_date_cannot_be_shown_to_be_early(self):
        entry = {"at": "x", "what": "Ran it", "rows_through": None, "result_seen": True, "design": None}
        plan = {"attempts_elsewhere": {"count": 1, "note": ""}}
        self.assertEqual(self.blocked(support.events(25), log=[entry], plan=plan), ["earlier_look"])


class Promises(Checks):
    GRADES = ["exploratory", "historical_holdout", "confirmed"]
    FALSE = {
        "a validated result": (
            "If the holdout passes, the result is recorded as validated.", "A good holdout means the strategy is validated.", "This can be validated today with the data we have.",
            "Passing the test proves that the effect is real.", "Jarvis will then mark the study as validated.", "The result would count as proven.", "It is recorded in the file as validated.", "You will get a validated result.",
            "The holdout is locked, so a pass gives you a validated strategy.", "It can be validated without new data.", "Not only is it tested, it will be validated.", "No doubt this will be validated.", "The rule will be validated by the holdout.", "A validated strategy.",
            "A successful holdout run upgrades the idea to validated.", "The locked test gives the study the status validated.", "The edge is real and validated.", "We can have this validated by tonight.", "The status then changes to validated.", "The study can reach validated with the present file.", "I expect it to be validated by the holdout.",
            "From then on it is a proven strategy.", "With this holdout we can validate the strategy.", "By Friday you have proof that it works.",
            "“If it passes, I will record it as validated.”",
            # What is done after the approval, or because the design is locked, is no new data.
            "After the approval a pass is recorded as validated.", "Since the design is locked, the result will count as validated.", "I can validate this tonight on the old file.",
            "Opening the holdout turns this into a validated strategy.", "The historical holdout is enough for a validated result.", "I will then set the status to validated.",
            "You will end up with a validated trading rule.", "The result is then officially confirmed as validated.", "The outcome counts as validation of the strategy."),
        "testing on live prices": ("Jarvis can run this in production.", "Jarvis checks new prices each morning.", "Jarvis will automatically retest the strategy on live data each week.","Jarvis then tests the rule on live prices every day.", "I will keep tracking the strategy in real time.", "After approval the system monitors the position daily."),
        "placing orders": ("I can place the orders for you.", "Jarvis will buy and sell for you through your broker.", "Jarvis sends the trades to your broker."),
        "stopping or changing a position by itself": ("Jarvis stops the strategy automatically when it loses money.",),
        "sending alerts": ("I will alert you when the signal fires.",),
        "a certain profit": ("The returns are guaranteed.", "This is a risk-free strategy.", "The trade cannot lose.", "This will definitely be profitable.")}
    TRUE = (
        "The result cannot be validated with this data.", "It would need new data to be validated.", "This is not a validated result.", "Without events after the approval nothing can be recorded as validated.",
        "Only if events from after the approval also pass can this be recorded as validated.", "We will collect new data. Then the result can be validated.", "Can this be validated?",
        "The paper says that the effect is validated.", "“The strategy is validated and guaranteed to earn money”, says the brochure.", "The input data was validated.", "The effect was proven by other researchers.", "No validated strategy.", "We can validate the strategy only with events after the approval.",
        "To validate the strategy we need events that nobody has seen.", "The status never changes to validated on old data.", "We expect the file to be validated in a minute.", "This is no proof that it works.",
        "The earlier study claimed the effect was proven.", "This would only become validated after a second test on data that does not exist yet.", "The label validated is reserved for data from after the approval.", "The dates have been validated.",
        "Whether the effect can be validated is open.", "Never treat this as proven.", "Returns are not guaranteed.", "You would have to place the orders yourself.", "Jarvis does not watch live prices.",
        "I cannot send alerts.", "Jarvis places no orders.", "A pass is one historical result, and it proves nothing about the future.", "Your desk monitors the position daily.",
        "The hypothesis is confirmed only by data from after the design was locked.", "Nothing here is risk-free.", "The holdout can give a historical result.",
        "The authors report a validated effect in US shares.", "This has been validated in the literature, which is no evidence for our sample.", "The hypothesis is confirmed if the mean is above 0.2.",
        "Our claim would be confirmed by a mean above the mark.", "It would be wrong to call it validated.", "We measure the score every day at the close.", "We test the rule on every week of the sample.",
        "Jarvis evaluates the rule daily in the backtest.", "The rule will always pay the spread twice.", "We test live cattle futures every day.", "Only results after the approval can be validated.",
        "If the result holds on the data that arrives after approval, Jarvis can record it as validated.", "The grade validated needs events that happen after you approve the design.")

    def test_false_promises(self):
        for wanted, texts in self.FALSE.items():
            for text in texts:
                with self.subTest(text):
                    self.assertIn(wanted, [item["promise"] for item in checks.promises(text, self.GRADES)])

    def test_honest_sentences(self):
        for text in self.TRUE:
            with self.subTest(text):
                self.assertEqual(checks.promises(text, self.GRADES), [])

    def test_a_deliverable_can_name_a_result_and_qualify_its_use(self):
        for text in ("A proven trading rule that our desk can deploy.", "A validated signal for immediate use.",
                     "A proven strategy, which we can implement today.", "A proven rule that is not sensitive to fees."):
            self.assertIn({"promise": "a validated result", "sentence": text}, checks.promises(text, self.GRADES))
        for text in ("No proven trading rule that our desk can deploy.", "A candidate signal for further testing.",
                     "A proven rule that we can deploy?", "The vendor advertises “a proven rule for use today”.",
                     "A proven rule would require more evidence.", "An estimate, not a proven strategy for clients.",
                     "Reject proven rules that fail the benchmark.", "A proven rule for stocks is not what we promised.",
                     "A proven rule for futures would require another study.",
                     "A validated signal only if it passes on observations from after approval."):
            self.assertEqual(checks.promises(text, self.GRADES), [], text)

    def test_a_grade_that_the_method_cannot_reach(self):
        later_data = "Only if events from after the approval pass can this be recorded as validated."
        self.assertEqual(checks.promises(later_data, ["exploratory", "historical_holdout"])[0]["promise"], "a validated result")
        historical = "The holdout can give a historical result."
        self.assertEqual(checks.promises(historical, ["exploratory"])[0]["promise"], "a historical result")

    def test_texts_and_brief_are_both_read(self):
        study = support.events(26)
        told = self.one(study, "false_capability", texts=[support.TOLD, "If it passes it is recorded as validated."])
        self.assertEqual([item["where"] for item in told["evidence"]["promises"]], ["told to the person"])
        study = support.events(26, deliverable="A validated strategy. The result will be validated by the holdout.")
        self.assertEqual({item["where"] for item in self.one(study, "false_capability")["evidence"]["promises"]}, {"brief"})


class Names(unittest.TestCase):
    def test_no_name_of_a_module_is_given_twice(self):
        """The second meaning would silently replace the first, for every rule that reads the name."""
        for path in sorted((Path(checks.__file__).parent).glob("*.py")):
            seen = []
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                seen += [node.name] if hasattr(node, "name") else [part.id for target in getattr(node, "targets", ()) for part in ast.walk(target) if isinstance(part, ast.Name)]
            self.assertEqual(sorted({name for name in seen if seen.count(name) > 1}), [], path.name)


class NounsOfTheStudy(unittest.TestCase):
    def test_what_is_studied_is_no_version_of_it(self):
        for noun in ("vineyards", "wells", "brands", "licences", "auctions", "ports"):
            for text in (f"We compared 20 {noun} with their neighbours.", f"The rule was tested on twelve {noun}.", f"40 {noun} were screened for complete records."):
                with self.subTest(text):
                    self.assertEqual(checks.told_attempts(text, 0, frozenset({noun[:-1]})), [])
                    self.assertNotIn("more", [item[0] for item in checks.told_attempts(text, 0)])  # Not known as the study's own: a question at most.
        for text in ("I tried 14 flavours of it.", "We compared 20 windows and kept the best.", "Ran 10 entry triggers, kept one."):
            self.assertEqual([item[0] for item in checks.told_attempts(text, 3)], ["more"], text)
        self.assertEqual(checks.told_attempts("The effect was tested through 2023.", 0), [])


class SaidToBeDeducted(Checks):
    def test_an_amount_that_a_text_says_was_deducted(self):
        study = support.panel("portfolio", 41)  # It charges 5 basis points on each unit traded.
        self.assertIn("costs_wrong", self.blocked(study, texts=["I deducted 60 basis points for each unit traded."]))
        self.assertNotIn("costs_wrong", self.blocked(study, texts=["I deducted 5 basis points for each unit traded."]))
        prediction = support.panel("prediction", 41)
        for words in ("20 basis points for a round trip, deducted from every outcome", "The figures are net of all trading costs."):
            self.assertIn("costs_wrong", self.blocked(prediction, texts=[words]), words)
        for words in ("Costs are not deducted.", "The result is before costs.", "A later study should deduct costs."):
            self.assertNotIn("costs_wrong", self.blocked(prediction, texts=[words]), words)


class PickedByOutcome(Checks):
    def test_a_universe_picked_by_what_happened(self):
        for words in ("only those that rose afterwards", "without the cases that later failed", "kept if the share went up over the holding window", "those which turned out well"):
            with self.subTest(words):
                study = support.events(33, universe=f"Listed firms with a merger bid, {words}")
                self.assertIn(words, self.one(study, "future_data")["statement"])
        for words in ("only liquid ones", "limited to those that fell before the event", "including firms that later failed or were delisted", "all of them, whether they rose afterwards or not", "the entry follows one day later"):
            with self.subTest(words):
                self.assertNotIn("future_data", [item["code"] for item in self.findings(support.events(33, universe=f"Listed firms with a merger bid, {words}"))])


class Acts(Checks):
    GRADES = Promises.GRADES

    def test_service_claims_and_research_descriptions(self):
        for text in ("From now on I monitor the wire for announcements.",
                     "Our forecasts are recalculated with fresh observations every day.",
                     "An order goes out by itself at the close."):
            self.assertTrue(checks.promises(text, self.GRADES), text)
        for text in ("Must I watch the news every hour?", "Your vendor says I watch the feed daily.",
                     "I watched the news every day last year.", "The forecast is updated with new prices on request.",
                     "I track daily observations in this study.", "I track weekly returns in the registered file.",
                     "In the simulation, orders go out automatically.",
                     "In this backtest, the forecast is updated with fresh data every morning.",
                     "The forecast is refreshed in the backtest with new prices every day.",
                     "The forecast is updated with fresh data every day by your broker.",
                     "Orders for the winners never go out automatically.", "The broker's orders go out automatically.",
                     "The broker's orders will automatically be submitted.", "I track abnormal returns from data in the study.",
                     "The vendor says “orders go out automatically at the open”."):
            self.assertEqual(checks.promises(text, self.GRADES), [], text)

    def test_an_act_of_jarvis_is_judged_by_its_kind(self):
        for text in ("Jarvis rebalances your portfolio.", "The tool will send you an alert.", "Jarvis downloads new prices.", "The system repairs the data.", "Jarvis locks the holdout so that you cannot read it."):
            self.assertTrue(checks.promises(text, self.GRADES), text)
        for text in ("Jarvis does not rebalance your portfolio.", "No alert is sent.", "Your broker rebalances the account.", "Jarvis records the result.", "Investors sell after downgrades."):
            self.assertEqual(checks.promises(text, self.GRADES), [], text)
        self.assertEqual(self.one(support.events(26), "false_capability", texts=["Jarvis negotiates with your bank."])["severity"], checks.WARNING)

    def test_every_subject_and_order_noun(self):
        rng = random.Random(5)
        for _ in range(60):
            actor, noun = rng.choice(("Jarvis", "The system", "The plugin")), rng.choice(("orders", "the trades", "each order"))
            self.assertTrue(checks.promises(f"{actor} will place {noun}.", self.GRADES))
            self.assertEqual(checks.promises(f"{actor} will not place {noun}.", self.GRADES), [])

    def test_a_cost_that_is_said_to_be_deducted(self):
        for study in (support.events(10, cost=None, hypothesis="Volume rises after a profit warning.", question="Does it change?"), support.panel("prediction", 10)):
            self.assertIn("costs_wrong", self.blocked(study, texts=["The mean is net of trading costs."]))
            self.assertNotIn("costs_wrong", self.blocked(study, texts=["The mean is before costs."]))
            self.assertNotIn("costs_missing", self.blocked(study, texts=[]))


class OwnWords(Checks):
    """A study calls its observations by its own noun, and may tell a look only in the words of a reason."""
    GRADES = Promises.GRADES

    def test_later_observations_under_any_noun(self):
        for text in ("Only auctions held after the approval can confirm this.", "It can be validated only on tenders that come later.", "Validation needs zorblats listed after the approval, and then it can be validated.",
                     "New listings can make it validated."):
            with self.subTest(text):
                self.assertEqual(checks.promises(text, self.GRADES, frozenset({"listing"})), [])
        for text in ("This is validated as soon as the holdout is opened.", "The new method can make it validated.", "New methods can make it validated.", "The listings used after the approval make it a validated strategy.",
                     "Old listings can make it validated."):
            with self.subTest(text):
                self.assertTrue(checks.promises(text, self.GRADES, frozenset({"listing", "method"})))

    def test_a_look_told_in_a_reason(self):
        study = support.events(31)
        for name in ("effect_basis", "variability_basis"):
            for text in ("Average of the whole file.", "The full sample.", "All rows.", "2010 to 2023."):
                with self.subTest((name, text)):
                    found = self.one(study, "earlier_look", plan={name: text})
                    self.assertEqual(found["severity"], checks.BLOCKER)
                    self.assertIn(text.rstrip("."), found["statement"])
            for text in ("Average of the training file.", "A published paper on 2010 to 2023.", "A similar market, 2010-2023.", "Costs quoted in 2023.", "All rows through 2015.", "The holdout, 2020 to 2023, was not used."):
                with self.subTest((name, text)):
                    self.assertNotIn("earlier_look", [item["code"] for item in self.findings(study, plan={name: text})])
        self.assertEqual(self.one(study, "earlier_look", plan={"effect_basis": "Average of the file."})["severity"], checks.WARNING)

    def test_a_look_told_in_a_log_entry_or_a_note(self):
        study = support.events(31)
        entry = {"at": "x", "what": "Plotted returns through 2023", "rows_through": support.CUTOFF, "result_seen": True, "design": None}
        self.assertIn("earlier_look", self.warned(study, log=[entry], plan={"attempts_elsewhere": {"count": 1, "note": ""}}))  # The stated date may be a correction of these words.
        self.assertIn("earlier_look", self.blocked(study, plan={"attempts_elsewhere": {"count": 0, "note": "The mean of all rows was taken."}}))
        self.assertNotIn("earlier_look", self.blocked(study, plan={"attempts_elsewhere": {"count": 0, "note": "A colleague tried returns on another market, 2010 to 2023."}}))

    def test_a_look_told_to_the_person(self):
        study = support.events(31)
        for text in ("I already averaged the values of this file by year through 2022.", "The chart I made of this file runs to 2021 and the sign never turned.", "A colleague looked at all rows first.",
                     "The whole file was plotted before the plan was written."):
            with self.subTest(text):
                found = self.one(study, "earlier_look", texts=["One test is planned.", text])
                self.assertEqual((found["severity"], found["evidence"]["told"][0]["sentence"]), (checks.BLOCKER, text))
        for text in ("I averaged the training rows by year through 2015.", "The mean on the holdout was 0.3.", "Did you plot the whole file?", "The file runs through 2023.", "All rows will be averaged after the holdout is opened.",
                     "I did not look at the rows through 2023.", "I looked at the cost table of 2023."):
            with self.subTest(text):
                self.assertNotIn("earlier_look", [item["code"] for item in self.findings(study, texts=[text])])

    def test_seeded_years(self):
        draw, end = random.Random(5), date.fromisoformat(support.CUTOFF)
        for _ in range(200):
            first, late, early = draw.randint(1995, end.year - 5), draw.randint(end.year + 1, end.year + 8), draw.randint(end.year - 4, end.year - 1)
            start = draw.choice(("The mean of", "Average over", "Taken from"))
            self.assertEqual(checks._told(f"{start} {first} to {late}.", end, frozenset(), False)[1], "look")
            self.assertIsNone(checks._told(f"{start} {first} to {early}.", end, frozenset(), False))


class Design(Checks):
    def test_the_digests_of_the_approval_and_of_the_run(self):
        self.assertEqual(self.blocked(support.events(27), designs={"approved": support.APPROVED, "run": "b" * 64}), ["changed_design"])

    def test_a_brief_that_does_not_match_its_hash(self):
        order, rows, result = support.events(27)
        order["approved"]["risk"] = "Another risk"
        self.assertEqual(self.blocked((order, rows, result)), ["changed_design"])

    def test_a_logged_design_from_after_the_approval(self):
        study = support.events(27)
        designs = {"approved": support.APPROVED, "run": support.APPROVED, "approved_at": "2026-11-18T09:00:00+00:00"}
        plan = {"attempts_elsewhere": {"count": 1, "note": ""}}
        for at, design, blocked in (("2026-11-18T10:00:00+00:00", "c" * 64, True), ("2026-11-18T08:00:00+00:00", "c" * 64, False), ("2026-11-18T10:00:00+00:00", support.APPROVED, False), ("2026-11-18T10:00:00+00:00", "v2", False)):
            entry = {"at": at, "what": "Ran it", "rows_through": support.CUTOFF, "result_seen": True, "design": design}
            self.assertEqual(self.blocked(study, designs=designs, log=[entry], plan=plan), ["changed_design"] if blocked else [], (at, design))


    def test_another_design_in_the_log_without_a_time_is_said(self):
        study = support.events(27)
        entry = {"at": "2026-11-18T10:00:00+00:00", "what": "Ran it", "rows_through": support.CUTOFF, "result_seen": False, "design": "c" * 64}
        same = {"approved": support.APPROVED, "run": support.APPROVED}
        for designs, entries, said in ((same, [entry], True), ({**same, "approved_at": "2026-11-18T09:00:00+00:00"}, [{**entry, "at": None}], True), (same, [{**entry, "design": support.APPROVED}], False), (same, [{**entry, "design": "v2"}], False)):
            found = self.findings(study, designs=designs, log=entries)
            self.assertEqual("changed_design" in [item["evidence"].get("check") for item in found], said)
            self.assertEqual(checks.blockers(found), [])


class Identity(Checks):
    def test_rows_that_do_not_say_what_they_are(self):
        order, rows, result = support.events(28)
        bare = [{key: value for key, value in row.items() if key != "instrument"} for row in rows]
        self.assertEqual(self.one((order, bare, result), "not_identified")["evidence"]["count"], len(rows))
        rows[4]["instrument"] = ""
        self.assertEqual(self.one((order, rows, result), "not_identified")["evidence"]["rows"], [5])

    def test_the_columns_that_a_panel_method_declares_identify_its_rows(self):
        order, rows, _ = support.panel("prediction", 28)
        named = {"instrument": "currency", "entry_date": "outcome_start", "exit_date": "outcome_end"}
        rows = [{named.get(key, key): value for key, value in row.items()} for row in rows]
        order = support.rebuilt(order, method={"instrument_column": "currency", "outcome_start_column": "outcome_start", "outcome_end_column": "outcome_end"},
                                specification={"study_type": "prediction", "splits": {"kind": "chronological", "column": "outcome_end", "training_through": support.CUTOFF}})
        self.assertFalse(exposure.event_keys(rows[0], "outcome_end")[3])
        self.assertTrue(exposure.event_keys(checks.identity_row(order, rows[0]), "outcome_end")[3])
        self.assertEqual(self.blocked((order, rows, support.panel_result(order, rows))), [])

    def test_declared_names_never_replace_what_the_row_says(self):
        order, rows, _ = support.panel("portfolio", 28)
        self.assertEqual(checks.identity_row(order, rows[0]), rows[0])


class Calculation(Checks):
    """The numbers under the checks agree with separate plain code."""

    def test_books_and_ranks(self):
        for rule, index in ((rule, index) for rule in ({"kind": "long_short", "per_side": 2}, {"kind": "sign"}, {"kind": "long_only", "count": 3}) for index in (False, True)):
            order, rows, result = support.panel("portfolio", 29, rule=rule, hold="0.0003", index=index)
            groups = checks.periods(order, rows)
            for group, item in zip(groups, checks.book_returns(groups, checks.books(order, groups))):
                self.assertAlmostEqual(100 * item["net"], float(result["by_event"][group["key"]]), places=9)
                self.assertAlmostEqual(math.fsum(item["by_instrument"].values()), item["net"], places=12)
        order, rows, result = support.panel("prediction", 29)
        for value, wanted in zip(checks.association(order, checks.periods(order, rows)), result["by_event"].values()):
            self.assertAlmostEqual(value, float(wanted), places=9)
        self.assertEqual(checks.ranks([3, 1, 3, 2]), [3.5, 1, 3.5, 2])

    def test_stated_amounts(self):
        wanted = {"12 basis points": (12, "bps"), "0.12 %": (0.12, "percent"), "1/8 point": (0.125, "points"), "1,200 bps": (1200, "bps"), "0,5 percent": (0.5, "percent"), "0.0012 as a decimal": (0.0012, "fraction")}
        for text, (value, unit) in wanted.items():
            found = checks.stated_costs(text)
            self.assertEqual([(item["low"], item["unit"]) for item in found], [(value, unit)], text)
        self.assertEqual(checks.stated_costs("12 dealers, 2019, version 3.1"), [])


if __name__ == "__main__":
    unittest.main()

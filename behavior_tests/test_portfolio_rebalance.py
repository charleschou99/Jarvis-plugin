"""The portfolio method against an independent calculation, by hand, at its limits and on damaged input."""
from decimal import Decimal, localcontext
from fractions import Fraction
import random
import unittest

import panel_reference
from kit import checks, panel_spec, panels
from panel_support import NAMES, panel, run, settings, specification

PAIRS = {"kind": "long_short", "per_side": 2}


def small(*periods, **method):
    """Periods of {name: (score, return, trade cost, hold cost)}, one month each from 2021."""
    rows = []
    for number, cards in enumerate(periods, 1):
        for name, (score, move, trade, hold) in cards.items():
            rows.append({"instrument": name, "decision_date": f"2021-{number:02d}-01", "available_at": f"2021-{number:02d}-01", "entry_date": f"2021-{number:02d}-01",
                         "exit_date": f"2021-{number + 1:02d}-01", "score": score, "period_return": move, "trade_cost": trade, "hold_cost": hold})
    return rows, settings(**{"weighting": {"kind": "long_short", "per_side": 1}, **method})


class Independent(unittest.TestCase):
    def agree(self, method, rows, formula=None):
        result, spec = run(method, rows), specification(method)
        days, amounts, held, _ = panel_reference.calculate(spec, rows, formula)
        self.assertEqual(result["by_event"], {day: panels.text(amount) for day, amount in zip(days, amounts)})
        self.assertEqual([entry["period"] for entry in result["positions"]], days)
        for entry, book in zip(result["positions"], held):
            self.assertEqual((entry["long"], entry["short"]), tuple(sorted(name for name, weight in book.items() if weight * side > 0) for side in (1, -1)))
        self.assertEqual(result["n"], len(days))
        self.assertEqual(result["mean_excess_change"], panels.text(sum(amounts) / len(amounts)))
        self.assertEqual(sum(Decimal(one["net"]) for one in result["by_instrument"].values()).quantize(Decimal("1e-20")),
                         (sum(map(Decimal, result["by_event"].values())) + Decimal(result["benchmark_mean"]) * len(days)).quantize(Decimal("1e-20")))
        if len(days) > 1:
            wanted = panel_reference.statistics(amounts, method["periods_per_year"], result["newey_west"]["lag"])
            for name, key in (("standard_deviation", "sd"), ("t_statistic", "t"), ("t_statistic_careful", "careful"), ("sharpe_ratio", "sharpe"), ("maximum_drawdown", "fall")):
                self.assertAlmostEqual(float(result[name]), wanted[key], places=9, msg=name)
        return result

    def test_made_up_panels(self):
        for number, (changes, options) in enumerate((
                ({"weighting": PAIRS}, {"periods": 40}),
                ({"weighting": PAIRS}, {"periods": 30, "whole_scores": True}),  # Many equal scores.
                ({"weighting": {"kind": "sign"}}, {"periods": 30, "whole_scores": True}),  # Scores of 0 are not held.
                ({"weighting": {"kind": "long_only", "count": 3}}, {"periods": 24}),
                ({"trade_cost_column": None, "hold_cost_column": None}, {"periods": 24}),
                ({"hold_cost_column": None, "weighting": {"kind": "long_only", "count": 6}}, {"periods": 6}),
                ({"weighting": PAIRS}, {"periods": 1}))):
            with self.subTest(number):
                self.agree(settings(**changes), panel(seed=number, **options))

    def test_periods_missing_in_between(self):
        """Four calculations of the same gaps: the method, the second one from the specification, the one of the checks and the independent one."""
        for number, weighting in enumerate((PAIRS, {"kind": "sign"}, {"kind": "long_only", "count": 3})):
            for with_exit in (False, True):
                with self.subTest(weighting=weighting["kind"], exit_cost=with_exit):
                    rows = panel(periods=40, seed=20 + number)
                    days = sorted({row["exit_date"] for row in rows})
                    gone = {*days[4:6], days[17], days[-2]}
                    rows = [{**row, **({"exit_cost": row["trade_cost"]} if with_exit else {})} for row in rows if row["exit_date"] not in gone]
                    if with_exit:  # Sold at another rate than bought, but only where the book is really closed.
                        starts = {row["entry_date"] for row in rows}
                        costs = {(row["entry_date"], row["instrument"]): row["trade_cost"] for row in rows}
                        for row in rows:
                            row["exit_cost"] = costs[row["exit_date"], row["instrument"]] if row["exit_date"] in starts else "0.0071"
                    method = settings(weighting=weighting, **({"exit_cost_column": "exit_cost"} if with_exit else {}))
                    result = self.agree(method, rows)
                    self.assertEqual(result["gaps_between_periods"]["count"], 3)
                    order = {"question": "?", "unit": result["unit"], "analysis_method": method, "approved": {"analysis_method": method, "specification": specification(method)}}
                    decisions = [{"row": at, "id": at, "included": True} for at in range(1, len(rows) + 1)]
                    second = panel_spec.trace(specification(method), rows, decisions)["rows"]
                    self.assertEqual({one["id"]: panels.text(Decimal(one["contribution"])) for one in second}, result["by_event"])
                    groups = checks.periods(order, rows)
                    for group, item in zip(groups, checks.book_returns(groups, checks.books(order, groups))):
                        self.assertAlmostEqual(100 * item["net"], float(result["by_event"][group["key"]]), places=9)
                    self.between(method, rows, result)

    def between(self, method, rows, result):
        """The choice for the days between: "sold" is what a design without it means, and "held" charges only changed weights. Every calculation follows it."""
        sold, held = ({**method, "between_periods": choice} for choice in ("sold", "held"))
        self.assertEqual({**self.agree(sold, rows), "limitations": None}, {**result, "limitations": None})
        kept, spec = self.agree(held, rows), specification(held)
        self.assertLess(Decimal(kept["cost_mean"]), Decimal(result["cost_mean"]))
        self.assertEqual((kept["gross_mean"], kept["gaps_between_periods"]), (result["gross_mean"], result["gaps_between_periods"]))
        second = panel_spec.trace(spec, rows, [{"row": at, "id": at, "included": True} for at in range(1, len(rows) + 1)])["rows"]
        self.assertEqual({one["id"]: panels.text(Decimal(one["contribution"])) for one in second}, kept["by_event"])
        order = {"question": "?", "unit": result["unit"], "analysis_method": held, "approved": {"analysis_method": held, "specification": spec}}
        groups = checks.periods(order, rows)
        for group, item in zip(groups, checks.book_returns(groups, checks.books(order, groups), kept=checks.keeps(order))):
            self.assertAlmostEqual(100 * item["net"], float(kept["by_event"][group["key"]]), places=9)

    def test_missing_instruments_and_scores(self):
        chance, rows = random.Random(5), panel(periods=40, names=(*NAMES, "GOLF", "HOTEL", "INDIA", "JULIET"), seed=8)
        rows = [{**row, "score": ""} if chance.random() < 0.1 else row for row in rows if chance.random() > 0.15]
        result = self.agree(settings(weighting=PAIRS, allow_missing=True), rows)
        self.assertGreater(result["missing_instrument_periods"], 40)
        self.assertTrue(any("left out" in text and "bankruptcy" in text for text in result["limitations"]))
        with self.assertRaisesRegex(ValueError, "no (?:row|score) in the period that ends on"):
            run(settings(weighting=PAIRS), rows)

    def test_a_benchmark_for_each_period(self):
        rows = [{**row, "index_return": f"0.0{int(row['exit_date'][5:7]) % 7}"} for row in panel(periods=20)]
        result = self.agree(settings(weighting=PAIRS, benchmark={"kind": "column", "column": "index_return"}), rows)
        self.assertNotEqual(result["benchmark_mean"], "0")
        rows[3]["index_return"] = "0.5"
        with self.assertRaisesRegex(ValueError, "different values within the period"):
            run(settings(weighting=PAIRS, benchmark={"kind": "column", "column": "index_return"}), rows)

    def test_a_carry_strategy_with_a_formula_and_its_own_exit_cost(self):
        """Rank by a formula of two prices, long and short k, a cost on each change of weight, another one at the last exit, and a holding cost."""
        chance, rows, scores = random.Random(2), panel(periods=18, seed=4), {}
        for row in rows:
            spot, forward = (round(chance.uniform(0.9, 1.1), 5) for _ in range(2))
            row.update(spot=str(spot), forward=str(forward), exit_cost=row["trade_cost"])
            scores[row["exit_date"], row["instrument"]] = Fraction(str(spot)) / Fraction(str(forward)) - 1
        costs = {(row["entry_date"], row["instrument"]): row["trade_cost"] for row in rows}
        for row in rows:  # The way out of one period is the way into the next. Only the last one is new.
            row["exit_cost"] = costs.get((row["exit_date"], row["instrument"]), "0.009")
        method = settings(weighting=PAIRS, score={"kind": "formula", "formula": "$spot / $forward - 1"}, score_inputs=["spot", "forward"], exit_cost_column="exit_cost")
        result = self.agree(method, rows, scores)
        cheap = run({key: value for key, value in method.items() if key != "exit_cost_column"}, rows)
        last = max(result["by_event"])
        self.assertEqual({day for day in result["by_event"] if result["by_event"][day] != cheap["by_event"][day]}, {last})
        rows[0]["exit_cost"] = "0.02"
        with self.assertRaisesRegex(ValueError, "A change of weight is charged once"):
            run(method, rows)

    def test_a_formula_that_looks_back_starts_later(self):
        rows = [{**row, "level": row["score"]} for row in panel(periods=10)]
        days = sorted({row["exit_date"] for row in rows})
        level = {(row["exit_date"], row["instrument"]): Fraction(row["score"]) for row in rows}
        scores = {(day, name): (level[day, name] + level[days[at - 1], name]) / 2 for at, day in enumerate(days) if at for name in NAMES}
        method = settings(weighting=PAIRS, score={"kind": "formula", "formula": "Mean($level, 2)"}, score_inputs=["level"])
        result = self.agree(method, rows, scores)
        self.assertEqual((result["n"], result["periods_before_the_first_score"]), (9, 1))
        with self.assertRaisesRegex(ValueError, "Supply more periods or use a shorter window"):
            run({**method, "score": {"kind": "formula", "formula": "Mean($level, 11)"}}, rows)


class ByHand(unittest.TestCase):
    def test_costs_of_a_kept_a_reversed_and_a_dropped_position(self):
        rows, method = small({"A": ("2", "0.10", "0.01", "0"), "B": ("1", "0.04", "0.02", "0"), "C": ("0", "0", "0.03", "0")},
                             {"A": ("2", "0", "0.01", "0"), "B": ("0", "0", "0.02", "0"), "C": ("1", "0", "0.03", "0")})
        # Period 1: +A -C, 0.10 - 0 less 0.01 and 0.03. Period 2: +A -B. C is bought back at 0.03, B sold at 0.02, and at the end A 0.01 and B 0.02.
        self.assertEqual(run(method, rows)["by_event"], {"2021-02-01": "6", "2021-03-01": "-8"})

    def test_a_missing_period_closes_the_book_and_opens_it_again(self):
        """The same book before and after: nothing changes without the gap, and with it everything is sold at one end and bought at the other."""
        cards = {"A": ("2", "0.10", "0.01", "0"), "B": ("1", "0.04", "0.02", "0")}
        rows, method = small(cards, cards, cards)
        self.assertEqual(run(method, rows)["by_event"], {"2021-02-01": "3", "2021-03-01": "6", "2021-04-01": "3"})
        whole = run(method, rows)
        self.assertEqual(whole["gaps_between_periods"], {"count": 0, "longest_in_days": 0})
        self.assertFalse(any(text.startswith("GAPS") for text in whole["limitations"]))
        torn = run(method, [row for row in rows if row["exit_date"] != "2021-03-01"])
        self.assertEqual(torn["by_event"], {"2021-02-01": "0", "2021-04-01": "0"})
        self.assertEqual(torn["cost_mean"], "6")
        self.assertEqual(torn["gaps_between_periods"], {"count": 1, "longest_in_days": 28})
        said = next(text for text in torn["limitations"] if text.startswith("GAPS"))
        self.assertIn("after 1 of the 2 periods the next entry comes on a later day than the exit, up to 28 days later", said)
        self.assertIn("both are charged", said)
        self.assertIn("The design does not say which of the two holds", said)
        kept = run({**method, "between_periods": "held"}, [row for row in rows if row["exit_date"] != "2021-03-01"])
        self.assertEqual((kept["by_event"], kept["cost_mean"]), ({"2021-02-01": "3", "2021-04-01": "3"}, "3"))
        said = next(text for text in kept["limitations"] if text.startswith("GAPS"))
        self.assertIn("The design says that the book is held on", said)
        self.assertNotIn("both are charged", said)

    def test_days_without_a_book_after_every_period(self):
        """No column says that a weekend is one. What the file says is that nothing was held, so each exit and each entry is paid."""
        cards = {"A": ("2", "0.10", "0.01", "0"), "B": ("1", "0.04", "0.02", "0")}
        rows, method = small(cards, cards, exit_cost_column="exit_cost")
        rows = [{**row, "entry_date": row["entry_date"][:8] + "03", "exit_cost": "0.03"} for row in rows]
        self.assertEqual(run(method, rows)["by_event"], {"2021-02-01": "-3", "2021-03-01": "-3"})

    def test_an_instrument_that_disappears_is_sold_at_its_last_known_cost(self):
        cards = {name: (score, "0", "0.01", "0") for name, score in (("A", "3"), ("B", "2"), ("C", "1"), ("D", "0"))}
        rows, method = small(cards, {name: card for name, card in cards.items() if name != "A"}, allow_missing=True)
        self.assertEqual(run(method, rows)["by_event"], {"2021-02-01": "-2", "2021-03-01": "-4"})

    def test_a_flat_period_with_the_sign_rule(self):
        rows, method = small({"A": ("1", "0.1", "0.01", "0"), "B": ("-1", "0", "0.01", "0")}, {"A": ("0", "0.9", "0.01", "0"), "B": ("0", "0.9", "0.01", "0")}, weighting={"kind": "sign"})
        result = run(method, rows)
        self.assertEqual(result["by_event"], {"2021-02-01": "4", "2021-03-01": "-1"})
        self.assertEqual(result["positions"][1]["long"] + result["positions"][1]["short"], [])

    def test_equal_scores_are_settled_by_name_and_counted(self):
        rows, method = small({name: ("1", "0", "0", "0") for name in ("b", "a", "C", "d")})
        result = run(method, list(reversed(rows)))
        self.assertEqual((result["positions"][0]["long"], result["positions"][0]["short"]), (["C"], ["d"]))
        self.assertEqual(result["periods_chosen_by_name"], 1)
        self.assertTrue(any("instrument name" in text for text in result["limitations"]))
        self.assertEqual(run(*reversed(small({name: (str(number), "0", "0", "0") for number, name in enumerate("abcd")})))["periods_chosen_by_name"], 0)

    def test_one_period_has_no_spread(self):
        result = run(*reversed(small({"A": ("1", "0.1", "0", "0"), "B": ("0", "0", "0", "0")})))
        self.assertEqual((result["n"], result["mean_excess_change"], result["t_statistic"], result["interval_95"], result["sharpe_ratio"]), (1, "10", None, None, None))

    def test_a_book_that_never_changes_is_called_one_bet(self):
        rows = [{**row, "score": str(NAMES.index(row["instrument"]))} for row in panel(periods=60)]
        result = run(settings(weighting=PAIRS), rows)
        self.assertEqual(result["concentration"], {"distinct_books": 1, "largest_share_of_gross_exposure": "0.25", "periods_with_same_book_share": "1", "effective_bets": "1"})
        self.assertTrue(any("1 different books, which is 1.0 effective bets" in text for text in result["limitations"]))

    def test_the_order_of_the_rows_and_the_callers_arithmetic_change_nothing(self):
        rows, method = panel(periods=20), settings(weighting=PAIRS)
        wanted = run(method, rows)
        with localcontext() as context:
            context.prec = 5
            self.assertEqual(run(method, rows[::-1]), wanted)

    def test_scores_that_differ_only_in_a_late_digit_are_not_equal(self):
        """The names are in the opposite order, so a rounded score would turn the book around."""
        rows, method = small({name: (f"0.{'3' * 33}{number}", "0", "0", "0") for number, name in enumerate("ABCD")})
        for precision in (5, 28):
            with localcontext() as context:
                context.prec = precision
                result = run(method, rows)
            self.assertEqual((result["positions"][0]["long"], result["positions"][0]["short"], result["periods_chosen_by_name"]), (["D"], ["A"], 0))


class Timing(unittest.TestCase):
    def test_a_late_score_is_reported_first(self):
        rows, method = panel(), settings(weighting=PAIRS)
        self.assertEqual(run(method, rows)["timing"], {"scores_known_after_the_decision": 0, "decisions_after_the_entry": 0, "availability_shown": True})
        rows[7]["available_at"] = rows[7]["entry_date"]
        result = run(method, rows)
        self.assertEqual(result["timing"]["scores_known_after_the_decision"], 1)
        self.assertRegex(result["limitations"][0], "^FUTURE DATA: 1 rows")

    def test_a_decision_after_the_entry_is_reported(self):
        rows = [{**row, "decision_date": row["exit_date"]} for row in panel()]
        self.assertRegex(run(settings(weighting=PAIRS), rows)["limitations"][0], "decision after the entry")

    def test_times_on_the_same_day(self):
        rows = [{**row, "decision_date": row["entry_date"], "available_at": row["entry_date"] + "T09:00:00+00:00"} for row in panel()]
        self.assertEqual(run(settings(weighting=PAIRS), rows)["timing"]["scores_known_after_the_decision"], 0, "a date alone does not show that a time on it is too late")
        rows = [{**row, "decision_date": row["entry_date"] + "T08:00:00+00:00"} for row in rows]
        self.assertEqual(run(settings(weighting=PAIRS), rows)["timing"]["scores_known_after_the_decision"], len(rows))

    def test_without_an_availability_column_it_says_so(self):
        result = run(settings(weighting=PAIRS, available_column=None), panel())
        self.assertFalse(result["timing"]["availability_shown"])
        self.assertTrue(any("No column says when the score was known" in text for text in result["limitations"]))


class Refused(unittest.TestCase):
    def refused(self, why, change, **method):
        rows = panel()
        change(rows)
        with self.assertRaisesRegex(ValueError, why):
            run(settings(**{"weighting": PAIRS, **method}), rows)

    def test_damaged_rows(self):
        def put(**cells):
            return lambda rows: rows[3].update(cells)
        for why, change in (("more than one row for ALFA", lambda rows: rows.append(dict(rows[0]))),
                            ("BETA has no row", lambda rows: rows.pop(1)),
                            ("DELTA has no score", put(score="")),
                            ("names no instrument", put(instrument=" ")),
                            ("missing or invalid", put(period_return="")), ("missing or invalid", put(period_return="n/a")), ("must be finite", put(period_return="NaN")),
                            ("must be finite", put(score="Infinity")), ("far too large", put(score="1e999999")), ("far too large", put(period_return="1e999999")), ("far too large", put(trade_cost="1e-999999")), ("missing or invalid", put(score="1,5")),
                            ("missing or invalid", put(trade_cost="")), ("missing or invalid", put(hold_cost="")),
                            ("do not share one decision and one entry", put(decision_date="2020-12-30")), ("do not share one decision and one entry", put(entry_date="2021-01-02")),
                            ("not a valid date", lambda rows: [row.update(decision_date="2021-02-30") for row in rows[:6]]),
                            ("at least one row", lambda rows: rows.clear())):
            with self.subTest(why):
                # A cost is read only where it is charged, so the damaged row has to be held.
                self.refused(why, change, weighting={"kind": "sign"})

    def test_a_missing_return_stops_the_study_even_if_it_is_not_held(self):
        """To skip it would need the knowledge that the return is missing, which came after the decision."""
        def change(rows):
            middle = sorted(rows[:6], key=lambda row: Decimal(row["score"]))[2]
            middle["period_return"] = ""
        self.refused("missing or invalid", change, allow_missing=True)

    def test_periods_that_overlap_or_end_before_they_start(self):
        self.refused("must not overlap", lambda rows: [row.update(entry_date="2021-01-20", decision_date="2021-01-19") for row in rows[6:12]])
        self.refused("entry after its end", lambda rows: [row.update(entry_date="2021-02-20") for row in rows[:6]])
        self.refused("does not start after the one before", lambda rows: [row.update(entry_date="2021-01-01", decision_date="2020-12-31") for row in rows[6:12]])

    def test_too_few_instruments(self):
        self.refused("has only 6 instruments with a score. The rule needs 8", lambda rows: None, weighting={"kind": "long_short", "per_side": 4})
        self.refused("The rule needs 7", lambda rows: None, weighting={"kind": "long_only", "count": 7})

    def test_a_period_without_any_score(self):
        self.refused("has no instrument with a score", lambda rows: [row.update(score="") for row in rows[12:18]], weighting={"kind": "sign"}, allow_missing=True)

    def test_the_wrong_unit(self):
        with self.assertRaisesRegex(ValueError, "reports in percentage points per period"):
            run(settings(weighting=PAIRS), panel(), unit="percent")


if __name__ == "__main__":
    unittest.main()

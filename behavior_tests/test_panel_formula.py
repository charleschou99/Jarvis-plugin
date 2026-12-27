"""The formula language over a panel: what a value is, and what it can never depend on."""
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
import random
import statistics
import sys
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lab import panel_formula as language  # noqa: E402
from lab.formula import FormulaError  # noqa: E402

SETTINGS = {"instrument_column": "name", "decision_column": "decided", "available_column": "known", "return_column": "gain", "session_column": "closed",
            "trade_cost_column": "fee", "hold_cost_column": None, "benchmark": {"kind": "column", "column": "market"}, "score_inputs": ["close", "volume"]}
FORMULAS = ["$close", "$close/Ref($close,3)-1", "Mean($close,4)", "Rank($close)", "Rank(Delta($volume,2))*Rank($close)", "Corr($close,$volume,5)", "Std($close,6)/Mean($volume,6)",
            "If($close>0,$volume,-$volume)", "EMA($close,4)-WMA($close,4)", "Slope($close,5)+Resi($close,5)+Rsquare($close,5)", "Skew($close,6)+Kurt($close,6)", "Quantile($close,5,0.3)-Med($close,5)",
            "Max($close,3)-Min($close,3)+Mad($close,3)", "Sum(Rank($close),3)", "Greater($close,Less($volume,Abs($close)))", "Log(Abs($close)+1)*Sign($close)", "Cov(Rank($close),Rank($volume),4)"]


def made(periods=20, names=5, seed=3):
    rng = random.Random(seed)
    rows = [{"name": f"N{name}", "decided": f"2020-01-{day:02d}", "known": f"2020-01-{day:02d}", "closed": f"2020-02-{day:02d}", "fee": "0.1", "market": "0.2",
             "gain": f"{rng.gauss(0, 1):.4f}", "close": f"{rng.gauss(0, 1):.4f}", "volume": f"{rng.uniform(1, 9):.4f}"} for day in range(1, periods + 1) for name in range(names)]
    rng.shuffle(rows)
    return rows


def table(closes, names=("a",)):
    """One row for each period and name, with these values of ``close``."""
    return [{"name": name, "decided": f"2020-01-{day + 1:02d}", "close": closes[name][day], "volume": "1"} for day in range(len(closes[names[0]])) for name in names]


def values(formula, rows, **changes):
    found = language.evaluate(formula, rows, {"instrument_column": "name", "decision_column": "decided", "score_inputs": ["close", "volume"], **changes})
    return [found[number] for number in range(1, len(rows) + 1)]


class PointInTime(unittest.TestCase):
    def test_a_score_does_not_change_when_all_later_rows_and_all_other_columns_change(self):
        rows, rng = made(), random.Random(8)
        for cut in ("2020-01-07", "2020-01-13"):
            changed = [{**{column: value if column in ("name", "decided", "known", *(("close", "volume") if row["decided"] <= cut else ())) else f"{rng.gauss(50, 900):.3f}"
                           for column, value in row.items()}, "extra": "1"} for row in rows]
            for formula in FORMULAS:
                before, after = (language.evaluate(formula, some, SETTINGS) for some in (rows, changed))
                same = [number for number, row in enumerate(rows, 1) if row["decided"] <= cut]
                self.assertEqual([before[number] for number in same], [after[number] for number in same], formula)
                self.assertTrue(any(before[number] is not None for number in same), formula)
                # The change is large enough to be seen where it may be seen.
                self.assertNotEqual(before, after, formula)

    def test_nor_when_the_later_rows_are_not_there_or_the_rows_come_in_another_order(self):
        rows = made()
        for formula in FORMULAS:
            whole = {(row["name"], row["decided"]): value for row, value in zip(rows, language.evaluate(formula, rows, SETTINGS).values())}
            early = [row for row in reversed(rows) if row["decided"] <= "2020-01-09"]
            self.assertEqual({(row["name"], row["decided"]): value for row, value in zip(early, language.evaluate(formula, early, SETTINGS).values())},
                             {place: value for place, value in whole.items() if place[1] <= "2020-01-09"}, formula)

    def test_no_window_can_point_to_later_periods(self):
        for formula in ("Ref($close,-1)", "Delta($close,-2)", "Ref($close,0)", "Mean($close,-3)", "Mean($close,$volume)", "Ref($close,1.5)", "Rank($close,-1)"):
            with self.subTest(formula), self.assertRaises(FormulaError):
                language.check(formula, ("close", "volume"))

    def test_a_formula_reads_score_inputs_only(self):
        for column in ("gain", "fee", "market", "closed", "decided", "name", "extra", "Close"):
            with self.subTest(column), self.assertRaisesRegex(FormulaError, "not a score input"):
                language.evaluate(f"$close+${column}", made(), SETTINGS)

    def test_a_column_with_another_part_cannot_be_declared_a_score_input(self):
        for column in ("gain", "fee", "market", "closed", "decided", "known", "name"):
            with self.subTest(column), self.assertRaisesRegex(ValueError, "cannot be a score input"):
                language.inputs({**SETTINGS, "score_inputs": ["close", column]})

    def test_a_value_known_only_after_the_decision_is_missing_for_good(self):
        rows = [{"name": "a", "decided": f"2020-01-0{day}", "known": known, "close": str(day), "volume": "1"}
                for day, known in ((1, "2020-01-01"), (2, "2020-01-03"), (3, "2020-01-03"), (4, "2020-01-04T09:00:00"), (5, "2020-01-05"))]
        self.assertEqual(values("$close", rows, available_column="known"), [1, None, 3, 4, 5])
        self.assertEqual(values("Mean($close,2)", rows, available_column="known"), [None, None, None, Decimal("3.5"), Decimal("4.5")])


class Values(unittest.TestCase):
    def test_against_the_statistics_module(self):
        rng = random.Random(1)
        series = [f"{rng.gauss(0, 2):.3f}" for _ in range(12)]
        rows, exact = table({"a": series}), [float(value) for value in series]
        for formula, function in (("Mean($close,5)", statistics.mean), ("Std($close,5)", statistics.stdev), ("Med($close,5)", statistics.median), ("Max($close,5)", max), ("Sum($close,5)", sum),
                                  ("Slope($close,5)", lambda window: statistics.linear_regression(range(5), window).slope), ("Corr($close,Ref($close,1),4)", None)):
            found = values(formula, rows)
            for end in range(12):
                window = exact[end - 4:end + 1]
                if end < 4:
                    self.assertIsNone(found[end], formula)
                elif function:
                    self.assertAlmostEqual(float(found[end]), function(window), 9, formula)
                else:
                    self.assertAlmostEqual(float(found[end]), statistics.correlation(window[1:], window[:-1]), 9)

    def test_rank_compares_the_instruments_of_one_period(self):
        rows = table({"a": ["1", "9"], "b": ["2", "9"], "c": ["2", ""], "d": ["7", "-1"]}, names=("a", "b", "c", "d"))
        self.assertEqual(values("Rank($close)", rows), [Decimal("0.25"), Decimal("0.625"), Decimal("0.625"), 1, Decimal(5) / 6, Decimal(5) / 6, None, Decimal(1) / 3])

    def test_missing_stays_missing_and_is_never_zero(self):
        rows = table({"a": ["1", "", "3", " ", "5", "6", "7"]})
        self.assertEqual(values("$close", rows), [1, None, 3, None, 5, 6, 7])
        self.assertEqual(values("$close*0", rows), [0, None, 0, None, 0, 0, 0])
        self.assertEqual(values("Sum($close,2)", rows), [None, None, None, None, None, 11, 13])
        self.assertEqual(values("Ref($close,1)", rows), [None, 1, None, 3, None, 5, 6])
        self.assertEqual(values("If($close>5,1,0)", rows), [0, None, 0, None, 0, 1, 1])

    def test_a_period_without_a_row_of_the_instrument_is_missing_and_not_skipped(self):
        rows = [row for row in table({"a": ["1", "2", "3", "4"], "b": ["5", "6", "7", "8"]}, names=("a", "b")) if (row["name"], row["close"]) != ("a", "2")]
        found = {(row["name"], row["close"]): value for row, value in zip(rows, values("Ref($close,1)", rows))}
        self.assertEqual([found["a", close] for close in ("1", "3", "4")], [None, None, 3])

    def test_what_has_no_finite_value_is_missing(self):
        rows = table({"a": ["0", "-1", "2", "2", "2"]})
        self.assertEqual(values("1/$close", rows), [None, -1, Decimal("0.5"), Decimal("0.5"), Decimal("0.5")])
        self.assertEqual(values("Log($close)", rows)[:2], [None, None])
        self.assertEqual(values("Power($close,0.5)", rows)[1], None)
        # The last three values are equal: they have a spread of 0 and no correlation with anything.
        self.assertEqual(values("$close/Std($close,3)", rows)[4], None)
        self.assertEqual(values("Corr($close,$volume,3)", rows), [None] * 5)
        self.assertEqual(values("$close*$close*0", table({"a": ["9e900000"]})), [None])

    def test_the_caller_cannot_change_the_result_through_its_own_decimal_context(self):
        from decimal import localcontext
        rows = made()
        expected = language.evaluate("Std($close,4)/3", rows, SETTINGS)
        with localcontext() as context:
            context.prec = 5
            self.assertEqual(language.evaluate("Std($close,4)/3", rows, SETTINGS), expected)

    def test_lookback_is_the_number_of_first_periods_without_a_value(self):
        rows = made(names=2)
        for formula in FORMULAS:
            back = language.lookback(formula, ("close", "volume"))
            found = language.evaluate(formula, rows, SETTINGS)
            self.assertEqual({row["decided"] for number, row in enumerate(rows, 1) if found[number] is None}, {f"2020-01-{day:02d}" for day in range(1, back + 1)}, formula)


class Refusals(unittest.TestCase):
    def test_no_text_is_run_as_code(self):
        for text in ("__import__('os').system('x')", "$close.__class__", "Ref($close,1);1", "lambda: 1", "$close if 1 else 2", "eval($close)", "$close\n+1", "$cl\u043ese", "", " ", "1+1", "Mean($close,5", "$", "$close**2", None, 5, ["$close"], "$close" + "+1" * 2000, "(" * 300 + "$close" + ")" * 300):
            with self.subTest(str(text)[:40]), self.assertRaises(FormulaError):
                language.check(text, ("close", "volume"))

    def test_checking_twice_changes_nothing(self):
        for formula in FORMULAS:
            once = language.check(formula, ("close", "volume"))
            self.assertEqual(language.check(once, ("close", "volume")), once)

    def test_settings_that_name_no_usable_columns(self):
        for wrong in (None, [], "close", ["close", "close"], [1], ["two words"], ["$close"], ["a)+Ref($b,-1"], {"close": 1}):
            with self.subTest(str(wrong)), self.assertRaises(ValueError):
                language.inputs({**SETTINGS, "score_inputs": wrong})
        for settings in (None, [], {}):
            with self.assertRaises(ValueError):
                language.inputs(settings)

    def test_damaged_rows_stop_the_calculation_and_are_not_quoted(self):
        good = made(3, 2)
        for change in ({"close": "SECRET"}, {"close": "NaN"}, {"close": "Infinity"}, {"decided": "SECRET"}, {"decided": ""}, {"name": " "}, {"known": "SECRET"}, {"name": good[1]["name"], "decided": good[1]["decided"]},
                       {"decided": "2020-01-01T09:00:00"}):
            with self.subTest(str(change)):
                with self.assertRaises(ValueError) as refused:
                    language.evaluate("$close", [{**good[0], **change}, *good[1:]], SETTINGS)
                self.assertNotIn("SECRET", str(refused.exception))
        with self.assertRaisesRegex(ValueError, "not in every row"):
            language.evaluate("$close", [{key: value for key, value in good[0].items() if key != "close"}, *good[1:]], SETTINGS)
        self.assertEqual(language.evaluate("$close", [], SETTINGS), {})

    def test_too_much_work_is_refused_before_anything_is_read(self):
        # Rows that share neither instrument nor period: 3000 of them span a panel of 9 million places.
        sparse = [{"name": f"N{day}", "decided": str(date(2000, 1, 1) + timedelta(days=day)), "known": "2000-01-01", "close": "1", "volume": "1"} for day in range(3000)]
        with mock.patch.object(language._Panel, "column", side_effect=AssertionError("read")):
            for formula, rows in (("$close+$volume", sparse), ("Mean($close,120)+Mean($volume,120)", sparse[:300])):
                with self.assertRaisesRegex(FormulaError, "too much"):
                    language.evaluate(formula, rows, SETTINGS)

    def test_slow_operators_count_as_much_as_they_take(self):
        for formula, plain in (("Power($close,0.3)", "Abs($close)"), ("Log($close)", "Abs($close)")):
            slow, fast = (language.work(language._tree(language.check(one, ("close",))), 100) for one in (formula, plain))
            self.assertGreaterEqual(slow, 10 * fast, formula)

    def test_ten_formulas_on_300_periods_and_20_instruments_take_seconds(self):
        rng = random.Random(2)
        rows = [{"name": f"N{name}", "decided": f"{2000 + week // 50}-{week % 50 // 5 + 1:02d}-{week % 5 * 5 + 1:02d}", "close": f"{rng.gauss(0, 1):.4f}", "volume": f"{rng.random():.4f}"} for week in range(300) for name in range(20)]
        begun = time.perf_counter()
        for formula in ("Corr($close,$volume,60)", "Rank(Mean($close,20))", "Std($close,40)", "EMA($close,30)", "Slope($close,20)", "Quantile($close,20,0.2)", "Kurt($close,20)", "$close-Ref($close,12)", "Resi($close,20)", "Med($close,20)"):
            values(formula, rows)
        self.assertLess(time.perf_counter() - begun, 30)


if __name__ == "__main__":
    unittest.main()

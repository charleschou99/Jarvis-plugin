"""The statistics that both panel methods report: standard errors, intervals, drawdown and the number of bets."""
from decimal import Decimal, localcontext
from fractions import Fraction
import math
import random
import unittest

import panel_reference
from kit import panels


def books(*texts):
    """'A+ B-' is long A and short B, one half each."""
    return [{part[0]: Fraction(1 if part[1] == "+" else -1, len(text.split())) for part in text.split()} for text in texts]


def bets(*texts, limit=None):
    return Decimal(panels.concentration(books(*texts), limit)["effective_bets"])


class Statistics(unittest.TestCase):
    def test_the_t_distribution_matches_the_printed_table(self):
        for degrees, printed in ((1, "12.7062"), (2, "4.3027"), (3, "3.1824"), (5, "2.5706"), (10, "2.2281"), (29, "2.0452"), (30, "2.0423"), (120, "1.9799"), (1000, "1.9623")):
            self.assertEqual(panels.critical(degrees), Decimal(printed), degrees)

    def test_every_number_matches_its_definition(self):
        chance = random.Random(3)
        for size, windows, lag in ((2, 1, 1), (12, 1, 2), (60, 1, 3), (100, 1, 4), (300, 1, 5), (60, 4, 6), (5, 9, 4)):
            values = [Fraction(chance.randint(-900, 1000), 1000) for _ in range(size)]
            found, wanted = panels.describe(values, windows), panel_reference.statistics(values, 12, lag)
            self.assertEqual(found["newey_west_lag"], lag)
            for name, key in (("mean", "mean"), ("standard_deviation", "sd"), ("t_statistic", "t"), ("t_statistic_careful", "careful")):
                self.assertAlmostEqual(float(found[name]), wanted[key], places=10, msg=(size, name))
            low, high = found["interval_95"]
            self.assertAlmostEqual(float(high - low) / 2, float(panels.critical(found["degrees_of_freedom"])) * abs(wanted["mean"] / wanted["careful"]), places=10)

    def test_what_cannot_be_computed_is_not_a_number(self):
        for values in ([Fraction(1)], [Fraction(1, 3)] * 5):
            found = panels.describe(values)
            self.assertEqual([found[name] for name in ("t_statistic", "t_statistic_careful", "interval_95")], [None] * 3)
        self.assertIsNone(panels.describe([Fraction(1)])["standard_deviation"])
        self.assertEqual(panels.describe([Fraction(1, 3)] * 5)["standard_deviation"], 0)

    def test_the_caller_cannot_change_the_result(self):
        values = [Fraction(1, 3), Fraction(-2, 7), Fraction(5, 11)]
        wanted = [panels.text(value) for value in panels.describe(values)["interval_95"]]
        with localcontext() as context:
            context.prec = 4
            self.assertEqual([panels.text(value) for value in panels.describe(values)["interval_95"]], wanted)

    def test_the_careful_interval_holds_better_than_the_plain_one_when_periods_depend_on_each_other(self):
        """The share of samples with a true mean of 0 whose interval leaves 0 out. It should be 5%."""
        chance, runs, missed = random.Random(11), 600, {}
        for memory in (0.0, 0.3):
            careful = plain = 0
            for _ in range(runs):
                value, series = chance.gauss(0, 1) / math.sqrt(1 - memory ** 2), []
                for _ in range(60):
                    value = memory * value + chance.gauss(0, 1)
                    series.append(Fraction(round(value * 10 ** 6), 10 ** 6))
                found = panels.describe(series)
                careful += found["interval_95"][0] > 0 or found["interval_95"][1] < 0
                plain += abs(found["t_statistic"]) > panels.critical(59)
            missed[memory] = careful / runs, plain / runs
        self.assertLess(missed[0.0][0], 0.07)
        self.assertGreater(missed[0.0][0], 0.01)  # An interval that is much too wide would pass every other line here.
        self.assertGreater(missed[0.3][1], 0.12)
        self.assertLess(missed[0.3][0], 0.10)

    def test_overlapping_windows_are_mostly_allowed_for(self):
        """Every outcome covers 12 periods, so neighbours share most of it. The true mean is 0, so 5% would be right."""
        chance, runs, careful, plain = random.Random(12), 300, 0, 0
        for _ in range(runs):
            news = [chance.gauss(0, 1) for _ in range(131)]
            found = panels.describe([Fraction(round(sum(news[at:at + 12]) * 10 ** 6), 10 ** 6) for at in range(120)], open_windows=12)
            careful += found["interval_95"][0] > 0 or found["interval_95"][1] < 0
            plain += abs(found["t_statistic"]) > panels.critical(119)
        self.assertGreater(plain / runs, 0.4)
        self.assertLess(careful / runs, 0.16)

    def test_the_lag_does_not_depend_on_rounding(self):
        """At 51200 periods the rule gives exactly 16. In floating point it comes out as 15."""
        self.assertEqual([panels._lag(count) for count in (1, 4, 5, 27, 28, 99, 100, 51199, 51200)], [1, 1, 2, 2, 3, 3, 4, 15, 16])

    def test_a_number_that_would_stop_the_computer_is_refused(self):
        for value in ("1e999999", "-1e999999", "1e-999999", "1e41"):
            with self.assertRaisesRegex(ValueError, "far too large or too small"):
                panels.number(value)
        for value in ("0", "0e-999999", "-0.00000001", "2500000000000"):
            self.assertEqual(panels.number(value), Decimal(value))

    def test_the_drawdown_starts_at_zero_and_does_not_compound(self):
        for values, fall in (((1, 2), 0), ((-3, 1), 3), ((5, -2, -2, 3, -4), 5), ((), 0)):
            self.assertEqual(panels.drawdown([Fraction(value) for value in values]), fall)


class Bets(unittest.TestCase):
    def test_the_number_of_decisions(self):
        self.assertEqual(bets(*["A+ B-"] * 60), 1)
        self.assertEqual(bets(*["A+ B-", "C+ D-"] * 30), 60)
        self.assertEqual(bets(*["A+ B-", "A- B+"] * 5), 10, "a reversal is a new decision")
        self.assertEqual(bets("A+ B-", "A+ C-", "A+ C-"), Decimal("1.5"))
        self.assertEqual(bets("A+ B-", "", "A+ B-"), 2, "a flat period holds nothing, and the next book is a new decision")
        self.assertEqual(bets("", ""), 0)

    def test_overlapping_windows_limit_it(self):
        self.assertEqual(bets(*["A+ B-", "C+ D-"] * 30, limit=5), 5)
        self.assertEqual(bets(*["A+ B-"] * 60, limit=5), 1)

    def test_what_the_book_holds(self):
        found = panels.concentration(books("A+ B-", "A+ B-", "A- B+", "A+ C-"))
        self.assertEqual(found["distinct_books"], 3)
        self.assertEqual(found["periods_with_same_book_share"], "0.5")
        self.assertEqual(found["largest_share_of_gross_exposure"], "0.5")

    def test_a_resized_position_is_new_only_in_the_part_that_was_added(self):
        found = panels.concentration([{"A": Fraction(1)}, {"A": Fraction(1, 2), "B": Fraction(1, 2)}, {"A": Fraction(1)}])
        self.assertEqual(found["effective_bets"], "2")


class Times(unittest.TestCase):
    def test_a_date_is_later_only_on_another_day(self):
        for first, second, later in (("2025-01-02", "2025-01-01", True), ("2025-01-02", "2025-01-02", False), ("2025-01-02T23:00:00+00:00", "2025-01-02", False),
                                     ("2025-01-03T00:30:00+00:00", "2025-01-02", True), ("2025-01-02T10:00:00+00:00", "2025-01-02T09:00:00+00:00", True),
                                     ("2025-01-02T10:00:00+02:00", "2025-01-02T09:00:00+00:00", False)):
            self.assertIs(panels.later(panels.moment(first), panels.moment(second)), later, (first, second))
        # Python 3.13 reads 24:00 as the next day and 3.11 refuses it, so the same file would give two results.
        for bad in ("2025-02-30", "", "tomorrow", None, "2025-01-02T24:00:00", "2025-W01-1", "20250102T100000"):
            with self.assertRaisesRegex(ValueError, "not a valid date or time"):
                panels.moment(bad)

    def test_open_windows(self):
        def spans(*pairs):
            return [{"entry": f"2025-01-{a:02d}", "exit": f"2025-01-{b:02d}"} for a, b in pairs]
        self.assertEqual(panels.windows(spans((1, 2), (2, 3), (3, 4))), (1, 3))
        self.assertEqual(panels.windows(spans((1, 4), (2, 5), (3, 6), (4, 7))), (3, 2))
        self.assertEqual(panels.windows(spans((1, 2))), (1, 1))


if __name__ == "__main__":
    unittest.main()

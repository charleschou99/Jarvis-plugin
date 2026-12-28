"""The prediction method against an independent calculation, by hand and on damaged input."""
from decimal import Decimal
import random
import unittest

import panel_reference
from kit import panels
from panel_support import NAMES, panel, run, settings, specification


def rows_of(*periods):
    """Periods of {name: (score, outcome)}, one month each from 2021."""
    return [{"instrument": name, "decision_date": f"2021-{number:02d}-01", "available_at": f"2021-{number:02d}-01", "outcome_start": f"2021-{number:02d}-01",
             "outcome_end": f"2021-{number + 1:02d}-01", "score": str(score), "outcome": str(outcome)}
            for number, cards in enumerate(periods, 1) for name, (score, outcome) in cards.items()]


class Independent(unittest.TestCase):
    def agree(self, method, rows):
        result = run(method, rows)
        days, amounts, _, _ = panel_reference.calculate(specification(method), rows)
        self.assertEqual(list(result["by_event"]), days)
        for day, amount in zip(days, amounts):
            self.assertLess(abs(Decimal(result["by_event"][day]) - Decimal(panels.text(amount))), Decimal("1e-25"))
        if len(days) > 1:
            wanted = panel_reference.statistics(amounts, 1, result["newey_west"]["lag"])
            for name, key in (("mean_excess_change", "mean"), ("standard_deviation", "sd"), ("t_statistic", "t"), ("t_statistic_careful", "careful")):
                self.assertAlmostEqual(float(result[name]), wanted[key], places=9, msg=name)
        return result

    def test_made_up_panels(self):
        ties = [{**row, "score": str(round(float(row["score"]))), "outcome": f"{float(row['outcome']):.2f}"} for row in panel(periods=30, kind="prediction", names=(*NAMES, "GOLF", "HOTEL"), seed=3)]
        for number, rows in enumerate((panel(periods=40, kind="prediction"), ties, panel(periods=1, kind="prediction"))):
            with self.subTest(number):
                self.agree(settings("prediction"), rows)

    def test_missing_scores(self):
        chance = random.Random(4)
        rows = [{**row, "score": ""} if chance.random() < 0.2 else row for row in panel(periods=30, kind="prediction", names=(*NAMES, "GOLF", "HOTEL", "INDIA"))]
        result = self.agree(settings("prediction", allow_missing=True), rows)
        self.assertGreater(result["missing_instrument_periods"], 10)
        with self.assertRaisesRegex(ValueError, "has no score"):
            run(settings("prediction"), rows)

    def test_a_real_effect_is_found_and_noise_is_not(self):
        self.assertGreater(float(run(settings("prediction"), panel(periods=60, kind="prediction", edge=0.03))["t_statistic_careful"]), 8)
        self.assertLess(abs(float(run(settings("prediction"), panel(periods=60, kind="prediction"))["t_statistic_careful"])), 2.5)


class ByHand(unittest.TestCase):
    def test_small_periods(self):
        result = run(settings("prediction"), rows_of({"A": (1, 1), "B": (2, 2), "C": (3, 3)}, {"A": (1, 9), "B": (2, 5), "C": (3, 1)}, {"A": (1, 1), "B": (2, 3), "C": (3, 2)},
                                                     {"A": (1, 1), "B": (1, 2), "C": (2, 3)}))
        # The last one: ranks 1.5, 1.5, 3 against 1, 2, 3, so 1.5 / sqrt(1.5 * 2).
        self.assertEqual(list(result["by_event"].values()), ["1", "-1", "0.5", "0.8660254037844386467637231708"])
        self.assertEqual(sum(Decimal(one["contribution"]) for one in result["by_instrument"].values()).quantize(Decimal("1e-20")), sum(map(Decimal, result["by_event"].values())).quantize(Decimal("1e-20")))

    def test_an_order_that_never_changes_is_one_prediction(self):
        rows = [{**row, "score": str(NAMES.index(row["instrument"]))} for row in panel(periods=40, kind="prediction")]
        self.assertEqual(run(settings("prediction"), rows)["concentration"]["effective_bets"], "1")

    def test_overlapping_windows(self):
        rows = panel(periods=40, kind="prediction")
        alone = run(settings("prediction"), rows)
        self.assertEqual((alone["non_overlapping_periods"], alone["open_windows"]), (40, 1))
        ends = sorted({row["outcome_end"] for row in rows})
        longer = [{**row, "outcome_end": str(panels.moment(row["outcome_end"])[0].replace(year=int(row["outcome_end"][:4]) + 1, day=min(28, int(row["outcome_end"][8:]))))}
                  for row in rows if row["outcome_end"] in ends[:20]]
        result = run(settings("prediction"), longer)
        self.assertGreaterEqual(result["open_windows"], 12)
        self.assertLessEqual(result["non_overlapping_periods"], 2)
        self.assertLessEqual(Decimal(result["concentration"]["effective_bets"]), result["non_overlapping_periods"])
        self.assertEqual(result["newey_west"]["lag"], min(19, 2 * (result["open_windows"] - 1)))
        self.assertTrue(any("only those are independent" in text for text in result["limitations"]))


class Refused(unittest.TestCase):
    def test_periods_without_a_correlation(self):
        for cards in ({"A": (1, 1), "B": (2, 2)}, {"A": (1, 1), "B": (1, 2), "C": (1, 3)}, {"A": (1, 1), "B": (2, 1), "C": (3, 1)}):
            with self.assertRaisesRegex(ValueError, "has no rank correlation"):
                run(settings("prediction"), rows_of(cards))

    def test_damaged_rows(self):
        for why, cells in (("missing or invalid", {"outcome": ""}), ("must be finite", {"outcome": "inf"}), ("far too large", {"outcome": "1e999999"}), ("has no score", {"score": " "}), ("entry after its end", {"outcome_start": "2021-03-01"})):
            rows = rows_of({"A": (1, 1), "B": (2, 2), "C": (3, 3)})
            for row in rows if "outcome_start" in cells else rows[:1]:
                row.update(cells)
            with self.subTest(why), self.assertRaisesRegex(ValueError, why):
                run(settings("prediction"), rows)

    def test_an_outcome_that_starts_before_the_decision_is_reported(self):
        rows = [{**row, "decision_date": row["outcome_end"]} for row in panel(kind="prediction")]
        self.assertRegex(run(settings("prediction"), rows)["limitations"][0], "^FUTURE DATA")


if __name__ == "__main__":
    unittest.main()

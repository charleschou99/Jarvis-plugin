"""Decisions about very small means use the original signed payments, before display rounding."""
from datetime import date, timedelta
from fractions import Fraction
import json
from unittest import TestCase
from unittest.mock import patch

from kit import answer, checks, objections, readiness
from kit.store import digest, encode
from test_period_execution import CONTEXT, FIELD, PLAN, example, fixture


def basket(returns, *, periods=12, declared=True, late=False):
    rows = []
    for i in range(periods):
        start = date(2018, 1, 2) + timedelta(days=4 * i)
        for name, (side, amount) in returns.items():
            row = example()[0]
            cell = json.loads(row.pop(FIELD))
            end = start + timedelta(days=3)
            row.update(instrument=name, entry_date=str(start), exit_date=str(end),
                       decision_date=str(start), available_at=str(end if late and i == 1 else start - timedelta(days=1)),
                       score=str(side), period_return=amount(i) if callable(amount) else amount)
            if declared:
                cell.update(entry=str(start), exit=str(end), instrument=name)
                for component in cell["components"]:
                    component["source"] = digest([i, name, component["name"]]) + "#item"
                row[FIELD] = encode(cell)
            rows.append(row)
    return fixture(rows[::-1], declared=declared, typed=declared)


class Decisions(TestCase):
    def test_holding_over_a_gap_preserves_the_strict_direction(self):
        for gross, sign in (("0.0003", 0), ("0.0002999999999999999999", -1), ("0.0003000000000000000001", 1)):
            rows = basket({"A": (1, gross)}, periods=2, declared=False)[1]
            for row in rows:
                row.update(trade_cost="0.0001", hold_cost="0.0002")
            case = fixture(rows, declared=False, typed=False, trade="trade_cost")
            order, values, facts = checks.if_held(*case)
            self.assertEqual(facts["mean_if_held"], float(100 * (Fraction(gross) - Fraction("0.0003"))))
            flags = list(readiness._about_direction({"input": {"rows": rows}, "output": values}, order, "confirm"))
            self.assertEqual(bool(flags), sign < 0)

    def test_strict_concentration_thresholds_are_exclusive(self):
        # Raising the one outlier increases its standard error faster than its mean.
        for first, hit in (("0.00465", False), ("0.00464999999999999999", True), ("0.00465000000000000001", False)):
            case = basket({"A": (1, lambda i: "0.00105" if i else first), "B": (1, "0.0003"), "C": (1, "0.0003")})
            self.assertEqual(any("instrument" in f["evidence"] for f in checks._one_bet(*case, CONTEXT)), hit)
        for peak, rest in (("0.00533736", [3, -3] * 5 + [0]), ("0.0036", [3, -3, 6, -6] + [0] * 7)):
            for offset in (0, 1, -1):
                values = [Fraction(peak) + Fraction(offset, 10**30), *(Fraction(x, 10000) for x in rest)]
                self.assertEqual(bool(checks._extreme(values)), offset > 0)

    def test_a_recurring_allocation_cancels_before_the_report_is_rounded(self):
        for declared in (True, False):
            case = basket({"A": (1, lambda i: ("0.0013", "0.0013", "-0.0017")[i]),
                           "B": (1, "0.0003"), "C": (1, "0.0003")}, periods=3, declared=declared)
            result = case[2]
            self.assertEqual(result["mean_excess_change"], "0")
            self.assertEqual(result["by_year"][0]["mean"], "0")
            self.assertEqual(result["by_year"][0]["total"], "0")
            self.assertEqual(Fraction(answer.read(*case, 1)["mean"]), 0)

    def test_subperiods_and_drop_best_agree_at_and_around_zero(self):
        for last, expected in (("-0.0027", "upheld"), ("-0.00270000000000000001", "upheld"),
                               ("-0.00269999999999999999", "rejected")):
            paid = ["0.0013", "0.0023", last, *(["0.0003"] * 6), "0.0103"]
            case = basket({"A": (1, paid.__getitem__)}, periods=len(paid))
            for kind, count in (("subperiods", 2), ("drop_best_periods", 1)):
                result = objections.run_check(*case, {"kind": kind, "count": count})
                self.assertEqual(result["outcome"], expected, result)
                json.dumps(result, allow_nan=False)

    def test_a_very_narrow_range_keeps_distinct_endpoints(self):
        case = basket({"A": (1, lambda i: "0.0103000000000000000000000000000000001" if i == 1 else "0.0103")}, periods=3)
        result = answer.read(*case, 1)
        lower, upper = map(Fraction, result["interval_95"])
        self.assertLess(lower, Fraction(result["mean"]))
        self.assertLess(Fraction(result["mean"]), upper)

    def test_drop_winner_at_zero_and_on_both_sides_of_zero(self):
        for declared in (True, False):
            for gross, direction in (("0.0003", 0), ("0.0003000000000000001", 1), ("0.0002999999999999999", -1)):
                with self.subTest(declared=declared, gross=gross):
                    case = basket({"A": (1, "0.0033"), "B": (-1, "-"+gross), "C": (1, gross)}, declared=declared)
                    result = objections.run_check(*case, {"kind": "drop_instrument"})
                    self.assertEqual(result["outcome"], "upheld" if direction <= 0 else "rejected", result)
                    self.assertEqual(result["evidence"]["instrument"], "A")
                    warning, = [f["evidence"] for f in checks._one_bet(*case, CONTEXT) if "instrument" in f["evidence"]]
                    expected = (Fraction(gross) - Fraction("0.0003")) * 200 / 3
                    for evidence in (result["evidence"], warning):
                        self.assertEqual(float(evidence["mean_without"]), float(expected))

    def test_cost_stress_uses_original_payments_beyond_the_display_precision(self):
        for gross, sign in (("0.00060000000000000000000000000000001", 1),
                            ("0.0006", 0), ("0.00059999999999999999999999999999999", -1)):
            with self.subTest(sign=sign):
                case = basket({"A": (1, gross)})
                result = objections.run_check(*case, {"kind": "multiply_costs", "factor": 2})
                self.assertEqual(result["outcome"], "upheld" if sign <= 0 else "rejected", result)
                expected = 100 * (Fraction(gross) - Fraction("0.0006"))
                self.assertEqual(float(result["evidence"]["mean_with_factor"]), float(expected))
                flags = {f["code"] for f in checks._costs(*case, CONTEXT)}
                self.assertEqual("edge_dies_at_double_cost" in flags, sign <= 0)

    def test_small_nonzero_range_remains_visible(self):
        order, rows, result = basket({"A": (1, lambda i: "0.0103000" + str(1 + i % 3))})
        lower, upper = map(Fraction, result["interval_95"])
        self.assertLess(lower, upper)
        direct = answer.read(order, rows, result, 1)
        screen = readiness._result({"output": result, "input": {"rows": rows}}, order)
        for view in (direct, screen):
            bounds = tuple(map(Fraction, view["interval_95"]))
            self.assertEqual(bounds, (lower, upper))
            self.assertLess(bounds[0], Fraction(view["mean"]))
            self.assertLess(Fraction(view["mean"]), bounds[1])
        self.assertFalse(direct["clear"])

    def test_time_failure_is_visible_in_a_standalone_estimate(self):
        for late in (False, True):
            answer_view = answer.read(*basket({"A": (1, "0.002")}, late=late), 1)
            self.assertFalse(answer_view["clear"])
            self.assertEqual("not known" in answer_view["statement"], late, answer_view)

    def test_a_partial_declaration_cannot_fall_back_to_ordinary_power(self):
        order, rows, _ = fixture(example())
        for settings, run in ((order, {}), ({}, {"input": {"rows": rows}})):
            with self.subTest(order=bool(settings)), patch.object(readiness, "_power") as power:
                self.assertEqual(list(readiness._enough(None, None, run, settings, PLAN, {}, {"observations": 100})), [])
                power.assert_not_called()

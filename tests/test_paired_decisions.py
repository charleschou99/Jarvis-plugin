"""In-memory paired-event controls at exact and near-zero decision boundaries."""
from datetime import date, timedelta
from decimal import Decimal as D
from fractions import Fraction
import json
import random
from unittest import TestCase
from unittest.mock import patch

from kit import answer, checks, objections, readiness, revisions, validation
from recipes import paired_event_change


def paired(net, *, cost="0.01", names=None, days=None, legacy=False):
    method = {"id": "paired-event-change", "before": "before", "after": "after", "benchmark": {"kind": "zero"}}
    if not legacy:
        method["module"] = "paired_event_change"
    brief = {} if cost is None else {"round_trip_cost": cost}
    order = {"analysis_method": method, "approved": brief, "unit": "percentage points", "risk": "synthetic",
             "question": "Synthetic event arithmetic", "data_decisions": []}
    rows = [{"event_id": f"e{i:03}", "instrument": names[i] if names else "A", "cohort": "group",
             "entry_date": str(date(2011, 1, 1) + timedelta(days=days[i] if days else i)),
             "before": "0", "after": str(D(str(value)) + D(cost or 0))} for i, value in enumerate(net)]
    return order, rows, paired_event_change.evaluate(order, rows)


class PairedDecisions(TestCase):
    def test_answer_revision_and_criteria_use_the_same_side_of_the_gross_threshold(self):
        for offset in ("1e-31", "-1e-31", "0", "0.005"):
            # Tiny shifts can vanish in the recipe's printed value. Alternating
            # changes supply variation without moving the average.
            order, rows, _ = paired([0] * 12)
            criteria = {"mean_excess_above": "0.02", "min_sample_size": 12}
            brief = order["approved"]
            brief.update(analysis_method=order["analysis_method"], validation_criteria=criteria)
            for index, row in enumerate(rows):
                row.update(before=str(-D(offset)), after="0.0201" if index % 2 else "0.0199")
            result = paired_event_change.evaluate(order, rows)
            inputs = {"rows": rows, "input_provenance": {"observations": {"version": "v2"}}}
            run = dict(input=inputs, output=result, id="revision", parent="design")
            expected = D(offset) > 0
            limit = Fraction("0.01")
            with self.subTest(offset=offset):
                self.assertIs(validation.study_meets(brief, run), expected)
                with (patch.object(revisions.outcomes, "readable", return_value=result),
                      patch.object(revisions.outcomes, "_project", return_value=({}, "receipt"))):
                    decision = revisions._decision({"design": {"output": order}}, run)
                self.assertIs(decision["met"], expected)
                self.assertEqual(Fraction(decision["above"]), limit)
                self.assertEqual(Fraction(decision["mean"]), limit + Fraction(offset))
                view = answer.read(order, rows, result, 1)
                self.assertIs(view["clear"], expected)
                self.assertEqual(Fraction(view["required_mean"]), limit)
                for shown in (view, readiness._result(run, order)):
                    self.assertEqual(Fraction(shown["mean"]), limit + Fraction(offset))
                criteria["min_sample_size"] = 13
                self.assertFalse(validation.study_meets(brief, run))

    def reviewed(self, case, kind, **args):
        result = objections.run_check(*case, {"kind": kind, **args})
        json.dumps(result, allow_nan=False)
        return result

    def test_signed_costs_winners_and_subperiods_use_one_exact_series(self):
        for fee in (None, "0", "0.01", "0.12345678901234567"):
            for legacy in (False, True):
                for shift in map(D, ("0", "1e-22", "-1e-22")):
                    for count, gains in ((10, ["0.1", "0.2", D("-0.3") + shift]), (13, ["0.17", "0.32", D("-0.49") + shift])):
                        net = [*gains, *([0] * (count - 4)), 1]
                        names = "BC" * (count // 2) + "B"
                        case = paired(net, cost=fee, names=names[:count-1] + "A", legacy=legacy)
                        order, rows, result = case
                        case = order, rows[::-1], dict(result, by_event=dict(reversed(result["by_event"].items())))
                        expected = "upheld" if shift <= 0 else "rejected"
                        for kind, args, divisor in (("drop_instrument", {}, count), ("drop_best_periods", {"count": 1}, count - 1),
                                                    ("subperiods", {"count": 2}, count // 2)):
                            with self.subTest(fee=fee, legacy=legacy, shift=shift, count=count, kind=kind):
                                found = self.reviewed(case, kind, **args)
                                self.assertEqual(found["outcome"], expected, found)
                                evidence = found["evidence"]
                                actual = evidence["means"][0] if kind == "subperiods" else evidence["mean_without"]
                                self.assertEqual(actual, float(Fraction(shift) / divisor))

    def test_an_instrument_with_several_events_and_exactly_offsetting_remainder(self):
        case = paired(["0.1", "0.2", "-0.3", 0, 0, 0, 0, 0, "0.1", "0.7"], cost=None, names="BCCBCBCBAA")
        found = self.reviewed(case, "drop_instrument")
        self.assertEqual((found["outcome"], found["evidence"]["instrument"], found["evidence"]["mean_without"]), ("upheld", "A", 0))
        self.assertEqual(self.reviewed((case[0], case[1][1:], case[2]), "drop_instrument")["outcome"], "not_testable")

    def test_cost_stress_recovers_the_unrounded_recurring_mean_and_honors_an_override(self):
        order, rows, result = paired([1, 0, 0], cost=None)
        cost = "0.1" + "6" * 27 + "5"
        order["approved"]["round_trip_cost"] = cost
        expected = Fraction(1, 3) - 2 * Fraction(cost)
        self.assertGreater(expected, 0)
        review = self.reviewed((order, rows, result), "multiply_costs", factor=2)
        self.assertEqual(review["outcome"], "rejected", review)
        self.assertEqual(float(review["evidence"]["mean_with_factor"]), float(expected))
        changed = dict(result, mean_excess_change="0.3")
        self.assertEqual(self.reviewed((order, rows, changed), "multiply_costs", factor=2)["outcome"], "upheld")

    def test_direction_and_float_only_public_diagnostics(self):
        for change in map(D, ("-1e-21", "0", "1e-21")):
            case = paired([change] * 5, cost="0.01")
            self.assertEqual(checks._paired_net_mean(case[0], case[2]), Fraction(change))
            self.assertEqual(checks.net_mean(case[0], case[2]), float(change))
            self.assertTrue(all(type(value) is float for _, value in checks._signed_values(*case)))
            json.dumps([checks._spread(*case), answer.read(*case, 1)], allow_nan=False)

    def test_cancel_before_and_after_an_intermediate_decimal_rounding(self):
        for tiny in map(D, ("-1e-28", "0", "1e-28")):
            for subtotal in (["8", "-8", tiny], ["8", tiny, "-8"]):
                for level in ("0.04", "0.08"):
                    order, rows, result = paired([*subtotal, level], cost=None)
                    for name, row in zip("ACBD", rows):
                        row["event_id"] = name
                    result = json.loads(json.dumps(paired_event_change.evaluate(order, rows), sort_keys=True))
                    order["approved"]["round_trip_cost"] = "0.01"
                    expected = Fraction(tiny) / 4
                    if level == "0.04":
                        self.assertEqual(checks._paired_net_mean(order, result, rows=rows), expected)
                        run = {"input": {"rows": rows}, "output": result}
                        reasons = list(readiness._about_direction(run, order, readiness.CONFIRM))
                        self.assertEqual(bool(reasons), expected < 0)
                        self.assertEqual(answer._measured(order, rows, result)[0], float(expected))
                        self.assertEqual(D(readiness._result(run, order)["mean"]), D(tiny) / 4)
                    else:
                        found = self.reviewed((order, rows, result), "multiply_costs", factor=2)
                        self.assertEqual(found["outcome"], "upheld" if tiny <= 0 else "rejected", found)
                        self.assertEqual(found["evidence"]["mean_with_factor"], float(expected))

    def test_rounding_of_before_and_benchmark_does_not_change_the_sign(self):
        for tiny in ("1e-32", "-1e-32", "0"):
            for column in ("before", "market"):
                for level in ("0.01", "0.02"):
                    order, rows, _ = paired([0] * 10, names="AB" * 5)
                    order["analysis_method"]["benchmark"] = {"kind": "matched_control", "column": "market"}
                    for row in rows:
                        row.update(after=level, market="0")
                        row[column] = tiny
                    result = paired_event_change.evaluate(order, rows)
                    case = order, rows, result
                    delta = -Fraction(tiny)
                    if level == "0.01":
                        self.assertEqual(checks._paired_net_mean(order, result, rows=rows), delta)
                        self.assertEqual(checks.net_mean(order, result, rows=rows), float(delta))
                        run = {"input": {"rows": rows}, "output": result}
                        self.assertEqual(bool(list(readiness._about_direction(run, order, readiness.CONFIRM))), delta < 0)
                        self.assertEqual(answer._measured(order, rows, result)[0], float(delta))
                        self.assertEqual(D(readiness._result(run, order)["mean"]), -D(tiny))
                        requests = [("drop_instrument", {}), ("drop_best_periods", {"count": 1}), ("subperiods", {"count": 2})]
                    else:
                        requests = [("multiply_costs", {"factor": 2})]
                    for kind, args in requests:
                        found = self.reviewed(case, kind, **args)
                        self.assertEqual(found["outcome"], "upheld" if delta <= 0 else "rejected", found)

    def test_instrument_standard_error_and_carry_thresholds(self):
        for shift in map(D, ("0", "1e-21", "-1e-21")):
            # Seven equal gains in fifteen events give exactly 3.5 standard errors.
            for values, names, hit in (([1] * 7 + [shift] + [0] * 7, "A" * 7 + "BC" * 4, shift < 0),
                                       ([1] * 24 + [1 + shift] + [1] * 5, "A" * 24 + "BC" * 3, shift <= 0)):
                found = list(checks._one_bet(*paired(values, names=names), {}))
                self.assertEqual(any(f["evidence"].get("instrument") == "A" for f in found), hit, found)
                json.dumps(found, allow_nan=False)

    def test_single_and_same_day_events_at_mad_sample_sd_and_one_fifth(self):
        for peak, rest, inclusive in ((D("17.7912"), [1, -1] * 5 + [0], False),
                                       (D(12), [1, -1, 2, -2] + [0] * 7, False),
                                       (D("1.76"), ["0.04"] * 11, True)):
            for copies in (1, 4):
                for shift in map(D, ("0", "1e-21", "-1e-21")):
                    per_event = (peak if copies == 1 else peak / (4 if inclusive else 2)) + shift
                    values = [per_event] * copies + rest
                    days = [0] * copies + list(range(1, 12))
                    found = list(checks._one_bet(*paired(values, days=days), {}))
                    key = "observation" if copies == 1 else "events_on_that_day"
                    with self.subTest(copies=copies, peak=peak, shift=shift):
                        self.assertEqual(any(key in row["evidence"] for row in found), shift >= 0 if inclusive else shift > 0, found)
                        json.dumps(found, allow_nan=False)

    def test_recompute_compares_to_the_exact_tolerance(self):
        order, rows, result = paired(["0.1"], cost=None)
        order["analysis_method"]["benchmark"] = {"kind": "matched_control", "column": "market"}
        rows[0].update(before="99999999999999", after="99999999999999.125", market="0.025")
        for delta in map(D, ("-1e-21", "0", "1e-21")):
            shifted = str(D("0.100000001") + delta)
            for change in ({"by_event": {"e000": shifted}}, {"mean_excess_change": shifted}):
                found = self.reviewed((order, rows, dict(result, **change)), "recompute")
                self.assertEqual(found["outcome"], "upheld" if delta > 0 else "rejected", found)

    def test_shuffle_only_counts_a_true_tie_or_better(self):
        order, rows, result = paired(["1.00000000000000001", *([1] * 199)], cost=None)
        for i, row in enumerate(rows):
            row["select"] = "1" if i == 0 else "0"
        order["approved"]["specification"] = {
            "identity": {"column": "event_id"}, "eligibility": {"kind": "not_applicable"}, "exclusions": {"kind": "not_applicable"},
            "signal": {"kind": "threshold", "rule": {"column": "select", "op": "above", "value": "0", "reason": "unused"}},
            "outcome": {"before": "before", "after": "after"}, "comparator": {"kind": "zero"}, "aggregation": {"by": "cohort"}}
        draw = random.Random(50)
        ties = sum(draw.sample(range(200), 1) == [199] for _ in range(199))
        result = paired_event_change.evaluate(order, rows[:1])
        for original in (rows, rows[::-1]):
            found = self.reviewed((order, original, result), "shuffle_scores", seed=50, count=199)
            self.assertEqual(found["evidence"]["random_as_good"], ties)
            self.assertEqual(found["outcome"], "rejected", found)

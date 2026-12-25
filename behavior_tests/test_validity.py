"""Known answers, fixed-seed simulations and refusals for kit/validity.py.

These functions are new, so there is no earlier failing version. The red evidence is a set of deliberately
wrong variants of kit/validity.py, each caught by a test named here.
"""
import csv
from datetime import date, timedelta
import json
import math
from pathlib import Path
import random
import unittest

from kit import validity as v

HELD = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "held-windows-synthetic-v1.csv"
RETURNS = {"kind": "periodic_strategy_return", "unit": "fraction_of_capital", "net_of_costs": True,
           "capital_base": "allocated capital"}

# Simulation tolerances, declared before the first run and not tuned afterwards.
SEED = 20261224
NULL_SEARCHES, NULL_STRATEGIES, NULL_DAYS = 150, 50, 250
NULL_DSR_PASS_AT_MOST = 0.05       # nominal size of a 0.95 rule; independent normals should give about 0.002
NULL_NAIVE_PASS_AT_LEAST = 0.80    # 1 - 0.95^50 = 0.92 of best-of-50 look convincing without deflation
NULL_PBO_MEAN_WITHIN = (0.35, 0.65)  # skill-less winners should land around the median
OVERFIT_PBO_AT_LEAST = 0.80
SIGNAL_SEARCHES = 20
SIGNAL_DSR_PASS_AT_LEAST = 0.90
SIGNAL_PBO_AT_MOST = 0.05          # in every search
LEAK_CORRELATION_AT_LEAST = 0.60   # the last overlapping 5-day label shares 4 of 5 days with the first test label
PURGED_CORRELATION_AT_MOST = 0.20  # absolute; standard error about 0.06 over 300 paths
AR_BEFORE_REJECTS_AT_LEAST = 0.12  # theory for coefficient 0.5: 1 - Phi(1.645 / sqrt(3)) = 0.17
AR_AFTER_REJECTS_AT_MOST = 0.10    # nominal 0.05
AR_INFLATION_WITHIN = (2.4, 3.6)   # theory (1 + 0.5) / (1 - 0.5) = 3


def day(offset):
    return (date(2031, 1, 1) + timedelta(days=offset)).isoformat()


def observation(name, start, end, **extra):
    return {"id": name, "decision": day(start), "start": day(start), "end": day(end), **extra}


def dated(**series):
    return {name: [[day(i), value] for i, value in enumerate(values)] for name, values in series.items()}


def overfitting(candidates, blocks=4, metric="mean", sensitivity=()):
    return v.backtest_overfitting(candidates, measure=RETURNS, blocks=blocks, sensitivity_blocks=sensitivity, metric=metric)


def deflated(returns, **changes):
    options = {"measure": RETURNS, "frequency": "daily", "trial_sharpe_variance": 0.01, "raw_trials": 10,
               "effective_trials": 4, "minimum_observations": 20, **changes}
    return v.deflated_sharpe(returns, **options)


class Base(unittest.TestCase):
    def plain(self, result):
        """Strict JSON: finite floats, string keys, no dates."""
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)
        return result

    def stopped(self, result, status, fragment):
        self.plain(result)
        self.assertEqual(result["status"], status)
        self.assertIn(fragment, result["reason"])
        for key in ("value", "sharpe_per_period", "probability_of_overfitting", "raw_trial_count"):
            self.assertNotIn(key, result)


class WalkForwardTest(Base):
    def walk(self, rows, embargo=1, **options):
        return self.plain(v.purged_walk_forward(rows, embargo_days=embargo, embargo_basis="one-day settlement delay", **options))

    def test_hand_computed_folds(self):
        # One decision a day on days 0..8, each label lasting two days: [k, k+2]. Three blocks of three.
        # Fold 1 fits on day 3 and tests 3, 4, 5. Row 2 [2,4] overlaps [3,5]. Row 1 ends on day 3: it only
        # touches, but is not known before day 3. Row 0 ends on day 2, one day before: inside the embargo of 1.
        # That empties fold 1, so the first block is widened with explicit windows starting on day 5.
        rows = [observation(f"r{k}", k, k + 2) for k in range(9)]
        with self.assertRaisesRegex(ValueError, "Fold 1 has no training"):
            self.walk(rows, folds=2)
        result = self.walk(rows, test_windows=[(day(5), day(6)), (day(7), day(8))])
        first, second = result["folds"]
        self.assertEqual(first["training"], ["r0", "r1"])
        self.assertEqual([(r["id"], r["all_reasons"]) for r in first["removed"]],
                         [("r2", ["embargo"]), ("r3", ["not_yet_known"]), ("r4", ["label_overlaps_test", "not_yet_known"])])
        self.assertEqual(first["test"], ["r5", "r6"])
        self.assertEqual(first["later_rows_not_used"], 2)
        self.assertEqual(first["test_labels_reaching_next_window"], ["r6"])
        # Rows tested in fold 1 are purged again before fold 2 reuses them.
        self.assertEqual(second["training"], ["r0", "r1", "r2", "r3"])
        self.assertEqual([(r["id"], r["reason"]) for r in second["removed"]],
                         [("r4", "embargo"), ("r5", "not_yet_known"), ("r6", "label_overlaps_test")])
        self.assertEqual(result["stitched_test"], ["r5", "r6", "r7", "r8"])
        self.assertEqual(result["never_tested"], 5)

    def test_embargo_boundary(self):
        rows = [observation("a", 0, 1), observation("b", 1, 7), observation("c", 2, 8), observation("t", 10, 12)]
        kept = lambda n: self.walk(rows, embargo=n, test_windows=[(day(10), day(10))])["folds"][0]["training"]
        self.assertEqual(kept(0), ["a", "b", "c"])
        self.assertEqual(kept(1), ["a", "b", "c"])  # c is known two days before the fit
        self.assertEqual(kept(2), ["a", "b"])       # exactly the embargo is still too close
        self.assertEqual(kept(3), ["a"])

    def test_late_publication_is_not_yet_known(self):
        rows = [observation("a", 0, 1), observation("late", 1, 2, available=day(6)), observation("t", 5, 7)]
        fold = self.walk(rows, embargo=0, test_windows=[(day(5), day(5))])["folds"][0]
        self.assertEqual([(r["id"], r["all_reasons"]) for r in fold["removed"]], [("late", ["not_yet_known"])])

    def test_fold_count_keeps_simultaneous_decisions_together(self):
        rows = [observation(f"{name}{k}", k, k) for k in range(7) for name in "xy"]
        result = self.walk(rows, embargo=0, folds=2)
        self.assertEqual([fold["test"] for fold in result["folds"]],
                         [["x3", "y3", "x4", "y4"], ["x5", "y5", "x6", "y6"]])
        self.assertEqual(result["folds"][0]["training"], ["x0", "y0", "x1", "y1", "x2", "y2"])

    def test_refusals(self):
        good = [observation("a", 0, 1), observation("b", 3, 4), observation("c", 6, 7)]
        window = {"test_windows": [(day(6), day(6))]}
        cases = [("Sort", good[::-1], window), ("duplicate", good + [good[2]], window),
                 ("ends before", [observation("z", 2, 1)] + good, window),
                 ("no test", good, {"test_windows": [(day(4), day(5))]}),
                 ("no training", good, {"test_windows": [(day(0), day(1))]}),
                 ("must not overlap", good, {"test_windows": [(day(3), day(6)), (day(6), day(7))]}),
                 ("too few", good, {"folds": 3}), ("either", good, {}),
                 ("starts before its decision", good + [{**observation("d", 6, 8), "decision": day(7)}], window),
                 ("mixing", good + [{**observation("d", 8, 9), "end": day(9) + "T16:00:00"}], window)]
        for fragment, rows, options in cases:
            with self.subTest(fragment), self.assertRaisesRegex(ValueError, fragment):
                self.walk(rows, **options)
        with self.assertRaisesRegex(ValueError, "basis"):
            v.purged_walk_forward(good, embargo_days=1, embargo_basis=" ", **window)

    def test_purging_changes_the_answer_on_overlapping_labels(self):
        # Pure noise. The forecast is simply the last training label. Without purging it shares four of the
        # five days with the first test label and looks skilful.
        rng = random.Random(SEED)
        rows = [observation(f"r{k}", k, k + 5) for k in range(40)]
        fold = self.walk(rows, embargo=0, test_windows=[(day(30), day(39))])["folds"][0]
        leaky = max(int(name[1:]) for name in fold["training"] + [r["id"] for r in fold["removed"]])
        clean = max(int(name[1:]) for name in fold["training"])
        self.assertEqual((leaky, clean), (29, 24))
        pairs = {leaky: [], clean: []}
        for _ in range(300):
            noise = [rng.gauss(0, 1) for _ in range(50)]
            for used, found in pairs.items():
                found.append((sum(noise[used + 1:used + 6]), sum(noise[31:36])))
        leak, honest = (correlation(pairs[used]) for used in (leaky, clean))
        print(f"\n[simulation] overlap: correlation unpurged {leak:.3f}, purged {honest:.3f}")
        self.assertGreaterEqual(leak, LEAK_CORRELATION_AT_LEAST)
        self.assertLessEqual(abs(honest), PURGED_CORRELATION_AT_MOST)


def correlation(pairs):
    xs, ys = zip(*pairs)
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    return (sum((x - mx) * (y - my) for x, y in pairs)
            / math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)))


class IntervalTest(Base):
    def setUp(self):
        with HELD.open(newline="") as handle:
            self.held = [{"id": row["entry_date"], "start": row["entry_date"], "end": row["exit_date"],
                         "instrument": "Index", "signal": row["odd_day"]} for row in csv.DictReader(handle)]

    def test_held_rows_crossing_the_cutoff(self):
        self.assertEqual(len(self.held), 89)
        crossing = self.plain(v.rows_crossing(self.held, "2031-02-03"))
        # Independent of the implementation: ISO dates compare correctly as text.
        self.assertEqual(crossing["ids"], [r["id"] for r in self.held if r["start"] <= "2031-02-03" < r["end"]])
        self.assertEqual(crossing["count"], 5)
        self.assertEqual(v.rows_crossing(self.held, "2031-03-31")["count"], 0)

    def test_crossing_boundaries(self):
        rows = [observation("starts", 5, 9), observation("ends", 1, 5), observation("before", 1, 4), observation("after", 6, 9)]
        self.assertEqual(v.rows_crossing(rows, day(5))["ids"], ["starts"])

    def test_held_triggered_trades_share_exposure_with_the_fixed_grid(self):
        triggered = [row for row in self.held if row["signal"] == "odd"]
        result = self.plain(v.shared_exposure(triggered, self.held[::5]))
        self.assertTrue(result["shares_exposure"])
        self.assertIn("may not be counted as independent", result["independence"])
        # 89 sessions held for five sessions each: 0, 5, ..., 85 fit end to end.
        self.assertEqual(v.non_overlapping_count(self.held)["non_overlapping"], 18)

    def test_shared_exposure_lists_the_overlap(self):
        a = [observation("a1", 0, 5, instrument="X"), observation("a2", 5, 8, instrument="X")]
        b = [observation("b1", 3, 5, instrument="X"), observation("b2", 0, 9, instrument="Y")]
        result = v.shared_exposure(a, b)
        self.assertEqual(result["overlaps"], [{"first": "a1", "second": "b1", "instrument": "X", "from": day(3), "to": day(5)}])
        self.assertEqual((result["first_trades_sharing"], result["second_trades_sharing"]), (1, 1))
        apart = v.shared_exposure(a[1:], b)
        self.assertFalse(apart["shares_exposure"])
        self.assertIn("does not establish independence", apart["independence"])

    def test_non_overlapping_count(self):
        # [0,9] blocks everything if taken first; earliest end first finds [0,2], [2,4], [5,6].
        rows = [observation("long", 0, 9), observation("p", 0, 2), observation("q", 2, 4), observation("r", 3, 6), observation("s", 5, 6)]
        self.assertEqual(self.plain(v.non_overlapping_count(rows))["ids"], ["p", "q", "s"])


class SharpeTest(Base):
    def test_normal_special_case_closed_form(self):
        # Normal returns: skewness 0, kurtosis 3, so the variance term is 1 + SR^2 / 2 = 1.005 at SR = 0.1.
        # Choosing T - 1 = z^2 * 1.005 / 0.01 makes the score exactly z, and Phi(z) is in any table.
        for z, probability in ((1.0, 0.8413447460685429), (1.96, 0.9750021048517795), (0.0, 0.5)):
            length = 1 + (z or 1) ** 2 * 100.5
            result = v.probabilistic_sharpe_ratio(0.1, 0.0 if z else 0.1, length, 0, 3)
            self.assertAlmostEqual(result["z_score"], z, places=12)
            self.assertAlmostEqual(result["probability"], probability, places=12)

    def test_published_example(self):
        # Bailey and Lopez de Prado (2014), numerical example: annualised Sharpe 2.5 on 1,250 daily returns
        # (250 a year), skewness -3, kurtosis 10, annualised trial variance 1/2, 100 trials.
        # They print SR0 = 0.1132 and DSR = 0.9004, and DSR = 0.9505 for 46 independent trials.
        sharpe = 2.5 / math.sqrt(250)
        for trials, printed in ((100, 0.9004), (46, 0.9505)):
            best = v.expected_maximum_sharpe(0.5 / 250, trials)
            result = v.probabilistic_sharpe_ratio(sharpe, best, 1250, -3, 10)
            self.assertAlmostEqual(result["probability"], printed, places=4)
        self.assertAlmostEqual(v.expected_maximum_sharpe(0.5 / 250, 100), 0.1132, places=4)

    def test_worked_deflated_example(self):
        # Returns 4%, 0, 0, 0 repeated ten times, so T = 40. In percent: mean 1; deviations 3, -1, -1, -1.
        #   m2 = 12/4 = 3,  m3 = (27 - 3)/4 = 6,  m4 = (81 + 3)/4 = 21
        #   skewness = 6 / 3^1.5 = 2/sqrt(3) = 1.154701,  kurtosis = 21/9 = 7/3
        #   sample deviation = sqrt(3 * 40/39), Sharpe = sqrt(39/120) = 0.570088
        #   variance term = 1 - (2/3) sqrt(39/40) + (7/3 - 1)/4 * 39/120 = 0.450053
        # Ten trials, V = 0.01: z(0.9) = 1.281552, z(1 - 1/(10e)) = 1.789242
        #   SR0 = 0.1 * (0.422784 * 1.281552 + 0.577216 * 1.789242) = 0.157460
        #   score = (0.570088 - 0.157460) * sqrt(39) / sqrt(0.450053) = 3.841131, probability 0.999939
        # Four effective trials: SR0 = 0.105212, score 4.327501. (Digits from bisection on erfc.)
        result = self.plain(deflated([0.04, 0, 0, 0] * 10, periods_per_year=252))
        self.assertAlmostEqual(result["skewness"], 2 / math.sqrt(3), places=12)
        self.assertAlmostEqual(result["kurtosis"], 7 / 3, places=12)
        self.assertAlmostEqual(result["sharpe_per_period"], math.sqrt(39 / 120), places=12)
        raw, effective = result["raw_trial_count"], result["effective_trial_count"]
        self.assertEqual((raw["trials"], effective["trials"]), (10, 4))
        self.assertAlmostEqual(raw["expected_maximum_sharpe"], 0.15745983013457, places=12)
        self.assertAlmostEqual(raw["before_serial_adjustment"]["sharpe_variance_term"], 0.45005274472895, places=12)
        self.assertAlmostEqual(raw["before_serial_adjustment"]["z_score"], 3.84113142864145, places=10)
        self.assertAlmostEqual(effective["expected_maximum_sharpe"], 0.10521228241893, places=12)
        self.assertAlmostEqual(effective["before_serial_adjustment"]["z_score"], 4.32750112432326, places=10)
        self.assertAlmostEqual(result["value"], 0.99993876574139, places=12)
        # Lags 1 to 3 each have negative autocorrelation, which earns no extra observations.
        self.assertEqual(result["serial_dependence"]["adjusted_observations"], 40)

    def test_annualisation_is_labelled_and_changes_nothing_else(self):
        returns = [0.04, 0, 0, 0] * 10
        plain, annual = deflated(returns), deflated(returns, periods_per_year=252)
        self.assertIsNone(plain["annualised_sharpe"])
        self.assertAlmostEqual(annual.pop("annualised_sharpe")["value"], math.sqrt(39 / 120 * 252), places=12)
        plain.pop("annualised_sharpe")
        self.assertEqual(plain, annual)
        self.assertEqual(plain["sharpe_basis"], "per daily period, not annualised")

    def test_serial_dependence_by_hand(self):
        # 1, 1, -1, -1 repeated, T = 8. The seven lag-1 products alternate +1, -1 and sum to 1; the six lag-2
        # products are all -1. The squares sum to 8, so rho1 = 1/8 and rho2 = -6/8.
        result = self.plain(v.serial_dependence([1, 1, -1, -1] * 2))
        self.assertEqual((result["lags"], result["autocorrelation_by_lag"]), (2, [0.125, -0.75]))
        self.assertEqual(result["adjusted_observations"], 8)  # lag 2 outweighs lag 1, and there is no credit
        rising = v.serial_dependence([1, 1, 1, 1, -1, -1, -1, -1])
        # rho1 = (3 - 1 + 3)/8 = 5/8, rho2 = (2 - 2 + 2)/8 = 1/4: 1 + 2 * (7/8 * 5/8 + 6/8 * 1/4) = 2.46875
        self.assertAlmostEqual(rising["variance_inflation"], 2.46875, places=12)

    def test_insufficient_never_gives_a_number(self):
        good = [0.01, -0.005, 0.002] * 10
        for fragment, returns, changes in (
                ("fewer than", good[:19], {}), ("do not vary", [0.1 + 0.2] * 30, {}), ("missing", good + [None], {}),
                ("raw number", good, {"raw_trials": None, "effective_trials": None}),
                ("variance of the Sharpe", good, {"trial_sharpe_variance": None}),
                ("do not vary", good, {"trial_sharpe_variance": 0}),
                ("independent observations is below", [0.01] * 15 + [-0.01] * 14 + [0.02], {})):
            with self.subTest(fragment):
                self.stopped(deflated(returns, **changes), "insufficient", fragment)
        for changes in ({"effective_trials": 11}, {"effective_trials": 0.5}, {"frequency": ""}, {"minimum_observations": None}):
            with self.subTest(changes), self.assertRaises(ValueError):
                deflated(good, **changes)
        with self.assertRaises(ValueError):
            deflated(good + [math.nan])
        self.assertEqual(deflated(good, effective_trials=None)["effective_trial_count"]["status"], "insufficient")

    def test_expected_maximum_edges(self):
        self.assertEqual(v.expected_maximum_sharpe(None, 1), 0)
        self.assertEqual(v.expected_maximum_sharpe(0.01, 1.1), 0)  # the approximation would be negative
        self.assertTrue(math.isfinite(v.expected_maximum_sharpe(0.01, 10 ** 18)))

    def test_dispersion(self):
        result = v.sharpe_dispersion([0.1, None, 0.3])
        self.assertAlmostEqual(result["variance"], 0.02, places=15)
        self.assertEqual(result["trials_without_sharpe"], 1)
        self.stopped(v.sharpe_dispersion([0.1, None]), "insufficient", "two trials")

    def test_autocorrelated_returns(self):
        rng = random.Random(SEED)
        before = after = 0
        inflations = []
        for _ in range(300):
            level, returns = 0.0, []
            for _ in range(1100):
                level = 0.5 * level + rng.gauss(0, 0.01)
                returns.append(level)
            result = deflated(returns[100:], raw_trials=1, effective_trials=1, trial_sharpe_variance=None)
            before += result["raw_trial_count"]["before_serial_adjustment"]["probability"] >= 0.95
            after += result["raw_trial_count"]["after_serial_adjustment"]["probability"] >= 0.95
            inflations.append(result["serial_dependence"]["variance_inflation"])
        inflation = sum(inflations) / len(inflations)
        print(f"\n[simulation] autocorrelation: false passes before {before / 300:.3f}, after {after / 300:.3f}, mean inflation {inflation:.2f}")
        self.assertGreaterEqual(before / 300, AR_BEFORE_REJECTS_AT_LEAST)
        self.assertLessEqual(after / 300, AR_AFTER_REJECTS_AT_MOST)
        self.assertTrue(AR_INFLATION_WITHIN[0] <= inflation <= AR_INFLATION_WITHIN[1])


class EffectiveTrialsTest(Base):
    def test_known_correlations(self):
        # a and b identical, c uncorrelated with both: average (1 + 0 + 0)/3, N = 1/3 + 2/3 * 3 = 7/3.
        trials = dated(a=[1, 1, -1, -1], b=[1, 1, -1, -1], c=[1, -1, 1, -1])
        result = self.plain(v.effective_trial_estimate(trials, raw_trials=3))
        self.assertAlmostEqual(result["average_correlation"], 1 / 3, places=12)
        self.assertAlmostEqual(result["effective_trials_estimate"], 7 / 3, places=12)
        self.assertEqual((result["label"], result["raw_trials"]), ("estimate", 3))
        # Two registered trials left no returns: each counts in full.
        self.assertAlmostEqual(v.effective_trial_estimate(trials, raw_trials=5)["effective_trials_estimate"], 13 / 3, places=12)

    def test_bounds_and_gaps(self):
        opposite = v.effective_trial_estimate(dated(a=[1, -1], b=[-1, 1]), raw_trials=2)
        self.assertEqual((opposite["average_correlation"], opposite["effective_trials_estimate"]), (-1, 2))
        gap = v.effective_trial_estimate(dated(a=[1, 1, -1], b=[1, 1, -1], c=[1, None, 1], d=[0, 0, 0]), raw_trials=4)
        self.assertEqual(sorted(gap["excluded"]), ["c", "d"])
        self.assertAlmostEqual(gap["effective_trials_estimate"], 3, places=12)
        self.stopped(v.effective_trial_estimate(dated(a=[1, 2]), raw_trials=9), "insufficient", "two trials")
        with self.assertRaises(ValueError):
            v.effective_trial_estimate(dated(a=[1, -1], b=[-1, 1]), raw_trials=1)


class OverfittingTest(Base):
    def test_six_splits_by_hand(self):
        # One observation per block; compare sums. With N = 3, rank 2 is exactly the median.
        #   A = 4, 4, 3, 3    B = 2, 2, 2, 2    C = 0, 0, 0, 6.5
        #   chosen  A  B  C    winner  other half A  B  C     rank
        #   1,2     8  4  0    A              6  4  6.5       2  at the median
        #   1,3     7  4  0    A              7  4  6.5       3
        #   1,4     7  4  6.5  A              7  4  0         3
        #   2,3     7  4  0    A              7  4  6.5       3
        #   2,4     7  4  6.5  A              7  4  0         3
        #   3,4     6  4  6.5  C              8  4  0         1  below
        result = self.plain(overfitting(dated(A=[4, 4, 3, 3], B=[2, 2, 2, 2], C=[0, 0, 0, 6.5])))
        self.assertEqual([(s["winner"], s["out_of_sample_rank"]) for s in result["detail"]],
                         [("A", 2), ("A", 3), ("A", 3), ("A", 3), ("A", 3), ("C", 1)])
        self.assertEqual((result["splits"], result["splits_below_median"], result["splits_at_median"]), (6, 1, 1))
        self.assertAlmostEqual(result["fraction_below_median"], 1 / 6)
        self.assertAlmostEqual(result["value"], 2 / 6)
        self.assertAlmostEqual(result["detail"][1]["logit"], math.log(3))
        self.assertAlmostEqual(result["detail"][5]["logit"], -math.log(3))
        self.assertEqual(result["detail"][0]["logit"], 0)

    def test_ties_never_favour_the_winner(self):
        #   A = 5, 1, -3, 0    B = 1, 2, 0, 1    C = 0, -2, 4, 3
        #   1,2: A 6 B 3 C -2, A; other half A -3 B 1 C 7: rank 1
        #   1,3: A 2 B 1 C 4,  C; other half A 1 B 3 C 1: C ties A for worst, rank 1 (2 if ties were kind)
        #   1,4: A 5 B 2 C 3,  A; other half A -2 B 2 C 2: rank 1
        #   2,3: A -2 B 2 C 2, B ties C; other half A 5 B 2 C 3: B rank 1 is used, not C rank 2
        #   2,4: A 1 B 3 C 1,  B; other half A 2 B 1 C 4: rank 1
        #   3,4: A -3 B 1 C 7, C; other half A 6 B 3 C -2: rank 1
        series = {"A": [5, 1, -3, 0], "B": [1, 2, 0, 1], "C": [0, -2, 4, 3]}
        for order in ("ABC", "CBA"):  # the answer must not depend on the order supplied
            result = overfitting(dated(**{name: series[name] for name in order}))
            self.assertEqual([(s["winner"], s["out_of_sample_rank"]) for s in result["detail"]],
                             [("A", 1), ("C", 1), ("A", 1), ("B", 1), ("B", 1), ("C", 1)])
            self.assertEqual((result["splits_with_in_sample_ties"], result["splits_with_rank_ties"]), (1, 1))
            self.assertEqual(result["fraction_below_median"], 1)

    def test_identical_candidates_show_no_skill(self):
        same = [0.01, -0.02, 0.03, 0.01, 0.0, 0.02, -0.01, 0.02]
        self.assertEqual(overfitting(dated(a=same, b=same, c=same), metric="sharpe")["value"], 1)

    def test_sharpe_metric_matches_direct_calculation(self):
        from statistics import mean, stdev
        rng = random.Random(SEED)
        series = {name: [rng.gauss(0.001, 0.01) for _ in range(24)] for name in "abcd"}
        result = overfitting(dated(**series), metric="sharpe")
        for split in result["detail"]:
            inside = [i for i in range(24) if i // 6 in split["in_sample_blocks"]]
            outside = [i for i in range(24) if i not in inside]
            score = lambda name, chosen: mean(series[name][i] for i in chosen) / stdev(series[name][i] for i in chosen)
            winner = max(series, key=lambda name: score(name, inside))
            ranked = sorted(series, key=lambda name: score(name, outside))
            self.assertEqual((split["winner"], split["out_of_sample_rank"]), (winner, ranked.index(winner) + 1))

    def test_dropped_rows_missing_data_and_sensitivity(self):
        series = dated(A=[4, 4, 3, 3, 99, 99], B=[2] * 6, C=[0, 0, 0, 6.5, -99, 0], D=[1, None, 1, 1, 1, 1])
        result = self.plain(overfitting(series, sensitivity=[2, 3]))
        self.assertEqual((result["trailing_observations_dropped"], result["observations_used"]), (2, 4))
        self.assertAlmostEqual(result["value"], 2 / 6)  # as in the hand example: the last two rows play no part
        self.assertEqual((result["candidates"], result["excluded"]), (3, {"D": "1 missing returns"}))
        two, three = result["block_sensitivity"]
        self.assertEqual((two["splits"], two["trailing_observations_dropped"]), (2, 0))
        self.assertEqual(three["status"], "refused")

    def test_refusals(self):
        full = dated(A=[1, 2, 3, 4], B=[2, 1, 4, 3])
        shifted = {**full, "B": [[day(i + 1), 1.0 + i % 2] for i in range(4)]}
        for fragment, candidates, options in (
                ("two candidates", dated(A=[1, 2, 3, 4]), {}), ("Lengths", {**full, "B": full["B"][:3]}, {}),
                ("same dates", shifted, {}), ("two candidates", dated(A=[1, 2, 3, 4], B=[1, None, 1, 2]), {}),
                ("even", full, {"blocks": 3}), ("too few", full, {"blocks": 6}),
                ("undefined", dated(A=[1, 1, 1, 1], B=[2, 1, 4, 3]), {"metric": "sharpe"})):
            with self.subTest(fragment):
                self.stopped(overfitting(candidates, **options), "refused", fragment)
        with self.assertRaisesRegex(ValueError, "increasing"):
            overfitting({**full, "A": full["A"][::-1]})
        idle = overfitting(dated(A=[0, 0, 0, 0], B=[2, 1, 4, 3]), metric="sharpe")
        self.assertEqual(idle["value"], 0)


class SearchSimulationTest(Base):
    def judge(self, table, raw):
        stats = {name: v.sharpe_statistics(values) for name, values in table.items()}
        best = max(stats, key=lambda name: stats[name]["sharpe_per_period"])
        spread = v.sharpe_dispersion([item["sharpe_per_period"] for item in stats.values()])["variance"]
        result = deflated(table[best], trial_sharpe_variance=spread, raw_trials=raw, effective_trials=None)
        chosen = stats[best]
        naive = v.probabilistic_sharpe_ratio(chosen["sharpe_per_period"], 0, chosen["observations"], chosen["skewness"], chosen["kurtosis"])
        return best, result["value"], naive["probability"]

    def test_null_strategies_rarely_pass(self):
        rng = random.Random(SEED)
        passed = convincing = 0
        for _ in range(NULL_SEARCHES):
            table = {str(k): [rng.gauss(0, 0.01) for _ in range(NULL_DAYS)] for k in range(NULL_STRATEGIES)}
            _, probability, naive = self.judge(table, NULL_STRATEGIES)
            passed += probability >= 0.95
            convincing += naive >= 0.95
        print(f"\n[simulation] null: deflated passes {passed / NULL_SEARCHES:.3f}, naive best passes {convincing / NULL_SEARCHES:.3f}")
        self.assertLessEqual(passed / NULL_SEARCHES, NULL_DSR_PASS_AT_MOST)
        self.assertGreaterEqual(convincing / NULL_SEARCHES, NULL_NAIVE_PASS_AT_LEAST)

    def test_overfitting_probability_for_null_overfit_and_genuine(self):
        rng = random.Random(SEED)
        null, overfit = [], []
        for _ in range(40):
            table = {str(k): [rng.gauss(0, 0.01) for _ in range(240)] for k in range(20)}
            null.append(overfitting(dated(**table), blocks=8, metric="sharpe")["value"])
            # Manufactured winner: every candidate ends flat, so a good half is always paid back in the other.
            flat = {name: [value - sum(values) / 240 for value in values] for name, values in table.items()}
            overfit.append(overfitting(dated(**flat), blocks=8, metric="sharpe")["value"])
        genuine, passes = [], 0
        for _ in range(SIGNAL_SEARCHES):
            table = {str(k): [rng.gauss(0, 0.01) for _ in range(1000)] for k in range(19)}
            # A modest but real edge: per-period Sharpe 0.2 with bounded (uniform) noise.
            table["edge"] = [0.002 + rng.uniform(-1, 1) * 0.01 * math.sqrt(3) for _ in range(1000)]
            best, probability, _ = self.judge(table, 20)
            passes += best == "edge" and probability >= 0.95
            genuine.append(overfitting(dated(**table), blocks=8, metric="sharpe")["value"])
        average = sum(null) / len(null)
        print(f"\n[simulation] PBO: null mean {average:.3f}, overfit lowest {min(overfit):.3f}, genuine highest {max(genuine):.3f}; "
              f"genuine deflated passes {passes / SIGNAL_SEARCHES:.2f}")
        self.assertTrue(NULL_PBO_MEAN_WITHIN[0] <= average <= NULL_PBO_MEAN_WITHIN[1])
        self.assertGreaterEqual(min(overfit), OVERFIT_PBO_AT_LEAST)
        self.assertLessEqual(max(genuine), SIGNAL_PBO_AT_MOST)
        self.assertGreaterEqual(passes / SIGNAL_SEARCHES, SIGNAL_DSR_PASS_AT_LEAST)


class DecisionTest(Base):
    def test_measures_that_are_not_returns(self):
        cases = [("event mean", {"kind": "event_mean", "unit": "percentage_points"}),
                 ("event mean", {"kind": "event_mean", "unit": "implied_volatility_points"}),
                 ("point difference", {"kind": "point_difference", "unit": "vix_points"}),
                 ("not a return on capital", {**RETURNS, "unit": "vix_points"}),
                 ("capital base", {**RETURNS, "capital_base": ""}), ("net of costs", {**RETURNS, "net_of_costs": False}),
                 ("not a periodic", {})]
        for fragment, measure in cases:
            with self.subTest(fragment, unit=measure.get("unit")):
                self.stopped(v.return_ratio_applicability(measure), "inapplicable", fragment)
                self.stopped(deflated([0.04, 0, 0, 0] * 10, measure=measure), "inapplicable", fragment)
                self.stopped(v.backtest_overfitting(dated(A=[1, 2, 3, 4], B=[2, 1, 4, 3]), measure=measure, blocks=4,
                                                    sensitivity_blocks=[2], metric="mean"), "inapplicable", fragment)
        self.assertTrue(v.return_ratio_applicability(RETURNS)["applicable"])

    def test_cutoff_cohorts(self):
        def cohort(decision, resolution, cutoff, recorded=None):
            return self.plain(v.cutoff_cohort(decision=decision, resolution=resolution, cutoff=cutoff,
                                              prediction_recorded=recorded))["cohort"]
        spread = ("2031-01-01", "2031-06-30")
        for expected, *case in (
                ("pre_cutoff", "2031-01-01", "2031-01-09", "2031-02-01"),
                ("pre_cutoff", "2031-02-01", "2031-03-01", "2031-02-01"),   # the cutoff day itself is not clean
                ("post_cutoff", "2031-02-02", "2031-03-01", "2031-02-01"),
                ("uncertain", "2031-02-02", "2031-03-01", None),
                ("uncertain", None, "2031-03-01", "2031-02-01"),
                ("uncertain", "2031-02-02", "2031-03-01", ("2031-01-01", None)),
                ("uncertain", "2031-06-30", "2031-08-01", spread), ("post_cutoff", "2031-07-01", "2031-08-01", spread),
                ("pre_cutoff", "2031-01-01", "2031-08-01", spread),
                ("prospective", "2031-02-02", "2031-03-01", None, "2031-02-28"),
                ("uncertain", "2031-02-02", "2031-03-01", None, "2031-03-01"),  # same day: order unknown
                ("uncertain", "2031-02-02", None, None, "2031-02-02"),          # not resolved, so not yet shown
                ("prospective", "2031-03-01", "2031-03-01T16:00:00", None, "2031-03-01T09:00:00")):
            with self.subTest(case):
                self.assertEqual(cohort(*case), expected)
        self.assertTrue(v.cutoff_cohort(decision="2031-01-01", resolution="2031-03-01", cutoff="2031-02-01")["outcome_after_cutoff"])
        with self.assertRaises(ValueError):
            cohort("2031-02-02", "2031-02-01", None)

    def test_final_assessment(self):
        limits = {"deflated_sharpe": {"minimum": 0.9}, "overfitting": {"maximum": 0.2}}
        found = {"deflated_sharpe": {"status": "ok", "value": 0.9}, "overfitting": {"status": "ok", "value": 0.2}}
        met = self.plain(v.final_assessment(limits, {**found, "extra": {"status": "inapplicable", "reason": "x"}}))
        self.assertEqual((met["decision"], met["reasons"]), ("limits met", []))
        self.assertEqual(met["diagnostics_without_a_limit"], ["extra"])
        self.assertIn("A person decides", met["note"])
        bad = {"status": "ok", "value": 0.1}
        for fragment, limit, results in (
                ("No required limits", {}, found), ("No required limits", None, found),
                ("empty", {**limits, "overfitting": None}, found), ("empty", {**limits, "overfitting": {}}, found),
                ("empty", {**limits, "overfitting": {"maximum": None}}, found),
                ("empty", {**limits, "overfitting": {"max": 1}}, found),
                ("empty", {**limits, "overfitting": {"maximum": math.nan}}, found),
                ("missing", limits, {"overfitting": bad}), ("missing", limits, None),
                ("inapplicable: points", limits, {**found, "overfitting": {"status": "inapplicable", "reason": "points"}}),
                ("insufficient: short", limits, {**found, "deflated_sharpe": {"status": "insufficient", "reason": "short", "value": 1}}),
                ("no usable value", limits, {**found, "overfitting": {"status": "ok"}}),
                ("without a status", limits, {**found, "overfitting": {"value": 0.1}}),
                ("below the required minimum", limits, {**found, "deflated_sharpe": bad}),
                ("above the required maximum", limits, {**found, "overfitting": {"status": "ok", "value": 0.21}})):
            with self.subTest(fragment):
                result = self.plain(v.final_assessment(limit, results))
                self.assertEqual(result["decision"], "HOLD")
                self.assertIn(fragment, " ".join(result["reasons"]))


if __name__ == "__main__":
    unittest.main()

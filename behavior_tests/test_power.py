"""The chance of showing an effect, against exact simulation and against what a real t-test reaches."""
import math
import random
import sys
import unittest
from pathlib import Path
from statistics import NormalDist

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kit import power  # noqa: E402

# Two-sided 5% critical values of Student's t from a printed table, by the number of observations.
STUDENT = {3: 4.3027, 5: 2.7764, 10: 2.2622, 20: 2.0930, 50: 2.0096}


def plan(effect="0.5", sd="2", n=100, claim="confirm"):
    return {"expected_effect": effect, "variability": sd, "expected_observations": n, "claim": claim}


def simulated(effect, sd, n, runs, critical=None, seed=11):
    """How often a test finds the effect in its own direction. With ``critical`` it estimates the spread itself, as a t-test does."""
    rng, hits = random.Random(seed), 0
    for _ in range(runs):
        values = [rng.gauss(effect, sd) for _ in range(n)]
        mean = math.fsum(values) / n
        spread = sd if critical is None else math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (n - 1))
        hits += mean / spread * math.sqrt(n) > (critical or 1.959964)
    return hits / runs


def passed(effect, sd, n, above, critical, runs=40_000, seed=5):
    """How often a mean of n values lies above the criterion and at least ``critical`` standard errors above 0. Written from the rule and not from the code."""
    rng, error = random.Random(seed), sd / math.sqrt(n)
    return sum(mean > above and mean / error > critical for mean in (rng.gauss(effect, error) for _ in range(runs))) / runs


def carefully_passed(effect, n, tries, runs=4_000, seed=3):
    """How often independent values pass with the careful standard error, written from the rule: Newey and West with their lag, never below the plain error, and the
    t distribution with 1.5 n / (lag + 1) degrees of freedom. Only the t mark is that of ``pass_mark``, which another test compares with a table."""
    rng, lag, hits = random.Random(seed), min(int(4 * (n / 100) ** (2 / 9) + 1e-9), n - 1), 0
    mark = power.pass_mark(tries, max(1, min(n - 1, int(1.5 * n / (lag + 1)))))
    for _ in range(runs):
        values = [rng.gauss(effect, 1) for _ in range(n)]
        mean = math.fsum(values) / n
        apart = [value - mean for value in values]
        plain = math.fsum(value * value for value in apart)
        shared = 2 * math.fsum((1 - step / (lag + 1)) * math.fsum(a * b for a, b in zip(apart[step:], apart)) for step in range(1, lag + 1))
        hits += mean > mark * math.sqrt(max(plain, plain + shared) / n / (n - 1))
    return hits / runs


class Criterion(unittest.TestCase):
    """The criterion is a limit for the mean and no second null hypothesis. One number decides: the larger of it and the mark in standard errors above 0."""

    def test_the_chance_is_that_of_passing_the_rule(self):
        """40,000 runs have a standard error of at most 0.0025, so 0.009 is more than three of them. The marks are those of a normal table."""
        for effect, sd, n, above, tries, mark in ((0.5, 2, 100, 0.0, 1, 1.95996), (0.5, 2, 100, -0.4, 1, 1.95996), (0.5, 2, 100, 0.3, 1, 1.95996), (0.5, 2, 100, 0.45, 1, 1.95996), (0.5, 2, 100, 0.5, 1, 1.95996),
                                                  (0.5, 2, 100, 0.6, 1, 1.95996), (0.73, 3.2, 260, 0.35, 1, 1.95996), (0.5, 2, 100, 0.45, 10, 2.80703), (0.5, 2, 200, 0.3, 3, 2.39398)):
            with self.subTest(effect=effect, n=n, above=above, tries=tries):
                found = power.assess(plan(str(effect), str(sd), n), above=above, tries=tries)
                self.assertAlmostEqual(found["known_spread_chance"], passed(effect, sd, n, above, mark), delta=0.009)
                self.assertAlmostEqual(found["required_mean"], max(above, mark * sd / math.sqrt(n)), places=5)

    def test_a_criterion_below_the_mark_costs_nothing(self):
        with_it, without = power.assess(plan(), above=0.3), power.assess(plan())
        self.assertAlmostEqual(with_it["chance"], without["chance"], places=5)  # It could only decide where the spread comes out a quarter too small.
        self.assertAlmostEqual(with_it["smallest_effect_80"], without["smallest_effect_80"], places=5)
        differ = ("above", "chance", "chance_outside", "smallest_effect_80")
        self.assertEqual({key: value for key, value in with_it.items() if key not in differ}, {key: value for key, value in without.items() if key not in differ})
        self.assertIn("The mean after costs has to lie above about 0.392, which is 1.96 standard errors above 0.", power.assess(plan(), above=0.3)["statement"])
        self.assertIn("The mean after costs has to lie above about 0.45, the approved criterion.", power.assess(plan(), above=0.45)["statement"])
        self.assertNotIn("after costs", power.assess({**plan(), "study_type": "prediction"})["statement"])

    def test_what_is_needed_follows_the_same_rule(self):
        for effect, above in ((0.5, 0.0), (0.5, 0.2), (0.5, 0.3), (0.5, 0.45), (0.5, 0.499)):
            with self.subTest(above=above):
                n = power.needed(effect, 2, above=above)
                self.assertGreaterEqual(power.chance(effect, 2, n, above=above), 0.8)
                self.assertLess(power.chance(effect, 2, n - 1, above=above), 0.8)
                found = power.assess(plan(), above=above)
                self.assertEqual(found["needed_for_80"], power.really_needed(effect, 2, above=above))
                self.assertGreaterEqual(found["needed_for_80"], n)
                self.assertAlmostEqual(power.real_chance(found["smallest_effect_80"], 2, 100, above=above), 0.8, places=6)
        self.assertGreater(power.needed(0.5, 2, above=0.45), power.needed(0.5, 2))

    def test_an_effect_at_or_below_the_criterion_has_at_most_every_second_chance(self):
        for above, most in ((0.5, 0.5), (0.8, 0.0)):
            with self.subTest(above):
                found = power.assess(plan(sd="0.01", n=10_000), above=above)
                self.assertAlmostEqual(found["chance"], most, places=9)
                self.assertIsNone(found["needed_for_80"])
                self.assertIn("The planned effect does not lie above that criterion, so the chance is at most 50%, and no number of observations is enough.", found["statement"])
                self.assertFalse(any("more independent data" in option for option in found["options"]))
        self.assertNotIn("at most 50%", power.assess(plan(), above=0.49)["statement"])


class Chance(unittest.TestCase):
    def test_it_agrees_with_exact_simulation(self):
        """20,000 runs have a standard error of at most 0.0036, so 0.012 is more than three of them."""
        for effect, sd, n in ((1.0, 2.0, 5), (0.9, 1.0, 10), (0.3, 1.0, 20), (0.5, 2.0, 60), (0.0, 1.0, 10)):
            with self.subTest(effect=effect, sd=sd, n=n):
                self.assertAlmostEqual(power.chance(effect, sd, n), simulated(effect, sd, n, 20_000), delta=0.012)

    def test_what_the_normal_approximation_costs_with_few_observations(self):
        """The module states 45, 24, 10, 4 and 2 points at a stated chance of 80%. A real t-test shows them here."""
        reach = 1.959964 + 0.841621
        for (n, critical), points in zip(STUDENT.items(), (45, 24, 10, 4, 2)):
            with self.subTest(n=n):
                stated = power.chance(reach / math.sqrt(n), 1, n)
                self.assertAlmostEqual(stated, 0.8, places=4)
                self.assertAlmostEqual(100 * (stated - simulated(reach / math.sqrt(n), 1, n, 20_000, critical)), points, delta=1.5)

    def test_the_real_chance_is_that_of_the_careful_verdict(self):
        """The module states 5, 10, 22 and 56 points after one attempt and 34 after 20. 4,000 runs have a standard error of 0.008, and the estimate is 0.025 off at most."""
        for n, tries, points in ((100, 1, 5), (30, 1, 10), (20, 1, None), (10, 1, 22), (5, 1, 56), (3, 1, None), (30, 20, 34), (60, 5, None), (5, 5, None)):
            for share in (0.5, 0.8, 0.95):
                with self.subTest(n=n, tries=tries, share=share):
                    effect = (power.pass_mark(tries) + NormalDist().inv_cdf(share)) / math.sqrt(n)
                    self.assertAlmostEqual(power.chance(effect, 1, n, 0.05 / tries), share, places=6)
                    real = carefully_passed(effect, n, tries)
                    self.assertAlmostEqual(power.real_chance(effect, 1, n, tries), real, delta=0.045)
                    if points and share == 0.8:
                        self.assertAlmostEqual(80 - 100 * real, points, delta=2.5)

    def test_a_criterion_far_above_the_mark_decides_alone(self):
        """Then the error does not matter, and the real chance is the textbook one."""
        self.assertAlmostEqual(power.real_chance(0.5, 2, 1000, above=0.45), power.chance(0.5, 2, 1000, above=0.45), places=6)
        self.assertAlmostEqual(power.real_chance(0.0028016, 1, 10**6), 0.8, places=2)

    def test_the_real_chance_never_lies_above_the_textbook_one(self):
        """The search of ``really_needed`` starts there."""
        for n in (1, 2, 3, 5, 10, 40, 300, 10**5):
            for tries in (1, 7, 300):
                for share in (0.5, 0.8, 0.95):
                    effect = (power.pass_mark(tries) + NormalDist().inv_cdf(share)) / math.sqrt(n)
                    self.assertLessEqual(power.real_chance(effect, 1, n, tries), share + 1e-9)

    def test_what_is_really_needed_is_the_fewest_that_are_enough(self):
        for effect, sd, tries, above in ((0.5, 2, 1, 0.0), (0.5, 2, 20, 0.0), (0.5, 2, 1, 0.45), (1, 1, 3, 0.0), (0.03, 1, 1, 0.0), (6, 1, 1, 0.0)):
            with self.subTest(effect=effect, tries=tries, above=above):
                n = power.really_needed(effect, sd, tries, above)
                self.assertGreaterEqual(power.real_chance(effect, sd, n, tries, above), 0.8)
                self.assertLess(power.real_chance(effect, sd, n - 1, tries, above), 0.8)
        with self.assertRaises(ValueError):
            power.really_needed(1e-9, 1)

    def test_the_number_that_a_person_is_told_counts_every_attempt(self):
        plan = {"expected_effect": "0.5", "variability": "2", "expected_observations": 300, "claim": "confirm"}
        told = [power.assess(plan, holdout_n=300, tries=tries)["needed_for_80"] for tries in (1, 20)]
        self.assertEqual(told, [power.really_needed(0.5, 2, tries) for tries in (1, 20)])
        self.assertLess(*told)

    def test_the_mark_for_many_degrees_continues_the_exact_one(self):
        from kit.panels import _share_inside
        for tries in (1, 20, 10**4):
            self.assertAlmostEqual((1 - _share_inside(power.pass_mark(tries, 2001), 2001)) * tries / 0.05, 1, places=5)
            self.assertAlmostEqual(power.pass_mark(tries, 10**12), power.pass_mark(tries), places=6)

    def test_known_values(self):
        self.assertAlmostEqual(power.chance(0, 1, 10), 0.025, places=9)
        self.assertAlmostEqual(power.chance(0.5, 1, 32), 0.8074, places=4)
        self.assertEqual(power.chance(-0.5, 1, 32), power.chance(0.5, 1, 32))
        self.assertLess(power.chance(0.5, 1, 32, alpha=0.01), power.chance(0.5, 1, 32))

    def test_needed_is_the_smallest_number_that_is_enough(self):
        self.assertEqual(power.needed(0.5, 1), 32)
        for effect, sd in ((0.5, 1), (0.03, 1), (2.8, 1), (50, 1), ("0.1", "3.7")):
            for target in (0.5, 0.8, 0.95):
                n = power.needed(effect, sd, target)
                self.assertGreaterEqual(power.chance(effect, sd, n), target)
                self.assertTrue(n == 1 or power.chance(effect, sd, n - 1) < target)
        self.assertEqual(power.needed(0, 1, target=0.02), 1)  # Luck alone gives as much.

    def test_impossible_requests_are_refused(self):
        for call in (lambda: power.chance(1, 0, 10), lambda: power.chance(1, -1, 10), lambda: power.chance(math.nan, 1, 10), lambda: power.chance(1, math.inf, 10),
                     lambda: power.chance(1, 1, 0), lambda: power.chance(1, 1, 2.5), lambda: power.chance(1, 1, 10**400), lambda: power.chance(1, 1, True), lambda: power.chance("x", 1, 10),
                     lambda: power.chance(1, 1, 10, alpha=0), lambda: power.needed(1, 1, target=1), lambda: power.needed(1, 1, target=0),
                     lambda: power.needed(0, 1), lambda: power.needed(1e-300, 1e300), lambda: power.pass_mark(0), lambda: power.pass_mark(1.5), lambda: power.pass_mark(True), lambda: power.pass_mark(10**400)):
            with self.assertRaises(ValueError):
                call()

    def test_the_pass_mark_rises_with_every_try(self):
        for tries, mark in ((1, 1.95996), (2, 2.24140), (10, 2.80703), (100, 3.48076)):
            self.assertAlmostEqual(power.pass_mark(tries), mark, places=4)
        self.assertTrue(math.isfinite(power.pass_mark(10**15)))


class Assess(unittest.TestCase):
    def test_the_three_verdicts_meet_at_their_borders(self):
        for n, verdict in ((138, "likely"), (137, "uncertain"), (72, "uncertain"), (71, "unlikely")):
            with self.subTest(n):
                found = power.assess(plan(n=n))
                self.assertEqual((found["verdict"], found["observations"], found["source"], found["needed_for_80"]), (verdict, n, "plan", 138))
                self.assertIn(verdict, found["statement"])

    def test_options_are_real_ways_out(self):
        self.assertEqual(power.assess(plan(n=200))["options"], [])
        found = power.assess(plan(n=20))
        text = " ".join(found["options"])
        self.assertIn("138 observations instead of 20", text)
        self.assertIn(f"{found['smallest_effect_80']:.4g}", text)
        self.assertIn("claim to estimate", text)
        self.assertAlmostEqual(power.real_chance(found["smallest_effect_80"], 2, 20), 0.8, places=6)
        self.assertNotIn("claim to estimate", " ".join(power.assess(plan(n=20, claim="estimate"))["options"]))

    def test_training_gives_the_variability_and_never_the_effect(self):
        found = power.assess(plan(n=100), training={"mean": 9.0, "sd": 6.0, "n": 400})
        self.assertEqual((found["source"], found["chance"]), ("training", power.real_chance(0.5, 6, 100)))
        self.assertEqual(found, power.assess(plan(n=100), training={"mean": -9.0, "sd": 6.0, "n": 400}))
        self.assertIn("400 training observations", found["statement"])

    def test_training_without_a_spread_leaves_the_plan(self):
        for training in ({"mean": 1, "sd": 0, "n": 5}, {"mean": 1, "sd": 0.1, "n": 1}):
            found = power.assess(plan(), training=training)
            self.assertEqual((found["source"], found["chance"]), ("plan", power.assess(plan())["chance"]))
            self.assertIn("the training result shows none", found["statement"])
        for training in ({"mean": 1, "sd": math.nan, "n": 5}, {"mean": 1, "sd": 1, "n": 0}):
            with self.assertRaises(ValueError):
                power.assess(plan(), training=training)

    def test_the_number_of_holdout_observations_replaces_the_planned_one(self):
        self.assertEqual(power.assess(plan(n=200), holdout_n=20)["verdict"], "unlikely")

    def test_the_statement_and_the_verdict_take_the_real_chance(self):
        for n, tries, real, textbook, verdict in ((126, 1, "about 76%", 0.80, "uncertain"), (30, 1, "about 20%", 0.28, "unlikely"), (170, 20, "about 49%", 0.59, "unlikely"), (9, 1, "about 5%", 0.11, "unlikely")):
            with self.subTest(n=n, tries=tries):
                found = power.assess(plan(n=n), tries=tries)
                self.assertIn(f"with a chance of {real},", found["statement"])
                self.assertEqual((found["chance"], found["verdict"]), (power.real_chance(0.5, 2, n, tries), verdict))
                self.assertAlmostEqual(found["known_spread_chance"], textbook, delta=0.006)

    def test_further_attempts_change_the_verdict_and_are_told_apart(self):
        """The chance and the verdict stay those with every attempt. Beside them stands the chance with the tests on data outside the training part alone."""
        for outside, tries in ((1, 1), (1, 12), (2, 2), (2, 13)):
            found = power.assess(plan(n=100), tries=tries, outside=outside)
            self.assertEqual((found["chance"], found["tries"], found["outside_tries"]), (power.real_chance(0.5, 2, 100, tries), tries, outside))
            self.assertEqual(found["chance_outside"], power.real_chance(0.5, 2, 100, outside))
            self.assertEqual(found["verdict"], "uncertain" if tries < 5 else "unlikely")
            self.assertEqual(("further attempts" in found["statement"], "Only these attempts bring it below one half" in found["statement"]), (tries > outside, tries > 5))
        found = power.assess(plan(n=100), tries=12)
        self.assertGreater(found["chance_outside"], power.UNCERTAIN)
        for words in (f"With all 12 attempts the chance is {power._percent(found['chance'])}", f"with this test alone it would be {power._percent(found['chance_outside'])}", "The 11 further attempts make the difference"):
            self.assertIn(words, found["statement"])
        self.assertIn("with the two tests on new data alone", power.assess(plan(n=100), tries=13, outside=2)["statement"])
        few = power.assess(plan(n=15), tries=12)  # Too few whatever was tried.
        self.assertLess(few["chance_outside"], power.UNCERTAIN)
        self.assertNotIn("Only these attempts", few["statement"])

    def test_attempts_that_the_plan_states_are_further_attempts_too(self):
        stated = {**plan(n=100), "attempts_elsewhere": {"count": 11, "note": "Eleven other rules."}}
        self.assertEqual(power.assess(stated), {**power.assess(plan(n=100), tries=12), "options": power.assess(stated)["options"]})

    def test_one_observation_and_a_certain_chance_read_well(self):
        text = power.assess(plan(n=1))["statement"]
        self.assertIn("1 independent observation shows it with a chance of less than 1%,", text)
        self.assertIn("One observation has no spread and shows nothing.", text)
        self.assertEqual((power.assess(plan(n=1))["smallest_effect_80"], len(power.assess(plan(n=1))["options"])), (None, 2))
        self.assertIn("with a chance of more than 99%,", power.assess(plan(n=10**6))["statement"])

    def test_an_effect_that_no_study_can_show(self):
        found = power.assess(plan(effect="0." + "0" * 25 + "1"))
        self.assertEqual((found["verdict"], found["needed_for_80"]), ("unlikely", None))
        self.assertIn("more observations than any study has", found["statement"])


if __name__ == "__main__":
    unittest.main()

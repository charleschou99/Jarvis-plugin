"""A mean above the criterion is no answer if chance gives it as easily. Every attempt raises the mark, and noise is hardly ever confirmed."""
import json
import math
import random
from statistics import fmean, stdev
import unittest
from unittest.mock import patch

from evidence_support import PERSON
from kit import answer, attempts, interpretations, power, validation
from kit.store import Journal
import checks_support as support
import panel_support
from readiness_support import CUTOFFS
from test_readiness import Gate

ACCEPT = {"validation_criteria": {"min_sample_size": 20, "mean_excess_above": "0"}}


def study(kind, seed, **settings):
    """(work order, rows, result of the installed method)."""
    if kind == "event":
        return support.events(seed, **ACCEPT, **settings)
    order, rows, _ = support.panel(kind, seed, **ACCEPT, **settings)
    named = {"return_column": "outcome", "hold_cost_column": None} if kind == "portfolio" else {"entry_column": "entry_date", "outcome_start_column": "entry_date", "session_column": "exit_date", "outcome_end_column": "exit_date"}
    order = support.rebuilt(order, method=panel_support.settings(kind, **named, **({"trade_cost_column": None} if settings.get("trade", "") is None else {})))
    return order, rows, panel_support.run(order["analysis_method"], rows)


class Rule(unittest.TestCase):
    def test_a_study_without_an_effect_seldom_gives_a_clear_answer(self):
        """The true mean after costs is 0. A mean above 0 comes in half of the studies, and only one in forty may look like an answer."""
        settings = {"event": dict(n=60, effect=0.15, cost="0.15"), "portfolio": dict(periods=60, names=8, ic=0, trade=None), "prediction": dict(periods=60, names=8, ic=0)}
        for kind, some in settings.items():
            with self.subTest(kind):
                clear, above = [0, 0], 0
                for seed in range(200):
                    order, rows, result = study(kind, seed, **some)
                    for place, tries in enumerate((1, 20)):
                        found = answer.read(order, rows, result, tries)
                        clear[place] += found["clear"]
                    above += found["standard_errors_above"] > 0
                self.assertGreater(above, 70)
                self.assertLessEqual(clear[0], 10, "5 of 200 are expected, and 10 are 5%")
                self.assertLessEqual(clear[1], 2)

    def test_what_is_clear_alone_is_not_clear_after_500_attempts(self):
        for kind, some in (("event", dict(n=250, effect=0.75)), ("portfolio", dict(ic=0.1)), ("prediction", dict(ic=0.1))):
            with self.subTest(kind):
                order, rows, result = next(one for one in (study(kind, seed, **some) for seed in range(50)) if 2.2 < answer.read(*one, 1)["standard_errors_above"] < 3.5)
                alone, late, unknown = (answer.read(order, rows, result, tries) for tries in (1, 500, None))
                self.assertEqual((alone["clear"], late["clear"], unknown["clear"]), (True, False, False))
                self.assertEqual(alone["interval_95"], late["interval_95"])
                self.assertIn("after 500 attempts the mean has to lie above", late["statement"])
                self.assertIn("How much was tried before is not known", unknown["statement"])

    def test_the_range_and_the_mark_are_those_of_a_t_test(self):
        """Every event on its own day, and the numbers calculated again from the rows."""
        order, rows, result = study("event", 3, n=40, days=40, cost="0.15")
        values = [float(row["after"]) - float(row["before"]) - float(row["matched"]) - 0.15 for row in rows]
        error = stdev(values) / math.sqrt(40)
        found = answer.read(order, rows, result, 1)
        self.assertAlmostEqual(float(found["mean"]), fmean(values), 3)
        low, high = map(float, found["interval_95"])
        self.assertLessEqual(low, fmean(values) - 2.0 * error)
        self.assertGreaterEqual(high, fmean(values) + 2.0 * error)
        self.assertEqual(found["basis"], "after costs")
        self.assertAlmostEqual(power.pass_mark(1, 39), 2.0227, 3)  # The t table for 39 degrees of freedom.

    def test_events_of_one_day_are_not_so_many_answers(self):
        crowded = study("event", 1, n=240, days=12, shock=0.7, effect=0.8)
        apart = study("event", 1, n=240, days=240, shock=0.7, effect=0.8)
        width = [float(high) - float(low) for low, high in (answer.read(*one, 1)["interval_95"] for one in (crowded, apart))]
        self.assertGreater(width[0], 2 * width[1])

    def test_the_criterion_and_the_cost_move_the_line(self):
        for criterion, cost, above in (("0", "0.15", 0), ("0.1", "0.15", 0), ("0.5", "0.15", 0.35), ("0.5", None, 0.5)):
            with self.subTest(criterion=criterion, cost=cost):
                order, rows, result = support.events(1, cost=cost, validation_criteria={"min_sample_size": 20, "mean_excess_above": criterion})
                found = answer.read(order, rows, result, 1)
                self.assertAlmostEqual(found["above"], above)
                # Whether the cost is deducted from both sides or from neither, the distance is the same.
                values = [float(value) for value in result["by_event"].values()]
                self.assertEqual(found["standard_errors_above"] > 0, fmean(values) > max(float(criterion), float(cost or 0)))

    def test_what_has_no_spread_is_no_answer(self):
        order, rows, result = support.events(1)
        one = {**result, "n": 1, "by_event": dict(list(result["by_event"].items())[:1])}
        self.assertFalse(answer.read(order, rows[:1], one, 1)["clear"])
        self.assertFalse(answer.read(order, None, result, 1)["clear"])
        self.assertFalse(answer.read(order, rows, {**result, "by_event": {}}, 1)["clear"])


def without_effect(rows, seed, mean=0.15):
    """The same events with the amounts of a study whose true mean is ``mean`` before costs."""
    draw, changes = random.Random(seed), [float(row["return_after"]) - float(row["return_before"]) - float(row["sector_change"]) for row in rows]
    centre = fmean(changes)
    return [{**row, "return_after": f"{float(row['return_after']) - change + (change - centre) * draw.choice((-1, 1)) + mean:.4f}"} for row, change in zip(rows, changes)]


class Required(unittest.TestCase):
    """One mean decides: the larger of the approved criterion and the mark in standard errors above 0."""

    def test_the_criterion_is_a_limit_and_no_second_test(self):
        """A mean a little above the criterion and far above 0 is a clear answer. The numbers are calculated again from the rows."""
        for seed in range(6):
            order, rows, result = study("event", seed, n=200, days=200, cost="0.15", effect=1.0)
            values = [float(row["after"]) - float(row["before"]) - float(row["matched"]) - 0.15 for row in rows]
            plain = answer.read(order, rows, result, 1)
            mean, error = fmean(values), float(plain["required_mean"]) / plain["mark"]
            self.assertGreaterEqual(error, stdev(values) / math.sqrt(200) * 0.999)
            if mean < 2.6 * error:
                continue
            for distance, clear in ((-0.02, True), (0.02, False)):  # The criterion a hair below and above the mean.
                order["approved"]["validation_criteria"] = {"min_sample_size": 20, "mean_excess_above": f"{mean + 0.15 + distance:.6f}"}
                found = answer.read(order, rows, result, 1)
                with self.subTest(seed=seed, distance=distance):
                    self.assertEqual(found["clear"], clear, found["statement"])
                    self.assertAlmostEqual(float(found["required_mean"]), mean + distance, 3)
                    self.assertAlmostEqual(found["standard_errors_above"], mean / error, 2)
                    self.assertIn("the approved criterion, and it does" + ("." if clear else " not."), found["statement"])
            return
        self.fail("No seed gave a result far enough above 0.")

    def test_every_other_reader_uses_the_same_number(self):
        """The verdict and the chance ask one function. Another rule there changes both."""
        order, rows, result = study("event", 3, n=200, days=200, cost="0.15", effect=1.0)
        self.assertTrue(answer.read(order, rows, result, 1)["clear"])
        self.assertGreater(power.chance(1, 3, 200), 0.9)
        with patch.object(power, "required_mean", lambda mark, error, above=0.0: 9.0):
            self.assertEqual((answer.read(order, rows, result, 1)["clear"], answer.read(order, rows, result, 1)["required_mean"]), (False, "9"))
            self.assertLess(power.chance(1, 3, 200), 0.01)


class Studies(Gate):
    def test_later_data_without_an_effect_confirms_nothing(self):
        """The first rows show an effect. The later ones have none, and their mean is above the criterion by chance."""
        self.opened()
        seed = next(seed for seed in range(50) if 0.2 < fmean(float(row["return_after"]) - float(row["return_before"]) - float(row["sector_change"]) for row in without_effect(self.at.later, seed)) < 0.35)
        self.later(without_effect(self.at.later, seed))
        run_id = self.confirm()["run_id"]
        found = validation.grade(self.state, run_id)
        self.assertEqual((found["grade"], found["answer"]["clear"]), ("historical_holdout", False))
        self.assertIn("The range includes 0, so this result cannot be told from no effect.", found["statement"])
        self.assertIn("95% range", found["statement"])
        with self.assertRaisesRegex(ValueError, "no clear answer"):
            self.conclude(run_id)

    def test_the_screen_says_the_mark_that_the_result_is_judged_by(self):
        """For one attempt and for 500 of which the plan tells, before the decision and in the verdict."""
        for count, mark, shown in ((0, "1.96", "1.96"), (500, "4.06", "3.89")):  # The holdout is a small sample, so its own mark is a little higher.
            with self.subTest(count):
                self.setUp()
                plan = {"attempts_elsewhere": {"count": count, "note": "Other rules on the same data."}}
                self.prepared(plan=plan)
                self.screen = self.check()["screen"]
                self.open_it()
                stored = self.journal("SELECT details FROM events WHERE kind='holdout_opening'")[0][0]
                self.assertIn(f'"tries":{count + 1}', stored.replace(" ", ""))
                found = validation.grade(self.state, self.at.holdout)
                self.assertEqual(found["answer"]["tries"], count + 1)
                self.assertGreater(found["answer"]["mark"], float(mark))
                self.assertLess(found["answer"]["mark"], float(mark) + 0.2)
                screen = self.screen
                self.assertIn(f"{shown} standard errors above 0. The second one is counted again on the holdout, with its own standard error and a little more for a small sample.", screen)
                assessed = json.loads(stored)["power"]
                self.assertIn(f"the holdout mean after costs lies above about {assessed['required_mean']:.4g} percentage points", screen)
                self.assertAlmostEqual(assessed["required_mean"], float(found["answer"]["required_mean"]), delta=0.15 * assessed["required_mean"])

    def test_every_attempt_counts_also_under_a_locked_protocol(self):
        from test_attempts import lock
        from readiness_support import study_of
        base = study_of("event")[0]
        rule = lock("one", limits={"mean_excess_change": {"minimum": 0.0}}, trial_budget=1000, costs=base["round_trip_cost"], primary_measure=base["metric"], baseline=base["benchmark"],
                    minimum_sample=20, final_holdout={"dataset_id": "one", "after": CUTOFFS["event"]})
        passed = {}
        for count in (0, 500):
            self.setUp()
            self.opened(plan={"expected_effect": "1.5", "attempts_elsewhere": {"count": count, "note": "Other rules."}}, request={"protocol": rule})
            net = lambda rows: [float(row["return_after"]) - float(row["return_before"]) - float(row["sector_change"]) - 0.15 for row in rows]  # noqa: E731
            rows = next(rows for rows in (without_effect(self.at.later, seed, mean=1.0) for seed in range(50)) if 2.7 < fmean(net(rows)) / stdev(net(rows)) * math.sqrt(len(rows)) < 3.3)
            self.later(rows)
            run_id = self.confirm()["run_id"]
            passed[count] = validation.grade(self.state, run_id)
        self.assertEqual([passed[0]["grade"], passed[500]["grade"]], ["confirmed", "historical_holdout"], [one["answer"]["statement"] for one in passed.values()])
        self.assertEqual([passed[0]["answer"]["tries"], passed[500]["answer"]["tries"]], [2, 502])  # The holdout was the first chance.

    def test_a_training_result_against_the_claim_opens_nothing(self):
        import readiness_support
        real = readiness_support.study_of
        from unittest.mock import patch

        def turned(kind, **changes):
            base, rows, later = real(kind, **changes)
            early = [row for row in rows if row["date"] <= CUTOFFS["event"]]
            return base, without_effect(early, 1, mean=-0.6) + [row for row in rows if row["date"] > CUTOFFS["event"]], later
        with patch.object(readiness_support, "study_of", turned):
            self.prepared()
            found = self.shut("training_against_claim")
            self.assertIn("speaks against the claim", found["screen"])
            self.setUp()
            self.prepared(plan={"claim": "estimate"})  # An estimate claims no direction.
            self.assertTrue(self.check()["ready"])

    def test_a_recorded_verdict_keeps_the_mark_of_its_day(self):
        """What is tried later is said beside the verdict and does not judge it again."""
        self.opened()
        self.later()
        run_id = self.confirm()["run_id"]
        self.assertEqual(self.conclude(run_id)["grade"]["tries"], 2)
        db = Journal(self.state)
        try:
            idea = db.get(run_id)["input"]["profile_snapshot"]["profile_id"]
        finally:
            db.db.close()
        attempts.declare(self.state, idea, 10**12, PERSON, "Tried in a notebook.")
        self.assertFalse(validation.grade(self.state, run_id)["answer"]["clear"])
        self.assertEqual(interpretations.recall(self.state, run_id=run_id)["findings"][0]["conclusion"], "validated")


if __name__ == "__main__":
    unittest.main()

"""Portfolio and prediction studies follow the same path to a grade as event studies, with the two installed methods."""
import math
from statistics import NormalDist, fmean, stdev, variance
import unittest

from holdout_fixtures import ROOT

if not (ROOT / "recipes" / "portfolio_rebalance.py").is_file():
    raise unittest.SkipTest("The two panel methods are not installed here.")
from panel_support import CUTOFF, PanelPipeline, panel, request, settings, specification
from spec_support import approve_earlier
from test_attempts import lock
from test_plan import stated
from kit import attempts, interpretations, outcomes, validation

ACCEPT = {"validation_criteria": {"min_sample_size": 10, "mean_excess_above": "0"}}
RETURNS = {"minimum_observations": 12, "minimum_lags": 1, "blocks": 4, "sensitivity_blocks": [6], "metric": "sharpe"}


class Panels(PanelPipeline):
    def studied(self, kind, at="2021-12-31T12:00:00+00:00", *, periods=30, edge=0.007, later_edge=None, decision="decision_date", **changes):
        """Twelve periods of training and the rest as holdout. Returns the two runs."""
        # The exposure register knows a holding period by these names. A panel whose window it does not know is never shown to be new.
        named = {"decision_date": decision, "outcome_start": "window_start", "outcome_end": "window_end"}
        method = settings(kind, decision_column=decision, **({} if kind == "portfolio" else {
            "entry_column": "window_start", "outcome_start_column": "window_start", "session_column": "window_end", "outcome_end_column": "window_end"}))
        # Honest sizes: the return that such a portfolio makes on average, and a rank correlation that a forecast can have.
        effect, spread = ("2.0", "3.0") if kind == "portfolio" else ("0.20", "0.2")
        first, then = (panel(periods, [f"M{number:02}" for number in range(24)], kind=kind, edge=one) for one in (edge, edge if later_edge is None else later_edge))
        rows = [{named.get(name, name): value for name, value in (row if row["decision_date"] <= CUTOFF else other).items()} for row, other in zip(first, then)]
        # A period that is open across the cutoff belongs to neither part.
        rows = [row for row in rows if kind == "portfolio" or not row["window_start"] <= CUTOFF < row["window_end"]]
        self.register("one", rows, asset_class="equities")
        clauses = {"acceptance": {"kind": "mean_above", "value": "0", "min_sample_size": 10}}
        plan = stated(study_type=kind, expected_effect=effect, variability=spread, expected_observations=18)
        draft = self.op("framing", request=request(method, specification(method, **clauses), **ACCEPT, evidence_plan=plan, **changes), operation_id="one", topic="equity-events")
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
        approve_earlier(self.state, approved, at)
        order = self.op("order", parent=approved["run_id"])["run_id"]
        self.op("split-dataset", dataset_id="one", training_through=CUTOFF, date_column="exit_date" if kind == "portfolio" else "window_end")
        training = self.op("study", parent=order, dataset_id="one")
        self.freeze(training["run_id"])
        return training, self.op("study", parent=order, dataset_id="one", partition="holdout")

    def validate(self, run):
        finding, = outcomes.findings(self.state, run_id=run["run_id"])
        return interpretations.record(self.state, operation_id=run["run_id"], run_id=run["run_id"], conclusion="validated",
                                      evidence_sha256=finding["evidence_sha256"], rationale="Criteria met.", revisit="New data.")

    def test_both_are_confirmed_only_after_the_approval(self):
        for kind in ("portfolio", "prediction"):
            for at, confirmed in (("2021-12-20T12:00:00+00:00", True), ("2022-03-01T12:00:00+00:00", False)):
                with self.subTest(kind, at=at):
                    self.setUp()
                    _, run = self.studied(kind, at)
                    found = validation.grade(self.state, run["run_id"], blockers=[])
                    self.assertEqual(found["grade"], "confirmed" if confirmed else "historical_holdout", found)
                    if confirmed:
                        self.assertEqual(self.validate(run)["grade"]["grade"], "confirmed")
                        self.assertEqual(interpretations.recall(self.state, run_id=run["run_id"])["findings"][0]["conclusion"], "validated")
                    else:
                        with self.assertRaisesRegex(ValueError, "Only a confirmed result"):
                            self.validate(run)

    def test_a_first_decision_before_the_approval_is_seen(self):
        """The first period of the holdout is entered after the approval and was decided on its day."""
        for name in ("decision_date", "signal_day"):  # The second is known as a decision from the settings of the method alone.
            for at, expected in (("2022-01-25T12:00:00+00:00", "historical_holdout"), ("2022-01-24T12:00:00+00:00", "confirmed")):
                with self.subTest(name, at=at):
                    self.setUp()
                    _, run = self.studied("portfolio", at, decision=name)
                    found = validation.grade(self.state, run["run_id"], blockers=[])
                    self.assertEqual(found["grade"], expected, found)

    def test_a_result_that_misses_its_criteria(self):
        _, run = self.studied("portfolio", later_edge=-0.006)
        with self.assertRaisesRegex(ValueError, "do not meet the approved criteria"):
            self.validate(run)

    def test_a_net_result_is_not_charged_a_second_time(self):
        for kind in ("portfolio", "prediction"):
            self.assertTrue(validation.meets(20, "0.5", ACCEPT["validation_criteria"], "0.6", settings(kind)["module"]))
        self.assertFalse(validation.meets(20, "0.5", ACCEPT["validation_criteria"], "0.6", "paired_event_change"))
        self.assertFalse(validation.meets(20, "0.5", ACCEPT["validation_criteria"], "0.6", "unknown"))

    def test_the_deflated_sharpe_ratio_needs_no_file(self):
        method = settings("portfolio")
        rule = lock("one", returns=RETURNS, costs={"not_applicable": "Charged from the columns."}, primary_measure=method["measure"], baseline=method["benchmark"],
                    minimum_sample=10, limits={"mean_excess_change": {"minimum": 0}}, final_holdout={"dataset_id": "one", "after": CUTOFF})
        training, run = self.studied("portfolio", protocol=rule)
        found = attempts.assess(self.state, run_id=run["run_id"])
        self.assertEqual(found["return_series_of"], [training["run_id"]])
        self.assertEqual(found["diagnostics"]["deflated_sharpe"]["status"], "insufficient")  # Two attempts, one series: no spread between tries yet.
        self.assertNotIn("supplied", found["diagnostics"]["deflated_sharpe"]["reason"])
        alone = attempts.assess(self.state, run_id=training["run_id"])["diagnostics"]["deflated_sharpe"]
        self.assertIn("variance of the Sharpe ratio", alone["reason"])

    def test_the_ratio_of_three_real_designs_against_a_second_calculation(self):
        """Three weightings of one score, trained on one dataset. The ratio is the published formula, written out here."""
        self.register("one", [row for row in panel(60, edge=0.004, step=7) if not row["entry_date"] <= CUTOFF < row["exit_date"]], asset_class="equities")
        trained = []
        for number, weighting in enumerate(({"kind": "long_short", "per_side": 1}, {"kind": "long_short", "per_side": 2}, {"kind": "sign"})):
            method = settings("portfolio", weighting=weighting, periods_per_year=52)
            rule = lock("one", returns={**RETURNS, "minimum_observations": 30}, costs={"not_applicable": "Charged from the columns."}, primary_measure=method["measure"],
                        baseline=method["benchmark"], minimum_sample=None, limits=None, final_holdout={"dataset_id": "one", "after": CUTOFF})
            draft = self.op("framing", request={**request(method, specification(method), protocol=rule), "question": f"What does weighting {number} of listed stocks return?",
                            "hypothesis": f"Weighting {number} of the score is followed by a high return."}, operation_id=f"idea-{number}", topic="equity-events")
            approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
            order = self.op("order", parent=approved["run_id"])["run_id"]
            if not number:
                self.op("split-dataset", dataset_id="one", training_through=CUTOFF, date_column="exit_date")
            trained.append(self.op("study", parent=order, dataset_id="one"))
        found = attempts.assess(self.state, run_id=trained[1]["run_id"])
        self.assertEqual(found["return_series_of"], sorted(run["run_id"] for run in trained))
        series = [[float(value) for _, value in run["output"]["return_series"]] for run in trained]
        ratios, normal, values = [fmean(one) / stdev(one) for one in series], NormalDist(), series[1]
        luck = math.sqrt(variance(ratios)) * (0.4227843351 * normal.inv_cdf(1 - 1 / 3) + 0.5772156649 * normal.inv_cdf(1 - 1 / (3 * math.e)))
        second, third, fourth = (fmean((value - fmean(values)) ** power for value in values) for power in (2, 3, 4))
        width = math.sqrt(1 - third / second ** 1.5 * ratios[1] + (fourth / second ** 2 - 1) / 4 * ratios[1] ** 2)
        sharpe = found["diagnostics"]["deflated_sharpe"]
        self.assertEqual((sharpe["status"], sharpe["observations"], sharpe["raw_trial_count"]["trials"]), ("ok", len(values), 3), sharpe)
        self.assertAlmostEqual(sharpe["raw_trial_count"]["before_serial_adjustment"]["probability"], normal.cdf((ratios[1] - luck) * math.sqrt(len(values) - 1) / width), places=9)
        self.assertEqual(found["diagnostics"]["probability_of_overfitting"]["candidates"], 3)

    def test_a_correlation_is_no_return(self):
        _, run = self.studied("prediction")
        found = attempts.assess(self.state, run_id=run["run_id"])["diagnostics"]["deflated_sharpe"]
        self.assertEqual((found["status"], found["kind"]), ("inapplicable", "rank_correlation"))


if __name__ == "__main__":
    unittest.main()

"""Numeric commitments must control both the design and the executed study, including old sentence-only inputs."""
import os
from decimal import Decimal
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks_support
from evidence_support import agree
from holdout_fixtures import csv_bytes
from kit import checks, plan, readiness, register
from kit.store import described
from readiness_support import CUTOFFS, ENDS, LOG, Road, study_of, whole
from test_plan import stated


def quote(amount="15", basis="round_trip", unit="bps", group="all", source="Synthetic quote A"):
    return dict(amount=amount, basis=basis, unit=unit, group=group, source=source)


def outside(count, best):
    return {"count": count, "kept_best": best, "note": "Recorded in the notebook."}


def step(count=5, best=True, **extras):
    return {**LOG[0], "what": "Compared the alternatives.", "result_seen": True, "rows_through": "2011-12-31",
            "variants_tried": count, "kept_best": best, **extras}


def portfolio(trading, holding=None, **changes):
    order, rows, _ = checks_support.panel("portfolio", 42, periods=12, names=8, hold="0" if holding else None, **changes)
    for row in rows:
        row["trade_cost"] = trading(row["instrument"])
        if holding:
            row["hold_cost"] = holding(row["instrument"])
    return order, rows, checks_support.panel_result(order, rows)


class Declared(unittest.TestCase):
    def test_an_imprecise_fee_must_not_create_a_gain_at_break_even(self):
        import panel_support
        from recipes import portfolio_rebalance
        method = panel_support.settings(weighting={"kind": "long_only", "count": 1}, exit_cost_column="closing_fee")
        design = stated(study_type="portfolio", costs=[quote("2", "one_side", "percent")])
        order = checks_support.order_for({"evidence_plan": design, "specification": panel_support.specification(method)},
                                         method, "percentage points per period")
        order["approved"]["validation_criteria"] = {"min_sample_size": 3, "mean_excess_above": "0"}
        for fee in ("0.02", "0.0199999999985", "0.019999999999999999999999999"):
            rows = [dict(instrument="B", decision_date=f"2028-01-0{i+1}", available_at=f"2028-01-0{i+1}",
                         entry_date=f"2028-01-0{i+2}", exit_date=f"2028-01-0{i+3}",
                         period_return=gain, score="1", trade_cost=fee, closing_fee=fee, hold_cost="0")
                    for i, gain in enumerate(["0.01", "0.01", "0.02"])]
            result = portfolio_rebalance.evaluate(order, rows)
            with self.subTest(fee=fee):
                if fee == "0.02":
                    self.assertEqual(Decimal(result["mean_excess_change"]), 0)
                    checks.require_reconciled(order, rows, result)
                    for change in ({"mean_excess_change": "0.0000000000001"}, {"positions": []}):
                        self.assertFalse(checks.stored_costs_agree(order, rows, {**result, **change}))
                else:
                    self.assertGreater(Decimal(result["mean_excess_change"]), 0)
                    with self.assertRaises(ValueError):
                        checks.require_reconciled(order, rows, result)

    def test_nonterminating_annual_rate_requires_explicit_conservative_precision(self):
        from kit import charges
        schedule = charges.Schedule([quote("0"), quote("1", "per_year", "percent")], "portfolio",
                                    dict(module="portfolio_rebalance", hold_cost_column="hold", periods_per_year=12),
                                    "percentage points per period", None)
        for paid in ("0.000833333333333334", "0.00083333333333333333334"):
            schedule.compare("hold_cost", "A", "long", Decimal(paid))
        for paid in ("0.000833333333333333", "0.000834", "0.000833333333333335", "0"):
            with self.subTest(paid=paid), self.assertRaises(charges.Conflict):
                schedule.compare("hold_cost", "A", "long", Decimal(paid))

    def test_close_scores_preserve_the_fee_group_and_identical_scores_use_the_name(self):
        import panel_support
        from recipes import portfolio_rebalance
        for source, score, winner in (("column", "1.0000000000000001", "B"),
                                      ("column", "1.0000000000000000000000000000001", "B"),
                                      ("formula", "1.0000000000000001", "B"),
                                      ("column", "1.0000000000000000", "A")):
            fields = {"score": {"kind": "formula", "formula": "$signal"}, "score_inputs": ["signal"]} if source == "formula" else {}
            method = panel_support.settings(weighting={"kind": "long_short", "per_side": 1}, exit_cost_column="closing_fee", **fields)
            costs = [quote(n, "one_side", group=[instrument]) for instrument, n in zip("ABC", ("0", "9", "3"))]
            design = stated(study_type="portfolio", costs=costs)
            order = checks_support.order_for({"evidence_plan": design, "specification": panel_support.specification(method)},
                                              method, "percentage points per period")
            for paid in (True, False):
                with self.subTest(source=source, score=score, paid=paid):
                    rows = []
                    for i in range(3):
                        for instrument, value in (("C", "-1"), ("B", score), ("A", "1")):
                            fee = {"A": "0", "B": "0.0009", "C": "0.0003"}[instrument] if paid or instrument != winner else (
                                "0" if winner == "B" else "0.0009")
                            row = dict(instrument=instrument, decision_date=f"2029-01-0{i+1}", available_at=f"2029-01-0{i+1}",
                                       entry_date=f"2029-01-0{i+2}", exit_date=f"2029-01-0{i+3}",
                                       period_return="0" if instrument == "C" else f"0.0{i+1}", trade_cost=fee,
                                       closing_fee=fee, hold_cost="0")
                            row["signal" if fields else "score"] = value
                            rows.append(row)
                    result = portfolio_rebalance.evaluate(order, rows)
                    self.assertEqual(checks.books(order, checks.periods(order, rows)), [{winner: 1, "C": -1}] * 3)
                    if paid:
                        # Three months earn 6 points gross. The two sides each pay once on entry and once on exit.
                        self.assertEqual(Decimal(result["mean_excess_change"]), Decimal("1.92" if winner == "B" else "1.98"))
                        checks.require_reconciled(order, rows, result)
                    else:
                        with self.assertRaises(ValueError):
                            checks.require_reconciled(order, rows, result)
                    self.assertEqual(checks.stored_costs_agree(order, rows, result), paid)

    def test_plan_accepts_the_old_form_and_the_new_fields(self):
        plan.validate(stated())
        plan.validate(stated(costs=[quote()], attempts_elsewhere=outside(0, False)))
        plan.validate(stated(study_type="portfolio", costs=[quote("6", "one_side", group=["A", "B"]), quote("8", "one_side", group=["C"]),
                                                            quote("2", "per_year", "percent", "short")]))

    def test_malformed_cost_fields_do_not_turn_into_assumptions(self):
        for bad in [[], None, [quote(None)], [quote(-1)], [quote(True)], [quote("NaN")], [quote("0.02%")], [quote(source="  ")],
                    [quote(unit="cash")], [quote(basis="month")], [quote(group=[])], [quote(group=["A", "A"])], [quote(group="unknown")],
                    [{**quote(), "extra": 3}], [{key: val for key, val in quote().items() if key != "source"}], [quote(), quote()],
                    [quote(group="long"), quote()], [quote(group=["ALFA", "BETA"]), quote(group=["BETA"])]]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "costs"):
                plan.validate(stated(costs=bad))

    def test_variant_count_and_selection_require_consistent_exact_types(self):
        for bad in [outside(1, True), outside(2, 1), outside(True, False), outside(-1, False), outside(2, None)]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "attempts_elsewhere"):
                plan.validate(stated(attempts_elsewhere=bad))
        for bad in [step(0), step(2, "false"), step(1, True), step(-1, False), step(2.5), step(True, False),
                    step(result_seen=False), {**LOG[0], "kept_best": False}, {**LOG[0], "variants_tried": 4}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError) as caught:
                readiness._checked_entries([bad])
            self.assertEqual(described(caught.exception)["code"], "log_invalid")

    def test_normalized_event_amount_is_exactly_one_round_trip(self):
        order, rows, result = checks_support.events(37)
        for rate in [quote("7.5", "one_side"), quote("0.15", unit="percent"), quote("0.0015", unit="fraction"), quote("0.15", unit="study_unit")]:
            order["approved"]["evidence_plan"] = stated(costs=[rate])
            checks.require_reconciled(order, rows, result)
        for bad in [quote("15", "one_side"), quote("15.01"), quote("0.15", unit="fraction")]:
            order["approved"]["evidence_plan"] = stated(costs=[bad])
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                checks.require_reconciled(order, rows, result)

    def test_no_trading_costs_for_ranking_and_no_unknown_units(self):
        order, rows, result = checks_support.panel("prediction", 37, periods=12)
        order["approved"]["evidence_plan"] = stated(study_type="prediction", costs=[quote()])
        with self.assertRaises(ValueError):
            checks.require_reconciled(order, rows, result)
        order, rows, result = checks_support.events(37, unit="arbitrary points")
        order["approved"]["evidence_plan"] = stated(costs=[quote()])
        with self.assertRaises(ValueError):
            checks.require_reconciled(order, rows, result)


class Amounts(unittest.TestCase):
    def test_fee_evidence_reproduces_the_stressed_result(self):
        from kit import objections
        fee = Decimal("0.12345678901234567")
        for event, (order, rows, result) in (
            (True, checks_support.events(1, cost=str(fee))),
            (False, checks_support.panel("portfolio", 5, ic=0.2, trade="0.001")),
        ):
            if not event:
                result["cost_mean"] = str(fee)
            for factor in map(Decimal, ("1.1", "1.5", "2", "3")):
                for delta in map(Decimal, ("1e-19", "0", "-1e-19")):
                    net = (factor - 1) * fee + delta
                    case = dict(result, mean_excess_change=str(net + fee if event else net))
                    reply = objections.run_check(order, rows, case, {"kind": "multiply_costs", "factor": float(factor)})
                    with self.subTest(event=event, factor=factor, delta=delta):
                        shown = {key: Decimal(str(value)) for key, value in reply["evidence"].items()}
                        recalculated = shown["mean"] - (factor - 1) * shown["cost"]
                        self.assertEqual((shown["mean"], shown["cost"]), (net, fee))
                        self.assertEqual((recalculated, shown["mean_with_factor"]), (delta, delta))
                        self.assertEqual(reply["outcome"], "upheld" if delta <= 0 else "rejected")
        # The reduced denominator can be far shorter than the exact decimal.
        from fractions import Fraction
        tiny = Fraction(1, 2**100)
        self.assertEqual(Fraction(str(checks.evidence_number(tiny, operand=True))), tiny)

    def test_fee_stress_preserves_tiny_gains_losses_and_exact_ties(self):
        from kit import objections
        for event, (order, rows, result) in (
            (True, checks_support.events(1, cost="0.2")),
            (False, checks_support.panel("portfolio", 5, ic=0.2, trade="0.001")),
        ):
            cost = Decimal("0.2" if event else str(result["cost_mean"]))
            for delta in map(Decimal, ("1e-19", "0", "-1e-19")):
                shifted = dict(result, mean_excess_change=str(cost * (2 if event else 1) + delta))
                warnings = [f for f in checks._costs(order, rows, shifted, {}) if f["code"] == "edge_dies_at_double_cost"]
                challenged = objections.run_check(order, rows, shifted, {"kind": "multiply_costs", "factor": 2})
                with self.subTest(event=event, delta=delta, route="warning"):
                    self.assertEqual(bool(warnings), delta <= 0)
                    if warnings:
                        self.assertEqual(Decimal(str(warnings[0]["evidence"]["net_mean_at_double_cost"])), delta)
                with self.subTest(event=event, delta=delta, route="review"):
                    self.assertEqual(challenged["outcome"], "upheld" if delta <= 0 else "rejected")
                    self.assertEqual(Decimal(str(challenged["evidence"]["mean_with_factor"])), delta)

    def test_annual_charges_require_the_methods_period_count(self):
        order, rows, result = portfolio(lambda _: "0.0005", lambda _: "0.0001")
        order["approved"]["evidence_plan"] = stated(study_type="portfolio", costs=[quote("10"), quote("12", "per_year")])
        checks.require_reconciled(order, rows, result)
        for count in [None, True, 0, 4]:
            order["analysis_method"]["periods_per_year"] = count
            with self.subTest(count=count), self.assertRaises(ValueError):
                checks.require_reconciled(order, rows, result)

    def test_only_short_positions_owe_the_borrow_charge(self):
        order, rows, _ = portfolio(lambda _: "0.0005", lambda _: "0.0001", rule={"kind": "long_short", "per_side": 2})
        for row in rows:
            row["score"] = row["instrument"][1:]
            row["hold_cost"] = "0.0001" if row["instrument"] in ("M01", "M02") else "0"
        rates = [quote("10"), quote("1", "per_period", group="short")]
        order["approved"]["evidence_plan"] = stated(study_type="portfolio", costs=rates)
        result = checks_support.panel_result(order, rows)
        checks.require_reconciled(order, rows, result)
        rates[1]["group"] = "long"
        with self.assertRaises(ValueError):
            checks.require_reconciled(order, rows, result)

    def test_a_reversal_must_pay_to_exit_the_old_side_too(self):
        order, rows, _ = portfolio(lambda _: "0.0005", rule={"kind": "long_short", "per_side": 1})
        first = rows[0]["exit_date"]
        for row in rows:
            buy = row["instrument"] == ("M08" if row["exit_date"] == first else "M01")
            row["score"] = str(int(row["instrument"][1:]) * (1 if row["exit_date"] == first else -1))
            row["trade_cost"] = "0.0005" if buy else "0.0004"
        rates = [quote("5", "one_side", group="long"), quote("4", "one_side", group="short")]
        order["approved"]["evidence_plan"] = stated(study_type="portfolio", costs=rates)
        with self.assertRaises(ValueError):
            checks.require_reconciled(order, rows, checks_support.panel_result(order, rows))

    def test_portfolio_checks_each_instrument_and_converts_the_annual_charge(self):
        one, two = [f"M{i:02}" for i in range(1, 5)], [f"M{i:02}" for i in range(5, 9)]
        order, rows, result = portfolio(lambda name: "0.0002" if name in one else "0.0009", lambda name: "0.001")
        rates = [quote("4", group=one), quote("9", "one_side", group=two), quote("1.2", "per_year", "percent")]
        order["approved"]["evidence_plan"] = stated(study_type="portfolio", costs=rates)
        checks.require_reconciled(order, rows, result)
        # A swapped schedule, omitted group, undeclared deduction or missing annual divisor must fail.
        for wrong in [[{**rates[0], "group": two}, {**rates[1], "group": one}, rates[2]], rates[1:], rates[:-1], rates[:2]+[quote("1.2", "per_period", "percent")]]:
            order["approved"]["evidence_plan"]["costs"] = wrong
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                checks.require_reconciled(order, rows, result)

    def test_missing_payment_and_reversed_amount_are_detected_without_sentences(self):
        order, rows, result = portfolio(lambda name: "0.0005")
        order["approved"]["evidence_plan"] = stated(study_type="portfolio", costs=[quote("5", "one_side")])
        checks.require_reconciled(order, rows, result)
        _, name, *_ = checks._trades(order, rows)["trade_cost"][0]
        for value in ("0", "0.00051"):
            changed = [{**row, "trade_cost": value} if row["instrument"] == name else row for row in rows]
            new = checks_support.panel_result(order, changed)
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as caught:
                    checks.require_reconciled(order, changed, new)
                self.assertEqual(described(caught.exception)["code"], "costs_missing" if value == "0" else "costs_wrong")
                blockers = [f["code"] for f in checks._costs(order, changed, new, {}) if f["severity"] == "blocker"]
                self.assertIn(described(caught.exception)["code"], blockers)
        for wrong in ({"cost_mean": "0"}, {"mean_excess_change": "9"}, {"by_event": {**result["by_event"], next(iter(result["by_event"])): "1"}}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                checks.require_reconciled(order, rows, {**result, **wrong})

    def test_no_charge_is_owed_for_an_untraded_row(self):
        order, rows, _ = portfolio(lambda name: "0.0005", rule={"kind": "long_only", "count": 1})
        for row in rows:
            row["score"] = "1" if row["instrument"] == "M01" else "0"
            if row["instrument"] != "M01":
                row["trade_cost"] = "0"
        order["approved"]["evidence_plan"] = stated(study_type="portfolio", costs=[quote("5", "one_side", group=["M01"])])
        checks.require_reconciled(order, rows, checks_support.panel_result(order, rows))


class Decisions(Road):
    def test_portfolio_meets_the_schedule_on_both_sides_of_the_split(self):
        _, rows, _ = study_of("portfolio")
        rows = [{**row, "trade_cost": "0.0005"} for row in rows]
        run_id = self.trained("portfolio", rows=rows, plan={"costs": [quote("10")]})
        self.told(cost_basis=None)
        agree(self.state, run_id)
        found = self.check()
        self.assertTrue(found["ready"], found["blockers"])
        self.assertTrue(self.open_it())

    def test_an_omitted_payment_in_training_stops_the_study_even_for_estimation(self):
        _, rows, _ = study_of("portfolio")
        rows = [{**row, "trade_cost": "0" if row["exit_date"] == rows[0]["exit_date"] else "0.0005"} for row in rows]
        done = self.approved("portfolio", plan={"costs": [quote("10")], "claim": "estimate"})
        order = self.op("order", parent=done["run_id"])
        self.register("one", rows, asset_class="equities")
        self.op("split-dataset", dataset_id="one", training_through=CUTOFFS["portfolio"], date_column=ENDS["portfolio"])
        result = self.op("study", parent=order["run_id"], dataset_id="one", fails="charge is missing")
        self.assertEqual(result["output"]["code"], "costs_missing")
        self.assertNotIn("mean_excess_change", result["output"])

    def test_an_omitted_payment_on_later_rows_is_found_while_the_holdout_is_still_closed(self):
        _, rows, _ = study_of("portfolio")
        rows = [{**row, "trade_cost": "0" if row["exit_date"] > CUTOFFS["portfolio"] else "0.0005"} for row in rows]
        self.trained("portfolio", rows=rows, plan={"costs": [quote("10")], "claim": "estimate"})
        self.told(cost_basis=None)
        found = self.check()
        self.assertIn("costs_missing", self.codes(found))
        self.assertFalse(found["ready"])

    def test_both_screens_record_the_costs_and_selection_then_the_holdout_runs(self):
        run_id = self.trained(plan={"costs": [quote()], "attempts_elsewhere": outside(5, True)})
        brief = self.at.draft["output"]["brief"]
        first = plan.markdown(brief["evidence_plan"], brief)
        self.told(entries=[step()], cost_basis=None)
        agree(self.state, run_id)
        found = self.check()
        self.assertTrue(found["ready"], found["blockers"])
        self.assertEqual(found["power"]["tries"], 6)
        self.assertEqual(found["logged_variants"], [{"step": 1, "variants_tried": 5, "kept_best": True}])
        for shown in (first, found["screen"]):
            self.assertIn("15 bps", shown)
            self.assertIn("Synthetic quote A", shown)
            self.assertIn("kept the best", shown.lower())
            self.assertIn("5", shown)
        self.assertFalse(any(item["evidence"].get("missing") == "cost_basis" for item in found["warnings"]))
        self.assertTrue(self.open_it())

    def test_bad_rate_is_refused_before_training(self):
        base, rows, _ = study_of("event")
        request = whole("event", base, rows, plan={"costs": [quote("15", "one_side")]})
        self.op("framing", request=request, operation_id="bad-rate", topic="equity-events", fails="costs:")

    def test_same_label_cannot_merge_grids_or_hide_a_selection(self):
        self.trained(plan={"attempts_elsewhere": outside(5, False)})
        self.told(entries=[step(3, True, design="A"), step(3, False, design="A", what="A separate run")])
        findings = [item for item in self.check()["blockers"] if item["code"] == "unreported_attempts"]
        self.assertTrue(any(item["evidence"].get("shown", {}).get("log") == 6 for item in findings))
        self.assertTrue(any("best" in item["statement"] for item in findings))

    def test_no_result_seen_cannot_hide_the_size_of_a_grid(self):
        self.trained(plan={"attempts_elsewhere": outside(4, False)})
        self.told(entries=[step(5, False, result_seen=False)])
        found = self.check()
        self.assertIn("unreported_attempts", self.codes(found))
        self.assertGreaterEqual(found["power"]["tries"], 6)

    def test_a_later_attachment_cannot_silently_lower_the_count(self):
        self.trained(plan={"attempts_elsewhere": outside(4, True)})
        self.told(entries=[step()])
        self.told(entries=[step()])  # A retry is one observation of the same log, not another five runs.
        for changed in (step(3), step(5, False), {**LOG[0], "what": step()["what"]}):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.told(entries=[changed])
        entry = next(item for item in self.check()["blockers"] if item["code"] == "unreported_attempts")
        self.assertEqual(entry["evidence"]["shown"]["log"], 5)

    def test_registered_financial_outcome_wins_over_the_words_of_a_signal(self):
        base, rows, _ = study_of("event")
        path = self.root / "rows.csv"
        path.write_bytes(csv_bytes(rows))
        meta = {"dataset_id": "signal", "source": "Invented events", "version": "1", "asset_class": "equities",
                "date_column": "date", "by": "A tester", "request": "An invented comparison"}
        with patch.dict(os.environ, {"JARVIS_IMPORT_DIR": str(self.root)}):
            register.register(path, meta, state=self.state)
        listing = next(one for one in self.op("list-datasets")["datasets"] if one["dataset_id"] == "signal")
        dataset = {k: listing[k] for k in ("dataset_id", "asset_class", "sha256")}
        request = whole("event", base, rows, plan={"dataset": dataset, "costs": [quote()]},
                        question="Do patients visit more after a storm and do the corresponding stocks move?", universe="Hospital visitors", population="Patients")
        draft = self.op("framing", request=request, operation_id="signal", topic="equity-events")
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="Test")
        order = self.op("order", parent=approved["run_id"])
        self.op("split-dataset", dataset_id="signal", training_through=CUTOFFS["event"], date_column=ENDS["event"])
        self.op("study", parent=order["run_id"], dataset_id="unknown", fails="dataset|Dataset")
        self.op("study", parent=order["run_id"], dataset_id="signal")

    def test_registration_must_be_present_unchanged_and_in_the_topic(self):
        base, rows, _ = study_of("event")
        self.register("one", rows, asset_class="equities")
        good = {"dataset_id": "one", "asset_class": "equities", "sha256": self.entries["one"]["sha256"]}
        for i, change in enumerate(({"asset_class": "listed-options"}, {"sha256": "0"*64}, {"dataset_id": "unregistered"})):
            request = whole("event", base, rows, plan={"dataset": {**good, **change}})
            self.op("framing", request=request, operation_id=f"mislabel-{i}", topic="equity-events", fails="dataset|Dataset")
        self.register("two", rows, asset_class="listed-options")
        request = whole("event", base, rows, plan={"dataset": {**good, "asset_class": "listed-options", "dataset_id": "two"}})
        self.op("framing", request=request, operation_id="off-market", topic="equity-events", fails="market|registered")

    def test_relabelling_does_not_change_what_the_person_approved(self):
        _, rows, _ = study_of("event")
        self.register("one", rows, asset_class="equities")
        dataset = {"dataset_id": "one", "asset_class": "equities", "sha256": self.entries["one"]["sha256"]}
        self.trained(plan={"dataset": dataset})
        self.told()
        self.register("one", rows, asset_class="listed-options")
        self.assertIn("dataset_mismatch", self.codes(self.check()))

    def test_same_bytes_with_a_different_name_need_their_own_approval(self):
        _, rows, _ = study_of("event")
        self.register("one", rows, asset_class="equities")
        self.register("two", rows, asset_class="equities")
        dataset = {"dataset_id": "one", "asset_class": "equities", "sha256": self.entries["one"]["sha256"]}
        done = self.approved(plan={"dataset": dataset})
        order = self.op("order", parent=done["run_id"])
        self.op("split-dataset", dataset_id="two", training_through=CUTOFFS["event"], date_column=ENDS["event"])
        self.op("study", parent=order["run_id"], dataset_id="two", fails="does not match")

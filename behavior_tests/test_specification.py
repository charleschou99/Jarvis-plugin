"""The typed specification: what it refuses, what it blocks, which rows it lets through and what it records.

The rows of the required example are worked out by hand in EXPECTED, not taken from the product.
"""
import copy
import json
from decimal import Decimal
from pathlib import Path
import sqlite3
from unittest.mock import patch

import blind_reference
from daily import feasibility
from evidence_support import before_grades, estimate, identified
from kit import blind, datasets, engine, interpretations, outcomes, profiles, specification, study, views
from kit.store import digest, encode, read
from spec_support import A, B, C, CUTOFF, LATER, Pipeline, ROOT, event, example, request_for, stated
import review_http
import unspecified_hashes

# before, after, control -> change = after - before, excess = change - control
EXPECTED = [
    {"row": 1, "id": "A", "included": True, "change": "3", "comparator": "1", "excess": "2", "weight": "1", "contribution": "2", "group": "first"},
    {"row": 2, "id": "B", "included": True, "change": "-1", "comparator": "1", "excess": "-2", "weight": "1", "contribution": "-2", "group": "second"},
    {"row": 3, "id": "C", "included": False, "clause": "eligibility", "rule": 1, "reason": "Not an index member on the event date."},
]


def changed(clause, **fields):
    """The example specification with one clause replaced."""
    return {**example(), clause: fields}


class RequiredExample(Pipeline):
    def test_the_excluded_event_and_the_exact_contributions(self):
        output = self.study([A, B, C], example())["output"]
        self.assertEqual((output["n"], output["mean_excess_change"], output["by_event"]), (2, "0", {"A": "2", "B": "-2"}))
        rows = output["specification"]["trace"]["rows"]
        self.assertEqual([{key: value for key, value in row.items() if key != "values"} for row in rows], EXPECTED)
        self.assertEqual(rows[0]["values"], {"iv_before": "1", "iv_after": "4", "control_iv_change": "1", "cohort": "first", "member": "yes"})
        self.assertEqual(rows[2]["values"]["member"], "no")
        self.assertIn("The specification left out 1 of 3 rows. Eligibility rule 1: Not an index member on the event date.", output["limitations"])

    def test_changing_only_a_moves_only_a(self):
        output = self.study([{**A, "iv_after": "6"}, B, C], example())["output"]
        self.assertEqual((output["mean_excess_change"], output["by_event"]), ("1", {"A": "4", "B": "-2"}))

    def test_without_the_rule_the_third_event_moves_the_mean(self):
        """The control: the exclusion above is what keeps the mean at 0."""
        output = self.study([A, B, C], example(eligible=False))["output"]
        self.assertEqual((output["n"], output["mean_excess_change"]), (3, "3"))


class Trace(Pipeline):
    def test_contributions_add_up_exactly_when_the_mean_does_not_end(self):
        output = self.study([event("A", "0.1", "0.4", 0), event("B", 0, "0.7", 0), event("D", 0, "1", 0)], example())["output"]
        trace = output["specification"]["trace"]
        total = sum(Decimal(row["contribution"]) for row in trace["rows"])
        self.assertEqual((total, trace["totals"]["contribution_sum"], trace["totals"]["weight_sum"]), (Decimal("2.0"), "2.0", "3"))
        self.assertEqual(output["mean_excess_change"], str(total / 3))
        self.assertEqual(trace["totals"]["value"], output["mean_excess_change"])

    def test_recall_recomputes_the_trace(self):
        run = self.study([A, B, C], example())["run_id"]
        self.assertEqual(outcomes.findings(self.state, run_id=run)[0]["evidence_status"], "verified")
        db = sqlite3.connect(self.state / "journal.sqlite3")
        with db:
            stored = json.loads(db.execute("SELECT output FROM runs WHERE id=?", (run,)).fetchone()[0])
            stored["specification"]["trace"]["rows"][2]["reason"] = "Some other reason"
            db.execute("UPDATE runs SET output=? WHERE id=?", (encode(stored), run))
        db.close()
        self.assertEqual(outcomes.findings(self.state, run_id=run)[0]["evidence_status"], "mismatch")

    def test_a_long_trace_is_stored_as_a_digest_and_rebuilt(self):
        rows = [event(f"e{i}", i % 7, i % 5, "0.5", member="no" if i % 10 == 0 else "yes") for i in range(specification.TRACE_LIMIT + 1)]
        result = self.study(rows, example())
        trace = result["output"]["specification"]["trace"]
        self.assertNotIn("rows", trace)
        self.assertEqual((trace["rows_stored"], trace["row_count"]), (False, 101))
        rebuilt = blind.row_trace(self.state, result["run_id"])
        self.assertEqual((digest(rebuilt["rows"]), len(rebuilt["rows"])), (trace["rows_sha256"], 101))
        self.assertEqual(sum(not row["included"] for row in rebuilt["rows"]), 11)
        self.assertEqual(outcomes.findings(self.state, run_id=result["run_id"])[0]["evidence_status"], "verified")

    def test_no_holdout_row_reaches_a_training_trace_or_packet(self):
        training = self.study(identified([A, B, C, LATER]), example(), evidence_plan=estimate())
        order = outcomes.findings(self.state, run_id=training["run_id"])[0]["order_run_id"]
        for shown in (training, blind.packet(self.state, training["run_id"]), blind.row_trace(self.state, training["run_id"])):
            self.assertNotIn(LATER["event_id"], encode(shown))
        self.op("study", parent=order, dataset_id="one", partition="holdout", fails="Freeze")
        self.freeze(training["run_id"])
        holdout = self.op("study", parent=order, dataset_id="one", partition="holdout")
        self.assertEqual([row["id"] for row in holdout["output"]["specification"]["trace"]["rows"]], [LATER["event_id"]])

    def test_the_result_is_withheld_when_the_method_does_something_else(self):
        """The clause table describes the method. The numbers have to confirm it."""
        real = study._load_recipe

        def flipped(*args):
            recipe = real(*args)
            evaluate = recipe.evaluate

            def wrong(order, rows):
                result = evaluate(order, rows)
                return {**result, "by_event": {key: str(-Decimal(value)) for key, value in result["by_event"].items()}}
            recipe.evaluate = wrong
            return recipe
        with patch.object(study, "_load_recipe", flipped):
            self.study([A, B], example(), fails="differs from the approved specification in its contributions")


class Approval(Pipeline):
    def test_records_without_a_specification_keep_their_hashes(self):
        """The fixture was written by the plugin before specifications existed."""
        self.assertEqual(unspecified_hashes.collect(ROOT), read(ROOT / "tests/fixtures/unspecified-hashes.json"))

    def test_the_specification_is_in_the_approved_brief_and_the_order(self):
        order = self.order(request_for(example()))["output"]
        self.assertEqual(order["approved"]["specification"], example())
        self.assertEqual(order["specification"], example())
        self.assertEqual(order["brief_sha256"], digest(order["approved"]))
        without = {key: value for key, value in order["approved"].items() if key != "specification"}
        self.assertNotEqual(digest(without), order["brief_sha256"])

    def test_a_changed_clause_needs_a_new_approval(self):
        draft = self.op("framing", request=request_for(example()), operation_id="one", topic="index-options")
        first = draft["output"]
        looser = copy.deepcopy(example())
        looser["tolerance"]["total"] = "5"
        profiles.revise_profile(self.state, first["profile_id"], {"specification": looser}, 1, "loosen")
        second = self.op("framing", profile=first["profile_id"], revision=2, operation_id="two")
        self.assertNotEqual(first["brief_sha256"], second["output"]["brief_sha256"])
        self.assertEqual(second["output"]["brief"]["specification"]["tolerance"]["total"], "5")
        self.op("approve", parent=second["run_id"], hash=first["brief_sha256"], reviewer="TEST ONLY", fails="approval hash differs")

    def test_a_person_can_read_every_clause(self):
        brief = self.op("framing", request=request_for(example()), operation_id="one", topic="index-options")["output"]["brief"]
        data = {"request": {"brief": brief, "draft_id": "0" * 32, "brief_sha256": digest(brief), "readiness": "review"}, "prior_request": None,
                "status": "pending", "feedback": None}
        page = review_http.review_page(data, "token", encode, "Reviewer").split("<details>")[0]
        for text in (page, specification.markdown(brief["specification"])):
            for label, sentence in specification.lines(brief["specification"]):
                self.assertIn(label, text)
                self.assertIn(sentence, text)
        self.assertIn("Keep a row only if every rule holds: member equals yes (Not an index member on the event date.)", page)


class Refusals(Pipeline):
    def test_unknown_clauses_and_values(self):
        for name, value, message in (
                ("unknown clause", {**example(), "sizing": {"kind": "equal"}}, "Unknown specification clause: sizing"),
                ("missing clause", {key: value for key, value in example().items() if key != "costs"}, "does not state: costs"),
                ("unknown kind", changed("weights", kind="by_mood"), "Unknown kind for the specification clause weights"),
                ("no kind", {**example(), "weights": "equal"}, "Unknown kind"),
                ("unknown field", changed("weights", kind="equal", cap="1"), "weights \\(equal\\) takes"),
                ("missing field", changed("units", kind="unit"), "units \\(unit\\) takes"),
                ("no reason", changed("exclusions", kind="not_applicable"), "exclusions \\(not_applicable\\) takes: reason"),
                ("blank reason", changed("exclusions", kind="judgement", reason=" "), "invalid reason"),
                ("cost with no reason", changed("costs", kind="not_applied"), "costs \\(not_applied\\) takes"),
                ("negative tolerance", changed("tolerance", kind="absolute", per_event="-1", total="0"), "invalid per_event"),
                ("number tolerance", changed("tolerance", kind="absolute", per_event=0, total="0"), "invalid per_event"),
                ("bad date", changed("splits", kind="chronological", column="date", training_through="January"), "invalid training_through"),
                ("unknown operator", changed("eligibility", kind="rows", rules=[{"column": "x", "op": "like", "value": "y", "reason": "r"}]), "invalid rules"),
                ("rule with no reason", changed("eligibility", kind="rows", rules=[{"column": "x", "op": "equals", "value": "y"}]), "invalid rules"),
                ("number operator with text", changed("eligibility", kind="rows", rules=[{"column": "x", "op": "above", "value": "y", "reason": "r"}]), "invalid rules"),
                ("two right sides", changed("eligibility", kind="rows", rules=[{"column": "x", "op": "above", "value": "1", "value_column": "z", "reason": "r"}]), "invalid rules"),
                ("no rules", changed("exclusions", kind="rows", rules=[]), "invalid rules"),
                ("text threshold", changed("signal", kind="threshold", rule={"column": "x", "op": "equals", "value": "y", "reason": "r"}), "invalid rule")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, message):
                profiles.settings({"specification": value})
        profiles.settings({"specification": example()})

    def test_its_ideas_must_be_about_markets(self):
        for clause, value in (("mechanism", {"kind": "statement", "text": "The new ward diet lowers the blood pressure of patients."}),
                              ("falsifier", {"kind": "statement", "text": "Patients on the diet have the same blood pressure."}),
                              ("assumptions", {"kind": "list", "items": ["Patients keep to the diet."]})):
            with self.subTest(clause=clause), self.assertRaisesRegex(ValueError, "The specification measures or studies something outside"):
                engine.operate(self.state, "framing", request=request_for({**example(), clause: value}), topic="index-options", operation_id=clause)

    def test_a_topic_cannot_supply_one(self):
        with self.assertRaisesRegex(ValueError, "its own idea profile"):
            profiles.create_topic(self.state, "mine", "Listed stocks", "US equities", defaults={"specification": example()}, market=["equities"])


class Tolerance(Pipeline):
    """A tolerance that could not tell a result as planned from one that fails is refused before anybody approves it."""

    def framed(self, total, *, limit=None, effect=None, fails=None):
        spec = {**example(), "tolerance": {"kind": "absolute", "per_event": "0", "total": total}}
        changes = {}
        if limit is not None:
            changes["validation_criteria"] = {"min_sample_size": 2, "mean_excess_above": limit}
            spec["acceptance"] = {"kind": "mean_above", "value": limit, "min_sample_size": 2}
        if effect is not None:
            changes["evidence_plan"] = stated(expected_effect=effect, variability="0.5", expected_observations=8)
        self.state = self.root / f"{total}-{limit}-{effect}"  # The same idea every time, so each needs a journal of its own.
        done = self.op("framing", request=request_for(spec, **changes), operation_id="one", topic="index-options", fails=fails)
        if fails:
            self.assertEqual(done["output"]["code"], "tolerance_too_wide")
            self.assertIn("State a tolerance that only covers rounding", done["output"]["error"])
        return done

    def test_the_planned_effect_against_the_limit(self):
        self.framed("0.5", limit="0.5", effect="1.0", fails="The plan expects 1.0 and the criteria ask for more than 0.5, so a calculation that finds the planned effect would agree with one that does not meet")
        self.framed("0.499", limit="0.5", effect="1.0")

    def test_the_planned_effect_against_nothing(self):
        for limit in (None, "0", "-1"):
            with self.subTest(limit):
                self.framed("1", limit=limit, effect="1.0", fails="would agree with one that finds nothing")
                self.framed("0.99", limit=limit, effect="1.0")

    def test_only_the_limit_is_known(self):
        self.framed("0.5", limit="0.5", fails="a calculation that just meets them would agree with one that finds nothing")
        self.framed("0.4", limit="0.5")
        self.framed("5", limit="0")  # Nothing says how large the effect may be. The gate looks at the result.

    def test_a_brief_that_was_approved_before_keeps_its_order(self):
        with patch.object(specification, "too_wide", return_value=None):
            order = self.order(request_for({**example(), "tolerance": {"kind": "absolute", "per_event": "0", "total": "3"}}, evidence_plan=stated(expected_effect="1.0", variability="0.5", expected_observations=8)))
        self.register("one", [A, B, LATER])
        self.split("one")
        self.op("study", parent=order["run_id"], dataset_id="one")


class Mapping(Pipeline):
    def test_a_conflicting_clause_blocks_the_order_and_names_both_values(self):
        outcome, comparator = example()["outcome"], example()["comparator"]
        criteria = {"validation_criteria": {"min_sample_size": 2, "mean_excess_above": "0.5"}}
        cases = (
            ("direction", {"kind": "before_minus_after", "expected": "increase"}, "Before minus after", "After minus before", {}),
            ("direction", {"kind": "after_minus_before", "expected": "decrease"}, "expected to decrease", "only a mean above", criteria),
            ("comparator", {**comparator, "operation": "add"}, "Add the matched", "Subtract the matched", {}),
            ("comparator", {"kind": "zero"}, "fixed zero", "Subtract the matched", {}),
            ("comparator", {**comparator, "column": "peer_change"}, "peer_change", "control_iv_change", {}),
            ("weights", {"kind": "column", "column": "size"}, "Weights from column size", "same weight", {}),
            ("weights", {"kind": "judgement", "reason": "Unclear."}, "Left to judgement. Unclear.", "same weight", {}),
            ("aggregation", {"kind": "median", "by": "cohort"}, "Median", "Arithmetic mean", {}),
            ("aggregation", {"kind": "arithmetic_mean", "by": "sector"}, "by column sector", "by column cohort", {}),
            ("units", {"kind": "unit", "unit": "IV points"}, "IV points", "percentage points", {}),
            ("outcome", {**outcome, "after": "iv_after_5d"}, "iv_after_5d", "to column iv_after", {}),
            ("outcome", {**outcome, "measure": "realized volatility"}, "realized volatility", "one-month ATM", {}),
            ("entry_exit", {"kind": "observation_pair", "entry": "iv_before", "exit": "iv_close", "horizon": "h"}, "iv_close", "leave at column iv_after", {}),
            ("identity", {"kind": "unique_column", "column": "ticker"}, "ticker", "event_id", {}),
            ("costs", {"kind": "deduct_per_event", "amount": "0.3"}, "Deduct 0.3", "No cost is deducted", {}),
            ("costs", {"kind": "not_applicable", "reason": "None."}, "Not applicable. None.", "No cost is deducted", {}),
            ("stopping", {"kind": "sequential", "rule": "after ten wins"}, "after ten wins", "once", {}),
            ("acceptance", {"kind": "mean_above", "value": "0.5", "min_sample_size": 2}, "strictly above 0.5", "no validation_criteria", {}),
            ("acceptance", {"kind": "mean_at_least", "value": "0.5", "min_sample_size": 2}, "at least 0.5", "strictly above 0.5", criteria),
            ("acceptance", {"kind": "mean_above", "value": "0.4", "min_sample_size": 2}, "above 0.4", "above 0.5", criteria),
        )
        for number, (clause, value, stated, applied, more) in enumerate(cases):
            with self.subTest(clause=clause, value=value):
                self.state = self.root / f"case-{number}"
                spec = {**example(), clause: value}
                if more and clause != "acceptance":
                    spec["acceptance"] = {"kind": "mean_above", "value": "0.5", "min_sample_size": 2}
                message = self.order(request_for(spec, **more), fails=f"{clause}: the specification says")["output"]["error"]
                self.assertEqual(message.count("the specification says"), 1, message)
                said, does = message.split("What would run:")
                self.assertIn(stated, said)
                self.assertIn(applied, does)

    def test_the_daily_agenda_calls_it_a_conflict_not_a_missing_method(self):
        draft = self.op("framing", request=request_for(changed("weights", kind="column", column="size")), operation_id="one", topic="index-options")
        summary = feasibility.summary(profiles.get_profile(self.state, draft["output"]["profile_id"]))
        self.assertEqual(summary["method_status"], "incompatible")
        self.assertIn("weights: the specification says", " ".join(summary["blockers"]))

    def test_every_clause_is_mapped_in_the_result(self):
        clauses = self.study([A, B], example())["output"]["specification"]["clauses"]
        self.assertEqual([item["clause"] for item in clauses], list(specification.CLAUSES))
        self.assertEqual({item["clause"] for item in clauses if item["status"] == "recorded"},
                         {"mechanism", "falsifier", "assumptions", "exclusions", "acceptance"})

    def test_a_method_without_a_mapping_is_blocked(self):
        method = read(ROOT / "recipes/daily-range-gap.json")
        request = {**read(ROOT / "examples/range-gap-request.json"), "analysis_method": method, "specification": example()}
        draft = self.op("framing", request=request, operation_id="gap", topic="equity-events")
        self.assertIn("no clause mapping for the method daily_range_gap", draft["output"]["execution_readiness"])
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
        self.op("order", parent=approved["run_id"], fails="no clause mapping")

    def test_a_different_split_is_blocked_at_the_run(self):
        self.register("one", [A, B, LATER, {**LATER, "event_id": "Z", "date": "2025-03-03"}])
        order = self.order(request_for(example()))
        self.split("one", "2025-02-28")
        self.op("study", parent=order["run_id"], dataset_id="one", fails=f"splits.*through {CUTOFF} by column date.*through 2025-02-28 by column date")

    def test_a_split_on_another_date_column_is_blocked(self):
        self.register("one", [{**row, "known": row["date"]} for row in (A, B, LATER)])
        order = self.order(request_for(example()))
        self.op("split-dataset", dataset_id="one", training_through=CUTOFF, date_column="known")
        self.op("study", parent=order["run_id"], dataset_id="one", fails="by column date.*by column known")

    def test_a_ledger_has_no_clause(self):
        spec = {**example(), "splits": {"kind": "chronological", "column": "date", "training_through": datasets.DEMO_CUTOFF}, "eligibility": example(False)["eligibility"]}
        order = self.order(request_for(spec, pnl_currency="USD"))
        names = {"dataset_id": "synthetic-index-events", "ledger_dataset_id": "synthetic-ledger", "marks_dataset_id": "synthetic-marks"}
        for name in names.values():
            self.split(name, datasets.DEMO_CUTOFF)
        self.op("study", parent=order["run_id"], **names, fails="No clause covers a P&L ledger")


class RowRules(Pipeline):
    def test_every_operator(self):
        cells = {"n": "2", "same": "2.0", "day": "2025-01-02", "word": "x", "none": ""}
        for op, column, value, met in (
                ("above", "n", "1.9", True), ("above", "n", "2.0", False), ("at_least", "n", "2.0", True), ("below", "n", "2.0", False),
                ("at_most", "n", "2.0", True), ("after", "day", "2025-01-02", False), ("on_or_after", "day", "2025-01-02", True),
                ("before", "day", "2025-01-02", False), ("on_or_before", "day", "2025-01-02", True), ("equals", "word", "x", True),
                ("not_equals", "word", "x", False), ("in", "word", ["x", "y"], True), ("not_in", "word", ["x"], False),
                ("is_blank", "none", None, True), ("is_present", "none", None, False)):
            rule = {"column": column, "op": op, "reason": "r", **({} if value is None else {"value": value})}
            with self.subTest(op):
                self.assertTrue(specification._rule(rule))
                self.assertIs(specification._holds(rule, cells, "eligibility", 1), met)
                self.assertIs(blind_reference._met(rule, cells), met)
        self.assertTrue(specification._holds({"column": "n", "op": "at_most", "value_column": "same", "reason": "r"}, cells, "eligibility", 1))

    def test_a_row_that_cannot_be_decided_stops_the_study(self):
        self.study([A, {**B, "member": ""}], example(), fails="eligibility cannot be decided for row 2: column member is blank")

    def test_a_missing_column_stops_the_study(self):
        rows = [{key: value for key, value in row.items() if key != "member"} for row in (A, B, LATER)]
        self.study(rows, example(), fails="eligibility needs the column member")

    def test_an_event_nobody_knew_yet_stops_the_study(self):
        spec = changed("timestamps", kind="session_date", column="date", meaning="announcement", available_by="known")
        rows = [{**A, "known": "2025-01-02"}, {**B, "known": "2025-01-03"}, {**LATER, "known": LATER["date"]}]
        self.study(rows, spec, fails="timestamps fails for row 2")

    def test_times_with_an_offset_work_from_the_brief_to_the_second_calculation(self):
        """Two times are compared by their moment. A date and a time are compared by the calendar day, and the same day is not later."""
        spec = {**changed("timestamps", kind="session_date", column="announced", meaning="announcement", available_by="known"),
                "exclusions": {"kind": "rows", "rules": [{"column": "known", "op": "after", "value_column": "announced", "reason": "Not known by then."},
                                                          {"column": "announced", "op": "before", "value": "2024-12-31", "reason": "Too old."}]}}
        def row(base, announced, known):
            return {**base, "announced": announced, "known": known}
        rows = [row(A, "2025-01-02T09:00:00-05:00", "2025-01-02T13:59:00+00:00"), row(B, "2025-01-02T09:00:00-05:00", "2025-01-02"),
                row({**B, "event_id": "D"}, "2025-01-02T09:00:00-05:00", "2025-01-02T14:01:00+00:00"), row({**B, "event_id": "E"}, "2024-12-30T23:00:00+00:00", "2024-12-30"),
                row({**B, "event_id": "F"}, "2025-01-02", "2025-01-02T23:00:00+00:00"), row(LATER, "2025-02-03T09:00:00+00:00", "2025-02-03")]
        run = self.study(rows, spec)
        self.assertEqual(sorted(run["output"]["by_event"]), ["A", "B", "F"])
        packet = blind.packet(self.state, run["run_id"])
        self.assertIn(*blind.TIMES, packet["instructions"])
        answer = blind_reference.answer(packet)
        self.assertEqual(blind.compare(self.state, answer)["blind_check"]["state"], "agreed")
        finding, = outcomes.findings(self.state, run_id=run["run_id"])
        self.assertEqual(finding["evidence_status"], "verified")

    def test_a_time_after_the_announcement_is_future_data(self):
        spec = changed("timestamps", kind="session_date", column="announced", meaning="announcement", available_by="known")
        rows = [{**A, "announced": "2025-01-02T09:00:00+00:00", "known": "2025-01-02T09:00:01+00:00"}, {**LATER, "announced": LATER["date"], "known": LATER["date"]}]
        self.assertEqual(self.study(rows, spec, fails="timestamps fails for row 1")["output"]["code"], "future_data")

    def test_what_is_no_time_is_named_as_that(self):
        spec = changed("timestamps", kind="session_date", column="announced", meaning="announcement")
        failed = self.study([{**A, "announced": "2 January"}, {**LATER, "announced": LATER["date"]}], spec, fails="column announced does not hold a date such as 2025-01-31, or a full time with its UTC offset")
        self.assertEqual(failed["output"]["code"], "time_invalid")

    def test_the_same_future_event_can_be_excluded_by_a_rule(self):
        spec = {**changed("timestamps", kind="session_date", column="date", meaning="announcement", available_by="known"),
                "exclusions": {"kind": "rows", "rules": [{"column": "known", "op": "after", "value_column": "date", "reason": "Not known on the day."}]}}
        rows = [{**A, "known": "2025-01-02"}, {**B, "known": "2025-01-03"}, {**LATER, "known": LATER["date"]}]
        run = self.study(rows, spec)
        output = run["output"]
        self.assertEqual(output["by_event"], {"A": "2"})
        self.assertEqual(output["specification"]["excluded"], {"exclusions rule 1: Not known on the day.": 1})
        self.assertEqual(blind.packet(self.state, run["run_id"])["instructions"], [*blind.INSTRUCTIONS, *blind.TABLE])  # No rule compares a time.

    def test_a_repeated_event_and_an_empty_sample(self):
        self.study([A, B, A], example(), fails="Row 3 repeats an event")
        self.state = self.root / "empty"
        self.study([C], example(), fails="leaves out every row")

    def test_the_signal_threshold_is_exact(self):
        spec = changed("signal", kind="threshold", rule={"column": "surprise", "op": "above", "value": "2", "reason": "No surprise."})
        rows = [{**A, "surprise": "2.01"}, {**B, "surprise": "2.00"}, {**LATER, "surprise": "9"}]
        output = self.study(rows, spec)["output"]
        self.assertEqual(output["by_event"], {"A": "2"})
        self.assertEqual(output["specification"]["trace"]["rows"][1]["clause"], "signal")


class WithoutSpecification(Pipeline):
    def test_it_still_runs_and_is_labelled_wherever_the_result_is_read(self):
        result = self.study([A, B, C])
        self.assertEqual((result["output"]["n"], result["output"]["mean_excess_change"]), (3, "3"))
        self.assertNotIn("specification", result["output"])
        run = result["run_id"]
        view = views.build_view(self.state, run_ids=[run])
        for name, shown in (("run", result), ("show", engine.operate(self.state, "show", run=run)),
                            ("recall", interpretations.recall(self.state, run_id=run)["findings"][0])):
            with self.subTest(name):
                self.assertEqual(shown["notice"], specification.LABEL)
        self.assertIn(specification.LABEL, view["text_fallback"])
        self.assertEqual(outcomes.findings(self.state, run_id=run)[0]["evidence_status"], "verified")

    def test_a_specified_result_has_no_such_label_and_its_view_counts_the_included_rows(self):
        result = self.study([A, B, C], example())
        self.assertNotIn("notice", result)
        text = views.build_view(self.state, run_ids=[result["run_id"]])["text_fallback"]
        self.assertNotIn(specification.LABEL, text)
        self.assertIn("| one | verified | 2 | 0 |", text)


class Promotion(Pipeline):
    CRITERIA = {"min_sample_size": 1, "mean_excess_above": "0.5"}

    def holdout(self, spec, plan=None):
        # Only events that can be shown to be new may be promoted, so these rows say which events they are. One observation has no range, so there are three.
        later = [LATER, *({**LATER, "event_id": f"L{number}", "date": f"2025-02-0{number}", "iv_after": str(78 + number)} for number in (4, 5))]
        plan = plan or stated(expected_effect="10", expected_observations=3)  # Three observations show only a very large effect.
        training = self.study(identified((A, B, *later)), spec, validation_criteria=self.CRITERIA, evidence_plan=plan)
        order = outcomes.findings(self.state, run_id=training["run_id"])[0]["order_run_id"]
        self.freeze(training["run_id"])
        return self.op("study", parent=order, dataset_id="one", partition="holdout")["run_id"]

    def validate(self, run, name="v"):
        found, = outcomes.findings(self.state, run_id=run)
        return interpretations.record(self.state, operation_id=name, run_id=run, evidence_sha256=found["evidence_sha256"],
                                      conclusion="validated", rationale="Criteria met.", revisit="New period.")

    def conclusion(self, run):
        return interpretations.recall(self.state, run_id=run)["findings"][0]["conclusion"]

    def specified(self):
        return {**example(), "acceptance": {"kind": "mean_above", "value": "0.5", "min_sample_size": 1}}

    def test_a_new_result_without_a_specification_is_not_promoted(self):
        with self.assertRaisesRegex(ValueError, "still sealed.*It needs a typed specification in the approved brief"):
            self.holdout(None)
        self.setUp()
        run = self.holdout(None, estimate())
        with self.assertRaisesRegex(ValueError, "No typed specification.*cannot be recorded as validated"):
            self.validate(run)
        self.assertEqual(self.conclusion(run), "inconclusive")

    def test_an_earlier_promotion_without_one_is_still_read(self):
        self.older = True
        run = self.holdout(None)
        with before_grades(self.state):  # As the version before specifications recorded it.
            self.validate(run)
        self.assertEqual(self.conclusion(run), "validated")

    def test_a_specified_result_is_promoted_until_a_comparison_fails(self):
        run = self.holdout(self.specified())
        self.validate(run)
        self.assertEqual(self.conclusion(run), "validated")
        answer = blind_reference.answer(blind.packet(self.state, run))
        answer["rows"][0]["contribution"] = "1"
        blind.compare(self.state, answer)
        self.assertEqual(self.conclusion(run), "inconclusive")
        with self.assertRaisesRegex(ValueError, "A person has to resolve it"):
            self.validate(run, "again")
        blind.resolve(self.state, run, "accept_primary", "Reviewer", "The second calculation used the wrong column.")
        self.assertEqual(self.conclusion(run), "validated")
        blind.resolve(self.state, run, "reject_primary", "Reviewer", "On reflection the source was wrong.")
        self.assertEqual(self.conclusion(run), "inconclusive")

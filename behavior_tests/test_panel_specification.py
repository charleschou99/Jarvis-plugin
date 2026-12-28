"""The typed specification of portfolio and prediction studies: what it refuses, how it is recalculated, and the whole path of a study."""
from copy import deepcopy
from decimal import Decimal
from fractions import Fraction
import json
import random
import subprocess
import sys
from unittest.mock import patch
import unittest

import panel_reference
from kit import blind, interpretations, panel_spec, profiles, specification
from kit.store import digest, encode
from panel_support import CUTOFF, NAMES, PanelPipeline, ROOT, UNITS, panel, request as study, run, settings, specification as written
from spec_support import example

PAIRS = {"kind": "long_short", "per_side": 2}
SIGN = {"kind": "sign"}
GONE = object()


def asked(method, **changes):
    kind = "portfolio" if method.get("module") == "portfolio_rebalance" else "prediction"
    return {"metric": method.get("measure"), "unit": UNITS[kind], "benchmark": method.get("benchmark"), **changes}


def changed(base, clause, **fields):
    """The specification with one clause changed. A kind replaces the whole clause."""
    spec = deepcopy(base)
    spec[clause] = fields if "kind" in fields else {**spec[clause], **fields}
    return spec


class Clauses(unittest.TestCase):
    def setUp(self):
        self.method = settings(weighting=PAIRS)
        self.spec = written(self.method)

    def test_a_fitting_specification_has_no_conflict_and_reads_as_sentences(self):
        for method in (self.method, settings("prediction"), settings(weighting=SIGN, trade_cost_column=None, hold_cost_column=None, available_column=None),
                       settings(weighting={"kind": "long_only", "count": 2}, benchmark={"kind": "column", "column": "index_return"}, allow_missing=True)):
            spec = written(method)
            specification.validate(spec)
            self.assertIsNone(specification.conflicts(spec, asked(method), method))
            found = specification.mapping(spec, asked(method), method)
            self.assertEqual([item["clause"] for item in found], list(panel_spec.CLAUSES[spec["study_type"]]))
            self.assertFalse([item for item in found if item["status"] == "conflict"])
            lines = specification.markdown(spec).splitlines()
            self.assertEqual(len(lines), 1 + len(found))
            self.assertFalse([line for line in lines if "{" in line or "None" in line])

    def test_a_setting_that_the_method_cannot_carry_out_is_named_before_the_approval(self):
        request = {**asked(self.method), "analysis_method": self.method}
        self.assertIsNone(profiles._panel_problem(request, self.method))
        self.assertIsNone(profiles._panel_problem(request, {"module": "paired_event_change"}))
        misspelled = {**self.method, "trade_costs_column": "half_spread"}
        self.assertIn("trade_costs_column", profiles._panel_problem(request, misspelled))
        self.assertIn("This method reports in", profiles._panel_problem({**request, "unit": "votes"}, self.method))
        for method, said in ((self.method, "ready"), (misspelled, "trade_costs_column")):
            self.assertIn(said, profiles.execution_readiness(study({**method, **profiles.implementation(method)})))

    def test_the_wrong_vocabulary_is_named(self):
        for why, spec in (
                ("study_type must be portfolio or prediction", {**self.spec, "study_type": "event"}),
                ("study_type must be", {**self.spec, "study_type": ["portfolio"]}),
                ("Unknown specification clause: signal", {**self.spec, "signal": {"kind": "event_occurrence"}}),
                ("does not state: weights", {key: value for key, value in self.spec.items() if key != "weights"}),
                ("Unknown specification clause: score", {**example(), "score": self.spec["score"]}),
                ("Unknown kind for the specification clause weights", changed(self.spec, "weights", kind="equal")),
                ("Unknown kind for the specification clause costs", changed(written(settings("prediction")), "costs", kind="columns", trade="x")),
                (r"weights \(long_short\) takes: per_side", changed(self.spec, "weights", kind="long_short", per_side=2, tilt="1")),
                ("weights has an invalid per_side. It takes a whole number of at least 1, without quotation marks.$", changed(self.spec, "weights", kind="long_short", per_side="2")),
                ("costs has an invalid last_exit. It takes text without a space at either end. Leave it out if there is none.$", changed(self.spec, "costs", last_exit=None)),
                ("identity has an invalid missing. It takes one of refuse, leave_out.$", changed(self.spec, "identity", missing="drop")),
                ("weights has an invalid per_side", changed(self.spec, "weights", kind="long_short", per_side=0)),
                ("weights has an invalid per_side", changed(self.spec, "weights", kind="long_short", per_side=True)),
                ("needs trade or hold", changed(self.spec, "costs", kind="columns", last_exit="exit_cost")),
                ("identity and splits name different columns", changed(self.spec, "splits", column="entry_date")),
                ("eligibility reads column period_return", changed(self.spec, "eligibility", kind="rows", rules=[{"column": "period_return", "op": "is_present", "reason": "No price."}])),
                ("exclusions reads column period_return", changed(self.spec, "exclusions", kind="rows", rules=[
                    {"column": "listed", "op": "equals", "value": "no", "reason": "Not listed."}, {"column": "score", "op": "above", "value_column": "period_return", "reason": "Too good."}])),
                ("eligibility reads column index_return", changed(changed(self.spec, "comparator", kind="column", column="index_return"), "eligibility", kind="rows", rules=[
                    {"column": "index_return", "op": "above", "value": "0", "reason": "Rising market."}])),
                ("exclusions reads column outcome", changed(written(settings("prediction")), "exclusions", kind="rows", rules=[{"column": "outcome", "op": "is_blank", "reason": "Gone."}])),
                ("tolerance needs at least 0.000000000001", changed(self.spec, "tolerance", per_event="0"))):
            with self.subTest(why), self.assertRaisesRegex(ValueError, why):
                specification.validate(spec)

    def test_every_disagreement_with_the_settings_is_a_conflict(self):
        reason = {"kind": "judgement", "reason": "To be seen."}
        for clause, fields in (
                ("identity", {"instrument": "issuer"}), ("identity", {"missing": "leave_out"}), ("timestamps", {"decision": "entry_date"}), ("timestamps", {"available_by": "decision_date"}),
                ("timestamps", {"kind": "decision", "decision": "decision_date"}), ("score", {"column": "trade_cost"}), ("score", {"kind": "formula", "formula": "$score", "inputs": ["score"]}),
                ("direction", {"kind": "lower_score_long", "expected": "positive"}), ("outcome", {"column": "score"}), ("outcome", {"measure": "Sharpe ratio"}),
                ("comparator", {"kind": "column", "column": "index_return"}), ("units", {"unit": "percent"}), ("aggregation", {"kind": "median", "by": "year"}),
                ("weights", {"per_side": 3}), ("weights", {"kind": "sign"}), ("weights", {"kind": "long_only", "count": 2}), ("entry_exit", {"entry": "decision_date"}),
                ("costs", {"kind": "not_applied", "reason": "Costs are small."}), ("costs", {"kind": "columns", "trade": "trade_cost"}), ("costs", {"last_exit": "hold_cost"}),
                ("costs", {"trade": "hold_cost"}), ("stopping", {"kind": "sequential", "rule": "Stop at t = 2."}),
                *((name, reason) for name in ("identity", "timestamps", "score", "direction", "outcome", "comparator", "units", "aggregation", "weights", "entry_exit", "costs", "splits", "stopping", "tolerance"))):
            with self.subTest(clause=clause, fields=fields):
                spec = changed(self.spec, clause, **fields)
                problem = specification.conflicts(spec, asked(self.method), self.method)
                self.assertRegex(problem or "", f"^The specification does not match what would run. {clause}: the specification says")

    def test_clauses_that_only_a_person_can_judge_are_no_conflict(self):
        reason = {"kind": "judgement", "reason": "To be seen."}
        for clause in ("mechanism", "falsifier", "assumptions", "eligibility", "exclusions", "acceptance"):
            self.assertIsNone(specification.conflicts(changed(self.spec, clause, **reason), asked(self.method), self.method), clause)

    def test_the_acceptance_rule_is_the_one_of_the_brief(self):
        criteria = {"mean_excess_above": "0.1", "min_sample_size": 24}
        accepted = {"kind": "mean_above", "value": "0.1", "min_sample_size": 24}
        settled = asked(self.method, validation_criteria=criteria)
        self.assertIsNone(specification.conflicts(changed(self.spec, "acceptance", **accepted), settled, self.method))
        for spec, given in ((self.spec, settled), (changed(self.spec, "acceptance", **{**accepted, "value": "0.2"}), settled), (changed(self.spec, "acceptance", **accepted), asked(self.method)),
                            (changed(self.spec, "acceptance", **{**accepted, "kind": "mean_at_least"}), settled)):
            self.assertIn("acceptance:", specification.conflicts(spec, given, self.method))
        negative = changed(changed(self.spec, "acceptance", **accepted), "direction", expected="negative")
        self.assertIn("accept only a mean above", specification.conflicts(negative, settled, self.method))

    def test_the_study_type_has_to_fit_the_method(self):
        event = json.loads((ROOT / "recipes/index-options.json").read_text(encoding="utf-8"))
        prediction = settings("prediction")
        for spec, method, says in ((self.spec, event, 'says "portfolio"'), (self.spec, prediction, "a method for prediction studies"), (self.spec, {}, "no method for a panel"),
                                   (written(prediction), self.method, 'says "prediction"'), (example(), self.method, 'Add "study_type": "portfolio"'), (self.spec, {"module": ["x"]}, "no method for a panel")):
            problem = specification.conflicts(spec, asked(self.method), method)
            self.assertIn("study_type:", problem)
            self.assertIn(says, problem)
        self.assertEqual(specification.conflicts(example(), asked(self.method), self.method).count("What would run"), 1, "one plain reason, not one for each clause")

    def test_it_does_not_promise_a_check_of_dates_that_are_not_there(self):
        for method, says in ((self.method, "reported, and it blocks the holdout"), (settings(weighting=PAIRS, available_column=None), "Jarvis cannot check it")):
            words, = [item["applied"] for item in specification.mapping(written(method), asked(method), method) if item["clause"] == "timestamps"]
            self.assertIn(says, words)

    def test_a_cost_or_a_unit_that_nothing_would_use(self):
        self.assertIn("round_trip_cost", specification.conflicts(self.spec, asked(self.method, round_trip_cost="0.1"), self.method))
        self.assertIn('units: the brief says "percent"', specification.conflicts(self.spec, asked(self.method, unit="percent"), self.method))

    def test_a_prediction_names_its_window_for_the_split(self):
        method = settings("prediction")
        without = {key: value for key, value in method.items() if key not in ("entry_column", "session_column")}
        self.assertIn("open across the cutoff", specification.conflicts(written(method), asked(method), without))


class Settings(unittest.TestCase):
    """A setting that is misspelled, missing or contradictory is refused, in the brief and when the method runs."""

    def check(self, why, kind="portfolio", **changes):
        method = {key: value for key, value in {**settings(kind, **({"weighting": PAIRS} if kind == "portfolio" else {})), **changes}.items() if value is not GONE}
        with self.subTest(why):
            with self.assertRaisesRegex(ValueError, why):
                run(method, panel(kind=kind))
            base = settings(kind, **({"weighting": PAIRS} if kind == "portfolio" else {}))
            self.assertRegex(specification.conflicts(written(base), asked(base), method), "analysis_method: ")

    def test_portfolio_settings(self):
        inputs = settings()["required_inputs"]
        for why, changes in (
                ("Unknown settings: trade_costs_column", {"trade_costs_column": "trade_cost"}), ("do not state trade_cost_column.*with null", {"trade_cost_column": GONE}),
                ("do not state periods_per_year", {"periods_per_year": GONE}), ("periods_per_year must be", {"periods_per_year": 0}), ("periods_per_year must be", {"periods_per_year": True}),
                ("return_column must be the name", {"return_column": None}), ("score must be one of", {"score": "score"}), ("score must be one of", {"score": {"kind": "column", "column": "score", "lag": 1}}),
                ("weighting must be one of", {"weighting": {"kind": "long_short"}}), ("weighting must be one of", {"weighting": {"kind": "long_short", "per_side": "2"}}),
                ("weighting must be one of", {"weighting": {"kind": ["sign"]}}), ("benchmark must be one of", {"benchmark": {"kind": "matched_control", "name": "n", "column": "c"}}),
                ("allow_missing must be", {"allow_missing": "yes"}), ("exit_cost_column needs trade_cost_column", {"exit_cost_column": "hold_cost", "trade_cost_column": None}),
                ("between_periods must be sold or held", {"between_periods": "kept"}), ("it needs trade_cost_column", {"between_periods": "held", "trade_cost_column": None}), ("between_periods must be", {"between_periods": None}),
                ("which is the return_column", {"score": {"kind": "column", "column": "period_return"}}), ("which is the trade_cost_column", {"score": {"kind": "column", "column": "trade_cost"}}),
                ("which is the available_column", {"score": {"kind": "column", "column": "available_at"}}), ("which is the benchmark", {"benchmark": {"kind": "column", "column": "score"}}),
                ("the same column, so it does not show when", {"available_column": "decision_date"}), ("must come from different columns", {"exit_cost_column": "period_return"}),
                ("must come from different columns", {"exit_cost_column": "trade_cost"}), ("must come from different columns", {"hold_cost_column": "trade_cost"}), ("must come from different columns", {"benchmark": {"kind": "column", "column": "period_return"}}),
                ("required_inputs does not list trade_cost", {"required_inputs": [name for name in inputs if name != "trade_cost"]}), ("required_inputs must list", {"required_inputs": [*inputs, inputs[0]]}),
                ("required_inputs must list", {"required_inputs": None}), ("score_inputs belongs to a formula", {"score_inputs": ["score"]})):
            self.check(why, **changes)

    def test_the_choice_for_the_days_between_periods(self):
        """Clause and setting say the same, also in what the person reads. A design without the choice is the one that it was, to the last character."""
        plain = settings(weighting={"kind": "long_short", "per_side": 2})
        held = {**plain, "between_periods": "held"}
        for method, other in ((plain, held), (held, plain), (held, {**plain, "between_periods": "sold"})):
            self.assertIsNone(specification.conflicts(written(method), asked(method), method))
            self.assertIn("costs", specification.conflicts(written(method), asked(method), other))
        self.assertIn("the book is held on, so only the change of its weights is charged", specification.markdown(written(held)))
        self.assertIn("between: held", " ".join(blind._asks(written(held))[0]))
        spec = written(plain)
        # Taken from Jarvis before this choice existed.
        self.assertEqual([digest(item)[:16] for item in (plain, spec, specification.markdown(spec), blind._asks(spec))], ["2f7b0a5061f5530d", "155d48f25dd3f621", "acd4d38f7b859e4e", "e3e41463f7765153"])
        rows = [row for row in panel(periods=30) if row["exit_date"][5:7] != "06"]
        self.assertEqual(digest(run(plain, rows)["by_event"])[:16], "07b49cc02b2d13f3")

    def test_formulas(self):
        formula, inputs = lambda text: {"kind": "formula", "formula": text}, [*settings()["required_inputs"], "carry"]
        for why, changes in (("needs score_inputs", {}), ("which is the return_column", {"score_inputs": ["carry", "period_return"]}), ("does not list yield", {"score_inputs": ["carry", "yield"]}),
                             ("formula of the score is refused", {"score_inputs": ["carry"], "score": formula("$period_return")}), ("formula of the score is refused", {"score_inputs": ["carry"], "score": formula("__import__('os')")}),
                             ("formula of the score is refused", {"score_inputs": ["carry"], "score": formula("Ref($carry, -1)")})):
            self.check(why, **{"score": formula("$carry"), "required_inputs": inputs, **changes})

    def test_prediction_settings(self):
        for why, changes in (("Unknown settings: return_column", {"return_column": "outcome"}), ("benchmark must be one of: zero", {"benchmark": {"kind": "column", "column": "x"}}),
                             ("name the same thing", {"entry_column": "decision_date"}), ("which is the outcome_column", {"score": {"kind": "column", "column": "outcome"}})):
            self.check(why, "prediction", **changes)


class SecondCalculation(unittest.TestCase):
    def test_it_orders_scores_as_exactly_as_the_method(self):
        rows = panel(periods=2)
        for row in rows:
            row["score"] = f"0.{'3' * 33}{NAMES.index(row['instrument'])}"  # They differ after the 28 digits of ordinary arithmetic.
        self.assertEqual(self.attached(settings(weighting=PAIRS), rows)["positions"][0]["long"], ["ECHO", "FOXTROT"])

    def attached(self, method, rows, spec=None, edit=None):
        spec = spec or written(method)
        order = {"approved": {**asked(method), "specification": spec}, "unit": asked(method)["unit"], "analysis_method": method, "question": "Q"}
        decisions = specification.select(spec, rows)
        result = run(method, [row for row, decision in zip(rows, decisions) if decision["included"]])
        if edit:
            edit(result)
        return specification.attach(order, rows, decisions, result)

    def test_it_agrees_with_the_method_and_with_the_reference(self):
        chance = random.Random(7)
        gaps = [{**row, "score": ""} if chance.random() < 0.1 else row for row in panel(periods=30, names=(*NAMES, "GOLF", "HOTEL", "INDIA"), whole_scores=True) if chance.random() > 0.1]
        later = {(row["entry_date"], row["instrument"]): row["trade_cost"] for row in panel(periods=30)}
        leaving = [{**row, "exit_cost": later.get((row["exit_date"], row["instrument"]), "0.009")} for row in panel(periods=30)]  # The way out of the last period costs more.
        ties = [{**row, "score": str(round(float(row["score"]))), "outcome": f"{float(row['outcome']):.2f}"} for row in panel(periods=30, kind="prediction", names=(*NAMES, "GOLF", "HOTEL"), seed=3)]
        for method, rows in ((settings(weighting=PAIRS), panel(periods=30)), (settings(weighting=PAIRS, exit_cost_column="exit_cost"), leaving), (settings("prediction"), ties), (settings(weighting=PAIRS, allow_missing=True), gaps), (settings(weighting=SIGN, allow_missing=True), gaps),
                             (settings(weighting={"kind": "long_only", "count": 2}, allow_missing=True), gaps), (settings("prediction"), panel(periods=30, kind="prediction")), (settings(weighting=PAIRS), panel(periods=1))):
            result, spec = self.attached(method, rows), written(method)
            traced = specification.trace(spec, rows, specification.select(spec, rows))
            days, amounts, _, _ = panel_reference.calculate(spec, rows)
            self.assertEqual([entry["id"] for entry in traced["rows"]], days)
            for entry, amount in zip(traced["rows"], amounts):
                self.assertLess(abs(Fraction(entry["contribution"]) - amount), Fraction(1, 10 ** 24))
            self.assertEqual(result["specification"]["trace"]["totals"]["n"], len(days))

    def test_any_changed_number_is_withheld(self):
        method, rows = settings(weighting=PAIRS), panel(periods=14)
        day = max(row["exit_date"] for row in rows)

        def edit(path, value):
            def change(result):
                for key in path[:-1]:
                    result = result[key]
                result[path[-1]] = value(result[path[-1]])
            return change
        nudge = lambda text: str(Decimal(text) + Decimal("1e-15"))
        for what, change in (("contributions", edit(("by_event", day), nudge)), ("mean", edit(("mean_excess_change",), nudge)), ("groups", edit(("cohorts", "2021", "mean_excess_change"), nudge)),
                             ("groups", edit(("cohorts", "2021", "events"), lambda count: count + 1)), ("number of events", edit(("n",), lambda count: count - 1)),
                             ("events", lambda result: result["by_event"].pop(day)), ("positions", edit(("positions", 3, "long"), lambda names: names[:1])),
                             ("positions", lambda result: result.pop("positions"))):
            with self.subTest(what), self.assertRaisesRegex(ValueError, f"in its {what}, so it is withheld"):
                self.attached(method, rows, edit=change)

    def test_wrong_methods_are_withheld(self):
        """Each mistake is made in the method alone. The second calculation does not share the line."""
        from importlib import import_module
        recipe = import_module("recipes.portfolio_rebalance")
        method, rows = settings(weighting=PAIRS), panel(periods=14, whole_scores=True)
        kept, weights = recipe.exit_cost, recipe.weights
        for name, wrong in (("exit_cost", lambda row, method: Fraction(0)), ("exit_cost", lambda row, method: 2 * kept(row, method)),
                            ("weights", lambda rule, scores: weights(rule, {name: -score for name, score in scores.items()})),
                            ("weights", lambda rule, scores: ({name: weight / 2 for name, weight in weights(rule, scores)[0].items()}, False))):
            with self.subTest(name), patch.object(recipe, name, wrong), self.assertRaisesRegex(ValueError, "so it is withheld"):
                self.attached(method, rows)

    def test_a_row_rule_applies_before_the_method(self):
        rows = [{**row, "listed": "no" if row["instrument"] == "ECHO" else "yes"} for row in panel(periods=14)]
        method = settings(weighting=PAIRS)
        spec = changed(written(method), "eligibility", kind="rows", rules=[{"column": "listed", "op": "equals", "value": "yes", "reason": "Not listed."}])
        result = self.attached(method, rows, spec)
        self.assertNotIn("ECHO", encode(result["positions"]))
        self.assertEqual(result["specification"]["excluded"], {"eligibility rule 1: Not listed.": 14})
        self.assertEqual(result["specification"]["trace"]["left_out"][0], {"row": 5, "id": "ECHO 2021-01-31", "clause": "eligibility", "rule": 1, "reason": "Not listed."})


class Studies(PanelPipeline):
    def test_a_portfolio_study_from_the_brief_to_the_independent_answer(self):
        method = settings(weighting=PAIRS)
        rows = panel(periods=20)
        study = self.study(method, rows, written(method))
        result = study["output"]
        held_out = min(row["exit_date"] for row in rows if row["exit_date"] > CUTOFF)
        self.assertLess(max(result["by_event"]), CUTOFF)
        self.assertNotIn(held_out, encode(result))
        packet = blind.packet(self.state, study["run_id"])
        for hidden in ("mean_excess_change", "portfolio_rebalance", "positions", "effective_bets", "recipe"):
            self.assertNotIn(hidden, encode(packet))
        path, target = self.root / "packet.json", self.root / "answer.json"
        path.write_text(json.dumps(packet), encoding="utf-8")
        subprocess.run([sys.executable, "-I", "-B", str(ROOT / "behavior_tests/panel_reference.py"), path, target], check=True)
        answer = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(blind.compare(self.state, answer)["outcome"], "agreed")
        self.assertEqual(interpretations.recall(self.state, run_id=study["run_id"])["findings"][0]["evidence_status"], "verified")
        self.assertEqual(len(blind.row_trace(self.state, study["run_id"])["rows"]), result["n"])

    def test_a_wrong_answer_disagrees_where_it_is_wrong(self):
        rows = [{**row, "listed": "no" if row["instrument"] == "ECHO" else "yes"} for row in panel(periods=14)]
        method = settings(weighting=PAIRS)
        spec = changed(written(method), "exclusions", kind="rows", rules=[{"column": "listed", "op": "equals", "value": "no", "reason": "Not listed."}])
        run_id = self.study(method, rows, spec)["run_id"]

        def answered(edit):
            answer = panel_reference.answer(blind.packet(self.state, run_id))
            edit(answer)
            return {item["what"] for item in blind.compare(self.state, answer)["row_differences"]}
        self.assertEqual(answered(lambda answer: None), set())
        self.assertEqual(answered(lambda answer: answer["left_out"].pop()), {"left out"})
        self.assertEqual(answered(lambda answer: answer["left_out"][0].update(clause="eligibility")), {"left out"})
        self.assertEqual(answered(lambda answer: answer["rows"][2].update(contribution="0")), {"contribution"})
        self.assertEqual(answered(lambda answer: answer["rows"].pop()), {"identity"})
        for edit, why in ((lambda answer: answer.pop("left_out"), "takes exactly"), (lambda answer: answer.update(left_out={}), "left_out needs"),
                          (lambda answer: answer["left_out"].append(answer["left_out"][0]), "listed once")):
            with self.assertRaisesRegex(ValueError, why):
                answered(edit)

    def test_a_separate_program_agrees_about_the_days_between_two_periods(self):
        rows = [row for row in panel(periods=14) if row["exit_date"][5:7] not in ("04", "09")]
        found = {}
        for choice in ("sold", "held"):
            method = settings(weighting=PAIRS, between_periods=choice)
            study = self.study(method, rows, written(method), name=f"days-{choice}")
            self.assertEqual(blind.compare(self.state, panel_reference.answer(blind.packet(self.state, study["run_id"])))["outcome"], "agreed")
            found[choice] = Decimal(study["output"]["cost_mean"])
        self.assertLess(found["held"], found["sold"])

    def test_a_prediction_study_loses_the_outcome_that_is_open_at_the_cutoff(self):
        method, rows = settings("prediction"), panel(periods=20, kind="prediction")
        cutoff = "2021-12-10"
        study = self.study(method, rows, written(method, cutoff), cutoff=cutoff)
        open_then = {row["outcome_end"] for row in rows if row["outcome_start"] <= cutoff < row["outcome_end"]}
        self.assertEqual(len(open_then), 1)
        self.assertEqual(study["output"]["n"], len({row["outcome_end"] for row in rows if row["outcome_end"] <= cutoff}))
        self.assertEqual(blind.compare(self.state, panel_reference.answer(blind.packet(self.state, study["run_id"])))["outcome"], "agreed")

    def test_a_formula_study_can_be_replayed_and_checked(self):
        rows = [{**row, "level": row["score"]} for row in panel(periods=14)]
        method = settings(weighting=PAIRS, score={"kind": "formula", "formula": "Delta($level, 1)"}, score_inputs=["level"])
        study = self.study(method, rows, written(method))
        days = sorted({row["exit_date"] for row in rows})
        level = {(row["exit_date"], row["instrument"]): Fraction(row["score"]) for row in rows}
        scores = {(day, name): level[day, name] - level[days[at - 1], name] for at, day in enumerate(days) if at for name in NAMES}
        packet = blind.packet(self.state, study["run_id"])
        self.assertIn("Delta(x, n)", encode(packet["instructions"]))
        self.assertEqual(blind.compare(self.state, panel_reference.answer(packet, scores))["outcome"], "agreed")
        from kit import archive
        from kit.store import Journal
        db = Journal.reader(self.state)
        try:
            manifest, = [json.loads(row["body"]) for row in db.db.execute("SELECT body FROM method_archive WHERE kind='manifest'")]
        finally:
            db.db.close()
        self.assertLessEqual({"kit/panels.py", "kit/panel_spec.py", "lab/panel_formula.py", "lab/formula.py"}, set(manifest["files"]))

    def test_the_work_order_is_refused_when_the_settings_do_not_fit(self):
        method = settings(weighting=PAIRS)
        self.study(method, panel(), written(settings(weighting=SIGN)), order_fails='weights: the specification says "Hold every instrument at the sign')

    def test_rows_of_another_period_or_repeated_rows_are_refused(self):
        method, rows = settings(weighting=PAIRS), panel()
        order = {"approved": {**asked(method), "specification": written(method)}, "unit": asked(method)["unit"], "analysis_method": method}
        seen = {"observations": {"training_through": CUTOFF}}
        specification.prepare(order, rows, seen, "training")
        with self.assertRaisesRegex(ValueError, "one row per instrument and period. Row 73 repeats"):
            specification.prepare(order, [*rows, dict(rows[0])], seen, "training")
        with self.assertRaisesRegex(ValueError, "other side of the cutoff"):
            specification.prepare(order, rows, seen, "holdout")

    def test_a_saved_event_specification_keeps_its_digest_and_words(self):
        self.assertEqual(digest(example())[:12], digest(json.loads(json.dumps(example())))[:12])
        self.assertEqual(len(specification.lines(example())), len(specification.CLAUSES))
        self.assertNotIn("Study type", specification.markdown(example()))


if __name__ == "__main__":
    unittest.main()

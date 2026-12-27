"""The blind packet, its comparison, and whether the comparison notices a wrong method.

The expected values come from blind_reference.py, which reads the packet and imports nothing from Jarvis,
or are worked out by hand. The method mutations run in disposable copies of the plugin.
"""
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import blind_reference
from daily import reflection
from kit import blind, datasets, engine, interpretations, outcomes
from kit.store import Journal, digest, encode, read
from evidence_support import before_09
from spec_support import A, B, C, LATER, Pipeline, ROOT, event, example, request_for


def recalled(state, run):
    return interpretations.recall(state, run_id=run)["findings"][0]


def compared(state, run, **edits):
    """Send the reference answer for a run, with optional edits, and return the comparison."""
    answer = blind_reference.answer(blind.packet(state, run))
    for change in edits.values():
        change(answer)
    return blind.compare(state, answer)


class Packet(Pipeline):
    def test_it_shows_nothing_of_the_primary_calculation(self):
        run = self.study([A, B, {**C, "iv_after": "88.125"}], example())
        packet = blind.packet(self.state, run["run_id"])
        self.assertEqual(set(packet), {"format", "packet_id", "partition", "specification", "specification_sha256", "instructions",
                                       "answer_format", "columns", "rows"})
        text = encode(packet)
        method = read(ROOT / "recipes/index-options.json")
        for hidden in (run["run_id"], "mean_excess_change", "by_event", "paired_event_change", method["id"], "implementation", "recipe",
                       encode(run["output"]["cohorts"]), "excluded", "rows_sha256"):
            self.assertNotIn(hidden, text)
        # Row C is outside the sample. The packet lists it like any other row and does not say so.
        self.assertEqual([(row[0], row[1 + packet["columns"].index("event_id")]) for row in packet["rows"]], [(1, "A"), (2, "B"), (3, "C")])
        self.assertTrue(all(len(row) == 1 + len(packet["columns"]) for row in packet["rows"]))

    def test_it_holds_the_columns_that_the_specification_names_and_no_others(self):
        """A chat has to carry the whole packet, so a long file with columns nobody uses costs a second calculation."""
        rows = [{**row, "remark": "x" * 200, "spare": "1"} for row in (A, B, C, LATER)]
        run = self.study(rows, example())["run_id"]
        packet = blind.packet(self.state, run)
        self.assertTrue({"event_id", "iv_before", "iv_after"} <= set(packet["columns"]))
        self.assertFalse({"remark", "spare"} & set(packet["columns"]))
        self.assertNotIn("xxx", encode(packet))
        self.assertEqual(blind.compare(self.state, blind_reference.answer(packet), run)["blind_check"]["state"], "agreed")
        self.assertEqual(blind.used_columns({"score": {"formula": "Mean($close, 5) / $volume"}, "identity": {"instrument": "name"}}, ["name", "open", "close", "volume"]), ["name", "close", "volume"])

    def test_a_packet_that_jarvis_0_8_handed_out_is_still_good(self):
        run = self.study([A, B, C], example())["run_id"]
        journal = Journal(self.state)
        try:
            study, spec = blind._study(journal, run)
            old = blind._build(study, spec, "0" * 32, first_format=True)
            journal.event(run, "blind_packet", {"packet_id": old["packet_id"], "packet_sha256": digest(old)})
        finally:
            journal.db.close()
        self.assertEqual((old["format"], old["rows"][0]), ("jarvis-blind-packet/1", {"row": 1, "values": study["input"]["rows"][0]}))
        self.assertEqual(blind.reissued(self.state, run, old["packet_id"]), old)
        self.assertEqual(blind.compare(self.state, {**blind_reference.answer(blind.packet(self.state, run)), "packet_id": old["packet_id"]}, run)["blind_check"]["state"], "agreed")

    def test_a_separate_program_agrees_through_the_command_line(self):
        run = self.study([{**A, "iv_after": "6"}, B, C], example())["run_id"]
        packet, answer = self.root / "packet.json", self.root / "answer.json"

        def cli(*arguments, code=0):
            done = subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), *map(str, arguments)],
                                  capture_output=True, text=True, encoding="utf-8", cwd=self.root)
            self.assertEqual(done.returncode, code, done.stderr)
            return done.stdout
        cli("blind-packet", run, "-o", packet)
        subprocess.run([sys.executable, "-I", "-B", str(ROOT / "behavior_tests/blind_reference.py"), packet, answer], check=True, cwd=self.root)
        self.assertEqual(Decimal(read(answer)["totals"]["value"]), 1)
        self.assertEqual(json.loads(cli("blind-compare", answer))["outcome"], "agreed")
        wrong = read(answer)
        wrong["totals"]["value"] = "3"
        answer.write_text(json.dumps(wrong), encoding="utf-8")
        self.assertEqual(json.loads(cli("blind-compare", answer, code=1))["blind_check"]["state"], "disagreed")
        decided = json.loads(cli("blind-resolve", run, "--decision", "accept_primary", "--reviewer", "R", "--note", "Typing error."))
        self.assertEqual(decided["blind_check"]["state"], "accept_primary")
        self.assertEqual(len(json.loads(cli("row-trace", run))["rows"]), 3)

    def test_only_a_specified_verified_study_has_one(self):
        run = self.study([A, B])["run_id"]
        with self.assertRaisesRegex(ValueError, "No typed specification"):
            blind.packet(self.state, run)
        with self.assertRaisesRegex(ValueError, "successful study"):
            blind.packet(self.state, outcomes.findings(self.state, run_id=run)[0]["order_run_id"])


class Comparison(Pipeline):
    def test_two_flipped_signs_leave_the_mean_and_are_still_caught(self):
        run = self.study([A, B, C], example())["run_id"]

        def flip(answer):
            for row in answer["rows"][:2]:
                row["contribution"] = str(-Decimal(row["contribution"]))
            for group in answer["totals"]["groups"].values():
                group["value"] = str(-Decimal(group["value"]))
        result = compared(self.state, run, flip=flip)
        self.assertEqual({(item["what"], item.get("id")) for item in result["row_differences"]},
                         {("contribution", "A"), ("contribution", "B"), ("group first", None), ("group second", None)})

    def test_each_kind_of_difference_is_named(self):
        run = self.study([A, B, C], example())["run_id"]
        for what, change in (
                ("identity", lambda a: a["rows"].pop(0)), ("identity", lambda a: a["rows"].append(dict(a["rows"][0]))),
                ("identity", lambda a: a["rows"][0].update(id="Z")), ("inclusion", lambda a: a["rows"][2].update(included=True, contribution="9", group="first")),
                ("clause", lambda a: a["rows"][2].update(clause="signal")), ("group", lambda a: a["rows"][0].update(group="second")),
                ("contribution", lambda a: a["rows"][0].update(contribution="2.0000001")), ("total n", lambda a: a["totals"].update(n=3)),
                ("total", lambda a: a["totals"].update(value="0.1")), ("group first", lambda a: a["totals"]["groups"].pop("first"))):
            with self.subTest(what):
                self.assertEqual([item["what"] for item in compared(self.state, run, change=change)["row_differences"]], [what])

    def test_the_tolerance_comes_from_the_approved_specification(self):
        spec = {**example(), "tolerance": {"kind": "absolute", "per_event": "0.01", "total": "0.01"}}
        run = self.study([A, B], spec)["run_id"]
        self.assertEqual(compared(self.state, run, near=lambda a: a["rows"][0].update(contribution="2.01"))["outcome"], "agreed")
        self.assertEqual(compared(self.state, run, far=lambda a: a["rows"][0].update(contribution="2.0100001"))["outcome"], "disagreed")
        with self.assertRaisesRegex(ValueError, "Tolerances come from the approved specification"):
            compared(self.state, run, own=lambda a: a.update(tolerance={"kind": "absolute", "per_event": "9", "total": "9"}))

    def test_a_failed_first_comparison_stays_visible_after_a_later_one_passes(self):
        run = self.study([A, B, C], example())["run_id"]
        compared(self.state, run, wrong=lambda a: a["rows"][0].update(contribution="7"))
        later = compared(self.state, run)["blind_check"]
        for check in (later, engine.operate(self.state, "show", run=run)["blind_check"], recalled(self.state, run)["blind_check"]):
            self.assertEqual(check["state"], "disagreed")
            self.assertEqual([(item["attempt"], item["outcome"], item["made_blind"]) for item in check["comparisons"]],
                             [(1, "disagreed", True), (2, "agreed", False)])
            self.assertEqual(check["comparisons"][0]["row_differences"][0]["reference"], "7")
        resolved = blind.resolve(self.state, run, "accept_primary", "Reviewer", "Misread cell.")["blind_check"]
        self.assertEqual((resolved["state"], resolved["comparisons"][0]["outcome"]), ("accept_primary", "disagreed"))
        self.assertIn("Comparison 1 with an independent calculation failed", resolved["message"])
        # A decision covers only the failures it was made about.
        self.assertEqual(compared(self.state, run, wrong=lambda a: a["totals"].update(value="7"))["blind_check"]["state"], "disagreed")

    def test_agreement_approves_nothing(self):
        run = self.study([A, B, C], example())["run_id"]
        before = recalled(self.state, run)
        check = compared(self.state, run)["blind_check"]
        after = recalled(self.state, run)
        self.assertIn("approves nothing", check["message"])
        self.assertEqual({key: value for key, value in after.items() if key != "blind_check"}, before)
        with self.assertRaisesRegex(ValueError, "no failed comparison"):
            blind.resolve(self.state, run, "accept_primary", "Reviewer", "Fine.")

    def test_unreadable_answers_are_refused_and_not_recorded(self):
        run = self.study([A, B], example())["run_id"]
        for change in (lambda a: a.pop("totals"), lambda a: a.update(prepared_by=" "), lambda a: a.update(packet_id="0" * 32), lambda a: a.update(rows={}),
                       lambda a: a["rows"][0].update(contribution="lots"), lambda a: a["rows"][0].update(contribution="NaN"),
                       lambda a: a["rows"][0].update(included="yes"), lambda a: a["totals"].update(value=None), lambda a: a["totals"].update(groups=[])):
            with self.assertRaises(ValueError):
                compared(self.state, run, change=change)
        self.assertNotIn("blind_check", engine.operate(self.state, "show", run=run))

    def test_row_values_of_a_comparison_stay_out_of_the_daily_review(self):
        run = self.study([A, B], example())["run_id"]
        compared(self.state, run, wrong=lambda a: a["rows"][0].update(contribution="7654.321"))
        reflection.review(self.state, operation_id="review")
        stores = [path for path in self.state.glob("*.sqlite3") if path.name != "journal.sqlite3"]
        self.assertTrue(any(b"blind_comparison" in path.read_bytes() for path in stores))
        for path in stores:
            self.assertNotIn(b"7654.321", path.read_bytes(), path.name)


class Agreement(Pipeline):
    """Valid controls: refusing or disagreeing with everything fails here."""

    def test_random_studies(self):
        for seed in range(12):
            with self.subTest(seed=seed):
                self.state = self.root / f"seed-{seed}"
                pick = random.Random(seed)

                def amount():
                    return f"{pick.uniform(-30, 30):.{pick.randint(0, 6)}f}"
                rows = [event(f"e{number}", amount(), amount(), amount(), cohort=pick.choice(("x", "y", "")), member=pick.choice(("yes", "yes", "no")),
                              day=f"2025-01-{pick.randint(1, 31):02d}", surprise=str(pick.randint(0, 4)), known=f"2025-01-{pick.randint(1, 31):02d}")
                        for number in range(pick.randint(5, 140))]
                spec = {**example(), "exclusions": {"kind": "rows", "rules": [
                            {"column": "known", "op": "after", "value_column": "date", "reason": "Not known yet."}]},
                        "signal": {"kind": "threshold", "rule": {"column": "surprise", "op": pick.choice(("above", "at_least", "below", "at_most")),
                                                                 "value": "2", "reason": "No signal."}}}
                self.register("one", [*rows, {**LATER, "surprise": "3", "known": "2025-02-01"}])
                order = self.order(request_for(spec))
                self.split("one")
                result = self.op("study", parent=order["run_id"], dataset_id="one")
                found = compared(self.state, result["run_id"])
                self.assertEqual((found["outcome"], found["row_differences"]), ("agreed", []))
                self.assertLess(result["output"]["n"], len(rows))

    def test_shipped_synthetic_datasets_in_both_partitions(self):
        for topic, prefix, before, after in (("index-options", "index", "iv_before", "iv_after"), ("equity-events", "equity", "return_before", "return_after")):
            with self.subTest(topic):
                self.state = self.root / prefix
                request = read(ROOT / f"examples/{prefix}-request.json")
                unit = read(ROOT / f"profiles/{topic}.json")["unit"]
                spec = {**example(eligible=False), "units": {"kind": "unit", "unit": unit}, "comparator": {**request["benchmark"], "operation": "subtract"},
                        "outcome": {"kind": "paired_change", "measure": request["metric"], "before": before, "after": after},
                        "entry_exit": {"kind": "observation_pair", "entry": before, "exit": after, "horizon": "As supplied."},
                        "splits": {"kind": "chronological", "column": "date", "training_through": datasets.DEMO_CUTOFF}}
                draft = self.op("framing", request={**request, "specification": spec}, operation_id=prefix, topic=topic)
                approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
                before_09(self.state, approved["run_id"])  # The shipped files do not identify their events, so the present rules open no holdout of them.
                order = self.op("order", parent=approved["run_id"])
                self.split(f"synthetic-{prefix}-events", datasets.DEMO_CUTOFF)
                for partition in ("training", "holdout"):
                    run = self.op("study", parent=order["run_id"], dataset_id=f"synthetic-{prefix}-events", partition=partition)
                    if partition == "training":
                        self.op("freeze-training", run=run["run_id"])
                    self.assertEqual(compared(self.state, run["run_id"])["outcome"], "agreed")


# Three events whose controls, sizes and positions all differ, so each error below changes something.
D = event("D", 2, 5, "0.5", cohort="first", surprise="2")
MUTANT_ROWS = [{**A, "surprise": "3"}, {**B, "surprise": "4"}, {**C, "surprise": "5"}, D, event("E", 1, 2, "0.25", cohort="second", surprise="7"),
               {**LATER, "surprise": "3"}]
SIGNAL = {"kind": "threshold", "rule": {"column": "surprise", "op": "above", "value": "2", "reason": "No surprise."}}
RUN = """
import json, os, sys
sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "behavior_tests")]
import blind_reference
from kit import blind, engine
from spec_support import Pipeline
class Run(Pipeline):
    def runTest(self):
        work = json.load(open("work.json", encoding="utf-8"))
        self.register("one", work["rows"])
        order = self.order(work["request"])
        self.split("one")
        result = engine.operate(self.state, "study", parent=order["run_id"], dataset_id="one")
        shown = {"status": result["status"], "output": result["output"]}
        if result["status"] == "ok":
            shown["packet"] = blind.packet(self.state, result["run_id"])
            answer = blind_reference.answer(shown["packet"])
            shown["comparison"] = blind.compare(self.state, answer)
        json.dump(shown, open("shown.json", "w", encoding="utf-8"))
import unittest
sys.exit(not unittest.TextTestRunner().run(Run()).wasSuccessful())
"""
RECIPE, ENGINE = "recipes/paired_event_change.py", "kit/specification.py"
RECIPE_CHECK = (RECIPE, "if sum(excess.values()) != sum(changes) - sum(benchmarks):", "if False:")
MUTATIONS = {
    # The same mistake in the method and in the engine's own trace, as one author would make it.
    "changed benchmark sign": ({"contribution", "total", "group first", "group second"}, RECIPE_CHECK,
                               (RECIPE, "excess[event] = change - benchmark", "excess[event] = change + benchmark"),
                               (ENGINE, "excess = change - compared", "excess = change + compared")),
    "both signs flipped": ({"contribution", "group first", "group second"}, RECIPE_CHECK,
                           (RECIPE, "excess[event] = change - benchmark", "excess[event] = benchmark - change"),
                           (ENGINE, "excess = change - compared", "excess = compared - change")),
    "wrong cohort label": ({"group", "group first", "group second", "group first n"},
                           (RECIPE, 'cohorts[row["cohort"] or "unspecified"]', 'cohorts["first"]'), (ENGINE, 'group = row[by] or "unspecified"', 'group = "first"')),
    "wrong cohort: the ineligible event stays in": ({"inclusion", "total n", "total", "group first n", "group first"},
                                                    (ENGINE, 'for name, leaves_out in (("eligibility", False), ("exclusions", True)):', 'for name, leaves_out in (("exclusions", True),):')),
    "future join": ({"contribution", "total", "group first", "group second"},
                    (RECIPE, 'number(row[rule["column"]])', 'number(rows[min(rows.index(row) + 1, len(rows) - 1)][rule["column"]])'),
                    (ENGINE, "compared = _number(row[control])", 'kept = [r for r, d in zip(rows, decisions) if d["included"]]; compared = _number(kept[min(kept.index(row) + 1, len(kept) - 1)][control])')),
    "wrong weighting": ({"total"},
                        (RECIPE, "mean = sum(excess.values()) / n", "mean = sum(v * w for w, v in enumerate(excess.values(), 1)) / sum(range(1, n + 1))"),
                        (ENGINE, '"weight_sum": str(len(every)), "value": str(sums[None] / len(every))',
                         '"weight_sum": str(len(every)), "value": str(sum(Decimal(v) * w for w, v in enumerate([e["excess"] for e in entries if e["included"]], 1)) / sum(range(1, len(every) + 1)))')),
    "duplicated event": ({"total", "total n"},
                         (RECIPE, "mean = sum(excess.values()) / n", "n += 1; mean = (sum(excess.values()) + next(iter(excess.values()))) / n"),
                         (ENGINE, 'totals = {"n": len(every)', 'every.append(every[0]); sums[None] += every[0]; totals = {"n": len(every)')),
    "threshold equality": ({"inclusion", "total", "total n", "group first", "group first n"}, (ENGINE, '_NUMBERS = {"above": lambda a, b: a > b', '_NUMBERS = {"above": lambda a, b: a >= b')),
}


class MethodMutations(unittest.TestCase):
    """Each wrong method runs in its own copy of the plugin. Only the independent answer can show the error."""

    def run_copy(self, *edits, signal=None, rows=MUTANT_ROWS):
        with TemporaryDirectory() as folder:
            copy = Path(folder) / "plugin"
            keep = ("kit", "recipes", "profiles", "examples", "daily", "graph", "behavior_tests")
            for name in keep:
                shutil.copytree(ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy(ROOT / "factories.json", copy)

            def recipe_hash():
                return hashlib.sha256((copy / RECIPE).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            old = recipe_hash()
            for path, before, after in edits:
                text = (copy / path).read_bytes().decode("utf-8")
                self.assertEqual(text.count(before), 1, before)
                (copy / path).write_bytes(text.replace(before, after).encode("utf-8"))
            for path in ("recipes/catalog.json", "kit/calculations.py"):  # The changed method went through review.
                (copy / path).write_bytes((copy / path).read_bytes().replace(old.encode(), recipe_hash().encode()))
            spec = example() if signal is None else {**example(), "signal": signal}
            (copy / "work.json").write_text(json.dumps({"rows": rows, "request": request_for(spec)}), encoding="utf-8")
            done = subprocess.run([sys.executable, "-B", "-c", RUN], cwd=copy, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads((copy / "shown.json").read_text(encoding="utf-8"))

    def test_each_wrong_method_disagrees_with_the_blind_reference(self):
        for name, (expected, *edits) in MUTATIONS.items():
            with self.subTest(name):
                shown = self.run_copy(*edits, signal=SIGNAL if name == "threshold equality" else None,
                                      # The required example: here the flipped mean is still exactly 0.
                                      rows=[A, B, C, LATER] if name == "both signs flipped" else MUTANT_ROWS)
                self.assertEqual(shown["status"], "ok", shown["output"])
                comparison = shown["comparison"]
                self.assertEqual(comparison["outcome"], "disagreed")
                self.assertEqual({item["what"] for item in comparison["row_differences"]}, expected)

    def test_valid_methods_agree(self):
        """The shipped method, and a rewritten one that calculates the same."""
        rewritten = (RECIPE, "excess[event] = change - benchmark", "excess[event] = -(benchmark - change)")
        for name, edits, signal in (("shipped", (), None), ("shipped with a signal", (), SIGNAL), ("rewritten", (rewritten,), None)):
            with self.subTest(name):
                self.assertEqual(self.run_copy(*edits, signal=signal)["comparison"]["outcome"], "agreed")

    def test_a_wrong_method_alone_is_withheld_before_any_comparison(self):
        for name, (_, *edits) in MUTATIONS.items():
            alone = [edit for edit in edits if edit[0] == RECIPE]
            if alone:
                with self.subTest(name):
                    shown = self.run_copy(*alone)
                    self.assertEqual(shown["status"], "failed")
                    self.assertIn("differs from the approved specification", shown["output"]["error"])


class FixtureMethods(unittest.TestCase):
    """Costs and horizons do not exist in the paired-event method, so the smallest methods that have them are here."""

    def outcome(self, spec, rows, contribution):
        packet = {"packet_id": "fixture", "specification": spec, **blind.table(rows, list(rows[0]))}
        amounts = [contribution(row) for row in rows]
        mean = str(sum(amounts) / len(amounts))
        primary = {"rows": [{"row": number, "id": row["event_id"], "included": True, "group": "c", "contribution": str(amount)}
                            for number, (row, amount) in enumerate(zip(rows, amounts), 1)],
                   "totals": {"n": len(rows), "value": mean, "groups": {"c": {"n": len(rows), "value": mean}}}}
        return [item["what"] for item in blind.differences(primary, blind_reference.answer(packet), spec["tolerance"])]

    def test_an_omitted_cost(self):
        spec = {**example(eligible=False), "costs": {"kind": "deduct_per_event", "amount": "0.3"}}
        rows = [event("A", 1, 4, 1), event("B", 3, 2, 1)]

        def method(cost):
            return lambda row: Decimal(row["iv_after"]) - Decimal(row["iv_before"]) - Decimal(row["control_iv_change"]) - Decimal(cost)
        self.assertEqual(self.outcome(spec, rows, method("0.3")), [])
        self.assertEqual(self.outcome(spec, rows, method("0")), ["contribution", "contribution", "total", "group c"])

    def test_a_shifted_horizon(self):
        spec = {**example(eligible=False), "comparator": {"kind": "zero"}}
        spec["outcome"] = {**spec["outcome"], "before": "close_0", "after": "close_5"}
        paths = {"A": (10, 11, 12, 13, 14, 15, 17), "B": (20, 20, 20, 20, 20, 18, 16)}
        rows = [{"event_id": name, "cohort": "c", **{f"close_{day}": str(price) for day, price in enumerate(path)}} for name, path in paths.items()]

        def method(horizon):
            return lambda row: Decimal(row[f"close_{horizon}"]) - Decimal(row["close_0"])
        self.assertEqual(self.outcome(spec, rows, method(5)), [])
        # The extra day adds 2 to one event and takes 2 from the other, so the mean alone would look right.
        self.assertEqual(self.outcome(spec, rows, method(6)), ["contribution", "contribution"])

    def test_the_reference_itself(self):
        """The reference against numbers worked out by hand: +2, -2, mean 0, and C left out."""
        packet = {"packet_id": "p", "specification": example(), **blind.table((A, B, C), list(A))}
        answer = blind_reference.answer(packet)
        self.assertEqual([(row["id"], row["included"], Fraction(row.get("contribution", "0"))) for row in answer["rows"]],
                         [("A", True, 2), ("B", True, -2), ("C", False, 0)])
        self.assertEqual((answer["totals"]["n"], Fraction(answer["totals"]["value"])), (2, 0))

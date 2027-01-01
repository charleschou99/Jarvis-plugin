"""Methods of a person's own, from a folder outside the plugin. The methods and all data here are made up."""
from contextlib import closing, redirect_stderr, redirect_stdout
import csv
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from kit import archive, datasets, engine, exposure, gate, methods, monitoring, profiles, scope, standing, study  # noqa: E402
import run as run_command  # noqa: E402
from kit.store import Journal  # noqa: E402
from tests.test_bundle import launches_server  # noqa: E402

MEASURE = "Index return over the hold: exit close minus entry close, minus the round-trip cost."
CODE = '''"""Made-up closing gap.

Average the exit close minus the entry close, minus the round-trip cost.
"""
from decimal import Decimal

{canary}
def evaluate(order, rows):
    """Average gain of all holds."""
    cost = Decimal(order["approved"].get("round_trip_cost") or "0")
    gains = [Decimal(row["exit_close"]) - Decimal(row["entry_close"]) - cost for row in rows]
    return {{"question": order["question"], "unit": order["unit"], "n": len(gains),
            "metrics": [{{"key": "mean", "label": "Mean gain", "value": str(sum(gains) / len(gains)), "unit": order["unit"]}}], "limitations": ["Made up."]}}
'''
SETTINGS = {"id": "made-up-gap", "module": "made_up_gap", "measure": MEASURE, "benchmark": {"kind": "zero"}, "outputs": ["Mean gain"], "required_inputs": ["entry_date", "exit_date", "entry_close", "exit_close"],
            "entry_column": "entry_date", "session_column": "exit_date", "checks": ["Compare with a calculation by hand."]}
ENTRY = {"id": "made-up-gap", "version": "1", "status": "challenge", "name": "made-up closing gap", "study_type": "event", "asset_classes": ["equity-indexes"],
         "measure": MEASURE, "units": ["index points"], "benchmarks": ["zero"], "roles": ["entry_close", "exit_close"], "column_roles": ["entry_column", "session_column"],
         "split": "chronological", "evidence": ["synthetic"]}
# The fourth hold begins before the cutoff and ends after it, so it belongs to neither side.
ROWS = "entry_date,exit_date,entry_close,exit_close\n" + "".join(f"2031-01-{a:02},2031-01-{b:02},{x},{y}\n" for a, b, x, y in (
    (1, 3, 100, 104), (3, 5, 104, 103), (5, 7, 103, 109), (7, 12, 109, 900), (12, 14, 111, 118), (14, 16, 118, 117)))
IDEA = {"question": "Does the S&P 500 index gain over two sessions?", "hypothesis": "The S&P 500 index gains over two sessions.", "population": "Two-session holds of the S&P 500 index",
        "universe": "S&P 500 index", "window": "January 2031", "metric": MEASURE, "benchmark": {"kind": "zero"}, "test": "Average the gain of all holds.", "risk": "Few holds",
        "deliverable": "Mean gain", "unit": "index points"}


def fingerprint(text):
    return sha256(text.encode()).hexdigest()


class Private(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.top = Path(scratch.name).resolve()
        self.folder, self.state, self.canary = self.top / "methods", self.top / "records", self.top / "it-ran"
        self.folder.mkdir()
        self.code = CODE.format(canary=f"open({str(self.canary)!r}, 'a').close()")
        (self.top / "gaps.csv").write_text(ROWS, encoding="utf-8", newline="\n")
        (self.top / "datasets.json").write_text(json.dumps({"gaps": {
            "kind": "observations", "path": str(self.top / "gaps.csv"), "source": "Made up", "version": "1", "evidence": "synthetic", "asset_class": "equity-indexes",
            "sha256": fingerprint(ROWS)}}), encoding="utf-8")
        environment = patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state), "JARVIS_DATASETS_FILE": str(self.top / "datasets.json")})
        environment.start()
        self.addCleanup(environment.stop)
        for name in methods.SETTINGS:
            os.environ.pop(name, None)

    def write(self, *, code=None, raw=None, settings=SETTINGS, module="made_up_gap", file="made-up-gap.json", entries=None, **changes):
        """Fill the folder and return the catalog text. ``changes`` go into the entry of the catalog."""
        code, settings = raw or (code or self.code).encode(), json.dumps(settings)
        (self.folder / f"{module}.py").write_bytes(code)
        (self.folder / file).write_text(settings, encoding="utf-8", newline="\n")
        entry = {**ENTRY, "implementations": [sha256(code).hexdigest()], "recipe": {"file": file, "sha256": fingerprint(settings)}, **changes}
        catalog = json.dumps({"schema": "jarvis-method-catalog/1", "methods": {module: entry, **(entries or {})}})
        (self.folder / "catalog.json").write_text(catalog, encoding="utf-8", newline="\n")
        return catalog

    def use(self, catalog=None, folder=None):
        os.environ.update({methods.FOLDER_ENV: str(folder or self.folder), methods.PIN_ENV: fingerprint(catalog or (self.folder / "catalog.json").read_text(encoding="utf-8"))})

    def frame(self, method=SETTINGS):
        return server.jarvis_frame_brief(request=server.ResearchRequest(**IDEA, analysis_method=method), topic="index-options")

    def order(self):
        draft = self.frame()
        self.assertEqual((draft["output"]["readiness"], draft["output"]["execution_readiness"]), ("review", "ready"))
        approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
        return server.jarvis_create_work_order(approval["approval_id"])["run_id"]

    def trained(self):
        order = self.order()
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        return order, server.jarvis_run_study(order, "gaps")

    def found(self, run):
        return server.jarvis_recall(run_id=run["run_id"])["findings"][0]

    def builtin_works(self):
        method = {"id": "paired-event-change", "module": "paired_event_change"}
        self.assertEqual(scope.cataloged(profiles.bind_method(method))["status"], "approved")
        self.assertIn("confirmed", scope.capabilities("paired_event_change")["grades"])
        self.assertTrue(methods.source("daily_range_gap"))

    def ledger_order(self, unit="percent"):
        config = dict(SETTINGS, instrument_column="symbol", required_inputs=SETTINGS["required_inputs"] + ["symbol", "a", "b", "c"],
                      period_costs={"series": "book", "scale": 100, "columns": {"turnover": "a", "holding": "b", "liquidation": "c"}})
        self.use(self.write(settings=config))
        method = profiles.bind_method(config)
        return {"analysis_method": method, "approved": dict(IDEA, analysis_method=method), "unit": unit}

    @staticmethod
    def ledger(*periods):
        """``periods`` are (weight, gross, cost, net), one for each odd day of January. The quotes are the same in every period."""
        rows = [dict(symbol="A", exit_date=f"2031-01-{2 * number + 3:02}", a=".01", b=".02", c=".03") for number in range(len(periods))]
        table = [dict(exit=row["exit_date"], gross=gross, cost=cost, net=net, weights={"A": weight})
                 for row, (weight, gross, cost, net) in zip(rows, periods)]
        mean = str(sum(float(item["net"]) for item in table) / len(table))
        return rows, dict(n=len(table), periods={"book": table}, book={"mean": mean})


class InUse(Private):
    def test_recurring_mean_is_compared_with_the_full_charge_and_cutoff(self):
        from fractions import Fraction
        from kit import checks

        order = self.ledger_order()
        for places in (18, 60, 200):
            digits = "3" * places
            cutoff = "3." + digits
            order["approved"]["validation_criteria"] = {"mean_excess_above": cutoff, "min_sample_size": 1}
            with self.subTest(places=places):
                # Three equal net returns, charged 3, 2 and 5. The mean fee is just above the net.
                rows, output = self.ledger(*[("1", f"{3 + fee}.{digits}", str(fee), cutoff) for fee in (3, 2, 5)])
                output["book"]["mean"] = cutoff
                warning, = [x for x in checks._costs(order, rows, output, {}) if x["code"] == "edge_dies_at_double_cost"]
                shown = {k: Fraction(str(v)) for k, v in json.loads(json.dumps(warning["evidence"])).items()}
                self.assertEqual(shown["net_mean"], Fraction(cutoff))
                self.assertLess(shown["net_mean"], shown["cost"])
                self.assertLess(shown["net_mean_at_double_cost"], 0)
                # Now the net matches each fee. The two displayed means must tie and both clear the cutoff.
                rows, output = self.ledger(*[("1", str(2 * fee), str(fee), str(fee)) for fee in (3, 2, 5)])
                output["book"]["mean"] = cutoff + "3"
                warning, = [x for x in checks._costs(order, rows, output, {}) if x["code"] == "edge_dies_at_double_cost"]
                self.assertEqual(warning["evidence"]["net_mean"], warning["evidence"]["cost"])
                mean = Fraction(checks.display_mean(order, Fraction(10, 3)))
                self.assertGreater(mean, Fraction(cutoff))
                self.assertGreater(Fraction(str(warning["evidence"]["net_mean"])), Fraction(cutoff))

    def test_double_cost_warning_uses_the_unrounded_net_and_charges(self):
        from decimal import Decimal
        from kit import checks

        order = self.ledger_order()
        for fee_delta in map(Decimal, ("0", "1e-17", "-1e-17")):
            # Equal weights. First cost is 3, second cost is 5 plus the change in liquidation.
            cost = 4 + fee_delta
            order["approved"]["validation_criteria"] = {"mean_excess_above": str(cost), "min_sample_size": 1}
            for gain in map(Decimal, ("0", "1e-17", "-1e-17")):
                with self.subTest(fee=fee_delta, gain=gain):
                    net = cost + gain
                    last = 5 + 2 * fee_delta
                    rows, output = self.ledger(("1", str(net + 3), "3", str(net)), ("1", str(net + last), str(last), str(net)))
                    rows[1]["c"] = str((3 + 2 * fee_delta) / 100)
                    output["book"]["mean"] = str(net)
                    warnings = [item for item in checks._costs(order, rows, output, {}) if item["code"] == "edge_dies_at_double_cost"]
                    self.assertEqual(len(warnings), int(gain <= 0))
                    if warnings:
                        self.assertIn("charged twice", warnings[0]["statement"])
                        evidence = json.loads(json.dumps(warnings[0]["evidence"]))
                        self.assertEqual(Decimal(str(evidence["net_mean"])), net)
                        self.assertEqual(Decimal(str(evidence["cost"])), cost)
                        self.assertEqual(Decimal(str(evidence["net_mean_at_double_cost"])), gain)

    def test_period_screens_keep_the_result_on_the_correct_side_of_each_limit(self):
        from decimal import Decimal
        from kit import answer, checks, readiness, views

        order = self.ledger_order()
        method = order["analysis_method"]
        for limit in map(Decimal, ("0", "1", "0.12345678901234568", "1.00000000000000001")):
            criteria = {"mean_excess_above": str(limit), "min_sample_size": 1}
            order["approved"]["validation_criteria"] = criteria
            for change in map(Decimal, ("-1e-17", "0", "1e-17")):
                mean = limit + change
                rows, output = self.ledger(("1", str(6 + mean), "6", str(mean)))
                output["book"]["mean"] = str(mean)
                run = {"input": {"rows": rows}, "output": output}
                result = checks.period_result(order, rows, output)
                record = {"method": method, "result": result, "validation_criteria": criteria}
                view = views._generic_projection(record, {"method": method})
                text = views._generic_text_lines({"runs": [view]})[4].split(": ")[1].split()[0]
                decision = answer.read(order, rows, output, 1)
                self.assertEqual(Decimal(str(decision["above"])), limit)
                for channel, value in (("view", text), ("readiness", readiness._result(run, order)["mean"]),
                                       ("answer", decision["mean"]), ("statement", decision["statement"].split()[3])):
                    with self.subTest(channel=channel, limit=limit, change=change):
                        self.assertEqual(Decimal(value).compare(0), mean.compare(0))
                        self.assertEqual(Decimal(value).compare(limit), change.compare(0))
                self.assertFalse(decision["clear"])

    def test_challenge_cannot_extend_its_own_evidence_or_mix_in_registered_inputs(self):
        self.use(self.write(evidence=["synthetic", "operator_registered"]))
        order = self.order()
        self.assertEqual(scope.capabilities("made_up_gap")["grades"], ["exploratory"])
        manifest = self.top / "datasets.json"
        catalog = json.loads(manifest.read_text(encoding="utf-8"))
        for name in ("ledger", "marks"):
            catalog[name] = dict(catalog["gaps"], kind=name)
        for name in catalog:
            with self.subTest(source=name):
                manifest.write_text(json.dumps({k: dict(v, evidence="operator_registered" if k == name else "synthetic")
                                                for k, v in catalog.items()}), encoding="utf-8")
                with self.assertRaises(scope.ScopeError) as refusal:
                    engine.operate(self.state, "study", parent=order, dataset_id="gaps", ledger_dataset_id="ledger", marks_dataset_id="marks")
                self.assertEqual(refusal.exception.code, "source_class")
                self.assertFalse(self.canary.exists())

    def test_an_input_that_is_not_registered_is_named_and_uses_nothing(self):
        self.use(self.write())
        order = self.order()
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        manifest = self.top / "datasets.json"
        catalog = json.loads(manifest.read_text(encoding="utf-8"))
        for name in ("ledger", "marks"):
            catalog[name] = dict(catalog["gaps"], kind=name)
        manifest.write_text(json.dumps(catalog), encoding="utf-8")
        cases = {"missing observations": ("nothing", None, None), "missing ledger": ("gaps", "nothing", "marks"), "missing marks": ("gaps", "ledger", "nothing"),
                 "observations of another kind": ("ledger", None, None), "ledger of another kind": ("gaps", "marks", "marks"),
                 "marks of another kind": ("gaps", "ledger", "ledger")}
        for name, (observations, ledger, marks) in cases.items():
            with self.subTest(name, through="server"), self.assertRaises(server.ToolError) as refusal:
                server.jarvis_run_study(order, observations, ledger, marks)
            self.assertIn("dataset ID", str(refusal.exception))
            with self.subTest(name, through="terminal"):
                given = ["study", order, "--dataset-id", observations, *(("--ledger-dataset-id", ledger, "--marks-dataset-id", marks) if ledger else ())]
                out, wrong = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(wrong):
                    self.assertEqual(run_command.main(["--state", str(self.state), "--trace", "off", *given]), 1)
                self.assertNotIn("Traceback", out.getvalue() + wrong.getvalue())
                # A name that is not on the list stops at the preflight, as before. A name of the wrong kind is told as unknown.
                expected = "preflight_failed" if "nothing" in (observations, ledger, marks) else "dataset_unknown"
                self.assertEqual(json.loads(out.getvalue())["output"]["code"], expected)
        with self.subTest("later data"), self.assertRaises(server.ToolError) as refusal:
            server.jarvis_run_study(order, "nothing", partition="confirmation")
        self.assertIn("Unknown dataset ID: nothing.", str(refusal.exception))
        # A combination that no study takes is another refusal, and it uses nothing either.
        for given in ((None, None, None), ("gaps", "ledger", None), ("gaps", None, "marks")):
            with self.subTest(given=given), self.assertRaisesRegex(server.ToolError, "Provide dataset_id"):
                server.jarvis_run_study(order, *given)
        self.assertFalse(self.canary.exists())
        with closing(Journal.reader(self.state).db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dataset_partitions WHERE id IN "
                                        "(SELECT json_extract(record,'$.partitions.holdout.partition_id') FROM dataset_splits)").fetchone()[0], 0)
            self.assertFalse(exposure._location(Journal.reader(self.state))[0].is_file())
        self.assertEqual(server.jarvis_run_study(order, "gaps")["status"], "ok")

    def test_the_scope_decision_names_an_input_that_has_left_the_list(self):
        """The list of datasets is read again for this decision, so a name can be gone by then."""
        self.use(self.write())
        order = self.order()
        db = Journal(self.state)
        with closing(db.db):
            for field in ("dataset_id", "ledger_dataset_id", "marks_dataset_id"):
                given = SimpleNamespace(action="study", state=self.state, bundled_only=False, dataset_id="gaps",
                                        ledger_dataset_id=None, marks_dataset_id=None)
                setattr(given, field, "nothing")
                with self.subTest(field), self.assertRaises(ValueError) as refusal:
                    engine.decide_scope(given, db, order, {})
                self.assertEqual(refusal.exception.code, "dataset_unknown")

    def test_period_costs_need_reviewed_settings_and_a_balanced_ledger(self):
        from kit import answer, checks, plan, readiness
        config = dict(SETTINGS, instrument_column="symbol", required_inputs=SETTINGS["required_inputs"] + ["symbol", "a", "b", "c"],
                      period_costs={"series": "book", "scale": 100, "columns": {"turnover": "a", "holding": "b", "liquidation": "c"}})
        claim = {"result_type": "return_after_costs", "study_type": "event"}
        self.assertTrue(plan._cannot_show(claim, IDEA, config))
        self.use(self.write(settings=config))
        method = profiles.bind_method(config)
        brief = dict(IDEA, analysis_method=method)
        order = {"analysis_method": method, "approved": brief, "unit": "index points"}
        self.assertIsNone(plan._cannot_show(claim, brief, method))
        self.assertTrue(plan._cannot_show(claim, dict(brief, round_trip_cost="1"), method))
        self.assertTrue(plan._cannot_show(claim, brief, dict(method, implementation_sha256="0" * 64)))
        self.assertTrue(plan._cannot_show(claim, brief, dict(method, instrument_column="other")))
        rows = [dict(symbol="A", exit_date=day, a=".01", b=".02", c=".03") for day in ("2031-01-03", "2031-01-05")]
        # Enter, reverse and liquidate. Each period earns five points before costs.
        first = dict(exit=rows[0]["exit_date"], gross="5", net="2", cost="3", weights={"A": "1"})
        last = dict(exit=rows[1]["exit_date"], gross="5", net="-2", cost="7", weights={"A": "-1"})
        result = dict(n=2, periods={"book": [first, last]}, book={"mean": "0"})
        self.assertEqual(checks._period_charges(order, rows, result), ([3, 7], 0))
        self.assertEqual(answer.charged(order, result, rows), "after costs")
        self.assertEqual(answer.charged(order, result), "costs unverified")
        shown = readiness._result({"input": {"rows": rows}, "output": result}, order)
        self.assertEqual((shown["costs"], float(shown["mean"]), shown["interval_95"]), ("after costs", 0, None))
        self.assertIn("edge_dies_at_double_cost", [item["code"] for item in checks._costs(order, rows, result, {})])
        for bad in ([first], [last, first], [first, first], [first, dict(last, cost="6")],
                    [first, dict(last, net="-1")], [first, dict(last, weights={"A": "1"})],
                    [first, dict(last, weights={})], [first, dict(last, cost="NaN")]):
            with self.subTest(bad=bad):
                found = checks.run(order, rows, dict(result, periods={"book": bad}), context={})
                self.assertTrue(any(item["evidence"].get("check") == "costs_wrong" for item in checks.blockers(found)))
        for changed in (dict(result, n=1), dict(result, book={"mean": "1"})):
            self.assertEqual(answer.charged(order, changed, rows), "costs unverified")
            with self.assertRaises(checks.Unreadable):
                checks._period_charges(order, rows, changed)
        for rate in ("0", "-1", ".02"):
            with self.assertRaises(checks.Unreadable):
                checks._period_charges(order, [dict(rows[0], a=rate), rows[1]], result)

    # Flat, entry, exit, flat, entry with the final liquidation. By hand: 100 * (.01 + .02) = 3, 100 * .01 = 1, 100 * (.01 + .02 + .03) = 6.
    FLAT = ("0", "0", "0", "0")
    BOOK = (FLAT, ("1", "5", "3", "2"), ("0", "0", "1", "-1"), FLAT, ("1", "10", "6", "4"))

    def test_a_period_without_a_position_or_a_trade_costs_nothing(self):
        from kit import answer, checks, readiness
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        self.assertEqual(checks._period_charges(order, rows, result), ([0, 3, 1, 0, 6], 1))
        self.assertEqual(answer.charged(order, result, rows), "after costs")
        shown = readiness._result({"input": {"rows": rows}, "output": result}, order)
        self.assertEqual((shown["mean"], shown["costs"]), ("1", "after costs"))
        # What was stated for a trade is compared with the periods that pay, not with the flat ones. The mean cost counts them all.
        found = checks.run(order, rows, result, context={"cost_basis": "3 percent for a round trip."})
        self.assertEqual([item for item in checks.blockers(found) if item["code"] == "costs_wrong" or item["evidence"].get("check") == "costs_wrong"], [])
        double, = [item for item in found if item["code"] == "edge_dies_at_double_cost"]
        self.assertEqual((double["evidence"]["net_mean"], double["evidence"]["cost"]), (1, 2))

    def test_no_charge_is_left_out_of_a_period_that_holds_or_trades(self):
        from kit import answer, checks
        order, held = self.ledger_order(), ("1", "5", "3", "2")
        flat = self.FLAT
        cases = {"a free entry": (flat, ("1", "5", "0", "5"), flat),
                 "a free exit": (held, ("0", "0", "0", "0"), flat),
                 "a free holding that did not change": (held, ("1", "5", "0", "5"), ("0", "0", "1", "-1")),
                 "a free final liquidation": (held, ("1", "5", "0", "5")),
                 "a final liquidation that is left out": (held, ("1", "5", "2", "3")),
                 "a charge without a position": (flat, ("0", "0", "1", "-1"), held),
                 "a return without a position": (flat, ("0", "5", "0", "5"), held),
                 "a free entry hidden by a net that agrees with it": (flat, ("1", "0", "0", "0"), flat)}
        for name, periods in cases.items():
            with self.subTest(name):
                rows, result = self.ledger(*periods)
                self.assertEqual(answer.charged(order, result, rows), "costs unverified")
                with self.assertRaises(checks.Unreadable):
                    checks._period_charges(order, rows, result)
        rows, result = self.ledger(*self.BOOK)
        table = result["periods"]["book"]
        cases = {"a quote of zero in a flat period": ([dict(rows[0], a="0"), *rows[1:]], result),
                 "a missing quote in a flat period": ([dict(rows[0], b=""), *rows[1:]], result),
                 "no quote for a flat period": (rows[1:], result),
                 "a flat period twice": (rows, dict(result, n=6, periods={"book": [table[0], *table]})),
                 "another unit than the scale": (rows, result)}
        for name, (given, told) in cases.items():
            with self.subTest(name), self.assertRaises(checks.Unreadable):
                checks._period_charges(dict(order, unit="basis points") if "unit" in name else order, given, told)
        self.assertEqual(checks._period_charges(dict(order, unit="index points"), rows, result)[0], [0, 3, 1, 0, 6])

    def test_periods_are_in_the_order_of_dates_and_not_of_texts(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(("1", "5", "3", "2"), ("1", "5", "5", "0"))
        self.assertEqual(checks._period_charges(order, rows, result), ([3, 5], 1))
        # As texts, "2/1/2031" comes after "10/1/2031", and the trade of the first period would be charged to the second.
        for row, item, day in zip(rows, result["periods"]["book"], ("10/1/2031", "2/1/2031")):
            row["exit_date"] = item["exit"] = day
        with self.assertRaises(checks.Unreadable):
            checks._period_charges(order, rows, result)

    def test_a_period_result_has_no_interval_and_is_never_clear(self):
        from kit import answer, plan, readiness, views
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        words = "No 95% interval is available for these period returns."
        # The method may also give its own mean and an interval of its own. Neither becomes a range of Jarvis.
        for told in (result, dict(result, mean_excess_change="1", interval_95=["0.5", "1.5"])):
            found = answer.read(order, rows, told, 1)
            self.assertEqual((found["mean"], found["interval_95"], found["standard_errors_above"], found["mark"], found["required_mean"], found["clear"]),
                             ("1", None, None, None, None, False))
            self.assertIn(words, found["statement"])
            self.assertIn("after costs", found["statement"])
        unreconciled = answer.read(order, rows, dict(result, book={"mean": "2"}), 1)
        self.assertEqual((unreconciled["mean"], unreconciled["clear"]), (None, False))
        self.assertNotIn("after costs", unreconciled["statement"])
        shown = readiness._result({"input": {"rows": rows}, "output": result}, order)
        self.assertEqual((shown["mean"], shown["interval_95"], shown["interval_note"]), ("1", None, words))
        screen = readiness.markdown({
            "result": shown, "highest_grade": {"statement": "Exploratory."}, "claim": "estimate", "hypothesis": "H", "question": "Q", "result_type": None, "shows": None,
            "approved_at": "2031-01-01", "approved_by": "Ana", "design_sha256": "0" * 64, "data_version": "made up", "study_type": "event", "power": None,
            "criteria": {"min_sample_size": 2, "mean_excess_above": "0"}, "attempts": {"statement": "One."}, "earlier_work": "", "custody": {"gaps": {"stage": "open", "statement": "Open."}},
            "review": None, "blockers": [], "warnings": [], "notes": [], "stage": "blocked"})
        training, = [line for line in screen.splitlines() if line.startswith("**Training result**")]
        self.assertIn(words, training)
        self.assertNotIn("95% range", screen)
        self.assertNotIn("not known, because the brief has no evidence plan", screen)
        self.assertNotIn("standard errors", screen)
        self.assertIn(words, plan.shows(order["approved"]))
        self.assertIn(words, views._caveats({"shows": plan.shows(order["approved"])}))
        self.assertIsNone(plan.shows(dict(order["approved"], analysis_method=SETTINGS)))

    def test_a_whole_study_with_period_costs_says_everywhere_that_there_is_no_range(self):
        code = '''"""Made-up held book.

Hold one unit and pay what the quotes say.
"""


def evaluate(order, rows):
    """One period for each row."""
    periods = []
    for number, row in enumerate(rows):
        a, b, c = (float(row[name]) for name in ("a", "b", "c"))
        cost = 100 * ((a if number == 0 else 0) + b + (c if number == len(rows) - 1 else 0))
        gross = float(row["exit_close"]) - float(row["entry_close"])
        periods.append({"exit": row["exit_date"], "gross": gross, "cost": cost, "net": gross - cost, "weights": {row["symbol"]: 1}})
    mean = sum(item["net"] for item in periods) / len(periods)
    return {"question": order["question"], "unit": order["unit"], "n": len(periods), "book": {"mean": mean}, "periods": {"book": periods},
            "metrics": [{"key": "mean", "label": "Mean return after costs", "value": str(mean), "unit": order["unit"]}], "limitations": ["Made up."]}
'''
        lines = ROWS.strip().splitlines()
        text = "\n".join([lines[0] + ",symbol,a,b,c", *(line + ",A,.01,.02,.03" for line in lines[1:])]) + "\n"
        (self.top / "gaps.csv").write_text(text, encoding="utf-8", newline="\n")
        manifest = json.loads((self.top / "datasets.json").read_text(encoding="utf-8"))
        manifest["gaps"]["sha256"] = fingerprint(text)
        (self.top / "datasets.json").write_text(json.dumps(manifest), encoding="utf-8")
        config = dict(SETTINGS, instrument_column="symbol", required_inputs=SETTINGS["required_inputs"] + ["symbol", "a", "b", "c"],
                      period_costs={"series": "book", "scale": 100, "columns": {"turnover": "a", "holding": "b", "liquidation": "c"}})
        self.use(self.write(code=code, settings=config, units=["percent"], column_roles=ENTRY["column_roles"] + ["instrument_column"]))
        idea = dict(IDEA, unit="percent", analysis_method=config)
        draft = server.jarvis_frame_brief(request=server.ResearchRequest(**idea), topic="index-options")
        approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
        order = server.jarvis_create_work_order(approval["approval_id"])["run_id"]
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        run = server.jarvis_run_study(order, "gaps")
        words = "No 95% interval is available for these period returns."
        self.assertEqual((run["status"], run["shows"]), ("ok", words))
        self.assertEqual(server.jarvis_get_run(run["run_id"])["shows"], words)
        self.assertIn(words, json.dumps(server.jarvis_recall(run_id=run["run_id"])))
        self.assertIn(words, server.jarvis_view_evidence(run_ids=[run["run_id"]], view="generic_metrics").content[0].text)
        checked = server.jarvis_check_study(run["run_id"])
        self.assertIn(words, checked["screen"])
        self.assertIsNone(checked["power"])
        self.assertNotIn("95% range", checked["screen"])

    def test_comparison_series_cannot_replace_the_reviewed_mean(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        approved = dict(key="book_mean", label="Mean return after costs", value="1", unit="percent")
        comparison = dict(approved, key="other_book_mean", label="Other book: mean after costs", value="2")
        result["periods"]["other_book"] = [dict(p, net="9", gross="15") if i == 4 else p for i, p in enumerate(result["periods"]["book"])]
        result["other_book"] = {"mean": "2"}
        self.assertEqual(checks._period_charges(order, rows, dict(result, metrics=[approved, comparison]))[1], 1)
        for metrics in ([comparison], [comparison, approved], [approved, dict(comparison, label="Mean of other book")], [approved, dict(comparison, label="Mean after fees")],
                        [approved, dict(comparison, label="MEAN RETURN AFTER COSTS.")]):
            with self.subTest(metrics=metrics), self.assertRaises(checks.Unreadable):
                checks._period_charges(order, rows, dict(result, metrics=metrics))

    def test_aliases_cannot_present_gross_as_net(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        approved = dict(key="mean", label="Mean return after costs", value="1", unit="percent")
        net = dict(approved, key="book_net_mean", label="Mean return after fees")
        extra = dict(approved, key="book_maximum_drawdown", label="Maximum drawdown", unit="%", value="3")
        result["book"].update(net_mean="1", maximum_drawdown="3", returns="3")
        self.assertEqual(checks._period_charges(order, rows, dict(result, metrics=[net, extra]))[1], 1)
        for wrong in (dict(net, value="3"), dict(net, unit="%", value="3"), dict(extra, key="book_returns", label="Return after costs"),
                      dict(extra, value="4"), dict(extra, key="avg", label="Mean P&L"),
                      dict(extra, key="mean_before_costs", unit="percent", label="Net mean before costs")):
            with self.subTest(wrong=wrong), self.assertRaises(checks.Unreadable):
                checks._period_charges(order, rows, dict(result, metrics=[approved, wrong]))
        result["book"]["net_mean"] = "3"
        with self.assertRaises(checks.Unreadable):
            checks._period_charges(order, rows, dict(result, metrics=[approved]))

    def test_period_means_have_one_value_and_one_unit(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        metric = dict(key="book_mean", label="Mean monthly return after costs", unit=order["unit"], value="1.00")
        gross = dict(metric, key="book_mean_before_costs", label="Mean monthly return before costs", value="3")
        other = dict(metric, key="other_book_mean", label="Other book: mean after costs", value="2")
        # One other strategy and the gross figure are not the reviewed series.
        result["periods"]["other_book"] = [dict(p, net="9", gross="15") if i == 4 else p for i, p in enumerate(result["periods"]["book"])]
        result["other_book"] = {"mean": "2"}
        result.update(unit=order["unit"], criteria={"mean": "1"}, metrics=[metric, gross, other])
        self.assertEqual(checks._period_charges(order, rows, result)[1], 1)
        for bad in (dict(metric, value="3"), dict(metric, key="mean", value="-1"),
                    dict(metric, key="net_mean", value="NaN"), dict(metric, key="other", value="3"),
                    dict(metric, unit="basis points"), dict(metric, value=True),
                    dict(gross, label=metric["label"]), dict(other, value="3"), dict(gross, value="4"),
                    dict(metric, key="avg_net", label="Average post-cost return", value="3"),
                    dict(metric, key="mean_return_after_costs", label="Mean return after fees", value="3")):
            with self.subTest(metric=bad), self.assertRaises(checks.Unreadable):
                checks._period_charges(order, rows, dict(result, metrics=[gross, bad]))
        for change in ({"criteria": {"mean": "3"}}, {"unit": "basis points"}, {"metrics": [metric, dict(metric, value="3")]}):
            with self.subTest(change=change), self.assertRaises(checks.Unreadable):
                checks._period_charges(order, rows, dict(result, **change))

    def test_an_auxiliary_mean_needs_a_full_ledger(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        result["metrics"] = [dict(key="shadow_mean", label="Mean return after costs", unit="percent", value="3")]
        result["shadow"] = {"mean": "3"}
        result["periods"]["shadow"] = [dict(result["periods"]["book"][0], net="3")]
        with self.assertRaises(checks.Unreadable):
            checks._period_charges(order, rows, result)

    def test_a_reported_mean_of_its_own_agrees_with_the_ledger(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*self.BOOK)
        self.assertEqual(checks._period_charges(order, rows, dict(result, mean_excess_change="1"))[1], 1)
        for other in ("2", "NaN", True):
            with self.subTest(other=other), self.assertRaises(checks.Unreadable):
                checks._period_charges(order, rows, dict(result, mean_excess_change=other))

    def test_a_whole_study_and_what_stays_when_the_code_goes(self):
        self.write()
        self.use()
        order, run = self.trained()
        # By hand: 4, -1 and 6. The hold that crosses the cutoff would have made it 200.
        self.assertEqual(run["output"]["metrics"][0]["value"], "3")
        self.assertEqual([item["source_row"] for item in self.split()["intervals"]["purged"]], [4])
        first = self.found(run)
        self.assertEqual((first["evidence_status"], first["result"]), ("verified", run["output"]))
        self.assertEqual(scope.capabilities("made_up_gap")["grades"], ["exploratory"])
        with closing(Journal.reader(self.state).db) as db:
            names = json.loads(db.execute("SELECT body FROM method_archive WHERE kind='manifest'").fetchone()[0])
        self.assertEqual((names["recipe"], names["files"]["recipes/made_up_gap.py"]), ("recipes/made_up_gap.py", fingerprint(self.code)))

        def gone():
            shutil.move(self.folder, self.top / "moved")

        def back():
            shutil.move(self.top / "moved", self.folder)

        def changed():
            (self.folder / "made_up_gap.py").write_text(self.code.replace("- cost for", "+ cost for"), encoding="utf-8", newline="\n")

        def forgotten():
            self.write()
            for name in methods.SETTINGS:
                os.environ.pop(name)

        for name, step in (("gone", gone), ("changed", lambda: (back(), changed())), ("not set up", forgotten)):
            with self.subTest(name):
                step()
                with self.assertRaises(server.ToolError):
                    server.jarvis_run_study(order, "gaps")
                found = self.found(run)
                self.assertEqual((found["evidence_status"], found["result"], found["replay"]["runtime"]), ("verified", run["output"], "archived"))
                with patch.dict(os.environ, {"JARVIS_ARCHIVED_REPLAY": "0"}):
                    found = self.found(run)
                    self.assertEqual((found["evidence_status"], found["result"]), ("unavailable", None))
                self.builtin_works()
        self.use()
        self.assertEqual(self.found(run), first)

    def split(self):
        with closing(Journal.reader(self.state).db) as db:
            return json.loads(db.execute("SELECT record FROM dataset_splits WHERE dataset_id='gaps'").fetchone()[0])

    def test_the_split_stays_whatever_happens_to_the_method(self):
        self.write()
        self.use()
        _, run = self.trained()
        self.assertEqual(datasets.registry(ROOT)["gaps"]["evidence"], "synthetic")
        before = self.split()
        os.environ.pop(methods.FOLDER_ENV)
        os.environ.pop(methods.PIN_ENV)
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        self.assertEqual(self.split(), before)

    def test_a_split_never_misses_the_holding_periods_of_a_method_that_cannot_be_read(self):
        catalog = self.write()
        rule = {"kind": "chronological", "date_column": "exit_date", "training_through": "2031-01-08"}
        columns = next(csv.reader(io.StringIO(ROWS)))
        self.use()
        self.assertIn(("entry_date", "exit_date"), datasets._periods(ROOT, columns, rule))
        for name, harm in (("changed", lambda: (self.folder / "made-up-gap.json").write_text("{}", encoding="utf-8")), ("missing", (self.folder / "made-up-gap.json").unlink),
                           ("no catalog", (self.folder / "catalog.json").unlink)):
            with self.subTest(name):
                harm()
                self.use(catalog)
                with self.assertRaisesRegex(server.ToolError, "private methods cannot be used now"):
                    server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        self.assertEqual(datasets._periods(ROOT, columns, {"kind": "user_hash", "user_column": "x", "training_percent": 70}), [])

    def test_a_withdrawn_private_method_does_not_run(self):
        self.write()
        self.use()
        for subject in ("made_up_gap", fingerprint(self.code)):
            with self.subTest(subject), patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.top / f"records-{len(subject)}")}):
                order, run = self.trained()
                standing.withdraw(server.state_dir(), kind="method", subject=subject, reason="It is made up.", by="SYNTHETIC TEST")
                with self.assertRaisesRegex(server.ToolError, "withdrawn"):
                    server.jarvis_run_study(order, "gaps")
                self.assertIn("withdrawn", json.dumps(self.found(run)["standing"]))

    def test_an_approval_does_not_move_to_other_code(self):
        self.write()
        self.use()
        order = self.order()
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        self.write(code=self.code.replace("Average gain", "Mean gain"))  # Reviewed too, but nobody approved this design with it.
        self.use()
        with self.assertRaises(server.ToolError):
            server.jarvis_run_study(order, "gaps")

    def test_what_was_approved_for_one_version_of_a_method_authorizes_no_other(self):
        """Both versions are reviewed and in the catalog, so only what a person approved keeps them apart. Then the older one comes back."""
        first, second = self.code, self.code.replace("sum(gains) / len(gains)", "2 * sum(gains) / len(gains)")

        def use(code):
            self.write(code=code, implementations=[fingerprint(first), fingerprint(second)])
            self.use()

        def refused(*calls):
            for call, argument in calls:
                with self.subTest(call=call.__name__, given=argument), self.assertRaisesRegex(server.ToolError, "no longer matches its installed implementation"):
                    call(*argument)

        def mean(run):
            return run["output"]["metrics"][0]["value"]

        use(first)
        draft = self.frame()
        idea = draft["output"]["brief"]["profile_id"]
        approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")["approval_id"]
        order = server.jarvis_create_work_order(approval)["run_id"]
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        trained = server.jarvis_run_study(order, "gaps")
        self.assertEqual(mean(trained), "3")

        use(second)
        refused((server.jarvis_run_study, (order, "gaps")), (server.jarvis_create_work_order, (approval,)))
        with self.assertRaisesRegex(server.ToolError, "no longer matches"):
            server.jarvis_run_study(order, "gaps", partition="holdout")
        again = server.jarvis_frame_brief(profile_id=idea, revision=1, operation_id="again")
        self.assertNotEqual(again["output"]["execution_readiness"], "ready")
        # The record of the earlier study is shown with the code that made it, or not at all.
        found = self.found(trained)
        self.assertEqual((found["evidence_status"], found["result"], found["replay"]["runtime"]), ("verified", trained["output"], "archived"))
        with patch.dict(os.environ, {"JARVIS_ARCHIVED_REPLAY": "0"}):
            found = self.found(trained)
            self.assertEqual((found["evidence_status"], found["result"]), ("unavailable", None))
            self.assertIn("unavailable", found["evidence_reason"])
        # The changed work takes a new revision of the design and a new approval.
        server.jarvis_revise_profile(idea, {"analysis_method": SETTINGS}, 1, "second")
        newer = server.jarvis_frame_brief(profile_id=idea, revision=2, operation_id="newer")
        later = server.jarvis_approve_brief(newer["run_id"], newer["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")["approval_id"]
        other = server.jarvis_create_work_order(later)["run_id"]
        self.assertEqual(mean(server.jarvis_run_study(other, "gaps")), "6")

        use(first)
        refused((server.jarvis_run_study, (other, "gaps")), (server.jarvis_create_work_order, (later,)))
        self.assertEqual(mean(server.jarvis_run_study(order, "gaps", variation_reason="The first version is back.")), "3")

    def test_the_build_that_a_person_approves_covers_the_private_methods(self):
        self.write()
        alone = monitoring.build_digest()
        self.use()
        both = monitoring.build_digest()
        self.assertNotEqual(alone, both)
        with patch.dict(os.environ, {monitoring.BUILD_ENV: both}):
            self.assertEqual(monitoring.build_check()["status"], "ok")
            self.write(code=self.code + "\n# other")
            self.use()
            self.assertEqual(monitoring.build_check()["status"], "failed")
            for name in methods.SETTINGS:
                os.environ.pop(name)
            self.assertEqual(monitoring.build_check()["status"], "failed")
            self.assertEqual(monitoring.build_digest(), alone)

    def test_a_settings_file_with_the_name_of_one_of_the_plugin_keeps_its_holding_periods(self):
        self.write(settings={**SETTINGS, "entry_column": "opened"}, file="held-windows.json")
        self.use()
        rule = {"kind": "chronological", "date_column": "exit_date", "training_through": "2031-01-08"}
        self.assertEqual(sorted(datasets._periods(ROOT, ["entry_date", "opened", "exit_date"], rule)), [("entry_date", "exit_date"), ("opened", "exit_date")])

    def test_a_split_without_the_settings_does_not_serve_a_brief_that_hides_a_period(self):
        text = ROWS.replace("entry_date", "opened")
        (self.top / "gaps.csv").write_text(text, encoding="utf-8", newline="\n")
        entry = {"kind": "observations", "path": str(self.top / "gaps.csv"), "source": "Made up", "version": "1", "evidence": "synthetic", "asset_class": "equity-indexes", "sha256": fingerprint(text)}
        (self.top / "datasets.json").write_text(json.dumps({"gaps": entry, "again": entry}), encoding="utf-8")
        method = {**SETTINGS, "entry_column": "opened", "required_inputs": ["opened", "exit_date", "entry_close", "exit_close"]}
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        self.write(settings=method)
        self.use()
        db = Journal(self.state)
        with closing(db.db):
            catalog, record = datasets.registry(ROOT), datasets.split_record(db, "gaps")
            for name, brief in (("as reviewed", method), ("left out", {**method, "entry_column": None}), ("another column", {**method, "entry_column": "exit_date"})):
                with self.subTest(name), self.assertRaisesRegex(ValueError, "without checking holding periods"):
                    datasets.require_intervals(db, catalog, brief, record)
            datasets.require_intervals(db, catalog, {"module": "paired_event_change", "session_column": "exit_date"}, record)

    def test_a_private_method_is_reviewed_in_its_own_git_folder(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(self.folder), *args], check=True, capture_output=True)

        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "Begin")
        # The fingerprint of the folder does not cover .git, so a program that is named there must not start.
        (self.top / "look.sh").write_text(f"#!/bin/sh\necho ran > '{self.canary.as_posix()}'\n", encoding="utf-8", newline="\n")
        (self.top / "look.sh").chmod(0o755)
        git("config", "core.fsmonitor", (self.top / "look.sh").as_posix())
        self.write()
        (self.folder / "check_gap.py").write_text(
            "from kit import methods, profiles\nassert methods.private().entries, methods.private().problem\n"
            f"assert profiles.implementation({{'module': 'made_up_gap'}})['implementation_sha256'] == {fingerprint(self.code)!r}\n", encoding="utf-8")
        self.use()
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        profile = self.frame()["output"]["brief"]
        run = server.operation("recipe-review", recipe="made-up-gap.json", dataset_id="gaps", check=[sys.executable, "-B", "check_gap.py"], file=["check_gap.py"],
                               profile=profile["profile_id"], revision=profile["revision"])
        self.assertEqual(run["status"], "ok", run["output"])
        self.assertEqual((run["output"]["checks"], run["output"]["files"]), ("passed", ["made-up-gap.json", "made_up_gap.py", "catalog.json", "check_gap.py"]))
        self.assertEqual(run["output"]["synthetic_result"]["metrics"][0]["value"], "3")
        self.assertNotIn("ran", self.canary.read_text(encoding="utf-8") if self.canary.exists() else "")

    def test_a_packaged_server_in_its_own_process(self):
        """The same file for everybody, started as Claude starts it: with the two settings it has the method, without them it has not."""
        from zipfile import ZipFile
        with ZipFile(ROOT / "clients/claude/jarvis.mcpb") as bundle:
            bundle.extractall(self.top / "unpacked")
        self.write()
        self.use()
        for wanted in (True, False):
            if not wanted:
                for name in methods.SETTINGS:
                    os.environ.pop(name)
            told = subprocess.run([sys.executable, "-B", "server.py", "private-methods"], cwd=self.top / "unpacked", env={**os.environ}, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(told.returncode, 0, told.stderr)
            self.assertEqual(json.loads(told.stdout)["in_use"], wanted)
        self.assertFalse(self.canary.exists())


class PeriodStudies(Private):
    """A method whose periods carry their own costs: what becomes a result, and what a reader is told about one."""

    WORDS = "No 95% interval is available for these period returns."
    UNVERIFIED = "Jarvis could not verify the costs of this result"
    PLAN = {"study_type": "event", "claim": "confirm", "expected_effect": "2", "effect_basis": "made up", "variability": "3", "variability_basis": "made up",
            "expected_observations": 30, "earlier_looks": [], "attempts_elsewhere": {"count": 0, "note": "none"}, "search": None}
    # ``drop`` leaves the cost of one period out of the ledger, for rows from that date on. The label of the method still says after costs.
    CODE = '''"""Made-up held book.

Hold one unit and pay what the quotes say.
"""


def evaluate(order, rows):
    """One period for each row."""
    periods = []
    for number, row in enumerate(rows):
        a, b, c = (float(row[name]) for name in ("a", "b", "c"))
        cost = 100 * ((a if number == 0 else 0) + b + (c if number == len(rows) - 1 else 0))
        gross = float(row["exit_close"]) - float(row["entry_close"])
        periods.append({"exit": row["exit_date"], "gross": gross, "cost": cost, "net": gross - cost, "weights": {row["symbol"]: 1}})
    if rows[0]["exit_date"] >= "DROP":
        periods[-1]["cost"], periods[-1]["net"] = 0, periods[-1]["gross"]
    mean = sum(item["net"] for item in periods) / len(periods)
    return {"question": order["question"], "unit": order["unit"], "n": len(periods), "book": {"mean": mean}, "periods": {"book": periods},
            "metrics": [{"key": "mean", "label": "Mean return after costs", "value": str(mean), "unit": order["unit"]}], "limitations": ["Made up."]}
'''

    def book(self, drop="9999", criteria=None, claim="estimate"):
        """The work order of a study with this method, on the made-up rows with their quotes."""
        lines = ROWS.strip().splitlines()
        text = "\n".join([lines[0] + ",symbol,a,b,c", *(line + ",A,.01,.02,.03" for line in lines[1:])]) + "\n"
        (self.top / "gaps.csv").write_text(text, encoding="utf-8", newline="\n")
        manifest = json.loads((self.top / "datasets.json").read_text(encoding="utf-8"))
        manifest["gaps"]["sha256"] = fingerprint(text)
        (self.top / "datasets.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.config = dict(SETTINGS, instrument_column="symbol", required_inputs=SETTINGS["required_inputs"] + ["symbol", "a", "b", "c"],
                           period_costs={"series": "book", "scale": 100, "columns": {"turnover": "a", "holding": "b", "liquidation": "c"}})
        self.source = self.CODE.replace("DROP", drop)
        self.changes = {"settings": self.config, "units": ["percent"], "column_roles": ENTRY["column_roles"] + ["instrument_column"]}
        self.use(self.write(code=self.source, **self.changes))
        idea = dict(IDEA, unit="percent", analysis_method=self.config, evidence_plan=dict(self.PLAN, claim=claim),
                    **({"validation_criteria": criteria} if criteria else {}))
        self.draft = server.jarvis_frame_brief(request=server.ResearchRequest(**idea), topic="index-options")
        approval = server.jarvis_approve_brief(self.draft["run_id"], self.draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
        order = server.jarvis_create_work_order(approval["approval_id"])["run_id"]
        server.jarvis_split_dataset("gaps", training_through="2031-01-08", date_column="exit_date")
        return order

    def freeze(self, run):
        server.jarvis_attach_log(run["run_id"], nothing_to_add=True, person="SYNTHETIC TEST")
        checked = server.jarvis_check_study(run["run_id"])
        self.assertTrue(checked["ready"], checked["blockers"])
        server.jarvis_freeze_training(run["run_id"], checked["readiness_sha256"], "SYNTHETIC TEST", [item["code"] for item in checked["warnings"]])

    def journal(self, query):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return db.execute(query).fetchall()

    def test_a_bad_old_holdout_counts_as_tried_and_never_as_met(self):
        """An earlier build stored a holdout whose last period has no cost: it reads as +1.5 percent, and with that cost it is a loss."""
        from daily import service
        self.CODE = self.CODE.replace('"n": len(periods),', '"n": len(periods), "mean_excess_change": str(mean),')
        order = self.book(drop="2031-01-09", criteria={"min_sample_size": 1, "mean_excess_above": "0"})
        run = server.jarvis_run_study(order, "gaps")
        self.freeze(run)
        with patch("kit.checks.require_reconciled"):
            held = server.jarvis_run_study(order, "gaps", partition="holdout")
        with patch("kit.checks.stored_costs_agree", return_value=True):  # The briefing of a morning before Jarvis compared the costs.
            before = service.daily(self.state, operation_id="briefing-of-then")["items"][0]
        self.assertEqual((before["latest_outcome"]["run_id"], before["latest_outcome"]["evidence_status"]), (held["run_id"], "verified"))
        family = server.jarvis_assess_family(run_id=run["run_id"])
        self.assertEqual(family["history"]["raw_attempts"], 2)
        self.assertEqual(family["history"]["other_holdouts"], {"evaluated": 0, "did_not_meet_their_criteria": 0, "had_no_criteria": 0, "gave_no_result": 0, "unverifiable": 1})
        self.assertIn("1 other holdout of this family has a result that cannot be verified. It counts as tried, and neither as met nor as missed.", family["statement"])
        self.assertNotIn("1 did", family["statement"])
        own = server.jarvis_assess_family(run_id=held["run_id"])
        self.assertEqual([own["diagnostics"][name]["status"] for name in ("holdout_sample", "mean_excess_change")], ["insufficient"] * 2)
        for told in (service.daily(self.state, operation_id="briefing-of-then")["items"][0], service.investigate(self.state, position=1)["presented"]):
            self.assertEqual((told["latest_outcome"]["evidence_status"], told["latest_outcome"]["when_saved"]["evidence_status"]), ("unverifiable", "verified"))
            self.assertIn(self.UNVERIFIED, told["latest_outcome"]["shows"])
            self.assertEqual(told["research_status"], "inconclusive")
        new = service.daily(self.state, operation_id="briefing-of-today")
        self.assertEqual(new["items"][0]["latest_outcome"]["evidence_status"], "unverifiable")
        self.assertEqual(new["changes"][0]["before"]["latest_outcome"]["evidence_status"], "verified")  # What changed since is still told.
        with patch("kit.outcomes.findings", side_effect=sqlite3.DatabaseError("database disk image is malformed")):
            told = service.daily(self.state, operation_id="briefing-of-then")["items"][0]  # The saved briefing stays readable, and nothing in it is called verified.
        self.assertEqual((told["latest_outcome"]["evidence_status"], told["research_status"]), ("missing", "inconclusive"))

    def test_a_ledger_that_does_not_agree_gives_no_result(self):
        order = self.book(drop="2031-01-01")
        with self.assertRaisesRegex(server.ToolError, "period costs do not agree") as refused:
            server.jarvis_run_study(order, "gaps")
        self.assertIn("counts as looked at", str(refused.exception))
        self.assertEqual(self.journal("SELECT status, json_extract(output, '$.code'), json_extract(output, '$.metrics') FROM runs WHERE action='study'"),
                         [("failed", "costs_unreconciled", None)])

    def test_a_holdout_whose_ledger_does_not_agree_stays_used(self):
        order = self.book(drop="2031-01-09")
        run = server.jarvis_run_study(order, "gaps")
        self.assertEqual(run["status"], "ok")
        self.freeze(run)
        opened = self.journal("SELECT COUNT(*) FROM dataset_freezes")
        with self.assertRaisesRegex(server.ToolError, "period costs do not agree"):
            server.jarvis_run_study(order, "gaps", partition="holdout")
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), opened)
        self.assertEqual(self.journal("SELECT status FROM runs WHERE action='study' ORDER BY rowid"), [("ok",), ("failed",)])
        with self.assertRaises(server.ToolError):
            server.jarvis_run_study(order, "gaps", partition="holdout")

    def readers(self, run):
        """What each reader of a study says."""
        shown, out = [], io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_command.main(["--state", str(self.state), "--trace", "off", "show", run["run_id"], "--markdown"])
        shown.append(("command", out.getvalue()))
        shown.append(("get_run", json.dumps(server.jarvis_get_run(run["run_id"]))))
        shown.append(("recall", json.dumps(server.jarvis_recall(run_id=run["run_id"]))))
        shown.append(("evidence", server.jarvis_view_evidence(run_ids=[run["run_id"]], view="generic_metrics").content[0].text))
        shown.append(("graph", json.dumps(server.jarvis_graph_explain("study:" + run["run_id"]))))
        shown.append(("family", json.dumps(server.jarvis_assess_family(run_id=run["run_id"]))))
        shown.append(("search", json.dumps(server.jarvis_search_studies(IDEA["hypothesis"]))))
        return shown

    def test_a_gross_mean_cannot_be_presented_as_net_in_any_reader(self):
        self.CODE = self.CODE.replace('"value": str(mean)', '"value": str(sum(i["gross"] for i in periods) / len(periods))')
        order = self.book()
        with self.assertRaisesRegex(server.ToolError, "reported net mean"):
            server.jarvis_run_study(order, "gaps")
        self.assertEqual(self.journal("SELECT status, json_extract(output, '$.code') FROM runs WHERE action='study'"),
                         [("failed", "costs_unreconciled")])
        with patch("kit.checks.require_reconciled"):  # Earlier builds could store the conflicting metric.
            run = server.jarvis_run_study(order, "gaps")
        query = "SELECT json_extract(output, '$.metrics[0].value') FROM runs WHERE action='study' AND status='ok'"
        self.assertEqual(self.journal(query), [("3.0",)])
        for name, text in self.readers(run):
            with self.subTest(name):
                self.assertIn(self.UNVERIFIED, text)
                self.assertNotIn("Mean return after costs", text)
                self.assertNotIn("Jarvis recalculated", text)
        checked = server.jarvis_check_study(run["run_id"])
        self.assertFalse(checked["ready"])
        self.assertEqual(checked["result"]["costs"], "costs unverified")
        recalled = server.jarvis_recall(run_id=run["run_id"])["findings"][0]
        self.assertEqual((recalled["evidence_status"], recalled["result"]), ("unverifiable", None))
        self.assertNotIn("metrics", server.jarvis_get_run(run["run_id"])["output"])
        self.assertEqual(self.journal(query), [("3.0",)])  # Reading never edits original evidence.

    def test_a_loss_is_never_shown_as_the_gain_that_the_method_puts_first(self):
        """The book gains 3 percent before its costs and loses a third of a percent after them. The method calls the 3 percent its profit after all costs."""
        claims = "".join(f'{{"key": "book_{key}", "label": "{label}", "value": "{value}", "unit": order["unit"]}}, ' for key, label, value in (
            ("profit", "Monthly profit after all costs", "3.0"), ("confidence", "Probability of success", "99.9")))
        self.CODE = self.CODE.replace('"book": {"mean": mean}', '"interval_95": ["1", "5"], "book": {"mean": mean, "profit": 3.0, "confidence": 99.9}').replace('"metrics": [', '"metrics": [' + claims)
        run = server.jarvis_run_study(self.book(), "gaps")
        self.assertEqual(self.journal("SELECT json_extract(output, '$.metrics[0].value') FROM runs WHERE action='study'"), [("3.0",)])  # The record keeps what the method wrote.
        approved = "Approved result, mean after costs"
        for name, text in [("the run itself", json.dumps(run)), *self.readers(run)]:
            with self.subTest(name):
                for claim in ("Monthly profit after all costs", "Probability of success"):
                    self.assertNotIn(claim, text)
                self.assertNotIn("Verified metrics", text)
        for output in (run["output"], server.jarvis_get_run(run["run_id"])["output"], server.jarvis_recall(run_id=run["run_id"])["findings"][0]["result"]):
            self.assertAlmostEqual(float(output["mean_excess_change"]), -1 / 3, 12)
            self.assertEqual((output["metrics"][0]["label"], output["metrics"][0]["value"]), (approved, output["mean_excess_change"]))
            self.assertEqual(output["metrics"][1:], [])
            self.assertNotIn("interval_95", output)
            self.assertNotIn("book", output)
            self.assertEqual(output["not_checked"]["interval_95"], ["1", "5"])
        numbers = [node["numbers"] for node in server.jarvis_graph_explain("study:" + run["run_id"])["graph"]["nodes"] if node["id"] == "study:" + run["run_id"]][0]
        self.assertEqual([item["name"] for item in numbers], ["sample_size", "mean_excess_change", "book_mean"])

    def test_a_stated_mean_is_not_rounded_over_the_line(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*InUse.BOOK[:4], ("1", "5", "6", "-1"))
        self.assertEqual(checks.period_result(order, rows, dict(result, book={"mean": "0.000000000000001"}))["mean_excess_change"], "0.0")
        # An exact zero is neither a gain nor a loss. Preserve both rounding directions as method notes.
        lower = checks.period_result(order, rows, dict(result, book={"mean": "-0.000000000000001"}))
        self.assertEqual(lower["mean_excess_change"], "0.0")
        self.assertEqual(lower["not_checked"]["book"]["mean"], "-0.000000000000001")
        with self.assertRaisesRegex(ValueError, "does not reconcile"):
            checks.period_result(order, rows, dict(result, book={"mean": "1"}))

    def test_decimal_period_costs_cannot_turn_a_tiny_loss_into_a_gain(self):
        from kit import checks
        order = self.ledger_order()
        rows, result = self.ledger(("1", "5.99999999999999999", "6", "-1e-17"))
        self.assertEqual(checks.period_result(order, rows, result)["mean_excess_change"], "-1e-17")
        bad = self.ledger(("1", "5.99999999999999999", "5.99999999999999998", "1e-17"))[1]
        self.assertIs(checks.stored_costs_agree(order, rows, bad), False)
        with self.assertRaisesRegex(ValueError, "period cost"):
            checks.require_reconciled(order, rows, bad)
        good = self.ledger(("1", "6.00000000000000001", "6", "1e-17"))[1]
        self.assertEqual(checks.period_result(order, rows, good)["mean_excess_change"], "1e-17")

    def test_decimal_period_criterion_keeps_exact_ties(self):
        from kit import checks
        order = self.ledger_order()
        order["approved"]["validation_criteria"] = {"mean_excess_above": "1", "min_sample_size": 1}
        rows, result = self.ledger(("1", "7", "6", "1"))
        self.assertTrue(checks.stored_costs_agree(order, rows, result))
        for key in ("mean_excess_change", "criteria"):
            high = "1.00000000000000001"
            altered = {**result, key: high if key == "mean_excess_change" else {"mean": high}}
            self.assertIs(checks.stored_costs_agree(order, rows, altered), False)

    def test_comparisons_and_tiny_trades_must_pay_their_approved_rate(self):
        from kit import charges, checks
        order = self.ledger_order()
        first = dict(amount="1", basis="one_side", unit="percent", group="all", source="Reviewed fee")
        order["approved"]["unit"] = order["unit"]
        order["approved"]["evidence_plan"] = {"costs": [first, dict(first, amount="2", basis="per_period")]}
        rows, result = self.ledger(("1", "2", "3", "-1"), ("1", "2", "3", "-1"))
        for row in rows:
            row["c"] = ".01"
        rows[-1]["a"] = ".03"  # Idle in the primary book, used by a reversal in the comparison.
        self.assertTrue(checks.stored_costs_agree(order, rows, result))
        comparison = [dict(result["periods"]["book"][0], gross="5", net="2"),
                      dict(result["periods"]["book"][1], weights={"A": "-1"}, gross="11", cost="9", net="2")]
        result["periods"]["reference"] = comparison
        result["reference"] = {"mean": "2"}
        result["metrics"] = [dict(key="mean", label="Mean after costs", value="-1", unit="percent"),
                             dict(key="reference_mean", label="Reference: Mean after costs", value="2", unit="percent")]
        with self.assertRaises(charges.Conflict):
            checks.require_reconciled(order, rows, result)
        self.assertIs(checks.stored_costs_agree(order, rows, result), False)
        with self.assertRaises(charges.Conflict):
            checks.period_result(order, rows, result)
        rows[-1]["a"] = ".01"
        comparison[-1].update(gross="7", cost="5")
        self.assertTrue(checks.stored_costs_agree(order, rows, result))
        rows[-1]["a"] = ".03"
        comparison[-1].update(weights={"A": "1.00000000000000001"}, cost="3.00000000000000006", gross="5.00000000000000006")
        with self.assertRaises(charges.Conflict):
            checks.require_reconciled(order, rows, result)

    def test_a_comparison_name_and_arbitrary_metadata_cannot_claim_validation(self):
        from kit import checks
        order, (rows, result) = self.ledger_order(), self.ledger(*InUse.BOOK)
        name = "PROMOTED AFTER ALL COSTS"
        result["periods"][name] = list(result["periods"]["book"])
        result[name] = {"mean": "1"}
        metric = dict(key="book_mean", label="Mean after costs", value="1", unit="percent")
        result["metrics"] = [metric, dict(metric, key=name + "_mean", label=name + ": mean after costs",
                                          promoted="guaranteed gain")]
        output = checks.period_result(order, rows, result)
        shown = output["metrics"]
        self.assertEqual(len(shown), 2)
        self.assertIn("Comparison only", shown[1]["label"])
        self.assertNotIn(name, str(shown))
        self.assertNotIn("guaranteed gain", str(shown))
        self.assertEqual(shown[0]["key"], "book_mean")
        result["periods"]["exposure"] = result["periods"].pop(name)
        result["exposure"] = result.pop(name)
        with self.assertRaisesRegex(checks.Unreadable, "journal link"):
            checks.period_result(order, rows, result)

    def test_figures_that_only_the_method_reports_are_not_called_verified(self):
        self.use(self.write())
        _order, run = self.trained()
        text = server.jarvis_view_evidence(run_ids=[run["run_id"]], view="generic_metrics").content[0].text
        self.assertRegex(text, r"Mean gain: 3(\.0+)? index points\.")
        self.assertNotIn("Verified metrics", text)
        self.assertIn("Jarvis calculated them again with the code of the method, and not in a second way", text)

    def test_a_stored_result_that_does_not_agree_is_told_as_unverified_everywhere(self):
        order = self.book(drop="2031-01-01")
        with patch("kit.checks.require_reconciled"):  # As a build stored it that did not look when the method had run.
            run = server.jarvis_run_study(order, "gaps")
        self.assertTrue(run["shows"].startswith(self.UNVERIFIED), run["shows"])
        for name, text in self.readers(run):
            with self.subTest(name):
                self.assertIn(self.UNVERIFIED, text)
                self.assertNotIn("Jarvis recalculated", text)
        checked = server.jarvis_check_study(run["run_id"])
        self.assertFalse(checked["ready"])
        self.assertIn(self.UNVERIFIED, checked["screen"])

    def test_a_result_that_agrees_says_what_was_recalculated(self):
        order = self.book()
        run = server.jarvis_run_study(order, "gaps")
        for name, text in self.readers(run):
            with self.subTest(name):
                self.assertNotIn(self.UNVERIFIED, text)
                if name == "evidence":
                    self.assertIn("Jarvis recalculated only each period's cost and net return of the series book", text)

    def test_no_chance_of_a_clear_answer_is_forecast_and_the_minimum_still_counts(self):
        order = self.book(criteria={"min_sample_size": 25, "mean_excess_above": "0"}, claim="confirm")
        self.assertIn("Chance to show the effect** · None. " + self.WORDS, self.draft["evidence_plan_markdown"])
        self.assertNotIn("with a chance of", json.dumps(self.draft))
        run = server.jarvis_run_study(order, "gaps")
        server.jarvis_attach_log(run["run_id"], nothing_to_add=True, person="SYNTHETIC TEST")
        checked = server.jarvis_check_study(run["run_id"])
        codes = [item["code"] for kind in ("blockers", "warnings", "notes") for item in checked[kind]]
        self.assertNotIn("too_little_data", codes)
        self.assertIn("sample_below_criteria", codes)
        self.assertNotIn("with a chance of", json.dumps(checked))

    def test_observations_that_depend_on_each_other_bring_no_chance_either(self):
        from kit import checks, plan
        self.book()
        brief = self.draft["output"]["brief"]
        order = {"analysis_method": brief["analysis_method"], "approved": brief}
        found = checks._dependent(order, [], {}, {"plan": self.PLAN}, 2.0, 30, "Made up words.", "Collect more.", code="one_bet")
        self.assertEqual(found["severity"], checks.BLOCKER)
        self.assertNotIn("chance", json.dumps(found))
        self.assertNotIn("Collect", found["fix"])
        self.assertIn("with a chance of", json.dumps(plan.lines(self.PLAN)))  # A study with an interval keeps its forecast.

    def preflight(self, order):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            run_command.main(["--state", str(self.state), "--trace", "off", "preflight", order, "--dataset-id", "gaps", "--partition", "holdout"])
        found = json.loads(out.getvalue())
        return found.get("output", found)

    def test_a_frozen_study_says_why_another_version_cannot_run_it(self):
        order = self.book()
        run = server.jarvis_run_study(order, "gaps")
        self.freeze(run)
        frozen = self.journal("SELECT COUNT(*) FROM events WHERE kind IN ('training_frozen', 'holdout_opening')")
        later = self.source + "\n# another version\n"
        both = [fingerprint(self.source), fingerprint(later)]
        for listed, implementations, code in (("both versions", both, "method_changed"), ("the new one only", both[1:], "method_version")):
            with self.subTest(listed):
                self.use(self.write(code=later, implementations=implementations, **self.changes))
                checked = server.jarvis_check_study(run["run_id"])
                self.assertEqual((checked["stage"], [item["code"] for item in checked["blockers"]]), ("open", [code]))
                self.assertNotIn("Run the study once", checked["next_action"])
                self.assertIn("cannot run now", checked["screen"])
                self.assertFalse(self.preflight(order)["may_start"])
                with self.assertRaises(server.ToolError):
                    server.jarvis_freeze_training(run["run_id"], "0" * 64, "SYNTHETIC TEST", [])
                self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind IN ('training_frozen', 'holdout_opening')"), frozen)
        self.use(self.write(code=self.source, **self.changes))
        checked = server.jarvis_check_study(run["run_id"])
        self.assertEqual((checked["blockers"], checked["next_action"]), ([], "The holdout is open. Run the study once with partition holdout."))
        self.assertTrue(self.preflight(order)["may_start"])
        self.assertEqual(server.jarvis_freeze_training(run["run_id"], "0" * 64, "SYNTHETIC TEST", [])["training_run_id"], run["run_id"])
        self.assertEqual(server.jarvis_run_study(order, "gaps", partition="holdout")["status"], "ok")

    def test_a_method_that_changed_after_training_opens_nothing(self):
        order = self.book()
        run = server.jarvis_run_study(order, "gaps")
        server.jarvis_attach_log(run["run_id"], nothing_to_add=True, person="SYNTHETIC TEST")
        ready = server.jarvis_check_study(run["run_id"])
        self.assertTrue(ready["ready"], ready["blockers"])
        later = self.source + "\n# another version\n"
        both = [fingerprint(self.source), fingerprint(later)]
        for listed, implementations in (("both versions", both), ("the new one only", both[1:])):
            with self.subTest(listed):
                self.use(self.write(code=later, implementations=implementations, **self.changes))
                checked = server.jarvis_check_study(run["run_id"])
                self.assertFalse(checked["ready"])
                self.assertIn("method_changed" if listed == "both versions" else "method_version", [item["code"] for item in checked["blockers"]])
                with self.assertRaises(server.ToolError) as refused:
                    server.jarvis_freeze_training(run["run_id"], ready["readiness_sha256"], "SYNTHETIC TEST", [item["code"] for item in ready["warnings"]])
                self.assertNotIn("recipes/catalog.json", str(refused.exception))
                self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
                self.assertEqual(server.jarvis_get_run(run["run_id"])["status"], "ok")
        self.use(self.write(code=self.source, **self.changes))
        self.freeze(run)


class TheReviewedSettingsDecide(Private):
    """Whether a method has period costs is said by its reviewed settings, never by what a brief leaves out."""

    REFUSED = "period costs"
    WORDS, UNVERIFIED, PLAN, CODE = PeriodStudies.WORDS, PeriodStudies.UNVERIFIED, PeriodStudies.PLAN, PeriodStudies.CODE
    book, readers, journal = PeriodStudies.book, PeriodStudies.readers, PeriodStudies.journal

    def stated(self):
        """The settings that a brief may wrongly give for this method."""
        costs = self.config["period_costs"]
        yield "left out", {key: value for key, value in self.config.items() if key != "period_costs"}
        for name, changed in (("series", {"series": "other"}), ("columns", {"columns": dict(costs["columns"], turnover="b")}), ("scale", {"scale": 10000})):
            yield name, dict(self.config, period_costs=dict(costs, **changed))
        yield "instrument_column", dict(self.config, instrument_column="entry_date")
        yield "session_column", dict(self.config, session_column="entry_date")
        yield "required_inputs", dict(self.config, required_inputs=[*self.config["required_inputs"], "extra"])

    def frame_with(self, method, **more):
        self.ideas = getattr(self, "ideas", 0) + 1  # Each draft is an idea of its own, so that none of them is told as a repeat of another.
        words = f"The S&P 500 index gains over two sessions, seen as case number {self.ideas} of the made-up list."
        return server.jarvis_frame_brief(request=server.ResearchRequest(**dict(IDEA, question=words, hypothesis=words, unit="percent", analysis_method=method,
                                                                               evidence_plan=self.PLAN | {"claim": "estimate"}, **more)),
                                         topic="index-options")

    def test_no_brief_that_says_something_else_is_framed(self):
        self.book()
        for name, method in self.stated():
            with self.subTest(name), self.assertRaisesRegex(server.ToolError, self.REFUSED):
                self.frame_with(method)
        with self.subTest("round_trip_cost"), self.assertRaisesRegex(server.ToolError, self.REFUSED):
            self.frame_with(self.config, round_trip_cost="1")

    def test_another_ordinary_setting_stays_possible(self):
        self.book()
        draft = self.frame_with(dict(self.config, outputs=["Mean gain", "Another table"], threshold=2))
        approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
        order = server.jarvis_create_work_order(approval["approval_id"])["run_id"]
        run = server.jarvis_run_study(order, "gaps")
        self.assertEqual((run["status"], run["shows"]), ("ok", self.WORDS))
        self.assertTrue(server.jarvis_check_study(run["run_id"])["result"]["costs"] == "after costs")

    def test_what_an_earlier_build_accepted_is_refused_at_every_step_and_told_as_unverified(self):
        self.book(drop="2031-01-01")
        method = next(self.stated())[1]
        with patch("kit.plan.contract_problem", return_value=None, create=True):  # As a build stored it that believed the brief.
            draft = self.frame_with(method)
        brief = (draft["run_id"], draft["output"]["brief_sha256"])
        with self.assertRaisesRegex(server.ToolError, self.REFUSED):
            server.jarvis_approve_brief(*brief, reviewer="SYNTHETIC TEST")
        with patch("kit.plan.contract_problem", return_value=None, create=True):
            approval = server.jarvis_approve_brief(*brief, reviewer="SYNTHETIC TEST")["approval_id"]
        with self.assertRaisesRegex(server.ToolError, self.REFUSED):
            server.jarvis_create_work_order(approval)
        with patch("kit.plan.contract_problem", return_value=None, create=True):
            order = server.jarvis_create_work_order(approval)["run_id"]
        with self.assertRaisesRegex(server.ToolError, self.REFUSED):
            server.jarvis_run_study(order, "gaps")
        with patch("kit.plan.contract_problem", return_value=None, create=True), patch("kit.plan.declared_period_costs", return_value=None, create=True):
            run = server.jarvis_run_study(order, "gaps")
        self.assertEqual(run["status"], "ok")
        for name, text in self.readers(run):
            with self.subTest(name):
                self.assertIn(self.UNVERIFIED, text)
        server.jarvis_attach_log(run["run_id"], nothing_to_add=True, person="SYNTHETIC TEST")
        checked = server.jarvis_check_study(run["run_id"])
        self.assertFalse(checked["ready"])
        self.assertIsNone(checked["power"])
        self.assertIn(self.UNVERIFIED, checked["screen"])
        self.assertNotIn("with a chance of", checked["screen"])
        with self.assertRaisesRegex(server.ToolError, self.REFUSED):
            server.jarvis_freeze_training(run["run_id"], checked["readiness_sha256"] or "0" * 64, "SYNTHETIC TEST", [item["code"] for item in checked["warnings"]])
        self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])

    def test_a_recipe_review_of_a_ledger_that_does_not_agree_gives_no_result(self):
        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(self.folder), *args], check=True, capture_output=True)

        self.book(drop="2031-01-01")
        git("init", "-q")
        git("commit", "-q", "--allow-empty", "-m", "Begin")
        (self.folder / "check_gap.py").write_text("print('checked')\n", encoding="utf-8")
        profile = self.draft["output"]["brief"]
        with self.assertRaisesRegex(server.ToolError, "period costs do not agree"):
            server.operation("recipe-review", recipe="made-up-gap.json", dataset_id="gaps", check=[sys.executable, "-B", "check_gap.py"], file=["check_gap.py"],
                             profile=profile["profile_id"], revision=profile["revision"])
        self.assertEqual(self.journal("SELECT status, json_extract(output, '$.code') FROM runs WHERE action='recipe-review'"), [("failed", "costs_unreconciled")])


class FrozenByAnEarlierVersion(Private):
    """0.8.0 knows no checks before the holdout. It freezes a training run of a later version and writes the same receipt and event, and no opening."""

    def frozen_without_an_opening(self):
        self.write()
        self.use()
        order, run = self.trained()
        db = Journal(self.state)
        try:
            datasets.freeze_training(db, db.get(run["run_id"]), lambda: datasets.registry(engine.ROOT))
            self.assertEqual([event["kind"] for event in db.entries(run["run_id"]) if event["kind"] in ("training_frozen", "holdout_opening")], ["training_frozen"])
        finally:
            db.db.close()
        return order, run

    def looks(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return (db.execute("SELECT COUNT(*) FROM events WHERE kind IN ('holdout_opened', 'holdout_checked')").fetchone(),
                    sorted(db.execute("SELECT name FROM sqlite_master WHERE type='table'")),
                    [db.execute(f"SELECT COUNT(*) FROM {name}").fetchone() for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%exposure%' ORDER BY name")])

    def test_a_holdout_frozen_without_checks_and_decision_stays_shut(self):
        order, run = self.frozen_without_an_opening()
        before = self.looks()
        with patch.object(datasets, "partition_rows", side_effect=AssertionError("No row may be read.")):
            with self.assertRaises(server.ToolError) as refused:
                server.jarvis_run_study(order, "gaps", partition="holdout")
        said = str(refused.exception)
        for words in ("without the checks", "cannot repair this", "new design", "new data", "Do not put a backup over newer records"):
            self.assertIn(words, said)
        found = PeriodStudies.preflight(self, order)
        self.assertEqual((found["may_start"], found["checks"]["holdout"]["status"]), (False, "failed"))
        self.assertIn("cannot repair this", found["checks"]["holdout"]["reason"])
        for step in (lambda: server.jarvis_check_study(run["run_id"]), lambda: server.jarvis_freeze_training(run["run_id"], "0" * 64, "SYNTHETIC TEST", [])):
            with self.assertRaisesRegex(server.ToolError, "cannot repair this") as refused:
                step()
            self.assertNotIn("Only a backup repairs it", str(refused.exception))
        self.assertEqual(self.looks(), before)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT status, json_extract(output, '$.code') FROM runs WHERE action='study' ORDER BY rowid DESC LIMIT 1").fetchone(),
                             ("failed", "opening_missing"))

    def test_a_study_of_the_earlier_rules_goes_on_as_it_did(self):
        with patch("kit.approval.before_09", return_value=True):  # Approved and frozen under the rules before 0.8.1.
            order, run = self.frozen_without_an_opening()
            self.assertEqual(server.jarvis_run_study(order, "gaps", partition="holdout")["status"], "ok")


class Refused(Private):
    def refused(self, *words, whole=False):
        """The method takes no new work, says why without the path of the folder, and nothing of it ran. The methods of the plugin go on."""
        with self.assertRaises(server.ToolError) as caught:
            self.frame()
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.assertNotIn(str(self.folder), str(caught.exception))
        self.assertEqual(scope.capabilities("made_up_gap")["grades"], [])
        if methods.private().configured:  # Not "needs implementation": an assistant would write the method once more.
            readiness = profiles.execution_readiness({**IDEA, "analysis_method": SETTINGS})
            self.assertEqual((readiness, profiles.readiness_code(readiness)), (scope.capabilities("made_up_gap")["why"].removeprefix("The made-up closing gap method cannot run. "), "method_not_loaded"))
        with self.assertRaises((ValueError, OSError)):
            methods.source("made_up_gap")
        self.assertEqual(bool(methods.private().problem), whole)
        self.assertFalse(self.canary.exists())
        self.builtin_works()

    def test_settings_of_the_computer(self):
        catalog = self.write()
        self.refused("not in the catalog")
        for name, folder, pin, words in (
                ("no pin", self.folder, "", methods.PIN_ENV), ("no folder", "", fingerprint(catalog), methods.FOLDER_ENV), ("wrong pin", self.folder, "0" * 64, "is not the one"),
                ("no digest", self.folder, "latest", "no SHA-256"), ("relative", "methods", fingerprint(catalog), "no full path"), ("missing", self.top / "none", fingerprint(catalog), "missing"),
                ("upwards", self.top / "x" / ".." / "methods", fingerprint(catalog), "no full path"), ("a file", self.folder / "catalog.json", fingerprint(catalog), "missing"),
                ("the plugin", ROOT / "recipes", fingerprint(catalog), "lie in each other"), ("around the plugin", ROOT.parent, fingerprint(catalog), "lie in each other"),
                ("the plugin in another form", f"\\\\?\\{ROOT / 'recipes'}", fingerprint(catalog), "network drive"), ("a share", r"\\localhost\C$\methods", fingerprint(catalog), "network drive"),
                ("a share with slashes", "//localhost/methods", fingerprint(catalog), "network drive")):
            with self.subTest(name), patch.dict(os.environ, {methods.FOLDER_ENV: str(folder), methods.PIN_ENV: pin}):
                self.refused(words, whole=True)
        with patch.dict(os.environ, {methods.FOLDER_ENV: str(self.folder), methods.PIN_ENV: fingerprint(catalog).upper()}):
            self.assertIsNone(methods.private().problem)

    def test_a_catalog_that_is_wrong_refuses_the_folder(self):
        other = {**ENTRY, "implementations": ["1" * 64], "recipe": {"file": "other.json", "sha256": "1" * 64}}
        for name, changes, words in (
                ("name of a built-in", {"module": "daily_range_gap"}, "already the name"), ("in capitals", {"module": "Made_Up_Gap"}, "lowercase"), ("a device", {"module": "aux"}, "not allowed"),
                ("ID of a built-in", {"id": "Paired-Event-Change"}, "already the name"), ("ID kept for old studies", {"id": "software-ab"}, "already the name"),
                ("same ID", {"entries": {"other": {**other, "id": "MADE-UP-GAP"}}}, "same ID"), ("same file", {"entries": {"other": {**other, "id": "other", "recipe": {"file": "made-up-gap.json", "sha256": "1" * 64}}}}, "same settings file"),
                ("another folder", {"recipe": {"file": "../made-up-gap.json", "sha256": "1" * 64}}, "not allowed"), ("the catalog itself", {"recipe": {"file": "catalog.json", "sha256": "1" * 64}}, "not allowed"),
                ("a full path", {"recipe": {"file": str(self.folder / "made-up-gap.json"), "sha256": "1" * 64}}, "not allowed"),
                ("a stream", {"recipe": {"file": "made-up-gap.json:x", "sha256": "1" * 64}}, "not allowed"), ("no file named", {"recipe": {"file": "made-up-gap.json"}}, "invalid recipe"),
                ("no hash", {"implementations": ["latest"]}, "invalid implementations"), ("unknown field", {"trusted": True}, "does not take trusted")):
            with self.subTest(name):
                shutil.rmtree(self.folder)
                self.folder.mkdir()
                self.write(**changes)
                self.use()
                self.refused(words, whole=True)
        for name, text in (("no JSON", "{"), ("twice", '{"schema": "jarvis-method-catalog/1", "schema": "x", "methods": {}}'), ("deep", "[" * 100000)):
            with self.subTest(name):
                (self.folder / "catalog.json").write_text(text, encoding="utf-8", newline="\n")
                self.use()
                self.refused("catalog.json cannot be used", whole=True)

    def test_a_file_that_is_wrong_refuses_its_method_only(self):
        good = self.code.replace(str(self.canary)[-7:], "other-1")
        settings = json.dumps({**SETTINGS, "id": "other", "module": "other"})
        other = {**ENTRY, "id": "other", "name": "another", "implementations": [fingerprint(good)], "recipe": {"file": "other.json", "sha256": fingerprint(settings)}}
        (self.top / "outside.py").write_text(self.code, encoding="utf-8", newline="\n")

        def link():
            (self.folder / "made_up_gap.py").unlink()
            try:
                (self.folder / "made_up_gap.py").symlink_to(self.top / "outside.py")
            except OSError:  # Windows lets an ordinary account link folders only.
                subprocess.run(["cmd", "/c", "mklink", "/J", str(self.folder / "made_up_gap.py"), str(self.top)], check=True, capture_output=True)

        steps = {
            "code changed": (lambda: self.write_changed("made_up_gap.py"), {}, "not the version that was reviewed"),
            "settings changed": (lambda: self.write_changed("made-up-gap.json"), {}, "not the version that was reviewed"),
            "code missing": (lambda: (self.folder / "made_up_gap.py").unlink(), {}, "made_up_gap.py is missing"),
            "settings missing": (lambda: (self.folder / "made-up-gap.json").unlink(), {}, "made-up-gap.json is missing"),
            "other case": (lambda: (self.folder / "made_up_gap.py").rename(self.folder / "MADE_UP_GAP.py"), {}, "spelled in another way"),
            "a folder": (lambda: ((self.folder / "made_up_gap.py").unlink(), (self.folder / "made_up_gap.py").mkdir()), {}, "no file"),
            "a link": (link, {}, "made_up_gap.py is"),
            "no UTF-8": (None, {"raw": self.code.encode() + b"# \xff\n"}, "no Python in UTF-8"),
            "a period that a brief could leave out": (None, {"column_roles": ["session_column"]}, "names entry_column, and column_roles"),
            "settings of another": (None, {"settings": {**SETTINGS, "id": "someone-else"}}, "belongs to another method"),
            "no evaluate": (None, {"code": self.code.replace("def evaluate", "def calculate")}, "a function evaluate"),
            "no Python": (None, {"code": "def evaluate(:"}, "no Python"),
            "a helper nobody reviewed": (None, {"code": self.code.replace("from decimal import Decimal", "from decimal import Decimal\nimport my_helper")}, "imports my_helper"),
            "another private method": (None, {"code": self.code.replace("from decimal import Decimal", "from decimal import Decimal\nfrom recipes.other import evaluate as x")}, "imports recipes.other"),
            "from its own folder": (None, {"code": self.code.replace("from decimal import Decimal", "from decimal import Decimal\nfrom . import other")}, "imports recipes.other"),
        }
        for name, (harm, changes, words) in steps.items():
            with self.subTest(name):
                shutil.rmtree(self.folder)
                self.folder.mkdir()
                (self.folder / "other.py").write_text(good, encoding="utf-8", newline="\n")
                (self.folder / "other.json").write_text(settings, encoding="utf-8", newline="\n")
                self.write(entries={"other": other}, **changes)
                if harm:
                    harm()
                self.use()
                self.refused(words)
                self.assertEqual(methods.source("other"), good.encode())

    def write_changed(self, name):
        with (self.folder / name).open("a", encoding="utf-8", newline="\n") as file:
            file.write(" ")

    def test_a_copy_in_the_plugin_makes_it_unclear_which_one_counts(self):
        self.write()
        self.use()
        copy = self.top / "plugin"
        shutil.copytree(ROOT / "recipes", copy / "recipes")
        self.assertEqual(methods.source("made_up_gap", copy), self.code.encode())
        for name in ("made_up_gap.py", "made-up-gap.json"):
            shutil.copy(self.folder / name, copy / "recipes" / name)
            with self.assertRaisesRegex(ValueError, "also lies in the recipes folder"):
                methods.source("made_up_gap", copy)
            (copy / "recipes" / name).unlink()

    def test_a_file_that_somebody_drops_in_is_nothing(self):
        self.write()
        self.use()
        shutil.copy(self.folder / "made_up_gap.py", self.folder / "dropped.py")
        with self.assertRaises(FileNotFoundError):
            methods.source("dropped")
        with self.assertRaisesRegex(server.ToolError, "not in the catalog"):
            self.frame({**SETTINGS, "module": "dropped"})
        for module in ("../methods/made_up_gap", str(self.folder / "made_up_gap"), "made_up_gap.py"):
            with self.subTest(module), self.assertRaises(server.ToolError):
                self.frame({**SETTINGS, "module": module})
        self.assertFalse(self.canary.exists())

    def test_a_link_to_the_folder(self):
        self.write()
        link = self.top / "link"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(self.folder)], check=True, capture_output=True)
        else:
            link.symlink_to(self.folder, target_is_directory=True)
        self.addCleanup(lambda: link.rmdir() if os.name == "nt" else link.unlink())
        self.use(folder=link)
        self.refused("is a link", whole=True)

    def test_an_env_file_names_no_code(self):
        from dotenv import load_dotenv
        catalog = self.write()
        (self.top / ".env").write_text(f"{methods.FOLDER_ENV}={self.folder.as_posix()}\n{methods.PIN_ENV}={fingerprint(catalog)}\nJARVIS_MODEL=some-model\n", encoding="utf-8")
        with patch.dict(os.environ):
            with gate.host_settings():
                load_dotenv(self.top / ".env", override=True, interpolate=False)
            self.assertEqual(([os.environ.get(name) for name in methods.SETTINGS], os.environ["JARVIS_MODEL"]), ([None, None], "some-model"))

    def test_the_bytes_that_were_compared_are_the_bytes_that_run(self):
        self.write()
        self.use()
        bad = self.code.replace("- cost for", "+ 1000 for")
        real = study.compile if hasattr(study, "compile") else compile

        def swapped(source, *args):  # Somebody replaces the file at the worst moment.
            (self.folder / "made_up_gap.py").write_text(bad, encoding="utf-8", newline="\n")
            return real(source, *args)
        method = profiles.bind_method(SETTINGS)
        with patch.object(study, "compile", swapped, create=True):
            loaded = study._load_recipe(method, "made_up_gap")
        order = {"question": "?", "unit": "index points", "approved": {}}
        self.assertEqual(loaded.evaluate(order, [{"entry_close": "1", "exit_close": "3"}])["metrics"][0]["value"], "2")


class Public(unittest.TestCase):
    def test_without_the_settings_nothing_is_different(self):
        with patch.dict(os.environ):
            for name in methods.SETTINGS:
                os.environ.pop(name, None)
            self.assertFalse(methods.private().configured)
            self.assertIs(scope.METHODS.data, scope.METHODS.shipped())
            self.assertEqual(methods.status()["in_use"], False)
            self.assertEqual(methods.settings_files(), [json.loads(path.read_text(encoding="utf-8")) for path in sorted((ROOT / "recipes").glob("*.json"))])

    def test_chatgpt_gets_the_settings_of_the_computer_and_no_key(self):
        """Its engine passes no JARVIS_ variable on its own. Without them it would open no register, and it would look for its own Python."""
        manifest = json.loads((ROOT / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        start = json.loads((ROOT / manifest["mcpServers"]).read_text(encoding="utf-8"))["mcpServers"]["jarvis"]
        self.assertTrue(launches_server(start["args"]))
        self.assertEqual(manifest["interface"], json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["extensions"]["com.openai"]["interface"])
        self.assertLessEqual({*gate.HOST_NAMES} - {"PATH"} | {"UV_PYTHON"}, {*start["env_vars"]})
        self.assertEqual(len(set(start["env_vars"])), len(start["env_vars"]))
        self.assertEqual([name for name in start["env_vars"] if any(word in name for word in ("KEY", "SECRET", "TOKEN", "PASSWORD", "MODEL"))], [])
        self.assertNotIn("env", start)


if __name__ == "__main__":
    unittest.main()

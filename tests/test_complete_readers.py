"""Synthetic saved studies. No registry, service, journal or external data is required."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import run as cli
from graph import project, query
from kit import answer, blind, checks, datasets, engine, exposure, gate, objections, outcomes
from kit import period_execution as receipt, readiness, standing, store, study
from kit.store import digest, encode
from test_period_execution import FIELD, example, fixture
from test_period_execution_readers import record
from test_receipt_provenance import paired, partition


def saved(*, pnl=False, ordinary=False):
    if pnl:
        case, inputs = paired()
        if ordinary:
            rows = [{key: value for key, value in row.items() if key != FIELD} for row in inputs["rows"]]
            order, _, _ = fixture(rows, declared=False, typed=False)
            order["pnl_currency"] = "USD"
            inputs["rows"] = rows
            inputs["input_provenance"]["observations"] = partition(rows)
            result = study.analyze(order, rows, inputs["ledger"], inputs["marks"], input_provenance=inputs["input_provenance"])
            case = order, rows, {**result, "input_provenance": deepcopy(inputs["input_provenance"])}
    else:
        rows = example()
        if ordinary:
            for row in rows:
                del row[FIELD]
        case = fixture(rows, declared=not ordinary)
        case[2]["input_provenance"] = {"observations": partition(rows)}
        inputs = {"rows": rows, "input_provenance": deepcopy(case[2]["input_provenance"])}
    db, run = record(case)
    run.update(action="study", input=inputs, created="2018-07-01T00:00:00Z")
    inputs["arguments"] = {"partition": "training", "dataset_id": "synthetic-observations",
                           "ledger_dataset_id": "synthetic-ledger" if pnl else None,
                           "marks_dataset_id": "synthetic-marks" if pnl else None}
    return db, run, case[0]


def shortened(run):
    return {**run, "input": {**run["input"], "rows": None, "ledger": None, "marks": None}}


class Stored(TestCase):
    def rejected(self, db, run, order):
        before = digest(run)
        for item in (run, shortened(run)):
            shown = outcomes.readable(db, item)
            self.assertEqual(shown, {"withheld": receipt.WITHHELD})
            self.assertFalse(project.headline(shown))
            self.assertTrue(outcomes.left_open(db, item).startswith(receipt.WITHHELD))
        self.assertIsNone(readiness._result(run, order)["mean"])
        inputs = run["input"]
        objection = objections.run_check(order, inputs["rows"], run["output"], {"kind": "multiply_costs", "factor": 2}, inputs=inputs)
        self.assertEqual((objection["outcome"], objection["evidence"]), ("not_testable", {}))
        self.assertEqual(digest(run), before)

    def test_an_ordinary_study_reconciles_both_supporting_records_without_a_cost_receipt(self):
        for registered in (True, False):
            db, run, order = saved(pnl=True, ordinary=True)
            inputs, output = run["input"], run["output"]
            if not registered:
                del inputs["input_provenance"], inputs["arguments"], output["input_provenance"]
            for view in (run, shortened(run)):
                self.assertEqual(outcomes.readable(db, view), output)
                self.assertNotIn(receipt.NOTICE, outcomes.left_open(db, view) or "")
            self.assertIsNone(receipt.reader_status(order, inputs["rows"], output, inputs=inputs))
            self.assertIsNotNone(readiness._result(run, order)["mean"])
            for kind in ("ledger", "marks"):
                with self.subTest(registered=registered, missing=kind):
                    original = inputs.pop(kind)
                    self.rejected(db, run, order)
                    inputs[kind] = original

    def test_unsupported_pnl_never_supplies_an_answer_or_a_new_opening(self):
        for damage in ("net", "fee", "marks", "missing", "label", "link", "phase", "provenance"):
            with self.subTest(damage=damage):
                db, run, order = saved(pnl=True, ordinary=True)
                inputs, output = run["input"], run["output"]
                if damage == "net":
                    output["pnl"]["net"] = "-1205"
                elif damage == "fee":
                    inputs["ledger"][0]["fees"] = "0.03"
                elif damage == "marks":
                    inputs["marks"][0]["net_pnl"] = "-7"
                elif damage == "missing":
                    del output["pnl"]
                elif damage == "label":
                    inputs["arguments"]["marks_dataset_id"] = "synthetic-ledger"
                elif damage == "link":
                    del inputs["input_provenance"]
                elif damage == "phase":
                    output["pnl"]["phases"][0]["net"] = "5000"
                else:
                    for record in (inputs, output):
                        record["input_provenance"]["marks"]["row_count"] = 4
                self.rejected(db, run, order)
                self.assertFalse(answer.read(order, inputs["rows"], output, 1, inputs=inputs)["clear"])
                self.assertIsNone(readiness._power(run, order, {}, 20, 1))
                self.assertTrue(readiness._before_use(db, run, order, None))
                with self.assertRaises(ValueError):
                    checks.require_reconciled(order, inputs["rows"], output, inputs=inputs)

    def test_a_rebuilt_report_cannot_change_the_approved_currency(self):
        for ordinary in (True, False):
            db, run, order = saved(pnl=True, ordinary=ordinary)
            order["approved"]["pnl_currency"] = "USD"
            order["brief_sha256"] = digest(order["approved"])
            self.assertEqual(outcomes.readable(db, run)["pnl"]["net"], "3")
            order["pnl_currency"] = "EUR"
            inputs = run["input"]
            run["output"]["pnl"] = study.pnl_report(inputs["ledger"], inputs["marks"], "EUR")
            self.rejected(db, run, order)

    def test_old_reports_keep_their_original_money_when_the_new_headline_changes(self):
        db, run, order = saved(pnl=True, ordinary=True)
        with patch.object(study, "pnl_report", return_value={"net": "999"}):
            self.assertEqual(outcomes.readable(db, shortened(run))["pnl"]["net"], "3")
            run["output"]["pnl"]["maximum_drawdown"] = "-4"
            self.rejected(db, run, order)

    def test_old_inputs_cannot_silently_change_the_reporting_unit_or_add_an_attachment(self):
        for damage in ("currency", "symbol", "saved", "typed", "approval", "extra", "attribution"):
            with self.subTest(damage=damage):
                db, run, order = saved(pnl=True, ordinary=True)
                inputs, output = run["input"], run["output"]
                del inputs["input_provenance"], inputs["arguments"], output["input_provenance"]
                if damage == "currency":
                    order["pnl_currency"] = "UſD"
                elif damage == "symbol":
                    inputs["marks"][0]["currency"] = "CHF"
                elif damage == "saved":
                    inputs["profile_snapshot"] = {"research": {"pnl_currency": "CAD"}}
                elif damage == "typed":
                    order["approved"]["specification"] = {"study_type": "portfolio"}
                    order["brief_sha256"] = digest(order["approved"])
                elif damage == "approval":
                    order["approved"]["pnl_currency"] = "USD"  # hash still names the previous brief
                elif damage == "extra":
                    output["pnl"]["field"] = "a changed claim"
                else:
                    output["pnl"]["phases"][0]["explanation"] = "Invented"
                self.rejected(db, run, order)

    def test_stored_account_uses_the_split_role_and_can_recover_an_unstated_session_column(self):
        db, run, order = saved(pnl=True, ordinary=True)
        for source in (order, order["approved"]):
            source["analysis_method"].pop("session_column", None)
        order["brief_sha256"] = digest(order["approved"])
        self.assertEqual(outcomes.readable(db, run)["pnl"]["net"], "3")
        inputs, output = run["input"], run["output"]
        for kind, prior in inputs["input_provenance"].items():
            days = inputs["rows" if kind == "observations" else kind]
            rule = dict(kind="chronological", training_through="2017-01-01", date_column="exit_date" if kind == "observations" else "date")
            source = {k: prior[k] for k in ("dataset_id", "kind", "source", "version", "evidence", "sha256")}
            starting = {"source": source, "rule": rule, "partitions": {"holdout": datasets._partition(source, rule, "holdout", days)}}
            inputs["input_provenance"][kind] = datasets.partition_provenance(starting, "holdout")
        output["input_provenance"] = deepcopy(inputs["input_provenance"])
        inputs["arguments"]["partition"] = "holdout"
        self.assertEqual(outcomes.readable(db, shortened(run))["pnl"]["net"], "3")
        inputs["arguments"]["partition"] = "training"
        self.rejected(db, run, order)

    def test_every_projection_reads_the_same_saved_arrays(self):
        db, run, order = saved(pnl=True)
        expected = outcomes.readable(db, run)
        self.assertEqual(expected["pnl"]["net"], "3")
        self.assertIn(receipt.NOTICE, expected["limitations"])
        self.assertFalse(receipt.reader_status(order, run["input"]["rows"], run["output"]))
        for missing in (("rows", "ledger", "marks"), ("ledger",), ("marks",), ("ledger", "marks"), ("rows", "marks")):
            for nulls in (True, False):
                with self.subTest(missing=missing, nulls=nulls):
                    light = deepcopy(run)
                    for key in missing:
                        if nulls:
                            light["input"][key] = None
                        else:
                            del light["input"][key]
                    before = digest(light)
                    self.assertEqual(outcomes.readable(db, light), expected)
                    self.assertIn(receipt.NOTICE, outcomes.left_open(db, light))
                    self.assertTrue(outcomes._schedule_agrees(db, light, order))
                    self.assertEqual(digest(light), before)
        for changed in ({"ledger": []}, {"marks": [{}]}, {"arguments": {"partition": "confirmation"}}):
            light = shortened(run)
            light["input"].update(changed)
            self.assertEqual(outcomes.readable(db, light), {"withheld": receipt.WITHHELD})

    def test_missing_empty_and_one_sided_saved_arrays_never_verify_pnl(self):
        for keys in (("ledger",), ("marks",), ("ledger", "marks")):
            for absent in ("omitted", None, [], {}):
                with self.subTest(keys=keys, absent=absent):
                    db, run, order = saved(pnl=True)
                    for key in keys:
                        if absent == "omitted":
                            del run["input"][key]
                        else:
                            run["input"][key] = absent
                    self.rejected(db, run, order)

    def test_recheck_the_entire_pnl_report_and_its_support(self):
        for change in ("net", "currency", "phase", "claim", "fee", "mark"):
            with self.subTest(change=change):
                db, run, order = saved(pnl=True)
                pnl = run["output"]["pnl"]
                if change == "net":
                    pnl["net"] = "70123"
                elif change == "currency":
                    pnl["currency"] = "CNY"
                elif change == "phase":
                    pnl["phases"][0]["net"] = "70123"
                elif change == "claim":
                    pnl["execution_verified"] = True
                else:
                    name = "ledger" if change == "fee" else "marks"
                    rows = run["input"][name]
                    rows[0]["fees" if name == "ledger" else "net_pnl"] = "1"
                    # Make the edited array and both metadata copies agree.
                    # The monetary reconciliation must still catch the error.
                    for key in ("input", "output"):
                        run[key]["input_provenance"][name] = partition(rows, name)
                self.rejected(db, run, order)

    def test_source_identity_and_extra_partition_assertions_are_checked_even_if_copies_match(self):
        for kind in ("observations", "ledger", "marks"):
            for field, value in (("partition_id", "a"*64), ("source", "another"), ("execution_verified", True)):
                with self.subTest(kind=kind, field=field):
                    db, run, order = saved(pnl=True)
                    for key in ("input", "output"):
                        run[key]["input_provenance"][kind][field] = value
                    self.rejected(db, run, order)

    def test_training_exposure_matches_the_register_report_without_claiming_freshness(self):
        for shared in (True, False):
            for held in (0, 1):
                db, run, order = saved(pnl=shared)
                look = dict(checked_against="shared register" if shared else "this journal only",
                            holdout_freshness="repeated" if held else "unknown", earlier_looks_at_this_data=2,
                            earlier_looks_at_this_holdout=held, note=exposure.NOTES["spent" if held else "training"]
                            + ("" if shared else exposure.JOURNAL_ONLY))
                run["output"]["exposure"] = look
                self.rejected(db, run, order)
                run["input"]["exposure"] = deepcopy(look)
                self.assertEqual(outcomes.readable(db, shortened(run))["exposure"], look)
                for change in ({"holdout_freshness": "fresh"}, {"earlier_looks_at_this_holdout": 3},
                               {"earlier_looks_at_this_data": True}, {"execution_verified": True}, {"note": "Fully executed."}):
                    with self.subTest(shared=shared, held=held, change=change):
                        for key in ("input", "output"):
                            run[key]["exposure"] = {**look, **change}
                        self.rejected(db, run, order)


class Surfaces(TestCase):
    def test_row_trace_requires_the_receipt_and_original_evidence_before_export(self):
        db, run, order = saved()
        db.db = SimpleNamespace(close=lambda: None)
        with (patch.object(store.Journal, "reader", return_value=db), patch.object(gate, "record"), patch.object(gate, "rows"),
              patch.object(standing, "shown", return_value={}), patch.object(outcomes, "intact", return_value=True) as intact):
            shown = blind.row_trace(None, run["id"])
            self.assertEqual(shown["notice"], receipt.NOTICE)
            self.assertEqual(shown["totals"]["value"], run["output"]["mean_excess_change"])
            intact.return_value = None
            with self.assertRaisesRegex(ValueError, "cannot be verified"):
                blind.row_trace(None, run["id"])
            intact.return_value = True
            run["input"]["rows"][0][FIELD] = "{}"
            with self.assertRaises(ValueError) as caught:
                blind._trace(run, order["approved"]["specification"])
            self.assertEqual(caught.exception.code, "costs_unreconciled")
            out, err = StringIO(), StringIO()
            with (redirect_stdout(out), redirect_stderr(err), patch.object(cli, "write_json_result") as export):
                self.assertEqual(cli.command(SimpleNamespace(action="row-trace", run=run["id"], state=None, output=None)), 1)
            export.assert_not_called()
            self.assertIn("costs_unreconciled", err.getvalue())
            self.assertEqual(out.getvalue(), "")

    def test_ordinary_trace_and_existing_digest_check_survive(self):
        db, run, order = saved(ordinary=True)
        db.db = SimpleNamespace(close=lambda: None)
        with (patch.object(store.Journal, "reader", return_value=db), patch.object(gate, "record"), patch.object(gate, "rows"),
              patch.object(outcomes, "intact", return_value=True)):
            shown = blind.row_trace(None, run["id"])
            self.assertNotIn("notice", shown)
            self.assertEqual(shown["totals"]["value"], run["output"]["mean_excess_change"])
            run["output"]["specification"]["trace"]["rows_sha256"] = "0"*64
            with self.assertRaisesRegex(ValueError, "rebuilt trace differs"):
                blind.row_trace(None, run["id"])

    def test_recovery_keeps_the_damage_location_without_results_or_repeated_event_values(self):
        _, run, _ = saved()
        row = {**run, "factory": "study", "input": "{", "output": encode(run["output"]), "telemetry": "{}"}
        event = dict(seq=1, at=run["created"], kind="review_objections", details=encode({"mean": "70123"}))
        def execute(statement, values):
            return SimpleNamespace(fetchone=lambda: row) if statement.startswith("SELECT * FROM runs") else [event]
        db = SimpleNamespace(db=SimpleNamespace(execute=execute))
        db.get = lambda key: store.Journal.get(db, key)
        db._wait = lambda fn, *args: fn(*args)
        shown = engine.show(db, run["id"])
        self.assertEqual((shown["status"], shown["unreadable"][0]["record"]), ("unreadable", "input"))
        self.assertIsNone(shown["evidence_sha256"])
        self.assertIsNone(shown["eval"])
        self.assertEqual(set(shown["output"]), {"withheld"})
        self.assertEqual(shown["events"][0]["kind"], event["kind"])
        self.assertNotIn("70123", encode(shown))
        self.assertNotIn("Mean excess change", cli.markdown(shown))

    def test_compact_graph_keeps_the_notice_with_the_numbers(self):
        db, run, order = saved(pnl=True)
        finding = dict(input_provenance=run["input"]["input_provenance"], profile_id=None, revision=1, partition="training",
                       evidence_sha256="f"*64, hypothesis="x"*500, metric="Return", question=order["question"],
                       method=order["analysis_method"], approval_run_id=None)
        for damaged in (False, True):
            if damaged:
                run["output"]["pnl"]["net"] = "70123"
            view = project._Projection(None, None, None)
            view.records = SimpleNamespace(get=db.get, events={}, links={}, judged=lambda _: ("recorded", False, finding, shortened(run), None))
            view.held = SimpleNamespace(notes=lambda name: {}, shared_rows=lambda name: {})
            with patch.object(blind, "status", return_value=None), patch.object(objections, "status", return_value=None):
                view.study({})
            graph = query.Graph({"nodes": view.nodes, "edges": view.edges})
            compact = query.search(graph, kinds=["study"])[0]["nodes"][0]
            whole = query.explain(graph, compact["id"])[0]["node"]
            for item in (compact, whole):
                if damaged:
                    self.assertFalse(item["numbers"])
                    self.assertEqual(item["evidence"], "unverified")
                else:
                    self.assertTrue(item["numbers"])
                    self.assertIn(receipt.NOTICE, item["text"])
                    self.assertTrue(item["text"].startswith(query.INVENTED))

"""In-memory synthetic portfolios. No dataset, journal or external source access."""
from copy import deepcopy
import json
from unittest import TestCase

from kit import checks, datasets, outcomes, period_execution as receipt, study
from kit.store import digest, encode
from test_period_execution import CUTOFF, FIELD, example, explained, findings, fixture
from test_period_execution_readers import record, recorded


def partition(rows, kind="observations"):
    column = "exit_date" if kind == "observations" else "date"
    rule = {"kind": "chronological", "date_column": column, "training_through": CUTOFF}
    source = {"dataset_id": "synthetic-" + kind, "kind": kind, "version": "1", "source": "Synthetic",
              "evidence": "synthetic", "sha256": digest(["synthetic file", kind])}
    return datasets.partition_provenance({"source": source, "rule": rule, "partitions": {
        "training": datasets._partition(source, rule, "training", rows)}}, "training")


def paired():
    order, rows, _ = fixture(example(), typed=False)
    order["pnl_currency"] = "USD"
    ledger = [{"date": "2018-02-01", "trade_id": "synthetic", "lifecycle": "exit", "basis": "net_mark", "net_pnl": "3"}]
    marks = [{"date": "2018-02-01", "net_pnl": "3"}, {"date": "2018-02-02", "net_pnl": "0"}]
    provenance = {key: partition(data, key) for key, data in (("observations", rows), ("ledger", ledger), ("marks", marks))}
    output = study.analyze(order, rows, ledger, marks, input_provenance=provenance)
    output["input_provenance"] = provenance
    return (order, rows, output), dict(rows=rows, ledger=ledger, marks=marks, input_provenance=deepcopy(provenance))


class Receipt(TestCase):
    def rejected(self, case):
        before = encode(case)
        order, rows, output = case
        self.assertIs(receipt.reader_status(*case), False)
        with self.assertRaises(ValueError) as caught:
            checks.require_reconciled(*case, provenance=output["input_provenance"])
        self.assertEqual(caught.exception.code, "costs_unreconciled")
        self.assertIn("costs_wrong", [f["code"] for f in checks.blockers(findings(case))])
        self.assertFalse(explained(findings(case)))
        self.assertEqual(outcomes.readable(*record(case)), {"withheld": receipt.WITHHELD})
        self.assertEqual(before, encode(case))

    def test_no_extra_headlines_or_edited_fill_claims(self):
        base = recorded(fixture(example()))
        for key, value in (("mean_excess", "77.7"), ("fill_rates", {"all_orders": {"rate": "100"}}),
                           ("execution_verified", True), ("executed_volume", "100"), ("limitations", ["All fills observed."]),
                           ("risk", "All fills observed."), ("timing", {"availability_shown": True, "filled": True}),
                           ("instruments", True), ("periods_chosen_by_name", 7), ("gaps_between_periods", {})):
            with self.subTest(key=key):
                case = deepcopy(base)
                case[2][key] = value
                self.rejected(case)

    def test_observation_metadata_is_checked_against_the_actual_rows(self):
        base = fixture(example())
        base[2]["input_provenance"] = {"observations": partition(base[1])}
        self.assertIs(receipt.reader_status(*base), True)
        checks.require_reconciled(*base, provenance=base[2]["input_provenance"])
        for key, value in (("row_count", 777), ("row_count", 3.0), ("session_count", "3"), ("session_count", 4),
                           ("kind", "ledger"), ("dataset_id", ""), ("partition_id", None), ("partition", "holdout"),
                           ("purged_rows", -1), ("date_column", "entry_date"), ("partition_sha256", digest(base[1][::-1])),
                           ("split_rule", {"kind": "user_hash", "training_percent": 80}),
                           ("split_rule", {"kind": "chronological", "date_column": "exit_date", "training_through": "2018-04-01"})):
            with self.subTest(key=key, value=value):
                case = deepcopy(base)
                case[2]["input_provenance"]["observations"][key] = value
                self.rejected(case)
        short = recorded(fixture(example()[:1]))
        short[2]["input_provenance"]["observations"]["row_count"] = True
        self.rejected(short)

    def test_fixed_check_context_cannot_disagree_with_the_supplied_partition(self):
        case = recorded(fixture(example()))
        source = case[2]["input_provenance"]["observations"]
        for change in ({"row_count": 4}, {"kind": "marks"}, {"partition_id": "another"}, {"dataset_id": "another"},
                       {"session_count": 2}, {"partition_sha256": "a"*64}, {"split_rule": {"kind": "user_hash"}}):
            with self.subTest(change=change):
                items = findings(case, partition={**source, **change})
                self.assertIn("costs_wrong", [f["code"] for f in checks.blockers(items)])
                self.assertFalse(explained(items))

    def test_provenance_must_describe_the_actual_result_kinds(self):
        for typed in (True, False):
            for kinds in (("ledger",), ("marks",), ("ledger", "marks"), ("other",)):
                with self.subTest(typed=typed, kinds=kinds):
                    case = recorded(fixture(example(), typed=typed))
                    for kind in kinds:
                        case[2]["input_provenance"][kind] = {"role": "training", "training_through": CUTOFF}
                    self.rejected(case)

    def test_valid_paired_ledger_and_marks_remain_available_only_on_the_same_training_split(self):
        base, inputs = paired()
        self.assertIs(receipt.reader_status(*base, inputs=inputs), True)
        self.assertEqual(len(explained(findings(base))), 1)
        checks.require_reconciled(*base, provenance=base[2]["input_provenance"], inputs=inputs)
        with self.assertRaises(ValueError) as conflict:
            checks.require_reconciled(*base, provenance=base[2]["input_provenance"],
                                      inputs={**inputs, "input_provenance": {}})
        self.assertEqual(conflict.exception.code, "costs_unreconciled")
        for incomplete in (None, {"ledger": inputs["ledger"]}, {"marks": inputs["marks"]}, {}):
            with self.subTest(missing=sorted((incomplete or {}).keys())), self.assertRaises(ValueError) as caught:
                checks.require_reconciled(*base, provenance=base[2]["input_provenance"], inputs=incomplete)
            self.assertEqual(caught.exception.code, "costs_unreconciled")
        for name in ("ledger", "marks"):
            for key, value in (("role", "holdout"), ("role", "confirmation"), ("kind", "observations"),
                               ("training_through", "2018-04-30"), ("split_rule", {"kind": "user_hash"})):
                with self.subTest(name=name, key=key):
                    case = deepcopy(base)
                    case[2]["input_provenance"][name][key] = value
                    self.rejected(case)
            for change in ({"row_count": 77}, {"session_count": 8}, {"partition_sha256": "0"*64}):
                with self.subTest(name=name, change=change):
                    case, given = deepcopy((base, inputs))
                    given["input_provenance"][name].update(change)
                    case[2]["input_provenance"][name].update(change)
                    self.assertIs(receipt.reader_status(*case, inputs=given), False)
        result = deepcopy(base)
        result[2]["pnl"]["net"] = "777"
        self.assertIs(receipt.reader_status(*result, inputs=inputs), False)
        for change in ({"marks": None}, {"arguments": {"dataset_id": "other"}}, {"arguments": {"marks_dataset_id": "other"}}):
            self.assertIs(receipt.reader_status(*base, inputs={**inputs, **change}), False)

    def test_reserved_check_is_a_complete_name_and_extra_declarations_cannot_conflict(self):
        rows = example()
        for row in rows:
            row.pop(FIELD)
        ordinary = fixture(rows, declared=False)
        for check in ("Period execution v10 represents another synthetic series.", "period_execution_v11:sha256=0",
                      "period_execution_v2", "period_execution_v1beta", "period_execution_v1_extra"):
            with self.subTest(check=check):
                ordinary[0]["checks"] = [check]
                self.assertIs(receipt.reader_status(*ordinary), None)
                checks.require_reconciled(*ordinary)
        for check in ("Period execution v1 represents this estimate.", "ＰＥＲＩＯＤ－ＥＸＥＣＵＴＩＯＮ－Ｖ１", FIELD + ":sha256="):
            with self.subTest(check=check):
                ordinary[0]["checks"] = [check]
                self.assertIs(receipt.reader_status(*ordinary), False)
        case = recorded(fixture(example()))
        case[0]["recipe"] = {"checks": [receipt.PREFIX + "1"*64]}
        self.rejected(case)

    def test_dot_path_alias_cannot_reuse_one_locator_for_two_charges(self):
        rows = example()
        cell = json.loads(rows[1][FIELD])
        left, right = cell["components"]
        right["source"] = left["source"].replace("/spread", "/./spread")
        rows[1][FIELD] = encode(cell)
        self.rejected(recorded(fixture(rows)))

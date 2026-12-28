"""The holdout stays out of reach until a training run is frozen, and a freeze opens every input or none."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
import sqlite3
import sys
import unittest
from unittest.mock import patch

from evidence_support import ready
from holdout_fixtures import CUTOFF, CheckoutCase, JournalCase, Panel, csv_bytes, dump, planted_events, training_events
from kit import engine
from test_plan import stated

PLANTED = ("quagga", "zebu", "7391.0", "8002.5", "2087-")


def leaks(*values):
    text = " ".join(str(value) for value in values)
    return [word for word in PLANTED if word in text]


def ledger(dates, amount):
    return [{"date": day, "trade_id": f"t-{day}", "lifecycle": "entry", "price_pnl": amount, "fees": "0", "carry_cost": "0",
             "dividends": "0", "net_pnl": amount} for day in dates]


class FreezeTests(JournalCase):
    def ready(self):
        panel = Panel("panel", training_events(), planted_events())
        self.register(panel)
        self.desk.split("panel")
        order = self.desk.order()
        return panel, order, self.desk.study(order, "panel")

    def test_nothing_shows_a_holdout_row_before_the_freeze(self):
        panel, order, training = self.ready()
        seen = [training, self.desk.split("panel"), self.desk.refused("study", parent=order, dataset_id="panel", partition="holdout"),
                self.desk.refused("split-dataset", dataset_id="panel", training_through="2087-03-05", date_column="date"),
                engine.operate(self.desk.state, "show", run=training["run_id"]), engine.operate(self.desk.state, "list-datasets")]
        self.assertEqual(leaks(*seen, dump(self.desk.state)), [])
        self.assertEqual(leaks(*(path.read_bytes() for path in self.desk.state.rglob("*") if path.is_file())), [])
        self.desk.freeze(training)
        self.assertEqual(self.desk.study(order, "panel", "holdout")["output"]["n"], 40)

    def test_an_unreadable_holdout_value_is_refused_without_quoting_it(self):
        rows = [*training_events(), *planted_events()]
        for name, change in (("date", {"date": "2087-quagga"}), ("columns", None)):
            content = csv_bytes([*rows, {**rows[-1], **(change or {})}]) + (b"" if change else b"2087-05-01,quagga,zebu\n")
            self.register(Panel(name, [], content=content))
            message = self.desk.refused("split-dataset", dataset_id=name, training_through=CUTOFF, date_column="date")
            self.assertEqual(leaks(message, dump(self.desk.state)), [])

    def drifted(self, **changes):
        """An inconsistent registry entry at the first freeze is refused, and putting it back is enough."""
        panel, order, training = self.ready()
        self.write_registry({"panel": {**panel.entry(), **changes}})
        before = dump(self.desk.state)
        message = self.desk.refused("freeze-training", run=training["run_id"])
        self.assertIn("still sealed", message)
        self.assertEqual(leaks(message, self.opening_refused(before)), [])
        self.write_registry({"panel": panel.entry()})
        self.desk.freeze(training)
        self.desk.study(order, "panel", "holdout")

    def test_hash_drift(self):
        self.drifted(sha256="f" * 64)

    def test_label_drift(self):
        self.drifted(evidence="operator_registered")

    def test_version_drift(self):
        self.drifted(version="revised")

    def test_a_changed_file_keeps_the_holdout_sealed(self):
        panel, _, training = self.ready()
        (self.data / panel.filename).write_bytes(panel.content.replace(b"zebu", b"zebU"))
        before = dump(self.desk.state)
        self.assertIn("still sealed", self.desk.refused("freeze-training", run=training["run_id"]))
        self.assertEqual(leaks(self.opening_refused(before)), [])

    def test_control_moved_identical_file(self):
        panel, order, training = self.ready()
        (self.data / "deep").mkdir()
        (self.data / panel.filename).rename(self.data / "deep/elsewhere.csv")
        self.write_registry({"panel": {**panel.entry(), "path": "deep/elsewhere.csv"}})
        self.desk.freeze(training)
        self.desk.study(order, "panel", "holdout")

    def test_one_bad_input_keeps_all_three_sealed(self):
        first, last = [row["date"] for row in training_events()], sorted({row["date"] for row in planted_events()})
        panels = [Panel("panel", training_events(), planted_events()),
                  Panel("ledger", ledger(first, "12.5"), ledger(last, "7391.0"), kind="ledger"),
                  Panel("marks", [{"date": day, "net_pnl": "12.5"} for day in first], [{"date": day, "net_pnl": "7391.0"} for day in last], kind="marks")]
        self.register(*panels)
        for panel in panels:
            self.desk.split(panel.name)
        order, pnl = self.desk.order(pnl_currency="USD"), {"ledger_dataset_id": "ledger", "marks_dataset_id": "marks"}
        training = self.desk.study(order, "panel", **pnl)
        good = self.entries
        for name in good:
            for change in ({"version": "2"}, {"evidence": "operator_registered"}, {"sha256": "0" * 64}, {"path": "gone.csv"}):
                with self.subTest(name, **change):
                    before = dump(self.desk.state)
                    self.write_registry({**good, name: {**good[name], **change}})
                    self.assertIn("still sealed", self.desk.refused("freeze-training", run=training["run_id"]))
                    self.assertEqual(leaks(self.opening_refused(before)), [])
        self.write_registry(good)
        self.desk.freeze(training)
        self.assertEqual(self.desk.study(order, "panel", "holdout", **pnl)["output"]["pnl"]["net"], str(7391 * 30) + ".0")

    def test_one_freeze_wins_across_aliases_and_processes(self):
        panel = Panel("panel", training_events(), planted_events())
        self.register(panel, Panel("twin", [], content=panel.content))
        runs = []
        for name in ("panel", "twin"):
            self.desk.split(name)
        orders = [self.desk.order(f"number {word}", evidence_plan=stated(claim="estimate", attempts_elsewhere={"count": 5, "note": "Six ideas on one file."})) for word in "abcdef"]
        for order, name in zip(orders, ("panel", "twin") * 3):
            runs.append(self.desk.study(order, name)["run_id"])
        results = self.race(*(("freeze-training", {"run": run, **ready(self.desk.state, run)}) for run in runs))
        self.assertEqual(sorted(code for code, _ in results), [0, 1, 1, 1, 1, 1], results)
        self.assertTrue(all("already frozen" in text for code, text in results if code), results)
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dataset_freezes").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM dataset_partitions").fetchone()[0], 3)


class EngineeringTests(CheckoutCase):
    def setUp(self):
        super().setUp()
        self.panel = Panel("sample", training_events(), planted_events(4, 4))
        self.register(self.panel)

    def check(self, content, command="pass", name="example.csv"):
        (self.checkout / name).write_bytes(content)
        return engine.operate(self.desk.state, "engineering", repo=self.checkout, ticket="Fixture", file=[name],
                              check=[sys.executable, "-B", "-c", command], trace="off")

    def blocked(self, content, **options):
        result = self.check(content, **options)
        self.assertEqual((result["status"], leaks(json.dumps(result), dump(self.desk.state))), ("failed", []))
        self.assertIn("sample", result["output"]["error"])

    def test_control_exact_copy_blocked(self):
        self.desk.split("sample")
        self.blocked(self.panel.content)

    def test_control_unrelated_fixture_allowed(self):
        self.desk.split("sample")
        self.assertEqual(self.check(b"label,value\nexample,20\n")["status"], "ok")

    def test_append_before_split(self):
        self.blocked(self.panel.content + b"2099-03-02,extra,one,1,2,3,calm\n")

    def test_extra_column_after_split(self):
        self.desk.split("sample")
        lines = self.panel.content.splitlines()
        self.blocked(b"".join(line + (b",FR\n" if number else b",region\n") for number, line in enumerate(lines)))

    def test_reordered_columns_one_row_and_a_copy_in_code(self):
        self.desk.split("sample")
        rows = planted_events(4, 4)
        self.blocked(csv_bytes([dict(reversed(row.items())) for row in rows[2:3]]))
        line = csv_bytes(rows[:1]).splitlines()[1]
        self.blocked(b'ROWS = [\n    "' + line + b'",\n]\n', name="case.py")

    def test_the_file_is_accepted_once_its_holdout_is_open(self):
        self.desk.opened("sample")
        self.assertEqual(self.check(self.panel.content)["status"], "ok")

    def failed_stream(self, stream):
        marker, out, err = "SYNTHETIC_VALUE_7Kz3n9", io.StringIO(), io.StringIO()
        # The second print pushes the key across the 2,000 character cut.
        for padding in (0, 1990):
            with self.subTest(padding=padding), patch.dict(os.environ, {"TEST_API_KEY": marker}), redirect_stderr(err), redirect_stdout(out):
                result = self.check(b"label,value\nexample,20\n", "import os,sys;"
                                    f"print(os.getenv('TEST_API_KEY','')+'x'*{padding},file=sys.{stream});sys.exit(1)")
                self.assertIn("exited 1", result["output"]["error"])
            shown = err.getvalue() + out.getvalue()
            self.assertIn("[REDACTED]" if not padding else "x" * 1900, shown)
            for text in (shown, str(result), str(dump(self.desk.state))):
                self.assertNotIn(marker[-6:], text)  # Not even its end, which a cut before the masking would leave.

    def test_failed_stdout(self):
        self.failed_stream("stdout")

    def test_failed_stderr(self):
        self.failed_stream("stderr")

    def test_a_failed_check_cannot_save_the_sealed_rows_it_printed(self):
        with redirect_stderr(io.StringIO()):
            result = self.check(b"label,value\n", f"print(open({str(self.data / 'sample.csv')!r}).read());raise SystemExit(1)")
        self.assertEqual((result["status"], leaks(json.dumps(result), dump(self.desk.state))), ("failed", []))


if __name__ == "__main__":
    unittest.main()

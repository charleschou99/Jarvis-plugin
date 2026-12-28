"""One split per content, used holdouts, event identity, the exposure register and holding periods across a cutoff."""
from contextlib import closing
import csv
from datetime import date, timedelta
import json
import random
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

import evidence_support
from holdout_fixtures import CUTOFF, ROOT, Desk, JournalCase, Panel, csv_bytes, dump, events, freshness, known
from kit import engine, exposure, outcomes, validation
from kit.store import Journal, digest, encode

HELD = ROOT / "tests/fixtures/held-windows-synthetic-v1.csv"
LATER = "2025-02-03"


def moved(number, _):
    """Values that no row of `known` has."""
    return f"31.{number}7"


def rows_of(state, run_id):
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db:
        return json.loads(db.execute("SELECT input FROM runs WHERE id=?", (run_id,)).fetchone()[0]).get("rows")


def split_as_before(desk, name, column="date", cutoff=CUTOFF):
    """Record a split exactly as the previous version did: both sides stored, no lineage."""
    from kit import datasets
    db = Journal(desk.state)
    try:
        catalog = datasets.registry(ROOT)
        rows = sorted(datasets.snapshot(catalog, name)[1], key=lambda row: row[column])
        record = {"source": datasets.metadata(name, catalog[name]), "created": "2025-01-01T00:00:00+00:00", "partitions": {},
                  "rule": {"kind": "chronological", "date_column": column, "training_through": cutoff}}
        with db.db:
            for role, chosen in (("training", [r for r in rows if r[column] <= cutoff]), ("holdout", [r for r in rows if r[column] > cutoff])):
                sha = digest(chosen)
                part = {"partition_id": digest({"source": record["source"], "rule": record["rule"], "role": role, "sha256": sha}),
                        "sha256": sha, "row_count": len(chosen), "session_count": len({r[column] for r in chosen})}
                record["partitions"][role] = part
                db.db.execute("INSERT INTO dataset_partitions VALUES (?,?)", (part["partition_id"], encode(chosen)))
            db.db.execute("INSERT INTO dataset_splits VALUES (?,?)", (name, encode(record)))
    finally:
        db.db.close()
    return record


class OneSplit(JournalCase):
    def copies(self, rows):
        """The same table written in other ways."""
        plain = csv_bytes(rows)
        return {
            "bytes": plain, "crlf": csv_bytes(rows, "\r\n"), "quoted": csv_bytes(rows, quoting=csv.QUOTE_ALL), "bom": b"\xef\xbb\xbf" + plain,
            "rows": csv_bytes(rows[::-1]), "columns": csv_bytes([dict(reversed(row.items())) for row in rows]),
            "added": csv_bytes([{**row, "region": f"r{number}"} for number, row in enumerate(rows)]),
            "removed": csv_bytes([{key: value for key, value in row.items() if key != "cohort"} for row in rows]),
            "spaced": csv_bytes([{key: f" {value} " if key == "event_id" else value for key, value in row.items()} for row in rows])}

    def test_the_same_table_in_any_form_keeps_one_split(self):
        rows = known()
        self.real("first", rows)
        self.desk.split("first")
        for name, content in self.copies(rows).items():
            with self.subTest(name):
                self.register(Panel(name, [], content=content, evidence=None))
                before = dump(self.desk.state)
                message = self.desk.refused("split-dataset", dataset_id=name, training_through=LATER, date_column="date")
                self.assertIn("same data", message)
                self.assertIn(CUTOFF, message)
                self.assertEqual(dump(self.desk.state), before)
                self.assertEqual(self.desk.split(name)["partitions"]["training"]["row_count"], 3)

    def test_a_renamed_split_column_is_compared_by_its_content(self):
        rows = known()
        self.real("first", rows)
        self.desk.split("first")
        self.real("renamed", [{"session" if key == "date" else key: value for key, value in row.items()} for row in rows])
        self.desk.refused("split-dataset", dataset_id="renamed", training_through=LATER, date_column="session")
        self.desk.split("renamed", column="session")

    def test_shared_rows_do_not_make_one_dataset_and_seen_ones_are_not_new(self):
        rows = known(event_type=lambda *_: None)
        self.real("first", rows)
        self.desk.holdout("first", before_09=True)  # The present rules open no holdout whose rows identify no event.
        self.real("longer", [*rows, *known("NEW", (), ("2025-03-03",), event_type=lambda *_: None)])
        order = self.desk.opened("longer", "second", LATER, before_09=True)
        lineage = {row[0]: json.loads(row[2]) for row in dump(self.desk.state)["journal.sqlite3:dataset_lineage"]}
        self.assertEqual(lineage["longer"]["overlaps"], ["first"])
        self.assertEqual(freshness(self.desk.study(order, "longer", "holdout")), "repeated")

    def test_one_of_many_simultaneous_rules_wins(self):
        content = csv_bytes(known())
        names = [f"copy-{number}" for number in range(6)]
        self.register(*(Panel(name, [], content=content, evidence=None) for name in names))
        cutoffs = ("2025-01-06", "2025-01-07", "2025-01-08", CUTOFF, LATER, "2025-02-04")
        results = self.race(*(("split-dataset", name, "--training-through", cutoff) for name, cutoff in zip(names, cutoffs)))
        self.assertEqual(sorted(code for code, _ in results), [0, 1, 1, 1, 1, 1], results)
        self.assertTrue(all("same data" in text for code, text in results if code), results)

    def test_a_split_and_a_freeze_read_and_write_under_one_lock(self):
        """The split reads under the lock. The freeze reads a large file before it, so that nobody waits, and decides and writes under it: there
        it takes only rows with the digest of the split, after every question was asked again (test_readiness.Unlocked)."""
        # Two processes seldom meet in the short time between the check and the write, so look for the lock itself.
        from kit import datasets
        self.real("first", known())
        read, locked = datasets.snapshot, []

        def snapshot(*args):
            with closing(sqlite3.connect(self.desk.state / "journal.sqlite3", timeout=0, isolation_level=None)) as other:
                try:
                    other.execute("BEGIN IMMEDIATE")
                    locked.append(False)
                except sqlite3.OperationalError:
                    locked.append(True)
            return read(*args)

        store, stored = datasets._store_rows, []

        def storing(db, *args):
            stored.append(db.db.in_transaction)
            return store(db, *args)

        with patch.object(datasets, "snapshot", snapshot), patch.object(datasets, "_store_rows", storing):
            self.desk.opened("first")
        self.assertEqual((locked, stored), ([True, False], [True, True]))

    def test_an_alias_never_reopens_training_or_holdout(self):
        rows = known()
        self.real("first", rows)
        for name, content in self.copies(rows).items():
            self.register(Panel(name, [], content=content, evidence=None))
        early = self.desk.order("early")
        self.desk.split("added")
        trained = self.desk.study(early, "added")
        order = self.desk.opened("first", "second")
        for stage in ("frozen", "spent"):
            self.assertIn("already frozen", self.desk.refused("freeze-training", run=trained["run_id"]))
            for name in ("bytes", "rows", "added"):
                self.desk.split(name)
                for work in (order, early):
                    for partition in ("training", "holdout"):
                        with self.subTest(stage, name=name, partition=partition):
                            result = engine.operate(self.desk.state, "study", parent=work, dataset_id=name, partition=partition)
                            self.assertEqual(result["status"], "failed")
                            self.assertRegex(result["output"]["error"], "already been frozen|Freeze a successful")
                            self.assertIsNone(rows_of(self.desk.state, result["run_id"]))
            self.desk.study(order, "first", "holdout")

    def test_a_link_to_the_same_file_is_the_same_data(self):
        self.real("first", known())
        self.desk.opened("first")
        target, link = self.root / "linked", self.data / "link"
        target.mkdir()
        (target / "panel.csv").write_bytes(csv_bytes(known()))
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        self.addCleanup(link.rmdir if os.name == "nt" else link.unlink)
        self.write_registry({**self.entries, "linked": {**self.entries["first"], "path": "link/panel.csv"}})
        self.assertIn("same data", self.desk.refused("split-dataset", dataset_id="linked", training_through=LATER, date_column="date"))
        self.desk.split("linked")
        self.assertIn("already been frozen", self.desk.refused("study", parent=self.desk.order("second"), dataset_id="linked"))

    def test_a_file_swapped_after_it_was_hashed_changes_nothing(self):
        rows = known()
        self.real("first", rows)
        order, path = self.desk.order(), self.data / "first.csv"
        original, read, reads = path.read_bytes(), Path.read_bytes, []

        def swapping(opened):
            content = read(opened)
            if opened.name == "first.csv":
                reads.append(opened)
                opened.write_bytes(original.replace(b"21.", b"99."))
            return content

        with patch.object(Path, "read_bytes", swapping):
            self.desk.split("first")
            path.write_bytes(original)
            training = self.desk.study(order, "first")
            # The freeze reads before the lock and looks at the file again under it. A file that changed in between opens nothing.
            self.assertIn("is not the registered one", self.desk.refused("freeze-training", run=training["run_id"], **evidence_support.ready(self.desk.state, training["run_id"])))
        self.assertEqual(len(reads), 2)  # The split and the freeze each hash and use one read.
        path.write_bytes(original)
        self.desk.freeze(training)
        path.write_bytes(original.replace(b"21.", b"99."))
        # A source file that is no longer the registered one stops the study. The rows recorded at the split are used once it is back.
        self.assertIn("is not the registered one", self.desk.refused("study", parent=order, dataset_id="first", partition="holdout"))
        path.write_bytes(original)
        held = self.desk.study(order, "first", "holdout")
        self.assertEqual(rows_of(self.desk.state, held["run_id"]), rows[3:])

    def test_a_repeated_column_name_is_refused(self):
        lines = csv_bytes(known()).splitlines()
        self.register(Panel("twice", [], content=lines[0] + b",date\n" + b"".join(line + b",2025-01-01\n" for line in lines[1:])))
        self.desk.refused("split-dataset", dataset_id="twice", training_through=CUTOFF, date_column="date")


class Spent(JournalCase):
    share_register_first = False

    def killed(self, target):
        """Run the holdout study in another process that dies at `target`."""
        code = (f"import os,sys\nfrom unittest.mock import patch\nfrom kit import engine, store, study\n"
                f"with patch.object({target}, side_effect=lambda *a, **k: os._exit(9)):\n"
                "    engine.operate(sys.argv[1], 'study', parent=sys.argv[2], dataset_id='panel', partition='holdout')\n")
        done = subprocess.run([sys.executable, "-B", "-c", code, str(self.desk.state), self.order], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(done.returncode, 9, done.stderr)

    def setUp(self):
        super().setUp()
        self.real("panel", known())
        self.order = self.desk.opened("panel")

    def test_a_kill_during_the_calculation_leaves_the_holdout_spent(self):
        self.killed("study, 'analyze'")
        retry = self.desk.study(self.order, "panel", "holdout")
        self.assertEqual((freshness(retry), retry["output"]["exposure"]["earlier_looks_at_this_holdout"]), ("repeated", 1))
        self.assertIn("exploratory", self.desk.validate(retry))

    def test_a_kill_between_recording_and_release_leaves_it_spent_and_unseen(self):
        # Journal.event is the first call after the register commits.
        self.killed("store.Journal, 'event'")
        runs = [row for row in dump(self.desk.state)["journal.sqlite3:runs"] if row[5] == "running"]
        self.assertEqual([rows_of(self.desk.state, row[0]) for row in runs], [None])
        # A shared register that is switched on later still learns of it from the local one.
        self.share_register()
        self.assertEqual(freshness(self.desk.study(self.order, "panel", "holdout")), "repeated")

    def test_a_failed_study_spends_the_holdout_and_a_repeat_gives_the_same_result(self):
        with patch("kit.study.analyze", side_effect=ValueError("stopped")):
            self.assertEqual(self.desk.refused("study", parent=self.order, dataset_id="panel", partition="holdout"), "stopped")
        first, second = (self.desk.study(self.order, "panel", "holdout") for _ in range(2))
        self.assertEqual([freshness(first), freshness(second)], ["repeated"] * 2)
        self.assertEqual({key: value for key, value in first["output"].items() if key != "exposure"},
                         {key: value for key, value in second["output"].items() if key != "exposure"})
        self.assertEqual(second["output"]["exposure"]["earlier_looks_at_this_holdout"], 2)
        self.assertEqual(second["output"]["exposure"]["earlier_looks_at_this_data"], 3)

    def test_the_look_is_recorded_before_any_row_is_in_the_run(self):
        seen, event = {}, Journal.event
        def recorded(db, run_id, kind, details):
            with closing(sqlite3.connect(self.desk.state / "exposure.sqlite3")) as register:
                seen.update(kind=kind, looks=register.execute("SELECT role, status FROM looks").fetchall(), rows=rows_of(self.desk.state, run_id))
            return event(db, run_id, kind, details)
        with patch.object(Journal, "event", recorded):
            self.desk.study(self.order, "panel", "holdout")
        self.assertEqual(seen, {"kind": "holdout_opened", "looks": [("training", "training"), ("holdout", "fresh")], "rows": None})


class Events(JournalCase):
    """Each case looks at one file first and at another afterwards, in a second journal with a shared register."""
    def setUp(self):
        super().setUp()
        self.shared = self.share_register()
        self.other = Desk(self.root / "other-state")

    def second(self, first, later, *, cutoff=CUTOFF, columns="date"):
        self.real("first", first)
        result = self.desk.holdout("first")
        self.first = freshness(result), self.desk.validate(result)
        self.real("later", later)
        try:
            self.result = self.other.holdout("later", "second", cutoff, columns)
        except ValueError as refused:
            # A claim to confirm keeps a holdout shut that is not shown to be new, and nothing of it is kept. An estimate opens it and says so.
            self.assertRegex(str(refused), "still sealed.*not shown to be new")
            self.assertEqual(dump(self.other.state)["journal.sqlite3:dataset_freezes"], [])
            self.result = self.other.holdout("later", "third", cutoff, columns, claim="estimate")
            self.assertNotEqual(freshness(self.result), "fresh")
        return freshness(self.result), self.other.validate(self.result) == "validated"

    def test_new_names_order_and_values_do_not_make_events_new(self):
        changed = known(event_id=lambda number, _: f"case-{9 - number}", iv_after=lambda number, _: f"21.{number}1", cohort=lambda *_: "all")
        self.assertEqual(self.second(known(), changed[::-1]), ("repeated", False))
        self.assertEqual(self.first, ("fresh", "validated"))
        text = json.dumps(self.result["output"]["exposure"])
        for hidden in ("AAA", "2025-02", "case-", "addition", '3"'):
            self.assertNotIn(hidden, text)

    def case(self, first, later, **options):
        """`second` in two new journals with a register of their own, so that one test can compare several files."""
        self.number = getattr(self, "number", 0) + 1
        os.environ["JARVIS_EXPOSURE_FILE"] = str(self.shared.with_name(f"register-{self.number}"))
        self.desk, self.other = Desk(self.root / f"a{self.number}"), Desk(self.root / f"b{self.number}")
        return self.second(first, later, **options)

    def test_another_instrument_on_the_same_dates_is_new(self):
        self.assertEqual(self.second(known(), known("BBB", iv_after=moved)), ("fresh", True))

    def test_one_instrument_on_one_day_is_never_new_whatever_its_labels_say(self):
        late = {"available_at": lambda _, day: day + "T14:30:00Z", "iv_after": moved}
        issuer = {"issuer": lambda number, _: f"Company {number}"}
        cases = {"type": (known(), known(event_type=lambda *_: "removal", **late)),
                 "source": (known(source_event_id=lambda number, _: f"other-{number}"), known(source_event_id=lambda number, _: f"wire-{number}", **late)),
                 # A training event ends on its own day. One that is open across the cutoff is left out of both sides.
                 "window": (known(entry_date=lambda _, day: day, exit_date=lambda number, day: "2025-03-01" if number > 2 else day),
                            known(event_type=lambda *_: "removal", entry_date=lambda _, day: day, exit_date=lambda number, day: "2025-03-02" if number > 2 else day, **late)),
                 "issuer": (known(**issuer), known("BBB", **issuer, **late))}
        for name, files in cases.items():
            with self.subTest(name):
                self.assertEqual(self.case(*files), ("unknown", False))
                self.assertIn("may be the same one", self.result["output"]["exposure"]["note"])

    def test_the_same_values_on_another_day_or_under_another_instrument_are_unknown(self):
        next_day = {"date": lambda _, day: str(date.fromisoformat(day) + timedelta(days=1)),
                    "available_at": lambda _, day: str(date.fromisoformat(day) + timedelta(days=1)) + "T13:30:00Z"}
        spelled = {"iv_before": lambda *_: "20.00", "control_iv_change": lambda *_: "1e-1"}
        cases = {"one day later": known(**next_day), "instrument renamed": known(instrument=lambda number, _: f"US-AAA{number}"),
                 "numbers written differently": known("BBB", **spelled)}
        for name, later in cases.items():
            with self.subTest(name):
                self.assertEqual(self.case(known(), later), ("unknown", False))
                note = self.result["output"]["exposure"]["note"]
                for hidden in ("AAA", "BBB", "2025", "21."):
                    self.assertNotIn(hidden, note)

    def test_later_events_on_the_same_instruments_are_new(self):
        june = {"training": ("2025-06-02", "2025-06-03", "2025-06-04"), "holdout": ("2025-06-05", "2025-06-06", "2025-06-09")}
        self.assertEqual(self.second(known(), known(**june, iv_after=moved), cutoff="2025-06-04"), ("fresh", True))

    def test_daily_data_on_one_instrument_reaches_fresh_after_its_own_training(self):
        days = [str(date(2025, 1, 1) + timedelta(days=number)) for number in range(40)]
        daily = known("SPX", days[:31], days[31:], instrument=lambda *_: "SPX", event_type=lambda *_: "session",
                      iv_after=lambda number, _: f"{21 + number / 100}")
        self.real("daily", daily)
        result = self.desk.holdout("daily")
        self.assertEqual((freshness(result), self.desk.validate(result)), ("fresh", "validated"))

    def test_a_file_of_rows_with_few_numbers_is_compared_as_a_whole(self):
        days = [str(date(2025, 1, 1) + timedelta(days=number)) for number in range(30)]

        def universe(seed, digits, prefix="N", names=20):
            source = random.Random(seed)
            return [{"date": day, "instrument": f"{prefix}{name}", "ret": f"{source.gauss(0, 2):.{digits}f}"} for day in days for name in range(names)]

        def agrees(new, old):
            stored = {int(key[:16], 16) for row in old for key in exposure.event_keys(row, "date")[0]}
            return exposure.few_agree(new, "date", stored)
        old = universe(1, 2)
        renamed = [{**row, "instrument": row["instrument"] + ".US"} for row in old]
        self.assertTrue(agrees(renamed, old))
        self.assertTrue(agrees(renamed[300:] + universe(2, 2, "Z", 25), old))  # Only a part of the file is the same.
        # Another universe on the same days has equal numbers by chance, the more so the coarser they are.
        for digits in (0, 1, 2):
            self.assertEqual([seed for seed in range(3, 13) if agrees(universe(seed, digits, "Z", 100), universe(99, digits, "N", 100))], [])

    def test_few_numbers_and_numbers_that_are_names_are_not_compared(self):
        def near(one, other):
            return bool(set(exposure.event_keys(one, "date")[0]) & set(exposure.event_keys(other, "date")[2]))
        one = {"date": "2025-01-02", "instrument": "A", "x": "1", "y": "2", "z": "3"}
        self.assertTrue(near(one, {**one, "instrument": "B"}))
        for changes in ({"z": ""}, {"z": "nan"}, {"z": "high"}):
            self.assertFalse(near({**one, **changes}, {**one, "instrument": "B", **changes}))
        names = {"date": "2025-01-02", "x": "1", "y": "2", "cusip": "037833100", "event_id": "7", "source_event_id": "8"}
        self.assertFalse(near({**names, "instrument": "A", "cusip": ""}, {**names, "instrument": "B", "cusip": ""}))
        # Renaming a column does not hide equal measurements. Rows with fewer numbers are compared as a file, above.
        self.assertTrue(near(one, {"date": "2025-01-02", "instrument": "B", "p": "1.0", "q": "2", "r": "3"}))

    def test_a_register_from_the_earlier_format_stops_the_holdout(self):
        self.real("first", known())
        order = self.desk.opened("first")
        old = self.desk.state / "exposure.sqlite3"
        for name, path in (("shared", self.shared), ("local", old)):
            with self.subTest(name):
                self.shared.unlink(missing_ok=True)
                with closing(sqlite3.connect(path)) as db:
                    db.execute(f"PRAGMA application_id={0x4A524558}")
                    db.execute("PRAGMA user_version=1")
                self.assertIn("another version", self.desk.refused("study", parent=order, dataset_id="first", partition="holdout"))

    def test_the_source_event_relates_a_later_correction(self):
        source = {"source_event_id": lambda number, _: f"wire-{number}"}
        corrected = known(**source, available_at=lambda _, day: day + "T19:00:00Z", iv_after=lambda *_: "22")
        self.assertEqual(self.second(known(**source), corrected), ("repeated", False))

    def test_a_possible_correction_without_a_source_event_is_unknown(self):
        self.assertEqual(self.second(known(), known(available_at=lambda _, day: day + "T19:00:00Z")), ("unknown", False))

    def test_one_moment_in_another_time_zone_and_spelling_is_one_event(self):
        moved = known(available_at=lambda _, day: day + "T08:30:00-05:00", instrument=lambda number, _: f"  aaa{number} ", event_type=lambda *_: "ADDITION")
        self.assertEqual(self.second(known(), moved), ("repeated", False))

    def test_facts_that_are_missing_or_unclear_never_count_as_new(self):
        unclear = {"instrument": {"instrument": lambda *_: None}, "type": {"event_type": lambda *_: None}, "time": {"available_at": lambda *_: None},
                   "zone": {"available_at": lambda _, day: day + "T13:30:00"}, "one blank": {"instrument": lambda number, _: "" if number == 4 else "Q"},
                   "two instruments": {"Instrument ": lambda number, _: f"C{number}"}}
        for number, (name, changes) in enumerate(unclear.items()):
            with self.subTest(name):
                self.real(f"unclear-{number}", known(f"Z{number}", **changes))
                desk, older = Desk(self.root / f"unclear-{number}"), Desk(self.root / f"older-{number}")
                with self.assertRaisesRegex(ValueError, "still sealed.*(do not identify their observation|not shown to be new)"):
                    desk.holdout(f"unclear-{number}")
                result = older.holdout(f"unclear-{number}", before_09=True)
                self.assertEqual(freshness(result), "unknown")
                self.assertIn("exploratory", older.validate(result))

    def test_the_issuer_relates_a_file_without_instruments(self):
        issuer = {"issuer": lambda number, _: f"Company {number}"}
        self.assertEqual(self.second(known(**issuer), known(**issuer, instrument=lambda *_: None)), ("repeated", False))

    def test_a_training_event_moved_into_a_later_holdout_is_not_new(self):
        rows = known("BBB")
        moved = [*known("CCC")[:3], {**known()[2], "event_id": "x", "iv_after": "23"}, *rows[3:]]
        self.assertEqual(self.second(known(), moved, cutoff="2025-01-07"), ("repeated", False))

    def test_the_register_is_append_only_and_holds_digests_only(self):
        self.second(known("QUX"), known("ZYX"))
        content = self.shared.read_bytes()
        # Digests are hexadecimal, so none of these can turn up in one by chance.
        for hidden in (b"QUX", b"qux", b"zyx", b"addition", b"2025-", b"21.", b"first", b"later", self.result["run_id"].encode()):
            self.assertNotIn(hidden, content)
        with closing(sqlite3.connect(self.shared)) as db:
            columns = {value for row in db.execute("SELECT look, data, part FROM looks UNION SELECT digest, part, part FROM seen") for value in row}
            self.assertTrue(all(len(value) == 64 and int(value, 16) for value in columns))
            for change in ("UPDATE looks SET role='x'", "DELETE FROM looks", "UPDATE seen SET part='x'", "DELETE FROM seen"):
                with self.assertRaisesRegex(sqlite3.Error, "append-only"):
                    db.execute(change)

    def test_one_of_several_simultaneous_first_looks_is_fresh(self):
        self.real("panel", known())
        desks = [Desk(self.root / f"desk-{number}") for number in range(4)]
        orders = [desk.opened("panel") for desk in desks]
        results = self.race(*(("study", order, "--dataset-id", "panel", "--partition", "holdout") for order in orders), state=[desk.state for desk in desks])
        self.assertEqual(sorted(freshness(json.loads(text)) for _, text in results), ["fresh"] + ["repeated"] * 3)


class Register(JournalCase):
    share_register_first = False

    def test_without_a_shared_register_the_result_says_so(self):
        self.real("panel", known())
        order = self.desk.order()
        self.desk.split("panel")
        training = self.desk.study(order, "panel")
        self.assertEqual(freshness(training), "unknown")
        self.desk.freeze(training)
        looked = self.desk.study(order, "panel", "holdout")["output"]["exposure"]
        self.assertEqual((looked["holdout_freshness"], looked["checked_against"]), ("fresh", "this journal only"))
        self.assertIn("this journal only", looked["note"])
        self.assertEqual(freshness(self.desk.study(order, "panel")), "repeated")

    def test_a_register_that_cannot_be_opened_stops_the_holdout_and_not_the_training(self):
        broken = self.root / "broken"
        broken.write_bytes(b"not a database" * 100)
        other = self.root / "other.sqlite3"
        with closing(sqlite3.connect(other)) as db, db:
            db.execute("CREATE TABLE notes (x)")
        self.real("panel", known())
        for number, path in enumerate(("relative/register", str(self.root / "absent/register"), str(self.data), str(broken), str(other))):
            with self.subTest(path), patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": path}):
                desk = Desk(self.root / f"desk-{number}")
                before = other.read_bytes()
                order = desk.order(typed=CUTOFF)
                desk.split("panel")
                training = desk.study(order, "panel")
                with self.assertRaisesRegex(ValueError, "still sealed.*No holdout is opened without"):
                    desk.freeze(training)
                with closing(sqlite3.connect(desk.state / "journal.sqlite3")) as db:
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM dataset_freezes").fetchone()[0], 0)
                with patch.dict(os.environ):
                    self.own_register()
                    desk.freeze(training)
                result = engine.operate(desk.state, "study", parent=order, dataset_id="panel", partition="holdout")
                self.assertEqual(result["status"], "failed")
                self.assertIn("No holdout is opened without", result["output"]["error"])
                self.assertIsNone(rows_of(desk.state, result["run_id"]))
                self.assertEqual(other.read_bytes(), before)
        self.assertFalse((ROOT / "relative").exists())
        # The training looks made meanwhile are added once the register works.
        self.share_register()
        self.assertEqual(freshness(desk.study(order, "panel", "holdout")), "fresh")
        self.real("moved", [*known("BBB")[:2], known()[2], *known("BBB")[3:]])
        self.assertEqual(freshness(Desk(self.root / "another").holdout("moved", "second", "2025-01-07", claim="estimate")), "repeated")

    def test_looks_from_an_older_version_count(self):
        self.real("first", known())
        order = self.desk.order()
        split_as_before(self.desk, "first")
        self.desk.freeze(self.desk.study(order, "first"))
        self.desk.study(order, "first", "holdout")
        # The older version kept no register.
        (self.desk.state / "exposure.sqlite3").unlink()
        self.real("later", known(event_id=lambda number, _: f"n{number}"))
        self.assertEqual(freshness(self.desk.holdout("later", "second", claim="estimate")), "repeated")

    def test_an_unreadable_earlier_study_leaves_freshness_unknown(self):
        self.real("first", known())
        run = self.desk.holdout("first")
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
            db.execute("UPDATE runs SET input='{' WHERE id=?", (run["run_id"],))
        (self.desk.state / "exposure.sqlite3").unlink()
        self.real("later", known("BBB"))
        order = self.desk.order("second", typed=CUTOFF, claim="estimate")
        self.desk.split("later")
        training = self.desk.study(order, "later")["run_id"]
        given = evidence_support.ready(self.desk.state, training)
        said = self.desk.refused("freeze-training", run=training, **given)  # Only the opening reads the earlier studies, so only it can say this.
        self.assertIn("`holdout_used`: The holdout is not shown to be new", said)
        self.desk.do("freeze-training", run=training, **{**given, "accepted_warnings": sorted([*given.get("accepted_warnings", ()), "holdout_used"])})
        self.assertEqual(freshness(self.desk.study(order, "later", "holdout")), "unknown")


class OldSplits(JournalCase):
    def test_an_old_split_goes_on_and_its_data_keeps_its_rule(self):
        rows = known()
        self.real("first", rows)
        old = split_as_before(self.desk, "first")
        self.real("copy", rows[::-1])
        self.desk.refused("split-dataset", dataset_id="copy", training_through=LATER, date_column="date")
        self.assertEqual(self.desk.split("first"), old)
        order = self.desk.opened("first")
        self.assertEqual(self.desk.validate(self.desk.study(order, "first", "holdout")), "validated")
        self.desk.split("copy")
        self.assertIn("already been frozen", self.desk.refused("study", parent=order, dataset_id="copy"))

    def test_an_old_result_is_read_as_before_and_never_newly_validated(self):
        self.real("first", known())
        run = self.desk.holdout("first")
        # What the previous version saved: the same record without the new field.
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
            for column in ("input", "output"):
                value = json.loads(db.execute(f"SELECT {column} FROM runs WHERE id=?", (run["run_id"],)).fetchone()[0])
                value.pop("exposure")
                db.execute(f"UPDATE runs SET {column}=? WHERE id=?", (encode(value), run["run_id"]))
            for table in ("outcome_index", "outcome_receipts"):
                db.execute(f"DELETE FROM {table} WHERE run_id=?", (run["run_id"],))
        outcomes.rebuild(self.desk.state)
        finding, = outcomes.findings(self.desk.state, run_id=run["run_id"])
        self.assertEqual(finding["evidence_status"], "verified")
        self.assertIn("exploratory", self.desk.validate(run))
        validation.qualify(self.desk.state, run["run_id"], finding["evidence_sha256"])  # An earlier promotion still reads.


class Intervals(JournalCase):
    def setUp(self):
        super().setUp()
        self.method = json.loads((ROOT / "recipes/held-windows.json").read_text(encoding="utf-8"))
        self.rows = list(csv.DictReader(HELD.read_text(encoding="utf-8").splitlines()))
        self.register(Panel("held", [], content=HELD.read_bytes()))

    def order(self, idea="first"):
        return self.desk.order(idea, analysis_method=self.method, metric=self.method["measure"], benchmark=self.method["benchmark"],
                               universe="The S&P 500 index", population="Sessions of the S&P 500 index", window="Five sessions",
                               unit="index points", validation_criteria=None)

    def crossing(self, cutoff):
        return [number for number, row in enumerate(self.rows, 1) if row["entry_date"] <= cutoff < row["exit_date"]]

    def test_february_leaves_out_and_lists_every_crossing_row(self):
        cutoff, order = "2031-02-03", self.order()
        record = self.desk.split("held", cutoff, "exit_date")
        self.assertEqual(len(self.crossing(cutoff)), 5)
        self.assertEqual([item["source_row"] for item in record["intervals"]["purged"]], self.crossing(cutoff))
        self.assertTrue(all("crosses" in item["reason"] for item in record["intervals"]["purged"]))
        training = self.desk.study(order, "held")
        self.assertEqual(training["output"]["input_provenance"]["observations"]["purged_rows"], 5)
        self.desk.freeze(training)
        held = engine.operate(self.desk.state, "study", parent=order, dataset_id="held", partition="holdout")
        used = rows_of(self.desk.state, training["run_id"]), rows_of(self.desk.state, held["run_id"])
        self.assertEqual(list(map(len, used)), [19, 65])
        self.assertTrue(all(row["exit_date"] <= cutoff for row in used[0]) and all(row["entry_date"] > cutoff for row in used[1]))

    def test_a_file_without_gaps_goes_through_after_crossing_rows_are_left_out(self):
        # The shipped file has a gap of its own after 2031-03-24, which the recipe refuses in one partition. The rows before it have none.
        self.register(Panel("whole", self.rows[:59]))
        order = self.order()
        self.assertEqual(len(self.desk.split("whole", "2031-02-03", "exit_date")["intervals"]["purged"]), 5)
        training = self.desk.study(order, "whole")
        self.desk.freeze(training)
        held = self.desk.study(order, "whole", "holdout")
        self.assertEqual([len(rows_of(self.desk.state, run["run_id"])) for run in (training, held)], [19, 35])

    def test_march_is_whole_and_reports_shared_exposure(self):
        order = self.order()
        self.assertEqual(self.desk.split("held", "2031-03-31", "exit_date")["intervals"]["purged"], [])
        training = self.desk.study(order, "held")
        self.desk.freeze(training)
        held = self.desk.study(order, "held", "holdout")
        self.assertEqual([len(rows_of(self.desk.state, run["run_id"])) for run in (training, held)], [59, 30])
        shared = training["output"]["shared_exposure"]
        self.assertEqual((shared["fixed_windows"], shared["triggered_trades"], shared["triggered_sharing_a_fixed_window"], shared["independent_samples_at_most"]),
                         (12, 10, 10, 12))
        self.assertIn("may not be counted as independent", shared["note"])
        self.assertIn("same close", training["output"]["timing_limitation"])
        for run in (training, held):
            self.assertEqual(outcomes.findings(self.desk.state, run_id=run["run_id"])[0]["evidence_status"], "verified")

    def test_times_out_of_order_are_refused_without_quoting_them(self):
        changes = {"exit": {"entry_date": "2031-05-30"}, "availability": {"available_at": "2031-05-29T10:00:00Z"},
                   "decision": {"available_at": "2031-01-02", "decision_at": "2031-05-28"}, "unreadable": {"entry_date": "2031-05-xx"}}
        base = {"available_at": "2030-01-01", "decision_at": "2030-01-02"}
        for name, change in changes.items():
            with self.subTest(name):
                rows = [{**base, **row} for row in self.rows]
                rows[70] = {**rows[70], **change}
                self.register(Panel(name, rows))
                message = self.desk.refused("split-dataset", dataset_id=name, training_through="2031-03-31", date_column="exit_date")
                self.assertNotIn("2031-05", message)
                self.assertRegex(message, "after its|not a valid date")
        self.assertEqual(dump(self.desk.state)["journal.sqlite3:dataset_splits"], [])

    def test_a_start_with_a_name_of_its_own_counts_when_it_is_named(self):
        rows = [{"bought" if name == "entry_date" else name: value for name, value in row.items()} for row in self.rows]
        self.register(Panel("own", rows))
        self.assertIn("Check its name", self.desk.refused("split-dataset", dataset_id="own", training_through="2031-02-03", date_column="exit_date", entry_column="nothing"))
        with self.assertRaisesRegex(ValueError, "no holding periods"):
            engine.operate(self.desk.state, "split-dataset", dataset_id="own", user_column="bought", seed="1", training_fraction="0.5", entry_column="bought")
        record = self.desk.do("split-dataset", dataset_id="own", training_through="2031-02-03", date_column="exit_date", entry_column="bought")
        self.assertEqual([item["source_row"] for item in record["intervals"]["purged"]], self.crossing("2031-02-03"))

    def test_a_file_split_by_an_earlier_day_leaves_out_what_ends_after_the_cutoff(self):
        """Split by the decision, a training row would hold an outcome from after the cutoff."""
        cutoff = "2025-01-31"
        rows = [{**row, "outcome_start": row["date"], "outcome_end": "2025-02-10" if number == 2 else row["date"]} for number, row in enumerate(known())]
        self.register(Panel("early", rows))
        record = self.desk.split("early", cutoff)
        self.assertEqual([item["source_row"] for item in record["intervals"]["purged"]], [3])
        self.assertEqual(record["partitions"]["training"]["row_count"], 2)

    def test_an_older_split_by_an_earlier_day_is_not_used(self):
        """The holding period itself does not cross the cutoff, and the time from the decision to its end does."""
        from kit import datasets
        for name, start, end, crosses in (("over", "2025-02-05", "2025-02-10", True), ("before", "2025-01-30", "2025-01-31", False)):
            with self.subTest(name):
                rows = [{**row, "available_at": "2025-01-01", "entry_date": start if number == 2 else row["date"], "exit_date": end if number == 2 else row["date"]} for number, row in enumerate(known())]
                self.register(Panel(name, rows))
                record = split_as_before(self.desk, name)
                db = Journal(self.desk.state)
                try:
                    self.assertEqual(datasets._crosses(db, datasets.registry(ROOT), record, ("entry_date", "exit_date")), crosses)
                finally:
                    db.db.close()

    def test_dates_have_one_form(self):
        """Python 3.11 and later read more forms, and one file must mean the same everywhere."""
        for number, form in enumerate(("2031-W09-1", "20310303", "2031-03-03T24:00:00", "2031-3-3", " ", "2031-062")):
            with self.subTest(form):
                self.assertIsNone(exposure._instant(form))
                self.register(Panel(f"form-{number}", [{**row, "entry_date": form} if place == 1 else row for place, row in enumerate(self.rows)]))
                self.assertIn("Write 2025-01-31", self.desk.refused("split-dataset", dataset_id=f"form-{number}", training_through="2031-02-03", date_column="exit_date"))
        self.assertEqual(exposure._instant("2031-03-03T01:00:00+02:00"), "2031-03-02T23:00:00+00:00")

    def test_an_old_crossing_split_is_replaced_under_a_new_id(self):
        order = self.order()
        split_as_before(self.desk, "held", "exit_date", "2031-02-03")
        self.assertIn("new dataset ID", self.desk.refused("study", parent=order, dataset_id="held"))
        # The older version may already have frozen it.
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
            db.execute("INSERT INTO dataset_freezes VALUES ('held', '{}')")
        self.register(Panel("held-2", [], content=HELD.read_bytes()))
        self.assertEqual(len(self.desk.split("held-2", "2031-02-03", "exit_date")["intervals"]["purged"]), 5)
        self.desk.freeze(self.desk.study(order, "held-2"))


class Named(unittest.TestCase):
    """The method says which columns hold the instrument and the holding period when the file calls them otherwise."""

    def test_an_outcome_window_or_a_declared_column_identifies_an_event(self):
        row = {"outcome_start": "2020-01-02", "outcome_end": "2020-01-31", "instrument": "AAA", "outcome": "0.1"}
        self.assertTrue(exposure.event_keys(row, "outcome_end")[3])
        order = {"analysis_method": {"instrument_column": "contract", "entry_column": "opened", "exit_column": "closed"}}
        other = {"opened": "2020-01-02", "closed": "2020-01-31", "contract": "AAA", "outcome": "0.7"}
        first, second = {"observations": ([row], "outcome_end")}, {"observations": ([other], "closed")}
        self.assertFalse(exposure._keys(second)[3])
        stored, same, maybe, identified, _ = exposure._keys(second, order)
        self.assertTrue(identified)
        self.assertTrue(exposure._keys(first)[0] & (same | maybe))  # One instrument over one time, whatever the columns are called.
        self.assertTrue(exposure._keys(second)[0] & same)  # The same row, seen by a method that names nothing.


class Chance(unittest.TestCase):
    """Equal measurements that chance explains are no look. No journal: the register is compared as a study would."""
    def panel(self, seed, *, names=10, periods=120, start=0, places=4, scores=("-2", "-1", "0", "1", "2")):
        source = random.Random(seed)
        return [{"date": day, "instrument": f"N{name}", "event_type": "rank", "available_at": day + "T10:00:00Z", "score": source.choice(scores),
                 "outcome": f"{source.gauss(0, 0.02):.{places}f}", "cost": "0.001"}
                for day in (str(date(2000, 1, 1) + timedelta(days=start + number)) for number in range(periods)) for name in range(names)]

    def said(self, earlier, rows):
        """What opening ``rows`` as a holdout says after the looks ``earlier``, each (rows, role, data)."""
        with closing(sqlite3.connect(":memory:")) as register:
            register.execute("CREATE TABLE looks (seq INTEGER PRIMARY KEY, look TEXT, role TEXT, data TEXT, part TEXT, status TEXT)")
            register.execute("CREATE TABLE seen (digest TEXT, part TEXT, PRIMARY KEY (digest, part))")
            for number, (seen, role, data) in enumerate(earlier):
                exposure._add(register, str(number), role, data, exposure._keys({"observations": (seen, "date")})[0], "x")
            return exposure._compared(register, False, "own", "holdout", exposure._keys({"observations": (rows, "date")}), False)

    def moved(self, rows, days=365):
        def on(day):
            return str(date.fromisoformat(day) + timedelta(days=days))
        return [{**row, "date": on(row["date"]), "available_at": on(row["date"]) + "T10:00:00Z"} for row in rows]

    def test_coarse_values_that_agree_by_chance_are_new(self):
        training, holdout = self.panel(1, periods=240), self.panel(2, start=240)
        later = self.panel(3, start=400)
        self.assertEqual(self.said([(training, "training", "own")], holdout)["holdout_freshness"], "fresh")
        self.assertEqual(self.said([(training, "training", "own"), (holdout, "holdout", "first")], later)["holdout_freshness"], "fresh")

    def test_a_few_controls_that_find_nothing_prove_nothing(self):
        """Values so coarse that only two others lie near them: a small file gives a hundred controls, and none of them agreed by luck."""
        self.assertGreater(exposure._at_most(0, 100, ("who", 0), False), 2)
        self.assertEqual([exposure._at_most(0, *case) for case in ((100_000, ("who", 0), False), (100, ("day", 0), False), (2, ("who", 0), True))], [0, 0, 0])
        alarms = 0
        for seed in range(60):
            earlier, later = self.panel(seed, names=5, periods=23, places=2), self.panel(seed + 500, names=5, periods=10, places=2, start=100)
            alarms += self.said([(earlier[:75], "training", "own"), (earlier[75:], "holdout", "first")], later)["holdout_freshness"] != "fresh"
        self.assertLessEqual(alarms, 1)

    def test_moved_and_renamed_rows_are_still_recognised(self):
        rows = self.panel(1)
        other = self.panel(2, start=200)
        fine = self.panel(4, places=9, names=2, periods=40)
        cases = {"another year": (rows, self.moved(rows)), "other names": (rows, [{**row, "instrument": "X" + row["instrument"]} for row in rows]),
                 "a tenth": (rows, self.moved(rows[:120]) + other[120:]), "one row of fine values": (fine, self.moved(fine[:1]) + other[:80])}
        for name, (seen, later) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.said([(seen, "holdout", "first")], later)["holdout_freshness"], "unknown")

    def test_rows_in_a_row_are_recognised_however_coarse_they_are(self):
        rows = self.panel(1, names=1, periods=200, places=2, scores=("-1", "1"))
        later = self.moved(rows)
        self.assertEqual(self.said([(rows, "holdout", "first")], later)["holdout_freshness"], "unknown")
        self.assertEqual(self.said([(rows, "holdout", "first")], self.panel(9, names=1, periods=200, places=2, scores=("-1", "1"), start=500))["holdout_freshness"], "fresh")

    def test_only_the_training_run_is_not_called_an_earlier_study(self):
        rows = self.panel(1, places=9, periods=40)
        note = self.said([(rows, "training", "own")], self.moved(rows))["note"]
        self.assertIn("training run on this same data", note)
        self.assertNotIn("earlier study", note)
        self.assertIn("earlier study", self.said([(rows, "training", "other")], self.moved(rows))["note"])

    def test_copies_are_recognised_and_other_data_is_not_over_seeded_sizes(self):
        source = random.Random(5)
        for seed in range(4):
            shape = {"names": source.randint(1, 3), "periods": source.randint(20, 30), "places": source.randint(4, 6)}
            rows = self.panel(seed, **shape)
            look = [(rows, "holdout", "first")]
            self.assertEqual(self.said(look, self.moved(rows))["holdout_freshness"], "unknown", (seed, shape))
            self.assertEqual(self.said(look, self.panel(seed + 100, start=900, **shape))["holdout_freshness"], "fresh", (seed, shape))


class Qualify(JournalCase):
    def test_the_training_evidence_is_verified_with_no_transaction_open(self):
        self.real("panel", known())
        run = self.desk.holdout("panel")
        real, journal, calls = outcomes.findings, self.desk.state / "journal.sqlite3", []

        def findings(state, **options):
            # An open read transaction would refuse this lock at once.
            with closing(sqlite3.connect(journal, timeout=0, isolation_level=None)) as db:
                db.execute("BEGIN EXCLUSIVE")
                db.execute("ROLLBACK")
            calls.append(options)
            return real(state, **options)

        with patch.object(validation.outcomes, "findings", findings):
            self.assertEqual(self.desk.validate(run), "validated")
        self.assertIn({"run_id": run["output"]["training_run_id"]}, calls)

    def test_training_evidence_changed_after_it_was_verified_is_refused(self):
        self.real("panel", known())
        run = self.desk.holdout("panel")
        finding, = outcomes.findings(self.desk.state, run_id=run["run_id"])
        training, real = run["output"]["training_run_id"], outcomes.findings

        def findings(state, **options):
            found = real(state, **options)
            with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
                db.execute("UPDATE runs SET input=json_set(input, '$.arguments.note', 'x') WHERE id=?", (training,))
            return found

        with patch.object(validation.outcomes, "findings", findings), self.assertRaisesRegex(ValueError, "Training evidence is unavailable"):
            validation.qualify(self.desk.state, run["run_id"], finding["evidence_sha256"])


if __name__ == "__main__":
    unittest.main()

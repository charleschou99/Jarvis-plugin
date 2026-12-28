"""A dataset is registered only when it passes every fixed check, and no answer shows a row.

Each fault is tested beside a file that differs only in that respect, so a check that refuses everything fails too.
"""
from contextlib import closing
import csv
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

from holdout_fixtures import CUTOFF, JournalCase, csv_bytes, known
from test_custody import directory_link, race, remove_link
import test_custody
from kit import authority, custody, datasets, exposure, gate, register
from kit.store import encode

SECRET = ("quagga", "7391", "2025-0", "AAA")


def setUpModule():
    test_custody.setUpModule()


def events(**changes):
    return known("AAA", **{"iv_after": lambda number, day: f"7391.{number}", "note": lambda *_: "quagga", **changes})


class RegisterCase(JournalCase):
    share_register_first = False

    def setUp(self):
        super().setUp()
        self.root = self.root.resolve()
        self.folder = self.root / "import"
        self.folder.mkdir()
        self.manifest = self.data.resolve() / "datasets.json"
        os.environ.update(JARVIS_IMPORT_DIR=str(self.folder), JARVIS_DATASETS_FILE=str(self.manifest))

    def meta(self, name="events-1", **changes):
        value = {"dataset_id": name, "source": "Made-up vendor", "version": "2025-03-01", "asset_class": "listed-options", "date_column": "date", "by": "Lea",
                 "request": "idea 7, first test"}
        return {key: item for key, item in {**value, **changes}.items() if item is not None}

    def put(self, content, name="events.csv"):
        path = self.folder / name
        path.write_bytes(content if isinstance(content, bytes) else csv_bytes(content))
        return path

    def add(self, content=None, name="events-1", file=None, **changes):
        return register.register(self.put(events() if content is None else content, file or f"{name}.csv"), self.meta(name, **changes), state=self.desk.state)

    def codes(self, content=None, **changes):
        """The codes of a refusal, which quotes nothing from the file and leaves the registry as it was."""
        before = self.manifest.read_bytes() if self.manifest.exists() else None
        with self.assertRaises(register.Refused) as caught:
            self.add(content, **changes)
        said = str(caught.exception) + json.dumps(caught.exception.problems)
        self.assertEqual([word for word in SECRET if word in said], [], said)
        for item in caught.exception.problems:
            self.assertEqual(set(item), {"code", "severity", "statement", "fix", "evidence"})
            self.assertEqual(item["severity"], "blocker")
            self.assertIn(item["statement"], str(caught.exception))
        self.assertEqual(self.manifest.read_bytes() if self.manifest.exists() else None, before)
        return [item["code"] for item in caught.exception.problems]

    def entries_now(self):
        return json.loads(self.manifest.read_text(encoding="utf-8"))

    def log(self):
        with closing(sqlite3.connect(register._log(self.manifest))) as log:
            return [(event, json.loads(record)) for event, record in log.execute("SELECT event, record FROM registrations ORDER BY seq")]


class Accepted(RegisterCase):
    def test_a_registered_file_can_be_split_and_studied_like_any_other(self):
        answer = self.add(evidence="synthetic")
        self.assertEqual([word for word in SECRET if word in json.dumps(answer).replace(answer["record"]["registered"], "").replace("2025-03-01", "")], [])
        self.assertEqual((answer["row_count"], answer["custody"]["enforced"]), (6, False))
        self.assertEqual(set(self.entries_now()["events-1"]), {"kind", "path", "source", "version", "sha256", "asset_class", "evidence"})
        self.assertIn("events-1", datasets.registry(datasets.ROOT))
        self.assertEqual(self.desk.holdout("events-1")["output"]["n"], 3)

    def test_the_record_says_when_by_whom_and_why_and_that_nothing_was_shown(self):
        with patch.dict(os.environ, {"JARVIS_CLIENT": "claude", "JARVIS_MODEL": "a-model"}):
            answer = self.add()
        (event, record), = self.log()
        self.assertEqual((event, record), ("registered", answer["record"]))
        self.assertEqual({name: record[name] for name in ("by", "identity", "request", "rows_shown", "replaces", "row_count", "client")},
                         {"by": "Lea", "identity": authority.LOCAL, "request": "idea 7, first test", "rows_shown": False, "replaces": None, "row_count": 6,
                          "client": {"client": "claude", "model": "a-model", "model_cutoff": None}})
        self.assertRegex(record["registered"], r"^20\d\d-\d\d-\d\dT.*\+00:00$")
        self.assertEqual(register.recorded("events-1"), record)
        self.assertIsNone(register.recorded("another"))
        with closing(sqlite3.connect(register._log(self.manifest))) as log:
            for change in ("UPDATE registrations SET at='x'", "DELETE FROM registrations"):
                self.assertRaisesRegex(sqlite3.Error, "append-only", log.execute, change)
        self.assertEqual([word for word in ("quagga", "7391") if word.encode() in register._log(self.manifest).read_bytes()], [])

    def test_an_entry_by_hand_has_no_record(self):
        self.add()
        entries = self.entries_now()
        entries["by-hand"] = {**entries["events-1"], "version": "x"}
        self.manifest.write_text(json.dumps(entries), encoding="utf-8")
        self.assertIsNone(register.recorded("by-hand"))
        entries["events-1"]["sha256"] = "0" * 64
        self.manifest.write_text(json.dumps(entries), encoding="utf-8")
        self.assertIsNone(register.recorded("events-1"))

    def test_other_entries_stay_as_they_were(self):
        old = {"old": {"kind": "observations", "path": "gone.csv", "source": "Früher", "version": "1", "sha256": "0" * 64}}
        self.manifest.write_bytes(b"\xef\xbb\xbf" + json.dumps(old).encode())  # As PowerShell writes it.
        answer = self.add()
        self.assertEqual((list(self.entries_now()), self.entries_now()["old"]), (["old", "events-1"], old["old"]))
        self.assertIn("old", answer["record"]["not_compared"])
        self.assertIn("old", " ".join(answer["notes"]))
        self.assertEqual(sorted(path.name for path in self.manifest.parent.iterdir()), ["datasets.json", "datasets.json.lock.sqlite3", "datasets.json.log.sqlite3"])

    def test_ways_to_write_the_same_good_file(self):
        rows = events()
        for number, content in enumerate((b"\xef\xbb\xbf" + csv_bytes(rows), csv_bytes(rows, "\r\n"), csv_bytes(rows, quoting=csv.QUOTE_ALL), csv_bytes(rows) + b"\n\n")):
            with self.subTest(number):
                self.manifest.unlink(missing_ok=True)
                self.assertTrue(self.add(content, f"way-{number}")["registered"])

    def test_words_and_awkward_values_are_no_false_alarm(self):
        rows = [{**row, "instrument": name, "sector": sector, "region": "NA", "comment": "none", "score": score, "group": "3a" if number else "1"} for number, (row, name, sector, score) in enumerate(zip(
            events(), ("NAN", "INF", "NA", "NULL", "-X", "+Y"), ("INF", "n/a", "tech", "none", "-", "+ and (more)"), ("-1.5", "+2", "1e-7", "0", "", " 3 ")))]
        self.assertTrue(self.add(rows)["registered"])
        self.assertTrue(self.add(events(instrument=lambda *_: "NAN", iv_before=lambda *_: "18"), "one-company")["registered"])

    def test_a_note_may_begin_with_a_sign(self):
        for number, note in enumerate(("@acme on the merger", "-5% (estimate)", "+3 (est.)", "-good news!", "- none -", "+1|-1")):
            with self.subTest(note):
                self.manifest.unlink(missing_ok=True)
                self.assertTrue(self.add(events(note=lambda *_: note), f"note-{number}")["registered"])

    def test_two_events_of_one_day_are_two_observations(self):
        rows = events()
        self.assertTrue(self.add([*rows, {**rows[0], "instrument": "ZZZ", "iv_before": "4"}, {**rows[0], "event_type": "deletion", "iv_before": "5"}])["registered"])

    def test_a_panel_with_one_row_per_instrument_and_period(self):
        self.assertTrue(self.add(test_custody.panel("2020-01-01", 8), date_column="exit_date", asset_class="commodities")["registered"])

    def test_identity_follows_the_register_of_looks(self):
        """What a used holdout is recognised by decides here as well, so the two can never disagree."""
        rows = [{{"entry_date": "outcome_start", "exit_date": "outcome_end"}.get(name, name): value for name, value in row.items()} for row in test_custody.panel("2020-01-01", 4)]
        for windows, found in ((exposure.WINDOWS[:3], ["not_identified"]), ((*exposure.WINDOWS[:3], ("outcome_start", "outcome_end")), None)):
            with patch.object(exposure, "WINDOWS", windows):
                if found:
                    self.assertEqual(self.codes(rows, date_column="outcome_end"), found)
                else:
                    self.assertTrue(self.add(rows, date_column="outcome_end")["registered"])

    def test_a_ledger_needs_no_events(self):
        rows = [{"date": day, "trade_id": f"t{day}", "net_pnl": "1"} for day in ("2025-01-01", "2025-01-02")]
        self.assertTrue(self.add(rows, kind="ledger")["registered"])
        self.assertEqual(self.codes([*rows, rows[0]], kind="ledger", name="more"), ["duplicate_observation"])


class Refusals(RegisterCase):
    def test_every_problem_is_listed_at_once(self):
        rows = events()
        rows = [*rows, {**rows[0], "iv_before": "inf"}, {**rows[1], "date": "01/07/2025", "instrument": "", "available_at": "soon"}]
        found = self.codes(rows, source=" ", asset_class="bees")
        self.assertEqual(sorted(found), ["date_invalid", "duplicate_observation", "meta_asset_class", "meta_source", "not_finite", "not_identified", "time_invalid"])

    def test_the_place_of_the_file(self):
        outside = self.root / "outside.csv"
        outside.write_bytes(csv_bytes(events()))
        link, hard = self.folder / "linked", self.folder / "hard.csv"
        directory_link(link, self.root)
        self.addCleanup(remove_link, link)
        os.link(outside, hard)
        for path, text in ((outside, "outside the import folder"), (link / "outside.csv", "link or junction"), (hard, "also linked"), (self.folder / "../outside.csv", "'..'"),
                           (self.folder, "outside the import folder"), (self.folder / "none.csv", "does not exist"), ("//server/share/a.csv", "network"), ("", "outside the import folder"), (None, "Give the path"), ("a\0b", "Give the path")):
            with self.subTest(str(path)), self.assertRaisesRegex(register.Refused, text):
                register.register(path, self.meta(), state=self.desk.state)
        hard.unlink()
        self.put(events(), "inside.csv")
        self.assertTrue(register.register("inside.csv", self.meta(), state=self.desk.state)["registered"])

    @unittest.skipIf(os.name == "nt" and not hasattr(os, "symlink"), "no symbolic links")
    def test_a_symbolic_link_to_a_file(self):
        outside, link = self.root / "outside.csv", self.folder / "link.csv"
        outside.write_bytes(csv_bytes(events()))
        try:
            link.symlink_to(outside)
        except OSError:
            # Windows asks for a special right. The same check is reached by what the system would say about the link.
            link.write_bytes(outside.read_bytes())
            real = os.lstat
            with patch.object(custody.os, "lstat", lambda path: os.stat_result([0o120777, *real(path)[1:10]]) if Path(path) == link else real(path)):
                self.assertRaisesRegex(register.Refused, "link or junction", register.register, link, self.meta(), state=self.desk.state)
            return
        self.assertRaisesRegex(register.Refused, "link or junction", register.register, link, self.meta(), state=self.desk.state)

    def test_the_settings(self):
        path = self.put(events())
        for name in ("JARVIS_IMPORT_DIR", "JARVIS_DATASETS_FILE"):
            for value in (None, "", "relative/place", str(self.root / "missing" / "deeper.json")):
                with self.subTest(name, value=value), patch.dict(os.environ):
                    os.environ.pop(name)
                    if value is not None:
                        os.environ[name] = value
                    self.assertRaises(register.Refused, register.register, path, self.meta(), state=self.desk.state)
        self.assertFalse(self.manifest.exists() or register._log(self.manifest).exists())

    def test_an_access_policy_is_asked_first(self):
        path = self.put(events())
        with patch.dict(os.environ, {authority.POLICY_ENV: "", authority.SIGNERS_ENV: ""}):
            self.assertRaises(authority.Denied, register.register, path, self.meta(), state=self.desk.state)
            self.assertEqual({"meta_collection", "meta_data_class"}, {item["code"] for item in register._stated(self.meta())})
        self.desk.state.mkdir()
        (self.desk.state / gate.MARK).write_text("{}", encoding="utf-8")
        self.assertRaises(authority.Denied, register.register, path, self.meta(), state=self.desk.state)
        self.assertFalse(self.manifest.exists())

    @unittest.skipIf(os.name == "nt", "on Windows the folder decides who may read a new file")
    def test_the_permissions_of_the_registry_stay(self):
        self.manifest.write_text("{}", encoding="utf-8")
        self.manifest.chmod(0o600)
        self.add()
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o600)

    def test_what_is_no_table(self):
        good = csv_bytes(events())
        head = good.split(b"\n")[0]
        for code, content in {"file_empty": b"  \n", "encoding": good.decode().encode("utf-16"), "encoding ": good.replace(b"quagga", b"qu\xe4gga"), "encoding  ": good + b"\0",
                              "csv": good + b'2025-02-06,"open', "csv ": good.replace(b"quagga", b'"' + b"x" * 200000 + b'"', 1), "columns": good + b"2025-02-06,quagga\n", "columns ": good.replace(b"quagga", b"quagga,7391", 1),
                              "header": good.replace(b",", b";"), "header ": good.replace(head, head.replace(b"note", b"")), "header  ": good.replace(head, "\ufeff\ufeff".encode() + head),
                              "header_duplicate": good.replace(head, head.replace(b"note", b"Date ")), "header_missing": good.split(b"\n", 1)[1], "file_empty ": head + b"\n",
                              "formula": good.replace(head, head.replace(b"note", b"=A1"))}.items():
            with self.subTest(code):
                self.assertEqual(self.codes(content)[0], code.strip())

    def test_a_file_without_a_header_shows_none_of_its_first_row(self):
        self.assertIn("header_missing", self.codes(csv_bytes(events()).split(b"\n", 1)[1]))

    def test_dates(self):
        for value in ("", "2025-2-3", "20250203", "2025-02-30", "03.02.2025", "2025-02-03T00:00:00", " 2025-02-03"):
            with self.subTest(value):
                self.assertIn("date_invalid", self.codes(events(date=lambda number, day: value if number == 3 else day)))
        with self.assertRaises(register.Refused) as caught:
            self.add(events(date=lambda number, day: "soon" if number in (1, 3) else day))
        self.assertIn("2 rows without a valid date in the date column. Rows 2, 4, column date. Row 1 is the first one below the column names.", str(caught.exception))
        self.assertEqual(self.codes(events(), date_column="day"), ["date_column"])
        self.assertEqual(self.codes(events(entry_date=lambda number, day: "" if number else day)), ["time_invalid"])

    def test_numbers(self):
        for value in ("nan", "NaN", "-inf", "Infinity", "1e999", "#N/A", "#DIV/0!", "N/A", "null"):
            with self.subTest(value):
                self.assertEqual(self.codes(events(iv_before=lambda number, day: value if number == 3 else "20")), ["not_finite"])
        self.assertEqual(self.codes(events(score=lambda *_: "nan")), ["not_finite"])
        with self.assertRaises(register.Refused) as caught:
            self.add(events(iv_before=lambda number, day: "nan" if number == 3 else "20", score=lambda *_: "nan"))
        self.assertRegex(str(caught.exception), r"cells are infinite.* Row 4, column iv_before\. .*The same holds in column score\.")
        for value in ("=1+1", "= A1", "@SUM(A1)", "+A1+cmd|'/c calc'!A0", "-2+3+SUM(A1:A3)", "-A1+Sheet2!B2", "+Sheet2!$B$2"):
            with self.subTest(value):
                self.assertEqual(self.codes(events(note=lambda number, day: value if number == 3 else "x")), ["formula"])

    def test_duplicates_and_identity(self):
        rows = events()
        self.assertEqual(self.codes([*rows, rows[0]]), ["duplicate_observation"])
        self.assertEqual(self.codes([*rows, {**rows[0], "iv_after": "9", "event_id": "new"}]), ["duplicate_observation"])  # Renumbered and revised.
        self.assertEqual(self.codes(events(instrument=lambda *_: None)), ["not_identified"])
        self.assertEqual(self.codes(events(event_type=lambda *_: None)), ["not_identified"])

    def test_the_description(self):
        for name in register.REQUIRED:
            for value in (None, "", "  ", 7, "x" * 501):
                with self.subTest(name, value=value):
                    self.assertIn(f"meta_{name}", self.bad_id(value) if name == "dataset_id" else self.codes(**{name: value}))
        for name, value in (("asset_class", "bees"), ("kind", "table"), ("kind", []), ("evidence", "proven"), ("collection", "a/b"), ("data_class", "Two Words"), ("replaces", 3), ("custody", "yes"),
                            ("source", "two\nlines")):
            with self.subTest(name, value=value):
                self.assertIn(f"meta_{name}", self.codes(**{name: value}))
        self.assertEqual(self.codes(colour="blue"), ["meta"])
        self.assertRaises(register.Refused, register.register, self.put(events()), None, state=self.desk.state)
        for name in ("synthetic-mine", "../up", "with space", "-first", "a" * 129):
            with self.subTest(name):
                self.assertIn("meta_dataset_id", self.bad_id(name))

    def bad_id(self, value):
        with self.assertRaises(register.Refused) as caught:
            register.register(self.put(events()), {**self.meta(), "dataset_id": value}, state=self.desk.state)
        return [item["code"] for item in caught.exception.problems]

    def test_a_registry_that_is_unclear_is_left_alone(self):
        for content in (b"", b"[]", b"{", b'{"a": 1, "a": 2}', b'{"a": NaN}', json.dumps({}).encode("utf-16"), b'{"a": {"kind": "observations"}}'):
            with self.subTest(content):
                self.manifest.write_bytes(content)
                self.assertEqual(self.codes(), ["registry"])
        # Two good entries under one name: reading keeps one of them, and writing would lose the other for good.
        self.manifest.unlink()
        self.add()
        entry = encode(self.entries_now()["events-1"])
        self.manifest.write_text(f'{{"events-1": {entry}, "events-1": {entry}}}', encoding="utf-8")
        self.assertEqual(self.codes(known("BBB"), name="events-2"), ["registry"])

    def test_the_registry_is_replaced_whole_or_not_at_all(self):
        self.add()
        before = self.manifest.read_bytes()
        with patch.object(custody.os, "replace", side_effect=OSError(28, "full")):
            self.assertEqual(self.codes(known("BBB"), name="events-2"), ["registry"])
        self.assertEqual([(event, record["dataset_id"]) for event, record in self.log()], [("registered", "events-1"), ("registered", "events-2"), ("not_added", "events-2")])
        self.assertEqual([path.name for path in self.manifest.parent.glob("*.new")], [])
        self.assertIsNone(register.recorded("events-2"))
        self.assertEqual(self.manifest.read_bytes(), before)
        self.add(known("BBB"), name="events-2")

    def test_a_hand_edit_at_the_same_moment_is_not_lost(self):
        self.add()
        real = register._note

        def edited(*args):
            real(*args)
            if args[1] == "registered":
                self.manifest.write_text(json.dumps({**self.entries_now(), "mine": self.entries_now()["events-1"]}), encoding="utf-8")
        with patch.object(register, "_note", edited), self.assertRaisesRegex(register.Refused, "same moment"):
            self.add(known("BBB"), name="events-2")
        self.assertEqual(list(self.entries_now()), ["events-1", "mine"])

    def test_two_processes(self):
        """Neither entry is lost, and one file gets one name."""
        for name, word in (("a", "AAA"), ("b", "BBB"), ("c", "CCC")):
            self.put(known(word), f"{name}.csv")
        jobs = [("a.csv", "first"), ("b.csv", "second"), ("a.csv", "again"), ("c.csv", "third")]
        results = race(self, [[file, encode(self.meta(name)), self.desk.state] for file, name in jobs],
                       "not register.register(sys.argv[3], json.loads(sys.argv[4]), state=sys.argv[5])")
        self.assertEqual(sorted(code for code, _ in results), [0, 0, 0, 1], results)
        self.assertEqual(len(self.entries_now()), 3)
        self.assertTrue({"second", "third"} < set(self.entries_now()))


class SameData(RegisterCase):
    def test_the_same_data_is_refused_with_the_earlier_name(self):
        rows = events()
        self.add(rows)
        for name, content in (("bytes", csv_bytes(rows)), ("rows", csv_bytes(rows[::-1])), ("columns", csv_bytes([dict(reversed(row.items())) for row in rows])), ("line ends", csv_bytes(rows, "\r\n")),
                              ("renamed", csv_bytes([{("remark" if key == "note" else key): value for key, value in row.items()} for row in rows])),
                              ("one more column", csv_bytes([{**row, "extra": "1"} for row in rows]))):
            with self.subTest(name), self.assertRaises(register.Refused) as caught:
                self.add(content, "other")
            self.assertEqual([item["code"] for item in caught.exception.problems], ["same_data"])
            self.assertIn("events-1", str(caught.exception))

    def test_a_copy_of_an_example_is_that_example(self):
        content = (datasets.ROOT / "examples/ledger-split.csv").read_bytes().replace(b"\r\n", b"\n")
        with self.assertRaisesRegex(register.Refused, "synthetic-ledger"):
            self.add(content, kind="ledger")

    def test_data_that_left_the_registry_is_still_known(self):
        self.add(evidence="synthetic")
        self.desk.split("events-1")
        self.manifest.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(register.Refused, "events-1"):
            self.add(csv_bytes(events()[::-1]), "other")

    def test_an_id_is_never_used_twice(self):
        self.add()
        self.assertEqual(self.codes(known("BBB"), name="events-1", file="b.csv"), ["dataset_id_taken"])
        self.assertEqual(self.codes(known("BBB"), name="EVENTS-1", file="b.csv"), ["dataset_id_taken"])

    def test_data_that_shares_observations_is_registered_and_says_so(self):
        """Another signal for the same months is another study. The register of looks decides later whether its holdout is new."""
        self.add()
        answer = self.add(events(iv_after=lambda number, day: f"22.{number}"), "events-2")
        self.assertEqual(answer["record"]["shares_observations_with"], ["events-1"])
        self.assertIn("events-1", " ".join(answer["notes"]))
        self.assertEqual(self.add(known("BBB"), "events-3")["record"]["shares_observations_with"], [])

    def test_a_revised_file_is_a_new_version_with_a_link(self):
        self.add()
        revised = events(iv_after=lambda number, day: f"22.{number}")
        self.assertEqual(self.codes(revised, name="events-2", replaces="none", version="2"), ["replaces"])
        self.assertEqual(self.codes(revised, name="events-2", replaces="events-1"), ["replaces"])  # The same version.
        self.assertEqual(self.codes(known("BBB"), name="events-2", replaces="events-1", version="2"), ["replaces"])
        # The same file again, to give it a later cutoff or to leave it whole. kit/datasets.py decides whether its holdout is still closed.
        with self.assertRaisesRegex(register.Refused, "already registered as events-1"):
            self.add(events(), "events-1b", version="2")
        self.assertEqual(self.add(events(), "events-1b", replaces="events-1", version="1b")["record"]["replaces"], "events-1")
        self.assertEqual(self.add(revised, "events-2", replaces="events-1", version="2")["record"]["replaces"], "events-1")
        self.assertIn("events-1", self.entries_now())
        # A file with one more column than the version before is a revision as well, also when the first version is the same table.
        self.assertTrue(self.add([{**row, "extra": "1"} for row in revised], "events-3", replaces="events-2", version="3")["registered"])

    def test_a_revision_of_a_file_that_was_overwritten_cannot_be_shown(self):
        self.add(file="events.csv")
        with self.assertRaisesRegex(register.Refused, "Put the earlier file back"):
            self.add(events(iv_after=lambda number, day: f"22.{number}"), "events-2", file="events.csv", replaces="events-1", version="2")


class WithCustody(RegisterCase):
    """The inbox of the custodian is the import folder."""

    def setUp(self):
        super().setUp()
        for name in ("vault", "incoming"):
            (self.root / name).mkdir()
        self.enterContext(patch.object(datasets, "OPTIONAL", ("evidence", "custody", *datasets.LABELS), create=True))

    def divide(self, rows, **options):
        source = self.root / "incoming" / "all.csv"
        source.write_bytes(csv_bytes(rows))
        return custody.split_file(source, "date", CUTOFF, self.root / "vault", inbox=self.folder, **options)

    def enter(self, made, name="held-1", **changes):
        """Register through the real loader, as it will be once it knows the field."""
        with patch.object(datasets, "registry", _registry_with_custody):
            return register.register(made["training_path"], self.meta(name, custody=True, **changes), state=self.desk.state)

    def test_the_entry_pins_the_receipt(self):
        made = self.divide(events())
        answer = self.enter(made)
        entry = self.entries_now()["held-1"]
        self.assertEqual((entry["custody"], entry["sha256"], answer["row_count"]), (made["receipt_sha256"], made["receipt"]["training"]["file_sha256"], 3))
        self.assertEqual((answer["custody"]["enforced"], answer["custody"]["stage"]), (False, "sealed"))
        self.assertIn(CUTOFF, answer["next_action"])
        self.assertIsNotNone(custody.of({**entry, "path": Path(entry["path"])}))

    def test_custody_is_neither_forgotten_nor_invented(self):
        made = self.divide(events())
        with self.assertRaisesRegex(register.Refused, "does not say so"):
            register.register(made["training_path"], self.meta(), state=self.desk.state)
        self.assertEqual(self.codes(custody=True), ["custody"])
        receipt = Path(f"{made['training_path']}.custody.json")
        receipt.write_bytes(receipt.read_bytes().replace(made["receipt"]["training"]["file_sha256"].encode(), b"0" * 64))
        with self.assertRaisesRegex(register.Refused, "another training file"):
            self.enter(made)

    def test_a_version_that_cannot_read_the_field_writes_none(self):
        """One entry that the registry does not understand would close every dataset."""
        made = self.divide(events())
        with patch.object(datasets, "OPTIONAL", ("evidence",)), self.assertRaisesRegex(register.Refused, "cannot read"):
            register.register(made["training_path"], self.meta(custody=True), state=self.desk.state)
        self.assertFalse(self.manifest.exists())

    def test_rows_that_jarvis_already_has_are_no_secret(self):
        self.add()
        with self.assertRaisesRegex(register.Refused, "events-1"):
            self.enter(self.divide(events()))

    def test_released_or_whole_data_gets_no_second_name(self):
        made = self.divide(events())
        self.enter(made)
        with patch.object(datasets, "registry", _registry_with_custody):
            self.assertEqual(self.codes(Path(made["receipt"]["vault"]).read_bytes(), name="later"), ["same_data"])
            self.assertEqual(self.codes(csv_bytes(events()), name="whole"), ["same_data"])

    def test_no_file_beside_the_vault_shows_the_held_rows(self):
        """The whole file in another order or with another column has another hash, and its later rows are the same."""
        made = self.divide(events())
        self.enter(made)
        with patch.object(datasets, "registry", _registry_with_custody):
            for name, rows in (("order", events()[::-1]), ("column", [{**row, "extra": "1"} for row in events()]), ("revised", events(iv_before=lambda *_: "19")), ("part", events()[1:5])):
                with self.subTest(name):
                    self.assertEqual(self.codes(rows, name=name), ["held_back"])
            # Another signal for the training rows shows nothing, and other companies may have any date.
            self.assertTrue(self.add(events(iv_before=lambda *_: "19")[:3], "signal")["registered"])
            self.assertTrue(self.add(known("BBB"), "others")["registered"])

    def test_custody_of_what_jarvis_has_already_means_nothing(self):
        self.add(events()[::-1], "open-1")
        with self.assertRaisesRegex(register.Refused, "already registered as open-1"):
            self.enter(self.divide(events()))

    def test_open_data_that_only_shares_some_rows_is_no_copy_of_the_whole(self):
        rows = events()
        for name, other in (("fewer", rows[:4]), ("others", [rows[0], *known("BBB")[1:]])):
            with self.subTest(name):
                self.manifest.unlink(missing_ok=True)
                self.add([{**row, "note": "x"} for row in other], name)
                self.assertEqual(self.enter(self.divide(rows), f"held-{name}")["record"]["shares_observations_with"], [name])

    def test_a_link_to_an_earlier_version_needs_the_custodian(self):
        self.enter(self.divide(events()))
        made = self.divide(events(iv_before=lambda *_: "19")[:3] + known("BBB")[3:])
        with self.assertRaisesRegex(register.Refused, "did not divide this file as a revision"):
            self.enter(made, "held-2", replaces="held-1", version="2")

    def test_a_revision_of_later_rows_only_keeps_the_training_rows(self):
        """The vault gives nothing more out for the replaced version, so refusing the new one as the same data would end the study."""
        name = None
        for number in range(1, 4):
            made = self.divide(events(iv_after=lambda row, day: f"7391.{row}" if row < 3 else f"{number}.{row}"), replaces=name)
            if number > 1:
                with self.assertRaisesRegex(register.Refused, f"revision of held-{number - 1}. Name held-{number - 1} as replaces"):
                    self.enter(made, f"held-{number}", version=str(number))
            answer = self.enter(made, f"held-{number}", version=str(number), replaces=name and f"held-{number - 1}")
            name = made["receipt"]["custody_id"]
        self.assertEqual({entry["sha256"] for entry in self.entries_now().values()}, {made["receipt"]["training"]["file_sha256"]})
        self.assertEqual(answer["record"]["replaces"], "held-2")
        # Without the custodian's link the same training rows are the same data.
        with self.assertRaisesRegex(register.Refused, "already registered"):
            self.enter(self.divide(events()[:3] + known("BBB")[3:]), "held-4", version="4", replaces="held-3")

    def test_after_the_release_a_revised_file_needs_no_custodian(self):
        """The custodian says so when it refuses the revision."""
        made = self.divide(events())
        self.enter(made)
        with patch.object(custody, "_released", return_value={"released": "x"}), patch.object(datasets, "registry", _registry_with_custody):
            revised = events(iv_before=lambda *_: "19")
            self.assertTrue(self.add(revised, "open-2", replaces="held-1", version="2")["registered"])

    def test_a_replaced_division_is_left_to_its_replacement(self):
        made = self.divide(events())
        self.enter(made)
        revised = events(iv_before=lambda *_: "19")
        again = self.divide(revised, replaces=made["receipt"]["custody_id"])
        self.enter(again, "held-2", replaces="held-1", version="2")
        later = {"released": "x"}
        with patch.object(datasets, "registry", _registry_with_custody):
            self.assertEqual(self.codes(events(iv_before=lambda *_: "18"), name="open-2"), ["held_back"])
            with patch.object(custody, "_released", lambda entry, receipt: later if receipt["replaces"] else None):
                self.assertTrue(self.add(events(iv_before=lambda *_: "18"), "open-2")["registered"])

    def test_a_revised_file_stays_with_the_custodian(self):
        made = self.divide(events())
        self.enter(made)
        revised = events(iv_before=lambda *_: "19")
        with patch.object(datasets, "registry", _registry_with_custody):
            self.assertEqual(self.codes(revised, name="held-2", replaces="held-1", version="2"), ["replaces"])
        again = self.divide(revised, replaces=made["receipt"]["custody_id"])
        self.assertEqual(self.enter(again, "held-2", replaces="held-1", version="2")["record"]["replaces"], "held-1")


_registry = datasets.registry


def _registry_with_custody(root, *, bundled_only=False):
    """Today's loader refuses the field that it does not know, so it reads the list without it."""
    if bundled_only:
        return _registry(root, bundled_only=True)
    path = Path(os.environ["JARVIS_DATASETS_FILE"])
    entries = json.loads(path.read_text(encoding="utf-8"))
    plain = path.with_name("plain.json")
    plain.write_text(json.dumps({name: {key: value for key, value in entry.items() if key != "custody"} for name, entry in entries.items()}), encoding="utf-8")
    try:
        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(plain)}):
            found = _registry(root)
    finally:
        plain.unlink()
    return {name: {**entry, **({"custody": entries[name]["custody"]} if "custody" in entries.get(name, {}) else {})} for name, entry in found.items()}


if __name__ == "__main__":
    unittest.main()

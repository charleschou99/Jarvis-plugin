"""The held-out rows stay with the custodian until a person signs for one frozen design, and "enforced" is said only when it was tried.

Real ssh-keygen signs the requests. Without it these tests error. They are never skipped. No second account is made: the tests take
the permission of a temporary file away and put it back, and say who owns it only where a second account would.
"""
from contextlib import ExitStack, contextmanager
import ctypes
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, Path(__file__).resolve().parent):
    if str(folder) not in sys.path:
        sys.path.append(str(folder))
from holdout_fixtures import CUTOFF, csv_bytes, known  # noqa: E402
from kit import authority, custody, datasets, register  # noqa: E402
from kit.store import digest, encode  # noqa: E402

FROZEN = {"training_run_id": "a" * 32, "order_id": "b" * 32, "training_partitions": {"observations": "c" * 64}, "training_output_sha256": "d" * 64,
          "design_sha256": "e" * 64}
OTHER = {**FROZEN, "design_sha256": "f" * 64}
# Match the planted decimal even in prose, or a bare amount. A digest or timestamp can also contain the digits 7391.
SECRET = r"quagga|7391\.\d|\b7391\b|2025-02-0"
KEYS = None


def setUpModule():
    global KEYS
    holder = TemporaryDirectory(prefix="jarvis-custody-keys-")
    unittest.addModuleCleanup(holder.cleanup)
    KEYS = Path(holder.name).resolve()
    for name in ("person", "stranger"):
        subprocess.run([authority._ssh_keygen(), "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", str(KEYS / name)], check=True, capture_output=True)


def events(**changes):
    """Three training events and three held-out ones with words and amounts that occur nowhere else."""
    late = {"instrument": lambda number, day: "quagga" * (number > 2) + f"AAA{number}", "iv_after": lambda number, day: f"7391.{number}" if number > 2 else f"21.{number}"}
    return known("AAA", **{**late, **changes})


def panel(start, count, *, ahead=31):
    """One row per instrument and period with a holding period, as in a portfolio study."""
    first, rows = datetime.fromisoformat(start), []
    for number in range(count):
        entry = first + timedelta(days=ahead * number)
        for name in ("AAA", "BBB"):
            rows.append({"ticker": name, "decision_date": str(entry.date()), "entry_date": str(entry.date()), "exit_date": str((entry + timedelta(days=ahead)).date()),
                         "score": f"0.{number}{len(name)}", "period_return": f"0.0{number + 1}"})
    return rows


class CustodyCase(unittest.TestCase):
    def setUp(self):
        holder = TemporaryDirectory(prefix="jarvis-custody-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        for name in ("vault", "inbox", "incoming"):
            (self.root / name).mkdir()
        self.vault, self.inbox = self.root / "vault", self.root / "inbox"
        self.source = self.root / "incoming" / "events.csv"
        self.source.write_bytes(csv_bytes(events()))
        self.trust("person")

    def trust(self, name):
        (self.vault / "signers").write_text("holdout " + (KEYS / f"{name}.pub").read_text(encoding="ascii"), encoding="ascii")

    def split(self, source=None, through=CUTOFF, column="date", **options):
        return custody.split_file(source or self.source, column, through, self.vault, **options)

    def entry(self, made=None):
        made = made or self.split()
        return {"kind": "observations", "path": Path(made["training_path"]), "source": "Made up", "version": "1", "sha256": made["receipt"]["training"]["file_sha256"],
                "evidence": "synthetic", "custody": made["receipt_sha256"]}

    def ask(self, entry, frozen=FROZEN, *, key="person", namespace=custody.NAMESPACE):
        """The request as Jarvis writes it, signed by a person."""
        path = Path(custody.request(entry, frozen, by="Lea")["path"])
        self.sign(path, key, namespace)
        return path

    def sign(self, path, key="person", namespace=custody.NAMESPACE):
        Path(f"{path}.sig").write_bytes(subprocess.run([authority._ssh_keygen(), "-Y", "sign", "-f", str(KEYS / key), "-n", namespace], input=path.read_bytes(),
                                                       capture_output=True, check=True).stdout)

    def release(self, made, request):
        return custody.release(made["receipt_path"], request, self.inbox)

    def refused(self, text, call, *args, **options):
        with self.assertRaises(ValueError) as caught:
            call(*args, **options)
        message = str(caught.exception)
        self.assertIn(text, message)
        self.assertNotRegex(message, SECRET)
        return message

    def handed_out(self):
        """What lies in the inbox besides the training rows, the receipt and the request."""
        return sorted(path.name[33:] for path in self.inbox.iterdir() if path.name[33:] in ("holdout.csv", "release.json"))


class Division(CustodyCase):
    def test_the_later_rows_go_to_the_vault_and_the_receipt_quotes_none(self):
        made = self.split()
        receipt, rows = made["receipt"], events()
        self.assertEqual(datasets.read_csv(Path(made["training_path"]).read_bytes(), "x")[1], rows[:3])
        self.assertEqual(datasets.read_csv(Path(receipt["vault"]).read_bytes(), "x")[1], rows[3:])
        self.assertEqual((receipt["training"]["row_count"], receipt["holdout"]["row_count"], receipt["holdout"]["session_count"]), (3, 3, 3))
        self.assertEqual(receipt["holdout"]["rows_sha256"], digest(rows[3:]))
        for path in self.inbox.iterdir():
            self.assertNotRegex(path.read_text(encoding="utf-8"), SECRET, path.name)
        self.assertNotRegex(json.dumps(made), SECRET)

    def test_the_partition_is_the_one_that_jarvis_would_record(self):
        """The same hash as without custody, so every later check works on the same rows."""
        rows = panel("2020-01-01", 8)
        self.source.write_bytes(csv_bytes(rows))
        made = self.split(column="exit_date", through="2020-05-10")
        entry, receipt = self.entry(made), made["receipt"]
        columns, training = datasets.read_csv(entry["path"].read_bytes(), "x")
        intervals, holdout = custody.division(custody.of(entry), training, receipt["rule"])
        crossing = datasets._crossing(list(rows[0]), rows, [("entry_date", "exit_date")], "2020-05-10")
        self.assertEqual([item["source_row"] for item in intervals["purged"]], crossing)
        self.assertEqual(len(crossing), 2)
        own = datasets._divide(columns, datasets._keep(rows, intervals), receipt["rule"])
        self.assertEqual((own["training"], digest(own["holdout"]), len(own["holdout"])), (training, holdout["sha256"], holdout["row_count"]))
        self.refused("already divided", custody.division, receipt, training, {**receipt["rule"], "training_through": "2020-06-30"})
        self.refused("not the ones", custody.division, receipt, training[1:], receipt["rule"])

    def test_a_row_open_across_the_cutoff_is_on_neither_side(self):
        """When the split column is the entry, such a row would hand out an outcome from after the cutoff."""
        self.source.write_bytes(csv_bytes(panel("2020-01-01", 8)))
        made = self.split(column="entry_date", through="2020-05-10")
        exits = [row["exit_date"] for row in datasets.read_csv(Path(made["training_path"]).read_bytes(), "x")[1]]
        self.assertTrue(exits and max(exits) <= "2020-05-10", exits)

    def test_no_training_row_holds_an_outcome_from_after_the_cutoff(self):
        """The file may be divided by the decision. The holding period then begins later, sometimes only after the cutoff."""
        for names in (("entry_date", "exit_date"), ("entry_at", "exit_at"), ("window_start", "window_end"), ("outcome_start", "outcome_end"), ("another_start", "exit_date")):
            with self.subTest(names[0]):
                rows = [{"ticker": f"T{number}", "source_event_id": f"{names[0]}{number}", "decision_date": decided, names[0]: start, names[1]: end} for number, (decided, start, end) in enumerate((
                    ("2020-01-01", "2020-01-02", "2020-01-31"), ("2020-01-25", "2020-01-27", "2020-02-20"), ("2020-01-30", "2020-02-02", "2020-02-25"), ("2020-02-10", "2020-02-11", "2020-03-01")))]
                self.source.write_bytes(csv_bytes(rows))
                made = self.split(column="decision_date", through="2020-01-31")
                self.assertEqual(datasets.read_csv(Path(made["training_path"]).read_bytes(), "x")[1], rows[:1])
                self.assertEqual(([item["source_row"] for item in made["receipt"]["intervals"]["purged"]], made["receipt"]["holdout"]["row_count"]), ([2, 3], 1))

    def test_a_price_window_may_open_before_the_news(self):
        rows = [{"ticker": f"T{number}", "event_type": "news", "available_at": f"{day}T13:00:00Z", "window_start": start, "window_end": end} for number, (start, day, end) in enumerate((
            ("2020-01-05", "2020-01-06", "2020-01-07"), ("2020-01-30", "2020-01-31", "2020-02-03"), ("2020-02-10", "2020-02-11", "2020-02-12")))]
        self.source.write_bytes(csv_bytes(rows))
        receipt = self.split(column="window_end", through="2020-01-31")["receipt"]
        self.assertEqual([item["source_row"] for item in receipt["intervals"]["purged"]], [2])

    def test_an_entry_column_with_another_name_counts_when_it_is_named(self):
        rows = [{("bought" if name == "entry_date" else name): value for name, value in row.items()} | {"source_event_id": f"s{number}"}
                for number, row in enumerate(panel("2020-01-01", 8))]
        self.source.write_bytes(csv_bytes(rows))
        self.refused("Check its name", self.split, column="exit_date", through="2020-05-10", entry_column="nothing")
        made = self.split(column="exit_date", through="2020-05-10", entry_column="bought")
        self.assertEqual((made["receipt"]["intervals"]["columns"], len(made["receipt"]["intervals"]["purged"])), ([["bought", "exit_date"]], 2))

    def test_repeating_the_command_changes_nothing_and_restores_the_inbox(self):
        made = self.split()
        Path(made["training_path"]).unlink()
        again = self.split()
        self.assertEqual(again, made)
        self.assertTrue(Path(made["training_path"]).is_file())
        Path(made["training_path"]).write_bytes(b"planted")
        self.refused("Another file lies in the inbox", self.split)
        self.assertEqual(Path(made["training_path"]).read_bytes(), b"planted")

    def test_the_same_rows_are_kept_once(self):
        made = self.split()
        rows = events()
        for name, content in (("order", csv_bytes(rows[::-1])), ("columns", csv_bytes([dict(reversed(row.items())) for row in rows])),
                              ("one more column", csv_bytes([{**row, "new": "1"} for row in rows])), ("revised", csv_bytes(events(iv_before=lambda *_: "19")))):
            with self.subTest(name):
                self.source.write_bytes(content)
                self.refused(made["receipt"]["custody_id"], self.split)
        self.assertEqual(len([path for path in self.vault.iterdir() if path.is_dir()]), 1)

    def test_another_cutoff_never_moves_a_row_to_the_other_side(self):
        self.split()
        with self.assertRaisesRegex(custody.CustodyError, "still held back"):  # It repeats the cutoff that the custodian typed.
            self.split(through="2025-02-03")
        self.refused("already handed out", self.split, through="2025-01-07")

    def test_other_events_are_no_repeat(self):
        self.split()
        self.source.write_bytes(csv_bytes(known("BBB")))
        self.assertEqual(self.split()["receipt"]["holdout"]["row_count"], 3)

    def test_a_revised_file_replaces_a_sealed_one(self):
        first = self.split()
        name = first["receipt"]["custody_id"]
        self.source.write_bytes(csv_bytes(events(iv_before=lambda *_: "19")))
        self.refused("no division with the ID", self.split, replaces="0" * 32)
        self.refused("ID of 32", self.split, replaces="../" + name)
        self.refused("keeps the division", self.split, through="2025-01-07", replaces=name)
        second = self.split(replaces=name)
        self.assertEqual(second["receipt"]["replaces"], name)
        request = self.ask(self.entry(first))
        self.refused("was replaced by", self.release, first, request)
        self.assertEqual(self.handed_out(), [])
        self.source.write_bytes(csv_bytes(events(iv_before=lambda *_: "18")))
        self.refused("already replaced by", self.split, replaces=name)
        self.split(replaces=second["receipt"]["custody_id"])

    def test_a_replacement_must_be_one(self):
        name = self.split()["receipt"]["custody_id"]
        self.source.write_bytes(csv_bytes(known("BBB")))
        self.refused("no revision", self.split, replaces=name)

    def test_a_released_holdout_is_never_a_holdout_again(self):
        made = self.split()
        self.release(made, self.ask(self.entry(made)))
        self.source.write_bytes(csv_bytes(events(iv_before=lambda *_: "19")))
        self.refused("already given out", self.split, replaces=made["receipt"]["custody_id"])
        self.refused("already handed out", self.split)
        # Later data may be trained on what everybody has seen.
        self.source.write_bytes(csv_bytes(events() + known("CCC", training=("2025-03-03",), holdout=("2025-03-04",))))
        self.assertEqual(self.split(through="2025-03-03")["receipt"]["holdout"]["row_count"], 1)

    def test_a_faulty_table_is_refused_with_every_problem(self):
        rows = events()
        self.source.write_bytes(csv_bytes([*rows, {**rows[-1], "iv_after": "nan"}]))
        with self.assertRaises(register.Refused) as caught:
            self.split()
        self.assertEqual({item["code"] for item in caught.exception.problems}, {"duplicate_observation", "not_finite"})
        self.assertEqual([path.name for path in self.vault.iterdir()], ["signers"])

    def test_places_that_jarvis_can_reach_are_refused(self):
        self.refused("separate folders", self.split, inbox=self.vault)
        (self.vault / "inbox").mkdir()
        self.refused("separate folders", self.split, inbox=self.vault / "inbox")
        inside = self.inbox / "all.csv"
        inside.write_bytes(self.source.read_bytes())
        self.refused("lies in the inbox", self.split, inside)
        self.refused("does not exist", custody.split_file, self.source, "date", CUTOFF, self.root / "none")
        self.refused("not a folder", custody.split_file, self.source, "date", CUTOFF, self.source)
        self.refused("network", self.split, "//server/share/events.csv")
        self.refused("network", self.split, "\\\\?\\C:\\events.csv")
        self.refused("full path", self.split, "events.csv")
        self.refused("full path", self.split, self.root / "vault" / ".." / "incoming" / "events.csv")

    def test_a_link_leads_nowhere(self):
        link = self.root / "linked"
        directory_link(link, self.root / "incoming")
        self.addCleanup(remove_link, link)
        self.refused("link or junction", self.split, link / "events.csv")
        hard = self.root / "incoming" / "again.csv"
        os.link(self.source, hard)
        self.refused("also linked", self.split, hard)

    @unittest.skipUnless(os.name == "nt", "alternate data streams are a part of Windows")
    def test_a_hidden_stream_of_a_file_is_no_file(self):
        self.refused("colon", self.split, f"{self.source}:hidden")

    def test_a_damaged_vault_stops_every_division(self):
        """A division that cannot be read could hold the same rows."""
        made = self.split()
        path = Path(made["receipt_path"])
        for content in (b"", b"[]", b"{", path.read_bytes().replace(b'"rows_sha256"', b'"row_sha256"'), path.read_bytes().replace(b"jarvis-custody/1", b"jarvis-custody/2")):
            path.chmod(0o600)
            path.write_bytes(content)
            self.source.write_bytes(csv_bytes(known("BBB")))
            self.refused("damaged", self.split)
        self.assertEqual(len([one for one in self.vault.iterdir() if one.is_dir()]), 1)

    def test_a_stopped_command_leaves_nothing_half_written(self):
        with patch.object(custody.os, "rename" if os.name == "nt" else "link", side_effect=OSError(28, "full")):
            self.refused("Nothing was handed out", self.split)
        self.assertEqual(list(self.inbox.iterdir()), [])
        self.assertEqual(custody._kept(self.vault), {})
        self.split()
        self.assertEqual([path.name for path in self.vault.glob(".*")], [])

    def test_a_file_that_changes_or_is_too_large_is_refused(self):
        with patch.object(custody, "MAX_FILE", 10):
            self.assertRaisesRegex(ValueError, "larger than", custody.take, self.source, "data file", 10)
        real, answers = os.fstat, []

        def changed(number):
            found = real(number)
            answers.append(found)
            return os.stat_result([*found[:6], found.st_size + 1, *found[7:10]]) if len(answers) == 2 else found
        with patch.object(custody.os, "fstat", changed):
            self.refused("changed while", self.split)

    def test_two_processes_divide_one_file_once(self):
        results = race(self, [["split", self.source, "--date-column", "date", "--training-through", CUTOFF, "--vault", self.vault]] * 3)
        self.assertEqual([code for code, _ in results], [0, 0, 0], results)
        self.assertEqual(len(custody._kept(self.vault)), 1)


class Release(CustodyCase):
    def setUp(self):
        super().setUp()
        self.made = self.split()
        self.held = self.entry(self.made)

    def test_a_signed_request_opens_exactly_the_held_rows(self):
        message = self.refused("not released", custody.custody_rows, self.held, FROZEN)
        self.assertIn("step 5", message)
        self.assertRaises(custody.NotReleased, custody.custody_rows, self.held, FROZEN)
        request = self.ask(self.held)
        self.assertRaises(custody.NotReleased, custody.custody_rows, self.held, FROZEN)
        given = self.release(self.made, request)
        self.assertEqual((given["design_sha256"], given["freeze_sha256"]), (FROZEN["design_sha256"], digest(FROZEN)))
        rows = datasets.read_csv(custody.custody_rows(self.held, FROZEN), "x")[1]
        self.assertEqual((rows, digest(rows)), (events()[3:], self.made["receipt"]["holdout"]["rows_sha256"]))
        self.assertEqual([path.name for path in self.inbox.iterdir() if path.name.startswith(".")], [])

    def test_one_design_and_never_another(self):
        self.release(self.made, self.ask(self.held))
        self.refused("another frozen design", custody.custody_rows, self.held, OTHER)
        self.refused("another frozen design", custody.request, self.held, OTHER, by="Lea")
        # Jarvis removes the record from the inbox and asks again. The vault remembers.
        for ending in (".release.json", ".holdout.csv", ".freeze.json"):
            (self.inbox / (self.made["receipt"]["custody_id"] + ending)).unlink()
        request = self.ask(self.held, OTHER)
        self.refused("another frozen design", self.release, self.made, request)
        self.assertEqual(self.handed_out(), [])
        self.release(self.made, self.ask(self.held))
        self.assertEqual(self.handed_out(), ["holdout.csv", "release.json"])
        custody.custody_rows(self.held, FROZEN)

    def test_the_vault_keeps_the_request_and_the_signature(self):
        request = self.ask(self.held)
        document, signature = request.read_bytes(), Path(f"{request}.sig").read_bytes()
        self.release(self.made, request)
        kept = json.loads((Path(self.made["receipt_path"]).parent / "released.json").read_text(encoding="utf-8"))
        self.assertEqual((kept["request"].encode(), kept["signature"].encode()), (document, signature))
        signers = (self.vault / "signers").read_bytes()
        self.assertEqual(authority._signature_status(kept["request"].encode(), kept["signature"].encode(), signers, custody.SIGNER, custody.NAMESPACE), "valid")

    def test_nothing_leaves_without_a_valid_signature(self):
        request = self.ask(self.held)
        good = request.read_bytes()
        cases = {
            "no signature": lambda: Path(f"{request}.sig").unlink(),
            "a stranger": lambda: self.sign(request, "stranger"),
            "another purpose": lambda: self.sign(request, namespace="jarvis-expose-holdout-v1"),
            "changed after signing": lambda: request.write_bytes(good.replace(b'"Lea"', b'"Eve"')),
            "an empty signature": lambda: Path(f"{request}.sig").write_bytes(b""),
            "no list of keys": lambda: (self.vault / "signers").unlink(),
            "an empty list of keys": lambda: (self.vault / "signers").write_bytes(b""),
        }
        for name, spoil in cases.items():
            with self.subTest(name):
                request.write_bytes(good), self.sign(request), self.trust("person")
                spoil()
                self.refused("", self.release, self.made, request)
                self.assertEqual((self.handed_out(), (Path(self.made["receipt_path"]).parent / "released.json").exists()), ([], False))
        request.write_bytes(good), self.sign(request), self.trust("person")
        with patch.dict(os.environ, {"PATH": str(self.root)}):
            self.refused("Nothing was released", self.release, self.made, request)
        self.release(self.made, request)

    def test_a_signed_request_must_still_be_right(self):
        """A valid signature says who decided, not that the request fits."""
        request = self.ask(self.held)
        good = json.loads(request.read_bytes())
        later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        for name, change in {"another dataset": {"custody_id": "0" * 32}, "another receipt": {"receipt_sha256": "0" * 64}, "the future": {"requested": later},
                             "before the division": {"requested": "2020-01-01T00:00:00Z"}, "no zone": {"requested": "2025-01-01T00:00:00"},
                             "hash of another freeze": {"freeze_sha256": digest(OTHER)}, "one more field": {"note": "x"}, "another version": {"schema": "x"},
                             "no design": {"freeze": {key: value for key, value in FROZEN.items() if key != "design_sha256"}},
                             "a design in words": {"freeze": {**FROZEN, "design_sha256": "the good one"}}}.items():
            with self.subTest(name):
                value = {**good, **change}
                if name.startswith(("no design", "a design")):
                    value["freeze_sha256"] = digest(value["freeze"])
                request.write_text(encode(value), encoding="utf-8")
                self.sign(request)
                self.refused("", self.release, self.made, request)
                self.assertEqual(self.handed_out(), [])
        request.write_text(encode(good), encoding="utf-8")
        self.sign(request)
        self.release(self.made, request)

    def test_a_freeze_without_run_result_or_design_is_no_commitment(self):
        for name in ("training_run_id", "training_output_sha256", "design_sha256"):
            for value in (None, "", 3, "short", "A" * 64):
                with self.subTest(name, value=value):
                    self.refused("freeze receipt", custody.request, self.held, {**FROZEN, name: value}, by="Lea")
                    self.refused("freeze receipt", custody.custody_rows, self.held, {**FROZEN, name: value})
        self.refused("name of the person", custody.request, self.held, FROZEN, by=" ")
        self.assertEqual([path.name for path in self.inbox.glob("*.freeze.json")], [])

    def test_the_copy_of_the_receipt_in_the_inbox_opens_nothing(self):
        request = self.ask(self.held)
        self.refused("lies in the vault", custody.release, f"{self.held['path']}.custody.json", request, self.inbox)

    def test_a_changed_vault_gives_nothing_out(self):
        path = Path(self.made["receipt"]["vault"])
        request, content = self.ask(self.held), path.read_bytes()
        path.write_bytes(content.replace(b"7391.3", b"7391.9"))
        self.refused("was changed", self.release, self.made, request)
        self.assertEqual(self.handed_out(), [])
        path.write_bytes(content)
        self.release(self.made, request)

    def test_a_planted_file_or_link_in_the_inbox_is_never_written_through(self):
        request, name = self.ask(self.held), self.made["receipt"]["custody_id"]
        target = self.inbox / f"{name}.holdout.csv"
        victim = self.root / "victim.txt"
        victim.write_bytes(b"mine")
        os.link(victim, target)
        self.refused("", self.release, self.made, request)
        self.assertEqual((victim.read_bytes(), self.handed_out()), (b"mine", ["holdout.csv"]))
        target.unlink()
        self.release(self.made, request)
        custody.custody_rows(self.held, FROZEN)

    def test_a_released_file_that_was_changed_is_not_used(self):
        self.release(self.made, self.ask(self.held))
        path = self.inbox / f"{self.made['receipt']['custody_id']}.holdout.csv"
        content = path.read_bytes()
        path.write_bytes(content.replace(b"7391.3", b"7391.9"))
        self.refused("not the one", custody.custody_rows, self.held, FROZEN)
        path.unlink()
        self.refused("does not exist", custody.custody_rows, self.held, FROZEN)
        path.write_bytes(content)
        custody.custody_rows(self.held, FROZEN)

    def test_a_forged_release_record_is_refused(self):
        self.release(self.made, self.ask(self.held))
        path = self.inbox / f"{self.made['receipt']['custody_id']}.release.json"
        good = json.loads(path.read_bytes())
        for change in ({"custody_id": "0" * 32}, {"receipt_sha256": "0" * 64}, {"holdout_sha256": "0" * 64}, {"released": "yesterday"}, {"extra": 1}):
            path.write_text(encode({**good, **change}), encoding="utf-8")
            self.refused("release record", custody.custody_rows, self.held, FROZEN)
        path.write_text(encode(good), encoding="utf-8")
        with patch.object(custody, "_owner", lambda place: "jarvis" if str(place).endswith(".release.json") else "keeper"):
            self.refused("no release", custody.custody_rows, self.held, FROZEN)
        custody.custody_rows(self.held, FROZEN)

    def test_a_request_that_was_signed_is_kept_and_a_new_choice_replaces_it(self):
        first = self.ask(self.held)
        before = first.read_bytes()
        custody.request(self.held, FROZEN, by="Somebody else")
        self.assertEqual(first.read_bytes(), before)
        custody.request(self.held, OTHER, by="Lea")
        self.refused("signature", self.release, self.made, first)
        self.sign(first)
        self.assertEqual(self.release(self.made, first)["design_sha256"], OTHER["design_sha256"])

    def test_a_release_that_stopped_halfway_can_be_repeated(self):
        request = self.ask(self.held)
        with patch.object(custody, "_deliver", side_effect=custody.CustodyError("disk full")):
            self.refused("disk full", self.release, self.made, request)
        self.assertRaises(custody.NotReleased, custody.custody_rows, self.held, FROZEN)
        self.release(self.made, request)
        custody.custody_rows(self.held, FROZEN)

    def test_a_damaged_memory_of_the_vault_counts_as_given_out(self):
        request = self.ask(self.held)
        (Path(self.made["receipt_path"]).parent / "released.json").write_bytes(b"{")
        self.refused("counts as given out", self.release, self.made, request)
        self.assertEqual(self.handed_out(), [])

    def test_two_processes_release_for_one_design(self):
        first, second = self.root / "one.json", self.root / "two.json"
        for path, frozen in ((first, FROZEN), (second, OTHER)):
            made = self.ask(self.held, frozen)
            made.replace(path), Path(f"{made}.sig").replace(f"{path}.sig")
        results = race(self, [["release", self.made["receipt_path"], path, "--inbox", self.inbox] for path in (first, second)] * 2)
        self.assertEqual(sorted(code for code, _ in results), [0, 0, 1, 1], results)
        opened = [frozen for frozen in (FROZEN, OTHER) if not self.stays_shut(frozen)]
        self.assertEqual(len(opened), 1)

    def stays_shut(self, frozen):
        try:
            custody.custody_rows(self.held, frozen)
            return False
        except custody.CustodyError:
            return True


class Without(CustodyCase):
    def test_an_entry_without_custody_works_as_before(self):
        entry = {"kind": "observations", "path": self.source, "source": "Made up", "version": "1", "sha256": "0" * 64}
        self.assertIsNone(custody.of(entry))
        found = custody.status(entry)
        self.assertEqual((found["enforced"], found["stage"]), (False, "none"))
        self.assertIn("not technically enforced", found["statement"])
        self.refused("no custody", custody.custody_rows, entry, FROZEN)
        self.refused("no custody", custody.request, entry, FROZEN, by="Lea")


class Guide(unittest.TestCase):
    """The guide and the messages must name the same steps, files and options, because a person types them."""

    def test_the_guide_fits_the_program(self):
        guide = (ROOT / "docs/custody.md").read_text(encoding="utf-8")
        said = (ROOT / "kit/custody.py").read_text(encoding="utf-8")
        for number, title in ((2, "permissions"), (5, "Sign and release")):
            self.assertIn(f"step {number}", said)
            self.assertRegex(guide, rf"### Step {number}\. .*{title}")
        self.assertIn(f"-n {custody.NAMESPACE} ", guide)
        self.assertIn(f'"{custody.SIGNER} " +', guide)
        self.assertIn(f"\\vault\\{custody.SIGNERS}\n", guide)
        for command in (["split", "x.csv", "--date-column", "d", "--training-through", "2024-12-31", "--vault", "v"], ["release", "r", "f", "--inbox", "i"], ["status", "ID"]):
            self.assertIn(f"-m kit.custody {command[0]} ", guide)
            for option in (word for word in command if word.startswith("--")):
                self.assertIn(option, guide)
        self.assertEqual(set(json.loads(guide.split("```json")[1].split("```")[0])), set(register.REQUIRED))

    def test_the_custodian_needs_the_kit_and_the_recipes_only(self):
        """The guide copies these two folders. Anything else that the program loads would stop it there."""
        with TemporaryDirectory(prefix="jarvis-custodian-") as holder:
            for name in ("kit", "recipes"):
                shutil.copytree(ROOT / name, Path(holder, name), ignore=lambda _, names: [one for one in names if not one.endswith((".py", ".json"))])
            run = subprocess.run([sys.executable, "-E", "-s", "-B", "-m", "kit.custody", "split", "no.csv", "--date-column", "d", "--training-through", "2024-12-31", "--vault", str(holder)],
                                 cwd=holder, capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stderr.strip()), (1, "The inbox does not exist. Check the path."), run.stderr)


class Status(CustodyCase):
    """``enforced`` needs a file that is there, belongs to another account and refuses this one. Each test takes one of them away."""

    def setUp(self):
        super().setUp()
        self.made = self.split()
        self.held, self.path = self.entry(self.made), Path(self.made["receipt"]["vault"])

    def says(self, enforced, text, stage="sealed"):
        found = custody.status(self.held)
        self.assertEqual((found["enforced"], found["stage"]), (enforced, stage), found)
        self.assertIn(text, found["statement"])
        self.assertEqual("not technically enforced" in found["statement"], not enforced)
        self.assertNotRegex(found["statement"], SECRET)
        return found

    @contextmanager
    def closed(self):
        """The real refusals of the system: the vault file cannot be read, and what the custodian put into the inbox cannot be changed.

        The owner could always undo them, so that part of the question is left out here."""
        with locked_file(self.path), self.unchangeable(), patch.object(custody, "TAKE_OVER", ()):
            self.assertRaises(PermissionError, self.path.open, "rb")
            yield
        self.path.read_bytes()

    @contextmanager
    def unchangeable(self, *endings):
        with ExitStack() as stack:
            for ending in endings or (".csv.custody.json", ".release.json"):
                if (path := self.inbox / (self.made["receipt"]["custody_id"] + ending)).exists():
                    stack.enter_context(locked_file(path, readable=True))
            yield

    def kept_by(self, owner):
        return patch.object(custody, "_owner", lambda place: owner)

    def test_enforced_needs_a_refusal_and_another_owner(self):
        with self.closed(), self.kept_by("S-1-5-21-1-2-3-1002"):
            self.assertIn("administrator", self.says(True, "technically enforced")["statement"])
        with self.kept_by("S-1-5-21-1-2-3-1002"):
            self.says(False, "can open the file")

    def test_a_file_of_this_account_is_never_enforced(self):
        with locked_file(self.path):
            self.says(False, "belongs to this account")

    def test_a_missing_file_is_never_enforced(self):
        with self.closed(), self.kept_by("other"):
            self.says(True, "")
        aside = self.path.with_name("aside")
        self.path.rename(aside)
        with patch.object(custody, "TAKE_OVER", ()), self.kept_by("other"):
            self.says(False, "cannot be shown")
            with patch.object(custody, "_refused", return_value=True):  # Some systems refuse a name without saying that nothing is there.
                self.says(False, "cannot be shown")
                self.path.mkdir()
                self.says(False, "not the one")
                self.path.rmdir()
        aside.rename(self.path)

    def test_a_place_that_cannot_be_looked_at_proves_nothing(self):
        with patch.object(custody.os, "lstat", side_effect=PermissionError(13, "denied")), self.kept_by("other"):
            self.assertFalse(custody.status(self.held)["enforced"])
        real = os.lstat
        with patch.object(custody.os, "lstat", lambda place: real(place) if Path(place) != self.path else (_ for _ in ()).throw(PermissionError(13, "denied"))), self.kept_by("other"):
            self.says(False, "cannot be shown")

    def test_a_locked_file_of_another_size_is_another_file(self):
        self.path.write_bytes(b"x")
        with self.closed(), self.kept_by("other"):
            self.says(False, "not the one")

    def test_an_unknown_owner_or_a_group_of_this_account_is_not_another_account(self):
        user, groups = custody._account()
        with self.closed():
            with self.kept_by(None):
                self.says(False, "who owns the vault")
            with self.kept_by("the-team"), patch.object(custody, "_account", return_value=(user, {**groups, "the-team": 16})):
                self.says(False, "a group it is in")

    def test_administrator_rights_open_everything(self):
        user, _ = custody._account()
        with self.closed(), self.kept_by("other"):
            for account in (*((user, {name: 7}) for name in ("S-1-5-32-544", "S-1-5-32-551")), (custody.SYSTEM, {}), ("0", {})):
                with patch.object(custody, "_account", return_value=account):
                    self.says(False, "administrator rights")
            with patch.object(custody, "_account", return_value=(user, {name: 16 for name in custody.ALL_FILES})):  # Before a consent they are switched off.
                self.says(True, "")

    @unittest.skipUnless(os.name == "nt", "the owner of a file is asked for in another way elsewhere")
    def test_a_right_to_change_the_permissions_is_a_way_in(self):
        with locked_file(self.path), self.kept_by("other"):
            self.assertEqual([custody._refused(self.path, way) for way in (custody.READ, *custody.TAKE_OVER)], [True, False, True])
            self.says(False, "change the permissions")

    @unittest.skipUnless(os.name == "nt", "only Windows locks a file for everybody")
    def test_a_file_in_use_is_no_refusal(self):
        create = custody._api("kernel32", "CreateFileW", ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
        handle = create(str(self.path), 0x80000000, 0, None, 3, 0, None)
        try:
            self.assertRaises(PermissionError, self.path.open, "rb")  # It looks the same from here.
            self.assertIsNone(custody._refused(self.path, custody.READ))
            with patch.object(custody, "TAKE_OVER", ()), self.unchangeable(), self.kept_by("other"):
                self.says(False, "could not be tested")
        finally:
            custody._api("kernel32", "CloseHandle", ctypes.c_int, ctypes.c_void_p)(handle)

    @unittest.skipUnless(os.name == "nt", "a file of the system")
    def test_the_owner_of_a_file_of_the_system_is_read(self):
        path = Path(os.environ["SystemRoot"]) / "notepad.exe"
        user, groups = custody._account()
        self.assertTrue(custody._owner(path).startswith("S-1-5-80-"), "TrustedInstaller")
        self.assertNotIn(custody._owner(path), (user, *groups))
        self.assertEqual(custody._owner(self.path), user)

    def test_a_receipt_from_another_hand_proves_nothing(self):
        """Whoever can write into the inbox could point a receipt at any locked file."""
        with self.closed(), patch.object(custody, "_owner", lambda place: "jarvis" if str(place).endswith(".custody.json") else "keeper"):
            self.says(False, "not written by the account that keeps the vault")

    def test_what_this_account_can_change_in_the_inbox_proves_nothing(self):
        """Whoever writes into a file of the custodian leaves its owner as it was, so the owner alone would let a forged receipt or release pass."""
        self.release(self.made, self.ask(self.held))
        with locked_file(self.path), patch.object(custody, "TAKE_OVER", ()), self.kept_by("other"):
            with self.unchangeable(".release.json"):
                self.says(False, "can change the receipt", "released")
            with self.unchangeable(".csv.custody.json"):
                self.says(False, "can change the release record", "released")
            with self.unchangeable():
                self.says(True, "until its release", "released")

    def test_a_changed_or_missing_receipt(self):
        path = Path(f"{self.held['path']}.custody.json")
        content = path.read_bytes()
        for spoil in (lambda: path.write_bytes(content + b" "), path.unlink):
            spoil()
            self.says(False, "custody cannot be shown", "unknown")
            self.refused("receipt", custody.custody_rows, self.held, FROZEN)

    def test_released(self):
        self.release(self.made, self.ask(self.held))
        self.says(False, "can open the file", "released")
        with self.closed(), self.kept_by("other"):
            found = self.says(True, "until its release", "released")
            self.assertEqual((found["design_sha256"], found["freeze_sha256"]), (FROZEN["design_sha256"], digest(FROZEN)))
        with self.closed(), patch.object(custody, "_owner", lambda place: None if str(place).endswith(".release.json") else "keeper"):
            self.says(False, "who wrote the release", "released")

    def test_rows_in_the_inbox_without_a_release(self):
        (self.inbox / f"{self.made['receipt']['custody_id']}.holdout.csv").write_bytes(self.path.read_bytes())
        with self.closed(), self.kept_by("other"):
            self.says(False, "there is no release")


@contextmanager
def locked_file(path, readable=False):
    """Take away the right to read a file, or only the right to change it, and give it back."""
    if os.name == "nt":
        # Replace the whole DACL. A grant to a group can otherwise leave the file readable.
        text, number, pointer, ref = ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.byref
        get = custody._api("advapi32", "GetNamedSecurityInfoW", number, text, number, number, *[pointer] * 5)
        put = custody._api("advapi32", "SetNamedSecurityInfoW", number, text, number, number, *[pointer] * 4)
        flags = custody._api("advapi32", "GetSecurityDescriptorControl", ctypes.c_int, pointer, pointer, pointer)
        parse = custody._api("advapi32", "ConvertStringSecurityDescriptorToSecurityDescriptorW", ctypes.c_int, text, number, pointer, pointer)
        dacl_of = custody._api("advapi32", "GetSecurityDescriptorDacl", ctypes.c_int, pointer, pointer, pointer, pointer)
        free = custody._api("kernel32", "LocalFree", pointer, pointer)
        file, dacl, protected, inherit = 1, 4, 0x80000000, 0x20000000

        def apply(access, protection):
            error = put(str(path), file, dacl | protection, None, None, access, None)
            if error:
                raise ctypes.WinError(error)

        old, original, new, locked = pointer(), pointer(), pointer(), pointer()
        control, revision, present, defaulted = ctypes.c_uint16(), number(), number(), number()
        rights = "FRFX" if readable else "0x120080"  # RX or read control, read attributes and synchronize
        descriptor = f"D:P(A;;{rights};;;{custody._account()[0]})"
        with ExitStack() as cleanup:
            error = get(str(path), file, dacl, None, None, ref(original), None, ref(old))
            if error:
                raise ctypes.WinError(error)
            cleanup.callback(free, old)
            if not flags(old, ref(control), ref(revision)) or not parse(descriptor, 1, ref(new), None):
                raise ctypes.WinError(ctypes.get_last_error())
            cleanup.callback(free, new)
            if not dacl_of(new, ref(present), ref(locked), ref(defaulted)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not locked:
                raise AssertionError("Missing test file permissions")
            apply(locked, protected)
            try:
                yield
            finally:
                apply(original, protected if control.value & 0x1000 else inherit)  # SE_DACL_PROTECTED
        return
    mode = path.stat().st_mode
    path.chmod(0o444 if readable else 0)
    try:
        yield
    finally:
        path.chmod(mode)


def directory_link(link, target):
    """A junction on Windows, which needs no special right, and a symbolic link elsewhere."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def remove_link(link):
    os.rmdir(link) if os.name == "nt" else os.unlink(link)


def race(case, commands, call="custody.main(sys.argv[3:])"):
    """Start several commands together. Returns [(exit code, output)]."""
    go = case.root / "go"
    code = ("import json,sys,time;from pathlib import Path;from kit import custody,register;Path(sys.argv[1]).touch()\n"
            f"while not Path(sys.argv[2]).exists(): time.sleep(0.001)\nsys.exit({call})")
    ready = [case.root / f"ready-{number}" for number in range(len(commands))]
    started = [subprocess.Popen([sys.executable, "-B", "-c", code, str(mark), str(go), *map(str, command)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
               for mark, command in zip(ready, commands)]
    while not all(path.exists() for path in ready) and all(process.poll() is None for process in started):
        pass
    go.touch()
    return [(process.returncode, (out + err).decode()) for process in started for out, err in [process.communicate(timeout=90)]]


if __name__ == "__main__":
    unittest.main()

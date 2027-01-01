"""Optional independent exposure history and the boundary between reuse and a coincident amount."""
from contextlib import closing, contextmanager
from datetime import date, timedelta
from pathlib import Path
import os
import random
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from holdout_fixtures import JournalCase, freshness, known
from kit import exposure as e, history, outcomes
from kit.store import Journal, digest, encode


def inputs(name, *, n=1, start=0, amounts=None, numeric=False, shift=0, common=None):
    days = [(date(2018, 1, 1) + timedelta(i + start + shift)).isoformat() for i in range(n)]
    ledger = [{"date": day, "trade_id": str(i) if numeric else f"{name}-{i}", "basis": "net_mark", "lifecycle": "exit",
               "net_pnl": amounts[i] if amounts else str(i + 1)} for i, day in enumerate(days)]
    observed = [{"instrument": name, "date": d, "source_event_id": f"{name}-{i}"} for i, d in enumerate(days)]
    if common:
        for day, value in common:
            ledger.append({"date": day, "trade_id": name + day, "basis": "net_mark", "lifecycle": "exit", "net_pnl": value})
    return {"observations": (observed, "date"), "ledger": (ledger, "date"),
            "marks": ([{"date": row["date"], "net_pnl": row["net_pnl"]} for row in ledger], "date")}


class Records(unittest.TestCase):
    def setUp(self):
        task = tempfile.TemporaryDirectory()
        self.addCleanup(task.cleanup)
        self.root = Path(task.name).resolve()
        self.a, self.b = self.root / "a", self.root / "b"
        self.reg, self.copy = self.root / "active.db", self.root / "authority.db"
        self.enterContext(patch.dict(os.environ))
        for key in ("JARVIS_EXPOSURE_FILE", history.ENV):
            os.environ.pop(key, None)
        self.a.mkdir()
        self.b.mkdir()

    @contextmanager
    def journal(self, state):
        db = Journal(state)
        try:
            yield db
        finally:
            db.db.close()

    def check(self, state, data, look=None):
        with self.journal(state) as db:
            return e.check(db, "probe", "holdout", data, look=look)["holdout_freshness"]

    def managed(self):
        status = history.create(self.reg, self.copy)
        self.assertEqual(status, history.create(self.reg, self.copy))
        for home in (self.a, self.b):
            history.join(self.reg, self.copy, home)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))


class Attribution(Records):
    def test_only_new_ledger_submissions_require_a_unique_complete_source_pair(self):
        old = inputs("one", n=2)
        first, second = old["ledger"][0]
        first.update(source_ledger_id="Book")
        from kit import study
        self.assertEqual(study.pnl_report(old["ledger"][0], old["marks"][0], "USD")["net"], "3")
        with self.assertRaisesRegex(ValueError, "source_entry_id"):
            self.check(self.a, old, "incomplete")
        first.update(source_entry_id="row1")
        second.update(source_ledger_id=" book ", source_entry_id="ROW1")
        with self.assertRaisesRegex(ValueError, "unique pair"):
            self.check(self.a, old, "duplicate")
        self.assertFalse((self.a / e.FILE).exists())
        second.update(source_entry_id="row2")
        self.assertEqual(self.check(self.a, old, "complete"), "fresh")
        self.assertEqual(self.check(self.a, old), "repeated")

    def test_source_entry_preserves_a_single_observation_among_many(self):
        old = inputs("one", n=1, numeric=True)
        new = inputs("two", n=8, numeric=True, shift=2, amounts=list(map(str, range(80, 88))))
        for data in (old, new):
            data["ledger"][0][0].update(source_ledger_id="original-book", source_entry_id="item-4")
        self.check(self.a, old, "old")
        self.assertEqual(self.check(self.a, new), "repeated")
        new["ledger"][0][0]["source_ledger_id"] = "other-book"
        self.assertEqual(self.check(self.a, new), "fresh")

    def test_weak_numeric_or_date_id_is_no_proof_of_trade_identity(self):
        for mode in ("integer", "date"):
            with self.subTest(mode=mode):
                path = self.root / mode
                old, new = inputs("one", n=250, numeric=True), inputs("two", n=250, numeric=True, amounts=["1", *map(str, range(700, 949))])
                if mode == "date":
                    for data in (new, old):
                        for row in data["ledger"][0]:
                            row["trade_id"] = row["date"]
                self.check(path, old, "old")
                self.assertEqual(self.check(path, new), "fresh")

    def test_other_names_and_padding_do_not_erase_a_substantial_overlap(self):
        randomizer = random.Random(98)
        money = [str(randomizer.randrange(-9999, 9999)) for _ in range(1100)]
        self.check(self.a, inputs("old", n=100, amounts=money), "old")
        # The complete daily marks match exactly even when the trade IDs differ.
        self.assertEqual(self.check(self.a, inputs("new", n=100, amounts=money)), "repeated")
        for length in (990, 1010, 1100):
            self.assertEqual(self.check(self.a, inputs("new", n=length, amounts=money)), "unknown")

    def test_a_short_complete_excerpt_is_stronger_than_a_single_coincidence(self):
        self.check(self.a, inputs("old", n=4, amounts=["11.31", "-3.88", "-2.50", "-2.50"]), "old")
        self.assertEqual(self.check(self.a, inputs("other", n=2, amounts=["11.31", "-3.88"])), "unknown")
        self.assertEqual(self.check(self.a, inputs("other", n=2, amounts=["11.31", "-3.89"])), "fresh")
        self.assertEqual(self.check(self.a, inputs("other", n=2, start=2, amounts=["-2.50", "-2.50"])), "fresh")

    def test_shifted_settlement_or_changed_fees_leave_evidence(self):
        randomizer = random.Random(751)
        money = [str(randomizer.randrange(-9999, 9999)) for _ in range(100)]
        old = inputs("one", n=100, amounts=money)
        self.check(self.a, old, "old")
        for shift, amounts in [(1, money), (0, [str(int(value) - .01) for value in money])]:
            for name in ("one", "two"):
                data = inputs(name, n=100, amounts=amounts, shift=shift)
                data["observations"] = inputs("else", n=10)["observations"]
                self.assertEqual(self.check(self.a, data), "unknown")

    def test_recurring_calendar_amounts_do_not_identify_trades(self):
        common = [(str(date(2021, 1, 1) + timedelta(i)), str(0.02 + (i % 11) / 1000)) for i in range(60)]
        self.check(self.a, inputs("one", n=50, common=common), "old")
        self.assertEqual(self.check(self.a, inputs("two", n=50, amounts=list(map(str, range(300, 350))), common=common)), "fresh")
        self.assertEqual(self.check(self.a, inputs("two", n=50, amounts=["0"] * 50)), "fresh")

    def test_signed_gross_amount_is_more_informative_than_fees(self):
        def book(name, cost):
            data = inputs(name, amounts=[str(20 - cost)])
            data["ledger"][0][0].update(basis="", trade_id="deal-55", price_pnl="20", carry_cost="0", dividends="0", fees=str(cost))
            return data
        self.check(self.a, book("one", 1), "old")
        self.assertEqual(self.check(self.a, book("two", 2)), "unknown")


class EarlierSearch(Records):
    def test_checkpoint_audit_distinguishes_a_formula_or_declaration_from_a_panel(self):
        from lab.engine import Ledger, PLAN
        self.managed()
        for number, metadata in enumerate((
                {"study": {"dataset_id": "declared"}, "inputs": {"study": "declared"}},
                {"plan": PLAN, "evidence": "synthetic", "inputs": {"prices.csv": digest("prices")}})):
            job = f"{number:032x}"
            ledger = Ledger(self.a / "research" / "desk" / f"{number:06d}-{job}")
            ledger.append("start", job_id=job, **metadata)
            ledger.append("attempt", reason="first")
        report = history.audit(self.reg, self.copy, [self.a, self.b])
        self.assertEqual((report["registered_looks"], report["journals_checked"]), (0, 2))
        job = "f" * 32
        ledger = Ledger(self.a / "research" / "desk" / f"000003-{job}")
        ledger.append("start", job_id=job, study={"dataset_id": "missing"}, inputs={"training_rows": digest("rows")})
        with self.assertRaisesRegex(e.Unavailable, "research job"):
            history.audit(self.reg, self.copy, [self.a, self.b])

    def test_attempt_only_and_simulated_prices_do_not_claim_a_study_partition(self):
        from lab.engine import Ledger, PLAN
        for number, metadata in enumerate((
                {"study": {"dataset_id": "declared"}, "inputs": {"study": "declared"}},
                {"plan": PLAN, "evidence": "synthetic", "inputs": {"prices.csv": digest("prices")}})):
            job = f"{number:032x}"
            ledger = Ledger(self.a / "research" / "desk" / f"{number:06d}-{job}")
            ledger.append("start", job_id=job, **metadata)
            ledger.append("attempt", reason="first")
            if number:
                ledger.append("result", score=0)
                ledger.path.write_bytes(ledger.path.read_bytes().replace(b"first", b"other").replace(b"\n", b"\r\n"))
                with self.assertRaises(ValueError):
                    ledger.read()  # The damaged attempt still needs review.
            self.assertEqual(self.check(self.a, inputs("other")), "fresh")

    def test_a_panel_without_its_recorded_partition_stays_unresolved(self):
        from lab.engine import Ledger
        for number, record in enumerate(({}, {"study": {"dataset_id": "lost", "method": {}}})):
            folder = self.root / str(number)
            job = f"{number:032x}"
            ledger = Ledger(folder / "research" / "desk" / f"{number:06d}-{job}")
            ledger.append("start", job_id=job, inputs={"training_rows": digest("rows")}, **record)
            ledger.append("attempt", reason="first")
            self.assertEqual(self.check(folder, inputs("other")), "unknown")


class Ordinary(Records):
    def setUp(self):
        super().setUp()
        os.environ["JARVIS_EXPOSURE_FILE"] = str(self.reg)

    def test_receipt_outside_the_ordinary_pair_protects_an_already_frozen_reader(self):
        self.check(self.b, inputs("own"), "first")
        files = [self.reg, history.ordinary_path(self.reg)]
        old = [p.read_bytes() for p in files]
        self.check(self.a, inputs("other", start=40), "later")
        current = [p.read_bytes() for p in files]
        for p, content in zip(files, old):
            p.write_bytes(content)
        with self.journal(self.b) as db, self.assertRaisesRegex(e.Unavailable, "rollback"):
            e.compared(db, "probe", e._keys(inputs("other", start=40)))
        with self.assertRaisesRegex(e.Unavailable, "rollback"):
            self.check(self.b, inputs("other", start=40), "again")
        with self.assertRaisesRegex(e.Unavailable, "rollback"):
            history.create(self.reg, self.copy)
        self.assertEqual([p.read_bytes() for p in files], old)
        for p, content in zip(files, current):
            p.write_bytes(content)
        self.assertEqual(self.check(self.b, inputs("other", start=40)), "repeated")
        self.assertEqual(self.check(self.b, inputs("unrelated", start=100)), "fresh")

    def test_a_missing_shared_marker_is_not_recreated_by_a_new_reader(self):
        self.check(self.a, inputs("one"), "first")
        marker = self.root / "active.db.latest"
        current = marker.read_bytes()
        marker.unlink()
        with self.assertRaises(e.Unavailable):
            self.check(self.b, inputs("one"), "second")
        self.assertFalse(marker.exists())
        marker.write_bytes(current)
        self.assertEqual(self.check(self.b, inputs("one")), "repeated")

    def test_restoring_only_the_register_cannot_erase_a_receipt_at_the_same_look_count(self):
        self.check(self.a, inputs("one"), "first")
        before = self.reg.read_bytes()
        with self.journal(self.a) as db:
            self.assertEqual(e.attest(db, "first", digest("facts")), "matched")
        current = self.reg.read_bytes()
        self.reg.write_bytes(before)
        with self.assertRaisesRegex(e.Unavailable, "rollback"):
            self.check(self.b, inputs("other"))
        self.reg.write_bytes(current)
        with self.journal(self.a) as db:
            self.assertEqual(e.attestation(db, "first", digest("facts")), "matched")
        self.assertEqual(self.check(self.b, inputs("other", start=40)), "fresh")

    def test_a_surviving_marker_prevents_an_empty_restart_or_enrollment(self):
        self.check(self.a, inputs("one"), "first")
        checkpoint = history.ordinary_path(self.reg)
        marker = self.root / "active.db.latest"
        retained = marker.read_bytes()
        self.reg.rename(self.root / "saved")
        checkpoint.rename(self.root / "saved-checkpoint")
        for state in ("missing", "empty", "legacy"):
            with self.subTest(state=state):
                if state == "empty":
                    self.reg.touch()
                elif state == "legacy":
                    with closing(sqlite3.connect(self.reg)) as raw, raw:
                        e._initialize(raw)
                before = self.reg.read_bytes() if self.reg.exists() else None
                with self.journal(self.b) as db, self.assertRaises(e.Unavailable):
                    e.compared(db, "probe", e._keys(inputs("one")))
                with self.assertRaises(e.Unavailable):
                    history.create(self.reg, self.copy)
                with self.assertRaises(e.Unavailable):
                    self.check(self.b, inputs("one"), "second")
                self.assertEqual(marker.read_bytes(), retained)
                self.assertEqual(self.reg.read_bytes() if self.reg.exists() else None, before)
                self.assertFalse(checkpoint.exists() or self.copy.exists())

    def test_ordinary_history_cannot_restart_by_restoring_the_pre_enrollment_primary(self):
        for action in ("create", "merge"):
            with self.subTest(action=action), patch.dict(os.environ):
                where = self.root / action
                where.mkdir()
                old = where / "used.db"
                active = old if action == "create" else where / "active.db"
                witness = where / "witness.db"
                os.environ["JARVIS_EXPOSURE_FILE"] = str(old)
                self.check(where / "first", inputs("one"), "first")
                prior = old.read_bytes()
                history.create(active, witness)
                if action == "merge":
                    history.merge(active, witness, old)
                home = where / "first"
                history.join(active, witness, home)
                with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(active), JARVIS_EXPOSURE_AUTHORITY=str(witness)):
                    self.assertEqual(self.check(home, inputs("two", start=60), "second"), "fresh")
                current = old.read_bytes()
                old.write_bytes(prior)
                with self.assertRaises(e.Unavailable):
                    self.check(where / "second", inputs("two", start=60), "again")
                old.write_bytes(current)
                self.assertEqual(history.status(active, witness)["registered_looks"], 2)

    def earlier(self, home, name, scope="shared register"):
        saved = {"arguments": {}, "exposure": {"checked_against": scope},
                 "rows": inputs(name)["observations"][0]}
        with self.journal(home) as db, db.db:
            db.db.execute("INSERT INTO runs VALUES (?, 'x','study','x',NULL,'ok',?,NULL,'{}')", (name, encode(saved)))

    def test_old_reimports_need_evidence_of_their_scope(self):
        for scope, result in (("shared register", "unknown"), ("this journal only", "fresh")):
            with self.subTest(scope=scope), patch.dict(os.environ):
                folder, target = self.root / scope, self.root / (scope + ".db")
                self.earlier(folder, "alpha", scope)
                old = e._keys({"observations": inputs("alpha")["observations"]})[0]
                with closing(sqlite3.connect(target)) as c, c:
                    e._initialize(c)
                    e._add(c, e._key("look", "alpha"), "training", "", old, "earlier")
                os.environ["JARVIS_EXPOSURE_FILE"] = str(target)
                self.assertEqual(self.check(self.b, inputs("beta", start=60)), "unknown")
                e.add_earlier(folder)
                self.assertEqual(self.check(self.b, inputs("beta", start=60)), result)
                self.assertEqual(self.check(self.b, inputs("alpha")), "repeated")

    def test_restoring_a_different_digest_format_requires_both_exact_profiles(self):
        self.earlier(self.a, "alpha")
        e.add_earlier(self.a)
        history.create(self.reg, self.copy)
        parts = {"observations": inputs("alpha")["observations"]}
        # One genuine older writer predates the placement and profit profiles.
        rows, session = parts["observations"]
        earlier = e._original_keys(parts)[0] - e._place([(row, row) for row in rows], session)[0]
        for good in (False, True):
            source = self.root / f"earlier-{good}"
            with closing(sqlite3.connect(source)) as c, c:
                e._initialize(c)
                sample = earlier if good else earlier - {min(earlier)}
                e._add(c, e._key("look", "alpha"), "training", "", sample, "training")
                e._add(c, e._key("look", "beta"), "training", "", e._keys(inputs("beta", start=60))[0], "training")
            with self.assertRaisesRegex(e.Unavailable, "conflicting"):
                history.merge(self.reg, self.copy, source)
            if not good:
                with self.assertRaisesRegex(e.Unavailable, "conflicting"):
                    history.merge(self.reg, self.copy, source, state=[self.a])
                self.assertTrue(history.status(self.reg, self.copy)["incomplete_shared_history"])
        restored = history.merge(self.reg, self.copy, source, state=[self.a])
        self.assertFalse(restored["incomplete_shared_history"])
        self.assertEqual(restored, history.merge(self.reg, self.copy, source, state=[self.a]))
        history.join(self.reg, self.copy, self.a)
        os.environ[history.ENV] = str(self.copy)
        self.assertEqual(self.check(self.a, inputs("beta", start=60)), "repeated")
        self.assertEqual(self.check(self.a, inputs("different", start=120)), "fresh")

    def test_an_imported_shared_study_is_evidence_of_use_but_not_of_complete_history(self):
        self.earlier(self.a, "alpha")
        self.earlier(self.b, "beta")
        sample = lambda name: {"observations": inputs(name)["observations"]}
        for _ in range(2):
            report = e.add_earlier(self.b)
            self.assertTrue(report["complete"])  # Every look in this folder was readable.
            self.assertFalse(report["shared_history_complete"])
            self.assertIn("original shared", report["note"])
        self.assertEqual(self.check(self.b, sample("beta")), "repeated")
        self.assertEqual(self.check(self.b, sample("alpha")), "unknown")
        self.assertEqual(self.check(self.root / "third", sample("alpha")), "unknown")
        self.assertFalse(e.add_earlier(self.a)["shared_history_complete"])
        self.assertEqual(self.check(self.b, sample("alpha")), "repeated")
        authority = self.root / "managed"
        history.create(authority, self.copy)
        self.assertTrue(history.merge(authority, self.copy, self.reg)["incomplete_shared_history"])
        history.join(authority, self.copy, self.b)
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(authority), JARVIS_EXPOSURE_AUTHORITY=str(self.copy)):
            self.assertEqual(self.check(self.b, sample("alpha")), "repeated")
            self.assertEqual(self.check(self.b, sample("different")), "unknown")

    def test_a_known_shared_journal_can_reconnect_after_provisional_import(self):
        self.earlier(self.a, "alpha")
        self.assertFalse(e.add_earlier(self.a)["shared_history_complete"])
        original = self.root / "kept.db"
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(original)):
            self.check(self.b, {"observations": inputs("alpha")["observations"]}, "alpha")
            self.check(self.b, {"observations": inputs("beta")["observations"]}, "beta")
            self.assertTrue(e.add_earlier(self.a)["complete"])
            self.assertEqual(self.check(self.a, {"observations": inputs("beta")["observations"]}), "repeated")
            self.assertEqual(self.check(self.a, inputs("new", start=50)), "fresh")

    def test_legacy_appends_are_refused_and_current_rows_survive_enrollment(self):
        for profit in (False, True):
            state = self.root / f"old-{profit}"
            reg = self.root / f"reg-{profit}"
            os.environ["JARVIS_EXPOSURE_FILE"] = str(reg)
            parts = inputs("first")
            if not profit:
                parts = {"observations": parts["observations"]}
            self.check(state, parts, "first")
            with closing(sqlite3.connect(reg)) as c, c:
                self.assertEqual(c.execute("SELECT count(*) FROM looks").fetchone()[0], 1)
                self.assertIn(e._format(c), (e.FORMAT, e.PROFIT_FORMAT))
                with self.assertRaisesRegex(sqlite3.IntegrityError, "checkpoint"):
                    e._add(c, digest("old"), "holdout", digest("data"), {digest("part")}, "fresh")
            witness = self.root / f"auth-{profit}"
            history.create(reg, witness)
            history.join(reg, witness, state)
            with patch.dict(os.environ, JARVIS_EXPOSURE_AUTHORITY=str(witness)):
                self.assertEqual(self.check(state, parts), "repeated")
                self.check(state, inputs("later", start=100), "later")
                self.assertEqual(history.status(reg, witness)["registered_looks"], 2)

    def test_missing_and_stale_registers_cannot_reset_history(self):
        self.check(self.a, inputs("first"), "one")
        before = self.reg.read_bytes()
        self.check(self.b, inputs("next", start=40), "two")
        current = self.reg.read_bytes()
        for broken in ("stale", "missing"):
            if broken == "stale":
                self.reg.write_bytes(before)
            else:
                self.reg.unlink()
            for state in (self.a, self.b, self.root / "new"):
                with self.assertRaises(e.Unavailable):
                    self.check(state, inputs("next", start=40))
            self.assertEqual(self.reg.exists(), broken == "stale")
        self.reg.write_bytes(current)
        self.assertEqual(self.check(self.a, inputs("next", start=40)), "repeated")
        side = history.ordinary_path(self.reg)
        other = side.rename(self.root / "backup")
        with self.assertRaises(e.Unavailable):
            self.check(self.a, inputs("next", start=40))
        other.rename(side)
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(self.root / "blank")):
            with self.assertRaises(e.Unavailable):
                self.check(self.a, inputs("first"))
        moved = self.reg.rename(self.root / "moved")
        side.rename(history.ordinary_path(moved))
        os.environ["JARVIS_EXPOSURE_FILE"] = str(moved)
        self.assertEqual(self.check(self.a, inputs("next", start=40)), "repeated")


class Checkpoint(Records):
    def test_neither_a_new_nor_a_recovered_managed_path_can_restart_as_ordinary(self):
        self.managed()
        self.check(self.a, inputs("seen"), "first")
        restored = self.root / "recovered"
        publish = history._publish
        def interrupted(staged, target):
            if target == restored:
                raise RuntimeError("after reservation")
            publish(staged, target)
        with patch.object(history, "_publish", interrupted), self.assertRaisesRegex(RuntimeError, "reservation"):
            history.restore(self.copy, restored)
        self.assertFalse(restored.exists())
        history.restore(self.copy, restored)
        for path in (self.reg, restored):
            parked = path.rename(path.with_suffix(".saved"))
            with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(path), JARVIS_EXPOSURE_AUTHORITY=""):
                with self.assertRaises(e.Unavailable):
                    self.check(self.root / "new", inputs("seen"), "again")
                self.assertFalse(path.exists())
            parked.rename(path)
            self.assertEqual(history.status(path, self.copy)["registered_looks"], 1)

    def test_an_alternate_marker_cannot_hide_a_surviving_default_marker(self):
        self.managed()
        self.check(self.a, inputs("seen"), "observed")
        self.reg.rename(self.root / "saved-reg")
        self.copy.rename(self.root / "saved-witness")
        other = self.root / "new-marker"
        with self.assertRaises(e.Unavailable):
            history.create(self.reg, self.copy, latest=other)
        self.assertFalse(self.reg.exists() or self.copy.exists() or other.exists())

    def test_coordinated_restore_cannot_erase_a_spent_holdout(self):
        self.managed()
        files = (self.reg, self.copy, self.a / history.MEMBER_FILE, self.b / history.MEMBER_FILE,
                 self.a / "journal.sqlite3")
        before = [p.read_bytes() for p in files]
        self.check(self.a, inputs("seen"), "observed")
        current = [p.read_bytes() for p in files]
        for p, content in zip(files, before):
            p.write_bytes(content)
        with self.journal(self.b) as db, self.assertRaisesRegex(e.Unavailable, "rollback"):
            e.compared(db, "probe", e._keys(inputs("seen")))
        for action in (lambda: history.create(self.reg, self.copy),
                       lambda: history.audit(self.reg, self.copy, [self.a, self.b]),
                       lambda: self.check(self.b, inputs("seen"), "later"),
                       lambda: history.restore(self.copy, self.root / "recovered")):
            with self.assertRaisesRegex(e.Unavailable, "rollback"):
                action()
        self.assertFalse((self.root / "recovered").exists())
        self.assertEqual([p.read_bytes() for p in files], before)
        for p, content in zip(files, current):
            p.write_bytes(content)
        self.assertEqual(self.check(self.b, inputs("seen")), "repeated")
        self.assertEqual(self.check(self.b, inputs("new", start=48)), "fresh")

    def test_an_older_missing_or_unrelated_marker_is_never_replaced(self):
        self.managed()
        marker = self.root / "authority.db.latest"
        earlier = marker.read_bytes()
        self.check(self.a, inputs("seen"), "first")
        current = marker.read_bytes()
        self.assertNotEqual(current, earlier)
        history.create(self.root / "another", self.root / "other.db")
        for content in (earlier, (self.root / "other.db.latest").read_bytes(), b"", None):
            with self.subTest(case="missing" if content is None else len(content)):
                if content is None:
                    marker.unlink()
                else:
                    marker.write_bytes(content)
                with self.assertRaises(e.Unavailable):
                    history.create(self.reg, self.copy)
                with self.assertRaises(e.Unavailable):
                    self.check(self.b, inputs("other", start=48), "new")
                self.assertEqual(marker.read_bytes() if marker.exists() else None, content)
        marker.write_bytes(current)
        self.assertEqual(self.check(self.b, inputs("seen")), "repeated")
        self.assertEqual(self.check(self.b, inputs("new", start=48), "new"), "fresh")

    def test_external_marker_survives_a_whole_workspace_restore(self):
        retained = self.root / "separate" / "last commit.db"
        retained.parent.mkdir()
        workspace = self.root / "workspace"
        workspace.mkdir()
        active, witness = workspace / "active", workspace / "authority"
        history.create(active, witness, latest=retained)
        home = workspace / "record"
        home.mkdir()
        history.join(active, witness, home)
        prior = self.root / "restored"
        shutil.copytree(workspace, prior)
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(active), JARVIS_EXPOSURE_AUTHORITY=str(witness)):
            self.check(home, inputs("seen"), "first")
        with self.assertRaisesRegex(e.Unavailable, "rollback"):
            history.status(prior / active.name, prior / witness.name)
        current = retained.read_bytes()
        self.assertEqual(history.status(active, witness)["registered_looks"], 1)
        self.assertEqual(retained.read_bytes(), current)
        self.assertFalse((workspace / "authority.latest").exists())
        with self.assertRaises(e.Unavailable):
            history.create(active, witness, latest=self.root / "other")
        self.assertFalse((self.root / "other").exists())

    def snapshot(self):
        pair = ((self.reg, self.root / "old-register"), (self.copy, self.root / "old-witness"),
                (self.root / "authority.db.latest", self.root / "old-marker"))
        for current, prior in pair:
            shutil.copyfile(current, prior)
        return pair

    def stale_pair(self, pair):
        for current, prior in pair:
            current.rename(current.with_suffix(".current"))
            shutil.copyfile(prior, current)
        with self.journal(self.b) as db:
            with self.assertRaisesRegex(e.Unavailable, "rollback"):
                e.compared(db, "probe", e._keys(inputs("earlier")))
        with self.assertRaisesRegex(e.Unavailable, "rollback"):
            self.check(self.b, inputs("earlier"), "unearned")
        for current, _ in pair:
            current.rename(current.with_suffix(".stale"))
            current.with_suffix(".current").rename(current)
        self.assertEqual(self.check(self.b, inputs("earlier")), "repeated")
        self.assertEqual(self.check(self.b, inputs("new", amounts=["9"])), "fresh")

    def test_other_journal_knows_a_matched_pair_is_stale_before_or_after_freeze(self):
        self.managed()
        pair = self.snapshot()
        self.check(self.a, inputs("earlier"), "observed")
        self.stale_pair(pair)

    def test_a_new_participant_cannot_disappear_by_restoring_both_central_files(self):
        history.create(self.reg, self.copy)
        history.join(self.reg, self.copy, self.b)
        pair = self.snapshot()
        history.join(self.reg, self.copy, self.a)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))
        self.check(self.a, inputs("earlier"), "observed")
        self.stale_pair(pair)

    def test_rollback_of_both_central_files_and_writing_member_still_meets_a_peer(self):
        self.managed()
        pair = self.snapshot()
        position = self.a / history.MEMBER_FILE
        saved = self.root / "prior-position"
        shutil.copyfile(position, saved)
        self.check(self.a, inputs("earlier"), "observed")
        self.stale_pair((*pair, (position, saved)))

    def test_an_existing_journal_remembers_a_later_enrollment_even_after_its_position_is_restored(self):
        history.create(self.reg, self.copy)
        history.join(self.reg, self.copy, self.b)
        pair = self.snapshot()
        position = self.b / history.MEMBER_FILE
        saved = self.root / "prior-position"
        shutil.copyfile(position, saved)
        history.join(self.reg, self.copy, self.a)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))
        self.check(self.a, inputs("earlier"), "observed")
        self.stale_pair((*pair, (position, saved)))

    def test_an_existing_journal_remembers_a_merged_register_even_after_its_position_is_restored(self):
        former = self.root / "original.db"
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(former)):
            self.check(self.a, inputs("earlier"), "observed")
        history.create(self.reg, self.copy)
        history.join(self.reg, self.copy, self.b)
        pair = self.snapshot()
        position = self.b / history.MEMBER_FILE
        saved = self.root / "prior-position"
        shutil.copyfile(position, saved)
        history.merge(self.reg, self.copy, former)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))
        self.stale_pair((*pair, (position, saved)))

    def test_matching_rollback_with_no_surviving_stamp_is_outside_local_knowledge(self):
        self.managed()
        prior = self.root / "original"
        prior.mkdir()
        for target in (self.a, self.b):
            shutil.copytree(target, prior / target.name)
        for central in (self.reg, self.copy, self.root / "authority.db.latest"):
            shutil.copyfile(central, prior / central.name)
        self.check(self.a, inputs("earlier"), "observed")
        current = history.audit(self.reg, self.copy, [self.a, self.b])["commit_id"]
        self.assertEqual(history.audit(self.reg, self.copy, [self.a, self.b], expected_commit=current)["commit_id"], current)
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(prior / self.reg.name),
                        JARVIS_EXPOSURE_AUTHORITY=str(prior / self.copy.name)):
            self.assertEqual(history.status(prior / self.reg.name, prior / self.copy.name)["registered_looks"], 0)
            with self.assertRaisesRegex(e.Unavailable, "independently recorded commit"):
                history.audit(prior / self.reg.name, prior / self.copy.name, [prior / "a", prior / "b"], expected_commit=current)
        self.assertEqual(self.check(self.b, inputs("earlier")), "repeated")

    def test_after_rollback_a_peer_checks_the_surviving_journal_receipt_before_preview(self):
        self.managed()
        paths = [self.reg, self.copy, self.root / "authority.db.latest",
                 self.a / history.MEMBER_FILE, self.b / history.MEMBER_FILE]
        before = [path.read_bytes() for path in paths]
        self.assertEqual(self.check(self.a, inputs("seen"), "observed"), "fresh")
        current = [path.read_bytes() for path in paths]
        self.assertEqual(self.check(self.b, inputs("other", start=42)), "fresh")
        for path, data in zip(paths, before):
            path.write_bytes(data)
        with self.journal(self.b) as db:
            with self.assertRaisesRegex(e.Unavailable, "missing from"):
                e.compared(db, "probe", e._keys(inputs("seen")))
        with self.assertRaisesRegex(e.Unavailable, "missing from"):
            self.check(self.b, inputs("seen"), "another")
        self.assertEqual([p.read_bytes() for p in paths], before)
        for path, data in zip(paths, current):
            path.write_bytes(data)
        self.assertEqual(self.check(self.b, inputs("seen")), "repeated")
        self.assertEqual(self.check(self.b, inputs("other", start=42)), "fresh")

    def test_rejected_recovery_leaves_no_output_or_residue_and_can_retry(self):
        self.managed()
        witness = self.copy.read_bytes()
        self.check(self.a, inputs("one"), "first")
        current = self.copy.read_bytes()
        self.copy.write_bytes(witness)
        output = self.root / "recovered.db"
        names = set(self.root.iterdir())
        with self.assertRaisesRegex(e.Unavailable, "rollback"):
            history.restore(self.copy, output)
        self.assertEqual(set(self.root.iterdir()), names)
        self.copy.write_bytes(current)
        self.assertEqual(history.restore(self.copy, output)["registered_looks"], 1)
        saved = output.read_bytes()
        with self.assertRaises(e.Unavailable):
            history.restore(self.copy, output)
        self.assertEqual(output.read_bytes(), saved)

    def test_peer_connection_is_restricted_to_two_receipt_tables(self):
        self.managed()
        self.check(self.a, inputs("one"), "first")
        with closing(sqlite3.connect(self.a / "journal.sqlite3")) as peer:
            peer.set_authorizer(history._metadata_only)
            self.assertEqual(len(peer.execute("SELECT authority,participant FROM exposure_binding").fetchall()), 1)
            links = peer.execute("SELECT look,part FROM history_reservations").fetchall()
            self.assertEqual(len(links), 1)
            self.assertEqual([len(x) for x in links[0]], [64, 64])
            for sql in ("SELECT input FROM runs", "SELECT * FROM dataset_partitions", "DELETE FROM history_reservations"):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.DatabaseError):
                    peer.execute(sql)

    def test_failed_journal_receipt_stops_delivery_and_keeps_the_reservation(self):
        self.managed()
        with patch.object(history, "bind", side_effect=sqlite3.OperationalError("unwritable")):
            with self.assertRaisesRegex(e.Unavailable, "could not retain"):
                self.check(self.a, inputs("one"), "first")
        self.assertEqual(self.check(self.b, inputs("one")), "repeated")
        self.assertEqual(history.status(self.reg, self.copy)["registered_looks"], 1)

    def test_retry_of_a_search_finishes_the_journal_receipt_without_an_extra_look(self):
        self.managed()
        with self.journal(self.a) as db:
            def reserve():
                e.record_search(db, "one", "index", *inputs("one")["observations"], {})
            with patch.object(history, "bind", side_effect=sqlite3.OperationalError("unwritable")):
                with self.assertRaisesRegex(e.Unavailable, "could not retain"):
                    reserve()
            self.assertEqual(db.db.execute("SELECT count(*) FROM history_reservations").fetchone()[0], 0)
            reserve()
            reserve()
            links = db.db.execute("SELECT look,part FROM history_reservations").fetchall()
            with closing(sqlite3.connect(self.reg)) as register:
                self.assertEqual(list(map(tuple, links)), register.execute("SELECT look,part FROM looks").fetchall())
        self.assertEqual(history.status(self.reg, self.copy)["registered_looks"], 1)

    def test_a_merge_cannot_disappear_by_restoring_both_central_files(self):
        former = self.root / "former.db"
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(former)):
            self.check(self.a, inputs("earlier"), "observed")
        history.create(self.reg, self.copy)
        history.join(self.reg, self.copy, self.b)
        pair = self.snapshot()
        history.merge(self.reg, self.copy, former)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))
        self.stale_pair(pair)

    def test_renamed_member_can_be_rejoined_without_issuing_a_new_identity(self):
        self.managed()
        self.check(self.a, inputs("earlier"), "observed")
        before = history.status(self.reg, self.copy)
        moved = self.a.rename(self.root / "renamed")
        with self.assertRaisesRegex(e.Unavailable, "Reconnect"):
            self.check(self.b, inputs("earlier"))
        self.assertEqual(history.join(self.reg, self.copy, moved), before)
        self.assertEqual(self.check(self.b, inputs("earlier")), "repeated")
        copied = self.root / "distinct"
        shutil.copytree(moved, copied)
        with self.assertRaisesRegex(e.Unavailable, "same enrollment"):
            self.check(copied, inputs("different"))
        self.assertEqual(history.status(self.reg, self.copy), before)

    def test_missing_or_mistaken_member_receipt_never_opens_the_holdout(self):
        self.managed()
        path = self.a / history.MEMBER_FILE
        saved = path.rename(self.root / "saved-receipt")
        for attempt in range(2):
            if attempt:
                shutil.copyfile(self.b / history.MEMBER_FILE, path)
            with self.assertRaises(e.Unavailable):
                self.check(self.b, inputs("earlier"), "unearned")
        shutil.copyfile(saved, path)
        self.assertEqual(self.check(self.b, inputs("earlier")), "fresh")
        self.assertEqual(history.status(self.reg, self.copy)["registered_looks"], 0)

    def test_interrupted_enrollment_holds_the_preexisting_receipt_and_two_central_files_together(self):
        history.create(self.reg, self.copy)
        history.join(self.reg, self.copy, self.a)
        before = history.status(self.reg, self.copy)
        receipt = (self.a / history.MEMBER_FILE).read_bytes()
        advance = history._advance_position
        def interrupted(*args):
            advance(*args)
            if args[-1] == "coordinator":
                raise RuntimeError("interrupted enrollment")
        with patch.object(history, "_advance_position", interrupted), self.assertRaisesRegex(RuntimeError, "interrupted"):
            history.join(self.reg, self.copy, self.b)
        self.assertEqual(receipt, (self.a / history.MEMBER_FILE).read_bytes())
        self.assertEqual(history.status(self.reg, self.copy), before)
        self.assertEqual(history.join(self.reg, self.copy, self.b)["folders"], 2)

    def test_warm_client_rechecks_an_edited_witness_even_with_a_restored_file_date(self):
        self.managed()
        self.check(self.a, inputs("one"), "one")
        self.assertEqual(self.check(self.a, inputs("one")), "repeated")
        before = self.copy.stat()
        with closing(sqlite3.connect(self.copy)) as c, c:
            c.execute("DROP TRIGGER seen_update")
            c.execute("UPDATE seen SET digest=? WHERE digest=(SELECT min(digest) FROM seen)", (digest("different"),))
        os.utime(self.copy, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(e.Unavailable, "checkpoint"):
            self.check(self.a, inputs("new"))

    def test_receipt_is_append_only_across_register_import_and_reads_do_not_write(self):
        own = self.a / e.FILE
        proof = digest("facts")
        with self.journal(self.a) as db:
            self.assertEqual(e.accounting(db, "one")[0], "unregistered")
            self.assertEqual(e.attestation(db, "one", proof), "missing")
            self.assertFalse(own.exists())
            e.check(db, "old", "training", inputs("one"), look="one")
            self.assertEqual(e.attest(db, "one", proof), "matched")
            self.assertEqual(e.attest(db, "one", digest("edited")), "changed")
            self.assertEqual(e.attestation(db, "one", proof), "matched")
        os.environ["JARVIS_EXPOSURE_FILE"] = str(self.reg)
        self.assertTrue(e.add_earlier(self.a)["complete"])
        with self.journal(self.a) as db:
            self.assertEqual(e.attestation(db, "one", proof), "matched")
            self.assertEqual(e.accounting(db, "one")[0], "registered")

    def test_unenrolled_journal_cannot_make_a_first_look_in_the_managed_register(self):
        self.managed()
        self.assertEqual(history.status(self.reg, self.copy)["folders"], 2)
        with self.assertRaisesRegex(e.Unavailable, "join"):
            self.check(self.root / "other", inputs("x"), "first")
        self.assertEqual(self.check(self.a, inputs("x"), "first"), "fresh")
        self.assertEqual(self.check(self.b, inputs("x")), "repeated")
        self.assertEqual(self.check(self.b, inputs("y", amounts=["9"])), "fresh")
        first = history.status(self.reg, self.copy)
        self.assertEqual(first, history.join(self.reg, self.copy, self.a))

    def test_old_writer_and_wrong_authority_are_refused(self):
        self.managed()
        with closing(sqlite3.connect(self.a / "journal.sqlite3")) as old:
            with self.assertRaisesRegex(sqlite3.Error, "jarvis_history_writer"):
                old.execute("INSERT INTO runs VALUES ('old','p','study','n',NULL,'running','{}',NULL,'{}')")
        wrong, witness = self.root / "other.db", self.root / "other-copy.db"
        history.create(wrong, witness)
        for selected in ({history.ENV: str(witness)}, {"JARVIS_EXPOSURE_FILE": str(wrong), history.ENV: str(witness)}, {history.ENV: ""}):
            with self.subTest(selected=selected), patch.dict(os.environ, selected):
                with self.assertRaises(e.Unavailable):
                    self.check(self.a, inputs("new"), "first")
        self.assertEqual(history.status(self.reg, self.copy)["registered_looks"], 0)

    def test_a_moved_folder_and_register_are_recognized_without_binding_paths(self):
        self.managed()
        self.check(self.a, inputs("one"), "one")
        folder = self.a.rename(self.root / "renamed")
        self.reg = self.reg.rename(self.root / "renamed.db")
        os.environ["JARVIS_EXPOSURE_FILE"] = str(self.reg)
        self.assertEqual(self.check(folder, inputs("one")), "repeated")

    def test_merge_retires_the_writer_and_carries_identifiers_and_receipts(self):
        source = self.root / "former.db"
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(source)):
            self.check(self.a, inputs("earlier"), "earlier")
            with self.journal(self.a) as db:
                self.assertEqual(e.attest(db, "earlier", digest("original")), "matched")
        history.create(self.reg, self.copy)
        history.join(self.reg, self.copy, self.b)
        with self.assertRaisesRegex(e.Unavailable, "Merge the previous"):
            history.join(self.reg, self.copy, self.a)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))
        self.assertEqual(self.check(self.b, inputs("earlier")), "fresh")
        first = history.merge(self.reg, self.copy, source)
        self.assertEqual(first, history.merge(self.reg, self.copy, source))
        history.join(self.reg, self.copy, self.a)
        self.assertEqual(self.check(self.b, inputs("earlier")), "repeated")
        with self.journal(self.a) as db:
            self.assertEqual(e.attestation(db, "earlier", digest("original")), "matched")
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(source), JARVIS_EXPOSURE_AUTHORITY=""):
            with self.assertRaises(e.Unavailable):
                self.check(self.root / "older", inputs("new"), "bad")

    def test_merge_rejects_a_history_that_disagrees_about_the_same_look(self):
        old = self.root / "old.db"
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(old)):
            self.check(self.root / "old-writer", inputs("different"), "same-id")
        self.managed()
        self.check(self.a, inputs("first"), "same-id")
        before = history.status(self.reg, self.copy)
        with self.assertRaisesRegex(e.Unavailable, "conflicting"):
            history.merge(self.reg, self.copy, old)
        self.assertEqual(history.status(self.reg, self.copy), before)
        with closing(sqlite3.connect(old)) as c:
            self.assertEqual(e._format(c), e.PROFIT_FORMAT)

    def test_detect_joint_restore_and_recover_without_losing_a_newer_look(self):
        self.managed()
        prior = self.root / "before"
        shutil.copytree(self.a, prior)
        saved = self.root / "saved-register"
        shutil.copyfile(self.reg, saved)
        with self.journal(self.a) as db:
            with db.db:
                db.db.execute("INSERT INTO runs VALUES ('observed','x','study','x',NULL,'running',?,NULL,'{}')", (encode({"arguments":{}}),))
            e.check(db, "name", "holdout", inputs("shared"), look="observed")
            self.assertEqual(e.attest(db, "observed", digest("facts")), "matched")
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(saved)):
            with self.assertRaisesRegex(e.Unavailable, "rollback"):
                self.check(prior, inputs("shared"), "second")
        current = self.root / "recovered.db"
        self.assertEqual(history.restore(self.copy, current)["registered_looks"], 1)
        with self.assertRaises(e.Unavailable):
            history.restore(self.copy, current)
        with patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(current)):
            with self.assertRaisesRegex(e.Unavailable, "lacks studies"):
                self.check(prior, inputs("new"))
            self.assertEqual(self.check(self.a, inputs("shared")), "repeated")
            self.assertEqual(self.check(self.b, inputs("shared")), "repeated")
            with self.journal(self.b) as db:
                self.assertEqual(e.attestation(db, "observed", digest("facts")), "matched")

    def test_interrupted_creation_join_and_append_are_retriable(self):
        copy = history.replicate
        def crash(*a, **kw):
            copy(*a, **kw)
            raise RuntimeError("before commit")
        for action in (history.create, history.join):
            args = [self.reg, self.copy] + ([self.a] if action == history.join else [])
            with patch.object(history, "replicate", crash), self.assertRaisesRegex(RuntimeError, "before commit"):
                action(*args)
            action(*args)
        os.environ.update(JARVIS_EXPOSURE_FILE=str(self.reg), JARVIS_EXPOSURE_AUTHORITY=str(self.copy))
        with patch.object(history, "replicate", crash), self.assertRaisesRegex(RuntimeError, "before commit"):
            self.check(self.a, inputs("x"), "x")
        self.assertEqual(self.check(self.a, inputs("x"), "x"), "fresh")
        self.assertEqual(history.status(self.reg, self.copy)["registered_looks"], 1)

    def test_join_copies_the_local_register_once(self):
        self.check(self.a, inputs("one"), "one")
        self.managed()
        self.assertEqual(self.check(self.a, inputs("one")), "repeated")
        self.assertEqual(self.check(self.b, inputs("one")), "repeated")
        self.assertEqual(history.join(self.reg, self.copy, self.a)["registered_looks"], 1)


class ManagedStudy(JournalCase):
    def test_an_import_reopens_the_question_of_independence_but_a_later_repeat_does_not(self):
        from kit import interpretations
        self.real("first", known())
        active, witness = self.share_register(), self.root / "proof.db"
        result = self.desk.holdout("first")
        identifier = result["run_id"]
        self.assertEqual(self.desk.validate(result), "validated")
        db = Journal.reader(self.desk.state)
        with closing(db.db):
            rows = db.get(identifier)["input"]["rows"]
        part = {"observations": (rows, "date")}
        later = Journal(self.root / "later")
        with closing(later.db):
            used = e.check(later, "copy", "holdout", part, look="later")
            self.assertEqual(used["holdout_freshness"], "repeated")
        self.assertEqual(self.desk.do("show", run=identifier)["grade"]["grade"], "confirmed")
        prior = self.root / "previous.db"
        earlier = Journal(self.root / "earlier")
        with closing(earlier.db), patch.dict(os.environ, JARVIS_EXPOSURE_FILE=str(prior)):
            e.check(earlier, "other", "training", part, look="previous")
        history.create(active, witness)
        history.join(active, witness, self.desk.state)
        os.environ[history.ENV] = str(witness)
        self.assertEqual(self.desk.do("show", run=identifier)["grade"]["grade"], "confirmed")
        history.merge(active, witness, prior)
        record = self.desk.state / "interpretations.sqlite3"
        before = record.read_bytes()
        read = self.desk.do("show", run=identifier)
        self.assertEqual((read["grade"]["grade"], freshness(read)), ("exploratory", "repeated"))
        self.assertFalse(read["grade"].get("answer", {}).get("clear"))
        finding, = outcomes.findings(self.desk.state, run_id=identifier)
        self.assertNotEqual(finding["evidence_status"], "verified")
        effective, = interpretations.resolved_findings(self.desk.state, run_id=identifier)
        self.assertEqual(effective[0]["conclusion"], "inconclusive")
        self.assertEqual(record.read_bytes(), before)

    def test_complete_operator_check_finds_newer_journal_when_all_shared_receipts_are_restored(self):
        self.enterContext(patch.dict(os.environ))
        self.real("first", known())
        active, witness = self.share_register(), self.root / "witness.db"
        other = self.root / "peer"
        other.mkdir()
        folders = [self.desk.state, other]
        history.create(active, witness)
        for folder in folders:
            folder.mkdir(exist_ok=True)
            history.join(active, witness, folder)
        os.environ[history.ENV] = str(witness)
        files = [active, witness, self.root / "witness.db.latest", *(folder / history.MEMBER_FILE for folder in folders)]
        old = [p.read_bytes() for p in files]
        self.desk.holdout("first")
        current = [p.read_bytes() for p in files]
        self.assertEqual(history.audit(active, witness, folders)["journals_checked"], 2)
        with self.assertRaisesRegex(e.Unavailable, "exactly once"):
            history.audit(active, witness, [other])
        with self.assertRaisesRegex(e.Unavailable, "exactly once"):
            history.audit(active, witness, [other, other])
        for p, content in zip(files, old):
            p.write_bytes(content)
        # The enrolled journal keeps a minimal receipt even if every external position rolled back.
        with self.assertRaisesRegex(e.Unavailable, "missing from"):
            history.status(active, witness)
        with self.assertRaisesRegex(e.Unavailable, "missing from"):
            history.audit(active, witness, [other, self.desk.state])
        for p, content in zip(files, current):
            p.write_bytes(content)
        self.assertEqual(history.audit(active, witness, folders)["registered_looks"], 2)
        self.assertEqual([p.read_bytes() for p in files], current)

    def test_whole_study_with_independent_receipts_and_later_restoration(self):
        self.enterContext(patch.dict(os.environ))
        self.real("first", known())
        active, witness = self.share_register(), self.root / "proof.db"
        self.desk.state.mkdir(exist_ok=True)
        history.create(active, witness)
        history.join(active, witness, self.desk.state)
        os.environ[history.ENV] = str(witness)
        result = self.desk.holdout("first")
        self.assertEqual(freshness(result), "fresh")
        self.assertEqual(self.desk.validate(result), "validated")
        summary = history.status(active, witness)
        self.assertEqual((summary["registered_looks"], summary["receipts"]), (2, 2))
        restored = self.root / "restored.db"
        self.assertEqual(history.restore(witness, restored), summary)
        os.environ["JARVIS_EXPOSURE_FILE"] = str(restored)
        db = Journal.reader(self.desk.state)
        self.addCleanup(db.db.close)
        self.assertEqual(e.accounting(db, result["run_id"])[0], "registered")
        self.assertTrue(outcomes._original(db, db.get(result["run_id"]), independent=True))
        self.assertEqual(self.desk.do("show", run=result["run_id"])["output"]["mean_excess_change"], result["output"]["mean_excess_change"])

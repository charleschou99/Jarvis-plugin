"""The warm verification cache must never change an answer, and never bless changed evidence.

Every test compares the answer a warm process gives with the answer given with the
cache switched off (JARVIS_VERIFY_CACHE=0) or by a fresh process, after a tamper that
happens between two reads in the same process.
"""
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from tests.cache_journal_fixture import QUERY, build_journal, read_all
from daily import service
from kit import interpretations, outcomes, profiles, retrieval, study
from kit.store import encode

from kit import warm

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

needs_cache = unittest.skipUnless(hasattr(sqlite3.Connection, "serialize"), "SQLite snapshot API unavailable")


def clear_caches():
    warm.clear()


ROOT = Path(__file__).resolve().parents[1]


def plain(value):
    """Canonical JSON text, so equality is byte-for-byte equality of the full answer."""
    return encode(value)


@contextmanager
def cache_off():
    with patch.dict(os.environ, {"JARVIS_VERIFY_CACHE": "0"}):
        yield


def answer(state):
    return read_all(state, uuid.uuid4().hex)


def reference(state):
    """The unoptimized answer: the same code with every cache switched off."""
    with cache_off():
        return answer(state)


def fresh_process(state):
    env = {**os.environ, "JARVIS_STATE_DIR": str(state), "PYTHONUTF8": "1", "JARVIS_VERIFY_CACHE": "1"}
    done = subprocess.run([sys.executable, "-B", "-m", "tests.cache_probe"], cwd=ROOT, env=env,
                          capture_output=True, text=True, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


def statuses(state):
    return {item["run_id"]: item["evidence_status"] for item in outcomes.findings(state)}


def edit_journal(state, sql, params=()):
    conn = sqlite3.connect(Path(state) / "journal.sqlite3")
    try:
        with conn:
            conn.execute(sql, params)
    finally:
        conn.close()


def column(state, sql, params=()):
    conn = sqlite3.connect(Path(state) / "journal.sqlite3")
    try:
        row = conn.execute(sql, params).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


class Fixture(unittest.TestCase):
    """One synthetic journal with several studies, copied for each test."""

    template = None

    @classmethod
    def setUpClass(cls):
        cls._temp = tempfile.TemporaryDirectory()
        cls.template = Path(cls._temp.name) / "template"
        cls.info = build_journal(cls.template, 4)

    @classmethod
    def tearDownClass(cls):
        cls._temp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        shutil.copytree(self.template, self.state)
        # A fake checkout root holds a private copy of the recipes, so a test can edit a
        # recipe without touching the real one.
        self.root = Path(self.temp.name) / "checkout"
        shutil.copytree(ROOT / "recipes", self.root / "recipes")
        for patcher in (patch.object(outcomes, "__file__", str(self.root / "kit" / "outcomes.py")),
                        patch.object(study, "ROOT", self.root)):
            patcher.start()
            self.addCleanup(patcher.stop)
        clear_caches()
        self.addCleanup(clear_caches)
        self.runs = list(self.info["runs"])

    def warm_up(self):
        for _ in range(2):
            answer(self.state)

    def assert_matches_reference(self, label):
        got = answer(self.state)
        expected = reference(self.state)
        # daily has no fixed briefing id; its items are what matters and they are in `got`.
        self.assertEqual(plain(got), plain(expected), label)
        return got


def tampers(state, root, runs, rng):
    """Named tamper operations. Each returns a label; each changes stored evidence."""
    run = rng.choice(runs)
    order = column(state, "SELECT parent FROM runs WHERE id=?", (run,))
    approval = column(state, "SELECT parent FROM runs WHERE id=?", (order,))
    draft = column(state, "SELECT parent FROM runs WHERE id=?", (approval,))
    partition = column(state, "SELECT id FROM dataset_partitions ORDER BY id LIMIT 1")
    profile_dir = rng.choice(sorted((Path(state) / "profiles").iterdir()))

    def output():
        value = json.loads(column(state, "SELECT output FROM runs WHERE id=?", (run,)))
        value["n"] = value["n"] + 1
        edit_journal(state, "UPDATE runs SET output=? WHERE id=?", (json.dumps(value), run))

    def input_rows():
        value = json.loads(column(state, "SELECT input FROM runs WHERE id=?", (run,)))
        value["rows"][0]["iv_after" if "iv_after" in value["rows"][0] else next(iter(value["rows"][0]))] = "9.99"
        edit_journal(state, "UPDATE runs SET input=? WHERE id=?", (json.dumps(value), run))

    def recipe():
        path = root / "recipes" / "paired_event_change.py"
        path.write_bytes(path.read_bytes() + b"\n# edited after the studies were saved\n")

    def delete_run():
        edit_journal(state, "DELETE FROM events WHERE run_id=?", (run,))
        edit_journal(state, "DELETE FROM runs WHERE id=?", (run,))

    def delete_order():
        edit_journal(state, "DELETE FROM runs WHERE id=?", (order,))

    def approval_record():
        value = json.loads(column(state, "SELECT output FROM runs WHERE id=?", (approval,)))
        value["reviewer"] = "Someone else"
        edit_journal(state, "UPDATE runs SET output=? WHERE id=?", (json.dumps(value), approval))

    def draft_brief():
        value = json.loads(column(state, "SELECT output FROM runs WHERE id=?", (draft,)))
        value["brief"]["question"] = value["brief"]["question"] + " (edited)"
        edit_journal(state, "UPDATE runs SET output=? WHERE id=?", (json.dumps(value), draft))

    def profile_text():
        path = max(profile_dir.glob("*.json"))
        value = json.loads(path.read_text(encoding="utf-8"))
        value["research"]["question"] = value["research"]["question"] + " (edited)"
        path.write_text(json.dumps(value), encoding="utf-8")

    def profile_whitespace():
        path = max(profile_dir.glob("*.json"))
        path.write_text(path.read_text(encoding="utf-8") + "\n\n", encoding="utf-8")

    def profile_deleted():
        shutil.rmtree(profile_dir)

    def index_snapshot():
        edit_journal(state, "UPDATE outcome_index SET snapshot=? WHERE run_id=?", ("{}", run))

    def receipt_deleted():
        edit_journal(state, "DELETE FROM outcome_receipts WHERE run_id=?", (run,))

    def partition_rows():
        edit_journal(state, "UPDATE dataset_partitions SET rows=? WHERE id=?", ("[]", partition))

    def split_record():
        edit_journal(state, "UPDATE dataset_splits SET record=replace(record, 'chronological', 'tampered')")

    def eval_deleted():
        edit_journal(state, "DELETE FROM events WHERE run_id=? AND kind='eval'", (run,))

    def tamper_then_rebuild():
        output()
        outcomes.rebuild(state)

    return {f.__name__: f for f in (
        output, input_rows, recipe, delete_run, delete_order, approval_record, draft_brief, profile_text,
        profile_whitespace, profile_deleted, index_snapshot, receipt_deleted, partition_rows, split_record,
        eval_deleted, tamper_then_rebuild)}


class EquivalenceAndTamper(Fixture):
    def test_the_first_and_warm_answers_equal_the_unoptimized_answer(self):
        expected = reference(self.state)
        for label in ("cold", "warm", "warm again"):
            self.assertEqual(plain(answer(self.state)), plain(expected), label)
        self.assertEqual(plain(answer(self.state)), plain(fresh_process(self.state)))
        self.assertTrue(all(status == "verified" for status in statuses(self.state).values()))

    @needs_cache
    def test_warm_reads_are_served_from_the_cache_and_a_change_is_not(self):
        self.warm_up()
        with patch.object(outcomes, "_recompute_verdict", wraps=outcomes._recompute_verdict) as verified:
            returned = outcomes.findings(self.state)
            self.assertEqual(verified.call_count, 0)
            returned[0]["result"].clear()
            self.assertTrue(outcomes.findings(self.state)[0]["result"])
            edit_journal(self.state, "UPDATE outcome_index SET snapshot=? WHERE run_id=?", ("{}", self.runs[0]))
            changed = {item["run_id"]: item for item in outcomes.findings(self.state)}
            self.assertEqual(verified.call_count, len(self.runs))
        self.assertEqual(changed[self.runs[0]]["evidence_status"], "mismatch")
        self.assertEqual([changed[r]["evidence_status"] for r in self.runs[1:]], ["verified"] * 3)

    def test_each_tamper_is_reported_on_the_very_next_warm_read(self):
        names = sorted(tampers(self.state, self.root, self.runs, random.Random(0)))
        self.assertGreaterEqual(len(names), 15)
        for name in names:
            with self.subTest(tamper=name):
                shutil.rmtree(self.state)
                shutil.copytree(self.template, self.state)
                shutil.rmtree(self.root / "recipes")
                shutil.copytree(ROOT / "recipes", self.root / "recipes")
                self.warm_up()
                before = answer(self.state)
                tampers(self.state, self.root, self.runs, random.Random(0))[name]()
                after = self.assert_matches_reference(name)
                if name == "profile_whitespace":
                    continue  # the saved idea is unchanged in meaning; only the bytes differ
                self.assertNotEqual(plain(after), plain(before), name)
                if not name.startswith("profile"):
                    self.assertNotEqual(plain(after["findings"]), plain(before["findings"]), name)

    def test_tampered_evidence_is_never_reported_verified_after_warming(self):
        self.warm_up()
        edit_journal(self.state, "UPDATE runs SET output=? WHERE id=?", ("{}", self.runs[1]))
        found = {item["run_id"]: item for item in interpretations.recall(self.state)["findings"]}
        self.assertEqual(found[self.runs[1]]["evidence_status"], "mismatch")
        self.assertIsNone(found[self.runs[1]]["result"])
        self.assertEqual(found[self.runs[0]]["evidence_status"], "verified")
        hits = retrieval.search(self.state, query=QUERY)
        self.assertNotIn("9.99", plain(hits))

    def test_the_answer_survives_the_tamper_being_undone(self):
        self.warm_up()
        clean = plain(answer(self.state))
        backup = Path(self.temp.name) / "backup.sqlite3"
        shutil.copyfile(self.state / "journal.sqlite3", backup)
        edit_journal(self.state, "UPDATE runs SET output=? WHERE id=?", ("{}", self.runs[0]))
        self.assertNotEqual(plain(answer(self.state)), clean)
        shutil.copyfile(backup, self.state / "journal.sqlite3")
        self.assertEqual(plain(answer(self.state)), clean)

    def test_tamper_matches_a_fresh_process(self):
        self.warm_up()
        for name in ("output", "input_rows", "delete_run", "profile_text", "partition_rows", "approval_record"):
            with self.subTest(tamper=name):
                tampers(self.state, self.root, self.runs, random.Random(1))[name]()
                self.assertEqual(plain(answer(self.state)), plain(fresh_process(self.state)))
                shutil.rmtree(self.state)
                shutil.copytree(self.template, self.state)
                self.warm_up()

    def test_deleting_the_cache_changes_only_speed(self):
        self.warm_up()
        tampers(self.state, self.root, self.runs, random.Random(2))["input_rows"]()
        warmed = plain(answer(self.state))
        clear_caches()
        self.assertEqual(plain(answer(self.state)), warmed)
        self.assertEqual(plain(reference(self.state)), warmed)

    def test_secrets_masked_by_clean_are_part_of_the_proof(self):
        from kit.store import settings
        self.warm_up()
        before = plain(answer(self.state))
        token = settings.set({"TEST_API_KEY": "0.0"})  # masks any text containing 0.0
        try:
            masked = plain(answer(self.state))
            with cache_off():
                self.assertEqual(masked, plain(answer(self.state)))
        finally:
            settings.reset(token)
        self.assertEqual(plain(answer(self.state)), before)


class FailedStudies(Fixture):
    """A study that failed is history, not a reason to verify every other study again."""

    def setUp(self):
        super().setUp()
        from kit.engine import operate
        # It fails honestly: the dataset it names is not registered.
        failed = operate(self.state, "study", trace="off", bundled_only=True, parent=self.info["order"],
                         dataset_id="no-such-dataset")
        self.assertEqual(failed["status"], "failed")
        self.failed = failed["run_id"]

    def recomputations(self):
        with patch.object(outcomes, "_recompute_verdict", wraps=outcomes._recompute_verdict) as verified:
            found = {item["run_id"]: item for item in outcomes.findings(self.state)}
        return verified.call_count, found

    @needs_cache
    def test_a_recorded_failure_does_not_stop_warm_reads(self):
        self.warm_up()
        count, found = self.recomputations()
        self.assertEqual(count, 0)
        self.assertEqual(found[self.failed]["status"], "failed")
        self.assertIsNone(found[self.failed]["result"])
        self.assertEqual([found[run]["evidence_status"] for run in self.runs], ["verified"] * len(self.runs))
        self.assert_matches_reference("warm with a failed study")
        self.assertEqual(plain(answer(self.state)), plain(fresh_process(self.state)))

    def test_a_change_beside_a_failure_is_reported_on_the_next_warm_read(self):
        self.warm_up()
        edit_journal(self.state, "UPDATE runs SET output=? WHERE id=?", ("{}", self.runs[0]))
        after = self.assert_matches_reference("verified study changed beside a failed one")
        found = {item["run_id"]: item for item in after["findings"]}
        self.assertEqual(found[self.runs[0]]["evidence_status"], "mismatch")
        self.assertEqual(found[self.failed]["status"], "failed")

    def test_a_result_planted_in_the_failure_is_reported_on_the_next_warm_read(self):
        self.warm_up()
        planted = json.loads(column(self.state, "SELECT output FROM runs WHERE id=?", (self.runs[0],)))
        edit_journal(self.state, "UPDATE runs SET output=? WHERE id=?", (json.dumps(planted), self.failed))
        after = self.assert_matches_reference("result planted in a failed study")
        found = {item["run_id"]: item for item in after["findings"]}
        self.assertEqual(found[self.failed]["evidence_status"], "mismatch")
        self.assertIsNone(found[self.failed]["result"])

    @needs_cache
    def test_a_failure_with_missing_evidence_is_checked_again_every_time(self):
        edit_journal(self.state, "DELETE FROM events WHERE run_id=? AND kind='eval'", (self.failed,))
        self.warm_up()
        count, found = self.recomputations()
        self.assertNotEqual(found[self.failed]["evidence_status"], "verified")
        self.assertEqual(count, len(self.runs) + 1)
        self.assert_matches_reference("failed study without its check")


class ReadsStayReadOnly(Fixture):
    def tree(self):
        found = {}
        for path in sorted(self.state.rglob("*")):
            if path.is_file():
                found[str(path.relative_to(self.state))] = path.read_bytes()
        return found

    @needs_cache
    def test_reads_create_and_change_nothing_on_disk(self):
        before = self.tree()
        listing = sorted(str(p.relative_to(self.temp.name)) for p in Path(self.temp.name).rglob("*"))
        for _ in range(3):
            outcomes.findings(self.state)
            interpretations.recall(self.state)
            retrieval.search(self.state, query=QUERY)
        self.assertEqual(self.tree(), before)
        self.assertEqual(sorted(str(p.relative_to(self.temp.name)) for p in Path(self.temp.name).rglob("*")), listing)

    @needs_cache
    def test_a_journal_with_a_writer_in_progress_is_not_cached(self):
        self.warm_up()
        self.assertIsNotNone(warm.image(self.state / "journal.sqlite3"))
        (self.state / "journal.sqlite3-journal").write_bytes(b"pending")
        self.assertIsNone(warm.image(self.state / "journal.sqlite3"))
        (self.state / "journal.sqlite3-journal").unlink()
        raw = bytearray((self.state / "journal.sqlite3").read_bytes())
        raw[24:28] = b"\x00\x00\x00\x07"  # a half-finished commit: counter differs from "version valid for"
        (self.state / "journal.sqlite3").write_bytes(bytes(raw))
        self.assertIsNone(warm.image(self.state / "journal.sqlite3"))

    def test_concurrent_reads_never_share_mutable_results(self):
        from concurrent.futures import ThreadPoolExecutor
        expected = plain(outcomes.findings(self.state))

        def read_copy(i):
            if i % 4 == 0:
                warm.clear()
            rows = outcomes.findings(self.state)
            self.assertEqual(plain(rows), expected)
            rows[0]["result"].clear()

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(read_copy, range(20)))
        self.assertEqual(plain(outcomes.findings(self.state)), expected)

    def test_wal_updates_and_oversized_snapshots_use_the_uncached_reader(self):
        self.warm_up()
        path = self.state / "journal.sqlite3"
        with patch.object(warm, "_LIMIT_BYTES", 1):
            self.assertIsNone(warm.image(path))
            self.assert_matches_reference("oversized")
        writer = sqlite3.connect(path)
        try:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            with writer:
                writer.execute("UPDATE runs SET output='{}' WHERE id=?", (self.runs[0],))
            self.assertIsNone(warm.image(path))
            self.assertEqual(statuses(self.state)[self.runs[0]], "mismatch")
            self.assert_matches_reference("wal")
        finally:
            writer.close()

    def test_a_planted_cache_cannot_bless_a_tampered_journal(self):
        """The attack: edit the journal, then plant files that look like a matching verdict cache."""
        self.warm_up()
        clean = reference(self.state)["findings"]
        run = self.runs[0]
        value = json.loads(column(self.state, "SELECT output FROM runs WHERE id=?", (run,)))
        value["n"] += 1
        edit_journal(self.state, "UPDATE runs SET output=? WHERE id=?", (json.dumps(value), run))
        planted = {"verdicts": {item["run_id"]: item for item in clean}, "evidence": [item["evidence_sha256"] for item in clean]}
        for name in ("verify-cache.json", "verified.json", "outcome_cache.json", "cache.json", ".jarvis-cache", "journal.cache"):
            (self.state / name).write_text(json.dumps(planted), encoding="utf-8")
        shutil.copytree(self.state, Path(self.temp.name) / "mirror")
        edit_journal(self.state, "INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                     ("2000-01-01T00:00:00+00:00", run, "verified", json.dumps(planted)))
        found = {item["run_id"]: item for item in outcomes.findings(self.state)}
        self.assertEqual(found[run]["evidence_status"], "mismatch")
        self.assertIsNone(found[run]["result"])
        self.assertEqual(plain(answer(self.state)), plain(reference(self.state)))
        self.assertEqual(plain(answer(self.state)), plain(fresh_process(self.state)))

    def test_a_forged_matching_index_and_receipt_is_judged_like_the_unoptimized_path(self):
        self.warm_up()
        run = self.runs[2]
        value = json.loads(column(self.state, "SELECT output FROM runs WHERE id=?", (run,)))
        value["n"] += 1
        edit_journal(self.state, "UPDATE runs SET output=? WHERE id=?", (json.dumps(value), run))
        outcomes.rebuild(self.state)  # seals the index and receipt over the tampered output
        self.assertNotEqual({i["run_id"]: i["evidence_status"] for i in outcomes.findings(self.state)}[run], "verified")
        self.assertEqual(plain(answer(self.state)), plain(reference(self.state)))


class RandomizedTampering(Fixture):
    KINDS = None

    def test_seeded_random_sequences_match_the_unoptimized_path(self):
        for seed in (11, 23, 47):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                shutil.rmtree(self.state)
                shutil.copytree(self.template, self.state)
                shutil.rmtree(self.root / "recipes")
                shutil.copytree(ROOT / "recipes", self.root / "recipes")
                clear_caches()
                backups = []
                answer(self.state)
                for step in range(10):
                    action = rng.choice(["read", "read", "tamper", "tamper", "undo", "add_study"])
                    if action == "tamper":
                        backups.append((Path(self.temp.name) / f"b{seed}-{step}", ))
                        shutil.copytree(self.state, backups[-1][0])
                        recipes = Path(self.temp.name) / f"r{seed}-{step}"
                        shutil.copytree(self.root / "recipes", recipes)
                        backups[-1] += (recipes,)
                        runs = [i["run_id"] for i in outcomes.findings(self.state)] or self.runs
                        kinds = tampers(self.state, self.root, runs, rng)
                        name = rng.choice(sorted(kinds))
                        try:
                            kinds[name]()
                        except (TypeError, KeyError, ValueError, AttributeError, FileNotFoundError, StopIteration):
                            pass  # nothing left to tamper with after earlier deletions
                    elif action == "undo" and backups:
                        saved, recipes = backups.pop()
                        shutil.rmtree(self.state)
                        shutil.copytree(saved, self.state)
                        shutil.rmtree(self.root / "recipes")
                        shutil.copytree(recipes, self.root / "recipes")
                    elif action == "add_study":
                        from kit.engine import operate
                        try:
                            operate(self.state, "study", parent=self.info["order"], dataset_id="synthetic-equity-events",
                                    ledger_dataset_id="synthetic-ledger", marks_dataset_id="synthetic-marks",
                                    bundled_only=True)
                        except Exception:  # noqa: BLE001 - the journal may be too damaged to accept a study
                            pass
                    self.assertEqual(plain(answer(self.state)), plain(reference(self.state)), f"seed {seed} step {step} {action}")
                # The warm process and a fresh process agree on the final journal as well, unless
                # the recipe copy is what differs (a fresh process uses the real recipes).
                if (self.root / "recipes" / "paired_event_change.py").read_bytes() == (ROOT / "recipes" / "paired_event_change.py").read_bytes():
                    self.assertEqual(plain(answer(self.state)), plain(fresh_process(self.state)))


TEXT_QUERY = "synthetic variant"  # recall's free-text match: a substring of every saved question


def pause(state, profile_id, value="paused"):
    """Pausing and resuming write only daily.sqlite3: no journal, review or profile byte changes."""
    service.remember(state, operation_id=uuid.uuid4().hex, profile_id=profile_id, kind="priority",
                     key="priority", value=value)


def paused_view(state):
    """Every read path that depends on who is paused, as the server calls it."""
    def daily():
        return {"items": service.daily(state, operation_id=uuid.uuid4().hex)["items"]}

    def attempt(call):
        try:
            return call()
        except Exception as exc:  # noqa: BLE001 - the exact failure is what is compared
            return ["error", type(exc).__name__, str(exc)]

    return {"search": attempt(lambda: retrieval.search(state, query=QUERY)),
            "search with paused": attempt(lambda: retrieval.search(state, query=QUERY, include_paused=True)),
            "recall by question": attempt(lambda: interpretations.recall(state, query=TEXT_QUERY, include_paused=False)),
            "recall by profile": attempt(lambda: interpretations.recall(state)),
            "daily": attempt(daily)}


class PausedIdeas(Fixture):
    """Pausing changes only daily.sqlite3, so no journal digest moves: every answer must still follow it."""

    def assert_paused_view_matches_reference(self, label):
        got = paused_view(self.state)
        with cache_off():
            expected = paused_view(self.state)
        for name in got:
            self.assertEqual(plain(got[name]), plain(expected[name]), f"{label}: {name}")
        return got

    def settle(self, label):
        """Twice, so the second call is a memo hit when one is allowed; each must equal the cache-off answer."""
        first = self.assert_paused_view_matches_reference(label)
        self.assertEqual(plain(self.assert_paused_view_matches_reference(label + " again")), plain(first))
        return first

    def test_search_pause_search_resume_search_each_equals_the_unoptimized_answer(self):
        idea = self.info["profile_id"]
        before = self.settle("nothing paused")
        self.assertEqual(before["search"]["coverage"]["paused_left_out"], 0)
        self.assertEqual(before["search"]["paused_matches"], [])
        pause(self.state, idea)
        paused = self.settle("paused")
        search = paused["search"]
        self.assertEqual(search["coverage"]["paused_left_out"], 1)
        self.assertEqual([p["profile_id"] for p in search["paused_matches"]], [idea])
        self.assertTrue(any("paused" in warning for warning in search["warnings"]))
        self.assertNotIn(idea, [c["profile_id"] for c in search["candidates"]])
        self.assertIn(idea, [c["profile_id"] for c in paused["search with paused"]["candidates"]])
        self.assertNotIn("paused_matches", paused["search with paused"])
        pause(self.state, idea, "normal")
        back = self.settle("resumed")
        self.assertEqual(back["search"]["coverage"]["paused_left_out"], 0)
        self.assertEqual(back["search"]["paused_matches"], [])
        self.assertIn(idea, [c["profile_id"] for c in back["search"]["candidates"]])

    def test_pausing_and_resuming_several_ideas_in_one_process(self):
        first, second = self.info["profiles"][:2]
        self.settle("start")
        for step, (target, value) in enumerate([(first, "paused"), (second, "paused"), (first, "low"),
                                                (second, "normal"), (first, "paused"), (first, "high")]):
            pause(self.state, target, value)
            got = self.settle(f"step {step}: {target[:6]} {value}")
            self.assertEqual(got["search"]["coverage"]["paused_left_out"],
                             len({p for p in (first, second)} & set(self.paused_now())))

    def paused_now(self):
        from daily import memory
        return memory.paused_profile_ids(self.state)

    @needs_cache
    def test_an_unchanged_paused_search_is_a_memo_hit_and_a_change_of_who_is_paused_is_not(self):
        idea = self.info["profile_id"]
        pause(self.state, idea)
        retrieval.search(self.state, query=QUERY)
        # A memo hit stores nothing; every miss stores its result.
        with patch.object(warm, "put", wraps=warm.put) as stored:
            retrieval.search(self.state, query=QUERY)
            self.assertEqual(stored.call_count, 0, "the same journal and the same paused set hit the memo")
            retrieval.search(self.state, query=QUERY, include_paused=True)
            self.assertGreaterEqual(stored.call_count, 1, "include_paused is part of the key")
            stored.reset_mock()
            retrieval.search(self.state, query=QUERY, include_paused=True)
            self.assertEqual(stored.call_count, 0)
            pause(self.state, idea, "normal")
            retrieval.search(self.state, query=QUERY)
            self.assertGreaterEqual(stored.call_count, 1, "resuming changes the answer, so it is not served from the memo")

    def test_a_change_to_a_paused_idea_alone_reaches_the_next_search(self):
        # Nothing the search lists or counts changes here, only what its pointer says about the paused idea.
        idea = self.info["profile_id"]
        pause(self.state, idea)
        self.settle("paused")
        pointer, = retrieval.search(self.state, query=QUERY)["paused_matches"]
        self.assertEqual(pointer["conclusion"], "inconclusive")
        edit_journal(self.state, "UPDATE outcome_index SET snapshot=?", ("{}",))
        got = self.settle("evidence of the paused idea tampered")
        revised, = got["search"]["paused_matches"]
        self.assertEqual(revised["conclusion"], "unverified")
        self.assertEqual(got["search"]["coverage"]["paused_left_out"], 1)

    def test_recall_and_daily_follow_a_pause_between_calls(self):
        idea = self.info["profile_id"]
        recalled = interpretations.recall(self.state, query=TEXT_QUERY, include_paused=False)
        self.assertNotIn("paused_left_out", recalled)
        self.assertTrue([f for f in recalled["findings"] if f["profile_id"] == idea])
        self.settle("warm")
        pause(self.state, idea)
        got = self.settle("paused")
        left = got["recall by question"]
        self.assertEqual(left["paused_left_out"], 1)
        self.assertFalse([f for f in left["findings"] if f["profile_id"] == idea])
        self.assertFalse([p for p in left["profiles"] if p["profile_id"] == idea])
        # The same recall by profile ID still reaches the paused idea.
        self.assertTrue([f for f in got["recall by profile"]["findings"] if f["profile_id"] == idea])
        pause(self.state, idea, "normal")
        back = self.settle("resumed")
        self.assertEqual(plain(back["recall by question"]), plain(recalled))

    def test_daily_items_follow_a_pause_between_calls(self):
        idea = self.info["profile_id"]
        listed = lambda view: [item["profile_id"] for item in view["daily"]["items"]]
        before = self.settle("warm")
        pause(self.state, idea)
        paused = self.settle("paused")
        # The agenda projection is keyed on journal, review and profile bytes only. A pause must reach the
        # briefing through the notes, never through that memo.
        self.assertIn(idea, listed(before))
        self.assertNotIn(idea, listed(paused))
        pause(self.state, idea, "normal")
        back = self.settle("resumed")
        self.assertIn(idea, listed(back))

    def test_a_profile_created_in_this_process_is_seen_by_the_next_search_and_by_the_gate(self):
        request = {"question": "Do dividend cuts change trading volume in listed utilities?",
                   "hypothesis": "A dividend cut raises utility share volume within a week."}
        stale = retrieval.search(self.state, query=request["question"])  # warms the memo with 'nothing saved'
        self.assertEqual(plain(retrieval.search(self.state, query=request["question"])), plain(stale))
        made = profiles.create_profile(self.state, "equity-events", request, "idea-a")
        found = retrieval.search(self.state, query=request["question"])
        with cache_off():
            expected = retrieval.search(self.state, query=request["question"])
        self.assertEqual(plain(found), plain(expected))
        self.assertIn(made["profile_id"], [c["profile_id"] for c in found["candidates"]])
        self.assertNotEqual(plain(found), plain(stale))
        with self.assertRaises(ValueError) as caught:
            profiles.create_profile(self.state, "equity-events", request, "idea-a-again")
        self.assertIn(made["profile_id"], str(caught.exception))
        # Paused, it is still seen by the gate, and by a search that asks for paused ideas.
        pause(self.state, made["profile_id"])
        with self.assertRaises(ValueError) as caught:
            profiles.create_profile(self.state, "equity-events", request, "idea-a-third")
        self.assertIn(made["profile_id"], str(caught.exception))
        self.assertEqual(retrieval.search(self.state, query=request["question"])["coverage"]["paused_left_out"], 1)


if __name__ == "__main__":
    unittest.main()

"""Research jobs: one record, counted once, for one owner."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from daily import lessons, memory, reflection  # noqa: E402
from kit import attempts, identity, standing  # noqa: E402
from lab import engine, service  # noqa: E402
from lab_fixture import HOSTILE, Stub  # noqa: E402

MOMENTUM = "$close/Ref($close,5)-1"
# One proposal in a process of its own. "die" ends it in the middle of the calculation.
WORKER = """
import json, os, sys
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
from lab import service
from lab_fixture import Stub
state, operation, job, formula, how = sys.argv[2:]
stub = Stub(state, (lambda _: os._exit(9)) if how == "die" else (lambda _: __import__("time").sleep(0.3)))
print(json.dumps(service.propose(state, operation, job, "h", formula, evaluator=stub)))
"""


class LabCase(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state = Path(held.name)
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab"}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.stub = Stub(self.state)

    def start(self, attempts=3, operation="start", objective="Momentum"):
        found = service.start(self.state, operation, objective, attempts, evaluator=self.stub)
        self.assertIsNone(found["error"])
        return found["job"]["job_id"]

    def propose(self, operation, job, formula=MOMENTUM, hypothesis="h", **settings):
        return service.propose(self.state, operation, job, hypothesis, formula, **{"evaluator": self.stub, **settings})

    def status(self, job=None):
        return service.status(self.state, job, evaluator=self.stub)

    def worker(self, *given):
        return subprocess.Popen([sys.executable, "-B", "-c", WORKER, ROOT.as_posix(), str(self.state), *given], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8")

    def refused(self, code, found):
        self.assertEqual((found["error"] or {}).get("code"), code)
        self.assertIsNone(found["job"])


class Counting(LabCase):
    def test_a_repeated_request_gets_the_first_answer_and_evaluates_nothing(self):
        job = self.start()
        first = self.propose("a", job)
        self.propose("b", job, "$volume")
        again = self.propose("a", job)
        self.assertTrue(again["operation"].pop("replayed"))
        self.assertFalse(first["operation"].pop("replayed"))
        self.assertEqual(again, first)
        self.assertEqual(len(self.stub.calls()), 2)
        self.assertEqual(self.start(), job)
        self.assertEqual(self.status()["totals"]["jobs"], 1)

    def test_an_operation_id_belongs_to_one_request(self):
        job = self.start()
        self.propose("a", job)
        self.refused("operation_conflict", self.propose("a", job, "$volume"))
        self.refused("operation_conflict", self.propose("start", job))
        self.refused("operation_conflict", service.start(self.state, "start", "Other", 3, evaluator=self.stub))
        self.assertEqual(len(self.stub.calls()), 1)

    def test_a_process_that_dies_uses_its_attempt_once(self):
        job = self.start()
        self.assertEqual(self.worker("a", job, MOMENTUM, "die").wait(60), 9)
        self.assertEqual(self.status(job)["job"]["experiments"][0]["status"], "interrupted")
        again = self.propose("a", job)
        self.assertEqual((again["job"]["experiments"][0]["status"], again["operation"]["replayed"], again["job"]["attempts"]["used"]), ("interrupted", True, 1))
        self.assertEqual(len(self.stub.calls()), 1)
        self.assertEqual(self.propose("b", job)["job"]["attempts"]["used"], 2)  # A new request may try the formula again.

    def test_two_processes_cannot_both_take_the_last_attempt(self):
        job = self.start(1)
        found = [json.loads(process.communicate(timeout=60)[0]) for process in [self.worker(name, job, text, "") for name, text in (("a", "$open"), ("b", "$high"), ("c", "$low"))]]
        self.assertEqual(sorted(str((item["error"] or {}).get("code")) for item in found), ["None", "attempts_exhausted", "attempts_exhausted"])
        self.assertEqual((len(self.stub.calls()), self.status(job)["job"]["attempts"]), (1, {"used": 1, "limit": 1}))

    def test_two_processes_with_the_same_request_evaluate_once(self):
        job = self.start()
        found = [json.loads(process.communicate(timeout=60)[0]) for process in [self.worker("a", job, MOMENTUM, "") for _ in range(3)]]
        self.assertEqual(sorted(item["operation"].pop("replayed") for item in found), [False, True, True])
        self.assertTrue(found[0] == found[1] == found[2])
        self.assertEqual(len(self.stub.calls()), 1)

    def test_refused_and_repeated_formulas_are_recorded_and_use_no_attempt(self):
        job = self.start()
        self.propose("a", job)
        other = self.start(operation="second")
        self.assertEqual(self.propose("b", other, "__import__('os')")["operation"]["outcome"], "refused")
        found = self.propose("c", other, "$close / Ref( $close , 5 ) - 1", "Renamed")
        self.assertEqual((found["operation"]["outcome"], found["job"]["uncounted_proposals"][1]["same_as"]), ("duplicate", {"job_id": job, "number": 1}))
        self.assertEqual((found["job"]["attempts"]["used"], len(self.stub.calls())), (0, 1))
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        third = self.start(operation="third")
        self.assertEqual(self.propose("d", third)["operation"]["outcome"], "evaluated")  # On other data the formula has no result yet.

    def test_uncounted_proposals_are_limited(self):
        job = self.start()
        for number in range(engine.MAX_UNCOUNTED):
            self.propose(f"r{number}", job, "Ref($close,-1)")
        self.refused("proposals_exhausted", self.propose("x", job))
        self.assertEqual(self.status(job)["job"]["status"], "exhausted")

    def test_a_failed_calculation_counts(self):
        job = self.start()
        found = self.propose("a", job, "Std($close,5)")["job"]
        self.assertEqual((found["experiments"][0]["status"], found["attempts"]["used"]), ("failed", 1))

    def test_status_while_a_calculation_runs(self):
        job, inside, go = self.start(), threading.Event(), threading.Event()
        stub = Stub(self.state, lambda _: (inside.set(), go.wait(30)))
        running = threading.Thread(target=self.propose, args=("a", job), kwargs={"evaluator": stub})
        running.start()
        self.addCleanup(go.set)
        self.assertTrue(inside.wait(30))
        self.assertEqual((self.status(job)["job"]["status"], self.status()["jobs"][0]["next_action"]), ("running", "wait"))
        self.refused("busy", self.propose("b", job, "$volume", wait=0.2))
        go.set()
        running.join(30)
        self.assertEqual(self.status(job)["job"]["status"], "open")
        self.assertIsNone(self.propose("b", job, "$volume")["error"])

    def test_changed_inputs_stop_the_job(self):
        job = self.start()
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        self.refused("inputs_changed", self.propose("a", job))
        self.refused("inputs_changed", self.propose("a", job, "not a formula"))
        self.assertEqual(self.stub.calls(), [])

    def test_jobs_from_before_a_change_do_not_block_new_ones(self):
        jobs = [self.start(operation=f"s{number}") for number in range(engine.MAX_OPEN)]
        self.refused("too_many_jobs", service.start(self.state, "more", "More", 1, evaluator=self.stub))
        self.assertEqual(self.start(operation="s0"), jobs[0])
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        new = self.start(operation="more")
        shown = {job["job_id"]: (job["status"], job["next_action"]) for job in self.status()["jobs"]}
        self.assertEqual(shown, {**dict.fromkeys(jobs, ("outdated", "review_results")), new: ("open", "propose_experiment")})
        self.assertEqual(self.status(jobs[0])["job"]["status"], "outdated")
        with mock.patch.object(self.stub, "ready", side_effect=engine.LabError("engine_unavailable", "x")):
            self.assertEqual(self.status(jobs[0])["job"]["status"], "open")  # Not known here, so nothing is claimed.

    def test_hidden_characters_are_refused(self):
        job = self.start()
        for hidden in ("\x1b[2J", "\x07", "a\u202eb", "\u2066", "\r", "\x85", "\u200b", "\u2028", "\ufeff", "\u3164", "\U000e0041"):
            self.refused("invalid_request", self.propose("a", job, hypothesis=f"x{hidden}y"))
        found = self.propose("a", job, hypothesis="One\r\n\ttwo \u00e9 \U0001f468\u200d\U0001f469")
        self.assertEqual(found["job"]["experiments"][0]["hypothesis"], "One\n\ttwo \u00e9 \U0001f468\u200d\U0001f469")


class Records(LabCase):
    def test_a_changed_record_stops_everything_new(self):
        job = self.start()
        self.propose("a", job)
        path = next(self.state.glob("research/*/*/ledger.jsonl"))
        whole = path.read_bytes()
        for damaged in (whole.replace(b"0.0137", b"0.9137"), b"\n".join(whole.split(b"\n")[:-2]) + b"\n", whole[:-5], b"x\n"):
            path.write_bytes(damaged)
            self.refused("record_damaged", self.status(job))
            self.refused("record_damaged", self.propose("b", job, "$volume"))
            self.refused("record_damaged", service.start(self.state, "n", "New", 1, evaluator=self.stub))
            self.assertEqual(self.status()["totals"]["damaged_jobs"], 1)
        path.write_bytes(whole)
        path.with_name("head.json").write_text("{")
        self.refused("record_damaged", self.status(job))

    def test_a_crash_between_line_and_head_is_repaired(self):
        job = self.start()
        head = next(self.state.glob("research/*/*/head.json"))
        before = head.read_text()
        self.propose("a", job, "Ref($close,-1)")
        head.write_text(before)
        self.assertTrue(self.propose("a", job, "Ref($close,-1)")["operation"]["replayed"])
        self.assertIsNone(self.propose("b", job)["error"])

    def test_only_job_folders_are_jobs(self):
        job = self.start()
        folder = next(self.state.glob("research/*/000001-*"))
        for name in ("notes", folder.name + " - Copy"):
            shutil.copytree(folder, folder.with_name(name))
        self.assertEqual((self.status()["totals"]["jobs"], self.status()["totals"]["damaged_jobs"]), (1, 0))
        self.start(operation="second")
        shutil.copytree(folder, folder.with_name("000009-" + "a" * 32))  # A copy under another ID would count twice.
        self.assertEqual(self.status()["totals"]["damaged_jobs"], 1)
        self.assertIsNone(self.status(job)["error"])

    def test_reading_writes_nothing(self):
        self.status()
        self.assertEqual(list(self.state.iterdir()), [])
        job = self.start()
        self.propose("a", job)
        def files():
            return {path: path.read_bytes() for path in self.state.rglob("*") if path.is_file()}
        before = files()
        self.status()
        self.status(job)
        self.assertEqual(files(), before)

    def test_every_answer_has_the_same_fields_as_the_fixtures(self):
        def shape(value, depth=0):
            return {name: shape(item, depth + 1) if isinstance(item, dict) and depth < 2 else None for name, item in value.items()}
        job = self.start()
        made = {"evaluated": self.propose("a", job), "refused": self.propose("b", job, "x"), "unknown-job": self.status("f" * 32), "jobs": self.status()}
        for name, found in made.items():
            stored = json.loads((ROOT / "docs" / "research-contract" / f"{name}.json").read_text(encoding="utf-8"))
            for part in ("build", "binding", "operation", "job", "totals", "error"):
                if isinstance(stored[part], dict):
                    stored[part].pop("evidence", None), (found[part] or {}).pop("evidence", None)
                    self.assertEqual(shape(found[part]), shape(stored[part]), (name, part))
            self.assertEqual(found.keys(), stored.keys())


class Owners(LabCase):
    def as_(self, owner, workspace="lab"):
        os.environ[identity.OWNER_ENV], os.environ[identity.WORKSPACE_ENV] = owner, workspace

    def test_another_person_or_workspace_finds_no_job(self):
        job = self.start()
        self.propose("a", job)
        never = self.status("f" * 32)["error"]
        for other in (("ben", "lab"), ("ana", "other")):
            self.as_(*other)
            self.assertEqual(self.status(job)["error"], never)
            self.refused("unknown_job", self.propose("a", job))
            self.assertEqual((self.status()["jobs"], self.status()["totals"]["attempts_used"]), ([], 0))
            self.assertNotEqual(self.start(), job)  # The same operation ID is another person's own request.
        self.as_("ana")
        self.assertEqual(self.status(job)["job"]["attempts"]["used"], 1)

    def test_a_broken_setting_never_means_the_default_owner(self):
        for name in ("", " ", "../ana", "Ana", "a" * 200):
            self.as_(name)
            self.refused("identity_invalid", self.status())
            self.as_("ana", name)
            self.refused("identity_invalid", self.status())
            with self.assertRaises(ValueError):
                memory.notes(self.state)

    def note(self, value, operation="n", kind="preference"):
        return memory.remember(self.state, operation_id=operation, kind=kind, key="volatility", value=value)

    def test_notes_of_two_people_stay_apart(self):
        self.note("ana first")
        self.note("ana corrected", "n2")
        self.as_("ben")
        self.assertEqual(memory.notes(self.state), [])
        self.assertEqual(self.note("ben")["value"], "ben")
        self.as_("ana")
        self.assertEqual([item["value"] for item in memory.notes(self.state)], ["ana corrected"])

    def test_a_review_reads_only_the_corrections_of_its_owner(self):
        self.note("ana secret", kind="correction")
        ana = json.dumps(reflection.review(self.state, operation_id="r"))
        self.assertIn("daily:note:1", ana)
        self.as_("ben")
        self.note("ben words", kind="correction")
        ben = json.dumps(reflection.review(self.state, operation_id="r"))
        self.assertNotIn("ana secret", ben)
        self.assertNotIn("ana secret", json.dumps(reflection.get_reflection(self.state)))

    def test_without_settings_memory_stays_where_it_was(self):
        for name in (identity.OWNER_ENV, identity.WORKSPACE_ENV):
            del os.environ[name]
        self.note("kept")
        self.assertTrue((self.state / "daily.sqlite3").is_file())
        self.as_("ana")
        self.assertEqual(memory.notes(self.state), [])

    def lesson(self):
        for idea in ("one", "two"):
            memory.remember(self.state, operation_id=idea, kind="correction", key="coverage", profile_id=idea,
                            value="Missing historical constituent membership; constituent data is unavailable.")
        return reflection.review(self.state, operation_id="r")["proposed_lessons"][0]["lesson_id"]

    def test_lesson_decisions_of_two_people_stay_apart(self):
        lesson = self.lesson()
        lessons.review(self.state, operation_id="d", lesson_id=lesson, reviewer="Ana", decision="approve", note="Checked.")
        self.assertEqual(([item["status"] for item in lessons.list_lessons(self.state)], reflection._lesson_events(self.state), reflection._decided_ids(self.state)),
                         (["approved"], True, {lesson}))
        self.as_("ben")
        self.assertEqual(self.lesson(), lesson)
        self.assertEqual(([item["status"] for item in lessons.list_lessons(self.state)], reflection._lesson_events(self.state), reflection._decided_ids(self.state)),
                         (["proposed"], False, set()))

    def test_a_withdrawal_names_only_the_briefings_of_its_owner(self):
        from kit.store import Journal
        run = "a" * 32
        Journal(self.state).db.close()
        for folder, name in ((self.state, "shared"), (identity.personal(self.state), "ana")):
            folder.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(folder / "daily.sqlite3")
            db.execute("CREATE TABLE briefings(seq INTEGER PRIMARY KEY, briefing_id, items)")
            db.execute("INSERT INTO briefings(briefing_id, items) VALUES (?, ?)", (name, run))
            db.commit()
            db.close()
        self.assertEqual([item["briefing_id"] for item in standing._related(self.state, None, {run}, [])["briefings"]], ["ana"])

    def host(self, *given, **more):
        return subprocess.run([sys.executable, "-B", str(ROOT / "lab" / "service.py"), *given], capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "JARVIS_STATE_DIR": str(self.state), **more})

    def test_the_person_can_hand_old_notes_to_a_named_owner(self):
        named = dict(os.environ)
        for name in (identity.OWNER_ENV, identity.WORKSPACE_ENV):
            del os.environ[name]
        self.lesson()
        self.assertNotEqual(self.host("import-notes").returncode, 0)
        os.environ.update(named)
        self.assertEqual(identity.left_behind(self.state), ["daily.sqlite3", "reflection.sqlite3"])
        before = {name: (self.state / name).read_bytes() for name in identity.left_behind(self.state)}
        done = self.host("import-notes")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((len(memory.notes(self.state)), len(lessons.list_lessons(self.state)), identity.left_behind(self.state)), (2, 1, []))
        self.assertEqual({name: (self.state / name).read_bytes() for name in before}, before)
        self.assertIn("already has", self.host("import-notes").stderr)
        self.assertEqual(sorted(path.name for path in (self.state / "personal").iterdir()), sorted([identity.key(), "import.lock"]))

    def old_note(self):
        with mock.patch.dict(os.environ):
            del os.environ[identity.OWNER_ENV], os.environ[identity.WORKSPACE_ENV]
            self.note("old")

    def test_a_briefing_does_not_stop_the_import(self):
        self.old_note()
        from daily import service as days
        days.daily(self.state, operation_id="morning")
        reflection.review(self.state, operation_id="r")
        self.assertEqual(identity.left_behind(self.state), ["daily.sqlite3"])
        identity.adopt(self.state)
        self.assertEqual([item["value"] for item in memory.notes(self.state)], ["old"])
        aside = next((self.state / "personal").glob("*.before-import-*"))
        self.assertTrue((aside / "reflection.sqlite3").is_file())
        self.as_("ben")
        self.note("ben")
        self.assertEqual(identity.left_behind(self.state), [])
        self.assertRaisesRegex(identity.IdentityError, "already has", identity.adopt, self.state)

    def test_an_import_that_cannot_finish_restores_what_was_there(self):
        self.old_note()
        from daily import service as days
        days.daily(self.state, operation_id="morning")
        folder, rename = identity.personal(self.state), os.rename

        def late(source, target):  # The owner saves a note just before the folder is set aside.
            if source == folder:
                self.note("late")
            rename(source, target)

        def stuck(source, target):
            if ".new-" in Path(source).name:
                raise PermissionError
            rename(source, target)
        before = (folder / "daily.sqlite3").read_bytes()
        with mock.patch.object(identity.os, "rename", stuck), self.assertRaisesRegex(identity.IdentityError, "in use"):
            identity.adopt(self.state)
        self.assertEqual((folder / "daily.sqlite3").read_bytes(), before)
        with mock.patch.object(identity.os, "rename", late), self.assertRaisesRegex(identity.IdentityError, "during the import"):
            identity.adopt(self.state)
        self.assertEqual([item["value"] for item in memory.notes(self.state)], ["late"])
        self.assertEqual(sorted(path.name for path in folder.parent.iterdir()), sorted([folder.name, "import.lock"]))
        (folder / "daily.sqlite3").write_bytes(b"no database" * 1000)
        self.assertRaisesRegex(identity.IdentityError, "cannot be read", identity.adopt, self.state)

    def test_an_import_is_whole_or_nothing(self):
        self.assertRaisesRegex(identity.IdentityError, "holds no notes", identity.adopt, self.state)
        self.assertFalse((self.state / "personal").exists())
        self.old_note()
        damaged = self.state / "reflection.sqlite3"
        damaged.write_bytes(b"no database" * 1000)
        with self.assertRaises(sqlite3.DatabaseError):
            identity.adopt(self.state)
        self.assertEqual([path.name for path in (self.state / "personal").iterdir()], ["import.lock"])
        damaged.unlink()
        left = identity.personal(self.state).with_name(identity.key() + ".new-" + "a" * 32)  # From an import that was stopped.
        left.mkdir()
        # The last note is only in the write-ahead log, which a plain copy of the file would miss.
        writer = sqlite3.connect(self.state / "daily.sqlite3")
        self.addCleanup(writer.close)
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE late (x)")
        writer.commit()
        identity.adopt(self.state)
        self.assertFalse(left.exists())
        copy = sqlite3.connect(identity.personal(self.state) / "daily.sqlite3")
        self.addCleanup(copy.close)
        self.assertEqual(copy.execute("SELECT count(*) FROM late").fetchone(), (0,))


class Host(LabCase):
    def test_only_synthetic_data_is_searched(self):
        data = self.state / "data"
        (data / "train").mkdir(parents=True)
        for name in ("train/panel.csv", "train/universe.csv"):
            (data / name).write_text("x")
        os.environ.update({engine.DATA_ENV: str(data), engine.PYTHON_ENV: sys.executable})
        self.refused("engine_unavailable", service.start(self.state, "a", "x", 1))
        (data / "manifest.json").write_text('{"evidence": "operator_registered"}')
        found = service.start(self.state, "a", "x", 1)
        self.refused("engine_unavailable", found)
        self.assertIn("synthetic", found["error"]["message"])

    def host(self):
        """Research data whose store is built by a stand-in for Qlib. Returns (evaluator, calls)."""
        data = self.state / "data"
        (data / "train").mkdir(parents=True)
        for name, content in (("train/panel.csv", "panel"), ("train/universe.csv", "x"), ("manifest.json", '{"evidence": "synthetic"}')):
            (data / name).write_text(content)
        os.environ.update({engine.DATA_ENV: str(data), engine.PYTHON_ENV: sys.executable})
        calls = []

        def child(command, scratch, timeout, stopped=None):
            calls.append(command)
            fresh = Path(command[-1])
            (fresh / "features").mkdir(parents=True)
            (fresh / "features" / "x.bin").write_bytes(b"prepared from " + Path(command[-2]).read_bytes())
            time.sleep(0.1)
            return {"panel_sha256": engine.file_digest(command[-2])}
        patch = mock.patch.object(engine, "child", child)
        patch.start()
        self.addCleanup(patch.stop)
        return engine.Evaluator(), calls

    def test_a_changed_store_is_noticed(self):
        evaluator, calls = self.host()
        store, record = evaluator.data / engine.STORE, evaluator.data / engine.STORE_RECORD
        evaluator.build()
        evaluator.build()
        self.assertEqual(len(calls), 1)
        record.write_text("{")  # Without a record the store is compared with a fresh one.
        evaluator.build()
        self.assertEqual((len(calls), [path.name for path in store.parent.glob("store.*")]), (2, ["store.record.json"]))
        (store / "features" / "x.bin").write_bytes(b"edited")
        for _ in range(2):
            with self.assertRaisesRegex(engine.LabError, "does not match"):
                evaluator.build()
            record.unlink(missing_ok=True)
        (store / "features" / "x.bin").write_bytes(b"prepared from panel")
        evaluator.build()
        (evaluator.data / "train/panel.csv").write_text("other")
        with self.assertRaisesRegex(engine.LabError, "does not match"):
            evaluator.build()

    def test_workspaces_that_share_data_prepare_it_once(self):
        evaluator, calls = self.host()
        left = evaluator.data / f"train/store.{'b' * 32}"
        left.mkdir()
        with ThreadPoolExecutor(4) as pool:
            for made in [pool.submit(engine.Evaluator().build) for _ in range(4)]:
                made.result(30)
        self.assertEqual((len(calls), left.exists()), (1, False))

    def test_the_server_says_what_is_wrong_with_the_owner(self):
        def begin(owner):
            return subprocess.run([sys.executable, "-B", str(ROOT / "server.py")], input="", capture_output=True, text=True, encoding="utf-8",
                                  env={**os.environ, "JARVIS_STATE_DIR": str(self.state), identity.OWNER_ENV: owner})
        self.assertEqual(begin("ana").stderr, "")
        broken = begin("Ana")
        self.assertEqual((broken.returncode, "Traceback" in broken.stderr, "JARVIS_PRINCIPAL" in broken.stderr), (1, False, True))
        sqlite3.connect(self.state / "daily.sqlite3").close()
        self.assertIn("import-notes", begin("ana").stderr)
        with mock.patch.dict(os.environ, {"JARVIS_POLICY_FILE": str(self.state / "policy.json")}):
            self.assertEqual((begin("Ana").returncode, begin("Ana").stderr), (0, ""))  # A policy has its own rules for names.

    def test_data_that_changes_while_it_is_prepared_is_refused(self):
        evaluator, _ = self.host()
        real = engine.child

        def child(*given):
            return {**real(*given), "panel_sha256": "0" * 64}
        with mock.patch.object(engine, "child", child), self.assertRaisesRegex(engine.LabError, "does not match"):
            evaluator.build()
        self.assertEqual([path.name for path in (evaluator.data / "train").glob("store*")], [])

    def test_line_ends_do_not_change_the_build(self):
        found = []
        for ending in (b"\n", b"\r\n"):
            root = self.state / str(len(ending))
            for name in ("lab/engine.py", "server.py", "daily/memory.py", "kit/identity.py", "clients/claude/manifest.json"):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes((ROOT / name).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", ending))
            with mock.patch.object(service, "ROOT", root):
                found.append(service.build.__wrapped__())
        self.assertEqual(*found)

    def test_line_ends_of_the_code_change_no_input(self):
        evaluator, _ = self.host()
        before, folder = evaluator.inputs(), self.state / "copy" / "lab"
        folder.mkdir(parents=True)
        for ending in (b"\n", b"\r\n"):
            for name in engine.CODE:
                (folder / name).write_bytes((ROOT / "lab" / name).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", ending))
            with mock.patch.object(engine, "ROOT", folder.parent):
                self.assertEqual(evaluator.inputs(), before)

    def test_a_broken_description_of_the_data_is_an_answer(self):
        evaluator, _ = self.host()
        for content in ("{", "[]", "{}", '"x"', "\xff"):
            (evaluator.data / "manifest.json").write_text(content, encoding="latin-1")
            self.refused("engine_unavailable", service.start(self.state, "a", "x", 1))

    def test_the_calculation_sees_no_setting_or_key(self):
        with mock.patch.dict(os.environ, {"SECRET_KEY": "s3cret"}):
            found = engine.child([sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"], self.state / "work", 60)
        self.assertNotIn("s3cret", found.values())
        self.assertFalse([name for name in found if name.startswith("JARVIS_")])
        self.assertEqual(found["HOME"], str(self.state / "work"))

    def test_the_command_is_off_under_a_policy(self):
        for command in ("status", "import-notes"):
            done = subprocess.run([sys.executable, "-B", str(ROOT / "lab" / "service.py"), command], capture_output=True, text=True,
                                  env={**os.environ, "JARVIS_STATE_DIR": str(self.state), "JARVIS_POLICY_FILE": str(self.state / "policy.json")})
            self.assertEqual((done.stdout, "access policy" in done.stderr, done.returncode), ("", True, 1))

    def test_an_approval_is_no_forecast_and_intervals_count(self):
        rows = [{"date": "2026-06-01"}, {"entry_at": "2026-06-01", "exit_at": "2026-06-05"}, {"entry_at": "2025-01-01", "exit_at": "2025-01-05"}, {}]
        found = attempts._cutoff([], {"approved_at": "2020-01-01"}, {"model_cutoff": {"earliest": "2026-01-01", "latest": "2026-01-31"}}, rows)
        self.assertEqual((found["events"], found["events_by_cohort"]), (4, {"post_cutoff": 2, "pre_cutoff": 1, "uncertain": 1}))

    def test_the_evaluator_cannot_pass_on_other_days_or_numbers(self):
        answers = [{"segment": "validation", "mean_excess_net_pp": 1}, {"segment": "research", "mean_excess_net_pp": 1, "yearly": {"2024": 1}},
                   {"segment": "research", "mean_excess_net_pp": None}, {"segment": "research", "mean_excess_net_pp": 1, "secret": 777}]
        os.environ.update({engine.DATA_ENV: str(self.state), engine.PYTHON_ENV: sys.executable})
        evaluator = engine.Evaluator()
        (self.state / "train").mkdir()
        (self.state / engine.STORE_RECORD).write_text(json.dumps({"panel_sha256": "p", "store_sha256": "s"}))
        answers = [{"segment": "research", "mean_excess_net_pp": 1, "store_sha256": "edited"}, *({**item, "store_sha256": "s"} for item in answers)]
        with mock.patch.object(engine, "child", side_effect=answers):
            for _ in answers[:4]:
                with self.assertRaises(RuntimeError):
                    evaluator("$close")
            self.assertEqual(evaluator("$close"), {"mean_excess_net_pp": 1})

    def test_the_command_reads_the_same_job(self):
        job = self.start(objective=HOSTILE)
        done = subprocess.run([sys.executable, "-B", str(ROOT / "lab" / "service.py"), "status", "--job", job], capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "JARVIS_STATE_DIR": str(self.state)}, cwd=self.state)
        self.assertEqual(json.loads(done.stdout), self.status(job), done.stderr)


if __name__ == "__main__":
    unittest.main()

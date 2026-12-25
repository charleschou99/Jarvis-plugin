"""Pause, resume, stop and the limits of a background job, written from the design and not from the code.

Every test asks what a person was promised: a stop that holds, a count that is exact, a record that survives a crash.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import product
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from kit import identity  # noqa: E402
from lab import engine, service  # noqa: E402
from lab_fixture import Stub  # noqa: E402

# The version before background jobs. Its records must stay readable, and it must be able to read ours.
EARLIER = Path(os.environ.get("LAB_TEST_EARLIER") or ROOT.parent / "plugin-m1")
GOOD, OTHER, REFUSED = "$close/Ref($close,5)-1", "$volume", "Ref($close,-1)"
HEAD = """
import json, os, sys, time
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/tests"]
from lab import engine, service
from lab_fixture import Stub
"""
# Proposes until it is refused, for one job after another.
PROPOSER = HEAD + """
for line in sys.stdin:
    state, job, pause = json.loads(line)
    stub, said = Stub(state, lambda _: time.sleep(pause)), []
    while not said or said[-1] is None:
        found = service.propose(state, f"p{len(said)}", job, "h", f"$close/Ref($close,{len(said) + 1})", worker=True, evaluator=stub)
        said.append((found["error"] or {}).get("code"))
    print(json.dumps(said), flush=True)
"""
CALLER = HEAD + """
lab, made = engine.Lab(sys.argv[2], Stub(sys.argv[2])), 0
while (why := lab.call(sys.argv[3], "idea")) is None:
    made += 1
print(json.dumps([made, why]))
"""
OLD = HEAD + """
state = sys.argv[2]
stub = Stub(state)
for name, given in json.loads(sys.stdin.read()):
    print(json.dumps(getattr(service, name)(state, *given, evaluator=stub)))
"""


class Clock(datetime):
    """The time of the engine, set by the test."""
    today = datetime(2026, 12, 1, 9, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.today


class ControlCase(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.temporary = Path(held.name)
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab"}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.fresh()

    def fresh(self):
        """An empty state folder. The stand-in evaluator counts its calls outside it."""
        folder = Path(tempfile.mkdtemp(dir=self.temporary))
        self.state, self.stub = folder / "state", Stub(folder)

    @property
    def lab(self):
        return engine.Lab(self.state, self.stub)

    def begin(self, attempts=3, operation="start", mode="background", **more):
        return service.start(self.state, operation, "Momentum", attempts, mode, **{"evaluator": self.stub, **more})

    def start(self, *given, **more):
        found = self.begin(*given, **more)
        self.assertIsNone(found["error"])
        return found["job"]["job_id"]

    def control(self, operation, job, action, reason="", **more):
        return service.control(self.state, operation, job, action, reason, **{"evaluator": self.stub, **more})

    def propose(self, operation, job, formula=GOOD, worker=True, **more):
        return service.propose(self.state, operation, job, "h", formula, worker, **{"evaluator": self.stub, **more})

    def status(self, job=None):
        return service.status(self.state, job, evaluator=self.stub)

    def lines(self, job, part=""):
        """The record as it lies on the disk, read without the engine."""
        path = next(self.state.glob(f"research/*/*-{job}")) / part / "ledger.jsonl"
        return [json.loads(line) for line in path.read_bytes().splitlines()] if path.is_file() else []

    def everything(self):
        """Every record in the state folder. Locks hold nothing."""
        return {path: path.read_bytes() for path in self.state.rglob("*") if path.is_file() and not path.name.endswith("lock")}

    def code(self, found):
        return (found["error"] or {}).get("code")

    def process(self, script, *given, root=ROOT):
        made = subprocess.Popen([sys.executable, "-B", "-c", script, Path(root).as_posix(), *map(str, given)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8")
        self.addCleanup(lambda: (made.kill(), made.communicate()))
        return made

    def do(self, job, *verbs):
        """Bring a job into a state, in the words of the design."""
        for number, verb in enumerate(verbs):
            operation = f"{job[:8]}-{number}-{verb}"
            if verb in ("pause", "resume", "stop"):
                self.assertIsNone(self.control(operation, job, verb)["error"])
            elif verb == "changed":
                self.stub.pinned = {"data/train/panel.csv": "1" * 64}
            elif verb == "exhaust":
                while self.code(found := self.propose(operation, job, f"$close/Ref($close,{len(self.stub.calls()) + 1})")) is None:
                    operation += "+"
                self.assertEqual(self.code(found), "attempts_exhausted")
            elif verb == "begun":
                self.lab.note(job, "worker", event="begun", provider={"model": "scripted", "address": "127.0.0.1"}, components=[])
            elif verb == "step":
                self.lab.note(job, "worker", event="step", phase="idea", round=1)
            else:
                self.lab.note(job, "worker", event=verb, because=f"because {verb}")


# What happened, whether a worker lives, and what the person must read: status, next action, what it waits for, what is on its way.
SHOWN = [
    ("", False, "waiting", "start_worker", "worker", None),
    ("", True, "waiting", "wait", "worker", None),
    ("begun step", True, "running", "wait", None, None),
    ("begun step", False, "waiting", "start_worker", "worker", None),  # Killed.
    ("begun waiting", True, "waiting", "wait", "provider", None),
    ("begun waiting", False, "waiting", "start_worker", "worker", None),
    ("begun waiting begun", True, "running", "wait", None, None),
    ("begun pause", True, "running", "wait", None, "pause"),
    ("begun pause resume", True, "running", "wait", None, None),
    ("begun stop", True, "running", "wait", None, "stop"),
    ("begun pause stop", True, "running", "wait", None, "stop"),
    ("begun stop", False, "stopped", "review_results", None, None),
    ("begun pause", False, "paused", "resume_research", None, None),
    ("begun pause left", True, "paused", "resume_research", None, None),
    ("pause resume", False, "waiting", "start_worker", "worker", None),
    ("begun failed", True, "failed", "resume_research", None, None),
    ("begun failed pause", True, "paused", "resume_research", None, None),
    ("begun failed resume", True, "waiting", "wait", "worker", None),
    ("begun failed pause resume", True, "waiting", "wait", "worker", None),
    ("begun failed stop", True, "stopped", "review_results", None, None),
    ("begun ended", True, "finished", "review_results", None, None),
    ("pause begun ended", True, "finished", "review_results", None, None),
    ("changed", True, "outdated", "review_results", None, None),
    ("pause changed", True, "outdated", "review_results", None, None),
    ("begun failed changed", True, "outdated", "review_results", None, None),
    ("begun ended changed", True, "finished", "review_results", None, None),
    ("stop changed", True, "stopped", "review_results", None, None),
    ("exhaust", True, "exhausted", "review_results", None, None),
    ("exhaust changed", True, "exhausted", "review_results", None, None),
    ("begun exhaust ended", True, "exhausted", "review_results", None, None),
    ("begun exhaust", True, "running", "wait", None, None),
]


class Status(ControlCase):
    def test_every_state_reads_as_the_design_says(self):
        for verbs, alive, *expected in SHOWN:
            with self.subTest(verbs=verbs, alive=alive):
                self.fresh()
                job = self.start(2)
                self.do(job, *verbs.split())
                with self.lab.worker_lock() if alive else mock.MagicMock():
                    found, listed = self.status(job)["job"], self.status()["jobs"][0]
                self.assertEqual([found[name] for name in ("status", "next_action", "waiting_for", "requested")], expected)
                self.assertEqual([listed[name] for name in ("status", "next_action", "waiting_for")], expected[:3])

    def test_an_interactive_job_can_be_paused_and_stopped_too(self):
        for verbs, *expected in (("", "open", "propose_experiment"), ("pause", "paused", "resume_research"), ("pause resume", "open", "propose_experiment"),
                                 ("stop", "stopped", "review_results"), ("exhaust", "exhausted", "review_results"), ("pause changed", "outdated", "review_results")):
            with self.subTest(verbs=verbs):
                self.fresh()
                job = self.start(mode="interactive")
                self.do(job, *verbs.split())
                self.assertEqual([self.status(job)["job"][name] for name in ("status", "next_action")], expected)

    def test_a_control_answers_with_the_job_as_it_is_now(self):
        job = self.start()
        self.do(job, "changed")
        found = self.control("p", job, "pause")["job"]
        self.assertEqual(found["status"], self.status(job)["job"]["status"])

    def test_reading_a_background_job_writes_nothing(self):
        job = self.start()
        self.do(job, "begun", "pause")
        before = {path: path.read_bytes() for path in self.state.rglob("*") if path.is_file()}
        self.status(), self.status(job)
        self.assertEqual({path: path.read_bytes() for path in self.state.rglob("*") if path.is_file()}, before)

    def test_two_readers_at_once_do_not_take_each_other_for_a_worker(self):
        job, real, seen, looked = self.start(), engine.locked, [], threading.Event()
        with self.lab.worker_lock():
            pass  # A worker was here before, so its lock file exists.
        second = threading.Thread(target=lambda: seen.append(self.status(job)["job"]))

        @contextmanager
        def watched(path, wait):
            if path.name != "worker.lock" or looked.is_set():
                with real(path, wait):
                    yield
            elif threading.current_thread() is second:
                try:
                    with real(path, wait):
                        yield
                finally:
                    looked.set()
            else:
                with real(path, wait):  # The first reader looks until the second one has looked once.
                    second.start()
                    looked.wait(10)
                    yield
        with mock.patch.object(engine, "locked", watched):
            first = self.status(job)["job"]
            if not second.ident:
                second.start()  # The first reader took no lock at all, which is fine.
            second.join(30)
        for found in (first, *seen):
            self.assertEqual((found["worker"]["alive"], found["next_action"]), (False, "start_worker"))
        self.assertEqual(len(seen), 1)

    def test_five_open_jobs(self):
        for verbs, room in (("", False), ("pause", False), ("begun", False), ("begun failed", False), ("begun waiting", False), ("pause resume", False),
                            ("stop", True), ("pause stop", True), ("begun ended", True), ("exhaust", True), ("changed", True)):
            with self.subTest(verbs=verbs):
                self.fresh()
                jobs = [self.start(1, f"s{number}", mode=("interactive", "background")[number % 2]) for number in range(engine.MAX_OPEN)]
                self.do(jobs[1], *verbs.split())
                self.assertEqual(self.code(self.begin(1, "more")), None if room else "too_many_jobs")
                if room and verbs != "changed":
                    self.assertEqual(self.code(self.begin(1, "again")), "too_many_jobs")
                self.assertEqual(self.start(1, "s0", mode="interactive"), jobs[0])  # A repeat needs no room.


class Controls(ControlCase):
    def test_pause_resume_and_stop_in_every_order_and_state(self):
        """Compared with the two rules: the last of pause and resume counts, and nothing follows a stop."""
        for mode, before in (("interactive", ""), ("background", "begun step"), ("background", "begun failed"), ("background", "begun waiting")):
            for order in product(("pause", "resume", "stop"), repeat=3):
                with self.subTest(before=before, order=order):
                    self.fresh()
                    job, paused, stopped = self.start(mode=mode), False, False
                    self.do(job, *before.split())
                    for number, action in enumerate(order):
                        found = self.control(f"c{number}", job, action)
                        self.assertEqual(self.code(found), "job_ended" if stopped else None)
                        if not stopped:
                            self.assertEqual(found["operation"], {"operation_id": f"c{number}", "outcome": {"pause": "paused", "resume": "resumed", "stop": "stopped"}[action], "replayed": False})
                        paused, stopped = action == "pause", stopped or action == "stop"
                    self.assertEqual(self.code(self.propose("x", job)), "job_ended" if stopped else "job_paused" if paused else None)
                    self.assertEqual(len(self.stub.calls()), 0 if stopped or paused else 1)
                    done = [line["action"] for line in self.lines(job, "activity") if line["kind"] == "control"]
                    self.assertEqual(done, list(order[:order.index("stop") + 1] if "stop" in order else order))

    def test_an_operation_id_belongs_to_one_request_of_any_kind(self):
        requests = {"start": lambda a, b: self.begin(1, "x"), "attempt": lambda a, b: self.propose("x", a), "refused": lambda a, b: self.propose("x", a, REFUSED),
                    "attempt b": lambda a, b: self.propose("x", b), "pause": lambda a, b: self.control("x", a, "pause"), "reason": lambda a, b: self.control("x", a, "pause", "Lunch"),
                    "resume": lambda a, b: self.control("x", a, "resume"), "stop": lambda a, b: self.control("x", a, "stop"), "stop b": lambda a, b: self.control("x", b, "stop")}
        for first, second in product(requests, repeat=2):
            with self.subTest(first=first, second=second):
                self.fresh()
                jobs = self.start(operation="a"), self.start(operation="b")
                self.assertFalse(requests[first](*jobs)["operation"]["replayed"])
                before = self.everything()
                found = requests[second](*jobs)
                if first == second:
                    self.assertTrue(found["operation"]["replayed"])
                else:
                    self.assertEqual(self.code(found), "operation_conflict")
                self.assertEqual(self.everything(), before)

    def test_one_operation_id_at_the_same_moment_is_still_one_request(self):
        for name, formula in (("start", None), ("attempt", OTHER), ("refused", REFUSED), ("duplicate", GOOD)):
            with self.subTest(during=name):
                self.fresh()
                job, said = self.start(), []
                self.propose("first", job)

                class During(Stub):
                    def inputs(stub):  # Asked for before anything is written.
                        if not said:
                            said.append(self.control("x", job, "resume"))
                        return super().inputs()
                evaluator = During(self.stub.log.parent)
                said.append(self.propose("x", job, formula, evaluator=evaluator) if formula else self.begin(1, "x", evaluator=evaluator))
                self.assertEqual([self.code(found) for found in said], [None, "operation_conflict"])
                self.assertEqual((len(self.lines(job)), self.status()["totals"]["jobs"]), (3, 1))

    def test_another_person_cannot_control_a_job(self):
        job = self.start()
        self.do(job, "pause")
        before = self.everything()
        for owner, workspace in (("ben", "lab"), ("ana", "other")):
            with mock.patch.dict(os.environ, {identity.OWNER_ENV: owner, identity.WORKSPACE_ENV: workspace}):
                for action in ("pause", "resume", "stop"):
                    found, never = self.control(f"o-{action}", job, action), self.control(f"o-{action}", "f" * 32, action)
                    self.assertEqual((self.code(found), found["error"], found["job"]), ("unknown_job", never["error"], None))
        self.assertEqual(self.everything(), before)

    def test_bad_requests_are_refused_and_leave_no_line(self):
        job = self.start()
        before = self.everything()
        for given in (("c", job, "delete"), ("c", job, ""), ("", job, "stop"), ("c" * 129, job, "stop"), ("c", job, "stop", "x" * 501), ("c", job, "stop", "\x1b[2J")):
            self.assertEqual(self.code(self.control(*given)), "invalid_request")
        for minutes, calls in ((0, 5), (engine.MAX_MINUTES + 1, 5), (True, 5), (1.5, 5), (5, 0), (5, engine.MAX_CALLS + 1), (5, "5")):
            self.assertEqual(self.code(self.begin(operation="n", max_minutes=minutes, max_model_calls=calls)), "invalid_request")
        for more in ({"mode": "forever"}, {"mode": "interactive", "max_minutes": 5}, {"mode": "interactive", "max_model_calls": 5}):
            self.assertEqual(self.code(self.begin(operation="n", **more)), "invalid_request")
        self.assertEqual(self.everything(), before)

    def test_endless_pausing_is_refused_but_a_stop_never_is(self):
        job = self.start()
        with mock.patch.object(engine, "MAX_CONTROLS", 3):
            self.do(job, "pause", "resume", "pause")
            self.assertEqual(self.code(self.control("r", job, "resume")), "invalid_request")
            self.assertIsNone(self.control("s", job, "stop")["error"])

    def test_a_damaged_job_does_not_keep_another_from_being_stopped(self):
        job, broken = self.start(operation="a"), self.start(operation="b")
        (next(self.state.glob(f"research/*/*-{broken}")) / "ledger.jsonl").write_bytes(b"x\n")
        self.assertIsNone(self.control("s", job, "stop")["error"])
        self.assertEqual((self.code(self.control("t", broken, "stop")), self.status(job)["job"]["status"]), ("record_damaged", "stopped"))

    def test_only_the_worker_proposes_in_a_background_job(self):
        job = self.start()
        for formula in (GOOD, REFUSED):
            self.assertEqual(self.code(self.propose("x", job, formula, worker=False)), "worker_owns_job")
        self.assertEqual((len(self.lines(job)), self.stub.calls()), (1, []))
        self.propose("x", job)
        self.do(job, "pause")
        again = self.propose("x", job, worker=False)  # A repeat evaluates nothing and shows the job as it is now.
        self.assertEqual((again["operation"]["replayed"], again["job"]["status"], len(self.stub.calls())), (True, "paused", 1))


class Stopping(ControlCase):
    def test_a_pause_or_stop_just_before_the_attempt_is_written_holds(self):
        for action, code in (("pause", "job_paused"), ("stop", "job_ended")):
            for mode in ("interactive", "background"):
                with self.subTest(action=action, mode=mode):
                    self.fresh()
                    job, said = self.start(mode=mode), []

                    class Late(Stub):
                        def build(stub):
                            said.append(self.control("c", job, action))
                    found = self.propose("x", job, evaluator=Late(self.stub.log.parent))
                    self.assertEqual((said[0]["error"], self.code(found), len(self.lines(job)), self.stub.calls()), (None, code, 1, []))

    def test_a_stop_cannot_come_between_the_last_look_and_the_attempt(self):
        job, real, said, early = self.start(), engine.Ledger.append, [], []

        def append(ledger, kind, **fields):
            if kind == "attempt":
                stop = threading.Thread(target=lambda: said.append(self.control("s", job, "stop")))
                stop.start()
                self.addCleanup(stop.join, 30)
                stop.join(0.5)
                early.extend(said)  # An answered stop now would have an attempt after it.
            return real(ledger, kind, **fields)
        with mock.patch.object(engine.Ledger, "append", append):
            self.propose("a", job)
        for _ in range(100):
            time.sleep(0 if said else 0.1)
        self.assertEqual((early, [self.code(found) for found in said], self.status(job)["job"]["status"]), ([], [None], "stopped"))

    def test_the_last_attempt_can_be_stopped_once_and_a_finished_search_cannot(self):
        job, said = self.start(1), []
        self.propose("a", job, evaluator=Stub(self.stub.log.parent, lambda _: said.extend(self.control(name, job, "stop") for name in ("s", "t"))))
        self.assertEqual([self.code(found) for found in said], [None, "job_ended"])
        self.assertEqual(self.status(job)["job"]["status"], "stopped")
        done = self.start(1, "second")
        self.propose("b", done, OTHER)
        self.assertEqual((self.code(self.control("u", done, "stop")), self.status(done)["job"]["status"]), ("job_ended", "exhausted"))

    def test_a_stop_from_another_process_during_a_calculation(self):
        """Also during the last attempt: its calculation is what the person wants to end."""
        for attempts in (3, 1):
            with self.subTest(attempts=attempts):
                self.fresh()
                self.state.mkdir()
                job = self.start(attempts)
                other = self.process(PROPOSER)
                other.stdin.write(json.dumps([str(self.state), job, 6]) + "\n")
                other.stdin.flush()
                deadline = time.monotonic() + 30
                while not (self.state / "calls.txt").is_file() and time.monotonic() < deadline:
                    time.sleep(0.02)
                began = time.monotonic()
                found = self.control("s", job, "stop")
                took = time.monotonic() - began
                self.assertIsNone(found["error"])
                self.assertLess(took, 2)
                self.assertEqual((found["job"]["status"], found["job"]["requested"]), ("running", "stop"))
                # The worker ends its child at a stop. The open attempt counts and nothing follows.
                other.kill()
                other.wait()
                now = self.status(job)["job"]
                self.assertEqual((now["status"], now["attempts"]["used"], now["experiments"][0]["status"]), ("stopped", 1, "interrupted"))
                again = self.start(1, "next")
                self.assertIsNone(self.propose("n", again)["error"])
                self.assertEqual([line["status"] for line in self.lines(job) if line["kind"] == "result"], ["interrupted"])

    def test_a_stop_ends_a_real_calculation_program(self):
        """The evaluator of the host, with a program that would run for a minute."""
        data = self.temporary / "data" / "train"
        data.mkdir(parents=True, exist_ok=True)
        for name in ("panel.csv", "universe.csv", "../manifest.json"):
            (data / name).write_text('{"evidence":"synthetic"}', encoding="utf-8")
        began, real = self.temporary / "began", engine.child
        slow = [sys.executable, "-c", f"import os, time; open({str(began)!r}, 'w').write(str(os.getpid())); time.sleep(60)"]
        with mock.patch.dict(os.environ, {engine.DATA_ENV: str(data.parent), engine.PYTHON_ENV: sys.executable}), \
                mock.patch.object(engine.Evaluator, "build", lambda self: None), mock.patch.object(engine, "child", lambda command, *rest: real(slow, *rest)):
            job = service.start(self.state, "s", "Momentum", 1)["job"]["job_id"]
            said = []
            proposing = threading.Thread(target=lambda: said.append(service.propose(self.state, "a", job, "h", GOOD)))
            proposing.start()
            deadline = time.monotonic() + 20
            while not (began.is_file() and began.read_text()) and time.monotonic() < deadline:
                time.sleep(0.02)
            asked = time.monotonic()
            self.assertIsNone(service.control(self.state, "t", job, "stop")["error"])
            proposing.join(30)
            self.assertLess(time.monotonic() - asked, 6)
        self.assertEqual((said[0]["error"], said[0]["job"]["status"], said[0]["job"]["experiments"][0]["status"]), (None, "stopped", "interrupted"))
        self.assertIn("stopped during", said[0]["job"]["experiments"][0]["reason"])

    def test_the_first_answer_shows_what_came_during_the_calculation(self):
        for action, status, following in (("pause", "paused", "resume_research"), ("stop", "stopped", "review_results")):
            self.fresh()
            job = self.start(3, mode="interactive")
            found = self.propose("a", job, worker=False, evaluator=Stub(self.stub.log.parent, lambda _: self.control("c", job, action)))
            self.assertEqual((found["job"]["status"], found["job"]["next_action"]), (status, following))

    def test_a_pause_in_the_last_attempt_says_what_is_true(self):
        job, said = self.start(1), []
        self.propose("a", job, evaluator=Stub(self.stub.log.parent, lambda _: said.append(self.control("p", job, "pause"))))
        self.assertEqual(self.code(said[0]), "job_ended")
        self.assertIn("The last attempt of this job is running", said[0]["error"]["message"])

    def test_damaged_jobs_do_not_slow_a_stop_one_by_one(self):
        jobs = [self.start(1, f"s{number}") for number in range(5)]
        for job in jobs[1:]:
            next(self.state.glob(f"research/*/*-{job}/ledger.jsonl")).write_bytes(b"x\n")
        began = time.monotonic()
        self.assertIsNone(self.control("c", jobs[0], "stop")["error"])
        self.assertLess(time.monotonic() - began, 2.5)

    def test_no_attempt_follows_a_stop_in_many_races(self):
        """The other process proposes as fast as it can. What is counted when the stop is answered must be the final count."""
        rng, others, caught = random.Random(5), [self.process(PROPOSER) for _ in range(4)], set()

        def race(number):
            folder = self.temporary / f"race{number}"
            folder.mkdir()
            job = service.start(folder, "start", "Momentum", 10, "background", evaluator=Stub(folder))["job"]["job_id"]
            path, other = next(folder.glob("research/*/*/ledger.jsonl")), others[number % len(others)]

            def count():
                return sum(b'"kind":"attempt"' in line for line in path.read_bytes().splitlines())
            other.stdin.write(json.dumps([str(folder), job, rng.uniform(0, 0.004)]) + "\n")
            other.stdin.flush()
            before = rng.randint(1, 7)  # Counted, not timed, because computers differ in how fast ten attempts are used up.
            while count() < before:
                time.sleep(0.0005)
            time.sleep(rng.uniform(0, 0.003))
            found = service.control(folder, "s", job, "stop", evaluator=Stub(folder))
            then = count()
            said = json.loads(other.stdout.readline())
            if found["error"] is None:
                caught.add(number)
                self.assertEqual((count(), said[-1]), (then, "attempts_exhausted" if then == 10 else "job_ended"), f"race {number}")
                self.assertEqual(sum(b'"kind":"result"' in line for line in path.read_bytes().splitlines()), then)

        def row(first):
            try:
                for number in range(first, 60, len(others)):
                    race(number)
            except BaseException as problem:  # noqa: BLE001 - shown by the test below
                problems.append(problem)
        problems, rows = [], [threading.Thread(target=row, args=(first,)) for first in range(len(others))]
        [thread.start() for thread in rows]
        [thread.join(100) for thread in rows]
        self.assertEqual(problems, [])
        self.assertGreater(len(caught), 30)  # Enough of them came before the job was used up.

    def test_readers_never_see_a_damaged_record_while_it_is_written(self):
        job, done, seen = self.start(), threading.Event(), []

        def read():
            while not done.is_set():
                found = self.status(job)
                seen.append((self.code(found), (found["totals"] or {}).get("damaged_jobs")))
        readers = [threading.Thread(target=read) for _ in range(3)]
        [thread.start() for thread in readers]
        try:
            said = [self.code(self.control(f"c{number}", job, ("pause", "resume")[number % 2])) for number in range(40)]
        finally:
            done.set()
            [thread.join(30) for thread in readers]
        self.assertEqual((set(seen), set(said)), ({(None, 0)}, {None}))


class Working(ControlCase):
    def at(self, minutes):
        Clock.today = datetime(2026, 12, 1, 9, tzinfo=timezone.utc) + timedelta(minutes=minutes)

    def clock(self):
        patch = mock.patch.object(engine, "datetime", Clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.at(0)

    def test_working_minutes(self):
        self.clock()
        for name, expected, history in (
                ("one session", 7, ((0, "begun"), (2, "step"), (7, "left"))),
                ("the time between sessions is free", 3, ((0, "begun"), (1, "left"), (50, "begun"), (52, "left"))),
                ("waiting for the provider is free", 2, ((0, "begun"), (2, "waiting"), (40, "begun"), (40, "left"))),
                ("resting is free", 2, ((0, "begun"), (1, "pause"), (2, "left"), (90, "resume"))),
                ("a failure ends the session", 4, ((0, "begun"), (4, "failed"), (30, "resume"), (31, "begun"))),
                ("before the first session", 0, ((0, "pause"), (30, "resume"), (31, "begun"))),
                ("killed, then begun again", 3, ((0, "begun"), (2, "step"), (600, "begun"), (601, "left"))),
                ("killed, then tidied and begun again", 3, ((0, "begun"), (2, "step"), (600, "tidy"), (600, "begun"), (601, "left"))),
                ("killed, then stopped by the person", 2, ((0, "begun"), (2, "step"), (600, "stop"))),
                ("killed, then paused, resumed and tidied", 2, ((0, "begun"), (2, "step"), (600, "pause"), (700, "resume"), (800, "tidy"))),
                ("the clock steps back", 5, ((0, "begun"), (3, "step"), (-60, "step"), (-58, "left"))),
                ("the clock steps back between sessions", 3, ((0, "begun"), (1, "left"), (-60, "begun"), (-58, "left")))):
            with self.subTest(name):
                self.fresh()
                self.at(0)
                job = self.start(max_minutes=30)
                for minutes, verb in history:
                    self.at(minutes)
                    self.lab.tidy() if verb == "tidy" else self.do(job, verb)
                self.assertEqual(self.status(job)["job"]["usage"]["minutes"], expected)

    def test_a_night_asleep_costs_no_more_than_one_long_step(self):
        with mock.patch.object(engine, "datetime", Clock), mock.patch.object(Clock, "today", Clock.today):
            job = self.start(max_minutes=60)
            self.do(job, "begun", "step")
            Clock.today += timedelta(hours=9)
            self.assertIsNone(self.lab.halt(self.lab.job(job, self.lab.jobs())))
            self.lab.note(job, "worker", event="left", because="x")
            self.assertEqual(self.status(job)["job"]["usage"]["minutes"], 20)

    def test_a_limit_or_a_wish_refuses_the_next_model_call(self):
        self.clock()
        for name, minutes, expected in (("begun", 0, None), ("begun pause", 0, "pause"), ("begun stop", 0, "stop"), ("begun pause stop", 0, "stop"), ("begun pause resume", 0, None),
                                        ("begun exhaust", 0, "attempts"), ("begun", 9.9, None), ("begun", 10, "minutes"), ("begun left begun", 9.9, None)):
            with self.subTest(name, minutes=minutes):
                self.fresh()
                self.at(0)
                job = self.start(1, max_minutes=10)
                self.do(job, *name.split())
                self.at(minutes)
                self.assertEqual(self.lab.call(job, "idea"), expected)
                self.assertEqual(self.status(job)["job"]["usage"]["model_calls"], int(expected is None))

    def test_a_pause_that_is_taken_back_does_not_restart_the_clock(self):
        self.clock()
        job = self.start(max_minutes=10)
        for minutes, verb in ((0, "begun"), (6, "pause"), (7, "resume")):
            self.at(minutes)
            self.do(job, verb)
        for minutes, expected in ((9.9, None), (10, "minutes")):  # Only looks: a counted call would be a line of the worker.
            self.at(minutes)
            self.assertEqual(self.lab.halt(self.lab.job(job, self.lab.jobs())), expected)

    def test_the_call_limit_is_exact_when_several_processes_ask(self):
        job = self.start(max_model_calls=23)
        found = [json.loads(process.communicate(timeout=60)[0]) for process in [self.process(CALLER, self.state, job) for _ in range(4)]]
        self.assertEqual((sum(made for made, _ in found), {why for _, why in found}), (23, {"calls"}))
        self.assertEqual(sum(line["kind"] == "call" for line in self.lines(job, "activity")), 23)

    def test_tokens_add_up(self):
        job = self.start()
        for given in ((3, 5), (10, 0)):
            self.lab.note(job, "tokens", input=given[0], output=given[1])
        self.assertEqual(self.status(job)["job"]["usage"]["tokens"], {"input": 13, "output": 5})

    def test_tidy_closes_what_a_killed_worker_left_open_and_nothing_else(self):
        jobs = {verbs: self.start(operation=verbs, mode="background") for verbs in ("begun step", "begun left", "pause", "begun pause", "begun stop")}
        for verbs, job in jobs.items():
            self.do(job, *verbs.split())
        before = {verbs: self.lines(job, "activity") for verbs, job in jobs.items()}
        self.lab.tidy()
        added = {verbs: [(line["kind"], line["event"]) for line in self.lines(job, "activity")[len(before[verbs]):]] for verbs, job in jobs.items()}
        left = [("worker", "left")]
        self.assertEqual(added, {"begun step": left, "begun left": [], "pause": [], "begun pause": left, "begun stop": left})
        after = self.everything()
        self.lab.tidy()
        self.assertEqual(self.everything(), after)
        with self.lab.worker_lock():
            self.assertEqual({verbs: self.status(job)["job"]["status"] for verbs, job in jobs.items()},
                             {"begun step": "waiting", "begun left": "waiting", "pause": "paused", "begun pause": "paused", "begun stop": "stopped"})

    def test_the_worker_takes_the_oldest_job_that_can_go_on(self):
        for verbs, taken in (("", True), ("begun waiting", True), ("begun left", True), ("pause resume", True), ("begun failed resume", True),
                             ("pause", False), ("begun failed", False), ("stop", False), ("begun ended", False), ("exhaust", False)):
            with self.subTest(verbs=verbs):
                self.fresh()
                self.start(operation="chat", mode="interactive")
                first, second = self.start(operation="first"), self.start(operation="second")
                self.do(first, *verbs.split())
                self.assertEqual(self.lab.next_job().id, first if taken else second)
        self.do(second, "changed")
        self.assertIsNone(self.lab.next_job())
        newest = self.start(operation="newest")
        self.assertEqual(self.lab.next_job().id, newest)

    def test_one_worker_per_workspace(self):
        with self.lab.worker_lock():
            with self.assertRaises(engine.LabError), self.lab.worker_lock():
                pass
            with mock.patch.dict(os.environ, {identity.OWNER_ENV: "ben"}), self.lab.worker_lock():
                pass
        with self.lab.worker_lock():
            pass


class Records(ControlCase):
    """What a crash can leave is found by watching the disk, not by knowing in which order the engine writes."""

    def setUp(self):
        super().setUp()
        for name in ("os.fsync", "lab.engine.time.sleep"):  # Thousands of states, so wait for nothing.
            patch = mock.patch(name)
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, files):
        shutil.rmtree(self.state, ignore_errors=True)
        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)

    def crashes(self, act, every=1):
        """Every state of the disk while ``act`` runs, with each line that is written cut at every byte."""
        states = [self.everything()]

        def see(real):
            def call(*given, **more):
                states.append(self.everything())
                try:
                    return real(*given, **more)
                finally:
                    states.append(self.everything())
            return call
        with mock.patch("os.fsync", see(lambda _: None)), mock.patch("os.replace", see(os.replace)):
            act()
        states.append(self.everything())
        found = []
        for before, after in zip(states, states[1:]):
            for path in after:
                old, new = before.get(path, b""), after[path]
                if path.name == "ledger.jsonl" and new != old:
                    whole = old[:old.rfind(b"\n") + 1]
                    self.assertTrue(new.startswith(whole))
                    found += [{**before, path: new[:cut]} for cut in range(len(whole), len(new) + 1) if (cut - len(whole)) % every == 0 or cut > len(new) - 3]
            found.append(after)
        return [state for number, state in enumerate(found) if state not in found[:number]]

    def acts(self):
        """One request for each kind of line, with letters of more than one byte."""
        return {"start": lambda job: service.start(self.state, "x", "Größe zählt 数", 2, "background", evaluator=self.stub),
                "refused": lambda job: service.propose(self.state, "x", job, "Größe zählt 数", REFUSED, True, evaluator=self.stub),
                "attempt": lambda job: service.propose(self.state, "x", job, "Größe zählt 数", GOOD, True, evaluator=self.stub),
                "control": lambda job: service.control(self.state, "x", job, "pause", "Größe zählt 数", evaluator=self.stub)}

    def written(self, field, value):
        """How many whole lines in all records say so. A line without its end was never answered."""
        return sum(json.loads(line).get(field) == value for path, content in self.everything().items() if path.name == "ledger.jsonl" for line in content.split(b"\n")[:-1])

    def each(self, name, states, check):
        """Check every state and show the first bad one, not thousands."""
        bad = []
        for number, state in enumerate(states):
            self.put(state)
            try:
                check()
            except AssertionError as problem:
                bad.append((number, str(problem)))
        self.assertEqual(bad[:1], [], f"{name}: {len(bad)} of {len(states)} states")

    def test_a_crash_at_any_byte_loses_nothing_and_a_repeat_is_done_once(self):
        for name, act in self.acts().items():
            self.fresh()
            job = self.start(2, "first")
            self.do(job, "pause", "resume")
            states = self.crashes(lambda: act(job))
            self.assertGreater(len(states), 150)

            def check():
                self.assertEqual((self.code(self.status(job)), self.status()["totals"]["damaged_jobs"]), (None, 0))
                calls, begun = len(self.stub.calls()), self.written("kind", "attempt")
                self.assertIsNone(act(job)["error"])
                self.assertEqual((self.written("operation_id", "x"), self.status()["totals"]["damaged_jobs"]), (1, 0))
                if name == "attempt":  # Written before the crash means never calculated again.
                    self.assertEqual([line["kind"] for line in self.lines(job)], ["start", "attempt", "result"])
                    self.assertEqual(len(self.stub.calls()) - calls, 1 - begun)
                self.assertIsNone(self.control("later", job, "stop")["error"])  # And a further line.
                self.assertEqual(self.status(job)["job"]["status"], "stopped")
            with self.subTest(name):
                self.each(name, states, check)

    def test_a_second_crash_right_after_the_first(self):
        """The first crash falls between the line and the head. The next line is then cut as well."""
        for name in ("refused", "control"):
            self.fresh()
            job, act = self.start(2, "first"), self.acts()[name]
            again = {"refused": lambda: self.propose("y", job, REFUSED), "control": lambda: self.control("y", job, "resume")}[name]
            states = []
            for state in self.crashes(lambda: act(job), every=60):
                self.put(state)
                states += self.crashes(again, every=60)

            def check():
                self.assertEqual(self.status()["totals"]["damaged_jobs"], 0)
                self.assertIsNone(again()["error"])
                self.assertEqual(self.written("operation_id", "y"), 1)
            with self.subTest(name):
                self.each(name, states, check)

    def test_a_line_that_was_already_counted_and_is_cut_is_damage(self):
        for name in ("refused", "control"):
            self.fresh()
            job = self.start(2, "first")
            self.acts()[name](job)
            whole = self.everything()
            path = next(self.state.glob("research/*/*/activity/ledger.jsonl" if name == "control" else "research/*/*/ledger.jsonl"))
            content = whole[path]
            for cut in range(content[:-1].rfind(b"\n") + 1, len(content)):
                with self.subTest(name, cut=cut):
                    self.put({**whole, path: content[:cut]})
                    for found in (self.status(job), self.control("s", job, "stop"), self.propose("p", job), self.begin(1, "n")):
                        self.assertEqual(self.code(found), "record_damaged")
                    self.assertEqual(self.everything(), {**whole, path: content[:cut]})

    def test_other_changes_are_damage_in_both_ledgers(self):
        job = self.start()
        self.do(job, "pause", "resume")
        self.propose("a", job)
        whole = self.everything()
        for path in (path for path in whole if path.name == "ledger.jsonl"):
            lines, head = whole[path].splitlines(keepends=True), path.with_name("head.json")
            for name, change in {"edited": {path: whole[path].replace(b'"seq":2', b'"seq":2 ')}, "first line gone": {path: b"".join(lines[1:])}, "last line gone": {path: b"".join(lines[:-1])},
                                 "order": {path: b"".join(reversed(lines))}, "repeated": {path: whole[path] + lines[-1]}, "empty": {path: b""}, "head unreadable": {head: b"{"},
                                 "head of another record": {head: b'{"count":1,"last":"' + b"0" * 64 + b'"}'}}.items():
                with self.subTest(name, part=path.parent.name[:8]):
                    self.put({**whole, **change})
                    self.assertEqual((self.code(self.status(job)), self.status()["totals"]["damaged_jobs"]), ("record_damaged", 1))

    def test_a_result_is_recorded_once_when_the_head_cannot_be_replaced(self):
        """On Windows a scanner can hold the head longer than the engine waits. The line is already written then."""
        job, real = self.start(), os.replace

        def stuck(source, target):
            if self.lines(job)[-1]["kind"] == "result" and self.lines(job)[-1]["status"] == "ok":
                raise PermissionError
            real(source, target)
        with mock.patch("os.replace", stuck):
            self.assertEqual(self.code(self.propose("a", job)), "storage_unavailable")
            self.assertEqual(self.code(self.propose("a", job)), "storage_unavailable")  # Nobody gets a line as an answer that the head does not know.
        self.assertIsNone(self.propose("a", job)["error"])
        self.assertEqual([line["status"] for line in self.lines(job) if line["kind"] == "result"], ["ok"])

    def test_an_answered_line_never_vanishes_unnoticed_after_a_failed_head_write(self):
        acts = {"start": lambda job: self.begin(1, "x"), "attempt": lambda job: self.propose("x", job), "refused": lambda job: self.propose("x", job, REFUSED),
                "stop": lambda job: self.control("x", job, "stop")}
        for name, act in acts.items():
            with self.subTest(name):
                self.fresh()
                job = self.start()
                with mock.patch("os.replace", side_effect=PermissionError), mock.patch("time.sleep"):
                    self.assertEqual(self.code(act(job)), "storage_unavailable")
                self.assertIsNone(self.code(act(job)))
                whole = self.everything()
                path = max((path for path in whole if path.name == "ledger.jsonl"), key=lambda path: (b'"operation_id":"x"' in whole[path], path.parent.name == "activity"))
                for cut in (whole[path][:-1], b"".join(whole[path].splitlines(keepends=True)[:-1])):
                    self.put({**whole, path: cut})
                    self.assertEqual(self.status()["totals"]["damaged_jobs"], 1)


@unittest.skipUnless((EARLIER / "lab" / "engine.py").is_file(), "Set LAB_TEST_EARLIER to a copy of the version before background jobs.")
class Versions(ControlCase):
    def old(self, *requests):
        """Answers of the earlier version, from a process of its own."""
        self.state.mkdir(exist_ok=True)
        said = self.process(OLD, self.state, root=EARLIER).communicate(json.dumps(requests), timeout=60)[0]
        return [json.loads(line) for line in said.splitlines()]

    def same(self, old, new):
        for name in ("job_id", "objective", "status", "created_at", "updated_at", "attempts", "budget_remaining", "experiments", "uncounted_proposals", "next_action"):
            self.assertEqual(old["job"][name], new["job"][name], name)
        self.assertEqual(old["job"]["evidence"], new["job"]["evidence"])

    def test_a_job_of_the_earlier_version_goes_on_here(self):
        started = self.old(("start", ("s", "Momentum", 4)))[0]
        job = started["job"]["job_id"]
        requests = [("propose", ("a", job, "h", GOOD)), ("propose", ("b", job, "h", REFUSED)), ("propose", ("c", job, "h", GOOD)), ("propose", ("d", job, "h", "Std($close,5)"))]
        answers = self.old(*requests, ("status", (job,)))
        self.same(answers[-1], self.status(job))
        self.assertEqual(self.status(job)["job"]["mode"], "interactive")
        for (_, given), before in zip(requests, answers):
            again = self.propose(given[0], job, given[3], worker=False)
            self.assertTrue(again["operation"]["replayed"])
            self.same(before, again)
        self.assertEqual(self.start(4, "s", mode="interactive"), job)
        self.assertEqual(self.code(self.control("a", job, "pause")), "operation_conflict")
        self.do(job, "pause")
        self.assertEqual(self.code(self.propose("e", job, OTHER, worker=False)), "job_paused")
        self.do(job, "resume")
        self.assertEqual(self.propose("e", job, OTHER, worker=False)["job"]["attempts"]["used"], 3)

    def test_the_earlier_version_reads_what_this_one_wrote(self):
        self.state.mkdir()
        chat, background = self.start(operation="s", mode="interactive"), self.start(operation="b")
        self.propose("a", chat, worker=False)
        self.propose("w", background, OTHER)
        self.do(background, "begun", "pause")
        listed, one, other, again = self.old(("status", ()), ("status", (chat,)), ("status", (background,)), ("propose", ("a", chat, "h", GOOD)))
        self.assertEqual((listed["error"], listed["totals"]), (None, self.status()["totals"]))
        self.same(one, self.status(chat))
        self.assertEqual((other["error"], other["job"]["attempts"], again["operation"]["replayed"]), (None, {"used": 1, "limit": 3}, True))
        self.same(self.old(("propose", ("c", chat, "h", "$high")))[0], self.status(chat))


if __name__ == "__main__":
    unittest.main()

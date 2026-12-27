"""The background worker: it starts, watches and ends its child, and the real RD-Agent loop with a scripted model.

The second half needs two host programs and is skipped without them: LAB_TEST_WORKER_PYTHON (RD-Agent) and LAB_TEST_PYTHON (Qlib).
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests"), str(ROOT / "behavior_tests")]
from kit import identity  # noqa: E402
from lab import engine, service, worker  # noqa: E402
import lab_fixture  # noqa: E402
import scripted_model  # noqa: E402
import search_support  # noqa: E402

KEY = "sk-test-0123456789"
RD_AGENT, QLIB = os.environ.get("LAB_TEST_WORKER_PYTHON"), os.environ.get("LAB_TEST_PYTHON")
# The supervisor in a process of its own, with another child if one is named. Its first line is its process ID.
SUPERVISOR = """
import os, sys
sys.path.insert(0, sys.argv[1])
from lab import worker
print(os.getpid(), flush=True)
if sys.argv[2]:
    worker.CHILD, worker.prepared = sys.argv[2], lambda: None
worker.main(sys.argv[3:])
"""
# A child without RD-Agent. The model name says what it does.
CHILD = """
import json, os, subprocess, sys, time
sys.path[:0] = [%r, %r]
from lab import engine, service, worker
from lab_fixture import Stub
task = worker.receive()
state, way = service.state_dir(), task["model"]
lab, stub = engine.Lab(state), Stub(state)
with open(state / "children.txt", "a") as out:
    out.write(json.dumps({"pid": os.getpid(), "argv": sys.argv, "environment": dict(os.environ), "task": task}) + "\\n")
if way == "die-early":
    os._exit(7)
if way == "never-begins":
    time.sleep(600)
lab.note(task["job"], "worker", event="begun", provider={"model": way, "address": "x"}, components=[])
if way == "die":
    os._exit(7)
if way == "hang-idea":
    lab.note(task["job"], "worker", event="step", phase="idea", round=1)
    (state / "below.txt").write_text(str(os.getpid()))
    time.sleep(600)
if way == "slow-exit":
    lab.note(task["job"], "worker", event="failed", because="My own words.")
    time.sleep(6)
    os._exit(0)
if way == "quiet":
    os._exit(0)
def propose(evaluator=stub):
    number = len(lab.job(task["job"], lab.jobs()).entries)
    return service.propose(state, f"op-{task['job']}-{number}", task["job"], "h", f"$close/Ref($close,{number})-1", worker=True, evaluator=evaluator)
if way == "one-then-die":
    propose()
    os._exit(7)
if way in ("hang", "die-inside"):
    def inside(_):
        if way == "die-inside":
            os._exit(7)
        below = subprocess.Popen([sys.executable, "-c", "import os, time; print(os.getpid(), flush=True); time.sleep(600)"], stdout=subprocess.PIPE)
        with open(state / "below.txt", "w") as out:
            out.write(below.stdout.readline().decode())
        time.sleep(600)
    propose(Stub(state, inside))
while not (reason := lab.halt(lab.job(task["job"], lab.jobs()))):
    propose()
event, because = worker.ending(lab.job(task["job"], lab.jobs()), reason)
lab.note(task["job"], "worker", event=event, because=because)
""" % (str(ROOT), str(ROOT / "tests"))


def alive(pid):
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    import ctypes
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(kernel.OpenProcess(0x100000, False, pid))
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258  # Still running.
    finally:
        kernel.CloseHandle(handle)


def until(call, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := call():
            return found
        time.sleep(0.05)
    raise AssertionError(f"It did not happen within {seconds} seconds.")


def gone(pids):
    """Killed processes run no code, but a large one takes a moment to disappear."""
    until(lambda: not any(map(alive, pids)), 5)


class WorkerCase(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(prefix="jw", ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state = Path(held.name)
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab", "JARVIS_STATE_DIR": str(self.state),
                                             worker.PYTHON_ENV: sys.executable, worker.KEY_ENV: KEY}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def supervise(self, *given, child=""):
        process = subprocess.Popen([sys.executable, "-B", "-c", SUPERVISOR, str(ROOT), str(child), *given], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait, 30)
        self.addCleanup(process.kill)
        process.real = int(process.stdout.readline())
        return process

    def activity(self, job):
        lab = engine.Lab(self.state)
        return lab.job(job, lab.jobs()).done

    def events(self, job):
        return [(entry["event"], entry.get("because")) for entry in self.activity(job) if entry["kind"] == "worker" and entry["event"] != "step"]

    def study(self, operation="study", attempts=3, **panel):
        """A background search on a registered dataset."""
        registry = self.state / "datasets.json"
        if not registry.is_file():
            registry.write_text("{}", encoding="utf-8")
            os.environ["JARVIS_DATASETS_FILE"] = str(registry)
            search_support.register(self.state, registry, "made-up", *search_support.with_holdout(search_support.panel(**panel)))
        found = service.start(self.state, operation, "Which score says something?", attempts, "background", study={"dataset_id": "made-up", "method": search_support.PORTFOLIO})
        self.assertIsNone(found["error"])
        return found["job"]["job_id"]

    def control(self, job, action):
        found = service.control(self.state, f"{action}-{time.monotonic()}", job, action)
        self.assertIsNone(found["error"])


class WithoutResearchData(WorkerCase):
    def test_the_worker_starts_for_a_search_on_a_registered_dataset_only(self):
        with self.assertRaises(SystemExit):
            worker.prepared()
        job = self.study()
        with mock.patch.object(worker, "say") as said:
            worker.prepared()
        self.assertIn("Only searches on registered datasets", said.call_args[0][0])
        self.control(job, "stop")
        with self.assertRaises(SystemExit):
            worker.prepared()

    def test_such_a_search_does_not_wait_behind_a_job_that_cannot_be_calculated(self):
        service.start(self.state, "older", "Momentum", 2, "background", evaluator=lab_fixture.Stub(self.state))
        job = self.study()
        self.assertEqual(engine.Lab(self.state).next_job().id, job)


class Supervisor(WorkerCase):
    def setUp(self):
        super().setUp()
        self.child = self.state / "child.py"
        self.child.write_text(CHILD, encoding="utf-8")
        listening = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listening.close)
        self.port = listening.getsockname()[1]
        os.environ.update({worker.URL_ENV: f"http://127.0.0.1:{self.port}/v1", worker.MODEL_ENV: "good"})
        for name, value in {"CHILD": self.child, "LOOK": 0.05, "IDLE": 0.05, "RETRY": 0.05, "say": lambda _: None}.items():
            patch = mock.patch.object(worker, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def start(self, operation="start", attempts=3, **limits):
        found = service.start(self.state, operation, "Momentum", attempts, "background", evaluator=lab_fixture.Stub(self.state), **limits)
        self.assertIsNone(found["error"])
        return found["job"]["job_id"]

    def once(self, model="good"):
        os.environ[worker.MODEL_ENV] = model
        lab = engine.Lab(self.state)
        with lab.worker_lock():
            worker.work(lab, sys.executable, once=True)

    def job(self, job):
        return service.status(self.state, job, evaluator=lab_fixture.Stub(self.state))["job"]

    def children(self):
        path = self.state / "children.txt"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def below(self):
        """The process that the hanging child started, once it runs."""
        path = self.state / "below.txt"
        return until(lambda: path.is_file() and path.read_text().strip() and int(path.read_text()))

    def starts(self):
        return len(lab_fixture.Stub(self.state).calls())

    def test_it_works_off_all_jobs_oldest_first_and_ends(self):
        jobs = [self.start("a"), self.start("b", 1)]
        self.once()
        self.assertEqual([entry["task"]["job"] for entry in self.children()], jobs)
        self.assertEqual([(self.job(job)["status"], self.job(job)["attempts"]["used"]) for job in jobs], [("exhausted", 3), ("exhausted", 1)])
        self.assertEqual(self.events(jobs[1]), [("begun", None), ("ended", "All 1 attempts are used.")])
        self.assertEqual(self.starts(), 4)

    def test_the_child_gets_the_key_on_its_input_only_and_nothing_of_the_person(self):
        self.start(attempts=1)
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://proxy", "https_proxy": "http://proxy", "OPENAI_API_KEY": "other-secret", "JARVIS_DATASETS_FILE": "x"}):
            self.once()
        child, = self.children()
        self.assertEqual(child["task"]["key"], KEY)
        given = child["environment"]
        for hidden in (KEY, "other-secret", "http://proxy"):
            self.assertNotIn(hidden, json.dumps([given, child["argv"]]))
        self.assertEqual({name for name in given if name.startswith("JARVIS_")}, {"JARVIS_STATE_DIR", "JARVIS_PRINCIPAL", "JARVIS_WORKSPACE", "JARVIS_CLIENT", "JARVIS_MODEL"})
        folder = engine.Lab(self.state).folder / "worker" / child["task"]["job"]
        self.assertTrue(all(Path(given[name]).is_relative_to(folder) for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "LOG_TRACE_PATH", "WORKSPACE_PATH")))
        for path in self.state.rglob("*"):
            if path.is_file() and path.name != "children.txt":
                self.assertNotIn(KEY.encode(), path.read_bytes(), path)

    def test_one_worker_per_workspace(self):
        with engine.Lab(self.state).worker_lock():
            second = self.supervise("--once", child=self.child)
            self.assertEqual(second.wait(60), 1)
            self.assertIn("A worker is already running for this workspace. Nothing was started.", second.stdout.read())

    def test_settings_that_cannot_work_are_said_at_the_start(self):
        for change, words in (({"JARVIS_POLICY_FILE": "x"}, "access policy"), ({worker.PYTHON_ENV: ""}, "JARVIS_WORKER_PYTHON"), ({identity.OWNER_ENV: "Ana"}, "JARVIS_PRINCIPAL")):
            with mock.patch.dict(os.environ, change):
                process = self.supervise("--once", child=self.child)
                said = process.communicate(timeout=60)[0]
            self.assertEqual((process.returncode, words in said, "Traceback" in said), (1, True, False), said)

    def test_a_missing_calculation_is_said_before_the_model_is_asked(self):
        self.start()
        said = (process := self.supervise("--once")).communicate(timeout=60)[0]
        self.assertEqual((process.returncode, engine.DATA_ENV in said, "Traceback" in said, self.events(self.start("b"))), (1, True, False, []), said)

    def test_a_job_that_cannot_begin_does_not_hold_up_the_next(self):
        first, second = self.start("a"), self.start("b")
        (engine.Lab(self.state).folder / "worker").mkdir()
        (engine.Lab(self.state).folder / "worker" / first).write_text("in the way")
        os.environ[worker.MODEL_ENV] = "good"
        self.once()
        self.assertEqual(self.job(first)["status"], "failed")
        self.assertIn("could not begin", self.events(first)[-1][1])
        self.assertEqual(self.job(second)["status"], "exhausted")

    def test_a_damaged_record_is_said_before_the_model_is_asked(self):
        bad, good = self.start("a"), self.start("b")
        next(self.state.glob(f"research/*/*-{bad}/ledger.jsonl")).write_bytes(b"x\n")
        self.once()
        self.assertEqual((self.job(good)["status"], self.children()), ("failed", []))
        self.assertIn("changed or cut off", self.job(good)["worker"]["problem"])

    def test_a_model_problem_that_is_over_is_not_shown_any_more(self):
        jobs = [self.start("a"), self.start("b")]
        with mock.patch.dict(os.environ, {worker.URL_ENV: ""}):
            self.once()
        self.assertIsNone(self.job(jobs[1])["worker"]["problem"])  # No worker lives, so nobody looks again.
        lab, seen = engine.Lab(self.state), []
        with mock.patch.object(worker, "session", lambda lab, job, *_: (seen.append([self.job(other)["waiting_for"] for other in jobs]), lab.control(job.id, job.id, "stop"), 0)[2]):
            with lab.worker_lock():
                worker.work(lab, sys.executable, once=True)
        self.assertEqual(seen[0], ["worker", "worker"])

    def test_a_step_that_hangs_is_closed_long_before_the_limits(self):
        job = self.start(max_minutes=1440)
        with mock.patch.object(worker, "STUCK", 1):
            self.once("hang-idea")
        self.assertEqual((self.job(job)["status"], len(self.children())), ("failed", 3))

    def test_a_model_that_hangs_is_given_up_sooner_than_a_calculation(self):
        job = self.start()
        with mock.patch.object(worker, "ANSWER", 0.5):
            threading.Thread(target=lambda: (self.below(), self.control(job, "pause")), daemon=True).start()
            began = time.monotonic()
            self.once("hang-idea")
        self.assertEqual(self.job(job)["status"], "paused")
        self.assertLess(time.monotonic() - began, 30)

    @unittest.skipUnless(worker.WINDOWS, "Only Windows starts the child frozen.")
    def test_a_worker_killed_before_the_child_has_its_job_leaves_nothing(self):
        code = ("import subprocess, sys, time; from lab import worker; bound = sys.argv[1] == 'yes' and worker.bind(); "
                "child = subprocess.Popen([sys.executable, '-c', '1'], creationflags=subprocess.CREATE_NO_WINDOW | 0x4); print(child.pid, bound, flush=True); time.sleep(600)")

        def alive(pid):
            return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True).stdout
        for bound in ("yes", "no"):
            parent = subprocess.Popen([sys.executable, "-B", "-c", code, bound], cwd=ROOT, stdout=subprocess.PIPE, text=True)
            pid, said = parent.stdout.readline().split()
            self.assertEqual(said, str(bound == "yes"))
            self.assertTrue(alive(pid))
            parent.kill()
            parent.wait(30)
            parent.stdout.close()
            deadline = time.monotonic() + 10
            while alive(pid) and time.monotonic() < deadline and bound == "yes":
                time.sleep(0.1)
            left = alive(pid)
            if left:
                os.kill(int(pid), signal.SIGTERM)
            self.assertEqual(left, bound == "no")  # The second round shows that the test would notice.

    @unittest.skipUnless(worker.WINDOWS, "The memory is limited on Windows only.")
    def test_the_memory_of_a_child_is_limited(self):
        for limit, right in ((8 << 30, True), (200 << 20, False)):
            with mock.patch.object(worker, "MEMORY", limit):
                tree = worker.Tree([sys.executable, "-c", "x = bytearray(400 << 20)"], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(tree.end)
            self.assertEqual(tree.process.wait(60) == 0, right)

    def test_a_missing_or_foreign_model_leaves_jobs_waiting_and_costs_nothing(self):
        jobs = [self.start("a"), self.start("b")]
        with socket.create_server(("127.0.0.1", 0)) as closed:
            free = closed.getsockname()[1]
        for url in ("", "http://example.com/v1", "http://127.0.0.1.example.com/v1", "http://10.0.0.1:80/v1", "http://127.0.0.1@example.com/v1", "http://me:secret@127.0.0.1/v1",
                    "ftp://127.0.0.1/v1", "127.0.0.1:80", "http://127.0.0.1:99999/v1", f"http://127.0.0.1:{self.port}/v1?key=secret", f"http://127.0.0.1:{free}/v1"):
            with mock.patch.dict(os.environ, {worker.URL_ENV: url}):
                self.once()
                self.once()  # The same problem is written once.
                with engine.Lab(self.state).worker_lock():
                    for job in jobs:
                        found = self.job(job)
                        self.assertEqual((found["status"], found["waiting_for"], found["usage"]["model_calls"]), ("waiting", "provider", 0), url)
                        self.assertNotIn("secret", json.dumps(found))
        self.assertEqual((self.children(), len(self.events(jobs[0])), len(self.events(jobs[1]))), ([], 3, 3))
        self.once()
        self.assertEqual([self.job(job)["status"] for job in jobs], ["exhausted", "exhausted"])

    def test_three_failures_without_progress_need_the_person(self):
        for way in ("die", "die-early", "quiet"):
            job = self.start(way)
            before = len(self.children())
            self.once(way)
            found = self.job(job)
            self.assertEqual((found["status"], found["next_action"], len(self.children()) - before), ("failed", "resume_research", 3), way)
            self.assertIn("3 times in a row", found["worker"]["problem"])
            self.assertEqual([child["task"]["fresh"] for child in self.children()[before:]], [False, False, True])
            self.once(way)
            self.assertEqual(len(self.children()) - before, 3)  # It rests until the person resumes it.
            self.control(job, "resume")
            self.once()
            self.assertEqual(self.job(job)["status"], "exhausted")

    def test_failures_with_progress_go_on(self):
        job = self.start(attempts=5)
        self.once("one-then-die")
        self.assertEqual((self.job(job)["status"], self.job(job)["attempts"]["used"], len(self.children())), ("exhausted", 5, 5))

    def test_a_child_that_dies_in_every_calculation_does_not_use_up_the_job(self):
        job = self.start(attempts=5)
        self.once("die-inside")
        self.assertEqual((self.job(job)["status"], self.job(job)["attempts"]["used"], self.starts()), ("failed", 3, 3))

    def running(self, job, *given):
        """A supervisor whose child hangs in a calculation. Returns (supervisor, processes below it)."""
        os.environ[worker.MODEL_ENV] = "hang"
        process = self.supervise(*given, child=self.child)
        pids = [self.below(), self.children()[-1]["pid"]]
        self.assertTrue(all(map(alive, pids)))
        self.assertEqual(self.job(job)["status"], "running")
        return process, pids

    def test_a_stop_ends_the_child_and_its_calculation_at_once(self):
        job = self.start(attempts=1)  # Also the last attempt can be stopped.
        process, pids = self.running(job, "--once")
        self.control(job, "stop")
        began = time.monotonic()
        self.assertEqual(process.wait(20), 0)
        self.assertLess(time.monotonic() - began, 10)
        gone(pids)
        found = self.job(job)
        self.assertEqual((found["status"], found["attempts"]["used"], found["experiments"][0]["status"], self.starts()), ("stopped", 1, "interrupted", 1))
        self.assertEqual(self.events(job)[-1], ("left", "The person stopped the job."))

    def test_nothing_goes_on_without_the_supervisor(self):
        job = self.start()
        process, pids = self.running(job)
        os.kill(process.real, getattr(signal, "SIGKILL", signal.SIGTERM))  # On Windows this ends the process at once, too.
        until(lambda: not any(map(alive, pids)), 10)
        self.once()  # The next worker closes the open session and goes on.
        self.assertEqual((self.job(job)["status"], self.starts()), ("exhausted", 3))
        self.assertEqual([event for event, _ in self.events(job)], ["begun", "left", "begun", "ended"])

    def test_ctrl_c_closes_the_session_and_the_job_goes_on_later(self):
        job = self.start()
        process, pids = self.running(job)
        os.kill(process.pid, getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        self.assertIn("The worker is closed.", process.communicate(timeout=30)[0])
        gone(pids)
        self.assertEqual((process.returncode, self.events(job)[-1]), (0, ("left", "The worker was closed. The job goes on with the next one.")))
        self.assertEqual(self.job(job)["status"], "waiting")
        self.once()
        self.assertEqual((self.job(job)["status"], self.starts()), ("exhausted", 3))

    def test_a_child_that_ignores_a_pause_or_a_limit_is_closed_in_the_end(self):
        job = self.start("pause")
        with mock.patch.object(worker, "GRACE", 0.5):
            threading.Thread(target=lambda: (self.below(), self.control(job, "pause")), daemon=True).start()
            self.once("hang")
            self.assertEqual((self.job(job)["status"], self.events(job)[-1]), ("paused", ("left", "The job was paused.")))
            late, below = self.start("late", max_minutes=1), self.state / "below.txt"
            below.unlink()
            with mock.patch.object(engine.Lab, "halt", staticmethod(lambda found: "minutes" if found.id == late and below.is_file() else None)):
                self.once("hang")
        self.assertEqual((self.job(late)["status"], self.job(late)["ended_because"]), ("finished", "The time limit of 1 minutes was reached."))
        self.assertEqual(self.starts(), 2)

    def test_a_child_that_never_begins_is_closed(self):
        job = self.start()
        with mock.patch.object(worker, "LOADING", 0.5):
            self.once("never-begins")
        self.assertEqual(self.job(job)["status"], "failed")
        gone([child["pid"] for child in self.children()])

    def test_a_child_that_closed_its_session_may_take_its_time(self):
        job = self.start()
        with mock.patch.object(worker, "LOADING", 5):
            self.once("slow-exit")
        self.assertEqual((self.events(job), len(self.children())), ([("begun", None), ("failed", "My own words.")], 1))

    def test_a_pause_that_was_taken_back_closes_nothing(self):
        job, seen = self.start(), []

        def halt(found):  # A pause that is seen once, then resumed.
            seen.append(found)
            return "pause" if len(seen) == 1 else "minutes" if len(seen) > 30 else None
        with mock.patch.object(worker, "GRACE", 0.2), mock.patch.object(worker, "LOADING", 60), mock.patch.object(engine.Lab, "halt", staticmethod(halt)), \
                mock.patch.object(worker, "Tree", wraps=worker.Tree) as trees:
            self.once("never-begins")
        self.assertEqual(trees.call_count, 1)
        self.assertEqual(self.events(job), [("ended", "The time limit of 60 minutes was reached.")])

    def test_a_child_ends_when_its_input_ends(self):
        """What ends the child without a supervisor on systems other than Windows."""
        child = subprocess.Popen([sys.executable, "-B", str(self.child)], stdin=subprocess.PIPE, start_new_session=True)
        self.addCleanup(child.wait, 30)
        self.addCleanup(child.kill)
        child.stdin.write(json.dumps({"model": "never-begins"}).encode() + b"\n")
        child.stdin.flush()
        until(self.children)
        self.assertIsNone(child.poll())
        child.stdin.close()
        self.assertNotEqual(child.wait(10), 0)

    def test_the_guard_lets_only_the_model_and_the_calculation_through(self):
        code = f"""
import asyncio, os, socket, subprocess, sys
sys.path.insert(0, {str(ROOT)!r})
from lab import worker
worker.guard("127.0.0.1", {self.port}, sys.executable)
def refused(call):
    try:
        call()
    except PermissionError:
        return True
    except OSError:
        pass
    return False
print([refused(call) for call in (
    lambda: socket.create_connection(("127.0.0.1", {self.port}), 1), lambda: subprocess.run([sys.executable, "-m", "lab.evaluate", "x"], capture_output=True), lambda: asyncio.run(asyncio.sleep(0)),
    lambda: socket.create_connection(("127.0.0.1", {self.port} - 1), 1), lambda: socket.create_connection(("192.0.2.1", {self.port}), 1), lambda: socket.getaddrinfo("example.com", 80),
    lambda: socket.gethostbyname("example.com"), lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 53)),
    lambda: subprocess.run(["git", "--version"]), lambda: subprocess.run([sys.executable + "x"]), lambda: os.system("exit 0"),
    lambda: subprocess.run([sys.executable, "-c", "pass"]), lambda: subprocess.run([sys.executable, "-m", "lab.evaluate", "x"], executable=os.environ.get("COMSPEC", "/bin/sh")),
    # Linux from Python 3.14 on. The event alone shows it on every system.
    lambda: sys.audit("os.posix_spawn", sys.executable, [sys.executable, "-c", "pass"], {{}}), lambda: sys.audit("os.posix_spawn", "/bin/sh", [sys.executable, "-m", "lab.evaluate", "x"], {{}}),
    lambda: sys.audit("os.posix_spawn", os.fsencode(sys.executable), [sys.executable, "-m", "lab.evaluate", "x"], {{}}))])
"""
        done = subprocess.run([sys.executable, "-B", "-c", code], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.splitlines()[-1:], [str([False] * 3 + [True] * 12 + [False])], done.stdout + done.stderr)


@unittest.skipUnless(RD_AGENT and QLIB, "Set LAB_TEST_WORKER_PYTHON and LAB_TEST_PYTHON to run the real loop.")
class RealLoop(WorkerCase):
    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory(prefix="jd", ignore_cleanup_errors=True)
        cls.addClassCleanup(held.cleanup)
        cls.data = lab_fixture.data(Path(held.name) / "data")

    def setUp(self):
        super().setUp()
        # Stands before Qlib's Python and writes down each start, so starts are counted and not derived from the records.
        self.started = self.state / "started.txt"
        program = self.state / ("qlib.cmd" if worker.WINDOWS else "qlib.sh")
        program.write_text(f'@echo off\necho %*>>"{self.started}"\n"{QLIB}" %*\n' if worker.WINDOWS else f'#!/bin/sh\necho "$@" >>"{self.started}"\n"{QLIB}" "$@"\n')
        program.chmod(0o755)
        os.environ.update({worker.PYTHON_ENV: RD_AGENT, engine.PYTHON_ENV: str(program), engine.DATA_ENV: str(self.data)})
        self.said = self.state / "model.jsonl"
        model = scripted_model.server(self.said)
        threading.Thread(target=model.serve_forever, daemon=True).start()
        self.addCleanup(model.server_close)
        self.addCleanup(model.shutdown)
        os.environ.update({worker.URL_ENV: f"http://127.0.0.1:{model.server_address[1]}/v1", worker.MODEL_ENV: "scripted"})

    def start(self, attempts=3, operation="start", **limits):
        found = service.start(self.state, operation, "Does short-term momentum survive costs?", attempts, "background", **limits)
        self.assertIsNone(found["error"])
        return found["job"]["job_id"]

    def job(self, job):
        return service.status(self.state, job)["job"]

    def asked(self):
        return [json.loads(line) for line in self.said.read_text(encoding="utf-8").splitlines()] if self.said.is_file() else []

    def starts(self):
        return sum("lab.evaluate" in line for line in self.started.read_text().splitlines()) if self.started.is_file() else 0

    def finish(self, process, code=0):
        said = process.communicate(timeout=240)[0]
        logs = "".join(path.read_text(encoding="utf-8", errors="replace")[-3000:] for path in self.state.glob("research/*/worker/*/worker.log"))
        self.assertEqual(process.returncode, code, said + logs)
        return said

    def once(self):
        return self.finish(self.supervise("--once"))

    def tree(self, process):
        """[(process ID, command)] of everything below the supervisor."""
        code = "import json, psutil, sys; print(json.dumps([(p.pid, ' '.join(p.cmdline())) for p in psutil.Process(int(sys.argv[1])).children(recursive=True)]))"
        return json.loads(subprocess.run([RD_AGENT, "-c", code, str(process.real)], capture_output=True, text=True, timeout=60).stdout or "[]")

    def calculating(self, process):
        """Wait for a calculation and hold the processes that belong to it."""
        def look():
            found = self.tree(process) if self.starts() else []
            return found if any("lab.evaluate" in command for _, command in found) else None
        return until(look, 120)

    def exact(self, job, statuses):
        """Every attempt was started once, and the job ended by its limit."""
        found = self.job(job)
        self.assertEqual([item["status"] for item in found["experiments"]], statuses)
        self.assertEqual((found["status"], found["attempts"]["used"], self.starts()), ("exhausted", len(statuses), len(statuses)))
        self.assertEqual(found["usage"]["model_calls"], len(self.asked()))
        operations = [entry["operation_id"] for entry in engine.Lab(self.state).job(job, engine.Lab(self.state).jobs()).of("attempt", "refused", "duplicate")]
        self.assertEqual(len(operations), len(set(operations)))
        # A resumed loop repeats its request and does not propose the same idea again.
        self.assertEqual(len(operations), len({item["hypothesis"] for item in found["experiments"] + found["uncounted_proposals"]}))
        return found

    def test_a_whole_job_and_what_the_next_one_learns(self):
        job = self.start()
        self.once()
        found = self.exact(job, ["ok"] * 3)
        self.assertEqual([item["kind"] for item in found["uncounted_proposals"]], ["duplicate", "refused"])
        self.assertEqual([event for event, _ in self.events(job)], ["begun", "ended"])
        self.assertEqual({entry["phase"] for entry in self.activity(job) if entry.get("event") == "step"}, {"idea", "experiment", "calculation", "feedback"})
        self.assertEqual(found["usage"]["tokens"], {"input": 11 * len(self.asked()), "output": 7 * len(self.asked())})
        self.assertEqual({item["origin"] for item in found["worker"]["components"]}, {"rd-agent", "jarvis", "scripted"})
        self.assertEqual(found["worker"]["provider"], {"model": "scripted", "address": os.environ[worker.URL_ENV][7:-3]})
        # The reasons are in every later question, not only in the next.
        ideas = [line["asked"] for line in self.asked() if line["kind"] == "idea"]
        refusal = found["uncounted_proposals"][1]["reason"]
        for number, asked in enumerate(ideas):
            self.assertEqual(asked.count("Observation: duplicate: This formula already has a result.") > 0, number >= 2, number)
            self.assertEqual(f"Observation: refused: {refusal}" in asked, number >= 3, number)
        # The key was used and is in no file: no log, no session, no record.
        self.assertTrue(all(line["key_sent"] for line in self.asked()))
        files = [path for path in self.state.rglob("*") if path.is_file()]
        self.assertTrue(any("__session__" in path.parts for path in files))
        self.assertEqual([path for path in files if path.suffix == ".pkl"], [])  # RD-Agent would pickle every prompt.
        for path in files:
            self.assertNotIn(KEY.encode(), path.read_bytes(), path)
        # Nothing in RD-Agent needs what the guard refuses. Python itself asks Windows for its version and does without.
        log = next(self.state.glob("research/*/worker/*/worker.log")).read_text(encoding="utf-8")
        self.assertEqual([line for line in log.splitlines() if "REFUSED" in line and not line.endswith(('"ver"', ' ver"'))], [])
        # Another job of the workspace begins with what this one found.
        before = len(self.asked())
        second = self.start(1, "second")
        self.once()
        first = self.asked()[before]["asked"]
        for formula in (*(item["formula"] for item in found["experiments"]), "Ref($close,-1)"):
            self.assertIn(json.dumps(formula), first)
        self.assertIn('"Does short-term momentum survive costs?"', first)
        self.assertEqual((self.job(second)["attempts"]["used"], self.starts()), (1, 4))

    def test_a_search_on_a_registered_dataset(self):
        # No Qlib and no research data: the method's own code calculates.
        for name in (engine.PYTHON_ENV, engine.DATA_ENV):
            del os.environ[name]
        rows = search_support.panel(effect=0.02)
        job = self.study(effect=0.02)
        self.once()
        found = self.job(job)
        self.assertEqual((found["status"], [item["status"] for item in found["experiments"]], self.starts()), ("exhausted", ["ok"] * 3, 0))
        self.assertEqual([item["kind"] for item in found["uncounted_proposals"]], ["duplicate", "refused"])
        asked = [line["asked"] for line in self.asked()]
        text = "\n".join(asked)
        self.assertIn('["$close","$volume"]', asked[0])
        self.assertIn("Rank(x) compares the instruments of one period", asked[0])
        self.assertIn('"Which score says something?"', asked[0])
        self.assertIn('"t_stat_careful"', text)
        # No assumption about a market, and nothing of the periods kept back or the holdout.
        for word in ("crypto", "coin", "momentum", "Momentum", "beta", "market", "Qlib expression", "77777", *{row[name] for row in rows[-50 * 8:] for name in ("decided", "closed", "gain")}):
            self.assertNotIn(word, text)
        self.assertEqual(service.report(self.state, job)["report"]["tries"]["counted"], 3)

    def test_which_session_is_continued(self):
        code = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
from pathlib import Path
from lab import rd_worker
folder = Path(os.environ["LOG_TRACE_PATH"]).parent
first = rd_worker.loop(folder, False)
first.mark = "first"
first.dump(first.session_folder / "0" / "0_a")
first.mark, replace = "second", os.replace
def killed(*_):
    raise KeyboardInterrupt
os.replace = killed  # Killed while the next session is written.
try:
    first.dump(first.session_folder / "0" / "1_b")
except KeyboardInterrupt:
    os.replace = replace
found = [(first.session_folder / "0" / "1_b").exists(), rd_worker.loop(folder, False).mark]
first.dump(first.session_folder / "10" / "0_a")
first.made_by, first.mark = "other code", "other"
first.dump(first.session_folder / "10" / "1_b")
found += [rd_worker.loop(folder, False).mark, hasattr(rd_worker.loop(folder, True), "mark"), hasattr(rd_worker.loop(folder, False), "mark")]
print(found)
"""
        home = {name: str(self.state) for name in ("HOME", "USERPROFILE")}
        done = subprocess.run([RD_AGENT, "-B", "-c", code], cwd=self.state, env={**os.environ, **home, "LOG_TRACE_PATH": str(self.state / "log"), "LITELLM_LOCAL_MODEL_COST_MAP": "True"},
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout.splitlines()[-1:], ["[False, 'first', 'second', False, False]"], done.stdout + done.stderr)

    def test_a_killed_child_continues_and_nothing_is_done_twice(self):
        job = self.start()
        process = self.supervise("--once")
        below = self.calculating(process)
        os.kill([pid for pid, command in below if "rd_worker.py" in command][-1], signal.SIGTERM)
        until(lambda: not any(alive(pid) for pid, _ in below), 20)
        self.finish(process)
        self.exact(job, ["interrupted", "ok", "ok"])
        self.assertEqual([event for event, _ in self.events(job)], ["begun", "left", "begun", "ended"])
        self.assertIn("CONTINUES 0", next(self.state.glob("research/*/worker/*/worker.log")).read_text(encoding="utf-8"))

    def test_a_killed_supervisor_leaves_nothing_running(self):
        job = self.start()
        process = self.supervise()
        below = self.calculating(process)
        os.kill(process.real, getattr(signal, "SIGKILL", signal.SIGTERM))
        until(lambda: not any(alive(pid) for pid, _ in below), 10)
        time.sleep(1)
        self.assertEqual((self.starts(), self.job(job)["status"], self.job(job)["next_action"]), (1, "waiting", "start_worker"))
        self.once()
        self.exact(job, ["interrupted", "ok", "ok"])

    def test_a_pause_keeps_the_running_result_and_a_damaged_session_costs_nothing(self):
        job = self.start()
        process = self.supervise("--once")
        self.calculating(process)
        self.control(job, "pause")
        self.assertEqual(self.job(job)["requested"], "pause")
        self.finish(process)
        found = self.job(job)
        self.assertEqual((found["status"], [item["status"] for item in found["experiments"]], self.starts()), ("paused", ["ok"], 1))
        self.assertEqual(self.events(job)[-1], ("left", "The job was paused."))
        self.once()
        self.assertEqual(self.starts(), 1)
        saved = sorted(self.state.glob("research/*/worker/*/log/__session__/0/*_*"))
        saved[-1].write_bytes(saved[-1].read_bytes()[:-100])
        self.control(job, "resume")
        self.once()
        # The session before it still holds the operation ID, so the first result is read and not calculated again.
        found = self.exact(job, ["ok"] * 3)
        self.assertEqual([item["kind"] for item in found["uncounted_proposals"]], ["duplicate", "refused"])
        log = next(self.state.glob("research/*/worker/*/worker.log")).read_text(encoding="utf-8")
        self.assertIn("Cannot be loaded", log)
        self.assertIn("CONTINUES", log)

    def test_a_stop_during_a_calculation(self):
        job = self.start()
        process = self.supervise("--once")
        below = self.calculating(process)
        self.control(job, "stop")
        self.finish(process)
        gone([pid for pid, _ in below])
        self.once()
        found = self.job(job)
        self.assertEqual((found["status"], [item["status"] for item in found["experiments"]], self.starts()), ("stopped", ["interrupted"], 1))

    def test_the_limit_of_model_calls_is_exact(self):
        for limit, model in ((4, "scripted"), (3, "scripted-bad-json")):
            os.environ[worker.MODEL_ENV] = model
            before, job = len(self.asked()), self.start(operation=model, max_model_calls=limit)
            self.once()
            found = self.job(job)
            self.assertEqual((found["status"], found["ended_because"], found["usage"]["model_calls"], len(self.asked()) - before),
                             ("finished", f"The limit of {limit} model calls was reached.", limit, limit))

    def test_a_model_that_misbehaves(self):
        # way: (status, most calls, words of the problem). A model that always misbehaves is given up. One that recovers goes on.
        rounds = "no usable proposal in 3 rounds"
        ways = {"bad-json": ("failed", 12, rounds), "missing-keys": ("failed", 15, rounds), "list": ("failed", 12, rounds), "nested": ("failed", 15, rounds),
                "many-factors": ("failed", 15, rounds), "hidden": ("failed", 15, rounds), "long": ("failed", 15, rounds), "huge": ("failed", 12, rounds), "null": ("failed", 12, rounds),
                "cut": ("failed", 12, rounds), "http-500": ("failed", 4, "HTTP 500"), "http-401": ("failed", 1, "HTTP 401"), "not-chat": ("failed", 12, None),
                "hang-up": ("failed", 4, "answered with an error"), "echo-key": ("exhausted", 9, None), "no-remark": ("exhausted", 12, None),
                "gone": ("waiting", 1, None), "newlines": ("failed", 12, rounds), "escaped-key": ("failed", 12, rounds), "slashes": ("failed", 12, rounds), "split-key": ("failed", 12, rounds), "redirect": ("failed", 4, "answered with an error"),
                "http-503-2": ("exhausted", 9, None),
                "bad-json-2": ("exhausted", 9, None), "http-500-2": ("exhausted", 9, None), "many-factors-2": ("exhausted", 9, None)}

        def attempt(way):
            state = self.state / way
            state.mkdir()
            given = {**os.environ, "JARVIS_STATE_DIR": str(state), worker.MODEL_ENV: f"scripted-{way}"}
            model = scripted_model.server(state / "model.jsonl")
            threading.Thread(target=model.serve_forever, daemon=True).start()
            given[worker.URL_ENV] = f"http://127.0.0.1:{model.server_address[1]}/v1"
            job = service.start(state, "start", "Momentum", 2 if way == "no-remark" else 1, "background")["job"]["job_id"]
            try:
                done = subprocess.run([sys.executable, "-B", str(ROOT / "lab" / "worker.py"), "--once"], env=given, capture_output=True, text=True, encoding="utf-8", timeout=280)
            finally:
                model.shutdown()
                model.server_close()
            return way, done, service.status(state, job)["job"], model.count, state
        with ThreadPoolExecutor(5) as pool:
            for way, done, found, count, state in pool.map(attempt, ways):
                status, most, words = ways[way]
                with self.subTest(way):
                    self.assertEqual((done.returncode, found["status"], found["usage"]["model_calls"]), (0, status, count), (done.stdout, found["worker"]["problem"]))
                    self.assertLessEqual(count, most)
                    self.assertIn(words or "", found["worker"]["problem"] or "")
                    self.assertNotIn("program ended", done.stdout)  # The child never crashed.
                    for path in state.rglob("*"):
                        if path.is_file():
                            self.assertNotIn(KEY.encode(), path.read_bytes(), path)


if __name__ == "__main__":
    unittest.main()

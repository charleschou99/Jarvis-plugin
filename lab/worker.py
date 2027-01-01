"""The background worker. It runs the background jobs of one workspace, one at a time, oldest first.

    python -B lab/worker.py [--once]

The person starts it at the computer with the same settings as their client, and stops it with Ctrl+C. No chat can start it.
``--once`` works until no job can go on, then ends. It is meant for tests and schedulers.

This program holds the workspace's worker lock, checks the language model and starts ``lab/rd_worker.py`` for each job. That child
is killed with everything it started when the person stops the job, and also when this program ends, however it ends:
on Windows by a job object, which the system closes with this process, elsewhere by the child itself, whose standard input ends.
The attempts, model calls and minutes are counted in the job's own records, so nothing is lost with either program.
"""
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.realpath(__file__))))
if __name__ == "__main__":
    sys.dont_write_bytecode, sys.pycache_prefix = True, os.path.join(os.path.abspath(__file__), "no-bytecode")
from kit import runtime

import argparse
import contextlib
import ctypes
import json
from pathlib import Path
import signal
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

from kit import gate, identity
from lab import engine, service
from lab.engine import Lab, LabError

PYTHON_ENV, MODEL_ENV, URL_ENV, KEY_ENV = "JARVIS_WORKER_PYTHON", "JARVIS_WORKER_MODEL", "JARVIS_WORKER_URL", "JARVIS_WORKER_KEY"
CHILD = engine.ROOT / "lab" / "rd_worker.py"
ADDRESSES = ("127.0.0.1", "::1")
FAILURES = 3
# Seconds: between two looks at a running job, at an empty list and at a missing model.
LOOK, IDLE, RETRY = 0.3, 2, 10
# Seconds: to load RD-Agent, and to finish the running step after a pause or the time limit. A calculation may take engine.TIMEOUT.
LOADING, GRACE, ANSWER = 300, engine.LONGEST_STEP, 120  # ANSWER: for a step that is no calculation. Only a model's answer can be lost then.
# A step without a new line in the record for so long hangs, whatever the limits say. A calculation may first wait for another one.
STUCK = engine.LONGEST_STEP
MEMORY = 8 << 30  # Bytes for the child with its calculation, on Windows. A small job was measured at 3.4 GB.
WINDOWS = sys.platform == "win32"


# ---------------------------------------------------------------- the language model

def provider():
    """({model, url, host, port, key}, None) as the host set it, or (None, what is wrong)."""
    model, url, key = (os.environ.get(name, "").strip() for name in (MODEL_ENV, URL_ENV, KEY_ENV))
    if not model or not url:
        return None, f"No language model is set up. Set {MODEL_ENV} and {URL_ENV}, then start the worker again."
    if len(model) > 128 or not model.isprintable():
        return None, f"{MODEL_ENV} is no usable model name."
    try:
        parts = urlsplit(url)
        port = parts.port or {"http": 80, "https": 443}[parts.scheme]
        right = parts.hostname in (*ADDRESSES, "localhost") and not (parts.username or parts.password or parts.query or parts.fragment)
    except (ValueError, KeyError):
        right = False
    if not right:
        return None, f"This version uses a language model on this computer only. Set {URL_ENV} to an address such as http://127.0.0.1:11434/v1, without a name or key in it."
    return {"model": model, "url": parts.geturl(), "host": parts.hostname, "port": port, "key": key}, None


def unreachable(setup):
    """What is wrong if nothing listens at the model's address, otherwise None. This asks the model nothing."""
    try:
        socket.create_connection((setup["host"], setup["port"]), timeout=3).close()
    except OSError:
        return f"The language model at {setup['host']}:{setup['port']} does not answer. Start it. The worker looks again by itself."
    return None


# ---------------------------------------------------------------- a child that cannot outlive this program

class Limits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION. Only ``flags`` and the second ``memory``, the limit for all programs together, are used."""
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", ctypes.c_uint32), ("sizes", ctypes.c_size_t * 2), ("processes", ctypes.c_uint32), ("affinity", ctypes.c_size_t),
                ("classes", ctypes.c_uint32 * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


class Accounting(ctypes.Structure):
    """JOBOBJECT_BASIC_ACCOUNTING_INFORMATION."""
    _fields_ = [("times", ctypes.c_int64 * 4), ("faults", ctypes.c_uint32), ("total", ctypes.c_uint32), ("active", ctypes.c_uint32), ("terminated", ctypes.c_uint32)]


def bind():
    """Put this program itself into a job that Windows closes with it, so that a child belongs to it from its first moment.

    ``Tree`` alone leaves a gap: it starts a child frozen and then puts it into a job. A worker killed in between would leave the frozen child behind for good."""
    if not WINDOWS:
        return True
    kernel, handle = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.c_void_p
    kernel.CreateJobObjectW.restype, kernel.CreateJobObjectW.argtypes = handle, (handle, handle)
    kernel.SetInformationJobObject.argtypes = (handle, ctypes.c_int, handle, ctypes.c_uint32)
    kernel.AssignProcessToJobObject.argtypes = (handle, handle)
    limits, job = Limits(flags=0x2000), kernel.CreateJobObjectW(None, None)  # The handle stays open on purpose: its end is the end of this program.
    return bool(job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)) and kernel.AssignProcessToJobObject(job, handle(-1)))


class Tree:
    """A program with everything it starts. ``end`` kills all of it."""

    def __init__(self, command, **settings):
        if WINDOWS:
            handle = ctypes.c_void_p
            self.kernel = kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.CreateJobObjectW.restype, kernel.CreateJobObjectW.argtypes = handle, (handle, handle)
            kernel.SetInformationJobObject.argtypes = (handle, ctypes.c_int, handle, ctypes.c_uint32)
            kernel.QueryInformationJobObject.argtypes = (handle, ctypes.c_int, handle, ctypes.c_uint32, handle)
            kernel.AssignProcessToJobObject.argtypes = (handle, handle)
            kernel.TerminateJobObject.argtypes, kernel.CloseHandle.argtypes = (handle, ctypes.c_uint32), (handle,)
            resume = ctypes.WinDLL("ntdll").NtResumeProcess
            resume.argtypes = (handle,)
            limits = Limits(flags=0x2000 | 0x200)  # Kill all when the last handle to the job closes, which only this process has. Limit the memory.
            limits.memory[1] = MEMORY
            self.job = kernel.CreateJobObjectW(None, None)
            if not self.job or not kernel.SetInformationJobObject(self.job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            # Started suspended, so that it can start nothing before it belongs to the job. No window: Ctrl+C reaches this program only.
            self.process = subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW | 0x4, **settings)
            try:
                if not kernel.AssignProcessToJobObject(self.job, int(self.process._handle)) or resume(int(self.process._handle)):
                    raise OSError("Windows did not let the worker control its research program.")
            except BaseException:
                self.process.kill()
                raise
        else:
            self.process = subprocess.Popen(command, start_new_session=True, **settings)

    def left(self):
        """Whether anything still runs."""
        if WINDOWS:
            found = Accounting()
            return bool(self.kernel.QueryInformationJobObject(self.job, 1, ctypes.byref(found), ctypes.sizeof(found), None)) and found.active > 0
        try:
            os.killpg(self.process.pid, 0)
            return True
        except OSError:
            return False

    def end(self):
        if WINDOWS:
            self.kernel.TerminateJobObject(self.job, 1)
        else:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except OSError:
                pass  # Nothing is left.
        self.process.wait(30)
        deadline = time.monotonic() + 30
        while self.left() and time.monotonic() < deadline:
            time.sleep(0.02)  # None of them runs code any more. Windows may need another moment to clear a large one away.
        if WINDOWS:
            self.kernel.CloseHandle(self.job)


# ---------------------------------------------------------------- for the child, before it loads anything else

def receive():
    """The child's task, which the supervisor writes to its standard input. The input stays open: when it ends, so does the child."""
    life, nothing = os.dup(0), os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)  # Other code that looks at the standard input must not wait for the supervisor.
    os.close(nothing)
    line = b""
    while not line.endswith(b"\n"):
        if not (part := os.read(life, 65536)):
            os._exit(3)
        line += part

    def watch():
        while os.read(life, 1):
            pass
        if not WINDOWS and os.getpgrp() == os.getpid():
            os.killpg(0, signal.SIGKILL)
        os._exit(3)
    threading.Thread(target=watch, daemon=True).start()
    return json.loads(line)


def guard(host, port, python):
    """Refuse every connection except to the model and every program except the calculation. This cannot be undone in the process."""
    inside, pair, calculations = threading.local(), socket.socketpair, tuple(subprocess.list2cmdline([python, *given]) + " " for given in (("-m", "lab.evaluate"), ("-c", engine.STORE_CODE)))

    def socketpair(*given, **named):
        inside.pair = True  # On Windows a socket pair is a connection of this process with itself. asyncio needs one.
        try:
            return pair(*given, **named)
        finally:
            inside.pair = False
    socket.socketpair = socketpair

    def watch(event, given):
        if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
            to = given[1]
            right = to is None or getattr(inside, "pair", False) or isinstance(to, tuple) and to[0] in ADDRESSES and to[1] == port
        elif event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
            to = given[0].decode("latin-1") if isinstance(given[0], bytes) else given[0]
            right = to in (None, host, *ADDRESSES)
        elif event == "subprocess.Popen":
            to = given[1] if isinstance(given[1], str) else subprocess.list2cmdline(map(str, given[1]))
            inside.program = right = given[0] in (None, python) and to.startswith(calculations)
        elif event == "_winapi.CreateProcess":  # Follows the event above, or comes from code that avoids subprocess. Python 3.11 does not say what is started.
            to, right, inside.program = event, getattr(inside, "program", False), False
        elif event == "os.posix_spawn":  # From Python 3.14 on, subprocess uses it on Linux after its own event above.
            to = subprocess.list2cmdline(map(os.fsdecode, given[1]))
            right = os.fsdecode(given[0]) == python and to.startswith(calculations)
        elif event in ("os.system", "os.exec", "os.spawn", "os.startfile", "os.fork", "os.forkpty"):
            to, right = event, False
        else:
            return
        if not right:
            print(f"REFUSED {event}: {str(to)[:200]}", flush=True)
            raise PermissionError("The research program may reach the language model on this computer and the calculation, nothing else.")
    sys.addaudithook(watch)


# ---------------------------------------------------------------- one session of one job

def say(text):
    print(time.strftime("%H:%M:%S"), text, flush=True)


def ending(job, reason):
    """(event, because) for a reason of ``Lab.halt`` or ``Lab.call``."""
    start = job.entries[0]
    return {"stop": ("left", "The person stopped the job."),
            "pause": ("left", "The job was paused."),
            "attempts": ("ended", f"All {start['max_attempts']} attempts are used." if len(job.of("attempt")) >= start["max_attempts"] else
                         "The job had too many refused or repeated formulas."),
            "minutes": ("ended", f"The time limit of {start['max_minutes']} minutes was reached."),
            "calls": ("ended", f"The limit of {start['max_model_calls']} model calls was reached.")}[reason]


def environment(folder, setup):
    """What the child gets: no key, no proxy, no folder of the person, and only the Jarvis settings that it needs."""
    kept = ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS", identity.OWNER_ENV, identity.WORKSPACE_ENV, engine.DATA_ENV, engine.PYTHON_ENV)
    found = {name: os.environ[name] for name in kept if name in os.environ}
    system = found.get("SYSTEMROOT", r"C:\Windows")
    return {**found, "PATH": f"{system}\\System32;{system}" if WINDOWS else "/usr/bin:/bin",
            **dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "MPLCONFIGDIR"), str(folder / "home")), **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(folder / "temp")),
            "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", "JARVIS_STATE_DIR": str(service.state_dir()), **runtime.environment(),
            identity.CLIENT_ENV: "worker", identity.MODEL_ENV: setup["model"],
            "NO_PROXY": "*",  # Without it Python would take a proxy from the Windows settings.
            # RD-Agent and LiteLLM: write into this folder only, keep prompts out of the log, load no .env file, fetch no price list.
            "LOG_TRACE_PATH": str(folder / "log"), "WORKSPACE_PATH": str(folder / "ws"), "CACHE_WITH_PICKLE": "False", "LOG_LLM_CHAT_CONTENT": "False",
            "LITELLM_MODE": "PRODUCTION", "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_LOG": "ERROR", "TQDM_DISABLE": "1",
            "CHAT_MODEL": "openai/" + setup["model"], "CHAT_STREAM": "False", "REASONING_THINK_RM": "True", "MAX_RETRY": "4", "RETRY_WAIT_SECONDS": "1"}


def written(job, lines):
    """What the child said about its session, after the first ``lines`` of the activity."""
    return [entry for entry in job.done[lines:] if entry["kind"] == "worker"]


def watch(lab, job, tree):
    """Wait until the child ends or has to. Returns its exit code, or None if it has to be killed."""
    began, late, lines = time.monotonic(), None, len(job.done)
    seen, since = lines, began
    while (code := tree.process.poll()) is None:
        job.look()
        now, begun = time.monotonic(), written(job, lines)
        if len(job.done) != seen:
            seen, since = len(job.done), now
        stuck = begun and now - since > STUCK * (2 if job.progress["phase"] == "calculation" else 1)
        if job.progress["stopped"]:
            return None
        # The child leaves by itself after the running step, or has just closed its session.
        late = (late or now) if lab.halt(job) or begun and not job.progress["at_work"] else None
        if late and now - late > (GRACE if job.progress["phase"] in ("calculation", None) else ANSWER) or not begun and now - began > LOADING or stuck:
            say("The research program does not end or start by itself, so it is closed.")
            return None
        time.sleep(LOOK)
    return code


def session(lab, job, setup, python, failures):
    """Let a child work on one job. Returns how often in a row a child of this job failed without progress."""
    folder, lines, known = lab.folder / "worker" / job.id, len(job.done), answered(job)
    for name in ("home", "temp"):
        (folder / name).mkdir(parents=True, exist_ok=True)
    # A saved session that makes the child fail again and again is given up on the last try. The records keep what was done.
    task = {"job": job.id, "folder": str(folder), "fresh": failures == FAILURES - 1, **setup}
    say(f"Job {job.id}: working on it.")
    code, closed = None, False
    try:
        with open(folder / "worker.log", "ab") as log:
            tree = Tree([python, "-B", str(CHILD)], cwd=folder, env=environment(folder, setup), stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            try:
                tree.process.stdin.write(json.dumps(task).encode() + b"\n")  # The key goes this way and no other.
                tree.process.stdin.flush()
            except OSError:
                pass  # It has ended already, which ``watch`` sees.
            code = watch(lab, job, tree)
            if code == runtime.CHILD_REFUSED:
                raise SystemExit(runtime.CHANGED)
        finally:
            tree.end()
            try:
                tree.process.stdin.close()
            except OSError:
                pass
    except KeyboardInterrupt:
        closed = True
    job = lab.job(job.id, lab.jobs())
    working = job.progress["at_work"]
    if closed:
        if working:
            lab.note(job.id, "worker", event="left", because="The worker was closed. The job goes on with the next one.")
        raise KeyboardInterrupt
    if (said := written(job, lines)) and not working:  # The child closed its session itself.
        failures, because = 0, said[-1]["because"]
    elif reason := lab.halt(job):
        event, because = ending(job, reason)
        if working or event == "ended":
            lab.note(job.id, "worker", event=event, because=because)
        failures = 0
    else:
        failures = 0 if answered(job) > known else failures + 1
        because = "The research program ended without a reason." if code == 0 else "The research program had to be closed." if code is None else f"The research program ended with code {code}."
        if failures >= FAILURES:
            because = f"{because} This happened {FAILURES} times in a row without progress. The worker's window names its log. Resume the job to try again."
            lab.note(job.id, "worker", event="failed", because=because)
            say(f"The log is {folder / 'worker.log'}")
            failures = 0
        elif working:
            lab.note(job.id, "worker", event="left", because=f"{because} It starts again.")
    say(f"Job {job.id}: {because}")
    return failures


def answered(job):
    """How many proposals have an answer. An interrupted attempt is none, or a child that always dies would use up the job."""
    return len(job.of("refused", "duplicate")) + sum(entry["status"] != "interrupted" for entry in job.of("result"))


def rest(lab, because):
    """Say once in every waiting job why the worker cannot begin."""
    jobs = lab.jobs()[0]
    current = lab.current()
    for job in jobs:
        if service.view(job, current=current, alive=True)["status"] == "waiting" and job.progress["waiting"] != because:
            lab.note(job.id, "worker", event="waiting", because=because)
            say(f"Job {job.id}: {because}")


def answers(lab):
    """The model answers again, so no job waits for it any more."""
    for job in lab.jobs()[0]:
        if job.progress["waiting"] and not engine.ended(job):
            lab.note(job.id, "worker", event="left", because="The language model can be reached again.")


def blame(lab, job, problem, failures):
    """Count a job that this program cannot even begin. In the end it needs the person, and the next job gets its turn: then this is True."""
    failures[job.id] = failures.get(job.id, 0) + 1
    if failures[job.id] >= FAILURES:
        reason = str(problem if isinstance(problem, LabError) else problem.strerror or type(problem).__name__).rstrip(".")
        try:
            lab.note(job.id, "worker", event="failed", because=f"The worker could not begin with this job: {reason}. Look at the worker's window, then resume the job.")
            failures[job.id] = 0
            return True
        except (LabError, OSError):
            pass  # The records cannot be written either.
    return False


def work(lab, python, once=False):
    failures, troubles, tidy = {}, 0, True
    while True:
        pause, job = 0, None
        if runtime.status() != "current":  # Before a job is touched or a model is asked.
            raise SystemExit(runtime.CHANGED)
        try:
            if tidy:
                lab.tidy()
                tidy = False
            job = lab.next_job()
            if job is None:
                pause = IDLE
            else:
                setup, problem = provider()
                if problem := problem or unreachable(setup):
                    rest(lab, problem)
                    pause = RETRY
                elif lab.jobs()[1]:
                    # Jarvis would refuse every proposal. Say so before the model is asked.
                    lab.note(job.id, "worker", event="failed", because="A job record in this workspace was changed or cut off, so attempts cannot be counted. Restore that record from a backup first, then resume the job.")
                else:
                    answers(lab)
                    failures[job.id] = session(lab, job, setup, python, failures.get(job.id, 0))
            troubles = 0
        except (LabError, OSError) as problem:
            if getattr(problem, "code", None) == "policy_required":  # A policy was set up meanwhile. This program has none.
                raise
            # For example a full disk or a file that another program holds. The records say where to go on.
            say(f"The worker could not go on: {problem}")
            tidy, troubles = True, troubles + 1
            if job and blame(lab, job, problem, failures):
                troubles = 0
            if once and troubles == FAILURES:
                raise SystemExit("The worker gave up. The jobs stay as they are.") from None
            pause = 1 if once else RETRY
        else:
            if once and pause:
                return
        time.sleep(pause)


def prepared():
    """Say before any model call that the calculation cannot run here. A search on a registered dataset needs no host data."""
    try:
        engine.Evaluator().ready()
    except LabError as problem:
        with contextlib.suppress(LabError, identity.IdentityError, OSError):
            if any(job.study and job.background and not engine.ended(job) for job in Lab(service.state_dir()).jobs()[0]):
                return say("Only searches on registered datasets can be calculated here, because no research data is set up.")
        raise SystemExit(f"{problem} Set {engine.DATA_ENV} and {engine.PYTHON_ENV} as in the client.") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--once", action="store_true", help="end when no job can go on")
    args = parser.parse_args(argv)
    runtime.load()
    if gate.configured():
        raise SystemExit("Research jobs are switched off while an access policy is configured.")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    python = os.environ.get(PYTHON_ENV, "")
    if not os.path.isabs(python) or not Path(python).is_file():
        raise SystemExit(f"Set {PYTHON_ENV} to the full path of the Python that has RD-Agent.")

    prepared()

    def close(*_):
        raise KeyboardInterrupt
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), close)
    try:
        lab = Lab(service.state_dir())
        with lab.worker_lock(1):  # A client that looks whether a worker lives holds the lock for a moment.
            owner, workspace = identity.binding()
            if not bind():
                say("Windows did not let the worker take charge of the programs it starts. If it is killed at a bad moment, a waiting one can stay in the memory.")
            say(f"The worker for {owner}/{workspace} is ready. Ctrl+C closes it. Jobs go on with the next worker.")
            work(lab, python, args.once)
    except KeyboardInterrupt:
        say("The worker is closed.")
    except identity.IdentityError as problem:
        raise SystemExit(str(problem)) from None
    except LabError as problem:
        raise SystemExit("A worker is already running for this workspace. Nothing was started." if problem.code == "busy" else str(problem)) from None


if __name__ == "__main__":
    main()

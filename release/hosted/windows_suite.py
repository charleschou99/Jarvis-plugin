"""Run the full behavior suite as an ordinary Windows user.

Invoke with the workflow's uv Python from the plugin checkout. On an elevated
runner, request the Basic User level documented by runas /showtrustlevels.
runas reports launch status only, so the worker relays output and exit status.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback

SCRIPT = Path(__file__).resolve()
PLUGIN = SCRIPT.parents[2]
COMMAND = [sys.executable, "-B", "release/checks.py", "suite", "behavior_tests",
           "--output", "../reports/behavior.json"]
START_SECONDS = 60
SUITE_SECONDS = 150 * 60
RUN_KEYS = ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")


def account():
    sys.path.insert(0, str(PLUGIN))
    from kit import custody

    user, groups = custody._account()
    if not user or user in ("0", custody.SYSTEM) or None in groups:
        raise RuntimeError("The Windows behavior suite requires a user account.")
    enabled = {name for name in custody.ALL_FILES if groups.get(name, 0) & 4}
    return user, enabled


def suite(log=None, pulse=None):
    deadline = time.monotonic() + SUITE_SECONDS
    with subprocess.Popen(COMMAND, cwd=PLUGIN, stdout=log, stderr=subprocess.STDOUT if log else None) as process:
        try:
            while True:
                if pulse is not None:
                    pulse.touch()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Windows behavior suite exceeded its time limit.")
                try:
                    return process.wait(timeout=min(10, remaining))
                except subprocess.TimeoutExpired:
                    pass
        except BaseException:
            process.kill()
            raise


def worker(folder, expected_user):
    code = 1
    with (folder / "output").open("ab", buffering=0) as log:
        try:
            user, enabled = account()
            if user != expected_user or enabled:
                raise RuntimeError("Expected the same user without administrator or backup operator rights.")
            code = suite(log, folder / "running")
        except Exception:
            log.write(traceback.format_exc().encode("utf-8"))
    pending = folder / "pending"
    pending.write_text(str(code), encoding="ascii")
    pending.rename(folder / "status")
    return code


def launch(folder, user, run):
    # Keep the interpreter selected by uv. Pass one quoted command to runas,
    # without a shell, passwords, profile edits or an elevated fallback.
    runas = Path(os.environ["SystemRoot"]) / "System32" / "runas.exe"
    command = subprocess.list2cmdline([sys.executable, "-B", "-X", "utf8", str(SCRIPT),
                                       "--worker", str(folder), user, *run])
    output, pulse, status = (folder / name for name in ("output", "running", "status"))
    output.touch()
    subprocess.run([str(runas), "/trustlevel:0x20000", command], cwd=PLUGIN,
                   stdin=subprocess.DEVNULL, check=True, timeout=START_SECONDS)
    start = time.monotonic()
    heartbeat, last_seen = None, start
    with output.open("rb") as log:
        while True:
            finished = status.is_file()
            if data := log.read():
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            if finished:
                return int(status.read_text(encoding="ascii"))
            now = time.monotonic()
            if pulse.is_file() and (stamp := pulse.stat().st_mtime_ns) != heartbeat:
                heartbeat, last_seen = stamp, now
            if now - last_seen > START_SECONDS:
                raise TimeoutError("The standard-user worker failed to start or stopped responding.")
            if now - start > SUITE_SECONDS + 2 * START_SECONDS:
                raise TimeoutError("No final status from the standard-user worker.")
            time.sleep(0.5)


def main():
    if os.name != "nt":
        raise SystemExit("This launcher is for Windows only.")
    child = len(sys.argv) in (4, 6) and sys.argv[1] == "--worker"
    if not child and len(sys.argv) != 1:
        raise SystemExit("Usage: python -B release/hosted/windows_suite.py")
    run = sys.argv[4:] if child else [os.environ[key] for key in RUN_KEYS if key in os.environ]
    if run or os.environ.get("GITHUB_ACTIONS") == "true":
        if len(run) != 2 or not all(re.fullmatch("[1-9][0-9]*", value) for value in run):
            raise SystemExit("Expected numeric GitHub run ID and attempt.")
        os.environ.update(zip(RUN_KEYS, run))
    os.environ.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    os.environ["PATH"] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", os.defpath)
    if child:
        return worker(Path(sys.argv[2]), sys.argv[3])
    user, enabled = account()
    if not enabled:
        code = suite()
    elif "S-1-5-32-544" not in enabled:
        raise SystemExit("Run without backup operator rights.")
    else:
        with tempfile.TemporaryDirectory(prefix="jarvis-windows-") as folder:
            code = launch(Path(folder), user, run)
    if code == 0 and run:
        report = json.loads((PLUGIN / COMMAND[-1]).read_text(encoding="utf-8"))
        if report["made_from"]["run"] != "/".join(run):
            raise SystemExit("Windows behavior report belongs to another run or attempt.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())

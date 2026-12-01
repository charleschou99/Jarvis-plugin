# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Exercise all four Jarvis factories with shareable synthetic inputs."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from kit.datasets import DEMO_CUTOFF
from kit.engineering import CheckoutDirectory

ROOT = Path(__file__).resolve().parent
FIXTURE_REVIEWER = "SYNTHETIC FIXTURE DECISION"


class TerminalBind:
    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def confirm_from_prompt(prompt):
    fingerprint = re.search(r"brief_sha256 ([0-9a-f]{64})", prompt)
    challenge = re.search(r"confirmation code ([0-9a-f]{16})", prompt)
    if fingerprint is None or challenge is None:
        raise RuntimeError("The bind prompt did not include the staged brief hash.")
    return f"{fingerprint.group(1)} {challenge.group(1)}"


def _claim_controlling_tty():
    import fcntl
    import termios
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def drive_terminal_bind(argv, *, cwd, env=None, timeout=60, reply=None):
    """Run bind-approval against a pseudo-terminal and type its confirmation.

    Production bind-approval reads the controlling terminal and accepts no flag
    for the hash. This driver is the synthetic demo's scripted gesture. A
    same-user program can allocate a pseudo-terminal and do the same thing.
    """
    if os.name == "nt":
        return _drive_terminal_bind_windows(argv, cwd=cwd, env=env, timeout=timeout, reply=reply)
    return _drive_terminal_bind_posix(argv, cwd=cwd, env=env, timeout=timeout, reply=reply)


def _drive_terminal_bind_posix(argv, *, cwd, env, timeout, reply):
    import pty
    import select
    import termios
    reply = reply or confirm_from_prompt
    master, slave = pty.openpty()
    mode = termios.tcgetattr(slave)
    mode[1] |= termios.OPOST | termios.ONLCR
    mode[3] |= termios.ECHO | termios.ICANON | termios.ISIG
    termios.tcsetattr(slave, termios.TCSANOW, mode)
    proc = subprocess.Popen(
        list(map(str, argv)), cwd=cwd, env=env, stdin=slave, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, preexec_fn=_claim_controlling_tty, close_fds=True,
    )
    os.close(slave)
    buffer = b""
    deadline = time.monotonic() + timeout
    try:
        while b"to bind approval." not in buffer:
            if time.monotonic() > deadline:
                proc.kill()
                raise RuntimeError("Timed out waiting for the terminal bind prompt.")
            ready, _, _ = select.select([master], [], [], 0.2)
            if proc.poll() is not None and not ready:
                break
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            buffer += chunk
        if b"to bind approval." in buffer:
            prompt = buffer.decode("utf-8", "replace")
            typed = (reply(prompt) + "\n").encode()
            while typed:
                written = os.write(master, typed)
                typed = typed[written:]
        stdout, stderr = proc.communicate(timeout=max(1, deadline - time.monotonic()))
    finally:
        os.close(master)
    return TerminalBind(proc.returncode, stdout.decode("utf-8"), stderr.decode("utf-8"))


def _drive_terminal_bind_windows(argv, *, cwd, env, timeout, reply):
    """Script bind-approval where POSIX pseudo-terminals are unavailable.

    The production command still opens the process console. This demo path runs
    that command in-process and answers the same confirmation prompt through a
    pipe. A same-user program can patch the opener the same way.
    """
    import contextlib
    import io
    import select
    import threading
    from kit import human_bind
    import run as factory_run
    reply = reply or confirm_from_prompt
    script = str(ROOT / "run.py")
    if script not in argv:
        raise ValueError("The synthetic demo expected to run factories/run.py.")
    factory_args = list(map(str, argv[argv.index(script) + 1:]))
    prompt_read, prompt_write = os.pipe()
    answer_read, answer_write = os.pipe()
    stdout, stderr = io.StringIO(), io.StringIO()
    box = {}

    class _PipeTerminal:
        def write(self, text):
            os.write(prompt_write, text.encode())

        def flush(self):
            pass

        def readline(self):
            chunks = []
            while True:
                byte = os.read(answer_read, 1)
                if not byte or byte in (b"\n", b"\r"):
                    break
                chunks.append(byte)
            return b"".join(chunks).decode()

        def close(self):
            pass

    def invoke():
        previous = human_bind.open_controlling_terminal
        human_bind.open_controlling_terminal = lambda: _PipeTerminal()
        try:
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                box["code"] = factory_run.main(factory_args)
        except BaseException as exc:
            box["code"] = 1
            stderr.write(str(exc))
        finally:
            human_bind.open_controlling_terminal = previous
            os.close(prompt_write)

    previous_env = os.environ.copy()
    os.environ.clear()
    os.environ.update(env or previous_env)
    previous_cwd = os.getcwd()
    os.chdir(cwd)
    worker = threading.Thread(target=invoke)
    worker.start()
    buffer = b""
    deadline = time.monotonic() + timeout
    try:
        while b"to bind approval." not in buffer and worker.is_alive():
            if time.monotonic() > deadline:
                raise RuntimeError("Timed out waiting for the terminal bind prompt.")
            ready, _, _ = select.select([prompt_read], [], [], 0.2)
            if not ready:
                continue
            chunk = os.read(prompt_read, 4096)
            if not chunk:
                break
            buffer += chunk
        if b"to bind approval." in buffer:
            os.write(answer_write, (reply(buffer.decode("utf-8", "replace")) + "\n").encode())
        worker.join(timeout=max(1, deadline - time.monotonic()))
    finally:
        os.chdir(previous_cwd)
        os.environ.clear()
        os.environ.update(previous_env)
        for fd in (prompt_read, prompt_write, answer_read, answer_write):
            try:
                os.close(fd)
            except OSError:
                pass
    if worker.is_alive():
        raise RuntimeError("The synthetic terminal confirmation did not finish.")
    return TerminalBind(box.get("code", 1), stdout.getvalue(), stderr.getvalue())


def demo(profile, state, trace=False, env_file=None, *, research_only=False):
    config = ROOT / "profiles" / (profile + ".json")
    examples = ROOT / "examples"
    prefix = [sys.executable, "-X", "utf8", str(ROOT / "run.py"), "--state", str(state), "--profile", str(config),
              "--trace", "on" if trace else "off"]
    if env_file:
        prefix.extend(["--env-file", str(env_file)])
    def call(*args, env=None):
        result = subprocess.run(prefix + list(map(str, args)), capture_output=True, text=True, encoding="utf-8", env=env)
        if result.returncode:
            raise RuntimeError(result.stdout or result.stderr)
        return json.loads(result.stdout)
    discovery = call("discovery", examples / "packet.json", "--fixture", examples / "discovery-replay.json")
    case = "index" if profile == "index-options" else "equity"
    selection = ["--from-run", discovery["run_id"], "--candidate", "alternative"] if case == "index" else []
    draft = call("framing", examples / (case + "-request.json"), *selection)
    env = {**os.environ, "JARVIS_DATASETS_FILE": ""}
    bound = drive_terminal_bind(
        [*prefix, "bind-approval", draft["run_id"], "--reviewer", FIXTURE_REVIEWER], cwd=ROOT, env=env)
    if bound.returncode:
        raise RuntimeError(bound.stderr or bound.stdout)
    approved = json.loads(bound.stdout)
    order = call("order", "--approval", approved["run_id"], env=env)
    for identifier in (f"synthetic-{case}-events", "synthetic-ledger", "synthetic-marks"):
        call("split-dataset", identifier, "--training-through", DEMO_CUTOFF, env=env)
    report = call("study", order["run_id"], "--dataset-id", f"synthetic-{case}-events",
                  "--ledger-dataset-id", "synthetic-ledger", "--marks-dataset-id", "synthetic-marks", env=env)
    runs = {"discovery": discovery, "framing": draft, "approval": approved, "order": order, "study": report}
    if not research_only:
        runs["engineering"] = engineering_demo(call)
    summary = {name: {key: event[key] for key in ("run_id", "trace")} | {"url": event["trace_url"]}
               for name, event in runs.items()}
    if research_only:
        summary["study"]["output"] = report["output"]
    return summary


def engineering_demo(call):
    with CheckoutDirectory(prefix="jarvis-demo-") as tmp:
        repo = Path(tmp)
        def git(*args):
            subprocess.run(["git", "-C", tmp, *args], check=True, capture_output=True)
        git("init", "-q")
        module = repo / "cost.py"
        module.write_text("def net(gross, fee):\n    return gross + fee\n", encoding="utf-8")
        git("add", "cost.py")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "Synthetic base")
        module.write_text("def net(gross, fee):\n    return gross - fee\n", encoding="utf-8")
        return call("engineering", "--repo", repo, "--ticket", "Deduct positive execution fees in the example.",
                      "--file", "cost.py", "--check", json.dumps([sys.executable, "-c", "from cost import net; assert net(10, 2) == 8"]))



if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--profile", choices=("index-options","equity-events"), default="index-options")
    p.add_argument("--state", type=Path, help="Keep the demo journal in this directory")
    p.add_argument("--research-only", action="store_true",
                   help="Print the synthetic study result and skip the Git engineering example")
    p.add_argument("--trace-fixtures", action="store_true", help="Send these synthetic runs to the configured Langfuse destinations")
    p.add_argument("--env-file", type=Path)
    args = p.parse_args()
    if args.research_only and args.state is None:
        with CheckoutDirectory(prefix="jarvis-research-demo-") as tmp:
            result = demo(args.profile, Path(tmp), args.trace_fixtures, args.env_file, research_only=True)
    else:
        result = demo(args.profile, args.state or ROOT / "var/demo", args.trace_fixtures, args.env_file,
                      research_only=args.research_only)
    print(json.dumps(result, indent=2))

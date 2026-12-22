"""Replay ten offline mornings, each in a fresh process with one shared preview journal."""

import argparse
import json
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from kit.store import digest

from .environment import without_api_keys
from .paths import REPO
from .week_baseline import BASELINE, capture
from .week_cases import days
from .week_grade import grade


def _morning(state, day):
    command = [
        sys.executable,
        "-B",
        "-X",
        "utf8",
        "-m",
        "colleague",
        "--state",
        str(state),
        "--json",
        "advance",
        "-",
    ]
    proc = subprocess.run(
        command,
        cwd=REPO,
        env=without_api_keys(),
        input=json.dumps(day),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if proc.returncode:
        raise ValueError(proc.stderr.strip() or f"preview exited {proc.returncode}")
    receipt = json.loads(proc.stdout)
    if not isinstance(receipt, dict):
        raise TypeError("Expected a JSON receipt.")
    return receipt


def replay(state):
    """Keep every first attempt. A failed morning breaks continuity; never skip ahead."""
    report = {
        "passed": False,
        "baseline": {"revision": BASELINE},
        "attempts": [],
        "mode": "offline_synthetic",
        "live_model": "not_run",
        "researcher_minutes": None,
        "cost": None,
        "avoidable_interventions": None,
        "limitations": [
            "Scripted inputs and deterministic decisions, not live autonomy or transfer.",
            "Host timings include process startup. No human productivity baseline.",
            "Synthetic training calculations only. No holdout or real study execution.",
        ],
    }
    started = perf_counter()
    stage = "baseline"
    try:
        report["baseline"] = capture(REPO)
        stage = "scenario"
        schedule = days(report["baseline"]["event"])
        for day in schedule:
            stage = day["date"]
            attempt = {"date": stage, "input": day, "input_sha256": digest(day), "status": "failed"}
            report["attempts"].append(attempt)
            before = perf_counter()
            try:
                attempt["receipt"] = _morning(state, day)
                attempt["status"] = "returned"
            finally:
                attempt["host_seconds"] = perf_counter() - before
        stage = "grade"
        result = grade(schedule, [a["receipt"] for a in report["attempts"]])
        report.update(result)
        for attempt, check in zip(report["attempts"], result["checks"]["days"]):
            attempt["status"] = "passed" if check["passed"] else "failed"
    except (OSError, TypeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        report["failures"] = [f"{stage}: {type(exc).__name__}: {exc}"]
    report["host_seconds"] = perf_counter() - started
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, help="Keep the preview in a new directory for follow-up")
    parser.add_argument(
        "--report", type=Path, help="Save all inputs, first attempts, timings and checks to a new JSON file"
    )
    args = parser.parse_args(argv)
    with ExitStack() as stack:
        try:
            if args.state:
                state = args.state.resolve()
                if state.exists():
                    parser.error("Choose a new --state directory to preserve previous attempts.")
            else:
                state = Path(stack.enter_context(TemporaryDirectory()))
            if args.report:
                if args.report.resolve().is_relative_to(state):
                    parser.error("Keep --report outside the preview state directory.")
                args.report.parent.mkdir(parents=True, exist_ok=True)
                output = stack.enter_context(args.report.open("x", encoding="utf-8"))
            if args.state:
                state.mkdir(parents=True)
        except OSError as exc:
            parser.error(str(exc))
        report = replay(state)
        if args.report:
            json.dump(report, output, indent=2, allow_nan=False)
            output.write("\n")
    for attempt in report["attempts"]:
        receipt = attempt.get("receipt", {})
        print(attempt["date"], receipt.get("action", "failed"), receipt.get("message", ""))
    for problem in report.get("failures", []):
        print(problem, file=sys.stderr)
    print(
        f"Offline replay: {'PASS' if report['passed'] else 'FAIL'} | "
        f"{len(report['attempts'])}/10 attempted | {report['host_seconds']:.2f}s | live model: not run"
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Compare two plugin trees and write the benchmark report."""
import argparse
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
import tempfile

from .agent import absolute_adapter, absolute_factories, run_pairs
from .engine import run_tree_at
from .paths import REPO
from .report import build, git_revision, passed


def _private_member(name):
    """True for journals, environments, and credentials. ``.env.example`` stays in the tree."""
    pure = PurePosixPath(name)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValueError(f"Archive member escapes the destination: {name}")
    for part in pure.parts:
        if part in {".git", ".venv", "var"} or part == ".env":
            return True
        if part.startswith(".env.") and part != ".env.example":
            return True
    return pure.name.endswith(".sqlite3")


_EXTRACT_FILTER = "filter" in tarfile.TarFile.extract.__code__.co_varnames


def _extract_archive(payload, destination):
    """Write a git archive, omitting private state."""
    kwargs = {"set_attrs": False}
    if _EXTRACT_FILTER:
        kwargs["filter"] = "data"
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
        for member in archive.getmembers():
            if _private_member(member.name):
                continue
            archive.extract(member, destination, **kwargs)


def _revision_has(repo, revision, path):
    probe = subprocess.run(["git", "cat-file", "-e", f"{revision}:{path}"], cwd=repo,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return probe.returncode == 0


def _materialize(repo, revision, destination):
    """Extract one revision and return its plugin root.

    A root ``run.py`` is the current plugin, even if ``factories/run.py`` is also present.
    Historical revisions are archived from ``factories`` only.
    """
    destination.mkdir(parents=True, exist_ok=True)
    if _revision_has(repo, revision, "run.py"):
        command = ["git", "archive", revision]
    elif _revision_has(repo, revision, "factories/run.py"):
        command = ["git", "archive", revision, "--", "factories"]
    else:
        raise ValueError(f"{revision} does not contain run.py at the archive root or factories/run.py.")
    archive = subprocess.run(command, cwd=repo, check=True, stdout=subprocess.PIPE)
    _extract_archive(archive.stdout, destination)
    return absolute_factories(destination)


def _tree(root, state):
    return run_tree_at(root, state)


def compare(base_root, candidate_root, state, *, base_revision=None, candidate_revision=None,
            model_cmd=None, execution="not_run", model=None, model_version=None, timeout_seconds=120):
    base_root, candidate_root = absolute_factories(base_root), absolute_factories(candidate_root)
    state = Path(state)
    base = _tree(base_root, state / "base")
    candidate = _tree(candidate_root, state / "candidate")
    rerun = _tree(candidate_root, state / "rerun")
    pairs = run_pairs(state / "agent", absolute_adapter(model_cmd), execution, model, base_root=base_root,
                      candidate_root=candidate_root, model_version=model_version, timeout_seconds=timeout_seconds)
    return build(base, candidate, rerun, pairs, base_revision=base_revision, candidate_revision=candidate_revision)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "compare":
        argv = argv[1:]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--base", help="Git revision of the base plugin tree")
    parser.add_argument("--candidate", help="Git revision of the candidate plugin tree")
    parser.add_argument("--base-root", type=Path,
                        help="Plugin directory, or a historical repository root, instead of --base. "
                             "A relative path such as '.' is resolved to an absolute path before use.")
    parser.add_argument("--candidate-root", type=Path,
                        help="Plugin directory, or a historical repository root, instead of --candidate. "
                             "A relative path such as '.' is resolved to an absolute path before use.")
    parser.add_argument("--state", type=Path,
                        help="Keep engine journals and agent attempts in this directory. "
                             "Omit it to use a temporary directory that is deleted after the report is written.")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--model-cmd", nargs="+", metavar="ARG",
                        help="Trusted adapter executable and its arguments. The executable may be an absolute path; "
                             "a relative path is resolved before the run. The adapter is not the agent host and is "
                             "not an OS sandbox. The protocol is benchmark/ADAPTER.md. "
                             "No evaluator keys or repository paths are sent.")
    parser.add_argument("--execution", choices=("not_run", "scripted", "live"), default="not_run")
    parser.add_argument("--model", help="Model label recorded on both arms. It is not a version.")
    parser.add_argument("--model-version",
                        help="Required for --execution live. The same explicit version is recorded for both arms.")
    parser.add_argument("--timeout-seconds", type=float, default=120,
                        help="Adapter conversation limit. A timeout is a retained failed first attempt.")
    args = parser.parse_args(argv)
    if (args.model_cmd is None) != (args.execution == "not_run"):
        parser.error("Pass --model-cmd exactly when --execution is scripted or live.")
    if args.execution == "live" and not (args.model_version and args.model_version.strip()):
        parser.error("Pass --model-version for a live execution. The version is not inferred.")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        if args.base_root:
            base_root = absolute_factories(args.base_root)
            base_revision = args.base
        else:
            if not args.base:
                parser.error("Pass --base or --base-root.")
            base_root = _materialize(args.repo, args.base, root / "base")
            base_revision = git_revision(args.repo, args.base)
        if args.candidate_root:
            candidate_root = absolute_factories(args.candidate_root)
            candidate_revision = args.candidate
        else:
            if not args.candidate:
                parser.error("Pass --candidate or --candidate-root.")
            candidate_root = _materialize(args.repo, args.candidate, root / "candidate")
            candidate_revision = git_revision(args.repo, args.candidate)
        persistent = args.state or (args.report.with_suffix(".state") if args.execution == "live" else None)
        work = persistent.expanduser().resolve() if persistent else root / "work"
        if persistent:
            # A schedule is immutable, including interrupted attempts.
            if work.exists() and any(work.iterdir()):
                parser.error("Use a fresh --state directory for a new schedule; previous attempts are retained.")
            work.mkdir(parents=True, exist_ok=True)
        report = compare(base_root, candidate_root, work, base_revision=base_revision,
                         candidate_revision=candidate_revision, model_cmd=absolute_adapter(args.model_cmd),
                         execution=args.execution, model=args.model, model_version=args.model_version,
                         timeout_seconds=args.timeout_seconds)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"report": str(args.report), "passed": passed(report),
                      "candidate_matches_independent_gold": report["candidate_matches_independent_gold"],
                      "deterministic_rerun": report["deterministic_rerun"],
                      "seeded_faults_detected": report["seeded_faults"]["detected"],
                      "live_model_run": report["live_model_run"],
                      "critical_failures": report["critical_failures"]}, indent=2))
    return 0 if passed(report) else 1


if __name__ == "__main__":
    raise SystemExit(main())

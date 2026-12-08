"""Compare two factory trees and write the benchmark report."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from .agent import run_pairs
from .engine import run_tree_at
from .paths import REPO
from .report import build, git_revision, passed


def _materialize(repo, revision, destination):
    destination.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(["git", "archive", revision], cwd=repo, check=True, stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(destination)], input=archive.stdout, check=True)
    factories = destination / "factories"
    if not (factories / "run.py").is_file():
        raise ValueError(f"{revision} does not contain factories/run.py.")
    return factories


def _tree(root, state):
    return run_tree_at(root, state)


def compare(base_root, candidate_root, state, *, base_revision=None, candidate_revision=None,
            model_cmd=None, execution="not_run", model=None):
    base_root, candidate_root = Path(base_root), Path(candidate_root)
    state = Path(state)
    base = _tree(base_root, state / "base")
    candidate = _tree(candidate_root, state / "candidate")
    rerun = _tree(candidate_root, state / "rerun")
    pairs = run_pairs(state / "agent", model_cmd, execution, model)
    return build(base, candidate, rerun, pairs, base_revision=base_revision, candidate_revision=candidate_revision)


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "compare":
        argv = argv[1:]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=REPO)
    parser.add_argument("--base", help="Git revision of the base factories tree")
    parser.add_argument("--candidate", help="Git revision of the candidate factories tree")
    parser.add_argument("--base-root", type=Path, help="Use this factories directory instead of --base")
    parser.add_argument("--candidate-root", type=Path, help="Use this factories directory instead of --candidate")
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--model-cmd", nargs="+", help="Command that reads the prompt JSON on stdin and writes an answer")
    parser.add_argument("--execution", choices=("not_run", "scripted", "live"), default="not_run")
    parser.add_argument("--model", help="Model label recorded on both arms")
    args = parser.parse_args(argv)
    if (args.model_cmd is None) != (args.execution == "not_run"):
        parser.error("Pass --model-cmd exactly when --execution is scripted or live.")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        if args.base_root:
            base_root = args.base_root
            base_revision = args.base
        else:
            if not args.base:
                parser.error("Pass --base or --base-root.")
            base_root = _materialize(args.repo, args.base, root / "base")
            base_revision = git_revision(args.repo, args.base)
        if args.candidate_root:
            candidate_root = args.candidate_root
            candidate_revision = args.candidate
        else:
            if not args.candidate:
                parser.error("Pass --candidate or --candidate-root.")
            candidate_root = _materialize(args.repo, args.candidate, root / "candidate")
            candidate_revision = git_revision(args.repo, args.candidate)
        report = compare(base_root, candidate_root, root / "work", base_revision=base_revision,
                         candidate_revision=candidate_revision, model_cmd=args.model_cmd,
                         execution=args.execution, model=args.model)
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

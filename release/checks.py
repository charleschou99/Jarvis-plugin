"""Fail-closed checks shared by the local release rehearsal and GitHub Actions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

if __package__:
    from .view_evidence import view
else:
    from view_evidence import view

SUITES = {"plugin": "tests", "behavior": "behavior_tests", "benchmark": "benchmark/tests"}
AUTHORITY_KEYS = ("JARVIS_EXTERNAL_CAPTURE", "JARVIS_EXTERNAL_AUTHORITY",
                  "JARVIS_EXTERNAL_AUTHORITY_SHA256")

PLUGIN = Path(__file__).resolve().parents[1]
PIN = PLUGIN / "release/benchmark.sha256"
BASELINE = "82bb593c4bb6803c13ca5ec2a20c0c44e4bdeb8f"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(directory):
    """Hash the complete standalone source tree, including paths and test data."""
    require((directory / "benchmark/__main__.py").is_file(), "Missing benchmark package")
    entries = []
    for path in directory.rglob("*"):
        rel = path.relative_to(directory)
        if rel.parts[0] == ".git":
            continue
        require(not path.is_symlink(), f"Unexpected symlink: {rel}")
        if path.is_file():
            entries.append((rel.as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()))
    data = json.dumps(sorted(entries), separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def pin():
    value = PIN.read_text(encoding="ascii").strip()
    require(re.fullmatch("[0-9a-f]{64}", value), "Invalid benchmark content pin")
    return value


def verify_pin(directory):
    require(not directory.is_relative_to(PLUGIN), "Use a separate benchmark checkout")
    actual = digest(directory)
    require(actual == pin(), f"Benchmark content differs from the pin: {actual}")
    return actual


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def identity():
    require(not (PLUGIN / "benchmark").exists(), "In-tree benchmark is forbidden")
    version = json.loads((PLUGIN / "plugin.json").read_text(encoding="utf-8"))["version"]
    candidate = git(PLUGIN, "rev-parse", "HEAD")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        require(candidate == os.environ["GITHUB_SHA"], "Wrong candidate commit")
        if os.environ.get("GITHUB_REF_TYPE") == "tag":
            require(os.environ["GITHUB_REF_NAME"] == "v" + version, "Tag and plugin version disagree")
    require(git(PLUGIN, "rev-parse", "jarvis-0.4.2-baseline^{commit}") == BASELINE,
            "Missing or changed historical tag")
    require(not git(PLUGIN, "status", "--porcelain", "--untracked-files=all"),
            "Release verification requires a clean plugin checkout")
    return {"candidate": candidate, "version": version, "benchmark_sha256": pin(),
            "bundle_sha256": hashlib.sha256((PLUGIN / "clients/claude/jarvis.mcpb").read_bytes()).hexdigest()}


def made_from():
    """What a report of a test run belongs to. Another commit, a changed file, another bundle or another run of the workflow gives another answer."""
    return {"candidate": git(PLUGIN, "rev-parse", "HEAD"), "changed_files": bool(git(PLUGIN, "status", "--porcelain", "--untracked-files=all")),
            "bundle_sha256": hashlib.sha256((PLUGIN / "clients/claude/jarvis.mcpb").read_bytes()).hexdigest(),
            "platform": sys.platform, "python": sys.version,
            "run": "/".join(os.environ.get(name, "") for name in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")).strip("/") or None}


def required_ids(directory):
    require(directory in SUITES.values(), f"Unknown suite: {directory}")
    name = next(name for name, path in SUITES.items() if path == directory)
    ids = (PLUGIN / "release" / f"{name}-tests.txt").read_text(encoding="utf-8").splitlines()
    require(ids and all(ids) and ids == sorted(set(ids)), f"Invalid {name} test inventory")
    return set(ids)


def may_skip(directory):
    """{test ID: the only reason for which it may be skipped}. A mandatory test is never in this list."""
    found = _skips(directory)
    both = required_ids(directory).intersection(found)
    require(not both, f"Mandatory tests may not be skipped: {sorted(both)}")
    return found


def _skips(directory):
    require(directory in SUITES.values(), f"Unknown suite: {directory}")
    lines = [line.split("\t") for line in (PLUGIN / "release/may-skip.txt").read_text(encoding="utf-8").splitlines()]
    require(lines == sorted(lines) and all(len(line) == 3 and all(line) and line[0] in SUITES.values() for line in lines)
            and len({(suite_dir, test) for suite_dir, test, _ in lines}) == len(lines), "Invalid list of tests that may be skipped")
    return {test: reason for suite_dir, test, reason in lines if suite_dir == directory}


def test_ids(tests):
    for test in tests:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


def inventory(directory, write=False, removed=False):
    """Compare the tests of a folder with its list: {"directory", "added", "removed", "written"}. For a person who reviews the difference, never for CI.

    ``write`` adds the new tests. One that is gone is named, and it is only taken off the list with ``removed``, so that nobody loses coverage unseen.
    """
    sys.path[0] = str(Path.cwd())
    name = next((name for name, path in SUITES.items() if path == Path(directory).as_posix()), None)
    require(name, f"Unknown suite: {directory}")
    path = PLUGIN / "release" / f"{name}-tests.txt"
    found = sorted(test_ids(unittest.TestLoader().discover(directory)))
    broken = [item for item in found if item.startswith("unittest.")]
    require(found and not broken and len(found) == len(set(found)), f"Not every test of {directory} can be found: {broken or 'none, or one name twice'}")
    listed = set(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else set()
    free = set(_skips(Path(directory).as_posix()))  # These may be skipped, so they are never mandatory.
    found = [item for item in found if item not in free]
    gone = sorted(listed - set(found))
    if write:
        path.write_text("\n".join(found if removed else sorted({*found, *gone})) + "\n", encoding="utf-8", newline="\n")
    return {"directory": Path(directory).as_posix(), "added": sorted(set(found) - listed), "removed": gone, "written": write}


# A test with this ending shows a fault that this version still misses. It has to fail with MISSED FAULT, and it never counts as passed.
GAP = "_known_gap"


def validate_suite(directory, report):
    ids = report.get("test_ids")
    require(report.get("directory") == directory and isinstance(ids, list)
            and all(isinstance(item, str) and item for item in ids)
            and type(report.get("passed")) is int and report["passed"] == len(ids) == len(set(ids)),
            f"Invalid suite evidence: {directory}")
    not_run, allowed = report.get("not_run"), may_skip(directory)
    gaps = report.get("known_gaps", [])
    require(isinstance(gaps, list) and gaps == sorted(set(gaps)) and not set(gaps).intersection([*ids, *(not_run or ())]) and all(gap.endswith(GAP) for gap in gaps)
            and set(gaps) <= required_ids(directory) and not any(test.endswith(GAP) for test in ids), f"Invalid list of known gaps: {directory}")
    require(isinstance(not_run, dict) and not set(not_run).intersection(ids)
            and all(test in allowed and allowed[test] == reason for test, reason in not_run.items()),
            f"Tests were skipped that may not be: {directory}")
    missing = required_ids(directory).difference(ids, gaps)
    require(not missing, f"Missing mandatory tests in {directory}: {sorted(missing)}")


class RecordedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed.append(test.id())


def suite(directory):
    # Same import path as python -m unittest discover from the selected checkout.
    sys.path[0] = str(Path.cwd())
    tests = unittest.defaultTestLoader.discover(directory)
    directory = Path(directory).as_posix()
    expected = sorted(test_ids(tests))
    result = unittest.TextTestRunner(verbosity=2, resultclass=RecordedResult).run(tests)
    skipped = [(test.id(), reason) for test, reason in result.skipped]
    gaps = sorted(test.id() for test, _ in result.expectedFailures)
    require(all(test.id().endswith(GAP) and "AssertionError" in text and "MISSED FAULT" in text for test, text in result.expectedFailures),
            f"Only a named known gap may fail, and only because it misses its fault: {directory}")
    wrong = sorted(test for test, reason in skipped if may_skip(directory).get(test) != reason)
    require(not wrong, f"These tests in {directory} may not be skipped for this reason: {wrong}")
    require(result.passed and result.testsRun == len(expected) and sorted(result.passed + gaps + [test for test, _ in skipped]) == expected
            and result.wasSuccessful(),
            f"Incomplete or unsuccessful test run: {directory}")
    report = {"directory": directory, "passed": len(result.passed), "test_ids": sorted(result.passed), "known_gaps": gaps, "not_run": dict(skipped)}
    validate_suite(directory, report)
    for test in gaps:
        print(f"KNOWN GAP {test}: this version still misses the fault", file=sys.stderr)
    print(f"{directory}: {len(result.passed)} passed, {len(gaps)} known gaps, {len(skipped)} not run", file=sys.stderr)
    for test, reason in sorted(skipped):
        print(f"NOT RUN {test}: {reason}", file=sys.stderr)
    return report


def verify_benchmark_reports(evaluator, report):
    evaluator = evaluator.resolve()
    verify_pin(evaluator)
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    subprocess.run([sys.executable, "-B", "-m", "benchmark.retrieval", "--verify-report",
                    str(report.resolve())], cwd=evaluator, env=env, check=True)
    # The protected evaluator captures its own historical inputs. Its two source
    # identities are deliberately different from the hosting job's git comparison.
    capture = report.resolve().parent
    if any(name in env for name in AUTHORITY_KEYS):
        require(all(env.get(key) for key in AUTHORITY_KEYS), "Incomplete external benchmark authority")
        capture = Path(env["JARVIS_EXTERNAL_CAPTURE"]).resolve(strict=True)
        authority_path = Path(env["JARVIS_EXTERNAL_AUTHORITY"]).resolve(strict=True)
        require(not authority_path.is_relative_to(capture) and not authority_path.is_relative_to(PLUGIN),
                "The producer cannot issue its own benchmark authority")
        require(capture != report.resolve().parent and not capture.is_relative_to(PLUGIN),
                "The historical capture must be separate from the ordinary comparison and product")
        raw = authority_path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == env["JARVIS_EXTERNAL_AUTHORITY_SHA256"],
                "External benchmark authority changed")
        authority = json.loads(raw)
        for key in ("BENCH_RUN_ID", "BENCH_RECEIPT_SHA256"):
            require(isinstance(authority.get(key), str) and authority[key].strip(), "Missing external benchmark identity")
            env[key] = authority[key]
    subprocess.run([sys.executable, "-I", "-B", str(PLUGIN / "release/benchmark_evidence.py"),
                    str(capture)], cwd=evaluator, env=env, check=True)


def evidence(directory, base, candidate, evaluator):
    def read(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))

    for name, suite_dir in SUITES.items():
        report = read(name + ".json")
        validate_suite(suite_dir, report)
        require(report.get("made_from") == made_from(), f"The {name} report belongs to another commit, bundle or run, or was made with changed files")
    require(read("evaluator.json")["benchmark_sha256"] == pin(), "Wrong evaluator")
    require(read("identity.json") == identity(), "Candidate or bundle changed during verification")
    view(read("view.json"))
    require(read("contracts.json")["tools"], "Missing source tool contracts")
    verify_benchmark_reports(evaluator, directory / "retrieval.json")
    comparison = read("compare.json")
    faults = comparison["seeded_faults"]["faults"]
    require(comparison["base_revision"] == base and comparison["candidate_revision"] == candidate
            and comparison["candidate_matches_independent_gold"] is True
            and comparison["deterministic_rerun"] == "match" and comparison["critical_failures"] == []
            and comparison["seeded_faults"]["detected"] is True
            and {f["fault"] for f in faults} == {"reversed_benchmark_sign", "lookahead_future_filing", "blanket_refusal"}
            and all(f["detected"] is True and f["fault"] in f["reasons"] for f in faults),
            "Engine comparison failed")
    week = read("week.json")
    require(week["passed"] is True and week["baseline"]["revision"] == BASELINE
            and len(week["attempts"]) == 10 and all(a["status"] == "passed" for a in week["attempts"]),
            "Incomplete ten-morning replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("digest", "ref", "check-pin", "verify", "identity", "suite", "inventory", "evidence"))
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--evaluator", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--write", action="store_true", help="inventory: replace the list")
    parser.add_argument("--removed", action="store_true", help="inventory: also take tests off the list that are gone")
    args = parser.parse_args()
    if args.action == "ref":
        print("ref=refs/tags/bench-" + pin())
        return
    if args.action == "digest":
        print(digest(args.path.resolve()))
        return
    if args.action == "check-pin":
        print(verify_pin(args.path.resolve()))
        return
    if args.action == "inventory":
        print(json.dumps(inventory(str(args.path), args.write, args.removed), indent=2))
        return
    if args.action == "verify":
        result = {"benchmark_sha256": verify_pin(args.path.resolve()),
                  "benchmark_commit": git(args.path, "rev-parse", "HEAD")}
    elif args.action == "suite":
        before = made_from()
        result = {**suite(str(args.path)), "made_from": before}
        require(made_from() == before, "The plugin changed while its tests ran")
    else:
        result = identity()
        if args.action == "evidence":
            require(args.base and re.fullmatch("[0-9a-f]{40}", args.base), "Expected a base commit")
            require(args.evaluator, "Expected a pinned evaluator checkout")
            if os.environ.get("GITHUB_ACTIONS") == "true":
                require(all(os.environ.get(key) for key in AUTHORITY_KEYS),
                        "Hosted checks require independent historical evidence")
            evidence(args.path, args.base, result["candidate"], args.evaluator)
            result["base"] = args.base
    print(json.dumps(result))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(result, output, indent=2)


if __name__ == "__main__":
    main()

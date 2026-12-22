"""Cold and warm timings of the read paths that verify saved studies.

    python -B -m benchmark.memory_speed                 # N = 10, 50, 200
    python -B -m benchmark.memory_speed --ns 10 50 --profile recall

Each N runs in a fresh child process against a fresh synthetic journal in a
temporary state directory. Cold is the first call for each path
after clearing the projection cache. Warm is the median of subsequent calls
on the same synthetic studies. Daily calls each write a new briefing.
Run again with JARVIS_VERIFY_CACHE=0 for the uncached comparison.
"""
import argparse
import cProfile
import json
import os
import pstats
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
PATHS = ("recall", "search", "daily")


def _calls(state):
    from daily import service
    from kit import interpretations, retrieval
    counter = iter(range(10**6))
    return {
        "recall": lambda: interpretations.recall(state),
        "search": lambda: retrieval.search(state, query="issuer announcement equity return relative to sector"),
        "daily": lambda: service.daily(state, operation_id=f"bench-{next(counter)}"),
    }


def child(n, warm_runs, profile):
    with tempfile.TemporaryDirectory(prefix="jarvis-speed-") as temp:
        return measure(Path(temp), n, warm_runs, profile)


def measure(state, n, warm_runs, profile):
    from benchmark.memory_journal import build_journal
    from kit import warm
    os.environ["JARVIS_STATE_DIR"] = str(state)
    build_journal(state, n)
    calls = _calls(state)
    out = {}
    for name in PATHS:
        warm.clear()
        start = time.perf_counter()
        calls[name]()
        cold = time.perf_counter() - start
        times = []
        for _ in range(warm_runs):
            start = time.perf_counter()
            calls[name]()
            times.append(time.perf_counter() - start)
        out[name] = {"cold": cold, "warm": statistics.median(times)}
    if profile:
        calls[profile]()
        prof = cProfile.Profile()
        prof.enable()
        calls[profile]()
        prof.disable()
        stream = __import__("io").StringIO()
        pstats.Stats(prof, stream=stream).sort_stats("cumulative").print_stats(14)
        out["profile"] = stream.getvalue()
    print(json.dumps(out))


def main():
    from benchmark.environment import without_api_keys
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ns", type=int, nargs="+", default=[10, 50, 200])
    parser.add_argument("--warm-runs", type=int, default=5)
    parser.add_argument("--profile", choices=PATHS, help="print cProfile top entries of one warm call")
    parser.add_argument("--child", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if min(*args.ns, args.warm_runs) < 1:
        parser.error("Choose positive study and repetition counts.")
    if args.child:
        return child(args.child, args.warm_runs, args.profile)
    print(f"{'N':>5} {'path':<7} {'cold s':>9} {'warm s':>9}")
    results = {}
    for n in args.ns:
        cmd = [sys.executable, "-B", "-m", "benchmark.memory_speed", "--child", str(n), "--warm-runs", str(args.warm_runs)]
        if args.profile:
            cmd += ["--profile", args.profile]
        done = subprocess.run(cmd, cwd=ROOT, env=without_api_keys(), stdout=subprocess.PIPE, text=True, check=True)
        data = json.loads(done.stdout.strip().splitlines()[-1])
        results[n] = data
        for name in PATHS:
            print(f"{n:>5} {name:<7} {data[name]['cold']:>9.4f} {data[name]['warm']:>9.4f}")
        if args.profile:
            print(data["profile"])
    if 50 in results and 200 in results:
        for name in PATHS:
            print(f"flatness {name}: warm(200)/warm(50) = {results[200][name]['warm'] / results[50][name]['warm']:.2f}")


if __name__ == "__main__":
    main()

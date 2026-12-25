"""What lab/evaluate.py says about market exposure, and its benchmark. The two t-statistics are checked against numbers from another way of computing them. Needs numpy: run by the Python with Qlib."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from lab import engine  # noqa: E402
import lab_fixture  # noqa: E402

QLIB = os.environ.get("LAB_TEST_PYTHON")
# Loops and plain formulas here, matrices there.
CODE = """
import json, math, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from lab import evaluate as E
def check(y, x):
    n, mx, my = len(y), sum(x) / len(x), sum(y) / len(y)
    sxx = sum((a - mx) ** 2 for a in x)
    beta = sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx
    alpha = my - beta * mx
    left = [b - alpha - beta * a for a, b in zip(x, y)]
    # Alpha is a weighted sum of y. Its Newey-West variance is that of the weighted residuals.
    part = [e * (1 / n - mx * (a - mx) / sxx) for a, e in zip(x, left)]
    robust = sum(p * p for p in part) + 2 * sum((1 - k / (E.LAGS + 1)) * sum(part[i] * part[i - k] for i in range(k, n)) for k in range(1, E.LAGS + 1))
    plain = sum(e * e for e in left) / (n - 2) * (1 / n + mx * mx / sxx)
    return alpha, beta, alpha / math.sqrt(max(plain, robust * n / (n - 2)))
rng, out = np.random.default_rng(5), {}
market = rng.standard_t(5, 1459) * 2 + 0.25
for name, y in {"beta only": 1.5 * market + rng.normal(0, 1, 1459), "skill": 1.5 * market + rng.normal(0.15, 1, 1459), "slow noise": np.convolve(rng.normal(0, 1, 1468), np.ones(10) / 3, "valid")}.items():
    found, t = E._regression(y, market)
    out[name] = [[float(found[0]), float(found[1]), t], list(map(float, check(list(y), list(market)))), E._t_stat(y - market), E._regression(y - market)[1], E._t_stat(y), E._regression(y)[1]]
year = np.arange(1459) // 365.0 % 2 == 0
strong = np.where(year, market + 0.3, market - 0.5)
booms = np.where(year, 1.8, 1.0) * strong + rng.normal(0, 1, 1459)
each = E._regression(booms, strong[:, None] * np.column_stack([year, ~year]))
out["booms"] = [E._regression(booms, strong)[1], each[1], list(map(float, each[0]))]
print(json.dumps({**out, "odd": [E._regression(*given)[1] for given in (([1.0, 2.0], [1.0, 1.0]), ([], []), ([1.0], None), ([2.0] * 9, None), (market, market))]}))
"""


@unittest.skipUnless(QLIB, "Set LAB_TEST_PYTHON to the Python with Qlib.")
class Exposure(unittest.TestCase):
    def test_what_is_left_after_market_exposure(self):
        done = subprocess.run([QLIB, "-B", "-c", CODE, str(ROOT)], capture_output=True, text=True, timeout=100)
        self.assertEqual(done.returncode, 0, done.stderr)
        found = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual(found.pop("odd"), [None] * 5)
        one, each, (_, good, bad) = found.pop("booms")
        self.assertGreater(one, 3)  # One beta takes more risk in good years for skill.
        self.assertLess(abs(each), 2.5)
        self.assertAlmostEqual(good, 1.8, places=1)
        self.assertAlmostEqual(bad, 1.0, places=1)
        for name, (made, expected, plain, careful, *_) in found.items():
            for left, right in zip(made, expected):
                self.assertAlmostEqual(left, right, places=9, msg=name)
            self.assertLessEqual(abs(careful), abs(plain) + 1e-9)
        # The excess return alone would call a strategy that only takes more market risk a find.
        self.assertGreater(found["beta only"][2], 3)
        self.assertLess(abs(found["beta only"][0][2]), 2.5)
        self.assertGreater(found["skill"][0][2], 3)
        self.assertLess(abs(found["slow noise"][5]), abs(found["slow noise"][4]) * 0.5)

    def test_every_formula_meets_the_same_benchmark_and_no_later_price(self):
        with tempfile.TemporaryDirectory() as held:
            clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
            with mock.patch.dict(os.environ, {**clean, engine.DATA_ENV: str(lab_fixture.data(Path(held) / "data")), engine.PYTHON_ENV: QLIB}, clear=True):
                evaluator = engine.Evaluator()
                evaluator.build()
                with ThreadPoolExecutor(3) as pool:
                    # The second has no value on many days, the third the same value for every coin.
                    whole, gaps, same = pool.map(evaluator, ("$close/Ref($close,20)-1", "Log($close/Ref($close,20)-1)", "0*$close"))
        for name in ("sharpe", "max_drawdown", "turnover_daily"):
            self.assertEqual(whole[name]["benchmark"], gaps[name]["benchmark"])
            self.assertNotEqual(whole[name]["strategy"], gaps[name]["strategy"])
        self.assertEqual((whole["n_days"], sorted(whole["yearly"])), (1459, ["2020", "2021", "2022", "2023"]))
        self.assertGreater(same["counts"]["days_chosen_by_name"], 1400)
        self.assertEqual(whole["counts"]["days_chosen_by_name"], 0)
        self.assertTrue(all(isinstance(whole[name], float) for name in ("beta", "alpha_pp", "alpha_t", "alpha_t_yearly_beta", "t_stat_careful")))

    def test_late_coins_and_more_risk_in_good_years_do_not_look_like_skill(self):
        code = """
import datetime as dt, json, sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from types import SimpleNamespace as Book
from lab import evaluate as E
start, days = dt.date(2020, 1, 1), 1459
rng = np.random.default_rng(3)
market = rng.standard_t(5, days) * 0.025 + 0.006
late = 0.6 * market + 0.4 * np.r_[0, market[:-1]] + rng.normal(0, 0.012, days)
dates = [start + dt.timedelta(n) for n in range(days)]
good = np.array([d.year % 2 == 0 for d in dates])
years = market - 0.006 + np.where(good, 0.006, -0.003)
booms = np.where(good, 1.8, 1.0) * years + rng.normal(0, 0.012, days)
for strategy, benchmark in ((late, market), (booms, years)):
    found = E._summary({"days": dates, "strategy": Book(net=list(strategy), turnover=[0]), "benchmark": Book(net=list(benchmark), turnover=[0]), "ics": [], "counts": {}})
    print(json.dumps([found["alpha_t"], found["alpha_t_yearly_beta"]]))
"""
        done = subprocess.run([QLIB, "-B", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=100)
        for name, line in zip(("late", "more risk in good years"), done.stdout.splitlines()[-2:], strict=True):
            with self.subTest(name):
                one, both = json.loads(line)
                self.assertGreater(one, 3)
                self.assertLess(abs(both), 2.5)


if __name__ == "__main__":
    unittest.main()

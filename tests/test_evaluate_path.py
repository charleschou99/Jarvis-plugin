"""How long an account stays below its earlier high, calculated by hand. A bug planted in this calculation was not noticed by any test. Needs numpy: run by the Python with Qlib."""
import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
QLIB = os.environ.get("LAB_TEST_PYTHON")


@unittest.skipUnless(QLIB, "Set LAB_TEST_PYTHON to the Python with Qlib.")
class BelowTheHigh(unittest.TestCase):
    def found(self, *cases):
        code = "import json, sys; sys.path.insert(0, sys.argv[1]); from lab import evaluate as E; print(json.dumps([E._path(one) for one in json.loads(sys.argv[2])]))"
        done = subprocess.run([QLIB, "-B", "-c", code, str(ROOT), json.dumps(cases)], capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_the_longest_time_below_the_high(self):
        cases = {
            "an open fall longer than a recovered one": ([0.10, -0.10, 0.20, -0.05, -0.01, 0.01], (3, 2.0, 3, -0.10)),
            "a recovered fall longer than the open one": ([0.10, -0.10, 0.01, 0.01, 0.20, -0.05], (4, 4.0, 1, -0.10)),
            "nothing recovered": ([-0.10, 0.01, 0.01], (3, None, 3, -0.10)),
            "never below": ([0.01, 0.0, 0.02], (0, None, 0, 0.0)),
        }
        for (name, (_, wanted)), found in zip(cases.items(), self.found(*(given for given, _ in cases.values()))):
            with self.subTest(name):
                self.assertEqual((found["max_recovery_days"], found["avg_recovery_days"], found["unrecovered_days"]), wanted[:3])
                self.assertAlmostEqual(found["max_drawdown"], wanted[3], places=12)

    def test_growth_and_risk(self):
        found = self.found([0.10, -0.10])[0]
        self.assertAlmostEqual(found["cagr"], 0.99 ** (365 / 2) - 1, places=12)
        self.assertAlmostEqual(found["sharpe"], 0.0, places=12)


if __name__ == "__main__":
    unittest.main()

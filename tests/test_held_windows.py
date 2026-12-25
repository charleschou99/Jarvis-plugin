"""The test method for windows of several sessions, checked by hand and on its synthetic file."""
import csv
from decimal import Decimal
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kit import profiles, scope  # noqa: E402
from recipes import held_windows  # noqa: E402

METHOD = json.loads((ROOT / "recipes/held-windows.json").read_text(encoding="utf-8"))
CLOSES = {1: 100, 2: 103, 3: 101, 4: 108, 5: 110, 6: 107, 7: 111}


def sample():
    """Entries on 1 to 4 January 2031, each held for three sessions."""
    return [{"entry_date": f"2031-01-0{day}", "exit_date": f"2031-01-0{day + 3}", "security": "SYN Index", "entry_close": str(CLOSES[day]),
             "odd_day": "odd" if day % 2 else "even", "exit_close": str(CLOSES[day + 3])} for day in range(1, 5)]


def evaluate(rows, hold=3, cost="0.5"):
    order = {"question": "Does the day matter?", "unit": "index points", "analysis_method": {**METHOD, "hold_sessions": hold},
             "approved": {"analysis_method": {**METHOD, "hold_sessions": hold}, "round_trip_cost": cost}}
    return held_windows.evaluate(order, rows)


class HeldWindows(unittest.TestCase):
    def test_by_hand(self):
        result = evaluate(sample())  # The windows start on 1 January (100 to 108) and 4 January (108 to 111).
        values = {item["key"]: Decimal(item["value"]) for item in result["metrics"]}
        self.assertEqual(values, {"odd_mean": Decimal("7.5"), "even_mean": Decimal("2.5"), "mean_excess": Decimal("5"), "all_mean": Decimal("5")})
        self.assertEqual([item["entry"] for item in result["trades"]["fixed_windows"]], ["2031-01-01", "2031-01-04"])
        self.assertEqual([item["entry"] for item in result["trades"]["triggered"]], ["2031-01-01"])

    def test_the_order_of_the_rows_does_not_matter(self):
        rows = self.file()[:59]
        self.assertEqual(evaluate(rows, hold=5), evaluate(rows[::-1], hold=5))

    def test_what_does_not_fit_is_refused(self):
        rows = self.file()[:59]
        changes = {"wrong group": ({"odd_day": "even"}, "does not match the date"), "no price": ({"entry_close": "0"}, "positive closes"),
                   "exit first": ({"exit_date": "2030-12-01"}, "exit after its entry"), "gap": ({"exit_date": "2031-01-09"}, "not consecutive")}
        for name, (change, message) in changes.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, message):
                evaluate([{**rows[0], **change}, *rows[1:]], hold=5)
        for name, bad, message in (("twice", [rows[0], *rows], "one observation per entry"), ("one group", rows[:5], "Both odd-day"), ("empty", [], "one observation")):
            with self.subTest(name), self.assertRaisesRegex(ValueError, message):
                evaluate(bad, hold=5)

    def test_it_is_a_challenge_method_for_synthetic_rows_only(self):
        entry = scope.METHODS["held_windows"]
        self.assertEqual((entry["status"], entry["evidence"], entry["measure"]), ("challenge", ("synthetic",), METHOD["measure"]))
        self.assertEqual(entry["implementations"], (profiles.implementation(METHOD)["implementation_sha256"],))

    def file(self):
        with (ROOT / "tests/fixtures/held-windows-synthetic-v1.csv").open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream))


if __name__ == "__main__":
    unittest.main()

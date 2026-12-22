"""No copy of Jarvis that the benchmark runs can read an API key."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmark import agent, engine, memory_speed, week

KEYS = {"JARVIS_API_KEY": "a", "DEEPSEEK_API_KEY": "b", "OTHER_VENDOR_API_KEY": "c"}
STARTS = {
    "agent": lambda: agent._invoke(ROOT, "state", ["list-topics"]),
    "engine": lambda: engine._invoke(ROOT, "state", ["list-topics"]),
    "week": lambda: week._morning("state", {}),
    "memory_speed": memory_speed.main,
}


class Started(Exception):
    pass


class EnvironmentTests(unittest.TestCase):
    def test_no_api_key_reaches_a_copy_of_jarvis(self):
        for name, start in STARTS.items():
            with (self.subTest(name), patch.dict(os.environ, {**KEYS, "BENCHMARK_KEEPS_THIS": "d"}),
                  patch.object(sys, "argv", ["memory_speed"]),
                  patch("subprocess.run", side_effect=Started) as run):
                with self.assertRaises(Started):
                    start()
                seen = run.call_args.kwargs.get("env") or os.environ
                self.assertIn("BENCHMARK_KEEPS_THIS", seen)
                self.assertEqual(set(KEYS) & set(seen), set())


if __name__ == "__main__":
    unittest.main()

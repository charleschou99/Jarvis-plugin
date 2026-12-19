"""Captured HSTECH baseline: archived brief hash and refused work order."""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmark.week_baseline import BASELINE, capture
from kit.store import digest


def _pinned():
    probe = subprocess.run(
        ["git", "rev-parse", "--verify", BASELINE + "^{commit}"],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    return probe.returncode == 0 and probe.stdout.strip() == BASELINE


class WeekBaselineTests(unittest.TestCase):
    def test_capture_records_the_missing_method_blocker(self):
        if not _pinned():
            self.skipTest("frozen baseline commit is not in this clone")
        result = capture(ROOT)
        self.assertEqual(set(result), {"revision", "event", "stage_seconds", "observations"})
        self.assertEqual(result["revision"], BASELINE)
        event, output = result["event"], result["event"]["output"]
        brief = output["brief"]
        self.assertEqual((event["kind"], event["project"]), ("brief", "gaps"))
        self.assertEqual(output["brief_sha256"], digest(brief))
        self.assertEqual(output["readiness"], "review")
        self.assertEqual(output["execution_readiness"], "Analysis method needs implementation.")
        self.assertIn("HSTECH", brief["question"])
        self.assertNotIn("issuer announcements", brief["question"])
        self.assertEqual(brief["analysis_method"], {"name": "HSTECH constituent overnight gap fills"})
        seen = result["observations"]
        self.assertEqual(seen["readiness"], output["readiness"])
        self.assertEqual(seen["execution_readiness"], output["execution_readiness"])
        self.assertEqual(seen["work_order"], "refused")
        self.assertIn("needs implementation", seen["work_order_error"].lower())
        self.assertNotEqual(seen["work_order_error"], "")
        self.assertEqual(seen["synthetic_reviewer"], "Synthetic reviewer")
        self.assertEqual((seen["daily_cli"], seen["provider"]), ("not_run", "not_run"))
        self.assertEqual(
            set(seen),
            {
                "readiness",
                "execution_readiness",
                "work_order",
                "work_order_error",
                "synthetic_reviewer",
                "daily_cli",
                "provider",
            },
        )
        self.assertEqual(set(result["stage_seconds"]), {"materialize", "create_profile", "framing", "refusal"})
        self.assertTrue(all(isinstance(value, float) and value > 0 for value in result["stage_seconds"].values()))

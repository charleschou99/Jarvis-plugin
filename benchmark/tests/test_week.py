"""Exercise the real process boundary, even when the frozen Git tree is unavailable."""

import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark import week
from kit.store import digest


def _baseline():
    identity = {"profile_id": "gaps", "profile_sha256": "7" * 64, "revision": 1}
    brief = {
        **identity,
        "question": "How often do gaps fill?",
        "implementation_requirements": ["Calculate prior-close fills."],
    }
    output = {
        **identity,
        "brief": brief,
        "brief_sha256": digest(brief),
        "readiness": "review",
        "execution_readiness": "Analysis method needs implementation.",
    }
    return {"event": {"kind": "brief", "project": "gaps", "draft_id": "test", "output": output}}


class WeekTests(unittest.TestCase):
    def test_fresh_processes_restore_agenda_and_first_receipts(self):
        with TemporaryDirectory() as temp, patch.object(week, "capture", return_value=_baseline()):
            state = Path(temp) / "preview"
            report = Path(temp) / "run.json"
            args = ["--state", str(state), "--report", str(report)]
            with redirect_stdout(StringIO()):
                self.assertEqual(week.main(args), 0)
            result = json.loads(report.read_text(encoding="utf-8"))
            self.assertTrue(result["passed"], result["failures"])
            self.assertEqual(len(result["attempts"]), 10)
            self.assertEqual(result["live_model"], "not_run")
            self.assertIsNone(result["avoidable_interventions"])
            first = result["attempts"][0]
            self.assertEqual(week._morning(state, first["input"]), first["receipt"])
            show = [sys.executable, "-B", "-m", "colleague", "--state", str(state), "show", "iv"]
            text = subprocess.check_output(show, cwd=week.REPO, text=True)
            self.assertIn("0.15", text)
            self.assertIn("control for e1", text)
            self.assertIn("keep all events", text)
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                week.main(args)
            self.assertEqual(json.loads(report.read_text(encoding="utf-8")), result)

    def test_timeout_survives_without_retry_or_skipping_a_day(self):
        with TemporaryDirectory() as temp, patch.object(week, "capture", return_value=_baseline()):
            with patch.object(week, "_morning", side_effect=subprocess.TimeoutExpired("preview", 30)) as call:
                result = week.replay(Path(temp))
            self.assertFalse(result["passed"])
            self.assertEqual(call.call_count, 1)
            self.assertIn("TimeoutExpired", result["failures"][0])
            self.assertEqual(result["attempts"][0]["status"], "failed")

    def test_setup_error_is_not_an_agent_attempt(self):
        with (
            TemporaryDirectory() as temp,
            patch.object(week, "capture", side_effect=ValueError("archive missing")),
        ):
            result = week.replay(Path(temp))
            self.assertFalse(result["passed"])
            self.assertEqual(result["attempts"], [])
            self.assertIn("baseline", result["failures"][0])

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit import interpretations


class InterpretationTests(unittest.TestCase):
    def test_history_retry_conflict_and_changed_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = {"run_id": "r1", "profile_id": "p1", "evidence_sha256": "abc", "evidence_status": "verified", "conclusion": "inconclusive"}
            args = dict(operation_id="op1", run_id="r1", evidence_sha256="abc", conclusion="unsupported", rationale="Observed result", revisit="New data")
            with patch.object(interpretations.outcomes, "findings", return_value=[source.copy()]), patch("daily.agenda.items", return_value=[]):
                first = interpretations.record(tmp, **args)
                self.assertEqual(first, interpretations.record(tmp, **args))
                with self.assertRaises(ValueError):
                    interpretations.record(tmp, **{**args, "rationale": "Changed"})
                item = interpretations.recall(tmp)["findings"][0]
                self.assertEqual(item["conclusion"], "unsupported")
                self.assertEqual(item["revisit"], "New data")
            source.update(evidence_status="mismatch", conclusion="inconclusive")
            with patch.object(interpretations.outcomes, "findings", return_value=[source.copy()]), patch("daily.agenda.items", return_value=[]):
                item = interpretations.recall(tmp)["findings"][0]
                self.assertEqual(item["conclusion"], "inconclusive")
                self.assertEqual(len(item["interpretation_history"]), 1)
                with self.assertRaises(ValueError):
                    interpretations.record(tmp, **{**args, "operation_id": "op2"})

    def test_validation_fails_closed_and_recall_does_not_create_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing"
            with patch.object(interpretations.outcomes, "findings", return_value=[]), patch("daily.agenda.items", return_value=[]):
                self.assertEqual(interpretations.recall(path), {"findings": [], "profiles": []})
                self.assertFalse(path.exists())
                with self.assertRaises(ValueError):
                    interpretations.record(path, operation_id="op", run_id="r", evidence_sha256="a", conclusion="validated", rationale="x", revisit="y")

    def test_running_study_uses_order_revision_and_hash(self):
        item = {"profile_id": "p1", "revision": 2, "profile_sha256": "hash2", "status": "approved"}
        order = {"id": "o", "action": "order", "status": "ok", "output": {"approved": {"profile_id": "p1", "revision": 2, "profile_sha256": "hash2"}}}
        run = {"id": "r", "action": "study", "status": "running", "parent": "o"}
        old = {"profile_id": "p1", "revision": 1, "profile_sha256": "hash1", "run_id": "old", "conclusion": "unsupported", "evidence_status": "verified"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(interpretations.outcomes, "findings", return_value=[old]), patch("daily.agenda.items", return_value=[item]), patch("daily.agenda._runs", return_value=[order, run]), patch("kit.profiles.get_profile", side_effect=ValueError):
            status = interpretations.recall(tmp)["profiles"][0]
            self.assertEqual(status["research_status"], "investigating")
            self.assertNotIn("latest_outcome", status)
            order["output"]["approved"]["revision"] = 1
            self.assertEqual(interpretations.recall(tmp)["profiles"][0]["research_status"], "untested")

    @patch("kit.revisions.support", new=lambda *a, **k: None)  # This unit supplies findings without a journal.
    def test_secrets_rejected_and_validation_rechecked(self):
        from kit.store import settings
        source = {"run_id": "r", "profile_id": "p", "evidence_sha256": "abc", "evidence_status": "verified", "conclusion": "inconclusive", "result": {"specification": {}}}
        args = dict(operation_id="op", run_id="r", evidence_sha256="abc", conclusion="validated", rationale="ok", revisit="new data")
        with tempfile.TemporaryDirectory() as tmp, patch.object(interpretations.outcomes, "findings", side_effect=lambda *a, **k: [source.copy()]), patch("daily.agenda.items", return_value=[]), patch("kit.validation.require_scope"), patch("kit.blind.annotate", side_effect=lambda _, found: found), patch("kit.attempts.require_counted", return_value={"raw_attempts": 1}), patch("kit.validation.require_new") as new, patch("kit.validation.require_confirmed", return_value={"grade": "confirmed", "custody": {}, "statement": "Test."}), patch("kit.validation.qualify") as qualify:
            token = settings.set({"TEST_API_KEY": "secret-value"})
            try:
                with self.assertRaises(ValueError):
                    interpretations.record(tmp, **{**args, "rationale": "secret-value"})
                interpretations.record(tmp, **args)
                self.assertEqual(interpretations.recall(tmp)["findings"][0]["conclusion"], "validated")
                qualify.side_effect = ValueError("audit missing")
                result = interpretations.recall(tmp)["findings"][0]
                self.assertEqual(result["conclusion"], "inconclusive")
                self.assertEqual(result["validation_status"], "unverifiable")
                new.assert_called_once()  # When it is recorded, never when it is read.
            finally:
                settings.reset(token)


if __name__ == "__main__":
    unittest.main()

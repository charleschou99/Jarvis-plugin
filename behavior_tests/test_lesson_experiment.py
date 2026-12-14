import tempfile
import unittest

from kit.lesson_experiment import validate_transfer
from kit.store import Journal
from kit.trials import case_prompt


class LessonExperimentTests(unittest.TestCase):
    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.journal = Journal(state.name)
        self.addCleanup(self.journal.db.close)
        self.lesson = {"lesson_id": "example", "factory": "study", "instruction": "Explain the cohort contrast.",
                       "evidence_sha256": "example", "source_run_id": self.run_trial("codex", case="baseline")}

    def run_trial(self, harness, *, lesson=None, case="holdout", model=None, passed=True, wrong_receipt=False):
        payload = {"arguments": {"harness": harness, "model": model}}
        if case:
            task = case_prompt("study", case, lesson)
            payload["case"] = task
            payload["answer"] = {"case_sha256": task["case_sha256"],
                                 "prompt_sha256": "wrong" if wrong_receipt else task.get("prompt_sha256")}
        telemetry = {"status": "off"}
        run_id = self.journal.start("study", "trial-study", None, payload, telemetry)
        output = {} if passed else {"error": "Failed check"}
        self.journal.finish(run_id, "ok" if passed else "failed", output, telemetry,
                            {"criteria": "trial-study/v1", "verdict": "provisional_pass" if passed else "provisional_fail"})
        return run_id

    def pair(self, harness, *, model=None, lesson_model=None):
        return [self.run_trial(harness, model=model, passed=False),
                self.run_trial(harness, lesson=self.lesson, model=lesson_model)]

    def test_two_harnesses_with_failed_controls_and_unreported_models(self):
        self.run_trial("codex", case=None, passed=False)
        pairs = [self.pair("codex"), self.pair("cursor")]
        evidence = validate_transfer(self.journal, self.lesson, pairs)
        self.assertEqual([pair["harness"] for pair in evidence], ["codex", "cursor"])
        self.assertEqual(evidence[0]["control_verdict"], "provisional_fail")
        self.assertEqual(evidence[0]["lesson_verdict"], "provisional_pass")

    def test_retry_cannot_replace_first_attempt(self):
        self.run_trial("codex", lesson=self.lesson, passed=False)
        pairs = [self.pair("codex"), self.pair("cursor")]
        with self.assertRaisesRegex(ValueError, "first recorded attempt"):
            validate_transfer(self.journal, self.lesson, pairs)

    def test_models_must_match_within_each_harness(self):
        pairs = [self.pair("codex", model="a", lesson_model="b"), self.pair("cursor")]
        with self.assertRaisesRegex(ValueError, "reported model"):
            validate_transfer(self.journal, self.lesson, pairs)

    def test_answer_from_wrong_prompt_is_not_control_evidence(self):
        pairs = [[self.run_trial("codex", passed=False, wrong_receipt=True),
                  self.run_trial("codex", lesson=self.lesson)], self.pair("cursor")]
        with self.assertRaisesRegex(ValueError, "control answer"):
            validate_transfer(self.journal, self.lesson, pairs)

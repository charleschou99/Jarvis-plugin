"""The typed specification through the MCP tools a chat client calls."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

import server
from kit import specification

sys.path.append(str(Path(__file__).resolve().parents[1] / "behavior_tests"))
from spec_support import specified  # noqa: E402


class SpecificationTools(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(patch.dict(os.environ, {"JARVIS_STATE_DIR": folder.name}))
        self.example = server.jarvis_get_example(topic="index-options")

    def study(self, request):
        draft = server.jarvis_frame_brief(server.ResearchRequest(**request), topic="index-options", operation_id="one")
        approved = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], "TEST ONLY")
        order = server.jarvis_create_work_order(approved["approval_id"])
        server.jarvis_split_dataset(self.example["dataset_id"], **self.example["split"])
        return draft, server.jarvis_run_study(order["run_id"], self.example["dataset_id"])

    def test_the_brief_shows_every_clause_and_the_result_carries_the_trace(self):
        request = specified(self.example["request"], self.example["split"]["training_through"])
        draft, study = self.study(request)
        self.assertEqual(draft["specification_markdown"], specification.markdown(request["specification"]))
        self.assertEqual(len(draft["specification_markdown"].splitlines()), len(specification.CLAUSES))
        self.assertNotIn("notice", study)
        self.assertEqual(len(study["output"]["specification"]["trace"]["rows"]), study["output"]["n"])

    def test_without_one_the_result_is_labelled(self):
        draft, study = self.study(self.example["request"])
        self.assertNotIn("specification_markdown", draft)
        self.assertEqual(study["notice"], specification.LABEL)
        self.assertEqual(server.jarvis_get_run(study["run_id"])["notice"], specification.LABEL)
        self.assertEqual(server.jarvis_recall(run_id=study["run_id"])["findings"][0]["notice"], specification.LABEL)

    def test_an_invalid_one_is_refused_by_name(self):
        with self.assertRaisesRegex(server.ToolError, "Unknown specification clause: sizing"):
            server.jarvis_frame_brief(server.ResearchRequest(**self.example["request"], specification={"sizing": {}}), topic="index-options")
        with self.assertRaises(ValidationError):
            server.ResearchRequest(**self.example["request"], specification="equal weight")


if __name__ == "__main__":
    unittest.main()

"""Synthetic software experiment and immutable user split regression tests."""
import os
import tempfile
import unittest
from unittest.mock import patch

import server
from mcp.server.mcpserver.exceptions import ToolError
from kit import datasets, engine, validation
from kit.store import Journal
from recipes import software_ab


class SoftwareABTests(unittest.TestCase):
    def test_end_to_end_and_immutable_split(self):
        with tempfile.TemporaryDirectory() as state, patch.dict(os.environ, {"JARVIS_STATE_DIR": state}):
            example = server.jarvis_get_example(topic="software-ab")
            draft = server.jarvis_frame_brief(request=server.ResearchRequest(**example["request"]), topic="software-ab")
            self.assertEqual(draft["output"]["readiness"], "review")
            approval = server.jarvis_approve_brief(draft["run_id"], draft["output"]["brief_sha256"], reviewer="SYNTHETIC TEST")
            order = server.jarvis_create_work_order(approval["approval_id"])
            split = server.jarvis_split_dataset(example["dataset_id"], **example["split"])
            self.assertEqual(split, server.jarvis_split_dataset(example["dataset_id"], **example["split"]))
            with self.assertRaises(ToolError):
                server.jarvis_split_dataset(example["dataset_id"], user_column="user_id", training_percent=60)
            with self.assertRaises(ToolError):
                server.jarvis_run_study(order["run_id"], example["dataset_id"], partition="holdout")
            train = server.jarvis_run_study(order["run_id"], example["dataset_id"])
            server.jarvis_freeze_training(train["run_id"])
            holdout = server.jarvis_run_study(order["run_id"], example["dataset_id"], partition="holdout")
            finding = server.jarvis_recall(run_id=holdout["run_id"])["findings"][0]
            self.assertEqual(finding["evidence_status"], "verified")
            self.assertEqual(finding["result"], holdout["output"])
            self.assertEqual(train["output"]["n"] + holdout["output"]["n"], 100)
            db = Journal.reader(state)
            try:
                a = datasets.partition_rows(db, split["partitions"]["training"])
                b = datasets.partition_rows(db, split["partitions"]["holdout"])
                self.assertFalse({r["user_id"] for r in a} & {r["user_id"] for r in b})
                saved_run = db.get(holdout["run_id"])
                self.assertEqual(validation._identities(db, saved_run), set())
                for row in saved_run["input"]["rows"]:
                    row["event_id"] = "unrelated"
                self.assertEqual(validation._identities(db, saved_run), set())
            finally:
                db.db.close()
        with tempfile.TemporaryDirectory() as state:
            again = engine.operate(state, "split-dataset", dataset_id="synthetic-software-ab", user_column="user_id", training_percent=70)
            self.assertEqual(split["partitions"], again["partitions"])

    def test_invalid_observations(self):
        method = {"user_column": "user_id", "outcome_column": "converted", "benchmark": {"column": "variant", "control": "A", "treatment": "B"}}
        order = {"analysis_method": method, "question": "conversion"}
        good = [{"user_id": "1", "variant": "A", "converted": "1"}, {"user_id": "2", "variant": "B", "converted": "0"}]
        for bad in ([good[0], good[0]], [good[0]], [good[0], {**good[1], "variant": "C"}], [good[0], {**good[1], "converted": "yes"}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                software_ab.evaluate(order, bad)

    def test_ambiguous_split_and_recipe_capability(self):
        with tempfile.TemporaryDirectory() as state:
            with self.assertRaises(ValueError):
                engine.operate(state, "split-dataset", dataset_id="synthetic-software-ab", user_column="user_id", training_through="2026-01-01")
            with self.assertRaises(ValueError):
                datasets.validate_method_split({"module": "paired_event_change", "user_column": "user_id"}, {"kind": "user_hash", "user_column": "user_id"}, engine.ROOT)
            with self.assertRaises(ValueError):
                datasets.validate_method_split({"module": "software_ab"}, {"kind": "chronological", "date_column": "date"}, engine.ROOT)
            with self.assertRaises(ValueError):
                datasets.validate_method_split({"module": "software_ab", "user_column": "user_id"},
                                               {"kind": "user_hash", "user_column": "other"}, engine.ROOT)


if __name__ == "__main__":
    unittest.main()


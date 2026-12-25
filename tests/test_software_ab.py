"""Synthetic software experiment and immutable user split regression tests."""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import server
from mcp.server.mcpserver.exceptions import ToolError
from kit import datasets, engine, outcomes, validation
from kit.store import Journal
from recipes import software_ab
from tests.fixtures import history

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)  # never read this machine's own data


class SoftwareABTests(unittest.TestCase):
    def test_end_to_end_and_immutable_split(self):
        """A finished A/B study saved before Jarvis became finance-only still reads and verifies as it did."""
        with tempfile.TemporaryDirectory() as state, patch.dict(os.environ, {"JARVIS_STATE_DIR": state}):
            ids = history.restore(state)
            old = ids["study"]
            train, holdout = ({"run_id": old[name], "output": server.jarvis_get_run(old[name])["output"]} for name in ("training", "holdout"))
            found = json.loads(json.dumps(outcomes.findings(state, profile_id=old["draft"]["profile_id"])))
            # These studies predate the method archive. The finding now also says that the installed code reproduced them.
            self.assertEqual([item.pop("replay") for item in found], [{"runtime": "installed", "archive": None}] * 2)
            self.assertEqual(found, ids["expected"]["findings"])
            for refused in (lambda: server.jarvis_run_study(old["order"], "synthetic-software-ab"),
                            lambda: server.jarvis_run_study(old["order"], "synthetic-software-ab", partition="holdout"),
                            lambda: server.jarvis_freeze_training(old["training"]),
                            lambda: server.jarvis_split_dataset("synthetic-software-ab", **history.SPLIT)):
                with self.assertRaisesRegex(ToolError, "finance-only scope"):
                    refused()
            reader = Journal.reader(state)
            try:
                split = datasets.split_record(reader, "synthetic-software-ab")
            finally:
                reader.db.close()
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
            # The splitting rule itself is kept for a future cataloged method. It is immutable and repeatable.
            with patch.object(datasets.scope, "check_split"):
                again = engine.operate(state, "split-dataset", dataset_id="synthetic-software-ab", **history.SPLIT)
                self.assertEqual(split["partitions"], again["partitions"])
                self.assertEqual(again, engine.operate(state, "split-dataset", dataset_id="synthetic-software-ab", **history.SPLIT))
                with self.assertRaisesRegex(ValueError, "immutable split"):
                    engine.operate(state, "split-dataset", dataset_id="synthetic-software-ab", user_column="user_id", training_percent=60)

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


"""Split before exploration: gated, journaled partition reads (kit/exploration.py)."""
import json

import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import DATASET, TRAINING_THROUGH, ClaimTestCase
from kit import datasets, exploration
from kit.refusals import Refused
from kit.store import Journal, encode


class ExplorationGateTests(ClaimTestCase):
    def refused(self, reason, call, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def test_read_is_refused_before_a_split_is_recorded(self):
        catalog = self.operator_catalog()
        error = self.refused("split_missing", exploration.read_partition, self.state, DATASET, "training",
                             purpose="first look", catalog=catalog)
        self.assertEqual(error.subject, DATASET)
        self.assertEqual(exploration.reads(self.state), [])
        self.refused("unknown_dataset", exploration.read_partition, self.state, "no-such-set", "training",
                     purpose="first look", catalog=catalog)
        self.refused("invalid_role", exploration.read_partition, self.state, DATASET, "everything",
                     purpose="first look", catalog=catalog)

    def test_holdout_is_refused_before_training_is_frozen(self):
        catalog = self.ready_dataset()
        self.refused("holdout_not_frozen", exploration.read_partition, self.state, DATASET, "holdout",
                     purpose="peek", catalog=catalog)
        training = exploration.read_partition(self.state, DATASET, "training", purpose="explore",
                                              catalog=catalog)
        self.refused("split_missing", exploration.freeze, self.state, "other-set", choices={},
                     frozen_by="TEST ONLY", catalog={**catalog, "other-set": catalog[DATASET]})
        frozen = exploration.freeze(self.state, DATASET, choices={"script": "dte_primary.py"},
                                    frozen_by="TEST ONLY", catalog=catalog)
        self.assertEqual(frozen["training_partition_id"], self.split["partitions"]["training"]["partition_id"])
        self.assertEqual(exploration.frozen(self.state, DATASET), frozen)
        holdout = exploration.read_partition(self.state, DATASET, "holdout", purpose="apply frozen choices",
                                             catalog=catalog)
        self.assertEqual(holdout["role"], "holdout")
        self.assertTrue(all(row["date"] > TRAINING_THROUGH for row in holdout["rows"]))
        # Only the two successful reads were journaled, in order.
        self.assertEqual([item["read_id"] for item in exploration.reads(self.state)],
                         [training["read_id"], holdout["read_id"]])

    def test_freeze_is_immutable(self):
        catalog = self.ready_dataset()
        first = exploration.freeze(self.state, DATASET, choices={"window": "two sessions"},
                                   frozen_by="TEST ONLY", catalog=catalog)
        again = exploration.freeze(self.state, DATASET, choices={"window": "two sessions"},
                                   frozen_by="TEST ONLY", catalog=catalog)
        self.assertEqual(first, again)
        self.refused("already_frozen", exploration.freeze, self.state, DATASET,
                     choices={"window": "three sessions"}, frozen_by="TEST ONLY", catalog=catalog)

    def test_successful_read_is_journaled_with_its_partition(self):
        catalog = self.ready_dataset()
        read = exploration.read_partition(self.state, DATASET, "training", purpose="explore", catalog=catalog)
        partition = self.split["partitions"]["training"]
        self.assertEqual((read["dataset_id"], read["role"], read["purpose"]), (DATASET, "training", "explore"))
        self.assertEqual((read["partition_id"], read["sha256"], read["row_count"]),
                         (partition["partition_id"], partition["sha256"], partition["row_count"]))
        db = Journal(self.state)
        try:
            self.assertEqual(read["rows"], datasets.partition_rows(db, partition))
        finally:
            db.db.close()
        stored = exploration.get_read(self.state, read["read_id"])
        self.assertEqual(stored, {key: value for key, value in read.items() if key != "rows"})
        self.assertEqual(exploration.reads(self.state, DATASET), [stored])
        self.assertEqual(exploration.reads(self.state, "other-set"), [])
        self.assertEqual(exploration.read_rows(self.state, read["read_id"]), read["rows"])
        self.refused("unknown_read", exploration.get_read, self.state, "0" * 32)

    def test_tampered_partition_rows_are_refused(self):
        catalog = self.ready_dataset()
        read = exploration.read_partition(self.state, DATASET, "training", purpose="explore", catalog=catalog)
        rows = json.loads(encode(read["rows"]))
        rows[0]["expiry"] = "2031-12-31"
        self.execute("UPDATE dataset_partitions SET rows=? WHERE id=?", (encode(rows), read["partition_id"]))
        self.refused("partition_changed", exploration.read_rows, self.state, read["read_id"])
        self.refused("partition_changed", exploration.read_partition, self.state, DATASET, "training",
                     purpose="explore again", catalog=catalog)

    def test_changed_registration_is_refused_after_split(self):
        catalog = self.ready_dataset()
        changed = {DATASET: {**catalog[DATASET], "version": "2"}}
        self.refused("source_changed", exploration.read_partition, self.state, DATASET, "training",
                     purpose="explore", catalog=changed)

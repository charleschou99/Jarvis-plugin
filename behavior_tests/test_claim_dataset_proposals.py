"""Dataset registration by proposal and human approval (kit/dataset_proposals.py).

Planted errors: a reused ticker that carries an earlier ticker's rows next to its own
(duplicate_entity_rows, partial overlap), a placeholder weight column (constant_column) and
a duplicated key under a declared unique key (declared check). The clean tables and a table
where two tickers coincide on a single row trip none of the checks.
"""
import csv
from datetime import date, timedelta
from hashlib import sha256
import os
from unittest.mock import patch

import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import DATASET, TRAINING_THROUGH, ClaimTestCase
from kit import dataset_proposals, exploration
from kit.refusals import Refused
from kit.store import digest, encode

UNIQUE = [{"check": "unique_key", "columns": ["contract_id", "date"]}]


class DatasetProposalTests(ClaimTestCase):
    def propose(self, fixture, dataset_id=DATASET, checks=UNIQUE, kind="observations"):
        return dataset_proposals.propose(self.state, dataset_id=dataset_id, kind=kind,
                                         source="Synthetic agent pull", version="1",
                                         path=self.copy(fixture), checks=checks, proposed_by="agent")

    def refused(self, reason, call, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def test_clean_tables_raise_no_flags_and_pass_declared_checks(self):
        contracts = self.propose("contracts_clean.csv")
        self.assertEqual(contracts["status"], "proposed")
        self.assertEqual(contracts["flags"], [])
        self.assertEqual([item["status"] for item in contracts["declared"]], ["passed"])
        self.assertEqual(contracts["row_count"], 16)
        self.assertEqual(contracts["columns"], ["date", "contract_id", "underlying", "expiry", "close"])
        self.assertEqual(contracts["sha256"],
                         sha256((self.work / "contracts_clean.csv").read_bytes()).hexdigest())
        membership = self.propose("membership_clean.csv", "desk-membership",
                                  checks=[{"check": "unique_key", "columns": ["index_id", "member"]}])
        self.assertEqual(membership["flags"], [])
        self.assertEqual([item["status"] for item in membership["declared"]], ["passed"])
        # Neither clean table has a constant column, so neither carries a note.
        self.assertEqual(contracts["notes"], [])
        self.assertEqual(membership["notes"], [])

    def test_reused_ticker_with_its_own_later_rows_is_flagged_and_cannot_be_approved_silently(self):
        # CYRN is a live ticker: four rows copied from ALDR plus three genuine later rows of its own.
        proposal = self.propose("prices_reused_id.csv", "desk-prices",
                                checks=[{"check": "unique_key", "columns": ["date", "ticker"]}])
        # The declared key holds: the copies sit under a different id, so only the heuristic sees them.
        self.assertEqual([item["status"] for item in proposal["declared"]], ["passed"])
        flag, = proposal["flags"]
        self.assertEqual(flag["check"], "duplicate_entity_rows")
        self.assertEqual(flag["columns"], ["ticker"])
        self.assertEqual(flag["entities"], ["ALDR", "CYRN"])
        self.assertEqual(flag["shared_rows"], 4)
        # ALDR has 6 rows, CYRN 7: the 4 shared rows are 4/6 of the smaller entity.
        self.assertAlmostEqual(flag["shared_fraction"], 4 / 6, places=3)
        self.assertEqual(proposal["notes"], [])
        error = self.refused("unacknowledged_flag", dataset_proposals.approve, self.state,
                             proposal["proposal_id"], proposal["proposal_sha256"], reviewer="TEST ONLY")
        self.assertEqual(error.subject, "desk-prices")
        self.assertIsNone(dataset_proposals.approval(self.state, "desk-prices"))
        self.assertNotIn("desk-prices", dataset_proposals.catalog(self.state))
        approved = dataset_proposals.approve(
            self.state, proposal["proposal_id"], proposal["proposal_sha256"], reviewer="TEST ONLY",
            acknowledged_flags={flag["flag_id"]: "CYRN history before listing checked by hand."})
        self.assertEqual(approved["acknowledged_flags"],
                         {flag["flag_id"]: "CYRN history before listing checked by hand."})

    def test_a_single_coinciding_row_between_entities_is_not_flagged(self):
        # BEXO matches ALDR on one date with the same values once; honest data can do that.
        self.assertGreater(dataset_proposals.MIN_SHARED_ROWS, 1)
        proposal = self.propose("prices_single_coincidence.csv", "desk-prices",
                                checks=[{"check": "unique_key", "columns": ["date", "ticker"]}])
        self.assertEqual(proposal["flags"], [])
        self.assertEqual([item["status"] for item in proposal["declared"]], ["passed"])

    def test_placeholder_weight_column_is_flagged_without_any_hint(self):
        proposal = self.propose("membership_placeholder.csv", "desk-membership", checks=())
        self.assertEqual(proposal["declared"], [])
        flag, = proposal["flags"]
        self.assertEqual(flag["check"], "constant_column")
        self.assertEqual(flag["columns"], ["weight"])
        args = (self.state, proposal["proposal_id"], proposal["proposal_sha256"])
        self.refused("unacknowledged_flag", dataset_proposals.approve, *args, reviewer="TEST ONLY")
        self.refused("unacknowledged_flag", dataset_proposals.approve, *args, reviewer="TEST ONLY",
                     acknowledged_flags={flag["flag_id"]: "  "})
        self.refused("unknown_flag", dataset_proposals.approve, *args, reviewer="TEST ONLY",
                     acknowledged_flags={flag["flag_id"]: "Equal weights by design.", "made-up": "x"})
        self.assertIsNone(dataset_proposals.approval(self.state, "desk-membership"))

    def test_violated_declared_key_blocks_even_when_flags_are_acknowledged(self):
        proposal = self.propose("contracts_duplicate_key.csv")
        self.assertEqual(proposal["flags"], [])
        violated, = proposal["declared"]
        self.assertEqual((violated["check"], violated["status"]), ("unique_key", "violated"))
        error = self.refused("declared_check_violated", dataset_proposals.approve, self.state,
                             proposal["proposal_id"], proposal["proposal_sha256"], reviewer="TEST ONLY",
                             acknowledged_flags={})
        self.assertEqual(error.subject, DATASET)
        self.assertNotIn(DATASET, dataset_proposals.catalog(self.state))

    def test_existing_or_reserved_ids_are_refused(self):
        registry = self.work / "registry.json"
        # Different bytes from the table proposed below: the same content under a second id is refused.
        operator = self.copy("membership_clean.csv", "operator.csv")
        registry.write_text(encode({"operator-set": {
            "path": operator.name, "version": "1", "source": "Operator fixture", "kind": "observations",
            "sha256": sha256(operator.read_bytes()).hexdigest()}}), encoding="utf-8")
        with patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(registry)}):
            self.refused("dataset_exists", self.propose, "contracts_clean.csv", "operator-set")
            self.refused("invalid_id", self.propose, "contracts_clean.csv", "synthetic-desk")
            self.refused("invalid_kind", self.propose, "contracts_clean.csv", kind="prices")
            first = self.propose("contracts_clean.csv")
            dataset_proposals.approve(self.state, first["proposal_id"], first["proposal_sha256"],
                                      reviewer="TEST ONLY")
            self.refused("dataset_exists", self.propose, "contracts_clean.csv")
            catalog = dataset_proposals.catalog(self.state)
            self.assertEqual(catalog["operator-set"]["evidence"], "operator_registered")
            self.assertEqual(catalog[DATASET]["evidence"], dataset_proposals.APPROVED_EVIDENCE)

    def test_declared_checks_must_name_known_checks_and_columns(self):
        self.refused("unknown_check", self.propose, "contracts_clean.csv",
                     checks=[{"check": "looks_fine", "columns": ["close"]}])
        self.refused("unknown_column", self.propose, "contracts_clean.csv",
                     checks=[{"check": "unique_key", "columns": ["ticker"]}])
        self.refused("unreadable", dataset_proposals.propose, self.state, dataset_id=DATASET,
                     kind="observations", source="Synthetic agent pull", version="1",
                     path=self.work / "missing.csv")

    def test_approval_needs_the_exact_hash_and_freezes_the_proposed_bytes(self):
        proposal = self.propose("contracts_clean.csv")
        original = (self.work / "contracts_clean.csv").read_bytes()
        self.refused("unknown_proposal", dataset_proposals.approve, self.state, "0" * 32,
                     proposal["proposal_sha256"], reviewer="TEST ONLY")
        self.refused("hash_mismatch", dataset_proposals.approve, self.state, proposal["proposal_id"],
                     "0" * 64, reviewer="TEST ONLY")
        self.refused("invalid_reviewer", dataset_proposals.approve, self.state, proposal["proposal_id"],
                     proposal["proposal_sha256"], reviewer=" ")
        # The agent edits its pulled file after proposing: the approved snapshot must not change.
        (self.work / "contracts_clean.csv").write_text("date,contract_id\n2031-03-05,SWAPPED\n", encoding="utf-8")
        approved = dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                             reviewer="TEST ONLY")
        self.assertEqual(approved["evidence"], dataset_proposals.APPROVED_EVIDENCE)
        self.assertNotIn(approved["evidence"], ("operator_registered", "synthetic"))
        self.assertEqual(approved["sha256"], proposal["sha256"])
        self.assertEqual(dataset_proposals.get_proposal(self.state, proposal["proposal_id"])["status"], "approved")
        self.assertEqual(dataset_proposals.approval(self.state, DATASET)["proposal_sha256"],
                         proposal["proposal_sha256"])
        entry = dataset_proposals.catalog(self.state)[DATASET]
        self.assertEqual(set(entry), {"kind", "path", "source", "version", "sha256", "evidence"})
        self.assertEqual(entry["path"].read_bytes(), original)
        self.assertEqual(entry["sha256"], proposal["sha256"])

    def test_approved_dataset_is_split_and_read_through_the_gate(self):
        proposal = self.propose("contracts_clean.csv")
        dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                  reviewer="TEST ONLY")
        with self.assertRaises(Refused) as caught:
            exploration.read_partition(self.state, DATASET, "training", purpose="first look")
        self.assertEqual(caught.exception.reason, "split_missing")
        record = exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        self.assertEqual(record["source"]["evidence"], dataset_proposals.APPROVED_EVIDENCE)
        read = exploration.read_partition(self.state, DATASET, "training", purpose="first look")
        self.assertEqual(read["row_count"], 8)
        self.assertEqual(read["partition_id"], record["partitions"]["training"]["partition_id"])
        self.assertTrue(all(row["date"] <= TRAINING_THROUGH for row in read["rows"]))
        with self.assertRaises(Refused) as caught:
            exploration.read_partition(self.state, DATASET, "holdout", purpose="peek")
        self.assertEqual(caught.exception.reason, "holdout_not_frozen")


def day(offset):
    return (date(2031, 1, 1) + timedelta(days=offset)).isoformat()


class QuietHeuristicTests(ClaimTestCase):
    """The default heuristics stay quiet on honest table shapes (generated synthetic tables)."""

    def propose_rows(self, dataset_id, header, rows, checks=()):
        path = self.work / (dataset_id + ".csv")
        with path.open("w", encoding="utf-8", newline="") as handle:
            csv.writer(handle, lineterminator="\n").writerows([header, *rows])
        return dataset_proposals.propose(self.state, dataset_id=dataset_id, kind="observations",
                                         source="Synthetic generated table", version="1", path=path,
                                         checks=checks, proposed_by="agent")

    def test_single_entity_table_gets_a_note_not_a_flag(self):
        rows = [[day(i), "ZEPH", f"{20 + i * 0.25:.2f}"] for i in range(30)]
        proposal = self.propose_rows("zeph-daily", ["date", "security", "close"], rows)
        self.assertEqual(proposal["flags"], [])
        note, = proposal["notes"]
        self.assertEqual((note["check"], note["columns"], note["value"]), ("constant_column", ["security"], "ZEPH"))
        # Notes are part of the hashed proposal.
        self.assertEqual(proposal["proposal_sha256"],
                         digest({key: value for key, value in proposal.items()
                                 if key not in ("proposal_sha256", "status")}))
        approved = dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                             reviewer="TEST ONLY")
        self.assertEqual(approved["acknowledged_flags"], {})

    def test_constant_empty_column_is_flagged_and_constant_text_is_noted(self):
        rows = [[day(i), "ZEPH", f"{20 + i * 0.25:.2f}", ""] for i in range(30)]
        proposal = self.propose_rows("zeph-daily", ["date", "security", "close", "adjusted"], rows)
        flag, = proposal["flags"]
        self.assertEqual((flag["check"], flag["columns"]), ("constant_column", ["adjusted"]))
        self.assertEqual([note["columns"] for note in proposal["notes"]], [["security"]])

    def test_membership_snapshots_raise_no_duplicate_flags(self):
        members = [f"M{index:02d}" for index in range(1, 41)]
        snapshots = [day(7 * week) for week in range(12)]
        weighted = [[as_of, member, "0.025"] for as_of in snapshots for member in members]
        proposal = self.propose_rows("desk-snapshots", ["as_of", "member", "weight"], weighted)
        # The constant numeric weight is a placeholder flag; the members are not duplicates of each other.
        self.assertEqual([(flag["check"], flag["columns"]) for flag in proposal["flags"]],
                         [("constant_column", ["weight"])])
        bare = [[as_of, member] for as_of in snapshots for member in members]
        proposal = self.propose_rows("desk-snapshots-bare", ["as_of", "member"], bare)
        self.assertEqual(proposal["flags"], [])
        self.assertEqual(proposal["notes"], [])

    def test_coincidences_below_the_share_floor_are_not_flagged_on_a_long_table(self):
        coincide = {10, 50, 90, 130, 170}
        rows = [[day(i), "AAA", str(1000 + i)] for i in range(400)]
        # BBB is honest: its coarse values meet AAA's on five of 400 dates.
        rows += [[day(i), "BBB", str(1000 + i if i in coincide else 5000 + i)] for i in range(400)]
        # CCC is a reused id: 30 rows copied from AAA plus 30 genuine rows of its own.
        rows += [[day(i), "CCC", str(1000 + i)] for i in range(200, 230)]
        rows += [[day(i), "CCC", str(9000 + i)] for i in range(400, 430)]
        self.assertLess(len(coincide) / 400, dataset_proposals.MIN_SHARED_FRACTION)
        self.assertGreaterEqual(len(coincide), dataset_proposals.MIN_SHARED_ROWS)
        proposal = self.propose_rows("desk-daily", ["date", "ticker", "value"], rows,
                                     checks=[{"check": "unique_key", "columns": ["date", "ticker"]}])
        flag, = proposal["flags"]
        self.assertEqual((flag["check"], flag["columns"], flag["entities"]),
                         ("duplicate_entity_rows", ["ticker"], ["AAA", "CCC"]))
        self.assertEqual(flag["shared_rows"], 30)
        self.assertAlmostEqual(flag["shared_fraction"], 0.5, places=3)

    def test_many_sharing_pairs_give_one_summary_flag_that_still_needs_acknowledgement(self):
        tickers = [f"T{index}" for index in range(1, 9)]  # 8 ids with the same series: 28 pairs
        rows = [[day(i), ticker, str(100 + i)] for ticker in tickers for i in range(10)]
        self.assertGreater(28, dataset_proposals.MAX_PAIR_FLAGS)
        proposal = self.propose_rows("desk-clones", ["date", "ticker", "value"], rows)
        flag, = proposal["flags"]
        self.assertEqual((flag["check"], flag["columns"], flag["summary"]),
                         ("duplicate_entity_rows", ["ticker"], True))
        self.assertEqual(flag["pair_count"], 28)
        self.assertEqual(len(flag["examples"]), dataset_proposals.SUMMARY_EXAMPLES)
        for example in flag["examples"]:
            self.assertEqual(len(set(example["entities"]) & set(tickers)), 2)
            self.assertEqual(example["shared_rows"], 10)
            self.assertAlmostEqual(example["shared_fraction"], 1.0, places=3)
        args = (self.state, proposal["proposal_id"], proposal["proposal_sha256"])
        with self.assertRaises(Refused) as caught:
            dataset_proposals.approve(*args, reviewer="TEST ONLY")
        self.assertEqual(caught.exception.reason, "unacknowledged_flag")
        approved = dataset_proposals.approve(*args, reviewer="TEST ONLY",
                                             acknowledged_flags={flag["flag_id"]: "One series under eight ids."})
        self.assertEqual(list(approved["acknowledged_flags"]), [flag["flag_id"]])

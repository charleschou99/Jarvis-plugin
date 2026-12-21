"""Claim receipts and grades (kit/receipts.py): computed, sourced and judgment claims.

Planted errors: a raw-path input (input_not_gated), an edited script (script_changed), an
edited input partition (input_changed) and invented citations (capture_missing,
excerpt_not_in_capture).
"""
from hashlib import sha256
import json
from pathlib import Path

import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import (DATASET, DTE_DEFINITION, NOTICE_EXCERPT, PRIMARY_VALUES, ClaimTestCase, reasons,
                            subjects)
from kit import receipts
from kit.refusals import Refused
from kit.store import encode


class ComputedReceiptTests(ClaimTestCase):
    def test_computed_claim_pins_script_inputs_definition_and_value(self):
        self.ready_dataset()
        read = self.training_read()
        claim = self.record_dte("mean_dte", read=read, decimals=1)
        script = self.work / "dte_primary.py"
        self.assertEqual(claim["kind"], "computed")
        self.assertEqual(claim["value"], PRIMARY_VALUES["mean_dte"])
        self.assertEqual(claim["definition"], DTE_DEFINITION)
        self.assertEqual(claim["script_sha256"], sha256(script.read_bytes()).hexdigest())
        self.assertEqual(Path(claim["script_path"]).resolve(), script.resolve())
        self.assertEqual(claim["inputs"], {"contracts": {
            "read_id": read["read_id"], "dataset_id": DATASET, "role": "training",
            "partition_id": read["partition_id"], "sha256": read["sha256"]}})
        self.assertEqual(claim["value_key"], "mean_dte")
        self.assertEqual(claim["tolerance"], 0)
        self.assertRegex(claim["receipt_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(receipts.claim(self.state, "mean_dte"), claim)
        self.assertEqual(receipts.check_claim(self.state, "mean_dte"), [])
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recorded")

    def test_input_read_from_a_raw_path_is_refused(self):
        self.ready_dataset()
        raw = self.copy("contracts_clean.csv", "pulled.csv")
        script = self.copy("dte_primary.py")
        with self.assertRaises(Refused) as caught:
            receipts.record_computed(self.state, "mean_dte", script=script,
                                     inputs={"contracts": {"path": str(raw)}}, definition=DTE_DEFINITION)
        self.assertEqual((caught.exception.reason, caught.exception.subject), ("input_not_gated", "mean_dte"))
        with self.assertRaises(Refused) as caught:
            receipts.record_computed(self.state, "mean_dte", script=script,
                                     inputs={"contracts": {"read_id": "0" * 32}}, definition=DTE_DEFINITION)
        self.assertEqual(caught.exception.reason, "unknown_read")
        self.assertEqual(receipts.claims(self.state), [])

    def test_recording_refuses_bad_ids_duplicates_and_missing_values(self):
        self.record_dte("contract_count")
        with self.assertRaises(Refused) as caught:
            self.record_dte("contract_count")
        self.assertEqual(caught.exception.reason, "claim_exists")
        with self.assertRaises(Refused) as caught:
            self.record_dte("Mean DTE")
        self.assertEqual(caught.exception.reason, "invalid_claim_id")
        with self.assertRaises(Refused) as caught:
            self.record_dte("median_dte")  # the script produces no such value
        self.assertEqual(caught.exception.reason, "value_missing")
        self.assertEqual([item["claim_id"] for item in receipts.claims(self.state)], ["contract_count"])

    def test_unchanged_rerun_regenerates_identically_and_raises_the_grade(self):
        self.record_dte("mean_dte", decimals=1)
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recorded")
        result = receipts.regenerate(self.state, "mean_dte")
        self.assertEqual(result, {"claim_id": "mean_dte", "identical": True, "findings": [],
                                  "grade": "regenerated"})
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "regenerated")

    def test_edited_script_invalidates_the_receipt(self):
        self.record_dte("mean_dte")
        self.assertTrue(receipts.regenerate(self.state, "mean_dte")["identical"])
        script = self.work / "dte_primary.py"
        script.write_bytes(script.read_bytes() + b"\n# edited after the receipt\n")
        findings = receipts.check_claim(self.state, "mean_dte")
        self.assertEqual(reasons(findings), {"script_changed"})
        self.assertEqual(subjects(findings, "script_changed"), {"mean_dte"})
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "invalid")
        rerun = receipts.regenerate(self.state, "mean_dte")
        self.assertFalse(rerun["identical"])
        self.assertEqual(reasons(rerun["findings"]), {"script_changed"})
        self.assertEqual(rerun["grade"], "invalid")

    def test_edited_input_bytes_invalidate_the_receipt(self):
        claim = self.record_dte("mean_dte")
        self.assertTrue(receipts.regenerate(self.state, "mean_dte")["identical"])
        partition_id = claim["inputs"]["contracts"]["partition_id"]
        rows = json.loads(encode(self.training_read()["rows"]))
        rows[0]["expiry"] = "2031-12-31"
        self.execute("UPDATE dataset_partitions SET rows=? WHERE id=?", (encode(rows), partition_id))
        findings = receipts.check_claim(self.state, "mean_dte")
        self.assertEqual(reasons(findings), {"input_changed"})
        self.assertEqual(subjects(findings, "input_changed"), {"mean_dte"})
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "invalid")
        self.assertEqual(reasons(receipts.regenerate(self.state, "mean_dte")["findings"]), {"input_changed"})

    def test_regenerate_applies_to_computed_claims_only(self):
        receipts.record_judgment(self.state, "outlook", rationale="Opinion only.")
        with self.assertRaises(Refused) as caught:
            receipts.regenerate(self.state, "outlook")
        self.assertEqual(caught.exception.reason, "not_computed")
        with self.assertRaises(Refused) as caught:
            receipts.grade(self.state, "never-recorded")
        self.assertEqual(caught.exception.reason, "unknown_claim")


class SourcedAndJudgmentReceiptTests(ClaimTestCase):
    def test_invented_citations_are_refused(self):
        notice = self.copy("listing_notice.txt")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "vendor_note", locator="fixture://nowhere/report",
                                    capture=self.work / "never-captured.txt", excerpt=NOTICE_EXCERPT)
        self.assertEqual((caught.exception.reason, caught.exception.subject), ("capture_missing", "vendor_note"))
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "vendor_note", locator="fixture://nowhere/report",
                                    excerpt=NOTICE_EXCERPT)
        self.assertEqual(caught.exception.reason, "capture_missing")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "listing_notice", locator="fixture://zephyr-quorum/circular",
                                    capture=notice, excerpt="lists daily contracts on ZEPH and QUOR")
        self.assertEqual((caught.exception.reason, caught.exception.subject),
                         ("excerpt_not_in_capture", "listing_notice"))
        self.assertEqual(receipts.claims(self.state), [])

    def test_excerpt_matches_across_line_breaks_and_pins_the_capture(self):
        notice = self.copy("listing_notice.txt")
        self.approve_source(notice, "fixture://zephyr-quorum/circular")
        claim = receipts.record_sourced(self.state, "listing_notice", locator="fixture://zephyr-quorum/circular",
                                        capture=notice, excerpt=NOTICE_EXCERPT)
        self.assertEqual(claim["kind"], "sourced")
        self.assertEqual(claim["capture_sha256"], sha256(notice.read_bytes()).hexdigest())
        self.assertEqual(Path(claim["capture_path"]).resolve(), notice.resolve())
        self.assertEqual(claim["excerpt"], NOTICE_EXCERPT)
        self.assertEqual(receipts.grade(self.state, "listing_notice"), "excerpt_matched")

    def test_capture_edited_or_deleted_after_the_receipt(self):
        notice = self.copy("listing_notice.txt")
        self.approve_source(notice, "fixture://zephyr-quorum/circular")
        receipts.record_sourced(self.state, "listing_notice", locator="fixture://zephyr-quorum/circular",
                                capture=notice, excerpt=NOTICE_EXCERPT)
        notice.write_text("Circular withdrawn.\n", encoding="utf-8")
        self.assertEqual(reasons(receipts.check_claim(self.state, "listing_notice")), {"capture_changed"})
        self.assertEqual(receipts.grade(self.state, "listing_notice"), "invalid")
        notice.unlink()
        self.assertEqual(reasons(receipts.check_claim(self.state, "listing_notice")), {"capture_missing"})

    def test_a_recorded_split_can_back_a_design_choice(self):
        self.ready_dataset()
        claim = receipts.record_sourced(self.state, "split_rule", locator="jarvis:split/" + DATASET,
                                        excerpt='"kind":"chronological"')
        capture = Path(claim["capture_path"])
        self.assertTrue(capture.is_file())
        self.assertEqual(claim["capture_sha256"], sha256(capture.read_bytes()).hexdigest())
        # The capture is the split's rule only: no hashes, counts or proposal text to quote.
        self.assertEqual(json.loads(capture.read_text(encoding="utf-8")), self.split["rule"])
        self.assertEqual(receipts.grade(self.state, "split_rule"), "excerpt_matched")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "other_split", locator="jarvis:split/no-such-set",
                                    excerpt='"kind":"chronological"')
        self.assertEqual(caught.exception.reason, "capture_missing")

    def test_judgment_leans_only_on_recorded_claims(self):
        with self.assertRaises(Refused) as caught:
            receipts.record_judgment(self.state, "outlook", rationale="Weekly rolls dominate.",
                                     depends_on=["mean_dte"])
        self.assertEqual((caught.exception.reason, caught.exception.subject), ("unknown_dependency", "outlook"))
        self.record_dte("mean_dte")
        claim = receipts.record_judgment(self.state, "outlook", rationale="Weekly rolls dominate.",
                                         depends_on=["mean_dte"])
        self.assertEqual((claim["kind"], claim["depends_on"]), ("judgment", ["mean_dte"]))
        self.assertEqual(receipts.grade(self.state, "outlook"), "judgment")
        self.assertEqual(receipts.check_claim(self.state, "outlook"), [])

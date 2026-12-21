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

from claim_fixtures import (DATASET, DTE_DEFINITION, FIXTURES, NOTICE_EXCERPT, PRIMARY_VALUES, TRAINING_THROUGH,
                            ClaimTestCase, reasons, subjects)
from test_claim_signoff import SignoffTestCase
from kit import dataset_proposals, exploration, receipts, recompute, signoff, source_approvals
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


def brief(found):
    """Facts as (fact, by, channel) and note codes, for a standing."""
    return ([(item["fact"], item["by"], item["channel"]) for item in found["facts"]],
            [item["note"] for item in found["notes"]])


class StandingTests(ClaimTestCase):
    """``receipts.standing``: the one answer to how far a claim can be trusted."""

    def test_a_computed_claim_climbs_to_recalculated_and_no_further(self):
        self.record_page_claims()
        found = receipts.standing(self.state, "mean_dte")
        self.assertEqual((found["claim_id"], found["kind"], found["grade"], found["problems"]),
                         ("mean_dte", "computed", "recorded", []))
        self.assertEqual(brief(found), ([("calculated", "command_line", "command_line"),
                                         ("data_not_approved", "jarvis", None)], []))
        self.assertEqual(found["facts"][1]["origin"], "operator_registry")
        self.assertTrue(receipts.regenerate(self.state, "mean_dte")["identical"])
        self.assertEqual(receipts.standing(self.state, "mean_dte")["grade"], "regenerated")
        self.confirm()
        found = receipts.standing(self.state, "mean_dte")
        self.assertEqual(found["grade"], "recalculated")
        self.assertEqual(brief(found)[0][:3], [("calculated", "command_line", "command_line"),
                                               ("rerun_identical", "jarvis", None),
                                               ("second_calculation_agreed", "command_line", "command_line")])
        self.assertEqual(found["facts"][2]["label"], "Second analyst")
        self.assertNotIn("signed", receipts.COMPUTED_GRADES[:-1])
        self.assertEqual(receipts.grade(self.state, "mean_dte"), found["grade"])
        self.assertEqual(receipts.check_claim(self.state, "mean_dte"), found["problems"])

    def test_sourced_and_judgment_standing(self):
        self.record_page_claims()
        notice = receipts.standing(self.state, "listing_notice")
        self.assertEqual((notice["grade"], brief(notice)),
                         ("excerpt_matched", ([("source_approved", "command_line", "command_line")], [])))
        self.assertEqual(notice["facts"][0]["label"], "Ada Reviewer")
        split = receipts.standing(self.state, "split_rule")
        self.assertEqual((split["grade"], brief(split)),
                         ("excerpt_matched", ([("split_rule", "jarvis", None)], ["split_rule_chosen_by_author"])))
        self.assertEqual(receipts.standing(self.state, "outlook"),
                         {"claim_id": "outlook", "kind": "judgment", "grade": "judgment", "facts": [], "notes": [],
                          "problems": []})

    def test_problems_set_the_grade(self):
        self.record_page_claims()
        (self.work / "listing_notice.txt").write_text("edited", encoding="utf-8")
        found = receipts.standing(self.state, "listing_notice")
        self.assertEqual((found["grade"], reasons(found["problems"])), ("invalid", {"capture_changed"}))
        (self.work / "dte_primary.py").write_text("# edited\n", encoding="utf-8")
        found = receipts.standing(self.state, "mean_dte")
        self.assertEqual((found["grade"], reasons(found["problems"])), ("invalid", {"script_changed"}))

    def test_the_channel_decides_who_never_the_name_given(self):
        self.assertEqual(receipts.who("chat"), {"by": "assistant", "channel": "chat"})
        self.assertEqual(receipts.who("command_line"), {"by": "command_line", "channel": "command_line"})
        for channel in ("review_page", "person", None, "Researcher"):
            with self.subTest(channel=channel), self.assertRaises(Refused) as caught:
                receipts.who(channel)
            self.assertEqual(caught.exception.reason, "invalid_option")
        self.ready_dataset()
        read = self.training_read()
        self.copy("dte_primary.py")
        receipts.record_computed(self.state, "mean_dte", script=self.work / "dte_primary.py",
                                 inputs={"contracts": {"read_id": read["read_id"]}}, definition=DTE_DEFINITION,
                                 channel="chat")
        self.assertEqual(brief(receipts.standing(self.state, "mean_dte"))[0][0], ("calculated", "assistant", "chat"))

    def test_a_chat_approval_reads_as_the_assistants(self):
        proposal = dataset_proposals.propose(self.state, dataset_id="desk-chat", kind="observations",
                                             source="Synthetic", version="1", path=self.copy("contracts_clean.csv"))
        approved = dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                             reviewer="Researcher", channel="chat")
        self.assertEqual((approved["by"], approved["channel"], approved["reviewer"]), ("assistant", "chat", "Researcher"))
        self.catalog = dataset_proposals.catalog(self.state)
        exploration.split(self.state, "desk-chat", training_through="2031-03-06")
        read = exploration.read_partition(self.state, "desk-chat", "training", purpose="test")
        self.copy("dte_primary.py")
        receipts.record_computed(self.state, "contract_count", script=self.work / "dte_primary.py",
                                 inputs={"contracts": {"read_id": read["read_id"]}},
                                 definition="Number of distinct contract ids in the input.")
        fact = receipts.standing(self.state, "contract_count")["facts"][1]
        self.assertEqual((fact["fact"], fact["by"], fact["channel"], fact["label"]),
                         ("data_approved", "assistant", "chat", "Researcher"))

    def test_records_made_before_channels_read_as_the_assistants(self):
        claim = self.record_dte("mean_dte")
        old = {key: value for key, value in claim.items()
               if key not in ("receipt_sha256", "by", "channel", "program_form", "program_sha256")}
        old["claim_id"] = "old_mean"
        receipts._insert_claim(self.state, receipts._seal(old))
        fact = receipts.standing(self.state, "old_mean")["facts"][0]
        self.assertEqual(fact, {"fact": "calculated", "by": "assistant", "channel": None,
                                "recorded_before_channels": True, "script_sha256": claim["script_sha256"]})

    def test_bundled_example_data_is_a_fact_and_a_note(self):
        exploration.split(self.state, "synthetic-ledger", training_through="2026-06-04")
        read = exploration.read_partition(self.state, "synthetic-ledger", "training", purpose="example")
        script = self.work / "rows.py"
        script.write_text("import json, sys\nrows = json.load(open(sys.argv[1], encoding='utf-8'))['inputs']['ledger']\n"
                          "json.dump({'values': {'row_count': len(rows)}}, open(sys.argv[2], 'w', encoding='utf-8'))\n",
                          encoding="utf-8")
        receipts.record_computed(self.state, "row_count", script=script, inputs={"ledger": {"read_id": read["read_id"]}},
                                 definition="Number of rows in the input.")
        found = receipts.standing(self.state, "row_count")
        self.assertIn(("data_not_approved", "jarvis", None), brief(found)[0])
        self.assertEqual(found["facts"][1]["origin"], "bundled_example")
        self.assertEqual(brief(found)[1], ["bundled_example_data"])

    def test_nothing_about_the_value_shows_before_the_second_calculation(self):
        self.ready_dataset()
        read = self.training_read()
        self.copy("dte_primary.py")
        receipts.record_computed(self.state, "mean_dte", script=self.work / "dte_primary.py",
                                 inputs={"contracts": {"read_id": read["read_id"]}},
                                 definition=DTE_DEFINITION + " It is 25.5.")
        self.assertNotIn("25.5", json.dumps(receipts.standing(self.state, "mean_dte")))
        self.assertEqual(recompute.status(self.state, "mean_dte")["state"], "pending")


class SignedOnTheReviewPageTests(SignoffTestCase):
    """Only a decision made on the review page makes a claim ``signed`` and a page ``by_person``."""

    def signed_claim(self):
        self.approved_dataset_on_page()
        exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        self.catalog = dataset_proposals.catalog(self.state)
        self.record_dte("mean_dte", decimals=1)
        receipts.regenerate(self.state, "mean_dte")
        verifier = (FIXTURES / "dte_verifier.py").read_bytes()
        stored = self.state / "claims" / "programs" / (sha256(verifier).hexdigest() + ".py")
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(verifier)
        issued = recompute.packet(self.state, ["mean_dte"])
        recompute.submit(self.state, issued["packet_id"], "mean_dte", stored, submitted_by="Second analyst")
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recalculated")
        asked = signoff.request(self.state, "claim", "mean_dte")
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": "approved"})
        self.assertEqual(status, 303)

    def test_a_claim_signed_on_the_page_is_signed_by_a_person(self):
        self.signed_claim()
        found = receipts.standing(self.state, "mean_dte")
        self.assertEqual(found["grade"], "signed")
        self.assertEqual(brief(found)[0], [("calculated", "command_line", "command_line"),
                                           ("rerun_identical", "jarvis", None),
                                           ("second_calculation_agreed", "command_line", "command_line"),
                                           ("data_approved", "person", "review_page"),
                                           ("signed", "person", "review_page")])
        built = receipts.build_document(self.state, "Their mean time to expiry is {{mean_dte}} days.\n")
        self.assertEqual((built["standing"]["grade"], built["standing"]["by_person"]), ("signed", True))

    def test_a_chat_approval_behind_the_page_keeps_it_from_reading_as_a_persons(self):
        self.signed_claim()
        notice = self.copy("listing_notice.txt")
        proposal = source_approvals.propose(self.state, path=notice, locator="fixture://zephyr-quorum/circular",
                                            proposed_by="agent")
        source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                 reviewer="Researcher", channel="chat")
        signoff.record_chat(self.state, "source", proposal["proposal_id"], sha256=proposal["proposal_sha256"])
        receipts.record_sourced(self.state, "listing_notice", locator="fixture://zephyr-quorum/circular",
                                capture=notice, excerpt=NOTICE_EXCERPT)
        built = receipts.build_document(self.state, "Their mean time to expiry is {{mean_dte}} days.\n"
                                        "The exchange lists weekly contracts. [[listing_notice]]\n")
        self.assertEqual((built["standing"]["grade"], built["standing"]["by_person"]), ("signed", False))
        self.assertEqual(brief(receipts.standing(self.state, "listing_notice"))[0],
                         [("source_approved", "assistant", "chat")])

    def test_a_signature_stops_counting_when_what_was_signed_changes(self):
        self.signed_claim()
        issued = recompute.packet(self.state, ["mean_dte"])  # a later attempt changes what the page showed
        recompute.submit(self.state, issued["packet_id"], "mean_dte", self.copy("dte_verifier.py", "again.py"),
                         submitted_by="Second analyst")
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recalculated")

    def test_nothing_from_chat_can_sign(self):
        with self.assertRaises(Refused) as caught:
            signoff.record_chat(self.state, "claim", "mean_dte")
        self.assertEqual(caught.exception.reason, "signing_needs_review_page")
        with self.assertRaises(Refused) as caught:
            receipts.who("review_page")
        self.assertEqual(caught.exception.reason, "invalid_option")

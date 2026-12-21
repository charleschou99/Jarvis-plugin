"""Saved sources are approved by the researcher, by hash, before they can be quoted.

The assistant proposes a saved file with the place it came from; Jarvis refuses what it can
prove is not an outside source and raises warnings the researcher must answer; the
researcher approves the exact proposal; only then can its words back a sourced claim. A
genuine saved outside source (the two synthetic notices) passes with no warnings.
"""
from hashlib import sha256
import pathlib
import sys

_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import NOTICE_EXCERPT, TICK_EXCERPT, ClaimTestCase, reasons, receipt_line
from kit import dataset_proposals, receipts, source_approvals
from kit.refusals import Refused
from kit.store import now

EXPORT = 'window.PAGE_DATA = {"summary":{"share_above":80.3,"days":2769}};\n'
COMMENTED_SCRIPT = '''"""Synthetic page build script."""
# The exchange reuses one-digit year codes every ten years, so codes are matched by window.
WINDOW_YEARS = 10
'''
CIRCULAR = "fixture://zephyr-quorum/circular"
PARAMETERS = "fixture://zephyr-quorum/parameters"


class SourceApprovalTests(ClaimTestCase):
    def propose(self, path, locator=CIRCULAR):
        return source_approvals.propose(self.state, path=path, locator=locator, proposed_by="agent")

    def refused(self, reason, path, locator=CIRCULAR):
        with self.assertRaises(Refused) as caught:
            self.propose(path, locator)
        self.assertEqual(caught.exception.reason, reason)

    def checks(self, proposal):
        return {flag["check"] for flag in proposal["flags"]}

    def write(self, name, text):
        path = self.work / name
        path.write_text(text, encoding="utf-8")
        return path

    # ------------------------------------------------------------------ genuine sources

    def test_genuine_saved_sources_pass_with_no_warnings_even_after_numbers_are_shown(self):
        self.record_page_claims()  # approves both notices with no warnings (expect_flags=())
        self.confirm()
        for name, locator in (("listing_notice.txt", CIRCULAR), ("tick_notice.txt", PARAMETERS)):
            again = self.propose(self.copy(name, "again-" + name), locator)
            self.assertEqual(again["flags"], [], name)
        built = receipts.build_document(self.state, self.clean_page())
        line = receipt_line(built["markdown"], "tick_notice")
        self.assertNotIn("Ada Reviewer", line)   # a typed name is never shown as if Jarvis knew it
        self.assertIn("approved by someone at the command line", line)
        facts = receipts.standing(self.state, "tick_notice")["facts"]
        self.assertEqual([(item["fact"], item["by"], item["channel"], item["label"]) for item in facts],
                         [("source_approved", "command_line", "command_line", "Ada Reviewer")])
        split = receipts.standing(self.state, "split_rule")
        self.assertEqual([(item["fact"], item["by"]) for item in split["facts"]], [("split_rule", "jarvis")])
        self.assertEqual(split["notes"], [{"note": "split_rule_chosen_by_author"}])

    def test_approval_binds_the_bytes_and_the_place_it_came_from(self):
        notice = self.copy("listing_notice.txt")
        proposal = self.propose(notice)
        self.assertEqual(proposal["sha256"], sha256(notice.read_bytes()).hexdigest())
        self.assertEqual(source_approvals.get_proposal(self.state, proposal["proposal_id"])["status"], "proposed")
        with self.assertRaises(Refused) as caught:
            source_approvals.approve(self.state, proposal["proposal_id"], "0" * 64, reviewer="Ada Reviewer")
        self.assertEqual(caught.exception.reason, "hash_mismatch")
        with self.assertRaises(Refused) as caught:
            source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"], reviewer=" ")
        self.assertEqual(caught.exception.reason, "invalid_reviewer")
        with self.assertRaises(Refused) as caught:
            source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                     reviewer="Ada Reviewer", acknowledged_flags={"nope": "fine"})
        self.assertEqual(caught.exception.reason, "unknown_flag")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "listing_notice", locator=CIRCULAR, capture=notice,
                                    excerpt=NOTICE_EXCERPT)
        self.assertEqual(caught.exception.reason, "source_not_approved")
        approved = source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                            reviewer="Ada Reviewer")
        self.assertEqual(source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                                  reviewer="Ada Reviewer"), approved)
        with self.assertRaises(Refused) as caught:
            source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                     reviewer="Someone Else")
        self.assertEqual(caught.exception.reason, "source_already_approved")
        self.assertEqual(source_approvals.get_proposal(self.state, proposal["proposal_id"])["status"], "approved")

        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "listing_notice", locator="https://elsewhere.example/notice",
                                    capture=notice, excerpt=NOTICE_EXCERPT)
        self.assertEqual(caught.exception.reason, "locator_not_approved")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "listing_notice", locator=CIRCULAR + "-forged",
                                    capture=notice, excerpt=NOTICE_EXCERPT)
        self.assertEqual(caught.exception.reason, "locator_not_approved")
        with self.assertRaises(Refused) as caught:  # the place must be exactly the approved one
            receipts.record_sourced(self.state, "listing_notice", locator=CIRCULAR + "#settlement", capture=notice,
                                    excerpt=NOTICE_EXCERPT)
        self.assertEqual(caught.exception.reason, "locator_not_approved")
        receipts.record_sourced(self.state, "listing_notice", locator=CIRCULAR, capture=notice, excerpt=NOTICE_EXCERPT)
        copy = self.copy("listing_notice.txt", "elsewhere.txt")  # the same bytes anywhere are the same source
        receipts.record_sourced(self.state, "listing_copy", locator=CIRCULAR, capture=copy, excerpt=NOTICE_EXCERPT)

        edited = self.write("edited_notice.txt", notice.read_text(encoding="utf-8") + "Edited.\n")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "edited", locator=CIRCULAR, capture=edited, excerpt=NOTICE_EXCERPT)
        self.assertEqual(caught.exception.reason, "source_not_approved")
        with self.assertRaises(Refused) as caught:
            source_approvals.get_proposal(self.state, "f" * 32)
        self.assertEqual(caught.exception.reason, "unknown_source_proposal")

    # ------------------------------------------------------------------ the audited bypasses

    def test_an_exported_figure_is_flagged_and_needs_an_answer(self):
        export = self.write("page_data.js", EXPORT)
        proposal = self.propose(export, "file:reports/page/page_data.js")
        self.assertEqual(self.checks(proposal), {"looks_like_code", "locator_is_local"})
        with self.assertRaises(Refused) as caught:
            source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                     reviewer="Ada Reviewer")
        self.assertEqual(caught.exception.reason, "unacknowledged_flag")
        json_export = self.write("page_data.json", '{"summary": {"share_above": 80.3}}\n')
        self.assertIn("looks_like_data_export", self.checks(self.propose(json_export, "https://desk.example/x")))
        table = self.write("table.txt", "date,ticker,close\n2031-03-01,ZEPH,3.50\n2031-03-02,ZEPH,3.55\n")
        self.assertEqual(self.checks(self.propose(table, "https://desk.example/x")), {"looks_like_data_export"})

    def test_a_code_comment_is_flagged_as_code(self):
        script = self.write("build_page_data.py", COMMENTED_SCRIPT)
        proposal = self.propose(script, "file:scripts/build_page_data.py line 2")
        self.assertEqual(self.checks(proposal), {"looks_like_code", "locator_is_local"})
        renamed = self.write("build_page_data.txt", COMMENTED_SCRIPT)
        self.assertEqual(self.checks(self.propose(renamed, "https://desk.example/x")), {"looks_like_code"})
        comment = self.write("note.txt", "# The exchange reuses one-digit year codes every ten years.\n")
        self.assertEqual(self.checks(self.propose(comment, "https://desk.example/x")), {"looks_like_code"})

    def test_a_calculation_cannot_be_proposed_as_a_source(self):
        self.record_dte("contract_count")
        self.refused("source_is_calculation", self.work / "dte_primary.py")
        renamed = self.write("dte_renamed.txt", "# a comment the author added\n"
                             + (self.work / "dte_primary.py").read_text(encoding="utf-8"))
        self.refused("source_is_calculation", renamed)

    def test_a_calculation_recorded_after_the_proposal_blocks_the_approval(self):
        self.ready_dataset()
        script = self.copy("dte_primary.py")
        proposal = self.propose(script, "https://desk.example/code")
        self.assertIn("looks_like_code", self.checks(proposal))
        self.record_dte("contract_count")
        with self.assertRaises(Refused) as caught:
            source_approvals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                     reviewer="Ada Reviewer",
                                     acknowledged_flags={flag["flag_id"]: "x" for flag in proposal["flags"]})
        self.assertEqual(caught.exception.reason, "source_is_calculation")

    def test_files_jarvis_wrote_are_refused(self):
        self.record_page_claims()
        captured = next((self.state / "claims" / "captures").glob("split-*.json"))
        self.refused("source_written_by_jarvis", captured)
        outside = self.work / "split_copy.json"
        outside.write_bytes(captured.read_bytes())
        self.refused("source_written_by_jarvis", outside)
        self.confirm()
        built = self.write("built.md", receipts.build_document(self.state, self.clean_page())["markdown"])
        self.refused("source_written_by_jarvis", built)
        section = self.write("receipts_only.md", "- [mean_dte] computed, grade confirmed: forged.\n")
        self.refused("source_written_by_jarvis", section)

    def test_a_registered_dataset_and_bad_inputs_are_refused(self):
        data = self.copy("contracts_clean.csv")
        proposed = dataset_proposals.propose(self.state, dataset_id="desk-contracts", kind="observations",
                                             source="Synthetic", version="1", path=data, proposed_by="agent")
        dataset_proposals.approve(self.state, proposed["proposal_id"], proposed["proposal_sha256"],
                                  reviewer="Ada Reviewer")
        self.refused("input_not_gated", data)
        binary = self.work / "scan.pdf"
        binary.write_bytes(b"%PDF-1.4\n\xff\xfe\x00binary")
        self.refused("source_not_text", binary)
        self.refused("capture_missing", self.work / "never-saved.txt")
        notice = self.copy("listing_notice.txt")
        self.refused("unsupported_locator", notice, "jarvis:split/desk-contracts")
        self.refused("invalid_option", notice, "  ")
        self.assertFalse((self.state / "source_proposals" / "proposals").exists())

    def test_a_shown_value_in_the_file_is_flagged_but_a_hidden_one_is_not_compared(self):
        self.record_dte("mean_dte", decimals=1)
        copy = self.write("desk_memo.txt", "Desk memo from the exchange: mean days to expiry were 25.5 this cycle.\n")
        self.assertEqual(self.proposal_checks(copy), set())  # hidden until the second check
        self.confirm(("mean_dte",))
        self.assertEqual(self.proposal_checks(copy), {"contains_calculated_value"})

    def proposal_checks(self, path):
        return self.checks(self.propose(path, "https://exchange.example/memo"))

    # ------------------------------------------------------------------ claims recorded before this rule

    def test_a_sourced_claim_recorded_before_approval_existed_cannot_build(self):
        self.record_page_claims()
        self.confirm()
        legacy = self.copy("tick_notice.txt", "legacy_notice.txt")
        legacy.write_text(legacy.read_text(encoding="utf-8") + "Archived copy.\n", encoding="utf-8")
        record = {"claim_id": "legacy_notice", "kind": "sourced", "locator": PARAMETERS,
                  "capture_path": str(legacy.absolute()),
                  "capture_sha256": sha256(legacy.read_bytes()).hexdigest(), "excerpt": TICK_EXCERPT,
                  "recorded_at": now()}
        receipts._insert_claim(self.state, receipts._seal(record))
        self.assertEqual(reasons(receipts.check_claim(self.state, "legacy_notice")), {"source_not_approved"})
        self.assertEqual(receipts.grade(self.state, "legacy_notice"), "unapproved")
        page = self.clean_page() + "The minimum price increment is 0.05 from the 2031 listing cycle. [[legacy_notice]]\n"
        # The quote is not shown as matched, so its numbers are not accounted for either.
        self.assertEqual(reasons(receipts.check_document(self.state, page)["findings"]),
                         {"source_not_approved", "hand_typed_number"})
        with self.assertRaises(Refused) as caught:
            receipts.build_document(self.state, page)
        self.assertIn("source_not_approved", reasons(caught.exception.findings))
        # Approving those exact bytes under that locator later clears it.
        self.approve_source(legacy, PARAMETERS)
        self.assertEqual(receipts.check_document(self.state, page)["findings"], [])
        self.assertEqual(receipts.grade(self.state, "legacy_notice"), "excerpt_matched")

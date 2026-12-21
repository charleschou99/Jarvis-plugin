"""The document gate (kit/receipts.py check_document/build_document).

The clean page builds with zero findings, a grade for every claim and a visible judgment
label, including a sourced number covered by the excerpt cited on its own line.
Planted errors: a hand-typed total, sourced-looking numbers that the cited excerpt does not
cover (absent, cited on another line, partial tokens, on judgment or computed lines),
an unreceipted sentence, an unlabelled
judgment, a citation of a claim that was never recorded, a value marker on a non-computed
claim, unconfirmed figures and a capture edited after its receipt.
"""
from hashlib import sha256

import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import LIMITS_EXCERPT, ClaimTestCase, reasons, subjects
from kit import receipts
from kit.refusals import Refused

GRADES = {"contract_count": ("computed", "recalculated"), "mean_dte": ("computed", "recalculated"),
          "split_rule": ("sourced", "excerpt_matched"), "listing_notice": ("sourced", "excerpt_matched"),
          "tick_notice": ("sourced", "excerpt_matched"), "outlook": ("judgment", "judgment")}


class DocumentGateTests(ClaimTestCase):
    def setUp(self):
        super().setUp()
        self.record_page_claims()
        self.confirm()

    def refused_build(self, source, **options):
        with self.assertRaises(Refused) as caught:
            receipts.build_document(self.state, source, **options)
        self.assertEqual(caught.exception.reason, "build_refused")
        self.assertEqual(caught.exception.findings, receipts.check_document(self.state, source, **options))
        return caught.exception.findings

    def test_clean_page_builds_with_grades_and_a_visible_judgment(self):
        source = self.clean_page()
        self.assertEqual(receipts.check_document(self.state, source), [])
        built = receipts.build_document(self.state, source)
        output = built["output"]
        self.assertEqual([(item["claim_id"], item["kind"], item["grade"]) for item in built["claims"]],
                         [(claim_id, kind, grade) for claim_id, (kind, grade) in GRADES.items()])
        self.assertIn("The training partition holds 4 contracts.", output)
        self.assertIn("Their mean time to expiry is 25.5 days.", output)
        # A sourced number written on its line, covered by the excerpt cited there.
        # The receipts section repeats the excerpt, so look at the page body only.
        body = output.split("## Receipts", 1)[0]
        tick, = [line for line in body.splitlines() if "minimum price increment" in line]
        self.assertIn("0.05 from the 2031 listing cycle", tick)
        self.assertNotIn("{{", output)
        self.assertNotIn("[[", output)
        judgment, = [line for line in output.splitlines() if "short tenor" in line]
        self.assertIn(receipts.JUDGMENT_LABEL, judgment)
        receipt_section = output.split("## Receipts", 1)[1].splitlines()
        for claim_id, (kind, grade) in GRADES.items():
            self.assertTrue(any(claim_id in line and kind in line and grade in line for line in receipt_section),
                            claim_id)
        self.assertEqual(built["source_sha256"], sha256(source.encode("utf-8")).hexdigest())
        self.assertEqual(built["output_sha256"], sha256(output.encode("utf-8")).hexdigest())

    def test_hand_typed_total_refuses_the_build(self):
        source = self.clean_page() + "The book carries 12 open contracts. [[listing_notice]]\n"
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"hand_typed_number"})
        finding, = findings
        self.assertEqual(finding["line"], len(source.splitlines()))

    def lines_with(self, findings, reason):
        return sorted(item["line"] for item in findings if item["reason"] == reason)

    def test_sourced_number_missing_from_the_cited_excerpt_refuses_the_build(self):
        source = self.clean_page() + "The minimum price increment is 0.10 from the 2031 listing cycle. [[tick_notice]]\n"
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"hand_typed_number"})
        self.assertEqual(self.lines_with(findings, "hand_typed_number"), [len(source.splitlines())])

    def test_number_from_a_source_cited_on_another_line_refuses_the_build(self):
        # 2031 is in the tick excerpt, but the tick claim is cited on a different line.
        source = self.clean_page() + "Weekly listings began with the 2031 cycle. [[listing_notice]]\n"
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"hand_typed_number"})
        self.assertEqual(self.lines_with(findings, "hand_typed_number"), [len(source.splitlines())])

    def test_partial_number_tokens_are_not_covered(self):
        receipts.record_sourced(self.state, "limits_notice", locator="fixture://zephyr-quorum/parameters#limits",
                                capture=self.tick_notice, excerpt=LIMITS_EXCERPT)
        base = self.clean_page()
        covered = base + "Position limits are 10.055 thousand contracts, unchanged since 2012. [[limits_notice]]\n"
        self.assertEqual(receipts.check_document(self.state, covered), [])
        partial = (base
                   + "The price increment is 0.05 per contract. [[limits_notice]]\n"        # 0.05 is inside 10.055
                   + "Position limits are 10.05 thousand contracts. [[limits_notice]]\n"   # 10.05 is a prefix of 10.055
                   + "Position limits have not changed for 12 years. [[limits_notice]]\n")  # 12 is inside 2012
        findings = self.refused_build(partial)
        self.assertEqual(reasons(findings), {"hand_typed_number"})
        first = len(base.splitlines()) + 1
        self.assertEqual(self.lines_with(findings, "hand_typed_number"), [first, first + 1, first + 2])

    def test_judgment_and_computed_lines_take_no_numbers_from_sources(self):
        base = self.clean_page()
        source = (base
                  + "Judgment: a 0.05 increment favours weekly rolls. [[tick_notice]] [[outlook]]\n"
                  + "The partition holds {{contract_count}} contracts at a 0.05 increment. [[tick_notice]]\n")
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"hand_typed_number"})
        first = len(base.splitlines()) + 1
        self.assertEqual(self.lines_with(findings, "hand_typed_number"), [first, first + 1])

    def test_factual_sentence_without_a_receipt_refuses_the_build(self):
        source = self.clean_page() + "Volatility on ZEPH was elevated all week.\n"
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"unreceipted_statement"})
        self.assertEqual(findings[0]["line"], len(source.splitlines()))

    def test_judgment_without_its_visible_label_refuses_the_build(self):
        source = self.clean_page().replace("Judgment: the short tenor", "The short tenor")
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"judgment_unlabelled"})
        self.assertEqual(subjects(findings, "judgment_unlabelled"), {"outlook"})

    def test_citation_of_an_unrecorded_claim_refuses_the_build(self):
        source = self.clean_page() + "A vendor confirms the listing schedule. [[vendor_report]]\n"
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"unknown_claim"})
        self.assertEqual(subjects(findings, "unknown_claim"), {"vendor_report"})

    def test_value_marker_needs_a_computed_claim(self):
        source = self.clean_page() + "The circular says {{listing_notice}}.\n"
        findings = self.refused_build(source)
        self.assertEqual(reasons(findings), {"value_marker_not_computed"})
        self.assertEqual(subjects(findings, "value_marker_not_computed"), {"listing_notice"})

    def test_capture_edited_after_its_receipt_refuses_the_build(self):
        self.notice.write_text("Circular withdrawn.\n", encoding="utf-8")
        findings = self.refused_build(self.clean_page())
        self.assertEqual(reasons(findings), {"capture_changed"})
        self.assertEqual(subjects(findings, "capture_changed"), {"listing_notice"})


class MinimumGradeTests(ClaimTestCase):
    def test_unconfirmed_figures_are_held_to_the_minimum_grade(self):
        self.record_page_claims()
        source = self.clean_page()
        findings = receipts.check_document(self.state, source)
        self.assertEqual(reasons(findings), {"grade_below_minimum"})
        self.assertEqual(subjects(findings, "grade_below_minimum"), {"contract_count", "mean_dte"})
        self.assertEqual(receipts.check_document(self.state, source, require="recorded"), [])
        self.assertEqual(reasons(receipts.check_document(self.state, source, require="regenerated")),
                         {"grade_below_minimum"})
        for claim_id in ("contract_count", "mean_dte"):
            receipts.regenerate(self.state, claim_id)
        built = receipts.build_document(self.state, source, require="regenerated")
        self.assertEqual({item["claim_id"]: item["grade"] for item in built["claims"]
                          if item["kind"] == "computed"},
                         {"contract_count": "regenerated", "mean_dte": "regenerated"})
        with self.assertRaises(Refused) as caught:
            receipts.check_document(self.state, source, require="verified")
        self.assertEqual(caught.exception.reason, "invalid_option")

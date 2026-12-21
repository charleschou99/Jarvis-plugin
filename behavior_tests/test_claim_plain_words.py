"""Plain words for claim receipts: every reason a gate can give has wording a person can read.

A researcher who has never used a command line is told what happened and what to do next.
These tests keep that wording complete (no reason code without words) and free of jargon.
"""
from pathlib import Path
import re
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kit import plain_words  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
GATES = ("kit/calc_programs.py", "kit/dataset_proposals.py", "kit/exploration.py", "kit/receipts.py",
         "kit/recompute.py", "kit/source_approvals.py", "kit/page.py", "kit/signoff.py", "receipt_tools.py")
RAISED = re.compile(r"""(?:Refused|finding|refusal)\(\s*["']([a-z_]+)["']""")
# Words a person without a technical background should never have to read.
JARGON = re.compile(r"sha256|\bhash|partition|holdout|\bJSON\b|stdout|stderr|\bscript\b|recompute|\bMCP\b|"
                    r"command line|terminal|environment variable|\bflag_id\b|locator|\bencoding\b",
                    re.IGNORECASE)


def reasons_in_code():
    found = set()
    for name in GATES:
        found |= set(RAISED.findall((ROOT / name).read_text(encoding="utf-8")))
    return found


class PlainWordsTests(unittest.TestCase):
    def test_every_reason_in_the_gates_has_words(self):
        missing = sorted(reasons_in_code() - set(plain_words.WORDS))
        self.assertEqual(missing, [], "add plain wording to kit/plain_words.py for these reasons")
        self.assertGreater(len(reasons_in_code()), 50)

    def test_wording_says_what_happened_and_what_to_do_without_jargon(self):
        for reason, (meaning, step) in plain_words.WORDS.items():
            with self.subTest(reason=reason):
                for text in (meaning, step):
                    self.assertTrue(text.strip().endswith("."), text)
                    self.assertLessEqual(len(text), 160, text)
                    self.assertNotIn(reason, text)
                    self.assertIsNone(JARGON.search(text), text)
                self.assertNotEqual(meaning, step)

    def test_grade_wording_covers_every_grade(self):
        from kit import receipts
        pairs = ([("computed", grade) for grade in receipts.COMPUTED_GRADES]
                 + [("sourced", grade) for grade in receipts.SOURCED_GRADES]
                 + [("judgment", grade) for grade in receipts.JUDGMENT_GRADES])
        for kind, grade in pairs:
            with self.subTest(kind=kind, grade=grade):
                words = plain_words.grade(kind, grade)
                self.assertNotEqual(words, f"{kind}, {grade}")
                self.assertIsNone(JARGON.search(words), words)

    def test_every_fact_and_note_code_has_words_without_jargon(self):
        source = "".join((ROOT / name).read_text(encoding="utf-8")
                         for name in ("kit/receipts.py", "kit/script_constants.py", "kit/page.py"))
        facts = set(re.findall(r'"fact": "([a-z_]+)"', source)) | set(re.findall(r'_approval_fact\(state, "([a-z_]+)"', source))
        notes = set(re.findall(r'"note": "([a-z_]+)"', source)) | set(re.findall(r'note\("([a-z_]+)"', source))
        self.assertGreaterEqual(facts, {"calculated", "rerun_identical", "second_calculation_agreed", "data_approved",
                                        "data_not_approved", "source_approved", "split_rule"})
        self.assertEqual(sorted(facts - set(plain_words.FACTS)), [])
        self.assertEqual(sorted(notes - set(plain_words.NOTES)), [])
        for code in plain_words.NOTES:
            self.assertIsNone(JARGON.search(plain_words.note({"note": code})), code)
        for by in plain_words.BY:
            for code in plain_words.FACTS:
                words = plain_words.fact({"fact": code, "by": by, "label": "Ada"})
                self.assertIsNone(JARGON.search(words), words)
                self.assertIn("does not check", words)

    def test_a_refusal_leads_with_words_and_ends_with_the_reason_code(self):
        text = plain_words.refusal("holdout_not_frozen", "Freeze training choices before reading the holdout.")
        self.assertTrue(text.startswith("The part kept aside is still locked."), text)
        self.assertTrue(text.endswith("[holdout_not_frozen: Freeze training choices before reading the holdout.]"))
        self.assertTrue(plain_words.refusal("recompute_disagreed").endswith("[recompute_disagreed]"))
        unknown = plain_words.refusal("not_a_reason", "detail")
        self.assertIn("[not_a_reason: detail]", unknown)

    def test_proposal_words_ask_one_clear_question(self):
        base = {"dataset_id": "desk-prices", "source": "Synthetic", "version": "1", "row_count": 21,
                "columns": ["date", "ticker", "close"], "declared": [], "notes": [], "flags": []}
        clean = plain_words.proposal(base)
        self.assertIn("21 rows, 3 columns", clean["headline"])
        self.assertIn("No warnings", clean["headline"])
        self.assertTrue(clean["question"].endswith("Do you approve this data for research?"))

        flagged = plain_words.proposal({**base, "flags": [
            {"flag_id": "aaaa", "check": "duplicate_entity_rows", "columns": ["ticker"],
             "entities": ["ALDR", "CYRN"], "shared_rows": 4, "shared_fraction": 0.6667, "detail": "x"},
            {"flag_id": "bbbb", "check": "constant_column", "columns": ["weight"], "detail": "x"}],
            "notes": [{"check": "constant_column", "columns": ["currency"], "value": "ZED", "detail": "x"}]})
        self.assertIn("2 warnings need your decision", flagged["headline"])
        self.assertEqual([item["flag_id"] for item in flagged["warnings"]], ["aaaa", "bbbb"])
        self.assertIn("'ALDR' and 'CYRN' have 4 rows", flagged["warnings"][0]["plain"])
        self.assertIn("67%", flagged["warnings"][0]["plain"])
        self.assertIn("placeholder", flagged["warnings"][1]["plain"])
        self.assertIn("'ZED'", flagged["notes"][0])
        self.assertIn("no decision is needed", flagged["notes"][0])
        self.assertIn("For each one", flagged["question"])
        one = plain_words.proposal({**base, "flags": flagged_one()})
        self.assertIn("1 warning needs your decision", one["headline"])

        summary = plain_words.proposal({**base, "flags": [
            {"flag_id": "cccc", "check": "duplicate_entity_rows", "columns": ["ticker"], "summary": True,
             "pair_count": 30, "pair_count_at_least": True, "detail": "x",
             "examples": [{"entities": ["A", "B"], "shared_rows": 9, "shared_fraction": 1.0}]}]})
        self.assertIn("at least 30 pairs", summary["warnings"][0]["plain"])
        self.assertIn("'A' and 'B' (9 rows)", summary["warnings"][0]["plain"])

        blocked = plain_words.proposal({**base, "declared": [
            {"check": "unique_key", "columns": ["ticker", "date"], "status": "violated", "detail": "2 key value(s) repeat."}]})
        self.assertIsNone(blocked["question"])
        self.assertIn("cannot be approved", blocked["headline"])
        self.assertIn("ticker, date", blocked["blocking"][0])

        approved = plain_words.proposal({**base, "status": "approved"})
        self.assertIsNone(approved["question"])
        self.assertIn("You approved it", approved["headline"])

    def test_document_words_list_each_line_once_in_page_order(self):
        source = "# Note\n\nVolume tripled to 900 lots.\nThe desk is profitable.\n\nFine line. [[known]]\n"
        findings = [
            {"reason": "unreceipted_statement", "subject": None, "line": 4, "detail": ""},
            {"reason": "hand_typed_number", "subject": None, "line": 3, "detail": ""},
            {"reason": "unreceipted_statement", "subject": None, "line": 3, "detail": ""},
            {"reason": "unreceipted_statement", "subject": None, "line": 3, "detail": "again"},
        ]
        words = plain_words.document(source, findings)
        self.assertEqual([item["line"] for item in words["lines"]], [3, 4])
        self.assertEqual(words["lines"][0]["text"], "Volume tripled to 900 lots.")
        self.assertEqual(len(words["lines"][0]["problems"]), 2)
        self.assertIn("3 statements", words["headline"])
        self.assertIn("2 lines cannot be shown yet", words["headline"])
        clean = plain_words.document(source, [])
        self.assertEqual(clean, {"headline": "All 3 statements on the page have proof. The page can be built.",
                                 "lines": []})
        self.assertIn("The one statement", plain_words.document("One. [[a]]\n", [])["headline"])
        about = plain_words.document(source, [{"reason": "grade_below_minimum", "subject": "mean_dte", "line": 6,
                                               "detail": ""}])
        self.assertIn("(about: mean_dte)", about["lines"][0]["problems"][0])


def flagged_one():
    return [{"flag_id": "aaaa", "check": "constant_column", "columns": ["weight"], "detail": "x"}]


if __name__ == "__main__":
    unittest.main()

"""Three ways an unproven statement reached a page, kept as tests.

Each was found by auditing a real page and is reproduced here on invented data:

* a figure the assistant computed and saved to a file was cited as a quotation, so it
  never met a gated read, a rerun or the blind second calculation;
* the author's own code comment was cited as the source of a fact about the world;
* a cut-off hard-coded in a calculation, justified only by a comment, never reached the
  written definition, so the second calculation and the receipt line never saw it.

The first two pass when the attack is refused. The third is no longer refused (a number
in a script is not proof of anything): it is a note on the claim, shown on its receipt
line and to the person who signs.
"""
import pathlib
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import DTE_DEFINITION, ClaimTestCase, receipt_line
from kit import page, receipts
from kit.refusals import Refused


EXPORT = 'window.PAGE_DATA = {"summary":{"share_above":80.3,"days":2769}};\n'

COMMENTED_SCRIPT = '''"""Synthetic page build script."""
# The exchange reuses one-digit year codes every ten years, so codes are matched by window.
WINDOW_YEARS = 10
'''

CUTOFF_SCRIPT = '''"""Synthetic primary script with an unexplained cut-off."""
import json
import sys
from datetime import date

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]

last_trade = {}
expiry = {}
for row in rows:
    contract = row["contract_id"]
    traded = date.fromisoformat(row["date"])
    last_trade[contract] = max(last_trade.get(contract, traded), traded)
    expiry[contract] = date.fromisoformat(row["expiry"])

# A contract lists at most about three years ahead, so anything longer is a bad row.
days = [(expiry[contract] - last_trade[contract]).days for contract in sorted(last_trade)]
days = [value for value in days if value <= 1100]

with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": {"mean_dte": sum(days) / len(days)}}, handle)
'''


class KnownGapTests(ClaimTestCase):
    def test_a_figure_the_assistant_saved_to_a_file_cannot_be_cited_as_a_quotation(self):
        export = self.work / "page_data.js"
        export.write_text(EXPORT, encoding="utf-8")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "share_above", locator="file:reports/page/page_data.js",
                                    excerpt='"share_above":80.3', capture=export)
        self.assertEqual(caught.exception.reason, "source_not_approved")
        self.assertEqual(receipts.claims(self.state), [])

    def test_the_authors_own_code_comment_cannot_be_cited_as_a_source(self):
        script = self.work / "build_page_data.py"
        script.write_text(COMMENTED_SCRIPT, encoding="utf-8")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "code_reuse", locator="file:scripts/build_page_data.py line 2",
                                    excerpt="The exchange reuses one-digit year codes every ten years",
                                    capture=script)
        self.assertEqual(caught.exception.reason, "source_not_approved")
        self.assertEqual(receipts.claims(self.state), [])

    def test_a_cut_off_missing_from_the_definition_is_named_on_the_claim(self):
        self.ready_dataset()
        read = self.training_read()
        script = self.work / "dte_cutoff.py"
        script.write_text(CUTOFF_SCRIPT, encoding="utf-8")
        receipts.record_computed(self.state, "mean_dte", script=script,
                                 inputs={"contracts": {"read_id": read["read_id"]}},
                                 definition=DTE_DEFINITION, decimals=1)
        notes = receipts.standing(self.state, "mean_dte")["notes"]
        self.assertEqual([(item["note"], item["literal"], item["value"]) for item in notes],
                         [("number_not_in_description", "1100", 1100)])
        built = receipts.build_document(self.state, "Mean days to expiry: {{mean_dte}}.\n", require="recorded")
        self.assertIn(page.NOTE_WORDS["number_not_in_description"], receipt_line(built["markdown"], "mean_dte"))
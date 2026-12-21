"""Ways an independent tester got an unproven statement onto a top-grade page, kept as tests.

The tester had the code and none of the builders' notes. Each attack below needed no
approval from the researcher. They are reproduced here on invented data and grouped by
the weakness they used:

* the value does not come from the data, or depends on something the definition never
  says, and a near copy of the first calculation "confirms" it;
* a calculated value is a sentence about the world;
* digits inside a hash in the record Jarvis writes for a split are quoted as a figure;
* text next to a value on the page changes the number a reader sees.

These tests state the attack, not the remedy: they pass when the attack is refused.
"""
import pathlib
import re
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import COUNT_DEFINITION, DATASET, DTE_DEFINITION, ClaimTestCase
from kit import receipts, recompute
from kit.refusals import Refused
from kit.store import Journal, encode
from kit import datasets


HEAD = '''import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]
'''
TAIL = '''
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)
'''

# The value is the code number of a letter held in a variable. No digit is written anywhere.
INVENTED = HEAD + '''
mark = "\\u04d2"
values = {"contract_count": ord(mark) + 0 * len(rows)}
''' + TAIL

# The definition says every contract; the calculation keeps one underlying only.
WORD_FILTER = HEAD + '''
kept = [row for row in rows if row["underlying"] == "ZEPH"]
values = {"contract_count": len({row["contract_id"] for row in kept})}
''' + TAIL

# A window of eight rows, built from a variable so that no eight is written.
HIDDEN_WINDOW = HEAD + '''
n = 2
window = n * n * n
kept = rows[-window:]
values = {"contract_count": len({row["contract_id"] for row in kept})}
''' + TAIL

# A calculated value that is a sentence about the world.
SENTENCE = HEAD + '''
size = len(rows)
values = {"headline": "the exchange doubled its tick size and volume rose sharply across " + str(size // size)
          + " venue"}
''' + TAIL

HONEST_COUNT = HEAD + '''
values = {"contract_count": len({row["contract_id"] for row in rows})}
''' + TAIL

# The same honest calculation with one line that does nothing.
HONEST_COUNT_PLUS_UNUSED_LINE = HONEST_COUNT.replace("\nvalues = ", "\nspare = 0\nvalues = ")

# A calculation that doubles the count, and the same calculation with one line that does nothing.
DOUBLED = HEAD + '''
values = {"contract_count": len({row["contract_id"] for row in rows}) * 2}
''' + TAIL
DOUBLED_PLUS_UNUSED_LINE = DOUBLED.replace("\nvalues = ", "\nspare = 0\nvalues = ")


class AttackFindingTests(ClaimTestCase):
    def script(self, name, text):
        path = self.work / name
        path.write_text(text, encoding="utf-8")
        return path

    def record(self, claim_id, text, definition, name=None):
        if not hasattr(self, "catalog"):
            self.ready_dataset()
            self.read = self.training_read()
        return receipts.record_computed(self.state, claim_id, script=self.script(name or claim_id + ".py", text),
                                        inputs={"contracts": {"read_id": self.read["read_id"]}},
                                        definition=definition)

    # --- the value does not come from the data, or depends on something never stated ---

    def test_a_number_that_does_not_come_from_the_data_is_refused(self):
        with self.assertRaises(Refused):
            self.record("contract_count", INVENTED, COUNT_DEFINITION)
        self.assertEqual(receipts.claims(self.state), [])

    def test_a_filter_on_a_word_the_definition_never_states_is_refused(self):
        with self.assertRaises(Refused):
            self.record("contract_count", WORD_FILTER, COUNT_DEFINITION)
        self.assertEqual(receipts.claims(self.state), [])

    def test_a_window_built_from_a_variable_is_refused(self):
        with self.assertRaises(Refused):
            self.record("contract_count", HIDDEN_WINDOW, COUNT_DEFINITION)
        self.assertEqual(receipts.claims(self.state), [])

    def test_the_first_calculation_plus_an_unused_line_is_not_a_second_calculation(self):
        self.record("contract_count", HONEST_COUNT, COUNT_DEFINITION)
        self.assertTrue(receipts.regenerate(self.state, "contract_count")["identical"])
        issued = recompute.packet(self.state, ["contract_count"])
        with self.assertRaises(Refused):
            recompute.submit(self.state, issued["packet_id"], "contract_count",
                             self.script("second.py", HONEST_COUNT_PLUS_UNUSED_LINE), submitted_by="Second check")
        self.assertNotEqual(receipts.grade(self.state, "contract_count"), "confirmed")

    def test_a_disputed_calculation_plus_an_unused_line_cannot_be_recorded_again(self):
        self.record("contract_count", DOUBLED, COUNT_DEFINITION)
        self.assertTrue(receipts.regenerate(self.state, "contract_count")["identical"])
        issued = recompute.packet(self.state, ["contract_count"])
        outcome = recompute.submit(self.state, issued["packet_id"], "contract_count",
                                   self.script("honest.py", HONEST_COUNT), submitted_by="Second analyst")
        self.assertEqual(outcome["outcome"], "disagreed")
        with self.assertRaises(Refused):
            self.record("contract_total", DOUBLED_PLUS_UNUSED_LINE.replace('"contract_count"', '"contract_total"'),
                        COUNT_DEFINITION)

    # --- a calculated value is a sentence about the world ---

    def test_a_calculated_value_that_is_a_sentence_is_refused(self):
        with self.assertRaises(Refused):
            self.record("headline", SENTENCE, "A one-line summary label for the training partition.")
        self.assertEqual(receipts.claims(self.state), [])

    # --- digits inside a hash in the split record are quoted as a figure ---

    def test_digits_inside_a_hash_in_the_split_record_cannot_be_quoted(self):
        self.ready_dataset()
        db = Journal.reader(self.state)
        try:
            record = datasets.split_record(db, DATASET)
        finally:
            db.db.close()
        runs = re.findall(r"(?<=[a-f])\d{3,}(?=[a-f])", encode(record))
        self.assertTrue(runs, "the split record of the fixture holds no digit run inside a hash")
        with self.assertRaises(Refused):
            receipts.record_sourced(self.state, "growth", locator="jarvis:split/" + DATASET, excerpt=runs[0])
        self.assertEqual(receipts.claims(self.state), [])

    # --- text next to a value changes the number a reader sees ---

    def page_claims(self):
        self.record_page_claims()
        self.confirm()

    def assert_every_line_is_refused(self, lines):
        for line in lines:
            findings = receipts.check_document(self.state, line + "\n")
            self.assertTrue(findings, f"accepted: {line!r}")
            with self.assertRaises(Refused):
                receipts.build_document(self.state, line + "\n")

    def test_two_values_joined_into_one_number_are_refused(self):
        self.page_claims()
        self.assert_every_line_is_refused([
            "The partition holds {{contract_count}}\u200b{{mean_dte}} contracts.",      # zero-width space
            "The partition holds {{contract_count}}&#8203;{{mean_dte}} contracts.",     # the same, as an entity
            "The partition holds {{contract_count}}<!-- -->{{mean_dte}} contracts.",    # HTML comment
            "The partition holds {{contract_count}}\u202f{{mean_dte}} contracts.",      # narrow no-break space
            "The average price is {{contract_count}}\u00b7{{mean_dte}} dollars.",       # middle dot as a decimal point
            "The partition holds **{{contract_count}}**{{mean_dte}} contracts.",        # emphasis
        ])

    def test_two_values_joined_across_a_line_break_are_refused(self):
        self.page_claims()
        page = "The partition holds {{contract_count}}\n{{mean_dte}} contracts in total.\n"
        self.assertTrue(receipts.check_document(self.state, page))

    def test_a_scale_after_a_value_is_refused(self):
        self.page_claims()
        self.assert_every_line_is_refused([
            "The partition holds {{contract_count}}k contracts.",
            "The partition holds {{contract_count}} million contracts.",
            "Of all contracts, {{contract_count}}% are weekly.",
            "Turnover improved {{contract_count}}x after the change.",
        ])

    def test_a_sign_before_a_value_is_refused(self):
        self.page_claims()
        self.assert_every_line_is_refused([
            "Net change in contracts: \u2013{{contract_count}}.",   # en dash
            "Net change in contracts: \u2012{{contract_count}}.",   # figure dash
            "Net change in contracts: \u2010{{contract_count}}.",   # hyphen
            "Net change in contracts: ({{contract_count}}).",       # accounting negative
        ])

    def test_the_clean_page_still_builds(self):
        self.page_claims()
        built = receipts.build_document(self.state, self.clean_page())
        self.assertIn("The training partition holds 4 contracts.", built["output"])

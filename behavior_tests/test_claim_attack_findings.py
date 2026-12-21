"""Ways an independent tester got an unproven statement onto a top-grade page, kept as tests.

The tester had the code and none of the builders' notes. Each attack below needed no
approval from the researcher. They are reproduced here on invented data and grouped by
the weakness they used:

* a calculated value is a sentence about the world;
* digits inside a hash in the record Jarvis writes for a split are quoted as a figure.

The attacks with text next to a value on the page are kept in
test_claim_attack_corpus.py and test_claim_page_module.py.

These tests state the attack, not the remedy: they pass when the attack is refused. The
attacks on the calculation itself (a value not from the data, an unstated filter or window,
a near copy as the second calculation) are no longer refused: they are notes on the claim,
and behavior_tests/test_claim_attack_corpus.py covers what the page then says.
"""
import pathlib
import re
import sys

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import DATASET, ClaimTestCase, reader
from kit import receipts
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

# A calculated value that is a sentence about the world.
SENTENCE = HEAD + '''
size = len(rows)
values = {"headline": "the exchange doubled its tick size and volume rose sharply across " + str(size // size)
          + " venue"}
''' + TAIL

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

    # --- a calculated value is a sentence about the world ---

    def test_a_calculated_value_that_is_a_sentence_is_refused(self):
        with self.assertRaises(Refused) as caught:
            self.record("headline", SENTENCE, "A one-line summary label for the training partition.")
        self.assertEqual(caught.exception.reason, "text_value_not_in_data")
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
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "growth", locator="jarvis:split/" + DATASET, excerpt=runs[0])
        self.assertEqual(caught.exception.reason, "excerpt_not_in_capture")
        self.assertEqual(receipts.claims(self.state), [])

    def page_claims(self):
        self.record_page_claims()
        self.confirm()

    def test_the_clean_page_still_builds(self):
        self.page_claims()
        self.assertEqual(receipts.check_document(self.state, self.clean_page())["findings"], [])
        built = receipts.build_document(self.state, self.clean_page())
        self.assertIn("The training partition holds 4 contracts.", reader(built["markdown"]))
        self.assertEqual({item["grade"] for item in built["claims"] if item["kind"] == "computed"}, {"recalculated"})

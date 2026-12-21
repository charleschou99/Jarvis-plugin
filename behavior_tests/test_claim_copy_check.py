"""The second calculation compared with the first (kit/program_identity.py, kit/recompute.py).

Only the first calculation's exact bytes are refused. A second program of the same form,
whatever its size, is accepted and carries the note ``same_form_as_first``: two honest
people write the same plain program. A program of the same form as a disputed one on the
same data is recorded with ``same_form_as_disputed``; the disputed bytes themselves are
refused. A missing first program is never treated as "different".
"""
import pathlib
import re
import sys

_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import COUNT_DEFINITION, FIXTURES, ClaimTestCase
from kit import plain_words, receipts, recompute
from kit.refusals import Refused

HEAD = '''import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]
'''
TAIL = '''
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)
'''
COUNT = HEAD + 'values = {"contract_count": len({row["contract_id"] for row in rows})}\n' + TAIL
# The same one formula as another writer would put it: other names, other layout.
COUNT_ELSEWHERE = '''import json
import sys
with open(sys.argv[1], encoding="utf-8") as f:
    records = json.load(f)["inputs"]["contracts"]
values = {"contract_count": len({r["contract_id"] for r in records})}  # one formula
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump({"values": values}, f)
'''


def renamed(text):
    for old, new in (("last_trade", "latest"), ("traded", "when"), ("expiry =", "ends ="), ("expiry[", "ends[")):
        text = re.sub(re.escape(old), new, text)
    return text.replace('"""Synthetic primary script', '"""Another description')


class CopyCheckTests(ClaimTestCase):
    def write(self, name, text):
        path = self.work / name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def record_count(self, claim_id="contract_count", text=COUNT):
        if not hasattr(self, "read"):
            self.ready_dataset()
            self.read = self.training_read()
        return receipts.record_computed(self.state, claim_id, script=self.write(claim_id + ".py", text),
                                        inputs={"contracts": {"read_id": self.read["read_id"]}},
                                        definition=COUNT_DEFINITION, value_key="contract_count")

    def submit(self, claim_id, text, name="second.py"):
        issued = recompute.packet(self.state, [claim_id])
        return recompute.submit(self.state, issued["packet_id"], claim_id, self.write(name, text),
                                submitted_by="Second analyst")

    def notes(self, claim_id):
        return [item["note"] for item in receipts.standing(self.state, claim_id)["notes"]]

    def test_the_first_programs_exact_bytes_are_refused(self):
        self.record_dte("mean_dte", decimals=1)
        with self.assertRaises(Refused) as caught:
            self.submit("mean_dte", (FIXTURES / "dte_primary.py").read_text(encoding="utf-8"))
        self.assertEqual(caught.exception.reason, "primary_script_reused")
        self.assertEqual(recompute.status(self.state, "mean_dte")["attempts"], [])

    def test_a_renamed_longer_program_is_accepted_with_a_note(self):
        self.record_dte("mean_dte", decimals=1)
        receipts.regenerate(self.state, "mean_dte")
        copy = renamed((FIXTURES / "dte_primary.py").read_text(encoding="utf-8"))
        self.assertEqual(self.submit("mean_dte", copy)["outcome"], "agreed")
        self.assertEqual(self.notes("mean_dte"), ["same_form_as_first"])
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recalculated")

    def test_a_one_formula_written_the_same_way_is_accepted_and_shown(self):
        self.record_count()
        receipts.regenerate(self.state, "contract_count")
        self.assertEqual(self.submit("contract_count", COUNT_ELSEWHERE)["outcome"], "agreed")
        self.assertEqual(self.notes("contract_count"), ["same_form_as_first"])
        built = receipts.build_document(self.state, "The partition holds {{contract_count}} contracts.\n")
        line, = [item for item in built["output"].splitlines() if item.startswith("- [contract_count]")]
        self.assertIn(receipts._shown(plain_words.note({"note": "same_form_as_first"})), line)

    def test_a_different_form_is_not_marked(self):
        self.record_dte("contract_count")
        receipts.regenerate(self.state, "contract_count")
        self.submit("contract_count", COUNT_ELSEWHERE)
        self.assertEqual(self.notes("contract_count"), [])

    def test_a_missing_first_program_is_not_treated_as_different(self):
        claim = self.record_dte("mean_dte", decimals=1)
        gone = {key: value for key, value in claim.items() if key not in ("receipt_sha256", "program_form")}
        gone.update(claim_id="gone_mean", script_path=str(self.work / "no-such-script.py"))
        receipts._insert_claim(self.state, receipts._seal(gone))
        with self.assertRaises(Refused) as caught:
            self.submit("gone_mean", (FIXTURES / "dte_verifier.py").read_text(encoding="utf-8"))
        self.assertEqual(caught.exception.reason, "script_missing")

    def test_a_disputed_program_cannot_be_recorded_again_and_its_form_is_noted(self):
        doubled = COUNT.replace("for row in rows})}", "for row in rows}) * 2}")
        self.record_count(text=doubled)
        receipts.regenerate(self.state, "contract_count")
        self.assertEqual(self.submit("contract_count", COUNT_ELSEWHERE)["outcome"], "disagreed")
        with self.assertRaises(Refused) as caught:
            receipts.record_computed(self.state, "same_bytes", script=self.work / "contract_count.py",
                                     inputs={"contracts": {"read_id": self.read["read_id"]}},
                                     definition=COUNT_DEFINITION, value_key="contract_count")
        self.assertEqual(caught.exception.reason, "recompute_disagreed")
        again = doubled.replace('"contract_count"', '"how_many"').replace("rows", "table")
        receipts.record_computed(self.state, "how_many", script=self.write("again.py", again),
                                 inputs={"contracts": {"read_id": self.read["read_id"]}},
                                 definition=COUNT_DEFINITION)
        self.assertEqual(receipts.standing(self.state, "how_many")["notes"],
                         [{"note": "same_form_as_disputed", "claim_id": "contract_count"}])

    def test_a_filter_on_a_word_the_definition_does_not_use_is_a_note(self):
        filtered = COUNT.replace("for row in rows}", 'for row in rows if row["underlying"] == "ZEPH"}')
        self.assertEqual(self.record_count(text=filtered)["value"], 2)
        notes = receipts.standing(self.state, "contract_count")["notes"]
        self.assertEqual([(item["note"], item["value"]) for item in notes], [("word_not_in_description", "ZEPH")])


if __name__ == "__main__":
    import unittest
    unittest.main()

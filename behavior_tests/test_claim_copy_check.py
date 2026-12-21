"""The second calculation is compared with the first by form (kit/program_identity.py).

A copy is refused whatever its names, layout or result label; a one-formula calculation
that two writers would write the same way is accepted and the receipt line says so; a
form pinned on another Python version is worked out again from the script, and a
missing script is never treated as "different".
"""
import pathlib
import re
import sys

_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import COUNT_DEFINITION, FIXTURES, ClaimTestCase
from kit import receipts, recompute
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

    def test_a_renamed_copy_of_a_longer_program_is_refused(self):
        self.record_dte("mean_dte", decimals=1)
        receipts.regenerate(self.state, "mean_dte")
        copy = renamed((FIXTURES / "dte_primary.py").read_text(encoding="utf-8"))
        with self.assertRaises(Refused) as caught:
            self.submit("mean_dte", copy)
        self.assertEqual(caught.exception.reason, "primary_script_reused")
        self.assertEqual(recompute.status(self.state, "mean_dte")["attempts"], [])

    def test_a_one_formula_written_the_same_way_is_accepted_and_shown(self):
        self.record_count()
        receipts.regenerate(self.state, "contract_count")
        outcome = self.submit("contract_count", COUNT_ELSEWHERE)
        self.assertEqual(outcome["outcome"], "agreed")
        self.assertIsNotNone(recompute.identical_form(self.state, "contract_count"))
        self.assertEqual(receipts.grade(self.state, "contract_count"), "confirmed")
        built = receipts.build_document(self.state, "The partition holds {{contract_count}} contracts.\n")
        line, = [item for item in built["output"].splitlines() if item.startswith("- [contract_count]")]
        self.assertIn("same form as the first", line)

    def test_a_different_form_is_not_marked(self):
        self.record_dte("contract_count")
        receipts.regenerate(self.state, "contract_count")
        self.submit("contract_count", COUNT_ELSEWHERE)
        self.assertIsNone(recompute.identical_form(self.state, "contract_count"))

    def test_a_form_pinned_on_another_python_is_worked_out_again(self):
        claim = self.record_dte("mean_dte", decimals=1)
        old = {key: value for key, value in claim.items() if key != "receipt_sha256"}
        old.update(claim_id="old_mean", program_identity={**claim["program_identity"], "python": "2.7"})
        receipts._insert_claim(self.state, receipts._seal(old))
        copy = renamed((FIXTURES / "dte_primary.py").read_text(encoding="utf-8"))
        with self.assertRaises(Refused) as caught:
            self.submit("old_mean", copy.replace('"mean_dte"', '"old_mean"'))
        self.assertEqual(caught.exception.reason, "primary_script_reused")
        # A claim recorded before forms were pinned is worked out from its script too.
        older = {key: value for key, value in old.items() if key != "program_identity"}
        older["claim_id"] = "older_mean"
        receipts._insert_claim(self.state, receipts._seal(older))
        with self.assertRaises(Refused) as caught:
            self.submit("older_mean", copy.replace('"mean_dte"', '"older_mean"'), name="third.py")
        self.assertEqual(caught.exception.reason, "primary_script_reused")

    def test_a_missing_first_program_is_not_treated_as_different(self):
        claim = self.record_dte("mean_dte", decimals=1)
        gone = {key: value for key, value in claim.items() if key not in ("receipt_sha256", "program_identity")}
        gone.update(claim_id="gone_mean", script_path=str(self.work / "no-such-script.py"))
        receipts._insert_claim(self.state, receipts._seal(gone))
        with self.assertRaises(Refused) as caught:
            self.submit("gone_mean", (FIXTURES / "dte_verifier.py").read_text(encoding="utf-8"))
        self.assertEqual(caught.exception.reason, "script_missing")

    def test_a_disputed_calculation_under_another_label_cannot_be_recorded_again(self):
        doubled = COUNT.replace("for row in rows})}", "for row in rows}) * 2}")
        self.record_count(text=doubled)
        receipts.regenerate(self.state, "contract_count")
        self.assertEqual(self.submit("contract_count", COUNT_ELSEWHERE)["outcome"], "disagreed")
        again = doubled.replace('"contract_count"', '"how_many"').replace("rows", "table")
        with self.assertRaises(Refused) as caught:
            receipts.record_computed(self.state, "how_many", script=self.write("again.py", again),
                                     inputs={"contracts": {"read_id": self.read["read_id"]}},
                                     definition=COUNT_DEFINITION)
        self.assertEqual(caught.exception.reason, "recompute_disagreed")

    def test_the_word_a_filter_compares_with_must_be_in_the_definition(self):
        filtered = COUNT.replace("for row in rows}", 'for row in rows if row["underlying"] == "ZEPH"}')
        with self.assertRaises(Refused) as caught:
            self.record_count(text=filtered)
        self.assertEqual(caught.exception.reason, "unstated_constant")
        self.assertEqual([item["value"] for item in caught.exception.findings], ["ZEPH"])
        claim = receipts.record_computed(
            self.state, "zeph_count", script=self.write("zeph.py", filtered.replace('"contract_count"', '"zeph_count"')),
            inputs={"contracts": {"read_id": self.read["read_id"]}},
            definition="Number of distinct contract ids in the input whose underlying is ZEPH.")
        self.assertEqual(claim["value"], 2)


if __name__ == "__main__":
    import unittest
    unittest.main()

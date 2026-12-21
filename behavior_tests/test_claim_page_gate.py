"""What is checked when a calculated claim is recorded, and how author text reaches a page.

The rules for page text itself live in kit/page.py and are tested in
test_claim_page_module.py; this file keeps the record-time checks (unit, tolerance, text
values, inputs) and shows that author text on a receipt line cannot act as markup. Honest pages
that once tripped the gate (a numbered list, a bold judgment label) build, and the
constructs the gate now refuses on honest pages are written down here as tests too.
"""
import json
import pathlib
import re
import sys

_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import COUNT_DEFINITION, DATASET, TRAINING_THROUGH, ClaimTestCase, reasons, receipt_line
from kit import dataset_proposals, exploration, page, receipts, recompute
from kit.refusals import Refused
from kit.store import encode

HEAD = '''import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]
'''
TAIL = '''
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)
'''


def code_spans(line):
    """``(outside, spans)``: the CommonMark code spans on one line (a backtick string opens one that
    the next backtick string of the same length closes; one space is taken off each side of a
    content that starts and ends with a space), and the line with each span cut out."""
    outside, spans, position = [], [], 0
    for match in re.finditer(r"(?<!`)(`+)(?!`)(.*?)(?<!`)\1(?!`)", line):
        outside.append(line[position:match.start()])
        content = match.group(2)
        spans.append(content[1:-1] if len(content) > 1 and content[0] == content[-1] == " " and content.strip()
                     else content)
        position = match.end()
    outside.append(line[position:])
    return "\0".join(outside), spans


STATES_THREE = "Number of distinct contract ids in the input, across at most 3 underlyings."


class RecordTimeTests(ClaimTestCase):
    def record(self, claim_id, body, definition=COUNT_DEFINITION, **options):
        if not hasattr(self, "catalog"):
            self.ready_dataset()
            self.read = self.training_read()
        script = self.work / (claim_id + ".py")
        script.write_text(HEAD + body + TAIL, encoding="utf-8")
        return receipts.record_computed(self.state, claim_id, script=script,
                                        inputs={"contracts": {"read_id": self.read["read_id"]}},
                                        definition=definition, **options)

    COUNT = 'values = {"contract_count": len({row["contract_id"] for row in rows})}\n'

    def refused(self, reason, *args, **kwargs):
        with self.assertRaises(Refused) as caught:
            self.record(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)

    def test_a_unit_that_reads_as_digits_or_markup_is_refused(self):
        for unit in ("contracts\u200b<!--", "lOO", "v2 units", "contracts."):
            with self.subTest(unit=unit):
                self.refused("unit_not_allowed", "contract_count", self.COUNT, unit=unit)
        self.assertEqual(receipts.claims(self.state), [])
        script = self.work / "count.py"
        script.write_text(HEAD + self.COUNT + TAIL, encoding="utf-8")
        with self.assertRaises(Refused) as caught:
            receipts.record_computed(self.state, "other_count", script=script,
                                     inputs={"contracts<!--": {"read_id": self.read["read_id"]}},
                                     definition=COUNT_DEFINITION)
        self.assertEqual(caught.exception.reason, "input_not_gated")

    def test_author_text_on_a_receipt_line_cannot_act_as_markup(self):
        # Fix round 5 (F1): the author's words on a receipt line are one code span, shown literally;
        # nothing of them is left outside it to act as markup.
        definition = "Number of distinct contract ids in the input [see](https://x.example) ~~ <!-- x"
        self.record("contract_count", self.COUNT, unit="contracts", definition=definition)
        built = receipts.build_document(self.state, "The partition holds {{contract_count}}.\n", require="recorded")
        line = receipt_line(built["markdown"], "contract_count")
        outside, spans = code_spans(line)
        self.assertIn(definition, spans)
        self.assertNotIn("~~", outside)                # no strikethrough
        self.assertNotIn("](", outside)                # no live link
        self.assertNotIn("<!--", outside)
        self.assertNotIn("see", outside)

    def test_a_tolerance_wider_than_the_page_shows_is_refused(self):
        self.refused("invalid_option", "contract_count", self.COUNT, tolerance=1e300, decimals=0)
        self.refused("invalid_option", "contract_count", self.COUNT, tolerance=0.01)  # no decimals given
        self.refused("invalid_option", "contract_count", self.COUNT, tolerance=0.06, decimals=1)
        claim = self.record("contract_count", self.COUNT, tolerance=0.5, decimals=0)
        self.assertEqual(claim["tolerance"], 0.5)

    def test_a_text_value_must_be_a_label_from_the_data(self):
        claim = self.record("first_underlying", 'values = {"first_underlying": sorted(r["underlying"] for r in rows)[0]}\n',
                            definition="The alphabetically first underlying in the input.")
        self.assertEqual(claim["value"], "QUOR")
        self.refused("text_value_not_in_data", "joined_underlyings",
                     'values = {"joined_underlyings": " and ".join(sorted({r["underlying"] for r in rows}))}\n',
                     definition="Every underlying in the input, joined into one phrase.")

    def submit(self, claim_id, body):
        issued = recompute.packet(self.state, [claim_id])
        script = self.work / "second.py"
        script.write_text(HEAD + body + TAIL, encoding="utf-8")
        return recompute.submit(self.state, issued["packet_id"], claim_id, script, submitted_by="Second check")

    def without_data(self, claim_id):
        return [item.get("calculation") for item in receipts.standing(self.state, claim_id)["notes"]
                if item["note"] == "same_value_without_data"]

    def test_a_value_that_does_not_depend_on_the_rows_is_recorded_and_noted(self):
        self.record("contract_count", 'values = {"contract_count": 3 + 0 * len(rows)}\n', definition=STATES_THREE)
        receipts.regenerate(self.state, "contract_count")
        self.assertEqual(self.submit("contract_count", self.COUNT)["outcome"], "disagreed")
        self.assertEqual(self.without_data("contract_count"), ["first"])
        self.assertEqual(receipts.grade(self.state, "contract_count"), "disputed")

    def test_a_second_calculation_that_does_not_depend_on_the_rows_is_noted(self):
        self.record("contract_count", self.COUNT)
        receipts.regenerate(self.state, "contract_count")
        self.assertEqual(self.submit("contract_count", 'values = {"contract_count": 4}\n')["outcome"], "agreed")
        self.assertEqual(self.without_data("contract_count"), ["second"])
        self.assertEqual(receipts.grade(self.state, "contract_count"), "recalculated")

    def test_a_true_count_of_zero_is_recorded(self):
        self.record("zero_count", 'values = {"zero_count": len([r for r in rows if r["underlying"] == "NONE"])}\n',
                    definition="Number of rows whose underlying is NONE.")
        receipts.regenerate(self.state, "zero_count")
        self.assertEqual(self.submit("zero_count", 'values = {"zero_count": sum(1 for r in rows if '
                                     'r["underlying"] == "NONE")}\n')["outcome"], "agreed")
        self.assertEqual(receipts.grade(self.state, "zero_count"), "recalculated")
        self.assertEqual(self.without_data("zero_count"), ["first", "second"])

    def test_bundled_example_data_is_named_on_the_receipt_line(self):
        exploration.split(self.state, "synthetic-ledger", training_through="2026-06-04")
        read = exploration.read_partition(self.state, "synthetic-ledger", "training", purpose="example")
        script = self.work / "rows.py"
        script.write_text("import json, sys\nrows = json.load(open(sys.argv[1], encoding='utf-8'))['inputs']['ledger']\n"
                          "json.dump({'values': {'row_count': len(rows)}}, open(sys.argv[2], 'w', encoding='utf-8'))\n",
                          encoding="utf-8")
        receipts.record_computed(self.state, "row_count", script=script, inputs={"ledger": {"read_id": read["read_id"]}},
                                 definition="Number of rows in the input.")
        built = receipts.build_document(self.state, "The ledger holds {{row_count}} rows.\n", require="recorded")
        self.assertIn(page.NOTE_WORDS["bundled_example_data"], receipt_line(built["markdown"], "row_count"))


class SplitCaptureTests(ClaimTestCase):
    def test_text_typed_into_a_proposal_cannot_be_quoted_through_the_split(self):
        data = self.copy("contracts_clean.csv")
        proposal = dataset_proposals.propose(self.state, dataset_id="desk-typed", kind="observations",
                                             source="Exchange says volume rose 40 percent in 2031", version="v9 final",
                                             path=data, proposed_by="agent")
        dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                  reviewer="Ada Reviewer")
        exploration.split(self.state, "desk-typed", training_through=TRAINING_THROUGH)
        for excerpt in ("volume rose 40 percent", "v9 final", "Exchange says"):
            with self.assertRaises(Refused) as caught:
                receipts.record_sourced(self.state, "typed", locator="jarvis:split/desk-typed", excerpt=excerpt)
            self.assertEqual(caught.exception.reason, "excerpt_not_in_capture")
        claim = receipts.record_sourced(self.state, "cut_date", locator="jarvis:split/desk-typed",
                                        excerpt=TRAINING_THROUGH)
        self.assertEqual(claim["kind"], "sourced")

    def test_a_split_quote_recorded_before_the_rule_is_invalid(self):
        self.ready_dataset()
        claim = receipts.record_sourced(self.state, "split_rule", locator="jarvis:split/" + DATASET,
                                        excerpt='"kind":"chronological"')
        old = pathlib.Path(claim["capture_path"]).with_name("old-capture.json")
        old.write_text(encode(self.split), encoding="utf-8")
        from hashlib import sha256
        record = {**{key: value for key, value in claim.items() if key != "receipt_sha256"},
                  "claim_id": "old_split", "capture_path": str(old),
                  "capture_sha256": sha256(old.read_bytes()).hexdigest()}
        receipts._insert_claim(self.state, receipts._seal(record))
        self.assertEqual(reasons(receipts.check_claim(self.state, "old_split")), {"capture_not_split_rule"})
        self.assertEqual(receipts.grade(self.state, "old_split"), "invalid")

    def test_excerpts_start_and_end_on_word_boundaries(self):
        notice = self.copy("listing_notice.txt")
        self.approve_source(notice, "fixture://zephyr-quorum/circular")
        for excerpt in ("ists weekly", "lists week", "EPH and QUOR"):
            with self.assertRaises(Refused) as caught:
                receipts.record_sourced(self.state, "part", locator="fixture://zephyr-quorum/circular",
                                        capture=notice, excerpt=excerpt)
            self.assertEqual(caught.exception.reason, "excerpt_not_in_capture")
        receipts.record_sourced(self.state, "whole", locator="fixture://zephyr-quorum/circular", capture=notice,
                                excerpt="lists weekly")


if __name__ == "__main__":
    import unittest
    unittest.main()

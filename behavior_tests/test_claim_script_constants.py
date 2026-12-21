"""Numbers and words a calculation uses that its description does not mention
(kit/script_constants.py). They are notes on the claim for the person who signs it, never a
refusal. Every script and description here is invented; tests assert on returned data.
"""
import pathlib
import sys
import unittest
from unittest.mock import patch

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from claim_fixtures import COUNT_DEFINITION, DTE_DEFINITION, FIXTURES, ClaimTestCase
from kit import calc_programs, receipts, recompute
from kit.script_constants import unstated

CUTOFF_DEFINITION = DTE_DEFINITION + " Contracts more than 1,100 days from expiry are left out."
HEAD = "import json, sys\nrows = json.load(open(sys.argv[1], encoding='utf-8'))['inputs']['contracts']\n"
TAIL = "json.dump({'values': values}, open(sys.argv[2], 'w', encoding='utf-8'))\n"
CHAT_CUTOFF = """\
from datetime import date


def compute(inputs):
    last, expiry = {}, {}
    for row in inputs["contracts"]:
        traded = date.fromisoformat(row["date"])
        last[row["contract_id"]] = max(last.get(row["contract_id"], traded), traded)
        expiry[row["contract_id"]] = date.fromisoformat(row["expiry"])
    days = [(expiry[c] - last[c]).days for c in last]
    days = [d for d in days if d <= 1100]
    return {"mean_dte": sum(days) / len(days)}
"""


def found(code, description=""):
    return [(item["note"], item["value"]) for item in unstated(code, description)]


class NumbersTests(unittest.TestCase):
    def test_a_number_the_description_does_not_state_is_listed_with_its_line(self):
        code = HEAD + "values = {'n': len([r for r in rows if int(r['dte']) <= 1100])}\n" + TAIL
        self.assertEqual([(item["note"], item["line"], item["literal"], item["value"]) for item in unstated(code, "")],
                         [("number_not_in_description", 3, "1100", 1100)])
        self.assertEqual(found(code, "Contracts up to 1,100 days."), [])
        self.assertEqual(found(code, "Contracts up to 1100.0 days."), [])

    def test_zero_one_and_two_are_never_listed_and_a_sign_does_not_matter(self):
        self.assertEqual(found("x = [0, 1, 2, -1, -2, 2.0, 0.0]\n"), [])
        self.assertEqual(found("x = -30\n", "a 30 day window"), [])
        self.assertEqual(found("x = round(y, 4) * 100 + 0.5\n"), [("number_not_in_description", 4),
                                                                   ("number_not_in_description", 100),
                                                                   ("number_not_in_description", 0.5)])

    def test_digits_in_text_count_unless_they_are_part_of_a_word(self):
        self.assertEqual(found("x = r['date'] >= '2031-03-06'\n", "from 2031-03-06"), [])
        self.assertEqual({value for _, value in found("x = r['date'] >= '2031-03-06'\n")}, {"2031", "03", "06"})
        self.assertEqual(found("x = r['ret_20d'] + r['q4'] + f'{y:.4f}' + 'utf-8' + 'cp1252'\n"), [])

    def test_a_description_in_words_states_no_number_but_nothing_is_refused(self):
        self.assertEqual(found("x = share * 100\n", "as a percentage"), [("number_not_in_description", 100)])
        self.assertEqual(found("x = d.month == 6 and d.day == 3\n", "on 3 June"), [("number_not_in_description", 6)])

    def test_comments_and_docstrings_are_not_read(self):
        self.assertEqual(found('"""Cut at 1100."""\n# 1200\nx = 1\n'), [])


class WordsAndOutsideTests(unittest.TestCase):
    def test_a_word_the_data_is_compared_with(self):
        code = "x = [r for r in rows if r['underlying'] == 'ZEPH' or r['u'] in ('QUOR', 'ZEPH') or r['s'].startswith('W')]\n"
        self.assertEqual(found(code, ""), [("word_not_in_description", "ZEPH"), ("word_not_in_description", "QUOR"),
                                           ("word_not_in_description", "ZEPH"), ("word_not_in_description", "W")])
        self.assertEqual(found(code, "Only zeph and QUOR rows whose series starts with W."), [])

    def test_reading_from_outside_the_inputs(self):
        self.assertEqual({value for _, value in found(
            "import os\nx = open('limit.txt').read()\ny = sys.argv[0]\nz = __file__\n")},
            {"os", "open", "sys.argv", "__file__"})
        self.assertEqual(found(HEAD + "values = {}\n" + TAIL), [])


class NoFalseAlarmsTests(unittest.TestCase):
    def test_the_fixture_scripts_and_the_chat_wrapper(self):
        for name in ("dte_primary.py", "dte_offbyone.py", "dte_verifier.py"):
            for description in (COUNT_DEFINITION, DTE_DEFINITION):
                with self.subTest(name=name, description=description[:20]):
                    self.assertEqual(found((FIXTURES / name).read_bytes(), description), [])
        self.assertEqual(found(calc_programs.wrap("def compute(inputs):\n    return {}\n")), [])

    def test_text_that_is_not_python_gives_nothing(self):
        self.assertEqual(unstated("def (:", ""), [])


class NotesOnTheClaimTests(ClaimTestCase):
    def record(self, claim_id, script, description):
        self.ready_dataset()
        read = self.training_read()
        return receipts.record_computed(self.state, claim_id, script=script,
                                        inputs={"contracts": {"read_id": read["read_id"]}}, definition=description)

    def test_an_unstated_cut_off_is_recorded_with_a_note_at_its_line_as_written(self):
        with calc_programs.stored(self.state, CHAT_CUTOFF) as script:
            made = self.record("mean_dte", script, DTE_DEFINITION)
        self.assertEqual(made["value"], 25.5)
        written = next(number for number, text in enumerate(CHAT_CUTOFF.splitlines(), 1) if "1100" in text)
        notes = receipts.standing(self.state, "mean_dte")["notes"]
        self.assertEqual([(item["note"], item["calculation"], item["line"], item["value"]) for item in notes],
                         [("number_not_in_description", "first", written, 1100)])
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recorded")

    def test_a_note_on_the_second_calculation_and_no_refusal(self):
        with calc_programs.stored(self.state, CHAT_CUTOFF) as script:
            self.record("mean_dte", script, CUTOFF_DEFINITION)
        self.assertEqual(receipts.standing(self.state, "mean_dte")["notes"], [])
        issued = recompute.packet(self.state, ["mean_dte"])
        other = CHAT_CUTOFF.replace("<= 1100", "<= 1200").replace("last", "latest")
        with calc_programs.stored(self.state, other) as script:
            result = recompute.submit(self.state, issued["packet_id"], "mean_dte", script, submitted_by="helper",
                                      channel="chat")
        self.assertEqual(result["outcome"], "agreed")
        notes = receipts.standing(self.state, "mean_dte")["notes"]
        self.assertIn(("number_not_in_description", "second", 1200),
                      [(item["note"], item.get("calculation"), item.get("value")) for item in notes])

    def test_the_script_is_never_run_by_the_check(self):
        with patch.object(receipts.subprocess, "Popen") as popen:
            unstated(CHAT_CUTOFF, "")
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()

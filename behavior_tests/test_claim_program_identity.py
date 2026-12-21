"""The form of a calculation (kit/program_identity.py): names, comments, layout, docstrings
and the result label are left out; anything that can change a value is kept. It only feeds
notes, so it must not merge different arithmetic and need not see through every disguise."""
import unittest

from kit import calc_programs, program_identity

FIRST = '''
def compute(inputs):
    """Distinct contracts."""
    rows = inputs["contracts"]   # the rows
    return {"contract_count": len({row["contract_id"] for row in rows})}
'''
RENAMED = '''
def compute(inputs):
    data = inputs["contracts"]
    return {"how_many": len({item["contract_id"] for item in data})}
'''


class FormTests(unittest.TestCase):
    def test_names_comments_docstrings_and_the_result_label_are_left_out(self):
        self.assertEqual(program_identity.form(FIRST, "contract_count"), program_identity.form(RENAMED, "how_many"))

    def test_the_label_counts_when_it_is_not_given(self):
        self.assertNotEqual(program_identity.form(FIRST), program_identity.form(RENAMED))

    def test_different_arithmetic_has_a_different_form(self):
        for other in (FIRST.replace("len(", "sum("), FIRST.replace("contract_id", "date"),
                      FIRST.replace('len({row["contract_id"] for row in rows})', 'len(rows) - 1')):
            self.assertNotEqual(program_identity.form(other, "contract_count"),
                                program_identity.form(FIRST, "contract_count"))

    def test_text_and_bytes_agree_and_the_chat_wrapper_is_python(self):
        self.assertEqual(program_identity.form(FIRST), program_identity.form(FIRST.encode("utf-8")))
        self.assertIsNotNone(program_identity.form(calc_programs.wrap(FIRST)))

    def test_text_that_is_not_python_has_no_form(self):
        for text in ("def (:", b"\xff\xfe", "1 +" * 1, "(" * 500 + ")" * 500):
            self.assertIsNone(program_identity.form(text))


if __name__ == "__main__":
    unittest.main()

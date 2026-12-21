"""Constants a calculation script uses that its definition does not state (kit/script_constants.py).

Every script and definition here is invented. The tests assert on the returned data
(kind, literal as written, value, line), never on wording.
"""
import pathlib
import sys
from tempfile import TemporaryDirectory
import time
import unittest

# Find claim_fixtures under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = str(pathlib.Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from unittest.mock import patch

from claim_fixtures import COUNT_DEFINITION, DTE_DEFINITION, FIXTURES, ClaimTestCase
from kit import calc_programs, receipts, recompute
from kit.refusals import Refused
from kit.script_constants import KINDS, TRIVIAL, unstated_constants


def found(code, definition=""):
    """(kind, value) pairs reported for a script."""
    return [(item["kind"], item["value"]) for item in unstated_constants(code, definition)]


def literals(code, definition=""):
    return [item["literal"] for item in unstated_constants(code, definition)]


CUTOFF_DEFINITION = DTE_DEFINITION + " Contracts more than 1,100 days from expiry are left out."


class TheReportedGap(unittest.TestCase):
    """The audited page: a cut-off in the script that the definition never mentions."""

    def cutoff_script(self):
        from test_claim_known_gaps import CUTOFF_SCRIPT
        return CUTOFF_SCRIPT

    def test_the_cut_off_is_reported_with_its_line_and_literal(self):
        script = self.cutoff_script()
        result = unstated_constants(script, DTE_DEFINITION)
        line = next(number for number, text in enumerate(script.splitlines(), 1) if "<= 1100" in text)
        self.assertEqual(result, [{"line": line, "column": script.splitlines()[line - 1].index("1100") + 1,
                                   "kind": "number", "literal": "1100", "value": "1100"}])

    def test_stating_the_cut_off_in_the_definition_clears_it(self):
        self.assertEqual(unstated_constants(self.cutoff_script(), CUTOFF_DEFINITION), [])

    def test_the_clean_fixture_scripts_need_nothing_stated(self):
        for name in ("dte_primary.py", "dte_offbyone.py", "dte_verifier.py"):
            code = (FIXTURES / name).read_text(encoding="utf-8")
            for definition in (COUNT_DEFINITION, DTE_DEFINITION):
                with self.subTest(script=name, definition=definition[:20]):
                    self.assertEqual(unstated_constants(code, definition), [])

    def test_the_chat_program_wrapper_needs_nothing_stated(self):
        from test_claim_programs import HONEST
        self.assertEqual(found(calc_programs.wrap("def compute(inputs):\n    return {}\n").decode()), [])
        for name, (code, _) in HONEST.items():
            with self.subTest(program=name):
                expected = [("number", "4")] if name == "counter_ratio" else []  # round(..., 4)
                self.assertEqual(found(calc_programs.wrap(code).decode()), expected)

    def test_a_hard_coded_result_must_be_stated_which_the_value_rule_forbids(self):
        self.assertEqual(found('import json, sys\njson.dump({"values": {"mean_dte": 25.5}}, open(sys.argv[2], "w"))\n',
                               DTE_DEFINITION), [("number", "25.5")])


class TrivialNumbers(unittest.TestCase):
    def test_the_declared_list(self):
        self.assertEqual(TRIVIAL, frozenset({0, 1, 2}))

    def test_trivial_numbers_in_any_form_pass(self):
        for code in ("x = 0", "x = 1", "x = 2", "x = -1", "x = rows[-2]", "x = 1.0 + 0.0", "x = True",
                     "x = y[0]", "x = sys.argv[1]", "x = n // 2", "x = v ** 2", "x = float('inf')",
                     "import math\nx = math.inf", "x = 1e999"):
            with self.subTest(code=code):
                self.assertEqual(found(code), [])

    def test_every_other_number_is_a_constant(self):
        for code, value in (("x = 3", "3"), ("x = 100", "100"), ("x = 0.5", "0.5"), ("x = -3", "-3"),
                            ("x = 2.5", "2.5"), ("x = 0x44C", "1100"), ("x = 1_100", "1100")):
            with self.subTest(code=code):
                self.assertEqual(found(code), [("number", value)])


class WhatCountsAsAConstant(unittest.TestCase):
    def test_a_literal_anywhere_in_the_script(self):
        cases = {
            "comparison": "days = [d for d in days if d <= 1100]",
            "default argument": "def keep(d, limit=1100):\n    return d <= limit",
            "slice": "head = rows[:1100]",
            "index": "cell = row[1100]",
            "range": "for i in range(1100):\n    pass",
            "keyword argument": "from datetime import timedelta\nspan = timedelta(days=1100)",
            "lambda": "keep = lambda d: d <= 1100",
            "nested helper": "def outer():\n    def inner(d):\n        return d <= 1100\n    return inner",
            "class body": "class Limits:\n    DAYS = 1100",
            "match pattern": "match x:\n    case 1100:\n        pass",
            "module constant": "LIMIT = 1100",
        }
        for name, code in cases.items():
            with self.subTest(context=name):
                self.assertEqual(found(code), [("number", "1100")])
                self.assertEqual(found(code, "at most 1100 days"), [])

    def test_a_negative_literal_is_reported_as_written_and_stated_by_its_size(self):
        self.assertEqual(unstated_constants("x = -1100", "")[0]["literal"], "-1100")
        self.assertEqual(found("x = -1100"), [("number", "-1100")])
        self.assertEqual(found("x = -1100", "a shift of 1100 days back"), [])

    def test_rounding_inside_the_script_is_a_constant(self):
        self.assertEqual(found("x = round(y, 4)"), [("number", "4")])
        self.assertEqual(found("x = round(y, 4)", "rounded to 4 decimal places"), [])

    def test_date_pieces_are_constants(self):
        code = "from datetime import date\nstart = date(2017, 1, 3)"
        self.assertEqual(found(code), [("number", "2017"), ("number", "3")])
        self.assertEqual(found(code, "trades from 2017-01-03 on"), [])

    def test_numeric_text_given_to_a_number_type_is_a_constant(self):
        for code, value in (('x = int("1100")', "1100"), ('x = float("1100.5")', "1100.5"),
                            ('from decimal import Decimal\nx = Decimal("0.05")', "0.05"),
                            ('from fractions import Fraction\nx = Fraction(1, 3)', "1/3")):
            with self.subTest(code=code):
                self.assertEqual(found(code), [("number", value)])

    def test_digits_in_text_are_constants(self):
        self.assertEqual(found('start = "2017-01-03"'), [("string_digits", "2017"), ("string_digits", "3")])
        self.assertEqual(found('start = "2017-01-03"', "from 3 January 2017"), [])
        self.assertEqual(found('note = b"1100"'), [("string_digits", "1100")])
        self.assertEqual(found('raise SystemExit("expected 7 columns")'), [("string_digits", "7")])

    def test_a_column_or_key_that_is_only_a_number_is_a_constant(self):
        self.assertEqual(found('v = row["2031"]'), [("string_digits", "2031")])
        self.assertEqual(found('v = {"2031": 1}'), [("string_digits", "2031")])

    def test_digits_that_are_part_of_a_word_are_names(self):
        for code in ('v = row["ret_20d"]', 'v = row["q4"]', 'v = {"col3": 1}', 's = "%.2f" % x',
                     's = f"{x:.2f}"', 'open(sys.argv[1], encoding="utf-8")',
                     'data.decode("iso-8859-1")', 'data.decode("cp1252")'):
            with self.subTest(code=code):
                self.assertEqual(found(code), [])

    def test_a_number_that_is_also_an_encoding_alias_is_still_a_number(self):
        self.assertEqual(found('x = int("1252")'), [("number", "1252")])

    def test_docstrings_and_comments_are_not_constants(self):
        code = '"""Keeps 1100 days."""\n# cut at 1100\ndef f():\n    """Also 1100."""\n    return 0\n'
        self.assertEqual(found(code), [])

    def test_named_numeric_constants(self):
        self.assertEqual(found("import math\nx = math.pi * r"), [("named_constant", "pi")])
        self.assertEqual(found("import math\nx = math.pi * r", "pi times the radius"), [])
        self.assertEqual(found("from math import pi as p\nx = p"), [("named_constant", "pi")])
        self.assertEqual(found("import numpy as np\nx = np.e"), [("named_constant", "e")])
        self.assertEqual(found("import math\nx = math.e", "e.g. growth"), [("named_constant", "e")])
        self.assertEqual(found("import sys\nx = sys.maxsize"), [("named_constant", "maxsize")])


class HowTheDefinitionStatesANumber(unittest.TestCase):
    def test_one_rule_for_grouping_and_decimals(self):
        for definition in ("1100", "1,100", "1100.0", "1,100.00", "&#49;100", "(1100)", "-1100"):
            with self.subTest(definition=definition):
                self.assertEqual(found("x = 1100", definition), [])

    def test_equality_is_exact(self):
        for code, definition in (("x = 1100", "11,00"), ("x = 1100", "110"), ("x = 2012", "12"),
                                 ("x = 0.05", "0.5"), ("x = 0.05", "5%"), ("x = 0.05", "10.055"),
                                 ("x = 1100", "eleven hundred"), ("x = 1100", "1.1e3")):
            with self.subTest(code=code, definition=definition):
                self.assertEqual(len(found(code, definition)), 1)

    def test_trailing_zeros_and_dotted_dates(self):
        self.assertEqual(found("x = 0.05", "0.050"), [])
        self.assertEqual(found("x = 0.1", "0.1"), [])
        self.assertEqual(found("x = 2017", "2017.01.03"), [])
        self.assertEqual(found("x = 1200", "either 1100,1200"), [])


class Evasions(unittest.TestCase):
    """Ways to build a constant without writing it. Each is reported or is a kept limit."""

    def test_arithmetic_composition_is_folded_to_its_result(self):
        for code in ("x = 11 * 100", "x = 1000 + 100", "x = 2200 // 2", "x = 1100.0 * 1"):
            with self.subTest(code=code):
                self.assertEqual(found(code), [("number", "1100") if "." not in code else ("number", "1100.0")])
                self.assertEqual(literals(code), [code[4:]])
                self.assertEqual(found(code, "1100"), [])

    def test_the_result_must_be_stated_not_only_the_parts(self):
        self.assertEqual(found("x = 11 * 100", "11 times 100"), [("number", "1100")])

    def test_numbers_assembled_from_trivial_ones(self):
        for code, value in (("x = (1 + 1) ** 10", "1024"), ("x = 1 << 10", "1024"), ("x = 2 * 2 * 2", "8"),
                            ("x = True + True + True", "3"), ("x = sum([1, 1, 1])", "3"),
                            ("x = len([0, 0, 0, 0])", "4"), ("x = ~-4", "3")):
            with self.subTest(code=code):
                self.assertEqual(found(code), [("number", value)])

    def test_numbers_assembled_from_text(self):
        for code in ('x = int("11" + "00")', 'x = int("1" + "1" + "0" + "0")', 'x = int("".join(["11", "00"]))',
                     'x = int("x1100"[1:])', 'x = int("1100x".rstrip("x"))', 'x = int(chr(49) * 2 + "00")',
                     'x = int("0x44c", 0)', 'x = int("44c", 16)', 'x = int("\u0661\u0661\u0660\u0660")',
                     'x = float(f"{11}{0}0")'):
            with self.subTest(code=code):
                self.assertEqual([value for _, value in found(code)], ["1100" if "float" not in code else "1100.0"])

    def test_length_and_character_codes(self):
        self.assertEqual(found('x = len("x" * 1100)'), [("number", "1100")])
        self.assertEqual(found('x = len("xxxxxxxxxxx")'), [("number", "11")])
        self.assertEqual(found('x = ord("L")'), [("number", "76")])

    def test_a_folded_string_with_digits_is_reported_once_as_a_whole(self):
        self.assertEqual(unstated_constants('s = "1" + "1" + "0" + "0"', ""),
                         [{"line": 1, "column": 5, "kind": "string_digits", "literal": '"1" + "1" + "0" + "0"',
                           "value": "1100"}])

    def test_values_read_from_outside_the_inputs(self):
        cases = {'x = open("cutoff.txt").read()': "path",
                 'import pathlib\nx = pathlib.Path("cutoff.txt").read_text()': "path",
                 "import sys\nx = open(sys.argv[0]).read()": "sys.argv",
                 "from sys import argv\nx = open(argv[0]).read()": "sys.argv",
                 "import sys\nx = sys.argv[1:]": "sys.argv",
                 "import sys, pathlib\nx = pathlib.Path(sys.argv[1]).parent": "parent",
                 "x = open(__file__).read()": "__file__",
                 "import os\nx = os.environ['LIMIT']": "environ",
                 "from os import getenv": "getenv",
                 "import urllib.request": "urllib.request",
                 "import subprocess": "subprocess"}
        for code, value in cases.items():
            with self.subTest(code=code):
                self.assertIn(("outside_source", value), found(code))

    def test_the_two_request_paths_are_not_outside(self):
        code = ("import json, sys\nwith open(sys.argv[1]) as f:\n    rows = json.load(f)\n"
                "with open(sys.argv[2], 'w') as f:\n    json.dump({}, f)\n")
        self.assertEqual(found(code), [])

    def test_code_that_rebuilds_values_at_run_time(self):
        for code, value in (('x = eval(y)', "eval"), ('x = getattr(m, "pi")', "getattr"), ("x = __doc__", "__doc__"),
                            ("x = f.__defaults__", "__defaults__"), ("import base64", "base64"),
                            ("import inspect", "inspect"), ("from pickle import loads", "pickle")):
            with self.subTest(code=code):
                self.assertIn(("dynamic", value), found(code))

    def test_the_main_guard_is_not_dynamic(self):
        self.assertEqual(found('if __name__ == "__main__":\n    pass\n'), [])

    def test_a_default_for_a_missing_request_field_is_a_constant(self):
        self.assertEqual(found('limit = request.get("limit", 1100)'), [("number", "1100")])

    def test_values_derived_from_the_data_are_not_constants(self):
        for code in ('limit = request["limit"]', "limit = max(len(r) for r in rows)"):
            with self.subTest(code=code):
                self.assertEqual(found(code), [])

    def test_standard_functions_of_constants_are_worked_out(self):
        for code, value in (("import statistics\nx = statistics.mean([1, 2])", "1.5"),
                            ("from datetime import date\nx = date(2, 2, 2).toordinal()", "398"),
                            ("import string\nx = int(string.digits[1:])", "123456789")):
            with self.subTest(code=code):
                self.assertIn(("number", value), found(code))

    def test_time_and_randomness_are_not_checkable(self):
        for code in ("import time\nx = time.time()", "import random\nx = random.random()"):
            with self.subTest(code=code):
                self.assertEqual([kind for kind, _ in found(code)], ["dynamic"])


HEAD = '''import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]
'''
TAIL = '''
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)
'''


def program(body):
    """A script that reads the contracts, runs ``body`` and writes ``values``."""
    return HEAD + body + TAIL


class ValuesThatDoNotComeFromTheData(unittest.TestCase):
    """A value that is not read from the data is worked out through names, loops and functions."""

    def test_a_code_number_held_in_a_variable(self):
        code = program('mark = "\\u04d2"\nvalues = {"contract_count": ord(mark) + 0 * len(rows)}\n')
        self.assertEqual(found(code, COUNT_DEFINITION), [("number", "1234")])
        self.assertEqual(found(code, COUNT_DEFINITION + " Each count is 1234."), [])

    def test_a_window_built_from_a_variable(self):
        code = program('n = 2\nwindow = n * n * n\nkept = rows[-window:]\n'
                       'values = {"contract_count": len({row["contract_id"] for row in kept})}\n')
        self.assertIn(("number", "8"), found(code, COUNT_DEFINITION))
        self.assertEqual(found(code, COUNT_DEFINITION + " Only the last 8 rows count."), [])

    def test_names_are_followed_through_every_kind_of_assignment(self):
        cases = {"k = 3\nk *= 7\nkept = rows[:k]\n": "21",
                 "def width():\n    return 5 * 5\nkept = rows[-width():]\n": "25",
                 "def last(n):\n    def keep(r):\n        return r[-n:]\n    return keep\nkept = last(9)(rows)\n": "9",
                 "settings = {'w': 4}\nkept = rows[:settings['w']]\n": "4",
                 "class Settings:\n    w = 6\nkept = rows[:Settings.w]\n": "6",
                 "k = 0\nfor letter in 'abcdefghij':\n    k += 1\nkept = rows[:k]\n": "10",
                 "k = 1\nwhile k < 50:\n    k = k * 3\nkept = rows[:k]\n": "81",
                 "a, b = 3, 4\nkept = rows[:a * b]\n": "12",
                 "try:\n    k = int('x')\nexcept ValueError:\n    k = 1234\nkept = rows[:k]\n": "1234",
                 "kept = rows[:sum({7, 9})]\n": "16",
                 "kept = rows[:(k := 3 * 5)]\n": "15"}
        for body, value in cases.items():
            with self.subTest(body=body):
                code = program(body + 'values = {"contract_count": len(kept)}\n')
                self.assertIn(("number", value), found(code, COUNT_DEFINITION))

    def test_a_value_that_cannot_be_worked_out_is_not_checkable(self):
        cases = ("import time\nkept = rows[:int(time.time()) % 3]\n",
                 "import random\nkept = rows[:random.randint(0, 1)]\n",
                 "kept = rows[:hash('a') % 2]\n",
                 "kept = rows[:len(open(sys.argv[2]).read())]\n",
                 "import string\nkept = rows[:len(string.Formatter().parse(''))]\n")
        for body in cases:
            with self.subTest(body=body):
                code = program(body + 'values = {"contract_count": len(kept)}\n')
                self.assertIn("dynamic", [kind for kind, _ in found(code, COUNT_DEFINITION)])

    def test_a_value_made_inside_a_function_from_its_arguments(self):
        code = program("def window(n):\n    return rows[-(n * n * n):]\n"
                       'values = {"contract_count": len(window(2))}\n')
        self.assertIn(("number", "-8"), found(code, COUNT_DEFINITION))

    def test_what_analysis_does_not_follow_is_not_checkable(self):
        cases = ("k = 0\ndef setk():\n    global k\n    k = 9 * 9\nsetk()\nkept = rows[:k]\n",
                 "def swap(f):\n    return len\n@swap\ndef g(r):\n    return 0\nkept = rows[:g('abcd')]\n",
                 "text = ''.join({'1', '2', '3'})\nkept = rows[:int(text)]\n")
        for body in cases:
            with self.subTest(body=body):
                code = program(body + 'values = {"contract_count": len(kept)}\n')
                self.assertIn("dynamic", [kind for kind, _ in found(code, COUNT_DEFINITION)])

    def test_an_identity_test_is_not_guessed(self):
        code = program("box = []\nk = 2 if box is box else 3\nkept = rows[:k * k * k]\n"
                       'values = {"contract_count": len(kept)}\n')
        reported = found(code, COUNT_DEFINITION)
        self.assertIn(("number", "8"), reported)
        self.assertIn(("number", "27"), reported)

    def test_a_list_changed_by_an_unknown_call_is_not_trusted(self):
        code = program("box = [1]\nbox.append(9)\nkept = rows[:sum(box)]\n"
                       'values = {"contract_count": len(kept)}\n')
        self.assertTrue(found(code, COUNT_DEFINITION))

    def test_a_counter_over_the_rows_is_data(self):
        code = program("count = 0\nfor row in rows:\n    if row['contract_id']:\n        count += 1\n"
                       'values = {"contract_count": count}\n')
        self.assertEqual(found(code, COUNT_DEFINITION), [])

    def test_a_value_that_raises_never_reaches_the_result(self):
        code = "def compute(inputs):\n    return {'broken': 1 / 0}\n"
        self.assertEqual(found(calc_programs.wrap(code).decode(), "A refused calculation."), [])


class TextComparedWithTheData(unittest.TestCase):
    """Text the data is tested against must be a word of the definition."""

    def test_a_filter_on_a_word_the_definition_never_states(self):
        code = program('kept = [row for row in rows if row["underlying"] == "ZEPH"]\n'
                       'values = {"contract_count": len({row["contract_id"] for row in kept})}\n')
        self.assertEqual(found(code, COUNT_DEFINITION), [("compared_text", "ZEPH")])
        item = unstated_constants(code, COUNT_DEFINITION)[0]
        self.assertEqual((item["line"], item["literal"]), (6, '"ZEPH"'))

    def test_the_word_is_stated_whole_and_in_any_case(self):
        code = program('kept = [row for row in rows if row["underlying"] == "ZEPH"]\n'
                       'values = {"contract_count": len(kept)}\n')
        self.assertEqual(found(code, "Number of zeph contracts."), [])
        self.assertEqual(found(code, "Number of ZEPH contracts."), [])
        self.assertEqual(found(code, "Number of ZEPHYR contracts."), [("compared_text", "ZEPH")])
        self.assertEqual(found(code, "Number of ZEPH_A contracts."), [("compared_text", "ZEPH")])

    def test_every_way_of_comparing_text(self):
        tests = ('row["underlying"] != "QUUX"', '"QUUX" in row["underlying"]', 'row["underlying"] in ("QUUX", "ZEPH")',
                 'row["underlying"].startswith("QUUX")', 'row["underlying"].endswith("QUUX")',
                 '{"QUUX": True}.get(row["underlying"])', 're.match("QUUX", row["underlying"])',
                 're.compile("QUUX").search(row["underlying"])', 'row["underlying"].lower() == "quux"',
                 'row["underlying"] >= "QUUX"', 'row["underlying"] == mark')
        for test in tests:
            with self.subTest(test=test):
                code = program(f'import re\nmark = "QU" + "UX"\nkept = [row for row in rows if {test}]\n'
                               'values = {"contract_count": len(kept)}\n')
                self.assertIn("compared_text", [kind for kind, _ in found(code, "Number of ZEPH contracts.")])

    def test_a_match_statement(self):
        code = program('count = 0\nfor row in rows:\n    match row["underlying"]:\n        case "QUUX":\n'
                       '            count += 1\nvalues = {"contract_count": count}\n')
        self.assertEqual(found(code, COUNT_DEFINITION), [("compared_text", "QUUX")])

    def test_column_names_and_text_without_letters_are_not_compared_text(self):
        code = program('kept = [row for row in rows if row.get("contract_id", "") != "" and row["side"] != " "]\n'
                       'values = {"contract_count": len({row["contract_id"] for row in kept})}\n')
        self.assertEqual(found(code, COUNT_DEFINITION), [])


def _mcp_programs():
    """The honest chat programs of tests/test_receipts_mcp.py, read without importing it."""
    import ast
    source = (pathlib.Path(__file__).resolve().parent.parent / "tests" / "test_receipts_mcp.py").read_text(
        encoding="utf-8")
    programs = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id in (
                "PRIMARY", "SECOND", "OFF_BY_ONE"):
            programs[node.targets[0].id] = ast.literal_eval(node.value)
    return programs


class NoFalseAlarms(unittest.TestCase):
    """Honest calculations need nothing stated beyond what their definitions say."""

    def test_the_fixture_scripts(self):
        for name in ("dte_primary.py", "dte_offbyone.py", "dte_verifier.py"):
            for definition in (COUNT_DEFINITION, DTE_DEFINITION):
                with self.subTest(name=name, definition=definition[:20]):
                    self.assertEqual(found((FIXTURES / name).read_bytes(), definition), [])

    def test_the_chat_programs(self):
        programs = _mcp_programs()
        self.assertEqual(set(programs), {"PRIMARY", "SECOND", "OFF_BY_ONE"})
        programs["RENAMED"] = programs["PRIMARY"].replace("last", "latest_seen").replace("days = ", "spans = ")
        for name, code in programs.items():
            for definition in (COUNT_DEFINITION, DTE_DEFINITION):
                with self.subTest(name=name, definition=definition[:20]):
                    self.assertEqual(found(calc_programs.wrap(code).decode(), definition), [])

    def test_the_honest_programs(self):
        from test_claim_programs import HONEST
        for name, (code, _) in HONEST.items():
            with self.subTest(name=name):
                expected = [("number", "4")] if name == "counter_ratio" else []
                self.assertEqual(found(calc_programs.wrap(code).decode(), ""), expected)

    def test_an_honest_count(self):
        code = program('values = {"contract_count": len({row["contract_id"] for row in rows})}\n')
        self.assertEqual(found(code, COUNT_DEFINITION), [])
        self.assertEqual(found(code.replace("\nvalues = ", "\nspare = 0\nvalues = "), COUNT_DEFINITION), [])


class Safety(unittest.TestCase):
    def test_the_script_is_never_run(self):
        with TemporaryDirectory() as folder:
            marker = pathlib.Path(folder) / "ran.txt"
            code = f"open({str(marker)!r}, 'w').write('ran')\nraise SystemExit(5)\n"
            result = unstated_constants(code, "")
            self.assertFalse(marker.exists())
            self.assertIn(("number", "5"), [(item["kind"], item["value"]) for item in result])

    def test_huge_expressions_are_not_evaluated(self):
        start = time.monotonic()
        for code in ("x = 2 ** 10 ** 10", 'x = "x" * 10 ** 9', "x = (1 << 4000) ** 4000",
                     'x = int("9" * 100000)', "x = 9 ** 9 ** 9", "import math\nx = math.factorial(10 ** 6)"):
            with self.subTest(code=code):
                self.assertTrue(unstated_constants(code, ""))
        self.assertLess(time.monotonic() - start, 5)

    def test_a_failed_fold_still_checks_the_parts(self):
        self.assertEqual(found("x = 1100 / 0"), [("number", "1100")])
        self.assertIn(("number", "10000000000"), found("x = 2 ** 10 ** 10"))
        self.assertIn(("dynamic", "2 ** 10 ** 10"), found("x = 2 ** 10 ** 10"))

    def test_pure_and_deterministic(self):
        from test_claim_known_gaps import CUTOFF_SCRIPT
        first = unstated_constants(CUTOFF_SCRIPT, DTE_DEFINITION)
        self.assertEqual(unstated_constants(CUTOFF_SCRIPT, DTE_DEFINITION), first)
        self.assertEqual(unstated_constants(CUTOFF_SCRIPT.encode("utf-8"), DTE_DEFINITION), first)


class Shape(unittest.TestCase):
    def test_return_shape(self):
        result = unstated_constants("a = 1\nb = [7, 'w 2031', 3.5]\n", "")
        self.assertEqual([(item["line"], item["column"], item["kind"], item["literal"], item["value"])
                          for item in result],
                         [(2, 6, "number", "7", "7"), (2, 9, "string_digits", "'w 2031'", "2031"),
                          (2, 19, "number", "3.5", "3.5")])
        for item in result:
            self.assertEqual(set(item), {"line", "column", "kind", "literal", "value"})
            self.assertIn(item["kind"], KINDS)

    def test_columns_count_characters(self):
        self.assertEqual(unstated_constants("s = 'é'; x = 7\n", "")[0]["column"], 14)

    def test_bytes_with_an_encoding_line(self):
        code = "# -*- coding: latin-1 -*-\ns = '\xe9'\nx = 7\n".encode("latin-1")
        self.assertEqual(found(code), [("number", "7")])

    def test_not_python(self):
        for code in ("def (:\n", "x = " + "y + " * 5000 + "1"):
            with self.subTest(code=code[:10]):
                with self.assertRaises(ValueError):
                    unstated_constants(code, "")

    def test_bad_arguments(self):
        with self.assertRaises(TypeError):
            unstated_constants(None, "")
        with self.assertRaises(TypeError):
            unstated_constants("x = 1", None)


# ------------------------------------------------------------------ the rule wired into the gates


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
CHAT_VERIFIER = """\
from datetime import date


def compute(inputs):
    latest, ends = {}, {}
    for row in inputs["contracts"]:
        day = date.fromisoformat(row["date"]).toordinal()
        latest[row["contract_id"]] = max(latest.get(row["contract_id"], day), day)
        ends[row["contract_id"]] = date.fromisoformat(row["expiry"]).toordinal()
    spans = [ends[c] - latest[c] for c in latest if ends[c] - latest[c] <= LIMIT]
    return {"mean_dte": sum(spans) / len(spans)}
"""


class WiredIntoTheGates(ClaimTestCase):
    def write(self, name, text):
        path = self.work / name
        path.write_text(text, encoding="utf-8", newline="\n")
        return path

    def cutoff(self):
        from test_claim_known_gaps import CUTOFF_SCRIPT
        return self.write("dte_cutoff.py", CUTOFF_SCRIPT)

    def record(self, claim_id, script, definition, **options):
        if not hasattr(self, "read"):
            self.ready_dataset()
            self.read = self.training_read()
        return receipts.record_computed(self.state, claim_id, script=script,
                                        inputs={"contracts": {"read_id": self.read["read_id"]}},
                                        definition=definition, **options)

    def test_a_refused_script_never_runs(self):
        script = self.cutoff()
        with patch.object(receipts.subprocess, "Popen") as popen, self.assertRaises(Refused) as caught:
            self.record("mean_dte", script, DTE_DEFINITION)
        popen.assert_not_called()
        self.assertEqual(caught.exception.reason, "unstated_constant")
        self.assertEqual(caught.exception.subject, "mean_dte")
        item, = caught.exception.findings
        self.assertEqual((item["reason"], item["subject"], item["literal"], item["value"]),
                         ("unstated_constant", "mean_dte", "1100", "1100"))
        self.assertEqual(item["line"], 19)
        self.assertEqual(receipts.claims(self.state), [])

    def test_a_stated_cut_off_is_recorded(self):
        made = self.record("mean_dte", self.cutoff(), CUTOFF_DEFINITION)
        self.assertEqual(made["value"], 25.5)

    def test_code_that_builds_values_at_run_time_is_not_checkable(self):
        script = self.write("reflect.py", "import json, sys, math\n"
                            "rows = json.load(open(sys.argv[1]))['inputs']['contracts']\n"
                            "scale = getattr(math, 'floor')(len(rows))\n"
                            "json.dump({'values': {'n': scale}}, open(sys.argv[2], 'w'))\n")
        with self.assertRaises(Refused) as caught:
            self.record("n", script, COUNT_DEFINITION)
        self.assertEqual(caught.exception.reason, "script_not_checkable")
        self.assertEqual({item["reason"] for item in caught.exception.findings}, {"script_not_checkable"})

    def test_the_most_serious_reason_leads_and_every_item_is_listed(self):
        script = self.write("mixed.py", "import json, sys\n"
                            "rows = json.load(open(sys.argv[1]))['inputs']['contracts'][:250]\n"
                            "extra = open('limit.txt').read()\n"
                            "json.dump({'values': {'n': len(rows)}}, open(sys.argv[2], 'w'))\n")
        with self.assertRaises(Refused) as caught:
            self.record("n", script, COUNT_DEFINITION)
        self.assertEqual(caught.exception.reason, "input_not_gated")
        self.assertEqual([(item["line"], item["reason"], item["value"]) for item in caught.exception.findings],
                         [(2, "unstated_constant", "250"), (3, "input_not_gated", "path")])

    def test_a_script_too_nested_to_check_fails(self):
        script = self.write("nested.py", "x = " + "-" * 3000 + "1\n")
        with patch.object(receipts.subprocess, "Popen") as popen, self.assertRaises(Refused) as caught:
            self.record("n", script, COUNT_DEFINITION)
        popen.assert_not_called()
        self.assertEqual(caught.exception.reason, "script_failed")

    def test_chat_program_lines_are_counted_as_written(self):
        self.ready_dataset()
        self.read = self.training_read()
        with calc_programs.stored(self.state, CHAT_CUTOFF) as script:
            with self.assertRaises(Refused) as caught:
                self.record("mean_dte", script, DTE_DEFINITION)
        written = next(number for number, text in enumerate(CHAT_CUTOFF.splitlines(), 1) if "1100" in text)
        self.assertEqual([(item["line"], item["value"]) for item in caught.exception.findings], [(written, "1100")])
        with calc_programs.stored(self.state, CHAT_CUTOFF) as script:
            self.assertEqual(self.record("mean_dte", script, CUTOFF_DEFINITION)["value"], 25.5)

    def test_the_verifier_is_held_to_the_same_definition_and_a_refusal_is_not_an_attempt(self):
        self.record("mean_dte", self.cutoff(), CUTOFF_DEFINITION)
        issued = recompute.packet(self.state, ["mean_dte"])
        hidden = self.write("hidden_limit.py", calc_programs.wrap(CHAT_VERIFIER.replace("LIMIT", "1200")).decode())
        with patch.object(receipts.subprocess, "Popen") as popen, self.assertRaises(Refused) as caught:
            recompute.submit(self.state, issued["packet_id"], "mean_dte", hidden, submitted_by="Second analyst")
        popen.assert_not_called()
        self.assertEqual(caught.exception.reason, "unstated_constant")
        self.assertEqual([item["value"] for item in caught.exception.findings], ["1200"])
        self.assertEqual(recompute.status(self.state, "mean_dte")["attempts"], [])
        stated = self.write("stated_limit.py", calc_programs.wrap(CHAT_VERIFIER.replace("LIMIT", "1100")).decode())
        result = recompute.submit(self.state, issued["packet_id"], "mean_dte", stated, submitted_by="Second analyst")
        self.assertEqual((result["attempt"], result["outcome"]), (1, "agreed"))

    def test_a_claim_recorded_before_the_rule_is_reported_but_still_regenerates(self):
        script = self.cutoff()
        with patch.object(receipts, "refuse_unstated_constants", lambda *args, **kwargs: None):
            self.record("mean_dte", script, DTE_DEFINITION, decimals=1)
        regenerated = receipts.regenerate(self.state, "mean_dte")
        self.assertTrue(regenerated["identical"])
        self.assertEqual(regenerated["findings"], [])
        found = receipts.check_claim(self.state, "mean_dte")
        self.assertEqual([(item["reason"], item["script_line"], item["literal"], item["value"]) for item in found],
                         [("unstated_constant", 19, "1100", "1100")])
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "recorded")
        page = "Mean days to expiry: {{mean_dte}}.\n"
        findings = receipts.check_document(self.state, page, require="recorded")
        self.assertEqual([(item["reason"], item["line"]) for item in findings], [("unstated_constant", 1)])
        with self.assertRaises(Refused):
            receipts.build_document(self.state, page, require="recorded")

    def test_a_changed_pinned_script_reports_integrity_not_constants(self):
        script = self.cutoff()
        with patch.object(receipts, "refuse_unstated_constants", lambda *args, **kwargs: None):
            self.record("mean_dte", script, DTE_DEFINITION)
        script.write_text("# edited\n", encoding="utf-8")
        self.assertEqual([item["reason"] for item in receipts.check_claim(self.state, "mean_dte")],
                         ["script_changed"])

    def test_the_clean_page_still_builds_at_the_top_grade(self):
        self.record_page_claims()
        self.confirm()
        built = receipts.build_document(self.state, self.clean_page())
        self.assertEqual({item["grade"] for item in built["claims"] if item["kind"] == "computed"}, {"confirmed"})


if __name__ == "__main__":
    unittest.main()

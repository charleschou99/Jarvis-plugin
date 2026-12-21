"""Program identity (kit/program_identity.py): when is a second calculation a copy of the first?

Everything here is invented: rows, scripts and names. Pairs that must be the same are also
run, and must print the same values; pairs that must differ are run too, and must print
different values, which shows that calling them the same would refuse an honest second
calculation or accept a wrong one. Programs that must not run (they would act on the
machine) are only compared.
"""
import copy
import pathlib
import sys
from tempfile import TemporaryDirectory
import unittest

_ROOT = str(pathlib.Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from kit import program_identity
from kit.calc_programs import wrap
from kit.program_identity import SMALL_PROGRAM_SIZE, identity, identity_sha256, same_calculation

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "receipts"

ROWS = [
    {"contract_id": "K1", "price": "1.5"},
    {"contract_id": "K2", "price": "4.0"},
    {"contract_id": "K1", "price": "2.5"},
]

# Snippets read the invented ROWS and leave their result in ``values``, which ``finished``
# hands to ``report``: a name the program never binds, like a script's output file.
BASE = "rows = list(ROWS)\nvalues = {'n': len(rows)}\n"


def with_line(line, program=BASE):
    """``program`` with ``line`` inserted before the line that sets ``values``."""
    head, tail = program.rsplit("values = ", 1)
    return head + line + "\nvalues = " + tail


def finished(code):
    """A snippet that hands ``values`` on, as a script writes them to its result file."""
    return code + "report(values)\n"


def run(code):
    reported = []
    namespace = {"ROWS": copy.deepcopy(ROWS), "report": reported.append}
    exec(compile(finished(code), "<invented>", "exec"), namespace)  # noqa: S102 - invented test programs only
    return repr(reported)


def compare(first, second):
    return same_calculation(finished(first), finished(second))


# name -> (first, second): the same calculation, written differently.
SAME = {
    "renamed identifiers": (
        "rows = list(ROWS)\nseen = {row['contract_id'] for row in rows}\nvalues = {'n': len(seen)}\n",
        "data = list(ROWS)\nids = {item['contract_id'] for item in data}\nvalues = {'n': len(ids)}\n"),
    "comments, blank lines, quotes, parentheses": (
        BASE, '# copy the rows\nrows = list( ROWS )  # all of them\n\n\nvalues = ({"n": (len(rows))})\n'),
    "docstrings": (BASE, '"""Count the rows."""\n' + BASE),
    "literal spelling": ("rows = list(ROWS)\nvalues = {'n': len(rows) * 16, 's': 'a'}\n",
                         "rows = list(ROWS)\nvalues = {'n': len(rows) * 0x10, 's': u'a'}\n"),
    "unused constant": (BASE, with_line("spare = 0")),
    "unused copy of a bound name": (BASE, with_line("spare = rows")),
    "unused container": (BASE, with_line("spare = [rows, 1, 'a', {'k': (2, 3)}]")),
    "bare name, bare constant, pass": (BASE, with_line("rows\n'a note'\n...\npass")),
    "unused globals call": (BASE, with_line("spare = globals()")),
    "unused counter that feeds itself": (BASE, with_line("spare = 0\nspare = spare + 1\nspare += 2")),
    "unused imports": (BASE, "import math\nfrom statistics import mean as average\nimport json as j\n" + BASE),
    "unused function": (BASE, with_line("def helper(x, scale=2):\n    return x * scale")),
    "unused class": (BASE, with_line("class Spare:\n    size = 1\n\n    def grow(self):\n        return 2")),
    "unreachable after return": (
        "def count(items):\n    return len(items)\nvalues = {'n': count(list(ROWS))}\n",
        "def count(items):\n    return len(items)\n    spare = 1\n    items.pop()\nvalues = {'n': count(list(ROWS))}\n"),
    "branch on a false constant": (BASE, with_line("if False:\n    spare = rows.pop()\nwhile 0:\n    rows.pop()")),
    "branch on a true constant": (BASE, "if 1:\n    " + BASE.replace("\n", "\n    ").rstrip() + "\n"),
    "else that only passes": ("rows = list(ROWS)\nif rows:\n    n = 1\nelse:\n    n = 0\nvalues = {'n': n}\n",
                              "rows = list(ROWS)\nif rows:\n    n = 1\nelse:\n    n = 0\n    pass\nvalues = {'n': n}\n"),
    "independent constants reordered": (
        "low = 1\nhigh = 3\nrows = list(ROWS)\nvalues = {'n': len(rows[low:high])}\n",
        "high = 3\nlow = 1\nrows = list(ROWS)\nvalues = {'n': len(rows[low:high])}\n"),
    "constant written as arithmetic": ("rows = list(ROWS)\nvalues = {'n': len(rows) * 2, 'z': 0}\n",
                                       "rows = list(ROWS)\nvalues = {'n': len(rows) * (3 - 1), 'z': 1 - 1}\n"),
    "built-in applied to a literal": ("rows = list(ROWS)\nvalues = {'n': len(rows) + 5}\n",
                                      "rows = list(ROWS)\nvalues = {'n': len(rows) + int(5)}\n"),
    "augmented assignment on an int": (
        "total = 0\nfor row in ROWS:\n    total += 1\nvalues = {'n': total}\n",
        "total = 0\nfor row in ROWS:\n    total = total + 1\nvalues = {'n': total}\n"),
    "no-op arithmetic on an int": ("rows = list(ROWS)\nvalues = {'n': len(rows), 'm': len(rows)}\n",
                                   "rows = list(ROWS)\nvalues = {'n': len(rows) + 0, 'm': int(len(rows) * 1)}\n"),
    "no-op arithmetic on a float": (
        "price = float(ROWS[0]['price'])\nvalues = {'p': price}\n",
        "price = float(ROWS[0]['price'])\nvalues = {'p': float(price * 1 - 0)}\n"),
    "annotations": (
        "def count(items):\n    return len(items)\nn = count(list(ROWS))\nvalues = {'n': n}\n",
        "def count(items: list[dict]) -> int:\n    return len(items)\nn: int = count(list(ROWS))\nvalues = {'n': n}\n"),
}

# name -> (first, second): different calculations that a careless normalisation would merge.
DIFFERENT = {
    "different built-ins in the same place": (
        "prices = [float(row['price']) for row in ROWS]\nvalues = {'p': max(prices)}\n",
        "prices = [float(row['price']) for row in ROWS]\nvalues = {'p': min(prices)}\n"),
    "int and float zero": ("values = {'z': 0}\n", "values = {'z': 0.0}\n"),
    "true and one": ("values = {'z': 1}\n", "values = {'z': True}\n"),
    "float plus zero is not a no-op": (
        "x = -float(ROWS[0]['price']) * 0\nvalues = {'p': x + 0}\n",
        "x = -float(ROWS[0]['price']) * 0\nvalues = {'p': x}\n"),
    "bool plus zero is not a no-op": ("flag = len(ROWS) > 0\nvalues = {'f': flag + 0}\n",
                                      "flag = len(ROWS) > 0\nvalues = {'f': flag}\n"),
    "augmented assignment on a list": (
        "acc = []\nalias = acc\nacc += [1]\nvalues = {'n': len(alias)}\n",
        "acc = []\nalias = acc\nacc = acc + [1]\nvalues = {'n': len(alias)}\n"),
    "augmented assignment on a parameter": (
        "acc = []\ndef grow(x):\n    x += [1]\ngrow(acc)\nvalues = {'n': len(acc)}\n",
        "acc = []\ndef grow(x):\n    x = x + [1]\ngrow(acc)\nvalues = {'n': len(acc)}\n"),
    "unused name bound to a call that acts": (BASE, with_line("spare = rows.pop()")),
    "unused function whose default acts": (BASE, with_line("def helper(a=rows.pop()):\n    return a")),
    "parameter named by a keyword": (
        "def f(x=0, **extra):\n    return len(extra)\nvalues = {'n': f(x=1)}\n",
        "def f(y=0, **extra):\n    return len(extra)\nvalues = {'n': f(x=1)}\n"),
    "parameter named by a key of a spread mapping": (
        "def f(price=0, **extra):\n    return price\nvalues = {'n': f(**ROWS[0])}\n",
        "def f(cost=0, **extra):\n    return cost\nvalues = {'n': f(**ROWS[0])}\n"),
    "class attributes in another order": (
        "class Box:\n    x = 1\n    y = 2\nvalues = {'n': Box.x}\n",
        "class Box:\n    y = 1\n    x = 2\nvalues = {'n': Box.x}\n"),
    "names looked up in the namespace": (
        "alpha = 1\nbeta = 2\nvalues = {'n': globals()['alpha']}\n",
        "beta = 1\nalpha = 2\nvalues = {'n': globals()['alpha']}\n"),
    "exception message naming a parameter": (
        "def total(items, scale):\n    return len(items) * scale\ntry:\n    total(ROWS)\n"
        "except TypeError as error:\n    message = str(error)\nvalues = {'m': message}\n",
        "def total(items, factor):\n    return len(items) * factor\ntry:\n    total(ROWS)\n"
        "except TypeError as error:\n    message = str(error)\nvalues = {'m': message}\n"),
    "function name used as a value": (
        "def helper():\n    return 1\nvalues = {'n': str(helper).split()[1]}\n",
        "def aide():\n    return 1\nvalues = {'n': str(aide).split()[1]}\n"),
    "unreachable yield makes a generator": (
        "def count(items):\n    if False:\n        yield\n    return len(items)\n"
        "values = {'n': isinstance(count(ROWS), int)}\n",
        "def count(items):\n    return len(items)\nvalues = {'n': isinstance(count(ROWS), int)}\n"),
    "dead branch that makes a name local": (
        "count = len(ROWS)\ndef f():\n    if False:\n        count = 0\n    return count\n"
        "try:\n    n = f()\nexcept NameError:\n    n = -1\nvalues = {'n': n}\n",
        "count = len(ROWS)\ndef f():\n    return count\n"
        "try:\n    n = f()\nexcept NameError:\n    n = -1\nvalues = {'n': n}\n"),
    "calls that act, reordered": (
        "rows = list(ROWS)\nfirst = rows.pop()\nsecond = rows.pop()\nvalues = {'n': first['contract_id']}\n",
        "rows = list(ROWS)\nsecond = rows.pop()\nfirst = rows.pop()\nvalues = {'n': first['contract_id']}\n"),
}

# name -> (first, second): kept apart although the values may agree; never run.
KEPT_APART = {
    "unused name bound to a call": (BASE, with_line("spare = len(rows)")),
    "unused import of a module that acts when imported": (BASE, "import this\n" + BASE),
    "unused decorated function": (BASE, "import functools\n" + with_line(
        "@functools.lru_cache\ndef helper(x):\n    return x")),
    "assignment to a parameter that is not known to be a number": (
        "def f(x):\n    x += 1\n    return x\nvalues = {'n': f(1)}\n",
        "def f(x):\n    x = x + 1\n    return x\nvalues = {'n': f(1)}\n"),
}

# The attack that beat the first copy check, on invented whole-file scripts.
HEAD = '''import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]
'''
TAIL = '''
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)
'''
COUNT = HEAD + '\nvalues = {"contract_count": len({row["contract_id"] for row in rows})}\n' + TAIL
DOUBLED = HEAD + '\nvalues = {"contract_count": len({row["contract_id"] for row in rows}) * 2}\n' + TAIL
FILTERED = HEAD + '''
kept = [row for row in rows if row["price"] != ""]
values = {"contract_count": len({row["contract_id"] for row in kept})}
''' + TAIL

CHAT_COUNT = '''def compute(inputs):
    return {"contract_count": len({row["contract_id"] for row in inputs["contracts"]})}
'''
CHAT_COUNT_OTHER_WRITER = '''def compute(inputs):
    """Distinct contract ids."""
    return {"contract_count": len({record["contract_id"] for record in inputs["contracts"]})}
'''
CHAT_MEAN = '''from datetime import date


def compute(inputs):
    last, expiry = {}, {}
    for row in inputs["contracts"]:
        traded = date.fromisoformat(row["date"])
        last[row["contract_id"]] = max(last.get(row["contract_id"], traded), traded)
        expiry[row["contract_id"]] = date.fromisoformat(row["expiry"])
    days = [(expiry[c] - last[c]).days for c in last]
    return {"mean_dte": sum(days) / len(days)}
'''


class SameCalculationTests(unittest.TestCase):
    def test_changes_that_cannot_affect_the_result_are_ignored(self):
        for name, (first, second) in SAME.items():
            with self.subTest(name):
                self.assertEqual(run(first), run(second))
                compared = compare(first, second)
                self.assertTrue(compared["same"])
                self.assertFalse(compared["first"]["reflective"])

    def test_calculations_that_can_differ_are_never_the_same(self):
        for name, (first, second) in DIFFERENT.items():
            with self.subTest(name):
                self.assertNotEqual(run(first), run(second))
                self.assertFalse(compare(first, second)["same"])

    def test_changes_that_are_not_normalised_keep_programs_apart(self):
        for name, (first, second) in KEPT_APART.items():
            with self.subTest(name):
                self.assertFalse(compare(first, second)["same"])

    def test_a_program_that_looks_at_its_own_names_is_compared_without_renaming(self):
        first, second = DIFFERENT["names looked up in the namespace"]
        self.assertTrue(identity(finished(first))["reflective"])
        self.assertTrue(identity(finished(DIFFERENT["exception message naming a parameter"][0]))["reflective"])
        renamed = first.replace("beta", "gamma")
        self.assertEqual(run(first), run(renamed))
        self.assertFalse(compare(first, renamed)["same"])
        self.assertTrue(compare(first, "# note\n" + first.replace("\n", "\n\n"))["same"])

    def test_a_reflective_feature_that_never_runs_does_not_switch_renaming_off(self):
        found = identity(finished(with_line("spare = globals\nunused = vars()")))
        self.assertFalse(found["reflective"])
        self.assertEqual(found["sha256"], identity_sha256(finished(BASE)))


class AttackTests(unittest.TestCase):
    def test_the_first_calculation_plus_an_unused_line_is_the_first_calculation(self):
        for program in (COUNT, DOUBLED):
            with self.subTest(program=program[-120:]):
                padded = program.replace("\nvalues = ", "\nspare = 0\nvalues = ")
                self.assertNotEqual(padded, program)
                self.assertTrue(same_calculation(program, padded)["same"])

    def test_cheap_disguises_of_a_whole_file_script_are_seen_through(self):
        disguised = ('"""Second check."""\nimport json\nimport sys\nimport statistics\n\n'
                     'with open(sys.argv[1], encoding="utf-8") as stream:\n'
                     '    records = json.load(stream)["inputs"]["contracts"]  # rows\n'
                     'unused = 1 - 1\nif False:\n    unused = len(records)\n'
                     '\ndef never_called(x):\n    return x\n\n'
                     "values = {'contract_count': int(len({r['contract_id'] for r in records}) * 2 + 0)}\n"
                     'with open(sys.argv[2], "w", encoding="utf-8") as stream:\n'
                     '    json.dump({"values": values}, stream)\n')
        self.assertTrue(same_calculation(DOUBLED, disguised)["same"])
        self.assertFalse(same_calculation(COUNT, DOUBLED)["same"])

    def test_the_old_digest_merged_different_built_ins_and_this_one_does_not(self):
        first, second = DIFFERENT["different built-ins in the same place"]
        self.assertNotEqual(identity_sha256(finished(first)), identity_sha256(finished(second)))


class WrapperTests(unittest.TestCase):
    def test_a_wrapped_chat_program_has_the_identity_of_the_bare_program(self):
        for program in (CHAT_COUNT, CHAT_MEAN):
            with self.subTest(program=program[:40]):
                bare, wrapped = identity(program), identity(wrap(program))
                self.assertEqual(bare["sha256"], wrapped["sha256"])
                self.assertEqual(bare["size"], wrapped["size"])
                self.assertFalse(bare["wrapped"])
                self.assertTrue(wrapped["wrapped"])

    def test_wrapped_and_bare_copies_are_the_same_calculation(self):
        renamed = CHAT_MEAN.replace("last", "latest").replace("traded", "when")
        self.assertTrue(same_calculation(wrap(CHAT_MEAN), renamed)["same"])
        self.assertTrue(same_calculation(CHAT_MEAN, wrap(renamed + "\n\n# note\n"))["same"])

    def test_compute_is_never_removed_or_renamed(self):
        self.assertFalse(same_calculation(CHAT_COUNT, CHAT_COUNT.replace("def compute", "def calc"))["same"])
        self.assertGreater(identity(CHAT_COUNT)["size"], 0)


class InputTests(unittest.TestCase):
    def test_text_and_bytes_line_endings_and_byte_order_mark_agree(self):
        digest = identity_sha256(COUNT)
        self.assertEqual(identity_sha256(COUNT.encode("utf-8")), digest)
        self.assertEqual(identity_sha256(COUNT.replace("\n", "\r\n").encode("utf-8")), digest)
        self.assertEqual(identity_sha256(b"\xef\xbb\xbf" + COUNT.encode("utf-8")), digest)

    def test_text_that_is_not_python_has_no_identity(self):
        self.assertIsNone(identity("def (:\n"))
        self.assertIsNone(identity_sha256(b"\xff\xfe not python"))
        self.assertIsNone(identity(None))
        compared = same_calculation("def (:\n", COUNT)
        self.assertIsNone(compared["same"])
        self.assertIsNone(compared["small"])
        self.assertIsNone(compared["first"])
        self.assertIsNotNone(compared["second"])

    def test_nothing_is_run(self):
        with TemporaryDirectory() as folder:
            marker = pathlib.Path(folder) / "ran.txt"
            program = (f"open({str(marker)!r}, 'w').write('x')\n"
                       f"import os\nos.makedirs({str(marker) + '.dir'!r})\n"
                       "values = {'n': 1}\n")
            self.assertIsNotNone(identity(program))
            self.assertIsNotNone(identity(wrap(program)))
            self.assertEqual(sorted(pathlib.Path(folder).iterdir()), [])

    def test_the_same_text_always_has_the_same_identity(self):
        self.assertEqual(identity(CHAT_MEAN), identity(CHAT_MEAN))
        self.assertEqual(identity(COUNT), identity(COUNT))


class SmallProgramTests(unittest.TestCase):
    def test_two_writers_of_a_one_line_count_produce_the_same_small_program(self):
        compared = same_calculation(CHAT_COUNT, CHAT_COUNT_OTHER_WRITER)
        self.assertTrue(compared["same"])
        self.assertTrue(compared["small"])
        self.assertLessEqual(compared["size"], SMALL_PROGRAM_SIZE)

    def test_one_formula_is_small_and_a_whole_file_counts_only_its_calculation(self):
        for program in (CHAT_COUNT, COUNT, DOUBLED, wrap(CHAT_COUNT)):
            with self.subTest(program=program[-80:]):
                self.assertLessEqual(identity(program)["size"], SMALL_PROGRAM_SIZE)

    def test_two_steps_or_more_are_not_small(self):
        for program in (FILTERED, CHAT_MEAN):
            with self.subTest(program=program[-80:]):
                self.assertGreater(identity(program)["size"], SMALL_PROGRAM_SIZE)

    def test_the_fixture_scripts_are_not_small_and_differ(self):
        primary, verifier, off_by_one = ((FIXTURES / name).read_bytes()
                                         for name in ("dte_primary.py", "dte_verifier.py", "dte_offbyone.py"))
        for first, second in ((primary, verifier), (primary, off_by_one), (verifier, off_by_one)):
            compared = same_calculation(first, second)
            self.assertFalse(compared["same"])
            self.assertFalse(compared["small"])

    def test_moving_the_calculation_into_the_file_block_does_not_make_it_smaller(self):
        inline = HEAD + TAIL.replace('{"values": values}',
                                     '{"values": {"contract_count": len({row["contract_id"] for row in rows})}}')
        self.assertGreaterEqual(identity(inline)["size"], identity(COUNT)["size"])

    def test_the_threshold_is_exported(self):
        self.assertIs(program_identity.SMALL_PROGRAM_SIZE, SMALL_PROGRAM_SIZE)


if __name__ == "__main__":
    unittest.main()

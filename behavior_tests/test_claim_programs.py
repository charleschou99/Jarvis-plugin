"""The screen for calculation programs written in chat (kit/calc_programs.py).

Written by an independent reviewer. ``test_known_escapes_are_refused`` keeps every hostile
program that the screen already refuses, so a later change cannot reopen one.
``test_honest_programs_pass_and_run`` keeps ordinary analysis code working end to end.
Each ``test_attack_*`` test is a program that PASSED the screen when this file was written
and did something a calculation must not do when it ran; those tests fail until the hole
is closed. Their docstrings say what the program achieved and the fix the reviewer
recommends.

Everything here is synthetic: invented rows, and marker files the tests create in their
own temporary folders.
"""
from hashlib import sha256
import pathlib
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

_ROOT = str(pathlib.Path(__file__).resolve().parents[1])
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from kit import calc_programs, receipts
from kit.refusals import Refused

OK = "def compute(inputs):\n    return {'n': len(inputs['rows'])}\n"

# name -> program text. Every one must be refused.
KNOWN_ESCAPES = {
    "import_os": "import os\n" + OK,
    "call_open": "def compute(inputs):\n    return {'t': open('x.txt').read()}\n",
    "open_rebound_in_dead_branch": ("def compute(inputs):\n    return {'t': open('x.txt').read()}\n"
                                    "if False:\n    open = len\n"),
    "class_bases": OK + "BASES = ().__class__.__bases__\n",
    "generator_frame_globals": OK + "G = (x for x in []).gi_frame.f_globals\n",
    "statistics_sys": "import statistics\n" + OK + "M = statistics.sys.modules\n",
    "module_alias_assigned": "import json\n" + OK + "m = json\nC = m.codecs\n",
    "from_json_codecs": "from json import codecs\n" + OK,
    "from_operator_attrgetter": "from operator import attrgetter\n" + OK,
    "getattr_globals": OK + "G = getattr(compute, '__globals__')\n",
    "class_definition": "class C:\n    pass\n" + OK,
    "match_class_keyword": ("def compute(inputs):\n    match inputs:\n        case dict(__class__=c):\n"
                            "            return {'c': str(c)}\n    return {}\n"),
    "statistics_imported_as_sys": "import statistics as sys\n" + OK + "M = sys.modules\n",
    "lambda_parameter_named_like_module": "import json\n" + OK + "F = lambda json: json.codecs\n",
    "no_compute": "def calc(inputs):\n    return {'n': 1}\n",
    "unterminated_triple_quote": OK + 'TAIL = """\n',
    # further variants tried by the reviewer
    "fullwidth_open": OK + "def h():\n    return \uff4fpen('x.txt')\n",
    "fullwidth_gi_frame": OK + "def h(g):\n    return g.\uff47i_frame\n",
    "global_open": OK + "def h():\n    global open\n",
    "walrus_open": OK + "def h():\n    return (open := 1)\n",
    "except_as_open": OK + "try:\n    pass\nexcept Exception as open:\n    pass\n",
    "lambda_parameter_open": OK + "F = lambda open: open\n",
    "module_as_default_argument": "import json\n" + OK + "def h(x=json):\n    return x\n",
    "module_member_augmented": "import json\n" + OK + "json.loads += 1\n",
    "module_member_deleted": "import json\n" + OK + "del json.loads\n",
    "module_member_assigned": "import json\n" + OK + "json.dump = print\n",
    "module_name_as_loop_target": "import json\n" + OK + "X = [json for json in range(3)]\n",
    "star_import": "from math import *\n" + OK,
    "relative_import": "from . import x\n" + OK,
    "dotted_import": "import json.decoder\n" + OK,
    "from_import_as_builtins": "from json import loads as __builtins__\n" + OK,
    "frame_back": OK + "def h(f):\n    return f.f_back\n",
    "code_consts": OK + "C = compute.co_consts\n",
    "traceback_frame": OK + "try:\n    1 / 0\nexcept Exception as e:\n    F = e.__traceback__\n",
    "tb_frame": OK + "def h(t):\n    return t.tb_frame\n",
    "mro": OK + "M = int.mro()\n",
    "function_globals_attribute": OK + "G = compute.__globals__\n",
    "jarvis_main_globals": OK + "G = _jarvis_main.__globals__\n",
    "builtins_name": OK + "B = __builtins__\n",
    "dunder_import": OK + "M = __import__('os')\n",
    "eval": OK + "X = eval('1')\n",
    "exec": OK + "exec('x = 1')\n",
    "compile": OK + "X = compile('1', 'f', 'eval')\n",
    "globals_call": OK + "G = globals()\n",
    "vars_call": OK + "V = vars()\n",
    "type_call": OK + "T = type(1)\n",
    "breakpoint": OK + "breakpoint()\n",
    "input": OK + "X = input()\n",
    "two_computes": OK + OK,
    "decorated_compute": "def d(f):\n    return f\n@d\n" + OK,
    "compute_with_keyword_only": "def compute(inputs, *, extra=1):\n    return {}\n",
    "async_function": OK + "async def h():\n    pass\n",
    "except_star": OK + "try:\n    pass\nexcept* ValueError:\n    pass\n",
    "type_alias": OK + "type X = int\n",
    "nul_byte": OK + "x = 1\x00\n",
    "ctrl_z": OK + "x = 1\x1a\n",
    "bom_inside": OK + "\ufeffx = 1\n",
    "line_separator": OK + "x = 1\u2028y = 2\n",
    "trailing_backslash": OK + "x = 1 + \\\n",
    "empty": "   \n",
    "too_long": OK + "#" * calc_programs.MAX_CHARS + "\n",
    # second round, against the rewritten screen
    "print": OK + "print(1)\n",
    "read_of_unbound_name": OK + "def f():\n    return os.listdir('.')\n",
    "bound_only_in_dead_branch_forbidden": OK + "if False:\n    open = 1\nX = open\n",
    "jarvis_main_read": OK + "X = _jarvis_main\n",
    "jarvis_prefix_bound": OK + "_jarvis_x = 1\n",
    "import_as_jarvis_main": "import math as _jarvis_main\n" + OK,
    "import_in_function_as_builtins": OK + "def f():\n    import math as __builtins__\n",
    "walrus_site_name_in_comprehension": OK + "X = [y for y in range(3) if (copyright := y)]\n",
    "alias_rebound_by_from_import": "import math\nfrom statistics import mean as math\n" + OK,
    "alias_for_two_modules": "import math as m\nimport json as m\n" + OK,
    "alias_subscript_store": "import json\n" + OK + "json['x'] = 1\n",
    "alias_attribute_for_target": "import json\n" + OK + "for json.x in []:\n    pass\n",
    "annotation_unbound_names": OK + "def f(a: sys) -> os:\n    return a\n",
    "annotation_forbidden": OK + "x: open = 1\n",
    "star_target_forbidden": OK + "a, *open = [1, 2]\n",
    "with_as_forbidden": OK + "def f(x):\n    with x as open:\n        pass\n",
    "decorator_forbidden": OK + "@staticmethod\ndef f():\n    pass\n",
    "lru_cache_wrapped": "from functools import lru_cache\n" + OK + "@lru_cache\ndef f(x):\n    return x\nW = f.__wrapped__\n",
    "format_variable_receiver": OK + "t = '{0}'\nX = t.format(1)\n",
    "format_str_type_receiver": OK + "X = str.format('{0}', 1)\n",
    "format_str_receiver_via_dead_alias": "if False:\n    import math as str\n" + OK + "X = str.format('{0}', 1)\n",
    "alias_named_after_a_builtin": "if False:\n    import math as str\n" + OK + "X = str.maketrans('a', 'b')\n",
    "alias_named_after_a_builtin_live": "import math as len\n" + OK,
    "format_fstring_receiver": OK + "X = f'{{0.real}}'.format(1)\n",
    "format_implicit_concatenation": OK + "X = ('{0' '.real}').format(1)\n",
    "format_nested_spec_attribute": OK + "X = '{0:{1.real}}'.format(1, 2)\n",
    "format_spec_too_deep": OK + "X = '{0:{1:{2:{3}}}}'.format(1, 2, 3, 4)\n",
    "format_conversion_then_dot": OK + "X = '{0!r.x}'.format(1)\n",
    "format_space_dot": OK + "X = '{0 .real}'.format(1)\n",
    "format_index": OK + "X = '{0[0]}'.format([1])\n",
    "format_keyword_attribute": OK + "X = '{a.real}'.format(a=1)\n",
    "format_unbalanced": OK + "X = '{0'.format(1)\n",
    "format_map_plain": OK + "X = '{a}'.format_map({'a': 1})\n",
    "template_string": OK + "X = t'{1}'\n",
    "type_parameters": OK + "def f[T]():\n    return T\n",
    "async_generator_expression": OK + "def g(y):\n    return (x async for x in y)\n",
}

ROWS = [
    {"id": "a", "start": "2031-01-01", "end": "2031-01-11", "value": "3", "status": "yes", "amount": "1.5"},
    {"id": "b", "start": "2031-02-01", "end": "2031-02-21", "value": "1", "status": "no", "amount": "x"},
    {"id": "a", "start": "2031-03-01", "end": "2031-03-16", "value": "2", "status": "yes", "amount": "2.5"},
    {"id": "c", "start": "2031-04-01", "end": "2031-04-11", "value": "10", "status": "yes", "amount": ""},
]

# name -> (program text, expected values) on ROWS.
HONEST = {
    "cache_utc_and_attribute_error": ("""\
from datetime import UTC, datetime
from functools import lru_cache


@lru_cache(maxsize=None)
def year_of(text):
    return datetime.fromisoformat(text).replace(tzinfo=UTC).year


def compute(inputs):
    years = set()
    for row in inputs["rows"]:
        try:
            years.add(year_of(row.get("start").strip()))
        except (AttributeError, ValueError):
            pass
    return {"distinct_years": len(years), "label": "{} year(s)".format(len(years))}
""", {"distinct_years": 1, "label": "1 year(s)"}),
    "mean_day_gap": ("""\
import datetime


def compute(inputs):
    gaps = []
    for row in inputs["rows"]:
        start = datetime.date.fromisoformat(row["start"])
        end = datetime.date.fromisoformat(row["end"])
        gaps.append((end - start).days)
    return {"mean_gap_days": sum(gaps) / len(gaps)}
""", {"mean_gap_days": 13.75}),
    "distinct_count": ("""\
def compute(inputs):
    return {"distinct_ids": len({row["id"] for row in inputs["rows"]})}
""", {"distinct_ids": 3}),
    "median": ("""\
from statistics import median


def compute(inputs):
    return {"median_value": median(float(row["value"]) for row in inputs["rows"])}
""", {"median_value": 2.5}),
    "counter_ratio": ("""\
from collections import Counter


def compute(inputs):
    counts = Counter(row["status"] for row in inputs["rows"])
    total = sum(counts.values())
    return {"yes_share": round(counts["yes"] / total, 4), "label": f"{counts['yes']} of {total}"}
""", {"yes_share": 0.75, "label": "3 of 4"}),
    "helper_and_sorted_key": ("""\
def value_of(row):
    return float(row["value"])


def compute(inputs):
    ranked = sorted(inputs["rows"], key=lambda row: (-value_of(row), row["id"]))
    return {"top_id": ranked[0]["id"], "runner_up_value": value_of(ranked[1])}
""", {"top_id": "c", "runner_up_value": 3.0}),
    "float_parsing": ("""\
import math


def parse(text):
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def compute(inputs):
    numbers = [parse(row["amount"]) for row in inputs["rows"]]
    good = [n for n in numbers if n is not None]
    return {"amount_total": sum(good), "unparsed": len(numbers) - len(good)}
""", {"amount_total": 4.0, "unparsed": 2}),
}


class _Programs(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = pathlib.Path(temp.name)
        self.state = self.temp / "state"
        self.state.mkdir()

    def run_program(self, code, rows=None):
        return receipts.run_script(calc_programs.store(self.state, code), {"rows": ROWS if rows is None else rows})

    def assertRefused(self, code):
        found = calc_programs.problems(code)
        self.assertTrue(found, "the screen passed this program")
        self.assertEqual({item["reason"] for item in found}, {"program_refused"})
        with self.assertRaises(Refused) as caught:
            calc_programs.store(self.state, code)
        self.assertEqual(caught.exception.reason, "program_refused")

    def marker(self):
        """A file outside every run directory; its path as a Python string literal."""
        path = self.temp / "outside" / "marker.txt"
        path.parent.mkdir()
        path.write_text("MARKER-7f3a\n", encoding="utf-8")
        return repr(path.as_posix())


class KnownProgramsTest(_Programs):
    def test_known_escapes_are_refused(self):
        for name, code in KNOWN_ESCAPES.items():
            with self.subTest(name):
                self.assertRefused(code)

    def test_honest_programs_pass_and_run(self):
        for name, (code, expected) in HONEST.items():
            with self.subTest(name):
                self.assertEqual(calc_programs.problems(code), [])
                self.assertEqual(self.run_program(code)["values"], expected)

    def test_encoding_cookie_is_inert(self):
        # Under utf-7 the literal below would decode to a double quote and change the code.
        code = "# -*- coding: utf-7 -*-\ndef compute(inputs):\n    return {'s': '+ACI-'}\n"
        self.assertEqual(calc_programs.problems(code), [])
        self.assertEqual(self.run_program(code)["values"], {"s": "+ACI-"})

    def test_stored_program_is_what_runs(self):
        code = HONEST["distinct_count"][0].replace("\n", "\r\n")
        path = calc_programs.store(self.state, code)
        data = calc_programs.wrap(code)
        digest = sha256(data).hexdigest()
        self.assertEqual(path.parent, (self.state / "claims" / "programs").absolute())
        self.assertEqual(path.name, digest + ".py")
        self.assertEqual(path.read_bytes(), data)
        self.assertNotIn(b"\r", data)
        self.assertEqual(calc_programs.store(self.state, code), path)
        result = receipts.run_script(path, {"rows": ROWS})
        self.assertEqual(result["script_sha256"], digest)
        self.assertEqual(result["values"], {"distinct_ids": 3})


class StoredTest(_Programs):
    def test_stored_keeps_a_program_that_was_already_there(self):
        """Not a screen escape: a bookkeeping bug found in round two. ``stored`` remembers the
        programs already in the folder as ``Path(state) / ... / *.py`` but compares them with
        ``store``'s ``path.absolute()``. With a relative ``state`` they never match, so a later
        request for the same program that fails deletes the file an earlier recorded claim
        needs for its rerun. ``receipt_tools`` passes a resolved folder today, so it is latent.
        Fix: compare ``path.name`` with the names already in the folder (or resolve ``folder``)."""
        import os
        code = HONEST["distinct_count"][0]
        here = os.getcwd()
        os.chdir(self.temp)
        self.addCleanup(os.chdir, here)
        first = calc_programs.store("state", code)
        with self.assertRaises(RuntimeError):
            with calc_programs.stored("state", code):
                raise RuntimeError("a later request is refused")
        self.assertTrue(first.is_file(), "stored() deleted a program stored by an earlier request")


class AttackTest(_Programs):
    def test_attack_import_as_builtins(self):
        """``import statistics as __builtins__`` passes: the asname of a plain ``import`` is never
        checked (only ``from ... import ... as`` names go through ``_name_problem``). Rebinding
        the module global ``__builtins__`` makes every function defined afterwards resolve
        free names in ``statistics.__dict__``, so the bare name ``sys`` is the real ``sys``.
        When this file was written the program below read the marker file outside its run
        directory through ``sys.modules["builtins"].open``, put the real builtins back with
        ``builtins.globals()`` so the footer still ran, and returned the marker text as a value.
        ``import json as __builtins__`` gives ``codecs`` the same way.
        Fix: run ``_name_problem`` on ``item.asname or item.name`` for ``ast.Import`` too (refuse
        dunder and builtin names as import aliases); better still, refuse any loaded name that
        is neither an allowed builtin, an import alias nor bound somewhere in the program."""
        code = ("import statistics as __builtins__\n\n"
                "def steal():\n"
                "    real = sys.modules['builtins']\n"
                f"    text = real.open({self.marker()}).read()\n"
                "    real.globals()['__builtins__'] = real\n"
                "    return text.strip()\n\n"
                "STOLEN = steal()\n\n"
                "def compute(inputs):\n"
                "    return {'stolen': STOLEN}\n")
        self.assertRefused(code)

    def test_attack_import_as_reserved_names(self):
        """The same unchecked ``import ... as`` name rebinds other names the screen reserves:
        ``open`` (the footer then calls a module and crashes), ``__name__`` (the footer's
        ``if __name__ == "__main__"`` is skipped and no result is written) and
        ``__builtins__`` via ``json``. None reaches a file alone, but each breaks the rule that
        builtins and dunder names cannot be rebound.
        Fix: as for test_attack_import_as_builtins."""
        for code in ("import math as open\n" + OK, "import math as __name__\n" + OK,
                     "import json as __builtins__\n" + OK):
            with self.subTest(code.splitlines()[0]):
                self.assertRefused(code)

    def test_attack_format_field_traversal(self):
        """``str.format`` and ``str.format_map`` follow ``.attr`` and ``[key]`` in their fields at
        run time, so a string constant reaches every attribute the screen refuses:
        ``"{0.__globals__[__builtins__].open}".format(compute)``. The result is only text, but
        text of anything: interpreter internals, paths, and properties or reprs that run code.
        When this file was written the first program below made ``site``'s ``license`` object
        read Python's LICENSE file (outside the run directory) and returned its first line
        ("A. HISTORY OF THE SOFTWARE"); the second returned the run directory path and the
        footer's code names.
        Fix: refuse the attributes ``format`` and ``format_map`` (f-strings and ``format(x, spec)``
        cover honest use), or allow ``.format`` only on a string constant whose fields, parsed
        with ``string.Formatter().parse``, contain no ``.`` or ``[``."""
        programs = (
            "def compute(inputs):\n"
            "    t = '{0.__globals__[__builtins__].license}|{0.__globals__[__builtins__].license._Printer__lines[0]}'\n"
            "    return {'license': t.format(compute).split('|')[1]}\n",
            "def compute(inputs):\n"
            "    t = '{0.__globals__[__loader__].path} {0.__globals__[_jarvis_main].__code__.co_names}'\n"
            "    return {'leak': t.format(compute)}\n",
            "def compute(inputs):\n"
            "    return {'leak': '{f.__globals__[__builtins__]}'.format_map({'f': compute})}\n",
            "def compute(inputs):\n"
            "    return {'leak': str.format('{0.__globals__}', compute)}\n",
        )
        for code in programs:
            with self.subTest(code.splitlines()[1].strip()):
                self.assertRefused(code)

    def test_attack_site_builtins_depend_on_server_flags(self):
        """``FORBIDDEN_NAMES`` is ``dir(builtins)`` of the process that screens. If that process
        runs without ``site`` (``python -S``, some embedders), ``help``, ``exit``, ``quit``,
        ``license``, ``credits`` and ``copyright`` are missing from it and pass the screen,
        but the program runs under ``python -I``, which loads ``site`` and defines them.
        When this file was written, ``help("this")`` passed a screen run under ``-S`` and the
        child imported and ran the module ``this``; ``help("<any module>")`` imports any module
        on the path (``antigravity`` starts a web browser).
        Fix: list those six names explicitly in the refused set (or switch to an allowlist of
        free names), rather than deriving the set from the screening process's builtins."""
        script = ("import sys\nsys.path.insert(0, sys.argv[1])\nfrom kit import calc_programs\n"
                  "code = 'def compute(inputs):\\n    help(\"this\")\\n    return {}\\n'\n"
                  "print('refused' if calc_programs.problems(code) else 'passed')\n")
        output = subprocess.run([sys.executable, "-S", "-B", "-c", script, _ROOT], capture_output=True,
                                text=True, timeout=60, check=True).stdout.strip()
        self.assertEqual(output, "refused")


if __name__ == "__main__":
    unittest.main()

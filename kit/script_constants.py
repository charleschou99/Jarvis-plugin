"""Constants a calculation script uses that its plain-language definition does not state.

A computed claim is checked by a second, blind calculation written from the claim's
definition alone, and its receipt line shows that definition. A number written into the
script but not into the definition (a cut-off, a window, a rounding, a start date) reaches
neither. ``unstated_constants`` finds such numbers by reading the script's syntax tree; it
never runs the script.

The rule
--------
A value in the script either comes from the data or it does not. Every value that does not
come from the data must be worked out by Jarvis without running the script, and then be
*trivial* or *stated* by the definition. A value Jarvis cannot work out is reported as
``dynamic``: the script is not checkable. Text the data is compared with must be a word of
the definition (``compared_text``, below).

Two passes do this. The first reads literals and names (the rest of this section, and
"Reading values from outside the script"). The second interprets the script abstractly
("Values that do not come from the data", below).

Every *constant* in the script must be *trivial* or *stated* by the definition.

Trivial: a number whose absolute value is ``0``, ``1`` or ``2`` (``TRIVIAL``), and the
no-magnitude sentinels infinity and not-a-number (``float("inf")``, ``math.inf``). These
are counting, indexing (``sys.argv[1]``, ``sys.argv[2]``, ``rows[-1]``), halving and
squaring; listing them in a definition would say nothing. Everything else, ``100`` and
``0.5`` included, must be stated.

Constants:
  * every integer, float and complex literal, wherever it is: comparisons, default
    arguments, slices and indices, ``range`` arguments, keyword arguments
    (``round(x, 4)``, ``timedelta(days=1100)``), helper functions, lambdas and class
    bodies alike, because each can change the value;
  * a negative literal as a whole: ``-1100`` is reported as written and compared by
    absolute value, because a definition's numbers carry no sign (the same number
    tokens as the document gate in ``kit/receipts.py``);
  * a *folded* expression: the largest expression made only of literals and the folding
    operations below is evaluated, and its result is the constant. ``11 * 100`` is the
    constant 1100, ``(1 + 1) << 10`` is 2048, ``int("11" + "00")`` is 1100. What must be
    stated is the result, not the parts: the definition says "1,100 days", not "11 and
    100". Folding covers arithmetic and bit operators, string and list concatenation and
    repetition, indexing and slicing of literals, f-strings of literals, ``len``,
    ``ord``, ``chr``, ``int``, ``float``, ``complex``, ``abs``, ``round``, ``min``,
    ``max``, ``sum``, ``pow``, ``str``, ``Decimal``, ``Fraction``, a few ``math``
    functions and the plain string methods (``strip``, ``replace``, ``join`` ...), with
    size guards so a hostile script cannot make the check slow. An expression that
    cannot be folded is not a constant itself; its parts are checked one by one, so a
    folding failure never hides a literal;
  * digits in a text literal (``"2017-01-03"``, ``row["2031"]``, an error message),
    after the document normalisation (HTML entities, NFKC), using ``NUMBER_TOKEN``.
    Digits that are part of a word are not constants: a run of digits touching a
    letter or ``_`` (``"ret_20d"``, ``"q4"``, ``"%.2f"``, ``"cp1252"``) is a column name,
    a key or a format, not a number. Text that names a text encoding and contains a
    letter (``"utf-8"``, ``"iso-8859-1"``) is not scanned. A string that is only a
    number, or a date, is a choice of data and must be stated, even as a column name or
    a dictionary key;
  * named numeric constants: ``pi``, ``tau`` and ``e`` (from ``math``, ``cmath``,
    ``numpy`` or ``scipy.constants``) and the numeric attributes of ``sys``
    (``sys.maxsize`` ...). Each is stated when the definition contains its name as a
    word ("pi", "e", "maxsize").

Not constants: comments and statement-level string literals (docstrings), which have no
effect on the value.

How a definition states a number
--------------------------------
The definition is normalised and tokenised exactly as ``kit/receipts.py`` does for a page
(``_normalise``, ``_tokens``, ``NUMBER_TOKEN``). Each token is then read as numbers:
``1100`` and ``03`` are integers, ``0.05`` is a decimal, ``1,100`` and ``1,100.5`` are
numbers with thousands separators, and any other token (``2017.01.03``, ``1100,1200``) is
read as the separate integers between its dots and commas. A constant is stated when its
absolute value is exactly equal, as a rational number, to one of them. So ``1100``,
``1100.0`` and ``1,100`` all state the literal ``1100``; ``2017-01-03`` states 2017, 1
and 3; ``0.050`` states 0.05. A float literal is taken at its shortest decimal form
(``0.1`` is one tenth). Words and percentages are not read: "eleven hundred" and "5%"
state nothing that matches ``1100`` or ``0.05``.

Reading values from outside the script
--------------------------------------
Some code can bring a number in from somewhere a literal check cannot see. These are
reported with their own kinds, so a caller can refuse them:

  * ``outside_source``: a path written into the script (``open("cutoff.txt")``,
    ``Path("C:/...")``), ``sys.argv`` other than ``[1]`` and ``[2]`` (``sys.argv[0]`` is
    the script's own copy, comments included), ``__file__``, paths derived from another
    path (``.parent``, ``.with_name`` ...), directory listings, the environment
    (``os.environ``, ``os.getenv``) and the network, process and database modules;
  * ``dynamic``: ``eval``, ``exec``, ``compile``, ``__import__``, ``getattr`` and other
    reflection, any dunder name or attribute other than the bare name ``__name__``
    (``__doc__`` would read the docstring), and modules that rebuild data or code from encoded text (``base64``,
    ``pickle``, ``marshal``, ``inspect``, ``codecs`` ...).

Values that do not come from the data
-------------------------------------
The second pass follows every name through the script. A value is one of:

  * *data*: read from the request (``sys.argv[1]`` and everything built from it), a
    parameter of a function (each function body is also checked with every parameter as
    data), a name assigned in a loop over the data or in a branch on the data, a container
    changed inside such a loop or branch, and anything computed with data;
  * a *constant*: built from literals and constant names alone, and worked out. Names are
    followed through assignment, augmented assignment, unpacking, ``:=``, loops and
    comprehensions over constants (up to 256 rounds), ``while`` loops with a constant test,
    branches with a constant test, the script's own functions called with constant
    arguments (six calls deep; the body is checked again with those arguments), lambdas,
    class attributes, dictionaries and lists. A branch on something Jarvis cannot decide
    keeps both outcomes, up to 16 possible values. The standard functions used are run on
    the constants only, from a fixed list of pure ones (arithmetic, ``len``, ``ord``,
    ``int``, ``sorted``, ``math``, ``statistics``, ``datetime``, ``Decimal``, ``Fraction``,
    ``string`` constants, ``json.loads``, ``re.compile``, the string, list, dict, set and
    date methods that return a new value), with size guards;
  * *unknown*: built without the data, but not worked out. That is the time, randomness,
    ``hash`` and ``id``, a standard function outside the list, a module Jarvis does not
    know, reading the output file (``sys.argv[2]``), an ``is`` test on anything but None,
    True or False, an order that comes from iterating a set, a call through a decorator
    that may replace the function, a name also assigned through ``global`` or
    ``nonlocal``, a list changed by a call Jarvis does not follow, a value past a size
    guard, and a script too large to work through (400,000 steps).

Every constant expression is checked where it is worked out, as a whole: ``n * n * n`` with
``n = 2`` is the constant 8, ``ord(mark)`` with ``mark = "\u04d2"`` is 1234, wherever they
are. An unknown value is reported as ``dynamic`` wherever it is used as a value, once, at
the largest unknown expression, and its literals are checked too. A value that raises an
error when worked out (``1 / 0``) never exists when the script runs and is not reported.
A value built from something the first pass already reported (a path, the environment,
reflection) is not reported again.

Text compared with the data
---------------------------
Text the data is tested against is a choice of rows, like a cut-off. Text is *compared with
the data* when it is a side of a comparison (``==``, ``<``, ``in`` ...) whose other side is
data, a ``match`` case on data, an argument of ``startswith``, ``endswith``, ``find``,
``count``, ``replace``, ``split``, ``strip`` and similar methods called on data, a
container or pattern searched with data (``{"ZEPH": 1}.get(row["u"])``,
``re.match("ZEPH", row["u"])``, ``re.compile(...).search(row["u"])``), or a constant
indexed by data. Constants held in names count the same as literals.

Every word of such text must be a word of the definition. A word is a run of letters,
digits and ``_`` that contains a letter; both sides are normalised as above and compared
without case. So ``"ZEPH"`` is stated by "ZEPH contracts" and "zeph contracts", but not by
"ZEPHYR" or "ZEPH_A". Text with no letters (``""``, ``" "``, ``"-"``) is not reported; its
digits are numbers and checked as such. Column names are not compared text: a key in
``row["underlying"]`` or ``row.get("underlying")`` names a column and is exempt.

Stated limits: the analysis follows values, not intent. A value computed from the data that
is the same for all non-empty data (``len(rows) // (len(rows) + 0)``, a loop over the rows
that stops on a constant) is data. A constant the data is compared with through code the
analysis cannot see as a comparison (``hash(row["u"]) % 7 == 3`` is a number; a chain of
``ord`` over the data's characters) is reported only by its numbers. Punctuation compared
with the data is not reported. A definition can also state a number or a word without
saying what it is for; the blind recompute and the person reading the receipt judge the
words.

Return value: a list of dicts, sorted by line and column::

    {"line": int,       # 1-based line of the constant in the script
     "column": int,     # 1-based character column
     "kind": str,       # one of KINDS
     "literal": str,    # the source text as written (a whole folded expression)
     "value": str}      # the number that is not stated, or the name

``number`` is a numeric constant (a literal, a folded expression or a worked-out value),
``string_digits`` a number found in text, ``named_constant`` a named numeric constant;
``outside_source`` and ``dynamic`` are described above; ``compared_text`` is text compared
with the data, and its ``value`` is that text. An empty list means every value that does not
come from the data is trivial or stated. One place can be reported with more than one
value, when a loop or a branch gives it several.
"""
import ast
import codecs
import datetime as _dt
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import io
import itertools
import math
import re
import tokenize

from .receipts import NUMBER_TOKEN, _normalise, _tokens


TRIVIAL = frozenset({0, 1, 2})
KINDS = ("number", "string_digits", "named_constant", "outside_source", "dynamic", "compared_text")

_TOKEN_RE = re.compile(NUMBER_TOKEN)
_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_DECIMAL = re.compile(r"\d+(?:\.\d+)?")

_MAX_TEXT = 10_000         # longest folded string, bytes, list or tuple
_MAX_BITS = 4_096          # largest folded integer
_MAX_DIGITS = 400          # longest text given to int(), float(), Decimal() or Fraction()

_NAMED_MODULES = {"math", "cmath", "numpy", "np", "constants", "scipy.constants"}
_NAMED = {"pi", "tau", "e"}
_SYS_NUMBERS = {"maxsize", "maxunicode", "float_info", "int_info", "hash_info", "version_info",
                "hexversion", "api_version", "float_repr_style"}
_REFLECTION = {"eval", "exec", "compile", "__import__", "getattr", "setattr", "delattr", "globals",
               "locals", "vars", "input", "breakpoint"}
_DYNAMIC_MODULES = {"inspect", "importlib", "linecache", "ctypes", "marshal", "pickle", "shelve", "base64",
                    "binascii", "zlib", "gzip", "bz2", "lzma", "codecs", "dis", "types", "runpy", "zipimport", "builtins", "gc", "weakref", "copyreg",
                    "pkgutil", "site", "sysconfig", "ast", "tokenize", "code", "codeop"}
_SYS_DYNAMIC = {"modules", "_getframe", "settrace", "setprofile", "meta_path", "path_hooks", "path",
                "exc_info", "exception", "last_value", "stdin"}
_OUTSIDE_MODULES = {"socket", "urllib", "http", "subprocess", "requests", "sqlite3", "ftplib", "smtplib",
                    "glob", "fileinput", "shutil", "webbrowser", "multiprocessing"}
_FROM_OUTSIDE = {"environ", "environb", "getenv", "listdir", "scandir", "walk", "glob", "iglob", "getcwd"}
_OPENERS = {"open", "Path", "PurePath", "PosixPath", "WindowsPath", "FileIO", "fdopen"}
_PATH_ATTRIBUTES = {"parent", "parents", "with_name", "with_stem", "with_suffix", "joinpath", "iterdir",
                    "glob", "rglob", "dirname", "listdir", "scandir", "walk", "environ", "getenv",
                    "environb", "home", "cwd", "getcwd", "expanduser"}
_STRING_METHODS = {"strip", "lstrip", "rstrip", "replace", "upper", "lower", "casefold", "title",
                   "capitalize", "swapcase", "join", "removeprefix", "removesuffix", "zfill", "center",
                   "ljust", "rjust", "split", "rsplit", "partition", "rpartition", "translate", "encode",
                   "decode", "expandtabs"}
_MATH_FUNCTIONS = {"sqrt", "exp", "log", "log2", "log10", "floor", "ceil", "trunc", "fabs", "pow",
                   "factorial", "comb", "perm", "gcd", "lcm", "isqrt", "hypot", "sin", "cos", "tan",
                   "atan", "radians", "degrees", "expm1", "log1p", "cbrt", "exp2"}


class _NoFold(Exception):
    """The expression is not made only of literals and folding operations."""


# ---------------------------------------------------------------- numbers


def _fraction(value):
    """The exact rational value of a number, a float at its shortest decimal form; None for
    infinity and not-a-number."""
    if isinstance(value, bool):
        return Fraction(int(value))
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        return Fraction(repr(value)) if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return Fraction(value) if value.is_finite() else None
    if isinstance(value, Fraction):
        return value
    raise TypeError(value)


def _digits(text):
    """``int(text)`` for a run of digits of any length (``int`` refuses very long text)."""
    return int(text) if len(text) <= 4000 else int(Decimal(text))


def _token_numbers(token):
    """The numbers one definition token states (see the module docstring)."""
    if _DECIMAL.fullmatch(token):
        whole, _, part = token.partition(".")
        return {Fraction(_digits(whole)) + (Fraction(_digits(part), 10 ** len(part)) if part else 0)}
    if _THOUSANDS.fullmatch(token):
        return _token_numbers(token.replace(",", ""))
    return {Fraction(_digits(piece)) for piece in re.split(r"[.,]", token) if piece}


def _stated(definition):
    numbers = set()
    for token in _tokens(definition):
        numbers |= _token_numbers(token)
    return numbers


def _is_trivial(number):
    return number is None or abs(number) in TRIVIAL


def _show(value):
    if isinstance(value, float):
        return repr(value)
    number = _fraction(value)
    if number is None:
        return str(value)
    if number.denominator == 1:
        if number.numerator.bit_length() > 140:
            return f"{Decimal(number.numerator):.12e}"
        text = str(number.numerator)
        return text if len(text) <= 40 else f"{Decimal(number.numerator):.12e}"
    if max(number.numerator.bit_length(), number.denominator.bit_length()) > 140:
        return f"{Decimal(number.numerator) / Decimal(number.denominator):.12e}"
    try:
        exact = Decimal(number.numerator) / Decimal(number.denominator)
        if Fraction(exact) == number:
            return str(exact)
    except InvalidOperation:
        pass
    return f"{number.numerator}/{number.denominator}"


def _unstated_numbers(value, stated):
    """The parts of a folded number that are neither trivial nor stated, for display."""
    if isinstance(value, complex):
        return [_show(part) for part in (value.real, value.imag)
                if part and not _is_trivial(_fraction(part)) and abs(_fraction(part)) not in stated]
    number = _fraction(value)
    if _is_trivial(number) or abs(number) in stated:
        return []
    return [_show(value)]


def _codec_name(text):
    if len(text) > 40 or not any(char.isalpha() for char in text):
        return False
    try:
        codecs.lookup(text)
    except (LookupError, ValueError):
        return False
    return True


def _text_numbers(text):
    """Numbers in text that are not part of a word."""
    if _codec_name(text):
        return []
    text = _normalise(text)
    found = []
    for match in _TOKEN_RE.finditer(text):
        before = text[match.start() - 1] if match.start() else ""
        after = text[match.end()] if match.end() < len(text) else ""
        if any(char.isalpha() or char == "_" for char in (before, after) if char):
            continue
        found.extend(_token_numbers(match.group()))
    return found


# ---------------------------------------------------------------- folding


def _guard(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value.bit_length() > _MAX_BITS:
        raise _NoFold()
    if isinstance(value, (str, bytes, list, tuple)) and len(value) > _MAX_TEXT:
        raise _NoFold()
    return value


def _call_name(func):
    """``name`` for ``name(...)``, ``module.name`` for ``module.name(...)``, else None."""
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return f"{func.value.id}.{func.attr}"
    return None


def _number_text(value):
    if not isinstance(value, (str, bytes)) or len(value) > _MAX_DIGITS:
        raise _NoFold()
    return value


class _Folder:
    """Evaluates expressions made only of literals and a fixed set of safe operations."""

    def __init__(self):
        self.memo = {}

    def fold(self, node):
        key = id(node)
        if key not in self.memo:
            try:
                self.memo[key] = (True, _guard(self._fold(node)))
            except _NoFold:
                self.memo[key] = (False, None)
            except (ArithmeticError, ValueError, TypeError, IndexError, KeyError, AttributeError,
                    InvalidOperation, RecursionError, MemoryError, UnicodeError):
                self.memo[key] = (False, None)
        folded, value = self.memo[key]
        if not folded:
            raise _NoFold()
        return value

    def _fold(self, node):
        if isinstance(node, ast.Constant):
            if node.value is None or node.value is Ellipsis:
                raise _NoFold()
            return node.value
        if isinstance(node, ast.UnaryOp):
            operand = self.fold(node.operand)
            if isinstance(operand, (str, bytes, list, tuple)):
                raise _NoFold()
            if isinstance(node.op, ast.USub):
                return -operand
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.Invert):
                return ~operand
            raise _NoFold()
        if isinstance(node, ast.BinOp):
            return self._binary(node.op, self.fold(node.left), self.fold(node.right))
        if isinstance(node, (ast.Tuple, ast.List)):
            items = [self.fold(item) for item in node.elts]
            return tuple(items) if isinstance(node, ast.Tuple) else items
        if isinstance(node, ast.Subscript):
            return self.fold(node.value)[self._index(node.slice)]
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(value.value)
                elif isinstance(value, ast.FormattedValue) and value.format_spec is None and value.conversion == -1:
                    inner = self.fold(value.value)
                    if not isinstance(inner, (int, float, str)):
                        raise _NoFold()
                    parts.append(str(inner))
                else:
                    raise _NoFold()
            return "".join(parts)
        if isinstance(node, ast.Call):
            return self._call(node)
        raise _NoFold()

    def _index(self, node):
        if isinstance(node, ast.Slice):
            parts = [None if part is None else self.fold(part) for part in (node.lower, node.upper, node.step)]
            if not all(part is None or (isinstance(part, int) and not isinstance(part, bool)) for part in parts):
                raise _NoFold()
            return slice(*parts)
        index = self.fold(node)
        if not isinstance(index, int):
            raise _NoFold()
        return index

    @staticmethod
    def _binary(op, left, right):
        sequences = (str, bytes, list, tuple)
        if isinstance(op, ast.Mult):
            count = right if isinstance(left, sequences) else left if isinstance(right, sequences) else None
            if count is not None:
                sequence = left if isinstance(left, sequences) else right
                if not isinstance(count, int) or count * len(sequence) > _MAX_TEXT:
                    raise _NoFold()
            return left * right
        if isinstance(op, ast.Add):
            return left + right
        if isinstance(left, sequences) or isinstance(right, sequences):
            raise _NoFold()  # no "%" formatting: a width can be made huge
        if isinstance(op, ast.Sub):
            return left - right
        if isinstance(op, ast.Div):
            return left / right
        if isinstance(op, ast.FloorDiv):
            return left // right
        if isinstance(op, ast.Mod):
            return left % right
        if isinstance(op, ast.Pow):
            if isinstance(left, int) and isinstance(right, int):
                if right > 0 and abs(left) > 1 and right * max(abs(left).bit_length(), 1) > _MAX_BITS:
                    raise _NoFold()
            return left ** right
        if isinstance(op, ast.LShift):
            if not isinstance(right, int) or right > _MAX_BITS:
                raise _NoFold()
            return left << right
        if isinstance(op, ast.RShift):
            return left >> right
        if isinstance(op, ast.BitOr):
            return left | right
        if isinstance(op, ast.BitAnd):
            return left & right
        if isinstance(op, ast.BitXor):
            return left ^ right
        raise _NoFold()

    def _call(self, node):
        if any(keyword.arg is None for keyword in node.keywords) or any(
                isinstance(arg, ast.Starred) for arg in node.args):
            raise _NoFold()
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in _STRING_METHODS and not node.keywords:
            try:
                receiver = self.fold(func.value)
            except _NoFold:
                receiver = None
            if isinstance(receiver, (str, bytes)):
                args = [self.fold(arg) for arg in node.args]
                if func.attr in ("zfill", "center", "ljust", "rjust") and (
                        not args or not isinstance(args[0], int) or args[0] > _MAX_TEXT):
                    raise _NoFold()
                if func.attr == "expandtabs":
                    raise _NoFold()
                return getattr(receiver, func.attr)(*args)
        name = _call_name(func)
        if name is None:
            raise _NoFold()
        args = [self.fold(arg) for arg in node.args]
        keywords = {keyword.arg: self.fold(keyword.value) for keyword in node.keywords}
        simple = {"len": len, "ord": ord, "chr": chr, "abs": abs, "round": round, "min": min,
                  "max": max, "sum": sum, "pow": pow, "str": str}
        if name in simple:
            if name == "pow" and len(args) >= 2:
                return self._binary(ast.Pow(), args[0], args[1]) if len(args) == 2 else pow(*args)
            if name == "str" and (len(args) != 1 or not isinstance(args[0], (int, float, str))):
                raise _NoFold()
            return simple[name](*args, **keywords)
        if name in ("int", "float", "complex", "Decimal", "decimal.Decimal", "Fraction", "fractions.Fraction"):
            for arg in args:
                if isinstance(arg, (str, bytes)):
                    _number_text(arg)
            kind = {"int": int, "float": float, "complex": complex}.get(name)
            if kind is None:
                kind = Decimal if name.endswith("Decimal") else Fraction
            return kind(*args, **keywords)
        module, _, member = name.partition(".")
        if module == "math" and member in _MATH_FUNCTIONS and not keywords:
            if member in ("factorial", "comb", "perm") and any(
                    not isinstance(arg, int) or arg > 1000 for arg in args):
                raise _NoFold()
            if member == "pow":
                return math.pow(*args)
            return getattr(math, member)(*args)
        raise _NoFold()


# ---------------------------------------------------------------- the walk


def _word(name, definition):
    """True when ``name`` is a whole word of the definition ("e" in "e.g." is not)."""
    pattern = rf"(?<![\w.]){re.escape(name.casefold())}(?!\w|\.\w)"
    return re.search(pattern, _normalise(definition).casefold()) is not None


def _is_dunder(name):
    return name.startswith("__") and name.endswith("__") and len(name) > 4


class _Walk:
    def __init__(self, text, definition):
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.definition = definition
        self.stated = _stated(definition)
        self.folder = _Folder()
        self.found = []
        self.argv_ok = set()
        self.named_imports = {}
        self.argv_names = set()
        self.named_nodes = set()
        self.flagged = set()

    def is_argv(self, node):
        return ((isinstance(node, ast.Attribute) and node.attr == "argv" and isinstance(node.value, ast.Name)
                 and node.value.id == "sys") or (isinstance(node, ast.Name) and node.id in self.argv_names))

    # -- reporting

    def _column(self, node):
        line = self.lines[node.lineno - 1] if 0 < node.lineno <= len(self.lines) else ""
        return len(line.encode("utf-8")[:node.col_offset].decode("utf-8", "replace")) + 1

    def report(self, node, kind, value):
        if kind in ("outside_source", "dynamic"):
            self.flagged.add(id(node))
        literal = ast.get_source_segment(self.text, node) or ""
        self.found.append({"line": node.lineno, "column": self._column(node), "kind": kind,
                           "literal": literal, "value": value})

    # -- the walk

    def visit(self, node):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(
                node.value.value, (str, bytes)):
            return  # a docstring or other statement-level text: no effect on the value
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            self.imports(node)
            return
        if isinstance(node, ast.expr):
            self.flags(node)
        for child in ast.iter_child_nodes(node):
            self.visit(child)

    def flags(self, node):
        if isinstance(node, ast.Name):
            if _is_dunder(node.id) and node.id != "__name__":
                self.report(node, "outside_source" if node.id == "__file__" else "dynamic", node.id)
            elif node.id in _REFLECTION:
                self.report(node, "dynamic", node.id)
            elif node.id in self.named_imports:
                self.named_nodes.add(id(node))
                if not _word(self.named_imports[node.id], self.definition):
                    self.report(node, "named_constant", self.named_imports[node.id])
            elif self.is_argv(node) and id(node) not in self.argv_ok:
                self.report(node, "outside_source", "sys.argv")
        elif isinstance(node, ast.Attribute):
            base = node.value
            if _is_dunder(node.attr):
                self.report(node, "outside_source" if node.attr == "__file__" else "dynamic", node.attr)
            elif node.attr in _PATH_ATTRIBUTES:
                self.report(node, "outside_source", node.attr)
            elif node.attr in _NAMED and isinstance(base, (ast.Name, ast.Attribute)) and (
                    ast.unparse(base) in _NAMED_MODULES or getattr(base, "attr", None) == "constants"):
                self.named_nodes.add(id(node))
                if not _word(node.attr, self.definition):
                    self.report(node, "named_constant", node.attr)
            elif isinstance(base, ast.Name) and base.id == "sys" and node.attr in _SYS_DYNAMIC:
                self.report(node, "dynamic", "sys." + node.attr)
            elif isinstance(base, ast.Name) and base.id == "sys" and node.attr in _SYS_NUMBERS:
                self.named_nodes.add(id(node))
                if not _word(node.attr, self.definition):
                    self.report(node, "named_constant", node.attr)
            elif self.is_argv(node) and id(node) not in self.argv_ok:
                self.report(node, "outside_source", "sys.argv")
        elif isinstance(node, ast.Subscript) and self.is_argv(node.value):
            try:
                index = self.folder.fold(node.slice)
            except _NoFold:
                index = None
            self.argv_ok.add(id(node.value))  # reported here, as a whole, if at all
            if not (isinstance(index, int) and not isinstance(index, bool) and index in (1, 2)):
                self.report(node, "outside_source", "sys.argv")
        elif isinstance(node, ast.Call):
            name = _call_name(node.func)
            short = name.rpartition(".")[2] if name else None
            if short in _OPENERS and node.args:
                try:
                    target = self.folder.fold(node.args[0])
                except _NoFold:
                    target = None
                if isinstance(target, (str, bytes)):
                    self.report(node.args[0], "outside_source", "path")

    def imports(self, node):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
            for alias in node.names:
                if any(_is_dunder(part) for part in alias.name.split(".")):
                    self.report(node, "dynamic", alias.name)
        else:
            modules = [node.module or ""]
            for alias in node.names:
                if alias.name in _REFLECTION or (_is_dunder(alias.name) and alias.name != "__name__"):
                    self.report(node, "dynamic", alias.name)
                elif alias.name in _FROM_OUTSIDE:
                    self.report(node, "outside_source", alias.name)
        for module in modules:
            top = module.split(".")[0]
            if top in _DYNAMIC_MODULES:
                self.report(node, "dynamic", module)
            elif top in _OUTSIDE_MODULES:
                self.report(node, "outside_source", module)

    def run(self, tree):
        # Names bound by "from math import pi" or "from sys import argv", collected first so a
        # use above the import line is seen too.
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    bound = alias.asname or alias.name
                    if (node.module in _NAMED_MODULES and alias.name in _NAMED) or (
                            node.module == "sys" and alias.name in _SYS_NUMBERS):
                        self.named_imports[bound] = alias.name
                    elif node.module == "sys" and alias.name == "argv":
                        self.argv_names.add(bound)
        self.visit(tree)
        return self.found


# ---------------------------------------------------------------- values that do not come from the data
#
# The second pass interprets the script abstractly. Every expression gets one of these
# values; nothing of the script is run. Real Python is only ever called on constants, through
# the fixed list of pure operations in ``_pure_call`` and ``_pure_method``, with size guards.


class _Data:
    """Derived from the request (the rows), or from something Jarvis treats as data."""

    __slots__ = ()


class _Neutral:
    """Not a value: a file handle, a function wrapper, an exception, None returned by print."""

    __slots__ = ()


class _Opaque:
    """Built without the data, but Jarvis cannot work out what it is. ``failed`` marks a
    value whose working out raises a Python error on known values (``1 / 0``): the script
    stops there when run, so the value never reaches a result."""

    __slots__ = ("failed",)

    def __init__(self, failed=False):
        self.failed = failed


class _Const:
    """Built without the data and worked out: one of ``values`` (at most ``_MAX_CHOICES``)."""

    __slots__ = ("values",)

    def __init__(self, values):
        self.values = tuple(values)


class _Obj:
    """A real standard-library module, function, class or object, looked at but never run."""

    __slots__ = ("real",)

    def __init__(self, real):
        self.real = real


class _Func:
    __slots__ = ("node", "env", "defaults", "kw_defaults")

    def __init__(self, node, env, defaults, kw_defaults):
        self.node, self.env, self.defaults, self.kw_defaults = node, env, defaults, kw_defaults


class _Class:
    __slots__ = ("env",)

    def __init__(self, env):
        self.env = env


class _Argv:
    __slots__ = ()


DATA, NEUTRAL, OPAQUE, FAILED, ARGV = _Data(), _Neutral(), _Opaque(), _Opaque(True), _Argv()
OUTSIDE = _Opaque()     # read from outside the script and its inputs: already reported by the first pass

_MAX_CHOICES = 16       # possible values one constant may have (after a branch or a loop)
_MAX_UNROLL = 256       # iterations Jarvis works through in a loop over a constant
_MAX_STEPS = 400_000    # expressions evaluated in all; a bigger script is not checkable
_MAX_CALL_DEPTH = 6     # nested calls of the script's own functions worked out
_WORD_RE = re.compile(r"\w*[^\W\d_]\w*")   # a word: letters, digits and "_", with a letter
_INTROSPECTED = {"math", "cmath", "string", "statistics", "datetime", "decimal", "fractions", "collections",
                 "itertools", "functools", "operator", "bisect", "heapq", "re", "json", "calendar", "sys",
                 "os", "pathlib", "csv", "io", "typing", "numbers", "textwrap", "unicodedata", "copy",
                 "enum", "dataclasses", "array", "struct"}
_SCALARS = (bool, int, float, complex, str, bytes, Decimal, Fraction)
_COMPARE_METHODS = {"startswith", "endswith", "find", "rfind", "index", "rindex", "count", "removeprefix",
                    "removesuffix", "replace", "split", "rsplit", "partition", "rpartition", "strip", "lstrip",
                    "rstrip"}
_SEARCHED_BY_DATA = _COMPARE_METHODS | {"get", "pop", "setdefault"}
_PATTERN_METHODS = {"match", "search", "fullmatch", "findall", "finditer", "sub", "subn", "split"}
_MUTATORS = {"append", "extend", "insert", "add", "update", "setdefault", "pop", "popitem", "remove",
             "discard", "clear", "sort", "reverse", "appendleft", "extendleft", "rotate", "intersection_update",
             "difference_update", "symmetric_difference_update", "write", "writelines"}
_NEUTRAL_METHODS = {"write", "writelines", "close", "flush"}   # on a file handle; reading it is not neutral
_SAFE_ATTRIBUTES = {"year", "month", "day", "hour", "minute", "second", "microsecond", "days", "seconds",
                    "microseconds", "real", "imag", "numerator", "denominator", "pattern", "flags", "max", "min",
                    "resolution", "fold"}
_CONST_METHODS = {
    str: _STRING_METHODS - {"expandtabs", "translate"} | {
        "find", "rfind", "index", "rindex", "count", "startswith", "endswith", "isdigit", "isalpha", "isalnum",
        "isnumeric", "isdecimal", "isspace", "islower", "isupper", "istitle", "splitlines", "isascii"},
    list: {"index", "count", "copy"}, tuple: {"index", "count"},
    dict: {"get", "keys", "values", "items", "copy"},
    set: {"union", "intersection", "difference", "symmetric_difference", "issubset", "issuperset", "isdisjoint",
          "copy"},
    int: {"bit_length", "bit_count", "as_integer_ratio", "conjugate", "is_integer"},
    float: {"is_integer", "as_integer_ratio", "conjugate", "hex"},
    Fraction: {"limit_denominator", "as_integer_ratio", "is_integer"},
    Decimal: {"to_integral_value", "as_integer_ratio", "is_integer", "adjusted", "sqrt", "exp", "ln", "log10"},
    _dt.date: {"toordinal", "isoformat", "weekday", "isoweekday", "isocalendar", "replace", "strftime", "ctime"},
    _dt.datetime: {"toordinal", "isoformat", "weekday", "isoweekday", "isocalendar", "replace", "strftime", "date",
                   "time", "ctime"},
    _dt.time: {"isoformat", "replace", "strftime"},
    _dt.timedelta: {"total_seconds"},
}
_CONST_METHODS[bytes] = _CONST_METHODS[str] - {"encode", "isdecimal", "isnumeric", "casefold", "format"} | {"decode"}
_CONST_METHODS[frozenset] = _CONST_METHODS[set]
_TRANSPARENT = (ast.Compare, ast.BoolOp, ast.IfExp, ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Slice,
                ast.Starred, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_DISPLAY = (list, tuple, set, frozenset, dict)


def _pure_builtins():
    import builtins as _builtins
    names = ("len", "ord", "chr", "int", "float", "complex", "abs", "round", "min", "max", "sum", "pow", "str",
             "bool", "divmod", "hex", "oct", "bin", "list", "tuple", "set", "frozenset", "sorted", "reversed",
             "range", "enumerate", "zip", "dict", "repr", "ascii", "any", "all", "bytes", "format")
    return {getattr(_builtins, name) for name in names}


def _pure_functions():
    import calendar
    import collections
    import json
    import operator
    import statistics
    import string
    import unicodedata
    found = set(_pure_builtins())
    found |= {value for name, value in vars(math).items() if callable(value) and not name.startswith("_")}
    found |= {getattr(statistics, name) for name in (
        "mean", "fmean", "median", "median_low", "median_high", "median_grouped", "mode", "multimode", "pstdev",
        "pvariance", "stdev", "variance", "geometric_mean", "harmonic_mean", "quantiles")}
    found |= {_dt.date, _dt.datetime, _dt.time, _dt.timedelta, Decimal, Fraction, collections.Counter,
              collections.OrderedDict, json.loads, json.dumps, string.capwords, re.compile, re.escape}
    found |= {getattr(calendar, name) for name in ("isleap", "leapdays", "monthrange", "weekday")}
    found |= {getattr(unicodedata, name) for name in ("numeric", "digit", "decimal", "name", "lookup",
                                                      "normalize", "category")}
    found |= {getattr(operator, name) for name in (
        "add", "sub", "mul", "truediv", "floordiv", "mod", "pow", "neg", "pos", "abs", "lshift", "rshift",
        "and_", "or_", "xor", "invert", "index", "concat", "getitem", "contains", "countOf", "indexOf", "eq",
        "ne", "lt", "le", "gt", "ge", "not_", "truth")}
    return found


def _neutral_functions():
    import builtins as _builtins
    import collections
    import functools
    import io as _io
    import json
    import operator
    import sys
    found = {_builtins.open, _builtins.print, _builtins.iter, _builtins.object, _builtins.isinstance,
             _builtins.issubclass, _builtins.callable, _io.open, json.dump, functools.lru_cache, functools.partial,
             functools.wraps, functools.cmp_to_key, operator.itemgetter, operator.attrgetter,
             operator.methodcaller, collections.defaultdict, collections.deque, sys.exit}
    cache = getattr(functools, "cache", None)
    return found | ({cache} if cache else set())


_PURE = _pure_functions()
_NEUTRAL_CALLS = _neutral_functions()
_PLAIN_DECORATORS = {staticmethod, classmethod, property} | {
    function for function in _NEUTRAL_CALLS if getattr(function, "__name__", "") in ("lru_cache", "cache")}
_PURE_CLASS_METHODS = {"fromisoformat", "fromordinal", "strptime", "combine", "fromisocalendar", "fromkeys"}
_OPERATOR_OPS = {"add": ast.Add, "sub": ast.Sub, "mul": ast.Mult, "truediv": ast.Div, "floordiv": ast.FloorDiv,
                 "mod": ast.Mod, "pow": ast.Pow, "lshift": ast.LShift, "rshift": ast.RShift, "and_": ast.BitAnd,
                 "or_": ast.BitOr, "xor": ast.BitXor, "concat": ast.Add}


class _TooBig(Exception):
    pass


def _key(value):
    try:
        return (type(value).__name__, repr(value))
    except Exception:  # noqa: BLE001 - a repr that fails is just another key
        return (type(value).__name__, id(value))


def _const(values):
    unique = {}
    for value in values:
        unique.setdefault(_key(value), value)
    if len(unique) > _MAX_CHOICES:
        return OPAQUE
    return _Const(unique.values())


def _size_ok(value, depth=0):
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return value.bit_length() <= _MAX_BITS
    if isinstance(value, Fraction):
        return value.numerator.bit_length() <= _MAX_BITS and value.denominator.bit_length() <= _MAX_BITS
    if isinstance(value, (str, bytes)):
        return len(value) <= _MAX_TEXT
    if isinstance(value, (list, tuple, set, frozenset, dict)):
        if len(value) > _MAX_TEXT:
            return False
        if depth < 2:
            items = list(value.items()) if isinstance(value, dict) else value
            return all(_size_ok(item, depth + 1) for item in items)
    return True


def _settle(value):
    """A result of a pure call as a plain value: iterators and views become lists."""
    if isinstance(value, (range, map, filter, zip, enumerate, reversed, type({}.keys()), type({}.values()),
                          type({}.items()))) or hasattr(value, "__next__"):
        out = []
        for item in value:
            out.append(item)
            if len(out) > _MAX_TEXT:
                raise _NoFold()
        value = out
    if not _size_ok(value):
        raise _NoFold()
    return value


def _unary(op, value):
    if isinstance(op, ast.Not):
        return not value
    if isinstance(value, (str, bytes, list, tuple, dict, set, frozenset)):
        raise _NoFold()
    if isinstance(op, ast.USub):
        return -value
    if isinstance(op, ast.UAdd):
        return +value
    if isinstance(op, ast.Invert):
        return ~value
    raise _NoFold()


def _binary(op, left, right):
    if isinstance(op, ast.Pow) and isinstance(right, int) and right > 64 and isinstance(left, (int, Fraction)):
        if not isinstance(left, bool) and abs(left) not in (0, 1):
            size = max(abs(left.numerator if isinstance(left, Fraction) else left).bit_length(),
                       abs(left.denominator).bit_length() if isinstance(left, Fraction) else 1, 1)
            if right * size > _MAX_BITS:
                raise _NoFold()
    if isinstance(op, ast.Add) and isinstance(left, (str, bytes, list, tuple)) and (
            len(left) + len(right) > _MAX_TEXT):
        raise _NoFold()
    return _Folder._binary(op, left, right)


def _identity(left, right):
    """``is`` is worked out only against None, True, False and Ellipsis; any other identity
    depends on how Python stores the values, which Jarvis does not copy."""
    if any(side is None or side is True or side is False or side is Ellipsis for side in (left, right)):
        return left is right
    raise _NoFold()


_COMPARE = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b, ast.Lt: lambda a, b: a < b,
            ast.LtE: lambda a, b: a <= b, ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
            ast.Is: lambda a, b: _identity(a, b), ast.IsNot: lambda a, b: not _identity(a, b), ast.In: lambda a, b: a in b,
            ast.NotIn: lambda a, b: a not in b}


def _ordered_from_set(result, inputs):
    """True when ``result`` has an order that came from iterating a set: Python's order, not fixed."""
    if not isinstance(result, (list, tuple, str, bytes, dict)):
        return False
    return any(isinstance(item, (set, frozenset)) or (
        isinstance(item, (list, tuple)) and any(isinstance(part, (set, frozenset)) for part in item))
        for item in inputs)


def _pure_call(real, args, kwargs):
    result = _pure_call_inner(real, args, kwargs)
    import builtins as _builtins
    if real is not _builtins.sorted and _ordered_from_set(result, list(args) + list(kwargs.values())):
        raise _NoFold()
    return result


def _pure_call_inner(real, args, kwargs):
    for value in list(args) + list(kwargs.values()):
        if not _size_ok(value):
            raise _NoFold()
    name = getattr(real, "__name__", "")
    import builtins as _builtins
    import operator
    if real in (_builtins.int, _builtins.float, _builtins.complex, Decimal, Fraction):
        for arg in args:
            if isinstance(arg, (str, bytes)):
                _number_text(arg)
    if real is _builtins.pow and len(args) == 2:
        return _binary(ast.Pow(), args[0], args[1])
    if real in (_builtins.str, _builtins.repr, _builtins.ascii, _builtins.format) and args and not isinstance(
            args[0], _SCALARS + (_dt.date, _dt.time, _dt.timedelta)):
        raise _NoFold()
    if real is _builtins.format and len(args) > 1 and any(int(part) > _MAX_TEXT
                                                           for part in re.findall(r"\d+", str(args[1]))):
        raise _NoFold()
    if real is _builtins.range and len(range(*args)) > _MAX_TEXT:
        raise _NoFold()
    if real is _builtins.bytes and args and isinstance(args[0], int):
        raise _NoFold()
    if getattr(real, "__module__", None) == "math" or real in (math.factorial, math.comb, math.perm):
        if name in ("factorial", "comb", "perm") and any(not isinstance(arg, int) or arg > 1000 for arg in args):
            raise _NoFold()
        if name == "prod" and (not args or len(args[0]) > 256):
            raise _NoFold()
    if getattr(operator, name, None) is real and name in _OPERATOR_OPS and len(args) == 2:
        return _binary(_OPERATOR_OPS[name](), args[0], args[1])
    return _settle(real(*args, **kwargs))


def _is_pure(real):
    try:
        if real in _PURE:
            return True
    except TypeError:
        return False
    owner = getattr(real, "__self__", None)
    return owner in (_dt.date, _dt.datetime, _dt.time, _dt.timedelta, dict) and getattr(
        real, "__name__", "") in _PURE_CLASS_METHODS


def _is_neutral(real):
    try:
        if real in _NEUTRAL_CALLS:
            return True
    except TypeError:
        return False
    return isinstance(real, type) and issubclass(real, BaseException)


def _pure_method(receiver, name, args, kwargs):
    allowed = next((names for kind, names in _CONST_METHODS.items() if type(receiver) is kind), None)
    if allowed is None:
        allowed = next((names for kind, names in _CONST_METHODS.items() if isinstance(receiver, kind)), set())
    if name not in allowed:
        raise _NoFold()
    for value in list(args) + list(kwargs.values()):
        if not _size_ok(value):
            raise _NoFold()
    if name in ("zfill", "center", "ljust", "rjust") and (not args or not isinstance(args[0], int)
                                                          or args[0] > _MAX_TEXT):
        raise _NoFold()
    if name == "replace" and isinstance(receiver, (str, bytes)) and len(args) >= 2:
        hits = receiver.count(args[0]) if args[0] else len(receiver) + 1
        if len(receiver) + hits * len(args[1]) > _MAX_TEXT:
            raise _NoFold()
    if name == "join" and isinstance(receiver, (str, bytes)) and args:
        items = list(args[0]) if isinstance(args[0], (list, tuple, set, frozenset, str, bytes, dict)) else None
        if items is None or len(receiver) * len(items) + sum(len(item) for item in items
                                                              if isinstance(item, (str, bytes))) > _MAX_TEXT:
            raise _NoFold()
    if name == "strftime" and (not args or len(args[0]) > 200):
        raise _NoFold()
    result = _settle(getattr(receiver, name)(*args, **kwargs))
    if _ordered_from_set(result, [receiver] + list(args) + list(kwargs.values())):
        raise _NoFold()
    return result


def _classify(real):
    """A real standard-library object as an abstract value: constants are values, the rest objects."""
    if isinstance(real, _SCALARS + (_dt.date, _dt.time, _dt.timedelta, re.Pattern)):
        return _Const((real,))
    if isinstance(real, (tuple, frozenset, list, dict, set)) and _size_ok(real):
        try:
            return _Const((type(real)(real) if not isinstance(real, tuple) else real,))
        except TypeError:
            return _Obj(real)
    if real is None:
        return _Const((None,))
    return _Obj(real)


def _texts(value):
    """Text inside a constant that a comparison with the data would test."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, bytes):
        return [value.decode("latin-1")]
    if isinstance(value, re.Pattern):
        pattern = value.pattern if isinstance(value.pattern, str) else value.pattern.decode("latin-1")
        pattern = re.sub(r"\(\?P?<[^>]*>|\(\?[A-Za-z]+\)|\\[A-Za-z]|\[[^\]]*\]", " ", pattern)
        return [pattern]
    if isinstance(value, dict):
        return [text for key in value for text in _texts(key) if isinstance(key, (str, bytes))]
    if isinstance(value, (list, tuple, set, frozenset)):
        return [text for item in value if isinstance(item, (str, bytes, re.Pattern)) for text in _texts(item)]
    return []


class _Env:
    __slots__ = ("vars", "parent", "module")

    def __init__(self, parent=None, values=None):
        self.vars = dict(values or {})
        self.parent = parent
        self.module = parent.module if parent is not None else self

    def copy(self):
        twin = _Env(self.parent, self.vars)
        twin.module = self.module
        return twin

    def lookup(self, name):
        env = self
        while env is not None:
            if name in env.vars:
                return env.vars[name], env
            env = env.parent
        return None, None


def _raises(*values):
    return any(isinstance(value, _Opaque) and value.failed for value in values)


def _child_values(node, values):
    """The values last worked out for the parts of ``node``."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.expr):
            yield values.get(id(child))
        elif isinstance(child, ast.comprehension):
            yield values.get(id(child.iter))


def _join(left, right):
    if left is None or _raises(left):
        return right
    if right is None or left is right or _raises(right):
        return left
    if isinstance(left, _Data) or isinstance(right, _Data):
        return DATA
    if left is OUTSIDE or right is OUTSIDE:
        return OUTSIDE
    if isinstance(left, _Opaque) or isinstance(right, _Opaque):
        return OPAQUE
    if isinstance(left, _Const) and isinstance(right, _Const):
        return _const(left.values + right.values)
    if isinstance(left, _Obj) and isinstance(right, _Obj) and left.real is right.real:
        return left
    if isinstance(left, _Neutral) and isinstance(right, _Neutral):
        return NEUTRAL
    return OPAQUE


def _same(left, right):
    if left is right:
        return True
    if isinstance(left, _Const) and isinstance(right, _Const):
        return {_key(value) for value in left.values} == {_key(value) for value in right.values}
    if isinstance(left, _Obj) and isinstance(right, _Obj):
        return left.real is right.real
    return type(left) is type(right) and isinstance(left, (_Data, _Neutral, _Opaque))


def _join_envs(target, *others):
    names = set(target.vars)
    for other in others:
        names |= set(other.vars)
    for name in names:
        value = target.vars.get(name)
        for other in others:
            value = _join(value, other.vars.get(name))
        target.vars[name] = value


def _exits(statements):
    """True when a loop body can leave early (break, continue, return, yield) outside nested scopes."""
    stack = list(statements)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Break, ast.Continue, ast.Return, ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def _has_yield(node):
    stack = list(node.body) if isinstance(node.body, list) else [node.body]
    while stack:
        item = stack.pop()
        if isinstance(item, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(item))
    return False


def _root_name(node):
    while isinstance(node, (ast.Subscript, ast.Attribute, ast.Call, ast.Starred)):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


class _Analysis:
    """Works out, without running the script, every value that does not come from the data."""

    def __init__(self, text, definition, named_nodes, flagged=frozenset()):
        self.text = text
        self.lines = text.splitlines(keepends=True)
        self.stated = _stated(definition)
        self.words = set(_WORD_RE.findall(_normalise(definition).casefold()))
        self.named_nodes = named_nodes
        self.flagged = flagged
        self.found = []
        self.quiet = 0
        self.values = {}
        self.reporting = True
        self.steps = 0
        self.depth = 0
        self.control = 0          # > 0 inside a loop over the data or a branch on the data
        self.returns = []
        self.deferred = []
        self.unknown_star = False
        self.saw_data_test = False
        self.analysed = set()
        self.shared = set()

    # ------------------------------------------------------------ reporting

    def _column(self, node):
        line = self.lines[node.lineno - 1] if 0 < node.lineno <= len(self.lines) else ""
        return len(line.encode("utf-8")[:node.col_offset].decode("utf-8", "replace")) + 1

    def _source(self, node):
        return ast.get_source_segment(self.text, node) or ""

    def report(self, node, kind, value):
        self.found.append({"line": node.lineno, "column": self._column(node), "kind": kind,
                           "literal": self._source(node), "value": value})

    def check_value(self, node, value):
        for item in value.values:
            if isinstance(item, bool) or item is None:
                continue
            if isinstance(item, (int, float, complex, Decimal, Fraction)):
                for shown in _unstated_numbers(item, self.stated):
                    self.report(node, "number", shown)
            elif isinstance(item, (str, bytes)):
                text = item.decode("latin-1") if isinstance(item, bytes) else item
                for number in _text_numbers(text):
                    if not _is_trivial(number) and number not in self.stated:
                        self.report(node, "string_digits", _show(number))
            elif isinstance(item, re.Pattern):
                for text in _texts(item):
                    for number in _text_numbers(text):
                        if not _is_trivial(number) and number not in self.stated:
                            self.report(node, "string_digits", _show(number))
            elif isinstance(item, (_dt.date, _dt.time, _dt.timedelta)):
                if isinstance(item, _dt.timedelta):
                    parts = [item.days, item.seconds, item.microseconds]
                else:
                    parts = [int(piece) for piece in re.findall(r"\d+", item.isoformat())]
                for part in parts:
                    number = Fraction(part)
                    if not _is_trivial(number) and abs(number) not in self.stated:
                        self.report(node, "number", _show(part))

    def compared(self, node, value):
        """Report text in a constant that the script compares with the data."""
        if not self.reporting or not isinstance(value, _Const):
            return
        for item in value.values:
            for text in _texts(item):
                words = _WORD_RE.findall(_normalise(text).casefold())
                if words and not set(words) <= self.words:
                    self.report(node, "compared_text", text)

    def walk(self, node, position="value"):
        if node is None or id(node) in self.named_nodes:
            return
        value = self.values.get(id(node))
        transparent = isinstance(node, _TRANSPARENT) or (
            isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not))
        if isinstance(value, _Const) and position != "func" and not transparent:
            if not any(isinstance(item, _DISPLAY) for item in value.values):
                self.check_value(node, value)
                return
        elif isinstance(value, _Opaque) and position == "value" and not transparent:
            # Reported once, at the largest expression; its literals are still checked below. A
            # value whose source is already reported (a path, reflection) is not reported twice.
            if not self.quiet and not value.failed and value is not OUTSIDE:
                self.report(node, "dynamic", " ".join(self._source(node).split())[:80] or "a value")
            self.quiet += 1
            try:
                self._descend(node, position)
            finally:
                self.quiet -= 1
            return
        self._descend(node, position)

    def _descend(self, node, position):
        if isinstance(node, ast.Lambda):
            return
        if isinstance(node, ast.Call):
            self.walk(node.func, "func")
            for arg in node.args:
                self.walk(arg)
            for keyword in node.keywords:
                self.walk(keyword.value)
            return
        if isinstance(node, (ast.Attribute, ast.Subscript)):
            self.walk(node.value, "func" if position == "func" and isinstance(node, ast.Attribute) else "base")
            if isinstance(node, ast.Subscript):
                self.walk(node.slice)
            return
        if isinstance(node, ast.FormattedValue):
            self.walk(node.value)
            self.walk(node.format_spec)
            return
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            for generator in node.generators:
                self.walk(generator.iter)
            return  # the element and the conditions are checked as they are worked out
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self.walk(child)
            elif isinstance(child, ast.keyword):
                self.walk(child.value)

    def check_statement(self, node):
        if not self.reporting:
            return
        if isinstance(node, ast.Expr):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, (str, bytes)):
                return  # a docstring or other statement-level text
            self.walk(node.value, "discard")
            return
        skip = {"body", "orelse", "finalbody", "handlers", "cases", "annotation", "returns", "type_comment",
                "type_params", "names", "name", "module", "level"}
        for field, value in ast.iter_fields(node):
            if field in skip:
                continue
            items = value if isinstance(value, list) else [value]
            for item in items:
                if isinstance(item, ast.expr):
                    self.walk(item, "target" if field in ("targets", "target") and isinstance(
                        item, (ast.Name, ast.Tuple, ast.List)) else "value")
                elif isinstance(item, ast.arguments):
                    for default in item.defaults + [d for d in item.kw_defaults if d is not None]:
                        self.walk(default)
                elif isinstance(item, ast.withitem):
                    self.walk(item.context_expr)
                    self.walk(item.optional_vars, "target")
                elif isinstance(item, ast.keyword):
                    self.walk(item.value)

    # ------------------------------------------------------------ expressions

    def eval(self, node, env):
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise _TooBig()
        method = getattr(self, "e_" + type(node).__name__, None)
        value = method(node, env) if method else self.e_generic(node, env)
        parts = list(_child_values(node, self.values))
        if not isinstance(node, (ast.IfExp, ast.BoolOp, ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp,
                                 ast.GeneratorExp, ast.NamedExpr, ast.Name)) and _raises(*parts):
            value = FAILED  # a part raises, so the whole never exists
        elif id(node) in self.flagged or (not isinstance(value, (_Data, _Func, _Class)) and any(
                part is OUTSIDE for part in parts)):
            value = OUTSIDE  # built from a value the first pass reported (a path, the environment)
        self.values[id(node)] = value
        return value

    def e_generic(self, node, env):
        values = [self.eval(child, env) for child in ast.iter_child_nodes(node) if isinstance(child, ast.expr)]
        return DATA if any(isinstance(value, _Data) for value in values) else OPAQUE

    def e_Constant(self, node, env):
        if node.value is Ellipsis:
            return NEUTRAL
        return _Const((node.value,))

    def e_Name(self, node, env):
        if node.id == "__name__":
            return _Const(("__main__",))
        value, _ = env.lookup(node.id)
        if node.id in self.shared and not isinstance(value, (_Data, _Func, _Class, _Obj)):
            return OPAQUE  # also assigned through "global" or "nonlocal": Jarvis does not follow which value is current
        if value is not None:
            return value
        import builtins as _builtins
        if hasattr(_builtins, node.id) and not node.id.startswith("_"):
            return _Obj(getattr(_builtins, node.id))
        # Unbound: a NameError when run, unless a star import of an unknown module bound it.
        return OPAQUE if self.unknown_star else DATA

    def _attribute(self, base, name):
        if isinstance(base, _Data):
            return DATA
        if isinstance(base, _Obj):
            if name.startswith("_"):
                return OPAQUE
            real = base.real
            import sys as _sys
            if real is _sys:
                if name == "argv":
                    return ARGV
                if name in _SYS_NUMBERS:
                    return _classify(getattr(_sys, name))
                return NEUTRAL if name in ("stdout", "stderr", "exit") else OPAQUE
            try:
                return _classify(getattr(real, name))
            except Exception:  # noqa: BLE001 - an attribute that is not there is unknown
                return OPAQUE
        if isinstance(base, _Const):
            if len(base.values) == 1 and name in _SAFE_ATTRIBUTES:
                try:
                    return _classify(getattr(base.values[0], name))
                except AttributeError:
                    return FAILED
            return OPAQUE
        if isinstance(base, _Class):
            value, _ = base.env.lookup(name)
            return value if value is not None else OPAQUE
        return OPAQUE

    def e_Attribute(self, node, env):
        return self._attribute(self.eval(node.value, env), node.attr)

    def e_Subscript(self, node, env):
        base = self.eval(node.value, env)
        index = self.eval(node.slice, env)
        if isinstance(base, _Argv):
            if isinstance(index, _Const) and index.values == (2,):
                return NEUTRAL
            return DATA
        if isinstance(base, _Data) or isinstance(index, _Data):
            if isinstance(index, _Data) and isinstance(base, _Const):
                self.compared(node.value, base)
            return DATA
        if isinstance(base, _Const) and isinstance(index, _Const):
            return self.combine(lambda container, key: _settle(container[key]), base, index)
        if isinstance(base, _Class):
            return OPAQUE
        return OPAQUE

    def e_Slice(self, node, env):
        parts = [None if part is None else self.eval(part, env) for part in (node.lower, node.upper, node.step)]
        if any(isinstance(part, _Data) for part in parts):
            return DATA
        if all(part is None or isinstance(part, _Const) for part in parts):
            consts = [part if part is not None else _Const((None,)) for part in parts]
            return self.combine(lambda *pieces: slice(*pieces), *consts)
        return OPAQUE

    def combine(self, function, *values):
        """Apply a pure function to every combination of constant values."""
        choices = 1
        for value in values:
            choices *= len(value.values)
        if choices > _MAX_CHOICES:
            return OPAQUE
        results = []
        for combination in itertools.product(*(value.values for value in values)):
            try:
                results.append(function(*combination))
            except (_NoFold, RecursionError, MemoryError, OverflowError):
                return OPAQUE
            except (ArithmeticError, ValueError, TypeError, IndexError, KeyError, AttributeError,
                    InvalidOperation, UnicodeError, LookupError, re.error):
                return FAILED
        return _const(results)

    def e_BinOp(self, node, env):
        left, right = self.eval(node.left, env), self.eval(node.right, env)
        op = node.op
        if isinstance(left, _Data) and isinstance(right, _Data) and ast.dump(node.left) == ast.dump(node.right):
            identity = {ast.Sub: 0, ast.BitXor: 0, ast.Mod: 0, ast.FloorDiv: 1, ast.Div: 1.0}.get(type(op))
            if identity is not None:
                return _Const((identity,))
        if isinstance(op, ast.Mult) and any(isinstance(side, _Const) and all(
                isinstance(item, (int, float)) and item == 0 for item in side.values) for side in (left, right)):
            return _Const((0,))
        if isinstance(op, ast.Pow) and isinstance(right, _Const) and all(
                isinstance(item, (int, float)) and item == 0 for item in right.values):
            return _Const((1,))
        if isinstance(left, _Data) or isinstance(right, _Data):
            if isinstance(op, (ast.BitAnd, ast.BitOr, ast.Sub, ast.BitXor)):
                for side, other in ((node.left, left), (node.right, right)):
                    if isinstance(other, _Const):
                        self.compared(side, other)
            return DATA
        if isinstance(left, _Const) and isinstance(right, _Const):
            return self.combine(lambda a, b: _binary(op, a, b), left, right)
        return OPAQUE

    def e_UnaryOp(self, node, env):
        operand = self.eval(node.operand, env)
        if isinstance(operand, _Data):
            return DATA
        if isinstance(operand, _Const):
            return self.combine(lambda value: _unary(node.op, value), operand)
        return OPAQUE

    def e_BoolOp(self, node, env):
        values = [self.eval(item, env) for item in node.values]
        if any(isinstance(value, _Data) for value in values):
            return DATA
        if all(isinstance(value, _Const) for value in values):
            is_and = isinstance(node.op, ast.And)

            def pick(*items):
                for item in items[:-1]:
                    if bool(item) != is_and:
                        return item
                return items[-1]
            return self.combine(pick, *values)
        return OPAQUE

    def e_Compare(self, node, env):
        operands = [node.left] + list(node.comparators)
        values = [self.eval(item, env) for item in operands]
        for index, op in enumerate(node.ops):
            for this, other in ((index, index + 1), (index + 1, index)):
                if isinstance(values[this], _Data) and isinstance(values[other], _Const):
                    self.compared(operands[other], values[other])
        if any(isinstance(value, _Data) for value in values):
            if (len(node.ops) == 1 and isinstance(node.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE))
                    and ast.dump(node.left) == ast.dump(node.comparators[0])):
                return _Const((True,))
            return DATA
        if all(isinstance(value, _Const) for value in values):
            ops = node.ops

            def chain(*items):
                return all(_COMPARE[type(op)](items[i], items[i + 1]) for i, op in enumerate(ops))
            return self.combine(chain, *values)
        return OPAQUE

    def e_IfExp(self, node, env):
        test = self.eval(node.test, env)
        if isinstance(test, _Data):
            self.saw_data_test = True
        body, orelse = self.eval(node.body, env), self.eval(node.orelse, env)
        if isinstance(test, _Const) and len(test.values) == 1:
            return body if test.values[0] else orelse
        return _join(body, orelse)

    def e_NamedExpr(self, node, env):
        value = self.eval(node.value, env)
        self.bind(node.target, value, env)
        return value

    def _sequence(self, elements, env, kind):
        values, starred = [], []
        for element in elements:
            value = self.eval(element, env)
            if isinstance(element, ast.Starred):
                if isinstance(value, _Const) and len(value.values) == 1 and isinstance(
                        value.values[0], (str, bytes, list, tuple, set, frozenset, dict)):
                    starred.append(len(values))
                    values.append(value)
                    continue
                return DATA if isinstance(value, _Data) else OPAQUE
            values.append(value)
        if any(isinstance(value, _Data) for value in values):
            return DATA
        if not all(isinstance(value, _Const) for value in values):
            return OPAQUE

        def build(*items):
            out = []
            for position, item in enumerate(items):
                out.extend(item) if position in starred else out.append(item)
            return _settle(kind(out))
        return self.combine(build, *values)

    def e_List(self, node, env):
        return self._sequence(node.elts, env, list)

    def e_Tuple(self, node, env):
        return self._sequence(node.elts, env, tuple)

    def e_Set(self, node, env):
        return self._sequence(node.elts, env, set)

    def e_Dict(self, node, env):
        keys = [None if key is None else self.eval(key, env) for key in node.keys]
        values = [self.eval(value, env) for value in node.values]
        everything = [key for key in keys if key is not None] + values
        if any(isinstance(value, _Data) for value in everything):
            return DATA
        if not all(isinstance(value, _Const) for value in everything):
            return OPAQUE
        layout = [key is None for key in keys]
        flat = [item for key, value in zip(keys, values) for item in ((value,) if key is None else (key, value))]

        def build(*items):
            out, position = {}, 0
            for spread in layout:
                if spread:
                    out.update(items[position])
                    position += 1
                else:
                    out[items[position]] = items[position + 1]
                    position += 2
            return _settle(out)
        return self.combine(build, *flat)

    def e_JoinedStr(self, node, env):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(_Const((value.value,)))
                continue
            inner = self.eval(value.value, env)
            spec = self.eval(value.format_spec, env) if value.format_spec is not None else _Const(("",))
            self.values[id(value)] = inner
            if isinstance(inner, _Data) or isinstance(spec, _Data):
                parts.append(DATA)
                continue
            if not (isinstance(inner, _Const) and isinstance(spec, _Const)):
                parts.append(OPAQUE)
                continue
            conversion = value.conversion

            def render(item, form, conversion=conversion):
                if not isinstance(item, _SCALARS + (_dt.date, _dt.time, _dt.timedelta)) and item is not None:
                    raise _NoFold()
                if any(int(piece) > _MAX_TEXT for piece in re.findall(r"\d+", form)):
                    raise _NoFold()
                if conversion == ord("r"):
                    item = repr(item)
                elif conversion == ord("s"):
                    item = str(item)
                elif conversion == ord("a"):
                    item = ascii(item)
                return format(item, form)
            parts.append(self.combine(render, inner, spec))
        if any(isinstance(part, _Data) for part in parts):
            return DATA
        if not all(isinstance(part, _Const) for part in parts):
            return OPAQUE
        return self.combine(lambda *pieces: _settle("".join(pieces)), *parts)

    def e_Lambda(self, node, env):
        defaults = [self.eval(default, env) for default in node.args.defaults]
        kw_defaults = [None if d is None else self.eval(d, env) for d in node.args.kw_defaults]
        function = _Func(node, env, defaults, kw_defaults)
        if self.reporting:
            inner = _Env(env, {name: DATA for name in self._parameters(node.args)})
            self.eval(node.body, inner)
            self.walk(node.body)
        return function

    @staticmethod
    def _parameters(arguments):
        names = [arg.arg for arg in arguments.posonlyargs + arguments.args + arguments.kwonlyargs]
        names += [arg.arg for arg in (arguments.vararg, arguments.kwarg) if arg is not None]
        return names

    # comprehensions

    def _comprehension(self, node, env, kind):
        results, state = [], {"data": False, "opaque": False}
        budget = [_MAX_UNROLL]
        elements = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]

        def run(index, scope):
            if index == len(node.generators):
                values = [self.eval(element, scope) for element in elements]
                if self.reporting:
                    for element in elements:
                        self.walk(element)
                if any(isinstance(value, _Data) for value in values):
                    state["data"] = True
                elif all(isinstance(value, _Const) and len(value.values) == 1 for value in values):
                    results.append(tuple(value.values[0] for value in values))
                else:
                    state["opaque"] = True
                return
            generator = node.generators[index]
            iterable = self.eval(generator.iter, scope if index else env)
            if self.reporting and index:
                self.walk(generator.iter)
            items = self._items(iterable)
            if items is None or len(items) > budget[0]:
                state["data" if isinstance(iterable, _Data) else "opaque"] = True
                inner = _Env(scope)
                self.bind(generator.target, DATA if isinstance(iterable, _Data) else OPAQUE, inner)
                saved = self.control
                self.control += isinstance(iterable, _Data)
                for condition in generator.ifs:
                    self.eval(condition, inner)
                    if self.reporting:
                        self.walk(condition)
                run(index + 1, inner)
                self.control = saved
                return
            budget[0] -= len(items)
            for item in items:
                inner = _Env(scope)
                self.bind(generator.target, _Const((item,)), inner)
                keep = True
                for condition in generator.ifs:
                    test = self.eval(condition, inner)
                    if self.reporting:
                        self.walk(condition)
                    if isinstance(test, _Data):
                        state["data"] = True
                    elif isinstance(test, _Const) and len(test.values) == 1:
                        keep = keep and bool(test.values[0])
                    else:
                        state["opaque"] = True
                if keep:
                    run(index + 1, inner)
        run(0, _Env(env))
        if state["data"]:
            return DATA
        if state["opaque"]:
            return OPAQUE
        try:
            if kind is dict:
                return _Const((_settle({key: value for key, value in results}),))
            return _Const((_settle(kind(item[0] for item in results)),))
        except _NoFold:
            return OPAQUE
        except TypeError:
            return FAILED

    def e_ListComp(self, node, env):
        return self._comprehension(node, env, list)

    def e_GeneratorExp(self, node, env):
        return self._comprehension(node, env, list)

    def e_SetComp(self, node, env):
        return self._comprehension(node, env, set)

    def e_DictComp(self, node, env):
        return self._comprehension(node, env, dict)

    @staticmethod
    def _items(value):
        """The items of a constant to loop over, in Python's order; None when that order is not fixed."""
        if not isinstance(value, _Const) or len(value.values) != 1:
            return None
        item = value.values[0]
        if isinstance(item, (set, frozenset)):
            return None   # the order of a set is Python's, not Jarvis's
        if isinstance(item, (str, bytes, list, tuple, dict, range)):
            items = list(item)
            return items if len(items) <= _MAX_TEXT else None
        return None

    # calls

    def _arguments(self, node, env):
        args, kwargs, spread = [], {}, False
        for arg in node.args:
            value = self.eval(arg, env)
            if isinstance(arg, ast.Starred):
                items = self._items(value)
                if items is None:
                    spread = DATA if isinstance(value, _Data) else OPAQUE
                    args.append(value)
                    continue
                args.extend(_Const((item,)) for item in items)
                continue
            args.append(value)
        for keyword in node.keywords:
            value = self.eval(keyword.value, env)
            if keyword.arg is None:
                if isinstance(value, _Const) and len(value.values) == 1 and isinstance(value.values[0], dict):
                    kwargs.update({key: _Const((item,)) for key, item in value.values[0].items()})
                else:
                    spread = DATA if isinstance(value, _Data) else OPAQUE
                continue
            kwargs[keyword.arg] = value
        return args, kwargs, spread

    def _taint_arguments(self, node, env, data):
        """A call that may change its arguments: their constant containers are no longer known."""
        for arg in list(node.args) + [keyword.value for keyword in node.keywords]:
            name = _root_name(arg)
            if name is None:
                continue
            value, _ = env.lookup(name)
            if isinstance(value, _Const) and any(isinstance(item, (list, dict, set)) or hasattr(item, "__dict__")
                                                 for item in value.values):
                self.mutate(name, env, data)

    def mutate(self, name, env, data):
        current, home = env.lookup(name)
        if home is None:
            return
        tainted = DATA if (data or self.control or isinstance(current, _Data)) else OPAQUE
        objects = [item for item in current.values if isinstance(item, (list, dict, set))] if isinstance(
            current, _Const) else []
        home.vars[name] = tainted
        if objects:
            scope = env
            while scope is not None:
                for other, value in list(scope.vars.items()):
                    if isinstance(value, _Const) and any(
                            item is target or (isinstance(item, (list, tuple, dict)) and any(
                                part is target for part in (item.values() if isinstance(item, dict) else item)))
                            for item in value.values for target in objects):
                        scope.vars[other] = tainted
                scope = scope.parent

    def e_Call(self, node, env):
        func = node.func
        if isinstance(func, ast.Attribute):
            receiver = self.eval(func.value, env)
            self.values[id(func)] = receiver
            args, kwargs, spread = self._arguments(node, env)
            everything = [receiver] + args + list(kwargs.values())
            data = any(isinstance(value, _Data) for value in everything) or isinstance(spread, _Data)
            name = func.attr
            if isinstance(receiver, _Data) and name in _COMPARE_METHODS:
                for arg_node, value in zip(node.args, args):
                    self.compared(arg_node, value)
            if isinstance(receiver, _Const) and data:
                if name in _SEARCHED_BY_DATA:
                    self.compared(func.value, receiver)
                if name in _PATTERN_METHODS and any(isinstance(item, re.Pattern) for item in receiver.values):
                    self.compared(func.value, receiver)
            root = _root_name(func.value)
            if name in _MUTATORS and root is not None and not isinstance(receiver, _Obj):
                self.mutate(root, env, data)
            if isinstance(receiver, _Obj):
                if name.startswith("_"):
                    return DATA if data else OPAQUE
                target = self._attribute(receiver, name)
                return self._call_value(node, env, target, args, kwargs, spread)
            if isinstance(receiver, _Class):
                target = self._attribute(receiver, name)
                return self._call_value(node, env, target, args, kwargs, spread)
            if data:
                return DATA
            if spread:
                return OPAQUE
            if isinstance(receiver, _Const) and all(isinstance(value, _Const) for value in args + list(
                    kwargs.values())):
                names = list(kwargs)

                def method(item, *rest):
                    return _pure_method(item, name, rest[:len(args)], dict(zip(names, rest[len(args):])))
                return self.combine(method, receiver, *args, *kwargs.values())
            if isinstance(receiver, _Neutral) and name in _NEUTRAL_METHODS:
                return NEUTRAL
            return OPAQUE
        target = self.eval(func, env)
        args, kwargs, spread = self._arguments(node, env)
        return self._call_value(node, env, target, args, kwargs, spread)

    def _call_value(self, node, env, target, args, kwargs, spread):
        values = args + list(kwargs.values())
        data = any(isinstance(value, _Data) for value in values) or isinstance(spread, _Data)
        if isinstance(target, _Func):
            if spread:
                return DATA if data else OPAQUE
            self._taint_arguments(node, env, data)
            return self._call_user(target, args, kwargs, data)
        if isinstance(target, _Obj):
            real = target.real
            self._compare_call(node, real, args, kwargs)
            pure = _is_pure(real)
            if not pure and not _is_neutral(real):
                self._taint_arguments(node, env, data)
            if data:
                return DATA
            if spread:
                return OPAQUE
            if pure and all(isinstance(value, _Const) for value in values):
                names = list(kwargs)

                def call(*items):
                    return _pure_call(real, items[:len(args)], dict(zip(names, items[len(args):])))
                return self.combine(call, *args, *kwargs.values())
            if _is_neutral(real):
                return NEUTRAL
            return OPAQUE
        if isinstance(target, _Class):
            self._taint_arguments(node, env, data)
            return DATA if data else OPAQUE
        self._taint_arguments(node, env, data)
        return DATA if data or isinstance(target, _Data) else OPAQUE

    def _compare_call(self, node, real, args, kwargs):
        """Text a standard function compares with the data: re.match(pattern, row), min(row, "x")."""
        if not any(isinstance(value, _Data) for value in args + list(kwargs.values())):
            return
        import builtins as _builtins
        import operator
        name = getattr(real, "__name__", "")
        module = getattr(real, "__module__", "") or ""
        owner = getattr(real, "__objclass__", None)
        compare = (module in ("re", "_sre") and name in _PATTERN_METHODS) or (
            real in (_builtins.min, _builtins.max, _builtins.sorted)) or (
            getattr(operator, name, None) is real and name in ("eq", "ne", "lt", "le", "gt", "ge", "contains",
                                                                "countOf", "indexOf")) or (
            owner in (str, bytes) and name in _COMPARE_METHODS)
        if not compare:
            return
        for arg_node, value in zip(node.args, args):
            if isinstance(value, _Const):
                if module in ("re", "_sre"):
                    patterns = [re.compile(item) if isinstance(item, (str, bytes)) and len(item) <= 1000 else item
                                for item in value.values]
                    self.compared(arg_node, _Const(patterns))
                else:
                    self.compared(arg_node, value)

    def _call_user(self, function, args, kwargs, data):
        if self.depth >= _MAX_CALL_DEPTH:
            return DATA if data else OPAQUE
        node = function.node
        arguments = node.args
        scope = _Env(function.env)
        positional = arguments.posonlyargs + arguments.args
        defaults = dict(zip([arg.arg for arg in positional[len(positional) - len(function.defaults):]],
                            function.defaults))
        for index, parameter in enumerate(positional):
            if index < len(args):
                scope.vars[parameter.arg] = args[index]
            elif parameter.arg in kwargs:
                scope.vars[parameter.arg] = kwargs.pop(parameter.arg)
            else:
                scope.vars[parameter.arg] = defaults.get(parameter.arg, OPAQUE)
        extra = args[len(positional):]
        if arguments.vararg is not None:
            scope.vars[arguments.vararg.arg] = (DATA if any(isinstance(v, _Data) for v in extra) else
                                                self._sequence_of(extra))
        for parameter, default in zip(arguments.kwonlyargs, function.kw_defaults):
            scope.vars[parameter.arg] = kwargs.pop(parameter.arg, default if default is not None else OPAQUE)
        if arguments.kwarg is not None:
            scope.vars[arguments.kwarg.arg] = DATA if any(isinstance(v, _Data) for v in kwargs.values()) else (
                OPAQUE if kwargs else _Const(({},)))
        if _has_yield(node):
            return DATA if data else OPAQUE
        saved = self.reporting, self.control
        self.depth += 1   # the body is checked with these arguments too: a value made inside is reported
        self.returns.append([])
        try:
            if isinstance(node, ast.Lambda):
                result = self.eval(node.body, scope)
            else:
                self.exec_block(node.body, scope)
                result = None
                for value in self.returns[-1]:
                    result = _join(result, value)
                if not node.body or not isinstance(node.body[-1], ast.Return):
                    result = _join(result, _Const((None,)))
        finally:
            self.returns.pop()
            self.depth -= 1
            self.reporting, self.control = saved
        return result

    @staticmethod
    def _sequence_of(values):
        if all(isinstance(value, _Const) and len(value.values) == 1 for value in values):
            return _Const((tuple(value.values[0] for value in values),))
        return OPAQUE

    # ------------------------------------------------------------ statements

    def bind(self, target, value, env):
        if isinstance(target, ast.Name):
            env.vars[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            items = self._items(value) if isinstance(value, _Const) else None
            starred = [i for i, element in enumerate(target.elts) if isinstance(element, ast.Starred)]
            if items is not None and (len(items) == len(target.elts) or (starred and len(items) >= len(target.elts) - 1)):
                if starred:
                    position = starred[0]
                    after = len(target.elts) - position - 1
                    pieces = (items[:position] + [items[position:len(items) - after]]
                              + items[len(items) - after:])
                else:
                    pieces = items
                for element, item in zip(target.elts, pieces):
                    self.bind(element, _Const((item,)), env)
                return
            fallback = DATA if isinstance(value, _Data) else OPAQUE
            for element in target.elts:
                self.bind(element, fallback, env)
        elif isinstance(target, ast.Starred):
            self.bind(target.value, value, env)
        elif isinstance(target, (ast.Subscript, ast.Attribute)):
            self.eval(target.value, env)
            if isinstance(target, ast.Subscript):
                index = self.eval(target.slice, env)
                value = DATA if isinstance(index, _Data) else value
            root = _root_name(target)
            if root is not None:
                current, _ = env.lookup(root)
                if isinstance(current, _Obj):
                    env.vars[root] = OPAQUE  # a standard module or object changed by the script
                else:
                    self.mutate(root, env, isinstance(value, _Data))

    def exec_block(self, statements, env):
        for statement in statements:
            self.exec(statement, env)

    def exec(self, node, env):
        self.steps += 1
        if self.steps > _MAX_STEPS:
            raise _TooBig()
        method = getattr(self, "s_" + type(node).__name__, None)
        if method is None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    self.eval(child, env)
            self.check_statement(node)
            return
        method(node, env)

    def s_Expr(self, node, env):
        self.eval(node.value, env)
        self.check_statement(node)

    def s_Assign(self, node, env):
        value = self.eval(node.value, env)
        for target in node.targets:
            self.bind(target, value, env)
        self.check_statement(node)

    def s_AnnAssign(self, node, env):
        if node.value is not None:
            self.bind(node.target, self.eval(node.value, env), env)
        self.check_statement(node)

    def s_AugAssign(self, node, env):
        right = self.eval(node.value, env)
        if isinstance(node.target, ast.Name):
            current, _ = env.lookup(node.target.id)
            current = current if current is not None else self.e_Name(node.target, env)
            if isinstance(current, _Data) or isinstance(right, _Data):
                value = DATA
            elif isinstance(current, _Const) and isinstance(right, _Const):
                value = self.combine(lambda a, b: _binary(node.op, a, b), current, right)
            else:
                value = OPAQUE
            env.vars[node.target.id] = value
        else:
            self.bind(node.target, DATA if isinstance(right, _Data) else OPAQUE, env)
        self.check_statement(node)

    def s_Return(self, node, env):
        value = self.eval(node.value, env) if node.value is not None else _Const((None,))
        if self.returns:
            self.returns[-1].append(value)
        self.check_statement(node)

    def s_Delete(self, node, env):
        for target in node.targets:
            if isinstance(target, ast.Name):
                env.vars.pop(target.id, None)
            else:
                self.bind(target, OPAQUE, env)
        self.check_statement(node)

    def s_Import(self, node, env):
        for alias in node.names:
            top = alias.name.split(".")[0]
            module = OUTSIDE if id(node) in self.flagged else self._module(alias.name if alias.asname else top)
            env.vars[alias.asname or top] = module

    def s_ImportFrom(self, node, env):
        module = self._module(node.module) if node.module and not node.level else OPAQUE
        for alias in node.names:
            if alias.name == "*":
                if isinstance(module, _Obj):
                    for name in dir(module.real):
                        if not name.startswith("_"):
                            env.vars[name] = self._attribute(module, name)
                else:
                    self.unknown_star = True
                continue
            value = self._attribute(module, alias.name) if isinstance(module, _Obj) else OPAQUE
            if isinstance(value, _Opaque) and isinstance(module, _Obj):
                value = self._module(f"{node.module}.{alias.name}")
            if id(node) in self.flagged:
                value = OUTSIDE
            env.vars[alias.asname or alias.name] = value

    @staticmethod
    def _module(name):
        if not name or name.split(".")[0] not in _INTROSPECTED:
            return OPAQUE
        import importlib
        try:
            return _Obj(importlib.import_module(name))
        except Exception:  # noqa: BLE001 - a module that is not there is unknown
            return OPAQUE

    def s_FunctionDef(self, node, env):
        plain = True
        for decorator in node.decorator_list:
            value = self.eval(decorator, env)
            if not (isinstance(value, _Neutral) or (isinstance(value, _Obj) and value.real in _PLAIN_DECORATORS)):
                plain = False   # a decorator may replace the function: calling it is not worked out
        defaults = [self.eval(default, env) for default in node.args.defaults]
        kw_defaults = [None if d is None else self.eval(d, env) for d in node.args.kw_defaults]
        function = _Func(node, env, defaults, kw_defaults)
        env.vars[node.name] = function if plain else OPAQUE
        self.check_statement(node)
        if self.reporting and self.deferred:
            self.deferred[-1].append(function)

    s_AsyncFunctionDef = s_FunctionDef

    def s_ClassDef(self, node, env):
        for item in node.bases + [keyword.value for keyword in node.keywords] + node.decorator_list:
            self.eval(item, env)
        scope = _Env(env)
        self.scope(node.body, scope)
        env.vars[node.name] = _Class(scope)
        self.check_statement(node)

    def scope(self, statements, env):
        """Run a body, then the functions it defines, each with every parameter treated as data."""
        self.deferred.append([])
        self.exec_block(statements, env)
        pending = self.deferred.pop()
        for function in pending:
            if id(function.node) in self.analysed:
                continue
            self.analysed.add(id(function.node))
            self.analyse_function(function)

    def analyse_function(self, function):
        node = function.node
        inner = _Env(function.env, {name: DATA for name in self._parameters(node.args)})
        saved = self.control
        self.returns.append([])
        try:
            self.scope(node.body, inner)
        finally:
            self.returns.pop()
            self.control = saved

    def _branch(self, statements, env):
        twin = env.copy()
        self.exec_block(statements, twin)
        return twin

    def s_If(self, node, env):
        test = self.eval(node.test, env)
        self.check_statement(node)
        if isinstance(test, _Data):
            self.saw_data_test = True
        if isinstance(test, _Const) and len(test.values) == 1:
            taken, dead = (node.body, node.orelse) if test.values[0] else (node.orelse, node.body)
            if self.reporting and dead:
                self._branch(dead, env)  # checked for constants, its names discarded
            self.exec_block(taken, env)
            return
        self.control += isinstance(test, _Data)
        try:
            body = self._branch(node.body, env)
            orelse = self._branch(node.orelse, env)
        finally:
            self.control -= isinstance(test, _Data)
        _join_envs(body, orelse)
        env.vars = body.vars

    def _loop(self, env, run, widen):
        """A loop that cannot be worked through: names that change between rounds become ``widen``."""
        saved = self.reporting
        self.reporting = False
        try:
            first = env.copy()
            run(first)
            joined = env.copy()
            _join_envs(joined, first)
            second = joined.copy()
            run(second)
            for name, value in second.vars.items():
                if not _same(value, joined.vars.get(name)):
                    joined.vars[name] = _join(widen, _join(value, joined.vars.get(name)))
        finally:
            self.reporting = saved
        final = joined.copy()
        run(final)
        for name, value in final.vars.items():
            if not _same(value, joined.vars.get(name)):
                joined.vars[name] = _join(widen, _join(value, joined.vars.get(name)))
        env.vars = joined.vars

    def s_For(self, node, env):
        iterable = self.eval(node.iter, env)
        self.check_statement(node)
        items = self._items(iterable)
        if items is not None and len(items) <= _MAX_UNROLL and not _exits(node.body):
            for item in items:
                self.bind(node.target, _Const((item,)), env)
                self.exec_block(node.body, env)
            self.exec_block(node.orelse, env)
            return
        data = isinstance(iterable, _Data)

        def run(scope):
            self.bind(node.target, DATA if data else OPAQUE, scope)
            self.exec_block(node.body, scope)
        self.control += data
        try:
            self._loop(env, run, DATA if data else OPAQUE)
        finally:
            self.control -= data
        self.exec_block(node.orelse, env)

    s_AsyncFor = s_For

    def s_While(self, node, env):
        test = self.eval(node.test, env)
        self.check_statement(node)
        if isinstance(test, _Const) and len(test.values) == 1 and not _exits(node.body):
            rounds = 0
            while isinstance(test, _Const) and len(test.values) == 1 and test.values[0] and rounds < _MAX_UNROLL:
                self.exec_block(node.body, env)
                test = self.eval(node.test, env)
                rounds += 1
            if isinstance(test, _Const) and len(test.values) == 1 and not test.values[0]:
                self.exec_block(node.orelse, env)
                return
        saw = self.saw_data_test
        self.saw_data_test = isinstance(test, _Data)

        def run(scope):
            self.eval(node.test, scope)
            self.exec_block(node.body, scope)
        data = isinstance(test, _Data)
        self.control += data
        try:
            probe = env.copy()
            saved = self.reporting
            self.reporting = False
            try:
                run(probe)
            finally:
                self.reporting = saved
            data = data or self.saw_data_test
            self._loop(env, run, DATA if data else OPAQUE)
        finally:
            self.control -= isinstance(test, _Data)
            self.saw_data_test = saw
        self.exec_block(node.orelse, env)

    def s_With(self, node, env):
        for item in node.items:
            value = self.eval(item.context_expr, env)
            if item.optional_vars is not None:
                self.bind(item.optional_vars, value, env)
        self.check_statement(node)
        self.exec_block(node.body, env)

    s_AsyncWith = s_With

    def s_Try(self, node, env):
        before = env.copy()
        self.exec_block(node.body, env)
        branches = []
        for handler in node.handlers:
            twin = env.copy()
            _join_envs(twin, before)
            if handler.type is not None:
                self.eval(handler.type, twin)
                if self.reporting:
                    self.walk(handler.type)
            if handler.name:
                twin.vars[handler.name] = OPAQUE
            self.exec_block(handler.body, twin)
            branches.append(twin)
        self.exec_block(node.orelse, env)
        _join_envs(env, *branches)
        self.exec_block(node.finalbody, env)

    s_TryStar = s_Try

    def s_Raise(self, node, env):
        for part in (node.exc, node.cause):
            if part is not None:
                self.eval(part, env)
        self.check_statement(node)

    def s_Assert(self, node, env):
        self.eval(node.test, env)
        if node.msg is not None:
            self.eval(node.msg, env)
        self.check_statement(node)

    def s_Match(self, node, env):
        subject = self.eval(node.subject, env)
        self.check_statement(node)
        branches = []
        for case in node.cases:
            twin = env.copy()
            self._pattern(case.pattern, subject, twin)
            if case.guard is not None:
                self.eval(case.guard, twin)
                if self.reporting:
                    self.walk(case.guard)
            self.exec_block(case.body, twin)
            branches.append(twin)
        _join_envs(env, *branches)

    def _pattern(self, pattern, subject, env):
        for item in ast.walk(pattern):
            if isinstance(item, ast.MatchValue):
                value = self.eval(item.value, env)
                if self.reporting:
                    self.walk(item.value)
                if isinstance(subject, _Data):
                    self.compared(item.value, value)
            elif isinstance(item, ast.MatchMapping):
                for key in item.keys:
                    self.eval(key, env)
                    if self.reporting:
                        self.walk(key)
            for name in (getattr(item, "name", None), getattr(item, "rest", None)):
                if isinstance(name, str):
                    env.vars[name] = DATA if isinstance(subject, _Data) else OPAQUE

    def run(self, tree):
        self.shared = {name for node in ast.walk(tree) if isinstance(node, (ast.Global, ast.Nonlocal))
                       for name in node.names}
        module = _Env()
        self.returns.append([])
        self.scope(tree.body, module)
        return self.found


def _decode(source):
    if isinstance(source, str):
        return source
    if isinstance(source, (bytes, bytearray)):
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(bytes(source)).readline)
            return bytes(source).decode(encoding)
        except (SyntaxError, LookupError, UnicodeDecodeError):
            raise ValueError("The script is not readable Python source.") from None
    raise TypeError("source must be str or bytes.")


def unstated_constants(source, definition):
    """Constants in ``source`` (a script, str or bytes) that ``definition`` does not state.

    Pure: reads only its arguments and never runs the script. Returns the list described
    in the module docstring (empty when every constant is trivial or stated). Raises
    ``ValueError`` when ``source`` is not valid Python and ``TypeError`` when an argument
    is not text.
    """
    if not isinstance(definition, str):
        raise TypeError("definition must be str.")
    text = _decode(source)
    if text.startswith("\ufeff"):
        text = text[1:]
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        raise ValueError("The script is not valid Python.") from None
    try:
        walk = _Walk(text, definition)
        found = walk.run(tree)
        analysis = _Analysis(text, definition, walk.named_nodes, walk.flagged)
        try:
            found += analysis.run(tree)
        except _TooBig:
            found.append({"line": 1, "column": 1, "kind": "dynamic", "literal": "",
                          "value": "the script is too large to work through"})
    except RecursionError:
        raise ValueError("The script is nested too deeply to check.") from None
    unique = {}
    for item in found:
        item = {key: item[key] for key in ("line", "column", "kind", "literal", "value")}
        unique.setdefault((item["line"], item["column"], item["kind"], item["value"]), item)
    return [unique[key] for key in sorted(unique)]

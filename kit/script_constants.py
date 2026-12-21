"""Constants a calculation script uses that its plain-language definition does not state.

A computed claim is checked by a second, blind calculation written from the claim's
definition alone, and its receipt line shows that definition. A number written into the
script but not into the definition (a cut-off, a window, a rounding, a start date) reaches
neither. ``unstated_constants`` finds such numbers by reading the script's syntax tree; it
never runs the script.

The rule
--------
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

Stated limits: a literal check finds literals, not intent. It does not see a threshold
derived from the data, a value built by a function outside the folded set from trivial
literals (``date(2, 2, 2).toordinal()``, ``statistics.mean([1, 2])``), a number spelled in
letters and decoded by ordinary string code the folder does not evaluate, a path built at
run time from the request path by means not listed above, or the time and randomness. A
definition can also state a number without saying what it is for; the blind
recompute and the person reading the receipt judge the words.

Return value: a list of dicts, sorted by line and column::

    {"line": int,       # 1-based line of the constant in the script
     "column": int,     # 1-based character column
     "kind": str,       # one of KINDS
     "literal": str,    # the source text as written (a whole folded expression)
     "value": str}      # the number that is not stated, or the name

``number`` is a numeric constant (a literal or a folded expression), ``string_digits`` a
number found in text, ``named_constant`` a named numeric constant; ``outside_source`` and
``dynamic`` are described above. An empty list means every constant is trivial or stated.
"""
import ast
import codecs
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import io
import math
import re
import tokenize

from .receipts import NUMBER_TOKEN, _normalise, _tokens


TRIVIAL = frozenset({0, 1, 2})
KINDS = ("number", "string_digits", "named_constant", "outside_source", "dynamic")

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
                    "binascii", "zlib", "gzip", "bz2", "lzma", "codecs", "dis", "types", "runpy", "zipimport"}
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


def _token_numbers(token):
    """The numbers one definition token states (see the module docstring)."""
    if _DECIMAL.fullmatch(token):
        whole, _, part = token.partition(".")
        return {Fraction(int(whole)) + (Fraction(int(part), 10 ** len(part)) if part else 0)}
    if _THOUSANDS.fullmatch(token):
        return _token_numbers(token.replace(",", ""))
    return {Fraction(int(piece)) for piece in re.split(r"[.,]", token) if piece}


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
        text = str(number.numerator)
        return text if len(text) <= 40 else f"{Decimal(number.numerator):.12e}"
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

    def is_argv(self, node):
        return ((isinstance(node, ast.Attribute) and node.attr == "argv" and isinstance(node.value, ast.Name)
                 and node.value.id == "sys") or (isinstance(node, ast.Name) and node.id in self.argv_names))

    # -- reporting

    def _column(self, node):
        line = self.lines[node.lineno - 1] if 0 < node.lineno <= len(self.lines) else ""
        return len(line.encode("utf-8")[:node.col_offset].decode("utf-8", "replace")) + 1

    def report(self, node, kind, value):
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
            if self.constant(node):
                return
        for child in ast.iter_child_nodes(node):
            self.visit(child)

    def constant(self, node):
        """Check a maximal folded expression; True when it was one (its parts are then done)."""
        if isinstance(node, ast.Subscript) and self.is_argv(node.value):
            return False
        try:
            value = self.folder.fold(node)
        except _NoFold:
            return False
        if not isinstance(value, (int, float, complex, str, bytes, Decimal, Fraction)):
            return False  # a list or tuple: check the items one by one, so each is reported where it is written
        if isinstance(value, (str, bytes)):
            text = value.decode("latin-1") if isinstance(value, bytes) else value
            for number in _text_numbers(text):
                if not _is_trivial(number) and number not in self.stated:
                    self.report(node, "string_digits", _show(number))
            return True
        for shown in _unstated_numbers(value, self.stated):
            self.report(node, "number", shown)
        return True

    def flags(self, node):
        if isinstance(node, ast.Name):
            if _is_dunder(node.id) and node.id != "__name__":
                self.report(node, "outside_source" if node.id == "__file__" else "dynamic", node.id)
            elif node.id in _REFLECTION:
                self.report(node, "dynamic", node.id)
            elif node.id in self.named_imports and not _word(self.named_imports[node.id], self.definition):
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
                if not _word(node.attr, self.definition):
                    self.report(node, "named_constant", node.attr)
            elif isinstance(base, ast.Name) and base.id == "sys" and node.attr in _SYS_NUMBERS:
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
        unique = {(item["line"], item["column"], item["kind"], item["value"]): item for item in self.found}
        return [unique[key] for key in sorted(unique)]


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
        return _Walk(text, definition).run(tree)
    except RecursionError:
        raise ValueError("The script is nested too deeply to check.") from None

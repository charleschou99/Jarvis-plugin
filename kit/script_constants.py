"""Things in a calculation's program that its description does not mention: a list for the
person who is about to sign a claim. It reads the program text and never runs it. It never
refuses anything; ``kit/receipts.py`` shows what it finds as notes on the claim.

``unstated(code, description)`` returns one note per item, in program order:

``number_not_in_description``  a number literal other than 0, 1 and 2 (``-30`` counts as 30),
    or digits inside a text literal that are not part of a word (``"2031-03-06"`` gives
    2031, 3 and 6; ``"ret_20d"``, ``"q4"``, ``".4f"`` and ``"utf-8"`` give nothing), that
    the description does not state. The description states a number when one of its
    number tokens (``kit.receipts.NUMBER_TOKEN``, after HTML entities and NFKC) has that
    value: ``1,100``, ``1100`` and ``1100.0`` all state 1100; ``2031-03-06`` states 2031,
    3 and 6. Words and percentages are not read: "eleven hundred" states nothing.
``word_not_in_description``  a text literal the program compares the data with (``==``,
    ``!=``, ``in``, ``not in``, ``.startswith`` and the like) holding a word the
    description does not use (case ignored).
``reads_outside_inputs``  the program imports a module that reaches files, the network,
    other programs or encoded code, opens a file other than its request and result, or
    reads ``__file__`` or ``sys.argv[0]``.

Each note is ``{"note": str, "line": int, "literal": str, "value": number | str}``;
``line`` counts lines of the program as written (the chat wrapper's header is not
counted). Comments and docstrings are not read.

What this does not see, and why it is only a list: a number built at run time from the
data or from other numbers (``int(bool(rows))``, ``len("abcd")``), a library default
(``statistics.quantiles`` cuts into 4), the choice of a column, and any assumption that
is not a literal. A note says "look here"; an empty list says nothing.
"""
import ast
from decimal import Decimal
from fractions import Fraction
import html
import math
import re
import unicodedata

TRIVIAL = frozenset({0, 1, 2})
_TOKEN = re.compile(r"\d+(?:[.,]\d+)*")
_FREE_DIGITS = re.compile(r"(?<![^\W\d_])(?<!_)\d+(?:[.,]\d+)*(?![^\W\d_])(?!_)")
_ENCODING = re.compile(r"[A-Za-z]+[-_]?\d+(?:[-_]\d+)?")
_WORD = re.compile(r"[^\W\d_]+")
_DUNDER = re.compile(r"__\w+__")
_COMPARE_METHODS = {"startswith", "endswith", "find", "rfind", "index", "count", "removeprefix", "removesuffix"}
_OUTSIDE_MODULES = {"os", "pathlib", "socket", "urllib", "http", "subprocess", "requests", "sqlite3", "shutil",
                    "glob", "ctypes", "importlib", "inspect", "pickle", "marshal", "base64", "codecs", "zlib"}


def _plain(text):
    return unicodedata.normalize("NFKC", html.unescape(text))


def _numbers(token):
    """The numbers one token states: ``1,100`` and ``0.05`` as a whole, ``2031.03.06`` piece by piece."""
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", token):
        return {Fraction(token.replace(",", ""))}
    return {Fraction(int(piece)) for piece in re.split(r"[.,]", token) if piece}


def _covered(token, stated):
    """True when every number a token holds is trivial or stated."""
    return all(number in TRIVIAL or number in stated for number in _numbers(token))


def _stated(description):
    numbers = set()
    for token in _TOKEN.findall(_plain(description)):
        numbers |= _numbers(token)
    return numbers


def _docstrings(tree):
    return {id(node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}


def _compared_texts(node):
    """Text constants the data is compared with at this node."""
    if isinstance(node, ast.Compare):
        operands = [node.left, *node.comparators]
    elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
          and node.func.attr in _COMPARE_METHODS):
        operands = list(node.args[:1])
    else:
        return []
    found = []
    for operand in operands:
        items = operand.elts if isinstance(operand, (ast.Tuple, ast.List, ast.Set)) else [operand]
        found += [item for item in items if isinstance(item, ast.Constant) and isinstance(item.value, str)]
    return found


def _outside(node):
    if isinstance(node, ast.Import):
        return [item.name for item in node.names if item.name.split(".")[0] in _OUTSIDE_MODULES]
    if isinstance(node, ast.ImportFrom):
        return [node.module] if (node.module or "").split(".")[0] in _OUTSIDE_MODULES else []
    if isinstance(node, ast.Name) and node.id in ("__file__", "__import__", "eval", "exec", "getattr"):
        return [node.id]
    if (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
            and not (isinstance(node.slice, ast.Constant) and node.slice.value in (1, 2))):
        return ["sys.argv"]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "open" and node.args:
        target = node.args[0]
        if not (isinstance(target, ast.Subscript) and isinstance(target.value, ast.Attribute)
                and target.value.attr == "argv"):
            return ["open"]
    return []


def unstated(code, description, offset=0):
    """Notes for program text ``code`` (str or bytes) against ``description`` (module docstring).
    ``offset`` lines at the top (a wrapper header) are not counted. Unreadable text gives []."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return []
    stated = _stated(description if isinstance(description, str) else "")
    words = {word.casefold() for word in _WORD.findall(_plain(description or ""))}
    skip = _docstrings(tree)
    notes = []

    def note(code_, node, literal, value):
        notes.append(((getattr(node, "lineno", 1), getattr(node, "col_offset", 0)),
                      {"note": code_, "line": max(getattr(node, "lineno", 1) - offset, 1),
                       "literal": literal, "value": value}))

    negated = {id(node.operand) for node in ast.walk(tree)
               if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and id(node) not in skip:
            value = node.value
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                if not _covered(format(Decimal(repr(abs(value))), "f") if isinstance(value, float) else str(abs(value)),
                                stated):
                    note("number_not_in_description", node, ("-" if id(node) in negated else "") + repr(value),
                         -value if id(node) in negated else value)
            elif isinstance(value, str) and not _ENCODING.fullmatch(value):
                for token in _FREE_DIGITS.findall(_plain(value)):
                    if not _covered(token, stated):
                        note("number_not_in_description", node, value, token)
        for constant in _compared_texts(node):
            if _DUNDER.fullmatch(constant.value):
                continue
            unknown = [word for word in _WORD.findall(_plain(constant.value)) if word.casefold() not in words]
            if unknown:
                note("word_not_in_description", constant, constant.value, constant.value)
        for name in _outside(node):
            note("reads_outside_inputs", node, name, name)
    return [item for _, item in sorted(notes, key=lambda pair: pair[0])]

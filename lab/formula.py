"""Formula guard. Standard library only: the loop imports this outside the .venv.

Qlib evals formulas, so nothing written by a proposer reaches it. `check` reads the
text with its own small grammar (no `ast`, no `eval`), checks every node, and returns
a new string built only from the constants in this file and plain numbers.
"""
import math
import re

FIELDS = ("open", "high", "low", "close", "volume", "quote_volume")
MAX_CHARS, MAX_NODES, MAX_DEPTH = 300, 40, 8
MAX_WINDOW, MAX_LOOKBACK = 120, 250
MAX_NESTING = 30  # brackets and signs while parsing, so hostile text cannot exhaust the stack
MAX_EXPONENT = 4
MIN_CONSTANT, MAX_CONSTANT = 1e-12, 1e12

# operator -> (argument kinds, smallest window with a usable answer, extra day read before the window)
# series: depends on data. any: series or number. cond: a comparison.
OPERATORS = {
    "Ref": (("series", "window"), 1, 1),
    "Delta": (("series", "window"), 1, 1),
    "Mean": (("series", "window"), 1, 0),
    "Sum": (("series", "window"), 1, 0),
    "Max": (("series", "window"), 1, 0),
    "Min": (("series", "window"), 1, 0),
    "Med": (("series", "window"), 1, 0),
    "Mad": (("series", "window"), 1, 0),
    "Rank": (("series", "window"), 1, 0),
    "EMA": (("series", "window"), 1, 0),
    "WMA": (("series", "window"), 1, 0),
    "Std": (("series", "window"), 2, 0),
    "Slope": (("series", "window"), 2, 0),
    "Rsquare": (("series", "window"), 3, 0),
    "Resi": (("series", "window"), 3, 0),
    "Skew": (("series", "window"), 3, 0),
    "Kurt": (("series", "window"), 4, 0),
    "Quantile": (("series", "window", "quantile"), 1, 0),
    "Corr": (("series", "series", "window"), 3, 0),
    "Cov": (("series", "series", "window"), 2, 0),
    "Abs": (("series",), None, 0),
    "Sign": (("series",), None, 0),
    "Log": (("series",), None, 0),
    "Power": (("series", "exponent"), None, 0),
    "Greater": (("any", "any"), None, 0),
    "Less": (("any", "any"), None, 0),
    "If": (("cond", "any", "any"), None, 0),
}
COMPARISONS = ("<=", ">=", "==", "!=", "<", ">")

_TOKEN = re.compile(
    r" *(?:(?P<number>(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)(?![0-9A-Za-z_.$])"
    r"|\$(?P<field>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<op><=|>=|==|!=|<|>|\+|-|\*(?!\*)|/(?!/)|\(|\)|,))"
)


class FormulaError(ValueError):
    """The formula is refused. The message says why."""


class _Node:
    """text: canonical form. kind: number, series or cond. literal: a bare number as typed."""

    __slots__ = ("text", "kind", "value", "literal", "nodes", "depth", "lookback")

    def __init__(self, text, kind, children=(), value=None, literal=False, lookback=0):
        self.text, self.kind, self.value, self.literal = text, kind, value, literal
        self.nodes = 1 + sum(c.nodes for c in children)
        self.depth = 1 + max((c.depth for c in children), default=0)
        self.lookback = lookback + max((c.lookback for c in children), default=0)
        if self.nodes > MAX_NODES:
            raise FormulaError(f"more than {MAX_NODES} parts")
        if self.depth > MAX_DEPTH:
            raise FormulaError(f"nested deeper than {MAX_DEPTH} levels")
        if self.lookback > MAX_LOOKBACK:
            raise FormulaError(f"reads back more than {MAX_LOOKBACK} days")


def _number(value, literal=False):
    if not math.isfinite(value) or (value != 0 and not MIN_CONSTANT <= abs(value) <= MAX_CONSTANT):
        raise FormulaError("a constant is out of range")
    if value == int(value):
        value = int(value)  # 1.0 and 1 are the same formula
    return _Node(repr(value), "number", value=value, literal=literal)


def _tokens(text):
    out, at = [], 0
    text = text.rstrip(" ")
    while at < len(text):
        match = _TOKEN.match(text, at)
        if not match:
            raise FormulaError(f"unexpected text at character {at + 1}")
        out.append((match.lastgroup, match.group(match.lastgroup)))
        at = match.end()
    return out + [("end", "")]


class _Parser:
    def __init__(self, text):
        self.tokens, self.at, self.nesting = _tokens(text), 0, 0

    def peek(self):
        return self.tokens[self.at][1] if self.tokens[self.at][0] == "op" else None

    def take(self, want=None):
        kind, text = self.tokens[self.at]
        if want is not None and (kind != "op" or text != want):
            raise FormulaError(f"expected '{want}' but found '{text or 'the end'}'")
        self.at += 1
        return kind, text

    def whole(self):
        node = self.comparison()
        if self.tokens[self.at][0] != "end":
            raise FormulaError(f"unexpected '{self.tokens[self.at][1]}'")
        return node

    def comparison(self):
        left = self.sum()
        if self.peek() not in COMPARISONS:
            return left
        op = self.take()[1]
        right = self.sum()
        if self.peek() in COMPARISONS:
            # Python would read a<b<c as (a<b and b<c), and Qlib would silently keep only b<c.
            raise FormulaError("chained comparison")
        left, right = _numeric(left), _numeric(right)
        _needs_data(op, left, right)
        return _Node(f"({left.text}{op}{right.text})", "cond", (left, right))

    def sum(self):
        node = self.product()
        while self.peek() in ("+", "-"):
            node = _arithmetic(node, self.take()[1], self.product())
        return node

    def product(self):
        node = self.unary()
        while self.peek() in ("*", "/"):
            node = _arithmetic(node, self.take()[1], self.unary())
        return node

    def unary(self):
        if self.peek() != "-":
            return self.atom()
        self.take()
        self.deeper()
        node = _numeric(self.unary())
        self.nesting -= 1
        if node.kind == "number":
            return _number(-node.value)
        return _arithmetic(_number(-1), "*", node)  # Qlib expressions have no unary minus

    def atom(self):
        kind, text = self.take()
        if kind == "number":
            whole = text.isdigit()
            if whole and len(text) > 1 and text[0] == "0":
                raise FormulaError("a number starts with 0")
            return _number(int(text) if whole else float(text), literal=whole)
        if kind == "field":
            if text not in FIELDS:
                raise FormulaError(f"unknown field ${text}")
            return _Node("$" + FIELDS[FIELDS.index(text)], "series")
        if kind == "name":
            return self.call(text)
        if (kind, text) == ("op", "("):
            self.deeper()
            node = self.comparison()
            self.take(")")
            self.nesting -= 1
            return node
        raise FormulaError(f"unexpected '{text or 'end'}'")

    def call(self, name):
        if name not in OPERATORS:
            raise FormulaError(f"unknown name {name}")
        kinds, smallest, extra = OPERATORS[name]
        self.take("(")
        self.deeper()
        args = [self.comparison()]
        while self.peek() == ",":
            self.take()
            args.append(self.comparison())
        self.take(")")
        self.nesting -= 1
        if len(args) != len(kinds):
            raise FormulaError(f"{name} takes {len(kinds)} arguments")
        lookback = 0
        for i, kind in enumerate(kinds):
            args[i] = _argument(name, kind, args[i], smallest)
            if kind == "window":
                lookback = args[i].value - 1 + extra
        if kinds == ("any", "any"):
            _needs_data(name, *args)
        inside = ",".join(a.text for a in args)
        return _Node(f"{name}({inside})", "series", args, lookback=lookback)

    def deeper(self):
        self.nesting += 1
        if self.nesting > MAX_NESTING:
            raise FormulaError("too many nested brackets")


def _numeric(node):
    """Qlib adds true and true to true, so a comparison used as a number is spelled out as 1 or 0."""
    if node.kind != "cond":
        return node
    return _Node(f"If({node.text},1,0)", "series", (node, _number(1), _number(0)))


def _needs_data(what, *args):
    if all(a.kind == "number" for a in args):
        raise FormulaError(f"{what} needs at least one data series, not only numbers")


def _arithmetic(left, op, right):
    left, right = _numeric(left), _numeric(right)
    _needs_data(op, left, right)
    if op == "/" and right.kind == "number" and right.value == 0:
        raise FormulaError("division by zero")
    return _Node(f"({left.text}{op}{right.text})", "series", (left, right))


def _argument(name, kind, node, smallest):
    if kind == "window":
        # Below 1 Qlib reads the future (Ref) or all history (0), and 0<N<1 means exponential smoothing.
        if not node.literal or type(node.value) is not int:
            raise FormulaError(f"the window of {name} must be a plain whole number from {smallest} to {MAX_WINDOW}. Anything else, such as -1, could look ahead at later days")
        if not smallest <= node.value <= MAX_WINDOW:
            raise FormulaError(f"the window of {name} must be from {smallest} to {MAX_WINDOW}")
        return node
    if kind == "quantile":
        if node.kind != "number" or not 0 <= node.value <= 1:
            raise FormulaError("a quantile must be a number from 0 to 1")
        return node
    if kind == "exponent":
        if node.kind != "number" or node.value == 0 or abs(node.value) > MAX_EXPONENT:
            raise FormulaError(f"an exponent must be a number up to {MAX_EXPONENT} in size, not 0")
        # Always a float: numpy refuses whole numbers raised to negative whole powers.
        return _Node(repr(float(node.value)), "number", value=node.value)
    if kind == "cond":
        if node.kind != "cond":
            raise FormulaError("the first argument of If must be a comparison")
        return node
    node = _numeric(node)
    if kind == "series" and node.kind != "series":
        raise FormulaError(f"{name} needs a data series, not a number")
    return node


def _read(text):
    if type(text) is not str:
        raise FormulaError("a formula must be text")
    if len(text) > MAX_CHARS:
        raise FormulaError(f"longer than {MAX_CHARS} characters")
    if not all(" " <= c <= "~" for c in text):
        raise FormulaError("only plain ASCII characters on one line are allowed")
    node = _numeric(_Parser(text).whole())
    if node.kind != "series":
        raise FormulaError("the formula uses no data")
    if len(node.text) > MAX_CHARS:
        raise FormulaError(f"longer than {MAX_CHARS} characters once written out in full")
    return node


def check(text):
    """Return the canonical formula, or raise FormulaError. check(check(x)) == check(x)."""
    return _read(text).text


def lookback(text):
    """Days of data before the signal day that the formula can read."""
    return _read(text).lookback

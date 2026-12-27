"""The guarded formula language of ``lab/formula.py`` over the columns of a panel: one row per instrument and period. Standard library only.

    evaluate("$carry - Mean($carry, 12)", rows, settings) -> {row number: Decimal or None}

Rows are numbered from 1 in the order they are given, as everywhere in ``kit``. ``settings`` are the settings of the method:
``instrument_column``, ``decision_column``, ``available_column`` (or null) and ``score_inputs``, the columns a formula may name.

Safe by construction. ``lab/formula.py`` reads the text with its own grammar and writes a canonical one from its own words and plain
numbers. This module reads only that text into a tree and walks it. Nothing is evaluated as code, and the work is counted before it is done:
for every instrument in every period of the panel, also where it has no row, because each part of a formula gets a place for it.

Point in time by construction. There is one column of time, the distinct decision times of the panel in order. Every operator
gets the values of one instrument up to and including the decision (``Ref``, ``Mean``, ``Std`` and so on), or the values of all
instruments at exactly that decision (``Rank``). None of them can be handed a later value. Only columns in ``score_inputs`` are
read, and a column with another part in the method, such as the return or the cost, is refused there.

A missing value gives None, never 0. A window counts periods and needs all of them, so a gap or the first periods of the panel give
None, and a period in which an instrument has no row counts as a gap. A row that became available only after its own decision is
missing for good. So is anything that is no number, such as a division by 0.
"""
from datetime import date, datetime
from decimal import Context, Decimal, InvalidOperation, localcontext
import re

from lab import formula as guard
from lab.formula import FormulaError

# The same operators as in ``lab/formula.py``, except that Rank compares instruments and takes no window.
ACROSS = "Rank"
WORDS = " ".join(guard.OPERATORS)
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# Values read by all operators together. That takes about half a minute at most. A panel of 300 periods and 20 instruments needs less than a twentieth of it.
MAX_WORK = 20_000_000
SLOW = {"Log": 20, "Power": 40}  # One of these takes as long as reading so many values.
# No signal is raised: a result that is no number becomes None in ``_clean``.
CONTEXT = Context(prec=28, traps=[])
ZERO, ONE = Decimal(0), Decimal(1)


# ---------------------------------------------------------------- the settings

def inputs(settings):
    """The columns that a formula may read, after checking that none of them has another part in the method."""
    found = settings.get("score_inputs") if isinstance(settings, dict) else None
    if not isinstance(found, list) or not found or any(not isinstance(name, str) for name in found) or len(set(found)) != len(found):
        raise ValueError("A formula needs score_inputs: a list of the different columns that it may read.")
    if unnamed := [name for name in found if not NAME.fullmatch(name)]:
        raise ValueError(f"A formula cannot name the score input {unnamed[0]!r}. Use letters, digits and underscores in the column name.")
    benchmark = settings.get("benchmark")
    parts = {value: name for name, value in settings.items() if name.endswith("_column") and isinstance(value, str)}
    if isinstance(benchmark, dict) and isinstance(benchmark.get("column"), str):
        parts[benchmark["column"]] = "benchmark"
    if taken := [name for name in found if name in parts]:
        raise ValueError(f"The column {taken[0]!r} is the method's {parts[taken[0]]}, so it cannot be a score input. A formula never reads returns, outcomes, costs or dates.")
    return tuple(found)


# ---------------------------------------------------------------- the text

class _Parser(guard._Parser):
    def __init__(self, text, columns):
        super().__init__(text)
        self.columns = columns

    def atom(self):
        kind, text = self.tokens[self.at]
        if kind != "field":
            return super().atom()
        if text not in self.columns:
            raise FormulaError(f"${text} is not a score input of this method. A formula can read {', '.join('$' + name for name in self.columns)}")
        self.take()
        return guard._Node("$" + self.columns[self.columns.index(text)], "series")

    def call(self, name):
        if name != ACROSS:
            return super().call(name)
        self.take("(")
        self.deeper()
        node = guard._argument(name, "series", self.comparison(), None)
        if self.peek() == ",":
            raise FormulaError("Rank takes one argument here. It compares the instruments of one period, so it has no window")
        self.take(")")
        self.nesting -= 1
        return guard._Node(f"{name}({node.text})", "series", (node,))


def _read(text, columns):
    if type(text) is not str:
        raise FormulaError("a formula must be text")
    if len(text) > guard.MAX_CHARS:
        raise FormulaError(f"longer than {guard.MAX_CHARS} characters")
    if not all(" " <= c <= "~" for c in text):
        raise FormulaError("only plain ASCII characters on one line are allowed")
    try:
        node = guard._numeric(_Parser(text, columns).whole())
    except FormulaError as problem:
        raise FormulaError(re.sub(r"\bdays\b", "periods", str(problem))) from None  # The grammar was written for daily prices.
    if node.kind != "series":
        raise FormulaError("the formula uses no data")
    if len(node.text) > guard.MAX_CHARS:
        raise FormulaError(f"longer than {guard.MAX_CHARS} characters once written out in full")
    return node


def check(text, columns):
    """Return the canonical formula, or raise FormulaError. check(check(x)) == check(x)."""
    return _read(text, tuple(columns)).text


def lookback(text, columns):
    """Periods before the decision that the formula reads. An instrument's first so many periods have no value."""
    return _read(text, tuple(columns)).lookback


def _tree(text):
    """The canonical text as nested tuples: ("number", Decimal), ("$", column) or (operator, part, ...)."""
    tokens, at = guard._tokens(text), 0

    def take():
        nonlocal at
        at += 1
        return tokens[at - 1]

    def part():
        kind, word = take()
        if kind == "number":
            return "number", Decimal(word)
        if word == "-":  # The canonical text has a sign only before a number.
            return "number", -Decimal(take()[1])
        if kind == "field":
            return "$", word
        if kind == "name":
            take()
            found = [word, part()]
            while take()[1] == ",":
                found.append(part())
            return tuple(found)
        first = part()
        sign = take()[1]
        found = sign, first, part()
        take()
        return found
    return part()


# ---------------------------------------------------------------- the operators

def _clean(value):
    return value if value is not None and value.is_finite() else None


def _mean(values):
    return sum(values, ZERO) / len(values)


def _spread(values, others=None):
    """The sum of the squared distances from the mean, or of the products of two series."""
    others = others or values
    if min(values) == max(values) or min(others) == max(others):
        return ZERO  # Rounding would leave a trace, and a ratio of two such traces looks like a number.
    middle, other = _mean(values), _mean(others)
    return sum(((a - middle) * (b - other) for a, b in zip(values, others)), ZERO)


def _deviation(values):
    return (_spread(values) / (len(values) - 1)).sqrt()


def _quantile(values, share):
    ranked, place = sorted(values), share * (len(values) - 1)
    low = int(place)
    high = min(low + 1, len(values) - 1)
    return ranked[low] + (ranked[high] - ranked[low]) * (place - low)


def _weighted(values, weights):
    return sum((value * weight for value, weight in zip(values, weights)), ZERO) / sum(weights, ZERO)


def _count(size):
    return [Decimal(number) for number in range(1, size + 1)]


def _slope(values):
    times = _count(len(values))
    return _spread(times, values) / _spread(times)


def _rsquare(values):
    times = _count(len(values))
    return _spread(times, values) ** 2 / (_spread(times) * _spread(values))


def _residual(values):
    return values[-1] - _mean(values) - _slope(values) * (len(values) - _mean(_count(len(values))))


def _moment(values, power):
    middle, wide = _mean(values), _deviation(values)
    return sum((((value - middle) / wide) ** power for value in values), ZERO)


def _skew(values):
    size = Decimal(len(values))
    return size / ((size - 1) * (size - 2)) * _moment(values, 3)


def _kurt(values):
    size = Decimal(len(values))
    return size * (size + 1) / ((size - 1) * (size - 2) * (size - 3)) * _moment(values, 4) - 3 * (size - 1) ** 2 / ((size - 2) * (size - 3))


def _ema(values):
    keep = 1 - Decimal(2) / (len(values) + 1)
    return _weighted(values, [keep ** age for age in range(len(values) - 1, -1, -1)])


# Each gets exactly the values of its window, oldest first. All of them are there.
WINDOWED = {"Mean": _mean, "Sum": lambda values: sum(values, ZERO), "Max": max, "Min": min, "Med": lambda values: _quantile(values, Decimal("0.5")),
            "Mad": lambda values: _mean([abs(value - middle) for middle in [_mean(values)] for value in values]), "Std": _deviation, "EMA": _ema,
            "WMA": lambda values: _weighted(values, _count(len(values))), "Slope": _slope, "Rsquare": _rsquare, "Resi": _residual, "Skew": _skew, "Kurt": _kurt}
PAIRED = {"Cov": lambda first, second: _spread(first, second) / (len(first) - 1),
          "Corr": lambda first, second: _spread(first, second) / (_spread(first) * _spread(second)).sqrt()}
# Each gets the values of one row.
PLAIN = {"+": lambda a, b: a + b, "-": lambda a, b: a - b, "*": lambda a, b: a * b, "/": lambda a, b: a / b,
         "<": lambda a, b: Decimal(a < b), ">": lambda a, b: Decimal(a > b), "<=": lambda a, b: Decimal(a <= b), ">=": lambda a, b: Decimal(a >= b),
         "==": lambda a, b: Decimal(a == b), "!=": lambda a, b: Decimal(a != b), "Greater": max, "Less": min, "Abs": abs,
         "Sign": lambda a: Decimal((a > 0) - (a < 0)), "Log": lambda a: a.ln(), "Power": lambda a, b: a ** b}


def _apply(name):
    if name == "If":  # The part that was not chosen may be missing.
        return lambda chosen, first, second: None if chosen is None else first if chosen else second
    return lambda *given: None if None in given else PLAIN[name](*given)


def _rank(values):
    """The share of the instruments at or below each value. Equal values share their mean rank."""
    order = sorted((value, place) for place, value in enumerate(values) if value is not None)
    found, at = [None] * len(values), 0
    while at < len(order):
        end = at
        while end + 1 < len(order) and order[end + 1][0] == order[at][0]:
            end += 1
        for _, place in order[at:end + 1]:
            found[place] = Decimal(at + end + 2) / 2 / len(order)
        at = end + 1
    return found


# ---------------------------------------------------------------- the panel

def _time(value, what):
    """A date or a time. A message never quotes the value, because the row may belong to a holdout."""
    try:
        return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"A {what} in this panel is not a valid date or time. Correct the file and register it as a new version.") from None


def later(first, second):
    """Whether a time is after another. A plain date is only after another calendar day, never within the same one."""
    exact = [isinstance(value, datetime) for value in (first, second)]
    if all(exact) and (first.tzinfo is None) == (second.tzinfo is None):
        return first > second
    return (first.date() if exact[0] else first) > (second.date() if exact[1] else second)


def _cell(row, column, name):
    value = row.get(column) if isinstance(column, str) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"A formula needs {name} in the settings and a value of it in every row.")
    return value.strip()


def _number(value, column):
    """An empty cell is a missing value. Anything else has to be a number."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    try:
        found = Decimal(value) if isinstance(value, (str, int, Decimal)) else Decimal(repr(value))
    except (InvalidOperation, ValueError, TypeError):
        found = None
    if found is None or not found.is_finite():
        raise ValueError(f"The score input {column} holds a value that is no finite number. Leave the cell empty where a value is missing.")
    return found


class _Panel:
    """Rows by instrument and by the place of their decision in time."""

    def __init__(self, rows, settings):
        self.rows, self.places, taken = rows, [], set()
        instruments = [_cell(row, settings.get("instrument_column"), "instrument_column") for row in rows]
        decisions = [_time(_cell(row, settings.get("decision_column"), "decision_column"), "decision") for row in rows]
        if len({(isinstance(at, datetime), isinstance(at, datetime) and at.tzinfo is not None) for at in decisions}) > 1:
            raise ValueError("The decisions of this panel are partly dates and partly times, or partly without a time zone. Their order is not clear, so use one form.")
        self.names, self.times = sorted(set(instruments)), sorted(set(decisions))
        name_place, time_place = ({value: place for place, value in enumerate(values)} for values in (self.names, self.times))
        for instrument, decision in zip(instruments, decisions):
            place = name_place[instrument], time_place[decision]
            if place in taken:
                raise ValueError("An instrument has two rows for the same decision. Its score would not be clear.")
            taken.add(place)
            self.places.append(place)
        column = settings.get("available_column")
        self.late = {number for number, row in enumerate(rows) if later(_time(_cell(row, column, "available_column"), "availability"), decisions[number])} if column else set()

    def column(self, name):
        found = [[None] * len(self.times) for _ in self.names]
        for number, (row, (instrument, time)) in enumerate(zip(self.rows, self.places)):
            if name not in row:
                raise ValueError(f"The score input {name} is not in every row of this panel.")
            if number not in self.late:
                found[instrument][time] = _number(row[name], name)
        return found


def work(tree, size):
    """How many values the operators read, counted before any is read."""
    if tree[0] in ("number", "$"):
        return size
    window = int(tree[-1][1]) if tree[0] in WINDOWED or tree[0] in PAIRED else int(tree[2][1]) if tree[0] == "Quantile" else SLOW.get(tree[0], 1)
    return size * window + sum(work(part, size) for part in tree[1:])


def _values(tree, panel, known):
    """The series of one part: a list over time for each instrument. A plain number stands for itself."""
    if tree[0] == "number":
        return tree[1]
    if tree in known:
        return known[tree]
    name, *parts = tree
    if name == "$":
        found = panel.column(parts[0])
    elif name == ACROSS:
        inside = _values(parts[0], panel, known)
        moments = [_rank([series[time] for series in inside]) for time in range(len(panel.times))]
        found = [[moment[instrument] for moment in moments] for instrument in range(len(panel.names))]
    elif name in ("Ref", "Delta"):
        back = int(parts[1][1])
        inside = _values(parts[0], panel, known)
        found = [[None] * min(back, len(series)) + series[:len(series) - back] for series in inside]
        if name == "Delta":
            found = [[_clean(new - old) if None not in (new, old) else None for new, old in zip(*pair)] for pair in zip(inside, found)]
    elif name in WINDOWED or name in PAIRED or name == "Quantile":
        size = int(parts[1 if name == "Quantile" else -1][1])
        inside = [_values(part, panel, known) for part in parts[:2 if name in PAIRED else 1]]
        call = PAIRED.get(name) or WINDOWED.get(name) or (lambda values: _quantile(values, parts[2][1]))
        found = []
        for several in zip(*inside):  # The one or two series of an instrument.
            row = []
            for end in range(1, len(panel.times) + 1):
                windows = [series[end - size:end] if end >= size else [None] for series in several]
                row.append(None if any(None in window for window in windows) else _clean(call(*windows)))
            found.append(row)
    else:
        call, inside = _apply(name), [_values(part, panel, known) for part in parts]
        found = []
        for instrument in range(len(panel.names)):
            several = [[part] * len(panel.times) if isinstance(part, Decimal) else part[instrument] for part in inside]
            found.append([_clean(call(*given)) for given in zip(*several)])
    known[tree] = found
    return found


def evaluate(formula, rows, settings):
    """{row number from 1: Decimal, or None where the formula has no value}. See the top of this file for what a value can depend on."""
    tree = _tree(check(formula, inputs(settings)))
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("A formula is evaluated on a list of rows with named columns.")
    with localcontext(CONTEXT):
        panel = _Panel(rows, settings)
        if work(tree, len(panel.names) * len(panel.times)) > MAX_WORK:
            raise FormulaError(f"the formula reads too much of a panel of {len(panel.names)} instruments and {len(panel.times)} periods. Use shorter windows or fewer parts")
        found = _values(tree, panel, {})
        return {number: found[instrument][time] for number, (instrument, time) in enumerate(panel.places, 1)}

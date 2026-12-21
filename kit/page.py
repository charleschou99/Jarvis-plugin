"""Build a claim page: Jarvis writes the numbers, the author writes the words.

Owner: the page builder. Pure functions, no state, no I/O. ``kit/receipts.py`` is the only
caller of ``build``; it also uses ``numbers_seen`` (what numbers a reader sees in a piece of
text) for excerpt boundaries and ``unit_problem`` when a unit is recorded.

The one input shape, a *claim view*, is ``receipts.standing(state, claim_id)`` plus what a
receipt line prints::

    {"claim_id": str, "kind": "computed" | "sourced" | "judgment", "grade": str,
     "facts": [...], "notes": [...], "problems": [...],      # as standing() returns them
     # computed
     "value": number | str | KEPT_BACK, "unit": str | None, "decimals": int | None, "description": str,
     # sourced
     "excerpt": str, "origin": str,                          # origin: where it is said to come from
     # judgment
     "reasoning": str, "depends_on": [claim_id, ...]}

A value Jarvis keeps back (no second calculation sent yet) arrives as ``KEPT_BACK``, never
as a stand-in number. It cannot be formatted (``_format_value`` raises). In the body it is
printed as these fixed words and refused by its grade (it has no second calculation, so it is
below recalculated, the least a check that keeps values back accepts); a receipt line says
"kept back until a second calculation is sent" in Jarvis's words.

Printing: what is shown is what was recorded or typed, made inert
------------------------------------------------------------------
Nothing Jarvis prints is normalised: a data cell ``10²`` prints as ``10²``, a quoted ``1½``
as ``1½``. Text is made inert in two steps. ``_clean`` drops characters a reader cannot see
(Unicode Cc, Cf, Co, Cs, Cn and the blank letters), turns every space into a plain space and
drops a combining mark that does not sit on a letter. ``_escape`` writes every ASCII
character that a Markdown, HTML, LaTeX or emoji renderer gives a meaning as a named
character reference (``&ast;``, ``&lsqb;``, ``&amp;`` ...; ``\\~`` for the tilde); a block
mark at the start of a line is escaped too. Author text in the assistant's part of the page
is shown this way, and so is a quote printed beside its sentence there, between quotation
marks (``_verbatim``). Escaped text can never be bold or italic, and bold and italics are
Jarvis's alone, so none of it can read as Jarvis's. In Jarvis's own regions (its box and the
Receipts section) every piece of someone else's words (typed text, a unit, a text value, a
description, where a quote comes from, the quote, a reasoning) is a code span (``_code``): its
fence is longer than any run of backticks inside, so no quotation mark or anything else in it
can end it or even seem to.

NFKC is used only to compare (an author's copy of a unit with the recorded unit, a unit
against the digit rule). An author number counts as a quotation only when it is the same
characters as a number of the excerpt, so ``106`` never stands for a quoted ``10⁶``.

Jarvis's voice and the regions of a page
----------------------------------------
Only Jarvis writes bold and italics (author ``*`` and ``_`` are escaped). Bold is used for
exactly two things: a number Jarvis calculated and the ``Judgment:`` label it reprints.
Italics are Jarvis's fixed sentences. A unit is printed in plain type beside the bold digits:
it is the assistant's word. A calculated text value is in plain type between quotation
marks: it is a label from the data, not a number Jarvis vouches for. The page has three
regions: Jarvis's box (a block quote, every line italic), a line across the page, the
assistant's text, then Jarvis's heading ``## *Receipts*``. The assistant cannot draw a line
across the page (every ``-``, ``*`` and ``_`` that could make one is escaped), cannot write
italics, and cannot write a heading with the word receipt in it (``reserved_heading``), so it
cannot extend Jarvis's box or open a Receipts region of its own.

What a reader sees as one block
-------------------------------
Every source line is printed on a line of its own: a line that a renderer would join to the
one before it (a block quote continued over two lines, a lazy list or quote continuation, two
plain lines) ends with a hard line break (``\\``). Numbers are still read as if the two
lines were one, joined by a plain space (a renderer that drops the break, or a narrow column
that wraps, shows them so): a number ending one line and three digits starting the next are
one number across two pieces, ``hand_typed_number``. Typed text (``{{"text"}}``) is at most
24 characters after cleaning (``typed_text_too_long``): it is listed in Jarvis's box. Ordered items are printed as bullets: a renderer never numbers anything on
a page Jarvis built. An ordered item counts as structure only when its number is 1 or one
more than the item before; any other leading number is the author's text.

Numbers (``numbers_seen``) and what may touch them
--------------------------------------------------
A digit is any character with a Unicode numeric value. ``numbers_seen`` is the one
tokeniser: a number is a run of digits joined by a single ``. , ' ’`` between digits, or by
one space (of any width) before exactly three digits; a leading ``- + − ±`` belongs to it
when only a space, an opening bracket or the start of the text is before the sign.

Each number on a line must lie inside one piece: a value Jarvis printed, typed text
declared with ``{{"text"}}``, an excerpt Jarvis prints beside its citation, or author
text that is the same characters as a number of an approved excerpt cited on that line.
A number across two pieces is ``hand_typed_number``; a sign or separator from another
piece glued to a printed value is ``value_altered``.

What may touch a number (and a printed value) is an allow-list, the same on both sides,
for values, typed text, excerpts and author numbers alike; anything else is a refusal
(``value_altered`` for a value, ``hand_typed_number`` otherwise):

* before it (a printed sign must have one of the first three): the start of the line, a space, ``( [ { " ' “ ‘ = < > ~ # /``, a currency sign, a
  plain letter (below), or ``- : – /`` with an ASCII letter or digit before that
  (``COVID-19``, ``2030-11-04``);
* after it: the end of the line or a space, after any run of ``. , ; : ! ? ) ] } " ' ” ’ %``;
  a plain letter (``62k``, ``17x``: a note when it is a scale word); or ``- : – /`` with an
  ASCII letter or digit after it (``12-fold``, ``7.5–30.0``).

A plain letter is an ASCII letter other than ``O o I l``: it cannot be read as a digit.

An emoji shortcode in author text that names a number (``:five:``, ``:100:``, ``:keycap_ten:``)
is ``hand_typed_number``: a chat window may show it as a digit. A quote from a split rule is
the assistant's own choice, not an outside source: an author number it shows is listed with
the typed text in Jarvis's box.

Characters inside one piece Jarvis placed are that piece's own and are not checked against
each other. One space away nothing is refused; a word of letters none of which is a plain
letter next to a value, or a word of two or more letters that all read as 0 or 1 (``lOO``)
anywhere on a line with a value, is the note ``digit_lookalike_next_to_value``.

Units (``unit_problem``)
------------------------
1-40 characters, single spaces, Latin or Greek letters (combining marks on them allowed),
``/`` and ``-`` between words, ``% ‰ ‱ °`` and currency signs, no character with a numeric
value before or after NFKC, and a plain letter in every word that has letters (so ``lOO``,
``ооо`` and ``Ω`` are refused; write ``ohm``). When the author wrote the recorded unit right after the value
(after at most one space, compared after NFKC with case ignored) it is printed once; a sign
unit (``%``) keeps the author's spacing, a word unit is always one space away. A unit made of
currency signs written right before the value is printed there. A scale word in a unit
(million, thousand, k, bn ...) is the note ``scale_word_in_unit``; a percentage or per-mille
recorded as the unit is the unit and is not noted. A scale word after a value is
``scale_word_after_value``.
"""
import re
import string
import unicodedata

from .refusals import Refused, finding

KINDS = ("computed", "sourced", "judgment")
COMPUTED_GRADES = ("invalid", "disputed", "recorded", "regenerated", "recalculated", "signed")
MINIMUM_GRADES = ("recorded", "regenerated", "recalculated", "signed")
JUDGMENT_LABEL = "Judgment:"
APPROVAL_FACTS = ("data_approved", "source_approved", "choices_frozen")

# --------------------------------------------------------------------- printing

# Letters a reader cannot see (Unicode calls them letters or symbols, they print as blank).
_BLANK = frozenset("\u115f\u1160\u3164\uffa0\u2800\u034f")
# ASCII characters that a Markdown, HTML, LaTeX or emoji renderer may treat as markup.
_ESCAPES = {
    "\\": "&bsol;", "`": "&grave;", "*": "&ast;", "_": "&lowbar;", "[": "&lsqb;", "]": "&rsqb;",
    "<": "&lt;", ">": "&gt;", "&": "&amp;", "#": "&num;", "|": "&verbar;", "$": "&dollar;",
    "^": "&Hat;", "{": "&lcub;", "}": "&rcub;", ":": "&colon;", "~": "\\~", "=": "&equals;",
}


# Typed text is for short things Jarvis cannot check (Q3, 2024, ISO 9001, a date). It is listed
# inside Jarvis's box, so a longer passage, which could read as Jarvis's own sentence, is refused.
TYPED_MAX = 24


def _clean(text):
    """Text as it will be printed: the same characters, less those a reader cannot see; every
    space a plain space; no combining mark that does not sit on a letter. No normalisation."""
    out = []
    base_is_letter = False
    for char in str(text):
        category = unicodedata.category(char)
        if char in _BLANK or category in ("Cc", "Cf", "Co", "Cs", "Cn"):
            if char in "\t\n\r\x0b\x0c":
                out.append(" ")
                base_is_letter = False
            continue
        if category in ("Zs", "Zl", "Zp"):
            out.append(" ")
            base_is_letter = False
        elif category in ("Mn", "Mc", "Me"):
            if base_is_letter:
                out.append(char)
        else:
            out.append(char)
            base_is_letter = category.startswith("L")
    return "".join(out)


def _line(text):
    return re.sub(" +", " ", _clean(text)).strip()


def _escape(text):
    """Printed form of cleaned text: no character in it can act as markup."""
    return "".join(_ESCAPES.get(char, char) for char in text)


def _verbatim(text):
    """A quote beside its sentence in the assistant's part of the page, exactly as recorded, in
    plain type between quotation marks. Nothing inside can be bold or italic."""
    return "\u201c" + _escape(_line(text)) + "\u201d"


def _code(text):
    """Someone else's words in Jarvis's box or the Receipts section: a code span, shown
    literally, whose fence is longer than any backtick run inside, so no quotation mark or
    anything else in it can end it. Words with nothing visible are named in Jarvis's italics."""
    content = _line(text)
    if not content:
        return _italic("(nothing visible)")
    fence = "`" * (max((len(run) for run in re.findall("`+", content)), default=0) + 1)
    pad = " " if content[:1] == "`" or content[-1:] == "`" else ""
    return f"{fence}{pad}{content}{pad}{fence}"


def _italic(words):
    """Jarvis's own fixed words."""
    return f"*{_escape(_line(words))}*"


def _lead(md):
    """Escape a mark that would start a block at the beginning of a line's text."""
    if md[:1] == "-":
        return "\\-" + md[1:]
    if md[:1] == "+":
        return "&plus;" + md[1:]
    match = re.match(r"\d+([.)])", md)
    if match:
        return md[:match.end() - 1] + ("&period;" if match.group(1) == "." else "&rpar;") + md[match.end():]
    return md


# --------------------------------------------------------------------- numbers

_SIGNS = "+-\u2212\u00b1"
_JOINERS = ".,'\u2019"


def _is_digit(char):
    return unicodedata.numeric(char, None) is not None


def numbers_seen(text):
    """Every number a reader sees in ``text``, as ``[(start, end), ...]`` spans into it.

    A digit is any character with a Unicode numeric value (every script's digits,
    superscripts, fractions, circled and Roman numeral signs, CJK numerals). A number is a
    run of digits joined by a single ``.``, ``,``, ``'`` or ``’`` between two digits, or by
    a single space of any width before exactly three digits that no digit follows
    (``1 500``, ``1 500 000``). A leading ``-``, ``+``, ``−`` or ``±`` is part of it when
    the sign has only the start of the text, a space or an opening bracket or quote before
    it (``-5``, ``(+3``), not after a letter or digit (``COVID-19``, ``2030-11-04``)."""
    spans, index, size = [], 0, len(text)
    while index < size:
        if not _is_digit(text[index]):
            index += 1
            continue
        start = index
        while True:
            while index < size and _is_digit(text[index]):
                index += 1
            if index + 1 < size and text[index] in _JOINERS and _is_digit(text[index + 1]):
                index += 1
                continue
            if (index + 3 < size and unicodedata.category(text[index]) == "Zs"
                    and all(_is_digit(char) for char in text[index + 1:index + 4])
                    and (index + 4 >= size or not _is_digit(text[index + 4]))):
                index += 1
                continue
            break
        if start and text[start - 1] in _SIGNS and (
                start == 1 or text[start - 2].isspace() or unicodedata.category(text[start - 2]) in ("Ps", "Pi")):
            start -= 1
        spans.append((start, index))
    return spans


def _number_strings(text):
    return [text[a:b] for a, b in numbers_seen(text)]


# What may touch a number: see the module docstring. Nothing else may.
_BEFORE = frozenset(" ([{\"'=<>~#/\u201c\u2018")
_CLOSERS = frozenset(".,;:!?)]}\"'%\u201d\u2019")
_INFIX = frozenset("-:\u2013/")
# Letters that read only as letters (the look-alikes of 0 and 1 left out).
_PLAIN = frozenset(string.ascii_letters) - frozenset("OoIl")


def _ascii_alnum(char):
    return char.isascii() and char.isalnum()


def _left_ok(text, start):
    """True when what touches position ``start`` from the left is allowed next to a number."""
    if start == 0:
        return True
    char = text[start - 1]
    return (char in _BEFORE or char in _PLAIN or unicodedata.category(char) == "Sc"
            or (char in _INFIX and start >= 2 and _ascii_alnum(text[start - 2])))


def _right_ok(text, end):
    """True when what touches position ``end`` from the right is allowed next to a number."""
    index = end
    while index < len(text) and text[index] in _CLOSERS:
        index += 1
    if index == len(text) or text[index] == " " or (index == end and text[end] in _PLAIN):
        return True
    return index == end and text[end] in _INFIX and end + 1 < len(text) and _ascii_alnum(text[end + 1])


def _reads_like_digits(word):
    """A word with letters, none of which is a plain ASCII letter (it may read as digits)."""
    word = word.strip("".join(_CLOSERS | _BEFORE))
    return any(unicodedata.category(char).startswith("L") for char in word) and not any(c in _PLAIN for c in word)


# Letters that read as 0 or 1 (Latin, Cyrillic, Greek, Armenian, small capitals, a click).
_DIGIT_LETTERS = frozenset("OoIl\u041e\u043e\u0406\u0456\u04c0\u039f\u03bf\u0399\u0555\u0585\u1d0f\u01c0")


def _spells_digits(word):
    """A word of at least two letters that all read as 0 or 1 (``lOO``, ``OOO``), anywhere on
    a line with a printed value: it may read as a number."""
    core = word.strip("".join(_CLOSERS | _BEFORE) + "%\u2030\u2031")
    return len(core) >= 2 and all(char in _DIGIT_LETTERS for char in core)


SCALE_WORDS = frozenset({
    "%", "\u2030", "\u2031", "percent", "per-cent", "pct", "pc", "percentage", "permille", "bp", "bps", "pp",
    "hundred", "hundreds", "thousand", "thousands", "thou", "k", "m", "mm", "mn", "mln", "mil", "mio", "million",
    "millions", "b", "bn", "bln", "billion", "billions", "t", "tn", "trillion", "trillions", "quadrillion", "lakh",
    "lakhs", "lac", "lacs", "crore", "crores", "cr", "dozen", "dozens", "gross", "x", "fold", "times", "grand",
    "squared", "cubed"})


def _scale_word(text):
    """True when ``text`` (what follows a value) starts with a word that rescales it."""
    rest = text.lstrip(" ")
    if rest[:1] in ("%", "\u2030", "\u2031"):
        return True
    words = re.findall(r"[^\s.,;:!?()\[\]\"'\u201c\u201d]+", unicodedata.normalize("NFKC", rest))[:2]
    if not words:
        return False
    first = words[0].casefold()
    pair = " ".join(word.casefold() for word in words)
    return first in SCALE_WORDS or first.lstrip("-") in SCALE_WORDS or pair in (
        "per cent", "basis point", "basis points", "per mille", "percentage point", "percentage points")


# A percentage recorded as the unit is the unit, not a rescaling of the value: only scale
# words such as million, thousand, k or bn inside a unit are noted.
_PER_UNITS = frozenset({"%", "\u2030", "\u2031", "percent", "per-cent", "pct", "pc", "percentage", "permille", "bp",
                        "bps", "pp", "per cent", "per mille", "basis point", "basis points", "percentage point",
                        "percentage points"})


def _unit_rescales(unit):
    """True when a recorded unit holds a scale word other than a percentage or per-mille."""
    folded = " ".join(unicodedata.normalize("NFKC", unit).casefold().split())
    if folded in _PER_UNITS:
        return False
    return any(_scale_word(word) for word in re.split(r"[ /]+", folded) if word and word not in _PER_UNITS)


_UNIT_SIGNS = "%\u2030\u2031\u00b0"


def unit_problem(unit):
    """None when ``unit`` may be printed with a value, else a short plain reason (the rule is
    in the module docstring). ``receipts.record_computed`` refuses a unit with it; ``build``
    refuses a page that would print one."""
    if unit is None or unit == "":
        return None
    if not isinstance(unit, str):
        return "A unit must be text."
    if any(_is_digit(char) for char in unit + unicodedata.normalize("NFKC", unit)):
        return "A unit may not contain a digit or a number sign."
    if not 1 <= len(unit) <= 40 or unit != unit.strip() or "  " in unit:
        return "A unit is one to forty characters, with single spaces between words."
    previous = None
    for char in unit:
        category = unicodedata.category(char)
        if char == " " or char in _UNIT_SIGNS or category == "Sc":
            pass
        elif char in "/-":
            if previous is None or previous in " /-":
                return "A / or - in a unit must sit between words."
        elif category.startswith("L"):
            if not all(unicodedata.name(c, "").split(" ")[0] in ("LATIN", "GREEK")
                       for c in unicodedata.normalize("NFKC", char)):
                return "A unit's letters must be Latin or Greek."
        elif category in ("Mn", "Mc") and previous is not None and unicodedata.category(previous).startswith("L"):
            pass
        else:
            return "A unit may hold letters, spaces, / and -, % and currency or degree signs only."
        previous = char
    if unit[-1] in "/-":
        return "A / or - in a unit must sit between words."
    if any(_reads_like_digits(word) for word in re.split(r"[ /-]+", unit)):
        return "Each word of a unit needs a plain letter (a-z other than o and l), so it cannot read as digits."
    return None


# --------------------------------------------------------------------- source structure

_MARKER = re.compile(r'\{\{"(.*?)"\}\}|\{\{([^{}]*)\}\}|\[\[([^\[\]]*)\]\]')
_HEADING = re.compile(r"(#{1,6})(?:[ \t]+|$)")
_BULLET = re.compile(r"[-*+][ \t]+")
_ORDERED = re.compile(r"\d{1,9}[.)][ \t]+")
_QUOTE = re.compile(r">[ \t]*")
_LABEL = re.compile(r"(?:(\*\*|__|\*|_)Judgment(?::\1|\1:)|Judgment:)[ \t]*")


def _structure(line, last_ordered=None):
    """(markdown prefix, is heading, body, ordered number) for one source line. An ordered
    item counts as structure only when its number is 1 or one more than the item before
    (``last_ordered``); it is printed as a bullet. Any other number is the author's text."""
    rest = line.lstrip(" \t")
    parts, heading, ordered = [], False, None
    while True:
        match = _HEADING.match(rest)
        if match:
            parts.append(match.group(1) + " ")
            heading = True
            rest = rest[match.end():]
            break
        match = _BULLET.match(rest) or _ORDERED.match(rest) or _QUOTE.match(rest)
        if not match:
            break
        token = match.group(0)
        if token[0].isdigit():
            value = int(re.match(r"\d+", token).group(0))
            if value != 1 and (last_ordered is None or value != last_ordered + 1):
                break
            ordered = value
        parts.append("> " if token[0] == ">" else "- ")
        rest = rest[match.end():]
    return "".join(parts), heading, rest, ordered


class _KeptBack:
    """The one value a view holds for a number Jarvis is keeping back until a second
    calculation is sent. It has no digits and cannot be formatted: any attempt to print it
    as a value raises, so no later change can print a stand-in by accident."""

    __slots__ = ()

    def _refuse(self, *_):
        raise TypeError("a kept-back value cannot be printed; print KEPT_BACK_WORDS instead")

    __str__ = __format__ = __int__ = __float__ = __index__ = _refuse

    def __repr__(self):
        return "KEPT_BACK"

    def __reduce__(self):
        return "KEPT_BACK"


KEPT_BACK = _KeptBack()
KEPT_BACK_WORDS = "kept back until a second calculation is sent"


def kept_back(view):
    return bool(view) and view.get("value") is KEPT_BACK


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _format_value(view, signed=False):
    """The value exactly as recorded, with the recorded decimals; ``signed`` adds a ``+`` to a
    positive number (``{{+id}}``)."""
    value, decimals = view.get("value"), view.get("decimals")
    if value is KEPT_BACK:
        raise TypeError("a kept-back value cannot be printed; print KEPT_BACK_WORDS instead")
    if _is_number(value):
        sign = "+" if signed else ""
        if isinstance(decimals, int):
            return f"{value:{sign}.{decimals}f}"
        return f"{value:{sign}}" if signed else str(value)
    return str(value)


def _value_piece(view, joint=" ", before=False, signed=False):
    """(visible text, parts) of a printed value: bold digits, a text value between quotation marks, the
    unit in plain type beside it."""
    number = _clean(_format_value(view, signed))
    kind = "num" if _is_number(view.get("value")) else "text"
    if kind == "text":
        number = "\u201c" + _line(number) + "\u201d"
    unit = _clean(view.get("unit") or "")
    if not unit:
        parts = [(kind, number)]
    elif before:
        parts = [("unit", unit), (kind, number)]
    else:
        parts = [(kind, number), ("unit", joint + unit)]
    return "".join(text for _, text in parts), parts


def _value_md(parts):
    out = []
    for kind, text in parts:
        out.append(f"**{_escape(text)}**" if kind == "num" else _escape(text))
    return "".join(out)


def _unit_after(view, text):
    """Length of the author's own copy of the recorded unit at the start of ``text`` (after
    at most one space), and the space to print; (0, " ") when the author did not write it."""
    unit = unicodedata.normalize("NFKC", view.get("unit") or "")
    if not unit:
        return 0, " "
    sign_unit = not unit[0].isalpha()
    for joint in ("", " "):
        size = len(joint) + len(unit)
        written = unicodedata.normalize("NFKC", text[:size])
        boundary = text[size:size + 1]
        if (len(text) >= size and written.casefold() == (joint + unit).casefold()
                and not (boundary.isalnum() or boundary == "_")):
            return size, joint if sign_unit else " "
    return 0, " "


def _unit_before(view, text):
    """True when ``text`` ends with the recorded unit and that unit is a currency sign."""
    unit = view.get("unit") or ""
    return (bool(unit) and all(unicodedata.category(char) == "Sc" for char in unit)
            and unicodedata.normalize("NFKC", text[-len(unit):]) == unicodedata.normalize("NFKC", unit))


def _is_split_rule(view):
    return (any(fact.get("fact") == "split_rule" for fact in view.get("facts") or [])
            or str(view.get("origin") or "").startswith("jarvis:split/"))


# --------------------------------------------------------------------- the build

def build(source, claims, *, require="recalculated"):
    """Check and build a page.

    ``source``: the page source (Markdown, one statement per line, see docs/receipts.md).
    ``claims``: a mapping or a function from claim id to a claim view (module docstring), or
    None for a claim that was never recorded. Judgment dependencies are looked up through it.
    ``require``: one of ``MINIMUM_GRADES``.

    Returns::

        {"markdown": str | None,        # None when there is any finding
         "standing": {"grade": str | None,   # the weakest grade of the calculated values printed
                      "by_person": bool,     # every printed value signed, and all the data, sources and
                                             # final choices behind the page approved, by a person
                      "typed": [{"text": str, "line": int}],
                      "notes": int},         # notes on every claim listed under Receipts, leaned-on ones too
         "findings": [{"reason", "subject", "line", "detail"}, ...],
         "claims": [{"claim_id", "kind", "grade", "notes": [note dicts]}, ...]}  # first use

    Raises ``Refused("invalid_option")`` for a source that is not text or an unknown
    ``require``.
    """
    if not isinstance(require, str) or require not in MINIMUM_GRADES:
        raise Refused("invalid_option", f"require must be one of {', '.join(MINIMUM_GRADES)}.")
    if not isinstance(source, str):
        raise Refused("invalid_option", "The page source must be text.")
    lookup = claims if callable(claims) else (lambda claim_id: claims.get(claim_id))
    cache = {}

    def view_of(claim_id):
        if claim_id not in cache:
            view = lookup(claim_id)
            cache[claim_id] = view if isinstance(view, dict) and view.get("kind") in KINDS else None
        return cache[claim_id]

    lines = re.split(r"\r\n|\n|\r", source)
    if lines and lines[-1] == "":
        lines.pop()
    findings, first_use, page_notes, typed = [], {}, {}, []
    parsed, last_ordered, previous_blank = [], None, True
    for number, line in enumerate(lines, 1):
        info = _parse_line(number, line, view_of, findings, first_use, typed, last_ordered)
        parsed.append(info)
        if info["ordered"] is not None:
            last_ordered = info["ordered"]
        elif info["heading"] or (line.strip() and not info["structured"] and previous_blank):
            last_ordered = None
        previous_blank = not line.strip()
    restated = _check_digits(parsed, view_of, findings, page_notes, typed)
    used, leaned_on = _check_claims(first_use, view_of, findings, require)
    notes = {item["claim_id"]: list(item["view"].get("notes") or []) + page_notes.get(item["claim_id"], [])
             for item in used + leaned_on}  # every claim that gets a receipt line
    standing = _standing(used, typed, notes)
    result = {"standing": standing, "findings": _unique(findings), "markdown": None,
              "claims": [{"claim_id": item["claim_id"], "kind": item["kind"], "grade": item["grade"],
                          "notes": notes[item["claim_id"]]} for item in used]}
    if not result["findings"]:
        result["markdown"] = _render(parsed, used, leaned_on, notes, standing, restated)
    return result


def _unique(findings):
    seen, out = set(), []
    for item in findings:
        key = (item["reason"], item["subject"], item["line"])
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _parse_line(number, line, view_of, findings, first_use, typed, last_ordered=None):
    """Split a source line into Jarvis-placed and author pieces, with line findings."""
    prefix, heading, body, ordered = _structure(line, last_ordered)
    info = {"number": number, "prefix": prefix, "heading": heading, "blank": not line.strip(),
            "structured": bool(prefix), "segments": [], "ordered": ordered, "cites": []}
    if info["blank"]:
        return info
    markers = list(_MARKER.finditer(body))
    cites = [m.group(3) for m in markers if m.group(3) is not None]
    receipted = any(m.group(1) is None for m in markers)
    judgments = [c for c in dict.fromkeys(cites) if (view_of(c) or {}).get("kind") == "judgment"]
    segments = info["segments"]
    position = 0
    if judgments:
        label = _LABEL.match(body)
        if label:
            segments.append({"kind": "label", "visible": JUDGMENT_LABEL + " ", "md": f"**{JUDGMENT_LABEL}** "})
            position = label.end()
        else:
            for claim_id in judgments:
                findings.append(finding("judgment_unlabelled", claim_id,
                                        "A sentence that cites an opinion must start with Judgment:.", number))
    reported = set()
    for match in markers:
        if match.start() < position:
            continue
        preceding = body[position:match.start()]
        signed = match.group(2) is not None and match.group(2).startswith("+")
        claim_id = match.group(2)[1:] if signed else match.group(2) if match.group(2) is not None else match.group(3)
        view = view_of(claim_id) if match.group(1) is None else None
        is_value = match.group(2) is not None
        unit_first = bool(is_value and view and view["kind"] == "computed" and _unit_before(view, preceding))
        if unit_first:
            preceding = preceding[:-len(view.get("unit"))]
        _author(segments, preceding)
        position = match.end()
        if match.group(1) is not None:
            text = _clean(match.group(1))
            if len(text) > TYPED_MAX:
                findings.append(finding("typed_text_too_long", None, f"Typed text is limited to {TYPED_MAX} "
                                        f"characters, because Jarvis lists it in its own box: {text[:TYPED_MAX]}…",
                                        number))
            segments.append({"kind": "typed", "visible": text, "md": _escape(text)})
            if text.strip():
                typed.append({"text": text, "line": number})
            continue
        if view is None:
            if claim_id not in reported:
                reported.add(claim_id)
                findings.append(finding("unknown_claim", claim_id, "No claim with this id was recorded.", number))
            segments.append({"kind": "cite", "visible": "[?]", "md": "&lsqb;?&rsqb;"})
            continue
        first_use.setdefault(claim_id, number)
        if is_value:
            if view["kind"] != "computed":
                findings.append(finding("value_marker_not_computed", claim_id,
                                        "Only a calculated value can be printed with {{ }}.", number))
                segments.append({"kind": "cite", "visible": "[?]", "md": "&lsqb;?&rsqb;"})
                continue
            if kept_back(view):  # refused by grade (a kept-back value has no second calculation)
                segments.append({"kind": "kept", "visible": "[" + KEPT_BACK_WORDS + "]",
                                 "md": _italic("[" + KEPT_BACK_WORDS + "]")})
                continue
            size, joint = (0, " ") if unit_first else _unit_after(view, body[position:])
            position += size
            visible, parts = _value_piece(view, joint, unit_first, signed)
            segments.append({"kind": "value", "visible": visible, "md": _value_md(parts), "claim_id": claim_id,
                             "unit": _clean(view.get("unit") or "")})
        else:
            label = _clean(claim_id)
            segments.append({"kind": "cite", "visible": f"[{label}]", "md": f"&lsqb;{_escape(label)}&rsqb;",
                             "claim_id": claim_id})
            if view["kind"] == "sourced":
                excerpt = _line(view.get("excerpt") or "")
                words = ("quote of the rule the assistant chose for dividing the data, not a fact about the world:"
                         if _is_split_rule(view) else "quote:")
                segments.append({"kind": "quote", "visible": f" ({words} \u201c{excerpt}\u201d)",
                                 "md": f" ({_italic(words)} {_verbatim(excerpt)})", "claim_id": claim_id})
    _author(segments, body[position:])
    if segments and segments[-1]["kind"] == "text":
        segments[-1]["visible"] = segments[-1]["visible"].rstrip(" ")
        segments[-1]["md"] = _escape(segments[-1]["visible"])
    for segment in segments:
        if segment["kind"] not in ("text", "typed"):
            break
        segment["visible"] = segment["visible"].lstrip(" ")
        segment["md"] = _escape(segment["visible"])
        if segment["visible"]:
            break
    shown = "".join(s["visible"] for s in segments if s["kind"] in ("text", "typed"))
    letters = "".join(char for char in unicodedata.normalize("NFKC", shown) if char.isalnum())
    folded = letters.casefold().translate(_LATIN_LOOKALIKES)
    if folded in ("receipts", "receipt") or (heading and "receipt" in folded):
        findings.append(finding("reserved_heading", None, "Jarvis writes the only Receipts section.", number))
    if not heading and not receipted and "".join(s["visible"] for s in segments).strip():
        findings.append(finding("unreceipted_statement", None, "This sentence has no receipt marker.", number))
    info["cites"] = cites
    if not heading and not "".join(s["visible"] for s in segments).strip():
        info.update(blank=True, prefix="", segments=[])  # nothing to show: printed as nothing
    return info


# Cyrillic and Greek letters drawn like Latin ones, for the reserved-heading check only.
_LATIN_LOOKALIKES = str.maketrans("\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04bb"
                                  "\u03bf\u03c1\u03bd\u03b1\u03b5\u03b9\u03ba\u03c4\u03c7",
                                  "aeopcyxijsdhopvaeiktx")


def _author(segments, raw):
    if raw:
        text = _clean(raw)
        segments.append({"kind": "text", "visible": text, "md": _escape(text)})


def _check_digits(parsed, view_of, findings, page_notes, typed):
    """Invariant 3 and the allow-list, line by line (each line is its own block). Returns
    the number of author numbers accepted because a cited quote shows them."""
    restated = 0
    for info in parsed:
        if info["blank"]:
            continue
        chars, owners, pieces = [], [], []
        for segment in info["segments"]:
            pieces.append({**segment, "start": len(chars)})
            for char in segment["visible"]:
                if char == " " and chars and chars[-1] == " ":
                    continue  # a renderer shows a run of spaces as one
                chars.append(char)
                owners.append(len(pieces) - 1)
            pieces[-1]["end"] = len(chars)
        text = "".join(chars)
        number = info["number"]
        excerpts = None
        covered = []

        def report(piece, token):
            if piece is not None and piece["kind"] == "value":
                findings.append(finding("value_altered", piece["claim_id"], "Something touching a printed value "
                                        f"changes the number a reader sees: {token}", number))
            else:
                findings.append(finding("hand_typed_number", None, "A number that is not a printed value, a quote "
                                        f"or text marked as typed, or that touches something it may not: {token}",
                                        number))

        for start, end in numbers_seen(text):
            token = text[start:end]
            digit_owners = {owners[i] for i in range(start, end) if _is_digit(chars[i])}
            all_owners = {owners[i] for i in range(start, end)}
            if len(digit_owners) > 1:
                report(None, token)
                continue
            piece = pieces[next(iter(digit_owners))]
            if len(all_owners) > 1:
                report(piece, token)
                continue
            if piece["kind"] == "text":
                if excerpts is None:
                    excerpts = _approved_excerpts(info, view_of)
                if not any(token in numbers for _, numbers, _ in excerpts):
                    report(None, token)
                    continue
                if not any(token in numbers for _, numbers, approved in excerpts if approved):
                    typed.append({"text": token, "line": number})  # backed only by the assistant's split rule
                else:
                    covered.append(token)
            own = piece["kind"] in ("value", "typed", "quote")
            left = start == 0 or (own and owners[start - 1] == owners[start]) or _left_ok(text, start)
            right = end == len(text) or (own and owners[end] == owners[end - 1]) or _right_ok(text, end)
            if not (left and right):
                report(piece, token)
        for match in _SHORTCODE.finditer(text):
            if (all(pieces[owners[i]]["kind"] == "text" for i in range(match.start(), match.end()))
                    and _numeric_shortcode(match.group(1))):
                report(None, match.group(0))
        info["seen"] = text
        for piece in pieces:
            if piece["kind"] != "value":
                continue
            start, end = piece["start"], piece["end"]
            signed = start < end and text[start] in _SIGNS and start > 0 and (
                text[start - 1] in _PLAIN or text[start - 1] in _INFIX)  # the sign would read as a hyphen
            if signed or not (_left_ok(text, start) and _right_ok(text, end)):
                report(piece, text[max(0, start - 1):end + 1])
                continue
            _value_notes(text, piece, number, page_notes)
        if covered:
            restated += len(covered)
            if not _in_order(covered, [numbers for _, numbers, _ in excerpts]):
                for claim_id, _, _ in excerpts:
                    page_notes.setdefault(claim_id, []).append({"note": "quote_order_differs", "line": number})
    _check_joins(parsed, findings)
    return restated


def _check_joins(parsed, findings):
    """Two lines a renderer would join (printed with a hard break between them) are read as
    one text with a plain space at the join: a renderer without hard breaks shows them on
    one line, and a narrow column wraps "12 500" the same way. A number that reaches across
    the join ("12" ending one line, "500" starting the next) spans two pieces and is refused."""
    for info, following in zip(parsed, parsed[1:]):
        if info["blank"] or following["blank"] or not _continues(info, following):
            continue
        left, right = info.get("seen", ""), following.get("seen", "")
        joined = left + " " + right
        for start, end in numbers_seen(joined):
            if start < len(left) < end:
                findings.append(finding("hand_typed_number", None, "A number at the end of this line and digits "
                                        "at the start of the next read as one number, because a reader may see "
                                        f"the two lines as one: {joined[start:end]}", info["number"]))


def _value_notes(text, piece, number, page_notes):
    """Notes, never refusals: a scale word after a value or in its unit, and a word one space
    away (or the unit) made of letters that may read as digits."""
    claim_id, start, end = piece["claim_id"], piece["start"], piece["end"]
    after = text[end:]
    before = text[:start]
    words = re.split(r"[ /-]+", piece["unit"]) if piece["unit"] else []
    if after.startswith(" "):
        words.append(after[1:].split(" ")[0])
    if before.endswith(" "):
        words.append(before[:-1].split(" ")[-1])
    notes = page_notes.setdefault(claim_id, [])
    elsewhere = (text[:start] + " " + text[end:]).split()
    if any(_reads_like_digits(word) for word in words) or any(_spells_digits(word) for word in elsewhere):
        notes.append({"note": "digit_lookalike_next_to_value", "line": number})
    if piece["unit"] and _unit_rescales(piece["unit"]):
        notes.append({"note": "scale_word_in_unit", "line": number})
    if _scale_word(after):
        notes.append({"note": "scale_word_after_value", "line": number})
    if not notes:
        del page_notes[claim_id]


# An emoji shortcode such as ``:five:`` that a chat window may turn into a digit sign.
_SHORTCODE = re.compile(r":([A-Za-z0-9_+-]+):")
_NUMBER_NAMES = frozenset({"zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                           "hundred", "numbers", "symbols"})


def _numeric_shortcode(name):
    """True for a shortcode a window shows as a digit or number sign (``five``, ``100``, ``keycap_ten``)."""
    name = name.casefold()
    return any(_is_digit(char) for char in name) or name in _NUMBER_NAMES or name.startswith("keycap")


def _approved_excerpts(info, view_of):
    """``(claim_id, numbers, approved)`` for each excerpt cited on the line that matched its
    capture. ``approved`` is False for a split rule: the assistant's own choice, not an
    outside source, so an author number it shows is listed as typed."""
    out = []
    for claim_id in dict.fromkeys(info.get("cites", [])):
        view = view_of(claim_id)
        if view and view["kind"] == "sourced" and view.get("grade") == "excerpt_matched" and not view.get("problems"):
            approved = any(fact.get("fact") == "source_approved" for fact in view.get("facts") or [])
            out.append((claim_id, _number_strings(_line(view.get("excerpt") or "")), approved))
    return out


def _in_order(tokens, excerpts):
    """True when the tokens can be read off the excerpts left to right, each in its order."""

    def fits(index, positions):
        if index == len(tokens):
            return True
        for which, excerpt in enumerate(excerpts):
            for at in range(positions[which], len(excerpt)):
                if excerpt[at] == tokens[index]:
                    if fits(index + 1, positions[:which] + [at] + positions[which + 1:]):
                        return True
                    break
        return False

    return fits(0, [0] * len(excerpts))


def _check_claims(first_use, view_of, findings, require):
    """Problems, grades and units of the claims a page uses; judgments' dependencies too.
    Returns (used claims, claims an opinion leans on that the page does not use)."""
    used = []
    for claim_id, line in first_use.items():
        view = view_of(claim_id)
        problems = list(view.get("problems") or [])
        for problem in problems:
            findings.append(finding(problem.get("reason", "invalid_claim"), problem.get("subject") or claim_id,
                                    problem.get("detail", ""), line))
        grade = view.get("grade")
        if view["kind"] == "computed":
            reason = unit_problem(view.get("unit"))
            if reason:
                findings.append(finding("unit_not_allowed", claim_id, reason, line))
            if not problems and (grade not in COMPUTED_GRADES or grade in ("invalid", "disputed")
                                 or COMPUTED_GRADES.index(grade) < COMPUTED_GRADES.index(require)):
                findings.append(finding("grade_below_minimum", claim_id,
                                        f"Grade {grade!r} is below the required {require!r}.", line))
        elif view["kind"] == "sourced" and not problems and grade != "excerpt_matched":
            findings.append(finding("grade_below_minimum", claim_id, f"Grade {grade!r} is not a matched quote.",
                                    line))
        used.append({"claim_id": claim_id, "kind": view["kind"], "grade": grade, "view": view, "line": line})
    seen, leaned_on = set(first_use), []
    for item in used:
        if item["kind"] != "judgment":
            continue
        pending = list(item["view"].get("depends_on") or [])
        while pending:
            dependency = pending.pop(0)
            if dependency in seen:
                continue
            seen.add(dependency)
            view = view_of(dependency)
            if view is None:
                findings.append(finding("unknown_claim", dependency, "An opinion leans on a claim that was never "
                                        "recorded.", item["line"]))
                continue
            leaned_on.append({"claim_id": dependency, "kind": view["kind"], "grade": view.get("grade"),
                              "view": view, "line": item["line"]})
            for problem in view.get("problems") or []:
                findings.append(finding(problem.get("reason", "invalid_claim"), problem.get("subject") or dependency,
                                        "Leaned on by an opinion: " + str(problem.get("detail", "")), item["line"]))
            if view["kind"] == "judgment":
                pending.extend(view.get("depends_on") or [])
    return used, leaned_on


def _person(fact):
    return fact.get("by") == "person" and fact.get("channel") == "review_page"


def _signed_by_person(view):
    return view.get("grade") == "signed" and any(
        f.get("fact") == "signed" and _person(f) for f in view.get("facts") or [])


def _standing(used, typed, notes):
    computed = [item for item in used if item["kind"] == "computed"]
    grades = [item["grade"] for item in computed]
    lowest = min(grades, key=lambda g: COMPUTED_GRADES.index(g) if g in COMPUTED_GRADES else -1) if grades else None
    # Data nobody approved (example data, data registered at setup) is not approved by a person either.
    behind = [fact for item in used for fact in item["view"].get("facts") or []
              if fact.get("fact") in APPROVAL_FACTS or fact.get("fact") == "data_not_approved"]
    by_person = (bool(computed) and all(_signed_by_person(item["view"]) for item in computed)
                 and all(_person(fact) for fact in behind))
    return {"grade": lowest, "by_person": by_person, "typed": typed,
            "notes": sum(len(items) for items in notes.values())}


# --------------------------------------------------------------------- wording

_ONES = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
         "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def _words(number):
    """A count in words: outside the Receipts section Jarvis writes no digits of its own."""
    if number < 20:
        return _ONES[number]
    if number < 100:
        return _TENS[number // 10] + ("-" + _ONES[number % 10] if number % 10 else "")
    return "more than ninety-nine"


def _count(number, noun):
    return f"{_words(number)} {noun}{'' if number == 1 else 's'}"


def _who(fact):
    by, channel = fact.get("by"), fact.get("channel")
    if _person(fact):
        return "a person on the review page"
    if by == "jarvis":
        return "Jarvis"
    if by == "assistant":
        return "the assistant in chat" if channel == "chat" else "the assistant"
    if by == "command_line" or channel == "command_line":
        return "someone at the command line"
    return "someone Jarvis cannot name"


_FACTS = {
    "calculated": "The calculation was written by {who}.",
    "rerun_identical": "{Who} ran the calculation again and got the same value.",
    "second_calculation_agreed": "A second calculation, sent separately by {who} before Jarvis stated the value, "
                                 "got the same value.",
    "data_approved": "The data was approved by {who}.",
    "data_not_approved": "The data is example data that comes with Jarvis. Nobody approved it.",
    "data_registered": "The data was registered by whoever set up Jarvis on this computer. Nobody approved it.",
    "split_rule": "Jarvis wrote this quote from the rule it recorded for dividing the data.",
    "source_approved": "The source was approved by {who}.",
    "choices_frozen": "The choices were made final by {who} before the part kept aside was read.",
    "signed": "Signed by {who}.",
}

NOTE_WORDS = {
    "number_not_in_description": "The calculation uses a number that its description does not state.",
    "word_not_in_description": "The calculation picks rows by a word that its description does not state.",
    "same_form_as_first": "The second calculation has the same form as the first. It shows the sums were done "
                          "again, not that they were thought out separately.",
    "same_value_without_data": "The calculation gives the same value with every data row removed.",
    "bundled_example_data": "It was calculated from example data that comes with Jarvis.",
    "scale_word_after_value": "A word that changes the size of a number, such as million or percent, is written "
                              "next to this value. The value itself is as calculated.",
    "scale_word_in_unit": "The unit the assistant gave holds a word that changes the size of a number, such as "
                          "million. The value itself is as calculated.",
    "quote_order_differs": "A sentence gives the quoted numbers in a different order from the source.",
    "digit_lookalike_next_to_value": "On the line with this value is a word whose letters may look like digits.",
}

_STEPS = (
    ("signed", "signed by a person on the review page"),
    ("recalculated", "calculated twice with answers that agreed, and not signed by a person"),
    ("regenerated", "rerun by Jarvis with the same value, with no second calculation that agreed"),
    ("recorded", "calculated once and not checked again"),
)


def _step(view):
    if _signed_by_person(view):
        return "signed"
    grade = view.get("grade")
    return "recalculated" if grade == "signed" else grade


DECLINED_OTHER_CHOICES = "A person declined other final choices on the review page, not these."
_DECLINED = {"dataset": "A person declined the data on the review page.",
             "source": "A person declined the source on the review page.",
             "freeze": "A person declined the final choices on the review page.",
             "claim": "A person declined to sign it on the review page."}
_APPROVED_THING = {"data_approved": "The data", "source_approved": "The source",
                   "choices_frozen": "The final choices"}


def _shown_number(value):
    return _escape(_clean(str(value)))


def _fact_sentence(fact):
    code = fact.get("fact")
    if code == "data_not_approved" and fact.get("origin") != "bundled_example":
        code = "data_registered"
    if code == "signed" and not _person(fact):
        return f"Marked as signed by {_who(fact)}. No person signed it on the review page."
    if code == "declined":
        if fact.get("about") == "freeze" and fact.get("current") is False:
            return DECLINED_OTHER_CHOICES  # what the person was shown is not what was made final
        return _DECLINED.get(fact.get("about"), "A person declined this on the review page.")
    person = fact.get("person") or {}
    if code in APPROVAL_FACTS and fact.get("rests_on_nobody"):
        why = ("" if person.get("decision") == "declined" else  # the declined fact says the rest
               " What a person approved on the review page has changed since.")
        return f"{_APPROVED_THING[code]} has no approval that carries it now.{why}"
    who = _who(fact)
    if code == "second_calculation_agreed" and fact.get("printed_same") is False:
        return (f"A second calculation, sent separately by {who} before Jarvis stated the value, got "
                f"{_shown_number(fact.get('second_value'))} where the first got {_shown_number(fact.get('first_value'))}: "
                f"a different value, within the tolerance of {_shown_number(fact.get('tolerance'))} the assistant set.")
    template = _FACTS.get(code, "Another step was recorded by {who}.")
    sentence = template.format(who=who, Who=who[:1].upper() + who[1:])
    if code == "choices_frozen" and fact.get("after_holdout_read"):
        sentence += " A person approved them on the review page only after that part was read."
    elif code in APPROVAL_FACTS and not _person(fact) and person.get("decision") == "approved":
        sentence += " A person's approval on the review page no longer covers what is there now."
    return sentence


def _note_sentence(note):
    from .plain_words import NOTES, note as plain_note
    if note.get("calculation") in ("first", "second") and note.get("note") in NOTE_WORDS:
        # Which calculation, never the program's own words or numbers (they are the assistant's).
        return f"{NOTE_WORDS[note['note']]} This is about the {note['calculation']} calculation."
    if note.get("note") in NOTE_WORDS:
        return NOTE_WORDS[note["note"]]
    if note.get("note") in NOTES:
        return plain_note(note)
    return "Jarvis noted something here for a reader to look at."


def _numbers_sentences(computed, leaned_on, standing):
    """How far the calculated numbers were checked, counted, true for every one of them."""
    out = []
    shown = len(computed)
    if not shown:
        out.append("No calculated value is printed on this page.")
    else:
        out.append(f"{_count(shown, 'calculated value').capitalize()} {'is' if shown == 1 else 'are'} printed on "
                   "this page.")
        for step, words in _STEPS:
            count = sum(1 for item in computed if _step(item["view"]) == step)
            if count:
                verb = "was" if count == 1 else "were"
                out.append(f"{_words(count).capitalize()} of {'them' if shown > 1 else 'it'} {verb} {words}."
                           if shown > 1 else f"It was {words}.")
        if not any(_signed_by_person(item["view"]) for item in computed):
            out.append("No person has signed any of them." if shown > 1 else "No person has signed it.")
        elif all(_signed_by_person(item["view"]) for item in computed) and not standing["by_person"]:
            out.append("Some data, sources or final choices behind them rest on no person's approval on the "
                       "review page.")
    leaning = [item for item in leaned_on if item["kind"] == "computed"]
    if leaning:
        out.append(f"Opinions on this page lean on {_count(len(leaning), 'more calculated value')}; the receipts "
                   "show how far each was checked.")
    return out


def _banner(standing, used, leaned_on, restated):
    computed = [item for item in used if item["kind"] == "computed"]
    lines = [_italic("Jarvis wrote this box, in italics. It ends at the line across the page below it. The "
                     "assistant wrote everything from that line to the heading Receipts. In that part, numbers "
                     "in bold were printed by Jarvis from its records, and so was any label from the data that is "
                     "listed under Receipts as a calculated value. Everything else there, a unit beside a number "
                     "included, is the assistant's. Jarvis wrote the Receipts section.")]
    lines.append(_italic(" ".join(_numbers_sentences(computed, leaned_on, standing))))
    notes = standing["notes"]
    lines.append(_italic("The claims carry no notes." if not notes else
                         f"The claims carry {_count(notes, 'note')}. Each is listed under Receipts."))
    texts = list(dict.fromkeys(_line(item["text"]) for item in standing["typed"]))
    if texts:
        lines.append(_italic("Text the assistant typed, which Jarvis did not check, exactly as typed:") + " "
                     + ", ".join(_code(text) for text in texts))
    else:
        lines.append(_italic("The assistant marked no text as typed."))
    if restated:
        lines.append(_italic(f"The assistant also copied {_count(restated, 'number')} from quotes. Jarvis checked "
                             "only that each is in the quote printed beside its sentence, not what it is said to "
                             "mean."))
    lines.append(_italic("Jarvis checks numbers written as digits, not what the words say."))
    return "\n>\n".join("> " + line for line in lines)


LEGEND = ("How to read this section. Each line names a claim, says what it is and how far it was checked, and "
          "who did each step and how. The assistant in chat means a step was done through the chat window, "
          "where the assistant can act on its own. Only a person on the review page means a person clicked in "
          "the page Jarvis opened in the browser. Words in typewriter letters (between backtick marks when "
          "this page is read as plain text) are someone else's, exactly as recorded. "
          "Grades of a calculated number, weakest first: recorded (calculated once), regenerated (Jarvis ran it "
          "again and got the same value), recalculated (a second calculation also agreed), signed (a person also "
          "signed it on the review page). A quote graded excerpt matched was found word for word in a saved copy "
          "of its source. A judgment is an opinion.")


def _grade_words(view):
    grade = (view.get("grade") or "").replace("_", " ")
    return _escape(grade) if grade else "none"


def _receipt_line(item, notes, view_of, leaned=False):
    view, claim_id = item["view"], item["claim_id"]
    head = f"- **&lsqb;{_escape(_clean(claim_id))}&rsqb;**"
    if leaned:
        head += " " + _italic("Not printed in the text; an opinion leans on it.")
    parts = []
    if item["kind"] == "computed" and kept_back(view):
        value = _italic(KEPT_BACK_WORDS)
    elif item["kind"] == "computed" and _is_number(view.get("value")):
        value = f"**{_escape(_clean(_format_value(view)))}**"
    elif item["kind"] == "computed":
        value = _code(_format_value(view))  # a label from the data: someone else's words
    if item["kind"] == "computed":
        parts.append(f"{_italic('Calculated value')} {value}"
                     + (f", {_italic('unit as the assistant gave it')} {_code(view.get('unit'))}"
                        if view.get("unit") else "")
                     + f", {_italic('grade')} {_grade_words(view)}.")
    elif item["kind"] == "sourced":
        parts.append(f"{_italic('Quoted from a saved source, grade')} {_grade_words(view)}.")
    else:
        leans = []
        for dependency in view.get("depends_on") or []:
            other = view_of(dependency)
            kind = other["kind"] if other else "unknown"
            leans.append(f"&lsqb;{_escape(_clean(dependency))}&rsqb; ({_escape(kind)}, grade "
                         f"{_grade_words(other) if other else 'none'})")
        parts.append(f"{_italic('An opinion, not a fact. It leans on')} {', '.join(leans) or 'nothing'}.")
    parts.extend(_italic(_fact_sentence(fact)) for fact in view.get("facts") or [])
    if notes:
        parts.append(_italic("Notes: " + " ".join(_note_sentence(note) for note in notes)))
    if item["kind"] == "computed":
        parts.append(f"{_italic('The description, as the assistant wrote it:')} "
                     f"{_code(view.get('description') or '')}")
    elif item["kind"] == "sourced":
        parts.append(f"{_italic('Where it comes from, as the assistant gave it:')} {_code(view.get('origin') or '')} "
                     f"{_italic('Quote:')} {_code(view.get('excerpt') or '')}")
    else:
        parts.append(f"{_italic('Reasoning, as the assistant wrote it:')} {_code(view.get('reasoning') or '')}")
    return head + " " + " ".join(parts)


def _render(parsed, used, leaned_on, notes, standing, restated):
    view_of = {item["claim_id"]: item["view"] for item in used + leaned_on}.get
    body = []
    for index, info in enumerate(parsed):
        if info["blank"]:
            body.append("")
            continue
        line = (info["prefix"] + _lead("".join(segment["md"] for segment in info["segments"]))).rstrip(" ")
        following = parsed[index + 1] if index + 1 < len(parsed) else None
        if following and not following["blank"] and _continues(info, following):
            line += "\\"  # a hard line break: a renderer shows the next line on a line of its own
        body.append(line)
    receipts = [_receipt_line(item, notes[item["claim_id"]], view_of) for item in used]
    receipts += [_receipt_line(item, notes[item["claim_id"]], view_of, leaned=True) for item in leaned_on]
    text = re.sub("\n{3,}", "\n\n", "\n".join(body)).strip("\n")
    return (_banner(standing, used, leaned_on, restated) + "\n\n---\n\n" + text
            + "\n\n## *Receipts*\n\n" + _italic(LEGEND) + "\n\n" + "\n".join(receipts) + "\n")


def _continues(info, following):
    """True when a renderer would read ``following`` as more of ``info``'s paragraph (the same
    or a lazy block quote, a lazy list item, a plain line after a plain line)."""
    if info["heading"] or following["heading"] or "- " in following["prefix"]:
        return False
    return following["prefix"].count("> ") <= info["prefix"].count("> ")

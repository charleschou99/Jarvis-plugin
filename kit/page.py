"""Build a claim page: Jarvis writes the numbers, the author writes the words.

Owner: the page builder. Pure functions, no state, no I/O. ``kit/receipts.py`` is the only
caller: ``check_document`` and ``build_document`` look up each claim's standing and pass it
here through one function, ``build``.

The one input shape, a *claim view*, is ``receipts.standing(state, claim_id)`` plus what a
receipt line prints::

    {"claim_id": str, "kind": "computed" | "sourced" | "judgment", "grade": str,
     "facts": [...], "notes": [...], "problems": [...],      # as standing() returns them
     # computed
     "value": number | str, "unit": str | None, "decimals": int | None, "description": str,
     # sourced
     "excerpt": str, "origin": str,                          # origin: where it is said to come from
     # judgment
     "reasoning": str, "depends_on": [claim_id, ...]}

How author text is made inert
-----------------------------
The check is made on what a reader sees, because the page Jarvis prints *is* what the
reader sees. Every piece of author text (statements, typed text, excerpts, descriptions)
goes through one function, ``_clean`` then ``_escape``:

1. ``_clean``: NFKC-normalise (fullwidth, superscript and circled digits become plain digits;
   the fraction ½ becomes 1⁄2), drop every character a reader cannot see (Unicode Cc, Cf,
   Co, Cs, Cn and the blank letters), turn every space and line or paragraph separator into
   a plain space, and drop a combining mark that does not sit on a letter (so a mark cannot
   change how a digit looks). What is left is exactly what will be printed.
2. ``_escape``: every ASCII character that any common Markdown, HTML, LaTeX or emoji
   renderer gives a meaning is written as a named character reference (``&ast;``,
   ``&lsqb;``, ``&amp;`` ...; ``\\~`` for the tilde, which has no named reference). A
   renderer shows a reference as the character itself and never as markup. No backslash
   reaches the page except ``\\-`` and ``\\~``, so ``\\(`` and ``\\[`` math cannot start.
   A body that would start a block (``-``, ``+``, ``=``, ``1.``) has its first mark
   escaped too.

After this no author character is active: no emphasis, code span, link, image, HTML,
comment, entity, math, strikethrough, superscript, table, setext heading or emoji
shortcode. So the long list of tricks (emphasis marks, code spans, backslashes, entities,
comments, combining and zero-width characters, fullwidth, superscript and other-script
digits) cannot matter: each either disappears in step 1, becomes a plain digit in step 1,
or is printed literally in step 2, and the digit check then runs on that printed text.
The renderer does not have to be modelled beyond two facts: a named reference shows as its
character, and lines of one paragraph are joined by a space.

Only Jarvis writes markup: the structure kept at the start of a line (a heading, a bullet,
a block quote, an ordered item whose number is 1 or one more than the item before, printed
``1.`` so the renderer numbers it; any other leading number is the author's text and falls
under the digit rule, its full stop escaped so it cannot start a list), bold
for values and labels, italics for its own words. The author can write neither bold nor
italics, so bold and italic text on a built page come from Jarvis.

Every digit is accounted for (contract invariant 3)
---------------------------------------------------
The page's visible text is modelled paragraph by paragraph (lines a renderer joins are
joined with a space). A *digit* is any character with a Unicode numeric value (digits of
every script, Roman numeral signs, CJK numerals). A *visible number* is a run of digits
joined by single separators (``. , ' ’ · _ ٫ ٬``) or by a single space before exactly
three digits (``17 000``). Each visible number must lie wholly inside one piece Jarvis
placed: a value it printed (with the unit), typed text declared with ``{{"text"}}``, or an
excerpt Jarvis prints beside the citation. A number inside author text is accepted only
when it equals, as a string, a number of the excerpt of an approved sourced claim cited on
the same line; the excerpt is then printed right there. Anything else, including a number
that runs across two pieces (``{{a}}{{"000"}}``), is ``hand_typed_number``.

Units (``unit_problem``)
------------------------
A unit is printed in bold with its value, so it must not read as more digits. After NFKC
it is 1-40 characters with no leading, trailing or double space; it contains only Latin or
Greek letters (combining marks on them allowed), single spaces, ``/`` and ``-`` between
words, ``% ‰ ‱ °`` and currency signs; no character with a numeric value and no ``. , :
; '`` or other separator; it starts with a letter or one of those signs; and every word
with letters has at least one letter that does not look like 0 or 1 (``O o О о Ο ο``, ``l
I ı ι ӏ``, ``Ø``). A scale word in a unit (``million users``) is a note, not a refusal.
When the author wrote the recorded unit right after the value (after at most one space,
case ignored) it is printed once, with the author's spacing; a unit made only of currency
signs written right before the value is printed there instead. A value with no recorded
unit prints bare, and the author's words after it are words.

``value_altered`` is the one refusal about text next to a value, and it is a fact about the
printed characters: with no space between them, a sign before the value, or letters that
look like 0 or 1 against it (directly or through one separator), make the word the value
sits in read as a different number from the one printed. A dash or sign followed by a space
is a pause. Brackets round a value are prose. A look-alike word one space away is the note
``digit_lookalike_next_to_value``; a scale word after a value is ``scale_word_after_value``.
"""
import re
import unicodedata

from .refusals import Refused, finding

KINDS = ("computed", "sourced", "judgment")
COMPUTED_GRADES = ("invalid", "disputed", "recorded", "regenerated", "recalculated", "signed")
MINIMUM_GRADES = ("recorded", "regenerated", "recalculated", "signed")
JUDGMENT_LABEL = "Judgment:"
APPROVAL_FACTS = ("data_approved", "source_approved", "choices_frozen")

# --------------------------------------------------------------------- author text

# Letters a reader cannot see (Unicode calls them letters or symbols, they print as blank).
_BLANK = frozenset("\u115f\u1160\u3164\uffa0\u2800\u034f")
# ASCII characters that a Markdown, HTML, LaTeX or emoji renderer may treat as markup.
_ESCAPES = {
    "\\": "&bsol;", "`": "&grave;", "*": "&ast;", "_": "&lowbar;", "[": "&lsqb;", "]": "&rsqb;",
    "<": "&lt;", ">": "&gt;", "&": "&amp;", "#": "&num;", "|": "&verbar;", "$": "&dollar;",
    "^": "&Hat;", "{": "&lcub;", "}": "&rcub;", ":": "&colon;", "~": "\\~", "=": "&equals;",
}


def _clean(text):
    """Author text exactly as it will be printed: NFKC, invisible characters gone, every
    space a plain space, no combining mark that does not sit on a letter."""
    out = []
    base_is_letter = False
    for char in unicodedata.normalize("NFKC", str(text)):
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


def _escape(text):
    """Printed form of cleaned text: no character in it can act as markup."""
    return "".join(_ESCAPES.get(char, char) for char in text)


def _inert(text):
    """Author text for a Jarvis-written line: cleaned, one line, escaped."""
    return _escape(re.sub(" +", " ", _clean(text)).strip())


def _italic(words):
    return f"*{_inert(words)}*"


# --------------------------------------------------------------------- digits

def _is_digit(char):
    return unicodedata.numeric(char, None) is not None


_SEPARATORS = frozenset(".,'\u2019\u00b7_\u066b\u066c")


def _numbers(chars):
    """Spans (start, end) of visible numbers in a sequence of characters."""
    spans, index, size = [], 0, len(chars)
    while index < size:
        if not _is_digit(chars[index]):
            index += 1
            continue
        start = index
        while True:
            while index < size and _is_digit(chars[index]):
                index += 1
            if (index + 1 < size and chars[index] in _SEPARATORS and _is_digit(chars[index + 1])):
                index += 1
                continue
            if (index + 3 < size and chars[index] == " "
                    and all(_is_digit(c) for c in chars[index + 1:index + 4])
                    and (index + 4 >= size or not _is_digit(chars[index + 4]))):
                index += 1
                continue
            break
        spans.append((start, index))
    return spans


# Letters that read as 0 or 1.
_DIGIT_LIKE_NAMES = frozenset({"O", "OMICRON", "I", "L", "IOTA", "DOTLESS I", "PALOCHKA",
                               "BYELORUSSIAN-UKRAINIAN I", "O WITH STROKE"})


def _digit_like(char):
    if char == "|":
        return True
    if not unicodedata.category(char).startswith("L"):
        return False
    name = unicodedata.name(char, "")
    return " LETTER " in name and name.rsplit(" LETTER ", 1)[1] in _DIGIT_LIKE_NAMES


def _reads_as_digits(word):
    letters = [char for char in word if unicodedata.category(char).startswith("L") or char == "|"]
    return bool(letters) and len(letters) == len(word) and all(_digit_like(c) for c in letters)


SCALE_WORDS = frozenset({
    "%", "\u2030", "\u2031", "percent", "per-cent", "pct", "pc", "percentage", "permille", "bp", "bps", "pp",
    "hundred", "hundreds", "thousand", "thousands", "k", "m", "mm", "mn", "mln", "mio", "million", "millions",
    "b", "bn", "bln", "billion", "billions", "t", "tn", "trillion", "trillions", "lakh", "lakhs", "crore",
    "crores", "dozen", "dozens", "x", "fold", "times", "grand", "squared", "cubed"})


def unit_problem(unit):
    """None when ``unit`` may be printed with a value, else a short plain reason.

    The rule is in the module docstring. ``receipts.record_computed`` may call this to
    refuse a unit when it is recorded; ``build`` refuses a page that would print one."""
    if unit is None or unit == "":
        return None
    if not isinstance(unit, str):
        return "A unit must be text."
    text = unicodedata.normalize("NFKC", unit)
    if not 1 <= len(text) <= 40 or text != text.strip() or "  " in text:
        return "A unit is one to forty characters, with single spaces between words."
    previous = None
    for char in text:
        category = unicodedata.category(char)
        if _is_digit(char):
            return "A unit may not contain a digit or a number sign."
        if char == " " or char in "%\u2030\u2031\u00b0" or category == "Sc":
            pass
        elif char in "/-":
            if previous is None or previous in " /-":
                return "A / or - in a unit must sit between words."
        elif category.startswith("L"):
            if unicodedata.name(char, "").split(" ")[0] not in ("LATIN", "GREEK"):
                return "A unit's letters must be Latin or Greek."
        elif category in ("Mn", "Mc") and previous is not None and unicodedata.category(previous).startswith("L"):
            pass
        else:
            return "A unit may hold letters, spaces, / and -, % and currency or degree signs only."
        previous = char
    if text[-1] in "/-":
        return "A / or - in a unit must sit between words."
    for word in re.split(r"[ /-]+", text):
        if _reads_as_digits(word):
            return "A word of the unit reads as digits."
    return None


def _scale_word(text):
    """True when ``text`` (what follows a value) starts with a word that rescales it."""
    rest = text.lstrip(" ")
    if rest[:1] in ("%", "\u2030", "\u2031"):
        return True
    words = re.findall(r"[^\s.,;:!?()\[\]\"'\u201c\u201d]+", rest)[:2]
    if not words:
        return False
    first = words[0].casefold()
    pair = " ".join(word.casefold() for word in words)
    return first in SCALE_WORDS or first.lstrip("-") in SCALE_WORDS or pair in (
        "per cent", "basis point", "basis points", "per mille", "percentage point", "percentage points")


# --------------------------------------------------------------------- source structure

_MARKER = re.compile(r'\{\{"(.*?)"\}\}|\{\{([^{}]*)\}\}|\[\[([^\[\]]*)\]\]')
_HEADING = re.compile(r"(#{1,6})(?:[ \t]+|$)")
_BULLET = re.compile(r"[-*+][ \t]+")
_ORDERED = re.compile(r"\d{1,9}[.)][ \t]+")
_QUOTE = re.compile(r">[ \t]*")
_LABEL = re.compile(r"(?:(\*\*|__|\*|_)Judgment(?::\1|\1:)|Judgment:)[ \t]*")
_SIGNS = frozenset("+\u2212\u00b1\u2213\ufe62\ufe63\uff0b\uff0d")


def _structure(line, last_ordered=None):
    """(markdown prefix, is heading, body, ordered number) for one source line. An ordered
    item counts as structure only when its number is 1 or one more than the item before
    (``last_ordered``); any other number is the author's text and falls under the digit rule."""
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
        parts.append("> " if token[0] == ">" else "- " if token[0] in "-*+" else "1. ")
        rest = rest[match.end():]
    return "".join(parts), heading, rest, ordered


def _format_value(view):
    value, decimals = view.get("value"), view.get("decimals")
    if isinstance(decimals, int) and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.{decimals}f}"
    return str(value)


def _value_text(view, joint=" ", before=False):
    """(visible, markdown) of a value with its unit; the value is printed as recorded. The
    unit follows after ``joint``, or comes first when ``before`` (a currency sign the author
    wrote in front of the value)."""
    number = _clean(_format_value(view))
    unit = unicodedata.normalize("NFKC", view.get("unit") or "")
    if not unit:
        visible = number
    elif before:
        visible = unit + number
    else:
        visible = number + joint + unit
    return visible, _escape(visible)


def _unit_after(view, text):
    """Length of the author's own copy of the recorded unit at the start of ``text`` (after
    at most one space), and the space; (0, " ") when the author did not write it."""
    unit = unicodedata.normalize("NFKC", view.get("unit") or "")
    if not unit:
        return 0, " "
    for joint in ("", " "):
        size = len(joint) + len(unit)
        written = unicodedata.normalize("NFKC", text[:size])
        boundary = text[size:size + 1]
        if (len(text) >= size and written.casefold() == (joint + unit).casefold()
                and not (boundary.isalnum() or boundary == "_")):
            return size, joint
    return 0, " "


def _unit_before(view, text):
    """True when ``text`` ends with the recorded unit and that unit is a currency sign."""
    unit = unicodedata.normalize("NFKC", view.get("unit") or "")
    return (bool(unit) and all(unicodedata.category(char) == "Sc" for char in unit)
            and unicodedata.normalize("NFKC", text[-len(unit):]) == unit)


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


# --------------------------------------------------------------------- the build

def build(source, claims, *, require="recalculated"):
    """Check and build a page.

    ``source``: the page source (Markdown, one statement per line, see docs/receipts.md).
    ``claims``: a mapping or a function from claim id to a claim view (module docstring), or
    None for a claim that was never recorded. Judgment dependencies are looked up through it.
    ``require``: one of ``MINIMUM_GRADES``.

    Returns::

        {"markdown": str | None,        # None when there is any finding
         "standing": {"grade": str | None, "by_person": bool,
                      "typed": [{"text": str, "line": int}], "notes": int},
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
        elif info["heading"] or (not line.strip() == "" and not info["structured"] and previous_blank):
            last_ordered = None
        previous_blank = not line.strip()
    _check_digits(parsed, view_of, findings, page_notes)
    used = _check_claims(first_use, view_of, findings, require)
    notes = {item["claim_id"]: list(item["view"].get("notes") or []) + page_notes.get(item["claim_id"], [])
             for item in used}
    standing = _standing(used, typed, notes)
    result = {"standing": standing, "findings": findings, "markdown": None,
              "claims": [{"claim_id": item["claim_id"], "kind": item["kind"], "grade": item["grade"],
                          "notes": notes[item["claim_id"]]} for item in used]}
    if not findings:
        result["markdown"] = _render(parsed, used, notes, standing)
    return result


def _parse_line(number, line, view_of, findings, first_use, typed, last_ordered=None):
    """Split a source line into Jarvis-placed and author pieces, with line findings."""
    prefix, heading, body, ordered = _structure(line, last_ordered)
    info = {"number": number, "prefix": prefix, "heading": heading, "blank": not line.strip(),
            "structured": bool(prefix), "segments": [], "ordered": ordered}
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
        view = view_of(match.group(2)) if match.group(2) is not None else None
        unit_first = bool(view and view["kind"] == "computed" and _unit_before(view, preceding))
        if unit_first:
            preceding = preceding[:-len(unicodedata.normalize("NFKC", view.get("unit")))]
        _author(segments, preceding)
        position = match.end()
        if match.group(1) is not None:
            text = _clean(match.group(1))
            segments.append({"kind": "typed", "visible": text, "md": _escape(text)})
            if text.strip():
                typed.append({"text": text, "line": number})
            continue
        claim_id = match.group(2) if match.group(2) is not None else match.group(3)
        view = view_of(claim_id)
        if view is None:
            if claim_id not in reported:
                reported.add(claim_id)
                findings.append(finding("unknown_claim", claim_id, "No claim with this id was recorded.", number))
            segments.append({"kind": "cite", "visible": "[?]", "md": "&lsqb;?&rsqb;"})
            continue
        first_use.setdefault(claim_id, number)
        if match.group(2) is not None:
            if view["kind"] != "computed":
                findings.append(finding("value_marker_not_computed", claim_id,
                                        "Only a calculated value can be printed with {{ }}.", number))
                segments.append({"kind": "cite", "visible": "[?]", "md": "&lsqb;?&rsqb;"})
                continue
            size, joint = (0, " ") if unit_first else _unit_after(view, body[position:])
            position += size
            visible, md = _value_text(view, joint, unit_first)
            segments.append({"kind": "value", "visible": visible, "md": md, "claim_id": claim_id})
        else:
            label = _clean(claim_id)
            segments.append({"kind": "cite", "visible": f"[{label}]", "md": f"&lsqb;{_escape(label)}&rsqb;",
                             "claim_id": claim_id})
            if view["kind"] == "sourced":
                excerpt = re.sub(" +", " ", _clean(view.get("excerpt") or "")).strip()
                segments.append({"kind": "quote", "visible": f" (quote: \u201c{excerpt}\u201d)",
                                 "md": f" (*quote:* \u201c{_escape(excerpt)}\u201d)", "claim_id": claim_id})
    _author(segments, body[position:])
    # The first author text of a line starts the block: no leading space, no block mark.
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
    letters = "".join(char for char in shown if char.isalnum()).casefold().translate(_LATIN_LOOKALIKES)
    if letters in ("receipts", "receipt"):
        findings.append(finding("reserved_heading", None, "Jarvis writes the only Receipts section.", number))
    if not heading and not receipted and "".join(s["visible"] for s in segments).strip():
        findings.append(finding("unreceipted_statement", None, "This sentence has no receipt marker.", number))
    info["cites"] = cites
    if not heading and not "".join(s["visible"] for s in segments).strip():
        # Nothing to show: an empty list item or quote would continue the paragraph above
        # as text ("1.") or turn it into a heading ("-"), so the line is printed blank.
        info.update(blank=True, prefix="", segments=[])
    return info


# Cyrillic and Greek letters drawn like Latin ones, for the reserved-heading check only.
_LATIN_LOOKALIKES = str.maketrans("\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04bb"
                                  "\u03bf\u03c1\u03bd\u03b1\u03b5\u03b9\u03ba\u03c4\u03c7",
                                  "aeopcyxijsdhopvaeiktx")


def _author(segments, raw):
    if raw:
        text = _clean(raw)
        segments.append({"kind": "text", "visible": text, "md": _escape(text)})


def _paragraphs(parsed):
    """Lists of lines that a renderer shows as one paragraph."""
    groups, current = [], []
    for info in parsed:
        if info["blank"]:
            if current:
                groups.append(current)
            current = []
            continue
        if current and (current[-1]["heading"] or info["structured"]):
            groups.append(current)
            current = []
        current.append(info)
        if info["heading"]:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def _check_digits(parsed, view_of, findings, page_notes):
    """Invariant 3 on the visible text, plus how values read next to author text."""
    for group in _paragraphs(parsed):
        chars, owners, pieces = [], [], []
        for line_index, info in enumerate(group):
            if line_index:
                if chars and chars[-1] != " ":
                    chars.append(" ")
                    owners.append(None)
            for segment in info["segments"]:
                piece = len(pieces)
                pieces.append({**segment, "line": info["number"], "info": info, "start": len(chars)})
                for char in segment["visible"]:
                    if char == " " and chars and chars[-1] == " ":
                        continue  # a renderer shows a run of spaces as one
                    chars.append(char)
                    owners.append(piece)
                pieces[-1]["end"] = len(chars)
        bad_lines = {}
        covered_by_line = {}
        for start, end in _numbers(chars):
            digit_owners = {owners[i] for i in range(start, end) if _is_digit(chars[i])}
            token = _sign_before(chars, start) + "".join(chars[start:end])
            owner_pieces = [pieces[i] for i in digit_owners if i is not None]
            line = owner_pieces[0]["line"] if owner_pieces else group[0]["number"]
            if len(digit_owners) == 1 and owner_pieces and owner_pieces[0]["kind"] in ("value", "typed", "quote"):
                continue
            if len(digit_owners) == 1 and owner_pieces and owner_pieces[0]["kind"] == "text":
                info = owner_pieces[0]["info"]
                excerpts = _approved_excerpts(info, view_of)
                if any(token in numbers for _, numbers in excerpts):
                    covered_by_line.setdefault(info["number"], (info, excerpts, []))[2].append(token)
                    continue
            bad_lines.setdefault(line, []).append(token)
        for line, tokens in bad_lines.items():
            findings.append(finding("hand_typed_number", None,
                                    "Numbers that are not a printed value, a quote or text marked as typed: "
                                    + ", ".join(tokens), line))
        for number, (info, excerpts, tokens) in covered_by_line.items():
            if not _in_order(tokens, [numbers for _, numbers in excerpts]):
                for claim_id, _ in excerpts:
                    page_notes.setdefault(claim_id, []).append({"note": "quote_order_differs", "line": number})
        _check_values(chars, owners, pieces, findings, page_notes)


def _sign_before(chars, start):
    """``-`` when a sign is written right against the number at ``start`` (after a space, an
    opening bracket or the start), so a reader sees a negative number; else ``""``. A plus
    sign is kept as ``+``."""
    if start and _is_sign(chars[start - 1]) and (
            start == 1 or chars[start - 2] == " " or unicodedata.category(chars[start - 2]) in ("Ps", "Pi")):
        return "+" if chars[start - 1] in "+\uff0b\ufe62" else "-"
    return ""


def _approved_excerpts(info, view_of):
    out = []
    for claim_id in dict.fromkeys(info.get("cites", [])):
        view = view_of(claim_id)
        if view and view["kind"] == "sourced" and view.get("grade") == "excerpt_matched" and not view.get("problems"):
            chars = list(re.sub(" +", " ", _clean(view.get("excerpt") or "")))
            out.append((claim_id, [_sign_before(chars, a) + "".join(chars[a:b]) for a, b in _numbers(chars)]))
    return out


def _in_order(tokens, excerpts):
    """True when the tokens can be read off the excerpts left to right, each in its order."""
    positions = [0] * len(excerpts)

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

    return fits(0, positions)


def _is_sign(char):
    return char in _SIGNS or char == "-" or unicodedata.category(char) == "Pd"


_GLUE = "[.,'\u2019\u00b7_]?"
_WORD = "[^\\s.,;:!?()\\[\\]\u201c\u201d\"]+"


def _check_values(chars, owners, pieces, findings, page_notes):
    """One fact about what a reader sees, checked on the printed characters: the word a
    printed value sits in, with no space around it, reads as a different number from the
    one Jarvis printed (``value_altered``). That is a sign glued in front (a reader sees
    -17 where 17 was recorded) or letters that look like 0 or 1 glued to it directly or by
    one separator (17,ооо). A dash or sign with a space after it is a pause, not a sign.
    Notes, never refusals: a scale word after the value, a look-alike word one space away."""
    for piece in pieces:
        if piece["kind"] != "value":
            continue
        before = "".join(chars[:piece["start"]])
        after = "".join(chars[piece["end"]:])
        problem = None
        if before and _is_sign(before[-1]) and (
                len(before) == 1 or before[-2] == " " or unicodedata.category(before[-2]) in ("Ps", "Pi")):
            problem = "a sign written right before it"
        elif (before and before[-1] in ".,\u00b7\u066b" and (len(before) == 1 or not _is_digit(before[-2]))
              and not before[-2:-1].isalpha()):
            problem = "a decimal point written right before it"
        glued = [re.match(_GLUE + "(" + _WORD + ")", after), re.search("(" + _WORD + ")" + _GLUE + "$", before)]
        if problem is None and any(match and _reads_as_digits(match.group(1)) for match in glued):
            problem = "letters that look like digits written right against it"
        if problem:
            findings.append(finding("value_altered", piece["claim_id"],
                                    f"Text touching a printed value changes the number a reader sees: {problem}.",
                                    piece["line"]))
            continue
        spaced = [re.match(" (" + _WORD + ")", after), re.search("(" + _WORD + ") $", before)]
        if any(match and len(match.group(1)) > 1 and _reads_as_digits(match.group(1)) for match in spaced):
            page_notes.setdefault(piece["claim_id"], []).append({"note": "digit_lookalike_next_to_value",
                                                                 "line": piece["line"]})
        if _scale_word(after):
            page_notes.setdefault(piece["claim_id"], []).append({"note": "scale_word_after_value",
                                                                 "line": piece["line"]})


def _check_claims(first_use, view_of, findings, require):
    """Problems, grades and units of the claims a page uses; judgments' dependencies too."""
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
    seen = set(first_use)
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
            for problem in view.get("problems") or []:
                findings.append(finding(problem.get("reason", "invalid_claim"), problem.get("subject") or dependency,
                                        "Leaned on by an opinion: " + str(problem.get("detail", "")), item["line"]))
            if view["kind"] == "judgment":
                pending.extend(view.get("depends_on") or [])
    return used


def _person(fact):
    return fact.get("by") == "person" and fact.get("channel") == "review_page"


def _signed_by_person(view):
    return view.get("grade") == "signed" and any(
        f.get("fact") == "signed" and _person(f) for f in view.get("facts") or [])


def _standing(used, typed, notes):
    computed = [item for item in used if item["kind"] == "computed"]
    grades = [item["grade"] for item in computed]
    lowest = min(grades, key=lambda g: COMPUTED_GRADES.index(g) if g in COMPUTED_GRADES else -1) if grades else None
    approvals = [fact for item in used for fact in item["view"].get("facts") or []
                 if fact.get("fact") in APPROVAL_FACTS]
    by_person = (bool(computed) and all(_signed_by_person(item["view"]) for item in computed)
                 and all(_person(fact) for fact in approvals))
    return {"grade": lowest, "by_person": by_person, "typed": typed,
            "notes": sum(len(items) for items in notes.values())}


# --------------------------------------------------------------------- wording

_ONES = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
         "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety")


def _count(number, noun):
    """A count in words (outside the Receipts section Jarvis writes no digits of its own)."""
    if number < 20:
        words = _ONES[number]
    elif number < 100:
        words = _TENS[number // 10] + ("-" + _ONES[number % 10] if number % 10 else "")
    else:
        words = "more than ninety-nine"
    return f"{words} {noun}{'' if number == 1 else 's'}"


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
    "second_calculation_agreed": "A second calculation, written by {who}, got the same value.",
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
    "quote_order_differs": "A sentence gives the quoted numbers in a different order from the source.",
    "digit_lookalike_next_to_value": "Next to this value is a word made of letters that look like 0 or 1, "
                                     "which can read as more digits.",
}

_GRADE_WORDS = {
    "recorded": "No person has checked the numbers, and at least one was calculated only once.",
    "regenerated": "No person has checked the numbers. Jarvis ran each again and got the same value, but at "
                   "least one has no second calculation that agreed.",
    "recalculated": "No person has checked the numbers. Each was calculated twice, and both answers agreed.",
    "signed": "No person has checked the numbers. Each was calculated twice, and both answers agreed.",
}


def _fact_sentence(fact):
    code = fact.get("fact")
    if code == "data_not_approved" and fact.get("origin") != "bundled_example":
        code = "data_registered"
    if code == "signed" and not _person(fact):
        return f"Marked as signed by {_who(fact)}. No person signed it on the review page."
    template = _FACTS.get(code, "Another step was recorded by {who}.")
    who = _who(fact)
    return template.format(who=who, Who=who[:1].upper() + who[1:])


def _note_sentence(note):
    from .plain_words import NOTES, note as plain_note
    if note.get("note") in NOTE_WORDS:
        return NOTE_WORDS[note["note"]]
    if note.get("note") in NOTES:
        return plain_note(note)
    return "Jarvis noted something here for a reader to look at."


def _banner(standing, used):
    computed = [item for item in used if item["kind"] == "computed"]
    if not computed:
        grade_line = "There are no calculated numbers on this page."
    elif standing["by_person"]:
        grade_line = ("A person signed every calculated number on this page on the review page, and approved "
                      "the data and sources there.")
    elif all(_signed_by_person(item["view"]) for item in computed):
        grade_line = ("A person signed every calculated number on the review page. Some data, sources or final "
                      "choices were approved only in chat or at the command line.")
    else:
        grade_line = _GRADE_WORDS.get(standing["grade"], "No person has checked the numbers.")
    notes = standing["notes"]
    notes_line = ("The claims carry no notes." if not notes else
                  f"The claims carry {_count(notes, 'note')}. Each is listed under Receipts.")
    lines = [_italic("Jarvis wrote this box, the numbers in bold and every word in bold or italics. "
                     "The assistant wrote the rest."),
             _italic(grade_line), _italic(notes_line)]
    texts = list(dict.fromkeys(item["text"].strip() for item in standing["typed"]))
    if texts:
        lines.append(_italic("Typed by the assistant and not checked:") + " "
                     + ", ".join(f"\u201c{_inert(text)}\u201d" for text in texts))
    else:
        lines.append(_italic("Nothing was typed in that Jarvis did not check."))
    lines.append(_italic("Jarvis checks numbers written as digits, not what the words say."))
    return "\n>\n".join("> " + line for line in lines)


LEGEND = ("How to read this section. Each line names a claim, says what it is and how far it was checked, and "
          "who did each step and how. The assistant in chat means a step was done through the chat window, "
          "where the assistant can act on its own. Only a person on the review page means a person clicked in "
          "the page Jarvis opened in the browser. Grades of a calculated number, weakest first: recorded "
          "(calculated once), regenerated (Jarvis ran it again and got the same value), recalculated (a second "
          "calculation also agreed), signed (a person also signed it on the review page). A quote graded "
          "excerpt matched was found word for word in a saved copy of its source. A judgment is an opinion.")


def _receipt_line(item, notes):
    view, claim_id = item["view"], item["claim_id"]
    head = f"- **&lsqb;{_escape(_clean(claim_id))}&rsqb;**"
    grade = (item["grade"] or "").replace("_", " ")
    parts = []
    if item["kind"] == "computed":
        _, value_md = _value_text(view)
        parts.append(f"{_italic('Calculated value')} **{value_md}**, {_italic('grade')} {_inert(grade)}.")
    elif item["kind"] == "sourced":
        parts.append(f"{_italic('Quoted from a saved source, grade')} {_inert(grade)}.")
    else:
        depends = ", ".join(_inert(claim) for claim in view.get("depends_on") or []) or "nothing"
        parts.append(f"{_italic('An opinion, not a fact. It leans on')} {depends}.")
    parts.extend(_inert(_fact_sentence(fact)) for fact in view.get("facts") or [])
    if notes:
        parts.append(_italic("Notes:") + " " + " ".join(_inert(_note_sentence(note)) for note in notes))
    if item["kind"] == "computed":
        parts.append(f"{_italic('The description, as the assistant wrote it:')} "
                     f"\u201c{_inert(view.get('description') or '')}\u201d")
    elif item["kind"] == "sourced":
        parts.append(f"{_italic('Where it comes from, as the assistant gave it:')} "
                     f"\u201c{_inert(view.get('origin') or '')}\u201d "
                     f"{_italic('Quote:')} \u201c{_inert(view.get('excerpt') or '')}\u201d")
    else:
        parts.append(f"{_italic('Reasoning, as the assistant wrote it:')} \u201c{_inert(view.get('reasoning') or '')}\u201d")
    return head + " " + " ".join(parts)


def _segment_md(previous_char, segment, next_char):
    """Markdown of a piece; bold values get a space where a renderer would not close them."""
    if segment["kind"] != "value":
        return segment["md"]
    md = f"**{segment['md']}**"
    visible = segment["visible"]

    def punct(char):
        return unicodedata.category(char)[0] in "PS"

    if visible and punct(visible[0]) and previous_char and not (previous_char.isspace() or punct(previous_char)):
        md = " " + md
    if visible and punct(visible[-1]) and next_char and not (next_char.isspace() or punct(next_char)):
        md = md + " "
    return md


def _render(parsed, used, notes, standing):
    body = []
    for info in parsed:
        if info["blank"]:
            body.append("")
            continue
        segments = info["segments"]
        out = []
        for index, segment in enumerate(segments):
            previous = segments[index - 1]["visible"][-1:] if index else ""
            following = segments[index + 1]["visible"][:1] if index + 1 < len(segments) else ""
            out.append(_segment_md(previous, segment, following))
        body.append((info["prefix"] + _lead("".join(out))).rstrip(" "))
    receipts = [_receipt_line(item, notes[item["claim_id"]]) for item in used]
    page = (_banner(standing, used) + "\n\n" + "\n".join(body).strip("\n") + "\n\n## *Receipts*\n\n"
            + _italic(LEGEND) + "\n\n" + "\n".join(receipts) + "\n")
    return page

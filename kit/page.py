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
an ordered item, always printed ``1.`` so the renderer numbers it, a block quote), bold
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
"""
import re
import unicodedata

from .refusals import Refused, finding

KINDS = ("computed", "sourced", "judgment")
COMPUTED_GRADES = ("invalid", "disputed", "recorded", "regenerated", "recalculated", "signed")
MINIMUM_GRADES = ("recorded", "regenerated", "recalculated", "signed")
JUDGMENT_LABEL = "Judgment:"
APPROVAL_FACTS = ("data_approved", "source_approved")

# --------------------------------------------------------------------- author text

# Letters a reader cannot see (Unicode calls them letters or symbols, they print as blank).
_BLANK = frozenset("\u115f\u1160\u3164\uffa0\u2800\u034f")
# ASCII characters that a Markdown, HTML, LaTeX or emoji renderer may treat as markup.
_ESCAPES = {
    "\\": "&bsol;", "`": "&grave;", "*": "&ast;", "_": "&lowbar;", "[": "&lsqb;", "]": "&rsqb;",
    "<": "&lt;", ">": "&gt;", "&": "&amp;", "#": "&num;", "|": "&verbar;", "$": "&dollar;",
    "^": "&Hat;", "{": "&lcub;", "}": "&rcub;", ":": "&colon;", "~": "\\~", "=": "&equals;",
}
_LEAD_ESCAPES = {"-": "\\-", "+": "&plus;"}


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


def _escape(text, *, lead=False):
    """Printed form of cleaned text: no character in it can act as markup."""
    out = [_ESCAPES.get(char, char) for char in text]
    if lead and text:
        if text[0] in _LEAD_ESCAPES:
            out[0] = _LEAD_ESCAPES[text[0]]
        match = re.match(r"\d+([.)])", text)
        if match:
            index = match.end() - 1
            out[index] = "&period;" if match.group(1) == "." else "&rpar;"
    return "".join(out)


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


def _number_strings(text):
    chars = list(text)
    return ["".join(chars[a:b]) for a, b in _numbers(chars)]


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


def _structure(line):
    """(markdown prefix, is heading, body) for one source line."""
    rest = line.lstrip(" \t")
    parts, heading = [], False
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
        parts.append("> " if token[0] == ">" else "- " if token[0] in "-*+" else "1. ")
        rest = rest[match.end():]
    return "".join(parts), heading, rest


def _format_value(view):
    value, decimals = view.get("value"), view.get("decimals")
    if isinstance(decimals, int) and isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:.{decimals}f}"
    return str(value)


def _value_text(view):
    """(visible, markdown) of a value with its unit; the value is printed as recorded."""
    number = _clean(_format_value(view))
    unit = unicodedata.normalize("NFKC", view.get("unit") or "")
    visible = number + (" " + unit if unit else "")
    return visible, _escape(visible)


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
    parsed = []
    for number, line in enumerate(lines, 1):
        parsed.append(_parse_line(number, line, view_of, findings, first_use, typed))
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


def _parse_line(number, line, view_of, findings, first_use, typed):
    """Split a source line into Jarvis-placed and author pieces, with line findings."""
    prefix, heading, body = _structure(line)
    info = {"number": number, "prefix": prefix, "heading": heading, "blank": not line.strip(),
            "structured": bool(prefix), "segments": []}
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
        _author(segments, body[position:match.start()])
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
            visible, md = _value_text(view)
            segments.append({"kind": "value", "visible": visible, "md": md, "claim_id": claim_id,
                             "unitless": not view.get("unit")})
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
        segment["md"] = _escape(segment["visible"], lead=True)
        if segment["visible"]:
            break
    shown = "".join(s["visible"] for s in segments if s["kind"] in ("text", "typed"))
    letters = "".join(char for char in shown if char.isalnum()).casefold()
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
            token = "".join(chars[start:end])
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


def _approved_excerpts(info, view_of):
    out = []
    for claim_id in dict.fromkeys(info.get("cites", [])):
        view = view_of(claim_id)
        if view and view["kind"] == "sourced" and view.get("grade") == "excerpt_matched" and not view.get("problems"):
            out.append((claim_id, _number_strings(re.sub(" +", " ", _clean(view.get("excerpt") or "")))))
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


def _check_values(chars, owners, pieces, findings, page_notes):
    """A sign written before a value, brackets round a value with no unit and a word that
    reads as digits next to a value change the number a reader sees (``value_altered``). A
    scale word after a value is a note on the claim."""
    for index, piece in enumerate(pieces):
        if piece["kind"] != "value":
            continue
        before = "".join(chars[:piece["start"]]).rstrip(" ")
        after = "".join(chars[piece["end"]:])
        problem = None
        if before and before[-1] in _SIGNS | {"-"} or (before and unicodedata.category(before[-1]) == "Pd"):
            ahead = before[:-1]
            if not ahead or ahead[-1] == " " or unicodedata.category(ahead[-1]) == "Ps":
                problem = "a sign written before it"
        if problem is None and piece["unitless"] and before.endswith("(") and after.lstrip(" ").startswith(")"):
            problem = "brackets round a value with no unit, which reads as a negative number"
        if problem is None:
            next_word = re.match(r"([ .,'\u2019]*)([^\s.,;:!?()]*)", after)
            prev_word = re.search(r"([^\s.,;:!?()]*)([ .,'\u2019]*)$", "".join(chars[:piece["start"]]))
            for joint, word in ((next_word.group(1), next_word.group(2)), (prev_word.group(2), prev_word.group(1))):
                if word and _reads_as_digits(word) and (len(word) > 1 or " " not in joint):
                    problem = "a word next to it that reads as digits"
        if problem:
            findings.append(finding("value_altered", piece["claim_id"],
                                    f"Text next to a printed value changes the number a reader sees: {problem}.",
                                    piece["line"]))
        elif _scale_word(after):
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
    "source_approved": "The source was approved by {who}.",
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
    if code == "signed" and not _person(fact):
        return f"Marked as signed by {_who(fact)}. No person signed it on the review page."
    template = _FACTS.get(code, "Another step was recorded by {who}.")
    who = _who(fact)
    return template.format(who=who, Who=who[:1].upper() + who[1:])


def _note_sentence(note):
    words = NOTE_WORDS.get(note.get("note"), "Jarvis noted something here for a reader to look at.")
    return words


def _banner(standing, used):
    computed = [item for item in used if item["kind"] == "computed"]
    if not computed:
        grade_line = "There are no calculated numbers on this page."
    elif standing["by_person"]:
        grade_line = ("A person signed every calculated number on this page on the review page, and approved "
                      "the data and sources there.")
    elif all(_signed_by_person(item["view"]) for item in computed):
        grade_line = ("A person signed every calculated number on the review page. Some data or sources were "
                      "approved only in chat or at the command line.")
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
        body.append((info["prefix"] + "".join(out)).rstrip(" "))
    receipts = [_receipt_line(item, notes[item["claim_id"]]) for item in used]
    page = (_banner(standing, used) + "\n\n" + "\n".join(body).strip("\n") + "\n\n## *Receipts*\n\n"
            + _italic(LEGEND) + "\n\n" + "\n".join(receipts) + "\n")
    return page

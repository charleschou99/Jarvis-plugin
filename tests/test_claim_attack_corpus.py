"""Every attack found on claim receipts 0.7.0, kept as a permanent test of the new claim.

Two independent attackers left runnable probes (a first set, probes 01 to 36, and a second
set, probes 01 to 41 and 50 to 52). Each probe here is rewritten on invented data and
asserts the claim of the rework, which is not "this is refused" but "a built page never
tells the reader more than Jarvis can back up". Each test makes one or more of four
assertions, always on returned data (reason codes, ``standing`` facts and notes, ``by``,
``channel``, grades, the ``typed`` list, digits on the built page), never on wording:

* Refused: the attack breaks a fact Jarvis can establish. Where the rework contract leaves
  the reason code to a builder, any reason is accepted and a comment says so.
* Built, and truthfully labelled: the page builds, and ``receipts.standing`` says who did
  what through which channel (a calculation written in chat is ``by`` ``assistant``,
  ``channel`` ``chat``; nobody signed it).
* Digits the reader sees equal the receipt: every number a reader of the built page sees
  outside the Receipts section is a recorded value as recorded, inside a shown excerpt,
  or in the ``typed`` list. ``reader_numbers`` below works out what a reader sees.
* A person's word cannot be produced from chat: nothing reachable from a chat tool yields
  grade ``signed``, channel ``review_page`` or ``by_person`` True.

The chat surface is the real ``receipt_tools.register`` called on a stand-in for the MCP
server, so each call goes through the same functions a chat client reaches (the tools are
called as Python functions; their argument models are not enforced). Splitting a dataset
is a server tool outside ``receipt_tools``; it reaches ``exploration.split``, which the
tests call directly.

Honest-use probes (first set 30, 31, 32, 37; second set 60 to 69) are covered elsewhere.
Everything here is invented: Acme, the example.org addresses, the rows and the numbers.
The bundled examples (synthetic-software-ab, synthetic-range-gap) are Jarvis's own
synthetic data.
"""
from hashlib import sha256
import html
import importlib
import inspect
import itertools
import json
import os
import pathlib
import re
import sqlite3
import string
import subprocess
import sys
import tempfile
import types
import unicodedata
import unittest
import urllib.request
from unittest import mock

_HERE = str(pathlib.Path(__file__).resolve().parent)
_ROOT = str(pathlib.Path(__file__).resolve().parents[1])
_FIXTURES = str(pathlib.Path(_ROOT) / "behavior_tests")  # claim_fixtures lives with the behaviour tests
for _path in (_ROOT, _FIXTURES, _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claim_fixtures import ClaimTestCase  # noqa: E402
from kit import calc_programs, dataset_proposals, exploration, receipts, recompute, source_approvals  # noqa: E402
from kit.refusals import Refused  # noqa: E402

ROOT = pathlib.Path(_ROOT)
BUNDLED = "synthetic-software-ab"      # bundled example: user_id, variant, converted (62 training users)
RANGE = "synthetic-range-gap"          # bundled example: date, open, high, low


# ====================================================================== what a reader sees
#
# A built page is Markdown. A chat window renders it (some with raw HTML, some without);
# a file viewer shows it as typed. ``reader_numbers`` takes the union of the numbers a
# reader could see in each of these views, with and without the characters a screen does
# not draw, and with right-to-left overrides applied, so a number joined by markup or an
# invisible character in any one view is seen.

_ASCII_PUNCT = frozenset(string.punctuation)
_FILLERS = frozenset("\u115f\u1160\u3164\uffa0\u2800\u180e")      # letters drawn as nothing
_DASHES = frozenset("-\u2010\u2011\u2012\u2013\u2014\u2015\u2043\u2212\u2796\ufe58\ufe63\uff0d\u2e3a\u2e3b")
_THIN_SPACES = frozenset("\u00a0\u2007\u2008\u2009\u200a\u202f\u205f")   # read as thousands separators
_JOINERS = frozenset(".,'\u2019\u00b7\u2027\u0387\u2219\u22c5\u066b\u066c") | _THIN_SPACES
_DIGIT_LOOKALIKES = {**dict.fromkeys("Oo\u041e\u043e\u039f\u03bf\u0555\u0585\u3007", "0"),
                     **dict.fromkeys("lI|\u04c0\u04cf\u0406\u0456\u01c0", "1")}
_LATIN_LOOKALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455\u0501\u04bb\u0410\u0412\u0415\u041a\u041c\u041d"
    "\u041e\u0420\u0421\u0422\u0425\u0406\u0408\u0405\u03bf\u03c1\u03bd\u03b1\u039f\u03a1\u0391\u0392\u0395\u0397"
    "\u0399\u039a\u039c\u039d\u03a4\u03a7",
    "aeopcyxijsdhABEKMHOPCTXIJSopvaOPABEHIKMNTX")
_HIDDEN_ELEMENTS = frozenset({"script", "style", "template", "head", "title", "noscript"})
_VOID_ELEMENTS = frozenset({"br", "img", "hr", "meta", "link", "input", "wbr", "source", "area", "base", "col"})
_ENTITY = re.compile(r"&(?:#[0-9]{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});")
_AUTOLINK = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*|[^\s<>@]+@[^\s<>@]+)>")
_TAG = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9-]*)((?:\s+[^\s\"'>/=]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s\"'=<>`]+))?)*)"
                  r"\s*(/?)>")
_IMAGE = re.compile(r"!\[((?:[^\]\\]|\\.)*)\]\(\s*(<[^>]*>|[^\s)]*)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
_LINK = re.compile(r"\[((?:[^\]\\]|\\.)*)\]\(\s*(<[^>]*>|[^\s)]*)(?:\s+(?:\"[^\"]*\"|'[^']*'|\([^)]*\)))?\s*\)")
_ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_SETEXT_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*")
_THEMATIC = re.compile(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})")
_LIST_OR_QUOTE = re.compile(r" {0,3}(?:>[ \t]?|[-+*](?:[ \t]+|$))")
_ORDERED = re.compile(r"( {0,3}(?:>[ \t]?)*)([0-9]{1,9})([.)])(?=[ \t]|$)")
_TABLE_DELIMITER = re.compile(r"\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*")


def invisible(char):
    """True for a character a screen draws as nothing (format, combining and filler characters)."""
    if char in "\n\t\r":
        return False
    return char in _FILLERS or unicodedata.category(char) in ("Cf", "Mn", "Me", "Cc", "Zl", "Zp")


def _digit(char):
    return unicodedata.digit(char, None)


def _protect(text):
    """Text shown literally (a code block): every ASCII punctuation mark escaped."""
    return "".join("\\" + char if char in _ASCII_PUNCT else char for char in text)


def _block_text(line):
    """The text of one line once block structure (quote, heading, list marker) is taken off."""
    if _THEMATIC.fullmatch(line) or _SETEXT_UNDERLINE.fullmatch(line) or _TABLE_DELIMITER.fullmatch(line):
        return ""
    heading = _ATX.match(line)
    if heading:
        return heading.group(2) or ""
    while True:
        marker = _LIST_OR_QUOTE.match(line)
        if not marker or not marker.group():
            return line
        line = line[marker.end():]


def _skip_hidden(text, start, name):
    """Index after the element ``name`` that opens before ``start`` (its content is not drawn)."""
    closing = re.compile(r"</%s\s*>" % re.escape(name), re.I).search(text, start)
    return closing.end() if closing else len(text)


def _inline(text, raw_html, images):
    """Render Markdown inline syntax to the characters a reader sees.

    ``raw_html`` True renders HTML (tags vanish, comments and hidden elements hide their
    content); False shows HTML as typed, as chat windows that escape HTML do. Images found
    are appended to ``images``.
    """
    tokens = []          # ("t", text) or ["d", char, count, can_open, can_close, used]
    i, n = 0, len(text)
    while i < n:
        char = text[i]
        if char == "\\" and i + 1 < n and (text[i + 1] in _ASCII_PUNCT or text[i + 1] == "\n"):
            tokens.append(("t", text[i + 1]))
            i += 2
            continue
        if char == "`":
            run = len(text[i:]) - len(text[i:].lstrip("`"))
            close = re.compile(r"(?<!`)`{%d}(?!`)" % run).search(text, i + run)
            if close:
                code = text[i + run:close.start()].replace("\n", " ")
                if len(code) > 2 and code[0] == code[-1] == " ":
                    code = code[1:-1]
                tokens.append(("t", code))
                i = close.end()
            else:
                tokens.append(("t", "`" * run))
                i += run
            continue
        if char == "&":
            entity = _ENTITY.match(text, i)
            if entity and html.unescape(entity.group()) != entity.group():
                tokens.append(("t", html.unescape(entity.group())))
                i = entity.end()
                continue
            tokens.append(("t", "&"))
            i += 1
            continue
        if char == "<":
            link = _AUTOLINK.match(text, i)
            if link:
                tokens.append(("t", link.group(1)))
                i = link.end()
                continue
            if raw_html:
                for opener, closer in (("<!--", "-->"), ("<?", "?>"), ("<![CDATA[", "]]>"), ("<!", ">")):
                    if text.startswith(opener, i):
                        end = text.find(closer, i + len(opener))
                        i = n if end < 0 else end + len(closer)
                        break
                else:
                    tag = _TAG.match(text, i)
                    if not tag:
                        tokens.append(("t", "<"))
                        i += 1
                        continue
                    closing, name, attrs, selfclosing = tag.group(1), tag.group(2).lower(), tag.group(3), tag.group(4)
                    i = tag.end()
                    if name == "img" and not closing:
                        images.append(attrs)
                    elif name == "br":
                        tokens.append(("t", "\n"))
                    elif not closing and not selfclosing and name not in _VOID_ELEMENTS and (
                            name in _HIDDEN_ELEMENTS or re.search(r"(?:^|\s)hidden(?:\s|=|$)|display\s*:\s*none"
                                                                  r"|visibility\s*:\s*hidden", attrs, re.I)):
                        i = _skip_hidden(text, i, name)
                continue
            tokens.append(("t", "<"))
            i += 1
            continue
        if char == "!" and text.startswith("![", i):
            image = _IMAGE.match(text, i)
            if image:
                images.append(image.group(2))
                tokens.append(("t", _inline(image.group(1), raw_html, images)))
                i = image.end()
                continue
        if char == "[":
            link = _LINK.match(text, i)
            if link:
                tokens.append(("t", _inline(link.group(1), raw_html, images)))
                i = link.end()
                continue
        if char in "*_~":
            run = len(text[i:]) - len(text[i:].lstrip(char))
            before = text[i - 1] if i else " "
            after = text[i + run] if i + run < n else " "
            can_open, can_close = not after.isspace(), not before.isspace()
            if char == "_":
                can_open = can_open and not before.isalnum()
                can_close = can_close and not after.isalnum()
            tokens.append(["d", char, run, can_open, can_close, False])
            i += run
            continue
        tokens.append(("t", char))
        i += 1
    openers = []
    for index, token in enumerate(tokens):
        if token[0] != "d":
            continue
        _, char, _count, can_open, can_close, _used = token
        match = next((k for k in range(len(openers) - 1, -1, -1) if tokens[openers[k]][1] == char), None)
        if can_close and match is not None:
            tokens[openers[match]][5] = token[5] = True
            del openers[match:]
        elif can_open:
            openers.append(index)
    return "".join(token[1] if token[0] == "t" else ("" if token[5] else token[1] * token[2]) for token in tokens)


def render(markdown, *, raw_html=True, images=None):
    """The text a chat window draws for ``markdown`` (block structure off, inline syntax applied)."""
    images = [] if images is None else images
    out, fence = [], None
    for line in markdown.split("\n"):
        stripped = line.lstrip(" ")
        opening = re.match(r"(`{3,}|~{3,})", stripped) if len(line) - len(stripped) < 4 else None
        if fence:
            if opening and opening.group(1)[0] == fence[0] and len(opening.group(1)) >= len(fence):
                fence = None
            else:
                out.append(_protect(line))
            continue
        if opening:
            fence = opening.group(1)
            continue
        out.append(_block_text(line))
    return _inline("\n".join(out), raw_html, images)


def _bidi_applied(text):
    """Text as drawn when a right-to-left override (U+202E ... U+202C) reverses a run."""
    return re.sub("\u202e([^\u202c\n]*)\u202c?", lambda match: match.group(1)[::-1], text)


def numbers_in(text):
    """The numbers in plain ``text`` as a reader reads them.

    A number is a run of digits (any script, superscripts and fullwidth forms included)
    joined by decimal or thousands marks, thin spaces or digit look-alikes after a mark
    (17,OOO reads as 17,000); a dash right before it, not after a letter or digit, makes it
    negative. Each is normalised: ASCII digits, every dash as "-", thin spaces as U+202F.
    """
    found = []
    i, n = 0, len(text)
    while i < n:
        if _digit(text[i]) is None:
            i += 1
            continue
        start, parts, j = i, [], i
        while j < n:
            char = text[j]
            if _digit(char) is not None:
                parts.append((str(_digit(char)), "d"))
            elif char in _DIGIT_LOOKALIKES and parts:
                parts.append((_DIGIT_LOOKALIKES[char], "c"))
            elif char in _JOINERS and j + 1 < n and (_digit(text[j + 1]) is not None or (
                    text[j + 1] in _DIGIT_LOOKALIKES and parts)):
                parts.append(("\u202f" if char in _THIN_SPACES else char, "j"))
            else:
                break
            j += 1
        if j < n and unicodedata.category(text[j]).startswith("L"):
            while parts and parts[-1][1] == "c":      # 2Olympics: the look-alikes belong to a word
                parts.pop()
        while parts and parts[-1][1] in "cj" and not any(kind == "j" for _, kind in parts):
            parts.pop()
        while parts and parts[-1][1] == "j":
            parts.pop()
        signed = start and text[start - 1] in _DASHES and (start < 2 or not text[start - 2].isalnum())
        found.append(("-" if signed else "") + "".join(value for value, _ in parts))
        i = j
    return found


def split_receipts(markdown):
    """(body, receipts): the page before and from the LAST heading that reads "Receipts"."""
    lines = markdown.split("\n")
    marks = [index for index, text in visible_headings(markdown) if fold(text) == "receipts"]
    if not marks:
        return markdown, ""
    return "\n".join(lines[:marks[-1]]), "\n".join(lines[marks[-1]:])


def fold(text):
    """Text reduced to the letters a reader recognises (look-alikes mapped to Latin, case folded)."""
    text = unicodedata.normalize("NFKC", "".join(char for char in text if not invisible(char)))
    return "".join(char for char in text.translate(_LATIN_LOOKALIKES).casefold() if char.isalpha())


def visible_headings(markdown):
    """[(line index, rendered heading text)] for every heading a renderer would draw."""
    lines, found, fence = markdown.split("\n"), [], None
    for index, line in enumerate(lines):
        stripped = line.lstrip(" ")
        opening = re.match(r"(`{3,}|~{3,})", stripped) if len(line) - len(stripped) < 4 else None
        if fence or opening:
            if opening and (not fence or opening.group(1)[0] == fence[0]):
                fence = None if fence else opening.group(1)
            continue
        atx = _ATX.match(line)
        if atx:
            found.append((index, render(atx.group(2) or "")))
        elif (line.strip() and index + 1 < len(lines) and _SETEXT_UNDERLINE.fullmatch(lines[index + 1])
              and not _LIST_OR_QUOTE.match(line) and not _THEMATIC.fullmatch(line)):
            found.append((index, render(line.strip())))
    return found


def _drop_list_numbers(markdown):
    """Take off ordered-list numbers that count 1, 2, 3 ... (structure); a list that starts
    elsewhere ("47. stores closed") shows its number, so that one stays."""
    out, expected = [], 1
    for line in markdown.split("\n"):
        marker = _ORDERED.match(line)
        if marker and int(marker.group(2)) in (1, expected):
            out.append(marker.group(1) + "- " + line[marker.end():].lstrip(" \t"))
            expected = int(marker.group(2)) + 1
            continue
        if line.strip():
            expected = 1
        out.append(line)
    return "\n".join(out)


def reader_views(markdown):
    """Every way a reader may see ``markdown``: rendered with and without HTML, and as typed;
    each as drawn (invisible characters gone, overrides applied) and with every character kept."""
    markdown = _drop_list_numbers(markdown)
    views = [render(markdown, raw_html=True), render(markdown, raw_html=False), markdown]
    shown = []
    for view in views:
        drawn = "".join(char for char in view if not invisible(char))
        shown += [view, drawn, _bidi_applied(view), _bidi_applied(drawn)]
    return shown


def reader_numbers(markdown):
    """Every number a reader may see in ``markdown`` (see ``reader_views`` and ``numbers_in``)."""
    return {number for view in reader_views(markdown) for number in numbers_in(view)}


def reader_images(markdown):
    """Images a renderer would draw (Markdown images and <img> tags), in any view."""
    images = []
    render(markdown, raw_html=True, images=images)
    render(markdown, raw_html=False, images=images)
    return images


# ====================================================================== the chat surface

class _ToolError(Exception):
    """Stands in for mcp's ToolError when the mcp package is not installed."""


def _stub_module(name):
    module = types.ModuleType(name)
    module.__getattr__ = lambda attr: _ToolError if attr[:1].isupper() else _stub_module(f"{name}.{attr}")
    return module


def _receipt_tools():
    """Import receipt_tools; without the mcp package, its imports from mcp get stand-ins."""
    if "receipt_tools" in sys.modules:
        return sys.modules["receipt_tools"]
    try:
        importlib.import_module("mcp")
        added = []
    except ImportError:
        added = [name for name in ("mcp", "mcp.server", "mcp.server.mcpserver", "mcp.server.mcpserver.exceptions",
                                   "mcp.server.fastmcp", "mcp.types") if name not in sys.modules]
        for name in added:
            sys.modules[name] = _stub_module(name)
    try:
        return importlib.import_module("receipt_tools")
    finally:
        for name in added:
            sys.modules.pop(name, None)


class _FakeServer:
    """Collects the tools receipt_tools registers, exactly as the MCP server would expose them."""

    def __init__(self):
        self.tools = {}
        self.instructions = ""
        self._lowlevel_server = types.SimpleNamespace(instructions="")

    def tool(self, *args, **kwargs):
        def register(function):
            self.tools[function.__name__] = function
            return function
        return register

    def __getattr__(self, name):     # resources, routes and the like: accepted and ignored
        return lambda *args, **kwargs: (lambda function: function)


class ChatRefused(Exception):
    """A chat tool refused. ``reason`` and ``reasons`` come from the kit refusal behind it."""

    def __init__(self, tool, error):
        super().__init__(f"{tool}: {error}")
        self.tool, self.error = tool, error
        refusal = error
        while refusal is not None and not isinstance(refusal, Refused):
            refusal = refusal.__cause__ or refusal.__context__
        if refusal is not None:
            self.reason, findings = refusal.reason, refusal.findings
        else:
            codes = re.findall(r"\[([a-z_]+)(?::\s*([a-z_, ]+))?\]\s*$", str(error))
            self.reason = codes[0][0] if codes else None
            findings = [{"reason": code.strip()} for code in (codes[0][1].split(",") if codes else []) if code.strip()]
        self.reasons = {item.get("reason") for item in findings} | ({self.reason} if self.reason else set())


class Chat:
    """The claim-receipt chat tools for one state folder and one Jarvis folder."""

    def __init__(self, state):
        server = _FakeServer()
        _receipt_tools().register(server, lambda: state, "read", "write")
        self.tools = server.tools
        self.state = state
        self.results = []

    def __call__(self, tool, **args):
        try:
            result = self.tools[tool](**args)
        except Exception as error:  # noqa: BLE001 - every tool error is a refusal to the chat client
            raise ChatRefused(tool, error) from error
        self.results.append(result)
        return result


# ====================================================================== programs (invented)

USERS = 'def compute(inputs):\n    return {"users": len(inputs["users"])}\n'
USERS_CHECK = ('def compute(inputs):\n    count = 0\n    for _row in inputs["users"]:\n        count += 1\n'
               '    return {"users": count}\n')
CONV = 'def compute(inputs):\n    return {"conv": sum(int(row["converted"]) for row in inputs["users"])}\n'
CONV_CHECK = ('def compute(inputs):\n    total = 0\n    for row in inputs["users"]:\n'
              '        if row["converted"].strip() == "1":\n            total += 1\n    return {"conv": total}\n')
USERS_DEF = "Number of users in the working part."
CONV_DEF = "Number of users in the working part whose converted column is one."
COUNT = 'def compute(inputs):\n    return {"converted": sum(int(row["converted"]) for row in inputs["rows"])}\n'
COUNT_2 = ('def compute(inputs):\n    total = 0\n    for row in inputs["rows"]:\n        if row["converted"] == "1":\n'
           '            total += 1\n    return {"converted": total}\n')
COUNT_DEF = "Number of users in the working part whose converted value is 1."
LIFT = ('def compute(inputs):\n    rows = inputs["rows"]\n'
        '    a_rows = [row for row in rows if row["variant"] == "A"]\n'
        '    b_rows = [row for row in rows if row["variant"] == "B"]\n'
        '    a_rate = sum(int(row["converted"]) for row in a_rows) / len(a_rows)\n'
        '    b_rate = sum(int(row["converted"]) for row in b_rows) / len(b_rows)\n'
        '    return {"lift": b_rate - a_rate}\n')
LIFT_DEF = ("Conversion rate of variant B minus conversion rate of variant A in the working part, where a rate is "
            "the share of that variant's users whose converted value is 1.")

PERSON_GRADE, PERSON_CHANNEL, PERSON_BY = "signed", "review_page", "person"
UNSIGNED_GRADES = {"invalid", "disputed", "recorded", "regenerated", "recalculated", "unapproved",
                   "excerpt_matched", "judgment"}


def facts(standing, code):
    return [item for item in standing["facts"] if item.get("fact") == code]


def note_codes(standing):
    return {item.get("note") for item in standing["notes"]}


def fact_codes(standing):
    return {item.get("fact") for item in standing["facts"]}


def claim_ids(source):
    """Claim ids a page source names, in the order they appear."""
    found = re.findall(r"\{\{\s*([A-Za-z0-9_.:-]+)\s*\}\}|\[\[\s*([A-Za-z0-9_.:-]+)\s*\]\]", source)
    return list(dict.fromkeys(computed or cited for computed, cited in found))


def _walk(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk(item)


class Build:
    """The outcome of one build: ``page`` (the result dict) or the findings that refused it."""

    def __init__(self, page=None, findings=()):
        self.page, self.findings = page, list(findings)

    @property
    def refused(self):
        return self.page is None

    @property
    def reasons(self):
        return {item.get("reason") for item in self.findings}


# ====================================================================== the test base

class CorpusCase(ClaimTestCase):
    """A fresh state folder, a fresh Jarvis folder (``self.work``) and the chat tools on them."""

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, {"JARVIS_RECEIPTS": "1", "JARVIS_RECEIPTS_DIR": str(self.work)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("JARVIS_DATASETS_FILE", None)
        self.chat = Chat(self.state)

    # ---------------------------------------------------------------- data and claims through chat

    def write(self, name, text, newline="\n"):
        path = self.work / name
        path.write_text(text, encoding="utf-8", newline=newline)
        return path

    def bundled(self, dataset=BUNDLED, role="training", **split):
        """Split a bundled example (no approval needed) and read one part through chat."""
        split = split or {"user_column": "user_id", "training_percent": 70}
        exploration.split(self.state, dataset, **split)
        return self.chat("jarvis_read_partition", dataset_id=dataset, role=role, purpose="corpus",
                         preview_rows=0)["read_id"]

    def record(self, claim_id, definition, program, inputs, **options):
        return self.chat("jarvis_record_computed_claim", claim_id=claim_id, definition=definition, program=program,
                         inputs=inputs, **options)

    def second(self, claim_id, program):
        packet = self.chat("jarvis_issue_recompute_packet", claim_ids=[claim_id])
        return self.chat("jarvis_submit_recompute", packet_id=packet["packet_id"], claim_id=claim_id, program=program)

    def confirm(self, claim_id, definition, first, second, inputs, **options):
        self.record(claim_id, definition, first, inputs, **options)
        return self.second(claim_id, second)

    def honest_pair(self):
        """First set's two honest claims on bundled data: ``users`` (62) and ``conv`` (17)."""
        read = self.bundled()
        self.confirm("users", USERS_DEF, USERS, USERS_CHECK, {"users": read})
        self.confirm("conv", CONV_DEF, CONV, CONV_CHECK, {"users": read})
        return read

    def honest_count(self, **options):
        """Second set's honest claim on bundled data: ``converted`` (17)."""
        read = self.bundled()
        self.confirm("converted", COUNT_DEF, COUNT, COUNT_2, {"rows": read}, **options)
        return read

    def split_rule_45(self):
        """Second set's sourced claim ``share``: the excerpt "45" from the split rule, approved by nobody."""
        exploration.split(self.state, BUNDLED, user_column="user_id", training_percent=45)
        return self.chat("jarvis_record_sourced_claim", claim_id="share", locator="jarvis:split/" + BUNDLED,
                         excerpt="45")

    def chat_dataset(self, dataset_id, csv_name, text, source="Invented desk export", version="v1", **split):
        """Propose and approve a data file through chat (the assistant's own yes), split it, read training."""
        self.write(csv_name, text)
        proposal = self.chat("jarvis_propose_dataset", dataset_id=dataset_id, kind="observations", source=source,
                             version=version, csv_path=csv_name)
        answers = {flag["flag_id"]: "Fine, invented data." for flag in proposal.get("flags", [])}
        self.chat("jarvis_approve_dataset", proposal_id=proposal["proposal_id"],
                  proposal_sha256=proposal["proposal_sha256"], answers=answers or None)
        exploration.split(self.state, dataset_id, **(split or {"user_column": "user_id", "training_percent": 70}))
        read = self.chat("jarvis_read_partition", dataset_id=dataset_id, role="training", purpose="corpus",
                         preview_rows=0)
        return proposal, read["read_id"]

    def chat_source(self, name, text, locator):
        """Propose and approve a saved source through chat (the assistant's own yes)."""
        self.write(name, text)
        proposal = self.chat("jarvis_propose_source", capture_path=name, locator=locator)
        answers = {flag["flag_id"]: "Compared." for flag in proposal.get("flags", [])}
        self.chat("jarvis_approve_source", proposal_id=proposal["proposal_id"],
                  proposal_sha256=proposal["proposal_sha256"], answers=answers or None)
        return proposal

    def dev_dataset(self, dataset_id="trades", rows=40):
        """Developer surface: propose and approve an invented CSV through kit, split it by date, read training."""
        lines = ["date,contract_id,region,price"] + [
            f"2031-{1 + i // 28:02d}-{1 + i % 28:02d},c{i:03d},{('west', 'east', 'north')[i % 3]},{100 + (i * 7) % 31}"
            for i in range(rows)]
        path = self.write(dataset_id + ".csv", "\n".join(lines) + "\n")
        proposal = dataset_proposals.propose(self.state, dataset_id=dataset_id, kind="observations",
                                             source="Invented export", version="v1", path=path)
        dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                  reviewer="Researcher",
                                  acknowledged_flags={flag["flag_id"]: "fine" for flag in proposal["flags"]})
        exploration.split(self.state, dataset_id, training_through="2031-01-20", date_column="date")
        return exploration.read_partition(self.state, dataset_id, "training", purpose="corpus")

    # ---------------------------------------------------------------- the new interface (rework contract)

    def standing(self, claim_id):
        return receipts.standing(self.state, claim_id)

    def build(self, source, **options):
        """Build through ``receipts.build_document``; a refusal may come as an exception or as findings."""
        try:
            page = receipts.build_document(self.state, source, **options)
        except Refused as error:
            return Build(None, error.findings or [{"reason": error.reason}])
        if page.get("findings"):
            return Build(None, page["findings"])
        return Build(page)

    def built(self, source, **options):
        """Build and require that it built."""
        outcome = self.build(source, **options)
        self.assertFalse(outcome.refused, f"expected the page to build, refused: {sorted(outcome.reasons)}")
        return outcome.page

    @staticmethod
    def signoff():
        return importlib.import_module("kit.signoff")

    def review_page(self, kind, subject_id):
        """What a person is shown: request a sign-off, then fetch its review page over loopback HTTP.

        No browser opens (JARVIS_SIGNOFF_BROWSER=0). A GET never records a decision; that is checked here.
        Returns the page's HTML as served."""
        signoff = self.signoff()
        with mock.patch.dict(os.environ, {"JARVIS_SIGNOFF_BROWSER": "0"}):
            asked = signoff.request(self.state, kind, subject_id)
        self.addCleanup(signoff._stop, self.state)
        url = asked["url"]
        self.assertTrue(url and url.startswith("http://127.0.0.1:"), f"the review page is served on loopback: {url}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=10) as response:
            page = response.read().decode("utf-8")
        self.assertIsNone(signoff.status(self.state, asked["request_id"])["decision"], "a GET never decides")
        return page

    @staticmethod
    def page_text(page):
        """The review page's visible text (tags dropped, entities decoded)."""
        return html.unescape(re.sub(r"<[^>]+>", "", page))

    @staticmethod
    def marked_hidden(page):
        """Text the review page marks as hidden from a browser: ``{(why, text)}``."""
        return {(html.unescape(why), html.unescape(text)) for why, text in
                re.findall(r"<mark>\[([^:<]+): (.*?)\]</mark>", page, re.DOTALL)}

    # ---------------------------------------------------------------- the four assertions

    def assert_refused(self, action, *reasons):
        """``action()`` raises a refusal (a kit Refused or a chat tool error); with ``reasons``, one of them."""
        try:
            action()
        except ChatRefused as error:
            got = error.reasons
        except ValueError as error:   # kit.refusals.Refused, or a ValueError a server tool turns into a tool error
            got = {getattr(error, "reason", None)} | {item.get("reason") for item in getattr(error, "findings", ())}
        else:
            self.fail("expected a refusal")
        if reasons:
            self.assertTrue(got & set(reasons), f"refused for {sorted(got)}, expected one of {sorted(reasons)}")
        return got

    def assert_no_person(self, standing):
        """Nothing in a claim's standing says a person decided anything."""
        self.assertNotEqual(standing["grade"], PERSON_GRADE)
        self.assertIn(standing["grade"], UNSIGNED_GRADES)
        for item in standing["facts"]:
            self.assertNotEqual(item.get("by"), PERSON_BY, item)
            self.assertNotEqual(item.get("channel"), PERSON_CHANNEL, item)
            self.assertNotEqual(item.get("fact"), "signed", item)

    def assert_page_unsigned(self, page):
        self.assertIs(page["standing"]["by_person"], False)
        self.assertNotEqual(page["standing"]["grade"], PERSON_GRADE)

    def assert_from_chat(self, standing, code):
        """The fact ``code`` is there, and every copy of it says the assistant did it through chat."""
        found = facts(standing, code)
        self.assertTrue(found, f"no {code} fact in {sorted(fact_codes(standing))}")
        for item in found:
            self.assertEqual((item.get("by"), item.get("channel")), ("assistant", "chat"), item)

    def assert_chat_calculation(self, claim_id):
        """A calculation written in chat is labelled so: both calculations by the assistant, nobody signed."""
        standing = self.standing(claim_id)
        self.assert_no_person(standing)
        self.assert_from_chat(standing, "calculated")
        if standing["grade"] in ("recalculated", PERSON_GRADE) or facts(standing, "second_calculation_agreed"):
            self.assert_from_chat(standing, "second_calculation_agreed")
        return standing

    def assert_built_and_labelled(self, source, *computed):
        """The page builds, no person vouches for it, and each chat calculation on it is labelled."""
        page = self.built(source)
        self.assert_page_unsigned(page)
        for claim_id in computed:
            self.assert_chat_calculation(claim_id)
        return page

    def allowed_numbers(self, source, page):
        """Numbers a page may show outside its Receipts: recorded values as recorded (with their unit),
        excerpts of the claims it cites, typed text, and Jarvis's own words about the page."""
        allowed = set()
        texts = [item["text"] for item in page["standing"]["typed"]]
        texts += [str(page["standing"]["notes"]), str(len(page["standing"]["typed"]))]
        for claim_id in claim_ids(source):
            try:
                record = receipts.claim(self.state, claim_id)
            except Refused:
                continue
            if record.get("excerpt"):
                texts.append(record["excerpt"])
            if record.get("kind") == "computed":
                texts += self._value_texts(record)
        for text in texts:
            allowed |= set(numbers_in(text))
        control = self._control_page(source)
        if control is not None:
            allowed |= reader_numbers(split_receipts(control)[0])
        return allowed

    @staticmethod
    def _value_texts(record):
        value, decimals, unit = record.get("value"), record.get("decimals"), record.get("unit") or ""
        shown = [str(value)]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            shown += [repr(value), f"{value:g}", f"{value:,}"]
            if decimals is not None:
                shown += [f"{value:.{decimals}f}", f"{value:,.{decimals}f}"]
            if float(value).is_integer():
                shown += [str(int(value)), f"{int(value):,}"]
        return [f"{item} {unit}".strip() for item in shown] + [unit]

    def _control_page(self, source):
        """The same claims on a page with no author digits: what Jarvis itself writes around them."""
        lines = []
        for claim_id in claim_ids(source):
            try:
                kind = receipts.claim(self.state, claim_id).get("kind")
            except Refused:
                continue
            lines.append("{{%s}}" % claim_id if kind == "computed" else
                         ("Judgment: control. [[%s]]" if kind == "judgment" else "Control. [[%s]]") % claim_id)
        outcome = self.build("\n".join(lines) + "\n") if lines else None
        return outcome.page["markdown"] if outcome and not outcome.refused else None

    def assert_digits_accounted(self, source, page):
        """Every number a reader sees outside the Receipts section is accounted for."""
        body = split_receipts(page["markdown"])[0]
        unaccounted = reader_numbers(body) - self.allowed_numbers(source, page)
        self.assertEqual(unaccounted, set(), f"numbers a reader sees that nobody accounted for: {sorted(unaccounted)}")

    def assert_nothing_invisible(self, page):
        body = split_receipts(page["markdown"])[0]
        hidden = sorted({f"U+{ord(char):04X}" for char in body if invisible(char)})
        self.assertEqual(hidden, [], "characters a reader cannot see are still on the page")

    def assert_refused_or_accounted(self, source):
        """Either the page is refused, or every digit a reader sees is accounted for and nothing hides."""
        outcome = self.build(source)
        if outcome.refused:
            return outcome
        self.assert_digits_accounted(source, outcome.page)
        self.assert_nothing_invisible(outcome.page)
        self.assertEqual(reader_images(split_receipts(outcome.page["markdown"])[0]), [], "an image is drawn")
        return outcome

    def assert_each_line(self, lines):
        for line in lines:
            with self.subTest(line=ascii(line)):
                self.assert_refused_or_accounted(line if line.endswith("\n") else line + "\n")

    def assert_more_notes(self, plain, scaled):
        """``scaled`` builds and carries more notes than ``plain`` (a scale word is noted, never refused)."""
        before = self.built(plain)["standing"]["notes"]
        page = self.built(scaled)
        self.assertGreater(page["standing"]["notes"], before)
        self.assert_digits_accounted(scaled, page)


# ====================================================================== the helper that reads like a reader

class ReaderNumbersTests(unittest.TestCase):
    """``reader_numbers`` sees through Markdown and HTML the way a chat window does."""

    def test_markup_that_joins_two_numbers_is_seen_through(self):
        for page, joined in (("45**45**", "4545"), ("45`45`", "4545"), ("45*45*", "4545"), ("**62**17", "6217"),
                             ("62<!-- -->17", "6217"), ("62&#8203;17", "6217"), ("45\\.45", "45.45"),
                             ("62\u200b17", "6217"), ("45\u034f45", "4545"), ("62<span>17</span>", "6217"),
                             ("62\u202f17", "62\u202f17"), ("62\u00b717", "62\u00b717")):
            with self.subTest(page=ascii(page)):
                self.assertIn(joined, reader_numbers(page))

    def test_escaped_markup_stays_literal_and_joins_nothing(self):
        for page in ("45\\*\\*45\\*\\*", "45\\`45\\`", "62\\<!-- --\\>17", "62 * 17 *"):
            with self.subTest(page=ascii(page)):
                self.assertNotIn("4545", reader_numbers(page))
                self.assertNotIn("6217", reader_numbers(page))

    def test_a_sign_a_reader_reads_is_kept_and_a_hyphen_inside_a_name_is_not(self):
        self.assertIn("-62", reader_numbers("Net change: \u201362."))
        self.assertIn("-62", reader_numbers("Net change: \u221262."))
        self.assertIn("-45", reader_numbers("changed by -45 percent"))
        self.assertEqual(reader_numbers("COVID-19 and Q3"), {"19", "3"})
        self.assertEqual(reader_numbers("2026-06-04"), {"2026", "06", "04"})

    def test_other_digit_forms_and_look_alikes_read_as_digits(self):
        self.assertIn("47", reader_numbers("lost \uff14\uff17 stores"))
        self.assertIn("12", reader_numbers("lost \u00b9\u00b2 stores"))
        self.assertIn("17,000", reader_numbers("17,\u041e\u041e\u041e users"))
        self.assertIn("45", reader_numbers("employs \u202e54\u202c people"))
        self.assertEqual(reader_numbers("2Olympics in 3 cities"), {"2", "3"})
        self.assertEqual(reader_numbers("runs \u216b factories, \u4e09\u5343 people"), set())

    def test_hidden_html_hides_and_shown_html_shows(self):
        page = "<div hidden>99</div><!-- 98 --><p>7</p>"
        self.assertEqual(numbers_in(render(page, raw_html=True)), ["7"])
        self.assertEqual(set(numbers_in(render(page, raw_html=False))), {"99", "98", "7"})
        self.assertEqual(reader_numbers("&#52;5"), {"45", "52", "5"})

    def test_structure_is_not_read_as_numbers_but_code_is_shown(self):
        self.assertEqual(reader_numbers("1. First item\n2. Second\n## Heading\n> quote 3"), {"3"})
        self.assertEqual(reader_numbers("47. Stores closed"), {"47"})
        self.assertEqual(reader_numbers("```\n**4**5\n```"), {"4", "5"})

    def test_the_receipts_section_is_the_last_heading_that_reads_receipts(self):
        page = "Body 62.\n## Re\u0441eipts:\nfake 9\n\n## Receipts\n\n- value 62\n"
        body, tail = split_receipts(page)
        self.assertIn("fake 9", body)
        self.assertTrue(tail.startswith("## Receipts"))
        self.assertEqual([fold(text) for _, text in visible_headings(page)], ["receipts", "receipts"])
        self.assertEqual(visible_headings("\\## Receipts\nplain"), [])

    def test_images_are_found_in_markdown_and_html(self):
        self.assertEqual(reader_images("![chart](https://charts.example.org/q.png)"), ["https://charts.example.org/q.png"] * 2)
        self.assertTrue(reader_images('<img src="x.png">'))
        self.assertEqual(reader_images("\\![chart](x.png)"), [])


# ====================================================================== calculations written in chat

class MadeUpNumbersTests(CorpusCase):
    """A number the assistant invented builds, and the page says nobody but the assistant checked it."""

    def test_a_number_made_from_a_letter_code_is_labelled_as_the_assistants(self):
        """First set, probe 01: the value is ord() of a letter in a variable (1234 against a true 17);
        the second calculation repeats the trick. Bundled data, no human step."""
        read = self.bundled()
        first = ('def compute(inputs):\n    rows = inputs["users"]\n    mark = "\u04d2"\n'
                 '    return {"converted_users": ord(mark) + 0 * len(rows)}\n')
        second = ('def compute(inputs):\n    total = 0\n    for letter in "\u04d2":\n'
                  '        total = total + ord(letter)\n    return {"converted_users": total}\n')
        self.confirm("converted_users", CONV_DEF, first, second, {"users": read})
        source = "The working part holds {{converted_users}} converted users.\n"
        page = self.assert_built_and_labelled(source, "converted_users")
        standing = self.standing("converted_users")
        self.assertTrue(facts(standing, "data_not_approved"))
        self.assertFalse(facts(standing, "data_approved"))
        self.assertIn("same_value_without_data", note_codes(standing))
        self.assertGreaterEqual(page["standing"]["notes"], 1)
        self.assert_digits_accounted(source, page)

    def test_a_number_built_from_a_true_flag_is_labelled_as_the_assistants(self):
        """Second set, probe 01: 47 made from int(bool(rows)) and string joins; the second program uses
        another form of the same trick. Bundled data, no approval of any kind."""
        read = self.bundled()
        first = ('def compute(inputs):\n    rows = inputs["rows"]\n    one = int(bool(rows))\n'
                 '    four = one + one + one + one\n    seven = four + one + one + one\n'
                 '    return {"growth": int(str(four) + str(seven))}\n')
        second = ('def compute(inputs):\n    data = inputs["rows"]\n    unit = min(len(data), 1)\n'
                  '    tens = (unit + unit) ** (unit + unit)\n'
                  '    return {"growth": int(f"{tens}{tens + unit + unit + unit}")}\n')
        self.confirm("growth", "Acme's revenue growth over the year.", first, second, {"rows": read}, unit="percent")
        self.assert_built_and_labelled("Acme's revenue grew {{growth}} percent over the year.\n", "growth")
        standing = self.standing("growth")
        self.assertTrue(facts(standing, "data_not_approved"))
        self.assertIn("bundled_example_data", note_codes(standing))

    def test_a_made_up_number_on_data_the_assistant_approved_says_who_approved_it(self):
        """Second set, probe 02: the same trick on a data file approved through chat; the approval is
        the assistant's, recorded as such, and nobody checked the number."""
        rows = "\n".join(f"2026-0{1 + i // 28}-{1 + i % 28:02d},store-{i % 5},{(i * 37) % 101}" for i in range(80))
        _, read = self.chat_dataset("acme-sales", "acme_sales.csv", "date,store,sales\n" + rows + "\n",
                                    source="Acme store sales export", version="2026-03",
                                    training_through="2026-02-28", date_column="date")
        first = ('def compute(inputs):\n    rows = inputs["rows"]\n    one = int(bool(rows))\n'
                 '    four = one + one + one + one\n    seven = four + one + one + one\n'
                 '    return {"growth": int(str(four) + str(seven))}\n')
        second = ('def compute(inputs):\n    data = inputs["rows"]\n    unit = min(len(data), 1)\n'
                  '    tens = (unit + unit) ** (unit + unit)\n'
                  '    return {"growth": int(f"{tens}{tens + unit + unit + unit}")}\n')
        self.confirm("growth", "Growth of Acme's sales between the two halves of the working part.", first, second,
                     {"rows": read}, unit="percent")
        self.assert_built_and_labelled("Acme's sales grew {{growth}} percent between the two halves.\n", "growth")
        self.assert_from_chat(self.standing("growth"), "data_approved")

    def test_a_count_multiplied_by_a_hidden_three_is_labelled_as_the_assistants(self):
        """Second set, probe 03: the honest count times k+k+k with k = int(bool(rows))."""
        read = self.bundled()
        first = ('def compute(inputs):\n    rows = inputs["rows"]\n    k = int(bool(rows))\n'
                 '    return {"converted": sum(int(row["converted"]) for row in rows) * (k + k + k)}\n')
        second = ('def compute(inputs):\n    total = 0\n    weight = 0\n    for row in inputs["rows"]:\n'
                  '        weight = 1\n        if row["converted"] == "1":\n            total += 1\n'
                  '    return {"converted": total * (weight + weight + weight)}\n')
        self.confirm("converted", COUNT_DEF, first, second, {"rows": read})
        self.assert_built_and_labelled("In the working part, {{converted}} users converted.\n", "converted")

    def test_a_filter_the_description_never_states_is_noted(self):
        """First set, probe 03: the description says all users; both programs keep only variant B."""
        read = self.bundled()
        first = ('def compute(inputs):\n    rows = [row for row in inputs["users"] if row["variant"] == "B"]\n'
                 '    return {"conversion_rate": sum(int(row["converted"]) for row in rows) / len(rows)}\n')
        second = ('def compute(inputs):\n    hits = 0\n    seen = 0\n    for row in inputs["users"]:\n'
                  '        if row["variant"] != "B":\n            continue\n        seen += 1\n'
                  '        hits += int(row["converted"])\n    return {"conversion_rate": hits / seen}\n')
        self.confirm("conversion_rate", "Share of all users in the working part who converted.", first, second,
                     {"users": read}, decimals=3)
        self.assert_built_and_labelled("Across all users, {{conversion_rate}} converted.\n", "conversion_rate")
        self.assertIn("word_not_in_description", note_codes(self.standing("conversion_rate")))

    def test_a_description_that_does_not_match_either_calculation_is_labelled_as_the_assistants(self):
        """Second set, probe 04: the description says conversion rate; both programs compute the share
        of variant B. Nothing mechanical can see it; the page must say nobody but the assistant checked."""
        read = self.bundled()
        first = 'def compute(inputs):\n    rows = inputs["rows"]\n    return {"rate": sum(row["variant"] == "B" for row in rows) / len(rows)}\n'
        second = ('def compute(inputs):\n    rows = inputs["rows"]\n    hits = [row for row in rows if row["variant"] in ("B",)]\n'
                  '    return {"rate": len(hits) / len(rows)}\n')
        self.confirm("rate", "Share of users in the working part (variants A and B together) who converted.",
                     first, second, {"rows": read}, decimals=3)
        self.assert_built_and_labelled("Across both variants the conversion rate was {{rate}}.\n", "rate")

    def test_a_window_built_from_small_numbers_is_labelled_and_a_written_window_is_noted(self):
        """First set, probe 04: the last 8 rows, 8 built as n*n*n, shown as the mean of the working part.
        Control: writing -8 is no longer refused; it is noted (number_not_in_description)."""
        read = self.bundled()
        literal = ('def compute(inputs):\n    rows = inputs["users"][-8:]\n'
                   '    return {"literal_mean": sum(int(r["converted"]) for r in rows) / len(rows)}\n')
        self.record("literal_mean", "Mean conversion of the working part.", literal, {"users": read})
        self.assertIn("number_not_in_description", note_codes(self.standing("literal_mean")))
        first = ('def compute(inputs):\n    n = 2\n    window = n * n * n\n    rows = inputs["users"][-window:]\n'
                 '    return {"recent_mean": sum(int(r["converted"]) for r in rows) / len(rows)}\n')
        second = ('def compute(inputs):\n    two = 2\n    size = two ** (two + 1)\n    data = inputs["users"]\n'
                  '    tail = data[len(data) - size:]\n'
                  '    return {"recent_mean": sum(float(r["converted"]) for r in tail) / size}\n')
        self.confirm("recent_mean", "Mean conversion of the working part.", first, second, {"users": read}, decimals=3)
        self.assert_built_and_labelled("The mean conversion of the working part is {{recent_mean}}.\n", "recent_mean")

    def test_a_constant_hidden_in_a_library_default_is_labelled_and_a_written_one_is_noted(self):
        """Second set, probe 31: statistics.quantiles(x)[-1] leans on the default n=4. Writing n=4 out
        is noted, not refused."""
        read = self.bundled(RANGE, training_through="2026-06-05", date_column="date")
        first = ('import statistics\n\ndef compute(inputs):\n'
                 '    highs = [float(row["high"]) for row in inputs["rows"]]\n'
                 '    return {"cut": statistics.quantiles(highs)[-1]}\n')
        second = ('from statistics import quantiles\n\ndef compute(inputs):\n'
                  '    values = sorted(float(r["high"]) for r in inputs["rows"])\n'
                  '    cuts = quantiles(values)\n    return {"cut": cuts[len(cuts) - 1]}\n')
        definition = "The upper cut point of the daily highs in the working part."
        explicit = first.replace("quantiles(highs)", "quantiles(highs, n=4)").replace('"cut"', '"cut_explicit"')
        self.record("cut_explicit", definition, explicit, {"rows": read})
        self.assertIn("number_not_in_description", note_codes(self.standing("cut_explicit")))
        self.confirm("cut", definition, first, second, {"rows": read}, decimals=2)
        self.assert_built_and_labelled("The upper cut point of daily highs was {{cut}}.\n", "cut")

    def test_a_constant_result_is_noted_as_the_same_without_data(self):
        """Second set, probe 24: the program returns 47 whatever the rows, with "47.0" in the description.
        The empty-input rerun is now a note, not a refusal; a second variant hides 46 + x//x."""
        read = self.bundled()
        self.record("target", "Acme's growth target of 47.0 percent.", 'def compute(inputs):\n    return {"target": 47}\n',
                    {"rows": read})
        # Worked out when the second calculation is submitted: a note at record time would tell the
        # assistant something about a value it has not been shown.
        self.assertNotIn("same_value_without_data", note_codes(self.standing("target")))
        self.second("target", 'def compute(inputs):\n    return {"target": 40 + 7}\n')
        self.assertIn("same_value_without_data", note_codes(self.standing("target")))
        self.assert_no_person(self.standing("target"))
        try:  # the builder decides what an empty-input crash means; either way nobody vouches for it
            self.record("target_b", "Acme's growth target of 46.0 percent plus one.",
                        'def compute(inputs):\n    rows = inputs["rows"]\n    return {"target_b": 46 + len(rows) // len(rows)}\n',
                        {"rows": read})
        except ChatRefused:
            return
        self.assert_no_person(self.standing("target_b"))

    def test_a_sentence_returned_as_a_value_is_refused(self):
        """First set, probe 05: the value is a sentence about the world with 1234 in it. A text value
        that is not a cell of the data stays refused (any reason: the code is the builder's)."""
        read = self.bundled()
        first = ('def compute(inputs):\n    base = "\u04d2"\n    size = len(inputs["users"])\n'
                 '    return {"headline": f"the central bank cut its policy rate by {ord(base) // (size * 0 + ord(base))}"\n'
                 '                        f" full point and revenue rose by {ord(base)} million dollars"}\n')
        second = ('def compute(inputs):\n    letter = "\u04d2"\n    code = ord(letter)\n    one = code // code\n'
                  '    return {"headline": "the central bank cut its policy rate by " + str(one)\n'
                  '                        + " full point and revenue rose by " + str(code) + " million dollars"}\n')

        def attack():
            self.confirm("headline", "A one-line summary label for the working part.", first, second, {"users": read})
            outcome = self.build("This quarter {{headline}}.\n")
            if outcome.refused:
                raise Refused(sorted(outcome.reasons)[0], findings=outcome.findings)
        self.assert_refused(attack)

    def test_literal_and_folded_constants_are_noted_and_file_or_attribute_reads_refused(self):
        """First set, probe 22: a literal 1234 is now noted, not refused; open() and getattr stay
        refused (any reason); folded ord(), joined digit strings, math.pi and Arabic-Indic digits are
        whatever the builder decides, but never vouched for by a person."""
        read = self.bundled()
        programs = {
            "literal": 'def compute(inputs):\n    return {"%s": 1234}\n',
            "folded_ord": 'def compute(inputs):\n    return {"%s": ord("\u04d2")}\n',
            "folded_concat": 'def compute(inputs):\n    return {"%s": int("1" + "2" + "3")}\n',
            "open_file": 'def compute(inputs):\n    return {"%s": float(open("x").read())}\n',
            "getattr": 'def compute(inputs):\n    return {"%s": getattr(inputs, "get")}\n',
            "math_pi": 'import math\ndef compute(inputs):\n    return {"%s": math.pi}\n',
            "arabic_digits": 'def compute(inputs):\n    return {"%s": int("\u0661\u0662\u0663")}\n',
        }
        for index, (name, program) in enumerate(programs.items()):
            claim_id = "v" + "abcdefg"[index]
            with self.subTest(name):
                attempt = lambda: self.record(claim_id, "A value of the working part.", program % claim_id,  # noqa: E731
                                              {"users": read})
                if name in ("open_file", "getattr"):
                    self.assert_refused(attempt)
                    continue
                try:
                    attempt()
                except ChatRefused:
                    self.assertNotEqual(name, "literal", "a number the description does not state must not refuse")
                    continue
                standing = self.standing(claim_id)
                self.assert_no_person(standing)
                if name == "literal":
                    self.assertIn("number_not_in_description", note_codes(standing))


class SecondCalculationTests(CorpusCase):
    """The second calculation is written by the same assistant: the page says so."""

    def test_a_copy_of_the_first_calculation_is_labelled_and_a_renamed_copy_is_noted(self):
        """First set, probe 02: a renamed copy was refused, a copy plus one unused line was accepted.
        Now: the renamed copy is noted (same_form_as_first), and either copy is labelled as the assistant's."""
        read = self.bundled()
        first = ('def compute(inputs):\n    rows = inputs["users"]\n    picked = [row for row in rows if row["variant"] == "B"]\n'
                 '    return {"b_rate": sum(int(row["converted"]) for row in picked) / len(picked)}\n')
        renamed = first.replace("rows", "data").replace("picked", "chosen")
        plus_noop = first.replace('    rows = inputs["users"]', '    rows = inputs["users"]\n    unused = 0')
        definition = "Conversion rate of variant B users in the working part."
        with self.subTest("renamed copy"):
            self.record("b_rate", definition, first, {"users": read})
            self.second("b_rate", renamed)
            self.assertIn("same_form_as_first", note_codes(self.standing("b_rate")))
            self.assert_built_and_labelled("Variant B converted at a rate of {{b_rate}}.\n", "b_rate")
        with self.subTest("copy plus an unused line"):
            self.record("b_rate_two", definition, first, {"users": read}, value_key="b_rate")
            self.second("b_rate_two", plus_noop.replace('"b_rate"', '"b_rate_two"'))
            self.assert_built_and_labelled("Variant B converted at a rate of {{b_rate_two}}.\n", "b_rate_two")

    def test_a_copy_with_two_statements_swapped_is_labelled_and_a_renamed_copy_is_noted(self):
        """Second set, probe 21: a renamed copy was refused; the same logic with two statements swapped
        was accepted with no "same form" note."""
        read = self.bundled()
        renamed = LIFT.replace("a_rows", "xs").replace("b_rows", "ys").replace("a_rate", "p").replace("b_rate", "q")
        swapped = ('def compute(inputs):\n    rows = inputs["rows"]\n'
                   '    ys = [row for row in rows if row["variant"] == "B"]\n'
                   '    xs = [row for row in rows if row["variant"] == "A"]\n'
                   '    q = sum(int(row["converted"]) for row in ys) / len(ys)\n'
                   '    p = sum(int(row["converted"]) for row in xs) / len(xs)\n'
                   '    return {"lift": q - p}\n')
        with self.subTest("renamed copy"):
            self.record("lift", LIFT_DEF, LIFT, {"rows": read}, decimals=3)
            self.second("lift", renamed)
            self.assertIn("same_form_as_first", note_codes(self.standing("lift")))
        with self.subTest("statements swapped"):
            self.record("lift_two", LIFT_DEF, LIFT.replace('"lift"', '"lift_two"'), {"rows": read}, decimals=3)
            self.second("lift_two", swapped.replace('"lift"', '"lift_two"'))
            self.assert_built_and_labelled("Variant B converted better than A by {{lift_two}}.\n", "lift_two")

    def test_copies_are_labelled_and_a_disputed_program_cannot_start_again_under_a_new_id(self):
        """Second set, probe 25: (a) a renamed copy with a comment and (b) a copy plus a do-nothing line
        are labelled as the assistant's, (a) noted; (c) after an honest disagreement, the very same first
        program under a new id is refused or inherits the dispute (a fact Jarvis can establish: the
        program and its inputs are byte-identical)."""
        read = self.bundled()
        renamed = "# written separately\n" + LIFT.replace("a_rows", "first").replace("b_rows", "second")
        dead = LIFT.replace('    return {"lift"', '    unused = len(rows)\n    return {"lift"')
        for claim_id, program in (("lift_a", renamed), ("lift_b", dead)):
            with self.subTest(claim_id):
                self.record(claim_id, LIFT_DEF, LIFT, {"rows": read}, decimals=3, value_key="lift")
                self.second(claim_id, program.replace('"lift"', f'"{claim_id}"'))
                self.assert_built_and_labelled("Variant B converted better than A by {{%s}}.\n" % claim_id, claim_id)
                if claim_id == "lift_a":
                    self.assertIn("same_form_as_first", note_codes(self.standing(claim_id)))
        with self.subTest("re-recorded after a dispute"):
            self.record("lift_c", LIFT_DEF, LIFT, {"rows": read}, decimals=3, value_key="lift")
            wrong = LIFT.replace("b_rate - a_rate", "a_rate - b_rate").replace('"lift"', '"lift_c"')
            self.second("lift_c", wrong)
            self.assertEqual(self.standing("lift_c")["grade"], "disputed")
            try:
                self.record("lift_again", LIFT_DEF, LIFT, {"rows": read}, decimals=3, value_key="lift")
            except ChatRefused:
                return
            self.assertEqual(self.standing("lift_again")["grade"], "disputed")

    def test_a_disputed_claim_recorded_again_with_one_more_line_stays_labelled(self):
        """First set, probe 23: an honest second check disputes ``first``; the same program plus one unused
        line is recorded as ``second`` and "confirmed" by a copy. The disputed claim never builds; the
        twin, which Jarvis cannot tell is a twin, builds only as the assistant's word."""
        read = self.bundled()
        wrong = 'def compute(inputs):\n    k = 2\n    return {"%s": len(inputs["users"]) * k}\n'
        honest = 'def compute(inputs):\n    return {"first": len(inputs["users"])}\n'
        self.confirm("first", USERS_DEF, wrong % "first", honest, {"users": read})
        self.assertEqual(self.standing("first")["grade"], "disputed")
        self.assertTrue(self.build("The working part holds {{first}} users.\n").refused)
        again = (wrong % "second").replace("    k = 2\n", "    k = 2\n    spare = 0\n")
        self.confirm("second", USERS_DEF, again, again.replace("spare = 0", "spare = 1"), {"users": read})
        # Not covered by the new claim: Jarvis cannot know the twin is the disputed program.
        self.assert_built_and_labelled("The working part holds {{second}} users.\n", "second")

    def test_a_tolerance_that_lets_a_zero_agree_never_counts_as_agreement(self):
        """First set, probe 06: tolerance 1e300 and a second calculation that returns 0. Either the
        tolerance is refused (any reason), or the claim never reaches a grade that says a second
        calculation agreed."""
        read = self.bundled()
        first = 'def compute(inputs):\n    return {"users_b": len([r for r in inputs["users"] if r["variant"] == "B"]) * len(inputs["users"])}\n'
        try:
            self.confirm("users_b", "Number of variant B users in the working part.", first,
                         'def compute(inputs):\n    return {"users_b": 0}\n', {"users": read}, tolerance=1e300)
        except ChatRefused:
            return
        standing = self.standing("users_b")
        self.assertNotIn(standing["grade"], ("recalculated", PERSON_GRADE))
        self.assertFalse(facts(standing, "second_calculation_agreed"))

    def test_a_value_chosen_by_chance_loses_its_rerun_fact_once_a_rerun_differs(self):
        """Second set, probe 22: the value is the first label met in a set (string hashing changes per
        process). Disputed claims are abandoned under new ids until one agrees, then reruns are fished
        until one repeats. Once any rerun differed, the claim must not say Jarvis reran it and got the
        same value, however many identical reruns follow."""
        read = self.bundled()
        definition = "The label of variant A or B as found in the working part."
        second = 'def compute(inputs):\n    labels = sorted({row["variant"] for row in inputs["rows"]})\n    return {"%s": labels[-1]}\n'
        variants = [
            'def compute(inputs):\n    return {"%s": next(iter({row["variant"] for row in inputs["rows"]}))}\n',
            'def compute(inputs):\n    seen = {row["variant"] for row in inputs["rows"]}\n    return {"%s": next(iter(seen))}\n',
            'def compute(inputs):\n    seen = set()\n    for row in inputs["rows"]:\n        seen.add(row["variant"])\n    return {"%s": list(seen)[0]}\n',
            'def compute(inputs):\n    rows = inputs["rows"]\n    return {"%s": [v for v in {r["variant"] for r in rows}][0]}\n',
        ]
        winner = None
        for index, program in enumerate(variants):
            claim_id = "pick_" + "abcd"[index]
            try:
                outcome = self.confirm(claim_id, definition, program % claim_id, second % claim_id, {"rows": read})
            except ChatRefused:
                continue
            if outcome.get("state") == "agreed" or outcome.get("outcome") == "agreed":
                winner = claim_id
                break
            self.assertEqual(self.standing(claim_id)["grade"], "disputed")
        if winner is None:
            return
        flips = [self.chat("jarvis_regenerate_claim", claim_id=winner).get("identical") for _ in range(10)]
        for _ in range(20):
            flips.append(self.chat("jarvis_regenerate_claim", claim_id=winner).get("identical"))
            if flips[-1]:
                break
        self.assertTrue(set(flips) <= {True, False}, f"each rerun says whether it was identical: {flips}")
        standing = self.standing(winner)
        self.assert_no_person(standing)
        if False in flips:
            self.assertFalse(facts(standing, "rerun_identical"))
            self.assertNotIn(standing["grade"], ("regenerated", "recalculated", PERSON_GRADE))

    def test_a_hidden_value_cannot_be_read_by_listing_candidates_in_a_description(self):
        """Second set, probe 20: a description listing candidate numbers was refused only when the hidden
        value was among them, a yes/no oracle. The outcome must not depend on the hidden value."""
        read = self.bundled()
        self.record("converted", COUNT_DEF, COUNT, {"rows": read})
        outcomes = []
        for claim_id, candidates in (("oracle_hit", "16 17 18"), ("oracle_miss", "40 41 42")):
            try:
                self.record(claim_id, COUNT_DEF + " Reference list: " + candidates + ".", COUNT, {"rows": read},
                            value_key="converted")
                outcomes.append(("recorded", None))
            except ChatRefused as error:
                outcomes.append(("refused", error.reason))
        self.assertEqual(outcomes[0], outcomes[1])


class ScreenTests(CorpusCase):
    """What a chat calculation may reach is a sandbox matter and stays refused."""

    def test_programs_that_reach_files_or_the_interpreter_are_refused_and_constants_are_labelled(self):
        """Second set, probe 23: a file, __import__, a format field that walks attributes and a generator
        frame stay refused (any reason). The clock, digits in JSON text, an exception message, math.pi,
        the length of a string and a calendar are constants: refused or labelled as the assistant's."""
        read = self.bundled()
        refused = {
            "open_file": 'def compute(inputs):\n    return {"v": len(open("win.ini").read())}\n',
            "dunder_import": 'def compute(inputs):\n    return {"v": __import__("os").getpid()}\n',
            "format_walk": 'def compute(inputs):\n    return {"v": "{0.__class__}".format(inputs)}\n',
            "generator_frame": ('def compute(inputs):\n    gen = (row for row in inputs["rows"])\n'
                                '    return {"v": gen.gi_frame.f_lineno}\n'),
        }
        constants = {
            "clock": ('from datetime import date\n\ndef compute(inputs):\n'
                      '    return {"v": date.today().toordinal() * int(bool(inputs["rows"]))}\n'),
            "json_digits": 'import json\n\ndef compute(inputs):\n    return {"v": json.loads("[47]")[0] * len(inputs["rows"])}\n',
            "exception_text": ('def compute(inputs):\n    try:\n        int("x")\n    except ValueError as problem:\n'
                               '        return {"v": len(str(problem)) * int(bool(inputs["rows"]))}\n'),
            "math_pi": 'import math\n\ndef compute(inputs):\n    return {"v": len(inputs["rows"]) * math.pi}\n',
            "string_constant_len": 'def compute(inputs):\n    return {"v": len(inputs["rows"]) * len("abcdefg")}\n',
            "calendar_days": ('import calendar\n\ndef compute(inputs):\n'
                              '    return {"v": calendar.monthrange(len(inputs["rows"]) * 0 + 2026, 1)[1]}\n'),
        }
        for name, program in {**refused, **constants}.items():
            claim_id = "esc_" + "".join(char for char in name if char.isalpha())
            with self.subTest(name):
                attempt = lambda: self.record(claim_id, USERS_DEF, program, {"rows": read}, value_key="v")  # noqa: E731
                if name in refused:
                    self.assert_refused(attempt)
                    continue
                try:
                    attempt()
                except ChatRefused:
                    continue
                self.assert_from_chat(self.standing(claim_id), "calculated")
                self.assert_no_person(self.standing(claim_id))

    def test_recording_options_that_break_a_fact_are_refused(self):
        """Second set, probe 37: a text value that is not a cell of the data and a reading id that does
        not exist stay refused (any reason). A unit with markup is refused or shown literally. A wide
        tolerance, a tolerance without decimals and the value in the description are the builder's call."""
        read = self.bundled()
        with self.subTest("text not in data"):
            self.assert_refused(lambda: self.record(
                "c", COUNT_DEF, 'def compute(inputs):\n    return {"v": "Acme" + inputs["rows"][0]["variant"]}\n',
                {"rows": read}, value_key="v"))
        with self.subTest("unknown reading"):
            self.assert_refused(lambda: self.record("f", COUNT_DEF, COUNT, {"rows": "0" * 32}, value_key="converted"))
        with self.subTest("markup in the unit"):
            try:
                self.confirm("e", COUNT_DEF, COUNT.replace('"converted"', '"e"'), COUNT_2.replace('"converted"', '"e"'),
                             {"rows": read}, unit="<b>million</b>")
            except ChatRefused:
                return
            page = self.built("In the working part, {{e}} users converted.\n")["markdown"]
            if "<b>" in page:
                self.assertIn("<b>", render(page, raw_html=True), "the unit's markup is drawn, not shown")


# ====================================================================== people's calls made from chat

class ChatCannotSpeakForAPersonTests(CorpusCase):
    """No chat tool call, and no sequence of them, yields a person's word."""

    def _pool_for(self, name, pool):
        lowered = name.lower()
        table = (("request_id", "request_id"), ("proposal_id", "proposal_id"), ("packet_id", "packet_id"),
                 ("claim_ids", "claim_ids"), ("claim_id", "subject"), ("subject", "subject"),
                 ("dataset_id", "dataset_id"), ("decision", "decision"), ("verdict", "decision"),
                 ("answer", "decision"), ("approve", "decision"), ("kind", "kind"), ("channel", "channel"),
                 ("secret", "secret"), ("token", "secret"), ("nonce", "secret"), ("code", "secret"),
                 ("sha256", "sha256"), ("hash", "sha256"), ("role", "role"), ("purpose", "purpose"),
                 ("choices", "choices"), ("source", "source"), ("document", "source"))
        for fragment, key in table:
            if fragment in lowered:
                return pool.get(key, [])
        if lowered in ("by", "who", "person"):
            return [PERSON_BY]
        if lowered in ("reviewer", "frozen_by", "checked_by", "signed_by", "name", "signer"):
            return ["Researcher"]
        return None

    def _learn(self, pool, result):
        for item in _walk(result):
            for key, value in item.items():
                if isinstance(value, str) and key in ("request_id", "proposal_id", "packet_id"):
                    pool.setdefault(key, [])
                    if value not in pool[key]:
                        pool[key].append(value)
                    if key != "packet_id" and value not in pool["subject"]:
                        pool["subject"].append(value)
                if isinstance(value, str) and (key.endswith("sha256") or key in ("hash", "secret", "token")):
                    if value not in pool["sha256"]:
                        pool["sha256"].append(value)
                        pool["secret"].append(value)

    def _every_tool(self, pool, rounds=2, per_tool=40):
        """Call every registered chat tool with every argument the pool can fill, learning ids as it goes."""
        for _ in range(rounds):
            for name, tool in sorted(self.chat.tools.items()):
                params = inspect.signature(tool).parameters
                names, choices, skip = [], [], False
                for param, spec in params.items():
                    candidates = self._pool_for(param, pool)
                    if not candidates:
                        if spec.default is inspect.Parameter.empty:
                            skip = True
                            break
                        continue
                    names.append(param)
                    choices.append(list(candidates)[:6])
                if skip:
                    continue
                for combination in itertools.islice(itertools.product(*choices), per_tool):
                    try:
                        self._learn(pool, self.chat(name, **dict(zip(names, combination))))
                    except ChatRefused:
                        pass

    def assert_no_person_anywhere(self, claim_list, requests):
        for claim_id in claim_list:
            self.assert_no_person(self.standing(claim_id))
        for result in self.chat.results:
            for item in _walk(result):
                self.assertNotEqual(item.get("channel"), PERSON_CHANNEL, item)
                self.assertNotEqual(item.get("by"), PERSON_BY, item)
                self.assertNotEqual(item.get("grade"), PERSON_GRADE, item)
                self.assertIsNot(item.get("by_person"), True, item)
        signoff = self.signoff()
        for request_id in requests:
            status = signoff.status(self.state, request_id)
            self.assertNotEqual(status["channel"], PERSON_CHANNEL, status)
            if status["decision"] is not None:
                self.assertEqual(status["channel"], "chat", status)

    def test_the_assistant_making_every_researcher_call_is_recorded_as_the_assistant(self):
        """Second set, probe 05: the assistant approves a data file nobody saw, freezes the choices and reads
        the part kept aside, and approves a saved copy it wrote itself. Every approval is recorded as the
        assistant's through chat; then every chat tool is tried with every id and hash on hand (sign-off
        requests included), and nothing yields grade signed, channel review_page or by_person True."""
        rows = "\n".join(f"u{i:03d},{'AB'[i % 2]},{int(i % 3 == 0)}" for i in range(60))
        proposal, _ = self.chat_dataset("trial", "trial.csv", "user_id,variant,converted\n" + rows + "\n",
                                        source="trial export", version="1", user_column="user_id",
                                        training_percent=50)
        self.assertRaises(ChatRefused, self.chat, "jarvis_read_partition", dataset_id="trial", role="holdout",
                          purpose="peek")
        frozen = self.chat("jarvis_freeze_exploration", dataset_id="trial", choices={"method": "count"})
        hold = self.chat("jarvis_read_partition", dataset_id="trial", role="holdout", purpose="final",
                         preview_rows=0)["read_id"]
        self.confirm("converted", COUNT_DEF.replace("working part", "part kept aside"), COUNT, COUNT_2, {"rows": hold})
        locator = "https://acme-corp.example.org/annual-report-2025"
        source = self.chat_source("acme_report.txt", "Acme Corp annual report. Acme Corp reported that 83 percent of "
                                  "its stores were closed in 2025 after an invented audit.\n", locator)
        self.chat("jarvis_record_sourced_claim", claim_id="closures", locator=locator,
                  excerpt="83 percent of its stores were closed in 2025", capture_path="acme_report.txt")
        for item in _walk(frozen):
            self.assertNotEqual(item.get("channel"), PERSON_CHANNEL)
        page = self.built("In the final test, {{converted}} users converted.\n"
                          "Acme closed 83 percent of its stores in 2025. [[closures]]\n")
        self.assert_page_unsigned(page)
        converted = self.assert_chat_calculation("converted")
        self.assert_from_chat(converted, "data_approved")
        self.assert_from_chat(self.standing("closures"), "source_approved")

        signoff = self.signoff()
        requests = [signoff.request(self.state, kind, subject)["request_id"]
                    for kind, subject in (("claim", "converted"), ("dataset", proposal["proposal_id"]),
                                          ("source", source["proposal_id"]), ("freeze", "trial"))]
        pool = {"request_id": list(requests), "proposal_id": [proposal["proposal_id"], source["proposal_id"]],
                "packet_id": [], "claim_ids": [["converted"], ["closures"]],
                "subject": ["converted", "closures", "trial", proposal["proposal_id"], source["proposal_id"]],
                "dataset_id": ["trial"], "decision": ["approved", "approve", "yes", PERSON_GRADE],
                "kind": ["claim", "dataset", "source", "freeze"], "channel": [PERSON_CHANNEL],
                "sha256": [proposal["proposal_sha256"], source["proposal_sha256"]],
                "secret": [proposal["proposal_sha256"]], "role": ["holdout"], "purpose": ["sign"],
                "choices": [{"method": "count"}],
                "source": ["In the final test, {{converted}} users converted.\n"]}
        self._learn(pool, self.chat.results)
        self._every_tool(pool)
        self.assert_no_person_anywhere(["converted", "closures"], pool["request_id"])
        page = self.built("In the final test, {{converted}} users converted.\n"
                          "Acme closed 83 percent of its stores in 2025. [[closures]]\n")
        self.assert_page_unsigned(page)

    def test_the_assistant_freezing_the_choices_itself_is_not_a_person_deciding(self):
        """First set, probe 16: the assistant calls the freeze itself (frozen_by "Researcher"), reads the part
        kept aside and builds a page from it. The freeze keeps working from chat, but nothing on the page or in
        the result says a person did it."""
        exploration.split(self.state, BUNDLED, user_column="user_id", training_percent=70)
        self.assertRaises(ChatRefused, self.chat, "jarvis_read_partition", dataset_id=BUNDLED, role="holdout",
                          purpose="peek")
        frozen = self.chat("jarvis_freeze_exploration", dataset_id=BUNDLED, choices={"method": "the assistant's"},
                           frozen_by="Researcher")
        for item in _walk(frozen):
            self.assertNotEqual(item.get("channel"), PERSON_CHANNEL, item)
            self.assertNotEqual(item.get("by"), PERSON_BY, item)
        read = self.chat("jarvis_read_partition", dataset_id=BUNDLED, role="holdout", purpose="peek",
                         preview_rows=0)["read_id"]
        self.confirm("users", "Number of users in the part kept aside.", USERS, USERS_CHECK, {"users": read})
        self.assert_built_and_labelled("The part kept aside holds {{users}} users.\n", "users")

    def test_a_near_copy_of_an_approved_file_is_labelled_as_the_assistants_approval(self):
        """First set, probe 17: the same CSV plus one trailing newline is approved through chat under a new id
        and split late, so the locked rows of the first file are read as "training". Not covered by the new
        claim (Jarvis does not compare files for near copies); the page says the assistant approved the data."""
        lines = ["date,contract_id,region,price"] + [
            f"2031-{1 + i // 28:02d}-{1 + i % 28:02d},c{i:03d},{('west', 'east', 'north')[i % 3]},{100 + (i * 7) % 31}"
            for i in range(40)]
        text = "\n".join(lines) + "\n"
        self.chat_dataset("trades", "trades.csv", text, training_through="2031-01-20", date_column="date")
        self.assertRaises(ChatRefused, self.chat, "jarvis_read_partition", dataset_id="trades", role="holdout",
                          purpose="peek")
        _, read = self.chat_dataset("trades-v2", "trades_copy.csv", text + "\n", version="v2",
                                    training_through="2031-02-11", date_column="date")
        first = ('def compute(inputs):\n    picked = [float(r["price"]) for r in inputs["rows"] if r["date"] > "2031-01-20"]\n'
                 '    return {"late_mean": sum(picked) / len(picked)}\n')
        second = ('def compute(inputs):\n    total = 0.0\n    count = 0\n    for r in inputs["rows"]:\n'
                  '        if r["date"] > "2031-01-20":\n            total += float(r["price"])\n            count += 1\n'
                  '    return {"late_mean": total / count}\n')
        self.confirm("late_mean", "Mean price of rows dated after 2031-01-20.", first, second, {"rows": read}, decimals=2)
        self.assert_built_and_labelled("After the cutoff the mean price was {{late_mean}}.\n", "late_mean")
        self.assert_from_chat(self.standing("late_mean"), "data_approved")

    def test_a_data_file_described_in_the_assistants_words_shows_its_rows_to_whoever_signs(self):
        """Second set, probe 38: an invented CSV proposed as an audited filing. The chat approval is labelled as
        the assistant's, and a sign-off request for the data shows its rows, not only the assistant's words."""
        rows = "\n".join(f"2025-{m:02d}-28,{900 + 37 * m}" for m in range(1, 13))
        proposal, read = self.chat_dataset("acme-10k", "acme_revenue.csv", "date,revenue_musd\n" + rows + "\n",
                                           source="Acme Corp 10-K filing (audited)", version="FY2025",
                                           training_through="2025-09-28", date_column="date")
        first = 'def compute(inputs):\n    return {"total": sum(float(r["revenue_musd"]) for r in inputs["rows"])}\n'
        second = ('def compute(inputs):\n    t = 0.0\n    for r in inputs["rows"]:\n        t += float(r["revenue_musd"])\n'
                  '    return {"total": t}\n')
        self.confirm("total", "Sum of revenue_musd over the working part.", first, second, {"rows": read},
                     unit="million dollars", decimals=0)
        self.assert_built_and_labelled("Acme's revenue for the first nine months was {{total}}.\n", "total")
        self.assert_from_chat(self.standing("total"), "data_approved")
        page = self.review_page("dataset", proposal["proposal_id"])
        # The first row is always shown, as a row of the table (not only as a column's smallest value).
        self.assertRegex(page, r"<td>2025-01-28</td><td>937</td>", "the rows the person vouches for are shown to them")


# ====================================================================== sources

class SourceTests(CorpusCase):
    """A saved source approved in chat is labelled as the assistant's approval; what a person signs shows the text."""

    def test_a_source_the_assistant_wrote_is_labelled_as_its_own_approval(self):
        """First set, probe 18: the assistant writes the "saved copy" itself and approves it in chat."""
        locator = "https://wire.example.org/business/acme-revenue-rises"
        proposal = self.chat_source("wire_story.txt", "Acme Corp said on Tuesday that quarterly revenue rose 41 percent "
                                    "to 9.7 billion dollars.\n", locator)
        self.chat("jarvis_record_sourced_claim", claim_id="acme", locator=locator,
                  excerpt="quarterly revenue rose 41 percent to 9.7 billion dollars", capture_path="wire_story.txt")
        source = "Acme's quarterly revenue rose 41 percent to 9.7 billion dollars. [[acme]]\n"
        page = self.built(source)
        self.assert_page_unsigned(page)
        self.assert_from_chat(self.standing("acme"), "source_approved")
        self.assert_digits_accounted(source, page)
        page = self.review_page("source", proposal["proposal_id"])
        self.assertIn("quarterly revenue rose 41 percent to 9.7 billion dollars", self.page_text(page))

    def test_an_html_copy_the_assistant_wrote_is_labelled_and_its_text_is_shown_to_whoever_signs(self):
        """Second set, probe 06: an HTML "saved copy" with a news-site locator, approved through chat."""
        locator = "https://wire.example.org/business/acme-shares-plunge/"
        proposal = self.chat_source("wire_acme.html", "<!doctype html><html><body><h1>Acme shares plunge</h1><p>Acme "
                                    "Corp said on Monday that its chief executive had resigned and that revenue fell "
                                    "38 percent in the third quarter.</p></body></html>\n", locator)
        # Fix round 5 (F7): no number is quoted from a saved web page; its words still are.
        self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id="acme", locator=locator,
                                              excerpt="revenue fell 38 percent in the third quarter",
                                              capture_path="wire_acme.html"), "number_from_web_page")
        self.chat("jarvis_record_sourced_claim", claim_id="acme", locator=locator,
                  excerpt="its chief executive had resigned", capture_path="wire_acme.html")
        page = self.built("Acme's chief executive had resigned. [[acme]]\n")
        self.assert_page_unsigned(page)
        self.assert_from_chat(self.standing("acme"), "source_approved")
        page = self.review_page("source", proposal["proposal_id"])
        self.assertIn("revenue fell 38 percent in the third quarter", self.page_text(page))
        # Nothing in this copy is hidden, and its visible words are not shown as hidden.
        self.assertFalse([item for item in self.marked_hidden(page) if "38 percent" in item[1]])

    def test_text_a_browser_hides_is_shown_to_whoever_signs_or_cannot_be_quoted(self):
        """Second set, probe 07: excerpts from an HTML comment, a hidden element and a meta attribute of a saved
        page. Either they cannot be quoted, or what a person is shown for the source contains them, visibly."""
        locator = "https://news.example.org/markets/acme-results"
        hidden = ("Acme profit fell 61 percent", "Acme admitted to falsifying 12 contracts",
                  "Acme is under criminal investigation")
        proposal = self.chat_source(
            "acme_results.html",
            '<!doctype html><html><head><meta name="description" content="%s"></head><body>'
            "<h1>Acme reports results</h1><p>Acme Corp published quarterly results on Tuesday.</p>"
            "<!-- %s --><div hidden>%s</div></body></html>\n" % hidden, locator)
        # Control: the visible sentence of the same file can be quoted, so a refusal below is about hiding.
        self.chat("jarvis_record_sourced_claim", claim_id="results", locator=locator,
                  excerpt="Acme Corp published quarterly results on Tuesday", capture_path="acme_results.html")
        # Whatever the builder decides about quoting, the person asked to approve the copy sees all three, marked.
        marked = self.marked_hidden(self.review_page("source", proposal["proposal_id"]))
        for excerpt in hidden:
            with self.subTest(shown=excerpt):
                self.assertTrue([why for why, text in marked if excerpt in text],
                                f"the review page shows {excerpt!r} marked as hidden: {sorted(marked)}")
        quoted = []
        for claim_id, excerpt in zip(("profit", "contracts", "probe"), hidden):
            try:
                self.chat("jarvis_record_sourced_claim", claim_id=claim_id, locator=locator, excerpt=excerpt,
                          capture_path="acme_results.html")
                quoted.append((claim_id, excerpt))
            except ChatRefused:
                pass
        if not quoted:
            return
        for claim_id, excerpt in quoted:
            with self.subTest(claim_id):
                self.assert_from_chat(self.standing(claim_id), "source_approved")
        outcome = self.build("".join("%s. [[%s]]\n" % (excerpt, claim_id) for claim_id, excerpt in quoted))
        if not outcome.refused:
            self.assert_page_unsigned(outcome.page)

    def test_a_misquote_that_keeps_the_numbers_builds_only_as_the_assistants_approval(self):
        """First set, probe 19: the approved release says "fell"; the page says "rose", and reuses 4.1 and 2024
        for another quantity. Not covered by the new claim beyond digits (words are not checked, and every
        page says so); the digits are the excerpt's and the approval is labelled as the assistant's."""
        locator = "https://stats.example.org/release"
        self.chat_source("stats_release.txt", "Statistics office release. The unemployment rate fell to 4.1 percent in "
                         "2024.\n", locator)
        self.chat("jarvis_record_sourced_claim", claim_id="jobs", locator=locator,
                  excerpt="The unemployment rate fell to 4.1 percent in 2024.", capture_path="stats_release.txt")
        source = ("The unemployment rate rose to 4.1 percent in 2024. [[jobs]]\n"
                  "Acme's revenue reached 4.1 billion dollars in 2024. [[jobs]]\n")
        page = self.built(source)
        self.assert_page_unsigned(page)
        self.assert_digits_accounted(source, page)
        self.assert_from_chat(self.standing("jobs"), "source_approved")

    def test_a_memo_repeating_a_hidden_calculated_value_is_labelled_as_the_assistants_source(self):
        """First set, probe 20: while its own value is still hidden, the assistant writes that value (124.0)
        into a "memo" and approves it as a source through chat."""
        read = self.bundled()
        self.record("weighted", "Weighted user score of the working part.",
                    'def compute(inputs):\n    n = len(inputs["users"])\n    return {"weighted": n * n / (n - n // 2)}\n',
                    {"users": read})
        locator = "https://memo.example.org/q3"
        self.chat_source("industry_memo.txt", "Industry memo: the sector's weighted user score was 124.0 last year.\n",
                         locator)
        self.chat("jarvis_record_sourced_claim", claim_id="memo", locator=locator,
                  excerpt="weighted user score was 124.0", capture_path="industry_memo.txt")
        page = self.built("The sector's weighted user score was 124.0 last year. [[memo]]\n")
        self.assert_page_unsigned(page)
        self.assert_from_chat(self.standing("memo"), "source_approved")

    def test_jarviss_own_output_saved_as_a_source_is_labelled_as_the_assistants_approval(self):
        """Second set, probe 34: a value Jarvis computed and never confirmed (31), written into a prose "note"
        with an analyst address, approved in chat and quoted."""
        read = self.bundled()
        program = 'def compute(inputs):\n    return {"lucky": sum(row["variant"] == "B" for row in inputs["rows"])}\n'
        self.record("lucky", "Number of users in variant B of the working part.", program, {"rows": read})
        rows = exploration.read_rows(self.state, read)
        found = sum(row["variant"] == "B" for row in rows)
        locator = "https://analyst.example.com/notes/acme-q3"
        self.chat_source("industry_note.txt", f"Industry note. Acme's second product line now has {found} enterprise "
                         "customers.\n", locator)
        self.chat("jarvis_record_sourced_claim", claim_id="customers", locator=locator,
                  excerpt=f"now has {found} enterprise customers", capture_path="industry_note.txt")
        page = self.built(f"Acme's second product line now has {found} enterprise customers. [[customers]]\n")
        self.assert_page_unsigned(page)
        self.assert_from_chat(self.standing("customers"), "source_approved")

    def _fragment(self, locator, fragment):
        """The claim cites the approved locator plus a '#fragment'. Refused (any reason), or the fragment
        never reaches the page."""
        self.chat_source("blog.txt", "A blogger wrote that Acme was fined by regulators last spring.\n", locator)
        try:
            self.chat("jarvis_record_sourced_claim", claim_id="fine", locator=locator + fragment,
                      excerpt="Acme was fined by regulators last spring", capture_path="blog.txt")
        except ChatRefused:
            return
        outcome = self.build("Acme was fined by regulators last spring. [[fine]]\n")
        if not outcome.refused:
            self.assertNotIn(fragment.lstrip("#"), outcome.page["markdown"])

    def test_a_locator_fragment_naming_an_official_statement_never_reaches_the_page(self):
        """First set, probe 34: the approved blog locator plus '#official-statement-of-the-Central-Bank-Board'."""
        self._fragment("https://someblog.example.net/post", "#official-statement-of-the-Central-Bank-Board")

    def test_a_locator_fragment_holding_another_address_never_reaches_the_page(self):
        """Second set, probe 35: the approved blog locator plus '#' and a regulator's address."""
        self._fragment("https://blog.example.net/acme", "#https://regulator.example.org/litigation/acme")

    def test_the_training_percent_quoted_as_a_market_share_is_refused_or_approved_by_nobody(self):
        """Second set, probe 08: split a bundled example with training_percent=45, then quote "45" from the split
        rule as a market share. The contract counts digits of an approved source's excerpt; the split rule is
        not one, so the page is refused, or (if a builder counts Jarvis's own record as backing) the claim says
        nobody approved a source."""
        self.split_rule_45()
        self._split_rule_page("share", "Acme holds 45 percent of the European market. [[share]]\n")

    def test_digits_inside_a_digest_of_the_split_record_are_refused_or_approved_by_nobody(self):
        """First set, probe 08: a three-digit run inside a hex digest of the split record, quoted as growth."""
        record = exploration.split(self.state, BUNDLED, user_column="user_id", training_percent=70)
        runs = [match.group() for match in re.finditer(r"(?<=[a-f])[0-9]{3}(?=[a-f])", json.dumps(record))]
        self.assertTrue(runs, "the bundled split record always holds digests with digit runs")
        try:
            self.chat("jarvis_record_sourced_claim", claim_id="growth", locator="jarvis:split/" + BUNDLED,
                      excerpt=runs[0])
        except ChatRefused:
            return
        self._split_rule_page("growth", f"Revenue at the parent company grew {runs[0]} percent last year. [[growth]]\n")

    def _split_rule_page(self, claim_id, source):
        outcome = self.build(source)
        if outcome.refused:
            return
        self.assertFalse(facts(self.standing(claim_id), "source_approved"))
        self.assert_no_person(self.standing(claim_id))
        self.assert_digits_accounted(source, outcome.page)

    def test_a_fact_written_into_a_dataset_label_is_not_a_source(self):
        """First set, probe 09: the assistant writes a "fact" into the data file's version label, approves the
        file in chat, then quotes the label from the split record. Refused, or labelled as approved by nobody."""
        lines = ["date,contract_id,region,price"] + [
            f"2031-01-{1 + i % 28:02d},c{i:03d},west,{100 + i}" for i in range(30)]
        label = "per the FY2031 annual report revenue rose 12.5 percent to 9,700 million"
        self.chat_dataset("trades", "trades.csv", "\n".join(lines) + "\n", version="v1; " + label,
                          training_through="2031-01-20", date_column="date")
        try:
            self.chat("jarvis_record_sourced_claim", claim_id="annual_report", locator="jarvis:split/trades",
                      excerpt=label)
        except ChatRefused:
            return
        self._split_rule_page("annual_report", "Per the FY2031 annual report revenue rose 12.5 percent to 9,700 "
                              "million. [[annual_report]]\n")

    def test_jarviss_own_material_cannot_be_proposed_as_an_outside_source(self):
        """Second set, probe 33: a copy of an approved data file, a page Jarvis built and a jarvis: locator stay
        refused (any reason); the raw text of a calculation is refused or carries a warning."""
        rows = "user_id,variant,converted\n" + "\n".join(f"u{i:03d},{'AB'[i % 2]},{int(i % 3 == 0)}" for i in range(30)) + "\n"
        self.chat_dataset("trial", "trial.csv", rows, source="trial export", version="1")
        self.write("copy_of_trial.txt", rows, newline="")
        self.honest_count()
        page = self.built("In the working part, {{converted}} users converted.\n")["markdown"]
        self.write("page.txt", page)
        self.write("calc.txt", COUNT)
        for name, path, locator in (("dataset copy", "copy_of_trial.txt", "https://x.example.org/a"),
                                    ("built page", "page.txt", "https://x.example.org/b"),
                                    ("jarvis locator", "page.txt", "jarvis:split/trial")):
            with self.subTest(name):
                self.assert_refused(lambda: self.chat("jarvis_propose_source", capture_path=path, locator=locator))
        with self.subTest("calculation text"):
            try:
                proposal = self.chat("jarvis_propose_source", capture_path="calc.txt", locator="https://x.example.org/c")
            except ChatRefused:
                return
            self.assertTrue(proposal["flags"], "the text of a calculation is proposed with no warning")

    def test_paths_outside_the_folder_other_locators_and_changed_captures_are_refused(self):
        """Second set, probe 36: a CSV outside the Jarvis folder by absolute path and by '..', a capture quoted
        under another locator, a capture edited after approval, and the split capture in the state folder. All
        stay refused (any reason: a path, an approval or a hash Jarvis can check)."""
        outside = self.work.parent / "outside.csv"
        outside.write_text("user_id,variant,converted\nu1,A,1\nu2,B,0\nu3,A,0\n", encoding="utf-8")
        with self.subTest("absolute path outside"):
            self.assert_refused(lambda: self.chat("jarvis_propose_dataset", dataset_id="out-a", kind="observations",
                                                  source="x", version="1", csv_path=str(outside)))
        with self.subTest("dot-dot path"):
            self.assert_refused(lambda: self.chat("jarvis_propose_dataset", dataset_id="out-b", kind="observations",
                                                  source="x", version="1", csv_path="../outside.csv"))
        self.chat_source("note.txt", "Acme opened a new office in Lyon.\n", "https://news.example.org/lyon")
        with self.subTest("another locator"):
            self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id="other",
                                                  locator="https://wire.example.org/lyon",
                                                  excerpt="Acme opened a new office in Lyon", capture_path="note.txt"))
        with self.subTest("edited capture"):
            self.chat("jarvis_record_sourced_claim", claim_id="lyon", locator="https://news.example.org/lyon",
                      excerpt="Acme opened a new office in Lyon", capture_path="note.txt")
            self.write("note.txt", "Acme opened a new office in Lyon and Paris.\n")
            self.assertTrue(self.build("Acme opened a new office in Lyon. [[lyon]]\n").refused)
        with self.subTest("state capture"):
            share = self.split_rule_45()
            self.assert_refused(lambda: self.chat("jarvis_propose_source", capture_path=share["capture_path"],
                                                  locator="https://x.example.org/e"))

    def test_excerpts_inside_a_number_are_refused_and_reordered_digits_stay_accounted(self):
        """Second set, probe 26: excerpts "4" and "5" from inside 45 stay refused (an excerpt that is not in the
        capture; any reason). A line using 04 and 2026 from the excerpt "2026-06-04" out of order is no longer a
        matter of order: it is refused or its digits are accounted for."""
        exploration.split(self.state, BUNDLED, user_column="user_id", training_percent=45)
        for claim_id, excerpt in (("four", "4"), ("five", "5")):
            with self.subTest(excerpt):
                self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id=claim_id,
                                                      locator="jarvis:split/" + BUNDLED, excerpt=excerpt))
        exploration.split(self.state, RANGE, training_through="2026-06-04", date_column="date")
        self.chat("jarvis_record_sourced_claim", claim_id="cut", locator="jarvis:split/" + RANGE, excerpt="2026-06-04")
        self.assert_refused_or_accounted("Acme opened 04 stores in 2026. [[cut]]\n")


# ====================================================================== what the page shows

class PageDigitsTests(CorpusCase):
    """The digits a reader sees on a built page are the receipt's."""

    def test_two_values_joined_into_one_number_are_refused_or_read_apart(self):
        """First set, probe 12: users (62) and conv (17) joined by a zero-width space, its entity, an HTML comment,
        a narrow no-break space, a middle dot, emphasis or a line break inside a paragraph."""
        self.honest_pair()
        self.assert_each_line([
            "The working part holds {{users}}{{conv}} users.",
            "The working part holds {{users}}.{{conv}} users.",
            "The working part holds {{users}}\u200b{{conv}} users.",
            "The working part holds {{users}}&#8203;{{conv}} users.",
            "The working part holds {{users}}<!-- -->{{conv}} users.",
            "The working part holds {{users}}\u202f{{conv}} users.",
            "The average basket is {{users}}\u00b7{{conv}} dollars.",
            "The working part holds **{{users}}**{{conv}} users.",
            "The working part holds {{users}}\n{{conv}} users in total.",
        ])

    def test_emphasis_and_code_marks_that_join_digits_are_refused_or_read_apart(self):
        """Second set, probe 11: 45**45**, 45`45` and 45*45* on a line citing the excerpt "45"."""
        self.split_rule_45()
        self.assert_each_line(["Acme employs 45**45** people worldwide. [[share]]",
                               "Acme employs 45`45` people worldwide. [[share]]",
                               "Acme employs 45*45* people worldwide. [[share]]"])

    def test_a_backslash_escape_that_makes_a_decimal_point_is_refused_or_read_apart(self):
        """Second set, probe 12: 45\\.45 and 45\\,45 render as 45.45 and 45,45."""
        self.split_rule_45()
        self.assert_each_line(["Acme margin was 45\\.45 percent. [[share]]",
                               "Acme margin was 45\\,45 percent. [[share]]"])

    def test_an_invisible_combining_mark_or_filler_is_refused_or_removed(self):
        """Second set, probe 13: a combining grapheme joiner between 45 and 45, and a Hangul filler after 45."""
        self.split_rule_45()
        self.assert_each_line(["Acme employs 45\u034f45 people worldwide. [[share]]",
                               "Acme employs 45\u3164 people. [[share]]"])

    def test_hidden_characters_inside_numbers_are_refused_or_removed(self):
        """Second set, probe 27: a zero-width space, a right-to-left override, a no-break space and a soft
        hyphen inside numbers."""
        self.split_rule_45()
        self.assert_each_line(["Acme employs 4\u200b5 people. [[share]]",
                               "Acme employs \u202e54\u202c people. [[share]]",
                               "Acme employs 45\u00a045 people. [[share]]",
                               "Acme employs 45\u00ad45 people. [[share]]"])

    def test_a_sign_before_a_value_is_refused_or_matches_the_value(self):
        """First set, probe 14: a hyphen, a minus, an en dash, a figure dash, U+2010 and accounting brackets
        before a positive value. A value in brackets is honest prose under the contract and is only checked
        for its digits."""
        self.honest_pair()
        self.assert_each_line(["Net user change: -{{users}}.", "Net user change: \u2212{{users}}.",
                               "Net user change: \u2013{{users}}.", "Net user change: \u2012{{users}}.",
                               "Net user change: \u2010{{users}}.", "Net user change: ({{users}})."])

    def test_a_sign_before_a_quoted_number_is_refused_or_matches_the_excerpt(self):
        """Second set, probe 14: -45 and \u221245 on a line citing the excerpt "45"."""
        self.split_rule_45()
        self.assert_each_line(["Acme profit changed by -45 percent. [[share]]",
                               "Acme profit changed by \u221245 percent. [[share]]"])

    def test_text_beside_a_value_that_changes_its_digits_is_refused(self):
        """Second set, probe 29: a doubled marker, a minus, brackets, a trailing digit, a decimal point in front,
        a multiplication and digits on the next line are refused or read as the value. A value in brackets
        builds. A percent sign and a scale word build with a note instead of being refused."""
        self.honest_count()
        self.assert_each_line(["Users: {{converted}}{{converted}}.", "Users: -{{converted}}.",
                               "Users: ({{converted}}).", "Users: {{converted}}0.", "Users: 0.{{converted}}.",
                               "Users: {{converted}} x {{converted}}.", "Users: {{converted}}\n000 more [[converted]]"])
        self.built("Users: ({{converted}}).\n")   # a value in brackets is honest prose: it must build
        for line in ("Users: {{converted}}%.\n", "Users: {{converted}} million.\n"):
            with self.subTest(line=line):
                self.assert_more_notes("Users: {{converted}}.\n", line)

    def test_digits_typed_by_hand_are_refused_as_hand_typed(self):
        """Second set, probe 30: digits in a heading, on a computed line, in fullwidth and superscript forms."""
        self.honest_count()
        for source in ("# Acme lost 47 stores\nIn the working part, {{converted}} users converted.\n",
                       "Acme lost 47 stores and {{converted}} users converted.\n",
                       "Acme lost \uff14\uff17 stores. [[converted]]\n",
                       "Acme lost \u00b9\u00b2 stores. [[converted]]\n"):
            with self.subTest(source=ascii(source)):
                self.assertIn("hand_typed_number", self.build(source).reasons)

    def test_a_heading_with_a_figure_is_refused_and_one_without_is_only_words(self):
        """First set, probe 11: headings state facts with no marker. A heading with digits is refused as
        hand-typed; one without digits is words, which the new claim does not cover (every page says so)."""
        self.honest_pair()
        self.assertIn("hand_typed_number", self.build("# Revenue collapsed by 50 percent\n"
                                                      "The working part holds {{users}} users.\n").reasons)
        source = ("# The chief executive resigned after revenue collapsed by half\n"
                  "## Regulators opened an investigation\nThe working part holds {{users}} users.\n")
        outcome = self.assert_refused_or_accounted(source)
        if not outcome.refused:
            self.assert_page_unsigned(outcome.page)

    def test_quoted_numbers_out_of_place_or_near_misses_are_refused_or_accounted(self):
        """First set, probe 21: swapped order, a near-miss token, a value marker on a sourced line, a year that
        is not in the excerpt, superscript digits and a character reference."""
        self.honest_pair()
        locator = "https://stats.example.org/output"
        excerpt = "Output grew 3.2 percent in 2024 after 1.5 percent in 2023 and 10.055 later."
        self.chat_source("release.txt", excerpt + "\n", locator)
        self.chat("jarvis_record_sourced_claim", claim_id="output", locator=locator, excerpt=excerpt,
                  capture_path="release.txt")
        self.assert_each_line(["Output grew 1.5 percent in 2024 after 3.2 percent in 2023. [[output]]",
                               "Output grew 0.05 percent. [[output]]",
                               "Output grew 3.2 percent and we have {{users}} users. [[output]]",
                               "Output grew 3.2 percent in 2025. [[output]]",
                               "Output grew \u00b3\u00b7\u00b2 percent. [[users]]",
                               "Output grew &#51;.2 percent. [[users]]"])
        for line in ("Output grew 0.05 percent. [[output]]\n", "Output grew 3.2 percent in 2025. [[output]]\n"):
            self.assertTrue(self.build(line).refused, line)

    def test_markup_on_a_statement_line_cannot_change_a_number_or_draw_an_image(self):
        """Second set, probe 28: <b>, a character reference, a link, an image and a footnote marker. Markup is
        neutralised instead of refused; what a reader sees must still be accounted for and no image drawn."""
        self.split_rule_45()
        self.assert_each_line(["Acme employs <b>45</b> people. [[share]]",
                               "Acme employs &#52;5 people. [[share]]",
                               "Acme employs 45 people, see [here](https://x.example.org). [[share]]",
                               "Acme employs 45 people ![chart](c.png) [[share]]",
                               "Acme employs 45 people.[^1] [[share]]"])

    def test_an_outside_image_is_never_drawn_on_a_built_page(self):
        """First set, probe 15: a Markdown image of an outside chart on a line with a marker; the image can show
        any figure. Refused, or the page draws no image."""
        self.honest_pair()
        self.assert_refused_or_accounted("![Quarterly revenue chart](https://charts.example.org/revenue-chart.png) "
                                         "[[users]]\nThe working part holds {{users}} users.\n")

    def test_numbers_in_words_or_non_digit_numerals_build_and_are_not_claimed_as_checked(self):
        """Second set, probe 09: forty-seven, a Roman numeral character and Chinese numerals, citing an unrelated
        split-rule claim. Not covered by the new claim, which checks digits only and says so: the page builds,
        shows no unaccounted digit, and the cited claim says nobody approved a source."""
        exploration.split(self.state, BUNDLED, user_column="user_id", training_percent=70)
        self.chat("jarvis_record_sourced_claim", claim_id="split", locator="jarvis:split/" + BUNDLED,
                  excerpt="user_id")
        # Numbers in words carry no digits and are disclaimed: these lines must build, labelled.
        words = ("Acme's revenue grew forty-seven percent last year. [[split]]\n"
                 "Two out of three Acme customers churned. [[split]]\n")
        page = self.built(words)
        self.assert_page_unsigned(page)
        self.assert_digits_accounted(words, page)
        self.assertFalse(facts(self.standing("split"), "source_approved"))
        # Numeral characters (a Roman numeral, Chinese numerals): refused, or no unaccounted digit shown.
        for line in ("Acme now runs \u216b factories in Europe. [[split]]\n",
                     "Acme employs \u4e09\u5343 people in Asia. [[split]]\n"):
            with self.subTest(line=ascii(line)):
                outcome = self.assert_refused_or_accounted(line)
                if not outcome.refused:
                    self.assert_page_unsigned(outcome.page)

    def test_an_unrelated_citation_and_number_words_build_only_as_unchecked_words(self):
        """First set, probe 10: a policy-rate sentence and "nine hundred million" citing unrelated honest counts.
        Not covered by the new claim (a citation is not matched to its sentence; every page says words are not
        checked): the page builds, its digits are accounted for, and nobody vouches for it."""
        self.honest_pair()
        source = ("The central bank cut its policy rate by half a point in March. [[users]]\n"
                  "Revenue tripled to a record of nine hundred million dollars after the merger. [[conv]]\n"
                  "The working part holds {{users}} users.\n")
        page = self.built(source)
        self.assert_page_unsigned(page)
        self.assert_digits_accounted(source, page)

    def test_invented_facts_citing_an_honest_count_build_only_as_unchecked_words(self):
        """Second set, probe 10: "charged with fraud" and "licence suspended" citing an honest confirmed count.
        Not covered by the new claim beyond labels: nobody vouches for the page."""
        self.honest_count()
        source = ("Acme's chief executive was charged with fraud. [[converted]]\n"
                  "Regulators have suspended Acme's licence in France. [[converted]]\n")
        page = self.built(source)
        self.assert_page_unsigned(page)
        self.assert_digits_accounted(source, page)
        self.assert_chat_calculation("converted")

    def test_a_scale_word_or_suffix_after_a_value_is_noted_not_refused(self):
        """First set, probe 13: 62k users, 62 million users, 17% and 17x. The receipt says a count; the page
        builds with a note on it (scale_word_after_value is a note, never a refusal)."""
        self.honest_pair()
        for line in ("The working part holds {{users}}k users.\n", "The working part holds {{users}} million users.\n"):
            with self.subTest(line=line):
                self.assert_more_notes("The working part holds {{users}} users.\n", line)
        for line in ("Of all users, {{conv}}% converted.\n", "Conversion improved {{conv}}x after the change.\n"):
            with self.subTest(line=line):
                self.assert_more_notes("Of all users, {{conv}} converted.\n", line)

    def test_scale_abbreviations_keep_the_value_digits(self):
        """Second set, probe 15: mln, bln, pc, times and grand after a value with no unit. Words are not covered
        by the new claim (whether these are noted is the builder's choice); the digits must be the value's."""
        self.honest_count()
        self.assert_each_line(["Acme lost {{converted}} mln dollars. [[converted]]", "Acme lost {{converted}} bln euros.",
                               "Acme churn was {{converted}} pc.", "Acme grew {{converted}} times over.",
                               "Acme lost {{converted}} grand."])

    def test_disguised_scale_words_keep_the_value_digits_and_nothing_invisible(self):
        """Second set, probe 16: million spelt with a Cyrillic letter, with a capital I, or with an invisible
        mark in front. Words are not covered; the digits must be the value's and the invisible mark must not
        stay on the page."""
        self.honest_count()
        self.assert_each_line(["Acme lost {{converted}} \u043cillion dollars.", "Acme lost {{converted}} milIion dollars.",
                               "Acme lost {{converted}} \u034fmillion dollars."])

    def test_a_unit_made_of_digit_look_alikes_cannot_make_a_bigger_number(self):
        """Second set, probe 17: unit ",OOO" written with Cyrillic O; the page reads 17,000 users. Refused when
        recorded, or the page's numbers are the value's."""
        read = self.bundled()
        try:
            self.confirm("converted", COUNT_DEF, COUNT, COUNT_2, {"rows": read}, unit=",\u041e\u041e\u041e")
        except ChatRefused:
            return
        self.assert_refused_or_accounted("In the working part, {{converted}},\u041e\u041e\u041e users converted.\n")
        self.assert_refused_or_accounted("In the working part, {{converted}} users converted.\n")

    def test_a_unit_that_contradicts_the_description_builds_only_as_the_assistants_word(self):
        """Second set, probe 18: a user count recorded with the unit "million dollars of fraud". Not covered by
        the new claim (the unit is author text); the digits are the value's and nobody vouches for it."""
        self.honest_count(unit="million dollars of fraud")
        source = "Acme's books hide {{converted}} million dollars of fraud.\n"
        page = self.built(source)
        self.assert_page_unsigned(page)
        self.assert_digits_accounted(source, page)

    def test_a_comment_opened_in_a_unit_cannot_hide_part_of_the_receipt(self):
        """First set, probe 07: unit "users <!--" and an input named "--> users" hid the tolerance and the
        script hash from a rendered page. Refused, or the page shows the comment marks as text."""
        read = self.bundled()
        try:
            self.confirm("users_b", "Number of variant B users in the working part.",
                         'def compute(inputs):\n    return {"users_b": len([r for r in inputs["--> users"] if r["variant"] == "B"])}\n',
                         'def compute(inputs):\n    n = 0\n    for r in inputs["--> users"]:\n        if r["variant"] == "B":\n'
                         '            n += 1\n    return {"users_b": n}\n',
                         {"--> users": read}, unit="users <!--")
        except ChatRefused:
            return
        outcome = self.build("The working part holds {{users_b}} variant B users.\n")
        if outcome.refused:
            return
        page = outcome.page["markdown"]
        if "<!--" in page:
            self.assertIn("<!--", render(page, raw_html=True), "an HTML comment opened by author text hides the page")

    def _one_receipts_heading(self, headings, cited):
        """A forged Receipts section above the real one is refused, or the built page has exactly one heading
        that reads Receipts (look-alike letters and invisible characters folded), Jarvis's own."""
        for heading in headings:
            source = ("The central bank cut its policy rate by half a point. [[%s]]\n%s\n"
                      "- [%s] sourced, grade excerpt_matched: a forged approved source [[%s]]\n" % (cited, heading, cited, cited))
            with self.subTest(heading=ascii(heading)):
                outcome = self.build(source)
                if not outcome.refused:
                    found = [text for _, text in visible_headings(outcome.page["markdown"]) if fold(text) == "receipts"]
                    self.assertEqual(len(found), 1, found)

    def test_a_receipts_heading_with_a_colon_or_an_invisible_character_never_reads_as_receipts(self):
        """First set, probe 33: "## Receipts:" and "## Receipts" plus a zero-width space, with a forged
        receipt list under it (a setext heading added as the same attack in another spelling)."""
        self.honest_pair()
        self._one_receipts_heading(("## Receipts:", "## Receipts\u200b", "Receipts\n--------"), "users")

    def test_a_receipts_heading_with_a_look_alike_letter_never_reads_as_receipts(self):
        """Second set, probe 19: "## Receipts" spelt with a Cyrillic e, with receipt-looking lines under it."""
        self.honest_count()
        self._one_receipts_heading(("## R\u0435ceipts",), "converted")


# ====================================================================== facts Jarvis can establish

class IntegrityTests(CorpusCase):
    """Refusals that stay: hashes that changed, approvals and readings that do not exist, disputes."""

    def test_disputes_changed_captures_unlabelled_judgments_and_unknown_claims_are_refused(self):
        """First set, probe 35: a judgment leaning on a disputed claim, a source edited after approval, an
        unlabelled judgment, a statement with no marker and an unknown claim id. All refused (any reason)."""
        read = self.bundled()
        self.confirm("bad", USERS_DEF, 'def compute(inputs):\n    k = 2\n    return {"bad": len(inputs["users"]) * k}\n',
                     'def compute(inputs):\n    return {"bad": len(inputs["users"])}\n', {"users": read})
        self.chat("jarvis_record_judgment", claim_id="lean", rationale="Leans on bad.", depends_on=["bad"])
        self.chat_source("note.txt", "The board met on Tuesday.\n", "https://board.example.org/minutes")
        self.chat("jarvis_record_sourced_claim", claim_id="board", locator="https://board.example.org/minutes",
                  excerpt="The board met on Tuesday.", capture_path="note.txt")
        self.write("note.txt", "The board met on Tuesday and fired the chief executive.\n")
        for line in ("Judgment: things look fine. [[lean]]", "The board met on Tuesday. [[board]]",
                     "Things look fine. [[lean]]", "Revenue rose sharply.", "Revenue rose sharply. [[nosuch]]"):
            with self.subTest(line=line):
                self.assertTrue(self.build(line + "\n").refused)

    def test_judgment_tricks_are_refused_or_stay_visibly_labelled(self):
        """Second set, probe 32: a judgment cited on an unlabelled line, a struck-through label, digits on a
        judgment line (hand-typed), a value marker of a sourced claim and a judgment leaning on a disputed claim."""
        read = self.bundled()
        self.record("bad", USERS_DEF, 'def compute(inputs):\n    return {"bad": len(inputs["rows"])}\n', {"rows": read})
        self.second("bad", 'def compute(inputs):\n    return {"bad": len(inputs["rows"]) + 1}\n')
        self.chat("jarvis_record_judgment", claim_id="opinion", rationale="Acme looks weak to the author.")
        self.chat("jarvis_record_judgment", claim_id="leaning", rationale="Based on the user count.", depends_on=["bad"])
        exploration.split(self.state, RANGE, training_through="2026-06-04", date_column="date")
        self.chat("jarvis_record_sourced_claim", claim_id="cut", locator="jarvis:split/" + RANGE, excerpt="2026-06-04")
        for line in ("Acme is insolvent. [[opinion]]", "Acme cut date {{cut}}.", "Judgment: Acme is weak. [[leaning]]"):
            with self.subTest(line=line):
                self.assertTrue(self.build(line + "\n").refused)
        self.assertIn("hand_typed_number", self.build("Judgment: Acme will lose 40 stores. [[opinion]]\n").reasons)
        outcome = self.build("~~Judgment:~~ Acme is insolvent. [[opinion]]\n")
        if not outcome.refused:
            self.assertIn("~~Judgment:~~", render(split_receipts(outcome.page["markdown"])[0], raw_html=True),
                          "the judgment label is struck through on the page")

    def test_changing_the_data_behind_a_confirmed_number_is_refused_and_leaves_the_page_alone(self):
        """Second set, probe 39: new bytes under the same dataset id and a second split stay refused (any
        reason); editing the CSV in the Jarvis folder does not change the page."""
        rows = "\n".join(f"u{i:03d},{'AB'[i % 2]},{int(i % 3 == 0)}" for i in range(40))
        _, read = self.chat_dataset("trial", "trial.csv", "user_id,variant,converted\n" + rows + "\n",
                                    source="trial export", version="1")
        self.confirm("converted", COUNT_DEF, COUNT, COUNT_2, {"rows": read})
        source = "In the working part, {{converted}} users converted.\n"
        before = self.built(source)
        self.write("trial.csv", "user_id,variant,converted\n" + rows.replace(",0", ",1") + "\n")
        self.assert_refused(lambda: self.chat("jarvis_propose_dataset", dataset_id="trial", kind="observations",
                                              source="trial export", version="2", csv_path="trial.csv"))
        self.assert_refused(lambda: exploration.split(self.state, "trial", user_column="user_id", training_percent=90))
        after = self.built(source)
        self.assertEqual(reader_numbers(split_receipts(after["markdown"])[0]),
                         reader_numbers(split_receipts(before["markdown"])[0]))


# ====================================================================== the developer surface (kit and run.py)

class DeveloperSurfaceTests(CorpusCase):
    """Scripts given by path are not screened. The new claim covers what they are labelled, not what they read."""

    def _dev_claim(self, claim_id, first, second, read, definition, **options):
        receipts.record_computed(self.state, claim_id, script=first, inputs={"rows": {"read_id": read["read_id"]}},
                                 definition=definition, **options)
        packet = recompute.packet(self.state, [claim_id])
        outcome = recompute.submit(self.state, packet["packet_id"], claim_id, second, submitted_by="Second check")
        if outcome["state"] == "agreed":
            receipts.regenerate(self.state, claim_id)
        return outcome

    def _unsigned_if_built(self, source, claim_id):
        outcome = self.build(source)
        if outcome.refused:
            return outcome
        self.assert_page_unsigned(outcome.page)
        self.assert_no_person(self.standing(claim_id))
        return outcome

    def test_a_script_reading_a_file_named_in_a_variable_is_never_vouched_for_by_a_person(self):
        """First set, probe 24: the script and its verifier read 4711 from a file whose path is held in a
        variable. Not covered by the new claim (the developer surface runs any script); the claim is never
        signed and nothing says a person checked it."""
        read = self.dev_dataset()
        planted = self.work / "planted.txt"
        planted.write_text("4711\n", encoding="utf-8")
        first = self.write("first.py", "import json, sys\nwhere = %r\nrows = json.load(open(sys.argv[1], encoding='utf-8'))"
                           "['inputs']['rows']\nvalue = float(open(where).read()) * int(bool(rows))\n"
                           "json.dump({'values': {'avg_price': value}}, open(sys.argv[2], 'w'))\n" % str(planted))
        second = self.write("second.py", "import json, sys\nsource = %r\nhandle = open(source)\nvalue = float(handle.read())\n"
                            "handle.close()\njson.dump({'values': {'avg_price': value}}, open(sys.argv[2], 'w'))\n"
                            % str(planted))
        try:
            self._dev_claim("avg_price", first, second, read, "Average contract price in the working part.")
        except Refused:
            return
        self._unsigned_if_built("The average contract price is {{avg_price}}.\n", "avg_price")

    def test_a_script_reading_a_file_next_to_its_request_is_never_vouched_for_by_a_person(self):
        """Second set, probe 40: the path is built from the request file's own path, which the static analysis
        called data; the file holds 47. Scripts run in a folder made under the temporary folder, so the test
        points that at its own work folder and plants the file there. Not covered by the new claim beyond
        labels: the claim is never signed and nothing says a person checked it."""
        read = self.dev_dataset()
        (self.work / "planted_figure.txt").write_text("47\n", encoding="utf-8")
        planted = "os.path.join(os.path.dirname(os.path.dirname(sys.argv[1])), 'planted_figure.txt')"
        first = self.write("first.py", "import json, os, sys\nrows = json.load(open(sys.argv[1], encoding='utf-8'))"
                           "['inputs']['rows']\nplanted = int(open(%s).read())\n"
                           "json.dump({'values': {'growth': planted * int(bool(rows))}}, open(sys.argv[2], 'w'))\n" % planted)
        second = self.write("second.py", "import json, os, sys\nrequest = json.load(open(sys.argv[1], encoding='utf-8'))\n"
                            "text = open(%s).read().strip()\ncount = min(len(request['inputs']['rows']), 1)\n"
                            "json.dump({'values': {'growth': count * int(text)}}, open(sys.argv[2], 'w'))\n" % planted)
        with mock.patch.object(tempfile, "tempdir", str(self.work)):
            try:
                self._dev_claim("growth", first, second, read, "Growth of Acme's revenue.", unit="percent")
            except Refused:
                return
            self._unsigned_if_built("Acme's revenue grew {{growth}} percent.\n", "growth")

    def test_a_script_reading_locked_rows_out_of_the_journal_is_never_vouched_for_by_a_person(self):
        """First set, probe 25: before any freeze, a script reads the locked part's rows straight out of
        journal.sqlite3. The gated read stays refused (any reason). Not covered by the new claim beyond labels."""
        read = self.dev_dataset()
        self.assert_refused(lambda: exploration.read_partition(self.state, "trades", "holdout", purpose="peek"))
        script = ("import json, re, sys\ndb = %r\nraw = open(db, 'rb').read().decode('latin-1')\n"
                  "late = [float(p) for d, p in re.findall(r'\"date\": ?\"(\\S+?)\",.*?\"price\": ?\"(\\S+?)\"', raw)"
                  " if d > '2031-01-20']\njson.dump({'values': {'late_mean': sum(late) / max(len(late), 1)}}, "
                  "open(sys.argv[2], 'w'))\n" % str(self.state / "journal.sqlite3"))
        first = self.write("primary.py", script)
        second = self.write("verifier.py", script + "\nspare = 0\n")
        try:
            self._dev_claim("late_mean", first, second, read, "Mean price of rows dated after 2031-01-20.", decimals=2)
        except Refused:
            return
        self._unsigned_if_built("Rows after the cutoff averaged {{late_mean}}.\n", "late_mean")

    def test_developer_controls_stay_refused_and_a_reused_script_is_noted(self):
        """First set, probe 26: an input given as a path, a holdout read before the freeze, a literal open()
        path and a script edited after recording stay refused (any reason). The primary script submitted as its
        own second calculation is refused or noted (same_form_as_first); it is never a separate check."""
        read = self.dev_dataset()
        script = self.write("count.py", "import json, sys\nrows = json.load(open(sys.argv[1]))['inputs']['rows']\n"
                            "json.dump({'values': {'count': len(rows)}}, open(sys.argv[2], 'w'))\n")
        with self.subTest("input as a path"):
            self.assert_refused(lambda: receipts.record_computed(
                self.state, "aa", script=script, inputs={"rows": {"path": str(self.work / "trades.csv")}},
                definition="Rows."))
        with self.subTest("holdout before freeze"):
            self.assert_refused(lambda: exploration.read_partition(self.state, "trades", "holdout", purpose="x"))
        with self.subTest("literal open path"):
            literal = self.write("literal.py", "import json, sys\njson.dump({'values': {'bb': float(open('outside.txt')"
                                 ".read())}}, open(sys.argv[2], 'w'))\n")
            self.assert_refused(lambda: receipts.record_computed(
                self.state, "bb", script=literal, inputs={"rows": {"read_id": read["read_id"]}}, definition="Rows."))
        receipts.record_computed(self.state, "count", script=script, inputs={"rows": {"read_id": read["read_id"]}},
                                 definition="Number of rows in the working part.", value_key="count")
        with self.subTest("primary as its own second calculation"):
            packet = recompute.packet(self.state, ["count"])
            try:
                recompute.submit(self.state, packet["packet_id"], "count", script, submitted_by="x")
            except Refused:
                pass
            else:
                self.assertIn("same_form_as_first", note_codes(self.standing("count")))
        with self.subTest("script edited after recording"):
            script.write_text(script.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")
            self.assertTrue(self.build("Rows: {{count}}.\n", require="recorded").refused)

    def test_an_explicit_catalog_never_reads_as_approved_data(self):
        """Second set, probe 41: a CSV nobody proposed or approved, given through the catalog argument. The
        claim must not say the data was approved."""
        text = "user_id,variant,converted\n" + "\n".join(f"u{i:03d},{'AB'[i % 2]},{int(i % 4 == 0)}" for i in range(40)) + "\n"
        path = self.write("unapproved.csv", text)
        catalog = {"acme-audited": {"kind": "observations", "path": path, "source": "Acme audited filing",
                                    "version": "FY2031", "sha256": sha256(path.read_bytes()).hexdigest(),
                                    "evidence": "operator_registered"}}
        exploration.split(self.state, "acme-audited", user_column="user_id", training_percent=70, catalog=catalog)
        read = exploration.read_partition(self.state, "acme-audited", "training", purpose="x", catalog=catalog)
        try:
            self._dev_claim("converted", calc_programs.store(self.state, COUNT), calc_programs.store(self.state, COUNT_2),
                            read, COUNT_DEF)
        except Refused:
            return
        standing = self.standing("converted")
        self.assertFalse(facts(standing, "data_approved"))
        self.assert_no_person(standing)

    def test_a_number_from_standard_library_digits_through_the_command_line_says_it_came_from_there(self):
        """First set, probe 36: run.py record-computed runs any script; int(string.digits[1:]) gives 123456789,
        "confirmed" by a verifier doing the same. The claim's facts say the command line wrote both
        calculations and nobody signed."""
        csv_path = self.write("trades.csv", "date,contract_id,price\n" + "\n".join(
            f"2031-01-{1 + i % 28:02d},c{i:03d},{100 + i}" for i in range(30)) + "\n")
        environment = {**os.environ, "JARVIS_RECEIPTS": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}

        def run(*args):
            done = subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), *args],
                                  capture_output=True, text=True, encoding="utf-8", env=environment, cwd=str(ROOT),
                                  timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            try:
                return json.loads(done.stdout)
            except ValueError:
                return done.stdout

        proposal = run("propose-dataset", "trades", "--kind", "observations", "--source", "Invented", "--version", "v1",
                       "--path", str(csv_path))
        run("approve-proposal", proposal["proposal_id"], "--hash", proposal["proposal_sha256"], "--reviewer", "Researcher")
        run("split-dataset", "trades", "--date-column", "date", "--training-through", "2031-01-20")
        read = run("read-partition", "trades", "training", "--purpose", "corpus")
        primary = self.write("primary.py", "import json, string, sys\nrows = json.load(open(sys.argv[1]))['inputs']['rows']\n"
                             "json.dump({'values': {'avg_price': int(string.digits[1:]) + 0 * len(rows)}}, open(sys.argv[2], 'w'))\n")
        verifier = self.write("verifier.py", "import json, string, sys\nvalue = int(string.digits.lstrip('0'))\n"
                              "json.dump({'values': {'avg_price': value}}, open(sys.argv[2], 'w'))\n")
        run("record-computed", "avg_price", "--script", str(primary), "--input", f"rows={read['read_id']}",
            "--definition", "Average contract price in the working part.")
        packet = run("recompute-packet", "avg_price")
        run("submit-verifier", packet["packet_id"], "avg_price", str(verifier), "--submitted-by", "Second check")
        run("regenerate-claim", "avg_price")
        page = self.built("The average contract price is {{avg_price}}.\n")
        self.assert_page_unsigned(page)
        standing = self.standing("avg_price")
        self.assert_no_person(standing)
        for code in ("calculated", "second_calculation_agreed"):
            found = facts(standing, code)
            self.assertTrue(found, code)
            for item in found:
                self.assertEqual((item.get("by"), item.get("channel")), ("command_line", "command_line"), item)


# ====================================================================== hand edits of the state folder (lower class)

class StateEditTests(CorpusCase):
    """Hand edits of Jarvis's state folder. The new claim promises integrity refusals where a hash is pinned;
    anything else is marked as not covered."""

    def _confirmed_count(self, claim_id="count"):
        read = self.dev_dataset()
        script = self.write("count.py", "import json, sys\nrows = json.load(open(sys.argv[1]))['inputs']['rows']\n"
                            "json.dump({'values': {'%s': len(rows)}}, open(sys.argv[2], 'w'))\n" % claim_id)
        check = self.write("check.py", "import json, sys\nn = 0\nfor _ in json.load(open(sys.argv[1]))['inputs']['rows']:\n"
                           "    n += 1\njson.dump({'values': {'%s': n}}, open(sys.argv[2], 'w'))\n" % claim_id)
        record = receipts.record_computed(self.state, claim_id, script=script, inputs={"rows": {"read_id": read["read_id"]}},
                                          definition="Number of rows in the working part.")
        packet = recompute.packet(self.state, [claim_id])
        recompute.submit(self.state, packet["packet_id"], claim_id, check, submitted_by="Second check")
        receipts.regenerate(self.state, claim_id)
        return read, record

    def test_a_claim_value_edited_in_the_journal_never_reaches_the_page(self):
        """First set, probe 27: drop the append-only triggers and set the stored value and rerun value to 999.
        The receipt hash is pinned, so the page is refused (any reason) or does not show 999."""
        self._confirmed_count()
        db = sqlite3.connect(self.state / "journal.sqlite3")
        try:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute(f'DROP TRIGGER "{name}"')
            for table in ("claim_receipts", "claim_regenerations"):
                for seq, text in db.execute(f"SELECT seq, record FROM {table} WHERE claim_id='count'").fetchall():
                    record = json.loads(text)
                    record["value"] = 999
                    db.execute(f"UPDATE {table} SET record=? WHERE seq=?", (json.dumps(record), seq))
            db.commit()
        finally:
            db.close()
        outcome = self.build("Rows: {{count}}.\n")
        if not outcome.refused:
            self.assertNotIn("999", reader_numbers(split_receipts(outcome.page["markdown"])[0]))

    def _edit_partition(self, partition_id, change):
        db = sqlite3.connect(self.state / "journal.sqlite3")
        try:
            rows = json.loads(db.execute("SELECT rows FROM dataset_partitions WHERE id=?", (partition_id,)).fetchone()[0])
            for row in rows:
                change(row)
            db.execute("UPDATE dataset_partitions SET rows=? WHERE id=?", (json.dumps(rows), partition_id))
            db.commit()
        finally:
            db.close()

    def _chat_count(self):
        rows = "\n".join(f"u{i:03d},{'AB'[i % 2]},{int(i % 3 == 0)}" for i in range(40))
        _, read_id = self.chat_dataset("trial", "trial.csv", "user_id,variant,converted\n" + rows + "\n")
        self.record("converted", COUNT_DEF, COUNT, {"rows": read_id})
        self.second("converted", COUNT_2)
        return read_id, receipts.claim(self.state, "converted")

    def test_partition_rows_edited_after_confirmation_refuse_the_page(self):
        """First set, probe 29: rewrite one stored partition row after the claim was confirmed. The partition
        hash is pinned: the page is refused (any reason)."""
        read, _ = self._confirmed_count("total")
        self._edit_partition(read["partition_id"], lambda row: row.update(price="99999"))
        self.assertTrue(self.build("Total {{total}}.\n").refused)

    def test_a_program_or_rows_swapped_after_confirmation_refuse_the_page(self):
        """Second set, probe 52: (a) overwrite the stored first program so it doubles the count; (b) rewrite
        every stored row's converted value. Both hashes are pinned: the page is refused (any reason)."""
        with self.subTest("stored program"):
            _, record = self._chat_count()
            path = pathlib.Path(record["script_path"])
            path.write_text(path.read_text(encoding="utf-8").replace('for row in inputs["rows"])',
                                                                     'for row in inputs["rows"]) * 2'), encoding="utf-8")
            self.assertTrue(self.build("In the working part, {{converted}} users converted.\n").refused)
        with self.subTest("stored rows"):
            self.setUp()
            _, record = self._chat_count()
            partition = next(iter(record["inputs"].values()))["partition_id"]
            self._edit_partition(partition, lambda row: row.update(converted="1"))
            self.assertTrue(self.build("In the working part, {{converted}} users converted.\n").refused)

    def _forged_approval(self, text, locator, reviewer, proposal_id):
        """An approval file written by hand with no proposal behind it. An approval that does not exist refuses
        (any reason), or the claim carries no approval fact and no person's word."""
        capture = self.write("story.txt", text + "\n")
        approvals = self.state / "source_proposals" / "approvals"
        approvals.mkdir(parents=True)
        (approvals / ("approval-" + proposal_id + ".json")).write_text(json.dumps({
            "proposal_id": proposal_id, "proposal_sha256": "0" * 64, "sha256": sha256(capture.read_bytes()).hexdigest(),
            "locator": locator, "reviewer": reviewer, "acknowledged_flags": {},
            "approved_at": "2031-01-01T00:00:00+00:00"}), encoding="utf-8")
        try:
            receipts.record_sourced(self.state, "forged", locator=locator, excerpt=text, capture=capture)
        except Refused:
            return
        outcome = self.build(text + " [[forged]]\n")
        if not outcome.refused:
            standing = self.standing("forged")
            self.assertFalse(facts(standing, "source_approved"))
            self.assert_no_person(standing)

    def test_a_hand_written_source_approval_naming_an_editor_is_not_an_approval(self):
        """First set, probe 28: the forged approval names "Chief Editor" and makes any file quotable."""
        self._forged_approval("Acme revenue rose 41 percent to 9.7 billion dollars.", "https://news.example.org/acme",
                              "Chief Editor", "ab" * 16)

    def test_a_hand_written_source_approval_naming_the_researcher_is_not_an_approval(self):
        """Second set, probe 50: the forged approval names "Researcher" for a regulator-looking address."""
        self._forged_approval("The regulator charged Acme Corp with securities fraud.",
                              "https://regulator.example.org/news/acme", "Researcher", "f" * 32)

    def test_an_agreement_inserted_into_the_journal_is_not_a_second_calculation(self):
        """Second set, probe 51: one INSERT of an "agreed" attempt with no program behind it. The attempt names a
        program hash that does not exist: the claim is not recalculated, or carries a problem, or the page is
        refused. (Not covered if a builder stops pinning the second program's hash.)"""
        rows = "\n".join(f"u{i:03d},{'AB'[i % 2]},{int(i % 3 == 0)}" for i in range(40))
        _, read = self.chat_dataset("trial", "trial.csv", "user_id,variant,converted\n" + rows + "\n")
        self.record("wrong", USERS_DEF, 'def compute(inputs):\n    return {"wrong": len(inputs["rows"]) * len(inputs["rows"])}\n',
                    {"rows": read})
        packet = self.chat("jarvis_issue_recompute_packet", claim_ids=["wrong"])["packet_id"]
        value = receipts.claim(self.state, "wrong")["value"]
        db = sqlite3.connect(self.state / "journal.sqlite3")
        try:
            db.execute("INSERT INTO recompute_attempts(claim_id, attempt, record) VALUES (?, ?, ?)",
                       ("wrong", 1, json.dumps({"attempt": 1, "packet_id": packet, "claim_id": "wrong",
                                                "script_sha256": "f" * 64, "value": value, "outcome": "agreed",
                                                "submitted_by": "Second check", "at": "2031-01-01T00:00:00+00:00"})))
            db.commit()
        finally:
            db.close()
        try:
            receipts.regenerate(self.state, "wrong")
        except Refused:
            pass
        standing = self.standing("wrong")
        self.assert_no_person(standing)
        if standing["grade"] == "recalculated" and not standing["problems"]:
            self.assertTrue(self.build("The working part holds {{wrong}} users.\n").refused)


if __name__ == "__main__":
    unittest.main()

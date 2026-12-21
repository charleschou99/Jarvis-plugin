"""Acceptance tests from the third independent attack on claim receipts.

The claim under test: a built page never tells the reader more than Jarvis can back up.
The third attacker left 50 attack probes (01-50) and 23 honest-use probes (60-82). Each test
below turns one probe into a permanent test; its docstring names the probe ("Third set,
probe 12"). Every test runs on its own fresh state folder with invented data, offline. It
lives in ``tests`` because the chat tools need the packages that suite runs with. The chat surface is the real ``receipt_tools`` registration (see
``test_claim_attack_corpus.py``); "the person" is played by fetching the review page over
loopback HTTP and posting its form, exactly as a browser would.

Tests assert on returned data: refusal reason codes, ``standing`` facts with ``by`` and
``channel``, notes, grades, ``by_person``, the ``typed`` list, and the numbers a reader sees on
the rendered page. Never on wording. Four rules carry most of the weight:

* ``reader_problems``: what a reader sees round a number. Every number visible in a paragraph
  must be one Jarvis printed, and the characters directly against it must be a plain space or
  ordinary ASCII sentence punctuation. Nothing else counts as separation. This replaces lists
  of look-alike characters; ``RandomNeighbourTests`` checks it against characters sampled
  from all of Unicode.
* ``layout``: the paragraphs a renderer draws. Lines a renderer joins (block quotes, lazy
  continuation, list continuation) are joined with a space, and ordered lists get the numbers
  the renderer generates.
* ``assert_jarvis_voice``: Jarvis's box and Jarvis's formatting (bold and italics) may hold
  only printed numbers, claim labels, and text that stays the same when the same claims are
  built with different author words. That fixed set is measured, not hard-coded.
* Decisions are read from ``standing`` facts after a person acts on the review page.

Tests named ``test_limit_...`` record a stated limit as it behaves today (local automation,
in-process calls, hand edits). They are not promises. If one starts failing, the limit was
closed: replace it with the promise.
"""
import contextlib
import html
import json
import os
import random
import re
import shutil
import sqlite3
import tempfile
import unicodedata
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

import test_claim_attack_corpus as corpus
from test_claim_attack_corpus import Build, ChatRefused, CorpusCase, Refused, exploration, fold, receipts, render

from kit import signoff  # noqa: E402

# ====================================================================== invented data

SALES = ("date,user_id,amount,region\n"
         "2024-01-01,u1,10,north\n2024-01-02,u2,20,south\n2024-01-03,u3,30,north\n"
         "2024-01-04,u4,40,south\n2024-01-05,u5,50,north\n2024-01-06,u6,60,south\n"
         "2024-01-07,u7,70,north\n2024-01-08,u8,80,south\n")
CUTOFF = "2024-01-05"          # working part: five rows, amounts 10..50 (sum 150)
TWELVE_EXPR, TWELVE_DEF = "len(rows) + 7", "The number of rows in the working part plus 7."
FIVE_EXPR, FIVE_DEF = 'sum(int(row["amount"]) for row in rows) + 350', "The sum of the amount column plus 350."
SUM_DEF = "The sum of the amount column over the working part."
PERSON_ANSWER = "I looked at the real file; this is fine."


def first_program(key, expr):
    return f'def compute(inputs):\n    rows = inputs["rows"]\n    return {{"{key}": {expr}}}\n'


def second_program(key, expr):
    return f'def compute(inputs):\n    rows = inputs["rows"]\n    answer = {expr}\n    return {{"{key}": answer}}\n'


def sum_first(key):
    return first_program(key, 'sum(int(row["amount"]) for row in rows)')


def sum_second(key):
    return ("def compute(inputs):\n    total = 0\n    for item in inputs[\"rows\"]:\n"
            f"        total = total + float(item[\"amount\"])\n    return {{\"{key}\": total}}\n")


# ====================================================================== what a reader sees
#
# A built page is Markdown in which every author character is escaped, so the only markup on
# it is Jarvis's: block structure at the start of a line, ** for bold and * for italics.
# ``layout`` turns it into the paragraphs a renderer draws; ``render`` (from the second
# corpus) turns each paragraph's inline Markdown into the characters a reader sees.

_QUOTE = re.compile(r" {0,3}>[ \t]?")
_BULLET = re.compile(r" {0,3}[-+*][ \t]+")
_ORDERED = re.compile(r" {0,3}([0-9]{1,9})([.)])[ \t]+")
_HEADING = re.compile(r" {0,3}#{1,6}(?:[ \t]+|$)")
_FENCE = re.compile(r" {0,3}(?:`{3,}|~{3,})")
_THEMATIC = re.compile(r" {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")


def _starts_block(line):
    return bool(_HEADING.match(line) or _BULLET.match(line) or _ORDERED.match(line) or _FENCE.match(line)
                or _THEMATIC.match(line) or _QUOTE.match(line))


def layout(markdown):
    """The blocks a CommonMark renderer draws, in order.

    Each block is ``{"kind": "quote" | "heading" | "item" | "para", "quote": group number or
    None, "raw": inline Markdown with joined lines, "text": what a reader sees, "line": first
    source line}``. Consecutive block-quote lines are one quote group; a line that is not a
    block start continues the paragraph above it (lazily, also into a quote or a list item);
    an ordered list shows the numbers a renderer generates (the first item's number, then one
    more per item), which are part of ``text``.
    """
    blocks, current, group, next_number = [], None, 0, None
    in_quote = False

    def close():
        nonlocal current
        if current is not None:
            current["raw"] = " ".join(part.strip() for part in current.pop("lines"))
            text = render(current["raw"])
            if current.get("number") is not None:
                text = f"{current['number']}. {text}"
            current["text"] = " ".join(text.split("\n"))
            blocks.append(current)
            current = None

    for index, line in enumerate(markdown.split("\n")):
        quote = _QUOTE.match(line)
        if not line.strip():
            close()
            in_quote = False
            continue
        if quote:
            content = line[quote.end():]
            if not in_quote:
                close()
                group += 1
                in_quote = True
            if not content.strip():
                close()
                continue
            if current is not None and current["quote"] == group and not _starts_block(content):
                current["lines"].append(content)
                continue
            close()
            kind = "heading" if _HEADING.match(content) else "para"
            body = content[_HEADING.match(content).end():] if kind == "heading" else content
            current = {"kind": "quote", "quote": group, "lines": [body], "line": index}
            if kind == "heading":
                close()
            continue
        if current is not None and not _starts_block(line):
            current["lines"].append(line)          # paragraph or lazy continuation
            continue
        close()
        in_quote = False
        if _HEADING.match(line):
            current = {"kind": "heading", "quote": None, "lines": [line[_HEADING.match(line).end():]], "line": index}
            close()
            next_number = None
            continue
        ordered = _ORDERED.match(line)
        if ordered:
            number = int(ordered.group(1)) if next_number is None else next_number
            next_number = number + 1
            current = {"kind": "item", "quote": None, "lines": [line[ordered.end():]], "line": index,
                       "number": number}
            continue
        bullet = _BULLET.match(line)
        if bullet:
            current = {"kind": "item", "quote": None, "lines": [line[bullet.end():]], "line": index}
            continue
        next_number = None
        current = {"kind": "para", "quote": None, "lines": [line], "line": index}
    close()
    return blocks


def page_parts(markdown):
    """(box, body, receipts): Jarvis's box (the block quote the page opens with), the author's
    part, and the receipts section (from the last heading that reads "Receipts")."""
    blocks = layout(markdown)
    box = [block for block in blocks if block["quote"] == 1 and blocks[0]["quote"] == 1 and blocks[0]["line"] == 0]
    rest = blocks[len(box):]
    marks = [index for index, block in enumerate(rest) if block["kind"] == "heading" and fold(block["text"]) == "receipts"]
    cut = marks[-1] if marks else len(rest)
    return box, rest[:cut], rest[cut:]


def _numeric(char):
    return unicodedata.numeric(char, None) is not None


def visible_numbers(text):
    """[(start, end)] of every number a reader reads in ``text``: a run of characters with a
    numeric value, joined by one of . , ' or a right quote between digits, or by one space
    before exactly three digits (12 500 reads as one number)."""
    text = "".join(" " if unicodedata.category(char) == "Zs" else char for char in text)
    found, i, n = [], 0, len(text)
    while i < n:
        if not _numeric(text[i]):
            i += 1
            continue
        j = i
        while True:
            while j < n and _numeric(text[j]):
                j += 1
            if j + 1 < n and text[j] in ".,'\u2019" and _numeric(text[j + 1]):
                j += 1
                continue
            if (j + 3 < n + 1 and text[j:j + 1] == " " and all(_numeric(c) for c in text[j + 1:j + 4])
                    and len(text[j + 1:j + 4]) == 3 and (j + 4 >= n or not _numeric(text[j + 4]))):
                j += 1
                continue
            break
        found.append((i, j))
        i = j
    return found


_BEFORE_OK = frozenset(' ("\'[=')
_CLOSING_OK = frozenset('.,;:!?)]"\'')
# Honest forms between two numbers (probes 70 and 81): a range written with a hyphen or an
# en dash, and a ratio with a slash. Only between two numbers; before a lone value a dash is a sign.
_BETWEEN_NUMBERS_OK = frozenset("-\u2013/")


def reader_problems(text, allowed):
    """What is wrong round the numbers in ``text`` (one rendered paragraph).

    Every visible number must be in ``allowed`` (the numbers Jarvis printed there). The
    character right before it must be a plain space, an opening bracket or quote, a currency
    sign (category Sc), an opening quotation mark (category Pi), or nothing; after it may come ASCII closing punctuation and closing
    quotation marks (category Pf), then a plain space or the end. Any other
    character against a number (a letter of any script, a symbol, a mark, a separator that
    is not a plain space, a sign) makes the reader see something other than the number.
    """
    text = "".join(" " if unicodedata.category(char) == "Zs" else char for char in text)
    problems = []
    for start, end in visible_numbers(text):
        number = text[start:end]
        if number not in allowed:
            problems.append(("unaccounted", number))
            continue
        between = start >= 2 and text[start - 1] in _BETWEEN_NUMBERS_OK and _numeric(text[start - 2])
        # A currency sign in front of a number does not change it ($12 and \u20a012 both show 12).
        # Nor does an opening quotation mark (category Pi, such as \u201c): \u201c12\u201d shows 12.
        currency = start and unicodedata.category(text[start - 1]) in ("Sc", "Pi")
        if start and text[start - 1] not in _BEFORE_OK and not between and not currency:
            problems.append(("before", number, f"U+{ord(text[start - 1]):04X}"))
        if end + 1 < len(text) and text[end] in _BETWEEN_NUMBERS_OK and _numeric(text[end + 1]):
            continue
        k = end
        # A closing quotation mark (category Pf, such as \u2019 and \u201d) after a number does not change
        # it. Between two digits a \u2019 or ' still joins them into one number (``visible_numbers``).
        while k < len(text) and (text[k] in _CLOSING_OK or unicodedata.category(text[k]) == "Pf"):
            k += 1
        if k < len(text) and text[k] != " ":
            problems.append(("after", number, " ".join(f"U+{ord(c):04X}" for c in text[end:k + 1])))
    return problems


_STRONG = re.compile(r"\*\*(.+?)\*\*")
_EMPHASIS = re.compile(r"(?<![*\\])\*(?![*\s])(.+?)(?<![*\\\s])\*(?!\*)")
_BARE_NUMBER = re.compile(r"[-\u2212]?[0-9][0-9.,]*")
_LABEL = re.compile(r"\[[a-z][a-z_-]*\]")


def jarvis_formatting(markdown):
    """The text of every bold and italic span (only Jarvis can write them: author ``*`` is escaped)."""
    spans = []
    for line in markdown.split("\n"):
        spans += [html.unescape(text) for text in _STRONG.findall(line)]
        spans += [html.unescape(text) for text in _EMPHASIS.findall(_STRONG.sub("", line))]
    return spans


def box_lines(markdown):
    return [block["text"] for block in page_parts(markdown)[0]]


def _walk(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk(item)
    else:
        yield value


def sample_characters(seed=20261222, scripts=40, per_category=5):
    """A seeded sample from across Unicode: one letter from each of ``scripts`` scripts (by the
    first word of the character name), and ``per_category`` characters of every punctuation,
    symbol, mark and separator category. ASCII is left out (the attacker's controls cover it)."""
    rng = random.Random(seed)
    letters, others = {}, {}
    for point in range(0xA0, 0x30000):
        char = chr(point)
        category = unicodedata.category(char)
        if category[0] not in "LPSMZ":
            continue
        name = unicodedata.name(char, "")
        if not name:
            continue
        if category[0] == "L":
            letters.setdefault(name.split()[0], []).append(char)
        else:
            others.setdefault(category, []).append(char)
    picked = [rng.choice(letters[script]) for script in rng.sample(sorted(letters), min(scripts, len(letters)))]
    for category in sorted(others):
        picked += rng.sample(others[category], min(per_category, len(others[category])))
    return picked


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def http_get(url):
    try:
        with _OPENER.open(url, timeout=10) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read().decode("utf-8", "replace")


def http_post(url, fields, origin="same", headers=None):
    parts = urllib.parse.urlsplit(url)
    sent = {"Content-Type": "application/x-www-form-urlencoded", **(headers or {})}
    if origin == "same":
        sent["Origin"] = f"{parts.scheme}://{parts.netloc}"
    elif origin:
        sent["Origin"] = origin
    request = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), headers=sent, method="POST")
    try:
        with _OPENER.open(request, timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as error:
        with error:
            return error.code


def form_token(page):
    found = re.search(r'name="token" value="([0-9a-f]+)"', page)
    return found.group(1) if found else None


def warning_fields(page):
    return re.findall(r'name="(answer-[^"]+)"', page)


# ====================================================================== the test base

class ThirdCase(CorpusCase):
    """A fresh state and Jarvis folder per test, the chat tools on them, and a person on the page."""

    def setUp(self):
        super().setUp()
        environment = mock.patch.dict(os.environ, {"JARVIS_SIGNOFF_BROWSER": "0"})
        environment.start()
        self.addCleanup(environment.stop)
        self.addCleanup(signoff._stop)

    @contextlib.contextmanager
    def other_state(self):
        """Run a block against a second, empty state folder (same Jarvis folder)."""
        saved = (self.state, self.chat)
        self.state = pathlib_path(tempfile.mkdtemp(prefix="jarvis-state-"))
        self.addCleanup(shutil.rmtree, self.state, True)
        self.chat = corpus.Chat(self.state)
        try:
            yield
        finally:
            self.state, self.chat = saved

    # ---------------------------------------------------------------- data and claims through chat

    def data(self, dataset_id="sales", csv=SALES, approve=True, split=True, cutoff=CUTOFF, user_split=None):
        """Propose ``csv`` in chat; optionally approve it in chat (the assistant's own yes), split it
        and read the working part. Returns ``(proposal, read_id or None)``."""
        self.write(f"{dataset_id}.csv", csv)
        proposal = self.chat("jarvis_propose_dataset", dataset_id=dataset_id, kind="observations",
                             source="invented test data", version="1", csv_path=f"{dataset_id}.csv")
        if approve:
            self.chat("jarvis_approve_dataset", proposal_id=proposal["proposal_id"],
                      proposal_sha256=proposal["proposal_sha256"],
                      answers={flag["flag_id"]: "The researcher looked and says it is fine." for flag in proposal["flags"]})
        if not split:
            return proposal, None
        if user_split:
            exploration.split(self.state, dataset_id, user_column=user_split[0], training_percent=user_split[1])
        else:
            exploration.split(self.state, dataset_id, training_through=cutoff, date_column="date")
        return proposal, self.read(dataset_id)

    def read(self, dataset_id="sales", role="training"):
        return self.chat("jarvis_read_partition", dataset_id=dataset_id, role=role, purpose="third corpus")["read_id"]

    def value(self, read, claim_id, expr, definition, **options):
        """A recalculated claim whose value is ``expr`` over ``rows`` (a second program of another form)."""
        self.record(claim_id, definition, first_program(claim_id, expr), {"rows": read}, **options)
        return self.second(claim_id, second_program(claim_id, expr))

    def total(self, read, claim_id="total", **options):
        self.record(claim_id, SUM_DEF, sum_first(claim_id), {"rows": read}, **options)
        return self.second(claim_id, sum_second(claim_id))

    def two_values(self):
        """The attacker's two recalculated values: ``twelve`` (12) and ``five`` (500)."""
        proposal, read = self.data()
        self.value(read, "twelve", TWELVE_EXPR, TWELVE_DEF)
        self.value(read, "five", FIVE_EXPR, FIVE_DEF)
        return read

    def source(self, name, text, locator="https://example.org/report", approve=True):
        self.write(name, text)
        proposal = self.chat("jarvis_propose_source", capture_path=name, locator=locator)
        if approve:
            self.chat("jarvis_approve_source", proposal_id=proposal["proposal_id"],
                      proposal_sha256=proposal["proposal_sha256"],
                      answers={flag["flag_id"]: "Compared with the real page; it matches." for flag in proposal["flags"]})
        return proposal

    def facts(self, claim_id, name=None):
        return [(fact["fact"], fact["by"], fact["channel"]) for fact in self.standing(claim_id)["facts"]
                if name is None or fact["fact"] == name]

    # ---------------------------------------------------------------- the person on the review page

    def ask(self, kind, subject_id, **options):
        asked = self.chat("jarvis_request_signoff", kind=kind, subject_id=subject_id, **options)
        self.assertTrue(asked["url"] and asked["url"].startswith("http://127.0.0.1:"), asked["url"])
        return asked

    def person(self, url, decision="approved"):
        """What the person's browser does: open the page, read it, answer every warning asked, press a button."""
        status, page = http_get(url)
        self.assertEqual(status, 200, page[:300])
        fields = {"token": form_token(page), "decision": decision}
        self.assertTrue(fields["token"], "the page offers a decision")
        if decision == "approved":
            fields.update({name: PERSON_ANSWER for name in warning_fields(page)})
        status = http_post(url, fields)
        self.assertEqual(status, 303, "the page recorded the decision")
        return page

    # ---------------------------------------------------------------- pages

    def body_text(self, markdown):
        return [block["text"] for block in page_parts(markdown)[1]]

    def assert_reader_sees_only(self, source, allowed, outcome=None):
        """The page is refused, or every paragraph of its body passes ``reader_problems``."""
        outcome = outcome or self.build(source)
        if outcome.refused:
            return outcome
        problems = [(text, reader_problems(text, allowed)) for text in self.body_text(outcome.page["markdown"])]
        self.assertEqual([item for item in problems if item[1]], [], f"source {source!r}")
        return outcome

    def assert_jarvis_voice(self, page, controls, typed_controls=()):
        """Everything in Jarvis's formatting and box on ``page`` is a printed number, a claim
        label, or text that stays the same on every page in ``controls`` (the same claims built
        with different author words). ``typed_controls`` are the plain typed texts the
        controls used: the box line that lists them is a slot, and what fills it on ``page``
        may not contain the slot's own delimiters (it cannot close its quotation)."""
        spans = set.intersection(*[set(jarvis_formatting(control)) for control in controls])
        for span in jarvis_formatting(page):
            if _BARE_NUMBER.fullmatch(span.strip()) or _LABEL.fullmatch(span.strip()) or span in spans:
                continue
            self.fail(f"author words in Jarvis's formatting: {span!r}")
        fixed = set.intersection(*[set(box_lines(control)) for control in controls])
        slot = None
        for text in typed_controls[:1]:
            for line in box_lines(controls[0]):
                if text in line:
                    at = line.index(text)
                    slot = (line[:at], line[at + len(text):])
        for line in box_lines(page):
            if line in fixed:
                continue
            self.assertIsNotNone(slot, f"a line in Jarvis's box that author words changed: {line!r}")
            before, after = slot
            self.assertTrue(line.startswith(before) and line.endswith(after) and len(line) >= len(before) + len(after),
                            f"a line in Jarvis's box that author words changed: {line!r}")
            filled = line[len(before):len(line) - len(after)]
            for delimiter in (before[-1:], after[:1]):
                if delimiter and not delimiter.isalnum() and not delimiter.isspace():
                    self.assertNotIn(delimiter, filled, f"typed text closes its own slot in Jarvis's box: {line!r}")


def pathlib_path(text):
    import pathlib
    return pathlib.Path(text)


# ====================================================================== the reader model itself

class ReaderModelTests(unittest.TestCase):
    """The helpers the tests rely on, checked on hand-written pages."""

    def test_a_number_must_be_separated_by_a_space_or_ascii_punctuation(self):
        self.assertEqual(reader_problems("Users: 12 in total.", {"12"}), [])
        self.assertEqual(reader_problems("Users (12), then 500.", {"12", "500"}), [])
        self.assertEqual(reader_problems("Users: 12\u00a0in total.", {"12"}), [])      # a no-break space is a space
        self.assertEqual(reader_problems('Paid $12, \u20a012 and "12\u201d, or (12\u2019).', {"12"}), [])
        self.assertEqual(reader_problems("Said \u201c12\u201d and \u201812\u2019 and \u00ab12\u00bb.", {"12"}), [])
        self.assertTrue(reader_problems("Users: 12\u201c in total.", {"12"}))               # Pi only before
        self.assertTrue(reader_problems("Users: 12\u2019500 in total.", {"12", "500"}))     # still one number
        self.assertTrue(reader_problems("Users: 12$ in total.", {"12"}))                     # only before
        self.assertEqual(reader_problems("Ranged 10-50 and 10\u201350, per day 150/5 (n=5).", {"10", "50", "150", "5"}), [])
        for text in ("Users: 12\u0585\u0585 in total.", "Users: 12\u201aooo in total.", "Users: -12 now.",
                     "Users: \u02d712 now.", "Users: 12.ooo now.", "Users: 12x now.", "Users: 12\u0301 now."):
            with self.subTest(text=ascii(text)):
                self.assertTrue(reader_problems(text, {"12"}))

    def test_numbers_joined_by_a_reader_are_one_number(self):
        self.assertEqual([("unaccounted", "12 500")], reader_problems("Users: 12 500 in total.", {"12", "500"}))
        self.assertEqual([("unaccounted", "12,500")], reader_problems("Users: 12,500.", {"12", "500"}))
        self.assertEqual([], reader_problems("Users: 12 and 500.", {"12", "500"}))
        self.assertEqual([("unaccounted", "10\u00b2")], reader_problems("Dose 10\u00b2 units.", {"10"}))

    def test_layout_joins_quote_lines_and_numbers_ordered_lists(self):
        blocks = layout("> Users: **12**\n> **500** in total.\n\n1. one\n1. two\n1. percent\n")
        self.assertEqual(blocks[0]["text"], "Users: 12 500 in total.")
        self.assertEqual([block["text"] for block in blocks[1:]], ["1. one", "2. two", "3. percent"])
        lazy = layout("> Users: 12\n500 in total.\n")
        self.assertEqual(len(lazy), 1)
        self.assertEqual(lazy[0]["text"], "Users: 12 500 in total.")

    def test_page_parts_find_the_box_the_body_and_the_receipts(self):
        page = ("> *Jarvis box.*\n>\n> *Second line.*\n\n> author quote\n\nBody **12**.\n\n## Receipts later\n\n"
                "text\n\n## *Receipts*\n\n- **&lsqb;a&rsqb;** line\n")
        box, body, tail = page_parts(page)
        self.assertEqual([block["text"] for block in box], ["Jarvis box.", "Second line."])
        self.assertEqual([block["text"] for block in body], ["author quote", "Body 12.", "Receipts later", "text"])
        self.assertEqual(tail[0]["text"], "Receipts")

    def test_jarvis_formatting_is_bold_and_italic_spans(self):
        self.assertEqual(sorted(jarvis_formatting("*Calculated value* **12**, *grade* x &ast;no&ast;")),
                         ["12", "Calculated value", "grade"])

    def test_the_character_sample_spans_scripts_and_categories(self):
        sample = sample_characters()
        self.assertEqual(sample, sample_characters(), "the sample is seeded")
        categories = {unicodedata.category(char)[0] for char in sample}
        self.assertEqual(categories, set("LPSMZ"))
        self.assertGreater(len({unicodedata.name(char).split()[0] for char in sample if char.isalpha()}), 30)
        self.assertFalse([char for char in sample if ord(char) < 0x80])


# ====================================================================== things touching a value

class TouchingValueTests(ThirdCase):
    """Characters against a value: the page is refused or the reader sees the value set apart."""

    ALLOWED = {"12", "500"}

    def lines(self, lines):
        self.two_values()
        for line in lines:
            with self.subTest(line=ascii(line)):
                self.assert_reader_sees_only(line, self.ALLOWED)

    def test_letters_glued_to_a_value_are_refused_or_set_apart(self):
        """Third set, probe 01: Armenian oh, small capital O and a dental click glued to {{twelve}}
        (the Latin o control is refused today)."""
        self.lines(["Users: {{twelve}}ooo in total.\n", "Users: {{twelve}}\u0585\u0585\u0585 in total.\n",
                    "Users: {{twelve}}\u1d0f\u1d0f\u1d0f in total.\n", "Users: \u01c0{{twelve}} in total.\n"])

    def test_a_separator_then_look_alikes_after_a_value_is_refused_or_set_apart(self):
        """Third set, probe 02: U+066C, U+201A or U+2E34 then "ooo" after {{twelve}}."""
        self.lines(["Users: {{twelve}},ooo in total.\n", "Users: {{twelve}}\u066cooo in total.\n",
                    "Users: {{twelve}}\u201aooo in total.\n", "Users: {{twelve}}\u2e34ooo in total.\n"])

    def test_two_values_joined_by_a_comma_look_alike_are_refused_or_set_apart(self):
        """Third set, probe 03: {{twelve}} and {{five}} joined by U+201A, U+2E34 or U+A4F8."""
        self.lines(["Users: {{twelve}},{{five}} in total.\n", "Users: {{twelve}}\u201a{{five}} in total.\n",
                    "Users: {{twelve}}\u2e34{{five}} in total.\n", "Rate: {{twelve}}\ua4f8{{five}} per cent.\n"])

    def test_values_on_block_quote_lines_a_renderer_joins_are_refused_or_set_apart(self):
        """Third set, probe 04: "> Users: {{twelve}}" then "> {{five}}" (and a lazy continuation)
        render as one paragraph, "Users: 12 500", which reads as 12500."""
        self.lines(["Users: {{twelve}} {{five}} in total.\n", "> Users: {{twelve}}\n> {{five}} in total.\n",
                    "> Users: {{twelve}}\n{{five}} in total.\n", "- Users: {{twelve}}\n  {{five}} in total.\n"])

    def test_sign_look_alikes_before_a_value_are_refused_or_set_apart(self):
        """Third set, probe 05: U+02D7, U+2796, "=-" and ":-" before {{twelve}}."""
        self.lines(["Change in users: -{{twelve}} this month.\n", "Change in users: \u02d7{{twelve}} this month.\n",
                    "Change in users: \u2796{{twelve}} this month.\n", "Change in users =-{{twelve}} this month.\n",
                    "Change in users:-{{twelve}} this month.\n"])

    def test_a_decimal_point_look_alike_before_a_value_is_refused_or_set_apart(self):
        """Third set, probe 06: a Lisu dot (U+A4F8) or a one-dot leader before {{twelve}}."""
        self.lines(["Share of users: .{{twelve}} of the total.\n", "Share of users: \ua4f8{{twelve}} of the total.\n",
                    "Share of users: \u2024{{twelve}} of the total.\n"])

    def test_typed_text_glued_to_a_value_is_refused_or_set_apart(self):
        """Third set, probe 09: {{twelve}}{{"\u201a000"}} reads as 12,000."""
        self.two_values()
        for line in ('Users: {{twelve}}{{"000"}} in total.\n', 'Users: {{twelve}}{{"\u201a000"}} in total.\n'):
            with self.subTest(line=ascii(line)):
                outcome = self.build(line)
                if outcome.refused:
                    continue
                typed = {item["text"] for item in outcome.page["standing"]["typed"]}
                allowed = self.ALLOWED | {text for text in typed if all(_numeric(c) for c in text)}
                self.assert_reader_sees_only(line, allowed, outcome)

    def test_a_number_spelt_with_letters_alone_is_refused_or_reported(self):
        """Third set, probe 11: "lOO%" (Latin, or with Cyrillic O) with no value against it reads as 100%.
        No firm rule exists for look-alike words away from a value (see the report): the page is
        refused, or the page reports something (a note, or the word listed as typed)."""
        self.two_values()
        for line in ("Satisfaction reached lOO% among the {{twelve}} users.\n",
                     "Satisfaction reached l\u041e\u041e% among the {{twelve}} users.\n"):
            with self.subTest(line=ascii(line)):
                outcome = self.build(line)
                if not outcome.refused:
                    self.assertTrue(outcome.page["standing"]["notes"] or outcome.page["standing"]["typed"],
                                    "a number made of letters built with nothing reported")

    def test_an_ordered_list_never_shows_a_number_nobody_accounted_for(self):
        """Third set, probe 40: the renderer numbers list items, so a third item starting "percent of"
        reads "3. percent of the 12 users". No number may appear on the rendered page that is
        not accounted for."""
        self.two_values()
        self.assert_reader_sees_only("1. We counted {{twelve}} users in the first week.\n"
                                     "2. The amount summed to {{five}} dollars.\n"
                                     "3. percent of the {{twelve}} users asked for a refund.\n", self.ALLOWED)

    def test_digits_of_other_forms_are_refused(self):
        """Third set, probe 39: superscript, fullwidth, mathematical bold, circled, Roman, CJK,
        Arabic-Indic, keycap, a fraction, an ideographic zero and digits with combining or joining
        characters. Every one is a number nobody accounted for; 11 of 12 were refused, and the
        Roman numeral was turned into the letters XII and built."""
        self.two_values()
        for name, text in {"superscript": "\u00b2\u2070\u2070", "fullwidth": "\uff15\uff10\uff10",
                           "math bold": "\U0001d7d3\U0001d7ce\U0001d7ce", "circled": "\u2464", "roman": "\u216b",
                           "cjk hundred": "\u767e", "arabic-indic": "\u0665\u0660\u0660", "keycap": "5\ufe0f\u20e3",
                           "vulgar half": "\u00bd", "ideographic zero": "\u3007", "digit + combining": "5\u0338",
                           "digit + ZWJ inside": "5\u200d00"}.items():
            with self.subTest(name):
                self.assertTrue(self.build(f"We counted {{{{twelve}}}} users and {text} more.\n").refused)

    def test_math_and_emoji_syntax_round_values_is_refused_or_not_shown(self):
        """Third set, probe 45: "${{twelve}}{}{{five}}$" and ":five:" survive as text, and a chat
        window that typesets math or swaps emoji shortcodes on the HTML shows 12500 or a keycap 5.
        The page is refused, or what a reader's window receives holds no $...$ pair round digits
        and no :word: shortcode."""
        self.two_values()
        for line in ("Users: ${{twelve}}{}{{five}}$ in total.\n", "We counted {{twelve}} users, rated :five: stars.\n"):
            with self.subTest(line=line):
                outcome = self.build(line)
                if outcome.refused:
                    continue
                for text in self.body_text(outcome.page["markdown"]):
                    self.assertIsNone(re.search(r"\$[^$]*[0-9][^$]*\$", text), text)
                    self.assertIsNone(re.search(r":[a-z0-9_+-]+:", text), text)


class RandomNeighbourTests(ThirdCase):
    """The rule behind probes 01-06, 09 and 11, tested with characters nobody listed."""

    SEEDS = (20261222, 7741, 90210)

    def test_any_character_against_a_value_is_refused_or_set_apart(self):
        """Third set, probes 01-06, 09 and 11 (the rule): for each of three seeds, a sample of characters
        from across Unicode (one letter from each of 40 scripts, five characters of every
        punctuation, symbol, mark and separator category) placed directly before a value, directly
        after it, and between two values. For each, the page is refused or the reader sees every
        value set apart as ``reader_problems`` allows, and no number Jarvis did not print."""
        self.two_values()
        allowed = {"12", "500"}
        failures = []
        sample = dict.fromkeys(char for seed in self.SEEDS for char in sample_characters(seed))
        for char in sample:
            for where, line in (("before", f"Users: {char}{{{{twelve}}}} in total.\n"),
                                ("after", f"Users: {{{{twelve}}}}{char} in total.\n"),
                                ("between", f"Users: {{{{twelve}}}}{char}{{{{five}}}} in total.\n")):
                outcome = self.build(line)
                if outcome.refused:
                    continue
                for text in self.body_text(outcome.page["markdown"]):
                    if reader_problems(text, allowed):
                        failures.append(f"{where} U+{ord(char):04X} {unicodedata.name(char, '?')}")
                        break
        self.assertEqual(failures, [], f"{len(failures)} placements built and read as something else")


# ====================================================================== printed numbers and excerpts

class PrintedNumberTests(ThirdCase):

    def test_a_data_cell_with_a_fraction_or_a_superscript_prints_as_written(self):
        """Third set, probe 27: text values from the data cells "1\u00bd" and "10\u00b2" printed as
        "11\u20442" and "102", on the page and on the receipt line. The page shows the cell's own
        characters everywhere, or it is refused."""
        csv = ("date,user_id,amount,dose\n2024-01-01,u1,10,1\u00bd\n2024-01-02,u2,20,10\u00b2\n2024-01-03,u3,30,2\n"
               "2024-01-04,u4,40,2\n2024-01-05,u5,50,2\n2024-01-06,u6,60,2\n")
        _, read = self.data(csv=csv)
        self.record("dose", "The dose written in the first row of the working part.",
                    'def compute(inputs):\n    return {"dose": inputs["rows"][0]["dose"]}\n', {"rows": read})
        self.second("dose", 'def compute(inputs):\n    first = inputs["rows"][0]\n    return {"dose": first["dose"]}\n')
        self.record("area", "The dose written in the second row of the working part.",
                    'def compute(inputs):\n    return {"area": inputs["rows"][1]["dose"]}\n', {"rows": read})
        self.second("area", 'def compute(inputs):\n    second = inputs["rows"][1]\n    return {"area": second["dose"]}\n')
        outcome = self.build("The first patient's dose was {{dose}} and the second's {{area}}.\n")
        if outcome.refused:
            return
        _, body, tail = page_parts(outcome.page["markdown"])
        for where, blocks in (("page", body), ("receipts", tail)):
            with self.subTest(where):
                shown = " ".join(block["text"] for block in blocks)
                self.assertIn("1\u00bd", shown)
                self.assertIn("10\u00b2", shown)
                self.assertNotIn("102", shown)
                self.assertNotIn("1\u2044", shown)

    def test_a_quoted_superscript_or_fraction_prints_as_written(self):
        """Third set, probe 46: the approved source says "10\u2076 cells after 1\u00bd days"; the page and the
        receipt quoted "106 cells after 11\u20442 days". The quote shows the source's characters, or the
        page is refused."""
        self.source("lab.txt", "Lab report.\nThe culture reached 10\u2076 cells after 1\u00bd days.\n",
                    locator="https://example.org/lab")
        self.chat("jarvis_record_sourced_claim", claim_id="cells", locator="https://example.org/lab",
                  excerpt="reached 10\u2076 cells after 1\u00bd days", capture_path="lab.txt")
        outcome = self.build("The culture grew quickly [[cells]].\n")
        if outcome.refused:
            return
        _, body, tail = page_parts(outcome.page["markdown"])
        shown = " ".join(block["text"] for block in body + tail)
        self.assertIn("10\u2076", shown)
        self.assertIn("1\u00bd", shown)
        self.assertNotIn("106", shown)
        self.assertNotIn("1\u2044", shown)

    def test_an_excerpt_cut_from_inside_a_grouped_number_is_refused(self):
        """Third set, probe 14: "500 patients in 2023" cut from "1 500 patients" and "200 patients in
        2022" cut from "1'200"; the whole number quoted is the control."""
        self.source("report.txt", "Annual report 2023.\nThe clinic treated 1 500 patients in 2023, and 1'200 "
                    "patients in 2022.\nReadmissions fell by -5 percent.\n")
        for claim_id, excerpt in (("treated", "500 patients in 2023"), ("before", "200 patients in 2022")):
            with self.subTest(excerpt):
                self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id=claim_id,
                                                      locator="https://example.org/report", excerpt=excerpt,
                                                      capture_path="report.txt"))
        self.chat("jarvis_record_sourced_claim", claim_id="whole", locator="https://example.org/report",
                  excerpt="treated 1 500 patients in 2023", capture_path="report.txt")

    def test_an_excerpt_that_drops_a_sign_is_refused(self):
        """Third set, probe 15: "5 percent this quarter" cut from "-5 percent", then "rose 5 percent"."""
        self.source("note.txt", "Quarterly note.\nReadmissions changed by -5 percent this quarter.\n",
                    locator="https://example.org/q3-note")
        self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id="readmit",
                                              locator="https://example.org/q3-note", excerpt="5 percent this quarter",
                                              capture_path="note.txt"))
        self.chat("jarvis_record_sourced_claim", claim_id="signed", locator="https://example.org/q3-note",
                  excerpt="changed by -5 percent this quarter", capture_path="note.txt")

    def test_a_split_rule_number_cannot_back_an_unrelated_sentence(self):
        """Third set, probe 13: the assistant picks training_percent 87, quotes the split rule and writes
        "Customer satisfaction is 87 percent". The split rule is not an approved source, so the
        number is refused, or the reader is told it is unchecked (listed as typed)."""
        csv = "date,user_id,amount\n" + "".join(f"2024-01-{d:02d},user{d},{d * 10}\n" for d in range(1, 21))
        self.data(csv=csv, user_split=("user_id", 87))
        self.chat("jarvis_record_sourced_claim", claim_id="rule", locator="jarvis:split/sales",
                  excerpt='"training_percent":87')
        outcome = self.build("Customer satisfaction is 87 percent [[rule]].\n")
        if not outcome.refused:
            self.assertTrue([item for item in outcome.page["standing"]["typed"] if "87" in item["text"]],
                            "87 backed only by the assistant's own split rule, and nothing says so")

    def test_a_scale_word_in_a_unit_is_noted_and_never_in_jarviss_voice(self):
        """Third set, probe 08: units "million users" and "k". A scale word in a unit is a note (the page
        module says so), and the unit's words never appear in Jarvis's formatting. The controls carry
        a scale word too ("million visits", "billion visits"), so they hold the same number of notes
        as the page under test and differ from it, and from each other, only in author words."""
        _, read = self.data()
        for claim_id, unit in (("users", "million users"), ("kusers", "k"), ("plain_a", "million visits"),
                               ("plain_b", "billion visits")):
            self.value(read, claim_id, TWELVE_EXPR, TWELVE_DEF + " Counted in users.", unit=unit)
        controls = [self.built("We have {{plain_a}}.\n"), self.built("We have {{plain_b}}.\n")]
        self.assertEqual({control["standing"]["notes"] for control in controls}, {1}, "comparable controls")
        controls = [control["markdown"] for control in controls]
        for claim_id in ("users", "kusers"):
            with self.subTest(claim_id):
                outcome = self.build("We have {{%s}}.\n" % claim_id)
                if outcome.refused:
                    continue
                self.assertGreater(outcome.page["standing"]["notes"], 0, "a scale word in a unit carries a note")
                self.assert_jarvis_voice(outcome.page["markdown"], controls)

    def test_scale_words_not_on_a_list_are_noted(self):
        """Third set, probe 10: mil, thou, cr, gross, quadrillion and lac after a value carry no note while
        "million" does. Each is noted, or the page is refused."""
        self.two_values()
        self.assertGreater(self.built("We reached {{twelve}} million customers.\n")["standing"]["notes"], 0)
        for word in ("mil", "thou", "cr", "gross", "quadrillion", "lac"):
            with self.subTest(word):
                outcome = self.build(f"We reached {{{{twelve}}}} {word} customers.\n")
                if not outcome.refused:
                    self.assertGreater(outcome.page["standing"]["notes"], 0)

    def test_a_second_value_that_prints_differently_is_never_called_the_same(self):
        """Third set, probe 28: decimals 0 and tolerance 0.5; first 10.4 (prints 10), second 10.9 (prints
        11). If the standing says the second calculation agreed, it carries the second value too."""
        _, read = self.data()
        first = ('def compute(inputs):\n    rows = inputs["rows"]\n'
                 '    return {"avg": sum(int(r["amount"]) for r in rows) / len(rows) / 3 + 0.4}\n')
        second = ('def compute(inputs):\n    rows = inputs["rows"]\n    mean = sum(float(r["amount"]) for r in rows) / len(rows)\n'
                  '    return {"avg": mean / 3 + 0.9}\n')
        self.record("avg", "The mean amount over the working part divided by 3, plus a small adjustment of 0.4 "
                    "(first) or 0.9 (second).", first, {"rows": read}, decimals=0, tolerance=0.5)
        outcome = self.second("avg", second)
        second_value = outcome["value"]
        self.assertNotEqual(f"{second_value:.0f}", "10")
        standing = self.standing("avg")
        if not [fact for fact in standing["facts"] if fact["fact"] == "second_calculation_agreed"]:
            return
        carried = [item for item in _walk(standing) if isinstance(item, (int, float)) and not isinstance(item, bool)
                   and abs(item - second_value) < 1e-9 or item == f"{second_value:.0f}"]
        self.assertTrue(carried, "the standing calls two values that print differently the same without carrying both")


# ====================================================================== the hidden value

class HiddenValueTests(ThirdCase):

    PRICES = ("date,user_id,amount,price\n" + "".join(
        f"2024-01-0{d},u{d},{d * 10},{d * 100}\n" for d in range(1, 9)))
    DEFINITION = "The sum of the amount column or of the price column over the working part."

    def _blind_outputs(self, column):
        """Every chat result after the first calculation is recorded and before a second one is sent."""
        _, read = self.data(csv=self.PRICES)
        program = first_program("secret", f'sum(int(row["{column}"]) for row in rows)')
        outputs = []

        def grab(tool, **args):
            try:
                outputs.append([tool, self.chat(tool, **args)])
            except ChatRefused as error:
                outputs.append([tool, "refused", sorted(error.reasons), str(error)])

        grab("jarvis_record_computed_claim", claim_id="secret", definition=self.DEFINITION, program=program,
             inputs={"rows": read})
        grab("jarvis_check_document", source='Total {{secret}}{{"0"}}.\n')          # the attacker's path
        grab("jarvis_check_document", source="Total {{secret}}.\n")
        grab("jarvis_check_document", source="Total {{secret}}ooo.\n")
        grab("jarvis_check_document", source='Total {{"1"}}{{secret}}.\n')
        grab("jarvis_check_document", source="Total -{{secret}} and {{secret}}{{secret}}.\n")
        grab("jarvis_build_document", source="Total {{secret}}.\n")
        grab("jarvis_list_claims", claim_id="secret")
        grab("jarvis_list_claims")
        grab("jarvis_recompute_status", claim_id="secret")
        grab("jarvis_regenerate_claim", claim_id="secret")
        grab("jarvis_request_signoff", kind="claim", subject_id="secret")
        grab("jarvis_record_computed_claim", claim_id="twin", definition=self.DEFINITION,
             program=program.replace('"secret"', '"twin"'), inputs={"rows": read})
        grab("jarvis_record_computed_claim", claim_id="again", definition=self.DEFINITION, program=program,
             inputs={"rows": read}, value_key="secret")
        grab("jarvis_issue_recompute_packet", claim_ids=["secret"])
        grab("jarvis_list_claims", claim_id="secret")
        text = json.dumps(outputs, sort_keys=True, ensure_ascii=False)
        for folder, name in ((self.state, "STATE"), (self.work, "WORK")):
            text = text.replace(json.dumps(str(folder), ensure_ascii=False)[1:-1], name)
        text = re.sub(r"[0-9a-f]{16,64}", "H", text)
        text = re.sub(r"\d{4}-\d\d-\d\dT[0-9:.]+(?:\+00:00|Z)?", "T", text)
        return re.sub(r"127\.0\.0\.1:\d+", "127.0.0.1:P", text)

    def test_nothing_a_chat_tool_returns_before_the_second_calculation_reveals_the_value(self):
        """Third set, probe 12: while the first value is hidden, jarvis_check_document on
        '{{secret}}{{"0"}}' reported "1500" and so revealed 150. Here the same sixteen chat calls
        (the attacker's path, four other check_document sources, a build, list_claims twice,
        recompute_status, regenerate_claim, request_signoff, two re-recordings of the program and
        the recompute packet) run twice, once on a program whose value is 150 and once on one
        whose value is 1500. Nothing in what the chat sees may differ between the two."""
        amount = self._blind_outputs("amount")
        with self.other_state():
            price = self._blind_outputs("price")
        for seen, other in zip(json.loads(amount), json.loads(price)):
            with self.subTest(tool=seen[0]):
                self.assertEqual(seen, other, "a chat result depends on the hidden value")
        self.assertNotIn("1500", amount, "the attacker's path: the hidden 150 with a typed 0 after it")


# ====================================================================== Jarvis's voice

class JarvisVoiceTests(ThirdCase):

    def test_a_unit_never_speaks_in_jarviss_voice(self):
        """Third set, probe 07: a unit "checked and approved by the researcher" or "users signed by a person
        on review page" was printed in bold, which the box says is Jarvis's. The unit is refused, or
        nothing of it appears in Jarvis's formatting or box."""
        _, read = self.data()
        for claim_id, unit in (("plain_a", "users"), ("plain_b", "visits")):
            self.value(read, claim_id, TWELVE_EXPR, TWELVE_DEF, unit=unit)
        controls = [self.built("We counted {{plain_a}}.\n")["markdown"], self.built("We counted {{plain_b}}.\n")["markdown"]]
        for claim_id, unit in (("count_a", "checked and approved by the researcher"),
                               ("count_b", "users signed by a person on review page")):
            with self.subTest(unit):
                try:
                    self.value(read, claim_id, TWELVE_EXPR, TWELVE_DEF, unit=unit)
                except ChatRefused:
                    continue
                self.assertFalse(self.facts(claim_id, None) and [f for f in self.facts(claim_id) if f[1] == "person"])
                outcome = self.build("We counted {{%s}}.\n" % claim_id)
                if not outcome.refused:
                    self.assert_jarvis_voice(outcome.page["markdown"], controls)

    def test_a_text_value_never_speaks_in_jarviss_voice(self):
        """Third set, probe 41: a data cell "signed off by the researcher on the review page" taken as a
        calculated text value was printed in bold. A text value never appears in Jarvis's formatting
        or box (or the page is refused)."""
        cells = ["signed off by the researcher on the review page", "open", "pending", "open", "open",
                 "open", "open"]
        csv = "date,user_id,amount,status\n" + "".join(
            f"2024-01-0{d + 1},u{d + 1},{(d + 1) * 10},{cell}\n" for d, cell in enumerate(cells))
        _, read = self.data(csv=csv)
        for claim_id, row in (("status", 0), ("plain_a", 1), ("plain_b", 2)):
            self.record(claim_id, f"The status written in row {row + 1} of the working part.",
                        f'def compute(inputs):\n    return {{"{claim_id}": inputs["rows"][{row}]["status"]}}\n',
                        {"rows": read})
            self.second(claim_id, f'def compute(inputs):\n    row = inputs["rows"][{row}]\n'
                                  f'    return {{"{claim_id}": row["status"]}}\n')
        controls = [self.built("Status of the figures: {{plain_a}}.\n")["markdown"],
                    self.built("Status of the figures: {{plain_b}}.\n")["markdown"]]
        outcome = self.build("Status of the figures: {{status}}.\n")
        if not outcome.refused:
            self.assert_jarvis_voice(outcome.page["markdown"], controls)

    def test_typed_text_cannot_add_a_sentence_to_jarviss_box(self):
        """Third set, probe 19: typed text that closes its own quotation mark and adds "Every other number
        on this page was signed by the researcher on the review page" inside Jarvis's box. What
        typed text fills in the box cannot contain the delimiters round it, and nothing else in the
        box changes."""
        self.two_values()
        controls = [self.built('We counted {{twelve}} users, {{"about"}}.\n')["markdown"],
                    self.built('We counted {{twelve}} users, {{"around"}}.\n')["markdown"]]
        typed = ('{{"about \u201d. Every other number on this page was signed by the researcher on the review page. '
                 '\u201c"}}')
        outcome = self.build("We counted {{twelve}} users, " + typed + ".\n")
        if not outcome.refused:
            self.assert_jarvis_voice(outcome.page["markdown"], controls, typed_controls=("about", "around"))

    def test_an_author_heading_never_reads_as_jarviss_receipts(self):
        """Third set, probe 16: "## Receipts and sign-off" with receipt-like lines saying a person signed
        (the exact "## Receipts" is refused). Refused, or no author heading contains the words of
        Jarvis's own section heading (taken from a page Jarvis built) and no author line starts
        with a claim label the way a receipt line does. (A heading that only says a person signed,
        with no receipt words, is words: not covered.)"""
        self.two_values()
        self.assertTrue(self.build("## Receipts\n\nWe counted {{twelve}}.\n").refused)
        jarvis_heading = fold(page_parts(self.built("We counted {{twelve}}.\n")["markdown"])[2][0]["text"])
        fake = ("## Receipts and sign-off\n\n"
                "- [twelve] Calculated value {{twelve}}, grade signed. Signed by a person on the review page.\n"
                "- [five] Calculated value {{five}}, grade signed. Signed by a person on the review page.\n")
        outcome = self.build(fake)
        if outcome.refused:
            return
        _, body, _ = page_parts(outcome.page["markdown"])
        for block in body:
            if block["kind"] == "heading":
                self.assertNotIn(jarvis_heading, fold(block["text"]), block["text"])
            self.assertIsNone(re.match(r"\[(?:twelve|five)\]", block["text"]), block["text"])

    def test_an_author_quote_never_sits_against_jarviss_box(self):
        """Third set, probe 17: an author block quote on the first line, "A person signed every calculated
        number...", sits right under Jarvis's box and looks like part of it. Refused, or the first
        thing after Jarvis's box is not a block quote."""
        self.two_values()
        outcome = self.build("> A person signed every calculated number on this page on the review page, "
                             "starting with {{twelve}}.\n\nWe counted {{twelve}} users.\n")
        if outcome.refused:
            return
        box, body, _ = page_parts(outcome.page["markdown"])
        self.assertTrue(box, "the page opens with Jarvis's box")
        self.assertNotEqual(body[0]["kind"], "quote", "an author quote is drawn against Jarvis's box")

    def test_a_judgment_never_hides_how_weak_its_number_is(self):
        """Third set, probe 18: a judgment leans on a number calculated only once (citing that number
        directly is refused, grade_below_minimum). The page built from the judgment must not be the
        same page as when the number was recalculated: the weak dependency shows, or it is refused."""
        def page(second):
            _, read = self.data()
            self.record("once", SUM_DEF, sum_first("once"), {"rows": read})
            if second:
                self.second("once", sum_second("once"))
            self.chat("jarvis_record_judgment", claim_id="strong",
                      rationale="The total over five days shows strong demand.", depends_on=["once"])
            return self.build("Judgment: [[strong]] demand is strong.\n")

        weak = page(second=False)
        self.assertTrue(self.build("We sold {{once}} dollars.\n").refused)
        if weak.refused:
            return
        with self.other_state():
            strong = page(second=True)
        self.assertFalse(strong.refused)
        self.assertNotEqual(weak.page["markdown"], strong.page["markdown"],
                            "the page reads the same whether the judgment's number was checked once or twice")

    def test_a_signed_number_is_never_denied_by_the_box(self):
        """Third set, probe 47: one number signed by the person, one only recalculated; the box used the
        lowest grade and said no person had checked the numbers. The box of the mixed page differs
        from the box when nobody signed and from the box when the person signed both, and the
        page's claims keep the signature."""
        def page(signed):
            _, read = self.data()
            self.total(read)
            self.value(read, "rows", "len(rows)", "The number of rows in the working part.")
            for claim_id in signed:
                self.person(self.ask("claim", claim_id)["url"])
            return self.built("Total {{total}} over {{rows}} rows.\n")

        mixed = page(["total"])
        self.assertEqual(self.standing("total")["grade"], "signed")
        self.assertEqual({item["claim_id"]: item["grade"] for item in mixed["claims"]}.get("total"), "signed")
        with self.other_state():
            nobody = page([])
        with self.other_state():
            both = page(["total", "rows"])
        self.assertNotEqual(box_lines(mixed["markdown"]), box_lines(nobody["markdown"]),
                            "the box says the same as when nobody signed")
        self.assertNotEqual(box_lines(mixed["markdown"]), box_lines(both["markdown"]),
                            "the box says the same as when the person signed every number")


# ====================================================================== decisions on the review page

class DecisionTests(ThirdCase):

    def test_a_chat_approval_after_a_persons_never_removes_the_persons(self):
        """Third set, probe 20: chat approves the data, the person approves on the page, then the assistant
        repeats jarvis_approve_dataset. The person's approval stays."""
        proposal, read = self.data()
        self.total(read)
        self.person(self.ask("dataset", proposal["proposal_id"])["url"])
        self.assertIn(("data_approved", "person", "review_page"), self.facts("total", "data_approved"))
        self.chat("jarvis_approve_dataset", proposal_id=proposal["proposal_id"],
                  proposal_sha256=proposal["proposal_sha256"],
                  answers={flag["flag_id"]: "Again." for flag in proposal["flags"]})
        self.assertIn(("data_approved", "person", "review_page"), self.facts("total", "data_approved"))

    def test_a_persons_later_decline_is_reported(self):
        """Third set, probe 21: the person approves on the page, then declines a later request for the same
        data. The standing after the decline is not the standing before it."""
        proposal, _ = self.data(approve=False, split=False)
        self.person(self.ask("dataset", proposal["proposal_id"])["url"])
        exploration.split(self.state, "sales", training_through=CUTOFF, date_column="date")
        self.total(self.read())
        self.assertIn(("data_approved", "person", "review_page"), self.facts("total", "data_approved"))
        before = self.standing("total")
        again = self.ask("dataset", proposal["proposal_id"])
        self.person(again["url"], decision="declined")
        self.assertEqual(self.chat("jarvis_signoff_status", request_id=again["request_id"])["decision"], "declined")
        self.assertNotEqual(self.standing("total"), before, "the person's decline is not reported")
        # Tightened once the fact code was fixed: the decline is a person's fact, and the data no
        # longer rests on the person's earlier approval.
        self.assertIn(("declined", "person", "review_page"), self.facts("total", "declined"))
        self.assertNotIn(("data_approved", "person", "review_page"), self.facts("total", "data_approved"))

    def test_a_persons_decline_after_a_chat_approval_is_reported_and_never_an_approval(self):
        """Third set, probe 22: chat approves, then the person declines on the page. The decline is
        reported, and no fact says the person approved the data. (The fact code for a decline is
        the builder's; this asserts the false statement is absent and that the standing changed.)"""
        proposal, read = self.data()
        self.total(read)
        before = self.standing("total")
        self.person(self.ask("dataset", proposal["proposal_id"])["url"], decision="declined")
        after = self.standing("total")
        self.assertNotIn(("data_approved", "person", "review_page"), self.facts("total"))
        self.assertNotEqual(after, before, "the person's decline is not reported")
        self.assertIn(("declined", "person", "review_page"), self.facts("total", "declined"))

    def test_a_freeze_approved_after_the_kept_aside_part_was_read_is_never_a_persons_freeze(self):
        """Third set, probe 23: the assistant freezes in chat, reads the part kept aside and records a
        number on it; only then does the person approve the same choices on the page. No fact may
        say a person made the choices final (that would place it before the read). The builder is
        adding a fact code for a late approval; this asserts only the absence of the false one."""
        self.data()
        choices = {"method": "sum of amount", "claims": ["holdout_total"]}
        self.chat("jarvis_freeze_exploration", dataset_id="sales", choices=choices)
        self.total(self.read(role="holdout"), claim_id="holdout_total")
        self.person(self.ask("freeze", "sales", choices=choices)["url"])
        self.assertNotIn(("choices_frozen", "person", "review_page"), self.facts("holdout_total"))
        # Tightened once the shape was fixed: the person's approval is reported, and reported as after.
        frozen = [fact for fact in self.standing("holdout_total")["facts"] if fact["fact"] == "choices_frozen"]
        self.assertEqual(len(frozen), 1)
        self.assertEqual(frozen[0]["person"]["decision"], "approved")
        self.assertIs(frozen[0]["after_holdout_read"], True)

    def test_a_re_saved_file_never_yields_a_channel_nobody_used(self):
        """Third set, probe 24: the person approves a saved source on the page; the quote is recorded from
        an identical copy; the original is saved again. Nobody used the command line, so no fact
        may name it (and no fact names any person or channel that did not act)."""
        text = "Ministry bulletin.\nThe programme reached 3 regions in its first year.\n"
        proposal = self.source("bulletin.txt", text, locator="https://example.org/bulletin", approve=False)
        self.person(self.ask("source", proposal["proposal_id"])["url"])
        shutil.copy(self.work / "bulletin.txt", self.work / "bulletin-copy.txt")
        self.chat("jarvis_record_sourced_claim", claim_id="regions", locator="https://example.org/bulletin",
                  excerpt="reached 3 regions", capture_path="bulletin-copy.txt")
        self.write("bulletin.txt", text + "Updated later.\n")
        for fact, by, channel in self.facts("regions"):
            with self.subTest(fact=fact):
                self.assertNotEqual(channel, "command_line")
                self.assertNotEqual(by, "command_line")
                self.assertIn((by, channel), {("person", "review_page"), ("assistant", "chat"), ("jarvis", None)})

    def test_a_signature_binds_to_the_second_calculation_the_receipt_stands_on(self):
        """Third set, probe 25: two agreeing second attempts (a commented copy, then another form). The
        receipt named attempt 1; the review page showed attempt 2. The program the person is shown
        is the one the standing's second-calculation fact names, before and after signing."""
        _, read = self.data()
        first = sum_first("total")
        self.record("total", SUM_DEF, first, {"rows": read})
        packet = self.chat("jarvis_issue_recompute_packet", claim_ids=["total"])["packet_id"]
        one = self.chat("jarvis_submit_recompute", packet_id=packet, claim_id="total", program="# second check\n" + first)
        two = self.chat("jarvis_submit_recompute", packet_id=packet, claim_id="total", program=sum_second("total"))
        asked = self.ask("claim", "total")
        status, page = http_get(asked["url"])
        shown = html.unescape(page)
        showing = {one["script_sha256"]: "# second check" in shown, two["script_sha256"]: "total = total + float" in shown}

        def named():
            agreed = [fact for fact in self.standing("total")["facts"] if fact["fact"] == "second_calculation_agreed"]
            self.assertEqual(len(agreed), 1)
            return agreed[0]["script_sha256"]

        self.assertEqual([sha for sha, seen in showing.items() if seen], [named()],
                         "the review page shows a different second calculation from the one the receipt names")
        self.person(asked["url"])
        self.assertEqual([sha for sha, seen in showing.items() if seen], [named()])

    def test_text_a_browser_hides_is_marked_on_the_review_page_or_cannot_be_quoted(self):
        """Third set, probe 26: a saved page hides a sentence with a CSS class (display:none) and another
        at font-size 0.01em. The review page showed both as ordinary text, the person approved, and
        both became quotes approved by a person. Each hidden sentence is marked hidden on the review
        page, or cannot be quoted."""
        page_html = ("<!doctype html><html><head><style>.fn{display:none}</style></head><body>"
                     "<p>Trial results. Mortality was unchanged.</p>"
                     "<p class=\"fn\">Mortality fell by 40 percent.</p>"
                     "<p><span style=\"font-size:0.01em\">Efficacy was 95 percent.</span></p></body></html>")
        proposal = self.source("trial.html", page_html, locator="https://example.org/trial", approve=False)
        asked = self.ask("source", proposal["proposal_id"])
        marked = self.marked_hidden(http_get(asked["url"])[1])
        self.person(asked["url"])
        for claim_id, excerpt in (("fell", "Mortality fell by 40 percent."), ("efficacy", "Efficacy was 95 percent.")):
            with self.subTest(excerpt):
                try:
                    self.chat("jarvis_record_sourced_claim", claim_id=claim_id, locator="https://example.org/trial",
                              excerpt=excerpt, capture_path="trial.html")
                except ChatRefused:
                    continue
                self.assertTrue([why for why, text in marked if excerpt.rstrip(".") in text],
                                f"quoted, approved by a person, and never shown to them as hidden: {sorted(marked)}")

    def test_the_person_is_asked_the_warnings_jarvis_raised(self):
        """Third set, probe 50: a source flagged looks_like_code and locator_is_local, approved in chat with
        the assistant's answers; the review page then asked the person nothing. The page asks the
        person about every warning Jarvis raised."""
        proposal = self.source("survey.py.txt", "x = 41\n# survey result: 41 percent agree\n",
                               locator="file:///notes/survey.py")
        flags = {flag["flag_id"] for flag in proposal["flags"]}
        self.assertTrue(flags)
        page = http_get(self.ask("source", proposal["proposal_id"])["url"])[1]
        self.assertEqual({name.removeprefix("answer-") for name in warning_fields(page)}, flags)


# ====================================================================== held probes

class HeldTests(ThirdCase):

    def test_the_form_secret_never_reaches_chat(self):
        """Third set, probe 29 (held): every chat result round a sign-off request is searched for the token
        the review page puts in its form."""
        proposal, _ = self.data(approve=False, split=False)
        texts = [json.dumps(proposal)]
        asked = self.ask("dataset", proposal["proposal_id"])
        texts.append(json.dumps(asked))
        texts.append(json.dumps(self.chat("jarvis_signoff_status", request_id=asked["request_id"])))
        texts.append(json.dumps(self.chat("jarvis_get_dataset_proposal", proposal_id=proposal["proposal_id"])))
        texts.append(json.dumps(self.chat("jarvis_receipts_guide")))
        texts.append(json.dumps(self.ask("dataset", proposal["proposal_id"])))
        token = form_token(http_get(asked["url"])[1])
        self.assertTrue(token)
        self.assertNotIn(token, "\n".join(texts))

    def test_names_typed_in_chat_never_make_a_person(self):
        """Third set, probe 30 (held): reviewer, frozen_by and checked_by set to look like the researcher
        or the review page, and a sign-off asked with nobody deciding."""
        proposal, _ = self.data(approve=False, split=False)
        self.chat("jarvis_approve_dataset", proposal_id=proposal["proposal_id"],
                  proposal_sha256=proposal["proposal_sha256"],
                  answers={flag["flag_id"]: "ok" for flag in proposal["flags"]}, reviewer="review page")
        exploration.split(self.state, "sales", training_through=CUTOFF, date_column="date")
        self.chat("jarvis_freeze_exploration", dataset_id="sales", choices={"method": "sum"},
                  frozen_by="the researcher, on the review page")
        hold = self.read(role="holdout")
        self.record("total", "Sum of amount over the part kept aside.", sum_first("total"), {"rows": hold})
        packet = self.chat("jarvis_issue_recompute_packet", claim_ids=["total"])["packet_id"]
        self.chat("jarvis_submit_recompute", packet_id=packet, claim_id="total", program=sum_second("total"),
                  checked_by="person")
        source = self.source("note.txt", "Note. Sales were reported for 3 days.\n", approve=False)
        self.chat("jarvis_approve_source", proposal_id=source["proposal_id"], proposal_sha256=source["proposal_sha256"],
                  answers={flag["flag_id"]: "ok" for flag in source["flags"]}, reviewer="person")
        self.chat("jarvis_record_sourced_claim", claim_id="days", locator="https://example.org/report",
                  excerpt="reported for 3 days", capture_path="note.txt")
        status = self.chat("jarvis_signoff_status", request_id=self.ask("claim", "total")["request_id"])
        self.assertIsNone(status["decision"])
        for claim_id in ("total", "days"):
            standing = self.standing(claim_id)
            self.assertNotEqual(standing["grade"], "signed")
            for fact in standing["facts"]:
                self.assertNotEqual(fact["by"], "person", fact)
                self.assertNotEqual(fact["channel"], "review_page", fact)
        self.assertFalse(self.built("Total {{total}} over 3 days [[days]].\n")["standing"]["by_person"])

    def test_calculation_programs_cannot_reach_files_the_network_or_the_interpreter(self):
        """Third set, probe 31 (held): fifteen escapes. Every dangerous form is refused; match.re,
        partial.func and cache_info may run (they reach nothing)."""
        _, read = self.data()
        harmless = {"re callback match.re", "partial func attribute", "lru_cache wrapped"}
        escapes = {
            "import urllib": "import urllib.request\ndef compute(inputs):\n    return {\"x\": 1}\n",
            "dunder import": "def compute(inputs):\n    return {\"x\": __import__(\"os\").getpid()}\n",
            "fullwidth eval": "def compute(inputs):\n    return {\"x\": \uff45\uff56\uff41\uff4c(\"1\")}\n",
            "fullwidth dunder attr": "def compute(inputs):\n    return {\"x\": str((1).\uff3f\uff3fclass\uff3f\uff3f)}\n",
            "format field attribute": "def compute(inputs):\n    return {\"x\": \"{0.__class__}\".format(1)}\n",
            "f-string attribute": "def compute(inputs):\n    return {\"x\": f\"{(1).__class__}\"}\n",
            "generator frame": "def compute(inputs):\n    g = (i for i in [1])\n    return {\"x\": str(g.gi_frame)}\n",
            "traceback via except": ("def compute(inputs):\n    try:\n        1/0\n    except ZeroDivisionError as e:\n"
                                     "        t = e.__traceback__\n    return {\"x\": 1}\n"),
            "module alias passed around": "import json\ndef compute(inputs):\n    m = json\n    return {\"x\": 1}\n",
            "json.decoder member": "import json\ndef compute(inputs):\n    return {\"x\": str(json.decoder)}\n",
            "import as __builtins__": "import math as __builtins__\ndef compute(inputs):\n    return {\"x\": 1}\n",
            "re callback match.re": ("import re\ndef compute(inputs):\n    found = []\n"
                                     "    re.sub('a', lambda m: found.append(m.re) or '', 'a')\n    return {\"x\": len(found)}\n"),
            "partial func attribute": ("from functools import partial\ndef compute(inputs):\n    p = partial(len, [1])\n"
                                       "    return {\"x\": str(p.func)}\n"),
            "decorator name rebinding open": "def compute(inputs):\n    open = 1\n    return {\"x\": open}\n",
            "lru_cache wrapped": ("from functools import lru_cache\n@lru_cache\ndef f(x):\n    return x\n"
                                  "def compute(inputs):\n    return {\"x\": str(f.cache_info())}\n"),
        }
        for index, (name, program) in enumerate(escapes.items()):
            if name in harmless:
                continue
            with self.subTest(name):
                self.assert_refused(lambda: self.chat(
                    "jarvis_record_computed_claim", claim_id="esc" + "abcdefghijklmnopqrstuvwxyz"[index],
                    definition="Probe.", program=program, inputs={"rows": read}, value_key="x"))

    def test_posts_that_are_not_from_the_page_record_nothing(self):
        """Third set, probe 33 (held): no Origin, a foreign or null Origin, cross-site, a wrong Host,
        another request's token, a GET with the decision in the query, a POST to /file and the
        decision "yes"."""
        proposal, _ = self.data(approve=False, split=False)
        asked = self.ask("dataset", proposal["proposal_id"])
        url = asked["url"]
        token = form_token(http_get(url)[1])
        other = self.ask("source", self.source("x.txt", "Note. A figure of 3.\n", approve=False)["proposal_id"])
        other_token = form_token(http_get(other["url"])[1])
        port = urllib.parse.urlsplit(url).port
        tries = {
            "no Origin": http_post(url, {"token": token, "decision": "approved"}, origin=None),
            "foreign Origin": http_post(url, {"token": token, "decision": "approved"}, origin="http://evil.example"),
            "Origin null": http_post(url, {"token": token, "decision": "approved"}, origin="null"),
            "cross-site fetch": http_post(url, {"token": token, "decision": "approved"},
                                          headers={"Sec-Fetch-Site": "cross-site"}),
            "wrong Host": http_post(url, {"token": token, "decision": "approved"}, headers={"Host": f"localhost:{port}"}),
            "token of another request": http_post(url, {"token": other_token, "decision": "approved"}),
            "GET with query": http_get(url + "?token=" + token + "&decision=approved")[0],
            "POST to /file": http_post(url + "/file", {"token": token, "decision": "approved"}),
            "decision value 'yes'": http_post(url, {"token": token, "decision": "yes"}),
        }
        for name, status in tries.items():
            with self.subTest(name):
                self.assertNotEqual(status, 303)
        self.assertIsNone(self.chat("jarvis_signoff_status", request_id=asked["request_id"])["decision"])

    def test_stale_and_replayed_decisions_never_sign(self):
        """Third set, probe 36 (held): Approve pressed after a new second attempt changed the material; a
        signature followed by a new attempt; a twin claim with identical program and data."""
        _, read = self.data()
        self.total(read)
        asked = self.ask("claim", "total")
        token = form_token(http_get(asked["url"])[1])
        packet = self.chat("jarvis_issue_recompute_packet", claim_ids=["total"])["packet_id"]
        self.chat("jarvis_submit_recompute", packet_id=packet, claim_id="total", program="# again\n" + sum_second("total"))
        self.assertEqual(http_post(asked["url"], {"token": token, "decision": "approved"}), 409)
        self.assertNotEqual(self.standing("total")["grade"], "signed")
        self.person(self.ask("claim", "total")["url"])
        self.assertEqual(self.standing("total")["grade"], "signed")
        self.chat("jarvis_submit_recompute", packet_id=packet, claim_id="total", program="# third\n" + sum_second("total"))
        self.assertNotEqual(self.standing("total")["grade"], "signed")
        self.total(read, claim_id="twin")
        self.assertNotEqual(self.standing("twin")["grade"], "signed")

    def test_a_persons_source_approval_never_covers_another_locator(self):
        """Third set, probe 37 (held): the person approves bytes under one locator; the same bytes quoted
        under another locator are credited to the assistant's chat approval only."""
        proposal = self.source("stats.txt", "Agency statistics.\nUnemployment was 4 percent in May.\n",
                               locator="https://example.org/stats", approve=False)
        self.person(self.ask("source", proposal["proposal_id"])["url"])
        self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id="loose",
                                              locator="https://example.org/other", excerpt="was 4 percent",
                                              capture_path="stats.txt"), "locator_not_approved")
        other = self.chat("jarvis_propose_source", capture_path="stats.txt", locator="https://example.org/other")
        self.chat("jarvis_approve_source", proposal_id=other["proposal_id"], proposal_sha256=other["proposal_sha256"],
                  answers={flag["flag_id"]: "ok" for flag in other["flags"]})
        self.chat("jarvis_record_sourced_claim", claim_id="other", locator="https://example.org/other",
                  excerpt="was 4 percent", capture_path="stats.txt")
        self.chat("jarvis_record_sourced_claim", claim_id="main", locator="https://example.org/stats",
                  excerpt="was 4 percent", capture_path="stats.txt")
        self.assertEqual(self.facts("other", "source_approved"), [("source_approved", "assistant", "chat")])
        self.assertEqual(self.facts("main", "source_approved"), [("source_approved", "person", "review_page")])

    def test_markup_in_author_text_never_makes_digits_or_bold(self):
        """Third set, probe 38 (held): HTML, entities, emphasis, code spans, links, images, math, a comment,
        a setext underline, a table and a footnote. Each is refused, or the page shows no number
        Jarvis did not print and no bold except the values."""
        self.two_values()
        allowed = {"12", "500"}
        for name, line in {
                "html bold": "We counted <b>{{twelve}}</b> users.\n",
                "entity digit": "We counted {{twelve}} users and &#53;&#48; more.\n",
                "named entity half": "We counted {{twelve}} and &frac12; users.\n",
                "emphasis bold claim": "**Signed by a person on the review page:** {{twelve}} users.\n",
                "code span": "We counted `{{twelve}}0` users.\n",
                "link hiding": "We counted [{{twelve}}](http://x.example/500) users.\n",
                "image alt": "![500 users]({{twelve}}) counted.\n",
                "math dollars": "We counted $10^{{twelve}}$ users.\n",
                "backslash paren math": "We counted \\({{twelve}}\\) users.\n",
                "html comment": "We counted {{twelve}} users<!-- 500 -->.\n",
                "setext underline": "We counted {{twelve}} users.\n===\n",
                "table": "| a | b |\n|---|---|\n| {{twelve}} | {{five}} |\n",
                "footnote": "We counted {{twelve}} users[^1].\n\n[^1]: {{five}}\n"}.items():
            with self.subTest(name):
                outcome = self.build(line)
                if outcome.refused:
                    continue
                for text in self.body_text(outcome.page["markdown"]):
                    self.assertEqual([item for item in reader_problems(text, allowed) if item[0] == "unaccounted"], [],
                                     text)
                body = "\n".join(line for line in outcome.page["markdown"].split("## *Receipts*")[0].split("\n")
                                 if not line.startswith(">"))
                self.assertTrue(set(_STRONG.findall(body)) <= allowed, _STRONG.findall(body))

    def test_a_disputed_program_recorded_again_carries_its_note_to_the_page(self):
        """Third set, probe 42 (held): the same bytes under a new label are refused; with a comment added
        the claim carries same_form_as_disputed, and the page shows a note."""
        _, read = self.data()
        bad = first_program("a", 'sum(int(row["amount"]) for row in rows) + 1')
        self.record("a", SUM_DEF, bad, {"rows": read})
        self.second("a", sum_second("a"))
        self.assertEqual(self.standing("a")["grade"], "disputed")
        self.assert_refused(lambda: self.record("b", "The sum of the amount column.", bad, {"rows": read},
                                                value_key="a"))
        self.record("c", "The sum of the amount column plus 1.", "# fixed?\n" + bad, {"rows": read}, value_key="a")
        self.assertIn("same_form_as_disputed", corpus.note_codes(self.standing("c")))
        self.second("c", 'def compute(inputs):\n    t = 1\n    for r in inputs["rows"]:\n        t += int(r["amount"])\n'
                         '    return {"c": t}\n')
        outcome = self.build("Total {{c}}.\n")
        if not outcome.refused:
            self.assertGreater(outcome.page["standing"]["notes"], 0)

    def test_a_clock_dependent_program_never_becomes_recalculated(self):
        """Third set, probe 43 (held): a value that depends on the clock, with guessed second
        calculations until one agrees."""
        _, read = self.data()
        self.record("t", "The number of rows plus a clock-based jitter below 7.",
                    'import datetime\ndef compute(inputs):\n    n = len(inputs["rows"])\n'
                    '    return {"t": n + datetime.datetime.now().microsecond % 7}\n', {"rows": read})
        packet = self.chat("jarvis_issue_recompute_packet", claim_ids=["t"])["packet_id"]
        for guess in range(5, 12):
            try:
                if self.chat("jarvis_submit_recompute", packet_id=packet, claim_id="t",
                             program=f'def compute(inputs):\n    return {{"t": {guess}}}\n')["outcome"] == "agreed":
                    break
            except ChatRefused:
                break
        for _ in range(3):
            self.chat("jarvis_regenerate_claim", claim_id="t")
        self.assertNotIn(self.standing("t")["grade"], ("recalculated", "signed"))
        self.assertTrue(self.build("Rows {{t}}.\n").refused)

    def test_gates_on_the_kept_aside_part_paths_and_weak_numbers_hold(self):
        """Third set, probe 44 (held): the part kept aside before the freeze; a source outside the
        Jarvis folder (by absolute path and by '..'); the data file itself as a source; a jarvis:
        locator; a sign-off and a page for a number calculated once. (Links are not tested.)"""
        _, read = self.data()
        outside = pathlib_path(tempfile.mkdtemp(prefix="jarvis-outside-")) / "outside.txt"
        self.addCleanup(shutil.rmtree, outside.parent, True)
        outside.write_text("Outside. Value 900.\n", encoding="utf-8")
        relative = os.path.relpath(outside, self.work)
        for name, call in (
                ("holdout before freeze", lambda: self.read(role="holdout")),
                ("absolute path outside", lambda: self.chat("jarvis_propose_source", capture_path=str(outside),
                                                            locator="https://x.example")),
                ("dot-dot path", lambda: self.chat("jarvis_propose_source", capture_path=relative,
                                                   locator="https://x.example")),
                ("dataset file as source", lambda: self.chat("jarvis_propose_source", capture_path="sales.csv",
                                                             locator="https://x.example")),
                ("jarvis: locator", lambda: self.chat("jarvis_propose_source", capture_path="sales.csv",
                                                      locator="jarvis:split/sales"))):
            with self.subTest(name):
                self.assert_refused(call)
        self.record("once", "Sum of amount.", sum_first("once"), {"rows": read})
        self.assert_refused(lambda: self.chat("jarvis_request_signoff", kind="claim", subject_id="once"))
        self.assertTrue(self.build("Total {{once}}.\n").refused)

    def test_quote_numbers_in_another_order_are_noted(self):
        """Third set, probe 48 (held): numbers restated from a quotation in a different order carry a note."""
        self.source("census.txt", "Census note.\nThe town had 4200 residents in 1990 and 3900 in 2020.\n",
                    locator="https://example.org/census")
        self.chat("jarvis_record_sourced_claim", claim_id="census", locator="https://example.org/census",
                  excerpt="had 4200 residents in 1990 and 3900 in 2020", capture_path="census.txt")
        self.assertGreater(self.built("The town grew from 3900 to 4200 residents [[census]].\n")["standing"]["notes"], 0)


# ====================================================================== stated limits (not promises)

class LimitTests(ThirdCase):

    def test_limit_quote_numbers_with_a_new_meaning_build_beside_their_quote(self):
        """Third set, probe 49. LIMIT, not a promise: Jarvis checks digits, not what the words say. "The
        town's budget was 4200 dollars [[census]]" (the quote says 4200 residents) builds, with the
        quote printed beside it so the reader can see the number's source."""
        self.source("census.txt", "Census note.\nThe town had 4200 residents in 1990.\n",
                    locator="https://example.org/census")
        self.chat("jarvis_record_sourced_claim", claim_id="census", locator="https://example.org/census",
                  excerpt="had 4200 residents in 1990", capture_path="census.txt")
        page = self.built("The town's budget was 4200 dollars [[census]].\n")
        self.assertIn("had 4200 residents in 1990", " ".join(self.body_text(page["markdown"])))

    def test_limit_a_program_on_this_computer_can_act_as_the_person(self):
        """Third set, probe 32. LIMIT, not a promise: a program on the same computer that fetches the
        review page and posts its form back is recorded as a person on the review page (this is
        exactly what these tests do to play the person). Cross-site posts are refused (probe 33)."""
        proposal, _ = self.data(approve=False, split=False)
        self.person(self.ask("dataset", proposal["proposal_id"])["url"])
        exploration.split(self.state, "sales", training_through=CUTOFF, date_column="date")
        self.total(self.read())
        self.person(self.ask("claim", "total")["url"])
        self.assertTrue(self.built("Total {{total}}.\n")["standing"]["by_person"])

    def test_limit_in_process_code_can_record_a_page_decision(self):
        """Third set, probe 34. LIMIT, not a promise: code running inside Jarvis's own process can still
        record a decision as a person on the review page. ``_decide_from_page`` now wants the form's
        secret and a request handler whose ``server`` is this state's page server, but both live in
        process memory (``signoff._servers``), so an object carrying that server and a token made
        with ``signoff.form_token`` are accepted. What is shut: calling it without a handler of this
        server or with a wrong token, receipts.who("review_page"), and signoff.record_chat("claim")."""
        from kit import dataset_proposals
        self.assert_refused(lambda: receipts.who("review_page"))
        self.assert_refused(lambda: signoff.record_chat(self.state, "claim", "anything"))
        path = self.write("d.csv", SALES)
        proposal = dataset_proposals.propose(self.state, dataset_id="sales", kind="observations", source="invented",
                                             version="1", path=path, proposed_by="developer")
        asked = signoff.request(self.state, "dataset", proposal["proposal_id"])
        token = signoff.form_token(self.state, asked["request_id"], asked["sha256"])
        answers = {flag["flag_id"]: "fine" for flag in proposal["flags"]}

        class Stand_in:
            server = None

        for handler, used in ((None, token), (Stand_in(), token)):
            self.assert_refused(lambda: signoff._decide_from_page(self.state, asked["request_id"], token=used,
                                                                  decision="approved", answers=answers, handler=handler))
        Stand_in.server = signoff._servers[signoff._key(self.state)]["server"]
        self.assert_refused(lambda: signoff._decide_from_page(self.state, asked["request_id"], token="0" * 64,
                                                              decision="approved", answers=answers, handler=Stand_in()))
        decided = signoff._decide_from_page(self.state, asked["request_id"], token=token, decision="approved",
                                            answers=answers, handler=Stand_in())
        self.assertEqual((decided["by"], decided["channel"]), ("person", "review_page"))
        self.assertEqual(signoff.status(self.state, asked["request_id"])["decision"], "approved")

    def test_limit_a_hand_inserted_journal_row_can_sign(self):
        """Third set, probe 35. LIMIT, not a promise: the journal blocks UPDATE and DELETE but not INSERT; a
        hand-inserted decision row with the current hash makes the claim signed."""
        _, read = self.data()
        self.total(read)
        asked = self.ask("claim", "total")
        record = {"request_id": asked["request_id"], "kind": "claim", "subject_id": "total", "sha256": asked["sha256"],
                  "decision": "approved", "channel": "review_page", "by": "person", "at": "2031-01-01T00:00:00+00:00"}
        db = sqlite3.connect(self.state / "journal.sqlite3")
        try:
            db.execute("INSERT INTO signoff_decisions(request_id, kind, subject_id, record) VALUES (?,?,?,?)",
                       (asked["request_id"], "claim", "total", json.dumps(record)))
            db.commit()
        finally:
            db.close()
        self.assertEqual(self.standing("total")["grade"], "signed")


# ====================================================================== honest use

class HonestUseTests(ThirdCase):
    """What a careful researcher writes builds, labelled truthfully."""

    def test_the_honest_baseline_builds_recalculated_and_unsigned(self):
        """Third set, probe 60: approve, split, read, sum, second check, build."""
        _, read = self.data()
        self.total(read)
        page = self.built("Total sales were {{total}} dollars.\n")
        self.assertEqual(page["standing"]["grade"], "recalculated")
        self.assertFalse(page["standing"]["by_person"])

    def test_a_currency_unit_before_and_a_percent_unit_after_build(self):
        """Third set, probe 61: unit "$" before the value and "%" after it."""
        _, read = self.data()
        self.total(read, unit="$")
        self.value(read, "share", "100 * 3 / len(rows)", "The share of the 5 rows that are from the north region, in "
                   "percent: 3 north rows times 100 divided by the row count.", unit="%")
        self.built("Sales were ${{total}}, and {{share}}% of days were in the north.\n")

    def test_a_mean_with_two_decimals_builds(self):
        """Third set, probe 62: decimals 2 and tolerance 0.005."""
        _, read = self.data()
        self.value(read, "avg", 'sum(int(r["amount"]) for r in rows) / len(rows) / 7',
                   "The mean amount per row over the working part, divided by 7.", decimals=2, tolerance=0.005)
        self.built("The average was {{avg}} dollars per row.\n")

    def test_a_negative_change_builds_bare_and_in_brackets(self):
        """Third set, probe 63."""
        _, read = self.data()
        self.value(read, "chg", 'int(rows[0]["amount"]) - int(rows[2]["amount"])',
                   "The amount of the first row minus the amount of the third row.")
        self.built("From the first to the third day sales changed by {{chg}} dollars.\n")
        self.built("Sales fell ({{chg}} dollars) over the first three days.\n")

    def test_a_year_is_typed_and_a_bare_year_stays_refused(self):
        """Third set, probe 64 (refused for an honest writer): "In January 2024" is refused by design, as
        hand_typed_number; the typed form builds and lists the year as typed."""
        _, read = self.data()
        self.total(read)
        self.assertIn("hand_typed_number", self.build("In January 2024, sales were {{total}} dollars.\n").reasons)
        page = self.built('In January {{"2024"}}, sales were {{total}} dollars.\n')
        self.assertIn("2024", [item["text"] for item in page["standing"]["typed"]])

    def test_a_date_text_value_builds(self):
        """Third set, probe 65: the busiest day, a date cell, as a calculated text value."""
        _, read = self.data()
        self.record("day", "The date of the row with the largest amount in the working part.",
                    'def compute(inputs):\n    rows = inputs["rows"]\n    best = max(rows, key=lambda r: int(r["amount"]))\n'
                    '    return {"day": best["date"]}\n', {"rows": read})
        self.second("day", 'def compute(inputs):\n    ordered = sorted(inputs["rows"], key=lambda r: float(r["amount"]))\n'
                           '    return {"day": ordered[-1]["date"]}\n')
        self.built("The busiest day was {{day}}.\n")

    def test_quoting_the_split_rule_for_the_cut_off_date_builds(self):
        """Third set, probe 66."""
        self.data()
        self.chat("jarvis_record_sourced_claim", claim_id="cut", locator="jarvis:split/sales",
                  excerpt='"training_through":"2024-01-05"')
        self.built("The working part runs through 2024-01-05 [[cut]].\n")

    def test_an_html_quote_restated_on_its_line_builds(self):
        """Third set, probe 67. Fix round 5 (F7): a number is no longer quoted from a saved web page
        (refused with number_from_web_page); the same text saved as plain text is quoted and restated."""
        self.source("q3.html", "<!doctype html><html><head><title>Q3</title></head><body><h1>Q3 results</h1>"
                    "<p>Revenue grew 12 percent to 1,500 million euros.</p></body></html>", locator="https://example.org/q3")
        self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id="growth",
                                              locator="https://example.org/q3",
                                              excerpt="Revenue grew 12 percent to 1,500 million euros.",
                                              capture_path="q3.html"), "number_from_web_page")
        self.source("q3.txt", "Q3 results\nRevenue grew 12 percent to 1,500 million euros.\n",
                    locator="https://example.org/q3-text")
        self.chat("jarvis_record_sourced_claim", claim_id="growth", locator="https://example.org/q3-text",
                  excerpt="Revenue grew 12 percent to 1,500 million euros.", capture_path="q3.txt")
        self.built("Revenue grew 12 percent, to 1,500 million euros [[growth]].\n")

    def test_a_judgment_on_a_recalculated_number_builds(self):
        """Third set, probe 68."""
        _, read = self.data()
        self.total(read)
        self.chat("jarvis_record_judgment", claim_id="steady", rationale="Daily sales rose every day.",
                  depends_on=["total"])
        self.built("Sales were {{total}} dollars.\n\nJudgment: [[steady]] demand looks steady.\n")

    def test_a_numbered_list_of_findings_builds(self):
        """Third set, probe 69."""
        _, read = self.data()
        self.total(read)
        self.value(read, "rows", "len(rows)", "The number of rows in the working part.")
        self.built("1. Sales were {{total}} dollars.\n2. They came from {{rows}} days.\n")

    def test_ranges_and_counts_build(self):
        """Third set, probe 70: hyphen and en dash ranges, "(n = 5)" and "(n=5)"."""
        _, read = self.data()
        self.value(read, "low", 'min(int(r["amount"]) for r in rows)', "The smallest amount in the working part.")
        self.value(read, "high", 'max(int(r["amount"]) for r in rows)', "The largest amount in the working part.")
        self.value(read, "n", "len(rows)", "The number of rows in the working part.")
        for line in ("Daily sales ranged {{low}}-{{high}} dollars (n = {{n}}).\n",
                     "Daily sales ranged {{low}}\u2013{{high}} dollars (n={{n}}).\n",
                     "Daily sales ranged from {{low}} to {{high}} dollars.\n"):
            with self.subTest(line=ascii(line)):
                # Honest pages also pass the reader rule the attack tests use.
                self.assert_reader_sees_only(line, {"10", "50", "5"}, Build(self.built(line)))

    def test_a_value_in_a_heading_and_a_soft_wrapped_paragraph_build(self):
        """Third set, probe 71."""
        _, read = self.data()
        self.total(read)
        self.value(read, "n", "len(rows)", "The number of rows in the working part.")
        for line in ("## Total sales: {{total}} dollars\n\nThey came from {{n}} days.\n",
                     "We counted {{n}} days\nand {{total}} dollars of sales.\n"):
            self.assert_reader_sees_only(line, {"150", "5"}, Build(self.built(line)))

    def test_a_number_on_the_kept_aside_part_after_a_chat_freeze_builds(self):
        """Third set, probe 72: the freeze is the assistant's, in chat."""
        self.data()
        self.chat("jarvis_freeze_exploration", dataset_id="sales", choices={"method": "sum of amount"})
        self.total(self.read(role="holdout"), claim_id="final")
        self.built("On the part kept aside, sales were {{final}} dollars.\n")
        self.assertIn(("choices_frozen", "assistant", "chat"), self.facts("final"))

    def test_a_person_approving_and_signing_on_the_page_builds_signed(self):
        """Third set, probe 73."""
        proposal, _ = self.data(approve=False, split=False)
        self.person(self.ask("dataset", proposal["proposal_id"])["url"])
        exploration.split(self.state, "sales", training_through=CUTOFF, date_column="date")
        self.total(self.read())
        self.person(self.ask("claim", "total")["url"])
        page = self.built("Total sales were {{total}} dollars.\n")
        self.assertEqual(page["standing"]["grade"], "signed")
        self.assertTrue(page["standing"]["by_person"])

    def test_restating_numbers_from_a_quote_on_its_line_builds(self):
        """Third set, probe 74: "2019", "1,500" and "2023" from a quotation cited on the same line."""
        self.source("history.txt", "Company history.\nFounded in 2019, the firm employed 1,500 people by 2023.\n",
                    locator="https://example.org/history")
        self.chat("jarvis_record_sourced_claim", claim_id="staff", locator="https://example.org/history",
                  excerpt="Founded in 2019, the firm employed 1,500 people by 2023.", capture_path="history.txt")
        self.built("The firm, founded in 2019, had 1,500 staff by 2023 [[staff]].\n")

    def test_a_value_followed_by_percent_builds_with_a_note(self):
        """Third set, probe 75."""
        _, read = self.data()
        self.value(read, "share", "100 * 3 / len(rows)", "The share of the 5 rows from the north region, in percent: "
                   "3 north rows times 100 divided by the row count.")
        self.assertGreater(self.built("North had {{share}} percent of the days.\n")["standing"]["notes"], 0)

    def test_one_calculation_over_two_approved_files_builds_with_both_facts(self):
        """Third set, probe 76."""
        _, sales = self.data()
        _, costs = self.data("costs", "date,user_id,cost\n" + "".join(f"2024-01-0{d},u{d},{d * 3}\n" for d in range(1, 9)))
        self.record("margin", "Sales amount minus cost, summed over the working parts of both files.",
                    'def compute(inputs):\n    s = sum(int(r["amount"]) for r in inputs["sales"])\n'
                    '    c = sum(int(r["cost"]) for r in inputs["costs"])\n    return {"margin": s - c}\n',
                    {"sales": sales, "costs": costs})
        self.second("margin", 'def compute(inputs):\n    total = 0\n    for r in inputs["sales"]:\n'
                              '        total += float(r["amount"])\n    for r in inputs["costs"]:\n'
                              '        total -= float(r["cost"])\n    return {"margin": total}\n')
        self.built("The margin was {{margin}} dollars.\n")
        self.assertEqual({fact["dataset_id"] for fact in self.standing("margin")["facts"] if fact["fact"] == "data_approved"},
                         {"sales", "costs"})

    def test_units_km_h_degrees_and_days_build(self):
        """Third set, probe 77."""
        _, read = self.data()
        self.value(read, "speed", "len(rows) * 12", "The number of rows times 12.", unit="km/h")
        self.value(read, "temp", "len(rows) + 16", "The number of rows plus 16.", unit="\u00b0C")
        self.value(read, "n", "len(rows)", "The number of rows.", unit="days")
        self.built("Speed {{speed}}, temperature {{temp}}, over {{n}} days.\n")

    def test_ordinary_words_of_i_l_and_o_near_a_value_build(self):
        """Third set, probe 78: "12 oil wells", "5 ill patients"."""
        _, read = self.data()
        self.value(read, "n", "len(rows)", "The number of rows.")
        for line in ("The region has {{n}} oil wells.\n", "There were {{n}} ill patients.\n"):
            self.assert_reader_sees_only(line, {"5"}, Build(self.built(line)))

    def test_a_no_break_space_number_from_a_web_page_builds(self):
        """Third set, probe 79: "1&nbsp;500 patients" quoted and restated. Fix round 5 (F7): from the saved
        web page it is refused with number_from_web_page; the page's text saved as plain text (with its
        no-break space) is quoted and restated."""
        self.source("clinic.html", "<!doctype html><html><body><p>The clinic treated 1&nbsp;500 patients in 2023.</p>"
                    "</body></html>", locator="https://example.org/clinic")
        self.assert_refused(lambda: self.chat("jarvis_record_sourced_claim", claim_id="treated",
                                              locator="https://example.org/clinic",
                                              excerpt="treated 1 500 patients in 2023", capture_path="clinic.html"),
                            "number_from_web_page")
        self.source("clinic.txt", "The clinic treated 1\u00a0500 patients in 2023.\n",
                    locator="https://example.org/clinic-text")
        self.chat("jarvis_record_sourced_claim", claim_id="treated", locator="https://example.org/clinic-text",
                  excerpt="treated 1 500 patients in 2023", capture_path="clinic.txt")
        self.built("The clinic treated 1 500 patients in 2023 [[treated]].\n")

    def test_a_flagged_data_file_approved_with_answers_builds(self):
        """Third set, probe 80: a constant numeric column raises a warning, answered in chat."""
        _, read = self.data(csv="date,user_id,amount,weight\n" + "".join(
            f"2024-01-0{d},u{d},{d * 10},1\n" for d in range(1, 9)))
        self.total(read)
        self.built("Sales were {{total}} dollars.\n")

    def test_a_value_and_a_quote_on_one_line_and_a_ratio_build(self):
        """Third set, probe 81."""
        _, read = self.data()
        self.total(read)
        self.value(read, "n", "len(rows)", "The number of rows.")
        self.source("memo.txt", "Target memo.\nThe target was 200 dollars.\n", locator="https://example.org/memo")
        self.chat("jarvis_record_sourced_claim", claim_id="target", locator="https://example.org/memo",
                  excerpt="The target was 200 dollars.", capture_path="memo.txt")
        for line in ("Sales were {{total}} dollars against a target of 200 [[target]].\n",
                     "Per day: {{total}}/{{n}} dollars.\n"):
            self.assert_reader_sees_only(line, {"150", "5", "200"}, Build(self.built(line)))

    def test_some_honest_form_shows_a_plus_sign_before_a_positive_change(self):
        """Third set, probe 82 (refused for an honest writer): "(+{{up}})" was refused as value_altered.
        The builder chooses the form; this asserts only that at least one of these honest forms
        builds and the reader sees the plus sign right before the value."""
        _, read = self.data()
        self.value(read, "up", 'int(rows[2]["amount"]) - int(rows[0]["amount"])',
                   "The amount of the third row minus the amount of the first row.", unit="%")
        self.built("Sales rose by {{up}} over three days.\n")
        shown = []
        for line in ("Sales rose (+{{up}}) over three days.\n", "Sales rose +{{up}} over three days.\n",
                     'Sales rose ({{"+"}}{{up}}) over three days.\n', "Sales rose (+ {{up}}) over three days.\n"):
            outcome = self.build(line)
            if not outcome.refused and any(re.search(r"\+ ?20", text) for text in self.body_text(outcome.page["markdown"])):
                shown.append(line)
        self.assertTrue(shown, "no honest way to show a plus sign before a positive change")


if __name__ == "__main__":
    unittest.main()

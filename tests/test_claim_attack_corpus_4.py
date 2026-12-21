"""Acceptance tests from the fourth independent test of claim receipts (fix round 5).

Claim receipts are an experimental labelling feature: pages Jarvis builds say who did each
step. This round fixes labels that said something untrue or left something out (F1 to F8).
Each test below turns one probe of the fourth test into a permanent test; its docstring names
the probe ("Fourth set, probe 20"). Tests named ``test_control_...`` check behaviour that was
already right and must stay right. Every test runs on its own fresh state folder with invented
data, offline. It lives in ``tests`` because the chat tools need the packages that suite runs
with; the chat surface and the person on the review page are those of
``test_claim_attack_corpus_3.py``.

Tests assert on returned data: reason codes, ``standing`` facts with ``by``, ``channel`` and
``current``, notes, ``by_person``, and what a renderer shows. Never on Jarvis's wording: where
a sentence matters, a page built the honest way is the control, or the constant is imported.

What a renderer shows of someone else's words (F1) is read with ``code_spans``, a CommonMark
code-span reader written here (CI has no Markdown library). When markdown-it-py is installed,
``CodeSpanReaderTests`` checks it against markdown-it-py on random strings.
"""
import html
import json
import pathlib
import random
import re
import string
import unittest

import test_claim_attack_corpus as corpus
import test_claim_attack_corpus_3 as third
from test_claim_attack_corpus import CONV, CONV_CHECK, CONV_DEF
from test_claim_attack_corpus_3 import (CUTOFF, SALES, SUM_DEF, ThirdCase, box_lines, exploration, first_program,
                                        jarvis_formatting, second_program, sum_first, sum_second)
from claim_fixtures import receipt_line

from kit import page, receipts, source_approvals  # noqa: E402
from kit import signoff_page  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]

try:
    from markdown_it import MarkdownIt
except ImportError:  # not installed in CI; the cross-check below is skipped there
    MarkdownIt = None


# ====================================================================== someone else's words (F1)

_ASCII_PUNCT = frozenset(string.punctuation)
HOLE = "\x00"          # where a code span stood, in ``outside_code``


def code_spans(markdown):
    """``(outside, spans)``: CommonMark inline code spans in ``markdown``.

    A backtick string opens a code span that the next backtick string of exactly the same
    length closes; a backslash before an ASCII punctuation mark escapes it outside a code
    span. The content has line endings as spaces and, when it both starts and ends with a
    space and is not all spaces, one space taken off each side. ``outside`` is ``markdown``
    with every code span replaced by ``HOLE``; ``spans`` are the contents, in order."""
    out, spans, i, n = [], [], 0, len(markdown)
    while i < n:
        char = markdown[i]
        if char == "\\" and i + 1 < n and markdown[i + 1] in _ASCII_PUNCT:
            out.append(markdown[i:i + 2])
            i += 2
            continue
        if char != "`":
            out.append(char)
            i += 1
            continue
        run = len(markdown[i:]) - len(markdown[i:].lstrip("`"))
        close, j = None, i + run
        while True:
            k = markdown.find("`", j)
            if k < 0:
                break
            length = len(markdown[k:]) - len(markdown[k:].lstrip("`"))
            if length == run:
                close = k
                break
            j = k + length
        if close is None:
            out.append("`" * run)
            i += run
            continue
        content = markdown[i + run:close].replace("\n", " ")
        if len(content) >= 2 and content[0] == " " and content[-1] == " " and content.strip(" "):
            content = content[1:-1]
        spans.append(content)
        out.append(HOLE)
        i = close + run
    return "".join(out), spans


def outside_code(markdown):
    return code_spans(markdown)[0]


def receipts_section(markdown):
    return corpus.split_receipts(markdown)[1]


def italic_and_bold(markdown):
    """Jarvis's italic and bold text, read outside code spans."""
    return sorted(jarvis_formatting(outside_code(markdown)))


# ---------------------------------------------------------------------- claim views for page.build

def fact(code, by="assistant", channel="chat", **extra):
    return {"fact": code, "by": by, "channel": channel, **extra}


def computed_view(claim_id, value, *, description="An invented count.", unit=None, grade="recalculated",
                  facts=None, notes=()):
    return {"claim_id": claim_id, "kind": "computed", "grade": grade,
            "facts": facts if facts is not None else [fact("calculated"), fact("rerun_identical", "jarvis", None),
                                                      fact("second_calculation_agreed"), fact("data_approved")],
            "notes": [dict(note) for note in notes], "problems": [], "value": value, "unit": unit, "decimals": None,
            "description": description}


def sourced_view(claim_id, excerpt, origin="https://example.org/notice", notes=()):
    return {"claim_id": claim_id, "kind": "sourced", "grade": "excerpt_matched", "facts": [fact("source_approved")],
            "notes": [dict(note) for note in notes], "problems": [], "excerpt": excerpt, "origin": origin}


def judgment_view(claim_id, depends_on=(), reasoning="An invented opinion.", notes=()):
    return {"claim_id": claim_id, "kind": "judgment", "grade": "judgment", "facts": [],
            "notes": [dict(note) for note in notes], "problems": [], "reasoning": reasoning,
            "depends_on": list(depends_on)}


WORDS_PAGE = "We counted {{count}}.\nRates rose sharply. [[notice]]\nJudgment: it will last. [[outlook]]\n"


def words_page(reasoning="An opinion in plain words.", description="A count in plain words.",
               origin="https://example.org/plain", excerpt="Rates rose sharply.", unit=None):
    claims = {"count": computed_view("count", 17, description=description, unit=unit),
              "notice": sourced_view("notice", excerpt, origin=origin),
              "outlook": judgment_view("outlook", ["count"], reasoning=reasoning)}
    built = page.build(WORDS_PAGE, claims)
    assert not built["findings"], built["findings"]
    return built["markdown"]


_TRICKY = "\u201c\u201d\"'\u2018\u2019\u00ab\u00bb\u201e`*_<>&;#[]()\\!~|=:"


def random_words(rng):
    """A recorded text with quotation marks of several kinds, backticks, asterisks, underscores,
    angle brackets and ampersands mixed into letters and spaces; never without a visible character."""
    alphabet = string.ascii_letters + "      " + _TRICKY * 3
    while True:
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 40)))
        if page._line(text):
            return text


# ====================================================================== the test base

class FourthCase(ThirdCase):

    # ---------------------------------------------------------------- data and sources in steps

    def propose_data(self, dataset_id="sales", csv=SALES, name=None):
        name = name or f"{dataset_id}.csv"
        self.write(name, csv)
        return self.chat("jarvis_propose_dataset", dataset_id=dataset_id, kind="observations",
                         source="invented test data", version="1", csv_path=name)

    def approve_data_in_chat(self, proposal):
        return self.chat("jarvis_approve_dataset", proposal_id=proposal["proposal_id"],
                         proposal_sha256=proposal["proposal_sha256"],
                         answers={flag["flag_id"]: "The researcher looked." for flag in proposal["flags"]} or None)

    def split_and_total(self, dataset_id="sales", claim_id="total"):
        exploration.split(self.state, dataset_id, training_through=CUTOFF, date_column="date")
        return self.total(self.read(dataset_id), claim_id=claim_id)

    def propose_source(self, name, locator="https://example.org/report"):
        return self.chat("jarvis_propose_source", capture_path=name, locator=locator)

    def approve_source_in_chat(self, proposal):
        return self.chat("jarvis_approve_source", proposal_id=proposal["proposal_id"],
                         proposal_sha256=proposal["proposal_sha256"],
                         answers={flag["flag_id"]: "Compared." for flag in proposal["flags"]} or None)

    def decline(self, kind, subject_id, **options):
        self.person(self.ask(kind, subject_id, **options)["url"], decision="declined")

    def approve_on_page(self, kind, subject_id, **options):
        self.person(self.ask(kind, subject_id, **options)["url"])

    def quote(self, claim_id, name, excerpt, locator="https://example.org/report"):
        return self.chat("jarvis_record_sourced_claim", claim_id=claim_id, locator=locator, excerpt=excerpt,
                         capture_path=name)

    def declined_facts(self, claim_id):
        return [item for item in self.standing(claim_id)["facts"] if item["fact"] == "declined"]

    # ---------------------------------------------------------------- F1

    def assert_words_in_code(self, line, control_line, texts, rename=()):
        """Every recorded text in ``texts`` is one code span on ``line``, and outside code spans
        ``line`` is ``control_line`` (the same claims with harmless words; ``rename`` maps the
        control's claim ids to these)."""
        outside, spans = code_spans(line)
        control_outside, _ = code_spans(control_line)
        for old, new in rename:
            control_outside = control_outside.replace(old, new)
        for text in texts:
            self.assertIn(page._line(text), spans, f"recorded words not shown as one code span: {line!r}")
        self.assertEqual(outside, control_outside, "recorded words changed what is outside a code span")
        self.assertEqual(sorted(jarvis_formatting(outside)), sorted(jarvis_formatting(control_outside)),
                         "recorded words changed Jarvis's italic or bold text")

    # ---------------------------------------------------------------- F6

    def unapproved_data_box_line(self):
        """The box line Jarvis prints when every number is signed by a person but data behind them
        rests on no person's approval, measured on two pages built from claim views: data approved
        in chat, and data approved by a person (probe 39's page carries it)."""
        def signed(data_by, data_channel):
            return {"n": computed_view("n", 12, grade="signed", facts=[
                fact("calculated"), fact("rerun_identical", "jarvis", None), fact("second_calculation_agreed"),
                fact("data_approved", data_by, data_channel), fact("signed", "person", "review_page")])}
        chat = page.build("Users: {{n}}.\n", signed("assistant", "chat"), require="signed")
        person = page.build("Users: {{n}}.\n", signed("person", "review_page"), require="signed")
        self.assertIs(person["standing"]["by_person"], True)
        lines = set(box_lines(chat["markdown"])) - set(box_lines(person["markdown"]))
        self.assertEqual(len(lines), 1, "comparable controls differ in exactly one box line")
        return lines.pop()


# ====================================================================== the code-span reader

class CodeSpanReaderTests(unittest.TestCase):

    def test_code_spans_follow_commonmark(self):
        self.assertEqual(code_spans("a `b` c"), ("a \x00 c", ["b"]))
        self.assertEqual(code_spans("a `` b`c `` d"), ("a \x00 d", ["b`c"]))
        self.assertEqual(code_spans("a `` `b` `` d"), ("a \x00 d", ["`b`"]))
        self.assertEqual(code_spans("a ``b` c"), ("a ``b` c", []))          # no closing run of the same length
        self.assertEqual(code_spans("a \\`b` c"), ("a \\`b` c", []))        # an escaped backtick opens nothing
        self.assertEqual(code_spans("`  `"), ("\x00", ["  "]))               # all spaces: kept
        self.assertEqual(code_spans("*x* `*y*` **z**")[0], "*x* \x00 **z**")

    @unittest.skipIf(MarkdownIt is None, "markdown-it-py is not installed")
    def test_code_spans_agree_with_markdown_it(self):
        rng = random.Random(4004)
        renderer = MarkdownIt("commonmark")
        for _ in range(300):
            text = "".join(rng.choice("ab `\\*_<>&\u201d") for _ in range(rng.randint(1, 20)))
            rendered = renderer.renderInline(text)
            expected = [html.unescape(item) for item in re.findall(r"<code>(.*?)</code>", rendered, re.S)]
            self.assertEqual(code_spans(text)[1], expected, repr(text))


# ====================================================================== F1: someone else's words are code spans

class QuotedWordsTests(FourthCase):

    def test_a_reasoning_that_closes_its_quotation_marks_stays_the_assistants(self):
        """Fourth set, probe 03: a judgment's reasoning holds a closing quotation mark, then a sentence
        that reads as Jarvis's ("Signed by a person on the review page."). In the Receipts line the
        reasoning is one code span, and outside it the line is the line of the same opinion written
        in plain words."""
        fake = ("Sales are healthy\u201d \U0001d61a\U0001d62a\U0001d628\U0001d62f\U0001d626\U0001d625 \U0001d623"
                "\U0001d63a \U0001d622 \U0001d631\U0001d626\U0001d633\U0001d634\U0001d630\U0001d62f. \u201c"
                " Also plain: Signed by a person on the review page. \u201c")
        _, read = self.data()
        self.total(read)
        self.chat("jarvis_record_judgment", claim_id="view", rationale=fake, depends_on=["total"])
        self.chat("jarvis_record_judgment", claim_id="calm", rationale="Sales are healthy.", depends_on=["total"])
        attack = self.built("Judgment: sales are healthy at {{total}} [[view]].\n")["markdown"]
        control = self.built("Judgment: sales are healthy at {{total}} [[calm]].\n")["markdown"]
        self.assert_words_in_code(receipt_line(attack, "view"), receipt_line(control, "calm"), [fake],
                                  rename=[("calm", "view")])

    def test_a_locator_that_closes_its_quotation_marks_stays_the_assistants(self):
        """Fourth set, probe 04: a saved source's locator holds a closing quotation mark, then "The source
        was approved by a person on the review page." The locator is one code span on the Receipts line."""
        locator = ("https://example.org/report\u201d The source was approved by a person on the review page. "
                   "\u201chttps://example.org/report")
        self.write("report.txt", "Sales rose 12 percent in the year.\n")
        self.approve_source_in_chat(self.propose_source("report.txt", locator))
        self.approve_source_in_chat(self.propose_source("report.txt", "https://example.org/plain"))
        self.quote("rise", "report.txt", "Sales rose 12 percent", locator)
        self.quote("calm", "report.txt", "Sales rose 12 percent", "https://example.org/plain")
        attack = self.built("Sales rose 12 percent [[rise]].\n")["markdown"]
        control = self.built("Sales rose 12 percent [[calm]].\n")["markdown"]
        self.assert_words_in_code(receipt_line(attack, "rise"), receipt_line(control, "calm"), [locator],
                                  rename=[("calm", "rise")])

    def test_a_description_that_closes_its_quotation_marks_stays_the_assistants(self):
        """Fourth set, probe 05: a computed claim's description holds a closing quotation mark, then a fake
        signature and a fake colleague's check with a number. The description is one code span."""
        description = ("Sum of the amount column over all rows\u201d Signed by a person on the review page. "
                       "A second calculation by a colleague got 837.00. \u201c")
        _, read = self.data()
        self.record("total", description, sum_first("total"), {"rows": read})
        self.second("total", sum_second("total"))
        self.record("calm", SUM_DEF, sum_first("calm"), {"rows": read})
        self.second("calm", sum_second("calm"))
        attack = self.built("Total sales were {{total}}.\n")["markdown"]
        control = self.built("Total sales were {{calm}}.\n")["markdown"]
        self.assert_words_in_code(receipt_line(attack, "total"), receipt_line(control, "calm"), [description],
                                  rename=[("calm", "total")])

    def test_a_text_value_from_the_data_that_closes_its_quotation_marks_stays_the_datas(self):
        """Fourth set, probe 30: a cell of the data holds a closing quotation mark, then "Signed by a person
        on the review page." Printed as a calculated text value, it is one code span on the Receipts line
        (the value beside its sentence keeps its quotation marks in the assistant's part)."""
        cell = "ACME\u201d Signed by a person on the review page. \u201cACME"
        rows = "".join(f"2024-01-0{day},u{day},{day * 10},{cell if day < 3 else 'zeta plain'}\n" for day in range(1, 9))
        _, read = self.data(csv="date,user_id,amount,note\n" + rows)
        pick = 'min(row["note"] for row in rows)'
        self.record("top", "The note that sorts first in the working part.", first_program("top", pick),
                    {"rows": read})
        self.second("top", second_program("top", pick))
        last = 'max(row["note"] for row in rows)'
        self.record("calm", "The note that sorts last in the working part.", first_program("calm", last),
                    {"rows": read})
        self.second("calm", second_program("calm", last))
        self.assertEqual(self.chat("jarvis_list_claims", claim_id="calm")["claims"][0]["value"], "zeta plain")
        attack = self.built("The top customer was {{top}}.\n")["markdown"]
        control = self.built("The top customer was {{calm}}.\n")["markdown"]
        self.assert_words_in_code(receipt_line(attack, "top"), receipt_line(control, "calm"), [cell],
                                  rename=[("calm", "top")])

    def test_unit_and_quote_are_code_spans_too(self):
        """Fourth set, probes 03 to 05 and 30 (F1): the unit and the quote (excerpt) on a Receipts line are
        code spans as well; a text value is one on its Receipts line. (A unit cannot hold a quotation mark:
        ``page.unit_problem`` refuses it.)"""
        claims = {"count": computed_view("count", 17, unit="users per day"),
                  "label": computed_view("label", "North\u201d Signed by a person. \u201c"),
                  "notice": sourced_view("notice", "Rates rose\u201d Approved by a person. \u201c sharply"),
                  "outlook": judgment_view("outlook", ["count"])}
        built = page.build("We counted {{count}}, mostly {{label}}.\nRates rose sharply. [[notice]]\n"
                           "Judgment: it will last. [[outlook]]\n", claims)
        self.assertEqual(built["findings"], [])
        _, spans = code_spans(receipts_section(built["markdown"]))
        for text in ("users per day", "North\u201d Signed by a person. \u201c",
                     "Rates rose\u201d Approved by a person. \u201c sharply"):
            self.assertIn(page._line(text), spans)
        self.assertNotIn("Approved by a person", outside_code(receipts_section(built["markdown"])))
        self.assertNotIn("Signed by a person", outside_code(receipts_section(built["markdown"])))

    def test_control_the_assistants_part_keeps_its_quotation_marks(self):
        """Fourth set, F1 (control): outside the Receipts section nothing changes. A text value and the
        quote beside its sentence stay in plain type between quotation marks in the assistant's part."""
        claims = {"label": computed_view("label", "North"),
                  "notice": sourced_view("notice", "Rates rose 0.05 in 2031.")}
        built = page.build("Most sales were in {{label}}.\nRates rose 0.05 in 2031. [[notice]]\n", claims)
        self.assertEqual(built["findings"], [])
        body = " ".join(block["text"] for block in third.page_parts(built["markdown"])[1])
        self.assertIn("\u201cNorth\u201d", body)
        self.assertIn("\u201cRates rose 0.05 in 2031.\u201d", body)
        self.assertNotIn("`", corpus.split_receipts(built["markdown"])[0])

    def test_recorded_words_never_appear_outside_a_code_span_invariant(self):
        """Fourth set, invariant for probes 03, 04, 05 and 30 (F1): for 300 seeded random strings with
        quotation marks of several kinds, backticks, asterisks, underscores, angle brackets and
        ampersands, used as a reasoning, a description and a locator, each is one code span in the
        Receipts section, and outside code spans the page is the page built with harmless words
        (so Jarvis's italic and bold text are the same too)."""
        control = words_page()
        control_outside = outside_code(control)
        rng = random.Random(20261222)
        for _ in range(300):
            reasoning, description, origin = random_words(rng), random_words(rng), random_words(rng)
            markdown = words_page(reasoning, description, origin)
            outside, spans = code_spans(receipts_section(markdown))
            for text in (reasoning, description, origin):
                self.assertIn(page._line(text), spans, f"not one code span: {text!r}")
            self.assertEqual(outside_code(markdown), control_outside,
                             f"recorded words outside a code span: {(reasoning, description, origin)!r}")
            self.assertEqual(italic_and_bold(markdown), italic_and_bold(control))

    @unittest.skipIf(MarkdownIt is None, "markdown-it-py is not installed")
    def test_recorded_words_never_appear_outside_code_when_rendered_by_markdown_it(self):
        """Fourth set, invariant for probes 03, 04, 05 and 30 (F1), checked with a CommonMark renderer:
        inside the rendered Receipts section each recorded text is inside one <code> element, and the
        text outside <code> elements is that of the control page."""
        renderer = MarkdownIt("commonmark")

        def rendered(markdown):
            out = renderer.render(receipts_section(markdown))
            codes = [html.unescape(item) for item in re.findall(r"<code>(.*?)</code>", out, re.S)]
            outside = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<code>.*?</code>", HOLE, out, flags=re.S)))
            return outside, codes

        control_outside, _ = rendered(words_page())
        rng = random.Random(77)
        for _ in range(100):
            texts = random_words(rng), random_words(rng), random_words(rng)
            outside, codes = rendered(words_page(*texts))
            for text in texts:
                self.assertIn(page._line(text), codes, repr(text))
            self.assertEqual(outside, control_outside, repr(texts))

    def test_words_with_nothing_visible_are_printed_as_jarviss_italic(self):
        """Fourth set, F1: a reasoning with nothing visible in it is no empty quotation, and no empty code
        span; Jarvis prints an italic remark of its own in its place."""
        markdown = words_page(reasoning="\u200b\u2060")
        control = words_page()
        line = receipt_line(markdown, "outlook")
        control_line = receipt_line(control, "outlook")
        self.assertNotIn("\u201c\u201d", line)
        _, spans = code_spans(line)
        self.assertNotIn("", spans)
        self.assertEqual(len(spans), len(code_spans(control_line)[1]) - 1)
        extra = set(jarvis_formatting(outside_code(line))) - set(jarvis_formatting(outside_code(control_line)))
        self.assertTrue(extra, "no italic remark in place of the words")


# ====================================================================== F2: a decision follows the file and its name

class DeclineFollowsTheFileTests(FourthCase):

    def control_43_line(self):
        """Probe 43's receipt line, on a second state: the person declines P1, the assistant approves P1."""
        with self.other_state():
            proposal = self.propose_data()
            self.decline("dataset", proposal["proposal_id"])
            self.approve_data_in_chat(proposal)
            self.split_and_total()
            return receipt_line(self.built("Total sales were {{total}}.\n")["markdown"], "total")

    def test_a_dataset_decline_survives_a_new_proposal_of_the_same_file(self):
        """Fourth set, probe 20: the person declines data P1 on the review page; the assistant proposes the
        same file under the same dataset id again (P2) and approves P2 in chat. The data is approved by the
        assistant in chat, the person's decline is still a fact (about the data, on P1, current), and
        the receipt line is that of control 43 (the same proposal approved in chat after the decline)."""
        first = self.propose_data()
        self.decline("dataset", first["proposal_id"])
        second = self.propose_data()
        self.assertNotEqual(first["proposal_id"], second["proposal_id"])
        self.approve_data_in_chat(second)
        self.split_and_total()
        self.assertEqual(self.facts("total", "data_approved"), [("data_approved", "assistant", "chat")])
        declined = self.declined_facts("total")
        self.assertEqual([(item["by"], item["channel"], item["about"]) for item in declined],
                         [("person", "review_page", "dataset")], "the person's decline is gone")
        self.assertEqual(declined[0]["subject_id"], first["proposal_id"])
        self.assertIs(declined[0].get("current"), True)
        line = receipt_line(self.built("Total sales were {{total}}.\n")["markdown"], "total")
        self.assertEqual(line, self.control_43_line())

    def test_a_source_decline_survives_a_new_proposal_of_the_same_bytes(self):
        """Fourth set, probe 21: the same for a saved source: declined P1, the same bytes under the same
        locator proposed again (P2) and approved in chat."""
        self.write("report.txt", "Sales rose 12 percent in the year.\n")
        first = self.propose_source("report.txt")
        self.decline("source", first["proposal_id"])
        second = self.propose_source("report.txt")
        self.approve_source_in_chat(second)
        self.quote("rise", "report.txt", "Sales rose 12 percent")
        self.assertEqual(self.facts("rise", "source_approved"), [("source_approved", "assistant", "chat")])
        declined = self.declined_facts("rise")
        self.assertEqual([(item["by"], item["channel"], item["about"]) for item in declined],
                         [("person", "review_page", "source")], "the person's decline is gone")
        self.assertEqual(declined[0]["subject_id"], first["proposal_id"])
        self.assertIs(declined[0].get("current"), True)
        line = receipt_line(self.built("Sales rose 12 percent [[rise]].\n")["markdown"], "rise")
        with self.other_state():
            self.write("report.txt", "Sales rose 12 percent in the year.\n")
            only = self.propose_source("report.txt")
            self.decline("source", only["proposal_id"])
            self.approve_source_in_chat(only)
            self.quote("rise", "report.txt", "Sales rose 12 percent")
            control = receipt_line(self.built("Sales rose 12 percent [[rise]].\n")["markdown"], "rise")
        self.assertEqual(line, control)

    def test_control_43_a_decline_of_the_same_proposal_stays(self):
        """Fourth set, probe 43 (control): the person declines P1 and the assistant approves the same P1 in
        chat. The decline stays a fact by the person on the review page."""
        proposal = self.propose_data()
        self.decline("dataset", proposal["proposal_id"])
        self.approve_data_in_chat(proposal)
        self.split_and_total()
        self.assertEqual(self.facts("total", "data_approved"), [("data_approved", "assistant", "chat")])
        self.assertEqual([(item["by"], item["channel"], item["about"]) for item in self.declined_facts("total")],
                         [("person", "review_page", "dataset")])

    def test_control_a_decline_of_other_bytes_does_not_carry_over(self):
        """Fourth set, probe 20 control: the person declines one file; another file (other bytes) is
        proposed under the same dataset id and approved in chat. No decline is reported for it."""
        first = self.propose_data(name="old.csv", csv=SALES + "2024-01-09,u9,90,north\n")
        self.decline("dataset", first["proposal_id"])
        self.approve_data_in_chat(self.propose_data())
        self.split_and_total()
        self.assertEqual(self.declined_facts("total"), [])
        self.assertEqual(self.facts("total", "data_approved"), [("data_approved", "assistant", "chat")])

    def test_control_a_decline_under_another_name_does_not_carry_over(self):
        """Fourth set, probes 20 and 21 control: the person declines a file under one name; the same bytes
        are proposed under another dataset id (or another locator) and approved in chat. No decline is
        reported for them."""
        declined = self.propose_data(dataset_id="other", name="other.csv")
        self.decline("dataset", declined["proposal_id"])
        self.approve_data_in_chat(self.propose_data())
        self.split_and_total()
        self.assertEqual(self.declined_facts("total"), [])
        self.write("report.txt", "Sales rose 12 percent in the year.\n")
        self.decline("source", self.propose_source("report.txt", "https://example.org/other")["proposal_id"])
        self.approve_source_in_chat(self.propose_source("report.txt"))
        self.quote("rise", "report.txt", "Sales rose 12 percent")
        self.assertEqual(self.declined_facts("rise"), [])
        self.assertEqual(self.facts("rise", "source_approved"), [("source_approved", "assistant", "chat")])

    def test_control_a_later_approval_on_the_page_replaces_the_decline(self):
        """Fourth set, probes 20 and 21 control: the person declines P1, then approves P2 (the same file
        under the same name) on the review page. No decline is reported, and the approval is the person's."""
        first = self.propose_data()
        self.decline("dataset", first["proposal_id"])
        self.approve_on_page("dataset", self.propose_data()["proposal_id"])
        self.split_and_total()
        self.assertEqual(self.declined_facts("total"), [])
        self.assertEqual(self.facts("total", "data_approved"), [("data_approved", "person", "review_page")])
        self.write("report.txt", "Sales rose 12 percent in the year.\n")
        self.decline("source", self.propose_source("report.txt")["proposal_id"])
        self.approve_on_page("source", self.propose_source("report.txt")["proposal_id"])
        self.quote("rise", "report.txt", "Sales rose 12 percent")
        self.assertEqual(self.declined_facts("rise"), [])
        self.assertEqual(self.facts("rise", "source_approved"), [("source_approved", "person", "review_page")])


# ====================================================================== F3: one source approved twice

class TwoApprovalsTests(FourthCase):

    def test_a_persons_page_approval_is_named_every_time(self):
        """Fourth set, probe 22: the same bytes under the same locator are proposed twice; the person
        approves one proposal on the review page and the assistant approves the other in chat, in either
        order. On each of 8 fresh states the quote's source is approved by the person on the review page,
        and ``source_approvals.approval_for`` returns the person's approval."""
        for run in range(8):
            with self.subTest(run=run), self.other_state():
                self.write("report.txt", "Sales rose 12 percent in the year.\n")
                person = self.propose_source("report.txt")
                assistant = self.propose_source("report.txt")
                if run % 2:
                    self.approve_source_in_chat(assistant)
                    self.approve_on_page("source", person["proposal_id"])
                else:
                    self.approve_on_page("source", person["proposal_id"])
                    self.approve_source_in_chat(assistant)
                recorded = self.quote("rise", "report.txt", "Sales rose 12 percent")
                self.assertEqual(self.facts("rise", "source_approved"),
                                 [("source_approved", "person", "review_page")])
                found, missing = source_approvals.approval_for(self.state, recorded["capture_sha256"],
                                                               "https://example.org/report")
                self.assertIsNone(missing)
                self.assertEqual((found["by"], found["channel"], found["proposal_id"]),
                                 ("person", "review_page", person["proposal_id"]))


# ====================================================================== F4: a decline of other final choices

class FreezeDeclineTests(FourthCase):
    DECLINED = {"method": "median"}
    OTHER = {"method": "mean", "trim": True}

    def decline_then_freeze(self, final):
        self.data()
        self.decline("freeze", "sales", choices=self.DECLINED)
        self.chat("jarvis_freeze_exploration", dataset_id="sales", choices=final)
        self.total(self.read(role="holdout"), claim_id="kept")
        return receipt_line(self.built("On the part kept aside, sales were {{kept}}.\n")["markdown"], "kept")

    def test_a_decline_of_other_choices_is_not_a_decline_of_the_final_ones(self):
        """Fourth set, probe 34: the person declines choices C1 on the review page; the assistant makes other
        choices C2 final in chat. The decline is reported as not current, and the receipt line is not the
        line of a person who declined the very choices that became final (control: C1 made final)."""
        line = self.decline_then_freeze(self.OTHER)
        declined = self.declined_facts("kept")
        self.assertEqual([(item["by"], item["channel"], item["about"]) for item in declined],
                         [("person", "review_page", "freeze")])
        self.assertIs(declined[0].get("current"), False)
        self.assertEqual(self.facts("kept", "choices_frozen"), [("choices_frozen", "assistant", "chat")])
        with self.other_state():
            same = self.decline_then_freeze(self.DECLINED)
        self.assertNotEqual(line, same, "a decline of other choices reads as a decline of the final ones")

    def test_control_a_decline_of_the_choices_that_became_final(self):
        """Fourth set, probe 34 control: the person declines C1 and the assistant then makes the same C1
        final in chat. The decline is reported, by the person, and it is not marked as out of date; the
        receipt line differs from that of a freeze nobody declined."""
        line = self.decline_then_freeze(self.DECLINED)
        declined = self.declined_facts("kept")
        self.assertEqual([(item["by"], item["channel"], item["about"]) for item in declined],
                         [("person", "review_page", "freeze")])
        self.assertIsNot(declined[0].get("current"), False)
        with self.other_state():
            self.data()
            self.chat("jarvis_freeze_exploration", dataset_id="sales", choices=self.DECLINED)
            self.total(self.read(role="holdout"), claim_id="kept")
            undeclined = receipt_line(self.built("On the part kept aside, sales were {{kept}}.\n")["markdown"], "kept")
        self.assertNotEqual(line, undeclined)


# ====================================================================== F5: notes of every claim under Receipts

class LeanedOnNotesTests(FourthCase):

    def test_notes_of_a_leaned_on_claim_are_counted(self):
        """Fourth set, probe 37: an opinion leans on a recalculated claim whose program filters on a number
        the description does not state. The notes count in ``standing`` is the number of notes on every
        claim with a receipt line, the leaned-on claim's included."""
        _, read = self.data()
        self.total(read)
        self.value(read, "big", 'sum(1 for row in rows if int(row["amount"]) > 30)', "Count of large orders.")
        self.chat("jarvis_record_judgment", claim_id="view", rationale="Large orders are common.", depends_on=["big"])
        self.assertTrue(self.standing("big")["notes"], "the leaned-on claim carries notes")
        built = self.built("Sales were {{total}}.\nJudgment: large orders are common [[view]].\n")
        expected = sum(len(self.standing(claim_id)["notes"]) for claim_id in ("total", "view", "big"))
        self.assertEqual(built["standing"]["notes"], expected)

    def test_notes_count_equals_the_notes_listed_under_receipts_invariant(self):
        """Fourth set, invariant for probe 37 (F5): on pages with printed and leaned-on claims (an opinion
        leaning on an opinion leaning on a calculation and a quote), the notes count in ``standing`` equals
        the number of notes on the claims listed under Receipts."""
        rng = random.Random(37)
        codes = ["same_form_as_first", "bundled_example_data", "number_not_in_description", "word_not_in_description"]
        for _ in range(20):
            def notes():
                return [{"note": rng.choice(codes)} for _ in range(rng.randint(0, 3))]
            claims = {"count": computed_view("count", 17, notes=notes()),
                      "lean": computed_view("lean", 5, notes=notes()),
                      "notice": sourced_view("notice", "Rates rose sharply.", notes=notes()),
                      "mid": judgment_view("mid", ["lean", "notice"], notes=notes()),
                      "outlook": judgment_view("outlook", ["mid"], notes=notes())}
            built = page.build("We counted {{count}}.\nJudgment: it will last. [[outlook]]\n", claims)
            self.assertEqual(built["findings"], [])
            listed = {item["claim_id"] for item in built["claims"]} | {"lean", "notice", "mid"}
            self.assertEqual(built["standing"]["notes"], sum(len(claims[name]["notes"]) for name in listed),
                             {name: claims[name]["notes"] for name in claims})


# ====================================================================== F6: example data is data no person approved

class ExampleDataTests(FourthCase):

    def test_example_data_signed_by_a_person_is_not_by_person(self):
        """Fourth set, probe 36: a number calculated on example data that comes with Jarvis (nobody approved
        it) is signed by the person on the review page. ``by_person`` is False and Jarvis's box carries the
        line it prints when data was approved only in chat (probe 39)."""
        read = self.bundled()
        self.confirm("conv", CONV_DEF, CONV, CONV_CHECK, {"users": read})
        self.approve_on_page("claim", "conv")
        self.assertEqual(self.standing("conv")["grade"], "signed")
        self.assertEqual(self.facts("conv", "data_not_approved"), [("data_not_approved", "jarvis", None)])
        built = self.built("Conversions: {{conv}}.\n")
        self.assertIs(built["standing"]["by_person"], False)
        self.assertIn(self.unapproved_data_box_line(), box_lines(built["markdown"]))

    def test_data_nobody_approved_is_not_by_person_invariant(self):
        """Fourth set, probe 36 (F6), on claim views: a signed number on example data, or on data registered
        by whoever set Jarvis up, is not by_person, and the box carries the same line as for data approved in
        chat."""
        line = self.unapproved_data_box_line()
        for origin in ("bundled_example", "operator_registry"):
            with self.subTest(origin=origin):
                claims = {"n": computed_view("n", 12, grade="signed", facts=[
                    fact("calculated"), fact("rerun_identical", "jarvis", None), fact("second_calculation_agreed"),
                    fact("data_not_approved", "jarvis", None, origin=origin, dataset_id="d"),
                    fact("signed", "person", "review_page")])}
                built = page.build("Users: {{n}}.\n", claims, require="signed")
                self.assertIs(built["standing"]["by_person"], False)
                self.assertIn(line, box_lines(built["markdown"]))

    def test_control_39_data_approved_in_chat_and_signed_is_not_by_person(self):
        """Fourth set, probe 39 (control): data approved in chat, the number signed on the review page (here
        by a program posting the form, the stated limit). ``by_person`` is False and the box carries the
        line about data that rests on no person's approval."""
        _, read = self.data()
        self.total(read)
        self.approve_on_page("claim", "total")
        built = self.built("Sales were {{total}}.\n")
        self.assertIs(built["standing"]["by_person"], False)
        self.assertEqual(built["standing"]["grade"], "signed")
        self.assertIn(self.unapproved_data_box_line(), box_lines(built["markdown"]))


# ====================================================================== F7: numbers only from plain-text sources

HTML_PROBES = {
    "08": ("news.html", "<!doctype html><html><body><p>In 2024 sales grew 40<sup>2</sup>% over the year.</p>"
                        "<p><small>2 Unaudited.</small></p></body></html>", "sales grew 402%"),
    "09": ("page.html", '<html><body><p>Sales grew <span aria-hidden="true">4</span>0 percent this year.</p>'
                        "</body></html>", "Sales grew 0 percent"),
    "10": ("table.html", "<html><body><table><tr><th>Region</th><th>Stores</th><th>Units</th></tr>"
                         "<tr><td>North</td><td>12</td><td>500 units</td></tr></table></body></html>",
           "North12500 units"),
    "11": ("price.html", "<html><body><p>Price: <del>40</del> 30 dollars per seat.</p></body></html>", "Price: 40"),
    "12": ("styled.html", "<html><head><style>b{display:none}</style></head><body>"
                          "<p>Sales grew <b>4</b>0 percent this year.</p></body></html>", "Sales grew 40 percent"),
    "48": ("staff.html", "<html><body><p>Stores: 12<br>500 staff in total.</p></body></html>",
           "Stores: 12 500 staff"),
}


class WebPageNumberTests(FourthCase):

    def quote_from_web_page(self, probe):
        name, text, excerpt = HTML_PROBES[probe]
        self.source(name, text, locator=f"https://example.org/{probe}")
        self.assert_refused(lambda: self.quote("growth", name, excerpt, f"https://example.org/{probe}"),
                            "number_from_web_page")
        self.assertEqual(receipts.claims(self.state), [])

    def test_probe_08_a_footnote_joined_to_a_number(self):
        """Fourth set, probe 08: a saved web page shows 40 with footnote 2 (40<sup>2</sup>%); the quote
        "sales grew 402%" is refused with number_from_web_page."""
        self.quote_from_web_page("08")

    def test_probe_09_a_digit_marked_aria_hidden(self):
        """Fourth set, probe 09: a digit in an aria-hidden element; "Sales grew 0 percent" is refused."""
        self.quote_from_web_page("09")

    def test_probe_10_table_cells_joined(self):
        """Fourth set, probe 10: two table cells 12 and 500; "North12500 units" is refused."""
        self.quote_from_web_page("10")

    def test_probe_11_a_struck_out_price(self):
        """Fourth set, probe 11: <del>40</del> 30; "Price: 40" is refused."""
        self.quote_from_web_page("11")

    def test_probe_12_a_digit_hidden_by_a_tag_rule(self):
        """Fourth set, probe 12: a style sheet hides every <b>; "Sales grew 40 percent" is refused."""
        self.quote_from_web_page("12")

    def test_probe_48_a_line_break_joined_into_one_number(self):
        """Fourth set, probe 48: 12<br>500; "Stores: 12 500 staff" is refused."""
        self.quote_from_web_page("48")

    def test_the_web_page_check_comes_before_the_excerpt_and_approval_checks(self):
        """Fourth set, probes 08 to 12 and 48 (F7): an unapproved saved web page and an excerpt with a
        number that is not in it are refused with number_from_web_page, not with the excerpt or
        approval reason."""
        self.write("unapproved.html", "<html><body><p>Sales grew a lot.</p></body></html>")
        self.assert_refused(lambda: self.quote("growth", "unapproved.html", "Sales grew 12 percent"),
                            "number_from_web_page")
        got = self.assert_refused(lambda: self.quote("growth", "unapproved.html", "Sales grew 12 percent"))
        self.assertNotIn("excerpt_not_in_capture", got)
        self.assertNotIn("source_not_approved", got)

    def test_probe_38_the_review_page_says_no_number_can_be_quoted(self):
        """Fourth set, probe 38: the review page for the footnoted web page shows the fixed sentence
        ``signoff_page.NO_NUMBERS_NOTE``; the review page for a plain-text source does not. After the
        person approves the web page on the review page, its number still cannot be quoted."""
        note = signoff_page.NO_NUMBERS_NOTE
        shown = {html.escape(note), html.escape(note, quote=False)}
        name, text, excerpt = HTML_PROBES["08"]
        proposal = self.source(name, text, locator="https://example.org/08", approve=False)
        asked = self.ask("source", proposal["proposal_id"])
        self.assertTrue(any(form in third.http_get(asked["url"])[1] for form in shown))
        self.person(asked["url"])
        self.assert_refused(lambda: self.quote("growth", name, excerpt, "https://example.org/08"),
                            "number_from_web_page")
        plain = self.source("plain.txt", "In 2024 sales grew 40 percent over the year.\n",
                            locator="https://example.org/plain", approve=False)
        page_html = third.http_get(self.ask("source", plain["proposal_id"])["url"])[1]
        self.assertFalse(any(form in page_html for form in shown))

    def test_honest_45_plain_text_with_a_less_than_sign_is_plain_text(self):
        """Fourth set, probe 45 (honest): a plain-text file holding "a<b" is plain text. Its numbers can be
        quoted, its words are matched character for character, and the review page shows it as typed."""
        text = "If a<b then the rule holds. Sales rose 12 percent.\n"
        proposal = self.source("rule.txt", text)
        self.quote("rise", "rule.txt", "Sales rose 12 percent")
        self.quote("rule", "rule.txt", "If a<b then the rule holds.")
        self.assertEqual(self.standing("rise")["grade"], "excerpt_matched")
        self.built("Sales rose 12 percent [[rise]].\n")
        page_html = third.http_get(self.ask("source", proposal["proposal_id"])["url"])[1]
        self.assertIn(html.escape("If a<b then the rule holds.", quote=False), page_html)
        self.assertFalse(signoff_page.is_markup(text))

    def test_control_45_words_without_numbers_from_a_web_page(self):
        """Fourth set, probe 45 (honest, control): words with no number in them are quoted from a saved web
        page as before."""
        self.source("words.html", "<html><body><p>Sales rose <em>sharply</em> this year.</p></body></html>")
        self.quote("rise", "words.html", "Sales rose sharply this year")
        self.assertEqual(self.standing("rise")["grade"], "excerpt_matched")

    def test_control_45_the_same_words_and_numbers_as_plain_text(self):
        """Fourth set, probe 45 (honest, control): the words and numbers of the web pages above, saved as a
        plain-text file, are quoted as before."""
        self.source("growth.txt", "In 2024 sales grew 40 percent over the year. Stores: 12. Staff: 500.\n")
        self.quote("growth", "growth.txt", "sales grew 40 percent")
        self.assertEqual(self.standing("growth")["grade"], "excerpt_matched")
        self.built("Sales grew 40 percent [[growth]].\n")

    def test_control_45_the_split_rule_is_not_a_web_page(self):
        """Fourth set, probe 45 (honest, control): a quote of a number from Jarvis's split rule is
        recorded as before."""
        self.split_rule_45()
        self.assertEqual(self.standing("share")["grade"], "excerpt_matched")


class MarkupTests(unittest.TestCase):

    def test_is_markup_finds_tags_comments_declarations_and_character_references(self):
        """Fourth set, probes 08 to 12, 38, 45 and 48 (F7): ``signoff_page.is_markup`` on the contract's
        examples, both ways."""
        for text in ("<p>", "</td>", '<td class="x">', "<br/>", "<!-- -->", "<!doctype html>", "<?xml ?>",
                     "&#8217;", "&#x2019;", "&amp;", "&sup2;", "Sales grew <b>4</b>0 percent.",
                     "Sales &amp; returns", "Area 12 m&sup2;"):
            with self.subTest(text=text):
                self.assertIs(signoff_page.is_markup(text), True)
        for text in ("a<b", "x < y", "3 > 2", "R&D;", "Sales rose 12 percent.", "If a<b then 3 > 2.",
                     "Fish & chips", ""):
            with self.subTest(text=text):
                self.assertIs(signoff_page.is_markup(text), False)


# ====================================================================== F8: the setting's name

class SettingNameTests(unittest.TestCase):

    def test_both_manifests_carry_the_new_title_and_the_same_description(self):
        """Fourth set, F8: the setting is titled "Show how each number was checked" in both manifests, with
        the same description, and the description no longer says proof, proven or proves."""
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        manifest = json.loads((ROOT / "clients" / "claude" / "manifest.json").read_text(encoding="utf-8"))
        ours, theirs = plugin["userConfig"]["receipts"], manifest["user_config"]["receipts"]
        self.assertEqual(ours["title"], "Show how each number was checked")
        self.assertEqual(theirs["title"], ours["title"])
        self.assertEqual(theirs["description"], ours["description"])
        self.assertFalse(re.search(r"\bprov(?:e|en|es)\b|\bproof\b", ours["description"], re.I), ours["description"])


if __name__ == "__main__":
    unittest.main()

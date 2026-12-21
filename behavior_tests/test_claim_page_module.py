"""The page module: Jarvis writes the numbers, the author writes the words.

``kit/page.py`` is pure: these tests hand it claim views (what ``receipts.standing``
returns plus what a receipt prints) and assert on the returned data and reason codes,
never on wording. All data is invented.
"""
import html
import pathlib
import random
import re
import sys
import unicodedata
import unittest

_ROOT = str(pathlib.Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from kit import page  # noqa: E402
from kit.refusals import Refused  # noqa: E402


def fact(code, by="assistant", channel="chat"):
    return {"fact": code, "by": by, "channel": channel}


def computed(claim_id, value, unit=None, decimals=None, grade="recalculated", facts=None, notes=(), problems=()):
    return {"claim_id": claim_id, "kind": "computed", "grade": grade,
            "facts": facts if facts is not None else [fact("calculated"), fact("rerun_identical", "jarvis", None),
                                                      fact("second_calculation_agreed")],
            "notes": [dict(note) for note in notes], "problems": [dict(item) for item in problems],
            "value": value, "unit": unit, "decimals": decimals, "description": "An invented count."}


def sourced(claim_id, excerpt, grade="excerpt_matched", facts=None, problems=()):
    return {"claim_id": claim_id, "kind": "sourced", "grade": grade,
            "facts": facts if facts is not None else [fact("source_approved")], "notes": [],
            "problems": [dict(item) for item in problems], "excerpt": excerpt, "origin": "https://example.org/notice"}


def judgment(claim_id, depends_on=()):
    return {"claim_id": claim_id, "kind": "judgment", "grade": "judgment", "facts": [], "notes": [], "problems": [],
            "reasoning": "An invented opinion.", "depends_on": list(depends_on)}


EXCERPT = "Rates rose 0.05 in 2031 to 7,5 points."


def standard_claims():
    return {
        "count": computed("count", 17),
        "share": computed("share", 0.5, unit="users", decimals=1),
        "rows": computed("rows", 1250, unit="contracts"),
        "notice": sourced("notice", EXCERPT),
        "outlook": judgment("outlook", ["share"]),
    }


def reasons(result):
    return {item["reason"] for item in result["findings"]}


def body_of(markdown):
    """The statements of a built page: after the banner, before the Receipts section."""
    banner, rest = markdown.split("\n\n", 1)
    return banner, rest.split("\n## *Receipts*\n", 1)[0]


_PREFIX = re.compile(r"(#{1,6} |- |1\. |> )+")


def reader_lines(text):
    """A plain model of a Markdown renderer for the text Jarvis prints: structure marks and
    Jarvis's own emphasis gone, escapes and references shown as their characters, lines of
    one paragraph joined by a space."""
    paragraphs, current, previous_heading = [], [], False
    for line in text.split("\n"):
        if not line.strip():
            if current:
                paragraphs.append(current)
            current, previous_heading = [], False
            continue
        prefix = _PREFIX.match(line)
        starts = bool(prefix)
        heading = bool(prefix) and prefix.group(0).startswith("#")
        content = line[prefix.end():] if prefix else line
        content = content.replace("**", "").replace("*", "").replace("\\-", "-").replace("\\~", "~")
        content = html.unescape(content)
        if current and (starts or previous_heading):
            paragraphs.append(current)
            current = []
        current.append(content)
        previous_heading = heading
    if current:
        paragraphs.append(current)
    return [re.sub(" +", " ", " ".join(group)) for group in paragraphs]


def visible_numbers(text):
    """Every number a reader sees: digits of any script joined by a single separator, or by
    one space before exactly three digits."""
    text = unicodedata.normalize("NFKC", text)
    out, index = [], 0

    def digit(position):
        return 0 <= position < len(text) and unicodedata.numeric(text[position], None) is not None

    while index < len(text):
        if not digit(index):
            index += 1
            continue
        start = index
        while True:
            while digit(index):
                index += 1
            if index < len(text) and text[index] in ".,'\u2019\u00b7_\u066b\u066c" and digit(index + 1):
                index += 1
            elif (index < len(text) and text[index] == " " and all(digit(index + k) for k in (1, 2, 3))
                  and not digit(index + 4)):
                index += 1
            else:
                break
        out.append(text[start:index])
    return out


class HonestPages(unittest.TestCase):
    def test_a_full_page_builds_with_its_standing(self):
        claims = standard_claims()
        source = ("# Desk note for {{\"Q3\"}}\n\n"
                  "The partition holds {{rows}} (that is *all* of them & more).\n"
                  "1. Rates rose 0.05 in 2031. [[notice]]\n"
                  "2. See the [notice](https://example.org) for {{\"COVID-19\"}} rules. [[notice]]\n"
                  "**Judgment:** the share of {{share}} will grow. [[outlook]]\n")
        result = page.build(source, claims)
        self.assertEqual(result["findings"], [])
        self.assertIsInstance(result["markdown"], str)
        self.assertEqual(result["standing"]["grade"], "recalculated")
        self.assertFalse(result["standing"]["by_person"])
        self.assertEqual([item["text"] for item in result["standing"]["typed"]], ["Q3", "COVID-19"])
        self.assertEqual([item["line"] for item in result["standing"]["typed"]], [1, 5])
        self.assertEqual(result["standing"]["notes"], 0)
        self.assertEqual([item["claim_id"] for item in result["claims"]], ["rows", "notice", "share", "outlook"])

    def test_constructs_that_used_to_refuse_now_build(self):
        claims = standard_claims()
        for source in ("A count of {{count}}, with **emphasis** and _more_.",
                       "A link to [the notice](https://example.org) and {{count}}.",
                       "Brackets [like these] and & and {{count}}.",
                       "In brackets with its unit ({{share}}).",
                       "**Judgment:** it will grow. [[outlook]]",
                       "*Judgment:* it will grow. [[outlook]]",
                       "1. first {{count}}\n2. second {{count}}\n\n3. third {{count}}",
                       "A name with digits, {{\"B2B\"}} and {{\"COVID-19\"}}, beside {{count}}.",
                       "## Results for {{\"2031\"}}\n\nThe value is {{count}}.",
                       "A true zero is fine: {{count}} with &amp; and a code `span`.",
                       "Value {{share}}, then {{count}}; and {{rows}}."):
            with self.subTest(source=source):
                result = page.build(source, claims)
                self.assertEqual(result["findings"], [])

    def test_a_scale_word_after_a_value_is_a_note_not_a_refusal(self):
        for source in ("It was {{count}} million.", "It was {{count}}%.", "It was {{count}} per cent."):
            with self.subTest(source=source):
                result = page.build(source, standard_claims())
                self.assertEqual(result["findings"], [])
                self.assertEqual([note["note"] for note in result["claims"][0]["notes"]], ["scale_word_after_value"])
                self.assertEqual(result["standing"]["notes"], 1)

    def test_numbers_quoted_from_an_approved_source_on_the_same_line(self):
        claims = standard_claims()
        self.assertEqual(page.build("Rates rose 0.05 in 2031. [[notice]]", claims)["findings"], [])
        reordered = page.build("In 2031 rates rose 0.05. [[notice]]", claims)
        self.assertEqual(reordered["findings"], [])
        self.assertEqual([note["note"] for note in reordered["claims"][0]["notes"]], ["quote_order_differs"])
        self.assertEqual(reasons(page.build("Rates rose 0.050. [[notice]]", claims)), {"hand_typed_number"})
        self.assertEqual(reasons(page.build("Rates rose 0.05. {{count}}\nAgain. [[notice]]", claims)),
                         {"hand_typed_number"})
        unapproved = dict(claims, notice=sourced("notice", EXCERPT, grade="unapproved",
                                                 problems=[{"reason": "source_not_approved"}]))
        self.assertEqual(reasons(page.build("Rates rose 0.05. [[notice]]", unapproved)),
                         {"source_not_approved", "hand_typed_number"})


class HostileText(unittest.TestCase):
    def assertRefused(self, source, reason):
        result = page.build(source, standard_claims())
        self.assertIn(reason, reasons(result), source)
        self.assertIsNone(result["markdown"])

    def test_digits_that_nobody_accounted_for(self):
        for source in ("It is **4**5 and {{count}}.", "It is `45` and {{count}}.", "It is 4\\5 and {{count}}.",
                       "It is &#55; and {{count}}.", "It is <!-- 7 --> and {{count}}.", "It is 4\u200b5 {{count}}.",
                       "It is \uff17 and {{count}}.", "It is \u00b2 and {{count}}.", "It is \u0663 and {{count}}.",
                       "It is \u4e09 and {{count}}.", "It is \u2469 {{count}}.",
                       "It is \u00bd and {{count}}.", "## Year 2031\n\nIt is {{count}}.",
                       "Rates rose 0.05 in 2031. [[outlook]]"):
            with self.subTest(source=source):
                self.assertRefused(source, "hand_typed_number")

    def test_pieces_that_fuse_into_one_number(self):
        for source in ("Values {{count}}{{count}} now.", "Values {{count}},{{\"000\"}} now.",
                       "Values {{count}} {{\"000\"}} now.", "Values {{count}}.5 now.",
                       "Value {{count}}\n000 more {{count}}", "Value 1{{count}} now.",
                       "Value {{count}}\u2009000 now."):
            with self.subTest(source=source):
                self.assertRefused(source, "hand_typed_number")

    def test_text_that_changes_how_a_value_reads(self):
        for source in ("Value -{{count}}.", "Value \u2212{{count}}.", "Value (-{{count}}).", "-{{share}} now.",
                       "Value {{count}}OOO.", "Value {{count}},\u043e\u043e\u043e.", "Value lO{{count}}."):
            with self.subTest(source=source):
                self.assertRefused(source, "value_altered")

    def test_author_markup_reaches_the_page_inert(self):
        hostile = "Mark \\ ` * _ [ ] < > & # | ~ $ ^ { } : <b>x</b> [y](z) $x$ ~~s~~ :one: \\(m\\) {{count}}."
        result = page.build("- " + hostile + "\n---", standard_claims())
        self.assertEqual(reasons(result), {"unreceipted_statement"})
        result = page.build("- " + hostile + "\n--- {{count}}\n= {{count}}", standard_claims())
        self.assertEqual(result["findings"], [])
        _, body = body_of(result["markdown"])
        bare = re.sub(r"&[A-Za-z]+;", "", body.replace("**", "").replace("\\-", "").replace("\\~", ""))
        self.assertEqual([char for char in bare if char in "\\`*_[]<>&#|~$^{}:"], [])
        self.assertEqual([line[:2] for line in body.strip("\n").split("\n")], ["- ", "\\-", "&e"])
        self.assertFalse(any(unicodedata.category(char) == "Cf" for char in result["markdown"]))

    def test_the_receipts_heading_is_reserved(self):
        self.assertRefused("## Receipts", "reserved_heading")
        self.assertRefused("## R e c e i p t s:", "reserved_heading")


class CoordinatorFollowUp(unittest.TestCase):
    """Honest prose from the follow-up: the unit once, brackets, a dash as a pause, and a
    line that starts with a number and a full stop."""

    def claims(self):
        return dict(standard_claims(), mean=computed("mean", 11.46, unit="days", decimals=1),
                    pct=computed("pct", 12.5, unit="%"), total=computed("total", 300, unit="$"),
                    eur=computed("eur", 40, unit="EUR"))

    def built(self, source):
        result = page.build(source, self.claims())
        self.assertEqual(result["findings"], [], source)
        return reader_lines(body_of(result["markdown"])[1])

    def test_a_unit_the_author_wrote_after_the_value_is_printed_once(self):
        self.assertEqual(self.built("It is {{mean}} days."), ["It is 11.5 days."])
        self.assertEqual(self.built("It is {{mean}} Days long."), ["It is 11.5 days long."])
        self.assertEqual(self.built("It is ({{share}} users) now."), ["It is (0.5 users) now."])
        self.assertEqual(self.built("It is {{pct}}%."), ["It is 12.5%."])
        self.assertEqual(self.built("It is {{pct}} %."), ["It is 12.5 %."])
        self.assertEqual(self.built("It is {{mean}} daysofweek."), ["It is 11.5 days daysofweek."])
        self.assertEqual(self.built("It is {{count}} days."), ["It is 17 days."])

    def test_a_currency_sign_before_a_value_whose_unit_it_is(self):
        self.assertEqual(self.built("It cost ${{total}} in all."), ["It cost $300 in all."])
        self.assertEqual(self.built("It cost {{total}} in all."), ["It cost 300 $ in all."])
        self.assertEqual(self.built("It cost ${{eur}} in all."), ["It cost $40 EUR in all."])

    def test_brackets_round_a_value_build(self):
        for source in ("The count ({{count}}) was high.", "The share ({{share}}) was high.",
                       "The share ({{share}} users) was high."):
            with self.subTest(source=source):
                self.built(source)

    def test_a_dash_used_as_a_pause_builds(self):
        for source in ("Revenue \u2013 {{count}}.", "Revenue - {{count}}.", "Revenue \u2014 {{share}}, then more.",
                       "Rose by {{count}} - a record.", "COVID-{{count}} wave."):
            with self.subTest(source=source):
                self.built(source)

    def test_a_number_and_full_stop_at_the_start_is_the_authors(self):
        result = page.build("2019. A long year for {{count}}.", self.claims())
        self.assertEqual([(item["reason"], item["line"]) for item in result["findings"]], [("hand_typed_number", 1)])
        self.assertEqual(self.built('{{"2019"}}. A long year for {{count}}.'), ["2019. A long year for 17."])
        markdown = page.build('{{"2019"}}. A long year for {{count}}.', self.claims())["markdown"]
        self.assertTrue(body_of(markdown)[1].lstrip("\n").startswith("2019&period;"))
        broken = page.build("1. one {{count}}\n3. three {{count}}", self.claims())
        self.assertEqual([(item["reason"], item["line"]) for item in broken["findings"]], [("hand_typed_number", 2)])
        self.assertEqual(page.build("1. one {{count}}\n2. two {{count}}\n\n# Next\n\n1. again {{count}}",
                                    self.claims())["findings"], [])
        self.assertEqual(reasons(page.build("# Next\n\n2. second {{count}}", self.claims())), {"hand_typed_number"})

    def test_a_lookalike_word_one_space_away_is_a_note(self):
        result = page.build("Value {{count}} OOO.", self.claims())
        self.assertEqual(result["findings"], [])
        self.assertEqual([note["note"] for note in result["claims"][0]["notes"]], ["digit_lookalike_next_to_value"])

    def test_the_banner_comes_first_and_the_receipts_heading_is_marked(self):
        markdown = page.build("Value {{count}}.", self.claims())["markdown"]
        lines = markdown.split("\n")
        self.assertTrue(lines[0].startswith(">"))
        headings = [line for line in lines if line.startswith("## ") and "Receipts" in line]
        self.assertEqual(len(headings), 1)


class Units(unittest.TestCase):
    def test_the_unit_rule(self):
        for unit in ("users", "contracts", "days", "km/h", "%", "\u20ac", "\u00b0C", "per-day", "\u00b5s",
                     "million users", "\u00e9l\u00e8ves"):
            with self.subTest(unit=unit):
                self.assertIsNone(page.unit_problem(unit))
        for unit in (",\u043e\u043e\u043e", "OOO", "\u043e\u043e\u043e", "lO", "m\u00b2", "x2", " users", "users ",
                     "two  words", ".5", "us\u200bers", "\u0434\u043d\u0438", "km/", "/km", "a,b", "a'b", 17, "x" * 41):
            with self.subTest(unit=unit):
                self.assertIsNotNone(page.unit_problem(unit))

    def test_a_value_with_a_unit_that_reads_as_digits_refuses(self):
        claims = dict(standard_claims(), count=computed("count", 17, unit=",\u043e\u043e\u043e"))
        self.assertEqual(reasons(page.build("It is {{count}}.", claims)), {"unit_not_allowed"})

    def test_a_scale_word_inside_a_unit_is_allowed(self):
        claims = dict(standard_claims(), count=computed("count", 17, unit="million users"))
        self.assertEqual(page.build("It is {{count}}.", claims)["findings"], [])


class Findings(unittest.TestCase):
    def test_reason_codes(self):
        claims = standard_claims()
        cases = {
            "It is {{missing}}.": "unknown_claim",
            "It is [[missing]].": "unknown_claim",
            "It is {{notice}}.": "value_marker_not_computed",
            "It will grow. [[outlook]]": "judgment_unlabelled",
            "Just words.": "unreceipted_statement",
            "Typed only {{\"Q3\"}}.": "unreceipted_statement",
        }
        for source, reason in cases.items():
            with self.subTest(source=source):
                result = page.build(source, claims)
                self.assertEqual(reasons(result), {reason})
                self.assertEqual(result["findings"][0]["line"], 1)

    def test_grade_below_minimum_follows_require(self):
        claims = dict(standard_claims(), count=computed("count", 17, grade="regenerated"))
        refused = page.build("\nIt is {{count}}.", claims)
        self.assertEqual([(item["reason"], item["subject"], item["line"]) for item in refused["findings"]],
                         [("grade_below_minimum", "count", 2)])
        self.assertEqual(page.build("It is {{count}}.", claims, require="regenerated")["findings"], [])
        self.assertEqual(reasons(page.build("It is {{rows}}.", standard_claims(), require="signed")),
                         {"grade_below_minimum"})

    def test_problems_are_passed_through_at_first_use(self):
        claims = dict(standard_claims(),
                      count=computed("count", 17, grade="invalid", problems=[{"reason": "script_changed"}]),
                      deep=computed("deep", 3, grade="disputed", problems=[{"reason": "recompute_disagreed"}]),
                      outlook=judgment("outlook", ["middle"]), middle=judgment("middle", ["deep", "gone"]))
        result = page.build("Intro {{rows}}.\nIt is {{count}} and {{count}}.\nJudgment: fine. [[outlook]]", claims)
        self.assertEqual(sorted((item["reason"], item["subject"], item["line"]) for item in result["findings"]),
                         [("recompute_disagreed", "deep", 3), ("script_changed", "count", 2),
                          ("unknown_claim", "gone", 3)])

    def test_bad_options_refuse(self):
        with self.assertRaises(Refused) as caught:
            page.build("x", {}, require="confirmed")
        self.assertEqual(caught.exception.reason, "invalid_option")
        with self.assertRaises(Refused):
            page.build(b"x", {})

    def test_claims_may_be_a_function(self):
        claims = standard_claims()
        self.assertEqual(page.build("It is {{count}}.", claims.get)["findings"], [])


class Standing(unittest.TestCase):
    def signed(self, claim_id, value, channel="review_page"):
        by = "person" if channel == "review_page" else "assistant"
        return computed(claim_id, value, unit="users", grade="signed",
                        facts=[fact("calculated"), fact("data_approved", "person", "review_page"),
                               fact("signed", by, channel)])

    def test_by_person_needs_every_signature_and_approval_from_the_review_page(self):
        claims = {"a": self.signed("a", 1), "b": self.signed("b", 2),
                  "chat": self.signed("chat", 3, channel="chat"),
                  "src": sourced("src", "Seen 4 times.", facts=[fact("source_approved", "person", "review_page")]),
                  "chatsrc": sourced("chatsrc", "Seen 4 times.")}
        self.assertTrue(page.build("It is {{a}} and {{b}}. [[src]]", claims, require="signed")["standing"]["by_person"])
        self.assertFalse(page.build("It is {{a}} and {{chat}}.", claims)["standing"]["by_person"])
        self.assertFalse(page.build("It is {{a}}. [[chatsrc]]", claims)["standing"]["by_person"])
        person_in_chat = dict(claims, a=computed("a", 1, unit="users", grade="signed",
                                                 facts=[fact("signed", "person", "chat")]))
        self.assertFalse(page.build("It is {{a}}.", person_in_chat)["standing"]["by_person"])
        self.assertFalse(page.build("Seen 4 times. [[src]]", claims)["standing"]["by_person"])

    def test_grade_is_the_lowest_computed_grade(self):
        claims = dict(standard_claims(), low=computed("low", 2, grade="recorded"))
        self.assertEqual(page.build("{{count}} and {{low}}.", claims, require="recorded")["standing"]["grade"],
                         "recorded")
        self.assertIsNone(page.build("Judgment: fine. [[outlook]]", standard_claims())["standing"]["grade"])

    def test_notes_count_claim_notes_and_page_notes(self):
        claims = dict(standard_claims(), count=computed("count", 17, notes=[{"note": "same_form_as_first"},
                                                                           {"note": "bundled_example_data"}]))
        result = page.build("It is {{count}} million.", claims)
        self.assertEqual(result["standing"]["notes"], 3)


# ------------------------------------------------------------------ invariant 3, at random

VALUES = {"count": computed("count", 17), "share": computed("share", 0.5, unit="users", decimals=1),
          "rows": computed("rows", 1250, unit="contracts")}
TYPED = ("Q3", "000", "2019", "COVID-19")
FRAGMENTS = (
    "{{count}}", "{{share}}", "{{rows}}", "[[notice]]", "[[notice]]", '{{"Q3"}}', '{{"000"}}', '{{"2019"}}',
    '{{"COVID-19"}}', "words", "and", "the", "**", "*", "`", "\\", "&#55;", "&#x37;", "&amp;", "<!--", "-->", "<b>",
    "\u0301", "\u20e3", "\u200b", "\u2060", "\u00a0", "\u2009", "\u202e", "\u043e", "O", "l", "\uff17", "\u00b2",
    "\u00b9", "\u0663", "\u4e09", "\u2469", "\u00bd", "\n", "-", "\u2212", ",", ".", " ", "_", "~~", "$", ":one:",
    "(", ")", "[x](y)", "1", "45", "0.05", "2031", "7", "7,5", "000", "Judgment:", "# ", "> ", "1. ", "\t",
    "million", "%", "\\.", "&#8203;", '{{count}} {{"000"}}', '{{count}}\n{{"000"}}', '{{"2019"}} {{"000"}}', "users", " users", "contracts", "2019. ", "3. ", "2. ")


def random_page(rng):
    lines = []
    for _ in range(rng.randint(1, 4)):
        parts = [rng.choice(("{{count}}", "{{share}}", "{{rows}}", "[[notice]]", "words"))]
        for _ in range(rng.randint(0, 7)):
            parts.append(rng.choice(FRAGMENTS))
        rng.shuffle(parts)
        lines.append(rng.choice(("", " ")).join(parts))
    return "\n".join(lines)


class InvariantThree(unittest.TestCase):
    def test_every_digit_a_reader_sees_is_accounted_for(self):
        rng = random.Random(20261221)
        claims = dict(VALUES, notice=sourced("notice", EXCERPT))
        allowed = {"17", "0.5", "1250"} | {n for text in TYPED + (EXCERPT,) for n in visible_numbers(text)}
        built = refused = 0
        for _ in range(20000):
            source = random_page(rng)
            result = page.build(source, claims)
            if result["findings"]:
                refused += 1
                self.assertIsNone(result["markdown"])
                continue
            built += 1
            banner, body = body_of(result["markdown"])
            for line in reader_lines(body) + reader_lines(banner):
                for number in visible_numbers(line):
                    self.assertIn(number, allowed, f"{source!r} -> {line!r}")
            self.assertFalse(any(unicodedata.category(char) in ("Cf", "Co", "Cn") for char in result["markdown"]),
                             source)
            typed = {item["text"] for item in result["standing"]["typed"]}
            self.assertLessEqual(typed, set(TYPED), source)
        self.assertGreater(built, 300)
        self.assertGreater(refused, 300)


if __name__ == "__main__":
    unittest.main()

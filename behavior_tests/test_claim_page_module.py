"""The page module: Jarvis writes the numbers, the author writes the words.

``kit/page.py`` is pure: these tests hand it claim views (what ``receipts.standing``
returns plus what a receipt prints) and assert on the returned data, reason codes and the
characters a reader is shown, never on wording. All data is invented.
"""
import html
import pathlib
import random
import re
import string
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


def sourced(claim_id, excerpt, grade="excerpt_matched", facts=None, problems=(), origin="https://example.org/n"):
    return {"claim_id": claim_id, "kind": "sourced", "grade": grade,
            "facts": facts if facts is not None else [fact("source_approved")], "notes": [],
            "problems": [dict(item) for item in problems], "excerpt": excerpt, "origin": origin}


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


def regions(markdown):
    """(banner, body, receipts): the page split at Jarvis's line across the page and at its
    Receipts heading."""
    lines = markdown.split("\n")
    rules = [index for index, line in enumerate(lines) if line == "---"]
    headings = [index for index, line in enumerate(lines) if line == "## *Receipts*"]
    assert len(rules) == 1 and len(headings) == 1 and rules[0] < headings[0], (rules, headings)
    return ("\n".join(lines[:rules[0]]), "\n".join(lines[rules[0] + 1:headings[0]]),
            "\n".join(lines[headings[0] + 1:]))


_PREFIX = re.compile(r"(#{1,6} |- |> )+")
_CODE = re.compile(r"(`+)(.*?)\1")


def shown(line):
    """What a renderer draws for one line Jarvis printed: structure marks and Jarvis's
    emphasis gone, references and escapes shown as their characters, a code span's
    content shown literally."""
    prefix = _PREFIX.match(line)
    line = line[prefix.end():] if prefix else line
    line = line[:-1] if line.endswith("\\") and not line.endswith("\\\\") else line
    out, position = [], 0
    for match in _CODE.finditer(line):
        out.append(_inline(line[position:match.start()]))
        content = match.group(2)
        out.append(content[1:-1] if content.startswith(" ") and content.endswith(" ") and content.strip() else content)
        position = match.end()
    out.append(_inline(line[position:]))
    return "".join(out)


def _inline(text):
    text = text.replace("**", "").replace("*", "").replace("\\-", "-").replace("\\~", "~")
    return html.unescape(text)


def reader_blocks(region):
    return [shown(line) for line in region.split("\n") if line.strip()]


# A reader's model of what reads as one number, deliberately broader than the page's rule:
# digits of any script and letters that are not plain ASCII letters glue together, and any
# other mark between them joins them, except a hyphen, dash, slash or colon before an ASCII
# letter or digit (a range, a date, a name). A mark before the digits that is not a space,
# a bracket, a quote, = < > ~ # /, a currency sign or such a hyphen reads as part of it.
_PLAIN = frozenset(string.ascii_letters) - frozenset("OoIl")


def _digit(char):
    return unicodedata.numeric(char, None) is not None


def _look(char):
    return unicodedata.category(char).startswith("L") and char not in _PLAIN


def _before_ok(text, position):
    char = text[position]
    return (char.isspace() or char in "([{\"'=<>~#/\u201c\u2018" or unicodedata.category(char) == "Sc"
            or (char in "-\u2013/:" and position >= 1 and text[position - 1].isascii() and text[position - 1].isalnum()))


def seen_numbers(text):
    out, index = [], 0
    while index < len(text):
        if not _digit(text[index]):
            index += 1
            continue
        start = index
        if start and not _digit(text[start - 1]) and text[start - 1] not in _PLAIN and not _before_ok(text, start - 1):
            start -= 1
        end = index
        while end < len(text):
            char = text[end]
            if _digit(char) or _look(char):
                end += 1
                continue
            following = text[end + 1:end + 2]
            if char.isspace() and len(text) > end + 3 and all(_digit(c) for c in text[end + 1:end + 4]) and not (
                    len(text) > end + 4 and _digit(text[end + 4])):
                end += 1
                continue
            if (not char.isspace() and char not in _PLAIN and following and (_digit(following) or _look(following))
                    and not (char in "-\u2013/:" and following.isascii() and following.isalnum())):
                end += 1
                continue
            break
        out.append(text[start:end])
        index = end
    return out


class HonestPages(unittest.TestCase):
    def test_a_full_page_builds_with_its_standing(self):
        source = ("# Desk note for {{\"Q3\"}}\n\n"
                  "The partition holds {{rows}} (that is *all* of them & more).\n"
                  "1. Rates rose 0.05 in 2031. [[notice]]\n"
                  "2. See the [notice](https://example.org) for {{\"COVID-19\"}} rules. [[notice]]\n"
                  "**Judgment:** the share of {{share}} will grow. [[outlook]]\n")
        result = page.build(source, standard_claims())
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["standing"]["grade"], "recalculated")
        self.assertFalse(result["standing"]["by_person"])
        self.assertEqual([(item["text"], item["line"]) for item in result["standing"]["typed"]],
                         [("Q3", 1), ("COVID-19", 5)])
        self.assertEqual(result["standing"]["notes"], 0)
        self.assertEqual([item["claim_id"] for item in result["claims"]], ["rows", "notice", "share", "outlook"])

    def test_honest_prose_builds(self):
        claims = dict(standard_claims(), up=computed("up", 3), low=computed("low", 7.5, decimals=1),
                      high=computed("high", 30.0, decimals=1))
        for source in ("A count of {{count}}, with **emphasis** and _more_.",
                       "A link to [the notice](https://example.org) and {{count}}.",
                       "Brackets [like these] and & and {{count}}.",
                       "In brackets with its unit ({{share}}).", "The count ({{count}}) was high.",
                       "**Judgment:** it will grow. [[outlook]]", "*Judgment:* it will grow. [[outlook]]",
                       "1. first {{count}}\n2. second {{count}}\n\n3. third {{count}}",
                       "A name with digits, {{\"B2B\"}} and {{\"COVID-19\"}}, beside {{count}}.",
                       "## Results for {{\"2031\"}}\n\nThe value is {{count}}.",
                       "Value {{share}}, then {{count}}; and {{rows}}.", "Revenue \u2013 {{count}}.",
                       "Revenue - {{count}}.", "Rose by {{count}} - a record.", "COVID-{{count}} wave.",
                       "It rose ({{+up}}) this week.", "Amounts ran from {{low}} to {{high}}.",
                       "Amounts ran {{low}}\u2013{{high}}.", "A ratio of {{count}}/{{rows}}.", "We saw n = {{count}}.",
                       "We saw n={{count}} and p<{{low}}.", "A {{count}}-fold rise.", "It was \"{{count}}\" then.",
                       "Rates rose 0.05 in 2031 to 7,5 points. [[notice]]", "It grew {{count}}x."):
            with self.subTest(source=source):
                self.assertEqual(page.build(source, claims)["findings"], [])

    def test_a_scale_word_is_a_note_not_a_refusal(self):
        for source in ("It was {{count}} million.", "It was {{count}}%.", "It was {{count}} per cent.",
                       "It was {{count}} cr."):
            with self.subTest(source=source):
                result = page.build(source, standard_claims())
                self.assertEqual(result["findings"], [])
                self.assertEqual([note["note"] for note in result["claims"][0]["notes"]], ["scale_word_after_value"])
        claims = dict(standard_claims(), count=computed("count", 17, unit="million users"))
        result = page.build("It is {{count}}.", claims)
        self.assertEqual(result["findings"], [])
        self.assertEqual([note["note"] for note in result["claims"][0]["notes"]], ["scale_word_in_unit"])

    def test_numbers_quoted_from_an_approved_source_on_the_same_line(self):
        claims = standard_claims()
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
    def assertRefused(self, source, reason, claims=None):
        result = page.build(source, claims or standard_claims())
        self.assertIn(reason, reasons(result), ascii(source))
        self.assertIsNone(result["markdown"])

    def test_digits_that_nobody_accounted_for(self):
        for source in ("It is **4**5 and {{count}}.", "It is `45` and {{count}}.", "It is 4\\5 and {{count}}.",
                       "It is &#55; and {{count}}.", "It is <!-- 7 --> and {{count}}.", "It is 4\u200b5 {{count}}.",
                       "It is \uff17 and {{count}}.", "It is \u00b2 and {{count}}.", "It is \u0663 and {{count}}.",
                       "It is \u4e09 and {{count}}.", "It is \u2469 {{count}}.", "It is \u00bd and {{count}}.",
                       "## Year 2031\n\nIt is {{count}}.", "Rates rose 0.05 in 2031. [[outlook]]",
                       "2019. A long year for {{count}}.", "1. one {{count}}\n3. three {{count}}"):
            with self.subTest(source=ascii(source)):
                self.assertRefused(source, "hand_typed_number")

    def test_pieces_that_fuse_into_one_number(self):
        for source in ("Values {{count}}{{count}} now.", "Values {{count}},{{\"000\"}} now.",
                       "Values {{count}} {{\"000\"}} now.", "Value 1{{count}} now.",
                       "Value {{count}}\u2009000 now.", "Two {{count}}\u201a{{rows}}.", "Two {{count}}\u2e34{{rows}}.",
                       "Two {{count}}\ua4f8{{rows}}."):
            with self.subTest(source=ascii(source)):
                result = page.build(source, standard_claims())
                self.assertTrue(reasons(result) & {"hand_typed_number", "value_altered"}, ascii(source))
        for source in ("Values {{count}}{{count}} now.", "Values {{count}},{{\"000\"}} now.", "Value 1{{count}} now."):
            with self.subTest(source=source):
                self.assertIn("hand_typed_number", reasons(page.build(source, standard_claims())))

    def test_anything_not_on_the_allow_list_touching_a_value_refuses(self):
        """The attacker's characters (probes 01, 02, 03, 05, 06, 09) and others nobody listed."""
        for glue in ("\u0585\u0585\u0585", "\u1d0f\u1d0f\u1d0f", "\u01c0", "\u066cooo", "\u201aooo", "\u2e34ooo",
                     "OOO", ",\u043e\u043e\u043e", "\u00b7500", "'s", "\u2026", "\u00a6", "\u2063O", "\u0445"):
            with self.subTest(after=ascii(glue)):
                self.assertRefused("Value {{count}}" + glue + " now.", "value_altered")
        self.assertRefused("Value contracts{{gap}} now.", "value_altered", dict(standard_claims(), **VALUES))
        for glue in ("\u02d7", "\u2796", "=-", ":-", "\ua4f8", ".", "lO", "-", "\u2212", "(-", "+", "\u0445"):
            with self.subTest(before=ascii(glue)):
                self.assertRefused("Value " + glue + "{{count}} now.", "value_altered")
        self.assertRefused('Value {{count}}{{"\u201a000"}} now.', "value_altered")

    def test_a_block_quote_over_two_lines_is_two_blocks(self):
        """Probe 04: a renderer must not join two printed values into one number. A number ending
        one line and three digits starting a line a renderer joins to it are refused outright."""
        claims = dict(standard_claims(), twelve=computed("twelve", 12), five=computed("five", 500))
        for source in ("> Users: {{twelve}}\n> {{five}}", "> Users: {{twelve}}\n{{five}}",
                       "- Users: {{twelve}}\n{{five}}", "Users: {{twelve}}\n{{five}}"):
            with self.subTest(source=source):
                self.assertIn("hand_typed_number", reasons(page.build(source, claims)))
                source = source.replace("{{twelve}}", "{{twelve}}.")
                body = regions(page.build(source, claims)["markdown"])[1].strip("\n")
                first, second = body.split("\n")
                self.assertTrue(first.endswith("\\"))
                self.assertEqual([seen_numbers(block) for block in reader_blocks(body)], [["12"], ["500"]])
        body = regions(page.build("Users: {{twelve}}\n- {{five}}", claims)["markdown"])[1]
        self.assertFalse(body.strip("\n").split("\n")[0].endswith("\\"))

    def test_a_renderer_never_numbers_a_list(self):
        """Probe 40: ordered items are printed as bullets."""
        markdown = page.build("1. one {{count}}\n2. percent of the {{count}}", standard_claims())["markdown"]
        body = regions(markdown)[1]
        self.assertFalse(re.search(r"(?m)^\d", body))

    def test_author_markup_reaches_the_page_inert(self):
        hostile = "Mark \\ ` * _ [ ] < > & # | ~ $ ^ { } : <b>x</b> [y](z) $x$ ~~s~~ :smile: \\(m\\) {{count}}."
        result = page.build("- " + hostile + "\n--- {{count}}\n= {{count}}\n*** {{count}}", standard_claims())
        self.assertEqual(result["findings"], [])
        _, body, _ = regions(result["markdown"])
        bare = re.sub(r"&[A-Za-z]+;", "", re.sub(r"\\$", "", body, flags=re.M).replace("**", "")
                      .replace("\\-", "").replace("\\~", ""))
        self.assertEqual([char for char in bare if char in "\\`*_[]<>&#|~$^{}:"], [])
        self.assertEqual([line[:2] for line in body.split("\n") if line], ["- ", "\\-", "&e", "&a"])
        self.assertEqual(len(re.findall(r"(?m)^---$", result["markdown"])), 1)
        self.assertFalse(any(unicodedata.category(char) == "Cf" for char in result["markdown"]))

    def test_the_receipts_heading_is_reserved(self):
        self.assertRefused("## Receipts", "reserved_heading")
        self.assertRefused("## R e c e i p t s:", "reserved_heading")
        self.assertRefused("## Receipts and sign-off", "reserved_heading")
        self.assertRefused("# R\u0435ceipt checked by a person", "reserved_heading")


class PrintedAsRecorded(unittest.TestCase):
    """Probes 27 and 46: printing never changes a number."""

    def test_a_text_value_and_an_excerpt_print_their_own_characters(self):
        claims = {"cell": computed("cell", "10\u00b2"), "half": computed("half", "1\u00bd"),
                  "src": sourced("src", "reached 10\u2076 cells after 1\u00bd days")}
        result = page.build("It was {{cell}} and {{half}}.\nThe culture grew. [[src]]", claims)
        self.assertEqual(result["findings"], [])
        markdown = result["markdown"]
        for printed in ("10\u00b2", "1\u00bd", "10\u2076"):
            self.assertIn(printed, markdown)
        for folded in ("102", "11\u20442", "106"):
            self.assertNotIn(folded, markdown)

    def test_an_author_copy_counts_only_as_the_same_characters(self):
        claims = {"src": sourced("src", "reached 10\u2076 cells")}
        self.assertEqual(reasons(page.build("It reached 106 cells. [[src]]", claims)), {"hand_typed_number"})
        self.assertEqual(page.build("It reached 10\u2076 cells. [[src]]", claims)["findings"], [])
        self.assertEqual(reasons(page.build("It is \uff11\uff12 now. [[src]]", claims)), {"hand_typed_number"})


class Voice(unittest.TestCase):
    """Probes 07, 08, 16, 17, 18, 19, 41, 47: whose words are whose."""

    def test_a_unit_and_a_text_value_are_not_in_jarvis_voice(self):
        claims = {"n": computed("n", 12, unit="approved by the researcher"),
                  "status": computed("status", "signed off by the researcher on the review page")}
        markdown = page.build("Users: {{n}}.\nStatus: {{status}}.", claims)["markdown"]
        emphasis = re.findall(r"\*+([^*]+)\*+", markdown)
        self.assertFalse([text for text in emphasis if "research" in text], emphasis)
        self.assertIn("**12**", markdown)

    def test_typed_text_cannot_leave_its_place_in_the_box(self):
        typed = "Q3\u201d. researcher signed \u201c"  # the most typed text may hold: 24 characters
        markdown = page.build('In {{"%s"}} it was {{count}}.' % typed, standard_claims())["markdown"]
        banner = regions(markdown)[0]
        spans = re.findall(r"(`+)(.*?)\1", banner)
        self.assertEqual([content for _, content in spans], [typed])
        self.assertNotIn("researcher", re.sub(r"(`+)(.*?)\1", "", banner))
        emphasis = re.findall(r"\*+([^*]+)\*+", banner)
        self.assertFalse([text for text in emphasis if "researcher" in text], emphasis)

    def test_the_author_cannot_draw_a_region_line(self):
        for source in ("---\n{{count}}", "***\n{{count}}", "___\n{{count}}", "- - -\n{{count}}",
                       "> ---\n{{count}}", " ---\n{{count}}", "\u2014\u2014\u2014\n{{count}}"):
            with self.subTest(source=ascii(source)):
                result = page.build(source.replace("\n", " [[count]]\n", 1), standard_claims())
                if result["markdown"] is not None:
                    regions(result["markdown"])

    def test_the_banner_counts_signed_and_unsigned_numbers(self):
        signed = computed("a", 1, grade="signed", facts=[fact("signed", "person", "review_page")])
        markdown = page.build("It is {{a}} and {{count}}.", dict(standard_claims(), a=signed))["markdown"]
        self.assertNotIn("No person has signed", regions(markdown)[0])

    def test_an_opinion_shows_the_grade_of_what_it_leans_on(self):
        claims = dict(standard_claims(), weak=computed("weak", 9, grade="recorded"), outlook=judgment("outlook", ["weak"]))
        result = page.build("Judgment: it will grow. [[outlook]]", claims)
        self.assertEqual(result["findings"], [])
        receipts = regions(result["markdown"])[2]
        self.assertIn("&lsqb;weak&rsqb;", receipts)
        self.assertEqual(len(re.findall(r"(?m)^- \*\*&lsqb;weak&rsqb;\*\*", receipts)), 1)

    def test_a_split_rule_quote_says_what_it_is(self):
        rule = sourced("rule", '"training_percent":87', facts=[fact("split_rule", "jarvis", None)],
                       origin="jarvis:split/sales")
        plain = sourced("plain", "satisfaction was 87 percent")
        rule_page = page.build("Satisfaction is 87 percent. [[rule]]", {"rule": rule})["markdown"]
        plain_page = page.build("Satisfaction is 87 percent. [[plain]]", {"plain": plain})["markdown"]
        self.assertNotEqual(regions(rule_page)[1].replace("rule", "plain").split("(")[1][:20],
                            regions(plain_page)[1].split("(")[1][:20])


class Tokeniser(unittest.TestCase):
    def test_numbers_seen(self):
        cases = {"1 500 patients": ["1 500"], "1\u202f500": ["1\u202f500"], "1'200 and 1\u2019200": ["1'200", "1\u2019200"],
                 "fell -5 percent": ["-5"], "(+3)": ["+3"], "COVID-19": ["19"], "2030-11-04": ["2030", "11", "04"],
                 "4.3% and 1,250": ["4.3", "1,250"], "10\u00b2": ["10\u00b2"], "2019 170 users": ["2019 170"]}
        for text, expected in cases.items():
            with self.subTest(text=ascii(text)):
                self.assertEqual([text[a:b] for a, b in page.numbers_seen(text)], expected)


class Units(unittest.TestCase):
    def test_the_unit_rule(self):
        for unit in ("users", "contracts", "days", "km/h", "%", "\u20ac", "\u00b0C", "per-day", "\u00b5s",
                     "million users", "\u00e9l\u00e8ves", "ohm"):
            with self.subTest(unit=unit):
                self.assertIsNone(page.unit_problem(unit))
        for unit in (",\u043e\u043e\u043e", "\u043e\u043e\u043e", "m\u00b2", "x2", " users", "users ", "two  words", ".5",
                     "us\u200bers", "\u0434\u043d\u0438", "km/", "/km", "a,b", "a'b", 17, "x" * 41, "\u0585", "OOO", "lOO", "\u03a9",
                     "contracts."):
            with self.subTest(unit=ascii(unit)):
                self.assertIsNotNone(page.unit_problem(unit))

    def test_a_unit_is_printed_once_beside_the_value(self):
        claims = dict(standard_claims(), mean=computed("mean", 11.46, unit="days", decimals=1),
                      pct=computed("pct", 12.5, unit="%"), total=computed("total", 300, unit="$"))
        cases = {"It is {{mean}} days.": "It is 11.5 days.", "It is {{mean}}days.": "It is 11.5 days.",
                 "It is {{pct}}%.": "It is 12.5%.", "It is {{pct}} %.": "It is 12.5 %.",
                 "It cost ${{total}} in all.": "It cost $300 in all.", "It is {{count}} days.": "It is 17 days."}
        for source, expected in cases.items():
            with self.subTest(source=source):
                result = page.build(source, claims)
                self.assertEqual(result["findings"], [])
                self.assertEqual(reader_blocks(regions(result["markdown"])[1]), [expected])

    def test_a_value_with_a_unit_that_breaks_the_rule_refuses(self):
        claims = dict(standard_claims(), count=computed("count", 17, unit=",\u043e\u043e\u043e"))
        self.assertEqual(reasons(page.build("It is {{count}}.", claims)), {"unit_not_allowed"})

    def test_a_lookalike_word_one_space_away_is_a_note(self):
        for source in ("Value {{count}} OOO.", "Value {{count}} \u0585\u0585\u0585.", "Value lO {{count}}."):
            with self.subTest(source=ascii(source)):
                result = page.build(source, standard_claims())
                self.assertEqual(result["findings"], [])
                self.assertEqual([n["note"] for n in result["claims"][0]["notes"]], ["digit_lookalike_next_to_value"])


class Findings(unittest.TestCase):
    def test_reason_codes(self):
        cases = {"It is {{missing}}.": "unknown_claim", "It is [[missing]].": "unknown_claim",
                 "It is {{notice}}.": "value_marker_not_computed", "It will grow. [[outlook]]": "judgment_unlabelled",
                 "Just words.": "unreceipted_statement", "Typed only {{\"Q3\"}}.": "unreceipted_statement"}
        for source, reason in cases.items():
            with self.subTest(source=source):
                result = page.build(source, standard_claims())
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
        self.assertEqual(page.build("It is {{count}}.", standard_claims().get)["findings"], [])


class Standing(unittest.TestCase):
    def signed(self, claim_id, value, channel="review_page"):
        by = "person" if channel == "review_page" else "assistant"
        return computed(claim_id, value, unit="users", grade="signed",
                        facts=[fact("calculated"), fact("data_approved", "person", "review_page"),
                               fact("signed", by, channel)])

    def test_by_person_needs_every_signature_and_approval_from_the_review_page(self):
        claims = {"a": self.signed("a", 1), "b": self.signed("b", 2), "chat": self.signed("chat", 3, channel="chat"),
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
        self.assertEqual(page.build("It is {{count}} million.", claims)["standing"]["notes"], 3)


# ------------------------------------------------------------------ invariant 3, at random

VALUES = {"count": computed("count", 17), "share": computed("share", 0.5, unit="users", decimals=1),
          "rows": computed("rows", 1250, unit="contracts"), "gap": computed("gap", -7.05, decimals=2)}
TYPED = ("Q3", "000", "2019", "COVID-19", "\u201a000", "B2B")
FRAGMENTS = (
    "{{count}}", "{{share}}", "{{rows}}", "{{gap}}", "{{+count}}", "[[notice]]", "[[notice]]", '{{"Q3"}}',
    '{{"000"}}', '{{"2019"}}', '{{"COVID-19"}}', '{{"\u201a000"}}', '{{"B2B"}}', "words", "and", "the", "**", "*",
    "`", "\\", "&#55;", "&#x37;", "&amp;", "<!--", "-->", "<b>", "\u0301", "\u20e3", "\u200b", "\u2060", "\u00a0",
    "\u2009", "\u202e", "\u043e", "O", "l", "\uff17", "\u00b2", "\u00b9", "\u0663", "\u4e09", "\u2469", "\u00bd",
    "\n", "-", "\u2212", ",", ".", " ", "_", "~~", "$", ":one:", "(", ")", "[x](y)", "1", "45", "0.05", "2031",
    "7", "7,5", "000", "Judgment:", "# ", "> ", "1. ", "\t", "million", "%", "\\.", "&#8203;", "users", " users",
    "contracts", "2019. ", "3. ", "2. ", '{{count}} {{"000"}}', '{{count}}\n{{"000"}}', "> {{count}}\n> {{rows}}",
    # the attacker's characters
    "\u0585", "\u1d0f", "\u01c0", "\u066c", "\u201a", "\u2e34", "\ua4f8", "\u02d7", "\u2796", "=-", ":-", "\u00b7",
    "\u2027", "\u0387", "\u2219", "\u22c5", "\u066b", "\u2010", "\u2011", "\ufe63", "\uff0d", "lOO%", "\u2013",
)


def random_char(rng):
    """Any assigned character outside ASCII, nobody's list."""
    while True:
        char = chr(rng.choice((rng.randint(0x80, 0x2fff), rng.randint(0x3000, 0xffff), rng.randint(0x10000, 0x1faff))))
        if unicodedata.category(char) not in ("Cn", "Cs", "Co"):
            return char


def random_page(rng):
    lines = []
    for _ in range(rng.randint(1, 4)):
        parts = [rng.choice(("{{count}}", "{{share}}", "{{rows}}", "{{gap}}", "[[notice]]", "words"))]
        for _ in range(rng.randint(0, 7)):
            parts.append(rng.choice(FRAGMENTS) if rng.random() < 0.8 else random_char(rng))
        rng.shuffle(parts)
        lines.append(rng.choice(("", " ")).join(parts))
    return "\n".join(lines)


class InvariantThree(unittest.TestCase):
    def test_every_number_a_reader_sees_is_accounted_for(self):
        rng = random.Random(20261222)
        claims = dict(VALUES, notice=sourced("notice", EXCERPT))
        allowed = {"17", "+17", "0.5", "1250", "-7.05"} | set(TYPED)
        allowed |= {number for text in TYPED + (EXCERPT,) for number in seen_numbers(text)}
        built = refused = 0
        for _ in range(12000):
            source = random_page(rng)
            result = page.build(source, claims)
            if result["findings"]:
                refused += 1
                self.assertIsNone(result["markdown"])
                continue
            built += 1
            banner, body, _ = regions(result["markdown"])
            for block in reader_blocks(body) + reader_blocks(banner):
                for number in seen_numbers(block):
                    self.assertIn(number, allowed, f"{ascii(source)} -> {ascii(block)}")
            self.assertFalse(any(unicodedata.category(char) in ("Cf", "Co", "Cn") for char in result["markdown"]),
                             ascii(source))
            self.assertLessEqual({item["text"] for item in result["standing"]["typed"]}, set(TYPED), ascii(source))
        self.assertGreater(built, 300)
        self.assertGreater(refused, 300)


if __name__ == "__main__":
    unittest.main()

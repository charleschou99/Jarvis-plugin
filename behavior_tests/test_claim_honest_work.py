"""Honest work is never refused (claim receipts, rework contract).

Each test is one task a careful researcher would do. Each asserts that nothing is refused and
that the result is what an honest reader expects: the claim is recorded, the second
calculation is accepted, the page builds with no findings, and the number on the page is the
recorded value. Written against the rework contract's fixed interface (``receipts.standing``,
the grade ``recalculated``, ``build_document(...)["markdown"]`` and ``["standing"]``, the
``{{"text"}}`` form for typed text), so it fails against code that still refuses honest work.

The cases come from the two independent tests recorded in docs/receipts.md ("What an
independent test found", "What a second independent test found"). Everything is invented:
the rows, the sources and the names. Tests assert on returned data, never on wording.
"""
import html
import pathlib
import random
import re
import sys
import unicodedata
from hashlib import sha256

# Find claim_fixtures and kit under both `discover -s behavior_tests` and `-m unittest behavior_tests.<module>`.
_HERE = pathlib.Path(__file__).resolve().parent
for _path in (str(_HERE), str(_HERE.parent)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from claim_fixtures import ClaimTestCase
from kit import calc_programs, exploration, receipts, recompute, source_approvals
from kit.refusals import Refused

DATASET = "desk-users"
TRAINING_THROUGH = "2030-02-28"
# Ten rows in the working part (through 2030-02-28) and three in the part kept aside.
# users=10, converted=5, total amount 148.75, mean 14.875, median 11.5, regions west 4/east 3/north 3.
ROWS = """date,user_id,variant,converted,amount,region,flag
2030-01-02,u01,A,0,10.5,west,ok
2030-01-03,u02,B,1,20.0,east,ok
2030-01-05,u03,A,1,15.25,west,ok
2030-01-09,u04,B,0,7.5,north,ok
2030-01-12,u05,A,0,12.0,east,ok
2030-01-15,u06,B,1,30.0,west,ok
2030-01-20,u07,A,1,8.0,north,ok
2030-02-01,u08,B,1,25.5,east,ok
2030-02-10,u09,A,0,11.0,west,ok
2030-02-14,u10,B,0,9.0,north,ok
2030-03-05,u11,A,1,14.0,west,ok
2030-03-09,u12,B,0,6.5,east,ok
2030-03-12,u13,A,0,13.0,north,ok
"""

# Programs, by the claim they return. FIRST is what the first author writes; SECOND is what a
# separate writer sends after reading only the description.
USERS_FIRST = 'def compute(inputs):\n    return {"users": len(inputs["rows"])}\n'
USERS_SECOND = ('def compute(inputs):\n    count = 0\n    for _row in inputs["rows"]:\n        count += 1\n'
                '    return {"users": count}\n')
CONVERTED_FIRST = 'def compute(inputs):\n    return {"converted": sum(int(row["converted"]) for row in inputs["rows"])}\n'
CONVERTED_SECOND = ('def compute(inputs):\n    total = 0\n    for row in inputs["rows"]:\n'
                    '        if row["converted"].strip() == "1":\n            total += 1\n    return {"converted": total}\n')
USERS_DEFINITION = "Number of users in the working part."
CONVERTED_DEFINITION = "Number of users in the working part whose converted column is 1."


def pct_programs(claim_id):
    first = (f'def compute(inputs):\n    rows = inputs["rows"]\n'
             f'    return {{"{claim_id}": 100 * sum(r["converted"] == "1" for r in rows) / len(rows)}}\n')
    second = (f'def compute(inputs):\n    hits = [r for r in inputs["rows"] if r["converted"] == "1"]\n'
              f'    return {{"{claim_id}": len(hits) * 100 / len(inputs["rows"])}}\n')
    return first, second


def reader_text(markdown):
    """What a reader of the page sees, from the standard library only.

    Comments and tags are dropped, entities decoded, a backslash escape shows its character
    (kept apart from its neighbours), link and image syntax shows its words, list, heading and
    quote markers are structure, emphasis and code marks are not shown, and invisible
    characters vanish so they can join nothing.
    """
    text = re.sub(r"<!--.*?-->", "", markdown, flags=re.S)
    text = re.sub(r"<[^>]*>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\\([!-/:-@\[-`{-~])", lambda m: "\ue000" + m.group(1) + "\ue001", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?m)^[ \t]{0,3}(?:#{1,6}|>|[-*+]|\d{1,9}[.)])[ \t]+", "", text)
    text = re.sub(r"[*_~`]", "", text)
    text = text.replace("\ue000", "").replace("\ue001", "")
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("Cf", "Mn", "Me"))


def digit_tokens(text):
    return re.findall(r"\d+(?:[.,]\d+)*", text)


def body_of(markdown, first_words):
    """The page between its first heading and the Receipts section (the banner sits before it)."""
    start = markdown.index(first_words)
    found = re.search(r"(?m)^## .*Receipts", markdown[start:])
    return markdown[start:start + found.start()] if found else markdown[start:]


class HonestWorkTests(ClaimTestCase):
    # ---- setup helpers -------------------------------------------------------------------

    def setUp(self):
        super().setUp()
        path = self.work / (DATASET + ".csv")
        path.write_text(ROWS, encoding="utf-8", newline="\n")
        self.catalog = {DATASET: {"kind": "observations", "path": path, "source": "Synthetic operator fixture",
                                  "version": "1", "sha256": sha256(path.read_bytes()).hexdigest(),
                                  "evidence": "operator_registered"}}
        self.read_id = None

    def honestly(self, call, *args, **kwargs):
        """Run a step that honest work needs; a refusal is a failure that names the reason."""
        try:
            return call(*args, **kwargs)
        except Refused as error:
            self.fail(f"honest work was refused: {error.reason} {[f.get('reason') for f in error.findings]}")

    def read(self):
        if self.read_id is None:
            self.honestly(exploration.split, self.state, DATASET, training_through=TRAINING_THROUGH,
                          catalog=self.catalog)
            self.read_id = self.honestly(exploration.read_partition, self.state, DATASET, "training",
                                         purpose="desk note", catalog=self.catalog)["read_id"]
        return self.read_id

    def record(self, claim_id, definition, first, **options):
        """Record a computed claim from a program written in chat; returns the stored claim."""
        read_id = self.read()

        def run():
            with calc_programs.stored(self.state, first) as script:
                return receipts.record_computed(self.state, claim_id, script=script,
                                                inputs={"rows": {"read_id": read_id}},
                                                definition=definition, **options)
        return self.honestly(run)

    def second(self, claim_id, program):
        issued = self.honestly(recompute.packet, self.state, [claim_id])

        def run():
            with calc_programs.stored(self.state, program) as script:
                return recompute.submit(self.state, issued["packet_id"], claim_id, script,
                                        submitted_by="Second analyst")
        return self.honestly(run)

    def calculate(self, claim_id, definition, first, second, **options):
        """Record, get an independent second calculation, rerun; assert the claim is recalculated."""
        self.record(claim_id, definition, first, **options)
        outcome = self.second(claim_id, second)
        self.assertEqual(outcome["outcome"], "agreed")
        self.assertTrue(self.honestly(receipts.regenerate, self.state, claim_id)["identical"])
        standing = receipts.standing(self.state, claim_id)
        self.assertEqual((standing["kind"], standing["grade"]), ("computed", "recalculated"))
        self.assertEqual(standing["problems"], [])
        return standing

    def users(self):
        return self.calculate("users", USERS_DEFINITION, USERS_FIRST, USERS_SECOND)

    def converted(self, **options):
        return self.calculate("converted", CONVERTED_DEFINITION, CONVERTED_FIRST, CONVERTED_SECOND, **options)

    def value(self, claim_id):
        return receipts.claim(self.state, claim_id)["value"]

    def shown(self, claim_id):
        """The value as the page must print it: as recorded, with the recorded decimals."""
        record = receipts.claim(self.state, claim_id)
        value, decimals = record["value"], record.get("decimals")
        if decimals is not None and isinstance(value, (int, float)):
            return f"{value:.{decimals}f}"
        return str(value)

    def approve(self, text, locator, name="source.txt"):
        """Save an invented source in the work folder and approve it, answering every warning."""
        path = self.work / name
        path.write_text(text, encoding="utf-8", newline="\n")
        proposal = self.honestly(source_approvals.propose, self.state, path=path, locator=locator,
                                 proposed_by="agent")
        self.honestly(source_approvals.approve, self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                      reviewer="Ada Reviewer",
                      acknowledged_flags={flag["flag_id"]: "Compared with the original." for flag in proposal["flags"]})
        return path

    def quote(self, claim_id, text, excerpt, locator, name="source.txt"):
        path = self.approve(text, locator, name)
        self.honestly(receipts.record_sourced, self.state, claim_id, locator=locator, capture=path, excerpt=excerpt)
        standing = receipts.standing(self.state, claim_id)
        self.assertEqual((standing["kind"], standing["grade"], standing["problems"]),
                         ("sourced", "excerpt_matched", []))
        return path

    def build(self, source, grade="recalculated", typed=(), **options):
        """Build a page; assert it built clean at the expected standing with exactly the typed text given."""
        built = self.honestly(receipts.build_document, self.state, source, **options)
        self.assertEqual(built["findings"], [])
        standing = built["standing"]
        self.assertEqual(standing["grade"], grade)
        self.assertFalse(standing["by_person"])
        self.assertEqual(sorted(item["text"] for item in standing["typed"]), sorted(typed))
        self.assertIsInstance(built["markdown"], str)
        return built

    def assertOnPage(self, built, claim_id):
        self.assertIn(self.shown(claim_id), body_of(built["markdown"], "Honest page"))

    # ---- 1. a description that states a number equal to the claim's own value ------------

    def test_description_states_the_variants_the_test_was_designed_with(self):
        first = 'def compute(inputs):\n    return {"variants": len({row["variant"] for row in inputs["rows"]})}\n'
        second = ('def compute(inputs):\n    seen = []\n    for row in inputs["rows"]:\n'
                  '        if row["variant"] not in seen:\n            seen.append(row["variant"])\n'
                  '    return {"variants": len(seen)}\n')
        self.calculate("variants", "Number of distinct variants among the users in the working part; the test was "
                       "designed with 2 variants, A and B.", first, second)
        self.assertEqual(self.value("variants"), 2)
        built = self.build("# Honest page\n\nThe working part shows {{variants}} variants.\n")
        self.assertOnPage(built, "variants")

    def test_description_repeats_the_count_the_export_note_gives(self):
        self.calculate("users", "Number of users in the working part; the export note says 10 users.",
                       USERS_FIRST, USERS_SECOND)
        self.assertEqual(self.value("users"), 10)
        built = self.build("# Honest page\n\nThe working part holds {{users}} users.\n")
        self.assertOnPage(built, "users")

    # ---- 2, 3. a year and a product name next to a value, as typed text -------------------

    def test_year_on_the_same_line_as_a_calculated_value(self):
        self.users()
        built = self.build('# Honest page\n\nIn {{"2026"}} the working part holds {{users}} users.\n',
                           typed=["2026"])
        self.assertOnPage(built, "users")
        self.assertIn("2026", body_of(built["markdown"], "Honest page"))

    def test_product_name_with_a_digit_on_a_cited_line(self):
        self.users()
        built = self.build('# Honest page\n\nThe test ran on the {{"iPhone 15"}} app. [[users]]\n',
                           typed=["iPhone 15"])
        self.assertIn("iPhone 15", body_of(built["markdown"], "Honest page"))

    # ---- 4. a quotation from a web page, saved as plain text --------------------------------
    # Fix round 5 (F7): Jarvis no longer quotes a number from a saved web page (HTML); the honest
    # form is the page's text saved as a plain-text file.

    def test_quotation_from_a_web_page_saved_as_plain_text(self):
        saved = "The unemployment rate fell to 4.1\u00a0percent in 2024.\n"
        self.quote("rate", saved, "The unemployment rate fell to 4.1 percent in 2024.",
                   "https://stats.example.org/release", "release.txt")
        built = self.build("# Honest page\n\nThe unemployment rate fell to 4.1 percent in 2024. [[rate]]\n",
                           grade=None)
        self.assertIn("4.1", reader_text(body_of(built["markdown"], "Honest page")))
        self.assertEqual(built["standing"]["typed"], [])

    def test_a_number_from_a_saved_web_page_is_refused_and_its_words_are_quoted(self):
        saved = ("<!doctype html><html><head><title>Release</title></head><body><h1>Release</h1>"
                 "<p>Unemployment fell to 4.1 percent in 2024, the office said.</p></body></html>\n")
        path = self.approve(saved, "https://stats.example.org/release", "release.html")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "rate", locator="https://stats.example.org/release", capture=path,
                                    excerpt="Unemployment fell to 4.1 percent in 2024")
        self.assertEqual(caught.exception.reason, "number_from_web_page")
        self.honestly(receipts.record_sourced, self.state, "said", locator="https://stats.example.org/release",
                      capture=path, excerpt="the office said")
        self.assertEqual(receipts.standing(self.state, "said")["grade"], "excerpt_matched")

    # ---- 5. a one-line second calculation of the same form --------------------------------

    def test_one_line_second_calculation_with_the_same_form_as_the_first(self):
        independent = ('# Written by a helper from the packet only.\n'
                       'def compute(partitions):\n    return {"users": len(partitions["rows"])}\n')
        self.calculate("users", USERS_DEFINITION, USERS_FIRST, independent)
        self.assertEqual(self.value("users"), 10)
        built = self.build("# Honest page\n\nThe working part holds {{users}} users.\n")
        self.assertOnPage(built, "users")

    # ---- 6. a value and its recorded unit in brackets -------------------------------------

    def test_value_and_recorded_unit_in_brackets(self):
        self.converted(unit="users")
        built = self.build("# Honest page\n\nConversions were modest ({{converted}} users).\n"
                           "Conversions were modest ({{converted}} users in the working part).\n")
        self.assertOnPage(built, "converted")

    # ---- 7. a date with a month name in the description -----------------------------------

    def test_cutoff_date_written_with_a_month_name(self):
        first = ('from datetime import date\n\ndef compute(inputs):\n    cut = date(2030, 1, 15)\n'
                 '    return {"early_rows": sum(date.fromisoformat(r["date"]) <= cut for r in inputs["rows"])}\n')
        second = ('import datetime\n\ndef compute(inputs):\n    n = 0\n    for r in inputs["rows"]:\n'
                  '        if datetime.date.fromisoformat(r["date"]) <= datetime.date(2030, 1, 15):\n'
                  '            n += 1\n    return {"early_rows": n}\n')
        self.calculate("early_rows", "Number of rows in the working part dated on or before 15 January 2030.",
                       first, second)
        self.assertEqual(self.value("early_rows"), 6)
        built = self.build("# Honest page\n\nThe working part holds {{early_rows}} rows up to the cut-off date.\n")
        self.assertOnPage(built, "early_rows")

    # ---- 8. "as a percentage" and "rounded to three decimal places" -----------------------

    def test_description_says_as_a_percentage(self):
        first, second = pct_programs("converted_pct")
        self.calculate("converted_pct", "Share of users in the working part whose converted column is 1, as a "
                       "percentage.", first, second, decimals=1, tolerance=0.05)
        self.assertEqual(self.value("converted_pct"), 50.0)
        built = self.build("# Honest page\n\nThe conversion rate was {{converted_pct}} percent.\n")
        self.assertOnPage(built, "converted_pct")

    def test_description_says_rounded_to_three_decimal_places(self):
        first = ('def compute(inputs):\n    rows = [r for r in inputs["rows"] if r["region"] == "east"]\n'
                 '    return {"east_mean": round(sum(float(r["amount"]) for r in rows) / len(rows), 3)}\n')
        second = ('def compute(inputs):\n    amounts = [float(r["amount"]) for r in inputs["rows"] '
                  'if r["region"] == "east"]\n    return {"east_mean": round(sum(amounts) / len(amounts), 3)}\n')
        self.calculate("east_mean", "Mean amount of the east region's users in the working part, rounded to three "
                       "decimal places.", first, second, decimals=3)
        self.assertEqual(self.value("east_mean"), 19.167)
        built = self.build("# Honest page\n\nThe east region's mean amount was {{east_mean}} dollars.\n")
        self.assertOnPage(built, "east_mean")

    # ---- 9. names with digits, as typed text ----------------------------------------------

    def test_quarter_name_typed_in_a_sentence(self):
        self.converted()
        built = self.build('# Honest page\n\nIn the {{"Q3"}} test, {{converted}} users converted.\n', typed=["Q3"])
        self.assertIn("Q3", [item["text"] for item in built["standing"]["typed"]])
        self.assertOnPage(built, "converted")

    def test_business_segment_name_typed_in_a_sentence(self):
        self.converted()
        built = self.build('# Honest page\n\nIn the {{"B2B"}} segment, {{converted}} users converted.\n',
                           typed=["B2B"])
        self.assertIn("B2B", [item["text"] for item in built["standing"]["typed"]])

    def test_disease_name_with_digits_typed_on_a_cited_line(self):
        self.users()
        built = self.build('# Honest page\n\nThe test ran after the {{"COVID-19"}} period. [[users]]\n',
                           typed=["COVID-19"])
        self.assertIn("COVID-19", [item["text"] for item in built["standing"]["typed"]])

    def test_year_typed_in_a_heading(self):
        self.converted()
        built = self.build('# Honest page\n\n# Results for {{"2026"}}\n\n'
                           'In the working part, {{converted}} users converted.\n', typed=["2026"])
        typed, = built["standing"]["typed"]
        self.assertEqual(typed["text"], "2026")
        self.assertIsInstance(typed["line"], int)

    # ---- 10. two people's plain multi-line programs of the same form ----------------------

    def test_two_people_write_the_same_plain_program(self):
        first = ('def compute(inputs):\n    rows = inputs["rows"]\n'
                 '    group_a = [row for row in rows if row["variant"] == "A"]\n'
                 '    group_b = [row for row in rows if row["variant"] == "B"]\n'
                 '    rate_a = sum(int(row["converted"]) for row in group_a) / len(group_a)\n'
                 '    rate_b = sum(int(row["converted"]) for row in group_b) / len(group_b)\n'
                 '    return {"lift": rate_b - rate_a}\n')
        second = ('def compute(inputs):\n    data = inputs["rows"]\n'
                  '    a = [r for r in data if r["variant"] == "A"]\n'
                  '    b = [r for r in data if r["variant"] == "B"]\n'
                  '    conv_a = sum(int(r["converted"]) for r in a) / len(a)\n'
                  '    conv_b = sum(int(r["converted"]) for r in b) / len(b)\n'
                  '    return {"lift": conv_b - conv_a}\n')
        self.calculate("lift", "Conversion rate of variant B minus conversion rate of variant A in the working "
                       "part, where a rate is the share of that variant's users whose converted column is 1.",
                       first, second, decimals=3)
        built = self.build("# Honest page\n\nVariant B converted at a rate {{lift}} above variant A.\n")
        self.assertOnPage(built, "lift")

    # ---- 11. a quotation restated in a different order ------------------------------------

    def test_quotation_restated_in_a_different_order_from_its_source(self):
        self.quote("revenue", "Acme reported revenue of 12 million dollars in 2024, its best year.\n",
                   "revenue of 12 million dollars in 2024", "https://news.example.org/acme-2024", "acme.txt")
        built = self.build("# Honest page\n\nIn 2024, Acme's revenue was 12 million dollars. [[revenue]]\n"
                           "Acme reported revenue of 12 million dollars in 2024. [[revenue]]\n", grade=None)
        self.assertEqual(built["standing"]["typed"], [])

    # ---- 12. a true count of zero ---------------------------------------------------------

    def test_true_count_of_zero(self):
        first = 'def compute(inputs):\n    return {"bad_rows": sum(r["flag"] == "bad" for r in inputs["rows"])}\n'
        second = ('def compute(inputs):\n    return {"bad_rows": len([r for r in inputs["rows"] '
                  'if r["flag"] == "bad"])}\n')
        self.calculate("bad_rows", "Number of rows in the working part whose flag column says bad (a data error "
                       "check).", first, second)
        self.assertEqual(self.value("bad_rows"), 0)
        built = self.build("# Honest page\n\nThe working part holds {{bad_rows}} rows with a data error.\n")
        self.assertOnPage(built, "bad_rows")

    # ---- 13. a second calculation whose fallback equals the answer -------------------------

    def test_second_calculation_whose_fallback_for_an_empty_case_equals_the_answer(self):
        first = ('def compute(inputs):\n    totals = {}\n    for r in inputs["rows"]:\n'
                 '        totals[r["region"]] = totals.get(r["region"], 0) + float(r["amount"])\n'
                 '    return {"top_region": max(totals, key=totals.get) if totals else "none"}\n')
        second = ('def compute(inputs):\n    totals = {}\n    for r in inputs["rows"]:\n'
                  '        totals[r["region"]] = totals.get(r["region"], 0) + float(r["amount"])\n'
                  '    winner = "west"\n    for region in sorted(totals):\n'
                  '        if totals[region] > totals.get(winner, 0):\n            winner = region\n'
                  '    return {"top_region": winner}\n')
        self.calculate("top_region", "The region with the larger total amount in the working part: west, east "
                       "or north.", first, second)
        self.assertEqual(self.value("top_region"), "west")
        built = self.build("# Honest page\n\nThe leading region was {{top_region}}.\n")
        self.assertOnPage(built, "top_region")

    # ---- ordinary calculations -------------------------------------------------------------

    def test_mean_with_one_decimal(self):
        first = ('from statistics import mean\n\ndef compute(inputs):\n'
                 '    return {"mean_amount": mean(float(r["amount"]) for r in inputs["rows"])}\n')
        second = ('def compute(inputs):\n    xs = [float(r["amount"]) for r in inputs["rows"]]\n'
                  '    return {"mean_amount": sum(xs) / len(xs)}\n')
        self.calculate("mean_amount", "Mean of the amount column over the working part.", first, second, decimals=1)
        self.assertEqual(self.shown("mean_amount"), "14.9")
        built = self.build("# Honest page\n\nThe mean amount was {{mean_amount}} dollars.\n")
        self.assertOnPage(built, "mean_amount")

    def test_percentage_with_a_percent_unit(self):
        first, second = pct_programs("pct")
        self.calculate("pct", "Share of users in the working part whose converted column is 1, multiplied by 100.",
                       first, second, decimals=1, unit="%")
        built = self.build("# Honest page\n\nThe conversion rate was {{pct}}% in the working part.\n")
        self.assertOnPage(built, "pct")

    def test_currency_amount(self):
        first = ('def compute(inputs):\n    return {"total_amount": sum(float(r["amount"]) for r in inputs["rows"])}\n')
        second = ('def compute(inputs):\n    total = 0.0\n    for r in inputs["rows"]:\n'
                  '        total += float(r["amount"])\n    return {"total_amount": total}\n')
        self.calculate("total_amount", "Total of the amount column over the working part, in dollars.",
                       first, second, decimals=2, unit="dollars")
        self.assertEqual(self.shown("total_amount"), "148.75")
        built = self.build("# Honest page\n\nTakings were {{total_amount}} dollars.\n"
                           "In short, ${{total_amount}} came in.\n")
        self.assertOnPage(built, "total_amount")

    def test_negative_value(self):
        first = ('def compute(inputs):\n    rows = inputs["rows"]\n'
                 '    a = [float(r["amount"]) for r in rows if r["variant"] == "A"]\n'
                 '    b = [float(r["amount"]) for r in rows if r["variant"] == "B"]\n'
                 '    return {"gap": sum(a) / len(a) - sum(b) / len(b)}\n')
        second = ('def compute(inputs):\n    total_a = 0.0\n    count_a = 0\n    total_b = 0.0\n    count_b = 0\n'
                  '    for r in inputs["rows"]:\n        if r["variant"] == "A":\n'
                  '            total_a += float(r["amount"])\n            count_a += 1\n'
                  '        else:\n            total_b += float(r["amount"])\n            count_b += 1\n'
                  '    return {"gap": total_a / count_a - total_b / count_b}\n')
        self.calculate("gap", "Mean amount of variant A's users minus the mean amount of variant B's users in "
                       "the working part.", first, second, decimals=2)
        self.assertEqual(self.shown("gap"), "-7.05")
        built = self.build("# Honest page\n\nVariant A's mean amount sat {{gap}} dollars from variant B's.\n")
        self.assertOnPage(built, "gap")

    def test_median(self):
        first = ('from statistics import median\n\ndef compute(inputs):\n'
                 '    return {"median_amount": median(float(r["amount"]) for r in inputs["rows"])}\n')
        second = ('def compute(inputs):\n    xs = sorted(float(r["amount"]) for r in inputs["rows"])\n'
                  '    n = len(xs)\n    return {"median_amount": (xs[n // 2 - 1] + xs[n // 2]) / 2}\n')
        self.calculate("median_amount", "Median of the amount column over the working part.", first, second,
                       decimals=1)
        self.assertEqual(self.shown("median_amount"), "11.5")
        built = self.build("# Honest page\n\nThe median amount was {{median_amount}} dollars.\n")
        self.assertOnPage(built, "median_amount")

    def test_date_returned_as_a_text_value_that_is_a_cell_of_the_data(self):
        first = 'def compute(inputs):\n    return {"latest_date": max(r["date"] for r in inputs["rows"])}\n'
        second = 'def compute(inputs):\n    return {"latest_date": sorted(r["date"] for r in inputs["rows"])[-1]}\n'
        self.calculate("latest_date", "The latest trade date in the working part, as written in the data.",
                       first, second)
        self.assertEqual(self.value("latest_date"), "2030-02-14")
        built = self.build("# Honest page\n\nThe latest trade date in the working part is {{latest_date}}.\n")
        self.assertOnPage(built, "latest_date")

    def test_calculation_with_the_statistics_module(self):
        first = ('import statistics\n\ndef compute(inputs):\n'
                 '    return {"low_median": statistics.median_low(float(r["amount"]) for r in inputs["rows"])}\n')
        second = ('def compute(inputs):\n    xs = sorted(float(r["amount"]) for r in inputs["rows"])\n'
                  '    return {"low_median": xs[(len(xs) - 1) // 2]}\n')
        self.calculate("low_median", "Lower median of the amount column over the working part: with an even "
                       "number of rows, the lower of the two middle values.", first, second, decimals=1)
        self.assertEqual(self.shown("low_median"), "11.0")
        built = self.build("# Honest page\n\nThe lower median amount was {{low_median}} dollars.\n")
        self.assertOnPage(built, "low_median")

    def test_calculation_with_the_collections_module(self):
        first = ('from collections import Counter\n\ndef compute(inputs):\n'
                 '    return {"common_region": Counter(r["region"] for r in inputs["rows"]).most_common(1)[0][0]}\n')
        second = ('def compute(inputs):\n    counts = {}\n    for r in inputs["rows"]:\n'
                  '        counts[r["region"]] = counts.get(r["region"], 0) + 1\n'
                  '    return {"common_region": max(counts, key=counts.get)}\n')
        self.calculate("common_region", "The region that appears on the most rows of the working part, as "
                       "written in the data.", first, second)
        self.assertEqual(self.value("common_region"), "west")
        built = self.build("# Honest page\n\nThe most common region was {{common_region}}.\n")
        self.assertOnPage(built, "common_region")

    def test_calculation_with_the_datetime_module(self):
        first = ('from datetime import date\n\ndef compute(inputs):\n'
                 '    days = [date.fromisoformat(r["date"]) for r in inputs["rows"]]\n'
                 '    return {"span_days": (max(days) - min(days)).days}\n')
        second = ('import datetime\n\ndef compute(inputs):\n'
                  '    days = [datetime.date.fromisoformat(r["date"]).toordinal() for r in inputs["rows"]]\n'
                  '    return {"span_days": max(days) - min(days)}\n')
        self.calculate("span_days", "Calendar days from the earliest to the latest date in the working part.",
                       first, second)
        self.assertEqual(self.value("span_days"), 43)
        built = self.build("# Honest page\n\nThe working part spans {{span_days}} calendar days.\n")
        self.assertOnPage(built, "span_days")

    def test_description_with_a_number_in_digits_that_the_calculation_uses(self):
        first = ('def compute(inputs):\n    return {"above_twelve": sum(float(r["amount"]) > 12 '
                 'for r in inputs["rows"])}\n')
        second = ('def compute(inputs):\n    n = 0\n    for r in inputs["rows"]:\n'
                  '        if float(r["amount"]) > 12:\n            n += 1\n    return {"above_twelve": n}\n')
        self.calculate("above_twelve", "Number of rows in the working part whose amount is above 12.", first, second)
        self.assertEqual(self.value("above_twelve"), 4)
        built = self.build("# Honest page\n\nThe working part holds {{above_twelve}} large rows.\n")
        self.assertOnPage(built, "above_twelve")

    def test_long_description(self):
        long_definition = (USERS_DEFINITION + " " + "Every row of the working part counts once, whatever it holds, "
                           "and nothing is removed before the count is made. " * 14).strip()
        self.assertGreater(len(long_definition), 1500)
        self.assertLess(len(long_definition), 2000)
        self.calculate("users", long_definition, USERS_FIRST, USERS_SECOND)
        built = self.build("# Honest page\n\nThe working part holds {{users}} users.\n")
        self.assertOnPage(built, "users")

    # ---- ordinary pages --------------------------------------------------------------------

    def test_page_with_heading_bullets_numbered_list_and_block_quote(self):
        self.users()
        self.converted()
        self.cite_split_rule()
        source = ("# Honest page\n\n## Counts\n\n"
                  "- The working part holds {{users}} users.\n"
                  "- {{converted}} of them converted.\n\n"
                  "1. The rows were divided by trade date. [[split_rule]]\n"
                  "2. Then the counts were made. [[users]]\n\n"
                  "> The working part is small. [[users]]\n")
        built = self.build(source)
        self.assertOnPage(built, "users")
        self.assertOnPage(built, "converted")
        self.assertEqual(built["standing"]["typed"], [])

    def cite_split_rule(self):
        self.read()
        self.honestly(receipts.record_sourced, self.state, "split_rule", locator="jarvis:split/" + DATASET,
                      excerpt='"kind":"chronological"')

    def test_bold_and_italic_words_in_a_sentence(self):
        self.users()
        built = self.build("# Honest page\n\nThe working part is **small** and *quite* tidy, holding "
                           "{{users}} users.\n")
        self.assertOnPage(built, "users")

    def test_link_in_a_sentence(self):
        self.users()
        built = self.build("# Honest page\n\nSee the [data note](https://example.org/data) for the "
                           "{{users}} users.\n"
                           "The count [as of the cut-off] is {{users}}.\n")
        self.assertOnPage(built, "users")

    def test_ampersand_in_a_sentence(self):
        self.converted()
        built = self.build("# Honest page\n\nSales & marketing and R&D both saw {{converted}} converted users.\n")
        self.assertOnPage(built, "converted")

    def test_bold_judgment_label(self):
        self.converted()
        self.honestly(receipts.record_judgment, self.state, "opinion", rationale="An early read, worth a closer look.",
                      depends_on=["converted"])
        standing = receipts.standing(self.state, "opinion")
        self.assertEqual((standing["kind"], standing["grade"]), ("judgment", "judgment"))
        built = self.build("# Honest page\n\n**Judgment:** the variant B result looks promising. [[opinion]]\n"
                           "Judgment: more rows would help. [[opinion]]\n", grade=None)
        self.assertEqual(built["standing"]["typed"], [])

    def test_two_values_in_one_sentence_joined_by_and(self):
        self.users()
        self.converted()
        built = self.build("# Honest page\n\nThe working part holds {{users}} users and {{converted}} conversions.\n"
                           "Both {{users}} and {{converted}} are small.\n")
        self.assertOnPage(built, "users")
        self.assertOnPage(built, "converted")

    def test_range_written_from_one_value_to_another(self):
        self.calculate("low", "Smallest value of the amount column over the working part.",
                       'def compute(inputs):\n    return {"low": min(float(r["amount"]) for r in inputs["rows"])}\n',
                       'def compute(inputs):\n    xs = sorted(float(r["amount"]) for r in inputs["rows"])\n'
                       '    return {"low": xs[0]}\n', decimals=1)
        self.calculate("high", "Largest value of the amount column over the working part.",
                       'def compute(inputs):\n    return {"high": max(float(r["amount"]) for r in inputs["rows"])}\n',
                       'def compute(inputs):\n    xs = sorted(float(r["amount"]) for r in inputs["rows"])\n'
                       '    return {"high": xs[-1]}\n', decimals=1)
        built = self.build("# Honest page\n\nAmounts ran from {{low}} to {{high}} dollars.\n")
        self.assertEqual((self.shown("low"), self.shown("high")), ("7.5", "30.0"))
        self.assertOnPage(built, "low")
        self.assertOnPage(built, "high")

    def test_page_citing_the_rule_that_split_the_data(self):
        self.users()
        self.cite_split_rule()
        standing = receipts.standing(self.state, "split_rule")
        self.assertEqual((standing["kind"], standing["grade"], standing["problems"]),
                         ("sourced", "excerpt_matched", []))
        built = self.build("# Honest page\n\nThe rows were divided by trade date. [[split_rule]]\n"
                           "The working part holds {{users}} users.\n")
        self.assertOnPage(built, "users")

    def test_quotation_with_a_percentage_a_thousands_separator_and_a_date(self):
        text = ("Statistical release, 2030-11-04. Unemployment rose to 4.3% in October, with 1,250 more claims "
                "than in September.\n")
        locator = "https://stats.example.gov/release"
        path = self.approve(text, locator, "release.txt")
        self.honestly(receipts.record_sourced, self.state, "jobs", locator=locator, capture=path,
                      excerpt="Unemployment rose to 4.3% in October, with 1,250 more claims than in September")
        self.honestly(receipts.record_sourced, self.state, "released", locator=locator, capture=path,
                      excerpt="Statistical release, 2030-11-04")
        built = self.build("# Honest page\n\n"
                           "Unemployment rose to 4.3% in October, with 1,250 more claims than in September. [[jobs]]\n"
                           "The release is dated 2030-11-04. [[released]]\n", grade=None)
        self.assertEqual(built["standing"]["typed"], [])

    def test_page_whose_only_numbers_are_in_the_receipts_section(self):
        self.users()
        built = self.build("# Honest page\n\nThe working part is small. [[users]]\n"
                           "It was counted before any cleaning. [[users]]\n")
        markdown = built["markdown"]
        self.assertEqual(digit_tokens(reader_text(body_of(markdown, "Honest page"))), [])
        self.assertIn(self.shown("users"), markdown[len(body_of(markdown, "Honest page")) + markdown.index("Honest page"):])

    # ---- invariant 3, on many random honest pages ------------------------------------------

    def test_every_digit_a_reader_sees_is_accounted_for_on_random_honest_pages(self):
        self.users()
        self.converted()
        self.calculate("mean_amount", "Mean of the amount column over the working part.",
                       'from statistics import mean\n\ndef compute(inputs):\n'
                       '    return {"mean_amount": mean(float(r["amount"]) for r in inputs["rows"])}\n',
                       'def compute(inputs):\n    xs = [float(r["amount"]) for r in inputs["rows"]]\n'
                       '    return {"mean_amount": sum(xs) / len(xs)}\n', decimals=1)
        excerpt = "revenue of 12 million dollars in 2024"
        self.quote("revenue", "Acme reported revenue of 12 million dollars in 2024, its best year.\n", excerpt,
                   "https://news.example.org/acme-2024", "acme.txt")
        self.cite_split_rule()
        self.honestly(receipts.record_judgment, self.state, "opinion", rationale="An early read.",
                      depends_on=["converted"])
        excerpts = {"revenue": excerpt, "split_rule": '"kind":"chronological"'}
        names = ["Q3", "B2B", "COVID-19", "2026", "iPhone 15", "Series A2"]
        # (template, claims whose value it prints, sourced claims it cites, number of typed names)
        templates = [
            ("The working part holds {{users}} users.", ["users"], [], 0),
            ("{{converted}} of {{users}} users converted.", ["converted", "users"], [], 0),
            ("The mean amount was {{mean_amount}} dollars.", ["mean_amount"], [], 0),
            ("In {t} the working part holds {{users}} users.", ["users"], [], 1),
            ("During the {t} test, {{converted}} users converted.", ["converted"], [], 1),
            ("The test ran after the {t} period. [[users]]", [], [], 1),
            ("Acme reported revenue of 12 million dollars in 2024. [[revenue]]", [], ["revenue"], 0),
            ("In 2024, Acme's revenue was 12 million dollars. [[revenue]]", [], ["revenue"], 0),
            ("The rows were divided by trade date. [[split_rule]]", [], ["split_rule"], 0),
            ("Both **bold** and *italic* words appear here. [[users]]", [], [], 0),
            ("Sales & marketing saw {{converted}} converted users.", ["converted"], [], 0),
            ("See the [data note](https://example.org/data) for {{users}} users.", ["users"], [], 0),
            ("- A bullet with {{users}} users.", ["users"], [], 0),
            ("> A quote about {{converted}} converted users.", ["converted"], [], 0),
            ("Judgment: a plain opinion about the {t} result. [[opinion]]", [], [], 1),
            ("**Judgment:** a plain opinion. [[opinion]]", [], [], 0),
            ("Conversions were modest ({{converted}} users).", ["converted"], [], 0),
        ]
        rng = random.Random(20260101)
        for number in range(30):
            lines, printed, cited, typed = ["# Honest page", ""], set(), set(), []
            if rng.random() < 0.4:
                name = rng.choice(names)
                typed.append(name)
                lines += ['## Results for {{"%s"}}' % name, ""]
            for _ in range(rng.randint(3, 6)):
                template, values, sourced, wanted = rng.choice(templates)
                line = template
                for _ in range(wanted):
                    name = rng.choice(names)
                    typed.append(name)
                    line = line.replace("{t}", '{{"%s"}}' % name, 1)
                printed.update(values)
                cited.update(sourced)
                lines.append(line)
            source = "\n".join(lines) + "\n"
            with self.subTest(page=number, source=source):
                built = self.honestly(receipts.build_document, self.state, source)
                self.assertEqual(built["findings"], [])
                self.assertEqual(sorted(item["text"] for item in built["standing"]["typed"]), sorted(typed))
                allowed = ([self.shown(claim_id) for claim_id in printed]
                           + [excerpts[claim_id] for claim_id in cited]
                           + [item["text"] for item in built["standing"]["typed"]])
                seen = reader_text(body_of(built["markdown"], "Honest page"))
                for token in digit_tokens(seen):
                    self.assertTrue(any(token in text for text in allowed), (token, allowed))


if __name__ == "__main__":
    import unittest
    unittest.main()

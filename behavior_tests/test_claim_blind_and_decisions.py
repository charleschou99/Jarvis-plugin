"""What the chat tools may say before the second calculation, and who stands behind a decision.

Each test answers one probe of the third outside attack (its number is in the test's
docstring). Everything is invented: constant calculation scripts, the synthetic contracts
fixture and loopback review pages.
"""
from hashlib import sha256
import json
import re
import pathlib
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from claim_fixtures import DATASET, FIXTURES, TRAINING_THROUGH, ClaimTestCase  # noqa: E402
from test_claim_signoff import SignoffTestCase  # noqa: E402
from kit import dataset_proposals, exploration, plain_words, receipts, recompute, signoff  # noqa: E402
from kit.refusals import Refused  # noqa: E402


CONSTANT = """import json, sys
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({{"values": {{"{key}": {value!r}}}}}, handle)
"""

# Page lines that put typed text, signs, points or other values right next to a value.
NEIGHBOURS = ('Total {{X}}{{"0"}}.', "Total {{X}}0 lots.", "Total .{{X}} lots.", "Total -{{X}} lots.",
              "Total {{X}}{{X}} lots.", "Total {{X}} million.", "Total {{X}}% of rows.", "Total 1{{X}}.",
              "Total {{X}},5 lots.", "Total {{X}}\u0966 lots.")


class _Constants(ClaimTestCase):
    def constant(self, claim_id, value, **options):
        """Record ``claim_id`` from a script that returns ``value`` whatever the data."""
        if not hasattr(self, "read"):
            self.ready_dataset()
            self.read = self.training_read()
        script = self.work / f"{claim_id}.py"
        script.write_text(CONSTANT.format(key=claim_id, value=value), encoding="utf-8", newline="\n")
        return receipts.record_computed(self.state, claim_id, script=script,
                                        inputs={"contracts": {"read_id": self.read["read_id"]}},
                                        definition="The total of the lots column.", **options)

    def second(self, claim_id, value):
        script = self.work / f"{claim_id}_second.py"
        script.write_text(CONSTANT.format(key=claim_id, value=value) + "# written separately\n",
                          encoding="utf-8", newline="\n")
        issued = recompute.packet(self.state, [claim_id])
        return recompute.submit(self.state, issued["packet_id"], claim_id, script, submitted_by="Second analyst")


class HiddenValueTests(_Constants):
    def checked(self, line, claim_id, build=False):
        source = "# Desk note\n\n" + line.replace("X", claim_id) + "\n"
        if build:
            with self.assertRaises(Refused) as caught:
                receipts.build_document(self.state, source, blind=True)
            findings = caught.exception.findings
        else:
            findings = receipts.check_document(self.state, source)["findings"]
        return json.loads(json.dumps(findings).replace(claim_id, "X"))

    def test_nothing_a_check_finds_depends_on_a_hidden_value(self):
        """Probe 12: ``{{secret}}{{"0"}}`` made a finding print "1500". Now a check of any page
        gives the same findings whatever the hidden value is, and never its digits."""
        self.constant("secret", 150)
        self.constant("other", 7)
        for line in NEIGHBOURS:
            for build in (False, True):
                with self.subTest(line=line, build=build):
                    found = self.checked(line, "secret", build)
                    self.assertEqual(found, self.checked(line, "other", build))
                    self.assertNotIn("150", json.dumps(found))

    def test_a_shown_value_is_checked_as_it_is(self):
        self.constant("secret", 150)
        self.second("secret", 150)
        found = receipts.check_document(self.state, 'Total {{secret}}{{"0"}}.\n')["findings"]
        self.assertIn("1500", json.dumps(found))

    def test_a_blind_build_needs_the_grade_no_hidden_value_has(self):
        self.constant("secret", 150)
        for require in ("recorded", "regenerated"):
            with self.assertRaises(Refused) as caught:
                receipts.build_document(self.state, "Total {{secret}}.\n", require=require, blind=True)
            self.assertEqual(caught.exception.reason, "invalid_option")

    def test_a_rerun_that_fails_keeps_its_messages_back_while_the_value_is_hidden(self):
        """A first program that fails on its rerun could print its value in the message."""
        self.ready_dataset()
        read = self.training_read()
        marker = self.work / "ran-once"
        script = self.work / "leaky.py"
        script.write_text(
            "import json, os, sys\n"
            f"marker = {str(marker)!r}\n"
            "if os.path.exists(marker):\n"
            "    raise SystemExit('the value is 150')\n"
            "open(marker, 'w').close()\n"
            "with open(sys.argv[2], 'w', encoding='utf-8') as handle:\n"
            "    json.dump({'values': {'secret': 150}}, handle)\n", encoding="utf-8", newline="\n")
        receipts.record_computed(self.state, "secret", script=script, inputs={"contracts": {"read_id": read["read_id"]}},
                                 definition="The total of the lots column.")
        rerun = receipts.regenerate(self.state, "secret")
        self.assertEqual([item["reason"] for item in rerun["findings"]], ["script_failed"])
        self.assertNotIn("150", json.dumps(rerun))
        self.assertTrue(receipts.value_hidden(self.state, "secret"))


def without_program_literals(result):
    """``result`` without the program's own literals that a note quotes (``literal``, ``value``):
    the constant scripts here write the value into the program, which the assistant wrote."""
    text = json.dumps(result)
    return json.loads(re.sub(r'"literal": "[^"]*", "value": [0-9.]+', '"literal": "L", "value": "L"', text))


class KeptBackTests(_Constants):
    """A value Jarvis keeps back reaches the page as kept back, never as a stand-in number."""

    LEANING = "# Desk note\n\nJudgment: demand is strong. [[strong]]\n"

    def lean_on(self, claim_id, value):
        self.constant(claim_id, value)
        receipts.record_judgment(self.state, "strong", rationale="The total shows strong demand.",
                                 depends_on=[claim_id])

    def test_an_opinion_on_a_kept_back_number_says_it_is_kept_back(self):
        """Probe 18 path: the receipt line once read "Calculated value 0" for a value of 150."""
        self.lean_on("once", 150)
        built = receipts.build_document(self.state, self.LEANING, blind=True)
        line = next(item for item in built["markdown"].split("\n") if item.startswith("- **&lsqb;once"))
        self.assertIn("*Calculated value* *kept back until a second calculation is sent*", line)
        value_part = line.split("*Calculated value*")[1].split("*grade*")[0]
        self.assertFalse(any(char.isdigit() for char in value_part), value_part)
        self.assertNotIn("150", built["markdown"])
        checked = receipts.check_document(self.state, self.LEANING)
        self.assertNotIn("150", json.dumps(without_program_literals(checked)))

    def test_the_page_is_the_same_whatever_the_kept_back_value(self):
        pages = []
        for value in (150, 7, 7.25):  # each program carries its literal, so each has the same note
            with self.subTest(value=value):
                self.state = self.state.parent / f"state_{str(value).replace('.', '_')}"
                if hasattr(self, "read"):
                    del self.read
                self.lean_on("once", value)
                built = receipts.build_document(self.state, self.LEANING, blind=True)
                pages.append(without_program_literals((built["markdown"], built["standing"], built["claims"],
                                                       receipts.check_document(self.state, self.LEANING))))
        self.assertEqual(len({json.dumps(page, sort_keys=True) for page in pages}), 1)

    def test_a_body_that_prints_a_kept_back_value_is_refused(self):
        self.constant("once", 150)
        for line in ("Total {{once}} lots.", "Total {{+once}}.", "Lots {{once}}"):
            with self.subTest(line=line):
                found = receipts.check_document(self.state, line + "\n")
                self.assertFalse(found["buildable"])
                self.assertEqual({item["reason"] for item in found["findings"]}, {"grade_below_minimum"})
                self.assertNotIn("150", json.dumps(without_program_literals(found)))
                with self.assertRaises(Refused):
                    receipts.build_document(self.state, line + "\n", blind=True)

    def test_the_page_cannot_format_a_kept_back_value(self):
        from kit import page
        view = {"value": page.KEPT_BACK, "decimals": 1, "unit": None}
        for attempt in (lambda: page._format_value(view), lambda: page._value_piece(view), lambda: str(page.KEPT_BACK),
                        lambda: f"{page.KEPT_BACK:.1f}", lambda: float(page.KEPT_BACK)):
            with self.assertRaises(TypeError):
                attempt()

    def test_a_value_with_a_second_calculation_is_printed(self):
        self.lean_on("once", 150)
        self.second("once", 150)
        built = receipts.build_document(self.state, self.LEANING, blind=True)
        self.assertIn("**150**", built["markdown"])
        self.assertNotIn("kept back until", built["markdown"])


class ToleranceTests(_Constants):
    def test_values_that_print_apart_are_not_called_the_same(self):
        """Probe 28: 10.4 and 10.9 agree within 0.5 but print as 10 and 11."""
        self.constant("total", 10.4, decimals=0, tolerance=0.5)
        receipts.regenerate(self.state, "total")
        self.assertEqual(self.second("total", 10.9)["outcome"], "agreed")
        agreed, = [item for item in receipts.standing(self.state, "total")["facts"]
                   if item["fact"] == "second_calculation_agreed"]
        self.assertEqual({key: agreed[key] for key in ("attempt", "printed_same", "first_value", "second_value",
                                                       "tolerance", "decimals")},
                         {"attempt": 1, "printed_same": False, "first_value": 10.4, "second_value": 10.9,
                          "tolerance": 0.5, "decimals": 0})
        words = plain_words.fact(agreed)
        for part in ("10.9", "10.4", "0.5", "tolerance"):
            self.assertIn(part, words)
        self.assertNotIn("same value", words)

    def test_values_that_print_alike_say_so_and_nothing_more(self):
        self.constant("total", 10.4, decimals=0, tolerance=0.5)
        self.second("total", 10.2)
        agreed, = [item for item in receipts.standing(self.state, "total")["facts"]
                   if item["fact"] == "second_calculation_agreed"]
        self.assertTrue(agreed["printed_same"])
        self.assertFalse({"first_value", "second_value"} & set(agreed))

    def test_equal_numbers_without_decimals_print_alike(self):
        self.constant("total", 10)
        self.second("total", 10.0)
        agreed, = [item for item in receipts.standing(self.state, "total")["facts"]
                   if item["fact"] == "second_calculation_agreed"]
        self.assertTrue(agreed["printed_same"])


class WhoTests(ClaimTestCase):
    def test_only_the_page_object_itself_is_a_person(self):
        page = object()
        with mock.patch.object(signoff, "PAGE", page, create=True):
            self.assertEqual(receipts.who(page), {"by": "person", "channel": "review_page"})
            for forged in ("review_page", "person", object(), None, ["chat"], {"channel": "review_page"}):
                with self.subTest(forged=forged), self.assertRaises(Refused) as caught:
                    receipts.who(forged)
                self.assertEqual(caught.exception.reason, "invalid_option")
        self.assertEqual(receipts.recorded_by({"channel": "review_page"}), {"by": "person", "channel": "review_page"})

    def test_the_first_read_of_the_part_kept_aside_is_known(self):
        self.ready_dataset()
        self.assertIsNone(exploration.first_read_at(self.state, DATASET))
        self.training_read()
        self.assertIsNone(exploration.first_read_at(self.state, DATASET))
        exploration.freeze(self.state, DATASET, choices={"claims": ["total"]}, frozen_by="Researcher",
                           catalog=self.catalog)
        first = exploration.read_partition(self.state, DATASET, "holdout", purpose="final", catalog=self.catalog)
        exploration.read_partition(self.state, DATASET, "holdout", purpose="again", catalog=self.catalog)
        self.assertEqual(exploration.first_read_at(self.state, DATASET), first["at"])
        self.assertEqual(exploration.first_read_at(self.state, DATASET, "training"),
                         exploration.reads(self.state, DATASET)[0]["at"])


class DecisionTests(SignoffTestCase):
    def page_decides(self, kind, subject_id, decision, **options):
        asked = signoff.request(self.state, kind, subject_id, **options)
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": decision})
        self.assertEqual(status, 303)

    def chat_approves(self, proposal):
        dataset_proposals.approve(self.state, proposal["proposal_id"], proposal["proposal_sha256"],
                                  reviewer="Researcher", channel="chat")
        signoff.record_chat(self.state, "dataset", proposal["proposal_id"], sha256=proposal["proposal_sha256"])

    def claim_on(self, role="training"):
        exploration.split(self.state, DATASET, training_through=TRAINING_THROUGH)
        self.catalog = dataset_proposals.catalog(self.state)
        if role == "holdout":
            exploration.freeze(self.state, DATASET, choices={"claims": ["mean_dte"]}, frozen_by="Researcher",
                               channel="chat")
            signoff.record_chat(self.state, "freeze", DATASET, sha256=exploration.frozen(self.state, DATASET)
                                ["choices_sha256"])
        read = exploration.read_partition(self.state, DATASET, role, purpose="desk note")
        self.record_dte("mean_dte", decimals=1, read=read)

    def facts(self, code):
        return [item for item in receipts.standing(self.state, "mean_dte")["facts"] if item["fact"] == code]

    def test_a_repeated_chat_approval_does_not_replace_a_persons(self):
        """Probe 20."""
        proposal = self.dataset_proposal()
        self.chat_approves(proposal)
        self.page_decides("dataset", proposal["proposal_id"], "approved")
        signoff.record_chat(self.state, "dataset", proposal["proposal_id"], sha256=proposal["proposal_sha256"])
        self.claim_on()
        approved, = self.facts("data_approved")
        self.assertEqual((approved["by"], approved["channel"], approved["person"]["current"]),
                         ("person", "review_page", True))
        self.assertEqual(self.facts("declined"), [])

    def test_a_persons_later_decline_is_shown_and_ends_their_approval(self):
        """Probe 21."""
        proposal = self.dataset_proposal()
        self.page_decides("dataset", proposal["proposal_id"], "approved")
        self.page_decides("dataset", proposal["proposal_id"], "declined")
        self.claim_on()
        approved, = self.facts("data_approved")
        self.assertNotEqual(approved["by"], "person")
        self.assertEqual(approved["person"]["decision"], "declined")
        declined, = self.facts("declined")
        self.assertEqual({key: declined[key] for key in ("by", "channel", "about", "subject_id", "dataset_id")},
                         {"by": "person", "channel": "review_page", "about": "dataset",
                          "subject_id": proposal["proposal_id"], "dataset_id": DATASET})
        self.assertIn("declined", plain_words.fact(declined))

    def test_a_persons_decline_after_a_chat_approval_is_shown(self):
        """Probe 22."""
        proposal = self.dataset_proposal()
        self.chat_approves(proposal)
        self.page_decides("dataset", proposal["proposal_id"], "declined")
        self.claim_on()
        approved, = self.facts("data_approved")
        self.assertEqual((approved["by"], approved["channel"]), ("assistant", "chat"))
        self.assertEqual(len(self.facts("declined")), 1)

    def test_a_person_approving_choices_after_the_part_was_read_is_marked(self):
        """Probe 23."""
        proposal = self.dataset_proposal()
        self.chat_approves(proposal)
        self.claim_on("holdout")
        frozen, = self.facts("choices_frozen")
        self.assertEqual((frozen["by"], frozen["after_holdout_read"]), ("assistant", False))
        self.page_decides("freeze", DATASET, "approved")
        frozen, = self.facts("choices_frozen")  # it still rests on the assistant, who froze before the read
        self.assertEqual((frozen["by"], frozen["channel"], frozen["after_holdout_read"]), ("assistant", "chat", True))
        self.assertEqual(frozen["person"]["decision"], "approved")
        self.assertIn("only after", plain_words.fact(frozen))

    def test_the_receipt_and_a_signature_stand_on_the_first_second_calculation(self):
        """Probe 25: with two agreeing second calculations the receipt, the review page and the
        signature all stand on the first."""
        proposal = self.dataset_proposal()
        self.page_decides("dataset", proposal["proposal_id"], "approved")
        self.claim_on()
        receipts.regenerate(self.state, "mean_dte")
        verifier = (FIXTURES / "dte_verifier.py").read_bytes()
        for text in (verifier, verifier + b"# written again\n"):
            stored = self.state / "claims" / "programs" / (sha256(text).hexdigest() + ".py")
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_bytes(text)
            issued = recompute.packet(self.state, ["mean_dte"])
            recompute.submit(self.state, issued["packet_id"], "mean_dte", stored, submitted_by="Second analyst")
        standing = recompute.standing_attempt(self.state, "mean_dte")
        self.assertEqual(standing["attempt"], 1)
        agreed, = self.facts("second_calculation_agreed")
        self.assertEqual((agreed["attempt"], agreed["script_sha256"]), (1, standing["script_sha256"]))
        asked = signoff.request(self.state, "claim", "mean_dte")
        _, material, _ = signoff.current_material(self.state, asked["request_id"])
        self.assertEqual(material["second_calculation"]["sha256"], standing["script_sha256"])
        status, _, _ = self.http("POST", asked["url"], {"token": self.token(asked["url"]), "decision": "approved"})
        self.assertEqual(status, 303)
        self.assertEqual(receipts.grade(self.state, "mean_dte"), "signed")
        signed, = self.facts("signed")
        self.assertEqual((signed["attempt"], signed["second_script_sha256"]), (1, standing["script_sha256"]))


class ExcerptBoundaryTests(ClaimTestCase):
    """Probes 14 and 15: an excerpt must not start or end inside a number a reader sees
    (``page.numbers_seen``)."""

    def refused(self, capture_text, excerpt):
        capture = self.work / "notice.txt"
        capture.write_text(capture_text, encoding="utf-8", newline="\n")
        self.approve_source(capture, "fixture://zephyr-quorum/notice")
        with self.assertRaises(Refused) as caught:
            receipts.record_sourced(self.state, "quote", locator="fixture://zephyr-quorum/notice",
                                    capture=capture, excerpt=excerpt)
        self.assertEqual(caught.exception.reason, "excerpt_not_in_capture")

    def test_whole_numbers_still_quote(self):
        capture = self.work / "notice.txt"
        capture.write_text("The trial enrolled 1 500 patients in 2023.\n", encoding="utf-8", newline="\n")
        self.approve_source(capture, "fixture://zephyr-quorum/notice")
        receipts.record_sourced(self.state, "quote", locator="fixture://zephyr-quorum/notice", capture=capture,
                                excerpt="1 500 patients in 2023")

    def test_an_excerpt_cannot_start_inside_a_number_grouped_by_spaces(self):
        for space in (" ", "\u00a0", "\u202f", "\u2009"):
            with self.subTest(space=repr(space)):
                self.refused(f"The trial enrolled 1{space}500 patients in 2023.\n", "500 patients in 2023")

    def test_an_excerpt_cannot_start_inside_a_number_grouped_by_apostrophes(self):
        for mark in ("'", "\u2019"):
            with self.subTest(mark=repr(mark)):
                self.refused(f"The desk cleared 1{mark}200 lots.\n", "200 lots")

    def test_an_excerpt_cannot_drop_the_sign_of_a_number(self):
        for sign in ("-", "\u2212", "+"):
            with self.subTest(sign=repr(sign)):
                self.refused(f"Revenue moved {sign}5 percent this quarter.\n", "5 percent this quarter")

    def test_an_excerpt_cannot_end_inside_a_grouped_number(self):
        self.refused("Enrolment reached 1 500 patients.\n", "Enrolment reached 1")



class JoinedLinesAndTypedText(unittest.TestCase):
    """Two coordinator rulings after the third attack: lines a renderer joins are read as one
    text, and typed text is short."""

    def build(self, source):
        from kit import page
        from test_claim_page_module import computed
        claims = {"twelve": computed("twelve", 12), "five": computed("five", 500), "users": computed("users", 12)}
        return page.build(source, claims)

    def reasons(self, source):
        return {item["reason"] for item in self.build(source)["findings"]}

    def test_a_number_across_a_joined_line_is_refused(self):
        for source in ("Users: {{twelve}}\n{{five}} in total.", "> Users: {{twelve}}\n> {{five}} in total.",
                       "> Users: {{twelve}}\n{{five}} in total.", "- Users: {{twelve}}\n  {{five}} in total.",
                       'In {{"2023"}}\n{{five}} users came.'):
            with self.subTest(source=source):
                self.assertIn("hand_typed_number", self.reasons(source))

    def test_lines_that_do_not_read_as_one_number_still_build(self):
        for source in ("Users: {{twelve}}\n\n{{five}} in total.", "Users: {{twelve}}.\n{{five}} in total.",
                       "Users: {{twelve}}\nIn total {{five}}.", "Users: {{twelve}}\n- {{five}} in total.",
                       "# Users {{twelve}}\n{{five}} in total."):
            with self.subTest(source=source):
                built = self.build(source)
                self.assertEqual(built["findings"], [])

    def test_the_hard_break_stays_in_the_output(self):
        self.assertIn("**12**.\\\n**500** in total.", self.build("Users: {{twelve}}.\n{{five}} in total.")["markdown"])

    def test_typed_text_is_at_most_24_characters(self):
        self.assertEqual(self.build('{{"ISO 9001"}} applies to {{twelve}} sites.')["findings"], [])
        self.assertEqual(self.build('In {{"%s"}} we had {{twelve}}.' % ("x" * 24))["findings"], [])
        typed = "\u201d. Every other number was signed by a person. \u201c"
        self.assertEqual(self.reasons('We counted {{twelve}}, {{"%s"}}.' % typed), {"typed_text_too_long"})
        self.assertEqual(self.reasons('In {{"%s"}} we had {{twelve}}.' % ("x" * 25)), {"typed_text_too_long"})
        self.assertIn("typed_text_too_long", plain_words.WORDS)


if __name__ == "__main__":
    unittest.main()

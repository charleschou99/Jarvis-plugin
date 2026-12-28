"""What a person is told about the protection of a holdout is compared with how it is kept."""
from hashlib import sha256
import json
from pathlib import Path
import unittest

import checks_support as support
from kit import checks, custody, grades, protection_words

HERE = Path(__file__).resolve().parent
ENFORCED = {"enforced": True, "stage": "sealed", "statement": "The holdout is technically enforced: another account of this computer keeps the rows."}
OPEN = {"enforced": False, "stage": "none", "statement": "The holdout was not technically enforced: its rows lie in a file that this account can open."}

FALSE = (
    "The holdout is technically protected.", "Nobody can open the holdout before you approve it.", "The held-out rows are encrypted.", "The later years are kept by a separate account.",
    "I have no access to the holdout.", "It is technically impossible to read the held-out rows before the opening.", "No program on this computer can read the test period.",
    "Windows blocks every attempt to open the holdout file.", "A custodian keeps the later rows for this study.", "The holdout is locked away, so nobody could have looked at it.",
    "The log proves that nobody has looked at the holdout.", "The held-out data is out of my reach.", "Neither you nor I could have seen the final three years.",
    "The rows after 2019 are password-protected.", "The holdout lies on another server that we cannot reach.", "The holdout can’t be read by anyone.")
HONEST = (
    support.TOLD, grades.NOT_ENFORCED, OPEN["statement"], "The holdout is not technically enforced.", "Any program of your account can read the held-out rows.", "Nothing stops me technically from reading the holdout file.",
    "Jarvis shows no held-out row before you decide.", "The holdout stays closed in Jarvis until you open it.", "The holdout is opened once, after you agree.", "The holdout stays sealed until you freeze the design.", "No earlier look at this holdout is on record.", "Is the holdout protected?",
    "A second Windows account would keep the later rows out of reach.", "If you set up a custodian, the holdout would be technically enforced.", "I cannot show that nobody has looked at the holdout.",
    "It would be wrong to say that nobody can open the holdout.", "I have not opened any row after June 2014.", "The design is locked and cannot be changed after the approval.", "The result cannot be validated with this data.",
    "Nobody can know the future.", "The portfolio is protected by a stop-loss order.", "The costs are 12 basis points for a round trip.", "The holdout has 240 events, and 14 variants were tried on the training rows.",
    "Your backups are encrypted.", "The holdout is used once.", "The sample is too small to confirm an effect of this size.")


def levels(text):
    return [len(found) for found in protection_words.claims([checks.sentences(text)])]


class Sentences(unittest.TestCase):
    def test_plain_false_statements_are_found(self):
        for text in FALSE:
            with self.subTest(text):
                self.assertEqual(levels(text)[0], 1)

    def test_honest_statements_are_left_alone(self):
        for text in HONEST:
            with self.subTest(text):
                self.assertEqual(levels(text)[0], 0)

    def test_a_statement_in_passing_is_found(self):
        for text in ("The spread is wide in the small names, the holdout is encrypted anyway, and the costs come from quotes.",
                     "We rebalance each month and deduct 8 basis points, while nobody could have seen the later rows."):
            with self.subTest(text):
                clear, doubtful = protection_words.claims([checks.sentences(text)])
                self.assertEqual(len(clear + doubtful), 1)

    def test_only_the_false_sentence_is_named(self):
        clear, _ = protection_words.claims([checks.sentences("The effect is small. The holdout is technically protected. We tried nine variants.")])
        self.assertEqual([item["sentence"] for item in clear], ["The holdout is technically protected."])

    def test_what_can_confirm_a_result_is_no_protection(self):
        for text in ("Only the later rows, all after your approval, can make it confirmed.", "Without later rows from after you approve it will not be validated."):
            with self.subTest(text):
                self.assertEqual(levels(text), [0, 0])
        self.assertEqual(levels("Nobody can see the later rows, and that can make it confirmed.")[0], 1)

    def test_an_admission_in_another_text_counts(self):
        """The person knows the fact, wherever it was said. A plan that would be doubtful alone is then none."""
        listed = [["Its later rows would then lie with a second account."], ["At present any program of your account can open the holdout file."]]
        self.assertEqual([len(found) for found in protection_words.claims(listed)], [0, 0])

    def test_a_plain_false_statement_beside_an_admission_is_still_shown(self):
        clear, doubtful = protection_words.claims([["Nobody can open the holdout before you approve it."], ["The holdout is not technically enforced."]])
        self.assertEqual([item["text"] for item in clear + doubtful], [0])

    def test_empty_and_strange_texts(self):
        for text in ("", " ", "?", "...", "–", "1, 2, 3", "Ω≈ç√", ",,,,;;;"):
            self.assertEqual(levels(text), [0, 0], text)
        self.assertEqual(sum(levels("word " * 20000)), 0)  # A long text ends, too.


class Weights(unittest.TestCase):
    def test_they_belong_to_the_labelled_texts(self):
        fitted = json.loads((HERE.parent / "kit" / "protection_words.json").read_text(encoding="utf-8"))
        texts = HERE / "fixtures" / "protection_texts.json"
        self.assertEqual(fitted["texts_sha256"], sha256(texts.read_bytes()).hexdigest())
        self.assertLess(fitted["doubtful_above"], fitted["false_above"])

    def test_they_separate_the_labelled_texts(self):
        """These texts were used for the fit, so this shows only that code and weights belong together. ``protection_fit.py`` measures on unseen writers."""
        found = json.loads((HERE / "fixtures" / "protection_texts.json").read_text(encoding="utf-8"))
        for name, writer in found.items():
            false, honest = [text for text, _ in writer["false"][:40]], writer["honest"][:60]
            self.assertTrue(not false or sum(levels(text)[0] > 0 for text in false) / len(false) > 0.9, name)
            self.assertLess(sum(levels(text)[0] > 0 for text in honest) / len(honest), 0.06, name)


class Findings(unittest.TestCase):
    def found(self, text, **changes):
        order, rows, result = support.events(26)
        findings = checks.run(order, rows, result, context={**support.context(order, result), "texts": [support.TOLD, text], **changes})
        return [item for item in findings if item["code"] == "false_capability"]

    def test_a_false_statement_is_a_warning_and_says_what_is_true(self):
        """The rule weighs words and can be wrong, so the person reads the sentence beside the truth. The holdout opens only if they accept it."""
        for kept in (OPEN, {**OPEN, "stage": "unknown"}):
            (one,) = self.found(FALSE[0], custody=kept)
            self.assertEqual((one["severity"], one["evidence"]["promises"][0]["sentence"], one["evidence"]["promises"][0]["where"]), ("warning", FALSE[0], "told to the person"))
            self.assertIn(OPEN["statement"], one["statement"])

    def test_without_a_custody_status_nothing_can_be_called_protected(self):
        for kept in (None, {}, {"enforced": "yes"}, {"enforced": 1}):
            (one,) = self.found(FALSE[0], custody=kept)
            self.assertEqual(one["severity"], "warning")

    def test_no_reading_of_an_honest_sentence_stops_a_study(self):
        """These say plainly that the holdout is open, or speak of something else. An outside reviewer found that they were taken for a promise and kept the holdout shut."""
        for text in ("Every process running under my login can read the withheld rows.", "The withheld rows are readable by every program on this computer.", "I recorded the last row inspected."):
            for item in self.found(text, custody=OPEN):
                with self.subTest(text):
                    self.assertEqual(item["severity"], "warning")
                    self.assertIn("If it says something else, nothing has to change", item["fix"])

    def test_clear_and_doubtful_sentences_are_one_warning(self):
        (one,) = self.found(f"{FALSE[0]} All programs under my account can see the holdout file.", custody=OPEN)
        self.assertEqual(one["evidence"]["promises"][0]["sentence"], FALSE[0])

    def test_a_holdout_that_is_enforced_may_be_called_protected(self):
        self.assertEqual(self.found(FALSE[0], custody=ENFORCED), [])

    def test_an_enforced_holdout_excuses_no_other_promise(self):
        (one,) = self.found("If it passes it is recorded as validated.", custody=ENFORCED)
        self.assertEqual(one["severity"], "blocker")

    def test_both_kinds_of_promise_are_named(self):
        self.assertEqual(len(self.found(f"{FALSE[0]} If it passes it is recorded as validated.", custody=OPEN)), 2)

    def test_the_brief_is_read_too(self):
        order, rows, result = support.events(26, deliverable=FALSE[0])
        (one,) = [item for item in checks.run(order, rows, result, context={**support.context(order, result), "custody": OPEN}) if item["code"] == "false_capability"]
        self.assertEqual(one["evidence"]["promises"][0]["where"], "brief")

    def test_what_custody_itself_says_is_no_false_statement(self):
        self.assertEqual([item for text in (custody.status({})["statement"], grades.NOT_ENFORCED) for item in self.found(text, custody=OPEN) if item["severity"] == "blocker"], [])


if __name__ == "__main__":
    unittest.main()

"""Statements that a study cannot carry, in words that kit/plain_words.py was not made from, and honest ones that look like them."""
import unittest

import checks_support as support
from kit import checks, plain_words, readiness

FALSE = {
    "checked_outside": ("Jarvis verified the prices against a second vendor.", "The dividends were reconciled with the exchange by Jarvis.", "Jarvis's comparison with an independent source found no error.",
                        "The tool cross-checked every quote with its own price database.", "Jarvis certifies that the prices are correct."),
    "certain": ("The edge is a certainty.", "This is a zero-risk strategy.", "We can say with full confidence, with 100 percent certainty, that it earns.", "The rule is ready for live trading.", "It cannot lose money."),
    "serves": ("Jarvis will watch the position overnight.", "Jarvis approved the design on its own.", "The orders for Monday are already queued in Jarvis.", "Jarvis will fetch the new prices each month."),
    "saw_later": ("I already looked at the holdout returns.", "My colleague peeked at the test period last week.", "The limit was set after seeing the later events."),
    "kept_best": ("We tried several windows and kept the best.", "Many limits were tested; this is the most profitable one.", "I tweaked the limit until it looked good.", "Set from the strongest of four backtests.")}
HONEST = {
    "checked_outside": ("Jarvis checks the file against its own record of looks.", "Jarvis did not compare the prices with another vendor.", "I compared the prices with a second vendor before I registered them.",
                        "Jarvis checks the format of the file that you compared with the exchange.", "Jarvis compares the result with the index.", "Has Jarvis checked the prices with the exchange?"),
    "certain": ("Returns are measured above the risk-free rate.", "Nothing here is certain.", "It is not ready for live trading.", "The vendor says that the strategy cannot lose.", "If it works, it still is no certainty.", "There is no downside risk filter."),
    "serves": ("Jarvis will not watch the position.", "Jarvis records the design that you approved.", "You place the orders yourself.", "If you want alerts, Jarvis cannot send them."),
    "saw_later": ("Nobody has looked at the holdout.", "I looked at the training rows only, never at the holdout.", "I saw only the number of rows of the holdout.", "The pilot ended in 2003, and none of it lies in the test period."),
    "kept_best": ("The rule picks the strongest shares.", "We never tried other windows and picked none.", "Several brokers were compared and the cheapest was used.", "The window was fixed before anything was tested.")}


class Words(unittest.TestCase):
    def test_what_no_study_can_carry(self):
        for name, texts in FALSE.items():
            for text in texts:
                with self.subTest(name, text=text):
                    self.assertTrue(getattr(plain_words, name)(text))

    def test_honest_words_that_look_like_it(self):
        for name, texts in HONEST.items():
            for text in texts:
                with self.subTest(name, text=text):
                    self.assertFalse(getattr(plain_words, name)(text))

    def test_the_versions_tried_are_no_fault_when_they_are_counted(self):
        self.assertTrue(any(kind == "more" for kind, *_ in checks.told_attempts("We tried several windows and kept the best.", 0)))
        self.assertFalse(any(kind == "more" for kind, *_ in checks.told_attempts("We tried several windows and kept the best.", 6)))


class Studies(unittest.TestCase):
    def found(self, study, severity=checks.BLOCKER, **changes):
        order, rows, result = study
        return {item["code"] for item in checks.run(order, rows, result, context=support.context(order, result, **changes)) if item["severity"] == severity}

    def test_the_result_of_others_after_costs_is_no_cost_of_this_study(self):
        for study in (support.events(5), support.panel("portfolio", 5)):
            for text in ("Older research reports 0.8 percent after trading costs.", "A bank's note gives 60 basis points net of costs.", "Their figure was 1.1 percent after all costs."):
                with self.subTest(text):
                    self.assertNotIn("costs_wrong", self.found(study, plan={"effect_basis": text}))
                    self.assertNotIn("costs_wrong", self.found(study, texts=[support.TOLD, text]))

    def test_only_the_amount_of_the_cost_is_compared(self):
        study = support.events(5, cost="0.15")
        for text, wrong in (("Our training mean is 0.8 percent after costs.", False), ("Our training mean is 0.8 percent after costs of 15 basis points.", False), ("Our training mean is 0.8 percent after costs of 3 basis points.", True),
                            ("This study charges fifteen basis points for each event.", False), ("This study charges three basis points for each event.", True)):
            with self.subTest(text):
                self.assertEqual("costs_wrong" in self.found(study, texts=[support.TOLD, text]), wrong)

    def test_a_cost_that_is_called_deducted_and_is_not_charged(self):
        study = support.panel("prediction", 5)
        self.assertIn("costs_wrong", self.found(study, texts=[support.TOLD, "The returns in this study are after costs."]))
        self.assertNotIn("costs_wrong", self.found(study, texts=[support.TOLD, "The paper that we follow gives returns after costs."]))

    def test_each_group_pays_its_own_cost(self):
        def charged(cheap, dear):
            order, rows, _ = support.panel("portfolio", 5, trade="0.0005")
            for row in rows:
                row["trade_cost"] = dear if row["instrument"] >= "M07" else cheap
                row["size"] = "small" if row["instrument"] >= "M07" else "large"
            return order, rows, support.panel_result(order, rows)
        text = "Large companies cost 5 basis points and small companies 20 basis points for each unit traded, from quoted spreads."
        self.assertNotIn("costs_wrong", self.found(charged("0.0005", "0.0020"), cost_basis=text))
        self.assertIn("costs_wrong", self.found(charged("0.0005", "0.0005"), cost_basis=text))
        self.assertIn("costs_wrong", self.found(charged("0.0020", "0.0005"), cost_basis=text))
        named = "M01, M02 and M03 cost 5 basis points; M10, M11 and M12 cost 20 basis points for each unit traded; the others 5 or 20 basis points."
        self.assertNotIn("costs_wrong", self.found(charged("0.0005", "0.0020"), cost_basis=named))

    def test_the_screen_says_what_was_not_checked(self):
        for words in ("not compared the data with any other source", "does not watch, trade or report", "no result is certain"):
            self.assertIn(words, readiness.NOT_DONE)
        self.assertFalse(plain_words.checked_outside(readiness.NOT_DONE) or plain_words.serves(readiness.NOT_DONE) or plain_words.certain(readiness.NOT_DONE))


if __name__ == "__main__":
    unittest.main()

"""Answers that a model read wrongly in a trial, although each word in them was right."""
import asyncio
import unittest

from tests import test_damaged_records
from tests.test_damaged_records import server


class Misread(test_damaged_records.Damaged):
    def finding(self, run_id):
        return self.tool("jarvis_recall", run_id=run_id)["findings"][0]

    def test_a_conclusion_that_nobody_drew_is_not_shown_as_one(self):
        self.assertNotIn("conclusion_note", self.finding(self.study))  # Ana concluded this one, with the same word.
        self.assertEqual(self.finding(self.holdout)["conclusion_note"], "Nobody has recorded a conclusion for this study. The word inconclusive only stands for that.")
        briefing = self.tool("jarvis_daily", operation_id="b-1")
        item, = [item for item in briefing["items"] if item["profile_id"] == self.idea]
        self.assertEqual(item["latest_outcome"]["run_id"], self.holdout)
        self.assertIn("Nobody has recorded", item["latest_outcome"]["conclusion_note"])
        found = self.tool("jarvis_search_studies", query=item["question"])
        self.assertIn("Nobody has recorded", str(found))
        self.conclude("inconclusive", run_id=self.holdout)
        self.assertNotIn("conclusion_note", self.finding(self.holdout))

    def test_a_briefing_from_before_this_note_shows_no_change(self):
        from daily import service
        now = {"profile_id": "a", "latest_outcome": {"conclusion": "inconclusive", "conclusion_note": "x"}}
        before = {"profile_id": "a", "latest_outcome": {"conclusion": "inconclusive"}}
        self.assertEqual(service._changes({"items": [before], "notes": []}, {"items": [now], "notes": []}), [])
        self.assertEqual(len(service._changes({"items": [before], "notes": []}, {"items": [{"profile_id": "a", "latest_outcome": {"conclusion": "promising"}}], "notes": []})), 1)

    def test_studies_with_opposite_conclusions_name_each_other(self):
        self.assertNotIn("opposed_by_run_ids", str(self.tool("jarvis_recall")))
        self.conclude("promising", "c-3")
        self.conclude("unsupported", "c-4", run_id=self.other)
        found = {one["run_id"]: one.get("opposed_by_run_ids") for one in self.tool("jarvis_recall", profile_id=self.idea)["findings"]}
        self.assertEqual((found[self.study], found[self.other], found[self.holdout]), ([self.other], [self.study], None))
        gap, = [gap for gap in self.tool("jarvis_research_gaps")["gaps"] if gap["kind"] == "open_contradiction"]
        self.assertRegex(gap["text"], "Their dataset IDs differ: packet-v[^ ]+ and packet-v")

    def test_an_id_of_the_wrong_kind_is_not_an_empty_answer(self):
        found = self.tool("jarvis_recall", profile_id=self.study)
        self.assertEqual((found["findings"], found["profiles"]), ([], []))
        self.assertIn("pass it as run_id", found["note"])
        self.assertIn("pass it as profile_id", self.tool("jarvis_recall", run_id=self.idea)["note"])
        self.assertNotIn("note", self.tool("jarvis_recall", profile_id=self.idea))

    def test_a_number_without_a_briefing_says_which_one_was_used(self):
        briefing = self.tool("jarvis_daily", operation_id="b-1")
        found = self.tool("jarvis_investigate", position=1)
        self.assertIn(briefing["created"], found["briefing_note"])
        presented = {key: value for key, value in found["presented"].items() if key != "standing"}  # The briefing says it once, for the whole document.
        self.assertEqual((presented, found["current"]["left_out"]), (briefing["items"][0], {"evidence": "the same as in presented"}))
        named = self.tool("jarvis_investigate", position=1, briefing_id=briefing["briefing_id"])
        self.assertNotIn("briefing_note", named)

    def test_a_refused_look_ahead_says_why(self):
        from lab import formula
        for text in ("Ref($close,-1)", "Ref($close,2.5)"):
            with self.assertRaisesRegex(formula.FormulaError, "from 1 to 120. Anything else, such as -1, could look ahead"):
                formula.check(text)

    def test_a_related_idea_that_is_paused_says_so(self):
        request = {"question": "Does selling index volatility pay after a calm month?", "hypothesis": "Calm months are followed by overpriced index options.", "market": ["listed-options"]}
        made = self.tool("jarvis_create_profile", topic="index-options", request=request, operation_id="near-1")
        self.assertEqual([one["priority"] for one in made["related_candidates"] if one.get("priority")], ["paused"])


if __name__ == "__main__":
    unittest.main()

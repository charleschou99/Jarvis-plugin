"""Synthetic disclosure checks, with no records or operational workflows."""
from copy import deepcopy
import unittest

from kit import checks
from test_chronology import APPROVED, ATTACHED, CUT, DESIGNS, HASH, LATE, ORDER, attempts, context, looks, step


def blockers(ctx):
    return checks.blockers(checks._unreported_attempts(ORDER, [], {}, ctx))


def changed(ctx):
    return list(checks._changed_design(ORDER, [], {}, ctx))


class ReportClocks(unittest.TestCase):
    def test_later_calendar_day_blocks_without_asserting_an_exact_order(self):
        for at in ("2027-12-31", "2027-12-31T06:10:40", " 2027-01-01 "):
            for filed in (ATTACHED, ATTACHED[:10], ATTACHED[:19]):
                with self.subTest(at=at, filed=filed):
                    row = step(at=at)
                    ctx = context([row], planned=1, recorded_at=[filed])
                    finding, = blockers(ctx)
                    self.assertEqual(finding["evidence"]["check"], "unreported_attempts")
                    item, = finding["evidence"]["chronology"]
                    self.assertEqual((item["at"], item["recorded_at"]), (at, filed))
                    self.assertEqual((item["vs_attachment"], item["vs_approval"]), ("unresolved", "unresolved"))
                    self.assertTrue(item["attachment_conflict"])
                    self.assertIn("unresolved", item["reason"])
                    self.assertEqual(checks.including_log(ctx, 1), 2)

    def test_no_relative_order_is_invented_for_missing_local_or_same_day_clocks(self):
        for at, filed in ((None, ATTACHED), ("bad", ATTACHED), (APPROVED, None), (APPROVED[:10], ATTACHED),
                          ("2026-12-31T23:59:00", ATTACHED), ("2026-12-31T23:59:00", ATTACHED[:19]),
                          ("2026-12-30", ATTACHED), (ATTACHED, ATTACHED[:10])):
            with self.subTest(at=at, filed=filed):
                self.assertFalse(checks._time_conflict(at, filed))
                row, = checks.history_trace([step(at=at)], DESIGNS, recorded_at=[filed])
                self.assertFalse(row["attachment_conflict"])
                self.assertEqual(row["vs_attachment"], "unresolved")
                self.assertEqual(blockers(context([step(at=at)], planned=1, recorded_at=[filed])), [])

    def test_known_offsets_take_priority_across_calendar_days(self):
        for at, expected in (("2027-01-01T00:33:09+02:00", False),
                             ("2027-01-01T01:00:00+02:00", False),
                             ("2026-12-31T18:00:01-05:00", True)):
            with self.subTest(at=at):
                self.assertIs(checks._time_conflict(at, "2026-12-31T23:00:00Z"), expected)

    def test_original_calendar_conflict_survives_a_later_retry(self):
        row = step(at="2027-01-01")
        original = dict(entry=row, recorded_at=ATTACHED)
        ctx = context([row], planned=1, recorded_at=["2027-06-30"], conflicting_reports=[original])
        finding, = blockers(ctx)
        item, = finding["evidence"]["chronology"]
        self.assertEqual((item["at"], item["recorded_at"]), (row["at"], ATTACHED))
        self.assertTrue(item["attachment_conflict"])


class DigestReports(unittest.TestCase):
    def test_comparable_alternate_digests_preserve_the_original_design(self):
        for value in ("B" * 64, "  " + "b" * 64 + " ", "\t" + "Ab" * 32 + "\n"):
            with self.subTest(value=value):
                ctx = context([step(at=ATTACHED, design=value)], planned=1)
                prior = deepcopy(ctx)
                finding, = changed(ctx)
                self.assertEqual((finding["code"], finding["severity"]), ("changed_design", checks.BLOCKER))
                self.assertEqual(finding["evidence"]["entries"][0]["design"], value)
                self.assertEqual(ctx, prior)
                self.assertEqual(checks.including_log(ctx, 1), 2)
                ctx["log"][0]["at"] = "2026-01-01T00:00:00Z"
                self.assertEqual(changed(ctx), [])
                ctx["log"][0]["at"] = APPROVED[:10]
                self.assertEqual(changed(ctx)[0]["code"], checks.NOT_CHECKED)

    def test_same_or_carried_digest_never_waives_an_attempt_or_changes_the_record(self):
        carried = "a5" * 32
        items = [step(at=ATTACHED, design=value) for value in (HASH, HASH.upper(), "  " + carried.upper() + " ")]
        ctx = context(items)
        ctx["designs"] = dict(DESIGNS, approved_aliases=[HASH, carried])
        before = deepcopy(ctx)
        self.assertEqual(changed(ctx), [])
        details, = attempts(ctx)
        self.assertEqual(details["shown"]["log"], 3)
        self.assertEqual(details["different_designs"], 1)
        self.assertEqual([x["design"] for x in details["chronology"]], [x["design"] for x in items])
        self.assertTrue(all(x["design_match"] for x in details["chronology"]))
        self.assertEqual(ctx, before)

    def test_manual_formatting_does_not_relax_machine_digest_validation(self):
        ctx = context([step(at=ATTACHED, design="b" * 63), step(at=ATTACHED, design="v2")])
        self.assertEqual(changed(ctx), [])
        for name in ("approved", "run"):
            ctx["designs"] = {**DESIGNS, name: HASH.upper()}
            with self.assertRaises(checks.Unreadable):
                changed(ctx)


class DisclosureCounts(unittest.TestCase):
    def test_reports_are_not_evidence_of_unique_exposures(self):
        for words, paired in (("Viewed the market data.", True), ("Inspected the same prices.", False)):
            with self.subTest(words=words):
                ctx = context([step(what=words, result_seen=False, rows_through=LATE),
                               step(what="Saw the returns.", result_seen=False, rows_through="2022-01-04")])
                ctx["plan"]["earlier_looks"] = [dict(what="Viewed the market data.", through=LATE, by="A")]
                finding, = looks(ctx)
                info = finding["evidence"]
                self.assertIn("3 reports", finding["statement"])
                self.assertIn("Viewed the market data.", finding["statement"])
                self.assertIn("distinct exposures is unknown", finding["statement"])
                self.assertNotIn("3 earlier looks", finding["statement"])
                self.assertEqual((info["latest_reported_day"], info["number_of_reports"]), (LATE, 3))
                self.assertEqual((info["number_of_looks"], info["number_of_looks_is_minimum"]), (3 - paired, paired))
                self.assertIsNone(info["distinct_exposures"])
                self.assertIn("pair", info["counting_convention"])
                self.assertEqual([item["source"] for item in info["looks"]], ["plan", "log", "log"])

    def test_explicit_observation_with_no_last_date_does_not_become_an_attempt(self):
        for words in ("Viewed market data", "Reviewed daily observations.", "Reviewed first sample and saw result",
                      "We read the price values.", "I inspected raw returns, without seeing any results.",
                      "Market prices were viewed.", "Read column names, then looked at the actual rows.",
                      "Read headers and viewed daily prices.", "Checked the market prices.", "Peeked at prices.",
                      "I had not seen any results but I examined the quotes.", "We plotted the time series."):
            with self.subTest(words=words):
                row = step(what=words, result_seen=False, rows_through=None)
                ctx = context([row])
                finding, = looks(ctx)
                data = finding["evidence"]
                self.assertEqual(data["without_a_date"][0]["what"], words)
                self.assertEqual((data["number_of_reports"], data["latest_reported_day"]), (0, None))
                self.assertIn("last data date", finding["statement"])
                self.assertEqual(blockers(ctx), [])
                self.assertEqual(checks.including_log(ctx, 1), 1)
                self.assertEqual(looks(context([dict(row, rows_through=CUT)])), [])

    def test_metadata_negations_and_hypothetical_work_are_not_evidence_of_viewing(self):
        for words in ("Read column names", "Counted the rows", "Viewed market data schema only.",
                      "I reviewed the data dictionary.", "Checked the row count.", "Read only the headers.",
                      "Inspected market data column names.", "I read the schema for the market data.",
                      "Checked data availability.", "Read notes about the prices.", "Reviewed the row counts.",
                      "Never viewed observations.", "No prices were viewed.", "I did not read any rows.",
                      "We will read the data.", "I plan to read the values.", "Have you viewed market data?",
                      "Read column names without viewing data.", "Examined synthetic rows only.", "Metadata only."):
            with self.subTest(words=words):
                self.assertEqual(looks(context([step(what=words, result_seen=False, rows_through=None)])), [])

    def test_a_redacted_report_can_retain_its_unknown_extent_without_revealing_words(self):
        related = step(what="Another study", result_seen=False, rows_through=None, source="related_log", observed=True)
        finding, = looks(context([], other_looks=[related]))
        item, = finding["evidence"]["without_a_date"]
        self.assertEqual(item["what"], "Another study")
        self.assertNotIn("result_seen", item)
        self.assertNotIn("observed", item)


class CorrectionsInWords(unittest.TestCase):
    def test_prior_reports_keep_exposure_and_attempt_findings_without_summing_restatements(self):
        late, tries = "We looked at all rows of this file through 2024.", "We tried 15 versions of our strategy."
        latest = "Training columns only."
        for data in (dict(history_texts=[late, tries, latest], texts=[latest]), dict(texts=[late, tries])):
            with self.subTest(data=data):
                ctx = context([], **data)
                finding, = blockers(ctx)
                self.assertEqual(finding["evidence"]["told"], 15)
                self.assertEqual(looks(ctx)[0]["evidence"]["told"][0]["sentence"], late)
                self.assertEqual(checks.including_log(ctx, 1), 1)

    def test_old_promises_keep_their_original_scope(self):
        latest = "Training columns only."
        ctx = context([], texts=[latest], history_texts=[latest, "I will place the orders for you."])
        self.assertEqual(blockers(ctx), [])
        self.assertEqual(looks(ctx), [])
        self.assertEqual(list(checks._false_capability(ORDER, [], {}, ctx)), [])

    def test_malformed_cumulative_disclosure_is_not_an_empty_history(self):
        for bad in (None, "Not a list", [None], [["Nested list"]]):
            ctx = context([], texts=[], history_texts=bad)
            with self.subTest(value=bad):
                with self.assertRaises(checks.Unreadable):
                    blockers(ctx)
                with self.assertRaises(checks.Unreadable):
                    looks(ctx)


if __name__ == "__main__":
    unittest.main()

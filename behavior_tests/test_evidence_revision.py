"""Paired public reads after an update, using only the generated market in readiness_support."""
from contextlib import closing
import json
import sqlite3
import unittest
from unittest.mock import patch

import readiness_support
from kit import checks, engine, interpretations, outcomes, validation
from kit.store import Journal, encode


class Reading(readiness_support.Road):
    def update(self, command, args=()):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            return db.execute(command, args).fetchall()

    def change_number(self, which):
        for name, in self.update("SELECT name FROM sqlite_master WHERE type='trigger'"):
            self.update(f'DROP TRIGGER "{name}"')
        self.update("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.9') WHERE id=?", (which,))

    def test_direct_training_reads_do_not_repeat_an_altered_number(self):
        self.opened()
        rid = self.at.training
        original = engine.operate(self.state, "show", run=rid)
        self.assertIn("mean_excess_change", original["output"])
        self.change_number(rid)
        import server
        with patch.object(server, "state_dir", return_value=self.state):
            for answer in [engine.operate(self.state, "show", run=rid), server.jarvis_get_run(rid)]:
                self.assertNotIn("mean_excess_change", answer["output"])
                self.assertNotIn("9.9", json.dumps(answer["output"]))
                self.assertIn("cannot be verified", answer["shows"])
        self.assertEqual(self.update("SELECT json_extract(output,'$.mean_excess_change') FROM runs WHERE id=?", (rid,)), [("9.9",)])

    def test_a_status_change_cannot_expose_training_or_count_a_holdout_as_success(self):
        import server
        from kit import attempts
        held = self.opened()
        for rid in (held, self.at.training):
            self.change_number(rid)
            for status in ("failed", "running"):
                self.update("UPDATE runs SET status=? WHERE id=?", (status, rid))
                with patch.object(server, "state_dir", return_value=self.state):
                    for view in (engine.operate(self.state, "show", run=rid), server.jarvis_get_run(rid)):
                        self.assertEqual(view["evidence_status"], "unverifiable")
                        self.assertNotIn("9.9", json.dumps(view["output"]))
                        self.assertNotIn("grade", view)
                if rid == held:
                    counts = attempts.assess(self.state, run_id=self.at.training)["history"]["other_holdouts"]
                    self.assertEqual((counts["evaluated"], counts["unverifiable"]), (0, 1))
                    current = attempts.assess(self.state, run_id=held)
                    self.assertEqual(current["diagnostics"]["mean_excess_change"]["status"], "insufficient")
                    self.assertEqual(current["diagnostics"]["holdout_sample"]["status"], "insufficient")

    def test_unreadable_journal_invalidates_a_saved_briefing_and_stops_investigation(self):
        from kit.store import Unreadable
        from daily import service
        held = self.opened()
        self.conclude(held, "promising")
        brief = service.daily(self.state, operation_id="initial")
        self.assertEqual(brief["items"][0]["research_status"], "promising")
        path = self.state / "journal.sqlite3"
        kept = path.read_bytes()
        try:
            path.write_bytes(b"Damaged journal" * 500)
            item = service.daily(self.state, operation_id="initial")["items"][0]
            self.assertEqual((item["research_status"], item["latest_outcome"]["evidence_status"]),
                             ("inconclusive", "missing"))
            self.assertIn("cannot be read", item["latest_outcome"]["shows"])
            with self.assertRaisesRegex(Unreadable, "intact records"):
                service.investigate(self.state, position=1, briefing_id=brief["briefing_id"])
        finally:
            path.write_bytes(kept)
        self.assertEqual(service.daily(self.state, operation_id="initial")["items"][0]["research_status"], "promising")

    def test_invalid_json_preserves_the_attempt_and_the_independent_confirmation(self):
        from daily import service
        from kit import attempts
        held = self.opened()
        self.later()
        later = self.confirm()["run_id"]
        self.conclude(held, "promising")
        self.conclude(later)
        brief = service.daily(self.state, operation_id="initial")["briefing_id"]
        self.change_number(held)
        self.update("UPDATE runs SET output='{' WHERE id=?", (held,))
        history = attempts.assess(self.state, run_id=self.at.training)["history"]
        counts = history["other_holdouts"]
        self.assertEqual((counts["evaluated"], counts["unverifiable"], history["raw_attempts"]), (1, 1, 3))
        self.assertEqual(interpretations.recall(self.state, run_id=held)["findings"][0]["evidence_status"], "unreadable")
        self.assertEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["evidence_status"], "verified")
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        saved = service.investigate(self.state, position=1, briefing_id=brief)["presented"]
        new = service.daily(self.state, operation_id="next")["items"][0]
        for item in (saved, new):
            self.assertEqual(item["latest_outcome"]["evidence_status"], "verified")
            self.assertEqual(item["research_status"], "validated")

    def test_lost_completed_holdout_is_no_longer_a_known_basis_for_validation(self):
        from daily import service
        from kit import attempts
        held = self.opened()
        self.later()
        later = self.confirm()["run_id"]
        self.conclude(held, "promising")
        self.conclude(later)
        brief = service.daily(self.state, operation_id="original")
        self.assertEqual(brief["items"][0]["research_status"], "validated")
        for name, in self.update("SELECT name FROM sqlite_master WHERE type='trigger'"):
            self.update(f'DROP TRIGGER "{name}"')
        for changed in ("failed", "running"):
            self.update("UPDATE runs SET status=? WHERE id=?", (changed, held))
            self.assertNotIn("answer", validation.shown(self.state, later))
            self.assertEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["conclusion"], "inconclusive")
        self.update("UPDATE runs SET status='ok' WHERE id=?", (held,))
        self.assertEqual(validation.shown(self.state, later)["grade"], "confirmed")
        self.assertEqual(interpretations.recall(self.state, run_id=later)["findings"][0]["conclusion"], "validated")
        self.update("DELETE FROM runs WHERE id=?", (held,))
        family = attempts.assess(self.state, run_id=later)["history"]
        self.assertEqual(family["raw_attempts"], 3)
        self.assertEqual(family["other_holdouts"]["unverifiable"], 1)
        self.assertEqual(family["other_holdouts"]["gave_no_result"], 0)
        finding = interpretations.recall(self.state, run_id=later)["findings"][0]
        self.assertEqual(finding["evidence_status"], "verified")
        self.assertEqual(finding["interpretation_history"][-1]["conclusion"], "validated")
        self.assertEqual(finding["conclusion"], "inconclusive")
        self.assertNotIn("answer", validation.shown(self.state, later))
        for operation in ("original", "now"):
            self.assertEqual(service.daily(self.state, operation_id=operation)["items"][0]["research_status"], "inconclusive")

    def test_withdrawal_preserves_the_attempt_and_restores_only_after_lift(self):
        from kit import attempts, standing
        held = self.opened()
        def count():
            return attempts.assess(self.state, run_id=self.at.training)["history"]
        original = count()
        item = standing.withdraw(self.state, "run", held, reason="Input under review", by="Analyst One", caused_by="Analyst Two")
        current = count()
        self.assertEqual(original["raw_attempts"], current["raw_attempts"])
        self.assertEqual(current["historical_other_holdouts"], original["other_holdouts"])
        self.assertEqual(current["other_holdouts"]["set_aside"], 1)
        self.assertEqual(current["other_holdouts"]["evaluated"], 0)
        self.assertEqual(attempts.assess(self.state, run_id=held)["diagnostics"]["mean_excess_change"]["status"], "insufficient")
        standing.lift(self.state, item["item"]["item_id"], by="Lea Brandt", reason="Original inputs confirmed.")
        self.assertEqual(original["other_holdouts"], count()["other_holdouts"])

    def test_changed_number_with_no_cache_or_primary_receipt_remains_an_attempt(self):
        rid = self.opened()
        self.change_number(rid)
        for table in ("outcome_receipts", "outcome_index", "method_archive_links"):
            self.update(f"DELETE FROM {table} WHERE run_id=?", (rid,))
        db = Journal.reader(self.state)
        try:
            self.assertIsNotNone(outcomes.refused(db, db.get(rid)))
        finally:
            db.db.close()
        self.assertNotIn("answer", validation.shown(self.state, rid))

    def test_confirmation_can_survive_a_missing_derived_index(self):
        self.opened()
        self.later()
        rid = self.confirm()["run_id"]
        before = validation.shown(self.state, rid)
        self.assertEqual(before["grade"], "confirmed")
        self.update("DELETE FROM outcome_index WHERE run_id IN (?,?)", (rid, self.at.training))
        self.assertEqual(validation.shown(self.state, rid), before)
        self.assertFalse(self.update("SELECT 1 FROM outcome_index WHERE run_id=?", (rid,)))
        self.change_number(self.at.training)
        self.assertNotIn("answer", validation.shown(self.state, rid))

    def test_a_new_receipt_must_still_exist_after_recall_warms_the_cache(self):
        rid = self.trained()
        first, = outcomes.findings(self.state, run_id=rid)
        self.assertEqual(first["evidence_status"], "verified")
        self.assertNotIn("_receipt_check", first)
        shared = self.root / "shared.sqlite3"
        away = self.root / "unplugged.sqlite3"
        shared.rename(away)
        now, = outcomes.findings(self.state, run_id=rid)
        self.assertEqual(now["evidence_status"], "unverifiable")
        self.assertIsNone(now["result"])
        self.assertIn("withheld", self.op("show", run=rid)["output"])
        self.assertFalse(shared.exists())
        away.rename(shared)
        restored, = outcomes.findings(self.state, run_id=rid)
        self.assertEqual(restored, first)

    def test_a_changed_external_receipt_is_seen_even_when_the_journal_did_not_change(self):
        rid = self.trained()
        first, = outcomes.findings(self.state, run_id=rid)
        self.assertEqual(first["evidence_status"], "verified")
        with closing(sqlite3.connect(self.root / "shared.sqlite3")) as db, db:
            db.execute("DROP TRIGGER study_receipts_update")
            db.execute("UPDATE study_receipts SET source=?", ("9"*64,))
        now, = outcomes.findings(self.state, run_id=rid)
        self.assertNotEqual(now["evidence_status"], "verified")
        self.assertIsNone(now["result"])
        self.assertIn("withheld", self.op("show", run=rid)["output"])

    def test_another_receipt_is_not_a_replacement_for_the_first_agreement(self):
        rid = self.opened()
        self.change_number(rid)
        db = Journal.reader(self.state)
        try:
            new = outcomes._sources(db, db.get(rid))[1]
        finally:
            db.db.close()
        self.update("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (new, rid))
        self.update("DELETE FROM outcome_index WHERE run_id=?", (rid,))
        self.assertNotIn("answer", validation.shown(self.state, rid))


class Ledger(unittest.TestCase):
    def test_method_caveats_are_preserved_separately_in_structured_output(self):
        import run
        original = {"limitations": ["invented gain"], "what": "confirmed miracle", "interval_95": [100, 200],
                    "interpretation": "made up benefit"}
        view = checks.set_aside(original)
        rendered = run.markdown(view)
        self.assertIn("Not checked by Jarvis", rendered)
        for word in ("invented gain", "confirmed miracle", "made up benefit"):
            self.assertNotIn(word, rendered)
            self.assertNotIn(word, str(view["limitations"]))
        self.assertEqual(view["not_checked"]["limitations"], original["limitations"])
        self.assertEqual(view["not_checked"]["interval_95"], original["interval_95"])
        self.assertIn(checks.BY_METHOD_ALONE, view["not_checked"]["what"])

    def test_omitted_contract_has_a_charged_and_an_unexplained_free_period(self):
        order = {"approved": {"analysis_method": {"module": "outside"}}, "analysis_method": {"module": "outside"}}
        for name in ("cost", "charge"):
            book = [{"weights": {"A": 1}, "gross": 7, "net": 4, name: 3},
                    {"weights": {"A": 1}, "gross": -1, "net": -1, name: 0}]
            shown = {"book": {"mean": 1.5}, "periods": {"book": book}, "mean_excess_change": "1.5"}
            self.assertIs(checks.stored_costs_agree(order, [], shown), False)
            book[-1].update({"net": -6, name: 5})
            shown.update(book={"mean": -1}, mean_excess_change="-1")
            self.assertIsNone(checks.stored_costs_agree(order, [], shown))

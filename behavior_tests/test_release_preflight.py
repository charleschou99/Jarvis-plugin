"""Release checks on temporary synthetic journals. No external data source."""
import os
from contextlib import ExitStack, closing, contextmanager
from datetime import date, timedelta
from unittest.mock import patch

from evidence_support import agree, decided
from holdout_fixtures import CUTOFF, Desk, known
from kit import attempts, datasets, engine, exposure, gate, history, monitoring, readiness, specification
from kit.store import Journal, encode
from readiness_support import LOG, study_of
import test_readiness as fixture


class ReleasePreflight(fixture.Gate):
    def frozen(self, claim="confirm", *, prior=0):
        self.prepared(plan={"claim": claim, "attempts_elsewhere": {"count": prior, "note": "Notebook."}})
        self.op("freeze-training", run=self.at.training, **decided(self.check()))
        self.later()

    def disclose(self, run, **changes):
        # Simulate a report recovered after an old decision. Today's writer
        # does not have to create this state for its reader to encounter it.
        entry = {**LOG[0], "what": "Read prices", "rows_through": "2015-01-05", **changes}
        report = dict(log=[entry], texts=None, cost_basis=None, nothing_to_add=False, person=None)
        self.journal("INSERT INTO events(run_id, kind, at, details) VALUES (?,?,?,?)",
                     (run, readiness.EARLIER, "2017-01-02T09:30:00Z", encode(report)))

    @contextmanager
    def no_requests(self):
        with ExitStack() as stack:
            sentinels = []
            for owner, names in ((gate, ("rows", "release_holdout", "release_freeze")),
                                 (monitoring, ("_source",)), (exposure, ("update_lineage",)),
                                 (datasets, ("_snapshot", "_open_rows", "_partition_rows", "partition_rows")),
                                 (readiness, ("_about_held_rows",))):
                for name in names:
                    sentinels.append(stack.enter_context(patch.object(owner, name, side_effect=AssertionError(name))))
            yield
            for sentinel in sentinels:
                sentinel.assert_not_called()

    def refused_before_access(self, *expected):
        with self.no_requests():
            db = Journal.reader(self.state)
            with closing(db.db), self.assertRaises(ValueError) as denied:
                readiness.require_opened(db, datasets.frozen_training(db, "one"))
            if expected:
                self.assertIsInstance(denied.exception, readiness.Refused)
                self.assertTrue(set(expected) <= {item["code"] for item in denied.exception.findings})
            with self.assertRaises(ValueError):
                engine.operate(self.state, "freeze-training", run=self.at.training)
            later = readiness.confirmation(self.state, self.at.order, "later")
            self.assertFalse(later["ready"])
            self.assertTrue(set(expected) <= set(self.codes(later)), later["blockers"])
            for part, name in (("holdout", "one"), ("confirmation", "later")):
                checked = monitoring.preflight(self.state, self.at.order, [name], part)
                self.assertFalse(checked["may_start"])
                self.assertEqual(checked["checks"]["source_file"]["status"], "not checked")
                try:
                    result = engine.operate(self.state, "study", parent=self.at.order, dataset_id=name, partition=part)
                except ValueError as error:
                    # A damaged prior attempt can stop the new transaction
                    # before it is possible to register a failed study.
                    self.assertEqual(getattr(error, "code", None), "record_unreadable")
                    continue
                self.assertEqual(result["status"], "failed")
                self.assertNotEqual(result["output"]["type"], "AssertionError")
        self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opened'"), [(0,)])
        return later

    def test_old_estimate_and_confirm_both_recheck_disclosures(self):
        for claim in ("estimate", "confirm"):
            with self.subTest(claim=claim):
                self.setUp()
                self.frozen(claim)
                self.disclose(self.at.training, variants_tried=4, kept_best=False)
                self.refused_before_access("unreported_attempts", "earlier_look")

    def test_a_dispute_stops_the_initial_freeze_before_permission_or_migration(self):
        self.prepared()
        self.disclose(self.at.training)
        with self.no_requests(), self.assertRaises(readiness.Refused) as denied:
            engine.operate(self.state, "freeze-training", run=self.at.training)
        self.assertIn("earlier_look", {item["code"] for item in denied.exception.findings})

    def test_initial_review_blockers_precede_source_checks(self):
        self.trained()
        self.told()
        for code in ("independent_calculation_missing", "independent_calculation_disagrees", "objection_open"):
            with self.subTest(reason=code):
                if code == "independent_calculation_disagrees":
                    self.disagree()
                elif code == "objection_open":
                    self.object(("timing", "The times are disputed.", None))
                with patch.object(monitoring, "_source", side_effect=AssertionError("source")):
                    self.assertIn(code, self.codes(self.check()))
                with self.no_requests(), self.assertRaises(readiness.Refused) as denied:
                    engine.operate(self.state, "freeze-training", run=self.at.training)
                self.assertIn(code, {item["code"] for item in denied.exception.findings})

    def check_without_source(self):
        # The public screen verifies access to the existing training record.
        with self.no_requests(), patch.object(gate, "rows") as permission:
            found = self.check()
            permission.assert_called_once_with("one")
            return found

    def test_opening_requires_its_saved_history_anchor_before_recommending_a_run(self):
        self.prepared()
        anchor = history.anchor(self.root / "shared.sqlite3")["history_anchor"]
        with patch.dict(os.environ, {history.ANCHOR: anchor}):
            self.op("freeze-training", run=self.at.training, **decided(self.check()))
        found = self.check_without_source()
        self.assertIn("anchor_missing", self.codes(found))
        self.assertIn("history anchor", found["screen"])
        self.assertIn("cannot be run", found["next_action"])
        self.assertNotIn("Run the study", found["next_action"])
        with patch.dict(os.environ, {history.ANCHOR: anchor}):
            restored = self.check_without_source()
            self.assertEqual(restored["blockers"], [])
            self.assertIn("Run the study once", restored["next_action"])

    def test_registration_and_calculation_blockers_are_reported_together_before_access(self):
        _, rows, _ = study_of("event")
        self.register("one", rows, asset_class="equities")
        self.trained(plan={"dataset": {"dataset_id": "one", "asset_class": "equities", "sha256": self.entries["one"]["sha256"]}})
        self.told()
        self.register("one", rows, asset_class="listed-options")
        expected = {"dataset_mismatch", "independent_calculation_missing"}
        self.assertTrue(expected <= set(self.codes(self.check_without_source())))
        # The command also checks the approved scope before reaching readiness.
        with self.no_requests(), self.assertRaises(ValueError) as denied:
            engine.operate(self.state, "freeze-training", run=self.at.training)
        self.assertEqual(denied.exception.code, "dataset_mismatch")

    def test_an_old_opening_rechecks_disagreements_and_objections_under_both_claims(self):
        for claim in ("confirm", "estimate"):
            with self.subTest(claim=claim):
                self.setUp()
                self.frozen(claim)
                self.disagree()
                self.object(("timing", "The times are disputed.", None))
                self.refused_before_access("independent_calculation_disagrees", "objection_open")

    def test_a_missing_calculation_stops_reuse_only_for_a_claim_to_confirm(self):
        for claim in ("confirm", "estimate"):
            with self.subTest(claim=claim):
                self.setUp()
                self.frozen(claim)
                self.journal("DELETE FROM events WHERE kind='blind_comparison'")
                if claim == "confirm":
                    self.refused_before_access("independent_calculation_missing")
                else:
                    self.assertTrue(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])

    def test_training_findings_stop_both_first_and_previously_approved_access(self):
        brief, rows, _ = study_of("event")
        spec = brief["specification"]
        wrong_time = {**spec, "timestamps": {"kind": "session_date", "column": "decision_date", "meaning": "announcement"}}
        for code, options in (
                ("training_against_claim", {"rows": [{**r, "return_after": str(float(r["return_after"]) - 2)} for r in rows]}),
                ("too_little_data", {"plan": {"expected_effect": "0.15"}}),
                ("future_data", {"rows": [{**r, "available_at": r["date"]} if r["date"] <= "2013-12-31" else r for r in rows],
                                 "specification": wrong_time}),
                ("tolerance_too_wide", {"specification": {**spec, "tolerance": {"kind": "absolute", "per_event": "1000", "total": "1000"}}})):
            with self.subTest(issue=code):
                self.setUp()
                with patch.object(specification, "too_wide", return_value=None):
                    self.prepared(**options)
                with patch.object(monitoring, "_source", side_effect=AssertionError("source")):
                    self.assertIn(code, self.codes(self.check()))
                with self.no_requests(), self.assertRaises(readiness.Refused) as denied:
                    engine.operate(self.state, "freeze-training", run=self.at.training)
                self.assertIn(code, {item["code"] for item in denied.exception.findings})
                # Model an older opening that did not apply this one check.
                review = readiness._training_review
                with patch.object(readiness, "_training_review", side_effect=lambda *a, **k: [
                        item for item in review(*a, **k) if item["code"] != code]):
                    self.op("freeze-training", run=self.at.training, **decided(self.check()))
                self.later()
                self.refused_before_access(code)

    def test_low_power_and_negative_effect_do_not_prevent_an_estimate(self):
        rows = [{**r, "return_after": str(float(r["return_after"]) - 2)} for r in study_of("event")[1]]
        self.prepared(rows=rows, plan={"claim": "estimate", "expected_effect": "0.15"})
        found = self.check()
        self.assertIn("too_little_data", self.codes(found, "warnings"))
        self.op("freeze-training", run=self.at.training, **decided(found))
        self.assertTrue(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])

    def test_an_accepted_ambiguous_trading_cost_remains_a_warning_on_reuse(self):
        rows = [{**r, "exit_date": (date.fromisoformat(r["exit_date"]) - timedelta(days=1)).isoformat(),
                 "trade_cost": "0.004"} for r in study_of("portfolio")[1]]
        self.trained("portfolio", rows=rows)
        self.told(cost_basis="40 basis points for each unit traded.")
        agree(self.state, self.at.training)
        found = self.check()
        self.assertIn("training_against_claim", self.codes(found, "warnings"))
        self.op("freeze-training", run=self.at.training, **decided(found))
        self.assertTrue(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])

    def test_accepted_gaps_and_unrelated_warnings_do_not_become_attempt_blockers(self):
        missing = {"kind": "missing_entries", "count": 1}
        known = {"on_record": 1, "counted": False, "gaps": [missing, {"kind": "model_calls_not_read", "count": 1}],
                 "statement": "Unrelated model metadata is missing."}
        protocol = {"accepted_gaps": [dict(missing, reason="An old entry is accounted for.")]}
        warning, = readiness._about_attempts(known, (), "confirm", protocol=protocol)
        self.assertEqual((warning["code"], warning["severity"]), ("history_incomplete", "warning"))
        self.assertEqual(list(readiness._about_attempts(known, (), "estimate", protocol=protocol)), [])
        self.assertEqual(next(readiness._about_attempts(known, (), "estimate"))["severity"], "blocker")

    def test_live_register_counts_the_current_study_once_under_either_claim(self):
        for claim in ("estimate", "confirm"):
            with self.subTest(claim=claim):
                self.setUp()
                self.frozen(claim)
                self.op("study", parent=self.at.order, dataset_id="one")
                self.assertEqual(attempts.known(self.state, self.at.training)["on_record"], 1)
                self.assertTrue(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])
                attempts.declare(self.state, self.at.draft["output"]["profile_id"], 1, "Fixture", "Earlier run.")
                later = self.refused_before_access("unreported_attempts")
                issue, = [x for x in later["blockers"] if x["code"] == "unreported_attempts"]
                self.assertEqual(issue["evidence"]["shown"], {"register": 1, "log": 0})

    def test_a_report_and_a_live_entry_can_be_the_same_work(self):
        self.frozen("estimate", prior=1)
        self.disclose(self.at.training, rows_through="2013-03-01", variants_tried=1, kept_best=False)
        attempts.declare(self.state, self.at.draft["output"]["profile_id"], 1, "Fixture", "Notebook.")
        self.assertTrue(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])
        self.op("study", parent=self.at.order, dataset_id="one", partition="holdout")

    def test_declaration_on_an_unrelated_idea_does_not_stop_a_new_study(self):
        self.frozen()
        original = self.at
        self.approved("portfolio", name="independent")
        attempts.declare(self.state, self.at.draft["output"]["profile_id"], 3, "Fixture", "Other notebook.")
        self.at = original
        self.assertEqual(attempts.not_judged(self.state, self.at.training, dataset_id="later"), [])
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "later")["ready"])

    def test_missing_attempt_entry_stops_use_even_when_the_count_is_unchanged(self):
        self.frozen("estimate")
        self.journal("UPDATE sqlite_sequence SET seq=seq+1 WHERE name='attempt_events'")
        self.assertEqual(attempts.known(self.state, self.at.training)["on_record"], 1)
        self.refused_before_access("history_incomplete")

    def test_an_unknown_external_count_cannot_be_covered_by_an_assumed_one(self):
        self.frozen("estimate", prior=1)
        attempts.declare(self.state, self.at.draft["output"]["profile_id"], None, "Fixture", "Count missing.")
        self.refused_before_access("history_incomplete")

    def test_a_damaged_attempt_keeps_an_older_estimate_sealed(self):
        self.frozen("estimate", prior=1)
        retry = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        self.journal("DROP TRIGGER attempts_no_update")
        self.journal("UPDATE attempts SET record='{bad' WHERE id=?", (retry,))
        with self.no_requests():
            db = Journal.reader(self.state)
            with closing(db.db), self.assertRaises(readiness.Refused) as denied:
                readiness.require_opened(db, datasets.frozen_training(db, "one"))
            self.assertIn("attempts_unknown", {item["code"] for item in denied.exception.findings})
        self.assertIn("history_incomplete", self.codes(self.refused_before_access()))

    def test_an_altered_receipt_cannot_request_permission_for_a_snapshot(self):
        self.frozen()
        self.journal("UPDATE dataset_freezes SET receipt=json_set(receipt,'$.training_partitions.observations','wrong')")
        self.assertIn("record_unreadable", self.codes(self.refused_before_access()))

    def test_a_freeze_under_an_extra_dataset_id_is_not_the_exact_freeze(self):
        self.frozen()
        self.journal("INSERT INTO dataset_freezes SELECT 'extra',receipt FROM dataset_freezes WHERE dataset_id='one'")
        self.assertIn("record_unreadable", self.codes(self.refused_before_access()))

    def test_each_training_run_on_one_order_keeps_its_own_freeze(self):
        desk = Desk(self.state)
        order = desk.order(typed=CUTOFF, claim="estimate", tried=1)
        studies = {}
        for name in ("first", "second"):
            self.register(name, known(name))
            desk.split(name)
            study = desk.study(order, name)
            desk.freeze(study)
            studies[name] = study["run_id"]
        with self.no_requests():
            self.assertFalse(monitoring.preflight(self.state, order, list(studies), "holdout")["may_start"])
        for name, run in studies.items():
            self.assertTrue(monitoring.preflight(self.state, order, [name], "holdout")["may_start"])
            self.assertEqual(desk.study(order, name, "holdout")["output"]["training_run_id"], run)
        self.journal("UPDATE dataset_freezes SET receipt=json_set(receipt,'$.training_run_id',?) WHERE dataset_id='second'",
                     (studies["first"],))
        with self.no_requests():
            self.assertFalse(monitoring.preflight(self.state, order, ["second"], "holdout")["may_start"])
            with self.assertRaises(ValueError):
                engine.operate(self.state, "freeze-training", run=studies["second"])

    def test_a_selected_freeze_requires_all_of_its_input_receipts(self):
        from test_sealed_holdout import ledger
        desk = Desk(self.state)
        order = desk.order(pnl_currency="USD")
        rows = known()
        days = [row["date"] for row in rows]
        self.register("events", rows)
        self.register("ledger", ledger(days, "12.5"), kind="ledger")
        self.register("marks", [{"date": day, "net_pnl": "12.5"} for day in days], kind="marks")
        names = ["events", "ledger", "marks"]
        for name in names:
            desk.split(name)
        inputs = {"ledger_dataset_id": "ledger", "marks_dataset_id": "marks"}
        study = desk.study(order, "events", **inputs)
        desk.freeze(study)
        self.assertTrue(monitoring.preflight(self.state, order, names, "holdout")["may_start"])
        with self.no_requests():
            self.assertFalse(monitoring.preflight(self.state, order, names[:2], "holdout")["may_start"])
            self.journal("DELETE FROM dataset_freezes WHERE dataset_id='marks'")
            db = Journal.reader(self.state)
            with closing(db.db), self.assertRaises(ValueError) as rejected:
                readiness.require_opened(db, datasets.frozen_training(db, "events"))
            self.assertEqual(rejected.exception.code, "record_unreadable")
            self.assertFalse(monitoring.preflight(self.state, order, names, "holdout")["may_start"])
            result = engine.operate(self.state, "study", parent=order, dataset_id="events", partition="holdout", **inputs)
            self.assertEqual(result["output"]["code"], "not_frozen")

    def test_decision_identifies_the_person_time_and_approved_design(self):
        self.frozen()
        details, at = self.journal("SELECT details,at FROM events WHERE kind='holdout_opening'")[0]
        for field, value in (("person", "  "), ("at", "not a date"), ("at", "2010-01-01T00:00:00Z"),
                             ("claim", "estimate"), ("design_sha256", "f" * 64), ("brief_sha256", "0" * 64),
                             ("approved_at", "2013-01-01T00:00:00Z")):
            with self.subTest(field=field, value=value):
                if field == "at":
                    self.journal("UPDATE events SET details=?, at=? WHERE kind='holdout_opening'", (details, value))
                else:
                    self.journal("UPDATE events SET details=json_set(?,?,?),at=? WHERE kind='holdout_opening'",
                                 (details, "$." + field, value, at))
                self.assertIn("record_unreadable", self.codes(self.refused_before_access()))
        self.journal("UPDATE events SET details=?, at=? WHERE kind='holdout_opening'", (details, at))
        self.assertTrue(monitoring.preflight(self.state, self.at.order, ["one"], "holdout")["may_start"])

    def test_prospective_source_use_survives_a_lost_split_and_either_missing_provenance_copy(self):
        self.frozen()
        original = self.at
        other = self.prepared("portfolio", name="other")
        self.at = original
        self.assertTrue(readiness.confirmation(self.state, self.at.order, "later")["ready"])
        for field, name in (("output", "copy"), ("input", "copy"), ("output", "later")):
            with self.subTest(field=field, name=name):
                source = encode({"input_provenance": {"observations": {"dataset_id": name, "sha256": self.entries["later"]["sha256"]}}})
                self.journal("UPDATE runs SET input=?,output=? WHERE id=?", (source if field == "input" else "{}",
                                                                            source if field == "output" else "{}", other))
                with self.no_requests():
                    self.assertIn("holdout_used", self.codes(readiness.confirmation(self.state, self.at.order, "later")))
                    self.assertFalse(monitoring.preflight(self.state, self.at.order, ["later"], "confirmation")["may_start"])

    def test_a_changed_training_result_stops_before_hashing(self):
        self.frozen()
        self.journal("UPDATE runs SET output=json_set(output,'$.n',5) WHERE id=?", (self.at.training,))
        self.assertIn("training_changed", self.codes(self.refused_before_access()))

    def test_removed_training_row_invalidates_an_otherwise_matching_opening(self):
        self.frozen("estimate")
        self.journal("UPDATE runs SET input=json_remove(input,'$.rows[0]') WHERE id=?", (self.at.training,))
        self.assertIn("training_changed", self.codes(self.refused_before_access()))

    def test_altered_held_partition_id_stops_before_release(self):
        self.frozen()
        self.journal("UPDATE dataset_splits SET record=json_set(record,'$.partitions.holdout.partition_id','wrong') "
                     "WHERE dataset_id='one'")
        self.assertIn("training_changed", self.codes(self.refused_before_access()))

    def alias_disclosure(self):
        self.prepared()
        self.register("other", self.at.rows, asset_class="equities")
        self.op("split-dataset", dataset_id="other", training_through="2013-12-31", date_column="date")
        other = self.op("study", parent=self.at.order, dataset_id="other")["run_id"]
        self.op("freeze-training", run=self.at.training, **decided(self.check()))
        self.later()
        self.journal("UPDATE runs SET input=json_remove(input, '$.profile_snapshot') WHERE id=?", (other,))
        self.disclose(other)
        return other

    def test_input_provenance_links_an_alias_even_if_its_output_and_split_are_lost(self):
        other = self.alias_disclosure()
        self.journal("UPDATE runs SET output='{}' WHERE id=?", (other,))
        self.refused_before_access("earlier_look")
        self.journal("DROP TABLE dataset_lineage")
        self.journal("UPDATE dataset_splits SET record=json_set(record,'$.source.kind',NULL) WHERE dataset_id='other'")
        self.refused_before_access("earlier_look")
        self.journal("DELETE FROM dataset_splits WHERE dataset_id='other'")
        self.refused_before_access("earlier_look")

    def test_alias_disclosure_survives_partial_and_missing_indexes(self):
        self.alias_disclosure()
        for mode in ("full", "partial", "absent"):
            with self.subTest(mode=mode):
                if mode == "partial":
                    self.journal("DELETE FROM dataset_lineage WHERE dataset_id='other'")
                elif mode == "absent":
                    self.journal("DROP TABLE dataset_lineage")
                self.refused_before_access("earlier_look")

    def test_the_same_withheld_partition_is_related_even_with_different_training_files(self):
        self.alias_disclosure()
        self.journal("UPDATE dataset_splits SET record=json_set(record,'$.source.sha256',?) WHERE dataset_id='other'", ("a"*64,))
        self.journal("DELETE FROM dataset_lineage WHERE dataset_id='one'")
        self.refused_before_access("earlier_look")

    def test_unresolved_prior_use_cannot_be_cleared_by_a_different_file_hash(self):
        other = self.alias_disclosure()
        self.journal("UPDATE dataset_splits SET record=json_set(record,'$.source.sha256',?,'$.partitions.holdout.sha256',?) "
                     "WHERE dataset_id='other'", ("a"*64, "b"*64))
        self.journal("UPDATE runs SET input=json_set(input,'$.input_provenance.observations.sha256',?), "
                     "output=json_set(output,'$.input_provenance.observations.sha256',?) WHERE id=?", ("a"*64, "a"*64, other))
        self.journal("UPDATE dataset_lineage SET data='bytes',record=json_remove(record,'$.rows') WHERE dataset_id='other'")
        self.refused_before_access("history_incomplete")
        self.journal("UPDATE dataset_lineage SET record=json_set(record,'$.rows',NULL),keys=X'' WHERE dataset_id='other'")
        self.refused_before_access("history_incomplete")
        self.journal("DELETE FROM dataset_lineage WHERE dataset_id='other'")
        self.refused_before_access("history_incomplete")

    def test_clean_inputs_reach_the_source_only_after_eligibility(self):
        self.frozen()
        for part, name in (("holdout", "one"), ("confirmation", "later")):
            with self.subTest(part=part), patch.object(monitoring, "_source", wraps=monitoring._source) as inspect:
                self.assertTrue(monitoring.preflight(self.state, self.at.order, [name], part)["may_start"])
                inspect.assert_called_once()
        with patch.object(datasets, "_snapshot", side_effect=FileNotFoundError) as inspect:
            self.assertEqual(self.codes(readiness.confirmation(self.state, self.at.order, "later")), ["dataset_unavailable"])
            inspect.assert_called_once()

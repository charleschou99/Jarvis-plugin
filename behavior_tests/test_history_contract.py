"""Synthetic history contract. No study, registration, decision, or held rows.

Exercise actual counting, log reconciliation, fixed checks, grade ceilings and
rendering. Supply the unrelated verification, catalogue and review inputs.
"""
import sqlite3
import unittest
from unittest.mock import patch

import checks_support as support
from kit import approval, attempts, checks, grades, readiness
from kit.store import digest, encode


APPROVED = "2021-02-03T11:23:00Z"
STARTED = "2021-02-03T11:36:00Z"
OCCURRED = "2021-02-03T12:00:00Z"
FILED = "2021-02-03T13:00:00Z"
LATE = "2020-01-02"
CUT = support.CUTOFF
RULE = {"kind": "chronological", "date_column": "date", "training_through": CUT}
SPLIT = {"rule": RULE, "partitions": {"holdout": {"row_count": 360}}}


def step(**changes):
    return {"at": OCCURRED, "what": "Diagnostic", "design": "v1",
            "result_seen": True, "rows_through": CUT, **changes}


def grid(key, n=1, **changes):
    return step(step_id=key, variants_tried=n, kept_best=False, **changes)


def history(briefs, outside):
    """Supply completed records to the real History methods without opening a journal."""
    h = attempts.History.__new__(attempts.History)
    h.__dict__.update(rows={}, events={}, plans={}, keys={}, runs={}, lineage={}, declared={}, holdouts={},
                      order_of={}, closed=set(), damaged=set(), doubtful=set(), frozen=set(), partial=False,
                      unplaced=0, missing=0, strange_looks=[], shared_looks=True, unread_calls=0, looks_problem=None)
    for i, brief in enumerate(briefs, 1):
        record = dict(design_sha256=approval.design_sha256(brief), datasets=["sample"],
                      partition="training", split=RULE)
        name = "first" if i == 1 else "current"
        h.rows[i] = (name, STARTED, "study", encode(record))
        h.runs[name] = {"status": "ok"}
        h.events[i] = [(STARTED, "ended", encode({"ending": "completed", "result_seen": True}))]
        h.plans[i] = ("idea", {"attempts_elsewhere": outside}, None)
        h.keys[i] = {"profile:idea"}
    h._group()
    return h


class ReadinessContract(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE runs(id, parent, action, status, input, output);
            CREATE TABLE events(seq INTEGER PRIMARY KEY, run_id, kind, at, details);
        """)
        self.plans = {}
        for name, idea in (("first", "idea"), ("current", "idea"), ("other", "other-idea")):
            self.db.execute("INSERT INTO runs VALUES (?,?,'study','ok',?,?)",
                            (name, name + "-order", encode({"profile_snapshot": {"profile_id": idea}}),
                             encode({"input_provenance": {"observations": {"dataset_id": "sample"}}})))
        # Keep the real SQL history, attempt checks, decision digest and screen.
        for target, value in (("kit.register.recorded", None), ("kit.readiness.datasets.split_record", SPLIT),
                              ("kit.readiness.exposure.related", []), ("kit.readiness._about_data", []),
                              ("kit.readiness._about_register", []), ("kit.readiness._about_method", []),
                              ("kit.readiness._about_present_design", []), ("kit.readiness.engine.evidence", (None, "verified")),
                              ("kit.readiness.objections.status", None), ("kit.readiness.blind.status",
                               {"state": "agreed", "comparisons": [{"outcome": "agreed"}]})):
            self.enterContext(patch(target, return_value=value))
        self.fixture()

    def fixture(self, outside=0):
        first, rows, output = support.events(24, validation_criteria={"min_sample_size": 25, "mean_excess_above": "0.2"})
        base = support.context(first, output)
        # The positive control supplies explicit synthetic intraday order and an
        # ample sample so no timing or sample warning masks a history finding.
        for row in rows:
            for key, at in (("available_at", "09:00"), ("decision_date", "09:10"), ("entry_date", "09:15")):
                row[key] += f"T{at}:00Z"
        self.plan = {**base["plan"], "expected_observations": 360, "attempts_elsewhere": {"count": outside, "note": "Notebook."}}
        self.original = support.rebuilt(first, method={"name": "First code", "implementation_sha256": "1"*64}, evidence_plan=self.plan)
        self.order = support.rebuilt(self.original, method={"name": "Corrected code", "implementation_sha256": "2"*64})
        self.h = history([self.original["approved"], self.order["approved"]], outside)
        self.record = {"approved_at": APPROVED, "reviewer": "Fixture", "brief_sha256": self.order["brief_sha256"],
                       "design_sha256": approval.design_sha256(self.order["approved"]),
                       "carried": {"approval_id": "original", "approved_at": APPROVED}}
        self.run_data = {"id": "current", "parent": "current-order", "created": STARTED,
                         "input": {"rows": rows, "profile_snapshot": {"profile_id": "idea"}},
                         "output": {**output, "input_provenance": {"observations": {"dataset_id": "sample"}}}}
        self.basis = base["cost_basis"]

    def get(self, key):
        if key == "original":
            return {"output": self.original}
        return {"output": {"approved": {"evidence_plan": self.plans.get(key, {})}}}

    def file(self, *reports, name="current", at=FILED, told=support.TOLD):
        item = dict(log=readiness._checked_entries(list(reports)), texts=[told],
                    cost_basis=self.basis, nothing_to_add=False)
        self.db.execute("INSERT INTO events(run_id,kind,at,details) VALUES (?,?,?,?)",
                        (name, readiness.EARLIER, at, encode(item)))

    def screen(self):
        with patch.object(attempts, "History", return_value=self.h), patch.object(readiness, "_approved", return_value=self.record):
            found = readiness._collect(None, self, self.run_data, self.order, "verified", {"sample": {"sha256": "d"*64}}, {})
        stage = "blocked" if found["blockers"] else "ready"
        return {**found, "screen": readiness.markdown({**found, "stage": stage})}

    def confirmation_findings(self):
        # A digest and standing facts only. No file, opening or confirmation is created.
        brief = self.order["approved"]
        snapshot = {"sample": {"training_output_sha256": digest(self.run_data["output"])}}
        with (patch.object(attempts, "History", return_value=self.h),
              patch.object(readiness.outcomes, "refused", return_value=None),
              patch.object(readiness, "_held", return_value=[]),
              patch.object(readiness, "by_these_rules", return_value=True),
              patch.object(readiness, "opening", return_value={}),
              patch.object(readiness.exposure, "anchor_missing", return_value=False)):
            return list(readiness._design_stands(None, self, self.run_data, brief, snapshot, RULE, "future"))

    def prospective(self, denied, *, extra=()):
        # Assume a valid older opening. Exercise the current pre-use review only.
        frozen = {"sample": {"training_run_id": self.run_data["id"],
                             "training_output_sha256": digest(self.run_data["output"])}}
        original = self.get
        for name, value in (("engine.completed", self.order), ("datasets.frozen_orders", frozen),
                            ("_approved", self.record), ("_register_stands", extra), ("_withdrawn", []),
                            ("_unused", []), ("scope.check_observations", None), ("_design_stands", [])):
            self.enterContext(patch("kit.readiness." + name, return_value=value))
        with patch.object(self, "get", side_effect=lambda key: self.run_data if key == "current" else original(key)), \
                patch.object(readiness, "_later_rows", return_value=[]) as later:
            found = readiness._confirmation(None, self, self.run_data["parent"], "future", {}, {})
            self.assertEqual(later.called, not denied)
            return [x["code"] for x in found["blockers"]]

    def test_existing_opening_does_not_waive_a_manual_report(self):
        self.file(step(design=self.original["brief_sha256"]))
        self.assertEqual(self.prospective(True), ["unreported_attempts"])

    def test_existing_opening_does_not_waive_a_shortened_exposure(self):
        self.file(step(result_seen=False, rows_through=LATE))
        self.file(step(result_seen=False, rows_through=CUT))
        self.assertEqual(self.prospective(True), ["earlier_look"])

    def test_present_review_preserves_a_clean_opening(self):
        self.file(step(result_seen=False, rows_through=CUT))
        self.assertEqual(self.prospective(False), [])

    def test_a_second_blocker_never_allows_the_confirmation_file_to_be_read(self):
        self.file(step(rows_through=LATE))
        for name in ("register_not_shared", "history_incomplete", "register_unavailable"):
            with self.subTest(name=name):
                reason = readiness._blocker(name, "Synthetic refusal.", "Recover the history.")
                self.assertCountEqual(self.prospective(True, extra=[reason]),
                                      [name, "unreported_attempts", "earlier_look"])

    def test_a_missing_earlier_work_record_prevents_a_new_read(self):
        self.assertIn("earlier_work_not_stated", self.prospective(True))

    def test_early_history_refusals_never_preload_a_holdout(self):
        for entries, code in (([], "earlier_work_not_stated"), ([step()], "unreported_attempts"),
                              ([step(result_seen=False, rows_through=LATE)], "earlier_look")):
            self.db.execute("DELETE FROM events")
            if entries:
                self.file(*entries)
            with self.subTest(code=code), patch.object(readiness, "_about_data", return_value=[]) as inspect:
                self.stopped(self.screen(), code)
                inspect.assert_not_called()

    def test_prior_use_requires_both_identical_snapshot_and_actual_use(self):
        self.db.execute("CREATE TABLE dataset_splits(dataset_id,record)")
        self.db.execute("INSERT INTO dataset_splits VALUES (?,?)", ("old", encode({"source": {"sha256": "f"*64}})))
        with (patch.object(readiness.datasets, "split_record", return_value=None),
              patch.object(readiness.datasets, "confirmation_holder", return_value=None),
              patch.object(readiness.datasets, "frozen_training", return_value=None)):
            def codes(key):
                entry = dict(kind="observations", evidence="operator_registered", sha256=key*64)
                return [x["code"] for x in readiness._unused(self, "o", "new", {"new": entry})]

            self.assertEqual(codes("f"), [])
            self.db.execute("UPDATE runs SET input=? WHERE id='other'",
                            (encode({"input_provenance": {"observations": {"dataset_id": "old"}}}),))
            self.assertEqual(codes("f"), ["holdout_used"])
            self.assertEqual(codes("e"), [])

    def test_an_old_opening_retains_its_record_but_does_not_waive_new_reports(self):
        self.file(step(result_seen=False))
        with patch.object(readiness, "_approved", return_value=self.record):
            self.assertFalse(readiness._before_use(self, self.run_data, self.order, {}))
            self.file(step(result_seen=True))
            why = readiness._before_use(self, self.run_data, self.order, {})
            self.assertIn("unreported_attempts", [item["code"] for item in why])

    def test_the_register_alone_can_keep_later_data_closed(self):
        self.file(step(result_seen=False))
        self.assertEqual(self.prospective(True, extra=[readiness._blocker(
            "register_not_shared", "Synthetic refusal.", "Restore the reference.")]), ["register_not_shared"])

    def test_refiling_a_text_cannot_remove_previous_exposure_or_attempts(self):
        for disclosure, code in (("We looked at all rows of this file through 2024.", "earlier_look"),
                                 ("We tried 15 versions of our strategy.", "unreported_attempts")):
            self.db.execute("DELETE FROM events")
            with self.subTest(code=code):
                note = step(result_seen=False, what="Column names")
                self.file(note, told=disclosure)
                self.stopped(self.screen(), code)
                self.file(note, told="Training columns only.")
                self.file(note, told="Training columns only.")
                self.stopped(self.screen(), code)
                self.assertIn(code, self.prospective(True))

    def test_rewording_metadata_preserves_the_clean_review(self):
        self.file(step(result_seen=False), told="Read column names.")
        self.file(step(result_seen=False), told="Read the schema.")
        self.assertEqual(self.prospective(False), [])

    def test_corrupt_text_is_a_history_problem_before_confirmation(self):
        self.file(step(result_seen=False), told={"lost": "value"})
        self.assertIn("history_incomplete", self.prospective(True))

    def test_carried_approval_digest_uses_aliases_but_preserves_original_text(self):
        self.fixture(outside=1)
        raw = " " + self.original["brief_sha256"].upper() + " "
        self.file(step(design=raw))
        earlier = readiness._earlier_work(self, self.run_data)
        context = readiness._context(self, self.run_data, self.order, self.record, self.plan, earlier,
                                     None, {"on_record": 1}, [])
        self.assertEqual(context["log"][0]["design"], raw)
        self.assertIn(self.original["brief_sha256"], context["designs"]["approved_aliases"])
        self.assertEqual(self.prospective(False), [])

    def stopped(self, found, code):
        item, = [x for x in found["blockers"] if x["code"] == code]
        self.assertIn(f"`{code}`", found["screen"])
        return item["evidence"]

    def history_ceiling(self, found):
        reach = found["highest_grade"]
        self.assertEqual((reach["holdout"], reach["later_data"]), ("exploratory", "exploratory"))
        self.assertIn(reach["statement"], found["screen"])
        self.assertNotIn("a fresh historical test", found["screen"])
        self.assertNotIn("can confirm the claim", found["screen"])

    def test_corrected_code_same_design_keeps_both_runs_one_try_and_confirmation_eligibility(self):
        self.assertNotEqual(self.original["brief_sha256"], self.order["brief_sha256"])
        self.assertEqual(approval.difference(self.original["approved"], self.order["approved"]), [])
        self.file(step(result_seen=False, what="Read column names", rows_through=None))
        found = self.screen()
        self.assertEqual(found["blockers"], [])
        self.assertEqual(found["approved_at"], APPROVED)
        self.assertEqual(found["warnings"], [])
        self.assertEqual(self.confirmation_findings(), [])
        self.assertEqual((found["attempts"]["attempts"], found["attempts"]["on_record"], found["power"]["tries"]), (2, 1, 1))
        self.assertEqual(found["highest_grade"]["later_data"], "confirmed")
        # Later observations would be a second chance. Only the count is supplied.
        next_check = {"observations": 360}
        with patch.object(attempts, "History", return_value=self.h):
            issues = list(readiness._enough(None, self, self.run_data, self.order, self.plan, self.order["approved"], next_check))
        self.assertEqual(checks.blockers(issues), [])
        self.assertEqual(next_check["power"]["tries"], 2)
        self.assertEqual(list(readiness._dates_stand([grades.moment("2021-02-04")], grades.moment(APPROVED), grades.moment(CUT)[0])), [])
        stop, = readiness._dates_stand([grades.moment(APPROVED[:10])], grades.moment(APPROVED), grades.moment(CUT)[0])
        self.assertEqual((stop["severity"], stop["code"]), (checks.BLOCKER, "dates_before_approval"))

    def test_carried_digest_is_same_design_but_the_note_cannot_prove_a_replay(self):
        self.file(step(what="Ran the study with the first code", design=self.original["brief_sha256"]))
        found = self.screen()
        self.assertEqual([x["code"] for x in found["blockers"]], ["unreported_attempts"])
        evidence = self.stopped(found, "unreported_attempts")
        self.assertEqual((evidence["stated"], evidence["shown"]), (0, {"log": 1, "register": 0}))
        self.assertTrue(evidence["chronology"][0]["design_match"])
        self.assertEqual((found["attempts"]["attempts"], found["power"]["tries"]), (2, 2))
        self.history_ceiling(found)

    def test_changed_cost_is_a_distinct_internal_design_even_without_a_manual_result(self):
        different = support.rebuilt(self.order, round_trip_cost="0.10")
        self.assertEqual(approval.difference(self.order["approved"], different["approved"]), ["round_trip_cost"])
        self.h = history([different["approved"], self.order["approved"]], 0)
        self.file(step(result_seen=False))
        found = self.screen()
        self.assertEqual(self.stopped(found, "unreported_attempts")["shown"], {"log": 0, "register": 1})
        self.assertEqual((found["attempts"]["on_record"], found["power"]["tries"]), (2, 2))
        self.history_ceiling(found)

    def test_a_retried_step_cannot_erase_the_timestamp_of_the_original_report(self):
        self.fixture(outside=2)
        self.file(grid("entry"), at="2021-02-03T11:58:00Z")
        before = self.screen()
        self.file(grid("entry", 2))
        self.file(grid("entry", 2), at="2021-02-03T14:00:00Z")
        after = self.screen()
        for found in (before, after):
            item = self.stopped(found, "not_checked")
            self.assertEqual(item["check"], "unreported_attempts")
            original, = item["chronology"]
            self.assertEqual((original["vs_attachment"], original["recorded_at"], original["counted"]),
                             ("after", "2021-02-03T11:58:00Z", 1))
            self.assertEqual(found["power"]["tries"], 3)
            self.history_ceiling(found)
        self.assertEqual(after["logged_variants"][0]["variants_tried"], 2)
        self.assertNotEqual(before["readiness_sha256"], after["readiness_sha256"])

    def test_different_dated_legacy_steps_and_their_retries_affect_the_mark_once_each(self):
        self.fixture(outside=1)
        dated = [step(what=f"Run {i}", at=f"2021-01-0{i}T09:00:00Z") for i in (1, 2, 3)]
        self.file(dated[0])
        one = self.screen()
        self.assertEqual((one["blockers"], one["power"]["tries"]), ([], 2))
        self.file(*dated)
        three = self.screen()
        self.assertEqual(self.stopped(three, "unreported_attempts")["shown"]["log"], 3)
        self.assertEqual(three["power"]["tries"], 4)
        self.history_ceiling(three)
        self.file(*reversed(dated))
        self.assertEqual(self.screen()["readiness_sha256"], three["readiness_sha256"])
        self.file(step(what="Run 4", at="2021-01-04T09:00:00Z", design="v2"))
        four = self.screen()
        data = self.stopped(four, "unreported_attempts")
        self.assertEqual((data["shown"]["log"], data["different_designs"], data["merged_by_label"]), (4, 2, 0))
        self.assertEqual(four["power"]["tries"], 5)
        self.history_ceiling(four)

    def test_shorter_correction_within_training_keeps_a_warning_and_the_maximum_date(self):
        self.fixture(outside=1)
        first = step()
        shorter = dict(first, rows_through="2018-12-31")
        self.file(first)
        self.file(shorter)
        found = self.screen()
        self.assertEqual(found["blockers"], [])
        warning, = found["warnings"]
        self.assertEqual((warning["code"], warning["evidence"]["changed"]),
                         ("earlier_work_changed", [{"before": first, "now": shorter}]))
        self.assertEqual(readiness._earlier_work(self, self.run_data)["log"], [first])
        self.assertEqual(found["power"]["tries"], 2)

    def test_same_idea_keeps_the_original_look_and_seen_result_after_a_shorter_correction(self):
        self.fixture(outside=1)
        old = step(rows_through=LATE)
        new = dict(old, result_seen=False, rows_through=CUT)
        self.file(old, name="first")
        self.stopped(self.screen(), "earlier_work_not_stated")
        self.file(new)
        found = self.screen()
        self.assertEqual([f["code"] for f in found["blockers"]], ["earlier_look"])
        self.assertEqual(self.stopped(found, "earlier_look")["latest_reported_day"], LATE)
        warning, = [f for f in found["warnings"] if f["code"] == "earlier_work_changed"]
        self.assertEqual(warning["evidence"]["changed"], [{"before": old, "now": new}])
        self.assertEqual([f["code"] for f in found["notes"]], ["not_countable"])
        self.assertIn(LATE, found["screen"])
        self.assertNotIn("…", found["screen"].partition("**Keeps the holdout shut**")[2])
        self.assertEqual(readiness._earlier_work(self, self.run_data)["log"], [old])
        self.history_ceiling(found)
        self.file(new, at="2021-02-03T14:00:00Z")
        self.assertEqual(self.screen()["readiness_sha256"], found["readiness_sha256"])

    def test_another_study_log_or_plan_with_the_same_words_retains_its_own_date(self):
        self.file(step(result_seen=False))
        self.assertEqual(self.screen()["blockers"], [])
        self.file(step(rows_through=LATE), name="other")
        found = self.screen()
        seen = self.stopped(found, "earlier_look")
        self.assertEqual([row["source"] for row in seen["looks"]], ["related_log"])
        self.assertEqual(found["power"]["tries"], 1)
        self.history_ceiling(found)
        self.plans["other-order"] = {"earlier_looks": [{"what": "Diagnostic", "through": "2020-03-04", "by": "Analyst"}]}
        both = self.stopped(self.screen(), "earlier_look")
        self.assertEqual([r["source"] for r in both["looks"]], ["related_log", "related_plan"])
        self.assertEqual(both["latest_reported_day"], "2020-03-04")

    def test_unknown_exposure_survives_a_dated_retry_even_when_the_count_is_disclosed(self):
        self.fixture(outside=1)
        self.file(grid("one", rows_through=None, result_seen=False))
        self.file(grid("one", result_seen=False))
        found = self.screen()
        missing, = self.stopped(found, "earlier_look")["without_a_date"]
        self.assertEqual((missing["step_id"], missing["variants_tried"]), ("one", 1))
        self.assertEqual(found["power"]["tries"], 2)
        self.history_ceiling(found)

    def test_complete_counts_and_partial_retries_leave_the_same_decision_and_no_freshness_blocker(self):
        self.fixture(outside=3)
        first, second = grid("base"), grid("fee-sensitivity", 2)
        self.file(first, name="first")
        self.file(second)
        before = self.screen()
        self.assertEqual(before["blockers"], [])
        self.assertEqual(before["highest_grade"]["later_data"], "historical_holdout")
        self.assertEqual([x["code"] for x in checks.blockers(self.confirmation_findings())], ["not_countable"])
        self.assertEqual([item["code"] for item in before["notes"]], ["not_countable"])
        for batch in ((first,), (second, first), (second,)):
            self.file(*batch, at="2021-02-03T14:00:00Z")
            after = self.screen()
            self.assertEqual(after["blockers"], [])
            self.assertEqual(after["readiness_sha256"], before["readiness_sha256"])
            self.assertEqual(after["power"]["tries"], 4)
            self.assertIn("4 attempts are counted", after["screen"])
            self.assertEqual([r["step_id"] for r in after["logged_variants"]], ["base", "fee-sensitivity"])
        self.assertEqual(len(readiness._earlier_work(self, self.run_data)["reports"]), 6)

    def test_a_report_on_an_unreadable_history_cannot_restore_confirmation(self):
        self.file(step(result_seen=False))
        self.h.damaged.add(1)
        found = self.screen()
        gaps = self.stopped(found, "attempts_unknown")["gaps"]
        self.assertEqual([(x["kind"], x["count"]) for x in gaps], [("unreadable_entries", 1)])
        self.assertFalse(found["attempts"]["counted"])
        self.assertIn("history_incomplete", [x["code"] for x in checks.blockers(self.confirmation_findings())])
        self.assertNotEqual(found["highest_grade"]["later_data"], "confirmed")


class ManualSteps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.studies = {"event": support.events(24), "portfolio": support.panel("portfolio", 24),
                       "prediction": support.panel("prediction", 24)}

    def facts(self, kind, reports, stated, search=None):
        order, _, result = self.studies[kind]
        identity = order["brief_sha256"]
        return support.context(order, result, log=reports,
                               plan={"attempts_elsewhere": {"count": stated, "note": "Notebook."}, "search": search},
                               designs={"approved": identity, "run": identity, "approved_at": APPROVED, "training_at": STARTED})

    def test_each_seen_step_counts_across_kinds_even_when_its_label_is_repeated(self):
        for kind, study in self.studies.items():
            same = step(design=study[0]["brief_sha256"])
            other = step(at="2021-02-02T13:00:00Z", design="1"*64)
            for log, total in (([same]*2, 2), ([same]*7, 7), ([same, same, same, other], 4),
                               ([other, same, same, same], 4), ([same, other, same, other, same], 5),
                               ([step(result_seen=False), step(), step()], 2), ([step()]*3, 3),
                               ([step(), step(design="v1 ")], 2), ([step(), step(design="v2"), step(), step(result_seen=False)], 3)):
                with self.subTest(kind=kind, total=total, labels=[r["design"] for r in log]):
                    ctx = self.facts(kind, log, total-1)
                    finding, = checks._unreported_attempts(*study, ctx)
                    self.assertEqual((finding["code"], finding["severity"]), ("unreported_attempts", checks.BLOCKER))
                    info = finding["evidence"]
                    self.assertEqual((info["shown"], info["merged_by_label"]), ({"log": total, "register": 0}, 0))
                    self.assertEqual(info["different_designs"], len({r["design"] for r in log if r["result_seen"]}))
                    self.assertEqual(sum(r["counted"] for r in info["chronology"]), total)
                    self.assertEqual(checks.including_log(ctx, 1), total+1)
                    self.assertEqual(list(checks._unreported_attempts(*study, self.facts(kind, log, total))), [])

    def test_same_digest_counts_before_between_and_after_decisions_even_for_diagnostic_cost_work(self):
        for kind, study in self.studies.items():
            times = [(None, "unresolved"), (APPROVED[:10], "unresolved"), ("2021-02-04", "unresolved"),
                     ("2021-02-03T12:30:00", "unresolved"), ("2021-02-03T13:22:59+02:00", "before"),
                     ("2021-02-03T06:23:00-05:00", "equal"), ("2021-02-03T11:23:01Z", "after"), (OCCURRED, "after")]
            for at, relation in times:
                with self.subTest(kind=kind, at=at):
                    log = [step(at=at, design=study[0]["brief_sha256"], what="Diagnostic attribution"),
                           step(at=at, design=study[0]["brief_sha256"], what="Diagnostic with changed execution charges")]
                    ctx = self.facts(kind, log, 0)
                    finding, = checks._unreported_attempts(*study, ctx)
                    evidence = finding["evidence"]
                    self.assertEqual(evidence["shown"]["log"], 2)
                    self.assertEqual([(r["design_match"], r["vs_approval"]) for r in evidence["chronology"]], [(True, relation)]*2)
                    self.assertEqual(list(checks._changed_design(*study, ctx)), [])
                    self.assertEqual(list(checks._unreported_attempts(*study, self.facts(kind, log, 2))), [])

    def test_a_search_covers_exactly_its_disclosed_tries(self):
        search = {"job_id": "a"*32, "attempt": 4}
        log = [step(design=f"v{number}") for number in range(5)]
        for kind in ("portfolio", "prediction"):
            study = self.studies[kind]
            for last in (log[0], step(design="new")):
                with self.subTest(kind=kind, last=last["design"]):
                    rows = [*log, log[0], last]
                    item, = checks._unreported_attempts(*study, self.facts(kind, rows, 1, search))
                    self.assertEqual((item["evidence"]["shown"]["log"], item["evidence"]["stated"]), (7, 5))
                    self.assertEqual(list(checks._unreported_attempts(*study, self.facts(kind, rows, 3, search))), [])

    def test_later_calendar_day_preserves_the_changed_design_blocker_when_time_is_missing(self):
        study = self.studies["event"]
        alternate = support.rebuilt(study[0], round_trip_cost="0.10")["brief_sha256"]
        for at, state in (("2021-02-03T13:22:59+02:00", "earlier"), (APPROVED, "uncertain"),
                          (None, "uncertain"), (APPROVED[:10], "uncertain"), ("2021-02-04", "later"),
                          ("2021-02-04T08:30:00", "later"), ("2021-02-03T06:23:01-05:00", "later")):
            with self.subTest(at=at):
                log = [step(design=alternate, at=at)]
                found = checks.run(*study, context=self.facts("event", log, 1))
                design = [f for f in found if f["code"] == "changed_design" or f["evidence"].get("check") == "changed_design"]
                expected = {"earlier": [], "uncertain": [(checks.NOT_CHECKED, checks.WARNING)], "later": [("changed_design", checks.BLOCKER)]}
                self.assertEqual([(f["code"], f["severity"]) for f in design], expected[state])
                self.assertEqual([f["code"] for f in checks.blockers(found)], ["changed_design"] if state == "later" else [])

    def test_full_fixed_checks_accept_the_disclosed_training_twins_only(self):
        for kind, total in (("event", 5), ("prediction", 4), ("portfolio", 1)):
            with self.subTest(kind=kind):
                study = self.studies[kind]
                reports = [step(at=f"2021-02-03T12:0{i}:00Z", design=study[0]["brief_sha256"]) for i in range(total)]
                short, = checks.blockers(checks.run(*study, context=self.facts(kind, reports, 0 if total == 1 else 1)))
                self.assertEqual((short["code"], short["evidence"]["shown"]["log"]), ("unreported_attempts", total))
                self.assertEqual(checks.blockers(checks.run(*study, context=self.facts(kind, reports, total))), [])
                late = [*reports[:-1], dict(reports[-1], rows_through=LATE)]
                exposed, = checks.blockers(checks.run(*study, context=self.facts(kind, late, total)))
                self.assertEqual((exposed["code"], exposed["evidence"]["latest_reported_day"]), ("earlier_look", LATE))
                self.assertEqual([row["rows_through"] for row in exposed["evidence"]["looks"]], [LATE])


if __name__ == "__main__":
    unittest.main()

"""Synthetic earlier-work reports. No records, study, approval or opening required."""
from copy import deepcopy
from itertools import permutations
import json
import sqlite3
import unittest
from unittest.mock import patch

from kit import checks, readiness
from kit.store import digest

CUT = "2019-12-31"
LATE = "2026-12-18"
APPROVED = "2026-12-31T10:27:24.376912+00:00"
START = "2026-12-31T10:27:29.454531+00:00"
ATTACHED = "2026-12-31T11:13:33.765368+00:00"
ORDER = {"approved": {}, "analysis_method": {}}
HASH = digest(ORDER["approved"])
DESIGNS = dict(approved=HASH, run=HASH, approved_at=APPROVED, training_at=START, training_run_id="study-A")


def step(**changes):
    return {**dict(at="2026-12-31", what="Diagnostic", design="v1", rows_through=CUT, result_seen=True), **changes}


def grid(count=1, selected=False, **changes):
    return step(variants_tried=count, kept_best=selected, **changes)


def tell(*steps, run="study-A", at=ATTACHED):
    return run, at, dict(log=list(steps), texts=None, cost_basis=None, nothing_to_add=False)


def merge(*history):
    return readiness._merged("study-A", history)


def context(log, planned=0, **more):
    return dict(plan=dict(claim="estimate", attempts_elsewhere=dict(count=planned, note="Recorded.")),
                partition=dict(training_through=CUT), log=log, designs=DESIGNS, **more)


def attempts(ctx):
    return [x["evidence"] for x in checks._unreported_attempts(ORDER, [], {}, ctx) if "shown" in x["evidence"]]


def looks(ctx):
    return [x for x in checks._earlier_look(ORDER, [], {}, ctx) if x["severity"] == checks.BLOCKER]


class Chronology(unittest.TestCase):
    def test_a_matching_digest_never_authenticates_an_external_calculation(self):
        for at in ("2026-12-31", None, "2026-12-31T13:14:15", APPROVED, START, "2026-12-31T10:55:23Z"):
            for action in ("Exact replay", "Changed ES turnover", "After the run: separate attribution"):
                with self.subTest(at=at, action=action):
                    ctx = context([grid(at=at, what=action, design=HASH)], recorded_at=[ATTACHED])
                    finding, = attempts(ctx)
                    self.assertEqual(finding["shown"]["log"], 1)
                    self.assertTrue(finding["chronology"][0]["design_match"])
                    self.assertEqual(checks.including_log(ctx, 1), 2)

    def test_offset_aware_order_is_distinct_from_occurrence_and_attachment(self):
        for at, relation in (
                ("2026-12-31T12:27:24.376911+02:00", "before"),
                ("2026-12-31T05:27:24.376912-05:00", "equal"),
                ("2026-12-31T05:27:24.376913-05:00", "after"),
                ("2026-12-31", "unresolved"), ("2026-12-31T12:45:00", "unresolved"), (None, "unresolved"),
                ("2027-01-01T12:45:00", "unresolved"), ("bad", "unresolved")):
            with self.subTest(at=at):
                row, = checks.history_trace([step(at=at)], DESIGNS, recorded_at=[ATTACHED])
                self.assertEqual(row["vs_approval"], relation)
                self.assertEqual(row["vs_training"], "unresolved" if relation == "unresolved" else "before")
                self.assertEqual(row["recorded_at"], ATTACHED)
                self.assertEqual(row["at"], at)

    def test_source_clocks_cannot_be_substituted(self):
        item, = checks.history_trace([step(at=None)], DESIGNS, recorded_at=[ATTACHED])
        self.assertEqual((item["vs_approval"], item["vs_training"], item["vs_attachment"]), ("unresolved",)*3)
        item, = checks.history_trace([step(at="2027-01-01T00:00:00Z")], DESIGNS, recorded_at=[ATTACHED])
        self.assertEqual(item["vs_attachment"], "after")
        self.assertIn("conflict", item["reason"])
        with self.assertRaises(checks.Unreadable):
            checks.history_trace([step()], DESIGNS, recorded_at=[])

    def test_an_impossible_attachment_time_still_blocks_a_fully_counted_plan(self):
        ctx = context([step(at="2027-01-01T13:00:00Z")], planned=1, recorded_at=[ATTACHED])
        found, = checks._unreported_attempts(ORDER, [], {}, ctx)
        self.assertEqual((found["severity"], found["evidence"]["check"]), ("blocker", "unreported_attempts"))

    def test_day_only_another_digest_does_not_silently_pass_as_earlier(self):
        alternate = "b" * 64
        for at in ("2027-01-01", "2027-01-01T10:30:00"):
            item, = checks._changed_design(ORDER, [], {}, context([step(at=at, design=alternate)]))
            self.assertEqual((item["code"], item["severity"]), ("changed_design", checks.BLOCKER))
            self.assertIn("unresolved", item["statement"])
        for at in ("2026-12-31", APPROVED, None):
            item, = checks._changed_design(ORDER, [], {}, context([step(at=at, design=alternate)]))
            self.assertEqual(item["code"], "not_checked")
        item, = checks._changed_design(ORDER, [], {}, context([step(at=ATTACHED, design=alternate)]))
        self.assertEqual(item["code"], "changed_design")
        self.assertEqual(list(checks._changed_design(ORDER, [], {}, context([step(at="2026-12-30T21:00:00Z", design=alternate)]))), [])

    def test_log_reports_four_against_zero_without_claiming_precise_order(self):
        log = [step(what="Viewed data", rows_through=LATE, result_seen=False),
               grid(3, step_id="recalculation"), grid(1, step_id="attribution")]
        ctx = context(log, recorded_at=[ATTACHED]*len(log))
        found, = attempts(ctx)
        self.assertEqual((found["shown"]["log"], found["stated"]), (4, 0))
        self.assertEqual([x["counted"] for x in found["chronology"]], [3, 1])
        self.assertTrue(all(x["vs_approval"] == "unresolved" for x in found["chronology"]))
        self.assertEqual(looks(ctx)[0]["evidence"]["latest_reported_day"], LATE)
        self.assertEqual(checks.including_log(ctx, 1), 5)
        # More planning or another label does not alter exposure.
        self.assertEqual(looks(context([dict(x, design=HASH) for x in log], 4))[0]["evidence"]["latest_reported_day"], LATE)

    def test_legacy_results_sharing_a_label_need_separate_counts(self):
        for second in (dict(what="Different decision"), dict(at="2026-12-30"), dict(rows_through="2018-12-31")):
            with self.subTest(second=second):
                ctx = context([step(), step(**second)], planned=1)
                self.assertEqual(attempts(ctx)[0]["shown"]["log"], 2)
                self.assertEqual(checks.including_log(ctx, 1), 3)
                self.assertEqual(checks.including_log(ctx, 5), 5)

    def test_a_fully_disclosed_grid_and_unseen_metadata_have_no_extra_attempt(self):
        log = [step(result_seen=False, what="Read column names", rows_through=None), grid(2, True), grid(3, False, result_seen=False)]
        ctx = context(log, 5, register={"attempts": 6})
        self.assertEqual(attempts(ctx), [])
        self.assertEqual(looks(ctx), [])
        self.assertEqual(checks.including_log(ctx, 6), 6)
        ctx["plan"]["attempts_elsewhere"]["kept_best"] = False
        self.assertTrue(any(x["evidence"].get("kept_best") for x in checks._unreported_attempts(ORDER, [], {}, ctx)))

    def test_unknown_extent_cannot_use_the_same_words_as_a_dated_report(self):
        words = "The mean of all rows was taken."
        unknown = step(what=words, rows_through=None, result_seen=False)
        dated = dict(unknown, rows_through=CUT)
        self.assertTrue(looks(context([unknown])))
        for rows in ([dated, unknown], [unknown, dated]):
            self.assertTrue(looks(context(rows)))
        self.assertEqual(looks(context([dated])), [])


class Corrections(unittest.TestCase):
    def test_correction_cannot_erase_extent_or_seen_result(self):
        old = step(rows_through=LATE)
        new = dict(old, rows_through=CUT, result_seen=False)
        history = [tell(old), tell(new), tell(new)]
        original = deepcopy(history)
        merged = merge(*history)
        self.assertEqual(history, original)
        self.assertEqual(merged["log"], [old])
        self.assertEqual(merged["changed"], [{"before": old, "now": new}])
        self.assertEqual([r["entry"] for r in merged["reports"]], [old, new, new])
        self.assertTrue(looks(context(merged["log"])))
        self.assertEqual(attempts(context(merged["log"]))[0]["shown"]["log"], 1)

    def test_every_order_preserves_maximum_extent_and_seen_evidence(self):
        versions = [step(rows_through=LATE, result_seen=False), step(), step(rows_through="2017-12-30")]
        for order in permutations(versions):
            merged = merge(*(tell(item) for item in order))
            self.assertEqual((merged["log"][0]["rows_through"], merged["log"][0]["result_seen"]), (LATE, True))
            self.assertEqual(len(merged["reports"]), 3)
            self.assertEqual(merged["recorded_at"], [None])

    def test_an_increased_count_keeps_its_own_attachment_time(self):
        early = "2026-12-31T10:32:05Z"
        merged = merge(tell(grid(1), at=early), tell(grid(2)))
        self.assertEqual(merged["recorded_at"], [ATTACHED])
        self.assertEqual([report["recorded_at"] for report in merged["reports"]], [early, ATTACHED])

    def test_counted_steps_cannot_shorten_exposure_or_reduce_selection(self):
        old = grid(2, True, step_id="one", rows_through=LATE)
        new = dict(old, rows_through=CUT, variants_tried=3)
        merged = merge(tell(old), tell(new))
        self.assertEqual(merged["log"], [dict(old, variants_tried=3)])
        for loss in (dict(variants_tried=2), dict(kept_best=False), dict(result_seen=False, kept_best=False)):
            with self.subTest(loss=loss), self.assertRaises(ValueError):
                merge(tell(old), tell(new), tell(dict(new, **loss)))

    def test_unknown_result_extent_does_not_get_filled_by_another_statement(self):
        for earlier, later in ((step(), step(rows_through=None)), (step(rows_through=None), step())):
            merged = merge(tell(earlier), tell(later))
            found, = looks(context(merged["log"], other_looks=merged["unknown_looks"]))
            self.assertTrue(found["evidence"]["without_a_date"])

    def test_retries_are_idempotent_but_retain_every_source(self):
        a, b = grid(2, step_id="A"), grid(5, True, step_id="B")
        before = merge(tell(a,b))
        after = merge(tell(a,b), tell(b,a, run="study-B"), tell(a))
        self.assertEqual(before["log"], after["log"])
        self.assertEqual(after["changed"], [])
        self.assertEqual(len(after["reports"]), 5)
        self.assertEqual(after["reports"][2]["run_id"], "study-B")
        self.assertEqual(attempts(context(after["log"]))[0]["shown"]["log"], 7)

    def test_reordered_legacy_designs_match_their_own_identity(self):
        a = step(design="A", rows_through=LATE)
        b = step(design="B")
        for history in ((tell(a, b), tell(b, a)), (tell(a), tell(b), tell(b, a))):
            merged = merge(*history)
            self.assertEqual(merged["log"], [a, b])
            self.assertEqual(merged["changed"], [])
            self.assertEqual(attempts(context(merged["log"]))[0]["shown"]["log"], 2)

    def test_unknown_design_may_be_completed_without_changing_occurrence(self):
        old = step(design=None, result_seen=False, rows_through=None)
        new = dict(old, design="A")
        merged = merge(tell(old), tell(new))
        self.assertEqual(merged["log"], [new])
        self.assertEqual(merged["changed"], [{"before": old, "now": new}])

    def test_ambiguous_legacy_grid_correction_still_fails(self):
        a, b = grid(2), grid(5, True)
        self.assertEqual(merge(tell(a,b), tell(b,a))["log"], [a,b])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            merge(tell(a,b), tell(grid(6, True)))


class RelatedStudies(unittest.TestCase):
    """The queries and readiness context run on real SQLite tables held in memory."""

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE runs(id, parent, action, status, input, output);
            CREATE TABLE events(seq INTEGER PRIMARY KEY, run_id, kind, at, details);
        """)
        self.run = self.study("study-A", "idea-A", "data")
        self.approved = {"brief_sha256": HASH, "approved_at": APPROVED}
        self.plans = {}
        for func, result in (("datasets.split_record", {"rule":{"date_column":"day","training_through":CUT}}),
                             ("exposure.related", ["related"])):
            handle = patch("kit.readiness." + func, return_value=result)
            handle.start()
            self.addCleanup(handle.stop)

    def study(self, identity, idea, dataset):
        run = {"id":identity, "parent":"order-" + identity, "created":START,
               "input":{"profile_snapshot":{"profile_id":idea}, "rows":[]},
               "output":{"input_provenance":{"observations":{"dataset_id":dataset}}}}
        self.db.execute("INSERT INTO runs VALUES (?,?,'study','ok',?,?)",
                        (identity, run["parent"], json.dumps(run["input"]), json.dumps(run["output"])))
        return run

    def get(self, parent):
        return {"output":{"approved":{"evidence_plan":self.plans.get(parent, {})}}}

    def record(self, run, *steps):
        self.db.execute("INSERT INTO events(run_id,kind,at,details) VALUES (?, ?, ?, ?)",
                        (run["id"], readiness.EARLIER, ATTACHED, json.dumps(tell(*steps)[2])))

    def inspect(self):
        earlier = readiness._earlier_work(self, self.run)
        return readiness._context(self, self.run, ORDER, self.approved, context([])["plan"], earlier, None, {"on_record":1}, {})

    def test_related_study_same_words_cannot_hide_later_exposure(self):
        self.record(self.run, step(result_seen=False))
        for name, dataset in (("A", "data"), ("B", "related")):
            other = self.study(name, "another", dataset)
            self.record(other, step(rows_through=LATE, result_seen=False))
        ctx = self.inspect()
        found, = looks(ctx)
        self.assertEqual(found["evidence"]["latest_reported_day"], LATE)
        self.assertEqual(len(found["evidence"]["looks"]), 2)
        self.assertEqual(attempts(ctx), [])

    def test_related_plan_survives_a_shorter_local_disclosure(self):
        self.record(self.run, step(result_seen=False))
        other = self.study("other", "another", "related")
        self.plans[other["parent"]] = {"earlier_looks":[{"what":"Diagnostic", "through":LATE, "by":"person"}]}
        self.assertTrue(looks(self.inspect()))

    def test_unknown_related_result_blocks_exposure_without_charging_an_attempt_here(self):
        other = self.study("other", "another", "related")
        self.record(other, step(rows_through=None))
        ctx = self.inspect()
        self.assertEqual(attempts(ctx), [])
        self.assertTrue(looks(ctx)[0]["evidence"]["without_a_date"])

    def test_unrelated_study_does_not_block_or_disclose(self):
        self.record(self.study("other", "another", "independent"), step(rows_through=LATE))
        ctx = self.inspect()
        self.assertEqual(ctx["other_looks"], [])
        self.assertEqual(looks(ctx), [])
        self.assertEqual(attempts(ctx), [])

    def test_same_idea_across_runs_counts_each_step_only_once(self):
        a, b = grid(2, step_id="a"), grid(3, step_id="b")
        self.record(self.run, a)
        self.record(self.study("older", "idea-A", "data"), a, b)
        ctx = self.inspect()
        self.assertEqual(ctx["other_looks"], [])
        found, = attempts(ctx)
        self.assertEqual(found["shown"]["log"], 5)
        self.assertEqual([item["recorded_at"] for item in found["chronology"]], [ATTACHED]*2)
        self.assertTrue(all(item["training_at"] == START for item in found["chronology"]))

    def test_restricted_study_words_are_not_disclosed(self):
        other = self.study("restricted", "another", "related")
        self.record(other, grid(123, True, what="Private report", rows_through=LATE))
        with patch.object(readiness.gate, "governed", return_value=True):
            rendered = json.dumps(looks(self.inspect()))
        self.assertNotIn("Private report", rendered)
        self.assertNotIn("restricted", rendered)
        self.assertNotIn("variants_tried", rendered)
        self.assertNotIn("result_seen", rendered)
        self.assertNotIn("kept_best", rendered)
        self.assertIn(LATE, rendered)

    def test_related_step_retries_count_once_without_waiving_exposure(self):
        other = self.study("other", "another", "related")
        entry = grid(2, step_id="independent", rows_through=LATE)
        self.record(other, entry)
        self.record(other, entry)
        self.record(other, dict(entry, rows_through=CUT))
        ctx = self.inspect()
        self.assertEqual(len(ctx["other_looks"]), 1)
        self.assertEqual(looks(ctx)[0]["evidence"]["latest_reported_day"], LATE)
        self.assertEqual(attempts(ctx), [])

    def test_a_malformed_related_disclosure_cannot_be_skipped(self):
        other = self.study("other", "another", "related")
        self.record(other, step(result_seen="false"))
        with self.assertRaisesRegex(ValueError, "cannot be read"):
            self.inspect()


if __name__ == "__main__":
    unittest.main()


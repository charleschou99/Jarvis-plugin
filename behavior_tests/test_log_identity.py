"""A person's declared research history must survive partial and reordered submissions."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import checks_support
from evidence_support import agree
from kit import checks, plan, readiness
from kit.store import described
from readiness_support import LOG, Road
from test_plan import stated


def grid(name, n, selected=False, **changes):
    return {**LOG[0], "what": "Evaluated the model grid.", "design": name, "variants_tried": n,
            "kept_best": selected, "result_seen": True, "rows_through": "2011-12-20", **changes}


def quote(source, group="all"):
    return dict(amount="15", unit="bps", basis="round_trip", source=source, group=group)


class EarlierSteps(Road):
    first, second = grid("A", 2), grid("B", 5, True)

    def start(self, declared=7, source="Synthetic quote"):
        run = self.trained(plan={"attempts_elsewhere": dict(count=declared, note="Other attempts", kept_best=True),
                                 "costs": [quote(source)]})
        agree(self.state, run)

    def add(self, *entries):
        self.told(entries=list(entries), cost_basis=None)
        return self.check()

    def test_one_reported_look_in_the_brief_and_log_keeps_one_holdout_closed(self):
        study = "Paired evaluation of the later sample"
        day = "2016-03-24"
        earlier = [dict(what="Read the training sample", through="2009-12-28", by="Synthetic reviewer"),
                   dict(what=study, through=day, by="Synthetic reviewer")]
        run = self.trained(plan={"earlier_looks": earlier, "attempts_elsewhere": dict(count=2, note="Earlier research.")})
        agree(self.state, run)
        rows = [grid("paired", 1, what=row["what"], rows_through=row["through"], step_id=f"sample-{i}")
                for i, row in enumerate(earlier)]
        self.told(entries=rows)
        for submitted in ([], [rows[-1]], rows[::-1]):
            if submitted:
                self.told(entries=submitted)
            found = self.check()
            self.assertFalse(found["ready"])
            blocker, = [b for b in found["blockers"] if b["code"] == "earlier_look"]
            evidence = blocker["evidence"]
            self.assertEqual(evidence["number_of_looks"], 1)
            self.assertEqual(evidence["number_of_reports"], 2)
            self.assertIn("1 earlier look", found["screen"])
            self.assertNotIn("2 earlier looks", found["screen"])
            self.assertIn(day, blocker["fix"])
            self.assertEqual([r["source"] for r in evidence["looks"]], ["plan", "log"])
            self.assertEqual(evidence["looks"][0]["by"], "Synthetic reviewer")
            self.assertEqual(evidence["looks"][1]["step_id"], "sample-1")
        self.assertEqual(self.packet()["log"], rows)

    def underdeclared(self, found):
        self.assertFalse(found["ready"])
        self.assertEqual(found["power"]["tries"], 8)
        self.assertTrue(any(b["code"] == "unreported_attempts" and b["evidence"].get("shown", {}).get("log") == 7
                            for b in found["blockers"]), found["blockers"])

    def test_separate_names_require_all_trials_when_batched(self):
        self.start(5)
        self.underdeclared(self.add(self.first, self.second))

    def test_separate_names_require_all_trials_across_attachments(self):
        self.start(5)
        self.add(self.first)
        self.underdeclared(self.add(self.second))

    def test_separate_names_require_all_trials_across_training_runs(self):
        self.start(5)
        self.add(self.first)
        self.at.training = self.op("study", parent=self.at.order, dataset_id=self.at.name)["run_id"]
        agree(self.state, self.at.training)
        self.underdeclared(self.add(self.second))
        self.assertEqual(self.packet()["log"], [self.first, self.second])

    def test_a_new_experiment_preserves_the_numbers_of_steps_already_reviewed(self):
        self.start(10)
        other = grid("A", 3, what="Compared the sampling windows.")
        before = self.add(self.first, other)
        after = self.add(self.second)
        self.assertTrue(after["ready"], after["blockers"])
        self.assertEqual(after["logged_variants"][:2], before["logged_variants"])
        self.assertEqual(self.packet()["log"], [self.first, other, self.second])

    def packet(self):
        return readiness.review_packet(self.state, self.at.training)

    def test_full_and_partial_retries_in_any_order_preserve_the_persons_decision(self):
        self.start()
        before = self.add(self.first, self.second)
        self.assertTrue(before["ready"], before["blockers"])
        for rows in [(self.second,), (self.second, self.first), (self.first,), (self.first, self.second)]:
            with self.subTest(rows=rows):
                after = self.add(*rows)
                self.assertTrue(after["ready"], after["blockers"])
                self.assertEqual(after["readiness_sha256"], before["readiness_sha256"])
                self.assertEqual(after["logged_variants"], before["logged_variants"])
                self.assertEqual(after["power"]["tries"], 8)
        self.assertEqual(self.packet()["log"], [self.first, self.second])

    def test_reordered_correction_updates_only_its_own_group_and_stays_visible(self):
        self.start(8)
        self.add(self.first, self.second)
        updated = grid("A", 3)
        found = self.add(self.second, updated)
        self.assertTrue(found["ready"], found["blockers"])
        self.assertEqual(found["power"]["tries"], 9)
        changes = next(w["evidence"]["changed"] for w in found["warnings"] if w["code"] == "earlier_work_changed")
        self.assertEqual(changes, [{"before": self.first, "now": updated}])
        self.assertEqual(self.packet()["log"], [updated, self.second])
        with self.assertRaises(ValueError):
            self.add(grid("C", 1), self.second, self.first)
        self.assertEqual(self.packet()["log"], [updated, self.second])

    def test_identical_descriptions_can_name_separate_grids(self):
        self.start()
        a, b = grid("same", 2, step_id="trial-A"), grid("same", 5, True, step_id="trial-B")
        self.add(a)
        before = self.add(b)
        self.assertTrue(before["ready"], before["blockers"])
        self.assertEqual(before["power"]["tries"], 8)
        self.assertEqual([v["step_id"] for v in before["logged_variants"]], ["trial-A", "trial-B"])
        self.assertIn("trial-B", before["screen"])
        for rows in [(b, a), (a,), (b,)]:
            self.assertEqual(self.add(*rows)["readiness_sha256"], before["readiness_sha256"])
        for wrong in [dict(a, design="other"), dict(a, what="Other work"), dict(a, at="2011-08-12"),
                      dict(b, variants_tried=4), dict(b, kept_best=False)]:
            with self.subTest(wrong=wrong), self.assertRaises(ValueError) as refused:
                self.add(wrong)
            self.assertEqual(described(refused.exception)["code"], "log_invalid")
        self.assertEqual(self.packet()["log"], [a, b])
        held = self.open_it()
        opened = self.op("show", run=held)["opening"]
        self.assertEqual(opened["logged_variants"], before["logged_variants"])

    def test_an_identified_change_is_visible_in_a_new_training_run(self):
        self.start(8)
        a, b = grid("same", 2, step_id="fit-1"), grid("same", 5, True, step_id="fit-2")
        self.add(a, b)
        self.at.training = self.op("study", parent=self.at.order, dataset_id=self.at.name)["run_id"]
        agree(self.state, self.at.training)
        updated = dict(a, variants_tried=3)
        found = self.add(b, updated)
        self.assertTrue(found["ready"], found["blockers"])
        self.assertEqual(found["power"]["tries"], 9)
        self.assertEqual(self.packet()["log"], [updated, b])
        self.assertIn("earlier_work_changed", self.codes(found, "warnings"))

    def test_an_ambiguous_batch_needs_ids_and_never_partly_commits(self):
        self.start()
        a, b = grid("same", 2), grid("same", 5, True)
        with self.assertRaisesRegex(ValueError, "step_id"):
            self.add(a, b)
        self.assertIsNone(self.packet()["log"])
        with self.assertRaisesRegex(ValueError, "step_id"):
            self.add(dict(a, step_id="one"), dict(b, step_id="one"))
        self.assertIsNone(self.packet()["log"])
        found = self.add(dict(a, step_id="one"), dict(b, step_id="two"))
        self.assertTrue(found["ready"], found["blockers"])

    def test_step_ids_cannot_be_empty_invisible_or_detached_from_a_count(self):
        self.start()
        for row in [dict(self.first, step_id=bad) for bad in ("", " 1", "a\nb", "a*b", "x"*129, None, True, {})] + [
                dict(LOG[0], step_id="1")]:
            with self.subTest(row=row), self.assertRaises(ValueError) as refused:
                self.add(row)
            self.assertEqual(described(refused.exception)["code"], "log_invalid")
        self.assertIsNone(self.packet()["log"])

    def test_cost_source_is_preserved_through_both_decisions_and_opening(self):
        source = 'Desk*Alpha `cash` "Q" & <test>'
        self.start(source=source)
        found = self.add(self.first, self.second)
        self.assertTrue(found["ready"], found["blockers"])
        brief = self.at.draft["output"]["brief"]
        for screen in (plan.markdown(brief["evidence_plan"], brief), found["screen"]):
            self.assertIn(json.dumps(source), screen)
        held = self.open_it()
        stored = self.op("show", run=held)["opening"]["approved_terms"]
        self.assertEqual(stored, found["approved_terms"])
        self.assertIn(json.dumps(source), next(row["description"] for row in stored if row["label"] == "Cost"))


class CostNames(unittest.TestCase):
    def test_group_and_source_boundaries_are_unambiguous(self):
        groups = [["ABC*"], ["ABC"], ["X, Y"], ["X", "Y"], ['X", "Y'], ["X `Y`"], ["X  Y"], ["X Y"],
                  ["X \\u0020Y"], ["all"], "all", ["short"], "short"]
        sources = ["Desk*Alpha", "Desk Alpha", "Desk  Alpha", "Desk``Alpha", "Desk · Alpha", 'Desk"Alpha', "Desk \\u0020Alpha"]
        for surface in (plan.terms, plan.markdown):
            values = [str(surface(stated(study_type="portfolio", costs=[quote(s, g)]))) for s in sources for g in groups]
            self.assertEqual(len(set(values)), len(values))


class LegacySteps(unittest.TestCase):
    @staticmethod
    def combine(*batches):
        history = [("run", "today", dict(log=rows, texts=None, cost_basis=None, nothing_to_add=False)) for rows in batches]
        return readiness._merged("run", history)["log"]

    def test_unstructured_steps_still_accept_a_later_design_label(self):
        before = LOG[0]
        after = dict(before, design="Design-A")
        self.assertEqual(self.combine([before], [after]), [after])

    def test_completing_an_old_entry_cannot_hide_a_seen_result(self):
        counted = grid("A", 1)
        old = {key: value for key, value in counted.items() if key not in ("variants_tried", "kept_best")}
        self.assertEqual(self.combine([old], [counted]), [counted])
        with self.assertRaisesRegex(ValueError, "seen result"):
            self.combine([old], [dict(counted, result_seen=False, variants_tried=0)])

    def test_older_duplicate_keys_allow_exact_retries_but_no_guessed_corrections(self):
        a, b = grid("A", 2), grid("A", 5, True)
        self.assertEqual(self.combine([a, b], [b], [b, a]), [a, b])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.combine([a, b], [grid("A", 6, True)])


class LookReports(unittest.TestCase):
    day = "2020-04-17"
    look = dict(what="Viewed observations.", through=day, by="Analyst")
    step = grid("paired", 1, what=look["what"], rows_through=day, at="2021-03-04", step_id="trial-A")

    def findings(self, looks, steps):
        order, rows, result = checks_support.events(23)
        plan = dict(earlier_looks=looks, attempts_elsewhere=dict(count=len(steps), note="Earlier research."))
        context = checks_support.context(order, result, plan=plan, log=steps)
        return [item for item in checks.blockers(checks.run(order, rows, result, context=context))
                if item["code"] == "earlier_look" and "number_of_looks" in item["evidence"]]

    def evidence(self, looks, steps):
        found, = self.findings(looks, steps)
        return found["evidence"]

    def test_one_plan_report_does_not_erase_separate_step_ids_or_times(self):
        for other in (dict(self.step, step_id="trial-B"), dict(self.step, step_id="trial-C", at="2021-03-05")):
            for rows in ([self.step, other], [other, self.step]):
                with self.subTest(rows=rows):
                    found, = self.findings([self.look], rows)
                    data = found["evidence"]
                    self.assertEqual((data["number_of_looks"], data["number_of_reports"]), (2, 3))
                    self.assertIn("at least 2 earlier looks", found["statement"].lower())
                    self.assertEqual([item["step_id"] for item in data["looks"] if item["source"] == "log"],
                                     [row["step_id"] for row in rows])

    def test_repeated_reports_can_only_overlap_one_to_one_across_sources(self):
        plans = [self.look, dict(self.look, by="Another analyst")]
        steps = [dict(self.step, step_id=f"grid-{i}") for i in range(3)]
        for p, n in [(2, 0), (0, 3), (2, 1), (2, 2), (2, 3)]:
            with self.subTest(plan=p, log=n):
                data = self.evidence(plans[:p], steps[:n])
                self.assertEqual(data["number_of_looks"], max(p, n))
                self.assertEqual(data["number_of_reports"], p + n)
                self.assertEqual(len(data["looks"]), p + n)
                self.assertEqual(data["number_of_looks_is_minimum"], bool(p and n))

    def test_different_words_or_last_dates_do_not_match(self):
        for change in (dict(what="Viewed observations"), dict(what="Viewed Observations."), dict(rows_through="2020-04-18")):
            with self.subTest(change=change):
                found = self.evidence([self.look], [dict(self.step, **change)])
                self.assertEqual(found["number_of_looks"], 2)
                self.assertFalse(found["number_of_looks_is_minimum"])

    def test_disclosure_matches_by_last_data_day_even_without_a_seen_result(self):
        viewed = dict(self.step, rows_through=self.day + "T11:30:00+00:00", result_seen=False, variants_tried=0)
        found = self.evidence([self.look], [viewed])
        self.assertEqual(found["number_of_looks"], 1)
        self.assertEqual(found["looks"][1]["rows_through"], viewed["rows_through"])
        self.assertFalse(found["looks"][1]["result_seen"])

    def test_unknown_last_date_still_blocks_and_cannot_be_filled_from_the_plan(self):
        missing = dict(self.step, rows_through=None)
        found = self.evidence([self.look], [missing])
        self.assertEqual(found["number_of_looks"], 1)
        self.assertEqual(found["number_of_reports"], 1)
        self.assertEqual(found["without_a_date"][0]["step_id"], missing["step_id"])
        self.assertEqual(self.evidence([], [missing])["number_of_looks"], 0)
        self.assertEqual(self.findings([dict(self.look, through=checks_support.CUTOFF)],
                                       [dict(self.step, rows_through=checks_support.CUTOFF)]), [])

    def test_pairing_is_per_event_before_the_evidence_display_limit(self):
        plans = [dict(self.look, what=f"Event {i}") for i in range(checks.SHOWN + 2)]
        steps = [dict(self.step, what=plans[-1]["what"], step_id=f"grid-{i}") for i in range(4)]
        found = self.evidence(plans, steps)
        self.assertEqual(found["number_of_looks"], len(plans) + 3)
        self.assertEqual(found["number_of_reports"], len(plans) + 4)
        self.assertEqual(len(found["looks"]), checks.SHOWN)

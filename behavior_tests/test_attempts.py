"""Every attempt is counted, and the count stands beside a validated result."""
from collections import Counter
from contextlib import closing
from datetime import date, timedelta
from hashlib import sha256
from html import escape
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

from holdout_fixtures import CUTOFF, ROOT, Desk, JournalCase, dump, known
from daily import reflection, service
from kit import attempts, authority, engine, interpretations, protocol, retrieval, views
from kit.store import Journal, encode
import review_http

REQUEST = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
LATER = ("2025-02-03", "2025-02-04", "2025-02-05")
NEXT = ("2025-03-03", "2025-03-04", "2025-03-05")
SPRING = ("2025-01-13", "2025-01-14", "2025-01-15")


def lock(dataset, **changes):
    """A protocol that the planted events can meet. A test changes one field at a time."""
    return {"family": "Index additions", "primary_measure": REQUEST["metric"], "baseline": REQUEST["benchmark"], "folds": {"count": 2},
            "embargo": {"days": 0, "basis": "Each event closes on its own day."}, "costs": "0.10", "minimum_sample": 1,
            "limits": {"mean_excess_change": {"minimum": 0.1}}, "trial_budget": 5, "stopping_rule": "Stop after one holdout run.",
            "final_holdout": {"dataset_id": dataset, "after": CUTOFF}, **changes}


def recount(state, run_id):
    """Count a family again from the raw tables with other code: merge groups of attempts until none share a key."""
    tables = dump(state)
    rows = tables["journal.sqlite3:attempts"]
    groups = [({row[0]}, {key for key, seq in tables["journal.sqlite3:attempt_keys"] if seq == row[0]}) for row in rows]
    merged = True
    while merged:
        merged = False
        for one in groups:
            for other in groups:
                if one is not other and one[1] & other[1]:
                    groups = [group for group in groups if group is not one and group is not other] + [(one[0] | other[0], one[1] | other[1])]
                    merged = True
                    break
            if merged:
                break
    wanted = next(row[0] for row in rows if row[1] == run_id)
    family = next(group[0] for group in groups if wanted in group[0])
    ended = {event[1]: json.loads(event[4])["ending"] for event in tables["journal.sqlite3:attempt_events"] if event[3] == "ended"}
    endings = Counter()
    for seq, _, _, source, record in rows:
        if seq in family:
            endings["declared" if source == "declared" else ended.get(seq, "open")] += (json.loads(record).get("count") or 1) if source == "declared" else 1
    return sum(endings.values()), {name: number for name, number in endings.items() if number}


class AttemptCase(JournalCase):
    def raw(self, statement, values=()):
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
            return db.execute(statement, values).fetchall()

    def without_triggers(self, *statements):
        """What someone with the file and a database tool can do."""
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute(f'DROP TRIGGER "{name}"')
            for statement, values in statements:
                db.execute(statement, values)

    def forget(self):
        """Make the journal one from before the register."""
        with closing(sqlite3.connect(self.desk.state / "journal.sqlite3")) as db, db:
            for name in ("attempt_keys", "attempt_events", "attempts"):
                db.execute(f"DROP TABLE {name}")

    def assess(self, run=None, **options):
        before = dump(self.desk.state)
        found = attempts.assess(self.desk.state, **({"run_id": run["run_id"]} if run else {}), **options)
        self.assertEqual(dump(self.desk.state), before, "an assessment changed the state")
        shown = {name: number for name, number in found["history"]["by_ending"].items() if number}
        self.assertEqual(sum(shown.values()), found["history"]["raw_attempts"])
        if run and not any(gap["kind"].startswith(("unregistered", "missing", "unreadable")) for gap in found["history"]["gaps"]):
            total, endings = recount(self.desk.state, run["run_id"])
            shown["open"] = shown.pop("aborted", 0) + shown.pop("unfinished", 0)
            endings["open"] = endings.pop("open", 0) + endings.pop("aborted", 0)
            self.assertEqual((found["history"]["raw_attempts"], shown), (total, endings))
        return found

    def gaps(self, found):
        return {gap["kind"]: gap["count"] for gap in found["history"]["gaps"]}

    def finding(self, run):
        found, = interpretations.recall(self.desk.state, run_id=run["run_id"])["findings"]
        return found


class Register(AttemptCase):
    def test_an_attempt_is_stored_before_any_row_is_read(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.split("a")
        seen, original = [], engine.study_inputs

        def look(*args, **options):
            seen.append(self.raw("SELECT a.id, r.status FROM attempts a JOIN runs r ON r.id=a.id"))
            return original(*args, **options)
        with patch.object(engine, "study_inputs", look):
            run = self.desk.study(order, "a")
        self.assertEqual(seen, [[(run["run_id"], "running")]])

    def test_the_record_holds_what_was_tried(self):
        self.real("a", known("A"))
        order = self.desk.order(typed=CUTOFF, protocol=lock("a"))
        self.desk.split("a")
        run = self.desk.study(order, "a", variation_reason="A first look.")
        entry, = self.assess(run)["attempts"]
        self.assertEqual((entry["attempt_id"], entry["ending"], entry["datasets"], entry["partition"]), (run["run_id"], "completed", ["a"], "training"))
        self.assertEqual(entry["reason"], {"text": "A first look.", "stated_by": "caller"})
        self.assertEqual(entry["split"]["training_through"], CUTOFF)
        for name in ("family", "brief_sha256", "universe", "direction", "design_sha256", "protocol_sha256", "parameters"):
            self.assertTrue(entry[name], name)
        self.assertTrue(entry["method"]["implementation_sha256"])
        self.assertEqual((entry["seed"], entry["models"], entry["parent_attempt"]), (None, [], None))

    def test_every_ending_is_kept(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.refused("study", parent=order, dataset_id="a")  # Not split yet, so no row was given out.
        self.desk.split("a")
        with patch("kit.study.analyze", side_effect=ValueError("planted")):
            self.desk.refused("study", parent=order, dataset_id="a")
        first = self.desk.study(order, "a")
        second = self.desk.study(order, "a")
        attempts.note(self.desk.state, first["run_id"], "discarded", "Person", "Wrong panel.")
        found = self.assess(second)
        self.assertEqual({name: number for name, number in found["history"]["by_ending"].items() if number}, {"refused": 1, "failed": 1, "completed": 2})
        self.assertEqual(found["history"]["discarded"], 1)
        self.assertEqual(found["attempts"][-1]["retry_of"], found["attempts"][1]["attempt_id"])
        self.assertEqual(found["attempts"][-1]["reason"]["text"], "Exact retry.")

    def test_nothing_can_be_changed_or_removed(self):
        self.real("a", known("A"))
        self.desk.holdout("a")
        for table in ("attempts", "attempt_events", "attempt_keys"):
            for statement in (f"DELETE FROM {table}", f"UPDATE {table} SET attempt=1" if table != "attempts" else "UPDATE attempts SET at=''",
                              *([] if table == "attempt_keys" else [f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}"])):
                with self.subTest(statement), self.assertRaises(sqlite3.IntegrityError):
                    self.raw(statement)

    def test_a_killed_process_stays_visible(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.split("a")
        code = ("import sys,time\nfrom unittest.mock import patch\nimport run\n"
                "def stop(*a, **k):\n    print('reading', flush=True)\n    time.sleep(120)\n"
                "with patch('kit.engine.study_inputs', stop): run.main(sys.argv[1:])")
        process = subprocess.Popen([sys.executable, "-B", "-c", code, "--state", str(self.desk.state), "--trace", "off", "study", order, "--dataset", "a"],
                                   cwd=ROOT, env=os.environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertEqual(process.stdout.readline().strip(), b"reading", process.poll())
            name, = self.raw("SELECT id FROM attempts")[0]
            self.assertEqual(self.assess({"run_id": name})["history"]["by_ending"]["unfinished"], 1)
        finally:
            process.kill()
            process.communicate(timeout=30)
        self.assertEqual(self.assess({"run_id": name})["history"]["by_ending"]["aborted"], 1)
        run = self.desk.study(order, "a")
        self.assertEqual(self.raw("SELECT json_extract(details, '$.ending') FROM attempt_events WHERE kind='ended' ORDER BY seq"), [("aborted",), ("completed",)])
        self.assertEqual(self.assess(run)["history"]["raw_attempts"], 2)

    def test_an_attempt_on_another_machine_stays_unfinished(self):
        self.assertFalse(attempts._died({"host": "elsewhere", "pid": 1, "started": "1"}))
        self.assertFalse(attempts._died(attempts._worker()))
        self.assertTrue(attempts._died({**attempts._worker(), "started": "1"}) or attempts._started(os.getpid()) == "unknown")

    def test_command_line_and_direct_calls_are_counted(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.split("a")
        self.assertEqual(self.race(["study", order, "--dataset", "a"])[0][0], 0)
        self.desk.study(order, "a")
        db = Journal(self.desk.state)
        with closing(db.db):
            name = db.start("engineering", "study", order, {"arguments": {"dataset_id": "a"}}, {})
            db.finish(name, "failed", {"error": "planted"}, {"status": "off"}, {"criteria": "study/v1", "verdict": "provisional_fail"})
        self.assertEqual(self.assess({"run_id": name})["history"]["raw_attempts"], 3)

    def test_two_processes_register_at_once(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.split("a")
        results = self.race(*[["study", order, "--dataset", "a"]] * 4)
        self.assertEqual([code for code, _ in results], [0] * 4, results)
        name, = self.raw("SELECT id FROM attempts ORDER BY seq DESC LIMIT 1")[0]
        found = self.assess({"run_id": name})
        self.assertEqual((found["history"]["raw_attempts"], found["history"]["exact_retries"], found["history"]["gaps"]), (4, 3, []))

    def test_a_study_that_cannot_be_registered_does_not_run(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.split("a")
        with patch.object(attempts, "register", side_effect=sqlite3.OperationalError("disk full")), patch.object(engine, "study_inputs") as read:
            with self.assertRaises(sqlite3.OperationalError):
                engine.operate(self.desk.state, "study", parent=order, dataset_id="a")
        read.assert_not_called()
        self.assertEqual(self.raw("SELECT COUNT(*) FROM runs WHERE action='study'"), [(0,)])

    def test_an_attempt_with_a_damaged_order_is_still_on_record(self):
        self.real("a", known("A"))
        order = self.desk.order()
        self.desk.split("a")
        self.without_triggers(("UPDATE runs SET output=json_set(output, '$.approved.specification', 'damaged') WHERE id=?", (order,)))
        self.desk.refused("study", parent=order, dataset_id="a")
        self.assertEqual(self.raw("SELECT json_extract(record, '$.unreadable_order') FROM attempts"), [(1,)])

    def test_an_exploratory_study_needs_nothing_new(self):
        self.real("a", known("A"))
        run = self.desk.holdout("a")
        stored = json.loads(self.raw("SELECT output FROM runs WHERE id=?", (run["run_id"],))[0][0])
        self.assertFalse({"attempts", "protocol"} & set(stored))
        self.assertEqual(self.assess(run)["assessment"]["decision"], "HOLD")


class Family(AttemptCase):
    def test_a_renamed_idea_stays_in_its_family(self):
        self.real("a", known("A"))
        self.real("b", known("B", SPRING, NEXT))
        self.desk.holdout("a")
        run = self.desk.holdout("b", "completely renamed")
        self.assertEqual(self.assess(run)["history"]["raw_attempts"], 4)

    def test_the_same_data_joins_two_designs(self):
        self.real("a", known("A"))
        self.real("copy", list(reversed(known("A"))))
        order = self.desk.order()
        self.desk.split("a")
        self.desk.study(order, "a")
        other = self.desk.order("second", universe="US-listed airlines", event_definition="Another event")
        self.desk.split("copy")
        run = self.desk.study(other, "copy")
        found = self.assess(run)
        self.assertEqual((found["history"]["raw_attempts"], len(found["family"]["ideas"])), (2, 2))

    def unrelated(self):
        self.real("a", known("A"))
        self.real("b", known("B", SPRING, NEXT))
        first = self.desk.holdout("a")
        second = self.desk.holdout("b", "second", universe="US-listed airlines", event_definition="Another event")
        self.assertEqual(self.assess(second)["history"]["raw_attempts"], 2, "the control is one family already")
        return first, second

    def test_a_person_can_link_and_nobody_can_unlink(self):
        first, second = self.unrelated()
        attempts.link(self.desk.state, first["run_id"], second["run_id"], "Person", "One idea in two markets.")
        self.assertEqual(self.assess(second)["history"]["raw_attempts"], 4)
        self.assertEqual([name for name in dir(attempts) if "unlink" in name or "remove" in name or "delete" in name], [])

    def test_a_shared_protocol_family_joins(self):
        self.real("a", known("A"))
        self.real("b", known("B", SPRING, NEXT))
        self.desk.holdout("a", protocol=lock("a"))
        run = self.desk.holdout("b", "second", universe="US-listed airlines", event_definition="Another event", protocol=lock("b", family="index  ADDITIONS"))
        self.assertEqual(self.assess(run)["history"]["raw_attempts"], 4)

    def test_declared_work_counts_and_is_called_unverifiable(self):
        self.real("a", known("A"))
        run = self.desk.holdout("a")
        idea, = self.assess(run)["family"]["ideas"]
        attempts.declare(self.desk.state, idea, 37, "Person", "Notebook tries in spring.")
        found = self.assess(run)
        self.assertEqual((found["history"]["raw_attempts"], found["history"]["by_ending"]["declared"]), (39, 37))
        self.assertIn("Jarvis cannot check", found["statement"])
        attempts.declare(self.desk.state, idea, None, "Person", "More of them.")
        self.assertEqual(self.gaps(self.assess(run)), {"declared_without_a_count": 1})
        for count in (0, -1, True, 1.5, "3"):
            with self.subTest(count), self.assertRaises(ValueError):
                attempts.declare(self.desk.state, idea, count, "Person", "x")


class Gaps(AttemptCase):
    def setUp(self):
        super().setUp()
        self.real("a", known("A"))

    def test_an_old_journal_is_incomplete_and_never_zero(self):
        run = self.desk.holdout("a")
        self.forget()
        found = self.assess(run)
        self.assertEqual((found["history"]["raw_attempts"], self.gaps(found)), (2, {"unregistered_studies": 2}))
        self.assertEqual(found["history"]["status"], "incomplete")
        self.assertTrue(found["statement"].startswith("At least 2 attempts"))
        self.assertIn("never registered", self.desk.validate(run))

    def test_an_old_conclusion_reads_as_before_with_the_number_beside_it(self):
        run = self.desk.holdout("a")
        self.assertEqual(self.desk.validate(run), "validated")
        self.forget()
        with closing(sqlite3.connect(self.desk.state / "interpretations.sqlite3")) as db, db:
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute(f'DROP TRIGGER "{name}"')
            table, = [name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'") if name.startswith("interp")]
            columns = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for column in columns:
                db.execute(f"UPDATE {table} SET {column}=json_remove({column}, '$.attempts') WHERE json_valid({column}) AND json_type({column})='object'")
        finding = self.finding(run)
        self.assertEqual(finding["conclusion"], "validated")
        self.assertIn("At least 2 attempts", finding["attempts_note"])

    def test_a_dropped_attempt_is_missed(self):
        run = self.desk.holdout("a")
        self.assertEqual(self.desk.validate(run), "validated")
        extra = self.desk.study(self.raw("SELECT parent FROM runs WHERE id=?", (run["run_id"],))[0][0], "a", "holdout")["run_id"]
        seq, = self.raw("SELECT seq FROM attempts WHERE id=?", (extra,))[0]
        self.without_triggers(("DELETE FROM attempt_keys WHERE attempt=?", (seq,)), ("DELETE FROM attempts WHERE seq=?", (seq,)))
        found = self.assess(run)
        self.assertEqual(self.gaps(found), {"unregistered_studies": 1, "missing_entries": 1})
        self.assertEqual(found["history"]["raw_attempts"], 3)
        self.without_triggers(("DELETE FROM events WHERE run_id=?", (extra,)), ("DELETE FROM runs WHERE id=?", (extra,)))
        self.assertEqual(self.gaps(self.assess(run)), {"missing_entries": 1, "looks_without_a_study": 1})

    def test_a_removed_study_is_missed(self):
        run = self.desk.holdout("a")
        first, = self.raw("SELECT id FROM attempts ORDER BY seq LIMIT 1")[0]
        self.without_triggers(("DELETE FROM events WHERE run_id=?", (first,)), ("DELETE FROM runs WHERE id=?", (first,)))
        self.assertEqual(self.gaps(self.assess(run)), {"missing_runs": 1, "looks_without_a_study": 1})

    def test_a_validated_result_whose_attempts_vanish_no_longer_verifies(self):
        order = self.desk.order(typed=CUTOFF)
        self.desk.split("a")
        self.desk.study(order, "a")  # Nothing else rests on this one.
        self.desk.freeze(self.desk.study(order, "a"))
        run = self.desk.study(order, "a", "holdout")
        self.assertEqual(self.desk.validate(run), "validated")
        first, = self.raw("SELECT id FROM attempts ORDER BY seq LIMIT 1")[0]
        self.assertEqual(self.finding(run)["conclusion"], "validated")
        self.without_triggers(("DELETE FROM attempt_keys WHERE attempt=1", ()), ("DELETE FROM attempts WHERE seq=1", ()), ("DELETE FROM events WHERE run_id=?", (first,)),
                              ("DELETE FROM runs WHERE id=?", (first,)))
        self.assertNotEqual(self.finding(run).get("conclusion"), "validated")

    def test_a_missing_exposure_register_is_a_gap(self):
        self.own_register()
        run = self.desk.holdout("a")
        (self.desk.state / "exposure.sqlite3").unlink()
        self.assertEqual(self.gaps(self.assess(run)), {"looks_not_checked": 1})

    def test_looks_from_another_journal_are_a_gap(self):
        self.share_register()
        run = self.desk.holdout("a")
        self.assertEqual(self.gaps(self.assess(run)), {})
        Desk(self.root / "other").holdout("a")
        self.assertEqual(self.gaps(self.assess(run)), {"looks_without_a_study": 2})

    def test_unrelated_looks_in_a_shared_register_are_not(self):
        self.share_register()
        self.real("b", known("B", SPRING, NEXT))
        run = self.desk.holdout("a")
        Desk(self.root / "other").holdout("b")
        self.assertEqual(self.gaps(self.assess(run)), {})


class Locked(AttemptCase):
    def setUp(self):
        super().setUp()
        self.real("a", known("A"))

    def locked(self, name="a", idea="first", **changes):
        return self.desk.holdout(name, idea, protocol=lock(name, **changes))

    def hold(self, run, words):
        found = self.assess(run)
        self.assertEqual(found["assessment"]["decision"], "HOLD")
        self.assertRegex(" ".join(found["assessment"]["reasons"]), words)
        self.assertRegex(self.desk.validate(run), words)

    def test_a_study_that_meets_its_limits_is_validated_with_the_number(self):
        run = self.locked()
        found = self.assess(run)
        self.assertEqual((found["assessment"]["decision"], found["assessment"]["reasons"]), ("limits met", []))
        self.assertEqual(self.desk.validate(run), "validated")
        self.assertIn("2 attempts on record", self.finding(run)["attempts_note"])
        self.assertIn("limits met", self.finding(run)["attempts_note"])

    def test_the_protocol_is_approved_with_the_brief(self):
        one, two = (self.desk.draft(name, typed=CUTOFF, protocol=lock("a", trial_budget=budget)) for name, budget in (("first", 5), ("second", 6)))
        self.assertIn(attempts.digest(lock("a")), protocol.markdown(one["output"]["brief"]["protocol"]))
        self.assertNotEqual(one["output"]["brief_sha256"], two["output"]["brief_sha256"])
        self.assertNotIn("protocol", self.desk.draft("third")["output"]["brief"])

    def test_the_reviewer_can_read_every_field(self):
        brief = self.desk.draft(typed=CUTOFF, protocol=lock("a", folds=None))["output"]["brief"]
        data = {"request": {"brief": brief, "draft_id": "0" * 32, "brief_sha256": attempts.digest(brief), "readiness": "review"}, "prior_request": None,
                "status": "pending", "feedback": None}
        page = review_http.review_page(data, "token", encode, "Reviewer").split("<details>")[0]
        for label, words in protocol.lines(brief["protocol"]):
            self.assertIn(f"<dt>{label}</dt><dd>{escape(words)}</dd>", page)
        self.assertIn("Not decided. This leads to HOLD", page)

    def test_every_undecided_field_gives_hold(self):
        for number, name in enumerate(protocol.FIELDS):
            with self.subTest(name):
                desk, self.desk = self.desk, Desk(self.root / f"state-{number}")
                self.share_register(f"state-{number}")
                self.hold(self.locked(**{name: None}), name.replace("trial_budget", "raw_attempts").replace("minimum_sample", "holdout_sample"))
                self.desk = desk

    def test_a_budget_overrun_gives_hold(self):
        self.hold(self.locked(trial_budget=1), "raw_attempts")

    def test_failures_and_retries_use_the_budget(self):
        order = self.desk.order(typed=CUTOFF, protocol=lock("a", trial_budget=3))
        self.desk.split("a")
        with patch("kit.study.analyze", side_effect=ValueError("planted")):
            self.desk.refused("study", parent=order, dataset_id="a")
        self.desk.study(order, "a")
        self.desk.freeze(self.desk.study(order, "a"))
        self.hold(self.desk.study(order, "a", "holdout"), "raw_attempts")

    def test_a_limit_that_cannot_apply_gives_hold_with_the_reason(self):
        run = self.locked(limits={"deflated_sharpe": {"minimum": 0.95}, "probability_of_overfitting": {"maximum": 0.1}})
        self.hold(run, "not the return of a strategy")
        self.assertEqual(self.assess(run)["diagnostics"]["deflated_sharpe"]["status"], "inapplicable")

    def test_a_holdout_that_is_not_shown_to_be_new_gives_hold(self):
        self.real("b", known("B"))  # Other names for events on the same days with the same numbers.
        self.desk.holdout("a")
        found = self.assess(self.locked("b", "second"))
        self.assertEqual(found["assessment"]["decision"], "HOLD")
        self.assertIn("not shown to be new", " ".join(found["assessment"]["reasons"]))

    def test_the_named_holdout_is_the_only_one(self):
        self.real("b", known("B", SPRING, NEXT))
        self.hold(self.desk.holdout("a", protocol=lock("b")), "did not use the final holdout")

    def test_an_accepted_gap_is_accepted_up_to_its_size(self):
        self.real("b", known("B", SPRING, NEXT))
        self.desk.holdout("a")
        self.forget()
        for size, idea in ((1, "second"), (2, "third")):
            with self.subTest(size):
                state = self.root / f"copy-{size}"
                state.mkdir()
                for path in self.desk.state.iterdir():
                    if path.is_file():
                        (state / path.name).write_bytes(path.read_bytes())
                before, self.desk = self.desk, Desk(state)
                self.share_register(f"copy-{size}")
                run = self.locked("b", idea, accepted_gaps=[{"kind": "unregistered_studies", "count": size, "reason": "Run before the register."}])
                if size == 1:
                    self.hold(run, "unregistered_studies")
                else:
                    self.assertEqual(self.desk.validate(run), "validated")
                    self.assertIn("incomplete", self.finding(run)["attempts_note"])
                self.desk = before

    def test_a_limit_changed_after_a_result_is_a_new_exploration(self):
        self.real("b", known("B", SPRING, NEXT))
        order = self.desk.order(typed=CUTOFF, protocol=lock("a"))
        self.desk.split("a")
        self.desk.study(order, "a")
        changed = self.desk.order("second", typed=CUTOFF, protocol=lock("a", limits={"mean_excess_change": {"minimum": 0.01}}))
        self.desk.freeze(self.desk.study(changed, "a"))
        run = self.desk.study(changed, "a", "holdout")
        self.hold(run, "changed after a result")
        change, = self.assess(run)["protocol"]["changed_after_results"]
        self.assertEqual([item["field"] for item in change["changes"]], ["limits"])
        fresh = self.locked("b", "third", limits={"mean_excess_change": {"minimum": 0.01}})
        found = self.assess(fresh)
        self.assertEqual((found["assessment"]["decision"], found["history"]["raw_attempts"]), ("limits met", 5))
        self.assertGreater(found["protocol"]["results_seen_before_the_lock"], 0)

    def test_folds_list_every_removed_row(self):
        self.real("a", known("A", tuple(f"2025-01-{day:02}" for day in range(6, 18))))
        run = self.locked(embargo={"days": 1, "basis": "News lingers for a day."})
        folds = self.assess(run)["folds"]
        removed = [row for fold in folds["folds"] for row in fold["removed"]]
        self.assertTrue(removed)
        self.assertEqual(len(removed), folds["rows_removed"])
        self.assertTrue(all(row["reason"] and row["id"].startswith("A-") for row in removed))

    def test_a_malformed_or_contradicting_protocol_is_refused(self):
        for changes, words in (({"trial_budget": 0}, "trial_budget"), ({"limits": {"luck": {"minimum": 1}}}, "limits"), ({"limits": {}}, "limits"),
                               ({"surprise": 1}, "surprise"), ({"embargo": {"days": 1}}, "embargo"), ({"accepted_gaps": [{"kind": "all", "count": 1, "reason": "x"}]}, "accepted_gaps"),
                               ({"limits": {"deflated_sharpe": {"minimum": float("nan")}}}, "limits")):
            with self.subTest(changes), self.assertRaisesRegex(ValueError, words):
                protocol.validate(lock("a", **changes))
        self.assertRegex(self.desk.refused("framing", request={**REQUEST, "protocol": lock("a", trial_budget=0)}, operation_id="bad", topic="index-options"), "trial_budget")
        missing = lock("a")
        del missing["folds"]
        with self.assertRaisesRegex(ValueError, "folds"):
            protocol.validate(missing)
        draft = self.desk.draft(protocol=lock("a", minimum_sample=9))
        approved = self.desk.do("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST")
        self.assertRegex(self.desk.refused("order", parent=approved["run_id"]), "minimum_sample")


class Unlocked(AttemptCase):
    def setUp(self):
        super().setUp()
        self.real("a", known("A"))

    def test_one_design_can_still_be_validated(self):
        run = self.desk.holdout("a")
        self.assertEqual(self.desk.validate(run), "validated")
        self.assertIn("No protocol was locked", self.finding(run)["attempts_note"])

    def test_a_winner_picked_from_several_designs_is_refused(self):
        order = self.desk.order(typed=CUTOFF, validation_criteria={"min_sample_size": 1, "mean_excess_above": "0.2"})
        self.desk.split("a")
        self.desk.study(order, "a")
        order = self.desk.order("second", typed=CUTOFF)
        self.desk.freeze(self.desk.study(order, "a"))
        self.assertRegex(self.desk.validate(self.desk.study(order, "a", "holdout")), "picked from a search")

    def test_declared_work_needs_a_locked_protocol(self):
        run = self.desk.holdout("a")
        idea, = self.assess(run)["family"]["ideas"]
        attempts.declare(self.desk.state, idea, 1, "Person", "One notebook try.")
        self.assertRegex(self.desk.validate(run), "outside Jarvis were declared")

    def test_leaving_the_protocol_out_does_not_lift_it(self):
        self.real("b", known("B", SPRING, NEXT))
        self.desk.holdout("a", protocol=lock("a"))
        self.assertRegex(self.desk.validate(self.desk.holdout("b", "second")), "does not lift")


def panel(number, good=True):
    """Three training and three holdout days that no other number has, with their own names and amounts."""
    first, second = date(2024, 1, 8) + timedelta(days=7 * number), date(2025, 2, 3) + timedelta(days=7 * number)
    change = 1.5 + number / 100 if good else -1.5 - number / 100
    return known(f"W{number}", *([str(day + timedelta(days=step)) for step in range(3)] for day in (first, second)),
                 iv_before=lambda row, day: str(20 + number), iv_after=lambda row, day: f"{20 + number + change + row / 1000:.4f}",
                 control_iv_change=lambda row, day: f"0.0{number + 1}")


def judged(state, run_id):
    """Count the other holdouts again from the raw runs: (evaluated, missed). One per dataset, because each test uses new data for each."""
    runs = {row[0]: row for row in dump(state)["journal.sqlite3:runs"]}
    found = {}
    for row in runs.values():
        values = [json.loads(item) if isinstance(item, str) and item[:1] == "{" else {} for item in row]
        result = next((value for value in values if "training_run_id" in value and "mean_excess_change" in value), None)
        if result is None:
            continue
        parent, = (runs[item] for item in row[1:] if isinstance(item, str) and item in runs)
        brief = next(json.loads(item)["approved"] for item in parent if isinstance(item, str) and '"approved"' in item[:100000] and item[:1] == "{")
        rule = brief["validation_criteria"]
        found[row[0]] = (result["n"] >= rule["min_sample_size"] and float(result["mean_excess_change"]) > float(rule["mean_excess_above"])
                         and float(result["mean_excess_change"]) > float(brief["round_trip_cost"]))
    del found[run_id]
    return len(found), sum(not met for met in found.values())


class Contradictions(AttemptCase):
    """What the other holdouts say, and the rule for a result without a protocol."""
    def several(self, count, good, *, design=lambda number: {}, holdout=lambda number: True, **options):
        """One holdout for each dataset. The last one is returned."""
        for number in range(count):
            self.real(f"d{number}", panel(number, good(number)))
            order = self.desk.order(f"idea {number}", typed=CUTOFF, **design(number), **options)
            self.desk.split(f"d{number}")
            run = self.desk.study(order, f"d{number}")
            if holdout(number):
                self.desk.freeze(run)
                run = self.desk.study(order, f"d{number}", "holdout")
        return run

    def others(self, run):
        """The raw attempts beside one dataset, the last."""
        return {row[0] for row in self.raw("SELECT id FROM attempts WHERE json_extract(record, '$.datasets[0]') != 'd' || ?", (str(self.last(run)),))}

    def last(self, run):
        return self.raw("SELECT substr(json_extract(record, '$.datasets[0]'), 2) FROM attempts WHERE id=?", (run["run_id"],))[0][0]

    def search(self, run):
        found = self.assess(run)
        self.assertEqual((found["history"]["other_holdouts"]["evaluated"], found["history"]["other_holdouts"]["did_not_meet_their_criteria"]),
                         judged(self.desk.state, run["run_id"]))
        return {item["kind"]: set(item["attempts"]) for item in found["protocol"]["search"]}

    def test_the_best_of_several_designs_on_different_data_is_refused(self):
        run = self.several(6, lambda number: number == 5, design=lambda number: {
            "round_trip_cost": f"0.1{number}", "validation_criteria": {"min_sample_size": 1, "mean_excess_above": f"0.1{number}"}})
        answer = self.desk.validate(run)
        self.assertRegex(answer, "10 attempts tried another design")
        self.assertRegex(answer, "5 other holdouts of this family were evaluated: 5 did not meet")
        self.assertEqual(self.search(run), {"another_design": self.others(run)})
        self.assertIn(next(iter(self.search(run)["another_design"])), " ".join(self.assess(run)["assessment"]["reasons"]))

    def test_other_designs_that_also_worked_are_still_a_search(self):
        run = self.several(3, lambda number: True, design=lambda number: {"round_trip_cost": f"0.1{number}"})
        self.assertRegex(self.desk.validate(run), "4 attempts tried another design")

    def test_a_design_that_failed_on_other_data_is_refused(self):
        run = self.several(6, lambda number: number == 5)
        self.assertRegex(self.desk.validate(run), "10 attempts used the same design on other data, and that holdout did not meet its criteria")
        self.assertEqual(self.search(run), {"contradicted": self.others(run)})

    def test_the_best_training_of_several_datasets_is_refused(self):
        run = self.several(6, lambda number: number == 5, holdout=lambda number: number == 5)
        self.assertRegex(self.desk.validate(run), "5 attempts used the same design on other data, and that holdout was never evaluated")
        self.assertEqual(self.search(run), {"training_only": self.others(run)})

    def test_a_design_confirmed_on_other_data_is_validated(self):
        run = self.several(3, lambda number: True)
        self.assertEqual(self.search(run), {})
        self.assertEqual(self.desk.validate(run), "validated")
        self.assertIn("2 other holdouts of this family were evaluated: 0 did not meet the criteria of their own brief, 2 did", self.finding(run)["attempts_note"])

    def test_another_cutoff_for_other_data_is_the_same_design(self):
        self.real("a", known("A"))
        self.real("b", known("B", LATER, NEXT))
        self.desk.holdout("a", cutoff=CUTOFF)
        self.assertEqual(self.desk.validate(self.desk.holdout("b", "second", cutoff="2025-02-20")), "validated")

    def test_repeats_and_failures_of_the_same_study_are_no_search(self):
        self.real("d0", panel(0))
        order = self.desk.order(typed=CUTOFF)
        self.desk.split("d0")
        with patch("kit.study.analyze", side_effect=ValueError("planted")):
            self.desk.refused("study", parent=order, dataset_id="d0")
        self.desk.study(order, "d0")
        self.desk.freeze(self.desk.study(order, "d0"))
        self.assertEqual(self.desk.validate(self.desk.study(order, "d0", "holdout")), "validated")

    def test_a_refused_attempt_that_never_got_data_is_no_search(self):
        self.real("d0", panel(0))
        self.desk.refused("study", parent=self.desk.order("other", round_trip_cost="0.2"), dataset_id="d0")
        run = self.desk.holdout("d0")
        self.assertEqual(self.assess(run)["history"]["by_ending"]["refused"], 1)
        self.assertEqual(self.desk.validate(run), "validated")

    def test_a_holdout_that_was_opened_and_gave_no_result_is_not_evidence(self):
        self.real("d0", panel(0))
        order = self.desk.opened("d0")
        with patch("kit.study.analyze", side_effect=ValueError("planted")):
            self.desk.refused("study", parent=order, dataset_id="d0", partition="holdout")
        self.real("d1", panel(1))
        run = self.desk.holdout("d1", "second")
        self.assertRegex(self.desk.validate(run), "2 attempts used the same design on other data, and that holdout gave no result")
        self.assertIn("1 more was opened and gave no result", self.assess(run)["statement"])
        self.desk.study(order, "d0", "holdout")
        self.assertEqual(self.desk.validate(run), "validated")

    def test_a_locked_result_shows_what_contradicts_it_everywhere(self):
        self.several(3, lambda number: False)
        self.real("d3", panel(3))
        run = self.desk.holdout("d3", "locked", protocol=lock("d3", trial_budget=20))
        self.assertEqual(self.desk.validate(run), "validated")
        note = "3 other holdouts of this family were evaluated: 3 did not meet the criteria of their own brief"
        finding = self.finding(run)
        self.assertIn(note, finding["attempts_note"])
        self.assertIn(note, finding["interpretation_history"][0]["attempts"]["statement"])
        self.assertEqual(finding["interpretation_history"][0]["attempts"]["other_holdouts"]["did_not_meet_their_criteria"], 3)
        self.assertIn(note, json.dumps(views.build_view(self.desk.state, run_ids=[run["run_id"]])))
        self.assertIn(note, self.assess(run)["statement"])


class ThenAndNow(AttemptCase):
    """A decision keeps the number it was made with, and the note says what holds now."""
    def setUp(self):
        super().setUp()
        self.real("d0", panel(0))

    def validated(self, **options):
        order = self.desk.order(typed=CUTOFF, **options)
        self.desk.split("d0")
        self.desk.freeze(self.desk.study(order, "d0"))
        run = self.desk.study(order, "d0", "holdout")
        self.assertEqual(self.desk.validate(run), "validated")
        return order, run

    def test_a_budget_passed_later(self):
        order, run = self.validated(protocol=lock("d0", trial_budget=2))
        before = self.finding(run)["attempts_note"]
        self.assertIn("limits met", before)
        self.assertNotIn("When this was recorded", before)
        for _ in range(4):
            self.desk.study(order, "d0")
        note = self.finding(run)["attempts_note"]
        self.assertTrue(note.startswith("When this was recorded: 2 attempts, limits met. Now: 6 attempts on record"), note)
        self.assertIn("6 attempts are above the locked budget of 2", note)
        self.assertNotIn("limits met", note.partition("Now:")[2])
        self.assertEqual((self.assess(run)["assessment"]["decision"], self.finding(run)["conclusion"]), ("HOLD", "validated"))

    def test_more_attempts_inside_the_budget(self):
        order, run = self.validated(protocol=lock("d0", trial_budget=5))
        self.desk.study(order, "d0")
        note = self.finding(run)["attempts_note"]
        self.assertRegex(note, "2 attempts, limits met. Now: 3 attempts .* limits met")
        self.assertEqual(self.assess(run)["assessment"]["decision"], "limits met")

    def test_outside_work_declared_later(self):
        _, run = self.validated()
        idea, = self.assess(run)["family"]["ideas"]
        attempts.declare(self.desk.state, idea, 40, "Person", "Notebook tries that were forgotten.")
        note = self.finding(run)["attempts_note"]
        self.assertTrue(note.startswith("When this was recorded: 2 attempts, and no protocol was locked"), note)
        self.assertIn("Now: 42 attempts", note)
        self.assertIn("It could not be recorded as validated now: attempts outside Jarvis were declared", note)

    def test_outside_work_declared_later_without_a_count(self):
        _, run = self.validated(protocol=lock("d0", trial_budget=5))
        idea, = self.assess(run)["family"]["ideas"]
        attempts.declare(self.desk.state, idea, None, "Person", "Nobody knows how many.")
        self.assertIn("1 declared without a count is not accepted", self.finding(run)["attempts_note"])
        self.assertEqual(self.assess(run)["assessment"]["decision"], "HOLD")

    def test_a_contradiction_found_later(self):
        _, run = self.validated()
        self.real("d1", panel(1, False))
        self.desk.holdout("d1", "second")
        note = self.finding(run)["attempts_note"]
        self.assertIn("1 did not meet the criteria of its own brief", note)
        self.assertIn("It could not be recorded as validated now: 2 attempts used the same design on other data", note)


class Related(AttemptCase):
    def two(self, **changes):
        self.real("d0", panel(0, False))
        self.real("d1", panel(1))
        return self.desk.holdout("d0"), self.desk.holdout("d1", "second", **changes)

    def test_a_related_idea_is_listed_and_not_joined(self):
        first, run = self.two(universe=REQUEST["universe"] + " members")
        found = self.assess(run)
        self.assertEqual(found["history"]["raw_attempts"], 2)
        self.assertIn("calls 1 saved idea related that is not counted here", found["statement"])
        idea, = found["related_ideas"]["ideas"]
        self.assertEqual((idea["attempts"], idea["profile_id"] in found["family"]["ideas"]), (2, False))
        self.assertEqual(self.desk.validate(run), "validated")
        finding = self.finding(run)
        self.assertEqual([item["profile_id"] for item in finding["interpretation_history"][0]["attempts"]["related_ideas"]], [idea["profile_id"]])
        self.assertIn("1 saved idea related", finding["attempts_note"])
        words = idea["link_command"].replace("NAME", "Person").replace("REASON", "Same").split()
        self.assertEqual(self.race(words[2:])[0][0], 0)
        found = self.assess(run)
        self.assertEqual((found["history"]["raw_attempts"], found["related_ideas"]["ideas"]), (4, []))
        note = self.finding(run)["attempts_note"]
        self.assertIn("1 did not meet", note)
        self.assertNotIn("saved idea related", note)

    def test_a_related_idea_without_an_attempt_has_nothing_to_link(self):
        self.real("d0", panel(0))
        self.desk.draft("other", universe=REQUEST["universe"] + " members")
        idea, = self.assess(self.desk.holdout("d0"))["related_ideas"]["ideas"]
        self.assertEqual((idea["attempts"], idea["link_command"]), (0, None))

    def test_an_idea_reworded_in_question_and_hypothesis_is_missed_and_the_answer_says_so(self):
        _, run = self.two(universe=REQUEST["universe"] + " members", hypothesis="Option prices move when an index adds a company.",
                          question="Do option prices move when an index adds a company?")
        related = self.assess(run)["related_ideas"]
        self.assertEqual((related["status"], related["ideas"]), ("checked", []))
        self.assertIn("can miss an idea whose question and hypothesis were both reworded", related["note"])


class Origins(AttemptCase):
    def test_the_model_calls_behind_an_idea_are_on_record(self):
        packet, replay = (json.loads((ROOT / "examples" / name).read_text(encoding="utf-8")) for name in ("packet.json", "discovery-replay.json"))
        asked = []

        class Scripted:
            model, url = "scripted-model", "http://127.0.0.1"

            def complete(self, stage, prompt, payload, schema):
                asked.append((stage, prompt))
                return replay["lead"] if stage == "lead" else replay["challenge"]
        with patch("kit.research.provider", Scripted):
            found = self.desk.do("discovery", packet=packet, fixture=None, topic="index-options")
        self.real("d0", panel(0))
        draft = self.desk.do("framing", from_run=found["run_id"], candidate="lead", operation_id="lead", topic="index-options", request=REQUEST)
        approved = self.desk.do("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST")
        order = self.desk.do("order", parent=approved["run_id"])["run_id"]
        self.desk.split("d0")
        run = self.desk.study(order, "d0")
        found_now = self.assess(run)
        self.assertEqual(len(asked), 2)
        # Hashed here with other code than the product's.
        expected = [{"run_id": found["run_id"], "stage": stage, "model": "scripted-model", "prompt_sha256": sha256(
            json.dumps(prompt, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()} for stage, prompt in asked]
        self.assertEqual(found_now["attempts"][0]["models"], expected)
        self.assertEqual(found_now["history"]["model_calls"], {"behind_these_attempts": 1, "that_led_to_no_attempt_here": 0})
        self.assertEqual(found_now["cutoff_cohort"]["models_on_record"], ["scripted-model"])
        with patch("kit.research.provider", Scripted):
            self.desk.do("discovery", packet=packet, fixture=None, topic="index-options")
        self.assertEqual(self.assess(run)["history"]["model_calls"]["that_led_to_no_attempt_here"], 1)

    def test_what_a_result_was_used_for(self):
        self.real("d0", panel(0))
        order = self.desk.order(typed=CUTOFF)
        self.desk.split("d0")
        with patch("kit.study.analyze", side_effect=ValueError("planted")):
            self.desk.refused("study", parent=order, dataset_id="d0")
        seen = self.desk.study(order, "d0")
        self.assertEqual({item["used_for_selection"] for item in self.assess(seen)["attempts"]}, {"not on record"})
        chosen = self.desk.study(order, "d0")
        self.desk.freeze(chosen)
        run = self.desk.study(order, "d0", "holdout")
        use = lambda: [item["used_for_selection"] for item in self.assess(run)["attempts"]]
        self.assertEqual(use(), ["not on record", "seen before the choice was frozen", "chosen", "not on record"])
        attempts.note(self.desk.state, run["run_id"], "used_for_selection", "Person", "Picked for the next idea.")
        self.assertEqual(use()[-1], "chosen")


class Shown(AttemptCase):
    def test_validated_never_stands_without_the_number(self):
        self.real("a", known("A"))
        run = self.desk.holdout("a")
        self.assertEqual(self.desk.validate(run), "validated")
        idea, = self.assess(run)["family"]["ideas"]
        state = self.desk.state
        status, = interpretations.recall(state, profile_id=idea)["profiles"]
        self.assertEqual((status["research_status"], self.bare(status, "2 attempts on record")), ("validated", []))
        repeated = self.desk.study(self.raw("SELECT parent FROM runs WHERE id=?", (run["run_id"],))[0][0], "a", "holdout")
        finding = self.finding(repeated)
        interpretations.record(state, operation_id="other", run_id=repeated["run_id"], conclusion="unsupported",
                               evidence_sha256=finding["evidence_sha256"], rationale="Seen again.", revisit="New data.")
        note = "3 attempts on record"
        for name, shown in {
                "daily": service.daily(state, operation_id="day"), "numbered idea": service.investigate(state, position=1),
                "review": reflection.review(state, operation_id="review"),
                "recall": interpretations.recall(state, profile_id=idea), "search": retrieval.search(state, query=REQUEST["question"], include_paused=True),
                "view of a run": views.build_view(state, run_ids=[run["run_id"]]), "view of an idea": views.build_view(state, profile_id=idea)}.items():
            with self.subTest(name):
                # A daily briefing lists the work and never the conclusion.
                self.assertEqual("validated" in json.dumps(shown, default=str), name not in ("daily", "numbered idea"))
                self.assertEqual(self.bare(shown, note), [])

    def bare(self, value, note, where=""):
        """Objects that say validated without the current number in them or in the object that holds them."""
        if isinstance(value, list):
            return [found for number, item in enumerate(value) for found in self.bare(item, note, f"{where}/{number}")]
        if not isinstance(value, dict):
            return []
        if any(isinstance(item, str) and note in item for item in value.values()):
            return []
        here = [where] if any(item == "validated" for item in value.values()) and note not in json.dumps(value, default=str) else []
        return here + [found for name, item in value.items() for found in self.bare(item, note, f"{where}/{name}")]


class Returns(AttemptCase):
    MEASURE = {"kind": "periodic_strategy_return", "unit": "fraction_of_capital", "net_of_costs": True, "capital_base": "Notional"}
    SETTINGS = {"minimum_observations": 30, "minimum_lags": 1, "blocks": 4, "sensitivity_blocks": [6], "metric": "sharpe"}

    def setUp(self):
        super().setUp()
        self.real("a", known("A"))
        self.run_ = self.desk.holdout("a", protocol=lock("a", returns=self.SETTINGS, trial_budget=20))
        idea, = self.assess(self.run_)["family"]["ideas"]
        self.declared = attempts.declare(self.desk.state, idea, 3, "Person", "Backtests elsewhere.")["attempt_id"]

    def series(self, count=3, name=None):
        import random
        rng = random.Random(7)
        return {"measure": self.MEASURE, "frequency": "daily", "selected": f"{name or self.declared}/1", "series": {
            f"{name or self.declared}/{k + 1}": [[f"2024-{m:02}-{d:02}", rng.gauss(0, 0.01)] for m in range(1, 7) for d in range(1, 21)] for k in range(count)}}

    def test_supplied_series_are_judged_against_every_attempt(self):
        found = self.assess(self.run_, returns=self.series())["diagnostics"]
        self.assertEqual(found["deflated_sharpe"]["status"], "ok", found["deflated_sharpe"])
        self.assertEqual(found["effective_trials"]["raw_trials"], 5)
        self.assertEqual(found["probability_of_overfitting"]["status"], "ok", found["probability_of_overfitting"])

    def test_a_series_left_out_is_noticed(self):
        found = self.assess(self.run_, returns=self.series(2))["diagnostics"]["probability_of_overfitting"]
        self.assertEqual(found["status"], "insufficient")
        self.assertIn("1 attempts", found["reason"])

    def test_a_series_must_be_an_attempt_on_record(self):
        for returns, words in ((self.series(4), "not an attempt"), (self.series(name="elsewhere"), "not an attempt")):
            with self.subTest(words), self.assertRaisesRegex(ValueError, words):
                self.assess(self.run_, returns=returns)
        own = self.series(1)
        own["series"] = {self.run_["run_id"]: next(iter(own["series"].values()))}
        own["selected"] = self.run_["run_id"]
        with self.assertRaisesRegex(ValueError, "no return series"):
            self.assess(self.run_, returns=own)


class Surface(AttemptCase):
    def test_commands_are_in_the_registry(self):
        import run
        for name in ("assess-family", "declare-attempts", "link-attempts", "note-attempt"):
            self.assertIn("cli:" + name, authority._registry())
        self.real("a", known("A"))
        done = self.desk.holdout("a")
        code, text = self.race(["assess-family", "--run", done["run_id"]])[0]
        self.assertEqual((code, json.loads(text)["history"]["raw_attempts"]), (0, 2))


if __name__ == "__main__":
    unittest.main()

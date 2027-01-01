"""Disposable synthetic training journals. No approval, launch, or outside data."""
from contextlib import closing, redirect_stdout
from copy import deepcopy
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import run as cli
from graph import project, query
from kit import blind, datasets, engine, interpretations, objections, outcomes, readiness, store
from kit.store import digest, encode
from test_complete_readers import FIELD, example, saved, shortened


class SavedTraining(TestCase):
    rid = "a1" * 16

    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.db = store.Journal(self.state)
        self.addCleanup(self.db.db.close)

    def seed(self, **options):
        _, run, order = saved(**options)
        brief = order["approved"]
        brief.update(open_questions=[], hypothesis="Synthetic basket rises.")
        order["brief_sha256"] = digest(brief)
        draft, approval, parent = ("d1"*16, "a2"*16, "b1"*16)
        frame = dict(brief=brief, brief_sha256=digest(brief), readiness="review")
        accepted = dict(brief=brief, brief_sha256=digest(brief), draft_id=draft,
                        reviewer="Synthetic fixture", decision="approve")
        with self.db.write():
            for rid, action, link, given, result in [
                    (draft, "framing", None, {}, frame), (approval, "approve", draft, {}, accepted),
                    (parent, "order", approval, {}, order), (self.rid, "study", parent, run["input"], run["output"])]:
                self.db.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)", (
                    rid, "study", action, run["created"], link, "ok", encode(given), encode(result), '{"status":"off"}'))
                check = dict(criteria=action+"/v1", verdict="provisional_pass")
                self.db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                                   (run["created"], rid, "eval", encode(check)))
            for kind, item in run["input"]["input_provenance"].items():
                rows = run["input"]["rows" if kind == "observations" else kind]
                source = {key: item[key] for key in ("kind", "dataset_id", "source", "version", "sha256", "evidence")}
                rule = dict(kind="chronological", date_column="exit_date" if kind == "observations" else "date",
                            training_through=item["training_through"])
                part = datasets._partition(source, rule, "training", rows)
                split = dict(source=source, rule=rule, partitions={"training": part})
                self.db.db.execute("INSERT INTO dataset_splits VALUES (?,?)", (source["dataset_id"], encode(split)))
                self.db.db.execute("INSERT INTO dataset_partitions VALUES (?,?)", (part["partition_id"], encode(rows)))
            self.assertTrue(outcomes.index_run(self.db, self.rid))
            self.assertTrue(outcomes.intact(self.db, self.db.get(self.rid)))
        self.assertEqual(self.recalled()["evidence_status"], "verified")
        self.assertEqual(self.shown(parent)["output"], order)  # Order and study use the same factory.
        return self.db.get(self.rid)

    def shown(self, rid=None):
        return engine.show(self.db, rid or self.rid, self.state)

    def recalled(self):
        return interpretations.recall(self.state, run_id=self.rid)["findings"][0]

    def journal(self, *, all_runs=False):
        with redirect_stdout(stream := StringIO()):
            cli.inspect_run(SimpleNamespace(action="journal", run=None if all_runs else self.rid, state=self.state), self.db)
        return stream.getvalue()

    def edit(self, **edits):
        with self.db.write():
            for key, value in edits.items():
                self.db.db.execute(f"UPDATE runs SET {key}=? WHERE id=?", (value, self.rid))

    def comparison(self, run, *, disagree):
        packet = blind.packet(self.state, self.rid)
        answer = blind._primary(run, packet["specification"], self.shown(run["parent"])["output"])
        if disagree:
            answer["totals"]["value"] = "855.67"
        answer.update(packet_id=packet["packet_id"], prepared_by="Synthetic comparison")
        result = blind.compare(self.state, answer, self.rid)
        self.assertEqual(result["blind_check"]["state"], "disagreed" if disagree else "agreed")
        return list(e for e in self.db.entries(self.rid) if e["kind"] == "blind_comparison")[-1]

    def change_event(self, number, details):
        with self.db.write():
            self.db.db.execute("UPDATE events SET details=? WHERE seq=?", (details, number))

    def test_edited_comparison_is_not_a_new_result_or_an_agreement(self):
        run = self.seed()
        first = self.comparison(run, disagree=False)
        event = self.comparison(run, disagree=True)
        valid = event["details"]
        self.assertIn("855.67", self.journal())
        for key in ("primary", "reference", "answer", "outcome", "legacy"):
            details = deepcopy(valid)
            if key == "answer":
                details["independent_answer"]["totals"]["value"] = "991.68"
            elif key == "outcome":
                details.update(outcome="agreed", difference_count=0, row_differences=[])
            elif key == "legacy":
                del details["independent_answer"]
            else:
                details["row_differences"][0][key] = "991.68"
            self.change_event(event["seq"], encode(details))
            shown, recalled = self.shown(), self.recalled()
            self.assertEqual(recalled["evidence_status"], "verified")
            self.assertEqual(shown["output"]["mean_excess_change"], "0.07")
            found = shown["blind_check"]
            self.assertEqual(found, recalled["blind_check"])
            self.assertEqual(found["state"], "unreadable")
            self.assertEqual([c["attempt"] for c in found["comparisons"]], [first["details"]["attempt"]])
            for item in (encode(shown), self.journal(), self.journal(all_runs=True)):
                self.assertNotIn("991.68", item)
                self.assertNotIn("855.67", item)
            with self.assertRaises(ValueError):
                blind.require_promotable(recalled, recording=True)
            self.assertEqual(next(readiness._about_calculation(found, "estimate"))["severity"], "blocker")
        self.change_event(event["seq"], encode(valid))
        self.assertIn("855.67", encode(self.shown()))
        self.assertEqual(self.recalled()["blind_check"]["state"], "disagreed")

    def test_large_answer_summary_is_bound_without_storing_the_rows(self):
        days = [str(date(2018, 1, 1) + timedelta(days=i)) for i in range(103)]
        rows = [dict(example()[i % 3], entry_date=day, available_at=day, decision_date=day, exit_date=days[i+1])
                for i, day in enumerate(days[:-1])]
        with patch("test_complete_readers.example", return_value=rows):
            run = self.seed(ordinary=True)
        self.comparison(run, disagree=False)
        event = self.comparison(run, disagree=True)
        details = event["details"]
        self.assertNotIn("independent_answer", details)
        self.assertEqual(self.shown()["blind_check"]["state"], "disagreed")
        self.assertIn("855.67", self.journal())
        details["row_differences"][0]["primary"] = "991.68"
        self.change_event(event["seq"], encode(details))
        self.assertEqual(self.recalled()["blind_check"]["state"], "unreadable")
        self.assertNotIn("991.68", self.journal())

    def test_unreadable_issue_or_review_withholds_both_graph_displays(self):
        self.seed(pnl=True)
        for kind in ("issue", "human_review"):
            seq = self.db.event(self.rid, kind, {"note": "Synthetic check."})
            for raw in ("{}", "{", "[]", "{}"):
                self.change_event(seq, raw)
                graph = query.Graph(project.project(self.state))
                compact = query.search(graph, kinds=["study"])[0]["nodes"][0]
                whole = query.explain(graph, compact["id"])[0]["node"]
                for node in (compact, whole):
                    self.assertEqual(bool(node["numbers"]), raw == "{}")
                    self.assertEqual(node["evidence"], "recorded" if raw == "{}" else "unverified")

    def test_disagreement_stays_visible_without_repeating_unverified_amounts(self):
        run = self.seed()
        packet = blind.packet(self.state, self.rid)
        answer = blind._primary(run, packet["specification"], self.shown(run["parent"])["output"])
        answer["rows"][0]["contribution"] = "789.321"
        answer.update(packet_id=packet["packet_id"], prepared_by="Synthetic alternate calculation")
        compared = blind.compare(self.state, answer, self.rid)
        self.assertEqual(compared["outcome"], "disagreed")
        for result in (self.shown(), self.recalled()):
            self.assertEqual(result["blind_check"], compared["blind_check"])
            self.assertIn("789.321", cli.markdown(result))
        self.assertIn("789.321", self.journal())
        original = encode(run["input"])
        run["input"]["rows"][0][FIELD] = "{}"
        self.edit(input=encode(run["input"]))
        shown = self.shown()
        self.assertIn("withheld", shown["output"])
        self.assertEqual(shown["blind_check"]["state"], "disagreed")
        for text in (encode(shown), cli.markdown(shown), encode(self.recalled()), self.journal()):
            self.assertNotIn("789.321", text)
            self.assertNotIn("0.37", text)
        with self.assertRaises(ValueError):
            blind.resolve(self.state, self.rid, "accept_primary", "Reviewer", "Synthetic reason.")
        self.edit(input=original)
        decision = blind.resolve(self.state, self.rid, "accept_primary", "Reviewer", "Synthetic reason 875.43")
        self.assertEqual(self.shown()["blind_check"], decision["blind_check"])
        self.edit(input=encode(run["input"]))
        shown = self.shown()
        self.assertEqual(shown["blind_check"]["state"], "accept_primary")
        self.assertNotIn("875.43", encode(shown))

    def test_missing_comparison_rows_on_a_damaged_study_still_allow_a_safe_read(self):
        run = self.seed()
        event = self.comparison(run, disagree=True)
        del event["details"]["row_differences"]
        self.change_event(event["seq"], encode(event["details"]))
        run["input"]["rows"][0][FIELD] = "{}"
        self.edit(input=encode(run["input"]))
        shown, recalled = self.shown(), self.recalled()
        self.assertEqual(shown["blind_check"]["state"], "unreadable")
        self.assertIn("withheld", shown["blind_check"]["message"])
        self.assertIn("withheld", shown["output"])
        self.assertIsNone(recalled["result"])
        for result in (shown, recalled):
            self.assertNotIn("855.67", encode(result))
            self.assertNotIn('"0.07"', encode(result))

    def test_action_conflict_in_full_light_and_recovery_reads(self):
        run = self.seed(pnl=True)
        order = self.shown(run["parent"])["output"]
        self.assertEqual(readiness._result(run, order)["mean"], "0.07")
        self.assertEqual(self.shown()["output"]["pnl"]["net"], "3")
        for action in ("studyX", "order", "trial-study"):
            self.edit(action=action)
            current = self.db.get(self.rid)
            for one in (current, shortened(current)):
                self.assertIn("withheld", outcomes.readable(self.db, one))
                self.assertIsNone(readiness._result(one, order)["mean"])
            shown = self.shown()
            self.assertEqual(shown["evidence_status"], "unverifiable")
            self.assertNotIn("trial", shown)
            self.assertIn("withheld", shown["output"])
            self.assertIsNone(self.recalled()["result"])
        self.edit(input="{")
        self.assertIn("withheld", self.shown()["output"])
        self.assertEqual(self.shown()["status"], "unreadable")

    def test_receipt_or_index_alone_stops_a_changed_action(self):
        self.seed()
        self.edit(action="order")
        with self.db.write():
            self.db.db.execute("DELETE FROM events WHERE run_id=?", (self.rid,))
        for table in ("outcome_index", "outcome_receipts"):
            with self.db.write():
                self.db.db.execute("SAVEPOINT test")
                self.db.db.execute(f"DELETE FROM {table} WHERE run_id=?", (self.rid,))
                self.assertIn("withheld", self.shown()["output"])
                self.db.db.execute("ROLLBACK TO test")

    def test_resolution_and_quoted_objection_on_ordinary_study(self):
        run = self.seed(ordinary=True)
        packet = objections.packet(self.state, self.rid)
        answer = dict(packet_id=packet["packet_id"], prepared_by="Synthetic reviewer",
                      objections=[dict(id=key, claim="Questions about 789.321", check=None) for key in ("one", "two")])
        objections.submit(self.state, answer)
        def decide(key):
            return objections.resolve(self.state, self.rid, key, "accept_study", "Reviewer", "Synthetic reason.")
        self.assertIn("789.321", encode(decide("one")))
        self.assertIn("789.321", self.journal())
        run["output"]["mean_excess_change"] = "789.321"
        self.edit(output=encode(run["output"]))
        self.assertNotIn("789.321", self.journal())
        with self.assertRaises(ValueError):
            decide("two")

    def test_damaged_evidence_does_not_reappear_in_earlier_explanations(self):
        run = self.seed()
        entry = dict(operation_id="earlier", run_id=self.rid, recorded_at=run["created"],
                     evidence_sha256=self.shown()["evidence_sha256"], conclusion="inconclusive",
                     rationale="Previously measured 789.321", revisit="Check 789.321")
        with closing(interpretations._db(self.state)) as held, held:
            held.execute("INSERT INTO interpretations(operation_id,payload) VALUES (?,?)", ("earlier", encode(entry)))
        for healthy in (True, False):
            if not healthy:
                run["input"]["rows"][0][FIELD] = "{}"
                self.edit(input=encode(run["input"]))
            recalled = self.recalled()
            self.assertEqual(recalled["interpretation_history"][0]["conclusion"], "inconclusive")
            graph = query.Graph(project.project(self.state))
            items = query.search(graph, kinds=["study", "conclusion"])[0]["nodes"]
            study = next(node for node in items if node["kind"] == "study")
            self.assertEqual(bool(study["numbers"]), healthy)
            for text in (encode(recalled), encode(items)):
                self.assertEqual("789.321" in text, healthy)

    def test_recall_keeps_identifiers_without_edited_claims_or_sample_metadata(self):
        run = self.seed()
        original = self.recalled()
        self.assertTrue(original["limitations"])
        self.assertTrue(original["input_provenance"])
        output = run["output"]
        output["input_provenance"]["observations"]["execution_verified"] = True
        self.edit(output=encode(output))
        changed = self.recalled()
        self.assertNotIn("execution_verified", encode(changed))
        self.assertFalse(changed.get("limitations"))
        output.update(limitations=["Execution verified at 789.321"], unit="789.321")
        output["input_provenance"]["observations"].update(dataset_id="789.321", partition_id="789.321", role="789.321")
        self.edit(output=encode(output))
        changed = self.recalled()
        self.assertNotIn("789.321", encode(changed))
        for key in ("dataset_id", "partition_id", "source_run_id", "order_run_id"):
            self.assertEqual(original[key], changed[key])
        self.assertIsNone(changed["result"])
        self.assertIsNone(changed["sample_size"])
        self.assertTrue(changed["evidence_reason"])

    def test_a_true_failure_keeps_its_error_but_an_altered_message_cannot_be_quoted(self):
        before = self.seed()
        self.rid = "f2" * 16
        failure = {"error": "A synthetic input is missing.", "type": "ValueError", "code": "input_missing"}
        with self.db.write():
            self.db.db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)", (
                self.rid, "study", "study", before["created"], before["parent"], "failed", encode(before["input"]),
                encode(failure), '{"status":"off"}'))
            self.db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)",
                               (before["created"], self.rid, "eval", encode(dict(criteria="study/v1", verdict="provisional_fail", failure=failure))))
            outcomes.index_run(self.db, self.rid)
        self.assertEqual(self.shown()["output"], failure)
        self.assertEqual(self.recalled()["error"], failure["error"])
        self.edit(output=encode({**failure, "error": "Amount 789.321"}))
        for item in (self.shown(), self.recalled(), project.project(self.state)):
            self.assertNotIn("789.321", encode(item))

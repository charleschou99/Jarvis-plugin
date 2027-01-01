"""The projection of the research records: what it shows, what it holds back, and that it changes and runs nothing."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
sys.path.append(str(ROOT / "behavior_tests"))  # Last: both folders have a test_hermetic.py.
for name in [name for name in os.environ if name.startswith("JARVIS_")]:
    del os.environ[name]

import blind_reference  # noqa: E402
from daily import memory, reflection  # noqa: E402
from graph import project as projection  # noqa: E402
from holdout_fixtures import Panel, JournalCase, dump, known  # noqa: E402
from kit import archive, blind, gate, identity, interpretations, objections, outcomes, profiles, standing  # noqa: E402
from kit.store import Journal, encode  # noqa: E402
from lab import service  # noqa: E402
from graph_fixture import as_08_recorded  # noqa: E402
from lab_fixture import Stub  # noqa: E402
from review_queue import ReviewQueue  # noqa: E402
from search_support import PORTFOLIO, PREDICTION, SearchCase, panel, with_holdout  # noqa: E402
from spec_support import A, B, C, Pipeline, example  # noqa: E402

WHY = {"reason": "SECRET-REASON", "by": "Ana Petrova"}
KEYS = {"id", "kind", "label", "text", "at", "market", "state", "evidence", "supports_conclusions", "why_not", "numbers", "source", "by", "role", "outcome", "blind_check"}
EDGE = {"id", "start", "end", "relation", "basis", "at", "state", "source", "by", "detail"}
CONSTITUENT = "Missing historical constituent membership; constituent data is unavailable."
NO_DATABASE = b"no database at all, but long enough to be read as one"


def tree(state):
    """Every file with its bytes and time."""
    return {path.relative_to(state).as_posix(): (path.stat().st_mtime_ns, path.read_bytes()) if path.is_file() else None for path in Path(state).rglob("*")}


def query(state, sql, *values):
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db:
        return db.execute(sql, values).fetchall()


def rewrite(state, *statements, name="journal.sqlite3"):
    """Change a database from outside, past the triggers that keep it append-only."""
    with closing(sqlite3.connect(Path(state) / name)) as db, db:
        for trigger, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            db.execute(f'DROP TRIGGER "{trigger}"')
        for sql, values in statements:
            db.execute(sql, values)


def whole(graph):
    return json.dumps(graph, ensure_ascii=False)


def spoken(graph):
    """The same without times, hashes and IDs, in which the digits of any short number turn up by chance."""
    return re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+(Z|[+-]\d\d:\d\d)?|[0-9a-f]{32,}", "", whole(graph))


class Case(JournalCase):
    def setUp(self):
        super().setUp()
        self.state = self.desk.state
        self.real("one", known("AAA"))

    def graph(self, state=None, **options):
        """Project, and prove each time that the folder is as before and that the answer has the agreed form."""
        state = state or self.state
        before = tree(state)
        found = projection.project(state, **options)
        self.assertEqual(tree(state), before, "the projection changed the state folder")
        json.dumps(found, allow_nan=False, ensure_ascii=False).encode()
        for key, node in found["nodes"].items():
            self.assertEqual((set(node), node["id"]), (KEYS, key))
            self.assertIn(node["role"], ("training", "holdout", None) if node["kind"] == "study" else (None,))
            self.assertIn(node["outcome"], ("ok", "failed", "interrupted", "running", "refused", None) if node["kind"] in ("study", "job", "experiment") and node["state"] != "damaged" else ("refused", None) if node["kind"] == "idea" else (None,))
            self.assertIn(node["blind_check"], (None, "agreed", "disagreed", "accept_primary", "reject_primary", "unreadable") if node["kind"] == "study" else (None,))
            self.assertEqual(node["supports_conclusions"], node["why_not"] is None, node)
            if node["supports_conclusions"]:
                self.assertEqual((node["kind"], node["state"], node["evidence"]), ("study", "current", "recorded"))
        for key, edge in found["edges"].items():
            self.assertEqual((set(edge), edge["id"]), (EDGE, key))
            self.assertLessEqual({edge["start"], edge["end"]}, found["nodes"].keys())
        return found

    def trained(self, idea="first", name="one", tried=0):
        """The plan claims an estimate. A claim to confirm needs a second calculation before the holdout, and the graph withholds a study that was given out."""
        order = self.desk.order(idea, typed="2025-01-31", claim="estimate", tried=tried)
        self.desk.split(name)
        return order, self.desk.study(order, name)["run_id"]

    def held_out(self, idea="first", name="one"):
        order, training = self.trained(idea, name)
        self.desk.freeze({"run_id": training})
        return training, self.desk.study(order, name, "holdout")["run_id"]

    def conclude(self, run_id, conclusion="promising", rationale="Because of the calm days.", key=None):
        found, = outcomes.findings(self.state, run_id=run_id)
        with as_08_recorded():
            interpretations.record(self.state, operation_id=key or "c-" + run_id, run_id=run_id, conclusion=conclusion, evidence_sha256=found["evidence_sha256"], rationale=rationale, revisit=f"Again: {rationale}")

    def output(self, run_id):
        return json.loads(query(self.state, "SELECT output FROM runs WHERE id=?", run_id)[0][0])

    def twin(self, run_id, name="f" * 32, **output):
        """A copy of a study with another result and hashes that fit, as if the calculation had given both."""
        rewrite(self.state, ("INSERT INTO runs(id,factory,action,created,parent,status,input,output,telemetry) SELECT ?,factory,action,created,parent,status,input,?,telemetry FROM runs WHERE id=?", (name, encode({**self.output(run_id), **output}), run_id)),
                ("INSERT INTO events(at, run_id, kind, details) SELECT at, ?, kind, details FROM events WHERE run_id=? AND kind='eval'", (name, run_id)),
                ("INSERT INTO method_archive_links SELECT ?, closure_sha256, origin, at FROM method_archive_links WHERE run_id=?", (name, run_id)))
        self.seal(name)
        return name

    def seal(self, name):
        """Write the hashes that Jarvis would have written for a study as it is now, also into its conclusions."""
        records = projection.Records(self.state / "journal.sqlite3")
        finding, fingerprint = outcomes._project(records, records.get(name))
        finding.pop("_pointers")
        _, sources = outcomes._sources(records, records.get(name))
        records.db.close()
        rewrite(self.state, ("INSERT OR REPLACE INTO outcome_receipts VALUES (?,?)", (name, sources)), ("INSERT OR REPLACE INTO outcome_index VALUES (?,?,?)", (name, encode(finding), fingerprint)))
        if (self.state / "interpretations.sqlite3").exists():
            rewrite(self.state, ("UPDATE interpretations SET payload=json_set(payload, '$.evidence_sha256', ?) WHERE json_extract(payload, '$.run_id')=?", (fingerprint, name)), name="interpretations.sqlite3")

    def links(self, graph, relation):
        return {(edge["start"], edge["end"]) for edge in graph["edges"].values() if edge["relation"] == relation}

    def kinds(self, graph, kind):
        return [node for node in graph["nodes"].values() if node["kind"] == kind]

    def request_changes(self, draft, feedback):
        with closing(ReviewQueue(self.state).connect()) as db, db:
            db.execute("INSERT INTO reviews(draft_id, request, status, feedback) VALUES (?,?,'changes_requested',?)", (draft["run_id"], encode({"brief": draft["output"]["brief"]}), feedback))


class Shape(Case):
    def test_nothing_recorded_yet(self):
        (self.root / "empty").mkdir()
        for name in ("missing", "empty"):
            self.assertEqual(self.graph(self.root / name), {"nodes": {}, "edges": {}, "missing": []})
        self.assertFalse((self.root / "missing").exists())

    def test_a_study_and_all_that_it_rests_on(self):
        _, training = self.trained()
        self.conclude(training)
        graph = self.graph()
        study = graph["nodes"][f"study:{training}"]
        self.assertEqual((study["state"], study["evidence"], study["supports_conclusions"]), ("current", "recorded", True))
        self.assertEqual(study["source"], {"tool": "jarvis_recall", "arguments": {"run_id": training}})
        numbers = {entry["name"]: entry["value"] for entry in study["numbers"]}
        self.assertEqual((numbers["sample_size"], numbers["mean_excess_change"]), (3, float(self.output(training)["mean_excess_change"])))
        idea, decision, conclusion, method = (self.kinds(graph, kind)[0]["id"] for kind in ("idea", "decision", "conclusion", "method"))
        self.assertEqual(self.links(graph, "tested_by"), {(idea, study["id"])})
        self.assertEqual(self.links(graph, "uses_data"), {(study["id"], "dataset:one")})
        self.assertEqual(self.links(graph, "uses_method"), {(study["id"], method), (idea, method)})
        self.assertEqual(self.links(graph, "decided_by"), {(study["id"], decision), (idea, decision)})
        self.assertEqual(self.links(graph, "concluded"), {(study["id"], conclusion)})
        self.assertIn("Because of the calm days.", graph["nodes"][conclusion]["text"])
        self.assertTrue(graph["nodes"][idea]["market"])
        self.assertEqual(self.links(graph, "in_market"), {(idea, f"market:{slug}") for slug in graph["nodes"][idea]["market"]})
        self.assertEqual(graph["missing"], [])
        self.assertEqual(self.graph(), graph, "the same records give the same graph")

    def test_a_study_on_invented_data_says_so_wherever_it_is_named(self):
        """Seen in a trial: only recall told it, and a chat could take the study for evidence about a market."""
        self.conclude(self.trained()[1])
        self.assertNotIn("invented", json.dumps(self.graph()))
        self.register(Panel("two", known("AAA"), evidence="synthetic"))
        training, holdout = self.held_out("second", "two")
        self.conclude(training)
        graph = self.graph()
        for run_id, label in ((training, "Training study (invented data): "), (holdout, "Holdout study (invented data): ")):
            study = graph["nodes"][f"study:{run_id}"]
            self.assertTrue(study["label"].startswith(label), study["label"])
            self.assertIn("Its data is invented. It is a demonstration and says nothing about a real market.", study["text"])
        about, = (graph["nodes"][end]["label"] for start, end in self.links(graph, "concluded") if start == f"study:{training}")
        self.assertIn("(invented data)", about)

    def test_no_row_of_a_dataset_comes_in(self):
        self.real("words", known("ZEBRA", control_iv_change=lambda number, day: "0.13577"))
        self.trained(name="words")
        self.assertIn("ZEBRA", str(dump(self.state)))
        self.assertNotRegex(spoken(self.graph()), "ZEBRA|13577")

    def test_nothing_is_shown_under_an_access_policy(self):
        self.trained()
        with patch.object(gate, "configured", return_value=True):
            graph = self.graph()
        self.assertEqual((graph["nodes"], graph["edges"]), ({}, {}))
        self.assertIn("policy", graph["missing"][0])

    def test_a_failed_study_stays_in(self):
        self.real("bad", known("AAA", iv_after=lambda number, day: "nothing"))
        order = self.desk.order()
        self.desk.split("bad")
        self.desk.refused("study", parent=order, dataset_id="bad", partition="training")
        study, = self.kinds(self.graph(), "study")
        self.assertEqual((study["state"], study["numbers"], study["supports_conclusions"]), ("current", None, False))
        self.assertEqual((study["role"], study["outcome"]), ("training", "failed"))
        self.assertIn("It failed: ", study["text"])
        self.assertIn("failed", study["why_not"])

    def test_requested_changes_and_a_later_draft(self):
        first = self.desk.draft("asked")
        self.request_changes(first, "Use a longer window.")
        decision, = self.kinds(self.graph(), "decision")
        self.assertEqual((decision["id"], decision["state"], decision["text"]), (f"decision:{first['run_id']}", "current", "Use a longer window."))
        rewrite(self.state, ("INSERT INTO reviews(draft_id, request, prior_id) VALUES ('later', '{}', ?)", (first["run_id"],)), name="reviews.sqlite3")
        self.assertEqual(self.kinds(self.graph(), "decision")[0]["state"], "superseded")


class NothingRuns(Case):
    def test_archived_code_that_would_write_a_file_never_runs(self):
        """The archived method leaves a file when it runs, all its hashes fit, and another version is installed."""
        _, training = self.trained()
        self.conclude(training)
        marker = self.root / "marker"
        plant = f"\nopen({str(marker)!r}, 'w').close()\n".encode()
        manifest = json.loads(query(self.state, "SELECT body FROM method_archive_links JOIN method_archive ON sha256=closure_sha256 WHERE run_id=?", training)[0][0])
        changed = {name: query(self.state, "SELECT body FROM method_archive WHERE sha256=?", held)[0][0] + plant for name, held in manifest["files"].items() if name == "kit/study.py"}
        manifest["files"].update({name: sha256(body).hexdigest() for name, body in changed.items()})
        forged = encode(manifest).encode()
        rewrite(self.state, *(("INSERT OR IGNORE INTO method_archive VALUES (?,'source',?)", (sha256(body).hexdigest(), body)) for body in changed.values()),
                ("INSERT INTO method_archive VALUES (?,'manifest',?)", (sha256(forged).hexdigest(), forged)),
                ("UPDATE method_archive_links SET closure_sha256=? WHERE run_id=?", (sha256(forged).hexdigest(), training)))
        records = projection.Records(self.state / "journal.sqlite3")
        status, sources = outcomes._sources(records, records.get(training))
        records.db.close()
        self.assertEqual(status, "verified")
        rewrite(self.state, ("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (sources, training)))
        real = profiles.implementation
        with patch.object(profiles, "implementation", lambda *given: {**(real(*given) or {}), "implementation_sha256": "0" * 64}), patch.object(outcomes, "_installed_recipe", return_value=None):
            graph = self.graph()
            self.assertEqual(graph["nodes"][f"study:{training}"]["evidence"], "recorded")
            self.assertFalse(marker.exists(), "archived code ran")
            # The control: the full check runs the planted code.
            outcomes.findings(self.state, run_id=training)
        self.assertTrue(marker.exists(), "the planted code cannot run, so this test proves nothing")

    def test_no_way_leads_to_a_program_or_a_calculation(self):
        self.held_out()
        service.start(self.state, "op-1", "Momentum", 2, evaluator=Stub(self.root))
        never = AssertionError("something was started")
        with patch.object(subprocess, "Popen", side_effect=never) as started, patch.object(outcomes, "findings", side_effect=never) as findings, \
                patch.object(interpretations, "recall", side_effect=never) as recall, patch.object(archive.Archive, "replay", side_effect=never) as replay:
            graph = self.graph()
        for mock in (started, findings, recall, replay):
            mock.assert_not_called()
        self.assertEqual((len(self.kinds(graph, "study")), len(self.kinds(graph, "job"))), (2, 1))


class HeldOut(Case):
    def test_no_number_of_a_holdout_appears_anywhere(self):
        training, holdout = self.held_out()
        self.conclude(holdout, "unsupported", rationale="The holdout showed QUOTED-1.377.")
        self.conclude(training, rationale="After the holdout showed QUOTED-1.377.", key="late")
        self.assertNotEqual(self.output(holdout)["mean_excess_change"], self.output(training)["mean_excess_change"])
        graph = self.graph()
        node = graph["nodes"][f"study:{holdout}"]
        self.assertIsNone(node["numbers"])
        self.assertIn("A holdout result exists", node["text"])
        self.assertEqual([(graph["nodes"][f"study:{name}"]["role"], graph["nodes"][f"study:{name}"]["outcome"]) for name in (training, holdout)], [("training", "ok"), ("holdout", "ok")])
        self.assertEqual(self.links(graph, "holdout_of"), {(f"study:{holdout}", f"study:{training}")})
        self.assertTrue(graph["nodes"][f"study:{training}"]["numbers"])
        self.assertNotIn(self.output(holdout)["mean_excess_change"], spoken(graph))
        self.assertNotIn("QUOTED", whole(graph))
        about, = (node for node in self.kinds(graph, "conclusion") if node["source"]["arguments"] == {"run_id": holdout})
        self.assertRegex(about["text"], r"^Verdict: unsupported, recorded on \d{4}-\d\d-\d\d\. .*jarvis_recall")

    def test_words_from_before_the_holdout_are_shown(self):
        order, training = self.trained()
        self.conclude(training, rationale="EARLY words.")
        self.desk.freeze({"run_id": training})
        self.desk.study(order, "one", "holdout")
        self.assertIn("EARLY words.", whole(self.graph()))

    def test_lessons_and_decisions_do_not_carry_it_either(self):
        order, training = self.trained()
        draft = self.desk.draft("asked")
        draft["output"]["brief"]["profile_id"] = next(iter(self.links(self.graph(), "tested_by")))[0].partition(":")[2]
        self.request_changes(draft, "It was QUOTED.")
        lesson = "INSERT INTO events(at, run_id, kind, details) VALUES (?,?,'lesson_draft',?)"
        words = encode({"instruction": "It was QUOTED.", "criterion": "QUOTED again."})
        rewrite(self.state, (lesson, ("2999-01-01T00:00:00+00:00", training, words)))
        self.assertEqual(whole(self.graph()).count("QUOTED"), 1, "the feedback is shown while no holdout is open, the lesson never")
        self.desk.freeze({"run_id": training})
        holdout = self.desk.study(order, "one", "holdout")["run_id"]
        rewrite(self.state, (lesson, ("2999-01-01T00:00:00+00:00", holdout, words)))
        graph = self.graph()
        self.assertEqual((len(self.kinds(graph, "lesson")), len(self.kinds(graph, "decision"))), (2, 2))
        self.assertNotIn("QUOTED", whole(graph))
        (self.state / "journal.sqlite3").unlink()
        self.assertNotIn("QUOTED", whole(self.graph()), "without the journal nobody knows whether a holdout was opened")

    def test_nothing_in_the_graph_depends_on_the_result_of_a_holdout(self):
        """Only the result of a holdout changes, to every value that could move something. The answer stays the same to the letter."""
        for name, change in (("level", "21.1"), ("opposite", "15"), ("mixed", "24")):
            self.real(name, known(name.upper(), iv_after=lambda number, day, change=change: change))
        training, holdout = self.held_out()
        order, = query(self.state, "SELECT parent FROM runs WHERE id=?", holdout)[0]
        others = [training]
        for name in ("level", "opposite", "mixed"):
            self.desk.split(name)
            others.append(self.desk.study(order, name)["run_id"])
        others.append(self.desk.study(self.desk.order("other", typed="2025-01-31"), "opposite")["run_id"])
        self.twin(holdout, "e" * 32)
        self.conclude(training, "promising")
        self.conclude(holdout, "unsupported")
        kept, first = self.state, self.output(holdout)
        for issued in (None, others[1], holdout):
            if issued:
                self.state = kept
                blind.packet(self.state, issued)
            seen = {}
            for place, result in enumerate([first, *map(self.output, others), {"mean_excess_change": "0"}, {"mean_excess_change": "-7.25"}, {"mean_excess_change": "0.05", "n": 4}, {"mean_excess_change": None, "n": None}]):
                self.state = self.root / f"{issued}-{place}"
                shutil.copytree(kept, self.state)
                rewrite(self.state, ("UPDATE runs SET output=? WHERE id=?", (encode({**first, **{name: result[name] for name in ("mean_excess_change", "n", "by_event", "cohorts", "interpretation") if name in result}}), holdout)))
                self.seal(holdout)
                graph = self.graph()
                self.assertEqual([graph["nodes"][f"study:{holdout}"][name] for name in ("state", "evidence", "outcome", "numbers")], ["current", "recorded", "ok", None])
                self.assertEqual({node["state"] for node in self.kinds(graph, "conclusion")}, {"current"})
                self.assertTrue(graph["nodes"][f"study:{training}"]["numbers"])
                seen[json.dumps(graph, sort_keys=False)] = result["mean_excess_change"]
                self.state = kept
            self.assertEqual(len(seen), 1, f"these results give different graphs: {list(seen.values())}")

    def test_a_training_result_equal_to_that_of_a_holdout_stays(self):
        """If it were withheld, anyone could read the holdout's number from the training study in jarvis_recall."""
        self.real("alike", known("BBB", iv_after=lambda number, day: "21.7"))
        order, training = self.trained(tried=1)
        self.desk.split("alike")
        alike = self.desk.study(order, "alike")["run_id"]
        self.desk.freeze({"run_id": training})
        holdout = self.desk.study(order, "one", "holdout")["run_id"]
        self.assertEqual([self.output(run_id)[name] for run_id in (alike, holdout) for name in ("n", "mean_excess_change")], [3, "1.6"] * 2)
        self.assertTrue(self.graph()["nodes"][f"study:{alike}"]["numbers"])
        blind.packet(self.state, holdout)
        self.assertTrue(self.graph()["nodes"][f"study:{alike}"]["numbers"], "nor for a holdout that was given out")

    def test_withheld_results_are_compared_with_nothing(self):
        training, holdout = self.held_out()
        for output in ({}, {"mean_excess_change": "-5.4321"}):
            self.twin(holdout, ("d" if output else "e") * 32, **output)
        graph = self.graph()
        self.assertEqual(self.links(graph, "repeats") | self.links(graph, "contradicts"), set())
        self.assertIn("Its numbers were not compared with other studies.", graph["nodes"][f"study:{holdout}"]["text"])
        self.assertNotIn("5.4321", spoken(graph))
        self.conclude(holdout, "promising")
        self.conclude("e" * 32, "unsupported")
        rewrite(self.state, ("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '-6.5') WHERE id=?", ("e" * 32,)))
        self.seal("e" * 32)
        edge, = (edge for edge in self.graph()["edges"].values() if edge["relation"] == "contradicts")
        self.assertEqual(edge["detail"], "Same idea, revision 1. Their conclusions oppose each other.")

    def test_the_rows_of_a_holdout_used_for_training_elsewhere_tell_nothing(self):
        """The same rows, once held out and once as the training part of another idea on another dataset ID."""
        late = ("2025-02-03", "2025-02-04", "2025-02-05")
        whole_, columns = known("AAA"), ("date", "available_at")
        self.real("late", [{**row} for row in whole_[3:]] + [{**row, **{name: row[name].replace("2025-02", "2025-04") for name in columns}, "event_id": f"n{number}", "instrument": f"N{number}"} for number, row in enumerate(whole_[3:])])
        _, holdout = self.held_out()
        order = self.desk.order("other", typed="2025-02-28")
        self.desk.split("late", "2025-02-28")
        spy = self.desk.study(order, "late")["run_id"]
        self.assertEqual(self.output(spy)["mean_excess_change"], self.output(holdout)["mean_excess_change"])
        self.real("alike", known("BBB", holdout=("2025-04-01",), iv_after=lambda number, day: "21.7"))
        self.desk.split("alike", "2025-02-28")
        alike = self.desk.study(order, "alike")["run_id"]
        self.assertEqual(self.output(alike)["mean_excess_change"], self.output(holdout)["mean_excess_change"])
        for issue in (False, True):
            if issue:
                blind.packet(self.state, spy)
            graph = self.graph()
            self.assertIsNone(graph["nodes"][f"study:{spy}"]["numbers"])
            self.assertIn("Its numbers were not compared with other studies.", graph["nodes"][f"study:{spy}"]["text"])
            self.assertTrue(graph["nodes"][f"study:{alike}"]["numbers"], "it has the number of the holdout, and that must not show")
        rewrite(self.state, ("UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.75') WHERE id=?", (alike,)))
        self.seal(alike)
        graph = self.graph()
        self.assertNotIn(self.output(holdout)["mean_excess_change"], spoken(graph))

    def test_a_damaged_holdout_still_protects_its_rows(self):
        late = ("2025-02-03", "2025-02-04", "2025-02-05")
        whole_, columns = known("AAA"), ("date", "available_at")
        self.real("late", [{**row} for row in whole_[3:]] + [{**row, **{name: row[name].replace("2025-02", "2025-04") for name in columns}, "event_id": f"n{number}", "instrument": f"N{number}"} for number, row in enumerate(whole_[3:])])
        _, holdout = self.held_out()
        self.desk.split("late", "2025-02-28")
        spy = self.desk.study(self.desk.order("other", typed="2025-02-28"), "late")["run_id"]
        lost = self.output(holdout)
        for item in lost["input_provenance"].values():
            del item["partition_sha256"]
        for output in (encode(lost), encode({**lost, "input_provenance": None}), "{"):
            rewrite(self.state, ("UPDATE runs SET output=? WHERE id=?", (output, holdout)))
            graph = self.graph()
            self.assertEqual(graph["nodes"][f"study:{holdout}"]["state"], "damaged")
            self.assertIsNone(graph["nodes"][f"study:{spy}"]["numbers"], output[:200])
        rewrite(self.state, ("DELETE FROM runs WHERE id=?", (holdout,)))
        self.assertIsNone(self.graph()["nodes"][f"study:{spy}"]["numbers"])

    def test_a_damaged_training_study_hides_no_other(self):
        _, first = self.trained("first", "one")
        order, second = self.trained("second", "one")
        rewrite(self.state, ("DELETE FROM runs WHERE id=?", (first,)))
        graph = self.graph()
        self.assertEqual(graph["nodes"][f"study:{first}"]["state"], "damaged")
        self.assertTrue(graph["nodes"][f"study:{second}"]["numbers"])


class Blind(Pipeline):
    def test_a_study_given_out_for_an_independent_calculation_shows_no_number(self):
        run = self.study([A, B, {**C, "iv_after": "88.125"}], example())["run_id"]
        order, = query(self.state, "SELECT parent FROM runs WHERE id=?", run)[0]
        again = self.op("study", parent=order, dataset_id="one")["run_id"]
        found, = outcomes.findings(self.state, run_id=run)
        interpretations.record(self.state, operation_id="c", run_id=run, conclusion="inconclusive", evidence_sha256=found["evidence_sha256"], rationale="It was QUOTED.", revisit="If QUOTED.")
        graph = projection.project(self.state)
        self.assertTrue(graph["nodes"][f"study:{run}"]["numbers"] and graph["nodes"][f"study:{again}"]["numbers"])
        self.assertIn("QUOTED", whole(graph))
        packet = blind.packet(self.state, run)
        graph = projection.project(self.state)
        self.assertIsNone(graph["nodes"][f"study:{run}"]["blind_check"], "nothing was compared yet")
        self.assertEqual([graph["nodes"][f"study:{name}"]["numbers"] for name in (run, again)], [None, None], "a repeat tells the same number")
        self.assertNotIn("QUOTED", whole(graph))
        answer = blind_reference.answer(packet)
        answer["totals"]["value"] = "97.531"
        self.assertEqual(blind.compare(self.state, answer)["blind_check"]["state"], "disagreed")
        graph = projection.project(self.state)
        node = graph["nodes"][f"study:{run}"]
        self.assertEqual((node["numbers"], node["supports_conclusions"]), (None, False))
        self.assertIn("disagreed", node["why_not"])
        self.assertEqual((node["blind_check"], graph["nodes"][f"study:{again}"]["blind_check"]), ("disagreed", "disagreed"), "a repeat has the same result, so the comparison is about both")
        for decision, supports in (("reject_primary", False), ("accept_primary", True)):
            with patch.object(blind, "status", side_effect=lambda records, run_id: {"state": decision} if run_id == run else None):
                node = projection.project(self.state)["nodes"][f"study:{run}"]
            self.assertEqual((node["blind_check"], node["supports_conclusions"], node["numbers"]), (decision, supports, None))
        with patch.object(blind, "status", side_effect=ValueError):
            node = projection.project(self.state)["nodes"][f"study:{run}"]
        self.assertEqual((node["blind_check"], node["supports_conclusions"], node["numbers"]), ("unreadable", False, None))
        self.assertNotIn("97.531", spoken(graph))


class BlindRepeats(Case):
    """Every other study that could tell the result of a study that was given out."""

    def setUp(self):
        super().setUp()
        self.real("vintage", known("AAA", holdout=("2025-02-03", "2025-02-04", "2025-02-06")))
        self.real("quoted", [{**row, "iv_before": "20.0"} for row in known("AAA")])
        self.real("free", known("BBB", iv_after=lambda number, day: "27"))
        self.order, self.issued = self.trained()
        self.value = self.output(self.issued)["mean_excess_change"]

    def again(self, name, order=None):
        if name != "one":
            self.desk.split(name)
        return self.desk.study(order or self.order, name)["run_id"]

    def test_by_rows_and_by_result_under_any_dataset_id_and_any_idea(self):
        other = self.desk.order("other", typed="2025-01-31")
        repeats = [self.again("one"), self.again("vintage"), self.again("quoted"), self.desk.study(other, "one")["run_id"], self.desk.study(other, "vintage")["run_id"]]
        free = self.again("free")
        self.assertEqual({self.output(run_id)["mean_excess_change"] for run_id in repeats}, {self.value})
        self.assertTrue(all(self.graph()["nodes"][f"study:{run_id}"]["numbers"] for run_id in repeats))
        blind.packet(self.state, self.issued)
        graph = self.graph()
        self.assertEqual([graph["nodes"][f"study:{run_id}"]["numbers"] for run_id in repeats], [None] * 5)
        self.assertNotIn(self.value, spoken(graph))
        self.assertTrue(graph["nodes"][f"study:{free}"]["numbers"])

    def test_other_studies_on_the_same_rows_keep_their_numbers(self):
        """Another setting, another sample size and one equal number are no repeat. The same method and settings are one, whatever came out."""
        dearer = self.again("one", self.desk.order("dearer", typed="2025-01-31", round_trip_cost="0.20"))
        self.real("shorter", known("CCC", training=("2025-01-06", "2025-01-07"), iv_after=lambda number, day: "21.4"))
        shorter = self.again("shorter")
        elsewhere = self.again("one", self.desk.order("other", typed="2025-01-31"))
        self.assertEqual([self.output(run_id)["mean_excess_change"] == self.value for run_id in (dearer, shorter, elsewhere)], [True] * 3)
        other = self.twin(dearer, "c" * 32, mean_excess_change="8.125")
        odd = [self.twin(run_id, letter * 32, mean_excess_change="8.125") for run_id, letter in ((self.issued, "d"), (elsewhere, "e"))]
        blind.packet(self.state, self.issued)
        nodes = self.graph()["nodes"]
        self.assertEqual([bool(nodes[f"study:{run_id}"]["numbers"]) for run_id in (other, shorter, dearer, elsewhere, *odd)], [True, True, False, False, False, False])
        self.assertIn("Its numbers were not compared with other studies.", nodes[f"study:{odd[1]}"]["text"])

    def test_no_link_tells_how_a_withheld_result_relates_to_another(self):
        repeat = self.again("one")
        self.twin(self.issued, mean_excess_change="8.125")
        self.assertEqual([len(self.links(self.graph(), relation)) for relation in ("repeats", "contradicts")], [1, 2])
        blind.packet(self.state, self.issued)
        graph = self.graph()
        self.assertEqual(self.links(graph, "repeats") | self.links(graph, "contradicts"), set())
        for run_id in (self.issued, repeat):
            self.assertIn("Its numbers were not compared with other studies.", graph["nodes"][f"study:{run_id}"]["text"])

    def test_an_issued_study_that_cannot_be_compared_withholds_its_whole_idea(self):
        repeat, quoted = self.again("one"), self.again("quoted")
        elsewhere = self.desk.study(self.desk.order("other", typed="2025-01-31"), "one")["run_id"]
        blind.packet(self.state, self.issued)
        kept = self.state
        for name, *statements in (("receipt", ("DELETE FROM outcome_receipts WHERE run_id=?", (self.issued,))), ("output", ("UPDATE runs SET output='{' WHERE id=?", (self.issued,))),
                                  ("run", ("DELETE FROM runs WHERE id=?", (self.issued,))),
                                  ("run and index", ("DELETE FROM runs WHERE id=?", (self.issued,)), ("DELETE FROM outcome_index WHERE run_id=?", (self.issued,))),
                                  ("name", ("UPDATE events SET run_id='x' WHERE kind='blind_packet'", ()))):
            with self.subTest(name):
                self.state = self.root / name.replace(" ", "")
                shutil.copytree(kept, self.state)
                rewrite(self.state, *statements)
                graph = self.graph()
                self.assertEqual([graph["nodes"][f"study:{run_id}"]["numbers"] for run_id in (repeat, quoted, elsewhere)], [None] * 3)
                self.assertNotIn(self.value, spoken(graph))

    def test_a_contradiction_never_says_which_way_a_withheld_result_points(self):
        self.real("bad", known("BBB", iv_after=lambda number, day: "15"))
        lost = self.again("bad")
        self.assertIn("different sign", whole(self.graph()))
        blind.packet(self.state, self.issued)
        self.assertEqual(self.links(self.graph(), "contradicts"), set())
        self.conclude(self.issued, "promising")
        self.conclude(lost, "unsupported")
        edge, = (edge for edge in self.graph()["edges"].values() if edge["relation"] == "contradicts")
        self.assertEqual(edge["detail"], "Same idea, revision 1. Their conclusions oppose each other. Their dataset IDs differ: one and bad.")


class Standings(Case):
    def test_a_withdrawn_dataset_reaches_the_whole_chain(self):
        self.real("two", known("BBB"))
        training, holdout = self.held_out()
        _, free = self.trained("other", "two")
        self.conclude(training)
        self.conclude(holdout)
        source = {"source_id": f"journal:run:{training}", "case_id": training, "at": "2026-12-01T00:00:00+00:00", "excerpt": "PRIVATE"}
        lesson = {"lesson_id": "a" * 32, "instruction": "PRIVATE", "criterion": "PRIVATE", "scope": "PRIVATE", "sources": [source]}
        path = identity.personal(self.state) / "reflection.sqlite3"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        chain = [f"study:{training}", f"study:{holdout}", "dataset:one", f"lesson:{'a' * 32}"]
        with patch.object(reflection, "proposals", return_value=[lesson]):
            self.assertEqual({self.graph()["nodes"][name]["state"] for name in chain}, {"current"})
            for suspend, state in ((True, "suspended"), (False, "withdrawn")):
                standing.withdraw(self.state, "dataset", "one", suspend=suspend, **WHY)
                graph = self.graph()
                reached = [*(graph["nodes"][name] for name in chain), *self.kinds(graph, "conclusion")]
                self.assertEqual(len(reached), 6)
                for node in reached:
                    self.assertEqual((node["state"], node["supports_conclusions"]), (state, False), node)
                    self.assertIn("dataset one is", node["why_not"])
                self.assertEqual({edge["state"] for edge in graph["edges"].values() if edge["relation"] in ("holdout_of", "concluded", "learned_from")}, {state})
                self.assertTrue(graph["nodes"][f"study:{free}"]["supports_conclusions"])
                self.assertNotRegex(whole(graph), "SECRET-REASON|PRIVATE")

    def test_data_that_shares_rows_with_withdrawn_data_says_so(self):
        self.real("longer", known("AAA", holdout=("2025-02-03", "2025-02-04", "2025-02-05", "2025-02-06")))
        self.trained()
        _, run = self.trained("other", "longer")
        standing.withdraw(self.state, "dataset", "one", **WHY)
        found, = standing.overlay(self.state, outcomes.findings(self.state, run_id=run)) or [None]
        node = self.graph()["nodes"][f"study:{run}"]
        self.assertIn("shares rows with", found["shared_rows"])
        self.assertIn(found["shared_rows"], node["text"])
        self.assertTrue(node["supports_conclusions"])

    def test_a_withdrawn_method_or_run_and_a_lifted_item(self):
        training, holdout = self.held_out()
        module = self.kinds(self.graph(), "method")[0]["id"].partition(":")[2]
        for kind, subject, named in (("method", module, f"method:{module}"), ("run", training, f"study:{training}")):
            item = standing.withdraw(self.state, kind, subject, **WHY)["item"]["item_id"]
            for state in ("withdrawn", "current"):
                nodes = self.graph()["nodes"]
                self.assertEqual([nodes[name]["state"] for name in (named, f"study:{holdout}")], [state] * 2)
                if state == "withdrawn":
                    standing.lift(self.state, item, reason="Checked.", by="Lea Brandt")

    def test_a_journal_that_lost_entries_supports_nothing(self):
        training, _ = self.held_out()
        self.assertTrue(self.graph()["nodes"][f"study:{training}"]["supports_conclusions"])
        standing.withdraw(self.state, "dataset", "one", **WHY)
        rewrite(self.state, ("DELETE FROM standing_log", ()))
        graph = self.graph()
        self.assertIn(standing.LOST, graph["missing"])
        self.assertEqual({node["state"] for node in self.kinds(graph, "study")}, {"not_in_good_standing"})
        self.assertFalse(any(node["supports_conclusions"] for node in graph["nodes"].values()))

    def test_an_unreadable_list_of_withdrawals_supports_nothing(self):
        _, training = self.trained()
        with patch.object(standing, "Standing", side_effect=sqlite3.DatabaseError("damaged")):
            graph = self.graph()
        self.assertEqual(graph["nodes"][f"study:{training}"]["state"], "not_in_good_standing")
        self.assertFalse(any(node["supports_conclusions"] for node in graph["nodes"].values()))
        self.assertIn("withdrawals", graph["missing"][0])


class Hashes(Case):
    """The quick check must say what the full check says, for every way to change a record."""

    def setUp(self):
        super().setUp()
        self.real("two", known("BBB"))
        self.run_id, self.holdout = self.held_out()
        _, self.other = self.trained("other", "two")
        self.copy = self.root / "copy"

    def attacks(self):
        run = self.run_id
        order, output, given = query(self.state, "SELECT parent, output, input FROM runs WHERE id=?", run)[0]
        approved, = query(self.state, "SELECT parent FROM runs WHERE id=?", order)[0]
        draft, = query(self.state, "SELECT parent FROM runs WHERE id=?", approved)[0]
        recipe = json.loads(query(self.state, "SELECT body FROM method_archive JOIN method_archive_links ON sha256=closure_sha256 WHERE run_id=?", run)[0][0])["files"]["kit/study.py"]
        rows = json.loads(given)
        rows["rows"][0]["iv_after"] = "99"
        # {name: (whether the shared source of other studies is hit too, statement)}
        return {
            "output": (0, "UPDATE runs SET output=? WHERE id=?", (encode({**json.loads(output), "mean_excess_change": "9.99"}), run)),
            "row in the study": (0, "UPDATE runs SET input=? WHERE id=?", (encode(rows), run)),
            "time": (0, "UPDATE runs SET created='2020-01-01T00:00:00+00:00' WHERE id=?", (run,)),
            "spaces": (0, "UPDATE runs SET output=? WHERE id=?", (json.dumps(json.loads(output)), run)),
            "order": (1, "UPDATE runs SET created='2020-01-01T00:00:00+00:00' WHERE id=?", (order,)),
            "approval": (1, "UPDATE runs SET output=json_set(output,'$.reviewer','X') WHERE id=?", (approved,)),
            "draft": (1, "UPDATE runs SET created='2020-01-01T00:00:00+00:00' WHERE id=?", (draft,)),
            "draft removed": (1, "DELETE FROM runs WHERE id=?", (draft,)),
            "checks": (0, "UPDATE events SET details='{}' WHERE kind='eval' AND run_id=?", (run,)),
            "checks removed": (0, "DELETE FROM events WHERE kind='eval' AND run_id=?", (run,)),
            "undecodable checks": (0, "UPDATE events SET details=CAST(x'7bff7d' AS TEXT) WHERE kind='eval' AND run_id=?", (run,)),
            "index hash": (0, "UPDATE outcome_index SET evidence_sha256=? WHERE run_id=?", ("0" * 64, run)),
            "receipt": (0, "UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", ("0" * 64, run)),
            "receipt removed": (0, "DELETE FROM outcome_receipts WHERE run_id=?", (run,)),
            "receipt unverifiable": (0, "UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (outcomes._UNVERIFIABLE, run)),
            "index": (0, "UPDATE outcome_index SET snapshot=replace(snapshot,'one','two') WHERE run_id=?", (run,)),
            "index removed": (0, "DELETE FROM outcome_index WHERE run_id=?", (run,)),
            "partition": (1, "UPDATE dataset_partitions SET rows=replace(rows,'AAA','XXX')", ()),
            "archive": (2, "UPDATE method_archive SET body=CAST(body || ' ' AS BLOB) WHERE sha256=?", (recipe,)),
            "archive removed": (2, "DELETE FROM method_archive WHERE sha256=?", (recipe,)),
            "link removed": (0, "DELETE FROM method_archive_links WHERE run_id=?", (run,)),
            "no JSON": (0, "UPDATE runs SET output='{' WHERE id=?", (run,)),
            "other JSON": (0, "UPDATE runs SET input='[1]' WHERE id=?", (run,)),
            "bytes": (0, "UPDATE runs SET output=x'ff00fe' WHERE id=?", (run,)),
            "undecodable text": (0, "UPDATE runs SET output=CAST(x'7bff7d' AS TEXT) WHERE id=?", (run,)),
        }

    def test_every_change_is_noticed_and_hides_no_other_study(self):
        for name, (reach, *statement) in self.attacks().items():
            with self.subTest(name):
                shutil.rmtree(self.copy, ignore_errors=True)
                shutil.copytree(self.state, self.copy)
                rewrite(self.copy, statement)
                graph = self.graph(self.copy)
                with patch.object(projection.Records, "quickly", return_value=None):
                    self.assertEqual(self.graph(self.copy), graph, "the quick and the full check differ")
                node, full = graph["nodes"][f"study:{self.run_id}"], self.recalled()
                self.assertEqual(node["evidence"] == "recorded", full == "verified", (node["evidence"], full))
                if node["evidence"] != "recorded":
                    self.assertEqual((node["numbers"], node["supports_conclusions"]), (None, False))
                if full == "mismatch" and name != "receipt unverifiable":  # Only a calculation can tell that this one is wrong.
                    self.assertEqual(node["state"], "damaged")
                for study in [[self.holdout, self.other], [self.other], []][reach]:
                    self.assertEqual(graph["nodes"][f"study:{study}"]["evidence"], "recorded")
                self.assertNotIn("9.99", spoken(graph))

    def recalled(self):
        """What the full check of jarvis_recall says. It may write, so it gets a copy of its own."""
        place = self.root / "recalled"
        shutil.rmtree(place, ignore_errors=True)
        shutil.copytree(self.copy, place)
        try:
            return outcomes.findings(place, run_id=self.run_id)[0]["evidence_status"]
        except (ValueError, IndexError, sqlite3.Error, TypeError, AttributeError, KeyError) as exc:
            return type(exc).__name__

    def test_the_quick_check_is_the_one_that_is_used(self):
        with patch.object(outcomes, "_sources", side_effect=AssertionError("the slow way")):
            nodes = self.graph()["nodes"]
        self.assertEqual({nodes[f"study:{name}"]["evidence"] for name in (self.run_id, self.holdout, self.other)}, {"recorded"})


class Damage(Case):
    def setUp(self):
        super().setUp()
        self.order, self.run_id = self.trained()

    def study(self, graph):
        return graph["nodes"][f"study:{self.run_id}"]

    def test_a_removed_study_leaves_a_damaged_node(self):
        rewrite(self.state, ("DELETE FROM runs WHERE id=?", (self.run_id,)))
        self.assertEqual(self.study(self.graph())["state"], "damaged")

    def test_damaged_idea_files(self):
        idea = self.kinds(self.graph(), "idea")[0]["id"]
        file = self.state / "profiles" / idea.partition(":")[2] / "1.json"
        kept = file.read_bytes()
        for body in (b"{", b"[]", b"{}", b"\xff\xfe", b"null", None):
            with self.subTest(body):
                file.unlink() if body is None else file.write_bytes(body)
                graph = self.graph()
                self.assertEqual((graph["nodes"][idea]["state"], self.study(graph)["evidence"]), ("damaged", "recorded"))
        file.write_bytes(kept)
        (file.parents[1] / "broken").mkdir()
        (file.parents[1] / "broken" / "1.json").write_bytes(b"{")
        nodes = self.graph()["nodes"]
        self.assertEqual((nodes[idea]["state"], nodes["idea:broken"]["state"]), ("current", "damaged"))

    def test_missing_and_damaged_databases_beside_the_journal(self):
        self.conclude(self.run_id)
        personal = identity.personal(self.state)
        for path in (*(self.state / name for name in ("interpretations.sqlite3", "exposure.sqlite3", "reviews.sqlite3")), *(personal / name for name in ("reflection.sqlite3", "lesson_decisions.sqlite3", "daily.sqlite3"))):
            kept = path.read_bytes() if path.exists() else None
            path.parent.mkdir(parents=True, exist_ok=True)
            for body in (NO_DATABASE, b"", (kept or b"x" * 9000)[:3000], None):
                with self.subTest(path.name, size=body and len(body)):
                    path.unlink(missing_ok=True) if body is None else path.write_bytes(body)
                    graph = self.graph()
                    self.assertEqual(self.study(graph)["evidence"], "recorded")
                    if body and path.name in ("interpretations.sqlite3", "reviews.sqlite3", "reflection.sqlite3"):
                        self.assertTrue(graph["missing"])
            if kept is not None:
                path.write_bytes(kept)

    def test_a_missing_or_damaged_journal(self):
        journal = self.state / "journal.sqlite3"
        kept = journal.read_bytes()
        for body in (NO_DATABASE, kept[:len(kept) // 2], kept[:200] + b"\xff" * 5000 + kept[5200:], b"", None):
            with self.subTest(size=body and len(body)):
                journal.unlink() if body is None else journal.write_bytes(body)
                graph = self.graph()
                self.assertTrue(self.kinds(graph, "idea"))
                self.assertFalse(any(node["supports_conclusions"] for node in graph["nodes"].values()))
                if body:
                    self.assertTrue(graph["missing"])

    def test_damaged_rows_beside_the_studies(self):
        self.conclude(self.run_id)
        rewrite(self.state, ("INSERT INTO interpretations(operation_id, payload) VALUES ('broken', '{')", ()), name="interpretations.sqlite3")
        rewrite(self.state, ("UPDATE dataset_splits SET record='{'", ()), ("UPDATE runs SET output='{' WHERE action='approve'", ()))
        graph = self.graph()
        self.assertEqual(graph["nodes"]["dataset:one"]["state"], "damaged")
        self.assertEqual([node["state"] for node in self.kinds(graph, "decision")], ["damaged"])
        self.assertEqual(sorted(node["state"] == "damaged" for node in self.kinds(graph, "conclusion")), [False, True])
        self.assertFalse(self.study(graph)["supports_conclusions"])

    def test_an_older_journal_without_the_newer_tables(self):
        old = self.root / "old"
        old.mkdir()
        with closing(sqlite3.connect(old / "journal.sqlite3")) as db:
            db.executescript((ROOT / "behavior_tests/fixtures/journal-before-method-archive.sql").read_text(encoding="utf-8"))
        studies = self.kinds(self.graph(old), "study")
        self.assertEqual({node["evidence"] for node in studies}, {"recorded"})
        rewrite(old, *((f'DROP TABLE "{table}"', ()) for table, in query(old, "SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('runs','events') AND name NOT LIKE 'sqlite%'")))
        graph = self.graph(old)
        self.assertEqual(len(self.kinds(graph, "study")), len(studies))
        self.assertFalse(any(node["supports_conclusions"] for node in graph["nodes"].values()))

    def test_a_write_ahead_log_is_never_touched(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            db.execute("PRAGMA journal_mode=WAL")
        self.assertEqual(self.study(self.graph())["evidence"], "recorded")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            db.execute("CREATE TABLE more(x)")
            db.commit()
            busy = self.root / "busy"
            busy.mkdir()
            for name in ("journal.sqlite3", "journal.sqlite3-wal"):
                shutil.copyfile(self.state / name, busy / name)
        self.assertIn("The journal cannot be read now", self.graph(busy)["missing"][0])

    def test_a_write_that_was_cut_off_is_not_rolled_back_by_a_reader(self):
        cut = self.root / "cut"
        cut.mkdir()
        with closing(sqlite3.connect(self.state / "journal.sqlite3", isolation_level=None)) as db:
            db.execute("PRAGMA cache_size=1")
            db.execute("BEGIN")
            db.execute("CREATE TABLE more(x)")
            db.executemany("INSERT INTO more VALUES (?)", [("x" * 3000,)] * 300)
            for name in ("journal.sqlite3", "journal.sqlite3-journal"):
                (cut / name).write_bytes((self.state / name).read_bytes())
            db.execute("ROLLBACK")
        self.assertIn("The journal cannot be read now", " ".join(self.graph(cut)["missing"]))


class Vanished(Case):
    def test_a_missing_approval_draft_or_order_is_said(self):
        order, run = self.trained()
        approved, = query(self.state, "SELECT parent FROM runs WHERE id=?", order)[0]
        draft, = query(self.state, "SELECT parent FROM runs WHERE id=?", approved)[0]
        kept = self.state
        for word, run_id in (("order", order), ("approval", approved), ("draft", draft)):
            with self.subTest(word):
                self.state = self.root / word
                shutil.copytree(kept, self.state)
                rewrite(self.state, ("DELETE FROM runs WHERE id=?", (run_id,)))
                graph = self.graph()
                self.assertIn(f"The {word} of a study is not in the journal or cannot be read.", graph["missing"])
                self.assertFalse(graph["nodes"][f"study:{run}"]["supports_conclusions"])

    def test_an_unreadable_register_of_attempts(self):
        _, run = self.trained()
        kept = self.state
        for number, statement in enumerate((("UPDATE attempt_events SET details='{'", ()), ("UPDATE attempt_events SET details=replace(details,'ending','endinq')", ()), ("DROP TABLE attempt_events", ()), ("DROP TABLE attempt_keys", ()))):
            with self.subTest(statement[0]):
                self.state = self.root / f"r{number}"
                shutil.copytree(kept, self.state)
                rewrite(self.state, statement)
                graph = self.graph()
                node = graph["nodes"][f"study:{run}"]
                self.assertEqual((node["evidence"], node["supports_conclusions"], node["numbers"], node["state"]), ("unverified", False, None, "current"))
                self.assertIn("register of attempts", node["why_not"])
                self.assertIn("register of attempts", " ".join(graph["missing"]))

    def test_a_study_without_an_id(self):
        _, run = self.trained()
        rewrite(self.state, ("INSERT INTO runs(id,factory,action,created,status,input,output,telemetry) VALUES (NULL,'x','study','2026-01-01','ok','{}','{}','{}')", ()))
        graph = self.graph()
        self.assertTrue(graph["nodes"][f"study:{run}"]["supports_conclusions"])
        self.assertIn("without an ID", " ".join(graph["missing"]))
        rewrite(self.state, ("INSERT INTO outcome_index(run_id, snapshot, evidence_sha256) SELECT NULL, snapshot, evidence_sha256 FROM outcome_index", ()))
        graph = self.graph()
        self.assertTrue(graph["nodes"][f"study:{run}"]["supports_conclusions"])
        self.assertIn("has no ID", " ".join(graph["missing"]))


class Revised(Case):
    def test_studies_of_an_older_revision_are_outdated_for_the_idea(self):
        self.real("two", known("BBB"))
        order, run = self.trained()
        second = self.trained("other", "two")[1]
        idea = next(start for start, end in self.links(self.graph(), "tested_by") if end == f"study:{run}")
        states = lambda: {edge["end"][6:]: edge["state"] for edge in self.graph()["edges"].values() if edge["relation"] == "tested_by"}
        self.assertEqual(states(), {run: "current", second: "current"})
        profiles.revise_profile(self.state, idea[5:], {"hypothesis": "Index funds sell volatility before a change."}, 1, "rev-1")
        self.assertEqual(states(), {run: "outdated", second: "current"})
        self.assertEqual(self.graph()["nodes"][f"study:{run}"]["state"], "current")
        standing.withdraw(self.state, "run", run, **WHY)
        self.assertEqual(states()[run], "outdated")

    def test_an_idea_that_is_refused_as_outside_finance(self):
        self.trained()
        node, = self.kinds(self.graph(), "idea")
        self.assertIsNone(node["outcome"])
        for code, outcome in (("subject", "refused"), ("topic_undeclared", "refused"), ("securities", None)):
            with patch.object(profiles, "check_scope", side_effect=projection.scope.ScopeError(code, "No.")):
                node, = self.kinds(self.graph(), "idea")
            self.assertEqual((node["outcome"], "Jarvis refuses" in node["text"]), (outcome, bool(outcome)))


class Compared(Case):
    def pairs(self, graph=None):
        """{(later, earlier): what differs}"""
        return {(edge["start"][6:], edge["end"][6:]): edge["detail"] for edge in (graph or self.graph())["edges"].values() if edge["relation"] == "contradicts"}

    def studies(self):
        """Two studies with the same result and one on other data that lost."""
        order, first = self.trained()
        second = self.desk.study(order, "one")["run_id"]
        self.real("two", known("BBB", iv_after=lambda number, day: "15"))
        self.desk.split("two")
        return first, second, self.desk.study(order, "two")["run_id"]

    def test_the_same_result_repeats_and_another_sign_contradicts(self):
        first, second, third = self.studies()
        graph = self.graph()
        self.assertEqual(self.links(graph, "repeats"), {(f"study:{second}", f"study:{first}")})
        self.assertEqual(set(self.pairs(graph)), {(third, first), (third, second)})
        for edge in graph["edges"].values():
            self.assertEqual(edge["basis"], "computed" if edge["relation"] in ("repeats", "contradicts") else "record")
        self.assertRegex(self.pairs(graph)[third, first], "The main result has a different sign: mean_excess_change 1.*and -5")
        standing.withdraw(self.state, "run", first, **WHY)
        self.assertEqual(set(self.pairs()), {(third, second)}, "a withdrawn study contradicts nothing")

    def test_another_number_sample_or_dataset_is_no_contradiction(self):
        order, first = self.trained()
        self.real("two", known("BBB", training=("2025-01-06", "2025-01-07"), iv_after=lambda number, day: "25"))
        self.desk.split("two")
        second = self.desk.study(order, "two")["run_id"]
        self.assertNotEqual(*(self.output(run_id)["mean_excess_change"] for run_id in (first, second)))
        self.assertEqual(self.pairs(), {})
        self.conclude(first, "promising")
        self.conclude(second, "inconclusive")
        self.assertEqual(self.pairs(), {}, "undecided is not the opposite")

    def test_the_two_sides_of_the_threshold_in_the_brief(self):
        order, first = self.trained()
        self.real("two", known("BBB", iv_after=lambda number, day: "20.15"))  # Above zero, and not above the 0.1 of the brief.
        self.desk.split("two")
        second = self.desk.study(order, "two")["run_id"]
        self.assertRegex(self.pairs()[second, first], "different sides of 0.1, the threshold in both briefs: ")
        with patch.object(projection, "threshold", return_value=None):
            self.assertEqual(self.pairs(), {}, "without a threshold in the brief both have the same sign")

    def test_opposed_conclusions_count_across_parts(self):
        training, holdout = self.held_out()
        self.conclude(training, "promising")
        self.assertEqual(self.pairs(), {})
        self.conclude(holdout, "unsupported")
        self.assertEqual(self.pairs(), {(holdout, training): "Same idea, revision 1. Their conclusions oppose each other."})
        self.conclude(holdout, "promising", key="later")
        self.assertEqual(self.pairs(), {}, "the latest conclusion counts")

    def test_a_training_calculation_that_is_not_repeatable(self):
        _, run = self.trained()
        twin = self.twin(run, mean_excess_change="1.41")
        detail, = self.pairs().values()
        self.assertIn("not repeatable", detail)
        self.assertNotIn("sign", detail)
        self.assertEqual(self.links(self.graph(), "repeats"), set())
        self.assertTrue(twin)

    def test_many_contradictions_stay_few_edges(self):
        self.studies()
        with patch.object(projection, "PAIRS", 1):
            graph = self.graph()
        self.assertEqual(len(self.pairs(graph)), 1)
        self.assertIn("contradict each other in 2 pairs", " ".join(graph["missing"]))

    def test_a_validated_conclusion_is_not_checked_here(self):
        _, run = self.trained()
        self.conclude(run, "promising")
        node, = self.kinds(self.graph(), "conclusion")
        self.assertEqual(node["evidence"], "recorded")
        rewrite(self.state, ("UPDATE interpretations SET payload=json_set(payload,'$.conclusion','validated')", ()), name="interpretations.sqlite3")
        node, = self.kinds(self.graph(), "conclusion")
        self.assertEqual((node["state"], node["evidence"], node["supports_conclusions"]), ("current", "unverified", False))
        self.assertIn("jarvis_recall checks it", node["why_not"])
        rewrite(self.state, ("UPDATE interpretations SET payload=json_set(payload,'$.conclusion','promqsing')", ()), name="interpretations.sqlite3")
        self.assertEqual(self.kinds(self.graph(), "conclusion")[0]["state"], "damaged", "a word that is no conclusion")

    def test_a_later_conclusion_replaces_the_earlier(self):
        _, run = self.trained()
        self.conclude(run, "promising", key="a")
        self.conclude(run, "unsupported", key="b")
        found = {node["label"].partition(":")[0]: node["state"] for node in self.kinds(self.graph(), "conclusion")}
        self.assertEqual(found, {"promising": "superseded", "unsupported": "current"})
        graph = self.graph()
        links = [e for e in graph["edges"].values() if e["relation"] == "concluded"]
        self.assertEqual({e["state"] for e in links}, {"superseded", "current"})
        for edge in links:
            self.assertEqual(edge["state"], graph["nodes"][edge["end"]]["state"])
            self.assertNotEqual(edge["detail"], "promising")
        self.conclude(run, "superseded", key="c")
        self.assertEqual(self.graph()["nodes"][f"study:{run}"]["state"], "superseded")

    def test_a_paused_idea(self):
        self.trained()
        idea = self.kinds(self.graph(), "idea")[0]["id"]
        with patch.object(memory, "paused_profile_ids", return_value={idea.partition(":")[2]}):
            self.assertEqual(self.graph()["nodes"][idea]["state"], "paused")


class Personal(Case):
    def test_words_from_chats_and_corrections_never_appear(self):
        for number in (1, 2):
            memory.remember(self.state, operation_id=f"c{number}", kind="correction", key="coverage", value=f"{CONSTITUENT} PRIVATE-CORRECTION", profile_id=f"idea-{number}")
        found = reflection.review(self.state, operation_id="r", conversations=[{"id": "chat-1", "date": "2026-12-16", "text": f"PRIVATE-CHAT {CONSTITUENT}"}])
        lesson = found["proposed_lessons"][0]
        name = f"lesson:{lesson['lesson_id']}"
        graph = self.graph()
        self.assertIn(lesson["instruction"], graph["nodes"][name]["text"])
        self.assertNotRegex(whole(graph), "PRIVATE|chat-1")
        with patch.object(reflection, "proposals", return_value=[{**lesson, "instruction": "PRIVATE-WORDS", "scope": "PRIVATE-WORDS"}]):
            graph = self.graph()
        self.assertNotIn("PRIVATE", whole(graph))
        self.assertIn("not shown", graph["nodes"][name]["text"])


class Jobs(Case):
    def setUp(self):
        super().setUp()
        self.stub = Stub(self.root)
        self.stub.data = self.stub.python = None
        self.enterContext(patch.object(projection, "Evaluator", side_effect=lambda: self.stub))
        self.job = service.start(self.state, "op-1", "Does momentum survive?", 4, evaluator=self.stub)["job"]["job_id"]
        for number, formula in enumerate(("$close/Ref($close,5)-1", "Ref($close,-1)", "$close / Ref($close, 5) - 1", "-Std($close,10)")):
            self.propose(number, formula)

    def propose(self, number, formula, job=None):
        return service.propose(self.state, f"p-{number}", job or self.job, f"Hypothesis {number}.", formula, evaluator=self.stub)

    def test_a_job_with_good_failed_refused_and_repeated_work(self):
        graph = self.graph()
        job, first, failed = (graph["nodes"][name] for name in (f"job:{self.job}", f"experiment:{self.job}/1", f"experiment:{self.job}/2"))
        self.assertEqual((job["state"], first["evidence"], failed["evidence"]), ("current", "exploratory", "exploratory"))
        self.assertIn("Refused: ", job["text"])
        self.assertEqual((job["outcome"], first["outcome"], failed["outcome"]), (None, "ok", "failed"))
        self.assertIn("mean_excess_net", {entry["name"] for entry in first["numbers"]})
        self.assertIsNone(failed["numbers"])
        self.assertIn("It failed", failed["text"])
        self.assertEqual(self.links(graph, "tried"), {(job["id"], first["id"]), (job["id"], failed["id"])})
        self.assertEqual(self.links(graph, "repeats"), {(job["id"], first["id"])})
        self.assertEqual(len(self.kinds(graph, "formula")), 2)
        self.assertEqual({start for start, _ in self.links(graph, "uses_formula")}, {first["id"], failed["id"]})

    def test_a_calculation_that_was_cut_off_is_interrupted(self):
        def stop(_):
            raise KeyboardInterrupt
        self.stub.before = stop
        with self.assertRaises(KeyboardInterrupt):
            self.propose(9, "$open/$close")
        self.assertEqual(self.graph()["nodes"][f"experiment:{self.job}/3"]["outcome"], "interrupted")

    def test_jobs_of_another_owner_are_not_shown(self):
        with patch.dict(os.environ, {identity.OWNER_ENV: "somebody-else"}):
            self.assertEqual(self.kinds(self.graph(), "job"), [])

    def test_changed_data_makes_a_job_outdated(self):
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        nodes = self.graph()["nodes"]
        self.assertEqual({nodes[f"job:{self.job}"]["state"], nodes[f"experiment:{self.job}/1"]["state"]}, {"outdated"})

    def test_a_damaged_ledger_hides_no_other_job(self):
        other = service.start(self.state, "op-2", "Another", 2, evaluator=self.stub)["job"]["job_id"]
        ledger, = (self.state / "research").rglob(f"*-{self.job}/ledger.jsonl")
        ledger.write_bytes(ledger.read_bytes().replace(b"Hypothesis 0", b"Hypothesis X"))
        graph = self.graph()
        self.assertEqual([graph["nodes"][f"job:{name}"]["state"] for name in (self.job, other)], ["damaged", "current"])
        self.assertTrue(graph["missing"])

    def test_the_arguments_replace_the_settings_of_the_host(self):
        with patch.object(projection, "Lab", side_effect=identity.IdentityError("no")) as lab:
            graph = self.graph(python="C:/other/python.exe", data=str(self.root))
        evaluator = lab.call_args.args[1]
        self.assertEqual((evaluator.python, evaluator.data), ("C:/other/python.exe", self.root))
        self.assertIn("owner", graph["missing"][0])


class Searches(SearchCase):
    """A search on a registered dataset beside the studies of that data."""
    graph, links, kinds = Case.graph, Case.links, Case.kinds

    def setUp(self):
        super().setUp()
        self.root = self.registry.parent

    def searched(self, method=PORTFOLIO, name="made-up", **more):
        self.register(name, panel(effect=0.02, **more))
        job = self.start(name, method, objective="Does the score say something?")
        self.assertEqual(self.propose(job, "$close")["job"]["experiments"][0]["status"], "ok")
        return job

    def test_its_numbers_have_the_unit_of_the_method_and_its_data_is_linked(self):
        for method, unit in ((PORTFOLIO, "percentage points per period"), (PREDICTION, "rank correlation")):
            with self.subTest(unit):
                job = self.searched(method, name=method["id"], seed=len(unit))
                shown = self.status(job)["job"]["experiments"][0]["research"]
                graph = self.graph()
                node, experiment = graph["nodes"][f"job:{job}"], graph["nodes"][f"experiment:{job}/1"]
                numbers = {one["name"]: (one["value"], one["unit"]) for one in experiment["numbers"]}
                self.assertEqual(numbers["mean"], (projection.report.number(shown["mean"]), unit))
                self.assertEqual(numbers["t_lowest"][0], min(shown["t_stat"], shown["t_stat_careful"]))
                self.assertEqual(numbers["periods"], (shown["n_periods"], "periods"))
                self.assertLessEqual(set(numbers), {"mean", "t_stat", "t_lowest", "sharpe", "periods"})
                self.assertNotIn("research days", experiment["why_not"])
                self.assertIn("exploratory", experiment["why_not"])
                self.assertEqual((node["state"], experiment["state"], node["supports_conclusions"], node["market"]), ("current", "current", False, None))
                self.assertIn((node["id"], f"dataset:{method['id']}"), self.links(graph, "uses_data"))

    def test_its_own_data_and_code_decide_whether_it_is_outdated(self):
        job = self.searched()
        # The host's research data is another thing. It may be there or change without a word about this search.
        with patch.object(projection.Lab, "current", return_value={"data/train/panel.csv": "1" * 64}):
            self.assertEqual(self.graph()["nodes"][f"job:{job}"]["state"], "current")
        with patch("lab.panel.CODE", ("panel.py",)):
            self.assertEqual({self.graph()["nodes"][name]["state"] for name in (f"job:{job}", f"experiment:{job}/1")}, {"outdated"})

    def test_a_word_in_the_name_of_a_dataset_is_no_market(self):
        self.searched(name="crypto-coins")
        self.assertEqual(self.kinds(self.graph(), "market"), [])

    def test_rows_that_are_a_holdout_elsewhere_show_no_number(self):
        job = self.searched()
        rows = json.loads(query(self.state, "SELECT record FROM dataset_splits")[0][0])["partitions"]["training"]["sha256"]
        self.assertTrue(self.graph()["nodes"][f"experiment:{job}/1"]["numbers"])
        for closed, shown in ((True, False), (False, True)):
            with self.subTest(closed=closed), patch.object(projection._Projection, "all_studies", lambda made: made.studies.update({"f" * 32: {"rows": {rows}, "closed": closed, "private": closed, "datasets": [], "idea": None, "order": None, "at": None, "id": "f" * 32}})), \
                    patch.object(projection._Projection, "compared", lambda made: None), patch.object(projection._Projection, "all_markets", lambda made: None):
                self.assertEqual(bool(self.graph()["nodes"][f"experiment:{job}/1"]["numbers"]), shown)
        (self.state / "journal.sqlite3").write_bytes(NO_DATABASE)
        self.assertIsNone(self.graph()["nodes"][f"experiment:{job}/1"]["numbers"])

    def test_no_number_of_a_later_period_or_of_the_holdout_appears(self):
        job = self.searched()
        self.stop(job)
        self.assertEqual(self.report(job)["conclusion"]["outcome"], "worth_review")
        with patch("lab.panel.Study.later", side_effect=AssertionError("the graph calculated the later periods")):
            graph = self.graph()
        later = self.report(job)["later_periods"]
        text = whole(graph)
        for value in (later["mean"], later["t_stat"], "77777"):
            self.assertNotIn(str(value), text)


class Reviews(Case):
    def test_an_objection_takes_the_support_away_until_a_person_answers_it(self):
        _, run = self.trained()
        self.assertTrue(self.graph()["nodes"][f"study:{run}"]["supports_conclusions"])

        def answer(*asked):
            packet = objections.packet(self.state, run)
            objections.submit(self.state, {"packet_id": packet["packet_id"], "prepared_by": "SECRET-REVIEWER", "objections": [{"id": name, "claim": "SECRET-CLAIM", "check": check} for name, check in asked]})
            return self.graph()["nodes"][f"study:{run}"]
        node = answer(("a", None))
        self.assertEqual((node["supports_conclusions"], node["state"], node["why_not"]), (False, "current", projection.REVIEWED["open"]))
        self.assertTrue(node["numbers"])
        for decision, supports, state in (("accept_objection", False, "objection_accepted"), ("accept_study", True, "answered")):
            objections.resolve(self.state, run, "a", decision, "Ana Petrova", "SECRET-NOTE")
            graph = self.graph()
            node = graph["nodes"][f"study:{run}"]
            self.assertEqual(node["supports_conclusions"], supports)
            self.assertIn(projection.REVIEWED[state], node["text"])
            self.assertNotRegex(whole(graph), "SECRET|Petrova")

    def test_a_review_that_cannot_be_read_supports_nothing(self):
        _, run = self.trained()
        db = Journal(self.state)
        db.event(run, "review_objections", {"round": 1})
        db.db.close()
        node = self.graph()["nodes"][f"study:{run}"]
        self.assertEqual((node["supports_conclusions"], node["why_not"]), (False, "Whether a reviewer's objections were answered cannot be read."))


class Confirmations(Case):
    def test_an_approval_that_was_carried_over_is_no_second_decision(self):
        order = self.desk.order("first")
        approval = query(self.state, "SELECT parent FROM runs WHERE id=?", order)[0][0]
        self.assertTrue(self.graph()["nodes"][f"decision:{approval}"]["text"].startswith("The brief was approved: "))
        rewrite(self.state, ("UPDATE runs SET output=json_set(output, '$.carried', json(?)) WHERE id=?", (encode({"approval_id": "a" * 32, "approved_at": "2026-01-02T00:00:00+00:00", "recipe_review_id": "b" * 32}), approval)))
        node = self.graph()["nodes"][f"decision:{approval}"]
        self.assertTrue(node["label"].startswith("Approval carried over: "), node["label"])
        self.assertTrue(node["text"].startswith("The approval was carried over to new code for the same design: "), node["text"])

    def test_a_confirmation_is_held_out_and_its_grade_is_named(self):
        training, run = self.held_out()
        # As the gate writes it: data of its own with the role confirmation, bound to the same training run.
        output = json.loads(encode(self.output(run)).replace('"role":"holdout"', '"role":"confirmation"'))
        rewrite(self.state, ("UPDATE runs SET output=?, input=replace(input, '\"holdout\"', '\"confirmation\"') WHERE id=?", (encode(output), run)))
        node = self.graph()["nodes"][f"study:{run}"]
        self.assertEqual((node["role"], node["numbers"]), ("holdout", None))
        self.assertTrue(node["label"].startswith("Confirmation study: "), node["label"])
        self.assertIn((f"study:{run}", f"study:{training}"), self.links(self.graph(), "holdout_of"))

    def test_the_grade_stands_beside_the_verdict(self):
        _, run = self.held_out()
        self.conclude(run, "promising")
        self.assertNotIn("Grade", self.kinds(self.graph(), "conclusion")[0]["text"])
        rewrite(self.state, ("UPDATE interpretations SET payload=json_set(payload, '$.conclusion', 'validated', '$.grade', json(?))", (encode({"grade": "confirmed", "custody": "SECRET", "statement": "SECRET-STATEMENT"}),)), name="interpretations.sqlite3")
        graph = self.graph()
        node, = self.kinds(graph, "conclusion")
        self.assertIn("Grade: confirmed.", node["text"])
        self.assertNotIn("SECRET", whole(graph))


if __name__ == "__main__":
    unittest.main()

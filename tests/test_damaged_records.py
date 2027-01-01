"""One damaged record stops nothing else, supports nothing, and never makes a count smaller in silence. Every request gets an answer.

The records come from tests/graph_fixture.py. Each test damages its own copy from outside, as a broken disk or a wrong tool would.
"""
import asyncio
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
from kit import exposure, monitoring, outcomes, standing, store  # noqa: E402
from kit.store import Journal, Unreadable  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
import run as commands  # noqa: E402
import server  # noqa: E402
from tests import graph_fixture  # noqa: E402
from tests.test_graph_project import rewrite  # noqa: E402

HALF = "\\ud800"


class Damaged(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(held.cleanup)
        before = {name: value for name, value in os.environ.items() if name.startswith("JARVIS_")}

        def cleared():
            for name in [name for name in os.environ if name.startswith("JARVIS_")]:
                del os.environ[name]
        cls.addClassCleanup(lambda: (cleared(), os.environ.update(before)))
        cleared()
        cls.root = Path(held.name)
        cls.sound = cls.root / "sound"
        cls.sound.mkdir()
        (cls.study, cls.other, cls.bad, cls.holdout), cls.job = graph_fixture.workspace(cls.sound, cls.root / "data")
        found = cls.tool("jarvis_recall", run_id=cls.study)["findings"][0]
        cls.idea = found["profile_id"]
        with closing(sqlite3.connect(cls.sound / "journal.sqlite3")) as db:
            cls.draft = db.execute("SELECT id FROM runs WHERE action='framing' ORDER BY rowid LIMIT 1").fetchone()[0]
            cls.order = db.execute("SELECT id FROM runs WHERE action='order' ORDER BY rowid LIMIT 1").fetchone()[0]

    def setUp(self):
        self.state = Path(tempfile.mkdtemp(dir=self.root)) / "state"
        shutil.copytree(self.sound, self.state)
        os.environ["JARVIS_STATE_DIR"] = str(self.state)

    @staticmethod
    def tool(_name, **arguments):
        found = asyncio.run(server.mcp.call_tool(_name, arguments))
        if found.is_error:
            raise ToolError(found.content[0].text)
        return found.structured_content or json.loads(found.content[0].text)

    def refused(self, _name, **arguments):
        with self.assertRaises(ToolError) as caught:
            self.tool(_name, **arguments)
        text = str(caught.exception)
        for word in ("KeyError: ", "'NoneType'", "Traceback", "codec", "Expecting value"):
            self.assertNotIn(word, text)
        return text

    def cli(self, *arguments):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = commands.main(["--state", str(self.state), *map(str, arguments)])
        return code, out.getvalue()

    def runs(self, sql, *values):
        rewrite(self.state, (sql, values))

    def conclusions(self, sql, *values):
        rewrite(self.state, (sql, values), name="interpretations.sqlite3")

    def finding(self, run_id=None, **asked):
        return {item.get("run_id"): item for item in self.tool("jarvis_recall", **asked)["findings"]}.get(run_id or self.study)

    def conclude(self, word, operation="c-2", run_id=None, words="Seen again."):
        run_id = run_id or self.study
        with graph_fixture.as_08_recorded():
            self.tool("jarvis_record_conclusion", operation_id=operation, run_id=run_id, evidence_sha256=self.tool("jarvis_get_run", run_id=run_id)["evidence_sha256"],
                      conclusion=word, rationale=words, revisit="With new data.")


class RunTests(Damaged):
    def test_a_run_without_an_id_stops_no_list(self):
        for identifier in (None, "", b"\xff\xfe"):
            with self.subTest(identifier):
                self.setUp()
                self.runs("UPDATE runs SET id=? WHERE id=?", identifier, self.bad)
                found = self.tool("jarvis_recall")
                self.assertEqual(self.finding()["evidence_status"], "verified")
                self.assertTrue(any("cannot be read" in item["what"] for item in found["unreadable"]), found["unreadable"])
                self.assertFalse([item for item in found["findings"] if not isinstance(item["run_id"], str) and item.get("evidence_status") == "verified"])
                self.assertTrue(self.tool("jarvis_list_runs")["unreadable"])
                for name, arguments in (("jarvis_view_evidence", {}), ("jarvis_search_studies", {"query": "implied volatility"}), ("jarvis_graph_search", {}), ("jarvis_monitoring", {}),
                                        ("jarvis_daily", {"operation_id": "d"}), ("jarvis_review_research", {"operation_id": "r"}), ("jarvis_research_gaps", {})):
                    self.tool(name, **arguments)
                self.assertEqual(self.cli("journal")[0], 0)

    def test_a_decision_without_an_id_is_named_in_the_graph(self):
        for identifier in (None, "", b"\xff\xfe"):
            with self.subTest(identifier):
                self.setUp()
                self.runs("UPDATE runs SET id=? WHERE action='approve'", identifier)
                with closing(sqlite3.connect(self.state / "reviews.sqlite3")) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS reviews (draft_id TEXT, prior_id TEXT, request TEXT, status TEXT, feedback TEXT)")
                    db.execute("INSERT INTO reviews(draft_id, request, status, feedback) VALUES (?,'{\"brief\":{}}','changes_requested','x')", (b"\xff" if identifier else identifier,))
                found = self.tool("jarvis_graph_search", limit=200)
                json.dumps(found)
                missing = " ".join(found["missing"])
                self.assertIn("An approval without an ID", missing)
                self.assertIn("A request for changes without the ID", missing)

    def test_an_undamaged_folder_says_nothing_of_damage(self):
        self.assertNotIn("unreadable", self.tool("jarvis_recall"))
        self.assertNotIn("unreadable", self.tool("jarvis_list_runs"))
        self.assertNotIn("unreadable", self.tool("jarvis_get_run", run_id=self.study))

    def test_a_run_shows_what_can_still_be_read(self):
        self.runs("UPDATE runs SET input='{\"a\"' WHERE id=?", self.study)
        found = self.tool("jarvis_get_run", run_id=self.study)
        self.assertEqual((found["status"], found["evidence_sha256"]), ("unreadable", None))
        self.assertTrue(found["unreadable"])
        self.assertNotEqual((self.finding() or {}).get("evidence_status"), "verified")
        db = Journal.reader(self.state)
        self.addCleanup(db.db.close)
        with self.assertRaisesRegex(Unreadable, "Nothing may rely on this run"):
            db.get(self.study)

    def test_a_damaged_draft_is_not_approved_and_starts_no_study(self):
        self.runs("UPDATE runs SET input='[]' WHERE id=?", self.draft)
        code, text = self.cli("preflight", self.order, "--dataset-id", "packet-v1")
        self.assertNotIn("AttributeError", text)
        self.refused("jarvis_create_work_order", approval_id="0" * 32)
        self.runs("UPDATE runs SET input='{' WHERE id=?", self.draft)
        code, text = self.cli("preflight", self.order, "--dataset-id", "packet-v1")
        self.assertFalse(code == 0 and json.loads(text)["may_start"], text)
        self.assertNotIn("Expecting", text)
        self.assertIn("The draft behind this order cannot be read", text)

    def test_a_parent_or_telemetry_of_the_wrong_kind_stops_nothing(self):
        self.runs("UPDATE runs SET parent=? WHERE id=?", b"\xff", self.order)
        self.tool("jarvis_recall")
        self.assertIn({"record": "parent", "what": "This part of the record cannot be read."}, self.tool("jarvis_get_run", run_id=self.order)["unreadable"])
        self.assertIn("cannot be read", self.cli("preflight", self.order, "--dataset-id", "packet-v1")[1])
        self.runs("UPDATE runs SET telemetry='{}' WHERE id=?", self.draft)
        self.assertIsNone(self.tool("jarvis_get_run", run_id=self.draft)["trace"])

    def test_a_study_whose_idea_has_the_wrong_form_stops_no_search(self):
        self.runs("UPDATE runs SET input=json_set(input, '$.profile_snapshot.profile_sha256', json('[1]')) WHERE id=?", self.study)
        self.assertTrue(self.tool("jarvis_search_studies", query="implied volatility")["candidates"])
        self.assertNotEqual((self.finding() or {}).get("evidence_status"), "verified")

    def test_a_status_that_is_no_text_is_refused_plainly(self):
        self.runs("UPDATE runs SET status=? WHERE id=?", b"\xff", self.draft)
        self.assertIn("cannot be read", json.dumps(self.tool("jarvis_get_run", run_id=self.draft)))


class ConclusionTests(Damaged):
    def damage(self, change, seq=1):
        with closing(sqlite3.connect(self.state / "interpretations.sqlite3")) as db:
            item = json.loads(db.execute("SELECT payload FROM interpretations WHERE seq=?", (seq,)).fetchone()[0])
        change(item)
        self.conclusions("UPDATE interpretations SET payload=? WHERE seq=?", json.dumps(item), seq)

    def test_a_conclusion_without_a_field_is_named_and_not_used(self):
        self.assertEqual(self.finding()["rationale"], "Three pairs are too few.")
        for change in (lambda item: item.pop("revisit"), lambda item: item.update(revisit=None), lambda item: item.update(rationale=5), lambda item: item.update(conclusion=["x"]),
                       lambda item: item.update(conclusion="proven"), lambda item: item.update(rationale="\ud800")):
            self.setUp()
            self.damage(change)
            found = self.tool("jarvis_recall")
            self.assertEqual([(item["record"], item["run_id"]) for item in found["unreadable"]], [("conclusion 1", self.study)])
            self.assertIn("cannot be read", self.finding()["conclusion_note"])
            self.assertNotEqual(self.finding().get("rationale"), "Three pairs are too few.")

    def test_an_unreadable_later_conclusion_does_not_bring_the_earlier_one_back(self):
        self.conclude("unsupported")
        self.damage(lambda item: item.pop("revisit"), seq=2)
        self.assertNotEqual(self.finding().get("rationale"), "Three pairs are too few.")
        self.assertIn("conclusion_note", self.finding())
        graph = {node["id"]: node for node in self.tool("jarvis_graph_search", limit=200)["graph"]["nodes"] if node["kind"] == "conclusion"}
        self.assertEqual(sorted(node["state"] for node in graph.values()), ["damaged", "outdated"])
        self.conclude("inconclusive", "c-3", words="Recorded again.")
        self.assertEqual(self.finding()["rationale"], "Recorded again.")  # A new entry repairs it.
        self.assertNotIn("conclusion_note", self.finding())

    def test_a_lost_entry_before_the_newest_is_noticed(self):
        """Without the second one, the first would be in force again."""
        self.conclude("unsupported")
        self.conclude("promising", operation="c-3", run_id=self.other)
        self.assertEqual(self.finding()["conclusion"], "unsupported")
        self.conclusions("DELETE FROM interpretations WHERE seq=2")
        self.assertIn("conclusion 2 cannot be read, so no recorded conclusion is used", self.finding()["conclusion_note"])
        self.assertIn("conclusion 2", [item["record"] for item in self.tool("jarvis_recall")["unreadable"]])
        self.assertEqual(self.finding(self.other)["conclusion"], "promising")
        self.conclude("unsupported", operation="c-4")
        self.assertEqual(self.finding()["conclusion"], "unsupported")

    def test_an_entry_that_names_no_study_counts_against_all(self):
        self.conclusions("INSERT INTO interpretations(operation_id, payload) VALUES ('c-9', '{')")
        self.assertIn("conclusion_note", self.finding())
        self.assertIsNone(self.tool("jarvis_recall")["unreadable"][0]["run_id"])

    def test_nobody_says_that_no_conclusion_was_recorded_when_one_is_lost(self):
        self.conclude("promising", run_id=self.holdout)
        self.conclude("promising", operation="c-3", run_id=self.other)
        for change in ("UPDATE interpretations SET payload='{' WHERE seq=2", "DELETE FROM interpretations WHERE seq=2"):
            with self.subTest(change):
                self.conclusions(change)
                self.assertIn("One that cannot be read may be about it", self.finding(self.holdout)["conclusion_note"])
                found = self.tool("jarvis_research_gaps")
                gap, = [gap for gap in found["gaps"] if gap["kind"] == "holdout_without_conclusion"]
                self.assertIn("no conclusion that can be read was recorded for it. One that cannot be read may be about it.", gap["text"])
                self.assertTrue(any("nobody can tell which study it was about" in line for line in found["missing"]), found["missing"])
                # As in recall: the conclusion before it is not used any more, the one after it is.
                states = [node["state"] for node in self.tool("jarvis_graph_search", kinds=["conclusion"])["graph"]["nodes"] if node["state"] != "damaged"]
                self.assertEqual(sorted(states), ["current", "outdated"])


class CountTests(Damaged):
    def assessed(self):
        return self.tool("jarvis_assess_family", profile_id=self.idea)

    def test_a_damaged_attempt_is_still_counted(self):
        whole = self.assessed()
        self.assertNotIn("unreadable_entries", [item["kind"] for item in whole["history"]["gaps"]])
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            first = db.execute("SELECT min(seq) FROM attempts").fetchone()[0]
        for record in ("{", "[]", "{}", "5"):
            with self.subTest(record):
                self.runs("UPDATE attempts SET record=? WHERE seq=?", record, first)
                found = self.assessed()
                self.assertEqual(found["history"]["raw_attempts"], whole["history"]["raw_attempts"])
                self.assertIn("unreadable_entries", [item["kind"] for item in found["history"]["gaps"]])
                self.assertEqual(found["history"]["status"], "incomplete")

    def test_a_damaged_ending_and_a_lost_key_are_said(self):
        self.runs("UPDATE attempt_events SET details='{' WHERE seq=(SELECT min(seq) FROM attempt_events)")
        self.assertIn("unreadable_entries", [item["kind"] for item in self.assessed()["history"]["gaps"]])
        self.setUp()
        self.runs("DELETE FROM attempt_keys WHERE attempt=(SELECT min(seq) FROM attempts)")
        self.assertEqual(self.assessed()["history"]["status"], "incomplete")

    def test_a_result_whose_count_is_unknown_cannot_be_validated(self):
        self.runs("UPDATE attempts SET record='{'")
        refused = self.refused("jarvis_record_conclusion", operation_id="c-5", run_id=self.holdout, evidence_sha256=self.tool("jarvis_get_run", run_id=self.holdout)["evidence_sha256"],
                               conclusion="validated", rationale="r", revisit="r")
        self.assertTrue(refused)


    def test_a_damaged_key_is_said(self):
        key, attempt = "key=(SELECT min(key) FROM attempt_keys WHERE attempt=1)", "attempt=1"
        whole = self.assessed()["history"]
        self.assertEqual((whole["by_ending"]["declared"], whole["raw_attempts"]), (2, 6))
        for change in ("key='odd'", "key=x'ff'", "attempt=99"):
            with self.subTest(change):
                self.setUp()
                self.runs(f"UPDATE attempt_keys SET {change} WHERE {key} AND {attempt}")
                found = self.assessed()["history"]
                self.assertEqual(found["by_ending"]["declared"], 2)
                self.assertEqual((found["raw_attempts"] - found["by_ending"]["declared"], found["status"]), (4, "incomplete"))

    def test_a_damaged_exposure_register_calls_nothing_new(self):
        whole = self.assessed()["history"]
        for table, column in (("looks", "data"), ("looks", "role"), ("looks", "part"), ("seen", "digest"), ("seen", "part")):
            with self.subTest((table, column)):
                self.setUp()
                rewrite(self.state, (f"UPDATE {table} SET {column}='odd-' || {column} WHERE part=(SELECT min(part) FROM {table})", ()), name="exposure.sqlite3")
                found = self.assessed()["history"]
                self.assertEqual(found["raw_attempts"], whole["raw_attempts"])
                self.assertIn("looks_not_checked", [item["kind"] for item in found["gaps"]])
                db = Journal(self.state)
                self.addCleanup(db.db.close)
                fresh = exposure.check(db, "another", "holdout", {"observations": ([{"instrument": "AAA", "source_event_id": "1", "date": "2026-01-01"}], "date")})
                self.assertEqual(fresh["holdout_freshness"], "unknown")
                self.assertIn("Earlier looks at this holdout are unknown", self.cli("preflight", self.order, "--dataset-id", "packet-v1", "--partition", "holdout")[1])

    def test_a_lost_or_changed_digest_of_the_register_calls_nothing_new(self):
        """The rows of a holdout are gone, so the same events under another name would match nothing."""
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            rows = json.loads(db.execute("SELECT input FROM runs WHERE id=?", (self.holdout,)).fetchone()[0])["rows"]
        with closing(sqlite3.connect(self.state / "exposure.sqlite3")) as db:
            part = db.execute("SELECT part FROM looks WHERE look=?", (exposure._key("look", self.holdout),)).fetchone()[0]

        def again():
            with closing(Journal(self.state).db) as opened:
                db = Journal.__new__(Journal)
                db.db, db.deadline = opened, None
                return exposure.check(db, "another", "holdout", {"observations": (rows, "date")})["holdout_freshness"]
        self.assertEqual(again(), "repeated")
        other = "0" * 63
        for change in ("DELETE FROM seen WHERE part=?", "DELETE FROM seen WHERE digest IN (SELECT digest FROM seen WHERE part=? LIMIT 1)", "DELETE FROM looks WHERE seq=1 AND ''<>?",
                       f"INSERT INTO seen SELECT '{other}1', ?", f"UPDATE seen SET digest='{other}2' WHERE digest=(SELECT min(digest) FROM seen WHERE part=?)"):
            with self.subTest(change):
                self.setUp()
                rewrite(self.state, (change, (part,)), name="exposure.sqlite3")
                with closing(sqlite3.connect(self.state / "exposure.sqlite3")) as register:
                    self.assertTrue(exposure.damaged(register))
                self.assertIn("looks_not_checked", [item["kind"] for item in self.assessed()["history"]["gaps"]])
                self.assertNotEqual(again(), "fresh")
        self.setUp()  # A look is gone with all its rows, so only the numbering shows it.
        rewrite(self.state, ("DELETE FROM seen WHERE part=(SELECT part FROM looks WHERE seq=1)", ()), ("DELETE FROM looks WHERE seq=1", ()), name="exposure.sqlite3")
        with closing(sqlite3.connect(self.state / "exposure.sqlite3")) as register:
            self.assertTrue(exposure.damaged(register))
        self.setUp()
        rewrite(self.state, ("DELETE FROM seen", ()), name="exposure.sqlite3")
        self.assertEqual(again(), "unknown")

    def test_a_damaged_register_does_not_spoil_the_shared_one(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            rows = json.loads(db.execute("SELECT input FROM runs WHERE id=?", (self.holdout,)).fetchone()[0])["rows"]
        shared, healthy, new = self.state.parent / "shared.sqlite3", self.state.parent / "healthy", [{"instrument": "AAA", "source_event_id": "1", "date": "2026-01-01"}]
        healthy.mkdir()

        def ask(state, given):
            with closing(Journal(state).db) as opened:
                db = Journal.__new__(Journal)
                db.db, db.deadline = opened, None
                return exposure.check(db, "another", "holdout", {"observations": (given, "date")})["holdout_freshness"]
        whole = (self.state / "exposure.sqlite3").read_bytes()
        rewrite(self.state, ("DELETE FROM seen WHERE part=(SELECT part FROM looks WHERE look=?)", (exposure._key("look", self.holdout),)), name="exposure.sqlite3")
        with patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(shared)}):
            self.assertEqual([ask(self.state, new), ask(healthy, new)], ["unknown", "fresh"])
            self.assertEqual(ask(healthy, rows), "repeated")  # The lost look is still known from the study itself.
            (self.state / "exposure.sqlite3").write_bytes(whole)
            self.assertEqual([ask(self.state, new), ask(healthy, new)], ["fresh", "fresh"])
            with closing(sqlite3.connect(shared)) as register:
                self.assertFalse(exposure.damaged(register))

    def test_the_duplicate_check_repeats_no_words_of_python(self):
        file = max((self.state / "profiles" / self.idea).glob("*.json"))
        from kit import attempts
        subject = {"idea": {"profile_id": self.idea, "revision": int(file.stem)}}
        for content in (b"", b"\xff\xfe\x00"):
            file.write_bytes(content)
            found = attempts._related(type("History", (), {"state": self.state})(), [], subject, 1)
            self.assertEqual(found["status"], "not checked")
            for word in ("codec", "Expecting", str(self.state)):
                self.assertNotIn(word, found["note"])

    def test_a_whole_register_is_read_once_until_it_changes(self):
        with patch.object(exposure, "_whole", wraps=exposure._whole) as reading:
            for _ in range(3):
                self.assertNotIn("looks_not_checked", [item["kind"] for item in self.assessed()["history"]["gaps"]])
            self.assertEqual(reading.call_count, 1)
            rewrite(self.state, ("DELETE FROM seen WHERE digest=(SELECT min(digest) FROM seen)", ()), name="exposure.sqlite3")
            self.assertIn("looks_not_checked", [item["kind"] for item in self.assessed()["history"]["gaps"]])

    def test_a_damaged_status_or_ending_of_a_holdout_does_not_hide_it(self):
        def assessed():
            return self.tool("jarvis_assess_family", run_id=self.study)["history"]
        whole = assessed()
        self.assertEqual((whole["other_holdouts"]["evaluated"], whole["gaps"]), (1, []))
        ending = "UPDATE attempt_events SET details=json_set(details, '$.ending', '{}') WHERE kind='ended' AND attempt=(SELECT seq FROM attempts WHERE id=?)"
        for change in ("UPDATE runs SET status='zz' WHERE id=?", "UPDATE runs SET status='failed' WHERE id=?", "UPDATE runs SET status='running' WHERE id=?", ending.format("refused"), ending.format("aborted")):
            with self.subTest(change):
                self.setUp()
                self.runs(change, self.holdout)
                found = assessed()
                counts = found["other_holdouts"]
                self.assertEqual((found["status"], found["raw_attempts"]), ("incomplete", whole["raw_attempts"]))
                self.assertEqual(counts["evaluated"] + counts["unverifiable"], whole["other_holdouts"]["evaluated"])
                self.assertEqual((counts["evaluated"], counts["unverifiable"]), (0, 1))
                self.assertIn("doubtful_endings", [item["kind"] for item in found["gaps"]])

    def test_a_model_call_that_cannot_be_read_is_missed_aloud(self):
        self.runs("UPDATE runs SET telemetry='{' WHERE id=?", self.draft)
        self.assertIn("model_calls_not_read", [item["kind"] for item in self.assessed()["history"]["gaps"]])


class StandingTests(Damaged):
    def test_a_withdrawal_that_cannot_be_read_supports_nothing(self):
        for column, value in (("record", "{"), ("record", "{}"), ("kind", "odd"), ("record", '{"kind":"run"}')):
            with self.subTest((column, value)):
                self.setUp()
                self.runs(f"UPDATE standing_log SET {column}=? WHERE seq=1", value)
                self.assertFalse([item for item in self.tool("jarvis_recall")["findings"] if item.get("evidence_status") == "verified"])
                self.assertFalse(any(node["supports_conclusions"] for node in self.tool("jarvis_graph_search", limit=200)["graph"]["nodes"]))
                with standing.Standing(self.state) as found:
                    self.assertTrue(found.damaged)
                self.assertEqual(self.cli("standing")[0], 0)
                code, text = self.cli("preflight", self.order, "--dataset-id", "packet-v1")
                self.assertFalse(code == 0 and json.loads(text)["may_start"], text)

    def test_a_damaged_mark_in_the_register_supports_nothing(self):
        self.runs("DELETE FROM standing_log")
        for column, value in (("id", b"\xff"), ("journal", b"\xff"), ("journal", "odd")):
            with self.subTest((column, value)):
                rewrite(self.state, (f"UPDATE standing_marks SET {column}=?", (value,)), name="exposure.sqlite3")
                self.assertFalse([item for item in self.tool("jarvis_recall")["findings"] if item.get("evidence_status") == "verified"])

    def test_the_person_can_repeat_it(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            name = db.execute("SELECT id FROM standing_log WHERE seq=1").fetchone()[0]
        self.runs("UPDATE standing_log SET record='{' WHERE seq=1")
        standing.withdraw(self.state, "run", self.bad, reason="The panel had a wrong date.", by="Ana Ortiz", replaces=name)
        self.assertEqual(self.finding()["evidence_status"], "verified")
        self.assertNotEqual((self.finding(self.bad) or {}).get("evidence_status"), "verified")


class OtherTests(Damaged):
    def test_a_damaged_index_stops_neither_recall_nor_the_view(self):
        for change in ("run_id='7'", "snapshot=json_set(snapshot, '$.profile_id', json('[1]'))"):
            with self.subTest(change):
                self.setUp()
                self.runs(f"UPDATE outcome_index SET {change} WHERE run_id=?", self.other)
                self.tool("jarvis_recall")
                self.assertIn("text_fallback", self.tool("jarvis_view_evidence"))

    def test_a_study_without_an_id_is_still_counted_as_one_that_does_not_verify(self):
        self.assertEqual(len(outcomes.findings(self.state, everything=True)), len(outcomes.findings(self.state)))
        self.runs("UPDATE runs SET id=NULL WHERE id=?", self.other)
        self.assertIn("unreadable", [item["evidence_status"] for item in outcomes.findings(self.state, everything=True)])
        self.assertNotEqual(monitoring.report(self.state)["overall"], "within limits")

    def test_a_damaged_note_has_no_effect_and_is_named(self):
        self.tool("jarvis_remember", operation_id="n-1", kind="preference", key="units", value="bps")
        path = next(self.state.rglob("daily.sqlite3"))
        rewrite(path.parent, ("UPDATE notes SET value=? WHERE key='units'", (b"\xff",)), name=path.name)
        found = [item for item in self.tool("jarvis_list_preferences")["preferences"] if item.get("unreadable")]
        self.assertEqual([item["value"] for item in found], [""])
        self.tool("jarvis_daily", operation_id="d-1")

    def test_half_a_character_in_a_record_gives_a_plain_answer(self):
        for path in (self.state / "profiles").glob("*/1.json"):
            path.write_text(path.read_text(encoding="utf-8").replace("Does", HALF + " Does").replace("How did", HALF + " How did"), encoding="utf-8")
        self.tool("jarvis_list_profiles")
        self.refused("jarvis_get_profile", profile_id=self.idea)
        with patch.object(server.interpretations, "recall", return_value={"findings": ["\ud800"]}):
            self.assertIn("cannot send it, because a stored text in it is damaged", self.refused("jarvis_recall"))

    def test_a_damaged_research_review_does_not_stop_the_briefing(self):
        self.tool("jarvis_review_research", operation_id="r-1")
        path = next(self.state.rglob("reflection.sqlite3"))
        for number, payload in enumerate(("{", "5", "{}")):
            with self.subTest(payload):
                rewrite(path.parent, ("UPDATE revisions SET payload=?", (payload,)), name=path.name)
                found = self.tool("jarvis_daily", operation_id=f"d-{number}")
                self.assertTrue(found["items"])
                if number == 0:
                    self.assertIn("cannot be read", found["reflection"]["unreadable"])
                self.refused("jarvis_list_lessons") if payload != "{}" else None

    def test_a_damaged_intention_hides_its_item_and_stops_nothing(self):
        for number in (1, 2):
            self.tool("jarvis_suggest_memory", operation_id=f"m-{number}", kind="question", key=f"k{number}", value="What if?", said_by="person")
        path = next(self.state.rglob("memory.sqlite3"))
        rewrite(path.parent, ("UPDATE operations SET outcome=NULL WHERE rowid=(SELECT min(rowid) FROM operations)", ()), name=path.name)
        shown = self.tool("jarvis_list_memory")
        self.assertEqual([item["key"] for item in shown["items"] if item["kind"] == "question"], ["k2"])
        self.assertIn("cannot be read", shown["missing"][0])
        self.assertIsNone(self.tool("jarvis_graph_search")["error"])
        self.tool("jarvis_list_preferences")
        self.tool("jarvis_daily", operation_id="d-1")

    def test_a_forgetting_that_cannot_be_read_still_hides_the_item(self):
        self.tool("jarvis_suggest_memory", operation_id="m-1", kind="question", key="k1", value="What if?", said_by="person")
        path = next(self.state.rglob("memory.sqlite3"))
        for data in (None, "{", "[]"):
            with self.subTest(data):
                rewrite(path.parent, ("UPDATE operations SET outcome=NULL, action='forget', data=?", (data,)), name=path.name)
                shown = self.tool("jarvis_list_memory")
                self.assertNotIn("k1", [item["key"] for item in shown["items"]])
                self.assertTrue(shown["missing"])
                self.assertIsNone(self.tool("jarvis_graph_search")["error"])
                self.tool("jarvis_list_preferences")

    def test_a_damaged_earlier_briefing_does_not_stop_the_next(self):
        self.tool("jarvis_daily", operation_id="d-1")
        path = next(self.state.rglob("daily.sqlite3"))
        for items in ("{", "[5]", '[{"a": 1}]'):
            with self.subTest(items):
                rewrite(path.parent, ("UPDATE briefings SET items=? WHERE operation_id='d-1'", (items,)), name=path.name)
                found = self.tool("jarvis_daily", operation_id="d-2")
                self.assertTrue(found["items"])
                self.assertIn("no changes since then", found["unreadable"][0]["what"])
                if items == "{":
                    self.refused("jarvis_daily", operation_id="d-1")


class PersonalTests(Damaged):
    """One bad entry about the person is left out and named. The others stay, and it can still be forgotten."""

    def change(self, name, sql, *values):
        path = next((self.state / "personal").rglob(name))
        rewrite(path.parent, (sql, values), name=name)

    def named(self):
        """(items by ID, what is missing) of the list, after every tool that reads the items answered."""
        for name, arguments in (("jarvis_graph_search", {}), ("jarvis_research_gaps", {})):
            found = self.tool(name, **arguments)
            self.assertIsNone(found["error"], name)
            self.assertTrue(found["missing"], name)
        found = self.tool("jarvis_list_memory")
        self.assertIsNone(found["error"])
        return {item["item_id"]: item for item in found["items"]}, found["missing"]

    def test_a_bad_item_is_left_out_and_can_be_forgotten(self):
        first = self.tool("jarvis_suggest_memory", operation_id="i-1", kind="question", key="costs", value="What about SECRETWORD?", said_by="person")["item"]
        second = self.tool("jarvis_suggest_memory", operation_id="i-2", kind="question", key="x", value="And the spread?", said_by="person")["item"]
        self.tool("jarvis_link_records", operation_id="i-3", start=f"study:{self.study}", end=f"study:{self.other}", relation="may_explain", said_by="person")
        sound = Path(tempfile.mkdtemp(dir=self.root)) / "sound"
        shutil.copytree(self.state, sound)
        changes = [f"{column}={value}" for column, value in (("reported_by", "'7'"), ("reported_by", "'['"), ("key", "x'ff'"), ("about", "''"), ("about", "'[5]'"), ("reported_by", "'NaN'"), ("said_by", "''"), ("said_by", "'zz'"), ("kind", "'zz'"),
                                                              ("status", "'zz'"), ("source", "'7'"), ("earlier", "'[1]'"), ("created_at", "x'07'"), ("salt", "x'00'"), ("confirmed", "'zz'"), ("relation", "'zz'"), ("value", "x'07'"),
                                                              ("about", "'" + "[" * 3000 + "]" * 3000 + "'"), ("item_id", "NULL"), ("item_id", "'odd'"))]
        for number, change in enumerate(changes):
            with self.subTest(change[:40]):
                shutil.copytree(sound, self.state, dirs_exist_ok=True)
                self.change("memory.sqlite3", f"UPDATE items SET {change} WHERE item_id=?", first["item_id"])
                found, missing = self.named()
                self.assertNotIn(first["item_id"], found)
                self.assertEqual(found[second["item_id"]]["value"], "And the spread?")
                line, = missing
                self.assertNotIn("SECRETWORD", line)
                if "item_id" not in change:
                    self.assertIn(first["item_id"], line)
                name, version = (word.rstrip(".") for word in line.split() if word.startswith(("memory:", "damaged-")))
                self.assertEqual(self.tool("jarvis_decide_memory", operation_id=f"d-{number}", item_id=name, version=version, decision="confirm")["error"]["code"], "storage_unavailable")
                self.assertEqual(self.tool("jarvis_forget_memory", operation_id=f"w-{number}", item_id=name, version="damaged-0")["error"]["code"], "changed")
                done = self.tool("jarvis_forget_memory", operation_id=f"f-{number}", item_id=name, version=version)
                self.assertEqual((done["error"], done["operation"]["outcome"]), (None, "forgotten"))
                self.assertEqual(self.tool("jarvis_list_memory")["missing"], [])
                self.assertNotIn(b"SECRETWORD", next((self.state / "personal").rglob("memory.sqlite3")).read_bytes())

    def test_a_bad_note_is_left_out_and_can_be_forgotten(self):
        self.tool("jarvis_remember", operation_id="n-1", kind="preference", key="units", value="SECRETWORD bps")
        self.tool("jarvis_remember", operation_id="n-2", kind="preference", key="language", value="German")
        self.tool("jarvis_daily", operation_id="n-3")
        sound = Path(tempfile.mkdtemp(dir=self.root)) / "sound"
        shutil.copytree(self.state, sound)
        note = "seq=(SELECT seq FROM notes WHERE key='units')"
        changes = [f"UPDATE note_marks SET {change} WHERE {note}" for change in ("reported_by='7'", "reported_by='{'", "about=''", "about='5'", "said_by=''", "said_by='zz'", "salt=x'07'", "confirmed=9")]
        changes += [f"UPDATE notes SET {change} WHERE {note}" for change in ("value=x'ff'", "kind='zz'", "key=x'ff'", "kind=7", "created=x'07'")]
        for number, change in enumerate(changes):
            with self.subTest(change):
                shutil.copytree(sound, self.state, dirs_exist_ok=True)
                self.change("daily.sqlite3", change)
                found, missing = self.named()
                self.assertEqual([item["value"] for item in found.values() if item["kind"] == "preference"], ["German"])
                line, = missing
                self.assertNotIn("SECRETWORD", line)
                name, version = (word.rstrip(".") for word in line.split() if word.startswith(("note:", "damaged-")))
                done = self.tool("jarvis_forget_memory", operation_id=f"f-{number}", item_id=name, version=version)
                self.assertEqual((done["error"], done["operation"]["outcome"]), (None, "forgotten"))
                self.assertEqual(self.tool("jarvis_list_memory")["missing"], [])
                self.assertNotIn(b"SECRETWORD", next((self.state / "personal").rglob("daily.sqlite3")).read_bytes())

    def test_a_bad_conversation_is_left_out_and_can_be_forgotten(self):
        said = [{"id": f"talk-{number}", "date": "2026-01-03", "text": text} for number, text in enumerate(("About SECRETWORD.", "About gaps."))]
        self.tool("jarvis_review_research", operation_id="r-1", conversations=said)
        self.tool("jarvis_list_memory")
        sound = Path(tempfile.mkdtemp(dir=self.root)) / "sound"
        shutil.copytree(self.state, sound)
        for number, change in enumerate(("sources SET payload='{\"text\":\"SECRETWORD'", "sources SET payload=json_set(payload, '$.text', 5)", "conversation_marks SET salt=x'ff'", "conversation_marks SET created=x'ff'")):
            with self.subTest(change):
                shutil.copytree(sound, self.state, dirs_exist_ok=True)
                self.change("reflection.sqlite3", f"UPDATE {change} WHERE source_id='conversation:talk-0'")
                found, (line,) = self.named()
                self.assertEqual([item["value"] for item in found.values() if item["kind"] == "conversation"], ["About gaps."])
                name, version = (word.rstrip(".") for word in line.split() if word.startswith(("review:", "damaged-")))
                done = self.tool("jarvis_forget_memory", operation_id=f"f-{number}", item_id=name, version=version)
                self.assertEqual((done["error"], done["operation"]["outcome"]), (None, "forgotten"))
                self.assertEqual(self.tool("jarvis_list_memory")["missing"], [])
                self.assertNotIn(b"SECRETWORD", next((self.state / "personal").rglob("reflection.sqlite3")).read_bytes())

    def test_a_note_without_a_speaker_is_the_persons(self):
        """Notes of earlier versions have none."""
        self.tool("jarvis_remember", operation_id="n-1", kind="preference", key="units", value="bps")
        self.change("daily.sqlite3", "UPDATE note_marks SET said_by=NULL")
        found = self.tool("jarvis_list_memory")
        self.assertEqual(([item["said_by"] for item in found["items"] if item["key"] == "units"], found["missing"]), (["person"], []))

    def test_a_priority_that_cannot_be_read_is_unknown_not_active(self):
        with closing(sqlite3.connect(next((self.state / "personal").rglob("daily.sqlite3")))) as db:
            paused = "idea:" + db.execute("SELECT profile_id FROM notes WHERE value='paused'").fetchone()[0]

        def proposed():
            found = self.tool("jarvis_research_gaps", limit=200)
            return [gap["kind"] for gap in found["gaps"] if paused in gap["ids"]], " ".join(found["missing"]), found["note"], found["gaps"]
        self.assertNotIn(paused, proposed()[1])
        self.assertNotIn("unreadable", self.tool("jarvis_recall", query="volatility"))
        for change in ("value='7'", "value=x'ff'", "kind='zz'", "key='odd'"):
            with self.subTest(change):
                self.setUp()
                self.change("daily.sqlite3", f"UPDATE notes SET {change} WHERE value='paused'")
                kinds, missing, note, gaps = proposed()
                self.assertEqual(kinds, [])
                self.assertIn(paused, missing)
                self.assertIn(paused, note)
                self.assertTrue(gaps)  # Other ideas are still proposed.
                idea = paused.partition(":")[2]
                self.assertIn(idea, " ".join(self.tool("jarvis_search_studies", query="Does selling index volatility pay after a calm month?")["warnings"]))
                self.assertIn(idea, json.dumps(self.tool("jarvis_recall", query="volatility")["unreadable"]))
        for change in ("profile_id=NULL", "profile_id='another'"):  # It may be about any idea.
            with self.subTest(change):
                self.setUp()
                self.change("daily.sqlite3", f"UPDATE notes SET {change} WHERE value='paused'")
                self.assertNotIn("untested_idea", [gap["kind"] for gap in proposed()[3]])
        for change in ("value='7'", "kind='zz'"):  # A later priority says what holds.
            with self.subTest(later=change):
                self.setUp()
                self.change("daily.sqlite3", f"UPDATE notes SET {change} WHERE value='paused'")
                self.tool("jarvis_remember", operation_id="p-9", kind="priority", key="priority", value="normal", profile_id=paused.partition(":")[2])
                self.assertIn("untested_idea", proposed()[0])


class NestedTests(Damaged):
    """3,000 lists inside each other are more than Python reads. They damage their own record only."""
    DEEP = "[" * 3000 + "]" * 3000

    def test_a_record_that_is_nested_too_deeply_hides_no_other(self):
        profile = Path("profiles") / self.idea / "1.json"
        topic = Path("topics") / "topic-deep.json"
        changes = {"output": lambda: self.runs("UPDATE runs SET output=? WHERE id=?", self.DEEP, self.other), "input": lambda: self.runs("UPDATE runs SET input=? WHERE id=?", self.DEEP, self.other),
                   "profile": lambda: (self.state / profile).write_text(self.DEEP), "topic": lambda: ((self.state / topic).parent.mkdir(exist_ok=True), (self.state / topic).write_text(self.DEEP)),
                   "conclusion": lambda: self.conclusions("UPDATE interpretations SET payload=?", self.DEEP), "review": lambda: rewrite(self.state, ("UPDATE reviews SET request=?", (self.DEEP,)), name="reviews.sqlite3")}
        for name, change in changes.items():
            with self.subTest(name):
                self.setUp()
                change()
                if name != "profile":
                    self.assertEqual(self.finding()["evidence_status"], "verified")
                self.assertGreater(len(self.tool("jarvis_list_runs")["runs"]), 5)
                self.assertEqual(self.tool("jarvis_list_profiles")["total"], 3)
                self.assertTrue(self.tool("jarvis_list_topics"))
                self.assertTrue(self.tool("jarvis_daily", operation_id="d")["items"])
                for tool in ("jarvis_monitoring", "jarvis_graph_search", "jarvis_view_evidence"):
                    self.tool(tool)

    def test_research_jobs_answer_in_their_form(self):
        folder = next((self.state / "research").rglob("head.json")).parent
        for name in ("head.json", "ledger.jsonl"):
            with self.subTest(name):
                self.setUp()
                (self.state / folder.relative_to(folder.parents[2]) / name).write_text(self.DEEP + "\n")
                found = self.tool("jarvis_research_status")
                self.assertEqual((found["contract"], found["error"], found["totals"]["damaged_jobs"]), ("jarvis.research/1", None, 1))
                self.assertEqual(self.tool("jarvis_research_status", job_id=self.job)["error"]["code"], "record_damaged")


class WordsTests(Damaged):
    """An error says what is wrong in Jarvis's words and shows no folder of the person."""

    def told(self, text):
        for word in ("codec", "Expecting value", "subscriptable", "'order_id'", "attribute", str(self.state), str(self.state).replace("\\", "\\\\"), self.root.name):
            self.assertNotIn(word, text)

    def test_a_file_of_an_idea_that_cannot_be_read(self):
        path = self.state / "profiles" / self.idea / "1.json"
        for content in (b"\xff\xfe", b"", b"NaN", b"[]", b"{}", b'{"a":1e999}'):
            with self.subTest(content):
                path.write_bytes(content)
                found = self.tool("jarvis_list_profiles")
                self.assertEqual(found["total"], 3)
                error, = [item["error"] for item in found["profiles"] if item["profile_id"] == self.idea]
                self.assertIn("This profile cannot be read.", error)
                self.told(error)
                self.told(json.dumps(self.tool("jarvis_daily", operation_id=content.hex() or "none"), ensure_ascii=False))
                self.told(self.refused("jarvis_get_profile", profile_id=self.idea))

    def test_a_study_on_a_damaged_chain(self):
        for change in ("output='{}'", "output='[]'", "output=NULL", "output='null'", "output=json_remove(output, '$.approved')"):
            with self.subTest(change):
                self.setUp()
                self.runs(f"UPDATE runs SET {change} WHERE id=?", self.order)
                self.told(self.refused("jarvis_run_study", order_id=self.order, dataset_id="packet-v1"))
        for change in ("output='{}'", "output='[]'", "output=NULL"):
            with self.subTest(framing=change):
                self.setUp()
                self.runs(f"UPDATE runs SET {change} WHERE action='framing'")
                self.told(self.refused("jarvis_run_study", order_id=self.order, dataset_id="packet-v1"))

    def test_half_a_character_damages_its_own_record(self):
        for text, whole in (("\U0001f600", True), ("\\ud800", True), ("\ud800", False), ("\ud800" + "\U0001f600", False), ("\U0001f600\udc00", False)):
            with self.subTest(ascii(text)):
                if whole:
                    self.assertEqual(store.loads(json.dumps([text])), [text])
                else:
                    self.assertRaises(json.JSONDecodeError, store.loads, json.dumps([text]))
        for column in ("output", "input"):
            with self.subTest(column):
                self.setUp()
                rewrite(self.state, (f"UPDATE runs SET {column}=substr({column},1,length({column})-1)||',\"odd\":\"{HALF}\"}}' WHERE id=?", (self.other,)))
                for name, arguments in (("jarvis_recall", {}), ("jarvis_list_runs", {}), ("jarvis_daily", {"operation_id": "d"}), ("jarvis_assess_family", {"run_id": self.study}), ("jarvis_graph_search", {}), ("jarvis_investigate", {"position": 1})):
                    json.dumps(self.tool(name, **arguments), ensure_ascii=False).encode()
        for column, path in (("output", "$.analysis_method.name"), ("input", "$.arguments.dataset_id")):  # What the standing of a study is worked out from.
            with self.subTest(path):
                self.setUp()
                standing.withdraw(self.state, "run", self.bad, reason="The panel had a wrong date.", by="Ana Ortiz")
                self.runs(f"UPDATE runs SET {column}=replace(json_set({column}, '{path}', 'HALF'), 'HALF', ?) WHERE id=?", HALF, self.other)
                for name in ("jarvis_list_runs", "jarvis_recall"):
                    json.dumps(self.tool(name), ensure_ascii=False).encode()

    def test_half_a_character_in_a_topic_hides_no_other_topic(self):
        whole = self.tool("jarvis_list_topics")
        folder = self.state / "topics"
        folder.mkdir(exist_ok=True)
        (folder / "topic-half.json").write_text('{"schema_version":2,"topic_id":"half","name":"x' + HALF + '","scope":"Listed equities.","market":["equities"]}')
        found = self.tool("jarvis_list_topics")
        text = json.dumps(found, ensure_ascii=False)
        text.encode()
        self.assertIn("topic-half.json cannot be used", text)
        self.assertGreater(len(text), len(json.dumps(whole, ensure_ascii=False)))

    def test_a_letter_that_is_no_unicode_damages_its_own_record(self):
        broken = "CAST(substr({0},1,3)||x'ff'||substr({0},4) AS TEXT)"
        for column in ("output", "input", "status", "created"):
            with self.subTest(column):
                self.setUp()
                self.runs(f"UPDATE runs SET {column}={broken.format(column)} WHERE id=?", self.other)
                self.assertEqual(self.finding()["evidence_status"], "verified")
                self.assertNotEqual((self.finding(self.other) or {}).get("evidence_status"), "verified")
                self.assertTrue(self.tool("jarvis_list_runs")["runs"])


class InputTests(unittest.TestCase):
    """What no client should send. The library drops what it cannot read, so the client would wait for ever."""

    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        environment = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")} | {"JARVIS_STATE_DIR": held.name}
        self.program = subprocess.Popen([sys.executable, "-B", str(ROOT / "server.py")], cwd=ROOT, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.lines = Queue()
        reader = Thread(target=lambda: [self.lines.put(json.loads(line)) for line in self.program.stdout])
        reader.start()

        def end():
            self.program.stdin.close()
            self.program.wait(20)
            reader.join()
            self.program.stdout.close()
        self.addCleanup(end)
        self.ask(0, b'{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}', 60)
        self.send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}')

    def send(self, line):
        self.program.stdin.write(line + b"\n")
        self.program.stdin.flush()

    def ask(self, identifier, line, seconds=5):
        self.send(line)
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                found = self.lines.get(timeout=left)
            except Empty:
                break
            if found.get("id") == identifier:
                return found
        self.fail(f"No answer to request {identifier}.")

    def test_every_request_gets_an_answer_and_the_next_one_works(self):
        values = {"half a character": '"\\ud800"', "raw half": '"\ud800"', "nested lists": "[" * 5000 + "]" * 5000, "very deep": "[" * 100000 + "]" * 100000, "nested objects": '{"a":' * 5000 + "1" + "}" * 5000,
                  "many digits": "9" * 5000, "beyond a float": "1e999", "control characters": '"a\\u0000\\u0007\\u001b[31m"', "raw control": '"a\tb"', "no JSON": "nope"}
        for number, (name, value) in enumerate(values.items(), 1):
            for tool, arguments in (("jarvis_list_runs", '{"x":%s}'), ("jarvis_graph_search", '{"text":%s}'), ("jarvis_remember", '{"operation_id":"o","kind":"preference","key":"k","value":%s}')):
                with self.subTest(name, tool=tool):
                    line = '{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"%s","arguments":%s}}' % (number, tool, arguments % value)
                    found = self.ask(number, line.encode("utf-8", "surrogatepass"))
                    self.assertIn("result", found)
                    if name in ("half a character", "nested lists", "very deep", "nested objects", "no JSON"):
                        self.assertTrue(found["result"]["isError"])
                        self.assertIn("Jarvis could not read this request", found["result"]["content"][0]["text"])
        self.assertEqual(self.ask(99, b'{"jsonrpc":"2.0","id":99,"method":"ping"}')["result"], {})

    def test_other_methods_get_an_error_of_the_protocol(self):
        for identifier, line in ((1, b'{"jsonrpc":"2.0","id":1,"method":"tools/list","params":"x"}'), ("two", b'{"jsonrpc":"2.0","id":"two","method":"\\ud800"}'), (3, b'{"jsonrpc":"2.0","id":3,"method":"ping","par')):
            self.assertEqual(self.ask(identifier, line)["error"]["code"], -32600)

    def test_a_long_broken_line_does_not_keep_the_server_busy(self):
        start, size = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"t":"', 1_000_000
        for name, rest in {"quotes": '\\"a' * (size // 3), "bare quotes": '"' * size, "backslashes": "\\" * size, "odd backslashes": "\\" * (size + 1), "one text": "a" * size, "spaces": '"' + " " * size,
                           "brackets": '"' + "[" * size, "pairs": '"' + "[]" * (size // 2), "fields": '",' + '"a":1,' * (size // 6), "a word": '",' + "a" * size}.items():
            with self.subTest(name):
                began = time.perf_counter()
                self.assertEqual(server.outer_fields(start + rest)["id"], 1)
                self.assertLess(time.perf_counter() - began, 2)
        self.assertIn("cut off", self.ask(1, (start + '\\"a' * (size // 3)).encode(), 10)["result"]["content"][0]["text"])

    def test_an_answer_of_the_client_gets_none(self):
        for rest in ('"result":{"a":"\\ud800"}', '"error":{"code":1,"message":"\\ud800"}', '"result":"\\ud800"'):
            self.send(b'{"jsonrpc":"2.0","id":8,"method":"tools/call",' + rest.encode() + b"}")
        self.send(b'{"jsonrpc":"2.0","id":9,"method":"ping"}')
        self.assertEqual(self.lines.get(timeout=10)["id"], 9)
        self.assertIsNone(server.outer_fields('{"id":{"a":1},"method":"x"}')["id"])

    def test_the_id_is_that_of_the_request_only(self):
        line = '{"params":{"id":7,"name":"\\"id\\":8"},"jsonrpc":"2.0","id":5,"method":"tools/call","x":"\\ud800"}'
        self.assertEqual(server.outer_fields(line)["id"], 5)
        self.assertTrue(self.ask(5, line.encode())["result"]["isError"])


if __name__ == "__main__":
    unittest.main()

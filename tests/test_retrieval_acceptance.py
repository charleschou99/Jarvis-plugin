"""Public MCP retrieval acceptance over disposable synthetic state."""
import sqlite3
from contextlib import closing
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.check_mcp import call, workflow


class RetrievalAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jarvis-retrieval-")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        self.cwd = Path(self.temp.name) / "cwd"
        self.cwd.mkdir()

    def params(self):
        return StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
            cwd=str(self.cwd), env={"JARVIS_STATE_DIR": str(self.state), "PYTHONUTF8": "1"})

    def counts(self):
        path = self.state / "journal.sqlite3"
        runs = []
        if path.exists():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                runs = db.execute("SELECT action, count(*) FROM runs GROUP BY action").fetchall()
        revisions = sorted(str(p.relative_to(self.state)) for p in (self.state / "profiles").glob("*/*.json"))
        return runs, revisions

    async def test_retrieval_preserves_paused_history_and_is_read_only(self):
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                report = await workflow(session, "index-options")
                finding = (await call(session, "jarvis_recall", {"run_id": report["run_id"]}))["findings"][0]
                pid = finding["profile_id"]
                profile = await call(session, "jarvis_get_profile", {"profile_id": pid, "revision": finding["revision"]})
                question = profile["research"]["question"]
                await call(session, "jarvis_record_conclusion", {"operation_id": "interpret", "run_id": report["run_id"],
                    "evidence_sha256": finding["evidence_sha256"], "conclusion": "unsupported",
                    "rationale": "Synthetic estimate is negative.", "revisit": "A new authorized sample."})
                await call(session, "jarvis_remember", {"operation_id": "pause", "kind": "priority", "key": "priority", "value": "paused", "profile_id": pid})
                await call(session, "jarvis_revise_profile", {"profile_id": pid, "expected_revision": finding["revision"],
                    "operation_id": "revise", "changes": {"window": "A different holding period"}})
                before = self.counts()
                response = await call(session, "jarvis_search_studies", {"query": question, "include_paused": True})
                matching = [c for c in response["candidates"] if c.get("run_id") == report["run_id"]]
                self.assertTrue(matching, response)
                self.assertEqual(matching[0]["revision"], finding["revision"])
                self.assertEqual(matching[0]["conclusion"], "unsupported")
                self.assertIn("sample", matching[0]["revisit"])
                reproduction = await call(session, "jarvis_search_studies", {"query": question, "reproduce": True, "include_paused": True})
                self.assertEqual(reproduction["match_class"], "reproduction")
                self.assertTrue(reproduction["reproduction_requested"])
                self.assertIn("No reproduction has been executed", reproduction["next_step"])
                self.assertIn(report["run_id"], {row["run_id"] for row in
                              reproduction["candidates"][0]["evidence_scope"]["verified_runs"]})
                self.assertTrue(any(c.get("run_id") == report["run_id"] for c in reproduction["candidates"]))
                unknown = await call(session, "jarvis_search_studies", {"query": "Do lunar algae predict interstellar rainfall?"})
                self.assertEqual(unknown["match_class"], "new")
                self.assertFalse(unknown["candidates"])
                self.assertEqual(before, self.counts())
                daily = await call(session, "jarvis_daily", {"operation_id": "after-search"})
                self.assertFalse(any(item["profile_id"] == pid for item in daily["items"]))

    async def test_paused_idea_leaves_search_but_stays_reachable_and_resumes(self):
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                report = await workflow(session, "index-options")
                finding = (await call(session, "jarvis_recall", {"run_id": report["run_id"]}))["findings"][0]
                pid = finding["profile_id"]
                profile = await call(session, "jarvis_get_profile", {"profile_id": pid, "revision": finding["revision"]})
                question = profile["research"]["question"]
                active = await call(session, "jarvis_search_studies", {"query": question})
                self.assertEqual(active["candidates"][0]["profile_id"], pid)
                self.assertEqual(active["coverage"]["paused_left_out"], 0)
                briefing = await call(session, "jarvis_daily", {"operation_id": "before-park"})
                await call(session, "jarvis_remember", {"operation_id": "park", "kind": "priority", "key": "priority", "value": "paused", "profile_id": pid})
                parked = await call(session, "jarvis_search_studies", {"query": question})
                self.assertEqual(parked["candidates"], [])
                self.assertEqual(parked["match_class"], "new")
                self.assertEqual(parked["coverage"]["paused_left_out"], 1)
                self.assertEqual([set(row) for row in parked["paused_matches"]], [{"profile_id", "question", "conclusion"}])
                self.assertEqual(parked["paused_matches"][0]["profile_id"], pid)
                self.assertTrue(any("include_paused" in warning for warning in parked["warnings"]))
                included = await call(session, "jarvis_search_studies", {"query": question, "include_paused": True})
                self.assertEqual(included["candidates"][0]["run_id"], report["run_id"])
                self.assertNotIn("paused_matches", included)
                # Direct lookups reach the parked study; a bare question does not.
                self.assertEqual((await call(session, "jarvis_recall", {"profile_id": pid}))["findings"][0]["run_id"], report["run_id"])
                self.assertEqual((await call(session, "jarvis_recall", {"run_id": report["run_id"]}))["findings"][0]["profile_id"], pid)
                by_question = await call(session, "jarvis_recall", {"query": question[:30]})
                self.assertEqual(by_question["findings"], [])
                self.assertEqual(by_question["paused_left_out"], 1)
                self.assertEqual((await call(session, "jarvis_get_profile", {"profile_id": pid}))["profile_id"], pid)
                looked = await call(session, "jarvis_investigate", {"position": 1, "briefing_id": briefing["briefing_id"]})
                self.assertEqual(looked["current"]["profile_id"], pid)
                self.assertTrue(await call(session, "jarvis_view_evidence", {"profile_id": pid}))
                await call(session, "jarvis_remember", {"operation_id": "resume", "kind": "priority", "key": "priority", "value": "normal", "profile_id": pid})
                back = await call(session, "jarvis_search_studies", {"query": question})
                self.assertEqual(back["candidates"][0]["profile_id"], pid)
                self.assertEqual(back["coverage"]["paused_left_out"], 0)

    async def test_public_restart_recalls_verified_research_without_writes(self):
        # Only the synthetic workflow and the temporary state directory are used.
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                report = await workflow(session, "index-options")
                finding = (await call(session, "jarvis_recall", {"run_id": report["run_id"]}))["findings"][0]
                pid = finding["profile_id"]
                profile = await call(session, "jarvis_get_profile", {"profile_id": pid, "revision": finding["revision"]})
                question = profile["research"]["question"]
                await call(session, "jarvis_record_conclusion", {"operation_id": "restart-conclusion", "run_id": report["run_id"],
                    "evidence_sha256": finding["evidence_sha256"], "conclusion": "unsupported",
                    "rationale": "Synthetic estimate is negative.", "revisit": "Revisit with a new authorized sample."})
                await call(session, "jarvis_remember", {"operation_id": "restart-pause", "kind": "priority", "key": "priority", "value": "paused", "profile_id": pid})
                await call(session, "jarvis_revise_profile", {"profile_id": pid, "expected_revision": finding["revision"],
                    "operation_id": "restart-revise", "changes": {"window": "A different holding period"}})

        def state_snapshot():
            # Compare the full logical database and all non-SQLite files, including
            # evidence and revisions; ignore SQLite's transient WAL/SHM files.
            db_path = self.state / "journal.sqlite3"
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                database = tuple(db.iterdump())
            files = {str(p.relative_to(self.state)): p.read_bytes() for p in self.state.rglob("*")
                     if p.is_file() and not p.name.startswith("journal.sqlite3")}
            return database, files

        before = state_snapshot()
        # A second stdio server process proves that no in-process cache is needed.
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await call(session, "jarvis_search_studies", {"query": question, "include_paused": True})
                candidate = next(c for c in result["candidates"] if c.get("run_id") == report["run_id"])
                self.assertEqual(candidate["revision"], finding["revision"])
                self.assertEqual(candidate["evidence_sha256"], finding["evidence_sha256"])
                self.assertEqual(candidate["evidence_status"], "verified")
                self.assertEqual(candidate["priority"], "paused")
                self.assertEqual(candidate["conclusion"], "unsupported")
                self.assertEqual(candidate["rationale"], "Synthetic estimate is negative.")
                self.assertEqual(candidate["revisit"], "Revisit with a new authorized sample.")
                self.assertGreaterEqual(result["coverage"]["verified_findings"], 1)
                self.assertEqual(result["coverage"]["unavailable_findings"], 0)
                self.assertEqual(candidate["design"]["partition"], "training")
                self.assertEqual(candidate["design"]["benchmark"], profile["research"]["benchmark"])
                self.assertTrue(candidate["design"].get("coverage"))
                changed = await call(session, "jarvis_search_studies", {"query": question, "include_paused": True, "design": {"window": "A different holding period"}})
                sibling = next(s for c in changed["candidates"] for s in c.get("sibling_runs", []) if s.get("run_id") == report["run_id"])
                self.assertIn("window", sibling["differences"])
                self.assertEqual(sibling["evidence_sha256"], finding["evidence_sha256"])
                reproduced = await call(session, "jarvis_search_studies", {"query": question, "reproduce": True, "include_paused": True})
                self.assertEqual(reproduced["match_class"], "reproduction")
                self.assertTrue(any(c.get("run_id") == report["run_id"] and c.get("evidence_sha256") == finding["evidence_sha256"] for c in reproduced["candidates"]))
        self.assertEqual(before, state_snapshot())

    async def test_distinct_controls_and_untested_are_not_prior_results(self):
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                await call(session, "jarvis_create_topic", {"topic_id": "synthetic-controls", "name": "Synthetic controls", "scope": "Synthetic only", "market": ["equities"]})
                question = "Does the synthetic opening gap predict the next session return?"
                profiles = []
                for index, control in enumerate(("sector matched control", "market matched control")):
                    profiles.append(await call(session, "jarvis_create_profile", {"topic": "synthetic-controls", "operation_id": f"create-{index}",
                        "request": {"question": question, "hypothesis": "A synthetic opening gap predicts returns.", "market": ["equities"], "benchmark_description": control}}))
                before = self.counts()
                result = await call(session, "jarvis_search_studies", {"query": question})
                found = [c for c in result["candidates"] if c["profile_id"] in {p["profile_id"] for p in profiles}]
                self.assertEqual({c["profile_id"] for c in found}, {p["profile_id"] for p in profiles}, result)
                self.assertTrue(all(c.get("run_id") is None and c.get("conclusion") == "untested" for c in found), result)
                self.assertIn(result["match_class"], ("ambiguous", "related"))
                controlled = await call(session, "jarvis_search_studies", {"query": question, "design": {"benchmark_description": "sector matched control"}})
                market = next(c for c in controlled["candidates"] if c["profile_id"] == profiles[1]["profile_id"])
                self.assertIn("benchmark_description", market["differences"])
                self.assertEqual(before, self.counts())

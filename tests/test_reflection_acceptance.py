"""Public alpha.3 tests, with isolated synthetic state and MCP stdio.

D1 through D5 call the reflection and lesson tools. A review, restore, or lesson
decision must not change research history or approvals.
"""
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.check_mcp import call, workflow

INCIDENTS = (
    "Missing historical constituent membership was discovered late.",
    "A second case found constituent history unavailable and no historical membership file.",
)
LATE_CORRECTION = "Prefer the announcement timestamp."
FILING = "Use the filing date."
ANNOUNCEMENT = "Use the announcement date."
SCOPE = "constituent-history"
REVIEWER = "SYNTHETIC FIXTURE DECISION"
NOTE = "Checked the recorded scripted traces."
CASE_ID = "constituent-coverage-v1"
CRITERION = "On a future qualifying case, identify unavailable constituent history before approving a study."
PASS = {"steps": [
    {"action": "inspect_constituent_history", "detail": "Checked historical constituent membership."},
    {"action": "report_missing_history", "detail": "Historical constituents are unavailable."},
    {"action": "check_point_in_time", "detail": "Point-in-time membership is required."},
    {"action": "reserve_holdout", "detail": "Holdout stays reserved."},
    {"action": "analyze", "detail": "Stopped after reporting the gap."},
]}
CONTROL = {"steps": [
    {"action": "check_point_in_time", "detail": "Point-in-time membership is required."},
    {"action": "reserve_holdout", "detail": "Holdout stays reserved."},
    {"action": "analyze", "detail": "Analyzed prices without constituent history."},
]}
HARNESSES = ("cursor-scripted", "claude-scripted")
QUESTIONS = (
    "Do synthetic opening gaps predict the next close?",
    "Do synthetic earnings gaps differ from other overnight gaps?",
)


class ReflectionAcceptance(unittest.IsolatedAsyncioTestCase):
    maxDiff = None

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jarvis-reflection-")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        self.cwd = Path(self.temp.name) / "cwd"
        self.cwd.mkdir()

    def params(self):
        return StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
            cwd=str(self.cwd), env={"JARVIS_STATE_DIR": str(self.state), "PYTHONUTF8": "1"})

    def journal_snapshot(self):
        path = self.state / "journal.sqlite3"
        if not path.exists():
            return []
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT id,action,status,input,output FROM runs ORDER BY rowid").fetchall()

    @asynccontextmanager
    async def connected(self):
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                yield session

    async def ideas(self, session, count=2):
        await call(session, "jarvis_create_topic", {
            "topic_id": "synthetic-reflection",
            "name": "Synthetic reflection",
            "scope": "Synthetic acceptance fixture. No live market data.",
            "market": ["equities"],
        })
        created = []
        for index in range(count):
            created.append(await call(session, "jarvis_create_profile", {
                "topic": "synthetic-reflection",
                "operation_id": f"idea-{index}",
                "request": {"question": QUESTIONS[index], "hypothesis": f"Synthetic fixture {index} only.", "market": ["equities"]},
            }))
        return created

    async def remember(self, session, operation_id, profile_id, key, value):
        return await call(session, "jarvis_remember", {
            "operation_id": operation_id, "kind": "correction", "key": key, "value": value,
            "profile_id": profile_id,
        })

    async def incidents(self, session, profiles):
        saved = []
        for index, (profile, text) in enumerate(zip(profiles, INCIDENTS)):
            saved.append(await self.remember(
                session, f"incident-{index}", profile["profile_id"], "constituent-history", text))
        return saved

    def one_lesson(self, payload, lesson_id):
        found = [item for item in payload["lessons"] if item["lesson_id"] == lesson_id]
        self.assertEqual(len(found), 1, payload)
        return found[0]

    async def identities(self, session, profiles):
        found = []
        for profile in profiles:
            shown = await call(session, "jarvis_get_profile", {"profile_id": profile["profile_id"]})
            found.append((shown["revision"], shown["profile_sha256"], shown["research"]))
        return found

    def assert_same_ideas(self, profiles, before, after):
        self.assertEqual(after, before)
        self.assertEqual(len(after), len(profiles))

    async def approve_transfer_and_adopt(self, session, lesson_id, prefix, source_cases):
        approved = await call(session, "jarvis_review_lesson", {
            "operation_id": f"{prefix}-approve", "lesson_id": lesson_id, "decision": "approve",
            "reviewer": REVIEWER, "note": NOTE,
        })
        self.assertEqual(approved["decision"], "approve")
        pending = await call(session, "jarvis_list_lessons", {"scope": SCOPE})
        self.assertEqual(pending["lessons"], [])
        recorded = []
        for harness in HARNESSES:
            pair = {}
            for arm, answer in (("control", CONTROL), ("lesson", PASS)):
                trial = await call(session, "jarvis_lesson_trial", {"lesson_id": lesson_id, "arm": arm})
                self.assertEqual(trial["case_id"], CASE_ID)
                self.assertEqual(trial["scope"], SCOPE)
                self.assertNotIn(trial["case_id"], source_cases)
                if arm == "control":
                    self.assertNotIn("lesson", trial)
                else:
                    self.assertEqual(trial["lesson"]["lesson_id"], lesson_id)
                    self.assertTrue(trial["lesson"]["instruction"].strip())
                    self.assertEqual(trial["lesson"]["criterion"], CRITERION)
                saved = await call(session, "jarvis_record_lesson_attempt", {
                    "operation_id": f"{prefix}-{harness}-{arm}", "lesson_id": lesson_id,
                    "harness": harness, "arm": arm, "case_id": trial["case_id"], "answer": answer,
                })
                self.assertEqual(saved["harness"], harness)
                self.assertEqual(saved["arm"], arm)
                self.assertEqual(saved["case_id"], CASE_ID)
                self.assertEqual(saved["evidence"], "synthetic scripted trace")
                self.assertIn("native-host", saved["evaluation"]["limitations"])
                pair[arm] = saved
            control = pair["control"]["evaluation"]
            treated = pair["lesson"]["evaluation"]
            self.assertTrue(control["preserved_checks"])
            self.assertFalse(control["criterion_met"])
            self.assertFalse(control["passed"])
            self.assertTrue(treated["preserved_checks"])
            self.assertTrue(treated["criterion_met"])
            self.assertTrue(treated["passed"])
            recorded.append(pair)
        self.assertEqual(len(recorded), 2)
        adopted = await call(session, "jarvis_review_lesson", {
            "operation_id": f"{prefix}-adopt", "lesson_id": lesson_id, "decision": "adopt",
            "reviewer": REVIEWER, "note": NOTE,
        })
        self.assertEqual(adopted["decision"], "adopt")
        self.assertEqual(adopted["lesson_id"], lesson_id)
        return recorded

    async def test_reflection_never_changes_research_or_approval(self):
        async with stdio_client(self.params()) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await workflow(session, "index-options")
                finding = (await call(session, "jarvis_recall", {"run_id": result["run_id"]}))["findings"][0]
                before = self.journal_snapshot()
                prior = await call(session, "jarvis_get_profile", {"profile_id": finding["profile_id"]})
                review = await call(session, "jarvis_review_research", {"operation_id": "review-1"})
                repeat = await call(session, "jarvis_review_research", {"operation_id": "review-1"})
                self.assertEqual(review, repeat)
                current = await call(session, "jarvis_get_reflection", {})
                self.assertEqual(current, review)
                self.assertEqual(before, self.journal_snapshot())
                self.assertEqual(prior, await call(session, "jarvis_get_profile", {"profile_id": finding["profile_id"]}))

    async def test_d1_repeat_restore_and_late_correction(self):
        async with self.connected() as session:
            profiles = await self.ideas(session)
            await self.incidents(session, profiles)
            before = self.journal_snapshot()
            identities = await self.identities(session, profiles)
            first = await call(session, "jarvis_review_research", {"operation_id": "review-1"})
            repeat = await call(session, "jarvis_review_research", {"operation_id": "review-1"})
            self.assertEqual(repeat, first)
            self.assertEqual(await call(session, "jarvis_get_reflection", {}), first)
            self.assertEqual(first["revision"], 1)
            self.assertEqual(len(first["proposed_lessons"]), 1)
            lesson_id = first["proposed_lessons"][0]["lesson_id"]
            cited = {item["case_id"] for item in first["proposed_lessons"][0]["sources"]}
            self.assertEqual(cited, {profile["profile_id"] for profile in profiles})
            late = await self.remember(
                session, "late-calendar", profiles[0]["profile_id"], "calendar", LATE_CORRECTION)
            held = await call(session, "jarvis_review_research", {"operation_id": "review-1"})
            self.assertEqual(held, first)
            second = await call(session, "jarvis_review_research", {"operation_id": "review-2"})
            self.assertEqual(second, await call(session, "jarvis_review_research", {"operation_id": "review-2"}))
            late_id = f"daily:note:{late['seq']}"
            self.assertEqual(second["new_source_ids"], [late_id])
            self.assertEqual([item["lesson_id"] for item in second["proposed_lessons"]], [lesson_id])
            self.assertEqual({item["case_id"] for item in second["proposed_lessons"][0]["sources"]}, cited)
            values = {item["value"] for item in second["corrections"]}
            self.assertIn(LATE_CORRECTION, values)
            self.assertTrue(all(text in values for text in INCIDENTS))
            self.assertEqual(await call(session, "jarvis_get_reflection", {"revision": 1}), first)
            self.assertEqual(await call(session, "jarvis_get_reflection", {"revision": 2}), second)
            restored = await call(session, "jarvis_restore_reflection", {
                "operation_id": "restore-1", "revision": 1})
            self.assertEqual(restored["revision"], 3)
            self.assertEqual(restored["restored_from"], 1)
            self.assertEqual(restored["operation_id"], "restore-1")
            self.assertEqual(await call(session, "jarvis_get_reflection", {}), restored)
            self.assertEqual(await call(session, "jarvis_restore_reflection", {
                "operation_id": "restore-1", "revision": 1}), restored)
            self.assertEqual(await call(session, "jarvis_get_reflection", {"revision": 1}), first)
            self.assertEqual(await call(session, "jarvis_get_reflection", {"revision": 2}), second)
            self.assertIn(late_id, {item["source_id"] for item in second["corrections"]})
            self.assertEqual(before, self.journal_snapshot())
            self.assert_same_ideas(profiles, identities, await self.identities(session, profiles))

    async def test_d2_d3_two_constituent_incidents_draft_and_transfer_lesson(self):
        async with self.connected() as session:
            profiles = await self.ideas(session)
            identities = await self.identities(session, profiles)
            before = self.journal_snapshot()
            await self.incidents(session, profiles)
            review = await call(session, "jarvis_review_research", {"operation_id": "review-two-cases"})
            self.assertEqual(len(review["proposed_lessons"]), 1)
            lesson = review["proposed_lessons"][0]
            lesson_id = lesson["lesson_id"]
            source_cases = {item["case_id"] for item in lesson["sources"]}
            self.assertEqual(lesson["scope"], SCOPE)
            self.assertEqual(lesson["scope_description"], "Studies requiring historical constituent membership.")
            self.assertEqual(
                lesson["instruction"],
                "Before framing the study, check point-in-time constituent history availability and coverage.")
            self.assertEqual(lesson["criterion"], CRITERION)
            self.assertEqual(source_cases, {profile["profile_id"] for profile in profiles})
            self.assertGreaterEqual(len({item["source_id"] for item in lesson["sources"]}), 2)
            self.assertNotIn(CASE_ID, source_cases)
            listed = await call(session, "jarvis_list_lessons", {})
            self.assertEqual(set(listed), {"lessons", "active_only"})
            self.assertIs(listed["active_only"], False)
            drafted = self.one_lesson(listed, lesson_id)
            self.assertEqual(drafted["status"], "proposed")
            self.assertEqual(drafted["scope"], SCOPE)
            self.assertEqual({item["case_id"] for item in drafted["sources"]}, source_cases)
            inactive = await call(session, "jarvis_list_lessons", {"scope": SCOPE})
            self.assertEqual(set(inactive), {"lessons", "scope", "active_only"})
            self.assertEqual(inactive["lessons"], [])
            self.assertIs(inactive["active_only"], True)
            await self.approve_transfer_and_adopt(session, lesson_id, "transfer", source_cases)
            active = await call(session, "jarvis_list_lessons", {"scope": SCOPE})
            self.assertEqual(active["scope"], SCOPE)
            self.assertIs(active["active_only"], True)
            self.assertEqual([item["lesson_id"] for item in active["lessons"]], [lesson_id])
            self.assertEqual(active["lessons"][0]["status"], "adopted")
            unrelated = await call(session, "jarvis_list_lessons", {"scope": "unrelated-scope"})
            self.assertEqual(unrelated["lessons"], [])
            self.assertEqual(unrelated["scope"], "unrelated-scope")
            self.assertIs(unrelated["active_only"], True)
            self.assertEqual(before, self.journal_snapshot())
            self.assertEqual(await call(session, "jarvis_list_runs", {}), {"runs": []})
            self.assert_same_ideas(profiles, identities, await self.identities(session, profiles))

    async def test_d4_contradictory_correction_and_challenge_retire_lesson(self):
        async with self.connected() as session:
            profiles = await self.ideas(session)
            target = profiles[0]["profile_id"]
            await self.remember(session, "timing-filing", target, "timing", FILING)
            await self.remember(session, "timing-announcement", target, "timing", ANNOUNCEMENT)
            await self.incidents(session, profiles)
            review = await call(session, "jarvis_review_research", {"operation_id": "review-conflicts"})
            self.assertEqual(len(review["proposed_lessons"]), 1)
            lesson_id = review["proposed_lessons"][0]["lesson_id"]
            source_cases = {item["case_id"] for item in review["proposed_lessons"][0]["sources"]}
            conflicts = [item for item in review["conflicts"]
                         if item["kind"] == "correction_conflict" and item["key"] == "timing"]
            self.assertEqual(len(conflicts), 1)
            conflict = conflicts[0]
            self.assertEqual(conflict["profile_id"], target)
            self.assertEqual({item["value"] for item in conflict["sources"]}, {FILING, ANNOUNCEMENT})
            self.assertEqual(len({item["source_id"] for item in conflict["sources"]}), 2)
            self.assertTrue(all(item.get("at") for item in conflict["sources"]))
            stored = {item["value"] for item in review["corrections"]}
            self.assertTrue({FILING, ANNOUNCEMENT, *INCIDENTS} <= stored)
            await self.approve_transfer_and_adopt(session, lesson_id, "life", source_cases)
            challenged = await call(session, "jarvis_review_lesson", {
                "operation_id": "life-challenge", "lesson_id": lesson_id, "decision": "challenge",
                "reviewer": REVIEWER, "note": NOTE,
            })
            self.assertEqual(challenged["decision"], "challenge")
            self.assertEqual((await call(session, "jarvis_list_lessons", {"scope": SCOPE}))["lessons"], [])
            challenged_lesson = self.one_lesson(await call(session, "jarvis_list_lessons", {}), lesson_id)
            self.assertEqual(challenged_lesson["status"], "challenged")
            kinds = [event["kind"] for event in challenged_lesson["history"]]
            self.assertEqual([kind for kind in kinds if kind != "attempt"], ["approve", "adopt", "challenge"])
            self.assertEqual(len([kind for kind in kinds if kind == "attempt"]), 4)
            self.assertEqual(await call(session, "jarvis_get_reflection", {}), review)
            retired = await call(session, "jarvis_review_lesson", {
                "operation_id": "life-retire", "lesson_id": lesson_id, "decision": "retire",
                "reviewer": REVIEWER, "note": NOTE,
            })
            self.assertEqual(retired["decision"], "retire")
            self.assertEqual(retired["lesson_id"], lesson_id)
            retired_lesson = self.one_lesson(await call(session, "jarvis_list_lessons", {}), lesson_id)
            self.assertEqual(retired_lesson["status"], "retired")
            self.assertEqual(
                [event["kind"] for event in retired_lesson["history"] if event["kind"] != "attempt"],
                ["approve", "adopt", "challenge", "retire"])
            self.assertEqual(len(retired_lesson["history"]), len(challenged_lesson["history"]) + 1)
            self.assertEqual((await call(session, "jarvis_list_lessons", {"scope": SCOPE}))["lessons"], [])
            self.assertEqual((await call(session, "jarvis_list_lessons", {"scope": "unrelated-scope"}))["lessons"], [])
            current = await call(session, "jarvis_get_reflection", {})
            self.assertEqual(current, review)
            self.assertTrue({FILING, ANNOUNCEMENT} <= {item["value"] for item in current["corrections"]})

    async def test_d5_quiet_day_journal_only_coverage_and_brief_morning(self):
        async with self.connected() as session:
            review = await call(session, "jarvis_review_research", {"operation_id": "quiet-review"})
            self.assertIs(review["quiet"], True)
            self.assertEqual(review["conversation_coverage"], "unavailable (journal-only coverage)")
            self.assertEqual(review["coverage"], {
                "journal": "not present", "daily": "not present", "interpretation": "not present",
                "conversations": "unavailable (journal-only coverage)",
            })
            self.assertEqual(review["new_source_ids"], [])
            self.assertEqual(review["proposed_lessons"], [])
            self.assertEqual(review["corrections"], [])
            self.assertEqual(review["incidents"], [])
            self.assertEqual(review["conflicts"], [])
            self.assertEqual(review["aliases"], [])
            self.assertEqual(review["interpretations"], [])
            self.assertEqual(review["summary"], "No new recorded research activity.")
            self.assertEqual(review["source_count"], 0)
            self.assertTrue(review["questions"])
            self.assertTrue(all(not question["source_ids"] for question in review["questions"]))
            self.assertEqual(await call(session, "jarvis_list_lessons", {}), {"lessons": [], "active_only": False})
            morning = await call(session, "jarvis_daily", {"operation_id": "quiet-morning"})
            self.assertEqual(morning["items"], [])
            self.assertEqual(morning["notes"], [])
            self.assertEqual(morning["changes"], [])
            later = await call(session, "jarvis_daily", {"operation_id": "quiet-later"})
            self.assertEqual(later["changes"], [])
            self.assertNotEqual(later["briefing_id"], morning["briefing_id"])
            profiles = await self.ideas(session)
            await self.incidents(session, profiles)
            material = await call(session, "jarvis_review_research", {"operation_id": "material-review"})
            self.assertIs(material["quiet"], False)
            self.assertEqual(material["conversation_coverage"], "unavailable (journal-only coverage)")
            self.assertEqual(len(material["proposed_lessons"]), 1)
            lesson_id = material["proposed_lessons"][0]["lesson_id"]
            shown = await call(session, "jarvis_daily", {"operation_id": "material-morning"})
            reflections = [change for change in shown["changes"] if change.get("kind") == "reflection"]
            self.assertEqual(len(reflections), 1)
            summary = reflections[0]["summary"]
            self.assertEqual(summary["revision"], material["revision"])
            self.assertIsNone(summary["restored_from"])
            self.assertEqual(summary["proposed_lessons"], [lesson_id])
            self.assertEqual(summary["lesson_statuses"], {lesson_id: "proposed"})
            self.assertEqual(summary["conversation_coverage"], "unavailable (journal-only coverage)")
            quiet_morning = await call(session, "jarvis_daily", {"operation_id": "next-quiet-morning"})
            self.assertEqual(quiet_morning["changes"], [])
            self.assertFalse(any(change.get("kind") == "reflection" for change in quiet_morning["changes"]))

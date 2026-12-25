"""Daily memory: current notes, retained history, idempotent briefing snapshots."""

import os
import sqlite3
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from daily.memory import briefing, by_operation, notes, publish, remember, save_briefing

_FIELDS = {"operation_id", "kind", "key", "value", "profile_id", "seq", "created"}
_BRIEF_FIELDS = {"briefing_id", "operation_id", "items", "notes", "created", "previous_id"}


def _rows(state, table):
    with closing(sqlite3.connect(state / "daily.sqlite3")) as db:
        return db.execute(f"SELECT * FROM {table} ORDER BY seq").fetchall()


def _writer_blocked(path):
    connection = sqlite3.connect(path, timeout=0.1)
    try:
        connection.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        if "locked" not in str(error):
            raise
        return True
    else:
        connection.rollback()
        return False
    finally:
        connection.close()


class DailyMemoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)

    def test_reads_do_not_create_files(self):
        missing = self.state / "absent"
        self.assertEqual(notes(missing), [])
        self.assertIsNone(briefing(missing))
        self.assertIsNone(briefing(missing, "a" * 32))
        self.assertIsNone(by_operation(missing, "morning"))
        self.assertFalse(missing.exists())
        self.assertEqual(notes(self.state), [])
        self.assertIsNone(briefing(self.state))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_note_shape_priorities_and_scopes(self):
        stamps = iter(["2026-12-16T01:00:00+00:00", "2026-12-16T02:00:00+00:00",
                       "2026-12-16T03:00:00+00:00", "2026-12-16T04:00:00+00:00"])
        with patch("daily.memory.now", side_effect=lambda: next(stamps)):
            for value in ("high", "normal", "low", "paused"):
                saved = remember(self.state, operation_id=f"rank-{value}", kind="priority",
                                 key="priority", value=value, profile_id="idea-one")
        self.assertEqual(set(saved), _FIELDS)
        self.assertIs(type(saved["seq"]), int)
        self.assertEqual(saved["value"], "paused")
        self.assertEqual(saved["profile_id"], "idea-one")
        self.assertEqual(saved["created"], "2026-12-16T04:00:00+00:00")
        parsed = datetime.fromisoformat(saved["created"])
        self.assertEqual(parsed.utcoffset(), timezone.utc.utcoffset(None))
        preference = remember(self.state, operation_id="tone", kind="preference", key=" tone ",
                              value="  Prefer 中文  ", profile_id=None)
        self.assertEqual(preference["key"], "tone")
        self.assertEqual(preference["value"], "Prefer 中文")
        self.assertIsNone(preference["profile_id"])
        scoped = remember(self.state, operation_id="scoped", kind="correction", key="source",
                          value="Use the filing", profile_id="idea-two")
        current = notes(self.state)
        self.assertEqual([item["operation_id"] for item in current], ["rank-paused", "tone", "scoped"])
        self.assertEqual(current[0]["value"], "paused")
        self.assertEqual([item["seq"] for item in current], sorted(item["seq"] for item in current))
        self.assertIn("Prefer 中文".encode(), (self.state / "daily.sqlite3").read_bytes())
        self.assertEqual(scoped["kind"], "correction")
        stored = _rows(self.state, "notes")
        self.assertEqual(len(stored), 6)
        self.assertEqual([row[1] for row in stored],
                         ["rank-high", "rank-normal", "rank-low", "rank-paused", "tone", "scoped"])

    def test_latest_wins_per_slot_and_keeps_history(self):
        first = remember(self.state, operation_id="g1", kind="preference", key="tone", value="brief")
        second = remember(self.state, operation_id="g2", kind="preference", key="tone", value="detailed")
        other = remember(self.state, operation_id="s1", kind="preference", key="tone",
                         value="formal", profile_id="idea-one")
        sibling = remember(self.state, operation_id="c1", kind="correction", key="voice", value="keep both")
        replaced = remember(self.state, operation_id="s2", kind="priority", key="priority",
                            value="low", profile_id="idea-one")
        remember(self.state, operation_id="s3", kind="priority", key="priority",
                 value="high", profile_id="idea-one")
        current = notes(self.state)
        self.assertEqual([item["operation_id"] for item in current], ["g2", "s1", "c1", "s3"])
        self.assertEqual(current[0]["value"], "detailed")
        self.assertEqual(current[-1]["value"], "high")
        self.assertNotEqual(first["seq"], second["seq"])
        self.assertLess(other["seq"], replaced["seq"])
        self.assertEqual(len(_rows(self.state, "notes")), 6)
        current[0]["value"] = "mutated"
        self.assertEqual(notes(self.state)[0]["value"], "detailed")

    def test_exact_retry_and_conflicting_operation(self):
        stamps = iter(["2026-12-16T01:00:00+00:00", "2026-12-16T02:00:00+00:00"])
        with patch("daily.memory.now", side_effect=lambda: next(stamps)):
            first = remember(self.state, operation_id="op-1", kind="correction", key="source",
                             value=" filing ")
            retry = remember(self.state, operation_id="op-1", kind="correction", key="source",
                             value="filing")
            self.assertEqual(retry, first)
            later = remember(self.state, operation_id="op-2", kind="correction", key="source",
                             value="transcript")
        self.assertEqual(later["created"], "2026-12-16T02:00:00+00:00")
        self.assertEqual(notes(self.state), [later])
        before = (self.state / "daily.sqlite3").read_bytes()
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            remember(self.state, operation_id="op-1", kind="correction", key="source", value="other")
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            remember(self.state, operation_id="op-1", kind="preference", key="source", value="filing")
        self.assertEqual(remember(self.state, operation_id="op-1", kind="correction", key=" source ",
                                  value=" filing "), first)
        self.assertEqual(notes(self.state), [later])
        self.assertEqual(len(_rows(self.state, "notes")), 2)
        self.assertEqual((self.state / "daily.sqlite3").read_bytes(), before)
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])

    def test_first_write_creates_only_daily_state(self):
        missing = self.state / "new" / "research"
        first = save_briefing(missing, operation_id="hello", items=[], notes=[])
        self.assertEqual(briefing(missing), first)
        self.assertEqual(list(missing.iterdir()), [missing / "daily.sqlite3"])
        other = self.state / "other"
        note = remember(other, operation_id="style", kind="preference", key="tone", value="brief")
        self.assertEqual(notes(other), [note])

    def test_invalid_inputs_do_not_write(self):
        missing = self.state / "missing"
        valid = dict(operation_id="ok", kind="preference", key="tone", value="brief")
        with self.assertRaisesRegex(ValueError, "value"):
            remember(missing, **{**valid, "value": " "})
        self.assertFalse(missing.exists())
        file_state = self.state / "not-a-directory"
        file_state.write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "existing directory"):
            notes(file_state)
        with self.assertRaisesRegex(ValueError, "existing directory"):
            remember(file_state, **valid)
        long_id = "a" * 64
        rejected = (
            (dict(operation_id=" ", kind="preference", key="tone", value="brief"), "operation ID"),
            (dict(operation_id="x" * 129, kind="preference", key="tone", value="brief"), "operation ID"),
            (dict(operation_id=1, kind="preference", key="tone", value="brief"), "operation ID"),
            (dict(operation_id="ok", kind="note", key="tone", value="brief"), "kind"),
            (dict(operation_id="ok", kind="priority", key="priority", value="high"), "profile_id"),
            (dict(operation_id="ok", kind="priority", key="rank", value="high", profile_id="idea-one"), "key"),
            (dict(operation_id="ok", kind="priority", key="priority", value="HIGH", profile_id="idea-one"), "high"),
            (dict(operation_id="ok", kind="priority", key="priority", value="pause", profile_id="idea-one"), "high"),
            (dict(operation_id="ok", kind="preference", key="tone", value="brief", profile_id="Idea"), "lowercase"),
            (dict(operation_id="ok", kind="preference", key="tone", value="brief", profile_id=""), "lowercase"),
            (dict(operation_id="ok", kind="preference", key="tone", value="brief", profile_id="a" * 65), "64"),
            (dict(operation_id="ok", kind="preference", key=" ", value="brief"), "key"),
            (dict(operation_id="ok", kind="preference", key="tone", value="  "), "value"),
            (dict(operation_id="ok", kind="preference", key="tone", value=1), "value"),
            (dict(operation_id="ok", kind="correction", key=None, value="brief"), "key"),
        )
        for fields, message in rejected:
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, message):
                remember(self.state, **fields)
        with self.assertRaisesRegex(ValueError, "list"):
            save_briefing(self.state, operation_id="b", items={"n": 1}, notes=[])
        with self.assertRaisesRegex(ValueError, "list"):
            save_briefing(self.state, operation_id="b", items=[], notes={"n": 1})
        with self.assertRaisesRegex(ValueError, "Invalid items"):
            save_briefing(self.state, operation_id="b", items=[{"x": float("nan")}], notes=[])
        with self.assertRaisesRegex(ValueError, "briefing ID"):
            briefing(self.state, 15)
        with self.assertRaisesRegex(ValueError, "operation ID"):
            by_operation(self.state, " ")
        self.assertFalse((self.state / "daily.sqlite3").exists())
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])
        saved = remember(self.state, operation_id=long_id, kind="preference", key="tone",
                         value="brief", profile_id=long_id)
        self.assertEqual(saved["operation_id"], long_id)
        self.assertEqual(saved["profile_id"], long_id)
        before = (self.state / "daily.sqlite3").read_bytes()
        with self.assertRaisesRegex(ValueError, "kind"):
            remember(self.state, operation_id="nope", kind="focus", key="tone", value="brief")
        with self.assertRaisesRegex(ValueError, "Invalid items"):
            save_briefing(self.state, operation_id="bad", items=[float("inf")], notes=[])
        self.assertEqual((self.state / "daily.sqlite3").read_bytes(), before)
        self.assertEqual(len(_rows(self.state, "notes")), 1)

    def test_briefing_snapshot_is_ordered_immutable_and_idempotent(self):
        fake = [{"key": "not-recorded", "value": "x"}]
        items = [{"profile_id": "b-idea", "priority": "normal"}, {"profile_id": "a-idea", "priority": "high"}]
        first = save_briefing(self.state, operation_id="morning", items=items, notes=fake)
        self.assertEqual(set(first), _BRIEF_FIELDS)
        self.assertRegex(first["briefing_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(len(first["briefing_id"]), 32)
        self.assertIsNone(first["previous_id"])
        self.assertEqual(first["items"], items)
        self.assertEqual(first["notes"], fake)
        self.assertEqual(notes(self.state), [])
        self.assertEqual(briefing(self.state), first)
        self.assertEqual(briefing(self.state, first["briefing_id"]), first)
        self.assertIsNone(briefing(self.state, "0" * 32))
        self.assertEqual(by_operation(self.state, "morning"), first)
        self.assertIsNone(by_operation(self.state, "afternoon"))
        second = save_briefing(self.state, operation_id="afternoon", items=[], notes=[])
        self.assertEqual(second["previous_id"], first["briefing_id"])
        self.assertEqual(second["items"], [])
        self.assertNotEqual(second["briefing_id"], first["briefing_id"])
        self.assertEqual(briefing(self.state), second)
        third = save_briefing(self.state, operation_id="evening", items=[{"n": 3}], notes=[])
        self.assertEqual(third["previous_id"], second["briefing_id"])
        retry = save_briefing(self.state, operation_id="morning", items=[{"changed": True}],
                              notes=[{"changed": True}])
        self.assertEqual(retry, first)
        self.assertIsNone(retry["previous_id"])
        self.assertEqual(briefing(self.state), third)
        self.assertEqual(len(_rows(self.state, "briefings")), 3)
        retry["items"].append({"x": 1})
        caller = [{"z": 1, "a": 2}]
        untouched = save_briefing(self.state, operation_id="order", items=caller, notes=[])
        caller.append({"added": True})
        self.assertEqual(briefing(self.state, first["briefing_id"])["items"][0]["profile_id"], "b-idea")
        self.assertEqual(untouched["items"], [{"a": 2, "z": 1}])
        self.assertEqual(len(_rows(self.state, "briefings")), 4)
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])

    def test_clean_redacts_free_text_and_leaves_priority_tokens(self):
        with patch.dict(os.environ, {"JARVIS_API_KEY": "sekrit-token"}):
            note = remember(self.state, operation_id="secret", kind="correction", key="source",
                            value=" hide sekrit-token please ")
            snap = save_briefing(
                self.state, operation_id="secret-brief",
                items=[{"text": "sekrit-token", "reasoning_content": "hidden"}],
                notes=["sekrit-token"],
            )
        self.assertEqual(note["value"], "hide [REDACTED] please")
        self.assertEqual(snap["items"], [{"text": "[REDACTED]"}])
        self.assertEqual(snap["notes"], ["[REDACTED]"])
        raw = (self.state / "daily.sqlite3").read_bytes()
        self.assertNotIn(b"sekrit-token", raw)
        self.assertNotIn(b"hidden", raw)
        with patch.dict(os.environ, {"EXAMPLE_API_KEY": "high"}):
            priority = remember(self.state, operation_id="rank", kind="priority", key="priority",
                                value="high", profile_id="idea-one")
        self.assertEqual(priority["value"], "high")

    def test_separate_from_journal_preview_and_environment(self):
        journal = self.state / "journal.sqlite3"
        preview = self.state / "colleague.sqlite3"
        journal.write_bytes(b"journal-bytes")
        preview.write_bytes(b"preview-bytes")
        elsewhere = self.state / "elsewhere"
        elsewhere.mkdir()
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(elsewhere), "JARVIS_DATASETS_FILE": str(elsewhere)}):
            remember(self.state, operation_id="local", kind="preference", key="tone", value="brief")
            save_briefing(self.state, operation_id="local-brief", items=[], notes=[])
        self.assertEqual(journal.read_bytes(), b"journal-bytes")
        self.assertEqual(preview.read_bytes(), b"preview-bytes")
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(sorted(path.name for path in self.state.iterdir()),
                         ["colleague.sqlite3", "daily.sqlite3", "elsewhere", "journal.sqlite3"])
        other = self.state / "other"
        other.mkdir()
        self.assertEqual(notes(other), [])
        self.assertIsNone(briefing(other))
        self.assertEqual(list(other.iterdir()), [])

    def test_no_day_cap(self):
        for index in range(40):
            remember(self.state, operation_id=f"log-{index}", kind="correction", key="log",
                     value=f"note {index}")
        for index in range(12):
            remember(self.state, operation_id=f"key-{index}", kind="preference", key=f"k{index}",
                     value=f"v{index}")
        current = notes(self.state)
        self.assertEqual(len(current), 13)
        self.assertEqual(current[0]["value"], "note 39")
        self.assertEqual(current[0]["seq"], 40)
        self.assertEqual(len(_rows(self.state, "notes")), 52)
        with closing(sqlite3.connect(self.state / "daily.sqlite3")) as db:
            columns = [row[1] for row in db.execute("PRAGMA table_info(notes)")]
        self.assertNotIn("date", columns)

    def test_parallel_retries_insert_once(self):
        def same(_):
            return remember(self.state, operation_id="shared", kind="preference", key="tone", value="brief")

        with ThreadPoolExecutor(max_workers=8) as pool:
            saved = list(pool.map(same, range(8)))
        self.assertEqual(saved, [saved[0]] * 8)
        self.assertEqual(len(_rows(self.state, "notes")), 1)

        def distinct(index):
            return remember(self.state, operation_id=f"p-{index}", kind="preference",
                            key=f"k{index}", value=f"v{index}")

        with ThreadPoolExecutor(max_workers=8) as pool:
            many = list(pool.map(distinct, range(10)))
        self.assertEqual(len(many), 10)
        self.assertEqual(len({item["seq"] for item in many}), 10)
        self.assertEqual(len(notes(self.state)), 11)
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])

    def test_publish_saves_built_items_with_current_notes(self):
        remember(self.state, operation_id="rank-normal", kind="priority", key="priority",
                 value="normal", profile_id="idea-one")
        remember(self.state, operation_id="rank-paused", kind="priority", key="priority",
                 value="paused", profile_id="idea-one")
        remember(self.state, operation_id="tone", kind="preference", key="tone", value="brief")
        seen = []

        def build(current):
            original = [dict(note) for note in current]
            seen.append(original)
            if current:
                current[0]["value"] = "mutated"
            current.append({"extra": True})
            paused = [note["profile_id"] for note in original
                      if note["kind"] == "priority" and note["value"] == "paused"]
            return [] if paused else [{"profile_id": "idea-one", "priority": "normal"}]

        missing = self.state / "absent-publish"
        with self.assertRaisesRegex(ValueError, "callable"):
            publish(missing, operation_id="morning", build_items=None)
        with self.assertRaisesRegex(ValueError, "operation ID"):
            publish(missing, operation_id=" ", build_items=build)
        self.assertFalse(missing.exists())

        first = publish(self.state, operation_id="morning", build_items=build)
        self.assertEqual(len(seen), 1)
        self.assertEqual(first["notes"], seen[0])
        self.assertEqual(first["notes"], notes(self.state))
        self.assertEqual([note["operation_id"] for note in first["notes"]], ["rank-paused", "tone"])
        self.assertEqual(first["items"], [])
        self.assertIsNone(first["previous_id"])
        self.assertEqual(set(first), _BRIEF_FIELDS)

        def unexpected(current):
            raise AssertionError("retry must not build items")

        self.assertEqual(publish(self.state, operation_id="morning", build_items=unexpected), first)
        self.assertEqual(save_briefing(self.state, operation_id="morning", items=[{"changed": True}],
                                       notes=[{"changed": True}]), first)
        resumed = remember(self.state, operation_id="rank-high", kind="priority", key="priority",
                           value="high", profile_id="idea-one")
        second = publish(self.state, operation_id="follow", build_items=build)
        self.assertEqual(len(seen), 2)
        self.assertEqual(second["previous_id"], first["briefing_id"])
        self.assertEqual(second["notes"], seen[1])
        self.assertEqual(second["items"], [{"profile_id": "idea-one", "priority": "normal"}])
        self.assertEqual([note["operation_id"] for note in second["notes"]], ["tone", resumed["operation_id"]])
        self.assertEqual(second["notes"][-1]["value"], "high")
        self.assertEqual(briefing(self.state), second)
        self.assertEqual(len(_rows(self.state, "briefings")), 2)
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])

    def test_publish_rolls_back_failed_build(self):
        note = remember(self.state, operation_id="tone", kind="preference", key="tone", value="brief")
        seed = save_briefing(self.state, operation_id="seed", items=[{"n": 1}], notes=[note])
        before = (self.state / "daily.sqlite3").read_bytes()
        calls = []

        def boom(current):
            calls.append(current)
            raise RuntimeError("builder failed")

        with self.assertRaisesRegex(RuntimeError, "builder failed"):
            publish(self.state, operation_id="next", build_items=boom)
        self.assertEqual(len(calls), 1)
        self.assertEqual((self.state / "daily.sqlite3").read_bytes(), before)
        self.assertEqual(briefing(self.state), seed)

        def not_a_list(current):
            calls.append("list")
            return {"n": 1}

        with self.assertRaisesRegex(ValueError, "list"):
            publish(self.state, operation_id="next", build_items=not_a_list)
        with self.assertRaisesRegex(ValueError, "Invalid items"):
            publish(self.state, operation_id="next", build_items=lambda current: [float("inf")])
        self.assertEqual(calls, [calls[0], "list"])
        self.assertEqual((self.state / "daily.sqlite3").read_bytes(), before)
        self.assertEqual(len(_rows(self.state, "briefings")), 1)
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])

        saved = publish(self.state, operation_id="next", build_items=lambda current: [{"ok": True}])
        self.assertEqual(saved["previous_id"], seed["briefing_id"])
        self.assertEqual(saved["items"], [{"ok": True}])
        self.assertEqual(saved["notes"], [note])
        self.assertEqual(len(_rows(self.state, "briefings")), 2)

    def test_publish_overlap_keeps_pause_with_items(self):
        remember(self.state, operation_id="rank", kind="priority", key="priority",
                 value="normal", profile_id="idea-one")
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def build(current):
            calls.append([note["value"] for note in current])
            entered.set()
            self.assertTrue(release.wait(5))
            self.assertEqual([note["value"] for note in current], ["normal"])
            return [{"profile_id": "idea-one", "priority": "normal"}]

        def retry_build(current):
            calls.append("retry")
            return [{"stale": True}]

        def morning():
            return publish(self.state, operation_id="morning", build_items=build)

        def retry():
            self.assertTrue(entered.wait(5))
            return publish(self.state, operation_id="morning", build_items=retry_build)

        def pause():
            self.assertTrue(entered.wait(5))
            return remember(self.state, operation_id="pause", kind="priority", key="priority",
                            value="paused", profile_id="idea-one")

        with ThreadPoolExecutor(max_workers=3) as pool:
            first = pool.submit(morning)
            try:
                self.assertTrue(entered.wait(5))
                second = pool.submit(retry)
                paused = pool.submit(pause)
                blocked = _writer_blocked(self.state / "daily.sqlite3")
            finally:
                release.set()
            snapshot = first.result(timeout=5)
            retry_snapshot = second.result(timeout=5)
            pause_note = paused.result(timeout=5)

        self.assertTrue(blocked)
        self.assertEqual(calls, [["normal"]])
        self.assertEqual(retry_snapshot, snapshot)
        self.assertEqual(snapshot["items"], [{"profile_id": "idea-one", "priority": "normal"}])
        self.assertEqual(snapshot["notes"][0]["value"], "normal")
        self.assertEqual(pause_note["value"], "paused")
        self.assertEqual(notes(self.state)[0]["value"], "paused")
        self.assertEqual(briefing(self.state), snapshot)

        def follow(current):
            self.assertEqual(current[0]["value"], "paused")
            return []

        later = publish(self.state, operation_id="follow", build_items=follow)
        self.assertEqual(later["previous_id"], snapshot["briefing_id"])
        self.assertEqual(later["items"], [])
        self.assertEqual(later["notes"][0]["value"], "paused")
        self.assertEqual(len(_rows(self.state, "briefings")), 2)

        def once(current):
            calls.append("shared")
            return [{"n": 1}]

        with ThreadPoolExecutor(max_workers=8) as pool:
            shared = list(pool.map(
                lambda _: publish(self.state, operation_id="shared", build_items=once), range(8)))
        self.assertEqual(shared, [shared[0]] * 8)
        self.assertEqual(calls.count("shared"), 1)
        self.assertEqual(shared[0]["previous_id"], later["briefing_id"])

        def distinct(index):
            return publish(self.state, operation_id=f"p-{index}", build_items=lambda current: [{"n": index}])

        with ThreadPoolExecutor(max_workers=4) as pool:
            many = list(pool.map(distinct, range(4)))
        self.assertEqual(len({item["briefing_id"] for item in many}), 4)
        roots = [item for item in many if item["previous_id"] is None]
        self.assertEqual(roots, [])
        nxt = {item["previous_id"]: item for item in many}
        self.assertEqual(len(nxt), 4)
        seen = set()
        node = shared[0]["briefing_id"]
        while node in nxt:
            node = nxt[node]["briefing_id"]
            self.assertNotIn(node, seen)
            seen.add(node)
        self.assertEqual(seen, {item["briefing_id"] for item in many})
        self.assertEqual(list(self.state.glob("daily.sqlite3-*")), [])

    def test_refuses_symlinked_database(self):
        journal = self.state / "journal.sqlite3"
        journal.write_bytes(b"journal-bytes")
        link = self.state / "daily.sqlite3"
        try:
            link.symlink_to(journal)
        except OSError:
            link.write_bytes(b"placeholder")
            real = Path.is_symlink

            def is_symlink(path):
                return path.name == "daily.sqlite3" or real(path)

            with patch.object(Path, "is_symlink", is_symlink):
                with self.assertRaisesRegex(ValueError, "Refusing"):
                    remember(self.state, operation_id="nope", kind="preference", key="tone", value="brief")
                with self.assertRaisesRegex(ValueError, "Refusing"):
                    notes(self.state)
            self.assertEqual(link.read_bytes(), b"placeholder")
        else:
            with self.assertRaisesRegex(ValueError, "Refusing"):
                remember(self.state, operation_id="nope", kind="preference", key="tone", value="brief")
            with self.assertRaisesRegex(ValueError, "Refusing"):
                notes(self.state)
        self.assertEqual(journal.read_bytes(), b"journal-bytes")

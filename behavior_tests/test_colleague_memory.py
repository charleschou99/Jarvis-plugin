"""Local colleague memory: idempotent days, no partial writes, no plugin state."""

import json
import os
import sqlite3
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from colleague.memory import append, latest
from kit.store import digest, encode


def _forbid(previous, day):
    raise AssertionError("decide should not run")


class ColleagueMemoryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)

    def test_latest_missing_does_not_write(self):
        missing = self.state / "absent"
        self.assertIsNone(latest(missing))
        self.assertFalse(missing.exists())
        self.assertIsNone(latest(self.state))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_appends_gap_replays_original_and_stores_provenance(self):
        calls = []

        def decide(previous, day):
            calls.append((previous, day["date"]))
            return {
                "date": day["date"],
                "n": len(calls),
                "note": day["events"][0]["text"] if day["events"] else None,
                "prev": None if previous is None else previous["n"],
            }

        first_day = {"events": [{"text": "keep"}], "date": "2026-12-16"}
        first = append(self.state, first_day, decide)
        second = append(self.state, {"date": "2026-12-21", "events": []}, decide)
        self.assertEqual(first, {"date": "2026-12-16", "n": 1, "note": "keep", "prev": None})
        self.assertIsNone(calls[0][0])
        self.assertEqual(calls[1][0], first)
        self.assertEqual(latest(self.state), second)
        reordered = {"date": "2026-12-16", "events": [{"text": "keep"}]}
        self.assertEqual(append(self.state, reordered, _forbid), first)
        self.assertEqual(append(self.state, {"events": [], "date": "2026-12-21"}, _forbid), second)
        self.assertEqual(latest(self.state), second)
        self.assertEqual([item[1] for item in calls], ["2026-12-16", "2026-12-21"])
        db = sqlite3.connect(self.state / "colleague.sqlite3")
        try:
            rows = db.execute("SELECT date, input_sha256, input, receipt FROM days ORDER BY date").fetchall()
        finally:
            db.close()
        self.assertEqual([row[0] for row in rows], ["2026-12-16", "2026-12-21"])
        self.assertEqual(rows[0][1], digest(first_day))
        self.assertEqual(rows[0][2], encode(first_day))
        self.assertEqual(json.loads(rows[0][3]), first)
        self.assertEqual(json.loads(rows[1][3]), second)

    def test_rejects_conflict_order_and_invalid_days(self):
        day = {"date": "2026-12-16", "events": [{"kind": "focus", "project": "margin"}]}
        saved = append(self.state, day, lambda previous, item: {"date": item["date"], "mark": "original"})
        later = append(
            self.state,
            {"date": "2026-12-18", "events": []},
            lambda previous, item: {"date": item["date"], "mark": "later"},
        )
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            append(self.state, {"date": "2026-12-16", "events": []}, _forbid)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            append(self.state, {"date": "2026-12-18", "events": [{"changed": True}]}, _forbid)
        for stale in ("2026-12-17", "2026-12-15"):
            with self.subTest(stale=stale), self.assertRaisesRegex(ValueError, "Out-of-order"):
                append(self.state, {"date": stale, "events": []}, _forbid)
        self.assertEqual(latest(self.state), later)
        self.assertEqual(append(self.state, day, _forbid), saved)
        before = (self.state / "colleague.sqlite3").read_bytes()
        invalid = (
            None,
            "2026-12-16",
            {},
            {"date": ""},
            {"date": "2026-13-01"},
            {"date": "2026-02-31"},
            {"date": "20261216"},
            {"date": "2026-12-16T00:00:00"},
            {"date": "2025-02-29"},
            {"date": 20261216},
        )
        for bad in invalid:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Invalid ISO"):
                append(self.state, bad, _forbid)
        with self.assertRaises(ValueError):
            append(self.state, {"date": "2026-12-16", "x": float("nan")}, _forbid)
        self.assertEqual((self.state / "colleague.sqlite3").read_bytes(), before)
        self.assertEqual(list(self.state.glob("colleague.sqlite3-*")), [])

    def test_failed_day_is_not_persisted(self):
        day = {"date": "2026-12-16", "events": []}
        with self.assertRaisesRegex(RuntimeError, "fail"):
            append(self.state, day, lambda previous, item: (_ for _ in ()).throw(RuntimeError("fail")))
        self.assertIsNone(latest(self.state))
        with self.assertRaisesRegex(ValueError, "Receipt date"):
            append(self.state, day, lambda previous, item: {"date": "1999-01-01"})
        with self.assertRaisesRegex(ValueError, "Receipt date"):
            append(self.state, day, lambda previous, item: ["nope"])
        with self.assertRaises(ValueError):
            append(self.state, day, lambda previous, item: {"date": item["date"], "x": float("nan")})
        with self.assertRaisesRegex(ValueError, "from decide"):
            append(self.state, day, lambda previous, item: (_ for _ in ()).throw(ValueError("from decide")))
        self.assertIsNone(latest(self.state))
        saved = append(self.state, day, lambda previous, item: {"date": item["date"], "only": "custom"})
        self.assertEqual(saved, {"date": "2026-12-16", "only": "custom"})

        def fail_second(previous, item):
            self.assertEqual(previous, saved)
            previous["only"] = "mutated"
            raise RuntimeError("second")

        with self.assertRaisesRegex(RuntimeError, "second"):
            append(self.state, {"date": "2026-12-17", "events": []}, fail_second)
        self.assertEqual(latest(self.state), saved)
        missing = self.state / "missing"
        with self.assertRaisesRegex(ValueError, "existing directory"):
            append(missing, day, _forbid)
        self.assertFalse(missing.exists())
        self.assertEqual(list(self.state.glob("colleague.sqlite3-*")), [])

    def test_refuses_plugin_paths_and_ignores_environment(self):
        day = {"date": "2026-12-16", "events": []}
        blocked = (
            "journal.sqlite3",
            "reviews.sqlite3",
            "profiles",
            "profiles/topic",
            "nested/journal.sqlite3",
            "Nested/Reviews.sqlite3",
            "Team/Profiles/x",
        )
        for relative in blocked:
            target = self.state.joinpath(*relative.split("/"))
            with self.subTest(relative=relative):
                with self.assertRaisesRegex(ValueError, "Refusing"):
                    append(target, day, _forbid)
                with self.assertRaisesRegex(ValueError, "Refusing"):
                    latest(target)
                self.assertFalse(target.exists() or (target / "colleague.sqlite3").exists())
        explicit, other = self.state / "explicit", self.state / "other"
        explicit.mkdir()
        other.mkdir()
        for marker in ("journal.sqlite3", "reviews.sqlite3", "profiles"):
            live = self.state / ("live-" + marker)
            live.mkdir()
            (live / marker).touch()
            with self.assertRaisesRegex(ValueError, "Refusing"):
                append(live, day, _forbid)
            self.assertFalse((live / "colleague.sqlite3").exists())
        file_state = self.state / "not-a-directory"
        file_state.write_text("x", encoding="utf-8")
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(other), "JARVIS_DATASETS_FILE": str(other)}):
            with self.assertRaisesRegex(ValueError, "existing directory"):
                append(file_state, day, _forbid)
            saved = append(explicit, day, lambda previous, item: {"date": item["date"], "focus": "margin"})
        separate = self.state / "separate"
        separate.mkdir()
        self.assertIsNone(latest(separate))
        self.assertEqual(latest(explicit), saved)
        self.assertEqual([path.name for path in explicit.iterdir()], ["colleague.sqlite3"])
        self.assertEqual(list(other.iterdir()), [])

    def test_parallel_retries_call_decide_once(self):
        calls = []
        lock = threading.Lock()
        day = {"date": "2026-12-16", "events": [{"n": 1}]}
        nxt = {"date": "2026-12-17", "events": []}

        def decide(previous, item):
            time.sleep(0.05)
            with lock:
                calls.append(item["date"])
                seq = len(calls)
            return {"date": item["date"], "seq": seq}

        with ThreadPoolExecutor(max_workers=8) as pool:
            first = list(pool.map(lambda _: append(self.state, dict(day), decide), range(8)))
        self.assertEqual(calls, ["2026-12-16"])
        self.assertEqual(first, [first[0]] * 8)
        second = append(self.state, nxt, decide)
        with ThreadPoolExecutor(max_workers=8) as pool:
            again = list(pool.map(lambda _: append(self.state, dict(day), _forbid), range(8)))
            old = list(pool.map(lambda _: append(self.state, dict(nxt), _forbid), range(8)))
        self.assertEqual(again, first)
        self.assertEqual(old, [second] * 8)
        self.assertEqual(latest(self.state), second)
        self.assertEqual(calls, ["2026-12-16", "2026-12-17"])
        self.assertEqual(list(self.state.glob("colleague.sqlite3-*")), [])

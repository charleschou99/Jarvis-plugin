"""Black-box approval timeout and one retry against an imported server.py.

Point JARVIS_CHECKOUT at a checkout root. The journal write lock is taken only
after recorded_approval reads. Outcomes are judged by error text, elapsed time,
and database rows.
"""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, os.environ.get("JARVIS_CHECKOUT") or str(Path(__file__).resolve().parents[1]))

import server
from review_queue import ReviewQueue
from server import ResearchRequest, jarvis_approve_brief, jarvis_frame_brief, jarvis_get_example, jarvis_review_status


def approve_rows(state):
    path = Path(state) / "journal.sqlite3"
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        return db.execute(
            "SELECT id, status FROM runs WHERE action='approve' ORDER BY created, id"
        ).fetchall()


def review_row(state, draft_id):
    path = Path(state) / "reviews.sqlite3"
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        return db.execute(
            "SELECT status, approval_id FROM reviews WHERE draft_id=?", (draft_id,)
        ).fetchone()


class _ReviewCommitInterrupt(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        if exc_type is None and self.in_transaction:
            self.rollback()
            raise sqlite3.OperationalError("review commit interrupted")
        return super().__exit__(exc_type, exc, tb)


class ApprovalTimeoutTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="Jarvis approval timeout ")
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"
        env = {key: value for key, value in os.environ.items() if not key.startswith("JARVIS_")}
        env["JARVIS_STATE_DIR"] = str(self.state)
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        drafted = jarvis_frame_brief(ResearchRequest(**jarvis_get_example()["request"]))
        self.draft_id = drafted["run_id"]
        self.fingerprint = drafted["output"]["brief_sha256"]
        self.reviewer = "Timeout reviewer"
        self.assertEqual(drafted["output"]["readiness"], "review")
        self.assertEqual(review_row(self.state, self.draft_id), ("pending", None))

    def test_commit_interruption_after_journal_approval_retries_once(self):
        real_connect = sqlite3.connect

        def connect(path, *args, **kwargs):
            if str(path).endswith("reviews.sqlite3"):
                kwargs["factory"] = _ReviewCommitInterrupt
            return real_connect(path, *args, **kwargs)

        started = time.monotonic()
        with patch("review_queue.sqlite3.connect", connect):
            with self.assertRaises(Exception) as caught:
                jarvis_approve_brief(self.draft_id, self.fingerprint, self.reviewer)
        elapsed = time.monotonic() - started
        text = str(caught.exception)
        rows = approve_rows(self.state)
        self.assertIn("review commit interrupted", text)
        self.assertLess(elapsed, 8)
        self.assertEqual([(row[1]) for row in rows], ["ok"])
        self.assertEqual(review_row(self.state, self.draft_id), ("pending", None))
        self.assertEqual(jarvis_review_status(self.draft_id)["status"], "pending")

        retry_started = time.monotonic()
        retried = jarvis_approve_brief(self.draft_id, self.fingerprint, self.reviewer)
        self.assertLess(time.monotonic() - retry_started, 8)
        self.assertEqual(retried["status"], "approved")
        self.assertEqual(retried["approval_id"], rows[0][0])
        self.assertEqual(approve_rows(self.state), rows)
        self.assertEqual(jarvis_review_status(self.draft_id)["approval_id"], rows[0][0])

    def test_journal_lock_timeout_leaves_pending_and_retries_once(self):
        original = ReviewQueue.recorded_approval

        def recorded_approval(self, request, verify):
            found = original(self, request, verify)
            conn.execute("BEGIN EXCLUSIVE")
            return found

        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as conn:
            with patch.object(ReviewQueue, "recorded_approval", recorded_approval):
                started = time.monotonic()
                with self.assertRaises(Exception) as caught:
                    jarvis_approve_brief(self.draft_id, self.fingerprint, self.reviewer)
                elapsed = time.monotonic() - started
            text = str(caught.exception)
            visible = conn.execute(
                "SELECT id, status FROM runs WHERE action='approve' ORDER BY created, id"
            ).fetchall()
            self.assertEqual(list(visible), [])
            self.assertGreaterEqual(elapsed, 8)
            self.assertLess(elapsed, 9)
            self.assertRegex(text, r"timed out after 8(?:\.0+)? seconds")
            self.assertEqual(review_row(self.state, self.draft_id), ("pending", None))

        time.sleep(1)
        self.assertEqual(approve_rows(self.state), [])
        self.assertEqual(jarvis_review_status(self.draft_id)["status"], "pending")
        self.assertIsNone(jarvis_review_status(self.draft_id)["approval_id"])

        retry_started = time.monotonic()
        retried = jarvis_approve_brief(self.draft_id, self.fingerprint, self.reviewer)
        self.assertLess(time.monotonic() - retry_started, 8)
        rows = approve_rows(self.state)
        self.assertEqual([row[1] for row in rows], ["ok"])
        self.assertEqual(retried["status"], "approved")
        self.assertEqual(retried["approval_id"], rows[0][0])
        self.assertEqual(jarvis_review_status(self.draft_id)["status"], "approved")

    @unittest.skipUnless(hasattr(server, "engine"), "In-process deadline injection")
    def test_expiry_after_start_cannot_commit_success(self):
        journal = server.engine.Journal
        start = journal.start

        def expire(db, *args):
            run_id = start(db, *args)
            db.deadline = time.monotonic() - 1
            return run_id

        with patch.object(journal, "start", expire), self.assertRaisesRegex(server.ToolError, "timed out"):
            jarvis_approve_brief(self.draft_id, self.fingerprint, self.reviewer)
        self.assertEqual(review_row(self.state, self.draft_id), ("pending", None))
        # The old child could be terminated after committing its start record.
        self.assertEqual([status for _, status in approve_rows(self.state)], ["running"])
        retry = jarvis_approve_brief(self.draft_id, self.fingerprint, self.reviewer)
        self.assertEqual([key for key, status in approve_rows(self.state) if status == "ok"], [retry["approval_id"]])


if __name__ == "__main__":
    unittest.main()

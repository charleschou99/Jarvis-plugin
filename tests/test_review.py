"""Exercise local browser and chat review with disposable synthetic research."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from mcp.server.mcpserver.exceptions import ToolError
from factories.kit import profiles
from review_http import LocalHTTPServer
from review_queue import ReviewQueue
from server import (ResearchRequest, approval_helpers, jarvis_approve_brief, jarvis_frame_brief,
                    jarvis_get_example, jarvis_get_run, jarvis_list_runs, jarvis_request_changes, jarvis_review_recipe, jarvis_review_status,
                    jarvis_revise_profile,
                    jarvis_submit_review, local_review_handler)


@contextmanager
def running(handler):
    with LocalHTTPServer(("127.0.0.1", 0), handler) as http:
        thread = Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield http.server_port
        finally:
            http.shutdown()
            thread.join()


def http_call(port, path, *, body=None, headers=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("POST" if body is not None else "GET", path, body, headers or {})
        response = conn.getresponse()
        return response.status, response.read().decode()
    finally:
        conn.close()


class ReviewTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="Jarvis review test ")
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "journal"
        env = {key: value for key, value in os.environ.items() if not key.startswith("JARVIS_")}
        env["JARVIS_STATE_DIR"] = str(self.state)
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.original = jarvis_get_example()["request"]

    def frame(self, request=None, **kwargs):
        return jarvis_frame_brief(ResearchRequest(**(request or self.original)), **kwargs)

    def test_browser_review_revision_and_retry(self):
        reviewer = "Research reviewer"
        queue = ReviewQueue(self.state)
        with (running(local_review_handler(reviewer)) as port,
              patch("server.webbrowser.open", return_value=True) as launch,
              patch.dict(os.environ, {"JARVIS_REVIEW_UI_PORT": str(port)})):
            origin = f"http://127.0.0.1:{port}"
            first = self.frame()
            draft = first["run_id"]
            path = f"/review/{draft}"
            self.assertEqual(first["review"]["review_url"], origin + path)
            self.assertEqual(first["review"]["open_status"], "opened")
            launch.assert_called_once_with(origin + path, new=2)
            self.assertEqual(first["review"]["brief_sha256"], first["output"]["brief_sha256"])
            self.assertEqual(first["review"]["revision"], 1)
            self.assertEqual(jarvis_submit_review(draft)["review_url"], origin + path)
            self.assertEqual(launch.call_count, 1)
            status, content = http_call(port, path + "/brief.json")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(content), first["output"]["brief"])
            self.assertEqual(sha256(content.encode()).hexdigest(), first["output"]["brief_sha256"])
            status, page = http_call(port, path)
            self.assertEqual(status, 200)
            self.assertIn(first["output"]["brief_sha256"], page)
            # The reviewer sees the module that runs and the columns it reads.
            self.assertIn("Installed method · Paired event change · module paired_event_change", page)
            self.assertIn("Before · iv_before", page)
            self.assertIn("paired_event_change.evaluate", page)
            self.assertIn('data-math', page)
            self.assertIn(first["output"]["brief"]["test_calculation"]["latex"], page)
            self.assertEqual(http_call(port, "/assets/katex.min.js")[0], 200)
            status, script = http_call(port, "/assets/review-math.js")
            self.assertEqual(status, 200)
            self.assertIn("output: 'mathml'", script)
            self.assertNotIn('type="password"', page)
            self.assertEqual(http_call(port, path, headers={"Host": "evil.example"})[0], 403)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', page)[1]
            headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": origin}
            form = {"action": "change", "feedback": "Clarify the test <script>alert(1)</script>", "csrf": csrf}
            for hostile_origin in (None, "null", "https://evil.example"):
                hostile = {"Content-Type": headers["Content-Type"]}
                if hostile_origin is not None:
                    hostile["Origin"] = hostile_origin
                self.assertEqual(http_call(port, path, body=urlencode(form), headers=hostile)[0], 403)
            self.assertEqual(http_call(port, path, body=urlencode({**form, "csrf": "wrong"}), headers=headers)[0], 403)
            self.assertEqual(jarvis_review_status(draft)["status"], "pending")
            self.assertEqual(http_call(port, path, body=urlencode(form), headers=headers)[0], 303)
            self.assertEqual(jarvis_review_status(draft)["status"], "changes_requested")
            with self.assertRaisesRegex(ToolError, "requested changes"):
                jarvis_approve_brief(draft, first["output"]["brief_sha256"], reviewer)

            revised = {**self.original, "test": self.original["test"] + " Report each cohort."}
            second = self.frame(revised, prior_draft_id=draft)
            revision = second["run_id"]
            self.assertEqual(second["review"]["revision"], 2)
            self.assertEqual(second["review"]["open_status"], "opened")
            launch.assert_called_with(f"{origin}/review/{revision}", new=2)
            self.assertEqual(launch.call_count, 2)
            stale = jarvis_review_status(draft)
            self.assertEqual((stale["status"], stale["successor_id"]), ("superseded", revision))
            self.assertEqual(stale["successor_url"], f"{origin}/review/{revision}")
            old_page = http_call(port, path)[1]
            self.assertIn("Superseded draft", old_page)
            self.assertIn(f'href="/review/{revision}"', old_page)
            self.assertEqual(http_call(port, path, body=urlencode({"action": "approve", "csrf": csrf}), headers=headers)[0], 409)
            with self.assertRaisesRegex(ToolError, "superseded"):
                jarvis_approve_brief(draft, first["output"]["brief_sha256"], reviewer)
            path = f"/review/{revision}"
            status, page = http_call(port, path)
            self.assertEqual(status, 200)
            self.assertIn(f'href="/review/{draft}"', page)
            self.assertIn("Report each cohort", page)
            self.assertIn("&lt;script&gt;", page)
            self.assertNotIn("<script>", page)
            self.assertEqual({run["action"] for run in jarvis_list_runs()["runs"]}, {"framing"})
            self.assertEqual(http_call(port, path, body=urlencode({"action": "approve", "csrf": csrf}), headers=headers)[0], 403)
            csrf = re.search(r'name="csrf" value="([a-f0-9]{64})"', page)[1]
            approve_form = {"action": "approve", "csrf": csrf}
            self.assertEqual(http_call(port, path, body=urlencode(approve_form), headers=headers)[0], 303)
            self.assertIn("Return to your Jarvis chat", http_call(port, path)[1])
            approved = jarvis_review_status(revision)
            self.assertEqual(approved["status"], "approved")

            # Recover a journal commit if the process stopped before updating the queue.
            with closing(sqlite3.connect(queue.path)) as db, db:
                db.execute("UPDATE reviews SET status='pending', approval_id=NULL WHERE draft_id=?", (revision,))
            with ThreadPoolExecutor(max_workers=2) as pool:
                retries = list(pool.map(lambda _: jarvis_approve_brief(
                    revision, second["output"]["brief_sha256"], reviewer), range(2)))
            self.assertEqual({item["approval_id"] for item in retries}, {approved["approval_id"]})
            self.assertCountEqual([run["action"] for run in jarvis_list_runs()["runs"]], ["framing", "framing", "approve"])
            with self.assertRaisesRegex(ToolError, "different reviewer"):
                jarvis_approve_brief(revision, second["output"]["brief_sha256"], "Someone else")

            with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
                row = db.execute("SELECT output FROM runs WHERE id=?", (approved["approval_id"],)).fetchone()[0]
                altered = {**json.loads(row), "brief_sha256": "0" * 64}
                db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(altered), approved["approval_id"]))
            with self.assertRaisesRegex(ToolError, "hash"):
                jarvis_review_status(revision)
            self.assertEqual(http_call(port, path)[0], 409)
            with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
                db.execute("UPDATE runs SET output=? WHERE id=?", (row, approved["approval_id"]))

            _, store = approval_helpers()
            with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
                changed = json.loads(db.execute("SELECT output FROM runs WHERE id=?", (revision,)).fetchone()[0])
                changed["brief"]["question"] += " Another test."
                changed["brief_sha256"] = store.digest(changed["brief"])
                db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(changed), revision))
            with self.assertRaisesRegex(ToolError, "stored brief differs"):
                jarvis_review_status(revision)
            self.assertEqual(http_call(port, path, body=urlencode(approve_form), headers=headers)[0], 409)

    def test_chat_review_without_browser_configuration(self):
        draft = self.frame()
        calculation = draft["output"]["brief"]["test_calculation"]
        markdown = draft["test_markdown"]
        self.assertIn("$$\n" + calculation["latex"] + "\n$$", markdown)
        self.assertIn("LaTeX source", markdown)
        self.assertIn(calculation["explanation"], markdown)
        self.assertIn("paired_event_change.evaluate", markdown)
        self.assertEqual(jarvis_get_run(draft["run_id"])["test_markdown"], markdown)
        self.assertNotIn("review_url", draft["review"])
        self.assertEqual(draft["review"]["open_status"], "unavailable")
        self.assertIn(draft["run_id"], draft["review"]["open_action"])
        fingerprint = draft["output"]["brief_sha256"]
        with self.assertRaisesRegex(ToolError, "different draft"):
            jarvis_request_changes(draft["run_id"], "0" * 64, "Change the window.")
        with self.assertRaisesRegex(ToolError, "feedback"):
            jarvis_request_changes(draft["run_id"], fingerprint, " ")
        changed = jarvis_request_changes(draft["run_id"], fingerprint, "Report each cohort.")
        self.assertEqual(changed["status"], "changes_requested")
        revised = self.frame({**self.original, "test": self.original["test"] + " Report each cohort."},
                             prior_draft_id=draft["run_id"])
        with self.assertRaisesRegex(ToolError, "hash"):
            jarvis_approve_brief(revised["run_id"], fingerprint)
        self.assertEqual(jarvis_review_status(revised["run_id"])["status"], "pending")
        approved = jarvis_approve_brief(revised["run_id"], revised["output"]["brief_sha256"])
        self.assertEqual(approved["status"], "approved")
        with self.assertRaisesRegex(ToolError, "already has a decision"):
            jarvis_request_changes(revised["run_id"], revised["output"]["brief_sha256"], "Too late.")
        partial = self.frame({"question": "Which measure should we use?"})
        with self.assertRaisesRegex(ToolError, "open questions"):
            jarvis_submit_review(partial["run_id"])

    def test_installed_recipe_shows_research_threshold_in_browser_and_chat(self):
        threshold = "The training mean must strictly exceed 0.425 IV points in round-trip costs."
        method = profiles.get_topic(self.state, "index-options")["defaults"]["analysis_method"]
        request = {**self.original, "analysis_method": {
            **method, "calculation": {"threshold": threshold}
        }}
        with (running(local_review_handler("Researcher")) as port,
              patch("server.webbrowser.open", return_value=True),
              patch.dict(os.environ, {"JARVIS_REVIEW_UI_PORT": str(port)})):
            draft = self.frame(request)
            status, page = http_call(port, f"/review/{draft['run_id']}")
        calculation = draft["output"]["brief"]["test_calculation"]
        self.assertEqual(calculation["threshold"], threshold)
        self.assertIn("descriptive means", calculation["explanation"])
        self.assertIn(f"**Threshold** {threshold}", draft["test_markdown"])
        self.assertEqual(status, 200)
        self.assertIn(f"<dt>Threshold</dt><dd>{threshold}</dd>", page)

    def test_new_profile_revision_supersedes_pending_review_and_reports_open_failure(self):
        first = self.frame()
        profile_id = first["output"]["profile_id"]
        revision = jarvis_revise_profile(profile_id, {"risk": "Revised assumptions"}, 1, "test-new-revision")
        with (running(local_review_handler("Researcher")) as port,
              patch("server.webbrowser.open", return_value=False),
              patch.dict(os.environ, {"JARVIS_REVIEW_UI_PORT": str(port)})):
            second = jarvis_frame_brief(profile_id=profile_id, revision=revision["revision"])
            self.assertEqual(second["review"]["prior_id"], first["run_id"])
            self.assertEqual(second["review"]["open_status"], "failed")
            self.assertIn("could not open", second["review"]["open_error"])
            self.assertTrue(second["review"]["brief_url"].endswith(f'/{second["run_id"]}/brief.json'))
            self.assertEqual(jarvis_review_status(first["run_id"])["status"], "superseded")

    def test_recipe_review_opens_stored_artifacts(self):
        self.frame()
        run_id = "a" * 32
        configuration = '{"module": "daily_range_gap"}\n'
        implementation = "# recipe source\n"
        diff = "+# recipe source\n"
        output = {"profile_id": "test-profile", "revision": 2, "profile_sha256": "1" * 64,
                  "configuration": json.loads(configuration), "configuration_text": configuration,
                  "configuration_sha256": sha256(configuration.encode()).hexdigest(),
                  "configuration_file": "factories/recipes/config.json",
                  "implementation": implementation, "implementation_sha256": sha256(implementation.encode()).hexdigest(),
                  "implementation_file": "factories/recipes/daily_range_gap.py",
                  "patch": diff, "patch_sha256": sha256(diff.encode()).hexdigest(), "synthetic_result": {"events": []}}
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                       (run_id, "engineering", "recipe-review", "", None, "ok", "{}", json.dumps(output), "{}"))

        with (running(local_review_handler("Researcher")) as port,
              patch("server.webbrowser.open", return_value=True) as launch,
              patch.dict(os.environ, {"JARVIS_REVIEW_UI_PORT": str(port)})):
            review = jarvis_review_recipe(run_id)
            path = f"/recipe-review/{run_id}"
            launch.assert_called_once_with(f"http://127.0.0.1:{port}{path}", new=2)
            self.assertEqual(review["open_status"], "opened")
            status, page = http_call(port, path)
            self.assertEqual(status, 200)
            for field in ("profile_sha256", "configuration_sha256", "implementation_sha256", "patch_sha256"):
                self.assertIn(output[field], page)
            self.assertNotIn("<form", page)
            for name, content in (("configuration.json", configuration), ("implementation.py", implementation), ("change.diff", diff)):
                self.assertEqual(http_call(port, f"{path}/{name}"), (200, content))


if __name__ == "__main__":
    unittest.main()

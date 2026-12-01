"""Loopback approval cannot bind a receipt."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from review_http import LocalHTTPServer
from server import ResearchRequest, jarvis_frame_brief, jarvis_get_example, jarvis_review_status, local_review_handler


class LoopbackTests(unittest.TestCase):
    def test_loopback_approve_post_does_not_bind(self):
        with TemporaryDirectory(prefix="Jarvis trust ") as temporary:
            root = Path(temporary)
            state = root / "journal"
            presence = root / "presence-home"
            env = {key: value for key, value in os.environ.items() if not key.startswith("JARVIS_")}
            env.update(JARVIS_STATE_DIR=str(state), JARVIS_PRESENCE_HOME=str(presence))
            with patch.dict(os.environ, env, clear=True):
                draft = jarvis_frame_brief(ResearchRequest(**jarvis_get_example()["request"]))
                draft_id = draft["run_id"]
                from threading import Thread
                with LocalHTTPServer(("127.0.0.1", 0), local_review_handler("Researcher")) as http:
                    thread = Thread(target=http.serve_forever, daemon=True)
                    thread.start()
                    try:
                        from http.client import HTTPConnection
                        connection = HTTPConnection("127.0.0.1", http.server_port, timeout=15)
                        connection.request("GET", f"/review/{draft_id}")
                        page = connection.getresponse().read().decode()
                        connection.close()
                        token = re.search(r'name="csrf" value="([a-f0-9]{64})"', page)[1]
                        body = urlencode({"action": "approve", "csrf": token})
                        connection = HTTPConnection("127.0.0.1", http.server_port, timeout=15)
                        connection.request("POST", f"/review/{draft_id}", body, {
                            "Content-Type": "application/x-www-form-urlencoded",
                            "Origin": f"http://127.0.0.1:{http.server_port}",
                        })
                        response = connection.getresponse()
                        text = response.read().decode()
                        self.assertEqual(response.status, 409)
                        self.assertIn("cannot bind approval", text)
                        connection.close()
                    finally:
                        http.shutdown()
                        thread.join()
                self.assertEqual(jarvis_review_status(draft_id)["status"], "pending")
                approved = subprocess.run(
                    [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "server.py"),
                     "assert-presence", draft_id, "--reviewer", "Researcher"],
                    capture_output=True, text=True, encoding="utf-8", env=env,
                )
                self.assertEqual(approved.returncode, 0, approved.stderr)
                self.assertEqual(jarvis_review_status(draft_id)["status"], "approved")
                self.assertEqual(jarvis_review_status(draft_id)["approval_id"], json.loads(approved.stdout)["run_id"])


if __name__ == "__main__":
    unittest.main()

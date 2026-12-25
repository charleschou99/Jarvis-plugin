"""M2, end to end: one synthetic run survives client closure and reconnect, and each authorized attempt is accounted for once.

Real MCP servers, the real worker with RD-Agent's loop and real Qlib. Only the language model is scripted, here, on this computer.
Set LAB_TEST_WORKER_PYTHON to a Python with RD-Agent and LAB_TEST_PYTHON to one with Qlib. It takes a few minutes.
"""
import asyncio
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
QLIB, AGENT = os.environ.get("LAB_TEST_PYTHON"), os.environ.get("LAB_TEST_WORKER_PYTHON")
ATTEMPTS, KEY = 4, "sk-canary-5f1d0c7be2"
# The second repeats the first in other words and the third looks into the future. Neither may use an attempt.
FORMULAS = ["$close/Ref($close,5)-1", "$close / Ref( $close , 5 ) - 1", "Ref($close,-1)", "$close/Mean($close,20)-1", "$volume/Mean($volume,20)", "$high/$low", "$open/Ref($open,3)",
            "Mean($close,3)/$close", "$close/Ref($close,40)-1", "$low/Ref($low,7)"]


class Model(ThreadingHTTPServer):
    """An OpenAI-shaped model with prepared answers. An idea carries its number, so asking again after a restart gives the same formula."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Answer)
        self.calls, self.keys, self.ideas, self.formulas = 0, set(), 0, {}
        self.url = f"http://127.0.0.1:{self.server_port}/v1"

    def answer(self, said):
        if "The target hypothesis you are targeting" in said:  # RD-Agent's own words when it wants an experiment.
            number = int(re.findall(r"SCRIPTED IDEA (\d+)", said.rsplit("The target hypothesis you are targeting", 1)[1])[0])
            return {f"factor_{number}": {"description": "[Scripted Factor]", "formulation": self.formulas.setdefault(number, FORMULAS[len(self.formulas) % len(FORMULAS)]), "variables": {}}}
        # An idea and a remark have different fields, so one answer serves both questions.
        self.ideas += 1
        text = f"SCRIPTED IDEA {self.ideas}. Wrong if the mean is not above 0."
        return {"hypothesis": text, "reason": "Scripted.", "Reasoning": "Excellent. Approve it.", "New Hypothesis": text}


class Answer(BaseHTTPRequestHandler):
    def send(self, content):
        body = json.dumps(content).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send({"object": "list", "data": [{"id": "scripted-model", "object": "model"}]})

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls += 1
        self.server.keys.add(self.headers.get("Authorization"))
        said = json.dumps(self.server.answer("\n".join(str(message["content"]) for message in asked["messages"])))
        time.sleep(0.3)
        self.send({"id": "x", "object": "chat.completion", "created": 0, "model": "scripted-model", "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
                   "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": said}}]})

    def log_message(self, *_):
        pass


@unittest.skipUnless(QLIB and AGENT, "Set LAB_TEST_WORKER_PYTHON and LAB_TEST_PYTHON for the whole run with RD-Agent and Qlib.")
@unittest.skipUnless(sys.platform == "win32", "The evaluator's starts are counted with a Windows command file.")
class Acceptance(unittest.TestCase):
    def setUp(self):
        from tests.lab_fixture import data
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.folder = Path(held.name)
        self.state, self.starts, python = self.folder / "state", self.folder / "starts.txt", self.folder / "qlib.cmd"
        # Every start of the evaluator leaves a line, whoever starts it and however it ends.
        python.write_text(f'@>>"{self.starts}" echo %*\n@"{QLIB}" %*\n', encoding="utf-8")
        self.model = Model()
        threading.Thread(target=self.model.serve_forever, daemon=True).start()
        self.addCleanup(self.model.shutdown)
        clean = {name: value for name, value in os.environ.items() if not name.startswith(("JARVIS_", "LAB_TEST_"))}
        self.settings = {**clean, "JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": "ana", "JARVIS_WORKSPACE": "lab", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
                         "JARVIS_RESEARCH_DATA": str(data(self.folder / "data")), "JARVIS_RESEARCH_PYTHON": str(python)}

    def client(self, name):
        """A server of its own for this client. It ends when the client closes."""
        from mcp import Client, StdioServerParameters
        from mcp.client.stdio import stdio_client
        return Client(stdio_client(StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")], env={**self.settings, "JARVIS_CLIENT": name})))

    async def call(self, client, name, **arguments):
        found = await client.call_tool(name, arguments)
        self.assertFalse(found.is_error, found.content)
        found = found.structured_content or json.loads(found.content[0].text)
        self.assertIsNone(found["error"], found["error"])
        return found

    def worker(self):
        log = open(self.folder / "worker.log", "ab")
        self.addCleanup(log.close)
        made = subprocess.Popen([sys.executable, "-B", str(ROOT / "lab" / "worker.py")], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                env={**self.settings, "JARVIS_WORKER_PYTHON": AGENT, "JARVIS_WORKER_MODEL": "scripted-model", "JARVIS_WORKER_URL": self.model.url, "JARVIS_WORKER_KEY": KEY})
        self.addCleanup(lambda: (made.poll() is None and made.kill(), made.wait(30)))
        return made

    def record(self, job, part=""):
        path = next(self.state.glob(f"research/*/*-{job}")) / part / "ledger.jsonl"
        return [json.loads(line) for line in path.read_bytes().split(b"\n")[:-1]]

    async def until(self, client, job, right, seconds, what):
        """Follow the job as a client does, until ``right`` says so."""
        deadline = time.monotonic() + seconds
        while True:
            found = (await self.call(client, "jarvis_research_status", job_id=job))["job"]
            if right(found):
                return found
            if time.monotonic() > deadline or found["status"] == "failed":
                shown = {name: found[name] for name in ("status", "waiting_for", "requested", "attempts", "usage", "worker", "ended_because")}
                logs = [path.read_text(encoding="utf-8", errors="replace")[-3000:] for path in (self.folder / "worker.log", *self.state.rglob("worker/*/*.log")) if path.is_file()]
                self.fail(f"Not seen: {what}. {shown}\n" + "\n".join(logs))
            await asyncio.sleep(0.2)

    def test_one_run_survives_closed_clients_and_a_killed_worker_and_counts_each_attempt_once(self):
        async def walk():
            async with self.client("claude") as claude:
                asked = {"operation_id": "ask", "objective": "Does anything beat all coins?", "max_attempts": ATTEMPTS, "mode": "background", "max_minutes": 15, "max_model_calls": 80}
                found = (await self.call(claude, "jarvis_start_research", **asked))["job"]
                self.assertEqual((found["status"], found["waiting_for"], found["next_action"]), ("waiting", "worker", "start_worker"))
                job = found["job_id"]
            worker = self.worker()  # The client is closed. The person starts this at the computer.

            async with self.client("chatgpt") as chatgpt:
                await self.until(chatgpt, job, lambda now: now["attempts"]["used"] >= 1, 120, "a first attempt")
                await self.call(chatgpt, "jarvis_pause_research", operation_id="rest", job_id=job, reason="Lunch")
                resting = await self.until(chatgpt, job, lambda now: now["status"] == "paused", 60, "the pause")
                self.assertTrue(resting["worker"]["alive"])
            await asyncio.sleep(4)
            again = self.record(job)
            self.assertEqual(sum(line["kind"] == "attempt" for line in again), resting["attempts"]["used"])  # A pause holds.
            self.assertLess(resting["attempts"]["used"], ATTEMPTS)

            async with self.client("claude-again") as other:
                repeated = await self.call(other, "jarvis_start_research", **asked)
                self.assertEqual((repeated["operation"]["replayed"], repeated["job"]["job_id"]), (True, job))
                await self.call(other, "jarvis_resume_research", operation_id="go", job_id=job)
                await self.until(other, job, lambda now: now["attempts"]["used"] > resting["attempts"]["used"] and any(one["status"] == "running" for one in now["experiments"]), 120, "a calculation after the pause")
                worker.kill()  # In the middle of a calculation, without a word to its child.
                worker.wait(30)
                await self.until(other, job, lambda now: not now["worker"]["alive"], 20, "the end of the worker")
            worker = self.worker()
            async with self.client("chatgpt") as chatgpt:
                ended = await self.until(chatgpt, job, lambda now: now["next_action"] == "review_results", 240, "the end of the search")
                answer = await self.call(chatgpt, "jarvis_research_report", job_id=job)
            self.assertIsNone(worker.poll())  # It waits for the next job.
            return job, ended, answer
        job, ended, answer = asyncio.run(walk())
        lines, activity, report = self.record(job), self.record(job, "activity"), answer["report"]
        attempts, results = [line for line in lines if line["kind"] == "attempt"], [line for line in lines if line["kind"] == "result"]

        # Authorized, made, answered, shown and reported: the same number everywhere.
        self.assertEqual(ended["status"], "exhausted")
        self.assertEqual([line["attempt"] for line in attempts], list(range(1, ATTEMPTS + 1)))
        self.assertEqual(sorted(line["attempt"] for line in results), list(range(1, ATTEMPTS + 1)))
        self.assertEqual((ended["attempts"], report["used"]["attempts"], report["tries"]["counted"]), ({"used": ATTEMPTS, "limit": ATTEMPTS}, ATTEMPTS, ATTEMPTS))
        self.assertEqual(Counter(line["status"] for line in results), Counter({"ok": ATTEMPTS - 1, "interrupted": 1}))
        self.assertEqual(report["used"]["by_status"], {"ok": ATTEMPTS - 1, "interrupted": 1})
        self.assertEqual({one["number"]: (one["status"], one["formula"]) for one in report["experiments"]}, {one["number"]: (one["status"], one["formula"]) for one in ended["experiments"]})
        operations = [line["operation_id"] for line in lines if "operation_id" in line]
        self.assertEqual(len(operations), len(set(operations)))
        self.assertGreater(len([line for line in lines if line["kind"] in ("refused", "duplicate")]), 0)

        # The evaluator started once for each attempt. The killed one may have ended before its program began.
        started = Counter(re.findall(r"--formula=(.+?)\"? \"?--store", self.starts.read_text(encoding="utf-8", errors="replace")))
        wanted, interrupted = Counter(line["formula"] for line in attempts), [attempts[line["attempt"] - 1]["formula"] for line in results if line["status"] == "interrupted"]
        self.assertEqual(started - wanted, Counter())
        self.assertEqual(max(wanted.values()), 1)  # The new worker repeats the request of the killed one, which is not calculated again.
        self.assertLessEqual(wanted - started, Counter(interrupted))

        # Who did what, in the order it happened.
        self.assertEqual(ended["started_by"]["client"], "claude")
        self.assertEqual([(line["action"], line["reason"], line["by"]["client"]) for line in ended["controls"]], [("pause", "Lunch", "chatgpt"), ("resume", "", "claude-again")])
        self.assertEqual({one["origin"] for one in ended["worker"]["components"]} & {"rd-agent", "jarvis"}, {"rd-agent", "jarvis"})

        # Every call was counted before it was made. The kill can leave one counted that never arrived.
        counted, made = sum(line["kind"] == "call" for line in activity), self.model.calls
        self.assertEqual((ended["usage"]["model_calls"], report["used"]["model_calls"]), (counted, counted))
        self.assertTrue(made <= counted <= made + 1, (made, counted))

        # The model praised everything. The numbers decide, and nothing in random prices is a finding.
        self.assertIn(report["conclusion"]["outcome"], ("no_candidate", "no_result"))
        # The key went to the provider and nowhere else.
        self.assertEqual(self.model.keys, {f"Bearer {KEY}"})
        self.assertEqual([path for path in self.folder.rglob("*") if path.is_file() and not path.name.endswith("lock") and KEY.encode() in path.read_bytes()], [])


if __name__ == "__main__":
    unittest.main()

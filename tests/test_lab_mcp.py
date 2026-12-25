"""One investigation across separately started servers, as each client starts its own."""
import asyncio
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
RESEARCH = {"jarvis_start_research", "jarvis_propose_experiment", "jarvis_research_status", "jarvis_remember", "jarvis_list_preferences"}


class SharedJob(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state = held.name

    def server(self, client, owner="ana", **more):
        environment = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        environment |= {"JARVIS_STATE_DIR": self.state, "JARVIS_PRINCIPAL": owner, "JARVIS_WORKSPACE": "lab", "JARVIS_CLIENT": client, "PYTHONDONTWRITEBYTECODE": "1", **more}
        return Client(stdio_client(StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")], env=environment)))

    @staticmethod
    async def call(client, name, **arguments):
        found = await client.call_tool(name, arguments)
        if found.is_error:
            raise AssertionError(found.content[0].text)
        return found.structured_content or json.loads(found.content[0].text)

    def test_preferences_and_identity_across_clients(self):
        async def walk():
            async with self.server("claude") as claude:
                await self.call(claude, "jarvis_remember", operation_id="1", kind="preference", key="volatility", value="S&P 500")
                self.assertEqual((await self.call(claude, "jarvis_start_research", operation_id="2", objective="x", max_attempts=2))["error"]["code"], "engine_unavailable")
            async with self.server("chatgpt") as chatgpt:
                self.assertEqual([item["value"] for item in (await self.call(chatgpt, "jarvis_list_preferences"))["preferences"]], ["S&P 500"])
                await self.call(chatgpt, "jarvis_remember", operation_id="3", kind="preference", key="volatility", value="VIX futures")
            async with self.server("claude") as claude, self.server("claude", owner="ben") as ben:
                self.assertEqual([item["value"] for item in (await self.call(claude, "jarvis_list_preferences"))["preferences"]], ["VIX futures"])
                self.assertEqual((await self.call(ben, "jarvis_list_preferences"))["preferences"], [])
        asyncio.run(walk())

    def test_text_without_empty_space_for_a_chat_only(self):
        async def walk():
            async with self.server("claude") as claude, self.server("hermes", JARVIS_TOOLSET="research") as hermes:
                await self.call(claude, "jarvis_remember", operation_id="1", kind="preference", key="größe", value="a\n  b: 1e-06, \"c\"")
                for client, dense in ((claude, True), (hermes, False)):
                    found = await client.call_tool("jarvis_list_preferences", {})
                    text = found.content[0].text
                    self.assertEqual((json.loads(text), text.count("\n") == 0), (found.structured_content, dense))
                    self.assertIn("größe", text)
                guide = await claude.call_tool("jarvis_get_skill", {"name": "jarvis-daily"})
                self.assertEqual(guide.content[0].text, (ROOT / "skills/jarvis-daily/SKILL.md").read_text(encoding="utf-8"))
        asyncio.run(walk())

    def test_old_notes_are_mentioned_until_the_owner_has_some(self):
        async def walk():
            async with self.server("claude", owner="local", JARVIS_WORKSPACE="default") as unnamed:
                await self.call(unnamed, "jarvis_remember", operation_id="1", kind="preference", key="a", value="b")
            async with self.server("claude") as ana:
                self.assertIn("import-notes", (await self.call(ana, "jarvis_daily", operation_id="d"))["earlier_notes"])
                self.assertIn("earlier_notes", await self.call(ana, "jarvis_list_preferences"))
                await self.call(ana, "jarvis_remember", operation_id="2", kind="preference", key="a", value="c")
                self.assertNotIn("earlier_notes", await self.call(ana, "jarvis_list_preferences"))
        asyncio.run(walk())

    def test_the_research_toolset_has_no_other_tool(self):
        async def walk():
            async with self.server("hermes", JARVIS_TOOLSET="research") as hermes:
                self.assertEqual({tool.name for tool in (await hermes.list_tools()).tools}, RESEARCH)
                self.assertEqual((await hermes.list_resources()).resources, [])
                self.assertTrue((await hermes.call_tool("jarvis_approve_brief", {"draft_id": "a" * 32, "brief_sha256": "a" * 64})).is_error)
            async with self.server("claude") as claude:
                self.assertLess(RESEARCH, {tool.name for tool in (await claude.list_tools()).tools})
        asyncio.run(walk())

    def prepared(self):
        """Settings for research data whose store counts as prepared, so a job can start without Qlib. Nothing can be calculated."""
        from lab import engine
        folder = Path(self.state) / "data"
        (folder / engine.STORE).mkdir(parents=True)
        for name, content in {**dict.fromkeys(engine.TRAINING, "x"), f"{engine.STORE}/a": "x", "manifest.json": '{"evidence": "synthetic"}'}.items():
            (folder / name).write_text(content, encoding="utf-8")
        (folder / engine.STORE_RECORD).write_text(json.dumps({"panel_sha256": engine.file_digest(folder / engine.TRAINING[0]), "store_sha256": engine.tree_digest(folder / engine.STORE)}))
        return {engine.DATA_ENV: str(folder), engine.PYTHON_ENV: sys.executable}

    def test_a_background_job_is_steered_from_any_client(self):
        async def walk():
            async with self.server("claude", **self.prepared()) as claude, self.server("chatgpt") as chatgpt:
                found = await self.call(claude, "jarvis_start_research", operation_id="1", objective="x", max_attempts=2, mode="background", max_minutes=5, max_model_calls=7)
                job = found["job"]
                self.assertEqual((job["status"], job["waiting_for"], job["next_action"], job["limits"], job["worker"]["alive"]),
                                 ("waiting", "worker", "start_worker", {"minutes": 5, "model_calls": 7}, False))
                own = {"job_id": job["job_id"]}
                refused = await self.call(chatgpt, "jarvis_propose_experiment", operation_id="2", hypothesis="h", formula="$close", **own)
                self.assertEqual(refused["error"]["code"], "worker_owns_job")
                paused = await self.call(chatgpt, "jarvis_pause_research", operation_id="3", reason="later", **own)
                self.assertEqual((paused["operation"]["outcome"], paused["job"]["status"], paused["job"]["controls"][0]["reason"]), ("paused", "paused", "later"))
                self.assertEqual((await self.call(claude, "jarvis_resume_research", operation_id="4", **own))["job"]["status"], "waiting")
                self.assertEqual((await self.call(claude, "jarvis_stop_research", operation_id="5", **own))["job"]["status"], "stopped")
                again = await self.call(chatgpt, "jarvis_pause_research", operation_id="3", reason="later", **own)
                self.assertEqual((again["operation"]["replayed"], again["job"]["status"]), (True, "stopped"))
                self.assertEqual((await self.call(claude, "jarvis_resume_research", operation_id="6", **own))["error"]["code"], "job_ended")
                report = await self.call(chatgpt, "jarvis_research_report", **own)
                self.assertEqual((report["error"], report["comparison"], report["report"]["conclusion"]["outcome"]), (None, None, "no_result"))
                compared = await self.call(chatgpt, "jarvis_compare_experiments")
                self.assertEqual((compared["error"], compared["report"], compared["comparison"]["total"]), (None, None, 0))
                named = await self.call(chatgpt, "jarvis_compare_experiments", evidence_ids=[job["job_id"] + "/1"])
                self.assertEqual(named["error"]["code"], "unknown_job")
        asyncio.run(walk())

    def test_the_research_toolset_cannot_start_a_background_job(self):
        async def walk():
            async with self.server("hermes", JARVIS_TOOLSET="research", **self.prepared()) as hermes:
                tool = next(tool for tool in (await hermes.list_tools()).tools if tool.name == "jarvis_start_research")
                self.assertEqual(set(tool.input_schema["properties"]), {"operation_id", "objective", "max_attempts"})
                found = await self.call(hermes, "jarvis_start_research", operation_id="1", objective="x", max_attempts=2, mode="background", max_minutes=5, max_model_calls=7)
                self.assertEqual((found["job"]["mode"], found["job"]["status"], found["job"]["limits"]), ("interactive", "open", None))
                self.assertTrue((await hermes.call_tool("jarvis_stop_research", {"operation_id": "2", "job_id": found["job"]["job_id"]})).is_error)
        asyncio.run(walk())

    def command(self, *arguments, **more):
        environment = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        environment |= {"JARVIS_STATE_DIR": self.state, "JARVIS_PRINCIPAL": "ana", "JARVIS_WORKSPACE": "lab", "JARVIS_CLIENT": "panel", "PYTHONDONTWRITEBYTECODE": "1", **more}
        return subprocess.run([sys.executable, "-B", str(ROOT / "lab" / "service.py"), *arguments], capture_output=True, text=True, encoding="utf-8", env=environment, cwd=self.state)

    def test_the_commands_give_the_same_answers(self):
        async def begin():
            async with self.server("claude", **self.prepared()) as claude:
                return (await self.call(claude, "jarvis_start_research", operation_id="1", objective="x", max_attempts=2, mode="background"))["job"]["job_id"]
        job = asyncio.run(begin())

        def run(*arguments):
            done = self.command(*arguments)
            self.assertEqual((done.returncode, done.stderr), (0, ""))
            return json.loads(done.stdout)
        paused = run("pause", "--job", job, "--operation-id", "2", "--reason", "später")
        self.assertEqual((paused["job"]["status"], paused["job"]["controls"][0]["reason"], paused["job"]["controls"][0]["by"]["client"]), ("paused", "später", "panel"))
        self.assertTrue(run("pause", "--job", job, "--operation-id", "2", "--reason", "später")["operation"]["replayed"])
        self.assertEqual(run("resume", "--job", job, "--operation-id", "3")["job"]["status"], "waiting")
        self.assertEqual(run("stop", "--job", job, "--operation-id", "4")["job"]["status"], "stopped")
        self.assertEqual(run("stop", "--job", job, "--operation-id", "5")["error"]["code"], "job_ended")
        self.assertEqual(run("pause", "--job", "f" * 32, "--operation-id", "6")["error"]["code"], "unknown_job")
        self.assertEqual(run("report", "--job", "f" * 32)["error"]["code"], "unknown_job")
        self.assertEqual(run("report", "--job", job)["report"]["conclusion"]["outcome"], "no_result")
        self.assertEqual(run("compare")["comparison"]["total"], 0)
        self.assertEqual(run("compare", "--evidence", job + "/1", job + "/2")["error"]["code"], "unknown_job")
        self.assertEqual(run("status", "--job", job)["job"]["status"], "stopped")
        for usage in (("pause", "--job", job), ("stop", "--operation-id", "7"), ("report",), ("evaluate",), ()):
            self.assertEqual(self.command(*usage).returncode, 2, usage)
        policy = Path(self.state) / "policy.json"
        for action in (("pause", "--job", job, "--operation-id", "8"), ("report", "--job", job), ("compare",), ("status",)):
            done = self.command(*action, JARVIS_POLICY_FILE=str(policy))
            self.assertEqual((done.returncode, done.stdout), (1, ""), action)
            self.assertIn("access policy", done.stderr)

    def test_the_fixtures_are_what_the_service_answers_today(self):
        """Apart from IDs, hashes and times. If this fails, run ``python tests/lab_fixture.py payloads docs/research-contract``."""
        made = Path(self.state) / "made"
        subprocess.run([sys.executable, "-B", str(ROOT / "tests" / "lab_fixture.py"), "payloads", str(made)], check=True, capture_output=True)

        def plain(folder):
            changing = r"[0-9a-f]{64}|[0-9a-f]{32}|\d{4}-\d\d-\d\dT[0-9:+]+|(?<=\"minutes\": )[0-9.]+|[0-9.]+(?= working minutes\.)"
            return {path.name: re.sub(changing, "*", path.read_text(encoding="utf-8")) for path in folder.glob("*.json")}
        self.assertEqual(plain(made), plain(ROOT / "docs" / "research-contract"))

    @unittest.skipUnless(os.environ.get("LAB_TEST_PYTHON"), "Set LAB_TEST_PYTHON to a Python with Qlib for the real calculation.")
    def test_a_real_calculation_started_in_one_client_and_read_in_another(self):
        from tests.lab_fixture import data
        folder = str(data(Path(self.state) / "data"))
        engine = {"JARVIS_RESEARCH_DATA": folder, "JARVIS_RESEARCH_PYTHON": os.environ["LAB_TEST_PYTHON"]}

        async def walk():
            async with self.server("claude", **engine) as claude:
                job = (await self.call(claude, "jarvis_start_research", operation_id="1", objective="Momentum", max_attempts=2))["job"]["job_id"]
                request = {"operation_id": "2", "job_id": job, "hypothesis": "h", "formula": "$close/Ref($close,5)-1"}
                first = await self.call(claude, "jarvis_propose_experiment", **request)
                self.assertEqual(first["job"]["experiments"][0]["status"], "ok")
            async with self.server("chatgpt") as chatgpt:  # Reads without any research data of its own.
                self.assertEqual((await self.call(chatgpt, "jarvis_research_status", job_id=job))["job"], first["job"])
                self.assertEqual((await self.call(chatgpt, "jarvis_propose_experiment", **request))["job"], first["job"])
            async with self.server("claude", **engine) as claude, self.server("hermes", JARVIS_TOOLSET="research", **engine) as hermes:
                # In a chat each answer holds the new experiment only, and the report holds none twice. A model that searches on its own sees all.
                second = {"operation_id": "3", "job_id": job, "hypothesis": "h", "formula": "$close/Ref($close,20)-1"}
                shown, whole = await self.call(claude, "jarvis_propose_experiment", **second), await self.call(hermes, "jarvis_propose_experiment", **second)
                self.assertEqual(([one["number"] for one in shown["job"]["experiments"]], shown["job"].pop("left_out")), ([2], {"experiments": 1, "see": "jarvis_research_status"}))
                self.assertEqual([one["number"] for one in whole["job"]["experiments"]], [1, 2])
                self.assertEqual({**shown["job"], "experiments": whole["job"]["experiments"]}, whole["job"])
                report, full = await self.call(claude, "jarvis_research_report", job_id=job), json.loads(self.command("report", "--job", job, **engine).stdout)
                self.assertEqual((report["job"]["experiments"], report["job"].pop("left_out")), ([], {"experiments": 2, "see": "report.experiments"}))
                self.maxDiff = None; self.assertEqual({**report["job"], "experiments": full["job"]["experiments"]}, full["job"]); self.assertEqual(report["report"], full["report"])
                self.assertEqual((list(report)[3], list(report["report"])[:3], report.keys()), ("report", ["text", "conclusion", "uncertainty"], full.keys()))
                again = await self.call(claude, "jarvis_start_research", operation_id="4", objective="Again", max_attempts=2)
                same = await self.call(claude, "jarvis_propose_experiment", operation_id="5", job_id=job, hypothesis="h", formula="$close/Ref($close,5)-1")
                self.assertEqual(same["error"]["code"], "attempts_exhausted")
                other = (await self.call(claude, "jarvis_propose_experiment", operation_id="6", job_id=again["job"]["job_id"], hypothesis="h", formula="$close/Ref($close,5)-1"))
                self.assertEqual((other["operation"]["outcome"], other["job"]["experiments"], other["job"]["uncounted_proposals"][0]["same_as"]), ("duplicate", [], {"job_id": job, "number": 1}))
                await self.call(claude, "jarvis_propose_experiment", operation_id="7", job_id=again["job"]["job_id"], hypothesis="h", formula="$close/Ref($close,40)-1")
                here = await self.call(claude, "jarvis_propose_experiment", operation_id="8", job_id=again["job"]["job_id"], hypothesis="h", formula="$close/Ref($close,40)-1")
                self.assertEqual((here["operation"]["outcome"], [one["number"] for one in here["job"]["experiments"]]), ("duplicate", [1]))
            async with self.server("claude", owner="ben") as ben:
                self.assertEqual((await self.call(ben, "jarvis_research_status", job_id=job))["error"]["code"], "unknown_job")
        asyncio.run(walk())


if __name__ == "__main__":
    unittest.main()

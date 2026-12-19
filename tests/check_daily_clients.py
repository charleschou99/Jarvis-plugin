"""Exercise three plugin launch configurations, not the host UIs or their models."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from check_mcp import call

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from benchmark.week_baseline import _request as synthetic_gap_request
from clients.claude.build_bundle import build


def config(path):
    return json.loads(path.read_text(encoding="utf-8"))


class DailyClients(unittest.TestCase):
    @asynccontextmanager
    async def launch(self, config, root):
        params = StdioServerParameters(
            command=config["command"],
            args=[arg.replace("${CLAUDE_PLUGIN_ROOT}", str(root)).replace("${__dirname}", str(root))
                  for arg in config["args"]],
            cwd=str(root / config["cwd"] if "cwd" in config else self.work),
            env={"JARVIS_STATE_DIR": str(self.work / "state"), "UV_PYTHON": sys.executable},
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            info = await session.initialize()
            self.assertEqual(info.server_info.version, self.version)
            guide = await call(session, "jarvis_get_skill", {"name": "jarvis-daily"})
            self.assertEqual(guide["result"], self.guide)
            yield session

    def test_resume_across_launchers(self):
        self.version = config(ROOT / "plugin.json")["version"]
        self.guide = (ROOT / "skills/jarvis-daily/SKILL.md").read_text(encoding="utf-8")
        with TemporaryDirectory(prefix="Jarvis daily launch ") as tmp:
            self.work = Path(tmp)
            bundle = self.work / "extension"
            with ZipFile(build(self.work / "test.mcpb")) as archive:
                archive.extractall(bundle)
            asyncio.run(self.conversation(bundle))

    async def conversation(self, bundle):
        cursor = config(ROOT / ".cursor-plugin/plugin.json")
        self.assertEqual(cursor["version"], self.version)
        launch = config(ROOT / cursor["mcpServers"])["mcpServers"]["jarvis"]
        async with self.launch(launch, ROOT) as session:
            for topic in ("index-options", "equity-events"):
                example = await call(session, "jarvis_get_example", {"topic": topic})
                await call(session, "jarvis_create_profile", {
                    "topic": topic, "request": example["request"], "operation_id": topic,
                })
            morning = await call(session, "jarvis_daily", {"operation_id": "morning"})
            first, second = morning["items"]
            await call(session, "jarvis_remember", {
                "kind": "priority", "key": "priority", "value": "high",
                "profile_id": second["profile_id"], "operation_id": "reorder",
            })

        manifest = config(bundle / "manifest.json")
        self.assertEqual(manifest["version"], self.version)
        async with self.launch(manifest["server"]["mcp_config"], bundle) as session:
            follow = await call(session, "jarvis_investigate", {"position": 2})
            self.assertEqual(follow["presented"], second)
            self.assertEqual(follow["current"]["priority"], "high")
            self.assertTrue(follow["feasibility"]["method_ready"])
            await call(session, "jarvis_remember", {
                "kind": "correction", "key": "sample", "value": "Keep all events.",
                "profile_id": second["profile_id"], "operation_id": "correct",
            })
            revised = await call(session, "jarvis_daily", {"operation_id": "afternoon"})
            self.assertEqual(revised["items"][1], first)

        portable = config(ROOT / "mcp.json")["mcpServers"]["jarvis"]
        async with self.launch(portable, ROOT) as session:
            follow = await call(session, "jarvis_investigate", {
                "position": 2, "briefing_id": morning["briefing_id"],
            })
            self.assertEqual(follow["presented"], second)
            self.assertIn("Keep all events.", [note["value"] for note in follow["notes"]])
            quiet = await call(session, "jarvis_daily", {"operation_id": "evening"})
            self.assertEqual(quiet["changes"], [])
            self.assertEqual(await call(session, "jarvis_list_runs"), {"runs": []})

            # Replay the missing-method intake without granting a synthetic approval.
            equity = await call(session, "jarvis_get_example", {"topic": "equity-events"})
            draft = await call(session, "jarvis_frame_brief", {
                "topic": "equity-events", "request": synthetic_gap_request(equity["request"]),
                "operation_id": "unbound-gaps",
            })
            self.assertEqual(draft["review"]["status"], "pending")
            agenda = await call(session, "jarvis_daily", {"operation_id": "new-draft"})
            position = next(i for i, item in enumerate(agenda["items"], 1)
                            if item["profile_id"] == draft["output"]["profile_id"])
            gap = await call(session, "jarvis_investigate", {"position": position})
            self.assertTrue(gap["feasibility"]["reviewable"])
            self.assertFalse(gap["feasibility"]["method_ready"])
            review = await call(session, "jarvis_review_status", {"draft_id": draft["run_id"]})
            self.assertEqual(review["status"], "pending")
            self.assertIsNone(review["approval_id"])


if __name__ == "__main__":
    unittest.main()

"""The finance-only scope through the MCP tools and the shipped bundle."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver.exceptions import ToolError

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

INDEX = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
WARD = {**INDEX, "question": "Did the blood pressure of ward patients change after the new diet started?",
        "hypothesis": "Patients on the new diet have lower blood pressure than matched patients.",
        "universe": "Hospital patients with two readings", "population": "Hospital ward patients"}


class ScopeTools(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name) / "state"
        patcher = patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def refused(self, call):
        with self.assertRaises(ToolError) as caught:
            call()
        self.assertIn("finance-only scope", str(caught.exception))
        self.assertEqual(server.jarvis_list_runs()["runs"], [])
        self.assertEqual(list(self.state.glob("profiles/*")), [])

    def test_nonfinance_work_is_refused_under_a_finance_topic(self):
        ward = server.ResearchRequest(**WARD)
        self.refused(lambda: server.jarvis_frame_brief(request=ward, topic="index-options"))
        self.refused(lambda: server.jarvis_frame_brief(request=ward))
        self.refused(lambda: server.jarvis_create_profile("index-options", ward, "ward"))
        self.refused(lambda: server.jarvis_create_profile("general", server.ResearchRequest(**INDEX), "general"))
        self.refused(lambda: server.jarvis_split_dataset("synthetic-software-ab", user_column="user_id", training_percent=70))
        with closing(sqlite3.connect(self.state / "scope-denials.sqlite3")) as db:
            rows = db.execute("SELECT action, reason, subject FROM scope_denials").fetchall()
        self.assertEqual(len(rows), 5)
        self.assertNotIn("blood", json.dumps(rows))

    def test_a_topic_declares_or_inherits_its_market(self):
        self.refused(lambda: server.jarvis_create_topic("ward", "Ward studies", "Blood pressure readings"))
        self.assertEqual(server.jarvis_create_topic("carry", "Carry", "Roll-down strategies", market=["rates", "fx"])["market"], ["rates", "fx"])
        self.assertEqual(server.jarvis_create_topic("gaps", "Gaps", "Opening moves", base_topic="equity-events")["market"],
                         ["equities", "etfs", "equity-indexes"])

    def test_the_tool_offers_every_market_the_scope_accepts(self):
        self.assertEqual(server.AssetClass.__args__, tuple(server.finance.ASSET_CLASSES))
        self.assertEqual(server.jarvis_create_topic("coins", "Coins", "Daily signals", market=["crypto"])["market"], ["crypto"])

    def test_a_stated_market_is_part_of_the_brief_a_person_approves(self):
        question = "Do they give it back within a week?"
        self.refused(lambda: server.jarvis_frame_brief(request=server.ResearchRequest(question=question), topic="equity-events"))
        self.refused(lambda: server.jarvis_frame_brief(request=server.ResearchRequest(question=question, market=["fx"]), topic="equity-events"))
        framed = server.jarvis_frame_brief(request=server.ResearchRequest(question=question, market=["equities"]), topic="equity-events")
        self.assertEqual(framed["output"]["brief"]["market"], ["equities"])

    def test_the_bundle_refuses_too(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, ZipFile(ROOT / "clients/claude/jarvis.mcpb") as archive:
            archive.extractall(folder)

            async def run():
                params = StdioServerParameters(command=sys.executable, args=["-B", str(Path(folder) / "server.py")], cwd=folder,
                                               env={"JARVIS_STATE_DIR": str(self.state)})
                async with Client(params) as client:
                    self.assertEqual(len((await client.list_tools()).tools), 63)
                    return await client.call_tool("jarvis_frame_brief", {"request": WARD, "topic": "index-options"})
            response = asyncio.run(run())
        self.assertTrue(response.is_error)
        self.assertIn("finance-only scope", response.content[0].text)


if __name__ == "__main__":
    unittest.main()

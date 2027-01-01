"""The memory tools through separately started servers, as each client starts its own."""
import asyncio
from hashlib import sha256
from inspect import cleandoc
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
from graph.project import Records  # noqa: E402
from kit import outcomes, profiles  # noqa: E402
from kit.store import encode  # noqa: E402
import server  # noqa: E402
from tests import graph_fixture  # noqa: E402
from tests.test_graph_project import Case, query, rewrite  # noqa: E402

READS = {"jarvis_graph_search", "jarvis_graph_expand", "jarvis_graph_explain", "jarvis_graph_connect", "jarvis_research_gaps", "jarvis_list_memory", "jarvis_graph_view"}
CHANGES = {"jarvis_suggest_memory", "jarvis_link_records", "jarvis_decide_memory", "jarvis_correct_memory", "jarvis_forget_memory", "jarvis_memory_settings"}
VIEW = "ui://jarvis/graph-view.html"
# (tools, SHA-256 of their definitions, SHA-256 of the instructions) before the memory tools existed.
RESEARCH_BEFORE = (5, "fbfc53ccd2740dc6c2dfa949f566964621ce1ed1ebb4b3edaa1f2f22dd027349", "3271f69f093066f7b47b629bf7a8ea11289daba25d46ad88195d4ed234d2ee5f")
# The full list without the memory tools. 0.8.1 changed it: nine tools between the two decisions, the evidence plan in the brief, the recipe in parts, packets as a file, the example of a whole study, studies
# in research jobs, the warnings that a person accepts, and what a log entry and a cost basis have to say. 0.8.2 changed the text of three: what the evidence plan states, and that notes need no answer. The list for research only stayed as it was.
# 0.8.4 adds optional daily planning and conclusion links, and documents finance scope and search logs.
# The revised attach_log description explains grouping by design and separate stable step IDs.
# M3 also compares each unmodified argument and every required field with the previous client contract.
FULL_BEFORE = (59, "3ff6939092a3aab33e858047e4438b63d0216388e26c246ea0e6340f2a8a18dd",
               "d0bcffe6ba241d67f6022b2fc307c0b5aceffb96ef1b7f7f4119af2547c659e0")


class Memory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(held.cleanup)
        before = {name: value for name, value in os.environ.items() if name.startswith("JARVIS_")}

        def cleared():
            for name in [name for name in os.environ if name.startswith("JARVIS_")]:
                del os.environ[name]
        cls.addClassCleanup(lambda: (cleared(), os.environ.update(before)))
        cleared()
        cls.state = Path(held.name) / "state"
        cls.state.mkdir()
        (cls.study, cls.other, cls.bad, cls.holdout), cls.job = graph_fixture.workspace(cls.state, Path(held.name) / "data")

    def server(self, client, owner="ana", **more):
        environment = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        environment |= {"JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": owner, "JARVIS_WORKSPACE": "synthetic-lab", "JARVIS_CLIENT": client, "PYTHONDONTWRITEBYTECODE": "1", **more}
        return Client(stdio_client(StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")], env=environment)))

    @staticmethod
    async def call(client, tool, code=None, **arguments):
        found = await client.call_tool(tool, arguments)
        if found.is_error:
            raise AssertionError(found.content[0].text)
        answer = found.structured_content or json.loads(found.content[0].text)
        if (answer["error"] or {}).get("code") != code:
            raise AssertionError(answer["error"])
        return answer

    @staticmethod
    async def offered(client):
        tools = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in (await client.list_tools()).tools]
        for tool in tools:  # Python 3.13 and later remove the indentation of a docstring themselves.
            tool["description"] = cleandoc(tool["description"])
        return len(tools), sha256(json.dumps(tools, sort_keys=True).encode()).hexdigest(), sha256(client.instructions.encode()).hexdigest()

    def test_who_is_offered_what(self):
        async def walk():
            async with self.server("hermes", JARVIS_TOOLSET="research") as hermes, self.server("claude", JARVIS_GRAPH="off") as without, self.server("claude") as claude:
                self.assertEqual(await self.offered(hermes), RESEARCH_BEFORE)
                self.assertEqual(await self.offered(without), FULL_BEFORE)
                self.assertNotIn(VIEW, [str(one.uri) for one in (await without.list_resources()).resources])
                self.assertTrue((await without.call_tool("jarvis_graph_search", {})).is_error)
                tools = {tool.name: tool for tool in (await claude.list_tools()).tools}
                self.assertEqual(len(tools), 72)
                self.assertIn("at, what and design", tools["jarvis_attach_log"].description)
                self.assertIn("distinct stable step_id", tools["jarvis_attach_log"].description)
                for name in READS | CHANGES:
                    hints = tools[name].annotations
                    self.assertEqual((hints.read_only_hint, bool(hints.destructive_hint)), (name in READS, name == "jarvis_forget_memory"), name)
                    self.assertLess(len(tools[name].description), 700, name)
        asyncio.run(walk())

    def test_a_note_across_clients_until_it_is_forgotten(self):
        async def walk():
            async with self.server("claude") as claude, self.server("chatgpt") as chatgpt, self.server("claude", owner="ben") as ben:
                about = ["study:" + self.study]
                item = (await self.call(claude, "jarvis_suggest_memory", operation_id="1", kind="question", key="costs", value="quagga costs?", about=about))["item"]
                self.assertEqual((item["status"], item["said_by"]), ("suggested", "model"))
                seen = await self.call(chatgpt, "jarvis_graph_search", text="quagga")
                self.assertEqual((seen["graph"]["total"], seen["graph"]["nodes"][0]["state"]), (1, "suggested"))
                self.assertEqual((await self.call(ben, "jarvis_graph_search", text="quagga"))["graph"]["total"], 0)
                self.assertGreater((await self.call(ben, "jarvis_graph_search"))["graph"]["total"], 5)
                item = (await self.call(chatgpt, "jarvis_decide_memory", operation_id="2", item_id=item["item_id"], version=item["version"], decision="confirm"))["item"]
                self.assertEqual((item["status"], item["confirmed_at_host"]), ("active", False))
                old, item = item, (await self.call(claude, "jarvis_correct_memory", operation_id="3", item_id=item["item_id"], version=item["version"], value="quagga fees?"))["item"]
                await self.call(chatgpt, "jarvis_forget_memory", code="changed", operation_id="4", item_id=item["item_id"], version=old["version"])
                await self.call(chatgpt, "jarvis_forget_memory", operation_id="5", item_id=item["item_id"], version=item["version"])
                for client in (claude, chatgpt):  # Both servers still run.
                    self.assertEqual((await self.call(client, "jarvis_graph_search", text="quagga"))["graph"]["total"], 0)
                    await self.call(client, "jarvis_graph_explain", code="unknown_id", id=item["item_id"])
                    self.assertNotIn("quagga", json.dumps([await self.call(client, name) for name in ("jarvis_list_memory", "jarvis_research_gaps", "jarvis_graph_view")]))
                await self.call(claude, "jarvis_suggest_memory", code="forgotten", operation_id="1", kind="question", key="costs", value="quagga costs?", about=about)
        asyncio.run(walk())

    def test_answers_name_what_is_withdrawn_and_quote_calls_unchanged(self):
        async def walk():
            async with self.server("claude") as claude:
                study, bad, trial = "study:" + self.study, "study:" + self.bad, f"experiment:{self.job}/1"
                node = (await self.call(claude, "jarvis_graph_explain", id=bad))["item"]
                self.assertEqual((node["standing"]["state"], node["standing"]["supports_conclusions"]), ("withdrawn", False))
                found = await self.call(claude, "jarvis_graph_search", limit=200)
                self.assertNotIn("standing", found)
                self.assertEqual(next(one for one in found["graph"]["nodes"] if one["id"] == bad)["source"], {"tool": "jarvis_recall", "arguments": {"run_id": self.bad}})
                await self.call(claude, "jarvis_link_records", operation_id="l-1", start=study, end=trial, relation="may_explain", said_by="person")
                await self.call(claude, "jarvis_link_records", code="unknown_item", operation_id="l-2", start=study, end="idea:nowhere", relation="may_explain", said_by="person")
                chains = (await self.call(claude, "jarvis_graph_connect", start=bad, end=trial, limit=1))["chains"]
                self.assertEqual((chains[0]["records_only"], len(chains[0]["warnings"])), (False, 2))
                self.assertGreater((await self.call(claude, "jarvis_graph_expand", ids=[study], depth=2))["graph"]["shown"], 5)
        asyncio.run(walk())

    def test_the_library_does_not_repeat_what_a_person_wrote(self):
        async def walk():
            async with self.server("claude") as claude:
                for name, arguments in (("jarvis_suggest_memory", {"operation_id": "x", "kind": "question", "key": "k", "value": ["quagga"]}), ("jarvis_suggest_memory", {"operation_id": "x", "kind": "quagga", "key": "k", "value": "v"}),
                                        ("jarvis_suggest_memory", {"operation_id": "x", "kind": "excerpt", "key": "k", "value": "v", "source": {"quagga": ["quagga"]}}), ("jarvis_graph_search", {"text": {"quagga": 1}}), ("jarvis_remember", {"operation_id": "x", "kind": "preference", "key": "k", "value": ["quagga"]}),
                                        ("jarvis_correct_memory", {"operation_id": "x", "item_id": "quagga", "version": "v", "value": "v"}), ("jarvis_link_records", {"operation_id": "x", "start": "quagga"})):
                    found = await claude.call_tool(name, arguments)
                    self.assertTrue(found.is_error, name)
                    self.assertIn(name, found.content[0].text)
                    self.assertNotIn("quagga", found.content[0].text)
                await self.call(claude, "jarvis_suggest_memory", code="invalid_request", operation_id="x", kind="question", key="k", value="quagga" * 1000)
        asyncio.run(walk())

    def test_an_unknown_argument_is_refused(self):
        async def walk():
            async with self.server("claude") as claude:
                for name in READS | CHANGES:
                    found = await self.call(claude, name, code="invalid_request", quagga="quagga")
                    self.assertIn(name + " takes only: ", found["error"]["message"])
                    self.assertNotIn("quagga", json.dumps(found))
                saved = await self.call(claude, "jarvis_suggest_memory", operation_id="u-1", kind="question", key="k", value="Why?", said_by="person")
                self.assertEqual(saved["item"]["status"], "active")
                first = await self.call(claude, "jarvis_list_memory", limit=1)
                rest = await self.call(claude, "jarvis_list_memory", before=first["items"][0]["item_id"])
                self.assertNotIn(first["items"][0], rest["items"])
        asyncio.run(walk())

    def test_the_mode_of_a_chat_never_passes_the_limit_of_the_host(self):
        async def walk():
            async with self.server("claude", owner="eva") as claude, self.server("chatgpt", owner="eva") as chatgpt:
                self.assertEqual((await self.call(claude, "jarvis_memory_settings"))["settings"]["mode"], "suggest")
                await self.call(claude, "jarvis_memory_settings", code="mode_too_high", operation_id="m-1", mode="automatic")
                await self.call(claude, "jarvis_suggest_memory", operation_id="m-2", kind="question", key="k", value="quagga?")
                await self.call(claude, "jarvis_memory_settings", operation_id="m-3", mode="temporary")
                found = await self.call(chatgpt, "jarvis_list_memory")
                self.assertEqual((found["items"], found["mode"]), ([], "temporary"))
                self.assertIn("temporary", found["note"])
        asyncio.run(walk())

    def test_the_view(self):
        async def walk():
            async with self.server("claude") as claude:
                tool = next(tool for tool in (await claude.list_tools()).tools if tool.name == "jarvis_graph_view")
                self.assertEqual(tool.meta["ui"]["resourceUri"], VIEW)
                page = (await claude.read_resource(VIEW)).contents[0]
                self.assertEqual((page.mime_type, page.text), ("text/html;profile=mcp-app", (ROOT / "ui_assets" / "graph_view.html").read_text(encoding="utf-8")))
                found = await claude.call_tool("jarvis_graph_view", {"ids": ["study:" + self.study]})
                self.assertIn("study:" + self.study, found.content[0].text)
                self.assertEqual(found.structured_content["contract"], "jarvis.memory/1")
                await self.call(claude, "jarvis_graph_view", code="invalid_request", ids=["study:" + self.study], text="x")
        asyncio.run(walk())

    def test_a_policy_refuses_all_of_it(self):
        async def walk():
            async with self.server("claude", JARVIS_POLICY_FILE=str(self.state / "none.json")) as claude:
                for name in READS | CHANGES:
                    self.assertTrue((await claude.call_tool(name, {})).is_error, name)
                self.assertIn("Denied", (await claude.call_tool("jarvis_graph_search", {"text": "x"})).content[0].text)
                with self.assertRaises(Exception):
                    await claude.read_resource(VIEW)
        asyncio.run(walk())

    def test_a_withdrawn_study_in_a_note_is_marked(self):
        async def walk():
            async with self.server("claude", owner="kim") as claude:
                await self.call(claude, "jarvis_suggest_memory", operation_id="n-1", kind="question", key="k", value="Why?", about=["study:" + self.bad])
                self.assertEqual((await self.call(claude, "jarvis_list_memory"))["not_in_good_standing"], ["study:" + self.bad])
        asyncio.run(walk())

    def test_a_briefing_names_the_damaged_file(self):
        for name in ("daily.sqlite3", "reflection.sqlite3"):
            with self.subTest(name=name), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as state, patch.dict(os.environ, {"JARVIS_STATE_DIR": state}):
                for key in ("JARVIS_PRINCIPAL", "JARVIS_WORKSPACE"):
                    os.environ.pop(key, None)
                path = Path(state) / name
                path.write_bytes(b"This is not a database at all. " * 100)
                with self.assertRaises(server.ToolError) as caught:
                    server.jarvis_daily("d-1")
                self.assertIn(f"No briefing: {name} in the state folder is damaged.", str(caught.exception))
                path.rename(path.with_suffix(".old"))  # As the message says.
                self.assertIn("items", server.jarvis_daily("d-1"))

    def test_the_list_of_preferences_says_when_it_holds_nothing_personal(self):
        async def walk():
            async with self.server("claude", owner="lee") as claude:
                await claude.call_tool("jarvis_remember", dict(operation_id="p-1", kind="preference", key="market", value="ZEBRA futures"))
                found = (await claude.call_tool("jarvis_list_preferences", {})).structured_content
                self.assertEqual(([one["value"] for one in found["preferences"]], "personal_memory" in found), (["ZEBRA futures"], False))
                await self.call(claude, "jarvis_memory_settings", operation_id="p-2", mode="temporary")
                found = (await claude.call_tool("jarvis_list_preferences", {})).structured_content
                self.assertNotIn("ZEBRA", json.dumps(found))
                self.assertEqual((found["preferences"], found["binding"]["owner"]), ([], "lee"))
                self.assertIn("emporary", found["personal_memory"])
        asyncio.run(walk())


class ArchivedCode(Case):
    """An archived method that leaves a file when it runs. All its hashes fit, and another version is installed."""

    def test_no_memory_tool_runs_it(self):
        _, training = self.trained()
        marker = self.root / "marker"
        self.plant(training, marker)
        real = profiles.implementation
        name, changed = "study:" + training, {"operation_id": "1", "start": "study:" + training, "end": "dataset:one", "relation": "related_to", "said_by": "person"}

        async def walk():
            async with Client(server.mcp) as client:
                async def call(tool, **arguments):
                    found = await client.call_tool(tool, arguments)
                    self.assertFalse(found.is_error, found.content)
                    return found.structured_content
                link = (await call("jarvis_link_records", **changed))["item"]
                question = (await call("jarvis_suggest_memory", operation_id="2", kind="question", key="k", value="Why?", about=[name]))["item"]
                given = {"jarvis_graph_search": {"limit": 200}, "jarvis_graph_expand": {"ids": [name], "depth": 3}, "jarvis_graph_explain": {"id": name}, "jarvis_graph_connect": {"start": name, "end": "dataset:one"},
                         "jarvis_research_gaps": {}, "jarvis_graph_view": {"ids": [name]}, "jarvis_list_memory": {}, "jarvis_memory_settings": {}, "jarvis_link_records": changed,
                         "jarvis_suggest_memory": {"operation_id": "3", "kind": "question", "key": "k", "value": "How?", "about": [name]},
                         "jarvis_decide_memory": {"operation_id": "4", "item_id": question["item_id"], "version": question["version"], "decision": "confirm"},
                         "jarvis_correct_memory": {"operation_id": "5", "item_id": link["item_id"], "version": link["version"], "value": "Because."}}
                self.assertEqual({*given, "jarvis_forget_memory"}, READS | CHANGES)
                for tool, arguments in given.items():
                    answer = await call(tool, **arguments)
                    self.assertIsNone(answer["error"], tool)
                    self.assertFalse(marker.exists(), tool)
                await call("jarvis_forget_memory", operation_id="6", item_id=link["item_id"], version=answer["item"]["version"])
                for action, arguments in (("search", {}), ("expand", {"ids": [name]}), ("explain", {"id": name}), ("connect", {"start": name, "end": "dataset:one"}), ("gaps", {}), ("view", {}), ("items", {}), ("layout", {})):
                    self.assertIsNone(server.knowledge.command([action], json.dumps(arguments).encode())["error"], action)
                self.assertFalse(marker.exists(), "archived code ran")
                # The control: the full check runs the planted code.
                await client.call_tool("jarvis_recall", {"run_id": training})
                self.assertTrue(marker.exists(), "the planted code cannot run, so this test proves nothing")
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)}), patch.object(profiles, "implementation", lambda *given: {**(real(*given) or {}), "implementation_sha256": "0" * 64}), \
                patch.object(outcomes, "_installed_recipe", return_value=None):
            asyncio.run(walk())

    def plant(self, training, marker):
        plant = f"\nopen({str(marker)!r}, 'w').close()\n".encode()
        manifest = json.loads(query(self.state, "SELECT body FROM method_archive_links JOIN method_archive ON sha256=closure_sha256 WHERE run_id=?", training)[0][0])
        body = query(self.state, "SELECT body FROM method_archive WHERE sha256=?", manifest["files"]["kit/study.py"])[0][0] + plant
        manifest["files"]["kit/study.py"] = sha256(body).hexdigest()
        forged = encode(manifest).encode()
        rewrite(self.state, ("INSERT OR IGNORE INTO method_archive VALUES (?,'source',?)", (sha256(body).hexdigest(), body)), ("INSERT INTO method_archive VALUES (?,'manifest',?)", (sha256(forged).hexdigest(), forged)),
                ("UPDATE method_archive_links SET closure_sha256=? WHERE run_id=?", (sha256(forged).hexdigest(), training)))
        records = Records(self.state / "journal.sqlite3")
        status, sources = outcomes._sources(records, records.get(training))
        records.db.close()
        self.assertEqual(status, "verified")
        rewrite(self.state, ("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (sources, training)))


if __name__ == "__main__":
    unittest.main()

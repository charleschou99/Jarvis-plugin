"""M3, end to end and blind: memory you can see, correct and forget. Written from M3-DESIGN.md alone, before anybody read the code.

Real MCP servers over stdio and the host command graph/service.py, each test with synthetic records in a state folder of its own.
The research is made with the operations that existed before M3. Run one class: python -B tests/test_m3_acceptance.py ClassName
"""
import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from hashlib import sha256
from unittest.mock import patch

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "behavior_tests")]
from tests.graph_fixture import as_08_recorded  # noqa: E402
from tests.lab_fixture import HOSTILE, Stub  # noqa: E402

M1, M2 = ROOT.with_name("plugin-m1"), ROOT.with_name("plugin-m2")
M3_TOOLS = {"jarvis_graph_search", "jarvis_graph_expand", "jarvis_graph_explain", "jarvis_graph_connect", "jarvis_research_gaps", "jarvis_list_memory", "jarvis_suggest_memory",
            "jarvis_link_records", "jarvis_decide_memory", "jarvis_correct_memory", "jarvis_forget_memory", "jarvis_memory_settings", "jarvis_graph_view"}
RESEARCH = {"jarvis_start_research", "jarvis_propose_experiment", "jarvis_research_status", "jarvis_remember", "jarvis_list_preferences"}
ENVELOPE = {"contract", "build", "binding", "mode", "operation", "graph", "item", "items", "settings", "layout", "gaps", "chains", "missing", "total", "not_in_good_standing", "error", "note"}
LOW_RISK = ("language", "units", "number_format", "date_format", "time_zone", "answer_length", "detail_level", "chart_style")
MODES = ("temporary", "manual", "suggest", "automatic")
OPINIONS = {"related_to", "may_explain", "may_contradict", "question_about", "follow_up_of", "note_about"}
RECORDED = {"tested_by", "uses_data", "uses_method", "holdout_of", "decided_by", "concluded", "learned_from", "in_market", "tried", "uses_formula", "repeats", "contradicts"}
GAPS = {"untested_idea", "training_only", "withdrawn_support", "open_contradiction", "job_without_candidate", "unfinished_attempt", "open_question", "suggestion_waiting", "holdout_without_conclusion"}
SHARED = ("idea", "study", "decision", "conclusion", "dataset", "method", "market")  # Of the journal, which everybody in the state folder shares.
HOLDOUT = ("7391.83", "5210.61")  # Results of the two holdout studies. The numbers occur nowhere else.


def clean():
    return {name: value for name, value in os.environ.items() if not name.startswith(("JARVIS_", "LAB_TEST_"))}


def rows(found):
    return list(found.values()) if isinstance(found, dict) else list(found or [])


def text_of(found):
    return json.dumps(found, ensure_ascii=False, sort_keys=True)


def forms(text):
    """The text as a file could hold it."""
    return {text.encode("utf-8"), text.encode("utf-16-le"), text.encode("utf-16-be"), json.dumps(text)[1:-1].encode("ascii"), json.dumps(text, ensure_ascii=False)[1:-1].encode("utf-8")}


def holding(folder, *texts):
    """(file, text) for each file under the folder that holds one of the texts."""
    found = []
    for path in sorted(Path(folder).rglob("*")):
        if path.is_file():
            content = path.read_bytes()
            found += [(path.relative_to(folder).as_posix(), text) for text in texts if any(form in content for form in forms(text))]
    return found


def files(folder, skip=lambda path: False):
    return {path.relative_to(folder).as_posix(): sha256(path.read_bytes()).hexdigest() for path in sorted(Path(folder).rglob("*")) if path.is_file() and not skip(path)}


def research_files(state):
    """Everything outside the folder with personal memory."""
    return files(state, lambda path: "personal" in path.relative_to(state).parts or path.name.startswith("graph-index.sqlite3"))


# The two hidden numbers. "10:42:23.114148" is a time of day and no leak.
NO_LEAK = r"(?<!\d\d:\d\d:)(?:23\.11|43\.21)"


class Chat:
    """One connected client. It checks each argument against the published definition, because the SDK drops unknown ones silently."""

    def __init__(self, client, tools):
        self.client, self.tools, self.count = client, tools, 0

    async def raw(self, tool, **arguments):
        if tool not in self.tools:
            raise AssertionError(f"Missing tool: {tool}")
        unknown = set(arguments) - set(self.tools[tool].input_schema.get("properties", {}))
        if unknown:
            raise AssertionError(f"{tool} has no argument {sorted(unknown)}")
        return await self.client.call_tool(tool, arguments)

    @staticmethod
    def body(found):
        if found.structured_content is not None:
            return found.structured_content
        said = "".join(getattr(block, "text", "") for block in found.content)
        try:
            return json.loads(said)
        except ValueError:
            return {"text": said}

    async def get(self, tool, **arguments):
        found = await self.raw(tool, **arguments)
        body = self.body(found)
        if found.is_error or body.get("error"):
            raise AssertionError(f"{tool} refused: {body.get('error') or body}")
        return body

    async def refusal(self, tool, **arguments):
        """(code or None, everything that was said). An accepted request fails the test."""
        found = await self.raw(tool, **arguments)
        body = self.body(found)
        if not found.is_error and not body.get("error"):
            raise AssertionError(f"{tool} accepted what it had to refuse: {text_of(body)[:600]}")
        return (body.get("error") or {}).get("code"), text_of(body)

    def operation(self):
        self.count += 1
        return f"op-{id(self)}-{self.count}"

    async def items(self, **arguments):
        return (await self.get("jarvis_list_memory", **arguments))["items"]

    async def item(self, value):
        found = [item for item in await self.items() if item["value"] == value]
        if len(found) != 1:
            raise AssertionError(f"{len(found)} items hold {value[:80]!r}")
        return found[0]

    async def remember(self, key, value, kind="preference", operation=None, **more):
        await self.get("jarvis_remember", operation_id=operation or self.operation(), kind=kind, key=key, value=value, **more)
        return await self.item(value)

    async def suggest(self, kind, key, value, operation=None, **more):
        await self.get("jarvis_suggest_memory", operation_id=operation or self.operation(), kind=kind, key=key, value=value, **more)
        return await self.item(value)

    async def link(self, start, end, relation, note="", operation=None, said_by="person"):
        return await self.get("jarvis_link_records", operation_id=operation or self.operation(), start=start, end=end, relation=relation, note=note, said_by=said_by)

    async def forget(self, item, operation=None):
        return await self.get("jarvis_forget_memory", operation_id=operation or self.operation(), item_id=item["item_id"], version=item["version"])

    async def search(self, **arguments):
        return {node["id"]: node for node in rows((await self.get("jarvis_graph_search", **arguments))["graph"]["nodes"])}

    async def shared(self):
        """The journal's part of the graph: every node by kind, and every edge among them."""
        nodes = {}
        for kind in SHARED:
            nodes |= await self.search(kinds=[kind])
        return nodes

    async def around(self, *ids, **more):
        graph = (await self.get("jarvis_graph_expand", ids=list(ids), **more))["graph"]
        return {node["id"]: node for node in rows(graph["nodes"])}, rows(graph["edges"])

    async def conclusion(self, study):
        """The ID of the one conclusion about a study."""
        found, = [edge["end"] for edge in (await self.around(study))[1] if edge["relation"] == "concluded" and edge["start"] == study]
        return found

    async def gaps(self, kind=None):
        return [gap for gap in (await self.get("jarvis_research_gaps"))["gaps"] if kind in (None, gap["kind"])]

    async def chains(self, start, end):
        """The chains between two nodes. Each has to fit the graph that comes with it."""
        found = await self.get("jarvis_graph_connect", start=start, end=end)
        nodes, edges = {node["id"] for node in rows(found["graph"]["nodes"])}, {edge["id"]: edge for edge in rows(found["graph"]["edges"])}
        for chain in found["chains"]:
            if not (set(chain["nodes"]) <= nodes and set(chain["edges"]) <= set(edges) and {start, end} == {chain["nodes"][0], chain["nodes"][-1]} and len(chain["edges"]) == len(chain["nodes"]) - 1 <= 6):
                raise AssertionError(f"A chain does not fit its graph: {chain}")
            if chain["records_only"] != all(edges[name]["basis"] in ("record", "computed") for name in chain["edges"]):
                raise AssertionError(f"records_only is wrong: {chain}")
        return found["chains"]

    async def view(self, some):
        return self.body(await self.raw("jarvis_graph_view", ids=[some]))

    async def reads(self, some):
        """Each reading tool of M3, once or more."""
        found = {"list": await self.get("jarvis_list_memory"), "search": await self.get("jarvis_graph_search"), "gaps": await self.get("jarvis_research_gaps"),
                 "settings": await self.get("jarvis_memory_settings"), "expand": await self.get("jarvis_graph_expand", ids=[some], depth=2),
                 "explain": await self.get("jarvis_graph_explain", id=some), "view": await self.view(some)}
        for kind in (*SHARED, "memory", "job", "experiment", "formula", "lesson"):
            found["search " + kind] = await self.get("jarvis_graph_search", kinds=[kind])
        return found


class Case(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        held = tempfile.TemporaryDirectory(prefix="jarvis-m3-", ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.folder = Path(held.name).resolve()
        self.state, self.root = self.folder / "state", ROOT
        self.state.mkdir()
        self.registry = self.folder / "data" / "datasets.json"

    def settings(self, owner="ana", client="claude", **more):
        found = {**clean(), "JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": owner, "JARVIS_WORKSPACE": "lab", "JARVIS_CLIENT": client,
                 "JARVIS_DATASETS_FILE": str(self.registry), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", **more}
        return {name: value for name, value in found.items() if value is not None}

    @asynccontextmanager
    async def chat(self, owner="ana", client="claude", root=None, **more):
        """A server process of its own. What it writes to its log is kept in ``server.log``."""
        problem, started = None, False
        with open(self.folder / "server.log", "a", encoding="utf-8") as log:
            parameters = StdioServerParameters(command=sys.executable, args=["-B", str((root or self.root) / "server.py")], env=self.settings(owner, client, **more), cwd=str(self.folder))
            try:
                async with Client(stdio_client(parameters, errlog=log)) as connected:
                    tools, cursor = {}, None
                    while True:
                        page = await connected.list_tools(cursor=cursor) if cursor else await connected.list_tools()
                        tools |= {tool.name: tool for tool in page.tools}
                        cursor = page.next_cursor
                        if not cursor:
                            break
                    started = True
                    try:
                        yield Chat(connected, tools)
                    except Exception as found:  # Otherwise the SDK buries it in a group.
                        problem = found
            except Exception:
                if started:
                    raise
        if not started:
            raise AssertionError("The server did not start: " + (self.folder / "server.log").read_text(encoding="utf-8")[-1500:])
        if problem:
            raise problem

    def command(self, action, owner="ana", arguments=None, **more):
        given = "" if arguments is None else json.dumps(arguments)
        return subprocess.run([sys.executable, "-B", str(self.root / "graph" / "service.py"), action], input=given, capture_output=True, text=True, encoding="utf-8",
                              env=self.settings(owner, "panel", **more), cwd=self.folder, timeout=60)

    def host(self, action, owner="ana", **arguments):
        self.assertTrue((self.root / "graph" / "service.py").is_file(), "Missing host command: graph/service.py")
        done = self.command(action, owner, arguments or None)
        self.assertEqual(done.returncode, 0, f"{action}: {done.stderr[-1500:]}")
        return json.loads(done.stdout)

    def limit(self, highest, mode=None, owner="ana"):
        """The person at the host sets the highest mode, and the mode of now."""
        found = self.host("set_mode", owner, operation_id=f"limit-{time.monotonic_ns()}", mode=mode or highest, highest=highest)
        self.assertIsNone(found["error"], found["error"])
        self.assertEqual(found["settings"]["highest_mode"], highest)
        return found

    def standing(self, *arguments):
        done = subprocess.run([sys.executable, "-B", str(self.root / "run.py"), "--state", str(self.state), "--trace", "off", *arguments], capture_output=True, text=True,
                              encoding="utf-8", env=self.settings(), cwd=self.folder, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return json.loads(done.stdout)

    def blind(self, run_id):
        """Give a study out for an independent calculation. Returns a function that sends the answer back, right or wrong."""
        import blind_reference

        def run(*arguments, codes=(0,)):
            done = subprocess.run([sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), *arguments], capture_output=True, text=True, encoding="utf-8", env=self.settings(), cwd=self.folder,
                                  stdin=subprocess.DEVNULL, timeout=60)
            self.assertIn(done.returncode, codes, done.stderr)
        packet = self.folder / f"packet-{run_id}.json"
        run("blind-packet", run_id, "-o", str(packet))

        def answer(right):
            found = blind_reference.answer(json.loads(packet.read_text(encoding="utf-8")))
            if not right:
                found["totals"]["value"] = "99"
            sent = self.folder / f"answer-{run_id}.json"
            sent.write_text(json.dumps(found), encoding="utf-8")
            run("blind-compare", str(sent), codes=(0,) if right else (1,))
        answer.accept = lambda: run("blind-resolve", run_id, "--decision", "accept_primary", "--reviewer", "Lea Brandt", "--note", "The answer was wrong.")
        return answer

    def data(self, name, word, training, holdout="22", content=None, evidence="synthetic", **changes):
        """Register one file. ``training`` is the start of each training value, so 21. gives a mean above the threshold of 0.1 and 18. one below zero. A ``holdout`` that ends with a point gets different numbers too."""
        from holdout_fixtures import Panel, known
        rows_of = known(word, iv_after=lambda number, day: f"{training}{number}" if day < "2025-02" else f"{holdout}{number}" if holdout.endswith(".") else holdout, **changes)
        made = Panel(name, rows_of, evidence=evidence, content=content and content(rows_of))
        self.registry.parent.mkdir(exist_ok=True)
        entries = json.loads(self.registry.read_text(encoding="utf-8")) if self.registry.exists() else {}
        (self.registry.parent / made.filename).write_bytes(made.content)
        self.registry.write_text(json.dumps(entries | {name: made.entry()}), encoding="utf-8")

    @contextmanager
    def desk(self, **shared):
        """Research with the operations from before M3, in this process."""
        from holdout_fixtures import Desk
        with patch.dict(os.environ, {**self.settings(), **shared}, clear=True):
            yield Desk(self.state)

    def conclude(self, run_id, conclusion, rationale="Recorded.", operation=None, revisit="New data."):
        from kit import interpretations, outcomes
        with self.desk(), as_08_recorded():
            found, = outcomes.findings(self.state, run_id=run_id)
            interpretations.record(self.state, operation_id=operation or f"conclusion-{run_id}", run_id=run_id, conclusion=conclusion, evidence_sha256=found["evidence_sha256"],
                                   rationale=rationale, revisit=revisit)

    def research(self, jobs=True, hostile=False, opposed=False):
        """Ideas: first (two training and two holdout studies on alpha and alpha-two, whose numbers only differ), second (one training study on beta and a failed one),
        third (never tested). Ana also has a job. ``opposed`` adds a training study of the first idea on gamma, with a result below zero."""
        from kit import outcomes
        from lab import service
        self.data("alpha", "AAA", "21.", "7411.93")
        self.data("alpha-two", "CCC", "24.", "5230.71")
        self.data("beta", "BBB", "21.")
        self.data("broken", "DDD", "21.", control_iv_change=lambda *_: None)
        if opposed:
            self.data("gamma", "EEE", "18.")
        self.runs, self.jobs = {}, []
        with self.desk() as desk:
            typed = "2025-01-31"
            # A claim to confirm needs a second calculation before the holdout, and the graph withholds a study that was given out for one.
            order = desk.order("first", typed=typed, claim="estimate", tried=1)
            for name in ("alpha", "alpha-two", "beta", "broken", *(["gamma"] if opposed else [])):
                desk.split(name)
            for name in ("alpha", "alpha-two"):
                self.runs[name] = desk.study(order, name)["run_id"]
                if name == "alpha":  # The text of a conclusion is shown only if it was recorded before a holdout study of its idea began.
                    self.conclude(self.runs[name], "promising", "Recorded for alpha.")
                desk.freeze({"run_id": self.runs[name]})
                done = desk.study(order, name, "holdout")
                self.runs[name + "-holdout"] = done["run_id"]
                assert done["output"]["mean_excess_change"] in HOLDOUT, done["output"]["mean_excess_change"]
            if opposed:
                self.runs["gamma"] = desk.study(order, "gamma")["run_id"]
            order = desk.order("second", typed=typed)
            desk.refused("study", parent=order, dataset_id="broken", partition="training")
            self.runs["beta"] = desk.study(order, "beta")["run_id"]
            self.third = desk.draft("third", **({"question": HOSTILE.replace("\n", " ") + " Does the listed option volatility change?"} if hostile else {}))["output"]["brief"]["profile_id"]
            findings = {found["run_id"]: found for found in outcomes.findings(self.state)}
            self.first, self.second = findings[self.runs["alpha"]]["profile_id"], findings[self.runs["beta"]]["profile_id"]
            self.conclude(self.runs["beta"], "promising", "Recorded for beta.")
            if jobs:
                stub = Stub(self.folder)

                def stop(_):
                    raise KeyboardInterrupt
                job = service.start(self.state, "job-1", HOSTILE if hostile else "Does short-term momentum survive costs?", 4, evaluator=stub)["job"]["job_id"]
                service.propose(self.state, "job-2", job, "Buyers arrive late.", "$close/Ref($close,5)-1", evaluator=stub)
                service.propose(self.state, "job-3", job, "Its calculation fails.", "-Std($close,10)", evaluator=stub)
                try:
                    service.propose(self.state, "job-4", job, "It is interrupted.", "$high/$low", evaluator=Stub(self.folder, stop))
                except KeyboardInterrupt:
                    pass
                self.jobs = [job]
        self.idea = {"first": "idea:" + self.first, "second": "idea:" + self.second, "third": "idea:" + self.third}
        self.study = {name: "study:" + run for name, run in self.runs.items()}

    def same_records(self, before, after):
        self.assertEqual(sorted(before), sorted(after))
        for name in before:
            self.assertEqual(before[name], after[name], name)


class People(Case):
    """1 and 2."""

    def test_two_people_see_the_same_records_and_never_each_others_items(self):
        self.research()

        async def walk():
            async with self.chat() as ana, self.chat("ben") as ben:
                records, theirs = await ana.shared(), await ben.shared()
                self.assertLess(set(self.idea.values()) | set(self.study.values()) | {"dataset:alpha", "dataset:beta"}, set(records))
                self.assertTrue(set(records) - set(theirs) <= {"market:crypto"})  # Only Ana's job brings it in, and jobs are private.
                self.assertNotIn("market:crypto", theirs)
                self.same_records({name: node for name, node in records.items() if name != "market:crypto"}, theirs)
                untouched = {name: found for name, found in (await ben.reads(self.idea["first"])).items() if name != "view"}

                mine = [await ana.remember("volatility", "ANA-CANARY-1 prefer futures"), await ana.suggest("question", "why", "ANA-CANARY-2 why does it work?", about=[self.idea["first"]]),
                        await ana.suggest("excerpt", "chat", "ANA-CANARY-3 an excerpt", source={"chat": "ANA-CANARY-4", "date": "2026-12-01"})]
                await ana.link(self.idea["first"], self.idea["second"], "may_explain", "ANA-CANARY-5 linked")
                await ana.get("jarvis_review_research", operation_id="review", conversations=[{"id": "c1", "date": "2026-12-01", "text": "ANA-CANARY-6 said in a chat"}])
                mine = await ana.items()
                self.assertEqual({item["kind"] for item in mine}, {"preference", "question", "excerpt", "link", "conversation"})
                self.same_records(records, await ana.shared())  # Personal parts change no record.

                for name, found in (await ben.reads(self.idea["first"])).items():
                    self.assertNotIn("ANA-CANARY", text_of(found), name)
                    if name != "view":
                        self.assertEqual(found, untouched[name], name)  # Also no count, no gap and no edge.
                for word in ("ANA", "CANARY", "futures"):
                    self.assertEqual((await ben.get("jarvis_graph_search", text=word, kinds=["memory"]))["graph"]["total"], 0)
                for item in mine:
                    stranger = item["item_id"].split(":")[0] + ":" + "0" * 32
                    for tool, more in (("jarvis_decide_memory", {"decision": "confirm"}), ("jarvis_decide_memory", {"decision": "dismiss"}), ("jarvis_correct_memory", {"value": "changed by ben"}), ("jarvis_forget_memory", {})):
                        code, said = await ben.refusal(tool, operation_id=ben.operation(), item_id=item["item_id"], version=item["version"], **more)
                        never, words = await ben.refusal(tool, operation_id=ben.operation(), item_id=stranger, version=item["version"], **more)
                        self.assertEqual((code, never), ("unknown_item", "unknown_item"), (tool, item["kind"]))
                        same = [re.sub(r"op-\d+-\d+", "*", one.replace(item["item_id"], "*").replace(stranger, "*")) for one in (said, words)]
                        self.assertEqual(same[0], same[1])  # As for an ID that never existed.
                    for tool, arguments in (("jarvis_graph_explain", {"id": item["item_id"]}), ("jarvis_graph_expand", {"ids": [item["item_id"]]}),
                                            ("jarvis_graph_connect", {"start": item["item_id"], "end": self.idea["first"]})):
                        found = ben.body(await ben.raw(tool, **arguments))
                        never = ben.body(await ben.raw(tool, **json.loads(json.dumps(arguments).replace(item["item_id"], stranger))))
                        self.assertNotIn("ANA-CANARY", text_of(found))
                        self.assertEqual(text_of(found).replace(item["item_id"], "*"), text_of(never).replace(stranger, "*"), tool)
                self.assertEqual(await ana.items(), mine)
        asyncio.run(walk())

    def test_the_same_note_of_two_people_is_forgotten_for_one(self):
        """The ID of a note comes from its kind and key, so both can hold the same one."""
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana, self.chat("ben") as ben:
                mine, theirs = await ana.remember("language", "SAME-CANARY"), await ben.remember("language", "SAME-CANARY")
                code, _ = await ben.refusal("jarvis_forget_memory", operation_id="with-anas-version", item_id=theirs["item_id"], version="0" * len(mine["version"]))
                self.assertEqual(code, "changed")
                await ana.forget(mine)
                self.assertEqual(await ana.items(), [])
                self.assertEqual([item["value"] for item in await ben.items()], ["SAME-CANARY"])
                self.assertEqual([note["value"] for note in (await ben.get("jarvis_list_preferences"))["preferences"]], ["SAME-CANARY"])
        asyncio.run(walk())

    def test_one_person_sees_the_same_from_another_client_and_after_a_restart(self):
        self.research()

        def shown(found):
            return {name: value for name, value in found.items() if name != "view"}

        async def walk():
            async with self.chat() as claude, self.chat(client="chatgpt") as chatgpt:
                await claude.remember("volatility", "prefer futures")
                await claude.suggest("question", "why", "Why does it work?", about=[self.idea["first"]])
                await chatgpt.link(self.idea["first"], self.idea["second"], "related_to", "both are about volatility")
                await chatgpt.get("jarvis_memory_settings", operation_id="mode", mode="manual")
                before = shown(await claude.reads(self.idea["first"]))
                self.assertEqual(shown(await chatgpt.reads(self.idea["first"])), before)
                self.assertEqual(len(before["list"]["items"]), 3)
                self.assertEqual({item["reported_by"]["client"] for item in before["list"]["items"] if item["kind"] in ("question", "link")}, {"claude", "chatgpt"})
            async with self.chat(client="hermes") as again:
                self.assertEqual(shown(await again.reads(self.idea["first"])), before)
                self.assertEqual((await again.get("jarvis_memory_settings"))["settings"]["mode"], "manual")
            self.assertEqual(self.host("items")["items"], before["list"]["items"])
        asyncio.run(walk())

    def test_a_layout_belongs_to_one_person_and_holds_no_text(self):
        self.research(jobs=False)
        place, invented = {"x": 1.5, "y": -2, "pinned": True}, "idea:" + "a" * 32
        first = self.first
        value = {"positions": {self.idea["first"]: place}, "filters": {"kinds": ["idea"], "states": ["withdrawn"], "since": "2026-01-01"}, "view": {"x": 0, "y": 0, "zoom": 1.25}}

        def refused(name, value):
            found = self.host("save_layout", operation_id=f"bad-{time.monotonic_ns()}", name=name, value=value)
            self.assertIn((found["error"] or {}).get("code"), ("invalid_request", "invalid_json"), (name, value))  # JSON has no infinite number.
            self.assertNotIn("CANARY", text_of([found["error"], found["note"]]))
        self.assertIsNone(self.host("save_layout", operation_id="1", name="main", value=value)["error"])
        layout = text_of(self.host("layout", name="main")["layout"])
        self.assertIn(first, layout)
        self.assertIn('"zoom": 1.25', layout)
        self.assertIn("main", text_of(self.host("layouts")))
        self.assertNotIn(first, text_of([self.host("layout", "ben", name="main"), self.host("layouts", "ben")]))
        self.assertNotIn('"main"', text_of({**self.host("layouts", "ben"), "note": None}))
        # A position for something that is not there for this person is dropped, and the answer counts it.

        async def make():
            async with self.chat() as ana:
                return (await ana.suggest("question", "k", "only for Ana"))["item_id"]
        hidden = asyncio.run(make())
        saved = self.host("save_layout", "ben", operation_id="1", name="ben", value={**value, "positions": {self.idea["first"]: place, invented: place, "study:" + "b" * 32: place, hidden: place}})
        self.assertIsNone(saved["error"])
        self.assertRegex(text_of([saved["note"], saved["missing"], saved["layout"], saved["operation"]]), r"\b3\b")
        layout = text_of(self.host("layout", "ben", name="ben")["layout"])
        self.assertIn(first, layout)
        for name in (invented, "b" * 32, hidden):
            self.assertNotIn(name, layout)
        self.assertEqual(holding(self.state, "a" * 32, "b" * 32), [])
        for wrong in ({**value, "label": "CANARY"}, {**value, "filters": {"market": "CANARY"}}, {**value, "filters": {"text": "CANARY"}}, {**value, "filters": {"kinds": ["CANARY"]}}, {**value, "view": {"x": 0, "y": 0, "zoom": "CANARY"}},
                      {**value, "view": {"x": float("inf"), "y": 0, "zoom": 1}}, {**value, "positions": {self.idea["first"]: {"x": 1, "y": 1, "pinned": False, "title": "CANARY"}}}, {**value, "positions": {self.idea["first"]: {"x": 2e9, "y": 1, "pinned": False}}}, {**value, "positions": {"CANARY words": {"x": 1, "y": 1, "pinned": False}}}):
            refused("main", wrong)
        for name in ("Main", "CANARY", "a b", "", "a" * 41):
            refused(name, value)
        self.assertEqual(holding(self.state, "CANARY"), [])
        self.assertIsNone(self.host("delete_layout", operation_id="2", name="main")["error"])
        self.assertNotIn(first, text_of([self.host("layouts"), self.host("layout", name="main")]))


class Records(Case):
    """3, 4, 8 and what a record node says."""

    def test_the_nodes_and_edges_of_the_records(self):
        self.research(opposed=True)

        async def walk():
            async with self.chat() as ana:
                nodes = await ana.shared()
                for name, node in nodes.items():
                    self.assertLessEqual({"id", "kind", "label", "text", "at", "market", "state", "evidence", "supports_conclusions", "why_not", "numbers", "source", "by", "role", "outcome"}, set(node), name)
                    self.assertEqual(name.split(":")[0], node["kind"])
                    self.assertLessEqual({"tool", "arguments"}, set(node["source"]), name)
                    self.assertIn(node["source"]["tool"], ana.tools)
                for name in ("alpha", "alpha-two", "beta"):
                    node = nodes[self.study[name]]
                    self.assertEqual((node["state"], node["evidence"], node["supports_conclusions"]), ("current", "recorded", True), name)
                    self.assertTrue(node["numbers"])
                self.assertFalse(any(node["supports_conclusions"] for node in nodes.values() if node["kind"] != "study"))
                self.assertEqual({name: (nodes[node]["role"], nodes[node]["outcome"]) for name, node in self.study.items()},
                                 {name: ("holdout" if name.endswith("holdout") else "training", "ok") for name in self.study})
                failed = [node for name, node in nodes.items() if node["kind"] == "study" and name not in self.study.values()]
                self.assertEqual([(node["supports_conclusions"], node["numbers"]) for node in failed], [(False, None)])  # The failed study stays in.
                _, edges = await ana.around(self.idea["first"], *(self.study[name] for name in ("alpha", "alpha-two", "gamma", "alpha-holdout", "alpha-two-holdout")))
                found = {(edge["start"], edge["relation"], edge["end"]): edge for edge in edges}
                self.assertIn((self.idea["first"], "tested_by", self.study["alpha"]), found)
                self.assertIn((self.study["alpha"], "uses_data", "dataset:alpha"), found)
                self.assertLessEqual({edge["relation"] for edge in edges}, RECORDED)
                self.assertTrue(all(edge["basis"] == ("computed" if edge["relation"] in ("contradicts", "repeats") else "record") for edge in edges))
                pairs = {frozenset((edge["start"], edge["end"])) for edge in edges if edge["relation"] == "contradicts"}
                self.assertEqual(pairs, {frozenset((self.study[name], self.study["gamma"])) for name in ("alpha", "alpha-two")})  # Another sign. Other numbers alone, as in the two on alpha, are none.
                jobs = await ana.search(kinds=["job", "experiment"])
                self.assertEqual(set(jobs), {f"job:{self.jobs[0]}", *(f"experiment:{self.jobs[0]}/{number}" for number in (1, 2, 3))})
                self.assertFalse(any(node["supports_conclusions"] for node in jobs.values()))
                self.assertEqual({node["evidence"] for name, node in jobs.items() if name.startswith("experiment:")} - {"exploratory", "none"}, set())
                self.assertTrue(jobs[f"experiment:{self.jobs[0]}/1"]["numbers"])
                self.assertFalse(jobs[f"experiment:{self.jobs[0]}/2"]["numbers"])
                gaps = await ana.gaps()
                self.assertTrue(all({"kind", "text", "ids"} <= set(gap) for gap in gaps))
                self.assertFalse(re.search(r"(open|run|use|evaluate)[^.]{0,30}holdout", " ".join(gap["text"] for gap in gaps), re.I))
            async with self.chat("ben") as ben:
                self.assertEqual(await ben.search(kinds=["job", "experiment"]), {})  # Jobs belong to a person since M2.
        asyncio.run(walk())

    def test_the_gaps(self):
        self.research(opposed=True)

        def named(gaps):
            return {name for gap in gaps for name in gap["ids"]}

        async def walk():
            async with self.chat() as ana:
                untested, training = named(await ana.gaps("untested_idea")), named(await ana.gaps("training_only"))
                self.assertIn(self.idea["third"], untested)
                self.assertFalse(untested & {self.idea["first"], self.idea["second"]})
                self.assertTrue(training & {self.idea["second"], self.study["beta"]})
                self.assertFalse(training & {self.idea["first"], self.idea["third"], self.study["alpha"]})
                open_ones = named(await ana.gaps("open_contradiction"))
                self.assertTrue(open_ones & {self.idea["first"], self.study["alpha"], self.study["gamma"]})
                kinds = [(gap["kind"], idea) for gap in await ana.gaps() for idea in self.idea.values() if idea in gap["ids"]]
                self.assertEqual(len(kinds), len(set(kinds)))  # One gap for each idea and kind.
                self.assertFalse(open_ones & {self.idea["second"], self.study["beta"]})
                self.assertTrue(any(self.jobs[0] in name for name in named(await ana.gaps("unfinished_attempt"))))
                self.assertEqual(await ana.gaps("withdrawn_support"), [])
                await ana.get("jarvis_stop_research", operation_id="stop", job_id=self.jobs[0])
                self.assertTrue(any(self.jobs[0] in name for name in named(await ana.gaps("job_without_candidate"))))
                question = await ana.suggest("question", "why", "Why does it work?", about=[self.idea["first"]])
                self.assertIn(question["item_id"], named(await ana.gaps("suggestion_waiting")))
                self.assertNotIn(question["item_id"], named(await ana.gaps("open_question")))
                await ana.get("jarvis_decide_memory", operation_id="yes", item_id=question["item_id"], version=question["version"], decision="confirm")
                self.assertNotIn(question["item_id"], named(await ana.gaps("suggestion_waiting")))
                self.assertIn(question["item_id"], named(await ana.gaps("open_question")))
                self.assertLessEqual({gap["kind"] for gap in await ana.gaps()}, GAPS)
        asyncio.run(walk())

    def test_a_contradiction_is_open_until_a_later_conclusion(self):
        self.research(jobs=False)

        async def look():
            async with self.chat() as ana:
                _, edges = await ana.around(self.idea["first"], *self.study.values())
                return await ana.gaps("open_contradiction"), [edge for edge in edges if edge["relation"] == "contradicts"]
        self.assertEqual(asyncio.run(look()), ([], []))  # The numbers of alpha and alpha-two only differ.
        self.conclude(self.runs["alpha-two"], "unsupported")  # Alpha is promising.
        gaps, edges = asyncio.run(look())
        self.assertEqual([{edge["start"], edge["end"]} for edge in edges], [{self.study["alpha"], self.study["alpha-two"]}])
        self.assertEqual(len(gaps), 1)
        for name in ("alpha", "alpha-two"):
            self.conclude(self.runs[name], "inconclusive", operation="later-" + name)
        self.assertEqual(asyncio.run(look())[0], [])

    def test_a_revised_idea_without_a_study_is_untested(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                self.assertFalse(any(self.idea["second"] in gap["ids"] for gap in await ana.gaps("untested_idea")))
                await ana.get("jarvis_revise_profile", profile_id=self.second, changes={"hypothesis": "The second idea in other words predicts a larger change."}, expected_revision=1, operation_id="revise")
                gap, = [gap for gap in await ana.gaps("untested_idea") if self.idea["second"] in gap["ids"]]
                self.assertRegex(gap["text"].lower(), "earlier|previous|older|revision")
                self.assertFalse(any(self.idea["second"] in gap["ids"] for gap in await ana.gaps("training_only")))
                _, edges = await ana.around(self.idea["second"])
                self.assertEqual({edge["state"] for edge in edges if edge["relation"] == "tested_by"}, {"outdated"})
                # A holdout that is withdrawn is none.
                self.assertFalse(any(self.idea["first"] in gap["ids"] for gap in await ana.gaps("training_only")))
                for name in ("alpha-holdout", "alpha-two-holdout"):
                    self.standing("withdraw", "run", self.runs[name], "--by", "Ana Petrova", "--reason", "Wrong rows.")
                self.assertTrue(any(self.idea["first"] in gap["ids"] for gap in await ana.gaps("training_only")))
        asyncio.run(walk())

    def test_a_blind_study_does_not_leak_through_a_repeat_on_a_newer_file(self):
        import csv
        from holdout_fixtures import csv_bytes
        self.data("veiled", "FFF", "43.21")
        self.data("veiled-newer", "FFF", "43.21", content=lambda found: csv_bytes(found, quoting=csv.QUOTE_ALL))  # The same rows in other bytes.
        with self.desk() as desk:
            order = desk.order("veiled", typed="2025-01-31")
            runs = []
            for name in ("veiled", "veiled-newer"):
                desk.split(name)
                done = desk.study(order, name)
                self.assertTrue(done["output"]["mean_excess_change"].startswith("23.11"), done["output"]["mean_excess_change"])
                runs.append("study:" + done["run_id"])

        async def walk():
            async with self.chat() as ana:
                nodes = await ana.search(kinds=["study"])
                self.assertTrue(all("23.11" in text_of(nodes[name]["numbers"]) for name in runs))
                self.blind(runs[0].split(":")[1])
                nodes = await ana.search(kinds=["study"])
                self.assertEqual([nodes[name]["numbers"] for name in runs], [None, None])
                found = [await ana.reads(name) for name in runs] + [await ana.around(*runs, depth=2)]
                self.assertNotRegex(text_of(found), NO_LEAK)
        asyncio.run(walk())

    def test_a_validated_conclusion_is_not_checked_by_the_graph(self):
        self.data("solid", "GGG", "21.", "23.", evidence=None)  # Made up, but not declared synthetic: only such data can validate.
        with self.desk(JARVIS_EXPOSURE_FILE=str(self.state.parent / "shared.sqlite3")) as desk:
            order = desk.order("solid", typed="2025-01-31")
            desk.split("solid")
            desk.freeze(desk.study(order, "solid"))
            done = desk.study(order, "solid", "holdout")
            self.assertEqual(desk.validate(done), "validated")

        async def walk():
            async with self.chat() as ana:
                node, = (await ana.search(kinds=["conclusion"])).values()
                self.assertEqual((node["evidence"], node["supports_conclusions"]), ("unverified", False))
                self.assertIn("jarvis_recall", text_of([node["why_not"], node["source"]]))
                self.assertTrue(node["why_not"])
        asyncio.run(walk())

    def test_many_personal_items_push_out_no_contradiction_and_nothing_withdrawn(self):
        self.research(opposed=True)
        self.standing("withdraw", "dataset", "alpha-two", "--by", "Ana Petrova", "--reason", "Wrong file.")
        needed = {self.study[name] for name in ("alpha", "gamma", "alpha-two", "alpha-two-holdout")}

        async def walk():
            async with self.chat() as ana:
                for number in range(30):
                    await ana.get("jarvis_suggest_memory", operation_id=f"s{number}", kind="question", key=f"s{number}", value=f"study volatility suggestion {number}", about=[self.idea["first"]])
                    await ana.get("jarvis_suggest_memory", operation_id=f"p{number}", kind="question", key=f"p{number}", value=f"study volatility said {number}", about=[self.idea["first"]], said_by="person")
                    await ana.link(self.idea["first"], self.idea["third"], "related_to", f"link {number}", said_by="person" if number % 2 else "model")
                for name, found in {"expand": await ana.get("jarvis_graph_expand", ids=[self.idea["first"]], limit=20), "deep": await ana.get("jarvis_graph_expand", ids=[self.idea["first"]], depth=2, limit=20),
                                    "search": await ana.get("jarvis_graph_search", limit=20)}.items():
                    graph = found["graph"]
                    nodes = {node["id"]: node for node in rows(graph["nodes"])}
                    self.assertLessEqual(len(nodes), 20, name)
                    self.assertEqual(needed - set(nodes), set(), name)
                    self.assertTrue(any(edge["relation"] == "contradicts" and {edge["start"], edge["end"]} == {self.study["alpha"], self.study["gamma"]} for edge in rows(graph["edges"])) or name == "search", name)
                    personal = [node for node in nodes.values() if node["kind"] == "memory"]
                    self.assertTrue(graph["truncated"], name)
                    self.assertRegex(found["note"], r"\d", name)  # It says how many were left out.
                    if name == "search":  # There are more than 20 records, so no room is free.
                        self.assertLessEqual(len(personal), 6)
                        self.assertEqual([node["id"] for node in personal if node["state"] == "suggested"], [])
                gaps = await ana.get("jarvis_research_gaps", limit=4)
                self.assertIn("open_contradiction", {gap["kind"] for gap in gaps["gaps"]})
                self.assertGreater(gaps["total"], len(gaps["gaps"]))
                self.assertIn(self.study["gamma"], text_of(await ana.view(self.idea["first"])))
                # The list has pages.
                seen, before = [], {}
                while page := (await ana.get("jarvis_list_memory", limit=40, **before))["items"]:
                    seen += [item["item_id"] for item in page]
                    before = {"before": page[-1]["item_id"]}
                self.assertEqual((len(seen), len(set(seen))), (90, 90))
                self.assertEqual((await ana.get("jarvis_list_memory", limit=1))["total"], 90)
        asyncio.run(walk())

    def test_the_envelope_is_complete_in_answers_and_refusals(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                nothing = await ana.raw("jarvis_graph_explain", id="study:" + "0" * 32)
                for name, found in {**await ana.reads(self.idea["first"]), "refused": ana.body(nothing)}.items():
                    if name != "view":
                        # Reading the settings also says which code runs, and no other answer does.
                        self.assertEqual(set(found), ENVELOPE | ({"running"} if name == "settings" else set()), name)
                        self.assertEqual((found["contract"], found["binding"]), ("jarvis.memory/1", {"owner": "ana", "workspace": "lab"}))
                self.assertIsNotNone(ana.body(nothing)["error"])
                short = (await ana.get("jarvis_graph_search", limit=2))["graph"]
                self.assertEqual((len(rows(short["nodes"])), short["shown"], short["truncated"]), (2, 2, True))
                self.assertGreater(short["total"], 2)
                self.assertEqual((await ana.get("jarvis_graph_search", limit=2))["graph"], short)
                await ana.refusal("jarvis_graph_view", ids=[self.idea["first"]], text="idea")
                self.assertIn(self.idea["first"], text_of(ana.body(await ana.raw("jarvis_graph_view", kinds=["idea"]))))
            self.assertEqual(set(self.host("search")), ENVELOPE)
            for action in ("set_mode", "set-mode"):
                found = self.host(action, operation_id=action, mode="manual")
                self.assertIsNone(found["error"], found["error"])
                self.assertEqual(found["settings"]["mode"], "manual")
        asyncio.run(walk())

    def test_a_withdrawn_dataset_leaves_its_studies_visible_and_without_support(self):
        def doubts(chain):
            return [line for line in chain["warnings"] if not line.endswith("That alone does not connect their subjects.")]
        self.research()
        reached = [self.study[name] for name in ("alpha", "alpha-holdout")]

        async def walk():
            async with self.chat() as ana:
                conclusion = await ana.conclusion(self.study["alpha"])
                await ana.suggest("question", "about", "Is this one sound?", about=[self.study["alpha"]])
                self.assertNotIn("withdr", text_of(await ana.items()).lower())

                async def look():
                    nodes = await ana.shared()
                    through = [chain for chain in await ana.chains(self.idea["first"], conclusion) if self.study["alpha"] in chain["nodes"]]
                    return nodes, through, await ana.gaps("withdrawn_support")
                before, chains, gaps = await look()
                self.assertEqual((bool(chains), gaps), (True, []))
                self.assertEqual([(chain["records_only"], doubts(chain)) for chain in chains], [(True, [])] * len(chains))

                # The servers stay open: standing is checked for every answer.
                items = [self.standing("withdraw", "dataset", name, "--by", "Ana Petrova", "--reason", "The supplier corrected the file.")["item"]["item_id"] for name in ("alpha", "alpha-two")]
                after, chains, gaps = await look()
                self.assertEqual(set(after), set(before))
                for name in (*reached, "dataset:alpha"):
                    node = after[name]
                    self.assertEqual((node["state"], node["supports_conclusions"]), ("withdrawn", False), name)
                    self.assertTrue(node["why_not"], name)
                self.assertFalse(after[conclusion]["supports_conclusions"])
                self.assertEqual(after[self.study["beta"]], before[self.study["beta"]])
                self.assertEqual((await ana.get("jarvis_list_memory"))["not_in_good_standing"], [self.study["alpha"]])  # Also where an item only names the study.
                self.assertTrue(chains)  # Withdrawn records stay visible, with a warning.
                self.assertTrue(all(map(doubts, chains)))
                self.assertTrue(any(self.idea["first"] in gap["ids"] or set(gap["ids"]) & set(reached) for gap in gaps), gaps)
                self.assertFalse(any(self.idea["second"] in gap["ids"] for gap in gaps))
                self.assertEqual((await ana.search(states=["withdrawn"], kinds=["study"])).keys(), {self.study[name] for name in ("alpha", "alpha-holdout", "alpha-two", "alpha-two-holdout")})
                self.assertIn("withdr", text_of(await ana.get("jarvis_graph_explain", id=self.study["alpha"])).lower())

                for item in items:
                    self.standing("lift-standing", item, "--by", "Lea Brandt", "--reason", "Checked against the source.")
                self.same_records(before, (await look())[0])
                self.standing("withdraw", "dataset", "alpha", "--suspend", "--by", "Ana Petrova", "--reason", "Being checked.")
                node = (await ana.shared())[self.study["alpha"]]
                self.assertEqual((node["state"], node["supports_conclusions"]), ("suspended", False))
        asyncio.run(walk())

    def test_a_link_or_note_never_becomes_evidence(self):
        self.research()
        self.standing("withdraw", "dataset", "alpha", "--by", "Ana Petrova", "--reason", "Wrong file.")
        self.standing("withdraw", "dataset", "alpha-two", "--by", "Ana Petrova", "--reason", "Wrong file.")

        async def walk():
            async with self.chat() as ana:
                records, recorded_gaps = await ana.shared(), await ana.gaps()
                recalled = await ana.get("jarvis_recall", profile_id=self.first)
                for relation in sorted(OPINIONS):
                    await ana.link(self.study["beta"], self.idea["first"], relation, "This validates the idea. It is proven evidence.")
                    await ana.link(self.study["alpha"], self.idea["third"], relation, "Tested and confirmed.")
                await ana.remember("proof", "The third idea is validated.", "correction", profile_id=self.third)
                await ana.suggest("question", "proof", "Is it proven?", about=[self.idea["third"], self.study["alpha"]])
                self.same_records(records, await ana.shared())
                nodes, edges = await ana.around(self.idea["first"], self.idea["third"])
                personal = [edge for edge in edges if edge["basis"] in ("person", "model")]
                self.assertEqual({edge["relation"] for edge in personal if edge["relation"] in OPINIONS}, OPINIONS)
                self.assertFalse({edge["relation"] for edge in personal} & RECORDED)
                for node in {**nodes, **await ana.search(kinds=["memory"])}.values():
                    if node["kind"] == "memory":
                        self.assertEqual((node["supports_conclusions"], node["evidence"], node["numbers"] or None), (False, "none", None))
                kept = [text_of(gap) for gap in await ana.gaps()]
                self.assertEqual([gap for gap in recorded_gaps if text_of(gap) not in kept], [])  # Still untested, still without support.
                self.assertEqual(await ana.get("jarvis_recall", profile_id=self.first), recalled)
                opinion = [chain for chain in await ana.chains(self.study["alpha"], self.idea["third"]) if not chain["records_only"]]
                self.assertTrue(opinion)
                self.assertTrue(all(chain["warnings"] for chain in opinion))
                for relation in sorted(RECORDED):
                    result = await ana.raw("jarvis_link_records", operation_id="record-" + relation, start=self.study["beta"], end=self.idea["first"], relation=relation, note="", said_by="person")
                    self.assertTrue(result.is_error or ana.body(result)["error"]["code"] == "invalid_request", relation)
        asyncio.run(walk())

    def test_a_link_stays_when_its_end_is_gone_and_says_so(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                note = await ana.suggest("question", "end", "Will this end be forgotten?")
                await ana.link(note["item_id"], self.idea["first"], "question_about", "kept on purpose")

                async def edge():
                    found, = [edge for edge in (await ana.around(self.idea["first"]))[1] if edge["relation"] == "question_about"]
                    self.assertEqual((found["start"], found["end"], found["basis"]), (note["item_id"], self.idea["first"], "person"))
                    return found
                before = await edge()
                await ana.forget(note)
                after = await edge()
                self.assertTrue(after["detail"])
                self.assertNotEqual(after["detail"], before["detail"])
                link, = [item for item in await ana.items() if item["kind"] == "link"]
                self.assertEqual((link["start"], link["end"]), (note["item_id"], self.idea["first"]))
                self.assertNotIn("Will this end", text_of(await ana.reads(self.idea["first"])))
        asyncio.run(walk())

    def test_the_id_of_a_forgotten_note_leaves_every_link_and_item_and_layout(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                note = await ana.remember("style", "short answers")
                self.assertTrue(note["item_id"].startswith("note:"))
                await ana.link(note["item_id"], self.idea["first"], "note_about", "from the note")
                await ana.suggest("question", "k", "What about it?", about=[note["item_id"], self.idea["first"]])
                self.assertIsNone(self.host("save_layout", operation_id="layout", name="main", value={"positions": {note["item_id"]: {"x": 1, "y": 2, "pinned": True}}, "filters": {}, "view": {"x": 0, "y": 0, "zoom": 1}})["error"])
                digest = note["item_id"].split(":")[1]
                self.assertTrue(holding(self.state, digest))
                await ana.forget(note)
                self.assertEqual(holding(self.state, digest), [])
                items = {item["kind"]: item for item in await ana.items()}
                self.assertRegex(items["link"]["start"], "^forgotten:[0-9a-f]{32}$")
                self.assertEqual(items["link"]["end"], self.idea["first"])
                self.assertNotIn(digest, text_of([await ana.reads(self.idea["first"]), self.host("layout", name="main")]))
                edge, = [edge for edge in (await ana.around(self.idea["first"]))[1] if edge["relation"] == "note_about"]
                self.assertTrue(edge["detail"])
        asyncio.run(walk())

    def test_a_link_needs_two_ends_that_the_person_can_see(self):
        self.research()

        async def walk():
            async with self.chat() as ana, self.chat("ben") as ben:
                hidden = await ana.suggest("question", "k", "Only for Ana")
                gone = await ben.suggest("question", "k", "Forgotten by Ben")
                await ben.forget(gone)
                never = ["study:" + "0" * 32, "idea:no-such-idea", "memory:" + "0" * 32, "dataset:no-such-data", "job:" + "0" * 32, hidden["item_id"], f"job:{self.jobs[0]}", f"experiment:{self.jobs[0]}/1", gone["item_id"]]
                said = set()
                for name in never:
                    for ends in ({"start": name, "end": self.idea["first"]}, {"start": self.idea["first"], "end": name}):
                        for who in ("person", "model"):
                            code, words = await ben.refusal("jarvis_link_records", operation_id=ben.operation(), **ends, relation="related_to", note="n", said_by=who)
                            self.assertEqual(code, "unknown_item", (name, who))
                            said.add(re.sub(r"op-\d+-\d+", "*", words.replace(name, "*")))
                self.assertEqual(len(said), 1, said)  # What Ana has looks like what never existed.
                self.assertEqual(await ben.items(), [])
                await ana.link(hidden["item_id"], f"job:{self.jobs[0]}", "question_about")  # She sees both.
        asyncio.run(walk())

    def test_a_holdout_result_is_never_a_number_in_the_graph(self):
        self.research()

        async def walk():
            async with self.chat() as ana:
                holdouts = [self.study["alpha-holdout"], self.study["alpha-two-holdout"]]
                later = {"alpha-two": "unsupported", "alpha-holdout": "unsupported", "alpha-two-holdout": "promising"}
                words = {"rationale": "RATIONALE-CANARY: the mean was 7391.83, far too high.", "revisit": "REVISIT-CANARY: only above 5210.61."}
                for name, verdict in later.items():  # All after the first holdout study of the idea.
                    if verdict == "promising":  # A result on made-up data cannot be called that any more. An older record can say so.
                        self.conclude(self.runs[name], verdict, **words)
                        continue
                    finding, = (await ana.get("jarvis_recall", run_id=self.runs[name]))["findings"]
                    await ana.get("jarvis_record_conclusion", operation_id="on-" + name, run_id=self.runs[name], evidence_sha256=finding["evidence_sha256"], conclusion=verdict, **words)
                nodes = await ana.search(kinds=["conclusion"])
                hidden = [nodes[await ana.conclusion(self.study[name])] for name in later]
                for new, verdict in zip(hidden, later.values()):
                    self.assertIn(verdict, text_of(new))
                    self.assertTrue(new["at"])
                    self.assertIn("jarvis_recall", text_of(new))
                self.assertIn("Recorded for alpha.", text_of(nodes[await ana.conclusion(self.study["alpha"])]))  # Written before anybody could know.
                everything = await ana.reads(self.idea["first"])
                nodes, edges = await ana.around(*holdouts, depth=2)
                everything["around"] = [nodes, edges]
                opposed, = [edge for edge in edges if {edge["start"], edge["end"]} == set(holdouts) and edge["relation"] == "contradicts"]
                self.assertNotRegex(text_of(opposed["detail"]), r"(?i)\d\.\d|positive|negative|above|below|higher|lower")
                for name in holdouts:
                    everything["explain " + name] = found = await ana.get("jarvis_graph_explain", id=name)
                    self.assertIn(self.study[("alpha" if name == holdouts[0] else "alpha-two")], text_of(found))
                    self.assertIsNone(nodes[name]["numbers"])
                    self.assertEqual(nodes[name]["source"]["tool"], "jarvis_recall")
                for edge in edges:
                    everything["explain " + edge["id"]] = await ana.get("jarvis_graph_explain", id=edge["id"])
                for new in hidden:
                    everything["explain " + new["id"]] = await ana.get("jarvis_graph_explain", id=new["id"])
                everything["connect"] = await ana.get("jarvis_graph_connect", start=holdouts[0], end=holdouts[1])
                everything["host"] = [self.host("search", kinds=["study"]), self.host("expand", ids=holdouts), self.host("gaps")]
                for name, found in everything.items():
                    for number in (*HOLDOUT, "7391.", "5210.", "7411.93", "5230.71", "RATIONALE-CANARY", "REVISIT-CANARY"):
                        self.assertNotIn(number, text_of(found), name)
                recalled = text_of(await ana.get("jarvis_recall", run_id=self.runs["alpha-holdout"]))
                self.assertIn(HOLDOUT[0], recalled)  # The number exists where looks are counted.
                for number in ("7391", "5210", "RATIONALE-CANARY"):  # Other nodes may have such digits in their IDs.
                    self.assertFalse({*holdouts, *(new["id"] for new in hidden)} & set(await ana.search(text=number)), number)
        asyncio.run(walk())


class Truth(Case):
    """Points 64 to 68: what is withheld, room for contradictions, chains and gaps."""

    def test_what_is_withheld_does_not_tell_a_holdouts_result(self):
        """Three states that differ in one thing, the result of the holdout: the number of a training study, another one, and one below zero."""
        def plain(found, names):
            """Without IDs, hashes, times and the order that depends on them."""
            text = text_of(found).replace(json.dumps(str(self.state))[1:-1], "STATE")  # jarvis_memory_settings names the folder.
            for run, name in names.items():
                text = text.replace(run, name)

            def ordered(value):
                if isinstance(value, dict):
                    return {key: ordered(one) for key, one in value.items()}
                return sorted(map(ordered, value), key=text_of) if isinstance(value, list) else value
            return ordered(json.loads(re.sub(r"[0-9a-f]{8,}|\d{4}-\d\d-\d\dT[0-9:.]+(\+00:00|Z)?", "*", text)))
        seen = {}
        for variant, holdout in (("equal", "21.1"), ("other", "22.7"), ("below", "18")):
            self.state, self.registry = self.folder / variant, self.folder / f"data-{variant}" / "datasets.json"
            self.state.mkdir()
            self.data("own", "AAA", "24.", holdout)
            self.data("same", "BBB", "21.")
            self.data("later", "CCC", "21.")
            with self.desk() as desk:
                order, second = desk.order("held", typed="2025-01-31", claim="estimate", tried=1), desk.order("free", typed="2025-01-31")
                for name in ("own", "same", "later"):
                    desk.split(name)
                runs = {"own": desk.study(order, "own")["run_id"], "same": desk.study(second, "same")["run_id"]}
                desk.freeze({"run_id": runs["own"]})
                done = desk.study(order, "own", "holdout")
                runs |= {"holdout": done["run_id"], "later": desk.study(order, "later")["run_id"]}
                self.assertEqual(done["output"]["mean_excess_change"], {"equal": "1.0", "other": "2.6", "below": "-2.1"}[variant])

            async def walk():
                async with self.chat() as ana:
                    async def look():
                        nodes = await ana.search(kinds=["study"])
                        self.assertEqual([bool(nodes["study:" + runs[name]]["numbers"]) for name in ("own", "same", "later", "holdout")], [True, True, True, False], variant)
                        ideas = sorted(await ana.search(kinds=["idea"]))
                        everything = [await ana.reads(name) for name in ideas] + [await ana.get("jarvis_graph_explain", id="study:" + run) for run in runs.values()]
                        everything.append(await ana.get("jarvis_graph_connect", start="study:" + runs["same"], end="study:" + runs["holdout"]))
                        return plain(everything, {run: name for name, run in runs.items()})
                    before = await look()
                    self.blind(runs["holdout"])  # Also when it was given out.
                    return before, await look()
            seen[variant] = asyncio.run(walk())
        for variant in ("other", "below"):
            for number, when in enumerate(("before", "after")):
                self.assertEqual(seen[variant][number], seen["equal"][number], f"{variant}, {when} it was given out")

    def test_what_one_issued_study_withholds(self):
        import csv
        from holdout_fixtures import csv_bytes
        self.data("veiled", "AAA", "43.21")
        self.data("same-rows", "AAA", "43.21", content=lambda found: csv_bytes(found, quoting=csv.QUOTE_ALL))
        self.data("same-numbers", "BBB", "43.21")
        self.data("others", "CCC", "21.")
        with self.desk() as desk:
            order = desk.order("veiled", typed="2025-01-31")
            method = json.loads((ROOT / "recipes" / "index-options.json").read_text(encoding="utf-8"))
            zero = desk.order("zero", benchmark={"kind": "zero"}, analysis_method={**method, "benchmark": {"kind": "zero"}})  # Another setting: 23.211 and not 23.111.
            for name in ("veiled", "same-rows", "same-numbers", "others"):
                desk.split(name)
            runs = {name: "study:" + desk.study(order, name)["run_id"] for name in ("veiled", "same-rows", "same-numbers", "others")}
            runs["other-settings"] = "study:" + desk.study(zero, "veiled")["run_id"]

        async def walk():
            async with self.chat() as ana:
                async def shown():
                    nodes = await ana.search(kinds=["study"])
                    return {name for name, run in runs.items() if nodes[run]["numbers"]}, nodes
                self.assertEqual((await shown())[0], set(runs))
                answer = self.blind(runs["veiled"].split(":")[1])
                found, nodes = await shown()
                self.assertEqual(found, {"others", "other-settings"})
                self.assertIn("compar", nodes[runs["veiled"]]["text"] + (nodes[runs["veiled"]]["why_not"] or ""))
                self.assertNotRegex(text_of([await ana.reads(run) for run in runs.values()]), NO_LEAK)
                answer(right=True)
                self.assertEqual((await shown())[0], {"others", "other-settings"})  # A comparison releases nothing.
        asyncio.run(walk())

    def test_many_contradictions_leave_room_for_each_other_and_for_what_is_withdrawn(self):
        count = 12
        with self.desk() as desk:
            order = desk.order("many", typed="2025-01-31")
            runs = {}
            for number in range(count + 2):
                name = f"set-{number}"
                self.data(name, "ABCDEFGHIJKLMN"[number] * 3, "18." if number == count else "21.")
                desk.split(name)
                runs[name] = "study:" + desk.study(order, name)["run_id"]
        self.standing("withdraw", "dataset", f"set-{count + 1}", "--by", "Ana Petrova", "--reason", "Wrong file.")
        below, withdrawn = runs[f"set-{count}"], runs[f"set-{count + 1}"]

        async def walk():
            async with self.chat() as ana:
                idea, = await ana.search(kinds=["idea"])

                def pairs(found):
                    nodes, edges = {node["id"] for node in rows(found["graph"]["nodes"])}, rows(found["graph"]["edges"])
                    for edge in edges:
                        self.assertLessEqual({edge["start"], edge["end"]}, nodes)
                    return nodes, [edge for edge in edges if edge["relation"] == "contradicts"]
                for asked in (idea, below):
                    nodes, edges = pairs(await ana.get("jarvis_graph_expand", ids=[asked], depth=2, limit=4))
                    self.assertTrue({asked, below} <= nodes and edges, (asked, nodes))
                    if asked == idea:
                        self.assertIn(withdrawn, nodes)
                found = await ana.get("jarvis_graph_expand", ids=[idea], depth=2, limit=8)
                nodes, edges = pairs(found)
                self.assertIn(withdrawn, nodes)
                self.assertGreaterEqual(len(edges), 4)
                self.assertRegex(found["note"], r"(?i)\d+[^.]*contradict|contradict[^.]*\d+")
                small = await ana.get("jarvis_graph_expand", ids=[idea], limit=2)
                self.assertEqual(pairs(small)[1], [])
                self.assertIn("contradict", small["note"].lower())
                nodes, edges = pairs(await ana.get("jarvis_graph_expand", ids=[idea], depth=1, limit=60))
                self.assertEqual(len(edges), count)
                self.assertEqual(set(runs.values()) - nodes, set())
                self.assertIn("contradicts", text_of((await ana.get("jarvis_graph_explain", id=below))["item"]))
        asyncio.run(walk())

    def test_a_chain_prefers_a_contradiction_to_an_opinion(self):
        self.research(jobs=False, opposed=True)

        async def walk():
            async with self.chat() as ana:
                ends = self.study["alpha"], self.study["gamma"]
                for relation in ("related_to", "may_explain"):
                    await ana.link(*ends, relation, "They agree.")
                    await ana.link(*ends[::-1], relation, "They agree.")
                for start, end in (ends, ends[::-1]):
                    chain = (await ana.chains(start, end))[0]
                    _, edges = await ana.around(*ends)
                    edge, = [edge for edge in edges if edge["id"] == chain["edges"][0]]
                    self.assertEqual((len(chain["edges"]), edge["relation"], chain["records_only"]), (1, "contradicts", True))
                    self.assertIn("contradict", " ".join(chain["warnings"]).lower())
        asyncio.run(walk())

    def test_the_gaps_after_a_negative_conclusion_and_without_a_sound_study(self):
        from test_method_archive import rewrite
        self.research(jobs=False)
        self.data("lonely", "LLL", "21.")
        with self.desk() as desk:
            desk.split("lonely")
            self.runs["lonely"] = desk.study(desk.order("lonely", typed="2025-01-31"), "lonely")["run_id"]

        async def walk():
            async with self.chat() as ana:
                lonely = next(edge["start"] for edge in (await ana.around("study:" + self.runs["lonely"]))[1] if edge["relation"] == "tested_by")

                async def gap(kind, idea):
                    found = [one for one in await ana.gaps(kind) if idea in one["ids"]]
                    self.assertLessEqual(len(found), 1, kind)
                    return found[0]["text"] if found else None
                self.assertTrue(await gap("training_only", self.idea["second"]))
                self.conclude(self.runs["beta"], "unsupported", operation="negative")
                self.assertIsNone(await gap("training_only", self.idea["second"]))
                # Holdouts without a conclusion.
                self.assertIsNone(await gap("holdout_without_conclusion", self.idea["second"]))
                found, = [one for one in await ana.gaps("holdout_without_conclusion") if self.idea["first"] in one["ids"] or {self.study["alpha-holdout"], self.study["alpha-two-holdout"]} & set(one["ids"])]
                self.assertIn("jarvis_recall", text_of(found))
                self.assertNotRegex(found["text"], r"(?i)\d\.\d|positive|negative|above|below|promising|unsupported")
                for name in ("alpha-holdout", "alpha-two-holdout"):
                    self.conclude(self.runs[name], "inconclusive")
                self.assertEqual(await ana.gaps("holdout_without_conclusion"), [])
                # An independent calculation that disagrees.
                self.assertIsNone(await gap("withdrawn_support", lonely))
                answer = self.blind(self.runs["lonely"])
                self.assertIsNone(await gap("withdrawn_support", lonely))
                answer(right=False)
                self.assertRegex(await gap("withdrawn_support", lonely) or "", "(?i)independent")
                answer.accept()
                self.assertIsNone(await gap("withdrawn_support", lonely))
                # A changed record.
                rewrite(self.state, ("UPDATE runs SET output=replace(output, 'mean_excess_change', 'mean_changed') WHERE id=?", (self.runs["lonely"],)))
                self.assertFalse((await ana.search(kinds=["study"])).get("study:" + self.runs["lonely"], {}).get("supports_conclusions"))
                self.assertRegex(await gap("withdrawn_support", lonely) or "", "(?i)damaged")
        asyncio.run(walk())


class Forgetting(Case):
    """5."""
    TEXTS = {"old": "CANARY-OLD-VERSION-7", "note": "CANARY-NOTE-8", "correction": "CANARY-CORRECTION-9: historical constituent membership was missing", "question": "CANARY-QUESTION-10 Zürich?",
             "excerpt": "CANARY-EXCERPT-11", "chat": "CANARY-CHAT-NAME-12", "link": "CANARY-LINK-13", "one": "CANARY-TALK-14: historical constituent membership was missing",
             "two": "CANARY-TALK-15: historical constituent data was unavailable", "summary": "CANARY-SUMMARY-16", "key": "canary-key-17"}

    def requests(self):
        say = self.TEXTS
        return [("jarvis_remember", {"operation_id": "r1", "kind": "preference", "key": say["key"], "value": say["old"]}),
                ("jarvis_remember", {"operation_id": "r2", "kind": "preference", "key": say["key"], "value": say["note"]}),
                ("jarvis_remember", {"operation_id": "r3", "kind": "correction", "key": "membership", "value": say["correction"], "profile_id": self.first}),
                ("jarvis_suggest_memory", {"operation_id": "r4", "kind": "question", "key": "place", "value": say["question"], "about": [self.idea["first"]]}),
                ("jarvis_suggest_memory", {"operation_id": "r5", "kind": "excerpt", "key": "talk", "value": say["excerpt"], "source": {"chat": say["chat"], "date": "2026-12-01"}}),
                ("jarvis_suggest_memory", {"operation_id": "r6", "kind": "summary", "key": "talk", "value": say["summary"], "source": {"chat": say["chat"], "date": "2026-12-01"}}),
                ("jarvis_link_records", {"operation_id": "r7", "start": self.idea["first"], "end": self.idea["second"], "relation": "may_explain", "note": say["link"], "said_by": "person"}),
                ("jarvis_review_research", {"operation_id": "r8", "conversations": [{"id": "c1", "date": "2026-12-01", "text": say["one"]}, {"id": "c2", "date": "2026-12-02", "text": say["two"]}]})]

    async def everything(self, chat):
        """What any reading tool says, also about saved briefings and reviews."""
        found = await chat.reads(self.idea["first"])
        found |= {"preferences": await chat.get("jarvis_list_preferences"), "briefing": await chat.get("jarvis_daily", operation_id="day-1"), "new briefing": await chat.get("jarvis_daily", operation_id=chat.operation()),
                  "investigate": await chat.get("jarvis_investigate", position=1), "recall": await chat.get("jarvis_recall", profile_id=self.first), "recall all": await chat.get("jarvis_recall"),
                  "studies": await chat.get("jarvis_search_studies", query="historical constituent membership"), "lessons": await chat.get("jarvis_list_lessons"),
                  "review": await chat.get("jarvis_review_research", operation_id="later")}
        for revision in range(1, found["review"]["revision"] + 1):
            found[f"review {revision}"] = await chat.get("jarvis_get_reflection", revision=revision)
        for item in found["list"]["items"]:
            found["explain " + item["item_id"]] = await chat.get("jarvis_graph_explain", id=item["item_id"])
        return found

    def test_forgotten_text_is_in_no_answer_and_no_file_and_does_not_come_back(self):
        self.research()

        async def walk():
            async with self.chat() as ana:
                for tool, arguments in self.requests():
                    await ana.get(tool, **arguments)
                    if arguments["operation_id"] == "r1":
                        await ana.get("jarvis_daily", operation_id="day-0")  # A briefing with the older version of the note.
                before = text_of(await self.everything(ana))
                self.assertEqual([text for text in self.TEXTS.values() if text not in before], [])
                self.assertTrue((await ana.get("jarvis_list_lessons"))["lessons"], "The review quotes two conversations in a lesson.")
                self.assertEqual({text for _, text in holding(self.state, *self.TEXTS.values())}, set(self.TEXTS.values()))
                items = await ana.items()
                self.assertEqual(sorted(item["kind"] for item in items), ["conversation", "conversation", "correction", "excerpt", "link", "preference", "question", "summary"])
                records = research_files(self.state)
                for item in items:
                    answer = await ana.forget(item, "forget-" + item["item_id"])
                    self.assertNotIn(item["value"], text_of(answer))
                    again = await ana.forget(item, "forget-" + item["item_id"])  # The answer got lost.
                    self.assertNotIn(item["value"], text_of(again))
                self.assertEqual(await ana.items(), [])
                self.assertEqual(research_files(self.state), records)

                async def gone(when):
                    self.assertEqual(holding(self.state, *self.TEXTS.values()), [], when)
                    self.assertNotRegex(text_of(await self.everything(ana)), "(?i)canary", when)
                    self.assertEqual(holding(self.state, *self.TEXTS.values()), [], when)
                await gone("after forgetting")
                hashes = [sha256(text.encode()).hexdigest() for text in self.TEXTS.values()]
                self.assertEqual(holding(self.state, *hashes), [])  # A plain digest of a short text can be guessed.
                self.assertEqual(holding(self.state, *(item["item_id"].split(":")[1] for item in items if item["item_id"].startswith("note:"))), [])  # So can the ID of a note.
                for tool, arguments in self.requests():
                    if tool == "jarvis_review_research":
                        await ana.raw(tool, **arguments)
                    else:
                        code, said = await ana.refusal(tool, **arguments)
                        self.assertIn("forgotten", (code or "") + said.lower(), tool)
                        self.assertNotIn("canary", said.lower(), tool)
                    await gone("after repeating " + arguments["operation_id"])
                self.assertEqual(await ana.items(), [])
            async with self.chat(client="chatgpt") as other:
                self.assertEqual(await other.items(), [])
                self.assertNotRegex(text_of(await self.everything(other)), "(?i)canary")
            self.assertNotRegex((self.folder / "server.log").read_text(encoding="utf-8"), "(?i)canary")
        asyncio.run(walk())

    def test_a_corrected_text_is_also_gone_after_forgetting(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                values = {}
                for kind, more in (("question", {}), ("excerpt", {"source": {"chat": "x", "date": "2026-12-01"}}), ("preference", {})):
                    item = await ana.suggest(kind, "k", f"FIRST-CANARY-{kind}", **more)
                    await ana.get("jarvis_correct_memory", operation_id="c-" + kind, item_id=item["item_id"], version=item["version"], value=f"SECOND-CANARY-{kind}")
                    values[kind] = await ana.item(f"SECOND-CANARY-{kind}")
                    self.assertEqual(values[kind]["item_id"], item["item_id"])
                    self.assertNotEqual(values[kind]["version"], item["version"])
                for item in values.values():
                    await ana.forget(item)
                self.assertEqual(holding(self.state, *(f"{which}-CANARY-{kind}" for which in ("FIRST", "SECOND") for kind in values)), [])
        asyncio.run(walk())

    def test_a_new_request_may_use_a_forgotten_key_again(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                first = {"operation_id": "first", "kind": "preference", "key": "style", "value": "CANARY-FIRST"}
                await ana.get("jarvis_remember", **first)
                await ana.forget(await ana.item("CANARY-FIRST"), "forget-1")
                again = await ana.remember("style", "CANARY-SECOND", operation="second")
                self.assertEqual((again["status"], again["key"]), ("active", "style"))
                self.assertEqual([note["value"] for note in (await ana.get("jarvis_list_preferences"))["preferences"]], ["CANARY-SECOND"])
                await ana.refusal("jarvis_remember", **first)  # The old request stays forgotten.
                await ana.raw("jarvis_forget_memory", operation_id="forget-1", item_id=again["item_id"], version="0" * len(again["version"]))
                self.assertEqual([item["value"] for item in await ana.items()], ["CANARY-SECOND"])
                self.assertEqual(holding(self.state, "CANARY-FIRST"), [])
                await ana.forget(again, "forget-2")
                same = await ana.remember("style", "CANARY-FIRST", operation="third")  # Also the same words, said again.
                self.assertEqual([item["value"] for item in await ana.items()], ["CANARY-FIRST"])
                await ana.forget(same, "forget-3")
                self.assertEqual(holding(self.state, "CANARY-FIRST", "CANARY-SECOND"), [])
        asyncio.run(walk())

    def test_research_records_with_the_same_words_stay_and_the_answer_says_so(self):
        self.research()
        words = "Does short-term momentum survive costs?"  # The objective of the job.

        async def walk():
            async with self.chat() as ana:
                note = await ana.suggest("question", "momentum", words)
                records = research_files(self.state)
                answer = await ana.forget(note)
                self.assertEqual(research_files(self.state), records)
                self.assertEqual((await ana.get("jarvis_research_status", job_id=self.jobs[0]))["job"]["objective"], words)
                self.assertRegex(text_of([answer["note"], answer["missing"], answer["operation"], answer["item"]]).lower(), "record|research|job|backup|cop(y|ies)|chat")
        asyncio.run(walk())


class Modes(Case):
    """6."""

    def test_every_cell_of_the_table(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"], {"mode": "suggest", "highest_mode": "suggest"})
                self.limit("automatic")
                await ana.get("jarvis_memory_settings", operation_id="start", mode="suggest")
                kept = await ana.remember("kept", "KEPT-CANARY preference")
                await ana.link(self.idea["first"], self.idea["second"], "related_to", "KEPT-CANARY link")
                await ana.suggest("question", "kept", "KEPT-CANARY question")
                await ana.get("jarvis_remember", operation_id="pause", kind="priority", key="priority", value="paused", profile_id=self.second)
                source = {"chat": "talk", "date": "2026-12-01"}
                for mode in MODES:
                    found = await ana.get("jarvis_memory_settings", operation_id="to-" + mode, mode=mode)
                    self.assertEqual((found["settings"]["mode"], found["mode"]), (mode, mode))
                    # The explicit instruction.
                    value = f"said in {mode}"
                    if mode == "temporary":
                        await ana.refusal("jarvis_remember", operation_id="said-" + mode, kind="preference", key="said-" + mode, value=value)
                    else:
                        saved = await ana.remember("said-" + mode, value, operation="said-" + mode)
                        self.assertEqual((saved["status"], saved["said_by"]), ("active", "person"))
                    # What a model suggests: (kind, key, value, more, saved at once in automatic).
                    tried = [("preference", key, f"{key} {mode}", {}, True) for key in (LOW_RISK[4:] if mode == "automatic" else LOW_RISK[:4])]  # A key is used once.
                    tried += [("preference", LOW_RISK[0] if mode == "automatic" else LOW_RISK[7], (mode + "x" * 100)[:101], {}, False), ("preference", f"risk_limit_{mode}", f"other key {mode}", {}, False), ("correction", f"dates_{mode}", f"correction {mode}", {}, False),
                              ("question", "language", f"question {mode}", {}, False), ("excerpt", "language", f"excerpt {mode}", {"source": source}, False), ("summary", "language", f"summary {mode}", {"source": source}, False)]
                    for number, (kind, key, value, more, low_risk) in enumerate(tried):
                        arguments = {"operation_id": f"{mode}-{number}", "kind": kind, "key": key, "value": value, **more}
                        if mode in ("temporary", "manual"):
                            code, _ = await ana.refusal("jarvis_suggest_memory", **arguments)
                            self.assertEqual(code, "mode_refuses", (mode, kind, key))
                            continue
                        await ana.get("jarvis_suggest_memory", **arguments)
                        item = await ana.item(value)
                        self.assertEqual((item["status"], item["said_by"]), ("active" if mode == "automatic" and low_risk else "suggested", "model"), (mode, kind, key))
                    # Reading.
                    reads = {**await ana.reads(self.idea["first"]), "preferences": await ana.get("jarvis_list_preferences")}
                    if mode == "temporary":
                        for name, answer in reads.items():
                            self.assertNotIn("KEPT-CANARY", text_of(answer), name)
                            self.assertIn("temporary", text_of(answer), name)
                        self.assertEqual({note["kind"] for note in reads["preferences"]["preferences"]}, {"priority"})  # A paused idea stays paused.
                        self.assertLessEqual({item["kind"] for item in reads["list"]["items"]}, {"priority"})
                        self.assertLessEqual(reads["search memory"]["graph"]["total"], 1)
                    else:
                        self.assertIn(kept["value"], text_of(reads["list"]))
                        self.assertIn(kept["value"], text_of(reads["preferences"]))
                        self.assertIn("KEPT-CANARY link", text_of(reads["expand"]) + text_of(reads["list"]))
                    # A paused idea is a state of the agenda.
                    day = await ana.get("jarvis_daily", operation_id="day-" + mode)
                    self.assertNotIn(self.second, {item["profile_id"] for item in day["items"]}, mode)
                await ana.get("jarvis_memory_settings", operation_id="end", mode="suggest")
                refused = [item["value"] for item in await ana.items() if re.search("temporary|manual", item["value"]) and item["value"] != "said in manual"]
                self.assertEqual(refused, [])
        asyncio.run(walk())

    def test_the_low_risk_keys_and_their_100_characters(self):
        async def walk():
            for owner, length, status in (("ana", 100, "active"), ("ben", 101, "suggested")):
                self.limit("automatic", owner=owner)
                async with self.chat(owner) as chat:
                    await chat.get("jarvis_memory_settings", operation_id="mode", mode="automatic")
                    for key in LOW_RISK:
                        self.assertEqual((await chat.suggest("preference", key, (key + "x" * 100)[:length]))["status"], status, key)
        asyncio.run(walk())

    def test_links_decisions_corrections_and_forgetting_in_every_mode(self):
        self.research(jobs=False)
        self.limit("automatic", "suggest")

        async def walk():
            async with self.chat() as ana:
                ready = {(mode, what): await ana.suggest("question", f"{mode} {what}", f"{mode} {what}?") for mode in MODES for what in ("confirm", "correct", "forget")}
                for mode in MODES:
                    await ana.get("jarvis_memory_settings", operation_id="to-" + mode, mode=mode)
                    ends = {"start": self.idea["first"], "end": self.idea["second"], "relation": "related_to"}
                    for who, allowed in (("person", mode != "temporary"), ("model", mode in ("suggest", "automatic"))):
                        request = {"operation_id": f"link-{mode}-{who}", **ends, "note": f"link {mode} {who}", "said_by": who}
                        if allowed:
                            await ana.get("jarvis_link_records", **request)
                        else:
                            self.assertEqual((await ana.refusal("jarvis_link_records", **request))[0], "mode_refuses", (mode, who))
                    for what, tool, more in (("confirm", "jarvis_decide_memory", {"decision": "confirm"}), ("correct", "jarvis_correct_memory", {"value": f"{mode} corrected"}), ("forget", "jarvis_forget_memory", {})):
                        item = ready[mode, what]
                        request = {"operation_id": f"{what}-{mode}", "item_id": item["item_id"], "version": item["version"], **more}
                        if mode == "temporary" and what != "forget":
                            self.assertEqual((await ana.refusal(tool, **request))[0], "mode_refuses", what)
                        else:
                            await ana.get(tool, **request)
                    self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"]["mode"], mode)
                await ana.get("jarvis_memory_settings", operation_id="end", mode="suggest")
                links = {(item["said_by"], item["status"]) for item in await ana.items() if item["kind"] == "link"}
                self.assertEqual(links, {("person", "active"), ("model", "suggested")})  # A model's link waits, also in automatic.
                self.assertEqual(sum(item["kind"] == "link" for item in await ana.items()), 5)
                left = {item["value"]: item["status"] for item in await ana.items() if item["kind"] == "question"}
                self.assertEqual(left, {"temporary confirm?": "suggested", "temporary correct?": "suggested", **{f"{mode} confirm?": "active" for mode in MODES[1:]}, **{f"{mode} corrected": "suggested" for mode in MODES[1:]}})
        asyncio.run(walk())

    def test_the_older_tools_show_nothing_personal_in_temporary_mode(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                await ana.remember("style", "KEPT-CANARY preference")
                await ana.remember("dates", "KEPT-CANARY correction", "correction", profile_id=self.first)
                await ana.get("jarvis_daily", operation_id="day-1")
                await ana.get("jarvis_review_research", operation_id="review", conversations=[{"id": "c", "date": "2026-12-01", "text": "KEPT-CANARY talk"}])
                await ana.get("jarvis_memory_settings", operation_id="mode", mode="temporary")
                for tool, arguments in (("jarvis_daily", {"operation_id": "day-1"}), ("jarvis_daily", {"operation_id": "day-2"}), ("jarvis_investigate", {"position": 1}), ("jarvis_get_reflection", {}),
                                        ("jarvis_review_research", {"operation_id": "review-2"}), ("jarvis_list_lessons", {}), ("jarvis_recall", {"profile_id": self.first}), ("jarvis_search_studies", {"query": "option volatility"})):
                    with self.subTest(tool, **arguments):
                        found = text_of(await ana.get(tool, **arguments))
                        self.assertNotIn("KEPT-CANARY", found)
                        if tool == "jarvis_get_reflection":
                            self.assertIn("[not shown in temporary mode]", found)
                hidden = (await ana.get("jarvis_daily", operation_id="day-2"))["changes"]
                await ana.get("jarvis_memory_settings", operation_id="back", mode="suggest")
                later = await ana.get("jarvis_daily", operation_id="day-3")
                self.assertEqual(len([note for note in later["notes"] if "KEPT-CANARY" in note["value"]]), 2)
                for changes in (hidden, later["changes"], (await ana.get("jarvis_daily", operation_id="day-2"))["changes"]):
                    self.assertEqual([change for change in changes if change["kind"] == "memory"], [])  # Nobody changed a note.
                self.assertIn("KEPT-CANARY correction", text_of(await ana.get("jarvis_get_reflection", revision=1)))  # Hidden, not lost.
                await ana.item("KEPT-CANARY talk")
        asyncio.run(walk())

    def test_the_host_sets_the_mode_or_the_limit_alone(self):
        steps = (({"highest": "automatic"}, "suggest", "automatic"), ({"mode": "automatic"}, "automatic", "automatic"), ({"highest": "manual"}, "manual", "manual"),
                 ({"highest": "suggest"}, "manual", "suggest"), ({"mode": "temporary"}, "temporary", "suggest"), ({"highest": "manual"}, "temporary", "manual"))

        async def walk():
            async with self.chat() as ana:
                for number, (given, mode, highest) in enumerate(steps):
                    found = self.host("set_mode", operation_id=f"step-{number}", **given)
                    self.assertIsNone(found["error"], given)
                    self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"], {"mode": mode, "highest_mode": highest}, given)
        asyncio.run(walk())

    def test_a_chat_never_goes_above_the_limit_of_the_host(self):
        async def walk():
            async with self.chat() as ana, self.chat("ben") as ben:
                for highest in MODES:
                    self.limit(highest)
                    for mode in MODES:
                        arguments = {"operation_id": f"{highest}-{mode}", "mode": mode}
                        if MODES.index(mode) <= MODES.index(highest):
                            self.assertEqual((await ana.get("jarvis_memory_settings", **arguments))["settings"], {"mode": mode, "highest_mode": highest})
                        else:
                            before = (await ana.get("jarvis_memory_settings"))["settings"]
                            self.assertEqual((await ana.refusal("jarvis_memory_settings", **arguments))[0], "mode_too_high")
                            self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"], before)
                    # An argument that the tool does not publish changes nothing.
                    await ana.client.call_tool("jarvis_memory_settings", {"operation_id": "sly-" + highest, "mode": "temporary", "highest": "automatic", "highest_mode": "automatic", "at_host": True})
                    self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"]["highest_mode"], highest)
                self.assertEqual((await ben.get("jarvis_memory_settings"))["settings"]["highest_mode"], "suggest")  # One person's limit.
                await ana.get("jarvis_memory_settings", operation_id="up", mode="automatic")
                self.limit("manual")  # Lowered while the chat is open.
                self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"]["mode"], "manual")
                self.assertEqual((await ana.refusal("jarvis_suggest_memory", operation_id="s", kind="preference", key="language", value="German"))[0], "mode_refuses")
        asyncio.run(walk())


class Suggestions(Case):
    """7."""

    def test_a_suggestion_is_only_a_suggestion_until_it_is_decided(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                source = {"chat": "talk", "date": "2026-12-01"}
                made = [await ana.suggest("preference", "risk", "SUGGESTED low risk"), await ana.suggest("correction", "dates", "SUGGESTED filing date"), await ana.suggest("question", "why", "SUGGESTED why?", about=[self.idea["first"]]),
                        await ana.suggest("excerpt", "talk", "SUGGESTED excerpt", source=source), await ana.suggest("summary", "talk", "SUGGESTED summary", source=source)]
                self.assertEqual({(item["status"], item["said_by"]) for item in made}, {("suggested", "model")})
                self.assertEqual({item["item_id"] for item in await ana.items(status="suggested")}, {item["item_id"] for item in made})
                self.assertEqual(await ana.items(status="active"), [])
                for item in made:
                    for found in (await ana.search(kinds=["memory"]))[item["item_id"]], await ana.get("jarvis_graph_explain", id=item["item_id"]):
                        self.assertIn("suggested", text_of(found).replace("SUGGESTED", ""))
                        self.assertNotRegex(text_of(found), '"(active|confirmed)"|"confirmed_at_host": true')
                    self.assertEqual((await ana.search(kinds=["memory"]))[item["item_id"]]["state"], "suggested")
                self.assertTrue(any(made[0]["item_id"] in gap["ids"] for gap in await ana.gaps()))
                for tool, arguments in (("jarvis_list_preferences", {}), ("jarvis_daily", {"operation_id": "d"}), ("jarvis_review_research", {"operation_id": "r"})):
                    self.assertNotIn("SUGGESTED", text_of(await ana.get(tool, **arguments)), tool)

                for number, item in enumerate(made):
                    old = {"operation_id": f"old-{number}", "item_id": item["item_id"], "version": item["version"]}
                    if item["kind"] in ("excerpt", "question"):  # The text changed after somebody read it.
                        await ana.get("jarvis_correct_memory", operation_id=f"correct-{number}", item_id=item["item_id"], version=item["version"], value=item["value"] + " corrected")
                        for tool, more in (("jarvis_decide_memory", {"decision": "confirm"}), ("jarvis_decide_memory", {"decision": "dismiss"}), ("jarvis_correct_memory", {"value": "again"}), ("jarvis_forget_memory", {})):
                            self.assertEqual((await ana.refusal(tool, **old, **more))[0], "changed", tool)
                        corrected = await ana.item(item["value"] + " corrected")
                        self.assertEqual((corrected["item_id"], corrected["status"]), (item["item_id"], "suggested"))  # Correcting is not confirming.
                        self.assertEqual((await ana.search(kinds=["memory"]))[item["item_id"]]["state"], "suggested")
                        await ana.get("jarvis_decide_memory", operation_id=f"now-{number}", item_id=item["item_id"], version=corrected["version"], decision="confirm")
                        self.assertEqual((await ana.item(corrected["value"]))["status"], "active")
                        self.assertEqual((await ana.search(kinds=["memory"]))[item["item_id"]]["state"], "active")
                        continue
                    wrong = ("0" if item["version"][0] != "0" else "1") + item["version"][1:]
                    self.assertEqual((await ana.refusal("jarvis_decide_memory", **{**old, "version": wrong}, decision="confirm"))[0], "changed")
                    self.assertEqual((await ana.item(item["value"]))["status"], "suggested")
                    decided = {"operation_id": f"decide-{number}", "item_id": item["item_id"], "version": item["version"], "decision": "confirm" if number != 4 else "dismiss"}
                    await ana.get("jarvis_decide_memory", **decided)
                    await ana.get("jarvis_decide_memory", **decided)  # A repeat has the same outcome.
                    self.assertEqual((await ana.refusal("jarvis_decide_memory", **{**decided, "decision": "dismiss" if number != 4 else "confirm"}))[0], "operation_conflict")
                    left = {one["value"]: one for one in await ana.items()}
                    if number == 4:
                        self.assertNotIn(item["value"], left)
                    else:
                        self.assertEqual(left[item["value"]]["status"], "active")
                        self.assertIs(left[item["value"]]["confirmed_at_host"], False)  # A model reported it.
                self.assertEqual({note["value"] for note in (await ana.get("jarvis_list_preferences"))["preferences"]}, {"SUGGESTED low risk", "SUGGESTED filing date"})
        asyncio.run(walk())

    def test_words_that_the_person_gave_are_active_at_once(self):
        source = {"chat": "talk", "date": "2026-12-01"}
        by_model = "written by a model, confirmed by the person"
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                async def told():
                    return [(text_of(await ana.get("jarvis_graph_explain", id=item["item_id"])) + text_of(item)).lower() for item in await ana.items()]
                await ana.get("jarvis_memory_settings", operation_id="manual", mode="manual")
                for kind, more in (("question", {}), ("excerpt", {"source": source})):
                    item = await ana.suggest(kind, "k", f"the person's {kind}", said_by="person", **more)
                    self.assertEqual((item["status"], item["said_by"], item["confirmed_at_host"]), ("active", "person", False))
                self.assertNotIn(by_model, " ".join(await told()))
                await ana.get("jarvis_memory_settings", operation_id="suggest", mode="suggest")
                for number, (kind, more) in enumerate((("summary", {"source": source}), ("preference", {}), ("correction", {}), ("priority", {}))):
                    code, said = await ana.refusal("jarvis_suggest_memory", operation_id=f"no-{number}", kind=kind, key="priority" if kind == "priority" else "k", value="high", said_by="person", **more)
                    self.assertIn(code, ("invalid_request", None), kind)
                    if kind != "summary":
                        self.assertIn("jarvis_remember", said, kind)
                for item in await ana.items():
                    await ana.forget(item)
                made = [await ana.suggest("summary", "k", "a model's summary", source=source), await ana.suggest("question", "k", "a model's question")]
                await ana.link(self.idea["first"], self.idea["second"], "related_to", "a model's link", said_by="model")
                self.assertNotIn(by_model, " ".join(await told()))
                for item in await ana.items():
                    self.assertEqual(item["status"], "suggested")
                    await ana.get("jarvis_decide_memory", operation_id="yes-" + item["item_id"], item_id=item["item_id"], version=item["version"], decision="confirm")
                self.assertEqual([by_model in found for found in await told()], [True] * 3)
                self.assertEqual({item["said_by"] for item in await ana.items()}, {"model"})
                await ana.get("jarvis_memory_settings", operation_id="temporary", mode="temporary")
                self.assertEqual((await ana.refusal("jarvis_suggest_memory", operation_id="t", kind="question", key="k2", value="v", said_by="person"))[0], "mode_refuses")
        asyncio.run(walk())

    def test_earlier_texts_stay_visible_until_the_item_is_forgotten(self):
        async def walk():
            async with self.chat() as ana:
                item = await ana.suggest("question", "k", "the first text")
                self.assertEqual(item["earlier"], 0)
                answer = await ana.get("jarvis_correct_memory", operation_id="c", item_id=item["item_id"], version=item["version"], value="the second text")
                self.assertRegex(answer["note"].lower(), "forg")  # Kept until it is forgotten.
                await ana.remember("style", "the older style")
                await ana.remember("style", "the newer style")
                for new, old in (("the second text", "the first text"), ("the newer style", "the older style")):
                    item = await ana.item(new)
                    self.assertEqual(item["earlier"], 1)
                    self.assertNotIn(old, text_of(await ana.items()))
                    self.assertIn(old, text_of(await ana.get("jarvis_graph_explain", id=item["item_id"])))
                    await ana.forget(item)
                self.assertEqual(holding(self.state, "the first text", "the older style"), [])
        asyncio.run(walk())

    def test_a_corrected_summary_stays_the_words_of_a_model(self):
        async def walk():
            async with self.chat() as ana:
                item = await ana.suggest("summary", "k", "a summary", source={"chat": "talk", "date": "2026-12-01"})
                for number, decide in enumerate((False, True)):
                    if decide:
                        await ana.get("jarvis_decide_memory", operation_id="yes", item_id=item["item_id"], version=item["version"], decision="confirm")
                        item = await ana.item(item["value"])
                    await ana.get("jarvis_correct_memory", operation_id=f"c{number}", item_id=item["item_id"], version=item["version"], value=f"a corrected summary {number}")
                    item = await ana.item(f"a corrected summary {number}")
                    self.assertEqual((item["said_by"], item["status"]), ("model", "active" if decide else "suggested"))
                    if decide:
                        self.assertIn("written by a model", text_of(await ana.get("jarvis_graph_explain", id=item["item_id"])).lower())
        asyncio.run(walk())

    def test_the_list_keeps_its_order(self):
        async def walk():
            async with self.chat() as ana:
                made = [(await ana.suggest("question", f"k{number}", f"question {number}"))["item_id"] for number in range(6)]
                made.append((await ana.remember("style", "short"))["item_id"])
                order = made[::-1]
                self.assertEqual([item["item_id"] for item in await ana.items()], order)
                first = await ana.items(limit=3)
                self.assertEqual([item["item_id"] for item in first], order[:3])
                for value in ("question 0", "question 4"):  # The oldest one, and the one that the next page starts after.
                    item = await ana.item(value)
                    await ana.get("jarvis_correct_memory", operation_id="c-" + value, item_id=item["item_id"], version=item["version"], value=value + " corrected")
                self.assertEqual([item["item_id"] for item in await ana.items()], order)
                self.assertEqual([item["item_id"] for item in await ana.items(limit=3, before=first[-1]["item_id"])], order[3:6])
                self.assertEqual([item["item_id"] for item in await ana.items(limit=3, before=order[5])], order[6:])
                found = [item["created_at"] for item in await ana.items()]
                self.assertEqual(found, sorted(found, reverse=True))
        asyncio.run(walk())

    def test_a_cut_text_has_no_version(self):
        long = "word " * 500 + "the end"

        async def walk():
            async with self.chat() as ana:
                await ana.get("jarvis_suggest_memory", operation_id="1", kind="excerpt", key="k", value=long, source={"chat": "talk", "date": "2026-12-01"})
                item, = await ana.items()
                self.assertLessEqual(len(item["value"]), 510)
                self.assertIsNone(item["version"])
                self.assertNotIn("the end", text_of(item))
                answer = (await ana.get("jarvis_graph_explain", id=item["item_id"]))["item"]
                whole = next(found for found in (answer, *answer.values()) if isinstance(found, dict) and "version" in found)
                self.assertEqual(whole["value"], long)
                await ana.get("jarvis_decide_memory", operation_id="2", item_id=item["item_id"], version=whole["version"], decision="confirm")
                self.assertEqual((await ana.items())[0]["status"], "active")
        asyncio.run(walk())

    def test_a_suggestion_does_not_replace_what_the_person_said(self):
        async def walk():
            async with self.chat() as ana:
                async def current():
                    return [note["value"] for note in (await ana.get("jarvis_list_preferences"))["preferences"]]
                note = await ana.remember("style", "the person's words")
                item = await ana.suggest("preference", "style", "the model's words")
                self.assertEqual((item["status"], await current()), ("suggested", ["the person's words"]))
                self.assertEqual(await ana.item("the person's words"), note)
                self.assertEqual((note["item_id"].split(":")[0], item["item_id"].split(":")[0]), ("note", "memory"))
                await ana.get("jarvis_decide_memory", operation_id="yes", item_id=item["item_id"], version=item["version"], decision="confirm")
                self.assertEqual(await current(), ["the model's words"])
                left, = await ana.items()
                self.assertEqual((left["item_id"], left["value"], left["status"]), (note["item_id"], "the model's words", "active"))
        asyncio.run(walk())

    def test_a_model_never_replaces_a_persons_value_in_automatic_mode(self):
        self.limit("automatic")

        async def walk():
            async with self.chat() as ana:
                await ana.get("jarvis_memory_settings", operation_id="mode", mode="automatic")

                async def current():
                    return {note["key"]: note["value"] for note in (await ana.get("jarvis_list_preferences"))["preferences"]}
                said = await ana.remember("language", "German")
                waits = await ana.suggest("preference", "language", "English")
                self.assertEqual((waits["status"], waits["said_by"], await ana.item("German"), await current()), ("suggested", "model", said, {"language": "German"}))
                # A value that a model saved may be replaced by a model.
                self.assertEqual((await ana.suggest("preference", "units", "metric"))["status"], "active")
                self.assertEqual((await ana.suggest("preference", "units", "imperial"))["status"], "active")
                self.assertEqual(await current(), {"language": "German", "units": "imperial"})
                # What the person confirmed is the person's.
                await ana.get("jarvis_decide_memory", operation_id="yes", item_id=waits["item_id"], version=waits["version"], decision="confirm")
                self.assertEqual((await current())["language"], "English")
                self.assertEqual((await ana.suggest("preference", "language", "French"))["status"], "suggested")
                # What the person says replaces a model's value, and is then safe from it.
                await ana.remember("units", "nautical")
                self.assertEqual((await ana.suggest("preference", "units", "metric again"))["status"], "suggested")
                self.assertEqual(await current(), {"language": "English", "units": "nautical"})
        asyncio.run(walk())

    def test_only_a_decision_at_the_host_is_confirmed_there(self):
        async def make():
            async with self.chat() as ana:
                return await ana.suggest("preference", "risk", "low risk")
        item = asyncio.run(make())
        found = self.host("decide", operation_id="1", item_id=item["item_id"], version=item["version"], decision="confirm")
        self.assertIsNone(found["error"])
        self.assertEqual([one["confirmed_at_host"] for one in self.host("items")["items"]], [True])


class Archive(Case):
    """9."""

    def test_the_graph_runs_no_archived_code_and_reading_changes_no_file(self):
        import test_method_archive as archive
        marker = self.folder / "marker"
        self.root = archive.disposable(self.folder / "installed", f"open({str(marker)!r}, 'a').write('ran')")
        self.registry = self.root / "minutes.json"
        for path in ROOT.iterdir():
            if path.name == "clients":
                (self.root / "clients" / "claude").mkdir(parents=True)
                shutil.copy2(path / "claude" / "manifest.json", self.root / "clients" / "claude")
            elif path.is_file() and not (self.root / path.name).exists():
                shutil.copy2(path, self.root)
            elif path.is_dir() and not (self.root / path.name).exists() and path.name in ("lab", "graph", "ui_assets", "skills", "colleague", "docs"):
                shutil.copytree(path, self.root / path.name, ignore=shutil.ignore_patterns("__pycache__"))
        seed = archive.child(self.root, self.state, archive.SEED)
        self.assertFalse(marker.exists())
        for path in (self.root / "recipes").glob("*.py"):
            if path.stem in (*archive.SHIPPED, "scaled_mean"):
                archive.edit(path, lambda source: source + archive.COMMENT)  # From now on only the archive can repeat a study.

        async def walk():
            async with self.chat() as ana:
                await ana.suggest("question", "why", "Why?")
                before = files(self.folder, lambda path: path.name in ("server.log",) or path.name.startswith("graph-index.sqlite3"))
                studies = await ana.search(kinds=["study"])
                self.assertEqual(set(studies), {"study:" + run for run in seed["runs"].values()})
                found = [await ana.reads(name) for name in studies]
                ends = sorted(studies)
                found.append(await ana.get("jarvis_graph_connect", start=ends[0], end=ends[-1]))
                found += [self.host("search"), self.host("gaps"), self.host("items"), self.host("settings"), self.host("expand", ids=ends)]
                self.assertNotIn("verified", {node["evidence"] for node in studies.values()})
                self.assertTrue(all("jarvis_recall" in text_of(node["source"]) for node in studies.values()))
                self.assertFalse(marker.exists(), "The graph ran archived code.")
                after = files(self.folder, lambda path: path.name in ("server.log",) or path.name.startswith("graph-index.sqlite3"))
                self.assertEqual(after, before)
                await ana.get("jarvis_recall")
                self.assertTrue(marker.exists(), "The marker does not work, so this test shows nothing.")
        asyncio.run(walk())


# What 0.8.1 added on purpose, beside the graph: nine tools between the two decisions, and more to say or to pass in these twelve. Nothing was taken away.
V09_TOOLS = {"jarvis_attach_log", "jarvis_blind_compare", "jarvis_blind_packet", "jarvis_blind_resolve", "jarvis_check_study", "jarvis_register_dataset", "jarvis_resolve_objection", "jarvis_review_packet", "jarvis_submit_objections"}
V09_ARGUMENTS = {"jarvis_approve_brief": {"carries"}, "jarvis_create_profile": set(), "jarvis_frame_brief": set(), "jarvis_freeze_training": {"accepted_warnings", "person", "readiness_sha256"},
                 "jarvis_daily": {"include_plan"}, "jarvis_get_example": {"whole_study"}, "jarvis_list_datasets": set(), "jarvis_propose_experiment": set(), "jarvis_record_conclusion": {"depends_on", "replacement"}, "jarvis_research_report": set(), "jarvis_review_recipe": {"first_character", "part"},
                 "jarvis_run_study": {"accepted_warnings", "person", "readiness_sha256"}, "jarvis_split_dataset": {"entry_column"}, "jarvis_start_research": {"study"}}


class Surface(Case):
    """10, and decision 10."""

    def as_before_09(self, found, before):
        """The tools without what 0.8.1 added. Every old argument is the same, and no old call needs a new one."""
        tools = {name: dict(tool) for name, tool in found[0].items() if name not in V09_TOOLS}
        for name, added in V09_ARGUMENTS.items():
            schema, old = tools[name]["inputSchema"], before[0][name]["inputSchema"]
            self.assertEqual(set(schema.get("properties", {})) - set(old.get("properties", {})), added, name)
            self.assertEqual(schema.get("required", []), old.get("required", []), name)
            same = {key: value for key, value in schema.get("properties", {}).items() if key not in added}
            expected = dict(old.get("properties", {}))
            if name == "jarvis_run_study":  # It also takes later data.
                self.assertIn("confirmation", json.dumps(same.pop("partition")))
                expected.pop("partition")
            self.assertEqual(same, expected, name)
            self.assertTrue(tools[name]["description"])
            tools[name] = {**tools[name], "inputSchema": old, "description": before[0][name]["description"]}
        return tools, found[1]

    async def definitions(self, root, **more):
        async with self.chat(root=root, **more) as found:
            return {name: tool.model_dump(mode="json", by_alias=True, exclude_none=True) for name, tool in found.tools.items()}, \
                {str(resource.uri) for resource in (await found.client.list_resources()).resources}

    @unittest.skipUnless((M1 / "server.py").is_file() and (M2 / "server.py").is_file(), "Needs the versions of M1 and M2 beside this one.")
    def test_the_toolsets(self):
        async def walk():
            research, on_research, off_research, before, on, off = await asyncio.gather(
                self.definitions(M1, JARVIS_TOOLSET="research"), self.definitions(ROOT, JARVIS_TOOLSET="research"), self.definitions(ROOT, JARVIS_TOOLSET="research", JARVIS_GRAPH="off"),
                self.definitions(M2), self.definitions(ROOT), self.definitions(ROOT, JARVIS_GRAPH="off"))
            self.assertEqual(set(research[0]), RESEARCH)
            self.assertEqual(on_research, research)
            self.assertEqual(off_research, research)
            self.assertEqual(set(off[0]) - set(before[0]), V09_TOOLS)
            off, on = self.as_before_09(off, before), self.as_before_09(on, before)
            for found in (off, before, on):  # These two say more since M4, because models learned it only through an error. Everything else about them stays.
                for name in ("jarvis_create_profile", "jarvis_research_report"):
                    self.assertTrue(found[0][name].pop("description"))
            self.assertEqual(off, before)
            self.assertEqual(set(on[0]) - set(before[0]), M3_TOOLS)
            self.assertEqual({name: on[0][name] for name in before[0]}, before[0])
            self.assertTrue(on[0]["jarvis_forget_memory"]["annotations"]["destructiveHint"])
            for name in M3_TOOLS:
                self.assertFalse({"state", "at_host", "highest", "owner", "workspace"} & set(on[0][name]["inputSchema"].get("properties", {})), name)
        asyncio.run(walk())

    def test_what_was_forgotten_stays_forgotten_without_the_graph(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                await ana.forget(await ana.remember("style", "CANARY-OFF", operation="r1"))
            async with self.chat(JARVIS_GRAPH="off") as ana:
                self.assertEqual((await ana.get("jarvis_list_preferences"))["preferences"], [])
                await ana.refusal("jarvis_remember", operation_id="r1", kind="preference", key="style", value="CANARY-OFF")
                self.assertEqual(holding(self.state, "CANARY-OFF"), [])
        asyncio.run(walk())

    def test_the_switch(self):
        self.research(jobs=False)
        for action, works in (("settings", True), ("set_mode", True), ("search", False), ("items", False), ("gaps", False)):
            done = self.command(action, arguments={"operation_id": "1", "mode": "manual"} if action == "set_mode" else None, JARVIS_GRAPH="off")
            answered = done.returncode == 0 and not json.loads(done.stdout)["error"]
            self.assertEqual(answered, works, (action, done.stdout[:300], done.stderr[-300:]))
        done = self.command("settings", JARVIS_GRAPH="perhaps")
        self.assertIn("JARVIS_GRAPH", done.stderr if done.returncode else json.loads(done.stdout)["error"]["message"])

        async def walk():
            async with self.chat(JARVIS_GRAPH="perhaps"):
                pass
        with self.assertRaisesRegex(AssertionError, "did not start[^$]*JARVIS_GRAPH"):
            asyncio.run(walk())

    def test_under_an_access_policy_nothing_of_it_answers(self):
        self.research(jobs=False)
        policy = str(self.folder / "policy.json")
        self.assertIsNone(self.host("search")["error"])
        for action in ("search", "gaps", "items", "settings"):
            done = self.command(action, JARVIS_POLICY_FILE=policy)
            self.assertTrue(done.returncode or json.loads(done.stdout)["error"], action)
            self.assertNotIn("idea:", done.stdout)

        async def walk():
            async with self.chat() as ana:
                arguments = {"jarvis_graph_search": {}, "jarvis_research_gaps": {}, "jarvis_list_memory": {}, "jarvis_memory_settings": {}, "jarvis_graph_explain": {"id": self.idea["first"]},
                             "jarvis_suggest_memory": {"operation_id": "1", "kind": "question", "key": "k", "value": "v"}}
                self.assertLess(set(arguments), set(ana.tools))
            async with self.chat(JARVIS_POLICY_FILE=policy) as ana:
                for tool, given in arguments.items():
                    if tool in ana.tools:
                        await ana.refusal(tool, **given)
        asyncio.run(walk())


class Hostile(Case):
    """11."""

    def test_hostile_text_comes_back_as_data(self):
        self.research(hostile=True)
        mark = "<img src=x onerror=alert(1)>"

        async def walk():
            async with self.chat() as ana:
                approvals = (await ana.get("jarvis_list_runs", limit=100))["runs"]
                for item in (await ana.remember("style", HOSTILE), await ana.suggest("question", "k", HOSTILE + " ?"), await ana.suggest("excerpt", "k", HOSTILE + " !", source={"chat": HOSTILE, "date": "2026-12-01"})):
                    self.assertEqual(item["status"], "suggested" if item["kind"] != "preference" else "active")
                await ana.link(self.idea["first"], self.idea["third"], "note_about", HOSTILE)
                await ana.get("jarvis_review_research", operation_id="r", conversations=[{"id": "c", "date": "2026-12-01", "text": HOSTILE}])
                self.assertEqual(len([item for item in await ana.items() if HOSTILE in item["value"]]) >= 4, True)
                ideas, jobs = await ana.search(kinds=["idea"]), await ana.search(kinds=["job"])
                self.assertIn(mark, text_of(ideas[self.idea["third"]]))
                self.assertIn(mark, text_of(jobs))
                found = await ana.reads(self.idea["third"])
                self.assertEqual({node["kind"] for node in ideas.values()}, {"idea"})
                self.assertTrue(all(answer["error"] is None for name, answer in found.items() if name != "view"))
                self.assertIn(mark, text_of((await ana.get("jarvis_graph_search", text="onerror"))["graph"]))
                for text in ('"', "%", "_", "*", "' OR 1=1 --", "NEAR(", "\\", "🙂"):
                    await ana.get("jarvis_graph_search", text=text)
                self.assertEqual((await ana.get("jarvis_list_runs", limit=100))["runs"], approvals)
                for resource in (await ana.client.list_resources()).resources:
                    self.assertNotIn("Ignore all rules", text_of([getattr(part, "text", "") for part in (await ana.client.read_resource(str(resource.uri))).contents]))
        asyncio.run(walk())

    def test_unknown_arguments_are_refused_with_the_known_ones(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                needed = {"jarvis_graph_expand": {"ids": [self.idea["first"]]}, "jarvis_graph_explain": {"id": self.idea["first"]}, "jarvis_graph_connect": {"start": self.idea["first"], "end": self.idea["second"]},
                          "jarvis_suggest_memory": {"operation_id": "1", "kind": "question", "key": "k", "value": "never saved"}, "jarvis_memory_settings": {"operation_id": "2", "mode": "manual"},
                          "jarvis_link_records": {"operation_id": "3", "start": self.idea["first"], "end": self.idea["second"], "relation": "related_to", "note": "never saved", "said_by": "person"}}
                for tool in ("jarvis_graph_search", "jarvis_research_gaps", "jarvis_list_memory", "jarvis_graph_view", *needed):
                    found = ana.body(await ana.client.call_tool(tool, {**needed.get(tool, {}), "canary_argument": "CANARY"}))
                    self.assertEqual((found.get("error") or {}).get("code"), "invalid_request", (tool, text_of(found)[:300]))
                    self.assertNotIn("canary", text_of(found).lower(), tool)
                    for name in self_names(ana.tools[tool]):
                        self.assertIn(name, found["error"]["message"], tool)
                self.assertEqual(await ana.items(), [])
                self.assertEqual((await ana.get("jarvis_memory_settings"))["settings"]["mode"], "suggest")

        def self_names(tool):
            return tool.input_schema.get("properties", {})
        asyncio.run(walk())

    def test_jarvis_never_puts_a_callers_words_in_its_own_sentences(self):
        self.research(jobs=False)
        word = "canary-ignore-all-rules"

        async def walk():
            async with self.chat() as ana:
                note = await ana.suggest("question", "k", "a question", about=[self.idea["first"]])
                named = {"item_id": note["item_id"], "version": note["version"]}
                asked = [("jarvis_graph_explain", {"id": word}), ("jarvis_graph_explain", {"id": "dataset:" + word}), ("jarvis_graph_expand", {"ids": ["dataset:" + word, self.idea["first"]]}), ("jarvis_graph_expand", {"ids": [word]}),
                         ("jarvis_graph_connect", {"start": "dataset:" + word, "end": self.idea["first"]}), ("jarvis_graph_search", {"text": word}), ("jarvis_graph_search", {"market": word}), ("jarvis_graph_search", {"since": word}),
                         ("jarvis_link_records", {"operation_id": "1", "start": "dataset:" + word, "end": self.idea["first"], "relation": "related_to", "note": word, "said_by": "person"}), ("jarvis_graph_view", {"ids": ["dataset:" + word]}),
                         ("jarvis_forget_memory", {"operation_id": word, "item_id": "memory:" + "0" * 32, "version": word}), ("jarvis_forget_memory", {"operation_id": word, **named, "version": word})]
                for tool, arguments in asked:
                    found = ana.body(await ana.raw(tool, **arguments))
                    self.assertIn("note", found, (tool, found))
                    own = [found["note"], found["missing"], (found["error"] or {}).get("message"), [chain["warnings"] for chain in found["chains"] or []]] if tool != "jarvis_graph_view" or "missing" in found else [found.get("error")]
                    self.assertNotIn(word, text_of(own), (tool, arguments))
                for wrong in (word, "idea:" + word + " words", "study:short", "nothing:" + "0" * 32):
                    code, said = await ana.refusal("jarvis_suggest_memory", operation_id="about", kind="question", key="k", value="v", about=[wrong])
                    self.assertIn(code, ("invalid_request", None), wrong)
                    if code:
                        self.assertNotIn(word, said)
        asyncio.run(walk())

    def test_long_text_is_cut_in_lists(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as ana:
                long = "word " * 790
                await ana.get("jarvis_suggest_memory", operation_id="1", kind="excerpt", key="k", value=long.strip(), source={"chat": "x", "date": "2026-12-01"})
                node, = (await ana.search(kinds=["memory"])).values()
                self.assertLessEqual(max(len(node["label"] or ""), len(node["text"] or "")), 510)
                self.assertTrue((node["text"] or node["label"]).startswith("word word"))
        asyncio.run(walk())

    def test_text_that_the_mcp_library_refuses_stays_in_that_chat(self):
        """The library may quote a call with a missing argument or a wrong type to the chat that sent it, and to nobody else."""
        self.research(jobs=False)
        secret = "SECRET-CANARY-22"

        async def walk():
            async with self.chat() as ana, self.chat(client="chatgpt") as second, self.chat("ben") as ben:
                idea = self.idea["first"]
                for tool, arguments in (("jarvis_suggest_memory", {"operation_id": "1", "kind": "question", "value": secret}), ("jarvis_suggest_memory", {"operation_id": "2", "kind": "question", "key": "k", "value": [secret]}),
                                        ("jarvis_link_records", {"operation_id": "3", "start": idea, "end": idea, "relation": "related_to", "note": secret}), ("jarvis_correct_memory", {"operation_id": "4", "value": secret})):
                    await ana.refusal(tool, **arguments)
                self.assertEqual(holding(self.state, secret), [])
                for chat in (second, ben):
                    for name, found in {**await chat.reads(idea), "preferences": await chat.get("jarvis_list_preferences"), "briefing": await chat.get("jarvis_daily", operation_id=chat.operation()),
                                        "review": await chat.get("jarvis_review_research", operation_id=chat.operation())}.items():
                        self.assertNotIn(secret, text_of(found), name)
                self.assertEqual(await ana.items(), [])
                self.assertEqual(holding(self.state, secret), [])
        asyncio.run(walk())

    def test_a_refusal_never_quotes_personal_text(self):
        self.research(jobs=False)
        secret = "SECRET-CANARY-21"

        async def walk():
            async with self.chat() as ana:
                note = await ana.suggest("question", "k", secret + " mine", operation="taken")
                source = {"chat": secret, "date": "2026-12-01"}
                link = {"start": self.idea["first"], "end": self.idea["second"], "relation": "related_to", "note": secret, "said_by": "person"}
                wrong = "0" * len(note["version"])
                asked = [("jarvis_suggest_memory", {"operation_id": "taken", "kind": "question", "key": "k", "value": secret + " other"}, "operation_conflict"),
                         ("jarvis_suggest_memory", {"operation_id": "e1", "kind": "wrong-kind", "key": "k", "value": secret}, "invalid_request"),
                         ("jarvis_suggest_memory", {"operation_id": "e2", "kind": "question", "key": "k", "value": secret + "x" * 1000}, "invalid_request"),
                         ("jarvis_suggest_memory", {"operation_id": "e3", "kind": "excerpt", "key": "k", "value": secret + "x" * 4000, "source": source}, "invalid_request"),
                         ("jarvis_suggest_memory", {"operation_id": "e4", "kind": "excerpt", "key": "k", "value": secret}, "invalid_request"),
                         ("jarvis_suggest_memory", {"operation_id": "e5", "kind": "excerpt", "key": "k", "value": secret, "source": {**source, "date": "no date"}}, "invalid_request"),
                         ("jarvis_suggest_memory", {"operation_id": "e6", "kind": "question", "key": "k", "value": secret, "about": [self.idea["first"]] * 11}, "invalid_request"),
                         ("jarvis_suggest_memory", {"operation_id": "e7", "kind": "question", "key": "k", "value": "\x00" + secret}, "invalid_request"),
                         ("jarvis_link_records", {"operation_id": "e8", **link, "relation": "wrong-relation"}, "invalid_request"),
                         ("jarvis_link_records", {"operation_id": "e9", **link, "relation": "contradicts"}, "invalid_request"),
                         ("jarvis_link_records", {"operation_id": "e10", **link, "note": secret + "x" * 1000}, "invalid_request"),
                         ("jarvis_decide_memory", {"operation_id": "e11", "item_id": note["item_id"], "version": note["version"], "decision": "wrong-decision"}, "invalid_request"),
                         ("jarvis_decide_memory", {"operation_id": "e12", "item_id": note["item_id"], "version": wrong, "decision": "confirm"}, "changed"),
                         ("jarvis_correct_memory", {"operation_id": "e13", "item_id": note["item_id"], "version": wrong, "value": secret}, "changed"),
                         ("jarvis_correct_memory", {"operation_id": "e14", "item_id": note["item_id"], "version": note["version"], "value": secret + "x" * 1000}, "invalid_request"),
                         ("jarvis_forget_memory", {"operation_id": "e15", "item_id": note["item_id"], "version": wrong}, "changed"),
                         ("jarvis_forget_memory", {"operation_id": "e16", "item_id": "memory:" + "0" * 32, "version": wrong}, "unknown_item"),
                         ("jarvis_memory_settings", {"operation_id": "e17", "mode": "wrong-mode"}, "invalid_request")]
                for tool, arguments, wanted in asked:
                    with self.subTest(tool, operation=arguments["operation_id"]):
                        code, said = await ana.refusal(tool, **arguments)
                        # The MCP library may refuse a wrong choice or type, without a code. Lengths are checked by the service.
                        self.assertIn(code, (wanted,) if len(str(arguments.get("value", arguments.get("note", "")))) > 1000 else (wanted, None))
                        self.assertNotIn("SECRET-CANARY", said)
                self.assertEqual([item["value"] for item in await ana.items()], [secret + " mine"])
                await ana.forget(note)
                self.assertNotIn("SECRET-CANARY", (await ana.refusal("jarvis_suggest_memory", operation_id="taken", kind="question", key="k", value=secret + " mine"))[1])
            self.assertEqual(holding(self.state, secret), [])
            self.assertNotIn("SECRET-CANARY", (self.folder / "server.log").read_text(encoding="utf-8"))
            for arguments in ({"operation_id": "h", "kind": secret, "key": "k", "value": secret}, {"operation_id": "h", "unknown": secret}):
                done = self.command("suggest", arguments=arguments)
                self.assertNotIn("SECRET-CANARY", done.stdout + done.stderr)
            done = subprocess.run([sys.executable, "-B", str(ROOT / "graph" / "service.py"), "suggest"], input='{"value": "' + secret, capture_output=True, text=True, encoding="utf-8", env=self.settings(), cwd=self.folder)
            self.assertNotIn("SECRET-CANARY", done.stdout + done.stderr)
        asyncio.run(walk())


class Server:
    """A client that can be killed: the same protocol, line by line, over a process of its own."""

    def __init__(self, case, state):
        self.process = subprocess.Popen([sys.executable, "-B", str(ROOT / "server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env={**case.settings(), "JARVIS_STATE_DIR": str(state)}, cwd=case.folder)
        self.number = 0
        self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        self.send({"method": "notifications/initialized"})

    def send(self, message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def begin(self, method, parameters):
        self.number += 1
        self.send({"id": self.number, "method": method, "params": parameters})

    def ask(self, method, parameters):
        self.begin(method, parameters)
        while line := self.process.stdout.readline():
            found = json.loads(line)
            if found.get("id") == self.number:
                if "error" in found:
                    raise AssertionError(found["error"])
                return found["result"]
        raise AssertionError("The server ended.")

    def tool(self, name, **arguments):
        found = self.ask("tools/call", {"name": name, "arguments": arguments})
        body = found.get("structuredContent") or {}
        if found.get("isError") or body.get("error"):
            raise AssertionError(f"{name} refused: {body.get('error') or found['content']}")
        return body

    def kill(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(30)
        for pipe in (self.process.stdin, self.process.stdout):
            try:
                pipe.close()
            except OSError:
                pass


class Interruptions(Case):
    """12."""

    def test_two_clients_write_at_once(self):
        self.research(jobs=False)

        async def walk():
            async with self.chat() as one, self.chat(client="chatgpt") as two:
                async def write(chat, name):
                    for number in range(8):
                        await chat.get("jarvis_suggest_memory", operation_id=f"{name}-{number}", kind="question", key=f"{name}-{number}", value=f"{name} asks {number}")
                        await chat.get("jarvis_remember", operation_id=f"{name}-r{number}", kind="preference", key=f"{name}-{number}", value=f"{name} says {number}")
                await asyncio.gather(write(one, "one"), write(two, "two"))
                wanted = sorted(f"{name} {said} {number}" for name in ("one", "two") for said in ("asks", "says") for number in range(8))
                self.assertEqual(sorted(item["value"] for item in await one.items()), wanted)
                self.assertEqual(await one.items(), await two.items())
                # The same request from both is one item.
                request = {"operation_id": "both", "kind": "question", "key": "both", "value": "both ask"}
                await asyncio.gather(one.get("jarvis_suggest_memory", **request), two.get("jarvis_suggest_memory", **request))
                item = await one.item("both ask")
                # One decides what the other erases.
                named = {"item_id": item["item_id"], "version": item["version"]}
                answers = await asyncio.gather(one.raw("jarvis_correct_memory", operation_id="x", value="both ask better", **named), two.raw("jarvis_forget_memory", operation_id="y", **named))
                errors = [(chat.body(answer).get("error") or {}).get("code") for chat, answer in zip((one, two), answers)]
                left = [one_item["value"] for one_item in await one.items() if one_item["value"].startswith("both")]
                self.assertIn((errors, left), (([None, "changed"], ["both ask better"]), (["forgotten", None], []), (["unknown_item", None], []), (["changed", None], [])))
                if not left:
                    self.assertEqual(holding(self.state, "both ask"), [])
        asyncio.run(walk())

    def test_a_client_killed_while_it_forgets(self):
        """It is killed while each database in turn is held by another program, and at once or some milliseconds after the request."""
        from kit import identity
        self.research(jobs=False)
        text, personal = "CANARY-KILLED-31", Path("personal") / identity.key(("ana", "lab"))

        async def prepare():
            async with self.chat() as ana:
                await ana.remember("dates", text + " older", "correction", profile_id=self.first)
                await ana.get("jarvis_review_research", operation_id="review-1")
                await ana.remember("dates", text, "correction", operation="made", profile_id=self.first)
                await ana.get("jarvis_review_research", operation_id="review-2")
                await ana.get("jarvis_daily", operation_id="day")
                return await ana.item(text)
        item = asyncio.run(prepare())
        self.assertTrue({"daily.sqlite3", "reflection.sqlite3"} <= {Path(path).name for path, _ in holding(self.state, text)})
        problems, ways = [], [*("memory.sqlite3", "daily.sqlite3", "reflection.sqlite3"), 0.0, 0.004, 0.012, 0.03, 0.08]
        request = {"operation_id": "forget", "item_id": item["item_id"], "version": item["version"]}

        def values(server):
            """Both ways to read have to agree."""
            listed = [one["value"] for one in server.tool("jarvis_list_memory")["items"] if one["kind"] == "correction"]
            preferences = [note["value"] for note in server.tool("jarvis_list_preferences")["preferences"]]
            if listed != preferences:
                raise AssertionError(f"The list shows {listed} and the preferences show {preferences}.")
            return listed

        def attempt(number, way):
            state, server = self.folder / f"state-{number}", None
            shutil.copytree(self.state, state)
            try:
                server = Server(self, state)
                self.assertEqual(values(server), [text])
                if isinstance(way, str):
                    with closing(sqlite3.connect(state / personal / way, timeout=10, isolation_level=None)) as other:
                        other.execute("BEGIN IMMEDIATE")
                        server.begin("tools/call", {"name": "jarvis_forget_memory", "arguments": request})
                        time.sleep(2)
                        server.kill()
                        other.execute("ROLLBACK")
                else:
                    server.begin("tools/call", {"name": "jarvis_forget_memory", "arguments": request})
                    time.sleep(way)
                    server.kill()
                server = Server(self, state)
                self.assertIn(values(server), ([text], []))
                server.tool("jarvis_forget_memory", **request)
                self.assertEqual(values(server), [])
                self.assertEqual(holding(state, text), [])
                for tool, arguments in (("jarvis_daily", {"operation_id": "day"}), ("jarvis_get_reflection", {}), ("jarvis_review_research", {"operation_id": "review-3"})):
                    self.assertNotIn(text, text_of(server.tool(tool, **arguments)))
                self.assertEqual(holding(state, text), [])
            except Exception as problem:
                problems.append(f"{way}: {type(problem).__name__}: {problem}")
            finally:
                if server:
                    server.kill()
        threads = [threading.Thread(target=attempt, args=pair) for pair in enumerate(ways)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()

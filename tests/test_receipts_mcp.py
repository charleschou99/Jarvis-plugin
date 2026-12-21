"""Claim-receipt tools behind JARVIS_RECEIPTS, through the real stdio server.

Off (anything but "1" or "true", case and surrounding spaces ignored): the same 39 tools,
the same instructions, and none of the receipt modules imported. On: 21 more tools, so a
researcher who never opens a command line can do every step from chat: propose and approve
a data file, divide and read it, record calculations written in chat, run the blind second
check, propose and approve saved sources and quote them, record opinions, build a page and
ask the researcher to decide on the review page.

Every call goes through ``ReceiptsHarness``: read-only tools leave every state file
unchanged, each write tool may change only its own stores and add rows only to its own
authority tables, and a refused call changes no state file at all. File paths are fenced to
the Jarvis folder. Every session gets a temporary home folder, so nothing is ever created
in the real user's home or Documents.
"""
import asyncio
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
from zipfile import ZipFile

from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "behavior_tests"))
sys.path.insert(0, str(ROOT))
from test_authority_mcp import (  # noqa: E402
    CLAIM, EXPECTED_STORES as BASE_TOOLS, bucket as base_bucket, error_text, file_hashes, payload_of,
    read_only_hint,
)
from claim_fixtures import (  # noqa: E402
    COUNT_DEFINITION, DATASET, DTE_DEFINITION, NOTICE_EXCERPT, PRIMARY_VALUES, TICK_EXCERPT, TRAINING_THROUGH,
)
from kit.calc_programs import CONTRACT  # noqa: E402
from kit.page import LEGEND  # noqa: E402


FIXTURES = ROOT / "behavior_tests" / "fixtures" / "receipts"
REVIEWER = "Researcher (synthetic test)"
SECOND_CHECK = "Second check (synthetic test)"
UNIQUE = [{"check": "unique_key", "columns": ["date", "contract_id"]}]
# name: (readOnlyHint, state buckets it may change, authority tables it may add to)
NEW_TOOLS = {
    "jarvis_receipts_guide": (True, frozenset(), frozenset()),
    "jarvis_propose_dataset": (False, frozenset({"dataset_proposals"}), frozenset()),
    "jarvis_get_dataset_proposal": (True, frozenset(), frozenset()),
    "jarvis_approve_dataset": (False, frozenset({"dataset_proposals", "journal"}), frozenset({"approvals"})),
    "jarvis_read_partition": (False, frozenset({"journal"}), frozenset({"exploration_reads"})),
    "jarvis_freeze_exploration": (False, frozenset({"journal"}), frozenset({"exploration_freezes"})),
    "jarvis_record_computed_claim": (False, frozenset({"journal", "claims"}), frozenset({"computed"})),
    "jarvis_propose_source": (False, frozenset({"source_proposals"}), frozenset()),
    "jarvis_get_source_proposal": (True, frozenset(), frozenset()),
    "jarvis_approve_source": (False, frozenset({"source_proposals", "journal"}), frozenset({"source_approvals"})),
    "jarvis_record_sourced_claim": (False, frozenset({"journal", "claims"}), frozenset()),
    "jarvis_record_judgment": (False, frozenset({"journal"}), frozenset()),
    "jarvis_list_claims": (True, frozenset(), frozenset()),
    "jarvis_regenerate_claim": (False, frozenset({"journal"}), frozenset({"regenerations"})),
    "jarvis_issue_recompute_packet": (False, frozenset({"journal"}), frozenset()),
    "jarvis_submit_recompute": (False, frozenset({"journal", "claims"}), frozenset({"attempts", "regenerations"})),
    "jarvis_recompute_status": (True, frozenset(), frozenset()),
    "jarvis_check_document": (True, frozenset(), frozenset()),
    "jarvis_build_document": (True, frozenset(), frozenset()),
    "jarvis_request_signoff": (False, frozenset({"journal"}), frozenset()),
    "jarvis_signoff_status": (True, frozenset(), frozenset()),
}
ALL_TOOLS = {**{name: (readonly, stores, frozenset()) for name, (readonly, stores) in BASE_TOOLS.items()},
             **NEW_TOOLS}
NEW_MODULES = ("receipt_tools", "kit.dataset_proposals", "kit.exploration", "kit.receipts", "kit.recompute",
               "kit.refusals", "kit.calc_programs", "kit.plain_words", "kit.source_approvals", "kit.page",
               "kit.signoff")
BUNDLED_FILES = ("receipt_tools.py", "kit/calc_programs.py", "kit/dataset_proposals.py", "kit/exploration.py",
                 "kit/plain_words.py", "kit/program_identity.py", "kit/receipts.py", "kit/recompute.py",
                 "kit/refusals.py", "kit/page.py", "kit/signoff.py", "kit/signoff_page.py",
                 "kit/script_constants.py", "kit/source_approvals.py")
OFF_VALUES = (None, "", "0", "false", "yes", "on", "${user_config.receipts}")
ON_VALUES = ("1", "true", "TRUE", " True ", " 1")

# A calculation written in chat, and a second one written separately from the definitions.
PRIMARY = '''
from datetime import date

def compute(inputs):
    last, expiry = {}, {}
    for row in inputs["contracts"]:
        traded = date.fromisoformat(row["date"])
        last[row["contract_id"]] = max(last.get(row["contract_id"], traded), traded)
        expiry[row["contract_id"]] = date.fromisoformat(row["expiry"])
    days = [(expiry[c] - last[c]).days for c in last]
    return {"contract_count": len(days), "mean_dte": sum(days) / len(days)}
'''
SECOND = '''
import statistics
from datetime import datetime

def compute(inputs):
    by_contract = {}
    for record in inputs["contracts"]:
        by_contract.setdefault(record["contract_id"], []).append(record)
    gaps = []
    for name, records in by_contract.items():
        latest = max(datetime.strptime(r["date"], "%Y-%m-%d") for r in records)
        end = datetime.strptime(records[0]["expiry"], "%Y-%m-%d")
        gaps.append((end - latest).days)
    return {"mean_dte": statistics.fmean(gaps), "contract_count": len(by_contract)}
'''
# Counts the trade date as a day too: one more day per contract.
OFF_BY_ONE = '''
from datetime import date

def compute(inputs):
    spans = {}
    for row in inputs["contracts"]:
        inclusive = (date.fromisoformat(row["expiry"]) - date.fromisoformat(row["date"])).days + 1
        spans[row["contract_id"]] = min(spans.get(row["contract_id"], inclusive), inclusive)
    return {"mean_dte": sum(spans.values()) / len(spans)}
'''
HOSTILE = "def compute(inputs):\n    return {'evil': len(open('C:/x').read())}\n"
DRAFT_EXTRA = "Volume tripled to 900 lots last year.\nThe desk is profitable.\n"


def bucket(path):
    if path.startswith("dataset_proposals/"):
        return "dataset_proposals"
    if path.startswith("claims/"):
        return "claims"
    if path.startswith("source_proposals/"):
        return "source_proposals"
    return base_bucket(path)


def changed(before, after):
    found = {}
    for key in set(before) | set(after):
        if before.get(key) != after.get(key):
            found.setdefault(bucket(key), []).append(key)
    return found


def server_env(state, home, receipts=None, folder=None):
    """A minimal server environment. The home folder is always a temporary one: the stdio
    client would otherwise pass the real USERPROFILE/HOME through."""
    env = {"JARVIS_STATE_DIR": str(state), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "PYTHONDONTWRITEBYTECODE": "1", "USERPROFILE": str(home), "HOME": str(home),
           "JARVIS_SIGNOFF_BROWSER": "0"}
    for key in ("SYSTEMROOT", "WINDIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    if receipts is not None:
        env["JARVIS_RECEIPTS"] = receipts
    if folder is not None:
        env["JARVIS_RECEIPTS_DIR"] = str(folder)
    return env


def params(env, cwd, server=ROOT / "server.py"):
    return StdioServerParameters(command=sys.executable, args=["-B", str(server)], cwd=str(cwd), env=env)


async def all_tools(client):
    tools, cursor = [], None
    while True:
        page = await client.list_tools(cursor=cursor) if cursor else await client.list_tools()
        tools.extend(page.tools)
        cursor = getattr(page, "next_cursor", None) or getattr(page, "nextCursor", None)
        if not cursor:
            return tools


def plain(text, name):
    """A refusal's own message, without the SDK's "Error executing tool <name>: " prefix."""
    prefix = f"Error executing tool {name}: "
    return text[len(prefix):] if text.startswith(prefix) else text


def text_of(payload):
    """The text of a tool that returns a string (structured as {"result": str} or plain text)."""
    if isinstance(payload, dict) and isinstance(payload.get("result"), str):
        return payload["result"]
    return payload


def source_approvals(state):
    """Source approvals in the order they were recorded (their file names are random ids)."""
    folder = state / "source_proposals" / "approvals"
    files = sorted(folder.glob("approval-*.json"),
                   key=lambda p: json.loads(p.read_text(encoding="utf-8"))["approved_at"]) if folder.is_dir() else []
    return tuple((p.name, hashlib.sha256(p.read_bytes()).hexdigest()) for p in files)


def approvals(state):
    folder = state / "dataset_proposals" / "approvals"
    return tuple(sorted((p.name, hashlib.sha256(p.read_bytes()).hexdigest())
                        for p in folder.glob("approval-*.json"))) if folder.is_dir() else ()


def authority(state):
    """Every table or file a claim-receipt tool may add to only when its own row says so."""
    found = {}
    path = state / "journal.sqlite3"
    queries = {
        "runs": "SELECT id, action, status, parent FROM runs ORDER BY id",
        "dataset_freezes": "SELECT dataset_id, receipt FROM dataset_freezes ORDER BY dataset_id",
        "exploration_freezes": "SELECT dataset_id, record FROM exploration_freezes ORDER BY dataset_id",
        "exploration_reads": "SELECT read_id, record FROM exploration_reads ORDER BY seq",
        "computed": "SELECT claim_id, record FROM claim_receipts WHERE kind='computed' ORDER BY seq",
        "regenerations": "SELECT claim_id, record FROM claim_regenerations ORDER BY seq",
        "attempts": "SELECT claim_id, attempt, record FROM recompute_attempts ORDER BY seq",
    }
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) if path.is_file() else None
    try:
        for name, sql in queries.items():
            try:
                found[name] = tuple(map(tuple, connection.execute(sql))) if connection else ()
            except sqlite3.OperationalError:
                found[name] = ()
    finally:
        if connection:
            connection.close()
    for name in ("reviews.sqlite3", "interpretations.sqlite3"):
        target = state / name
        found[name] = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
    profiles = state / "profiles"
    found["profiles"] = tuple(sorted(p.relative_to(profiles).as_posix() for p in profiles.rglob("*.json"))) \
        if profiles.is_dir() else ()
    found["approvals"] = approvals(state)
    found["source_approvals"] = source_approvals(state)
    return found


class ReceiptsHarness:
    """Calls through one stdio session with a per-tool file and authority discipline."""

    def __init__(self, test, client, state):
        self.test, self.client, self.state = test, client, state

    async def call(self, name, arguments=None, *, error=False):
        arguments = arguments or {}
        readonly, allowed, may_add = ALL_TOOLS[name]
        before, held = file_hashes(self.state), authority(self.state)
        response = await self.client.call_tool(name, arguments)
        after, now_held = file_hashes(self.state), authority(self.state)
        buckets = changed(before, after)
        self.test.assertNotIn("other", buckets, (name, buckets))
        self.test.assertTrue(set(buckets) <= allowed, (name, sorted(buckets), sorted(allowed)))
        if readonly:
            self.test.assertEqual(before, after, (name, arguments))
        if name in NEW_TOOLS:
            for key in held:
                if key not in may_add:
                    self.test.assertEqual(held[key], now_held[key], (name, key))
                else:  # only additions: earlier rows stay exactly as they were
                    self.test.assertEqual(now_held[key][:len(held[key])], held[key], (name, key))
        self.test.assertEqual(response.is_error, error, (name, arguments, error_text(response)))
        if error:
            if name in NEW_TOOLS:
                self.test.assertEqual(before, after, (name, "a refused call changed state"))
                self.test.assertEqual(held, now_held, (name, "a refused call added authority"))
            return error_text(response)
        return payload_of(response)

    async def refused(self, name, arguments, reason):
        text = await self.call(name, arguments, error=True)
        self.test.assertIn(reason, text, (name, arguments))
        return text


class ReceiptsMcpTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="jarvis-receipts-mcp-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.work = self.root / "work"
        self.cwd = self.root / "cwd"
        self.home = self.root / "home"
        for folder in (self.work, self.cwd, self.home / "Documents"):
            folder.mkdir(parents=True)
        for item in FIXTURES.iterdir():
            shutil.copyfile(item, self.work / item.name)

    def env(self, receipts="true", folder=None, *, state=None, home=None):
        return server_env(state or self.state, home or self.home, receipts, folder)

    def run_session(self, env, body, server=ROOT / "server.py"):
        async def go():
            async with Client(params(env, self.cwd, server)) as client:
                return await body(client)
        return asyncio.run(go())

    # ------------------------------------------------------------------ shared steps

    async def approved_contracts(self, harness, csv_path="contracts_clean.csv"):
        """Propose, approve in chat, divide the clean contracts file; return a training reading."""
        proposed = await harness.call("jarvis_propose_dataset", {
            "dataset_id": DATASET, "kind": "observations", "source": "Synthetic desk", "version": "1",
            "csv_path": csv_path, "checks": UNIQUE})
        self.assertIsNotNone(proposed["plain_words"]["question"], proposed["plain_words"])
        await harness.call("jarvis_approve_dataset", {
            "proposal_id": proposed["proposal_id"], "proposal_sha256": proposed["proposal_sha256"],
            "answers": {flag["flag_id"]: "Fine for this synthetic note." for flag in proposed["flags"]},
            "reviewer": REVIEWER})
        await harness.call("jarvis_split_dataset", {"dataset_id": DATASET, "training_through": TRAINING_THROUGH})
        return await harness.call("jarvis_read_partition", {
            "dataset_id": DATASET, "role": "training", "purpose": "desk note"})

    async def approved_source(self, harness, capture_path, locator):
        """Propose a saved source, show it, and approve it in chat as the researcher would."""
        proposed = await harness.call("jarvis_propose_source", {"capture_path": capture_path, "locator": locator})
        self.assertEqual(proposed["flags"], [], proposed)
        words = proposed["plain_words"]
        self.assertIn("No warnings", words["headline"])
        self.assertTrue(words["question"].endswith("Do you approve it as a source that can be quoted?"))
        shown = await harness.call("jarvis_get_source_proposal", {"proposal_id": proposed["proposal_id"]})
        self.assertEqual(shown["proposal_sha256"], proposed["proposal_sha256"])
        approved = await harness.call("jarvis_approve_source", {
            "proposal_id": proposed["proposal_id"], "proposal_sha256": proposed["proposal_sha256"],
            "reviewer": REVIEWER})
        self.assertTrue(approved["plain_words"])
        shown = await harness.call("jarvis_get_source_proposal", {"proposal_id": proposed["proposal_id"]})
        self.assertEqual(shown["status"], "approved")
        return approved

    async def record(self, harness, claim_id, read_id, program=PRIMARY):
        arguments = {"claim_id": claim_id, "program": program, "inputs": {"contracts": read_id},
                     "definition": COUNT_DEFINITION if claim_id == "contract_count" else DTE_DEFINITION}
        if claim_id == "mean_dte":
            arguments["decimals"] = 1
        shown = await harness.call("jarvis_record_computed_claim", arguments)
        self.assert_hidden(shown)
        return shown

    def assert_hidden(self, shown):
        self.assertEqual(shown["kind"], "computed")
        self.assertIsNone(shown["value"], shown)
        self.assertIn("value_hidden", shown)
        self.assertNotIn("receipt_sha256", shown)

    # ------------------------------------------------------------------ switch

    def test_switch_matrix_tools_hints_and_instructions(self):
        async def listing(client):
            tools = await all_tools(client)
            names = [tool.name for tool in tools]
            self.assertEqual(len(names), len(set(names)))
            return {tool.name: read_only_hint(tool) for tool in tools}, len(tools), client.instructions

        off = {flag: self.run_session(self.env(flag), listing) for flag in OFF_VALUES}
        baseline = off[None]
        self.assertEqual(set(baseline[0]), set(BASE_TOOLS))
        self.assertEqual(baseline[1], 39)
        for name, (readonly, _) in BASE_TOOLS.items():
            self.assertEqual(baseline[0][name], readonly, name)
        for flag, result in off.items():
            self.assertEqual(result, baseline, flag)

        self.assertEqual(len(NEW_TOOLS), 21)
        for flag in ON_VALUES:
            tools, count, instructions = self.run_session(self.env(flag), listing)
            self.assertEqual(count, 60, flag)
            self.assertEqual(set(tools), set(ALL_TOOLS), flag)
            for name, (readonly, _, _) in ALL_TOOLS.items():
                self.assertEqual(tools[name], readonly, (flag, name))
            self.assertTrue(instructions.startswith(baseline[2]) and instructions != baseline[2], flag)
            for phrase in ("Read jarvis_receipts_guide", "never ask them to type a command",
                           "only the researcher approves it", "jarvis_approve_dataset",
                           "Call jarvis_freeze_exploration only after the researcher says",
                           "jarvis_approve_source only after their explicit yes"):
                self.assertIn(phrase, instructions, (flag, phrase))
        # Listing tools creates nothing: no state and no Jarvis folder.
        self.assertFalse(self.state.exists() and any(self.state.rglob("*")))
        self.assertFalse((self.home / "Documents" / "Jarvis").exists())

    def test_switch_off_imports_no_receipt_module(self):
        probe = (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import server\n"
            "from kit import engine\n"
            "from kit.datasets import DEMO_CUTOFF\n"
            "state = Path(sys.argv[2])\n"
            "engine.operate(state, 'list-datasets')\n"
            "engine.operate(state, 'split-dataset', dataset_id='synthetic-index-events',\n"
            "               training_through=DEMO_CUTOFF, date_column='date')\n"
            "server.jarvis_list_datasets()\n"
            "server.jarvis_recall()\n"
            f"print(json.dumps(sorted(m for m in {NEW_MODULES!r} if m in sys.modules)))\n"
        )
        seen = {}
        for flag in (None, "true"):
            env = {key: value for key, value in os.environ.items()
                   if key not in ("JARVIS_RECEIPTS", "JARVIS_RECEIPTS_DIR", "JARVIS_DATASETS_FILE")}
            env.update(JARVIS_STATE_DIR=str(self.state / str(flag)), PYTHONDONTWRITEBYTECODE="1",
                       USERPROFILE=str(self.home), HOME=str(self.home))
            if flag:
                env["JARVIS_RECEIPTS"] = flag
            done = subprocess.run([sys.executable, "-B", "-c", probe, str(ROOT), str(self.state / str(flag))],
                                  cwd=self.cwd, env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            seen[flag] = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(seen[None], [])
        # The probe can see the modules: with the switch on all of them are imported.
        self.assertEqual(seen["true"], sorted(NEW_MODULES))

    def test_bundle_and_client_settings_ship_the_switch(self):
        # The bundle is not tracked in git: build it here with the release builder.
        spec = importlib.util.spec_from_file_location("jarvis_claude_bundle_for_receipts",
                                                      ROOT / "clients" / "claude" / "build_bundle.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        bundle = builder.build(self.root / "built" / "jarvis.mcpb")
        unpacked = self.root / "bundle"
        with ZipFile(bundle) as archive:
            names = set(archive.namelist())
            manifest = json.loads(archive.read("manifest.json"))
            archive.extractall(unpacked)
        for name in BUNDLED_FILES:
            self.assertIn(name, names)
        source_manifest = json.loads((ROOT / "clients" / "claude" / "manifest.json").read_text(encoding="utf-8"))
        for found in (manifest, source_manifest):
            option = found["user_config"]["receipts"]
            self.assertEqual(option["type"], "boolean")
            self.assertIs(option["default"], False)
            self.assertEqual(found["server"]["mcp_config"]["env"]["JARVIS_RECEIPTS"], "${user_config.receipts}")
        plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["userConfig"]["receipts"]["type"], "boolean")
        self.assertIs(plugin["userConfig"]["receipts"]["default"], False)
        servers = json.loads((ROOT / "mcp.plugin.json").read_text(encoding="utf-8"))["mcpServers"]
        self.assertEqual(servers["jarvis"]["env"]["JARVIS_RECEIPTS"], "${user_config.receipts}")

        async def names_of(client):
            return {tool.name for tool in await all_tools(client)}

        server = unpacked / "server.py"
        on = self.run_session(self.env("true", state=self.root / "bundle-on"), names_of, server)
        off = self.run_session(self.env(None, state=self.root / "bundle-off"), names_of, server)
        unfilled = self.run_session(self.env("${user_config.receipts}", state=self.root / "bundle-raw"),
                                    names_of, server)
        self.assertEqual((len(on), on), (60, set(ALL_TOOLS)))
        self.assertEqual((len(off), off), (39, set(BASE_TOOLS)))
        self.assertEqual(unfilled, set(BASE_TOOLS))

    # ------------------------------------------------------------------ fence

    def test_path_fence_with_explicit_folder(self):
        outside = self.root / "outside.csv"
        shutil.copyfile(FIXTURES / "contracts_clean.csv", outside)
        proposal = {"dataset_id": DATASET, "kind": "observations", "source": "Synthetic", "version": "1"}
        links = []
        try:
            os.symlink(outside, self.work / "linked.csv")
            links += [str(self.work / "linked.csv"), "linked.csv"]
        except (OSError, NotImplementedError):
            pass
        if os.name == "nt":
            # A directory junction needs no privilege on Windows and is followed like a link.
            elsewhere = self.root / "elsewhere"
            elsewhere.mkdir()
            shutil.copyfile(outside, elsewhere / "outside.csv")
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.work / "jump"), str(elsewhere)],
                                  capture_output=True, text=True)
            if made.returncode == 0:
                links += [str(self.work / "jump" / "outside.csv"), "jump/outside.csv"]
        self.assertTrue(links, "no link could be made to test the fence")

        async def fenced(client):
            harness = ReceiptsHarness(self, client, self.state)
            attempts = [str(outside), "../outside.csv", str(self.work / ".." / "outside.csv"), "missing.csv",
                        str(self.work)] + links
            for path in attempts:
                text = await harness.refused("jarvis_propose_dataset", {**proposal, "csv_path": path}, "path_refused")
                self.assertTrue(plain(text, "jarvis_propose_dataset").startswith(
                    "Jarvis reads files only from your Jarvis folder"), text)
                self.assertTrue(text.rstrip().endswith("]"), text)
                await harness.refused("jarvis_record_sourced_claim", {
                    "claim_id": "notice", "locator": "fixture://notice", "excerpt": "Zephyr",
                    "capture_path": path}, "path_refused")
                await harness.refused("jarvis_propose_source", {
                    "locator": "fixture://notice", "capture_path": path}, "path_refused")
            guide = text_of(await harness.call("jarvis_receipts_guide"))
            self.assertIn(str(self.work), guide)
            inside = await harness.call("jarvis_propose_dataset", {**proposal, "csv_path": "contracts_clean.csv"})
            self.assertEqual(inside["status"], "proposed")
            await harness.refused("jarvis_record_sourced_claim", {
                "claim_id": "notice", "locator": "fixture://notice", "excerpt": NOTICE_EXCERPT,
                "capture_path": str(self.work / "listing_notice.txt")}, "source_not_approved")
            await self.approved_source(harness, str(self.work / "listing_notice.txt"), "fixture://notice")
            absolute = await harness.call("jarvis_record_sourced_claim", {
                "claim_id": "notice", "locator": "fixture://notice", "excerpt": NOTICE_EXCERPT,
                "capture_path": str(self.work / "listing_notice.txt")})
            self.assertEqual(absolute["kind"], "sourced")

        self.run_session(self.env("true", self.work), fenced)
        self.assertFalse((self.home / "Documents" / "Jarvis").exists())

    def test_path_fence_refuses_a_wrong_folder_setting_and_creates_nothing(self):
        missing = self.root / "missing-folder"
        proposal = {"dataset_id": DATASET, "kind": "observations", "source": "Synthetic", "version": "1"}

        async def refused(client):
            harness = ReceiptsHarness(self, client, self.state)
            guide = text_of(await harness.call("jarvis_receipts_guide"))
            self.assertIn("not usable", guide)
            self.assertIn("JARVIS_RECEIPTS_DIR", guide)
            for path in ("contracts_clean.csv", str(self.work / "contracts_clean.csv")):
                await harness.refused("jarvis_propose_dataset", {**proposal, "csv_path": path}, "path_refused")
                await harness.refused("jarvis_record_sourced_claim", {
                    "claim_id": "notice", "locator": "fixture://notice", "excerpt": NOTICE_EXCERPT,
                    "capture_path": path}, "path_refused")
                await harness.refused("jarvis_propose_source", {
                    "locator": "fixture://notice", "capture_path": path}, "path_refused")

        for setting in ("relative-folder", str(missing)):
            self.run_session(self.env("true", setting), refused)
        self.assertFalse(missing.exists())
        self.assertFalse((self.cwd / "relative-folder").exists())
        self.assertFalse((self.home / "Documents" / "Jarvis").exists())
        self.assertFalse((self.home / "Jarvis").exists())
        self.assertFalse(self.state.exists() and any(self.state.rglob("*")))

    def test_path_fence_default_folder_in_a_temporary_home(self):
        real = (Path.home() / "Documents" / "Jarvis", Path.home() / "Jarvis")
        real_before = [path.exists() for path in real]
        outside = self.root / "outside.csv"
        shutil.copyfile(FIXTURES / "contracts_clean.csv", outside)
        proposal = {"kind": "observations", "source": "Synthetic", "version": "1"}

        def default(home, folder, state):
            async def body(client):
                harness = ReceiptsHarness(self, client, state)
                self.assertFalse(folder.exists())
                guide = text_of(await harness.call("jarvis_receipts_guide"))
                self.assertTrue(folder.is_dir(), folder)
                self.assertIn(str(folder), guide)
                self.assertIn("{{label}}", guide)
                self.assertIn("[[label]]", guide)
                self.assertIn(CONTRACT, guide)
                shutil.copyfile(FIXTURES / "contracts_clean.csv", folder / "contracts_clean.csv")
                shutil.copyfile(FIXTURES / "listing_notice.txt", folder / "listing_notice.txt")
                for path in (str(outside), "../outside.csv", str(self.work / "contracts_clean.csv")):
                    await harness.refused("jarvis_propose_dataset", {
                        **proposal, "dataset_id": DATASET, "csv_path": path}, "path_refused")
                inside = await harness.call("jarvis_propose_dataset", {
                    **proposal, "dataset_id": DATASET, "csv_path": "contracts_clean.csv"})
                self.assertEqual(inside["status"], "proposed")
                absolute = await harness.call("jarvis_propose_dataset", {
                    **proposal, "dataset_id": DATASET, "csv_path": str(folder / "contracts_clean.csv")})
                self.assertEqual(absolute["sha256"], inside["sha256"])
                await self.approved_source(harness, "listing_notice.txt", "fixture://notice")
                quoted = await harness.call("jarvis_record_sourced_claim", {
                    "claim_id": "notice", "locator": "fixture://notice", "excerpt": NOTICE_EXCERPT,
                    "capture_path": "listing_notice.txt"})
                self.assertEqual(quoted["kind"], "sourced")
            return body

        # Unset, with a Documents folder: <home>/Documents/Jarvis, created on first need.
        self.run_session(self.env("true", state=self.root / "state-documents"),
                         default(self.home, self.home / "Documents" / "Jarvis", self.root / "state-documents"))
        self.assertFalse((self.home / "Jarvis").exists())
        # No Documents folder: <home>/Jarvis.
        bare = self.root / "bare-home"
        bare.mkdir()
        self.run_session(self.env("true", state=self.root / "state-bare", home=bare),
                         default(bare, bare / "Jarvis", self.root / "state-bare"))
        self.assertFalse((bare / "Documents").exists())
        # A client's unfilled placeholder behaves like unset; so does an empty value.
        for name, setting in (("placeholder", "${user_config.data_folder}"), ("empty", "")):
            home = self.root / ("home-" + name)
            (home / "Documents").mkdir(parents=True)
            state = self.root / ("state-" + name)
            self.run_session(self.env("true", setting, state=state, home=home),
                             default(home, home / "Documents" / "Jarvis", state))
            self.assertFalse((home / "Jarvis").exists())
        self.assertEqual([path.exists() for path in real], real_before)

    # ------------------------------------------------------------------ approval

    def test_signoff_is_asked_from_chat_and_never_answered_there(self):
        async def body(client):
            harness = ReceiptsHarness(self, client, self.state)
            proposed = await harness.call("jarvis_propose_dataset", {
                "dataset_id": DATASET, "kind": "observations", "source": "Synthetic desk", "version": "1",
                "csv_path": "contracts_clean.csv", "checks": UNIQUE})
            await harness.refused("jarvis_request_signoff", {"kind": "claim", "subject_id": "mean_dte"},
                                  "unknown_claim")
            asked = await harness.call("jarvis_request_signoff", {"kind": "dataset",
                                                                  "subject_id": proposed["proposal_id"]})
            text = json.dumps(asked)
            self.assertTrue(asked["url"].startswith("http://127.0.0.1:"), asked)
            self.assertNotIn("<", text)
            self.assertNotIn("token", text)
            self.assertIn("review page", asked["plain_words"])
            found = await harness.call("jarvis_signoff_status", {"request_id": asked["request_id"]})
            self.assertIsNone(found["decision"])
            self.assertNotIn("token", json.dumps(found))
            await harness.refused("jarvis_signoff_status", {"request_id": "ab" * 16}, "unknown_request")
            self.assertEqual(approvals(self.state), ())

        self.run_session(self.env("true", self.work), body)

    def test_dataset_approval_is_in_chat_and_disciplined(self):
        base = {"kind": "observations", "source": "Synthetic operator fixture", "version": "1"}

        async def body(client):
            harness = ReceiptsHarness(self, client, self.state)
            await harness.refused("jarvis_read_partition", {
                "dataset_id": "desk-prices", "role": "training", "purpose": "look"}, "unknown_dataset")
            await harness.refused("jarvis_get_dataset_proposal", {"proposal_id": "ab" * 16}, "unknown_proposal")
            await harness.refused("jarvis_propose_dataset", {**base, "dataset_id": "synthetic-index-events",
                                                             "csv_path": "contracts_clean.csv"}, "invalid_id")
            self.assertFalse(self.state.exists() and any(self.state.rglob("*")))

            warned = await harness.call("jarvis_propose_dataset", {
                **base, "dataset_id": "desk-prices", "csv_path": "prices_reused_id.csv"})
            words = warned["plain_words"]
            self.assertTrue(warned["flags"], warned)
            self.assertEqual([item["flag_id"] for item in words["warnings"]],
                             [flag["flag_id"] for flag in warned["flags"]])
            self.assertTrue(all(item["plain"] for item in words["warnings"]))
            self.assertEqual(words["blocking"], [])
            self.assertIsInstance(words["notes"], list)
            self.assertTrue(words["question"])
            self.assertIn("desk-prices", words["headline"])
            await harness.refused("jarvis_read_partition", {
                "dataset_id": "desk-prices", "role": "training", "purpose": "look"}, "unknown_dataset")
            await harness.refused("jarvis_split_dataset", {"dataset_id": "desk-prices",
                                                           "training_through": "2031-01-09"}, "desk-prices")

            answers = {flag["flag_id"]: "CYRN history before listing checked by hand." for flag in warned["flags"]}
            ids = {"proposal_id": warned["proposal_id"]}
            forged = "cd" * 32 if warned["proposal_sha256"] != "cd" * 32 else "ef" * 32
            for digest in (forged, warned["sha256"]):
                text = await harness.refused("jarvis_approve_dataset", {
                    **ids, "proposal_sha256": digest, "answers": answers, "reviewer": REVIEWER}, "hash_mismatch")
                self.assertTrue(plain(text, "jarvis_approve_dataset").startswith(
                    "The approval was for a different version"), text)
            digest = {**ids, "proposal_sha256": warned["proposal_sha256"]}
            await harness.refused("jarvis_approve_dataset", {**digest, "reviewer": REVIEWER}, "unacknowledged_flag")
            await harness.refused("jarvis_approve_dataset", {
                **digest, "answers": {key: "   " for key in answers}}, "unacknowledged_flag")
            await harness.refused("jarvis_approve_dataset", {
                **digest, "answers": {**answers, "forged-flag": CLAIM}}, "unknown_flag")
            await harness.refused("jarvis_approve_dataset", {**digest, "answers": answers, "reviewer": "  "},
                                  "invalid_reviewer")
            self.assertEqual(approvals(self.state), ())

            approved = await harness.call("jarvis_approve_dataset", {**digest, "answers": answers,
                                                                     "reviewer": REVIEWER})
            self.assertEqual(approved["evidence"], "proposal_approved")
            self.assertEqual(approved["reviewer"], REVIEWER)
            self.assertEqual(approved["acknowledged_flags"], answers)
            self.assertIn(REVIEWER, approved["plain_words"])
            stored = json.loads((self.state / "dataset_proposals" / "approvals" / "approval-desk-prices.json")
                                .read_text(encoding="utf-8"))
            self.assertEqual((stored["reviewer"], stored["acknowledged_flags"]), (REVIEWER, answers))
            self.assertEqual(stored["proposal_sha256"], warned["proposal_sha256"])
            shown = await harness.call("jarvis_get_dataset_proposal", ids)
            self.assertEqual(shown["status"], "approved")
            self.assertTrue(shown["plain_words"]["headline"].endswith("You approved it."))
            self.assertIsNone(shown["plain_words"]["question"])
            listed = await harness.call("jarvis_list_datasets", {})
            entry = next(item for item in listed["datasets"] if item["dataset_id"] == "desk-prices")
            self.assertEqual(entry["evidence"], "proposal_approved")

            violated = await harness.call("jarvis_propose_dataset", {
                **base, "dataset_id": "desk-duplicates", "csv_path": "contracts_duplicate_key.csv",
                "checks": UNIQUE})
            self.assertIn("violated", {item["status"] for item in violated["declared"]})
            self.assertIsNone(violated["plain_words"]["question"])
            self.assertTrue(violated["plain_words"]["blocking"])
            self.assertIn("cannot be approved", violated["plain_words"]["headline"])
            held = approvals(self.state)
            await harness.refused("jarvis_approve_dataset", {
                "proposal_id": violated["proposal_id"], "proposal_sha256": violated["proposal_sha256"],
                "answers": {flag["flag_id"]: CLAIM for flag in violated["flags"]}, "reviewer": REVIEWER},
                "declared_check_violated")
            self.assertEqual(approvals(self.state), held)
            await harness.refused("jarvis_read_partition", {
                "dataset_id": "desk-duplicates", "role": "training", "purpose": "look"}, "unknown_dataset")

        self.run_session(self.env("true", self.work), body)
        held = authority(self.state)
        self.assertEqual([name for name, _ in held["approvals"]], ["approval-desk-prices.json"])
        self.assertEqual(held["runs"], ())

    # ------------------------------------------------------------------ the whole flow

    def test_whole_flow_from_chat_only(self):
        folder = self.home / "Documents" / "Jarvis"

        async def body(client):
            harness = ReceiptsHarness(self, client, self.state)
            no_cli = AssertionError("the chat flow must not use a command line")
            with mock.patch("subprocess.run", side_effect=no_cli), \
                    mock.patch("subprocess.check_output", side_effect=no_cli), \
                    mock.patch("subprocess.call", side_effect=no_cli):
                return await self.chat_flow(harness, folder)

        built = self.run_session(self.env("true"), body)
        self.assertIn("holds **4** contracts", built)
        held = authority(self.state)
        self.assertEqual(held["runs"], ())
        self.assertEqual(held["dataset_freezes"], ())
        self.assertEqual([json.loads(row[1])["role"] for row in held["exploration_reads"]], ["training", "holdout"])
        self.assertEqual(len(held["exploration_freezes"]), 1)
        self.assertEqual([row[0] for row in held["computed"]], ["contract_count", "mean_dte"])
        self.assertEqual(sorted((row[0], row[1]) for row in held["attempts"]),
                         [("contract_count", 1), ("mean_dte", 1)])
        self.assertIsNone(held["reviews.sqlite3"])
        self.assertIsNone(held["interpretations.sqlite3"])
        self.assertEqual(held["profiles"], ())
        # Only programs behind a recorded claim or attempt are kept: the first and the second.
        self.assertEqual(len(list((self.state / "claims" / "programs").glob("*.py"))), 2)

    async def chat_flow(self, harness, folder):
        page = (FIXTURES / "page_clean.md").read_text(encoding="utf-8")
        # An empty Jarvis answers reads without writing anything.
        self.assertEqual(await harness.call("jarvis_list_claims", {}), {"claims": []})
        await harness.refused("jarvis_list_claims", {"claim_id": "missing"}, "unknown_claim")
        await harness.refused("jarvis_recompute_status", {"claim_id": "missing"}, "unknown_claim")
        await harness.refused("jarvis_build_document", {"source": page}, "unknown_claim")
        await harness.refused("jarvis_issue_recompute_packet", {"claim_ids": ["missing"]}, "unknown_claim")
        self.assertFalse(self.state.exists() and any(self.state.rglob("*")))

        guide = text_of(await harness.call("jarvis_receipts_guide"))
        self.assertIn(str(folder), guide)
        for name in ("contracts_clean.csv", "listing_notice.txt", "tick_notice.txt"):
            shutil.copyfile(FIXTURES / name, folder / name)

        proposed = await harness.call("jarvis_propose_dataset", {
            "dataset_id": DATASET, "kind": "observations", "source": "Synthetic desk", "version": "1",
            "csv_path": "contracts_clean.csv", "checks": UNIQUE})
        self.assertEqual(proposed["plain_words"]["warnings"], [])
        self.assertTrue(proposed["plain_words"]["question"])
        self.assertIn("jarvis_approve_dataset", proposed["researcher_next_step"])
        await harness.refused("jarvis_read_partition", {
            "dataset_id": DATASET, "role": "training", "purpose": "look"}, "unknown_dataset")
        await harness.call("jarvis_approve_dataset", {
            "proposal_id": proposed["proposal_id"], "proposal_sha256": proposed["proposal_sha256"]})
        await harness.call("jarvis_split_dataset", {"dataset_id": DATASET, "training_through": TRAINING_THROUGH})
        await harness.refused("jarvis_read_partition", {
            "dataset_id": DATASET, "role": "holdout", "purpose": "peek"}, "holdout_not_frozen")
        read = await harness.call("jarvis_read_partition", {
            "dataset_id": DATASET, "role": "training", "purpose": "count contracts", "preview_rows": 3})
        self.assertNotIn("rows", read)
        self.assertEqual(len(read["preview"]), 3)
        self.assertEqual(read["row_count"], 8)
        self.assertEqual(sorted(read["columns"]), ["close", "contract_id", "date", "expiry", "underlying"])
        self.assertTrue(read["plain_words"])
        read_id = read["read_id"]

        # Programs Jarvis refuses, or that fail, leave nothing behind.
        text = await harness.refused("jarvis_record_computed_claim", {
            "claim_id": "evil", "definition": "Reads a file.", "program": HOSTILE,
            "inputs": {"contracts": read_id}}, "program_refused")
        self.assertIn("line 2", text)
        for claim_id, program, reason, inputs in (
                ("broken", "def compute(inputs):\n    return {'broken': 1 / 0}\n", "script_failed", read_id),
                ("absent", "def compute(inputs):\n    return {'other': 1}\n", "value_missing", read_id),
                ("unread", "def compute(inputs):\n    return {'unread': 1}\n", "unknown_read", "ab" * 16)):
            await harness.refused("jarvis_record_computed_claim", {
                "claim_id": claim_id, "definition": "A refused calculation.", "program": program,
                "inputs": {"contracts": inputs}}, reason)

        count = await self.record(harness, "contract_count", read_id)
        dte = await self.record(harness, "mean_dte", read_id)
        self.assertEqual(count["grade"], "recorded")
        listed = await harness.call("jarvis_list_claims", {})
        for item in listed["claims"]:
            self.assert_hidden(item)
            self.assertTrue(item["plain_words"])
        await harness.refused("jarvis_record_computed_claim", {
            "claim_id": "mean_dte", "definition": DTE_DEFINITION, "program": SECOND,
            "inputs": {"contracts": read_id}}, "claim_exists")

        packet = await harness.call("jarvis_issue_recompute_packet", {"claim_ids": ["contract_count", "mean_dte"]})
        self.assertEqual(packet["contract"], CONTRACT)
        dumped = json.dumps(packet)
        for forbidden in ('"value"', '"read_id"', '"script_sha256"', dte["script_sha256"], read_id, "25.5"):
            self.assertNotIn(forbidden, dumped)
        for claim_id in ("contract_count", "mean_dte"):
            status = await harness.call("jarvis_recompute_status", {"claim_id": claim_id})
            self.assertEqual((status["state"], status["attempts"]), ("pending", []))
        ids = {"packet_id": packet["packet_id"], "checked_by": SECOND_CHECK}
        await harness.refused("jarvis_submit_recompute", {**ids, "claim_id": "mean_dte", "program": PRIMARY},
                              "primary_script_reused")
        await harness.refused("jarvis_submit_recompute", {**ids, "claim_id": "mean_dte", "program": HOSTILE},
                              "program_refused")
        for claim_id in ("contract_count", "mean_dte"):
            agreed = await harness.call("jarvis_submit_recompute", {**ids, "claim_id": claim_id, "program": SECOND})
            self.assertEqual((agreed["outcome"], agreed["state"], agreed["grade"]), ("agreed", "agreed", "recalculated"))
            self.assertTrue(agreed["plain_words"].startswith("Recalculated"), agreed["plain_words"])
            self.assertIn("No person has signed it", agreed["plain_words"])
        listed = await harness.call("jarvis_list_claims", {})
        values = {item["claim_id"]: item for item in listed["claims"]}
        for claim_id, value in PRIMARY_VALUES.items():
            self.assertEqual(values[claim_id]["value"], value)
            self.assertEqual(values[claim_id]["grade"], "recalculated")
            self.assertNotIn("value_hidden", values[claim_id])
            self.assertIn("receipt_sha256", values[claim_id])
            self.assertEqual(values[claim_id]["findings"], [])

        await harness.call("jarvis_record_sourced_claim", {
            "claim_id": "split_rule", "locator": "jarvis:split/" + DATASET, "excerpt": '"kind":"chronological"'})
        await harness.refused("jarvis_record_sourced_claim", {
            "claim_id": "listing_notice", "locator": "fixture://zephyr-quorum/circular",
            "capture_path": "listing_notice.txt", "excerpt": NOTICE_EXCERPT}, "source_not_approved")
        folder.joinpath("page_data.js").write_text(
            'window.PAGE_DATA = {"summary":{"share_above":80.3}};\n', encoding="utf-8")
        export = await harness.call("jarvis_propose_source", {
            "capture_path": "page_data.js", "locator": "file:reports/page/page_data.js"})
        self.assertEqual({flag["check"] for flag in export["flags"]}, {"looks_like_code", "locator_is_local"})
        self.assertEqual([item["flag_id"] for item in export["plain_words"]["warnings"]],
                         [flag["flag_id"] for flag in export["flags"]])
        self.assertIn("2 warnings need your decision", export["plain_words"]["headline"])
        await harness.refused("jarvis_approve_source", {
            "proposal_id": export["proposal_id"], "proposal_sha256": export["proposal_sha256"]},
            "unacknowledged_flag")
        await harness.refused("jarvis_approve_source", {
            "proposal_id": export["proposal_id"], "proposal_sha256": "0" * 64}, "hash_mismatch")
        await self.approved_source(harness, "listing_notice.txt", "fixture://zephyr-quorum/circular")
        await self.approved_source(harness, str(folder / "tick_notice.txt"), "fixture://zephyr-quorum/parameters")
        await harness.call("jarvis_record_sourced_claim", {
            "claim_id": "listing_notice", "locator": "fixture://zephyr-quorum/circular",
            "capture_path": "listing_notice.txt", "excerpt": NOTICE_EXCERPT})
        await harness.call("jarvis_record_sourced_claim", {
            "claim_id": "tick_notice", "locator": "fixture://zephyr-quorum/parameters",
            "capture_path": str(folder / "tick_notice.txt"), "excerpt": TICK_EXCERPT})
        await harness.call("jarvis_record_judgment", {
            "claim_id": "outlook", "rationale": "Short tenors usually roll weekly.", "depends_on": ["mean_dte"]})
        await harness.refused("jarvis_record_sourced_claim", {
            "claim_id": "forged_source", "locator": CLAIM, "capture_path": "listing_notice.txt",
            "excerpt": CLAIM}, "excerpt_not_in_capture")
        await harness.refused("jarvis_record_sourced_claim", {
            "claim_id": "forged_split", "locator": "jarvis:holdout/" + DATASET, "excerpt": "holdout"},
            "unsupported_locator")
        await harness.refused("jarvis_record_judgment", {"claim_id": "outlook", "rationale": CLAIM}, "claim_exists")
        await harness.refused("jarvis_issue_recompute_packet", {"claim_ids": ["outlook"]}, "not_computed")
        grades = {item["claim_id"]: item["grade"] for item in (await harness.call("jarvis_list_claims", {}))["claims"]}
        self.assertEqual(grades, {"contract_count": "recalculated", "mean_dte": "recalculated",
                                  "split_rule": "excerpt_matched", "listing_notice": "excerpt_matched",
                                  "tick_notice": "excerpt_matched", "outlook": "judgment"})

        draft = page + DRAFT_EXTRA
        checked = await harness.call("jarvis_check_document", {"source": draft})
        self.assertFalse(checked["buildable"])
        lines = {item["line"]: item for item in checked["plain_words"]["lines"]}
        self.assertEqual(sorted(lines), [9, 10])
        self.assertEqual(lines[9]["text"], "Volume tripled to 900 lots last year.")
        self.assertEqual(lines[10]["text"], "The desk is profitable.")
        self.assertTrue(all(item["problems"] for item in lines.values()))
        reasons = {item["reason"] for item in checked["findings"]}
        self.assertTrue({"hand_typed_number", "unreceipted_statement"} <= reasons, reasons)
        refusal = await harness.refused("jarvis_build_document", {"source": draft}, "build_refused")
        self.assertTrue(plain(refusal, "jarvis_build_document").startswith(checked["plain_words"]["headline"]),
                        refusal)
        for part in ("line 9", "line 10", "hand_typed_number", "unreceipted_statement"):
            self.assertIn(part, refusal)

        checked = await harness.call("jarvis_check_document", {"source": page})
        self.assertEqual((checked["buildable"], checked["findings"], checked["plain_words"]["lines"]),
                         (True, [], []))
        self.assertIn("can be built", checked["plain_words"]["headline"])
        built = await harness.call("jarvis_build_document", {"source": page})
        output = built["markdown"]
        self.assertEqual((built["standing"]["grade"], built["standing"]["by_person"]), ("recalculated", False))
        # Fix round 5 (F1) changes the legend: read it as a renderer shows it, not as escaped here.
        legend = output.split("## *Receipts*\n\n", 1)[1].split("\n", 1)[0]
        self.assertEqual(html.unescape(legend), "*" + LEGEND + "*")
        mean, = [line for line in output.splitlines() if line.startswith("- **&lsqb;mean&lowbar;dte&rsqb;**")]
        self.assertIn("*grade* recalculated", mean)
        self.assertIn("written by the assistant in chat", mean)
        tick, = [line for line in output.splitlines() if line.startswith("- **&lsqb;tick&lowbar;notice&rsqb;**")]
        self.assertIn("The source was approved by the assistant in chat.", tick)
        self.assertNotIn(REVIEWER, output)
        self.assertIn("`fixture://zephyr-quorum/parameters`", tick)  # fix round 5 (F1): a code span
        self.assertIn("holds **4** contracts", output)
        self.assertIn("is **25.5** days", output)
        self.assertIn("**Judgment:** the short tenor", output)

        choices = {"claims": ["contract_count", "mean_dte"], "method": "mean days to expiry"}
        final = await harness.call("jarvis_freeze_exploration", {"dataset_id": DATASET, "choices": choices})
        self.assertTrue(final["plain_words"])
        holdout = await harness.call("jarvis_read_partition", {
            "dataset_id": DATASET, "role": "holdout", "purpose": "final test", "preview_rows": 0})
        self.assertEqual((holdout["row_count"], holdout["preview"]), (8, []))
        await harness.refused("jarvis_freeze_exploration", {
            "dataset_id": DATASET, "choices": {"claims": ["contract_count"]}}, "already_frozen")
        return output

    # ------------------------------------------------------------------ disagreement

    def test_disagreeing_second_check_stays_on_record(self):
        dispute_page = "# Note\n\nTheir mean time to expiry is {{mean_dte}} days.\n"

        async def body(client):
            harness = ReceiptsHarness(self, client, self.state)
            read = await self.approved_contracts(harness)
            await self.record(harness, "mean_dte", read["read_id"])
            packet = await harness.call("jarvis_issue_recompute_packet", {"claim_ids": ["mean_dte"]})
            ids = {"packet_id": packet["packet_id"], "claim_id": "mean_dte", "checked_by": SECOND_CHECK}
            before = authority(self.state)
            disagreed = await harness.call("jarvis_submit_recompute", {**ids, "program": OFF_BY_ONE})
            after = authority(self.state)
            self.assertEqual((disagreed["outcome"], disagreed["state"]), ("disagreed", "disagreed"))
            self.assertEqual(disagreed["value"], 26.5)
            self.assertEqual(disagreed["grade"], "disputed")
            self.assertIn("different answer", disagreed["plain_words"])
            self.assertEqual(len(after["attempts"]), len(before["attempts"]) + 1)
            self.assertEqual(after["regenerations"], before["regenerations"])
            claim = (await harness.call("jarvis_list_claims", {"claim_id": "mean_dte"}))["claims"][0]
            self.assertEqual(claim["grade"], "disputed")
            self.assertEqual(claim["value"], PRIMARY_VALUES["mean_dte"])
            self.assertIn("recompute_disagreed", {item["reason"] for item in claim["findings"]})
            checked = await harness.call("jarvis_check_document", {"source": dispute_page})
            self.assertIn("recompute_disagreed", {item["reason"] for item in checked["findings"]})
            await harness.refused("jarvis_build_document", {"source": dispute_page}, "recompute_disagreed")

            later = await harness.call("jarvis_submit_recompute", {**ids, "program": SECOND})
            self.assertEqual((later["outcome"], later["state"], later["grade"]), ("agreed", "disagreed", "disputed"))
            self.assertEqual(later["attempt"], 2)
            status = await harness.call("jarvis_recompute_status", {"claim_id": "mean_dte"})
            self.assertEqual([item["outcome"] for item in status["attempts"]], ["disagreed", "agreed"])
            claim = (await harness.call("jarvis_list_claims", {"claim_id": "mean_dte"}))["claims"][0]
            self.assertEqual(claim["grade"], "disputed")
            checked = await harness.call("jarvis_check_document", {"source": dispute_page})
            self.assertIn("recompute_disagreed", {item["reason"] for item in checked["findings"]})
            self.assertFalse(checked["buildable"])

        self.run_session(self.env("true", self.work), body)

    # ------------------------------------------------------------------ regeneration

    def test_regenerate_repeats_a_recorded_calculation(self):
        async def body(client):
            harness = ReceiptsHarness(self, client, self.state)
            read = await self.approved_contracts(harness)
            await self.record(harness, "contract_count", read["read_id"])
            before = authority(self.state)
            again = await harness.call("jarvis_regenerate_claim", {"claim_id": "contract_count"})
            after = authority(self.state)
            self.assertIs(again["identical"], True)
            self.assertEqual(again["grade"], "regenerated")
            self.assertEqual(again["findings"], [])
            self.assertIn("same number", again["plain_words"])
            self.assertNotIn("value", again)
            self.assertEqual(len(after["regenerations"]), len(before["regenerations"]) + 1)
            self.assertEqual({key: value for key, value in after.items() if key != "regenerations"},
                             {key: value for key, value in before.items() if key != "regenerations"})
            claim = (await harness.call("jarvis_list_claims", {"claim_id": "contract_count"}))["claims"][0]
            self.assertEqual(claim["grade"], "regenerated")
            self.assert_hidden(claim)
            await harness.refused("jarvis_regenerate_claim", {"claim_id": "missing"}, "unknown_claim")

        self.run_session(self.env("true", self.work), body)

    def test_a_page_cannot_reveal_a_number_before_its_second_check(self):
        async def body(client):
            harness = ReceiptsHarness(self, client, self.state)
            tools = {tool.name: tool for tool in await all_tools(client)}
            for name in ("jarvis_check_document", "jarvis_build_document"):
                self.assertEqual(set(tools[name].input_schema["properties"]), {"source"}, name)
            read = await self.approved_contracts(harness)
            await self.record(harness, "mean_dte", read["read_id"])
            await harness.call("jarvis_regenerate_claim", {"claim_id": "mean_dte"})
            page = "Their mean time to expiry is {{mean_dte}} days.\n"
            checked = await harness.call("jarvis_check_document", {"source": page})
            self.assertIs(checked["buildable"], False)
            self.assertEqual([item["reason"] for item in checked["findings"]], ["grade_below_minimum"])
            self.assertNotIn("25.5", json.dumps(checked))
            text = await harness.refused("jarvis_build_document", {"source": page}, "grade_below_minimum")
            self.assertNotIn("25.5", text)
            for lower in ("recorded", "regenerated"):  # the command line's lower setting is not offered in chat
                response = await client.call_tool("jarvis_build_document", {"source": page, "require": lower})
                self.assertIs(response.is_error, True, lower)
                self.assertNotIn("25.5", error_text(response), lower)
            self.assert_hidden((await harness.call("jarvis_list_claims", {"claim_id": "mean_dte"}))["claims"][0])

        self.run_session(self.env("true", self.work), body)

    # ------------------------------------------------------------------ studies

    def test_approved_dataset_study_recall_grade_and_validation(self):
        # An unmodified copy of a bundled example is refused (dataset_exists); the study uses
        # genuinely different rows: the same synthetic shape with this desk's own event ids.
        shutil.copyfile(ROOT / "examples" / "index-events-split.csv", self.work / "bundled-copy.csv")
        original = (ROOT / "examples" / "index-events-split.csv").read_text(encoding="utf-8")
        changed_rows = original.replace(",weight-", ",desk-weight-")
        self.assertNotEqual(changed_rows, original)
        (self.work / "index-events.csv").write_bytes(changed_rows.encode("utf-8"))

        async def on(client):
            harness = ReceiptsHarness(self, client, self.state)
            await harness.refused("jarvis_propose_dataset", {
                "dataset_id": "desk-bundled-copy", "kind": "observations", "source": "Laundered copy",
                "version": "1", "csv_path": "bundled-copy.csv"}, "dataset_exists")
            self.assertFalse(self.state.exists() and any(self.state.rglob("*")))
            proposed = await harness.call("jarvis_propose_dataset", {
                "dataset_id": "desk-index-events", "kind": "observations", "source": "Synthetic copy",
                "version": "1", "csv_path": "index-events.csv"})
            await harness.call("jarvis_approve_dataset", {
                "proposal_id": proposed["proposal_id"], "proposal_sha256": proposed["proposal_sha256"],
                "answers": {flag["flag_id"]: "Researcher: synthetic copy." for flag in proposed["flags"]},
                "reviewer": REVIEWER})
            example = await harness.call("jarvis_get_example", {"topic": "index-options"})
            request = {**example["request"], "validation_criteria": {"min_sample_size": 2, "mean_excess_above": "0.50"},
                       "question": "Does implied volatility change around the weights on an approved copy?",
                       "event_definition": "Synthetic one-month ATM index-option events", "round_trip_cost": "0.30"}
            draft = await harness.call("jarvis_frame_brief", {
                "topic": "index-options", "request": request, "operation_id": "receipts-frame"})
            approved = await harness.call("jarvis_approve_brief", {
                "draft_id": draft["run_id"], "brief_sha256": draft["output"]["brief_sha256"], "reviewer": REVIEWER})
            order = await harness.call("jarvis_create_work_order", {"approval_id": approved["approval_id"]})
            await harness.call("jarvis_split_dataset", {
                "dataset_id": "desk-index-events", "training_through": example["split"]["training_through"]})
            training = await harness.call("jarvis_run_study", {
                "order_id": order["run_id"], "dataset_id": "desk-index-events", "partition": "training"})
            provenance = training["output"]["input_provenance"]["observations"]
            self.assertEqual(provenance["evidence"], "proposal_approved")
            await harness.call("jarvis_freeze_training", {"training_run_id": training["run_id"]})
            holdout = await harness.call("jarvis_run_study", {
                "order_id": order["run_id"], "dataset_id": "desk-index-events", "partition": "holdout"})
            await harness.call("jarvis_rebuild_memory", {})
            shown = await harness.call("jarvis_get_run", {"run_id": holdout["run_id"]})
            refusal = await harness.call("jarvis_record_conclusion", {
                "operation_id": "receipts-validated", "run_id": holdout["run_id"],
                "evidence_sha256": shown["evidence_sha256"], "conclusion": "validated",
                "rationale": CLAIM, "revisit": "Never."}, error=True)
            self.assertIn("non-synthetic holdout evidence", refusal)
            profile_id = draft["output"]["brief"]["profile_id"]
            return await harness.call("jarvis_recall", {"profile_id": profile_id}), profile_id

        recalled_on, profile_id = self.run_session(self.env("true", self.work), on)

        async def off(client):
            return payload_of(await client.call_tool("jarvis_recall", {"profile_id": profile_id}))

        recalled_off = self.run_session(self.env(None), off)
        self.assertTrue(recalled_on["findings"])
        for finding in recalled_on["findings"]:
            self.assertEqual(finding["evidence_status"], "verified", finding)
            self.assertEqual(finding["receipt_grade"], "regenerated")
        for finding in recalled_off["findings"]:
            self.assertNotIn("receipt_grade", finding)
        stripped = {**recalled_on, "findings": [{k: v for k, v in finding.items() if k != "receipt_grade"}
                                                for finding in recalled_on["findings"]]}
        self.assertEqual(json.dumps(stripped, sort_keys=True), json.dumps(recalled_off, sort_keys=True))


if __name__ == "__main__":
    unittest.main()

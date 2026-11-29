"""Exercise the installed MCP protocol and approval CLI against a disposable journal."""
import asyncio
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from mcp import Client
from mcp.client.stdio import StdioServerParameters


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "factories"))
from demo_factories import FIXTURE_REVIEWER


class PluginTest(unittest.TestCase):
    def test_native_skills_match_the_mcp_guides(self):
        packaged = ROOT / "skills"
        factory = ROOT / "factories/.agents/skills"
        names = {path.parent.name for path in factory.glob("*/SKILL.md")}
        self.assertEqual(names, {path.parent.name for path in packaged.glob("*/SKILL.md")})
        for name in names:
            with self.subTest(skill=name):
                native_text = (packaged / name / "SKILL.md").read_text(encoding="utf-8")
                self.assertEqual(native_text, (factory / name / "SKILL.md").read_text(encoding="utf-8"))

    def test_research_workflow(self):
        with TemporaryDirectory(prefix="Jarvis plugin test ") as temp:
            self.directory = Path(temp)
            self.snapshot = self.directory / "observations.csv"
            self.snapshot.write_bytes((ROOT / "factories/examples/index-events.csv").read_bytes())
            self.metadata = {"kind": "observations", "source": "Integration test panel", "version": "2026-11-01",
                             "sha256": hashlib.sha256(self.snapshot.read_bytes()).hexdigest()}
            registry = self.directory / "datasets.json"
            registry.write_text(json.dumps({"test-index-v1": {**self.metadata, "path": self.snapshot.name}}),
                                encoding="utf-8")
            self.state = self.directory / "journal"
            self.settings = {"JARVIS_STATE_DIR": str(self.state),
                             "JARVIS_DATASETS_FILE": str(registry)}
            asyncio.run(self.workflow())

    def cli(self, entrypoint, *args, reply=""):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / entrypoint), *map(str, args)],
                              input=reply, env={**os.environ, **self.settings}, cwd=self.directory,
                              capture_output=True, text=True, encoding="utf-8")

    def test_discovery_and_prior_draft_topics(self):
        async def check():
            examples = ROOT / "factories/examples"
            discovery = self.cli("factories/run.py", "--state", self.state, "--trace", "off",
                                 "--topic", "equity-events", "discovery", examples / "packet.json",
                                 "--fixture", examples / "discovery-replay.json")
            self.assertEqual(discovery.returncode, 0, discovery.stderr)
            selection = {"discovery_id": json.loads(discovery.stdout)["run_id"], "candidate": "lead"}
            request = json.loads((examples / "equity-request.json").read_text(encoding="utf-8"))
            params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                           cwd=str(self.directory), env=self.settings)
            async with Client(params) as client:
                async def call(tool_name, **arguments):
                    response = await client.call_tool(tool_name, arguments)
                    self.assertFalse(response.is_error, response.content)
                    return response.structured_content

                refused = await client.call_tool("jarvis_frame_brief", {
                    **selection, "desk": "index-options", "request": request})
                self.assertTrue(refused.is_error)
                self.assertIn("another topic", refused.content[0].text)
                self.assertEqual((await call("jarvis_list_profiles"))["total"], 0)

                draft = await call("jarvis_frame_brief", request=request, **selection)
                brief = draft["output"]["brief"]
                self.assertEqual(brief["topic_id"], "equity-events")
                await call("jarvis_request_changes", draft_id=draft["run_id"],
                           brief_sha256=draft["output"]["brief_sha256"], feedback="Clarify the risk.")
                revised = {"prior_draft_id": draft["run_id"], "request": {**request, "risk": "Timing uncertainty"}}
                for mismatch, message in (
                    ({"topic": "index-options"}, "another topic"),
                    ({"desk": "index-options"}, "another topic"),
                    ({"topic": "equity-events", "desk": "index-options"}, "single topic"),
                    ({**selection, "candidate": "alternative"}, "distinct profile"),
                ):
                    refused = await client.call_tool("jarvis_frame_brief", {**revised, **mismatch})
                    self.assertTrue(refused.is_error)
                    self.assertIn(message, refused.content[0].text)
                    latest = await call("jarvis_get_profile", profile_id=brief["profile_id"])
                    self.assertEqual(latest["revision"], 1)

                draft = await call("jarvis_frame_brief", **revised, **selection)
                self.assertEqual(draft["output"]["brief"]["revision"], 2)
                self.assertEqual(draft["review"]["prior_id"], revised["prior_draft_id"])

        with TemporaryDirectory(prefix="Jarvis topic framing test ") as temp:
            self.directory = Path(temp)
            self.state = self.directory / "journal"
            self.settings = {"JARVIS_STATE_DIR": str(self.state)}
            asyncio.run(check())

    def check_export(self, draft):
        path = self.directory / "to review.json"
        exported = self.cli("server.py", "review", draft["run_id"], "--output", path)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertFalse(exported.stdout.strip())
        request = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(request["brief"], draft["output"]["brief"])
        self.assertEqual(request["brief_sha256"], draft["output"]["brief_sha256"])

    async def workflow(self):
        params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                       cwd=str(self.directory), env=self.settings)
        async with Client(params) as client:
            async def call(tool_name, **arguments):
                response = await client.call_tool(tool_name, arguments)
                self.assertFalse(response.is_error, response.content)
                return response.structured_content

            desks = await call("jarvis_list_desks")
            self.assertEqual(set(desks), {"index-options", "equity-events"})
            datasets = (await call("jarvis_list_datasets"))["datasets"]
            self.assertIn("test-index-v1", [item["dataset_id"] for item in datasets])
            self.assertEqual((await call("jarvis_list_runs"))["runs"], [])
            self.assertFalse(self.state.exists())
            replay = await call("jarvis_replay_discovery")
            self.assertEqual(replay["output"]["mode"], "synthetic replay")

            partial = await call("jarvis_frame_brief", request={"question": "What should we measure?"})
            self.assertEqual(partial["output"]["readiness"], "clarify")
            refused = await client.call_tool("jarvis_approve_brief", {
                "draft_id": partial["run_id"], "brief_sha256": partial["output"]["brief_sha256"]})
            self.assertTrue(refused.is_error)
            self.assertIn("open questions", refused.content[0].text)

            for desk in desks:
                example = await call("jarvis_get_example", desk=desk)
                self.assertNotIn("rows", example)
                selection = ({"discovery_id": replay["run_id"], "candidate": "alternative"}
                             if desk == "index-options" else {})
                draft = await call("jarvis_frame_brief", desk=desk, request=example["request"], **selection)
                self.assertEqual(draft["output"]["readiness"], "review")
                bypass = await client.call_tool("jarvis_create_work_order", {"approval_id": draft["run_id"]})
                self.assertTrue(bypass.is_error)
                self.assertIn("approve", bypass.content[0].text)
                self.check_export(draft)
                self.assertEqual(draft["review"]["status"], "pending")
                stale = await client.call_tool("jarvis_approve_brief", {
                    "draft_id": draft["run_id"], "brief_sha256": "0" * 64})
                self.assertTrue(stale.is_error)
                if desk == "index-options":
                    decision = await call("jarvis_approve_brief", draft_id=draft["run_id"],
                                          brief_sha256=draft["output"]["brief_sha256"], reviewer=FIXTURE_REVIEWER)
                    retry = await call("jarvis_approve_brief", draft_id=draft["run_id"],
                                       brief_sha256=draft["output"]["brief_sha256"], reviewer=FIXTURE_REVIEWER)
                    self.assertEqual(retry["approval_id"], decision["approval_id"])
                else:
                    missing_hash = self.cli("server.py", "approve", draft["run_id"])
                    self.assertNotEqual(missing_hash.returncode, 0)
                    approved = self.cli("server.py", "approve", draft["run_id"],
                                        "--hash", draft["output"]["brief_sha256"], "--reviewer", FIXTURE_REVIEWER)
                    self.assertEqual(approved.returncode, 0, approved.stderr)
                    decision = json.loads(approved.stdout)
                status = await call("jarvis_review_status", draft_id=draft["run_id"])
                self.assertEqual(status["status"], "approved")
                self.assertEqual(status["approval_id"], decision["approval_id"])
                order = await call("jarvis_create_work_order", approval_id=decision["approval_id"])
                report = await call("jarvis_run_study", order_id=order["run_id"], dataset_id=example["dataset_id"],
                                    ledger_dataset_id="synthetic-ledger", marks_dataset_id="synthetic-marks")
                provenance = report["output"]["input_provenance"]
                self.assertEqual(set(provenance), {"observations", "ledger", "marks"})
                self.assertEqual(provenance["observations"]["dataset_id"], example["dataset_id"])
                self.assertTrue(all(item["evidence"] == "synthetic" for item in provenance.values()))
                self.assertEqual(report["output"]["pnl"]["net"], "12")
                self.assertEqual(report["output"]["unit"], desks[desk]["unit"])
                saved = await call("jarvis_get_run", run_id=report["run_id"])
                self.assertEqual(saved["output"], report["output"])
                self.assertEqual((await call("jarvis_list_runs", limit=1))["runs"][0]["id"], report["run_id"])
                if desk == "index-options":
                    await self.check_study_inputs(client, call, order["run_id"])

            await self.check_custom_topic(client, call)

        async with Client(params) as restarted:
            topics = await restarted.call_tool("jarvis_list_topics", {})
            self.assertFalse(topics.is_error, topics.content)
            self.assertIn("earnings-events", topics.structured_content)

    async def check_custom_topic(self, client, call):
        guide = await client.call_tool("jarvis_get_skill", {"name": "jarvis-create-topic"})
        self.assertFalse(guide.is_error, guide.content)
        built_in = await call("jarvis_list_topics")
        definition = {
            "topic_id": "earnings-events", "name": "Earnings events", "base_topic": "equity-events",
            "scope": "Listed equities around earnings releases", "outside_scope": "Unlisted companies",
            "population": "Shares eligible on the announcement date", "risk": "Overlapping sector moves",
        }
        saved = await call("jarvis_create_topic", **definition)
        self.assertEqual(saved["defaults"]["analysis_method"], built_in["equity-events"]["defaults"]["analysis_method"])
        self.assertEqual(await call("jarvis_create_topic", **definition), saved)
        for changes in ({"scope": "A different mandate"}, {"topic_id": "../outside"},
                        {"topic_id": "equity-events"}):
            conflict = await client.call_tool("jarvis_create_topic", {**definition, **changes})
            self.assertTrue(conflict.is_error)
        topics = await call("jarvis_list_topics")
        self.assertEqual(topics["earnings-events"], saved)
        example = await call("jarvis_get_example", topic="equity-events")
        self.assertEqual((example["topic"], example["desk"]), ("equity-events", "equity-events"))
        draft = await call("jarvis_frame_brief", topic="earnings-events", request=example["request"])
        self.assertEqual(draft["output"]["brief"]["topic_id"], "earnings-events")
        self.assertNotIn("profile_snapshot", draft["output"]["brief"])
        profile_id = draft["output"]["profile_id"]
        profile = await call("jarvis_get_profile", profile_id=profile_id)
        self.assertEqual(profile["original_question"], example["request"]["question"])
        self.assertEqual(draft["output"]["brief"]["profile_sha256"], profile["profile_sha256"])
        # A client that fills every field, or relabels the method, still gets the topic's method as installed.
        filled = await call("jarvis_create_profile", topic="earnings-events", operation_id="filled-idea", request={
            **example["request"], "unit": "", "population": "",
            "analysis_method": {**saved["defaults"]["analysis_method"], "name": "Another calculation"}})
        self.assertEqual(filled["research"]["unit"], saved["defaults"]["unit"])
        self.assertEqual(filled["research"]["population"], saved["defaults"]["population"])
        self.assertEqual(filled["research"]["analysis_method"], profile["research"]["analysis_method"])
        listed = await call("jarvis_list_profiles", topic="earnings-events", limit=1)
        self.assertEqual((len(listed["profiles"]), listed["total"]), (1, 2))
        self.assertNotIn("research", listed["profiles"][0])
        revised = await call("jarvis_revise_profile", profile_id=profile_id, expected_revision=1,
                             operation_id="revise-earnings", changes={"risk": "Timing uncertainty"})
        self.assertEqual(revised["revision"], 2)
        historical = await call("jarvis_get_profile", profile_id=profile_id, revision=1)
        self.assertEqual(historical, profile)
        self.assertIn(profile_id, [item["profile_id"] for item in
                                   (await call("jarvis_list_profiles", topic="earnings-events"))["profiles"]])
        decision = await call("jarvis_approve_brief", draft_id=draft["run_id"],
                              brief_sha256=draft["output"]["brief_sha256"], reviewer=FIXTURE_REVIEWER)
        order = await call("jarvis_create_work_order", approval_id=decision["approval_id"])
        self.assertEqual(order["output"]["population"], saved["defaults"]["population"])
        study = await call("jarvis_run_study", order_id=order["run_id"], dataset_id=example["dataset_id"])
        self.assertEqual(study["output"]["unit"], saved["defaults"]["unit"])
        fresh = await call("jarvis_frame_brief", topic="earnings-events", request=example["request"], operation_id="fresh-idea")
        retry = await call("jarvis_frame_brief", topic="earnings-events", request=example["request"], operation_id="fresh-idea")
        self.assertNotEqual(fresh["output"]["profile_id"], profile_id)
        self.assertEqual(fresh["run_id"], retry["run_id"])
        generic = await call("jarvis_create_topic", topic_id="market-structure", name="Market structure",
                             scope="Liquidity and execution quality")
        self.assertEqual(generic["defaults"], {})
        idea = await call("jarvis_create_profile", topic="market-structure",
                          request={"question": "Does liquidity improve after the open?"}, operation_id="liquidity-idea")
        resumed = await call("jarvis_frame_brief", profile_id=idea["profile_id"], revision=1,
                             operation_id="liquidity-draft")
        self.assertEqual(resumed["output"]["readiness"], "clarify")
        self.assertEqual(resumed["output"]["execution_readiness"], "Analysis method needs implementation.")
        stale_revision = await client.call_tool("jarvis_revise_profile", {
            "profile_id": profile_id, "expected_revision": 1, "operation_id": "stale-api-revision",
            "changes": {"risk": "Different"}})
        self.assertTrue(stale_revision.is_error)
        self.assertIn("newer revision", stale_revision.content[0].text)

    async def check_study_inputs(self, client, call, order_id):
        args = {"order_id": order_id, "dataset_id": "test-index-v1"}
        for _ in range(2):
            report = await call("jarvis_run_study", **args)
            self.assertEqual(report["output"]["mean_excess_change"], "-0.275")
            self.assertEqual(report["output"]["input_provenance"]["observations"], {
                **self.metadata, "dataset_id": "test-index-v1", "evidence": "operator_registered"})
        with self.snapshot.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        for arguments in ({"order_id": order_id, "rows": rows}, {**args, "rows": rows}):
            self.assertTrue((await client.call_tool("jarvis_run_study", arguments)).is_error)
        inline_args = {"order_id": order_id, "rows": rows, "allow_unverified_rows": True}
        denied = await client.call_tool("jarvis_run_study", inline_args)
        self.assertTrue(denied.is_error)
        self.assertIn("unverified", denied.content[0].text.lower())
        legacy_settings = {**self.settings, "JARVIS_ALLOW_UNVERIFIED_ROWS": "1"}
        params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                       cwd=str(self.directory), env=legacy_settings)
        async with Client(params) as legacy_client:
            without_opt_in = await legacy_client.call_tool("jarvis_run_study", {"order_id": order_id, "rows": rows})
            self.assertTrue(without_opt_in.is_error)
            inline = await legacy_client.call_tool("jarvis_run_study", inline_args)
            self.assertFalse(inline.is_error, inline.content)
            self.assertEqual(inline.structured_content["output"]["input_provenance"]["observations"]["evidence"],
                             "unverified")
        self.snapshot.write_bytes(self.snapshot.read_bytes() + b"\n")
        mismatch = await client.call_tool("jarvis_run_study", args)
        self.assertTrue(mismatch.is_error)
        self.assertIn("hash mismatch", mismatch.content[0].text)


if __name__ == "__main__":
    unittest.main()

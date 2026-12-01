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
from demo_factories import FIXTURE_REVIEWER, drive_terminal_bind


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
            self.snapshot.write_bytes((ROOT / "factories/examples/index-events-split.csv").read_bytes())
            self.metadata = {"kind": "observations", "source": "Integration test panel", "version": "2026-11-01",
                             "sha256": hashlib.sha256(self.snapshot.read_bytes()).hexdigest(),
                             "evidence": "operator_registered"}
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

    def bind(self, draft_id, reviewer=FIXTURE_REVIEWER):
        result = drive_terminal_bind(
            [sys.executable, "-B", str(ROOT / "server.py"), "bind-approval", draft_id, "--reviewer", reviewer],
            cwd=ROOT, env={**os.environ, **self.settings})
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        return json.loads(result.stdout)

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
            self.assertIn("cannot bind", refused.content[0].text)
            self.assertNotIn("approve", {run["action"] for run in (await call("jarvis_list_runs"))["runs"]})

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
                    "draft_id": draft["run_id"], "brief_sha256": draft["output"]["brief_sha256"],
                    "reviewer": FIXTURE_REVIEWER})
                self.assertTrue(stale.is_error)
                self.assertIn("cannot bind", stale.content[0].text)
                flagged = self.cli("server.py", "approve", draft["run_id"], "--hash",
                                   draft["output"]["brief_sha256"], "--reviewer", FIXTURE_REVIEWER)
                self.assertNotEqual(flagged.returncode, 0)
                self.assertIn("cannot bind", flagged.stderr)
                decision = self.bind(draft["run_id"])
                self.assertEqual(decision["status"], "approved")
                retry = self.bind(draft["run_id"])
                self.assertEqual(retry["approval_id"], decision["approval_id"])
                status = await call("jarvis_review_status", draft_id=draft["run_id"])
                self.assertEqual(status["status"], "approved")
                self.assertEqual(status["approval_id"], decision["approval_id"])
                order = await call("jarvis_create_work_order", approval_id=decision["approval_id"])
                for identifier in (example["dataset_id"], "synthetic-ledger", "synthetic-marks"):
                    await call("jarvis_split_dataset", dataset_id=identifier, **example["split"])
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
        decision = self.bind(draft["run_id"])
        order = await call("jarvis_create_work_order", approval_id=decision["approval_id"])
        self.assertEqual(order["output"]["population"], saved["defaults"]["population"])
        await call("jarvis_split_dataset", dataset_id=example["dataset_id"], **example["split"])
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
        blocked = await client.call_tool("jarvis_run_study", args)
        self.assertTrue(blocked.is_error)
        self.assertIn("Record a dataset split", blocked.content[0].text)

        cutoff = {"dataset_id": args["dataset_id"], "training_through": "2026-06-04"}
        original = self.snapshot.read_bytes()
        self.snapshot.write_bytes(original + b"\n")
        mismatch = await client.call_tool("jarvis_split_dataset", cutoff)
        self.assertTrue(mismatch.is_error)
        self.assertIn("hash mismatch", mismatch.content[0].text)
        self.snapshot.write_bytes(original)

        split = await call("jarvis_split_dataset", **cutoff)
        self.assertEqual(split, await call("jarvis_split_dataset", **cutoff))
        self.assertEqual(split["source"], {**self.metadata, "dataset_id": "test-index-v1"})
        self.assertEqual(split["source"]["evidence"], "operator_registered")
        self.assertEqual(split["partitions"]["training"]["row_count"], 4)
        self.assertNotIn("holdout", split["partitions"])
        self.assertNotIn(b"weight-holdout", (self.state / "journal.sqlite3").read_bytes())
        leaked = original.replace(b"weight-holdout", b"LEAKED-HOLDOUT")
        self.snapshot.write_bytes(leaked)
        reread = await call("jarvis_split_dataset", **cutoff)
        self.assertEqual(reread["partitions"], split["partitions"])
        self.assertNotIn("LEAKED-HOLDOUT", json.dumps(reread))
        self.assertNotIn(b"LEAKED-HOLDOUT", (self.state / "journal.sqlite3").read_bytes())
        self.snapshot.write_bytes(original)
        moved = await client.call_tool("jarvis_split_dataset", {**cutoff, "training_through": "2026-06-03"})
        self.assertTrue(moved.is_error)

        denied = await client.call_tool("jarvis_run_study", {**args, "partition": "holdout"})
        self.assertTrue(denied.is_error)
        self.assertIn("Freeze", denied.content[0].text)
        with self.snapshot.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.snapshot.unlink()
        report = await call("jarvis_run_study", **args)
        self.assertEqual(report["output"]["mean_excess_change"], "-0.275")
        provenance = report["output"]["input_provenance"]["observations"]
        self.assertEqual(provenance["sha256"], self.metadata["sha256"])
        self.assertEqual(provenance["evidence"], "operator_registered")
        self.assertEqual(provenance["partition_sha256"], split["partitions"]["training"]["sha256"])
        self.assertNotIn("weight-holdout", report["output"]["by_event"])

        await call("jarvis_freeze_training", training_run_id=report["run_id"])
        holdout = await call("jarvis_run_study", **args, partition="holdout")
        self.assertEqual(holdout["output"]["training_run_id"], report["run_id"])
        self.assertEqual(list(holdout["output"]["by_event"]), ["weight-holdout"])

        for arguments in ({"order_id": order_id, "rows": rows}, {**args, "rows": rows, "allow_unverified_rows": True}):
            denied = await client.call_tool("jarvis_run_study", arguments)
            self.assertTrue(denied.is_error)
            self.assertIn("splitting", denied.content[0].text)


    def test_sealed_trust_gates(self):
        async def check():
            params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                           cwd=str(self.directory), env=self.settings)
            async with Client(params) as client:
                async def call(tool_name, **arguments):
                    response = await client.call_tool(tool_name, arguments)
                    self.assertFalse(response.is_error, response.content)
                    return response.structured_content

                example = await call("jarvis_get_example", topic="index-options")
                missing = dict(self.registry)
                missing["evidence-missing"] = {key: value for key, value in self.entry.items() if key != "evidence"}
                self.registry_path.write_text(json.dumps(missing), encoding="utf-8")
                refused = await client.call_tool("jarvis_list_datasets", {})
                self.assertTrue(refused.is_error)
                self.assertIn("Set evidence to one of: synthetic, operator_registered, live", refused.content[0].text)
                invalid = dict(self.registry)
                invalid["evidence-missing"] = {**self.entry, "evidence": "operator"}
                self.registry_path.write_text(json.dumps(invalid), encoding="utf-8")
                refused = await client.call_tool("jarvis_split_dataset", {
                    "dataset_id": "evidence-missing", "training_through": "2026-06-04"})
                self.assertTrue(refused.is_error)
                self.assertIn("Set evidence to one of: synthetic, operator_registered, live", refused.content[0].text)
                self.registry_path.write_text(json.dumps(self.registry), encoding="utf-8")

                draft = await call("jarvis_frame_brief", topic="index-options", request=example["request"])
                self.assertEqual(draft["output"]["readiness"], "review")
                fingerprint = draft["output"]["brief_sha256"]
                agent = await client.call_tool("jarvis_approve_brief", {
                    "draft_id": draft["run_id"], "brief_sha256": fingerprint, "reviewer": FIXTURE_REVIEWER})
                self.assertTrue(agent.is_error)
                self.assertIn("cannot bind", agent.content[0].text)
                flagged = self.cli("server.py", "approve", draft["run_id"], "--hash", fingerprint,
                                   "--reviewer", FIXTURE_REVIEWER)
                self.assertNotEqual(flagged.returncode, 0)
                self.assertIn("cannot bind", flagged.stderr)
                wrong = drive_terminal_bind(
                    [sys.executable, "-B", str(ROOT / "server.py"), "bind-approval", draft["run_id"],
                     "--reviewer", FIXTURE_REVIEWER],
                    cwd=ROOT, env={**os.environ, **self.settings}, reply=lambda prompt: "not the staged hash")
                self.assertNotEqual(wrong.returncode, 0)
                self.assertIn("did not match", wrong.stderr + wrong.stdout)
                self.assertNotIn("approve", {item["action"] for item in (await call("jarvis_list_runs"))["runs"]})
                blocked = await client.call_tool("jarvis_create_work_order", {"approval_id": draft["run_id"]})
                self.assertTrue(blocked.is_error)

                decision = self.bind(draft["run_id"])
                self.assertEqual(decision["approval_id"], decision["run_id"])
                order = await call("jarvis_create_work_order", approval_id=decision["approval_id"])
                split = await call("jarvis_split_dataset", dataset_id="live-events", **example["split"])
                self.assertEqual(split["source"]["evidence"], "live")
                self.assertNotIn("holdout", split["partitions"])
                self.assertEqual(split["holdout_seal"], "sealed")
                journal = (self.state / "journal.sqlite3").read_bytes()
                self.assertNotIn(b"weight-holdout", journal)
                training_hash = split["partitions"]["training"]["sha256"]
                report = await call("jarvis_run_study", order_id=order["run_id"], dataset_id="live-events")
                provenance = report["output"]["input_provenance"]["observations"]
                self.assertEqual(provenance["evidence"], "live")
                self.assertEqual(provenance["partition_sha256"], training_hash)
                self.assertNotIn("weight-holdout", json.dumps(report))
                self.assertNotIn(b"weight-holdout", (self.state / "journal.sqlite3").read_bytes())
                early = await client.call_tool("jarvis_run_study", {
                    "order_id": order["run_id"], "dataset_id": "live-events", "partition": "holdout"})
                self.assertTrue(early.is_error)
                self.assertIn("Freeze", early.content[0].text)
                await call("jarvis_freeze_training", training_run_id=report["run_id"])
                revealed = await call("jarvis_split_dataset", dataset_id="live-events", **example["split"])
                self.assertIn("holdout", revealed["partitions"])
                holdout = await call("jarvis_run_study", order_id=order["run_id"], dataset_id="live-events",
                                     partition="holdout")
                self.assertEqual(list(holdout["output"]["by_event"]), ["weight-holdout"])
                self.assertEqual(holdout["output"]["input_provenance"]["observations"]["evidence"], "live")

        with TemporaryDirectory(prefix="Jarvis trust gate test ") as temp:
            self.directory = Path(temp)
            self.state = self.directory / "journal"
            snapshot = self.directory / "observations.csv"
            snapshot.write_bytes((ROOT / "factories/examples/index-events-split.csv").read_bytes())
            self.entry = {"kind": "observations", "source": "Live index panel", "version": "2026-12-01",
                          "path": snapshot.name, "sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                          "evidence": "live"}
            self.registry = {"live-events": self.entry}
            self.registry_path = self.directory / "datasets.json"
            self.registry_path.write_text(json.dumps(self.registry), encoding="utf-8")
            self.settings = {"JARVIS_STATE_DIR": str(self.state), "JARVIS_DATASETS_FILE": str(self.registry_path)}
            asyncio.run(check())


if __name__ == "__main__":
    unittest.main()

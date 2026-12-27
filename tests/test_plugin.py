"""Exercise the installed MCP protocol and approval CLI against a disposable journal."""
import asyncio
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcp import Client
from mcp.client.stdio import StdioServerParameters


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from demo import FIXTURE_REVIEWER

# What an honest plan says of the few made-up events of this test. It estimates, because one event confirms nothing.
PLAN = {"study_type": "event", "claim": "estimate", "expected_effect": "0.5", "effect_basis": "A guess for this test.", "variability": "0.9", "variability_basis": "A guess for this test.",
        "expected_observations": 1, "earlier_looks": [], "attempts_elsewhere": {"count": 1, "note": "The same design on the built-in example."}, "search": None}

SKILLS = (
    "analysis-recipe", "engineering", "idea-discovery", "jarvis-create-profile", "jarvis-create-topic",
    "jarvis-daily", "jarvis-start", "outsmart", "research-framing", "study",
)


async def call_tool_past_gate(client, tool_name, arguments):
    """These flows copy ideas between topics on purpose. Answer a duplicate refusal as a researcher would,
    by naming exactly the profiles it lists."""
    response = await client.call_tool(tool_name, arguments)
    text = response.content[0].text if response.is_error and response.content else ""
    if "repeats saved research" in text:
        listed = re.findall(r"[0-9a-f]{32}", text.split("exactly these profile IDs:")[1])
        response = await client.call_tool(tool_name, {**arguments, "distinct_from": listed})
    return response


class PluginTest(unittest.TestCase):
    def test_discovery_uses_request_local_settings_and_redacts_evidence(self):
        import server
        from kit import model, store

        packet = server.Packet(**store.read(ROOT / "examples/packet.json"))
        replay = store.read(ROOT / "examples/discovery-replay.json")
        defaults = {"JARVIS_MODEL": "fixture", "JARVIS_API_KEY": "fixture-only-value"}
        answers = [replay["lead"], replay["challenge"]]
        answers[0]["thesis"] = defaults["JARVIS_API_KEY"]

        def response(request, **kwargs):
            import io
            body = {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answers.pop(0))}}]}
            return io.BytesIO(json.dumps(body).encode())

        with TemporaryDirectory() as state, patch.dict(os.environ, {"JARVIS_STATE_DIR": state}, clear=True), \
                patch("dotenv.dotenv_values", return_value=defaults), patch.object(model.urllib.request, "urlopen", response):
            result = server.jarvis_discover(packet, topic="index-options")
            self.assertEqual(result["output"]["candidates"]["lead"]["thesis"], "[REDACTED]")
            self.assertNotIn("JARVIS_API_KEY", store.settings.get(os.environ))
            self.assertNotIn(b"fixture-only-value", (Path(state) / "journal.sqlite3").read_bytes())

    def assert_root_skill(self, response, name):
        expected = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
        self.assertFalse(response.is_error, response.content)
        self.assertEqual([block.text for block in response.content], [expected])
        self.assertEqual(response.structured_content, {"result": expected})

    def test_mcp_get_skill_matches_root_guides(self):
        canonical = ROOT / "skills"
        self.assertEqual(set(SKILLS), {path.parent.name for path in canonical.glob("*/SKILL.md")})

        async def check():
            params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                           cwd=str(self.directory), env=self.settings)
            async with Client(params) as client:
                for name in SKILLS:
                    with self.subTest(skill=name):
                        self.assert_root_skill(await client.call_tool("jarvis_get_skill", {"name": name}), name)

        with TemporaryDirectory(prefix="Jarvis skill test ") as temp:
            self.directory = Path(temp)
            self.settings = {"JARVIS_STATE_DIR": str(self.directory / "journal")}
            asyncio.run(check())

    def test_research_workflow(self):
        with TemporaryDirectory(prefix="Jarvis plugin test ") as temp:
            self.directory = Path(temp)
            self.snapshot = self.directory / "observations.csv"
            with (ROOT / "examples/index-events-split.csv").open(encoding="utf-8", newline="") as stream:
                rows = [{**row, "instrument": "Orion Index", "event_type": row["event_id"], "available_at": row["date"] + "T13:30:00Z"} for row in csv.DictReader(stream)]
            with self.snapshot.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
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
            examples = ROOT / "examples"
            discovery = self.cli("run.py", "--state", self.state, "--trace", "off",
                                 "--topic", "equity-events", "discovery", examples / "packet.json",
                                 "--fixture", examples / "discovery-replay.json")
            self.assertEqual(discovery.returncode, 0, discovery.stderr)
            selection = {"discovery_id": json.loads(discovery.stdout)["run_id"], "candidate": "lead"}
            request = json.loads((examples / "equity-request.json").read_text(encoding="utf-8"))
            params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                           cwd=str(self.directory), env=self.settings)
            async with Client(params) as client:
                async def call(tool_name, **arguments):
                    response = await call_tool_past_gate(client, tool_name, arguments)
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
                refused = await client.call_tool("jarvis_frame_brief", {
                    **revised, "topic": "equity-events", "desk": "index-options",
                })
                self.assertTrue(refused.is_error)
                self.assertIn("single topic", refused.content[0].text)

                for mismatch, topic in (
                    ({"topic": "index-options"}, "index-options"),
                    ({**selection, "candidate": "alternative"}, "equity-events"),
                ):
                    switched = {**revised, **mismatch, "operation_id": f"switch-to-{topic}"}
                    new_draft = await call("jarvis_frame_brief", **switched)
                    new_brief = new_draft["output"]["brief"]
                    self.assertEqual(new_brief["topic_id"], topic)
                    self.assertNotEqual(new_brief["profile_id"], brief["profile_id"])
                    self.assertEqual(new_brief["revision"], 1)
                    self.assertIsNone(new_draft["review"].get("prior_id"))
                    retry = await call("jarvis_frame_brief", **switched)
                    self.assertEqual(retry["run_id"], new_draft["run_id"])
                    self.assertEqual(retry["output"], new_draft["output"])
                    refused = await client.call_tool("jarvis_frame_brief", {
                        **switched, "request": {**request, "question": "A different original question"},
                    })
                    self.assertTrue(refused.is_error)
                    self.assertIn("different framing settings", refused.content[0].text)
                    latest = await call("jarvis_get_profile", profile_id=brief["profile_id"])
                    self.assertEqual(latest["revision"], 1)

                switch = {"profile_id": brief["profile_id"], "revision": 1,
                          "topic": "index-options", "operation_id": "switch-with-only-topic"}
                switched = await call("jarvis_frame_brief", **switch)
                self.assertNotEqual(switched["output"]["profile_id"], brief["profile_id"])
                self.assertEqual(switched["output"]["brief"]["original_question"], brief["question"])
                self.assertEqual((await call("jarvis_frame_brief", **switch))["run_id"], switched["run_id"])
                self.assertEqual((await call("jarvis_list_profiles"))["total"], 4)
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
                response = await call_tool_past_gate(client, tool_name, arguments)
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

            partial = await call("jarvis_frame_brief", topic="equity-events",
                                 request={"question": "Which stock return should we measure?"})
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
                planned = {"evidence_plan": PLAN} if desk == "index-options" else {}
                draft = await call("jarvis_frame_brief", desk=desk, request={**example["request"], **planned}, **selection)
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
        self.assert_root_skill(await client.call_tool("jarvis_get_skill", {"name": "jarvis-create-topic"}),
                               "jarvis-create-topic")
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
        await call("jarvis_split_dataset", dataset_id=example["dataset_id"], **example["split"])
        study = await call("jarvis_run_study", order_id=order["run_id"], dataset_id=example["dataset_id"])
        self.assertEqual(study["output"]["unit"], saved["defaults"]["unit"])
        fresh = await call("jarvis_frame_brief", topic="earnings-events", request=example["request"], operation_id="fresh-idea")
        retry = await call("jarvis_frame_brief", topic="earnings-events", request=example["request"], operation_id="fresh-idea")
        self.assertNotEqual(fresh["output"]["profile_id"], profile_id)
        self.assertEqual(fresh["run_id"], retry["run_id"])
        generic = await call("jarvis_create_topic", topic_id="market-structure", name="Market structure",
                             scope="Liquidity and execution quality", market=["equities"])
        self.assertEqual(generic["defaults"], {})
        idea = await call("jarvis_create_profile", topic="market-structure",
                          request={"question": "Does stock market liquidity improve after the open?"}, operation_id="liquidity-idea")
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
        self.assertEqual(split["source"], {**self.metadata, "dataset_id": "test-index-v1",
                                            "evidence": "operator_registered"})
        self.assertEqual(split["partitions"]["training"]["row_count"], 4)
        self.assertEqual(split["partitions"]["holdout"]["session_count"], 1)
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
        self.assertEqual(provenance["partition_sha256"], split["partitions"]["training"]["sha256"])
        self.assertNotIn("weight-holdout", report["output"]["by_event"])

        # The split kept the holdout out of the journal, so opening it needs the original file.
        missing = await client.call_tool("jarvis_freeze_training", {"training_run_id": report["run_id"]})
        self.assertTrue(missing.is_error)
        self.assertIn("still sealed", missing.content[0].text)
        self.snapshot.write_bytes(original)
        run = {"training_run_id": report["run_id"]}
        undecided = await client.call_tool("jarvis_freeze_training", run)
        self.assertTrue(undecided.is_error)
        self.assertIn("beginning with jarvis_attach_log", undecided.content[0].text)
        await call("jarvis_attach_log", **run, nothing_to_add=True, person=FIXTURE_REVIEWER)
        checked = await call("jarvis_check_study", **run)
        self.assertEqual((checked["ready"], checked["blockers"]), (True, []))
        await call("jarvis_freeze_training", **run, readiness_sha256=checked["readiness_sha256"], person=FIXTURE_REVIEWER,
                   accepted_warnings=sorted({item["code"] for item in checked["warnings"]}))
        self.snapshot.unlink()
        holdout = await call("jarvis_run_study", **args, partition="holdout")
        self.assertEqual(holdout["output"]["training_run_id"], report["run_id"])
        self.assertEqual(list(holdout["output"]["by_event"]), ["weight-holdout"])
        for arguments in ({"order_id": order_id, "rows": rows}, {**args, "rows": rows, "allow_unverified_rows": True}):
            denied = await client.call_tool("jarvis_run_study", arguments)
            self.assertTrue(denied.is_error)
            self.assertIn("splitting", denied.content[0].text)


if __name__ == "__main__":
    unittest.main()

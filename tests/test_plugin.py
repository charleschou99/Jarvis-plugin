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
from demo_factories import FIXTURE_REVIEWER, fixture_reviewer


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
            self.private_key, reviewers = fixture_reviewer(self.directory)
            self.snapshot = self.directory / "observations.csv"
            self.snapshot.write_bytes((ROOT / "factories/examples/index-events.csv").read_bytes())
            self.metadata = {"kind": "observations", "source": "Integration test panel", "version": "2026-11-01",
                             "sha256": hashlib.sha256(self.snapshot.read_bytes()).hexdigest()}
            registry = self.directory / "datasets.json"
            registry.write_text(json.dumps({"test-index-v1": {**self.metadata, "path": self.snapshot.name}}),
                                encoding="utf-8")
            self.state = self.directory / "journal"
            self.settings = {"JARVIS_STATE_DIR": str(self.state), "JARVIS_REVIEWERS_FILE": str(reviewers),
                             "JARVIS_DATASETS_FILE": str(registry)}
            asyncio.run(self.workflow())

    def cli(self, entrypoint, *args, reply=""):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / entrypoint), *map(str, args)],
                              input=reply, env={**os.environ, **self.settings}, cwd=self.directory,
                              capture_output=True, text=True, encoding="utf-8")

    def sign(self, draft, reply, signature):
        path = self.directory / "to review.json"
        exported = self.cli("server.py", "review", draft["run_id"], "--output", path)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertFalse(exported.stdout.strip())
        request = json.loads(path.read_bytes().decode("utf-8"))
        self.assertEqual(request["brief"], draft["output"]["brief"])
        self.assertEqual(request["brief_sha256"], draft["output"]["brief_sha256"])
        return self.cli("factories/run.py", "sign-approval", path, "--reviewer", FIXTURE_REVIEWER,
                        "--private-key", self.private_key, "-o", signature, reply=reply)

    async def workflow(self):
        params = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
                                       cwd=str(self.directory), env=self.settings)
        async with Client(params) as client:
            async def call(name, **arguments):
                response = await client.call_tool(name, arguments)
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
            cert = self.directory / "signed approval.json"
            refused = self.sign(partial, "", cert)
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("open questions", refused.stderr)
            self.assertFalse(cert.exists())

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
                cert.write_bytes(b"existing output")
                declined = self.sign(draft, "", cert)
                self.assertNotEqual(declined.returncode, 0)
                self.assertFalse(declined.stdout.strip())
                self.assertIn(draft["output"]["brief_sha256"], declined.stderr)
                self.assertIn(draft["output"]["brief"]["question"], declined.stderr)
                self.assertEqual(cert.read_bytes(), b"existing output")
                signed = self.sign(draft, "approve\n", cert)
                self.assertEqual(signed.returncode, 0, signed.stderr)
                self.assertFalse(signed.stdout.strip())
                self.assertEqual(json.loads(cert.read_bytes().decode("utf-8"))["reviewer"], FIXTURE_REVIEWER)
                approval = self.cli("server.py", "approve", draft["run_id"], "--signature", cert)
                self.assertEqual(approval.returncode, 0, approval.stderr)
                order = await call("jarvis_create_work_order", approval_id=json.loads(approval.stdout)["run_id"])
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

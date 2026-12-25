"""Alpha.4 acceptance for read-only evidence views over isolated MCP stdio.

V1 recovers a parked packet comparison in a fresh server process.
V2 reconciles a negative P&L study, an untested idea card, and a tampered output.
V4 checks the source tree and a freshly built Claude bundle for the widget,
the original guides, and a verified numerical fallback.

These tests talk only to the public stdio tools. They do not import kit.views.
"""
import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import PaginatedRequestParams

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.check_mcp import SKILLS, call, extract_mcpb, listed_tools, workflow
from tests.outcome_fixtures import packet_registry, packet_studies

WIDGET_URI = "ui://jarvis/research-view.html"
WIDGET_MIME = "text/html;profile=mcp-app"
TOOL_COUNT = 63
REVISIT = "Revisit only with new authorized evidence or a changed research design."


def load_builder():
    spec = importlib.util.spec_from_file_location(
        "jarvis_claude_bundle", ROOT / "clients" / "claude" / "build_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def listed_resources(session):
    found, cursor = [], None
    while True:
        params = PaginatedRequestParams(cursor=cursor) if cursor else None
        page = await session.list_resources(params=params)
        found.extend(page.resources)
        cursor = page.next_cursor
        if not cursor:
            return found


async def widget_document(session):
    result = await session.read_resource(WIDGET_URI)
    texts = []
    mime = None
    for content in result.contents:
        mime = mime or getattr(content, "mime_type", None)
        text = getattr(content, "text", None)
        if text:
            texts.append(text)
    return "\n".join(texts), mime


def guide_text(payload):
    if isinstance(payload, dict):
        payload = payload.get("result", "")
    return payload


class ViewAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jarvis-views-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.cwd = self.root / "cwd"
        self.cwd.mkdir()

    def params(self, server=None, state=None, cwd=None, datasets=None):
        env = {
            "JARVIS_STATE_DIR": str(self.state if state is None else state),
            "PYTHONUTF8": "1",
        }
        if datasets is not None:
            env["JARVIS_DATASETS_FILE"] = str(datasets)
        return StdioServerParameters(
            command=sys.executable,
            args=["-B", str((ROOT if server is None else server) / "server.py")],
            cwd=str(self.cwd if cwd is None else cwd),
            env=env,
        )

    def study_count(self, state=None):
        path = (self.state if state is None else state) / "journal.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT count(*) FROM runs WHERE action='study'").fetchone()[0]

    async def test_v1_why_did_we_park_this_idea_fresh_chat_zero_new_runs(self):
        manifest, _packets = packet_registry(self.root / "datasets")
        async with stdio_client(self.params(datasets=manifest)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                reports = await packet_studies(session, [("packet-v1", "2024-03-04"), ("packet-v2", "2024-03-04")])
                self.assertEqual(reports[0]["output"]["mean_excess_change"], "0.45")
                self.assertEqual(reports[1]["output"]["mean_excess_change"], "0.15")
                self.assertEqual(reports[0]["output"]["unit"], "IV points")
                self.assertEqual(reports[1]["output"]["unit"], "IV points")
                findings = []
                for report in reports:
                    found = (await call(session, "jarvis_recall", {"run_id": report["run_id"]}))["findings"]
                    self.assertEqual(len(found), 1, found)
                    self.assertEqual(found[0]["round_trip_cost"], "0.30")
                    self.assertEqual(found[0]["evidence_status"], "verified")
                    findings.append(found[0])
                profile_id = findings[1]["profile_id"]
                self.assertEqual(findings[0]["profile_id"], profile_id)
                question = findings[1]["question"]
                self.assertTrue(question)
                source = await call(session, "jarvis_get_run", {"run_id": reports[1]["run_id"]})
                self.assertEqual(source["evidence_sha256"], findings[1]["evidence_sha256"])
                await call(session, "jarvis_record_conclusion", {
                    "operation_id": "park-unsupported",
                    "run_id": reports[1]["run_id"],
                    "evidence_sha256": source["evidence_sha256"],
                    "conclusion": "unsupported",
                    "rationale": "The revised training mean 0.15 IV points is below the 0.30 round-trip cost.",
                    "revisit": REVISIT,
                })
                await call(session, "jarvis_remember", {
                    "operation_id": "park-priority",
                    "kind": "priority",
                    "key": "priority",
                    "value": "paused",
                    "profile_id": profile_id,
                })
        before = self.study_count()
        self.assertEqual(before, 2)

        async with stdio_client(self.params(datasets=manifest)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                view = await call(session, "jarvis_view_evidence", {"profile_id": profile_id, "view": "auto"})
                raw = await session.call_tool("jarvis_view_evidence", {"profile_id": profile_id, "view": "auto"})
                self.assertFalse(raw.is_error)
                self.assertEqual(raw.content[0].text, view["text_fallback"])
                self.assertEqual(raw.structured_content["text_fallback"], view["text_fallback"])
                self.assertFalse(raw.content[0].text.lstrip().startswith("{"))
                queried = await call(session, "jarvis_view_evidence", {"query": question, "view": "auto"})
                sources = []
                for report in reports:
                    sources.append(await call(session, "jarvis_get_run", {"run_id": report["run_id"]}))
        self.assertEqual(self.study_count(), before)

        self.assertEqual(view["selected_view"], "historical_comparison")
        self.assertEqual(view["view_spec"]["selected_view"], "historical_comparison")
        self.assertIs(view["reconciliation"]["verified"], True)
        self.assertEqual(view["reconciliation"]["discrepancies"], [])
        self.assertEqual(view["provenance_badges"], ["synthetic", "training"])
        self.assertEqual(view["view_spec"]["provenance_badges"], ["synthetic", "training"])
        self.assertEqual(view["view_spec"]["research_status"], "unsupported")
        self.assertEqual(view["view_spec"]["priority"], "paused")
        self.assertNotEqual(view["view_spec"]["research_status"], view["view_spec"]["approval_status"])
        historical = view["view_spec"]["historical_comparison"]
        self.assertEqual(historical["original"]["dataset_id"], "packet-v1")
        self.assertEqual(historical["revised"]["dataset_id"], "packet-v2")
        self.assertEqual(historical["original_mean"], "0.45")
        self.assertEqual(historical["revised_mean"], "0.15")
        self.assertEqual(historical["round_trip_cost"], "0.30")
        self.assertEqual(historical["delta"], "-0.30")
        self.assertEqual(historical["changed_event_ids"], ["e1"])
        changed = [event for event in historical["events"] if event["changed"]]
        self.assertEqual([event["event_id"] for event in changed], ["e1"])
        event = changed[0]
        self.assertEqual(event["control_change"], {"original": "0.10", "revised": "1.30"})
        self.assertEqual(event["excess_change"], {"original": "0.60", "revised": "-0.60"})
        self.assertEqual(event["impact_on_mean"], "-0.30")
        shown = {item["dataset_id"]: item for item in view["runs"]}
        self.assertEqual(set(shown), {"packet-v1", "packet-v2"})
        for dataset_id, report, source in zip(("packet-v1", "packet-v2"), reports, sources):
            row = shown[dataset_id]
            self.assertEqual(row["run_id"], report["run_id"])
            self.assertEqual(row["run_id"], source["run_id"])
            self.assertEqual(row["evidence_sha256"], source["evidence_sha256"])
            self.assertEqual(row["evidence_status"], "verified")
            self.assertIn(row["run_id"], view["text_fallback"])
            self.assertIn(row["evidence_sha256"], view["text_fallback"])
        for token in ("0.45", "0.15", "0.30", "e1"):
            self.assertIn(token, view["text_fallback"])
        self.assertTrue(view["openui_lang"].strip())
        for token in ("0.45", "0.15", "0.30", "-0.30", "0.10", "1.30", "0.60", "-0.60", "e1"):
            self.assertIn(token, view["openui_lang"])
        self.assertIn(REVISIT, view["text_fallback"])
        self.assertEqual(queried["selected_view"], "historical_comparison")
        self.assertEqual(queried["view_spec"]["historical_comparison"]["original_mean"], "0.45")
        self.assertEqual(queried["view_spec"]["historical_comparison"]["revised_mean"], "0.15")
        self.assertEqual(queried["view_spec"]["historical_comparison"]["round_trip_cost"], "0.30")
        self.assertEqual(queried["view_spec"]["historical_comparison"]["delta"], "-0.30")
        self.assertEqual(
            {item["run_id"] for item in queried["runs"]},
            {report["run_id"] for report in reports},
        )

    async def test_v2_reconciles_negative_pnl_untested_and_rejects_tampered(self):
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await workflow(session, "index-options")
                self.assertEqual(result["mean_excess_change"], "-0.275")
                self.assertEqual(result["n"], 4)
                self.assertEqual(result["pnl"]["net"], "12")
                finding = (await call(session, "jarvis_recall", {"run_id": result["run_id"]}))["findings"][0]
                self.assertEqual(finding["evidence_status"], "verified")
                profile_id = finding["profile_id"]
                before_views = self.study_count()
                cohort = await call(session, "jarvis_view_evidence", {
                    "profile_id": profile_id, "view": "cohort_breakdown"})
                drawdown = await call(session, "jarvis_view_evidence", {
                    "profile_id": profile_id, "view": "pnl_drawdown"})
                self.assertEqual(self.study_count(), before_views)
                example = await call(session, "jarvis_get_example", {"topic": "index-options"})
                created = await call(session, "jarvis_create_profile", {
                    "topic": "index-options",
                    "operation_id": "untested-card",
                    "request": {
                        **example["request"],
                        "question": "Does this synthetic index options idea stay preliminary until a study runs?",
                        "hypothesis": "No measurement exists yet.",
                    },
                })
                card = await call(session, "jarvis_view_evidence", {"profile_id": created["profile_id"]})
        self.assertEqual(cohort["selected_view"], "cohort_breakdown")
        self.assertIs(cohort["reconciliation"]["verified"], True)
        self.assertEqual(cohort["reconciliation"]["discrepancies"], [])
        self.assertEqual(cohort["provenance_badges"], ["synthetic", "training"])
        overall = cohort["view_spec"]["cohort_breakdown"]["runs"][0]["overall"]
        self.assertEqual(overall["mean_excess_change"], "-0.275")
        self.assertEqual(overall["events"], 4)
        self.assertEqual(cohort["runs"][0]["mean_excess_change"], "-0.275")
        self.assertEqual(cohort["runs"][0]["sample_size"], 4)
        self.assertEqual(cohort["runs"][0]["evidence_status"], "verified")
        self.assertEqual(drawdown["selected_view"], "pnl_drawdown")
        self.assertIs(drawdown["reconciliation"]["verified"], True)
        self.assertEqual(drawdown["reconciliation"]["discrepancies"], [])
        pnl = drawdown["view_spec"]["pnl_drawdown"]["runs"][0]
        self.assertEqual(pnl["net"], "12")
        self.assertEqual(pnl["run_id"], result["run_id"])
        self.assertIn("-0.275", cohort["text_fallback"])
        self.assertIn("12", drawdown["text_fallback"])
        self.assertEqual(card["selected_view"], "idea_card")
        self.assertIs(card["preliminary"], True)
        self.assertIs(card["view_spec"]["idea_card"]["preliminary"], True)
        self.assertEqual(card["view_spec"]["idea_card"]["research_status"], "untested")
        self.assertEqual(card["runs"], [])

        before = self.study_count()
        self.tamper_study_output(result["run_id"])
        self.assertEqual(self.study_count(), before)
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tampered = await call(session, "jarvis_view_evidence", {"profile_id": profile_id, "view": "auto"})
        self.assertEqual(self.study_count(), before)
        shown = next(item for item in tampered["runs"] if item["run_id"] == result["run_id"])
        self.assertEqual(shown["evidence_status"], "mismatch")
        self.assertNotEqual(shown["evidence_status"], "verified")
        self.assertFalse(shown["plotted"])
        self.assertIsNone(shown["mean_excess_change"])
        self.assertTrue(any(
            "mismatch" in warning and "not plotted" in warning for warning in tampered["warnings"]))
        self.assertNotIn("9.999", tampered["text_fallback"])
        self.assertNotIn("9.999", tampered["openui_lang"])
        self.assertNotIn("-0.275", tampered["text_fallback"])
        self.assertNotIn("-0.275", tampered["openui_lang"])

    def tamper_study_output(self, run_id):
        path = self.state / "journal.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            raw = db.execute("SELECT output FROM runs WHERE id=?", (run_id,)).fetchone()[0]
            indexed = db.execute(
                "SELECT snapshot, evidence_sha256 FROM outcome_index WHERE run_id=?", (run_id,)).fetchone()
            self.assertIsNotNone(indexed)
            output = json.loads(raw)
            self.assertEqual(output["mean_excess_change"], "-0.275")
            output["mean_excess_change"] = "9.999"
            db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(output), run_id))
            db.commit()
            kept = db.execute(
                "SELECT snapshot, evidence_sha256 FROM outcome_index WHERE run_id=?", (run_id,)).fetchone()
            self.assertEqual(kept, indexed)

    async def test_v4_source_and_packaged_claude_bundle_discover_and_load_widget(self):
        bundle = load_builder().build(self.root / "jarvis.mcpb")
        extracted, scratch = extract_mcpb(bundle)
        self.addCleanup(shutil.rmtree, scratch, True)
        await self.check_widget_host(ROOT, self.root / "source-state", self.root / "source-cwd")
        await self.check_widget_host(extracted, self.root / "bundle-state", self.root / "bundle-cwd")

    async def check_widget_host(self, server, state, cwd):
        cwd.mkdir()
        async with stdio_client(self.params(server=server, state=state, cwd=cwd)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await listed_tools(session)
                self.assertEqual(len(tools), TOOL_COUNT)
                view_tool = next(tool for tool in tools if tool.name == "jarvis_view_evidence")
                meta = view_tool.meta or {}
                self.assertIsInstance(meta, dict)
                ui = meta.get("ui")
                self.assertIsInstance(ui, dict)
                self.assertEqual(ui.get("resourceUri"), WIDGET_URI)
                resources = await listed_resources(session)
                matches = [item for item in resources if item.uri == WIDGET_URI]
                self.assertEqual(len(matches), 1, [item.uri for item in resources])
                self.assertEqual(matches[0].mime_type, WIDGET_MIME)
                html, mime = await widget_document(session)
                self.assertEqual(mime, WIDGET_MIME)
                self.assertIn("<!DOCTYPE html>", html)
                self.assertIn("<html", html)
                self.assertIn("ui/initialize", html)
                self.assertIn("ui/notifications/tool-result", html)
                self.assertIn("function parseOpenUI", html)
                self.assertIn("renderJarvisView", html)
                self.assertNotIn('<script src="http', html)
                self.assertNotIn("<script src='http", html)
                self.assertEqual(len(SKILLS), 10)
                for name in SKILLS:
                    text = guide_text(await call(session, "jarvis_get_skill", {"name": name}))
                    self.assertIsInstance(text, str)
                    self.assertEqual(text, (server / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
                    self.assertEqual(text, (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8"))
                result = await workflow(session, "index-options")
                finding = (await call(session, "jarvis_recall", {"run_id": result["run_id"]}))["findings"][0]
                viewed = await call(session, "jarvis_view_evidence", {
                    "profile_id": finding["profile_id"], "run_ids": [result["run_id"]], "view": "auto"})
        self.assertEqual(viewed["runs"][0]["run_id"], result["run_id"])
        self.assertEqual(viewed["runs"][0]["evidence_status"], "verified")
        self.assertEqual(viewed["runs"][0]["evidence_sha256"], finding["evidence_sha256"])
        self.assertEqual(viewed["runs"][0]["mean_excess_change"], "-0.275")
        self.assertIs(viewed["reconciliation"]["verified"], True)
        self.assertEqual(viewed["reconciliation"]["discrepancies"], [])
        self.assertTrue(viewed["text_fallback"].strip())
        self.assertIn("-0.275", viewed["text_fallback"])
        self.assertIn(result["run_id"], viewed["text_fallback"])
        self.assertIn("synthetic", viewed["text_fallback"])
        self.assertIn("training", viewed["text_fallback"])
        self.assertEqual(viewed["ui_resource_uri"], WIDGET_URI)


if __name__ == "__main__":
    unittest.main()

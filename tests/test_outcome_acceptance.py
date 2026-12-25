"""Alpha.1 acceptance against isolated synthetic journal and public stdio MCP."""
import asyncio
from contextlib import closing
import json
import sqlite3
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.check_mcp import call, workflow
from tests.outcome_fixtures import packet_registry, packet_studies
from kit.store import Journal
from kit.engine import evidence


def synthetic_packets():
    """Load the authorized synthetic panels, including their stated cost metadata."""
    directory = ROOT / "tests" / "fixtures"
    return [json.loads((directory / f"index-options-panel-v{version}.json").read_text(encoding="utf-8"))
            for version in (1, 2)]


def packet_training_mean(packet):
    rows = [row for row in packet["rows"] if row["date"] <= packet["training_through"]]
    return sum((Decimal(row["iv_after"]) - Decimal(row["iv_before"]) - Decimal(row["control_iv_change"])
                for row in rows), Decimal(0)) / len(rows)


class OutcomeAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="jarvis-outcomes-")
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        self.cwd = Path(self.temp.name) / "cwd"
        self.cwd.mkdir()
        self.manifest, self.packets = packet_registry(Path(self.temp.name) / "datasets")

    def params(self):
        return StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")],
            cwd=str(self.cwd), env={"JARVIS_STATE_DIR": str(self.state), "JARVIS_DATASETS_FILE": str(self.manifest), "PYTHONUTF8": "1"})

    def count(self):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            return db.execute("SELECT count(*) FROM runs WHERE action='study'").fetchone()[0]

    async def test_m1_study_recalled_after_restart_without_reflection_or_new_study(self):
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await workflow(session, "index-options")
        run_id = result["run_id"]
        journal = Journal(self.state)
        try:
            source = journal.get(run_id)
            order = journal.get(source["parent"])
            _, expected_hash = evidence(journal, source)
        finally:
            journal.db.close()
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await call(session, "jarvis_record_conclusion", {
                    "operation_id": "synthetic-unsupported", "run_id": run_id,
                    "evidence_sha256": expected_hash, "conclusion": "unsupported",
                    "rationale": "The synthetic training mean is negative.",
                    "revisit": "Revisit if an authorized new sample changes the estimate."
                })
        before = self.count()
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                recalled = await call(session, "jarvis_recall", {"run_id": run_id})
        matches = [f for f in recalled["findings"] if f["run_id"] == run_id]
        self.assertEqual(len(matches), 1, recalled)
        finding = matches[0]
        self.assertEqual(finding["evidence_status"], "verified")
        self.assertEqual(finding["conclusion"], "unsupported")
        self.assertIn("authorized new sample", finding["revisit"])
        self.assertEqual(finding["evidence_sha256"], expected_hash)
        self.assertEqual(finding["revision"], order["output"]["approved"]["revision"])
        self.assertEqual(finding["profile_sha256"], order["output"]["approved"]["profile_sha256"])
        self.assertEqual(finding["partition_id"], source["output"]["input_provenance"]["observations"]["partition_id"])
        self.assertEqual(finding["result"]["mean_excess_change"], result["mean_excess_change"])
        self.assertEqual(finding["input_provenance"], source["output"]["input_provenance"])
        self.assertEqual(finding["dataset_id"], source["output"]["input_provenance"]["observations"]["dataset_id"])
        self.assertEqual(finding["partition"], "training")
        text = json.dumps(finding, sort_keys=True)
        self.assertIn(expected_hash, text)
        self.assertIn("synthetic", text)
        self.assertIn("training", text)
        self.assertIn(str(result["mean_excess_change"]), text)
        self.assertEqual(before, self.count())

    async def test_m2_paused_study_survives_100_unrelated_runs(self):
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await workflow(session, "index-options")
                finding = (await call(session, "jarvis_recall", {"run_id": result["run_id"]}))["findings"][0]
                profile_id = finding["profile_id"]
                await call(session, "jarvis_record_conclusion", {
                    "operation_id": "pause-conclusion", "run_id": result["run_id"],
                    "evidence_sha256": finding["evidence_sha256"], "conclusion": "unsupported",
                    "rationale": "The synthetic training mean is negative.", "revisit": "A new synthetic sample."})
                await call(session, "jarvis_remember", {"operation_id": "pause-priority", "kind": "priority",
                    "key": "priority", "value": "paused", "profile_id": profile_id})
                for i in range(100):
                    await call(session, "jarvis_frame_brief", {"operation_id": f"unrelated-{i}",
                        "topic": "equity-events",
                        "request": {"question": f"Synthetic unrelated stock return question {i}?"}})
                recalled = await call(session, "jarvis_recall", {"run_id": result["run_id"]})
                self.assertEqual(recalled["findings"][0]["conclusion"], "unsupported")
                self.assertEqual(recalled["findings"][0]["evidence_status"], "verified")
                daily = await call(session, "jarvis_daily", {"operation_id": "after-100"})
                self.assertTrue(any(n.get("profile_id") == profile_id and n.get("value") == "paused" for n in daily["notes"]))
                self.assertFalse(any(item["profile_id"] == profile_id for item in daily["items"]))

    async def test_m3_missing_method_failure_insufficient_and_unsupported(self):
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                await call(session, "jarvis_create_topic", {"topic_id": "unimplemented-fixture", "name": "Unimplemented fixture", "scope": "Synthetic", "market": ["equities"]})
                profile = await call(session, "jarvis_create_profile", {"topic": "unimplemented-fixture", "operation_id": "missing-method",
                    "request": {"question": "Can the synthetic stock return signal be measured?", "hypothesis": "A signal exists."}})
                missing = await call(session, "jarvis_recall", {"profile_id": profile["profile_id"]})
                self.assertEqual(missing["profiles"][0]["method_status"], "missing")
                self.assertEqual(missing["profiles"][0]["research_status"], "blocked")
                self.assertTrue(missing["profiles"][0]["next_step"])
                reports = await packet_studies(session)
                inadequate = (await call(session, "jarvis_recall", {"run_id": reports[0]["run_id"]}))["findings"][0]
                self.assertEqual(inadequate["conclusion"], "inconclusive")
                self.assertTrue(inadequate["revisit"])
                unsupported = (await call(session, "jarvis_recall", {"run_id": reports[1]["run_id"]}))["findings"][0]
                await call(session, "jarvis_record_conclusion", {"operation_id": "unsupported-test", "run_id": reports[1]["run_id"],
                    "evidence_sha256": unsupported["evidence_sha256"], "conclusion": "unsupported",
                    "rationale": "The synthetic training mean is below the stated cost.", "revisit": "New independent synthetic sample."})
                unsupported = (await call(session, "jarvis_recall", {"run_id": reports[1]["run_id"]}))["findings"][0]
                self.assertEqual(unsupported["conclusion"], "unsupported")
                self.assertTrue(unsupported["revisit"])
                with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
                    order_id = db.execute("SELECT parent FROM runs WHERE id=?", (reports[0]["run_id"],)).fetchone()[0]
                await call(session, "jarvis_split_dataset", {"dataset_id": "packet-missing-control", "date_column": "date", "training_through": "2024-03-04"})
                response = await session.call_tool("jarvis_run_study", {"order_id": order_id, "dataset_id": "packet-missing-control"})
                self.assertTrue(response.is_error)
                with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
                    failed_id = db.execute("SELECT id FROM runs WHERE action='study' AND status!='ok' ORDER BY created DESC LIMIT 1").fetchone()[0]
                failed = (await call(session, "jarvis_recall", {"run_id": failed_id}))["findings"][0]
                self.assertEqual(failed["conclusion"], "blocked")
                self.assertIsNone(failed["result"])
                self.assertTrue(failed["error"])
                self.assertTrue(failed["revisit"])

    async def test_m4_backfill_retries_concurrently_and_preserves_sources(self):
        from concurrent.futures import ThreadPoolExecutor
        from kit.outcomes import rebuild, findings
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await workflow(session, "index-options")
        rid = result["run_id"]
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            source = db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone()
            events = db.execute("SELECT * FROM events ORDER BY seq").fetchall()
            db.execute("BEGIN")
            db.execute("DELETE FROM outcome_index")
            db.rollback()  # An interrupted transaction must not lose the index.
            self.assertEqual(db.execute("SELECT count(*) FROM outcome_index WHERE run_id=?", (rid,)).fetchone()[0], 1)
            db.execute("DELETE FROM outcome_index")  # Simulate a pre-index historical journal.
            db.commit()
        from unittest.mock import patch
        import kit.outcomes as outcomes
        original_index = outcomes.index_run
        def interrupt_after_write(db, run_id):
            original_index(db, run_id)
            raise RuntimeError("injected interruption")
        with patch.object(outcomes, "index_run", side_effect=interrupt_after_write):
            with self.assertRaisesRegex(RuntimeError, "injected interruption"):
                rebuild(self.state)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM outcome_index").fetchone()[0], 0)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(rebuild, [self.state, self.state]))
        self.assertEqual(sum(r["indexed"] for r in results), 1)
        self.assertEqual(len(findings(self.state, run_id=rid)), 1)
        self.assertEqual(findings(self.state, run_id=rid)[0]["evidence_status"], "verified")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT * FROM runs WHERE id=?", (rid,)).fetchone(), source)
            self.assertEqual(db.execute("SELECT * FROM events ORDER BY seq").fetchall(), events)

    async def test_m5_packet_revisions_and_periods_remain_distinct(self):
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                reports = await packet_studies(session)
                for report, expected in zip(reports, ("0.45", "0.15", "0")):
                    self.assertEqual(Decimal(report["output"]["mean_excess_change"]), Decimal(expected))
                findings = []
                for report in reports:
                    found = await call(session, "jarvis_recall", {"run_id": report["run_id"]})
                    findings.append(found["findings"][0])
                self.assertEqual([f["dataset_id"] for f in findings], ["packet-v1", "packet-v2", "packet-v2-early"])
                self.assertEqual([f["evidence_status"] for f in findings], ["verified"] * 3)
                self.assertEqual([Decimal(f["round_trip_cost"]) for f in findings], [Decimal("0.30")] * 3)
                self.assertEqual([f["sample_size"] for f in findings], [4, 4, 2])
                self.assertEqual(len({f["partition_id"] for f in findings}), 3)
                self.assertIn("e1", findings[0]["result"]["by_event"])
                self.assertNotEqual(findings[0]["result"]["by_event"]["e1"], findings[1]["result"]["by_event"]["e1"])

    async def test_m5_missing_source_is_not_verified(self):
        from kit.outcomes import findings
        async with stdio_client(self.params()) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await workflow(session, "index-options")
        rid = result["run_id"]
        # Simulate a damaged or incomplete imported journal, preserving its index receipt.
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("DELETE FROM runs WHERE id=?", (rid,))
            db.commit()
        finding = findings(self.state, run_id=rid)[0]
        self.assertEqual(finding["evidence_status"], "missing")
        self.assertNotIn(finding["conclusion"], {"unsupported", "validated", "promising"})

    def test_packet_fixture_costs_and_independent_means(self):
        original, revised = synthetic_packets()
        self.assertEqual([packet_training_mean(p) for p in (original, revised)],
                         [Decimal("0.45"), Decimal("0.15")])
        self.assertEqual([Decimal(p["round_trip_cost_iv_points"]) for p in (original, revised)],
                         [Decimal("0.30"), Decimal("0.30")])
        self.assertEqual([(a["event_id"], a["control_iv_change"], b["control_iv_change"])
                          for a, b in zip(original["rows"], revised["rows"]) if a != b],
                         [("e1", "0.10", "1.30")])


if __name__ == "__main__":
    unittest.main()

"""Discriminating controls for the additional release evidence checker.

These test synthetic inputs only. They do not stand in for a public evaluation.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from release import benchmark_evidence as verify, checks


class Receipts(unittest.TestCase):
    def test_a_typed_score_and_an_unambiguous_report_are_required(self):
        for raw in ('{"first":1,"first":2}', '{"mean":NaN}', '{"mean":Infinity}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                verify.parse(raw)
        self.assertEqual(verify.parse('{"mean":-2.5}'), {"mean": -2.5})
        valid = {"packs": {"frozen": {"count": 100, "passed": 97}, "nearmiss": {"count": 38, "passed": 38}}}
        verify.release_scores(valid)
        valid["packs"]["frozen"]["passed"] = 97.25
        with self.assertRaises(ValueError):
            verify.release_scores(valid)

    def test_presentation_cannot_reverse_a_decision(self):
        text = "I'd reverse the conclusion."
        self.assertEqual(verify.render_key(text), verify.render_key("I would reverse the conclusion."))
        self.assertNotEqual(verify.render_key(text), verify.render_key("I would keep the conclusion."))
        self.assertNotEqual(verify.render_key("Missing inputs."), verify.render_key("Missing inputs. Margin is negative."))

    def test_approval_result_and_original_look_must_agree(self):
        db, history = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.addCleanup(history.close)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE runs(id,parent,action,created,factory,status,input,output)")
        db.execute("CREATE TABLE study_proofs(run_id,facts)")
        history.execute("CREATE TABLE looks(look)")
        history.execute("CREATE TABLE study_receipts(look,source)")
        records = []
        for i, action in enumerate(("study", "order", "approve", "framing")):
            data = {"id": str(i), "parent": str(i+1), "action": action, "created": "day", "factory": action,
                    "input": {"id": i}, "output": {"subject": action}}
            db.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                       (str(i), str(i+1), action, "day", action, "ok", json.dumps(data["input"]), json.dumps(data["output"])))
            records.append(data)
        proof = verify.digest(dict(contract="jarvis-study/1", records=records))
        lookup = verify.digest(["look", "0"])
        history.execute("INSERT INTO looks VALUES (?)", (lookup,))
        history.execute("INSERT INTO study_receipts VALUES (?,?)", (lookup, proof))
        db.execute("INSERT INTO study_proofs VALUES (?,?)", ("0", proof))
        verify.study_receipt(db, history, "0", "test")
        for item in records:
            old = item["output"]
            item["output"] = {"subject": "revised"}
            db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(item["output"]), item["id"]))
            with self.assertRaisesRegex(ValueError, "original study proof"):
                verify.study_receipt(db, history, "0", "test")
            db.execute("UPDATE study_proofs SET facts=?", (verify.digest(dict(contract="jarvis-study/1", records=records)),))
            with self.assertRaisesRegex(ValueError, "exposure receipt"):
                verify.study_receipt(db, history, "0", "test")
            item["output"] = old
            db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps(old), item["id"]))
            db.execute("UPDATE study_proofs SET facts=?", (proof,))
        verify.study_receipt(db, history, "0", "test")
        history.execute("DELETE FROM looks")
        with self.assertRaisesRegex(ValueError, "exposure receipt"):
            verify.study_receipt(db, history, "0", "test")

    def test_descriptor_is_bound_to_external_authority_and_cannot_issue_itself(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            capture = folder / "observations"
            capture.mkdir()
            authority = folder / "authority.json"
            authority.write_text(json.dumps({"BENCH_RUN_ID": "one", "BENCH_RECEIPT_SHA256": "0" * 64}))
            settings = dict(JARVIS_EXTERNAL_AUTHORITY=str(authority), JARVIS_EXTERNAL_CAPTURE=str(capture),
                            JARVIS_EXTERNAL_AUTHORITY_SHA256=sha256(authority.read_bytes()).hexdigest())
            with patch.object(checks, "verify_pin"), patch.object(checks.subprocess, "run") as command, patch.dict(os.environ, settings):
                checks.verify_benchmark_reports(folder, folder / "retrieval.json")
                self.assertEqual(command.call_count, 2)
                self.assertEqual(command.call_args.kwargs["env"]["BENCH_RUN_ID"], "one")
                self.assertEqual(command.call_args.args[0][-1], str(capture.resolve()))
                authority.write_bytes(authority.read_bytes() + b" ")
                with self.assertRaisesRegex(ValueError, "authority changed"):
                    checks.verify_benchmark_reports(folder, folder / "retrieval.json")
                os.environ["JARVIS_EXTERNAL_CAPTURE"] = str(folder)
                with self.assertRaisesRegex(ValueError, "its own"):
                    checks.verify_benchmark_reports(folder, folder / "retrieval.json")

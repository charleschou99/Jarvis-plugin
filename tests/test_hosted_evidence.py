"""Exercise release routing with synthetic reports and no evaluator or Git checkout."""
from contextlib import redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from release import checks


class HostedEvidence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.report = self.root / "ordinary/retrieval.json"
        self.report.parent.mkdir()
        self.capture = self.root / "historical"
        self.capture.mkdir()
        authority = self.root / "authority.json"
        self.receipt = {"BENCH_RUN_ID": "independent", "BENCH_RECEIPT_SHA256": "1" * 64}
        authority.write_text(json.dumps(self.receipt), encoding="utf-8")
        self.descriptor = dict(JARVIS_EXTERNAL_CAPTURE=str(self.capture),
                               JARVIS_EXTERNAL_AUTHORITY=str(authority),
                               JARVIS_EXTERNAL_AUTHORITY_SHA256=sha256(authority.read_bytes()).hexdigest())
        self.enterContext(patch.dict(os.environ, BENCH_RUN_ID="ambient", BENCH_RECEIPT_SHA256="2" * 64, clear=True))
        self.enterContext(patch.object(checks, "verify_pin"))
        self.command = self.enterContext(patch.object(checks.subprocess, "run"))

    def test_partial_descriptor_cannot_use_ambient_receipt(self):
        for key in self.descriptor:
            partial = self.descriptor.copy()
            del partial[key]
            for values in (partial, {key: self.descriptor[key]}, {**partial, key: ""}):
                with self.subTest(values=values), patch.dict(os.environ, values), \
                        self.assertRaisesRegex(ValueError, "Incomplete external benchmark authority"):
                    checks.verify_benchmark_reports(self.root, self.report)

    def test_capture_cannot_alias_ordinary_reports(self):
        with patch.dict(os.environ, self.descriptor):
            checks.verify_benchmark_reports(self.root, self.report)
            retrieval, historical = self.command.call_args_list
            self.assertEqual(retrieval.args[0][-1], str(self.report))
            self.assertEqual(historical.args[0][-1], str(self.capture))
            for key, value in self.receipt.items():
                self.assertEqual(historical.kwargs["env"][key], value)
            os.environ["JARVIS_EXTERNAL_CAPTURE"] = str(self.capture / ".." / "ordinary")
            with self.assertRaisesRegex(ValueError, "historical capture must be separate"):
                checks.verify_benchmark_reports(self.root, self.report)

    def test_hosted_cli_requires_external_authority(self):
        args = ["checks.py", "evidence", str(self.report.parent), "--base", "a" * 40, "--evaluator", str(self.root)]
        with patch.dict(os.environ, GITHUB_ACTIONS="true"), patch.object(sys, "argv", args), \
                patch.object(checks, "identity", return_value={"candidate": "b" * 40}), \
                patch.object(checks, "evidence") as evidence, redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "Hosted checks require independent historical evidence"):
                checks.main()
            evidence.assert_not_called()
            with patch.dict(os.environ, self.descriptor):
                checks.main()
            evidence.assert_called_once_with(self.report.parent, "a" * 40, "b" * 40, self.root)

    def test_made_from_binds_python_and_platform(self):
        bundle = self.root / "clients/claude/jarvis.mcpb"
        bundle.parent.mkdir(parents=True)
        bundle.write_bytes(b"fixture")
        with patch.object(checks, "PLUGIN", self.root), patch.object(checks, "git", return_value=""):
            origin = checks.made_from()
            self.assertEqual((origin["python"], origin["platform"]), (sys.version, sys.platform))
            (self.root / "plugin.json").write_text(json.dumps({"made_from": origin}), encoding="utf-8")
            for field in ("version", "platform"):
                with self.subTest(field=field), patch.object(sys, field, "different"), \
                        patch.object(checks, "validate_suite"), self.assertRaisesRegex(ValueError, "plugin report"):
                    checks.evidence(self.root, "a", "b", self.root)

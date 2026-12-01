"""Wrong paths for approval and holdout must fail closed."""
import csv
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import unittest
from hashlib import sha256

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import approval, datasets, ed25519, presence
from kit.store import Journal, digest
from run import main


TOKEN = "HOLDTOKEN9f3c2a"


class TrustGateTests(unittest.TestCase):
    def setUp(self):
        from kit.engineering import CheckoutDirectory
        temporary = CheckoutDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state = root / "journal"
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self.presence = root / "presence-home"
        os.environ["JARVIS_PRESENCE_HOME"] = str(self.presence)
        self.journal = Journal(self.state)
        self.addCleanup(self.journal.db.close)
        self.examples = ROOT / "examples"

    def cli(self, *args, success=True):
        out, err = __import__("io").StringIO(), __import__("io").StringIO()
        from contextlib import redirect_stderr, redirect_stdout
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--state", str(self.state), "--trace", "off", *map(str, args)])
        self.assertEqual(code == 0, success, err.getvalue() + out.getvalue())
        text = out.getvalue().strip()
        return json.loads(text) if text else None

    def test_in_process_pty_and_raw_insert_are_not_approval(self):
        import importlib
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("kit.grant")
        draft = self.cli("framing", self.examples / "index-request.json")
        draft_id = draft["run_id"]
        fingerprint = draft["output"]["brief_sha256"]
        request = self.cli("approval-request", draft_id)
        unsigned = approval.record(request, fingerprint, "Researcher")
        with self.assertRaisesRegex(ValueError, "signature"):
            approval.validate(request, unsigned)
        forged_seed = os.urandom(32)
        forged = ed25519.sign(forged_seed, presence.statement(draft_id, fingerprint, "Researcher")).hex()
        with self.assertRaisesRegex(ValueError, "signature"):
            approval.validate(request, {**unsigned, "presence": {"version": 1, "signature": forged}})

        master, slave = __import__("pty").openpty()
        self.addCleanup(os.close, master)
        process = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "run.py"), "--state", str(self.state), "--trace", "off",
             "approve", draft_id, "--hash", fingerprint, "--reviewer", "Researcher"],
            stdin=slave, stdout=slave, stderr=slave, close_fds=True,
        )
        os.close(slave)
        os.write(master, fingerprint.encode() + b"\nAPPROVE\n")
        self.assertNotEqual(process.wait(timeout=20), 0)
        try:
            while select.select([master], [], [], 0.1)[0]:
                if not os.read(master, 4096):
                    break
        except OSError:
            pass
        self.assertIsNone(approval.find_valid(self.journal, draft_id))

        info = {"status": "off", "factory": "framing"}
        inserted = self.journal.start("framing", "approve", draft_id, {}, info)
        self.journal.finish(inserted, "ok", unsigned, info, {"criteria": "approve/v1"})
        refused = self.cli("order", "--approval", inserted, success=False)
        self.assertIn("signature", refused["output"]["error"])

        bound = self.cli("assert-presence", draft_id)
        order = self.cli("order", "--approval", bound["run_id"])
        self.assertEqual(order["status"], "ok")
        self.assertNotIn(self.presence.resolve(), Path(self.state).resolve().parents)
        self.assertFalse(any(path.name == "authenticator.seed" for path in self.state.rglob("*")))

    def test_evidence_is_required_and_reported_unchanged(self):
        registry = self.workspace / "datasets.json"
        source = self.workspace / "panel.csv"
        source.write_bytes((self.examples / "index-events-split.csv").read_bytes().replace(
            b"weight-holdout", TOKEN.encode()))
        entry = {"kind": "observations", "source": "Desk export", "version": "v1", "path": source.name,
                 "sha256": sha256(source.read_bytes()).hexdigest()}
        os.environ["JARVIS_DATASETS_FILE"] = str(registry)
        self.addCleanup(lambda: os.environ.pop("JARVIS_DATASETS_FILE", None))
        for label in (None, "public"):
            body = dict(entry) if label is None else {**entry, "evidence": label}
            registry.write_text(json.dumps({"panel": body}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Set evidence to one of: synthetic, operator_registered, live"):
                datasets.registry(ROOT)

        registry.write_text(json.dumps({"panel": {**entry, "evidence": "live"}}), encoding="utf-8")
        self.assertEqual(datasets.registry(ROOT)["panel"]["evidence"], "live")
        draft = self.cli("framing", self.examples / "index-request.json")
        approved = self.cli("assert-presence", draft["run_id"])
        order = self.cli("order", "--approval", approved["run_id"])
        split = self.cli("split-dataset", "panel", "--training-through", "2026-06-04")
        self.assertNotIn("holdout", split["partitions"])
        self.assertEqual(split["source"]["evidence"], "live")
        self.assertFalse(source.exists())
        journal = (self.state / "journal.sqlite3").read_bytes()
        self.assertIn(b"2026-06-04", journal)
        self.assertNotIn(TOKEN.encode(), journal)
        for path in list(self.workspace.rglob("*")) + list(self.state.rglob("*")):
            if path.is_file():
                self.assertNotIn(TOKEN.encode(), path.read_bytes(), str(path))
        report = self.cli("study", order["run_id"], "--dataset-id", "panel")
        self.assertEqual(report["output"]["input_provenance"]["observations"]["evidence"], "live")
        self.assertNotIn(TOKEN, json.dumps(report["output"]))
        source.write_bytes((self.examples / "index-events-split.csv").read_bytes())
        again = self.cli("split-dataset", "panel", "--training-through", "2026-06-04")
        self.assertNotIn(TOKEN, json.dumps(again))
        retried = self.cli("study", order["run_id"], "--dataset-id", "panel")
        self.assertNotIn(TOKEN, json.dumps(retried["output"]))
        self.cli("freeze-training", report["run_id"])
        holdout = self.cli("study", order["run_id"], "--dataset-id", "panel", "--partition", "holdout")
        self.assertIn(TOKEN, json.dumps(holdout["output"]))
        self.assertEqual(holdout["output"]["input_provenance"]["observations"]["evidence"], "live")

    def test_torn_seal_write_is_rejected(self):
        payload = presence.frame(b"sealed-holdout")
        path = self.state / "seals" / "torn.bin"
        path.parent.mkdir(parents=True)
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload[: len(payload) // 2])
        finally:
            os.close(fd)
        with self.assertRaisesRegex(ValueError, "not durably committed"):
            presence.read_frame(path.read_bytes())
        with self.assertRaises(OSError):
            original = os.fsync
            def fail(_fd):
                raise OSError("torn")
            os.fsync = fail
            try:
                presence.durable_write(self.state / "seals" / "whole.bin", payload)
            finally:
                os.fsync = original
        self.assertFalse((self.state / "seals" / "whole.bin").exists())


if __name__ == "__main__":
    unittest.main()

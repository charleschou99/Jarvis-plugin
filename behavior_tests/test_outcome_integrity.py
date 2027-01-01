import json
import os
import sqlite3
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from demo import demo
from evidence_support import estimate, ready
from kit import engine, interpretations, outcomes, profiles, views
from kit.store import Journal, digest, encode

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)  # never read this machine's own data


class OutcomeIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = self.temp.name
        self.run = demo('index-options', self.state)['study']['run_id']

    def finding(self):
        return outcomes.findings(self.state, run_id=self.run)[0]

    def execute(self, sql, params=()):
        db = Journal(self.state)
        try:
            with db.db:
                db.db.execute(sql, params)
        finally:
            db.db.close()

    def test_projection_damage_is_detected_and_rebuilt_from_receipt(self):
        self.assertEqual(self.finding()['evidence_status'], 'verified')
        self.execute('UPDATE outcome_index SET snapshot=? WHERE run_id=?', ('{}', self.run))
        self.assertEqual(self.finding()['evidence_status'], 'mismatch')
        self.assertIsNone(self.finding()['result'])
        outcomes.rebuild(self.state)
        self.assertEqual(self.finding()['evidence_status'], 'verified')

    def test_source_tampering_remains_detected_after_rebuild(self):
        self.execute('UPDATE runs SET output=? WHERE id=?', ('{}', self.run))
        self.assertEqual(self.finding()['evidence_status'], 'mismatch')
        outcomes.rebuild(self.state)
        self.assertNotEqual(self.finding()['evidence_status'], 'verified')
        self.assertIsNone(self.finding()['result'])

    def test_partition_tampering_is_not_resigned(self):
        item = self.finding()
        self.execute('UPDATE dataset_partitions SET rows=? WHERE id=?', ('[]', item['partition_id']))
        self.assertEqual(self.finding()['evidence_status'], 'mismatch')
        outcomes.rebuild(self.state)
        self.assertEqual(self.finding()['evidence_status'], 'mismatch')

    def test_deleted_eval_is_missing(self):
        self.execute("DELETE FROM events WHERE run_id=? AND kind='eval'", (self.run,))
        self.assertEqual(self.finding()['evidence_status'], 'missing')

    def test_transient_verification_error_preserves_completed_study(self):
        earlier = self.finding()
        analyze = engine.study.analyze
        with patch.object(engine.study, 'analyze') as mocked:
            def evaluate(*args, **kwargs):
                if mocked.call_count == 1:
                    return analyze(*args, **kwargs)
                raise RuntimeError('Transient recipe failure')

            mocked.side_effect = evaluate
            run = engine.operate(self.state, 'study', parent=earlier['order_run_id'],
                                 dataset_id=earlier['dataset_id'])
            self.assertEqual(run['status'], 'ok')
            item, = outcomes.findings(self.state, run_id=run['run_id'])
            self.assertEqual(item['evidence_status'], 'unverifiable')
            self.assertIsNone(item['result'])
        outcomes.rebuild(self.state)
        item, = outcomes.findings(self.state, run_id=run['run_id'])
        self.assertEqual(item['evidence_status'], 'verified')
        self.assertEqual(item['result'], run['output'])

    def test_backfill_recovers_after_exact_partition_restoration(self):
        partition_id = self.finding()['partition_id']
        conn = sqlite3.connect(Path(self.state) / 'journal.sqlite3')
        try:
            with conn:
                original = conn.execute('SELECT * FROM dataset_partitions WHERE id=?', (partition_id,)).fetchone()
                conn.execute('DELETE FROM dataset_partitions WHERE id=?', (partition_id,))
                conn.execute('DELETE FROM outcome_receipts WHERE run_id=?', (self.run,))
                conn.execute('DELETE FROM outcome_index WHERE run_id=?', (self.run,))
            outcomes.rebuild(self.state)
            self.assertEqual(self.finding()['evidence_status'], 'missing')
            with conn:
                conn.execute('INSERT INTO dataset_partitions VALUES (?,?)', original)
            outcomes.rebuild(self.state)
            self.assertEqual(self.finding()['evidence_status'], 'verified')
        finally:
            conn.close()

MODES = (
    ("as-stored", False, False, False),
    ("drop-index", True, False, False),
    ("drop-receipt", False, True, False),
    ("drop-both", True, True, False),
    ("rebuild", False, False, True),
    ("drop-index-rebuild", True, False, True),
    ("drop-receipt-rebuild", False, True, True),
    ("drop-both-rebuild", True, True, True),
)
_DATES = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]


def _independent_mean(rows):
    total = Decimal(0)
    for row in rows:
        total += (Decimal(row["iv_after"]) - Decimal(row["iv_before"])) - Decimal(row["control_iv_change"])
    return str(total / Decimal(len(rows)))


def _leaves(value, path=()):
    if isinstance(value, dict):
        for key in sorted(value):
            yield from _leaves(value[key], path + (("dict", key),))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, path + (("list", index),))
    elif path:
        yield path, value


def _get(value, path):
    for _kind, key in path:
        value = value[key]
    return value


def _set(value, path, replacement):
    for _kind, key in path[:-1]:
        value = value[key]
    value[path[-1][1]] = replacement


def _delete(value, path):
    for _kind, key in path[:-1]:
        value = value[key]
    kind, key = path[-1]
    if kind == "dict":
        del value[key]
    else:
        value.pop(key)


def _changed(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return 999 if value != 999 else 998
    if isinstance(value, str):
        try:
            Decimal(value)
        except Exception:
            return "TAMPERED" if value != "TAMPERED" else "TAMPERED-2"
        return "9.99" if value != "9.99" else "8.88"
    if value is None:
        return "TAMPERED"
    return "TAMPERED"


def _panel_rows():
    return [{
        "date": _DATES[index], "event_id": f"e{index}", "cohort": "c" + str(index % 2),
        "iv_before": "2", "iv_after": "3", "control_iv_change": control,
        "instrument": f"S{index}", "event_type": "addition", "available_at": _DATES[index] + "T13:30:00Z",
    } for index, control in enumerate(["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"])]


class EvidenceTamperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="jarvis-matrix-")
        cls.state = Path(cls.temp.name) / "state"
        cls.state.mkdir()
        cls._saved_state = os.environ.get("JARVIS_STATE_DIR")
        cls._saved_datasets = os.environ.get("JARVIS_DATASETS_FILE")
        os.environ["JARVIS_STATE_DIR"] = str(cls.state)
        panels = cls.temp.name and Path(cls.temp.name) / "panels"
        panels.mkdir()
        import csv
        import hashlib
        path = panels / "panel.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(_panel_rows()[0]))
            writer.writeheader()
            writer.writerows(_panel_rows())
        manifest = panels / "datasets.json"
        manifest.write_text(json.dumps({"panel": {
            "kind": "observations", "path": path.name, "source": "matrix panel", "version": "1",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "evidence": "synthetic",
        }}), encoding="utf-8")
        os.environ["JARVIS_DATASETS_FILE"] = str(manifest.resolve())
        request = json.loads((Path(__file__).resolve().parents[1] / "examples" / "index-request.json").read_text(encoding="utf-8"))
        request["round_trip_cost"] = "0.30"
        request["event_definition"] = "Synthetic one-month ATM index-option events"
        request["evidence_plan"] = estimate()
        profile = profiles.create_profile(cls.state, "index-options", request, "matrix-idea")
        cls.profile_id = profile["profile_id"]

        def operate(action, **kwargs):
            result = engine.operate(cls.state, action, **kwargs)
            if result.get("status") == "failed":
                raise RuntimeError(f"{action} failed: {result.get('output')}")
            return result

        draft = operate("framing", profile=profile["profile_id"], revision=profile["revision"],
                        operation_id="matrix-frame", request=request)
        approved = operate("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="PROBE")
        order = operate("order", parent=approved["run_id"])
        operate("split-dataset", dataset_id="panel", training_through="2025-01-03")
        training = operate("study", parent=order["run_id"], dataset_id="panel")
        operate("freeze-training", run=training["run_id"], **ready(cls.state, training["run_id"]))
        holdout = operate("study", parent=order["run_id"], dataset_id="panel", partition="holdout")
        cls.train_id = training["run_id"]
        cls.hold_id = holdout["run_id"]
        cls.order_id = order["run_id"]
        cls.approval_id = approved["run_id"]
        cls.journal = cls.state / "journal.sqlite3"
        findings = {item["run_id"]: item for item in outcomes.findings(cls.state, profile_id=cls.profile_id)}
        cls.means = {}
        cls.hashes = {}
        cls.rows = {}
        for run_id in (cls.train_id, cls.hold_id):
            if findings[run_id]["evidence_status"] != "verified":
                raise RuntimeError(findings[run_id])
            cls.means[run_id] = findings[run_id]["result"]["mean_excess_change"]
            cls.hashes[run_id] = findings[run_id]["evidence_sha256"]
        db = Journal.reader(cls.state)
        try:
            for run_id in (cls.train_id, cls.hold_id):
                stored = db.get(run_id)
                cls.rows[run_id] = stored["input"]["rows"]
                _checks, fingerprint = engine.evidence(db, stored)
                if fingerprint != cls.hashes[run_id]:
                    raise RuntimeError("evidence hash drifted on a clean chain")
                if _independent_mean(cls.rows[run_id]) != cls.means[run_id]:
                    raise RuntimeError((run_id, _independent_mean(cls.rows[run_id]), cls.means[run_id]))
            cls.order_output = db.get(cls.order_id)["output"]
            cls.approval_output = db.get(cls.approval_id)["output"]
            cls.inputs = {run_id: db.get(run_id)["input"] for run_id in (cls.train_id, cls.hold_id)}
            cls.outputs = {run_id: db.get(run_id)["output"] for run_id in (cls.train_id, cls.hold_id)}
            cls.eval = {}
            for run_id in (cls.train_id, cls.hold_id):
                cls.eval[run_id] = next(entry["details"] for entry in db.entries(run_id) if entry["kind"] == "eval")
        finally:
            db.db.close()
        cls.pristine = cls.journal.read_bytes()
        cls.study_count = cls._count_studies()
        cls.approval_blob = cls._column(cls.approval_id, "output")

    @classmethod
    def tearDownClass(cls):
        if cls._saved_state is None:
            os.environ.pop("JARVIS_STATE_DIR", None)
        else:
            os.environ["JARVIS_STATE_DIR"] = cls._saved_state
        if cls._saved_datasets is None:
            os.environ.pop("JARVIS_DATASETS_FILE", None)
        else:
            os.environ["JARVIS_DATASETS_FILE"] = cls._saved_datasets
        cls.temp.cleanup()

    @classmethod
    def _count_studies(cls):
        db = sqlite3.connect(cls.journal)
        try:
            return db.execute("SELECT count(*) FROM runs WHERE action='study'").fetchone()[0]
        finally:
            db.close()

    @classmethod
    def _column(cls, run_id, column):
        db = sqlite3.connect(cls.journal)
        try:
            return db.execute(f"SELECT {column} FROM runs WHERE id=?", (run_id,)).fetchone()[0]
        finally:
            db.close()

    def setUp(self):
        self.restore()

    def restore(self):
        self.journal.write_bytes(self.pristine)
        for suffix in ("-wal", "-shm"):
            extra = Path(str(self.journal) + suffix)
            if extra.exists():
                extra.unlink()
        interpretations_db = self.state / "interpretations.sqlite3"
        if interpretations_db.exists():
            interpretations_db.unlink()

    def test_e4_tampered_mean_cannot_be_sealed_again(self):
        original = self.means[self.train_id]
        self._set_output_mean(self.train_id, "9.99")
        finding = self._one(self.train_id)
        self.assertEqual(finding["evidence_status"], "mismatch")
        self.assertIsNone(finding["result"])
        self._refuse(finding, "e4-live")
        view = views.build_view(self.state, run_ids=[self.train_id])
        self.assertFalse(view["runs"][0]["plotted"])
        self.assertIsNone(view["runs"][0]["mean_excess_change"])
        self.assertNotIn("9.99", view["text_fallback"])
        self._forge_seals(self.train_id)
        forged = self._one(self.train_id)
        self.assertNotEqual(forged["evidence_status"], "verified")
        self.assertIsNone(forged["result"])
        self._drop_memory(self.train_id)
        self.assertNotEqual(self._one(self.train_id)["evidence_status"], "verified")
        rebuilt = outcomes.rebuild(self.state)
        self.assertNotIn(self.train_id, rebuilt["unreadable"])
        finding = self._one(self.train_id)
        self.assertNotEqual(finding["evidence_status"], "verified")
        self.assertIsNone(finding["result"])
        self._refuse(finding, "e4-rebuilt")
        self._restore_output(self.train_id)
        outcomes.rebuild(self.state)
        sticky = self._one(self.train_id)
        self.assertNotEqual(sticky["evidence_status"], "verified", "a tampered receipt must survive a later rebuild")
        self._drop_memory(self.train_id)
        outcomes.rebuild(self.state)
        repaired = self._one(self.train_id)
        self.assertEqual(repaired["evidence_status"], "verified")
        self.assertEqual(repaired["result"]["mean_excess_change"], original)
        self.assertEqual(repaired["evidence_sha256"], self.hashes[self.train_id])

    def test_e5_unreadable_run_stays_on_its_profile(self):
        self._execute("UPDATE runs SET input=? WHERE id=?", ("{not json", self.hold_id))
        listed = outcomes.findings(self.state, profile_id=self.profile_id)
        match = next(item for item in listed if item["run_id"] == self.hold_id)
        self.assertEqual(match["evidence_status"], "unreadable")
        self.assertIsNone(match["result"])
        self.assertEqual(match["profile_id"], self.profile_id)
        self._execute("DELETE FROM outcome_index WHERE run_id=?", (self.hold_id,))
        self._execute("DELETE FROM outcome_receipts WHERE run_id=?", (self.hold_id,))
        listed = outcomes.findings(self.state, profile_id=self.profile_id)
        match = next(item for item in listed if item["run_id"] == self.hold_id)
        self.assertEqual(match["evidence_status"], "unreadable")
        self.assertEqual(match["profile_id"], self.profile_id)
        view = views.build_view(self.state, profile_id=self.profile_id)
        shown = {row["run_id"]: row for row in view["runs"]}
        self.assertIn(self.hold_id, shown)
        self.assertFalse(shown[self.hold_id]["plotted"])
        self.assertIsNone(shown[self.hold_id]["mean_excess_change"])
        self.assertTrue(shown[self.train_id]["plotted"])
        self.assertEqual(shown[self.train_id]["mean_excess_change"], self.means[self.train_id])
        self._refuse(match, "e5")

    def test_recall_and_view_do_not_write(self):
        blob = self.journal.read_bytes()
        approval = self._column(self.approval_id, "output")
        outcomes.findings(self.state, profile_id=self.profile_id)
        views.build_view(self.state, profile_id=self.profile_id)
        interpretations.recall(self.state, profile_id=self.profile_id)
        self.assertEqual(self.journal.read_bytes(), blob)
        outcomes.rebuild(self.state)
        self.assertEqual(self._count_studies(), self.study_count)
        self.assertEqual(self._column(self.approval_id, "output"), approval)
        ghost = Path(self.temp.name) / "missing-state"
        self.assertEqual(outcomes.findings(ghost), [])
        self.assertEqual(views.build_view(ghost)["runs"], [])
        self.assertFalse(ghost.exists())
        empty = Path(self.temp.name) / "empty-state"
        empty.mkdir()
        outcomes.findings(empty)
        views.build_view(empty)
        self.assertEqual(list(empty.rglob("*")), [])
        self.journal.write_bytes(blob)

    def test_pre_index_journal_backfills_when_recompute_matches(self):
        self._execute("DROP TABLE outcome_index")
        self._execute("DROP TABLE outcome_receipts")
        approval = self._column(self.approval_id, "output")
        report = outcomes.rebuild(self.state)
        self.assertEqual(report["unreadable"], [])
        self.assertEqual(self._count_studies(), self.study_count)
        self.assertEqual(self._column(self.approval_id, "output"), approval)
        for run_id in (self.train_id, self.hold_id):
            finding = self._one(run_id)
            self.assertEqual(finding["evidence_status"], "verified")
            self.assertEqual(finding["result"]["mean_excess_change"], self.means[run_id])
            self.assertEqual(finding["evidence_sha256"], self.hashes[run_id])
            self.assertIn(finding["partition"], ("training", "holdout"))

    def test_consistent_rewrite_is_the_forge_limit(self):
        rows = json.loads(json.dumps(self.rows[self.train_id]))
        rows[0]["control_iv_change"] = "9.99"
        forged_mean = _independent_mean(rows)
        self.assertNotEqual(forged_mean, self.means[self.train_id])
        self._rewrite_training(rows, partitions=False, drop_seals=False)
        self.assertNotEqual(self._one(self.train_id)["evidence_status"], "verified")
        self.restore()
        self._rewrite_training(rows, partitions=True, drop_seals=False)
        kept = self._one(self.train_id)
        self.assertNotEqual(kept["evidence_status"], "verified")
        self.assertIsNone(kept["result"])
        self.restore()
        self._rewrite_training(rows, partitions=True, drop_seals=True)
        outcomes.rebuild(self.state)
        protected = self._one(self.train_id)
        self.assertNotEqual(protected["evidence_status"], "verified")
        self.assertIsNone(protected["result"])
        # Reconstruct the original limit: a pre-witness journal with no external original.
        # Removing only the local copy must still leave the independent receipt effective.
        db = sqlite3.connect(self.journal)
        try:
            db.execute("DELETE FROM study_proofs WHERE run_id=?", (self.train_id,))
            db.commit()
        finally:
            db.close()
        self.assertNotEqual(self._one(self.train_id)["evidence_status"], "verified")
        with patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(self.state / "no-independent-history.sqlite3")}):
            forged = self._one(self.train_id)
        self.assertEqual(forged["registration"]["status"], "unregistered")
        self.assertEqual(forged["evidence_status"], "verified")
        self.assertEqual(forged["result"]["mean_excess_change"], forged_mean)

    def test_tamper_matrix(self):
        cases = self._cases()
        self.assertGreaterEqual(len(cases), 400)
        for index, case in enumerate(cases):
            with self.subTest(case=case["name"]):
                self.restore()
                db = sqlite3.connect(self.journal)
                try:
                    case["apply"](db)
                    if case["drop_index"]:
                        db.execute(
                            f"DELETE FROM outcome_index WHERE run_id IN ({','.join('?' for _ in case['targets'])})",
                            case["targets"],
                        )
                    if case["drop_receipt"]:
                        db.execute(
                            f"DELETE FROM outcome_receipts WHERE run_id IN ({','.join('?' for _ in case['targets'])})",
                            case["targets"],
                        )
                    db.commit()
                finally:
                    db.close()
                if case["rebuild"]:
                    outcomes.rebuild(self.state)
                blob = self.journal.read_bytes()
                scoped = {item["run_id"]: item for item in outcomes.findings(self.state, profile_id=self.profile_id)}
                view = views.build_view(self.state, profile_id=self.profile_id)
                self.assertNotRegex(view["text_fallback"], r"\b(None|null|nan|NaN)\b", case["name"])
                self.assertNotIn("9.99", view["text_fallback"], case["name"])
                shown = {row["run_id"]: row for row in view["runs"]}
                for run_id in case["targets"]:
                    self.assertIn(run_id, scoped, case["name"])
                    self.assertIn(run_id, shown, case["name"])
                    finding = scoped[run_id]
                    if finding["evidence_status"] == "verified":
                        self.assertEqual(finding["result"]["mean_excess_change"], self.means[run_id], case["name"])
                        self.assertEqual(finding["evidence_sha256"], self.hashes[run_id], case["name"])
                        self.assertTrue(shown[run_id]["plotted"], case["name"])
                        self.assertEqual(shown[run_id]["mean_excess_change"], self.means[run_id], case["name"])
                        self._refuse(finding, f"{case['name']}-forged-hash", forged=True)
                    else:
                        self.assertIsNone(finding["result"], case["name"])
                        self.assertFalse(shown[run_id]["plotted"], case["name"])
                        self.assertNotEqual(shown[run_id].get("mean_excess_change"), "9.99", case["name"])
                        self._refuse(finding, f"{index}-{run_id[:8]}")
                self.assertEqual(self.journal.read_bytes(), blob, case["name"])

    def _cases(self):
        cases = []

        def add(name, targets, apply, modes=MODES):
            for mode, drop_index, drop_receipt, rebuild in modes:
                cases.append({
                    "name": f"{name}/{mode}",
                    "targets": list(targets),
                    "apply": apply,
                    "drop_index": drop_index,
                    "drop_receipt": drop_receipt,
                    "rebuild": rebuild,
                })

        both = (self.train_id, self.hold_id)
        add("clean", both, lambda db: None)

        def update_json(db, run_id, column, value):
            db.execute(f"UPDATE runs SET {column}=? WHERE id=?", (encode(value), run_id))

        for run_id, output in self.outputs.items():
            for path, value in _leaves(output):
                if path[-1][1] in {"profile_id", "profile_sha256"}:
                    continue
                replacement = _changed(value)
                if replacement != value:
                    add(f"output-change-{run_id[:4]}-{_path_name(path)}", (run_id,),
                        lambda db, run_id=run_id, path=path, replacement=replacement: update_json(
                            db, run_id, "output", _assign(self.outputs[run_id], path, replacement)))
                add(f"output-delete-{run_id[:4]}-{_path_name(path)}", (run_id,),
                    lambda db, run_id=run_id, path=path: update_json(
                        db, run_id, "output", _remove(self.outputs[run_id], path)))
            if run_id != self.train_id:
                continue
            other = self.hold_id
            for path, value in _leaves(output):
                try:
                    other_value = _get(self.outputs[other], path)
                except (KeyError, IndexError, TypeError):
                    continue
                if other_value == value or path[-1][1] in {"profile_id", "profile_sha256"}:
                    continue
                add(f"output-swap-{_path_name(path)}", both,
                    lambda db, path=path: _swap_outputs(db, self.outputs, path))
        for run_id, payload in self.inputs.items():
            for path, value in _leaves(payload.get("rows")):
                full = (("dict", "rows"),) + path
                replacement = _changed(value)
                add(f"input-change-{run_id[:4]}-{_path_name(full)}", (run_id,),
                    lambda db, run_id=run_id, full=full, replacement=replacement: update_json(
                        db, run_id, "input", _assign(self.inputs[run_id], full, replacement)))
                add(f"input-delete-{run_id[:4]}-{_path_name(full)}", (run_id,),
                    lambda db, run_id=run_id, full=full: update_json(
                        db, run_id, "input", _remove(self.inputs[run_id], full)))
            add(f"input-drop-rows-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: update_json(db, run_id, "input", _without(self.inputs[run_id], "rows")))
            add(f"input-empty-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: update_json(db, run_id, "input", {}))
            add(f"input-invalid-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute("UPDATE runs SET input=? WHERE id=?", ("{not json", run_id)))
            add(f"output-empty-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: update_json(db, run_id, "output", {}))
            add(f"output-null-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute("UPDATE runs SET output=NULL WHERE id=?", (run_id,)))
            add(f"parent-null-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute("UPDATE runs SET parent=NULL WHERE id=?", (run_id,)))
            add(f"parent-to-other-study-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute(
                    "UPDATE runs SET parent=? WHERE id=?",
                    (self.hold_id if run_id == self.train_id else self.train_id, run_id)))
            for status in ("failed", "running", "tampered"):
                add(f"status-{status}-{run_id[:4]}", (run_id,),
                    lambda db, run_id=run_id, status=status: db.execute(
                        "UPDATE runs SET status=? WHERE id=?", (status, run_id)))
            add(f"eval-change-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: _rewrite_eval(db, run_id, {**self.eval[run_id], "verdict": "tampered"}))
            add(f"eval-delete-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute(
                    "DELETE FROM events WHERE run_id=? AND kind='eval'", (run_id,)))
            add(f"index-blank-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute(
                    "UPDATE outcome_index SET snapshot=? WHERE run_id=?", ("{}", run_id)))
            add(f"index-invalid-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute(
                    "UPDATE outcome_index SET snapshot=? WHERE run_id=?", ("{not json", run_id)))
            add(f"receipt-hash-{run_id[:4]}", (run_id,),
                lambda db, run_id=run_id: db.execute(
                    "UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", ("ab" * 32, run_id)))
        add("order-empty", both, lambda db: update_json(db, self.order_id, "output", {}))
        add("order-hash", both, lambda db: update_json(
            db, self.order_id, "output", {**self.order_output, "brief_sha256": "cd" * 32}))
        if isinstance(self.order_output.get("approved"), dict) and "round_trip_cost" in self.order_output["approved"]:
            approved = json.loads(json.dumps(self.order_output))
            approved["approved"]["round_trip_cost"] = "9.99"
            add("order-cost", both, lambda db, approved=approved: update_json(db, self.order_id, "output", approved))
        add("approval-empty", both, lambda db: update_json(db, self.approval_id, "output", {}))
        if isinstance(self.approval_output, dict) and "reviewer" in self.approval_output:
            rewritten = {**self.approval_output, "reviewer": "TAMPERED"}
            add("approval-reviewer", both, lambda db, rewritten=rewritten: update_json(
                db, self.approval_id, "output", rewritten))
        forged_input = json.loads(json.dumps(self.inputs[self.train_id]))
        forged_input["profile_snapshot"]["profile_id"] = "forged-profile"
        add("snapshot-profile", (self.train_id,),
            lambda db, forged_input=forged_input: update_json(db, self.train_id, "input", forged_input))
        forged_order = json.loads(json.dumps(self.order_output))
        forged_order["approved"]["profile_id"] = "forged-profile"
        add("order-profile", both,
            lambda db, forged_order=forged_order: update_json(db, self.order_id, "output", forged_order))
        keep_index = tuple(mode for mode in MODES if not mode[1])
        add("both-profile-pointers", (self.train_id,),
            lambda db, forged_input=forged_input, forged_order=forged_order: (
                update_json(db, self.train_id, "input", forged_input),
                update_json(db, self.order_id, "output", forged_order),
            ), modes=keep_index)
        return cases

    def _one(self, run_id):
        found = outcomes.findings(self.state, run_id=run_id)
        self.assertEqual(len(found), 1, found)
        return found[0]

    def _refuse(self, finding, operation_id, forged=False):
        evidence = "ab" * 32 if forged else (finding.get("evidence_sha256") or ("0" * 64))
        with self.assertRaises(ValueError):
            interpretations.record(
                self.state, operation_id=operation_id, run_id=finding["run_id"], evidence_sha256=evidence,
                conclusion="promising", rationale="This evidence was mutated.", revisit="Do not use the mutated result.",
            )

    def _execute(self, sql, params=()):
        db = sqlite3.connect(self.journal)
        try:
            db.execute(sql, params)
            db.commit()
        finally:
            db.close()

    def _set_output_mean(self, run_id, mean):
        output = json.loads(json.dumps(self.outputs[run_id]))
        output["mean_excess_change"] = mean
        self._execute("UPDATE runs SET output=? WHERE id=?", (encode(output), run_id))

    def _restore_output(self, run_id):
        self._execute("UPDATE runs SET output=? WHERE id=?", (encode(self.outputs[run_id]), run_id))

    def _drop_memory(self, run_id):
        self._execute("DELETE FROM outcome_receipts WHERE run_id=?", (run_id,))
        self._execute("DELETE FROM outcome_index WHERE run_id=?", (run_id,))

    def _forge_seals(self, run_id):
        db = Journal(self.state)
        try:
            run = db.get(run_id)
            _status, source_hash = outcomes._sources(db, run)
            projection, fingerprint = outcomes._project(db, run)
            projection.pop("_pointers", None)
        finally:
            db.db.close()
        self.assertTrue(source_hash)
        self._execute("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (source_hash, run_id))
        self._execute(
            "UPDATE outcome_index SET snapshot=?, evidence_sha256=? WHERE run_id=?",
            (encode(projection), fingerprint, run_id),
        )

    def _rewrite_training(self, rows, *, partitions, drop_seals):
        from kit import study
        db = sqlite3.connect(self.journal)
        try:
            order = json.loads(db.execute("SELECT output FROM runs WHERE id=?", (self.order_id,)).fetchone()[0])
            payload = json.loads(db.execute("SELECT input FROM runs WHERE id=?", (self.train_id,)).fetchone()[0])
            payload["rows"] = rows
            if partitions:
                split = json.loads(db.execute(
                    "SELECT record FROM dataset_splits WHERE dataset_id=?", ("panel",)).fetchone()[0])
                fingerprint = digest(rows)
                part = split["partitions"]["training"]
                part["partition_id"] = digest({
                    "source": split["source"], "rule": split["rule"], "role": "training", "sha256": fingerprint,
                })
                part["sha256"] = fingerprint
                part["row_count"] = len(rows)
                observations = payload["input_provenance"]["observations"]
                observations["partition_id"] = part["partition_id"]
                observations["partition_sha256"] = fingerprint
                observations["row_count"] = len(rows)
                db.execute("INSERT INTO dataset_partitions VALUES (?, ?)", (part["partition_id"], encode(rows)))
                db.execute("UPDATE dataset_splits SET record=? WHERE dataset_id=?", (encode(split), "panel"))
            expected = dict(study.analyze(order, rows, None, None, partition="training"))
            for key in ("input_provenance", "training_run_id", "exposure"):
                if key in payload:
                    expected[key] = payload[key]
            db.execute("UPDATE runs SET input=?, output=? WHERE id=?", (encode(payload), encode(expected), self.train_id))
            if drop_seals:
                db.execute("DELETE FROM outcome_receipts WHERE run_id=?", (self.train_id,))
                db.execute("DELETE FROM outcome_index WHERE run_id=?", (self.train_id,))
            db.commit()
        finally:
            db.close()


def _path_name(path):
    return ".".join(str(key) for _kind, key in path)


def _assign(value, path, replacement):
    copy = json.loads(json.dumps(value))
    _set(copy, path, replacement)
    return copy


def _remove(value, path):
    copy = json.loads(json.dumps(value))
    _delete(copy, path)
    return copy


def _without(value, key):
    copy = json.loads(json.dumps(value))
    copy.pop(key, None)
    return copy


def _swap_outputs(db, outputs, path):
    ids = list(outputs)
    left = _assign(outputs[ids[0]], path, _get(outputs[ids[1]], path))
    right = _assign(outputs[ids[1]], path, _get(outputs[ids[0]], path))
    db.execute("UPDATE runs SET output=? WHERE id=?", (encode(left), ids[0]))
    db.execute("UPDATE runs SET output=? WHERE id=?", (encode(right), ids[1]))


def _rewrite_eval(db, run_id, details):
    db.execute("UPDATE events SET details=? WHERE run_id=? AND kind='eval'", (encode(details), run_id))


if __name__ == '__main__':
    unittest.main()


os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

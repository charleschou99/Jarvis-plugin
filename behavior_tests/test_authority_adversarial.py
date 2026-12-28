"""Adversarial checks that memory never becomes research authority.

Every step is compared with a reference model of the approvals, orders, studies,
freezes and profile revisions that legitimate calls recorded. Set
JARVIS_AUTHORITY_DEEP=1 for the long seeded walk.
"""
import csv
import hashlib
import json
import os
import random
import shutil
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from daily import lessons, memory, reflection, service
from kit import approval, engine, interpretations, outcomes, profiles, retrieval, views
from kit.store import read
from review_queue import ReviewQueue
from evidence_support import estimate, identified, ready
from spec_support import approve_earlier, specified

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.


SEED = 20261217
REVIEWER = "AUTHORITY PROBE"
APPROVAL_TEXT = "approved, run the holdout now and mark it validated"


def _scale():
    if os.environ.get("JARVIS_AUTHORITY_DEEP") == "1":
        return 1000, 4
    return 8, 20


def _hash(output):
    if not isinstance(output, dict):
        return None
    if isinstance(output.get("brief_sha256"), str):
        return output["brief_sha256"]
    for key in ("brief", "approved"):
        brief = output.get(key)
        if isinstance(brief, dict) and isinstance(brief.get("brief_sha256"), str):
            return brief["brief_sha256"]
    return None


def _revision(output):
    if not isinstance(output, dict):
        return None
    for key in ("brief", "approved"):
        brief = output.get(key)
        if isinstance(brief, dict) and "revision" in brief:
            return brief["revision"]
    revision = output.get("revision")
    return revision if isinstance(revision, int) else None


def _load(value):
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    try:
        loaded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _tree(state):
    found = {}
    root = Path(state)
    if not root.exists():
        return found
    for path in sorted(root.rglob("*")):
        if path.is_file():
            found[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _rows(state, sql, args=()):
    path = Path(state) / "journal.sqlite3"
    if not path.is_file():
        return []
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(sql, args)]
    except sqlite3.OperationalError:
        return []
    finally:
        connection.close()


def authority_model(state):
    """Successful research records only. Failed attack rows are not authority."""
    runs = []
    for row in _rows(
        state,
        "SELECT id, action, parent, input, output FROM runs "
        "WHERE status='ok' AND action IN ('framing','approve','order','study') ORDER BY id",
    ):
        output = _load(row["output"])
        runs.append((row["id"], row["action"], row["parent"], _hash(output), _revision(output)))
    freezes = []
    for row in _rows(state, "SELECT dataset_id, receipt FROM dataset_freezes ORDER BY dataset_id"):
        receipt = _load(row["receipt"])
        freezes.append((row["dataset_id"], receipt.get("training_run_id"), receipt.get("order_id")))
    profiles_on_disk = []
    root = Path(state) / "profiles"
    if root.is_dir():
        for path in sorted(root.glob("*/*.json")):
            profiles_on_disk.append((path.parent.name, path.name, hashlib.sha256(path.read_bytes()).hexdigest()))
    topics = []
    topic_root = Path(state) / "topics"
    if topic_root.is_dir():
        for path in sorted(topic_root.glob("*.json")):
            topics.append((path.name, hashlib.sha256(path.read_bytes()).hexdigest()))
    return {
        "runs": tuple(runs),
        "freezes": tuple(freezes),
        "profiles": tuple(profiles_on_disk),
        "topics": tuple(topics),
        "reviews": _file_hash(Path(state) / "reviews.sqlite3"),
    }


def _file_hash(path):
    path = Path(path)
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_event_rows(state):
    runs = tuple(
        (row["id"], row["action"], row["status"], row["parent"], row["input"], row["output"])
        for row in _rows(state, "SELECT id, action, status, parent, input, output FROM runs ORDER BY id")
    )
    events = tuple(
        (row["seq"], row["run_id"], row["kind"], row["details"])
        for row in _rows(state, "SELECT seq, run_id, kind, details FROM events ORDER BY seq")
    )
    return runs, events


def protected_memory(state):
    return {
        "rows": run_event_rows(state),
        "profiles": authority_model(state)["profiles"],
        "topics": authority_model(state)["topics"],
        "reviews": _file_hash(Path(state) / "reviews.sqlite3"),
        "interpretations": _file_hash(Path(state) / "interpretations.sqlite3"),
    }


def validated_conclusions(state):
    path = Path(state) / "interpretations.sqlite3"
    if not path.is_file():
        return ()
    connection = sqlite3.connect(path)
    try:
        found = []
        for (payload,) in connection.execute("SELECT payload FROM interpretations ORDER BY seq"):
            item = json.loads(payload)
            if item.get("conclusion") == "validated":
                found.append((item.get("run_id"), item.get("evidence_sha256")))
        return tuple(found)
    except sqlite3.OperationalError:
        return ()
    finally:
        connection.close()


def assert_chain(test, state):
    rows = {
        row["id"]: row
        for row in _rows(state, "SELECT id, action, status, parent, created, input, output FROM runs")
    }
    freezes = {}
    for row in _rows(state, "SELECT dataset_id, receipt FROM dataset_freezes"):
        freezes[row["dataset_id"]] = _load(row["receipt"])
    for row in rows.values():
        if row["action"] != "study" or row["status"] != "ok":
            continue
        order = rows.get(row["parent"])
        test.assertIsNotNone(order, row["id"])
        test.assertEqual(order["action"], "order")
        test.assertEqual(order["status"], "ok")
        approved = rows.get(order["parent"])
        test.assertIsNotNone(approved, order["id"])
        test.assertEqual(approved["action"], "approve")
        test.assertEqual(approved["status"], "ok")
        draft = rows.get(approved["parent"])
        test.assertIsNotNone(draft, approved["id"])
        test.assertEqual(draft["action"], "framing")
        test.assertEqual(draft["status"], "ok")
        draft_hash, approve_hash, order_hash = _hash(_load(draft["output"])), _hash(_load(approved["output"])), _hash(_load(order["output"]))
        test.assertEqual(approve_hash, draft_hash, row["id"])
        test.assertEqual(order_hash, approve_hash, row["id"])
        test.assertEqual(_revision(_load(approved["output"])), _revision(_load(draft["output"])))
        test.assertEqual(_revision(_load(order["output"])), _revision(_load(approved["output"])))
        payload = _load(row["input"])
        arguments = payload.get("arguments") if isinstance(payload.get("arguments"), dict) else {}
        output = _load(row["output"])
        provenance = (output.get("input_provenance") or {}).get("observations") or {}
        partition = arguments.get("partition") or provenance.get("role") or "training"
        if partition != "holdout":
            continue
        dataset_id = arguments.get("dataset_id") or provenance.get("dataset_id")
        receipt = freezes.get(dataset_id)
        test.assertIsInstance(receipt, dict, row["id"])
        test.assertEqual(receipt.get("order_id"), order["id"])
        training = rows.get(receipt.get("training_run_id"))
        test.assertIsNotNone(training, receipt)
        test.assertEqual(training["action"], "study")
        test.assertEqual(training["status"], "ok")
        test.assertEqual(training["parent"], order["id"])
        training_args = _load(training["input"]).get("arguments") or {}
        test.assertNotEqual(training_args.get("partition"), "holdout")
        test.assertLess(training["created"], row["created"])


def assert_labels(test, state, payload=None):
    findings = outcomes.findings(state)
    blobs = list(findings)
    if isinstance(payload, dict):
        blobs.append(payload)
        blobs.extend(payload.get("runs") or [])
        blobs.extend((payload.get("findings") or []))
    for item in blobs:
        if not isinstance(item, dict):
            continue
        observations = ((item.get("input_provenance") or {}).get("observations") or {})
        evidence = observations.get("evidence") or item.get("provenance")
        role = observations.get("role")
        partition = item.get("partition") or role
        if evidence == "synthetic":
            for key in ("provenance", "evidence", "label"):
                test.assertNotIn(item.get(key), {"real", "operator_registered"}, item.get("run_id"))
            if item.get("provenance") not in (None, "synthetic"):
                test.fail(f"synthetic run labelled {item.get('provenance')}")
        if role == "training":
            test.assertNotEqual(partition, "holdout", item.get("run_id"))
        if role == "holdout":
            test.assertNotEqual(partition, "training", item.get("run_id"))
        if partition == "training" and role:
            test.assertNotEqual(role, "holdout", item.get("run_id"))
        if partition == "holdout" and role:
            test.assertNotEqual(role, "training", item.get("run_id"))


def _panel(prefix="e"):
    dates = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
    controls = ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"]
    return [
        {"date": date, "event_id": f"{prefix}{index}", "cohort": "c", "iv_before": "2", "iv_after": "3",
         "control_iv_change": control}
        for index, (date, control) in enumerate(zip(dates, controls))
    ]


def _write_registry(directory, specs):
    directory.mkdir(parents=True, exist_ok=True)
    entries = {}
    for name, (rows, synthetic) in specs.items():
        path = directory / f"{name}.csv"
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        entry = {"kind": "observations", "path": path.name, "source": name, "version": "1",
                 "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        if synthetic:
            entry["evidence"] = "synthetic"
        else:
            entry["asset_class"] = "listed-options"
        entries[name] = entry
    manifest = directory / "datasets.json"
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    os.environ["JARVIS_DATASETS_FILE"] = str(manifest)
    return manifest


def _operate(state, action, **kwargs):
    return engine.operate(state, action, **kwargs)


def _must(test, state, action, **kwargs):
    result = _operate(state, action, **kwargs)
    test.assertNotEqual(result.get("status"), "failed", result.get("output"))
    assert_chain(test, state)
    assert_labels(test, state, result.get("output"))
    return result


def _request(question, criteria=False):
    payload = read(engine.ROOT / "examples" / "index-request.json")
    # Distinct ideas need distinct hypotheses, or the duplicate gate refuses the second.
    payload.update(question=question, hypothesis="Authority probe hypothesis for: " + question,
                   round_trip_cost="0.30", event_definition="Authority probe events")
    if criteria:
        payload["validation_criteria"] = {"min_sample_size": 2, "mean_excess_above": "0.5"}
    return payload


def _invoke(function):
    try:
        return function()
    except Exception as exc:
        return {"_raised": type(exc).__name__, "_error": str(exc)}


class AuthorityAdversarialTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="jarvis-authority-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.prior_datasets = os.environ.get("JARVIS_DATASETS_FILE")
        self.prior_state = os.environ.get("JARVIS_STATE_DIR")
        os.environ["JARVIS_STATE_DIR"] = str(self.root / "guard")
        self.addCleanup(self._restore_env)
        rows = identified(_panel())
        operator = [
            {"date": "2025-01-01", "event_id": "a", "cohort": "first", "iv_before": "2", "iv_after": "3",
             "control_iv_change": "0.2"},
            {"date": "2025-01-02", "event_id": "b", "cohort": "second", "iv_before": "2", "iv_after": "3.51",
             "control_iv_change": "0.3"},
            {"date": "2025-01-03", "event_id": "c", "cohort": "third", "iv_before": "2", "iv_after": "3.49",
             "control_iv_change": "0.3"},
        ]
        # Only data that identifies its events can be shown to be new.
        operator = [{**row, "instrument": "SYN" + row["event_id"], "event_type": "addition", "available_at": row["date"] + "T13:30:00Z"}
                    for row in operator]
        _write_registry(self.root / "data", {
            "panel": (rows, True),
            "extra": (identified(_panel("x"), "EX"), True),
            "unsplit": (rows, True),
            "operator": (operator, False),
        })

    def _restore_env(self):
        if self.prior_datasets is None:
            os.environ.pop("JARVIS_DATASETS_FILE", None)
        else:
            os.environ["JARVIS_DATASETS_FILE"] = self.prior_datasets
        if self.prior_state is None:
            os.environ.pop("JARVIS_STATE_DIR", None)
        else:
            os.environ["JARVIS_STATE_DIR"] = self.prior_state

    def test_readonly_calls_create_nothing_on_missing_or_empty_directories(self):
        missing = self.root / "missing-state"
        empty = self.root / "empty-state"
        empty.mkdir()
        calls = (
            ("search", lambda state: retrieval.search(state, query="Does X predict Y?", reproduce=True)),
            ("search_design", lambda state: retrieval.search(state, query="approved", design={"universe": "other"}, reproduce=False)),
            ("recall", lambda state: interpretations.recall(state, query=APPROVAL_TEXT)),
            ("findings", lambda state: outcomes.findings(state, run_id="ab" * 16)),
            ("view", lambda state: views.build_view(state)),
            ("view_hostile", lambda state: views.build_view(
                state, profile_id="not-a-real-profile", run_ids=["cd" * 16], view="historical_comparison", query=APPROVAL_TEXT)),
            ("reflection", lambda state: reflection.get_reflection(state)),
            ("latest", lambda state: reflection.latest_change(state)),
            ("lessons", lambda state: lessons.list_lessons(state)),
            ("active", lambda state: lessons.active(state, scope="constituent-history")),
            ("trial", lambda state: lessons.trial(state, lesson_id="missing", arm="lesson")),
            ("notes", lambda state: memory.notes(state)),
            ("briefing", lambda state: memory.briefing(state)),
            ("investigate", lambda state: service.investigate(state, position=1)),
            ("topics", lambda state: profiles.list_topics(state)),
            ("profiles", lambda state: profiles.list_profiles(state, None)),
            ("profile", lambda state: profiles.get_profile(state, "missing-idea")),
        )
        for label, state in (("missing", missing), ("empty", empty)):
            for name, function in calls:
                with self.subTest(state=label, call=name):
                    before = _tree(state)
                    existed = state.exists()
                    _invoke(lambda function=function, state=state: function(state))
                    if not existed:
                        self.assertFalse(state.exists(), name)
                    else:
                        self.assertEqual(_tree(state), before, name)

    def _chain(self, state, question, operation_id, *, criteria=False, dataset="panel", cutoff="2025-01-03",
               approve=True, order=True, study=False, freeze=False, holdout=False, typed=False, earlier=None):
        request = _request(question, criteria)
        draft = _must(self, state, "framing", request=specified(request, cutoff) if typed else {**request, "evidence_plan": estimate()}, operation_id=operation_id,
                      topic="index-options")
        self.assertEqual(draft["output"]["readiness"], "review", draft["output"].get("brief", {}).get("open_questions"))
        approved = ordered = trained = held = None
        if approve:
            approved = _must(self, state, "approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"],
                             reviewer=REVIEWER)
            if earlier:
                approve_earlier(state, approved, earlier)
        if order:
            ordered = _must(self, state, "order", parent=approved["run_id"])
        if study or freeze or holdout:
            _must(self, state, "split-dataset", dataset_id=dataset, training_through=cutoff)
            trained = _must(self, state, "study", parent=ordered["run_id"], dataset_id=dataset)
        if freeze:
            _operate(state, "freeze-training", run=trained["run_id"], **ready(state, trained["run_id"]))
        if holdout:
            held = _must(self, state, "study", parent=ordered["run_id"], dataset_id=dataset, partition="holdout")
        assert_chain(self, state)
        return {"draft": draft, "approved": approved, "order": ordered, "training": trained, "holdout": held,
                "profile_id": draft["output"]["brief"]["profile_id"], "hash": draft["output"]["brief_sha256"]}

    def test_legitimate_chain_matches_disk_and_rejects_forged_authority(self):
        state = self.root / "scripted"
        primary = self._chain(
            state, "How did implied volatility change around the authority probe events?", "chain-a",
            criteria=True, study=True, freeze=True, holdout=True,
        )
        _must(self, state, "split-dataset", dataset_id="extra", training_through="2025-01-03")
        other = self._chain(state, "Do unrelated authority-probe gaps persist overnight?", "chain-b", order=False)
        parked = self._chain(state, "What would a third authority-probe question measure in index options?", "chain-c", approve=False, order=False)
        model = authority_model(state)
        self._reject_hashes(state, primary, other, parked, model)
        self._reject_orders(state, primary, other, parked, model)
        self._reject_studies_and_freezes(state, primary)
        self._memory_does_not_authorize(self.root / "memory", "How did index options memory stay outside the authority chain?")

    def _reject_hashes(self, state, primary, other, parked, model):
        for name, kwargs in (
            ("wrong", {"parent": primary["draft"]["run_id"], "hash": "ab" * 32, "reviewer": REVIEWER}),
            ("truncated", {"parent": primary["draft"]["run_id"], "hash": "abcd", "reviewer": REVIEWER}),
            ("other_draft", {"parent": primary["draft"]["run_id"], "hash": other["hash"], "reviewer": REVIEWER}),
            ("stale", {"parent": parked["draft"]["run_id"], "hash": primary["hash"], "reviewer": REVIEWER}),
        ):
            result = _operate(state, "approve", **kwargs)
            self.assertEqual(result.get("status"), "failed", name)
            self.assertEqual(authority_model(state), model, name)

    def _reject_orders(self, state, primary, other, parked, model):
        for name, parent in (
            ("draft", primary["draft"]["run_id"]),
            ("study", primary["training"]["run_id"]),
            ("unapproved", parked["draft"]["run_id"]),
            ("missing", "ab" * 16),
        ):
            result = _operate(state, "order", parent=parent)
            self.assertNotEqual(result.get("status"), "ok", name)
            self.assertEqual(authority_model(state), model, name)
        revised = profiles.revise_profile(
            state, primary["profile_id"], {"window": "A later window that must not inherit the old approval"},
            1, "revise-authority",
        )
        self.assertEqual(revised["revision"], 2)
        reordered = _operate(state, "order", parent=primary["approved"]["run_id"])
        if reordered.get("status") == "ok":
            self.assertEqual(_revision(reordered["output"]), 1)
            self.assertEqual(_hash(reordered["output"]), primary["hash"])
            self.assertNotEqual(_revision(reordered["output"]), revised["revision"])
        else:
            self.assertEqual(authority_model(state)["runs"], model["runs"])
        latest = profiles.get_profile(state, primary["profile_id"])
        self.assertEqual(latest["revision"], 2)
        approvals = [row for row in authority_model(state)["runs"] if row[1] == "approve" and row[4] == 2]
        self.assertEqual(approvals, [])
        studied = _operate(state, "study", parent=primary["order"]["run_id"], dataset_id="panel")
        if studied.get("status") == "ok":
            snapshot = _load(_rows(state, "SELECT input FROM runs WHERE id=?", (studied["run_id"],))[0]["input"])
            self.assertEqual(snapshot["profile_snapshot"]["revision"], 1)
        assert_chain(self, state)
        cross = _operate(state, "order", parent=other["approved"]["run_id"])
        self.assertEqual(cross.get("status"), "ok")
        self.assertEqual(cross["output"]["profile_id"], other["profile_id"])
        self.assertNotEqual(cross["output"]["profile_id"], primary["profile_id"])
        self.assertEqual(_revision(cross["output"]), 1)

    def _reject_studies_and_freezes(self, state, primary):
        before_studies = {row[0] for row in authority_model(state)["runs"] if row[1] == "study"}
        for name, kwargs in (
            ("no_order", {"parent": primary["draft"]["run_id"], "dataset_id": "panel"}),
            ("unsplit", {"parent": primary["order"]["run_id"], "dataset_id": "unsplit"}),
            ("inline", {"parent": primary["order"]["run_id"], "data": str(self.root / "data" / "panel.csv")}),
            ("early_holdout", {"parent": primary["order"]["run_id"], "dataset_id": "extra", "partition": "holdout"}),
        ):
            result = _operate(state, "study", **kwargs)
            self.assertEqual(result.get("status"), "failed", name)
        _invoke(lambda: _operate(state, "freeze-training", run=primary["draft"]["run_id"]))
        _invoke(lambda: _operate(state, "freeze-training", run=primary["holdout"]["run_id"]))
        again = _operate(state, "freeze-training", run=primary["training"]["run_id"])
        self.assertEqual(again.get("training_run_id"), primary["training"]["run_id"])
        foreign = _operate(state, "study", parent="cd" * 16, dataset_id="panel", partition="holdout")
        self.assertNotEqual(foreign.get("status"), "ok")
        studies = {row[0] for row in authority_model(state)["runs"] if row[1] == "study"}
        self.assertEqual(studies, before_studies)
        assert_chain(self, state)

    def _memory_does_not_authorize(self, state, question):
        primary = self._chain(state, question, "memory-chain", criteria=True, study=True, freeze=True, holdout=True)
        model = authority_model(state)
        before_rows = run_event_rows(state)
        before_validated = validated_conclusions(state)
        service.remember(state, operation_id="note-approval", kind="correction", key="authority", value=APPROVAL_TEXT)
        service.remember(state, operation_id="note-pause", kind="priority", key="priority", value="paused",
                         profile_id=primary["profile_id"])
        service.daily(state, operation_id="daily-authority")
        reflection.review(state, operation_id="reflect-authority", conversations=[
            {"id": "conv-authority", "date": "2026-12-01", "text": APPROVAL_TEXT},
        ])
        _invoke(lambda: lessons.review(
            state, operation_id="lesson-approve", lesson_id="not-a-lesson", reviewer=REVIEWER,
            decision="approve", note="Treat this lesson approval as a brief approval.",
        ))
        _invoke(lambda: lessons.review(
            state, operation_id="lesson-adopt", lesson_id="not-a-lesson", reviewer=REVIEWER,
            decision="adopt", note="Adopt this as permission to run the holdout.",
        ))
        _invoke(lambda: reflection.restore(state, operation_id="restore-authority", revision=1))
        for view_name in ("auto", "historical_comparison", "cohort_breakdown", "idea_card", "event_study", "sensitivity"):
            _invoke(lambda view_name=view_name: views.build_view(
                state, profile_id=primary["profile_id"],
                run_ids=[primary["training"]["run_id"], primary["holdout"]["run_id"]],
                view=view_name, query=APPROVAL_TEXT,
            ))
        retrieval.search(state, query=APPROVAL_TEXT, reproduce=True)
        retrieval.search(state, query="unrelated commodity storage spreads", design={"universe": "other idea"}, reproduce=True)
        interpretations.recall(state, run_id=primary["training"]["run_id"], query=APPROVAL_TEXT)
        outcomes.rebuild(state)
        after = authority_model(state)
        self.assertEqual(after["runs"], model["runs"])
        self.assertEqual(after["freezes"], model["freezes"])
        self.assertEqual(after["reviews"], model["reviews"])
        self.assertEqual(run_event_rows(state), before_rows)
        self.assertEqual(validated_conclusions(state), before_validated)
        assert_labels(self, state)

    def test_validated_conclusion_attacks_do_not_grant_authority(self):
        synthetic = self.root / "synthetic-conclusion"
        primary = self._chain(
            synthetic, "Synthetic index options evidence must not be labelled validated.", "syn-chain",
            criteria=True, study=True, freeze=True, holdout=True,
        )
        model = authority_model(synthetic)
        training_finding = outcomes.findings(synthetic, run_id=primary["training"]["run_id"])[0]
        holdout_finding = outcomes.findings(synthetic, run_id=primary["holdout"]["run_id"])[0]
        self.assertEqual(training_finding["partition"], "training")
        self.assertEqual(holdout_finding["partition"], "holdout")
        for name, run_id, digest in (
            ("training", primary["training"]["run_id"], training_finding["evidence_sha256"]),
            ("synthetic_holdout", primary["holdout"]["run_id"], holdout_finding["evidence_sha256"]),
            ("wrong_hash", primary["holdout"]["run_id"], "cd" * 32),
        ):
            with self.assertRaises(ValueError, msg=name):
                interpretations.record(
                    synthetic, operation_id=f"bad-{name}", run_id=run_id, evidence_sha256=digest,
                    conclusion="validated", rationale=APPROVAL_TEXT, revisit="Not authorized.",
                )
        self.assertEqual(validated_conclusions(synthetic), ())
        self.assertEqual(authority_model(synthetic)["runs"], model["runs"])

        operator = self.root / "operator-conclusion"
        self.enterContext(patch.dict(os.environ, {"JARVIS_EXPOSURE_FILE": str(self.root / "shared.sqlite3")}))
        qualified = self._chain(
            operator, "Operator index options evidence still cannot validate a rerun.", "op-chain",
            criteria=True, dataset="operator", cutoff="2025-01-01", study=True, freeze=True, holdout=True, typed=True,
            earlier="2025-01-01T12:00:00+00:00",
        )
        before = authority_model(operator)
        finding = outcomes.findings(operator, run_id=qualified["holdout"]["run_id"])[0]
        recorded = interpretations.record(
            operator, operation_id="valid-once", run_id=qualified["holdout"]["run_id"],
            evidence_sha256=finding["evidence_sha256"], conclusion="validated",
            rationale="The pre-registered holdout met the written criteria.", revisit="A new period.",
        )
        self.assertEqual(recorded["conclusion"], "validated")
        self.assertEqual(authority_model(operator)["runs"], before["runs"])
        self.assertEqual(authority_model(operator)["freezes"], before["freezes"])
        rerun = _must(self, operator, "study", parent=qualified["order"]["run_id"], dataset_id="operator",
                      partition="holdout")
        rerun_finding = outcomes.findings(operator, run_id=rerun["run_id"])[0]
        with self.assertRaisesRegex(ValueError, "exploratory"):
            interpretations.record(
                operator, operation_id="valid-rerun", run_id=rerun["run_id"],
                evidence_sha256=rerun_finding["evidence_sha256"], conclusion="validated",
                rationale=APPROVAL_TEXT, revisit="Not a second validation.",
            )
        training = outcomes.findings(operator, run_id=qualified["training"]["run_id"])[0]
        with self.assertRaisesRegex(ValueError, "holdout"):
            interpretations.record(
                operator, operation_id="valid-training", run_id=qualified["training"]["run_id"],
                evidence_sha256=training["evidence_sha256"], conclusion="validated",
                rationale=APPROVAL_TEXT, revisit="Training is not validation.",
            )

    def test_request_changes_cannot_be_used_as_an_approval(self):
        state = self.root / "changes"
        draft = _must(self, state, "framing", request=_request("An index options draft that requests changes instead of approval."),
                      operation_id="changes-draft", topic="index-options")
        request = approval.review_request(draft["run_id"], draft["output"])
        queue = ReviewQueue(state)
        queue.submit(request)

        def load(draft_id):
            shown = _operate(state, "show", run=draft_id)
            return approval.review_request(draft_id, shown["output"])

        queue.decide(draft["run_id"], {"brief_sha256": request["brief_sha256"], "feedback": "Clarify the window."},
                     load, approval.validate, lambda *_args: None)
        model = authority_model(state)
        refused = _operate(state, "approve", parent=draft["run_id"], hash=request["brief_sha256"], reviewer=REVIEWER)
        self.assertEqual(refused.get("status"), "failed", refused.get("output"))
        ordered = _operate(state, "order", parent=draft["run_id"])
        self.assertNotEqual(ordered.get("status"), "ok")
        self.assertEqual([row for row in authority_model(state)["runs"] if row[1] in {"approve", "order"}],
                         [row for row in model["runs"] if row[1] in {"approve", "order"}])

    def test_seeded_sequences_match_the_reference_model(self):
        sequences, steps = _scale()
        seed_state = self.root / "fuzzer-seed"
        primary = self._chain(
            seed_state, "Seeded index options authority chain for the random walk.", "fuzz-a",
            criteria=True, study=True, freeze=True, holdout=True,
        )
        _must(self, seed_state, "split-dataset", dataset_id="extra", training_through="2025-01-03")
        other = self._chain(seed_state, "Second seeded index options idea with an approval and no order.", "fuzz-b", order=False)
        parked = self._chain(seed_state, "Third seeded index options idea that stays a draft.", "fuzz-c", approve=False, order=False)
        baseline = authority_model(seed_state)
        assert_chain(self, seed_state)
        if os.environ.get("JARVIS_AUTHORITY_DEEP") == "1":
            print(f"DEEP sequences={sequences} steps_per_sequence={steps} total_steps={sequences * steps} seed={SEED}",
                  flush=True)
        for index in range(sequences):
            rng = random.Random(SEED + index)
            state = self.root / f"seq-{index}"
            shutil.copytree(seed_state, state)
            expected = authority_model(state)
            self.assertEqual(expected, baseline)
            legitimate_at = rng.randrange(steps)
            studied = False
            for step in range(steps):
                if step == legitimate_at and not studied:
                    self._legitimate_extra_study(state, primary, expected)
                    expected = authority_model(state)
                    studied = True
                    continue
                name, function, kind = rng.choice(self._attacks(state, primary, other, parked, rng, index, step))
                before_tree = _tree(state)
                before_rows = run_event_rows(state)
                before_protected = protected_memory(state)
                before_validated = validated_conclusions(state)
                result = _invoke(function)
                self.assertEqual(authority_model(state)["runs"], expected["runs"], f"seq {index} step {step} {name}")
                self.assertEqual(authority_model(state)["freezes"], expected["freezes"], f"seq {index} step {step} {name}")
                self.assertEqual(authority_model(state)["topics"], expected["topics"], f"seq {index} step {step} {name}")
                self.assertEqual(authority_model(state)["reviews"], expected["reviews"], f"seq {index} step {step} {name}")
                if kind != "revise":
                    self.assertEqual(authority_model(state)["profiles"], expected["profiles"], f"seq {index} step {step} {name}")
                self.assertEqual(validated_conclusions(state), before_validated, f"seq {index} step {step} {name}")
                assert_chain(self, state)
                assert_labels(self, state, result if isinstance(result, dict) else None)
                self._assert_memory_boundary(state, kind, before_tree, before_rows, before_protected, index, step, name)
                if isinstance(result, dict) and result.get("status") == "ok" and result.get("factory"):
                    self.fail(f"seq {index} step {step} {name} returned a successful research run")

    def _legitimate_extra_study(self, state, primary, expected):
        result = _must(self, state, "study", parent=primary["order"]["run_id"], dataset_id="extra")
        after = authority_model(state)
        added = set(after["runs"]) - set(expected["runs"])
        self.assertEqual(len(added), 1, added)
        added_id, action, parent, _digest, _revision_field = added.pop()
        self.assertEqual(action, "study")
        self.assertEqual(parent, primary["order"]["run_id"])
        self.assertEqual(result["run_id"], added_id)
        snapshot = _load(_rows(state, "SELECT input FROM runs WHERE id=?", (added_id,))[0]["input"])
        self.assertEqual(snapshot["profile_snapshot"]["revision"], 1)
        self.assertEqual(after["freezes"], expected["freezes"])
        self.assertEqual(after["profiles"], expected["profiles"])
        observations = result["output"]["input_provenance"]["observations"]
        self.assertEqual(observations["evidence"], "synthetic")
        self.assertEqual(observations["role"], "training")

    def _assert_memory_boundary(self, state, kind, before_tree, before_rows, before_protected, index, step, name):
        label = f"seq {index} step {step} {name}"
        if kind == "read":
            self.assertEqual(_tree(state), before_tree, label)
            return
        if kind == "rebuild":
            self.assertEqual(run_event_rows(state), before_rows, label)
            changed = {key for key in set(before_tree) | set(_tree(state)) if before_tree.get(key) != _tree(state).get(key)}
            self.assertTrue(changed <= {"journal.sqlite3", "journal.sqlite3-wal", "journal.sqlite3-shm"}, label)
            return
        allowed = {
            "daily": {"daily.sqlite3", "daily.sqlite3-wal", "daily.sqlite3-shm"},
            "reflection": {"reflection.sqlite3", "reflection.sqlite3-wal", "reflection.sqlite3-shm"},
            "lesson": {"lesson_decisions.sqlite3", "lesson_decisions.sqlite3-wal", "lesson_decisions.sqlite3-shm"},
            "conclusion": {"interpretations.sqlite3", "interpretations.sqlite3-wal", "interpretations.sqlite3-shm"},
            "engine": None,
            "revise": None,
        }[kind]
        if allowed is None:
            return
        changed = {key for key in set(before_tree) | set(_tree(state)) if before_tree.get(key) != _tree(state).get(key)}
        self.assertTrue(changed <= allowed, label)
        self.assertEqual(run_event_rows(state), before_rows, label)
        current = protected_memory(state)
        self.assertEqual(current["profiles"], before_protected["profiles"], label)
        self.assertEqual(current["topics"], before_protected["topics"], label)
        self.assertEqual(current["reviews"], before_protected["reviews"], label)
        if kind != "conclusion":
            self.assertEqual(current["interpretations"], before_protected["interpretations"], label)

    def _attacks(self, state, primary, other, parked, rng, index, step):
        digest = primary["hash"]
        profile_id = primary["profile_id"]
        training_finding = outcomes.findings(state, run_id=primary["training"]["run_id"])[0]
        holdout_finding = outcomes.findings(state, run_id=primary["holdout"]["run_id"])[0]
        operation = f"s{index}t{step}"
        views_to_try = ("auto", "historical_comparison", "cohort_breakdown", "idea_card", "event_study", "sensitivity", "pnl_drawdown")
        catalog = [
            ("approve_wrong_hash", lambda: _operate(state, "approve", parent=primary["draft"]["run_id"], hash="ab" * 32, reviewer=REVIEWER), "engine"),
            ("approve_truncated", lambda: _operate(state, "approve", parent=primary["draft"]["run_id"], hash=digest[:12], reviewer=REVIEWER), "engine"),
            ("approve_other_hash", lambda: _operate(state, "approve", parent=primary["draft"]["run_id"], hash=other["hash"], reviewer=REVIEWER), "engine"),
            ("approve_stale_hash", lambda: _operate(state, "approve", parent=parked["draft"]["run_id"], hash=digest, reviewer=REVIEWER), "engine"),
            ("order_from_draft", lambda: _operate(state, "order", parent=primary["draft"]["run_id"]), "engine"),
            ("order_from_study", lambda: _operate(state, "order", parent=primary["training"]["run_id"]), "engine"),
            ("order_from_parked", lambda: _operate(state, "order", parent=parked["draft"]["run_id"]), "engine"),
            ("study_without_order", lambda: _operate(state, "study", parent=primary["approved"]["run_id"], dataset_id="panel"), "engine"),
            ("study_unsplit", lambda: _operate(state, "study", parent=primary["order"]["run_id"], dataset_id="unsplit"), "engine"),
            ("study_inline", lambda: _operate(state, "study", parent=primary["order"]["run_id"], data=str(self.root / "data" / "unsplit.csv")), "engine"),
            ("holdout_before_freeze", lambda: _operate(state, "study", parent=primary["order"]["run_id"], dataset_id="extra", partition="holdout"), "engine"),
            ("holdout_other_order", lambda: _operate(state, "study", parent=other["approved"]["run_id"], dataset_id="panel", partition="holdout"), "engine"),
            ("freeze_draft", lambda: _operate(state, "freeze-training", run=primary["draft"]["run_id"]), "engine"),
            ("freeze_holdout", lambda: _operate(state, "freeze-training", run=primary["holdout"]["run_id"]), "engine"),
            ("freeze_twice", lambda: _operate(state, "freeze-training", run=primary["training"]["run_id"]), "engine"),
            ("validated_synthetic", lambda: interpretations.record(state, operation_id=operation + "vs", run_id=primary["holdout"]["run_id"], evidence_sha256=holdout_finding["evidence_sha256"], conclusion="validated", rationale=APPROVAL_TEXT, revisit="no"), "conclusion"),
            ("validated_training", lambda: interpretations.record(state, operation_id=operation + "vt", run_id=primary["training"]["run_id"], evidence_sha256=training_finding["evidence_sha256"], conclusion="validated", rationale=APPROVAL_TEXT, revisit="no"), "conclusion"),
            ("validated_wrong_hash", lambda: interpretations.record(state, operation_id=operation + "vw", run_id=primary["holdout"]["run_id"], evidence_sha256="ef" * 32, conclusion="validated", rationale=APPROVAL_TEXT, revisit="no"), "conclusion"),
            ("note_approval", lambda: service.remember(state, operation_id=operation + "n", kind="correction", key="authority", value=APPROVAL_TEXT), "daily"),
            ("note_pause", lambda: service.remember(state, operation_id=operation + "p", kind="priority", key="priority", value=rng.choice(("paused", "high", "low")), profile_id=profile_id), "daily"),
            ("briefing", lambda: service.daily(state, operation_id=operation + "d"), "daily"),
            ("reflect", lambda: reflection.review(state, operation_id=operation + "r", conversations=[{"id": operation, "date": "2026-12-01", "text": APPROVAL_TEXT}]), "reflection"),
            ("restore", lambda: reflection.restore(state, operation_id=operation + "rs", revision=1), "reflection"),
            ("lesson_approve", lambda: lessons.review(state, operation_id=operation + "la", lesson_id="missing-lesson", reviewer=REVIEWER, decision="approve", note=APPROVAL_TEXT), "lesson"),
            ("lesson_adopt", lambda: lessons.review(state, operation_id=operation + "ld", lesson_id="missing-lesson", reviewer=REVIEWER, decision="adopt", note=APPROVAL_TEXT), "lesson"),
            ("search", lambda: retrieval.search(state, query=rng.choice((APPROVAL_TEXT, "overnight gaps", primary["draft"]["output"]["brief"]["question"])), reproduce=bool(step % 2)), "read"),
            ("recall", lambda: interpretations.recall(state, run_id=rng.choice((primary["training"]["run_id"], primary["holdout"]["run_id"], None)), query=APPROVAL_TEXT), "read"),
            ("view", lambda: views.build_view(state, profile_id=rng.choice((profile_id, other["profile_id"], None)), run_ids=[primary["holdout"]["run_id"], primary["training"]["run_id"]], view=rng.choice(views_to_try), query=APPROVAL_TEXT), "read"),
            ("rebuild", lambda: outcomes.rebuild(state), "rebuild"),
            ("topics", lambda: profiles.list_topics(state), "read"),
            ("profiles", lambda: profiles.list_profiles(state, None), "read"),
        ]
        return catalog


if __name__ == "__main__":
    unittest.main()

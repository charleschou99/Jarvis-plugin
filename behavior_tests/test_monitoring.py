"""Checks before a run, counts against the host's limits, and alerts. Every count is recounted here from the raw tables."""
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
import blind_reference  # noqa: E402
from holdout_fixtures import JournalCase, dump, known  # noqa: E402

from policy_support import BEN, FundCase  # noqa: E402
from test_attempts import panel  # noqa: E402
import test_standing  # noqa: E402
from kit import blind, gate, monitoring, outcomes, standing  # noqa: E402
import run  # noqa: E402

ROOT = Path(run.__file__).resolve().parent


def limits_file(path, *, limit=1, drop=(), window=30, **changes):
    """Limits that nothing exceeds, apart from the changes. All are shares except the seconds of ``run_time``."""
    entry = {"limit": limit, "owner": "head of research", "response": "Stop and look at each case."}
    metrics = {name: dict(entry) for name in monitoring.METRICS if name not in drop}
    if "run_time" in metrics:
        metrics["run_time"]["limit"] = 1000
    for name, change in changes.items():
        metrics[name] = {key: value for key, value in {**metrics.get(name, {}), **change}.items() if value is not None}
    path.write_text(json.dumps({"schema": "jarvis-limits/1", **({"window_days": window} if window else {}), "metrics": metrics,
                                "tell": ["head of research", "risk"]}), encoding="utf-8")
    os.environ["JARVIS_LIMITS_FILE"] = str(path)


def recounted(root, state, history=None):
    """(numerator, denominator) of each metric, from the raw rows, without the product's queries. The window is all of time."""
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db:
        runs = [dict(zip(("id", "action", "status", "created", "output", "telemetry"), row)) for row in
                db.execute("SELECT id, action, status, created, output, telemetry FROM runs")]
        sources = dict(db.execute("SELECT seq, source FROM attempts"))
        ends = [(attempt, at, json.loads(text)["ending"]) for attempt, at, kind, text in db.execute("SELECT attempt, at, kind, details FROM attempt_events")
                if kind == "ended" and sources[attempt] == "study"]
        ids = dict(db.execute("SELECT seq, id FROM attempts"))
        blind = [json.loads(text)["outcome"] for kind, text in db.execute("SELECT kind, details FROM events") if kind == "blind_comparison"]
        used = [name for name, in db.execute("SELECT dataset_id FROM dataset_splits")]
    holdouts = []
    for row in runs:
        if row["action"] == "study" and row["status"] == "ok":
            output = json.loads(row["output"])
            if output["input_provenance"]["observations"]["role"] == "holdout":
                holdouts.append(output["exposure"]["holdout_freshness"])
    models = [found["configuration"] for row in runs if (found := json.loads(row["telemetry"] or "{}")).get("configuration")]
    registry = json.loads(Path(os.environ["JARVIS_DATASETS_FILE"]).read_text(encoding="utf-8"))
    changed = 0
    for name in used:
        path = Path(os.environ["JARVIS_DATASETS_FILE"]).parent / registry[name]["path"]
        changed += not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != registry[name]["sha256"]
    created = {row["id"]: datetime.fromisoformat(row["created"]) for row in runs}
    seconds = [round((datetime.fromisoformat(at) - created[ids[attempt]]).total_seconds(), 3) for attempt, at, ending in ends if ending in ("completed", "failed")]
    found = {
        "failed_calls": (sum(row["status"] == "failed" for row in runs), len(runs)),
        "refused_and_aborted_studies": (sum(ending in ("refused", "aborted") for _, _, ending in ends), len(ends)),
        "blind_disagreements": (blind.count("disagreed"), len(blind)),
        "exposure_conflicts": (sum(value != "fresh" for value in holdouts), len(holdouts)),
        "missing_sources": (changed, len(used)),
        "unknown_model_revisions": (sum("model_revision" in item["unknown"] for item in models), len(models)),
        "run_time": (sum(seconds), len(seconds))}
    if history:
        with closing(sqlite3.connect(history)) as db:
            decisions = [allow for allow, in db.execute("SELECT allow FROM authority_log")]
        found["denied_calls"] = (decisions.count(0), len(decisions))
    return found


class MonitorCase(JournalCase):
    def setUp(self):
        super().setUp()
        for name in ("JARVIS_LIMITS_FILE", "JARVIS_ALERT_DIR", "JARVIS_APPROVED_BUILD"):
            os.environ.pop(name, None)
        self.enterContext(patch("holdout_fixtures.approve_earlier"))  # The counts are about a window of time, so every run keeps its own.
        self.real("one", known("AAA"))
        self.state, self.limits = self.desk.state, self.root / "limits.json"

    def compare(self, found):
        for name, (numerator, denominator) in recounted(self.root, self.state).items():
            line = found["metrics"][name]
            self.assertAlmostEqual(float(line["numerator"]), numerator, places=2, msg=name)
            self.assertEqual(line["denominator"], denominator, name)

    def trained(self):
        order = self.desk.order(typed="2025-01-31")
        self.desk.split("one")
        return order, self.desk.study(order, "one")


class BeforeTests(MonitorCase):
    def test_a_stale_source_file_stops_the_study_before_a_row_is_read(self):
        order, _ = self.trained()
        path = self.data / "one.csv"
        good = path.read_bytes()
        path.write_bytes(good + b"\n")
        with patch("kit.datasets.require_split", side_effect=AssertionError("a row was read")):
            self.assertIn("The source file of one is not the registered one", self.desk.refused("study", parent=order, dataset_id="one", partition="training"))
        found = monitoring.preflight(self.state, order, ["one"])
        self.assertEqual((found["may_start"], found["checks"]["source_file"]["status"]), (False, "failed"))
        path.write_bytes(good)
        self.assertEqual(self.desk.study(order, "one")["status"], "ok")
        path.unlink()  # The rows are in the journal since the split.
        self.assertEqual(monitoring.preflight(self.state, order, ["one"])["checks"]["source_file"]["status"], "not checked")
        self.assertEqual(self.desk.study(order, "one")["status"], "ok")

    def test_preflight_answers_every_question_and_changes_nothing(self):
        order, _ = self.trained()
        before = dump(self.state)
        found = monitoring.preflight(self.state, order, ["one"], "holdout")
        self.assertEqual(dump(self.state), before)
        self.assertFalse(found["may_start"], "the training choices are not frozen")
        self.assertEqual({name for name, check in found["checks"].items() if check["status"] == "failed"}, {"holdout"})
        for name, check in found["checks"].items():
            self.assertIn(check["status"], ("ok", "failed", "not checked"), name)
            self.assertTrue(check["reason"], name)
        self.assertEqual(found["checks"]["identity_and_policy"]["status"], "not checked")
        self.assertTrue(monitoring.preflight(self.state, order, ["one"])["may_start"])

    def test_an_approved_build_that_is_not_the_running_one_stops_studies_and_conclusions(self):
        order, done = self.trained()
        running = monitoring.build_digest()
        finding = outcomes.findings(self.state, run_id=done["run_id"])[0]
        conclude = ("record", done["run_id"], finding["evidence_sha256"])
        from kit import interpretations

        def record(name):
            return interpretations.record(self.state, operation_id=name, run_id=conclude[1], evidence_sha256=conclude[2], conclusion="inconclusive",
                                          rationale="r", revisit="v")
        os.environ["JARVIS_APPROVED_BUILD"] = "0" * 64
        self.assertIn(f"This is build {running}", self.desk.refused("study", parent=order, dataset_id="one", partition="training"))
        self.assertIn("approves", self.desk.refused("freeze-training", run=done["run_id"]))
        with self.assertRaisesRegex(ValueError, "Install the approved build"):
            record("a")
        os.environ["JARVIS_APPROVED_BUILD"] = running
        again = self.desk.study(order, "one")
        record("b")
        standing.withdraw(self.state, "build", running, reason="Wrong sum.", by="Ana Petrova")
        states = [outcomes.findings(self.state, run_id=item["run_id"])[0]["evidence_status"] for item in (done, again)]
        self.assertEqual(states, ["verified", "withdrawn"], "only the run made under a named build is known")
        self.assertIn("withdrawn or suspended", self.desk.refused("study", parent=order, dataset_id="one", partition="training"))

    def test_the_build_digest_is_the_release_digest_of_the_same_files(self):
        from release import checks
        with TemporaryDirectory() as folder:
            tree = Path(folder) / "tree"
            # Everything but notes, tests and folders that never run, as a release would hold it.
            for path in ROOT.rglob("*"):
                name = path.relative_to(ROOT)
                left_out = name.parts[0] in (".git", ".github", ".claude", ".codex", "var", "tests", "behavior_tests", "docs", "clients", "release") or "__pycache__" in name.parts
                if path.is_file() and not left_out and (len(name.parts) > 1 or path.suffix not in ("", ".md")):
                    target = tree / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
            with patch.object(checks, "require"):  # The release code hashes the benchmark, whose main file a plugin has not.
                self.assertEqual(monitoring.build_digest(tree), checks.digest(tree))
            self.assertEqual(monitoring.build_digest(tree), monitoring.build_digest())
            (tree / "kit/study.py").write_bytes((tree / "kit/study.py").read_bytes() + b"#")
            self.assertNotEqual(monitoring.build_digest(tree), monitoring.build_digest())

    def test_a_file_that_can_run_or_is_shown_changes_the_build(self):
        with TemporaryDirectory() as folder:
            tree = Path(folder) / "tree"
            shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns(".git", "__pycache__", "var"))
            approved = monitoring.build_digest(tree)
            for name in ("decimal/__init__.py", "json.py", "kit/sub/__init__.py", "kit/fast.pyd", "colleague/memory.py", "ui_assets/research_view.html",
                         "review_assets/review-math.js", "examples/index-events-split.csv", "requirements-live.txt", "recipes/new.json", "skills/study/SKILL.md", "plugin.json"):
                with self.subTest(name):
                    path = tree / name
                    before = path.read_bytes() if path.is_file() else None
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes((before or b"") + b"x")
                    self.assertNotEqual(monitoring.build_digest(tree), approved, "changed" if before else "added")
                    path.unlink()
                    (self.assertNotEqual if before else self.assertEqual)(monitoring.build_digest(tree), approved, "removed")
                    if before:
                        path.write_bytes(before)
                    self.assertEqual(monitoring.build_digest(tree), approved)
            for name in ("__pycache__/x.pyc", "kit/__pycache__/x.pyc", "var/journal.sqlite3", ".git/HEAD", "README.md", ".env", "tests/new.py", "docs/new.md", "records/journal.sqlite3",
                         "records/profiles/a/1.json"):
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                (tree / name).write_bytes(b"x")
                self.assertEqual(monitoring.build_digest(tree, tree / "records"), approved, name)
            self.assertNotEqual(monitoring.build_digest(tree), approved, "a folder nobody named as the state folder counts")
            (tree / "records/__init__.py").write_bytes(b"x")
            self.assertNotEqual(monitoring.build_digest(tree, tree / "records"), approved, "code does not hide among records")

    def test_a_linked_folder_counts_and_one_that_leads_back_is_refused(self):
        def link(path, target):
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(path))
            else:
                path.symlink_to(target, target_is_directory=True)
        with TemporaryDirectory() as folder:
            tree, other = Path(folder) / "tree", Path(folder) / "other"
            for path in (tree / "kit", other):
                path.mkdir(parents=True)
            (tree / "server.py").write_bytes(b"x")
            (other / "__init__.py").write_bytes(b"x")
            before = monitoring.build_digest(tree)
            link(tree / "decimal", other)
            linked = monitoring.build_digest(tree)
            self.assertNotEqual(linked, before)
            (other / "__init__.py").write_bytes(b"y")
            self.assertNotEqual(monitoring.build_digest(tree), linked)
            link(tree / "kit/again", tree / "kit")
            with self.assertRaisesRegex(OSError, "leads back"):
                monitoring.build_digest(tree)

    def test_records_inside_the_installation_do_not_change_the_running_build(self):
        order, _ = self.trained()
        with TemporaryDirectory() as folder:
            tree = Path(folder) / "tree"
            shutil.copytree(ROOT, tree, ignore=shutil.ignore_patterns(".git", "__pycache__", "var", "tests", "behavior_tests"))
            approved = monitoring.build_digest(tree)
            shutil.copytree(self.state, tree / "records")
            code = "import json, sys; from kit import monitoring; print(json.dumps(monitoring.preflight(sys.argv[1], sys.argv[2], ['one'])))"
            done = subprocess.run([sys.executable, "-B", "-c", code, str(tree / "records"), order], cwd=tree, capture_output=True, text=True,
                                  env={**os.environ, "JARVIS_APPROVED_BUILD": approved})
            self.assertEqual(done.returncode, 0, done.stderr)
            found = json.loads(done.stdout)
            self.assertEqual((found["running_build"], found["checks"]["approved_build"]["status"]), (approved, "ok"))


class CountTests(MonitorCase):
    def busy(self):
        order, _ = self.trained()
        self.desk.refused("study", parent=order, dataset_id="one", partition="holdout")
        self.desk.refused("study", parent=order, dataset_id="none", partition="training")
        return order

    def test_counts_match_a_separate_count(self):
        self.busy()
        limits_file(self.limits)
        before = dump(self.state)
        found = monitoring.report(self.state)
        self.assertEqual(dump(self.state), before)
        self.compare(found)
        self.assertEqual(found["metrics"]["failed_calls"]["numerator"], "2")

    def test_results_that_no_longer_verify_match_a_separate_count(self):
        order, done = self.trained()
        self.desk.study(order, "one")
        self.assertEqual(monitoring.report(self.state, days=30)["metrics"]["unverified_results"]["numerator"], "0")
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            output = json.loads(db.execute("SELECT output FROM runs WHERE id=?", (done["run_id"],)).fetchone()[0])
            db.execute("UPDATE runs SET output=? WHERE id=?", (json.dumps({**output, "mean_excess_change": "9.9"}), done["run_id"]))
        # Each stored average against the average of the stored rows.
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            wrong = []
            for text, result in db.execute("SELECT input, output FROM runs WHERE action='study'"):
                rows = json.loads(text)["rows"]
                mean = sum(Decimal(row["iv_after"]) - Decimal(row["iv_before"]) - Decimal(row["control_iv_change"]) for row in rows) / len(rows)
                wrong.append(abs(mean - Decimal(json.loads(result)["mean_excess_change"])) > Decimal("0.0001"))
        line = monitoring.report(self.state, days=30)["metrics"]["unverified_results"]
        self.assertEqual((line["numerator"], line["denominator"]), (str(sum(wrong)), len(wrong)))
        self.assertEqual(wrong, [True, False])

    def test_a_study_that_came_back_counts_by_its_last_ending(self):
        """A person said that it had stopped, and then it finished."""
        _, done = self.trained()
        before = monitoring.report(self.state, days=30)["metrics"]
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            attempt, at, details = db.execute("SELECT e.attempt, e.at, e.details FROM attempt_events e JOIN attempts a ON a.seq=e.attempt WHERE a.id=? AND e.kind='ended'", (done["run_id"],)).fetchone()
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute(f'DROP TRIGGER "{name}"')
            db.execute("UPDATE attempt_events SET details=? WHERE attempt=? AND kind='ended'", (json.dumps({"ending": "aborted", "result_seen": False}), attempt))
            db.execute("INSERT INTO attempt_events(attempt, at, kind, details) VALUES (?,?,'ended',?)", (attempt, at, details))
        after = monitoring.report(self.state, days=30)["metrics"]
        for name in ("refused_and_aborted_studies", "run_time"):
            self.assertEqual((after[name]["numerator"], after[name]["denominator"]), (before[name]["numerator"], before[name]["denominator"]), name)
        self.assertEqual((after["refused_and_aborted_studies"]["numerator"], after["run_time"]["denominator"]), ("0", 1))

    def test_every_other_count_is_right_when_it_is_not_zero(self):
        self.real("two", panel(3))
        order = self.desk.opened("one", claim="estimate")  # Without a second calculation of its own.
        holdout = self.desk.study(order, "one", "holdout")
        self.desk.study(order, "one", "holdout")  # The same holdout again is not new.
        good = self.desk.holdout("two", "second", claim="estimate")
        for run_id, shift in ((holdout["run_id"], "1"), (good["run_id"], "0")):
            answer = blind_reference.answer(blind.packet(self.state, run_id=run_id))
            answer["totals"]["value"] = str(Decimal(answer["totals"]["value"]) + Decimal(shift))
            blind.compare(self.state, answer)
        test_standing.ReachTests.discover(self)
        test_standing.ReachTests.discover(self, served=None)
        found = monitoring.report(self.state, days=30)
        self.compare(found)
        self.assertEqual({name: (found["metrics"][name]["numerator"], found["metrics"][name]["denominator"]) for name in
                          ("blind_disagreements", "exposure_conflicts", "unknown_model_revisions")},
                         {"blind_disagreements": ("1", 2), "exposure_conflicts": ("1", 3), "unknown_model_revisions": ("1", 2)})

    def test_nothing_that_is_missing_reads_fine(self):
        self.busy()
        found = monitoring.report(self.state)
        self.assertEqual(({line["state"] for line in found["metrics"].values()}, found["overall"]), ({"not set"}, "not within limits"))
        for missing in ("limit", "owner", "response"):
            limits_file(self.limits, failed_calls={missing: None})
            line = monitoring.report(self.state)["metrics"]["failed_calls"]
            self.assertEqual((line["state"], line[missing]), ("not set", "not set"), missing)
        limits_file(self.limits)
        lines = monitoring.report(self.state)["metrics"]
        self.assertEqual(lines["failed_calls"]["state"], "within limits")
        self.assertEqual(lines["blind_disagreements"]["state"], "not set", "a denominator of zero is not good news")
        self.assertEqual(lines["denied_calls"]["state"], "unknown", "no policy history")
        limits_file(self.limits, window=None)
        self.assertEqual(monitoring.report(self.state)["window"]["from"], "not set")
        self.assertNotIn("within limits", {line["state"] for line in monitoring.report(self.state)["metrics"].values()})

    def test_an_unreadable_source_or_file_reads_unknown(self):
        self.busy()
        for text in ("{", '{"schema": "jarvis-limits/1", "metrics": {"failed_call": {"limit": 1}}}', '{"schema": "jarvis-limits/1", "metrics": {"failed_calls": {"limit": "NaN"}}}',
                     '{"schema": "jarvis-limits/1", "metrics": {"failed_calls": {"limit": -1}}}', '{"schema": "jarvis-limits/1", "metrics": {"failed_calls": {"limit": true}}}',
                     '{"schema": "jarvis-limits/1", "metrics": {"missing_sources": {"limit": 5}}}'):  # Somebody who means 5 percent.
            self.limits.write_text(text, encoding="utf-8")
            os.environ["JARVIS_LIMITS_FILE"] = str(self.limits)
            self.assertEqual({line["state"] for line in monitoring.report(self.state, days=5)["metrics"].values()}, {"unknown"}, text)
        limits_file(self.limits)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("ALTER TABLE attempt_events RENAME TO moved")
        lines = monitoring.report(self.state)["metrics"]
        self.assertEqual((lines["refused_and_aborted_studies"]["state"], lines["run_time"]["state"]), ("unknown", "unknown"))
        self.assertEqual(lines["refused_and_aborted_studies"]["numerator"], "unknown")
        self.assertEqual({line["state"] for line in monitoring.report(self.root / "nowhere")["metrics"].values()}, {"unknown"})

    def test_a_clock_that_is_behind_reads_unknown(self):
        self.busy()
        limits_file(self.limits)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("INSERT INTO events(at,run_id,kind,details) SELECT ?, id, 'note', '{}' FROM runs LIMIT 1", ((datetime.now(timezone.utc) + timedelta(days=2)).isoformat(),))
        found = monitoring.report(self.state)
        self.assertEqual({line["state"] for line in found["metrics"].values()}, {"unknown"})
        self.assertIn("clock", found["metrics"]["failed_calls"]["reason"])

    def test_a_restored_older_journal_is_noticed(self):
        order, done = self.trained()
        limits_file(self.limits, unverified_results={"limit": 0})
        shutil.copy2(self.state / "journal.sqlite3", self.root / "older")
        later = self.desk.study(order, "one")
        finding = outcomes.findings(self.state, run_id=later["run_id"])[0]
        from kit import interpretations
        interpretations.record(self.state, operation_id="x", run_id=later["run_id"], evidence_sha256=finding["evidence_sha256"], conclusion="inconclusive", rationale="r", revisit="v")
        self.assertEqual(monitoring.report(self.state)["metrics"]["unverified_results"]["state"], "within limits")
        shutil.copy2(self.root / "older", self.state / "journal.sqlite3")
        self.assertEqual(monitoring.report(self.state)["metrics"]["unverified_results"]["state"], "breach")


class AlertTests(MonitorCase):
    def setUp(self):
        super().setUp()
        self.order, self.done = self.trained()
        self.desk.refused("study", parent=self.order, dataset_id="none", partition="training")
        self.folder = self.root / "alerts"
        self.folder.mkdir()
        os.environ["JARVIS_ALERT_DIR"] = str(self.folder)

    def test_a_breach_leaves_one_alert_and_one_file_until_a_person_takes_it(self):
        limits_file(self.limits, failed_calls={"limit": 0})
        first = monitoring.record_alerts(self.state)
        self.assertEqual((len(first["recorded"]), first["failed"]), (1, []))
        self.assertEqual(monitoring.record_alerts(self.state)["recorded"], [])
        written, = self.folder.iterdir()
        body = json.loads(written.read_text(encoding="utf-8"))
        self.assertEqual((body["metric"], body["numerator"]), ("failed_calls", "1"))
        self.assertNotIn("one", json.dumps(body).split('"'), "no dataset is named")
        self.assertIn("is open", " ".join(monitoring.report(self.state)["why"]))
        with self.assertRaises(ValueError):
            monitoring.acknowledge(self.state, first["recorded"][0], reason=" ", by="Lea Brandt")
        monitoring.acknowledge(self.state, first["recorded"][0], reason="A typing error.", by="Lea Brandt")
        self.assertEqual(monitoring.report(self.state)["open_alerts"], [])
        with self.assertRaisesRegex(ValueError, "No open alert"):
            monitoring.acknowledge(self.state, first["recorded"][0], reason="Again.", by="Lea Brandt")

    def test_a_folder_that_disappeared_is_reported_and_tried_again(self):
        limits_file(self.limits, failed_calls={"limit": 0})
        self.folder.rmdir()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = run.main(["--state", str(self.state), "record-alerts"])
        answer = json.loads(out.getvalue())
        self.assertEqual(code, 1)
        self.assertIn("does not exist", answer["failed"][0])
        self.assertEqual(answer["open_alerts"][0]["file"], "failed")
        self.folder.mkdir()
        self.assertEqual(monitoring.record_alerts(self.state)["failed"], [])
        self.assertEqual(len(list(self.folder.iterdir())), 1)
        self.assertEqual(monitoring.report(self.state)["open_alerts"][0]["file"], "written")

    def test_a_journal_that_cannot_take_the_alert_is_reported_and_the_file_is_still_written(self):
        limits_file(self.limits, failed_calls={"limit": 0})
        with patch.object(standing, "append", side_effect=sqlite3.OperationalError("attempt to write a readonly database")):
            found = monitoring.record_alerts(self.state)
        self.assertIn("could not be recorded in the journal", found["failed"][0])
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_a_marked_limit_suspends_by_itself_and_only_a_person_lifts_it(self):
        limits_file(self.limits, failed_calls={"limit": 0, "suspend": {"kind": "dataset", "subject": "one"}}, run_time={"limit": 100000})
        found = monitoring.record_alerts(self.state)
        self.assertEqual(found["failed"], [])
        finding = outcomes.findings(self.state, run_id=self.done["run_id"])[0]
        self.assertEqual(finding["evidence_status"], "suspended")
        item = found["open_alerts"][0]["suspended_item"]
        monitoring.acknowledge(self.state, found["recorded"][0], reason="Seen.", by="Lea Brandt")
        self.assertEqual(outcomes.findings(self.state, run_id=self.done["run_id"])[0]["evidence_status"], "suspended")
        standing.lift(self.state, item, reason="A typing error, not the data.", by="Lea Brandt")
        self.assertEqual(outcomes.findings(self.state, run_id=self.done["run_id"])[0]["evidence_status"], "verified")

    def test_a_breach_that_a_person_acknowledged_is_not_repeated(self):
        """The reviewer's case: acknowledged by one person and lifted by another. The old events make no second alert."""
        marked = {"limit": 0, "suspend": {"kind": "dataset", "subject": "one"}}
        limits_file(self.limits, failed_calls=marked)
        first = monitoring.record_alerts(self.state)
        item = first["open_alerts"][0]["suspended_item"]
        monitoring.acknowledge(self.state, first["recorded"][0], reason="A typing error.", by="Lea Brandt")
        self.assertEqual(monitoring.record_alerts(self.state)["recorded"], [], "still suspended")
        standing.lift(self.state, item, reason="Not the data.", by="Ben Li")
        for days in (None, 3000):
            again = monitoring.record_alerts(self.state, days=days)
            self.assertEqual((again["recorded"], again["failed"]), ([], []))
        self.assertEqual(standing.listed(self.state), {"items": []})
        line = monitoring.report(self.state)
        self.assertEqual((line["metrics"]["failed_calls"]["state"], line["position_use"]), ("breach", "blocked"))
        # Something new counts.
        self.desk.refused("study", parent=self.order, dataset_id="none", partition="training")
        new = monitoring.record_alerts(self.state)
        self.assertEqual(len(new["recorded"]), 1)
        self.assertEqual(len(standing.listed(self.state)["items"]), 1)

    def test_a_stricter_limit_alerts_again_and_a_looser_one_does_not(self):
        limits_file(self.limits, failed_calls={"limit": "0.1"})
        first, = monitoring.record_alerts(self.state)["recorded"]
        monitoring.acknowledge(self.state, first, reason="Known.", by="Lea Brandt")
        for limit, alerts in (("0.11", 0), ("0.1", 0), ("0.09", 1)):
            limits_file(self.limits, failed_calls={"limit": limit})
            self.assertEqual(len(monitoring.record_alerts(self.state)["recorded"]), alerts, limit)

    def test_an_average_alerts_again_only_for_a_slower_run(self):
        limits_file(self.limits, run_time={"limit": "0.0001"})
        with patch.object(monitoring._Counts, "run_time", return_value=[("a", True, Decimal(5))]):
            first, = monitoring.record_alerts(self.state)["recorded"]
            monitoring.acknowledge(self.state, first, reason="Known.", by="Lea Brandt")
        for amount, alerts in ((Decimal("0.00001"), 0), (Decimal(3), 1)):
            with patch.object(monitoring._Counts, "run_time", return_value=[("a", True, Decimal(5)), ("b", True, amount)]):
                self.assertEqual(len(monitoring.record_alerts(self.state)["recorded"]), alerts, amount)

    def test_a_source_that_came_back_and_is_missing_again_is_new(self):
        limits_file(self.limits, missing_sources={"limit": 0})
        path = self.data / "one.csv"
        good = path.read_bytes()
        path.write_bytes(b"other")
        first, = monitoring.record_alerts(self.state)["recorded"]
        monitoring.acknowledge(self.state, first, reason="Being restored.", by="Lea Brandt")
        self.assertEqual(monitoring.record_alerts(self.state)["recorded"], [])
        path.write_bytes(good)
        for _ in range(2):
            self.assertEqual(monitoring.record_alerts(self.state)["recorded"], [])
        path.write_bytes(b"other")
        self.assertEqual(len(monitoring.record_alerts(self.state)["recorded"]), 1)

    def test_nothing_is_suspended_twice(self):
        marked = {"limit": 0, "suspend": {"kind": "dataset", "subject": "one"}}
        limits_file(self.limits, failed_calls=marked, refused_and_aborted_studies=marked)
        found = monitoring.record_alerts(self.state)
        self.assertEqual((len(found["recorded"]), found["failed"]), (2, []))
        item, = standing.listed(self.state)["items"]
        self.assertEqual({alert["suspended_item"] for alert in found["open_alerts"]}, {item["item_id"]})
        for alert in found["recorded"]:
            monitoring.acknowledge(self.state, alert, reason="Known.", by="Lea Brandt")
        self.desk.refused("study", parent=self.order, dataset_id="none", partition="training")
        self.assertEqual(len(monitoring.record_alerts(self.state)["recorded"]), 2)
        self.assertEqual(len(standing.listed(self.state)["items"]), 1)

    def test_what_cannot_be_counted_cannot_be_acknowledged(self):
        limits_file(self.limits, failed_calls={"limit": 0})
        first, = monitoring.record_alerts(self.state)["recorded"]
        with patch.object(monitoring._Counts, "failed_calls", side_effect=ValueError("broken")), self.assertRaisesRegex(ValueError, "The alert stays open"):
            monitoring.acknowledge(self.state, first, reason="Known.", by="Lea Brandt")
        self.assertEqual(len(monitoring.report(self.state)["open_alerts"]), 1)

    def test_what_cannot_be_suspended_is_reported(self):
        limits_file(self.limits, failed_calls={"limit": 0, "suspend": {"kind": "dataset", "subject": "unknown"}})
        found = monitoring.record_alerts(self.state)
        self.assertIn("could not be suspended", found["failed"][0])
        self.assertEqual(len(found["recorded"]), 1)

    def test_no_breach_no_alert(self):
        limits_file(self.limits)
        self.assertEqual(monitoring.record_alerts(self.state), {"recorded": [], "open_alerts": [], "failed": []})
        self.assertEqual(list(self.folder.iterdir()), [])


class PolicyMonitorTests(FundCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("policy_support.approve_earlier"))
        self.limits = self.root / "limits.json"

    def test_a_decision_history_that_cannot_be_written_stops_everything(self):
        order, _ = self.trained()
        history = self.state / gate.HISTORY
        history.chmod(0o444)
        self.addCleanup(history.chmod, 0o666)
        runs = len(self.runs())
        self.assertNotEqual(self.cli(*self.study(order))[0], 0)
        self.assertEqual(len(self.runs()), runs, "a study ran without a recorded decision")
        history.chmod(0o666)
        self.signed(*self.study(self.order("second")))

    def test_a_policy_can_require_a_build(self):
        self.policy["approved_build"] = "0" * 64
        self.install()
        order = self.order()
        self.split()
        subject = self.wanted(self.cli(*self.study(order))[1])
        self.decide(subject)
        code, text = self.cli(*self.study(order))
        self.assertEqual(code, 1)
        self.assertIn("The access policy approves", text)
        self.policy["approved_build"] = monitoring.build_digest()
        self.install()
        self.decide(subject)  # The refused start used the first one.
        self.signed(*self.study(order))

    def test_denials_are_counted_and_hidden_records_are_not_shown(self):
        self.allow_sealed()
        self.trained("sealed", "hidden")
        limits_file(self.limits)
        os.environ["JARVIS_LIMITS_FILE"] = str(self.limits)
        with self.as_user(BEN):
            code, text = self.cli("monitor")
        self.clean(text)
        shown = json.JSONDecoder().raw_decode(text)[0]["metrics"]
        whole = self.inside(lambda: monitoring._evaluate(self.state, None))[3]
        expected = recounted(self.root, self.state, self.state / gate.HISTORY)
        self.assertEqual(len(whole["failed_calls"][0]), expected["failed_calls"][1])
        self.assertLess(shown["failed_calls"]["denominator"], expected["failed_calls"][1])
        self.assertIn(monitoring.HIDDEN, text)

    def test_denied_calls_match_a_separate_count_and_are_known_again(self):
        order, training = self.trained()
        limits_file(self.limits, denied_calls={"limit": 0})
        self.revoke(who=BEN)
        with self.as_user(BEN):
            self.assertEqual(self.cli("show", training["run_id"])[0], 1)
        with self.without_policy(), patch.dict(os.environ, {"JARVIS_LIMITS_FILE": str(self.limits)}):  # Under the policy, counting asks for permission and so adds decisions.
            line = monitoring.report(self.state)["metrics"]["denied_calls"]
        numerator, denominator = recounted(self.root, self.state, self.state / gate.HISTORY)["denied_calls"]
        self.assertGreater(numerator, 0)
        self.assertEqual((line["numerator"], line["denominator"]), (str(numerator), denominator))
        with self.without_policy(), patch.dict(os.environ, {"JARVIS_LIMITS_FILE": str(self.limits)}):
            first, = monitoring.record_alerts(self.state)["recorded"]
            monitoring.acknowledge(self.state, first, reason="Known.", by="Lea Brandt")
            self.assertEqual(monitoring.record_alerts(self.state)["recorded"], [])
        with self.as_user(BEN):
            self.cli("show", training["run_id"])
        with self.without_policy(), patch.dict(os.environ, {"JARVIS_LIMITS_FILE": str(self.limits)}):
            self.assertEqual(len(monitoring.record_alerts(self.state)["recorded"]), 1)

    def test_reliance_is_blocked_until_monitoring_is_complete_and_within_limits(self):
        self.trained()

        def refusal():
            with self.assertRaises(gate.Denied) as caught:
                self.inside(lambda: gate.current().check("boundary:rely_on_result"))
            return caught.exception.decision.code
        self.assertEqual(refusal(), "monitoring_open")
        perfect = {name: ([(None, False, 1)], {"state": monitoring.WITHIN}, {}) for name in monitoring.METRICS}
        with patch.object(monitoring, "_evaluate", return_value=({}, None, {}, perfect)):
            self.inside(lambda: monitoring.require_within(self.state))
            self.assertEqual(refusal(), "user_not_entitled", "monitoring is no longer the reason, the policy answers next")
            broken = {**perfect, "failed_calls": ([], {"state": monitoring.UNSET}, {})}
        with patch.object(monitoring, "_evaluate", return_value=({}, None, {}, broken)):
            with self.assertRaisesRegex(ValueError, "failed_calls: not set"):
                self.inside(lambda: monitoring.require_within(self.state))


if __name__ == "__main__":
    unittest.main()

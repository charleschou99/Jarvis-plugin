"""A completed study keeps the code that produced it, and recall replays that code after an upgrade.

Every test works on a disposable copy of the plugin and drives it in child processes, because an upgrade
replaces files under a program that is not running. ``v1`` is the version that ran the studies.
"""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LEGACY = Path(__file__).parent / "fixtures" / "journal-before-method-archive.sql"
SHIPPED = ("paired_event_change", "daily_range_gap", "software_ab")
COMMENT = b"\n# An installed change that alters no result.\n"

# Fitted parameters, a helper module of its own, output on stdout, and checks that hold only in a replay.
# ``factories.json`` exists in the checkout and never in an archive.
SCALED = '''"""Scaled mean.

Divide by the largest training value, then average.
"""
import os
from pathlib import Path

REVIEW_CALCULATION = {"quantity": "Scaled mean", "latex": "m/s", "symbols": {"m": "Mean", "s": "Largest training value"},
                      "explanation": "Divide the mean by the largest training value.", "grouping": "All", "aggregation": "Mean"}


def fit(order, rows):
    from recipes.scaled_helper import values
    return {"scale": str(max(values(rows)))}


def evaluate(order, rows, fitted):
    from decimal import Decimal
    from recipes.scaled_helper import values
    print("noise from the recipe")
    if not (Path(__file__).parents[1] / "factories.json").exists():
        if "PROBE_API_KEY" in os.environ or "JARVIS_STATE_DIR" in os.environ:
            raise RuntimeError("The replay can see the caller's settings.")
        MISBEHAVE
    found = values(rows)
    mean = sum(found) / len(found) / Decimal(fitted["scale"])
    return {"question": order["question"], "unit": "ratio", "n": len(rows), "limitations": ["Synthetic \\u00e9"],
            "metrics": [{"key": "mean", "label": "Scaled mean", "value": str(mean), "unit": "ratio"}]}
'''
HELPER = '''"""Shared by scaled_mean."""
from kit.study import number


def values(rows):
    return [number(row["minutes"]) for row in rows]
'''

COMMON = '''
import json, os, sys
from pathlib import Path
sys.path.insert(0, os.getcwd())
state = sys.argv[1]
options = json.loads(sys.argv[2])
from kit import engine, interpretations, outcomes
from kit.store import Journal

def call(action, **values):
    result = engine.operate(state, action, trace="off", **values)
    if result.get("status") == "failed":
        raise RuntimeError(json.dumps(result["output"]))
    return result

def ordered(request, topic, key):
    draft = call("framing", request=request, topic=topic, operation_id=key)
    approved = call("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="SYNTHETIC")
    # These studies were approved before the evidence rules of 0.8.1. Their rows identify no event, so the present rules would open no holdout.
    db = Journal(state).db
    with db:
        db.execute("UPDATE runs SET output=json_remove(output, '$.evidence_rules', '$.design_sha256') WHERE id=?", (approved["run_id"],))
    db.close()
    return approved["run_id"], call("order", parent=approved["run_id"])["run_id"]

def example(name):
    return json.loads(Path("examples", name).read_text(encoding="utf-8"))

def recall():
    return {item["run_id"]: item for item in interpretations.recall(state)["findings"]}

def report(value):
    print("\\nREPORT" + json.dumps(value))
'''
SEED = '''
# These studies were saved before Jarvis took financial work only. Reading and replaying them uses the real checks.
from kit import scope
scope.topic_assets = lambda *markets: tuple(scope.ASSET_CLASSES)
scope.check = scope.check_source = scope.check_split = lambda *values, **options: None
found = {}
approval, order = ordered(example("index-request.json"), "index-options", "index")
call("split-dataset", dataset_id="synthetic-index-events", training_through="2026-06-04")
found["index"] = call("study", parent=order, dataset_id="synthetic-index-events")
ids = {"approval": approval, "order": order}
_, order = ordered(example("equity-request.json"), "equity-events", "equity")
for name in ("synthetic-equity-events", "synthetic-ledger", "synthetic-marks"):
    call("split-dataset", dataset_id=name, training_through="2026-06-04")
found["pnl"] = call("study", parent=order, dataset_id="synthetic-equity-events", ledger_dataset_id="synthetic-ledger",
                    marks_dataset_id="synthetic-marks")
_, order = ordered(example("software-ab-request.json"), "software-ab", "ab")
call("split-dataset", dataset_id="synthetic-software-ab", user_column="user_id", training_percent=70)
found["ab"] = call("study", parent=order, dataset_id="synthetic-software-ab")
call("freeze-training", run=found["ab"]["run_id"])
found["ab_holdout"] = call("study", parent=order, dataset_id="synthetic-software-ab", partition="holdout")
request = {"question": "What is the scaled processing time?", "hypothesis": "It varies.", "population": "Jobs",
           "universe": "Jobs", "window": "January 2026", "metric": "scaled time", "benchmark": None, "test": "Scale it.",
           "risk": "Coverage", "deliverable": "A mean", "unit": "ratio",
           "analysis_method": {"id": "scaled-mean", "module": "scaled_mean", "measure": "scaled time", "benchmark": None,
                               "required_inputs": ["date", "minutes"], "session_column": "date", "checks": ["Check it"]}}
_, order = ordered(request, "general", "fit")
call("split-dataset", dataset_id="minutes", training_through="2026-01-02")
found["fit"] = call("study", parent=order, dataset_id="minutes")
call("freeze-training", run=found["fit"]["run_id"])
found["fit_holdout"] = call("study", parent=order, dataset_id="minutes", partition="holdout")
report({"runs": {name: item["run_id"] for name, item in found.items()},
        "results": {name: item["output"] for name, item in found.items()}, "recall": recall(), **ids})
'''


def child(root, state, source, *, env=None, **options):
    settings = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
    settings.update(PYTHONIOENCODING="utf-8", PROBE_API_KEY="probe-credential", JARVIS_STATE_DIR=str(state),
                    JARVIS_DATASETS_FILE=str(Path(root, "minutes.json")), **(env or {}))
    done = subprocess.run([sys.executable, "-B", "-c", COMMON + source, str(state), json.dumps(options)], cwd=root,
                          env=settings, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout.rpartition("REPORT")[2])


def recall(root, state, **env):
    return child(root, state, "report(recall())", env=env)


def edit(path, change):
    path.write_bytes(change(path.read_bytes().replace(b"\r\n", b"\n")))


def replace(path, old, new):
    def change(source):
        assert old in source, f"{old} is not in {path}"
        return source.replace(old, new, 1)
    edit(path, change)


def disposable(folder, misbehave="pass"):
    root = Path(folder)
    for name in ("kit", "recipes", "profiles", "examples", "daily", "graph"):
        shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(ROOT / "factories.json", root)
    (root / "recipes" / "scaled_mean.py").write_text(SCALED.replace("MISBEHAVE", misbehave), encoding="utf-8", newline="\n")
    (root / "recipes" / "scaled_helper.py").write_text(HELPER, encoding="utf-8", newline="\n")
    rows = b"date,minutes\n2026-01-01,4\n2026-01-02,6\n2026-01-03,5\n2026-01-04,7.10\n"
    (root / "minutes.csv").write_bytes(rows)
    (root / "minutes.json").write_text(json.dumps({"minutes": {
        "kind": "observations", "path": "minutes.csv", "source": "Synthetic minutes", "version": "1",
        "evidence": "synthetic", "sha256": sha256(rows).hexdigest()}}), encoding="utf-8")
    return root


def query(state, sql, *values):
    with closing(sqlite3.connect(Path(state, "journal.sqlite3"))) as db:
        if "method_archive" in sql:
            assert db.execute("SELECT 1 FROM sqlite_master WHERE name='method_archive'").fetchone(), "The journal holds no archived method."
        return db.execute(sql, values).fetchall()


def rewrite(state, *statements):
    """Edit the journal file as an outsider would: triggers guard against the product, not against this."""
    with closing(sqlite3.connect(Path(state, "journal.sqlite3"))) as db, db:
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
            db.execute(f'DROP TRIGGER "{name}"')
        for sql, values in statements:
            assert db.execute(sql, values).rowcount, sql


class Case(unittest.TestCase):
    misbehave = "pass"

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="jarvis-archive-")
        cls.addClassCleanup(folder.cleanup)
        cls.base = Path(folder.name)
        cls.v1, cls.seeded = disposable(cls.base / "v1", cls.misbehave), cls.base / "seeded"
        seed = child(cls.v1, cls.seeded, SEED)
        cls.runs, cls.results, cls.before = seed["runs"], seed["results"], seed["recall"]
        cls.approval, cls.order = seed["approval"], seed["order"]
        assert all(item["evidence_status"] == "verified" for item in cls.before.values()), cls.before

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=self.base)
        self.addCleanup(folder.cleanup)
        self.root, self.state = Path(folder.name, "installed"), Path(folder.name, "state")
        shutil.copytree(self.v1, self.root)
        shutil.copytree(self.seeded, self.state)
        self.marker = Path(folder.name, "marker")

    def recipes(self):
        return [self.root / "recipes" / f"{name}.py" for name in (*SHIPPED, "scaled_mean")]

    def upgrade(self):
        for path in self.recipes():
            edit(path, lambda source: source + COMMENT)

    def recall(self, **env):
        return recall(self.root, self.state, **env)

    def assert_replayed(self, found, names=None, archive="study"):
        for name in names or self.runs:
            with self.subTest(study=name):
                item = found[self.runs[name]]
                self.assertEqual((item["evidence_status"], item.get("evidence_reason")), ("verified", None))
                self.assertEqual(item["result"], self.results[name])
                self.assertEqual(item["evidence_sha256"], self.before[self.runs[name]]["evidence_sha256"])
                self.assertEqual(item["replay"], {"runtime": "archived", "archive": archive})

    def assert_withheld(self, item, status, reason):
        self.assertEqual(item["evidence_status"], status, item.get("evidence_reason"))
        self.assertRegex(item["evidence_reason"], reason)
        self.assertIsNone(item["result"])
        self.assertNotIn("replay", item)

    def archived(self, run="index"):
        """The closure digest of a study and the hashes of its files."""
        (closure, manifest), = query(self.state, "SELECT closure_sha256, body FROM method_archive_links JOIN method_archive "
                                     "ON sha256=closure_sha256 WHERE run_id=?", self.runs[run])
        return closure, json.loads(manifest)


class HistoricalReplay(Case):
    def test_an_unchanged_installation_reproduces_with_the_installed_method(self):
        found = self.recall()
        self.assertEqual({item.get("replay", {}).get("runtime") for item in found.values()}, {"installed"})
        self.assertEqual(found, self.before)

    def test_a_comment_only_upgrade_keeps_every_study(self):
        self.upgrade()
        self.assert_replayed(self.recall())

    def test_an_upgrade_with_other_numbers_keeps_the_old_result_and_needs_its_own_approval(self):
        edit(self.recipes()[0], lambda source: source + b"\n_v1 = evaluate\n\ndef evaluate(order, rows):\n"
             b"    return {**_v1(order, rows), 'mean_excess_change': '999'}\n")
        self.assert_replayed(self.recall(), ["index", "pnl"])
        refused = child(self.root, self.state, '''
report([engine.operate(state, "order", trace="off", parent=options["approval"]),
        engine.operate(state, "study", trace="off", parent=options["order"], dataset_id="synthetic-index-events")])
''', approval=self.approval, order=self.order)
        for item in refused:
            self.assertEqual(item["status"], "failed")
            self.assertIn("no longer matches its installed implementation", item["output"]["error"])

    def test_a_missing_recipe_keeps_every_study(self):
        for path in self.recipes():
            path.unlink()
        self.assert_replayed(self.recall())

    def test_the_archived_helpers_run_and_not_the_installed_ones(self):
        replace(self.root / "kit" / "study.py", b'"net": str(equity)', b'"net": "999"')
        replace(self.root / "kit" / "profiles.py", b'return value.get("analysis_method", value.get("recipe"))',
                b'method = value.get("analysis_method", value.get("recipe"))\n'
                b'    return {**method, "benchmark": {"kind": "zero"}} if method else method')
        control = self.recall()
        self.assertTrue(all("warning" in control[self.runs[name]]["replay"] for name in ("index", "pnl", "ab")),
                        "The changed helpers must be able to change a result.")
        self.upgrade()
        self.assert_replayed(self.recall())

    def test_reading_never_writes_to_the_journal(self):
        self.upgrade()
        before = (self.state / "journal.sqlite3").read_bytes()
        self.assert_replayed(self.recall())
        self.assertEqual((self.state / "journal.sqlite3").read_bytes(), before)

    def test_a_rebuild_after_an_upgrade_replays_only_what_needs_a_verdict(self):
        self.archived()
        self.upgrade()
        source = '''
from kit import archive
runs, real = [], archive._run
archive._run = lambda *values: runs.append(1) or real(*values)
report([outcomes.rebuild(state)["unreadable"], len(runs)])
'''
        self.assertEqual(child(self.root, self.state, source), [[], 0])
        rewrite(self.state, ("UPDATE outcome_index SET snapshot='{}' WHERE run_id=?", (self.runs["index"],)),
                ("DELETE FROM outcome_receipts WHERE run_id=?", (self.runs["ab"],)))
        found = self.recall()
        self.assertEqual([found[self.runs[name]]["evidence_status"] for name in ("index", "ab")], ["mismatch", "unindexed"])
        self.assertEqual(child(self.root, self.state, source), [[], 2])
        self.assert_replayed(self.recall())

    def test_replay_can_be_switched_off(self):
        self.upgrade()
        off = self.recall(JARVIS_ARCHIVED_REPLAY="0")
        for item in off.values():
            self.assert_withheld(item, "unavailable", "JARVIS_ARCHIVED_REPLAY=0")
        self.assert_replayed(self.recall(JARVIS_ARCHIVED_REPLAY="1"))

    def test_identical_replays_run_once_per_process(self):
        self.archived()
        self.upgrade()
        source = '''
from kit import archive
runs, real = [], archive._run
archive._run = lambda *values: runs.append(1) or real(*values)
first, once = recall(), len(runs)
second, twice = recall(), len(runs)
report([once, twice, first == second])
'''
        self.assertEqual(child(self.root, self.state, source), [3, 3, True])
        self.assertEqual(child(self.root, self.state, source, env={"JARVIS_VERIFY_CACHE": "0"}), [3, 6, True])

    def test_a_running_program_archives_the_code_it_loaded(self):
        original = (self.root / "kit" / "study.py").read_bytes()
        run = child(self.root, self.state, '''
path = Path("kit/study.py")
path.write_bytes(path.read_bytes() + b"\\n# Installed while this program was running.\\n")
report(call("study", parent=options["order"], dataset_id="synthetic-index-events")["run_id"])
''', order=self.order)
        self.runs = {**self.runs, "late": run}
        manifest = self.archived("late")[1]
        self.assertEqual(manifest["files"]["kit/study.py"], sha256(original.replace(b"\r\n", b"\n")).hexdigest())

    def test_the_archive_holds_the_import_closure_once(self):
        manifest = self.archived("fit")[1]
        self.assertEqual({"kit/study.py", "kit/profiles.py", "kit/research.py", "kit/store.py", "recipes/scaled_mean.py",
                          "recipes/scaled_helper.py"} - manifest["files"].keys(), set())
        self.assertEqual(manifest["python"], ".".join(map(str, sys.version_info[:3])))
        self.assertEqual(self.archived("index")[0], self.archived("pnl")[0])
        rows = query(self.state, "SELECT sha256, body FROM method_archive")
        self.assertTrue(all(sha256(body).hexdigest() == key for key, body in rows))

    def test_the_product_cannot_change_or_replace_an_archive(self):
        closure = self.archived()[0]
        for sql in ("UPDATE method_archive SET body='x'", "DELETE FROM method_archive",
                    "UPDATE method_archive_links SET origin='x'", "DELETE FROM method_archive_links"):
            with self.subTest(sql=sql), self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                query(self.state, sql)
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            db.execute("INSERT OR REPLACE INTO method_archive VALUES (?,'manifest','x')", (closure,))
        self.assertEqual(self.archived()[0], closure)
        self.assertEqual(self.recall(), self.before)


class Tampering(Case):
    def attacks(self):
        closure, manifest = self.archived()
        recipe, helper = (manifest["files"][name] for name in ("recipes/paired_event_change.py", "kit/study.py"))
        plant = f"\nopen({str(self.marker)!r}, 'w').close()\n".encode()
        body = query(self.state, "SELECT body FROM method_archive WHERE sha256=?", helper)[0][0] + plant
        # Every hash in this second closure is right. Only the receipt knows that it is not the study's own.
        forged = json.dumps({**manifest, "files": {**manifest["files"], "kit/study.py": sha256(body).hexdigest()}},
                            sort_keys=True, separators=(",", ":")).encode()
        run = self.runs["index"]
        change = "UPDATE method_archive SET body=CAST(body || ? AS BLOB) WHERE sha256=?"
        remove = "DELETE FROM method_archive WHERE sha256=?"
        return {
            "recipe bytes": ("mismatch", "altered", [(change, (plant, recipe))]),
            "helper bytes": ("mismatch", "altered", [(change, (plant, helper))]),
            "manifest": ("mismatch", "altered", [(change, (b" ", closure))]),
            "recipe row removed": ("unavailable", "missing.*paired_event_change", [(remove, (recipe,))]),
            "helper row removed": ("unavailable", "missing.*study", [(remove, (helper,))]),
            "manifest removed": ("unavailable", "missing", [(remove, (closure,))]),
            "link removed": ("mismatch", "receipt", [("DELETE FROM method_archive_links WHERE run_id=?", (run,))]),
            "origin changed": ("mismatch", "receipt", [("UPDATE method_archive_links SET origin='backfill' WHERE run_id=?", (run,))]),
            "forged closure": ("mismatch", "receipt", [
                ("INSERT INTO method_archive VALUES (?,'source',?)", (sha256(body).hexdigest(), body)),
                ("INSERT INTO method_archive VALUES (?,'manifest',?)", (sha256(forged).hexdigest(), forged)),
                ("UPDATE method_archive_links SET closure_sha256=? WHERE run_id=?", (sha256(forged).hexdigest(), run))]),
        }

    def test_every_change_to_the_archive_is_noticed_and_no_altered_code_runs(self):
        attacks = self.attacks()
        for upgraded in (False, True):
            if upgraded:
                self.upgrade()
            for name, (status, reason, statements) in attacks.items():
                with self.subTest(attack=name, upgraded=upgraded):
                    shutil.copyfile(self.seeded / "journal.sqlite3", self.state / "journal.sqlite3")
                    rewrite(self.state, *statements)
                    found = self.recall()
                    self.assert_withheld(found[self.runs["index"]], status, reason)
                    self.assertFalse(self.marker.exists(), "Altered code was executed.")
                    self.assertEqual(found[self.runs["ab"]]["evidence_status"],
                                     "unavailable" if name == "helper row removed" else
                                     "mismatch" if name == "helper bytes" else "verified")

    def test_an_altered_result_is_not_confirmed_by_the_archive(self):
        self.upgrade()
        output = {**self.results["index"], "mean_excess_change": "9.99"}
        rewrite(self.state, ("UPDATE runs SET output=? WHERE id=?", (json.dumps(output), self.runs["index"])))
        self.assert_withheld(self.recall()[self.runs["index"]], "mismatch", "receipt")
        # With the receipt recomputed as well, only the replay can tell.
        child(self.root, self.state, '''
db = Journal(state)
with db.db:
    db.db.execute("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?",
                  (outcomes._sources(db, db.get(options["run"]))[1], options["run"]))
report(None)
''', run=self.runs["index"])
        self.assert_withheld(self.recall()[self.runs["index"]], "mismatch", "does not match recomputation")

    def test_a_damaged_shared_record_stops_the_next_study(self):
        helper = self.archived()[1]["files"]["kit/study.py"]
        rewrite(self.state, ("UPDATE method_archive SET body='x' WHERE sha256=?", (helper,)))
        error, status, output = child(self.root, self.state, '''
try:
    call("study", parent=options["order"], dataset_id="synthetic-index-events")
except ValueError as exc:
    db = Journal(state)
    row = db.db.execute("SELECT status, output FROM runs WHERE action='study' ORDER BY rowid DESC").fetchone()
    report([str(exc), row["status"], json.loads(row["output"])])
''', order=self.order)
        self.assertIn("archived method was altered", error)
        self.assertEqual((status, output["error"]), ("failed", error))


class ChangedHelper(Case):
    """An upgrade that changes the code around a recipe, and not the recipe."""

    CHANGE = b'result["added_by_upgrade"] = 1\n    return result'
    DIFFERENT = "The installed code now gives a different result for this study."

    def change_helper(self, new=CHANGE):
        replace(self.root / "kit" / "study.py", b"return result", new)

    def receipts(self):
        return dict(query(self.state, "SELECT * FROM outcome_receipts"))

    def assert_honest(self, found, warning=DIFFERENT):
        for name, run in self.runs.items():
            with self.subTest(study=name):
                self.assertEqual(found[run]["evidence_status"], "verified", found[run].get("evidence_reason"))
                self.assertEqual(found[run]["result"], self.results[name])
                self.assertEqual(found[run]["replay"], {"runtime": "archived", "archive": "study", "warning": warning})

    def test_a_different_result_is_verified_from_the_archive_and_reported(self):
        self.change_helper()
        found = self.recall()
        self.assert_honest(found)
        self.assertEqual(self.recall(JARVIS_VERIFY_CACHE="0"), found)
        self.assertEqual(child(self.root, self.state, "first = recall()\nreport([first, recall()])"), [found, found])

    def test_installed_code_that_fails_is_reported(self):
        self.change_helper(b'raise ValueError("refused by the upgrade")')
        self.assert_honest(self.recall(), self.DIFFERENT)
        edit(self.root / "kit" / "study.py", lambda source: source.replace(b"raise ValueError(", b"raise RuntimeError("))
        self.assert_honest(self.recall(), "The installed code could not calculate this study.")

    def test_a_helper_change_without_effect_keeps_the_installed_runtime(self):
        edit(self.root / "kit" / "study.py", lambda source: source + COMMENT)
        self.assertEqual(self.recall(), self.before)

    def test_a_rebuild_never_accuses_an_honest_study(self):
        self.change_helper()
        before = self.receipts()
        child(self.root, self.state, "report(outcomes.rebuild(state))")
        self.assertEqual(self.receipts(), before)
        rewrite(self.state, ("DELETE FROM outcome_receipts", ()), ("DELETE FROM outcome_index", ()))
        child(self.root, self.state, "report(outcomes.rebuild(state))")
        self.assertEqual(self.receipts(), before)
        self.assert_honest(self.recall())

    def test_an_altered_output_is_a_mismatch_with_and_without_a_changed_helper(self):
        run = self.runs["index"]
        for changed in (False, True):
            if changed:
                self.change_helper()
            for forged in (False, True):
                with self.subTest(changed_helper=changed, forged_receipt=forged):
                    shutil.copyfile(self.seeded / "journal.sqlite3", self.state / "journal.sqlite3")
                    output = {**self.results["index"], "mean_excess_change": "9.99", "added_by_upgrade": 1}
                    rewrite(self.state, ("UPDATE runs SET output=? WHERE id=?", (json.dumps(output), run)))
                    if forged:
                        child(self.root, self.state, '''
db = Journal(state)
stored = db.get(options["run"])
with db.db:
    db.db.execute("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (outcomes._sources(db, stored)[1], stored["id"]))
    db.db.execute("UPDATE outcome_index SET evidence_sha256=? WHERE run_id=?", (outcomes._project(db, stored)[1], stored["id"]))
report(None)
''', run=run)
                    self.assert_withheld(self.recall()[run], "mismatch", "does not match")
                    child(self.root, self.state, "report(outcomes.rebuild(state))")
                    self.assert_withheld(self.recall()[run], "mismatch", "does not match")

    def test_without_replay_the_change_is_not_called_tampering(self):
        self.change_helper()
        for item in self.recall(JARVIS_ARCHIVED_REPLAY="0").values():
            self.assert_withheld(item, "unavailable", "different result.*JARVIS_ARCHIVED_REPLAY=0")


class NoLockDuringReplay(Case):
    """Another program can write to the journal at any moment while archived code runs."""

    WRITER = '''
import sqlite3
from kit import archive, retrieval, validation
from daily import service
attempts, real = [], archive._run
def write(sql="INSERT INTO trial_prompts VALUES (hex(randomblob(8)),'writer','{}')", *values):
    db = sqlite3.connect(Path(state, "journal.sqlite3"), timeout=0.1)
    try:
        with db:
            db.execute(sql, values)
        return "ok"
    except sqlite3.OperationalError as exc:
        return str(exc)
    finally:
        db.close()
def watched(*values):
    attempts.append(write(*options.get("write", [])))
    return real(*values)
archive._run = watched
'''

    def test_no_reader_or_rebuild_holds_the_journal(self):
        self.upgrade()
        rewrite(self.state, ("DELETE FROM outcome_receipts WHERE run_id=?", (self.runs["ab"],)))
        for name, action in (("recall", "recall()"), ("search", "retrieval.search(state, query='index weight announcements')"),
                             ("daily", "service.daily(state, operation_id='cache' + os.environ['JARVIS_VERIFY_CACHE'])"), ("rebuild", "outcomes.rebuild(state)")):
            for cache in ("1", "0"):
                with self.subTest(name, cache=cache):
                    shutil.copyfile(self.state / "journal.sqlite3", self.state / "kept")
                    attempts = child(self.root, self.state, self.WRITER + action + "\nreport(attempts)",
                                     env={"JARVIS_VERIFY_CACHE": cache})
                    self.assertTrue(attempts)
                    self.assertEqual(set(attempts), {"ok"})
                    shutil.copyfile(self.state / "kept", self.state / "journal.sqlite3")

    def test_checking_a_validated_conclusion_does_not_hold_the_journal(self):
        rows = "date,event_id,cohort,iv_before,iv_after,control_iv_change,instrument,event_type,available_at\n" + "".join(
            f"2025-01-0{day},e{day},c,2,{3 + day % 2},0.1,I{day},addition,2025-01-0{day}T13:30:00Z\n" for day in range(1, 7))
        (self.root / "panel.csv").write_bytes(rows.encode())
        (self.root / "minutes.json").write_text(json.dumps({"panel": {
            "kind": "observations", "path": "panel.csv", "source": "Panel", "version": "1", "asset_class": "listed-options",
            "sha256": sha256(rows.encode()).hexdigest()}}), encoding="utf-8")
        state = self.root.parent / "validated"
        run = child(self.root, state, '''
request = {**example("index-request.json"), "event_definition": "Synthetic events", "round_trip_cost": "0.1",
           "validation_criteria": {"min_sample_size": 2, "mean_excess_above": "0.1"},
           "evidence_plan": {"study_type": "event", "claim": "confirm", "expected_effect": "1", "effect_basis": "Test.", "variability": "1", "variability_basis": "Test.",
                             "expected_observations": 3, "earlier_looks": [], "attempts_elsewhere": {"count": 0, "note": "None."}, "search": None}}
approval, order = ordered(request, "index-options", "panel")
db = Journal(state).db  # Only a confirmed result is validated, so its approval has to be older than its holdout days.
with db:
    db.execute("UPDATE runs SET created='2025-01-03T12:00:00+00:00' WHERE id=?", (approval,))
db.close()
call("split-dataset", dataset_id="panel", training_through="2025-01-03")
training = call("study", parent=order, dataset_id="panel")
call("freeze-training", run=training["run_id"])
run = call("study", parent=order, dataset_id="panel", partition="holdout")["run_id"]
# This conclusion was recorded by a version that did not ask for a specification or a grade yet.
from kit import blind, validation
blind.require_promotable = lambda *values, **options: None
validation.require_confirmed = lambda *values, **options: {}
interpretations.record(state, operation_id="one", run_id=run, evidence_sha256=recall()[run]["evidence_sha256"],
                       conclusion="validated", rationale="Met.", revisit="Later.")
import sqlite3
db = sqlite3.connect(Path(state) / "interpretations.sqlite3")
with db:
    db.execute("UPDATE interpretations SET payload=json_remove(payload, '$.grade')")
db.close()
report(run)
''', env={"JARVIS_EXPOSURE_FILE": str(self.root / "shared.sqlite3")})
        self.upgrade()
        for cache in ("1", "0"):
            conclusion, attempts = child(self.root, state, self.WRITER + '''
found, = interpretations.recall(state, run_id=options["run"])["findings"]
report([found["conclusion"], attempts])
''', run=run, env={"JARVIS_VERIFY_CACHE": cache, "JARVIS_EXPOSURE_FILE": str(self.root / "shared.sqlite3")})
            self.assertEqual((conclusion, attempts), ("validated", ["ok"]))

    def test_a_verdict_is_not_applied_to_a_study_that_changed_meanwhile(self):
        self.upgrade()
        run = self.runs["index"]
        change = ["UPDATE runs SET output=json_set(output, '$.mean_excess_change', '9.99') WHERE id=?", run]
        for cache in ("1", "0"):
            for rebuild in (False, True):
                with self.subTest(cache=cache, rebuild=rebuild):
                    shutil.copyfile(self.seeded / "journal.sqlite3", self.state / "journal.sqlite3")
                    if rebuild:
                        rewrite(self.state, ("DELETE FROM outcome_receipts", ()), ("DELETE FROM outcome_index", ()))
                    found = child(self.root, self.state, self.WRITER + ("outcomes.rebuild(state)\n" if rebuild else "") +
                                  "report([attempts, {item['run_id']: item for item in outcomes.findings(state)}])",
                                  write=change, env={"JARVIS_VERIFY_CACHE": cache})
                    self.assertEqual(set(found[0]), {"ok"})
                    self.assertEqual((found[1][run]["evidence_status"], found[1][run]["result"]), ("mismatch", None))
                    self.assertEqual(found[1][self.runs["ab"]]["evidence_status"], "verified")


class FailedRecording(Case):
    """The output leaves this program only after the journal holds it."""

    SPY = '''
import sqlite3
from kit.telemetry import Trace

exported = []
def finish(self, output, checks, status):
    with sqlite3.connect(Path(state, "journal.sqlite3")) as db:
        saved = db.execute("SELECT status FROM runs ORDER BY rowid DESC").fetchone()[0]
    exported.append([saved, status])
    self.info["status"] = options.get("delivery", "submitted_unverified")
Trace.finish = finish

def fail(*values, **named):
    raise sqlite3.OperationalError("injected failure")

def study():
    try:
        return engine.operate(state, "study", trace="off", parent=options["order"], dataset_id="synthetic-index-events")
    except Exception as exc:
        return str(exc)

def left():
    db = Journal(state)
    row = db.db.execute("SELECT * FROM runs WHERE action='study' ORDER BY rowid DESC").fetchone()
    tables = [name for (name,) in db.db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    def count(table, where="WHERE run_id=?"):
        values = (row["id"],) if where else ()
        return db.db.execute(f"SELECT count(*) FROM {table} {where}", values).fetchone()[0] if table in tables else 0
    return {"id": row["id"], "status": row["status"], "output": json.loads(row["output"] or "null"),
            "telemetry": json.loads(row["telemetry"])["status"],
            "receipts": count("outcome_receipts"), "links": count("method_archive_links"), "archive": count("method_archive", "")}
'''

    def attempt(self, break_it, **options):
        return child(self.root, self.state, self.SPY + break_it + '''
returned = study()
exports = list(exported)
report([returned, exports, left()])
''', order=self.order, **options)

    def test_a_failed_archive_write_leaves_no_completed_study(self):
        self.archived()
        # A new closure, so that rows written before the failure would be visible.
        edit(self.root / "kit" / "study.py", lambda source: source + COMMENT)
        rows = query(self.state, "SELECT count(*) FROM method_archive")[0][0]
        once = "real = archive.save\ndef first(*values):\n    archive.save = real\n    fail()\narchive.save = first"
        for name, break_it in (("before", "archive.save = fail"), ("once", once), ("during", "archive.Archive.open = fail"),
                               ("after", "outcomes.index_run = fail")):
            with self.subTest(failure=name):
                returned, exported, found = self.attempt("from kit import archive\n" + break_it)
                self.assertEqual((returned, exported), ("injected failure", []))
                self.assertNotEqual(found["status"], "ok")
                self.assertNotIn("mean_excess_change", found["output"] or {})
                self.assertEqual((found["links"], found["archive"]), (0, rows))

    def test_a_failed_finish_exports_and_returns_nothing(self):
        returned, exported, found = self.attempt("Journal.finish = fail")
        self.assertEqual((returned, exported), ("injected failure", []))
        self.assertEqual((found["status"], found["output"], found["receipts"]), ("running", None, 0))

    def test_the_trace_status_is_stored_after_the_export_and_keeps_the_receipt_valid(self):
        for delivery in ("submitted_unverified", "error"):
            with self.subTest(delivery=delivery):
                returned, exported, found = self.attempt("", delivery=delivery)
                self.assertEqual(exported, [["ok", "ok"]])
                self.assertEqual((returned["trace"], found["telemetry"]), (delivery, delivery))
                issues = query(self.state, "SELECT count(*) FROM events WHERE run_id=? AND kind='issue'", found["id"])
                self.assertEqual(issues[0][0], int(delivery == "error"))
                self.assertEqual(self.recall()[found["id"]]["evidence_status"], "verified")

    def test_a_lost_trace_status_does_not_hide_a_recorded_result(self):
        returned, exported, found = self.attempt("Journal.trace_finished = fail")
        self.assertEqual((returned["status"], found["status"], found["telemetry"]), ("ok", "ok", "off"))
        self.assertEqual(self.recall()[found["id"]]["evidence_status"], "verified")


class OlderJournals(unittest.TestCase):
    """The fixture was written by the version before the archive existed."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="jarvis-older-")
        cls.addClassCleanup(folder.cleanup)
        cls.v1 = disposable(Path(folder.name, "v1"))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.state = Path(folder.name, "installed"), Path(folder.name, "state")
        shutil.copytree(self.v1, self.root)
        self.state.mkdir()
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            db.executescript(LEGACY.read_text(encoding="utf-8"))

    def upgrade(self):
        for name in SHIPPED:
            edit(self.root / "recipes" / f"{name}.py", lambda source: source + COMMENT)

    def records(self):
        return {table: query(self.state, f"SELECT * FROM {table} ORDER BY 1") for table in
                ("runs", "events", "outcome_index", "outcome_receipts", "dataset_splits", "dataset_partitions")}

    def rebuild(self):
        return child(self.root, self.state, "report(outcomes.rebuild(state))")

    def test_an_older_study_verifies_is_backfilled_and_then_survives_an_upgrade(self):
        blob, records = (self.state / "journal.sqlite3").read_bytes(), self.records()
        before = recall(self.root, self.state)
        self.assertEqual({item["evidence_status"] for item in before.values()}, {"verified"})
        self.assertEqual((self.state / "journal.sqlite3").read_bytes(), blob)
        self.assertEqual(self.rebuild(), {"indexed": 0, "total": 2, "unreadable": []})
        self.assertEqual(self.records(), records)
        self.upgrade()
        found = recall(self.root, self.state)
        for run, item in found.items():
            self.assertEqual((item["evidence_status"], item["result"]), ("verified", before[run]["result"]))
            self.assertEqual(item["replay"], {"runtime": "archived", "archive": "backfill"})

    def test_a_backfilled_study_accepts_only_the_recipe_in_its_approved_brief(self):
        self.rebuild()
        run, closure, manifest = query(self.state, "SELECT run_id, closure_sha256, body FROM method_archive_links "
                                       "JOIN method_archive ON sha256=closure_sha256")[0]
        manifest = json.loads(manifest)
        marker = self.root.parent / "marker"
        recipe = query(self.state, "SELECT body FROM method_archive WHERE sha256=?", manifest["files"][manifest["recipe"]])[0][0]
        recipe += f"\nopen({str(marker)!r}, 'w').close()\n".encode()
        manifest["files"][manifest["recipe"]] = sha256(recipe).hexdigest()
        forged = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        rewrite(self.state, ("INSERT INTO method_archive VALUES (?,'source',?)", (sha256(recipe).hexdigest(), recipe)),
                ("INSERT INTO method_archive VALUES (?,'manifest',?)", (sha256(forged).hexdigest(), forged)),
                ("UPDATE method_archive_links SET closure_sha256=? WHERE run_id=?", (sha256(forged).hexdigest(), run)))
        self.upgrade()
        item = recall(self.root, self.state)[run]
        self.assertEqual((item["evidence_status"], item["result"]), ("mismatch", None))
        self.assertIn("does not match the method in the approved brief", item["evidence_reason"])
        self.assertFalse(marker.exists())

    def test_without_a_backfill_the_original_method_is_unavailable(self):
        self.upgrade()
        for _ in range(2):
            for item in recall(self.root, self.state).values():
                self.assertEqual((item["evidence_status"], item["result"]), ("unavailable", None))
                self.assertIn("no archived copy", item["evidence_reason"])
                self.assertIn("original method", item["next_step"])
            # Too late: the installed bytes are not the approved ones, so nothing may be archived.
            self.rebuild()
            self.assertEqual(query(self.state, "SELECT count(*) FROM method_archive"), [(0,)])

    def test_a_changed_helper_is_not_called_tampering(self):
        replace(self.root / "kit" / "study.py", b"return result", ChangedHelper.CHANGE)
        records = self.records()
        self.rebuild()
        self.assertEqual(self.records(), records)
        for item in recall(self.root, self.state).values():
            self.assertEqual((item["evidence_status"], item["result"]), ("unavailable", None))
            self.assertRegex(item["evidence_reason"], "receipt still matches.*code or the Python version has most likely changed")
        rewrite(self.state, ("DELETE FROM outcome_receipts", ()))
        for _ in range(2):
            for item in recall(self.root, self.state).values():
                self.assertEqual((item["evidence_status"], item["result"]), ("unverifiable", None))
                self.assertIn("cannot tell", item["evidence_reason"])
            self.rebuild()
            self.assertEqual({value for _, value in query(self.state, "SELECT * FROM outcome_receipts")}, {"unverifiable"})
        run = next(iter(recall(self.root, self.state)))
        rewrite(self.state, ("UPDATE runs SET output=json_set(output, '$.n', 99) WHERE id=?", (run,)))
        self.assertEqual(recall(self.root, self.state)[run]["evidence_status"], "mismatch")

    def test_a_study_that_does_not_verify_is_not_backfilled(self):
        run, output = query(self.state, "SELECT id, output FROM runs WHERE action='study' ORDER BY rowid")[0]
        rewrite(self.state, ("UPDATE runs SET output=? WHERE id=?", (output.replace('"n":', '"n":1'), run)))
        self.rebuild()
        self.assertNotIn((run,), query(self.state, "SELECT run_id FROM method_archive_links"))


class Misbehaving(Case):
    """An archived recipe that ends its process or never returns gives no result and no accusation."""

    def seeded_with(self, action):
        """Studies whose archived recipe misbehaves, after an upgrade that leaves only the archive."""
        root, state = self.root.parent / "misbehaving", self.root.parent / "misbehaving-state"
        runs = child(disposable(root, action), state, SEED)["runs"]
        edit(root / "recipes" / "scaled_mean.py", lambda source: source + COMMENT)
        return root, state, runs

    TIMED = '''
import time
from kit import archive
archive.TIMEOUT, archive.BUDGET = options["timeout"], options.get("budget", 60)
calls, real = [], archive._run
archive._run = lambda *values: calls.append(1) or real(*values)
def timed():
    started, before = time.monotonic(), len(calls)
    found = {item["run_id"]: item for item in outcomes.findings(state)}
    return [found, time.monotonic() - started, len(calls) - before]
'''

    def test_one_failing_study_does_not_spoil_the_others(self):
        for name, action in (("crash", "os._exit(3)"), ("hang", "import time; time.sleep(600)")):
            for culprit in ("2026-01-01", "2026-01-03"):
                with self.subTest(name, culprit=culprit):
                    root, state, runs = self.seeded_with(f"exec({action!r} if rows[0]['date'] == {culprit!r} else '')")
                    (found, *_), again = child(root, state, self.TIMED + "report([timed(), timed()])", timeout=4)
                    self.assertEqual((again[0], again[2]), (found, 0), "A study that stopped is not tried again.")
                    bad, good = ("fit", "fit_holdout") if culprit == "2026-01-01" else ("fit_holdout", "fit")
                    self.assertEqual(found[runs[bad]]["evidence_status"], "unverifiable")
                    self.assertEqual(found[runs[good]]["evidence_status"], "verified", found[runs[good]].get("evidence_reason"))
                shutil.rmtree(root)
                shutil.rmtree(state)

    def test_a_hung_method_costs_its_timeout_once(self):
        root, state, runs = self.seeded_with("import time; time.sleep(600)")
        first, second = child(root, state, self.TIMED + "report([timed(), timed()])", timeout=4, env={"JARVIS_VERIFY_CACHE": "0"})
        self.assertLess(first[1], 7.5, "The second study must not cost a full timeout as well.")
        self.assertLess(second[1], 2)
        for found, *_ in (first, second):
            for name in ("fit", "fit_holdout"):
                self.assert_withheld(found[runs[name]], "unverifiable", "did not finish")

    def test_one_request_spends_a_bounded_time_and_the_next_one_continues(self):
        root, state, runs = self.seeded_with("import time; time.sleep(3)")
        source = self.TIMED + "first = timed()\narchive.BUDGET = 60\nreport([first, timed()])"
        first, second = child(root, state, source, timeout=30, budget=1.5)
        self.assertLess(first[1], 3)
        for name in ("fit", "fit_holdout"):
            self.assert_withheld(first[0][runs[name]], "unverifiable", "limit of 1.5 seconds.*Ask again")
            self.assertEqual(second[0][runs[name]]["evidence_status"], "verified")

    def test_what_one_study_leaves_in_the_process_accuses_no_other(self):
        root, state, runs = self.seeded_with("import recipes.scaled_helper as h; h.seen = getattr(h, 'seen', 0) + 1; "
                                             "rows = rows if h.seen == 1 else rows[:1]")
        found = recall(root, state)
        self.assertEqual({found[runs[name]]["evidence_status"] for name in ("fit", "fit_holdout")}, {"verified"})

    def test_a_crash_and_a_hang_are_reported_as_incomplete(self):
        self.archived()
        for name, action, reason in (("crash", "os._exit(3)", "could not complete"),
                                     ("silent exit", "os._exit(0)", "could not complete"),
                                     ("error", "raise ValueError('no')", "could not complete"),
                                     ("hang", "import time; time.sleep(600)", "did not finish")):
            with self.subTest(name):
                root = disposable(self.root.parent / name.replace(" ", "-"), action)
                state = self.root.parent / (name.replace(" ", "-") + "-state")
                seed = child(root, state, SEED)
                edit(root / "recipes" / "scaled_mean.py", lambda source: source + COMMENT)
                found = child(root, state, "from kit import archive\narchive.TIMEOUT = 2\nreport(recall())")
                self.assert_withheld(found[seed["runs"]["fit"]], "unverifiable", reason)
                self.assertEqual(found[seed["runs"]["index"]]["evidence_status"], "verified")


if __name__ == "__main__":
    unittest.main()

"""Planted data files and a researcher's desk that is used only through operations a caller can reach."""
from contextlib import closing
import csv
from datetime import date, timedelta
from hashlib import sha256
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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import engine, interpretations, outcomes  # noqa: E402
from spec_support import approve_earlier, specified  # noqa: E402
import evidence_support  # noqa: E402
from test_plan import stated  # noqa: E402

os.environ.pop("JARVIS_EXPOSURE_FILE", None)
CUTOFF = "2025-01-31"


def csv_bytes(rows, newline="\n", quoting=csv.QUOTE_MINIMAL):
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=list(rows[0]), lineterminator=newline, quoting=quoting)
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode("utf-8")


def days(start, count):
    return [str(date.fromisoformat(start) + timedelta(days=offset)) for offset in range(count)]


def events(dates, word, before, after, note):
    return [{"date": day, "event_id": f"{word}-{index}", "cohort": "one" if index % 2 else "two",
             "iv_before": before, "iv_after": after, "control_iv_change": "0", "note": note,
             "instrument": f"{word}-{index}", "event_type": "addition", "available_at": day + "T13:30:00Z"}
            for index, day in enumerate(dates)]


def training_events(count=8, word="train"):
    return events(days("2025-01-01", count), word, "20", "21.5", "calm")


def planted_events(count=40, sessions=30, word="quagga"):
    """Holdout rows with words and amounts that occur nowhere else."""
    calendar = days("2087-03-01", sessions)
    return events([calendar[index % sessions] for index in range(count)], word, "7391.0", "8002.5", "zebu")


def known(word="AAA", training=("2025-01-06", "2025-01-07", "2025-01-08"), holdout=("2025-02-03", "2025-02-04", "2025-02-05"), **changes):
    """Events with every fact that identifies one. `changes` replaces a column by a function of the row number and date."""
    rows = []
    for number, day in enumerate((*training, *holdout)):
        row = {"date": day, "event_id": f"{word}-{number}", "cohort": "one", "iv_before": "20", "iv_after": f"21.{number + 3}",
               "control_iv_change": "0.1", "instrument": f"{word}{number}", "event_type": "addition", "available_at": day + "T13:30:00Z"}
        rows.append({**row, **{name: change(number, day) for name, change in changes.items()}})
    return [{name: value for name, value in row.items() if value is not None} for row in rows]


class Panel:
    """One source file and its registry entry."""
    def __init__(self, name, training, holdout=(), *, kind="observations", evidence="synthetic", content=None, asset_class="listed-options"):
        self.name, self.kind, self.evidence, self.asset_class = name, kind, evidence, asset_class
        self.content = csv_bytes([*training, *holdout]) if content is None else content
        self.filename = name + ".csv"

    def entry(self):
        fields = {"kind": self.kind, "path": self.filename, "source": "Made-up panel for tests", "version": "1",
                  "sha256": sha256(self.content).hexdigest()}
        if self.asset_class and self.evidence is None:
            fields["asset_class"] = self.asset_class
        return fields if self.evidence is None else {**fields, "evidence": self.evidence}


def dump(state):
    """Every row of every database in a state folder, and of the shared register as if it were there, keyed by file and table."""
    tables, shared = {}, os.environ.get("JARVIS_EXPOSURE_FILE", "")
    paths = {path.name: path for path in sorted(Path(state).glob("*.sqlite3"))}
    if shared and Path(shared).is_file():
        paths.setdefault("exposure.sqlite3", Path(shared))
    for name_of, path in paths.items():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall():
                tables[f"{name_of}:{name}"] = [list(row) for row in db.execute(f'SELECT * FROM "{name}"')]
    return tables


class Desk:
    def __init__(self, state):
        self.state, self.ideas = Path(state), {}

    def do(self, action, **options):
        result = engine.operate(self.state, action, **options)
        if result.get("status") == "failed":
            raise AssertionError(f"{action} failed: {result['output']}")
        return result

    def refused(self, action, **options):
        """The message of a refusal. An accepted operation fails the test."""
        try:
            result = engine.operate(self.state, action, **options)
        except (OSError, ValueError, sqlite3.Error) as exc:
            return str(exc)
        if result.get("status") != "failed":
            raise AssertionError(f"{action} {options} was accepted")
        return result["output"]["error"]

    def draft(self, idea="first", typed=None, claim=None, tried=0, **settings):
        request = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
        request.update(hypothesis=f"The {idea} idea in the holdout tests predicts a change.", round_trip_cost="0.10",
                       question=f"What does the {idea} idea in the holdout tests show?",
                       validation_criteria={"min_sample_size": 1, "mean_excess_above": "0.1"})
        request.update(settings)
        # An honest plan states the other ideas of this desk, and in ``tried`` the other data on which this one is trained. Without a specification nothing can be validated, so it claims to estimate.
        earlier = self.ideas.setdefault(idea, len(self.ideas))
        request = {"evidence_plan": stated(claim=claim or ("confirm" if typed else "estimate"), variability="0.50", expected_observations=30,
                                           attempts_elsewhere={"count": earlier + tried, "note": "The earlier ideas and data of this desk."}), **request}
        if typed:
            request = specified(request, typed)
        return self.do("framing", request=request, operation_id="draft-" + idea, topic="index-options")

    def order(self, idea="first", earlier=True, before_09=False, **settings):
        """Approve and order. ``earlier`` puts the approval before the holdout days of ``known``. ``before_09`` makes it an older record."""
        draft = self.draft(idea, **settings)
        approved = self.do("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST")
        if earlier:
            approve_earlier(self.state, approved)
        if before_09:
            evidence_support.before_09(self.state, approved["run_id"])
        return self.do("order", parent=approved["run_id"])["run_id"]

    def split(self, name, cutoff=CUTOFF, column="date"):
        return self.do("split-dataset", dataset_id=name, training_through=cutoff, date_column=column)

    def study(self, order, name, partition="training", **others):
        return self.do("study", parent=order, dataset_id=name, partition=partition, **others)

    def freeze(self, training):
        """The second decision of a person, with everything that has to be there before it."""
        return self.do("freeze-training", run=training["run_id"], **evidence_support.ready(self.state, training["run_id"]))

    def opened(self, name, idea="first", cutoff=CUTOFF, column="date", **settings):
        """Everything up to the freeze. Returns the work order."""
        order = self.order(idea, typed=cutoff if column == "date" else None, **settings)
        self.split(name, cutoff, column)
        self.freeze(self.study(order, name))
        return order

    def holdout(self, name, idea="first", cutoff=CUTOFF, column="date", **settings):
        return self.study(self.opened(name, idea, cutoff, column, **settings), name, "holdout")

    def validate(self, run):
        """'validated', or the reason it was refused."""
        finding, = outcomes.findings(self.state, run_id=run["run_id"])
        assert finding["evidence_status"] == "verified", finding
        try:
            return interpretations.record(self.state, operation_id="v-" + run["run_id"], run_id=run["run_id"], conclusion="validated",
                                          evidence_sha256=finding["evidence_sha256"], rationale="Criteria met.", revisit="New data.")["conclusion"]
        except ValueError as exc:
            return str(exc)


def freshness(result):
    return result["output"].get("exposure", {}).get("holdout_freshness", "not stated")


class JournalCase(unittest.TestCase):
    """A temporary state folder and dataset registry, with the environment put back afterwards."""
    share_register_first = True  # Without a shared register nothing is validated.

    def setUp(self):
        temporary = TemporaryDirectory(prefix="jarvis-holdout-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.desk = Desk(self.root / "state")
        self.enterContext(patch.dict(os.environ, {
            "JARVIS_STATE_DIR": str(self.desk.state), "JARVIS_DATASETS_FILE": str(self.data / "datasets.json")}))
        (self.share_register if self.share_register_first else self.own_register)()
        self.entries = {}

    def register(self, *panels):
        """Add files to the registry."""
        for panel in panels:
            (self.data / panel.filename).write_bytes(panel.content)
        self.write_registry({**self.entries, **{panel.name: panel.entry() for panel in panels}})

    def real(self, name, rows, **options):
        self.register(Panel(name, rows, evidence=None, **options))

    def write_registry(self, entries):
        self.entries = entries
        (self.data / "datasets.json").write_text(json.dumps(entries), encoding="utf-8")

    def share_register(self, name="shared"):
        path = self.root / "register" / f"{name}.sqlite3"
        path.parent.mkdir(exist_ok=True)
        os.environ["JARVIS_EXPOSURE_FILE"] = str(path)
        return path

    def own_register(self):
        os.environ.pop("JARVIS_EXPOSURE_FILE", None)

    def opening_refused(self, before):
        """``before``, a dump, with nothing added but the one entry that every refused opening leaves. Returns that entry."""
        after = dump(self.desk.state)
        *earlier, refusal = after["journal.sqlite3:events"]
        self.assertEqual({**after, "journal.sqlite3:events": earlier}, before)
        self.assertEqual(refusal[3], "opening_refused")
        return json.loads(refusal[4])

    def race(self, *commands, state=None):
        """Start several Jarvis commands together. Returns [(exit code, output)]. An operation of the engine is given as (name, {options})."""
        go = self.root / "go"
        go.unlink(missing_ok=True)
        ready = [self.root / f"ready-{number}" for number in range(len(commands))]
        for path in ready:
            path.unlink(missing_ok=True)
        code = ("import sys,time;from pathlib import Path;import run;Path(sys.argv[1]).touch()\n"
                "while not Path(sys.argv[2]).exists(): time.sleep(0.001)\n"
                "if sys.argv[7:8] != ['--engine']: sys.exit(run.main(sys.argv[3:]))\n"
                "import json;from kit import engine\n"
                "try: found = engine.operate(sys.argv[4], sys.argv[8], **json.loads(sys.argv[9]))\n"
                "except (OSError, ValueError) as problem: found = {'status': 'failed', 'output': str(problem)}\n"
                "print(json.dumps(found));sys.exit(found.get('status') == 'failed')")
        commands = [("--engine", command[0], json.dumps(command[1])) if isinstance(command[-1], dict) else command for command in commands]
        started = [subprocess.Popen(
            [sys.executable, "-B", "-c", code, str(mark), str(go), "--state", str(where), "--trace", "off", *map(str, command)],
            cwd=ROOT, env=os.environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for mark, command, where in zip(ready, commands, state or [self.desk.state] * len(commands))]
        while not all(path.exists() for path in ready) and all(process.poll() is None for process in started):
            pass
        go.touch()
        return [(process.returncode, (out + err).decode()) for process in started for out, err in [process.communicate(timeout=90)]]


class CheckoutCase(JournalCase):
    """A small repository to check, with a Jarvis checkout beside it when a recipe is checked."""
    def setUp(self):
        super().setUp()
        self.checkout = self.root / "checkout"
        self.checkout.mkdir()
        for name in ("kit", "recipes", "profiles", "examples", "daily", "graph"):
            shutil.copytree(ROOT / name, self.checkout / name, ignore=shutil.ignore_patterns("__pycache__"))
        for path in (*ROOT.glob("*.py"), ROOT / "factories.json"):
            shutil.copy2(path, self.checkout)
        self.git("init", "--quiet")
        self.git("config", "core.autocrlf", "false")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "base")

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.checkout), *args], check=True, capture_output=True)

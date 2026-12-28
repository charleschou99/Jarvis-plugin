"""Made-up panels and a desk for searches on a registered dataset. Used through ``lab.service``, as every client does."""
import csv
from datetime import date, timedelta
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import datasets, identity  # noqa: E402
from kit.store import Journal  # noqa: E402
from lab import service  # noqa: E402

PORTFOLIO = {"module": "portfolio_rebalance", "id": "portfolio-rebalance", "measure": "Mean net return per period of a rebalanced book",
             "instrument_column": "name", "decision_column": "decided", "entry_column": "opened", "session_column": "closed", "available_column": "known",
             "weighting": {"kind": "long_short", "per_side": 2}, "return_column": "gain", "trade_cost_column": "fee", "hold_cost_column": None,
             "benchmark": {"kind": "zero"}, "periods_per_year": 52, "score_inputs": ["close", "volume"],
             "required_inputs": ["name", "decided", "opened", "closed", "known", "gain", "fee", "close", "volume"],
             "checks": ["The mean is the mean of the periods."], "outputs": ["net mean per period"]}
PREDICTION = {"module": "prediction_rank", "id": "prediction-rank", "measure": "Mean rank correlation of score and later outcome per period",
              "instrument_column": "name", "decision_column": "decided", "outcome_start_column": "opened", "outcome_end_column": "closed", "entry_column": "opened", "session_column": "closed", "available_column": "known",
              "outcome_column": "gain", "score_inputs": ["close", "volume"], "benchmark": {"kind": "zero"},
              "required_inputs": ["name", "decided", "opened", "closed", "known", "gain", "close", "volume"],
              "checks": ["The mean is the mean of the periods."], "outputs": ["mean rank correlation per period"]}


def panel(periods=150, names=8, seed=1, effect=0.0, late_effect=None, fee="0.0002", first=date(2010, 1, 4)):
    """Weekly rows. The gain follows ``$close`` of the same row with this strength, in the last third of the periods with ``late_effect``."""
    rng, rows = random.Random(seed), []
    for week in range(periods):
        strength = effect if late_effect is None or week < periods - periods // 3 else late_effect
        decided, opened, closed = (first + timedelta(days=7 * week + days) for days in (0, 1, 8))
        common = rng.gauss(0, 0.01)
        for number in range(names):
            close, volume = rng.gauss(0, 1), rng.uniform(1, 9)
            rows.append({"name": f"N{number}", "decided": str(decided), "opened": str(opened), "closed": str(closed), "known": str(decided),
                         "close": f"{close:.6f}", "volume": f"{volume:.6f}", "gain": f"{common + strength * close + rng.gauss(0, 0.02):.8f}", "fee": fee})
    return rows


def with_holdout(rows, seed=99):
    """The same rows and 10 later weeks whose numbers occur nowhere else. The volume differs between panels, because equal rows would link their datasets."""
    last = date.fromisoformat(rows[-1]["decided"]) + timedelta(days=7)
    held = [{**row, "gain": "0.77777", "close": "77777", "volume": "77777" + rows[0]["volume"].strip()[-6:]} for row in panel(10, len({row["name"] for row in rows}), seed, first=last)]
    return [*rows, *held], rows[-1]["closed"]


def register(state, registry, name, rows, through, column="closed", evidence="synthetic"):
    """Write the rows to a file, enter it in the registry and record its split."""
    text = io.StringIO(newline="")
    table = csv.DictWriter(text, list(rows[0]), lineterminator="\n")
    table.writeheader()
    table.writerows(rows)
    path = registry.with_name(name + ".csv")
    path.write_text(text.getvalue(), encoding="utf-8", newline="\n")
    entries = json.loads(registry.read_text(encoding="utf-8"))
    entries[name] = {"kind": "observations", "path": path.name, "source": "made up", "version": "1", "sha256": sha256(path.read_bytes()).hexdigest(), "evidence": evidence}
    registry.write_text(json.dumps(entries), encoding="utf-8")
    journal = Journal(state)
    try:
        datasets.split(journal, datasets.registry(ROOT), name, column, through)
    finally:
        journal.db.close()


class SearchCase(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state, self.count = Path(held.name) / "state", 0
        self.state.mkdir()
        self.registry = Path(held.name) / "datasets.json"
        self.registry.write_text("{}", encoding="utf-8")
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab", "JARVIS_DATASETS_FILE": str(self.registry)}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def register(self, name, rows, through=None, column="closed", evidence="synthetic"):
        """Register a file with the rows and a holdout behind them, and record its split."""
        if through is None:
            rows, through = with_holdout(rows)
        register(self.state, self.registry, name, rows, through, column, evidence)
        return name

    def begin(self, name="made-up", method=PORTFOLIO, attempts=3, **more):
        self.count += 1
        return service.start(self.state, f"start-{self.count}", more.pop("objective", "Find a score."), attempts, study={"dataset_id": name, "method": method}, **more)

    def start(self, *given, **more):
        found = self.begin(*given, **more)
        self.assertIsNone(found["error"], found["error"])
        return found["job"]["job_id"]

    def propose(self, job, formula, **more):
        self.count += 1
        return service.propose(self.state, f"op-{self.count}", job, more.pop("hypothesis", "It may say something."), formula, **more)

    def stop(self, job):
        self.count += 1
        self.assertIsNone(service.control(self.state, f"stop-{self.count}", job, "stop")["error"])

    def status(self, job=None):
        return service.status(self.state, job)

    def report(self, job):
        found = service.report(self.state, job)
        self.assertIsNone(found["error"], found["error"])
        return found["report"]

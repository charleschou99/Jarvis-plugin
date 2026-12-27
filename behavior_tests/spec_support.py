"""A registered dataset, an approved specification and one study, through the public operations."""
from contextlib import closing
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from kit import engine
from kit.store import read
from test_plan import stated

ROOT = Path(__file__).resolve().parents[1]
CUTOFF = "2025-01-31"
COLUMNS = ("date", "event_id", "cohort", "iv_before", "iv_after", "control_iv_change", "member")


def example(eligible=True):
    """The approved specification of the required example, in percentage points."""
    request = read(ROOT / "examples/index-request.json")
    return {
        "mechanism": {"kind": "statement", "text": "Index buyers pay up for options ahead of a weight change."},
        "falsifier": {"kind": "statement", "text": "The mean excess change is zero or negative in the holdout."},
        "identity": {"kind": "unique_column", "column": "event_id"},
        "eligibility": {"kind": "rows", "rules": [
            {"column": "member", "op": "equals", "value": "yes", "reason": "Not an index member on the event date."}]}
            if eligible else {"kind": "not_applicable", "reason": "The panel holds eligible events only."},
        "exclusions": {"kind": "not_applicable", "reason": "No other event is left out."},
        "timestamps": {"kind": "session_date", "column": "date", "meaning": "announcement"},
        "signal": {"kind": "event_occurrence"},
        "direction": {"kind": "after_minus_before", "expected": "increase"},
        "outcome": {"kind": "paired_change", "measure": request["metric"], "before": "iv_before", "after": "iv_after"},
        "comparator": {"kind": "matched_control", "operation": "subtract", "column": "control_iv_change",
                       "name": request["benchmark"]["name"]},
        "units": {"kind": "unit", "unit": "percentage points"},
        "aggregation": {"kind": "arithmetic_mean", "by": "cohort"},
        "weights": {"kind": "equal"},
        "entry_exit": {"kind": "observation_pair", "entry": "iv_before", "exit": "iv_after", "horizon": "One session, as supplied."},
        "assumptions": {"kind": "list", "items": ["Controls match in tenor and moneyness."]},
        "costs": {"kind": "not_applied", "reason": "This measures a volatility change, not a trade."},
        "splits": {"kind": "chronological", "column": "date", "training_through": CUTOFF},
        "acceptance": {"kind": "not_applicable", "reason": "Exploratory only."},
        "stopping": {"kind": "fixed_sample"},
        "tolerance": {"kind": "absolute", "per_event": "0", "total": "0.000000000001"},
    }


def approve_earlier(state, approval, at="2025-01-31T12:00:00+00:00"):
    """Put a recorded approval back in time, so that the fixed dates of a test holdout come after it. Returns the approval.

    Only a confirmed result can be validated: its observations come after the approval of the design. Jarvis has no way to do this, so
    the test writes into the journal. Call it before the work order is made.
    """
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db, db:
        assert db.execute("UPDATE runs SET created=? WHERE id=? AND action='approve'", (at, approval["run_id"])).rowcount == 1
    return approval


def specified(request, cutoff):
    """An existing index-options request with the specification that matches it, split by its date column.

    One with criteria also gets an evidence plan, if it has none, because only a plan that sets claim to confirm can be validated. The made-up
    events differ little from each other, so few of them show the planned effect.
    """
    criteria = request.get("validation_criteria")
    return {**({"evidence_plan": stated(expected_effect="8.00", variability="0.50", expected_observations=max(8, criteria["min_sample_size"]))} if criteria else {}), **request, "specification": {
        **example(eligible=False), "units": {"kind": "unit", "unit": read(ROOT / "profiles/index-options.json")["unit"]},
        "splits": {"kind": "chronological", "column": "date", "training_through": cutoff},
        **({"acceptance": {"kind": "mean_above", "value": criteria["mean_excess_above"], "min_sample_size": criteria["min_sample_size"]}}
           if criteria else {})}}


def request_for(specification=None, **changes):
    request = {**read(ROOT / "examples/index-request.json"), "unit": "percentage points", **changes}
    return request if specification is None else {**request, "specification": specification}


def event(name, before, after, control, *, day="2025-01-02", cohort="c", member="yes", **more):
    return {"date": day, "event_id": name, "cohort": cohort, "iv_before": str(before), "iv_after": str(after),
            "control_iv_change": str(control), "member": member, **more}


A, B = event("A", 1, 4, 1, cohort="first"), event("B", 3, 2, 1, cohort="second")
# Its inclusion would move the mean from 0 to 3.
C = event("C", 0, 10, 1, cohort="first", member="no")
LATER = event("SEALED-HOLDOUT", 5, 77, 1, day="2025-02-03")


class Pipeline(unittest.TestCase):
    older = False  # Whether approvals are records from before the evidence rules of 0.8.1.

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state"
        self.entries = {}
        self.root.joinpath("registry.json").write_text("{}", encoding="utf-8")
        self.enterContext(patch.dict(os.environ, {"JARVIS_DATASETS_FILE": str(self.root / "registry.json"), "JARVIS_EXPOSURE_FILE": str(self.root / "shared.sqlite3")}))

    def register(self, name, rows, **entry):
        text = io.StringIO()
        writer = csv.DictWriter(text, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        data = text.getvalue().encode("utf-8")
        (self.root / f"{name}.csv").write_bytes(data)
        self.entries[name] = {"kind": "observations", "path": f"{name}.csv", "source": "Test panel", "version": "1", "asset_class": "listed-options",
                              "sha256": hashlib.sha256(data).hexdigest(), **entry}
        (self.root / "registry.json").write_text(json.dumps(self.entries), encoding="utf-8")

    def op(self, action, *, fails=None, **options):
        try:
            result = engine.operate(self.state, action, **options)
        except ValueError as exc:
            if fails is None:
                raise
            self.assertRegex(str(exc), fails)
            return None
        if fails is None:
            self.assertNotEqual(result.get("status"), "failed", result.get("output"))
        else:
            self.assertEqual(result.get("status"), "failed", "it was accepted")
            self.assertRegex(result["output"]["error"], fails)
        return result

    def order(self, request, name="one", *, fails=None):
        draft = self.op("framing", request=request, operation_id=name, topic="index-options")
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST ONLY")
        approve_earlier(self.state, approved)
        if self.older:
            from evidence_support import before_09
            before_09(self.state, approved["run_id"])
        return self.op("order", parent=approved["run_id"], fails=fails)

    def split(self, name, cutoff=CUTOFF):
        self.op("split-dataset", dataset_id=name, training_through=cutoff)

    def freeze(self, run_id):
        """The second decision of a person, with everything that has to be there before it."""
        from evidence_support import ready
        return self.op("freeze-training", run=run_id, **ready(self.state, run_id))

    def study(self, rows, specification=None, name="one", *, fails=None, **changes):
        self.register(name, [*rows, LATER] if rows[-1].get("date") != LATER["date"] and set(rows[0]) == set(LATER) else rows)
        order = self.order(request_for(specification, **changes), name)
        self.split(name)
        return self.op("study", parent=order["run_id"], dataset_id=name, fails=fails)

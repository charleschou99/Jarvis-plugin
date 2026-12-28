"""One honest study of each type with made-up data, from the framing to a confirmed result, one step at a time.

A test takes the whole road, or spoils one step and shows that the holdout stays shut. The rows come from ``checks_support``, with an explicit
seed. The road is dated: the design is approved after the holdout days of the first file and before the first day of the later file.
"""
from datetime import date, timedelta
from types import SimpleNamespace

import checks_support
import panel_support
from evidence_support import PERSON, agree, decided, reference
from kit import blind, interpretations, objections, outcomes, readiness
from kit.store import read
from spec_support import ROOT, Pipeline, approve_earlier
from test_plan import stated

TOPICS = {"event": "equity-events", "portfolio": "equity-events", "prediction": "equity-events"}
CUTOFFS = {"event": "2013-12-31", "portfolio": "2008-12-31", "prediction": "2008-12-31"}
APPROVED = {"event": "2016-12-31T12:00:00+00:00", "portfolio": "2014-12-31T12:00:00+00:00", "prediction": "2014-12-31T12:00:00+00:00"}
ENDS = {"event": "date", "portfolio": "exit_date", "prediction": "outcome_end"}
STARTS = {"event": "available_at", "portfolio": "available_at", "prediction": "available_at"}
LOG = [{"at": "2016-11-16T08:40:00Z", "what": "Read the column names", "rows_through": None, "result_seen": False, "design": None}]
BASIS = {"event": "15 basis points for a round trip, from quoted spreads.", "portfolio": "On average 5 basis points for each unit traded, from quoted half-spreads.", "prediction": None}


def event_study(**changes):
    order, rows, _ = checks_support.events(7, n=700, effect=1.2, sd=3.0, **changes)
    brief = order["approved"]
    brief["specification"]["splits"]["training_through"] = CUTOFFS["event"]
    # The installed method for shares, with the names that its columns have.
    method, named = read(ROOT / "recipes/equity-events.json"), {"before": "return_before", "after": "return_after", "matched": "sector_change"}
    rows = [{named.get(name, name): value for name, value in row.items()} for row in rows]
    for row in rows:  # Everybody knew the news on the day before.
        row["available_at"] = min(row["available_at"], (date.fromisoformat(row["decision_date"]) - timedelta(days=1)).isoformat())
    brief["analysis_method"], spec = method, brief["specification"]
    spec["outcome"] = {"kind": "paired_change", "measure": method["measure"], "before": method["before"], "after": method["after"]}
    spec["comparator"] = {**method["benchmark"], "operation": "subtract"}
    spec["entry_exit"] = {**spec["entry_exit"], "entry": method["before"], "exit": method["after"]}
    base = {"universe": "Listed shares", "population": "Shares with good news", "event_definition": "Good news about a company", "window": "Two sessions after each event",
            "metric": method["measure"], "benchmark": method["benchmark"]}
    return {**base, **brief}, rows


def panel_study(kind, **changes):
    names = {"portfolio": {"return_column": "outcome"}, "prediction": {}}[kind]
    method = panel_support.settings(kind, periods_per_year=12, **names, **({"hold_cost_column": None} if kind == "portfolio" else {}))
    _, rows, _ = checks_support.panel(kind, 5, periods=299, names=20, ic=0.12, **changes)
    if kind == "prediction":
        rows = [{{"entry_date": "outcome_start", "exit_date": "outcome_end"}.get(name, name): value for name, value in row.items()} for row in rows]
    return panel_support.request(method, panel_support.specification(method, CUTOFFS[kind])), rows


def study_of(kind, **changes):
    """(request, rows of the first file, later rows) of an honest study."""
    request, rows = event_study(**changes) if kind == "event" else panel_study(kind, **changes)
    limit, end = APPROVED[kind][:10], ENDS[kind]
    return request, [row for row in rows if row[end] <= limit], [row for row in rows if row[STARTS[kind]] > limit]


def whole(kind, base, rows, *, request=None, plan=None, **changes):
    """The request with everything that a study needs before its approval. ``changes`` replace fields of the brief, and None takes a field out."""
    count = len({row[ENDS[kind]] for row in rows if row[ENDS[kind]] > CUTOFFS[kind]}) if kind != "event" else sum(row["date"] > CUTOFFS[kind] for row in rows)
    effect, spread = {"event": ("1.0", "3.0"), "portfolio": ("1.2", "2.6"), "prediction": ("0.10", "0.25")}[kind]
    full = {**base, "validation_criteria": {"min_sample_size": 20, "mean_excess_above": "0"}, **(request or {}),
            "evidence_plan": stated(**{"study_type": kind, "expected_effect": effect, "variability": spread, "expected_observations": count, **(plan or {})}), **changes}
    if full["validation_criteria"] and full["specification"]["acceptance"]["kind"] == "not_applicable":
        full["specification"] = {**full["specification"], "acceptance": {"kind": "mean_above", "value": "0", "min_sample_size": 20}}
    return {key: value for key, value in full.items() if value is not None}


class Road(Pipeline):
    """The steps of one study. ``self.at`` holds what the last road reached."""

    def approved(self, kind="event", *, request=None, plan=None, at=None, name="one", **changes):
        """Frame and approve. Returns the approval. See ``whole`` for ``request``, ``plan`` and ``changes``."""
        base, rows, later = study_of(kind)
        full = whole(kind, base, rows, request=request, plan=plan, **changes)
        self.at = SimpleNamespace(kind=kind, rows=rows, later=later, name=name)
        draft = self.op("framing", request=full, operation_id="frame-" + name, topic=TOPICS[kind])
        self.at.draft = draft
        done = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=PERSON)
        return approve_earlier(self.state, done, at or APPROVED[kind])

    def trained(self, kind="event", *, rows=None, asset_class=None, **options):
        """Everything up to the training result. Returns its run ID."""
        approved = self.approved(kind, **options)
        at = self.at
        at.approval, at.order = approved["run_id"], self.op("order", parent=approved["run_id"])["run_id"]
        self.register(at.name, at.rows if rows is None else rows, asset_class=asset_class or "equities")
        self.op("split-dataset", dataset_id=at.name, training_through=CUTOFFS[kind], date_column=ENDS[kind])
        at.training = self.op("study", parent=at.order, dataset_id=at.name)["run_id"]
        return at.training

    def told(self, run_id=None, **changes):
        """What the person is asked once about the work before the brief."""
        return readiness.attach_log(self.state, run_id or self.at.training, **{"entries": LOG, "texts": [checks_support.TOLD], "cost_basis": BASIS[self.at.kind], **changes})

    def prepared(self, kind="event", **options):
        """A study with nothing left to repair. Returns the training run ID."""
        run_id = self.trained(kind, **options)
        self.told()
        agree(self.state, run_id)
        return run_id

    def check(self, run_id=None):
        return readiness.check(self.state, run_id or self.at.training)

    def opened(self, kind="event", **options):
        """A study whose holdout a person opened and that was used. Returns the holdout run ID."""
        self.prepared(kind, **options)
        return self.open_it()

    def open_it(self):
        run_id = self.at.training
        self.at.receipt = self.op("freeze-training", run=run_id, **decided(self.check()))
        self.at.holdout = self.op("study", parent=self.at.order, dataset_id=self.at.name, partition="holdout")["run_id"]
        return self.at.holdout

    def later(self, rows=None, name="later"):
        self.register(name, self.at.later if rows is None else rows, asset_class="equities")
        return name

    def disagree(self, run_id=None):
        """A second calculation with one wrong contribution."""
        answer = reference(self.at.kind).answer(blind.packet(self.state, run_id or self.at.training))
        next(row for row in answer["rows"] if row["included"])["contribution"] = "77"
        return blind.compare(self.state, answer)

    def object(self, *objections_, run_id=None):
        """A reviewer answers with (id, claim, check)."""
        packet = readiness.review_packet(self.state, run_id or self.at.training)
        return objections.submit(self.state, {"packet_id": packet["packet_id"], "prepared_by": "Fresh reviewer", "objections": [
            {"id": name, "claim": claim, "check": check} for name, claim, check in objections_]})

    def confirm(self, name="later", **options):
        """Use later data as a person does who read the answer about it and accepted its warnings, if it has any."""
        found = readiness.confirmation(self.state, self.at.order, name)
        options = {**(decided(found) if found["ready"] and found["warnings"] else {}), **options}
        return self.op("study", parent=self.at.order, dataset_id=name, partition="confirmation", **options)

    def conclude(self, run_id, conclusion="validated"):
        finding, = outcomes.findings(self.state, run_id=run_id)
        assert finding["evidence_status"] == "verified", finding
        return interpretations.record(self.state, operation_id=f"{conclusion}-{run_id}", run_id=run_id, conclusion=conclusion, evidence_sha256=finding["evidence_sha256"],
                                      rationale="The approved criteria.", revisit="New data.")

    @staticmethod
    def codes(found, severity="blockers"):
        return [item["code"] for item in found[severity]]

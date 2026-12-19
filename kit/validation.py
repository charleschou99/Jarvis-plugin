"""Narrow qualification of an explicit interpretation, never an execution path."""
from decimal import Decimal

from . import datasets, engine, outcomes, profiles
from .store import Journal, digest


def _identities(db, run):
    rows = (run["input"] or {}).get("rows", [])
    if rows:
        order = db.get(run["parent"])
        approved = engine.require_approval(db, order["parent"])
        method = profiles.analysis_method(approved["brief"])
        module = method.get("module")
        if module == "software_ab":
            return set()
        if module != "paired_event_change" and all("event_id" not in row for row in rows):
            return set()
    dates = outcomes.observation_dates(db, run)
    identities = set()
    for session, row in zip(dates, rows, strict=True):
        event = row["event_id"]
        if not isinstance(event, str) or not event.strip():
            raise ValueError("Incomplete event identity in validation evidence.")
        identities.add((session, event.strip()))
    return identities


def qualify(state, run_id, evidence_sha256):
    """Accept only a first, pre-registered paired result on frozen, independent data."""
    db = Journal.reader(state)
    try:
        db.db.execute("BEGIN")
        run = db.get(run_id)
        result = run["output"]
        if (run["action"] != "study" or run["status"] != "ok"
                or engine.evidence(db, run)[1] != evidence_sha256):
            raise ValueError("Validation requires exact study evidence.")
        order = db.get(run["parent"])
        approved = engine.require_approval(db, order["parent"])
        brief = approved["brief"]
        criteria = brief.get("validation_criteria")
        if not criteria or brief["analysis_method"]["module"] != "paired_event_change":
            raise ValueError("Predefine paired-event criteria in the exact approved brief before training.")
        provenance = result["input_provenance"]
        if not provenance or any(p["evidence"] != "operator_registered" or p["role"] != "holdout"
                                 for p in provenance.values()):
            raise ValueError("Validation requires independent non-synthetic holdout evidence.")
        training_id = result["training_run_id"]
        training = db.get(training_id)
        frozen = {"training_run_id": training_id, "order_id": order["id"],
                  "training_partitions": {k: v["partition_id"] for k, v in training["output"]["input_provenance"].items()},
                  "training_output_sha256": digest(training["output"])}
        if (training["parent"] != order["id"] or set(frozen["training_partitions"]) != set(provenance)
                or any(datasets.frozen_training(db, p["dataset_id"]) != frozen for p in provenance.values())
                or not any(e["kind"] == "training_frozen" and e["at"] < run["created"]
                           and e["details"].get("receipt_sha256") == digest(frozen) for e in db.entries(training_id))):
            raise ValueError("The exact training freeze must predate holdout inspection.")
        prior = outcomes.findings(state, run_id=training_id)
        if not prior or prior[0]["evidence_status"] != "verified" or prior[0]["partition"] != "training":
            raise ValueError("Training evidence is unavailable.")
        # Compare used rows, including aliases and earlier training partitions.
        identities = _identities(db, run)
        for row in db.db.execute("SELECT id FROM runs WHERE action='study' AND rowid < "
                                 "(SELECT rowid FROM runs WHERE id=?)", (run_id,)):
            if identities & _identities(db, db.get(row["id"])):
                raise ValueError("Previously inspected events remain exploratory.")
        mean = Decimal(result["mean_excess_change"])
        cost = brief.get("round_trip_cost")
        if (result["n"] < criteria["min_sample_size"] or mean <= Decimal(criteria["mean_excess_above"])
                or (cost is not None and mean <= Decimal(cost))):
            raise ValueError("Observed results do not meet the approved criteria and any stated cost.")
    except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        raise ValueError("Incomplete validation evidence.") from exc
    finally:
        db.db.close()

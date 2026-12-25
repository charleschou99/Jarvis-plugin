"""Narrow qualification of an explicit interpretation, never an execution path."""
from decimal import Decimal

from . import datasets, engine, outcomes, profiles, scope, standing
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


def require_scope(state, run_id):
    """Only work inside today's scope can be newly promoted. Reading an earlier promotion does not ask."""
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
        if run["action"] != "study":
            return
        with scope.guard(state, "validate", run_id=run_id):
            scope.check_promotion(engine.approved_scope(state, db, run["parent"], "study"))
        if run["status"] == "ok" and "exposure" not in run["output"] and "training_run_id" in run["output"]:
            raise ValueError("This result was recorded before earlier looks were tracked, so it cannot be shown that its events were new. "
                             "It remains exploratory.")
    finally:
        db.db.close()


def require_new(state, run_id):
    """What only a new promotion needs, asked after ``qualify``. An earlier one was made under other rules and stays."""
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
        result = run["output"]
        if result.get("exposure", {}).get("checked_against") != "shared register":
            raise ValueError("This holdout was compared with this records folder only, so another folder may have used it before. The result remains exploratory. "
                             "Setting JARVIS_EXPOSURE_FILE now does not change that, because this holdout is open. Set it to a file outside every records folder before the next one is opened.")
        try:
            catalog = datasets.registry(engine.ROOT)
        except (OSError, ValueError) as problem:
            why = str(problem) if type(problem) is ValueError else "It is missing or cannot be read."
            raise ValueError(f"What trades in the data cannot be checked, because the list of datasets cannot be used. {why} Correct it, then record the conclusion again.") from None
        assets = engine.approved_assets(state, db, run["parent"])
        for item in result["input_provenance"].values():
            name, entry = item["dataset_id"], catalog.get(item["dataset_id"], {})
            if not entry or entry["sha256"] != item["sha256"]:
                raise ValueError(f"The list of datasets does not hold {name} as this study used it, so what trades in it cannot be checked. "
                                 "Put its entry back, then record the conclusion again.")
            if entry.get("asset_class") is None:
                raise ValueError(f"The list of datasets does not say what trades in {name}, so the result remains exploratory. The person who knows the file can add asset_class "
                                 f"to its entry and write there what really trades in it: {', '.join(scope.ASSET_CLASSES)}. If nothing trades in it, leave it out: such data validates nothing here.")
            with scope.guard(state, "validate", run_id=run_id):
                scope.check_data(name, entry["asset_class"], assets)
    finally:
        db.db.close()


def qualify(state, run_id, evidence_sha256):
    """Accept only a first, pre-registered paired result on frozen, independent data."""
    # Verifying the training evidence can start another process, so it happens with no transaction open on the journal.
    # Its evidence hash ties the answer to what the transaction below reads.
    db = Journal.reader(state)
    try:
        training_id = (db.get(run_id)["output"] or {}).get("training_run_id")
    except AttributeError:
        training_id = None
    finally:
        db.db.close()
    if isinstance(training_id, str):
        standing.require(state, training_id)
    prior = outcomes.findings(state, run_id=training_id) if isinstance(training_id, str) else []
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
        if result["training_run_id"] != training_id:
            raise ValueError("Training evidence is unavailable.")
        training = db.get(training_id)
        frozen = {"training_run_id": training_id, "order_id": order["id"],
                  "training_partitions": {k: v["partition_id"] for k, v in training["output"]["input_provenance"].items()},
                  "training_output_sha256": digest(training["output"])}
        if (training["parent"] != order["id"] or set(frozen["training_partitions"]) != set(provenance)
                or any(datasets.frozen_training(db, p["dataset_id"]) != frozen for p in provenance.values())
                or not any(e["kind"] == "training_frozen" and e["at"] < run["created"]
                           and e["details"].get("receipt_sha256") == digest(frozen) for e in db.entries(training_id))):
            raise ValueError("The exact training freeze must predate holdout inspection.")
        if (not prior or prior[0]["evidence_status"] != "verified" or prior[0]["partition"] != "training"
                or prior[0]["evidence_sha256"] != engine.evidence(db, training)[1]):
            raise ValueError("Training evidence is unavailable.")
        if "exposure" in result:
            # Decided against the register before the rows were released.
            looked = result["exposure"]
            if looked["holdout_freshness"] != "fresh":
                raise ValueError(("Previously seen events remain exploratory. " if looked["holdout_freshness"] == "repeated" else
                                  "Events that cannot be shown to be new remain exploratory. ") + looked["note"])
        else:
            # An earlier promotion keeps the rule it was made under: session and event_id, in this journal.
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

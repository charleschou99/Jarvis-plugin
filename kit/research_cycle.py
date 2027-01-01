"""Decide what is worth reviewing and carry out one explicitly approved training calculation.

The model-facing service can ask for a plan. Only the local operator interface may approve it.
The normal study checks still apply. There is no holdout or job dispatch in this module.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

from . import attempts, datasets, engine, gate, identity, interpretations, revisions, runtime, standing
from .store import Journal, clean, coded, digest, encode

SUGGESTIONS = {
    "repair": "Recover the source before using this result. Do not spend a new observation on it.",
    "revise": "Check the correction, revise the premise and compare a different explanation on training data.",
    "resolve": "Compare the conflicting designs and costs against the same observation dates.",
    "challenge": "Try to disprove the leading explanation with an independent control on training data.",
    "replicate": "Specify an independent replication and its failure condition. Leave unseen observations sealed.",
    "retire": "Retain the unsuccessful attempt. Reopen the hypothesis only if the explanation or evidence changes.",
    "measure": "Check the independent calculation and the minimum useful effect before considering a new experiment.",
}


def recommendation(finding):
    """A deterministic decision with one primary reason. The recommendation itself never approves work."""
    word = finding.get("conclusion")
    if finding.get("standing") or finding.get("evidence_status") != "verified" or finding.get("status") != "ok":
        action = "repair"
    elif (finding.get("support") or {}).get("status") == "suspended":
        action = "revise"
    elif finding.get("opposed_by_run_ids"):
        action = "resolve"
    elif word in ("unsupported", "superseded"):
        action = "retire"
    elif word == "validated":
        action = "replicate"
    elif word == "promising":
        action = "challenge"
    else:
        action = "measure"
    return {"action": action, "run_id": finding["run_id"], "profile_id": finding.get("profile_id"),
            **({"history_check": finding["history_check"]} if "history_check" in finding else {}),
            "evidence_sha256": finding.get("evidence_sha256"), "reason": (finding.get("support") or {}).get("reason")
            or finding.get("evidence_reason") or finding.get("conclusion_note") or word or "No current conclusion.",
            "next_step": SUGGESTIONS[action], "permission": "No execution authorized",
            "prior_attempts": None, "history": finding.get("attempts_note")}


def plan(state, recalled=None):
    """Re-evaluate on every read. A prior 'promising' label cannot outrank changed evidence."""
    if recalled is None:
        recalled = interpretations.recall(state, include_paused=False)
    decisions = [recommendation(item) for item in recalled["findings"]]
    for choice in decisions:
        if choice["action"] != "repair" and choice["run_id"]:
            choice["prior_attempts"] = attempts.known(state, choice["run_id"]).get("tries")
    # Within an action keep the order of recall. Show all unresolved corrections before new work.
    decisions.sort(key=lambda r: list(SUGGESTIONS).index(r["action"]))
    return {"next": next((d for d in decisions if d["action"] != "retire"), None), "decisions": decisions,
            "permission_required": True, "limits": "These are research suggestions. No approval, holdout use or validation follows from a plan."}


def _local(state):
    if gate.governed() or gate.marked(state):
        raise coded("request_invalid", "Use the host's signed approval and study route for governed research.")
    runtime.require_current()
    if not (Path(state) / "journal.sqlite3").is_file():
        raise coded("request_invalid", "Choose an existing, approved work order.")


def _check_basis(state, links):
    bound = []
    for link in links:
        if not revisions.reference(link):
            raise coded("request_invalid", "A prerequisite needs a run ID and an evidence hash.")
        rid = link["run_id"]
        answers = interpretations.recall(state, run_id=rid)["findings"]
        if (len(answers) != 1 or answers[0].get("evidence_sha256") != link["evidence_sha256"]
                or answers[0].get("conclusion") not in revisions.POSITIVE
                or recommendation(answers[0])["action"] not in ("challenge", "replicate")):
            raise coded("evidence_not_verified", "A prerequisite no longer supports the proposal. Review the current plan.")
        bound.append({**link, "conclusion": answers[0]["conclusion"], "support": answers[0].get("support"),
                      "interpretation": digest(answers[0]["interpretation_history"])})
    return bound


def preview(state, order_id, dataset_id, depends_on=()):
    """Bind an exact approved work order, registered training split, version, owner and prerequisites."""
    _local(state)
    if not isinstance(depends_on, (tuple, list)) or len(depends_on) > 32:
        raise coded("request_invalid", "Give a list of at most 32 supporting studies.")
    links = _check_basis(state, depends_on)
    if len({link["run_id"] for link in links}) != len(links):
        raise coded("request_invalid", "Do not name one supporting study twice.")
    db = Journal.reader(state)
    try:
        db.db.execute("BEGIN")
        order = engine.completed(db, order_id, "order")
        approved = engine.require_approval(db, db.get(order_id)["parent"])
        if approved["brief"] != order["approved"] or approved["brief_sha256"] != order["brief_sha256"]:
            raise coded("record_changed", "The agreement and order differ. Review the exact design again.")
        standing.require(state, order_id)
        entry = datasets.registry(engine.ROOT)
        split = datasets.require_split(db, entry, dataset_id, "observations")
        training = split["partitions"]["training"]
        if not training or datasets.frozen_training(db, dataset_id):
            raise coded("request_invalid", "Select an unfrozen training dataset. This command cannot open or repeat a holdout.")
        if db.db.execute("SELECT 1 FROM runs WHERE action='study' AND parent=? AND "
                         "json_extract(input,'$.arguments.dataset_id')=? AND status IN ('ok','running')", (order_id, dataset_id)).fetchone():
            raise coded("request_invalid", "This exact order and dataset already have a study or an open attempt. Read it first.")
        from . import exposure
        path, shared = exposure._location(db)
        document = {"kind": "jarvis-training/1", "engine": runtime.running(), "binding": list(identity.binding()),
                    "state": digest(str(Path(state).resolve())), "register": digest(str(path.resolve())), "shared": shared,
                    "order_id": order_id, "order_sha256": digest(order), "brief_sha256": order["brief_sha256"],
                    "approved": order["approved"], "dataset_id": dataset_id, "source": split["source"],
                    "asset_class": entry[dataset_id].get("asset_class"), "partition": "training", "split_rule": split["rule"],
                    "partition_id": training["partition_id"], "rows_sha256": training["sha256"], "prerequisites": links,
                    "budget": {"studies": 1, "holdouts": 0, "model_calls": 0, "spend": 0}, "approval_identity": "unauthenticated_local"}
    finally:
        db.db.close()
    if clean(document) != document:
        raise coded("secret_given", "The approval cannot contain configured secrets.")
    return {"digest": digest(document), "experiment": document}


def _time():
    return datetime.now(timezone.utc)


def _open(state):
    _local(state)
    db = sqlite3.connect(Path(state) / "experiment_decisions.sqlite3", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA synchronous=FULL")
    db.execute("CREATE TABLE IF NOT EXISTS approvals(digest TEXT PRIMARY KEY, document TEXT NOT NULL, approved TEXT NOT NULL, "
               "expires TEXT NOT NULL, status TEXT NOT NULL, claimed TEXT, run_id TEXT)")
    return db


def _verify(state, key, document):
    if document.get("kind") != "jarvis-training/1" or digest(document) != key:
        raise coded("record_changed", "The approved experiment changed.")
    links = [{name: row[name] for name in ("run_id", "evidence_sha256")} for row in document["prerequisites"]]
    current = preview(state, document["order_id"], document["dataset_id"], links)
    if current["digest"] != key:
        raise coded("record_changed", "The approved experiment or one of its sources changed. Review the design again.")


def approve(state, experiment, key):
    """Operator action. Called only after a review of the full digest. No MCP write tool exposes it."""
    _local(state)
    _verify(state, key, experiment)
    with closing(_open(state)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        moment = _time()
        db.execute("INSERT OR IGNORE INTO approvals(digest,document,approved,expires,status) VALUES (?,?,?,?,?)",
                   (key, encode(experiment), moment.isoformat(), (moment + timedelta(hours=48)).isoformat(), "approved"))
        row = _row(db, key)
        return {"digest": key, "expires": row["expires"], "status": _status(row, moment)}


def _row(db, key):
    row = db.execute("SELECT * FROM approvals WHERE digest=?", (key,)).fetchone()
    if not row or digest(json.loads(row["document"])) != key:
        raise coded("not_approved", "No matching approval exists for this exact experiment.")
    doc = json.loads(row["document"])
    if (doc.get("binding") != list(identity.binding())
            or datetime.fromisoformat(row["expires"]) - datetime.fromisoformat(row["approved"]) != timedelta(hours=48)):
        raise coded("not_approved", "This approval belongs to another owner or workspace.")
    return row


def _status(row, now):
    if row["status"] == "approved" and not datetime.fromisoformat(row["approved"]) <= now < datetime.fromisoformat(row["expires"]):
        return "expired"
    return row["status"]


def revoke(state, key):
    with closing(_open(state)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = _row(db, key)
        if row["status"] not in {"approved", "revoked"}:
            raise coded("not_approved", "An attempt has already consumed this approval. Do not repeat it.")
        db.execute("UPDATE approvals SET status='revoked' WHERE digest=?", (key,))
        return {"digest": key, "status": "revoked"}


def _reconcile(state, row):
    """Report a witnessed commit across an interrupted return, without taking a second claim."""
    if row["status"] != "claimed" or not row["claimed"] or row["run_id"]:
        return {}
    from . import outcomes
    doc = json.loads(row["document"])
    try:
        journal = Journal.reader(state)
        with closing(journal.db) as c:
            c.execute("BEGIN")
            ids = c.execute("SELECT id FROM runs WHERE action='study' AND parent=? AND "
                            "json_extract(input,'$.experiment_sha256')=? LIMIT 2",
                            (doc["order_id"], row["digest"])).fetchall()
            if len(ids) != 1:
                return {}
            run = journal.get(ids[0][0])
            source = run["input"]["input_provenance"]["observations"]
            if (run["status"] != "ok" or source["role"] != "training" or source["dataset_id"] != doc["dataset_id"]
                    or source["partition_id"] != doc["partition_id"] or source["partition_sha256"] != doc["rows_sha256"]
                    or not outcomes._original(journal, run, independent=True)):
                return {}
            return {"status": "completed", "run_id": run["id"], "recovered_from_journal": True}
    except (OSError, sqlite3.Error, LookupError, TypeError, ValueError, AttributeError):
        return {}  # Unknown or inconsistent evidence never changes a consumed claim.


def status(state, key):
    with closing(_open(state)) as db:
        row = _row(db, key)
        result = {k: row[k] for k in row.keys() if k != "document"}
        result["status"] = _status(row, _time())
        result.update(_reconcile(state, row))
        return result


def at_boundary(args, order, provenance, approved):
    """Check the engine's own input just before reading rows. Save the basis in the witnessed study."""
    key, doc, expires = approved
    links = [{k: r[k] for k in ("run_id", "evidence_sha256")} for r in doc["prerequisites"]]
    item = provenance["observations"]
    if (gate.governed() or args.partition != "training" or args.parent != doc["order_id"]
            or args.dataset_id != doc["dataset_id"] or digest(order) != doc["order_sha256"]
            or item["partition_sha256"] != doc["rows_sha256"] or item["partition_id"] != doc["partition_id"]
            or set(provenance) != {"observations"} or _check_basis(args.state, links) != doc["prerequisites"]
            or _time() >= expires):
        raise coded("not_approved", "The approved experiment is no longer current. The attempt is spent.")
    return {"prerequisites": links, "experiment_sha256": key}


def dispatch(state, key):
    """Claim before reading training rows. An interrupted claim remains spent, never automatically retried."""
    with closing(_open(state)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = _row(db, key)
            if row["status"] in ("completed", "failed", "claimed"):
                return {"digest": key, "status": row["status"], "run_id": row["run_id"], "replayed": True,
                        **_reconcile(state, row)}
            document = json.loads(row["document"])
            _verify(state, key, document)
            moment = _time()
            if _status(row, moment) != "approved":
                raise coded("not_approved", "The approval expired or was revoked. No data was opened.")
            db.execute("UPDATE approvals SET status='claimed',claimed=? WHERE digest=?", (moment.isoformat(), key))
        # Re-read at the ordinary study boundary as well as before the durable claim.
        _verify(state, key, document)
        context = engine._planned_experiment.set((key, document, datetime.fromisoformat(row["expires"])))
        try:
            result = engine.operate(state, "study", parent=document["order_id"], dataset_id=document["dataset_id"], partition="training")
        finally:
            engine._planned_experiment.reset(context)
        end = "completed" if result["status"] == "ok" else "failed"
        with db:
            db.execute("UPDATE approvals SET status=?,run_id=? WHERE digest=? AND status='claimed'", (end, result["run_id"], key))
        return {"digest": key, "status": end, "run_id": result["run_id"], "replayed": False, "next_research": plan(state)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state", required=True, type=Path)
    cli.add_argument("action", choices=("plan", "preview", "approve", "status", "revoke", "run"))
    cli.add_argument("--order")
    cli.add_argument("--dataset")
    cli.add_argument("--basis", action="append", default=[], help="supporting run ID and hash, separated by /")
    cli.add_argument("--digest")
    args = cli.parse_args()
    try:
        _local(args.state)
        if args.action == "plan":
            result = plan(args.state)
        elif args.action in {"preview", "approve"}:
            links = [dict(zip(("run_id", "evidence_sha256"), ref.split("/"), strict=True)) for ref in args.basis]
            result = preview(args.state, args.order, args.dataset, links)
            if args.action == "approve":
                if not sys.stdin.isatty():
                    raise ValueError("Approval requires an interactive operator.")
                print(json.dumps(result, indent=2))
                if input("Type APPROVE and the full digest after reviewing this experiment. ") != "APPROVE " + result["digest"]:
                    raise ValueError("Approval cancelled.")
                result = approve(args.state, result["experiment"], result["digest"])
        else:
            result = {"run": dispatch, "revoke": revoke, "status": status}[args.action](args.state, args.digest)
        print(json.dumps(result, indent=2, ensure_ascii=False))
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()

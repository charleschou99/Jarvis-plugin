"""Human decisions about procedural lessons, recorded against the original trial."""
import json

from . import standing
from .research import required_text
from .store import clean, digest, loads
from .lesson_experiment import validate_transfer


def get_lesson(db, lesson_id):
    row = db.db.execute("SELECT run_id, details FROM events WHERE seq=? AND kind='lesson_draft'",
                        (lesson_id,)).fetchone()
    if row is None:
        raise ValueError("Unknown lesson ID in this journal.")
    lesson = {**loads(row["details"]), "lesson_id": str(lesson_id), "approval": None, "adoption": None}
    for event in db.entries(row["run_id"]):
        details = event["details"]
        if event["kind"] in ("lesson_approval", "lesson_adoption") and details.get("lesson_id") == str(lesson_id):
            field = "approval" if event["kind"] == "lesson_approval" else "adoption"
            lesson[field] = {"at": event["at"], **details}
    return lesson


def draft(db, run, review_id, evidence_hash, instruction, criterion):
    if run["action"] not in ("trial-discovery", "trial-study") or "answer" not in run["input"]:
        raise ValueError("Select a manual trial with a recorded answer.")
    review = next((e for e in db.entries(run["id"]) if e["seq"] == review_id and e["kind"] == "human_review"), None)
    if not review or review["details"]["hash"] != evidence_hash:
        raise ValueError("Select a human review of this trial's current evidence.")
    details = clean({"source_run_id": run["id"], "factory": run["factory"], "review_id": review_id,
                     "evidence_sha256": evidence_hash, "correction": review["details"]["note"],
                     "instruction": instruction.strip(), "criterion": criterion.strip()})
    required_text(details, ("instruction", "criterion"))
    details["draft_sha256"] = digest(details)
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        prior = next((e for e in db.entries(run["id"]) if e["kind"] == "lesson_draft"
                      and e["details"]["draft_sha256"] == details["draft_sha256"]), None)
        lesson_id = prior["seq"] if prior else db.event(run["id"], "lesson_draft", details)
    return get_lesson(db, lesson_id)


def decide(db, args):
    if not args.reviewer.strip():
        raise ValueError("Name the reviewer making the decision.")
    with db.db:
        db.db.execute("BEGIN IMMEDIATE")
        lesson = get_lesson(db, args.lesson_id)
        standing.require(args.state, lesson["source_run_id"], db=db)
        details = {"lesson_id": lesson["lesson_id"], "reviewer": args.reviewer.strip()}
        if args.action == "approve-lesson":
            if args.hash != lesson["draft_sha256"]:
                raise ValueError("Approve the exact wording and criterion using the displayed draft hash.")
            if not lesson["approval"]:
                db.event(lesson["source_run_id"], "lesson_approval", {**details, "hash": args.hash})
        else:
            if not lesson["approval"] or not args.note.strip():
                raise ValueError("Adoption requires an approved lesson and a human assessment of the criterion.")
            pairs = validate_transfer(db, lesson, args.pair)
            decision = clean({**details, "pairs": pairs, "note": args.note.strip()})
            prior = lesson["adoption"]
            if prior and any(prior[key] != value for key, value in decision.items()):
                raise ValueError("This lesson already has a recorded adoption decision. Inspect it with show-lesson.")
            if not prior:
                db.event(lesson["source_run_id"], "lesson_adoption", decision)
    return get_lesson(db, args.lesson_id)

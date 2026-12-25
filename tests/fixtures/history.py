"""Records saved before Jarvis became finance-only, and how they were made.

    python tests/fixtures/history.py PLUGIN_CHECKOUT_THAT_STILL_ALLOWED_THEM

The tests restore these files and check that today's version reads them exactly as it did then.
"""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import sys

FOLDER = Path(__file__).with_name("history")
SPLIT = {"user_column": "user_id", "training_percent": 70}
THEMES = {"question": "What themes occur in these interviews?", "hypothesis": "Participants describe common themes.",
          "universe": "Interview transcripts", "deliverable": "A thematic summary"}
BATTERY = {"question": "Does humidity affect battery performance gap?", "metric": "performance gap"}
DIVIDEND = {"question": "Do dividend cuts change trading volume in listed utilities?",
            "hypothesis": "A dividend cut raises utility share volume within a week."}


def restore(state):
    """Put the old journal, profiles and topics in a new state folder. Return their IDs."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    for path in FOLDER.glob("*.sql"):
        with closing(sqlite3.connect(state / (path.stem + ".sqlite3"))) as db:
            db.executescript(path.read_text(encoding="utf-8"))
    for name in ("profiles", "topics"):
        shutil.copytree(FOLDER / name, state / name)
    return json.loads((FOLDER / "ids.json").read_text(encoding="utf-8"))


def generate(checkout, state):
    sys.path.insert(0, str(checkout))
    from kit import approval, engine, interpretations, outcomes, profiles
    from kit.store import Journal, read
    from review_queue import ReviewQueue

    def operate(action, **options):
        result = engine.operate(state, action, trace="off", **options)
        assert result.get("status", "ok") == "ok", result
        return result

    def draft_id(run):
        return {"run_id": run["run_id"], "brief_sha256": run["output"]["brief_sha256"], "profile_id": run["output"]["profile_id"]}

    profiles.create_topic(state, "market-structure", "Market structure", "Liquidity and execution quality")
    profiles.create_topic(state, "field-notes", "Field notes", "Interview themes")
    profiles.create_topic(state, "battery", "Battery science", "Battery reliability")
    profiles.create_profile(state, "battery", BATTERY, "battery-idea")
    operate("split-dataset", dataset_id="synthetic-software-ab", **SPLIT)
    base = read(Path(checkout) / "examples/software-ab-request.json")
    ids, saved = {}, []
    for stage in ("study", "order", "approval", "draft"):
        body = {**base, "question": f"{base['question'][:-1]} in the {stage} experiment?"} if stage != "study" else base
        body = {**body, "hypothesis": f"{body['hypothesis'][:-1]} ({stage})."} if stage != "study" else body
        draft = operate("framing", request=body, topic="software-ab", operation_id="old-" + stage, distinct_from=saved or None)
        saved = sorted([*saved, draft["output"]["profile_id"]])
        ids[stage] = {"draft": draft_id(draft)}
        if stage == "draft":
            continue
        approved = operate("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="Synthetic reviewer")
        ids[stage]["approval"] = approved["run_id"]
        if stage == "approval":
            continue
        ids[stage]["order"] = operate("order", parent=approved["run_id"])["run_id"]
        if stage == "order":
            continue
        training = operate("study", parent=ids[stage]["order"], dataset_id="synthetic-software-ab", partition="training")
        operate("freeze-training", run=training["run_id"])
        holdout = operate("study", parent=ids[stage]["order"], dataset_id="synthetic-software-ab", partition="holdout")
        ids[stage].update(training=training["run_id"], holdout=holdout["run_id"])
        finding, = outcomes.findings(state, run_id=holdout["run_id"])
        interpretations.record(state, operation_id="old-conclusion", run_id=holdout["run_id"],
                               evidence_sha256=finding["evidence_sha256"], conclusion="promising",
                               rationale="Variant B converted more often.", revisit="A second experiment.")
    for name, body in (("themes", THEMES), ("dividend", DIVIDEND)):
        ids[name] = {"draft": draft_id(operate("framing", request=body, topic="general", operation_id="old-" + name))}
    run = ids["draft"]["draft"]["run_id"]
    journal = Journal.reader(state)
    try:
        ReviewQueue(state).submit(approval.review_request(run, journal.get(run)["output"]))
    finally:
        journal.db.close()
    ids["expected"] = {"findings": json.loads(json.dumps(outcomes.findings(state, profile_id=ids["study"]["draft"]["profile_id"])))}
    return ids


def main():
    import tempfile
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        state = Path(work) / "state"
        ids = generate(Path(sys.argv[1]).resolve(), state)
        FOLDER.mkdir()
        for path in (state / "journal.sqlite3", state / "reviews.sqlite3", state / "interpretations.sqlite3"):
            with closing(sqlite3.connect(path)) as db:
                (FOLDER / (path.stem + ".sql")).write_text("\n".join(db.iterdump()) + "\n", encoding="utf-8", newline="\n")
        for name in ("profiles", "topics"):
            shutil.copytree(state / name, FOLDER / name)
    (FOLDER / "ids.json").write_text(json.dumps(ids, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

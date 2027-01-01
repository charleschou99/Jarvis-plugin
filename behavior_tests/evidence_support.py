"""What a person and an assistant do between a training run and its holdout, for tests that need an opened one.

Nothing here goes around a rule: the second calculation is made by the reference programs, which import nothing from Jarvis, and the
holdout opens by the hash of the check. A study with a blocker stays shut here too.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

import blind_reference
import panel_reference
from kit import blind, outcomes, readiness, validation
from kit.store import Journal, encode
from test_plan import stated

PERSON = "TEST"


def estimate(**changes):
    """The plan of a study that reports a size and confirms nothing, for tests that validate nothing. Its made-up events differ little."""
    return stated(**{"claim": "estimate", "variability": "0.50", "expected_observations": 30, **changes})


def identified(rows, word="SYN"):
    """The same events with the columns that say which ones they are, as an honest file has them."""
    return [{**row, "instrument": f"{word}-{row['event_id']}", "event_type": "addition", "available_at": row["date"] + "T13:30:00Z"} for row in rows]


def reference(study_type):
    """The program that calculates a study of this type again and imports nothing from Jarvis."""
    return blind_reference if study_type == "event" else panel_reference


def agree(state, run_id):
    """An independent second calculation of a training run, by the reference program of its study type."""
    packet = blind.packet(state, run_id)
    return blind.compare(state, reference(packet["specification"].get("study_type", "event")).answer(packet))


def ready(state, run_id, person=PERSON):
    """Everything that has to be there before the holdout. Returns the options with which ``freeze-training`` opens it.

    The options of a study that is not ready open nothing, and the freeze then says why.
    """
    if readiness.check(state, run_id)["stage"] in ("open", "earlier_rules"):
        return {}
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
        brief, done = db.get(run["parent"])["output"]["approved"], blind.status(db, run_id)
    finally:
        db.db.close()
    if "specification" in brief and (brief.get("evidence_plan") or {}).get("claim") == "confirm" and done is None:
        agree(state, run_id)
    readiness.attach_log(state, run_id, nothing_to_add=True, person=person)
    return decided(readiness.check(state, run_id), person)


def decided(found, person=PERSON):
    """What a person gives who read this check or this answer about later data, accepted every open warning in it and wants to go on."""
    return {"readiness_sha256": found["readiness_sha256"], "person": person, **({"accepted_warnings": readiness.warning_codes(found["warnings"])} if found["warnings"] else {})}


def before_09(state, approval_id):
    """Turn an approval into one from before the evidence rules, as it stands in older journals. Returns its run ID.

    Some rules of Jarvis are about data that the present rules never open, such as rows that identify no event. They still hold for older
    designs. Jarvis has no way to do this, so the test writes into the journal. Call it before the work order is made.
    """
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db, db:
        stored = json.loads(db.execute("SELECT output FROM runs WHERE id=? AND action='approve'", (approval_id,)).fetchone()[0])
        for name in ("evidence_rules", "design_sha256"):
            del stored[name]
        db.execute("UPDATE runs SET output=? WHERE id=?", (encode(stored), approval_id))
    return approval_id


def as_recorded(state, run_id):
    """Take the result of a study as it stands in the journal now for the one that was recorded. For a test that makes another study by editing one: a result that
    was only edited is refused."""
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
        (item, fingerprint), source = outcomes._project(db, run), outcomes._sources(db, run)[1]
    finally:
        db.db.close()
    del item["_pointers"]
    with closing(sqlite3.connect(Path(state) / "journal.sqlite3")) as db, db:
        db.execute("UPDATE outcome_index SET snapshot=?, evidence_sha256=? WHERE run_id=?", (encode(item), fingerprint, run_id))
        db.execute("UPDATE outcome_receipts SET source_sha256=? WHERE run_id=?", (source, run_id))


@contextmanager
def before_grades(state):
    """Record conclusions as the version before specifications and grades did: it asked for neither, and its entry names no grade."""
    with patch.object(blind, "require_promotable"), patch.object(validation, "require_confirmed", return_value={}):
        yield
    with closing(sqlite3.connect(Path(state) / "interpretations.sqlite3")) as db, db:
        db.execute("UPDATE interpretations SET payload=json_remove(payload, '$.grade')")

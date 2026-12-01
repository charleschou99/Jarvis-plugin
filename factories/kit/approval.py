"""Approval records tied to the exact reviewed draft and brief hash.

Staging a draft does not bind approval. A work order accepts only a receipt
signed by the presence helper for that draft and hash.
"""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from kit import presence, research
from kit.store import digest


def review_request(draft_id, draft):
    fingerprint = draft["brief_sha256"]
    if not re.fullmatch(r"[0-9a-f]{32}", draft_id) or digest(draft["brief"]) != fingerprint:
        raise ValueError("The stored brief or its hash is invalid.")
    return {"draft_id": draft_id, "brief_sha256": fingerprint, "brief": draft["brief"],
            "readiness": draft["readiness"]}


def stage(request, expected, reviewer, profile=None):
    """Check the staged draft. This does not bind approval."""
    checked = review_request(request["draft_id"], request)
    return {**research.approve(checked, expected, reviewer, profile), "draft_id": checked["draft_id"]}


def record(request, expected, reviewer, profile=None):
    """Retained name for the staging check. It still cannot bind a receipt."""
    return stage(request, expected, reviewer, profile)


def bind(state, request, reviewer, profile=None):
    """Ask the presence helper to sign this staged draft and hash."""
    presence.refuse_key_in_state(state)
    staged = stage(request, request["brief_sha256"], reviewer, profile)
    signature = presence.sign(staged["draft_id"], staged["brief_sha256"], staged["reviewer"])
    return {**staged, "presence": {"version": 1, "signature": signature}}


def validate(request, stored):
    if not isinstance(stored, dict):
        raise ValueError("An approval record is required.")
    staged = stage(request, stored.get("brief_sha256"), stored.get("reviewer"))
    presence_record = stored.get("presence")
    signature = presence_record.get("signature") if isinstance(presence_record, dict) else None
    if not isinstance(signature, str):
        raise ValueError(presence.SIGNATURE_ERROR)
    presence.verify(staged["draft_id"], staged["brief_sha256"], staged["reviewer"], signature)
    expected = {**staged, "presence": {"version": 1, "signature": signature}}
    # A historical certificate can remain beside the signature; it is not the approval.
    fields = {key: value for key, value in stored.items() if key != "certificate"}
    if fields != expected:
        raise ValueError("The stored approval differs from the exact reviewed draft.")
    return expected


def find_valid(db, draft_id, reviewer=None):
    rows = db.db.execute(
        "SELECT id, output FROM runs WHERE parent=? AND action='approve' AND status='ok' ORDER BY created, id",
        (draft_id,),
    ).fetchall()
    if not rows:
        return None
    request = review_request(draft_id, db.get(draft_id)["output"])
    found = None
    for run_id, output in rows:
        stored = json.loads(output)
        try:
            verified = validate(request, stored)
        except ValueError:
            continue
        if reviewer is not None and verified["reviewer"] != reviewer:
            raise ValueError("A different reviewer already approved this draft.")
        found = {"run_id": run_id, "factory": "framing", "status": "ok", "trace": "off", "output": verified}
    return found


def require_current_review(state, draft_id):
    path = Path(state).resolve() / "reviews.sqlite3"
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)) as db:
        stale = db.execute(
            "SELECT 1 FROM reviews WHERE prior_id=? OR (draft_id=? AND status='changes_requested')",
            (draft_id, draft_id),
        ).fetchone()
    if stale:
        raise ValueError("This draft has requested changes or was superseded. Use the current revision.")


def journal_directory(db):
    located = db.db.execute("PRAGMA database_list").fetchone()
    return Path(located[2]).resolve().parent

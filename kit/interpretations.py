"""Explicit interpretations over immutable, independently verified study findings."""
import json
import sqlite3
from pathlib import Path

from . import outcomes, profiles
from .store import clean, encode, now

_CONCLUSIONS = {"inconclusive", "unsupported", "promising", "validated", "superseded"}


def _db(state):
    Path(state).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(Path(state) / "interpretations.sqlite3", timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS interpretations (seq INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)")
    return db


def record(state, *, operation_id, run_id, evidence_sha256, conclusion, rationale, revisit):
    profiles.operation(operation_id)
    for name, value in (("run_id", run_id), ("evidence_sha256", evidence_sha256),
                        ("rationale", rationale), ("revisit", revisit)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Supply nonblank {name}.")
    if conclusion not in _CONCLUSIONS:
        raise ValueError("Unknown research conclusion.")
    payload = {"operation_id": operation_id, "run_id": run_id, "evidence_sha256": evidence_sha256,
               "conclusion": conclusion, "rationale": rationale, "revisit": revisit}
    if clean(payload) != payload:
        raise ValueError("Interpretations cannot contain configured secrets.")
    db = _db(state)
    try:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT payload FROM interpretations WHERE operation_id=?", (operation_id,)).fetchone()
        if prior:
            existing = json.loads(prior[0])
            if any(existing.get(k) != v for k, v in payload.items()):
                raise ValueError("Operation ID already used for a different interpretation.")
            db.commit()
            return existing
        matches = outcomes.findings(state, run_id=run_id)
        if len(matches) != 1 or matches[0].get("evidence_status") != "verified" or matches[0].get("evidence_sha256") != evidence_sha256:
            raise ValueError("Interpretation requires the exact verified source evidence.")
        if matches[0].get("conclusion") == "blocked":
            raise ValueError("A failed calculation cannot support a research interpretation.")
        if conclusion == "validated":
            from .validation import qualify
            qualify(state, run_id, evidence_sha256)
        payload["recorded_at"] = now()
        db.execute("INSERT INTO interpretations(operation_id,payload) VALUES (?,?)", (operation_id, encode(payload)))
        db.commit()
        return payload
    finally:
        db.close()


def resolved_findings(state, *, profile_id=None, run_id=None):
    """Yield each finding and the exact interpretation that still applies, if any."""
    found = outcomes.findings(state, profile_id=profile_id, run_id=run_id)
    path = Path(state) / "interpretations.sqlite3"
    history = {}
    if path.is_file():
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            for (raw,) in db.execute("SELECT payload FROM interpretations ORDER BY seq"):
                item = json.loads(raw)
                history.setdefault(item.get("run_id"), []).append(item)
        finally:
            db.close()
    for finding in found:
        entries = history.get(finding.get("run_id"), [])
        finding["interpretation_history"] = entries
        applicable = [x for x in entries if x.get("evidence_sha256") == finding.get("evidence_sha256")]
        applied = None
        if finding.get("evidence_status") == "verified" and finding.get("conclusion") != "blocked" and applicable:
            latest = applicable[-1]
            valid = latest.get("conclusion") in _CONCLUSIONS
            if latest.get("conclusion") == "validated":
                from .validation import qualify
                try:
                    qualify(state, finding["run_id"], finding["evidence_sha256"])
                except ValueError:
                    valid = False
                    finding["validation_status"] = "unverifiable"
            if valid:
                finding.update(conclusion=latest["conclusion"], rationale=latest["rationale"], revisit=latest["revisit"])
                applied = latest
        yield finding, applied


def recall(state, *, profile_id=None, run_id=None, query=None, include_paused=True):
    """Read findings and their sourced interpretations without changing research state."""
    from daily import agenda, feasibility, memory
    found = [finding for finding, _ in resolved_findings(state, profile_id=profile_id, run_id=run_id)]
    # The server leaves paused ideas out of a free-text query alone, as search does.
    paused = set() if include_paused else memory.paused_profile_ids(state)
    left_out = {f.get("profile_id") for f in found} & paused
    found = [f for f in found if f.get("profile_id") not in paused]
    for finding in found:
        if finding["evidence_status"] == "unindexed":
            finding["next_step"] = "Backfill this journal with jarvis_rebuild_memory, then check the source again."
        elif finding["evidence_status"] != "verified":
            finding["next_step"] = "Recover the missing or changed source before relying on this study."
        elif finding["conclusion"] == "blocked":
            finding["next_step"] = "Inspect the recorded error and correct the failed input or calculation before retrying."
        else:
            finding["next_step"] = finding.get("revisit") or "Specify what evidence would change the conclusion."
    # A running study starts with only an order parent; resolve that saved order
    # once for all profiles, rather than inferring research from approval state.
    runs = agenda._runs(Path(state) / "journal.sqlite3")
    by_id = {run["id"]: run for run in runs}
    running = set()
    for run in runs:
        if run["action"] != "study" or run["status"] != "running":
            continue
        order = by_id.get(run.get("parent")) or {}
        if order.get("action") != "order" or order.get("status") != "ok":
            continue
        brief = ((order.get("output") or {}).get("approved") or {})
        identity = (brief.get("profile_id"), brief.get("revision"), brief.get("profile_sha256"))
        if all(value is not None for value in identity):
            running.add(identity)
    statuses = []
    for item in agenda.items(state):
        if profile_id and item["profile_id"] != profile_id:
            continue
        if item["profile_id"] in paused:
            left_out.add(item["profile_id"])
            continue
        if run_id and not any(f.get("profile_id") == item["profile_id"] for f in found):
            continue
        status = dict(item)
        try:
            p = profiles.get_profile(state, item["profile_id"])
            status.update(feasibility.summary(p))
        except (ValueError, OSError, KeyError):
            pass
        related = [f for f in found if f.get("profile_id") == item["profile_id"] and f.get("revision") == item.get("revision") and f.get("profile_sha256") == item.get("profile_sha256")]
        if related:
            latest = related[0]
            status["latest_outcome"] = {k: latest.get(k) for k in
                                        ("run_id", "evidence_sha256", "evidence_status", "conclusion", "revisit")}
        identity = (item.get("profile_id"), item.get("revision"), item.get("profile_sha256"))
        if identity in running:
            status["research_status"] = "investigating"
        elif related:
            status["research_status"] = related[0].get("conclusion", "inconclusive")
        elif status.get("method_status") in ("missing", "incompatible", "changed"):
            status["research_status"] = "blocked"
            status["next_step"] = "Resolve the method blocker, verify the implementation and review the exact revision."
        else:
            status["research_status"] = "untested"
        statuses.append(status)
    if query:
        needle = query.casefold().strip()
        if needle:
            found = [f for f in found if needle in encode(f).casefold()]
            ids = {f.get("profile_id") for f in found}
            statuses = [p for p in statuses if p.get("profile_id") in ids or needle in encode(p).casefold()]
    result = {"findings": found, "profiles": statuses}
    if paused:
        result["paused_left_out"] = len(left_out)
    return result

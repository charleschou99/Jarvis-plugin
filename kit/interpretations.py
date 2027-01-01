"""Explicit interpretations over immutable, independently verified study findings."""
import json
import re
import sqlite3
from pathlib import Path

from . import attempts, blind, exposure, gate, monitoring, outcomes, profiles, standing, warm
from .plan import unsaid
from .store import MALFORMED, Journal, clean, coded, damaged_runs, encode, forgiving, now

_CONCLUSIONS = {"inconclusive", "unsupported", "promising", "validated", "superseded"}


def _db(state):
    gate.entered()
    Path(state).mkdir(parents=True, exist_ok=True)
    db = forgiving(sqlite3.connect(Path(state) / "interpretations.sqlite3", timeout=30))
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS interpretations (seq INTEGER PRIMARY KEY, operation_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL)")
    return db


def record(state, *, operation_id, run_id, evidence_sha256, conclusion, rationale, revisit, depends_on=None, replacement=None):
    from . import revisions
    profiles.operation(operation_id)
    for name, value in (("run_id", run_id), ("evidence_sha256", evidence_sha256),
                        ("rationale", rationale), ("revisit", revisit)):
        if not isinstance(value, str) or not value.strip():
            raise coded("request_invalid", f"Supply nonblank {name}.")
    if conclusion not in _CONCLUSIONS:
        raise coded("request_invalid", "Unknown research conclusion.")
    payload = {"operation_id": operation_id, "run_id": run_id, "evidence_sha256": evidence_sha256,
               "conclusion": conclusion, "rationale": rationale, "revisit": revisit}
    if depends_on is not None:
        payload["depends_on"] = depends_on
    if replacement is not None:
        payload["replacement"] = replacement
    if clean(payload) != payload:
        raise coded("secret_given", "Interpretations cannot contain configured secrets.")
    db = _db(state)
    try:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT payload FROM interpretations WHERE operation_id=?", (operation_id,)).fetchone()
        if prior:
            existing = _formed(prior[0])[0]
            if existing is None:
                raise coded("record_unreadable", "The entry that this operation_id was used for cannot be read. Record the conclusion again with a new operation_id.")
            if any(existing.get(k) != payload.get(k) for k in (*payload, "replacement", "depends_on")):
                raise coded("operation_id_used", "Operation ID already used for a different interpretation.")
            db.commit()
            returned = standing.marked(state, gate.stored(attempts.shown(state, existing)))
            change = revisions.support(state, run_id, saved=existing["conclusion"])
            if change and existing["conclusion"] in revisions.POSITIVE:
                returned = {**returned, "when_saved": {"conclusion": existing["conclusion"]}}
                revisions.apply(returned, change)
            if existing["conclusion"] == "validated":
                current = outcomes.findings(state, run_id=run_id)
                found = current[0] if len(current) == 1 else {}
                check = (change or {}).get("history_check") or found.get("history_check") or exposure.history_check(None, "unknown")
                returned = {**returned, "history_check": check}
                if returned.get("conclusion") == "validated" and (check["status"] != "verified" or
                        found.get("evidence_status") != "verified" or found.get("evidence_sha256") != evidence_sha256):
                    returned["when_saved"] = {"conclusion": "validated"}
                    revisions.apply(returned, {"status": "suspended", "reason": "The original validation cannot be verified against the current records.",
                                               "next_step": revisions.STOP})
            return returned
        standing.require(state, run_id)
        monitoring.require_build(state)
        matches = outcomes.findings(state, run_id=run_id)
        if len(matches) != 1 or matches[0].get("evidence_status") != "verified" or matches[0].get("evidence_sha256") != evidence_sha256:
            raise coded("evidence_not_verified", "Interpretation requires the exact verified source evidence.")
        if matches[0].get("conclusion") == "blocked":
            raise coded("study_failed", "A failed calculation cannot support a research interpretation.")
        revisions.require(state, payload)
        check = None
        if conclusion == "validated":
            from .validation import qualify, require_confirmed, require_new, require_scope
            require_scope(state, run_id)
            qualify(state, run_id, evidence_sha256)
            require_new(state, run_id)
            check = matches[0].get("history_check")
            if check and check["status"] != "verified":
                raise coded("uncertain_history", "Reconcile the shared history before recording a validated conclusion.")
            blind.require_promotable(blind.annotate(state, matches)[0], recording=True)
            payload["attempts"] = attempts.require_counted(state, run_id)
            payload["grade"] = require_confirmed(state, run_id)
            if check:
                # Record the scope of the decision. Current support is always calculated on read.
                payload["history_check"] = {"scope": check["scope"], "anchor_required": check["anchor_supplied"]}
                payload["saved_scope_sha256"] = revisions.scope_receipt(payload)
        elif conclusion == "promising":
            from .validation import require_promising
            require_promising(state, run_id)
        if said := matches[0].get("shows"):
            payload["shows"] = said  # What a ranking leaves open stays with the conclusion, whatever its rationale says.
        standing.require(state, run_id)  # Again, because the checks above take time.
        payload["recorded_at"] = now()
        db.execute("INSERT INTO interpretations(operation_id,payload) VALUES (?,?)", (operation_id, encode(payload)))
        db.commit()
        return attempts.shown(state, {**payload, "history_check": check} if check else payload)
    finally:
        db.close()


def _formed(raw):
    """(entry, None) for an entry as it was written, otherwise (None, the run it names, if that can still be told)."""
    try:
        item = json.loads(raw)  # Not store.loads: with half a character it can still name its run.
        whole = not re.search("[\ud800-\udfff]", json.dumps(item, ensure_ascii=False))  # Half a character cannot be sent.
    except MALFORMED:
        return None, None
    run_id = item.get("run_id") if isinstance(item, dict) else None
    count = item.get("attempts") if isinstance(item, dict) else None
    right = whole and isinstance(item, dict) and all(isinstance(item.get(name), str) and item[name].strip() for name in ("run_id", "evidence_sha256", "rationale", "revisit"))
    right = right and isinstance(item.get("conclusion"), str) and item["conclusion"] in _CONCLUSIONS and (count is None or attempts.kept(count))
    right = right and ("grade" not in item or _graded(item))
    if right and ("depends_on" in item or "replacement" in item):
        from . import revisions
        right = revisions.shape(item)
    return (item, None) if right else (None, run_id if isinstance(run_id, str) and gate._ID.fullmatch(run_id) else None)


def _graded(item):
    """Whether a stored grade has the form it was written with. An entry from before grades has none."""
    found = item["grade"]
    return item["conclusion"] == "validated" and isinstance(found, dict) and found.get("grade") == "confirmed" and isinstance(found.get("statement"), str) and (
        "tries" not in found or type(found["tries"]) is int and found["tries"] > 0)


def _stored(state):
    """({run ID: [(number, entry)]}, {run ID, or None if it cannot be told: [numbers of entries that cannot be read]})."""
    path, history, damaged, before = Path(state) / "interpretations.sqlite3", {}, {}, 0
    if path.is_file():
        gate.entered()
        db = forgiving(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))
        try:
            for seq, raw in db.execute("SELECT seq, payload FROM interpretations ORDER BY seq"):
                if seq != before + 1:  # Entries are numbered without a gap and never deleted. The loss of the newest one leaves no trace here.
                    damaged.setdefault(None, []).append(seq - 1)
                before = seq
                item, named = _formed(raw)
                if item is None:
                    damaged.setdefault(named, []).append(seq)
                else:
                    history.setdefault(item["run_id"], []).append((seq, item))
        finally:
            db.close()
    return history, damaged


def unreadable(damaged):
    """What an answer says about entries that cannot be read."""
    named = [{"record": f"conclusion {seq}", "run_id": run_id, "what": "This recorded conclusion cannot be read, so it counts for nothing. "
              + ("No earlier conclusion of this study is used instead." if run_id else
                 "The study it was about cannot be told, so no conclusion recorded before it is used for any study.") + " Record the conclusions concerned again."}
             for run_id, numbers in damaged.items() for seq in numbers]
    return sorted(gate.readable(named, lambda item: [item["run_id"]] if item["run_id"] else []), key=lambda item: int(item["record"].split()[1]))


def _damaged_runs(state):
    if not (Path(state) / "journal.sqlite3").is_file():
        return []
    conn = Journal.reader(state).db
    try:
        return gate.readable(damaged_runs(conn), lambda item: [item["run_id"]] if item["run_id"] else [])
    finally:
        conn.close()


def resolved_findings(state, *, profile_id=None, run_id=None, stored=None):
    """Yield each finding and the exact interpretation that still applies, if any."""
    from . import revisions
    found = blind.annotate(state, outcomes.findings(state, profile_id=profile_id, run_id=run_id))
    history, damaged = stored or _stored(state)
    for finding in found:
        finding["interpretation_history"] = [item for _, item in history.get(finding.get("run_id"), [])]
    for finding in attempts.annotate(state, found):
        entries = history.get(finding.get("run_id"), [])
        applicable = [x for x in entries if x[1]["evidence_sha256"] == finding.get("evidence_sha256")]
        applied = None
        lost = max((*damaged.get(finding.get("run_id"), ()), *(damaged.get(None, ()) if applicable else ())), default=0)
        if lost and (not applicable or applicable[-1][0] < lost):
            # What cannot be read may have ended the conclusion before it.
            finding["conclusion_note"] = f"The recorded conclusion {lost} cannot be read, so no recorded conclusion is used for this study. Record it again."
            applicable = []
        if finding.get("evidence_status") == "verified" and finding.get("conclusion") != "blocked" and applicable:
            latest, valid = applicable[-1][1], True
            if latest["conclusion"] == "validated":
                from .validation import qualify, require_confirmed, require_older
                try:
                    if "history_check" in finding and finding["history_check"]["status"] != "verified":
                        raise coded("uncertain_history", finding["history_check"]["statement"])
                    qualify(state, finding["run_id"], finding["evidence_sha256"])
                    if "grade" in latest:  # One without a grade was recorded before grades existed. It stays under the rules it was made under.
                        require_confirmed(state, finding["run_id"], again=True, tries=latest["grade"].get("tries"))
                    else:
                        require_older(state, finding["run_id"])
                    blind.require_promotable(finding, recording=False)
                    if finding.get("attempts_note") == attempts.CLOSED:
                        raise coded("not_allowed_to_count", attempts.CLOSED)
                    if finding.get("attempts_unreadable"):
                        raise coded("record_unreadable", attempts.UNREADABLE)
                    if finding.get("attempts_lost"):
                        raise coded("attempts_unknown", "Attempts that were on record when this was validated are gone.")
                except ValueError:
                    valid = False
                    finding["validation_status"] = "unverifiable"
            if valid:
                finding.update(conclusion=latest["conclusion"], rationale=latest["rationale"], revisit=latest["revisit"])
                if "grade" in latest:
                    finding["grade"] = latest["grade"]
                    if (latest["grade"]["grade"] == "confirmed" and exposure.HISTORY_SCOPE not in latest["grade"]["statement"]):
                        finding["grade"] = {**latest["grade"], "statement": latest["grade"]["statement"] + " " + exposure.HISTORY_SCOPE}
                applied = latest
        if applied is None and finding.get("conclusion") == "inconclusive":
            # The word stands in every finding from the start. Read alone it looks like somebody's judgment.
            finding.setdefault("conclusion_note", ("No recorded conclusion is in force for this study." if entries else
                                                   "No conclusion that can be read is recorded for this study. One that cannot be read may be about it." if damaged.get(None) else
                                                   "Nobody has recorded a conclusion for this study.")
                               + " The word inconclusive only stands for that.")
        required = bool(finding.get("has_prerequisites")) and finding.get("evidence_status") == "verified"
        if "standing" not in finding and (required or revisions.linked(entries) or applicable and applicable[-1][1]["conclusion"] in revisions.POSITIVE):
            change = revisions.support(state, finding["run_id"], stored=(history, damaged), required=required)
            if change:
                revisions.apply(finding, change)
                if change["status"] == "suspended" and finding.get("conclusion") == "inconclusive":
                    applied = None
                elif applied and applied.get("conclusion") in revisions.POSITIVE:
                    applied = {**applied, "rationale": change["reason"], "revisit": change["next_step"]}
        if finding.get("evidence_status") != "verified":
            # A past rationale or grade can quote the result. Keep the history
            # of decisions without presenting those amounts as current evidence.
            decisions = []
            for entry in finding["interpretation_history"]:
                # The original scope is part of the decision, even when its
                # present standing is uncertain. It never carries a current grade.
                saved = entry.get("history_check")
                decision = {key: entry[key] for key in ("operation_id", "run_id", "evidence_sha256", "recorded_at", "conclusion") if key in entry}
                if (isinstance(saved, dict) and saved.get("scope") in ("selected_register", "journal", "unknown")
                        and type(saved.get("anchor_required")) is bool):
                    decision["history_check"] = {key: saved[key] for key in ("scope", "anchor_required")}
                decisions.append(decision)
            finding["interpretation_history"] = decisions
        yield finding, applied


def recall(state, *, profile_id=None, run_id=None, query=None, include_paused=True):
    """Read findings and their sourced interpretations without changing research state."""
    with warm.scope():
        return _recall(state, profile_id, run_id, query, include_paused)


_FOR, _AGAINST = {"promising", "validated"}, {"unsupported"}


def _opposed(resolved):
    """Name the studies of one revision whose conclusions, both in force, say the opposite. The graph draws the same pairs."""
    groups = {}
    for finding, applied in resolved:
        if applied and "standing" not in finding and finding.get("profile_id"):
            groups.setdefault((finding["profile_id"], finding.get("revision")), []).append(finding)
    for group in groups.values():
        for finding in group:
            other = _AGAINST if finding["conclusion"] in _FOR else _FOR if finding["conclusion"] in _AGAINST else ()
            if against := [one["run_id"] for one in group if one["conclusion"] in other]:
                finding["opposed_by_run_ids"] = against


def _recall(state, profile_id, run_id, query, include_paused):
    from daily import agenda, feasibility, memory
    stored = _stored(state)
    resolved = list(resolved_findings(state, profile_id=profile_id, run_id=run_id, stored=stored))
    _opposed(resolved)
    found = [finding for finding, _ in resolved]
    # The server leaves paused ideas out of a free-text query alone, as search does.
    paused = set() if include_paused else memory.paused_profile_ids(state)
    left_out = {f.get("profile_id") for f in found} & paused
    found = [f for f in found if f.get("profile_id") not in paused]
    for finding in found:
        if "standing" in finding:
            finding["next_step"] = "Do not rely on this result. Read its standing for the cause and for what lifts it."
        elif finding["evidence_status"] == "unindexed":
            finding["next_step"] = "Backfill this journal with jarvis_rebuild_memory, then check the source again."
        elif finding["evidence_status"] == "unavailable":
            finding["next_step"] = ("Do not rely on this study until its original method can run again. Restore the journal or the "
                                    "original Jarvis version from a backup. A new run needs a new approval of the installed method.")
        elif finding["evidence_status"] != "verified":
            finding["next_step"] = "Recover the missing or changed source before relying on this study."
        elif finding["conclusion"] == "blocked":
            finding["next_step"] = "Inspect the recorded error and correct the failed input or calculation before retrying."
        else:
            finding["next_step"] = finding.get("revisit") or "Specify what evidence would change the conclusion."
    # A running study starts with only an order parent; resolve that saved order
    # once for all profiles, rather than inferring research from approval state.
    running = agenda.running_identities(Path(state) / "journal.sqlite3")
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
            if "shows" in latest:
                status["latest_outcome"]["shows"] = latest["shows"]
            if "history_check" in latest:
                status["latest_outcome"]["history_check"] = latest["history_check"]
            if "conclusion_note" in latest:
                status["latest_outcome"]["conclusion_note"] = latest["conclusion_note"]
            if "support" in latest:
                status["latest_outcome"]["support"] = latest["support"]
                status["next_step"] = latest["support"]["next_step"]
            if "attempts_note" in latest:
                status["attempts_note"] = status["latest_outcome"]["attempts_note"] = latest["attempts_note"]
            if "standing" in latest:
                status["standing"] = status["latest_outcome"]["standing"] = latest["standing"]
        identity = (item.get("profile_id"), item.get("revision"), item.get("profile_sha256"))
        if identity in running:
            status["research_status"] = "investigating"
        elif related:
            status["research_status"] = related[0].get("conclusion", "inconclusive")
        elif status.get("method_status") in ("missing", "incompatible", "changed"):
            status["research_status"] = "blocked"
            status["next_step"] = "Resolve the method blocker, verify the implementation and review the exact revision."
        else:
            status["research_status"] = gate.limited("untested", gate.NO_STUDY)
        statuses.append(status)
    statuses = standing.ideas(state, statuses)
    if query:
        needle = query.casefold().strip()
        if needle:
            # Not in the words of Jarvis: "no profit was tested" is no study of profit.
            found = [f for f in found if needle in unsaid(encode(f), lambda said: encode(said)[1:-1]).casefold()]
            ids = {f.get("profile_id") for f in found}
            statuses = [p for p in statuses if p.get("profile_id") in ids or needle in encode({**p, "latest_outcome": None}).casefold()]
    result = {"findings": found, "profiles": statuses}
    if paused:
        result["paused_left_out"] = len(left_out)
    named = {item["profile_id"] for item in (*found, *statuses) if isinstance(item.get("profile_id"), str)}
    unsure = [] if include_paused else [{"record": "note about priority", "run_id": None, "what": f"It cannot be read, so the idea {idea} may be paused. Ask the researcher and save the priority again."}
                                        for idea in sorted(memory.unsure_ideas(state, named))]
    if damaged := [*unreadable(stored[1]), *_damaged_runs(state), *unsure]:
        result["unreadable"] = damaged
    if (profile_id or run_id) and not found and not statuses:
        # The same words whether it exists elsewhere, is hidden or never was.
        result["note"] = ("Nothing is recorded under this " + (f"run_id. If {run_id} is the ID of an idea, pass it as profile_id." if run_id else
                          f"profile_id. If {profile_id} is the ID of a study, pass it as run_id.") + " This does not mean that nothing is known about the subject.")
    return result

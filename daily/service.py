"""Build local briefings and resolve follow-ups without running research."""
from pathlib import Path
import sqlite3

from kit import attempts, gate, profiles, interpretations, outcomes, standing
from kit.store import MALFORMED, Unreadable
from . import agenda, feasibility, memory


def _settle(state):
    """Finish what a stopped process left half forgotten, before anything is read or copied."""
    if not gate.configured():
        from graph import personal
        personal.settle(state)


def _hidden(state):
    reason = memory.private(state)
    return {"personal_memory": reason} if reason else {}


def preferences(state):
    """The person's current notes. In temporary mode, or while a forgetting is unfinished, only the priorities of ideas, and it says so."""
    _settle(state)
    return {"preferences": memory.notes(state), **_hidden(state)}


def remember(state: Path, *, operation_id, kind, key, value, profile_id=None):
    _settle(state)
    if profile_id is not None:
        profiles.get_profile(state, profile_id)
    return memory.remember(state, operation_id=operation_id, kind=kind, key=key,
                           value=value, profile_id=profile_id)


def _priorities(notes):
    return {n["profile_id"]: n["value"] for n in notes if n["kind"] == "priority" and "unreadable" not in n}


def _rank(item):
    # Explicit priorities outrank workflow suggestions. Preserve source order on ties.
    priority = {"high": 0, "normal": 1, "low": 2}
    attention = {"review_conflict": 0, "changes_requested": 1, "pending": 2}
    return priority[item["priority"]], attention.get(item["status"], 3)


_IDENTITY = ("profile_id", "revision", "profile_sha256", "topic_id", "question", "status", "priority")


def _shown(items):
    """A saved briefing may describe results this request may not use now. Such an item keeps its place and its idea only."""
    if gate.current() is None:
        return items
    items = [item for item in items if gate.idea_open(item["profile_id"])]
    kept = {id(item) for item in gate.readable(items, gate.mentioned)}
    return [item if id(item) in kept else {key: item[key] for key in _IDENTITY if key in item} for item in items]


def _today(state, item, unread):
    """An item of a saved briefing without a "verified" that is outdated: recall may refuse now what it accepted then."""
    then = item.get("latest_outcome")
    if not isinstance(then, dict) or then.get("evidence_status") != "verified":
        return item
    validated = then.get("conclusion") == "validated"
    try:
        if not unread and validated:
            # A calculation may still verify after its interpretation has lost support.
            found = next((f for f, _ in interpretations.resolved_findings(state, run_id=then.get("run_id"))), {})
        else:
            found = {} if unread else next(iter(outcomes.findings(state, run_id=then.get("run_id"))), {})
    except (sqlite3.Error, OSError):
        unread.append(True)  # The next items do not wait for it again.
    if unread:
        found = {"evidence_status": "missing",
                 "evidence_reason": "The journal cannot be read now, so nothing shows whether this result still stands."}
    if "history_check" in then or "history_check" in found:
        then = {k: v for k, v in then.items() if k != "history_check"}
        if "history_check" in found:
            then["history_check"] = found["history_check"]
        item = {**item, "latest_outcome": then}
    if not unread and then.get("conclusion") in {"validated", "promising"} and "standing" not in found:
        from kit import revisions
        change = revisions.support(state, then["run_id"], saved=then["conclusion"])
        if change:
            latest = {**then, "support": change, "conclusion_note": change["reason"],
                      "when_saved": {name: then.get(name) for name in ("evidence_status", "conclusion")}}
            if change["status"] == "suspended":
                latest.update(conclusion="inconclusive", revisit=None, evidence_status=found.get("evidence_status", "unverifiable"))
            else:
                latest["revisit"] = change["next_step"]
            return {**{key: val for key, val in item.items() if key != "attempts_note"},
                    "research_status": latest["conclusion"], "next_step": change["next_step"], "latest_outcome": latest}
    current = not validated or (found.get("conclusion") == "validated" and found.get("evidence_sha256") == then.get("evidence_sha256"))
    if (found.get("evidence_status") == "verified" and current) or "standing" in found:  # A withdrawal is told by ``standing.marked``.
        return item
    said = found.get("shows") or found.get("evidence_reason")
    return {**{key: value for key, value in item.items() if key != "attempts_note"}, "research_status": "inconclusive",
            "next_step": "Do not rely on this result. Read it with jarvis_recall for what stands against it now.",
            "latest_outcome": {"run_id": then.get("run_id"), "evidence_sha256": then.get("evidence_sha256"), "evidence_status": found.get("evidence_status", "missing"), "conclusion": "inconclusive",
                               **({"attempts_note": attempts.CLOSED} if found.get("attempts_note") == attempts.CLOSED else {}),
                               **({"history_check": found["history_check"]} if "history_check" in found else {}),
                               "revisit": None, **({"shows": said} if said else {}), "when_saved": {name: then.get(name) for name in ("evidence_status", "conclusion")}}}


def _briefing(state, briefing, as_saved=False):
    """A saved briefing as this request may see it. Whoever saved it may have been allowed more."""
    if briefing is not None and memory.private(state):
        briefing = {**briefing, "notes": memory.shown(state, briefing["notes"]), **_hidden(state)}
    if briefing is None:
        return briefing
    if gate.current() is not None:
        briefing = attempts.shown(state, briefing)
        briefing = {**briefing, "items": _shown(briefing["items"]), "notes": _notes(briefing["notes"])}
    unread = []
    return briefing if as_saved else {**briefing, "items": [_today(state, item, unread) for item in briefing["items"]]}


def _notes(notes):
    return [note for note in notes if gate.idea_open(note["profile_id"])]


def _profile(state, item):
    if item["revision"] is None:
        raise ValueError("The briefing could not verify this profile. Recover it before investigating.")
    profile = profiles.get_profile(state, item["profile_id"], item["revision"])
    if profile["profile_sha256"] != item["profile_sha256"]:
        raise ValueError("The recorded profile no longer matches the presented revision.")
    return profile


def _with_readiness(item, priority, assessment):
    """Keep recorded workflow state separate from what can be done now."""
    status = item["status"]
    method = assessment["method_status"]
    step = item["next_step"]
    if status not in ("review_conflict", "changes_requested", "draft"):
        if method == "incompatible":
            step = "Check the requested measure and benchmark against the installed method before proceeding."
        elif method == "missing":
            step = "Resolve the missing calculation and verify a matching method before planning a study."
        elif method == "changed":
            step = "Compare the changed method with the saved version before proposing a new revision."
        elif not assessment["reviewable"] and status == "saved":
            step = "Resolve the open research choices before framing a brief."
    if priority == "paused":
        step = "This idea is paused. Leave it off the active agenda unless the researcher resumes it."
    fields = ("reviewable", "method_ready", "method_status", "blockers", "unresolved")
    return {**item, "priority": priority, "next_step": step,
            **{key: assessment[key] for key in fields}}


def _settled(item):
    """Without the note on a missing conclusion and the words on what a study shows, which briefings of an earlier version do not have."""
    outcome = item.get("latest_outcome")
    return {**item, "latest_outcome": {key: value for key, value in outcome.items() if key not in ("conclusion_note", "shows")}} if isinstance(outcome, dict) else item


def _changes(previous, snapshot):
    """Compare content, not timestamps, retry counters or incidental list order."""
    before = {item["profile_id"]: item for item in previous["items"]}
    changes = []
    for item in snapshot["items"]:
        pid = item["profile_id"]
        old = before.pop(pid, None)
        if old is None:
            changes.append({"profile_id": pid, "kind": "added"})
        elif _settled(old) != _settled(item):
            # Current values are in items; keep the prior evidence for comparison.
            changed = {k: old.get(k) for k in sorted(old.keys() | item.keys())
                       if old.get(k) != item.get(k)}
            changes.append({"profile_id": pid, "kind": "updated", "before": changed})
    for pid in before:
        changes.append({"profile_id": pid, "kind": "no_longer_listed"})

    def identity(note):
        return note["profile_id"], note["kind"], note["key"]

    prior = {identity(n): n["value"] for n in previous["notes"]}
    for note in snapshot["notes"]:
        if prior.get(identity(note)) != note["value"]:
            changes.append({"kind": "memory", "seq": note["seq"], "profile_id": note["profile_id"],
                            "before": prior.get(identity(note))})
    return changes


def daily(state: Path, *, operation_id):
    """A retry must not re-rank the ideas or advance the comparison point."""
    _settle(state)

    built = []

    def build_items(notes):
        built.append(True)
        priorities = _priorities(notes)
        items = []
        for item in interpretations.recall(state)["profiles"]:
            priority = priorities.get(item["profile_id"], "normal")
            if priority == "paused":
                continue
            if item["status"] == "unreadable":
                items.append({**item, "priority": priority})
                continue
            _profile(state, item)
            view = _with_readiness(item, priority, item)
            view.pop("standing", None)  # A saved briefing gets the standing of the day it is read.
            items.append(view)
        return sorted(items, key=_rank)

    from . import reflection

    def latest_change():
        try:
            return reflection.latest_change(state)
        except (Unreadable, *MALFORMED):
            return {"unreadable": "The latest research review cannot be read, so its changes are not shown. Restore the state folder from a backup."}

    snapshot = memory.publish(state, operation_id=operation_id, build_items=build_items, context=latest_change)
    snapshot = _briefing(state, snapshot, as_saved=bool(built))
    snapshot = {**snapshot, "items": standing.marked(state, snapshot["items"])}
    if "reflection" in snapshot and not gate.readable([snapshot["reflection"]], gate.mentioned):
        snapshot.pop("reflection")
    previous_id = snapshot["previous_id"]
    try:
        previous = _briefing(state, memory.briefing(state, previous_id), as_saved=True) if previous_id else None  # What changed since is told against what it said.
        changes = _changes({**previous, "items": standing.marked(state, previous["items"])}, snapshot) if previous else []
    except (Unreadable, *MALFORMED):
        changes = []
        snapshot["unreadable"] = [*snapshot.get("unreadable", ()), {"record": f"briefing {previous_id}", "what": "The briefing before this one cannot be read, so no changes since then are shown."}]
    if "reflection" in snapshot:
        changes.append({"kind": "reflection", "summary": snapshot["reflection"]})
    return {**snapshot, "changes": changes}


def investigate(state: Path, *, position, briefing_id=None):
    try:
        return _investigate(state, position=position, briefing_id=briefing_id)
    except sqlite3.DatabaseError:
        raise Unreadable("The journal cannot be read, so the current evidence cannot be checked. "
                         "Reconnect the intact records before relying on the earlier briefing.") from None


def _investigate(state: Path, *, position, briefing_id=None):
    snapshot = _briefing(state, memory.briefing(state, briefing_id))
    if snapshot is None:
        raise ValueError("No matching briefing. Use the displayed briefing ID or request a morning briefing.")
    if type(position) is not int or not 1 <= position <= len(snapshot["items"]):
        raise ValueError("Choose a numbered idea from the displayed briefing.")
    presented = snapshot["items"][position - 1]
    pid = presented["profile_id"]
    _profile(state, presented)

    research = interpretations.recall(state, profile_id=pid)["profiles"]
    current = next((item for item in research if item["profile_id"] == pid), None)
    if current is None:
        raise ValueError("The presented profile is unavailable. Do not substitute another idea.")
    profile = _profile(state, current)
    assessment = feasibility.assess(state, profile)
    notes = [n for n in memory.notes(state) if n["profile_id"] in (None, pid)]
    view = _with_readiness(current, _priorities(notes).get(pid, "normal"), assessment)
    if view.get("evidence") and view["evidence"] == presented.get("evidence"):
        view = {**{key: value for key, value in view.items() if key != "evidence"}, "left_out": {"evidence": "the same as in presented"}}
    which = {} if briefing_id is not None else {"briefing_note": f"No briefing_id was given, so this is number {position} of the newest briefing, saved at {snapshot['created']}. "
                                                                 "Another chat may have asked for it. If the person means an earlier one, pass its briefing_id."}
    return {
        "briefing_id": snapshot["briefing_id"], "position": position, "presented": standing.marked(state, presented),
        "current": view,
        "profile_changed": profile["profile_sha256"] != presented["profile_sha256"],
        "notes": notes, "feasibility": assessment, **which, **_hidden(state),
    }

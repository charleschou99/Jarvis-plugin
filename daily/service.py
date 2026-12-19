"""Build local briefings and resolve follow-ups without running research."""
from pathlib import Path

from kit import profiles, interpretations
from . import agenda, feasibility, memory


def remember(state: Path, *, operation_id, kind, key, value, profile_id=None):
    if profile_id is not None:
        profiles.get_profile(state, profile_id)
    return memory.remember(state, operation_id=operation_id, kind=kind, key=key,
                           value=value, profile_id=profile_id)


def _priorities(notes):
    return {n["profile_id"]: n["value"] for n in notes if n["kind"] == "priority"}


def _rank(item):
    # Explicit priorities outrank workflow suggestions. Preserve source order on ties.
    priority = {"high": 0, "normal": 1, "low": 2}
    attention = {"review_conflict": 0, "changes_requested": 1, "pending": 2}
    return priority[item["priority"]], attention.get(item["status"], 3)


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


def _changes(previous, snapshot):
    """Compare content, not timestamps, retry counters or incidental list order."""
    before = {item["profile_id"]: item for item in previous["items"]}
    changes = []
    for item in snapshot["items"]:
        pid = item["profile_id"]
        old = before.pop(pid, None)
        if old is None:
            changes.append({"profile_id": pid, "kind": "added"})
        elif old != item:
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
    def build_items(notes):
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
            items.append(view)
        return sorted(items, key=_rank)

    from . import reflection
    snapshot = memory.publish(state, operation_id=operation_id, build_items=build_items,
                              context=lambda: reflection.latest_change(state))
    previous_id = snapshot["previous_id"]
    previous = memory.briefing(state, previous_id) if previous_id else None
    changes = _changes(previous, snapshot) if previous else []
    if "reflection" in snapshot:
        changes.append({"kind": "reflection", "summary": snapshot["reflection"]})
    return {**snapshot, "changes": changes}


def investigate(state: Path, *, position, briefing_id=None):
    snapshot = memory.briefing(state, briefing_id)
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
    return {
        "briefing_id": snapshot["briefing_id"], "position": position, "presented": presented,
        "current": view,
        "profile_changed": profile["profile_sha256"] != presented["profile_sha256"],
        "notes": notes, "feasibility": assessment,
    }

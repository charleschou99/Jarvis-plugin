"""Reduce a day's explicit inputs to one local update and a resumable agenda."""

import re

from kit import methods, profiles, specification
from kit.store import digest

from .briefing import render
from .research import analyze


def _text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonempty text.")
    return value


def _names(values):
    if not isinstance(values, list):
        raise TypeError("Expected a list of names.")
    return list(dict.fromkeys(_text(item) for item in values))


def _brief(event, old):
    output = event.get("output")
    body = output.get("brief") if isinstance(output, dict) else None
    if not isinstance(body, dict) or digest(body) != output.get("brief_sha256"):
        raise ValueError("Framing output does not match the brief hash.")
    for key in ("profile_id", "profile_sha256", "revision"):
        if body.get(key) != output.get(key):
            raise ValueError("Brief and profile identity disagree.")
    profile = profiles.identifier(body.get("profile_id"))
    revision = body.get("revision")
    if (
        type(revision) is not int
        or revision < 1
        or not re.fullmatch("[0-9a-f]{64}", _text(body.get("profile_sha256")))
    ):
        raise ValueError("Invalid profile revision or fingerprint.")
    if old and (
        old["profile_id"] != profile
        or revision < old["revision"]
        or (revision == old["revision"] and old["brief_sha256"] != output["brief_sha256"])
    ):
        raise ValueError("A different or older brief cannot replace this project revision.")
    readiness = "clarify" if body.get("open_questions") else "review"
    execution = output.get("execution_readiness")
    if output.get("readiness") != readiness or execution not in (
        "ready",
        profiles.NEEDS_IMPLEMENTATION,
        profiles.IMPLEMENTATION_CHANGED,
    ) and not str(execution).startswith((specification.CONFLICT, methods.NOT_LOADED)):
        raise ValueError("Unknown or inconsistent framing status.")
    if execution == "ready":
        method = body.get("analysis_method")
        installed = profiles.implementation(method)
        if not installed or installed["implementation_sha256"] != method.get("implementation_sha256"):
            raise ValueError("Framed method does not match the installed implementation.")
    return {
        "draft_id": _text(event.get("draft_id")),
        "profile_id": profile,
        "profile_sha256": body["profile_sha256"],
        "revision": revision,
        "brief_sha256": output["brief_sha256"],
        "question": _text(body.get("question")),
        "execution_readiness": execution,
        "readiness": readiness,
        "implementation_requirements": _names(body.get("implementation_requirements")),
    }


def _update(event, old):
    kind = event["kind"]
    if kind == "note" and old:
        if set(event) != {"kind", "project", "text"}:
            raise ValueError("A note may contain only text.")
        return {**old, "note": _text(event["text"])}, "acknowledge"
    if old and old["kind"] != kind:
        raise ValueError("Use a new project label for a different kind of research.")
    item = {"kind": kind, "note": old.get("note")}
    if kind == "brief" and set(event) == {"kind", "project", "draft_id", "output"}:
        item.update(_brief(event, old))
        ready = item["readiness"] == "review" and item["execution_readiness"] == "ready"
        return item, "review" if ready else "blocked"
    if kind == "question" and set(event) == {"kind", "project", "question", "required_inputs", "available_inputs"}:
        required = _names(event["required_inputs"])
        available = set(_names(event["available_inputs"]))
        missing = [name for name in required if name not in available]
        item.update(question=_text(event["question"]), missing_inputs=missing)
        return item, "blocked" if missing else "acknowledge"
    if kind == "panel":
        item["analysis"] = analyze(event, old.get("analysis"))
        return item, "analysis"
    raise ValueError("Unknown event, unexpected fields or note without a project.")


def decide(previous, day):
    """Only changed projects compete for attention. Never mutate an older receipt."""
    if not isinstance(day, dict) or set(day) != {"date", "events"} or not isinstance(day["events"], list):
        raise ValueError("Provide a date and an array of events.")
    original = previous["projects"] if previous else {}
    projects = original.copy()
    focus = previous["focus"] if previous else None
    updates = {}
    priority = ("quiet", "recall", "acknowledge", "review", "analysis", "blocked")
    for event in day["events"]:
        if not isinstance(event, dict) or "kind" not in event:
            raise ValueError("Each event needs a kind and a project.")
        label = profiles.identifier(event.get("project"))
        if event["kind"] == "focus":
            if set(event) != {"kind", "project"} or label not in projects:
                raise ValueError("Focus must name an existing project.")
            focus = label
            continue
        old = projects.get(label, {})
        if event["kind"] == "panel" and _text(event.get("training_through")) > day["date"]:
            raise ValueError("Training cannot extend beyond the day being assessed.")
        project, action = _update(event, old)
        if project != old:
            projects[label] = project
            if event["kind"] == "note":
                updates.setdefault(label, action)
            else:
                updates[label] = action
        focus = focus or label
    if previous and focus != previous["focus"]:
        updates.setdefault(focus, "recall")
    label = max(updates, key=lambda k: (k == focus, priority.index(updates[k])), default=focus)
    action = updates.get(label, "quiet")
    return {
        "date": day["date"],
        "focus": focus,
        "projects": projects,
        "action": action,
        "message": render(action, label, projects.get(label), original.get(label)),
        "interventions": [],
    }

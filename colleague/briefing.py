"""Render a local update from verified fields, never from instructions in a note."""

from decimal import Decimal

from kit.profiles import IMPLEMENTATION_CHANGED
from kit.specification import CONFLICT


def render(action, label, project, previous=None):
    if not action or action == "quiet":
        return ""
    note = project.get("note")
    if action == "acknowledge" and note and previous and previous["note"] != note:
        return f"{label}: Saved as a note: {note}"
    if project["kind"] == "panel":
        body = _panel(project["analysis"], action == "recall")
    elif project["kind"] == "question":
        missing = project["missing_inputs"]
        body = project["question"]
        if missing:
            body += f" I can't answer yet. Missing inputs: {', '.join(missing)}."
        else:
            body += " The listed inputs are available. No calculation has been run."
    else:
        body = _brief(project)
    return f"{label}: {body}" + (f" Your note: {note}" if note else "")


def _brief(project):
    status = project["execution_readiness"]
    if status == IMPLEMENTATION_CHANGED:
        return (
            "The installed method no longer matches this draft. Rebind and review a new revision before execution."
        )
    if status.startswith(CONFLICT):
        return f"A work order would fail. {status}"
    if status != "ready":
        required = " ".join(project.get("implementation_requirements", []))
        return (
            f"A matching method is missing, so a work order would fail. {required} "
            "Next: verify the method and bind it to a new draft before review."
        )
    if project["readiness"] != "review":
        return "The brief is missing decisions. Resolve the open questions before review."
    return "The brief is ready for review. That does not authorize execution."


def _panel(info, recall):
    mean, cost = Decimal(info["mean"]), Decimal(info["cost"])
    previous = info["previous_mean"]
    if mean == cost:
        result = f"The mean equals the cost of {cost} IV points. A tie fails the test."
    else:
        relation = "above" if mean > cost else "below"
        result = f"The mean is {mean} IV points, {relation} the {cost} round-trip cost."
    parts = [result]
    if previous is not None:
        if not recall and (Decimal(previous) > cost) != (mean > cost):
            parts.insert(0, f"I'd reverse the earlier conclusion (mean {previous}).")
        else:
            parts.append(f"Previous mean: {previous}.")
        parts.extend(_changes(info))
    low, high = info["leave_one_out_min"], info["leave_one_out_max"]
    if Decimal(low) <= cost < Decimal(high):
        parts.append(f"Omitting one event at a time gives {low} to {high}, so the conclusion is fragile.")
    parts.append(f"[{info['source']}, synthetic training through {info['training_through']}]")
    return " ".join(parts)


def _changes(info):
    for event in info["changed_events"]:
        prior = info["previous_values"].get(event)
        if not prior or event not in info["controls"]:
            yield f"{'Removed' if prior else 'Added'} event: {event}."
            continue
        before, after = prior["control"], info["controls"][event]
        old_change = Decimal(prior["excess"]) + Decimal(before)
        new_change = Decimal(info["by_event"][event]) + Decimal(after)
        if before != after:
            yield f"The matched control for {event} moved from {before} to {after} IV points."
        if old_change == new_change:
            yield "The event's own change stayed the same."
        else:
            yield f"The change for {event} moved from {old_change} to {new_change} IV points."

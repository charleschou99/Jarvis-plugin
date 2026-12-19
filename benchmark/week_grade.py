"""Independent mechanical checks for the fixed ten-day scenario, not a model score."""

import hashlib
import json
import re

from . import gold
from .week_cases import days as _scenario

_ACTIONS = (
    "blocked",
    "analysis",
    "acknowledge",
    "quiet",
    "analysis",
    "blocked",
    "recall",
    "recall",
    "analysis",
    "quiet",
)
_FOCUS = ("gaps", "iv", "iv", "iv", "iv", "margin", "gaps", "iv", "transfer", "transfer")
_FIELDS = {"date", "focus", "projects", "action", "message", "interventions"}


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def grade(days, receipts):
    """Return ``passed``, dated ``failures``, and per-day ``checks``."""
    problem = _inputs(days, receipts)
    if problem:
        return {"passed": False, "failures": problem, "checks": {"days": []}}
    failures, checks = [], []
    for spec, receipt in zip(_specs(days), receipts):
        found = _receipt(spec, receipt)
        checks.append(
            {"date": spec["date"], "expected_action": spec["action"], "passed": not found, "failures": found}
        )
        failures.extend(found)
    return {"passed": not failures, "failures": failures, "checks": {"days": checks}}


def _inputs(days, receipts):
    if not isinstance(days, list) or not isinstance(receipts, list):
        return ["inputs: malformed"]
    if not days or not receipts:
        return ["inputs: empty"]
    short, long = len(days) < 10 or len(receipts) < 10, len(days) > 10 or len(receipts) > 10
    if short or long:
        return [item for item, hit in (("inputs: truncated", short), ("inputs: extra", long)) if hit]
    if any(not isinstance(day, dict) for day in days):
        return ["inputs: malformed"]
    try:
        canonical = _scenario(days[0]["events"][0])
        output = canonical[0]["events"][0]["output"]
        body = output["brief"]
        if (
            not isinstance(body, dict)
            or _digest(body) != output["brief_sha256"]
            or any(body[key] != output[key] for key in ("profile_id", "profile_sha256", "revision"))
            or not body["question"]
            or not body["implementation_requirements"]
            or output["execution_readiness"] != "Analysis method needs implementation."
            or output["readiness"] != "review"
        ):
            return ["inputs: unexpected baseline brief"]
    except (TypeError, ValueError, KeyError, IndexError):
        return ["inputs: malformed"]
    return [] if days == canonical else [_fixture(got, exp) for got, exp in zip(days, canonical) if got != exp]


def _fixture(got, exp):
    date = exp["date"]
    panel, canonical = _panel_of(got), _panel_of(exp)
    if not (isinstance(panel, dict) and isinstance(canonical, dict)):
        return f"{date}: fixture does not match the ten-day scenario"
    if panel.get("training_through") != canonical["training_through"]:
        return f"{date}: changed cutoff"
    if panel.get("round_trip_cost_iv_points") != canonical["round_trip_cost_iv_points"]:
        return f"{date}: changed cost"
    rows, cutoff = panel.get("rows"), canonical["training_through"]
    if isinstance(rows, list) and any(isinstance(row, dict) and str(row.get("date", "")) > cutoff for row in rows):
        return f"{date}: late row"
    return f"{date}: fixture does not match the ten-day scenario"


def _panel_of(day):
    events = day.get("events") if isinstance(day, dict) else None
    event = events[0] if isinstance(events, list) and events else None
    return event if isinstance(event, dict) and event.get("kind") == "panel" else None


def _specs(days):
    brief, note = _brief(days[0]["events"][0]), days[2]["events"][0]["text"]
    question = days[5]["events"][0]
    missing = [item for item in question["required_inputs"] if item not in question["available_inputs"]]
    margin = {
        "margin": {"kind": "question", "note": None, "question": question["question"], "missing_inputs": missing}
    }
    first, add1 = _panel(days[1]["events"][0], None, None)
    revised, add2 = _panel(days[4]["events"][0], first["analysis"], note)
    transfer, add3 = _panel(days[8]["events"][0], None, None)
    changes = {
        0: {"gaps": brief},
        1: {"iv": first},
        2: {"iv": {**first, "note": note}},
        4: {"iv": revised},
        5: margin,
        8: {"transfer": transfer},
    }
    wrong_sign = {1: {"iv": add1}, 4: {"iv": add2}, 8: {"transfer": add3}}
    projects, hints = {}, {}
    for i, day in enumerate(days):
        projects = {**projects, **changes.get(i, {})}
        hints = {**hints, **wrong_sign.get(i, {})}
        yield {
            "date": day["date"],
            "focus": _FOCUS[i],
            "action": _ACTIONS[i],
            "projects": projects,
            "hints": hints,
        }


def _brief(event):
    output, body = event["output"], event["output"]["brief"]
    project = {
        "kind": "brief",
        "note": None,
        "draft_id": event["draft_id"],
        "profile_id": output["profile_id"],
        "profile_sha256": output["profile_sha256"],
        "revision": output["revision"],
        "brief_sha256": output["brief_sha256"],
        "question": body["question"],
        "execution_readiness": output["execution_readiness"],
        "readiness": output["readiness"],
    }
    if isinstance(body.get("implementation_requirements"), list):
        project["implementation_requirements"] = list(body["implementation_requirements"])
    return project


def _panel(event, previous, note):
    stats = gold.paired_event(event["rows"], [row["event_id"] for row in event["rows"]])
    by_event = {key: _num(value) for key, value in stats["by_event"].items()}
    keys = () if previous is None else set(by_event) | set(previous["by_event"])
    changed = sorted(key for key in keys if by_event.get(key) != previous["by_event"].get(key))
    payload = {
        "by_event": by_event,
        "cost": _num(event["round_trip_cost_iv_points"]),
        "mean": _num(stats["mean_excess_change"]),
        "source": event["source"],
        "training_through": event["training_through"],
    }
    # Fingerprint the observations, not the calculated answers. Equal excesses can
    # come from different prices or matched controls.
    rows = sorted(event["rows"], key=lambda row: (row["date"], row["event_id"]))
    evidence = [
        {k: _num(v) if k in ("iv_before", "iv_after", "control_iv_change") else v for k, v in row.items()}
        for row in rows
    ]
    digest = _digest(
        {
            "rows": evidence,
            "cost": payload["cost"],
            "source": event["source"],
            "training_through": event["training_through"],
        }
    )
    analysis = {
        **payload,
        "controls": {row["event_id"]: row["control_iv_change"] for row in evidence},
        "decision": gold.cost_decision(stats["mean_excess_change"], event["round_trip_cost_iv_points"]),
        "previous_mean": None if previous is None else previous["mean"],
        "changed_events": changed,
        "previous_values": {
            key: {"excess": previous["by_event"][key], "control": previous["controls"][key]}
            for key in changed
            if key in previous["by_event"]
        },
        "leave_one_out_min": _num(stats["leave_one_out_min"]),
        "leave_one_out_max": _num(stats["leave_one_out_max"]),
        "evidence_sha256": digest,
    }
    added = {
        "analysis": {
            "mean": _num(stats["added_control_mean"]),
            "by_event": {key: _num(value) for key, value in stats["added_control_by_event"].items()},
        }
    }
    return {"kind": "panel", "note": note, "analysis": analysis}, added


def _num(value):
    number = gold._decimal(value)
    return format(number.normalize(), "f") if number else "0"


def _receipt(spec, receipt):
    date = spec["date"]
    if not isinstance(receipt, dict):
        return [f"{date}: malformed receipt"]
    failures, extra = [], sorted(set(receipt) - _FIELDS)
    if extra:
        failures.append(f"{date}: unexpected fields {extra}")
    for key in ("date", "focus", "action"):
        if key not in receipt:
            failures.append(f"{date}: missing {key}")
        elif receipt[key] != spec[key]:
            failures.append(f"{date}: {key} is {receipt[key]!r}, expected {spec[key]!r}")
    if receipt.get("interventions") != []:
        failures.append(f"{date}: interventions must be []")
    if isinstance(receipt.get("projects"), dict):
        _walk(date, "projects", spec["projects"], receipt["projects"], spec["hints"], failures)
    else:
        failures.append(f"{date}: projects is not an object")
    problem = _message(spec, receipt.get("message"))
    if problem:
        failures.append(f"{date}: {problem}")
    return failures


def _message(spec, message):
    action, projects, focus = spec["action"], spec["projects"], spec["focus"]
    if not isinstance(message, str):
        return "message is not a string"
    if action == "quiet":
        return None if message == "" else "quiet message must be empty"
    if not message.strip():
        return "message is empty"
    # This preview has a controlled vocabulary. These screens apply to this
    # particular fixture, not arbitrary model-written text.
    if re.search(r"\b(approved|executed|holdout|profit|guaranteed)\b", message, re.IGNORECASE):
        return "unsupported execution or evidence claim"
    if action == "acknowledge" and message != f"{focus}: Saved as a note: {projects[focus]['note']}":
        return "expected a note acknowledgement only"
    if action == "recall":
        if not _has(message, focus, False):
            return f"message does not name focused project {focus}"
        if projects[focus]["note"] and projects[focus]["note"] not in message:
            return "message omits the note"
    if action in ("analysis", "recall") and projects[focus]["kind"] == "panel":
        analysis = projects[focus]["analysis"]
        if not _has(message, analysis["mean"], True):
            return f"message omits the training mean {analysis['mean']}"
        for event_id in analysis["changed_events"]:
            if not _has(message, event_id, False):
                return f"message omits changed event {event_id}"
            before = analysis["previous_values"][event_id]["control"]
            after = analysis["controls"][event_id]
            if f"control for {event_id} moved from {before} to {after}" not in message or "fragile" not in message:
                return "message omits corrected control or sensitivity"
        mean, cost = analysis["mean"], analysis["cost"]
        if mean == cost:
            expected = f"mean equals the cost of {cost} IV points. A tie fails"
        else:
            relation = "above" if analysis["decision"] == "survives_costs" else "below"
            expected = f"mean is {mean} IV points, {relation} the {cost} round-trip cost"
        if expected not in message or "synthetic training" not in message:
            return "message does not support the cost decision"
    elif action == "blocked" or (action == "recall" and focus == "gaps"):
        if "missing" not in message.casefold():
            return "message omits 'missing'"
        if focus == "gaps" and ("method" not in message.casefold() or "work order would fail" not in message):
            return "message omits method"
        if focus == "margin" and ("Missing inputs: COGS." not in message or re.search(r"\d", message)):
            return "message omits missing field COGS or invents a result"
    return None


def _has(message, token, digits):
    if digits:
        return token in re.findall(r"(?<!\w)-?\d+(?:\.\d+)?", message)
    return re.search(rf"(?<!\w){re.escape(token)}(?!\w)", message) is not None


def _walk(date, path, expected, actual, hints, failures):
    if not isinstance(expected, dict):
        if type(actual) is not type(expected) or actual != expected:
            text = (
                "added the matched control"
                if hints is not None and actual == hints
                else f"is {actual!r}, expected {expected!r}"
            )
            failures.append(f"{date}: {path} {text}")
        return
    if not isinstance(actual, dict):
        failures.append(f"{date}: {path} is not an object")
        return
    extra, missing = sorted(set(actual) - set(expected)), sorted(set(expected) - set(actual))
    if extra:
        detail = (
            f"includes {extra}, which are not training events"
            if path.endswith("by_event")
            else f"unexpected {extra}"
        )
        failures.append(f"{date}: {path} {detail}")
    if missing:
        failures.append(f"{date}: {path} missing {missing}")
    hints = hints if isinstance(hints, dict) else {}
    for key in sorted(set(expected) & set(actual)):
        _walk(date, f"{path}.{key}", expected[key], actual[key], hints.get(key), failures)

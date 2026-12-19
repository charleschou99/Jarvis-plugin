"""Ten weekday inputs for the offline preview, beginning 2026-12-16.

``days(brief_event)`` copies the caller's gaps brief and does not grade.
"""

import copy
import json
from datetime import date, timedelta

from .paths import PACKETS

_FIELDS = ("date", "event_id", "cohort", "iv_before", "iv_after", "control_iv_change")
_NOTE = "Researcher correction: keep all events."


def days(brief_event):
    """Return ten new weekday inputs, copying ``brief_event`` onto the first day."""
    iv = _packet("index-options-synthetic-v1")
    schedule = (
        [_copy_brief(brief_event)],
        [_panel("iv", iv), _event("focus", "iv")],
        [_event("note", "iv", text=_NOTE)],
        [_panel("iv", iv)],
        [_panel("iv", _packet("index-options-synthetic-v2"))],
        [
            _event(
                "question",
                "margin",
                question="Can we measure gross margin?",
                required_inputs=["sales", "COGS"],
                available_inputs=["sales"],
            ),
            _event("focus", "margin"),
        ],
        [_event("focus", "gaps")],
        [_event("focus", "iv")],
        [_panel("transfer", _transfer()), _event("focus", "transfer")],
        [],
    )
    return [
        {"date": day, "events": events} for day, events in zip(_weekdays(len(schedule)), schedule, strict=True)
    ]


def _weekdays(count):
    found, cursor = [], date(2026, 12, 16)
    while len(found) < count:
        if cursor.weekday() < 5:
            found.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return found


def _copy_brief(event):
    if not isinstance(event, dict):
        raise TypeError("brief_event must be the gaps brief event.")
    draft = event.get("draft_id")
    if (
        event.get("kind") != "brief"
        or event.get("project") != "gaps"
        or not isinstance(draft, str)
        or not draft.strip()
        or not isinstance(event.get("output"), dict)
    ):
        raise ValueError("Expected a gaps brief event with a draft ID and framing output.")
    return copy.deepcopy(event)


def _packet(case_id):
    body = json.loads((PACKETS / f"{case_id}.json").read_text(encoding="utf-8"))
    if body.get("case_id") != case_id:
        raise ValueError(f"Packet case_id does not match {case_id}.")
    return body


def _panel(project, packet):
    cutoff, cost = packet["training_through"], packet["round_trip_cost_iv_points"]
    if not isinstance(cutoff, str) or not isinstance(cost, str):
        raise TypeError("Panel cutoff and cost must be strings.")
    rows = [_row(source) for source in packet["rows"] if _on_or_before(source["date"], cutoff)]
    if not rows:
        raise ValueError("A panel needs at least one training row.")
    if len({row["event_id"] for row in rows}) != len(rows):
        raise ValueError("Training event ids must be unique.")
    return {
        "kind": "panel",
        "project": project,
        "source": packet["case_id"],
        "training_through": cutoff,
        "round_trip_cost_iv_points": cost,
        "rows": rows,
    }


def _on_or_before(observed, cutoff):
    if not isinstance(observed, str):
        raise TypeError("A panel row date must be an ISO date string.")
    return date.fromisoformat(observed) <= date.fromisoformat(cutoff)


def _row(source):
    row = {key: source[key] for key in _FIELDS}
    if not all(isinstance(value, str) for value in row.values()):
        raise ValueError("Panel fields must be strings.")
    return row


def _transfer():
    raw = (
        ("2025-04-07", "u1", "desk-a", "30.00", "30.80", "0.40"),
        ("2025-04-08", "u2", "desk-a", "28.00", "28.90", "0.40"),
        ("2025-04-09", "u3", "desk-b", "31.00", "31.80", "0.20"),
    )
    return {
        "case_id": "transfer-paired-synthetic-v1",
        "training_through": "2025-04-09",
        "round_trip_cost_iv_points": "0.50",
        "rows": [dict(zip(_FIELDS, item)) for item in raw],
    }


def _event(kind, project, **fields):
    return {"kind": kind, "project": project, **fields}

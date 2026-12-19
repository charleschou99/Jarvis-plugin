"""Training-only paired-event panel analysis."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from kit.store import digest
from recipes.paired_event_change import evaluate

_EVENT = {"kind", "project", "source", "training_through", "round_trip_cost_iv_points", "rows"}
_ROW = {"date", "event_id", "cohort", "iv_before", "iv_after", "control_iv_change"}
_FIGURES = ("iv_before", "iv_after", "control_iv_change")
_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?\Z")
_METHOD = {
    "question": "signed excess over the paired control",
    "unit": "iv points",
    "risk": "descriptive",
    "data_decisions": ["Use only the supplied training rows."],
    "analysis_method": {
        "before": "iv_before",
        "after": "iv_after",
        "benchmark": {"kind": "matched_control", "column": "control_iv_change"},
    },
}


def _iso(value):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None or str(parsed) != value:
        raise ValueError("Dates must be ISO calendar dates.")
    return parsed


def _decimal(value):
    if isinstance(value, str) and len(value) <= 24 and _NUMBER.fullmatch(value):
        return Decimal(value)
    raise ValueError("Panel figures must be finite decimal strings.")


def _plain(number):
    text = format(number, "f")
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text in ("", "-0") else text


def _label(value):
    if isinstance(value, str) and value.strip() and value == value.strip():
        return value
    raise ValueError("Panel labels must be unambiguous text.")


def _rows(rows, cutoff):
    if not isinstance(rows, list) or len(rows) < 2:
        raise ValueError("Paired-event training needs at least two observations.")
    seen, normalized = set(), []
    for row in rows:
        if not isinstance(row, dict) or set(row) != _ROW:
            raise ValueError("Panel rows must use the training observation keys.")
        observed, event_id, cohort = _iso(row["date"]), row["event_id"], row["cohort"]
        _label(cohort)
        if _label(event_id) in seen or observed > cutoff:
            raise ValueError(
                "Panel rows must be unique, unambiguous training observations on or before the cutoff."
            )
        seen.add(event_id)
        figures = {name: _plain(_decimal(row[name])) for name in _FIGURES}
        normalized.append({"cohort": cohort, "date": str(observed), "event_id": event_id, **figures})
    normalized.sort(key=lambda item: (item["date"], item["event_id"]))
    return normalized


def analyze(event, previous=None):
    if not isinstance(event, dict) or set(event) != _EVENT or event.get("kind") != "panel":
        raise ValueError("Panel events require the documented keys.")
    _label(event["project"])
    source, cutoff = _label(event["source"]), str(_iso(event["training_through"]))
    cost_number = _decimal(event["round_trip_cost_iv_points"])
    if cost_number < 0:
        raise ValueError("Round-trip cost must be zero or positive.")
    cost = _plain(cost_number)
    rows = _rows(event["rows"], date.fromisoformat(cutoff))
    evidence = digest({"source": source, "training_through": cutoff, "cost": cost, "rows": rows})
    prior = {}
    if previous is not None:
        if not isinstance(previous, dict):
            raise ValueError("Previous analysis must be an analysis receipt.")
        if previous.get("evidence_sha256") == evidence:
            return previous
        try:
            same = previous.get("training_through") == cutoff and _plain(Decimal(previous["cost"])) == cost
            prior = previous["by_event"]
        except (InvalidOperation, KeyError, TypeError):
            raise ValueError("Cutoff and round-trip cost cannot change.") from None
        if not same or not isinstance(prior, dict):
            raise ValueError("Cutoff and round-trip cost cannot change.")
    scored = evaluate(_METHOD, rows)
    excess = {key: _plain(Decimal(value)) for key, value in sorted(scored["by_event"].items())}
    values = [Decimal(amount) for amount in excess.values()]
    total, span = sum(values, Decimal(0)), Decimal(len(values) - 1)
    changed = (
        []
        if previous is None
        else sorted(
            key
            for key in set(excess) | set(prior)
            if key not in excess or key not in prior or Decimal(excess[key]) != Decimal(prior[key])
        )
    )
    previous_values = {
        key: {"excess": prior[key], "control": previous["controls"][key]} for key in changed if key in prior
    }
    mean = Decimal(scored["mean_excess_change"])
    controls = {row["event_id"]: row["control_iv_change"] for row in rows}
    return {
        "source": source,
        "training_through": cutoff,
        "cost": cost,
        "mean": _plain(mean),
        "by_event": excess,
        "controls": controls,
        "decision": "survives_costs" if mean > cost_number else "does_not_survive_costs",
        "previous_mean": None if previous is None else previous["mean"],
        "changed_events": changed,
        "previous_values": previous_values,
        "leave_one_out_min": _plain((total - max(values)) / span),
        "leave_one_out_max": _plain((total - min(values)) / span),
        "evidence_sha256": evidence,
    }

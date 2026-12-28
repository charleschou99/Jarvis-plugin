"""The research protocol a person can lock before the first result.

It is an optional part of a research request. It goes into the brief, so its hash is approved with the brief and it
cannot change without a new approval. Every field in ``FIELDS`` is stated. ``null`` means "not decided", which is
allowed and leads to HOLD, because Jarvis has no default for any limit. ``not_applicable`` with a reason is a decision.
"""
from datetime import date, datetime
import math
import re

from .store import coded, digest

CONFLICT = "The locked protocol does not match the rest of the brief."
LIMITS = ("deflated_sharpe", "probability_of_overfitting", "effective_trials", "mean_excess_change")
# What a register can lack. A person accepts a gap by its kind and size, with a reason.
GAPS = ("unregistered_studies", "unplaced_studies", "missing_entries", "missing_runs", "unreadable_entries",
        "looks_without_a_study", "looks_not_checked", "declared_without_a_count", "searches_not_counted")


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _count(value, least=1):
    return type(value) is int and value >= least


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _amount(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{1,30}(?:\.[0-9]{1,30})?", value) is not None


def _day(value):
    try:
        return isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _moment(value):
    try:
        return isinstance(value, str) and bool(datetime.fromisoformat(value))
    except ValueError:
        return False


def _has(value, **checks):
    """An object with exactly these fields, each passing its check."""
    return isinstance(value, dict) and set(value) == set(checks) and all(check(value[name]) for name, check in checks.items())


def _unused(value):
    return _has(value, not_applicable=_text)


def _folds(value):
    return _unused(value) or _has(value, count=_count) or _has(value, windows=lambda windows: isinstance(windows, list) and bool(windows) and all(
        isinstance(pair, list) and len(pair) == 2 and all(map(_moment, pair)) for pair in windows))


def _limits(value):
    return isinstance(value, dict) and bool(value) and all(
        name in LIMITS and isinstance(limit, dict) and bool(limit) and limit.keys() <= {"minimum", "maximum"}
        and all(map(_number, limit.values())) for name, limit in value.items())


def _gaps(value):
    return isinstance(value, list) and all(_has(item, kind=lambda kind: kind in GAPS, count=_count, reason=_text) for item in value) and (
        len({item["kind"] for item in value}) == len(value))


def _returns(value):
    return _has(value, minimum_observations=lambda n: _count(n, 3), minimum_lags=_count, blocks=lambda n: _count(n, 2),
                sensitivity_blocks=lambda items: isinstance(items, list) and all(_count(n, 2) for n in items),
                metric=lambda name: name in ("sharpe", "mean"))


def _cutoff(value):
    return _has(value, earliest=_day, latest=_day, evidence=_text) and value["earliest"] <= value["latest"]


FIELDS = {
    "family": (_text, "the name of the research family, as text"),
    "primary_measure": (_text, "the measure of the brief, as text"),
    "baseline": (lambda value: isinstance(value, dict) and bool(value), "the benchmark of the brief, as an object"),
    "folds": (_folds, '{"count": N}, {"windows": [[first, last], ...]} or {"not_applicable": reason}'),
    "embargo": (lambda value: _unused(value) or _has(value, days=lambda n: _count(n, 0), basis=_text), '{"days": N, "basis": reason} or {"not_applicable": reason}'),
    "costs": (lambda value: _unused(value) or _amount(value), 'the round-trip cost as decimal text, or {"not_applicable": reason}'),
    "minimum_sample": (_count, "the fewest holdout events, as a whole number"),
    "limits": (_limits, "limits by name, each with a minimum or maximum number. Names: " + ", ".join(LIMITS)),
    "trial_budget": (_count, "the most attempts the whole family may have, with retries, failures and the holdout run"),
    "stopping_rule": (_text, "when the search ends, as text"),
    "final_holdout": (lambda value: _has(value, dataset_id=_text, after=_day), '{"dataset_id": ID, "after": last training date}'),
}
OPTIONAL = {
    "accepted_gaps": (_gaps, "a list of {kind, count, reason}, each kind once. Kinds: " + ", ".join(GAPS)),
    "returns": (_returns, "minimum_observations, minimum_lags, blocks, sensitivity_blocks and metric (sharpe or mean)"),
    "model_cutoff": (_cutoff, "earliest, latest and evidence"),
}


def validate(value):
    """Refuse a field that is unknown, left out or malformed, naming it. ``null`` states that nothing was decided."""
    if not isinstance(value, dict):
        raise coded("protocol_invalid", "Supply the protocol as an object.")
    if unknown := sorted(set(value) - {*FIELDS, *OPTIONAL}):
        raise coded("protocol_invalid", f"Unknown protocol field: {', '.join(unknown)}. Use {', '.join((*FIELDS, *OPTIONAL))}.")
    if missing := [name for name in FIELDS if name not in value]:
        raise coded("protocol_invalid", f"The protocol does not state: {', '.join(missing)}. Give each one, or null if it is not decided. "
                                        "An undecided field leads to HOLD.")
    for name, item in value.items():
        check, form = {**FIELDS, **OPTIONAL}[name]
        if item is not None and not check(item):
            raise coded("protocol_invalid", f"The protocol field {name} takes {form}.")


def undecided(protocol):
    return [name for name in FIELDS if protocol[name] is None]


def conflicts(protocol, research):
    """None, or one message naming each field that contradicts the same choice elsewhere in the brief."""
    criteria, stated = research.get("validation_criteria") or {}, research.get("specification") or {}
    split = stated.get("splits") or {}
    held = protocol["final_holdout"] or {}
    cost = protocol["costs"] if isinstance(protocol["costs"], str) else None
    pairs = (("primary_measure", protocol["primary_measure"], research.get("metric")),
             ("baseline", protocol["baseline"], research.get("benchmark")),
             ("costs", cost, research.get("round_trip_cost")),
             ("minimum_sample", protocol["minimum_sample"], criteria.get("min_sample_size")),
             ("final_holdout", held.get("after"), split.get("training_through")))
    found = [f"{name}: the protocol says {locked!r}, the brief says {'nothing' if other is None else repr(other)}." for name, locked, other in pairs
             if locked is not None and locked != other and (other is not None or name == "costs")]
    return " ".join([CONFLICT, *found]) if found else None


def changes(old, new):
    """The fields that differ, with both values."""
    return [{"field": name, "before": old.get(name), "after": new.get(name)} for name in (*FIELDS, *OPTIONAL) if old.get(name) != new.get(name)]


def _say(name, value):
    if value is None:
        return "Not decided. This leads to HOLD"
    if _unused(value):
        return f"Not applicable. {value['not_applicable']}"
    if name == "limits":
        return "; ".join(f"{key} " + " and ".join(f"{bound} {number}" for bound, number in limit.items()) for key, limit in value.items())
    if name == "accepted_gaps":
        return "; ".join(f"{gap['kind']}, up to {gap['count']} ({gap['reason']})" for gap in value) or "None"
    if isinstance(value, dict):
        return ", ".join(f"{key.replace('_', ' ')} {item}" for key, item in value.items())
    return str(value)


def lines(protocol):
    return [(name.replace("_", " ").capitalize(), _say(name, protocol[name])) for name in (*FIELDS, *OPTIONAL) if name in protocol] + [
        ("Protocol hash", digest(protocol))]


def markdown(protocol):
    return "\n".join(f"- **{label}** · {words}" for label, words in lines(protocol))

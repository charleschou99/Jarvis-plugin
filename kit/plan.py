"""The evidence plan: what a study can show, stated before the first result.

It is an optional part of a research request. It goes into the brief, so its hash is approved with the brief and it cannot
change without a new approval. Every field is stated. ``earlier_looks`` and ``attempts_elsewhere`` are statements of a person or
their assistant: an empty list and a count of 0 say "none", so nobody can leave them out by accident. A look at data after the
training period is not refused here, because the training result is still useful. The fixed checks keep the holdout shut for it.
"""
from decimal import Decimal
import re

from . import power, scope
from .protocol import _amount, _count, _day, _has, _text
from .store import coded, digest

CONFLICT = "The evidence plan does not match the rest of the brief."
STUDY_TYPES, CLAIMS = ("event", "portfolio", "prediction"), ("confirm", "estimate")


def _positive(value):
    return _amount(value) and Decimal(value) > 0


def _number(value, least=1):
    return _count(value, least) and value <= power.LARGEST


def _looks(value):
    return isinstance(value, list) and all(_has(item, what=_text, through=_day, by=_text) for item in value)


def _search(value):
    return value is None or _has(value, job_id=lambda name: isinstance(name, str) and re.fullmatch(r"[0-9a-f]{32}", name) is not None, attempt=_count)


FIELDS = {
    "study_type": (lambda value: value in STUDY_TYPES, "event, portfolio or prediction"),
    "claim": (lambda value: value in CLAIMS, "confirm or estimate"),
    "expected_effect": (_positive, "the mean per observation that is honestly expected after costs, in the study's unit, as decimal text above 0. "
                                   "State the study so that the expected effect is positive"),
    "effect_basis": (_text, "where the expected effect comes from, as text"),
    "variability": (_positive, "the standard deviation per observation, in the same unit, as decimal text above 0"),
    "variability_basis": (_text, "where the variability comes from, as text"),
    "expected_observations": (_number, "the independent observations expected in the holdout, as a whole number of at least 1"),
    "earlier_looks": (_looks, 'a list of {"what": text, "through": "YYYY-MM-DD", "by": text}. An empty list says that nobody looked at the data before'),
    "attempts_elsewhere": (lambda value: _has(value, count=lambda n: _number(n, 0), note=_text), '{"count": whole number, "note": text}. A count of 0 says that nothing was tried elsewhere'),
    "search": (_search, 'null, or {"job_id": 32 characters, "attempt": whole number} of the research job the idea comes from'),
}


def validate(value):
    """Refuse a field that is unknown, left out or malformed, naming it."""
    if not isinstance(value, dict):
        raise coded("evidence_plan_invalid", "Supply the evidence plan as an object.")
    if unknown := sorted(set(map(str, value)) - set(FIELDS)):
        raise coded("evidence_plan_invalid", f"Unknown field in the evidence plan: {', '.join(unknown)}. Use {', '.join(FIELDS)}.")
    if missing := [name for name in FIELDS if name not in value]:
        raise coded("evidence_plan_invalid", f"The evidence plan does not state: {', '.join(missing)}. Give each one.")
    for name, (check, form) in FIELDS.items():
        if not check(value[name]):
            raise coded("evidence_plan_invalid", f"The field {name} of the evidence plan takes {form}.")


def above(research):
    """The approved criterion for the mean after costs, and never less than 0. ``power.required_mean`` adds the test. An event criterion is compared before costs (see kit/validation.meets), so the
    stated cost is taken off it, and the mean has to exceed the cost as well."""
    method = research.get("analysis_method") if isinstance(research.get("analysis_method"), dict) else {}
    limit, cost = Decimal((research.get("validation_criteria") or {}).get("mean_excess_above", "0")), Decimal(str(research.get("round_trip_cost") or 0))
    if scope.capabilities(method.get("module"))["study_type"] in ("portfolio", "prediction"):
        return max(Decimal(0), limit)
    return max(Decimal(0), limit - cost) if method.get("module") in (None, "paired_event_change") else max(Decimal(0), limit, cost)


def conflicts(value, research):
    """None, or one message naming each field that contradicts the rest of the brief."""
    stated, method, criteria = (research.get(name) if isinstance(research.get(name), dict) else {} for name in ("specification", "analysis_method", "validation_criteria"))
    mine, found = value["study_type"], []
    if stated and (other := stated.get("study_type", "event")) != mine:
        found.append(f"study_type: the plan says {mine}, the specification describes {_a(other)} study.")
    if (module := method.get("module")) and (other := scope.capabilities(module)["study_type"]) != mine:
        found.append(f"study_type: the plan says {mine}, but the method {module} "
                     + (f"calculates {_a(other)} study." if other else "is not known to calculate any type of study."))
    least = criteria.get("min_sample_size")
    if type(least) is int and value["expected_observations"] < least:
        found.append(f"expected_observations: the plan expects {value['expected_observations']}, the criteria need at least {least}, so the study could never meet them.")
    if Decimal(value["expected_effect"]) <= (limit := above(research)):
        found.append(f"expected_effect: the plan expects {value['expected_effect']} after costs, and the criteria are met only above {limit:f} after costs"
                     + (f" (a mean above {criteria['mean_excess_above']} less the stated cost of {research['round_trip_cost']})" if mine == "event" and research.get("round_trip_cost") and limit else "")
                     + ". So the study fails at least every second time, even if the expectation is right.")
    return " ".join([CONFLICT, *found]) if found else None


def _a(kind):
    return f"{'an' if str(kind)[:1] in 'aeiou' else 'a'} {kind}"


def _flat(text):
    """On one line, so that a text cannot add lines of its own to the brief."""
    return " ".join(text.split())


def _say(name, value):
    if name == "earlier_looks":
        return "; ".join(f"{_flat(look['what'])}, data through {look['through']}, by {_flat(look['by'])}" for look in value) or "None stated"
    if name == "attempts_elsewhere":
        return f"{value['count'] or 'None'} ({_flat(value['note'])})"
    if name == "search":
        return f"Research job {value['job_id']}, attempt {value['attempt']}" if value else "None"
    return _flat(str(value))


def lines(value, research=None):
    judged = power.assess(value, above=float(above(research or {})))
    return [*((name.replace("_", " ").capitalize(), _say(name, value[name])) for name in FIELDS),
            ("Chance to show the effect", judged["statement"]),
            *([("Ways to a better chance", " ".join(judged["options"]))] if judged["options"] else []),
            ("Evidence plan hash", digest(value))]


def markdown(value, research=None):
    return "\n".join(f"- **{label}** · {words}" for label, words in lines(value, research))

"""The evidence plan: what a study can show, stated before the first result.

It is an optional part of a research request. It goes into the brief, so its hash is approved with the brief and it cannot
change without a new approval. Every field is stated. ``earlier_looks`` and ``attempts_elsewhere`` are statements of a person or
their assistant: an empty list and a count of 0 say "none", so nobody can leave them out by accident. A look at data after the
training period is not refused here, because the training result is still useful. The fixed checks keep the holdout shut for it.

Newer plans may include ``result_type``, ``data_version``, ``costs``, an observation ``dataset`` and whether the best earlier
attempt was selected. A plan from before keeps its hash and meaning. A selection left unstated never means "no".
"""
from decimal import Decimal
from hashlib import sha256
import re
import unicodedata

from . import charges, methods, power, scope
from .protocol import _amount, _count, _day, _has, _text
from .store import coded, digest

CONFLICT = "The evidence plan does not match the rest of the brief."
STUDY_TYPES, CLAIMS = ("event", "portfolio", "prediction"), ("confirm", "estimate")
# What a result can be about, and the study types whose calculation shows it.
RESULT_TYPES = {"ranking": ("that a score orders later outcomes", ("prediction",)), "event_effect": ("that something changes around an event", ("event",)),
                "return_before_costs": ("a return before costs", ("event", "portfolio")), "return_after_costs": ("a return after costs", ("event", "portfolio"))}
RANKING_ONLY = ("This study only shows whether a score orders later outcomes. It charges no costs and builds no portfolio, so whether anybody could earn a profit with it was not tested.")
DATA_VERSIONS = {"as_first_known": "the values as they were first known", "never_revised": "values that are never revised",
                 "revised_later": "values that were revised later and are used as if they had been known at the time", "unknown": "not known"}
NOT_STATED = "not stated"
# What stays with every result, saved conclusion and later answer of such a study.
READS = {"revised_later": "It used values that were revised later as if they had been known at the time, so it is exploratory.", "unknown": "Nobody knows whether its values were revised later."}
# What an event study measures: money, whatever it was made with, or only how large, how many or how alike something is.
_GAINS = re.compile(r"\b(?:profits?|payoffs?|pay-offs?|gains?(?! in\b)|loss(?:es)?|performance|proceeds|value of|exchange rates?|money|pnl|earn(?:ed|s|ings from)?)\b", re.I)
_SIZES = re.compile(r"^\W*(?:\w+ ){0,2}(?:volatility|variance|standard deviation|correlation|skew(?:ness)?|kurtosis|dispersion|number|count|percentage|share|volume|turnover) (?:of|between|at)\b", re.I)


def _positive(value):
    return _amount(value) and Decimal(value) > 0


def _number(value, least=1):
    return _count(value, least) and value <= power.LARGEST


def _looks(value):
    return isinstance(value, list) and all(_has(item, what=_text, through=_day, by=_text) for item in value)


def _search(value):
    return value is None or _has(value, job_id=lambda name: isinstance(name, str) and re.fullmatch(r"[0-9a-f]{32}", name) is not None, attempt=_count)


def _attempts(value):
    if not isinstance(value, dict):
        return False
    fields = {"count": lambda n: _number(n, 0), "note": _text}
    if "kept_best" in value:
        fields["kept_best"] = lambda best: type(best) is bool and (not best or value["count"] >= 2)
    return _has(value, **fields)


def _dataset(value):
    return _has(value, dataset_id=lambda name: _text(name) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name) is not None,
                sha256=lambda text: _text(text) and re.fullmatch(r"[0-9a-f]{64}", text) is not None,
                asset_class=lambda asset: isinstance(asset, str) and asset in scope.ASSET_CLASSES)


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
    "attempts_elsewhere": (_attempts, '{"count": whole number, "note": text}, optionally with "kept_best": true or false. Count all variants, including discarded ones. A selection of the best needs at least two'),
    "search": (_search, 'null, or {"job_id": 32 characters, "attempt": whole number} of the research job the idea comes from'),
}


OPTIONAL = {
    "costs": (charges.valid, charges.FORM),
    "dataset": (_dataset, '{"dataset_id": ID, "asset_class": registered asset class, "sha256": snapshot SHA-256}. Copy all three from the listed observations'),
    "result_type": (lambda value: isinstance(value, str) and value in RESULT_TYPES, "what the result is about: ranking (a score orders later outcomes), event_effect, return_before_costs or return_after_costs. Only a prediction study shows a "
                    "ranking, and it can show nothing else. To show a profit, test a portfolio with its costs"),
    "data_version": (lambda value: _has(value, state=lambda state: isinstance(state, str) and state in DATA_VERSIONS, note=lambda note: _text(note) and bool(_plain(note))), '{"state": state, "note": text}, where the state is as_first_known (the values as first published), never_revised '
                     "(such as recorded trade prices), revised_later (corrected values, used as if they had been known at the time) or unknown. The note says how that is known. Never guess: unknown stops nothing"),
}


def validate(value):
    """Refuse a field that is unknown, left out or malformed, naming it."""
    if not isinstance(value, dict):
        raise coded("evidence_plan_invalid", "Supply the evidence plan as an object.")
    if unknown := sorted(set(map(str, value)) - {*FIELDS, *OPTIONAL}):
        raise coded("evidence_plan_invalid", f"Unknown field in the evidence plan: {', '.join(unknown)}. Use {', '.join([*FIELDS, *OPTIONAL])}.")
    if missing := [name for name in FIELDS if name not in value]:
        raise coded("evidence_plan_invalid", f"The evidence plan does not state: {', '.join(missing)}. Give each one.")
    for name, (check, form) in (*FIELDS.items(), *((name, rule) for name, rule in OPTIONAL.items() if name in value)):
        if not check(value[name]):
            raise coded("evidence_plan_invalid", f"The field {name} of the evidence plan takes {form}.")


def ranks(record):
    """RANKING_ONLY for a study or a brief whose method only ranks, otherwise None. It is read from the method that ran and from no text, so it holds for studies of every version."""
    method = (record.get("method") or record.get("analysis_method")) if isinstance(record, dict) else None
    module = method.get("module") if isinstance(method, dict) else None
    return RANKING_ONLY if isinstance(module, str) and scope.capabilities(module)["study_type"] == "prediction" else None


def _plain(note):
    """A note on one line, without marks that could pass for a label of the screen and without characters that nobody sees."""
    return " ".join("".join(" " if letter in "*`" else letter for letter in note if unicodedata.category(letter) != "Cf").split())


def unsaid(text, form=str):
    """A text without the sentences that Jarvis adds to it, for a search by words: "no profit was tested" is no study of profit. ``form`` is how the text was encoded."""
    for sentence in (RANKING_ONLY, *READS.values()):
        text = text.replace(form(sentence), " ")
    return text


def version(value):
    """(state, words) of the version of the data that a plan states. The state is None if it states none."""
    stated = (value or {}).get("data_version")
    return (stated["state"], f"{DATA_VERSIONS[stated['state']]} ({_plain(stated['note'])})") if stated else (None, NOT_STATED)


NO_INTERVAL = "No 95% interval is available for these period returns."


def no_interval(method):
    """``NO_INTERVAL`` for a method that declares period costs: its periods depend on each other in a way no reviewed rule describes. Otherwise None.
    Nothing may read a missing interval as certainty."""
    return NO_INTERVAL if isinstance(method, dict) and ("period_costs" in method or declared_period_costs(method)) else None


def declared_period_costs(method):
    """The period costs that the reviewed settings of exactly this installed code declare, or None. It is asked because a brief may leave them out."""
    module = method.get("module") if isinstance(method, dict) else None
    reviewed = methods.reviewed_settings(module) if isinstance(module, str) else None
    if not reviewed or "period_costs" not in reviewed:
        return None
    source = methods.installed(module)  # Settings of other code say nothing about a stored study, and every approved one names its code.
    if source is None or method.get("implementation_sha256") != sha256(source).hexdigest():
        return None
    return reviewed["period_costs"]


# The settings that the calculation of period costs reads. The other ones of a method may be varied as ever.
RELIED = ("period_costs", "instrument_column", "session_column", "required_inputs")


def contract_problem(method):
    """Why these settings of an installed method cannot be taken for its period costs, or None. Whether a method has period costs is said by its
    reviewed settings. A brief that leaves them out or states other ones would switch off what Jarvis checks."""
    module = method.get("module")
    if not isinstance(module, str) or methods.installed(module) is None:
        return None
    reviewed = methods.reviewed_settings(module) or {}
    if "period_costs" not in reviewed:
        return "The settings state period costs, and the reviewed settings of this method declare none." if "period_costs" in method else None
    if differs := [name for name in RELIED if digest(reviewed.get(name)) != digest(method.get(name))]:
        return f"This method charges period costs, and these settings of it are left out or are not the reviewed ones: {', '.join(differs)}."
    return None


COSTS_UNVERIFIED = ("Jarvis could not verify the costs of this result: its period costs or reported mean could not be reconciled. Read none of its numbers as after costs, "
                    "whatever the labels of the method say.")
RECALCULATED = ("Jarvis recalculated only each period's cost and net return of the series {series} and checked its reported mean against those returns. "
                "Comparison means shown separately also had their costs and means reconciled. "
                "An independent calculation is needed to check the positions, timing, gross returns and other statistics.")


def shows(brief):
    """What a reader has to know about every result of an approved brief: that it only ranks, and that its values were or may have been revised later. None if there is nothing to say."""
    planned = brief.get("evidence_plan") if isinstance(brief, dict) else None
    state = (planned.get("data_version") or {}).get("state") if isinstance(planned, dict) else None
    return " ".join(filter(None, (ranks(brief), READS.get(state), no_interval(brief.get("analysis_method"))))) or None


def period_costs(method):
    """Only reviewed executable settings can declare a series of net returns with variable costs."""
    contract = method.get("period_costs")
    if not isinstance(contract, dict) or set(contract) != {"series", "columns", "scale"}:
        return None
    columns = contract["columns"]
    if (not isinstance(columns, dict) or set(columns) != {"turnover", "holding", "liquidation"}
            or not isinstance(contract["series"], str) or not contract["series"]
            or type(contract["scale"]) is not int or contract["scale"] not in (1, 100, 10000)
            or not isinstance(method.get("required_inputs"), list)
            or not all(isinstance(key, str) and key in method["required_inputs"] for key in
                       (*columns.values(), method.get("instrument_column"), method.get("session_column")))):
        return None
    module = method.get("module")
    if not isinstance(module, str):
        return None
    reviewed = methods.reviewed_settings(module)
    if not reviewed or any(digest(reviewed.get(name)) != digest(method.get(name)) for name in RELIED):
        return None
    source = methods.installed(module)
    if source is None or ("implementation_sha256" in method and method["implementation_sha256"] != sha256(source).hexdigest()):
        return None
    return contract


def series_reference(contract):
    """A display key cannot turn a method's free-text series name into an assertion."""
    name = (contract or {}).get("series")
    return name if name in ("book", "spread", "portfolio", "long", "short", "strategy") else "approved"


def stored_contract(method):
    """Historic reading only. Recover an omitted schedule solely from the exact reviewed code
    with all other economic settings unchanged. Never add terms to a current approval.
    """
    if "period_costs" in method:
        return method["period_costs"]
    declared = declared_period_costs(method)
    return period_costs({**method, "period_costs": declared}) if declared else None


def _cannot_show(value, research, method):
    """Why this study cannot show the result that its plan claims, or None."""
    claimed, mine = value.get("result_type"), value["study_type"]
    if claimed is None:
        return None
    words, able = RESULT_TYPES[claimed]
    if mine not in able:
        return (f"result_type: the plan claims {words}, and {_a(mine)} study cannot show that. " + {
            "prediction": "It charges no costs and trades nothing. Claim ranking, or test a portfolio that is built from the score and charges its costs.",
            "portfolio": "It holds a book and charges its costs, so claim return_after_costs. To claim a ranking, use a prediction study.",
            "event": "Claim event_effect, or a return. To claim a ranking, use a prediction study."}[mine])
    if claimed == "event_effect":
        return None
    metric, charged = str(research.get("metric") or ""), any(method.get(name) for name in ("trade_cost_column", "hold_cost_column"))
    measured = [name for name, (pattern, _) in scope.MEASURES.items() if pattern.search(metric)]
    other = _SIZES.search(metric) or measured and not {"return", "price"} & set(measured) and not _GAINS.search(metric)
    if mine == "event" and (method.get("module") == "daily_range_gap" or other):
        return f"result_type: the plan claims {words}, and the study measures {_flat(str(research.get('metric') or 'how often a gap closes'))}, which is no return. Claim event_effect. If it is a return, say so in the metric."
    if claimed == "return_before_costs" and mine == "portfolio" and charged:
        return f"result_type: the plan claims {words}, and this portfolio charges its costs, so claim return_after_costs."
    if mine == "event" and period_costs(method):
        if research.get("round_trip_cost") is not None:
            return "round_trip_cost: this method already charges observed period costs. Do not charge a second cost."
        if claimed == "return_before_costs":
            return "result_type: this method reports net returns. Claim return_after_costs."
        return None
    if claimed == "return_after_costs" and not (_positive(research.get("round_trip_cost")) if mine == "event" else charged):
        return "result_type: the plan claims a return after costs, and the study charges none. " + ("State a round_trip_cost above 0, or claim return_before_costs." if mine == "event" else "Name the columns with the costs of trading and holding, or claim return_before_costs. Without costs the holdout of a portfolio stays shut.")
    return None


def forecast_basis(value, research):
    """Name a deduction only if the calculation specifies one. Prose never supplies a fee."""
    if not research or value.get("study_type") == "prediction":
        return None
    method = research.get("analysis_method")
    if not isinstance(method, dict):
        return None
    if value.get("study_type") == "portfolio":
        configured = any(method.get(k) for k in ("trade_cost_column", "hold_cost_column"))
        return "after costs" if configured else "before costs"
    if period_costs(method):
        return "after costs"
    if method.get("module") == "paired_event_change" or (method.get("module") is None and method.get("id") == "paired-event-change"):
        return "after costs" if _positive(research.get("round_trip_cost")) else "before costs"
    return None


def above(research):
    """The approved criterion for the mean after costs, and never less than 0. ``power.required_mean`` adds the test. An event criterion is compared before costs (see kit/validation.meets), so the
    stated cost is taken off it, and the mean has to exceed the cost as well."""
    method = research.get("analysis_method") if isinstance(research.get("analysis_method"), dict) else {}
    limit, cost = Decimal((research.get("validation_criteria") or {}).get("mean_excess_above", "0")), Decimal(str(research.get("round_trip_cost") or 0))
    if scope.capabilities(method.get("module"))["study_type"] in ("portfolio", "prediction"):
        return max(Decimal(0), limit)
    return max(Decimal(0), limit - cost) if method.get("module") in (None, "paired_event_change") else max(Decimal(0), limit, cost)


def require_consistent(brief):
    """Check the plan against the brief itself, including drafts saved before this check."""
    if (value := brief.get("evidence_plan")) is not None:
        validate(value)
        if problem := conflicts(value, brief):
            raise coded("brief_conflict", problem)


def conflicts(value, research):
    """None, or one message naming each field that contradicts the rest of the brief."""
    stated, method, criteria = (research.get(name) if isinstance(research.get(name), dict) else {} for name in ("specification", "analysis_method", "validation_criteria"))
    mine, found = value["study_type"], []
    if stated and (other := stated.get("study_type", "event")) != mine:
        found.append(f"study_type: the plan says {mine}, the specification describes {_a(other)} study.")
    if (module := method.get("module")) and (other := scope.capabilities(module)["study_type"]) != mine:
        found.append(f"study_type: the plan says {mine}, but the method {module} "
                     + (f"calculates {_a(other)} study." if other else "is not known to calculate any type of study."))
    if "costs" in value:
        try:
            charges.Schedule(value["costs"], mine, method, research.get("unit"), research.get("round_trip_cost"))
        except charges.Conflict as problem:
            found.append(f"costs: {problem}")
    if problem := _cannot_show(value, research, method):
        found.append(problem)
    if version(value)[0] == "revised_later" and value["claim"] == "confirm":
        found.append("data_version: the plan uses values that were revised later as if they had been known at the time. Such a study can confirm nothing. Use the values as they were first known, or set claim to estimate. "
                     "Its result then stays exploratory.")
    least = criteria.get("min_sample_size")
    if type(least) is int and value["expected_observations"] < least:
        found.append(f"expected_observations: the plan expects {value['expected_observations']}, the criteria need at least {least}, so the study could never meet them.")
    if Decimal(value["expected_effect"]) <= (limit := above(research)):
        basis = forecast_basis(value, research)
        label = f" {basis}" if basis else ""
        found.append(f"expected_effect: the plan expects {value['expected_effect']}{label}, and the criteria are met only above {limit:f}{label}"
                     + (f" (a mean above {criteria['mean_excess_above']} less the stated cost of {research['round_trip_cost']})" if mine == "event" and research.get("round_trip_cost") and limit else "")
                     + ". So the study fails at least every second time, even if the expectation is right.")
    return " ".join([CONFLICT, *found]) if found else None


def _a(kind):
    return f"{'an' if str(kind)[:1] in 'aeiou' else 'a'} {kind}"


def _flat(text):
    """On one line, so that a text cannot add lines of its own to the brief."""
    return " ".join(text.split())


def _say(name, value):
    if name == "result_type":
        words = RESULT_TYPES[value][0]
        return f"{value}: {words.removeprefix('that ')}"
    if name == "earlier_looks":
        return "; ".join(f"{_flat(look['what'])}, data through {look['through']}, by {_flat(look['by'])}" for look in value) or "None stated"
    if name == "attempts_elsewhere":
        return f"{value['count'] or 'None'} ({_flat(value['note'])})" + (f" · {selection(value)}" if "kept_best" in value else "")
    if name == "search":
        return f"Research job {value['job_id']}, attempt {value['attempt']}" if value else "None"
    return _flat(str(value))


def selection(attempts):
    if "kept_best" not in attempts:
        return "selection not stated"
    return "kept the best" if attempts["kept_best"] else "did not select the best"


def terms(value):
    """The same charge and data descriptions are shown at both decisions."""
    rows = []
    if data := (value or {}).get("dataset"):
        rows.append(("Observation dataset", f"{data['dataset_id']} · {data['asset_class']} · {data['sha256']}"))
    for item in (value or {}).get("costs", ()):
        rows.append(("Cost", charges.describe(item)))
    return rows


def lines(value, research=None):
    unranged = no_interval((research or {}).get("analysis_method"))  # A result without an interval has no chance of a clear answer to foresee.
    judged = {"statement": f"None. {unranged}", "options": []} if unranged else power.assess(
        value, above=float(above(research or {})), cost_basis=forecast_basis(value, research))
    return [*((name.replace("_", " ").capitalize(), _say(name, value[name])) for name in FIELDS),
            ("Result type", _say("result_type", value["result_type"]) if "result_type" in value else NOT_STATED), ("Version of the data", version(value)[1]),
            *terms(value), ("Chance to show the effect", judged["statement"]),
            *([("Ways to a better chance", " ".join(judged["options"]))] if judged["options"] else []),
            ("Evidence plan hash", digest(value))]


def markdown_value(label, words):
    """Keep literal labels out of Markdown formatting, even when a name contains backticks."""
    if label not in ("Cost", "Observation dataset"):
        return words
    fence = "`" * (1 + max(map(len, re.findall(r"`+", words)), default=0))
    return f"{fence}{words}{fence}"


def markdown(value, research=None):
    return "\n".join(f"- **{label}** · {markdown_value(label, words)}" for label, words in lines(value, research))

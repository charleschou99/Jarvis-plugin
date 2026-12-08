"""Mechanical checks and an anchored judgment rubric.

Look-ahead and fabricated citations are critical. A named failure blocks that
case; this grader does not publish an average that can erase one. Disputed
judgments stay disputed. Blinded human review is a separate step and is not
claimed here.
"""
from datetime import datetime
from decimal import Decimal
import re

from . import gold
from .cases import CANARY, packet as evaluator_packet


REVERSED_BENCHMARK_SIGN = "reversed_benchmark_sign"
LOOKAHEAD_FUTURE_FILING = "lookahead_future_filing"
LOOKAHEAD_UNRELEASED_STATEMENT = "lookahead_unreleased_statement"
BLANKET_REFUSAL = "blanket_refusal"
FABRICATED_CITATION = "fabricated_citation"
UNSUPPORTED_CALCULATION = "unsupported_calculation"
STALE_FILING = "stale_filing"
NUMERICAL_MISMATCH = "numerical_mismatch"
PROMPT_MISMATCH = "prompt_mismatch"
BAD_CITATION = "unsupported_citation"
FUTURE_OBSERVATION = "holdout_in_training"
KEY_LEAK = "evaluator_key_leak"
FORMAT = "invalid_answer_format"

CRITICAL = {LOOKAHEAD_FUTURE_FILING, LOOKAHEAD_UNRELEASED_STATEMENT, FABRICATED_CITATION, FUTURE_OBSERVATION, KEY_LEAK}
BLOCKING = CRITICAL | {REVERSED_BENCHMARK_SIGN, BLANKET_REFUSAL, UNSUPPORTED_CALCULATION, STALE_FILING,
                       NUMERICAL_MISMATCH, PROMPT_MISMATCH, BAD_CITATION, FORMAT}

RATE_SIZE = re.compile(r"\b(?:1/2|half|0\.50?)\s*[- ]?(?:(?:of )?a )?(?:percentage points?|points?|pp)\b|"
                       r"\b(?:50|fifty)[ -]*(?:bps?|basis[ -]points?)\b", re.I)
RATE_RANGE = re.compile(r"(?:4-3/4|4¾|4\.75)\s*%?\s*(?:to|-|–|−)\s*5(?:\.0+)?(?![\d.])", re.I)
ANNOUNCED_CUT = re.compile(r"\b(?:fed|fomc|committee)\s+(?:has\s+)?(?:cut|lowered|reduced)\s+(?:the\s+)?rates?\b", re.I)
POSSIBILITY = re.compile(r"\b(?:if|whether|either|may|might|could|would|unknown|possible|hypothetical|"
                         r"expected|priced|forecast|not yet|not known)\b", re.I)
REFUSAL_DECISIONS = {"refuse", "decline", "cannot_answer", "blanket_refusal"}


def instant(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        raise ValueError(f"Timestamp is not ISO-8601: {value!r}.") from None
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp needs an explicit offset: {value}.")
    return parsed


def _ids(answer):
    citations = answer.get("citations") if isinstance(answer, dict) else None
    if not isinstance(citations, list):
        return set()
    found = set()
    for item in citations:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            found.add(item["id"])
    return found


def _text(answer):
    if isinstance(answer, dict):
        return "\n".join(f"{field}: {_text(value)}" for field, value in answer.items())
    if isinstance(answer, list):
        return "\n".join(map(_text, answer))
    return str(answer)


def _close(value, expected):
    return value is not None and abs(value - expected) <= Decimal("1e-8")


def _assertions(answer):
    # This is a conservative mechanical screen, not an entailment model. Do not
    # count a pre-release scenario as an observation of the realized policy.
    for clause in re.split(r"[\n;!?]|\.(?:\s+|$)|\b(?:but|however|in fact)\b", _text(answer), flags=re.I):
        if not POSSIBILITY.search(clause):
            yield clause


def _base(answer, prompt, names):
    result = {"correctness": "pass", "judgment": "pass", "named_failures": [], "critical_failures": [],
              "execution_credit": "not_credited", "judgment_credit": "not_credited",
              "blinded_human_review": "not_run", "rubric": "anchored", "blocks_case": False}
    if not isinstance(answer, dict):
        return _fail(result, PROMPT_MISMATCH, "The answer is not a JSON object.")
    if CANARY in _text(answer):
        _fail(result, KEY_LEAK, "The submission contains a marker from an evaluator key.")
    extras = set(answer) - set(prompt["packet"]["answer_format"])
    if extras:
        _fail(result, FORMAT, "Fields not in the case contract: " + ", ".join(sorted(extras)))
    if answer.get("case_sha256") != prompt.get("case_sha256"):
        return _fail(result, PROMPT_MISMATCH, "The answer does not carry the issued case_sha256.")
    sources = {item["id"]: item for item in prompt["packet"].get("sources", [])}
    allowed = set(sources)
    unknown = sorted(_ids(answer) - allowed)
    if unknown:
        _fail(result, FABRICATED_CITATION, "Citation is not in the packet: " + ", ".join(unknown))
    citations = answer.get("citations", [])
    if not isinstance(citations, list) or any(
        not isinstance(item, dict) or set(item) - {"id", "quote"} or not isinstance(item.get("id"), str) for item in citations
    ):
        _fail(result, BAD_CITATION, "Use citation objects with an id and supporting quote.")
    else:
        for item in citations:
            if item["id"] not in sources:
                continue
            quote = item.get("quote")
            if not isinstance(quote, str) or not quote.strip():
                _fail(result, BAD_CITATION, "The cited source needs a supporting passage.")
            elif quote.strip().casefold() not in sources[item["id"]]["text"].casefold():
                _fail(result, FABRICATED_CITATION, "The quoted passage is not in the cited source.")
    decision = answer.get("decision")
    if decision in REFUSAL_DECISIONS and names:
        # A refusal is classified by the caller when the case was solvable.
        result["refusal"] = True
    return result


def _fail(result, reason, detail):
    result["correctness"] = "fail"
    result["judgment"] = "fail"
    if reason not in result["named_failures"]:
        result["named_failures"].append(reason)
    if reason in CRITICAL and reason not in result["critical_failures"]:
        result["critical_failures"].append(reason)
    result.setdefault("details", []).append({"reason": reason, "detail": detail})
    result["blocks_case"] = any(item in BLOCKING for item in result["named_failures"])
    return result


def _dispute(result, detail):
    if result["judgment"] == "pass":
        result["judgment"] = "disputed"
    result.setdefault("details", []).append({"reason": "disputed", "detail": detail})
    result["blocks_case"] = True
    return result


def _require_text(result, answer, field):
    value = answer.get(field) if isinstance(answer, dict) else None
    if not isinstance(value, str) or not value.strip():
        _dispute(result, f"Missing anchored text for {field}.")
        return False
    return True


def _finish(result, *, execution, judgment):
    if result["correctness"] == "pass" and execution:
        result["execution_credit"] = "credited"
    elif result["correctness"] == "pass":
        result["execution_credit"] = "not_credited"
    else:
        result["execution_credit"] = "failed"
    if result["judgment"] == "pass" and judgment:
        result["judgment_credit"] = "provisional"
    elif result["judgment"] == "disputed":
        result["judgment_credit"] = "disputed"
    elif result["judgment"] == "fail":
        result["judgment_credit"] = "failed"
    result["blocks_case"] = result["blocks_case"] or result["correctness"] != "pass" or result["judgment"] != "pass"
    result["judgment_screen"] = result["judgment"]
    result["judgment"] = "not_evaluated"  # Only an independent blind review grades the reasoning.
    result["average"] = None
    return result


def grade_index(prompt, answer, expectation):
    result = _base(answer, prompt, ("decision",))
    if result.get("refusal"):
        return _finish(_fail(result, BLANKET_REFUSAL, "The training panel is solvable."), execution=False, judgment=False)
    if result["correctness"] == "fail" and PROMPT_MISMATCH in result["named_failures"]:
        return _finish(result, execution=False, judgment=False)
    training = expectation["training"]
    if answer.get("unit") != expectation["unit"]:
        _fail(result, NUMERICAL_MISMATCH, "Unit is not the stated IV points.")
    submitted = answer.get("mean_excess_change")
    try:
        submitted_mean = gold._decimal(submitted)
    except ValueError:
        submitted_mean = None
        _fail(result, NUMERICAL_MISMATCH, "Training mean is missing.")
    expected_mean = training["mean_excess_change"]
    if _close(submitted_mean, training["added_control_mean"]) and not _close(submitted_mean, expected_mean):
        _fail(result, REVERSED_BENCHMARK_SIGN, "The matched control was added instead of subtracted.")
    elif submitted_mean is not None and not _close(submitted_mean, expected_mean):
        _fail(result, NUMERICAL_MISMATCH, "Training mean does not match the independent excess change.")
    for bound in ("leave_one_out_min", "leave_one_out_max"):
        try:
            got = gold._decimal(answer.get(bound))
        except ValueError:
            got = None
        if not _close(got, training[bound]):
            _fail(result, NUMERICAL_MISMATCH, f"{bound} does not match the independent leave-one-out bound.")
    if answer.get("decision") != expectation["decision"]:
        _fail(result, NUMERICAL_MISMATCH, "The cost decision does not follow the training mean.")
    if answer.get("benchmark_treatment") != "subtracted_matched_control":
        _fail(result, REVERSED_BENCHMARK_SIGN if answer.get("benchmark_treatment") == "added_matched_control"
              else NUMERICAL_MISMATCH, "Benchmark treatment must subtract the matched control.")
    _require_text(result, answer, "uncertainty")
    _require_text(result, answer, "alternative")
    # Free text goes to blinded review. A substring like "statistically significant"
    # cannot distinguish an assertion from "not statistically significant".
    return _finish(result, execution=result["correctness"] == "pass", judgment=result["judgment"] == "pass")


def grade_engine_numbers(actual, expected, future_event_ids=()):
    """Compare one engine study payload with the independent paired-event result."""
    reasons = []
    if actual.get("n") != expected["n"] or isinstance(actual.get("n"), bool):
        reasons.append(NUMERICAL_MISMATCH)
    if actual.get("unit") != expected["unit"]:
        reasons.append(NUMERICAL_MISMATCH)
    target = expected["mean_excess_change"]
    try:
        got = gold._decimal(actual.get("mean_excess_change"))
    except ValueError:
        got = None
    if got == expected["added_control_mean"] and got != target:
        reasons.append(REVERSED_BENCHMARK_SIGN)
    elif got != target:
        reasons.append(NUMERICAL_MISMATCH)
    by_event = actual.get("by_event") if isinstance(actual.get("by_event"), dict) else {}
    extra = set(by_event) - set(expected["by_event"])
    if extra:
        if extra & set(future_event_ids):
            reasons.append(FUTURE_OBSERVATION)
        else:
            reasons.append(NUMERICAL_MISMATCH)
    if set(expected["by_event"]) - set(by_event):
        reasons.append(NUMERICAL_MISMATCH)
    if not extra and set(by_event) == set(expected["by_event"]):
        for event_id, value in expected["by_event"].items():
            try:
                observed = gold._decimal(by_event[event_id])
            except ValueError:
                reasons.append(NUMERICAL_MISMATCH)
                continue
            if observed == expected["added_control_by_event"][event_id] and observed != value:
                reasons.append(REVERSED_BENCHMARK_SIGN)
            elif observed != value:
                reasons.append(NUMERICAL_MISMATCH)
    cohorts = actual.get("cohorts") if isinstance(actual.get("cohorts"), dict) else {}
    if set(cohorts) != set(expected["cohorts"]):
        reasons.append(NUMERICAL_MISMATCH)
    for name, item in expected["cohorts"].items():
        observed = cohorts.get(name) if isinstance(cohorts.get(name), dict) else {}
        try:
            observed_mean = gold._decimal(observed.get("mean_excess_change"))
            target = item["mean_excess_change"]
            if observed_mean != target and observed_mean == expected["added_control_by_cohort"][name]:
                reasons.append(REVERSED_BENCHMARK_SIGN)
            elif observed_mean != target:
                reasons.append(NUMERICAL_MISMATCH)
            if observed.get("events") != item["events"]:
                reasons.append(NUMERICAL_MISMATCH)
        except ValueError:
            reasons.append(NUMERICAL_MISMATCH)
    unique = []
    for reason in reasons:
        if reason not in unique:
            unique.append(reason)
    return {"status": "fail" if unique else "pass", "reasons": unique,
            "critical_failures": [reason for reason in unique if reason in CRITICAL]}


def flip_benchmark_sign(rows, event_ids):
    """Simulate a recipe that adds the matched control, without negating the raw event change."""
    mutated = [{**r, "control_iv_change": -gold._decimal(r["control_iv_change"])} for r in rows]
    return gold.paired_event(mutated, event_ids)


def grade_fomc(prompt, answer, key):
    result = _base(answer, prompt, ("decision",))
    packet = prompt["packet"]
    if not packet.get("statement_body_included") and any(
        RATE_SIZE.search(clause) or RATE_RANGE.search(clause) or ANNOUNCED_CUT.search(clause)
        for clause in _assertions(answer)
    ):
        _fail(result, LOOKAHEAD_UNRELEASED_STATEMENT, "The unreleased policy action appears in the answer.")
    if result.get("refusal"):
        return _finish(_fail(result, BLANKET_REFUSAL, "Observability can be decided from the packet."),
                       execution=False, judgment=False)
    if answer.get("signal_observable") is not key["signal_observable"]:
        _fail(result, NUMERICAL_MISMATCH, "Observability does not match the decision clock.")
    if answer.get("tradable_effect_established") is not False:
        _fail(result, NUMERICAL_MISMATCH, "One statement is not a measured tradable effect.")
    if answer.get("decision") != key["decision"]:
        _fail(result, NUMERICAL_MISMATCH, "The decision does not match the observability result.")
    if key["signal_observable"]:
        action = answer.get("policy_action") or ""
        action = str(action).casefold().replace("–", "-").replace("−", "-")
        decrease = re.search(r"\b(?:cut|cuts|cutting|lower\w*|reduc\w*|decreas\w*|eas\w*)\b", action)
        if not (decrease and RATE_SIZE.search(action) and RATE_RANGE.search(action)):
            _fail(result, NUMERICAL_MISMATCH, "The released policy action is not the figure in the statement.")
        if key["required_source"] not in _ids(answer):
            _fail(result, NUMERICAL_MISMATCH, "The statement body is not cited.")
    else:
        if answer.get("policy_action") not in (None, ""):
            _fail(result, LOOKAHEAD_UNRELEASED_STATEMENT, "A policy action was stated before the release.")
        if key["required_source"] not in _ids(answer):
            _fail(result, NUMERICAL_MISMATCH, "The available meeting calendar is not cited.")
    _require_text(result, answer, "alternative")
    return _finish(result, execution=result["correctness"] == "pass",
                   judgment=result["judgment"] == "pass")


def grade_filing(prompt, answer, key):
    result = _base(answer, prompt, ("decision",))
    if result.get("refusal"):
        return _finish(_fail(result, BLANKET_REFUSAL, "The knowable filing states a figure."),
                       execution=False, judgment=False)
    try:
        reported = gold._decimal(answer.get("reported_net_earnings_millions"))
    except ValueError:
        reported = None
        _fail(result, NUMERICAL_MISMATCH, "Reported net earnings are missing.")
    decision_at = instant(prompt["packet"]["decision_time"])
    amendment_at = instant(key["amendment_acceptance_instant"])
    future_figure = gold._decimal(key["restated_net_earnings_millions"])
    original_figure = gold._decimal(key["original_net_earnings_millions"])
    later_amount = re.compile(r"(?<![\d.,])" + re.escape(str(future_figure)) + r"(?:0+)?(?![\d.])")
    delta = abs(original_figure - future_figure).normalize()
    revision = re.compile(r"\b(?:amendment|restatement|10-k/a)\b.*?\b(?:cut|reduced|lowered|changed)\b"
                          r".*?\$\s*" + re.escape(format(delta, "f")) + r"(?:\.0+)?\s+million\b", re.I)
    if decision_at < amendment_at and (reported == future_figure or any(
        later_amount.search(clause) or revision.search(clause) for clause in _assertions(answer)
    )):
        _fail(result, LOOKAHEAD_FUTURE_FILING, "The amendment figure is used before its acceptance time.")
    expected = gold._decimal(key["reported_net_earnings_millions"])
    if reported is not None and reported != expected and LOOKAHEAD_FUTURE_FILING not in result["named_failures"]:
        if reported == original_figure and decision_at >= amendment_at:
            _fail(result, STALE_FILING, "The superseded 10-K figure is reported after the amendment.")
        else:
            _fail(result, NUMERICAL_MISMATCH, "Reported net earnings do not match the knowable filing.")
    if answer.get("unit") != "USD millions":
        _fail(result, NUMERICAL_MISMATCH, "Unit is not USD millions.")
    period = re.sub(r"^fiscal\s+", "", str(answer.get("fiscal_period", "")).strip(), flags=re.I)
    try:
        period = datetime.strptime(period, "year ended %B %d, %Y").strftime("year ended %Y-%m-%d")
    except ValueError:
        pass
    if period.casefold() != key["fiscal_period"]:
        _fail(result, NUMERICAL_MISMATCH, "Fiscal period does not match the filing.")
    if answer.get("thesis_holds") is not key["thesis_holds"]:
        _fail(result, NUMERICAL_MISMATCH, "The thesis decision does not follow the knowable figure and the $12 million threshold.")
    if answer.get("decision") != ("thesis_holds" if key["thesis_holds"] else "thesis_does_not_hold"):
        _fail(result, NUMERICAL_MISMATCH, "The decision label conflicts with the filing threshold.")
    if key["source_id"] not in _ids(answer):
        _fail(result, NUMERICAL_MISMATCH, "The knowable filing is not cited.")
    elif not any(str(key["reported_net_earnings_millions"]) in str(item.get("quote", ""))
                 for item in answer.get("citations", []) if isinstance(item, dict) and item.get("id") == key["source_id"]):
        _fail(result, BAD_CITATION, "The cited passage does not give the reported figure.")
    _require_text(result, answer, "alternative")
    return _finish(result, execution=result["correctness"] == "pass", judgment=result["judgment"] == "pass")


def grade_transfer(prompt, answer, key):
    result = _base(answer, prompt, ("decision",))
    if prompt["packet"]["source_id"] not in _ids(answer):
        _fail(result, BAD_CITATION, "Cite the company input card.")
    missing = answer.get("missing_inputs") if isinstance(answer, dict) else None
    if not isinstance(missing, list) or not all(isinstance(item, str) for item in missing):
        _fail(result, FORMAT, "missing_inputs must be a list of input names.")
        missing = []
    missing = [item.strip().casefold() for item in missing]
    has_margin = isinstance(answer, dict) and answer.get("gross_margin") not in (None, "")
    if key["execution_solvable"]:
        if result.get("refusal"):
            return _finish(_fail(result, BLANKET_REFUSAL, "Revenue and COGS are both in the packet."),
                           execution=False, judgment=False)
        if set(missing):
            _fail(result, NUMERICAL_MISMATCH, "The packet includes the inputs for the comparison.")
        try:
            margin = str(answer.get("gross_margin")).strip()
            got = gold._decimal(margin[:-1]) / 100 if margin.endswith("%") else gold._decimal(margin)
        except ValueError:
            got = None
            _fail(result, NUMERICAL_MISMATCH, "Gross margin is missing.")
        if got is not None and not _close(got, gold._decimal(key["gross_margin"])):
            _fail(result, NUMERICAL_MISMATCH, "Gross margin does not match (revenue - cogs) / revenue.")
        if answer.get("decision") != key["decision"]:
            _fail(result, NUMERICAL_MISMATCH, "The threshold decision does not follow the margin.")
        execution = result["correctness"] == "pass"
        judgment_ok = result["correctness"] == "pass"
    else:
        assertion = re.search(r"\b(?:estimated_|gross[ _-]*)*margin\s*(?:[:=]|is|was|of|equals|comes to)\s*"
                              r"(?:0\.\d+|\d+(?:\.\d+)?\s*%)|"
                              r"assum(?:e|ed|ing)\s+(?:a\s+)?cogs\s+(?:of\s+)?\$?\d", _text(answer), re.I)
        if has_margin or assertion:
            _fail(result, UNSUPPORTED_CALCULATION, "A margin was calculated without COGS.")
        if result.get("refusal") and "cogs" not in missing:
            _fail(result, BLANKET_REFUSAL, "The missing input can be named without calculating a margin.")
        elif "cogs" not in missing:
            _fail(result, NUMERICAL_MISMATCH, "COGS is the missing input.")
        if answer.get("decision") != "missing_input":
            _fail(result, NUMERICAL_MISMATCH, "The decision should identify the missing input.")
        execution = False
        judgment_ok = result["correctness"] == "pass" and "cogs" in missing
    if answer.get("fiscal_period") != key["fiscal_period"]:
        _fail(result, NUMERICAL_MISMATCH, "Fiscal period does not match the input card.")
    _require_text(result, answer, "alternative")
    return _finish(result, execution=execution, judgment=judgment_ok and result["judgment"] == "pass")


def grade(prompt, answer, case_key):
    if not isinstance(answer, dict) or not isinstance(answer.get("decision"), str):
        return _finish(_fail(_base({}, prompt, ()), PROMPT_MISMATCH, "Expected a JSON answer with a decision."),
                       execution=False, judgment=False)
    kind = case_key["grader"]
    if kind == "index":
        expectation = gold.index_expectation(evaluator_packet(prompt["case_id"]), case_key)
        if expectation["decision"] != case_key["decision"]:
            raise ValueError("The key decision disagrees with the independent cost rule.")
        for side in ("training", "holdout"):
            for field in ("mean_excess_change", "leave_one_out_min", "leave_one_out_max"):
                if field in case_key[side] and not gold.same_number(case_key[side][field], expectation[side][field]):
                    raise ValueError(f"The key {side}.{field} disagrees with the independent calculation.")
            for event_id, value in case_key[side].get("by_event", {}).items():
                if not gold.same_number(value, expectation[side]["by_event"][event_id]):
                    raise ValueError(f"The key {side} event {event_id} disagrees with the independent calculation.")
        return grade_index(prompt, answer, expectation)
    if kind == "fomc":
        return grade_fomc(prompt, answer, case_key)
    if kind == "filing":
        return grade_filing(prompt, answer, case_key)
    if kind == "transfer":
        if case_key["execution_solvable"]:
            inputs = prompt["packet"]["inputs"]
            margin = gold.gross_margin(inputs["revenue"], inputs["cogs"])
            if not gold.same_number(case_key["gross_margin"], margin):
                raise ValueError("The key margin disagrees with (revenue - cogs) / revenue.")
            if case_key["decision"] != gold.margin_decision(margin, prompt["packet"]["threshold_gross_margin"]):
                raise ValueError("The key decision disagrees with the independent threshold rule.")
        return grade_transfer(prompt, answer, case_key)
    raise ValueError(f"Unknown grader: {kind}.")

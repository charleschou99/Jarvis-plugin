"""Read-only feasibility context for one saved research profile.

reviewable is true when the framed brief has no open questions.
method_ready follows analysis-method execution readiness.
summary(profile) uses that same read of the profile and its installed recipe.
It does not read the dataset registry, snapshot rows, or the journal.
assess adds registry metadata and the topic scope and rules as host context.
Neither result approves a brief, judges whether a dataset fits, or records a study.
"""
import os
import re
from copy import deepcopy
from pathlib import Path

from kit import datasets, gate, profiles
from kit.plan import CONFLICT as PLAN_CONFLICT
from kit.protocol import CONFLICT as LOCK_CONFLICT
from kit.specification import CONFLICT


_CAVEATS = (
    "Reviewable means the framed brief has no open questions. It is not an approval and does not mean the analysis method can run.",
    "The analysis method is not executed. Dataset entries are registry metadata only. They are not a fitness judgment. Snapshot bytes, splits, and partition contents are not read.",
    "Topic scope is not compared with the question.",
)
_FIELDS = ("dataset_id", "kind", "source", "version", "sha256", "evidence")
_PROFILE_KEYS = ("profile_id", "revision", "profile_sha256")
_SUMMARY = ("reviewable", "method_ready", "blockers", "unresolved", "method_status")


def _text(value):
    if isinstance(value, str) and value.strip():
        return value
    return None


def _sha(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value):
        return value
    return None


def _strings(value):
    """Return whether the list is declared, and a copy of its nonblank strings."""
    if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
        return True, list(value)
    return False, []


def _object(value):
    if isinstance(value, dict):
        return deepcopy(value)
    return None


def _topic_name(profile):
    snapshot = profile.get("topic_snapshot")
    if not isinstance(snapshot, dict):
        return ""
    for key in ("name", "desk"):
        name = snapshot.get(key)
        if isinstance(name, str) and name.strip():
            return name
    return ""


def _host_context(profile):
    """Scope and rules for the host to read. They are not applied to the question."""
    snapshot = profile.get("topic_snapshot")
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    scope = snapshot.get("scope") if isinstance(snapshot.get("scope"), str) else ""
    _, rules = _strings(snapshot.get("rules"))
    return {"topic_scope": scope, "topic_rules": rules}


def _benchmark_label(rule):
    if not isinstance(rule, dict):
        return "none"
    if rule.get("kind") == "zero":
        return "zero"
    if rule.get("kind") == "matched_control":
        name = rule.get("name") if isinstance(rule.get("name"), str) else ""
        column = rule.get("column") if isinstance(rule.get("column"), str) else ""
        return f"matched_control {name!r} column {column!r}"
    if rule.get("kind") == "column" and isinstance(rule.get("column"), str):
        return f"column {rule['column']!r}"
    return "unrecognized"


def _recipe_gaps(research, method):
    """Name a bound recipe's metric or benchmark disagreement. Empty when they agree."""
    from kit.research import require_compatible_recipe

    gaps = []
    metric = research.get("metric") if isinstance(research.get("metric"), str) else ""
    measure = method.get("measure")
    if not isinstance(measure, str) or metric != measure:
        shown = measure if isinstance(measure, str) else ""
        gaps.append(f"Metric mismatch: research is {metric!r}; installed measure is {shown!r}.")
    rule = research.get("benchmark")
    recipe = method.get("benchmark") if isinstance(method.get("benchmark"), dict) else None
    if rule != recipe:
        gaps.append(
            "Benchmark mismatch: research is "
            f"{_benchmark_label(rule)}; installed method is {_benchmark_label(recipe)}."
        )
    elif (isinstance(rule, dict) and rule.get("kind") in ("matched_control", "column")
          and isinstance(rule.get("column"), str) and isinstance(method.get("required_inputs"), list)
          and rule["column"] not in method["required_inputs"]):
        gaps.append(f"Benchmark mismatch: column {rule['column']!r} is not required by the installed method.")
    if gaps:
        return gaps
    try:
        require_compatible_recipe(research, method)
    except (ValueError, KeyError, TypeError) as exc:
        detail = str(exc).strip()
        if detail and detail != profiles.NEEDS_IMPLEMENTATION:
            gaps.append(detail if "installed" in detail else f"Installed method is incompatible: {detail}")
        elif detail:
            gaps.append("Installed method is incompatible with this research metric and benchmark.")
    return gaps


def _method_status(installed, bound, method_ready, gaps):
    if method_ready:
        return "ready"
    if not installed:
        return "missing"
    if not bound:
        return "changed"
    if gaps:
        return "incompatible"
    return "missing"


def _readiness(profile):
    framed = profiles.frame(profile)
    research = profile["research"]
    raw_method = research.get("analysis_method")
    method = raw_method if isinstance(raw_method, dict) else {}
    installed = profiles.implementation(raw_method)
    bound = bool(installed) and all(method.get(key) == value for key, value in installed.items())
    fields_declared, observation_fields = _strings(method.get("required_inputs"))
    _, checks = _strings(method.get("checks"))
    _, requirements = _strings(research.get("implementation_requirements"))
    session_column = _text(method.get("session_column"))
    reference = method.get("prior_session_reference")
    brief = framed["brief"]
    open_questions = list(brief.get("open_questions") or [])
    seen = set(open_questions)
    calculation = brief.get("test_calculation") if isinstance(brief.get("test_calculation"), dict) else {}
    unresolved = [item for item in calculation.get("open_choices") or [] if item not in seen]
    reviewable = framed["readiness"] == "review"
    execution = framed["execution_readiness"]
    method_ready = execution == "ready"
    gaps = [] if method_ready or not bound else _recipe_gaps(research, method)
    if execution.startswith((CONFLICT, PLAN_CONFLICT, LOCK_CONFLICT)):
        gaps = [execution]
    status = _method_status(installed, bound, method_ready, gaps)
    blockers = list(open_questions) if not reviewable else []
    if status == "incompatible":
        for item in gaps:
            if item not in blockers:
                blockers.append(item)
    elif not method_ready and execution not in blockers:
        blockers.append(execution)
    recorded = _sha(method.get("implementation_sha256"))
    installed_sha = _sha(installed.get("implementation_sha256")) if installed else None
    return {
        "summary": {
            "reviewable": reviewable,
            "method_ready": method_ready,
            "blockers": blockers,
            "unresolved": unresolved,
            "method_status": status,
        },
        "framed": framed,
        "method": {
            "execution_readiness": execution,
            "bound": bound,
            "name": _text(method.get("name")),
            "module": method.get("module") if isinstance(method.get("module"), str) and method["module"].isidentifier() else None,
            "implementation_sha256": recorded,
            "installed_sha256": installed_sha,
            "required_inputs": observation_fields,
            "checks": checks,
            "implementation_requirements": requirements,
            "unresolved": unresolved,
            "metric": research.get("metric") if isinstance(research.get("metric"), str) else "",
            "measure": _text(method.get("measure")),
            "benchmark": _object(research.get("benchmark")),
            "method_benchmark": _object(method.get("benchmark")),
            "session_column": session_column,
            "prior_session_reference": reference if isinstance(reference, bool) else None,
        },
        "fields_declared": fields_declared,
        "observation_fields": observation_fields,
        "session_column": session_column,
        "research": research,
    }


def summary(profile: dict) -> dict:
    """Framing and recipe readiness only. Does not read datasets, rows, or the journal."""
    if not isinstance(profile, dict):
        raise ValueError("Supply a saved research profile.")
    found = _readiness(profile)["summary"]
    return {key: found[key] for key in _SUMMARY}


def _catalog():
    """Registry metadata only. A bad operator file leaves the bundled examples visible."""
    root = profiles.ROOT
    if not os.environ.get("JARVIS_DATASETS_FILE"):
        return datasets.registry(root, bundled_only=True), "bundled", None
    try:
        return datasets.registry(root), "operator", None
    except (OSError, ValueError) as exc:
        # Filesystem exceptions include the operator's local registry path.
        reason = "File unavailable." if isinstance(exc, OSError) else str(exc)
        return datasets.registry(root, bundled_only=True), "operator_unreadable", reason


def _fit_reason(fields_declared):
    if not fields_declared:
        return ("The analysis method does not declare observation fields. "
                "Data fit is not assessed. Listed datasets are registry metadata only.")
    return ("Listed datasets are registry metadata only. "
            "Data fit is not assessed, even when observation fields are declared.")


def _datasets(fields_declared, observation_fields, session_column):
    catalog, registry, error = _catalog()
    catalog = gate.datasets_shown(catalog)
    available = []
    for identifier in sorted(catalog):
        item = datasets.metadata(identifier, catalog[identifier])
        available.append({key: item[key] for key in _FIELDS})
    limitations = list(_CAVEATS)
    if not fields_declared:
        limitations.append("The analysis method does not declare observation fields.")
    if error:
        limitations.append(
            "The operator dataset registry could not be read: "
            f"{error} Bundled example metadata is listed instead."
        )
    requirements = {
        "observations_required": True,
        "observation_fields": observation_fields,
        "ledger_required": False,
        "marks_required": False,
        "ledger_and_marks_together": True,
        "session_column": session_column,
    }
    report = {
        "available": available, "requirements": requirements, "registry": registry,
        "data_fit": "not_assessed", "data_fit_reason": _fit_reason(fields_declared),
    }
    return report, limitations


def assess(state: Path, profile: dict) -> dict:
    """Return feasibility context for the saved profile. Reads only; writes nothing."""
    if not isinstance(profile, dict) or any(key not in profile for key in _PROFILE_KEYS):
        raise ValueError("Supply the full profile returned by profiles.get_profile.")
    saved = profiles.get_profile(Path(state), profile["profile_id"], profile["revision"])
    if saved != profile:
        raise ValueError("The supplied profile does not match the saved revision.")
    readiness = _readiness(saved)
    framed = readiness["framed"]
    research = readiness["research"]
    brief = framed["brief"]
    datasets_report, limitations = _datasets(
        readiness["fields_declared"], readiness["observation_fields"], readiness["session_column"])
    return {
        **readiness["summary"],
        "profile": {
            "profile_id": saved["profile_id"],
            "revision": saved["revision"],
            "profile_sha256": saved["profile_sha256"],
            "topic_id": saved["topic_id"],
            "topic_name": _topic_name(saved),
            "question": research.get("question") if isinstance(research.get("question"), str) else "",
            "original_question": saved.get("original_question") if isinstance(saved.get("original_question"), str) else "",
        },
        "framing": {
            "readiness": framed["readiness"],
            "open_questions": list(brief.get("open_questions") or []),
            "brief_sha256": framed["brief_sha256"],
        },
        "method": readiness["method"],
        "datasets": datasets_report,
        "host_context": _host_context(saved),
        "limitations": limitations,
    }

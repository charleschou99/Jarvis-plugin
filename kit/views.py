"""Read-only research evidence for an MCP Apps view.

Public entry points for server wiring:

    view_html() -> str
    build_view(state, *, profile_id=None, run_ids=None, view="auto", query=None) -> dict
    build_custom_spec(records, *, view="auto", unit=None, round_trip_cost=None,
                      declared_cohorts=None, horizons=None) -> dict

``build_view`` reads the state directory only: the journal, outcome index,
interpretations, saved profiles, and daily notes. It does not create files,
run a study, or change approvals. It never reads benchmark packets or colleague modules.
"""
import copy
import json
import re
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from fractions import Fraction
from itertools import groupby
from pathlib import Path

from . import checks, gate, interpretations, plan, profiles, specification
from .store import Journal, loads
from .study import number

ROOT = Path(__file__).resolve().parents[1]
VIEW_RESOURCE_URI = "ui://jarvis/research-view.html"
VIEW_MIME_TYPE = "text/html;profile=mcp-app"
VIEW_KINDS = (
    "auto",
    "generic_metrics",
    "historical_comparison",
    "cohort_breakdown",
    "idea_card",
    "event_study",
    "sensitivity",
    "pnl_drawdown",
)
AUTHORITY_NOTE = "Read-only evidence view. Charts and summaries confer no approval or execution authority."
DISPLAY_NOTE = "Display only. Charts and views confer no approval or execution authority."
PRELIMINARY_HEADLINE = "Preliminary evidence — untested idea (no verified study run)"
WITHDRAWN_HEADLINE = "No usable evidence — this idea was studied, and that study is not in good standing"
_PANELS = {
    "generic_metrics": "GenericMetrics",
    "historical_comparison": "HistoricalComparison",
    "cohort_breakdown": "CohortBreakdown",
    "event_study": "EventStudy",
    "sensitivity": "SensitivityChart",
    "pnl_drawdown": "PnlDrawdown",
    "idea_card": "IdeaCard",
}


def view_html() -> str:
    """Return the self-contained MCP Apps document."""
    return (ROOT / "ui_assets" / "research_view.html").read_text(encoding="utf-8")


def build_view(state, *, profile_id=None, run_ids=None, view="auto", query=None) -> dict:
    """Project verified study evidence into a read-only view payload.

    Missing or unverified runs stay in ``runs`` with an explicit evidence status.
    Their magnitudes are not plotted.
    """
    _require_view(view)
    requested = _require_run_ids(run_ids)
    warnings = []
    recalled = interpretations.recall(state, profile_id=profile_id, query=query)
    # Jarvis gives no such ID. The check of every number in the text would take it for a number and stop the view.
    whole = [item for item in recalled["findings"] if not str(item.get("run_id")).isdecimal() or len(str(item["run_id"])) == 32]
    if len(whole) < len(recalled["findings"]):
        warnings.append("A study whose ID is damaged is left out.")
    findings = _select_findings(whole, requested, profile_id, warnings)
    status, profile = _context(state, profile_id, recalled, findings)
    active_profile = profile_id or (profile or {}).get("profile_id") or (status or {}).get("profile_id")
    priority = _priority(state, active_profile)
    models = _models_from_findings(state, findings, warnings)
    # A previously available chart may have lost its only series. Give the reason instead of an unavailable-view error.
    if (view == "generic_metrics" and not any(model["plot"] for model in models)
            and any((item.get("shows") or "").startswith(plan.COSTS_UNVERIFIED) for item in findings)):
        view = "idea_card"
    return _assemble(models, view=view, profile=profile, status=status, priority=priority, warnings=warnings, stored_rows=True)


def build_custom_spec(records, *, view="auto", unit=None, round_trip_cost=None,
                      declared_cohorts=None, horizons=None) -> dict:
    """Build the same payload from structured records, without touching a journal.

    Use this for observations a saved study cannot store: a missing value, an
    exact zero, a negative excess, or a horizon with zero eligible events.
    ``evidence_status`` other than ``verified`` is reported and not plotted.
    """
    _require_view(view)
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, (list, tuple)):
        raise ValueError("records must be a list of view records.")
    warnings = []
    models = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            raise ValueError("Each view record must be an object.")
        models.append(_model_from_record(record, index, unit, round_trip_cost, declared_cohorts, horizons, warnings))
    return _assemble(models, view=view, profile=None, status=None, priority=None, warnings=warnings, stored_rows=False)


def _require_view(view):
    if view not in VIEW_KINDS:
        names = ", ".join(VIEW_KINDS)
        raise ValueError(f"Unknown view {view!r}. Expected one of: {names}.")


def _require_run_ids(run_ids):
    if run_ids is None:
        return None
    if isinstance(run_ids, str) or not isinstance(run_ids, (list, tuple)):
        raise ValueError("run_ids must be a list of run ID strings.")
    found = []
    for run_id in run_ids:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_ids must be a list of run ID strings.")
        if run_id in found:
            raise ValueError(f"run_id {run_id} was requested more than once.")
        found.append(run_id)
    return found


def _select_findings(findings, requested, profile_id, warnings):
    findings = list(findings)
    if requested is not None:
        by_id = {item.get("run_id"): item for item in findings}
        ordered = []
        for run_id in requested:
            if run_id in by_id:
                ordered.append(by_id[run_id])
            else:
                ordered.append({
                    "run_id": run_id,
                    "created": "",
                    "profile_id": profile_id,
                    "evidence_status": "missing",
                    "result": None,
                })
                warnings.append(f"Run {run_id} is {gate.limited('missing', 'missing or not available to this request')}. No values were plotted for it.")
        return ordered
    return sorted(findings, key=lambda item: (item.get("created") or "", item.get("run_id") or ""))


def _verified_result(finding):
    result = finding.get("result")
    return (finding.get("evidence_status") == "verified" and isinstance(result, dict)
            and (isinstance(result.get("mean_excess_change"), str)
                 or isinstance(result.get("metrics"), list)))


def _not_plotted(finding, status):
    message = f"Run {finding.get('run_id')} has evidence_status {status} and is not plotted as a verified result."
    reason = finding.get("evidence_reason")
    if isinstance(reason, str) and reason.strip():
        message = f"{message} {reason.strip()}"
    return message


def _context(state, profile_id, recalled, findings):
    statuses = list(recalled.get("profiles") or [])
    identity = profile_id
    if identity is None:
        identities = [item.get("profile_id") for item in findings if item.get("profile_id")]
        identity = identities[-1] if len(set(identities)) == 1 else None
    status = next((item for item in statuses if item.get("profile_id") == identity), None)
    if status is None and len(statuses) == 1 and profile_id is None:
        status = statuses[0]
        identity = status.get("profile_id")
    profile = None
    if identity:
        try:
            profile = profiles.get_profile(state, identity)
        except (ValueError, OSError, KeyError):
            profile = None
    return status, profile


def _priority(state, profile_id):
    if not profile_id:
        return None
    from daily.memory import notes
    for note in notes(state):
        if note.get("profile_id") == profile_id and note.get("kind") == "priority" and note.get("key") == "priority":
            return note.get("value")
    return None


def _models_from_findings(state, findings, warnings):
    models = []
    for finding in findings:
        status = finding.get("evidence_status") or "missing"
        if not _verified_result(finding):
            if not any(finding.get("run_id") and finding["run_id"] in warning for warning in warnings):
                warnings.append(_not_plotted(finding, status))
            models.append(_unplotted(finding))
            continue
        try:
            source = _load_one_input(state, finding["run_id"])
            if isinstance(finding["result"].get("metrics"), list):
                generic = _generic_projection(finding, source)
                model = _unplotted(finding)
                model.update(plot=True, generic=generic, audit_input={**source, "stored_result": finding["result"]})
                model["summary"] = _summary(finding, mean=None, n=generic["n"], unit=None, cost=None, clears=None, plotted=True)
                models.append(model)
                continue
            measured = measure(source["rows"], source["method"], strict=True)
            _require_same(measured, finding["result"], finding["run_id"])
            unit = finding["result"].get("unit") or finding.get("unit")
            _apply_unit(measured, unit)
            pnl = _pnl_view(finding["result"].get("pnl"), source.get("marks"))
        except (ValueError, KeyError, TypeError, AttributeError, json.JSONDecodeError, ArithmeticError) as exc:
            reason = str(exc).strip() or "The stored rows could not be recomputed."
            warnings.append(f"Run {finding.get('run_id')} is not plotted: {reason}")
            downgraded = dict(finding)
            downgraded["evidence_status"] = "unverifiable"
            downgraded["evidence_reason"] = reason
            downgraded["result"] = None
            models.append(_unplotted(downgraded))
            continue
        model = _plotted(finding, measured, pnl)
        model["audit_input"] = {
            "rows": source["rows"],
            "method": source["method"],
            "marks": source.get("marks"),
            "ledger": source.get("ledger"),
            "stored_result": finding["result"],
        }
        models.append(model)
    return models


def _load_one_input(state, run_id):
    if not (Path(state) / "journal.sqlite3").is_file():
        raise ValueError(f"Verified run {run_id} cannot be read because journal.sqlite3 is unavailable.")
    db = Journal.reader(state)
    try:
        gate.record(run_id)
        run = db.get(run_id)
        payload = run.get("input") or {}
        if gate.current():
            gate.rows(*(item["dataset_id"] for item in (payload.get("input_provenance") or {}).values()))
        rows = payload.get("rows")
        if not isinstance(rows, list) or not rows:
            raise ValueError(f"Verified run {run_id} has no observation rows.")
        marks = payload.get("marks")
        ledger = payload.get("ledger")
        return {
            "method": _method_from_run(db, run),
            "rows": _used_rows(db, run, rows),
            "marks": marks if isinstance(marks, list) else None,
            "ledger": ledger if isinstance(ledger, list) else None,
        }
    finally:
        db.db.close()


def _used_rows(db, run, rows):
    try:
        order = db.get(run["parent"])["output"]
        order["approved"]
    except (ValueError, KeyError, TypeError):
        return rows
    return specification.used_rows(order, rows)


def _method_from_run(db, run):
    parent_id = run.get("parent")
    if parent_id:
        try:
            parent = db.get(parent_id)
        except ValueError:
            parent = None
        output = (parent or {}).get("output") or {}
        method = output.get("analysis_method")
        if isinstance(method, dict) and (method.get("module") or (method.get("before") and method.get("after"))):
            return method
    snapshot = (run.get("input") or {}).get("profile_snapshot") or {}
    if isinstance(snapshot, dict):
        research = snapshot.get("research")
        if isinstance(research, dict) and isinstance(research.get("analysis_method"), dict):
            return research["analysis_method"]
        if isinstance(snapshot.get("recipe"), dict):
            return snapshot["recipe"]
    raise ValueError(f"Run {run.get('id')} has no readable analysis method.")


def _generic_projection(finding, source):
    """Project verified result fields, checking A/B counts and rates against rows."""
    result = finding["result"]
    metrics = result.get("metrics")
    if not metrics or not isinstance(result.get("n"), int) or isinstance(result["n"], bool) or result["n"] < 0:
        raise ValueError("Invalid metrics or sample size.")
    keys = set()
    for item in metrics:
        if not isinstance(item, dict) or set(item) != {"key", "label", "value", "unit"}:
            raise ValueError("Invalid metric fields.")
        if not all(isinstance(item[k], str) and item[k].strip() for k in item):
            raise ValueError("Invalid metric value or label.")
        if item["key"] in keys or not Decimal(item["value"]).is_finite():
            raise ValueError("Duplicate or non-finite metric.")
        keys.add(item["key"])
    groups = result.get("groups") or {}
    method = source["method"]
    benchmark = method.get("benchmark") or {}
    is_conversion = method.get("module") == "software_ab" or method.get("id") == "software-ab"
    if is_conversion:
        if benchmark.get("kind") != "control_group":
            raise ValueError("The software A/B method requires a control group.")
        if result["n"] != len(source["rows"]):
            raise ValueError("A/B sample size does not match observation rows.")
        control, treatment = benchmark["control"], benchmark["treatment"]
        if control == treatment:
            raise ValueError("Control and treatment must differ.")
        counts = {control: [0, 0], treatment: [0, 0]}
        seen = set()
        for row in source["rows"]:
            user = row[method["user_column"]].strip()
            arm, outcome = row[benchmark["column"]], row[method["outcome_column"]]
            if not user or user in seen or arm not in counts or outcome not in ("0", "1"):
                raise ValueError("Invalid or duplicate A/B observation.")
            seen.add(user)
            counts[arm][0] += 1
            counts[arm][1] += int(outcome)
        if any(not value[0] for value in counts.values()) or set(groups) != set(counts):
            raise ValueError("Both A/B groups must be present.")
        rates = {}
        for arm, (count, conversions) in counts.items():
            rate = Decimal(conversions) / count
            rates[arm] = rate
            group = groups[arm]
            if group != {"count": count, "conversions": conversions, "conversion_rate": str(rate)}:
                raise ValueError("Stored A/B group does not match observation rows.")
        expected = {"control_conversion_rate": (rates[control], "proportion"),
                    "treatment_conversion_rate": (rates[treatment], "proportion"),
                    "conversion_difference": (Decimal(100) * (counts[treatment][1] * counts[control][0] - counts[control][1] * counts[treatment][0]) / (counts[treatment][0] * counts[control][0]), "percentage points")}
        if keys != set(expected):
            raise ValueError("A/B metrics are incomplete.")
        for item in metrics:
            value, unit = expected[item["key"]]
            if Decimal(item["value"]) != value or item["unit"] != unit:
                raise ValueError("Stored A/B metric does not match observation rows.")
    else:
        # Arbitrary recipes can report different group schemas. Their metrics
        # remain available; do not present an unrecognized table as conversion.
        groups = {}
    # The text and browser use the same decision about which decimals must stay intact.
    unrounded = []
    if plan.no_interval(method):
        cutoff = Decimal(str((finding.get("validation_criteria") or {}).get("mean_excess_above", 0)))
        unrounded = [m["key"] for m in metrics
                     if not checks.can_round_mean(Decimal(m["value"]), Decimal(_metric(m["value"])), (0, cutoff))]
    return {"run_id": finding.get("run_id"), "dataset_id": finding.get("dataset_id"),
            **({"unrounded": unrounded} if unrounded else {}),
            "evidence_sha256": finding.get("evidence_sha256"),
            "partition": finding.get("partition") or _provenance(finding).get("partition"),
            "n": result["n"], "provenance": _provenance(finding).get("evidence"),
            "basis": "rows" if is_conversion else "ledger" if plan.no_interval(method) else "method",
            "metrics": copy.deepcopy(metrics), "groups": copy.deepcopy(groups),
            "control": benchmark.get("control"), "treatment": benchmark.get("treatment"),
            "limitations": [*_caveats(finding), *_texts(result.get("limitations"))]}


def _model_from_record(record, index, unit, cost, declared_cohorts, horizons, warnings):
    status = record.get("evidence_status") or "verified"
    finding = {
        "run_id": record.get("run_id") or f"record-{index + 1}",
        "created": record.get("created") or "",
        "profile_id": record.get("profile_id"),
        "evidence_status": status,
        "evidence_sha256": record.get("evidence_sha256"),
        "dataset_id": record.get("dataset_id"),
        "partition": record.get("partition"),
        "revision": record.get("revision"),
        "question": record.get("question"),
        "unit": record.get("unit") or unit,
        "round_trip_cost": record.get("round_trip_cost") if "round_trip_cost" in record else cost,
        "conclusion": record.get("conclusion"),
        **({"support": record["support"]} if "support" in record else {}),
        "rationale": record.get("rationale"),
        "revisit": record.get("revisit"),
        "limitations": record.get("limitations"),
        "result": None,
        "input_provenance": {"observations": {
            "evidence": record.get("provenance"),
            "role": record.get("partition"),
            "dataset_id": record.get("dataset_id"),
        }},
    }
    if status != "verified":
        warnings.append(_not_plotted(finding, status))
        return _unplotted(finding)
    measured = measure(
        record.get("rows") or [],
        _method_for_record(record),
        strict=False,
        declared_cohorts=record.get("declared_cohorts") if record.get("declared_cohorts") is not None else declared_cohorts,
        horizons=record.get("horizons") if record.get("horizons") is not None else horizons,
    )
    unit_text = finding.get("unit")
    _apply_unit(measured, unit_text)
    finding["result"] = _result_from_measured(measured, record.get("pnl"), unit_text, record.get("limitations"))
    pnl = _pnl_view(record.get("pnl"), record.get("marks"))
    return _plotted(finding, measured, pnl)


def _method_for_record(record):
    method = record.get("method") or record.get("analysis_method")
    if isinstance(method, dict) and method.get("before") and method.get("after"):
        return method
    rows = record.get("rows") or []
    sample = rows[0] if rows else {}
    if "iv_before" in sample or "iv_after" in sample:
        return {"before": "iv_before", "after": "iv_after",
                "benchmark": {"kind": "matched_control", "column": "control_iv_change"}}
    if record.get("benchmark_kind") == "zero":
        return {"before": "before", "after": "after", "benchmark": {"kind": "zero"}}
    return {"before": "before", "after": "after",
            "benchmark": {"kind": "matched_control", "column": "control_change"}}


def _result_from_measured(measured, pnl, unit, limitations):
    cohorts = {}
    for row in measured["cohorts"]:
        if row["status"] == "ok":
            cohorts[row["cohort"]] = {"events": row["events"], "mean_excess_change": row["mean_excess_change"]}
    result = {
        "unit": unit,
        "n": measured["n"],
        "mean_excess_change": measured["mean"],
        "cohorts": cohorts,
        "by_event": dict(measured["by_event"]),
        "limitations": _texts(limitations),
    }
    if isinstance(pnl, dict):
        result["pnl"] = pnl
    return result


def _caveats(finding):
    """The number of attempts, a missing specification and any independent comparison come before the method's own limitations."""
    method, shows = finding.get("method"), finding.get("shows") or ""
    # Where the ledger agreed, which figures that covers.
    recalculated = (plan.RECALCULATED.format(series=plan.series_reference(plan.stored_contract(method)))
                    if plan.no_interval(method) and finding.get("status", "ok") == "ok" and not shows.startswith(plan.COSTS_UNVERIFIED) else None)
    return _texts([finding.get("shows"), (finding.get("support") or {}).get("reason"),
                   (finding.get("history_check") or {}).get("statement"), recalculated, finding.get("attempts_note"),
                   finding.get("shared_rows"), finding.get("notice"), (finding.get("blind_check") or {}).get("message")])


def _texts(value):
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str) and item.strip()]
    return []


def _unplotted(finding):
    return {
        "plot": False,
        "finding": finding,
        "mean": None,
        "n": None,
        "unit": None,
        "cost": None,
        "events": [],
        "cohorts": [],
        "overall": None,
        "sensitivity": None,
        "pnl": None,
        "summary": _summary(finding, mean=None, n=None, unit=None, cost=None, clears=None, plotted=False),
    }


def _plotted(finding, measured, pnl):
    cost = finding.get("round_trip_cost")
    cost = cost if isinstance(cost, str) and cost.strip() else None
    mean = measured["mean"]
    # Keep the recipe's Decimal record for replay. Decisions use the components
    # before either of the two subtractions or the running sum was rounded.
    gross = {}
    exact = None
    if mean is not None and cost is not None:
        amount = checks._period_amount
        gross = {item["event_id"]: amount(item["after"]) - amount(item["before"]) - amount(item["control_change"])
                 for item in measured["events"] if not item["missing"]}
        exact = sum(gross.values()) / len(gross)
    clears = None if exact is None else exact > Decimal(cost)
    unit = measured.get("unit") or finding.get("unit")
    sensitivity = _sensitivity(measured["events"], cost, unit, gross)
    summary = _summary(finding, mean=mean, n=measured["n"], unit=unit, cost=cost, clears=clears, plotted=True)
    precision = _comparison(mean, exact, cost)
    summary.update(precision)
    return {
        "plot": True,
        "finding": finding,
        "mean": mean,
        "n": measured["n"],
        "unit": unit,
        "cost": cost,
        "events": measured["events"],
        "cohorts": measured["cohorts"],
        "overall": {**measured["overall"], **precision},
        "sensitivity": sensitivity,
        "pnl": pnl,
        "summary": summary,
    }


def _summary(finding, *, mean, n, unit, cost, clears, plotted):
    provenance = _provenance(finding)
    summary = {
        "run_id": finding.get("run_id"),
        "evidence_sha256": finding.get("evidence_sha256") if plotted or finding.get("evidence_sha256") else None,
        "evidence_status": finding.get("evidence_status"),
        "dataset_id": finding.get("dataset_id"),
        "partition": finding.get("partition") or provenance.get("partition"),
        "revision": finding.get("revision"),
        "provenance": provenance.get("evidence"),
        "profile_id": finding.get("profile_id"),
        "created": finding.get("created") or "",
        "question": finding.get("question"),
        "unit": unit if plotted else None,
        "sample_size": n if plotted else None,
        "mean_excess_change": mean if plotted else None,
        "round_trip_cost": cost if plotted else None,
        "clears_cost": clears if plotted else None,
        "conclusion": finding.get("conclusion"),
        **({"history_check": finding["history_check"]} if "history_check" in finding else {}),
        **({"support": finding["support"]} if "support" in finding else {}),
        **({"attempts_note": finding["attempts_note"]} if "attempts_note" in finding else {}),
        "limitations": [*_caveats(finding), *(_texts(finding.get("limitations")) if plotted else [])],
        "revisit": finding.get("revisit") if plotted else None,
        "rationale": finding.get("rationale") if plotted else None,
        "plotted": plotted,
        "label": finding.get("dataset_id") or finding.get("run_id"),
    }
    if finding.get("evidence_reason"):
        summary["evidence_reason"] = finding["evidence_reason"]
    return summary


def _provenance(finding):
    observations = ((finding.get("input_provenance") or {}).get("observations") or {})
    evidence = observations.get("evidence")
    if evidence is None:
        evidence = finding.get("provenance")
    return {"evidence": evidence, "partition": observations.get("role") or finding.get("partition")}


def measure(rows, method, *, strict, declared_cohorts=None, horizons=None):
    """Paired-event components using the same Decimal steps as the installed recipe.

    Missing or blank observations stay ``None``. They are never coerced to zero.
    A fixed-zero benchmark is a real zero, matching the recipe.
    """
    if not isinstance(method, dict):
        raise ValueError("The analysis method is missing.")
    rule = method.get("benchmark") or {}
    before_key = method.get("before")
    after_key = method.get("after")
    if not isinstance(before_key, str) or not isinstance(after_key, str):
        raise ValueError("The analysis method needs before and after columns.")
    kind = rule.get("kind")
    column = rule.get("column")
    events = []
    seen_ids = set()
    excess = {}
    cohorts = defaultdict(list)
    cohort_missing = defaultdict(int)
    cohort_order = []
    missing_count = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each observation must be an object.")
        event_id = row.get("event_id")
        event_id = event_id.strip() if isinstance(event_id, str) else ""
        if not event_id or event_id in seen_ids:
            raise ValueError("Each observation needs a unique event_id.")
        seen_ids.add(event_id)
        before = _decimal(row.get(before_key), strict)
        after = _decimal(row.get(after_key), strict)
        if kind == "zero":
            control = Decimal(0)
        else:
            control = _decimal(row.get(column), strict)
        own = None if before is None or after is None else after - before
        value = None if own is None or control is None else own - control
        cohort = row.get("cohort") or "unspecified"
        if cohort not in cohort_missing and cohort not in cohorts:
            cohort_order.append(cohort)
        item = {
            "event_id": event_id,
            "date": row.get("date"),
            "cohort": cohort,
            "before": None if before is None else str(before),
            "after": None if after is None else str(after),
            "own_change": None if own is None else str(own),
            "control_change": None if control is None else str(control),
            "excess_change": None if value is None else str(value),
            "missing": value is None,
        }
        events.append(item)
        if value is None:
            missing_count += 1
            cohort_missing[cohort] += 1
            if cohort not in cohorts:
                cohorts[cohort] = []
        else:
            excess[event_id] = value
            cohorts[cohort].append(value)
    n = len(excess)
    if strict and events:
        changes = [Decimal(item["own_change"]) for item in events]
        benchmarks = [Decimal(item["control_change"]) for item in events]
        if sum(excess.values(), Decimal(0)) != sum(changes, Decimal(0)) - sum(benchmarks, Decimal(0)):
            raise ValueError("Paired event totals failed reconciliation.")
    mean = None if n == 0 else str(sum(excess.values(), Decimal(0)) / n)
    cohort_rows = []
    for name in cohort_order:
        values = cohorts.get(name, [])
        missed = cohort_missing.get(name, 0)
        if not values:
            cohort_rows.append(_empty_cohort(name, missed))
        else:
            cohort_rows.append({
                "cohort": name,
                "events": len(values),
                "mean_excess_change": str(sum(values, Decimal(0)) / len(values)),
                "unit": None,
                "missing_count": missed,
                "status": "ok",
                "label": None,
            })
    _declare_empty(cohort_rows, declared_cohorts, horizons)
    overall = {
        "cohort": "overall",
        "events": n,
        "mean_excess_change": mean,
        "unit": None,
        "missing_count": missing_count,
        "status": "ok" if n else "zero_eligible_events",
        "label": None if n else "0 eligible events — no mean",
    }
    return {
        "n": n,
        "mean": mean,
        "missing_count": missing_count,
        "by_event": {key: str(value) for key, value in excess.items()},
        "events": events,
        "cohorts": cohort_rows,
        "overall": overall,
        "unit": None,
    }


def _decimal(value, strict):
    if value is None or (isinstance(value, str) and not str(value).strip()):
        if strict:
            raise ValueError("A study observation is missing or invalid.")
        return None
    return number(value)


def _empty_cohort(name, missing_count):
    return {
        "cohort": name,
        "events": 0,
        "mean_excess_change": None,
        "unit": None,
        "missing_count": missing_count,
        "status": "zero_eligible_events",
        "label": "0 eligible events — no mean",
    }


def _declare_empty(cohort_rows, declared_cohorts, horizons):
    present = {row["cohort"] for row in cohort_rows}
    for name in declared_cohorts or []:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A declared cohort needs a name.")
        if name not in present:
            cohort_rows.append(_empty_cohort(name, 0))
            present.add(name)
    for horizon in horizons or []:
        if not isinstance(horizon, dict):
            raise ValueError("A horizon must be an object.")
        name = horizon.get("cohort") or horizon.get("name") or horizon.get("horizon")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("A horizon needs a name.")
        events = horizon.get("events", 0)
        if events != 0:
            raise ValueError("A horizon with eligible events needs observation rows. Refusing to fabricate a mean.")
        if horizon.get("mean_excess_change") is not None:
            raise ValueError("A horizon with zero eligible events cannot carry a mean.")
        status = horizon.get("status") or "zero_eligible_events"
        if status != "zero_eligible_events":
            raise ValueError("A horizon with zero eligible events must be labeled zero_eligible_events.")
        if name not in present:
            cohort_rows.append(_empty_cohort(name, 0))
            present.add(name)


def _apply_unit(measured, unit):
    measured["unit"] = unit
    measured["overall"]["unit"] = unit
    for row in measured["cohorts"]:
        row["unit"] = unit


def _require_same(measured, result, run_id):
    if measured["mean"] != result.get("mean_excess_change") or measured["n"] != result.get("n"):
        raise ValueError(
            f"Run {run_id} recomputed mean {measured['mean']} over n={measured['n']} "
            f"but the verified result is {result.get('mean_excess_change')} over n={result.get('n')}."
        )
    if measured["by_event"] != (result.get("by_event") or {}):
        raise ValueError(f"Run {run_id} event excess does not match the verified result.")
    stored = result.get("cohorts") or {}
    got = {row["cohort"]: {"events": row["events"], "mean_excess_change": row["mean_excess_change"]}
           for row in measured["cohorts"] if row["status"] == "ok"}
    if got != stored:
        raise ValueError(f"Run {run_id} cohort means do not match the verified result. {got!r} != {stored!r}")


def _comparison(reported, exact, cost):
    """Supply extra digits only when the displayed mean would imply a wrong decision."""
    if exact is None:
        return {}
    fee = checks._period_amount(cost)
    shown = Decimal(_metric(reported))
    if _side(shown, Decimal(_metric(cost))) == _side(exact, fee) == _side(shown, fee):
        return {}
    return {"comparison_mean": checks._period_decimal(exact, (fee,))}


def _sensitivity(events, cost, unit, gross):
    eligible = [item for item in events if item["excess_change"] is not None]
    n = len(eligible)
    if n < 2:
        return None
    total = sum((Decimal(item["excess_change"]) for item in eligible), Decimal(0))
    full = total / n
    cost_value = Decimal(cost) if cost is not None else None
    exact_total = sum(gross.values())
    exact_full = exact_total / n if gross else None
    rows = []
    for item in eligible:
        loo = (total - Decimal(item["excess_change"])) / (n - 1)
        exact = (exact_total - gross[item["event_id"]]) / (n - 1) if gross else None
        rows.append({
            "event_id": item["event_id"],
            "removed_excess_change": item["excess_change"],
            "mean_excess_change": str(loo),
            "clears_cost": None if exact is None else exact > cost_value,
            "crosses_cost": None if exact is None else _side(exact, cost_value) != _side(exact_full, cost_value),
            **_comparison(loo, exact, cost),
        })
    means = [Decimal(row["mean_excess_change"]) for row in rows]
    return {
        "n": n,
        "unit": unit,
        "full_mean": str(full),
        **_comparison(full, exact_full, cost),
        "round_trip_cost": cost,
        "leave_one_out": rows,
        "min_mean": str(min(means)),
        "max_mean": str(max(means)),
        "any_removal_crosses_cost": None if exact_full is None else any(row["crosses_cost"] for row in rows),
    }


def _side(mean, cost):
    if mean > cost:
        return "above"
    if mean < cost:
        return "below"
    return "equal"


def _series(marks):
    equity = peak = worst = Decimal(0)
    points = []
    ordered = sorted(marks, key=lambda row: date.fromisoformat(row["date"]))
    for row in ordered:
        reported = number(row["net_pnl"])
        equity += reported
        peak = max(peak, equity)
        drawdown = peak - equity
        worst = max(worst, drawdown)
        points.append({
            "date": row["date"],
            "net": str(reported),
            "equity": str(equity),
            "drawdown": str(drawdown),
        })
    return points, str(equity), str(worst)


def _pnl_view(result_pnl, marks):
    if not isinstance(result_pnl, dict):
        return None
    series = []
    if isinstance(marks, list) and marks:
        series, end, worst = _series(marks)
        if end != result_pnl.get("net") or worst != result_pnl.get("maximum_drawdown"):
            raise ValueError(
                "P&L series does not reconcile to the verified net and maximum drawdown "
                f"({end} vs {result_pnl.get('net')}, {worst} vs {result_pnl.get('maximum_drawdown')})."
            )
    return {
        "currency": result_pnl.get("currency"),
        "net": result_pnl.get("net"),
        "maximum_drawdown": result_pnl.get("maximum_drawdown"),
        "phases": copy.deepcopy(result_pnl.get("phases") or []),
        "trades": copy.deepcopy(result_pnl.get("trades") or {}),
        "lowest_trade_contribution": copy.deepcopy(result_pnl.get("lowest_trade_contribution")),
        "reconciliation": result_pnl.get("reconciliation"),
        "series": series,
    }


def _assemble(models, *, view, profile, status, priority, warnings, stored_rows):
    generic = [model for model in models if model.get("generic")]
    plotted = [model for model in models if model["plot"] and not model.get("generic")]
    comparable = [model for model in plotted if model["mean"] is not None]
    has_cohorts = any(model["cohorts"] or model["overall"] for model in plotted)
    has_events = any(model["events"] for model in plotted)
    has_pnl = any(model["pnl"] for model in plotted)
    historical = _historical_section(plotted, warnings)
    held = _held(models, status)
    partition_pair = _partition_pairs(plotted)
    built = {
        "generic_metrics": {"runs": [model["generic"] for model in generic]} if generic else None,
        "historical_comparison": historical,
        "cohort_breakdown": _cohort_view(plotted) if plotted and has_cohorts else None,
        "event_study": _event_view(plotted) if plotted and has_events else None,
        "sensitivity": _sensitivity_view(plotted) if any(model["sensitivity"] for model in plotted) else None,
        "pnl_drawdown": _pnl_catalog(plotted) if has_pnl else None,
        "idea_card": None if plotted or generic else _idea_card(profile, status, priority, warnings, held),
    }
    available = [name for name in _PANELS if built[name] is not None]
    if not available:
        built["idea_card"] = _idea_card(profile, status, priority, warnings, held)
        available = ["idea_card"]
    selected = "generic_metrics" if view == "auto" and generic else _choose(view, available, comparable, has_cohorts, has_pnl, has_events)
    preliminary = selected == "idea_card" and not plotted and not generic
    badges = _badges(plotted + generic)
    runs = [model["summary"] for model in models]
    narrative = _separate_ideas(_narrative(plotted + generic, profile, status, priority, held), models, warnings)
    unit = _shared(plotted, "unit")
    view_spec = {
        "selected_view": selected,
        "preliminary": preliminary,
        "provenance_badges": badges,
        "question": narrative["question"],
        "research_status": narrative["research_status"],
        "approval_status": narrative["approval_status"],
        "conclusion": narrative["conclusion"],
        "rationale": narrative["rationale"],
        "limitations": narrative["limitations"],
        "revisit": narrative["revisit"],
        "priority": priority,
        "unit": unit,
        "round_trip_cost": _shared(plotted, "cost") if unit else None,
        "authority_note": DISPLAY_NOTE,
        "read_only_note": AUTHORITY_NOTE,
        "runs": runs,
        "generic_metrics": built["generic_metrics"],
        "historical_comparison": built["historical_comparison"],
        "partition_pair": partition_pair,
        "cohort_breakdown": built["cohort_breakdown"],
        "event_study": built["event_study"],
        "sensitivity": built["sensitivity"],
        "pnl_drawdown": built["pnl_drawdown"],
        "idea_card": built["idea_card"],
    }
    if (any("comparison_mean" in run for run in runs)
            or any("comparison_mean" in row for model in plotted
                   for row in (model["sensitivity"] or {}).get("leave_one_out", []))):
        view_spec["precision_note"] = ("Cost decisions use the original event values. Extra digits show where "
                                       "rounding would hide the result of a comparison.")
    openui_lang = _openui(view_spec)
    text_fallback = _text(view_spec, warnings)
    reconciliation = _reconcile(view_spec, models, openui_lang, text_fallback, stored_rows=stored_rows)
    return {
        "ui_resource_uri": VIEW_RESOURCE_URI,
        "mime_type": VIEW_MIME_TYPE,
        "selected_view": selected,
        "available_views": available,
        "preliminary": preliminary,
        "provenance_badges": badges,
        "runs": runs,
        "view_spec": view_spec,
        "openui_lang": openui_lang,
        "reconciliation": reconciliation,
        "warnings": warnings,
        "text_fallback": text_fallback,
        "authority_note": AUTHORITY_NOTE,
    }


def _choose(view, available, comparable, has_cohorts, has_pnl, has_events):
    if view != "auto":
        if view not in available:
            names = ", ".join(available) if available else "none"
            raise ValueError(f"View {view!r} is not available for this evidence. Available: {names}.")
        return view
    if len(comparable) >= 2 and "historical_comparison" in available:
        return "historical_comparison"
    if len(comparable) == 1 or (len([model for model in comparable]) == 0 and has_cohorts):
        if has_cohorts and "cohort_breakdown" in available:
            return "cohort_breakdown"
        if has_pnl and "pnl_drawdown" in available:
            return "pnl_drawdown"
        if has_events and "event_study" in available:
            return "event_study"
    if "idea_card" in available:
        return "idea_card"
    return available[0]


def _shared(models, key):
    values = [model.get(key) for model in models]
    if values and all(value == values[0] for value in values):
        return values[0]
    return None


def _badges(models):
    provenance = []
    partitions = []
    for model in models:
        summary = model["summary"]
        evidence = summary.get("provenance")
        partition = summary.get("partition")
        if evidence and evidence not in provenance:
            provenance.append(evidence)
        if partition and partition not in partitions:
            partitions.append(partition)
    return provenance + partitions


def _held(models, status):
    """The standing of a study that was run and may not be relied on now, or None. Such an idea was tested."""
    studies = [model["finding"] for model in models] + [(status or {}).get("latest_outcome") or {}]
    return next((study["standing"] for study in studies if isinstance(study.get("standing"), dict)), None)


def _narrative(models, profile, status, priority, held=None):
    research = (profile or {}).get("research") or {}
    latest = max(models, key=_created_key)["summary"] if models else {}
    question = latest.get("question") or (status or {}).get("question") or research.get("question")
    limitations = []
    for model in models:
        for item in model["summary"].get("limitations") or []:
            if item not in limitations:
                limitations.append(item)
    if not models and research.get("risk"):
        limitations.append(research["risk"])
    # The profile may include later runs outside the requested selection.
    # Keep the entire interpretation tied to one plotted run.
    revisit = latest.get("revisit")
    rationale = latest.get("rationale")
    conclusion = latest.get("conclusion")
    research_status = conclusion if models else (status or {}).get("research_status")
    approval_status = (status or {}).get("status")
    if not models:
        research_status = held["state"] if held else research_status or gate.limited("untested", gate.NO_STUDY)
        limitations = [*_texts((status or {}).get("attempts_note")), *limitations]
        revisit = revisit or (status or {}).get("next_step") or "Specify new evidence or a changed research design before revisiting."
    return {
        "question": question,
        "research_status": research_status,
        "approval_status": approval_status,
        "conclusion": conclusion or research_status,
        "rationale": rationale,
        "limitations": limitations,
        "revisit": revisit,
        "priority": priority,
    }


def _created_key(model):
    summary = model["summary"]
    return (summary.get("created") or "", summary.get("run_id") or "")


def _separate_ideas(narrative, models, warnings):
    seen = []
    for model in models:
        summary = model["summary"]
        profile_id = summary.get("profile_id")
        if not profile_id or any(item[0] == profile_id for item in seen):
            continue
        seen.append((profile_id, summary.get("question") or profile_id))
    if len(seen) < 2:
        return narrative
    named = "; ".join(f"{question} ({profile_id})" for profile_id, question in seen)
    warnings.append(
        "Runs belong to different ideas: "
        f"{named}. Their results are shown separately and are not differenced."
    )
    return {**narrative, "question": None, "research_status": None, "conclusion": None,
            "rationale": None, "revisit": None}


def _historical_section(models, warnings):
    """Same idea and same partition, measured more than once. Training versus holdout is not this."""
    groups = {}
    for model in models:
        if model["mean"] is None:
            continue
        summary = model["summary"]
        key = (summary.get("profile_id"), summary.get("partition"))
        if not key[0] or not key[1]:
            continue
        groups.setdefault(key, []).append(model)
    eligible = [group for group in groups.values() if len(group) >= 2]
    if not eligible:
        return None
    if len(eligible) > 1:
        warnings.append(
            "More than one idea and partition has repeated runs. "
            "Those series are shown separately and are not differenced together."
        )
        return None
    ordered = sorted(eligible[0], key=_created_key)
    unit = _shared(ordered, "unit")
    if not isinstance(unit, str) or not unit.strip():
        warnings.append("The runs have different or missing units. Each result is shown in its own unit without a delta.")
        return None
    return _historical(ordered)


PARTITIONS = ("training", "holdout", "confirmation")


def _partition_pairs(models):
    """Training and holdout of one idea, labelled as partitions rather than a design revision."""
    grouped = {}
    for model in models:
        if model["mean"] is None:
            continue
        summary = model["summary"]
        profile_id = summary.get("profile_id")
        partition = summary.get("partition")
        if profile_id and partition in ("training", "holdout"):
            grouped.setdefault(profile_id, {}).setdefault(partition, []).append(model)
    pairs = []
    for profile_id, parts in grouped.items():
        if "training" not in parts or "holdout" not in parts:
            continue
        training = sorted(parts["training"], key=_created_key)
        holdout = sorted(parts["holdout"], key=_created_key)
        question = training[-1]["summary"].get("question") or holdout[-1]["summary"].get("question")
        pairs.append({
            "profile_id": profile_id,
            "question": question,
            "training": [model["summary"] for model in training],
            "holdout": [model["summary"] for model in holdout],
            "note": (
                "Training and holdout are separate partitions of one study. "
                "They are not an original design and a revision, and no event is attributed as changed between them."
            ),
        })
    if not pairs:
        return None
    return {"pairs": pairs, "authority_note": DISPLAY_NOTE}


def _historical(models):
    original, revised = models[0], models[-1]
    others = models[1:-1]
    delta = str(Decimal(revised["mean"]) - Decimal(original["mean"]))
    cost = original["cost"] if original["cost"] and original["cost"] == revised["cost"] else None
    events = _attribute(original, revised)
    impacts = [Decimal(row["impact_on_mean"]) for row in events if row["impact_on_mean"] is not None]
    changed = [row for row in events if row["changed"]]
    explained = None
    label = None
    if impacts and all(row["impact_on_mean"] is not None for row in changed):
        total = sum(impacts, Decimal(0))
        move = Decimal(delta)
        if total == move and move != 0:
            explained = "1"
            label = "100%"
    result = {
        "unit": original["unit"] if original["unit"] == revised["unit"] else None,
        "round_trip_cost": cost,
        "cost_rule": "mean_excess_change > round_trip_cost",
        "original_mean": original["mean"],
        "revised_mean": revised["mean"],
        "delta": delta,
        "original_clears_cost": original["summary"]["clears_cost"],
        "revised_clears_cost": revised["summary"]["clears_cost"],
        "changed_event_ids": [row["event_id"] for row in changed],
        "explained_share": explained,
        "explained_label": label,
        "original": original["summary"],
        "revised": revised["summary"],
        "events": events,
        "compared_run_ids": [original["summary"].get("run_id"), revised["summary"].get("run_id")],
        "other_run_ids": [model["summary"].get("run_id") for model in others],
        "authority_note": DISPLAY_NOTE,
    }
    if others:
        result["comparison_note"] = (
            f"Compared run {original['summary'].get('run_id')} with run {revised['summary'].get('run_id')}. "
            f"{len(others)} other run(s) of this idea and partition are not in the delta."
        )
    return result


def _attribute(original, revised):
    by_original = {item["event_id"]: item for item in original["events"]}
    by_revised = {item["event_id"]: item for item in revised["events"]}
    order = list(by_original)
    order.extend(event_id for event_id in by_revised if event_id not in by_original)
    same_n = original["n"] == revised["n"] and original["n"]
    rows = []
    for event_id in order:
        left = by_original.get(event_id)
        right = by_revised.get(event_id)
        own = _pair(left, right, "own_change")
        control = _pair(left, right, "control_change")
        excess = _pair(left, right, "excess_change")
        delta_own = _delta(own["original"], own["revised"])
        delta_control = _delta(control["original"], control["revised"])
        delta_excess = _delta(excess["original"], excess["revised"])
        impact = None
        if same_n and delta_excess is not None:
            impact = _signed(Decimal(delta_excess) / Decimal(original["n"]))
        presence = (left is None) != (right is None)
        changed = presence or any(_moved(value) for value in (delta_own, delta_control, delta_excess))
        cohort = (left or right or {}).get("cohort")
        if left and right and left.get("cohort") != right.get("cohort"):
            changed = True
        rows.append({
            "event_id": event_id,
            "changed": changed,
            "date": (left or right or {}).get("date"),
            "cohort": cohort,
            "own_change": own,
            "control_change": control,
            "excess_change": excess,
            "delta_own": delta_own,
            "delta_control": delta_control,
            "delta_excess": delta_excess,
            "impact_on_mean": impact,
        })
    return rows


def _pair(left, right, key):
    return {"original": None if left is None else left.get(key), "revised": None if right is None else right.get(key)}


def _delta(original, revised):
    if original is None or revised is None:
        return None
    return _signed(Decimal(revised) - Decimal(original))


def _signed(value):
    text = str(value)
    if value > 0 and not text.startswith("+"):
        return "+" + text
    return text


def _moved(text):
    return text is not None and Decimal(text) != 0


def _cohort_view(models):
    runs = []
    for model in models:
        runs.append({
            "run_id": model["summary"]["run_id"],
            "dataset_id": model["summary"]["dataset_id"],
            "evidence_sha256": model["summary"]["evidence_sha256"],
            "partition": model["summary"]["partition"],
            "provenance": model["summary"]["provenance"],
            "unit": model["unit"],
            "round_trip_cost": model["cost"],
            "cohorts": model["cohorts"],
            "overall": model["overall"],
        })
    return {"runs": runs}


def _event_view(models):
    runs = []
    for model in models:
        if not model["events"]:
            continue
        runs.append({
            "run_id": model["summary"]["run_id"],
            "dataset_id": model["summary"]["dataset_id"],
            "evidence_sha256": model["summary"]["evidence_sha256"],
            "unit": model["unit"],
            "events": model["events"],
        })
    return {"runs": runs} if runs else None


def _sensitivity_view(models):
    runs = []
    for model in models:
        if not model["sensitivity"]:
            continue
        runs.append({"run_id": model["summary"]["run_id"], "dataset_id": model["summary"]["dataset_id"],
                     "evidence_sha256": model["summary"]["evidence_sha256"], **model["sensitivity"]})
    return {"runs": runs} if runs else None


def _pnl_catalog(models):
    runs = []
    for model in models:
        if not model["pnl"]:
            continue
        runs.append({
            "run_id": model["summary"]["run_id"],
            "dataset_id": model["summary"]["dataset_id"],
            "evidence_sha256": model["summary"]["evidence_sha256"],
            "unit": model["unit"],
            **model["pnl"],
        })
    return {"runs": runs}


def _headline():
    return gate.limited(PRELIMINARY_HEADLINE, "Preliminary evidence — no verified study run that this request may use")


def _idea_card(profile, status, priority, warnings, held=None):
    research = (profile or {}).get("research") or {}
    question = (status or {}).get("question") or research.get("question")
    blockers = list((status or {}).get("blockers") or [])
    limitations = [*_texts((status or {}).get("attempts_note")),
                   *([WITHDRAWN_HEADLINE + ".", held["note"]] if held else
                     [gate.limited("No verified study run.", "No verified study run that this request may use.") + " This card is not a measured result."])]
    if research.get("risk"):
        limitations.append(research["risk"])
    for blocker in blockers:
        if blocker not in limitations:
            limitations.append(blocker)
    revisit = (status or {}).get("next_step") or "Specify new evidence or a changed research design before revisiting."
    return {
        "preliminary": True,
        "headline": WITHDRAWN_HEADLINE if held else _headline(),
        "profile_id": (profile or {}).get("profile_id") or (status or {}).get("profile_id"),
        "revision": (profile or {}).get("revision") if profile else (status or {}).get("revision"),
        "profile_sha256": (profile or {}).get("profile_sha256") or (status or {}).get("profile_sha256"),
        "question": question,
        "hypothesis": research.get("hypothesis") or (status or {}).get("hypothesis"),
        "research_status": held["state"] if held else (status or {}).get("research_status") or gate.limited("untested", gate.NO_STUDY),
        "approval_status": (status or {}).get("status"),
        "blockers": blockers,
        "limitations": limitations,
        "revisit": revisit,
        "priority": priority,
        "warnings": list(warnings),
    }


def _openui(spec):
    """Emit one OpenUI tree with JSON data bindings. Decimal strings stay exact."""
    panels = {key: spec[key] for key in _PANELS if spec[key] is not None}
    record = {key: value for key, value in spec.items() if key not in _PANELS}
    children = ", ".join(f"{_PANELS[key]}({key})" for key in panels)
    lines = [f"root = ResearchEvidenceView(record, [{children}])"]
    for key, value in (("record", record), *panels.items()):
        lines.append(f"{key} = " + json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    return "\n".join(lines)


def _text(spec, warnings):
    lines = ["# Research evidence", ""]
    if spec["preliminary"]:
        lines.append(spec["idea_card"]["headline"])
        lines.append("")
    if spec.get("question"):
        lines.append(f"Question: {spec['question']}")
    if spec.get("research_status"):
        lines.append(f"Research status: {spec['research_status']}")
    if spec.get("approval_status"):
        lines.append(f"Approval status: {spec['approval_status']}")
    if spec.get("conclusion"):
        lines.append(f"Conclusion: {spec['conclusion']}")
    if spec.get("rationale"):
        lines.append(f"Rationale: {spec['rationale']}")
    if spec.get("priority"):
        lines.append(f"Priority: {spec['priority']}")
    provenance = [badge for badge in spec["provenance_badges"] if badge not in PARTITIONS]
    partitions = [badge for badge in spec["provenance_badges"] if badge in PARTITIONS]
    if provenance:
        lines.append("Provenance: " + ", ".join(provenance))
    if partitions:
        lines.append("Partition: " + ", ".join(partitions))
    lines.append(f"Selected view: {spec['selected_view']}")
    if spec.get("precision_note"):
        lines.append(spec["precision_note"])
    lines.append("")
    lines.append("## Runs")
    lines.append("")
    if spec.get("generic_metrics") and not any(spec.get(key) for key in ("historical_comparison", "cohort_breakdown", "event_study", "sensitivity", "pnl_drawdown")):
        lines.append("| Dataset | Status | n | Partition | Provenance | run_id | evidence_sha256 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- |")
        for run in spec["runs"]:
            lines.append("| " + " | ".join(_cell(run.get(key)) for key in ("dataset_id", "evidence_status", "sample_size", "partition", "provenance", "run_id", "evidence_sha256")) + " |")
    else:
        _finance_runs_text(lines, spec["runs"])
    generic = spec.get("generic_metrics")
    if generic:
        lines.extend(_generic_text_lines(generic))
    historical = spec.get("historical_comparison")
    if historical:
        unit = historical.get("unit") or ""
        lines.extend(["", "## Historical comparison", ""])
        if historical.get("comparison_note"):
            lines.append(historical["comparison_note"])
        lines.append(
            f"Original mean {_mean_text(historical['original'])} {unit}. "
            f"Revised mean {_mean_text(historical['revised'])} {unit}. "
            f"Delta {_metric(historical['delta'])} {unit}."
        )
        if historical.get("round_trip_cost") is not None:
            precise = any("comparison_mean" in historical[key] for key in ("original", "revised"))
            lines.append(
                f"Round-trip cost {_cost_text(historical, precise)} {unit}. "
                "A run clears cost only when its mean is strictly greater than the cost."
            )
            lines.append(
                f"Original {'clears' if historical['original_clears_cost'] else 'does not clear'} the cost. "
                f"Revised {'clears' if historical['revised_clears_cost'] else 'does not clear'} the cost."
            )
        changed = [row for row in historical["events"] if row["changed"]]
        if len(changed) == 1:
            row = changed[0]
            lines.append(
                f"Event {row['event_id']} is the only changed event. "
                f"Control {_arrow(row['control_change'])} ({_delta_phrase('delta_control', row['delta_control'])}). "
                f"Excess {_arrow(row['excess_change'])} ({_delta_phrase('delta_excess', row['delta_excess'])}). "
                f"{_impact_sentence(row['impact_on_mean'], unit)}"
            )
            if historical.get("explained_label"):
                lines.append(
                    f"That impact is the full move from {_mean_text(historical['original'])} to {_mean_text(historical['revised'])} "
                    f"(share {historical['explained_share']}, {historical['explained_label']})."
                )
        lines.extend(["", "| Event | Changed | Own original | Own revised | Control original | Control revised | Excess original | Excess revised | Delta excess | Impact on mean |",
                      "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"])
        for row in historical["events"]:
            lines.append("| " + " | ".join([
                row["event_id"],
                "yes" if row["changed"] else "no",
                _metric(row["own_change"]["original"]),
                _metric(row["own_change"]["revised"]),
                _metric(row["control_change"]["original"]),
                _metric(row["control_change"]["revised"]),
                _metric(row["excess_change"]["original"]),
                _metric(row["excess_change"]["revised"]),
                _metric(row["delta_excess"]),
                _metric(row["impact_on_mean"]),
            ]) + " |")
    pair = spec.get("partition_pair")
    if pair:
        lines.extend(["", "## Training and holdout", ""])
        lines.append(
            "Training and holdout are separate partitions of one study. "
            "This is not a revision of the same measurement, so no original-to-revised delta is shown "
            "and no event is attributed as changed."
        )
        for item in pair["pairs"]:
            if item.get("question"):
                lines.append(f"Idea: {item['question']}")
            for label, rows in (("Training", item["training"]), ("Holdout", item["holdout"])):
                for row in rows:
                    lines.append(
                        f"{label} partition, dataset {_shown(row.get('dataset_id'))}, "
                        f"n {_shown(row.get('sample_size'))}, "
                        f"mean excess {_mean_text(row)} {_shown(row.get('unit'), missing='')}. "
                        f"Run {row.get('run_id')}."
                    )
    cohorts = spec.get("cohort_breakdown")
    if cohorts:
        lines.extend(["", "## Cohort breakdown", "",
                      "| Run | Cohort | Events | Mean excess | Unit | Missing | Status |",
                      "| --- | --- | --- | --- | --- | --- | --- |"])
        for run in cohorts["runs"]:
            for row in [*run["cohorts"], run["overall"]]:
                label = row["label"] or row["status"]
                lines.append("| " + " | ".join([
                    _cell(run.get("dataset_id") or run.get("run_id")),
                    _cell(row["cohort"]),
                    str(row["events"]),
                    _mean_text(row),
                    _cell(row["unit"]),
                    str(row["missing_count"]),
                    label,
                ]) + " |")
                if row["status"] == "zero_eligible_events":
                    lines.append(f"{row['cohort']}: 0 eligible events — no mean.")
    study = spec.get("event_study")
    if study:
        lines.extend(["", "## Event study", "",
                      "| Run | Event | Date | Cohort | Before | After | Own | Control | Excess |",
                      "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"])
        for run in study["runs"]:
            for event in run["events"]:
                excess = "Missing / N/A" if event["missing"] else _metric(event["excess_change"])
                lines.append("| " + " | ".join([
                    _cell(run.get("dataset_id") or run.get("run_id")),
                    event["event_id"],
                    _cell(event.get("date")),
                    _cell(event.get("cohort")),
                    _metric(event.get("before")),
                    _metric(event.get("after")),
                    _metric(event.get("own_change")),
                    _metric(event.get("control_change")),
                    excess,
                ]) + " |")
    sensitivity = spec.get("sensitivity")
    if sensitivity:
        lines.extend(["", "## Sensitivity", ""])
        for run in sensitivity["runs"]:
            precise = any("comparison_mean" in row for row in run["leave_one_out"])
            limits = ("Leave-one-out means are listed below." if precise else
                      f"Leave-one-out range {_metric(run['min_mean'])} to {_metric(run['max_mean'])}.")
            lines.append(f"Run {run['run_id']} full mean {_mean_text(run, 'full_mean')} {run.get('unit') or ''}. {limits}")
            if run.get("round_trip_cost") is not None:
                crossed = "A single removal crosses the cost." if run["any_removal_crosses_cost"] else "No single removal crosses the cost."
                lines.append(f"Round-trip cost {_cost_text(run, precise)}. {crossed}")
            for row in run["leave_one_out"]:
                lines.append(f"Remove {row['event_id']}: mean {_mean_text(row)}.")
    pnl = spec.get("pnl_drawdown")
    if pnl:
        lines.extend(["", "## Cumulative P&L and drawdown", ""])
        for run in pnl["runs"]:
            lines.append(
                f"Run {run['run_id']} net {_metric(run['net'])} {run.get('currency') or ''}. "
                f"Maximum drawdown {_metric(run['maximum_drawdown'])}."
            )
            if run.get("reconciliation"):
                lines.append(run["reconciliation"])
            for phase in run["phases"]:
                lines.append(
                    f"Phase {phase.get('phase')} {phase.get('start')} to {phase.get('end')}: net {_metric(phase.get('net'))}."
                )
            for point in run["series"]:
                lines.append(
                    f"{point['date']}: net {_metric(point['net'])}, equity {_metric(point['equity'])}, drawdown {_metric(point['drawdown'])}."
                )
    card = spec.get("idea_card")
    if card:
        lines.extend(["", "## Idea card", "", card["headline"]])
        if card.get("revision") is not None:
            lines.append(f"Profile revision: {card['revision']}")
        if card.get("hypothesis"):
            lines.append(f"Hypothesis: {card['hypothesis']}")
        if card.get("blockers"):
            lines.append("Blockers: " + "; ".join(card["blockers"]))
    lines.extend(["", "## Limitations", ""])
    if spec.get("limitations"):
        lines.extend(f"- {item}" for item in spec["limitations"])
    elif card and card.get("limitations"):
        lines.extend(f"- {item}" for item in card["limitations"])
    else:
        lines.append("- No limitations recorded.")
    lines.extend(["", "## Revisit", "", spec.get("revisit") or (card or {}).get("revisit") or "Specify new evidence or a changed research design before revisiting."])
    if warnings:
        lines.extend(["", "## Gaps", ""])
        lines.extend(f"- {warning}" for warning in warnings)
    lines.extend(["", "## Authority", "", DISPLAY_NOTE, AUTHORITY_NOTE, ""])
    return "\n".join(lines)


def _shown(value, missing="missing"):
    if value is None or value == "":
        return missing
    text = str(value)
    if text in {"None", "null", "nan", "NaN", "Null"}:
        return missing
    return text




def _generic_heading(generic):
    """Only figures that were all calculated again from the rows are called verified."""
    return "## Verified metrics" if all(run["basis"] == "rows" for run in generic["runs"]) else "## Metrics"


def _generic_text_lines(generic):
    lines = ["", _generic_heading(generic), ""]
    for run in generic["runs"]:
        lines.append(f"Run {_cell(run['run_id'])} — partition {_cell(run['partition'])}, provenance {_cell(run['provenance'])}, n {_cell(run['n'])}.")
        for item in run["metrics"]:
            value = item["value"] if item["key"] in run.get("unrounded", ()) else _metric(item["value"])
            lines.append(f"{item['label']}: {value} {item['unit']}.")
        if run["basis"] == "method":
            lines.append("The method itself reports these figures. Jarvis calculated them again with the code of the method, and not in a second way.")
        for name, group in run["groups"].items():
            role = "control" if name == run["control"] else "treatment"
            lines.append(f"{role.title()} {name}: {group['conversions']} conversions / {group['count']} users; rate {_metric(group['conversion_rate'])}.")
        for limitation in run["limitations"]:
            lines.append(f"Limitation: {limitation}")
    return lines

def _mean_text(row, key="mean_excess_change"):
    return row.get("comparison_mean") or _metric(row.get(key))


def _cost_text(row, precise=False):
    cost = row.get("round_trip_cost")
    return cost if precise or "comparison_mean" in row else _metric(cost)


def _finance_runs_text(lines, runs):
    lines.append("| Dataset | Status | n | Mean excess | Unit | Cost | Clears cost | Partition | Provenance | run_id | evidence_sha256 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for run in runs:
        lines.append("| " + " | ".join([
            _cell(run.get("dataset_id")),
            _cell(run.get("evidence_status")),
            _cell(run.get("sample_size")),
            _mean_text(run),
            _cell(run.get("unit")),
            _cost_text(run),
            _cell(_clears_word(run.get("clears_cost"))),
            _cell(run.get("partition")),
            _cell(run.get("provenance")),
            _cell(run.get("run_id")),
            _cell(run.get("evidence_sha256")),
        ]) + " |")


def _delta_phrase(name, value):
    if value is None:
        return f"{name} is missing"
    return f"{name} {_metric(value)}"


def _impact_sentence(value, unit):
    if value is None:
        return "Impact on the mean is not defined because the event is missing from one run or the sample sizes differ."
    suffix = f" {unit}" if unit else ""
    return f"Impact on the mean {_metric(value)}{suffix}."


def _cell(value):
    if value is None:
        return "Missing / N/A"
    return _shown(value)


def _metric(value):
    text = _cell(value)
    # Decimal writes a zero or a tiny number with an exponent, such as 0E-10.
    if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]{5,}|(?:\.[0-9]+)?[eE][+-]?[0-9]+)", text):
        return text
    with localcontext(rounding=ROUND_HALF_UP):
        style = "+.4f" if text.startswith("+") else ".4f"
        rounded = format(Decimal(text), style).rstrip("0").rstrip(".")
    return "0" if rounded in {"-0", "+0"} else rounded


def _clears_word(value):
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return None


def _arrow(pair):
    return f"{_metric(pair['original'])} -> {_metric(pair['revised'])}"


class _Audit:
    def __init__(self):
        self.checked = 0
        self.discrepancies = []
        self.allowed = set()
        self.precise = set()

    def comparison(self, path, displayed, source, cost):
        expected = source.get("comparison_mean")
        self.eq(path + ".comparison_mean", displayed.get("comparison_mean"), expected)
        if expected is not None:
            self.precise.update((expected, cost))

    def eq(self, path, plotted, source):
        self.checked += 1
        if plotted != source:
            self.discrepancies.append({"path": path, "plotted": plotted, "source": source})
            return
        for value in (plotted, source):
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, (int, Decimal)):
                self.allowed.add(str(value))
            elif isinstance(value, str):
                self.allowed.add(value)

    def fail(self, path, plotted, source):
        self.checked += 1
        self.discrepancies.append({"path": path, "plotted": plotted, "source": source})

    def finish(self, *, independent, recomputed, consistent, reason=None):
        if self.discrepancies:
            raise ValueError("Evidence view reconciliation failed: " + json.dumps(self.discrepancies, ensure_ascii=False))
        result = {
            "verified": True,
            "independent": independent,
            "recomputed_from_stored_rows": recomputed,
            "consistent_with_stored_result": consistent,
            "checked_values": self.checked,
            "discrepancies": [],
        }
        if reason:
            result["reason"] = reason
        return result


_RESULT_HEADINGS = {
    "Runs",
    "Historical comparison",
    "Training and holdout",
    "Cohort breakdown",
    "Event study",
    "Sensitivity",
    "Cumulative P&L and drawdown",
}
_NOT_INDEPENDENT = {
    "verified": False,
    "independent": False,
    "recomputed_from_stored_rows": False,
    "consistent_with_stored_result": None,
    "checked_values": 0,
    "discrepancies": [],
    "reason": "Reconciliation is not independent: this preview has no stored study rows.",
}


def _audit_decimal(value):
    if value is None or (isinstance(value, str) and not str(value).strip()):
        return None
    parsed = Decimal(str(value))
    if not parsed.is_finite():
        raise ValueError("A stored observation is not a finite number.")
    return parsed


def _audit_signed(value):
    text = str(value)
    if value > 0 and not text.startswith("+"):
        return "+" + text
    return text


def _audit_rows(rows, method, cost=None):
    """Replay the stored Decimal record and independently sum exact margins over cost."""
    if not isinstance(method, dict):
        raise ValueError("The stored analysis method is missing.")
    rule = method.get("benchmark") or {}
    before_key = method.get("before")
    after_key = method.get("after")
    if not isinstance(before_key, str) or not isinstance(after_key, str):
        raise ValueError("The stored analysis method needs before and after columns.")
    kind = rule.get("kind")
    column = rule.get("column")
    events = []
    values = []
    fee = Fraction(Decimal(cost)) if cost is not None else None
    margins = {}
    cohorts = {}
    order = []
    missed = defaultdict(int)
    missing_count = 0
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("A stored observation is not an object.")
        event_id = row.get("event_id")
        event_id = event_id.strip() if isinstance(event_id, str) else ""
        before = _audit_decimal(row.get(before_key))
        after = _audit_decimal(row.get(after_key))
        control = Decimal(0) if kind == "zero" else _audit_decimal(row.get(column))
        own = None if before is None or after is None else after - before
        excess = None if own is None or control is None else own - control
        cohort = row.get("cohort") or "unspecified"
        if cohort not in cohorts:
            order.append(cohort)
            cohorts[cohort] = []
        item = {
            "event_id": event_id,
            "cohort": cohort,
            "before": None if before is None else str(before),
            "after": None if after is None else str(after),
            "own_change": None if own is None else str(own),
            "control_change": None if control is None else str(control),
            "excess_change": None if excess is None else str(excess),
        }
        events.append(item)
        if excess is None:
            missing_count += 1
            missed[cohort] += 1
        else:
            cohorts[cohort].append(excess)
            values.append(excess)
            if fee is not None:
                margins[event_id] = Fraction(after) - (Fraction(before) + Fraction(control) + fee)
    count = len(values)
    total = sum(values, Decimal(0))
    mean = None if count == 0 else str(total / count)
    margin = sum(margins.values()) if margins else None
    exact = None if margin is None else fee + margin / count
    cohort_rows = []
    for name in order:
        bucket = cohorts[name]
        if not bucket:
            cohort_rows.append({
                "cohort": name,
                "events": 0,
                "mean_excess_change": None,
                "missing_count": missed[name],
                "status": "zero_eligible_events",
            })
        else:
            cohort_rows.append({
                "cohort": name,
                "events": len(bucket),
                "mean_excess_change": str(sum(bucket, Decimal(0)) / len(bucket)),
                "missing_count": missed[name],
                "status": "ok",
            })
    sensitivity = None
    if count >= 2:
        leave = []
        for item in events:
            if item["excess_change"] is None:
                continue
            loo = (total - Decimal(item["excess_change"])) / (count - 1)
            remaining = None if margin is None else margin - margins[item["event_id"]]
            crosses = None if margin is None else ((remaining > 0, remaining < 0) != (margin > 0, margin < 0))
            removed_mean = None if margin is None else fee + remaining / (count - 1)
            leave.append({
                "event_id": item["event_id"],
                "removed_excess_change": item["excess_change"],
                "mean_excess_change": str(loo),
                "clears_cost": None if remaining is None else remaining > 0,
                "crosses_cost": crosses,
                **_comparison(loo, removed_mean, cost),
            })
        loo_means = [Decimal(row["mean_excess_change"]) for row in leave]
        sensitivity = {
            "n": count,
            "full_mean": str(total / count),
            "min_mean": str(min(loo_means)),
            "max_mean": str(max(loo_means)),
            "leave_one_out": leave,
            "any_removal_crosses_cost": None if margin is None else any(row["crosses_cost"] for row in leave),
            **_comparison(mean, exact, cost),
        }
    return {
        "n": count,
        "mean": mean,
        "cost": cost,
        "clears_cost": None if margin is None else margin > 0,
        **_comparison(mean, exact, cost),
        "missing_count": missing_count,
        "events": events,
        "by_event": {item["event_id"]: item["excess_change"] for item in events if item["excess_change"] is not None},
        "cohorts": cohort_rows,
        "sensitivity": sensitivity,
    }


def _audit_pnl(ledger, marks):
    """Equity, drawdown and phase nets from stored marks, checked against the ledger when present."""
    if not isinstance(marks, list) or not marks:
        return None
    daily = {}
    for row in marks:
        daily[date.fromisoformat(row["date"])] = Decimal(str(row["net_pnl"]))
    by_day = defaultdict(list)
    if isinstance(ledger, list):
        for row in ledger:
            by_day[date.fromisoformat(row["date"])].append(Decimal(str(row["net_pnl"])))
    equity = peak = worst = Decimal(0)
    series = []
    phases = []
    for day in sorted(daily):
        reported = daily[day]
        if isinstance(ledger, list):
            contributed = sum(by_day[day], Decimal(0))
            if contributed != reported:
                raise ValueError(f"Stored ledger does not reconcile to the mark on {day}.")
        if reported < 0:
            phase = "drawdown"
        elif reported > 0:
            phase = "recovery" if equity < peak else "gain"
        else:
            phase = "flat"
        if not phases or phases[-1]["phase"] != phase:
            phases.append({"phase": phase, "start": str(day), "end": str(day), "net": Decimal(0)})
        phases[-1]["end"] = str(day)
        phases[-1]["net"] += reported
        equity += reported
        peak = max(peak, equity)
        drawdown = peak - equity
        worst = max(worst, drawdown)
        series.append({"date": str(day), "net": str(reported), "equity": str(equity), "drawdown": str(drawdown)})
    for phase in phases:
        phase["net"] = str(phase["net"])
    return {"net": str(equity), "maximum_drawdown": str(worst), "series": series, "phases": phases}


def _stored_matches(stored, indie, pnl):
    if not isinstance(stored, dict):
        return False
    cohorts = {
        row["cohort"]: {"events": row["events"], "mean_excess_change": row["mean_excess_change"]}
        for row in indie["cohorts"] if row["status"] == "ok"
    }
    matched = (
        stored.get("mean_excess_change") == indie["mean"]
        and stored.get("n") == indie["n"]
        and (stored.get("by_event") or {}) == indie["by_event"]
        and (stored.get("cohorts") or {}) == cohorts
    )
    if isinstance(stored.get("pnl"), dict) or pnl is not None:
        source = stored.get("pnl") if isinstance(stored.get("pnl"), dict) else {}
        matched = matched and pnl is not None and source.get("net") == pnl["net"] and source.get("maximum_drawdown") == pnl["maximum_drawdown"]
    return matched


def _known_token(token, allowed):
    if token in allowed:
        return True
    if token.startswith("+") and token[1:] in allowed:
        return True
    if token[:1] not in "+-" and ("+" + token) in allowed:
        return True
    return False


def _result_sections(text):
    chunks = []
    current = None
    buf = []
    for line in text.splitlines():
        if line.startswith("## "):
            if current in _RESULT_HEADINGS:
                chunks.append("\n".join(buf))
            current = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    if current in _RESULT_HEADINGS:
        chunks.append("\n".join(buf))
    return "\n".join(chunks)


def _identifiers(spec):
    found = []

    def add(value):
        if isinstance(value, str) and value and not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
            found.append(value)

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ("run_id", "dataset_id", "evidence_sha256", "provenance", "event_id", "cohort", "label", "question"):
                    add(item)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(spec)
    return sorted(found, key=len, reverse=True)


def _identifier_pattern(value):
    # Whole words and numbered IDs within each group cannot overlap one another.
    for pattern in (r"\w+", r"[^\W\d]\w*-\d+"):
        if re.fullmatch(pattern, value):
            return pattern
    return None


def _numeric_tokens(text, spec):
    cleaned = _result_sections(text)
    # Respect longest-first precedence across different shapes and compound names.
    for pattern, group in groupby(_identifiers(spec), _identifier_pattern):
        if pattern:
            names = set(group)
            cleaned = re.sub(rf"\b{pattern}\b", lambda m: " " if m[0] in names else m[0], cleaned)
        else:
            for value in group:
                cleaned = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", " ", cleaned)
    cleaned = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", cleaned)
    cleaned = re.sub(r"\b(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{32,}\b", " ", cleaned)
    return re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?!\w)", cleaned)


def _check_historical(audit, historical, independents):
    if historical["original"]["run_id"] not in independents or historical["revised"]["run_id"] not in independents:
        audit.fail("historical.runs", historical.get("original_mean"), None)
        return
    original = independents[historical["original"]["run_id"]]
    revised = independents[historical["revised"]["run_id"]]
    audit.eq("historical.original", historical["original_mean"], original["mean"])
    audit.eq("historical.revised", historical["revised_mean"], revised["mean"])
    for key, source in (("original", original), ("revised", revised)):
        audit.eq(f"historical.{key}.clears", historical[key + "_clears_cost"], source["clears_cost"])
        audit.eq(f"historical.{key}.summary.clears", historical[key]["clears_cost"], source["clears_cost"])
        audit.comparison(f"historical.{key}", historical[key], source, source["cost"])
    audit.eq("historical.delta", historical["delta"], str(Decimal(revised["mean"]) - Decimal(original["mean"])))
    left = {item["event_id"]: item for item in original["events"]}
    right = {item["event_id"]: item for item in revised["events"]}
    same_n = original["n"] == revised["n"] and original["n"]
    for event in historical["events"]:
        event_id = event["event_id"]
        for field in ("own_change", "control_change", "excess_change"):
            audit.eq(f"{event_id}.{field}.original", event[field]["original"], None if event_id not in left else left[event_id][field])
            audit.eq(f"{event_id}.{field}.revised", event[field]["revised"], None if event_id not in right else right[event_id][field])
        deltas = {}
        for field, name in (("own_change", "delta_own"), ("control_change", "delta_control"), ("excess_change", "delta_excess")):
            left_value = None if event_id not in left else left[event_id][field]
            right_value = None if event_id not in right else right[event_id][field]
            delta = None if left_value is None or right_value is None else _audit_signed(Decimal(right_value) - Decimal(left_value))
            deltas[name] = delta
            audit.eq(f"{event_id}.{name}", event[name], delta)
        delta_excess = deltas["delta_excess"]
        impact = None
        if same_n and delta_excess is not None:
            impact = _audit_signed(Decimal(delta_excess) / Decimal(original["n"]))
        audit.eq(f"{event_id}.impact", event["impact_on_mean"], impact)
    impacts = []
    changed_complete = True
    for event in historical["events"]:
        impact = event.get("impact_on_mean")
        if impact is not None:
            impacts.append(Decimal(impact))
        if event.get("changed") and impact is None:
            changed_complete = False
    share = None
    if impacts and changed_complete:
        move = Decimal(historical["delta"])
        if sum(impacts, Decimal(0)) == move and move != 0:
            share = "1"
    audit.eq("historical.share", historical.get("explained_share"), share)
    if share == "1":
        audit.allowed.add("100")


def _reconcile(spec, models, openui_lang, text_fallback, *, stored_rows):
    if not stored_rows:
        return dict(_NOT_INDEPENDENT)
    plotted = [model for model in models if model.get("plot")]
    if not plotted:
        return {
            "verified": True,
            "independent": True,
            "recomputed_from_stored_rows": False,
            "consistent_with_stored_result": None,
            "checked_values": 0,
            "discrepancies": [],
            "reason": "No plotted result was shown.",
        }
    if any("audit_input" not in model for model in plotted):
        return dict(_NOT_INDEPENDENT)
    audit = _Audit()
    independents = {}
    pnl_by_id = {}
    consistent = True
    by_id = {model["summary"]["run_id"]: model for model in models}
    for model in plotted:
        source = model["audit_input"]
        if model.get("generic"):
            try:
                projected = _generic_projection(model["finding"], source)
                displayed = [run for run in (spec.get("generic_metrics") or {}).get("runs", [])
                             if run.get("run_id") == projected["run_id"]]
                audit.eq(f"{projected['run_id']}.generic", displayed, [projected])
                audit.eq(f"{projected['run_id']}.n", model["summary"]["sample_size"], projected["n"])
                audit.allowed.add(str(projected["n"]))
            except (ValueError, KeyError, TypeError, InvalidOperation, ArithmeticError) as exc:
                audit.fail(model["summary"]["run_id"], "generic recompute failed", str(exc))
            continue
        try:
            cost = model["finding"].get("round_trip_cost")
            indie = _audit_rows(source["rows"], source["method"], cost if isinstance(cost, str) and cost.strip() else None)
            pnl = _audit_pnl(source.get("ledger"), source.get("marks")) if source.get("marks") else None
        except (ValueError, KeyError, TypeError, InvalidOperation, ArithmeticError) as exc:
            audit.fail(model["summary"]["run_id"], "recompute failed", str(exc))
            continue
        independents[model["summary"]["run_id"]] = indie
        pnl_by_id[model["summary"]["run_id"]] = pnl
        if not _stored_matches(source.get("stored_result"), indie, pnl):
            consistent = False
    for run in spec["runs"]:
        if not run.get("plotted"):
            audit.eq(f"{run.get('run_id')}.mean", run.get("mean_excess_change"), None)
            audit.eq(f"{run.get('run_id')}.n", run.get("sample_size"), None)
            audit.eq(f"{run.get('run_id')}.plotted", run.get("plotted"), False)
            continue
        if by_id[run["run_id"]].get("generic"):
            audit.eq(f"{run['run_id']}.n", run.get("sample_size"), by_id[run["run_id"]]["generic"]["n"])
            continue
        indie = independents.get(run["run_id"])
        if indie is None:
            continue
        audit.eq(f"{run['run_id']}.mean", run.get("mean_excess_change"), indie["mean"])
        audit.eq(f"{run['run_id']}.n", run.get("sample_size"), indie["n"])
        audit.eq(f"{run['run_id']}.clears", run.get("clears_cost"), indie["clears_cost"])
        audit.eq(f"{run['run_id']}.cost", run.get("round_trip_cost"), indie["cost"])
        audit.comparison(run["run_id"], run, indie, indie["cost"])
    historical = spec.get("historical_comparison")
    if historical:
        _check_historical(audit, historical, independents)
    cohorts = spec.get("cohort_breakdown")
    if cohorts:
        for run in cohorts["runs"]:
            indie = independents.get(run["run_id"])
            if indie is None:
                continue
            audit.eq(f"{run['run_id']}.overall.mean", run["overall"]["mean_excess_change"], indie["mean"])
            audit.comparison(f"{run['run_id']}.overall", run["overall"], indie, indie["cost"])
            audit.eq(f"{run['run_id']}.overall.n", run["overall"]["events"], indie["n"])
            audit.eq(f"{run['run_id']}.overall.missing", run["overall"]["missing_count"], indie["missing_count"])
            got = {row["cohort"]: row for row in indie["cohorts"]}
            for row in run["cohorts"]:
                source = got.get(row["cohort"])
                if source is None:
                    audit.fail(f"{row['cohort']}.missing-cohort", row["cohort"], None)
                    continue
                audit.eq(f"{row['cohort']}.events", row["events"], source["events"])
                audit.eq(f"{row['cohort']}.mean", row["mean_excess_change"], source["mean_excess_change"])
                audit.eq(f"{row['cohort']}.missing", row["missing_count"], source["missing_count"])
    study = spec.get("event_study")
    if study:
        for run in study["runs"]:
            indie = independents.get(run["run_id"])
            if indie is None:
                continue
            got = {item["event_id"]: item for item in indie["events"]}
            for event in run["events"]:
                source = got.get(event["event_id"])
                if source is None:
                    audit.fail(f"{event['event_id']}.missing-event", event["event_id"], None)
                    continue
                for field in ("before", "after", "own_change", "control_change", "excess_change"):
                    audit.eq(f"{event['event_id']}.{field}", event.get(field), source[field])
                audit.eq(f"{event['event_id']}.missing", event.get("missing"), source["excess_change"] is None)
    sensitivity = spec.get("sensitivity")
    audit.eq("sensitivity.runs", [run["run_id"] for run in (sensitivity or {}).get("runs", [])],
             [key for key, source in independents.items() if source["sensitivity"]])
    if sensitivity:
        for run in sensitivity["runs"]:
            indie = independents.get(run["run_id"])
            if indie is None or not indie.get("sensitivity"):
                audit.fail(f"{run['run_id']}.sensitivity", run.get("full_mean"), None)
                continue
            source = indie["sensitivity"]
            audit.eq(f"{run['run_id']}.loo.cost", run["round_trip_cost"], indie["cost"])
            audit.comparison(f"{run['run_id']}.loo", run, source, indie["cost"])
            audit.eq(f"{run['run_id']}.loo.any", run["any_removal_crosses_cost"], source["any_removal_crosses_cost"])
            audit.eq(f"{run['run_id']}.loo.full", run["full_mean"], source["full_mean"])
            audit.eq(f"{run['run_id']}.loo.min", run["min_mean"], source["min_mean"])
            audit.eq(f"{run['run_id']}.loo.max", run["max_mean"], source["max_mean"])
            audit.eq(f"{run['run_id']}.loo.n", run["n"], source["n"])
            audit.eq(f"{run['run_id']}.loo.count", len(run["leave_one_out"]), len(source["leave_one_out"]))
            for row, item in zip(run["leave_one_out"], source["leave_one_out"]):
                path = f"{run['run_id']}.{item['event_id']}.loo"
                for field in ("event_id", "removed_excess_change", "mean_excess_change", "clears_cost", "crosses_cost"):
                    audit.eq(f"{path}.{field}", row.get(field), item[field])
                audit.comparison(path, row, item, indie["cost"])
    pnl = spec.get("pnl_drawdown")
    if pnl:
        for run in pnl["runs"]:
            source = pnl_by_id.get(run["run_id"])
            if source is None:
                audit.fail(f"{run['run_id']}.pnl", run.get("net"), None)
                continue
            audit.eq(f"{run['run_id']}.pnl.net", run.get("net"), source["net"])
            audit.eq(f"{run['run_id']}.pnl.dd", run.get("maximum_drawdown"), source["maximum_drawdown"])
            points = {point["date"]: point for point in source["series"]}
            for point in run.get("series") or []:
                item = points.get(point["date"])
                if item is None:
                    audit.fail(f"{point['date']}.missing", point["date"], None)
                    continue
                audit.eq(f"{point['date']}.net", point["net"], item["net"])
                audit.eq(f"{point['date']}.equity", point["equity"], item["equity"])
                audit.eq(f"{point['date']}.drawdown", point["drawdown"], item["drawdown"])
            phases = source["phases"]
            shown = run.get("phases") or []
            audit.eq(f"{run['run_id']}.phases", len(shown), len(phases))
            for index, phase in enumerate(shown):
                item = phases[index] if index < len(phases) else {}
                audit.eq(f"{run['run_id']}.phase.{index}.name", phase.get("phase"), item.get("phase"))
                audit.eq(f"{run['run_id']}.phase.{index}.start", phase.get("start"), item.get("start"))
                audit.eq(f"{run['run_id']}.phase.{index}.end", phase.get("end"), item.get("end"))
                audit.eq(f"{run['run_id']}.phase.{index}.net", phase.get("net"), item.get("net"))
    if re.search(r"\b(None|null|nan|NaN)\b", text_fallback):
        audit.fail("text.blank-number", "None, null, or nan", "a word for what is missing")
    display_values = {_metric(value) for value in audit.allowed} | audit.precise
    for token in _numeric_tokens(text_fallback, spec):
        if not _known_token(token, display_values):
            audit.fail("text.number", token, "an independently recomputed value")
    if spec.get("generic_metrics"):
        expected_lines = _generic_text_lines(spec["generic_metrics"])
        expected_block = "\n".join(expected_lines).lstrip("\n")
        marker = _generic_heading(spec["generic_metrics"]) + "\n"
        actual_block = text_fallback.split(marker, 1)[1].split("\n## ", 1)[0].rstrip()
        audit.eq("text.generic", marker + actual_block, expected_block.rstrip())
    # Compare complete data bindings, including signs, labels and field positions.
    bindings = dict(line.split(" = ", 1) for line in openui_lang.split("\n")[1:])
    record = loads(bindings.pop("record"))
    record.update({name: loads(bindings[name]) if name in bindings else None for name in _PANELS})
    if record != spec or bindings.keys() - _PANELS.keys():
        audit.fail("openui.bindings", "mismatched", "reconciled view")
    custom_metrics = any(model.get("generic") and
                         (model["audit_input"]["method"].get("module") != "software_ab" and
                          model["audit_input"]["method"].get("id") != "software-ab")
                         for model in plotted)
    if custom_metrics:
        result = audit.finish(independent=False, recomputed=True, consistent=consistent,
                              reason="Custom metrics were verified by the saved recipe; only the displayed projection was independently checked.")
        return result
    return audit.finish(
        independent=True,
        recomputed=True,
        consistent=consistent,
        reason="Recomputed from stored observation rows." if consistent else "Recomputed from stored rows, and the stored result differs.",
    )

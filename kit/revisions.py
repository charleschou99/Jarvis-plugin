"""Current support of a historical conclusion. Never change the original observation or open data.

A numeric replacement is another completed training calculation, pinned to the same approved
order and observation window. It may withdraw a premise or refresh it. It cannot upgrade a
grade, validate a result or confer permission to run an experiment.
"""
from collections import Counter
from decimal import Decimal
import re
import sqlite3

from . import checks, exposure, gate, outcomes, standing
from .store import Journal, coded, digest

ID = re.compile(r"[0-9a-f]{32}")
SHA = re.compile(r"[0-9a-f]{64}")
POSITIVE = {"validated", "promising"}
STOP = "Pause the dependent recommendation. Review the changed evidence before proposing another test."
UNAVAILABLE = "Supporting evidence is missing, changed, withdrawn or unavailable to this request."
DEPTH = 32


def reference(value):
    return (isinstance(value, dict) and set(value) == {"run_id", "evidence_sha256"} and
            isinstance(value["run_id"], str) and ID.fullmatch(value["run_id"]) is not None and
            isinstance(value["evidence_sha256"], str) and SHA.fullmatch(value["evidence_sha256"]) is not None)


def shape(item):
    links = item.get("depends_on", [])
    return (isinstance(links, list) and len(links) <= 32 and all(reference(x) for x in links)
            and len({x["run_id"] for x in links}) == len(links)
            and ("replacement" not in item or reference(item["replacement"]) and item.get("conclusion") in {"inconclusive", "superseded", "unsupported"})
            and all(x["run_id"] != item["run_id"] for x in links + ([item["replacement"]] if "replacement" in item else [])))


def _evidence(db, state, rid, expected=None):
    if not gate.readable([rid], lambda v: [v], studies=True):
        raise ValueError(UNAVAILABLE)
    run = db.get(rid)
    if (run["action"] != "study" or run["status"] != "ok" or standing.notes(state, rid)
            or outcomes.refused(db, run) or (expected and outcomes._project(db, run)[1] != expected)):
        raise ValueError(UNAVAILABLE)
    return run


def _population(db, run):
    """Equal economic observations, independent of CSV row order and corrected return values."""
    approved = db.get(run["parent"])["output"]["approved"]
    method = approved.get("analysis_method") or {}
    spec = approved.get("specification") or {}
    columns = {name for pair in exposure.WINDOWS for name in pair}
    columns.update((*exposure.WHO, *exposure.SOURCE, *exposure.AVAILABLE, "event_id", "date", "session",
                    "cohort", "decision_at", "decision_date", "group", "trade_id"))
    for name in ("instrument", "instrument_column", "issuer", "session", "date_column", "group_by", "cohort"):
        if isinstance(method.get(name), str):
            columns.add(method[name])
    for clause in (spec.get("aggregation"), spec.get("population"), spec.get("timing")):
        if isinstance(clause, dict):
            for key in ("by", "column", "instrument", "date", "group_by"):
                if isinstance(clause.get(key), str):
                    columns.add(clause[key])
    keys = sorted(columns)
    return Counter(tuple((k, row[k]) for k in keys if k in row) for row in run["input"]["rows"])


def _replacement(db, before, after):
    a, b = (item["input"]["input_provenance"]["observations"] for item in (before, after))
    if (before["id"] == after["id"] or before["parent"] != after["parent"]
            or a["role"] != "training" or b["role"] != "training" or not a.get("source")
            or any(a.get(k) != b.get(k) for k in ("source", "kind", "evidence", "training_through", "row_count"))
            or before["output"].get("unit") != after["output"].get("unit")
            or a["sha256"] == b["sha256"] or a["version"] == b["version"]
            or _population(db, before) != _population(db, after)
            or Counter(outcomes.observation_dates(db, before)) != Counter(outcomes.observation_dates(db, after))):
        raise ValueError("A correction needs a distinct registered version of the same training study, source, cohort and dates.")


def _decision(db, run):
    order = db.get(run["parent"])["output"]
    brief = order["approved"]
    criteria = brief["validation_criteria"]
    fact = outcomes.readable(db, run)
    if checks.deducts_no_cost(order):
        net = checks._paired_net_mean(order, fact, rows=run["input"]["rows"])
        limit = checks.paired_limit(order)
        mean, threshold = checks._period_decimal(net, [limit]), checks._period_decimal(limit)
        passed = net > limit
    else:
        mean, threshold = Decimal(str(fact["mean_excess_change"])), Decimal(str(criteria["mean_excess_above"]))
        if not mean.is_finite() or not threshold.is_finite():
            raise ValueError("The decision measure must be finite.")
        passed = mean > threshold
    passed = passed and fact["n"] >= criteria["min_sample_size"]
    return {"run_id": run["id"], "evidence_sha256": outcomes._project(db, run)[1],
            "version": run["input"]["input_provenance"]["observations"]["version"],
            "mean": str(mean), "unit": fact.get("unit") or brief.get("unit"), "above": str(threshold),
            "n": fact["n"], "minimum": criteria["min_sample_size"], "met": passed}


def _latest(history, damaged, rid):
    seq, item = history.get(rid, [(0, {})])[-1]
    if max((*damaged.get(rid, ()), *damaged.get(None, ())), default=0) > seq:
        raise ValueError(UNAVAILABLE)
    return item


def _pointer(item, allow_old):
    if item.get("replacement"):
        return item["replacement"]
    # Compatibility with prior dated interpretations. Only an exact, unique study ID can
    # suggest a replacement. Verify both calculations and their shared design below.
    if allow_old and item.get("conclusion") in {"inconclusive", "superseded", "unsupported"}:
        named = set(gate.mentioned(item.get("rationale", "")))
        if len(named) == 1:
            return {"run_id": named.pop()}


def _links(history, run, item):
    """A later note cannot silently remove an earlier, explicit premise of this result."""
    refs = {}
    for report in [*(entry for _, entry in history.get(run["id"], ())), item]:
        for ref in report.get("depends_on", []):
            if refs.setdefault(ref["run_id"], ref["evidence_sha256"]) != ref["evidence_sha256"]:
                raise ValueError(UNAVAILABLE)
    for ref in run["input"].get("prerequisites", []):
        if not reference(ref) or refs.setdefault(ref["run_id"], ref["evidence_sha256"]) != ref["evidence_sha256"]:
            raise ValueError(UNAVAILABLE)
    if training := run["input"].get("training_run_id"):
        refs.setdefault(training, None)
    return refs


def scope_receipt(note):
    """Detect damage to the recorded scope. This local checksum cannot witness a complete restore."""
    check = note["history_check"]
    return digest(["validation-scope-v1", note["run_id"], note["evidence_sha256"], check["scope"], check["anchor_required"]])


def anchor_issue(entries):
    """A later opinion cannot relax earlier requirements. Keep a damaged scope visible as a blocker."""
    for _, note in entries:
        if "history_check" not in note and "saved_scope_sha256" not in note:  # Earlier decisions.
            continue
        check = note.get("history_check")
        if (not isinstance(check, dict) or check.get("scope") != "selected_register"
                or type(check.get("anchor_required")) is not bool or note.get("saved_scope_sha256") != scope_receipt(note)):
            return "anchor_damaged"
        if exposure.anchor_missing(note):
            return "anchor_missing"


def _resolve(state, db, history, damaged, rid, path, *, entry=None, required=None):
    if len(path) >= DEPTH or rid in path:
        raise ValueError("A circular or unresolved dependency cannot support a recommendation.")
    run = _evidence(db, state, rid, required)
    item = _latest(history, damaged, rid) if entry is None else entry
    if anchor_issue(history.get(rid, ())):
        raise ValueError(UNAVAILABLE)
    if item.get("evidence_sha256") and item["evidence_sha256"] != outcomes._project(db, run)[1]:
        raise ValueError(UNAVAILABLE)
    if item.get("conclusion") == "validated" and item.get("attempts"):
        from . import attempts
        if attempts.disputed_history(state, rid, item["attempts"]):
            raise ValueError(UNAVAILABLE)
    links = _links(history, run, item)
    approved_basis = {link["run_id"] for link in run["input"].get("prerequisites", [])}
    rows = []
    for source, stamp in links.items():
        original = _evidence(db, state, source, stamp)
        current = original
        touched = {rid, *path}
        source_item = _latest(history, damaged, source)
        while True:
            if current["id"] in touched or len(touched) >= DEPTH:
                raise ValueError(UNAVAILABLE)
            touched.add(current["id"])
            cited = any(source in gate.mentioned(note.get("rationale", "")) for _, note in history.get(rid, ()))
            pointer = _pointer(source_item, cited or source in gate.mentioned(item.get("rationale", "")))
            if pointer is None and any(note.get("replacement") for _, note in history.get(current["id"], ())):
                raise ValueError(UNAVAILABLE)
            if pointer is None:
                break
            if source_item["evidence_sha256"] != outcomes._project(db, current)[1]:
                raise ValueError(UNAVAILABLE)
            revised = _evidence(db, state, pointer["run_id"], pointer.get("evidence_sha256"))
            _replacement(db, current, revised)
            current = revised
            source_item = _latest(history, damaged, current["id"])
        # An ordinary training run and its independent holdout can legitimately disagree.
        # Only a declared premise, or a superseding correction, replaces that assessment.
        if (source_item.get("conclusion") == "superseded" or
                (stamp is not None and source_item.get("conclusion") == "unsupported") or
                (source in approved_basis and source_item.get("conclusion") not in POSITIVE)):
            raise ValueError("A cited conclusion was withdrawn or superseded without a usable replacement.")
        if current["id"] != original["id"]:
            rows.append({"replaces": source, **_decision(db, current)})
        if source_item.get("conclusion") == "validated" or _links(history, current, source_item):
            rows.extend(_resolve(state, db, history, damaged, current["id"], path | {rid}))
    return rows


def _result(rows):
    if not rows:
        return None
    supported = all(row["met"] for row in rows)
    notes = [f'Training version {row["version"]} gives {row["mean"]} {row["unit"] or ""}. '
             f'The approved rule requires more than {row["above"]} and at least {row["minimum"]} observations. '
             f'This calculation {"meets" if row["met"] else "does not meet"} that rule.' for row in rows]
    return {"status": "refreshed" if supported else "suspended", "current": rows, "reason": " ".join(notes),
            "next_step": "Use the corrected calculation and keep the original study as history." if supported else STOP}


def linked(entries):
    """A later opinion never cancels the provenance of an earlier reliance decision."""
    return any(note.get("depends_on") for _, note in entries) or bool(anchor_issue(entries))


def support(state, rid, *, stored=None, entry=None, required=False, saved=None):
    """A nonempty value names a material change or a question that needs resolution."""
    from . import interpretations
    try:
        history, damaged = stored if stored is not None else interpretations._stored(state)
        item = entry or _latest(history, damaged, rid)
        if issue := anchor_issue(history.get(rid, ())):
            return {"status": "suspended", "reason": exposure.REVIEW[issue], "next_step": STOP,
                    "history_check": exposure.history_check(None, issue)}
        if saved in POSITIVE and item.get("conclusion") != saved:
            return {"status": "suspended", "reason": "The saved conclusion is no longer the current one. Recall this study for the latest decision.", "next_step": STOP}
        if not required and item.get("conclusion") not in POSITIVE and not linked(history.get(rid, ())):
            return None
        db = Journal.reader(state)
        try:
            db.db.execute("BEGIN")
            return _result(_resolve(state, db, history, damaged, rid, set(), entry=item))
        finally:
            db.db.close()
    except (OSError, sqlite3.Error):
        if not (entry or saved or required):
            # A missing notebook cannot invalidate an independently checked calculation.
            return {"status": "unavailable", "reason": "The conclusions file cannot be read. Only the recorded calculation is available.", "next_step": STOP}
        return {"status": "suspended", "reason": UNAVAILABLE, "next_step": STOP}
    except (ValueError, KeyError, IndexError, TypeError, ArithmeticError, AttributeError):
        return {"status": "suspended", "reason": UNAVAILABLE, "next_step": STOP}


def require(state, entry):
    from . import interpretations
    if not shape(entry):
        raise coded("request_invalid", "Give distinct evidence references with a run ID and exact evidence hash. A replacement belongs on the earlier conclusion.")
    rid = entry["run_id"]
    if entry.get("replacement") or entry.get("depends_on"):
        for link in [*entry.get("depends_on", []), *([entry["replacement"]] if entry.get("replacement") else [])]:
            gate.record(link["run_id"])
        db = Journal.reader(state)
        try:
            db.db.execute("BEGIN")
            run = _evidence(db, state, rid, entry["evidence_sha256"])
            if entry.get("replacement"):
                point = entry["replacement"]
                new = _evidence(db, state, point["run_id"], point["evidence_sha256"])
                _replacement(db, run, new)
                if new["created"] <= run["created"]:
                    raise ValueError("Only a later calculation can replace a prior version.")
            if entry.get("depends_on"):
                _resolve(state, db, *interpretations._stored(state), rid, set(), entry=entry)
        except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as error:
            raise coded("evidence_not_verified", f"Cannot link these studies. {error}") from None
        finally:
            db.db.close()
    if entry["conclusion"] in POSITIVE:
        history = interpretations._stored(state)
        for item in (None, entry):
            result = support(state, rid, stored=history, entry=item)
            if result and result["status"] == "suspended":
                raise coded("evidence_not_verified", f'{result["reason"]} {STOP}')


def reserved(grade, change):
    """Only a dated label survives reassessment. A previous clear answer is never active."""
    result = {"grade": "exploratory", "statement": change["reason"], "reasons": [change["reason"]]}
    if "history_check" in change or "history_check" in grade:
        result["history_check"] = change.get("history_check") or grade["history_check"]
    prior = grade.get("grade_when_supported", grade["grade"])
    if change.get("current") and prior != "exploratory":
        result["grade_when_supported"] = prior
    return result


def apply(finding, change):
    if not change:
        return
    finding["support"] = change
    if "history_check" in change:
        finding["history_check"] = change["history_check"]
    finding["conclusion_note"] = change["reason"]
    if finding.get("conclusion") in {"unsupported", "superseded"}:
        return
    if change["status"] == "suspended":
        finding.update(conclusion="inconclusive", revisit=STOP)
        finding.pop("rationale", None)
        finding.pop("grade", None)
    elif finding.get("conclusion") in POSITIVE:
        finding["rationale"] = change["reason"]
        finding["revisit"] = change["next_step"]

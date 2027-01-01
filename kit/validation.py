"""Narrow qualification of an explicit interpretation, never an execution path."""
from decimal import Decimal
from fractions import Fraction
import sqlite3

from . import answer, approval, attempts, checks, datasets, engine, exposure, grades, outcomes, panel_spec, plan, profiles, readiness, scope, specification, standing
from .store import Journal, coded, digest, now


def _identities(db, run):
    rows = (run["input"] or {}).get("rows", [])
    if rows:
        order = db.get(run["parent"])
        approved = engine.require_approval(db, order["parent"])
        method = profiles.analysis_method(approved["brief"])
        module = method.get("module")
        if module == "software_ab":
            return set()
        if module != "paired_event_change" and all("event_id" not in row for row in rows):
            return set()
    dates = outcomes.observation_dates(db, run)
    identities = set()
    for session, row in zip(dates, rows, strict=True):
        event = row["event_id"]
        if not isinstance(event, str) or not event.strip():
            raise coded("evidence_incomplete", "Incomplete event identity in validation evidence.")
        identities.add((session, event.strip()))
    return identities


def require_scope(state, run_id):
    """Only work inside today's scope can be newly promoted. Reading an earlier promotion does not ask."""
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
        if run["action"] != "study":
            return
        with scope.guard(state, "validate", run_id=run_id):
            scope.check_promotion(engine.approved_scope(state, db, run["parent"], "study"))
        if run["status"] == "ok" and "exposure" not in run["output"] and "training_run_id" in run["output"]:
            raise coded("looks_not_recorded", "This result was recorded before earlier looks were tracked, so it cannot be shown that its events were new. "
                                              "It remains exploratory.")
    finally:
        db.db.close()


def require_new(state, run_id):
    """Record any scope refusal only during an actual promotion, never when displaying a grade."""
    db = Journal.reader(state)
    try:
        with scope.guard(state, "validate", run_id=run_id):
            _eligible(state, db, db.get(run_id))
    finally:
        db.db.close()


def _eligible(state, db, run):
    """Check the shared register and catalogue against the same run that is being graded."""
    result = run["output"]
    if result.get("exposure", {}).get("checked_against") != "shared register":
        raise coded("register_not_shared", "This holdout was compared with this records folder only, so another folder may have used it before. The result remains exploratory. "
                                           "Setting JARVIS_EXPOSURE_FILE now does not change that, because this holdout is open. Set it to a file outside every records folder before the next one is opened.")
    try:
        catalog = datasets.registry(engine.ROOT)
    except (OSError, ValueError) as problem:
        why = str(problem) if type(problem) is ValueError else "It is missing or cannot be read."
        raise coded("registry_invalid", f"What trades in the data cannot be checked, because the list of datasets cannot be used. {why} Correct it, then record the conclusion again.") from None
    assets = engine.approved_assets(state, db, run["parent"])
    observations = result["input_provenance"]["observations"]
    scope.check_observations(db.get(run["parent"])["output"]["approved"], observations["dataset_id"], catalog,
                             confirmation=observations.get("role") == "confirmation")
    for item in result["input_provenance"].values():
        name, entry = item["dataset_id"], catalog.get(item["dataset_id"], {})
        if not entry or entry["sha256"] != item["sha256"]:
            raise coded("dataset_unknown", f"The list of datasets does not hold {name} as this study used it, so what trades in it cannot be checked. "
                                           "Put its entry back, then record the conclusion again.")
        if entry.get("asset_class") is None:
            raise coded("asset_class_missing", f"The list of datasets does not say what trades in {name}, so the result remains exploratory. The person who knows the file can add asset_class "
                                               f"to its entry and write there what really trades in it: {', '.join(scope.ASSET_CLASSES)}. If nothing trades in it, leave it out: such data validates nothing here.")
        scope.check_data(name, entry["asset_class"], assets)


def meets(n, mean, criteria, cost, module):
    """Whether a result meets the criteria of its own brief.

    An event method deducts no cost itself, so a stated cost is compared with its mean. The mean of the other study types is net already.
    """
    mean = mean if isinstance(mean, Fraction) else Decimal(str(mean))
    net = scope.capabilities(module)["study_type"] in ("portfolio", "prediction")
    return n >= criteria["min_sample_size"] and mean > Decimal(criteria["mean_excess_above"]) and (net or cost is None or mean > Decimal(str(cost)))


def study_meets(brief, run):
    """Check the original gross criterion against the recorded observations when available."""
    result, method = run["output"], profiles.analysis_method(brief) or {}
    order = {"approved": brief, "analysis_method": method}
    mean = result["mean_excess_change"]
    if checks.deducts_no_cost(order):
        mean = checks.paired_gross(order, result, rows=(run.get("input") or {}).get("rows"))
    return meets(result["n"], mean, brief["validation_criteria"], brief.get("round_trip_cost"), method.get("module"))


# The columns that date an observation, by what a method or a specification calls them and by their usual names.
_DATED = ("decision_column", "entry_column", "exit_column", "session_column", "outcome_start_column", "outcome_end_column")
_USUAL = ("date", "decision_at", "decision_time", "decision_date", "signal_at", "signal_time", "signal_date", "outcome_start", "outcome_end",
          *(name for pair in exposure.WINDOWS for name in pair))


def _dates(db, run, brief):
    """Every date of every row that was given to a holdout study. A row that a rule left out counts too: it was in the file that was opened."""
    split = datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"]) or {}
    return dates_of(run["input"]["rows"], brief, (split.get("rule") or {}).get("date_column"))


def dates_of(rows, brief, split_column):
    """Every date of these observations, by the columns that date one. An availability date is not among them: a forecast may use old information."""
    method, stated = brief["analysis_method"], brief.get("specification") or {}
    names = {*_USUAL, *(method.get(name) for name in _DATED), split_column,
             *((stated.get(clause) or {}).get("column") for clause in ("timestamps", "splits"))}
    wanted = {exposure._name(name) for name in names if isinstance(name, str)}
    columns = [name for name in {name for row in rows for name in row} if exposure._name(name) in wanted]
    return sorted({str(row[name]).strip() for row in rows for name in columns if name in row})


def _custody(db, run):
    """Who could have read the holdout, if this Jarvis can tell. ``grades`` says "not technically enforced" for None."""
    if run["output"].get("training_run_id") and run["output"]["input_provenance"]["observations"]["role"] == "holdout" and (
            opened := readiness.opening(db, run["output"]["training_run_id"])):
        return readiness.weakest(opened["custody"])  # As it was when the holdout was opened. What it is now shows nothing about then.
    try:
        from . import custody
    except ImportError:
        return None
    try:
        catalog = datasets.registry(engine.ROOT)
        found = [custody.status(catalog[item["dataset_id"]]) for item in run["output"]["input_provenance"].values()]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return readiness.weakest(found)


_OTHER_FORM = "This method gives its result under a name of its own, so Jarvis cannot compare it with the approved criteria. Read the result itself against them."


def _in_another_form(result, module):
    """Whether a method without a typed specification names its result in its own way. A typed method always gives ``mean_excess_change``, so without it that record is damaged. So is one that holds no result at all."""
    metadata = {"input_provenance", "training_run_id", "exposure", "n", "mean_excess_change"}
    return (result.get("mean_excess_change") is None and module not in specification.METHODS and module not in panel_spec.METHODS
            and any(key not in metadata and value is not None for key, value in result.items()))


def _graded(db, run, order, brief, blockers, counted, again):
    """The grade of one study from its records and the clock of this machine. ``counted["tries"]`` are the attempts that set the mark for its result."""
    result, criteria, method = run["output"] or {}, brief.get("validation_criteria"), brief["analysis_method"]
    if outcomes._execution_status(db, run, order["output"]) is False or checks.legacy_ledger_problem(order["output"], result) or (checks.has_scheduled_costs(order["output"]) and
                                                               not outcomes._schedule_agrees(db, run, order["output"])):
        raise coded("evidence_incomplete", plan.COSTS_UNVERIFIED)
    held = (run["status"] == "ok" and all(item["role"] in ("holdout", "confirmation") for item in result["input_provenance"].values()))
    if other := bool(criteria) and held and _in_another_form(result, method.get("module")):
        # Nothing shows that it met its criteria, so it stays an idea whatever else is known.
        blockers = [*(["Nobody checked whether anything blocks this result."] if blockers is None else blockers), _OTHER_FORM]
    met = bool(criteria) and held and not other and study_meets(brief, run)
    unranged = plan.no_interval(method)  # Said also for a result that names its mean in its own way: it has no range either.
    shows = answer.read(order["output"], (run["input"] or {}).get("rows"), result, counted.get("tries"),
                        inputs=run["input"]) if held and (unranged or not other) else None
    able = scope.capabilities(method.get("module"))
    if again:
        # What the installed method can do today says nothing about a result that an earlier version of it reached.
        able = {**able, "grades": list(grades.GRADES)}
    found = grades.grade({
        "approved_at": approval.approved_at(db, order["parent"]), "dates": _dates(db, run, brief) if held else [], "now": now(),
        "exposure": (result.get("exposure") or {}) if held else None,  # Older results do not say whether their holdout was new.
        "blockers": blockers, "claim": (brief.get("evidence_plan") or {}).get("claim"),
        "criteria": {"met": met and shows["clear"], "statement": "The result meets the approved criteria, and it is no clear answer." if met else "The result does not meet the approved criteria."} if criteria else None,
        "attempts": counted, "capabilities": able, "custody": None if again else _custody(db, run)})
    if held:
        found["history_check"] = exposure.history_check(result.get("exposure"))
        if found["grade"] == "confirmed":
            found["statement"] += " " + exposure.HISTORY_SCOPE
    if other:
        return {**found, "criteria_met": None, **({"answer": shows, "statement": f"{found['statement']} {shows['statement']}{_limits(brief)}"} if shows else
                                                  {"statement": f"{found['statement']}{_limits(brief)}"})}
    # What the numbers themselves say stands beside every grade, whatever it is.
    return {**found, "criteria_met": bool(met and shows["clear"]) if criteria else None, "answer": shows, "statement": f"{found['statement']} {shows['statement']}{_limits(brief)}"} if shows else found


def _limits(brief):
    """What a reader of the result has to know about its kind and its data, in the words of Jarvis."""
    planned = brief.get("evidence_plan")
    state, words = plan.version(planned)
    return "".join(f" {said}" for said in (plan.ranks(brief), None if not planned or state in ("as_first_known", "never_revised") else f"The version of the data: {words}.") if said)


def require_promising(state, run_id):
    """Refuse the conclusion ``promising`` for what is no more than an idea, and for a result that missed what was fixed before it.

    An approval from before the evidence rules of 0.8.1 keeps its path. Its conclusions said less then, and they still do.
    """
    db = Journal.reader(state)
    try:
        if not readiness.by_these_rules(db, db.get(run_id)):
            return
    finally:
        db.db.close()
    found = grade(state, run_id)
    if found["grade"] == "exploratory":
        raise coded("not_promising", f"This result is exploratory, so it is an idea and no evidence that can be called promising. {found['statement']} Record inconclusive or unsupported instead.")
    if not found.get("criteria_met"):
        why = "The approved brief has no structured validation criteria to compare with this result." if found.get("criteria_met") is None else found["answer"]["statement"] if (
            found["answer"]["clear"] is False) else "The result does not meet the approved criteria."
        raise coded("not_promising", f"This result cannot be called promising. {why} Record inconclusive or unsupported instead.")


STORED = object()


def _against(db, run):
    """What stands against a result: the blockers stored when its holdout was opened, and what was found against the design or the result since.
    None if nothing was stored at the opening."""
    training_id = (run["output"] or {}).get("training_run_id") or run["id"]
    if (opened := readiness.opening(db, training_id)) is None:
        return None
    found = [*checks.blockers(opened["findings"]), *readiness.against_design(db, db.get(training_id)), *(readiness.against_design(db, run) if run["id"] != training_id else ())]
    if any(item["evidence"] != "operator_registered" for item in run["output"]["input_provenance"].values()):
        found.append("The data is synthetic, so it shows nothing about a market.")
    return found


def _row_faults(db, run):
    """What its own rows show, because only the training rows were checked before."""
    return [item["statement"] if "data_version" in item["evidence"] else f"The rows of this result have a fault that the training rows did not show. {item['statement']}" for item in readiness.faults(db, run)] if run["output"].get("training_run_id") else []


def _prior_validation(state, run_id):
    """Enforce prior reference requirements and return the evidence hash of any validation still in force."""
    from . import interpretations, revisions
    try:
        history, damaged = interpretations._stored(state)
    except sqlite3.Error:
        return None
    entries = history.get(run_id)
    if not entries:
        return None
    if issue := revisions.anchor_issue(entries):
        raise coded(issue, exposure.REVIEW[issue])
    last, item = entries[-1]
    if (item.get("conclusion") == "validated" and "grade" in item
            and all(seq < last for name in (run_id, None) for seq in damaged.get(name, ()))):
        return item["evidence_sha256"]


def grade(state, run_id, *, blockers=STORED, counted=None, again=False):
    """The grade of a finished study as of today. ``blockers`` are the findings that stand against it, or None if nobody looked.
    Without it they are read from the records, see ``_against``. None were stored for an approval from before 0.8.1.

    ``counted`` says that the caller has judged the attempts already. Without it they are counted here.
    ``again`` reads a grade that was already reached: neither the method nor the custody of today is asked.
    """
    asked, counted = counted is None, counted or attempts.known(state, run_id)
    db = Journal.reader(state)
    try:
        db.db.execute("BEGIN")
        run = db.get(run_id)
        if run["action"] != "study" or run["status"] != "ok":
            raise coded("study_required", "Only a finished study has a grade.")
        order = db.get(run["parent"])
        if blockers is STORED:
            blockers = _against(db, run) if readiness.by_these_rules(db, run) else ["The design was approved before the evidence rules of 0.8.1."]
            if blockers is not None:
                blockers += _row_faults(db, run)
        brief = engine.require_approval(db, order["parent"])["brief"]
        found = _graded(db, run, order, brief, blockers, counted, again)
        confirmed = found["grade"] == "confirmed"
        prior = _prior_validation(state, run_id) if confirmed else None
        if (again or not asked) and confirmed:
            outcomes._original(db, run, independent=True)
        if asked and not again:
            # Checked for every grade: an answer under a low grade is quoted too. A recorded decision does not excuse it. Only changes to later policy or attempts are immaterial to it.
            try:
                training = run["output"].get("training_run_id")
                studies = [run, db.get(training)] if training or confirmed else [run]
                known = [(outcomes.require_receipt if confirmed else outcomes.intact)(db, one) for one in studies]
            except (ValueError, sqlite3.Error) as problem:
                if getattr(problem, "code", None) in exposure.REVIEW:
                    raise
                raise coded("evidence_incomplete", "The result or its training evidence cannot be verified against the original records.") from None
            if not confirmed:
                if not all(known):
                    raise coded("evidence_incomplete", "No original record is left to verify this result. Do not rely on its numbers.")
                return found
            if prior is not None and prior == known[0]:
                return found
            try:
                _eligible(state, db, run)
            except ValueError as problem:
                return _graded(db, run, order, brief, [*blockers, str(problem)], counted, again)
            try:
                attempts.require_counted(state, run_id)
            except ValueError as problem:
                found = _graded(db, run, order, brief, blockers, {**counted, "counted": False, "statement": str(problem)}, again)
            except sqlite3.Error:
                pass  # The file of conclusions is broken. Nothing can be recorded until it is restored, and the result stays readable.
        return found
    except (KeyError, TypeError, AttributeError, ArithmeticError) as problem:
        raise coded("evidence_incomplete", "The records of this study are incomplete, so it has no grade.") from problem
    finally:
        db.db.close()


def shown(state, run_id):
    """The grade of a study on a holdout or on later data, for whoever reads its result. None for a training study."""
    db = Journal.reader(state)
    try:
        saved = db.get(run_id)
        provenance = (saved["output"] or {}).get("input_provenance") or {}
        if not provenance or any(item.get("role") not in ("holdout", "confirmation") for item in provenance.values()):
            return None
    except (ValueError, AttributeError):
        return None
    finally:
        db.db.close()
    try:
        found = grade(state, run_id)
        noted = standing.notes(state, run_id).get("standing")
        if noted is None:
            from . import revisions
            change = revisions.support(state, run_id, required=bool(saved["input"].get("prerequisites")))
            if change and change["status"] == "suspended":
                return revisions.reserved(found, change)
            return found
        # What the numbers once showed is left out: a reader would quote it, and nothing may rely on it now.
        return {**{key: value for key, value in found.items() if key != "answer"}, "grade": "exploratory", "grade_when_in_good_standing": found["grade"], "reasons": [noted["note"], *found["reasons"]],
                "statement": f"This result counts as exploratory now. {noted['note']}"}
    except ValueError as problem:
        check = exposure.history_check((saved["output"] or {}).get("exposure"), getattr(problem, "code", "unknown"))
        return {"grade": "exploratory", "history_check": check, "reasons": [str(problem)],
                "statement": f"This result is exploratory, because its grade cannot be shown. {problem}"}


def require_confirmed(state, run_id, *, again=False, tries=None):
    """The rule since 0.8.1, asked last: the method can reach this grade and the result has it. Returns what is kept with the conclusion.

    ``attempts`` has judged how much was tried before this is asked. The findings of the fixed checks are read from the opening of the holdout,
    and without them nothing is confirmed. ``again`` checks a conclusion that is recorded already, see ``grade``, with the ``tries`` that were kept with it:
    what became known later is said beside it (``attempts.annotate``) and does not judge it again.
    """
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
        if not readiness.by_these_rules(db, run):
            raise coded("earlier_rules", "The design was approved before the evidence rules of 0.8.1, so this result stays exploratory. Approve the design again "
                                         "and test it on data that nobody has seen.")
        tries = tries or attempts.known(state, run_id)["tries"]
        found = grade(state, run_id, blockers=_against(db, run), again=again, counted={"counted": True, "tries": tries, "statement": "Counted by the register of attempts."})
        faults = [] if again else _row_faults(db, run)
        if found["grade"] != "confirmed" or found["history_check"]["status"] != "verified":
            raise coded("not_confirmed", " ".join(["Only a confirmed result can be recorded as validated.", found["statement"], *faults]))
        if faults:
            raise coded("not_confirmed", f"This result cannot be recorded as validated. {' '.join(faults)}")
    finally:
        db.db.close()
    return {**{name: found[name] for name in ("grade", "custody", "statement")}, "tries": tries}


def require_older(state, run_id):
    """A validated conclusion without a grade can only be from before grades. With an approval from 0.8.1 it lost its grade."""
    db = Journal.reader(state)
    try:
        if readiness.by_these_rules(db, db.get(run_id)):
            raise coded("record_changed", "This conclusion has no grade, and its approval asks for one. It was changed after it was recorded.")
    finally:
        db.db.close()


def qualify(state, run_id, evidence_sha256):
    """Accept only a first, pre-registered result on frozen, independent data that meets its criteria.

    A new promotion also needs ``require_confirmed``. A conclusion from before grades existed is read again under this rule alone.
    """
    # Verifying the training evidence can start another process, so it happens with no transaction open on the journal.
    # Its evidence hash ties the answer to what the transaction below reads.
    db = Journal.reader(state)
    try:
        training_id = (db.get(run_id)["output"] or {}).get("training_run_id")
    except AttributeError:
        training_id = None
    finally:
        db.db.close()
    if isinstance(training_id, str):
        standing.require(state, training_id)
    prior = outcomes.findings(state, run_id=training_id) if isinstance(training_id, str) else []
    db = Journal.reader(state)
    try:
        db.db.execute("BEGIN")
        run = db.get(run_id)
        result = run["output"]
        if (run["action"] != "study" or run["status"] != "ok"
                or engine.evidence(db, run)[1] != evidence_sha256):
            raise coded("evidence_incomplete", "Validation requires exact study evidence.")
        order = db.get(run["parent"])
        approved = engine.require_approval(db, order["parent"])
        brief = approved["brief"]
        criteria = brief.get("validation_criteria")
        if not criteria:
            raise coded("no_criteria", "Predefine validation criteria in the exact approved brief before training.")
        provenance = result["input_provenance"]
        if not provenance or any(p["evidence"] != "operator_registered" or p["role"] not in ("holdout", "confirmation")
                                 for p in provenance.values()):
            raise coded("not_independent", "Validation requires independent non-synthetic holdout evidence.")
        if result["training_run_id"] != training_id:
            raise coded("evidence_incomplete", "Training evidence is unavailable.")
        training = db.get(training_id)
        trained = training["output"]["input_provenance"]
        frozen = {"training_run_id": training_id, "order_id": order["id"],
                  "training_partitions": {k: v["partition_id"] for k, v in trained.items()},
                  "training_output_sha256": digest(training["output"])}
        if (training["parent"] != order["id"] or set(frozen["training_partitions"]) != set(provenance)
                # A confirmation has a dataset of its own, and the freeze belongs to the one of the training.
                or any(p["role"] == "holdout" and p["dataset_id"] != trained[kind]["dataset_id"] for kind, p in provenance.items())
                or any(datasets.frozen_training(db, p["dataset_id"]) != frozen for p in trained.values())
                or not any(e["kind"] == "training_frozen" and e["at"] < run["created"]
                           and e["details"].get("receipt_sha256") == digest(frozen) for e in db.entries(training_id))):
            raise coded("not_frozen", "The exact training freeze must predate holdout inspection.")
        if (not prior or prior[0]["evidence_status"] != "verified" or prior[0]["partition"] != "training"
                or prior[0]["evidence_sha256"] != engine.evidence(db, training)[1]):
            raise coded("evidence_incomplete", "Training evidence is unavailable.")
        if "exposure" in result:
            # Decided against the register before the rows were released.
            looked = result["exposure"]
            if looked["holdout_freshness"] != "fresh":
                raise coded("holdout_used", ("Previously seen events remain exploratory. " if looked["holdout_freshness"] == "repeated" else
                                             "Events that cannot be shown to be new remain exploratory. ") + looked["note"])
            outcomes._original(db, run, independent=True)
        else:
            # An earlier promotion keeps the rule it was made under: session and event_id, in this journal.
            identities = _identities(db, run)
            for row in db.db.execute("SELECT id FROM runs WHERE action='study' AND rowid < "
                                     "(SELECT rowid FROM runs WHERE id=?)", (run_id,)):
                if identities & _identities(db, db.get(row["id"])):
                    raise coded("holdout_used", "Previously inspected events remain exploratory.")
        if not study_meets(brief, run):
            raise coded("criteria_not_met", "Observed results do not meet the approved criteria and any stated cost.")
    except (KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        raise coded("evidence_incomplete", "Incomplete validation evidence.") from exc
    finally:
        db.db.close()

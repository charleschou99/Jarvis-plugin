"""May the holdout of a training run be opened? What stands against it, and the decision of the person who opens it.

A holdout can be used once. So everything that would make its result worthless is said before it is opened, all at once and each with
its repair. ``check`` collects: the evidence plan, the fixed checks of kit/checks.py on the training rows, everything that was tried
before, the independent second calculation, open objections of a reviewer, whether the data is still unused, and who could have read it.

    check(state, training_run_id)       what stands against opening, what the result could reach and one next action. Changes nothing
    attach_log(state, ...)              what was done before the brief, or a person's statement that there is nothing to add
    review_packet(state, ...)           the study for a fresh reviewer, with that log
    open_holdout(state, db, run, ...)   the second decision. It repeats the check inside the transaction that opens the holdout
    confirmation(state, order, data)    the same question for later data, partition ``confirmation``
    opening(db, training_run_id)        what was stored when the holdout was opened

``readiness_sha256`` covers all of it, so a person opens exactly what they read. It says "yes" to nothing by itself: opening also takes the
person's name, and ``accepted_warnings``: the codes of exactly the open warnings. A warning that nobody accepted keeps the holdout shut. The same
holds before later data is used. Nobody but the person can accept one, so no code here fills that in. A refusal writes one event and changes
nothing else. No text here shows a value of a holdout row or anything calculated from one. Counts of rows and periods, and dates, are allowed, and
that a score was scaled over all dates at once (``checks.scaled_over_everything``), which says nothing about an outcome.

An approval from before 0.8.1 has no ``evidence_rules``. Its holdout opens as it did then, and its results stay exploratory.
"""
import csv
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import math
import re
import sqlite3

from . import plan as plans
from . import period_execution
from . import answer, approval, attempts, authority, blind, checks, custody, datasets, engine, exposure, gate, grades, monitoring, objections, outcomes, panels, power, scope, standing, study
from .store import MALFORMED, Journal, clean, coded, described, digest, now, told

EARLIER, OPENING, REFUSED, CONFIRM = "earlier_work", "holdout_opening", "opening_refused", "confirm"
NEW_DATA = ("already_opened", "holdout_used", "earlier_look", "future_data")
ENTRY = ("at", "what", "rows_through", "result_seen", "design")
VARIANTS = ("variants_tried", "kept_best")
LOG_FIELDS = ENTRY + VARIANTS + ("step_id",)
MOST_ENTRIES, MOST_TEXTS, LONGEST = 2000, 200, 20_000
LOG_FIX = ("Ask the person once what was tried or looked at before this brief. Attach the log of it, or let them state that there is nothing to add "
           "(nothing_to_add with their name).")


DAMAGED = "The record of the opening of this holdout is damaged, so nothing shows what stood against it. Restore the state folder from a backup."
MISSING = ("The record of the opening of this holdout is damaged, so nothing shows what stood against it. It is not there: it was lost, or an earlier version such as "
           "Jarvis 0.8.0 froze this run on the same records, without the checks and the decision of a person that its design needs. The holdout stays shut, and "
           "Jarvis cannot repair this. Frame a new design, have it approved, and test it on new data: register observations that nobody has used as a new dataset. "
           "Do not put a backup over newer records: looks made since that backup would be forgotten.")


class Refused(ValueError):
    """The holdout stays shut. ``findings`` lists every reason, each with its repair."""

    def __init__(self, findings, opening="The holdout is still sealed.", next_action=None):
        self.findings, self.next_action = findings, next_action
        super().__init__(" ".join([opening, *(f"({number}) {item['statement']} {item['fix']}" for number, item in enumerate(findings, 1))]))


def _blocker(code, statement, fix, **evidence):
    return checks._finding(code, checks.BLOCKER, statement, fix, **evidence)


def _warning(code, statement, fix, **evidence):
    return checks._finding(code, checks.WARNING, statement, fix, **evidence)


def _noted(found):
    """The findings that a person reads and need not accept."""
    return [item for item in found if item["severity"] == checks.NOTE]


def _open(found):
    return [item for item in found if item["severity"] == checks.WARNING]


def _name(person):
    """The person who decides: the one the host names under a policy, otherwise the stated one."""
    person = gate.person(person)
    if not isinstance(person, str) or not 1 <= len(person.strip()) <= 100 or not person.isprintable():
        raise coded("person_missing", "Give the name of the person who decides, 1 to 100 characters.")
    return person.strip()


def _training_rows(run):
    """A damaged training input can establish neither eligibility nor power."""
    saved = run.get("input")
    rows = saved.get("rows") if isinstance(saved, dict) else None
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise coded("record_unreadable", "The saved training observations are missing or damaged. Restore the original study before using later data.")
    return rows


def _training(db, run_id):
    """(training run, output of its work order). Raises for anything else."""
    run = db.get(run_id)
    provenance = run["output"].get("input_provenance") if isinstance(run["output"], dict) else None
    if run["action"] != "study" or run["status"] != "ok" or not provenance or any(item.get("role") != "training" for item in provenance.values()):
        raise coded("study_required", "Give the run ID of a successful training study.")
    return run, db.get(run["parent"])["output"]


def _approved(db, order_id):
    """The verified approval behind a work order, with the time at which a person decided about the design."""
    approval_id = db.get(order_id)["parent"]
    return {**engine.require_approval(db, approval_id), "approval_id": approval_id, "approved_at": approval.approved_at(db, approval_id)}


def by_these_rules(db, run):
    """Whether the design behind a study was approved under the evidence rules. If that cannot be read, it was."""
    return bool(run["parent"]) and not approval.before_09(db.get(db.get(run["parent"])["parent"])["output"])


def weakest(found):
    """Of several datasets the custody that protects least, because one open file is enough. None if nothing is known."""
    found = list(found.values() if isinstance(found, dict) else found)
    return next((one for one in found if one.get("enforced") is not True), found[0] if found else None)


# ---------------------------------------------------------------- what was done before

def _checked_entries(entries, *, stored=False):
    checks._log({"log": entries})
    if len(entries) > MOST_ENTRIES:
        raise coded("log_invalid", f"The log has more than {MOST_ENTRIES} entries. Attach the steps that showed data or a result, and say how many others there were.")
    seen = {}
    for number, entry in enumerate(entries, 1):
        if stored and not set(ENTRY).issubset(entry):
            raise checks.Unreadable("The stored entry lacks a recorded field.")
        if extra := sorted(str(name) for name in set(entry) - set(LOG_FIELDS)):
            raise coded("log_invalid", f"Entry {number} of the log has fields that nobody reads: {', '.join(extra)}. Use only {', '.join(LOG_FIELDS)}.")
        if not entry["what"].strip() or len(entry["what"]) > LONGEST or not isinstance(entry.get("design"), (str, type(None))):
            raise coded("log_invalid", f"Entry {number} of the log needs a text in what, and design is a text or null.")
        for name in ("at", "rows_through"):
            if entry.get(name) is not None:
                checks._day(entry[name])
        if "step_id" in entry:
            name = entry["step_id"]
            if "variants_tried" not in entry or not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", name):
                raise coded("log_invalid", f"Entry {number} needs a count and selection with its step_id. Use 1 to 128 letters A-Z or a-z, "
                            "digits, dots, underscores or hyphens, starting with a letter or digit.")
        identity = (entry["step_id"],) if "step_id" in entry else (entry.get("at"), entry["what"], entry.get("design"))
        counted = "variants_tried" in entry
        # Legacy batches can contain several grids without distinct IDs.
        # _match_steps accepts exact retries but refuses ambiguous changes.
        if identity in seen and (counted or seen[identity]) and (not stored or "step_id" in entry):
            raise coded("log_invalid", f"Entry {number} repeats the same step. Give distinct grids different step_id values, "
                        "or send a correction to that step in its own attachment.")
        seen[identity] = counted
    return [{name: entry.get(name) for name in LOG_FIELDS if name in ENTRY or name in entry} for entry in entries]


def attach_log(state, training_run_id, entries=None, *, texts=None, cost_basis=None, nothing_to_add=False, person=None):
    """Record what was done before the brief, for the checks and for the person who opens the holdout.

    ``entries`` [{"at", "what", "rows_through", "result_seen", "design"}], optionally with variants_tried and kept_best together.
    ``texts`` what the person was told, ``cost_basis`` where the costs
    come from. ``nothing_to_add`` is a person's statement that there was nothing, or nothing else, and needs their name. Entries only add
    up. Counted steps match by ``at``, ``what`` and ``design`` or an explicit, stable ``step_id``. Keep the same key on corrections.
    Previous steps stay on record. Earlier disclosures still count for exposure and attempts.
    The latest texts and cost basis govern the current wording and cost checks.
    """
    if type(nothing_to_add) is not bool:
        raise coded("log_invalid", "nothing_to_add is true or false.")
    if entries is not None and not isinstance(entries, list) or texts is not None and not isinstance(texts, list):
        raise coded("log_invalid", "Give the log and the texts as lists.")
    if texts is not None and (len(texts) > MOST_TEXTS or any(not isinstance(text, str) or not text.strip() or len(text) > LONGEST for text in texts)):
        raise coded("log_invalid", f"Give at most {MOST_TEXTS} texts of at most {LONGEST} characters, as the person read them.")
    if cost_basis is not None and (not isinstance(cost_basis, str) or not cost_basis.strip() or len(cost_basis) > LONGEST):
        raise coded("log_invalid", "Say in cost_basis what the costs are based on, or leave it out.")
    if not nothing_to_add and not entries and not texts and cost_basis is None:
        raise coded("log_missing", "Nothing was given. Attach the log of earlier work, or let a person state that there is nothing to add: nothing_to_add with their name.")
    if nothing_to_add and entries:
        raise coded("log_invalid", "A log was given together with nothing_to_add. Attach the log alone, or leave it out.")
    stated = {"log": _checked_entries(entries or []), "texts": texts, "cost_basis": cost_basis, "nothing_to_add": nothing_to_add,
              "person": _name(person) if nothing_to_add or person is not None else None}
    if clean(stated) != stated:
        raise coded("secret_given", "The log holds a configured secret. Take it out.")
    gate.record(training_run_id)
    db = Journal(state)
    try:
        run, _ = _training(db, training_run_id)
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            if _frozen(db, run):
                raise coded("already_opened", "The holdout of this training run is open, so nothing can be added to what was known before. Record what you found in the conclusion.")
            datasets._event(db, training_run_id, EARLIER, stated)
            # Check the cumulative log before committing. Completing a step cannot discard a reported grid.
            found = _earlier_work(db, run)
    finally:
        db.db.close()
    return {"training_run_id": training_run_id, "log_entries": len(found["log"]), "statement": found["statement"],
            "next_action": "Check the study again. What was attached can change what stands against opening the holdout."}


def review_packet(state, training_run_id):
    """The packet for a fresh reviewer, with the log that was attached: None if nobody was asked, and empty if a person stated that there is nothing."""
    gate.record(training_run_id)
    db = Journal.reader(state)
    try:
        run, _ = _training(db, training_run_id)
        earlier = _earlier_work(db, run)
    finally:
        db.db.close()
    return objections.packet(state, training_run_id, earlier["log"] if earlier["stated"] or earlier["log"] else None)


def _frozen(db, run):
    return any(datasets.frozen_training(db, item["dataset_id"]) for item in run["output"]["input_provenance"].values())


def _stored_report(name, at, details):
    checks._day(at)
    return name, at, json.loads(details)


def _earlier_work(db, run):
    """Everything attached for this idea, also to its earlier runs: training again must not lose what was said. Only a statement about this very
    run counts as the answer to the question."""
    idea = ((run["input"] or {}).get("profile_snapshot") or {}).get("profile_id")
    # A record whose input cannot be read may be of this idea, so what was said there counts.
    rows = db.db.execute("SELECT e.run_id, e.at, e.details FROM events e JOIN runs r ON r.id=e.run_id WHERE e.kind=? AND (e.run_id=? OR "
                         "CASE WHEN json_valid(r.input) THEN json_extract(r.input,'$.profile_snapshot.profile_id')=? ELSE 1 END) ORDER BY e.seq", (EARLIER, run["id"], idea)).fetchall()
    try:
        told = [_stored_report(row["run_id"], row["at"], row["details"]) for row in rows]
        return _merged(run["id"], told)
    except MALFORMED + (checks.Unreadable,):
        raise coded("record_unreadable", "What was attached about earlier work cannot be read. Restore the state folder from a backup.") from None


def _disclosures(earlier):
    """Current wording governs promises. History includes all versions, grouped by source."""
    statements = [s for group in earlier.get("earlier_texts", ()) for s in group]
    statements.extend(earlier["texts"] or ())
    return {"texts": earlier["texts"] or [], "cost_basis": earlier["cost_basis"],
            "history_texts": list(dict.fromkeys(statements)),
            "earlier_basis": list(dict.fromkeys(earlier.get("earlier_basis", ())))}


def _studies_using(db, names, fingerprint=None, *, exclude=None):
    """Either copy of provenance can still identify a source after a damaged record or a lost split."""
    return db.db.execute("""
        SELECT id, parent FROM runs WHERE action='study' AND status='ok' AND id IS NOT :exclude AND (
            CASE WHEN json_valid(input) THEN
                json_extract(input,'$.input_provenance.observations.dataset_id') IN (SELECT value FROM json_each(:names))
                OR json_extract(input,'$.input_provenance.observations.sha256')=:source END
            OR CASE WHEN json_valid(output) THEN
                json_extract(output,'$.input_provenance.observations.dataset_id') IN (SELECT value FROM json_each(:names))
                OR json_extract(output,'$.input_provenance.observations.sha256')=:source END)
        ORDER BY rowid""", {"exclude": exclude, "names": json.dumps(list(names)), "source": fingerprint or None}).fetchall()


def _looks_elsewhere(db, run, plan, earlier, *, missing=None):
    """Retain exposures across related data. Only a known source, never the words of a report, identifies an existing disclosure."""
    name = run["output"]["input_provenance"]["observations"]["dataset_id"]
    try:
        split = datasets.split_record(db, name) or {}
        rule = split.get("rule") or {}
        unresolved = set()
        same = [name, *exposure.related(db, name, run["input"]["rows"], rule.get("date_column"), unresolved=unresolved)]
        others = _studies_using(db, same, (split.get("source") or {}).get("sha256"), exclude=run["id"])
        if unresolved and missing is not None:
            # A split by itself shows nobody a row. A prior study or freeze
            # with no usable link cannot be cleared on the strength of a
            # different file hash. Never print the other study's identity.
            if _studies_using(db, unresolved) or datasets.touched(db, unresolved):
                missing.append(_blocker("history_incomplete", "The split records do not establish whether an earlier study shares these observations.",
                                        "Reconcile the original split and lineage records before requesting data."))
        end = checks._day(rule["training_through"]) if rule.get("training_through") else None
    except MALFORMED + (ValueError, sqlite3.Error):
        raise coded("record_unreadable", "The record of which datasets share rows cannot be read. Restore the state folder from a backup.") from None
    own = set(earlier.get("source_runs", ()))
    orders, found, extents = {run.get("parent")}, [], set()
    for other, parent in others:
        try:
            entries, context, order, other_plan = [], {}, {"approved": {}}, {}
            if other not in own:
                told = [_stored_report(other, at, text) for at, text in
                        db.db.execute("SELECT at, details FROM events WHERE run_id=? AND kind=? ORDER BY seq", (other, EARLIER))]
                history = _merged(other, told)
                context = _disclosures(history)
                entries.extend(history["log"])
                entries.extend(history["unknown_looks"])
            if parent not in orders:
                orders.add(parent)
                order = db.get(parent)["output"]
                other_plan = order["approved"].get("evidence_plan") or {}
            looks = other_plan.get("earlier_looks", ())
            if end is not None:
                # Assess the actual words locally, before applying the disclosure
                # policy. Carry only the finding, never another profile's texts,
                # costs, design, attempt counts or selections.
                for item in checks._told_looks(order, context, end, entries, looks, other_plan):
                    extent = item["evidence"]["extent"]
                    if extent in ("look", "unbounded", "conflict"):
                        extents.add(extent)
            for look in looks:
                checks._day(look["through"])
                entries.append({"what": look["what"], "rows_through": look["through"], "result_seen": False, "source": "related_plan"})
            for entry in entries:
                # Keep the existing policy boundary on another study's words and identifiers.
                words = gate.limited(f"{entry['what']} (stated for study {other})", "A look that another study of this data states")
                if entry["rows_through"] is None:
                    words = "An undated report from another study of this data"
                found.append({"at": None, "what": words, "rows_through": entry["rows_through"], "result_seen": entry["result_seen"],
                              "design": None, "source": entry.get("source", "related_log"), "attempted": bool(checks._reported_count(entry)),
                              "observed": checks._observed_values(entry["what"])})
        except MALFORMED + (checks.Unreadable,):
            raise coded("record_unreadable", f"What study {other} of the same data states about earlier work cannot be read. Restore the state folder from a backup.") from None
    if extents:
        extent = "look" if "look" in extents else "unbounded"
        words = ("Another study of the same data reports access beyond the training cutoff." if extent == "look" else
                 "Another study of the same data reports access with an unresolved last date.")
        found.append({"source": "related_statement", "extent": extent, "what": words, "rows_through": None, "result_seen": False})
    return found


def _step_group(entry):
    return (entry["step_id"],) if "step_id" in entry else (entry["at"], entry["what"])


def _match_steps(log, indexes, incoming):
    """Pair replies with earlier steps before applying any corrections. A batch can also be a partial or reordered retry."""
    groups, matched = {}, {}
    for slot, entry in enumerate(incoming):
        groups.setdefault(_step_group(entry), []).append(slot)
    for key, slots in groups.items():
        if not (prior := indexes.get(key)):
            continue
        if (len(prior) == len(slots) == 1 and "variants_tried" not in log[prior[0]] and not log[prior[0]].get("design")
                and "variants_tried" not in incoming[slots[0]]
                and all(log[prior[0]][k] == incoming[slots[0]][k] for k in ("result_seen", "rows_through"))):
            # An older reply can supply a missing label on one unambiguous step.
            matched[slots[0]] = prior[0]
            continue
        by_design = {}
        for i in prior:
            by_design.setdefault(log[i].get("design"), []).append(i)
        used = set()
        for slot in slots:
            new = incoming[slot]
            if "step_id" in new and any(new[k] != log[prior[0]][k] for k in ("at", "what", "design")):
                raise coded("log_invalid", "That step_id already identifies a different date, action or design. "
                            "Keep its original details for a correction or use a distinct step_id for a new step.")
            candidates = by_design.get(new.get("design"), [])
            if len(candidates) == 1 and candidates[0] not in used:
                matched[slot] = candidates[0]
                used.add(candidates[0])
            elif candidates:
                # Historical batches could have several indistinguishable steps. Never guess which one to replace.
                index = next((i for i in candidates if i not in used and log[i] == new), None)
                if index is None:
                    if all(i in used for i in candidates) and "variants_tried" not in new and all("variants_tried" not in log[i] for i in candidates):
                        continue
                    raise coded("log_invalid", "Several older entries could be that step. A correction would be ambiguous. "
                                "Keep their original details and use distinct step_id values for new steps.")
                matched[slot] = index
                used.add(index)
    return matched


def _complete_steps(log, indexes, incoming, changed, latest):
    matched = _match_steps(latest, indexes, incoming)
    for slot, new in enumerate(incoming):
        if slot not in matched:
            matched[slot] = len(log)
            indexes.setdefault(_step_group(new), []).append(matched[slot])
            log.append(new)
            latest.append(new)
            continue
        index = matched[slot]
        old = log[index]
        if latest[index] == new:
            continue
        counted = "variants_tried" in old or "variants_tried" in new
        if counted and (new.get("variants_tried", -1) < old.get("variants_tried", -1)
                        or old.get("kept_best") and not new.get("kept_best")
                        or old["result_seen"] and not new["result_seen"]):
            raise coded("log_invalid", "An earlier entry reported more variants, a selection or a seen result. "
                        "Keep that history when completing the same entry.")
        changed.append({"before": latest[index], "now": new})
        latest[index] = new
        # A correction is another report, never evidence that a result was
        # unseen or that a previously disclosed observation became unseen.
        through = new["rows_through"]
        if old["rows_through"] is not None and (through is None or checks._day(old["rows_through"]) > checks._day(through)):
            through = old["rows_through"]
        log[index] = {**new, "result_seen": old["result_seen"] or new["result_seen"], "rows_through": through}
    return matched


def _merged(run_id, told):
    entries, indexes, changed, texts, basis = [], {}, [], [], []
    latest, reports, recorded, unknown = [], [], {}, {}
    for name, at, item in told:
        if not isinstance(item.get("log"), list) or type(item["nothing_to_add"]) is not bool:
            raise TypeError("The attachment has no readable log or declaration.")
        incoming = _checked_entries(item["log"], stored=True)
        if item["nothing_to_add"] and (incoming or not isinstance(item.get("person"), str) or not item["person"].strip()):
            raise TypeError("The declaration conflicts with the log or lacks its author.")
        if item["texts"] is not None and (not isinstance(item["texts"], list) or len(item["texts"]) > MOST_TEXTS or
                                         not all(isinstance(s, str) and s.strip() and len(s) <= LONGEST for s in item["texts"])):
            raise TypeError("The attached texts cannot be read.")
        if item["cost_basis"] is not None and (not isinstance(item["cost_basis"], str) or not item["cost_basis"].strip()
                                               or len(item["cost_basis"]) > LONGEST):
            raise TypeError("The attached cost basis cannot be read.")
        matched = _complete_steps(entries, indexes, incoming, changed, latest)
        for slot, entry in enumerate(incoming):
            index = matched[slot]
            reports.append({"run_id": name, "recorded_at": at, "step": index + 1, "entry": entry})
            if entry["rows_through"] is None and (index not in unknown or checks._reported_count(entry)):
                unknown[index] = entry
        texts += [item["texts"]] if item["texts"] is not None else []
        basis += [item["cost_basis"]] if item["cost_basis"] is not None else []
    # A cumulative step can combine evidence from several reports. Never
    # attach a single source timestamp to a combination that nobody filed.
    for report in reports:
        index = report["step"] - 1
        if report["entry"] == entries[index]:
            recorded.setdefault(index, report["recorded_at"])
    mine = [(at, item) for name, at, item in told if name == run_id]
    empty = [(at, item["person"]) for at, item in mine if item["nothing_to_add"]]
    words = []
    if entries:
        words.append(f"A log of {len(entries)} step{'s' * (len(entries) != 1)} was attached, {sum(entry['result_seen'] for entry in entries)} of them with a result.")
    if counted := [entry for entry in entries if "variants_tried" in entry]:
        selected = sum(entry["kept_best"] for entry in counted)
        total = sum(entry["variants_tried"] for entry in counted)
        words.append(f"The recorded counts cover {total} variant{'s' if total != 1 else ''}. "
                     + (f"The best was kept in {selected} steps." if selected > 1 else
                        "One step kept the best." if selected else "None of these steps selected the best."))
    if empty:
        words.append(f"{empty[-1][1]} stated on {empty[-1][0][:10]} that there is nothing {'else ' if entries else ''}to add about earlier work.")
    # Texts or a cost basis alone do not answer what was tried before.
    return {"stated": any(item["nothing_to_add"] or item["log"] for _, item in mine), "nothing_to_add": bool(empty), "log": entries, "texts": texts[-1] if texts else None, "cost_basis": basis[-1] if basis else None,
            "source_runs": sorted({name for name, _, _ in told}), "reports": reports, "recorded_at": [recorded.get(i) for i in range(len(entries))],
            "unknown_looks": [entry for index, entry in unknown.items() if entries[index]["rows_through"] is not None],
            "changed": changed, "earlier_texts": [item for item in texts[:-1] if item != texts[-1]] if texts else [], "earlier_basis": [item for item in basis[:-1] if item != basis[-1]] if basis else [],
            "statement": " ".join(words) or ("Something was attached about earlier work, and no log." if mine else "Nothing was attached about earlier work.")}


def _about_earlier_work(earlier):
    if not earlier["stated"]:
        yield _blocker("earlier_work_not_stated", "Nobody attached a log of earlier work" + (" for this training run" if earlier["log"] else "") + " or stated that there is nothing to add.", LOG_FIX)
    elif earlier["texts"] is None and not earlier["nothing_to_add"]:
        yield _warning("texts_not_attached", "Nobody attached what the person was told, so false promises were looked for in the brief only.",
                       "Attach the texts, or let the person state that there is nothing to add.")
    if earlier["changed"]:
        yield _warning("earlier_work_changed", f"{len(earlier['changed'])} log entr{'y says' if len(earlier['changed']) == 1 else 'ies say'} something else than when it was first attached.",
                       "Compare both versions before you decide.", changed=earlier["changed"][:checks.SHOWN])
    if earlier["earlier_texts"] or earlier["earlier_basis"]:
        yield _warning("statement_changed", "What the person was told, or what the costs are based on, was stated differently before.",
                       "Compare the versions. Earlier disclosures still count for attempts and exposure.",
                       earlier_texts=earlier["earlier_texts"][-3:], earlier_cost_basis=earlier["earlier_basis"][-3:])


# ---------------------------------------------------------------- what stands against opening

def _about_calculation(found, claim):
    """The independent second calculation. A claim to confirm needs one that agrees."""
    agreed = found and any(item["outcome"] == "agreed" for item in found["comparisons"])
    if found and found["state"] == "unreadable":
        yield _blocker("independent_calculation_missing", blind.UNVERIFIED, "Restore the original comparison before relying on the study.")
    elif found and found["state"] in ("disagreed", "reject_primary"):
        yield _blocker("independent_calculation_disagrees", found["message"], "Find the reason. Correct the calculation and train again, or let a person record why the result stands.")
    elif not agreed:
        yield (_blocker if claim == CONFIRM else _warning)(
            "independent_calculation_missing", "Nobody has calculated this result a second time from the approved specification." if not found else
            "A person accepted the result after a second calculation disagreed, and no second calculation agrees with it.",
            "Hand out a packet for an independent calculation and compare its answer. It needs a typed specification in the approved brief.")
    elif found["state"] == "accept_primary":
        yield _warning("independent_calculation_overruled", found["message"], "Read the reason before you decide.")


def _about_tolerance(brief, output):
    """An agreement says nothing if a calculation that finds no effect at all would agree as well."""
    allowed, mean = ((brief.get("specification") or {}).get("tolerance") or {}).get("total"), output.get("mean_excess_change")
    if allowed is not None and mean is not None and 0 < abs(Decimal(str(mean))) <= Decimal(str(allowed)):
        yield _blocker("tolerance_too_wide", f"The specification lets a second calculation differ by {allowed} in total. The training result is not larger, so a calculation that finds nothing would agree.",
                       "Approve a tolerance that only covers rounding, then train again.")


def _about_objections(found):
    if found and found["state"] in ("open", "objection_accepted"):
        yield _blocker("objection_open" if found["state"] == "open" else "objection_accepted", found["message"],
                       "Let a person decide about each open objection, with their name and reason." if found["state"] == "open" else "A changed design needs a new approval.",
                       open=found["open"])


# Of a longer text the screen would show only the start, and the part that says what to do would be missing.
PICKED = "Other things were tried for this idea and no limits were locked before. For limits, lock a protocol in a new profile revision, approve it and use a holdout nobody has seen."
OF_A_SEARCH = ("Other attempts or conflicting evidence require review, and no limits were locked before. For limits, lock a protocol in a new profile revision, approve it and use a holdout "
               "nobody has seen.")


def _about_attempts(known, reasons, claim, counted=False, *, protocol=None):
    """``counted``: the reasons say no more than that other things were tried. Then nothing is unknown: "Tried before" gives their number, "Counts as shown if" the mark that they
    raise, and "Highest grade" that nothing here can be confirmed. So it is a note. It punishes nobody for stating what was tried."""
    gaps = attempts._unaccepted(known.get("gaps", ()), protocol) if not known["counted"] else []
    if known["on_record"] is None:
        yield _blocker("attempts_unknown", known["statement"], "Nothing can be opened while the number of attempts cannot be known. Ask the person who may see all records of this idea.")
    elif damaged := [gap for gap in gaps if gap["kind"] == "unreadable_entries"]:
        yield _blocker("attempts_unknown", "An attempt of this idea cannot be read, so what it tried and showed is unknown.",
                       "Restore the state folder from a backup. A locked protocol can accept a named number of such entries.", gaps=damaged)
    elif lost := [gap for gap in gaps if gap["kind"] in (
            "missing_entries", "unplaced_studies", "missing_runs", "doubtful_endings", "searches_not_counted", "declared_without_a_count")]:
        yield _blocker("history_incomplete", "Missing or disputed attempt records leave the number of earlier attempts unresolved.",
                       "Reconcile the missing records or apply an approved protocol that accounts for the gap.", gaps=lost)
    elif not known["counted"] and claim == CONFIRM:
        yield _warning("history_incomplete", known["statement"], "The result cannot be validated while the history has a gap. A locked protocol can accept a named one.", gaps=known["gaps"])
    for reason in reasons if claim == CONFIRM else ():
        yield checks._finding("not_countable", checks.NOTE if counted else checks.WARNING, (PICKED if counted else OF_A_SEARCH) if len(reason) > 300 else reason.replace(", or other evidence contradicts it", "") if counted else reason, "The holdout can be opened, and its result cannot be recorded as validated.", said=reason)


def _used_holdout(claim, statement, **evidence):
    return (_blocker if claim == CONFIRM else _warning)("holdout_used", statement, "Take data that nobody has used, or wait for new observations.", **evidence)


def _not_new(claim, looked):
    return _used_holdout(claim, f"The holdout is not shown to be new, so its result would be exploratory. {looked['note']}")


def _about_register(db, names, claim):
    try:
        times, shared = exposure.used(db, names)
    except exposure.Unavailable as problem:
        yield _blocker("register_unavailable", str(problem), "Check the study again after that.")
        return
    if times:
        yield _used_holdout(claim, f"This holdout was used {times} time{'s' * (times != 1)} before, so its result would be exploratory.", times=times)
    if not shared:
        yield _warning("register_not_shared", "No shared register of looks is set, so another records folder may have used this holdout before. The result cannot be confirmed.",
                       "Set JARVIS_EXPOSURE_FILE to one file outside every records folder before the holdout is opened.")


def _frozen_links(db, provenance):
    """Previously linked data can be reported without opening a source to compare holding periods."""
    for item in provenance.values():
        for other in exposure.aliases(db, item["dataset_id"]):
            if datasets.frozen_training(db, other):
                yield _blocker("already_opened",
                               gate.about_other(other, f"Training choices are already frozen for the same data under dataset {other}."),
                               "Resolve the other objections first. The split and holding periods have not been compared.")
                break


def _about_data(db, run, order, catalog, provenance, seen, claim):
    """Whether the registered data still is what was split, and nobody opened it. The hash of the file is read, and no value is shown."""
    for item in provenance.values():
        name = item["dataset_id"]
        opened = datasets.frozen_training(db, name)
        if opened and opened["training_run_id"] != run["id"]:
            yield _blocker("already_opened", f"Training choices for {name} are already frozen by another training run, so its holdout is no longer closed.", "Use the study that opened it, or take new data.")
            continue
        record, entry = datasets.split_record(db, name), catalog.get(name)
        if not record or entry is None or datasets.metadata(name, entry) != record["source"] or record["partitions"].get("training", {}).get("partition_id") != item["partition_id"]:
            yield _blocker("dataset_changed", f"The registry entry or the split of {name} is not the one that this study used.", "Put the original entry back. Changed data needs a new dataset ID and a new study.")
        elif other := datasets.frozen_alias(db, catalog, name, (order["approved"].get("analysis_method") or {})):
            yield _blocker("already_opened", gate.about_other(other, f"Training choices for this data are already frozen under dataset {other}, so its holdout is no longer closed."), "Use the study that opened it, or take new data.")
        elif not datasets._stored(db, record["partitions"]["holdout"]):
            found = monitoring._source(catalog, [name])
            if found["status"] != "ok":
                yield _blocker("dataset_unavailable", found["reason"] if found["status"] == "failed" else f"The source file of {name} is not there, so its holdout cannot be opened.",
                               "Put the original file back.")
            elif "custody" not in entry and name == provenance["observations"]["dataset_id"]:
                yield from _about_held_rows(db, run, order, entry, record, seen, claim)


def _about_held_rows(db, run, order, entry, record, seen, claim):
    """What dates, gaps and the register of looks show about a holdout that lies in a readable file: it could be used up and count for nothing. Opening compares the rows
    with the digest of the split itself, so nothing rests on what is read here. ``seen`` keeps what was read from these very bytes for the
    second look inside the transaction, and ``observations`` is how many of them the calculation will use."""
    from . import validation
    column = record["rule"].get("date_column")
    try:
        with open(entry["path"], "rb") as stream:
            content = stream.read()
        key = digest([sha256(content).hexdigest(), record, run["id"]])
        if key not in seen:
            columns, everything = datasets.read_csv(content, record["source"]["dataset_id"])
            rows = datasets._divide(columns, datasets._keep(everything, record.get("intervals")), record["rule"])["holdout"]
            if digest(rows) != record["partitions"]["holdout"]["sha256"]:
                raise ValueError
            count, stops = _stops(order, rows, run["input"]["rows"], "holdout", record["rule"], "this holdout")
            seen[key] = ([grades.moment(value) for value in validation.dates_of(rows, order["approved"], column)], [*_with_order(stops, order, rows), *_scaled(order, run["input"]["rows"], everything)],
                         exposure._keys({"observations": (rows, column)}, order), count)
        dates, stops, keys, seen["observations"] = seen[key]
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        yield _blocker("dataset_unavailable", f"The holdout of {record['source']['dataset_id']} cannot be read from its file as it was split.", "Put the original file back.")
        return
    yield from _about_held_dates(dates)
    yield from stops
    yield from _about_looks(db, record["source"]["dataset_id"], keys, claim)


def _scaled(order, trained, rows):
    """A score that was scaled once over all dates. It reads the scores of the holdout and no outcome, and says only that the trace is there."""
    try:
        return list(checks.scaled_over_everything(order, trained, rows))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return []  # The fixed checks say what cannot be read in the training rows, and the rehearsal what cannot be read in these.


def _about_held_dates(dates):
    if None in dates:
        yield _warning("dates_unreadable", "The holdout has a date that cannot be read, so its result would be exploratory.", "Correct the file, register it under a new ID and train again.")
    for item in _not_over([one for one in dates if one]):
        yield {**item, "severity": checks.WARNING}


def _about_looks(db, name, keys, claim):
    """Whether the rows of the holdout were seen, also in another file or by a search. Only this answer leaves the comparison."""
    try:
        looked = None if exposure.used(db, [name])[0] else exposure.compared(db, name, keys)  # The data alone says it already.
    except exposure.Unavailable:
        return  # ``_about_register`` says so.
    if looked and looked["holdout_freshness"] != "fresh":
        yield _not_new(claim, looked)


def _stops(order, rows, trained, role, rule, what):
    """(observations that the calculation will use or None, what will stop it), before these rows are used. A stop afterwards would use them up for nothing.

    It is a rehearsal: the approved method and its second calculation run on the rows with the outcomes taken out. Each different outcome is replaced by a
    number of its own, so that a missing or a repeated one still shows and no result can be calculated. Only the count and the refusal leave this function.
    """
    gaps = list(_gaps(rows, trained, order))
    brief, count = order["approved"], None
    try:
        column = checks.columns(order, rows)["outcome"] or ((brief.get("specification") or {}).get("outcome") or {}).get("after") or (brief.get("analysis_method") or {}).get("after")
    except (ValueError, IndexError, *MALFORMED):
        column = None
    if column is None or any(column not in row for row in rows):
        return None, gaps  # This method does not say which column its outcome is, so nothing can be taken out and nothing is calculated.
    names = {}
    masked = [{**row, column: str(names.setdefault(row[column].strip(), len(names) + 1))} if _readable(row[column]) else row for row in rows]
    try:
        replay = study.analyze(order, masked, partition=role, input_provenance={"observations": {"training_through": rule.get("training_through")}})
        if checks.has_scheduled_costs(order) and checks.study_type(order) == "portfolio":
            checks._require_scheduled_costs(order, masked, replay)
        count = replay["n"]
    except (ValueError, ArithmeticError, OSError, *MALFORMED) as problem:
        said = f"The calculation would stop on {what}, and then it would be used up without a result. Rows are numbered within this part. {told(problem)}"
        fix = f"Correct the file and register it under a new ID with replaces. Nothing of {what} was used, so the corrected one counts as new."
        found = gaps[0] if gaps else _blocker(described(problem).get("code", "calculation_refused"), "", fix)
        return None, [{**found, "statement": f"{found['statement']} {said}".strip()}]
    return count, [{**item, "severity": checks.WARNING} for item in gaps]


def _readable(value):
    try:
        return panels.number(value.strip()) is not None
    except (ValueError, ArithmeticError):
        return False


def _gaps(rows, trained, order):
    """Required columns with a number in every training row and not in every new one. The calculation can stop there, after the data was used."""
    def number(value):
        try:
            return Decimal(str(value).strip()).is_finite()
        except ArithmeticError:
            return False
    names = [name for name in (order["approved"].get("analysis_method") or {}).get("required_inputs") or () if all(number(row.get(name)) for row in trained)]
    lacking = {name: count for name in names if (count := sum(not number(row.get(name)) for row in rows))}
    if lacking:
        yield _blocker("values_missing", "Some rows have no number where every training row has one: " + ", ".join(f"{count} in {name}" for name, count in lacking.items())
                       + ".", "Correct the file and register it under a new ID.", columns=lacking)


def _about_direction(run, order, claim):
    """A plan claims an effect above 0. Training data that shows the opposite is no reason to use up a holdout for that claim."""
    if claim != CONFIRM or period_execution.requested(order, (run.get("input") or {}).get("rows")):
        return
    try:
        rows = (run.get("input") or {}).get("rows")
        mean = (checks._paired_net_mean(order, run["output"], rows=rows) if checks.deducts_no_cost(order)
                else checks.net_mean(order, run["output"]))
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return  # The fixed checks say what cannot be read.
    if mean < 0:
        amount = checks.evidence_number(mean)
        shown = checks._show(amount) if isinstance(amount, float) else amount
        yield _blocker("training_against_claim", f"The training result is {shown}, so it speaks against the claim: the plan expects an effect above 0.",
                       "Keep the holdout. Approve a design with another hypothesis, or a plan that claims only to estimate.", mean=amount)


# Blockers that a cheaper reading of the days between two periods can remove.
REST_ON_COSTS = ("training_against_claim", "one_bet", "too_little_data")
STATE_BETWEEN = "Ask whether the book is sold or held on those days, and state it in the next design: between_periods sold or held."


def _unsupported_pnl(run, order):
    inputs, output = run.get("input"), run.get("output")
    rows = inputs.get("rows") if isinstance(inputs, dict) else None
    return period_execution.has_pnl(output, inputs) and period_execution.reader_status(order, rows, output, inputs=inputs) is False


def _other_reading(run, order):
    """``checks.if_held`` for a training run, or None. What cannot be read is said by the fixed checks."""
    try:
        if _unsupported_pnl(run, order):
            return None
        return checks.if_held(order, run["input"]["rows"], run["output"])
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return None


def _both_readings(run, claim, context, findings, other, seen):
    """The findings, where a blocker that holds only if the book was sold between periods is a warning that names both readings.

    The dates allow two honest readings, and the costlier one alone keeps no holdout shut. The result and the verdict keep it, because the approved design does not say otherwise.
    A study that another blocker stops if the book was held is wrong under both readings, so nothing is taken back and that blocker is named too.
    """
    if other is None or not (asked := {item["code"] for item in checks.blockers(findings)} & set(REST_ON_COSTS)):
        return findings
    order, result, facts = other
    key = digest(["held", run["id"], _plain(context)])
    if key not in seen:
        again = [*_about_direction({**run, "output": result}, order, claim), *checks.run(order, run["input"]["rows"], result, context=context)]
        seen[key] = sorted({item["code"] for item in checks.blockers(again)} & set(REST_ON_COSTS))
    if instead := sorted(set(seen[key]) - asked):
        return [{**item, "statement": f"{item['statement']} The dates do not show whether the book was held between periods. If it was, this study is stopped by {', '.join(instead)} instead.", "evidence": {**item["evidence"], **facts, "stopped_if_held": instead}}
                if item["code"] in asked - set(seen[key]) and item["severity"] == checks.BLOCKER else item for item in findings]
    return [{**item, "severity": checks.WARNING, "statement": f"{item['statement']} {_as_sold(facts)}", "fix": f"{STATE_BETWEEN} {item['fix']}", "evidence": {**item["evidence"], **facts}}
            if item["code"] in asked - set(seen[key]) and item["severity"] == checks.BLOCKER else item for item in findings]


def _as_sold(facts):
    return (f"That holds only if the book was sold and bought again at each of the {facts['gaps']} places where the next entry comes on a later day than an exit, which the dates do not show. If it was held on there, the mean "
            f"after costs is {checks._show(facts['mean_if_held'])} instead of {checks._show(facts['mean'])}, and this does not stand against it. The result is judged as sold, because the approved design does not say otherwise.")


def _between(order, other):
    """What the study assumes about the days between two periods, in words for the screen. None where there is nothing to say."""
    stated = (order.get("analysis_method") or {}).get("between_periods")
    if stated:
        return f"The design says that the book is {'held on' if stated == 'held' else 'sold and bought again'} where the next entry comes on a later day than an exit."
    if other is None:
        return None
    facts = other[2]
    return (f"At {facts['gaps']} places among the {facts['periods']} periods the next entry comes on a later day than the exit. The design does not say whether the book was held on there, so it counts as sold and bought again, which costs "
            f"{checks._show(facts['cost'])} per period. Held on, it would cost {checks._show(facts['cost_if_held'])}, with a mean after costs of {checks._show(facts['mean_if_held'])}. A next design can state between_periods sold or held.")


def _about_present_design(state, db, approved, brief):
    """changed_design, a warning: the idea was changed after this design was approved, and nobody approved the new design. The holdout belongs to the approved one,
    so a person may open it for that. They may also have given it up, or take the result for the new one, and only they know. The newest revision is compared before
    the opening, so that the change is named together with everything else. Using the old approval for the new design is refused by ``approval.carry``."""
    from . import profiles
    try:
        newest = profiles.get_profile(state, brief["profile_id"], whole=True)
        if newest["revision"] <= brief["revision"]:
            return
        present = profiles.frame(newest)["brief"]
        changed = approval.difference(brief, present)
        if not changed or any(_same_design(db.get(row[0])["output"], present) for row in db.db.execute("SELECT id FROM runs WHERE action='approve' AND status='ok' ORDER BY rowid DESC").fetchall()):
            return
    except (ValueError, KeyError, TypeError, OSError) as problem:
        yield _warning(checks.NOT_CHECKED, f"The newest revision of this idea cannot be read, so it was not compared with the approved design. {problem}", "Restore the state folder from a backup.", check="changed_design")
        return
    yield _warning("changed_design", f"The idea has a newer design than the approved one, in revision {newest['revision']}, and nobody approved it. Changed: {', '.join(changed)}. This holdout would be used up for the approved design, and its "
                   "result says nothing about the new one.", "If the new design is the one that counts now, leave this holdout closed, have the new design approved and train it. It is then another attempt. If the approved one still counts, a person can accept this.", changed=changed, approved=approved.get("design_sha256"), present=approval.design_sha256(present), revision=newest["revision"])


def _same_design(output, brief):
    return isinstance(output, dict) and isinstance(output.get("brief"), dict) and output["brief"].get("profile_id") == brief["profile_id"] and not approval.difference(output["brief"], brief)


def _about_plan(brief, claim, holdout):
    if claim is None:
        yield _blocker("no_evidence_plan", "The approved brief has no evidence plan, so nobody stated what the holdout is expected to show, what was looked at before or how much was tried.",
                       "Add evidence_plan in a new revision of the idea, approve that brief and train again. The data and its split stay as they are.")
    if claim == CONFIRM and not brief.get("validation_criteria"):
        yield _warning("no_criteria", "The approved brief has no structured validation criteria, so its result cannot be confirmed.", "Add them in a new revision and approve it, or go on for a historical result.")
    least = (brief.get("validation_criteria") or {}).get("min_sample_size")
    if least and holdout is not None and holdout < least:
        yield _warning("sample_below_criteria", f"The criteria ask for at least {least} observations, and the holdout has at most {holdout}. It cannot meet them.", "Take more data before you open it.",
                       least=least, holdout=holdout)


ABOUT_ROWS = ("future_data", "future_data_suspected", "costs_wrong", "not_identified")


def faults(db, run):
    """What the fixed checks find in the rows that a holdout or a confirmation has used. They saw only the training rows before it was opened."""
    training, order = db.get(run["output"]["training_run_id"]), db.get(run["parent"])["output"]
    earlier, method = _earlier_work(db, training), order["approved"].get("analysis_method") or {}
    revised = plans.version(order["approved"].get("evidence_plan"))[0] == "revised_later"  # The person accepted it as a warning. It still holds for the result.
    context = {"plan": order["approved"].get("evidence_plan"), "partition": {}, "log": [], "texts": [], "cost_basis": earlier["cost_basis"], "register": {"attempts": 1},
               "capabilities": scope.capabilities(method.get("module")), "designs": None}
    return [item for item in checks.run(order, run["input"]["rows"], run["output"], context=context)
            if item["severity"] == checks.BLOCKER or revised and item["code"] == "future_data"
            if item["code"] in ABOUT_ROWS or item["code"] == checks.NOT_CHECKED and item["evidence"].get("check") in ABOUT_ROWS]


def _observations(order, partition):
    """How many events or periods a partition has at most, from the counts of the split and from no value. A formula looks back within the partition."""
    if checks.study_type(order) == "event":
        return partition["row_count"]
    return max(0, partition.get("session_count", partition["row_count"]) - checks.lookback(order))


def _plain(value):
    """The same value for JSON: an infinite number becomes a text."""
    if isinstance(value, dict):
        return {str(key): _plain(part) for key, part in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_plain(part) for part in value]
    return str(value) if isinstance(value, float) and not math.isfinite(value) else value


def _history_decision(items):
    """A disputed date or an unresolved alternative digest requires reconciliation before opening.

    Standalone training checks raise the question. Both the first decision and
    reuse of an older opening must resolve it before asking for any later rows.
    """
    for item in items:
        evidence = item["evidence"]
        if item["severity"] == checks.WARNING and (item["code"] == checks.NOT_CHECKED and evidence.get("check") == "changed_design"
                                                   or item["code"] == "earlier_look" and evidence.get("extent") == "conflict"):
            item = {**item, "severity": checks.BLOCKER}
        yield item


def _fixed_checks(run, order, context, seen):
    """The fixed checks, calculated once for the same rows and context. ``seen`` keeps the answer for the second look inside the transaction."""
    key = digest([run["id"], _plain(context)])
    if key not in seen:
        findings = checks.run(order, run["input"]["rows"], run["output"], context=context)
        seen[key] = _plain(list(_history_decision(findings)))
    return seen[key]


def _context(db, run, order, approved, plan, earlier, holdout, known, kept):
    """Every key that kit/checks.py reads."""
    brief, record = order["approved"], datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"]) or {}
    # A log may name the design by any digest that Jarvis showed for it. They mean the same one.
    same = {approved["brief_sha256"], approved.get("design_sha256")}
    if "carried" in approved:
        same.add(db.get(approved["carried"]["approval_id"])["output"]["brief_sha256"])
    missing = []
    other_looks = _looks_elsewhere(db, run, plan, earlier, missing=missing)
    return {"plan": plan, "partition": {"role": "training", "training_through": (record.get("rule") or {}).get("training_through"), "holdout_observations": holdout},
            "log": earlier["log"], "recorded_at": earlier.get("recorded_at"),
            "conflicting_reports": [r for r in earlier.get("reports", ())
                                    if checks._time_conflict(r["entry"].get("at"), r["recorded_at"])],
            "other_looks": [*earlier.get("unknown_looks", ()), *other_looks], **({"missing_links": missing} if missing else {}),
            **_disclosures(earlier), "register": {"attempts": known["on_record"] or 1, "tries": known.get("tries")},
            "capabilities": scope.capabilities((brief.get("analysis_method") or {}).get("module")), "custody": weakest(kept),
            "designs": {"approved": approved["brief_sha256"], "run": digest(brief), "approved_at": approved["approved_at"],
                        "approved_aliases": sorted(d for d in same if d),
                        "training_at": run.get("created"), "training_run_id": run["id"]}}


_charged = answer.charged


def _withheld(order):
    return {"observations": None, "unit": order.get("unit"), "mean": None, "interval_95": None,
            "costs": period_execution.UNVERIFIED, "interval_note": period_execution.WITHHELD}


def _result(run, order):
    """The training result as the person has to see it: after what it costs, if a cost was deducted, with its range."""
    if outcomes.inconsistent(run):
        return _withheld(order)
    output = run["output"]
    inputs = run["input"] if isinstance(run.get("input"), dict) else {}
    status = period_execution.reader_status(order, inputs.get("rows"), output, inputs=inputs)
    if status is False:
        return _withheld(order)
    found = {"observations": output.get("n"), "unit": output.get("unit") or order.get("unit"), "mean": None, "interval_95": None, "costs": None}
    if status:
        # The receipt already checks the published mean and dependence-adjusted
        # interval, including the absence of a range on constant or single observations.
        mean, interval = answer.modeled_values(output)
        note = period_execution.TRAINING_ONLY
        if not interval and output.get("t_statistic_careful") is not None:
            note += " The 95% range is too narrow to report around the rounded mean."
        return {**found, "costs": period_execution.MODELED, "interval_note": note,
                "mean": mean, "interval_95": interval}
    if checks.legacy_ledger_problem(order, output):
        return {**found, "costs": "costs unverified", "interval_note": plans.COSTS_UNVERIFIED}
    try:
        if note := plans.no_interval(checks.analysis_method(order)):
            # A reconciled ledger establishes the net mean, not an independent-observations interval.
            found["interval_note"] = note
            _, net = checks._period_charges(order, run["input"]["rows"], output, exact=True)
            return {**found, "mean": checks.display_mean(order, net), "costs": "after costs"}
        found["costs"] = _charged(order, output, inputs.get("rows"), inputs=inputs)
        spread = checks._spread(order, run["input"]["rows"], output)
        half = float(panels.critical(spread["n"] - 1)) * spread["sd"] / math.sqrt(spread["n"])
        mean = (checks._paired_net_mean(order, output, rows=inputs.get("rows")) if checks.deducts_no_cost(order)
                else spread["mean"])
        found["mean"], found["interval_95"] = answer.training_values(order, mean, half)
        if output.get("interval_95"):  # The method knows how its periods depend on each other.
            found["interval_95"] = [checks._show(float(value)) for value in output["interval_95"]]
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        if "interval_note" in found:  # The ledger does not agree with the rows.
            found.update(costs="costs unverified", interval_note=f"{plans.COSTS_UNVERIFIED} {found['interval_note']}")
        pass  # One observation has no range. The fixed checks say so.
    return found


def _blocking_checks(findings):
    return {item["evidence"].get("check") if item["code"] == checks.NOT_CHECKED else item["code"]
            for item in findings if item.get("severity") == checks.BLOCKER}


def _public_forecast(findings, assessed):
    """Keep diagnostic counts and all refusals, without quoting power against a disputed number of trials."""
    if not assessed or "unreported_attempts" not in _blocking_checks(findings):
        return findings, assessed
    reason = "Power is withheld until the prior attempts are reconciled. The recorded count is provisional."
    provisional = {"status": "withheld", "statement": reason, "tries": assessed.get("tries")}
    public = []
    for item in findings:
        evidence = item.get("evidence", {})
        if item["code"] in ("too_little_data", "one_bet") and ("chance" in evidence or "chance_with_those" in evidence):
            counts = {k: evidence[k] for k in ("days", "observations", "independent_observations", "counted_observations") if k in evidence}
            issue = ("Some observations depend on one another." if "independent_observations" in evidence
                     else "The planned sample may be too small.")
            item = {**item, "statement": f"{issue} {reason}", "evidence": counts,
                    "fix": "Reconcile the attempt history and reassess the number of independent observations."}
        public.append(item)
    return public, provisional


def _history_limit():
    return {"holdout": "exploratory", "later_data": "exploratory",
            "statement": "The research history blocks opening this holdout. Reconcile the reports and establish fresh data before assessing any later evidence."}


def _reach(brief, plan, approved, cutoff, able, findings, known, assessed):
    """The highest grade that this holdout can give, and the highest that later data can give. Attempts take no grade away. They raise the mark, which is said."""
    codes = {item["code"] for item in findings}
    if "training_estimate_only" in codes:
        return {"holdout": "exploratory", "later_data": "exploratory", "statement": period_execution.TRAINING_ONLY}
    history = _blocking_checks(findings)
    if history & {"earlier_look", "unreported_attempts", "changed_design", "history_incomplete", "attempts_unknown"}:
        return _history_limit()
    most = able["grades"]
    open_ = plan is not None and plan["claim"] == CONFIRM and brief.get("validation_criteria") and "specification" in brief and known["counted"] and "not_countable" not in codes
    unshared, open_ = open_ and "register_not_shared" in codes, open_ and "register_not_shared" not in codes
    short, open_ = open_ and "sample_below_criteria" in codes, open_ and "sample_below_criteria" not in codes
    later = "confirmed" if open_ and "confirmed" in most else "historical_holdout" if "historical_holdout" in most else "exploratory"
    day = grades.moment(approved["approved_at"])[0].isoformat()
    after = cutoff is not None and cutoff >= day
    if plans.version(plan)[0] == "revised_later":
        later = "exploratory"
    here = "exploratory" if later == "exploratory" or codes & {"holdout_used", "dates_unreadable", "dates_not_over"} else later if after or later != "confirmed" else "historical_holdout"
    if here == "exploratory":
        words = "The most this holdout can give is exploratory: an idea and no evidence."
    elif here == "confirmed":
        words = "The training data ends after the approval, so this holdout can confirm the claim if it meets the criteria."
    else:
        words = "The most this holdout can give is historical_holdout: a fresh historical test, and no confirmation."
        words += (f" Its dates begin before the end of the day of the approval, {day}. Observations from after the approval, given once as partition confirmation, can confirm the claim."
                  if later == "confirmed" else " If this holdout is used, it misses the criteria, and later data can then not confirm the claim. Enough later data can, if this holdout is not used." if short else " Later data cannot confirm the claim while no shared register of looks is set." if unshared else " Later data cannot confirm the claim either." if plan and plan["claim"] == CONFIRM else "")
    if here != "exploratory" and assessed and assessed["verdict"] == "unlikely" and not power.too_little(assessed):
        words += f" It is judged with all {assessed['tries']} attempts, and a clear answer is then unlikely."
    return {"holdout": here, "later_data": later, "statement": words}


def _kept(catalog, provenance):
    def one(name):
        return custody.status(catalog[name]) if name in catalog else {"enforced": False, "stage": "unknown", "statement": f"{custody.OPEN}{name} is not registered."}
    return {item["dataset_id"]: one(item["dataset_id"]) for item in provenance.values()}


def _about_method(order, rows=()):
    """A holdout opens only for the code that the person approved, because only that code can calculate it."""
    method = checks.analysis_method(order)
    if period_execution.requested(order, rows):
        yield _blocker("training_estimate_only", period_execution.TRAINING_ONLY,
                       "Keep this estimate separate. A new study needs an independently reviewed execution policy and fresh observations.")
    try:
        if (method or {}).get("implementation_sha256"):
            try:
                scope.cataloged(method)
            except scope.ScopeError as problem:
                if problem.code in ("method_version", "period_costs_differ"):
                    yield _blocker(problem.code, str(problem), "Put the approved version of the method back, or draft the idea again with the installed one."
                                   if problem.code == "method_version" else "Draft the idea again with the settings of the method as reviewed, and approve it.")
                    return
        study.require_installed(method)
    except (ValueError, OSError, TypeError) as problem:
        yield _blocker((described(problem) or {}).get("code", "method_changed"), told(problem),
                       "Put the approved version of the method back, or draft the idea again with the installed one, let a person approve it and train again.")


def cannot_run(state, db, run_or_order_id, order):
    """Why the installed method and rules would refuse a study of this work order now, as a finding, or nothing. A freeze that is made does not say it."""
    try:
        engine.approved_scope(state, db, run_or_order_id, "study")
        study.require_installed(checks.analysis_method(order))
    except (ValueError, OSError, TypeError) as problem:
        code = getattr(problem, "code", None) or (described(problem) or {}).get("code", "method_changed")
        yield _blocker(code, told(problem), "Put the approved version of the method back, or draft the idea again with the installed one, let a person approve it and train again.")


def _training_review(run, order, context, earlier, seen, other, *, comparison=(), withheld=False):
    """Resolve every training-only objection, including both cost readings, before asking for any more data."""
    brief, claim = order["approved"], (context["plan"] or {}).get("claim")
    issues = [*_about_plan(brief, claim, context["partition"]["holdout_observations"]),
              *_about_direction(run, order, claim), *_about_earlier_work(earlier),
              *_fixed_checks(run, order, context, seen), *comparison,
              *_about_tolerance(brief, {} if withheld else run["output"])]
    return _both_readings(run, claim, context, issues, other, seen)


def _collect(state, db, run, order, verified, catalog, seen):
    """Everything about opening this holdout, from the open journal. ``verified`` is the digest of the evidence that was checked before."""
    rows = _training_rows(run)
    approved, brief, provenance = _approved(db, run["parent"]), order["approved"], run["output"]["input_provenance"]
    plan, claim = brief.get("evidence_plan"), (brief.get("evidence_plan") or {}).get("claim")
    names = [item["dataset_id"] for item in provenance.values()]
    record = datasets.split_record(db, provenance["observations"]["dataset_id"]) or {}
    holdout = _observations(order, record["partitions"]["holdout"]) if (record.get("partitions") or {}).get("holdout") else None
    known, (reasons, counted) = attempts.known(state, run["id"]), attempts.unjudged(state, run["id"])
    earlier, calculation, review = _earlier_work(db, run), blind.status(db, run["id"]), objections.status(db, run["id"])
    # Even a partial cost receipt is training-only. No monitoring or file read
    # may precede that decision. Keep the independent report checks below.
    method = list(_about_method(order, rows))
    training_only = any(item["code"] == "training_estimate_only" for item in method)
    kept = _kept(catalog, provenance)
    context = _context(db, run, order, approved, plan, earlier, holdout, known, kept)
    if "tries" in known:
        known = {**known, "tries": checks.including_log(context, known["tries"])}
        context["register"]["tries"] = known["tries"]
    found = [] if engine.evidence(db, run)[1] == verified else [
        _blocker("evidence_not_verified", "The stored result does not verify, so nothing can rely on it.", "Run the training study again. If that fails too, restore the state folder from a backup.")]
    result = _result(run, order)
    if not training_only and result["costs"] == period_execution.UNVERIFIED:
        found.append(_blocker("evidence_not_verified", period_execution.WITHHELD, "Restore the original observations, ledger and marks before continuing."))
    if training_only and (found or not verified or result["costs"] != period_execution.MODELED):
        # A disagreement in the run inputs is invisible to a check given only
        # training rows and the reported output. Carry the refusal forward.
        context["execution_withheld"] = True
    if run["input"].get("prerequisites"):
        from . import revisions
        change = revisions.support(state, run["id"], required=True)
        if change and change["status"] == "suspended":
            found.append(_blocker("premise_changed", change["reason"], change["next_step"]))
    history = [*_about_attempts(known, reasons, claim, counted, protocol=brief.get("protocol")),
               *_about_register(db, names, claim), *context.get("missing_links", ())]
    other = None if training_only else _other_reading(run, order)
    comparison, objections_found = list(_about_calculation(calculation, claim)), list(_about_objections(review))
    withheld = training_only or result["costs"] == period_execution.UNVERIFIED

    def review_training():
        # Training-only execution evidence must be checked on every call.
        return _training_review(run, order, context, earlier, {} if training_only else seen, other,
                                comparison=comparison, withheld=withheld)

    training = review_training()
    if training_only and not any(item["evidence"].get("check") == "execution_unverified" for item in training):
        # The supplied split or design can contradict an otherwise valid record.
        result = _withheld(order)
    # Review the training record before looking at even a readable holdout.
    # Use split counts until actual counts are available for a permitted check.
    found += [*method, *_about_present_design(state, db, approved, brief)]
    # The approved market and snapshot are catalog metadata. Report a changed
    # registration even if another finding already rules out source access.
    try:
        scope.check_observations(brief, provenance["observations"]["dataset_id"], catalog)
    except scope.ScopeError as problem:
        found.append(_blocker(problem.code, str(problem), "Restore the original registration or approve the changed study."))
    unknown = any(one["stage"] == "unknown" for one in kept.values())
    about_data = []
    if not unknown and not checks.blockers([*found, *training, *objections_found, *history]):
        about_data = list(_about_data(db, run, order, catalog, provenance, seen, claim))
        measured = seen.pop("observations", None)
        if measured is not None and measured != holdout:
            holdout = context["partition"]["holdout_observations"] = measured
            training = review_training()
    elif not checks.blockers(method):
        about_data = list(_frozen_links(db, provenance))
    found += [*training, *objections_found, *history]
    late = any(item["code"] == "future_data" for item in found)  # One new file repairs both parts, so it is said once.
    found += [item for item in about_data if not (late and item["code"] == "future_data")]
    if unknown:
        found.append(_blocker("custody_unknown", weakest(kept)["statement"], "Put the custody receipt back, then check the study again."))
    no_forecast = withheld or plans.no_interval(checks.analysis_method(order))
    found = _plain(sorted(_said_once(found, lambda count: plan is not None and not no_forecast and (_power(run, order, plan, count, known.get("tries")) or {}).get("verdict") == "likely"), key=lambda item: (checks.BLOCKER, checks.WARNING, checks.NOTE).index(item["severity"])))
    # Never more observations than the plan or the holdout has.
    # Forecasts require both an interval and eligibility for a later test.
    assessed = None if no_forecast else plan and _power(run, order, plan, plan["expected_observations"] if holdout is None else min(holdout, plan["expected_observations"]), known.get("tries"))
    found, assessed = _public_forecast(found, assessed)
    able = context["capabilities"]
    if no_forecast:
        able = {**able, "grades": [grade for grade in able["grades"] if grade != "confirmed"]}
    covered = {"approval": {name: approved[name] for name in ("approval_id", "brief_sha256", "design_sha256", "approved_at", "reviewer", "evidence_rules") if name in approved},
            # Keep raw reports for audit. An identical retry does not change the decision.
            "training_run": run["id"], "result_sha256": digest(run["output"]), "findings": found,
            "earlier_work": {k: v for k, v in earlier.items() if k != "reports"}, "attempts": known,
               "objections": review, "independent_calculation": calculation, "custody": kept,
               "datasets": {name: (catalog.get(name) or {}).get("sha256") for name in names}}
    terms = plans.terms(plan)
    logged = [{"step": number, **{name: entry[name] for name in VARIANTS + ("step_id",) if name in entry}}
              for number, entry in enumerate(earlier["log"], 1) if "variants_tried" in entry]
    if "kept_best" in ((plan or {}).get("attempts_elsewhere") or {}):
        prior = plan["attempts_elsewhere"]
        terms.append(("Approved outside attempts", f"{prior['count']} · {plans.selection(prior)}"))
    return {"training_run_id": run["id"], "order_id": run["parent"], "study_type": checks.study_type(order), "claim": claim, "result_type": (plan or {}).get("result_type"), "shows": plans.ranks(brief), "data_version": plans.version(plan)[1], "question": brief.get("question"), "hypothesis": brief.get("hypothesis"),
            **({"approved_terms": [{"label": name, "description": text} for name, text in terms]} if terms else {}),
            **({"logged_variants": logged} if logged else {}),
            "approved_at": approved["approved_at"], "approved_by": approved["reviewer"], "brief_sha256": approved["brief_sha256"], "design_sha256": approval.design_sha256(brief),
            "result": result, "criteria": brief.get("validation_criteria"), "holdout_observations": holdout, "power": assessed, "attempts": {name: known[name] for name in ("attempts", "on_record", "counted", "statement")},
            "earlier_work": earlier["statement"], "independent_calculation": calculation and calculation["state"], "objections": review and review["state"], "review": review and review["message"], "between_periods": None if withheld else _between(order, other),
            "blockers": checks.blockers(found), "warnings": _open(found), "notes": _noted(found), "custody": kept,
            "highest_grade": _reach(brief, plan, approved, (record.get("rule") or {}).get("training_through"), able, found, known, assessed),
            "readiness_sha256": digest(_plain(covered))}


def _said_once(found, likely):
    """A holdout that is shorter than the criteria ask for gives two warnings about the same shortage. The one that it cannot meet them is accepted, and the chance is a note beside it.

    ``likely`` tells whether as many observations as the criteria ask for would make a clear answer likely. If not, the chance is low for another reason, such as many attempts or a small
    effect, and stays a warning. So does one that asks how the book is held, or that rests on observations that depend on each other."""
    short = next((item for item in found if item["code"] == "sample_below_criteria" and item["severity"] == checks.WARNING), None)
    if short is None or not likely(short["evidence"]["least"]):
        return found
    return [{**item, "severity": checks.NOTE} if item["code"] == "too_little_data" and item["severity"] == checks.WARNING and not {"mean_if_held", "independent_expected_in_holdout"} & set(item["evidence"])
            else item for item in found]


def _power(run, order, plan, count, tries, outside=1):
    """The chance of a clear answer from ``count`` observations after ``tries`` attempts, with the variability of the training part. ``outside`` of them are tests on
    data outside the training part."""
    rows = _training_rows(run)
    if period_execution.requested(order, rows) or _unsupported_pnl(run, order):
        return None
    try:
        training = checks._spread(order, rows, run["output"])
    except (ValueError, KeyError, TypeError, ArithmeticError):
        training = None  # One observation has no spread. The size of the holdout and the criterion are known all the same.
    basis = plans.forecast_basis(plan, {**order["approved"], "analysis_method": checks.analysis_method(order)})
    assessed = power.assess(plan, training=training, holdout_n=max(1, count), tries=tries,
                            above=checks.criterion(order), outside=outside, cost_basis=basis)
    return {**assessed, "cost_basis": basis}


def _independent(db, run, order, plan, count):
    """How many of ``count`` later observations the chance counts: each one up to the size of the plan, and beyond it the share in which the plan counted those of
    the holdout. Of 180 periods with outcomes that overlap it may have counted 60, so 360 later ones count as 120. The size of the plan itself is no limit.
    Otherwise a small plan could never use later data, however long a person waits."""
    record = datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"])
    held = max(1, _observations(order, record["partitions"]["holdout"]))
    planned = plan["expected_observations"]
    return max(min(count, planned), count * min(held, planned) // held)


def _verified(state, run_id):
    """The digest of the evidence if it verifies, otherwise None. It can start another process, so no lock may be held."""
    finding = next(iter(outcomes.findings(state, run_id=run_id)), {})
    return finding.get("evidence_sha256") if finding.get("evidence_status") == "verified" else None


def _earlier_training(db, run):
    """A missing rules marker cannot override the approval recorded with training."""
    if by_these_rules(db, run):
        return False
    if reason := outcomes.refused(db, run):
        raise coded("training_changed", f"{reason} Check the original approval and training records before opening the holdout.")
    return True


def check(state, training_run_id):
    """Whether the holdout of a training run may be opened, and everything a person has to know before they decide.

    Returns {"ready", "stage", "blockers", "warnings", "notes", "power", "custody", "highest_grade", "readiness_sha256", "next_action", "screen", ...}. ``stage``
    is blocked, ready, open or earlier_rules. ``screen`` is one page of text for the person. Raises ValueError for anything but a training study.
    """
    gate.record(training_run_id)
    db = Journal.reader(state)
    try:
        run, order = _training(db, training_run_id)
        _training_rows(run)
        gate.rows(*(item["dataset_id"] for item in run["output"]["input_provenance"].values()))
        standing.require(state, training_run_id)
        if stored := opening(db, training_run_id, for_release=True):
            return _opened(state, db, run, order, stored)
        earlier = _earlier_training(db, run)
        catalog = datasets.registry(engine.ROOT)
        found = _collect(state, db, run, order, _verified(state, training_run_id), catalog, {})
        if not earlier or period_execution.requested(order, run["input"]["rows"]) or _unsupported_pnl(run, order):
            stage = "blocked" if found["blockers"] else "ready"
        else:
            held = _held(db, run) if _frozen(db, run) else None
            stops = [*cannot_run(state, db, run["parent"], order)] if held == [] else []
            stage, found = "earlier_rules", {**_as_before(found), "holdout_runs": held,
                                             "next_action": None if held is None else _cannot(stops) if stops else _after_opening(db, held), **({"blockers": stops} if stops else {})}
    finally:
        db.db.close()
    found = {"ready": stage != "blocked", "stage": stage, **found}
    found["next_action"] = found.pop("next_action", None) or _next(found)
    return {**found, "screen": markdown(found)}


def _as_before(found):
    """An approval from before 0.8.1 opens as it did then. What stands against the result is said and stops nothing."""
    said = [{**item, "severity": checks.WARNING} for item in found["blockers"]]
    return {**found, "blockers": [], "warnings": [_warning("earlier_rules", "The design was approved before the evidence rules of 0.8.1. Its holdout opens as before, and its result stays exploratory.",
                                                           "Approve the design again under the present rules if the result is meant to count."), *said, *found["warnings"]],
            "highest_grade": {"holdout": "exploratory", "later_data": "exploratory", "statement": "The most this result can give is exploratory: the design was approved before the evidence rules of 0.8.1."}}


def _held(db, run):
    """The studies that were given a holdout or later data for this work order. The oldest ones have no note of the opening, and only their input or their result names the training run."""
    return [row[0] for row in db.db.execute(
        "SELECT r.id FROM runs r WHERE r.parent=? AND (EXISTS (SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='holdout_opened') OR r.action='study' AND ("
        "CASE WHEN json_valid(r.input) THEN json_extract(r.input, '$.training_run_id') END IS NOT NULL OR r.status='ok' AND "
        "CASE WHEN json_valid(r.output) THEN json_extract(r.output, '$.training_run_id') END IS NOT NULL)) ORDER BY r.rowid", (run["parent"],))]


def _after_opening(db, held):
    if not held:
        return "The holdout is open. Run the study once with partition holdout."
    runs = [db.get(name) for name in held]
    if any(run["status"] in ("ok", "running") for run in runs):
        return "The holdout was used. Read its result, then record a conclusion."
    said = runs[-1]["output"].get("error") if isinstance(runs[-1]["output"], dict) else None
    return (f"The holdout was used, and its study stopped without a result. {_flat(said, 400)}".rstrip() + " The data was given out, so it does not count as new again. "
            "Correct the cause, then test the design on data from after its approval, or on a holdout that nobody has used.")


def _cannot(stops):
    return f"The holdout is frozen and cannot be run now. {stops[0]['statement']} {stops[0]['fix']}"


def _opened(state, db, run, order, stored):
    held = _held(db, run)
    # Re-evaluating a study with an unavailable method would turn the same
    # problem into an additional, misleading calculation failure.
    stops = [] if held else list(cannot_run(state, db, run["parent"], order))
    if not held and not stops:
        stops = _before_use(db, run, order, stored)
    said = {name: stored[name] for name in ("claim", "approved_at", "design_sha256", "power", "attempts", "custody", "highest_grade", "readiness_sha256") if name in stored}
    warnings = _open(stored["findings"])
    if "unreported_attempts" in _blocking_checks(stops):
        # Keep the person's original opening intact. Its power and pass mark
        # describe the record then, not the attempt history known today.
        current, said["power"] = _public_forecast([*stops, *warnings], said.get("power"))
        stops, warnings = checks.blockers(current), _open(current)
        said["highest_grade"] = _history_limit()
    return {"ready": False, "stage": "open", "training_run_id": run["id"], "order_id": run["parent"], **said, "blockers": stops, "warnings": warnings, "notes": stored.get("notes", []), "opening": _told(stored),
            "holdout_runs": held, "next_action": _cannot(stops) if stops else _after_opening(db, held),
            "screen": f"The holdout was opened on {stored['at'][:10]} by {stored['person']}" + (f", who accepted {_these(stored['accepted_warnings'])}" if stored["accepted_warnings"] else "")
            + f". {said['highest_grade']['statement']}" + (f" It cannot run now: {stops[0]['statement']}" if stops else "")}


def _next(found):
    if any(item["code"] == "training_estimate_only" for item in found.get("blockers", ())):
        return ("Keep the holdout closed. Review the training record and all blockers. "
                "Any prospective test needs a new design, independent review and fresh observations.")
    if found["stage"] == "earlier_rules":
        return "Freeze the training run to open the holdout, as before."
    if found["stage"] == "ready":
        sealed, open_ = any(one["stage"] == "sealed" for one in found["custody"].values()), warning_codes(found["warnings"])
        return ("Show the person this screen. " + (f"It asks them to accept {_these(open_)}. Never answer that for them. If they accept and decide" if open_ else "If they decide")
                + " to open the holdout, freeze the training run with readiness_sha256, their name" + (" and accepted_warnings with the codes that they accepted." if open_ else ".")
                + (" The rows are with a custodian, so the first freeze only writes the request that the custodian needs." if sealed else ""))
    codes = [item["code"] for item in found["blockers"]]
    if codes == ["earlier_work_not_stated"]:
        return LOG_FIX
    # A new file comes first: whatever is repaired on this one has to be done again on that one.
    left = [item for item in found["blockers"] if item["code"] != "earlier_work_not_stated" or len(codes) == 1]
    first = next((item for item in left if item["code"] in NEW_DATA or "replaces" in item["fix"]), left[0])
    return f"Repair what stands against opening, then check again. First: {first['fix']}"


# ---------------------------------------------------------------- one screen for the person

def _these(codes):
    return f"{'this warning' if len(codes) == 1 else f'these {len(codes)} warnings'}: {', '.join(codes)}"


def _flat(text, most=300):
    text = " ".join(str(text or "").split())
    return text if len(text) <= most else text[:most - 1] + "…"


# True of every study, so it stands on the screen whatever the person was told before.
NOT_DONE = "Jarvis has not compared the data with any other source, so it cannot say that they are right. It does not watch, trade or report anything later, and no result is certain."


# Without a signed policy the name of a decision is only what the chat passed on.
NOT_CHECKED = "Jarvis writes down the name it is given and cannot check who decided: an assistant could give this decision without asking you."


def markdown(found):
    """What a person must know at the second decision, on one screen. Texts of a brief are quoted on one line, so none can add lines of its own."""
    result, reach = found["result"], found["highest_grade"]
    spread = f" (95% range {result['interval_95'][0]} to {result['interval_95'][1]})" if result["interval_95"] else ""
    note = result.get("interval_note")
    if result["costs"] == period_execution.UNVERIFIED:
        summary = f"Withheld. {note}"
        forecast = "Not assessed because the training result is withheld."
    else:
        summary = f"{result['mean'] or 'no mean'} {result['unit'] or ''}{spread}"
        if result["observations"] is not None:
            summary += f", {result['observations']} observations"
        if result["costs"]:
            summary += f", {result['costs']}"
        if note:
            summary += f". {note}"
        if result["costs"] == period_execution.MODELED:
            forecast = "Not applicable to a training estimate."
        elif note:
            forecast = "none. " + note
        else:
            forecast = found["power"]["statement"] if found["power"] else "not known, because the brief has no evidence plan"
    lines = [f"**Claim** · {found['claim'] or 'not stated'}: {_flat(found['hypothesis'] or found['question'])} **Result type** · {_shown(found)}",
             f"**Approved** · {found['approved_at'][:10]} by {_flat(found['approved_by'], 100)}, design {found['design_sha256'][:12]}. **Version of the data** · {_flat(found['data_version'], 400)}",
             f"**Training result** · {summary}",
             *(f"**{item['label']}** · {plans.markdown_value(item['label'], item['description'])}" for item in found.get("approved_terms", ())),
             *([f"**Between two periods** · {found['between_periods']}"] if found.get("between_periods") else []),
             f"**Chance of a clear answer** · {forecast}",
             f"**Counts as shown if** · {_mark(found)}",
             f"**Tried before** · {_flat(found['attempts']['statement'], 400)} {found['earlier_work']}",
             *(f"**Log step {row['step']}** · {row['variants_tried']} variant{'s' if row['variants_tried'] != 1 else ''} tried · "
               + ("kept the best" if row["kept_best"] else "did not select the best")
               + (f" · ID `{row['step_id']}`" if "step_id" in row else "") for row in found.get("logged_variants", ())),
             f"**Highest grade** · {reach['statement']}",
             f"**Who could have read the holdout** · {weakest(found['custody'])['statement']} {NOT_DONE}"]
    if found["review"]:
        challenge = "A fresh reviewer looked for faults. " + found["review"]
    elif result["costs"] in (period_execution.MODELED, period_execution.UNVERIFIED):
        challenge = "No reviewer has recorded a challenge to this training estimate."
    else:
        challenge = "Nobody looked for faults in this study yet. A review is not required. If you want one, ask for it before you open the holdout."
    lines.append("**Challenged** · " + challenge)
    for title, items in (("Keeps the holdout shut", found["blockers"]), ("Warnings", found["warnings"])):
        lines += [f"**{title}** · {'' if items else 'none'}", *(f"- `{item['code']}` {_flat(item['statement'], 600)} {_flat(item['fix'], 600)}" for item in items)]
    if found["notes"]:
        lines += ["**For your information** · nothing to accept", *(f"- `{item['code']}` {_flat(item['statement'], 600)} {_flat(item['fix'], 600)}" for item in found["notes"])]
    if found["stage"] == "ready":
        open_ = warning_codes(found["warnings"])
        lines.append("**What you decide** · " + (f"Whether you accept {_these(open_)}. The holdout stays shut unless you accept {'it' if len(open_) == 1 else 'every one'}. And whether" if open_ else "Whether")
                     + " to open the holdout. It can be used once, and a design that changes afterwards is another attempt." + ("" if gate.configured() else f" {NOT_CHECKED}"))
    return "\n".join(lines)


def _shown(found):
    """The kind of result that the plan claims, and for a ranking what it leaves open, whatever the texts of the brief say."""
    stated = plans.RESULT_TYPES[found["result_type"]][0] if found["result_type"] else plans.NOT_STATED
    return stated + (f". {found['shows']}" if found["shows"] else "")


def _mark(found):
    """What the approved criteria ask of the holdout, in words."""
    asked, unit, assessed = found["criteria"], found["result"]["unit"], found["power"]
    if found["result"]["costs"] == period_execution.UNVERIFIED:
        return "The training result is withheld. It cannot satisfy validation criteria."
    if found["result"]["costs"] == period_execution.MODELED:
        return "A modeled training estimate cannot satisfy holdout or confirmation criteria."
    if assessed and assessed.get("status") == "withheld":
        return "Reconcile the attempt count before calculating a pass mark."
    if not asked:
        return "no structured validation criteria were approved for the holdout, so the result can only be described"
    # A forecast speaks about the approved method. Realized training costs may be zero.
    charged = (assessed or {}).get("cost_basis")
    if charged is None and found["result"]["costs"] == "after costs":
        charged = "after costs"
    basis = f" {charged}" if charged in ("before costs", "after costs") else ""
    unit = f" {unit}" if unit else ""
    if found["result"].get("interval_note"):
        return (f"the holdout mean{basis} is above {_flat(asked['mean_excess_above'], 40)}{unit} with at least {asked['min_sample_size']} observations. "
                "That is no clear answer, because nothing says how far chance alone could move this mean")
    if not assessed:  # No plan, so nothing opens.
        return f"the holdout mean is above {_flat(asked['mean_excess_above'], 40)}{unit} with at least {asked['min_sample_size']} observations"
    tries, limit, required = assessed["tries"], assessed["above"], assessed["required_mean"]
    # The same basis as the result above, and the same rule as ``answer.read``.
    said = f"{limit:.4g}{unit}, the approved criterion" + (f" of {_flat(asked['mean_excess_above'], 40)} less the stated cost" if limit > 0 and limit != float(asked["mean_excess_above"]) else "")
    return (f"the holdout mean{basis} lies above about {required:.4g}{unit}, with at least {asked['min_sample_size']} observations. That is the larger of {said}, and {power.pass_mark(tries):.2f} "
            f"standard errors above 0. The second one is counted again on the holdout, with its own standard error and a little more for a small sample. {tries} attempt{' is' if tries == 1 else 's are'} counted, and each one more raises it")


# ---------------------------------------------------------------- the second decision

def warning_codes(warnings):
    """What a person has to accept, each code once."""
    return sorted({item["code"] for item in warnings})


def _codes_given(accepted):
    if accepted is not None and (not isinstance(accepted, list) or any(not isinstance(code, str) for code in accepted)):
        raise coded("warnings_open", "Give accepted_warnings as a list with the codes of the open warnings, as they stand in the check of the study.")
    return sorted(set(accepted or ()))


def _not_accepted(warnings, given, shut):
    """The blocker for a list that is not exactly the open warnings, with the text of each. None if it is."""
    wanted = warning_codes(warnings)
    if given == wanted:
        return None
    left, more = [code for code in wanted if code not in given], [code for code in given if code not in wanted]
    words = [f"{len(wanted)} warning{' is' if len(wanted) == 1 else 's are'} open, and {shut} until the person accepts exactly {'this one' if len(wanted) == 1 else 'these'}."] if wanted else []
    words += [f"`{item['code']}`: {item['statement']}" for item in warnings]
    words += [f"Not accepted yet: {', '.join(left)}."] if left else []
    words += [f"The list also names what is no open warning: {', '.join(more)}."] if more else []
    return _blocker("warnings_open", " ".join(words), "Show the person each warning word for word and ask whether they accept it. Give accepted_warnings only as they answer. What they do not accept has to be repaired first."
                    if wanted else "Leave accepted_warnings out, or check the study again.", open=wanted, given=given)


class _Decision:
    """Asked by ``datasets.freeze_training`` inside its transaction. It recomputes everything, so nothing can change between reading and opening."""

    def __init__(self, state, db, run, order, verified, load_catalog, readiness_sha256, person, accepted):
        self.asked, self.given, self.person, self.accepted = (state, db, run, order, verified), readiness_sha256, person, accepted
        self.catalog, self.seen, self.claim, self.warnings = load_catalog, {}, None, []

    def prepare(self):
        """Calculate the fixed checks before the journal is locked: they take longest, and ``made`` finds them if nothing changed."""
        found = _collect(*self.asked, self.catalog(), self.seen)
        # freeze_training asks for permission and can migrate old splits
        # before it repeats the decision inside its transaction.
        if found["blockers"]:
            raise Refused(found["blockers"], next_action="Repair every point, then check the study again.")

    def made(self):
        found = _collect(*self.asked, self.catalog(), self.seen)
        self.claim = found["claim"]
        if found["blockers"]:
            raise Refused(found["blockers"], next_action="Repair every point, then check the study again.")
        self.warnings, open_ = found["warnings"], _not_accepted(found["warnings"], self.accepted, "the holdout stays shut")
        if self.given is None or self.person is None:
            raise Refused([_blocker("decision_missing", "No blocker stands against opening this holdout, and nobody has decided to open it.",
                                    "Check the study, show the person the screen, and freeze with its readiness_sha256 and their name."), *([open_] if open_ else [])])
        if self.given != found["readiness_sha256"]:
            raise Refused([_blocker("readiness_stale", "Something changed since the person read the check: the result, the design, a finding, an attempt, an objection, the data or its custody. "
                                    f"On record now: {found['earlier_work']}",
                                    "Check the study again and let the person decide about what it says now.")])
        # The opening itself can show one more: about rows that a custodian has released, or a look that an older Jarvis left. ``accepts`` then names it, and
        # compares the whole list again. So a code that is not open here is judged there, unless the rows are not even released.
        sealed = any(one["stage"] == "sealed" for one in found["custody"].values())
        if open_ and (sealed or not set(warning_codes(self.warnings)) <= set(self.accepted)):
            raise Refused([open_])
        kept = ("readiness_sha256", "claim", "approved_at", "brief_sha256", "design_sha256", "result", "holdout_observations", "power", "custody", "attempts", "earlier_work",
                "independent_calculation", "objections", "highest_grade")
        kept += tuple(name for name in ("approved_terms", "logged_variants") if name in found)
        return {"evidence_rules": approval.RULES, "person": self.person, "identity": "host_supplied" if gate.identity() else authority.LOCAL,
                "findings": found["warnings"], "notes": found["notes"], "accepted_warnings": self.accepted, **{name: found[name] for name in kept}}

    def stops(self, records, rows):
        """What stands against rows that a custodian gave out just now: what will stop the calculation, and their dates. The check said it about a readable file."""
        from . import validation
        record, order = records["observations"], self.asked[3]
        if "custody" not in record["source"]:
            return []
        given, trained = rows["observations"], self.asked[2]["input"]["rows"]
        dates = [grades.moment(value) for value in validation.dates_of(given, order["approved"], record["rule"].get("date_column"))]
        return _plain([*_about_held_dates(dates), *_with_order(_stops(order, given, trained, "holdout", record["rule"], "this holdout")[1], order, given), *_scaled(order, trained, [*trained, *given])])

    def accepts(self, looked, stops):
        """The rows of the holdout were compared with every earlier look, and the calculation was tried. Refusing here keeps nothing of them. Returns the
        findings that are stored: those of the check, and the warnings that only this step could find."""
        if blocked := checks.blockers(stops):
            raise Refused(blocked, next_action="Tell the custodian what is wrong. A corrected file needs a new division and a new release.")
        if looked["checked_against"] == "nothing":
            raise Refused([_blocker("register_unavailable", looked["note"], "Check the study again after that.")])
        if self.claim == CONFIRM and looked["holdout_freshness"] != "fresh":
            raise Refused([_blocker("holdout_used", f"The holdout is not shown to be new, so it cannot support a claim to confirm. {looked['note']}",
                                    "Take data that nobody has used, wait for new observations, or approve a plan that claims only to estimate.")])
        said = [*self.warnings, *stops]
        if looked["holdout_freshness"] != "fresh" and "holdout_used" not in warning_codes(said):
            said.append(_not_new(self.claim, looked))
        if open_ := _not_accepted(said, self.accepted, "the holdout stays shut"):
            raise Refused([open_])
        return said


def open_holdout(state, db, run, load_catalog, *, readiness_sha256=None, person=None, accepted_warnings=None):
    """Freeze a training run and open its holdout. For an approval of 0.8.1 it takes the ``readiness_sha256`` of ``check``, the person's name and the codes of
    the open warnings that the person accepted, which has to be all of them.

    Returns the freeze receipt with ``exposure`` and, under the rules of 0.8.1, ``opening``. Raises ``Refused`` with every blocker, or ValueError.
    A refusal writes one event and changes nothing else. Repeating a finished freeze gives the same answer.
    """
    # Under host policy, report a disconnected register before its absence
    # can make every receipt appear invalid. Recheck it again at release.
    gate.require_freeze_register()
    if run["action"] != "study" or not _is_training(run) or _earlier_training(db, run):
        if run["action"] == "study" and run["parent"] and run["status"] == "ok":  # Nothing is opened, or said to be open, for code that cannot calculate the holdout.
            order = db.get(run["parent"])["output"]
            if stops := _before_use(db, run, order, None):
                raise Refused(stops)
            study.require_installed(checks.analysis_method(order))
        try:
            return datasets.freeze_training(db, run, load_catalog)
        except datasets.Sealed as sealed:
            raise coded("waiting_for_custodian", _ask_custodian(sealed, load_catalog(), person)) from None
    if stored := opening(db, run["id"], for_release=True):
        exposure.check_opening(db, stored)
        order = db.get(run["parent"])["output"]
        if stops := _before_use(db, run, order, stored):
            raise Refused(stops)
        study.require_installed(checks.analysis_method(order))
        return {**datasets.freeze_training(db, run, load_catalog), "opening": _told(stored)}
    person = None if person is None and not gate.current() else _name(person)
    if readiness_sha256 is not None and not isinstance(readiness_sha256, str):
        raise coded("readiness_stale", "Give readiness_sha256 as it stands in the check of the study.")
    accepted = _codes_given(accepted_warnings)
    decision = _Decision(state, db, run, db.get(run["parent"])["output"], _verified(state, run["id"]), load_catalog, readiness_sha256, person, accepted)
    try:
        decision.prepare()
        frozen = datasets.freeze_training(db, run, load_catalog, decision=decision)
    except datasets.Sealed as sealed:
        problem = Refused([_blocker("waiting_for_custodian", str(sealed), _ask_custodian(sealed, load_catalog(), person))])
    except authority.Denied:
        raise  # The policy refused, and its own log says so.
    except (OSError, ValueError, KeyError) as refused:
        problem = refused
    else:
        return {**frozen, "opening": _told(opening(db, run["id"]))}
    found = problem.findings if isinstance(problem, Refused) else [{"code": getattr(problem, "code", "not_opened"), "statement": str(problem)}]
    db.event(run["id"], REFUSED, {"refused": "The holdout was not opened.", "codes": [item["code"] for item in found], "why": [item["statement"] for item in found],
                                  "readiness_sha256": readiness_sha256, "person": person, "accepted_warnings": accepted})
    raise problem from None


def _is_training(run):
    provenance = (run["output"] or {}).get("input_provenance") if isinstance(run["output"], dict) else None
    return run["status"] == "ok" and bool(provenance) and all(item.get("role") == "training" for item in provenance.values())


def _ask_custodian(sealed, catalog, person):
    """Write the request for each dataset that a custodian holds. Returns what a person does next."""
    return " ".join(custody.request(catalog[name], sealed.frozen, by=person)["next_action"] for name in sealed.identifiers)


def _decision_matches(db, run, order, decision, frozen_at):
    """Check the recorded decision against the approval, without substituting today's person or recomputing historical warnings."""
    approved = _approved(db, run["parent"])
    brief, person = order["approved"], decision["person"]
    times = [grades.moment(value)[1] for value in (approved["approved_at"], run["created"], decision["at"], frozen_at)]
    return (all(times) and times == sorted(times)
            and 1 <= len(person) <= 100 and person.isprintable() and person == person.strip()
            and decision["approved_at"] == approved["approved_at"] and decision["evidence_rules"] == approval.RULES
            and decision["brief_sha256"] == approved["brief_sha256"] == order["brief_sha256"]
            and decision["design_sha256"] == approval.design_sha256(brief)
            and decision["claim"] == brief["evidence_plan"]["claim"]
            and re.fullmatch(r"[0-9a-f]{64}", decision["readiness_sha256"])
            and all(item["dataset_id"] in decision["custody"] for item in run["output"]["input_provenance"].values())
            and bool(_told(decision)))


def _training_freeze(frozen, training_run_id):
    """One order may train on distinct datasets. All inputs of a single run share its exact receipt."""
    return {name: receipt for name, receipt in frozen.items() if receipt.get("training_run_id") == training_run_id}


def _freeze_proof(db, training_run_id, stamp, *, decision=None, frozen_at=None):
    """Verify training evidence and every freeze copy without loading held rows."""
    try:
        run, order = _training(db, training_run_id)
        inputs = run["output"]["input_provenance"]
        partitions = {kind: item["partition_id"] for kind, item in inputs.items()}
        expected = {"training_run_id": training_run_id, "order_id": run["parent"],
                    "training_partitions": partitions, "training_output_sha256": digest(run["output"])}
        copies = _training_freeze(datasets.frozen_orders(db, run["parent"]), training_run_id)
        if (run["id"] != training_run_id or "observations" not in inputs or stamp != digest(expected)
                or run["input"]["input_provenance"] != inputs
                or set(copies) != {item["dataset_id"] for item in inputs.values()}
                or len(copies) != len(inputs) or any(copy != expected for copy in copies.values())):
            return False
        for kind, item in inputs.items():
            split = datasets.split_record(db, item["dataset_id"])
            held = split["partitions"]["holdout"]
            if (not partitions[kind] or split["partitions"]["training"]["partition_id"] != partitions[kind]
                    or partitions[kind] != datasets._partition_id(split["source"], split["rule"], "training", item["partition_sha256"])
                    or held["partition_id"] != datasets._partition_id(split["source"], split["rule"], "holdout", held["sha256"])
                    or datasets.partition_provenance(split, "training") != item):
                return False
        if decision is not None and not _decision_matches(db, run, order, decision, frozen_at):
            return False
        if outcomes.refused(db, run):
            # A missing attestation may mean the register itself is unavailable.
            # Give its recovery instructions before blaming the opening.
            exposure.used(db, ())
            return False
        return True
    except (authority.Denied, exposure.Unavailable):
        raise
    except MALFORMED + (ValueError, sqlite3.Error):
        return False


def opening(db, training_run_id, *, for_release=False):
    """Read the original decision. A new use also requires an exact match to the current training records."""
    events = [event for event in db.entries(training_run_id) if event["kind"] in (OPENING, "training_frozen")]
    stored = [event for event in events if event["kind"] == OPENING]
    if not stored:
        run = db.get(training_run_id)
        if not by_these_rules(db, run) or not any(receipt.get("training_run_id") == training_run_id for receipt in datasets.frozen_orders(db, run["parent"]).values()):
            return None
        raise coded("opening_missing", MISSING)
    if any(not isinstance(event.get("details"), dict) for event in events):
        raise coded("record_unreadable", DAMAGED)
    details = {"at": stored[0]["at"], **stored[0]["details"]}
    frozen = [event["details"].get("receipt_sha256") for event in events if event["kind"] == "training_frozen"]
    if (len(stored) != 1 or frozen != [details.get("receipt_sha256")] or not isinstance(details.get("findings"), list) or not isinstance(details.get("person"), str)
            or any(not isinstance(item, dict) or item.get("severity") not in (checks.BLOCKER, checks.WARNING) for item in details["findings"])
            or not isinstance(details.get("notes", []), list) or any(not isinstance(item, dict) or item.get("severity") != checks.NOTE for item in details.get("notes", []))
            or details.get("accepted_warnings") != warning_codes(item for item in details["findings"] if item["severity"] == checks.WARNING)
            or not isinstance(details.get("custody"), dict) or not all(isinstance(one, dict) for one in details["custody"].values())
            or for_release and (events[0]["kind"] != OPENING or "at" in stored[0]["details"]
                                or not _freeze_proof(db, training_run_id, details.get("receipt_sha256"),
                                                     decision=details, frozen_at=events[-1]["at"]))):
        raise coded("record_unreadable", DAMAGED)
    return details


def _missing_anchor():
    return _blocker("anchor_missing", exposure.REVIEW["anchor_missing"], "Restore the saved history anchor and check this study again.")


def _before_use(db, run, order, stored):
    """An old opening remains history. Recheck the evidence before any new use."""
    rows = _training_rows(run)
    if period_execution.requested(order, rows):
        return checks.blockers(_about_method(order, rows))
    if _unsupported_pnl(run, order):
        return [_blocker("evidence_not_verified", period_execution.WITHHELD, "Reconcile the original ledger and marks before continuing.")]
    if stored is None:
        return []  # An earlier approval without an opening is exploratory.
    approved = _approved(db, run["parent"])
    known, stops = None, checks.blockers(stored.get("findings", ()))
    if exposure.anchor_missing(stored):
        stops.append(_missing_anchor())
    claim = (order["approved"].get("evidence_plan") or {}).get("claim")
    stops.extend(checks.blockers(_about_design(db, run, claim)))
    if "receipt_sha256" in stored:
        try:
            known = attempts.known(exposure._folder(db), run["id"])
            stops.extend(checks.blockers(_about_attempts(known, (), claim, protocol=order["approved"].get("protocol"))))
        except authority.Denied:
            raise
        except MALFORMED + (ValueError, OSError, sqlite3.Error):
            stops.append(_blocker("attempts_unknown", "The current register of attempts cannot be read.",
                                 "Recover the register before requesting more data."))
    return [*stops, *_confirmation_history(db, run, order, approved, known)]


def require_opened(db, receipt):
    """A holdout of a design approved under the evidence rules is read only if its own training run was opened by the checks and a person's decision.
    An earlier version of Jarvis knows neither, and its freeze leaves the same receipt without an opening."""
    if not isinstance(receipt, dict) or not isinstance(receipt.get("training_run_id"), str):
        raise coded("record_unreadable", DAMAGED)
    stored = opening(db, receipt["training_run_id"], for_release=True)
    if stored is not None and stored.get("receipt_sha256") != digest(receipt):
        raise coded("record_unreadable", DAMAGED)
    exposure.check_opening(db, stored)
    run, order = _training(db, receipt["training_run_id"])
    if stops := _before_use(db, run, order, stored):
        raise Refused(stops)
    if stored is None and not _freeze_proof(db, receipt["training_run_id"], digest(receipt)):
        raise coded("record_unreadable", DAMAGED)


def _told(stored):
    return {"opened_at": stored["at"], "person": stored["person"], "identity": stored["identity"], "earlier_work": stored["earlier_work"], "attempts": stored["attempts"]["statement"],
            **{name: stored[name] for name in ("approved_terms", "logged_variants") if name in stored},
            "warnings": [{name: item[name] for name in ("code", "statement")} for item in _open(stored["findings"])], "notes": [{name: item[name] for name in ("code", "statement")} for item in stored.get("notes", [])], "accepted_warnings": stored["accepted_warnings"], "custody": weakest(stored["custody"])["statement"],
            "highest_grade": stored["highest_grade"]["holdout"], "readiness_sha256": stored["readiness_sha256"]}


def shown(db, run):
    """What a reader has to know beside a study whose holdout was opened: who decided, what was said before and which warnings they accepted. A study on later
    data also has what was accepted before that was used. None without an opening."""
    try:
        stored = opening(db, (run["output"] or {}).get("training_run_id") or run["id"])
        later = next((event["details"]["decision"] for event in db.entries(run["id"]) if event["kind"] == "holdout_opened" and "decision" in event["details"]), None)
        return {**_told(stored), **({"later_data": later} if later else {})} if stored else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"unreadable": "The record of the opening of this holdout cannot be read, so its result counts for nothing."}


# ---------------------------------------------------------------- later data

def confirmation(state, order_id, dataset_id):
    """Whether a dataset can confirm the frozen design of a work order. The question is free, the study with partition ``confirmation`` is not.

    Returns {"ready", "blockers", "warnings", "readiness_sha256", "training_run_id", "observations", "first", "last", "approved_at", "power", "next_action"}.
    """
    gate.record(order_id)
    db = Journal(state)
    try:
        found = _confirmation(state, db, order_id, dataset_id, datasets.registry(engine.ROOT), {})
        note = plans.no_interval(engine.completed(db, order_id, "order")["approved"].get("analysis_method"))
    finally:
        db.db.close()
    found.pop("rule")
    open_ = warning_codes(found["warnings"])
    if note:
        found.update(power=None, interval_note=note)
    return {"ready": not found["blockers"], **found, "next_action": "Repair every point first. Nothing was used." if found["blockers"] else
            "Run the study once with partition confirmation and this dataset." if not open_ else
            f"Show the person {_these(open_)}, each with its text. Never accept one for them. If they accept and want to use this data, run the study once with partition confirmation, this dataset, "
            "readiness_sha256, their name in person and accepted_warnings with the codes that they accepted."}


def require_confirmation(state, db, order_id, dataset_id, catalog, *, seen=None, readiness_sha256=None, person=None, accepted_warnings=None):
    """The same question before the data is used. Raises ``Refused`` with every reason, and nothing is used up.

    Without open warnings the data can be used as it is. Otherwise a person has to accept exactly these: ``accepted_warnings``, their name, and the
    ``readiness_sha256`` of the answer that they read. The returned ``decision`` is kept with the study. ``datasets.record_confirmation`` asks again inside
    the transaction that claims the data. ``seen`` keeps for it what was read from the file.
    """
    accepted, person = _codes_given(accepted_warnings), None if person is None and not gate.current() else _name(person)
    found, unused = _confirmation(state, db, order_id, dataset_id, catalog, {} if seen is None else seen), "This data was not used."
    if found["blockers"]:
        raise Refused(found["blockers"], unused)
    if readiness_sha256 not in (None, found["readiness_sha256"]):
        raise Refused([_blocker("readiness_stale", "Something changed since the person read the answer about this data: a warning, an attempt, the design or the data.", "Ask again and let the person decide about what it says now.")], unused)
    open_ = _not_accepted(found["warnings"], accepted, "this data stays unused")
    if found["warnings"] and (readiness_sha256 is None or person is None):
        raise Refused([_blocker("decision_missing", "This data has open warnings, and nobody has decided to use it.", "Ask whether the data can be used, show the person the answer, and give its readiness_sha256 and their name."),
                       *([open_] if open_ else [])], unused)
    if open_:
        raise Refused([open_], unused)
    decision = {"person": person, "identity": "host_supplied" if gate.identity() else authority.LOCAL, "accepted_warnings": accepted,
                "warnings": [{name: item[name] for name in ("code", "statement")} for item in found["warnings"]], "readiness_sha256": found["readiness_sha256"]}
    return {**found, "decision": decision if found["warnings"] else None}


def _confirmation_history(db, run, order, approved, known=None):
    """Reconcile current disclosures and live counts, under either claim. The register includes training exactly once."""
    plan = order["approved"].get("evidence_plan")
    if plan is None:
        return []
    try:
        earlier = _earlier_work(db, run)
        split = datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"])
        held = _observations(order, split["partitions"]["holdout"])
        context = _context(db, run, order, approved, plan, earlier, held, known or {"on_record": None}, [])
        context["register"]["tries"] = checks.including_log(context, context["register"]["tries"])
        issues = _training_review(run, order, context, earlier, {}, _other_reading(run, order),
                                  withheld=period_execution.requested(order, run["input"]["rows"]))
        return [*checks.blockers(issues), *context.get("missing_links", ())]
    except authority.Denied:
        raise
    except MALFORMED + (ValueError, sqlite3.Error):
        return [_blocker("history_incomplete", "The history behind this opening cannot be reconciled.",
                         "Recover the original reports and resolve conflicts before requesting later data.")]


def _confirmation(state, db, order_id, dataset_id, catalog, seen, *, metadata_only=False):
    """Everything about later data. ``readiness_sha256`` covers what a person reads in the answer, and is None before a training run is frozen."""
    order = engine.completed(db, order_id, "order")
    brief = order["approved"]
    found = {"blockers": [], "warnings": [], "readiness_sha256": None, "training_run_id": None, "rule": None, "observations": None, "first": None, "last": None, "approved_at": None, "power": None}
    try:
        frozen = datasets.frozen_orders(db, order_id)
        if not frozen:
            found["blockers"] = [_blocker("not_frozen", "No training run is frozen for this work order.", "Open the holdout of its training run first. A confirmation repeats exactly that frozen design.")]
            return found
        run = db.get(next(iter(frozen.values()))["training_run_id"])
        if run["parent"] != order_id:
            raise ValueError
        trained = _training_rows(run)
        rule = datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"])["rule"]
    except authority.Denied:
        raise
    except MALFORMED + (ValueError, sqlite3.Error):
        found["blockers"] = [_blocker("record_unreadable", DAMAGED, "Reconcile the training study, order and split before using later data.")]
        return found
    approved = _approved(db, order_id)
    found.update(training_run_id=run["id"], rule=rule, approved_at=approved["approved_at"])
    register = list(_register_stands(db))
    readable = not any(item["code"] == "register_unavailable" for item in register)
    known = {}
    stands = [*_about_method(order, trained), *_design_stands(state, db, run, brief, frozen, rule, dataset_id, readable, reviewed=known),
              *register, *_withdrawn(state, run, dataset_id, catalog), *_unused(db, order_id, dataset_id, catalog)]
    try:
        scope.check_observations(brief, run["output"]["input_provenance"]["observations"]["dataset_id"], catalog)
        scope.check_observations(brief, dataset_id, catalog, confirmation=True)
    except scope.ScopeError as problem:
        stands.append(_blocker(problem.code, str(problem), "Confirm with registered observations in the approved market."))
    # A second blocker must never suppress the first one or enable a read.
    # A completed confirmation adds its own unit to the live register. Its
    # use already bars a second request. Do not call it an undeclared trial
    # before training. Still retain any independent disclosure disputes.
    used = any(item["code"] == "confirmation_used" for item in stands)
    stands.extend(_confirmation_history(db, run, order, approved, None if used else known))
    # Eligibility is a prerequisite even for a comparison that only returns dates.
    if not metadata_only and not checks.blockers(stands):
        stands += _later_rows(state, db, run, order, approved, dataset_id, catalog, found, seen)
        if "file" in seen and not any(item["code"] == "not_in_good_standing" for item in stands):
            stands += _withdrawn_table(state, dataset_id, seen["file"][1])
    stands = _plain(stands)
    found.update(blockers=checks.blockers(stands), warnings=[item for item in stands if item["severity"] != checks.BLOCKER])
    found["readiness_sha256"] = digest(_plain({"order_id": order_id, "result_sha256": digest(run["output"]), "dataset": [dataset_id, (catalog.get(dataset_id) or {}).get("sha256")], **found}))
    return found


def _design_stands(state, db, run, brief, frozen, rule, dataset_id, register=True, *, reviewed=None):
    """Whether the frozen design can be confirmed at all. ``register`` says whether the register of looks can be read."""
    changed_training = any(receipt.get("training_output_sha256") != digest(run["output"]) for receipt in frozen.values())
    if changed_training:
        yield _blocker("training_changed", "The stored training result is not the one that was frozen, so nothing can rely on it.", "Restore the state folder from a backup.")
    elif outcomes.refused(db, run):
        changed_training = True
        yield _blocker("training_changed", "The evidence for the frozen training result cannot be verified.", "Recover the original training study and its approved design.")
    from . import revisions
    for held_id in (() if changed_training else _held(db, run)):
        change = revisions.support(state, held_id)
        if change and change["status"] == "suspended":
            yield _blocker("training_changed", change["reason"], change["next_step"])
            break
    # A changed training result no longer matches a saved comparison. It
    # does not establish that the independent calculation was missing.
    if not changed_training:
        yield from _about_design(db, run, (brief.get("evidence_plan") or {}).get("claim"))
    # What was tried decides whether any result of this design can count. Used now, the data would be lost for a better one.
    try:
        known = attempts.known(state, run["id"])
        if reviewed is not None:
            reviewed.update(known)
    except authority.Denied:
        raise
    except MALFORMED + (ValueError, OSError, sqlite3.Error):
        yield _blocker("history_incomplete", "The current register of attempts cannot be read.",
                       "Recover the register before requesting more data.")
        return
    every = known.get("gaps") or []
    missing = [gap for gap in every if register or gap["kind"] != "looks_not_checked"]  # ``_register_stands`` says that better.
    if not known["counted"] and (missing or not every):
        gaps = ", ".join(f"{gap['count']} {gap['kind'].replace('_', ' ')}" for gap in missing)
        yield _blocker("history_incomplete", f"The history of attempts has a gap that no protocol accepts, so no result could be counted: {gaps}." if gaps else known["statement"], "Close the gap, or lock a protocol that names it.", gaps=missing)
    for reason in attempts.not_judged(state, run["id"], dataset_id=dataset_id):
        yield _blocker("not_countable", reason, "Do that before you use new data.")
    if missed := _missed(db, run, brief):  # Under a locked protocol too: it says how attempts are judged, and never that a miss does not count.
        yield _blocker("holdout_missed", f"The holdout of this design did not meet its criteria (study {missed}), so later data alone cannot confirm it.",
                       "Keep the data. Approve a changed design with a locked protocol, and test that one on it.")
    # Training is checked separately above. Report the actual cause only once.
    unsound = next((name for name in _held(db, run) if (held := db.get(name))["status"] == "ok" and outcomes.refused(db, held, check_training=False)), None)
    try:
        if not by_these_rules(db, run) or (opened := opening(db, run["id"], for_release=True)) is None:
            unsound = None  # The next reason says more about it.
            yield _blocker("earlier_rules", "The design was approved or frozen before the evidence rules of 0.8.1, so nothing can confirm it.", "Approve the design again and train it under the present rules.")
        elif exposure.anchor_missing(opened):
            yield _missing_anchor()
        else:
            yield from checks.blockers(opened.get("findings", ()))
    except authority.Denied:
        raise
    except MALFORMED + (ValueError, sqlite3.Error) as problem:
        if not changed_training:
            yield _blocker(getattr(problem, "code", "record_unreadable"), DAMAGED,
                           "Reconcile the freeze and the opening before requesting later data.")
    if unsound:
        yield _blocker("history_incomplete", f"The holdout of this design (study {unsound}) cannot be verified as independent evidence.",
                       "Read it with jarvis_recall. Check the source records and any overlap with another history before using later data.", study=unsound)
    if (brief.get("evidence_plan") or {}).get("claim") != CONFIRM:
        yield _blocker("claim_is_no_confirmation", "The approved plan does not claim to confirm anything, so its result cannot be confirmed.", "Approve a plan with claim confirm before you use new data for it.")
    if not brief.get("validation_criteria"):
        yield _blocker("no_criteria", "The approved brief has no structured validation criteria for confirmation.", "Approve a brief with criteria before you use new data for it.")
    able = scope.capabilities((brief.get("analysis_method") or {}).get("module"))
    if "confirmed" not in able["grades"]:
        yield _blocker("method_cannot_confirm", able["why"], "Use a method that can reach a confirmed result.")
    if len(frozen) != 1:
        yield _blocker("one_dataset_only", "The frozen study also used P&L inputs, and a confirmation takes one dataset with observations.", "Approve a design that needs observations only.")
    if rule["kind"] != "chronological":
        yield _blocker("not_chronological", "The training data was not split by time, so no data comes after it.", "Use a design with a chronological split.")


def _missed(db, run, brief):
    """The study on the holdout that did not meet the criteria, or None."""
    from . import validation
    for name in _held(db, run):
        saved = db.get(name)
        output, criteria = saved["output"], brief.get("validation_criteria")
        if not criteria or not isinstance(output, dict) or output.get("mean_excess_change") is None:
            continue
        try:
            met = validation.study_meets(brief, saved)
        except (KeyError, TypeError, AttributeError, ArithmeticError, ValueError) as problem:
            raise coded("evidence_incomplete", f"The result of the holdout run {name} cannot be read, so nobody can tell whether it met the criteria.") from problem
        if not met and not outcomes.refused(db, saved):  # One that was changed is no miss either. ``_design_stands`` names it.
            return name
    return None


def against_design(db, run):
    """What was found against a result since: a second calculation that disagrees, or an objection that is open or that a person accepted."""
    return checks.blockers(_about_design(db, run, None))


def _about_design(db, run, claim):
    yield from _about_calculation(blind.status(db, run["id"]), claim)
    yield from _about_objections(objections.status(db, run["id"]))


def _withdrawn(state, run, dataset_id, catalog):
    entry = catalog.get(dataset_id) or {}
    noted = standing.notes(state, run["id"]) or standing.catalog(state, [{"dataset_id": dataset_id, "sha256": entry.get("sha256")}])[0]
    if "standing" in noted:
        yield _blocker("not_in_good_standing", noted["standing"]["note"], "Use another design or other data, or let a person who did not cause it lift the entry.")


def _withdrawn_table(state, dataset_id, rows):
    """The same for data that was never split, whose table is that of withdrawn data in another form."""
    with standing.Standing(state) as held:
        if held and (items := held.data([dataset_id], rows=rows)):
            yield _blocker("not_in_good_standing", held.note(items)["note"], "Use other data, or let a person who did not cause it lift the entry.")


def _register_stands(db):
    try:
        shared, incomplete = exposure.confirmation_register(db)
        if incomplete:
            yield _blocker("holdout_used", exposure.NOTES["incomplete_shared"],
                           "Reconcile the original shared register before asking about later data.")
        if not shared:
            yield _blocker("register_not_shared", "No shared register of looks is set. The result could not be confirmed, and the data would be used up.",
                           "Set JARVIS_EXPOSURE_FILE to one file outside every records folder, then try again.")
    except exposure.Unavailable as problem:
        code = "register_not_shared" if str(problem).startswith("No shared register of looks is set") else "register_unavailable"
        yield _blocker(code, str(problem), "Ask again after that.")


def _unused(db, order_id, dataset_id, catalog):
    entry = catalog.get(dataset_id)
    if entry is None or entry["kind"] != "observations":
        yield _blocker("dataset_unknown", f"No dataset with observations is registered as {dataset_id}.", "Register the later data first.")
        return
    if entry["evidence"] != "operator_registered":
        yield _blocker("dataset_synthetic", f"{dataset_id} is registered as synthetic, and made-up data confirms nothing.", "Register observations from a market.")
    if "custody" in entry:
        yield _blocker("dataset_in_custody", "A dataset in custody has a training part and a holdout of its own, so it is no later data for this design.", "Register the later rows as a file of their own.")
    used = db.db.execute("SELECT e.at FROM events e JOIN runs r ON r.id=e.run_id WHERE r.parent=? AND e.kind='holdout_opened' AND json_extract(e.details,'$.partition')='confirmation'", (order_id,)).fetchone()
    if used:
        yield _blocker("confirmation_used", f"This frozen design had its confirmation on {used[0][:10]}. A second one would be a choice between two results.", "Approve the design again if later data is to be tested. The first result stays on record.")
    elif holder := datasets.confirmation_holder(db, order_id):
        yield _blocker("confirmation_running", datasets.in_use(holder[0]), "Wait for its result.", study=holder[0])
    if (record := datasets.split_record(db, dataset_id)) and record.get("confirms") != order_id:
        yield _blocker("dataset_used", f"{dataset_id} already has a split or confirms another design, so it is no new data.", "Register data that nobody has used." if
                       datasets.touched(db, [dataset_id, *exposure.aliases(db, dataset_id)]) else
                       f"No study used it yet. Register the same file under a new ID with replaces {dataset_id}, and do not split that one.")
        return
    if fingerprint := entry.get("sha256"):
        # A replacement can be byte-identical to a previously used snapshot.
        # The split record proves that fact without reading a row or naming
        # another study. A split alone is not use.
        others = [row[0] for row in db.db.execute(
            "SELECT dataset_id FROM dataset_splits WHERE CASE WHEN json_valid(record) "
            "THEN json_extract(record, '$.source.sha256')=? ELSE 0 END", (fingerprint,))]
        # An interrupted confirmation can leave a split that never released
        # rows. It does not by itself exhaust the design or prove a look.
        if (_studies_using(db, [dataset_id, *others], fingerprint)
                or datasets.touched(db, [name for name in others if name != dataset_id]) or (used and dataset_id in others)):
            yield _blocker("holdout_used", "A study already used this registered snapshot.",
                           "Use observations no study has examined.", overlap="same_snapshot", rows_checked=False)
            return
    if used:
        # As in _new_events this code covers unverified freshness. A second
        # request must not spend the new file just to establish an overlap.
        yield _blocker("holdout_used", "Freshness is unassessed. The proposed file was not read. No overlap or use of it is inferred.",
                       "Resolve the design's prior confirmation before any comparison.", overlap="unassessed", rows_checked=False)


def _later_rows(state, db, run, order, approved, dataset_id, catalog, found, seen):
    """What the rows themselves show. Only dates, names and counts leave this function. ``seen`` keeps what follows from the file and the order alone, for a
    second look inside the transaction. The file is pinned by its hash."""
    from . import validation
    brief, column, plan = order["approved"], found["rule"]["date_column"], order["approved"].get("evidence_plan")
    gate.rows(dataset_id)
    try:
        if "file" not in seen:
            columns, rows = datasets._snapshot(catalog, dataset_id)
            seen["file"] = columns, rows, [grades.moment(value) for value in validation.dates_of(rows, brief, column)] if rows else []
        columns, rows, dates = seen["file"]
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        return [_blocker("dataset_unavailable", f"The file of {dataset_id} is missing, changed or no readable table.", "Put the registered file back.")]
    needed = [*(brief["analysis_method"].get("required_inputs") or ()), column]
    if missing := sorted({name for name in needed if name not in columns}):
        return [_blocker("columns_missing", f"The file lacks columns that the frozen method reads: {', '.join(missing)}.", "Give the later data the same columns as the training data.")]
    if not rows or None in dates or any(grades.moment(row[column]) is None or grades.moment(row[column])[1] for row in rows):
        return [_blocker("dates_unreadable", "The file has no rows, or a date that cannot be read.", "Write 2025-01-31, or a full time with its UTC offset. The split column is a plain date.")]
    limit, trained = grades.moment(found["approved_at"]), run["input"]["rows"]
    end, days = date.fromisoformat(found["rule"]["training_through"]), sorted({row[column] for row in rows})
    if "stops" not in seen:
        count, stops = _stops(order, rows, trained, "confirmation", found["rule"], "this data")
        seen["stops"] = count, _with_order(stops, order, rows), exposure._keys({"observations": (rows, column)}, order)
    count, stops, keys = seen["stops"]
    found.update(observations=_observations(order, {"row_count": len(rows), "session_count": len(days)}) if count is None else count, first=min(one[0] for one in dates).isoformat(), last=max(one[0] for one in dates).isoformat())
    return [*_dates_stand(dates, limit, end), *_not_over(dates), *stops, *_enough(state, db, run, order, plan, brief, found), *_new_events(db, dataset_id, keys)]


def _dates_stand(dates, limit, end):
    if early := sum(not grades.later(one, limit) or one[0] <= end for one in dates):
        yield _blocker("dates_before_approval", f"{early} of {len(dates)} dates are not shown to lie after the approval of the design on {limit[0]} and after the training data, which ends on {end}. "
                       "The same day counts as later only with a time that shows it.", "Leave out every observation that was decided or began before. Wait until there are enough later ones.", dates=early)


def _not_over(dates):
    """A time counts by its moment, and a plain date is over when its day is over in UTC."""
    present = grades.moment(now())
    today = present[0]
    if ahead := sum(one[0] >= today or grades.later(one, present) for one in dates):
        yield _blocker("dates_not_over", f"{ahead} of {len(dates)} dates lie on or after today, {today} in UTC, so these observations are not complete.", "Try again when the last one is over.", dates=ahead)


def _order_stands(order, rows):
    try:
        for item in checks._future_data(order, rows, {}, {}):  # It compares dates and reads no other value.
            if item["severity"] == checks.BLOCKER:
                yield _blocker(item["code"], item["statement"], "Correct the dates if they are wrong, and register the file under a new ID.", **item["evidence"])
    except (ValueError, KeyError) as problem:
        yield _blocker("dates_unreadable", f"The order of the times in this file cannot be shown. {problem}", "Correct the file and register it under a new ID.")


def _with_order(stops, order, rows):
    """What stops the calculation, and the times that are out of order. A calculation that stops has named its reason, which the times would repeat."""
    return stops if checks.blockers(stops) else [*stops, *({**item, "statement": f"In the rows that were not used yet: {item['statement']}"} for item in _order_stands(order, rows))]


def _enough(state, db, run, order, plan, brief, found):
    count, least = found["observations"], (brief.get("validation_criteria") or {}).get("min_sample_size")
    if least and count < least:
        yield _blocker("sample_below_criteria", f"The criteria ask for at least {least} observations, and this data has at most {count}.", "Wait for more observations.", least=least, observations=count)
    rows = (run.get("input") or {}).get("rows")
    if plan and not plans.no_interval(checks.analysis_method(order)) and not period_execution.requested(order, rows) and not _unsupported_pnl(run, order):
        # This data is a second chance for the claim, after the holdout, so it is one more attempt.
        tries = attempts.known(state, run["id"]).get("tries")
        found["power"] = _power(run, order, plan, _independent(db, run, order, plan, count), (tries or power.planned_tries(plan)) + 1, 2)
        if found["power"]["verdict"] != "likely":
            other = _other_reading(run, order) if power.too_little(found["power"]) else None
            held = other and _power({**run, "output": other[1]}, other[0], plan, found["power"]["observations"], found["power"]["tries"], 2)
            blocks = power.too_little(held or found["power"])
            yield (_blocker if blocks else _warning)("too_little_data", found["power"]["statement"] + (f" {_as_sold(other[2])}" if held and not blocks else ""), "Wait for more observations. This data can be used once only.", observations=count)


def _new_events(db, dataset_id, keys):
    try:
        looked = exposure.check(db, dataset_id, "confirmation", None, keys=keys)
    except exposure.Unavailable:
        return  # ``_register_stands`` says why, or the study refuses when it opens the register.
    if looked["holdout_freshness"] != "fresh":
        yield _blocker("holdout_used", f"These observations are not shown to be new. {looked['note']}", "Take observations that no study has used.")

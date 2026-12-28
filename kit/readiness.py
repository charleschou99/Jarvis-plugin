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

from . import answer, approval, attempts, authority, blind, checks, custody, datasets, engine, exposure, gate, grades, monitoring, objections, outcomes, panels, power, scope, standing, study
from .store import MALFORMED, Journal, clean, coded, described, digest, now, told

EARLIER, OPENING, REFUSED, CONFIRM = "earlier_work", "holdout_opening", "opening_refused", "confirm"
NEW_DATA = ("already_opened", "holdout_used", "earlier_look", "future_data")
ENTRY = ("at", "what", "rows_through", "result_seen", "design")
MOST_ENTRIES, MOST_TEXTS, LONGEST = 2000, 200, 20_000
LOG_FIX = ("Ask the person once what was tried or looked at before this brief. Attach the log of it, or let them state that there is nothing to add "
           "(nothing_to_add with their name).")


DAMAGED = "The record of the opening of this holdout is damaged, so nothing shows what stood against it. Restore the state folder from a backup."


class Refused(ValueError):
    """The holdout stays shut. ``findings`` lists every reason, each with its repair."""

    def __init__(self, findings, opening="The holdout is still sealed.", next_action=None):
        self.findings, self.next_action = findings, next_action
        super().__init__(" ".join([opening, *(f"({number}) {item['statement']} {item['fix']}" for number, item in enumerate(findings, 1))]))


def _blocker(code, statement, fix, **evidence):
    return checks._finding(code, checks.BLOCKER, statement, fix, **evidence)


def _warning(code, statement, fix, **evidence):
    return checks._finding(code, checks.WARNING, statement, fix, **evidence)


def _name(person):
    """The person who decides: the one the host names under a policy, otherwise the stated one."""
    person = gate.person(person)
    if not isinstance(person, str) or not 1 <= len(person.strip()) <= 100 or not person.isprintable():
        raise coded("person_missing", "Give the name of the person who decides, 1 to 100 characters.")
    return person.strip()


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

def _checked_entries(entries):
    checks._log({"log": entries})
    if len(entries) > MOST_ENTRIES:
        raise coded("log_invalid", f"The log has more than {MOST_ENTRIES} entries. Attach the steps that showed data or a result, and say how many others there were.")
    for number, entry in enumerate(entries, 1):
        if extra := sorted(str(name) for name in set(entry) - set(ENTRY)):
            raise coded("log_invalid", f"Entry {number} of the log has fields that nobody reads: {', '.join(extra)}. Use only {', '.join(ENTRY)}.")
        if not entry["what"].strip() or len(entry["what"]) > LONGEST or not isinstance(entry.get("design"), (str, type(None))):
            raise coded("log_invalid", f"Entry {number} of the log needs a text in what, and design is a text or null.")
        for name in ("at", "rows_through"):
            if entry.get(name) is not None:
                checks._day(entry[name])
    return [{name: entry.get(name) for name in ENTRY} for entry in entries]


def attach_log(state, training_run_id, entries=None, *, texts=None, cost_basis=None, nothing_to_add=False, person=None):
    """Record what was done before the brief, for the checks and for the person who opens the holdout.

    ``entries`` [{"at", "what", "rows_through", "result_seen", "design"}], ``texts`` what the person was told, ``cost_basis`` where the costs
    come from. ``nothing_to_add`` is a person's statement that there was nothing, or nothing else, and needs their name. Entries only add
    up: a later log can complete an entry (same ``at`` and ``what``) and never remove one. The last texts and cost basis count.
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


def _earlier_work(db, run):
    """Everything attached for this idea, also to its earlier runs: training again must not lose what was said. Only a statement about this very
    run counts as the answer to the question."""
    idea = ((run["input"] or {}).get("profile_snapshot") or {}).get("profile_id")
    # A record whose input cannot be read may be of this idea, so what was said there counts.
    rows = db.db.execute("SELECT e.run_id, e.at, e.details FROM events e JOIN runs r ON r.id=e.run_id WHERE e.kind=? AND (e.run_id=? OR "
                         "CASE WHEN json_valid(r.input) THEN json_extract(r.input,'$.profile_snapshot.profile_id')=? ELSE 1 END) ORDER BY e.seq", (EARLIER, run["id"], idea)).fetchall()
    try:
        told = [(row["run_id"], row["at"], {"log": None, **json.loads(row["details"])}) for row in rows]
        return _merged(run["id"], told)
    except MALFORMED:
        raise coded("record_unreadable", "What was attached about earlier work cannot be read. Restore the state folder from a backup.") from None


def _looks_elsewhere(db, run, plan, earlier):
    """Looks that were stated for other studies of the same data, or of a file with later rows of it, as entries of a log. The fixed checks compare their
    dates. A new idea or a new plan does not undo a look. Stated here as well, with the same words, it counts as it is stated here."""
    name = run["output"]["input_provenance"]["observations"]["dataset_id"]
    try:
        same = [name, *exposure.related(db, name, run["input"]["rows"], ((datasets.split_record(db, name) or {}).get("rule") or {}).get("date_column"))]
    except MALFORMED:
        raise coded("record_unreadable", "The record of which datasets share rows cannot be read. Restore the state folder from a backup.") from None
    others = db.db.execute(f"SELECT id, parent FROM runs WHERE action='study' AND status='ok' AND id<>? AND CASE WHEN json_valid(output) THEN "
                           f"json_extract(output,'$.input_provenance.observations.dataset_id') IN ({','.join('?' * len(same))}) END ORDER BY rowid", (run["id"], *same)).fetchall()
    said, found = {entry["what"] for entry in earlier["log"]} | {look["what"] for look in (plan or {}).get("earlier_looks", ())}, {}
    for other, parent in others:
        try:
            entries = [entry for (text,) in db.db.execute("SELECT details FROM events WHERE run_id=? AND kind=?", (other, EARLIER)).fetchall() for entry in json.loads(text)["log"]]
            looks = ((db.get(parent)["output"] or {}).get("approved") or {}).get("evidence_plan") or {}
            for what, through in [*((entry["what"], entry["rows_through"]) for entry in entries), *((look["what"], look["through"]) for look in looks.get("earlier_looks", ()))]:
                if what not in said and through is not None:
                    # Under a policy the words of another study are not for everybody who may ask about this one.
                    words = gate.limited(f"{what} (stated for study {other})", "A look that another study of this data states")
                    found.setdefault((what, through), {"at": None, "what": words, "rows_through": through, "result_seen": False, "design": None})
        except MALFORMED:
            raise coded("record_unreadable", f"What study {other} of the same data states about earlier work cannot be read. Restore the state folder from a backup.") from None
    return list(found.values())


def _merged(run_id, told):
    log, changed, texts, basis = {}, [], [], []
    for _, _, item in told:
        own = {}
        for entry in item["log"]:
            own.setdefault((entry["at"], entry["what"]), []).append(entry)
        for key, entries in own.items():
            before = log.get(key, [])
            changed += [{"before": old, "now": new} for old, new in zip(before, entries) if old != new]
            log[key] = [*entries, *before[len(entries):]]
        texts += [item["texts"]] if item["texts"] is not None else []
        basis += [item["cost_basis"]] if item["cost_basis"] is not None else []
    mine = [(at, item) for name, at, item in told if name == run_id]
    entries = [entry for group in log.values() for entry in group]
    empty = [(at, item["person"]) for at, item in mine if item["nothing_to_add"]]
    words = []
    if entries:
        words.append(f"A log of {len(entries)} step{'s' * (len(entries) != 1)} was attached, {sum(entry['result_seen'] for entry in entries)} of them with a result.")
    if empty:
        words.append(f"{empty[-1][1]} stated on {empty[-1][0][:10]} that there is nothing {'else ' if entries else ''}to add about earlier work.")
    # Texts or a cost basis alone do not answer what was tried before.
    return {"stated": any(item["nothing_to_add"] or item["log"] for _, item in mine), "nothing_to_add": bool(empty), "log": entries, "texts": texts[-1] if texts else None, "cost_basis": basis[-1] if basis else None,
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
                       "Read the earlier version too. The last one was checked.", earlier_texts=earlier["earlier_texts"][-3:], earlier_cost_basis=earlier["earlier_basis"][-3:])


# ---------------------------------------------------------------- what stands against opening

def _about_calculation(found, claim):
    """The independent second calculation. A claim to confirm needs one that agrees."""
    agreed = found and any(item["outcome"] == "agreed" for item in found["comparisons"])
    if found and found["state"] in ("disagreed", "reject_primary"):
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
OF_A_SEARCH = ("This result was picked from a search or stands against other evidence, and no limits were locked before. For limits, lock a protocol in a new profile revision, approve it and use a holdout "
               "nobody has seen.")


def _about_attempts(known, reasons, claim):
    if known["on_record"] is None:
        yield _blocker("attempts_unknown", known["statement"], "Nothing can be opened while the number of attempts cannot be known. Ask the person who may see all records of this idea.")
    elif not known["counted"] and (damaged := [gap for gap in known["gaps"] if gap["kind"] == "unreadable_entries"]):
        yield _blocker("attempts_unknown", "An attempt of this idea cannot be read, so what it tried and showed is unknown.",
                       "Restore the state folder from a backup. A locked protocol can accept a named number of such entries.", gaps=damaged)
    elif not known["counted"] and claim == CONFIRM:
        yield _warning("history_incomplete", known["statement"], "The result cannot be validated while the history has a gap. A locked protocol can accept a named one.", gaps=known["gaps"])
    for reason in reasons if claim == CONFIRM else ():
        yield _warning("not_countable", OF_A_SEARCH if len(reason) > 300 else reason, "The holdout can be opened, and its result cannot be recorded as validated.", said=reason)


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
        count = study.analyze(order, masked, partition=role, input_provenance={"observations": {"training_through": rule.get("training_through")}})["n"]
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
    if claim != CONFIRM:
        return
    try:
        mean = checks.net_mean(order, run["output"])
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return  # The fixed checks say what cannot be read.
    if mean < 0:
        yield _blocker("training_against_claim", f"The training result is {checks._show(mean)}, so it speaks against the claim: the plan expects an effect above 0.",
                       "Keep the holdout. Approve a design with another hypothesis, or a plan that claims only to estimate.", mean=mean)


# Blockers that a cheaper reading of the days between two periods can remove.
REST_ON_COSTS = ("training_against_claim", "one_bet", "too_little_data")
STATE_BETWEEN = "Ask whether the book is sold or held on those days, and state it in the next design: between_periods sold or held."


def _other_reading(run, order):
    """``checks.if_held`` for a training run, or None. What cannot be read is said by the fixed checks."""
    try:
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
        yield _warning("no_criteria", "The approved brief has no validation criteria, so its result cannot be confirmed.", "Add them in a new revision and approve it, or go on for a historical result.")
    least = (brief.get("validation_criteria") or {}).get("min_sample_size")
    if least and holdout is not None and holdout < least:
        yield _warning("sample_below_criteria", f"The criteria ask for at least {least} observations, and the holdout has at most {holdout}. It cannot meet them.", "Take more data before you open it.",
                       least=least, holdout=holdout)


ABOUT_ROWS = ("future_data", "future_data_suspected", "costs_wrong", "not_identified")


def faults(db, run):
    """What the fixed checks find in the rows that a holdout or a confirmation has used. They saw only the training rows before it was opened."""
    training, order = db.get(run["output"]["training_run_id"]), db.get(run["parent"])["output"]
    earlier, method = _earlier_work(db, training), order["approved"].get("analysis_method") or {}
    context = {"plan": order["approved"].get("evidence_plan"), "partition": {}, "log": [], "texts": [], "cost_basis": earlier["cost_basis"], "register": {"attempts": 1},
               "capabilities": scope.capabilities(method.get("module")), "designs": None}
    return [item for item in checks.blockers(checks.run(order, run["input"]["rows"], run["output"], context=context))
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


def _fixed_checks(run, order, context, seen):
    """The fixed checks, calculated once for the same rows and context. ``seen`` keeps the answer for the second look inside the transaction."""
    key = digest([run["id"], _plain(context)])
    if key not in seen:
        seen[key] = _plain(checks.run(order, run["input"]["rows"], run["output"], context=context))
    return seen[key]


def _context(db, run, order, approved, plan, earlier, holdout, known, kept):
    """Every key that kit/checks.py reads."""
    brief, record = order["approved"], datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"]) or {}
    # A log may name the design by any digest that Jarvis showed for it. They mean the same one.
    same = {approved["brief_sha256"], approved.get("design_sha256")}
    if "carried" in approved:
        same.add(db.get(approved["carried"]["approval_id"])["output"]["brief_sha256"])
    log = [{**entry, "design": approved["brief_sha256"]} if entry["design"] in same and entry["design"] is not None else entry for entry in earlier["log"]]
    return {"plan": plan, "partition": {"role": "training", "training_through": (record.get("rule") or {}).get("training_through"), "holdout_observations": holdout},
            "log": [*log, *_looks_elsewhere(db, run, plan, earlier)], "texts": earlier["texts"] or [], "cost_basis": earlier["cost_basis"], "register": {"attempts": known["on_record"] or 1, "tries": known.get("tries")},
            "capabilities": scope.capabilities((brief.get("analysis_method") or {}).get("module")), "custody": weakest(kept),
            "designs": {"approved": approved["brief_sha256"], "run": digest(brief), "approved_at": approved["approved_at"]}}


_charged = answer.charged


def _result(run, order):
    """The training result as the person has to see it: after what it costs, if a cost was deducted, with its range."""
    output = run["output"]
    found = {"observations": output.get("n"), "unit": output.get("unit") or order.get("unit"), "mean": None, "interval_95": None, "costs": None}
    try:
        found["costs"] = _charged(order, output)
        spread = checks._spread(order, run["input"]["rows"], output)
        half = float(panels.critical(spread["n"] - 1)) * spread["sd"] / math.sqrt(spread["n"])
        found.update(mean=checks._show(spread["mean"]), interval_95=[checks._show(spread["mean"] - half), checks._show(spread["mean"] + half)])
        if output.get("interval_95"):  # The method knows how its periods depend on each other.
            found["interval_95"] = [checks._show(float(value)) for value in output["interval_95"]]
    except (ValueError, KeyError, TypeError, ArithmeticError):
        pass  # One observation has no range. The fixed checks say so.
    return found


def _reach(brief, plan, approved, cutoff, able, findings, known, assessed):
    """The highest grade that this holdout can give, and the highest that later data can give. Attempts take no grade away. They raise the mark, which is said."""
    codes = {item["code"] for item in findings}
    most = able["grades"]
    open_ = plan is not None and plan["claim"] == CONFIRM and brief.get("validation_criteria") and "specification" in brief and known["counted"] and not codes & {"register_not_shared", "not_countable"}
    later = "confirmed" if open_ and "confirmed" in most else "historical_holdout" if "historical_holdout" in most else "exploratory"
    day = grades.moment(approved["approved_at"])[0].isoformat()
    after = cutoff is not None and cutoff >= day
    here = "exploratory" if codes & {"holdout_used", "dates_unreadable", "dates_not_over"} else later if after or later != "confirmed" else "historical_holdout"
    if here == "exploratory":
        words = "The most this holdout can give is exploratory: an idea and no evidence."
    elif here == "confirmed":
        words = "The training data ends after the approval, so this holdout can confirm the claim if it meets the criteria."
    else:
        words = "The most this holdout can give is historical_holdout: a fresh historical test, and no confirmation."
        words += (f" Its dates begin before the end of the day of the approval, {day}. Observations from after the approval, given once as partition confirmation, can confirm the claim."
                  if later == "confirmed" else "")
    if here != "exploratory" and assessed and assessed["verdict"] == "unlikely" and not power.too_little(assessed):
        words += f" It is judged with all {assessed['tries']} attempts, and a clear answer is then unlikely."
    return {"holdout": here, "later_data": later, "statement": words}


def _kept(catalog, provenance):
    def one(name):
        return custody.status(catalog[name]) if name in catalog else {"enforced": False, "stage": "unknown", "statement": f"{custody.OPEN}{name} is not registered."}
    return {item["dataset_id"]: one(item["dataset_id"]) for item in provenance.values()}


def _collect(state, db, run, order, verified, catalog, seen):
    """Everything about opening this holdout, from the open journal. ``verified`` is the digest of the evidence that was checked before."""
    approved, brief, provenance = _approved(db, run["parent"]), order["approved"], run["output"]["input_provenance"]
    plan, claim = brief.get("evidence_plan"), (brief.get("evidence_plan") or {}).get("claim")
    names = [item["dataset_id"] for item in provenance.values()]
    record = datasets.split_record(db, provenance["observations"]["dataset_id"]) or {}
    holdout = _observations(order, record["partitions"]["holdout"]) if (record.get("partitions") or {}).get("holdout") else None
    known, reasons = attempts.known(state, run["id"]), attempts.not_judged(state, run["id"])
    earlier, calculation, review = _earlier_work(db, run), blind.status(db, run["id"]), objections.status(db, run["id"])
    about_data = list(_about_data(db, run, order, catalog, provenance, seen, claim))
    holdout = seen.pop("observations", None) or holdout
    kept = _kept(catalog, provenance)
    context = _context(db, run, order, approved, plan, earlier, holdout, known, kept)
    found = [] if engine.evidence(db, run)[1] == verified else [
        _blocker("evidence_not_verified", "The stored result does not verify, so nothing can rely on it.", "Run the training study again. If that fails too, restore the state folder from a backup.")]
    found += [*_about_present_design(state, db, approved, brief), *_about_plan(brief, claim, holdout), *_about_direction(run, order, claim), *_about_earlier_work(earlier), *_fixed_checks(run, order, context, seen), *_about_calculation(calculation, claim), *_about_tolerance(brief, run["output"]), *_about_objections(review),
              *_about_attempts(known, reasons, claim), *_about_register(db, names, claim)]
    other = _other_reading(run, order)
    found = _both_readings(run, claim, context, found, other, seen)
    late = any(item["code"] == "future_data" for item in found)  # One new file repairs both parts, so it is said once.
    found += [item for item in about_data if not (late and item["code"] == "future_data")]
    if any(one["stage"] == "unknown" for one in kept.values()):
        found.append(_blocker("custody_unknown", weakest(kept)["statement"], "Put the custody receipt back, then check the study again."))
    found = _plain(sorted(found, key=lambda item: item["severity"] != checks.BLOCKER))
    # Never more observations than the plan or the holdout has.
    assessed = plan and _power(run, order, plan, plan["expected_observations"] if holdout is None else min(holdout, plan["expected_observations"]), known.get("tries"))
    covered = {"approval": {name: approved[name] for name in ("approval_id", "brief_sha256", "design_sha256", "approved_at", "reviewer", "evidence_rules") if name in approved},
               "training_run": run["id"], "result_sha256": digest(run["output"]), "findings": found, "earlier_work": earlier, "attempts": known,
               "objections": review, "independent_calculation": calculation, "custody": kept,
               "datasets": {name: (catalog.get(name) or {}).get("sha256") for name in names}}
    return {"training_run_id": run["id"], "order_id": run["parent"], "study_type": checks.study_type(order), "claim": claim, "question": brief.get("question"), "hypothesis": brief.get("hypothesis"),
            "approved_at": approved["approved_at"], "approved_by": approved["reviewer"], "brief_sha256": approved["brief_sha256"], "design_sha256": approval.design_sha256(brief),
            "result": _result(run, order), "criteria": brief.get("validation_criteria"), "holdout_observations": holdout, "power": assessed, "attempts": {name: known[name] for name in ("attempts", "on_record", "counted", "statement")},
            "earlier_work": earlier["statement"], "independent_calculation": calculation and calculation["state"], "objections": review and review["state"], "review": review and review["message"], "between_periods": _between(order, other),
            "blockers": checks.blockers(found), "warnings": [item for item in found if item["severity"] != checks.BLOCKER], "custody": kept,
            "highest_grade": _reach(brief, plan, approved, (record.get("rule") or {}).get("training_through"), context["capabilities"], found, known, assessed),
            "readiness_sha256": digest(_plain(covered))}


def _power(run, order, plan, count, tries, outside=1):
    """The chance of a clear answer from ``count`` observations after ``tries`` attempts, with the variability of the training part. ``outside`` of them are tests on
    data outside the training part."""
    try:
        training = checks._spread(order, run["input"]["rows"], run["output"])
    except (ValueError, KeyError, TypeError, ArithmeticError):
        training = None  # One observation has no spread. The size of the holdout and the criterion are known all the same.
    return power.assess(plan, training=training, holdout_n=max(1, count), tries=tries, above=checks.criterion(order), outside=outside)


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


def check(state, training_run_id):
    """Whether the holdout of a training run may be opened, and everything a person has to know before they decide.

    Returns {"ready", "stage", "blockers", "warnings", "power", "custody", "highest_grade", "readiness_sha256", "next_action", "screen", ...}. ``stage``
    is blocked, ready, open or earlier_rules. ``screen`` is one page of text for the person. Raises ValueError for anything but a training study.
    """
    gate.record(training_run_id)
    db = Journal.reader(state)
    try:
        run, order = _training(db, training_run_id)
        gate.rows(*(item["dataset_id"] for item in run["output"]["input_provenance"].values()))
        standing.require(state, training_run_id)
        if stored := opening(db, training_run_id):
            return _opened(db, run, stored)
        catalog = datasets.registry(engine.ROOT)
        found = _collect(state, db, run, order, _verified(state, training_run_id), catalog, {})
        if by_these_rules(db, run):
            stage = "blocked" if found["blockers"] else "ready"
        else:
            held = _held(db, run) if _frozen(db, run) else None
            stage, found = "earlier_rules", {**_as_before(found), "holdout_runs": held, "next_action": None if held is None else _after_opening(db, held)}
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
    """The studies that were given a holdout or later data for this work order."""
    return [row[0] for row in db.db.execute("SELECT r.id FROM runs r JOIN events e ON e.run_id=r.id WHERE r.parent=? AND e.kind='holdout_opened' ORDER BY r.rowid", (run["parent"],))]


def _after_opening(db, held):
    if not held:
        return "The holdout is open. Run the study once with partition holdout."
    runs = [db.get(name) for name in held]
    if any(run["status"] in ("ok", "running") for run in runs):
        return "The holdout was used. Read its result, then record a conclusion."
    said = runs[-1]["output"].get("error") if isinstance(runs[-1]["output"], dict) else None
    return (f"The holdout was used, and its study stopped without a result. {_flat(said, 400)}".rstrip() + " The data was given out, so it does not count as new again. "
            "Correct the cause, then test the design on data from after its approval, or on a holdout that nobody has used.")


def _opened(db, run, stored):
    held = _held(db, run)
    said = {name: stored[name] for name in ("claim", "approved_at", "design_sha256", "power", "attempts", "custody", "highest_grade", "readiness_sha256") if name in stored}
    return {"ready": False, "stage": "open", "training_run_id": run["id"], "order_id": run["parent"], **said, "blockers": [], "warnings": stored["findings"], "opening": _told(stored),
            "holdout_runs": held, "next_action": _after_opening(db, held), "screen": f"The holdout was opened on {stored['at'][:10]} by {stored['person']}" + (f", who accepted {_these(stored['accepted_warnings'])}" if stored["accepted_warnings"] else "") + f". {stored['highest_grade']['statement']}"}


def _next(found):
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
    lines = [f"**Claim** · {found['claim'] or 'not stated'}: {_flat(found['hypothesis'] or found['question'])}",
             f"**Approved** · {found['approved_at'][:10]} by {_flat(found['approved_by'], 100)}, design {found['design_sha256'][:12]}",
             f"**Training result** · {result['mean'] or 'no mean'} {result['unit'] or ''}{spread}, {result['observations']} observations" + (f", {result['costs']}" if result["costs"] else ""),
             *([f"**Between two periods** · {found['between_periods']}"] if found.get("between_periods") else []),
             f"**Chance of a clear answer** · {found['power']['statement'] if found['power'] else 'not known, because the brief has no evidence plan'}",
             f"**Counts as shown if** · {_mark(found)}",
             f"**Tried before** · {_flat(found['attempts']['statement'], 400)} {found['earlier_work']}",
             f"**Highest grade** · {reach['statement']}",
             f"**Who could have read the holdout** · {weakest(found['custody'])['statement']} {NOT_DONE}"]
    lines.append("**Challenged** · " + ("A fresh reviewer looked for faults. " + found["review"] if found["review"] else "Nobody looked for faults in this study yet. A review is not required. If you want one, ask for it before you open the holdout."))
    for title, items in (("Keeps the holdout shut", found["blockers"]), ("Warnings", found["warnings"])):
        lines += [f"**{title}** · {'' if items else 'none'}", *(f"- `{item['code']}` {_flat(item['statement'], 600)} {_flat(item['fix'], 600)}" for item in items)]
    if found["stage"] == "ready":
        open_ = warning_codes(found["warnings"])
        lines.append("**What you decide** · " + (f"Whether you accept {_these(open_)}. The holdout stays shut unless you accept {'it' if len(open_) == 1 else 'every one'}. And whether" if open_ else "Whether")
                     + " to open the holdout. It can be used once, and a design that changes afterwards is another attempt." + ("" if gate.configured() else f" {NOT_CHECKED}"))
    return "\n".join(lines)


def _mark(found):
    """What the approved criteria ask of the holdout, in words."""
    asked, unit, assessed = found["criteria"], found["result"]["unit"], found["power"]
    if not asked:
        return "nothing was fixed before, so the result can only be described"
    after, unit = " after costs" if found["study_type"] != "prediction" else "", f" {unit}" if unit else ""
    if not assessed:  # No plan, so nothing opens.
        return f"the holdout mean is above {_flat(asked['mean_excess_above'], 40)}{unit} with at least {asked['min_sample_size']} observations"
    tries, limit, required = assessed["tries"], assessed["above"], assessed["required_mean"]
    # The same basis as the result above, and the same rule as ``answer.read``.
    said = f"{limit:.4g}{unit}, the approved criterion" + (f" of {_flat(asked['mean_excess_above'], 40)} less the stated cost" if limit > 0 and limit != float(asked["mean_excess_above"]) else "")
    return (f"the holdout mean{after} lies above about {required:.4g}{unit}, with at least {asked['min_sample_size']} observations. That is the larger of {said}, and {power.pass_mark(tries):.2f} "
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
        _collect(*self.asked, self.catalog(), self.seen)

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
        return {"evidence_rules": approval.RULES, "person": self.person, "identity": "host_supplied" if gate.identity() else authority.LOCAL,
                "findings": found["warnings"], "accepted_warnings": self.accepted, **{name: found[name] for name in kept}}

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
    if run["action"] != "study" or not by_these_rules(db, run) or not _is_training(run):
        try:
            return datasets.freeze_training(db, run, load_catalog)
        except datasets.Sealed as sealed:
            raise coded("waiting_for_custodian", _ask_custodian(sealed, load_catalog(), person)) from None
    if stored := opening(db, run["id"]):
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
    found = problem.findings if isinstance(problem, Refused) else [{"code": "not_opened", "statement": str(problem)}]
    db.event(run["id"], REFUSED, {"refused": "The holdout was not opened.", "codes": [item["code"] for item in found], "why": [item["statement"] for item in found],
                                  "readiness_sha256": readiness_sha256, "person": person, "accepted_warnings": accepted})
    raise problem from None


def _is_training(run):
    provenance = (run["output"] or {}).get("input_provenance") if isinstance(run["output"], dict) else None
    return run["status"] == "ok" and bool(provenance) and all(item.get("role") == "training" for item in provenance.values())


def _ask_custodian(sealed, catalog, person):
    """Write the request for each dataset that a custodian holds. Returns what a person does next."""
    return " ".join(custody.request(catalog[name], sealed.frozen, by=person)["next_action"] for name in sealed.identifiers)


def opening(db, training_run_id):
    """What was stored when the holdout of this training run was opened, or None. A damaged entry raises: nobody can say what stood against it."""
    events = [event for event in db.entries(training_run_id) if event["kind"] in (OPENING, "training_frozen")]
    stored = [event for event in events if event["kind"] == OPENING]
    if not stored:
        run = db.get(training_run_id)
        if not by_these_rules(db, run) or not any(receipt.get("training_run_id") == training_run_id for receipt in datasets.frozen_orders(db, run["parent"]).values()):
            return None
        raise coded("record_unreadable", DAMAGED)
    details = {"at": stored[0]["at"], **stored[0]["details"]}
    frozen = [event["details"].get("receipt_sha256") for event in events if event["kind"] == "training_frozen"]
    if (len(stored) != 1 or frozen != [details.get("receipt_sha256")] or not isinstance(details.get("findings"), list) or not isinstance(details.get("person"), str)
            or any(not isinstance(item, dict) or item.get("severity") not in (checks.BLOCKER, checks.WARNING) for item in details["findings"])
            or details.get("accepted_warnings") != warning_codes(item for item in details["findings"] if item["severity"] == checks.WARNING)
            or not isinstance(details.get("custody"), dict) or not all(isinstance(one, dict) for one in details["custody"].values())):
        raise coded("record_unreadable", DAMAGED)
    return details


def _told(stored):
    return {"opened_at": stored["at"], "person": stored["person"], "identity": stored["identity"], "earlier_work": stored["earlier_work"], "attempts": stored["attempts"]["statement"],
            "warnings": [{name: item[name] for name in ("code", "statement")} for item in stored["findings"]], "accepted_warnings": stored["accepted_warnings"], "custody": weakest(stored["custody"])["statement"],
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
    finally:
        db.db.close()
    found.pop("rule")
    open_ = warning_codes(found["warnings"])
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


def _confirmation(state, db, order_id, dataset_id, catalog, seen):
    """Everything about later data. ``readiness_sha256`` covers what a person reads in the answer, and is None before a training run is frozen."""
    order = engine.completed(db, order_id, "order")
    frozen, brief = datasets.frozen_orders(db, order_id), order["approved"]
    found = {"blockers": [], "warnings": [], "readiness_sha256": None, "training_run_id": None, "rule": None, "observations": None, "first": None, "last": None, "approved_at": None, "power": None}
    if not frozen:
        found["blockers"] = [_blocker("not_frozen", "No training run is frozen for this work order.", "Open the holdout of its training run first. A confirmation repeats exactly that frozen design.")]
        return found
    run = db.get(next(iter(frozen.values()))["training_run_id"])
    approved, rule = _approved(db, order_id), datasets.split_record(db, run["output"]["input_provenance"]["observations"]["dataset_id"])["rule"]
    found.update(training_run_id=run["id"], rule=rule, approved_at=approved["approved_at"])
    register = list(_register_stands(db))
    readable = not any(item["code"] == "register_unavailable" for item in register)
    stands = [*_design_stands(state, db, run, brief, frozen, rule, dataset_id, readable), *register, *_withdrawn(state, run, dataset_id, catalog), *_unused(db, order_id, dataset_id, catalog)]
    if not any(item["code"].startswith("dataset_") or item["code"] == "not_chronological" for item in stands):
        stands += _later_rows(state, db, run, order, approved, dataset_id, catalog, found, seen)
        if "file" in seen and not any(item["code"] == "not_in_good_standing" for item in stands):
            stands += _withdrawn_table(state, dataset_id, seen["file"][1])
    stands = _plain(stands)
    found.update(blockers=checks.blockers(stands), warnings=[item for item in stands if item["severity"] != checks.BLOCKER])
    found["readiness_sha256"] = digest(_plain({"order_id": order_id, "result_sha256": digest(run["output"]), "dataset": [dataset_id, (catalog.get(dataset_id) or {}).get("sha256")], **found}))
    return found


def _design_stands(state, db, run, brief, frozen, rule, dataset_id, register=True):
    """Whether the frozen design can be confirmed at all. ``register`` says whether the register of looks can be read."""
    if any(receipt["training_output_sha256"] != digest(run["output"]) for receipt in frozen.values()):
        yield _blocker("training_changed", "The stored training result is not the one that was frozen, so nothing can rely on it.", "Restore the state folder from a backup.")
    yield from _about_design(db, run, (brief.get("evidence_plan") or {}).get("claim"))
    # What was tried decides whether any result of this design can count. Used now, the data would be lost for a better one.
    known = attempts.known(state, run["id"])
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
    if not by_these_rules(db, run) or opening(db, run["id"]) is None:
        yield _blocker("earlier_rules", "The design was approved or frozen before the evidence rules of 0.8.1, so nothing can confirm it.", "Approve the design again and train it under the present rules.")
    if (brief.get("evidence_plan") or {}).get("claim") != CONFIRM:
        yield _blocker("claim_is_no_confirmation", "The approved plan does not claim to confirm anything, so its result cannot be confirmed.", "Approve a plan with claim confirm before you use new data for it.")
    if not brief.get("validation_criteria"):
        yield _blocker("no_criteria", "The approved brief has no validation criteria, so no result can meet them.", "Approve a brief with criteria before you use new data for it.")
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
        output, criteria = db.get(name)["output"], brief.get("validation_criteria")
        if criteria and isinstance(output, dict) and output.get("mean_excess_change") is not None and not validation.meets(
                output["n"], output["mean_excess_change"], criteria, brief.get("round_trip_cost"), brief["analysis_method"].get("module")):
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
        if not exposure.used(db, ())[1]:  # This also reads the register, so a damaged one is named here.
            yield _blocker("register_not_shared", "No shared register of looks is set. The result could not be confirmed, and the data would be used up.",
                           "Set JARVIS_EXPOSURE_FILE to one file outside every records folder, then try again.")
    except exposure.Unavailable as problem:
        yield _blocker("register_unavailable", str(problem), "Ask again after that.")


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
    if plan:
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

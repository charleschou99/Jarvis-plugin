"""An independent second calculation from the approved specification, and what it did or did not confirm.

``packet`` hands out the specification, the input rows and the answer format, and nothing that shows how
Jarvis calculated or what it found. ``compare`` checks the returned answer row by row against the recorded
result. Two errors can cancel in a total, so identities, inclusion and each contribution are compared too.

Everything is appended to the journal events of the study run. The first comparison stands: later ones are
made after its differences were shown, so they are listed and never replace it. Training the same design again on the same rows gives the same
result, so what was compared for one such run counts for all of them. Agreement approves nothing.
A person decides about a disagreement with ``resolve``.
"""
from decimal import Decimal
import json
import re
import uuid

from . import attempts, gate, period_execution, specification
from .authority import LOCAL
from .store import Journal, clean, coded, digest, encode, loads, now

FORMAT = "jarvis-blind-packet/2"
FIRST_FORMAT = "jarvis-blind-packet/1"  # Of Jarvis 0.8: each row is an object that repeats every column name of the file.
DECISIONS = ("accept_primary", "reject_primary")
SHOWN = 50  # Differences kept word for word. The count covers the rest.
UNVERIFIED = "A saved comparison is incomplete or inconsistent. Its figures and verdict cannot be verified. Restore the original comparison."
INSTRUCTIONS = (
    "Work from this packet alone. Every value in rows is text, as read from the source file.",
    "Decide every row in file order. Apply eligibility, then exclusions, then signal, and each clause's rules in their order. "
    "The first clause that leaves a row out is its clause. Trim spaces before you compare a value or read an ID.",
    "For an included row, contribution is the row's amount in units before weighting: the change in the stated direction, "
    "after the comparator and any cost to deduct. Do not divide it by the number of events.",
    "value is the stated aggregation of the contributions under the stated weights. Give it over all included rows and for each group. "
    "The group is the text in the aggregation's by column exactly as written, or unspecified when it is empty.",
    "Write numbers as decimal text. Return one entry for every row, included or not.",
)
TABLE = ("Each entry of rows is a list: the row number, and then the values in the order of columns.",)
TIMES = ("A cell that a rule compares as a date holds a plain date or a time. Compare two times by their moment, and in every other case the calendar days as written.",)
ANSWER = {
    "packet_id": "copy from this packet", "prepared_by": "who or what calculated this",
    "rows": [{"row": "row number", "id": "event ID", "included": True, "group": "group", "contribution": "decimal text"},
             {"row": "row number", "id": "event ID", "included": False, "clause": "eligibility, exclusions or signal"}],
    "totals": {"n": "number of included rows", "value": "decimal text", "groups": {"group": {"n": "number of rows", "value": "decimal text"}}},
}

# For studies whose observations are periods. The answer has one entry for each period and lists the source rows that are left out.
PANEL_INSTRUCTIONS = (
    INSTRUCTIONS[0] + " A row is one instrument in one period. The identity clause names both columns.",
    "Decide every row in file order. Apply eligibility, then exclusions, and each clause's rules in their order. The first clause that leaves "
    "a row out is its clause. Put each such row into left_out. Trim spaces before you compare a value or read a name.",
    "Group the remaining rows by the period column. Number the periods from 1 in the order of their dates. An instrument whose score cell is empty has no "
    "score in that period and takes no part in it. If the identity clause says refuse, there is no such instrument.",
)
PORTFOLIO_INSTRUCTIONS = (
    "Weights: order the instruments of a period by score, highest first, and equal scores by instrument name in the order of their characters. The weights clause says "
    "how many are held. With kind sign, each weight is the sign of the score divided by the number of instruments with a score, and a score of 0 is held at 0.",
    "The contribution of a period is 100 times: the sum of weight times return, less the costs, less the comparator column if there is one.",
    "Costs: trade is charged on the absolute change of each instrument's weight from the period before, at the instrument's rate in the new period. The book is empty before "
    "the first period. An instrument without a row in the new period is sold at its rate of the period before: last_exit if that is given, else trade. After the last period "
    "everything is sold at that period's rate, last_exit if given, else trade, and this is charged to the last period. The same holds "
    "after each period whose next one is entered on a later day than it ends: the book is sold then, which is charged to the period that ended, and the next period starts from an "
    "empty book. A time counts by its day. hold is charged on each absolute weight in each period.",
)
# The same for a design that holds the book on the days between an exit and a later entry.
HELD_INSTRUCTIONS = (*PORTFOLIO_INSTRUCTIONS[:2], PORTFOLIO_INSTRUCTIONS[2][:PORTFOLIO_INSTRUCTIONS[2].index("The same holds after")]
                     + "The costs clause says between: held. So nothing is sold or bought only because a next period is entered on a later day than the one before it ends: the weights of the "
                     "period before stay the ones that the change is counted from. hold is charged on each absolute weight in each period.")
PREDICTION_INSTRUCTIONS = (
    "The contribution of a period is the Spearman rank correlation of score and outcome over its instruments with a score: replace both by their ranks, give equal values the "
    "mean of their ranks, and take the Pearson correlation of the two sets of ranks.",
)
FORMULA_INSTRUCTIONS = (
    "The score is a formula. $name is that column of the row. An operator with a window n, such as Mean(x, n), Corr(x, y, n) or Quantile(x, n, share), reads the instrument's own values in the last n periods, this one included; "
    "Ref(x, n) is the value n periods earlier and Delta(x, n) the change since then. Periods are the distinct decisions of all rows that were not left out. If one of the values is missing, or the row became known "
    "only after its decision, the result is missing. So is a result that is no number, such as a division by 0. Std and Cov divide by n - 1. Skew and Kurt are the sample forms "
    "corrected for bias, and Kurt is 0 for a normal distribution. Log is the natural logarithm. Mad is the mean absolute distance from the mean, Med the median, and Quantile "
    "interpolates linearly. WMA has the weights 1 to n, oldest first. EMA has the weights (1 - 2 / (n + 1)) ^ age and divides by their sum. Slope, Rsquare and Resi come from the "
    "least-squares line over the numbers 1 to n, and Resi is the last residual. Rank(x) is the share of the instruments of this period at or below x, with the mean rank for equal "
    "values. Greater is the larger and Less the smaller of two. A comparison is 1 or 0, and If(c, a, b) is a where c holds.",
    "Leave out the first periods in which some part of the formula has no full window yet, also where a score could be calculated without that part. They get no entry and no number.",
)
PANEL_LAST = ("value is the mean of the contributions. Give it over all periods and for each group. The group is the year of the period.",
              "Write numbers as decimal text with at least 20 digits. Return one entry for every period.")
PANEL_ANSWER = {
    "packet_id": "copy from this packet", "prepared_by": "who or what calculated this",
    "rows": [{"row": "number of the period", "id": "date of the period as written", "included": True, "group": "year", "contribution": "decimal text"}],
    "left_out": [{"row": "row number", "clause": "eligibility or exclusions"}],
    "totals": {"n": "number of periods", "value": "decimal text", "groups": {"year": {"n": "number of periods", "value": "decimal text"}}},
}


def _asks(spec):
    """(the instructions, the answer format) for a specification."""
    if not specification.is_panel(spec):
        return INSTRUCTIONS, ANSWER
    own = HELD_INSTRUCTIONS if spec["costs"].get("between") == "held" else PORTFOLIO_INSTRUCTIONS if spec["study_type"] == "portfolio" else PREDICTION_INSTRUCTIONS
    return (*PANEL_INSTRUCTIONS, *(FORMULA_INSTRUCTIONS if spec["score"]["kind"] == "formula" else ()), *own, *PANEL_LAST), PANEL_ANSWER


def _study(db, run_id):
    """A verified study with a specification: (run, specification)."""
    gate.record(run_id)
    run = db.get(run_id)
    if run["action"] != "study" or run["status"] != "ok":
        raise coded("study_required", "Select a successful study run.")
    approved = db.get(run["parent"])["output"]["approved"]
    if "specification" not in approved:
        raise coded("specification_missing", specification.LABEL + " An independent calculation needs one to work from.")
    gate.rows(*(item["dataset_id"] for item in run["input"]["input_provenance"].values()))
    return run, approved["specification"]


def _verified(state, run_id):
    from . import outcomes, standing
    standing.require(state, run_id)
    finding, = outcomes.findings(state, run_id=run_id) or [{}]
    if finding.get("evidence_status") != "verified":
        if (finding.get("registration") or {}).get("status") in ("unregistered", "unknown"):
            raise coded("register_unavailable", "The holdout is still sealed. No holdout is opened without the original exposure register. "
                        "Reconnect it before requesting a comparison.")
        raise coded("evidence_not_verified", "The study's evidence is not verified, so there is nothing sound to compare.")
    return finding["evidence_sha256"]


def _has_times(spec, rows):
    """Whether a rule compares a time. Only then does the packet say how, so that one handed out by an older Jarvis stays the same."""
    rules = [rule for name in ("eligibility", "exclusions") if spec[name]["kind"] == "rows" for rule in spec[name]["rules"] if rule["op"] in specification._DAYS]
    return any(len(str(row.get(rule.get(key), "")).strip()) > 10 for rule in rules for key in ("column", "value_column") for row in rows)


def table(rows, names):
    """Rows for a packet, with every column name written once: a chat has to carry the whole packet."""
    return {"columns": names, "rows": [[number, *(row.get(name) for name in names)] for number, row in enumerate(rows, 1)]}


def used_columns(spec, names):
    """The columns that a specification names in any clause or in its formula. The other ones play no part in the calculation."""
    texts, left = set(), [spec]
    while left:
        item = left.pop()
        if isinstance(item, (dict, list)):
            left.extend(item.values() if isinstance(item, dict) else item)
        elif isinstance(item, str):
            texts.update((item, *re.findall(r"\$(\w+)", item)))
    return [name for name in names if name in texts]


def _build(run, spec, packet_id, first_format=False):
    rows = run["input"]["rows"]
    instructions, answer_format = _asks(spec)
    listed = {"columns": list(rows[0]), "rows": [{"row": number, "values": row} for number, row in enumerate(rows, 1)]} if first_format else table(rows, used_columns(spec, rows[0]))
    return {"format": FIRST_FORMAT if first_format else FORMAT, "packet_id": packet_id, "partition": run["input"]["input_provenance"]["observations"]["role"],
            "specification": spec, "specification_sha256": digest(spec),
            "instructions": [*instructions, *(TIMES if _has_times(spec, rows) else ()), *(() if first_format else TABLE)], "answer_format": answer_format, **listed}


def packet(state, run_id):
    """Export the work for an independent calculation of one study run. It holds only rows that run already used."""
    db = Journal(state)
    try:
        run, spec = _study(db, run_id)
        _verified(state, run_id)
        issued = _build(run, spec, uuid.uuid4().hex)
        db.event(run_id, "blind_packet", {"packet_id": issued["packet_id"], "packet_sha256": digest(issued)})
        return issued
    finally:
        db.db.close()


def _issued(db, run_id, packet_id):
    """(run, specification, packet as it was handed out). ``run_id`` is None if the packet alone has to say which study it is about."""
    given = db.db.execute("SELECT run_id, details FROM events WHERE kind='blind_packet' AND json_extract(details, '$.packet_id')=?", (str(packet_id),)).fetchone()
    if given is None or run_id not in (None, given["run_id"]):
        raise coded("packet_unknown", "Unknown packet ID." if run_id is None else "No packet with this ID was handed out for this study.")
    run, spec = _study(db, given["run_id"])
    for first_format in (False, True):
        made = _build(run, spec, packet_id, first_format)
        if digest(made) == loads(given["details"])["packet_sha256"]:
            return run, spec, made
    raise coded("packet_stale", "The packet no longer matches the study it was issued for.")


def reissued(state, run_id, packet_id):
    """A packet that was handed out before, once more and unchanged. A client that takes the rows in parts asks for it again. Nothing is recorded."""
    db = Journal.reader(state)
    try:
        return _issued(db, run_id, packet_id)[2]
    finally:
        db.db.close()


def row_trace(state, run_id):
    """The full trace of a study run, rebuilt from its saved rows and checked against the stored digest."""
    from . import outcomes
    db = Journal.reader(state)
    try:
        run, spec = _study(db, run_id)
        traced = _trace(run, spec, db.get(run["parent"])["output"])
        if not outcomes.intact(db, run):
            raise coded("evidence_not_verified", "The study evidence cannot be verified. The row trace is withheld.")
        return traced
    finally:
        db.db.close()


def _trace(run, spec, order=None):
    rows = run["input"]["rows"]
    # A trace digest covers the holding charge, not the receipt explaining it.
    status = period_execution.reader_status(order, rows, run["output"], inputs=run["input"])
    if status is False:
        raise coded("costs_unreconciled", period_execution.WITHHELD)
    traced = specification.trace(spec, rows, specification.select(spec, rows))
    if specification.trace_digest(traced) != run["output"]["specification"]["trace"]["rows_sha256"]:
        raise coded("record_changed", "The rebuilt trace differs from the one recorded with the study.")
    return {**traced, "notice": period_execution.NOTICE} if status else traced


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise coded("answer_invalid", "Write each contribution and value in the answer as decimal text.")
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        number = Decimal("NaN")
    if not number.is_finite():
        raise coded("answer_invalid", "Write each contribution and value in the answer as decimal text.")
    return number


def _checked(answer):
    """Refuse an answer that cannot be read. One that can be read but is wrong is a disagreement."""
    if not isinstance(answer, dict) or set(answer) not in (set(ANSWER), set(PANEL_ANSWER)):
        raise coded("answer_invalid", f"The answer takes exactly: {', '.join(ANSWER)}, and left_out if the packet asks for it. Tolerances come from the approved specification.")
    rows, totals = answer["rows"], answer["totals"]
    if not isinstance(answer["prepared_by"], str) or not answer["prepared_by"].strip():
        raise coded("answer_invalid", "Say in prepared_by who or what made the independent calculation.")
    if not isinstance(rows, list) or any(not isinstance(row, dict) or type(row.get("row")) is not int or not isinstance(row.get("id"), str)
                                         or type(row.get("included")) is not bool for row in rows):
        raise coded("answer_invalid", "Each row of the answer needs row, id and included.")
    for row in rows:
        if row["included"]:
            _amount(row.get("contribution"))
    left_out = answer.get("left_out", [])
    if (not isinstance(left_out, list) or any(not isinstance(row, dict) or type(row.get("row")) is not int or not isinstance(row.get("clause"), str) for row in left_out)
            or len({row["row"] for row in left_out}) != len(left_out)):
        raise coded("answer_invalid", "Each entry of left_out needs row and clause, and a row is listed once.")
    if (not isinstance(totals, dict) or set(totals) != {"n", "value", "groups"} or not isinstance(totals["groups"], dict)
            or any(not isinstance(group, dict) or set(group) != {"n", "value"} for group in totals["groups"].values())):
        raise coded("answer_invalid", "The totals of the answer need n, value and groups, and each group needs n and value.")
    for part in (totals, *totals["groups"].values()):
        _amount(part["value"])
    return answer


def differences(primary, answer, tolerance):
    """Every disagreement between two calculations in the answer format, as [{what, row, id, primary, reference}]."""
    found = []

    def note(what, first, second, **where):
        found.append({"what": what, **where, "primary": first, "reference": second})

    def number(what, first, second, limit, **where):
        if abs(_amount(first) - _amount(second)) > Decimal(limit):
            note(what, str(first), str(second), **where)

    theirs = {}
    for row in answer["rows"]:
        if row["row"] in theirs:
            note("identity", "one entry", "more than one entry", row=row["row"], id=row["id"])
        theirs[row["row"]] = row
    ours = {row["row"]: row for row in primary["rows"]}
    for position in sorted(ours.keys() | theirs.keys()):
        first, second = ours.get(position), theirs.get(position)
        where = {"row": position, "id": (first or second)["id"]}
        if first is None or second is None or first["id"] != second["id"]:
            note("identity", first and first["id"], second and second["id"], **where)
            continue
        if first["included"] != second["included"]:
            note("inclusion", first["included"], second["included"], **where)
        elif not first["included"]:
            if first["clause"] != second.get("clause"):
                note("clause", first["clause"], second.get("clause"), **where)
        else:
            if first["group"] != second.get("group"):
                note("group", first["group"], second.get("group"), **where)
            number("contribution", first["contribution"], second["contribution"], tolerance["per_event"], **where)
    ours, theirs = ({row["row"]: row["clause"] for row in side.get("left_out", ())} for side in (primary, answer))
    for position in sorted(ours.keys() | theirs.keys()):
        if ours.get(position) != theirs.get(position):
            note("left out", ours.get(position), theirs.get(position), row=position)
    for label, first, second in (("total", primary["totals"], answer["totals"]),
                                 *((f"group {name}", primary["totals"]["groups"].get(name), answer["totals"]["groups"].get(name))
                                   for name in sorted(primary["totals"]["groups"].keys() | answer["totals"]["groups"].keys()))):
        if first is None or second is None:
            note(label, first and first["value"], second and second["value"])
            continue
        if first["n"] != second["n"]:
            note(f"{label} n", first["n"], second["n"])
        number(label, first["value"], second["value"], tolerance["total"])
    return found


def _primary(run, spec, order=None):
    """The recorded result in the answer format. The numbers are the method's own, not the trace's."""
    method, traced = specification.reported(run["output"]), _trace(run, spec, order)
    return {"rows": [{**{key: entry[key] for key in ("row", "id", "included", "clause", "group") if key in entry},
                      **({"contribution": method["contributions"][entry["id"]]} if entry["included"] else {})}
                     for entry in traced["rows"]],
            **({"left_out": traced["left_out"]} if "left_out" in traced else {}),
            "totals": {key: method[key] for key in ("n", "value", "groups")}}


def _comparison(run, order, spec, evidence, answer):
    found = differences(_primary(run, spec, order), answer, spec["tolerance"])
    return {"packet_id": answer["packet_id"], "prepared_by": answer["prepared_by"], "outcome": "disagreed" if found else "agreed",
            "difference_count": len(found), "row_differences": found[:SHOWN], "tolerance": spec["tolerance"],
            "specification_sha256": digest(spec), "evidence_sha256": evidence, "answer_sha256": digest(answer)}


def comparison_matches(db, run_id, details):
    """Reproduce an independent answer against the study it compared, including on a repeat."""
    from . import engine
    try:
        run = db.get(run_id)
        order = db.get(run["parent"])["output"]
        spec = order["approved"]["specification"]
        evidence = engine.evidence(db, run)[1]
        if (run["action"] != "study" or run["status"] != "ok" or details["evidence_sha256"] != evidence
                or details["specification_sha256"] != digest(spec) or type(details["attempt"]) is not int
                or details["attempt"] < 1 or details["made_blind"] is not (details["attempt"] == 1)):
            return False
        record = details.copy()
        if "independent_answer" not in record:
            # Large answers are deliberately omitted. Check the saved summary
            # for changes. An older summary without this check proves nothing.
            saved = record.pop("summary_sha256")
            return saved == digest([run_id, record])
        answer = _checked(record.pop("independent_answer"))
        del record["attempt"], record["made_blind"]
        return set(answer) == set(_asks(spec)[1]) and digest(record) == digest(_comparison(run, order, spec, evidence, answer))
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError, RecursionError):
        return False


def compare(state, answer, run_id=None):
    """Compare an independent answer with the recorded result, append the outcome and return it. ``run_id`` refuses an answer about another study."""
    answer = _checked(answer)
    db = Journal(state)
    try:
        run, spec, _ = _issued(db, run_id, answer["packet_id"])
        run_id = run["id"]
        if set(answer) != set(_asks(spec)[1]):
            raise coded("answer_invalid", f"The answer to this packet takes exactly: {', '.join(_asks(spec)[1])}.")
        evidence = _verified(state, run_id)
        record = _comparison(run, db.get(run["parent"])["output"], spec, evidence, answer)
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            # Counted for the result and not for the packet or the run, so neither a fresh packet nor another training run starts a clean record.
            attempt = 1 + sum(event["kind"] == "blind_comparison" for event in _events(db, run_id))
            record = {"attempt": attempt, "made_blind": attempt == 1, **record}
            if len(answer["rows"]) + len(answer.get("left_out", ())) <= specification.TRACE_LIMIT:
                record["independent_answer"] = answer
            else:
                record["summary_sha256"] = digest([run_id, record])
            db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)", (now(), run_id, "blind_comparison", encode(clean(record))))
        return {"run_id": run_id, **{key: value for key, value in record.items() if key != "independent_answer"}, "blind_check": status(db, run_id)}
    finally:
        db.db.close()


def resolve(state, run_id, decision, reviewer, note):
    """Record a person's decision about a disagreement. The failed comparison stays listed."""
    if decision not in DECISIONS:
        raise coded("request_invalid", f"Choose {' or '.join(DECISIONS)}.")
    if not all(isinstance(text, str) and text.strip() for text in (reviewer, note)):
        raise coded("person_missing", "Give the reviewer's name and what explains the difference.")
    db = Journal(state)
    try:
        gate.record(run_id)
        current = status(db, run_id)
        if current and current["state"] == "unreadable":
            raise coded("evidence_not_verified", UNVERIFIED)
        if not current or not any(item["outcome"] == "disagreed" for item in current["comparisons"]):
            raise coded("no_failed_comparison", "This run has no failed comparison to resolve.")
        _verified(state, run_id)
        db.event(run_id, "blind_resolution", {"decision": decision, "reviewer": gate.person(reviewer.strip()), "note": note.strip(), "through_attempt": len(current["comparisons"]),
                                              "through_event": max(event["seq"] for event in _events(db, run_id) if event["kind"] == "blind_comparison")})
        return {"run_id": run_id, "blind_check": status(db, run_id)}
    finally:
        db.db.close()


def _events(db, run_id):
    """The comparisons and decisions about a result, in order, also those that were made for another run of the same training with the same result."""
    found = {name: [event for event in db.entries(name) if event["kind"] in ("blind_comparison", "blind_resolution")] for name in attempts.repeats(db, run_id)}
    others = [name for name, events in found.items() if events and name != run_id]
    if others:
        own = digest(specification.reported(db.get(run_id)["output"]))
        found = {name: events for name, events in found.items() if name not in others or digest(specification.reported(db.get(name)["output"])) == own}
    return sorted(({**event, "run_id": name} for name, events in found.items() for event in events), key=lambda event: event["seq"])


def _covers(decision, failed):
    """Whether a decision was made about this comparison. Those from before 0.8.1 name it by its number in its own run."""
    if "through_event" in decision["details"]:
        return failed["seq"] <= decision["details"]["through_event"]
    return failed["run_id"] == decision["run_id"] and failed["details"]["attempt"] <= decision["details"]["through_attempt"]


def status(db, run_id):
    """None before any comparison. Otherwise every comparison and decision, with one state.

    agreed: the first comparison and all later ones agreed. disagreed: one failed and nobody has decided
    about it. accept_primary or reject_primary: what a person decided.
    """
    events = _events(db, run_id)
    valid = [event for event in events if event["kind"] != "blind_comparison"
             or comparison_matches(db, event["run_id"], event["details"])]
    if len(valid) != len(events):
        # A later agreement or a prior resolution cannot clear a damaged comparison.
        return {"state": "unreadable", "message": UNVERIFIED, "comparisons": _comparisons(valid)}
    return _history(events)


def _comparisons(events):
    return [{"at": event["at"], **{key: event["details"][key] for key in
                                  ("attempt", "made_blind", "outcome", "prepared_by", "difference_count", "row_differences")}}
            for event in events if event["kind"] == "blind_comparison"]


def _history(events):
    made = _comparisons(events)
    if not made:
        return None
    decided = [event for event in events if event["kind"] == "blind_resolution"]
    decisions = [{"at": event["at"], **{key: value for key, value in event["details"].items() if key != "through_event"}} for event in decided]
    failures = [event for event in events if event["kind"] == "blind_comparison" and event["details"]["outcome"] == "disagreed"]
    failed = [event["details"]["attempt"] for event in failures]
    state, message = "agreed", "An independent calculation from the specification agrees. That approves nothing by itself."
    if failed:
        state, message = "disagreed", (f"Comparison {failed[0]} with an independent calculation failed. "
                                       "A person has to resolve it before anyone relies on this result.")
        if decided and _covers(decided[-1], failures[-1]):
            state = decisions[-1]["decision"]
            message = (f"Comparison {failed[0]} with an independent calculation failed. {decisions[-1]['reviewer']} decided: "
                       + ("the recorded result stands." if state == "accept_primary" else "the recorded result is wrong."))
    return {"state": state, "message": message, "comparisons": made, **({"decisions": decisions, "approval_identity": LOCAL} if decisions else {})}


def notes(db, run_id, result, *, withheld=False):
    """What a reader has to know beside a finished study's result.

    It is added when the result is shown and never stored with it, so earlier records still verify.
    """
    if not isinstance(result, dict):
        return {}
    if "specification" not in result:
        return {"notice": specification.LABEL}
    if not withheld:
        checked = status(db, run_id)
    else:
        # A damaged study can also have an incomplete historical comparison.
        # Keep the safe reader available even if that history cannot be parsed.
        try:
            checked = _history(_events(db, run_id))
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            checked = {"state": "unreadable"}
        if not checked:
            return {}
        # Both the row differences and the resolution text can repeat amounts.
        state = checked["state"] if checked["state"] in ("agreed", "disagreed", *DECISIONS) else "unreadable"
        summary = {"agreed": "agreed", "unreadable": "cannot be read"}.get(state, "disagreed")
        checked = {"state": state, "message": f"The recorded comparison {summary}. Details are withheld because the study cannot be verified."}
    return {"blind_check": checked} if checked else {}


def annotate(state, findings):
    """Add the notes to recalled findings. Only a specified result can have been compared, so others need no journal."""
    findings = list(findings)
    db = Journal.reader(state) if any("specification" in (item.get("result") or {}) for item in findings) else None
    try:
        for item in findings:
            item.update(notes(db, item.get("run_id"), item.get("result")))
    finally:
        if db:
            db.db.close()
    return findings


def require_promotable(finding, *, recording):
    """Refuse a validated conclusion without a specification, or with a disagreement nobody has accepted.

    A conclusion recorded before specifications existed is still read as it was recorded.
    """
    if recording and "specification" not in (finding.get("result") or {}):
        raise coded("specification_missing", specification.LABEL + " It cannot be recorded as validated. Add a specification in a new profile revision, "
                                             "approve its brief and test it on data nobody has inspected.")
    if finding.get("blind_check", {}).get("state") in ("disagreed", "reject_primary", "unreadable"):
        raise coded("independent_calculation_disagrees", finding["blind_check"]["message"])

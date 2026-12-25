"""An independent second calculation from the approved specification, and what it did or did not confirm.

``packet`` hands out the specification, the input rows and the answer format, and nothing that shows how
Jarvis calculated or what it found. ``compare`` checks the returned answer row by row against the recorded
result. Two errors can cancel in a total, so identities, inclusion and each contribution are compared too.

Everything is appended to the journal events of the study run. The first comparison stands: later ones are
made after its differences were shown, so they are listed and never replace it. Agreement approves nothing.
A person decides about a disagreement with ``resolve``.
"""
from decimal import Decimal
import json
import uuid

from . import gate, specification
from .authority import LOCAL
from .store import Journal, clean, digest, encode, loads, now

FORMAT = "jarvis-blind-packet/1"
DECISIONS = ("accept_primary", "reject_primary")
SHOWN = 50  # Differences kept word for word. The count covers the rest.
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
ANSWER = {
    "packet_id": "copy from this packet", "prepared_by": "who or what calculated this",
    "rows": [{"row": "row number", "id": "event ID", "included": True, "group": "group", "contribution": "decimal text"},
             {"row": "row number", "id": "event ID", "included": False, "clause": "eligibility, exclusions or signal"}],
    "totals": {"n": "number of included rows", "value": "decimal text", "groups": {"group": {"n": "number of rows", "value": "decimal text"}}},
}


def _study(db, run_id):
    """A verified study with a specification: (run, specification)."""
    gate.record(run_id)
    run = db.get(run_id)
    if run["action"] != "study" or run["status"] != "ok":
        raise ValueError("Select a successful study run.")
    approved = db.get(run["parent"])["output"]["approved"]
    if "specification" not in approved:
        raise ValueError(specification.LABEL + " An independent calculation needs one to work from.")
    gate.rows(*(item["dataset_id"] for item in run["input"]["input_provenance"].values()))
    return run, approved["specification"]


def _verified(state, run_id):
    from . import outcomes, standing
    standing.require(state, run_id)
    finding, = outcomes.findings(state, run_id=run_id) or [{}]
    if finding.get("evidence_status") != "verified":
        raise ValueError("The study's evidence is not verified, so there is nothing sound to compare.")
    return finding["evidence_sha256"]


def _build(run, spec, packet_id):
    rows = run["input"]["rows"]
    return {"format": FORMAT, "packet_id": packet_id, "partition": run["input"]["input_provenance"]["observations"]["role"],
            "specification": spec, "specification_sha256": digest(spec), "instructions": list(INSTRUCTIONS), "answer_format": ANSWER,
            "columns": list(rows[0]), "rows": [{"row": number, "values": row} for number, row in enumerate(rows, 1)]}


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


def row_trace(state, run_id):
    """The full trace of a study run, rebuilt from its saved rows and checked against the stored digest."""
    db = Journal.reader(state)
    try:
        return _trace(*_study(db, run_id))
    finally:
        db.db.close()


def _trace(run, spec):
    rows = run["input"]["rows"]
    traced = specification.trace(spec, rows, specification.select(spec, rows))
    if digest(traced["rows"]) != run["output"]["specification"]["trace"]["rows_sha256"]:
        raise ValueError("The rebuilt trace differs from the one recorded with the study.")
    return traced


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("Write each contribution and value in the answer as decimal text.")
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        number = Decimal("NaN")
    if not number.is_finite():
        raise ValueError("Write each contribution and value in the answer as decimal text.")
    return number


def _checked(answer):
    """Refuse an answer that cannot be read. One that can be read but is wrong is a disagreement."""
    if not isinstance(answer, dict) or set(answer) != set(ANSWER):
        raise ValueError(f"The answer takes exactly: {', '.join(ANSWER)}. Tolerances come from the approved specification.")
    rows, totals = answer["rows"], answer["totals"]
    if not isinstance(answer["prepared_by"], str) or not answer["prepared_by"].strip():
        raise ValueError("Say in prepared_by who or what made the independent calculation.")
    if not isinstance(rows, list) or any(not isinstance(row, dict) or type(row.get("row")) is not int or not isinstance(row.get("id"), str)
                                         or type(row.get("included")) is not bool for row in rows):
        raise ValueError("Each row of the answer needs row, id and included.")
    for row in rows:
        if row["included"]:
            _amount(row.get("contribution"))
    if (not isinstance(totals, dict) or set(totals) != {"n", "value", "groups"} or not isinstance(totals["groups"], dict)
            or any(not isinstance(group, dict) or set(group) != {"n", "value"} for group in totals["groups"].values())):
        raise ValueError("The totals of the answer need n, value and groups, and each group needs n and value.")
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


def _primary(run, spec):
    """The recorded result in the answer format. The numbers are the method's own, not the trace's."""
    method = specification.reported(run["output"])
    return {"rows": [{**{key: entry[key] for key in ("row", "id", "included", "clause", "group") if key in entry},
                      **({"contribution": method["contributions"][entry["id"]]} if entry["included"] else {})}
                     for entry in _trace(run, spec)["rows"]],
            "totals": {key: method[key] for key in ("n", "value", "groups")}}


def compare(state, answer):
    """Compare an independent answer with the recorded result, append the outcome and return it."""
    answer = _checked(answer)
    db = Journal(state)
    try:
        issued = db.db.execute("SELECT run_id, details FROM events WHERE kind='blind_packet' AND json_extract(details, '$.packet_id')=?",
                               (str(answer["packet_id"]),)).fetchone()
        if issued is None:
            raise ValueError("Unknown packet ID.")
        run_id = issued["run_id"]
        run, spec = _study(db, run_id)
        evidence = _verified(state, run_id)
        if digest(_build(run, spec, answer["packet_id"])) != loads(issued["details"])["packet_sha256"]:
            raise ValueError("The packet no longer matches the study it was issued for.")
        found = differences(_primary(run, spec), answer, spec["tolerance"])
        record = {"packet_id": answer["packet_id"], "prepared_by": answer["prepared_by"], "outcome": "disagreed" if found else "agreed",
                  "difference_count": len(found), "row_differences": found[:SHOWN], "tolerance": spec["tolerance"],
                  "specification_sha256": digest(spec), "evidence_sha256": evidence, "answer_sha256": digest(answer),
                  **({"independent_answer": answer} if len(answer["rows"]) <= specification.TRACE_LIMIT else {})}
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            # Counted for the run, not the packet, so a fresh packet cannot start a clean record.
            attempt = 1 + sum(event["kind"] == "blind_comparison" for event in db.entries(run_id))
            record = {"attempt": attempt, "made_blind": attempt == 1, **record}
            db.db.execute("INSERT INTO events(at,run_id,kind,details) VALUES (?,?,?,?)", (now(), run_id, "blind_comparison", encode(clean(record))))
        return {"run_id": run_id, **{key: value for key, value in record.items() if key != "independent_answer"}, "blind_check": status(db, run_id)}
    finally:
        db.db.close()


def resolve(state, run_id, decision, reviewer, note):
    """Record a person's decision about a disagreement. The failed comparison stays listed."""
    if decision not in DECISIONS:
        raise ValueError(f"Choose {' or '.join(DECISIONS)}.")
    if not all(isinstance(text, str) and text.strip() for text in (reviewer, note)):
        raise ValueError("Give the reviewer's name and what explains the difference.")
    db = Journal(state)
    try:
        gate.record(run_id)
        current = status(db, run_id)
        if not current or not any(item["outcome"] == "disagreed" for item in current["comparisons"]):
            raise ValueError("This run has no failed comparison to resolve.")
        db.event(run_id, "blind_resolution", {"decision": decision, "reviewer": gate.person(reviewer.strip()), "note": note.strip(),
                                              "through_attempt": len(current["comparisons"])})
        return {"run_id": run_id, "blind_check": status(db, run_id)}
    finally:
        db.db.close()


def status(db, run_id):
    """None before any comparison. Otherwise every comparison and decision, with one state.

    agreed: the first comparison and all later ones agreed. disagreed: one failed and nobody has decided
    about it. accept_primary or reject_primary: what a person decided.
    """
    events = [event for event in db.entries(run_id) if event["kind"] in ("blind_comparison", "blind_resolution")]
    made = [{"at": event["at"], **{key: event["details"][key] for key in
                                   ("attempt", "made_blind", "outcome", "prepared_by", "difference_count", "row_differences")}}
            for event in events if event["kind"] == "blind_comparison"]
    if not made:
        return None
    decisions = [{"at": event["at"], **event["details"]} for event in events if event["kind"] == "blind_resolution"]
    failed = [item["attempt"] for item in made if item["outcome"] == "disagreed"]
    state, message = "agreed", "An independent calculation from the specification agrees. That approves nothing by itself."
    if failed:
        state, message = "disagreed", (f"Comparison {failed[0]} with an independent calculation failed. "
                                       "A person has to resolve it before anyone relies on this result.")
        if decisions and decisions[-1]["through_attempt"] >= failed[-1]:
            state = decisions[-1]["decision"]
            message = (f"Comparison {failed[0]} with an independent calculation failed. {decisions[-1]['reviewer']} decided: "
                       + ("the recorded result stands." if state == "accept_primary" else "the recorded result is wrong."))
    return {"state": state, "message": message, "comparisons": made, **({"decisions": decisions, "approval_identity": LOCAL} if decisions else {})}


def notes(db, run_id, result):
    """What a reader has to know beside a finished study's result.

    It is added when the result is shown and never stored with it, so earlier records still verify.
    """
    if not isinstance(result, dict):
        return {}
    if "specification" not in result:
        return {"notice": specification.LABEL}
    checked = status(db, run_id)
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
        raise ValueError(specification.LABEL + " It cannot be recorded as validated. Add a specification in a new profile revision, "
                         "approve its brief and test it on data nobody has inspected.")
    if finding.get("blind_check", {}).get("state") in ("disagreed", "reject_primary"):
        raise ValueError(finding["blind_check"]["message"])

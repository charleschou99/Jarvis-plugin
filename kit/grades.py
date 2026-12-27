"""How far a result can be trusted: ``exploratory`` < ``historical_holdout`` < ``confirmed``.

``grade(facts)`` decides from the facts it is given and reads nothing itself, so the same facts always give the same grade. The
caller supplies exactly these facts. ``None`` for a fact means that it is not known. What is not known, or has another form than this,
never counts in favour of the result:

    {"approved_at": when the design was approved, as a time with a UTC offset, or None,
     "dates": [text, ...]     every date of every holdout observation: decision, entry, exit, outcome window, split date. Each is a
                              plain date or a time. An availability date is not one of them: a forecast may use old information,
     "now": the present time with a UTC offset,
     "exposure": {"holdout_freshness": "fresh" | other text, "checked_against": "shared register" | other text, "note": text} as
                 ``kit/exposure.py`` records it, or None if no holdout was opened. A look in another records folder is only seen
                 in a shared register, so without one nothing is confirmed,
     "blockers": [finding or text, ...], or None if nobody looked for any,
     "claim": "confirm" | "estimate", or None if the brief has no evidence plan. Without a plan nobody stated earlier looks and attempts
              elsewhere, and what the plan is compared with was not checked,
     "criteria": {"met": bool, "statement": text}, or None if the brief has none,
     "attempts": {"counted": bool, "statement": text}, or None,
     "capabilities": {"grades": [grade, ...], "why": text} from ``kit/scope.capabilities``: what the method can reach, or None,
     "custody": {"enforced": bool, "statement": text} from ``kit/custody.py``, or None}

A date is compared with a time by its calendar day, and two times with an offset by the moment. The same day is not "after" without
a time that shows it. A date after today is an observation nobody can have made, so such data is never more than exploratory.
Known limits: the dates are what the file says. That a file really holds what happened on those days is for its source to answer. The
approval and today are days in UTC, and a plain date names no time zone, so a day in Asia or Oceania can begin some hours before
the end of the UTC day of the approval. Times with an offset leave no such gap.
"""
from datetime import date, datetime

from .store import coded

GRADES = ("exploratory", "historical_holdout", "confirmed")
FACTS = ("approved_at", "dates", "now", "exposure", "blockers", "claim", "criteria", "attempts", "capabilities", "custody")
NOT_ENFORCED = "The holdout was not technically enforced: a person or program that can read the data folder could have read it before."


def moment(value):
    """(day, time or None) of a date or a time. A time without an offset shows no more than its day. None if it is neither."""
    try:
        found = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
        if value[:10] != found.isoformat()[:10]:
            return None  # A form that not every version of Python reads alike, such as 24:00.
        return (found, None) if len(value) == 10 else (found.date(), found if found.tzinfo else None)
    except (TypeError, ValueError):
        return None


def later(one, other):
    """Whether the first moment is shown to come after the second."""
    if one[1] and other[1]:
        return one[1] > other[1]
    return one[0] > other[0]


def _words(blocker):
    said = blocker.get("statement") or blocker.get("code") if isinstance(blocker, dict) else blocker
    return str(said or "A finding without words blocks this.")


def _exploratory(facts, dates, now):
    """Reasons why the result counts for nothing more than an idea."""
    blockers, exposure = facts["blockers"], facts["exposure"]
    found = [_words(item) for item in blockers] if isinstance(blockers, (list, tuple)) else ["Nobody checked whether anything blocks this result."]
    if exposure is None:
        found.append("No holdout was opened.")
    elif not isinstance(exposure, dict) or exposure.get("holdout_freshness") != "fresh":
        note = exposure.get("note") if isinstance(exposure, dict) else None
        found.append(f"The holdout is not shown to be new. {note or 'Earlier looks at it are not on record.'}")
    if now is None or now[1] is None or moment(facts["approved_at"]) is None or moment(facts["approved_at"])[1] is None:
        found.append("When the design was approved cannot be read.")
    if not dates:
        found.append("The holdout observations have no dates.")
    elif None in dates:
        found.append("At least one holdout observation has a date that cannot be read.")
    elif now and (ahead := sum(later(one, now) for one in dates)):
        found.append(f"{ahead} date{' of the holdout lies' if ahead == 1 else 's of the holdout lie'} in the future. Today is {now[0]} in UTC, and nobody can have observed what comes later.")
    return found


def _historical(facts, dates, now):
    """Reasons why a fresh holdout does not confirm the claim."""
    approved, found = moment(facts["approved_at"]), []
    if before := sum(not later(one, approved) for one in dates):
        found.append(f"{before} of {len(dates)} holdout dates are not shown to lie after the approval of the design on {approved[0]}, so a person or an AI may know that time.")
    if any(one[0] >= now[0] for one in dates):
        found.append("The last holdout observation ends today, so it may not be complete. Look again tomorrow.")
    if facts["exposure"].get("checked_against") != "shared register":
        found.append("The holdout was compared with this records folder only, so another folder may have used it before.")
    if facts["claim"] == "estimate":
        found.append("The plan asks for an estimate, and an estimate confirms nothing.")
    elif facts["claim"] != "confirm":
        found.append("The approved brief has no evidence plan that sets claim to confirm.")
    for name, key, absent in (("criteria", "met", "The approved brief has no criteria that this result could meet."),
                              ("attempts", "counted", "How much was tried before this result is not known.")):
        fact = facts[name]
        if not isinstance(fact, dict) or fact.get(key) is not True:
            found.append(fact["statement"] if isinstance(fact, dict) and isinstance(fact.get("statement"), str) else absent)
    return found


def grade(facts):
    """The grade with its reasons, who could have read the holdout, and one text that says all of it."""
    if not isinstance(facts, dict) or set(facts) != set(FACTS):
        raise coded("evidence_incomplete", f"A grade needs exactly these facts: {', '.join(FACTS)}. Use None for what is not known.")
    # Many rows share a date, and the counts in the reasons are about dates.
    given = facts["dates"] if isinstance(facts["dates"], (list, tuple, set)) else []
    dates, now = [moment(value) for value in {str(value): value for value in given}.values()], moment(facts["now"])
    name, reasons = "exploratory", _exploratory(facts, dates, now)
    if not reasons:
        reasons = _historical(facts, dates, now)
        name = "historical_holdout" if reasons else "confirmed"
        able = facts["capabilities"] if isinstance(facts["capabilities"], dict) else {}
        if name not in (able.get("grades") or ()):
            reasons = [*reasons, f"The method cannot give a result of the grade {name}. {able.get('why') or 'What it can give is not known.'}"]
            name = max((one for one in GRADES[:GRADES.index(name)] if one in (able.get("grades") or ())), key=GRADES.index, default="exploratory")
    held = facts["custody"] if isinstance(facts["custody"], dict) and isinstance(facts["custody"].get("statement"), str) else {}
    enforced = held.get("enforced") is True
    custody = {"enforced": enforced, "statement": held.get("statement") if enforced or "not technically enforced" in held.get("statement", "") else NOT_ENFORCED}
    meaning = {"exploratory": "This result is exploratory: it is an idea and no evidence.",
               "historical_holdout": "This result comes from a holdout that nobody is known to have seen, fixed before it was opened. It is historical and not confirmed.",
               "confirmed": "This result is confirmed: every observation came after the approval of the design, and it met the criteria approved before."}[name]
    return {"grade": name, "reasons": reasons, "custody": custody, "statement": " ".join([meaning, *reasons, custody["statement"]])}

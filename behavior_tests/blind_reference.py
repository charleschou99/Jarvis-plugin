"""An independent reference calculator. It reads a blind packet and imports nothing from Jarvis.

It was written from the packet's instructions and the clause names, not from kit/ or recipes/. It uses
Fraction, so it shares no arithmetic with the Decimal code it checks. It also covers clauses that the
paired-event method cannot run (costs, weight columns, other aggregations), for the fixture methods.

Run it as a separate program: python blind_reference.py PACKET.json ANSWER.json
"""
from datetime import date, datetime, timedelta
from fractions import Fraction
import json
import sys


def _num(text):
    return Fraction(text.strip())


def _day(text):
    return date(*map(int, text.strip().split("-")))


def _met(rule, cells):
    left, op = cells[rule["column"]].strip(), rule["op"]
    if op == "is_blank":
        return left == ""
    if op == "is_present":
        return left != ""
    right = cells[rule["value_column"]].strip() if "value_column" in rule else rule["value"]
    if op == "equals":
        return left == right
    if op == "not_equals":
        return left != right
    if op == "in":
        return left in right
    if op == "not_in":
        return left not in right
    if op in ("above", "at_least", "below", "at_most"):
        gap = _num(left) - _num(right)
        return {"above": gap > 0, "at_least": gap >= 0, "below": gap < 0, "at_most": gap <= 0}[op]
    if len(left) > 10 and len(right) > 10:  # Two times: which moment came first, whatever the day was called where it was read.
        gap = datetime.fromisoformat(left) - datetime.fromisoformat(right)
        return {"after": gap > timedelta(0), "on_or_after": gap >= timedelta(0), "before": gap < timedelta(0), "on_or_before": gap <= timedelta(0)}[op]
    days = (_day(left[:10]) - _day(right[:10])).days
    return {"after": days > 0, "on_or_after": days >= 0, "before": days < 0, "on_or_before": days <= 0}[op]


def _left_out_by(spec, cells):
    if spec["eligibility"]["kind"] == "rows" and not all(_met(rule, cells) for rule in spec["eligibility"]["rules"]):
        return "eligibility"
    if spec["exclusions"]["kind"] == "rows" and any(_met(rule, cells) for rule in spec["exclusions"]["rules"]):
        return "exclusions"
    if spec["signal"]["kind"] == "threshold" and not _met(spec["signal"]["rule"], cells):
        return "signal"
    return None


def _contribution(spec, cells):
    first, second = _num(cells[spec["outcome"]["before"]]), _num(cells[spec["outcome"]["after"]])
    amount = second - first if spec["direction"]["kind"] == "after_minus_before" else first - second
    against = spec["comparator"]
    if against["kind"] == "matched_control":
        amount += _num(cells[against["column"]]) * (1 if against["operation"] == "add" else -1)
    if spec["costs"]["kind"] == "deduct_per_event":
        amount -= _num(spec["costs"]["amount"])
    return amount


def _aggregate(spec, members):
    how = spec["aggregation"]["kind"]
    if how == "median":
        ordered = sorted(value for value, _ in members)
        middle = len(ordered) // 2
        return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    total = sum(value * weight for value, weight in members)
    return total if how == "sum" else total / sum(weight for _, weight in members)


def _text(value):
    """A Fraction as decimal text, rounded half to even at 40 decimals."""
    scaled = round(value * 10 ** 40)
    whole, part = divmod(abs(scaled), 10 ** 40)
    return ("-" if scaled < 0 else "") + f"{whole}.{part:040d}"


def answer(packet, prepared_by="tests/blind_reference.py"):
    spec, rows, groups = packet["specification"], [], {}
    for item in packet["rows"]:
        cells = dict(zip(packet["columns"], item[1:], strict=True))
        entry = {"row": item[0], "id": cells[spec["identity"]["column"]].strip()}
        clause = _left_out_by(spec, cells)
        if clause:
            rows.append({**entry, "included": False, "clause": clause})
            continue
        amount = _contribution(spec, cells)
        weight = _num(cells[spec["weights"]["column"]]) if spec["weights"]["kind"] == "column" else Fraction(1)
        group = cells[spec["aggregation"]["by"]] or "unspecified"
        groups.setdefault(group, []).append((amount, weight))
        rows.append({**entry, "included": True, "group": group, "contribution": _text(amount)})
    every = [member for members in groups.values() for member in members]
    return {"packet_id": packet["packet_id"], "prepared_by": prepared_by, "rows": rows,
            "totals": {"n": len(every), "value": _text(_aggregate(spec, every)),
                       "groups": {name: {"n": len(members), "value": _text(_aggregate(spec, members))} for name, members in groups.items()}}}


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as source:
        result = answer(json.load(source))
    with open(sys.argv[2], "w", encoding="utf-8") as target:
        json.dump(result, target, indent=2)

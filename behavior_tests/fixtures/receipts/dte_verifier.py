"""Synthetic independent verifier, written from the plain-language definition only.

Groups rows by contract, takes the latest trade date and the expiry as ordinal day
numbers and subtracts them. Reads argv[1] (request.json), writes argv[2] (result.json).
"""
import json
import statistics
import sys
from datetime import date

with open(sys.argv[1], encoding="utf-8") as handle:
    request = json.load(handle)

groups = {}
for row in request["inputs"]["contracts"]:
    groups.setdefault(row["contract_id"], []).append(row)

spans = []
for contract, items in groups.items():
    latest = max(date.fromisoformat(item["date"]).toordinal() for item in items)
    expiries = {date.fromisoformat(item["expiry"]).toordinal() for item in items}
    if len(expiries) != 1:
        raise SystemExit(f"Contract {contract} has more than one expiry")
    spans.append(expiries.pop() - latest)

values = {"contract_count": len(spans), "mean_dte": statistics.fmean(spans), "max_dte": max(spans)}

with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)

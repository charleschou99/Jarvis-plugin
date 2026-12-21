"""Synthetic primary script: contract count and calendar days to expiry.

Days to expiry for a contract = its expiry date minus its last trade date in the input,
not counting the trade date. Reads argv[1] (request.json), writes argv[2] (result.json).
"""
import json
import sys
from datetime import date

with open(sys.argv[1], encoding="utf-8") as handle:
    rows = json.load(handle)["inputs"]["contracts"]

last_trade = {}
expiry = {}
for row in rows:
    contract = row["contract_id"]
    traded = date.fromisoformat(row["date"])
    last_trade[contract] = max(last_trade.get(contract, traded), traded)
    expiry[contract] = date.fromisoformat(row["expiry"])

days = [(expiry[contract] - last_trade[contract]).days for contract in sorted(last_trade)]
values = {"contract_count": len(days), "mean_dte": sum(days) / len(days), "max_dte": max(days)}

with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump({"values": values}, handle)

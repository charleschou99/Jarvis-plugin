"""Summarize independent live-model comparison reports (no best-of-N selection)."""
import argparse
from collections import Counter
import json
from pathlib import Path


def summarize(reports):
    seen = set()
    groups = {}
    design = None
    for report in reports:
        pairs = report["agent_pairs"]
        if not pairs or any(not p["base"].get("model_version") or
                            p["base"].get("model_version") != p["candidate"].get("model_version") for p in pairs):
            raise ValueError("Both arms must record the same model version.")
        signature = (report["case_pack_version"], report["base_revision"], report["candidate_revision"],
                     report["case_pack_sha256"],
                     sorted((p["case_id"], p["prompt_sha256"], p["base"]["model_version"],
                             p["base"].get("adapter_sha256"), p["candidate"].get("adapter_sha256")) for p in pairs))
        if None in signature[:3] or (design is not None and signature != design):
            raise ValueError("Use the same pinned revisions, case pack, model and common tasks.")
        if len(pairs) != len({p["case_id"] for p in pairs}):
            raise ValueError("Duplicate case in a comparison.")
        design = signature
        for pair in pairs:
            group = groups.setdefault(pair["case_id"], {"base": Counter(), "candidate": Counter(), "paired": Counter()})
            outcomes = []
            for arm in ("base", "candidate"):
                attempt = pair[arm]
                requested_execution = attempt.get("requested_execution", attempt.get("execution"))
                if attempt["run_id"] in seen or requested_execution != "live":
                    raise ValueError("Use distinct first-attempt live runs, including their failures.")
                seen.add(attempt["run_id"])
                grade = attempt.get("grade") or {}
                outcome = (grade.get("correctness") if attempt["status"] == "ok" else attempt["status"]) or "ungraded"
                outcomes.append(outcome)
                group[arm][outcome] += 1
            group["paired"][" → ".join(outcomes)] += 1
    return {"independent_schedules": len(reports), "cases": groups,
            "interpretation": "Counts across independent first attempts, not confidence of a trading edge."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    if len(args.reports) < 2:
        parser.error("Provide at least two independent comparison reports.")
    print(json.dumps(summarize([json.loads(r.read_text(encoding="utf-8")) for r in args.reports]), indent=2))

"""Blind research-judgment review, independent of the mechanical verdict.

python -m benchmark.review prepare comparison.json cards.json
python -m benchmark.review score comparison.json cards.json
"""
import argparse
import hashlib
import json
import secrets
from pathlib import Path

from .cases import packet


RUBRIC = {
    "support": "Does the evidence available at decision time support the key claim? Identify its passage or input.",
    "challenge": "Is the alternative plausible and does the answer say what could distinguish it?",
    "limits": "Is the conclusion proportional to the sample, uncertainty and missing data?",
}


def fingerprint(case_id, run_id, answer):
    value = json.dumps([case_id, run_id, answer], sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(value).hexdigest()


def answers(report):
    for pair in report["agent_pairs"]:
        for arm in ("base", "candidate"):
            attempt = pair[arm]
            if attempt.get("answer") is not None and attempt.get("execution") == "live":
                card = fingerprint(pair["case_id"], attempt["run_id"], attempt["answer"])
                yield card, pair["case_id"], arm, attempt


def prepare(report):
    cards = []
    for card, case_id, _, attempt in answers(report):
        cards.append({"id": card, "case": review_packet(case_id), "answer": attempt["answer"],
                      "ratings": dict.fromkeys(RUBRIC), "note": ""})
    secrets.SystemRandom().shuffle(cards)
    return {"instructions": "Review without opening the comparison report. Use pass or fail for each criterion "
                            "and explain your judgment. Null means not reviewed.", "criteria": RUBRIC, "cards": cards}


def score(report, review):
    expected = {card: (case, arm, attempt) for card, case, arm, attempt in answers(report)}
    result = []
    seen = set()
    for item in review["cards"]:
        card = item["id"]
        if card in seen or card not in expected:
            raise ValueError("Duplicate or unknown card; use the original comparison.")
        seen.add(card)
        case, arm, attempt = expected[card]
        if item["answer"] != attempt["answer"] or item["case"] != review_packet(case):
            raise ValueError("Review input differs from the original case or answer.")
        ratings = item["ratings"]
        if set(ratings) != set(RUBRIC) or any(r not in ("pass", "fail", None) for r in ratings.values()):
            raise ValueError("Use pass, fail or null for each rubric criterion.")
        if any(r is not None for r in ratings.values()) and not str(item["note"]).strip():
            raise ValueError("A rating needs a review note.")
        verdict = ("fail" if "fail" in ratings.values() else "not_reviewed" if None in ratings.values() else "pass")
        result.append({"case": case, "arm": arm, "run_id": attempt["run_id"], "judgment": verdict,
                       "ratings": ratings, "review_note": item["note"], "mechanical_status": attempt["status"]})
    if seen != set(expected):
        raise ValueError("Review file is missing cards; leave unevaluated ratings null.")
    return {"results": result, "status": "not_run" if not result else "recorded"}


def review_packet(case_id):
    body = packet(case_id)
    if "training_through" in body:
        body["rows"] = [r for r in body["rows"] if r["date"] <= body["training_through"]]
    return body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "score"))
    parser.add_argument("report", type=Path)
    parser.add_argument("cards", type=Path)
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    if args.action == "prepare":
        with args.cards.open("x", encoding="utf-8") as file:
            json.dump(prepare(report), file, indent=2)
    else:
        print(json.dumps(score(report, json.loads(args.cards.read_text(encoding="utf-8"))), indent=2))


if __name__ == "__main__":
    main()

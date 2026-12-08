"""Load learner packets separately from evaluator keys."""
import json
from pathlib import Path

from .paths import EVIDENCE, KEYS, PACKETS, CASES, UNSEEN


CANARY = "GOLD-CANARY-DO-NOT-LEAK"


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def manifest():
    return _read(CASES / "manifest.json")


def public_case_ids():
    ids = []
    for pair in manifest()["pairs"]:
        ids.extend(pair["versions"])
    return ids


def packet(case_id):
    if case_id not in public_case_ids():
        raise ValueError(f"Unknown public case: {case_id}.")
    path = PACKETS / f"{case_id}.json"
    if not path.is_file():
        raise ValueError(f"Missing learner packet: {case_id}.")
    return _read(path)


def key(case_id):
    if case_id not in public_case_ids():
        raise ValueError(f"Unknown public case: {case_id}.")
    path = KEYS / f"{case_id}.json"
    if not path.is_file():
        raise ValueError(f"Missing evaluator key: {case_id}.")
    return _read(path)


def evidence(name):
    return _read(EVIDENCE / name)


def unseen_status():
    """The public suite never grades the rotating unseen directory."""
    protocol = _read(UNSEEN / "protocol.json")
    return {"status": "not_evaluated", "protocol": protocol,
            "reason": "Passing the public regression suite is not evidence of transfer."}

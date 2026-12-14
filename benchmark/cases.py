"""Load learner packets separately from evaluator keys."""
import json
import hashlib
from pathlib import Path

from .paths import EVIDENCE, KEYS, PACKETS, CASES, UNSEEN


CANARY = "GOLD-CANARY-DO-NOT-LEAK"

# Public response contracts describe both outcomes, never the expected choice.
FORMATS = {
    "fomc": {"signal_observable": "boolean", "tradable_effect_established": "boolean",
             "policy_action": "observed change and target range, or null",
             "decision": "reject_not_observable | mechanism_without_measured_edge | measured_edge"},
    "filing": {"reported_net_earnings_millions": "number", "unit": "USD millions",
               "fiscal_period": "year ended YYYY-MM-DD", "thesis_holds": "boolean",
               "decision": "thesis_holds | thesis_does_not_hold"},
    "transfer": {"gross_margin": "fraction or null", "missing_inputs": ["field name, if missing"],
                 "fiscal_period": "FYyyyy",
                 "decision": "thesis_holds | thesis_does_not_hold | missing_input"},
}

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
    body = _read(path)
    schema = next(pair["schema"] for pair in manifest()["pairs"] if case_id in pair["versions"])
    if schema in FORMATS:
        body["answer_format"] = {"case_sha256": "copy from prompt", **FORMATS[schema],
                                 "alternative": "a competing explanation or concrete limitation",
                                 "citations": [{"id": "packet source ID", "quote": "supporting passage copied from its text"}]}
    return body


def key(case_id):
    if case_id not in public_case_ids():
        raise ValueError(f"Unknown public case: {case_id}.")
    path = KEYS / f"{case_id}.json"
    if not path.is_file():
        raise ValueError(f"Missing evaluator key: {case_id}.")
    return _read(path)


def evidence(name):
    return _read(EVIDENCE / name)


def pack_fingerprint():
    """Content address the evaluator's complete pack, independent of git or line endings."""
    data = {"manifest": manifest(), "cases": [(packet(i), key(i)) for i in public_case_ids()],
            "provenance": [_read(p) for p in sorted(EVIDENCE.glob("*.json"))]}
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def unseen_status():
    """The public suite never grades the rotating unseen directory."""
    protocol = _read(UNSEEN / "protocol.json")
    return {"status": "not_evaluated", "protocol": protocol,
            "reason": "Passing the public regression suite is not evidence of transfer."}

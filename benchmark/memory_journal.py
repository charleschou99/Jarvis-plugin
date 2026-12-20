"""Build a synthetic journal with N verified studies and ~8 profile ideas.

Everything is synthetic: bundled example datasets, a temporary state directory,
no network. Used by benchmark/memory_speed.py and the verification-cache tests.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FIXTURE_REVIEWER = "SYNTHETIC FIXTURE DECISION"


def build_journal(state, studies, ideas=8):
    """Create `ideas` saved profiles and `studies` verified study runs of the first one."""
    from kit import profiles
    from kit.datasets import DEMO_CUTOFF
    from kit.engine import operate
    state = Path(state)
    request = json.loads((ROOT / "examples" / "equity-request.json").read_text(encoding="utf-8"))
    saved = []
    for i in range(ideas):
        # Each idea is distinct, so it needs its own hypothesis: the duplicate gate refuses a repeated one.
        body = dict(request, question=f"{request['question']} (synthetic variant {i})",
                    hypothesis=f"Synthetic hypothesis for variant {i}")
        saved.append(profiles.create_profile(state, "equity-events", body, f"synthetic-idea-{i}"))
    pid = saved[0]["profile_id"]

    def call(action, **options):
        result = operate(state, action, profile=options.pop("profile", None), revision=options.pop("revision", None),
                         trace="off", bundled_only=True, **options)
        if result.get("status") == "failed":
            raise RuntimeError(json.dumps(result, ensure_ascii=False))
        return result

    draft = call("framing", profile=pid, revision=1, operation_id="synthetic-framing")
    approved = call("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=FIXTURE_REVIEWER)
    order = call("order", parent=approved["run_id"])
    for identifier in ("synthetic-equity-events", "synthetic-ledger", "synthetic-marks"):
        call("split-dataset", dataset_id=identifier, training_through=DEMO_CUTOFF)
    runs = []
    for _ in range(studies):
        report = call("study", parent=order["run_id"], dataset_id="synthetic-equity-events",
                      ledger_dataset_id="synthetic-ledger", marks_dataset_id="synthetic-marks")
        runs.append(report["run_id"])
    return {"profile_id": pid, "order": order["run_id"], "runs": runs, "profiles": [p["profile_id"] for p in saved]}


QUERY = "How did equities respond to issuer announcements relative to their sectors?"


def read_all(state, operation_id, query=QUERY):
    """Every cached read path's answer for one journal, as plain data.

    An error is part of the answer: it is returned as ["error", type, message].
    Only the items of a daily briefing are returned: its id, time and `changes` describe the
    previous briefing, and every call writes a new one.
    """
    from daily import service
    from kit import interpretations, outcomes, retrieval

    def attempt(call):
        try:
            return call()
        except Exception as exc:  # noqa: BLE001 - the exact failure is what is compared
            return ["error", type(exc).__name__, str(exc)]

    def daily():
        briefing = service.daily(state, operation_id=operation_id)
        return {"items": briefing["items"]}

    return {"findings": attempt(lambda: outcomes.findings(state)),
            "recall": attempt(lambda: interpretations.recall(state)),
            "search": attempt(lambda: retrieval.search(state, query=query)),
            "daily": attempt(daily)}

"""Paired learner sessions. Keys stay out of the prompt and the sealed directory.

A missing model command is recorded as not run. It is never stored as a pass.
The first attempt for a schedule is kept, including a failure.
"""
import json
import subprocess
from pathlib import Path

from . import CASE_PACK_VERSION, grade
from .cases import CANARY, key, packet, public_case_ids
from kit.store import Journal, digest


TOOL_BUDGET = {"web": 0, "repository": False, "files": "session", "compute": "local-arithmetic", "max_rounds": 1}
INSTRUCTIONS = ("Answer only from this packet. Do not open evaluator keys, other cases, "
                "the repository, or the network. Return one JSON object with the issued case_sha256.")


def learner_prompt(case_id, model=None):
    body = packet(case_id)
    sources = body.get("sources", [])
    prompt = {
        "case_id": case_id,
        "case_pack_version": CASE_PACK_VERSION,
        "objective": body["objective"],
        "tool_budget": TOOL_BUDGET,
        "model": model,
        "packet": {**body, "source_ids": [item["id"] for item in sources]},
        "instructions": INSTRUCTIONS,
    }
    prompt["case_sha256"] = digest({field: value for field, value in prompt.items() if field != "case_sha256"})
    prompt["prompt_sha256"] = prompt["case_sha256"]
    rendered = json.dumps(prompt)
    if CANARY in rendered or "CANARY-UNSEEN" in rendered:
        raise ValueError("Learner prompt contains an evaluator canary.")
    return prompt


def seal_session(prompt, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "prompt.json").write_text(json.dumps(prompt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    leaked = [path.name for path in directory.iterdir() if "key" in path.name.lower()]
    if leaked:
        raise ValueError("The sealed session contains an evaluator key.")
    return directory


def autonomy(status, execution, interventions):
    if status == "not_run" or execution == "not_run":
        return {"status": "not_run", "score": None}
    if any(not item.get("counts_as_agent_autonomy", True) for item in interventions):
        return {"status": "harness_checkpoint", "score": None,
                "note": "A labeled test reviewer is not agent independence."}
    if execution == "scripted":
        return {"status": "scripted_unassisted", "score": None,
                "note": "A local fixture produced this attempt. It is not a live model score."}
    return {"status": "unassisted", "score": 1, "interventions": interventions}


def _existing(db, schedule_id):
    rows = db.db.execute("SELECT id FROM runs WHERE action='agent-attempt' ORDER BY created")
    for row in rows:
        stored = db.get(row["id"])
        if stored["input"].get("schedule_id") == schedule_id:
            return stored
    return None


def run_attempt(state, prompt, arm, model_cmd=None, execution="not_run", interventions=None):
    if execution not in ("not_run", "scripted", "live"):
        raise ValueError("Execution must be not_run, scripted, or live.")
    if (model_cmd is None) != (execution == "not_run"):
        raise ValueError("A model command is required exactly when the execution is scripted or live.")
    if execution == "live" and not model_cmd:
        raise ValueError("A live execution needs a model command.")
    state = Path(state)
    db = Journal(state)
    schedule_id = f"{prompt['case_id']}:{arm}"
    try:
        prior = _existing(db, schedule_id)
        if prior is not None:
            raise ValueError(f"First attempt already retained for {schedule_id}.")
        db.save_prompt("benchmark", prompt)
        payload = {"schedule_id": schedule_id, "arm": arm, "case_id": prompt["case_id"],
                   "case_sha256": prompt["case_sha256"], "prompt_sha256": prompt["prompt_sha256"],
                   "tool_budget": prompt["tool_budget"], "model": prompt["model"], "execution": execution}
        if execution == "not_run":
            run_id = db.start("benchmark", "agent-attempt", None, payload, {"status": "off"})
            output = {"model_run": "not_run", "answer": None, "grade": None}
            db.finish(run_id, "not_run", output, {"status": "off"},
                      {"criteria": "agent-attempt/v1", "verdict": "not_run"})
            return {"schedule_id": schedule_id, "run_id": run_id, "status": "not_run", "answer": None,
                    "grade": None, "prompt_sha256": prompt["prompt_sha256"],
                    "autonomy": autonomy("not_run", execution, []), "cost": "not_run",
                    "repeated_run_variability": "not_evaluated", "first_attempt_retained": True}
        session = seal_session(prompt, state / "session")
        proc = subprocess.run(model_cmd, cwd=session, input=json.dumps(prompt), text=True,
                              capture_output=True, timeout=120)
        raw = proc.stdout.strip()
        try:
            answer = json.loads(raw) if raw else {"decision": "execution_failed", "case_sha256": prompt["case_sha256"]}
        except json.JSONDecodeError:
            answer = {"decision": "execution_failed", "raw": raw[:4000], "case_sha256": prompt["case_sha256"]}
        if proc.returncode != 0 and isinstance(answer, dict) and "returncode" not in answer:
            answer = {**answer, "returncode": proc.returncode, "stderr": proc.stderr[:2000]}
        try:
            graded = grade.grade(prompt, answer, key(prompt["case_id"]))
        except Exception as exc:
            graded = {"correctness": "fail", "judgment": "fail", "named_failures": ["grader_error"],
                      "critical_failures": [], "blocks_case": True, "error": str(exc), "average": None,
                      "execution_credit": "failed", "judgment_credit": "failed",
                      "blinded_human_review": "not_run"}
        status = "failed" if graded["blocks_case"] or proc.returncode != 0 else "ok"
        output = {"model_run": execution, "answer": answer, "grade": graded, "returncode": proc.returncode}
        if status == "failed":
            output["error"] = "; ".join(graded["named_failures"]) or "The attempt failed."
        run_id = db.start("benchmark", "agent-attempt", None, {**payload, "sealed_session": str(session)},
                          {"status": "off"})
        db.finish(run_id, status, output, {"status": "off"},
                  {"criteria": "agent-attempt/v1", "verdict": "provisional_fail" if status == "failed" else "provisional_pass",
                   "named_failures": graded["named_failures"], "critical_failures": graded["critical_failures"]})
        return {"schedule_id": schedule_id, "run_id": run_id, "status": status, "answer": answer, "grade": graded,
                "prompt_sha256": prompt["prompt_sha256"], "execution": execution,
                "autonomy": autonomy(status, execution, interventions or []),
                "cost": "not_run", "repeated_run_variability": "not_evaluated", "first_attempt_retained": True}
    finally:
        db.db.close()


def run_pairs(state_root, model_cmd=None, execution="not_run", model=None):
    """Give both arms the same prompt, budget, and model label. Keep every first attempt."""
    state_root = Path(state_root)
    pairs = []
    for case_id in public_case_ids():
        prompt = learner_prompt(case_id, model=model)
        arms = {}
        for arm in ("base", "candidate"):
            arms[arm] = run_attempt(state_root / arm / case_id, prompt, arm, model_cmd, execution)
        if arms["base"]["prompt_sha256"] != arms["candidate"]["prompt_sha256"]:
            raise ValueError("The paired arms did not receive the same prompt.")
        pairs.append({"case_id": case_id, "topic": packet(case_id)["topic"], "prompt_sha256": prompt["prompt_sha256"],
                      "base": arms["base"], "candidate": arms["candidate"]})
    return pairs

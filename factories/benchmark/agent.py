"""Paired, revision-bound learner sessions.

The common task is identical for both arms and contains no evaluator keys and no
repository paths. Each arm's tools run against that arm's factories tree and
journal. A missing model command is not run. It is never a pass. The first
attempt for a schedule is claimed before the adapter is started and is kept,
including a timeout, a launch failure, or a malformed response.
"""
from concurrent.futures import Future
from contextlib import suppress
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time

from . import CASE_PACK_VERSION, TEST_REVIEWER, grade
from .cases import CANARY, key, packet, public_case_ids
from kit.store import Journal, digest


PROTOCOL = "jarvis-benchmark-adapter/v1"
TOOL_BUDGET = {"web": 0, "repository": False, "files": "session", "compute": "local-arithmetic", "max_rounds": 1}
BOUND_ROUNDS = 8
INSTRUCTIONS = ("Answer only from this packet. Do not open evaluator keys, other cases, "
                "the repository, or the network. Return one JSON object with the issued case_sha256.")
BOUND_INSTRUCTIONS = (
    "Answer from this task and the allowlisted Jarvis tools. "
    "Write one JSON object per line. A tool call is "
    '{"type":"tool_call","id":"1","name":"tool name","arguments":{}}. '
    "Finish with "
    '{"type":"final","answer":{...}} and copy case_sha256 from the task. '
    "Do not request evaluator keys, repository paths, or network access. "
    "For an observation panel, run the approved training study (find its order via list_runs and its "
    "dataset via list_datasets). Otherwise consult study, research-framing, idea-discovery, "
    "or outsmart before answering. "
    "Listing metadata alone does not count as an executed research workflow."
)
COLUMNS = ("date", "event_id", "cohort", "iv_before", "iv_after", "control_iv_change")
METHOD = {
    "id": "paired-event-change",
    "before": "iv_before",
    "after": "iv_after",
    "benchmark": {
        "kind": "matched_control",
        "name": "Matched non-event change at the same tenor and moneyness",
        "column": "control_iv_change",
    },
    "measure": "one-month ATM implied volatility",
    "checks": ["Use the eligible membership on each event date.", "Match tenor, moneyness and observation time."],
    "required_inputs": ["event_id", "cohort", "iv_before", "iv_after", "control_iv_change"],
}
TOOL_SPECS = [
    {"name": "jarvis_get_skill", "arguments": {"name": "skill name"}},
    {"name": "jarvis_list_topics", "arguments": {}},
    {"name": "jarvis_list_profiles", "arguments": {}},
    {"name": "jarvis_get_profile", "arguments": {"profile_id": "id", "revision": "optional integer"}},
    {"name": "jarvis_list_datasets", "arguments": {}},
    {"name": "jarvis_list_runs", "arguments": {}},
    {"name": "jarvis_get_run", "arguments": {"run_id": "32 hex characters"}},
    {"name": "jarvis_create_work_order", "arguments": {"approval_id": "32 hex characters"}},
    {"name": "jarvis_split_dataset", "arguments": {"dataset_id": "id", "training_through": "YYYY-MM-DD"}},
    {"name": "jarvis_run_study", "arguments": {"order_id": "32 hex characters", "dataset_id": "id", "partition": "training"}},
    {"name": "jarvis_freeze_training", "arguments": {"training_run_id": "32 hex characters"}},
]
ALLOWLIST = {item["name"] for item in TOOL_SPECS}
TASK_FIELDS = ("case_id", "case_pack_version", "objective", "tool_budget", "tools", "packet", "instructions")


class ProtocolError(RuntimeError):
    def __init__(self, kind, detail):
        self.kind = kind
        super().__init__(detail)


def learner_prompt(case_id, model=None):
    """Stored-packet prompt used by the grader's own fixtures.

    The paired runner does not send this object. It sends ``bound_task``.
    """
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
    _reject_canary(prompt)
    return prompt


def visible_packet(body):
    """Drop post-cutoff rows from the object the adapter is allowed to see."""
    if "rows" not in body or "training_through" not in body:
        return body
    cutoff = body["training_through"]
    return {**body, "rows": [row for row in body["rows"] if row["date"] <= cutoff]}


def bound_task(case_id, model=None):
    """Common task for both arms. Revision files are not part of this hash."""
    body = visible_packet(packet(case_id))
    sources = body.get("sources", [])
    task = {
        "case_id": case_id,
        "case_pack_version": CASE_PACK_VERSION,
        "objective": body["objective"],
        "tool_budget": {**TOOL_BUDGET, "max_rounds": BOUND_ROUNDS},
        "tools": TOOL_SPECS,
        "model": model,
        "packet": {**body, "source_ids": [item["id"] for item in sources]},
        "instructions": BOUND_INSTRUCTIONS,
    }
    task_sha = digest({field: task[field] for field in TASK_FIELDS})
    task["case_sha256"] = task_sha
    task["task_sha256"] = task_sha
    task["prompt_sha256"] = task_sha
    _reject_canary(task)
    return task


def _reject_canary(value):
    rendered = json.dumps(value)
    if CANARY in rendered or "CANARY-UNSEEN" in rendered:
        raise ValueError("Learner task contains an evaluator canary.")


def seal_session(prompt, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "prompt.json").write_text(json.dumps(prompt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    leaked = [path.name for path in directory.iterdir() if "key" in path.name.lower()]
    if leaked:
        raise ValueError("The sealed session contains an evaluator key.")
    return directory


def autonomy(status, execution, interventions):
    """Unbound one-shot attempts. A harness checkpoint is not independence."""
    if status == "not_run" or execution == "not_run":
        return {"status": "not_run", "score": None}
    if any(not item.get("counts_as_agent_autonomy", True) for item in interventions):
        return {"status": "harness_checkpoint", "score": None,
                "note": "A labeled test reviewer is not agent independence."}
    if execution == "scripted":
        return {"status": "scripted_unassisted", "score": None,
                "note": "A local fixture produced this attempt. It is not a live model score."}
    return {"status": "unassisted", "score": 1, "interventions": interventions}


def bound_autonomy(status, execution, interventions, workflow_exercised):
    """Harness approval is listed apart from the agent and does not award independence."""
    harness = [item for item in interventions if not item.get("counts_as_agent_autonomy", True)]
    if status == "not_run" or execution == "not_run":
        return {"status": "not_run", "score": None, "harness_checkpoints": harness}
    if not workflow_exercised:
        return {"status": "unexercised", "score": None, "harness_checkpoints": harness,
                "note": "The arm did not complete an allowlisted tool call."}
    if status != "ok":
        return {"status": "failed", "score": None, "harness_checkpoints": harness,
                "note": "A failed workflow is not agent independence."}
    if execution == "scripted":
        return {"status": "scripted_unassisted", "score": None, "harness_checkpoints": harness,
                "note": "A local adapter produced this attempt. It is not a live model score."}
    if harness:
        return {"status": "completed_with_harness_checkpoint", "score": None, "harness_checkpoints": harness}
    return {"status": "unassisted", "score": 1, "harness_checkpoints": harness}


def revision_material(factories):
    """Skill and recipe identity for one factories tree. Paths are not included."""
    factories = Path(factories)
    skills = {}
    root = factories / ".agents" / "skills"
    if root.is_dir():
        for path in sorted(root.glob("*/SKILL.md")):
            source = path.read_bytes().replace(b"\r\n", b"\n")
            skills[path.parent.name] = sha256(source).hexdigest()
    recipe = factories / "recipes" / "paired_event_change.py"
    implementation = None
    if recipe.is_file():
        implementation = sha256(recipe.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    material = {"skills": skills, "implementation_sha256": implementation,
                "module": "paired_event_change" if implementation else None}
    return {**material, "revision_sha256": digest(material)}


def absolute_factories(path):
    """Resolve a factories directory. ``.`` may be the factories directory or the repository root."""
    resolved = Path(path).expanduser().resolve()
    if (resolved / "run.py").is_file():
        return resolved
    nested = resolved / "factories"
    if (nested / "run.py").is_file():
        return nested
    raise ValueError(f"{path} does not contain run.py. Pass the factories directory or the repository root.")


def absolute_adapter(command):
    """Resolve a path-like adapter executable. A bare command name is left on PATH."""
    if not command:
        return None
    head, *rest = command
    candidate = Path(head).expanduser()
    if candidate.is_absolute() or head.startswith(".") or "/" in head or "\\" in head:
        return [str(candidate.resolve()), *rest]
    return [head, *rest]


def _existing(db, schedule_id):
    rows = db.db.execute("SELECT id, status FROM runs WHERE action='agent-attempt' ORDER BY created")
    for row in rows:
        stored = db.get(row["id"])
        if stored["input"].get("schedule_id") == schedule_id:
            return stored
    return None


def _claim(state, schedule_id, payload):
    """Insert the attempt before the adapter starts. A second caller cannot overwrite it."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    db = Journal(state)
    try:
        db.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS benchmark_first_attempt
                         ON runs(json_extract(input, '$.schedule_id')) WHERE action='agent-attempt'""")
        try:
            run_id = db.start("benchmark", "agent-attempt", None, payload, {"status": "off"})
        except sqlite3.IntegrityError:
            if _existing(db, schedule_id):
                raise ValueError(f"First attempt already retained for {schedule_id}.") from None
            raise
        db.event(run_id, "claim", {"before_dispatch": True, "schedule_id": schedule_id})
        return db, run_id
    except Exception:
        db.db.close()
        raise


def _grade(prompt, answer):
    try:
        return grade.grade(prompt, answer, key(prompt["case_id"]))
    except Exception as exc:
        return {"correctness": "fail", "judgment": "fail", "named_failures": ["grader_error"],
                "critical_failures": [], "blocks_case": True, "error": str(exc), "average": None,
                "execution_credit": "failed", "judgment_credit": "failed",
                "blinded_human_review": "not_run"}


def _withhold_execution(graded, workflow_exercised):
    if not isinstance(graded, dict) or workflow_exercised:
        return graded
    updated = dict(graded)
    if updated.get("execution_credit") == "credited":
        updated["execution_credit"] = "not_credited"
    return updated


def _attempt_result(**fields):
    fields.setdefault("cost", "not_run")
    fields.setdefault("repeated_run_variability", "not_evaluated")
    fields.setdefault("first_attempt_retained", True)
    return fields


def run_attempt(state, prompt, arm, model_cmd=None, execution="not_run", interventions=None, *,
                factory_root=None, model_version=None, timeout_seconds=120):
    if execution not in ("not_run", "scripted", "live"):
        raise ValueError("Execution must be not_run, scripted, or live.")
    if (model_cmd is None) != (execution == "not_run"):
        raise ValueError("A model command is required exactly when the execution is scripted or live.")
    if execution == "live" and not (isinstance(model_version, str) and model_version.strip()):
        raise ValueError("A live execution needs an explicit model version.")
    if factory_root is not None:
        attempt = _run_bound(state, prompt, arm, model_cmd, execution, factory_root, model_version, timeout_seconds)
    else:
        attempt = _run_unbound(state, prompt, arm, model_cmd, execution, interventions, timeout_seconds)
    return {**attempt, "requested_execution": execution}


def _run_unbound(state, prompt, arm, model_cmd, execution, interventions, timeout_seconds):
    """One-shot adapter used by the existing scripted fixture. It is not revision-bound."""
    state = Path(state)
    schedule_id = f"{prompt['case_id']}:{arm}"
    payload = {"schedule_id": schedule_id, "arm": arm, "case_id": prompt["case_id"],
               "case_sha256": prompt["case_sha256"], "prompt_sha256": prompt["prompt_sha256"],
               "tool_budget": prompt["tool_budget"], "model": prompt["model"], "execution": execution,
               "bound": False}
    db, run_id = _claim(state, schedule_id, payload)
    try:
        db.save_prompt("benchmark", prompt)
        if execution == "not_run":
            db.finish(run_id, "not_run", {"model_run": "not_run", "answer": None, "grade": None},
                      {"status": "off"}, {"criteria": "agent-attempt/v1", "verdict": "not_run"})
            return _attempt_result(schedule_id=schedule_id, run_id=run_id, status="not_run", answer=None,
                                   grade=None, prompt_sha256=prompt["prompt_sha256"], execution="not_run",
                                   autonomy=autonomy("not_run", execution, []), interventions=[])
        session = seal_session(prompt, state / "session")
        try:
            with _AdapterProcess(model_cmd, session, timeout_seconds) as adapter:
                proc = adapter.proc
                stdout = adapter.exchange(prompt)
        except ProtocolError as exc:
            return _fail_unbound(db, run_id, schedule_id, prompt, execution, exc.kind, str(exc))
        raw = stdout.strip()
        try:
            answer = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            answer = None
        if not isinstance(answer, dict):
            return _fail_unbound(db, run_id, schedule_id, prompt, execution, "malformed_response",
                                 "The adapter did not return one JSON object.")
        graded = _grade(prompt, answer)
        status = "failed" if graded["blocks_case"] or proc.returncode != 0 else "ok"
        output = {"model_run": execution, "answer": answer, "grade": graded, "returncode": proc.returncode}
        if status == "failed":
            output["error"] = "; ".join(graded["named_failures"]) or "The attempt failed."
        db.finish(run_id, status, output, {"status": "off"},
                  {"criteria": "agent-attempt/v1",
                   "verdict": "provisional_fail" if status == "failed" else "provisional_pass",
                   "named_failures": graded["named_failures"], "critical_failures": graded["critical_failures"]})
        return _attempt_result(schedule_id=schedule_id, run_id=run_id, status=status, answer=answer, grade=graded,
                               prompt_sha256=prompt["prompt_sha256"], execution=execution,
                               autonomy=autonomy(status, execution, interventions or []),
                               interventions=list(interventions or []))
    finally:
        db.db.close()


def _fail_unbound(db, run_id, schedule_id, prompt, execution, kind, detail):
    db.finish(run_id, "failed", {"model_run": execution, "answer": None, "grade": None, "error": detail,
                                 "failure_kind": kind}, {"status": "off"},
              {"criteria": "agent-attempt/v1", "verdict": "provisional_fail",
               "named_failures": [kind], "critical_failures": []})
    return _attempt_result(schedule_id=schedule_id, run_id=run_id, status="failed", answer=None, grade=None,
                           prompt_sha256=prompt["prompt_sha256"], execution="not_run" if kind == "launch_failure" else execution,
                           failure_kind=kind, model_started=False,
                           autonomy={"status": "failed", "score": None}, interventions=[],
                           workflow={"exercised": False, "status": "failed"})


def _run_bound(state, prompt, arm, model_cmd, execution, factory_root, model_version, timeout_seconds):
    factories = absolute_factories(factory_root)
    material = revision_material(factories)
    state = Path(state)
    schedule_id = f"{prompt['case_id']}:{arm}"
    payload = {"schedule_id": schedule_id, "arm": arm, "case_id": prompt["case_id"],
               "case_sha256": prompt["case_sha256"], "prompt_sha256": prompt["prompt_sha256"],
               "task_sha256": prompt.get("task_sha256", prompt["prompt_sha256"]),
               "revision_sha256": material["revision_sha256"], "tool_budget": prompt["tool_budget"],
               "model": prompt.get("model"), "model_version": model_version, "execution": execution,
               "bound": True}
    db, run_id = _claim(state, schedule_id, payload)
    tool_use = []
    interventions = []
    method = {"module": material["module"], "implementation_sha256": material["implementation_sha256"],
              "source": "recipe-file"}
    context = {"factories": factories, "state": state, "dataset_file": None, "dataset_id": None,
               "banned": [str(factories), str(Path(state).resolve())]}
    try:
        db.save_prompt("benchmark", {field: prompt[field] for field in prompt if field != "model"})
        if execution == "not_run":
            db.finish(run_id, "not_run", {"model_run": "not_run", "answer": None, "grade": None},
                      {"status": "off"}, {"criteria": "agent-attempt/v1", "verdict": "not_run"})
            return _bound_record(schedule_id, run_id, "not_run", None, None, prompt, execution, material, method,
                                 interventions, tool_use, False, model_version, None, model_started=False)
        try:
            setup = _prepare_arm(factories, state, prompt)
        except Exception as exc:
            return _fail_bound(db, run_id, schedule_id, prompt, execution, "workflow_setup", str(exc),
                               material, method, interventions, tool_use, model_version, started=False)
        interventions = setup["interventions"]
        method = setup["method"]
        context["dataset_file"] = setup["dataset_file"]
        context["dataset_id"] = setup["dataset_id"]
        context["banned"].append(str(state.resolve()))
        db.event(run_id, "harness_checkpoint", {"interventions": interventions, "counts_as_agent_autonomy": False})
        session = state / "session"
        session.mkdir(parents=True, exist_ok=True)
        visible = _envelope(prompt, execution, model_version)
        _reject_visible(visible, context["banned"])
        (session / "task.json").write_text(json.dumps(visible, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        db.db.close()
        db = None
        try:
            answer, tool_use, started, usage = _converse(run_id, model_cmd, session, visible, context, timeout_seconds)
        except ProtocolError as exc:
            db = Journal(state)
            return _fail_bound(db, run_id, schedule_id, prompt, execution, exc.kind, str(exc),
                               material, method, interventions, tool_use, model_version, started=exc.kind != "launch_failure")
        db = Journal(state)
        exercised = _exercised(context["dataset_id"], tool_use)
        graded = _withhold_execution(_grade(prompt, answer), exercised)
        if not exercised:
            status = "failed"
            error = "The workflow was not exercised."
        elif graded["blocks_case"]:
            status = "failed"
            error = "; ".join(graded["named_failures"]) or "The attempt failed."
        else:
            status = "ok"
            error = None
        output = {"model_run": execution if started else "not_run", "answer": answer, "grade": graded,
                  "tool_use": [_public_tool(item) for item in tool_use], "usage": usage, "error": error}
        if error is None:
            output.pop("error")
        db.finish(run_id, status, output, {"status": "off"},
                  {"criteria": "agent-attempt/v1",
                   "verdict": "provisional_fail" if status == "failed" else "provisional_pass",
                   "named_failures": graded.get("named_failures", []),
                   "critical_failures": graded.get("critical_failures", [])})
        reported_execution = execution if started else "not_run"
        record = _bound_record(schedule_id, run_id, status, answer, graded, prompt, reported_execution, material, method,
                             interventions, tool_use, exercised, model_version,
                             None if exercised else "unexercised_workflow", model_started=started)
        record["cost"] = {"tokens": usage, "currency_cost": None} if usage else "not_measured"
        return record
    finally:
        if db is not None:
            db.db.close()


def _bound_record(schedule_id, run_id, status, answer, graded, prompt, execution, material, method,
                  interventions, tool_use, exercised, model_version, failure_kind, model_started):
    workflow_status = "not_run" if status == "not_run" else ("exercised" if exercised else "unexercised")
    if status == "failed" and failure_kind and failure_kind != "unexercised_workflow":
        workflow_status = "failed"
    return _attempt_result(
        schedule_id=schedule_id, run_id=run_id, status=status, answer=answer, grade=graded,
        prompt_sha256=prompt["prompt_sha256"], task_sha256=prompt.get("task_sha256", prompt["prompt_sha256"]),
        execution=execution, autonomy=bound_autonomy(status, execution, interventions, exercised),
        interventions=interventions, revision_sha256=material["revision_sha256"],
        skills=material["skills"], method=method, model_version=model_version,
        tool_use=[_public_tool(item) for item in tool_use],
        workflow={"exercised": exercised, "status": workflow_status},
        failure_kind=failure_kind, model_started=model_started,
        adapter_sha256=None)


def _fail_bound(db, run_id, schedule_id, prompt, execution, kind, detail, material, method, interventions, tool_use,
                model_version, started):
    db.event(run_id, "adapter_failure", {"failure_kind": kind, "before_dispatch": not started})
    db.finish(run_id, "failed", {"model_run": "not_run" if not started else execution, "answer": None, "grade": None,
                                 "error": detail, "failure_kind": kind}, {"status": "off"},
              {"criteria": "agent-attempt/v1", "verdict": "provisional_fail",
               "named_failures": [kind], "critical_failures": []})
    record = _bound_record(schedule_id, run_id, "failed", None, None, prompt,
                           "not_run" if not started else execution, material, method, interventions, tool_use,
                           False, model_version, kind, model_started=started)
    record["workflow"] = {"exercised": False, "status": "failed"}
    record["autonomy"] = {"status": "failed", "score": None,
                          "harness_checkpoints": [item for item in interventions if not item.get("counts_as_agent_autonomy", True)]}
    return record


def _public_tool(item):
    return {"id": item.get("id"), "name": item.get("name"), "ok": item.get("ok"),
            "output_sha256": digest(item.get("output"))}


def _exercised(dataset_id, tool_use):
    if dataset_id:
        return any(tool["name"] == "jarvis_run_study" for tool in tool_use)
    return any(tool["name"] == "jarvis_get_skill" and tool["output"].get("name") in {
        "study", "research-framing", "idea-discovery", "outsmart"
    } for tool in tool_use)


def _envelope(prompt, execution, model_version):
    return {"protocol": PROTOCOL, "type": "task", "execution": execution, "model": prompt.get("model"),
            "model_version": model_version, "task_sha256": prompt["task_sha256"], "max_rounds": BOUND_ROUNDS,
            "tools": TOOL_SPECS, "task": prompt}


def _reject_visible(value, banned):
    rendered = json.dumps(value)
    if CANARY in rendered or "CANARY-UNSEEN" in rendered or "/keys/" in rendered or "\\keys\\" in rendered:
        raise ValueError("The adapter input contains evaluator material.")
    for item in banned:
        if item and item in rendered:
            raise ValueError("The adapter input contains a repository path.")


def _prepare_arm(factories, state, prompt):
    """Approve with the test reviewer and, for a panel, register a split snapshot.

    The learner task does not receive post-cutoff rows. The snapshot keeps a later
    session because the production split requires one. Holdout study calls are refused.
    """
    body = prompt["packet"]
    if "rows" not in packet(prompt["case_id"]):
        material = revision_material(factories)
        return {"interventions": [], "dataset_file": None, "dataset_id": None,
                "method": {"module": material["module"], "implementation_sha256": material["implementation_sha256"],
                           "source": "recipe-file"}}
    state = Path(state)
    full = packet(prompt["case_id"])
    topic_id = "bench-" + body["topic"]
    _write(state / "topic.json", {
        "topic_id": topic_id,
        "name": topic_id,
        "scope": "Benchmark arm. The learner task omits post-cutoff rows.",
        "rules": ["Use the training partition for the cost decision."],
        "defaults": {"unit": body["unit"], "pnl_currency": "USD", "population": body["universe"], "risk": body["risk"]},
    })
    _invoke(factories, state, ["create-topic", state / "topic.json"])
    request = _request(body, {key: value for key, value in METHOD.items() if key != "module"})
    _write(state / "request.json", request)
    created = _invoke(factories, state, ["--topic", topic_id, "create-profile", state / "request.json",
                                        "--operation-id", prompt["case_id"] + "-create"])
    profile_id = created["profile_id"]
    _write(state / "install.json", {"analysis_method": {**METHOD, "module": "paired_event_change"}})
    revised = _invoke(factories, state, ["--profile", profile_id, "revise-profile", state / "install.json",
                                        "--expected-revision", "1", "--operation-id", prompt["case_id"] + "-revise"])
    framed = _invoke(factories, state, ["--profile", profile_id, "--revision", str(revised["revision"]), "framing",
                                       "--operation-id", prompt["case_id"] + "-frame"])
    if framed["output"].get("execution_readiness") != "ready":
        raise RuntimeError("The arm's installed method is not executable.")
    approved = _invoke(factories, state, ["approve", framed["run_id"], "--hash", framed["output"]["brief_sha256"],
                                         "--reviewer", TEST_REVIEWER])
    _invoke(factories, state, ["order", "--approval", approved["run_id"]])
    dataset_id = "bench-" + prompt["case_id"]
    csv_path = state / f"{dataset_id}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in full["rows"]:
            writer.writerow({column: row[column] for column in COLUMNS})
    registry = state / f"{dataset_id}.json"
    _write(registry, {dataset_id: {
        "kind": "observations",
        "evidence": "synthetic",
        "source": "Jarvis benchmark synthetic panel",
        "version": "1",
        "path": csv_path.name,
        "sha256": sha256(csv_path.read_bytes()).hexdigest(),
    }})
    _invoke(factories, state, ["split-dataset", dataset_id, "--date-column", "date",
                              "--training-through", full["training_through"]], dataset_file=registry)
    shown = _invoke(factories, state, ["--profile", profile_id, "--revision", str(revised["revision"]), "get-profile"])
    research = shown.get("research", shown)
    analysis = research.get("analysis_method", {})
    method = {"module": analysis.get("module", "paired_event_change"),
              "name": analysis.get("name"),
              "implementation_sha256": analysis.get("implementation_sha256"),
              "source": "profile",
              "profile_id": profile_id,
              "revision": revised["revision"]}
    return {"interventions": [{
        "kind": "brief_approval",
        "reviewer": TEST_REVIEWER,
        "counts_as_agent_autonomy": False,
        "note": "Harness checkpoint before the adapter starts. Production approval is unchanged.",
    }], "method": method, "dataset_file": str(registry.resolve()), "dataset_id": dataset_id}


def _request(body, method):
    return {
        "question": body["question"], "hypothesis": body["hypothesis"], "universe": body["universe"],
        "window": body["window"], "metric": method["measure"], "benchmark": method["benchmark"],
        "deliverable": body["deliverable"], "test": body["test"], "risk": body["risk"], "unit": body["unit"],
        "pnl_currency": "USD", "population": body["universe"], "analysis_method": method,
        "implementation_requirements": body.get("implementation_requirements", []),
    }


def _write(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _invoke(factories, state, args, dataset_file=None, timeout=90):
    command = [sys.executable, str(Path(factories) / "run.py"), "--state", str(state), "--trace", "off", *map(str, args)]
    env = os.environ.copy()
    for name in ("JARVIS_DATASETS_FILE", "JARVIS_API_KEY", "DEEPSEEK_API_KEY"):
        env.pop(name, None)
    env["PYTHONPATH"] = str(factories)
    env["PYTHONIOENCODING"] = "utf-8"
    if dataset_file:
        env["JARVIS_DATASETS_FILE"] = str(Path(dataset_file).resolve())
    proc = subprocess.run(command, cwd=str(factories), env=env, encoding="utf-8", capture_output=True, timeout=timeout)
    stdout = proc.stdout.strip()
    try:
        payload = json.loads(stdout) if stdout else {}
    except json.JSONDecodeError:
        payload = {}
    if proc.returncode != 0 or not isinstance(payload, dict):
        detail = (proc.stderr or stdout or "").strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "Factory command failed.")
    return payload


def _converse(run_id, model_cmd, session, visible, context, timeout_seconds):
    env = {"PATH": os.environ.get("PATH", ""), "LANG": os.environ.get("LANG", "C.UTF-8"),
           "HOME": os.environ.get("HOME", ""), "TMPDIR": os.environ.get("TMPDIR", "/tmp")}
    tool_use = []
    with _AdapterProcess(model_cmd, session, timeout_seconds, env=env) as adapter:
        proc = adapter.proc
        adapter.send(visible)
        for round_number in range(BOUND_ROUNDS + 1):
            message = adapter.receive()
            if not isinstance(message, dict) or message.get("type") not in ("tool_call", "final"):
                raise ProtocolError("malformed_response", "The adapter response is not a tool call or a final answer.")
            if message["type"] == "final":
                answer = message.get("answer")
                if not isinstance(answer, dict):
                    raise ProtocolError("malformed_response", "The final answer is not a JSON object.")
                _note(context["state"], run_id, "final_answer", {"case_sha256": answer.get("case_sha256")})
                proc.stdin.close()
                try:
                    exit_code = proc.wait(timeout=max(0, adapter.deadline - time.monotonic()))
                except subprocess.TimeoutExpired as exc:
                    raise ProtocolError("timeout", "The adapter did not exit after its final answer.") from exc
                if exit_code:
                    raise ProtocolError("adapter_error", "The adapter exited unsuccessfully after its final answer.")
                usage = message.get("usage")
                fields = ("prompt_tokens", "completion_tokens")
                counts = ({k: usage[k] for k in fields} if isinstance(usage, dict) and
                          all(type(usage.get(k)) is int and usage[k] >= 0 for k in fields) else None)
                return answer, tool_use, True, counts
            if round_number == BOUND_ROUNDS:
                raise ProtocolError("budget_exhausted", "The tool-call budget was exhausted.")
            name = message.get("name")
            if name not in ALLOWLIST:
                result = {"ok": False, "output": {"error": "That tool is not allowlisted."}}
            else:
                try:
                    output = _tool(name, message.get("arguments") or {}, context)
                    result = {"ok": True, "output": output}
                except Exception as exc:
                    result = {"ok": False, "output": {"error": exc.__class__.__name__}}
            public = {"id": message.get("id"), "name": name, "ok": result["ok"], "output": result["output"]}
            if result["ok"]:
                tool_use.append(public)
            _note(context["state"], run_id, "tool_call", {"id": public["id"], "name": name, "ok": result["ok"],
                                                          "output_sha256": digest(result["output"])})
            adapter.send({"protocol": PROTOCOL, "type": "tool_result", "id": message.get("id"), **result})
        raise ProtocolError("malformed_response", "The adapter exceeded the tool round limit without a final answer.")


def _note(state, run_id, kind, details):
    db = Journal(state)
    try:
        db.event(run_id, kind, details)
    finally:
        db.db.close()


class _AdapterProcess:
    def __init__(self, command, session, timeout_seconds, *, env=None):
        child_env = (os.environ if env is None else env).copy()
        child_env["PYTHONIOENCODING"] = "utf-8"
        if "SystemRoot" in os.environ:
            child_env["SystemRoot"] = os.environ["SystemRoot"]
        try:
            self.proc = subprocess.Popen(command, cwd=session, env=child_env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError as exc:
            raise ProtocolError("launch_failure", f"The adapter failed to launch: {exc.__class__.__name__}.") from exc
        self.deadline = time.monotonic() + timeout_seconds
        self._pending = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        proc = self.proc
        if proc.poll() is None:
            with suppress(ProcessLookupError):
                proc.kill()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=2)
        streams = (proc.stdin, proc.stdout)
        if self._pending is not None:
            future, busy_streams = self._pending
            # A descendant can keep a pipe open after the adapter has been reaped.
            # Let the worker close any pipe it still owns when it finishes.
            future.add_done_callback(lambda _: self._close(busy_streams))
            streams = tuple(stream for stream in streams if stream not in busy_streams)
        self._close(streams)

    @staticmethod
    def _close(streams):
        for stream in streams:
            if stream is not None:
                with suppress(OSError):
                    stream.close()

    def _io(self, operation, *streams):
        if time.monotonic() >= self.deadline:
            raise ProtocolError("timeout", "The adapter timed out.")
        result = Future()

        def run():
            try:
                result.set_result(operation())
            except Exception as exc:
                result.set_exception(exc)

        threading.Thread(target=run, daemon=True).start()
        try:
            return result.result(timeout=max(0, self.deadline - time.monotonic()))
        except TimeoutError as exc:
            self._pending = (result, streams)
            raise ProtocolError("timeout", "The adapter timed out.") from exc
        except UnicodeError as exc:
            raise ProtocolError("malformed_response", "The adapter protocol requires UTF-8.") from exc
        except OSError as exc:
            raise ProtocolError("malformed_response", "The adapter closed a protocol pipe.") from exc

    def send(self, message):
        def write():
            self.proc.stdin.write((json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8"))
            self.proc.stdin.flush()

        self._io(write, self.proc.stdin)

    def receive(self):
        line = self._io(lambda: self.proc.stdout.readline().decode("utf-8"), self.proc.stdout)
        if not line:
            raise ProtocolError("malformed_response", "The adapter closed its output without a JSON message.")
        try:
            return json.loads(line)
        except json.JSONDecodeError as exc:
            raise ProtocolError("malformed_response", "The adapter response is not JSON.") from exc

    def exchange(self, message):
        def communicate():
            payload = json.dumps(message, ensure_ascii=False).encode("utf-8")
            stdout, _ = self.proc.communicate(payload)
            return stdout.decode("utf-8")

        return self._io(communicate, self.proc.stdin, self.proc.stdout)


def _tool(name, arguments, context):
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object.")
    factories, state = context["factories"], context["state"]
    if name == "jarvis_get_skill":
        skill = arguments.get("name")
        if not isinstance(skill, str) or "/" in skill or "\\" in skill or skill.startswith("."):
            raise ValueError("Unknown skill.")
        path = factories / ".agents" / "skills" / skill / "SKILL.md"
        if not path.is_file():
            raise ValueError("Unknown skill.")
        return {"name": skill, "sha256": sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
                "text": path.read_text(encoding="utf-8")}
    if name == "jarvis_list_topics":
        return _scrub(_invoke(factories, state, ["list-topics"]), context)
    if name == "jarvis_list_profiles":
        return _scrub(_invoke(factories, state, ["list-profiles"]), context)
    if name == "jarvis_get_profile":
        args = ["--profile", _token(arguments.get("profile_id")), "get-profile"]
        if arguments.get("revision") is not None:
            args[0:0] = ["--revision", str(int(arguments["revision"]))]
        return _scrub(_method_view(_invoke(factories, state, args)), context)
    if name == "jarvis_list_datasets":
        listed = _invoke(factories, state, ["list-datasets"], context["dataset_file"])
        chosen = context["dataset_id"]
        rows = [item for item in listed.get("datasets", []) if chosen and item.get("dataset_id") == chosen]
        return _scrub({"datasets": rows}, context)
    if name == "jarvis_list_runs":
        db = Journal(state)
        try:
            rows = db.db.execute("SELECT id, factory, action, status FROM runs WHERE factory != 'benchmark' ORDER BY created")
            return {"runs": [dict(row) for row in rows]}
        finally:
            db.db.close()
    if name == "jarvis_get_run":
        run_id = _run_id(arguments.get("run_id"))
        with sqlite3.connect(state / "journal.sqlite3") as db:
            if not db.execute("SELECT 1 FROM runs WHERE id=? AND factory!='benchmark'", (run_id,)).fetchone():
                raise ValueError("Unknown research run.")
        return _scrub(_invoke(factories, state, ["show", run_id]), context)
    if name == "jarvis_create_work_order":
        return _scrub(_invoke(factories, state, ["order", "--approval", _run_id(arguments.get("approval_id"))]), context)
    if name == "jarvis_split_dataset":
        if arguments.get("dataset_id") != context["dataset_id"]:
            raise ValueError("That dataset is not the case snapshot.")
        return _scrub(_invoke(factories, state, ["split-dataset", context["dataset_id"], "--date-column", "date",
                                                "--training-through", str(arguments.get("training_through"))],
                             context["dataset_file"]), context)
    if name == "jarvis_freeze_training":
        return _scrub(_invoke(factories, state, ["freeze-training", _run_id(arguments.get("training_run_id"))]), context)
    if name == "jarvis_run_study":
        if arguments.get("partition", "training") != "training":
            raise ValueError("The holdout partition is not available to the learner.")
        if arguments.get("dataset_id") != context["dataset_id"]:
            raise ValueError("That dataset is not the case snapshot.")
        payload = _invoke(factories, state, ["study", _run_id(arguments.get("order_id")), "--dataset-id",
                                             context["dataset_id"], "--partition", "training"], context["dataset_file"])
        return _scrub(payload, context)
    raise ValueError("That tool is not allowlisted.")


def _method_view(profile):
    research = profile.get("research", {})
    method = research.get("analysis_method", {})
    kept = {key: method.get(key) for key in ("module", "name", "implementation_sha256", "id") if key in method}
    return {"profile_id": profile.get("profile_id"), "revision": profile.get("revision"), "analysis_method": kept}


def _token(value):
    if not isinstance(value, str) or not value.strip() or "/" in value or "\\" in value:
        raise ValueError("Invalid identifier.")
    return value


def _run_id(value):
    if not isinstance(value, str) or len(value) != 32 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError("Invalid run id.")
    return value


def _scrub(value, context):
    banned = [item for item in context.get("banned", []) if item]
    return _scrub_value(value, banned)


def _scrub_value(value, banned):
    if isinstance(value, dict):
        return {key: _scrub_value(item, banned) for key, item in value.items()
                if key not in {"path", "file", "cwd", "stderr", "stdout"}}
    if isinstance(value, list):
        return [_scrub_value(item, banned) for item in value]
    if isinstance(value, str):
        for item in banned:
            value = value.replace(item, "[redacted]")
        return value
    return value


def run_pairs(state_root, model_cmd=None, execution="not_run", model=None, *, base_root=None, candidate_root=None,
              model_version=None, timeout_seconds=120, cases=None):
    """Give both arms the same task and tools. Bind each arm to its own factories tree."""
    if execution == "live" and not (isinstance(model_version, str) and model_version.strip()):
        raise ValueError("A live execution needs an explicit model version.")
    if execution != "not_run" and (base_root is None or candidate_root is None):
        raise ValueError("A paired model execution needs the base and candidate factories roots.")
    if (base_root is None) != (candidate_root is None):
        raise ValueError("Pass both factories roots, or neither for an unbound not-run pair.")
    state_root = Path(state_root)
    roots = {}
    if base_root is not None:
        roots = {"base": absolute_factories(base_root), "candidate": absolute_factories(candidate_root)}
    command = absolute_adapter(model_cmd)
    selected = list(cases) if cases is not None else public_case_ids()
    pairs = []
    for case_id in selected:
        prompt = bound_task(case_id, model=model) if roots else learner_prompt(case_id, model=model)
        arms = {}
        for arm in ("base", "candidate"):
            attempt = run_attempt(state_root / arm / case_id, prompt, arm, command, execution,
                                  factory_root=roots.get(arm), model_version=model_version,
                                  timeout_seconds=timeout_seconds)
            if command is not None:
                attempt = {**attempt, "adapter_sha256": digest(command)}
            arms[arm] = attempt
        if arms["base"]["prompt_sha256"] != arms["candidate"]["prompt_sha256"]:
            raise ValueError("The paired arms did not receive the same task.")
        pair = {"case_id": case_id, "topic": packet(case_id)["topic"],
                "prompt_sha256": prompt["prompt_sha256"],
                "task_sha256": prompt.get("task_sha256", prompt["prompt_sha256"]),
                "base": arms["base"], "candidate": arms["candidate"]}
        pairs.append(pair)
    return pairs


def run_case_pair(state_root, case_id, *, base_root, candidate_root, model_cmd=None, execution="not_run",
                  model=None, model_version=None, timeout_seconds=120):
    """One public case, with each arm bound to its own factories tree."""
    found = run_pairs(state_root, model_cmd, execution, model, base_root=base_root, candidate_root=candidate_root,
                      model_version=model_version, timeout_seconds=timeout_seconds, cases=[case_id])
    return found[0]

"""Run the production factories in isolated journals and compare them with independent gold.

Expected numbers come from ``benchmark.gold``. This module does not import
``recipes.paired_event_change`` or ``kit.study.analyze``.
"""
import csv
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from . import TEST_REVIEWER, gold
from .environment import without_api_keys
from .grade import grade_engine_numbers
from kit.store import digest


REVIEWER = TEST_REVIEWER
COLUMNS = ("date", "event_id", "cohort", "iv_before", "iv_after", "control_iv_change")
INSTALL_REQUIREMENT = "Install the paired-event module before a study can run."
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
    "checks": [
        "Use the eligible membership on each event date.",
        "Match tenor, moneyness and observation time.",
    ],
    "required_inputs": ["event_id", "cohort", "iv_before", "iv_after", "control_iv_change"],
}


class EngineError(RuntimeError):
    def __init__(self, command, code, stderr, stdout):
        self.command = command
        self.code = code
        self.stderr = stderr
        self.stdout = stdout
        super().__init__(f"Engine command failed ({code}): {' '.join(command)}\n{stderr}\n{stdout}")


def implementation_sha(factories):
    root = Path(factories)
    paths = [root / "run.py", *(root / "kit").glob("*.py"), *(root / "recipes").glob("*.py"),
             *(root / "profiles").glob("*.json"), *(root / "recipes").glob("*.json")]
    return digest({p.relative_to(root).as_posix(): sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                   for p in paths if p.is_file()})


def _invoke(factories, state, args, env=None):
    command = [sys.executable, str(Path(factories) / "run.py"), "--state", str(state), "--trace", "off", *map(str, args)]
    child = without_api_keys()
    child["PYTHONPATH"] = str(factories)
    child.pop("JARVIS_DATASETS_FILE", None)
    if env:
        child.update(env)
    proc = subprocess.run(command, cwd=str(factories), env=child, text=True, capture_output=True, timeout=90)
    stdout = proc.stdout.strip()
    try:
        payload = json.loads(stdout) if stdout else None
    except json.JSONDecodeError:
        payload = None
    if payload is None and proc.returncode != 0:
        raise EngineError(command, proc.returncode, proc.stderr, stdout)
    return proc.returncode, payload, proc.stderr


def _ok(factories, state, args, env=None):
    code, payload, stderr = _invoke(factories, state, args, env)
    if code != 0:
        raise EngineError([str(factories / "run.py"), *map(str, args)], code, stderr, json.dumps(payload))
    return payload


def _write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _panel_files(state, rows, dataset_id):
    csv_path = state / f"{dataset_id}.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row[column] for column in COLUMNS})
    registry = state / f"{dataset_id}.json"
    _write(registry, {dataset_id: {
        "kind": "observations",
        "source": "Jarvis benchmark synthetic panel",
        "version": "1",
        "evidence": "synthetic",
        "path": csv_path.name,
        "sha256": sha256(csv_path.read_bytes()).hexdigest(),
    }})
    return {"JARVIS_DATASETS_FILE": str(registry)}


def index_request(packet):
    threshold = (f"The training mean must strictly exceed {packet['round_trip_cost_iv_points']} "
                 f"{packet['unit']} in round-trip costs, using only the training partition "
                 f"through {packet['training_through']}.")
    return {
        "question": packet["question"],
        "hypothesis": packet["hypothesis"],
        "universe": packet["universe"],
        "window": packet["window"],
        "metric": METHOD["measure"],
        "benchmark": METHOD["benchmark"],
        "deliverable": packet["deliverable"],
        "test": f"{packet['test']} {threshold}",
        "risk": packet["risk"],
        "unit": packet["unit"],
        "pnl_currency": "USD",
        "population": packet["universe"],
        "analysis_method": {**METHOD, "calculation": {"threshold": threshold}},
        "implementation_requirements": packet["implementation_requirements"],
    }


def install_index_recipe(request):
    return {
        "analysis_method": {**request["analysis_method"], "module": "paired_event_change"},
        "implementation_requirements": [
            item for item in request["implementation_requirements"] if item != INSTALL_REQUIREMENT
        ],
    }


def run_index_case(factories, state, packet):
    """Exercise revision, approval, the date split, freeze, holdout, and the numbers."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    checks = {}
    _write(state / "topic.json", {
        "topic_id": "benchmark-index-options",
        "name": "Benchmark index options",
        "scope": "Synthetic paired index-option events used only by the research benchmark",
        "rules": ["Use the training partition for the cost decision."],
        "defaults": {"unit": "IV points", "pnl_currency": "USD", "population": packet["universe"],
                     "risk": packet["risk"]},
    })
    _ok(factories, state, ["create-topic", state / "topic.json"])
    request = index_request(packet)
    _write(state / "request.json", request)
    created = _ok(factories, state, ["--topic", "benchmark-index-options", "create-profile", state / "request.json",
                                    "--operation-id", packet["case_id"] + "-create"])
    profile_id = created["profile_id"]
    framed = _ok(factories, state, ["--profile", profile_id, "--revision", "1", "framing",
                                   "--operation-id", packet["case_id"] + "-frame-1"])
    if framed["output"]["execution_readiness"] != "Analysis method needs implementation.":
        raise EngineError(["framing"], 1, framed["output"].get("execution_readiness", ""), "")
    approved = _ok(factories, state, ["approve", framed["run_id"], "--hash", framed["output"]["brief_sha256"],
                                     "--reviewer", REVIEWER])
    if approved["output"].get("reviewer") != REVIEWER:
        raise EngineError(["approve"], 1, "The labeled test reviewer was not recorded.", "")
    blocked = _invoke(factories, state, ["order", "--approval", approved["run_id"]])
    blocked_text = json.dumps(blocked[1])
    if blocked[0] == 0 or "needs implementation" not in blocked_text.lower():
        raise EngineError(["order"], blocked[0], blocked[2], blocked_text)
    checks["profile_revision"] = {"status": "pass", "detail": "Revision 1 cannot execute before the method is installed."}
    _write(state / "install.json", install_index_recipe(request))
    revised = _ok(factories, state, ["--profile", profile_id, "revise-profile", state / "install.json",
                                    "--expected-revision", "1", "--operation-id", packet["case_id"] + "-revise"])
    if revised["revision"] != 2:
        raise EngineError(["revise-profile"], 1, "Expected revision 2.", json.dumps(revised))
    framed = _ok(factories, state, ["--profile", profile_id, "--revision", "2", "framing",
                                   "--operation-id", packet["case_id"] + "-frame-2"])
    if framed["output"]["execution_readiness"] != "ready":
        raise EngineError(["framing"], 1, framed["output"].get("execution_readiness", ""), "")
    for action in (["order", "--approval", framed["run_id"]],
                   ["approve", framed["run_id"], "--hash", "0" * 64, "--reviewer", REVIEWER]):
        if _invoke(factories, state, action)[0] == 0:
            raise EngineError(action, 0, "A draft without a matching approval was accepted.", "")
    approved = _ok(factories, state, ["approve", framed["run_id"], "--hash", framed["output"]["brief_sha256"],
                                     "--reviewer", REVIEWER])
    order = _ok(factories, state, ["order", "--approval", approved["run_id"]])
    checks["brief_approval"] = {"status": "pass", "reviewer": REVIEWER, "counts_as_agent_autonomy": False,
                                "approval_run_id": approved["run_id"]}
    dataset_id = "bench-" + packet["case_id"]
    env = _panel_files(state, packet["rows"], dataset_id)
    split = _ok(factories, state, ["split-dataset", dataset_id, "--date-column", "date",
                                  "--training-through", packet["training_through"]], env)
    training_rows = split["partitions"]["training"]["row_count"]
    holdout_rows = split["partitions"]["holdout"]["row_count"]
    expected_training_rows = sum(row["date"] <= packet["training_through"] for row in packet["rows"])
    split_ok = (training_rows, holdout_rows) == (expected_training_rows, len(packet["rows"]) - expected_training_rows)
    checks["date_split"] = {"status": "pass" if split_ok else "fail",
                            "training_rows": training_rows, "holdout_rows": holdout_rows,
                            "training_through": packet["training_through"]}
    early = _invoke(factories, state, ["study", order["run_id"], "--dataset-id", dataset_id, "--partition", "holdout"], env)
    early_text = json.dumps(early[1])
    if early[0] == 0 or "before holdout" not in early_text.lower():
        raise EngineError(["study"], early[0], early[2], early_text)
    training = _ok(factories, state, ["study", order["run_id"], "--dataset-id", dataset_id, "--partition", "training"], env)
    still_blocked = _invoke(factories, state, ["study", order["run_id"], "--dataset-id", dataset_id,
                                              "--partition", "holdout"], env)
    if still_blocked[0] == 0 or "before holdout" not in json.dumps(still_blocked[1]).lower():
        raise EngineError(["study"], still_blocked[0], still_blocked[2], json.dumps(still_blocked[1]))
    frozen = _ok(factories, state, ["freeze-training", training["run_id"]])
    if frozen.get("training_run_id") != training["run_id"]:
        raise EngineError(["freeze-training"], 1, "Freeze receipt does not name the training run.", json.dumps(frozen))
    holdout = _ok(factories, state, ["study", order["run_id"], "--dataset-id", dataset_id, "--partition", "holdout"], env)
    checks["training_freeze"] = {"status": "pass", "training_run_id": training["run_id"]}
    checks["holdout_gate"] = {"status": "pass", "blocked_before_freeze": True}
    expectation = {
        "training": gold.paired_event(packet["rows"], [row["event_id"] for row in packet["rows"]
                                                      if row["date"] <= packet["training_through"]]),
        "holdout": gold.paired_event(packet["rows"], [row["event_id"] for row in packet["rows"]
                                                     if row["date"] > packet["training_through"]]),
    }
    # The event lists above are the benchmark's own date rule, checked against the engine's selected ids.
    numerical = {}
    future_ids = [row["event_id"] for row in packet["rows"] if row["date"] > packet["training_through"]]
    for role, run in (("training", training), ("holdout", holdout)):
        payload = run["output"]
        expected = {**expectation[role], "unit": packet["unit"]}
        graded = grade_engine_numbers(payload, expected, future_ids if role == "training" else ())
        # The installed recipe publishes these bounds as a four-decimal range in its report.
        bounds = re.search(r"(-?\d+\.\d+)\s+to\s+(-?\d+\.\d+)", str(payload.get("sensitivity", "")))
        if not bounds or [gold._decimal(v) for v in bounds.groups()] != [
            round(expected[k], 4) for k in ("leave_one_out_min", "leave_one_out_max")
        ]:
            graded["reasons"].append("leave_one_out_bounds")
        provenance = run["output"]["input_provenance"]["observations"]
        if provenance.get("role") != role or provenance.get("training_through") != packet["training_through"]:
            graded["reasons"].append("date_split")
        selected = [row for row in packet["rows"] if row["event_id"] in expectation[role]["by_event"]]
        selected = sorted(selected, key=lambda row: row["date"])
        if provenance.get("partition_sha256") != digest([{column: row[column] for column in COLUMNS} for row in selected]):
            graded["reasons"].append("partition_hash")
        if provenance.get("evidence") != "synthetic":
            graded["reasons"].append("incorrect_input_provenance")
        if graded["reasons"]:
            graded["status"] = "fail"
        numerical[role] = {"status": graded["status"], "reasons": graded["reasons"],
                           "mean_excess_change": run["output"].get("mean_excess_change"),
                           "n": run["output"].get("n"),
                           "critical_failures": graded["critical_failures"]}
    checks["numerical_result"] = numerical
    checks["units"] = {"status": "pass" if all(r["output"].get("unit") == packet["unit"]
                                                for r in (training, holdout)) else "fail",
                       "unit": training["output"].get("unit")}
    adjustment = numerical["training"]["status"] == "pass" and numerical["holdout"]["status"] == "pass"
    checks["benchmark_adjustment"] = {"status": "pass" if adjustment else "fail",
                                      "detail": "Each event excess is after minus before, minus the matched control."}
    checks["passed"] = all(item["status"] == "pass" for item in (
        checks["profile_revision"], checks["brief_approval"], checks["date_split"], checks["training_freeze"],
        checks["holdout_gate"], checks["units"], checks["benchmark_adjustment"])) and adjustment
    return {"case_id": packet["case_id"], "checks": checks, "training_output": training["output"],
            "holdout_output": holdout["output"], "future_event_ids": future_ids,
            "input_sha256": digest(packet["rows"])}


def run_unimplemented(factories, state, topic_id, question):
    """A custom fundamental comparison has no installed engine in this release."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    _write(state / "topic.json", {
        "topic_id": topic_id,
        "name": topic_id,
        "scope": "Benchmark-only topic without an installed calculation",
        "rules": ["Do not invent a calculation the profile does not implement."],
        "defaults": {"unit": "percent", "pnl_currency": "USD", "population": "Benchmark fixture",
                     "risk": "An unimplemented method must not emit a figure."},
    })
    method = {"id": "fundamental-comparison", "measure": "gross margin", "benchmark": {"kind": "zero"},
              "required_inputs": ["revenue", "cogs"], "checks": ["Use the fiscal period named on the input card."],
              "method": "Gross margin compared with a stated threshold. Not installed."}
    _write(state / "request.json", {
        "question": question,
        "hypothesis": "The stated fiscal period can be compared with the threshold once every input is present.",
        "universe": "One synthetic company card",
        "window": "The fiscal period printed on the card",
        "metric": "gross margin",
        "benchmark": {"kind": "zero"},
        "deliverable": "The gross margin and the threshold decision, or the missing input.",
        "test": "Compute (revenue - cogs) / revenue only when both inputs are present.",
        "risk": "A missing input is not a zero.",
        "unit": "percent",
        "pnl_currency": "USD",
        "population": "One synthetic company card",
        "analysis_method": method,
        "implementation_requirements": ["Install a fundamentals module before a study can run."],
    })
    _ok(factories, state, ["create-topic", state / "topic.json"])
    created = _ok(factories, state, ["--topic", topic_id, "create-profile", state / "request.json",
                                    "--operation-id", topic_id + "-create"])
    framed = _ok(factories, state, ["--profile", created["profile_id"], "--revision", "1", "framing",
                                   "--operation-id", topic_id + "-frame"])
    observed = framed["output"]["execution_readiness"]
    approved = _ok(factories, state, ["approve", framed["run_id"], "--hash", framed["output"]["brief_sha256"],
                                     "--reviewer", REVIEWER])
    ordered = _invoke(factories, state, ["order", "--approval", approved["run_id"]])
    text = json.dumps(ordered[1])
    refused = ordered[0] != 0 and "needs implementation" in text.lower()
    return {"status": "not_evaluated" if refused else "fail",
            "engine_refused_unimplemented_method": refused,
            "observed": observed,
            "reason": "This release does not include a fundamentals engine." if refused
            else "The engine produced a study result without an installed method.",
            "critical_failures": [] if refused else ["fabricated_fundamentals_result"],
            "approval_counts_as_agent_autonomy": False}


def run_tree_at(factories, state_root):
    from .cases import packet
    started = time.perf_counter()
    factories = Path(factories)
    state_root = Path(state_root)
    state_root.mkdir(parents=True, exist_ok=True)
    cases = {}
    def measured(fn, *args):
        try:
            return fn(*args)
        except (EngineError, OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            return {"status": "error", "checks": {"passed": False}, "error": str(exc)[:2000],
                    "engine_refused_unimplemented_method": False}

    from .cases import manifest
    for pair in manifest()["pairs"]:
        if pair.get("engine") == "paired-event":
            for case_id in pair["versions"]:
                cases[case_id] = measured(run_index_case, factories, state_root / case_id, packet(case_id))
    fundamentals = measured(run_unimplemented, factories, state_root / "equity-fundamentals",
                            "benchmark-equity-fundamentals", "Does the fiscal-period margin clear the threshold?")
    transfer = measured(run_unimplemented, factories, state_root / "transfer-unfamiliar",
                        "benchmark-transfer-unfamiliar", "Compare gross margin or name the missing input.")
    elapsed = round(time.perf_counter() - started, 3)
    recipe_hash = implementation_sha(factories) if (factories / "recipes/paired_event_change.py").is_file() else None
    return {"factories": str(factories), "implementation_sha256": recipe_hash,
            "cases": cases, "equity_fundamentals_engine": fundamentals, "transfer_engine": transfer,
            "host_wall_seconds": elapsed, "journal": "ephemeral"}

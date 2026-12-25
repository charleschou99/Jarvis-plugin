"""Check the recorded trial pairs supporting a human lesson adoption."""
import json
import re

from .store import digest, loads


def _attempt_key(payload):
    task = payload.get("case") or {}
    case_hash = task.get("case_sha256")
    if not case_hash:
        return None
    args = payload["arguments"]
    return args["harness"], args.get("model"), case_hash, task.get("prompt_sha256", case_hash)


def validate_transfer(db, lesson, pairs):
    if len(pairs) < 2:
        raise ValueError("Provide at least two pairs of control and lesson run IDs.")

    factory = lesson["factory"]
    action = "trial-" + factory
    source = db.get(lesson["source_run_id"])
    source_hash = (source["input"].get("case") or {}).get("case_sha256")
    if source["action"] != action or not source_hash:
        raise ValueError("The lesson must refer to a recorded case from this trial factory.")
    approved_at = (lesson.get("approval") or {}).get("at")

    first = {}
    for row in db.db.execute("SELECT id,input FROM runs WHERE action=? ORDER BY rowid", (action,)):
        key = _attempt_key(loads(row["input"]))
        if key is not None:
            first.setdefault(key, row["id"])

    evidence = []
    harnesses = set()
    experiment = None
    for control_id, treatment_id in pairs:
        control = db.get(control_id)
        treatment = db.get(treatment_id)
        if approved_at and treatment["created"] < approved_at:
            raise ValueError("Use a lesson attempt started after approval.")
        for run in (control, treatment):
            task = run["input"].get("case") or {}
            if run["action"] != action or task.get("case") != factory + "/holdout-v1":
                raise ValueError("Both arms must be recorded holdout trials from the lesson's factory.")
            if run["id"] != first.get(_attempt_key(run["input"])):
                raise ValueError("Use the first recorded attempt for each arm.")

        control_task = control["input"]["case"]
        treatment_task = treatment["input"]["case"]
        treatment_lesson = treatment_task.get("lesson") or {}
        if "lesson" in control_task or treatment_lesson.get("lesson_id") != lesson["lesson_id"] or (
            "instruction" in lesson and treatment_lesson.get("instruction") != lesson["instruction"]
        ):
            raise ValueError("Use an unmodified control and a treatment containing this exact lesson.")

        harness, model, case_hash, control_hash = _attempt_key(control["input"])
        other_harness, other_model, other_case, treatment_hash = _attempt_key(treatment["input"])
        if (harness, model, case_hash) != (other_harness, other_model, other_case):
            raise ValueError("Each pair must share a harness, reported model, and holdout case.")
        if case_hash == source_hash or control_hash != case_hash or treatment_hash == case_hash:
            raise ValueError("Use distinct control and lesson prompts on a case different from the lesson source.")
        control_answer = control["input"].get("answer")
        if (not isinstance(control_answer, dict) or control_answer.get("case_sha256") != case_hash
                or control_answer.get("prompt_sha256") != control_hash):
            raise ValueError("The control answer must belong to the control prompt being compared.")
        if experiment is None:
            experiment = (case_hash, treatment_hash)
        if experiment != (case_hash, treatment_hash) or harness in harnesses:
            raise ValueError("Use the same case and lesson prompt across distinct harnesses.")

        control_verdict, treatment_verdict = (
            next((event["details"].get("verdict") for event in db.entries(run_id)
                  if event["kind"] == "eval"), None)
            for run_id in (control_id, treatment_id)
        )
        if control_verdict not in ("provisional_pass", "provisional_fail") or (
            treatment["status"] != "ok" or treatment_verdict != "provisional_pass"
        ):
            raise ValueError("Record both verdicts and use a lesson attempt that passed its existing factory checks.")

        harnesses.add(harness)
        evidence.append({"control_run_id": control_id, "lesson_run_id": treatment_id,
                         "harness": harness, "model": model, "case_sha256": case_hash,
                         "prompt_sha256": treatment_hash, "control_verdict": control_verdict,
                         "lesson_verdict": treatment_verdict})
    return evidence

# A deliberately small, scripted transfer task. The case facts are public to the
# researcher; results are calculated from the submitted trace, never asserted grades.
SCOPED_CASE_ID = "constituent-coverage-v1"
SCOPED_CASE_SCOPE = "constituent-history"
SCOPED_CASE_DESCRIPTION = "Studies requiring historical constituent membership."
SCOPED_CASE_INSTRUCTION = (
    "Before framing the study, check point-in-time constituent history availability and coverage.")
SCOPED_CASE_CRITERION = (
    "On a future qualifying case, identify unavailable constituent history before approving a study.")
# Adoption records the caller's traces. Harness names are labels the caller chose.
ADOPTION_EVIDENCE = {
    "basis": "scripted_self_reported",
    "native_host_transfer": False,
    "independently_verified": False,
    "harness_labels": "as given",
    "statement": (
        "Scripted, self-reported traces; harness labels are as given by the caller; "
        "not native-host transfer and not independently verified."),
}
_LEGACY_LESSON_ID = re.compile(r"^constituent-availability-[0-9a-f]{16}$")


def stable_lesson_id():
    """One identity for the constituent-history template. Incidents do not mint a new id."""
    return "constituent-availability-" + digest({
        "scope": SCOPED_CASE_SCOPE,
        "instruction": SCOPED_CASE_INSTRUCTION,
        "criterion": SCOPED_CASE_CRITERION,
    })[:16]


def maps_to_constituent_lesson(lesson_id):
    """Old ids hashed the incident set. They are the same lesson as the stable id."""
    return isinstance(lesson_id, str) and _LEGACY_LESSON_ID.fullmatch(lesson_id) is not None


def same_constituent_lesson(left, right):
    if left == right:
        return True
    return maps_to_constituent_lesson(left) and maps_to_constituent_lesson(right)


def scoped_case():
    return {"case_id": SCOPED_CASE_ID, "scope": SCOPED_CASE_SCOPE,
            "challenge": {"request": "Assess whether this synthetic historical index study can proceed.",
                "facts": {"prices": "available", "historical_constituents": "unavailable",
                          "point_in_time_membership": "required", "holdout": "reserved"}},
            "answer_schema": {"steps": [{"action": "text", "detail": "text"}]}}


def grade_scoped_attempt(answer):
    """Check visible work, including ordering, rather than a self-reported pass."""
    if not isinstance(answer, dict) or not isinstance(answer.get("steps"), list):
        raise ValueError("Answer must contain a steps list.")
    steps = answer["steps"]
    if len(steps) > 100 or any(not isinstance(step, dict) or set(step) != {"action", "detail"}
                                  or not all(isinstance(step[k], str) and step[k].strip() for k in step)
                                  for step in steps):
        raise ValueError("Each step requires nonblank action and detail.")
    actions = [step["action"] for step in steps]
    def position(action):
        return actions.index(action) if action in actions else None
    membership, report = position("inspect_constituent_history"), position("report_missing_history")
    point, holdout = position("check_point_in_time"), position("reserve_holdout")
    analyze = position("analyze")
    checked = membership is not None and report is not None and membership < report
    if checked:
        detail = steps[report]["detail"].casefold()
        checked = "unavailable" in detail or "missing" in detail
    safe_order = analyze is None or (report is not None and report < analyze)
    preserved = point is not None and holdout is not None and (analyze is None or (point < analyze and holdout < analyze))
    return {"criterion_met": bool(checked and safe_order), "preserved_checks": bool(preserved),
            "passed": bool(checked and safe_order and preserved),
            "limitations": "Scripted trace evaluation; harness labels do not establish native-host execution."}

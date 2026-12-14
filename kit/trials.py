"""Fixed synthetic tasks answered in a harness chat, then checked locally."""
import csv

from recipes.paired_event_change import evaluate
from .research import FIELDS, ROOT, discovery_candidates, required_text, skill
from .store import digest, read
from .study import number


def submission(db, factory, path, prompt):
    try:
        answer = read(path)
    except ValueError:
        answer = path.read_text(encoding="utf-8-sig")
    if prompt:
        task = db.load_prompt(factory, prompt)
    else:
        # Older clients submit only the baseline case hash and may use a separate prompt journal.
        key = answer.get("case_sha256") if isinstance(answer, dict) else None
        task = db.load_prompt(factory, key, required=False) if isinstance(key, str) else None
        if not task or task["case"] != factory + "/v1" or "lesson" in task:
            task = case_prompt(factory)
    return {"answer": answer, "case": task}


def case_prompt(factory, case="baseline", lesson=None):
    if factory not in ("discovery", "study"):
        raise ValueError("Choose the discovery or study trial.")
    if case not in ("baseline", "holdout"):
        raise ValueError("Choose the baseline or holdout trial case.")
    examples = ROOT / "examples"
    holdout = case == "holdout"
    if factory == "discovery":
        candidate = {key: "text" for key in FIELDS}
        candidate.update(source_ids=["packet source ID"], consensus_status="documented or inferred")
        task = {
            "steps": [skill("idea-discovery"), skill("outsmart")],
            "packet": read(examples / ("trial-holdout-packet.json" if holdout else "packet.json")),
            "answer_format": {"lead": candidate, "challenge": {"assessment": "text", "alternative": candidate}},
            "instructions": "Use null for alternative if no material alternative survives.",
        }
    else:
        events = examples / ("trial-holdout-events.csv" if holdout else "index-events.csv")
        request = examples / ("trial-holdout-request.json" if holdout else "index-request.json")
        with events.open(encoding="utf-8-sig", newline="") as source:
            rows = list(csv.DictReader(source))
        desk = read(ROOT / "profiles/index-options.json")
        recipe = read(ROOT / "profiles" / desk["recipe"])
        task = {
            "question": read(request)["question"],
            "analysis_method": recipe, "unit": desk["unit"], "risk": desk["risk"], "rows": rows,
            "instructions": "Report the mean benchmark-adjusted change overall and by cohort, in the stated "
                            "unit. Explain the difference between the cohorts and one limit on inference.",
            "answer_format": {"mean_excess_change": "number", "cohort_means": {"<each cohort>": "number"},
                              "interpretation": "text", "limitation": "text"},
        }
    receipt_fields = "case_sha256 and prompt_sha256" if holdout else "case_sha256"
    task.update(case=factory + ("/holdout-v1" if holdout else "/v1"), evidence="synthetic",
                submission=f"Return one JSON object matching answer_format, including {receipt_fields} copied from this task.")
    task["case_sha256"] = digest(task)
    if lesson is not None:
        if not isinstance(lesson, dict) or lesson.get("factory") != factory:
            raise ValueError("Use a lesson for this trial factory.")
        required_text(lesson, ("lesson_id", "instruction", "source_run_id", "evidence_sha256"))
        task["lesson"] = {key: lesson[key] for key in ("lesson_id", "instruction")}
        task["submission"] = (
            "Apply lesson.instruction to this task. Return one JSON object matching answer_format, "
            "including case_sha256 and prompt_sha256 copied from this task."
        )
        task["prompt_sha256"] = digest(task)
    elif holdout:
        task["prompt_sha256"] = task["case_sha256"]
    return task


def check_answer(task, answer):
    if not isinstance(answer, dict) or answer.get("case_sha256") != task["case_sha256"]:
        raise ValueError("Submit a JSON object with the case_sha256 from the current prompt.")
    if "prompt_sha256" in task or "prompt_sha256" in answer:
        if answer.get("prompt_sha256") != task.get("prompt_sha256", task["case_sha256"]):
            raise ValueError("Copy the prompt_sha256 from the active prompt.")
    if task["case"] in ("discovery/v1", "discovery/holdout-v1"):
        sources = {source["id"] for source in task["packet"]["sources"]}
        candidates = discovery_candidates(answer["lead"], answer["challenge"], sources)
        return {"candidates_checked": list(candidates), "assessment": answer["challenge"]["assessment"],
                "human_review": "Do the sources support the claims, and would the proposed test distinguish the mechanisms?"}

    required_text(answer, ("interpretation", "limitation"))
    reference = evaluate({**task, "data_decisions": []}, task["rows"])
    cohorts = answer.get("cohort_means")
    if not isinstance(cohorts, dict) or set(cohorts) != set(reference["cohorts"]):
        raise ValueError("Report one mean for each named cohort.")
    expected = {"overall": reference["mean_excess_change"]}
    expected.update({key: item["mean_excess_change"] for key, item in reference["cohorts"].items()})
    submitted = {**cohorts, "overall": answer.get("mean_excess_change")}
    incorrect = [key for key in expected if number(submitted[key]) != number(expected[key])]
    if incorrect:
        raise ValueError("Incorrect benchmark-adjusted mean for " + ", ".join(incorrect) + ".")
    return {"verified_means": expected, "unit": task["unit"],
            "human_review": "Does the interpretation explain both cohorts and respect the limits of four synthetic observations?"}

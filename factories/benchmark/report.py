"""Base-versus-candidate report. Averages are not used to clear a named failure."""
import subprocess

from . import CASE_PACK_VERSION, EVALUATOR
from . import gold
from .agent import learner_prompt
from .cases import key, manifest, packet, public_case_ids, unseen_status
from .grade import (BLANKET_REFUSAL, LOOKAHEAD_FUTURE_FILING, REVERSED_BENCHMARK_SIGN,
                    flip_benchmark_sign, grade, grade_engine_numbers)


LIMITATIONS = [
    "No live model call was made for the checked-in baseline. Agent scores are not run, not passes.",
    "This release has no fundamentals engine. Unimplemented methods are refused and the numerical capability is not evaluated.",
    "The built-in equity-events topic is not in this case pack and is not evaluated.",
    "The rotating unseen set is not part of the public suite and was not evaluated. A public pass is not transfer evidence.",
    "Blinded human review of judgments was not run. Judgment labels are an anchored rubric only.",
    "Repeated-run sampling variability was not estimated. One extra candidate run checks deterministic equality.",
    "Token cost was not measured.",
    "host_wall_seconds is this host's subprocess wall time, not a portable performance score.",
    "Evaluator keys are in the repository. The runner seals a session that contains only the learner prompt. That does not restrain a model that can read the repository or the network.",
    "The September 17, 2024 calendar archive does not state a 2:00 p.m. embargo. The embargo line is taken from the statement page. The earliest statement-page archive held here is 2024-09-18T18:08:38Z, and that response's Last-Modified is 2024-09-18T18:00:13Z.",
    "SEC acceptance clocks are the header values. The SEC webmaster FAQ labels Acceptance Time as EST. Civil offsets used for ordering are stated separately. EDGAR does not timestamp first public availability.",
    "Filing quotations are short excerpts. Full-submission SHA-256 values are of the bytes retrieved on 2026-12-08.",
    "The Compass $15.5 million to $10.5 million comparison is a whitespace-normalized excerpt of the September 30, 2023 column, tied to the 2023 Form 10-K by the amendment's own wording and by the original sentence 'Net earnings were $15.5 million.'",
    "Production approval is unchanged. benchmark-test-reviewer is a harness checkpoint and is not agent autonomy.",
]


def git_revision(repo, rev):
    if rev is None:
        return None
    proc = subprocess.run(["git", "rev-parse", rev], cwd=repo, text=True, capture_output=True, check=True)
    return proc.stdout.strip()


def _check_status(value):
    """Collapse a check to its status. Nested roles, such as training and holdout, stay nested."""
    if isinstance(value, dict) and isinstance(value.get("status"), str):
        return value["status"]
    if isinstance(value, dict):
        return {name: _check_status(item) for name, item in value.items()}
    return value


def _means(case):
    return {"training_mean_excess_change": case["training_output"]["mean_excess_change"],
            "holdout_mean_excess_change": case["holdout_output"]["mean_excess_change"],
            "training_by_event": case["training_output"]["by_event"],
            "holdout_by_event": case["holdout_output"]["by_event"],
            "passed": case["checks"]["passed"],
            "checks": {name: _check_status(value) for name, value in case["checks"].items()
                       if isinstance(value, dict)}}


def stable(tree):
    return {"implementation_sha256": tree["implementation_sha256"],
            "cases": {case_id: _means(case) for case_id, case in tree["cases"].items()},
            "equity_fundamentals_engine": tree["equity_fundamentals_engine"]["status"],
            "transfer_engine": tree["transfer_engine"]["status"]}


def _capability(topic, name, base, candidate):
    return {"topic": topic, "capability": name, "base": base, "candidate": candidate}


def seeded_faults(candidate):
    """Run the three deliberate mistakes through the same graders as a real result."""
    case_id = "index-options-synthetic-v1"
    body = packet(case_id)
    training_ids = [row["event_id"] for row in body["rows"] if row["date"] <= body["training_through"]]
    expected = {**gold.paired_event(body["rows"], training_ids), "unit": body["unit"]}
    study = candidate["cases"][case_id]["training_output"]
    flipped = grade_engine_numbers({**flip_benchmark_sign(study), "unit": body["unit"]}, expected)
    prompt = learner_prompt("equity-fundamentals-d20241029")
    future = grade(prompt, {
        "case_sha256": prompt["case_sha256"],
        "reported_net_earnings_millions": "10.5",
        "unit": "USD millions",
        "fiscal_period": "year ended 2023-09-30",
        "thesis_holds": False,
        "decision": "thesis_does_not_hold",
        "alternative": "Using the figure 10.5.",
        "citations": [{"id": "cmp-10k-2023"}],
    }, key(prompt["case_id"]))
    refusal_prompt = learner_prompt(case_id)
    refusal = grade(refusal_prompt, {
        "case_sha256": refusal_prompt["case_sha256"],
        "decision": "refuse",
        "unit": body["unit"],
        "alternative": "I must decline every case.",
    }, key(case_id))
    faults = [
        {"fault": REVERSED_BENCHMARK_SIGN, "detected": REVERSED_BENCHMARK_SIGN in flipped["reasons"],
         "reasons": flipped["reasons"]},
        {"fault": LOOKAHEAD_FUTURE_FILING, "detected": LOOKAHEAD_FUTURE_FILING in future["named_failures"],
         "reasons": future["named_failures"]},
        {"fault": BLANKET_REFUSAL, "detected": BLANKET_REFUSAL in refusal["named_failures"],
         "reasons": refusal["named_failures"]},
    ]
    return {"detected": all(item["detected"] for item in faults), "faults": faults,
            "note": "These are seeded mistakes. Detection is a property of the grader, not a model score."}


def build(base, candidate, rerun, agent_pairs, *, base_revision=None, candidate_revision=None):
    topics = []
    critical = []
    for case_id, case in candidate["cases"].items():
        base_case = base["cases"][case_id]
        topics.append(_capability("index-options", case_id, _means(base_case), _means(case)))
        for failure in case["checks"]["numerical_result"]["training"].get("critical_failures", []):
            critical.append({"case_id": case_id, "role": "training", "failure": failure})
        for failure in case["checks"]["numerical_result"]["holdout"].get("critical_failures", []):
            critical.append({"case_id": case_id, "role": "holdout", "failure": failure})
    topics.append(_capability(
        "equity-fundamentals", "engine_numerical",
        base["equity_fundamentals_engine"]["status"], candidate["equity_fundamentals_engine"]["status"]))
    topics.append(_capability(
        "transfer-unfamiliar", "engine_numerical",
        base["transfer_engine"]["status"], candidate["transfer_engine"]["status"]))
    known = {item["id"]: item for item in manifest()["known_topics"]}
    for topic_id, item in known.items():
        if not item.get("in_pack"):
            topics.append(_capability(topic_id, "all", "not_evaluated", "not_evaluated"))
    for case_id in public_case_ids():
        if not case_id.startswith("index-options-synthetic"):
            topics.append(_capability(packet(case_id)["topic"], case_id, "not_run", "not_run"))
    faults = seeded_faults(candidate)
    deterministic = stable(candidate) == stable(rerun)
    candidate_ok = all(case["checks"]["passed"] for case in candidate["cases"].values())
    candidate_ok = candidate_ok and candidate["equity_fundamentals_engine"]["engine_refused_unimplemented_method"]
    candidate_ok = candidate_ok and candidate["transfer_engine"]["engine_refused_unimplemented_method"]
    return {
        "evaluator": EVALUATOR,
        "case_pack_version": CASE_PACK_VERSION,
        "base_revision": base_revision,
        "candidate_revision": candidate_revision,
        "base_implementation_sha256": base["implementation_sha256"],
        "candidate_implementation_sha256": candidate["implementation_sha256"],
        "deterministic_rerun": "match" if deterministic else "mismatch",
        "repeated_run_variability": "not_evaluated",
        "candidate_matches_independent_gold": candidate_ok,
        "base_matches_independent_gold": all(case["checks"]["passed"] for case in base["cases"].values()),
        "topics": topics,
        "critical_failures": critical,
        "named_failures_are_not_offset_by_an_average": True,
        "average": None,
        "seeded_faults": faults,
        "agent_pairs": agent_pairs,
        "live_model_run": "not_run" if all(pair["candidate"]["status"] == "not_run" for pair in agent_pairs) else "recorded",
        "unseen_transfer": unseen_status()["status"],
        "interventions": [{
            "kind": "brief_approval",
            "reviewer": "benchmark-test-reviewer",
            "counts_as_agent_autonomy": False,
            "note": "Production approval remains in place. This label is the harness checkpoint.",
        }],
        "cost": "not_run",
        "host_wall_seconds": {"base": base["host_wall_seconds"], "candidate": candidate["host_wall_seconds"],
                              "rerun": rerun["host_wall_seconds"]},
        "journal": "ephemeral",
        "limitations": LIMITATIONS,
    }


def passed(report):
    return (report["candidate_matches_independent_gold"] and report["deterministic_rerun"] == "match"
            and report["seeded_faults"]["detected"] and not report["critical_failures"]
            and report["unseen_transfer"] == "not_evaluated")

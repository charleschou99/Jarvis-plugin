# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Jarvis developer commands. Run python run.py --help."""
import os
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode, sys.pycache_prefix = True, os.path.join(os.path.abspath(__file__), "no-bytecode")
from kit import runtime

import argparse
import csv
import json
from pathlib import Path
import sqlite3
import subprocess

from kit import attempts, blind, datasets, exposure, gate, lessons, monitoring, objections, profiles, readiness, register, standing, trials
from kit.authority import LOCAL
from kit.cli_output import write_json_result
from kit.engine import FACTORY, ROOT, TRIALS, event_details_readable, evidence, operate
from kit.store import Journal, clean, coded, described, encode, read, told
from kit.trace_tools import readback


def decision(cmd, default):
    """What a person gives with a decision that uses data up."""
    cmd.add_argument("--readiness-sha256", default=default, help="readiness_sha256 of the check that the person read")
    cmd.add_argument("--person", default=default, help="Name of the person who decided")
    cmd.add_argument("--accept-warning", dest="accepted_warnings", action="append", default=default, metavar="CODE", help="Code of an open warning that the person accepted. Repeat it for each one. All of them have to be accepted")


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, default=ROOT / "var")
    p.add_argument("--profile", help="Research profile ID, revision JSON file, or legacy configuration file")
    p.add_argument("--topic", help="Financial topic ID for discovery or a new research idea")
    p.add_argument("--revision", type=int, help="Research profile revision")
    p.add_argument("--config", type=Path, default=ROOT / "factories.json")
    p.add_argument("--env-file", type=Path)
    p.add_argument("--trace", choices=("auto", "on", "off"), default="auto")
    sub = p.add_subparsers(dest="action", required=True)
    cmd = sub.add_parser("trial-prompt", help="Print a fixed synthetic task for the active harness")
    cmd.add_argument("factory", choices=tuple(TRIALS.values()))
    cmd.add_argument("--case", choices=("baseline", "holdout"), default="baseline")
    cmd.add_argument("--lesson", type=int, help="Apply the exact approved lesson in this journal")
    sub.add_parser("trial-results", help="List trial attempts and their latest human reviews")
    for action in TRIALS:
        cmd = sub.add_parser(action, help="Check and record a harness-authored trial answer")
        cmd.add_argument("answer", type=Path, help="JSON answer written by the harness")
        cmd.add_argument("--harness", required=True, choices=("codex", "claude-code", "cursor"))
        cmd.add_argument("--model", help="Model displayed in the harness, if known")
        cmd.add_argument("--prompt", help="Fingerprint of the issued prompt, required for holdouts and lessons")
    cmd = sub.add_parser("draft-lesson", help="Draft an instruction from a human-reviewed trial")
    cmd.add_argument("run")
    cmd.add_argument("--review", required=True, type=int, help="Human review event ID from show")
    cmd.add_argument("--instruction", required=True)
    cmd.add_argument("--criterion", required=True, help="What the reviewer should observe on a fresh case")
    cmd = sub.add_parser("show-lesson", help="Inspect lesson wording, source, criterion and decisions")
    cmd.add_argument("lesson_id", type=int)
    cmd = sub.add_parser("approve-lesson", help="Approve the exact lesson for a trial")
    cmd.add_argument("lesson_id", type=int)
    cmd.add_argument("--hash", required=True, help="Draft fingerprint from show-lesson")
    cmd.add_argument("--reviewer", required=True)
    cmd = sub.add_parser("adopt-lesson", help="Record a human decision after cross-harness transfer")
    cmd.add_argument("lesson_id", type=int)
    cmd.add_argument("--pair", nargs=2, metavar=("CONTROL_RUN", "LESSON_RUN"), required=True, action="append")
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--note", required=True, help="How the paired results met the prespecified criterion")
    cmd = sub.add_parser("discovery")
    cmd.add_argument("packet", type=Path)
    cmd.add_argument("--fixture", type=Path, help="Explicit offline replay for this exact packet")
    cmd = sub.add_parser("framing")
    cmd.add_argument("request", type=Path, nargs="?")
    cmd.add_argument("--operation-id", help="Reuse this ID when retrying the same study intake")
    cmd.add_argument("--from-run")
    cmd.add_argument("--candidate", choices=("lead", "alternative"))
    cmd.add_argument("--live", action="store_true",
                     help="Have the configured model independently review a complete brief before approval")
    cmd.add_argument("--distinct-from", action="append", default=argparse.SUPPRESS, help="Saved profile ID this idea is distinct from; name each profile the refusal lists")
    sub.add_parser("list-topics")
    cmd = sub.add_parser("create-topic", help="Save a financial topic, or declare the market of an older one")
    cmd.add_argument("definition", type=Path)
    sub.add_parser("list-profiles")
    sub.add_parser("get-profile")
    cmd = sub.add_parser("create-profile")
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--operation-id", required=True)
    cmd.add_argument("--distinct-from", action="append", default=argparse.SUPPRESS, help="Saved profile ID this idea is distinct from; name each profile the refusal lists")
    cmd = sub.add_parser("revise-profile")
    cmd.add_argument("changes", type=Path)
    cmd.add_argument("--expected-revision", type=int, required=True)
    cmd.add_argument("--operation-id", required=True)
    cmd = sub.add_parser("approve")
    cmd.add_argument("parent")
    cmd.add_argument("--hash", required=True, help="Hash of the reviewed brief")
    cmd.add_argument("--reviewer", default="Researcher")
    cmd.add_argument("--carries", default=argparse.SUPPRESS, metavar="APPROVAL_ID", help="Move this earlier approval to the draft, whose design is the same and whose code was verified by recipe-review. Its person and time stay")
    cmd = sub.add_parser("approval-request", help="Display the exact stored brief for review")
    cmd.add_argument("draft_id")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    sub.add_parser("list-datasets", help="List server-resolved study snapshots")
    cmd = sub.add_parser("register-dataset", help="Check a CSV file in the import folder and add it to the registry. No row or value is shown")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("--meta", type=Path, required=True, help="JSON file with dataset_id, source, version, asset_class, date_column, by and request")
    cmd = sub.add_parser("split-dataset", help="Record an immutable chronological or user-level split before analysis")
    cmd.add_argument("dataset_id")
    cmd.add_argument("--date-column")
    cmd.add_argument("--training-through")
    cmd.add_argument("--user-column")
    cmd.add_argument("--training-percent", type=int)
    cmd.add_argument("--entry-column", default=argparse.SUPPRESS, help="Column with the day on which each observation began, if it has no usual name")
    cmd = sub.add_parser("attach-log", help="Record what was tried or seen before the brief. Opening the holdout needs it")
    cmd.add_argument("run")
    cmd.add_argument("--log", type=Path, help='JSON file with entries, texts and optional cost_basis. For each step give at, what, rows_through, result_seen and design. Include variants_tried and kept_best together when known.')
    cmd.add_argument("--nothing-to-add", action="store_true", help="The person named with --person says that nothing came before")
    cmd.add_argument("--person")
    cmd = sub.add_parser("check-study", help="Say what stands against opening the holdout of a training run. Opens and changes nothing")
    cmd.add_argument("run")
    cmd.add_argument("--confirmation-dataset", metavar="DATASET_ID", help="Ask instead whether this later dataset can confirm the frozen design")
    cmd.add_argument("--screen", action="store_true", help="Print only the page for the person who decides")
    cmd = sub.add_parser("freeze-training", help="Open the holdout of a training run, after a person read check-study and decided")
    cmd.add_argument("run")
    decision(cmd, default=None)
    cmd = sub.add_parser("order")
    source = cmd.add_mutually_exclusive_group(required=True)
    source.add_argument("--approval", dest="parent")
    source.add_argument("--legacy-session", help="Current approved session in the original Jarvis framing workflow")
    cmd = sub.add_parser("study")
    cmd.add_argument("parent", help="Work order run ID")
    cmd.add_argument("data", type=Path, nargs="?", help="Unverified local CSV")
    cmd.add_argument("--dataset-id", help="Registered observation snapshot")
    cmd.add_argument("--ledger-dataset-id")
    cmd.add_argument("--marks-dataset-id")
    cmd.add_argument("--ledger", type=Path)
    cmd.add_argument("--marks", type=Path)
    cmd.add_argument("--partition", choices=("training", "holdout", "confirmation"), default="training",
                     help="confirmation tests the frozen design once on the later data of --dataset-id")
    decision(cmd, default=argparse.SUPPRESS)  # For later data with open warnings only.
    cmd.add_argument("--variation-reason", default=argparse.SUPPRESS, help="Why this attempt differs from the one before it")
    cmd.add_argument("--unverified-source", choices=("local_csv", "inline_mcp_rows"), help=argparse.SUPPRESS)
    cmd = sub.add_parser("assess-family", help="Count every attempt in a research family and judge it against its locked protocol")
    source = cmd.add_mutually_exclusive_group(required=True)
    source.add_argument("--idea", help="Research profile ID")
    source.add_argument("--run", help="Study run ID")
    cmd.add_argument("--returns", type=Path, help="JSON file with comparable net return series of the attempts")
    cmd.add_argument("--all", action="store_true", help="List every attempt and not only the latest 50")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    cmd = sub.add_parser("declare-attempts", help="Count attempts made outside Jarvis, such as in a notebook")
    cmd.add_argument("idea", help="Research profile ID")
    cmd.add_argument("--count", required=True, type=lambda text: None if text == "unknown" else int(text), help="A number, or unknown")
    cmd.add_argument("--by", required=True)
    cmd.add_argument("--note", required=True, help="What was tried, where and when")
    cmd = sub.add_parser("link-attempts", help="Say that two attempts belong to one research family. This cannot be undone")
    cmd.add_argument("first")
    cmd.add_argument("second")
    cmd.add_argument("--by", required=True)
    cmd.add_argument("--note", required=True)
    cmd = sub.add_parser("note-attempt", help="Say that an attempt was discarded or used to choose. It stays counted")
    cmd.add_argument("attempt")
    cmd.add_argument("--kind", required=True, choices=attempts.NOTES)
    cmd.add_argument("--by", required=True)
    cmd.add_argument("--note", required=True)
    cmd = sub.add_parser("release-confirmation", help="Say that a confirmation study stopped, as on another computer, before anybody saw a result. Data that was given out stays used")
    cmd.add_argument("run", help="Run ID of the study, from the refusal")
    cmd.add_argument("--by", required=True, help="Name of the person who says so")
    cmd.add_argument("--note", required=True, help="How you know that it stopped and that no result was seen")
    cmd = sub.add_parser("row-trace", help="Show how each input row led to a study's reported number")
    cmd.add_argument("run")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    cmd = sub.add_parser("blind-packet", help="Export a study's specification and rows for an independent calculation, without its results")
    cmd.add_argument("run")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    cmd = sub.add_parser("blind-compare", help="Compare an independent answer with the recorded result and keep the outcome")
    cmd.add_argument("answer", type=Path, help="JSON answer in the packet's answer_format")
    cmd = sub.add_parser("blind-resolve", help="Record a person's decision about a failed comparison")
    cmd.add_argument("run")
    cmd.add_argument("--decision", required=True, choices=blind.DECISIONS)
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--note", required=True, help="What explains the difference")
    cmd = sub.add_parser("review-packet", help="Export a training run for a fresh reviewer who looks for its faults, without its results")
    cmd.add_argument("run")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    cmd = sub.add_parser("review-submit", help="Run the check of each objection in a reviewer's answer and keep the outcome")
    cmd.add_argument("answer", type=Path, help="JSON answer in the packet's answer_format")
    cmd = sub.add_parser("review-resolve", help="Record a person's decision about an open objection")
    cmd.add_argument("run")
    cmd.add_argument("objection")
    cmd.add_argument("--decision", required=True, choices=objections.DECISIONS)
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--note", required=True, help="The person's reason")
    cmd = sub.add_parser("withdraw", help="Stop the use of a dataset, method, model configuration, build or run. Nothing is deleted")
    cmd.add_argument("kind", choices=standing.KINDS)
    cmd.add_argument("subject", help="Dataset ID, method module or SHA-256, configuration SHA-256, build SHA-256 or run ID")
    cmd.add_argument("--by", required=True)
    cmd.add_argument("--reason", required=True)
    cmd.add_argument("--suspend", action="store_true", help="Stop it for now instead of withdrawing it")
    cmd.add_argument("--caused-by", help="Who caused the problem. That person cannot lift this item either")
    cmd.add_argument("--lifted-when", help="What has to be shown before it can be used again")
    cmd.add_argument("--replaces", help="ID of an entry that is missing because an older journal was put back")
    cmd = sub.add_parser("lift-standing", help="End one withdrawal or suspension. Needs a person who did not cause it")
    cmd.add_argument("item")
    cmd.add_argument("--by", required=True)
    cmd.add_argument("--reason", required=True)
    cmd = sub.add_parser("standing", help="List what is withdrawn or suspended, or everything one item reaches")
    cmd.add_argument("item", nargs="?")
    cmd = sub.add_parser("preflight", help="Check whether a study may start. Changes nothing")
    cmd.add_argument("order", help="Work order run ID")
    cmd.add_argument("--dataset-id", required=True, action="append", help="Name each dataset of the study")
    cmd.add_argument("--partition", choices=("training", "holdout", "confirmation"), default="training")
    cmd = sub.add_parser("monitor", help="Count failures and breaches in a time window. Changes nothing")
    cmd.add_argument("--days", type=int)
    cmd = sub.add_parser("record-alerts", help="Write an alert for each breach and suspend what the host marked")
    cmd.add_argument("--days", type=int)
    cmd = sub.add_parser("acknowledge-alert", help="Take on an open alert")
    cmd.add_argument("alert")
    cmd.add_argument("--by", required=True)
    cmd.add_argument("--reason", required=True)
    cmd = sub.add_parser("incident", help="Open an incident, list what it affects, record steps and close it")
    cmd.add_argument("step", choices=("open", "show", "step", "close"))
    cmd.add_argument("target", nargs="+", help="KIND SUBJECT to open, otherwise the incident ID")
    cmd.add_argument("--by", default="")
    cmd.add_argument("--reason", default="", help="Why it is opened or closed, or what was done in this step")
    cmd.add_argument("--caused-by")
    cmd.add_argument("--affected", action="append", default=[], help="Affected item this step settles, as listed in without_outcome")
    cmd.add_argument("--outcome", help="What was decided about these items")
    sub.add_parser("add-looks", help="Add the earlier looks of this records folder to the shared register. Run it once for each folder")
    cmd = sub.add_parser("remove-policy-mark", help="Open a state folder to programs without an access policy again, when the policy no longer applies to it")
    cmd.add_argument("--by", required=True, help="Your name")
    cmd.add_argument("--reason", required=True, help="Why the policy no longer applies to this folder")
    cmd = sub.add_parser("engineering")
    cmd.add_argument("--repo", type=Path, required=True)
    cmd.add_argument("--ticket", required=True)
    cmd.add_argument("--file", action="append", required=True)
    cmd.add_argument("--check", required=True, type=json.loads, help="Trusted command as a JSON argument array")
    cmd = sub.add_parser("recipe-review", help="Verify and journal a generated recipe candidate for human review")
    cmd.add_argument("--recipe", required=True, help="Filename in recipes")
    cmd.add_argument("--dataset-id", required=True, help="Registered synthetic observation snapshot")
    cmd.add_argument("--file", action="append", default=[], help="Additional verification file in this patch")
    cmd.add_argument("--check", required=True, type=json.loads, help="Trusted verification command as a JSON array")
    cmd = sub.add_parser("show")
    cmd.add_argument("run")
    cmd.add_argument("--markdown", action="store_true")
    cmd = sub.add_parser("journal")
    cmd.add_argument("--run")
    cmd = sub.add_parser("verify-trace")
    cmd.add_argument("run")
    cmd = sub.add_parser("review")
    cmd.add_argument("run")
    cmd.add_argument("--hash", required=True, help="Evidence hash from show")
    cmd.add_argument("--decision", required=True, choices=("verify", "reject"))
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--note", required=True)
    cmd = sub.add_parser("issue")
    cmd.add_argument("run")
    for key in ("expected", "observed", "affected", "detector"):
        cmd.add_argument("--" + key, required=True)
    cmd = sub.add_parser("resolve")
    cmd.add_argument("issue", type=int, help="Journal event sequence number")
    for key in ("verified-by-run", "correction", "reviewer"):
        cmd.add_argument("--" + key, required=True)
    return p


def legacy_order(sid, desk):
    path = ROOT / "research/question-framing"
    if not path.is_dir():
        raise ValueError("Legacy session import requires the original Jarvis checkout.")
    import re
    if not re.fullmatch("[0-9a-f]{12}", sid):
        raise ValueError("Invalid framing session ID.")
    sys.path.insert(0, str(path))
    from workflow import Store, Workflow
    artifact = Workflow(Store(path / "var/sessions")).handoff(sid)
    b = artifact["brief"]
    return {"question": b["restated_question"], "approved": artifact, "brief_sha256": artifact["approval"]["brief_sha256"],
            "proposed_method": "Select an analysis method matching the exact approved metrics, window and benchmark.",
            "required_inputs": b["instruments"], "checks": [m["definition"] for m in b["metrics"]],
            "risk": desk["risk"], "deliverable": b["desired_output"], "approval_evidence": "legacy_planning_only",
            "data_decisions": ["Researcher must map and approve a compatible executable analysis method."]}


def markdown(value, depth=0):
    if isinstance(value, dict):
        lines = []
        for key, field in value.items():
            name = key.replace("_", " ").capitalize()
            if key == "not_checked" and isinstance(field, dict):
                lines.append("- **Method diagnostics** · Not checked by Jarvis. The separate not_checked field in the JSON result preserves the original notes.")
                continue
            if isinstance(field, (dict, list)):
                lines.extend(["", "#" * min(depth + 2, 6) + " " + name, "", markdown(field, depth+1)])
            else:
                lines.append(f"- **{name}** · {field}")
        return "\n".join(lines)
    if isinstance(value, list):
        return "\n".join(markdown(item, depth) if isinstance(item, dict) else "- " + str(item) for item in value)
    return str(value)


def inspect_run(args, db):
    if args.action == "trial-results":
        rows = db.db.execute("SELECT id FROM runs WHERE action IN (?, ?) ORDER BY created, id", tuple(TRIALS))
        attempts = []
        for row in rows:
            run = db.get(row["id"])
            inputs = run["input"]
            arguments = inputs["arguments"]
            events = list(db.entries(run["id"]))
            reviews = [e["details"] for e in events if e["kind"] == "human_review"]
            verdict = next((e["details"]["verdict"] for e in events if e["kind"] == "eval"), None)
            task = inputs.get("case", {})
            attempts.append({"run_id": run["id"], "created": run["created"], "case": run["factory"],
                             "case_id": task.get("case"), "case_sha256": task.get("case_sha256"),
                             "prompt_sha256": task.get("prompt_sha256", task.get("case_sha256")),
                             "lesson_id": task.get("lesson", {}).get("lesson_id"),
                             "harness": arguments["harness"], "model": arguments.get("model"),
                             "verdict": verdict, "human_review": reviews[-1] if reviews else None,
                             "trace": run["telemetry"]["status"], "url": run["telemetry"].get("url"), **standing.notes(args.state, run["id"])})
        print(json.dumps(attempts, ensure_ascii=False, indent=2))
        return 0
    if args.action == "journal":
        if gate.governed():
            print(encode(gate.covered({})))
        readable = {}
        with standing.Standing(args.state, db) as held:
            for item in gate.readable(db.entries(args.run, tolerant=True), lambda item: [item["run_id"]]):
                rid = item["run_id"]
                if rid not in readable:
                    readable[rid] = event_details_readable(db, rid)
                if not readable[rid]:
                    item.update(details=None, withheld="The run cannot be verified. Its event details are withheld.")
                elif item["kind"] == "blind_comparison" and not blind.comparison_matches(db, rid, item["details"]):
                    item.update(details=None, withheld=blind.UNVERIFIED)
                if gate.governed() and item["kind"] != "issue":
                    del item["seq"]  # A gap would show that hidden events exist. Only resolve needs a number from here.
                print(encode({**item, **held.notes(item["run_id"])}))
        return 0
    if args.action == "resolve":
        issue = db.db.execute("SELECT * FROM events WHERE seq=? AND kind='issue'", (args.issue,)).fetchone()
        gate.record(args.verified_by_run)
        checked = db.get(args.verified_by_run)
        if not issue or checked["status"] != "ok":
            raise ValueError("Reference the issue and a successful verification run.")
        gate.record(issue["run_id"])
        original = db.get(issue["run_id"])
        if json.loads(issue["details"]).get("stage") == "trace":
            if checked["telemetry"]["status"] != "verified":
                raise ValueError("Verify trace delivery before resolving a telemetry issue.")
        elif checked["id"] == original["id"] or checked["parent"] != original["parent"]:
            raise ValueError("Use a separate corrected run with the same upstream handoff.")
        if (original["factory"], original["action"]) != (checked["factory"], checked["action"]):
            raise ValueError("Correction evidence must come from the same factory operation.")
        if not args.correction.strip() or not args.reviewer.strip():
            raise ValueError("Provide the correction and reviewer.")
        db.event(original["id"], "resolution", {"issue":args.issue, "verification_run":checked["id"],
                 "correction":args.correction, "reviewer":args.reviewer})
        return 0
    gate.record(args.run)
    stored = db.get(args.run)
    checks, fingerprint = evidence(db, stored)
    if args.action == "draft-lesson":
        lesson = lessons.draft(db, stored, args.review, fingerprint, args.instruction, args.criterion)
        print(json.dumps(lesson, ensure_ascii=False, indent=2))
        return 0
    if args.action == "issue":
        details = {k:getattr(args,k) for k in ("detector","expected","observed","affected")}
        if not all(v.strip() for v in details.values()):
            raise ValueError("Complete the issue evidence.")
        print(db.event(args.run,"issue", {**details,"stage":stored["action"],"status":"open"}))
        return 0
    if args.action == "review":
        if not checks or args.hash != fingerprint or not args.note.strip() or not args.reviewer.strip():
            raise ValueError("Review the current evidence hash and supply a reviewer and note.")
        db.event(args.run, "human_review", {"hash":fingerprint, "decision":args.decision,
                 "reviewer":args.reviewer, "note":args.note})
        return 0
    if args.action == "verify-trace":
        try:
            verified = readback(stored, checks, args.state / "npm-cache")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            db.event(args.run, "trace_readback", {"status": "error", "message": str(exc)})
            raise
        new_status = "verified" if verified else "submitted_unverified"
        stored["telemetry"]["status"] = new_status
        with db.db:
            db.db.execute("UPDATE runs SET telemetry=? WHERE id=?", (encode(stored["telemetry"]), args.run))
        db.event(args.run, "trace_readback", {"status":new_status})
        print(encode({"run_id":args.run, "factory":stored["factory"], "status":new_status, "url":stored["telemetry"]["url"]}))
        return 0 if verified else 1
    raise ValueError("Unknown inspection command.")


def standing_command(args):
    """(answer, exit code) of the commands about standing, monitoring and incidents."""
    state, action = args.state, args.action
    if action == "withdraw":
        return standing.withdraw(state, args.kind, args.subject, reason=args.reason, by=args.by, suspend=args.suspend, caused_by=args.caused_by,
                                 lifted_when=args.lifted_when, replaces=args.replaces), 0
    if action == "lift-standing":
        return standing.lift(state, args.item, reason=args.reason, by=args.by), 0
    if action == "standing":
        return standing.affected(state, args.item) if args.item else standing.listed(state), 0
    if action == "preflight":
        result = monitoring.preflight(state, args.order, args.dataset_id, args.partition)
        return result, int(not result["may_start"])
    if action == "monitor":
        result = monitoring.report(state, days=args.days)
        return result, int(result["overall"] != monitoring.WITHIN)
    if action == "record-alerts":
        result = monitoring.record_alerts(state, days=args.days)
        return result, int(bool(result["failed"]))
    if action == "acknowledge-alert":
        return monitoring.acknowledge(state, args.alert, reason=args.reason, by=args.by), 0
    if len(args.target) != 1 + (args.step == "open"):
        raise coded("request_invalid", "Give KIND and SUBJECT to open an incident, and the incident ID for everything else.")
    if args.step == "open":
        return standing.open_incident(state, *args.target, reason=args.reason, by=args.by, caused_by=args.caused_by), 0
    if args.step == "show":
        return standing.show_incident(state, args.target[0]), 0
    if args.step == "step":
        return standing.step_incident(state, args.target[0], note=args.reason, by=args.by, affected_items=args.affected, outcome=args.outcome), 0
    return standing.close_incident(state, args.target[0], reason=args.reason, by=args.by), 0


def before_opening(args):
    """(answer, exit code) of the steps between a training run and its holdout. The code is 1 while something stands against going on."""
    state, action = args.state, args.action
    if action == "check-study":
        if args.confirmation_dataset:
            found = readiness.confirmation(state, order_of(state, args.run), args.confirmation_dataset)
            if found["training_run_id"] not in (None, args.run):
                raise coded("already_frozen", f"Another training run of this work order was frozen: {found['training_run_id']}. Ask about that one.")
            return found, int(not found["ready"])
        found = readiness.check(state, args.run)
        return found["screen"] if args.screen else found, int(found["stage"] == "blocked")
    if action == "attach-log":
        told = read(args.log) if args.log else {}
        if not isinstance(told, dict) or set(told) - {"entries", "texts", "cost_basis"}:
            raise coded("log_invalid", "The log file is one JSON object with entries, texts and cost_basis. Each can be left out.")
        return readiness.attach_log(state, args.run, **told, nothing_to_add=args.nothing_to_add, person=args.person), 0
    if action == "review-submit":
        found = objections.submit(state, read(args.answer))
        return found, int(bool(found["review"]["open"]))
    if action == "review-resolve":
        found = objections.resolve(state, args.run, args.objection, args.decision, args.reviewer, args.note)
        return found, int(found["review"]["state"] != "answered")
    return register.register(args.file, read(args.meta), state=state), 0


def order_of(state, run_id):
    gate.record(run_id)
    db = Journal.reader(state)
    try:
        run = db.get(run_id)
    finally:
        db.db.close()
    if run["action"] != "study" or not run["parent"]:
        raise coded("study_required", "Give the run ID of a successful training study.")
    return run["parent"]


def main(argv=None):
    args = parser().parse_args(argv)
    return gate.command(args.state, "cli:" + args.action, lambda: command(args),
                        study=vars(args) if args.action == "study" else None)


def command(args):
    db = None
    if getattr(args, "reviewer", None) is not None:
        args.reviewer = gate.person(args.reviewer)
    try:
        if args.action in ("list-topics", "create-topic", "list-profiles", "get-profile", "create-profile", "revise-profile"):
            if args.action == "list-topics":
                result = profiles.list_topics(args.state)
            elif args.action == "create-topic":
                result = profiles.create_topic(args.state, **read(args.definition))
            elif args.action == "list-profiles":
                result = gate.covered({"profiles": profiles.list_profiles(args.state, args.topic)})
            elif args.action == "get-profile":
                result = profiles.get_profile(args.state, args.profile, args.revision)
            elif args.action == "create-profile":
                request = read(args.request)
                topic = args.topic or profiles.select_default_topic(args.state, request)
                result = profiles.create_profile(args.state, topic, request, args.operation_id,
                                                 distinct_from=getattr(args, "distinct_from", None))
                related = profiles.related_candidates(args.state, result)
                if related:
                    result = {**result, "related_candidates": related}
                result = gate.covered(result)
            else:
                result = profiles.revise_profile(args.state, args.profile, read(args.changes), args.expected_revision, args.operation_id)
            print(json.dumps(standing.marked(args.state, gate.distinct_shown(result)), ensure_ascii=False, indent=2))
            return 0
        if args.action == "add-looks":
            result = exposure.add_earlier(args.state)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(not result["complete"] or result.get("shared_history_complete") is False)
        if args.action == "remove-policy-mark":
            print(json.dumps(gate.remove_mark(args.state, by=args.by, reason=args.reason), ensure_ascii=False, indent=2))
            return 0
        if args.action in ("withdraw", "lift-standing", "standing", "preflight", "monitor", "record-alerts", "acknowledge-alert", "incident"):
            result, code = standing_command(args)
            print(json.dumps(gate.covered(result) if "cli:" + args.action in gate.FILTERED and not code else result, ensure_ascii=False, indent=2))
            return code
        if args.action == "assess-family":
            write_json_result(gate.covered(standing.marked(args.state, attempts.assess(args.state, profile_id=args.idea, run_id=args.run, returns=read(args.returns) if args.returns else None,
                                                           **({"shown": 10 ** 9} if args.all else {})))),
                              args.output, what="assess-family", run_id=args.run, state=args.state)
            return 0
        if args.action in ("declare-attempts", "link-attempts", "note-attempt"):
            result = (attempts.declare(args.state, args.idea, args.count, args.by, args.note) if args.action == "declare-attempts" else
                      attempts.link(args.state, args.first, args.second, args.by, args.note) if args.action == "link-attempts" else
                      attempts.note(args.state, args.attempt, args.kind, args.by, args.note))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "release-confirmation":
            print(json.dumps(datasets.release_confirmation(args.state, args.run, args.by, args.note), ensure_ascii=False, indent=2))
            return 0
        if args.action in ("check-study", "attach-log", "review-submit", "review-resolve", "register-dataset"):
            result, code = before_opening(args)
            print(result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, indent=2))
            return code
        if args.action in ("row-trace", "blind-packet", "review-packet"):
            result = {"row-trace": blind.row_trace, "blind-packet": blind.packet, "review-packet": readiness.review_packet}[args.action](args.state, args.run)
            write_json_result({**result, **standing.shown(args.state, args.run)}, args.output, what=args.action, run_id=args.run, state=args.state)
            return 0
        if args.action in ("blind-compare", "blind-resolve"):
            result = (blind.compare(args.state, read(args.answer)) if args.action == "blind-compare"
                      else blind.resolve(args.state, args.run, args.decision, args.reviewer, args.note))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(result["blind_check"]["state"] in ("disagreed", "reject_primary"))
        if args.action == "list-datasets":
            print(json.dumps(gate.covered(operate(**vars(args), session=gate.current())), indent=2))
            return 0
        path = args.env_file or ROOT / ".env"
        needs_env = args.env_file or args.action == "verify-trace" or (
            args.action in FACTORY and (args.trace != "off" or getattr(args, "live", False)
            or (args.action == "discovery" and not args.fixture)))
        if needs_env and (args.env_file or path.is_file()):
            from dotenv import load_dotenv
            if not path.is_file():
                raise coded("file_unavailable", "Environment file unavailable.")
            with gate.host_settings():
                load_dotenv(path, override=False, interpolate=False)
        if args.action in FACTORY or args.action in ("split-dataset", "freeze-training", "approval-request", "show"):
            if args.profile and Path(args.profile).is_file():
                args.profile = Path(args.profile)
            if getattr(args, "legacy_session", None):
                args.legacy_order = legacy_order
            result = operate(**vars(args), session=gate.current())
            if args.action == "approval-request":
                write_json_result(result, args.output, what="approval-request", run_id=args.draft_id, state=args.state)
            elif args.action == "show" and args.markdown:
                print(markdown(result))
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(args.action in FACTORY and result["status"] != "ok")
        db = Journal(args.state)
        if args.action == "trial-prompt":
            lesson = lessons.get_lesson(db, args.lesson) if args.lesson is not None else None
            if lesson and not lesson["approval"]:
                raise ValueError("A person must approve the draft before it can be used in a trial.")
            task = trials.case_prompt(args.factory, args.case, lesson)
            print(db.save_prompt(args.factory, task))
            return 0
        if args.action in ("show-lesson", "approve-lesson", "adopt-lesson"):
            result = lessons.get_lesson(db, args.lesson_id) if args.action == "show-lesson" else lessons.decide(db, args)
            print(json.dumps({**result, "approval_identity": LOCAL, **standing.notes(args.state, result["source_run_id"])}, ensure_ascii=False, indent=2))
            return 0
        return inspect_run(args, db)
    except (ImportError, OSError, ValueError, LookupError, TypeError, AttributeError, RecursionError, csv.Error, subprocess.TimeoutExpired, sqlite3.Error) as exc:
        # A ValueError can be about the person's own file, for example no JSON, and then says where.
        print(clean(str(exc)) if isinstance(exc, ValueError) else told(exc), file=sys.stderr)
        if known := described(exc):  # The next line is for a program: the code of the refusal and, where there are any, its findings.
            print(json.dumps(clean(known), ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        if db:
            db.db.close()


if __name__ == "__main__":
    raise SystemExit(main())

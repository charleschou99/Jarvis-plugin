# /// script
# requires-python = ">=3.11"
# dependencies = ["cryptography==50.0.2"]
# ///
"""Local Jarvis factories. Run python run.py --help from the factories directory."""
import argparse
import csv
from getpass import getpass
import json
import os
from pathlib import Path
import subprocess
import sys

from kit import approval, datasets, engineering, lessons, research, study, trials
from kit.cli_output import write_json_result
from kit.store import Journal, clean, digest, encode, read
from kit.telemetry import Trace, readback

ROOT = Path(__file__).resolve().parent
TRIALS = {"trial-discovery": "discovery", "trial-study": "study"}
FACTORY = {"discovery": "discovery", "framing": "framing", "approve": "framing", "order": "study",
           "study": "study", "engineering": "engineering", **TRIALS}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, default=ROOT / "var")
    p.add_argument("--profile", type=Path, default=ROOT / "profiles/index-options.json")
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
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--from-run")
    cmd.add_argument("--candidate", choices=("lead", "alternative"))
    cmd.add_argument("--live", action="store_true", help="Draft the brief with the configured model")
    cmd = sub.add_parser("approve")
    cmd.add_argument("parent")
    cmd.add_argument("--signature", required=True, type=Path)
    cmd = sub.add_parser("approval-request", help="Display the exact stored brief for reviewer signing")
    cmd.add_argument("draft_id")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    cmd = sub.add_parser("sign-approval", help="Sign a displayed request on the trusted reviewer's machine")
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--reviewer", required=True)
    cmd.add_argument("--private-key", required=True, type=Path)
    cmd.add_argument("--encrypted-key", action="store_true")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    sub.add_parser("list-datasets", help="List server-resolved study snapshots")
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
    cmd.add_argument("--unverified-source", choices=("local_csv", "inline_mcp_rows"), default="local_csv")
    cmd = sub.add_parser("engineering")
    cmd.add_argument("--repo", type=Path, required=True)
    cmd.add_argument("--ticket", required=True)
    cmd.add_argument("--file", action="append", required=True)
    cmd.add_argument("--check", required=True, type=json.loads, help="Trusted command as a JSON argument array")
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


def completed(db, run_id, action):
    run = db.get(run_id)
    if run["action"] != action or run["status"] != "ok":
        raise ValueError(f"A successful {action} run is required.")
    return run["output"]


def require_approval(db, approval_id):
    stored = completed(db, approval_id, "approve")
    draft_id = db.get(approval_id)["parent"]
    if not draft_id:
        raise ValueError("The approval must reference its original draft.")
    request = approval.review_request(draft_id, completed(db, draft_id, "framing"))
    verified = approval.verify(request, stored.get("certificate"), os.environ.get("JARVIS_REVIEWERS_FILE"))
    if stored != verified:
        raise ValueError("The journal approval differs from the verified approval.")
    return verified


def study_inputs(args, *, allow_unverified_rows):
    registered_ids = (args.dataset_id, args.ledger_dataset_id, args.marks_dataset_id)
    local_paths = (args.data, args.ledger, args.marks)
    registered = any(item is not None for item in registered_ids)
    if registered and any(path is not None for path in local_paths):
        raise ValueError("Choose registered snapshots or unverified CSVs for the entire study.")
    inputs = registered_ids if registered else local_paths
    if inputs[0] is None or (inputs[1] is None) != (inputs[2] is None):
        raise ValueError("Provide observations and, for P&L, both ledger and marks.")
    if not registered and not allow_unverified_rows:
        raise ValueError("Unverified study inputs are disabled. Supply a registered dataset ID.")
    catalog = datasets.registry(ROOT) if registered else None
    payload = {}
    provenance = {}
    for field, kind, value in zip(("rows", "ledger", "marks"), datasets.KINDS, inputs):
        if value is not None:
            if registered:
                rows, data = datasets.snapshot(catalog, value, kind)
            else:
                rows, data = datasets.unregistered(value, kind, args.unverified_source)
            payload[field] = rows
            provenance[kind] = data
    return {**payload, "input_provenance": provenance}


def legacy_order(sid, desk):
    path = ROOT.parent / "research/question-framing"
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
            "proposed_method": "Select a desk recipe matching the exact approved metrics, window and benchmark.",
            "required_inputs": b["instruments"], "checks": [m["definition"] for m in b["metrics"]],
            "risk": desk["risk"], "deliverable": b["desired_output"], "approval_evidence": "legacy_planning_only",
            "data_decisions": ["Researcher must map and approve a compatible executable recipe."]}


def execute(args, db, desk, trace, payload):
    action = args.action
    if action in TRIALS:
        return trials.check_answer(payload["case"], payload["answer"])
    if action == "discovery":
        return research.discovery(payload["packet"], trace, read(args.fixture) if args.fixture else None)
    if action == "framing":
        selected = None
        if bool(args.from_run) != bool(args.candidate):
            raise ValueError("Select a discovery run and a specific candidate together.")
        if args.from_run:
            result = completed(db, args.from_run, "discovery")
            if args.candidate not in result["candidates"]:
                raise ValueError("This discovery run did not produce that candidate.")
            selected = {"discovery_run": args.from_run, "candidate": args.candidate,
                        "idea": result["candidates"][args.candidate], "packet_sha256": result["packet_sha256"]}
        return research.frame(payload["request"], desk, trace, selected, args.live)
    if action == "approve":
        request = approval.review_request(args.parent, completed(db, args.parent, "framing"))
        return approval.verify(request, read(args.signature), os.environ.get("JARVIS_REVIEWERS_FILE"))
    if action == "order":
        if args.legacy_session:
            return legacy_order(args.legacy_session, desk)
        return research.work_order(require_approval(db, args.parent), desk)
    if action == "study":
        order = completed(db, args.parent, "order")
        approval_id = db.get(args.parent)["parent"]
        if not approval_id:
            raise ValueError("The work order requires a signed approval. Frame and approve a new draft.")
        verified_order = research.work_order(require_approval(db, approval_id), desk)
        if order != verified_order:
            raise ValueError("The journal order differs from the order derived from the signed approval.")
        result = study.analyze(verified_order, payload["rows"], payload.get("ledger"), payload.get("marks"))
        return {**result, "input_provenance": payload["input_provenance"]}
    if not args.ticket.strip():
        raise ValueError("The engineering ticket is empty.")
    change = engineering.collect_change(args.repo, args.file, args.check)
    return {"ticket": args.ticket, **engineering.verify_change(args.repo, change)}


def run(args, db, *, allow_unverified_rows):
    factory = FACTORY[args.action]
    parent = getattr(args, "parent", None) or getattr(args, "from_run", None)
    stored_parent = parent if parent and db.db.execute("SELECT 1 FROM runs WHERE id=?", (parent,)).fetchone() else None
    arguments = {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()
                 if k not in ("env_file", "state", "profile", "config", "check")}
    identifiers = {"arguments": arguments}
    try:
        config = read(args.config)[factory]
        research.required_text(config, ("trace_name", "environment", "credentials_prefix"))
        if not isinstance(config["tags"], list) or not all(isinstance(tag, str) for tag in config["tags"]):
            raise ValueError("Trace tags must be a list of strings.")
        desk = read(args.profile)
        if isinstance(desk["recipe"], str):
            desk["recipe"] = read(args.profile.parent / desk["recipe"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        info = {"status": "off", "factory": factory}
        rid = db.start(factory, args.action, stored_parent,
                       {**identifiers, "profile": str(args.profile), "config": str(args.config)}, info)
        output = {"error": clean(str(exc)), "type": "configuration"}
        db.finish(rid, "failed", output, info, {"criteria": args.action + "/v1", "verdict": "provisional_fail"})
        return {"run_id": rid, "factory": factory, "status": "failed", "trace": "off", "output": output}, 1
    if args.action in TRIALS:
        config["tags"] = [*config["tags"], "manual-trial", "harness-" + args.harness]
    trace = Trace(factory, args.action, config, args.trace)
    # Keep the identifying arguments as evidence even when the full input cannot be recorded.
    rid = db.start(factory, args.action, stored_parent, identifiers, trace.info)
    payload = {"desk": desk, "arguments": dict(arguments)}
    input_error = None
    try:
        if parent and stored_parent is None:
            raise ValueError("Unknown run ID.")
        if args.action == "engineering":
            payload["arguments"]["check"] = args.check
        if args.action in TRIALS:
            try:
                answer = read(args.answer)
            except ValueError:
                answer = args.answer.read_text(encoding="utf-8-sig")
            payload["answer"] = answer
            if args.prompt:
                task = db.load_prompt(factory, args.prompt)
            else:
                # Older clients submit only the baseline case hash and may use a separate prompt journal.
                key = answer.get("case_sha256") if isinstance(answer, dict) else None
                task = db.load_prompt(factory, key, required=False) if isinstance(key, str) else None
                if not task or task["case"] != factory + "/v1" or "lesson" in task:
                    task = trials.case_prompt(factory)
            payload["case"] = task
        for field in ("packet", "request"):
            if getattr(args, field, None):
                payload[field] = read(getattr(args, field))
        if args.action == "study":
            payload.update(study_inputs(args, allow_unverified_rows=allow_unverified_rows))
        with db.db:
            db.db.execute("UPDATE runs SET input=? WHERE id=?", (encode(clean(payload)), rid))
    except (OSError, ValueError, TypeError, csv.Error) as exc:
        input_error = exc
        payload = identifiers
    trace.start(rid, payload, stored_parent)
    try:
        if input_error is not None:
            raise input_error
        output = execute(args, db, desk, trace, payload)
        status = "ok"
        checks = {"criteria": args.action + "/v1", "verdict": "provisional_pass"}
    except Exception as exc:
        status = "failed"
        output = {"error": clean(str(exc)), "type": type(exc).__name__}
        checks = {"criteria": args.action + "/v1", "verdict": "provisional_fail", "failure": output}
    trace.finish(output, checks, status)
    db.finish(rid, status, output, trace.info, checks)
    return {"run_id":rid, "factory":FACTORY[args.action], "status":status, "trace":trace.info["status"],
            "trace_url":trace.info.get("url"), "output":output}, 0 if status == "ok" else 1


def evidence(db, run):
    checks = next((e["details"] for e in db.entries(run["id"]) if e["kind"] == "eval"), None)
    return checks, digest({"input":run["input"], "output":run["output"], "checks":checks})


def markdown(value, depth=0):
    if isinstance(value, dict):
        lines = []
        for key, field in value.items():
            name = key.replace("_", " ").capitalize()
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
                             "trace": run["telemetry"]["status"], "url": run["telemetry"].get("url")})
        print(json.dumps(attempts, ensure_ascii=False, indent=2))
        return 0
    if args.action == "journal":
        for item in db.entries(args.run):
            print(encode(item))
        return 0
    if args.action == "resolve":
        issue = db.db.execute("SELECT * FROM events WHERE seq=? AND kind='issue'", (args.issue,)).fetchone()
        checked = db.get(args.verified_by_run)
        if not issue or checked["status"] != "ok":
            raise ValueError("Reference the issue and a successful verification run.")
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
    events = list(db.entries(args.run))
    resolved = {e["details"]["issue"] for e in events if e["kind"] == "resolution"}
    result = {"run_id":args.run, "status":stored["status"], "factory":stored["factory"], "output":stored["output"],
              "eval":checks, "evidence_sha256":fingerprint, "trace":stored["telemetry"]["status"],
              "open_issues":[e for e in events if e["kind"] == "issue" and e["seq"] not in resolved],
              "human_reviews":[{"event_id": e["seq"], **e["details"]} for e in events if e["kind"] == "human_review"]}
    if stored["action"] in TRIALS:
        result["trial"] = stored["input"]
        result["lesson_ids"] = [e["seq"] for e in events if e["kind"] == "lesson_draft"]
    print(markdown(result) if args.markdown else json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    db = None
    # Only the inherited launch environment can opt in, even when dotenv is loaded.
    allow_unverified_rows = os.environ.get("JARVIS_ALLOW_UNVERIFIED_ROWS") == "1"
    try:
        if args.action == "sign-approval":
            request = read(args.request)
            checked = approval.review_request(request["draft_id"], request)
            research.approve(checked, checked["brief_sha256"], args.reviewer)
            print(json.dumps(checked, ensure_ascii=True, indent=2), file=sys.stderr)
            print("Type approve to sign this exact brief: ", end="", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip() != "approve":
                raise ValueError("Signature cancelled.")
            password = getpass("Reviewer key password: ").encode() if args.encrypted_key else None
            signed = approval.sign(checked, args.reviewer, args.private_key, password)
            write_json_result(signed, args.output)
            return 0
        if args.action == "list-datasets":
            entries = datasets.registry(ROOT)
            print(json.dumps({"datasets": [datasets.metadata(identifier, entry)
                                           for identifier, entry in entries.items()]}, indent=2))
            return 0
        path = args.env_file or ROOT / ".env"
        if not args.env_file and not path.is_file() and (ROOT.parent / "research/question-framing").is_dir():
            path = ROOT.parent / ".env"
        needs_env = args.env_file or args.action == "verify-trace" or (
            args.action in FACTORY and (args.trace != "off" or getattr(args, "live", False)
            or (args.action == "discovery" and not args.fixture)))
        if needs_env and (args.env_file or path.is_file()):
            from dotenv import load_dotenv
            if not path.is_file():
                raise ValueError("Environment file unavailable.")
            load_dotenv(path, override=False, interpolate=False)
        db = Journal(args.state)
        if args.action == "approval-request":
            request = approval.review_request(args.draft_id, completed(db, args.draft_id, "framing"))
            write_json_result(request, args.output)
            return 0
        if args.action == "trial-prompt":
            lesson = lessons.get_lesson(db, args.lesson) if args.lesson is not None else None
            if lesson and not lesson["approval"]:
                raise ValueError("A person must approve the draft before it can be used in a trial.")
            task = trials.case_prompt(args.factory, args.case, lesson)
            print(db.save_prompt(args.factory, task))
            return 0
        if args.action in ("show-lesson", "approve-lesson", "adopt-lesson"):
            result = lessons.get_lesson(db, args.lesson_id) if args.action == "show-lesson" else lessons.decide(db, args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action in FACTORY:
            result, code = run(args, db, allow_unverified_rows=allow_unverified_rows)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return code
        return inspect_run(args, db)
    except (ImportError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(clean(str(exc)), file=sys.stderr)
        return 1
    finally:
        if db:
            db.db.close()


if __name__ == "__main__":
    raise SystemExit(main())

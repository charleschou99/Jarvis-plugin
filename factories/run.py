# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Local Jarvis factories. Run python run.py --help from the factories directory."""
import argparse
import csv
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

from kit import approval, datasets, engineering, human_bind, lessons, profiles, recipe_review, research, study, trials
from kit.cli_output import write_json_result
from kit.store import Journal, clean, digest, encode, read
from kit.telemetry import Trace, readback

ROOT = Path(__file__).resolve().parent
TRIALS = {"trial-discovery": "discovery", "trial-study": "study"}
FACTORY = {"discovery": "discovery", "framing": "framing", "approve": "framing", "order": "study",
           "study": "study", "engineering": "engineering", "recipe-review": "engineering", **TRIALS}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, default=ROOT / "var")
    p.add_argument("--profile", help="Research profile ID, revision JSON file, or legacy configuration file")
    p.add_argument("--topic", help="Topic ID for discovery or a new research idea")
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
    sub.add_parser("list-topics")
    cmd = sub.add_parser("create-topic")
    cmd.add_argument("definition", type=Path)
    sub.add_parser("list-profiles")
    sub.add_parser("get-profile")
    cmd = sub.add_parser("create-profile")
    cmd.add_argument("request", type=Path)
    cmd.add_argument("--operation-id", required=True)
    cmd = sub.add_parser("revise-profile")
    cmd.add_argument("changes", type=Path)
    cmd.add_argument("--expected-revision", type=int, required=True)
    cmd.add_argument("--operation-id", required=True)
    cmd = sub.add_parser("approve")
    cmd.add_argument("parent")
    cmd.add_argument("--hash", required=True, help="Hash of the reviewed brief")
    cmd.add_argument("--reviewer", default="Researcher")
    cmd = sub.add_parser("bind-approval", help="Bind a staged brief from the controlling terminal")
    cmd.add_argument("parent")
    cmd.add_argument("--reviewer", default="Researcher")
    cmd = sub.add_parser("approval-request", help="Display the exact stored brief for review")
    cmd.add_argument("draft_id")
    cmd.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    sub.add_parser("list-datasets", help="List server-resolved study snapshots")
    cmd = sub.add_parser("split-dataset", help="Record an immutable chronological split before analysis")
    cmd.add_argument("dataset_id")
    cmd.add_argument("--date-column", default="date")
    cmd.add_argument("--training-through", required=True)
    cmd = sub.add_parser("freeze-training", help="Freeze the approved choices and inputs of a successful training run")
    cmd.add_argument("run")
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
    cmd.add_argument("--partition", choices=("training", "holdout"), default="training")
    cmd.add_argument("--unverified-source", choices=("local_csv", "inline_mcp_rows"), help=argparse.SUPPRESS)
    cmd = sub.add_parser("engineering")
    cmd.add_argument("--repo", type=Path, required=True)
    cmd.add_argument("--ticket", required=True)
    cmd.add_argument("--file", action="append", required=True)
    cmd.add_argument("--check", required=True, type=json.loads, help="Trusted command as a JSON argument array")
    cmd = sub.add_parser("recipe-review", help="Verify and journal a generated recipe candidate for human review")
    cmd.add_argument("--recipe", required=True, help="Filename in factories/recipes")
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
    return approval.validate(request, stored)


def saved_profile(args, db, request):
    """Load the profile revision a profile-bound brief names. Older briefs have none."""
    brief = request["brief"]
    if "profile_sha256" not in brief:
        return None
    stored = db.get(request["draft_id"])["input"].get("profile_snapshot")
    if isinstance(stored, dict) and stored.get("profile_sha256") == brief["profile_sha256"]:
        return stored
    return profiles.get_profile(args.state, brief.get("profile_id"), brief.get("revision"))


def study_inputs(args, db, order):
    if any(path is not None for path in (args.data, args.ledger, args.marks)):
        raise ValueError("Unverified CSV inputs cannot bypass splitting. Register the snapshots and record their splits.")
    if args.dataset_id is None or (args.ledger_dataset_id is None) != (args.marks_dataset_id is None):
        raise ValueError("Provide observations and, for P&L, both ledger and marks.")
    identifiers = dict(zip(datasets.KINDS, (args.dataset_id, args.ledger_dataset_id, args.marks_dataset_id)))
    catalog = datasets.registry(ROOT)
    records = {kind: datasets.require_split(db, catalog, identifier, kind)
               for kind, identifier in identifiers.items() if identifier is not None}
    cutoffs = {record["rule"]["training_through"] for record in records.values()}
    if len(cutoffs) != 1:
        raise ValueError("Study inputs must share the same training cutoff.")

    if any(record["rule"]["date_column"] != "date" for kind, record in records.items() if kind != "observations"):
        raise ValueError("Split P&L inputs on their accounting date column.")
    method = profiles.analysis_method(order)
    if method.get("session_column") and method["session_column"] != records["observations"]["rule"]["date_column"]:
        raise ValueError("Split the observations on the approved recipe's session column.")

    training_ids = {kind: record["partitions"]["training"]["partition_id"] for kind, record in records.items()}
    freezes = [datasets.frozen_training(db, identifiers[kind]) for kind in records]
    matches = [receipt is not None and receipt["order_id"] == args.parent
               and receipt["training_partitions"] == training_ids for receipt in freezes]
    if args.partition == "holdout" and not all(matches):
        raise ValueError("Freeze a successful training run for this work order and these exact inputs before holdout.")
    if any(receipt and not matches[index] for index, receipt in enumerate(freezes)):
        raise ValueError("Training choices for these datasets have already been frozen.")

    payload = {}
    if args.partition == "holdout":
        receipt = freezes[0]
        training = completed(db, receipt["training_run_id"], "study")
        if digest(training) != receipt["training_output_sha256"]:
            raise ValueError("The frozen training run no longer matches its recorded output.")
        payload["training_run_id"] = receipt["training_run_id"]
        if "fitted_parameters" in training:
            payload["fitted_parameters"] = training["fitted_parameters"]
        records = {kind: datasets.reveal_holdout(db, identifiers[kind]) for kind in records}
    provenance = {}
    for kind, record in records.items():
        partition = record["partitions"][args.partition]
        payload["rows" if kind == "observations" else kind] = datasets.partition_rows(db, partition)
        provenance[kind] = {**datasets.input_provenance(record["source"], partition), "role": args.partition,
                            "training_through": record["rule"]["training_through"]}
    if args.partition == "holdout" and method.get("prior_session_reference") is True:
        selected = datasets.partition_rows(db, records["observations"]["partitions"]["training"])
        anchor = selected[-1]
        payload["prior_session_reference"] = {name: anchor[name] for name in method["required_inputs"]}
    return {**payload, "input_provenance": provenance}


def verified_order(args, db, desk):
    order = completed(db, args.parent, "order")
    approval_id = db.get(args.parent)["parent"]
    if not approval_id:
        raise ValueError("The work order requires a recorded approval. Frame and approve a new draft.")
    approved = require_approval(db, approval_id)
    verified = research.work_order(approved, saved_profile(args, db, approved) or desk)
    if order != verified:
        raise ValueError("The journal order differs from the order derived from the recorded approval.")
    return verified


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
            "proposed_method": "Select an analysis method matching the exact approved metrics, window and benchmark.",
            "required_inputs": b["instruments"], "checks": [m["definition"] for m in b["metrics"]],
            "risk": desk["risk"], "deliverable": b["desired_output"], "approval_evidence": "legacy_planning_only",
            "data_decisions": ["Researcher must map and approve a compatible executable analysis method."]}


def execute(args, db, desk, trace, payload):
    action = args.action
    if action in TRIALS:
        return trials.check_answer(payload["case"], payload["answer"])
    if action == "discovery":
        return research.discovery(payload["packet"], trace, read(args.fixture) if args.fixture else None, topic=desk)
    if action == "framing":
        result = profiles.frame(payload["profile_snapshot"])
        if args.live and result["readiness"] == "review":
            review = research.cold_review(research.provider(), trace, payload["profile_snapshot"]["research"],
                                          payload["profile_snapshot"]["topic_snapshot"], result["brief"])
            result["cold_review"] = review
            if review["questions"]:
                raise ValueError("Revise the research profile before approval: " + " ".join(review["questions"]))
        return result
    if action == "approve":
        if not human_bind.accepted(getattr(args, "human_bind", None)):
            raise ValueError(human_bind.REFUSAL)
        approval.require_current_review(args.state, args.parent)
        request = approval.review_request(args.parent, completed(db, args.parent, "framing"))
        return approval.record(request, args.hash, args.reviewer, saved_profile(args, db, request))
    if action == "order":
        if args.legacy_session:
            return legacy_order(args.legacy_session, desk)
        approved = require_approval(db, args.parent)
        return research.work_order(approved, saved_profile(args, db, approved) or desk)
    if action == "study":
        order = verified_order(args, db, desk)
        result = study.analyze(order, payload["rows"], payload.get("ledger"), payload.get("marks"),
                               prior_session_reference=payload.get("prior_session_reference"),
                               partition=args.partition, fitted_parameters=payload.get("fitted_parameters"))
        return {**result, **{key: payload[key] for key in ("input_provenance", "training_run_id") if key in payload}}
    if action == "recipe-review":
        if not args.profile or args.revision is None:
            raise ValueError("Select a saved idea with --profile and --revision before recipe verification.")
        return recipe_review.prepare(ROOT, db, desk, args.recipe, args.dataset_id, args.file, args.check)
    if not args.ticket.strip():
        raise ValueError("The engineering ticket is empty.")
    change = engineering.collect_change(args.repo, args.file, args.check)
    return {"ticket": args.ticket, **engineering.verify_change(args.repo, change)}


def load_context(args, db, parent):
    if args.profile:
        path = Path(args.profile)
        if path.is_file() or path.suffix == ".json":
            value = profiles.legacy_context(path)
            if value.get("schema_version") == 2 and "profile_id" in value:
                return profiles.validate_profile(value)
            return value
        return profiles.get_profile(args.state, args.profile, args.revision)
    if parent and args.action in ("approve", "order", "study"):
        source = db.get(parent)["input"]
        if "profile_snapshot" in source:
            return source["profile_snapshot"]
        if "desk" in source:
            return source["desk"]
    if args.topic:
        return profiles.get_topic(args.state, args.topic)
    return profiles.legacy_context(ROOT / "profiles/index-options.json")


def prepare_profile(args, db, context, request):
    discovery = None
    if bool(args.from_run) != bool(args.candidate):
        raise ValueError("Select a discovery run and a specific candidate together.")
    if args.from_run:
        run = db.get(args.from_run)
        if run["action"] != "discovery" or run["status"] != "ok":
            raise ValueError("A successful discovery run is required.")
        discovery = profiles.discovery_selection(args.from_run, args.candidate, run["input"], run["output"])
    if "profile_id" in context:
        profiles.validate_framing_selection(context, args.topic, discovery)
        # A request sent with a saved profile only confirms it. Blank fields assert nothing.
        stated = {key: value for key, value in (request or {}).items() if not profiles.blank(value)}
        if "analysis_method" in stated:
            stated["analysis_method"] = profiles.bind_method(stated["analysis_method"])
        if any(context["research"].get(key) != value for key, value in stated.items()):
            raise ValueError("Revise the profile before framing changed research settings.")
        return context
    if request is None:
        raise ValueError("Supply a research question or select an existing profile.")
    selected = None
    if discovery is not None:
        discovery_topic, selected = discovery
        if args.topic and args.topic != discovery_topic:
            raise ValueError("The discovery run belongs to another topic.")
        if args.profile:
            if profiles.context_topic_id(context) != discovery_topic:
                raise ValueError("The discovery run belongs to another topic.")
        else:
            discovery_context = run["input"].get("desk")
            if (discovery_context and discovery_context.get("schema_version") != 2
                    and discovery_topic not in profiles.BUILT_INS):
                context = discovery_context
            else:
                context = profiles.get_topic(args.state, discovery_topic)
    if context.get("schema_version") == 2:
        topic = context
        source_override = None
    else:
        topic = profiles.topic_from_legacy(args.topic or profiles.context_topic_id(context), context)
        source_override = topic
    return profiles.create_profile(args.state, topic["topic_id"], request, args.operation_id,
                                   selected, source_override)


def run(args, db):
    factory = FACTORY[args.action]
    parent = getattr(args, "parent", None) or getattr(args, "from_run", None)
    stored_parent = parent if parent and db.db.execute("SELECT 1 FROM runs WHERE id=?", (parent,)).fetchone() else None
    arguments = {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()
                 if k not in ("env_file", "state", "profile", "config", "check", "human_bind")}
    identifiers = {"arguments": arguments}
    try:
        config = read(args.config)[factory]
        research.required_text(config, ("trace_name", "environment", "credentials_prefix"))
        if not isinstance(config["tags"], list) or not all(isinstance(tag, str) for tag in config["tags"]):
            raise ValueError("Trace tags must be a list of strings.")
        desk = load_context(args, db, stored_parent)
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
        if args.action in ("engineering", "recipe-review"):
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
        if args.action == "framing":
            profile = prepare_profile(args, db, desk, payload.get("request"))
            payload.pop("desk")
            payload["profile_snapshot"] = profile
            payload["request"] = profile["research"]
            desk = profile
        elif "profile_id" in desk:
            payload.pop("desk")
            payload["profile_snapshot"] = desk
        if args.action == "study":
            payload.update(study_inputs(args, db, verified_order(args, db, desk)))
        with db.db:
            db.db.execute("UPDATE runs SET input=? WHERE id=?", (encode(clean(payload)), rid))
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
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


def frame_once(args, db):
    args.operation_id = args.operation_id or uuid.uuid4().hex
    profiles.operation(args.operation_id)
    with profiles.framing_lock(args.state):
        try:
            request = read(args.request) if args.request else None
        except (OSError, ValueError):
            return run(args, db)
        signature = digest({"request": request, "profile": args.profile, "revision": args.revision,
                            "topic": args.topic, "discovery": args.from_run, "candidate": args.candidate,
                            "live": args.live})
        rows = db.db.execute("SELECT * FROM runs WHERE action='framing' AND "
                             "json_extract(input, '$.arguments.operation_id')=? ORDER BY created",
                             (args.operation_id,)).fetchall()
        for row in rows:
            recorded = json.loads(row["input"])["arguments"].get("operation_signature")
            if recorded != signature:
                raise ValueError("This operation ID was used for different framing settings.")
            if row["status"] == "ok":
                return {"run_id": row["id"], "factory": row["factory"], "status": "ok",
                        "trace": json.loads(row["telemetry"])["status"], "output": json.loads(row["output"])}, 0
        args.operation_signature = signature
        return run(args, db)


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


def approval_runs(db, draft_id):
    rows = db.db.execute(
        "SELECT id, output, telemetry FROM runs WHERE parent=? AND action='approve' AND status='ok' "
        "ORDER BY created, id",
        (draft_id,),
    ).fetchall()
    found = []
    for row in rows:
        output = json.loads(row["output"])
        if output.get("decision") == "approve":
            found.append((row["id"], output, json.loads(row["telemetry"])))
    return found


def show_approval(run_id, output, telemetry):
    return {"run_id": run_id, "factory": "framing", "status": "ok", "trace": telemetry.get("status"),
            "trace_url": telemetry.get("url"), "output": output}


def bind_approval(args, db):
    """Validate the staged draft, then bind it only after the controlling terminal confirms its hash."""
    if not isinstance(args.reviewer, str) or not 1 <= len(args.reviewer.strip()) <= 100:
        raise ValueError("Enter a reviewer name of 1 to 100 characters.")
    args.reviewer = args.reviewer.strip()
    approval.require_current_review(args.state, args.parent)
    request = approval.review_request(args.parent, completed(db, args.parent, "framing"))
    # Reject an unready or altered draft before prompting. This does not write an approval.
    approval.record(request, request["brief_sha256"], args.reviewer, saved_profile(args, db, request))
    existing = approval_runs(db, args.parent)
    if existing:
        run_id, output, telemetry = existing[0]
        if output.get("reviewer") != args.reviewer:
            raise ValueError("A different reviewer already approved this draft.")
        if output.get("brief_sha256") != request["brief_sha256"]:
            raise ValueError("The stored approval differs from the exact reviewed draft.")
        print(json.dumps(show_approval(run_id, output, telemetry), ensure_ascii=False, indent=2))
        return 0
    args.human_bind = human_bind.confirm(request["draft_id"], request["brief_sha256"])
    args.action = "approve"
    args.hash = request["brief_sha256"]
    existing = approval_runs(db, args.parent)
    if existing:
        run_id, output, telemetry = existing[0]
        if output.get("reviewer") != args.reviewer:
            raise ValueError("A different reviewer already approved this draft.")
        print(json.dumps(show_approval(run_id, output, telemetry), ensure_ascii=False, indent=2))
        return 0
    result, code = run(args, db)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


def main(argv=None):
    args = parser().parse_args(argv)
    db = None
    try:
        if args.action in ("list-topics", "create-topic", "list-profiles", "get-profile", "create-profile", "revise-profile"):
            if args.action == "list-topics":
                result = profiles.list_topics(args.state)
            elif args.action == "create-topic":
                result = profiles.create_topic(args.state, **read(args.definition))
            elif args.action == "list-profiles":
                result = {"profiles": profiles.list_profiles(args.state, args.topic)}
            elif args.action == "get-profile":
                result = profiles.get_profile(args.state, args.profile, args.revision)
            elif args.action == "create-profile":
                result = profiles.create_profile(args.state, args.topic or "index-options", read(args.request), args.operation_id)
            else:
                result = profiles.revise_profile(args.state, args.profile, read(args.changes), args.expected_revision, args.operation_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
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
        if args.action in ("split-dataset", "freeze-training"):
            if args.action == "split-dataset":
                result = datasets.split(db, datasets.registry(ROOT), args.dataset_id, args.date_column, args.training_through)
            else:
                result = datasets.freeze_training(db, db.get(args.run))
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.action == "approval-request":
            request = approval.review_request(args.draft_id, completed(db, args.draft_id, "framing"))
            write_json_result(request, args.output)
            return 0
        if args.action == "bind-approval":
            return bind_approval(args, db)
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
            if args.action == "framing":
                result, code = frame_once(args, db)
            else:
                result, code = run(args, db)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return code
        return inspect_run(args, db)
    except (ImportError, OSError, ValueError, KeyError, TypeError, csv.Error, subprocess.TimeoutExpired, sqlite3.Error) as exc:
        print(clean(str(exc)), file=sys.stderr)
        return 1
    finally:
        if db:
            db.db.close()


if __name__ == "__main__":
    raise SystemExit(main())

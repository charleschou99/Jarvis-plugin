"""Journaled research operations shared by MCP, the demo and the developer CLI."""
import csv
import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

from . import approval, datasets, profiles, research, study
from .store import Journal, clean, digest, encode, read
from .telemetry import Trace

ROOT = Path(__file__).resolve().parents[1]
TRIALS = {"trial-discovery": "discovery", "trial-study": "study"}
FACTORY = {"discovery": "discovery", "framing": "framing", "approve": "framing", "order": "study",
           "study": "study", "engineering": "engineering", "recipe-review": "engineering", **TRIALS}


def dataset_catalog(state, bundled_only):
    """Registered datasets, plus approved proposals only when JARVIS_RECEIPTS is "1" or "true"."""
    if os.environ.get("JARVIS_RECEIPTS", "").strip().lower() in ("1", "true"):
        from . import dataset_proposals
        return dataset_proposals.catalog(state, root=ROOT, bundled_only=bundled_only)
    return datasets.registry(ROOT, bundled_only=bundled_only)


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
    catalog = dataset_catalog(args.state, args.bundled_only)
    records = {kind: datasets.require_split(db, catalog, identifier, kind)
               for kind, identifier in identifiers.items() if identifier is not None}
    method = profiles.analysis_method(order)
    rules = [record["rule"] for record in records.values()]
    capability = datasets.validate_method_split(method, records["observations"]["rule"], ROOT)
    if capability == "user_hash":
        if len(records) != 1:
            raise ValueError("User-level studies accept observation inputs only.")
    else:
        if any(rule.get("kind") != "chronological" for rule in rules):
            raise ValueError("This analysis requires chronological splits.")
        if len({rule["training_through"] for rule in rules}) != 1:
            raise ValueError("Study inputs must share the same training cutoff.")
        if any(record["rule"]["date_column"] != "date" for kind, record in records.items() if kind != "observations"):
            raise ValueError("Split P&L inputs on their accounting date column.")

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
    provenance = {}
    for kind, record in records.items():
        partition = record["partitions"][args.partition]
        payload["rows" if kind == "observations" else kind] = datasets.partition_rows(db, partition)
        provenance[kind] = datasets.partition_provenance(record, args.partition)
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


def execute(args, db, desk, trace, payload):
    action = args.action
    if action in TRIALS:
        from . import trials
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
        approval.require_current_review(args.state, args.parent)
        request = approval.review_request(args.parent, completed(db, args.parent, "framing"))
        return approval.record(request, args.hash, args.reviewer, saved_profile(args, db, request))
    if action == "order":
        if args.legacy_session:
            return args.legacy_order(args.legacy_session, desk)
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
        if not (ROOT / "kit/recipe_review.py").is_file():
            raise ValueError("Run prepare-recipe in a Jarvis Git checkout using the same JARVIS_STATE_DIR.")
        from . import recipe_review
        return recipe_review.prepare(ROOT, db, desk, args.recipe, args.dataset_id, args.file, args.check)
    if action != "engineering" or not args.ticket.strip():
        raise ValueError("The engineering ticket is empty.")
    from . import engineering
    change = engineering.collect_change(args.repo, args.file, args.check)
    return {"ticket": args.ticket, **engineering.verify_change(args.repo, change)}


def load_context(args, db, parent):
    if args.profile:
        path = Path(args.profile)
        if path.suffix == ".json" or isinstance(args.profile, Path):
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
    if args.action == "framing" and getattr(args, "request", None) is not None:
        try:
            request = args.request if isinstance(args.request, dict) else read(args.request)
        except (OSError, ValueError, TypeError):
            # The normal input phase records malformed requests with their trace.
            request = None
        return profiles.get_topic(args.state, profiles.select_default_topic(args.state, request))
    return profiles.get_topic(args.state, "general")


def prepare_profile(args, db, context, request):
    discovery = None
    if bool(args.from_run) != bool(args.candidate):
        raise ValueError("Select a discovery run and a specific candidate together.")
    if args.from_run:
        run = db.get(args.from_run)
        if run["action"] != "discovery" or run["status"] != "ok":
            raise ValueError("A successful discovery run is required.")
        discovery = profiles.discovery_selection(args.from_run, args.candidate, run["input"], run["output"])
    saved = "profile_id" in context
    if saved and profiles.matches_framing_selection(context, args.topic, discovery):
        # A request sent with a saved profile only confirms it. Blank fields assert nothing.
        stated = {key: value for key, value in (request or {}).items() if not profiles.blank(value)}
        if "analysis_method" in stated:
            stated["analysis_method"] = profiles.bind_method(stated["analysis_method"])
        if any(context["research"].get(key) != value for key, value in stated.items()):
            raise ValueError("Revise the profile before framing changed research settings.")
        return context
    if request is None:
        if not saved:
            raise ValueError("Supply a research question or select an existing profile.")
        question = run["output"].get("theme") if discovery is not None else None
        request = {"question": question or context["research"]["question"]}
    selected = None
    source_override = None
    if discovery is not None:
        discovery_topic, selected = discovery
        if args.topic and args.topic != discovery_topic:
            raise ValueError("The discovery run belongs to another topic.")
        if args.profile and not saved:
            if profiles.context_topic_id(context) != discovery_topic:
                raise ValueError("The discovery run belongs to another topic.")
        else:
            discovery_context = run["input"].get("desk")
            if (discovery_context and discovery_context.get("schema_version") != 2
                    and discovery_topic not in profiles.BUILT_INS):
                context = discovery_context
            elif saved and "profile_snapshot" in run["input"]:
                context = run["input"]["profile_snapshot"]["topic_snapshot"]
                source_override = context
            else:
                context = profiles.get_topic(args.state, discovery_topic)
    elif saved:
        context = profiles.get_topic(args.state, args.topic)
    if context.get("schema_version") == 2:
        topic = context
    else:
        topic = profiles.topic_from_legacy(args.topic or profiles.context_topic_id(context), context)
        source_override = topic
    return profiles.create_profile(args.state, topic["topic_id"], request, args.operation_id,
                                   selected, source_override, getattr(args, "distinct_from", None))


def run(args, db):
    factory = FACTORY[args.action]
    parent = getattr(args, "parent", None) or getattr(args, "from_run", None)
    stored_parent = parent if parent and db.contains(parent) else None
    arguments = {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()
                 if k not in ("env_file", "state", "profile", "config", "check", "legacy_order", "bundled_only")}
    for field in ("packet", "request"):
        if isinstance(arguments.get(field), dict):
            arguments[field] = "inline"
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
        return {"run_id": rid, "factory": factory, "status": "failed", "trace": "off", "output": output}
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
            from . import trials
            payload.update(trials.submission(db, factory, args.answer, args.prompt))
        for field in ("packet", "request"):
            if (value := getattr(args, field, None)) is not None:
                payload[field] = value if isinstance(value, dict) else read(value)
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
        with db.write():
            db.db.execute("UPDATE runs SET input=? WHERE id=?", (encode(clean(payload)), rid))
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        db.remaining()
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
        db.remaining()
        status = "failed"
        output = {"error": clean(str(exc)), "type": type(exc).__name__}
        checks = {"criteria": args.action + "/v1", "verdict": "provisional_fail", "failure": output}
    trace.finish(output, checks, status)
    db.finish(rid, status, output, trace.info, checks)
    return {"run_id":rid, "factory":FACTORY[args.action], "status":status, "trace":trace.info["status"],
            "trace_url":trace.info.get("url"), "output":output}


def frame_once(args, db):
    args.operation_id = args.operation_id or uuid.uuid4().hex
    profiles.operation(args.operation_id)
    with profiles.framing_lock(args.state):
        try:
            request = read(args.request) if isinstance(args.request, Path) else args.request
        except (OSError, ValueError):
            return run(args, db)
        signature = digest({"request": request, "profile": str(args.profile) if args.profile else None, "revision": args.revision,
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
                        "trace": json.loads(row["telemetry"])["status"], "output": json.loads(row["output"])}
        args.operation_signature = signature
        return run(args, db)


def evidence(db, run):
    checks = next((e["details"] for e in db.entries(run["id"]) if e["kind"] == "eval"), None)
    return checks, digest({"input":run["input"], "output":run["output"], "checks":checks})


def show(db, run_id):
    stored = db.get(run_id)
    checks, fingerprint = evidence(db, stored)
    events = list(db.entries(run_id))
    resolved = {e["details"]["issue"] for e in events if e["kind"] == "resolution"}
    result = {"run_id":run_id, "status":stored["status"], "factory":stored["factory"], "output":stored["output"],
              "eval":checks, "evidence_sha256":fingerprint, "trace":stored["telemetry"]["status"],
              "open_issues":[e for e in events if e["kind"] == "issue" and e["seq"] not in resolved],
              "human_reviews":[{"event_id": e["seq"], **e["details"]} for e in events if e["kind"] == "human_review"]}
    if stored["action"] in TRIALS:
        result["trial"] = stored["input"]
        result["lesson_ids"] = [e["seq"] for e in events if e["kind"] == "lesson_draft"]
    return result


def operate(state, action, *, topic=None, profile=None, revision=None, trace="off", bundled_only=False,
            config=ROOT / "factories.json", timeout=None, **options):
    """Execute one operation with a private connection; never share it across MCP requests."""
    if action == "list-datasets":
        catalog = dataset_catalog(state, bundled_only)
        return {"datasets": [datasets.metadata(key, entry) for key, entry in catalog.items()]}
    # Omitted options are part of historical journal inputs and their evidence digests.
    if action == "study":
        options = dict(data=None, ledger=None, marks=None, unverified_source=None, partition="training",
                       ledger_dataset_id=None, marks_dataset_id=None) | options
    elif action == "framing":
        options = dict(live=False, operation_id=None, from_run=None, candidate=None, request=None) | options
    elif action == "order":
        options.setdefault("legacy_session", None)
    elif action == "split-dataset":
        if options.get("user_column") is not None and (options.get("training_through") is not None or options.get("date_column") is not None):
            raise ValueError("User splits cannot specify chronological options.")
        if options.get("user_column") is None and options.get("training_percent") is not None:
            raise ValueError("Training percent requires a user split.")
        options["date_column"] = options.get("date_column") or "date"
        options.setdefault("training_through", None)
        options["training_percent"] = options.get("training_percent") if options.get("training_percent") is not None else 70
    args = SimpleNamespace(state=state, action=action, topic=topic, profile=profile,
                           revision=revision, trace=trace, config=config, bundled_only=bundled_only, **options)
    db = Journal(state, timeout=timeout)
    try:
        if action == "split-dataset":
            catalog = dataset_catalog(state, bundled_only)
            user_column = getattr(args, "user_column", None)
            if bool(user_column) == bool(args.training_through):
                raise ValueError("Specify exactly one of user_column or training_through.")
            return (datasets.split_users(db, catalog, args.dataset_id, user_column, args.training_percent)
                    if user_column else datasets.split(db, catalog, args.dataset_id, args.date_column, args.training_through))
        if action == "freeze-training":
            return datasets.freeze_training(db, db.get(args.run))
        if action == "show":
            return show(db, args.run)
        if action == "approval-request":
            return approval.review_request(args.draft_id, completed(db, args.draft_id, "framing"))
        if action == "framing":
            return frame_once(args, db)
        return run(args, db)
    finally:
        db.db.close()

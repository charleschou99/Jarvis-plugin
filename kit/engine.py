"""Journaled research operations shared by MCP, the demo and the developer CLI."""
from contextlib import suppress
from contextvars import ContextVar
import csv
import json
from pathlib import Path
from functools import partial
import sqlite3
from types import SimpleNamespace
import uuid

from . import checks as rules
from . import period_execution
from . import approval, blind, datasets, exposure, gate, methods, monitoring, outcomes, plan, profiles, readiness, research, scope, specification, standing, study
from .store import MALFORMED, Journal, Unreadable, clean, coded, described, digest, encode, loads, read, told
from .telemetry import Trace

ROOT = Path(__file__).resolve().parents[1]
_planned_experiment = ContextVar("planned_experiment", default=None)
TRIALS = {"trial-discovery": "discovery", "trial-study": "study"}
FACTORY = {"discovery": "discovery", "framing": "framing", "approve": "framing", "order": "study",
           "study": "study", "engineering": "engineering", "recipe-review": "engineering", **TRIALS}
SCOPED = ("discovery", "framing", "approve", "order", "study", "recipe-review")
# What starts, approves or runs research. A running server or worker refuses it once the files of Jarvis changed. Reading is not in this list.
RUNS = (*SCOPED, *TRIALS, "split-dataset", "freeze-training", "engineering")


def failure(exc, kind=None, code="unexpected"):
    """What the output of a failed run says: the words for a person, and the code and the findings for a program."""
    return clean({"error": told(exc), "type": kind or type(exc).__name__, **(described(exc) or {"code": code})})


def completed(db, run_id, action):
    run = db.get(run_id)
    if run["action"] != action or run["status"] != "ok":
        raise coded("step_missing", f"A successful {action} run is required.")
    return run["output"]


def require_approval(db, approval_id):
    stored = completed(db, approval_id, "approve")
    draft_id = db.get(approval_id)["parent"]
    if not draft_id:
        raise coded("not_approved", "The approval must reference its original draft.")
    request = approval.review_request(draft_id, completed(db, draft_id, "framing"))
    approved = approval.validate(request, stored)
    approval.require_carried(db, approved)
    return approved


def saved_profile(args, db, request):
    """Load the profile revision a profile-bound brief names. Older briefs have none."""
    brief = request["brief"]
    if "profile_sha256" not in brief:
        return None
    stored = db.get(request["draft_id"])["input"].get("profile_snapshot")
    if isinstance(stored, dict) and stored.get("profile_sha256") == brief["profile_sha256"]:
        return stored
    return profiles.get_profile(args.state, brief.get("profile_id"), brief.get("revision"))


DECISION = ("readiness_sha256", "person", "accepted_warnings")  # What a person gives with their decision, see kit/readiness.py.


def study_inputs(args, db, order, run_id):
    if args.partition != "training" and period_execution.requested(order):
        raise coded("request_invalid", period_execution.TRAINING_ONLY)
    if any(path is not None for path in (args.data, args.ledger, args.marks)):
        raise coded("rows_not_registered", "Unverified CSV inputs cannot bypass splitting. Register the snapshots and record their splits.")
    if args.dataset_id is None or (args.ledger_dataset_id is None) != (args.marks_dataset_id is None):
        raise coded("request_invalid", "Provide observations and, for P&L, both ledger and marks.")
    if args.partition == "confirmation":
        return confirmation_inputs(args, db, order, run_id)
    identifiers = dict(zip(datasets.KINDS, (args.dataset_id, args.ledger_dataset_id, args.marks_dataset_id)))
    catalog = datasets.registry(ROOT, bundled_only=args.bundled_only)
    # All names and kinds first. Otherwise a ledger of the wrong kind is told as a missing split of another input.
    datasets.require_registered(catalog, tuple(identifiers.values()))
    scope.check_observations(order["approved"], args.dataset_id, catalog)
    records = {kind: datasets.require_split(db, catalog, identifier, kind)
               for kind, identifier in identifiers.items() if identifier is not None}
    method = profiles.analysis_method(order)
    rules = [record["rule"] for record in records.values()]
    capability = datasets.validate_method_split(method, records["observations"]["rule"], ROOT)
    if capability == "user_hash":
        if len(records) != 1:
            raise coded("split_does_not_fit", "User-level studies accept observation inputs only.")
    else:
        if any(rule.get("kind") != "chronological" for rule in rules):
            raise coded("split_does_not_fit", "This analysis requires chronological splits.")
        if len({rule["training_through"] for rule in rules}) != 1:
            raise coded("split_does_not_fit", "Study inputs must share the same training cutoff.")
        if any(record["rule"]["date_column"] != "date" for kind, record in records.items() if kind != "observations"):
            raise coded("split_does_not_fit", "Split P&L inputs on their accounting date column.")

    training_ids = {kind: record["partitions"]["training"]["partition_id"] for kind, record in records.items()}
    freezes = [datasets.frozen_training(db, identifiers[kind]) for kind in records]
    matches = [isinstance(receipt, dict) and receipt.get("order_id") == args.parent
               and receipt.get("training_partitions") == training_ids for receipt in freezes]
    if args.partition == "holdout" and not all(matches):
        raise coded("not_frozen", "Freeze a successful training run for this work order and these exact inputs before holdout.")
    if any(receipt and not matches[index] for index, receipt in enumerate(freezes)):
        raise coded("already_frozen", "Training choices for these datasets have already been frozen.")
    if args.partition == "holdout":
        receipt = freezes[0]
        if any(copy != receipt for copy in freezes):
            raise coded("not_frozen", "The inputs do not share one exact training freeze.")
        readiness.require_opened(db, receipt)
        training = completed(db, receipt["training_run_id"], "study")
        if digest(training) != receipt["training_output_sha256"]:
            raise coded("training_changed", "The frozen training run no longer matches its recorded output.")
        monitoring.require_source(catalog, list(filter(None, identifiers.values())))
    # Migrating older splits can load stored rows. Do it after access checks.
    with db.db:
        exposure.update_lineage(db)
    for kind, receipt in zip(records, freezes):
        datasets.require_intervals(db, catalog, method, records[kind])
        if receipt is None and (other := datasets.frozen_alias(db, catalog, identifiers[kind], method)):
            raise coded("already_frozen", gate.about_other(other, f"{identifiers[kind]} holds the same data as {other}, whose training choices have "
                                          "already been frozen. Another dataset ID does not reopen the training or the holdout."))

    payload = {}
    if args.partition == "holdout":
        payload["training_run_id"] = receipt["training_run_id"]
        if "fitted_parameters" in training:
            payload["fitted_parameters"] = training["fitted_parameters"]
        gate.release_holdout()
    provenance = {kind: datasets.partition_provenance(record, args.partition) for kind, record in records.items()}
    if approved := _planned_experiment.get():
        from . import research_cycle
        payload.update(research_cycle.at_boundary(args, order, provenance, approved))
    selected = {kind: datasets.partition_rows(db, record["partitions"][args.partition]) for kind, record in records.items()}
    gate.same_study()
    # The look is on disk before any row goes further. Whatever happens next, the holdout stays used.
    looked = datasets.compare(db, records, selected, args.partition, look=run_id, order=order)
    if args.partition == "holdout":
        db.event(run_id, "holdout_opened", looked)
    payload.update({"rows" if kind == "observations" else kind: rows for kind, rows in selected.items()})
    if args.partition == "holdout" and method.get("prior_session_reference") is True:
        selected = datasets.partition_rows(db, records["observations"]["partitions"]["training"])
        anchor = selected[-1]
        payload["prior_session_reference"] = {name: anchor[name] for name in method["required_inputs"]}
    return {**payload, "input_provenance": provenance, "exposure": looked}


def confirmation_inputs(args, db, order, run_id):
    """The rows of a dataset that came after the approval, for the one confirmation of a frozen design."""
    if args.ledger_dataset_id is not None:
        raise coded("one_dataset_only", "A confirmation takes one dataset with observations.")
    catalog = datasets.registry(ROOT, bundled_only=args.bundled_only)
    # Everything that would waste the data is refused here, before a row is given out or a look is recorded.
    decide = partial(readiness.require_confirmation, args.state, db, args.parent, args.dataset_id, catalog, seen={},
                     **{name: value for name in DECISION if (value := getattr(args, name, None)) is not None})
    decided = decide()
    gate.release_holdout()
    record = datasets.record_confirmation(db, catalog, args.dataset_id, decided["rule"], args.parent, run_id, decide)
    records = {"observations": record}
    selected = {"observations": datasets.partition_rows(db, record["partitions"]["confirmation"])}
    gate.same_study()
    datasets.require_claim(db, run_id)
    # Two processes can come this far. The register takes one look at a time, so only the first finds the data unused.
    looked = datasets.compare(db, records, selected, "confirmation", look=run_id, order=order)
    if looked["holdout_freshness"] != "fresh":
        raise coded("dataset_used", f"This data is not shown to be new, so it cannot confirm anything. {looked['note']}")
    datasets.open_confirmation(db, run_id, {**looked, "dataset_id": args.dataset_id, **({"decision": decided["decision"]} if decided["decision"] else {})})
    training = completed(db, decided["training_run_id"], "study")
    return {"training_run_id": decided["training_run_id"], **({"fitted_parameters": training["fitted_parameters"]} if "fitted_parameters" in training else {}),
            "rows": selected["observations"], "input_provenance": {"observations": datasets.partition_provenance(record, "confirmation")}, "exposure": looked}


def verified_order(args, db, desk):
    order = completed(db, args.parent, "order")
    approval_id = db.get(args.parent)["parent"]
    if not approval_id:
        raise coded("not_approved", "The work order requires a recorded approval. Frame and approve a new draft.")
    approved = require_approval(db, approval_id)
    verified = research.work_order(approved, saved_profile(args, db, approved) or desk)
    if order != verified:
        raise coded("record_changed", "The journal order differs from the order derived from the recorded approval.")
    return verified


def execute(args, db, desk, trace, payload):
    action = args.action
    if action in TRIALS:
        from . import trials
        return trials.check_answer(payload["case"], payload["answer"])
    # scope_check() leaves records it cannot read to this point, so each branch decides scope again here.
    if action == "discovery":
        decide_scope(args, db, None, desk)
        if not args.fixture:
            monitoring.require_model(args.state, lambda: research.discovery_configuration(research.provider()))
        return research.discovery(payload["packet"], trace, read(args.fixture) if args.fixture else None, topic=desk)
    if action == "framing":
        profiles.check_scope(args.state, payload["profile_snapshot"])
        stated = payload["profile_snapshot"]["research"]
        # Only here: a brief that was approved before this was asked keeps its order, and the gate looks at its tolerance.
        if problem := specification.too_wide(stated.get("specification") or {}, stated):
            raise coded("tolerance_too_wide", problem)
        result = profiles.frame(payload["profile_snapshot"])
        plan.require_consistent(result["brief"])
        if args.live and result["readiness"] == "review":
            review = research.cold_review(research.provider(), trace, payload["profile_snapshot"]["research"],
                                          payload["profile_snapshot"]["topic_snapshot"], result["brief"])
            result["cold_review"] = review
            if review["questions"]:
                raise coded("open_questions", "Revise the research profile before approval: " + " ".join(review["questions"]))
        return result
    if action == "approve":
        approval.require_current_review(args.state, args.parent)
        gate.require_authors(args.state, args.parent, "engine:approve")
        request = approval.review_request(args.parent, completed(db, args.parent, "framing"))
        decide_scope(args, db, args.parent, desk)
        if (earlier := getattr(args, "carries", None)) is not None:
            # Nobody decides again. The person, the time and the design are those of the earlier approval.
            gate.record(earlier)
            return approval.carry(args.state, db, request, args.hash, earlier, saved_profile(args, db, request))
        return approval.record(request, args.hash, gate.person(args.reviewer), saved_profile(args, db, request))
    if action == "order":
        gate.require_authors(args.state, args.parent, "engine:order")
        approved = require_approval(db, args.parent)
        decide_scope(args, db, args.parent, desk)
        return research.work_order(approved, saved_profile(args, db, approved) or desk)
    if action == "study":
        order = verified_order(args, db, desk)
        decide_scope(args, db, args.parent, desk)
        if "specification" in order["approved"]:
            specification.check_split(order["approved"]["specification"], datasets.split_record(db, args.dataset_id)["rule"])
        result = study.analyze(order, payload["rows"], payload.get("ledger"), payload.get("marks"),
                               prior_session_reference=payload.get("prior_session_reference"),
                               partition=args.partition, fitted_parameters=payload.get("fitted_parameters"),
                               input_provenance=payload.get("input_provenance"), report_overlap=True)
        rules.require_reconciled(order, payload["rows"], result,
                                 provenance=payload.get("input_provenance"), partition=args.partition, inputs=payload)
        # These links come exclusively from the journal. A method cannot create a training ancestor.
        if any(key in result and key not in payload for key in ("input_provenance", "training_run_id", "exposure")):
            raise coded("evidence_incomplete", "A method supplied a study link that the journal did not record.")
        return {**result, **{key: payload[key] for key in ("input_provenance", "training_run_id", "exposure") if key in payload}}
    if action == "recipe-review":
        if not args.profile or args.revision is None:
            raise coded("request_invalid", "Select a saved idea with --profile and --revision before recipe verification.")
        if not (ROOT / "kit/recipe_review.py").is_file():
            raise coded("request_invalid", "Run prepare-recipe in a Jarvis Git checkout using the same JARVIS_STATE_DIR.")
        from . import recipe_review
        return recipe_review.prepare(ROOT, db, desk, args.recipe, args.dataset_id, args.file, args.check)
    if action != "engineering" or not args.ticket.strip():
        raise coded("request_invalid", "The engineering ticket is empty.")
    from . import engineering
    catalog = datasets.registry(ROOT, bundled_only=args.bundled_only)
    change = engineering.collect_change(args.repo, args.file, args.check, partial(datasets.require_no_sealed_rows, db, catalog))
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
    # A framing from a discovery run takes the run's topic.
    if args.action in ("discovery", "framing") and not getattr(args, "from_run", None):
        request = getattr(args, "request", None)
        if request is not None and not isinstance(request, dict):
            try:
                request = read(request)
            except (OSError, ValueError):
                return {}  # run() reads it again and records why it is unusable.
        return profiles.get_topic(args.state, profiles.select_default_topic(args.state, request))
    # The other actions take their context from the record they name, or need none.
    return {}


def scope_check(args, db, parent):
    """Refuse work outside the finance scope before anything is journaled.

    Any other problem with the inputs is left alone. The normal run reports and records it.
    """
    if args.action not in SCOPED:
        return
    try:
        with scope.guard(args.state, args.action, run_id=parent, topic_id=args.topic, profile_id=args.profile,
                         dataset_id=getattr(args, "dataset_id", None)):
            decide_scope(args, db, parent, load_context(args, db, parent))
    except scope.ScopeError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # execute() asks again without this exception list, so an unreadable record is never let through.
        return


def decide_scope(args, db, parent, context):
    if args.action == "discovery":
        if context.get("schema_version") != 2:
            context = profiles.topic_from_legacy(profiles.context_topic_id(context), context)
        profiles.assets_for(args.state, context["topic_id"], context)
        packet = args.packet if isinstance(args.packet, dict) else read(args.packet)
        scope.check_theme(packet["theme"])
    elif args.action == "framing":
        request = args.request if isinstance(args.request, dict) or args.request is None else read(args.request)
        profile, new = plan_framing(args, db, context, request)
        if profile is None:
            topic, design, _ = profiles.plan_profile(args.state, new[0], new[1], *new[3:5])
            profile = {"topic_id": new[0], "topic_snapshot": topic, "research": design}
        profiles.check_scope(args.state, profile)
    elif args.action == "recipe-review":
        recipe_review_scope(args.state, context, read(methods.candidate(args.recipe, ROOT)[1]))
    elif getattr(args, "legacy_session", None):
        raise scope.ScopeError("method", "An imported framing session names no cataloged financial method.",
                               "Frame the question under a supported topic instead.")
    else:
        entry = approved_scope(args.state, db, parent, args.action, context)
        if args.action == "study":
            catalog = datasets.registry(ROOT, bundled_only=args.bundled_only)
            assets = approved_assets(args.state, db, parent, context)
            approved = db.get(parent)["output"]["approved"]
            scope.check_observations(approved, args.dataset_id, catalog, confirmation=getattr(args, "partition", None) == "confirmation")
            for name in filter(None, (args.dataset_id, getattr(args, "ledger_dataset_id", None), getattr(args, "marks_dataset_id", None))):
                if name not in catalog:
                    raise coded("dataset_unknown", f"Unknown dataset ID: {name}.")
                scope.check_source(entry, catalog[name]["evidence"])
                scope.check_data(name, catalog[name].get("asset_class"), assets)


def recipe_review_scope(state, profile, candidate):
    method = profiles.bind_method(candidate)
    return profiles.check_scope(state, {**profile, "research": {**profile["research"], "analysis_method": method}}, executing=True)


def approved_scope(state, db, run_id, action, context=None):
    """Decide the design behind a draft, an approval or a work order. Work past approval must be executable."""
    draft_id = run_id
    for _ in range(("approve", "order", "study").index(action)):
        draft_id = db.get(draft_id)["parent"]
    draft = db.get(draft_id)
    brief = draft["output"]["brief"]
    profile = draft["input"].get("profile_snapshot")
    executing = action != "approve"
    if "profile_sha256" in brief:
        if not isinstance(profile, dict) or profile.get("profile_sha256") != brief["profile_sha256"]:
            profile = profiles.get_profile(state, brief["profile_id"], brief["revision"])
        # An order for a method nobody has installed yet gets the readiness check's own answer.
        planned = action == "order" and scope.module_name(profile["research"].get("analysis_method") or {}) is None
        return profiles.check_scope(state, profile, executing=executing and not planned)
    # Briefs from before saved profiles carry their settings in the desk configuration.
    desk = draft["input"].get("desk") or context
    topic = profiles.topic_from_legacy(profiles.context_topic_id(desk), desk)
    design = {**topic["defaults"], **{key: value for key, value in brief.items() if value}}
    return scope.check(design, profiles.assets_for(state, topic["topic_id"], topic), defaults=topic["defaults"], executing=executing)


def approved_assets(state, db, order_id, context=None):
    """The market that the topic behind a work order covers."""
    draft = db.get(db.get(db.get(order_id)["parent"])["parent"])
    brief, profile = draft["output"]["brief"], draft["input"].get("profile_snapshot")
    if "profile_sha256" in brief:
        if not isinstance(profile, dict) or profile.get("profile_sha256") != brief["profile_sha256"]:
            profile = profiles.get_profile(state, brief["profile_id"], brief["revision"])
        return profiles.assets_for(state, profile["topic_id"], profile["topic_snapshot"])
    desk = draft["input"].get("desk") or context
    topic = profiles.topic_from_legacy(profiles.context_topic_id(desk), desk)
    return profiles.assets_for(state, topic["topic_id"], topic)


def brief_scope(state, brief):
    """Decide the exact brief a review shows, which may be all the caller has."""
    try:
        topic = profiles.get_profile(state, brief["profile_id"], brief["revision"])["topic_snapshot"]
    except (ValueError, OSError, KeyError):
        topic = None
    topic_id = brief.get("topic_id") or next((slug for slug in profiles.BUILT_INS if profiles.get_topic(state, slug)["name"] == brief.get("desk")), "unknown")
    if topic is None:
        topic = profiles.get_topic(state, topic_id)
    return scope.check(brief, profiles.assets_for(state, topic_id, topic), defaults=topic.get("defaults"))


def plan_framing(args, db, context, request):
    """Decide what a framing request means, without saving: (saved profile, None) or (None, creation arguments)."""
    discovery = None
    if bool(args.from_run) != bool(args.candidate):
        raise coded("request_invalid", "Select a discovery run and a specific candidate together.")
    if args.from_run:
        run = db.get(args.from_run)
        if run["action"] != "discovery" or run["status"] != "ok":
            raise coded("step_missing", "A successful discovery run is required.")
        discovery = profiles.discovery_selection(args.from_run, args.candidate, run["input"], run["output"])
    saved = "profile_id" in context
    if saved and profiles.matches_framing_selection(context, args.topic, discovery):
        # A request sent with a saved profile only confirms it. Blank fields assert nothing.
        stated = {key: value for key, value in (request or {}).items() if not profiles.blank(value)}
        if "analysis_method" in stated:
            stated["analysis_method"] = profiles.bind_method(stated["analysis_method"])
        if any(context["research"].get(key) != value for key, value in stated.items()):
            raise coded("profile_not_revised", "Revise the profile before framing changed research settings.")
        return context, None
    if request is None:
        if not saved:
            raise coded("request_invalid", "Supply a research question or select an existing profile.")
        question = run["output"].get("theme") if discovery is not None else None
        request = {"question": question or context["research"]["question"]}
    selected = None
    source_override = None
    if discovery is not None:
        discovery_topic, selected = discovery
        if args.topic and args.topic != discovery_topic:
            raise coded("topic_mismatch", "The discovery run belongs to another topic.")
        if args.profile and not saved:
            if profiles.context_topic_id(context) != discovery_topic:
                raise coded("topic_mismatch", "The discovery run belongs to another topic.")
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
    return None, (topic["topic_id"], request, args.operation_id, selected, source_override, getattr(args, "distinct_from", None))


def prepare_profile(args, db, context, request):
    saved, new = plan_framing(args, db, context, request)
    return saved or profiles.create_profile(args.state, *new)


def run(args, db):
    factory = FACTORY[args.action]
    parent = getattr(args, "parent", None) or getattr(args, "from_run", None)
    stored_parent = parent if parent and db.contains(parent) else None
    if gate.governed():
        if getattr(args, "legacy_session", None):
            gate.unavailable("boundary:import_legacy_session")
        if args.trace == "on":
            gate.unavailable("boundary:write_external_trace")
        args.trace = "off"
    scope_check(args, db, stored_parent)
    arguments = {k: str(v) if isinstance(v, Path) else v for k, v in vars(args).items()
                 if k not in ("env_file", "state", "profile", "config", "check", "legacy_order", "bundled_only")}
    for field in ("packet", "request"):
        if isinstance(arguments.get(field), dict):
            arguments[field] = "inline"
    identifiers = {"arguments": arguments, **({"host_identity": who} if (who := gate.identity()) else {})}
    try:
        config = read(args.config)[factory]
        research.required_text(config, ("trace_name", "environment", "credentials_prefix"))
        if not isinstance(config["tags"], list) or not all(isinstance(tag, str) for tag in config["tags"]):
            raise coded("configuration_invalid", "Trace tags must be a list of strings.")
        desk = load_context(args, db, stored_parent)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        info = {"status": "off", "factory": factory}
        rid = db.start(factory, args.action, stored_parent,
                       {**identifiers, "profile": str(args.profile), "config": str(args.config)}, info)
        output = failure(exc, "configuration", "configuration_invalid")
        db.finish(rid, "failed", output, info, {"criteria": args.action + "/v1", "verdict": "provisional_fail"})
        return {"run_id": rid, "factory": factory, "status": "failed", "trace": "off", "output": output}
    if args.action in TRIALS:
        config["tags"] = [*config["tags"], "manual-trial", "harness-" + args.harness]
    trace = Trace(factory, args.action, config, args.trace)
    # Keep the identifying arguments as evidence even when the full input cannot be recorded.
    try:
        rid = db.start(factory, args.action, stored_parent, identifiers, trace.info)
    except MALFORMED:
        # Registering an attempt consults the latest related attempt and the
        # freeze before a study has a run ID. A damaged entry can stop even
        # that transaction. Report the refusal without quoting stored data.
        if args.action == "study" and args.partition in ("holdout", "confirmation"):
            raise coded("record_unreadable", "The attempt history or training freeze cannot be read. No study was started.") from None
        raise
    payload = {**identifiers, "desk": desk, "arguments": dict(arguments)}
    input_error = None
    try:
        if parent and stored_parent is None:
            raise coded("record_unknown", "Unknown run ID.")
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
            order = verified_order(args, db, desk)
            monitoring.before_study(args, db, rid)
            payload.update(study_inputs(args, db, order, rid))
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
        output = failure(exc)
        checks = {"criteria": args.action + "/v1", "verdict": "provisional_fail", "failure": output}
    recorded = encode(clean(trace.info))
    try:
        db.finish(rid, status, output, trace.info, checks)
    except Exception as exc:
        # Nothing was recorded, so nothing is exported or returned. Close the run as failed if that is possible.
        trace.stack.close()
        with suppress(Exception):
            if db.get(rid)["status"] == "running":
                ended = failure(exc)
                db.finish(rid, "failed", ended, trace.info, {
                    "criteria": args.action + "/v1", "verdict": "provisional_fail", "failure": ended})
        raise
    noted = standing.notes(args.state, rid)
    # A withdrawal during the run: the result is on record and does not leave for the trace service.
    trace.finish({"withheld": noted["standing"]["note"]} if noted else output, checks, status)
    if encode(clean(trace.info)) != recorded:
        # The output is already recorded and exported. A lost delivery status must not turn it into an error.
        with suppress(sqlite3.Error, TimeoutError):
            db.trace_finished(rid, trace.info)
    if gate.current() and gate.current().refused:
        raise gate.current().refused  # The run is on record as failed. The caller gets the refusal itself.
    return {"run_id":rid, "factory":FACTORY[args.action], "status":status, "trace":trace.info["status"],
            "trace_url":trace.info.get("url"), "output":output,
            **standing.shown(args.state, rid), **(monitoring.model_change(db, rid) if args.action in ("discovery", "framing") else {})}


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
            recorded = loads(row["input"])["arguments"].get("operation_signature")
            if recorded != signature:
                raise coded("operation_id_used", "This operation ID was used for different framing settings.")
            if row["status"] == "ok":
                return {"run_id": row["id"], "factory": row["factory"], "status": "ok",
                        "trace": loads(row["telemetry"])["status"], "output": loads(row["output"]), **standing.shown(args.state, row["id"])}
        args.operation_signature = signature
        return run(args, db)


def evidence(db, run):
    checks = next((e["details"] for e in db.entries(run["id"]) if e["kind"] == "eval"), None)
    return checks, digest({"input":run["input"], "output":run["output"], "checks":checks})


def show(db, run_id, state=None):
    try:
        return _show(db, run_id, state)
    except (Unreadable, *MALFORMED):
        found = _readable_part(db, run_id)
        if not found["unreadable"]:
            raise
        return found


def _study_evidence(db, run_id, events):
    """A changed action cannot turn a recorded study into an unchecked operation."""
    if any(e["kind"] == "eval" and (e.get("details") or {}).get("criteria") == "study/v1" for e in events):
        return True
    for table in ("study_proofs", "outcome_receipts", "outcome_index"):
        if (db.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
                and db.db.execute(f"SELECT 1 FROM {table} WHERE run_id=?", (run_id,)).fetchone()):
            return True
    return False


def _readable_part(db, run_id):
    """What can still be read of a damaged run, to look at. It has no evidence hash, so nothing can be recorded or approved on it."""
    row = dict(db.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
    damaged, parts = [], {}
    for name in ("input", "output", "telemetry"):
        try:
            value = loads(row[name]) if row[name] else None
            if not (isinstance(value, dict) or value is None and name == "output" and row["status"] != "ok"):
                raise TypeError
            encode(value).encode()
            parts[name] = value
        except MALFORMED:
            damaged.append(name)
    damaged += [name for name in ("factory", "action", "created", "status", "parent") if not isinstance(row[name], str) and (name != "parent" or row[name] is not None)]
    events = []
    for event in db.db.execute("SELECT seq, at, kind, details FROM events WHERE run_id=? ORDER BY seq", (run_id,)):
        try:
            details = loads(event["details"])
            encode([event["at"], event["kind"], details]).encode()
            if not isinstance(details, dict):
                raise TypeError
            events.append({**dict(event), "details": details})
        except MALFORMED:
            damaged.append(f"event {event['seq']}")
    output = parts.get("output")
    if row["action"] != "study" and "action" not in damaged and _study_evidence(db, run_id, events):
        damaged.append("action")
    if row["action"] == "study" or "action" in damaged:
        # A valid JSON fragment cannot establish the study result. Comparisons
        # and reviewer events can repeat it, so retain only their location.
        output = {"withheld": "The study record is unreadable. Its results and costs cannot be verified."}
        events = [{**event, "details": None} for event in events]
    return {"run_id": run_id, "status": "unreadable", "output": output, "eval": None, "evidence_sha256": None,
            "evidence_status": "unverifiable",
            "events": events, "unreadable": [{"record": name, "what": "This part of the record cannot be read."} for name in damaged],
            "note": "Parts of this record cannot be read, so nothing may rely on any of it. Restore the state folder from a backup."}


def _reads(db, run):
    """Show caveats without changing the evidence behind the record."""
    try:
        known = outcomes.intact(db, run)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError, sqlite3.Error) as problem:
        if getattr(problem, "code", None) in exposure.REVIEW:
            state = "repeated" if problem.code == "overlap" else "unknown"
            review = {"holdout_freshness": state, "checked_against": "shared register", "note": str(problem)}
            return {"shows": str(problem), "output": {"withheld": str(problem), "exposure": review},
                    "evidence_status": "unverifiable"}
        known = False
    if not known:
        message = "This result cannot be verified against the original records. Do not rely on its numbers. Restore the evidence or replay the original calculation."
        return {"shows": message, "output": {"withheld": message}, "evidence_status": "unverifiable"}
    said, output = outcomes.left_open(db, run), outcomes.readable(db, run)
    return {**({"shows": said} if said else {}), **({"output": output} if output is not run["output"] else {})}


def _study_view(db, run):
    shown = _reads(db, run)
    withheld = "withheld" in (shown.get("output") or {})
    if withheld:
        shown["evidence_status"] = "unverifiable"
    return {**shown, **blind.notes(db, run["id"], run["output"], withheld=withheld)}


def _failed_conflict(db, run, checks):
    """A failure can have its own index and receipt, but never a successful study proof."""
    return (outcomes.inconsistent(run) or (checks or {}).get("verdict") == "provisional_pass"
            or "failure" in (checks or {}) and checks["failure"] != run["output"]
            or db.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='study_proofs'").fetchone()
            and db.db.execute("SELECT 1 FROM study_proofs WHERE run_id=?", (run["id"],)).fetchone())


def event_details_readable(db, run_id):
    """Journal entries can quote a study's measurements, including both sides of a comparison."""
    try:
        run = db.get(run_id)
        if run["action"] != "study":
            return not _study_evidence(db, run_id, db.entries(run_id))
        if run["status"] != "ok":
            return not _failed_conflict(db, run, evidence(db, run)[0])
        return "withheld" not in (_reads(db, run).get("output") or {})
    except (ValueError, *MALFORMED, sqlite3.Error):
        return False


def _show(db, run_id, state):
    stored = db.get(run_id)
    checks, fingerprint = evidence(db, stored)
    events = list(db.entries(run_id))
    if stored["action"] != "study" and _study_evidence(db, run_id, events):
        return _readable_part(db, run_id)
    resolved = {e["details"]["issue"] for e in events if e["kind"] == "resolution"}
    result = {"run_id":run_id, "status":stored["status"], "factory":stored["factory"], "output":stored["output"],
              "eval":checks, "evidence_sha256":fingerprint, "trace":stored["telemetry"].get("status"),
              "open_issues":[e for e in events if e["kind"] == "issue" and e["seq"] not in resolved],
              "human_reviews":[{"event_id": e["seq"], **e["details"]} for e in events if e["kind"] == "human_review"]}
    if stored["action"] == "approve" or result["human_reviews"]:
        result["approval_identity"] = gate.approval_identity(stored if stored["action"] == "approve" else None)
    if stored["action"] == "study" and stored["status"] != "ok":
        # A failed or unfinished record cannot carry a successful calculation,
        # even if a later edit made its output look like one. Keep true errors readable.
        if _failed_conflict(db, stored, checks):
            result.update(output={"withheld": outcomes.CONFLICT}, evidence_status="unverifiable", shows=outcomes.CONFLICT)
    if stored["action"] == "study" and stored["status"] == "ok":
        # The stored word stays as it is, because 0.8 reads the same records.
        result["eval_meaning"] = "provisional_pass says only that the calculation ran to its end. Whether the result met its criteria stands in grade."
        result.update(_study_view(db, stored))
        if opened := readiness.shown(db, stored):
            result["opening"] = opened
        from . import validation  # It imports this module.
        if graded := validation.shown(state or scope.folder(db), run_id):
            result["grade"] = graded
        from . import revisions
        folder = state or scope.folder(db)
        # A direct withdrawal takes precedence over changes to linked studies.
        if not standing.notes(folder, run_id) and (change := revisions.support(folder, run_id, required=bool(stored["input"].get("prerequisites")))):
            result["support"] = change
            if change["status"] == "suspended" and "grade" in result:
                result["grade"] = revisions.reserved(result["grade"], change)
        registration, note = exposure.accounting(db, run_id)
        if registration != "registered":
            result["registration"] = {"status": registration, "note": note}
    if result.get("evidence_status") == "unverifiable":
        # Free text in a review, issue or failed evaluation can quote the result.
        result.update(eval=None, human_reviews=[], open_issues=[])
    result.update(standing.shown(state or scope.folder(db), run_id))
    if stored["action"] in TRIALS:
        result["trial"] = stored["input"]
        result["lesson_ids"] = [e["seq"] for e in events if e["kind"] == "lesson_draft"]
    return result


def operate(state, action, *, topic=None, profile=None, revision=None, trace="off", bundled_only=False,
            config=ROOT / "factories.json", timeout=None, session=None, **options):
    """Execute one operation with a private connection; never share it across MCP requests.

    Under a policy, `session` is the operation the tool or command opened. See kit/gate.py.
    """
    gate.engine(session, state, action, options)
    for run_id in filter(None, (options.get("parent"), options.get("from_run"), options.get("draft_id"))):
        gate.record(run_id)
    if action == "list-datasets":
        catalog = gate.datasets_shown(datasets.registry(ROOT, bundled_only=bundled_only))
        # Expose only the asset class of an accessible dataset. Keep split metadata and old receipts unchanged.
        visible = [{**datasets.metadata(key, entry), **({"asset_class": entry["asset_class"]} if "asset_class" in entry else {})}
                   for key, entry in catalog.items()]
        return {"datasets": standing.catalog(state, visible)}
    # Omitted options are part of historical journal inputs and their evidence digests.
    if action == "study":
        options = dict(data=None, ledger=None, marks=None, unverified_source=None, partition="training",
                       ledger_dataset_id=None, marks_dataset_id=None) | options
        if options["partition"] != "confirmation" and any(options.get(name) is not None for name in DECISION):
            raise coded("request_invalid", "readiness_sha256, person and accepted_warnings belong to partition confirmation. The holdout was decided about when the training run was frozen.")
    elif action == "framing":
        options = dict(live=False, operation_id=None, from_run=None, candidate=None, request=None) | options
    elif action == "order":
        options.setdefault("legacy_session", None)
    elif action == "split-dataset":
        if options.get("user_column") is not None and (options.get("training_through") is not None or options.get("date_column") is not None):
            raise coded("request_invalid", "User splits cannot specify chronological options.")
        if options.get("user_column") is None and options.get("training_percent") is not None:
            raise coded("request_invalid", "Training percent requires a user split.")
        if options.get("user_column") is not None and options.get("entry_column") is not None:
            raise coded("request_invalid", "User splits have no holding periods, so they take no entry_column.")
        options["date_column"] = options.get("date_column") or "date"
        options.setdefault("training_through", None)
        options["training_percent"] = options.get("training_percent") if options.get("training_percent") is not None else 70
    args = SimpleNamespace(state=state, action=action, topic=topic, profile=profile,
                           revision=revision, trace=trace, config=config, bundled_only=bundled_only, **options)
    db = Journal(state, timeout=timeout)
    try:
        if action == "split-dataset":
            catalog = datasets.registry(ROOT, bundled_only=bundled_only)
            user_column = getattr(args, "user_column", None)
            if bool(user_column) == bool(args.training_through):
                raise coded("request_invalid", "Specify exactly one of user_column or training_through.")
            return (datasets.split_users(db, catalog, args.dataset_id, user_column, args.training_percent)
                    if user_column else datasets.split(db, catalog, args.dataset_id, args.date_column, args.training_through, options.get("entry_column")))
        if action == "freeze-training":
            gate.record(args.run)
            run_record = db.get(args.run)
            if run_record["action"] == "study" and run_record["parent"]:
                # Freezing opens the holdout, so it is new work on the order.
                with scope.guard(state, action, run_id=args.run):
                    approved_scope(state, db, run_record["parent"], "study")
            standing.require(state, args.run)
            monitoring.require_build(state)
            return readiness.open_holdout(state, db, run_record, lambda: datasets.registry(ROOT, bundled_only=bundled_only),
                                          **{name: options.get(name) for name in DECISION})
        if action == "show":
            gate.record(args.run)
            return show(db, args.run)
        if action == "approval-request":
            return approval.review_request(args.draft_id, completed(db, args.draft_id, "framing"))
        if action == "framing":
            return frame_once(args, db)
        result = run(args, db)
        if action in ("approve", "order") and result["status"] == "ok":
            approved = result["run_id"] if action == "approve" else args.parent
            return {**result, "approval_identity": gate.approval_identity(db.get(approved) if approved else None)}
        return {**result, **_study_view(db, db.get(result["run_id"]))} if action == "study" and result["status"] == "ok" else result
    finally:
        db.db.close()

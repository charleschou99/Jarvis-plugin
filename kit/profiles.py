"""Topic context and immutable profiles for individual research ideas."""
import ast
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import uuid

from . import calculations, design as designs, methods, plan, protocol, scope as finance, specification
from .store import MALFORMED, cause, coded, digest, encode, read

ROOT = Path(__file__).resolve().parents[1]
BUILT_INS = ("index-options", "equity-events", "software-ab", "general")
TEXT_FIELDS = ("question", "hypothesis", "universe", "population", "window", "metric", "test",
               "risk", "deliverable", "unit", "pnl_currency", "benchmark_description")
LIST_FIELDS = ("open_questions", "implementation_requirements", "clarifications")
EVIDENCE_FIELDS = ("event_definition", "round_trip_cost", "validation_criteria", "market", "specification", "protocol", "evidence_plan")
NO_PLAN = ("This brief has no evidence plan. It can be approved and trained, and its holdout stays shut: add evidence_plan before the "
           "approval. Adding it later changes the design and needs a new approval.")
FIELDS = {*TEXT_FIELDS, *LIST_FIELDS, *EVIDENCE_FIELDS, "benchmark", "analysis_method"}
NEEDS_IMPLEMENTATION = "Analysis method needs implementation."
IMPLEMENTATION_CHANGED = ("The analysis method no longer matches its installed implementation. "
                          "Save a new profile revision to bind the current implementation, then approve its brief.")


def identifier(value):
    if not isinstance(value, str) or len(value) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
        raise coded("request_invalid", "Use an ID of up to 64 lowercase letters, digits, and hyphen-separated words.")
    return value


def operation(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise coded("request_invalid", "Supply an operation ID of 1 to 128 characters and reuse it on retries.")
    return value


def blank(value):
    """True for a setting left empty: null, blank text, or an empty list or object."""
    return value in (None, [], {}) or (isinstance(value, str) and not value.strip())


def settings(value):
    if not isinstance(value, dict) or value.keys() - FIELDS:
        raise coded("settings_invalid", "Unknown research profile settings.")
    for key, item in value.items():
        if key == "event_definition" and not isinstance(item, str):
            raise coded("settings_invalid", "Supply text for event_definition.")
        if key == "round_trip_cost" and item is not None:
            if not _decimal(item) or Decimal(item) < 0:
                raise coded("settings_invalid", "Specify a nonnegative round-trip cost in study units as decimal text.")
        if key == "validation_criteria" and item is not None:
            if (not isinstance(item, dict) or set(item) != {"min_sample_size", "mean_excess_above"}
                    or type(item["min_sample_size"]) is not int or item["min_sample_size"] < 1
                    or not _decimal(item["mean_excess_above"])):
                raise coded("settings_invalid", "Predefine min_sample_size as a whole number of at least 1, without quotation marks, and mean_excess_above as a decimal number written as text, such as \"0.5\".")
        if key == "specification" and not blank(item):
            specification.validate(item)
        if key == "protocol" and not blank(item):
            protocol.validate(item)
        if key == "evidence_plan" and not blank(item):
            plan.validate(item)
        if key in TEXT_FIELDS and not isinstance(item, str):
            raise coded("settings_invalid", f"Supply text for {key}.")
        if (key in LIST_FIELDS or key == "market" and item is not None) and (not isinstance(item, list) or
                                   any(not isinstance(text, str) or not text.strip() for text in item)):
            raise coded("settings_invalid", f"Supply a list of nonblank text for {key}.")
        if key in ("benchmark", "analysis_method") and item is not None and not isinstance(item, dict):
            raise coded("settings_invalid", f"Supply an object or null for {key}.")
    encode(value)
    return deepcopy(value)


def _decimal(value):
    return isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,30}(?:\.[0-9]{1,30})?", value)


def rule_list(value):
    if not isinstance(value, list) or any(not isinstance(text, str) or not text.strip() for text in value):
        raise coded("settings_invalid", "Supply the topic rules as a list of nonblank text.")
    return list(value)


def publish(path, value):
    """Put a fully written file in place, refusing to replace an existing record."""
    from . import gate
    gate.entered()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / "record.json"
        with staged.open("w", encoding="utf-8") as stream:
            stream.write(encode(value) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            try:
                os.link(staged, path)
            except FileExistsError:
                raise
            except OSError:
                # exFAT and some network or synced folders have no hard links. A Windows rename
                # never replaces a file. Elsewhere two racing writers can both pass this check.
                if os.name != "nt" and path.exists():
                    raise FileExistsError(path) from None
                os.rename(staged, path)
        except FileExistsError:
            if read(path) != value:
                raise coded("record_exists", "A different record already exists. Reload before retrying.") from None


@contextmanager
def framing_lock(state):
    """Serialize retry lookup and framing across CLI and MCP processes."""
    Path(state).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(Path(state) / "framing-operations.sqlite3", timeout=30)
    try:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise coded("journal_busy", "Another framing request is still running in this state directory. "
                                        "Retry with the same operation ID.") from None
        yield
        db.commit()
    finally:
        db.close()


def legacy_context(path):
    value = read(path)
    if not isinstance(value, dict):
        raise coded("file_invalid", f"Expected a JSON object in {Path(path).name}.")
    if isinstance(value.get("recipe"), str):
        value["recipe"] = read(Path(path).parent / value["recipe"])
    return value


def context_topic_id(context):
    if "topic_id" in context:
        return context["topic_id"]
    return next((slug for slug in BUILT_INS
                 if context["desk"] == legacy_context(ROOT / "profiles" / f"{slug}.json")["desk"]),
                "imported-topic-" + digest(context)[:12])


def discovery_selection(run_id, candidate, inputs, output):
    if candidate not in output["candidates"]:
        raise coded("step_missing", "This discovery run did not produce that candidate.")
    context = inputs.get("profile_snapshot") or inputs["desk"]
    return context_topic_id(context), {
        "discovery_run": run_id, "candidate": candidate,
        "idea": output["candidates"][candidate], "packet_sha256": output["packet_sha256"],
    }


def matches_framing_selection(profile, topic_id, discovery=None):
    return (topic_id is None or topic_id == profile["topic_id"]) and (
        discovery is None or discovery == (profile["topic_id"], profile["discovery"]))


def topic_from_legacy(topic_id, value):
    defaults = {key: value[key] for key in ("population", "risk", "unit", "pnl_currency") if key in value}
    defaults["analysis_method"] = value.get("recipe")
    return {"schema_version": 2, "topic_id": topic_id, "name": value["desk"],
            "scope": value.get("scope", ""),
            "rules": ["Out of scope: " + value["outside_scope"]] if value.get("outside_scope") else [],
            "defaults": defaults}


def saved_topic(topic_id, value):
    """Check a topic file and fill in its optional rules and defaults."""
    if value.get("schema_version") != 2:
        if not isinstance(value.get("desk"), str) or not value["desk"].strip():
            raise coded("topic_invalid", "The topic file needs schema_version 2 with a name and scope.")
        return topic_from_legacy(topic_id, value)
    if value.get("topic_id") != topic_id:
        raise coded("topic_invalid", "The topic file's topic_id differs from its file name.")
    if not all(isinstance(value.get(key), str) and value[key].strip() for key in ("name", "scope")):
        raise coded("topic_invalid", "The topic file needs a name and scope.")
    if "market" in value:
        value = {**value, "market": finance.asset_classes(value["market"])}
    return {**value, "rules": rule_list(value.get("rules", [])), "defaults": settings(value.get("defaults", {}))}


def get_topic(state, topic_id):
    from . import gate
    gate.entered()
    identifier(topic_id)
    path = Path(state) / "topics" / f"topic-{topic_id}.json"
    if path.is_file():
        topic = saved_topic(topic_id, legacy_context(path))
        # A topic file is never rewritten. An older one gets its market from a file beside it.
        declared = path.with_name(f"market-{topic_id}.json")
        if "market" not in topic and declared.is_file():
            topic = {**topic, "market": finance.asset_classes(read(declared)["market"])}
        return topic
    if topic_id in BUILT_INS:
        return topic_from_legacy(topic_id, legacy_context(ROOT / "profiles" / f"{topic_id}.json"))
    raise coded("topic_unknown", "Unknown topic ID. List the available topics first.")


def list_topics(state):
    """Map each topic ID to its topic. A topic file that cannot be used is listed with its error."""
    ids = set(BUILT_INS)
    ids.update(path.stem.removeprefix("topic-") for path in (Path(state) / "topics").glob("topic-*.json"))
    topics = {}
    for key in sorted(ids):
        try:
            topic = get_topic(state, key)
            encode(topic).encode()  # Half a character in one of them would keep the whole list from being sent.
            topics[key] = topic
        except MALFORMED + (ValueError, OSError) as exc:
            topics[key] = {"topic_id": key, "error": f"The file topic-{key}.json cannot be used. {cause(exc)}"}
    return topics


def select_default_topic(state, request):
    """Recognize an exact supported design. Any other request must name its topic."""
    with finance.guard(state, "select-topic", request_sha256=finance.fingerprint(request)):
        for topic, name in (("index-options", "index"), ("equity-events", "equity")):
            example = read(ROOT / "examples" / f"{name}-request.json")
            if (isinstance(request, dict) and request.get("metric") == example["metric"] and
                    (request.get("universe") == example["universe"] or
                     request.get("benchmark") == example["benchmark"])):
                return topic
        # The range-gap example is not in the desktop bundle, so its design is recognized from the catalog.
        if isinstance(request, dict) and request.get("metric") == finance.METHODS["daily_range_gap"]["measure"] and request.get("benchmark") == {"kind": "zero"}:
            return "equity-events"
        raise finance.no_topic()


def create_topic(state, topic_id, name, scope, rules=None, defaults=None, market=None):
    """Save a custom topic with its market. Repeating an older topic with ``market`` declares it."""
    identifier(topic_id)
    if topic_id in BUILT_INS:
        raise coded("topic_invalid", "Choose an ID distinct from the built-in topics.")
    if not all(isinstance(text, str) and text.strip() for text in (name, scope)):
        raise coded("topic_invalid", "Supply a topic name and scope.")
    rules = rule_list(rules or [])
    defaults = settings(defaults or {})
    if {"question", "hypothesis"} & defaults.keys():
        raise coded("settings_invalid", "Save each research question and hypothesis in its own idea profile.")
    if "specification" in defaults:
        raise coded("settings_invalid", "Save each specification in its own idea profile.")
    if "protocol" in defaults:
        raise coded("settings_invalid", "Lock each protocol in its own idea profile.")
    if "evidence_plan" in defaults:
        raise coded("settings_invalid", "State each evidence plan in its own idea profile.")
    if "market" in defaults:
        raise coded("settings_invalid", "Declare the market on the topic itself, not in its defaults.")
    topic = {"schema_version": 2, "topic_id": topic_id, "name": name.strip(), "scope": scope.strip(),
             "rules": rules, "defaults": defaults}
    path = Path(state) / "topics" / f"topic-{topic_id}.json"
    with finance.guard(state, "create-topic", topic_id=topic_id, request_sha256=finance.fingerprint(topic)):
        saved = get_topic(state, topic_id) if path.is_file() else None
        older = saved is not None and "market" not in read(path) and all(
            topic[key] in (saved[key], type(saved[key])()) for key in ("name", "scope", "rules", "defaults"))
        if older and market is None:
            finance.topic_assets(topic_id, saved.get("market"))
            return saved
        topic["market"] = finance.declare(name, scope, market, defaults or (saved or {}).get("defaults"))
        if older:
            publish(path.with_name(f"market-{topic_id}.json"), {"topic_id": topic_id, "market": topic["market"]})
            return get_topic(state, topic_id)
    publish(path, topic)
    return topic


def assets_for(state, topic_id, topic):
    """The market of a topic snapshot. An older snapshot uses the declaration its topic has now."""
    if "market" in topic or topic_id in BUILT_INS:
        return finance.topic_assets(topic_id, topic.get("market"))
    if topic_id.startswith("imported-topic-") and not (Path(state) / "topics" / f"topic-{topic_id}.json").is_file():
        # A configuration file named on the command line. It has no topic file to declare a market in.
        return finance.declare(topic["name"], topic["scope"], None, topic["defaults"])
    try:
        current = get_topic(state, topic_id).get("market")
    except MALFORMED + (ValueError, OSError):
        current = None
    return finance.topic_assets(topic_id, current)


def check_scope(state, profile, *, executing=False):
    """Decide a saved profile. Returns its method's catalog entry, or None while the method is proposed."""
    topic = profile["topic_snapshot"]
    return finance.check(profile["research"], assets_for(state, profile["topic_id"], topic),
                         defaults=topic.get("defaults"), executing=executing)


def validate_profile(value):
    if not isinstance(value, dict):
        raise coded("record_changed", "The profile content hash is invalid.")
    expected = value.get("profile_sha256")
    if value.get("schema_version") != 2 or expected != digest({k: v for k, v in value.items() if k != "profile_sha256"}):
        raise coded("record_changed", "The profile content hash is invalid.")
    identifier(value["profile_id"])
    identifier(value["topic_id"])
    settings(value["research"])
    return value


def get_profile(state, profile_id, revision=None, *, whole=False):
    """Read a saved idea. `whole` is for the register of attempts, which counts ideas it does not show."""
    from . import gate
    gate.entered()
    directory = Path(state) / "profiles" / identifier(profile_id)
    if gate.governed() and not whole and not (directory.is_dir() and gate.idea_open(profile_id)):
        raise coded("record_unknown", "Unknown research profile ID.")
    if revision is None:
        versions = [int(path.stem) for path in directory.glob("*.json") if path.stem.isdecimal()]
        if not versions:
            raise coded("record_unknown", "Unknown research profile ID.")
        revision = max(versions)
    if type(revision) is not int or revision < 1:
        raise coded("request_invalid", "Choose a positive profile revision.")
    value = validate_profile(read(directory / f"{revision}.json"))
    if value["profile_id"] != profile_id or value["revision"] != revision:
        raise coded("record_changed", "The profile identity differs from its file.")
    return value


def list_profiles(state, topic_id=None):
    """Summarize each idea's latest revision, most recently saved first."""
    from . import gate
    gate.entered()
    if topic_id is not None:
        get_topic(state, topic_id)
    found = []
    for directory in (Path(state) / "profiles").glob("*"):
        if not (directory / "1.json").is_file() or not gate.idea_open(directory.name):
            continue
        try:
            profile = get_profile(state, directory.name)
            saved = (directory / f"{profile['revision']}.json").stat().st_mtime
            summary = {key: profile[key] for key in
                       ("profile_id", "revision", "topic_id", "original_question", "profile_sha256")}
            summary["hypothesis"] = profile["research"]["hypothesis"]
            encode(summary).encode()
        except MALFORMED + (ValueError, OSError) as exc:
            # An unreadable profile has no trustworthy topic, so it appears in the full list only.
            if topic_id is not None:
                continue
            saved = directory.stat().st_mtime
            summary = {"profile_id": directory.name, "error": f"This profile cannot be read. {cause(exc)}"}
        else:
            if topic_id is not None and profile["topic_id"] != topic_id:
                continue
        found.append((saved, summary))
    found.sort(key=lambda item: (-item[0], item[1]["profile_id"]))
    return [summary for _, summary in found]


# Settings that describe a design. The gate asks saved-study search about those the request states.
DESIGN_FIELDS = ("hypothesis", "universe", "population", "event_definition", "window", "metric", "unit",
                 "benchmark", "benchmark_description", "analysis_method", "round_trip_cost", "validation_criteria")


def search_saved_studies(state, question, design):
    """The one call from idea creation into saved-study search.

    A paused idea still counts: parking work does not make repeating it new. The duplicate gate and
    the related-ideas list both go through here.
    """
    from . import retrieval
    return retrieval.search(state, query=question, design=design, include_paused=True)


def stated_design(research, keys=None):
    return {key: research[key] for key in DESIGN_FIELDS
            if (keys is None or key in keys) and not blank(research.get(key))}


def find_duplicates(state, topic_id, research, keys=None):
    """Saved ideas a new idea would repeat: the same design by saved-study search, or the same
    hypothesis in this topic. Read-only. Returns [{profile_id, revision, why}] sorted by profile ID."""
    found = {}
    for candidate in search_saved_studies(state, research["question"], stated_design(research, keys))["candidates"]:
        if not candidate["differences"]:
            found[candidate["profile_id"]] = {"profile_id": candidate["profile_id"],
                                              "revision": candidate["revision"], "why": "the same design"}
    stated = stated_design(research, keys)
    hypothesis = stated.pop("hypothesis", "")
    for saved in list_profiles(state) if hypothesis.strip() else ():
        if (saved.get("topic_id") != topic_id or saved["profile_id"] in found
                or not designs.agrees("hypothesis", hypothesis, saved["hypothesis"])):
            continue
        # A stated setting that contradicts the saved one makes this a different design under one hypothesis.
        held = get_profile(state, saved["profile_id"])["research"]
        if not any(not blank(held.get(key)) and not designs.agrees(key, value, held[key]) for key, value in stated.items()):
            found[saved["profile_id"]] = {"profile_id": saved["profile_id"], "revision": saved["revision"],
                                          "why": "the same hypothesis in this topic"}
    return sorted(found.values(), key=lambda item: item["profile_id"])


def related_candidates(state, profile, limit=5):
    """Other saved ideas near a profile, for the researcher to compare. Read-only."""
    research = profile["research"]
    rows = search_saved_studies(state, research["question"], stated_design(research))["candidates"]
    return [{**{key: row[key] for key in ("profile_id", "revision", "question", "differences")}, **({"priority": row["priority"]} if row.get("priority") else {})}
            for row in rows if row["profile_id"] != profile["profile_id"]][:limit]


def duplicate_refusal(matches, distinct_from):
    ids = [match["profile_id"] for match in matches]
    listed = "; ".join(f"{m['profile_id']} (revision {m['revision']}, {m['why']})" for m in matches)
    named = f" You named {sorted(distinct_from)}, which is not the same set." if distinct_from else ""
    return ("This idea repeats saved research: " + listed + "." + named + " Revise that profile with "
            "jarvis_revise_profile, or, if this is a distinct idea, save it again with distinct_from set to "
            f"exactly these profile IDs: {ids} (CLI: --distinct-from ID for each).")


def create_profile(state, topic_id, research, operation_id, selected=None, topic_context=None, distinct_from=None):
    operation(operation_id)
    identifier(topic_id)
    research = settings(research)
    if not research.get("question", "").strip():
        raise coded("question_missing", "Supply the original research question.")
    profile_id = uuid.uuid5(uuid.NAMESPACE_URL, "jarvis-profile:" + operation_id).hex
    request_hash = digest({"topic_id": topic_id, "research": research, "selected": selected,
                           "topic_context": topic_context})
    first = Path(state) / "profiles" / profile_id / "1.json"
    if first.is_file():
        existing = get_profile(state, profile_id, 1)
        if existing["request_sha256"] != request_hash:
            raise coded("operation_id_used", "This operation ID was used for a different research idea.")
        return existing
    topic, effective, supplied = plan_profile(state, topic_id, research, selected, topic_context)
    with finance.guard(state, "create-profile", topic_id=topic_id, request_sha256=request_hash):
        finance.check(effective, assets_for(state, topic_id, topic), defaults=topic["defaults"])
    if distinct_from is not None and (not isinstance(distinct_from, list)
                                      or not all(isinstance(item, str) for item in distinct_from)):
        raise coded("request_invalid", "Name the saved profile IDs in distinct_from as a list of text.")
    matches = find_duplicates(state, topic_id, effective, {*supplied, *(["hypothesis"] if selected else [])})
    if any(match["profile_id"] == profile_id for match in matches):
        # The same request arrived twice, and the other one was saved a moment ago. It is no repetition of itself.
        existing = get_profile(state, profile_id, 1)
        if existing["request_sha256"] != request_hash:
            raise coded("operation_id_used", "This operation ID was used for a different research idea.")
        return existing
    if matches and sorted(distinct_from or []) != [match["profile_id"] for match in matches]:
        raise coded("duplicate_idea", duplicate_refusal(matches, distinct_from))
    value = {"schema_version": 2, "profile_id": profile_id, "revision": 1, "topic_id": topic_id,
             "original_question": research["question"], "topic_snapshot": topic, "research": effective,
             "discovery": selected, "operation_id": operation_id, "request_sha256": request_hash,
             "previous_sha256": None, "method_calculation": method_calculation(effective)}
    if matches:
        value["acknowledged_distinct_from"] = [match["profile_id"] for match in matches]
    from . import gate
    value = gate.written(value)
    value["profile_sha256"] = digest(value)
    publish(first, value)
    return value


def plan_profile(state, topic_id, research, selected=None, topic_context=None):
    """Combine a request with its topic, without saving. Returns the topic, the design and the stated settings."""
    topic = topic_context or get_topic(state, topic_id)
    # Clients often send every optional field. A blank one inherits the topic default.
    supplied = {key: value for key, value in research.items() if not blank(value)}
    effective = {**dict.fromkeys(TEXT_FIELDS, ""), **{key: [] for key in LIST_FIELDS},
                 "benchmark": None, "analysis_method": None, **settings(topic["defaults"]), **supplied}
    if selected:
        effective["hypothesis"] = supplied.get("hypothesis", selected["idea"]["thesis"])
        effective["test"] = supplied.get("test", selected["idea"]["falsifier"])
    if not effective["population"]:
        effective["population"] = effective["universe"]
    effective["analysis_method"] = bind_method(effective["analysis_method"])
    return topic, effective, supplied


def revise_profile(state, profile_id, changes, expected_revision, operation_id):
    operation(operation_id)
    if type(expected_revision) is not int or expected_revision < 1:
        raise coded("request_invalid", "Choose a positive expected revision.")
    changes = settings(changes)
    current = get_profile(state, profile_id)
    request_hash = digest({"changes": changes, "expected_revision": expected_revision})
    directory = Path(state) / "profiles" / profile_id
    for path in directory.glob("*.json"):
        prior = validate_profile(read(path))
        if prior["operation_id"] == operation_id:
            if prior["request_sha256"] != request_hash:
                raise coded("operation_id_used", "This operation ID was used for different changes.")
            return prior
    if current["revision"] != expected_revision:
        raise coded("revision_outdated", "The profile has a newer revision. Reload before applying changes.")
    research = {**current["research"], **changes}
    # Every revision needs a fresh approval, so it binds the implementation installed now.
    research["analysis_method"] = bind_method(research["analysis_method"])
    if not research["question"].strip():
        raise coded("question_missing", "Supply a research question.")
    value = {**current, "revision": expected_revision + 1, "research": research,
             "operation_id": operation_id, "request_sha256": request_hash,
             "previous_sha256": current["profile_sha256"], "method_calculation": method_calculation(research)}
    value.pop("profile_sha256")
    from . import gate
    value = gate.written(value, current)
    value["profile_sha256"] = digest(value)
    with finance.guard(state, "revise-profile", profile_id=profile_id, revision=value["revision"], request_sha256=request_hash):
        check_scope(state, value)
    publish(directory / f"{value['revision']}.json", value)
    return value


def analysis_method(value):
    """Read the method field from new records or historical study records."""
    return value.get("analysis_method", value.get("recipe"))


def implementation(method, *, include_calculation=False):
    """Read an installed method's name, description and content hash from its own module file."""
    module = method.get("module") if isinstance(method, dict) else None
    if not isinstance(module, str) or not module.isidentifier():
        return None
    source = methods.installed(module, ROOT)
    if source is None:
        return None
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    text = ast.get_docstring(tree)
    if not text or not any(isinstance(node, ast.FunctionDef) and node.name == "evaluate" for node in tree.body):
        return None
    name, _, description = text.partition("\n")
    result = {"name": name.strip().rstrip("."), "method": " ".join(description.split()) or name.strip(),
              "implementation_sha256": hashlib.sha256(source).hexdigest()}
    if include_calculation:
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "REVIEW_CALCULATION"
                                                    for target in node.targets):
                try:
                    result["calculation"] = calculations.formula_fields(ast.literal_eval(node.value))
                except (ValueError, TypeError, SyntaxError):
                    pass
    return result


def bind_method(method):
    """Give an installed method its module's own name, description and content hash.

    The words a client supplies describe only a method that is not installed.
    """
    installed = implementation(method)
    if installed:
        return {**method, **installed}
    if isinstance(method, dict):
        return {key: value for key, value in method.items() if key != "implementation_sha256"}
    return method


def execution_readiness(research):
    from .research import require_compatible_recipe
    method = research.get("analysis_method")
    installed = implementation(method)
    if not installed:
        return methods.why_not(method.get("module") if isinstance(method, dict) else None, ROOT) or NEEDS_IMPLEMENTATION
    if any(method.get(key) != value for key, value in installed.items()):
        return IMPLEMENTATION_CHANGED
    try:
        require_compatible_recipe(research, method)
        for key in ("required_inputs", "checks"):
            if not isinstance(method.get(key), list) or any(not isinstance(value, str) or not value.strip() for value in method[key]):
                raise coded("method_missing", NEEDS_IMPLEMENTATION)
        if method.get("module") == "paired_event_change":
            for key in ("before", "after"):
                if not isinstance(method.get(key), str) or method[key] not in method["required_inputs"]:
                    raise coded("method_missing", NEEDS_IMPLEMENTATION)
        if method.get("module") == "software_ab":
            rule = method.get("benchmark", {})
            if (research.get("unit") != "percentage points" or rule.get("kind") != "control_group"
                    or method.get("user_column") not in method["required_inputs"]
                    or method.get("outcome_column") not in method["required_inputs"]):
                raise coded("method_missing", NEEDS_IMPLEMENTATION)
        if method.get("module") in ("paired_event_change", "daily_range_gap", "software_ab") and not research.get("unit", "").strip():
            raise coded("method_missing", NEEDS_IMPLEMENTATION)
    except (ValueError, KeyError, TypeError):
        return NEEDS_IMPLEMENTATION
    if problem := _panel_problem(research, method):
        return problem
    if not blank(locked := research.get("protocol")) and (problem := protocol.conflicts(locked, research)):
        return problem
    if not blank(planned := research.get("evidence_plan")) and (problem := plan.conflicts(planned, research)):
        return problem
    stated = research.get("specification")
    return "ready" if blank(stated) else specification.conflicts(stated, research, method) or "ready"


def readiness_code(words):
    """The stable code of an answer of ``execution_readiness`` that is not "ready"."""
    if words == IMPLEMENTATION_CHANGED:
        return "method_changed"
    if words == NEEDS_IMPLEMENTATION:
        return "method_missing"
    if words.startswith(methods.NOT_LOADED):
        return "method_not_loaded"
    if words.startswith(specification.CONFLICT):
        return "specification_conflict"
    return "brief_conflict" if words.startswith((protocol.CONFLICT, plan.CONFLICT)) else "method_settings_invalid"


def _panel_problem(research, method):
    """Why a panel method cannot run with these settings, said before a person approves them. None for other methods."""
    from . import panel_spec
    study_type = panel_spec.METHODS.get(method.get("module"))
    if study_type is None:
        return None
    try:
        panel_spec.require_settings(method, study_type, research.get("unit"))
    except (ValueError, KeyError, TypeError, AttributeError) as problem:
        return str(problem) if type(problem) is ValueError else NEEDS_IMPLEMENTATION
    return None


def method_calculation(research, *, legacy=False):
    method = research["analysis_method"] or {}
    installed = implementation(method, include_calculation=True)
    if not installed or method.get("implementation_sha256") != installed["implementation_sha256"]:
        return calculations.describe(research, False, legacy=legacy)
    describe = calculations.BUILT_INS.get((method["module"], installed["implementation_sha256"]))
    formula = installed.get("calculation") or (describe(method) if describe else None)
    return calculations.describe(research, True, formula, legacy=legacy)


def frame(profile, *, legacy=False):
    from . import research
    validate_profile(profile)
    spec = profile["research"]
    # Reuse the established brief completeness checks, then bind the idea's profile revision.
    context = {"desk": profile["topic_snapshot"]["name"]}
    draft = research.frame(spec, context, profile["discovery"], legacy=legacy)
    brief = draft["brief"]
    if spec.get("benchmark_description", "").strip() and spec["benchmark"] is None:
        brief["benchmark"] = {"kind": "custom", "description": spec["benchmark_description"]}
        if "Choose a structured benchmark rule in the research request." in brief["open_questions"]:
            brief["open_questions"].remove("Choose a structured benchmark rule in the research request.")
    brief.pop("desk")
    brief.pop("desk_sha256")
    # Omit absent optional fields so existing profile and approval hashes remain valid.
    brief.update({key: spec[key] for key in EVIDENCE_FIELDS if not blank(spec.get(key))})
    if "costs" in (brief.get("evidence_plan") or {}):
        # A rate compared with a charge in study units needs the scale in the actual decision.
        brief["unit"] = spec["unit"]
    # The brief names its profile revision by hash. The run input keeps the full snapshot.
    brief.update(original_question=profile["original_question"], hypothesis=spec["hypothesis"],
                 topic_id=profile["topic_id"], profile_id=profile["profile_id"], revision=profile["revision"],
                 profile_sha256=profile["profile_sha256"],
                 analysis_method=spec["analysis_method"], population=spec["population"], risk=spec["risk"],
                 implementation_requirements=spec["implementation_requirements"])
    if not spec["hypothesis"].strip():
        brief["open_questions"].append("Specify the hypothesis for this research idea.")
    calculation = profile.get("method_calculation")
    if calculation is None:
        calculation = method_calculation(spec, legacy=legacy)
    unresolved = list(dict.fromkeys([*brief["open_questions"], *calculation.get("open_choices", [])]))
    brief["test_calculation"] = {**calculation, "window": brief["window"], "open_choices": unresolved}
    brief["test_calculation"].setdefault("benchmark", calculations.benchmark_text(brief["benchmark"]))
    return {"brief": brief, "brief_sha256": digest(brief),
            "readiness": "clarify" if brief["open_questions"] else "review",
            "execution_readiness": execution_readiness(spec),
            **({} if legacy or "evidence_plan" in brief else {"notice": NO_PLAN}),
            "profile_id": profile["profile_id"], "revision": profile["revision"],
            "profile_sha256": profile["profile_sha256"]}


def bound_profile(profile, brief):
    """Require that a brief is exactly what its named profile revision frames."""
    if not isinstance(profile, dict) or profile.get("profile_sha256") != brief.get("profile_sha256"):
        raise coded("record_changed", "The brief differs from its research profile snapshot.")
    expected = frame(profile)["brief"]
    if "method_calculation" not in profile and "test_calculation" not in brief:
        expected.pop("test_calculation")
    if expected != brief:
        old_expected = frame(profile, legacy=True)["brief"]
        if "method_calculation" not in profile and "test_calculation" not in brief:
            old_expected.pop("test_calculation")
        if old_expected != brief:
            raise coded("record_changed", "The brief differs from its research profile snapshot.")
    return profile


def work_order(approval, profile):
    from .research import require_compatible_recipe
    brief = approval["brief"]
    spec = bound_profile(profile, brief)["research"]
    method = spec["analysis_method"]
    require_compatible_recipe(brief, method)
    readiness = execution_readiness(spec)
    if readiness != "ready":
        raise coded(readiness_code(readiness), readiness)
    return {"question": brief["question"], "approved": brief, "brief_sha256": approval["brief_sha256"],
            "profile_id": profile["profile_id"], "revision": profile["revision"],
            "profile_sha256": profile["profile_sha256"], "topic_id": profile["topic_id"],
            "analysis_method": method, "unit": spec["unit"], "pnl_currency": spec["pnl_currency"],
            "required_inputs": method["required_inputs"], "proposed_method": method["method"],
            "risk": spec["risk"], "population": spec["population"],
            "checks": [brief["test"], *([brief["selected"]["idea"]["test"]] if brief.get("selected") else []), *method["checks"]],
            "data_decisions": (["Confirm user assignment and outcome measurement before interpreting results."]
                               if method.get("module") == "software_ab" else
                               ["Confirm point-in-time eligibility, units, and observation matching before supplying measured rows."]
                               if method.get("module") in ("paired_event_change", "daily_range_gap") else
                               ["Confirm the source, eligibility, and measurement decisions before interpreting results."]),
            "deliverable": brief["deliverable"],
            **({"specification": brief["specification"]} if "specification" in brief else {})}

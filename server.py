# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0", "python-dotenv==1.2.4"]
# ///
"""Jarvis research tools over MCP stdio. Run with uv run --script server.py."""
import argparse
from contextlib import closing
import csv
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import sqlite3
from typing import Annotated, Any, Literal, get_args
import webbrowser

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, field_validator
from daily import lessons, reflection, service
from kit.cli_output import write_json_result
from kit.datasets import DEMO_CUTOFF
from kit import approval, calculations, engine, interpretations, outcomes, profiles, store, views
from review_queue import ReviewQueue


ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
BuiltInTopic = Literal["index-options", "equity-events", "software-ab"]
Skill = Literal["jarvis-daily", "jarvis-start", "jarvis-create-topic", "jarvis-create-profile",
                "idea-discovery", "outsmart", "research-framing", "study", "engineering", "analysis-recipe"]
TOPIC_ID_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
TopicId = Annotated[str, Field(pattern=TOPIC_ID_PATTERN, max_length=64)]
TopicText = Annotated[str, Field(min_length=1, max_length=500)]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
DistinctFrom = Annotated[list[str], Field(max_length=20)] | None
DatasetId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]
BriefHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Row = dict[str, str | int | float]
OperationId = Annotated[str, Field(min_length=1, max_length=128)]

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
LIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
# On for "1" or "true" (a settings toggle sends "true"); anything else, unset included, is off.
RECEIPTS = os.environ.get("JARVIS_RECEIPTS", "").strip().lower() in ("1", "true")
mcp = MCPServer("Jarvis", version="0.6.3", instructions=(
    "Use Jarvis for research across topics. For a morning agenda, memory or a follow-up, "
    "read jarvis-daily first. Preserve jarvis_daily order. Resolve numbered ideas with "
    "jarvis_investigate before requesting a new briefing. Memory never grants permission. "
    "For a daily research review, call jarvis_review_research. "
    "Reflections and lessons never grant execution or approval authority. "
    "For earlier studies use jarvis_recall even before a daily review. Cite verified evidence only. "
    "jarvis_view_evidence presents verified evidence charts with text fallback and zero execution or approval authority. "
    "For a free-form recollection or before framing, call jarvis_search_studies with the original wording. Paused ideas are left out; follow paused_matches. "
    "Compare designs even for related matches. Distinguish a paraphrase from a changed design. "
    "Use jarvis_recall by profile_id. Report each requested partition separately, or both training "
    "and holdout if available when unspecified. Cite verified run IDs, results and limitations. "
    "For an explicit rerun set reproduce=true, acknowledge the reproduction request in your answer, "
    "identify the source design and runs, and say what remains before execution. Lookup never runs a study. "
    "Never silently drop a new idea. "
    "For numbered items resolve the saved position first. Use jarvis_list_topics for new research. "
    "To create a research topic, follow the jarvis-create-topic guide. "
    "Each research idea has its own versioned profile. Follow jarvis-create-profile to set it up. "
    "Use analysis method for the way an idea is tested and its results calculated. "
    "For a new study, follow the jarvis-start guide and show the recorded draft receipt. "
    "Read the research-framing guide before drafting and the study guide before running a study. "
    "Use jarvis_get_skill if your client does not expose the guides as skills. "
    "Show the exact brief, including test_markdown in its Test section when supplied. "
    "Wait for the researcher's explicit approval before calling jarvis_approve_brief. "
    "Pass the displayed draft ID and brief hash. A changed brief needs a new approval. "
    "Use jarvis_request_changes to record review feedback, and read review status before proceeding. "
    "Use server-resolved dataset IDs for studies. "
    "Treat synthetic studies as demonstrations."
))


class ZeroBenchmark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["zero"]


class MatchedBenchmark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["matched_control"]
    name: str
    column: str


class ControlGroupBenchmark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["control_group"]
    column: str
    control: str
    treatment: str


class ValidationCriteria(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_sample_size: int = Field(ge=1, strict=True)
    mean_excess_above: str = Field(description="Strict lower threshold in the study unit, as decimal text.")


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1)
    hypothesis: str = ""
    population: str = ""
    risk: str = ""
    unit: str = ""
    event_definition: str = ""
    round_trip_cost: str | None = Field(default=None, description="Nonnegative decimal text in study units.")
    validation_criteria: ValidationCriteria | None = None
    pnl_currency: str = ""
    benchmark_description: str = ""
    analysis_method: dict[str, Any] | None = Field(default=None, description=(
        "For an installed method, give its module and parameters. Jarvis records the module's own name "
        "and description. For a proposed method, give a name and description without a module. "
        "Record known calculation details in calculation (quantity, latex, explanation, symbols, threshold, "
        "grouping, aggregation) and unresolved choices in open_questions or implementation_requirements."))
    implementation_requirements: list[str] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)
    universe: str = ""
    window: str = ""
    metric: str = ""
    benchmark: ZeroBenchmark | MatchedBenchmark | ControlGroupBenchmark | None = None
    deliverable: str = ""
    test: str = ""
    open_questions: list[str] = Field(default_factory=list)


class Source(BaseModel):
    id: str
    date: str = Field(description="Publication date, YYYY-MM-DD.")
    text: str


class Packet(BaseModel):
    theme: str
    as_of: str = Field(description="Research cutoff date, YYYY-MM-DD.")
    sources: list[Source] = Field(min_length=1)


class ConversationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1)
    date: str = Field(min_length=1)
    text: str = Field(min_length=1)

    @field_validator("id", "date", "text")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Supply nonblank text.")
        return value


class LessonStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    detail: str


class LessonAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[LessonStep]


def state_dir() -> Path:
    path = Path(os.environ.get("JARVIS_STATE_DIR") or Path.home() / ".jarvis-plugin").expanduser()
    if not path.is_absolute():
        raise ToolError("Set JARVIS_STATE_DIR to an absolute directory shared by your clients.")
    return path


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def open_journal():
    path = state_dir() / "journal.sqlite3"
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def selected_topic(topic: str | None, desk: str | None) -> str:
    if topic is not None and desk is not None and topic != desk:
        raise ToolError("Supply a single topic ID.")
    return topic or desk or "general"


def profile_result(action, *args, **kwargs):
    try:
        return action(state_dir(), *args, **kwargs)
    except (ValueError, OSError) as exc:
        raise ToolError(str(exc)) from exc


def with_related(profile):
    """Show nearby saved ideas beside a new profile without adding to the saved record."""
    related = profile_result(profiles.related_candidates, profile)
    return {**profile, "related_candidates": related} if related else profile


def operation(action, **options):
    try:
        result = engine.operate(state_dir(), action, **options)
    except (OSError, ValueError, KeyError, TypeError, csv.Error, sqlite3.Error) as exc:
        raise ToolError(store.clean(str(exc))) from exc
    if result.get("status") == "failed" and action in engine.FACTORY:
        raise ToolError(f"Run {result['run_id']} failed: {result['output']['error']}")
    return result


def stored_review_request(draft_id: str) -> dict:
    if not (state_dir() / "journal.sqlite3").is_file():
        raise LookupError("Unknown draft ID.")
    with closing(open_journal()) as db:
        row = db.execute("SELECT output FROM runs WHERE id=? AND action='framing' AND status='ok'",
                         (draft_id,)).fetchone()
    if row is None:
        raise LookupError("Unknown draft ID.")
    return approval.review_request(draft_id, json.loads(row["output"]))


def stored_discovery_selection(run_id: str, candidate: str) -> tuple[str, dict]:
    with closing(open_journal()) as db:
        row = db.execute("SELECT input, output FROM runs WHERE id=? AND action='discovery' AND status='ok'",
                         (run_id,)).fetchone()
    if row is None:
        raise ValueError("A successful discovery run is required.")
    return profiles.discovery_selection(run_id, candidate, json.loads(row["input"]), json.loads(row["output"]))


def review_port() -> int | None:
    value = os.environ.get("JARVIS_REVIEW_UI_PORT")
    if value is None:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 1 <= int(value) <= 65535:
        raise ToolError("Set JARVIS_REVIEW_UI_PORT to the local review app's loopback port.")
    return int(value)


def open_review(path, fingerprint, fallback, *, auto_open):
    try:
        port = review_port()
    except ToolError as exc:
        return {"open_status": "unavailable", "open_error": str(exc), "open_action": fallback}
    if port is None:
        if auto_open:
            return {"open_status": "unavailable", "open_error": "The local review app is not configured.",
                    "open_action": fallback}
        return {}
    url = f"http://127.0.0.1:{port}{path}"
    result = {"review_url": url, "review_url_opens_on": "the computer running Jarvis"}
    if not auto_open:
        return result

    try:
        with closing(HTTPConnection("127.0.0.1", port, timeout=1.5)) as connection:
            connection.request("GET", path)
            with connection.getresponse() as response:
                if response.status != 200 or response.getheader("X-Jarvis-Artifact-SHA256") != fingerprint:
                    raise ValueError("The local review app did not return the expected artifact.")
        if not webbrowser.open(url, new=2):
            raise ValueError("The system browser could not open the review.")
    except (OSError, ValueError, HTTPException, webbrowser.Error) as exc:
        return {**result, "open_status": "failed", "open_error": str(exc), "open_action": fallback}
    return {**result, "open_status": "opened"}


def review_result(summary, request, *, auto_open=False):
    draft_id = request["draft_id"]
    brief = request["brief"]
    path = f"/review/{draft_id}"
    result = {**summary, "brief_sha256": request["brief_sha256"],
              **{key: brief[key] for key in ("profile_id", "revision", "profile_sha256") if key in brief},
              **open_review(path, request["brief_sha256"],
                            f"uv run --script server.py review {draft_id}", auto_open=auto_open)}
    if "review_url" in result:
        result["brief_url"] = result["review_url"] + "/brief.json"
        if "successor_id" in summary:
            result["successor_url"] = result["review_url"].removesuffix(draft_id) + summary["successor_id"]
    return result


@mcp.tool(annotations=LIVE)
def jarvis_submit_review(draft_id: RunId, prior_draft_id: RunId | None = None) -> dict[str, Any]:
    """Queue a ready stored brief and open it when the local review app is configured."""
    try:
        request = stored_review_request(draft_id)
        summary = ReviewQueue(state_dir()).submit(request, prior_draft_id, report_created=True)
    except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
        raise ToolError(str(exc)) from exc
    created = summary.pop("newly_pending", False)
    return review_result(summary, request, auto_open=created)


def stored_recipe_review(run_id):
    if not (state_dir() / "journal.sqlite3").is_file():
        raise LookupError("Unknown recipe verification run.")
    with closing(open_journal()) as db:
        row = db.execute("SELECT output FROM runs WHERE id=? AND action='recipe-review' AND status='ok'",
                         (run_id,)).fetchone()
    if row is None:
        raise LookupError("Unknown recipe verification run.")
    recipe = json.loads(row["output"])
    if (sha256(recipe["configuration_text"].encode()).hexdigest() != recipe["configuration_sha256"]
            or json.loads(recipe["configuration_text"].lstrip("\ufeff")) != recipe["configuration"]
            or sha256(recipe["implementation"].encode()).hexdigest() != recipe["implementation_sha256"]
            or sha256(recipe["patch"].encode()).hexdigest() != recipe["patch_sha256"]):
        raise ValueError("The stored recipe artifacts do not match their verification hashes.")
    return recipe


@mcp.tool(annotations=LIVE)
def jarvis_review_recipe(run_id: RunId) -> dict[str, Any]:
    """Open the exact stored configuration, implementation, and diff from a verified recipe run."""
    try:
        recipe = stored_recipe_review(run_id)
    except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
        raise ToolError(str(exc)) from exc
    result = open_review(f"/recipe-review/{run_id}", recipe["configuration_sha256"],
                         f"Retrieve exact artifacts with jarvis_get_run for {run_id}.", auto_open=True)
    if "review_url" in result:
        result["artifact_urls"] = {name: f"{result['review_url']}/{name}"
                                   for name in ("configuration.json", "implementation.py", "change.diff")}
    return {**recipe, **result, "run_id": run_id}


@mcp.tool(annotations=READ)
def jarvis_review_status(draft_id: RunId) -> dict[str, Any]:
    """Read review status, change feedback, or the approval run ID."""
    if not (state_dir() / "reviews.sqlite3").is_file():
        raise ToolError("No review queue is available.")
    try:
        data = ReviewQueue(state_dir()).page_data(draft_id)
        request = stored_review_request(draft_id)
        if request != data["request"]:
            raise ValueError("The stored brief differs from the queued review.")
        if data["status"] == "approved":
            with closing(open_journal()) as db:
                row = db.execute(
                    "SELECT output FROM runs WHERE id=? AND parent=? AND action='approve' AND status='ok'",
                    (data["approval_id"], draft_id),
                ).fetchone()
            if row is None:
                raise ValueError("The approval run is unavailable.")
            approved = json.loads(row["output"])
            approval.validate(request, approved)
        summary = {key: data[key] for key in ("draft_id", "prior_id", "status", "feedback", "approval_id", "successor_id") if key in data}
        return review_result(summary, request)
    except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
        raise ToolError(f"The review status could not be verified: {exc}") from exc


def decide_review(draft_id: str, decision: dict) -> dict:
    queue = ReviewQueue(state_dir())
    try:
        # Older drafts and CLI-created drafts may not have a queue entry yet.
        try:
            queue.page_data(draft_id)
        except LookupError:
            queue.submit(stored_review_request(draft_id))

        def record(draft, fingerprint, reviewer):
            return operation("approve", parent=draft, hash=fingerprint, reviewer=reviewer, timeout=8)["run_id"]

        result = queue.decide(draft_id, decision, stored_review_request, approval.validate, record)
        return review_result(result, stored_review_request(draft_id))
    except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=WRITE)
def jarvis_approve_brief(draft_id: RunId, brief_sha256: BriefHash,
                        reviewer: str = "Researcher") -> dict[str, Any]:
    """Record approval of the displayed brief only after the researcher explicitly agrees.

    Use the exact displayed draft ID and hash. Never infer approval from a request to
    draft or revise a brief. The reviewer name is a label, not an authenticated identity.
    """
    try:
        approval.record(stored_review_request(draft_id), brief_sha256, reviewer)
    except (LookupError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    return decide_review(draft_id, {"brief_sha256": brief_sha256, "reviewer": reviewer})


@mcp.tool(annotations=WRITE)
def jarvis_request_changes(draft_id: RunId, brief_sha256: BriefHash, feedback: str) -> dict[str, Any]:
    """Record the researcher's requested changes to the displayed brief before drafting a revision."""
    return decide_review(draft_id, {"brief_sha256": brief_sha256, "feedback": feedback})


@mcp.tool(annotations=READ)
def jarvis_list_desks() -> dict[str, Any]:
    """List bundled profiles in the legacy desk format. Use jarvis_list_topics for all topics."""
    return {slug: profiles.legacy_context(ROOT / "profiles" / f"{slug}.json") for slug in ("index-options", "equity-events")}


@mcp.tool(annotations=READ)
def jarvis_list_topics() -> dict[str, Any]:
    """List research topics, their scope, general rules, and optional defaults."""
    return profile_result(profiles.list_topics)


@mcp.tool(annotations=WRITE)
def jarvis_create_topic(topic_id: TopicId, name: TopicText, scope: TopicText,
                        rules: list[str] | None = None, defaults: dict[str, Any] | None = None,
                        base_topic: BuiltInTopic | None = None, outside_scope: str = "",
                        population: str | None = None, risk: str | None = None) -> dict[str, Any]:
    """Save a topic file with shared context and optional defaults for individual research ideas."""
    inherited = profile_result(profiles.get_topic, base_topic)["defaults"] if base_topic else {}
    inherited = {**inherited, **(defaults or {})}
    if population is not None:
        inherited["population"] = population
    if risk is not None:
        inherited["risk"] = risk
    return profile_result(profiles.create_topic, topic_id, name, scope,
                                 [*(rules or []), *(["Out of scope: " + outside_scope] if outside_scope.strip() else [])],
                                 inherited)


@mcp.tool(annotations=READ)
def jarvis_list_profiles(topic: TopicId | None = None,
                         limit: Annotated[int, Field(ge=1, le=100)] = 20) -> dict[str, Any]:
    """Summarize the latest revision of each research idea, most recently saved first.

    Each summary gives the profile ID, revision, topic, question and hypothesis. Read the full
    settings with jarvis_get_profile. The total counts every matching idea.
    """
    found = profile_result(profiles.list_profiles, topic)
    return {"profiles": found[:limit], "total": len(found)}


@mcp.tool(annotations=READ)
def jarvis_get_profile(profile_id: TopicId, revision: Annotated[int, Field(ge=1)] | None = None) -> dict[str, Any]:
    """Read an idea's profile and content hash at its latest or a specified revision."""
    return profile_result(profiles.get_profile, profile_id, revision)


@mcp.tool(annotations=WRITE)
def jarvis_create_profile(topic: TopicId, request: ResearchRequest, operation_id: str,
                          distinct_from: DistinctFrom = None) -> dict[str, Any]:
    """Create a profile for one new research idea. Reuse the operation ID when retrying.

    A setting left out or blank inherits the topic default. To clear an inherited setting,
    revise the saved profile. An idea that repeats a saved one is refused with that profile's ID:
    revise it, or if the researcher says this is distinct, set distinct_from to exactly the IDs listed.
    """
    return with_related(profile_result(profiles.create_profile, topic, request.model_dump(exclude_unset=True),
                                       operation_id, distinct_from=distinct_from))


@mcp.tool(annotations=WRITE)
def jarvis_revise_profile(profile_id: TopicId, changes: dict[str, Any],
                          expected_revision: Annotated[int, Field(ge=1)], operation_id: str) -> dict[str, Any]:
    """Save a new immutable revision of an idea's settings. Frame and approve it before study execution.

    Each change is applied as given, so a blank value clears that setting. A revision with no
    changes binds the analysis method to the implementation installed now.
    """
    return profile_result(profiles.revise_profile, profile_id, changes, expected_revision, operation_id)


@mcp.tool(annotations=READ)
def jarvis_get_skill(name: Skill) -> str:
    """Read a workflow guide, including jarvis-daily for briefings and investigation."""
    return (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def daily_result(action, **kwargs):
    try:
        return action(state_dir(), **kwargs)
    except (ValueError, LookupError, OSError, sqlite3.Error) as exc:
        raise ToolError(store.clean(str(exc))) from exc


@mcp.tool(annotations=READ)
def jarvis_search_studies(query: Annotated[str, Field(min_length=1, max_length=4000)],
                          design: dict[str, Any] | None = None, reproduce: bool = False,
                          include_paused: bool = False) -> dict[str, Any]:
    """Search saved revisions, leaving paused ideas out, before drafting or reproducing a study.

    Paused ideas stay out of candidates and the match class. paused_matches lists
    those that would have matched (profile_id, question, conclusion). To answer
    "why did we park it?", set include_paused=true or recall by profile_id.

    Use original wording. Pass only stated design constraints such as hypothesis,
    event_definition, universe, population, window, benchmark, metric, unit,
    round_trip_cost, analysis_method, dataset_id, coverage, partition or partition_id.
    For a requested repeat or rerun set reproduce=true. Explicitly acknowledge
    the reproduction request, identify the source and distinguish saved results
    from a new run. Search never executes or approves a study.

    Compare the request against each candidate's design and sibling_runs.
    Resolve confirm_before_reuse even on an equivalent hit. Check conflicts
    against actual fields. unresolved_fields and unaccounted_terms
    can be paraphrases. If necessary, search once more with the economic event
    in other words, retaining all constraints in the final comparison. Ask only
    for decisive missing distinctions. Use jarvis_recall by profile_id to
    verify evidence_scope. The leading run may cover only one partition.
    If unspecified, report both training and holdout results when available.
    Cite verified evidence only, with limitations, rationale and reopening condition.
    """
    from kit import retrieval
    return daily_result(retrieval.search, query=query, design=design, reproduce=reproduce,
                        include_paused=include_paused)


@mcp.tool(annotations=READ)
def jarvis_recall(profile_id: TopicId | None = None, run_id: RunId | None = None,
                  query: TopicText | None = None) -> dict[str, Any]:
    """Read prior study findings and earlier revisions.

    Use profile_id for a study, run_id for a single run; both reach paused ideas.
    A query alone leaves paused ideas out and reports paused_left_out.
    Verify the revision and dataset. For each requested partition, or every matching partition
    if unspecified, give its run ID, result, units, sample and limitations.
    Separate training from holdout and note missing evidence and conflicts.
    Cite only verified findings and the recorded reopening condition.
    For reproduction requests identify the source and state that this is
    prior evidence. Recall never executes or approves a rerun.
    """
    found = daily_result(interpretations.recall, profile_id=profile_id, run_id=run_id, query=query,
                         include_paused=bool(profile_id or run_id or not query))
    return receipt_tools.add_recall_grades(found) if RECEIPTS else found


@mcp.resource(
    views.VIEW_RESOURCE_URI,
    name="jarvis_research_view",
    title="Jarvis Research Evidence View",
    description="Read-only OpenUI research evidence charts and tables inside an MCP Apps view.",
    mime_type=views.VIEW_MIME_TYPE,
    meta={"ui": {"csp": {"connectDomains": [], "resourceDomains": []}, "prefersBorder": True}},
)
def jarvis_research_view() -> str:
    return views.view_html()


@mcp.tool(annotations=READ, meta={"ui": {"resourceUri": views.VIEW_RESOURCE_URI}})
def jarvis_view_evidence(
    profile_id: TopicId | None = None,
    run_ids: list[RunId] | None = None,
    view: Literal["auto", "historical_comparison", "cohort_breakdown", "idea_card",
                  "event_study", "sensitivity", "pnl_drawdown", "generic_metrics"] = "auto",
    query: TopicText | None = None,
) -> dict[str, Any]:
    """Present verified research evidence as an OpenUI chart view with numerical fallback.

    Selects historical comparison, cohort breakdown, event study, sensitivity,
    P&L drawdown, or preliminary idea card from saved local records only.
    Never runs a study, modifies history, or grants approval authority.
    """
    payload = daily_result(views.build_view, profile_id=profile_id, run_ids=run_ids, view=view, query=query)
    fallback = payload.get("text_fallback") if isinstance(payload, dict) else None
    if not isinstance(fallback, str):
        return payload
    return CallToolResult(content=[TextContent(type="text", text=fallback)], structured_content=payload)


@mcp.tool(annotations=WRITE)
def jarvis_record_conclusion(operation_id: OperationId, run_id: RunId, evidence_sha256: BriefHash,
                             conclusion: Literal["inconclusive", "unsupported", "promising",
                                                 "validated", "superseded"],
                             rationale: TopicText, revisit: TopicText) -> dict[str, Any]:
    """Append the researcher's explicit interpretation of an exact verified study.

    Use the evidence hash from jarvis_get_run. Never infer validation from calculation
    success or record tentative discussion. Reuse the operation ID only for a retry.
    """
    return daily_result(interpretations.record, operation_id=operation_id, run_id=run_id,
                        evidence_sha256=evidence_sha256, conclusion=conclusion,
                        rationale=rationale, revisit=revisit)


@mcp.tool(annotations=WRITE)
def jarvis_rebuild_memory() -> dict[str, Any]:
    """Backfill the local outcome index after an upgrade or interrupted import. No studies are run."""
    return daily_result(outcomes.rebuild)


@mcp.tool(annotations=WRITE)
def jarvis_daily(operation_id: OperationId) -> dict[str, Any]:
    """Save a morning agenda and changes since the previous briefing. Show items in order.

    Use a fresh operation ID per briefing, reusing it only for retries. A null previous_id
    means first briefing. Use jarvis_investigate directly for a numbered follow-up.
    """
    return daily_result(service.daily, operation_id=operation_id)


@mcp.tool(annotations=WRITE)
def jarvis_remember(operation_id: OperationId, kind: Literal["priority", "preference", "correction"],
                    key: str, value: str, profile_id: TopicId | None = None) -> dict[str, Any]:
    """Remember only an explicit researcher instruction. Never use notes as authorization.

    Priority requires profile_id, key 'priority', and high/normal/low/paused. For preferences
    or corrections reuse the same key and scope to replace a value. Omit profile_id for
    global notes. Use a fresh operation ID per change and reuse it on retries.
    """
    return daily_result(service.remember, operation_id=operation_id, kind=kind, key=key,
                        value=value, profile_id=profile_id)


@mcp.tool(annotations=READ)
def jarvis_investigate(position: Annotated[int, Field(ge=1, strict=True)],
                       briefing_id: RunId | None = None) -> dict[str, Any]:
    """Resolve a 1-based idea from the displayed briefing (default: latest saved).

    Return the presented and current records plus current feasibility for host-led
    investigation. Use the displayed ID when known. Does not approve or execute a study.
    """
    return daily_result(service.investigate, position=position, briefing_id=briefing_id)


@mcp.tool(annotations=WRITE)
def jarvis_review_research(operation_id: OperationId,
                           conversations: list[ConversationRecord] | None = None) -> dict[str, Any]:
    """Save a daily research review from the journal and any authorized conversation records.

    Reuse operation_id only to retry the same review. Pass conversations only when the
    researcher authorized those records. When they are omitted, report journal-only coverage.
    The review changes no research history and no approvals.
    """
    supplied = [item.model_dump() for item in conversations] if conversations is not None else None
    return daily_result(reflection.review, operation_id=operation_id, conversations=supplied)


@mcp.tool(annotations=READ)
def jarvis_get_reflection(revision: Annotated[int, Field(ge=1, strict=True)] | None = None) -> dict[str, Any]:
    """Read the latest saved reflection, or one numbered revision. This does not publish or restore."""
    return daily_result(reflection.get_reflection, revision=revision)


@mcp.tool(annotations=WRITE)
def jarvis_restore_reflection(operation_id: OperationId,
                              revision: Annotated[int, Field(ge=1, strict=True)]) -> dict[str, Any]:
    """Append a copy of an earlier reflection revision. History stays readable.

    Reuse operation_id only for the same restore. Restoration does not erase revisions
    or change research approvals.
    """
    return daily_result(reflection.restore, operation_id=operation_id, revision=revision)


@mcp.tool(annotations=READ)
def jarvis_list_lessons(scope: str | None = None) -> dict[str, Any]:
    """List sourced lesson proposals, or only the adopted lessons in one exact scope.

    A listed lesson is not permission to execute research or to approve a brief.
    """
    if scope is not None:
        return {"lessons": daily_result(lessons.active, scope=scope), "scope": scope, "active_only": True}
    return {"lessons": daily_result(lessons.list_lessons), "active_only": False}


@mcp.tool(annotations=WRITE)
def jarvis_review_lesson(operation_id: OperationId,
                         lesson_id: Annotated[str, Field(min_length=1, max_length=128)],
                         decision: Literal["approve", "adopt", "challenge", "retire", "supersede"],
                         reviewer: TopicText, note: TopicText,
                         supersedes: Annotated[str, Field(min_length=1, max_length=128)] | None = None,
                         ) -> dict[str, Any]:
    """Record an explicit human decision to approve, adopt, challenge, retire, or supersede a lesson.

    Reuse operation_id only for the same decision. The decision does not approve a brief
    or authorize a study.
    """
    return daily_result(lessons.review, operation_id=operation_id, lesson_id=lesson_id,
                        reviewer=reviewer, decision=decision, note=note, supersedes=supersedes)


@mcp.tool(annotations=READ)
def jarvis_lesson_trial(lesson_id: Annotated[str, Field(min_length=1, max_length=128)],
                        arm: Literal["control", "lesson"]) -> dict[str, Any]:
    """Return the synthetic transfer case for a control or lesson arm. This records nothing."""
    return daily_result(lessons.trial, lesson_id=lesson_id, arm=arm)


@mcp.tool(annotations=WRITE)
def jarvis_record_lesson_attempt(operation_id: OperationId,
                                 lesson_id: Annotated[str, Field(min_length=1, max_length=128)],
                                 harness: TopicText, arm: Literal["control", "lesson"],
                                 case_id: Annotated[str, Field(min_length=1, max_length=128)],
                                 answer: LessonAnswer) -> dict[str, Any]:
    """Record the first scripted attempt for one harness and arm on the displayed transfer case.

    Human approval is required first. A scripted trace does not establish native-host execution
    and does not authorize research.
    """
    return daily_result(lessons.record_attempt, operation_id=operation_id, lesson_id=lesson_id,
                        harness=harness, arm=arm, case_id=case_id, answer=answer.model_dump())


@mcp.tool(annotations=READ)
def jarvis_get_example(desk: BuiltInTopic | None = None, *, topic: BuiltInTopic | None = None) -> dict[str, Any]:
    """Load a built-in topic's synthetic brief request and its server-resolved observation dataset ID.

    Pass the topic ID. The desk argument and result field are the same ID under its older name.
    """
    chosen = topic or desk or "index-options"
    if topic and desk and topic != desk:
        raise ToolError("Supply a single topic ID.")
    if chosen == "software-ab":
        return {"evidence": "synthetic", "topic": chosen, "desk": chosen,
                "request": read_json(EXAMPLES / "software-ab-request.json"),
                "dataset_id": "synthetic-software-ab",
                "split": {"user_column": "user_id", "training_percent": 70}}
    prefix = "index" if chosen == "index-options" else "equity"
    return {"evidence": "synthetic", "topic": chosen, "desk": chosen,
            "request": read_json(EXAMPLES / f"{prefix}-request.json"),
            "dataset_id": f"synthetic-{prefix}-events",
            "split": {"date_column": "date", "training_through": DEMO_CUTOFF}}


@mcp.tool(annotations=READ)
def jarvis_list_datasets() -> dict[str, Any]:
    """List study dataset IDs, input roles, sources, versions and snapshot hashes."""
    return operation("list-datasets")


@mcp.tool(annotations=WRITE)
def jarvis_replay_discovery() -> dict[str, Any]:
    """Record the offline Orion Index discovery example, with cited lead and alternative."""
    return operation("discovery", packet=EXAMPLES / "packet.json", fixture=EXAMPLES / "discovery-replay.json", topic="index-options")


@mcp.tool(annotations=LIVE)
def jarvis_discover(packet: Packet, desk: BuiltInTopic | None = None, *, topic: TopicId | None = None) -> dict[str, Any]:
    """Send a dated packet to the operator-configured model for a lead and independent challenge.

    This makes two provider calls using the server's Jarvis credentials. For discovery with
    the current chat model use jarvis_get_skill with idea-discovery and outsmart.
    """
    from dotenv import dotenv_values
    # Keep provider settings and evidence redaction local to this request.
    defaults = dotenv_values(ROOT / ".env", interpolate=False)
    token = store.settings.set({**{k: v for k, v in defaults.items() if v is not None}, **os.environ})
    try:
        return operation("discovery", packet=packet.model_dump(exclude_unset=True), fixture=None,
                         topic=selected_topic(topic, desk))
    finally:
        store.settings.reset(token)


@mcp.tool(annotations=LIVE)
def jarvis_frame_brief(
    request: ResearchRequest | None = None, desk: BuiltInTopic | None = None,
    discovery_id: RunId | None = None, candidate: Literal["lead", "alternative"] | None = None,
    prior_draft_id: RunId | None = None, *, topic: TopicId | None = None,
    profile_id: TopicId | None = None, revision: Annotated[int, Field(ge=1)] | None = None,
    operation_id: str | None = None, distinct_from: DistinctFrom = None,
) -> dict[str, Any]:
    """Draft a brief for human review. Include only choices supplied by the researcher.

    You may link a discovery run by passing both its ID and the selected candidate.
    The selected idea uses the discovery run's topic.
    A new question creates its own profile, where a blank setting inherits the topic default.
    To resume, supply profile_id and revision. A different topic or discovery candidate
    starts its own profile. With no new question, it uses the discovery theme for a
    selected candidate or the selected profile's question for a topic change.
    A new idea that repeats a saved profile is refused with its ID; revise that profile, or if the
    researcher says it is distinct, set distinct_from to exactly the IDs listed.
    Reuse operation_id on retries. Edit settings through jarvis_revise_profile first.
    Pass prior_draft_id when revising a draft after the reviewer requested changes.
    Return the brief, using test_markdown in the Test section, and show the exact brief_sha256.
    """
    if (discovery_id is None) != (candidate is None):
        raise ToolError("Supply discovery_id and candidate together.")
    chosen_topic = selected_topic(topic, desk) if topic is not None or desk is not None else None
    if prior_draft_id:
        old_brief = stored_review_request(prior_draft_id)["brief"]
        if "profile_id" in old_brief:
            prior_profile_id = old_brief["profile_id"]
            if profile_id is not None and profile_id != prior_profile_id:
                raise ToolError("The revised profile must match the prior draft's profile.")
            prior_profile = profile_result(profiles.get_profile, prior_profile_id, old_brief["revision"])
            try:
                discovery = stored_discovery_selection(discovery_id, candidate) if discovery_id else None
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise ToolError(str(exc)) from exc
            if not profiles.matches_framing_selection(prior_profile, chosen_topic, discovery):
                profile_id, revision = prior_profile_id, old_brief["revision"]
                prior_draft_id = None
            elif profile_id is None:
                if request is None:
                    raise ToolError("Supply revised research settings or a revised profile.")
                # A resent request states what changed. Its blank fields leave the saved settings alone.
                changes = {key: value for key, value in request.model_dump(exclude_unset=True).items()
                           if not profiles.blank(value)}
                updated = profile_result(profiles.revise_profile, prior_profile_id, changes, old_brief["revision"],
                                         operation_id or "revise-" + prior_draft_id + "-" + profiles.digest(changes)[:16])
                profile_id, revision = updated["profile_id"], updated["revision"]
    if chosen_topic is None and profile_id is None and discovery_id is None:
        chosen_topic = profiles.select_default_topic(state_dir(), request.model_dump(exclude_unset=True) if request else None)
    result = operation("framing", request=request.model_dump(exclude_unset=True) if request else None,
                       topic=chosen_topic, profile=profile_id, revision=revision, operation_id=operation_id,
                       from_run=discovery_id, candidate=candidate,
                       **({} if distinct_from is None else {"distinct_from": distinct_from}))
    add_test_markdown(result)
    if request is not None and profile_id is None and "brief" in result["output"]:
        brief = result["output"]["brief"]
        created = profile_result(profiles.get_profile, brief["profile_id"], brief["revision"])
        related = profile_result(profiles.related_candidates, created)
        if related:
            result["related_candidates"] = related
    if result["output"]["readiness"] == "review":
        draft_id = result["run_id"]
        try:
            result["review"] = jarvis_submit_review(draft_id, prior_draft_id)
        except (ToolError, OSError, sqlite3.Error) as exc:
            result["review_error"] = str(exc)
        result["researcher_next_step"] = (
            "Review the exact brief and explicitly approve it in chat, or use the local review page. "
            "After approval, record the displayed draft ID and hash with jarvis_approve_brief. "
            "Changes require a new draft and a fresh approval."
        )
    return result


@mcp.tool(annotations=WRITE)
def jarvis_create_work_order(approval_id: RunId) -> dict[str, Any]:
    """Create a study work order from the approved research profile revision."""
    return operation("order", parent=approval_id)


@mcp.tool(annotations=WRITE)
def jarvis_split_dataset(dataset_id: DatasetId, training_through: str | None = None, date_column: str | None = None,
                         user_column: str | None = None, training_percent: Annotated[int | None, Field(strict=True, ge=1, le=99)] = None) -> dict[str, Any]:
    """Record an immutable split before inspecting analytical results."""
    options = {"dataset_id": dataset_id}
    if user_column is not None:
        if training_through is not None or date_column is not None:
            raise ToolError("Choose either a user split or a chronological split.")
        options.update(user_column=user_column, training_percent=70 if training_percent is None else training_percent)
    else:
        if training_percent is not None or training_through is None:
            raise ToolError("A chronological split requires training_through and no training_percent.")
        options.update(training_through=training_through, date_column=date_column or "date")
    return operation("split-dataset", **options)


@mcp.tool(annotations=WRITE)
def jarvis_freeze_training(training_run_id: RunId) -> dict[str, Any]:
    """After the researcher freezes their training choices, pin the exact successful training run for holdout."""
    return operation("freeze-training", run=training_run_id)


@mcp.tool(annotations=WRITE)
def jarvis_run_study(
    order_id: RunId, dataset_id: DatasetId | None = None,
    ledger_dataset_id: DatasetId | None = None, marks_dataset_id: DatasetId | None = None,
    rows: list[Row] | None = None,
    ledger: list[Row] | None = None, marks: list[Row] | None = None,
    allow_unverified_rows: bool = False,
    partition: Literal["training", "holdout"] = "training",
) -> dict[str, Any]:
    """Analyze the recorded training partition or evaluate a holdout after choices are frozen.

    Split registered snapshots before analytical work. P&L requires both a ledger
    and independent marks split at the same cutoff.
    """
    if allow_unverified_rows or any(data is not None for data in (rows, ledger, marks)):
        raise ToolError("Inline rows cannot bypass splitting. Register the snapshots and record their splits.")
    if dataset_id is None or (ledger_dataset_id is None) != (marks_dataset_id is None):
        raise ToolError("Provide dataset_id and, for P&L, both ledger_dataset_id and marks_dataset_id.")
    return operation("study", parent=order_id, dataset_id=dataset_id, partition=partition,
                     ledger_dataset_id=ledger_dataset_id, marks_dataset_id=marks_dataset_id)


@mcp.tool(annotations=READ)
def jarvis_list_runs(limit: Annotated[int, Field(ge=1, le=100)] = 20) -> dict[str, Any]:
    """List recent runs in this plugin's shared journal, newest first."""
    path = state_dir() / "journal.sqlite3"
    if not path.is_file():
        return {"runs": []}
    with closing(open_journal()) as db:
        rows = db.execute("SELECT id, factory, action, created, parent, status FROM runs "
                          "ORDER BY created DESC, id DESC LIMIT ?", (limit,))
        return {"runs": [dict(row) for row in rows]}


@mcp.tool(annotations=READ)
def jarvis_get_run(run_id: RunId) -> dict[str, Any]:
    """Read a run's output, evidence fingerprint, evaluation, open issues and human reviews."""
    if not (state_dir() / "journal.sqlite3").is_file():
        raise ToolError("Unknown run ID.")
    result = operation("show", run=run_id)
    add_test_markdown(result)
    return result


def add_test_markdown(result):
    brief = (result.get("output") or {}).get("brief") or {}
    if calculation := brief.get("test_calculation"):
        result["test_markdown"] = calculations.markdown(brief["test"], calculation)


if RECEIPTS:
    try:
        import receipt_tools
    except ImportError as exc:
        raise SystemExit(f"Claim receipts are switched on, but this Jarvis build lacks {exc.name}. "
                         "Reinstall Jarvis or switch claim receipts off.") from None
    receipt_tools.register(mcp, state_dir, READ, WRITE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    review = commands.add_parser("review", help="Show or export the exact stored brief for review")
    review.add_argument("run_id")
    review.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    recipe = commands.add_parser("prepare-recipe", help="Verify, journal and open a candidate recipe")
    recipe.add_argument("--profile", required=True)
    recipe.add_argument("--revision", required=True, type=int)
    recipe.add_argument("--recipe", required=True)
    recipe.add_argument("--dataset-id", required=True)
    recipe.add_argument("--file", action="append", default=[])
    recipe.add_argument("--check", required=True, help="Trusted verification command as a JSON argument array")
    approval = commands.add_parser("approve", help="Approve the exact reviewed brief")
    approval.add_argument("run_id")
    approval.add_argument("--hash", required=True, help="brief_sha256 from the reviewed draft")
    approval.add_argument("--reviewer", default="Researcher")
    from review_http import UI_PORT

    ui = commands.add_parser("review-ui", help="Open the local browser review app")
    ui.add_argument("--reviewer", default="Researcher")
    ui.add_argument("--port", type=int, default=UI_PORT)
    args = parser.parse_args()
    if args.command in ("review", "approve", "prepare-recipe"):
        try:
            if args.command == "review":
                result = operation("approval-request", draft_id=args.run_id)
                write_json_result(result, args.output)
            elif args.command == "prepare-recipe":
                result = operation("recipe-review", recipe=args.recipe, dataset_id=args.dataset_id,
                                   check=json.loads(args.check), file=args.file, profile=args.profile,
                                   revision=args.revision)
                write_json_result(jarvis_review_recipe(result["run_id"]), None)
            else:
                result = jarvis_approve_brief(args.run_id, args.hash, args.reviewer)
                write_json_result(result, None)
        except (OSError, ValueError, ToolError) as error:
            parser.exit(1, f"{error}\n")
    elif args.command:
        try:
            review_command(args)
        except (LookupError, OSError, ValueError, ToolError) as error:
            parser.exit(1, f"{error}\n")
        except KeyboardInterrupt:
            pass
    else:
        mcp.run(transport="stdio")


def review_command(args):
    from review_http import serve

    if not 1 <= len(args.reviewer.strip()) <= 100:
        raise ValueError("Enter a reviewer name of 1 to 100 characters.")
    serve(args.port, local_review_handler(args.reviewer), "Jarvis review")


def local_review_handler(reviewer):
    from review_http import reviewer_handler
    from review_queue import ReviewConflict


    def load(draft_id):
        try:
            jarvis_review_status(draft_id)
        except ToolError as exc:
            raise ReviewConflict(str(exc)) from exc
        return ReviewQueue(state_dir()).page_data(draft_id)

    def decide(draft_id, decision):
        try:
            return decide_review(draft_id, decision)
        except ToolError as exc:
            raise ReviewConflict(str(exc)) from exc

    return reviewer_handler(load, decide, reviewer, approval.review_request, store.encode, stored_recipe_review)


if __name__ == "__main__":
    main()

# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0", "python-dotenv==1.2.4"]
# ///
"""Jarvis research factories over MCP stdio. Run with uv run --script server.py."""
import argparse
from contextlib import closing
import csv
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from typing import Annotated, Any, Literal, get_args

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from factories.kit.cli_output import write_json_result
from factories.kit import profiles
from review_queue import ReviewQueue


FACTORIES = Path(__file__).resolve().parent / "factories"
EXAMPLES = FACTORIES / "examples"
BuiltInTopic = Literal["index-options", "equity-events"]
Skill = Literal["jarvis-start", "jarvis-create-topic", "jarvis-create-profile", "idea-discovery", "outsmart", "research-framing", "study", "engineering"]
TOPIC_ID_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"
TopicId = Annotated[str, Field(pattern=TOPIC_ID_PATTERN, max_length=64)]
TopicText = Annotated[str, Field(min_length=1, max_length=500)]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
DatasetId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]
BriefHash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Row = dict[str, str | int | float]

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
LIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
mcp = MCPServer("Jarvis", version="0.3.1", instructions=(
    "Use Jarvis for equity and index research. Start with jarvis_list_topics. "
    "To create a research topic, follow the jarvis-create-topic guide. "
    "Each research idea has its own versioned profile. Follow jarvis-create-profile to set it up. "
    "Use analysis method for the way an idea is tested and its results calculated. "
    "For a new study, follow the jarvis-start guide and show the recorded draft receipt. "
    "Read the research-framing guide before drafting and the study guide before running a study. "
    "Use jarvis_get_skill if your client does not expose the guides as skills. "
    "Show the exact brief and wait for the researcher's explicit approval before calling jarvis_approve_brief. "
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


class ResearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1)
    hypothesis: str = ""
    population: str = ""
    risk: str = ""
    unit: str = ""
    pnl_currency: str = ""
    benchmark_description: str = ""
    analysis_method: dict[str, Any] | None = Field(default=None, description=(
        "For an installed method, give its module and parameters. Jarvis records the module's own name "
        "and description. For a method that is not installed, give a name and description without a module."))
    implementation_requirements: list[str] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)
    universe: str = ""
    window: str = ""
    metric: str = ""
    benchmark: ZeroBenchmark | MatchedBenchmark | None = None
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
    return topic or desk or "index-options"


def profile_result(action, *args, **kwargs):
    try:
        return action(state_dir(), *args, **kwargs)
    except (ValueError, OSError) as exc:
        raise ToolError(str(exc)) from exc


def factory(*args: str | Path, topic: str | None = None, profile_id: str | None = None,
            revision: int | None = None, timeout: float | None = None) -> dict:
    selection = []
    if topic is not None:
        selection += ["--topic", topic]
    if profile_id is not None:
        selection += ["--profile", profile_id]
    if revision is not None:
        selection += ["--revision", str(revision)]
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(FACTORIES / "run.py"),
         "--state", str(state_dir()), "--trace", "off",
         *selection, *map(str, args)],
        cwd=FACTORIES, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
    )
    if result.returncode:
        if result.stdout.strip():
            failure = json.loads(result.stdout)
            raise ToolError(f"Run {failure['run_id']} failed: {failure['output']['error']}")
        raise ToolError(result.stderr.strip() or "The Jarvis factory could not start.")
    return json.loads(result.stdout)


def write_json(directory: str, name: str, value: BaseModel) -> Path:
    path = Path(directory) / name
    path.write_text(value.model_dump_json(exclude_unset=True), encoding="utf-8")
    return path


def write_rows(directory: str, name: str, rows: list[Row]) -> Path:
    path = Path(directory) / name
    columns = dict.fromkeys(column for row in rows for column in row)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(columns))
        writer.writeheader()
        writer.writerows(rows)
    return path


def approval_helpers():
    # The factory CLI and its kit use the same import root.
    if str(FACTORIES) not in sys.path:
        sys.path.insert(0, str(FACTORIES))
    from kit import approval, store

    return approval, store


def stored_review_request(draft_id: str) -> dict:
    if not (state_dir() / "journal.sqlite3").is_file():
        raise LookupError("Unknown draft ID.")
    with closing(open_journal()) as db:
        row = db.execute("SELECT output FROM runs WHERE id=? AND action='framing' AND status='ok'",
                         (draft_id,)).fetchone()
    if row is None:
        raise LookupError("Unknown draft ID.")
    approval, _ = approval_helpers()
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


def review_result(summary: dict) -> dict:
    port = review_port()
    if port is None:
        return summary
    return {**summary, "review_url": f"http://127.0.0.1:{port}/review/{summary['draft_id']}",
            "review_url_opens_on": "the computer running Jarvis"}


@mcp.tool(annotations=WRITE)
def jarvis_submit_review(draft_id: RunId, prior_draft_id: RunId | None = None) -> dict[str, Any]:
    """Queue a ready stored brief for review. Link a requested revision explicitly."""
    try:
        summary = ReviewQueue(state_dir()).submit(stored_review_request(draft_id), prior_draft_id)
    except (LookupError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    return review_result(summary)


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
            approval, _ = approval_helpers()
            approved = json.loads(row["output"])
            approval.validate(request, approved)
        summary = {key: data[key] for key in ("draft_id", "prior_id", "status", "feedback", "approval_id")}
        return review_result(summary)
    except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
        raise ToolError(f"The review status could not be verified: {exc}") from exc


def decide_review(draft_id: str, decision: dict) -> dict:
    queue = ReviewQueue(state_dir())
    approval, _ = approval_helpers()
    try:
        # Older drafts and CLI-created drafts may not have a queue entry yet.
        try:
            queue.page_data(draft_id)
        except LookupError:
            queue.submit(stored_review_request(draft_id))

        def record(draft, fingerprint, reviewer):
            return factory("approve", draft, "--hash", fingerprint, "--reviewer", reviewer,
                           timeout=8)["run_id"]

        result = queue.decide(draft_id, decision, stored_review_request, approval.validate, record)
        return review_result(result)
    except (LookupError, ValueError, OSError, sqlite3.Error) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool(annotations=WRITE)
def jarvis_approve_brief(draft_id: RunId, brief_sha256: BriefHash,
                        reviewer: str = "Researcher") -> dict[str, Any]:
    """Record approval of the displayed brief only after the researcher explicitly agrees.

    Use the exact displayed draft ID and hash. Never infer approval from a request to
    draft or revise a brief. The reviewer name is a label, not an authenticated identity.
    """
    approval, _ = approval_helpers()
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
    return {slug: profiles.legacy_context(FACTORIES / "profiles" / f"{slug}.json") for slug in get_args(BuiltInTopic)}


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
def jarvis_create_profile(topic: TopicId, request: ResearchRequest, operation_id: str) -> dict[str, Any]:
    """Create a distinct profile for one research idea. Reuse the operation ID when retrying.

    A setting left out or blank inherits the topic default. To clear an inherited setting,
    revise the saved profile.
    """
    return profile_result(profiles.create_profile, topic, request.model_dump(exclude_unset=True), operation_id)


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
    """Read a Jarvis workflow guide, including how to create a topic or start a study."""
    return (FACTORIES / ".agents" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


@mcp.tool(annotations=READ)
def jarvis_get_example(desk: BuiltInTopic | None = None, *, topic: BuiltInTopic | None = None) -> dict[str, Any]:
    """Load a built-in topic's synthetic brief request and its server-resolved observation dataset ID.

    Pass the topic ID. The desk argument and result field are the same ID under its older name.
    """
    chosen = selected_topic(topic, desk)
    prefix = "index" if chosen == "index-options" else "equity"
    return {"evidence": "synthetic", "topic": chosen, "desk": chosen,
            "request": read_json(EXAMPLES / f"{prefix}-request.json"),
            "dataset_id": f"synthetic-{prefix}-events"}


@mcp.tool(annotations=READ)
def jarvis_list_datasets() -> dict[str, Any]:
    """List study dataset IDs, input roles, sources, versions and snapshot hashes."""
    return factory("list-datasets")


@mcp.tool(annotations=WRITE)
def jarvis_replay_discovery() -> dict[str, Any]:
    """Record the offline Orion Index discovery example, with cited lead and alternative."""
    return factory("discovery", EXAMPLES / "packet.json", "--fixture", EXAMPLES / "discovery-replay.json")


@mcp.tool(annotations=LIVE)
def jarvis_discover(packet: Packet, desk: BuiltInTopic | None = None, *, topic: TopicId | None = None) -> dict[str, Any]:
    """Send a dated packet to the operator-configured model for a lead and independent challenge.

    This makes two provider calls using the server's Jarvis credentials. For discovery with
    the current chat model use jarvis_get_skill with idea-discovery and outsmart.
    """
    with tempfile.TemporaryDirectory(prefix="jarvis-discovery-") as temp:
        return factory("discovery", write_json(temp, "packet.json", packet), topic=selected_topic(topic, desk))


@mcp.tool(annotations=WRITE)
def jarvis_frame_brief(
    request: ResearchRequest | None = None, desk: BuiltInTopic | None = None,
    discovery_id: RunId | None = None, candidate: Literal["lead", "alternative"] | None = None,
    prior_draft_id: RunId | None = None, *, topic: TopicId | None = None,
    profile_id: TopicId | None = None, revision: Annotated[int, Field(ge=1)] | None = None,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Draft a brief for human review. Include only choices supplied by the researcher.

    You may link a discovery run by passing both its ID and the selected candidate.
    The selected idea uses the discovery run's topic.
    A new question creates its own profile, where a blank setting inherits the topic default.
    To resume, supply profile_id and revision.
    Reuse operation_id on retries. Edit settings through jarvis_revise_profile first.
    Pass prior_draft_id when revising a draft after the reviewer requested changes.
    Return the brief, open questions and exact brief_sha256 to the researcher.
    """
    selection = []
    if (discovery_id is None) != (candidate is None):
        raise ToolError("Supply discovery_id and candidate together.")
    if discovery_id:
        selection = ["--from-run", discovery_id, "--candidate", candidate]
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
                profiles.validate_framing_selection(prior_profile, chosen_topic, discovery)
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise ToolError(str(exc)) from exc
            if profile_id is None:
                if request is None:
                    raise ToolError("Supply revised research settings or a revised profile.")
                # A resent request states what changed. Its blank fields leave the saved settings alone.
                changes = {key: value for key, value in request.model_dump(exclude_unset=True).items()
                           if not profiles.blank(value)}
                updated = profile_result(profiles.revise_profile, prior_profile_id, changes, old_brief["revision"],
                                         operation_id or "revise-" + prior_draft_id + "-" + profiles.digest(changes)[:16])
                profile_id, revision = updated["profile_id"], updated["revision"]
    if chosen_topic is None and profile_id is None and discovery_id is None:
        chosen_topic = selected_topic(None, None)
    if operation_id:
        selection += ["--operation-id", operation_id]
    with tempfile.TemporaryDirectory(prefix="jarvis-brief-") as temp:
        request_path = [write_json(temp, "request.json", request)] if request is not None else []
        result = factory("framing", *request_path, *selection, topic=chosen_topic,
                         profile_id=profile_id, revision=revision)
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
    return factory("order", "--approval", approval_id)


@mcp.tool(annotations=WRITE)
def jarvis_run_study(
    order_id: RunId, dataset_id: DatasetId | None = None,
    ledger_dataset_id: DatasetId | None = None, marks_dataset_id: DatasetId | None = None,
    rows: list[Row] | None = None,
    ledger: list[Row] | None = None, marks: list[Row] | None = None,
    allow_unverified_rows: bool = False,
) -> dict[str, Any]:
    """Run the approved analysis method using server-resolved study snapshots.

    Use jarvis_list_datasets to find IDs. For P&L, provide both ledger_dataset_id and
    marks_dataset_id. Legacy inline rows require both operator opt-in and explicit
    allow_unverified_rows=true and produce unverified provenance.
    """
    registered = (dataset_id, ledger_dataset_id, marks_dataset_id)
    inline = (rows, ledger, marks)
    if any(item is not None for item in registered):
        if any(item is not None for item in inline) or allow_unverified_rows:
            raise ToolError("Choose registered snapshots or unverified inline rows for the entire study.")
        if dataset_id is None or (ledger_dataset_id is None) != (marks_dataset_id is None):
            raise ToolError("Provide dataset_id and, for P&L, both ledger_dataset_id and marks_dataset_id.")
        args = ["study", order_id, "--dataset-id", dataset_id]
        if ledger_dataset_id is not None:
            args += ["--ledger-dataset-id", ledger_dataset_id, "--marks-dataset-id", marks_dataset_id]
        return factory(*args)
    if rows is None or not allow_unverified_rows:
        raise ToolError("Provide a registered dataset_id. Legacy inline rows require allow_unverified_rows=true.")
    if (ledger is None) != (marks is None):
        raise ToolError("P&L requires both ledger and marks.")
    with tempfile.TemporaryDirectory(prefix="jarvis-study-") as temp:
        args = ["study", order_id, write_rows(temp, "rows.csv", rows),
                "--unverified-source", "inline_mcp_rows"]
        if ledger is not None:
            args += ["--ledger", write_rows(temp, "ledger.csv", ledger),
                     "--marks", write_rows(temp, "marks.csv", marks)]
        return factory(*args)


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
    return factory("show", run_id)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    review = commands.add_parser("review", help="Show or export the exact stored brief for review")
    review.add_argument("run_id")
    review.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    approval = commands.add_parser("approve", help="Approve the exact reviewed brief")
    approval.add_argument("run_id")
    approval.add_argument("--hash", required=True, help="brief_sha256 from the reviewed draft")
    approval.add_argument("--reviewer", default="Researcher")
    from review_http import UI_PORT

    ui = commands.add_parser("review-ui", help="Open the local browser review app")
    ui.add_argument("--reviewer", default="Researcher")
    ui.add_argument("--port", type=int, default=UI_PORT)
    args = parser.parse_args()
    if args.command in ("review", "approve"):
        try:
            if args.command == "review":
                result = factory("approval-request", args.run_id)
                write_json_result(result, args.output)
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

    approval, store = approval_helpers()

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

    return reviewer_handler(load, decide, reviewer, approval.review_request, store.encode)


if __name__ == "__main__":
    main()

# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==2.3.0", "cryptography==50.0.2", "python-dotenv==1.2.4"]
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


FACTORIES = Path(__file__).resolve().parent / "factories"
EXAMPLES = FACTORIES / "examples"
Desk = Literal["index-options", "equity-events"]
Skill = Literal["idea-discovery", "outsmart", "research-framing", "study", "engineering"]
RunId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
DatasetId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")]
Row = dict[str, str | int | float]

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
LIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
mcp = MCPServer("Jarvis", version="0.1.0", instructions=(
    "Use Jarvis for equity and index research. Start with jarvis_list_desks. "
    "Read the research-framing guide before drafting and the study guide before running a study. "
    "Use jarvis_get_skill if your client does not expose the guides as skills. "
    "Direct the researcher to export the exact stored draft and sign it on their trusted machine. "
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


def parent_desk(run_id: str) -> Desk:
    if not (state_dir() / "journal.sqlite3").is_file():
        raise ToolError("Unknown run ID.")
    with closing(open_journal()) as db:
        row = db.execute("SELECT json_extract(input, '$.desk.desk') FROM runs WHERE id = ?",
                         (run_id,)).fetchone()
    if row is None:
        raise ToolError("Unknown run ID.")
    for slug in get_args(Desk):
        if row[0] == read_json(FACTORIES / "profiles" / f"{slug}.json")["desk"]:
            return slug
    raise ToolError("The referenced run has no matching bundled desk profile.")


def factory(*args: str | Path, desk: Desk = "index-options") -> dict:
    # Keep argument parsing, run evidence, human approval and recipe checks in Jarvis.
    result = subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(FACTORIES / "run.py"),
         "--state", str(state_dir()), "--trace", "off",
         "--profile", str(FACTORIES / "profiles" / f"{desk}.json"), *map(str, args)],
        cwd=FACTORIES, capture_output=True, text=True, encoding="utf-8",
    )
    if result.returncode:
        if result.stdout.strip():
            failure = json.loads(result.stdout)
            raise ToolError(f"Run {failure['run_id']} failed: {failure['output']['error']}")
        raise ToolError(result.stderr.strip() or "The Jarvis factory could not start.")
    return json.loads(result.stdout)


def write_json(directory: str, name: str, value: BaseModel) -> Path:
    path = Path(directory) / name
    path.write_text(value.model_dump_json(exclude_none=True), encoding="utf-8")
    return path


def write_rows(directory: str, name: str, rows: list[Row]) -> Path:
    path = Path(directory) / name
    columns = dict.fromkeys(column for row in rows for column in row)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(columns))
        writer.writeheader()
        writer.writerows(rows)
    return path


@mcp.tool(annotations=READ)
def jarvis_list_desks() -> dict[str, Any]:
    """List the research desks, executable measures, benchmark rules and data columns."""
    desks = {}
    for slug in get_args(Desk):
        profile = read_json(FACTORIES / "profiles" / f"{slug}.json")
        profile["recipe"] = read_json(FACTORIES / "profiles" / profile["recipe"])
        desks[slug] = profile
    return desks


@mcp.tool(annotations=READ)
def jarvis_get_skill(name: Skill) -> str:
    """Read Jarvis's workflow for discovering, challenging, framing, studying or engineering."""
    return (FACTORIES / ".agents" / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


@mcp.tool(annotations=READ)
def jarvis_get_example(desk: Desk = "index-options") -> dict[str, Any]:
    """Load a synthetic brief request and its server-resolved observation dataset ID."""
    prefix = "index" if desk == "index-options" else "equity"
    return {"evidence": "synthetic", "desk": desk,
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
def jarvis_discover(packet: Packet, desk: Desk = "index-options") -> dict[str, Any]:
    """Send a dated packet to the operator-configured model for a lead and independent challenge.

    This makes two provider calls using the server's Jarvis credentials. For discovery with
    the current chat model use jarvis_get_skill with idea-discovery and outsmart.
    """
    with tempfile.TemporaryDirectory(prefix="jarvis-discovery-") as temp:
        return factory("discovery", write_json(temp, "packet.json", packet), desk=desk)


@mcp.tool(annotations=WRITE)
def jarvis_frame_brief(
    request: ResearchRequest, desk: Desk = "index-options",
    discovery_id: RunId | None = None, candidate: Literal["lead", "alternative"] | None = None,
) -> dict[str, Any]:
    """Draft a brief for human review. Include only choices supplied by the researcher.

    You may link a discovery run by passing both its ID and the selected candidate.
    Return the brief, open questions and exact brief_sha256 to the researcher.
    """
    selection = []
    if (discovery_id is None) != (candidate is None):
        raise ToolError("Supply discovery_id and candidate together.")
    if discovery_id:
        selection = ["--from-run", discovery_id, "--candidate", candidate]
    with tempfile.TemporaryDirectory(prefix="jarvis-brief-") as temp:
        result = factory("framing", write_json(temp, "request.json", request), *selection, desk=desk)
    if result["output"]["readiness"] == "review":
        draft_id = result["run_id"]
        result["researcher_next_step"] = (
            "Export the stored brief and bring the request to the trusted reviewer machine. "
            "Review the complete brief in the signing prompt before confirming.\n"
            f"uv run --script server.py review {draft_id} -o request.json\n"
            'uv run --script factories/run.py sign-approval request.json --reviewer "YOUR_NAME" '
            '--private-key "REVIEWER_KEY.pem" --encrypted-key -o signed.json\n'
            "Bring the signed certificate back to the Jarvis host and import it.\n"
            f"uv run --script server.py approve {draft_id} --signature signed.json"
        )
    return result


@mcp.tool(annotations=WRITE)
def jarvis_create_work_order(approval_id: RunId) -> dict[str, Any]:
    """Create a research work order from a verified reviewer signature using the original desk."""
    return factory("order", "--approval", approval_id, desk=parent_desk(approval_id))


@mcp.tool(annotations=WRITE)
def jarvis_run_study(
    order_id: RunId, dataset_id: DatasetId | None = None,
    ledger_dataset_id: DatasetId | None = None, marks_dataset_id: DatasetId | None = None,
    rows: list[Row] | None = None,
    ledger: list[Row] | None = None, marks: list[Row] | None = None,
    allow_unverified_rows: bool = False,
) -> dict[str, Any]:
    """Run the approved recipe using server-resolved study snapshots.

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
        return factory(*args, desk=parent_desk(order_id))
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
        return factory(*args, desk=parent_desk(order_id))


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
    review = commands.add_parser("review", help="Export the exact stored brief for trusted reviewer signing")
    review.add_argument("run_id")
    review.add_argument("-o", "--output", type=Path, help="Write UTF-8 JSON to this file")
    approval = commands.add_parser("approve", help="Import a trusted reviewer's signed approval")
    approval.add_argument("run_id")
    approval.add_argument("--signature", required=True, type=Path)
    args = parser.parse_args()
    if args.command in ("review", "approve"):
        try:
            if args.command == "review":
                result = factory("approval-request", args.run_id)
                write_json_result(result, args.output)
            else:
                result = factory("approve", args.run_id, "--signature", args.signature.resolve(),
                                 desk=parent_desk(args.run_id))
                write_json_result(result, None)
        except (OSError, ValueError, ToolError) as error:
            parser.exit(1, f"{error}\n")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()

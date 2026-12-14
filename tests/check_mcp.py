"""Live stdio MCP check for a Jarvis server directory or a .mcpb bundle.

The server process gets its own working directory and JARVIS_STATE_DIR. PYTHONPATH
is not passed through. Run the client with the same pins as server.py:

  uv run --with mcp==2.3.0 --with python-dotenv==1.2.4 python tests/check_mcp.py SERVER [--save PATH] [--compare PATH]
"""
import argparse
import asyncio
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import PaginatedRequestParams

REVIEWER = "SYNTHETIC FIXTURE DECISION"
SKILLS = (
    "jarvis-start", "jarvis-create-topic", "jarvis-create-profile", "idea-discovery",
    "outsmart", "research-framing", "study", "engineering", "analysis-recipe",
)
INDEX_MEASURED = 3


def fail(message):
    raise SystemExit(message)


def extract_mcpb(bundle: Path) -> tuple[Path, Path]:
    dest = Path(tempfile.mkdtemp(prefix="jarvis-mcpb-"))
    root = dest.resolve()
    with zipfile.ZipFile(bundle) as archive:
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            if os.path.commonpath((root, target)) != str(root):
                fail(f"Refusing to extract {member.filename!r} outside {root}")
        archive.extractall(root)
    if not all((root / name).is_file() for name in ("server.py", "manifest.json", "pyproject.toml")):
        fail(f"{bundle} is missing an entry-point file")
    return root, dest


def resolve_server(target: Path) -> tuple[Path, Path | None]:
    target = target.expanduser().resolve()
    if target.is_file() and target.suffix.lower() == ".mcpb":
        return extract_mcpb(target)
    if target.is_dir() and (target / "server.py").is_file():
        return target, None
    fail(f"{target} is not a server directory or a .mcpb bundle")
    raise AssertionError


def contracts(tools) -> list[dict]:
    rows = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
    return sorted(rows, key=lambda item: item["name"])


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


async def listed_tools(session) -> list:
    tools, cursor = [], None
    while True:
        params = PaginatedRequestParams(cursor=cursor) if cursor else None
        page = await session.list_tools(params=params)
        tools.extend(page.tools)
        cursor = page.next_cursor
        if not cursor:
            return tools


def check_contracts(live, save: Path | None, compare: Path | None) -> None:
    if compare:
        previous = json.loads(compare.read_text(encoding="utf-8"))
        saved = previous["tools"] if isinstance(previous, dict) else previous
        live_map = {item["name"]: item for item in live}
        saved_map = {item["name"]: item for item in saved}
        added = sorted(set(live_map) - set(saved_map))
        removed = sorted(set(saved_map) - set(live_map))
        changed = sorted(name for name in set(live_map) & set(saved_map)
                         if canonical(live_map[name]) != canonical(saved_map[name]))
        if added or removed or changed:
            fail("tool contracts differ from "
                 f"{compare}: added={added or '-'} removed={removed or '-'} changed={changed or '-'}")
    if save:
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_text(json.dumps({"tools": live}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


async def call(session, name, arguments=None):
    result = await session.call_tool(name, arguments or {})
    if result.is_error:
        text = "".join(getattr(block, "text", "") for block in result.content)
        fail(f"{name} failed: {text}")
    if result.structured_content is not None:
        return result.structured_content
    text = "".join(getattr(block, "text", "") for block in result.content)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def provenance_ok(output) -> None:
    provenance = output["input_provenance"]
    if set(provenance) != {"observations", "ledger", "marks"}:
        fail(f"provenance roles were {sorted(provenance)}")
    if any(item.get("evidence") != "synthetic" for item in provenance.values()):
        fail("study provenance was not synthetic")


async def workflow(session, topic, discovery_id=None):
    example = await call(session, "jarvis_get_example", {"topic": topic})
    arguments = {"topic": topic, "request": example["request"], "operation_id": uuid.uuid4().hex}
    if discovery_id:
        arguments["discovery_id"] = discovery_id
        arguments["candidate"] = "alternative"
    draft = await call(session, "jarvis_frame_brief", arguments)
    if draft["output"]["readiness"] != "review":
        fail(f"{topic} brief was {draft['output']['readiness']}, not ready for exact approval")
    decision = await call(session, "jarvis_approve_brief", {
        "draft_id": draft["run_id"], "brief_sha256": draft["output"]["brief_sha256"], "reviewer": REVIEWER,
    })
    order = await call(session, "jarvis_create_work_order", {"approval_id": decision["approval_id"]})
    for dataset_id in (example["dataset_id"], "synthetic-ledger", "synthetic-marks"):
        await call(session, "jarvis_split_dataset", {"dataset_id": dataset_id, **example["split"]})
    report = await call(session, "jarvis_run_study", {
        "order_id": order["run_id"], "dataset_id": example["dataset_id"], "partition": "training",
        "ledger_dataset_id": "synthetic-ledger", "marks_dataset_id": "synthetic-marks",
    })
    output = report["output"]
    provenance_ok(output)
    if output["pnl"]["net"] != "12":
        fail(f"{topic} training P&L net was {output['pnl']['net']}")
    output["run_id"] = report["run_id"]
    return output


def check_index(output) -> None:
    pairs = output["by_event"]
    if output["n"] != 4 or len(pairs) != 4:
        fail(f"expected four matched pairs, got n={output['n']} by_event={len(pairs)}")
    if output["mean_excess_change"] != "-0.275":
        fail(f"mean excess change was {output['mean_excess_change']}")


async def verify(server: Path, state: Path, idle: Path, save: Path | None, compare: Path | None) -> dict:
    manifest = server / "manifest.json"
    launch = {"command": "uv", "args": ["run", "--script", str(server / "server.py")]}
    if manifest.is_file():
        launch = json.loads(manifest.read_text(encoding="utf-8"))["server"]["mcp_config"]
    params = StdioServerParameters(
        command=launch["command"],
        args=[arg.replace("${__dirname}", str(server)) for arg in launch["args"]],
        cwd=str(idle),
        env={"JARVIS_STATE_DIR": str(state), "UV_PYTHON": sys.executable},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            live = contracts(await listed_tools(session))
            if len(live) != 24:
                fail(f"expected 24 MCP tools, got {len(live)}")
            check_contracts(live, save, compare)
            discovery = await call(session, "jarvis_replay_discovery")
            if discovery["output"]["mode"] != "synthetic replay":
                fail(f"discovery mode was {discovery['output'].get('mode')}")
            guides = []
            for name in SKILLS:
                text = await call(session, "jarvis_get_skill", {"name": name})
                if isinstance(text, dict):
                    text = text.get("result", "")
                if not isinstance(text, str) or not text.strip():
                    fail(f"skill {name} did not return its guide")
                guides.append(name)
            listed = await call(session, "jarvis_list_datasets")
            dataset_ids = {item["dataset_id"] for item in listed["datasets"]}
            required = {"synthetic-index-events", "synthetic-equity-events", "synthetic-ledger", "synthetic-marks"}
            if not required <= dataset_ids:
                fail(f"missing datasets: {sorted(required - dataset_ids)}")
            equity = await workflow(session, "equity-events")
            samples, seen = [], set()
            for index in range(INDEX_MEASURED + 1):
                started = time.perf_counter()
                output = await workflow(session, "index-options", discovery["run_id"])
                elapsed = (time.perf_counter() - started) * 1000
                check_index(output)
                if output["run_id"] in seen:
                    fail("index study reused a run id")
                seen.add(output["run_id"])
                if index:
                    samples.append(round(elapsed, 1))
                else:
                    warmup = round(elapsed, 1)
    return {
        "server": str(server),
        "tools": len(live),
        "schemas": str(save) if save else None,
        "compared": str(compare) if compare else None,
        "discovery": discovery["output"]["mode"],
        "skills": len(guides),
        "datasets": sorted(dataset_ids),
        "equity": {"pnl_net": equity["pnl"]["net"], "provenance": "synthetic", "partition": "training"},
        "index": {
            "pairs": 4, "mean_excess_change": "-0.275", "provenance": "synthetic",
            "pnl_net": "12", "partition": "training",
        },
        "latency_ms": {"index_warmup": warmup, "index_samples": samples,
                       "index_warm_median": round(statistics.median(samples), 1)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Jarvis server directory or .mcpb bundle")
    parser.add_argument("--save", type=Path, help="Write live tool contracts as JSON")
    parser.add_argument("--compare", type=Path, help="Fail when live tool contracts differ from this JSON")
    args = parser.parse_args()
    server, extracted = resolve_server(args.server)
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-mcp-state-") as state, \
             tempfile.TemporaryDirectory(prefix="jarvis-mcp-cwd-") as idle:
            report = asyncio.run(verify(server, Path(state), Path(idle), args.save, args.compare))
    finally:
        if extracted is not None:
            shutil.rmtree(extracted, ignore_errors=True)
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()

"""Live stdio MCP check for a Jarvis server directory or a .mcpb bundle.

The server process gets its own working directory and JARVIS_STATE_DIR. PYTHONPATH
is not passed through. Run the client with the same pins as server.py:

  uv run --with mcp==2.3.0 --with python-dotenv==1.2.4 python tests/check_mcp.py SERVER [--save PATH] [--compare PATH]
"""
import argparse
import asyncio
import json
import os
import re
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
VERSION = "0.8.0"
SKILLS = (
    "jarvis-daily", "jarvis-start", "jarvis-create-topic", "jarvis-create-profile", "idea-discovery",
    "outsmart", "research-framing", "study", "engineering", "analysis-recipe",
)
TOOL_COUNT = 63
VIEW_TOOLS = ("jarvis_view_evidence",)
VIEW_RESOURCE_URI = "ui://jarvis/research-view.html"
VIEW_MIME_TYPE = "text/html;profile=mcp-app"
VIEW_CONTENT_KEYS = (
    "ui_resource_uri", "mime_type", "selected_view", "available_views", "preliminary",
    "provenance_badges", "runs", "view_spec", "openui_lang", "reconciliation",
    "warnings", "text_fallback",
)
REFLECTION_TOOLS = ("jarvis_review_research", "jarvis_get_reflection", "jarvis_restore_reflection",
                    "jarvis_list_lessons", "jarvis_review_lesson", "jarvis_lesson_trial", "jarvis_record_lesson_attempt")
MEMORY_TOOLS = ("jarvis_search_studies", "jarvis_recall", "jarvis_rebuild_memory", "jarvis_record_conclusion")
DAILY_TOOLS = ("jarvis_daily", "jarvis_remember", "jarvis_investigate")
SNAPSHOT_KEYS = ("briefing_id", "items", "notes", "changes")
INVESTIGATE_KEYS = ("presented", "current", "profile_changed", "notes", "feasibility")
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


async def listed_resources(session) -> list:
    found, cursor = [], None
    while True:
        params = PaginatedRequestParams(cursor=cursor) if cursor else None
        page = await session.list_resources(params=params)
        found.extend(page.resources)
        cursor = page.next_cursor
        if not cursor:
            return found


def wire(value) -> dict:
    return value.model_dump(mode="json", by_alias=True, exclude_none=True)


def require_csp(payload: dict, label: str) -> None:
    meta = payload.get("_meta")
    ui = meta.get("ui") if isinstance(meta, dict) else None
    csp = ui.get("csp") if isinstance(ui, dict) else None
    connect = csp.get("connectDomains") if isinstance(csp, dict) else None
    resources = csp.get("resourceDomains") if isinstance(csp, dict) else None
    if connect != [] or resources != []:
        fail(f"{label} _meta.ui.csp was {csp!r}")


def external_references(html: str) -> list[str]:
    """Names of network or code-execution references in the served view."""
    found = []
    lowered = html.lower()
    for snippet in ("http://", "https://", "@import"):
        if snippet in lowered:
            found.append(snippet)
    if re.search(r"(?i)(?<![A-Za-z0-9_])fetch\s*\(", html):
        found.append("fetch(")
    if re.search(r"(?i)(?<![A-Za-z0-9_])xmlhttprequest(?![A-Za-z0-9_])", html):
        found.append("XMLHttpRequest")
    if re.search(r"(?i)(?<![A-Za-z0-9_])websocket(?![A-Za-z0-9_])", html):
        found.append("WebSocket")
    if re.search(r"(?i)(?<![A-Za-z0-9_])eventsource(?![A-Za-z0-9_])", html):
        found.append("EventSource")
    if re.search(r"(?i)(?<![A-Za-z0-9_])eval\s*\(", html):
        found.append("eval(")
    if re.search(r"(?i)(?<![A-Za-z0-9_])new\s+function\b", html):
        found.append("new Function")
    # href="data:," is an inline icon, not a fetch. Any other link target is external.
    for match in re.finditer(r"<\s*link\b[^>]*>", html, re.I | re.S):
        urls = re.findall(r"""(?i)\b(?:href|src)\s*=\s*(['"]?)([^'"\s>]+)""", match.group(0))
        if not urls or any(not value.lower().startswith("data:") for _, value in urls):
            found.append("<link")
            break
    if re.search(r"<\s*script\b[^>]*\bsrc\s*=", html, re.I | re.S):
        found.append("<script src")
    for match in re.finditer(r"<\s*img\b[^>]*\bsrc\s*=\s*(['\"]?)([^'\"\s>]+)", html, re.I | re.S):
        if not match.group(2).lower().startswith("data:"):
            found.append("<img src")
            break
    for match in re.finditer(r"url\(\s*(['\"]?)\s*([^'\"\)]*)", html, re.I):
        target = match.group(2).strip()
        if target.lower().startswith("data:") or target.startswith("#"):
            continue
        found.append("url(")
        break
    if re.search(r"""(?i)(?:(?:src|href|action|poster)\s*=\s*['\"]?\s*|url\(\s*['\"]?\s*|(?<=['"(=]))//[A-Za-z0-9]""", html):
        found.append("//host")
    return found


def check_tool_surface(live) -> None:
    if len(live) != TOOL_COUNT:
        fail(f"expected {TOOL_COUNT} MCP tools, got {len(live)}")
    ui_tools = []
    for item in live:
        name = item["name"]
        annotations = item.get("annotations")
        hint = annotations.get("readOnlyHint") if isinstance(annotations, dict) else None
        if type(hint) is not bool:
            fail(f"{name} annotations.readOnlyHint was {hint!r}")
        if name == "jarvis_view_evidence" and hint is not True:
            fail("jarvis_view_evidence was not annotated read-only")
        meta = item.get("_meta")
        if isinstance(meta, dict) and "ui" in meta:
            ui_tools.append(name)
    if ui_tools != ["jarvis_graph_view", "jarvis_view_evidence"]:
        fail(f"UI metadata was on {ui_tools or 'no tool'}")


def state_files(state: Path) -> set[str]:
    if not state.exists():
        return set()
    return {path.relative_to(state).as_posix() for path in state.rglob("*") if path.is_file()}


def check_view_contract(live) -> None:
    """Tool.meta serializes as ``_meta`` when dumped with by_alias=True."""
    live_map = {item["name"]: item for item in live}
    contract = live_map["jarvis_view_evidence"]
    if "meta" in contract or "_meta" not in contract:
        fail("jarvis_view_evidence contract field was "
             f"{'meta' if 'meta' in contract else 'missing'}, expected _meta; keys={sorted(contract)}")
    ui = contract["_meta"].get("ui") if isinstance(contract["_meta"], dict) else None
    if not isinstance(ui, dict) or ui.get("resourceUri") != VIEW_RESOURCE_URI:
        fail(f"jarvis_view_evidence _meta.ui.resourceUri was {ui!r}")


async def check_view_resource(session) -> None:
    resources = await listed_resources(session)
    match = next((resource for resource in resources if str(resource.uri) == VIEW_RESOURCE_URI), None)
    if match is None:
        fail(f"resource {VIEW_RESOURCE_URI} was not listed; found {[str(resource.uri) for resource in resources]}")
    if match.mime_type != VIEW_MIME_TYPE:
        fail(f"resource mime_type was {match.mime_type!r}, expected {VIEW_MIME_TYPE}")
    require_csp(wire(match), "resources/list")
    result = await session.read_resource(VIEW_RESOURCE_URI)
    contents = list(getattr(result, "contents", []) or [])
    if not contents:
        fail("resources/read returned no contents")
    parts = []
    for index, content in enumerate(contents):
        payload = wire(content)
        if payload.get("mimeType") != VIEW_MIME_TYPE:
            fail(f"resources/read contents[{index}] mimeType was {payload.get('mimeType')!r}, expected {VIEW_MIME_TYPE}")
        require_csp(payload, f"resources/read contents[{index}]")
        text = payload.get("text")
        if not isinstance(text, str):
            fail(f"resources/read contents[{index}] text was {type(text).__name__}")
        parts.append(text)
    html = "\n".join(parts)
    if "ui/initialize" not in html or "parseOpenUI" not in html:
        fail("research view HTML did not contain ui/initialize and parseOpenUI")
    hits = external_references(html)
    if hits:
        fail(f"research view HTML has external references: {hits}")


async def check_empty_view(session, state: Path) -> None:
    before = state_files(state)
    result = await session.call_tool("jarvis_view_evidence", {})
    if result.is_error:
        text = "".join(getattr(block, "text", "") for block in result.content)
        fail(f"jarvis_view_evidence on an empty state failed: {text}")
    content = result.structured_content
    if not isinstance(content, dict):
        fail(f"jarvis_view_evidence structuredContent was {type(content).__name__}")
    missing = [key for key in VIEW_CONTENT_KEYS if key not in content]
    if missing:
        fail(f"jarvis_view_evidence structuredContent missing {missing}")
    fallback = content.get("text_fallback")
    if not isinstance(fallback, str) or not fallback.strip():
        fail("jarvis_view_evidence text_fallback was blank")
    created = sorted(state_files(state) - before)
    if created:
        fail(f"jarvis_view_evidence created {created} in the state directory")


async def check_view_evidence(session, run_id) -> None:
    viewed = await call(session, "jarvis_view_evidence", {"run_ids": [run_id]})
    if not isinstance(viewed, dict):
        fail(f"jarvis_view_evidence returned {type(viewed).__name__}")
    reconciliation = viewed.get("reconciliation")
    if not isinstance(reconciliation, dict) or reconciliation.get("verified") is not True:
        fail(f"jarvis_view_evidence reconciliation was {reconciliation!r}")
    if viewed.get("ui_resource_uri") != VIEW_RESOURCE_URI:
        fail(f"jarvis_view_evidence ui_resource_uri was {viewed.get('ui_resource_uri')!r}")
    fallback = viewed.get("text_fallback")
    lang = viewed.get("openui_lang")
    if not isinstance(fallback, str) or not fallback.strip():
        fail("jarvis_view_evidence text_fallback was blank")
    if not isinstance(lang, str) or not lang.strip():
        fail("jarvis_view_evidence openui_lang was blank")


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


def require_keys(mapping, keys, label) -> None:
    if not isinstance(mapping, dict):
        fail(f"{label} was {type(mapping).__name__}")
    missing = [key for key in keys if key not in mapping]
    if missing:
        fail(f"{label} missing {missing}")


def match_native_guide(server: Path, name: str, text: str) -> None:
    path = server / "skills" / name / "SKILL.md"
    if not path.is_file():
        fail(f"native skill {name} is missing from {server}")
    if path.read_text(encoding="utf-8") != text:
        fail(f"native skill {name} does not match jarvis_get_skill")


async def daily_smoke(session) -> dict:
    operation_id = uuid.uuid4().hex
    snapshot = await call(session, "jarvis_daily", {"operation_id": operation_id})
    require_keys(snapshot, SNAPSHOT_KEYS, "jarvis_daily snapshot")
    items = snapshot["items"]
    if not isinstance(items, list) or len(items) < 2:
        fail("jarvis_daily snapshot needs a second idea to investigate")
    if not isinstance(snapshot["notes"], list) or not isinstance(snapshot["changes"], list):
        fail("jarvis_daily notes or changes was not a list")
    retry = await call(session, "jarvis_daily", {"operation_id": operation_id})
    require_keys(retry, SNAPSHOT_KEYS, "jarvis_daily retry")
    if retry["briefing_id"] != snapshot["briefing_id"] or retry["items"] != items:
        fail("jarvis_daily retry did not return the saved snapshot")
    await call(session, "jarvis_remember", {
        "operation_id": uuid.uuid4().hex, "kind": "preference", "key": "smoke",
        "value": "Synthetic continuity check.",
    })
    follow = await call(session, "jarvis_investigate", {
        "position": 2, "briefing_id": snapshot["briefing_id"],
    })
    require_keys(follow, INVESTIGATE_KEYS, "jarvis_investigate")
    if follow["presented"] != items[1]:
        fail("jarvis_investigate did not read the saved briefing")
    if follow["profile_changed"] is not False:
        fail(f"profile_changed was {follow['profile_changed']!r}")
    if not isinstance(follow["current"], dict) or not isinstance(follow["notes"], list):
        fail("jarvis_investigate current or notes had the wrong shape")
    if not isinstance(follow["feasibility"], dict):
        fail("jarvis_investigate feasibility was not an object")
    remembered = [note.get("value") for note in follow["notes"] if isinstance(note, dict)]
    if "Synthetic continuity check." not in remembered:
        fail("jarvis_investigate did not return the remembered note")
    return {"briefing_id": snapshot["briefing_id"], "position": 2, "items": len(items)}


def provenance_ok(output) -> None:
    provenance = output["input_provenance"]
    if set(provenance) != {"observations", "ledger", "marks"}:
        fail(f"provenance roles were {sorted(provenance)}")
    if any(item.get("evidence") != "synthetic" for item in provenance.values()):
        fail("study provenance was not synthetic")


async def workflow(session, topic, discovery_id=None, distinct_from=None):
    example = await call(session, "jarvis_get_example", {"topic": topic})
    arguments = {"topic": topic, "request": example["request"], "operation_id": uuid.uuid4().hex}
    if discovery_id:
        arguments["discovery_id"] = discovery_id
        arguments["candidate"] = "alternative"
    if distinct_from:
        arguments["distinct_from"] = sorted(distinct_from)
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
    output["profile_id"] = draft["output"]["brief"]["profile_id"]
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
            info = await session.initialize()
            if manifest.is_file():
                packaged = json.loads(manifest.read_text(encoding="utf-8"))["version"]
                if packaged != VERSION:
                    fail(f"manifest version was {packaged}, expected {VERSION}")
            if info.server_info.version != VERSION:
                fail(f"server version was {info.server_info.version}, expected {VERSION}")
            live = contracts(await listed_tools(session))
            if len(live) != TOOL_COUNT:
                fail(f"expected {TOOL_COUNT} MCP tools, got {len(live)}")
            names = {item["name"] for item in live}
            missing_tools = [name for name in (*DAILY_TOOLS, *MEMORY_TOOLS, *REFLECTION_TOOLS, *VIEW_TOOLS) if name not in names]
            if missing_tools:
                fail(f"missing MCP tools: {missing_tools}")
            check_tool_surface(live)
            check_view_contract(live)
            await check_view_resource(session)
            await check_empty_view(session, state)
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
                match_native_guide(server, name, text)
                guides.append(name)
            listed = await call(session, "jarvis_list_datasets")
            dataset_ids = {item["dataset_id"] for item in listed["datasets"]}
            required = {"synthetic-index-events", "synthetic-equity-events", "synthetic-ledger", "synthetic-marks"}
            if not required <= dataset_ids:
                fail(f"missing datasets: {sorted(required - dataset_ids)}")
            equity = await workflow(session, "equity-events")
            samples, seen, saved = [], set(), []
            for index in range(INDEX_MEASURED + 1):
                started = time.perf_counter()
                # Each pass repeats the same example idea on purpose. The duplicate gate needs the repeat to
                # name every saved copy in distinct_from, as a host does once the researcher says it is distinct.
                output = await workflow(session, "index-options", discovery["run_id"], saved)
                saved.append(output["profile_id"])
                elapsed = (time.perf_counter() - started) * 1000
                check_index(output)
                if output["run_id"] in seen:
                    fail("index study reused a run id")
                seen.add(output["run_id"])
                if index:
                    samples.append(round(elapsed, 1))
                else:
                    warmup = round(elapsed, 1)
            example = await call(session, "jarvis_get_example", {"topic": "index-options"})
            refused = await session.call_tool("jarvis_frame_brief", {
                "topic": "index-options", "request": example["request"], "operation_id": uuid.uuid4().hex,
            })
            refusal = "".join(getattr(block, "text", "") for block in refused.content)
            if not refused.is_error or "repeats saved research" not in refusal or output["profile_id"] not in refusal:
                fail(f"a repeated idea without distinct_from was not refused with its saved profile: {refusal}")
            saved = await call(session, "jarvis_recall", {"run_id": output["run_id"]})
            if len(saved["findings"]) != 1 or saved["findings"][0]["evidence_status"] != "verified":
                fail("the completed study was not immediately retrievable")
            await check_view_evidence(session, output["run_id"])
            match = await call(session, "jarvis_search_studies", {"query": output["question"]})
            if not match["candidates"]:
                fail("the completed study was not found by question")
            daily = await daily_smoke(session)
    return {
        "server": str(server),
        "tools": len(live),
        "schemas": str(save) if save else None,
        "compared": str(compare) if compare else None,
        "discovery": discovery["output"]["mode"],
        "version": VERSION,
        "ui_resource": VIEW_RESOURCE_URI,
        "skills": len(guides),
        "daily": daily,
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

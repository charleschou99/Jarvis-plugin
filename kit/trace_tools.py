"""Developer-only Langfuse emission and CLI readback.

Importing this module does not import Langfuse or OpenTelemetry. Those load when a trace starts.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid

from . import gate
from .store import clean


def credential_prefix(prefix):
    return prefix if any(os.getenv(f"{prefix}_{field}") for field in ("PUBLIC_KEY", "SECRET_KEY", "BASE_URL")) else "LANGFUSE"


def credentials(prefix, *, fallback=True):
    fields = ("PUBLIC_KEY", "SECRET_KEY", "BASE_URL")
    if fallback:
        prefix = credential_prefix(prefix)
    values = [os.getenv(f"{prefix}_{field}", "").strip() for field in fields]
    if any(values) and not all(values):
        raise ValueError(f"Incomplete {prefix} credentials. Configure PUBLIC_KEY, SECRET_KEY and BASE_URL together.")
    return dict(zip(("public_key", "secret_key", "base_url"), values)) if all(values) else {}


def begin(trace, run_id, payload, parent):
    gate.unavailable("boundary:write_external_trace")
    try:
        prefix = credential_prefix(trace.config["credentials_prefix"])
        keys = credentials(prefix, fallback=False)
        trace.info["resolved_prefix"] = prefix
        if not keys:
            if trace.mode == "on":
                trace.failed()
            return
        from langfuse import Langfuse, propagate_attributes
        from .safe_export import make_exporter
        trace.info.update(trace_id=uuid.uuid4().hex, status="recording")
        trace.client = Langfuse(**keys, environment=trace.info["environment"], timeout=8,
                                span_exporter=make_exporter(trace.failed, **keys))
        trace.stack.enter_context(propagate_attributes(session_id=run_id, trace_name=trace.info["name"],
            environment=trace.info["environment"], tags=trace.info["tags"], version="factories/v1"))
        trace.root = trace.client.start_observation(trace_context={"trace_id": trace.info["trace_id"]},
            name=trace.info["name"], as_type="span", input=clean(payload),
            metadata={"factory": trace.info["factory"], "run_id": run_id, "parent_run": parent or ""})
        trace.info.update(root_id=trace.root.id, url=trace.client.get_trace_url(trace_id=trace.info["trace_id"]))
    except Exception:
        trace.failed()


def open_generation(trace, stage, provider, spec):
    try:
        return trace.root.start_observation(name=stage, as_type="generation", model=provider.model,
            input=spec["input"], metadata={"prompt_hash": spec["prompt_hash"]}, version="factories/v1")
    except Exception:
        trace.failed()
        return None


def close_generation(trace, span, spec):
    try:
        span.update(output=spec.get("output"), usage_details=spec["usage"],
                    level="DEFAULT" if "output" in spec else "ERROR")
        span.end()
    except Exception:
        trace.failed()


def finish_trace(trace, output, checks, status):
    try:
        child = trace.root.start_observation(name="eval.contract", as_type="guardrail", output=clean(checks))
        child.end()
        trace.root.update(output=clean(output), level="DEFAULT" if status == "ok" else "ERROR")
        trace.root.end()
        trace.client.flush()
        if trace.info["status"] != "error":
            trace.info["status"] = "submitted_unverified"
    except Exception:
        trace.failed()


def unpack(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            pass
    return value


def matches(rows, run, checks):
    info = run["telemetry"]
    roots = [r for r in rows if r["name"] == info["name"] and r.get("id") == info.get("root_id")]
    if len(roots) != 1 or any(r.get("sessionId") != run["id"] for r in rows):
        return False
    root = roots[0]
    if (unpack(root.get("input")) != run["input"] or unpack(root.get("output")) != run["output"]
            or (root.get("metadata") or {}).get("factory") != run["factory"]
            or root.get("environment") != info["environment"] or root.get("traceName") != info["name"]
            or not set(info["tags"]) <= set(root.get("tags") or [])):
        return False
    guards = [r for r in rows if r["name"] == "eval.contract" and r.get("parentObservationId") == root["id"]]
    if len(guards) != 1 or unpack(guards[0].get("output")) != checks:
        return False
    gens = [r for r in rows if r.get("type") == "GENERATION"]
    if len(gens) != len(info["generations"]):
        return False
    for spec in info["generations"]:
        observed = [r for r in gens if r["name"] == spec["name"]]
        if len(observed) != 1:
            return False
        row = observed[0]
        if (row.get("parentObservationId") != root["id"] or unpack(row.get("input")) != spec["input"]
                or unpack(row.get("output")) != spec.get("output") or row.get("model") != spec["model"]
                or row.get("usageDetails", {}) != spec["usage"] or not row.get("endTime")
                or (row.get("metadata") or {}).get("prompt_hash") != spec["prompt_hash"]):
            return False
    return True


def readback(run, checks, cache):
    gate.unavailable("cli:verify-trace")
    info = run["telemetry"]
    if not info.get("trace_id") or not info.get("root_id"):
        raise ValueError("This run has no captured root observation.")
    keys = credentials(info.get("resolved_prefix", info["credentials_prefix"]), fallback="resolved_prefix" not in info)
    if not keys:
        raise ValueError("Readback requires the credentials for this factory.")
    npx = shutil.which("npx.cmd" if os.name == "nt" else "npx")
    if not npx:
        raise ValueError("Install Node/npm for Langfuse CLI readback.")
    env = {**os.environ, "LANGFUSE_PUBLIC_KEY": keys["public_key"], "LANGFUSE_SECRET_KEY": keys["secret_key"],
           "LANGFUSE_BASE_URL": keys["base_url"], "LANGFUSE_HOST": keys["base_url"],
           "npm_config_cache": str(Path(cache).resolve())}
    result = subprocess.run([npx, "--yes", "@langfuse/cli", "api", "observations", "list",
        "--trace-id", info["trace_id"], "--fields", "core,basic,io,metadata,model,usage,trace_context",
        "--limit", "100", "--json"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=65)
    if result.returncode:
        raise ValueError("Langfuse CLI readback failed. Check the endpoint and credentials.")
    rows = json.loads(result.stdout)
    while isinstance(rows, dict):
        rows = next((rows[k] for k in ("data", "body", "result") if k in rows), None)
    return isinstance(rows, list) and clean(rows) == rows and matches(rows, run, checks)

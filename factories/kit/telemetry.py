"""One trace per factory invocation. The journal keeps enough evidence for readback."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid
from contextlib import ExitStack

from .model import messages
from .store import clean, digest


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


class Trace:
    def __init__(self, factory, action, config, mode):
        self.config = config
        self.mode = mode
        self.root = None
        self.stack = ExitStack()
        self.info = {"factory": factory, "name": config["trace_name"] + "." + action,
                     "environment": config["environment"], "tags": config["tags"],
                     "credentials_prefix": config["credentials_prefix"], "status": "off", "generations": []}

    def failed(self):
        self.info["status"] = "error"

    def start(self, run_id, payload, parent):
        if self.mode == "off":
            return
        try:
            prefix = credential_prefix(self.config["credentials_prefix"])
            keys = credentials(prefix, fallback=False)
            self.info["resolved_prefix"] = prefix
            if not keys:
                if self.mode == "on":
                    self.failed()
                return
            from langfuse import Langfuse, propagate_attributes
            from .safe_export import make_exporter
            self.info.update(trace_id=uuid.uuid4().hex, status="recording")
            self.client = Langfuse(**keys, environment=self.info["environment"], timeout=8,
                                   span_exporter=make_exporter(self.failed, **keys))
            self.stack.enter_context(propagate_attributes(session_id=run_id, trace_name=self.info["name"],
                environment=self.info["environment"], tags=self.info["tags"], version="factories/v1"))
            self.root = self.client.start_observation(trace_context={"trace_id": self.info["trace_id"]},
                name=self.info["name"], as_type="span", input=clean(payload),
                metadata={"factory": self.info["factory"], "run_id": run_id, "parent_run": parent or ""})
            self.info.update(root_id=self.root.id, url=self.client.get_trace_url(trace_id=self.info["trace_id"]))
        except Exception:
            self.failed()

    def generate(self, provider, stage, prompt, payload, schema):
        request = messages(prompt, payload, schema)
        spec = {"name": stage, "model": provider.model, "prompt_hash": digest(prompt), "input": clean(request)}
        self.info["generations"].append(spec)
        span = None
        if self.root:
            try:
                span = self.root.start_observation(name=stage, as_type="generation", model=provider.model,
                    input=spec["input"], metadata={"prompt_hash": spec["prompt_hash"]}, version="factories/v1")
            except Exception:
                self.failed()
        try:
            value = provider.complete(stage, prompt, payload, schema)
            spec["output"] = clean(value)
            return value
        finally:
            spec["usage"] = getattr(provider, "last_usage", {})
            if span:
                try:
                    span.update(output=spec.get("output"), usage_details=spec["usage"],
                                level="DEFAULT" if "output" in spec else "ERROR")
                    span.end()
                except Exception:
                    self.failed()

    def finish(self, output, checks, status):
        if self.root:
            try:
                child = self.root.start_observation(name="eval.contract", as_type="guardrail", output=clean(checks))
                child.end()
                self.root.update(output=clean(output), level="DEFAULT" if status == "ok" else "ERROR")
                self.root.end()
                self.client.flush()
                if self.info["status"] != "error":
                    self.info["status"] = "submitted_unverified"
            except Exception:
                self.failed()
        self.stack.close()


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

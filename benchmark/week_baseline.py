"""Pinned HSTECH baseline: frozen CLI in a temporary tree, refused work order, daily CLI and provider not run."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from kit.store import digest

from .cli import _materialize

BASELINE = "82bb593c4bb6803c13ca5ec2a20c0c44e4bdeb8f"
_NEEDS = "Analysis method needs implementation."
_METHOD = "HSTECH constituent overnight gap fills"
_REQUIREMENT = "Read synthetic constituent sessions and calculate prior-close fills and matched-control returns."
_QUESTION = (
    "How do synthetic HSTECH constituent overnight gaps fill, "
    "and how do hypothetical net returns compare with matched controls?"
)
_BENCHMARK = {
    "kind": "matched_control",
    "name": "Earlier synthetic same-constituent non-gap return",
    "column": "control_net_return",
}
_REVIEWER = "Synthetic reviewer"


class ProtocolError(ValueError):
    """The archived CLI result is not the missing-method brief."""


def _env(plugin):
    skip = {"DEEPSEEK_MODEL", "OPENAI_BASE_URL"}
    kept = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("JARVIS_")
        and key not in skip
        and not key.endswith(("_API_KEY", "_SECRET_KEY", "_PUBLIC_KEY"))
    }
    return {**kept, "PYTHONPATH": str(plugin), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}


def _run(plugin, state, args):
    command = [sys.executable, str(plugin / "run.py"), "--state", str(state), "--trace", "off", *map(str, args)]
    proc = subprocess.run(
        command,
        cwd=plugin,
        check=False,
        env=_env(plugin),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        timeout=90,
    )
    try:
        payload = json.loads(proc.stdout) if proc.stdout.strip() else None
    except json.JSONDecodeError:
        payload = None
    return proc.returncode, payload, proc.stderr


def _ok(plugin, state, args):
    code, payload, err = _run(plugin, state, args)
    traced = isinstance(payload, dict) and (payload.get("trace") not in (None, "off") or payload.get("trace_url"))
    failed = code != 0 or not isinstance(payload, dict) or payload.get("status") not in (None, "ok")
    if traced or failed:
        lines = (err or "").strip().splitlines()
        raise ProtocolError(lines[-1] if lines else "command failed.")
    return payload


def _request(equity):
    if not isinstance(equity, dict):
        raise ProtocolError("examples/equity-request.json is not a profile request.")
    return {
        **equity,
        "question": _QUESTION,
        "analysis_method": {"name": _METHOD},
        "benchmark": dict(_BENCHMARK),
        "implementation_requirements": [_REQUIREMENT],
        "universe": "Synthetic point-in-time HSTECH constituents",
        "window": "From the prior synthetic close through each follow-up horizon",
        "metric": "synthetic constituent gap fill and matched-control net return",
        "deliverable": "Fill counts and matched-control net returns, or the missing calculation",
        "hypothesis": (
            "Synthetic constituent gaps of at least 0.5 percent are associated with prior-close "
            "fills and with net returns versus earlier same-constituent non-gap controls."
        ),
        "test": (
            "Compare synthetic opening-gap fills and hypothetical net returns with earlier matched "
            "non-gap controls. A missing method is not a result."
        ),
    }


def _same(created, output):
    brief = output.get("brief") if isinstance(output, dict) else None
    if not isinstance(created, dict) or not isinstance(brief, dict):
        return False
    body = {key: value for key, value in created.items() if key != "profile_sha256"}
    linked = output.get("profile_id") == created.get("profile_id") and output.get("profile_sha256") == created.get(
        "profile_sha256"
    )
    return (
        digest(body) == created.get("profile_sha256")
        and digest(brief) == output.get("brief_sha256")
        and linked
        and output.get("readiness") == "review"
        and output.get("execution_readiness") == _NEEDS
        and brief.get("question") == _QUESTION
        and brief.get("analysis_method") == {"name": _METHOD}
    )


def _refused(code, payload, err):
    recorded = payload.get("output") if isinstance(payload, dict) else None
    text = recorded.get("error") if isinstance(recorded, dict) and isinstance(recorded.get("error"), str) else ""
    text = (text or err or "").strip()
    traced = isinstance(payload, dict) and (payload.get("trace") not in (None, "off") or payload.get("trace_url"))
    accepted = code == 0 or (isinstance(payload, dict) and payload.get("status") == "ok")
    if traced or accepted or "needs implementation" not in text.lower():
        raise ProtocolError("the work order was not refused for the missing method.")
    return text


def capture(repo: Path) -> dict:
    """Replay the pinned missing-method case and return its brief event and timings."""
    repo = Path(repo)
    pinned = subprocess.run(
        ["git", "rev-parse", "--verify", BASELINE + "^{commit}"],
        cwd=repo,
        text=True,
        capture_output=True,
        check=False,
    )
    if pinned.returncode != 0 or pinned.stdout.strip() != BASELINE:
        raise ProtocolError("the pinned baseline commit is not available in this repository.")
    with TemporaryDirectory() as temp:
        root, started = Path(temp), time.perf_counter()
        plugin = _materialize(repo, BASELINE, root / "plugin")
        materialize = time.perf_counter() - started
        equity = json.loads((plugin / "examples" / "equity-request.json").read_text(encoding="utf-8"))
        request, state = root / "request.json", root / "state"
        request.write_text(json.dumps(_request(equity), indent=2) + "\n", encoding="utf-8")
        started = time.perf_counter()
        created = _ok(
            plugin,
            state,
            ["--topic", "equity-events", "create-profile", request, "--operation-id", "hstech-gaps-create"],
        )
        create_profile = time.perf_counter() - started
        started = time.perf_counter()
        framed = _ok(
            plugin,
            state,
            [
                "--profile",
                created["profile_id"],
                "--revision",
                "1",
                "framing",
                "--operation-id",
                "hstech-gaps-frame",
            ],
        )
        framing, output = time.perf_counter() - started, framed["output"]
        if not _same(created, output):
            raise ProtocolError("framing output does not match the missing-method brief.")
        started = time.perf_counter()
        approved = _ok(
            plugin, state, ["approve", framed["run_id"], "--hash", output["brief_sha256"], "--reviewer", _REVIEWER]
        )
        reviewer = (approved.get("output") or {}).get("reviewer")
        if reviewer != _REVIEWER:
            raise ProtocolError("the synthetic reviewer was not recorded.")
        code, payload, err = _run(plugin, state, ["order", "--approval", approved["run_id"]])
        return {
            "revision": BASELINE,
            "event": {"kind": "brief", "project": "gaps", "draft_id": framed["run_id"], "output": output},
            "stage_seconds": {
                "materialize": materialize,
                "create_profile": create_profile,
                "framing": framing,
                "refusal": time.perf_counter() - started,
            },
            "observations": {
                "readiness": output["readiness"],
                "execution_readiness": output["execution_readiness"],
                "work_order": "refused",
                "work_order_error": _refused(code, payload, err),
                "synthetic_reviewer": reviewer,
                "daily_cli": "not_run",
                "provider": "not_run",
            },
        }

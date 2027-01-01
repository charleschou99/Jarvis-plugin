"""Drive the research view inside a local MCP Apps host.

This is a local harness, not Cursor, Claude Desktop, or ChatGPT.
Run from the repository root:

  uv run --no-project --python python --with playwright==1.66.0 python -B tests/check_view_host.py --report PATH
"""
import argparse
import copy
import csv
import hashlib
import json
import os
import queue
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

ROOT = Path(__file__).resolve().parents[1]
HOST_PATH = ROOT / "tests" / "mcp_apps_host" / "host.html"
DEFAULT_HTML = ROOT / "ui_assets" / "research_view.html"
VIEW_URI = "ui://jarvis/research-view.html"
WIDTHS = (375, 1280)
REVIEWER = "SYNTHETIC FIXTURE DECISION"
REVISIT = "Revisit only with new authorized evidence or a changed research design."
VIEW_CSP = "; ".join([
    "default-src 'none'",
    "script-src 'unsafe-inline'",
    "style-src 'unsafe-inline'",
    "img-src data:",
    "font-src 'none'",
    "connect-src 'none'",
    "media-src 'none'",
    "frame-src 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'none'",
    "worker-src 'none'",
])
BADGE_TEXT = {
    "synthetic": "SYNTHETIC",
    "training": "TRAINING",
    "holdout": "HOLDOUT",
    "confirmation": "CONFIRMATION",
    "real": "AUTHORIZED REAL",
}
PROBES = (
    '<img src=x onerror="window.__JARVIS_PROBE__=1">',
    '"><script>window.__JARVIS_PROBE__=1</script>',
    "javascript:window.__JARVIS_PROBE__=1",
    "' onfocus='window.__JARVIS_PROBE__=1' autofocus='",
    '<svg/onload="window.__JARVIS_PROBE__=1">',
    "\u202e<img src=x onerror=\"window.__JARVIS_PROBE__=1\">\U0001f600",
    "A" * 180,
)
LIMITS = [
    "This harness is a local loopback host, not Cursor, Claude Desktop, or ChatGPT.",
    "It embeds one sandboxed iframe (allow-scripts, no allow-same-origin). It does not model the spec's double-iframe sandbox proxy or ui/notifications/sandbox-proxy-ready.",
    "postMessage uses targetOrigin '*', matching the spec example. The sandboxed view has an opaque origin and does not learn a stable host origin before ui/initialize.",
    "The resource CSP has empty connectDomains and resourceDomains. The spec snippet adds connect-src 'self' when a csp object exists; the omitted-csp default is connect-src 'none'. This harness uses connect-src 'none' and script-src/style-src 'unsafe-inline' without 'self'.",
    "Partial tool-input streaming, display-mode changes, ui/message, ui/open-link, and host downloads are not modeled. tools/call answers are canned unless the optional stdio read is noted.",
    "Protocol names and shapes were checked against the public ext-apps specification 2026-01-26 (specification/2026-01-26/apps.mdx and src/spec.types.ts).",
]
MEASURE_JS = """
() => {
  const vw = document.documentElement.clientWidth;
  const offenders = [];
  const clipped = [];
  function hidden(el) {
    let node = el;
    while (node && node.nodeType === 1) {
      if (node.hidden) return true;
      const style = getComputedStyle(node);
      if (style.display === "none" || style.visibility === "hidden") return true;
      node = node.parentElement;
    }
    return false;
  }
  for (const el of document.body.querySelectorAll("*")) {
    if (hidden(el)) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width < 1 || rect.height < 1) continue;
    if (rect.right > vw + 2 || rect.left < -2) {
      offenders.push({
        tag: el.tagName,
        text: (el.textContent || "").trim().slice(0, 48)
      });
      if (offenders.length >= 6) break;
    }
  }
  return {
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: vw,
    overflow: document.documentElement.scrollWidth > vw + 2,
    offenders: offenders,
    clipped: clipped
  };
}
"""
PROBE_JS = """
(marker) => {
  const bad = [];
  const urlAttrs = new Set(["href", "src", "action", "formaction", "poster"]);
  for (const el of document.querySelectorAll("*")) {
    const tag = el.tagName;
    if (tag === "IMG" || tag === "OBJECT" || tag === "EMBED" || tag === "IFRAME" || tag === "BASE") bad.push(tag.toLowerCase());
    if (tag === "SCRIPT" && el.src) bad.push("external-script");
    for (const attr of [...el.attributes]) {
      const name = attr.name.toLowerCase();
      if (name.startsWith("on")) bad.push(name);
      if (urlAttrs.has(name) && /javascript:/i.test(attr.value) && !attr.value.startsWith("data:")) bad.push(name);
    }
  }
  const app = document.getElementById("app");
  const html = app ? app.innerHTML : "";
  const text = app ? app.textContent : "";
  return {
    probe: window.__JARVIS_PROBE__ || null,
    bad: bad.slice(0, 8),
    scripts: document.scripts.length,
    marker: !marker || text.indexOf(marker) >= 0,
    raw: /<(?:img|script|iframe|object|embed|link|meta|base|form|video|audio)\\b/i.test(html),
    escaped: html.indexOf("&lt;") >= 0,
    h1: (document.querySelector("h1") || {}).textContent || "",
    state: document.documentElement.dataset.viewState || "",
    parentIsSelf: window.parent === window,
    builder: app.dataset.builder,
    tabs: [...app.querySelectorAll('[role="tab"]')].map(tab => tab.dataset.view),
    hiddenCharts: app.querySelectorAll('[role="tabpanel"][hidden] .chart').length,
    warnings: Array.from(document.querySelectorAll("[data-openui-warning]")).map(el => el.textContent).join(" | "),
    openuiWarn: Array.from(document.querySelectorAll("[data-openui-warning], p.warn")).map(el => el.textContent).filter(text => /OpenUI/i.test(text)).join(" | "),
    badges: Array.from(document.querySelectorAll(".badge")).map(el => el.textContent.trim())
  };
}
"""


def fail_line(detail):
    return str(detail).replace("\n", " ")[:500]


class Recorder:
    def __init__(self):
        self.rows = []

    def add(self, name, ok, detail="", **meta):
        row = {"name": name, "ok": bool(ok)}
        if detail:
            row["detail"] = fail_line(detail)
        row.update(meta)
        self.rows.append(row)
        return bool(ok)

    @property
    def failed(self):
        return [row for row in self.rows if not row["ok"]]


def static_audit(html):
    rows = []

    def add(name, ok, detail=""):
        row = {"name": name, "ok": bool(ok)}
        if detail:
            row["detail"] = fail_line(detail)
        rows.append(row)

    add("has_ui_initialize", "ui/initialize" in html)
    add("has_parseOpenUI", "function parseOpenUI" in html)
    add("has_standalone_hook", "__JARVIS_VIEW__" in html and "jarvis:render" in html)
    add("has_tool_result_and_size", "ui/notifications/tool-result" in html and "ui/notifications/size-changed" in html)
    add("no_external_url", "https://" not in html and "http://" not in html)
    add("no_eval", "eval(" not in html and "new Function" not in html)
    add("no_document_write", "document.write" not in html and "insertAdjacentHTML" not in html)
    add("no_raw_html_sink", "cell.html" not in html, "table() still copies cell.html into innerHTML" if "cell.html" in html else "")
    add("parent_source_check", "event.source !== window.parent" in html)
    add("handles_is_error", "isError" in html)
    add("handles_tool_cancelled", "ui/notifications/tool-cancelled" in html)
    add("answers_ping", 'message.method === "ping"' in html)
    add("answers_teardown", "ui/resource-teardown" in html)
    add("standalone_render_gate", "event.source === window" in html and "!embedded" in html)
    add("single_innerHTML", html.count("innerHTML") == 1, f"innerHTML count {html.count('innerHTML')}")
    add("inline_only_script", "<script src=" not in html.lower())
    return rows


def request_body():
    payload = json.loads((ROOT / "examples" / "index-request.json").read_text(encoding="utf-8"))
    payload["round_trip_cost"] = "0.30"
    payload["event_definition"] = "Synthetic one-month ATM index-option events"
    return payload


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_csv(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return path


def manifest_entry(path, source):
    return {
        "kind": "observations",
        "path": Path(path).name,
        "source": source,
        "version": "1",
        "sha256": sha256(path),
        "evidence": "synthetic",
    }


def write_manifest(directory, entries):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "datasets.json"
    manifest.write_text(json.dumps(entries), encoding="utf-8")
    os.environ["JARVIS_DATASETS_FILE"] = str(manifest.resolve())
    return manifest


def operate(engine, state, action, **kwargs):
    result = engine.operate(state, action, **kwargs)
    if result.get("status") == "failed":
        raise RuntimeError(f"{action} failed: {result.get('output')}")
    return result


def approve(engine, approval, profiles, state, operation, request):
    profile = profiles.create_profile(state, "index-options", request, operation)
    draft = operate(
        engine, state, "framing", profile=profile["profile_id"], revision=profile["revision"],
        operation_id="frame-" + operation, request=request,
    )
    checked = approval.review_request(draft["run_id"], draft["output"])
    approved = operate(
        engine, state, "approve", parent=draft["run_id"], hash=checked["brief_sha256"], reviewer=REVIEWER,
    )
    order = operate(engine, state, "order", parent=approved["run_id"])
    return profile, order


def packet_manifest(directory):
    entries = {}
    for version in (1, 2):
        packet = json.loads(
            (ROOT / "tests" / "fixtures" / f"index-options-panel-v{version}.json").read_text(encoding="utf-8")
        )
        path = write_csv(directory / f"panel-v{version}.csv", packet["rows"])
        entries[f"packet-v{version}"] = manifest_entry(path, f"Authorized synthetic benchmark packet v{version}")
    return write_manifest(directory, entries)


def zero_manifest(directory):
    rows = [
        {"date": "2024-04-01", "event_id": "z0", "cohort": "flat", "iv_before": "18", "iv_after": "18", "control_iv_change": "0"},
        {"date": "2024-04-02", "event_id": "z00", "cohort": "flat", "iv_before": "20.00", "iv_after": "20.10", "control_iv_change": "0.10"},
        {"date": "2024-04-08", "event_id": "zh", "cohort": "flat", "iv_before": "19", "iv_after": "19.40", "control_iv_change": "0.10"},
    ]
    path = write_csv(directory / "panel-zero.csv", rows)
    return write_manifest(directory, {"packet-zero": manifest_entry(path, "Authorized synthetic exact-zero panel")})


def holdout_manifest(directory):
    dates = ["2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
    controls = ["0.2", "0.3", "0.3", "0.1", "0.4", "0.2"]
    rows = [
        {
            "date": date, "event_id": f"h{index}", "cohort": "c" + str(index % 2),
            "iv_before": "20", "iv_after": "20.80", "control_iv_change": control,
            "instrument": f"SYN-{index}", "event_type": "addition", "available_at": date + "T13:30:00Z",
        }
        for index, (date, control) in enumerate(zip(dates, controls))
    ]
    path = write_csv(directory / "panel.csv", rows)
    return write_manifest(directory, {"panel-train-hold": manifest_entry(path, "Authorized synthetic training and holdout panel")})


def freeze_json(payload):
    return json.loads(json.dumps(payload))


def case_from(name, payload, **extra):
    payload = freeze_json(payload)
    runs = payload.get("runs") or []
    first = runs[0] if runs else {}
    spec = payload.get("view_spec") or {}
    texts = []
    if isinstance(spec.get("question"), str) and spec["question"].strip():
        texts.append(spec["question"])
    card = spec.get("idea_card") or {}
    if isinstance(card.get("headline"), str):
        texts.append(card["headline"])
    fallback = payload.get("text_fallback") or ""
    for token in re.findall(r"-?\d+\.\d+", fallback):
        if token not in texts:
            texts.append(token)
    texts = texts[:16]
    forbid = list(extra.pop("forbid", []))
    return {
        "id": name,
        "payload": payload,
        "question": spec.get("question") or "",
        "badges": list(payload.get("provenance_badges") or []),
        "texts": texts,
        "forbid": forbid,
        "run_id": first.get("run_id") or "",
        "evidence_sha256": first.get("evidence_sha256") or "",
        "warnings": [item for item in (payload.get("warnings") or []) if isinstance(item, str)],
        "openui_warning": False,
        **extra,
    }


def seed_payloads(work):
    sys.path.insert(0, str(ROOT))
    os.environ["JARVIS_STATE_DIR"] = str(work.resolve())
    previous = os.environ.get("JARVIS_DATASETS_FILE")
    os.environ.pop("JARVIS_DATASETS_FILE", None)
    from daily.memory import remember
    from kit import approval, datasets, engine, interpretations, outcomes, profiles, readiness
    from kit.store import Journal
    from kit import views

    request = request_body()
    cases = []
    try:
        state = work / "comparison"
        packet_manifest(state / "packets")
        profile, order = approve(engine, approval, profiles, state, "packet-idea", request)
        reports = []
        for dataset_id in ("packet-v1", "packet-v2"):
            operate(engine, state, "split-dataset", dataset_id=dataset_id, training_through="2024-03-04")
            reports.append(operate(
                engine, state, "study", parent=order["run_id"], dataset_id=dataset_id, partition="training",
            ))
        revised = outcomes.findings(state, run_id=reports[1]["run_id"])[0]
        interpretations.record(
            state, operation_id="park-unsupported", run_id=revised["run_id"],
            evidence_sha256=revised["evidence_sha256"], conclusion="unsupported",
            rationale="The revised training mean is below the round-trip cost after event e1's control changed.",
            revisit=REVISIT,
        )
        remember(
            state, operation_id="pause-packet", kind="priority", key="priority", value="paused",
            profile_id=profile["profile_id"],
        )
        os.environ.pop("JARVIS_DATASETS_FILE", None)
        comparison = views.build_view(state, profile_id=profile["profile_id"])
        cases.append(case_from("comparison", comparison))
        missing = views.build_view(
            state, profile_id=profile["profile_id"], run_ids=[reports[0]["run_id"], "not-a-run"],
        )
        cases.append(case_from("missing-run", missing))

        os.environ.pop("JARVIS_DATASETS_FILE", None)
        hold_state = work / "holdout"
        holdout_manifest(hold_state / "panels")
        plan = {"study_type": "event", "claim": "estimate", "expected_effect": "0.5", "effect_basis": "A guess for this check.", "variability": "0.2",
                "variability_basis": "A guess for this check.", "expected_observations": 3, "earlier_looks": [],
                "attempts_elsewhere": {"count": 0, "note": "Nothing else was tried."}, "search": None}
        profile, order = approve(engine, approval, profiles, hold_state, "holdout-idea", {**request, "evidence_plan": plan})
        operate(engine, hold_state, "split-dataset", dataset_id="panel-train-hold", training_through="2025-01-03")
        trained = operate(
            engine, hold_state, "study", parent=order["run_id"], dataset_id="panel-train-hold", partition="training",
        )
        readiness.attach_log(hold_state, trained["run_id"], nothing_to_add=True, person=REVIEWER)
        found = readiness.check(hold_state, trained["run_id"])
        operate(engine, hold_state, "freeze-training", run=trained["run_id"], readiness_sha256=found["readiness_sha256"], person=REVIEWER,
                accepted_warnings=readiness.warning_codes(found["warnings"]))
        operate(
            engine, hold_state, "study", parent=order["run_id"], dataset_id="panel-train-hold", partition="holdout",
        )
        os.environ.pop("JARVIS_DATASETS_FILE", None)
        cases.append(case_from("training-holdout", views.build_view(hold_state, profile_id=profile["profile_id"])))

        bare = work / "untested"
        profile = profiles.create_profile(bare, "index-options", request, "untested-idea")
        cases.append(case_from("untested", views.build_view(bare, profile_id=profile["profile_id"])))

        os.environ.pop("JARVIS_DATASETS_FILE", None)
        tamper = work / "tamper"
        profile, order = approve(engine, approval, profiles, tamper, "tamper-idea", request)
        operate(engine, tamper, "split-dataset", dataset_id="synthetic-index-events", training_through=datasets.DEMO_CUTOFF)
        report = operate(
            engine, tamper, "study", parent=order["run_id"], dataset_id="synthetic-index-events", partition="training",
        )
        hidden_mean = report["output"]["mean_excess_change"]
        journal = Journal(tamper)
        try:
            journal.db.execute("DELETE FROM events WHERE run_id=? AND kind='eval'", (report["run_id"],))
            journal.db.commit()
        finally:
            journal.db.close()
        cases.append(case_from(
            "not-plotted", views.build_view(tamper, profile_id=profile["profile_id"]), forbid=[hidden_mean],
        ))

        os.environ.pop("JARVIS_DATASETS_FILE", None)
        edges = work / "edges"
        zero_manifest(edges / "panels")
        profile, order = approve(engine, approval, profiles, edges, "edge-idea", request)
        for dataset_id in ("synthetic-index-events", "synthetic-ledger", "synthetic-marks"):
            operate(engine, edges, "split-dataset", dataset_id=dataset_id, training_through=datasets.DEMO_CUTOFF)
        operate(
            engine, edges, "study", parent=order["run_id"], dataset_id="synthetic-index-events",
            ledger_dataset_id="synthetic-ledger", marks_dataset_id="synthetic-marks", partition="training",
        )
        operate(engine, edges, "split-dataset", dataset_id="packet-zero", training_through="2024-04-02")
        operate(engine, edges, "study", parent=order["run_id"], dataset_id="packet-zero", partition="training")
        os.environ.pop("JARVIS_DATASETS_FILE", None)
        cases.append(case_from("negative-zero", views.build_view(edges, profile_id=profile["profile_id"])))

        # Exercise the generic panel in the same sandboxed host as finance views.
        from tests.test_held_windows import METHOD as method, evaluate as evaluate_held, sample
        rows = sample()
        result = evaluate_held(rows)
        finding = {"run_id": "generic-training", "profile_id": "generic-profile", "partition": "training",
                   "dataset_id": "synthetic-held", "evidence_status": "verified", "result": result}
        source = {"rows": rows, "method": method, "marks": None, "ledger": None, "stored_result": result}
        generic = views._generic_projection(finding, source)
        model = views._unplotted(finding)
        model.update(plot=True, generic=generic, audit_input=source)
        model["summary"] = views._summary(finding, mean=None, n=generic["n"], unit=None, cost=None, clears=None, plotted=True)
        generic_payload = views._assemble([model], view="auto", profile=None, status=None, priority=None,
                                          warnings=[], stored_rows=True)
        cases.append(case_from("generic-metrics", generic_payload))

        # An A/B study saved before Jarvis became finance-only still renders with its conversion chart.
        from tests.fixtures import history
        saved = history.restore(work / "history")["study"]
        cases.append(case_from("historical-ab", views.build_view(work / "history", run_ids=[saved["training"]])))

        record = {
            "run_id": "custom-edge",
            "evidence_status": "verified",
            "evidence_sha256": "e" * 64,
            "dataset_id": "edge",
            "partition": "training",
            "provenance": "synthetic",
            "unit": "IV points",
            "round_trip_cost": "0.30",
            "revision": 1,
            "rows": [
                {"event_id": "neg", "date": "2024-01-02", "cohort": "publication", "before": "20", "after": "19", "control_change": "0.20"},
                {"event_id": "z0", "date": "2024-01-03", "cohort": "publication", "before": "18", "after": "18", "control_change": "0"},
                {"event_id": "z00", "date": "2024-01-04", "cohort": "publication", "before": "20.00", "after": "20.10", "control_change": "0.10"},
                {"event_id": "miss", "date": "2024-01-05", "cohort": "publication", "before": None, "after": "21", "control_change": "0.10"},
            ],
        }
        custom = views.build_custom_spec([record], horizons=[{
            "cohort": "t+5", "events": 0, "mean_excess_change": None, "status": "zero_eligible_events",
        }])
        cases.append(case_from("missing-values", custom))

        audit_payload = freeze_json(comparison)
        audit_payload["openui_lang"] = audit_payload["openui_lang"] + '\nMysteryWidget(events=424242, ratio="9.999")\n'
        audit = case_from("openui-audit", audit_payload)
        audit["openui_warning"] = True
        audit["warning_tokens"] = ["424242", "9.999", "MysteryWidget"]
        cases.append(audit)

        # Change only the OpenUI tree. Its order must win over available_views.
        reordered = freeze_json(comparison)
        first, second, *rest = reordered["available_views"]
        a, b = "HistoricalComparison(historical_comparison)", "CohortBreakdown(cohort_breakdown)"
        reordered["openui_lang"] = reordered["openui_lang"].replace(f"{a}, {b}", f"{b}, {a}")
        cases.append(case_from("openui-order", reordered, tab_order=[second, first, *rest]))

        # Both values exist in the record. Comparing a bag of numbers misses this swap.
        changed = freeze_json(comparison)
        changed["openui_lang"] = changed["openui_lang"].replace('"original_mean":"0.45"', '"original_mean":"0.15"')
        cases.append(case_from("openui-mismatch", changed, openui_warning=True, warning_tokens=["differs"]))
        legacy = freeze_json(comparison)
        legacy.pop("openui_lang")
        cases.append(case_from("no-layout", legacy, openui_warning=True, warning_tokens=["No layout"]))
    finally:
        if previous is None:
            os.environ.pop("JARVIS_DATASETS_FILE", None)
        else:
            os.environ["JARVIS_DATASETS_FILE"] = previous
    return cases


def map_strings(value, fn, path="$"):
    if isinstance(value, str):
        return fn(value, path)
    if isinstance(value, list):
        return [map_strings(item, fn, f"{path}[{index}]") for index, item in enumerate(value)]
    if isinstance(value, dict):
        return {key: map_strings(item, fn, f"{path}.{key}") for key, item in value.items()}
    return value


def set_in(payload, path, value):
    cursor = payload
    for key in path[:-1]:
        if isinstance(cursor, list):
            if not isinstance(key, int) or key >= len(cursor):
                return
            cursor = cursor[key]
        elif isinstance(cursor, dict) and key in cursor:
            cursor = cursor[key]
        else:
            return
    last = path[-1]
    if isinstance(cursor, list) and isinstance(last, int) and last < len(cursor):
        cursor[last] = value
    elif isinstance(cursor, dict) and last in cursor:
        cursor[last] = value


def build_fuzz(bases, count):
    chart = bases["comparison"]["payload"]
    card = bases["untested"]["payload"]
    rng = random.Random(20260126)
    cases = []
    for index in range(count):
        probe = PROBES[rng.randrange(len(PROBES))]
        marker = f"FZ{index:04d}"
        text = marker + ":" + probe
        if index >= count - 20:
            mode = "sink"
            base = chart
        elif index % 3 == 0:
            mode = "charts"
            base = chart
        else:
            mode = "all"
            base = chart if index % 2 == 0 else card

        def replace(value, path, mode=mode, text=text):
            if mode != "all" and (path.endswith(".selected_view") or ".available_views[" in path):
                return value
            return text

        payload = map_strings(copy.deepcopy(base), replace)
        if mode == "sink":
            sink = {"html": text}
            for path in (
                ("runs", 0, "dataset_id"),
                ("view_spec", "runs", 0, "dataset_id"),
                ("view_spec", "historical_comparison", "original", "dataset_id"),
                ("view_spec", "historical_comparison", "revised", "mean_excess_change"),
                ("view_spec", "event_study", "runs", 0, "events", 0, "event_id"),
                ("view_spec", "cohort_breakdown", "runs", 0, "cohorts", 0, "cohort"),
                ("view_spec", "pnl_drawdown", "runs", 0, "phases", 0, "phase"),
            ):
                set_in(payload, path, sink)
        cases.append({
            "id": f"fuzz-{index:04d}",
            "payload": payload,
            "marker": marker,
            "probe": probe,
            "mode": mode,
        })
    return cases


class HostServer(ThreadingHTTPServer):
    def __init__(self, host_bytes, view_bytes):
        self.host_bytes = host_bytes
        self.view_bytes = view_bytes
        self.requests = []
        super().__init__(("127.0.0.1", 0), HostHandler)


class HostHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        path = urlparse(self.path).path
        self.server.requests.append(path)
        if path in ("/", "/host"):
            body, csp = self.server.host_bytes, ""
        elif path == "/view":
            body, csp = self.server.view_bytes, VIEW_CSP
        else:
            message = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(message)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(message)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


SETTLED_JS = """
() => {
  const state = document.documentElement.dataset.viewState || "";
  if (state === "ready" || state === "error") return true;
  const h1 = document.querySelector("h1");
  const text = h1 ? h1.textContent : "";
  return text.length > 0 && text !== "Research evidence";
}
"""


def wait_for(target, expression, timeout=8000, arg=None):
    try:
        if arg is None:
            target.wait_for_function(expression, timeout=timeout)
        else:
            target.wait_for_function(expression, arg=arg, timeout=timeout)
        return True
    except Exception:
        return False


def check_applied_size(page, frame, recorder, meta, timeout=8000):
    # Tab and chart changes post the new size asynchronously. Read the host's
    # report and iframe height in one task so a resize can't split the sample.
    deadline = time.monotonic() + timeout / 1000
    app = frame.locator("#app")
    while True:
        content_height = app.evaluate("el => el.offsetHeight")
        height, reported = page.evaluate("""() => {
          const host = window.__mcpHost;
          const last = host.fromView().findLast(m => m?.method === "ui/notifications/size-changed");
          return [host.height(), last?.params?.height ?? null];
        }""")
        applied = reported is not None and abs(height - reported) <= 4 and height > 80
        fits = abs(height - content_height) <= 4
        if (applied and fits) or time.monotonic() >= deadline:
            break
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
    recorder.add("size_changed_applied", applied, f"height={height} reported={reported}", **meta)
    recorder.add("fits_active_panel", fits, f"frame={height} content={content_height}", **meta)


def handshake_ok(sequence, final):
    trimmed = list(sequence)
    for index, item in enumerate(sequence):
        if item == "view->host:ui/initialize":
            trimmed = sequence[index:]
            break
    want = [
        "view->host:ui/initialize",
        "host->view:response",
        "view->host:ui/notifications/initialized",
        "host->view:ui/notifications/tool-input",
    ]
    if final:
        want.append("host->view:" + final)
    return trimmed[:len(want)] == want, trimmed[:8], want


def view_frame(page):
    deadline = time.time() + 8
    while time.time() < deadline:
        for frame in page.frames:
            if "/view" in (frame.url or ""):
                return frame
        page.wait_for_timeout(40)
    raise RuntimeError("view frame was not created")


def launch_browser(playwright, channel):
    if channel:
        return playwright.chromium.launch(channel=channel, headless=True), channel
    try:
        return playwright.chromium.launch(headless=True), "chromium"
    except Exception as first:
        try:
            return playwright.chromium.launch(channel="chrome", headless=True), "chrome"
        except Exception as second:
            raise RuntimeError(f"Playwright Chromium failed ({first}); installed Chrome failed ({second})") from second


def scenario(base, case, width, mode="result", tools="ok"):
    payload = case["payload"]
    nonce = time.time_ns()
    return {
        "viewUrl": f"{base}/view?case={case['id']}&w={width}&n={nonce}",
        "mode": mode,
        "toolsMode": tools,
        "theme": "dark" if width < 700 else "light",
        "payload": payload,
        "fallback": payload.get("text_fallback") or "",
        "toolArguments": {"view": payload.get("selected_view") or "auto"},
        "reason": "user action",
        "errorText": "synthetic tool failure",
        "runRecord": {
            "marker": "RUN_RECORD_OK",
            "run_id": case.get("run_id") or "",
            "evidence_sha256": case.get("evidence_sha256") or "",
        },
    }


def shoot(page, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    page.evaluate("window.scrollTo(0, 0)")
    page.locator("#view").screenshot(path=str(path))


def console_slice(console, start):
    lines = []
    for kind, text in console[start:]:
        if kind in {"error", "warning", "pageerror"} or "Content Security Policy" in text or "Refused to" in text:
            lines.append(f"{kind}: {text}")
    return lines


def assert_csp(recorder, name, csp, meta):
    needed = ["default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'", "connect-src 'none'", "object-src 'none'", "frame-src 'none'"]
    missing = [item for item in needed if item not in csp]
    external = "http://" in csp or "https://" in csp
    recorder.add(name, not missing and not external and bool(csp), f"csp={csp!r} missing={missing}", **meta)


def check_probe(recorder, page, frame, case, meta):
    host_flag = page.evaluate("() => window.__JARVIS_PROBE__ || null")
    attacker_value = None
    for item in page.frames:
        if item == frame or "/view" in (item.url or ""):
            continue
        try:
            value = item.evaluate("() => window.__JARVIS_PROBE__ || null")
        except Exception:
            continue
        if value:
            attacker_value = value
    info = frame.evaluate(PROBE_JS, case["marker"])
    recorder.add("probe_unset", not host_flag and not info["probe"] and not attacker_value, f"host={host_flag} view={info['probe']} attacker={attacker_value}", **meta)
    recorder.add("no_injected_element", not info["bad"] and info["scripts"] <= 1, str(info["bad"]), **meta)
    escaped = info["marker"] and not info["raw"] and not info["bad"]
    if "<" in case["probe"]:
        escaped = escaped and info["escaped"]
    recorder.add("probe_escaped", escaped, f"marker={info['marker']} raw={info['raw']} escaped={info['escaped']} bad={info['bad']}", **meta)
    return info


def run_keyboard(recorder, frame, meta):
    selected = frame.locator('[role="tab"][aria-selected="true"]')
    count = frame.locator('[role="tab"]').count()
    if count < 1:
        recorder.add("keyboard_tabs", False, "no tabs", **meta)
        return
    selected.focus()
    probes = [("ArrowRight", 1), ("ArrowLeft", 0), ("End", count - 1), ("Home", 0)]
    # Start from the selected tab. Movement is relative to focus, so press in order
    # only after focusing the current selected tab each time via the key result.
    current = 0
    ids = frame.eval_on_selector_all('[role="tab"]', "els => els.map(el => el.getAttribute('data-view'))")
    selected_view = frame.locator('[role="tab"][aria-selected="true"]').get_attribute("data-view")
    if selected_view in ids:
        current = ids.index(selected_view)
    notes = []
    outline_ok = False
    panels_ok = True
    for key, delta in (("ArrowRight", 1), ("ArrowLeft", -1), ("End", None), ("Home", None)):
        frame.locator('[role="tab"][aria-selected="true"]').press(key)
        if key == "End":
            current = count - 1
        elif key == "Home":
            current = 0
        else:
            current = (current + delta) % count
        state = frame.evaluate("""() => {
          const el = document.activeElement;
          const style = getComputedStyle(el);
          const panel = document.getElementById(el.getAttribute("aria-controls"));
          return {
            view: el.getAttribute("data-view"),
            selected: el.getAttribute("aria-selected"),
            tabindex: el.tabIndex,
            outlineStyle: style.outlineStyle,
            outlineWidth: parseFloat(style.outlineWidth) || 0,
            panelHidden: panel ? panel.hidden : true
          };
        }""")
        moved = state["view"] == ids[current] and state["selected"] == "true" and state["tabindex"] == 0 and not state["panelHidden"]
        if not moved:
            panels_ok = False
            notes.append(f"{key} -> {state}")
        if key == "ArrowRight" and state["outlineStyle"] == "solid" and state["outlineWidth"] >= 2:
            outline_ok = True
    others = frame.eval_on_selector_all(
        '[role="tab"]',
        """els => els.filter(el => el.getAttribute('aria-selected') !== 'true').every(el => el.tabIndex === -1)""",
    )
    recorder.add("keyboard_roving", panels_ok and others, "; ".join(notes), **meta)
    recorder.add("focus_visible", outline_ok, "ArrowRight did not show a solid focus outline", **meta)


def run_chart_interaction(page, frame, recorder, case, meta):
    if case["id"] not in {"comparison", "negative-zero", "missing-values"}:
        return
    initial = frame.get_by_role("tab", selected=True).get_attribute("data-view")
    before = page.evaluate("() => window.__mcpHost.calls().length")
    for view in ("historical_comparison", "cohort_breakdown", "event_study", "sensitivity", "pnl_drawdown"):
        tab = frame.locator(f'[role="tab"][data-view="{view}"]')
        if not tab.count():
            continue
        tab.click()
        chart = frame.locator(f'#panel-{view} .chart').filter(has=frame.locator(".chart-point")).first
        points = chart.locator(".chart-point")
        detail = chart.locator("[data-chart-detail]")
        first, last = points.first, points.last
        last.locator(".chart-hit").click()
        pointer_ok = (
            last.get_attribute("aria-pressed") == "true"
            and detail.inner_text() == last.get_attribute("data-detail")
            and chart.locator(".chart-point[aria-pressed='true']").count() == 1
        )
        last.press("Home")
        focus_ok = first.evaluate("(el) => document.activeElement === el && el.tabIndex === 0")
        first.press("Space")
        keyboard_ok = (
            focus_ok
            and first.get_attribute("aria-pressed") == "true"
            and detail.inner_text() == first.get_attribute("data-detail")
        )
        if points.count() > 1:
            keyboard_ok = keyboard_ok and last.get_attribute("aria-pressed") == "false"
        if view == "historical_comparison":
            original = case["payload"]["view_spec"][view]["original"]
            keyboard_ok = keyboard_ok and all(
                str(original[key]) in detail.inner_text()
                for key in ("dataset_id", "mean_excess_change", "partition")
            )
        recorder.add(f"{view}_point_click", pointer_ok, detail.inner_text()[:200], **meta)
        recorder.add(f"{view}_point_keyboard", keyboard_ok, detail.inner_text()[:200], **meta)
    recorder.add("chart_inspection_uses_loaded_evidence",
                 before == page.evaluate("() => window.__mcpHost.calls().length"), "", **meta)
    frame.locator(f'[role="tab"][data-view="{initial}"]').click()


def run_evidence_case(page, frame, recorder, case, width, shots, console, responses):
    meta = {"payload": case["id"], "width": width}
    sequence = page.evaluate("() => window.__mcpHost.sequence()")
    ok, head, want = handshake_ok(sequence, "ui/notifications/tool-result")
    recorder.add("handshake", ok, f"got {head} want {want}", **meta)
    start = next((index for index, item in enumerate(sequence) if item == "view->host:ui/initialize"), 0)
    window = sequence[start:]
    initialized_at = next((index for index, item in enumerate(window) if item.endswith("ui/notifications/initialized")), -1)
    size_at = next((index for index, item in enumerate(window) if item.endswith("ui/notifications/size-changed")), -1)
    recorder.add(
        "size_after_initialized",
        initialized_at >= 0 and (size_at < 0 or size_at > initialized_at),
        f"initialized={initialized_at} size={size_at}",
        **meta,
    )
    init = page.evaluate("() => window.__mcpHost.fromView().find(m => m && m.method === 'ui/initialize')")
    params = (init or {}).get("params") or {}
    recorder.add(
        "initialize_shape",
        params.get("protocolVersion") == "2026-01-26" and "appCapabilities" in params and (params.get("appInfo") or {}).get("name"),
        str(params)[:240],
        **meta,
    )
    host = page.evaluate("() => (window.__mcpHost.hostMessages().find(m => m && m.result && m.result.protocolVersion) || {}).result || {}")
    context = host.get("hostContext") or {}
    recorder.add(
        "host_context",
        host.get("protocolVersion") == "2026-01-26" and "hostInfo" in host and "hostCapabilities" in host
        and context.get("theme") in {"light", "dark"} and context.get("displayMode") == "inline"
        and "containerDimensions" in context,
        str({key: host.get(key) for key in ("protocolVersion", "hostInfo")})[:240],
        **meta,
    )
    info = frame.evaluate(PROBE_JS, "")
    recorder.add("question", case["question"] in info["h1"] or (not case["question"] and "Research evidence" in info["h1"]), info["h1"][:180], **meta)
    badge_text = info["badges"]
    expected_badges = [BADGE_TEXT.get(token, "AUTHORIZED REAL") for token in case["badges"]]
    recorder.add("badges", badge_text == expected_badges, f"got {badge_text} want {expected_badges}", **meta)
    body = frame.evaluate("() => document.body.textContent")
    missing = [token for token in case["texts"] if token not in body]
    recorder.add("numbers", not missing, f"missing {missing[:8]}", **meta)
    forbidden = [token for token in case["forbid"] if token and token in body]
    recorder.add("forbidden_values_hidden", not forbidden, f"visible {forbidden}", **meta)
    builder = "structured" if case["openui_warning"] else "openui"
    recorder.add("dashboard_builder", info["builder"] == builder, info["builder"], **meta)
    expected = case.get("tab_order", case["payload"]["available_views"])
    recorder.add("dashboard_tabs", info["tabs"] == [*expected, "text_fallback"], str(info["tabs"]), **meta)
    recorder.add("lazy_charts", info["hiddenCharts"] == 0, str(info["hiddenCharts"]), **meta)
    if builder == "openui":
        # Parse the original program too, without the dashboard's bulk JSON shortcut.
        matches = frame.evaluate("""({openui_lang, view_spec}) => {
          const {root, meta} = OpenUI.parse(openui_lang, library, "ResearchEvidenceView");
          return !meta.incomplete && !meta.errors.length && !meta.unresolved.length && !meta.orphaned.length
            && root.props.children.map(child => {
              const key = PANELS.get(child.typeName)[0];
              return sameData(child.props.data, view_spec[key]) && key;
            });
        }""", case["payload"])
        recorder.add("openui_program", matches == expected, str(matches), **meta)
    warnings = [info["warnings"]] if info["warnings"] else []
    if case.get("openui_warning"):
        blob = info.get("openuiWarn") or " ".join(warnings)
        wanted = case.get("warning_tokens") or []
        recorder.add("openui_warning_visible", all(token in blob for token in wanted) and bool(blob.strip()), blob[:300], **meta)
    else:
        recorder.add("openui_warning_absent", not warnings, " ".join(warnings)[:300], **meta)
    for token in case["warnings"]:
        if "not plotted" in token or "missing" in token:
            recorder.add("warning_visible", token in body or any(part in body for part in token.split() if len(part) > 6), token[:180], **meta)
            break
    embedded = frame.evaluate("() => window.parent === window")
    recorder.add("sandboxed_child", embedded is False, f"parent===window {embedded} url={frame.url}", **meta)
    measure = frame.evaluate(MEASURE_JS)
    recorder.add("no_horizontal_overflow", not measure["overflow"] and not measure["offenders"], str(measure)[:400], **meta)
    if case["id"] == "generic-metrics":
        recorder.add("generic_partition", "Training partition" in body, "training label", **meta)
        recorder.add("generic_metrics", all(token in body for token in ("Mean return, odd-day windows", "index points")),
                     "labelled metric and unit", **meta)
    if case["id"] == "historical-ab":
        recorder.add("generic_rate_chart", frame.locator('[data-chart="conversion"]').count() == 1, "conversion rate chart", **meta)
        recorder.add("generic_partition", "Training partition" in body, "training label", **meta)
        recorder.add("generic_metrics", all(token in body for token in ("3.2258", "8", "9", "31")), "rates and denominators", **meta)
    run_keyboard(recorder, frame, meta)
    run_chart_interaction(page, frame, recorder, case, meta)
    csp = ""
    for url, _status, header in reversed(responses):
        if "/view" in url:
            csp = header
            break
    assert_csp(recorder, "resource_csp", csp, meta)
    errors = [line for line in console_slice(console, 0) if line.startswith("error:") or "Content Security Policy" in line or line.startswith("pageerror:")]
    # Console is cumulative; caller passes a fresh slice start via the list already sliced.
    recorder.add("no_console_error", not errors, "; ".join(errors[:4]), **meta)
    check_applied_size(page, frame, recorder, meta)
    shot = shots / f"{case['id']}-{width}.png"
    try:
        shoot(page, shot)
        recorder.add("screenshot", shot.is_file(), str(shot), **meta)
    except Exception as exc:
        recorder.add("screenshot", False, str(exc), **meta)
    if case.get("run_id"):
        before = page.evaluate("() => window.__mcpHost.calls().length")
        # After resizing the sandbox, let the parent scroll before sending a real pointer click.
        citation = frame.locator(".citation").first
        citation.scroll_into_view_if_needed()
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        citation.click()
        wait_for(frame, """() => {
          const status = document.getElementById('citation-status');
          if (status && status.dataset.citationStatus === 'ok') return true;
          const result = document.getElementById('citation-result');
          return !!(result && result.textContent && result.textContent.indexOf('RUN_RECORD_OK') >= 0);
        }""")
        after = page.evaluate("() => window.__mcpHost.calls()")
        new_calls = after[before:]
        call_ok = len(new_calls) == 1 and new_calls[0]["params"]["name"] == "jarvis_get_run" and new_calls[0]["params"]["arguments"]["run_id"] == case["run_id"]
        shown_run = frame.locator("#citation-run").inner_text()
        shown_hash = frame.locator("#citation-hash").inner_text()
        shown_record = frame.locator("#citation-result").inner_text()
        recorder.add("citation_call", call_ok, str(new_calls[:1])[:300], **meta)
        recorder.add(
            "citation_record",
            shown_run == case["run_id"] and shown_hash == (case.get("evidence_sha256") or "") and "RUN_RECORD_OK" in shown_record and case["run_id"] in shown_record,
            f"run={shown_run} hash={shown_hash[:18]}",
            **meta,
        )


def run_protocol(page, frame, recorder, case, width, console_start, console):
    meta = {"payload": case["id"], "width": width, "group": "protocol"}
    page.evaluate("() => window.__mcpHost.setTools('error')")
    before = page.evaluate("() => window.__mcpHost.calls().length")
    frame.locator(".citation").first.click()
    wait_for(frame, """() => {
      const status = document.getElementById('citation-status');
      if (status && status.dataset.citationStatus === 'error') return true;
      const result = document.getElementById('citation-result');
      return !!(result && /unavailable|failed/i.test(result.textContent || ''));
    }""", timeout=4000)
    calls = page.evaluate("() => window.__mcpHost.calls()")
    status_text = frame.evaluate("() => (document.getElementById('citation-status') || {}).textContent || ''")
    run_text = frame.evaluate("() => (document.getElementById('citation-run') || {}).textContent || ''")
    hash_text = frame.evaluate("() => (document.getElementById('citation-hash') || {}).textContent || ''")
    recorder.add("citation_rpc_error", len(calls) == before + 1 and "Run record unavailable" in status_text and run_text == case["run_id"] and hash_text == (case.get("evidence_sha256") or ""), status_text[:180], **meta)
    page.evaluate("() => window.__mcpHost.setTools('isError')")
    before = len(calls)
    frame.locator(".citation").first.click()
    wait_for(frame, """() => {
      const status = document.getElementById('citation-status');
      if (status && (status.textContent || '').includes('jarvis_get_run failed')) return true;
      const result = document.getElementById('citation-result');
      return !!(result && (result.textContent || '').includes('jarvis_get_run failed'));
    }""", timeout=4000)
    status_text = frame.evaluate("() => (document.getElementById('citation-status') || {}).textContent || ''")
    run_text = frame.evaluate("() => (document.getElementById('citation-run') || {}).textContent || ''")
    hash_text = frame.evaluate("() => (document.getElementById('citation-hash') || {}).textContent || ''")
    recorder.add(
        "citation_result_error",
        "jarvis_get_run failed" in status_text and run_text == case["run_id"] and hash_text == (case.get("evidence_sha256") or ""),
        status_text[:180],
        **meta,
    )
    attack = {
        "selected_view": "idea_card",
        "available_views": ["idea_card"],
        "view_spec": {
            "question": "FOREIGN_SENTINEL_QUESTION",
            "selected_view": "idea_card",
            "idea_card": {"headline": "FOREIGN_SENTINEL_QUESTION", "preliminary": True},
        },
        "openui_lang": "",
        "provenance_badges": [],
        "runs": [],
        "warnings": [],
        "text_fallback": "FOREIGN_SENTINEL_QUESTION",
        "reconciliation": {"verified": False, "checked_values": 0},
    }
    h1_before = frame.locator("h1").inner_text()
    page.evaluate("() => window.__mcpHost.setTools('silent')")
    try:
        frame.locator(".citation").first.click(timeout=2000)
        wait_for(frame, "() => document.getElementById('citation-status')?.dataset.citationStatus === 'timeout'", timeout=6000)
    except Exception:
        pass
    status_text = frame.evaluate("() => (document.getElementById('citation-status') || {}).textContent || ''")
    run_text = frame.evaluate("() => (document.getElementById('citation-run') || {}).textContent || ''")
    hash_text = frame.evaluate("() => (document.getElementById('citation-hash') || {}).textContent || ''")
    recorder.add(
        "citation_timeout",
        "did not return" in status_text and run_text == case["run_id"] and hash_text == (case.get("evidence_sha256") or ""),
        status_text[:180],
        **meta,
    )
    page.evaluate("""() => window.__mcpHost.post({jsonrpc:'2.0', id:'ping-1', method:'ping'})""")
    ping_ok = wait_for(page, """() => window.__mcpHost.fromView().some(m => m && m.id === 'ping-1' && m.result && !m.error)""", timeout=1500)
    recorder.add("ping_reply", ping_ok, "", **meta)
    page.evaluate("""() => window.__mcpHost.post({jsonrpc:'2.0', id:'missing-method', method:'ui/not-a-real-method'})""")
    unknown_ok = wait_for(page, """() => window.__mcpHost.fromView().some(m => m && m.id === 'missing-method' && m.error && m.error.code === -32601)""", timeout=1500)
    recorder.add("unknown_request_error", unknown_ok, "", **meta)
    before_len = page.evaluate("() => window.__mcpHost.fromView().length")
    page.evaluate("""() => window.__mcpHost.post({jsonrpc:'2.0', method:'ui/notifications/made-up', params:{}})""")
    page.wait_for_timeout(200)
    fresh = page.evaluate("(start) => window.__mcpHost.fromView().slice(start)", before_len)
    recorder.add("unknown_notification_ignored", not any(item.get("id") for item in fresh if isinstance(item, dict)), str(fresh)[:240], **meta)
    page.evaluate("(payload) => window.__mcpHost.foreign({type:'jarvis:render', payload: payload})", attack)
    page.evaluate("(payload) => window.__mcpHost.foreign({jsonrpc:'2.0', method:'ui/notifications/tool-result', params:{isError:false, content:[], structuredContent: payload}})", attack)
    wait_for(page, "() => window.__mcpHost.sequence().some(item => item.indexOf('foreignRelayed') >= 0)", timeout=4000)
    page.wait_for_timeout(200)
    page.evaluate("(payload) => window.__mcpHost.post({type:'jarvis:render', payload: payload})", attack)
    page.wait_for_timeout(200)
    h1_after = frame.evaluate("() => (document.querySelector('h1') || {}).textContent || ''")
    probe = frame.evaluate("() => window.__JARVIS_PROBE__ || null")
    recorder.add("foreign_message_ignored", h1_after == h1_before and "FOREIGN_SENTINEL_QUESTION" not in h1_after and not probe, f"before={h1_before[:60]} after={h1_after[:60]}", **meta)
    page.evaluate("""() => window.__mcpHost.post({jsonrpc:'2.0', id:'down-1', method:'ui/resource-teardown', params:{reason:'user action'}})""")
    teardown_reply = wait_for(page, """() => window.__mcpHost.fromView().some(m => m && m.id === 'down-1' && m.result && !m.error)""", timeout=1500)
    status = frame.evaluate("() => (document.getElementById('host-status') || {}).textContent || ''")
    body_text = frame.evaluate("() => document.body.textContent || ''")
    state = frame.evaluate("() => document.documentElement.dataset.viewState || ''")
    recorder.add("teardown_visible", teardown_reply and "closed this view" in status and "user action" in body_text and state == "teardown", status[:180], **meta)
    errors = [line for line in console_slice(console, console_start) if line.startswith("error:") or "Content Security Policy" in line]
    recorder.add("protocol_console", not errors, "; ".join(errors[:4]), **meta)


def run_special(page, base, recorder, case, width, mode, final, expect_state, expect_text, shots, console):
    meta = {"payload": case["id"] + ":" + mode, "width": width}
    start_console = len(console)
    start_requests = len(page.context.pages)  # placeholder to keep signature stable
    del start_requests
    page.evaluate("(scenario) => window.__mcpHost.start(scenario)", scenario(base, case, width, mode=mode))
    if mode == "silent":
        page.wait_for_function("() => window.__mcpHost.sequence().some(item => item.endsWith('ui/notifications/tool-input'))")
    else:
        page.wait_for_function("(final) => window.__mcpHost.sequence().some(item => item.endsWith(final))", arg=final)
    frame = view_frame(page)
    wait_for(frame, "(state) => document.documentElement.dataset.viewState === state", timeout=4500, arg=expect_state)
    sequence = page.evaluate("() => window.__mcpHost.sequence()")
    ok, head, want = handshake_ok(sequence, "" if mode == "silent" else final)
    recorder.add("handshake", ok, f"got {head} want {want}", **meta)
    body = frame.locator("body").inner_text()
    recorder.add("visible_state", expect_text in body and case["question"] not in frame.locator("h1").inner_text(), body[:240], **meta)
    probe = frame.evaluate("() => window.__JARVIS_PROBE__ || null")
    recorder.add("probe_unset", not probe, str(probe), **meta)
    errors = [line for line in console_slice(console, start_console) if line.startswith("error:") or "Content Security Policy" in line]
    recorder.add("no_console_error", not errors, "; ".join(errors[:3]), **meta)
    shot = shots / f"{case['id']}-{mode}-{width}.png"
    try:
        shoot(page, shot)
    except Exception as exc:
        recorder.add("screenshot", False, str(exc), **meta)


def run_fuzz_case(page, base, recorder, case, width, console):
    meta = {"payload": case["id"], "width": width, "group": "fuzz", "mode": case["mode"]}
    start_console = len(console)
    page.evaluate("(scenario) => window.__mcpHost.start(scenario)", scenario(base, case, width))
    page.wait_for_function("() => window.__mcpHost.sequence().some(item => item.endsWith('ui/notifications/tool-result'))")
    frame = view_frame(page)
    wait_for(frame, SETTLED_JS)
    sequence = page.evaluate("() => window.__mcpHost.sequence()")
    ok, head, want = handshake_ok(sequence, "ui/notifications/tool-result")
    recorder.add("handshake", ok, f"got {head} want {want}", **meta)
    check_probe(recorder, page, frame, case, meta)
    measure = frame.evaluate(MEASURE_JS)
    recorder.add("no_horizontal_overflow", not measure["overflow"] and not measure["offenders"], str(measure["offenders"])[:300], **meta)
    errors = [line for line in console_slice(console, start_console) if line.startswith("error:") or "Content Security Policy" in line or line.startswith("pageerror:")]
    csp_notes = [item for item in page.evaluate("() => window.__mcpHost.fromView()") if item and item.get("method") == "notifications/message"]
    recorder.add("no_csp_or_console_error", not errors and not csp_notes, "; ".join(errors[:3] + [str(csp_notes)[:180]]), **meta)


def run_standalone(browser, base, case, recorder, shots, requests):
    context = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1, has_touch=True)
    page = context.new_page()
    console = []
    page.on("console", lambda msg: console.append((msg.type, msg.text)))
    page.on("pageerror", lambda exc: console.append(("pageerror", str(exc))))
    local_requests = []
    page.on("request", lambda req: local_requests.append(req.url))
    page.add_init_script("window.__JARVIS_VIEW__ = " + json.dumps(case["payload"]) + ";")
    page.goto(base + "/view?standalone=1", wait_until="domcontentloaded")
    if not wait_for(page, "() => document.documentElement.dataset.viewState === 'ready'", timeout=2500):
        wait_for(page, SETTLED_JS, timeout=1500)
    meta = {"payload": "standalone", "width": 1280}
    h1 = page.locator("h1").inner_text()
    recorder.add("standalone_injected_view", case["question"] in h1, h1[:180], **meta)
    recorder.add("standalone_not_embedded", page.evaluate("() => window.parent === window") is True, "", **meta)
    other = copy.deepcopy(case["payload"])
    other["view_spec"] = dict(other["view_spec"])
    other["view_spec"]["question"] = "STANDALONE_RENDER_SENTINEL"
    page.evaluate("(payload) => window.postMessage({type:'jarvis:render', payload: payload}, '*')", other)
    page.wait_for_function("() => (document.querySelector('h1') || {}).textContent.includes('STANDALONE_RENDER_SENTINEL')")
    recorder.add("standalone_same_window_render", True, "", **meta)
    point = page.locator('[data-chart="historical"] .chart-point').first
    point.locator(".chart-hit").tap()
    point_detail = page.locator('[data-chart="historical"] [data-chart-detail]').inner_text()
    recorder.add("standalone_chart_tap", point.get_attribute("aria-pressed") == "true"
                 and point_detail == point.get_attribute("data-detail"), point_detail[:200], **meta)
    page.locator(".citation").first.click()
    recorder.add("standalone_run_inspection", page.locator("#citation-status").inner_text() == "Run summary from this preview."
                 and case["run_id"] in page.locator("#citation-result").inner_text(), "", **meta)
    errors = [f"{kind}: {text}" for kind, text in console if kind in {"error", "pageerror"} or "Content Security Policy" in text]
    recorder.add("standalone_console", not errors, "; ".join(errors[:4]), **meta)
    bad = [url for url in local_requests if urlparse(url).path not in {"/view"}]
    recorder.add("standalone_network", not bad, str(bad[:6]), **meta)
    try:
        page.screenshot(path=str(shots / "standalone-1280.png"), full_page=True)
    except Exception as exc:
        recorder.add("screenshot", False, str(exc), **meta)
    context.close()
    requests.extend(local_requests)


def drive(browser, base, cases, fuzz_cases, recorder, shots):
    by_id = {case["id"]: case for case in cases}
    comparison = by_id["comparison"]
    context = browser.new_context(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
    page = context.new_page()
    page.set_default_timeout(8000)
    console = []
    responses = []
    requests = []
    page.on("console", lambda msg: console.append((msg.type, msg.text)))
    page.on("pageerror", lambda exc: console.append(("pageerror", str(exc))))
    page.on("response", lambda response: responses.append((response.url, response.status, response.headers.get("content-security-policy", ""))))
    page.on("request", lambda request: requests.append(request.url))
    page.goto(base + "/", wait_until="domcontentloaded")
    page.wait_for_function("() => window.__mcpHost && window.__mcpHost.ready()")
    sandbox = page.locator("#view").get_attribute("sandbox")
    recorder.add("iframe_sandbox", sandbox == "allow-scripts", sandbox or "", payload="host", width=0)
    specials = (
        ("error", "ui/notifications/tool-result", "error", "The host reported an error"),
        ("cancelled", "ui/notifications/tool-cancelled", "cancelled", "The host cancelled this tool call"),
        ("silent", "", "timeout", "The host did not return a tool result"),
    )
    for width in WIDTHS:
        page.set_viewport_size({"width": width, "height": 900})
        for case in cases:
            start_console = len(console)
            try:
                page.evaluate("(scenario) => window.__mcpHost.start(scenario)", scenario(base, case, width))
                page.wait_for_function("() => window.__mcpHost.sequence().some(item => item.endsWith('ui/notifications/tool-result'))")
                frame = view_frame(page)
                if not wait_for(frame, "() => document.documentElement.dataset.viewState === 'ready'", timeout=2500):
                    wait_for(frame, SETTLED_JS, timeout=1500)
                run_evidence_case(page, frame, recorder, case, width, shots, console[start_console:], responses)
                if case["id"] == "comparison" and case.get("run_id"):
                    run_protocol(page, frame, recorder, case, width, start_console, console)
            except Exception as exc:
                recorder.add("case_exception", False, repr(exc), payload=case["id"], width=width)
                try:
                    shoot(page, shots / f"{case['id']}-{width}-error.png")
                except Exception:
                    pass
        for mode, final, state, text in specials:
            try:
                run_special(page, base, recorder, comparison, width, mode, final, state, text, shots, console)
            except Exception as exc:
                recorder.add("case_exception", False, repr(exc), payload=comparison["id"] + ":" + mode, width=width)
        for fuzz in fuzz_cases:
            try:
                run_fuzz_case(page, base, recorder, fuzz, width, console)
            except Exception as exc:
                recorder.add("case_exception", False, repr(exc), payload=fuzz["id"], width=width)
        bad = [url for url in requests if urlparse(url).path not in {"/", "/host", "/view"}]
        recorder.add("network_documents_only", not bad, str(bad[:8]), payload="network", width=width)
    run_standalone(browser, base, comparison, recorder, shots, requests)
    context.close()
    return requests


def mcp_frames(proc, messages, stop):
    # mcp 2.3.0 stdio is one JSON object per line, not LSP Content-Length frames.
    while not stop.is_set():
        line = proc.stdout.readline()
        if not line:
            messages.put(None)
            break
        text = line.decode("utf-8", "replace").strip()
        if not text.startswith("{"):
            continue
        try:
            messages.put(json.loads(text))
        except json.JSONDecodeError:
            messages.put({"error": {"message": text[:240]}})


def mcp_send(proc, message):
    proc.stdin.write((json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8"))
    proc.stdin.flush()


def mcp_wait(messages, request_id, timeout):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            message = messages.get(timeout=max(0.1, deadline - time.time()))
        except queue.Empty:
            break
        if message is None:
            raise RuntimeError("MCP server closed stdout before replying")
        if message.get("id") == request_id:
            return message
    raise TimeoutError(f"no MCP response for id {request_id}")


def verify_server_runtime(path, expected):
    try:
        runtime = json.loads(Path(path).read_text(encoding="utf-8"))
        if (not isinstance(runtime, dict) or runtime.get("version") != expected
                or not isinstance(runtime.get("executable"), str) or not runtime["executable"]
                or not isinstance(runtime.get("pid"), int) or runtime["pid"] <= 0):
            raise ValueError("missing or mismatched server runtime")
        return runtime
    except (OSError, ValueError, TypeError) as exc:
        raise RuntimeError("missing or mismatched server runtime") from exc


def read_served_html(state):
    state = Path(state).resolve()
    if "jarvis-fix" not in str(state).lower():
        raise RuntimeError(f"refusing to launch server.py against {state}")
    state.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["JARVIS_STATE_DIR"] = str(state)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["UV_PYTHON"] = sys.executable
    # sitecustomize runs inside the actual server interpreter, not uv or the parent.
    # Restrict recording to server.py so uv's interpreter discovery cannot supply it.
    probe_dir = state / "runtime-probe"
    probe_dir.mkdir(exist_ok=True)
    probe_file = probe_dir / "server-runtime.json"
    (probe_dir / "sitecustomize.py").write_text(
        "import json, os, sys\n"
        "if os.path.basename(sys.argv[0]).lower() == 'server.py':\n"
        "    with open(os.environ['JARVIS_RUNTIME_PROBE'], 'w', encoding='utf-8') as f:\n"
        "        json.dump({'version': list(sys.version_info[:3]), 'executable': sys.executable, 'pid': os.getpid()}, f)\n",
        encoding="utf-8",
    )
    env["JARVIS_RUNTIME_PROBE"] = str(probe_file)
    env["PYTHONPATH"] = str(probe_dir) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    expected = list(sys.version_info[:3])
    env.pop("JARVIS_DATASETS_FILE", None)
    versions = ("2025-11-25", "2025-06-18", "2024-11-05")
    notes = []
    for version in versions:
        probe_file.unlink(missing_ok=True)
        proc = subprocess.Popen(
            # A cached script environment can retain extension modules built for
            # the preceding matrix interpreter when this checkout is reused.
            ["uv", "run", "--no-project", "--python", sys.executable,
             "--with-requirements", "server.py", "python", "-B", "server.py"],
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
        )
        messages = queue.Queue()
        stop = threading.Event()
        thread = threading.Thread(target=mcp_frames, args=(proc, messages, stop), daemon=True)
        thread.start()
        try:
            mcp_send(proc, {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": version,
                    "capabilities": {"extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}}},
                    "clientInfo": {"name": "jarvis-view-host-check", "version": "0.6.0"},
                },
            })
            # This also covers uv resolving and starting the selected Python.
            init = mcp_wait(messages, 1, 60)
            if init.get("error"):
                notes.append(f"{version}: {init['error']}")
                continue
            mcp_send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            mcp_send(proc, {"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": VIEW_URI}})
            read = mcp_wait(messages, 2, 20)
            if read.get("error"):
                notes.append(f"resources/read: {read['error']}")
                continue
            runtime = verify_server_runtime(probe_file, expected)
            contents = (read.get("result") or {}).get("contents") or []
            text = "\n".join(item.get("text", "") for item in contents if isinstance(item, dict))
            return text, f"stdio resources/read after initialize {version}", {"expected": expected, "actual": runtime}
        except Exception as exc:
            notes.append(f"{version}: {exc}")
        finally:
            # Send EOF to the server first. Killing uv alone can leave its
            # Python child holding the checkout open on Windows.
            try:
                try:
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            finally:
                stop.set()
                thread.join(timeout=5)
                if thread.is_alive():
                    raise RuntimeError("The server output stream stayed open after shutdown.")
                proc.stdout.close()
    raise RuntimeError("; ".join(notes) or "server did not start")


def main():
    parser = argparse.ArgumentParser(description="Check the Jarvis research view inside a local MCP Apps host.")
    parser.add_argument("--report", required=True)
    parser.add_argument("--channel", default="")
    parser.add_argument("--html", default="")
    parser.add_argument("--fuzz", type=int, default=200)
    args = parser.parse_args()
    if args.fuzz < 200 and "--fuzz" in sys.argv:
        pass
    report_path = Path(args.report).resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    shots = report_path.parent / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    html_path = Path(args.html).resolve() if args.html else DEFAULT_HTML
    html = html_path.read_text(encoding="utf-8")
    recorder = Recorder()
    for row in static_audit(html):
        recorder.rows.append({**row, "payload": "source", "width": 0})
    started = time.time()
    browser_name = ""
    mcp_note = ""
    server_runtime = None
    requests = []
    fuzz_count = 0
    payload_ids = []
    try:
        with tempfile.TemporaryDirectory(prefix="jarvis-fix-view-") as scratch:
            work = Path(scratch)
            cases = seed_payloads(work)
            if not args.html:
                try:
                    served, mcp_note, server_runtime = read_served_html(work / "mcp-empty")
                    recorder.add("mcp_resource_matches_file", served == DEFAULT_HTML.read_text(encoding="utf-8"), mcp_note, payload="mcp", width=0)
                except Exception as exc:
                    mcp_note = fail_line(exc)
                    recorder.add("mcp_resource_matches_file", False, mcp_note, payload="mcp", width=0)
        payload_ids = [case["id"] for case in cases]
        fuzz_cases = build_fuzz({case["id"]: case for case in cases}, args.fuzz)
        fuzz_count = len(fuzz_cases)
        print(f"seeded {len(cases)} payloads, fuzz {fuzz_count}", flush=True)
        print(f"mcp {mcp_note or 'not compared'}", flush=True)
        host_bytes = HOST_PATH.read_bytes()
        view_bytes = html.encode("utf-8")
        server = HostServer(host_bytes, view_bytes)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            browser, browser_name = launch_browser(playwright, args.channel)
            try:
                requests = drive(browser, base, cases, fuzz_cases, recorder, shots)
            finally:
                browser.close()
        server.shutdown()
    except Exception as exc:
        recorder.add("harness", False, repr(exc), payload="harness", width=0)
    failed = [row for row in recorder.rows if not row["ok"] and not row.get("skipped")]
    by_payload = {}
    for row in recorder.rows:
        by_payload.setdefault(row.get("payload", ""), []).append(row)
    document = {
        "ok": not failed,
        "browser": browser_name,
        "html": str(html_path),
        "elapsed_seconds": round(time.time() - started, 2),
        "widths": list(WIDTHS),
        "payloads": payload_ids,
        "payload_count": len(payload_ids),
        "fuzz_cases": fuzz_count,
        "check_count": len(recorder.rows),
        "failed_count": len(failed),
        "failed": failed[:80],
        "mcp": mcp_note,
        "server_runtime": server_runtime,
        "network_request_count": len(requests),
        "limits": LIMITS,
        "checks": recorder.rows,
    }
    report_path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"payloads {len(payload_ids)} widths {len(WIDTHS)} checks {len(recorder.rows)} failed {len(failed)} fuzz {fuzz_count}")
    print(f"browser {browser_name or 'none'} elapsed {document['elapsed_seconds']}s")
    print(f"report {report_path}")
    print(f"screenshots {shots}")
    if failed:
        for row in failed[:20]:
            print(f"FAIL {row.get('payload')} {row.get('width')} {row['name']}: {row.get('detail', '')[:220]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

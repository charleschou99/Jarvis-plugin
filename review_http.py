"""Local browser review of exact Jarvis briefs."""
import difflib
import hashlib
import hmac
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from urllib.parse import parse_qs

from kit import plan, protocol, specification
from kit.authority import LOCAL
from kit.calculations import FIELDS as CALCULATION_FIELDS
from kit.profiles import NO_PLAN
from review_queue import ReviewConflict

UI_PORT = 8772
# What the name on the page is worth. Only a signed decision, checked elsewhere, is more than a claim.
IDENTITY_NOTE = {LOCAL: "typed name, unauthenticated_local", "host_supplied": "name supplied by the host"}
TIMEOUT = 10
REVIEW_PATH = re.compile(r"/review/([a-f0-9]{32})(/brief\.json)?")
RECIPE_PATH = re.compile(r"/recipe-review/([a-f0-9]{32})(?:/(configuration\.json|implementation\.py|change\.diff))?")
MATH_SCRIPTS = {"/assets/katex.min.js": "katex.min.js", "/assets/review-math.js": "review-math.js"}
STYLE = """
body{font:16px system-ui,sans-serif;color:#172327;background:#edf1ee;margin:0}
main{max-width:760px;margin:auto;padding:32px 20px}
section,form{background:#fff;border:1px solid #d0d8d3;border-radius:8px;padding:20px;margin:16px 0}
h1,h2{line-height:1.2;margin-top:0}h2{font-size:1.2rem}
dt{font-weight:650;margin-top:10px}dd{margin:2px 0 10px;white-space:pre-wrap;overflow-wrap:anywhere}
pre,code{overflow-wrap:anywhere;white-space:pre-wrap}label{display:block;margin-bottom:7px}
[data-math]{overflow-x:auto}
input,textarea{box-sizing:border-box;max-width:100%;font:inherit;padding:6px;margin-bottom:10px}textarea{width:100%}
button{font:inherit;cursor:pointer;padding:8px 14px;border:1px solid #22534b;border-radius:5px;background:#fff;color:#22534b}
button.primary{background:#22534b;color:white}.error{border-color:#963733;color:#963733}
"""


class LocalHTTPServer(ThreadingHTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(TIMEOUT)
        return connection, address

    def handle_error(self, request, client_address):
        # Request paths, form values and authorization headers stay out of logs.
        pass


class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send(self, status, content, media_type, fingerprint=None):
        body = content.encode()
        self.send_response(status)
        self.send_header("Content-Type", media_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if fingerprint:
            self.send_header("X-Jarvis-Artifact-SHA256", fingerprint)
        self.send_header("X-Content-Type-Options", "nosniff")
        # Keep native same-origin form POSTs from sending an opaque Origin.
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                         "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    @property
    def host(self):
        return f"127.0.0.1:{self.server.server_port}"

    def check_host(self):
        if self.headers.get_all("Host") != [self.host]:
            raise PermissionError("Invalid Host header.")

    def body(self, media_type, maximum):
        sizes = self.headers.get_all("Content-Length") or []
        if (len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,7}", sizes[0])
                or not 0 < int(sizes[0]) <= maximum or self.headers.get("Transfer-Encoding")
                or self.headers.get_content_type() != media_type):
            raise ValueError("Invalid request body.")
        return self.rfile.read(int(sizes[0])).decode("utf-8")


def page(title, content, *, math=False):
    scripts = "".join(f'<script defer src="{path}"></script>' for path in MATH_SCRIPTS) if math else ""
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<title>{escape(title)}</title><style>{STYLE}</style><main>{content}</main>{scripts}</html>'
    )


def review_page(data, csrf, canonical, reviewer, error=None):
    request = data["request"]
    brief = request["brief"]
    calculation = brief.get("test_calculation")
    labels = {
        "hypothesis": "Hypothesis", "analysis_method": "Analysis method", "profile_id": "Research idea",
        "revision": "Profile revision", "topic_id": "Topic", "implementation_requirements": "Method implementation requirements",
        "question": "Research question", "benchmark": "Benchmark", "test": "Test",
        "window": "Observation window", "open_questions": "Unresolved choices",
    }
    def display(value):
        if value in (None, "", []):
            return "None recorded"
        if isinstance(value, str):
            return escape(value)
        return escape(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))

    def parameter(value):
        if value == {"kind": "zero"}:
            return "Fixed zero"
        if isinstance(value, dict) and value.get("kind") == "control_group":
            return f"Control group · {display(value.get('control'))} · treatment {display(value.get('treatment'))} · column {display(value.get('column'))}"
        if isinstance(value, dict) and value.get("kind") == "matched_control":
            return f"Matched control · {display(value.get('name'))} · column {display(value.get('column'))}"
        if isinstance(value, dict) and value.get("kind") == "column":
            return f"Benchmark return of each period · column {display(value.get('column'))}"
        if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
            # Column names fit on one line. Sentences get a line each.
            if any(" " in item for item in value):
                return "".join("<br>– " + escape(item) for item in value)
            return escape(", ".join(value))
        return display(value)

    def field(key):
        label = escape(labels.get(key, key.replace("_", " ").capitalize()))
        value = brief[key]
        if key == "test" and isinstance(calculation, dict):
            details = []
            for name in CALCULATION_FIELDS:
                item = calculation.get(name)
                if not item:
                    continue
                if name == "latex":
                    details.append(f'<dt>Formula</dt><dd><div data-math><div></div>'
                                   f'<p>LaTeX <code>{display(item)}</code></p></div></dd>')
                    continue
                if isinstance(item, dict):
                    rendered = "<br>".join(f"<code>{escape(symbol)}</code> · {display(mapping)}"
                                           for symbol, mapping in sorted(item.items()))
                elif isinstance(item, list):
                    rendered = "<br>".join("– " + display(choice) for choice in item)
                else:
                    rendered = display(item)
                details.append(f'<dt>{escape(name.replace("_", " ").capitalize())}</dt><dd>{rendered}</dd>')
            return f"<dt>{label}</dt><dd><p>{display(value)}</p><dl>{''.join(details)}</dl></dd>"
        if key in ("specification", "evidence_plan", "protocol") and isinstance(value, dict):
            stated = {"specification": specification, "evidence_plan": plan, "protocol": protocol}[key]
            about = (value, brief) if key == "evidence_plan" and plan.no_interval(brief.get("analysis_method")) else (value,)
            clauses = "".join(f"<dt>{escape(name)}</dt><dd>{escape(words)}</dd>" for name, words in stated.lines(*about))
            return f"<dt>{label}</dt><dd><dl>{clauses}</dl></dd>"
        if key == "analysis_method" and isinstance(value, dict):
            # Jarvis writes an installed method's name and description from the module that runs.
            installed = bool(value.get("implementation_sha256"))
            heading = (f"Installed method · {display(value.get('name'))} · module {display(value.get('module'))}"
                       if installed else f"Needs implementation · {display(value.get('name') or value.get('method'))}")
            lines = [heading]
            if value.get("method") and (installed or value.get("name")):
                lines.append(display(value["method"]))
            for name, setting in value.items():
                if name not in ("name", "method", "module", "implementation_sha256", "calculation"):
                    lines.append(f"{escape(name.replace('_', ' ').capitalize())} · {parameter(setting)}")
            return f"<dt>{label}</dt><dd>{'<br>'.join(lines)}</dd>"
        if key == "benchmark" and isinstance(value, dict):
            if value.get("kind") in ("control_group", "column"):
                return f"<dt>{label}</dt><dd>{parameter(value)}</dd>"
            if value.get("kind") == "zero":
                return f"<dt>{label}</dt><dd>Fixed zero</dd>"
            if value.get("kind") == "matched_control":
                return f"<dt>{label}</dt><dd>Matched control · {display(value.get('name'))}<br>Column · {display(value.get('column'))}</dd>"
        return f"<dt>{label}</dt><dd>{display(value)}</dd>"

    primary = ("topic_id", "profile_id", "revision", "question", "hypothesis", "population", "universe", "market",
               "window", "metric", "benchmark", "analysis_method", "test", "specification", "evidence_plan", "protocol", "risk", "deliverable",
               "implementation_requirements", "open_questions")
    fields = "".join(field(key) for key in primary if key in brief)
    provenance = "".join(field(key) for key in brief if key not in primary and key != "test_calculation")
    previous = ""
    if data["prior_request"]:
        before = json.dumps(data["prior_request"]["brief"], ensure_ascii=False, indent=2, sort_keys=True)
        after = json.dumps(brief, ensure_ascii=False, indent=2, sort_keys=True)
        prior_id = escape(data["prior_request"]["draft_id"])
        diff = "\n".join(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                               fromfile="Prior brief", tofile="This brief", lineterm=""))
        previous = (f'<section><h2>Changes from the <a href="/review/{prior_id}">prior review</a></h2>'
                    f'<p>{display(data["prior_feedback"])}</p><pre>{escape(diff or "No change to the brief content.")}</pre></section>')
    # A legacy brief has no profile and no plan to add.
    notice = f'<p><strong>{escape(NO_PLAN)}</strong></p>' if "profile_id" in brief and "evidence_plan" not in brief else ""
    decision = ""
    if data["status"] == "pending" and request["readiness"] == "review":
        hidden = f'<input type="hidden" name="csrf" value="{csrf}">'
        decision = (
            f'<form method="post" autocomplete="off">{hidden}<h2>Approve this brief</h2>'
            '<p>Approve the exact brief shown above.</p>'
            '<button class="primary" name="action" value="approve">Approve</button></form>'
            f'<form method="post">{hidden}<h2>Request changes</h2>'
            '<label for="feedback">What needs to change?</label>'
            '<textarea id="feedback" name="feedback" required maxlength="4000" rows="4"></textarea>'
            '<button name="action" value="change">Request changes</button></form>'
        )
    if data["feedback"]:
        decision = f'<section><h2>Requested changes</h2><p>{display(data["feedback"])}</p></section>'
    if data["status"] == "superseded":
        successor = escape(data["successor_id"])
        decision += (f'<section><h2>Superseded draft</h2><p><a href="/review/{successor}">'
                     f'Open the current revision <code>{successor}</code></a></p></section>')
    if data["status"] == "approved":
        decision = '<section><h2>Approval recorded</h2><p>Return to your Jarvis chat to continue the study.</p></section>'
    status = escape(data["status"].replace("_", " ").capitalize())
    error_banner = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
    return page("Review research brief",
                f'<h1>Review research brief</h1><p>{status} · Reviewer {escape(reviewer)} ({IDENTITY_NOTE[data.get("approval_identity", LOCAL)]})</p>'
                f'<p>Draft <code>{escape(request["draft_id"])}</code></p>{error_banner}'
                f'<section><h2>Stored brief</h2>{notice}<dl>{fields}</dl>'
                f'<p>SHA-256 <code>{escape(request["brief_sha256"])}</code></p>'
                f'<p><a href="/review/{escape(request["draft_id"])}/brief.json">Open exact brief JSON</a></p>'
                f'<details><summary>Source and draft details</summary><dl>{provenance}</dl></details>'
                f'<details><summary>Exact canonical brief</summary><pre>{escape(canonical(brief))}</pre></details></section>'
                f'{previous}{decision}', math=isinstance(calculation, dict) and bool(calculation.get("latex")))


def recipe_review_page(run_id, recipe, canonical):
    prefix = f"/recipe-review/{run_id}"
    configuration = escape(recipe["configuration_text"])
    implementation = escape(recipe["implementation"])
    change = escape(recipe["patch"])
    result = escape(canonical(recipe["synthetic_result"]))
    return page("Review analysis recipe",
                f'<h1>Review analysis recipe</h1><p>Verification run <code>{run_id}</code></p>'
                f'<p>Research idea <code>{escape(recipe["profile_id"])}</code> · revision {recipe["revision"]} '
                f'· SHA-256 <code>{escape(recipe["profile_sha256"])}</code></p>'
                f'<section><h2>Recipe configuration</h2><p><a href="{prefix}/configuration.json">'
                f'{escape(recipe["configuration_file"])}</a></p>'
                f'<p>SHA-256 <code>{escape(recipe["configuration_sha256"])}</code></p><pre>{configuration}</pre></section>'
                f'<section><h2>Implementation</h2><p><a href="{prefix}/implementation.py">'
                f'{escape(recipe["implementation_file"])}</a></p>'
                f'<p>SHA-256 <code>{escape(recipe["implementation_sha256"])}</code></p>'
                f'<details><summary>View source</summary><pre>{implementation}</pre></details></section>'
                f'<section><h2>Verified change</h2><p><a href="{prefix}/change.diff">Open exact diff</a></p>'
                f'<p>SHA-256 <code>{escape(recipe["patch_sha256"])}</code></p>'
                f'<details><summary>View diff</summary><pre>{change}</pre></details></section>'
                f'<section><h2>Synthetic training result</h2><pre>{result}</pre></section>')


def reviewer_handler(load_review, decide, reviewer, check_request, canonical, load_recipe):
    csrf_key = secrets.token_bytes(32)

    def csrf(draft_id, fingerprint):
        return hmac.new(csrf_key, f"{draft_id}:{fingerprint}".encode(), hashlib.sha256).hexdigest()

    class ReviewerHandler(LocalHandler):
        def do_GET(self):
            self.route(False)

        def do_POST(self):
            self.route(True)

        def route(self, post):
            data = None
            token = None
            try:
                self.check_host()
                if post and self.headers.get_all("Origin") != [f"http://{self.host}"]:
                    raise PermissionError("Open the review directly on this computer.")
                if not post and self.path in MATH_SCRIPTS:
                    script = Path(__file__).with_name("review_assets") / MATH_SCRIPTS[self.path]
                    self.send(200, script.read_text(encoding="utf-8"), "text/javascript")
                    return
                if self.path == "/" and not post:
                    self.send(200, page("Jarvis review", "<h1>Jarvis review</h1><p>Open the review link from your Jarvis chat on this computer.</p>"), "text/html")
                    return
                recipe_match = RECIPE_PATH.fullmatch(self.path)
                if recipe_match and not post:
                    run_id, filename = recipe_match.groups()
                    recipe = load_recipe(run_id)
                    if filename == "configuration.json":
                        self.send(200, recipe["configuration_text"], "application/json", recipe["configuration_sha256"])
                    elif filename == "implementation.py":
                        self.send(200, recipe["implementation"], "text/plain", recipe["implementation_sha256"])
                    elif filename == "change.diff":
                        self.send(200, recipe["patch"], "text/plain", recipe["patch_sha256"])
                    else:
                        self.send(200, recipe_review_page(run_id, recipe, canonical), "text/html",
                                  recipe["configuration_sha256"])
                    return
                match = REVIEW_PATH.fullmatch(self.path)
                if not match or (post and match[2]):
                    raise LookupError("Review link not found.")
                draft_id = match[1]
                data = load_review(draft_id)
                request = check_request(draft_id, data["request"])
                if request != data["request"]:
                    raise ValueError("The review request is for a different draft.")
                if match[2]:
                    self.send(200, canonical(request["brief"]), "application/json", request["brief_sha256"])
                    return
                token = csrf(draft_id, request["brief_sha256"])
                if post:
                    values = parse_qs(self.body("application/x-www-form-urlencoded", 32 * 1024),
                                      keep_blank_values=True, strict_parsing=True, max_num_fields=3)
                    if any(len(value) != 1 for value in values.values()):
                        raise ValueError("Invalid review form.")
                    form = {name: value[0] for name, value in values.items()}
                    if not hmac.compare_digest(form.get("csrf", "").encode(), token.encode()):
                        raise PermissionError("The reviewed brief changed or the tab expired. Reopen the link.")
                    if data["status"] != "pending" or request["readiness"] != "review":
                        raise ReviewConflict("This review is no longer ready for a decision.")
                    decision = {"brief_sha256": request["brief_sha256"]}
                    if form.get("action") == "approve" and set(form) == {"action", "csrf"}:
                        decision["reviewer"] = reviewer
                    elif form.get("action") == "change" and set(form) == {"action", "csrf", "feedback"}:
                        decision["feedback"] = form["feedback"]
                    else:
                        raise ValueError("Choose a review decision.")
                    decide(draft_id, decision)
                    self.send_response(303)
                    self.send_header("Location", self.path)
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                self.send(200, review_page(data, token, canonical, reviewer), "text/html", request["brief_sha256"])
            except (PermissionError, LookupError, ReviewConflict, ValueError) as exc:
                status = (403 if isinstance(exc, PermissionError) else 404 if isinstance(exc, LookupError)
                          else 409 if isinstance(exc, ReviewConflict) else 400)
                content = page("Review unavailable", f"<h1>Review unavailable</h1><p>{escape(str(exc))}</p>")
                if data is not None and token and status != 403:
                    content = review_page(data, token, canonical, reviewer, str(exc))
                self.send(status, content, "text/html")
            except Exception:
                self.send(502, page("Review unavailable", "<h1>Review unavailable</h1><p>Check the local review app and journal.</p>"),
                          "text/html")

    return ReviewerHandler


def serve(port, handler, label):
    with LocalHTTPServer(("127.0.0.1", port), handler) as server:
        print(f"{label} running at http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()

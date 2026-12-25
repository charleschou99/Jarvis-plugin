"""Opens `ui_assets/graph_view.html` in tests/mcp_apps_host/host.html: a local stand-in for a host of MCP Apps, not the host itself.

The page runs in a sandboxed frame (allow-scripts only) under the content security policy of the other view. No other address is reachable.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "ui_assets" / "graph_view.html"
HOST = ROOT / "tests" / "mcp_apps_host" / "host.html"
CSP = "; ".join(["default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'", "img-src data:"] + [name + " 'none'" for name in ("font-src", "connect-src", "media-src", "frame-src", "object-src", "base-uri", "form-action", "worker-src")])


def shell():
    """The browser that is on this computer. Nothing is downloaded."""
    usual = {"win32": Path(os.environ.get("LOCALAPPDATA", "")), "darwin": Path.home() / "Library/Caches"}.get(sys.platform, Path.home() / ".cache")
    base = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or usual / "ms-playwright")
    found = sorted(base.glob("chromium_headless_shell-*/*/chrome-headless-shell*"), key=lambda path: int(path.parts[-3].rsplit("-", 1)[1]))
    return next((str(path) for path in reversed(found) if path.name in ("chrome-headless-shell.exe", "chrome-headless-shell")), None)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.seen.append(self.path)
        path = {"/host": HOST, "/view": PAGE}.get(self.path)
        body = path.read_bytes() if path else b"not found"
        self.send_response(200 if path else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if path == PAGE:
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Browser:
    def __init__(self):
        from playwright.sync_api import sync_playwright
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.seen = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(executable_path=shell(), headless=True)

    def close(self):
        self.browser.close()
        self.playwright.stop()
        self.server.shutdown()
        self.server.server_close()

    def open(self, payload=None, *, width=1200, theme="light", mode="result", state="ready", **more):
        return View(self, payload, width, {"theme": theme, "mode": mode, "payload": payload, "viewUrl": "/view", **more}, state)


class View:
    def __init__(self, browser, payload, width, scenario, state):
        self.context = browser.browser.new_context(viewport={"width": width, "height": 1000}, device_scale_factor=1, reduced_motion="reduce")
        self.problems, self.requests = [], []
        self.page = self.context.new_page()
        # The host page has a frame that plays an attacker. The browser warns about that one.
        self.page.on("console", lambda line: self.problems.append(line.text) if line.type in ("error", "warning") and "allow-same-origin" not in line.text else None)
        self.page.on("pageerror", lambda error: self.problems.append(str(error)))
        self.page.on("request", lambda request: self.requests.append(request.url))
        self.page.goto(browser.base + "/host")
        self.page.evaluate("scenario => window.__mcpHost.start(scenario)", scenario)
        self.page.wait_for_function("() => window.__mcpHost.sequence().includes('view->host:ui/notifications/initialized')")
        self.frame = next(frame for frame in self.page.frames if frame.url.endswith("/view"))
        self.wait(state)

    def close(self):
        self.context.close()

    def wait(self, state):
        self.frame.wait_for_function("state => document.documentElement.dataset.viewState === state", arg=state, timeout=8000)

    def notify(self, method, params):
        self.page.evaluate("message => window.__mcpHost.post(message)", {"jsonrpc": "2.0", "method": method, "params": params})
        self.settle()

    def result(self, payload):
        self.notify("ui/notifications/tool-result", {"isError": False, "content": [], "structuredContent": payload})

    def settle(self):
        """Two frames: messages have arrived and the picture is drawn."""
        self.frame.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(done, 20))))")

    def text(self, selector="#app"):
        return self.frame.locator(selector).inner_text()

    def spots(self):
        """The places of the records, without zoom and window: {spoken name: [x, y]}."""
        return self.frame.evaluate("() => Object.fromEntries(world.drawn.map(node => [node.id, [node.x, node.y]]))")

    def node(self, name):
        return self.frame.locator(f'.node[aria-label*="{name}"]')

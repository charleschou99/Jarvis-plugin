"""The sign-off page: what a person is shown, and the loopback server that records their decision.

``kit/signoff.py`` is the interface; this module only renders the material it is given and
passes a posted form back to ``signoff._decide_from_page``. Readable without JavaScript: the
page has no script at all. See ``kit/signoff.py`` for what the page does and does not prove.
"""
from hashlib import sha256 as _sha256
from html import escape
from html.entities import html5 as _NAMED
from html.parser import HTMLParser
import json
import re
import threading
from urllib.parse import parse_qs

from .refusals import Refused
from .signoff import DISPLAY_UNKNOWN

PATH = re.compile(r"/signoff/([0-9a-f]{32})(/file)?")
HIDING_TAGS = {"script": "script", "style": "style", "template": "template", "noscript": "noscript",
               "title": "page title", "head": "page head"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table",
         "ul", "ol", "blockquote", "pre", "hr", "header", "footer", "dt", "dd"}
SKIP_ATTRIBUTES = {"class", "id", "style", "lang", "dir"}
HIDING_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|font-size\s*:\s*0(?![.\d]*[1-9])"
                          r"|opacity\s*:\s*0(?:\.0*)?\s*(?:;|!|$)|color\s*:\s*transparent|clip(?:-path)?\s*:"
                          r"|(?:left|top|text-indent)\s*:\s*-\d{3,}", re.IGNORECASE)
INVISIBLE = {0x00AD, 0x061C, 0x180E, 0xFEFF, *range(0x200B, 0x2010), *range(0x202A, 0x202F),
             *range(0x2060, 0x2070), *range(0xE0000, 0xE0080)}
STYLE = """
body{font:16px system-ui,sans-serif;color:#172327;background:#edf1ee;margin:0}
main{max-width:980px;margin:auto;padding:32px 20px}
section,form{background:#fff;border:1px solid #d0d8d3;border-radius:8px;padding:20px;margin:16px 0}
h1,h2{line-height:1.2;margin-top:0}h2{font-size:1.2rem}
pre,code{overflow-wrap:anywhere;white-space:pre-wrap}
table{border-collapse:collapse;font-size:.9rem;display:block;overflow-x:auto}td,th{border:1px solid #d0d8d3;padding:3px 7px}
.assistant{border-left:6px solid #b7791f}.assistant>p.label{color:#7a4f0e;font-weight:650}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:12px}@media(max-width:700px){.pair{grid-template-columns:1fr}}
mark{background:#fde2c8;color:#5a2d00}.error{border-color:#963733;color:#963733}
textarea{box-sizing:border-box;width:100%;font:inherit;padding:6px}
button{font:inherit;cursor:pointer;padding:10px 18px;border:1px solid #22534b;border-radius:5px;background:#fff;color:#22534b}
button.primary{background:#22534b;color:white}
"""
TITLES = {"dataset": "Approve a data file", "source": "Approve a saved source",
          "freeze": "Make the choices final", "claim": "Sign a calculated number"}
MEANS = {
    "dataset": "Approving says you looked at this data and accept it as what the assistant says it is. "
               "Jarvis will then let calculations use it.",
    "source": "Approving says you compared this saved copy with the real source and it is a faithful copy. "
              "Its exact words can then be quoted on a page.",
    "freeze": "Approving makes these choices final. They cannot be changed afterwards, and the part of the data "
              "kept aside for the final test can then be read.",
    "claim": "Signing says you read both calculations and the data they used, and you vouch for this number. "
             "Pages will show it as checked by a person.",
}


# ---------------------------------------------------------------- what a browser would hide

def _segments(text, hidden=None):
    out, plain = [], []
    for char in text:
        if ord(char) in INVISIBLE:
            if plain:
                out.append({"text": "".join(plain), "hidden": hidden})
                plain = []
            out.append({"text": f"U+{ord(char):04X}", "hidden": "invisible character"})
        else:
            plain.append(char)
    if plain:
        out.append({"text": "".join(plain), "hidden": hidden})
    return out


STYLE_SHEET = re.compile(r"<style\b|<link\b[^>]*\bstylesheet\b", re.IGNORECASE)
# A closing tag, a bare or self-closed tag, a tag with an attribute value, or a comment or declaration.
# ``a<b``, ``x < y`` and ``if a<b then 3 > 2`` are plain text: comparisons, not tags.
_TAG = re.compile(r"</[A-Za-z][^<>]*>|<[A-Za-z][A-Za-z0-9:-]*\s*/?>"
                  r"|<[A-Za-z][A-Za-z0-9:-]*\s[^<>]*(?:=[^<>]*|/)>|<[!?][^<>]*>")
_REFERENCE = re.compile(r"&(?:#[0-9]+|#[xX][0-9A-Fa-f]+|([A-Za-z][A-Za-z0-9]*));")
NO_NUMBERS_NOTE = ("This is a saved web page. Jarvis does not read a web page the way a browser shows it, so "
                   "no number can be quoted from this copy, only words. To quote a number, the text of the "
                   "source has to be saved as a plain-text file and approved.")


def is_markup(text):
    """True when the text holds web-page markup: a closing tag (``</td>``), a bare or self-closed
    tag (``<p>``, ``<br/>``), a tag with an attribute value (``<td class="x">``), a comment or
    declaration, or a character reference (``&#8217;``, or a named one HTML defines, ``&amp;``).
    Such a file is read as a web page; every other file is plain text, character for character."""
    if _TAG.search(text):
        return True
    return any(match.group(1) is None or match.group(1) + ";" in _NAMED for match in _REFERENCE.finditer(text))


class _Reveal(HTMLParser):
    def __init__(self, style_sheet=False):
        super().__init__(convert_charrefs=True)
        self.out, self.stack = [], []
        self.style_sheet = style_sheet

    def hidden(self):
        return next((reason for _, reason in reversed(self.stack) if reason), None)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        reason = HIDING_TAGS.get(tag)
        if reason is None and ("hidden" in values or (values.get("aria-hidden") or "").lower() == "true"
                               or HIDING_STYLE.search(values.get("style") or "")
                               or (tag == "input" and (values.get("type") or "").lower() == "hidden")):
            reason = "hidden element"
        elif reason is None and (values.get("style") or "").strip():
            reason = "styled text a browser may not show"  # tiny, coloured, moved: Jarvis cannot tell
        elif reason is None and self.style_sheet and ((values.get("class") or "").strip()
                                                      or (values.get("id") or "").strip()):
            reason = "text the page's style sheet may hide"
        if tag in BLOCK:
            self.out.append({"text": "\n", "hidden": None})
        for name, value in attrs:
            if value and value.strip() and name not in SKIP_ATTRIBUTES:
                self.out.extend(_segments(f'{name}="{value}"', "attribute"))
        if tag not in VOID:
            self.stack.append((tag, reason))
        elif reason:
            self.out.append({"text": f"<{tag}>", "hidden": reason})

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break
        if tag in BLOCK:
            self.out.append({"text": "\n", "hidden": None})

    def handle_data(self, data):
        self.out.extend(_segments(data, self.hidden()))

    def handle_comment(self, data):
        self.out.extend(_segments(data, "comment"))

    def handle_decl(self, decl):
        self.out.extend(_segments(decl, "declaration"))

    def handle_pi(self, data):
        self.out.extend(_segments(data, "processing instruction"))

    def unknown_decl(self, data):
        self.out.extend(_segments(data, "declaration"))


def reveal(text):
    """The whole text as plain text segments: ``[{"text": str, "hidden": None | why a browser hides it}]``.

    A web page is detected by ``is_markup``; every text node is kept (hidden ones marked), and
    comments, scripts, styles, hidden elements, attribute values and invisible characters
    are made visible and marked. Text Jarvis cannot be sure a browser shows is marked too:
    inside any element with a style attribute, and, when the page has a style sheet, inside
    any element with a class or id. Plain text keeps every character, invisible ones marked.
    """
    if not is_markup(text):
        return _merge(_segments(text))
    parser = _Reveal(style_sheet=STYLE_SHEET.search(text) is not None)
    parser.feed(text)
    parser.close()
    return _merge(parser.out)


def _merge(segments):
    merged = []
    for item in segments:
        if (merged and merged[-1]["hidden"] == item["hidden"]
                and item["hidden"] not in ("attribute", "invisible character")):
            merged[-1]["text"] += item["text"]
        else:
            merged.append(dict(item))
    return merged


# ---------------------------------------------------------------- rendering

def _text(value):
    if value is None or value == "":
        return "none"
    return escape(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))


def _shown(segments):
    parts = []
    for item in segments:
        if item["hidden"]:
            parts.append(f'<mark>[{escape(item["hidden"])}: {escape(item["text"])}]</mark>')
        else:
            parts.append(escape(item["text"]))
    return "".join(parts)


def _assistant(title, rows):
    body = "".join(f"<dt>{escape(name)}</dt><dd>{_text(value)}</dd>" for name, value in rows)
    return (f'<section class="assistant"><h2>{escape(title)}</h2>'
            '<p class="label">Written by the assistant. Jarvis has not checked these words.</p>'
            f"<dl>{body}</dl></section>")


def _flags(material):
    flags = material.get("flags") or []
    if not flags:
        return "<section><h2>Warnings Jarvis raised</h2><p>None.</p></section>"
    said = material.get("assistant_answers") or {}
    items = "".join(
        f"<li><strong>{escape(flag['check'].replace('_', ' '))}</strong>: {escape(flag.get('detail', ''))}"
        + (f'<div class="assistant"><p class="label">The assistant answered this in chat (its words, not yours):</p>'
           f"<p>{escape(said[flag['flag_id']])}</p></div>" if flag["flag_id"] in said else "")
        + "</li>" for flag in flags)
    return (f"<section><h2>Warnings Jarvis raised</h2><p>You will answer each one yourself before you can "
            f"approve.</p><ul>{items}</ul></section>")


def _dataset(material, request_id):
    file = material["file"]
    says = material["assistant_says"]
    head = "".join(f"<th>{escape(column)}</th>" for column in file["columns"])
    rows = "".join(f"<tr><td>{row['row']}</td>" + "".join(f"<td>{escape(cell)}</td>" for cell in row["cells"]) + "</tr>"
                   for row in material["sample_rows"])
    summary = "".join(f"<tr><td>{escape(item['column'])}</td><td>{item['blank']}</td><td>{item['distinct']}</td>"
                      f"<td>{_text(item['smallest'])}</td><td>{_text(item['largest'])}</td></tr>"
                      for item in material["columns"])
    declared = "".join(f"<li>{escape(item['check'])} on {escape(', '.join(item['columns']))}: {escape(item['status'])}</li>"
                       for item in material["declared"])
    notes = "".join(f"<li>{escape(item.get('detail', ''))}</li>" for item in material["notes"])
    return (_assistant("What the assistant says this file is",
                       [("Name", says["dataset_id"]), ("Where it comes from", says["source"]),
                        ("Version", says["version"]), ("Kind", says["kind"])])
            + _flags(material)
            + (f"<section><h2>Checks the assistant asked for</h2><ul>{declared}</ul></section>" if declared else "")
            + (f"<section><h2>Notes</h2><ul>{notes}</ul></section>" if notes else "")
            + f"<section><h2>Rows from the file</h2><p>{file['row_count']} rows. Shown: the first and last rows and "
              f"rows Jarvis picked at random, so nobody chose them. <a href=\"/signoff/{request_id}/file\">"
              f"Open the whole file</a>.</p><table><tr><th>Row</th>{head}</tr>{rows}</table></section>"
            + "<section><h2>Every column, counted by Jarvis</h2><table><tr><th>Column</th><th>Empty</th>"
              f"<th>Different values</th><th>Smallest</th><th>Largest</th></tr>{summary}</table></section>")


def _source(material, request_id):
    says = material["assistant_says"]
    hidden = material["hidden"]
    found = ("<p><strong>This file holds text a browser would not show:</strong> "
             + escape(", ".join(hidden)) + ". It is marked below.</p>") if hidden else ""
    if any(flag["flag_id"] == DISPLAY_UNKNOWN for flag in material["flags"]):
        found += ("<p><strong>Jarvis cannot tell which of the text below a browser would show.</strong> This saved "
                  "page has a style sheet, style settings or a script, which can hide text or shrink it to nothing. "
                  "Open the real page in your browser and compare it with the text below.</p>")
    if material.get("web_page"):
        found += f"<p><strong>{escape(NO_NUMBERS_NOTE)}</strong></p>"
    return (_assistant("Where the assistant says this copy came from",
                       [("Where it came from", says["locator"]), ("File name", material["file"]["file_name"])])
            + _flags(material)
            + f"<section><h2>The whole saved copy, as plain text</h2>{found}"
              f"<pre>{_shown(material['text'])}</pre>"
              f"<p><a href=\"/signoff/{request_id}/file\">Open the exact saved file</a></p></section>")


def _freeze(material):
    split = material["split"]
    parts = "".join(f"<li>{escape(role)}: {_text(part.get('row_count'))} rows</li>" for role, part in split["parts"].items())
    return (f'<section class="assistant"><h2>The choices</h2><p class="label">Written by the assistant.</p>'
            f"<pre>{escape(json.dumps(material['choices'], ensure_ascii=False, indent=2, sort_keys=True))}</pre></section>"
            f"<section><h2>The data</h2><p>{escape(material['subject_id'])}, divided by "
            f"<code>{escape(json.dumps(split['rule'], ensure_ascii=False, sort_keys=True))}</code></p><ul>{parts}</ul></section>")


def _claim(material):
    first, second = material["first_calculation"], material["second_calculation"]
    from .plain_words import note
    notes = "".join(f"<li>{escape(note(item))}</li>" for item in material["notes"]) or "<li>None.</li>"
    data = "".join(f"<tr><td>{escape(item['input'])}</td><td>{escape(item['dataset_id'])}</td><td>{escape(item['role'])}</td>"
                   f"<td>{item['row_count']}</td><td>{_text(item['source'])}</td></tr>" for item in material["data"])
    unit = f" {escape(material['unit'])}" if material["unit"] else ""
    return (f"<section><h2>The number</h2><p style=\"font-size:1.6rem\">{_text(material['value'])}{unit}</p>"
            f"<p>The second calculation gave {_text(second['value'])}.</p></section>"
            + _assistant("What the number is meant to be", [("Description", material["assistant_says"]["definition"])])
            + f"<section><h2>Notes for you to look at</h2><ul>{notes}</ul></section>"
            + f'<section><h2>Both calculations</h2><div class="pair"><div><h3>First calculation</h3>'
              f"<pre>{escape(first['text'])}</pre></div><div><h3>Second calculation</h3>"
              f"<p>Labelled by the assistant: {_text(second['label'])}</p><pre>{escape(second['text'])}</pre></div></div></section>"
            + "<section><h2>The data both read</h2><table><tr><th>Input</th><th>Data</th><th>Part</th><th>Rows</th>"
              f"<th>Said to come from</th></tr>{data}</table></section>")


def _form(record, material, token):
    kind = record["kind"]
    hidden = f'<input type="hidden" name="token" value="{escape(token)}">'
    asks = ""
    if kind in ("dataset", "source"):
        for flag in material.get("flags") or []:
            name = "answer-" + flag["flag_id"]
            asks += (f"<label for=\"{escape(name)}\">Warning: {escape(flag['check'].replace('_', ' '))}. "
                     f"Your answer, after looking at it</label>"
                     f"<textarea id=\"{escape(name)}\" name=\"{escape(name)}\" required maxlength=\"2000\" rows=\"2\"></textarea>")
    return (f'<form method="post" id="decide">{hidden}<h2>Your decision</h2>{asks}'
            f'<button class="primary" name="decision" value="approved">Approve</button></form>'
            f'<form method="post">{hidden}<p>Declining records that you did not approve. Nothing else changes.</p>'
            f'<button name="decision" value="declined">Decline</button></form>')


def render(record, material, decided, token, error=None):
    kind = record["kind"]
    body = {"dataset": lambda: _dataset(material, record["request_id"]),
            "source": lambda: _source(material, record["request_id"]),
            "freeze": lambda: _freeze(material), "claim": lambda: _claim(material)}[kind]()
    if decided:
        word = "Approved" if decided["decision"] == "approved" else "Declined"
        outcome = (f"<section><h2>Decision recorded: {word}</h2><p>Recorded on this page. Return to your chat and "
                   "tell the assistant you have decided; it can check the request.</p></section>")
        decision = ""
    else:
        outcome = ""
        decision = _form(record, material, token) + (
            "<section><h2>What happens next</h2><p>Your decision is saved by Jarvis on this computer. Then return to "
            "your chat; you do not need to repeat it there.</p></section>")
    banner = f'<section class="error" role="alert"><p>{escape(error)}</p></section>' if error else ""
    return _page(TITLES[kind],
                 f"<h1>{escape(TITLES[kind])}</h1>{banner}{outcome}"
                 f"<section><h2>What you are deciding</h2><p>{escape(MEANS[kind])}</p>"
                 f"<p>Read what is below, then choose <a href=\"#decide\">Approve or Decline</a> at the end.</p>"
                 f"<p>Fingerprint of what you are shown: <code>{escape(record['sha256'])}</code></p>"
                 "<p>What this page can and cannot prove: Jarvis records that the decision came through this page. "
                 "Any program on this computer, the assistant included if it can run commands or use a browser, "
                 "could open this page and press a button too. Decide here only yourself.</p></section>"
                 f"{body}{decision}")


def _page(title, content):
    return ('<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{escape(title)}</title><style>{STYLE}</style><main>{content}</main></html>")


# ---------------------------------------------------------------- the loopback server

STATUS = {"bad_token": 403, "unknown_request": 404, "stale_request": 409, "already_decided": 409}


def start(state, port):
    """Serve the sign-off pages for ``state`` on 127.0.0.1 in a daemon thread; return the server."""
    from review_http import LocalHandler, LocalHTTPServer
    from . import signoff

    class Handler(LocalHandler):
        def do_GET(self):
            self.route(False)

        def do_POST(self):
            self.route(True)

        def origin_ok(self):
            site = self.headers.get_all("Sec-Fetch-Site") or []
            return (self.headers.get_all("Origin") == [f"http://{self.host}"]
                    and all(value == "same-origin" for value in site))

        def route(self, post):
            record = material = None
            try:
                self.check_host()
                if post and not self.origin_ok():
                    raise PermissionError("Open the page directly on this computer.")
                if self.path == "/" and not post:
                    self.send(200, _page("Jarvis sign-off", "<h1>Jarvis sign-off</h1><p>Open the link from your "
                                         "Jarvis chat on this computer.</p>"), "text/html")
                    return
                match = PATH.fullmatch(self.path)
                if not match or (post and match[2]):
                    raise LookupError("Page not found.")
                request_id = match[1]
                record, material, decided = signoff.current_material(state, request_id)
                if match[2]:
                    self.send(200, _whole_file(state, record, material), "text/plain")
                    return
                if post:
                    form = self.form()
                    answers = {key.removeprefix("answer-"): value for key, value in form.items()
                               if key.startswith("answer-")}
                    signoff._decide_from_page(state, request_id, token=form.get("token"),
                                              decision=form.get("decision"), answers=answers, handler=self)
                    self.send_response(303)
                    self.send_header("Location", self.path)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                token = signoff.form_token(state, request_id, record["sha256"])
                self.send(200, render(record, material, decided, token), "text/html")
            except Refused as error:
                status = STATUS.get(error.reason, 400)
                content = _page("Not recorded", f"<h1>Not recorded</h1><p>{escape(str(error))}</p>"
                                "<p>Ask in your chat for a new link if this keeps happening.</p>")
                if record is not None and error.reason not in STATUS:
                    decided = signoff._decision_for(state, record["request_id"])
                    content = render(record, material, decided,
                                     signoff.form_token(state, record["request_id"], record["sha256"]), str(error))
                self.send(status, content, "text/html", error.reason)
            except PermissionError as error:
                self.send(403, _page("Not recorded", f"<h1>Not recorded</h1><p>{escape(str(error))}</p>"), "text/html",
                          "forbidden")
            except (LookupError, ValueError) as error:
                self.send(404 if isinstance(error, LookupError) else 400,
                          _page("Not found", f"<h1>Not available</h1><p>{escape(str(error))}</p>"), "text/html")
            except Exception:
                self.send(500, _page("Not recorded", "<h1>Something went wrong</h1><p>Nothing was recorded.</p>"),
                          "text/html")

        def form(self):
            values = parse_qs(self.body("application/x-www-form-urlencoded", 256 * 1024),
                              keep_blank_values=True, strict_parsing=True, max_num_fields=250)
            if any(len(value) != 1 for value in values.values()):
                raise ValueError("Invalid form.")
            return {name: value[0] for name, value in values.items()}

        def send(self, status, content, media_type, reason=None):
            # The reason header lets tests and the chat side read a refusal without parsing words.
            self._reason = reason
            super().send(status, content, media_type)

        def end_headers(self):
            if getattr(self, "_reason", None):
                self.send_header("X-Jarvis-Signoff-Reason", self._reason)
                self._reason = None
            super().end_headers()

    server = LocalHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="jarvis-signoff", daemon=True).start()
    return server


def _whole_file(state, record, material):
    from pathlib import Path
    from . import dataset_proposals, source_approvals
    if record["kind"] == "dataset":
        path = dataset_proposals._snapshot_file(state, record["subject_id"])
    elif record["kind"] == "source":
        path = Path(source_approvals.get_proposal(state, record["subject_id"])["path"])
    else:
        raise LookupError("This request has no file.")
    data = path.read_bytes()
    if _sha256(data).hexdigest() != material["file"]["sha256"]:
        raise Refused("stale_request", "The file changed.", subject=record["request_id"])
    return data.decode("utf-8")

"""The page of the research graph, in a real browser and a stand-in for the host. It does not prove that Claude, Codex or another client shows it.

The browser part needs Playwright and its chromium_headless_shell, both from the caches of this computer. Without the module, this file runs that part
once more through uv --offline. Nothing is downloaded.
"""
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.graph_view_host import data  # noqa: E402
from tests.graph_view_host.browser import CSP, PAGE, Browser, shell  # noqa: E402

READY = importlib.util.find_spec("playwright") is not None
IDEA, STUDY, OLD = "Turn of the month lifts", "training 1998", "first try"


class Source(unittest.TestCase):
    def test_nothing_in_the_page_can_turn_text_into_markup_or_reach_out(self):
        text = PAGE.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|DOMParser|createContextualFragment|\beval\(|new Function|setProperty|\.style\b|cssText")
        self.assertNotRegex(text, r"fetch\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|import\(|localStorage|sessionStorage|indexedDB|document\.cookie|window\.open|location\.")
        self.assertNotRegex(text, r"<a\b|<form|<iframe|<img|<link(?! rel=\"icon\" href=\"data:,\")|@import|<script src")
        self.assertEqual(set(re.findall(r"https?://[^\"' )]+", text)), {"http://www.w3.org/2000/svg"})

    def test_it_only_reads(self):
        text = PAGE.read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'method: "([^"]+)"', text)), {"ui/initialize", "ui/notifications/initialized", "ui/notifications/size-changed", "notifications/message"})
        self.assertNotRegex(text, r"tools/call|ui/message|ui/open-link|ui/update-model-context")
        self.assertNotIn("Math.random", text)

    @unittest.skipIf(READY, "The browser part runs below.")
    def test_browser_part_with_the_playwright_of_this_computer(self):
        if not shell():
            self.skipTest("There is no chromium_headless_shell on this computer.")
        run = ["uv", "run", "--offline", "--no-project", "--python", sys.executable, "--with", "playwright==1.66.0", "python", "-B"]
        settings = {"cwd": PAGE.parents[1], "stdin": subprocess.DEVNULL, "capture_output": True, "text": True, "encoding": "utf-8", "env": os.environ | {"PYTHONUTF8": "1"}}
        if subprocess.run([*run, "-c", "import playwright"], timeout=120, **settings).returncode:
            self.skipTest("Playwright 1.66.0 is not in the cache of uv.")
        done = subprocess.run([*run, str(Path(__file__).resolve()), "Page"], timeout=400, **settings)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("skipped", done.stderr)
        self.assertNotIn("Ran 0 tests", done.stderr)


@unittest.skipUnless(READY and shell(), "Playwright or its browser is missing.")
class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.browser = Browser()
        cls.addClassCleanup(cls.browser.close)

    def open(self, payload=None, **more):
        view = self.browser.open(payload, **more)
        self.addCleanup(view.close)
        view.settle()
        self.addCleanup(lambda: self.assertEqual(view.problems, []))
        return view

    def same(self, one, two):
        self.assertEqual(one.keys(), two.keys())
        for key in one:
            self.assertAlmostEqual(one[key][0], two[key][0], places=6)
            self.assertAlmostEqual(one[key][1], two[key][1], places=6)

    # ---- What is shown

    def test_the_text_lists_hold_every_record_and_connection(self):
        answer = data.small()
        view = self.open(answer)
        records, lines = view.text(".lists .panel:nth-child(1)"), view.text(".lists .panel:nth-child(2)")
        for node in answer["graph"]["nodes"]:
            self.assertIn(node["label"], records)
            self.assertIn(node["id"], records)
        self.assertEqual(view.frame.locator(".lists .panel:nth-child(2) .row").count(), len(answer["graph"]["edges"]))
        for edge in answer["graph"]["edges"]:
            self.assertIn(edge["relation"].replace("_", " "), lines)
        self.assertEqual(view.frame.locator(".node").count(), len(answer["graph"]["nodes"]) + 1)  # and the end that is gone
        self.assertIn("study:run-044: the record cannot be read", view.text())
        self.assertIn("one end is not in this answer", lines)

    def test_findings_of_a_search_are_no_records(self):
        mind, idea = "discovery:" + "a" * 32 + "/", data.node("idea:gap", "idea", "Opening gap")
        nodes = [idea, data.node(mind + "B1", "belief", "Claim B1 (not supported): “x”"), data.node(mind + "D1", "dataset", "Dataset D1"), data.node(mind + "T1", "trial", "Trial T1")]
        view = self.open(data.answer(nodes, [data.edge(mind + "B1", "rests_on", mind + "T1", "computed"), data.edge(mind + "T1", "uses_data", mind + "D1", "computed")]))
        shown = view.text()
        for words in ("1 record, 3 findings from invented data", "Records, notes and findings from invented data as text", "Claim from a search", "Invented data", "Trial in invented data"):
            self.assertIn(words, shown)
        self.assertIn("from a search in invented data, not checked by Jarvis", shown)
        self.assertNotIn("4 records", shown)

    def test_states_and_personal_are_recognisable_without_colour(self):
        view = self.open(data.small())
        look = lambda name: view.node(name).evaluate("""node => { const body = getComputedStyle(node.querySelector('.body'));
            return {dash: body.strokeDasharray, shape: node.querySelector('.body').getAttribute('d'), sign: (node.querySelector('.sign') || {getAttribute() {}}).getAttribute('d') || '', slash: Boolean(node.querySelector('.slash')), word: node.getAttribute('aria-label')}; }""")
        plain, old, held, broken = look(STUDY), look(OLD), look("Quiet weeks, training"), look("run-066")
        note, maybe = look("pension flows"), look("same cause")
        self.assertEqual((plain["dash"], plain["sign"], plain["slash"]), ("none", "", False))
        self.assertTrue(old["slash"])
        self.assertEqual(len({one["sign"] for one in (plain, old, held, broken, maybe)}), 5)
        for one in (old, held, broken, maybe):
            self.assertNotEqual(one["dash"], "none")
        self.assertNotEqual(note["shape"], plain["shape"])
        self.assertNotEqual(maybe["dash"], note["dash"])
        for one, word in ((old, "withdrawn"), (held, "suspended"), (broken, "damaged"), (maybe, "suggested"), (note, "Personal note")):
            self.assertIn(word, one["word"])
        pictured = view.frame.evaluate("() => [...document.querySelectorAll('#graph .word')].filter(one => one.closest('[visibility=visible]')).map(one => one.textContent)")
        for word in ("withdrawn", "suspended", "damaged", "suggested note", "personal note"):
            self.assertIn(word, pictured)
        self.assertEqual(view.frame.locator("#graph .strike").count(), 1)
        lines = view.frame.evaluate("() => ['.contradicts', '.opinion:not(.waiting)', '.opinion.waiting', '.computed'].map(name => { const css = getComputedStyle(document.querySelector('#graph .edge' + name)); return css.strokeDasharray + ' ' + css.strokeWidth; })")
        self.assertEqual(len(set(lines)), 4)
        self.assertEqual(view.frame.locator("#graph .not-equal").count(), 1)

    def test_details_of_a_record_and_the_call_as_text(self):
        view = self.open(data.small())
        view.node(STUDY).click()
        text = view.text("#details")
        for part in ("Turn of month, training 1998 to 2012", "Study, current", "May support one", "0.62", "4.1 percent a year", "study:run-101", 'jarvis_recall { "profile_id": "run-101" }', "7 connections"):
            self.assertIn(part, text)
        view.frame.locator("#details button", has_text="contradicts").click()
        text = view.text("#details")
        self.assertIn("Same idea, revision and partition. Sharpe 0.62 against -0.08.", text)
        self.assertIn("worked out now", text)
        view.frame.locator("#details button", has_text="Clear selection").click()
        self.assertIn("Select a record or a line", view.text("#details"))

    def test_a_withdrawn_record_and_an_opinion_say_that_they_support_nothing(self):
        view = self.open(data.small())
        view.node(OLD).click()
        self.assertIn("Cannot support a conclusion: Withdrawn on 2 November", view.text("#details"))
        view.node("holdout 2013").click()
        self.assertIn("where looks are counted", view.text("#details"))
        view.node("same cause").click()
        self.assertIn("nobody has confirmed", view.text("#details"))
        self.assertIn("no evidence and no permission", view.text("#details"))
        view.frame.locator(".lists .row", has_text="may explain").click()
        self.assertIn("This connection is an opinion", view.text("#details"))
        self.assertIn("still waits", view.text("#details"))
        view.node("study:run-gone").click()
        self.assertIn("Only a connection to this record is in the answer", view.text("#details"))

    def test_only_a_plain_yes_supports_a_conclusion(self):
        for value in (False, None, "yes", 1):
            answer = data.answer([data.node("study:a", "study", "One", supports_conclusions=value)], [])
            view = self.open(answer)
            view.node("One").click()
            self.assertIn("Cannot support a conclusion", view.text("#details"))

    def test_records_and_notes_are_counted_apart(self):
        view = self.open(data.answer([data.node("study:a", "study", "One calm"), data.node("study:b", "study", "Two"), data.node("memory:c", "memory", "A calm note")], []))
        self.assertIn("2 records, 1 note", view.text())
        self.assertIn("Records and notes as text (records: 2, notes: 1)", view.text())
        view.frame.fill("#search", "calm")
        self.assertIn("Records and notes as text (records: 1 of 2, notes: 1)", view.text())
        self.assertIn("1 record, 1 note and 0 connections found", view.text())

    # ---- Search, filters, selection

    def test_search_and_filters(self):
        view = self.open(data.small())
        view.frame.fill("#search", "CALENDAR")
        self.assertIn("Records and notes as text (records: 3 of 20, notes: 0 of 2)", view.text())
        self.assertIn("dim", view.node("US equity").get_attribute("class"))
        self.assertNotIn("dim", view.node("calendar_effect").get_attribute("class"))
        view.frame.press("#search", "Enter")
        self.assertEqual(view.frame.locator(".node.picked").count(), 1)
        view.frame.fill("#search", "nothing like this")
        self.assertIn("0 records and 0 connections found", view.text())
        view.frame.get_by_role("button", name="Show all").click()
        self.assertIn("Records and notes as text (records: 20, notes: 2)", view.text())
        view.frame.locator(".chip", has_text="Study").click()
        view.frame.locator(".chip", has_text="withdrawn").click()
        self.assertIn("Records and notes as text (records: 1 of 20, notes: 0 of 2)", view.text())
        self.assertTrue(view.node(OLD).is_visible())
        self.assertFalse(view.node(IDEA).is_visible())
        view.frame.locator(".chip", has_text="Study").click()
        view.frame.locator(".chip", has_text="Idea").click()
        self.assertIn("No record fits these filters.", view.text())

    def test_keyboard(self):
        view = self.open(data.small())
        self.assertEqual(view.frame.locator('.node[tabindex="0"]').count(), 1)
        view.frame.locator('.node[tabindex="0"]').focus()
        name = lambda: view.frame.evaluate("() => document.activeElement.getAttribute('aria-label')")
        first = name()
        view.page.keyboard.press("ArrowDown")
        self.assertNotEqual(name(), first)
        ring = view.frame.evaluate("() => getComputedStyle(document.activeElement.querySelector('.ring')).stroke")
        self.assertNotIn(ring, ("none", "rgba(0, 0, 0, 0)"))
        view.page.keyboard.press("Enter")
        self.assertEqual(view.frame.locator('.node[aria-pressed="true"]').count(), 1)
        self.assertIn("connections in this answer", view.text("#details"))
        before = view.spots()
        view.page.keyboard.press("Shift+ArrowRight")
        view.settle()
        self.assertEqual(sum(before[key] != place for key, place in view.spots().items()), 1)
        view.page.keyboard.press("Escape")
        self.assertEqual(view.frame.locator('.node[aria-pressed="true"]').count(), 0)
        seen = set()
        for key in ("ArrowUp", "ArrowLeft", "ArrowDown", "ArrowRight") * 12:
            view.page.keyboard.press(key)
            seen.add(name())
        self.assertGreater(len(seen), 5)
        self.assertEqual(view.frame.locator('.node[tabindex="0"]').count(), 1)

    def test_zoom_pan_and_drag(self):
        view = self.open(data.small())
        camera = lambda: view.frame.evaluate("() => ({...camera})")
        start = camera()
        view.frame.get_by_role("button", name="Zoom in").click()
        self.assertGreater(camera()["k"], start["k"])
        view.frame.get_by_role("button", name="Fit the picture").click()
        self.assertAlmostEqual(camera()["k"], start["k"])
        area, mouse = view.frame.locator("#graph").bounding_box(), view.page.mouse
        x, y = area["x"] + 20, area["y"] + 20
        mouse.move(x, y); mouse.down(); mouse.move(x + 30, y + 40, steps=4); mouse.up()
        view.settle()
        self.assertAlmostEqual(camera()["x"] - start["x"], 30, places=1)
        self.assertAlmostEqual(camera()["y"] - start["y"], 40, places=1)
        before = view.spots()
        spot = view.node(IDEA).bounding_box()
        x, y = spot["x"] + spot["width"] / 2, spot["y"] + spot["height"] / 2
        mouse.move(x, y); mouse.down(); mouse.move(x + 50, y, steps=5); mouse.up()
        view.settle()
        moved = {key: round((place[0] - before[key][0]) * start["k"]) for key, place in view.spots().items() if place != before[key]}
        self.assertEqual(moved, {"idea:turn-of-month": 50})
        self.assertEqual(view.frame.locator(".node.picked").count(), 0)  # a drag is no click
        view.frame.evaluate("() => document.activeElement.blur()")
        k = camera()["k"]
        mouse.wheel(0, -200); view.settle()
        self.assertEqual(camera()["k"], k)  # the wheel belongs to the page until the graph is used
        view.node(IDEA).click(); mouse.wheel(0, -100); view.settle()
        self.assertGreater(camera()["k"], k)

    def test_two_fingers_zoom(self):
        view = self.open(data.small(), width=380)
        change = view.frame.evaluate("""() => { const svg = document.getElementById('graph'), box = svg.getBoundingClientRect(), before = camera.k;
            const send = (type, id, x) => svg.dispatchEvent(new PointerEvent(type, {pointerId: id, clientX: box.left + x, clientY: box.top + 15, bubbles: true, pointerType: 'touch'}));
            send('pointerdown', 1, 100); send('pointerdown', 2, 150); send('pointermove', 2, 200); send('pointerup', 2, 200); send('pointerup', 1, 100); return camera.k / before; }""")
        self.assertAlmostEqual(change, 2)
        self.assertEqual(view.frame.locator(".node.picked").count(), 0)

    # ---- Layout

    def test_the_same_data_gives_the_same_picture_in_any_order(self):
        for answer in (data.small(), data.large()):
            first = self.open(answer).spots()
            other = json.loads(json.dumps(answer))
            random.Random(3).shuffle(other["graph"]["nodes"])
            random.Random(4).shuffle(other["graph"]["edges"])
            self.same(first, self.open(other).spots())

    def test_records_that_stay_keep_their_place_and_new_ones_get_a_free_one(self):
        answer = data.small()
        view = self.open(answer)
        view.node(STUDY).click()
        before = view.spots()
        new = json.loads(json.dumps(answer))
        new["graph"]["nodes"] = [node for node in new["graph"]["nodes"] if node["id"] != "study:run-070"] + [data.node("study:new", "study", "A new study"), data.node("idea:alone", "idea", "An idea without a study")]
        new["graph"]["edges"] = [edge for edge in new["graph"]["edges"] if "study:run-070" not in (edge["start"], edge["end"])] + [data.edge("idea:quiet-weeks", "tested_by", "study:new")]
        view.result(new)
        after = view.spots()
        self.same({key: place for key, place in before.items() if key != "study:run-070"}, {key: place for key, place in after.items() if key not in ("study:new", "idea:alone")})
        for name in ("study:new", "idea:alone"):
            self.assertGreater(min(((after[name][0] - x) ** 2 + (after[name][1] - y) ** 2) ** 0.5 for key, (x, y) in after.items() if key != name), 25)
        self.assertIn(STUDY, view.text("#details"))  # the selection stays too, and the keyboard
        self.assertIn(STUDY, view.frame.evaluate("() => document.activeElement.getAttribute('aria-label')"))

    def test_large_answer_is_ready_within_a_second_and_stays_fluid(self):
        answer = data.large()
        self.assertEqual((len(answer["graph"]["nodes"]), len(answer["graph"]["edges"])), (200, 600))
        view = self.open(data.small())
        took = view.frame.evaluate("""answer => { world = null; const start = performance.now(); result({structuredContent: answer}); document.body.getBoundingClientRect(); return performance.now() - start; }""", answer)
        self.assertLess(took, 1000)
        self.assertIn("190 records, 10 notes shown of 340 in all, and 600 connections. The rest was left out", view.text())
        self.assertEqual((view.frame.locator(".node").count(), view.frame.locator("#graph .edge").count()), (200, 600))
        steps = view.frame.evaluate("""() => { const steps = []; for (let at = 0; at < 30; at += 1) { const start = performance.now(); camera.k *= at % 2 ? 1.2 : 1 / 1.2; placeAll(); document.body.getBoundingClientRect(); steps.push(performance.now() - start); }
            const start = performance.now(); pick(world.drawn[3]); steps.push(performance.now() - start); return steps.sort((a, b) => a - b); }""")
        self.assertLess(steps[len(steps) // 2], 16)
        print(f"200 records and 600 lines: ready in {took:.0f} ms, a zoom step takes {steps[len(steps) // 2]:.1f} ms", file=sys.stderr)

    def test_it_fits_both_widths_in_both_themes(self):
        for width in (380, 1200):
            for theme in ("light", "dark"):
                for answer in (data.small(), data.large(), data.hostile()):
                    view = self.open(answer, width=width, theme=theme)
                    for _ in range(2):
                        found = view.frame.evaluate("""() => { const wide = document.documentElement.clientWidth; return [document.documentElement.scrollWidth - wide, document.body.scrollWidth - wide,
                            [...document.querySelectorAll('#app *')].filter(one => !one.closest('#graph') && !(one instanceof SVGElement) && one.getClientRects().length && one.getBoundingClientRect().right > wide + 1).length]; }""")
                        self.assertEqual(found, [0, 0, 0])
                        view.frame.locator(".lists .row").nth(1).click()  # and with long details
                    self.assertEqual(view.frame.evaluate("() => document.documentElement.dataset.theme"), theme)
                    view.close()  # Twelve open pages at once can stall the browser of a busy computer.

    def test_text_has_enough_contrast(self):
        for theme in ("light", "dark"):
            low = self.open(data.small(), theme=theme).frame.evaluate("""() => { const css = getComputedStyle(document.documentElement), get = name => css.getPropertyValue(name).trim();
                const light = hex => [1, 3, 5].map(at => parseInt(hex.slice(at, at + 2), 16) / 255).map(one => one <= .03928 ? one / 12.92 : ((one + .055) / 1.055) ** 2.4).reduce((sum, one, at) => sum + one * [.2126, .7152, .0722][at], 0);
                const ratio = (a, b) => { const [x, y] = [light(get(a)), light(get(b))].sort((p, q) => q - p); return (x + .05) / (y + .05); };
                return {text: Math.min(...['--ink', '--muted', '--bad'].flatMap(a => ['--bg', '--paper', '--soft'].map(b => ratio(a, b)))), signs: Math.min(...['--idea', '--evidence', '--trial', '--judgement', '--personal', '--bad', '--accent'].map(a => ratio(a, '--paper')))}; }""")
            self.assertGreater(low["text"], 4.5)
            self.assertGreater(low["signs"], 3)

    # ---- Answers without a graph, and the host

    def test_messages_for_empty_error_and_temporary(self):
        view = self.open(data.answer([], []), state="empty")
        self.assertIn("No records in this answer.", view.text())
        view.result(data.answer([], [], graph=None))
        self.assertIn("This answer holds no graph.", view.text())
        view.result(data.small() | {"mode": "temporary"})
        self.assertIn("Temporary mode: personal notes are neither read nor saved, in any chat or client, until the mode is changed", view.text())
        self.assertGreater(view.frame.locator(".node").count(), 5)
        view.result(data.answer([], [], mode="temporary"))
        self.assertIn("Temporary mode", view.text())
        self.assertIn("No records", view.text())
        view.result(data.answer([], [], graph=None, error={"code": "storage_unavailable", "message": "The records could not be read."}))
        self.assertIn("The records could not be read.", view.text())
        self.assertIn("storage_unavailable", view.text())

    def test_after_an_error_or_the_end_no_earlier_record_stays_in_the_page(self):
        for method, params in (("ui/notifications/tool-result", {"isError": True, "content": [{"type": "text", "text": "It failed."}]}), ("ui/notifications/tool-cancelled", {"reason": "stopped"}), ("ui/notifications/tool-result", {"content": [{"type": "text", "text": "just words"}]})):
            view = self.open(data.small())
            view.notify(method, params)
            self.assertNotIn("pension", view.frame.evaluate("() => document.body.querySelector('#app').outerHTML"))
        view = self.open(data.small())
        view.page.evaluate("() => window.__mcpHost.post({jsonrpc: '2.0', id: 91, method: 'ui/resource-teardown', params: {}})")
        view.wait("teardown")
        self.assertNotIn("pension", view.frame.evaluate("() => document.body.querySelector('#app').outerHTML"))
        self.assertIn(91, [message.get("id") for message in view.page.evaluate("() => window.__mcpHost.fromView()")])

    def test_error_of_the_host_a_silent_host_and_a_change_of_theme(self):
        self.assertIn("synthetic tool failure", self.open(None, mode="error", state="error").text())
        answer = data.answer([], [], graph=None, error={"code": "switched_off", "message": "The graph is switched off here."})
        self.assertIn("The graph is switched off here.", self.open(answer, mode="error", state="error").text())
        self.assertIn("has not returned a result yet", self.open(None, mode="silent", state="timeout").text())
        view = self.open(data.small())
        view.notify("ui/notifications/host-context-changed", {"theme": "dark"})
        self.assertEqual(view.frame.evaluate("() => getComputedStyle(document.body).backgroundColor"), "rgb(17, 24, 39)")

    def test_another_frame_cannot_send_an_answer(self):
        view = self.open(data.small())
        view.page.evaluate("() => window.__mcpHost.foreign({jsonrpc: '2.0', method: 'ui/notifications/tool-cancelled', params: {}})")
        view.page.wait_for_function("() => window.__mcpHost.sequence().includes('attacker->host:foreignRelayed')")
        view.settle()
        self.assertGreater(view.frame.locator(".node").count(), 5)

    def test_it_reads_the_text_block_when_the_host_drops_structured_content(self):
        view = self.open(data.answer([], []), state="empty")
        view.notify("ui/notifications/tool-result", {"content": [{"type": "text", "text": json.dumps(data.small())}]})
        self.assertIn("20 records, 2 notes and 28 connections", view.text())

    # ---- Hostile and broken data

    def test_hostile_texts_stay_text(self):
        for width in (380, 1200):
            view = self.open(data.hostile(), width=width)
            before = view.frame.evaluate("() => document.querySelectorAll('style, script, link, meta').length")
            rows = view.frame.locator(".lists .row")
            for at in range(rows.count()):
                rows.nth(at).click()
            view.frame.fill("#search", data.HOSTILE[0])
            found = view.frame.evaluate("""() => { const ids = new Set(), bad = []; for (const one of document.querySelectorAll('#app, #app *')) {
                    if (!/^(div|p|h1|h2|h3|ul|li|dl|dt|dd|span|small|code|section|button|input|details|summary|svg|g|path|circle|text|tspan|title)$/.test(one.localName)) bad.push(one.localName);
                    for (const attribute of one.attributes) { if (/^on|^style$|^href$|^src$|^xlink|^action$|^srcdoc$/.test(attribute.name)) bad.push(attribute.name);
                        if (/url\\(|JARVIS_PROBE|example\\.com/.test(attribute.value) && attribute.name !== 'aria-label') bad.push(attribute.name + '=' + attribute.value); }
                    if (one.id) { if (ids.has(one.id)) bad.push('twice ' + one.id); ids.add(one.id); } }
                return {bad, ids: [...ids].sort(), probe: window.__JARVIS_PROBE__ || null, polluted: Object.keys(Object.prototype), sheets: document.querySelectorAll('style, script, link, meta').length}; }""")
            self.assertEqual(found, {"bad": [], "ids": ["app", "details", "graph", "host-status", "search"], "probe": None, "polluted": [], "sheets": before})
            self.assertEqual({url.rsplit("/", 1)[1] for url in view.requests if url.startswith("http")}, {"host", "view"})
            self.assertIn("<img src=x onerror=", view.text())
            self.assertNotIn("\u202e", view.text())
            self.assertEqual(view.page.evaluate("() => window.__mcpHost.calls()"), [])

    def test_broken_shapes_do_not_hide_the_rest(self):
        good = data.node("idea:good", "idea", "The good one")
        bad = [None, 7, "text", [], {}, {"id": 5}, {"id": "", "kind": "idea"}, good, {"id": "study:bare"}, {"id": "study:odd", "kind": {"a": 1}, "label": ["x"], "state": 4, "numbers": "no", "source": "no", "by": [[[[[[1]]]]]]}]
        lines = [None, {"id": "x"}, {"id": "e", "start": "idea:good", "end": 3}, data.edge("idea:good", None, "study:bare", None, id="ok", at=None), data.edge("study:odd", "x", "study:odd", "record", id="loop", detail={"a": [1, {"b": 2}]})]
        view = self.open(data.answer([good, *bad], lines, missing="not a list", note={"a": 1}, graph={"nodes": [good, *bad], "edges": lines, "total": "many", "truncated": "yes"}))
        self.assertIn("The good one", view.text())
        self.assertIn("3 records and 2 connections", view.text())
        self.assertIn("11 entries of this answer could not be read", view.text())
        for name in ("The good one", "study:bare", "Record: x"):
            view.node(name).click()
        view.page.evaluate("""() => { const loop = {id: 'idea:loop', kind: 'idea', label: 'Round'}; loop.source = {tool: 'jarvis_recall', arguments: loop}; loop.odd = loop;
            window.__mcpHost.post({jsonrpc: '2.0', method: 'ui/notifications/tool-result', params: {structuredContent: {graph: {nodes: [loop], edges: []}}}}); }""")
        view.settle()
        view.node("Round").click()
        self.assertIn("The call cannot be shown.", view.text("#details"))

    def test_more_than_the_picture_can_hold_is_said_and_listed(self):
        answer = data.large(700, 900)
        view = self.open(answer)
        self.assertIn("The picture holds the first 400 entries", view.text())
        self.assertEqual(view.frame.locator(".lists .panel:nth-child(1) .row").count(), 700)
        view.frame.locator(".lists .row", has_text="study:650").click()
        self.assertIn("study:650", view.text("#details"))

    def test_no_action_buttons(self):
        view = self.open(data.small())
        view.node("same cause").click()
        names = view.frame.evaluate("() => [...document.querySelectorAll('button:not(.row)')].map(one => (one.getAttribute('aria-label') || one.textContent).toLowerCase())")
        self.assertEqual([name for name in names if re.match(r"(approve|confirm|dismiss|forget|delete|save|run|open|send|correct)\b", name)], [])
        self.assertIn("connect-src 'none'", CSP)


if __name__ == "__main__":
    unittest.main()

"""Made-up answers of `jarvis_graph_view`, in the envelope of M3-DESIGN.md. Nothing here comes from real records."""
import hashlib
import json

PROBE = "window.__JARVIS_PROBE__=1"
HOSTILE = [
    f'<img src=x onerror="{PROBE}">', f'"><script>{PROBE}</script>', f"javascript:{PROBE}", f"' onfocus='{PROBE}' autofocus='", f'<svg/onload="{PROBE}">',
    "url(#x);}body{display:none}", "</style><style>*{display:none}</style>", "[a link](https://example.com/steal)", "https://example.com/steal", "\u202egnp.exe\u202c <b>bold</b>",
    "__proto__", "constructor", "W" * 700, "語" * 300, "\U0001f600" * 90, "line one\nline two\x00\x07", "&lt;b&gt;", "${7*7} {{7*7}}",
]


def digest(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32]


def node(id, kind, label, state="current", **more):
    study = kind == "study" and state == "current"
    found = {"id": id, "kind": kind, "label": label, "text": label + ".", "at": "2026-11-03T09:30:00Z", "market": "us-equity", "state": state, "evidence": "recorded" if kind == "study" else "none",
             "supports_conclusions": study, "why_not": None if study else f"The record is {state}." if state != "current" else "Only a study can support a conclusion.", "numbers": None,
             "source": {"tool": "jarvis_recall", "arguments": {"profile_id": id.split(":", 1)[-1]}}, "by": "Jarvis"}
    return found | more


def edge(start, relation, end, basis="record", **more):
    return {"id": "edge:" + digest(start, relation, end, basis), "start": start, "end": end, "relation": relation, "basis": basis, "at": "2026-11-04", "state": "current", "source": None, "by": "Jarvis" if basis in ("record", "computed") else basis, "detail": None} | more


def answer(nodes, edges, **more):
    return {"contract": "jarvis.memory/1", "build": "test", "binding": {"owner": "test", "workspace": "test"}, "mode": "suggest", "operation": None,
            "graph": {"nodes": nodes, "edges": edges, "total": len(nodes), "shown": len(nodes), "truncated": False}, "item": None, "items": None, "settings": None, "layout": None, "gaps": None, "missing": [], "error": None,
            "note": "Records are quoted, not verified again. Use jarvis_recall for the full check."} | more


def small():
    """One idea family with every state, kind and basis."""
    nodes = [
        node("idea:turn-of-month", "idea", "Turn of the month lifts index returns", text="Do equity indices earn more in the four days around the end of a month, after costs?"),
        node("idea:quiet-weeks", "idea", "Quiet weeks before earnings pay a premium", "paused"),
        node("study:run-101", "study", "Turn of month, training 1998 to 2012", numbers=[{"name": "sharpe", "value": 0.62, "unit": None}, {"name": "net_return", "value": 4.1, "unit": "percent_a_year"}]),
        node("study:run-102", "study", "Turn of month, training again with costs", numbers=[{"name": "sharpe", "value": -0.08, "unit": None}]),
        node("study:run-103", "study", "Turn of month, holdout 2013 to 2020", why_not=None, text="A holdout result exists. Open it with jarvis_recall, where looks are counted."),
        node("study:run-088", "study", "Turn of month, first try", "withdrawn", why_not="Withdrawn on 2 November: the prices were not adjusted for splits."),
        node("study:run-090", "study", "Quiet weeks, training", "suspended", why_not="The dataset is under review."),
        node("study:run-070", "study", "Quiet weeks with the old calendar", "outdated"),
        node("study:run-066", "study", "run-066", "damaged", evidence="unverified", why_not="The stored hash does not fit the record."),
        node("study:run-095", "study", "Quiet weeks, second training", "not_in_good_standing"),
        node("dataset:spx-daily", "dataset", "S&P 500 daily, split adjusted"), node("dataset:spx-raw", "dataset", "S&P 500 daily, raw", "superseded"),
        node("method:calendar_effect", "method", "calendar_effect"), node("market:us-equity", "market", "US equity"),
        node("decision:run-101", "decision", "Approved: training study", by={"client": "claude", "model": "opus"}), node("conclusion:" + digest("c1"), "conclusion", "The effect does not survive costs"),
        node("lesson:adjust-first", "lesson", "Check split adjustment before the first run"), node("job:tom-search", "job", "Search of 12 calendar formulas"),
        node("experiment:tom-search/4", "experiment", "Attempt 4: last 3 days", evidence="exploratory", numbers=[{"name": "rank_ic", "value": 0.021, "unit": None}]), node("formula:" + digest("f"), "formula", "mean(ret, 3) * month_end"),
        node("note:" + digest("n1"), "memory", "Does the effect depend on pension flows?", "active", text="Does the effect depend on pension flows?", said_by="person", reported_by={"client": "claude", "model": "opus"}, evidence="none", source={"tool": "jarvis_list_memory", "arguments": {}}),
        node("memory:" + digest("n2"), "memory", "Maybe the same cause as the quarter end effect", "suggested", said_by="model", evidence="none", source={"tool": "jarvis_list_memory", "arguments": {}}),
    ]
    note, idea = nodes[20]["id"], "idea:turn-of-month"
    edges = [edge(idea, "tested_by", f"study:run-{n}") for n in (101, 102, 103, "088")] + [edge("idea:quiet-weeks", "tested_by", f"study:run-0{n}") for n in (90, 70, 66, 95)] + [
        edge("study:run-103", "holdout_of", "study:run-101"), edge("study:run-101", "contradicts", "study:run-102", "computed", detail="Same idea, revision and partition. Sharpe 0.62 against -0.08."),
        edge("study:run-102", "repeats", "study:run-101", "computed"), edge("study:run-101", "uses_data", "dataset:spx-daily"), edge("study:run-102", "uses_data", "dataset:spx-daily"), edge("study:run-088", "uses_data", "dataset:spx-raw"),
        edge("study:run-090", "uses_data", "dataset:spx-daily"), edge("study:run-101", "uses_method", "method:calendar_effect"), edge("study:run-088", "uses_method", "method:calendar_effect"), edge(idea, "in_market", "market:us-equity"),
        edge("idea:quiet-weeks", "in_market", "market:us-equity"), edge("study:run-101", "decided_by", "decision:run-101"), edge("study:run-102", "concluded", nodes[15]["id"]), edge("lesson:adjust-first", "learned_from", "study:run-088"),
        edge(idea, "tried", "job:tom-search"), edge("job:tom-search", "tried", "experiment:tom-search/4"), edge("experiment:tom-search/4", "uses_formula", nodes[19]["id"]),
        edge(note, "question_about", idea, "person", detail="Noted while reading the holdout."), edge(nodes[21]["id"], "may_explain", idea, "model", state="suggested"), edge(note, "related_to", "study:run-gone", "person", detail="The record is gone."),
    ]
    return answer(nodes, edges, missing=["study:run-044: the record cannot be read"])


def large(total=200, lines=600, seed=7):
    """`total` nodes and exactly `lines` edges, shaped like real work: ideas with studies that share datasets, methods and markets."""
    state = seed

    def roll(limit):
        nonlocal state
        state = (state * 1103515245 + 12345) % 2**31
        return (state >> 8) % limit
    words = "carry momentum value month volume spread hedge calendar vix credit quality skew turnover earnings gap seasonal".split()
    kinds = ["idea"] * 22 + ["dataset"] * 10 + ["method"] * 8 + ["market"] * 5 + ["lesson"] * 12 + ["conclusion"] * 18 + ["memory"] * 10
    nodes = []
    for at in range(total):
        kind = kinds[at] if at < len(kinds) else "study"
        status = ["current"] * 7 + ["withdrawn", "superseded", "suspended"]
        nodes.append(node(f"{kind}:{at:03}", kind, f"{words[roll(16)]} {words[roll(16)]} {kind} {at}".capitalize(), ("suggested" if roll(3) == 0 else "active") if kind == "memory" else status[roll(10)]))
    by = {kind: [one["id"] for one in nodes if one["kind"] == kind] for kind in set(kinds) | {"study"}}
    edges = {}

    def join(one):
        if one["start"] != one["end"]:
            edges.setdefault(one["id"], one)
    for at, study in enumerate(by["study"]):
        idea = by["idea"][min(roll(22), roll(22))]
        join(edge(idea, "tested_by", study)); join(edge(study, "uses_data", by["dataset"][roll(10)])); join(edge(study, "uses_method", by["method"][roll(8)]))
        if at % 9 == 0:
            join(edge(study, "contradicts", by["study"][at - 1], "computed"))
    for one in by["idea"]:
        join(edge(one, "in_market", by["market"][roll(5)]))
    for kind, relation in (("lesson", "learned_from"), ("conclusion", "concluded")):
        for one in by[kind]:
            join(edge(one, relation, by["study"][roll(len(by["study"]))]))
    for one in by["memory"]:
        join(edge(one, "question_about", by["idea"][roll(22)], "person"))
    while len(edges) < lines:
        join(edge(by["study"][roll(len(by["study"]))], ["repeats", "uses_data", "holdout_of"][roll(3)], nodes[roll(total)]["id"], "computed"))
    return answer(nodes, list(edges.values())[:lines], graph={"nodes": nodes, "edges": list(edges.values())[:lines], "total": 340, "shown": total, "truncated": True})


def hostile():
    """The same bad texts in every field that the page reads."""
    nodes = [node(text, text if at % 3 else "study", text, text if at % 2 else "withdrawn", text=text, at=text, market=text, evidence=text, why_not=text, by={text: text}, numbers=[{"name": text, "value": text, "unit": text}],
                  source={"tool": text, "arguments": {text: text}}, **{"odd_" + text[:40]: [text, {text: text}]}) for at, text in enumerate(HOSTILE)]
    edges = [edge(HOSTILE[at - 1], text, HOSTILE[at], ["record", "person", "model", text][at % 4], id=text + str(at), detail=text, state=text, by=text, source={"tool": text, "arguments": text}) for at, text in enumerate(HOSTILE)]
    edges += [edge(HOSTILE[0], "repeats", HOSTILE[0], id="loop"), edge("absent " + HOSTILE[0], "related_to", HOSTILE[1], "person", id="gone")]
    return answer(nodes, edges, missing=HOSTILE, note=" ".join(HOSTILE))

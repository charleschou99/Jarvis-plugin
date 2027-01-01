"""Questions to one graph: what is there, what is beside it, how two things are connected, and what is missing.

Nothing here reads a file. ``service`` hands over the research graph and the person's items, both made for this one answer.
A person's link or note adds a node or an edge of its own and changes no other.
"""
from datetime import date, datetime, time, timedelta, timezone
from functools import cached_property
from hashlib import sha256
import json
import os
import re
import unicodedata

from kit.plan import unsaid

PERSONAL = {"related_to", "may_explain", "may_contradict", "question_about", "follow_up_of", "note_about"}
RECORDS = {"tested_by", "uses_data", "uses_method", "holdout_of", "decided_by", "concluded", "learned_from", "in_market", "tried", "uses_formula", "repeats", "contradicts"}
RELATIONS = RECORDS | PERSONAL
KINDS = ("idea", "study", "decision", "conclusion", "lesson", "dataset", "method", "market", "job", "experiment", "formula", "memory")
# Findings of a discovery agent. They exist only if the host names its folders: see ``discovery``.
FOUND_SETTING = "JARVIS_DISCOVERY_MINDS"
FOUND_KINDS = ("belief", "trial", "look", "observation", "question", "explanation", "discovery_run")
FOUND_RELATIONS = {"rests_on", "counts_for", "counts_against", "requires_new_evidence", "near_to", "noticed_in", "led_to", "calculated_as"}
LINKED = {"noticed_in", "led_to"}  # They say how one finding came from another. Any other connection says more.
STATES = ("current", "withdrawn", "suspended", "not_in_good_standing", "superseded", "outdated", "damaged", "paused", "suggested", "active")
INVENTED = "Its data is invented. It is a demonstration and says nothing about a real market."  # The first line of such a study's text, always by Jarvis.
EVIDENCE = ("recorded", "unverified", "exploratory", "none")
NODE = re.compile(r"(?:idea|study|decision|conclusion|lesson|dataset|method|market|job|experiment|formula|note|memory|review|edge|forgotten|discovery):\S.{0,250}", re.S)
HELD = {"withdrawn", "suspended", "not_in_good_standing"}
UNFINISHED = ("failed", "interrupted", "refused")
OPEN_FINDINGS = {"belief_unchecked": "A search in invented data ended with a claim worth looking at, and nobody has checked it further: {}.",
                 "belief_needs_evidence": "The data behind a claim from a search in invented data was withdrawn, so the claim needs new evidence: {}.",
                 "question_unanswered": "A search in invented data left a question without an answer: {}."}
OPINION = "A note or link of a person or a model is an opinion. It is never evidence."
TEXT, LABEL, EDGES, STEPS = 500, 200, 1000, 6
_LABELS = {"preference": "Preference", "correction": "Correction", "priority": "Priority", "excerpt": "Excerpt", "summary": "Summary", "question": "Question", "conversation": "Conversation excerpt"}


class QueryError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


FOUND_ORDER = {"belief": 1, "explanation": 2, "question": 2}


def cut(text, limit=TEXT):
    return text if not isinstance(text, str) or len(text) <= limit else text[:limit - 1] + "…"


def findings_named():
    """Whether the host names folders of a discovery agent."""
    return bool(os.environ.get(FOUND_SETTING, "").strip())


def moment(value):
    """A time as a number that sorts. Records without a usable time are the oldest."""
    try:
        found = datetime.fromisoformat(value)
        return (found if found.tzinfo else found.replace(tzinfo=timezone.utc)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return float("-inf")


def words(text):
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())


# ---------------------------------------------------------------- research and personal, side by side

def quote(text):
    """Somebody's words inside a sentence of Jarvis. They cannot close the quotation."""
    return "“" + str(text or "").replace("“", '"').replace("”", '"') + "”"


def written(item):
    """Whose words an item holds, if they are not simply the person's."""
    if item["kind"] == "conversation":
        return "An excerpt of a chat that a client gave to a daily review."
    if item["status"] != "active":
        return "Suggested by a model. The person has not confirmed it."
    if item["said_by"] != "model":
        return None
    return "Written by a model, confirmed by the person." if item.get("confirmed_by_person") else "Written by a model and saved without a question to the person."


def _personal(item):
    """One personal item as (node or None, edges)."""
    suggested, about, whose = item["status"] != "active", item.get("about") or [], written(item)
    by = {**(item.get("reported_by") or {}), "said_by": item["said_by"], "confirmed_by_person": bool(item.get("confirmed_by_person"))}
    at, basis, state = item.get("updated_at") or item.get("created_at"), "person" if item["said_by"] == "person" else "model", "suggested" if suggested else "active"
    source = {"tool": "jarvis_list_memory", "arguments": {}}

    def edge(name, start, end, relation, text=""):
        return {"id": name, "start": start, "end": end, "relation": relation, "basis": basis, "at": at, "state": state, "source": source, "by": by,
                "detail": " ".join(filter(None, [whose, text and f"Note: {quote(text)}"])) or None}
    if item["kind"] == "link":
        return None, [edge(item["item_id"], item["start"], item["end"], item["relation"], item.get("value") or "")]
    name, key = _LABELS.get(item["kind"], "Note"), item.get("key")
    label = (f"Suggested {name.lower()}" if suggested else name) + (f": {key}" if key and key != item["kind"] else "")
    node = {"id": item["item_id"], "kind": "memory", "label": label, "text": item.get("value"), "at": at, "market": None, "state": state, "evidence": "none",
            "supports_conclusions": False, "why_not": " ".join(filter(None, [whose, OPINION])), "numbers": None, "source": source, "by": by, "role": None, "outcome": None, "blind_check": None}
    relation = "question_about" if item["kind"] == "question" else "note_about"
    return node, [edge("edge:" + sha256(json.dumps([item["item_id"], relation, other]).encode()).hexdigest()[:32], item["item_id"], other, relation) for other in dict.fromkeys(about)]


def is_finding(name):
    """Whether an ID is a finding of a discovery agent."""
    return name.startswith("discovery:")


def _place(edge):
    """0 for what the records say, 1 for what the person said or confirmed, 2 for what only waits, 3 for all that touches a finding of a
    discovery agent. What has to be left out goes from the end."""
    return 3 if is_finding(edge["start"]) or is_finding(edge["end"]) else _opinion(edge)


def _opinion(edge):
    return 0 if edge["basis"] not in ("person", "model") else 2 if edge["state"] == "suggested" else 1


def _share(first, records, confirmed, waiting, limit):
    """Who gets the places: first what must not be missed. Of the rest at most a third for what the person said or confirmed and the records the others,
    except for places the other side does not need. Suggestions come only where room is left."""
    first = first[:limit]
    room = limit - len(first)
    confirmed = confirmed[:max(room // 3, room - len(records))]
    records = records[:room - len(confirmed)]
    return first, records, confirmed, waiting[:room - len(confirmed) - len(records)]


def _count(number, one, many=None):
    return f"{number} {one if number == 1 else many or one + 's'}"


class Graph:
    """All that one person may see now."""

    def __init__(self, research, items=()):
        self.nodes, self.edges = dict(research["nodes"]), dict(research["edges"])
        self.unsure = set(research.get("unsure", ())) & self.nodes.keys()  # Ideas that may be paused, because the note about it cannot be read.
        self.waiting = research.get("waiting")  # What is open among the findings of a discovery agent, or None if no folder of one is named.
        self.lost_conclusions = bool(research.get("lost_conclusions"))
        self.items = {item["item_id"]: item for item in items}
        for item in self.items.values():
            node, edges = _personal(item)
            # An ID that a record has already taken stays the record's.
            if node:
                self.nodes.setdefault(node["id"], node)
            for edge in edges:
                self.edges.setdefault(edge["id"], edge)

    @cached_property
    def near(self):
        """{node ID: [(neighbour ID, edge)]}"""
        found = {name: [] for name in self.nodes}
        for edge in self.edges.values():
            start, end = edge["start"], edge["end"]
            if start in found and end in found:
                found[start].append((end, edge))
                if start != end:
                    found[end].append((start, edge))
        return found

    @cached_property
    def loose(self):
        """{node ID: [edges whose other end is gone]}"""
        found = {}
        for edge in self.edges.values():
            ends = [name for name in (edge["start"], edge["end"]) if name in self.nodes]
            if len(ends) == 1 and edge["start"] != edge["end"]:
                found.setdefault(ends[0], []).append(edge)
        return found

    def allowed(self, plain, found):
        return plain if self.waiting is None else {*plain, *found}

    def order(self, name):
        node = self.nodes[name]
        # A run makes many looks and trials. They must not bury its claims, and none of it the research.
        return FOUND_ORDER.get(node["kind"], 3) if is_finding(name) else 0, -moment(node["at"]), name

    def place(self, name):
        """As ``_place``, for a node."""
        node = self.nodes[name]
        return 3 if is_finding(name) else 0 if node["kind"] != "memory" else 2 if node["state"] == "suggested" else 1

    def opposed(self, name):
        return [other for other, edge in self.near[name] if edge["relation"] == "contradicts"]

    def first(self, asked, names, limit, relations=None):
        """What must not be missed, out of ``names`` in their order: a pair that contradicts each other for each node asked for, one record
        not in good standing, further pairs, further records not in good standing. A pair comes with both ends or not at all."""
        asked = asked[:limit]
        place, picked = {name: at for at, name in enumerate([*asked, *names])}, dict.fromkeys(asked)
        bad, pairs = [name for name in names if self.nodes[name]["state"] in HELD], []
        if relations is None or "contradicts" in relations:
            pairs = sorted({tuple(sorted((name, other), key=place.get)) for name in place for other in self.opposed(name) if other in place}, key=lambda pair: (place[pair[0]], place[pair[1]]))

        def take(group):
            fits = len({*picked, *group}) <= limit
            if fits:
                picked.update(dict.fromkeys(group))
            return fits
        for name in asked:
            about = {name, *(other for other, edge in self.near[name] if not _place(edge))}
            own = [pair for pair in pairs if about & set(pair)]
            any(set(pair) <= picked.keys() for pair in own) or any(map(take, own))
        if not asked:
            any(map(take, pairs))
        for name in bad[:1]:
            take([name])
        for group in [*pairs, *([name] for name in bad)]:
            take(group)
        return list(picked)

    def shown_edge(self, edge, whole=False):
        gone = [end for end in ("start", "end") if edge[end] not in self.nodes]
        forgotten = [end for end in gone if edge[end].startswith("forgotten:")]
        lost = [end for end in gone if end not in forgotten]
        detail = " ".join(filter(None, [f"What was at its {' and '.join(forgotten)} was forgotten." if forgotten else None,
                                        f"Its {' and '.join(lost)} is gone or cannot be read now." if lost else None, edge["detail"]])) or None
        return {**edge, "detail": detail if whole else cut(detail)}

    def answer(self, names, among=None, relations=None, edges=None, places=None, elsewhere=True):
        """(these nodes with every edge among them and links of theirs whose other end is gone, what of ``among`` was left out)"""
        chosen, among, places = dict.fromkeys(names), dict.fromkeys(names if among is None else among), places or {}
        if edges is None:
            edges = {edge["id"]: edge for name in chosen for other, edge in self.near[name] if other in chosen}
            edges |= {edge["id"]: edge for name in chosen for edge in self.loose.get(name, ())}
            edges = [edge for edge in edges.values() if relations is None or edge["relation"] in relations]

        def order(edge):
            ends = [places.get(end, self.place(end)) for end in (edge["start"], edge["end"]) if end in self.nodes]
            return max([_place(edge), *ends]), edge["relation"] != "contradicts", edge["id"]
        edges = sorted(edges, key=order)
        nodes = [{**self.nodes[name], "label": cut(self.nodes[name]["label"], LABEL), "text": cut(self.nodes[name]["text"])} for name in chosen]
        # Not left out for lack of room, but the reader has to know of it.
        beyond = sum(any(other not in chosen and other not in among for other in self.opposed(name)) for name in chosen) if elsewhere else 0
        drawn = {frozenset((edge["start"], edge["end"])) for edge in edges[:EDGES] if edge["relation"] == "contradicts"}
        undrawn = len({frozenset((name, other)) for name in chosen for other in self.opposed(name) if other in chosen} - drawn) if elsewhere else 0
        left = self.left([name for name in among if name not in chosen], len(edges) - EDGES)
        more = f"{_count(beyond, 'study', 'studies')} shown here {'contradicts' if beyond == 1 else 'contradict'} another study that this answer does not hold: expand {'it' if beyond == 1 else 'them'}." if beyond else None
        if undrawn:
            more = " ".join(filter(None, [more, f"{_count(undrawn, 'pair')} of studies shown here {'contradicts' if undrawn == 1 else 'contradict'} each other without a connection being drawn: expand them."]))
        return ({"nodes": nodes, "edges": [self.shown_edge(edge) for edge in edges[:EDGES]], "total": len(among), "shown": len(nodes), "truncated": len(among) > len(nodes) or len(edges) > EDGES},
                " ".join(filter(None, [left, more])) or None)

    def left(self, names, edges=0):
        """What an answer leaves out, as counts: these sentences never hold an ID or a text."""
        records = [name for name in names if not self.place(name)]
        findings = sum(map(is_finding, names))
        personal = len(names) - len(records) - findings
        parts = [_count(len(records), "record") if records else None, _count(personal, "personal item") if personal else None,
                 _count(findings, "finding") + " of a search in invented data" if findings else None,
                 _count(edges, "connection") if edges > 0 else None]
        if not any(parts):
            return None
        disputed, bad = sum(bool(self.opposed(name)) for name in records), sum(self.nodes[name]["state"] in HELD for name in records)
        among = [f"{disputed} that {'contradicts' if disputed == 1 else 'contradict'} another study" if disputed else None, f"{bad} not in good standing" if bad else None]
        return f"Left out for lack of room: {', '.join(filter(None, parts))}{'. Among the records: ' + ' and '.join(filter(None, among)) if any(among) else ''}. Raise limit or narrow the question."


# ---------------------------------------------------------------- checking what was asked

def chosen(values, allowed, name):
    if values is None:
        return None
    if not isinstance(values, (list, tuple)) or not values or len(values) > 50 or any(not isinstance(value, str) or value not in allowed for value in values):
        raise QueryError("invalid_request", f"{name} takes a list of: {', '.join(sorted(allowed))}.")
    return set(values)


def whole(value, least, most, name):
    if type(value) is not int or not least <= value <= most:
        raise QueryError("invalid_request", f"{name} is a whole number from {least} to {most}.")
    return value


def node_id(value, name="id"):
    if not isinstance(value, str) or not NODE.fullmatch(value) or is_finding(value) and not findings_named():
        raise QueryError("invalid_request", f"{name} is an ID from an earlier answer, for example study:<run ID>.")
    return value


def day(value, name, last=False):
    if value is None:
        return None
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            found = datetime.combine(date.fromisoformat(value), time(), timezone.utc)
            return found.timestamp() + (timedelta(days=1).total_seconds() - 1e-3 if last else 0)
        datetime.fromisoformat(value)
    except (ValueError, OverflowError, OSError):
        raise QueryError("invalid_request", f"{name} is a date such as 2026-01-31.") from None
    return moment(value)


# ---------------------------------------------------------------- the questions

def search(graph, text="", kinds=None, market=None, since=None, until=None, states=None, evidence=None, limit=30):
    """Returns (graph answer, remark)."""
    if not isinstance(text, str) or len(text) > 500:
        raise QueryError("invalid_request", "text takes up to 500 characters.")
    if market is not None and (not isinstance(market, str) or not market.strip() or len(market) > 100):
        raise QueryError("invalid_request", "market is one market, for example crypto.")
    kinds, states, evidence = chosen(kinds, graph.allowed(KINDS, FOUND_KINDS), "kinds"), chosen(states, STATES, "states"), chosen(evidence, EVIDENCE, "evidence")
    if states and "not_in_good_standing" in states:  # Who asks for what is not in good standing means all of it.
        states = {*states, *HELD}
    first, last, limit = day(since, "since"), day(until, "until", last=True), whole(limit, 1, 200, "limit")
    market = market.strip().casefold().removeprefix("market:") if market else None
    wanted, exact = list(dict.fromkeys(words(text))), text.strip()
    if exact and not wanted:
        return graph.answer([])[0], "The search text has no word or number in it."
    # Records and personal items are ranked apart: (all of the words, some of them) of each.
    ranked, asked = {place: ([], []) for place in range(4)}, []
    for name, node in graph.nodes.items():
        if (kinds and node["kind"] not in kinds or states and node["state"] not in states or evidence and node["evidence"] not in evidence):
            continue
        if market:
            named = node["market"] if isinstance(node["market"], list) else [node["market"]]
            if market not in {str(one).casefold() for one in named if one} | ({name.removeprefix("market:")} if node["kind"] == "market" else set()):
                continue
        at = moment(node["at"]) if first is not None or last is not None else 0
        if first is not None and at < first or last is not None and (at > last or at == float("-inf")):
            continue
        if not wanted:
            ranked[graph.place(name)][0].append((0, *graph.order(name)))
            continue
        content = words(unsaid(f"{node['label'] or ''}\n{node['text'] or ''}"))
        # A number is no fragment of another number or of an ID.
        own = [part for part in words(name) if len(part) >= 8 or not part.isdecimal()]
        present, joined = {*content, *own}, " ".join(content)
        hits = sum(word in present for word in wanted)
        parts = sum(word in present or not word.isdecimal() and word in joined or len(word) >= 8 and any(part.startswith(word) for part in own) for word in wanted)
        if name == exact or name.partition(":")[2] == exact:
            asked.append(name)
            continue
        if parts:
            ranked[graph.place(name)][parts < len(wanted)].append((-hits, -parts, *graph.order(name)))
    every, some = ([[entry[-1] for entry in sorted(ranked[place][part])] for place in range(4)] for part in (0, 1))
    # Notes with only some of the words are shown only beside records that have no more than that.
    records, partly = every[0] or some[0], not every[0] and not asked
    parts = [records, *(every[place] or (some[place] if partly else []) for place in (1, 2, 3))]
    first = graph.first(asked, records, limit)
    kept = {name for part in _share(first, [name for name in records if name not in first], *parts[1:3], limit) for name in part}
    kept.update(parts[3][:limit - len(kept)])  # Findings of a discovery agent get what is left, however well they fit.
    shown = [name for names in (asked, *parts) for name in names if name in kept]  # In the order of the search.
    answer, left = graph.answer(shown, [*asked, *(name for names in parts for name in names)])
    remark = None
    if kinds is None and any(is_finding(name) and name not in kept for name in parts[3]):
        left = f"{left} With kinds, for example belief, you see findings alone."
    if partly and wanted and any(parts):
        remark = "No record has all the words. The records here have some of them." if records and any(every[1:]) else "No node has all the words. These have some of them." if not any(every[1:]) else None
    return answer, " ".join(filter(None, [remark, left])) or None


def expand(graph, ids, relations=None, depth=1, limit=60):
    """Returns (graph answer, IDs that do not exist, remark)."""
    if not isinstance(ids, (list, tuple)) or not 1 <= len(ids) <= 50:
        raise QueryError("invalid_request", "ids takes 1 to 50 IDs from earlier answers.")
    ids = list(dict.fromkeys(node_id(value, "Each of ids") for value in ids))
    relations, depth, limit = chosen(relations, graph.allowed(RELATIONS, FOUND_RELATIONS), "relations"), whole(depth, 1, 3, "depth"), whole(limit, 1, 200, "limit")
    known, unknown = [name for name in ids if name in graph.nodes], [name for name in ids if name not in graph.nodes]
    if not known:
        raise QueryError("unknown_id", "None of these IDs exists here now.")
    # First what the records alone reach, then what a confirmed opinion adds, then what a suggestion adds, then what findings of a discovery agent add.
    reached = {}
    for most in range(4):
        seen, layer = dict.fromkeys(known, 0), known
        for step in range(1, depth + 1):
            fresh = [other for name in layer for other, edge in graph.near[name] if _place(edge) <= most and (relations is None or edge["relation"] in relations)]
            layer = [name for name in dict.fromkeys(fresh) if name not in seen]
            seen.update(dict.fromkeys(layer, step))
        for name, step in seen.items():
            reached.setdefault(name, (max(most, graph.place(name)), step))

    def order(name):
        return reached[name][1], graph.nodes[name]["state"] not in HELD, *graph.order(name)
    parts = [[], [], [], []]
    for name in sorted((name for name in reached if name not in known), key=order):
        parts[reached[name][0]].append(name)
    first = graph.first(known, parts[0], limit, relations)
    shown = [name for part in _share(first, [name for name in parts[0] if name not in first], *parts[1:3], limit) for name in part]
    shown += parts[3][:limit - len(shown)]
    answer, left = graph.answer(shown, [*known, *(name for part in parts for name in part)], relations, places={name: 0 if name in known else place for name, (place, _) in reached.items()})
    return answer, unknown, left


def explain(graph, name, each=5):
    """Returns (explanation, graph answer, remark) of a node or an edge."""
    node_id(name)
    if name in graph.edges:
        edge = graph.edges[name]
        ends = [end for end in dict.fromkeys((edge["start"], edge["end"])) if end in graph.nodes]
        personal = edge["basis"] in ("person", "model")
        return {"id": name, "type": "edge", "node": None, "edge": graph.shown_edge(edge, whole=True), "source": edge["source"],
                "standing": {"state": edge["state"], "supports_conclusions": False,
                             "why_not": OPINION if personal else "An edge says how records belong together. It is not a result.",
                             "ends": [{"id": end, "state": graph.nodes[end]["state"] if end in graph.nodes else "gone"} for end in (edge["start"], edge["end"])]},
                "neighbours": []}, *graph.answer(ends, edges=[edge])
    if name not in graph.nodes:
        raise QueryError("unknown_id", "This ID does not exist here now.")
    node, groups = graph.nodes[name], {}
    for other, edge in graph.near[name]:
        groups.setdefault((edge["relation"], "out" if edge["start"] == name else "in", edge["basis"]), {}).setdefault(other, edge)
    neighbours, listed = [], [name]
    for (relation, direction, basis), others in sorted(groups.items(), key=lambda group: (all(map(is_finding, group[1])) and not is_finding(name), group[0][2] in ("person", "model"), group[0])):
        nearest = sorted(others, key=lambda other: (max(_place(others[other]), graph.place(other)), graph.nodes[other]["state"] not in HELD, *graph.order(other)))
        first = [] if basis in ("person", "model") else graph.first([], nearest, each)
        first = [*first, *(other for other in nearest if other not in first)][:each]
        listed += first
        states = {}
        for other in others:
            states[graph.nodes[other]["state"]] = states.get(graph.nodes[other]["state"], 0) + 1
        neighbours.append({"relation": relation, "direction": direction, "basis": basis, "count": len(others), "states": states, "ids": first})
    among = list(dict.fromkeys([name, *(other for others in groups.values() for other in others)]))
    around, remark = graph.answer(listed, among)
    remark = remark and remark.replace("Raise limit or narrow the question.", "jarvis_graph_expand shows more of them.")  # This tool has no limit.
    return {"id": name, "type": "node", "node": node, "edge": None, "source": node["source"],
            "standing": {key: node[key] for key in ("state", "evidence", "supports_conclusions", "why_not")},
            "neighbours": neighbours}, around, remark


def _hops(graph):
    """{node: {neighbour: (cost, edge)}} with the best edge of each pair: a record before a person's link, a confirmed one before a suggested one, and of the records a contradiction."""
    hops = {name: {} for name in graph.nodes}
    for edge in sorted(graph.edges.values(), key=lambda edge: (_place(edge), edge["relation"] != "contradicts", edge["relation"] in LINKED, edge["id"])):
        start, end = edge["start"], edge["end"]
        if start in hops and end in hops and start != end:
            # A step through a finding of a discovery agent costs as much as an opinion.
            best = ((int(_place(edge) > 0), int(_opinion(edge) > 1)), edge["id"])
            if end not in hops[start]:
                hops[start][end] = hops[end][start] = best
    return hops


def _distances(hops, end, steps, most):
    found, layer = {end: 0}, [end]
    for step in range(1, steps + 1):
        fresh = []
        for name in layer:
            for other, (cost, _) in hops[name].items():
                if other not in found and sum(cost) <= most:
                    found[other] = step
                    fresh.append(other)
        layer = fresh
    return found


def _shortest(hops, away, held, start, end, steps, closed=(), not_first=(), most=2, clean=False):
    """The best shortest way as IDs, or None. ``most`` is the last ``_place`` an edge may have. ``away`` are the least steps to the end, so hopeless ways are not followed."""
    layer, before, seen = {start: (0, 0, 0)}, {}, {start, *closed}
    for step in range(1, steps + 1):
        fresh = {}
        for name, (personal, suggested, bad) in layer.items():
            for other, ((is_personal, is_suggested), _) in hops[name].items():
                if (other in seen or away.get(other, 99) > steps - step or step == 1 and other in not_first or is_personal + is_suggested > most
                        or clean and other in held and other != end):
                    continue
                found = ((personal + is_personal, suggested + is_suggested, bad + (other in held)), name)
                if other not in fresh or found < fresh[other]:
                    fresh[other] = found
        before.update({name: found[1] for name, found in fresh.items()})
        if end in fresh:
            way = [end]
            while way[-1] != start:
                way.append(before[way[-1]])
            return way[::-1]
        layer = {name: found[0] for name, found in fresh.items()}
        seen.update(fresh)
    return None


def connect(graph, start, end, limit=3):
    """Returns (graph answer, chains, remark)."""
    start, end, limit = node_id(start, "start"), node_id(end, "end"), whole(limit, 1, 10, "limit")
    if start == end:
        raise QueryError("invalid_request", "Give two different IDs.")
    if start not in graph.nodes or end not in graph.nodes:
        raise QueryError("unknown_id", "At least one of the two IDs is not a node that exists here now.")
    hops, held = _hops(graph), {name for name, node in graph.nodes.items() if node["state"] in HELD}
    away = [_distances(hops, end, STEPS, most) for most in range(3)]
    # Findings of a discovery agent only fill places that are left, unless one of them was asked for.
    findings = set() if is_finding(start) or is_finding(end) else {name for name in graph.nodes if is_finding(name)}

    def cost(way):
        edges = [hops[one][other][0] for one, other in zip(way, way[1:])]
        return len(edges), sum(edge[0] for edge in edges), sum(edge[1] for edge in edges), sum(name in held for name in way), way

    def shortest(most=2, shut=findings, **more):
        return _shortest(hops, away[most], held, start, end, STEPS, closed=shut, most=most, **more)

    def best(most, shut=findings):
        """Yen's method: each next chain leaves an earlier one at some node."""
        ways, waiting = [way for way in [shortest(most, shut)] if way], {}
        while ways and len(ways) < limit:
            last = ways[-1]
            for at in range(len(last) - 1):
                root = last[:at + 1]
                taken = {way[at + 1] for way in ways if way[:at + 1] == root}
                room = sorted(cost(way) for way in waiting.values())[:limit - len(ways)]
                steps = room[-1][0] if len(room) == limit - len(ways) else STEPS
                rest = _shortest(hops, away[most], held, last[at], end, steps - at, closed=[*root[:-1], *shut], not_first=taken, most=most)
                if rest:
                    waiting[tuple(root[:-1] + rest)] = root[:-1] + rest
            if not waiting:
                break
            ways.append(waiting.pop(min(waiting, key=lambda key: cost(waiting[key]))))
        return ways
    records, confirmed, waiting = best(0), [way for way in best(1) if cost(way)[1]], [way for way in best(2) if cost(way)[2]]
    shown = _share([], records, confirmed, waiting, limit)[1:]
    # One chain of records without anything withdrawn is worth more than one more with it.
    clean, longer = shortest(0, clean=True), False
    if clean and clean not in shown[0]:
        if len(shown[0]) > 1:
            shown[0][-1] = clean
        else:
            longer = True
    room = limit - sum(map(len, shown))
    through = [way for way in best(2, ()) if findings & set(way)][:room] if findings and room else []
    ways = sorted((way for part in (*shown, through) for way in part), key=cost)

    def chain(way):
        steps = [graph.edges[hops[one][other][1]] for one, other in zip(way, way[1:])]
        personal = [edge for edge in steps if edge["basis"] in ("person", "model")]
        warnings = [f"nodes[{at}] is {graph.nodes[name]['state'].replace('_', ' ')} and supports nothing." for at, name in enumerate(way) if name in held]
        warnings += [f"nodes[{at}] is {graph.nodes[name]['state']}: do not rely on it." for at, name in enumerate(way) if graph.nodes[name]["state"] in ("damaged", "outdated", "superseded")]
        warnings += [f"nodes[{at}] is only a {graph.nodes[name]['kind'].replace('_', ' ')} that both sides have in common. That alone does not connect their subjects." for at, name in enumerate(way[1:-1], 1) if graph.nodes[name]["kind"] in ("method", "market") or is_finding(name) and graph.nodes[name]["kind"] in ("dataset", "discovery_run")]
        if any(map(is_finding, way)):
            warnings.append("This chain passes through findings of a search in invented data. It connects nothing about a real market.")
        warnings += [f"edges[{at}] is a contradiction: the two studies disagree." for at, edge in enumerate(steps) if edge["relation"] == "contradicts"]
        warnings += [f"edges[{at}] is " + ("only suggested and not confirmed." if edge["state"] == "suggested" else f"the opinion of a {edge['basis']}{', confirmed by the person' if edge['basis'] == 'model' and edge['by']['confirmed_by_person'] else ''}, not a record.")
                     for at, edge in enumerate(steps) if edge in personal]
        return {"nodes": way, "edges": [edge["id"] for edge in steps], "records_only": not personal and not any(map(is_finding, way)), "warnings": warnings}
    if not ways:
        found, more = graph.answer([start, end], edges=[])
        return found, [], " ".join(filter(None, [f"No chain of up to {STEPS} steps connects the two.", more]))
    # Not only what these chains use, but whether any chain does without it.
    remark = []
    if not records:
        remark.append(f"Records alone do not connect the two within {STEPS} steps: every chain needs a link or note of a person or a model, which is an opinion{', or a finding of a search in invented data' if any(is_finding(name) for way in ways for name in way) else ''}.")
    if ended := {start, end} & held:
        remark.append(f"{'Both ends are' if len(ended) == 2 else 'One of the two ends is'} withdrawn or suspended itself, so nothing supports it.")
    elif shortest(shut=() if through else findings, clean=True) is None:
        remark.append("Every chain has a withdrawn or suspended record in it, which supports nothing.")
    if longer:
        remark.append("A longer chain of records does without withdrawn records. Raise limit to see it.")
    if more := len(confirmed) + len(waiting) - len(shown[1]) - len(shown[2]):
        remark.append(f"{_count(more, 'chain')} through a link or note of a person or a model{' or a finding of a search in invented data' if any(map(is_finding, (start, end))) else ''} {'is' if more == 1 else 'are'} left out. Raise limit to see more.")
    chains, names = [chain(way) for way in ways], list(dict.fromkeys(name for way in ways for name in way))
    used = {name for found in chains for name in found["edges"]}
    found, more = graph.answer(names, edges=[graph.edges[name] for name in used])
    return found, chains, " ".join(filter(None, [*remark, more])) or None


# ---------------------------------------------------------------- what is missing

def _gap(kind, text, ids, tool, arguments=None):
    return {"kind": kind, "text": cut(text), "ids": ids, "tool": {"name": tool, "arguments": arguments or {}}}


def gaps(graph, judged=None, limit=30):
    """Returns (gaps, how many there are, remark). Each kind gets a place in turn, so that many of one kind do not hide the others.

    ``judged`` is {job node ID: outcome of the rule in lab/report.py} for jobs that have ended. Nothing here ever proposes to open a holdout."""
    whole(limit, 1, 200, "limit")
    nodes, near = graph.nodes, graph.near
    kinds, paused, unsure = {}, [], []

    def beside(name, relation, kind=None):
        return [other for other, edge in near[name] if edge["relation"] == relation and (kind is None or nodes[other]["kind"] == kind)]

    def add(at, kind, text, ids, tool, **arguments):
        invented = [(nodes[name]["text"] or "").startswith(INVENTED) for name in ids if name in nodes and nodes[name]["kind"] == "study"]
        if any(invented):  # In front, where nothing is cut.
            text = f"{'In' if all(invented) else 'Partly in'} invented data: {text}"
        kinds.setdefault(kind, []).append((-moment(at), ids, _gap(kind, text, ids, tool, arguments)))
    for name, node in nodes.items():
        kind, state, label = node["kind"], node["state"], quote(cut(node["label"], 120))
        if name in graph.unsure:
            unsure.append(name)
        elif kind == "idea" and state not in ("paused", "damaged", "superseded") and node["outcome"] != "refused":
            idea = name.partition(":")[2]
            every = beside(name, "tested_by", "study")
            old = {other for other, edge in near[name] if edge["relation"] == "tested_by" and edge["state"] == "outdated"}
            studies = [study for study in every if study not in old]
            good = [study for study in studies if nodes[study]["supports_conclusions"]]
            said = [(moment(nodes[other]["at"]), edge["detail"]) for study in studies for other, edge in near[study] if edge["relation"] == "concluded" and nodes[other]["state"] == "current"]
            waiting = [study for study in studies if (nodes[study]["role"], nodes[study]["outcome"], nodes[study]["state"]) == ("holdout", "ok", "current")
                       and not any(nodes[other]["state"] == "current" and moment(nodes[other]["at"]) >= moment(nodes[study]["at"]) for other in beside(study, "concluded"))]
            if waiting:
                add(node["at"], "holdout_without_conclusion", f"{'A holdout study' if len(waiting) == 1 else _count(len(waiting), 'holdout study', 'holdout studies')} of {label} {'has' if len(waiting) == 1 else 'have'} ended, and no conclusion {'that can be read ' if graph.lost_conclusions else ''}was recorded for {'it' if len(waiting) == 1 else 'them'}. {'One that cannot be read may be about it. ' if graph.lost_conclusions else ''}jarvis_recall opens {'it' if len(waiting) == 1 else 'them'}.", [name, *sorted(waiting, key=graph.order)[:5]], "jarvis_recall", profile_id=idea)
            # Without support: withdrawn, or its independent calculation did not agree and nobody accepted the result.
            held = [study for study in studies if nodes[study]["state"] in HELD]
            doubted = [study for study in studies if nodes[study]["state"] == "current" and nodes[study]["blind_check"] in ("disagreed", "reject_primary")]
            damaged = [study for study in studies if nodes[study]["state"] == "damaged"]
            if not studies:
                add(node["at"], "untested_idea", f"The present revision of {label} was never tested. An earlier one was, in {_count(len(every), 'study', 'studies')}." if every else f"{label} was never tested.",
                    [name, *every[:5]], "jarvis_get_profile", profile_id=idea)
            elif good and all(nodes[study]["role"] == "training" for study in good):
                if said and max(said)[1] == "unsupported":
                    continue
                add(node["at"], "training_only", f"{label} has a result in good standing on training data only. It is not validated.", [name, *good[:5]], "jarvis_assess_family", profile_id=idea)
            elif not good and (held or doubted or len(damaged) == len(studies)):
                why = [f"{len(held)} withdrawn or suspended" if held else None, f"{len(doubted)} without agreement of the independent calculation" if doubted else None, f"{len(damaged)} damaged" if damaged else None]
                add(node["at"], "withdrawn_support", f"Nothing in good standing supports {label}. Of its {_count(len(studies), 'study', 'studies')}: {', '.join(filter(None, why))}.", [name, *[*held, *doubted, *damaged][:5]], "jarvis_recall", profile_id=idea)
            # A study whose process died stays "running".
            elif any(nodes[study]["outcome"] in ("running", *UNFINISHED) for study in studies) and not any(nodes[study]["outcome"] == "ok" for study in studies):
                add(node["at"], "unfinished_attempt", f"No study of {label} ended with a result, and none was repeated with one.", [name, *studies[:5]], "jarvis_recall", profile_id=idea)
        elif kind == "idea" and state == "paused" and not any(edge["relation"] == "tested_by" and edge["state"] != "outdated" for _, edge in near[name]):
            paused.append(name)
        elif kind == "job" and (judged or {}).get(name) in ("no_candidate", "no_result"):
            add(node["at"], "job_without_candidate", f"The search {label} ended without a candidate. That is a normal result.", [name], "jarvis_research_report", job_id=name.partition(":")[2])
        elif kind == "job" and (judged or {}).get(name) == "report_needed":
            add(node["at"], "search_to_report", f"The search {label} ended, and an experiment passed on its research periods. Only the report compares it with the later periods.", [name],
                "jarvis_research_report", job_id=name.partition(":")[2])
        elif kind == "memory" and state == "suggested":
            add(node["at"], "suggestion_waiting", f"A suggestion waits for the person's decision: {label}.", [name], "jarvis_decide_memory", item_id=name)
        elif kind == "memory" and graph.items[name]["kind"] == "question":
            add(node["at"], "open_question", f"{'An open question of the person' if graph.items[name]['said_by'] == 'person' else 'An open question. ' + (written(graph.items[name]) or '')[:-1]}: {quote(cut(node['text'], 400))}", [name], "jarvis_graph_explain", id=name)
    failed = {}
    for name, node in nodes.items():
        if node["kind"] == "experiment" and node["outcome"] in ("ok", *UNFINISHED):
            for formula in beside(name, "uses_formula", "formula") or [name]:
                failed.setdefault(formula, []).append(name)
    for tries in failed.values():
        if not any(nodes[name]["outcome"] == "ok" for name in tries):
            newest = min(tries, key=graph.order)
            add(nodes[newest]["at"], "unfinished_attempt", f"{quote(cut(nodes[newest]['label'], 120))} gave no result and was not repeated with one.", [newest, *[name for name in tries if name != newest][:4]],
                "jarvis_research_status", job_id=newest.partition(":")[2].partition("/")[0])

    def settled(pair, at):
        """Whether a conclusion was drawn when both studies were there, and the conclusions in force do not oppose each other."""
        found = [(edge["detail"], nodes[other]["at"]) for name in pair for other, edge in near[name] if edge["relation"] == "concluded" and nodes[other]["state"] == "current"]
        said = {word for word, _ in found}
        return any(moment(time) >= moment(at) for _, time in found) and not ("unsupported" in said and said & {"promising", "validated"})

    def left_out(pair):
        """Whether every idea of these studies is paused, may be paused or is refused as outside finance."""
        ideas = {idea for name in pair for idea in beside(name, "tested_by", "idea")}
        return bool(ideas) and all(idea in graph.unsure or nodes[idea]["state"] == "paused" or nodes[idea]["outcome"] == "refused" for idea in ideas)
    disputes = {}
    for edge in graph.edges.values():
        pair = [edge["start"], edge["end"]]
        if edge["relation"] == "contradicts" and edge["basis"] == "computed" and edge["state"] == "current" and all(name in nodes for name in pair) and not left_out(pair) and not settled(pair, edge["at"]):
            disputes.setdefault(min(beside(pair[0], "tested_by", "idea"), default=pair[0]), []).append(edge)
        elif edge["id"] in graph.items and edge["state"] == "suggested":
            add(edge["at"], "suggestion_waiting", "A suggested link waits for the person's decision.", [edge["id"], *pair], "jarvis_decide_memory", item_id=edge["id"])
    for found in disputes.values():
        newest = max(found, key=lambda edge: (moment(edge["at"]), edge["id"]))
        pair = [newest["start"], newest["end"]]
        add(newest["at"], "open_contradiction", f"{f'{len(found)} pairs of studies' if len(found) > 1 else 'Two studies'} of one idea contradict each other and no later conclusion settles it. {'The newest: ' if len(found) > 1 else ''}{newest['detail'] or 'Their results differ.'}",
            pair, "jarvis_view_evidence", run_ids=[name.partition(":")[2] for name in pair])

    for kind, name in graph.waiting or ():
        # A question of a run says only its number, so its words are quoted.
        said = nodes[name]["text"] if nodes[name]["kind"] == "question" and nodes[name]["text"] else quote(nodes[name]["label"])
        add(nodes[name]["at"], kind, OPEN_FINDINGS[kind].format(cut(said, 300)), [name], "jarvis_graph_explain", id=name)

    def turns(names):
        queues = [[gap for *_, gap in sorted(kinds[name], key=lambda entry: entry[:2])] for name in names if name in kinds]
        return [queue[turn] for turn in range(max(map(len, queues), default=0)) for queue in queues if turn < len(queue)]
    first = ["open_contradiction", "withdrawn_support"]
    asked = turns(first), turns(sorted(set(kinds) - {*first, *OPEN_FINDINGS, "open_question", "suggestion_waiting"})), turns(["open_question"]), turns(["suggestion_waiting"])
    findings = turns(list(OPEN_FINDINGS))
    shown, total = [gap for part in _share(*asked, limit) for gap in part], sum(map(len, asked)) + len(findings)
    shown += findings[:limit - len(shown)]
    remark = None
    if total > len(shown):
        away = {name: len(entries) - sum(gap["kind"] == name for gap in shown) for name, entries in sorted(kinds.items())}
        remark = f"Left out for lack of room, {len(shown)} of {total} gaps are shown: {', '.join(f'{number} {name}' for name, number in away.items() if number)}."
    if paused:
        paused.sort(key=graph.order)
        remark = " ".join(filter(None, [remark, f"{_count(len(paused), 'idea', 'ideas')} whose present revision was never tested {'is' if len(paused) == 1 else 'are'} left out because the person paused {'it' if len(paused) == 1 else 'them'}: "
                                                f"{', '.join(paused[:5])}{', and more' if len(paused) > 5 else ''}."]))
    if unsure:
        unsure.sort(key=graph.order)
        remark = " ".join(filter(None, [remark, f"Nothing is proposed for {', '.join(unsure[:5])}{', and more' if len(unsure) > 5 else ''}, because a note that may have paused {'it' if len(unsure) == 1 else 'them'} cannot be read or names an idea that is not here."]))
    return shown, total, remark

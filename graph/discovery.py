"""What a discovery agent found in invented data, as nodes and edges beside the research records.

The agent writes one file, ``records/graph.json`` in its folder, the mind. This module only reads it, runs none of the agent's code and
writes nothing there. ``discovery_format`` holds the rules of the file. One wrong field refuses the whole file.
Nothing is read unless the person at the host names the folders in ``JARVIS_DISCOVERY_MINDS``.
"""
from collections import OrderedDict
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import threading
import time

from graph import discovery_format as form
from graph.query import FOUND_SETTING, cut, findings_named as configured, quote

SETTING, MOST_MINDS, PATIENCE = FOUND_SETTING, 8, 1.0
LINKS = (0xA000000C, 0xA0000003)  # The tags of a symbolic link and of a junction. Folders of OneDrive have other tags and are fine.
MODEST = {"supported": "worth_looking_at", "unsupported": "unsupported", "inconclusive": "inconclusive"}
WORDS = {"worth_looking_at": "worth looking at, not more", "plain_habit": "held in its tests, but only a plain habit of one column", "held_habit_unchecked": "held in its tests, not checked for being a plain habit",
         "tests_agree_so_far": "its tests agree so far", "unsupported": "not supported", "inconclusive": "inconclusive", None: "verdict not known now"}
WHY_NOT = {"belief": "A claim from a search in invented data. It says nothing about a real market and is no study.", "trial": "One of many tries in invented data.", "look": "A look compares many things, so chance finds patterns in it.",
           "observation": "An observation is a remark about invented data, not a result.", "question": "A question is not evidence.", "explanation": "An explanation is a guess, also when its tests agree so far.",
           "discovery_run": "A search is not a result.", "dataset": "Data is not a result."}
BEHIND = "Its text and numbers are not shown, because the agent has newer records that can change what they mean."
NOTE = ("Nodes whose ID begins with discovery: come from a program that searched invented data. They are claims and guesses about that data: no studies, no evidence about a market, and no approval.")
_kept, _lock = OrderedDict(), threading.Lock()


def read(owner, workspace):
    """(nodes, edges, what is open, what could not be read) of all minds of this person."""
    nodes, edges, waiting, missing, seen = {}, {}, [], [], set()
    until = time.monotonic() + PATIENCE  # For all folders together.
    places = [place.strip() for place in os.environ.get(SETTING, "").split(os.pathsep) if place.strip()]
    if len(places) > MOST_MINDS:
        missing.append(f"{SETTING} names more than {MOST_MINDS} folders. Only the first {MOST_MINDS} are read.")
    for number, place in enumerate(places[:MOST_MINDS], 1):
        which = f"The discovery findings in folder {number} of {SETTING}"
        try:
            made, newer = _mind(Path(place), owner, workspace, until)
        except form.Unfit as problem:
            missing.append(f"{which} are not shown. The file does not fit {form.CONTRACT}: {problem}")
            continue
        except (OSError, ValueError, RecursionError):
            missing.append(f"{which} cannot be read now.")
            continue
        if made is None or made["mind"] in seen:  # Another person's, or a copy.
            continue
        seen.add(made["mind"])
        if newer:
            missing.append(f"{which} are behind: the agent has {newer if newer < 1_000_000 else 'many'} newer record{'s' if newer > 1 else ''}. Its verdicts, texts and numbers are left out until it writes the file again.")
        _add(made, bool(newer), nodes, edges, waiting)
    return nodes, edges, waiting, missing


def _read(path):
    with open(path, "rb") as file:
        return file.read(form.MOST + 1)  # It can have grown since its size was looked at.


def _content(path, until):
    """Windows refuses a file for a moment while it is replaced."""
    while True:
        try:
            return _read(path)
        except PermissionError:
            if time.monotonic() > until:
                raise
            time.sleep(0.03)


def _mind(place, owner, workspace, until):
    """(the checked file, how many records are newer), or (None, 0) if it belongs to somebody else."""
    if not place.is_absolute() or str(place).startswith(("\\\\", "//")):
        raise OSError("not a folder on this computer")
    records = place / "records"
    file, head = records / "graph.json", records / "head.json"

    def safe(path, most=None):
        found = os.lstat(path)
        if stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) in LINKS or most and not stat.S_ISREG(found.st_mode):
            raise OSError("a link")
        if most and found.st_size > most:
            raise form.Unfit("The size of the file does not fit.")
    safe(place)
    safe(records)
    safe(file, form.MOST)
    # Before the head: a file that is replaced in between is then behind, never wrongly fresh. And somebody else's file ends the reading here.
    made = _checked(_content(file, until), owner, workspace)
    if made is None:
        return None, 0
    safe(head, 10_000)
    known = form.head(json.loads(_content(head, until).decode("utf-8")), "head.json")
    return made, 0 if form.fresh(made, known) else known["count"] - made["ledger"]["count"]


def _checked(content, owner, workspace):
    key = sha256(content).digest()
    with _lock:
        made = _kept.get(key)
    if made is None:
        try:
            made = form.check(content)
        except form.Unfit:
            if _foreign(content, owner, workspace):
                return None
            raise
        with _lock:
            _kept[key] = made
            while len(_kept) > MOST_MINDS:
                _kept.popitem(last=False)
    return made if (made["owner"], made["workspace"]) == (owner, workspace) else None


def _foreign(content, owner, workspace):
    """Whether a file that does not fit names somebody else. Then this person does not learn that it exists."""
    try:
        made = json.loads(content.decode("utf-8")) if len(content) <= form.MOST else None
    except (ValueError, RecursionError):
        return False
    return isinstance(made, dict) and any(isinstance(made.get(name), str) and made[name] != mine for name, mine in (("owner", owner), ("workspace", workspace)))


def _verdict(node, behind):
    if behind or node["verdict"] is None:
        return None
    if node["verdict"] == "supported":
        if node["kind"] == "explanation":
            return "tests_agree_so_far"
        return "held_habit_unchecked" if node["plain"] is None else "plain_habit" if node["plain"] >= 0.5 else "worth_looking_at"
    return MODEST[node["verdict"]]


def _writer(by):
    return {"said_by": by, "name": None, "client": None, "model": None, "confirmed_by_person": False}


NAMES = {"belief": "Claim", "trial": "Trial", "look": "Look", "observation": "Observation", "question": "Question", "explanation": "Explanation", "discovery_run": "Run", "dataset": "Dataset"}
AUTHORS = {"calculation": "The agent's program", "model": "A model", "person": "A person, says the agent's file,"}


def _told(by, words):
    """Everything in the file is quoted, also what its program wrote: Jarvis did not check it."""
    return f"{AUTHORS[by]} wrote: {quote(words)}" if words else ""


def _add(made, behind, nodes, edges, waiting):
    prefix = f"discovery:{made['mind']}/"
    for node in made["nodes"]:
        name, kind, state = prefix + node["id"], node["kind"], node["state"]
        verdict = _verdict(node, behind)
        # What a model or person asked or noticed stays. All else can tell how a test came out, and that may not hold any more.
        hidden = behind and not (kind in ("question", "observation") and node["by"] != "calculation")
        label, text = node["label"], BEHIND if hidden else _told(node["by"], node["text"])
        plain = label.rpartition(" ")[2] == node["id"]  # Only a name, such as "Trial T12".
        if plain and kind in ("question", "observation", "explanation", "trial") and node["text"] and not hidden:
            label, plain = cut(" ".join(node["text"].split()), 160), False  # A number alone tells a reader nothing.
        label = f"{NAMES[kind]} {node['id']}" + (f" of search {made['mind'][:6]}" if kind == "discovery_run" else " tested" if kind == "trial" and not plain else "") + (f" ({WORDS[verdict]})" if kind in ("belief", "explanation") else "") + ("" if plain else f": {quote(label)}")
        if state in ("withdrawn", "not_in_good_standing"):
            why = "Its data was withdrawn, so it supports nothing. " + WHY_NOT[kind]
        else:
            why = WHY_NOT[kind]
            if state == "outdated" and node["withdrawn_because"] and not hidden:
                text = f"{text}\nDropped. The reason in the file: {quote(node['withdrawn_because'])}".strip()
            state = "outdated" if behind else state
        nodes[name] = {"id": name, "kind": kind, "label": cut(label, 300), "text": text, "at": node["at"], "market": None, "state": state, "evidence": "exploratory" if kind in ("belief", "trial") else "none",
                       "supports_conclusions": False, "why_not": why, "numbers": None if hidden else node["numbers"], "source": {"tool": "jarvis_graph_explain", "arguments": {"id": name}}, "by": _writer(node["by"]),
                       "role": None, "outcome": node["outcome"], "blind_check": None, "verdict": verdict}

    def edge(start, relation, end, by, at=None, detail=None):
        key = "edge:" + sha256(json.dumps([start, relation, end, made["mind"]]).encode()).hexdigest()[:32]
        edges[key] = {"id": key, "start": start, "end": end, "relation": relation, "basis": "computed" if by == "calculation" else by, "at": at, "state": "outdated" if behind else "current",
                      "source": {"tool": "jarvis_graph_explain", "arguments": {"id": start}}, "by": _writer(by), "detail": None if behind else _told(by, detail) or None}
    for link in made["edges"]:
        if not (behind and link["relation"] in ("counts_for", "counts_against", "requires_new_evidence")):
            edge(prefix + link["start"], link["relation"], prefix + link["end"], link["by"], link["at"], link["detail"])
    for node in made["nodes"]:
        if node["experiment"]:  # Drawn only if the person's own records hold it: ``join`` drops the others.
            edge(prefix + node["id"], "calculated_as", "experiment:" + node["experiment"], "calculation", node["at"])
    if not behind:
        for entry in made["open"]:
            node = nodes[prefix + entry["id"]]
            if node["state"] == "outdated" or entry["kind"] == "belief_unchecked" and node["verdict"] not in ("worth_looking_at", "held_habit_unchecked"):
                continue
            waiting.append((entry["kind"], node["id"]))


def join(research, owner, workspace):
    """The research graph with the findings of this person's minds beside it. Nothing of the research changes."""
    nodes, edges, waiting, missing = read(owner, workspace)
    every = {**nodes, **research["nodes"]}
    edges = {name: edge for name, edge in edges.items() if edge["start"] in every and edge["end"] in every}
    return {**research, "nodes": every, "edges": {**edges, **research["edges"]}, "missing": [*research["missing"], *missing], "waiting": waiting}

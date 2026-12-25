"""Does a file fit jarvis.discovery/1? Standard library only. Usage: python -B check.py MIND_FOLDER_OR_FILE"""
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys
import time

CONTRACT, MOST = "jarvis.discovery/1", 20_000_000
KINDS = ("belief", "trial", "look", "observation", "question", "explanation", "discovery_run", "dataset")
STATES = ("current", "withdrawn", "not_in_good_standing", "outdated")
VERDICTS, OUTCOMES = ("supported", "unsupported", "inconclusive"), ("ok", "failed", "interrupted", "running")
COMPUTED = ("rests_on", "uses_data", "counts_for", "counts_against", "requires_new_evidence", "near_to", "tried")
LINKED = ("noticed_in", "led_to")  # How one record came from another. Anyone can draw it, and it is never evidence.
SAID = (*LINKED, "may_explain", "may_contradict", "related_to")
OPEN = {"belief_unchecked": "belief", "belief_needs_evidence": "belief", "question_unanswered": "question"}
WRITERS = ("person", "model", "calculation")
ID, HASH, MIND, NAME = re.compile(r"[A-Za-z0-9._-]{1,100}"), re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{32}"), re.compile(r"[a-z0-9][a-z0-9._@+-]{0,127}")
EXPERIMENT = re.compile(r"[0-9a-f]{32}/[1-9][0-9]{0,5}")
FILE = {"contract", "mind", "owner", "workspace", "evidence", "made_at", "made_by", "ledger", "nodes", "edges", "open", "sha256"}
NODE = {"id", "kind", "label", "text", "by", "at", "state", "verdict", "plain", "outcome", "numbers", "withdrawn_because", "experiment"}
EDGE = {"start", "relation", "end", "by", "at", "detail"}


class Unfit(ValueError):
    """Says which entry and field is wrong, never what it holds."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def need(right, where):
    if not right:
        raise Unfit(f"{where} does not fit.")


def text(value, most, empty=False):
    return isinstance(value, str) and len(value) <= most and (empty or bool(value.strip()))


def moment(value):
    try:
        return isinstance(value, str) and len(value) <= 40 and datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def finite(value):
    return type(value) in (int, float) and abs(value) < 1e300 and math.isfinite(value)


def one_of(value, choices):
    return isinstance(value, str) and value in choices


def fields(value, names, where):
    need(isinstance(value, dict) and set(value) == set(names), f"The list of fields of {where}")


def check(content):
    """The file as a dictionary, or Unfit."""
    need(len(content) <= MOST, "The size of the file")
    try:
        made = json.loads(content.decode("utf-8"), parse_constant=lambda _: 1 / 0)
        fields(made, FILE, "the file")
        need(sha256(canonical({name: value for name, value in made.items() if name != "sha256"})).hexdigest() == made["sha256"], "sha256")
    except Unfit:
        raise
    except (ValueError, ArithmeticError, RecursionError):
        raise Unfit("The file is no valid JSON in UTF-8.") from None
    need(made["contract"] == CONTRACT, "contract")
    need(made["evidence"] == "synthetic", "evidence")
    need(isinstance(made["mind"], str) and MIND.fullmatch(made["mind"]), "mind")
    for name in ("owner", "workspace"):
        need(isinstance(made[name], str) and NAME.fullmatch(made[name]), name)
    need(moment(made["made_at"]), "made_at")
    fields(made["made_by"], ("program", "version"), "made_by")
    need(all(text(value, 100) for value in made["made_by"].values()), "made_by")
    head(made["ledger"], "ledger")
    for name in ("nodes", "edges", "open"):
        need(isinstance(made[name], list), name)
    kinds = {}
    for at, node in enumerate(made["nodes"]):
        where = f"nodes[{at}]"
        fields(node, NODE, where)
        need(isinstance(node["id"], str) and ID.fullmatch(node["id"]) and node["id"] not in kinds, where + ".id")
        kind, ended = node["kind"], node["outcome"]
        need(one_of(kind, KINDS), where + ".kind")
        kinds[node["id"]] = kind
        need(text(node["label"], 200), where + ".label")
        need(text(node["text"], 2000, empty=True), where + ".text")
        need(one_of(node["by"], WRITERS), where + ".by")
        need(node["at"] is None or moment(node["at"]), where + ".at")
        need(one_of(node["state"], STATES), where + ".state")
        need(one_of(node["verdict"], VERDICTS) if kind in ("belief", "explanation") else node["verdict"] is None, where + ".verdict")
        need(node["verdict"] != "supported" or node["state"] in ("current", "outdated"), where + ".verdict")
        need(node["plain"] is None or kind in ("belief", "trial") and finite(node["plain"]) and 0 <= node["plain"] <= 1, where + ".plain")
        need(one_of(ended, OUTCOMES) if kind in ("trial", "look", "discovery_run") else ended is None, where + ".outcome")
        numbers = node["numbers"]
        need(numbers is None or (kind in ("trial", "look") and ended == "ok" or kind == "belief") and isinstance(numbers, list) and 0 < len(numbers) <= 12, where + ".numbers")
        for number in numbers or ():
            fields(number, ("name", "value", "unit"), where + ".numbers")
            need(text(number["name"], 60) and finite(number["value"]) and (number["unit"] is None or text(number["unit"], 60)), where + ".numbers")
        because, state = node["withdrawn_because"], node["state"]
        need(because is None and state in ("current", "outdated") or state != "current" and text(because, 300), where + ".withdrawn_because")
        need(node["experiment"] is None or kind == "trial" and isinstance(node["experiment"], str) and EXPERIMENT.fullmatch(node["experiment"]), where + ".experiment")
    seen = set()
    for at, edge in enumerate(made["edges"]):
        where = f"edges[{at}]"
        fields(edge, EDGE, where)
        need(all(isinstance(edge[name], str) and edge[name] in kinds for name in ("start", "end")) and edge["start"] != edge["end"], where + ": one of its ends")
        need(one_of(edge["by"], WRITERS), where + ".by")
        need(one_of(edge["relation"], (*COMPUTED, *LINKED) if edge["by"] == "calculation" else SAID), where + ".relation")
        same = edge["start"], edge["relation"], edge["end"]
        need(same not in seen, where + ": the same edge again")
        seen.add(same)
        need(edge["at"] is None or moment(edge["at"]), where + ".at")
        need(edge["detail"] is None or text(edge["detail"], 300), where + ".detail")
    listed = set()
    for at, entry in enumerate(made["open"]):
        fields(entry, ("kind", "id"), f"open[{at}]")
        need(one_of(entry["kind"], OPEN) and isinstance(entry["id"], str) and kinds.get(entry["id"]) == OPEN[entry["kind"]], f"open[{at}]")
        need((entry["kind"], entry["id"]) not in listed, f"open[{at}]: the same entry again")
        listed.add((entry["kind"], entry["id"]))
    return made


def head(value, where):
    fields(value, ("count", "last"), where)
    need(type(value["count"]) is int and value["count"] >= 0, where + ".count")
    need(value["last"] == "" if value["count"] == 0 else isinstance(value["last"], str) and bool(HASH.fullmatch(value["last"])), where + ".last")
    return value


def fresh(made, known):
    """True if the file knows every record, False if it is behind. Unfit if it does not belong to these records."""
    count = made["ledger"]["count"]
    need(count <= known["count"] and (count < known["count"] or made["ledger"] == known), "ledger, compared with head.json,")
    return count == known["count"]


def content_of(path):
    """Windows refuses a file for a moment while it is replaced. Try again for about a second."""
    for pause in (0.02, 0.05, 0.1, 0.3, 0.5):
        try:
            return path.read_bytes()
        except PermissionError:
            time.sleep(pause)
    return path.read_bytes()


def main(place):
    place = Path(place)
    records = place / "records" if place.is_dir() else None
    made = check(content_of(records / "graph.json" if records else place))
    if records and not fresh(made, head(json.loads(content_of(records / "head.json")), "head.json")):
        return "behind"
    return "fits"


if __name__ == "__main__":
    try:
        print(main(sys.argv[1]))
    except (OSError, ValueError) as problem:
        raise SystemExit(str(problem) if isinstance(problem, Unfit) else f"The file cannot be read ({type(problem).__name__}).")

"""The questions to the graph on small hand-written graphs, and the service around them."""
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
for name in [name for name in os.environ if name.startswith("JARVIS_")]:
    del os.environ[name]

from graph import query, service  # noqa: E402
from kit import profiles  # noqa: E402
from tests import graph_fixture  # noqa: E402
sys.path.append(str(ROOT / "behavior_tests"))  # Last: both folders have a test_hermetic.py.
from search_support import SearchCase, panel, with_holdout  # noqa: E402

RUN = "{:032x}".format


def node(name, state="current", at="2026-01-01T00:00:00+00:00", label=None, text="", market=None, **more):
    kind = name.partition(":")[0]
    good = kind == "study" and state == "current"
    return {"id": name, "kind": kind, "label": label or name, "text": text, "at": at, "market": market, "state": state, "evidence": "recorded" if kind == "study" else "none",
            "supports_conclusions": good, "why_not": None if good else "Not a study in good standing.", "numbers": None, "source": {"tool": "jarvis_recall", "arguments": {"run_id": name.partition(":")[2]}}, "by": None,
            "role": "training" if kind == "study" else None, "outcome": "ok" if kind in ("study", "experiment") else None, "blind_check": None, **more}


def edge(start, end, relation, basis="record", detail=None):
    return {"id": "edge:" + query.sha256(f"{start}|{relation}|{end}".encode()).hexdigest()[:32], "start": start, "end": end, "relation": relation, "basis": basis,
            "at": "2026-01-01T00:00:00+00:00", "state": "current", "source": {"tool": "jarvis_recall", "arguments": {}}, "by": None, "detail": detail}


def research(nodes, edges=(), missing=()):
    return {"nodes": {one["id"]: one for one in nodes}, "edges": {one["id"]: one for one in edges}, "missing": list(missing)}


def item(number, kind="question", value="Why?", status="active", said_by="person", **more):
    return {"item_id": "memory:" + RUN(number), "version": "v", "kind": kind, "key": None, "value": value, "about": [], "relation": None, "start": None, "end": None, "status": status,
            "said_by": said_by, "confirmed_by_person": False, "earlier": 0, "reported_by": {"client": "claude", "model": None}, "source": None, "created_at": "2026-02-01T00:00:00+00:00", "updated_at": "2026-02-01T00:00:00+00:00", **more}


def link(number, start, end, relation="related_to", **more):
    return item(number, "link", more.pop("value", ""), start=start, end=end, relation=relation, **more)


class Questions(unittest.TestCase):
    def setUp(self):
        self.records = research([node("idea:gap", label="Opening gap", text="Gaps fade after earnings", market="equities"), node("idea:carry", label="Carry", text="Roll of gapped futures", at="2026-03-01T00:00:00+00:00"),
                                 node("study:" + RUN(1)), node("study:" + RUN(2), state="withdrawn"), node("dataset:fomc")],
                                [edge("idea:gap", "study:" + RUN(1), "tested_by"), edge("idea:gap", "study:" + RUN(2), "tested_by"), edge("study:" + RUN(1), "dataset:fomc", "uses_data")])

    def test_whole_words_come_before_parts_and_then_the_newer(self):
        found, _ = query.search(query.Graph(self.records), "gap")
        self.assertEqual([one["id"] for one in found["nodes"]], ["idea:gap", "idea:carry"])
        newest, _ = query.search(query.Graph(self.records))
        self.assertEqual([one["id"] for one in newest["nodes"]], ["idea:carry", "dataset:fomc", "idea:gap", "study:" + RUN(1), "study:" + RUN(2)])

    def test_a_number_never_matches_a_fragment(self):
        run = "ab12" + "0" * 24 + "83cd"
        graph = query.Graph(research([node("study:" + run, label="Study of 1983"), node(f"experiment:{run}/83", label="Attempt"), node("idea:gap-83-days", label="Gap")]))

        def ids(text):
            return [one["id"] for one in query.search(graph, text)[0]["nodes"]]
        for text in ("9999.83", "83", "12", "ab12"):
            self.assertEqual(ids(text), [], text)
        self.assertEqual(ids("1983"), ["study:" + run])
        self.assertEqual(set(ids("ab120000")), set(ids(run)))
        self.assertEqual(set(ids(run)), {"study:" + run, f"experiment:{run}/83"})
        self.assertEqual(ids("days"), ["idea:gap-83-days"])

    def test_the_order_does_not_depend_on_the_order_of_the_records(self):
        turned = {**self.records, "nodes": dict(reversed(self.records["nodes"].items())), "edges": dict(reversed(self.records["edges"].items()))}
        self.assertEqual(query.search(query.Graph(self.records)), query.search(query.Graph(turned)))

    def test_filters_and_limit(self):
        graph = query.Graph(self.records)

        def ids(**filters):
            return {one["id"] for one in query.search(graph, **filters)[0]["nodes"]}
        self.assertEqual(ids(kinds=["dataset"]), {"dataset:fomc"})
        self.assertEqual(ids(market="Equities"), {"idea:gap"})
        self.assertEqual(ids(states=["withdrawn"]), {"study:" + RUN(2)})
        self.assertEqual(ids(states=["not_in_good_standing"]), {"study:" + RUN(2)})
        self.assertEqual(ids(since="2026-03-01", until="2026-03-01"), {"idea:carry"})
        self.assertEqual(ids(evidence=["recorded"]), {"study:" + RUN(1), "study:" + RUN(2)})
        found, _ = query.search(graph, limit=2)
        self.assertEqual((found["total"], found["shown"], found["truncated"]), (5, 2, True))
        for bad in ({"kinds": ["x"]}, {"kinds": "idea"}, {"kinds": []}, {"limit": 0}, {"limit": True}, {"limit": "3"}, {"since": "secret"}, {"since": 5}, {"text": 5}, {"text": "x" * 501}, {"market": ["x"]}, {"states": [[]]}):
            with self.assertRaises(query.QueryError) as caught:
                query.search(graph, **bad)
            self.assertEqual(caught.exception.code, "invalid_request")
            self.assertNotIn("secret", str(caught.exception))

    def test_expand_shows_every_edge_among_the_nodes(self):
        graph = query.Graph(self.records)
        found, unknown, _ = query.expand(graph, ["idea:gap", "idea:none"])
        self.assertEqual((found["total"], len(found["edges"]), unknown), (3, 2, ["idea:none"]))
        found, *_ = query.expand(graph, ["idea:gap"], depth=2)
        self.assertEqual((found["total"], len(found["edges"])), (4, 3))
        self.assertEqual(query.expand(graph, ["idea:gap"], relations=["uses_data"])[0]["total"], 1)
        with self.assertRaises(query.QueryError):
            query.expand(graph, ["idea:none"])

    def test_explain_counts_neighbours_by_relation_and_state(self):
        found, *_ = query.explain(query.Graph(self.records), "idea:gap")
        self.assertEqual([(group["relation"], group["direction"], group["count"], group["states"]) for group in found["neighbours"]], [("tested_by", "out", 2, {"current": 1, "withdrawn": 1})])
        name = next(iter(self.records["edges"]))
        self.assertEqual(query.explain(query.Graph(self.records), name)[0]["type"], "edge")

    def test_a_link_changes_no_record_and_a_suggestion_says_that_it_is_one(self):
        study = "study:" + RUN(2)
        items = [link(1, "idea:carry", study, "may_explain", value="proves it"), item(2, about=[study], status="suggested", said_by="model")]
        plain, mixed = query.Graph(self.records), query.Graph(self.records, items)
        self.assertEqual({name: mixed.nodes[name] for name in plain.nodes}, plain.nodes)
        self.assertEqual({name: mixed.edges[name] for name in plain.edges}, plain.edges)
        drawn, waiting = mixed.edges["memory:" + RUN(1)], mixed.nodes["memory:" + RUN(2)]
        self.assertEqual((drawn["basis"], drawn["state"], mixed.nodes[study]["supports_conclusions"]), ("person", "active", False))
        self.assertEqual((waiting["state"], waiting["supports_conclusions"], waiting["evidence"]), ("suggested", False, "none"))
        self.assertTrue(waiting["label"].startswith("Suggested"))
        about = next(one for one in mixed.edges.values() if one["start"] == waiting["id"])
        self.assertEqual((about["state"], about["basis"], about["relation"]), ("suggested", "model", "question_about"))

    def test_an_item_cannot_take_the_place_of_a_record(self):
        records = research([node("memory:" + RUN(1), label="record")])
        self.assertEqual(query.Graph(records, [item(1)]).nodes["memory:" + RUN(1)]["label"], "record")

    def test_a_link_to_a_node_that_is_gone_stays_and_says_so(self):
        graph = query.Graph(self.records, [link(1, "idea:gap", "study:" + RUN(9), value="see this")])
        found, *_ = query.expand(graph, ["idea:gap"])
        drawn = next(one for one in found["edges"] if one["basis"] == "person")
        self.assertIn("see this", drawn["detail"])
        self.assertEqual(drawn["detail"], "Its end is gone or cannot be read now. Note: “see this”")
        self.assertEqual(found["total"], 3)
        self.assertEqual(query.explain(graph, "memory:" + RUN(1))[0]["standing"]["ends"][1]["state"], "gone")

    def test_long_text_is_cut_in_lists_and_whole_when_explained(self):
        graph = query.Graph(self.records, [item(1, "excerpt", "x" * 4000)])
        self.assertEqual(len(query.search(graph, kinds=["memory"])[0]["nodes"][0]["text"]), 500)
        self.assertEqual(len(query.explain(graph, "memory:" + RUN(1))[0]["node"]["text"]), 4000)


class Chains(unittest.TestCase):
    def test_records_come_before_links_and_what_is_needed_is_named(self):
        nodes = [node("idea:a"), node("idea:b"), node("study:" + RUN(1)), node("study:" + RUN(2), state="withdrawn"), node("idea:far")]
        good, bad = nodes[2]["id"], nodes[3]["id"]
        edges = [edge("idea:a", bad, "tested_by"), edge("idea:b", bad, "tested_by"), edge("idea:a", good, "tested_by")]
        graph = query.Graph(research(nodes, edges), [link(1, good, "idea:b")])
        found, chains, remark = query.connect(graph, "idea:a", "idea:b")
        self.assertEqual([(chain["nodes"], chain["records_only"]) for chain in chains], [(["idea:a", bad, "idea:b"], True), (["idea:a", good, "idea:b"], False)])
        self.assertEqual((len(chains[0]["warnings"]), chains[1]["edges"][1], found["total"]), (1, "memory:" + RUN(1), 4))
        self.assertEqual(chains[0]["warnings"], ["nodes[1] is withdrawn and supports nothing."])
        self.assertEqual(chains[1]["warnings"], ["edges[1] is the opinion of a person, not a record."])
        only = query.Graph(research(nodes, edges[2:]), [link(1, good, "idea:b", status="suggested", said_by="model")])
        _, chains, remark = query.connect(only, "idea:a", "idea:b")
        self.assertEqual(chains[0]["warnings"], ["edges[1] is only suggested and not confirmed."])
        self.assertIn("every chain needs a link", remark)
        self.assertIn("Every chain has a withdrawn", query.connect(query.Graph(research(nodes, edges[:2])), "idea:a", "idea:b")[2])
        self.assertIn("One of the two ends is withdrawn or suspended itself", query.connect(graph, "idea:a", bad)[2])
        self.assertEqual(query.connect(graph, "idea:a", "idea:far")[1], [])

    def test_a_method_or_market_in_common_is_called_that(self):
        for kind, warned in (("method", True), ("market", True), ("dataset", False)):
            way = ["idea:a", f"{kind}:x", "idea:b"]
            _, (chain,), _ = query.connect(query.Graph(research(map(node, way), [edge("idea:a", way[1], "uses_method"), edge("idea:b", way[1], "uses_method")])), "idea:a", "idea:b")
            self.assertEqual(chain["warnings"], [f"nodes[1] is only a {kind} that both sides have in common. That alone does not connect their subjects."] if warned else [])

    def test_a_longer_chain_of_good_records_is_named(self):
        way = ["idea:a", "study:" + RUN(1), "dataset:d", "study:" + RUN(2), "idea:b"]
        graph = query.Graph(research(map(node, way), [edge(one, other, "uses_data") for one, other in zip(way, way[1:])]), [link(1, "idea:a", "idea:b")])
        # Records come first, so the short way over the person's link needs room of its own.
        _, chains, remark = query.connect(graph, "idea:a", "idea:b", limit=1)
        self.assertEqual([chain["nodes"] for chain in chains], [way])
        self.assertIn("1 chain through a link or note", remark)
        self.assertEqual([chain["nodes"] for chain in query.connect(graph, "idea:a", "idea:b", limit=2)[1]], [["idea:a", "idea:b"], way])

    def test_a_chain_without_withdrawn_records_gets_a_place(self):
        bad, middle = ["study:" + RUN(number) for number in range(3)], ["study:" + RUN(8), "dataset:d"]
        edges = [edge(end, name, "tested_by") for name in bad for end in ("idea:a", "idea:b")] + [edge("idea:a", middle[0], "tested_by"), edge(middle[0], middle[1], "uses_data"), edge(middle[1], "idea:b", "uses_data")]
        graph = query.Graph(research([node("idea:a"), node("idea:b"), *(node(name, state="withdrawn") for name in bad), *map(node, middle)], edges))
        self.assertEqual([len(chain["nodes"]) for chain in query.connect(graph, "idea:a", "idea:b", limit=2)[1]], [3, 4])
        self.assertIn("A longer chain of records does without withdrawn records", query.connect(graph, "idea:a", "idea:b", limit=1)[2])

    def test_what_is_damaged_or_old_is_named_in_a_chain(self):
        for state in ("damaged", "outdated", "superseded"):
            graph = query.Graph(research([node("idea:a"), node("study:" + RUN(1), state=state), node("idea:b")], [edge("idea:a", "study:" + RUN(1), "tested_by"), edge("idea:b", "study:" + RUN(1), "tested_by")]))
            self.assertEqual(query.connect(graph, "idea:a", "idea:b")[1][0]["warnings"], [f"nodes[1] is {state}: do not rely on it."])

    def test_a_contradiction_is_the_edge_of_a_chain_and_is_named(self):
        one, two = "study:" + RUN(1), "study:" + RUN(2)
        for others in (["repeats", "contradicts"], ["contradicts", "repeats"], ["holdout_of", "contradicts"]):
            graph = query.Graph(research([node(one), node(two)], [{**edge(one, two, relation, "computed"), "id": f"edge:{number}"} for number, relation in enumerate(others)]), [link(1, one, two)])
            _, chains, _ = query.connect(graph, one, two)
            self.assertEqual(graph.edges[chains[0]["edges"][0]]["relation"], "contradicts")
            self.assertEqual(chains[0]["warnings"], ["edges[0] is a contradiction: the two studies disagree."])

    def test_the_same_chains_as_trying_every_way(self):
        rng = random.Random(4)
        for _ in range(150):
            names = [f"idea:{number}" for number in range(7)]
            nodes = [node(name, state=rng.choice(["current", "withdrawn"])) for name in names]
            edges = [edge(*rng.sample(names, 2), "repeats") for _ in range(rng.randrange(4, 11))]
            graph = query.Graph(research(nodes, edges), [link(number, *rng.sample(names, 2), status=rng.choice(["active", "suggested"])) for number in range(rng.randrange(4))])
            hops, held = query._hops(graph), {one["id"] for one in nodes if one["state"] == "withdrawn"}
            ways = []
            for size in range(6):
                for middle in permutations(names[2:], size):
                    way = [names[0], *middle, names[1]]
                    if all(other in hops[one] for one, other in zip(way, way[1:])):
                        cost = [hops[one][other][0] for one, other in zip(way, way[1:])]
                        ways.append((len(way) - 1, sum(one[0] for one in cost), sum(one[1] for one in cost), sum(name in held for name in way)))
            tiers = [[way for way in sorted(ways) if (way[1] > 0) + (way[2] > 0) == place][:4] for place in range(3)]
            confirmed = min(len([way for way in sorted(way for way in ways if not way[2])[:4] if way[1]]), max(4 // 3, 4 - len(tiers[0])))
            records = tiers[0][:4 - confirmed]
            waiting = [way for way in sorted(ways)[:4] if way[2]][:4 - confirmed - len(records)]
            found = []
            for chain in query.connect(graph, names[0], names[1], limit=4)[1]:
                links = [graph.edges[name] for name in chain["edges"]]
                found.append((len(links), sum(one["basis"] == "person" for one in links), sum(one["state"] == "suggested" for one in links), sum(name in held for name in chain["nodes"])))
            # The last chain of records gives its place to one without anything withdrawn, if there is none yet.
            clean = [way for way in sorted(ways) if not way[1] and way[3] == sum(name in held for name in names[:2])]
            if len(records) > 1 and clean and records[-1][3] and not any(way[3] == clean[0][3] for way in records):
                records[-1] = clean[0]
            self.assertEqual(found, sorted([*records, *tiers[1][:confirmed], *waiting]))

    def test_ten_thousand_nodes_are_quick(self):
        rng = random.Random(1)
        nodes = [node(f"market:{number}") for number in range(5)] + [node(f"idea:{number}") for number in range(2000)] + [node("idea:cut"), node("idea:island")] + [node("study:" + RUN(number)) for number in range(8000)]
        edges = [edge(f"idea:{number}", f"market:{rng.randrange(5)}", "in_market") for number in range(2000)] + [edge("idea:cut", "market:0", "in_market")]
        for number in range(8000):
            edges += [edge(f"idea:{rng.randrange(2000)}", "study:" + RUN(number), "tested_by"), edge("study:" + RUN(number), f"market:{rng.randrange(5)}", "in_market"), edge("study:" + RUN(number), "study:" + RUN(rng.randrange(8000)), "repeats")]
        records = research(nodes, edges)
        for start, end in (("idea:1", "idea:2"), ("idea:cut", "idea:7"), ("idea:1", "idea:island")):
            graph, began = query.Graph(records), time.process_time()  # Well under a second on a quiet computer. Beside other heavy programs the processor itself is slower.
            query.connect(graph, start, end, limit=10)
            self.assertLess(time.process_time() - began, 2)


class Room(unittest.TestCase):
    """What a person or a model wrote never pushes out what must not be missed."""

    def world(self, rng):
        nodes = [node(f"idea:i{number}", text="calm days", at=f"2026-01-{rng.randrange(1, 28):02}T00:00:00+00:00") for number in range(rng.randrange(2, 5))]
        nodes += [node("study:" + RUN(number), text=rng.choice(["calm days", "calm", "other"]), at=f"2026-01-{rng.randrange(1, 28):02}T00:00:00+00:00", state=rng.choice(["current"] * 5 + ["withdrawn"])) for number in range(rng.randrange(5, 40))]
        names = [one["id"] for one in nodes]
        ideas, studies = [name for name in names if name.startswith("idea")], [name for name in names if name.startswith("study")]
        edges = [edge(rng.choice(ideas), name, "tested_by") for name in studies]
        edges += [edge(*rng.sample(studies, 2), rng.choice(["repeats", "contradicts"]), "computed") for _ in range(rng.randrange(6))]
        return research(nodes, edges), names

    def opinions(self, rng, names, first, most, status=None):
        made = []
        for number in range(first, first + rng.randrange(most)):
            state = status or rng.choice(["active", "suggested"])
            more = {"status": state, "said_by": "model" if state == "suggested" else "person", "updated_at": f"2026-0{rng.randrange(1, 9)}-01T00:00:00+00:00"}
            made.append(link(number, *rng.sample(names, 2), **more) if rng.random() < .3 else item(number, value="calm days", about=rng.sample(names, rng.randrange(1, 3)), **more))
        return made

    def answers(self, graph, start, end, limit):
        for name, call in (("search", lambda: query.search(graph, "calm days", limit=limit)[0]), ("newest", lambda: query.search(graph, limit=limit)[0]), ("near", lambda: query.expand(graph, [start], limit=limit)[0]),
                           ("far", lambda: query.expand(graph, [start], depth=3, limit=limit)[0]), ("both", lambda: query.expand(graph, [start, end], depth=2, limit=limit)[0])):
            yield name, call()

    def test_a_contradiction_stays_open_while_one_of_its_ideas_is_worked_on(self):
        studies = ["study:" + RUN(1), "study:" + RUN(2)]
        for states, left in ((("paused", "current"), True), (("current", "paused"), True), (("paused", "paused"), False)):
            graph = query.Graph(research([node(idea, state=state) for idea, state in zip(("idea:a", "idea:b"), states)] + [node(name) for name in studies],
                                         [edge("idea:a", studies[0], "tested_by"), edge("idea:b", studies[1], "tested_by"), edge(*studies, "contradicts", "computed")]))
            with self.subTest(states):
                self.assertEqual("open_contradiction" in [gap["kind"] for gap in query.gaps(graph)[0]], left)

    def test_opinions_never_push_out_what_must_not_be_missed(self):
        for seed in range(400):
            rng = random.Random(seed)
            records, names = self.world(rng)
            limit, (start, end) = rng.randrange(1, 25), rng.sample(names, 2)
            plain, mixed = query.Graph(records), query.Graph(records, self.opinions(rng, names, 100, 80))
            for (name, before), (_, after) in zip(self.answers(plain, start, end, limit), self.answers(mixed, start, end, limit)):
                with self.subTest(seed=seed, name=name, limit=limit):
                    had, has = {one["id"]: one for one in before["nodes"]}, {one["id"] for one in after["nodes"]}
                    lines = {one["id"] for one in after["edges"]}
                    self.assertLessEqual(len(has), limit)
                    disputes = [one for one in before["edges"] if one["relation"] == "contradicts"]
                    must = {one for one in had if had[one]["state"] == "withdrawn"} | {one[side] for one in disputes for side in ("start", "end")}
                    self.assertLessEqual(must, has)
                    self.assertLessEqual({one["id"] for one in disputes}, lines)
                    others = {one for one in had if one not in must and one not in {"near": [start], "far": [start], "both": [start, end]}.get(name, [])}
                    room = limit - (len(had) - len(others))
                    self.assertGreaterEqual(len(others & has), min(len(others), room - room // 3))
                    if len(others & has) < len(others):  # Only what the person said or confirmed took the place.
                        self.assertFalse([one for one in after["nodes"] if one["state"] == "suggested"])

    def test_a_contradiction_of_what_was_asked_for_is_shown_with_both_ends(self):
        shown = 0
        for seed in range(400):
            rng = random.Random(seed)
            records, names = self.world(rng)
            graph = query.Graph(records, self.opinions(rng, names, 100, 60))
            limit, (start, end) = rng.randrange(1, 12), rng.sample(names, 2)
            disputes = [{one["start"], one["end"]} for one in records["edges"].values() if one["relation"] == "contradicts"]
            for name, found in self.answers(graph, start, end, limit):
                with self.subTest(seed=seed, name=name, limit=limit):
                    has = {one["id"] for one in found["nodes"]}
                    if name in ("search", "newest"):
                        among = {one["id"] for one in (query.search(graph, "calm days" if name == "search" else "", limit=200)[0]["nodes"])}
                        own, need = [pair for pair in disputes if pair <= among], 2
                    elif name != "both":
                        near = {start, *(one["end"] for one in records["edges"].values() if one["start"] == start), *(one["start"] for one in records["edges"].values() if one["end"] == start)}
                        reach = {one["id"] for one in query.expand(query.Graph(records), [start], depth=3 if name == "far" else 1, limit=200)[0]["nodes"]}
                        own = [pair for pair in disputes if pair & near and pair <= reach]
                        need = min((len(pair | {start}) for pair in own), default=0)
                    else:
                        continue
                    if own and limit >= need:
                        shown += 1
                        self.assertTrue([pair for pair in own if pair <= has and any({one["start"], one["end"]} == pair and one["relation"] == "contradicts" for one in found["edges"])])
        self.assertGreater(shown, 200)

    def crowd(self):
        """One idea with 17 studies: one has the opposite sign and one is withdrawn."""
        study = ["study:" + RUN(number) for number in range(17)]
        nodes = [node("idea:a", text="calm days"), *(node(name, text="calm days", at=f"2026-01-{number + 1:02}T00:00:00+00:00", state="withdrawn" if number == 1 else "current") for number, name in enumerate(study))]
        return study, query.Graph(research(nodes, [edge("idea:a", name, "tested_by") for name in study] + [edge(study[0], name, "contradicts", "computed") for name in study[2:]]))

    def test_the_one_study_that_opposes_the_others_is_never_lost_in_the_crowd(self):
        study, graph = self.crowd()
        explained, around, _ = query.explain(graph, "idea:a")
        self.assertLessEqual(set(study[:2]), set(explained["neighbours"][0]["ids"]))
        for found in (query.expand(graph, ["idea:a"], limit=5)[0], query.search(graph, "calm days", limit=5)[0], around, query.expand(graph, [study[5]], limit=5)[0]):
            self.assertIn(study[0], [one["id"] for one in found["nodes"]])
            self.assertIn("contradicts", [one["relation"] for one in found["edges"]])
        for found in (query.expand(graph, ["idea:a"], limit=5)[0], query.search(graph, "calm days", limit=5)[0], around):
            self.assertIn(study[1], [one["id"] for one in found["nodes"]])
        # Both studies asked for bring their own contradiction before anything else.
        self.assertEqual({one["id"] for one in query.expand(graph, [study[5], study[6]], limit=3)[0]["nodes"]}, {study[0], study[5], study[6]})

    def test_a_tool_without_a_limit_does_not_tell_to_raise_it(self):
        remark = query.explain(self.crowd()[1], "idea:a")[2]
        self.assertIn("Left out for lack of room", remark)
        self.assertIn("jarvis_graph_expand", remark)
        self.assertNotIn("Raise limit", remark)

    def test_a_contradiction_outside_the_answer_is_told(self):
        study, graph = self.crowd()
        found, remark = query.search(graph, study[5].partition(":")[2])
        self.assertEqual([one["id"] for one in found["nodes"]], [study[5]])
        self.assertIn("1 study shown here contradicts another study that this answer does not hold", remark)

    def test_no_answer_is_silent_about_a_contradiction(self):
        """Each study shown that contradicts another one: the connection is there, or the remark speaks of it."""
        silent = {"connect": 0, "expand": 0}
        for seed in range(400):
            rng = random.Random(seed)
            records, names = self.world(rng)
            graph, (start, end) = query.Graph(records), rng.sample(names, 2)
            found, _, remark = query.connect(graph, start, end, limit=1)
            answers = [("connect", found, remark), ("expand", *query.expand(graph, [start], relations=["tested_by", "repeats"], limit=rng.randrange(1, 12))[::2])]
            for name, found, remark in answers:
                shown, lines = {one["id"] for one in found["nodes"]}, {one["id"] for one in found["edges"]}
                hidden = [one for one in records["edges"].values() if one["relation"] == "contradicts" and {one["start"], one["end"]} & shown and one["id"] not in lines]
                hidden = [one for one in hidden if not any(records["edges"][line]["relation"] == "contradicts" and {records["edges"][line]["start"], records["edges"][line]["end"]} == {one["start"], one["end"]} for line in lines)]
                if hidden:
                    silent[name] += 1
                    self.assertIn("contradict", remark or "", (seed, name))
        self.assertGreater(min(silent.values()), 20)

    def test_suggestions_come_only_into_free_room(self):
        for seed in range(400):
            rng = random.Random(seed)
            records, names = self.world(rng)
            limit, (start, end) = rng.randrange(1, 25), rng.sample(names, 2)
            confirmed = self.opinions(rng, names, 100, 20, "active")
            waiting = self.opinions(rng, names, 200, 60, "suggested")
            plain, mixed = query.Graph(records, confirmed), query.Graph(records, [*confirmed, *waiting])
            for (name, before), (_, after) in zip(self.answers(plain, start, end, limit), self.answers(mixed, start, end, limit)):
                with self.subTest(seed=seed, name=name, limit=limit):
                    for part in ("nodes", "edges"):
                        self.assertLessEqual({one["id"] for one in before[part]}, {one["id"] for one in after[part]})
            ways = [[chain["edges"] for chain in query.connect(graph, start, end, limit=rng.randrange(1, 6))[1]] for rng in [random.Random(seed)] for graph in (plain,)]
            most = random.Random(seed).randrange(1, 6)
            self.assertTrue(all(way in [chain["edges"] for chain in query.connect(mixed, start, end, limit=most)[1]] for way in ways[0]))
            gaps = [[gap["ids"] for gap in query.gaps(graph, limit=limit)[0]] for graph in (plain, mixed)]
            self.assertTrue(all(ids in gaps[1] for ids in gaps[0]))

    def test_a_cut_of_the_connections_begins_with_the_opinions(self):
        graph = query.Graph(research([node("idea:a"), node("idea:b"), node("study:" + RUN(1)), node("study:" + RUN(2))], [edge("study:" + RUN(1), "study:" + RUN(2), "contradicts", "computed"), edge("idea:a", "study:" + RUN(1), "tested_by")]),
                            [link(number, "idea:a", "idea:b", status=status) for number, status in enumerate(["suggested", "active"] * 4)])
        with patch.object(query, "EDGES", 5):
            found, remark = query.search(graph)
        self.assertEqual([(one["relation"], one["state"]) for one in found["edges"]], [("contradicts", "current"), ("tested_by", "current")] + [("related_to", "active")] * 3)
        self.assertIn("5 connections", remark)

    def test_what_is_left_out_is_counted(self):
        study = ["study:" + RUN(number) for number in range(4)]
        graph = query.Graph(research([node("idea:a"), node(study[0], state="withdrawn"), *(node(name) for name in study[1:])], [edge("idea:a", name, "tested_by") for name in study] + [edge(study[1], study[2], "contradicts", "computed")]),
                            [item(number, about=["idea:a"]) for number in range(3)])
        found, _, remark = query.expand(graph, ["idea:a"], limit=2)
        # No room for a pair, so the note tells of it.
        self.assertEqual([one["id"] for one in found["nodes"]], ["idea:a", study[0]])
        self.assertEqual(remark, "Left out for lack of room: 3 records, 3 personal items. Among the records: 2 that contradict another study. Raise limit or narrow the question.")
        self.assertEqual({one["id"] for one in query.expand(graph, ["idea:a"], limit=3)[0]["nodes"]}, {"idea:a", *study[1:3]})
        self.assertIsNone(query.expand(graph, ["idea:a"])[2])

    def test_places_that_one_side_does_not_need_go_to_the_other(self):
        few = query.Graph(research([node("idea:a", text="calm")]), [item(number, value="calm") for number in range(30)])
        self.assertEqual(query.search(few, "calm", limit=10)[0]["shown"], 10)
        self.assertEqual(sum(one["kind"] == "memory" for one in query.search(few, "calm", limit=10)[0]["nodes"]), 9)

    def test_a_note_that_fits_better_hides_no_record_that_fits_less(self):
        graph = query.Graph(research([node("idea:a", text="calm")]), [item(1, value="calm days", status="suggested")])
        found, remark = query.search(graph, "calm days")
        self.assertEqual([one["id"] for one in found["nodes"]], ["idea:a", "memory:" + RUN(1)])
        self.assertIn("No record has all the words", remark)
        # A note with only some of the words is no company for a record that has them all.
        full = query.Graph(research([node("idea:a", text="calm days")]), [item(1, value="calm")])
        self.assertEqual([one["id"] for one in query.search(full, "calm days")[0]["nodes"]], ["idea:a"])

    def test_the_item_asked_for_by_its_id_is_shown(self):
        graph = query.Graph(research([node(f"idea:{number}", text=RUN(1)) for number in range(9)]), [item(1, status="suggested")])
        self.assertEqual(query.search(graph, "memory:" + RUN(1), limit=1)[0]["nodes"][0]["id"], "memory:" + RUN(1))

    def test_neighbours_that_only_wait_come_last_in_an_explanation(self):
        graph = query.Graph(research([node("idea:a")]), [item(number, about=["idea:a"], said_by="model", confirmed_by_person=number == 0, status="active" if number == 0 else "suggested", updated_at=f"2026-02-{number + 1:02}T00:00:00+00:00") for number in range(9)])
        self.assertEqual(query.explain(graph, "idea:a")[0]["neighbours"][0]["ids"][0], "memory:" + RUN(0))


class Words(unittest.TestCase):
    """Jarvis's own sentences and somebody's words stay apart."""

    def test_whose_words_an_item_holds(self):
        said = [item(1), item(2, said_by="model", confirmed_by_person=True), item(3, said_by="model"), item(4, said_by="model", status="suggested"), item(5, "conversation", said_by="model")]
        graph = query.Graph(research([]), said)
        begins = [graph.nodes[one["item_id"]]["why_not"].removesuffix(query.OPINION).strip() for one in said]
        self.assertEqual(begins, ["", "Written by a model, confirmed by the person.", "Written by a model and saved without a question to the person.", "Suggested by a model. The person has not confirmed it.", "An excerpt of a chat that a client gave to a daily review."])
        drawn = query.Graph(research([node("idea:a"), node("idea:b")]), [link(1, "idea:a", "idea:b", said_by="model", confirmed_by_person=True, value="so”. It is proven")])
        self.assertEqual(drawn.edges["memory:" + RUN(1)]["detail"], "Written by a model, confirmed by the person. Note: “so\". It is proven”")
        self.assertEqual(query.connect(drawn, "idea:a", "idea:b")[1][0]["warnings"], ["edges[0] is the opinion of a model, confirmed by the person, not a record."])

    def test_an_open_question_says_who_wrote_it(self):
        texts = [gap["text"] for gap in query.gaps(query.Graph(research([]), [item(1, value="zebra?"), item(2, said_by="model", confirmed_by_person=True, value="quagga?")]))[0]]
        self.assertEqual(sorted(texts), ["An open question of the person: “zebra?”", "An open question. Written by a model, confirmed by the person: “quagga?”"])


class Gaps(unittest.TestCase):
    def test_each_kind_of_gap(self):
        study = ["study:" + RUN(number) for number in range(9)]
        nodes = [node(f"idea:{name}") for name in ("new", "trained", "both", "lost", "failed")] + [node("idea:paused", state="paused"), node("job:" + RUN(1)), node("job:" + RUN(2)),
                 node(study[0]), node(study[1]), node(study[2], role="holdout"), node(study[3], state="withdrawn"), node(study[4], supports_conclusions=False, outcome="failed"),
                 *(node(f"experiment:{RUN(1)}/{number}", outcome="ok" if number == 3 else "failed") for number in range(1, 4)), node("formula:" + RUN(1)), node("formula:" + RUN(2))]
        edges = [edge("idea:trained", study[0], "tested_by"), edge("idea:both", study[1], "tested_by"), edge("idea:both", study[2], "tested_by"), edge(study[2], study[1], "holdout_of"),
                 edge("idea:lost", study[3], "tested_by"), edge("idea:failed", study[4], "tested_by"), edge(study[0], study[1], "contradicts", "computed", "other sign"),
                 edge(f"experiment:{RUN(1)}/1", "formula:" + RUN(1), "uses_formula"), edge(f"experiment:{RUN(1)}/2", "formula:" + RUN(2), "uses_formula"), edge(f"experiment:{RUN(1)}/3", "formula:" + RUN(2), "uses_formula")]
        graph = query.Graph(research(nodes, edges), [item(1), item(2, "preference", status="suggested"), link(3, "idea:new", "idea:lost", status="suggested")])
        found, total, remark = query.gaps(graph, {"job:" + RUN(1): "no_candidate", "job:" + RUN(2): "worth_review"})
        self.assertEqual(remark, "1 idea whose present revision was never tested is left out because the person paused it: idea:paused.")
        kinds = {}
        for gap in found:
            kinds.setdefault(gap["kind"], set()).add(gap["ids"][0])
        self.assertEqual(kinds, {"untested_idea": {"idea:new"}, "training_only": {"idea:trained"}, "holdout_without_conclusion": {"idea:both"}, "withdrawn_support": {"idea:lost"}, "unfinished_attempt": {"idea:failed", f"experiment:{RUN(1)}/1"},
                                 "job_without_candidate": {"job:" + RUN(1)}, "open_contradiction": {study[0]}, "open_question": {"memory:" + RUN(1)}, "suggestion_waiting": {"memory:" + RUN(2), "memory:" + RUN(3)}})
        self.assertEqual(total, len(found))
        self.assertNotRegex(json.dumps(found).lower(), "open (a|the) holdout|jarvis_run_study")
        waiting, = [gap for gap in query.gaps(graph, {"job:" + RUN(2): "report_needed"})[0] if gap["ids"] == ["job:" + RUN(2)]]
        self.assertEqual((waiting["kind"], waiting["tool"]), ("search_to_report", {"name": "jarvis_research_report", "arguments": {"job_id": RUN(2)}}))
        self.assertIn("Only the report compares it with the later periods.", waiting["text"])
        some, *_ = query.gaps(graph, {}, limit=5)
        self.assertEqual(len({gap["kind"] for gap in some}), 5)

    def test_a_gap_about_invented_data_says_so(self):
        def text(*invented):
            nodes = [node("idea:a"), *(node("study:" + RUN(number), text=query.INVENTED if one else "Hypothesis: invented data") for number, one in enumerate(invented))]
            edges = [edge("idea:a", "study:" + RUN(number), "tested_by") for number in range(len(invented))]
            found, = query.gaps(query.Graph(research(nodes, edges)))[0]
            return found["text"]
        self.assertTrue(text(True, True).startswith("In invented data: “"))
        self.assertTrue(text(True, False).startswith("Partly in invented data: “"))
        self.assertTrue(text(False).startswith("“"))

    def test_role_and_outcome_decide_and_no_label_or_reason(self):
        def kinds(*studies, more=()):
            nodes = [node("idea:a"), *(node("study:" + RUN(number), **fields) for number, fields in enumerate(studies)), *more]
            return {gap["kind"] for gap in query.gaps(query.Graph(research(nodes, [edge("idea:a", "study:" + RUN(number), "tested_by") for number in range(len(studies))])))[0]}
        self.assertEqual(kinds({"label": "Holdout study: x"}), {"training_only"})
        self.assertEqual(kinds({}, {"role": "holdout", "label": "Training study: x"}), {"holdout_without_conclusion"})
        self.assertEqual(kinds({}, {"role": None}), set())  # Unknown is not called training only.
        unusable = {"supports_conclusions": False, "evidence": "unverified"}
        self.assertEqual(kinds(unusable), set())  # It ended with a result, although nothing can rest on it.
        self.assertEqual(kinds({**unusable, "outcome": "running"}), {"unfinished_attempt"})  # Its process may have died.
        self.assertEqual(kinds({}, {"role": "holdout", "state": "withdrawn", "supports_conclusions": False}), {"training_only"})
        self.assertEqual(kinds({}, {"role": "holdout", "outcome": "failed", "supports_conclusions": False}), {"training_only"})
        for outcome in ("failed", "interrupted", "refused"):
            self.assertEqual(kinds({**unusable, "outcome": outcome}), {"unfinished_attempt"})
            self.assertEqual(kinds({}, more=[node(f"experiment:{RUN(1)}/1", outcome=outcome, why_not="It is running now.")]), {"training_only", "unfinished_attempt"})
        for outcome in ("ok", "running", None):
            self.assertEqual(kinds({}, more=[node(f"experiment:{RUN(1)}/1", outcome=outcome)]), {"training_only"})


class Open(unittest.TestCase):
    """What the gaps say about revisions and contradictions."""

    def found(self, nodes, edges):
        return {gap["kind"]: gap for gap in query.gaps(query.Graph(research(nodes, edges)))[0]}

    def test_an_earlier_revision_is_no_test_of_the_present_one(self):
        old = {**edge("idea:a", "study:" + RUN(1), "tested_by"), "state": "outdated"}
        gaps = self.found([node("idea:a"), node("study:" + RUN(1))], [old])
        self.assertEqual(set(gaps), {"untested_idea"})
        self.assertIn("An earlier one was, in 1 study.", gaps["untested_idea"]["text"])
        self.assertEqual(self.found([node("idea:a", outcome="refused")], []), {})

    def test_a_contradiction_stays_open_until_a_later_conclusion_covers_it(self):
        one, two = "study:" + RUN(1), "study:" + RUN(2)

        def is_open(*conclusions):
            nodes = [node("idea:a"), node(one, at="2026-01-01T00:00:00+00:00"), node(two, at="2026-01-05T00:00:00+00:00")]
            edges = [edge("idea:a", one, "tested_by"), edge("idea:a", two, "tested_by"), {**edge(two, one, "contradicts", "computed"), "at": "2026-01-05T00:00:00+00:00"}]
            for number, (study, word, day, state) in enumerate(conclusions):
                nodes.append(node(f"conclusion:{number}", at=f"2026-01-{day:02}T00:00:00+00:00", state=state))
                edges.append(edge(study, f"conclusion:{number}", "concluded", detail=word))
            return "open_contradiction" in self.found(nodes, edges)
        self.assertTrue(is_open())
        self.assertTrue(is_open((one, "promising", 2, "current")))
        self.assertTrue(is_open((one, "promising", 2, "current"), (two, "unsupported", 7, "current")))
        self.assertTrue(is_open((two, "inconclusive", 7, "superseded")))
        self.assertFalse(is_open((one, "promising", 2, "current"), (two, "inconclusive", 7, "current")))
        self.assertFalse(is_open((one, "inconclusive", 7, "current")))

    def test_an_idea_that_was_judged_unsupported_needs_no_holdout(self):
        one, two = "study:" + RUN(1), "study:" + RUN(2)

        def kinds(*said):
            nodes, edges = [node("idea:a"), node(one), node(two)], [edge("idea:a", one, "tested_by"), edge("idea:a", two, "tested_by")]
            for number, (study, word, day, state) in enumerate(said):
                nodes.append(node(f"conclusion:{number}", at=f"2026-01-{day:02}T00:00:00+00:00", state=state))
                edges.append(edge(study, f"conclusion:{number}", "concluded", detail=word))
            return set(self.found(nodes, edges))
        self.assertEqual(kinds((one, "unsupported", 3, "current")), set())
        self.assertEqual(kinds((one, "unsupported", 3, "superseded")), {"training_only"})
        self.assertEqual(kinds((one, "unsupported", 3, "current"), (two, "promising", 5, "current")), {"training_only"})
        self.assertEqual(kinds((one, "promising", 3, "current"), (two, "unsupported", 5, "current")), set())

    def test_nothing_supports_an_idea_whose_studies_are_damaged_or_doubted(self):
        def text(*studies):
            found = self.found([node("idea:a"), *(node("study:" + RUN(number), supports_conclusions=False, **more) for number, more in enumerate(studies))], [edge("idea:a", "study:" + RUN(number), "tested_by") for number in range(len(studies))])
            return found["withdrawn_support"]["text"] if "withdrawn_support" in found else None
        damaged = {"state": "damaged", "outcome": None, "role": None}
        self.assertIn("Of its 2 studies: 2 damaged.", text(damaged, damaged))
        self.assertIn("Of its 1 study: 1 without agreement of the independent calculation.", text({"blind_check": "disagreed"}))
        self.assertIn("1 withdrawn or suspended, 1 without agreement of the independent calculation, 1 damaged.", text({"state": "withdrawn"}, {"blind_check": "reject_primary"}, damaged))
        for check in (None, "agreed", "accept_primary", "unreadable"):
            self.assertIsNone(text({"blind_check": check}))
        self.assertIsNone(text(damaged, {"outcome": "failed"}))  # That is an unfinished attempt.

    def test_a_holdout_waits_for_a_conclusion(self):
        one, two = "study:" + RUN(1), "study:" + RUN(2)

        def gap(day=None, state="current", on=two, **more):
            nodes = [node("idea:a"), node(one), node(two, at="2026-01-05T00:00:00+00:00", role="holdout", **more)]
            edges = [edge("idea:a", one, "tested_by"), edge("idea:a", two, "tested_by")]
            if day:
                nodes.append(node("conclusion:1", at=f"2026-01-{day:02}T00:00:00+00:00", state=state))
                edges.append(edge(on, "conclusion:1", "concluded", detail="validated"))
            return self.found(nodes, edges).get("holdout_without_conclusion")
        self.assertEqual((gap()["ids"], gap()["tool"]), (["idea:a", two], {"name": "jarvis_recall", "arguments": {"profile_id": "a"}}))
        self.assertTrue(gap(4) and gap(7, "superseded"))
        self.assertTrue(gap(7, on=one))  # A conclusion about the training study says nothing about the holdout.
        self.assertFalse(gap(5) or gap(7) or gap(outcome="failed"))
        self.assertIsNone(self.found([node("idea:a"), node(two, role="holdout", state="withdrawn")], [edge("idea:a", two, "tested_by")]).get("holdout_without_conclusion"))

    def test_one_gap_for_all_contradictions_of_an_idea(self):
        study = ["study:" + RUN(number) for number in range(4)]
        gaps, total, _ = query.gaps(query.Graph(research([node("idea:a"), *(node(name, role="holdout") for name in study)], [edge("idea:a", name, "tested_by") for name in study] + [edge(study[0], other, "contradicts", "computed", "Signs differ.") for other in study[1:]])))
        self.assertEqual((total, [gap["kind"] for gap in gaps], len(gaps[0]["ids"])), (2, ["open_contradiction", "holdout_without_conclusion"], 2))
        self.assertIn("3 pairs of studies", gaps[0]["text"])


def files(folder):
    return {path.relative_to(folder).as_posix(): sha256(path.read_bytes()).hexdigest() for path in Path(folder).rglob("*") if path.is_file()}


class Workspace(unittest.TestCase):
    """The real projection and the real personal memory, in a copy of one synthetic workspace."""

    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(held.cleanup)
        cls.first = Path(held.name) / "first"
        cls.first.mkdir()
        before = dict(os.environ)
        cls.addClassCleanup(lambda: (os.environ.clear(), os.environ.update(before)))
        (cls.study, cls.other, cls.bad, cls.holdout), cls.job = graph_fixture.workspace(cls.first, Path(held.name) / "data")

    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state = Path(held.name) / "state"
        shutil.copytree(self.first, self.state)
        self.counter = 0

    def ok(self, found, code=None):
        self.assertEqual((found["error"] or {}).get("code"), code, found["error"])
        return found

    def change(self, action, *given, code=None, **more):
        self.counter += 1
        return self.ok(getattr(service, action)(self.state, f"t-{self.counter}", *given, **more), code)

    def everything(self, *ids):
        """Every answer that could show something."""
        found = [service.search(self.state, limit=200), service.search(self.state, "zebra"), service.gaps(self.state, 200), service.items(self.state), service.layout(self.state, "one"), service.settings(self.state),
                 service.expand(self.state, ["study:" + self.study, *ids], depth=3, limit=200), service.explain(self.state, "study:" + self.study), service.view(self.state, limit=200),
                 service.connect(self.state, "study:" + self.study, f"experiment:{self.job}/1"), *(service.explain(self.state, name) for name in ids)]
        return found, json.dumps(found, ensure_ascii=False)

    def personal(self):
        """Items of several kinds that quote a word nothing else has."""
        about = ["study:" + self.study]
        made = [self.change("suggest", kind, "zebra key", "zebra text", about=about, source=graph_fixture.SOURCE if kind == "excerpt" else None)["item"] for kind in ("question", "excerpt", "preference")]
        made.append(self.change("link", "study:" + self.study, f"experiment:{self.job}/1", "may_explain", "zebra link", "person")["item"])
        self.change("save_layout", {"positions": {item["item_id"]: {"x": 1, "y": 2, "pinned": True} for item in made}}, "one")
        return made

    def test_temporary_returns_nothing_personal_anywhere(self):
        plain = service.search(self.state, limit=200)["graph"]["total"]
        made = self.personal()
        self.assertEqual(service.search(self.state, limit=200)["graph"]["total"], plain + 3)
        self.change("set_mode", "temporary")
        found, text = self.everything()
        for item in made:
            self.assertNotIn(item["item_id"], text)
            self.ok(service.explain(self.state, item["item_id"]), "unknown_id")
        self.assertNotIn("zebra", text)
        # The workspace itself holds one priority of the person.
        self.assertEqual((found[0]["graph"]["total"], found[1]["graph"]["total"], found[3]["items"], found[4]["layout"], found[9]["chains"]), (plain - 1, 0, [], None, []))
        self.assertFalse([node for node in found[0]["graph"]["nodes"] if node["kind"] == "memory"] + [edge for edge in found[0]["graph"]["edges"] if edge["basis"] in ("person", "model")])
        for answer in found:
            self.assertEqual(answer["mode"], "temporary")
            self.assertIn(service.TEMPORARY, answer["note"])
        self.change("link", "idea:nowhere", "study:" + self.study, "related_to", "", "person", code="mode_refuses")

    def test_temporary_leaves_out_lessons_of_the_daily_reviews(self):
        study = "study:" + self.study
        lesson = {**node("lesson:one"), "source": {"tool": "jarvis_list_lessons", "arguments": {}}}
        with patch.object(service.project, "project", return_value=research([node(study), lesson], [edge("lesson:one", study, "learned_from")])):
            self.assertEqual(service.search(self.state)["graph"]["total"], 3)
            self.change("set_mode", "temporary")
            found = service.search(self.state)["graph"]
        self.assertEqual(([one["id"] for one in found["nodes"]], found["edges"]), ([study], []))

    def test_a_forgotten_item_is_gone_from_every_answer(self):
        for item in self.personal():
            self.assertIn(item["item_id"], self.everything()[1])
            done = self.change("forget", item["item_id"], item["version"])
            self.assertTrue(done["operation"]["not_reached"])
            self.assertNotIn(item["item_id"], self.everything()[1])
        self.assertNotIn("zebra", self.everything()[1])

    def test_no_opinion_changes_a_record(self):
        before = {node["id"]: node for node in service.search(self.state, limit=200)["graph"]["nodes"]}
        self.personal()
        self.change("link", "study:" + self.bad, "study:" + self.study, "may_explain", "This proves it.", "person")
        after = {node["id"]: node for node in service.search(self.state, limit=200)["graph"]["nodes"]}
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertEqual((after["study:" + self.bad]["state"], after["study:" + self.bad]["supports_conclusions"]), ("withdrawn", False))

    def test_reading_changes_no_file(self):
        self.personal()
        before = files(self.state)
        self.everything()
        after = files(self.state)
        self.assertEqual({name for name in {*before, *after} if before.get(name) != after.get(name)} - {name for name in after if name.endswith("graph-index.sqlite3")}, set())

    def test_a_withdrawn_study_that_an_answer_only_names_is_marked(self):
        """In about, in a text, in a link and in the call of a source, whichever answer it is."""
        study, bad = "study:" + self.study, "study:" + self.bad
        marked = "see not_in_good_standing."
        plain = self.change("suggest", "question", "zebra", "Is it worth it?", about=[study])
        self.assertNotIn("not in good standing", plain["note"])
        about = self.change("suggest", "question", "zebra", "Is it worth it?", about=[bad])
        words = self.change("suggest", "question", "zebra", f"Does {self.bad} matter?")
        link = self.change("link", bad, study, "related_to", "", "person")
        for answer in (about, words, link, service.items(self.state), service.explain(self.state, words["item"]["item_id"]), service.search(self.state, "zebra matter"),
                       service.search(self.state, kinds=["idea"])):
            text = json.dumps({**answer, "note": None})
            self.assertEqual((marked in answer["note"], answer["not_in_good_standing"]), (True, [bad]) if self.bad in json.dumps({**answer, "note": None, "not_in_good_standing": None}) else (False, None), text[:300])
            self.assertNotIn(self.bad, answer["note"])
        self.assertIn(marked, service.search(self.state, "zebra matter")["note"])
        # As a node of the graph it says so itself.
        self.assertNotIn(marked, service.expand(self.state, [bad])["note"])
        # The call that opens an edge or record names it too.
        source = {**node("lesson:one"), "source": {"tool": "jarvis_get_run", "arguments": {"run_id": self.bad}}}
        with patch.object(service.project, "project", return_value=research([source])):
            self.assertIn(marked, service.search(self.state)["note"])
        with patch.object(service.standing, "Standing", side_effect=OSError):
            self.assertIn("standing of the studies named here is unknown", service.items(self.state)["note"])

    def test_a_forgotten_end_is_no_unknown_id(self):
        gone = "forgotten:" + RUN(9)
        graph = query.Graph(research([node("idea:a")]), [link(1, "idea:a", gone, value="because"), item(2, about=[gone]), link(3, "idea:a", "idea:b")])
        found, _ = query.search(graph)
        details = {one["id"]: one["detail"] for one in found["edges"]}
        self.assertEqual(details["memory:" + RUN(1)], "What was at its end was forgotten. Note: “because”")
        self.assertEqual(details["memory:" + RUN(3)], "Its end is gone or cannot be read now.")
        self.assertTrue(all("was forgotten" in details[name] for name in details if name != "memory:" + RUN(3)))
        self.assertIsNone(service._absent(self.state, item(2, about=[gone])))
        self.assertIn("1 ID in about belongs to no node", service._absent(self.state, item(2, about=[gone, "idea:b"])))
        self.assertEqual(service.expand(self.state, [gone])["error"]["code"], "unknown_id")

    def test_nothing_is_called_a_study_because_the_journal_lost_entries(self):
        self.change("suggest", "question", "k", f"About {RUN(77)} and {self.study}")
        with patch.object(service.standing, "_lost", return_value=[RUN(1)]):
            self.assertEqual(service.items(self.state)["not_in_good_standing"], ["study:" + self.study])

    def test_a_new_link_needs_two_nodes_and_an_old_one_outlives_them(self):
        study = "study:" + self.study
        self.change("link", "idea:nowhere", study, "related_to", "", "person", code="unknown_item")
        note = self.change("suggest", "question", "k", "v")["item"]
        given = (note["item_id"], study, "related_to", "", "person")
        first = self.ok(service.link(self.state, "again", *given))
        self.change("forget", note["item_id"], note["version"])
        second = self.ok(service.link(self.state, "again", *given))
        self.assertEqual((second["item"], second["operation"]["replayed"]), (first["item"], True))
        edge = next(edge for edge in service.expand(self.state, [study])["graph"]["edges"] if edge["id"] == first["item"]["item_id"])
        self.assertIn("Its start is gone or cannot be read now.", edge["detail"])
        self.assertIn("1 ID in about belongs to no node", self.change("suggest", "question", "k", "v", about=["idea:nowhere"])["note"])

    def test_every_answer_has_the_same_fields_and_no_error_repeats_a_text(self):
        item = self.personal()[0]
        study = "study:" + self.study
        shape = list(service.search(self.state))
        found = [self.change("suggest", "zebra", "k", "v", code="invalid_request"), self.change("suggest", "question", "k", "zebra" * 1000, code="invalid_request"), self.change("suggest", "question", ["zebra"], {"zebra": 1}, code="invalid_request"),
                 self.change("forget", item["item_id"], "zebra", code="changed"), self.change("forget", "zebra", "zebra", code="unknown_item"), self.change("decide", item["item_id"], item["version"], "zebra", code="invalid_request"),
                 self.change("link", study, "zebra", "related_to", "", "person", code="invalid_request"), self.change("link", study, "study:" + self.bad, "zebra", "", "person", code="invalid_request"),
                 self.change("link", study, "study:" + self.bad, "related_to", "zebra" * 1000, "person", code="invalid_request"), self.change("link", study, "study:" + self.bad, "related_to", code="invalid_request"),
                 self.change("set_mode", "zebra", code="invalid_request"), self.ok(service.search(self.state, "x", ["zebra"]), "invalid_request"), self.ok(service.search(self.state, "zebra" * 1000), "invalid_request"),
                 self.ok(service.view(self.state, [study], "zebra"), "invalid_request"), self.ok(service.explain(self.state, "zebra"), "invalid_request"), self.ok(service.expand(self.state, ["idea:zebra"]), "unknown_id"),
                 self.ok(service.connect(self.state, "idea:zebra", "idea:b"), "unknown_id"), self.ok(service.suggest(self.state, "t-1", "question", "zebra", "zebra other"), "operation_conflict"),
                 self.ok(service.suggest(self.state, None, "question", "zebra", "zebra"), "invalid_request")]
        with patch.object(service.project, "project", side_effect=RuntimeError("zebra")):
            found.append(self.ok(service.search(self.state), "internal_error"))
        for answer in found:
            self.assertEqual(list(answer), shape)
            self.assertNotIn("zebra", json.dumps(answer))

    def test_the_rule_of_the_reports_judges_the_jobs(self):
        from lab import service as jobs
        self.assertEqual(service._judged(self.state), {f"job:{self.job}": jobs.report(self.state, self.job)["report"]["conclusion"]["outcome"]})

    def test_the_text_list_says_what_is_withdrawn_and_what_is_an_opinion(self):
        self.personal()
        text = service.lines(service.view(self.state, limit=200))
        self.assertIn(f"- study:{self.bad} [withdrawn, recorded]", text)
        self.assertIn("[opinion of a person, active]", text)

    def test_the_list_in_parts(self):
        made = [self.change("suggest", "question", f"k{number}", "v" * 600 if number == 3 else "v")["item"] for number in range(7)]
        whole = [one["item_id"] for one in service.items(self.state)["items"]]
        seen, before = [], None
        while len(seen) < len(whole):
            found = self.ok(service.items(self.state, limit=3, before=before))
            self.assertEqual(found["total"], len(whole))
            seen += [one["item_id"] for one in found["items"]]
            before = seen[-1]
        self.assertEqual(seen, whole)
        self.ok(service.items(self.state, before="memory:" + RUN(5)), "unknown_item")
        self.ok(service.items(self.state, before=5), "invalid_request")
        for one in service.items(self.state)["items"]:
            self.assertEqual(one["version"] is None, one["value"].endswith("…"))
        shown = service.explain(self.state, made[3]["item_id"])["item"]["memory"]
        self.assertEqual((shown["version"], shown["value"]), (made[3]["version"], "v" * 600))

    def test_earlier_texts_are_kept_and_shown(self):
        one = self.change("suggest", "question", "k", "zebra one", said_by="person")["item"]
        done = self.change("correct", one["item_id"], one["version"], "zebra two")
        self.assertIn("earlier texts are kept", done["note"])
        self.assertEqual((done["item"]["earlier"], service.items(self.state)["items"][0]["earlier"]), (1, 1))
        memory = service.explain(self.state, one["item_id"])["item"]["memory"]
        self.assertEqual([text["value"] for text in memory["earlier_texts"]], ["zebra one"])
        self.assertTrue(memory["earlier_texts"][0]["at"])
        self.change("forget", one["item_id"], done["item"]["version"])
        self.assertNotIn("zebra", self.everything()[1])

    def test_a_waiting_preference_loses_its_earlier_text_when_it_is_confirmed(self):
        one = self.change("suggest", "preference", "k", "v one")["item"]
        done = self.change("correct", one["item_id"], one["version"], "v two")
        self.assertIn("until the item is decided on or forgotten", done["note"])
        done = self.change("decide", one["item_id"], done["item"]["version"], "confirm")
        self.assertEqual((done["item"]["value"], done["item"]["earlier"]), ("v two", 0))

    def test_what_the_person_asked_to_keep(self):
        self.assertEqual(self.change("suggest", "question", "k", "v", said_by="person")["item"]["status"], "active")
        self.assertEqual(self.change("suggest", "summary", "", "v", source=graph_fixture.SOURCE)["item"]["status"], "suggested")
        self.assertIn("jarvis_remember", self.change("suggest", "preference", "k", "v", said_by="person", code="invalid_request")["error"]["message"])
        self.change("suggest", "question", "k", "v", said_by="zebra", code="invalid_request")

    def test_an_operation_id_is_the_same_with_spaces_around_it(self):
        first = self.ok(service.suggest(self.state, " op ", "question", "k", "v"))
        second = self.ok(service.suggest(self.state, "op", "question", "k", "v"))
        self.assertEqual((first["operation"]["operation_id"], second["operation"]), ("op", {**first["operation"], "replayed": True}))
        study = "study:" + self.study
        first = self.ok(service.link(self.state, "l ", study, "study:" + self.bad, "related_to", "", "person"))
        self.assertTrue(self.ok(service.link(self.state, " l", study, "study:" + self.bad, "related_to", "", "person"))["operation"]["replayed"])

    def test_layouts(self):
        for name in ("one", "two"):
            self.change("save_layout", {}, name)
        self.assertEqual(sorted(self.ok(service.layouts(self.state))["layout"]["names"]), ["one", "two"])
        self.change("delete_layout", "one")
        self.change("delete_layout", "one", code="unknown_item")
        self.assertEqual(service.layouts(self.state)["layout"]["names"], ["two"])
        self.change("save_layout", {"labels": {}}, "one", code="invalid_request")

    def test_a_layout_keeps_only_nodes_that_exist(self):
        study, place = "study:" + self.study, {"x": 1, "y": 2, "pinned": True}
        note = self.change("suggest", "question", "k", "v")["item"]["item_id"]
        value = {"positions": {study: place, note: place, "idea:zebra": place, "memory:" + RUN(5): place}}
        saved = self.ok(service.save_layout(self.state, "one-save", value))
        self.assertIn("2 positions not saved", saved["note"])
        self.assertNotIn("zebra", json.dumps(saved))
        self.assertEqual(service.layout(self.state)["layout"]["positions"], {study: place, note: place})
        self.assertFalse([path for path in self.state.rglob("*") if path.is_file() and b"idea:zebra" in path.read_bytes()])
        item = service.explain(self.state, note)["item"]["memory"]
        self.change("forget", note, item["version"])
        self.assertTrue(self.ok(service.save_layout(self.state, "one-save", value))["operation"]["replayed"])
        self.assertNotIn("not saved", self.change("save_layout", {"positions": {study: place}})["note"])

    def test_a_correction_does_not_move_an_item_in_the_list(self):
        made = [self.change("suggest", "question", f"k{number}", "v")["item"] for number in range(3)]
        before = [one["item_id"] for one in service.items(self.state)["items"]]
        self.change("correct", made[0]["item_id"], made[0]["version"], "w")
        self.assertEqual([one["item_id"] for one in service.items(self.state)["items"]], before)

    def test_a_damaged_file_blocks_only_what_it_holds(self):
        self.personal()
        folder = next(self.state.rglob("memory.sqlite3")).parent
        with patch.object(service.personal, "unreadable", return_value=["daily.sqlite3 cannot be read."]):
            for answer in (service.items(self.state), service.search(self.state), service.gaps(self.state)):
                self.assertIn("daily.sqlite3 cannot be read.", answer["missing"])
        (folder / "memory.sqlite3").write_bytes(b"no database, but long enough to be read as one" * 100)
        found = self.ok(service.search(self.state, limit=200))
        self.assertGreater(found["graph"]["total"], 5)
        self.assertEqual((found["mode"], [one for one in found["graph"]["nodes"] if one["kind"] == "memory"]), (None, []))
        self.assertIn("Personal memory cannot be read now", " ".join(found["missing"]))
        self.ok(service.items(self.state), "storage_unavailable")

    def test_the_text_list_keeps_the_reading_direction(self):
        self.change("suggest", "question", "k", "v", said_by="person")
        found = service.search(self.state, kinds=["memory"])
        found["graph"]["nodes"][0]["label"] = "safe\u202egnp.exe\u2066\u200f\x1b[31m 👩\u200d💻"
        self.assertIn("safegnp.exe[31m 👩\u200d💻", service.lines(found))

    # ---------------------------------------------------------------- the command

    def run_command(self, *words, given=b"", **more):
        environment = {**os.environ, "JARVIS_STATE_DIR": str(self.state), "PYTHONDONTWRITEBYTECODE": "1", **more}
        environment.pop("PYTHONUTF8", None)
        done = subprocess.run([sys.executable, "-B", str(ROOT / "graph" / "service.py"), *words], input=given, capture_output=True, env=environment, timeout=120)
        self.assertEqual((done.returncode, done.stderr, done.stdout.count(b"\n")), (0, b"", 1), (words, given[:80], done.stderr[-500:]))
        return json.loads(done.stdout)

    def test_the_command_always_prints_one_answer(self):
        shape = list(service.search(self.state))
        for words, given, code in ((("search",), b"", None), (("search",), b"  ", None), (("search",), b"\xef\xbb\xbf{}", None), (("search",), b"{", "invalid_json"), (("search",), b"[]", "invalid_json"),
                                   (("search",), b"\xff\xfe", "invalid_json"), (("search",), b'{"limit": NaN}', "invalid_json"), (("search",), b"[" * 200_000, "invalid_json"), (("search",), b'{"text": "\\ud800"}', "invalid_json"),
                                   (("search",), b'{"text": "' + b"x" * 1_100_000 + b'"}', "too_large"), (("search",), b'{"limit": 1' + b"0" * 5000 + b"}", "invalid_json"), (("search",), b'{"zebra": 1}', "invalid_request"),
                                   (("expand",), b"{}", "invalid_request"), (("zebra",), b"", "unknown_action"), ((), b"", "unknown_action"), (("search", "zebra"), b"", "unknown_action"), (("state",), b"", "unknown_action"),
                                   (("save-layout",), b'{"operation_id": "l", "value": {}}', None),
                                   (("decide",), b'{"at_host": true, "operation_id": "a", "item_id": "b", "version": "c", "decision": "confirm"}', "invalid_request")):
            found = self.run_command(*words, given=given)
            self.assertEqual(((found["error"] or {}).get("code"), list(found)), (code, shape), (words, given[:60]))
            self.assertNotIn("zebra", json.dumps(found))
        self.assertEqual(self.run_command("search", JARVIS_STATE_DIR="relative")["error"]["code"], "invalid_request")
        self.assertEqual(self.run_command("search", JARVIS_PRINCIPAL="")["error"]["code"], "identity_invalid")
        self.assertEqual(self.run_command("search", JARVIS_GRAPH="off")["error"]["code"], "switched_off")
        for action in ("search", "settings"):
            self.assertEqual(self.run_command(action, JARVIS_GRAPH="Off")["error"], {"code": "invalid_request", "message": "Set JARVIS_GRAPH to on or off."})
        self.change("set_mode", "temporary")
        self.assertEqual(self.run_command("settings", JARVIS_GRAPH="off")["settings"]["mode"], "temporary")
        self.assertEqual(self.run_command("set_mode", given=b'{"operation_id": "s-1", "mode": "manual"}', JARVIS_GRAPH="off")["settings"]["mode"], "manual")
        self.assertEqual(self.run_command("set_mode", given=b'{"operation_id": "s-2", "mode": "suggest"}', JARVIS_GRAPH="off", JARVIS_POLICY_FILE=str(self.state / "none.json"))["error"]["code"], "switched_off")
        self.assertEqual(self.run_command("items", JARVIS_POLICY_FILE=str(self.state / "none.json"))["error"]["code"], "switched_off")

    def test_wrong_types_are_refused_and_change_nothing(self):
        before = files(self.state)
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)}):
            for name, call in service.ACTIONS.items():
                names = [one for one in service.inspect.signature(call).parameters if one not in ("state", "at_host")]
                for value in (None, 5, -1.5, True, "zebra", "", [], ["zebra"], [None], [[]], {}, {"zebra": {}}):
                    found = service.command([name], json.dumps(dict.fromkeys(names, value)).encode())
                    if found["error"]:
                        self.assertIn(found["error"]["code"], ("invalid_request", "unknown_id", "unknown_item"), (name, value, found["error"]))
                        self.assertNotIn("zebra", json.dumps(found["error"]))
        after = files(self.state)
        self.assertEqual({name for name in before if after.get(name) != before[name]}, set())

    def test_only_the_command_acts_at_the_host(self):
        self.change("set_mode", "automatic", code="mode_too_high")
        found = self.run_command("set_mode", given=json.dumps({"operation_id": "h-1", "mode": "automatic", "highest": "automatic"}).encode())
        self.assertEqual((found["error"], found["settings"]["mode"], found["settings"]["highest_mode"]), (None, "automatic", "automatic"))
        item = self.change("suggest", "question", "k", "Warum? 你好")["item"]
        lowered = self.run_command("set_mode", given=b'{"operation_id": "h-3", "highest": "suggest"}')
        self.assertEqual((lowered["error"], lowered["settings"]["mode"], lowered["settings"]["highest_mode"]), (None, "suggest", "suggest"))
        done = self.run_command("decide", given=json.dumps({"operation_id": "h-2", "item_id": item["item_id"], "version": item["version"], "decision": "confirm"}).encode())
        self.assertEqual((done["item"]["value"], done["item"]["status"], done["item"]["confirmed_at_host"]), ("Warum? 你好", "active", True))
        item = self.change("suggest", "question", "k", "Why?")["item"]
        self.assertFalse(self.change("decide", item["item_id"], item["version"], "confirm")["item"]["confirmed_at_host"])


class Fixtures(unittest.TestCase):
    def test_the_fixtures_are_what_the_service_answers_today(self):
        """Apart from IDs, hashes, times and the order they give. If this fails, run ``python tests/graph_fixture.py docs/graph-contract``."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as made:
            subprocess.run([sys.executable, "-B", str(ROOT / "tests" / "graph_fixture.py"), made], check=True, capture_output=True)

            def plain(folder):
                changing = r"[0-9a-f]{64}|[0-9a-f]{32}|\d{4}-\d\d-\d\dT[0-9:.+]+"
                return {path.name: sorted(line.rstrip(",") for line in re.sub(changing, "*", path.read_text(encoding="utf-8")).splitlines()) for path in Path(folder).glob("*.json")}
            self.assertEqual(plain(made), plain(ROOT / "docs" / "graph-contract"))


class Searches(SearchCase):
    """Searches on registered datasets are judged by the rule of their reports, as far as that goes without the later periods."""

    def judged(self, *jobs):
        """What the graph says about these jobs, and the tries it counted for each."""
        from lab import report
        counted, conclude = {}, report.conclude

        def noted(experiments, tries, *rest):
            counted[experiments[0]["evidence_id"].partition("/")[0]] = tries
            return conclude(experiments, tries, *rest)
        with patch.object(report, "conclude", noted), patch("lab.panel.Study.later", side_effect=AssertionError("the graph calculated the later periods")):
            found = service._judged(self.state)
        return [found[f"job:{job}"] for job in jobs], [counted[job] for job in jobs]

    def ended(self, name, rows, through=None, formulas=("$close",)):
        self.register(name, rows, through)
        job = self.start(name, attempts=len(formulas))
        for formula in formulas:
            self.propose(job, formula)
        return job

    def test_only_the_report_decides_about_a_search_that_has_a_passing_experiment(self):
        good, bad, late = self.ended("good", panel(effect=0.02)), self.ended("bad", panel(seed=5)), self.ended("late", panel(seed=7, effect=0.012, late_effect=-0.012))
        self.assertEqual(self.judged(good, bad, late)[0], ["report_needed", "no_candidate", "report_needed"])
        self.assertEqual([self.report(job)["conclusion"]["outcome"] for job in (good, bad, late)], ["worth_review", "no_candidate", "no_candidate"])
        found = service.gaps(self.state)
        self.assertIsNone(found["error"])
        self.assertEqual({gap["ids"][0]: gap["kind"] for gap in found["gaps"] if gap["ids"][0].startswith("job:")},
                         {f"job:{good}": "search_to_report", f"job:{late}": "search_to_report", f"job:{bad}": "job_without_candidate"})

    def test_a_search_that_an_idea_took_up_waits_for_nobody(self):
        job, other = self.ended("good", panel(effect=0.02)), self.ended("late", panel(seed=7, effect=0.012, late_effect=-0.012))
        plan = {"study_type": "portfolio", "claim": "estimate", "expected_effect": "0.40", "effect_basis": "The later periods.", "variability": "2.5", "variability_basis": "The later periods.",
                "expected_observations": 40, "earlier_looks": [], "attempts_elsewhere": {"count": 0, "note": "None."}, "search": {"job_id": job, "attempt": 1}}
        self.assertEqual(self.judged(job, other)[0], ["report_needed", "report_needed"])
        profiles.create_profile(self.state, "equity-events", {"question": "Does the score pay?", "hypothesis": "It does.", "universe": "Listed shares", "market": ["equities"], "evidence_plan": plan}, "idea-1")
        self.assertEqual(self.judged(job, other)[0], ["not_finished", "report_needed"])
        self.assertEqual([gap["ids"] for gap in service.gaps(self.state)["gaps"] if gap["kind"] == "search_to_report"], [[f"job:{other}"]])

    def test_an_open_search_is_not_judged(self):
        self.register("good", panel(effect=0.02))
        job = self.start("good", attempts=3)
        self.propose(job, "$close")
        self.assertEqual(self.judged(job)[0], ["not_finished"])

    def test_tries_on_a_copy_of_the_data_count_as_in_the_report(self):
        rows, through = with_holdout(panel(effect=0.02))
        jobs = [self.ended("first", rows, through, ("$close", "$volume")), self.ended("copy", rows[::-1], through), self.ended("other", panel(seed=9))]
        self.assertEqual(self.judged(*jobs)[1], [3, 3, 1])
        self.assertEqual([self.report(job)["tries"]["counted"] for job in jobs], [3, 3, 1])


if __name__ == "__main__":
    unittest.main()

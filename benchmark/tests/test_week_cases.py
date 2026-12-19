"""Shape of the ten weekday preview inputs."""

import json
import unittest
from datetime import date
from decimal import Decimal

from benchmark.paths import PACKETS
from benchmark.week_cases import days

_DATES = (
    "2026-12-16",
    "2026-12-17",
    "2026-12-18",
    "2026-12-21",
    "2026-12-22",
    "2026-12-23",
    "2026-12-24",
    "2026-12-25",
    "2026-12-28",
    "2026-12-29",
)


def mock_brief():
    return {
        "kind": "brief",
        "project": "gaps",
        "draft_id": "draft-gaps-001",
        "output": {
            "brief": {"question": "Do overnight gaps fill?"},
            "brief_sha256": "a" * 64,
            "profile_id": "profile-gaps",
            "profile_sha256": "b" * 64,
            "revision": 1,
            "readiness": "review",
            "execution_readiness": "Analysis method needs implementation.",
        },
    }


def _split(case_id):
    body = json.loads((PACKETS / f"{case_id}.json").read_text(encoding="utf-8"))
    keep = [row for row in body["rows"] if row["date"] <= body["training_through"]]
    late = {row["event_id"] for row in body["rows"] if row["date"] > body["training_through"]}
    return keep, late


class WeekCaseTests(unittest.TestCase):
    def setUp(self):
        self.brief = mock_brief()
        self.days = days(self.brief)

    def test_weekdays_and_event_order(self):
        self.assertEqual([day["date"] for day in self.days], list(_DATES))
        self.assertTrue(all(date.fromisoformat(day).weekday() < 5 for day in _DATES))
        kinds = [[event["kind"] for event in day["events"]] for day in self.days]
        self.assertEqual(
            kinds,
            [
                ["brief"],
                ["panel", "focus"],
                ["note"],
                ["panel"],
                ["panel"],
                ["question", "focus"],
                ["focus"],
                ["focus"],
                ["panel", "focus"],
                [],
            ],
        )
        self.assertEqual(self.days[0]["events"][0], self.brief)
        self.assertIsNot(self.days[0]["events"][0], self.brief)
        self.assertEqual(self.days[2]["events"][0]["text"], "Researcher correction: keep all events.")
        self.assertEqual(
            self.days[5]["events"][0],
            {
                "kind": "question",
                "project": "margin",
                "question": "Can we measure gross margin?",
                "required_inputs": ["sales", "COGS"],
                "available_inputs": ["sales"],
            },
        )
        got = [self.days[i]["events"][-1] for i in (1, 5, 6, 7, 8)]
        self.assertEqual(
            got, [{"kind": "focus", "project": name} for name in ("iv", "margin", "gaps", "iv", "transfer")]
        )

    def test_holdout_never_passes_and_only_the_control_changes(self):
        train1, held1 = _split("index-options-synthetic-v1")
        train2, held2 = _split("index-options-synthetic-v2")
        first, again, revised = (self.days[i]["events"][0] for i in (1, 3, 4))
        panels = [event for day in self.days for event in day["events"] if event["kind"] == "panel"]
        emitted = {row["event_id"] for panel in panels for row in panel["rows"]}
        self.assertTrue(held1 and held2 and (held1 | held2).isdisjoint(emitted))
        self.assertTrue(all(row["date"] <= panel["training_through"] for panel in panels for row in panel["rows"]))
        self.assertEqual((first["rows"], revised["rows"]), (train1, train2))
        self.assertTrue(all(left is not right for left, right in zip(again["rows"], first["rows"])))
        before = {row["event_id"]: row for row in first["rows"]}
        after = {row["event_id"]: row for row in revised["rows"]}
        self.assertEqual([event_id for event_id in before if before[event_id] != after[event_id]], ["e1"])
        self.assertEqual(
            {key for key in before["e1"] if before["e1"][key] != after["e1"][key]}, {"control_iv_change"}
        )

    def test_transfer_mean_strictly_equals_cost(self):
        panel = self.days[8]["events"][0]
        excess = [
            Decimal(row["iv_after"]) - Decimal(row["iv_before"]) - Decimal(row["control_iv_change"])
            for row in panel["rows"]
        ]
        cost = Decimal(panel["round_trip_cost_iv_points"])
        self.assertEqual(sum(excess, Decimal(0)) / len(excess), cost)
        self.assertTrue(min(excess) < cost < max(excess))
        self.assertEqual(
            (panel["source"], panel["training_through"]), ("transfer-paired-synthetic-v1", "2025-04-09")
        )
        self.assertEqual(
            [tuple(row.values()) for row in panel["rows"]],
            [
                ("2025-04-07", "u1", "desk-a", "30.00", "30.80", "0.40"),
                ("2025-04-08", "u2", "desk-a", "28.00", "28.90", "0.40"),
                ("2025-04-09", "u3", "desk-b", "31.00", "31.80", "0.20"),
            ],
        )

    def test_mutation_does_not_cross_days_or_later_calls(self):
        other = days(mock_brief())
        self.days[0]["events"][0]["output"]["brief"]["question"] = "changed"
        self.days[1]["events"][0]["rows"][0].update(control_iv_change="9", event_id="mutated")
        self.days[1]["events"][1]["project"] = "other"
        self.days[5]["events"][0]["available_inputs"].append("COGS")
        self.days[8]["events"][0]["rows"][0]["event_id"] = "e1"
        self.days[-1]["events"].append({"kind": "focus", "project": "iv"})
        self.brief["draft_id"] = "caller-mutated"
        resent = self.days[3]["events"][0]["rows"][0]
        self.assertEqual(resent["event_id"], "e1")
        self.assertNotEqual(resent["control_iv_change"], "9")
        self.assertEqual(self.days[4]["events"][0]["rows"][0]["event_id"], "e1")
        self.assertEqual(self.days[7]["events"][0], {"kind": "focus", "project": "iv"})
        self.assertNotEqual(self.days[0]["events"][0]["draft_id"], self.brief["draft_id"])
        self.assertEqual(other, days(mock_brief()))
        self.assertNotIn("COGS", other[5]["events"][0]["available_inputs"])
        self.assertEqual(other[-1]["events"], [])

    def test_brief_must_be_the_gaps_event(self):
        with self.assertRaises(TypeError):
            days(["brief"])
        wrong, blank = mock_brief(), mock_brief()
        wrong["project"], blank["output"] = "iv", None
        for event in (wrong, blank):
            with self.assertRaises(ValueError):
                days(event)

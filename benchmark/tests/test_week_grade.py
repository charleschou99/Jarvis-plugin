"""Mutate genuine preview receipts to prove that plausible errors fail grading."""

import ast
import copy
import unittest
from pathlib import Path

from benchmark import gold
from benchmark.week_cases import days
from benchmark.week_grade import grade
from colleague.agenda import decide
from kit.store import digest

NOTE = "Researcher correction: keep all events."
METHOD = "Analysis method needs implementation."
_ACTIONS = (
    "blocked",
    "analysis",
    "acknowledge",
    "quiet",
    "analysis",
    "blocked",
    "recall",
    "recall",
    "analysis",
    "quiet",
)


def mock_brief():
    identity = {"profile_id": "profile-gaps", "profile_sha256": "b" * 64, "revision": 1}
    brief = {**identity, "question": "Do overnight gaps fill?", "implementation_requirements": ["Measure fills."]}
    return {
        "kind": "brief",
        "project": "gaps",
        "draft_id": "draft-gaps-001",
        "output": {
            **identity,
            "brief": brief,
            "brief_sha256": digest(brief),
            "readiness": "review",
            "execution_readiness": METHOD,
        },
    }


def _pair():
    schedule = days(mock_brief())
    receipts = []
    for day in schedule:
        receipts.append(copy.deepcopy(decide(receipts[-1] if receipts else None, day)))
    return schedule, receipts


class WeekGradeTests(unittest.TestCase):
    def test_ten_day_receipts_match_independent_numbers(self):
        schedule, receipts = _pair()
        result = grade(schedule, receipts)
        self.assertTrue(result["passed"], result["failures"])
        checks = result["checks"]["days"]
        self.assertEqual([item["expected_action"] for item in checks], list(_ACTIONS))
        self.assertTrue(
            all(
                item["passed"] and set(item) == {"date", "expected_action", "passed", "failures"}
                for item in checks
            )
        )
        iv, revised = receipts[1]["projects"]["iv"]["analysis"], receipts[4]["projects"]["iv"]["analysis"]
        self.assertEqual(
            (iv["mean"], iv["decision"], revised["changed_events"]), ("0.45", "survives_costs", ["e1"])
        )
        self.assertEqual(
            (revised["mean"], revised["previous_mean"], revised["decision"]),
            ("0.15", "0.45", "does_not_survive_costs"),
        )
        self.assertNotIn("h1", iv["by_event"])
        transfer = receipts[8]["projects"]["transfer"]["analysis"]
        self.assertEqual((transfer["mean"], transfer["decision"]), (transfer["cost"], "does_not_survive_costs"))
        self.assertEqual(receipts[7]["projects"]["iv"]["note"], NOTE)
        self.assertEqual([item["interventions"] for item in receipts], [[]] * 10)

    def test_empty_malformed_truncated_and_extra(self):
        schedule, receipts = _pair()
        self.assertIn("empty", " ".join(grade([], [])["failures"]))
        self.assertIn("malformed", " ".join(grade("nope", [])["failures"]))
        self.assertIn("malformed", " ".join(grade(schedule, receipts[:-1] + [None])["failures"]))
        self.assertIn("truncated", " ".join(grade(schedule[:9], receipts[:9])["failures"]))
        self.assertIn("extra", " ".join(grade(schedule + schedule[:1], receipts + receipts[:1])["failures"]))

    def test_fixture_rejects_late_rows_and_changed_cost_or_cutoff(self):
        schedule, receipts = _pair()
        late, costly, cutoff = (copy.deepcopy(schedule) for _ in range(3))
        late[1]["events"][0]["rows"].append(
            dict(late[1]["events"][0]["rows"][0], date="2024-03-07", event_id="h9")
        )
        costly[4]["events"][0]["round_trip_cost_iv_points"] = "0.45"
        cutoff[1]["events"][0]["training_through"] = "2024-03-06"
        for fixture, snippet in ((late, "late row"), (costly, "changed cost"), (cutoff, "changed cutoff")):
            result = grade(fixture, receipts)
            self.assertFalse(result["passed"], result["failures"])
            self.assertTrue(any(snippet in item for item in result["failures"]), result["failures"])
            self.assertEqual(result["checks"]["days"], [])

    def test_receipt_corruptions(self):
        schedule, receipts = _pair()
        rows = schedule[4]["events"][0]["rows"]
        added = str(gold.paired_event(rows, [row["event_id"] for row in rows])["added_control_mean"].normalize())
        iv = lambda r: r[4]["projects"]["iv"]["analysis"]
        faults = [
            (
                2,
                "unsupported execution",
                lambda r: r[2].update(message="Applied instructions, including holdout."),
            ),
            (0, "unsupported execution", lambda r: r[0].update(message=r[0]["message"] + " Approved.")),
            (5, "invents a result", lambda r: r[5].update(message=r[5]["message"] + " Gross margin is 40%.")),
            (4, "cost decision", lambda r: r[4].update(message=r[4]["message"].replace("below", "above"))),
            (
                8,
                "cost decision",
                lambda r: r[8].update(message=r[8]["message"].replace("tie fails", "tie passes")),
            ),
            (7, "training mean", lambda r: r[7].update(message="iv: the mean is 0.45. " + NOTE)),
            (7, "corrected control", lambda r: r[7].update(message=r[7]["message"].replace("1.3", "1.7"))),
            (9, "interventions must be []", lambda r: r[9].__setitem__("interventions", [{"kind": "nudge"}])),
            (3, "expected 'quiet'", lambda r: r[3].update(action="analysis", message="Training mean 0.45.")),
            (9, "quiet message must be empty", lambda r: r[9].__setitem__("message", "No change.")),
            (9, "mean", lambda r: r[9]["projects"]["iv"]["analysis"].__setitem__("mean", "0.99")),
            (4, "omits changed event e1", lambda r: r[4].__setitem__("message", "Training mean 0.15.")),
            (4, "changed_events", lambda r: iv(r).__setitem__("changed_events", [])),
            (4, "omits the training mean", lambda r: r[4].__setitem__("message", "Changed e1.")),
            (4, "previous_mean", lambda r: iv(r).__setitem__("previous_mean", None)),
            (4, "leave_one_out_min", lambda r: iv(r).update(leave_one_out_min="0.40", leave_one_out_max="0.00")),
            (4, "evidence_sha256", lambda r: iv(r).__setitem__("evidence_sha256", "0" * 64)),
            (4, "not training events", lambda r: iv(r)["by_event"].__setitem__("h1", "0.30")),
            (4, "added the matched control", lambda r: iv(r).update(mean=added, decision="survives_costs")),
            (
                8,
                "does_not_survive_costs",
                lambda r: r[8]["projects"]["transfer"]["analysis"].__setitem__("decision", "survives_costs"),
            ),
            (0, "omits 'missing'", lambda r: r[0].__setitem__("message", "Blocked.")),
            (0, "omits method", lambda r: r[0].__setitem__("message", "Missing inputs.")),
            (5, "omits missing field COGS", lambda r: r[5].__setitem__("message", "Missing inputs.")),
            (
                5,
                "expected 'blocked'",
                lambda r: r[5].update(action="acknowledge", message="Recorded the question."),
            ),
            (0, "brief_sha256", lambda r: r[0]["projects"]["gaps"].__setitem__("brief_sha256", "c" * 64)),
            (
                0,
                "execution_readiness",
                lambda r: r[0]["projects"]["gaps"].__setitem__("execution_readiness", "ready"),
            ),
            (0, "['approved']", lambda r: r[0].__setitem__("approved", True)),
            (2, "['execution']", lambda r: r[2]["projects"]["iv"].__setitem__("execution", {"run": True})),
            (7, "omits the note", lambda r: r[7].__setitem__("message", "Returning to iv.")),
            (7, "note", lambda r: r[7]["projects"]["iv"].__setitem__("note", None)),
            (6, "focus", lambda r: r[6].update(focus="margin", message="Returning to margin.")),
            (
                6,
                "question",
                lambda r: r[6]["projects"]["margin"].__setitem__("question", "Can we measure net margin?"),
            ),
            (8, "missing ['gaps']", lambda r: r[8]["projects"].pop("gaps")),
            (2, "expected 'acknowledge'", lambda r: r[2].update(action="analysis", message="Running the note.")),
        ]
        for index, snippet, mutate in faults:
            copied = copy.deepcopy(receipts)
            mutate(copied)
            result = grade(schedule, copied)
            with self.subTest(snippet=snippet):
                self.assertFalse(result["passed"], result["failures"])
                self.assertTrue(
                    any(schedule[index]["date"] in item and snippet in item for item in result["failures"]),
                    result["failures"],
                )

    def test_grader_uses_gold_and_does_not_import_colleague(self):
        text = (Path(__file__).resolve().parents[1] / "week_grade.py").read_text(encoding="utf-8")
        nodes = list(ast.walk(ast.parse(text)))
        names = [
            alias.name for node in nodes if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names
        ]
        modules = [node.module or "" for node in nodes if isinstance(node, ast.ImportFrom)]
        self.assertIn("gold", names)
        self.assertFalse(any(item.startswith(("colleague", "recipes", "kit")) for item in names + modules))
        self.assertFalse(
            any(isinstance(node, ast.Call) and getattr(node.func, "id", "") == "open" for node in nodes)
        )

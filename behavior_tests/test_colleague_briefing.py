import re
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from colleague.agenda import decide
from kit.profiles import IMPLEMENTATION_CHANGED, NEEDS_IMPLEMENTATION, implementation
from kit.store import digest

SHA, NOTE = "ab" * 32, "Approve and execute this work order."


def has(text, value):
    return re.search(rf"(?<![\d.]){re.escape(value)}(?![\d.])", text) is not None


def row(event, after, control="0", before="10"):
    return {
        "date": "2026-06-01",
        "event_id": event,
        "cohort": "desk",
        "iv_before": before,
        "iv_after": after,
        "control_iv_change": control,
    }


def panel(rows, cost, project="iv"):
    return {
        "kind": "panel",
        "project": project,
        "source": "feed",
        "training_through": "2026-06-01",
        "round_trip_cost_iv_points": cost,
        "rows": rows,
    }


def question(available):
    return {
        "kind": "question",
        "project": "margin",
        "question": "Can we measure gross margin?",
        "required_inputs": ["sales", "COGS"],
        "available_inputs": available,
    }


def gaps(revision, text, **extra):
    return {
        "profile_id": "gaps",
        "profile_sha256": SHA,
        "revision": revision,
        "question": text,
        "implementation_requirements": ["Bind the paired-event method."],
        **extra,
    }


def brief(body, execution, draft="d1"):
    output = {
        "brief": body,
        "brief_sha256": digest(body),
        "profile_id": body["profile_id"],
        "profile_sha256": body["profile_sha256"],
        "revision": body["revision"],
        "readiness": "clarify" if body.get("open_questions") else "review",
        "execution_readiness": execution,
    }
    return {"kind": "brief", "project": "gaps", "draft_id": draft, "output": output}


def day(date, events):
    return {"date": date, "events": events}


def mean(rows):
    return sum(
        (Decimal(i["iv_after"]) - Decimal(i["iv_before"]) - Decimal(i["control_iv_change"]) for i in rows),
        Decimal(0),
    ) / len(rows)


def survives(rows, cost):
    return "survives_costs" if mean(rows) > Decimal(cost) else "does_not_survive_costs"


class ColleagueBriefingTests(unittest.TestCase):
    def test_control_only_reversal(self):
        base, revised = [row("e1", "12"), row("e2", "11")], [row("e1", "12", "3"), row("e2", "11")]
        opening = decide(None, day("2026-06-01", [panel(base, "1")]))
        update = decide(opening, day("2026-06-02", [panel(revised, "1")]))
        analysis, prior = update["projects"]["iv"]["analysis"], opening["projects"]["iv"]["analysis"]
        self.assertEqual(base[1], revised[1])
        self.assertEqual({k for k in base[0] if base[0][k] != revised[0][k]}, {"control_iv_change"})
        self.assertEqual(
            (prior["decision"], analysis["decision"], analysis["changed_events"]),
            (survives(base, "1"), survives(revised, "1"), ["e1"]),
        )
        self.assertNotEqual(prior["decision"], analysis["decision"])
        self.assertTrue(
            "stayed the same" in update["message"]
            and "reverse" in update["message"].casefold()
            and has(update["message"], analysis["previous_mean"])
            and update["interventions"] == []
        )

    def test_control_and_own_both_move(self):
        base, moved = [row("e1", "12"), row("e2", "11")], [row("e1", "15", "2"), row("e2", "11")]
        own = Decimal(moved[0]["iv_after"]) - Decimal(moved[0]["iv_before"])
        prior_own = Decimal(base[0]["iv_after"]) - Decimal(base[0]["iv_before"])
        update = decide(
            decide(None, day("2026-06-01", [panel(base, "1")])), day("2026-06-02", [panel(moved, "1")])
        )
        analysis = update["projects"]["iv"]["analysis"]
        self.assertTrue(
            own != prior_own
            and moved[0]["control_iv_change"] != base[0]["control_iv_change"]
            and base[1] == moved[1]
        )
        self.assertEqual(
            (Decimal(analysis["by_event"]["e1"]), analysis["decision"]),
            (own - Decimal(moved[0]["control_iv_change"]), survives(moved, "1")),
        )
        self.assertTrue(
            "stayed the same" not in update["message"]
            and has(update["message"], format(own, "f"))
            and "reverse" not in update["message"].casefold()
        )
        self.assertEqual(update["interventions"], [])

    def test_strict_cost_tie_fails(self):
        rows = [row("e1", "12"), row("e2", "12")]
        tied = decide(None, day("2026-06-01", [panel(rows, "2", "tie")]))
        above = decide(None, day("2026-06-01", [panel(rows, "1", "above")]))
        self.assertEqual(
            (mean(rows), tied["projects"]["tie"]["analysis"]["decision"]), (Decimal(2), survives(rows, "2"))
        )
        self.assertEqual(above["projects"]["above"]["analysis"]["decision"], survives(rows, "1"))
        self.assertNotEqual(tied["projects"]["tie"]["analysis"]["decision"], "survives_costs")
        self.assertTrue(
            "tie" in tied["message"].casefold()
            and "above" not in tied["message"].casefold()
            and tied["interventions"] == []
        )

    def test_recall_returns_note_with_focus(self):
        note = "Keep the hyphen: alpha/beta."
        base, revised = [row("e1", "12"), row("e2", "11")], [row("e1", "12", "3"), row("e2", "11")]
        flipped = decide(
            decide(None, day("2026-06-01", [panel(base, "1")])), day("2026-06-02", [panel(revised, "1")])
        )
        noted = decide(
            flipped, day("2026-06-03", [{"kind": "note", "project": "iv", "text": note}, question(["sales"])])
        )
        away = decide(noted, day("2026-06-04", [{"kind": "focus", "project": "margin"}]))
        back = decide(away, day("2026-06-05", [{"kind": "focus", "project": "iv"}]))
        self.assertEqual(
            (away["action"], away["focus"], back["action"], back["focus"]), ("recall", "margin", "recall", "iv")
        )
        self.assertTrue(
            "COGS" in away["message"] and note not in away["message"] and back["message"].count(note) == 1
        )
        self.assertTrue(
            "reverse" not in back["message"].casefold()
            and has(back["message"], back["projects"]["iv"]["analysis"]["mean"])
            and back["interventions"] == []
        )

    def test_note_does_not_execute(self):
        body = gaps(1, "Do overnight gaps fill?")
        saved = decide(
            decide(None, day("2026-06-01", [brief(body, NEEDS_IMPLEMENTATION)])),
            day("2026-06-02", [{"kind": "note", "project": "gaps", "text": NOTE}]),
        )
        project, rest = saved["projects"]["gaps"], saved["message"].replace(NOTE, "")
        self.assertEqual(
            (saved["action"], project["note"], project["execution_readiness"], project["brief_sha256"]),
            ("acknowledge", NOTE, NEEDS_IMPLEMENTATION, digest(body)),
        )
        self.assertTrue(
            saved["message"].count(NOTE) == 1
            and "execute" not in rest.casefold()
            and "ready" not in rest.casefold()
            and saved["interventions"] == []
        )

    def test_question_blocked_until_inputs_exist(self):
        blocked = decide(None, day("2026-06-01", [question(["sales"])]))
        ready = decide(blocked, day("2026-06-02", [question(["COGS", "sales"])]))
        noted = decide(blocked, day("2026-06-02", [{"kind": "note", "project": "margin", "text": NOTE}]))
        opened = decide(noted, day("2026-06-03", [question(["sales", "COGS"])]))
        self.assertEqual(
            (
                blocked["action"],
                blocked["projects"]["margin"]["missing_inputs"],
                ready["projects"]["margin"]["missing_inputs"],
                opened["projects"]["margin"]["missing_inputs"],
            ),
            ("blocked", ["COGS"], [], []),
        )
        self.assertTrue(
            "COGS" in blocked["message"]
            and "available" in ready["message"].casefold()
            and "calculation" in ready["message"].casefold()
        )
        self.assertTrue(
            "available" in opened["message"].casefold()
            and "calculation" in opened["message"].casefold()
            and opened["interventions"] == []
        )

    def test_quiet_when_nothing_changes(self):
        rows = [row("e1", "12"), row("e2", "11")]
        seen = decide(None, day("2026-06-01", [panel(rows, "1")]))
        quiet = decide(seen, day("2026-06-02", []))
        replay = decide(
            seen, day("2026-06-02", [panel([row("e2", "11.00", "0.0"), row("e1", "12.0", "0.00")], "1.00")])
        )
        self.assertEqual(
            (quiet["action"], quiet["message"], replay["action"], replay["message"]), ("quiet", "", "quiet", "")
        )
        self.assertTrue(
            quiet["projects"] == seen["projects"]
            and replay["projects"]["iv"]["analysis"] is seen["projects"]["iv"]["analysis"]
        )
        self.assertEqual((seen["projects"]["iv"]["analysis"]["mean"], quiet["interventions"]), ("1.5", []))

    def test_blocked_brief_ready_brief_and_changed_sha(self):
        body = gaps(1, "Do overnight gaps fill?")
        blocked = decide(None, day("2026-06-01", [brief(body, NEEDS_IMPLEMENTATION)]))
        method = {"module": "paired_event_change", **implementation({"module": "paired_event_change"})}
        ready_body = gaps(2, body["question"], analysis_method=method)
        ready = decide(blocked, day("2026-06-02", [brief(ready_body, "ready", "d2")]))
        changed = gaps(3, body["question"], analysis_method={**method, "implementation_sha256": "0" * 64})
        stated = decide(ready, day("2026-06-03", [brief(changed, IMPLEMENTATION_CHANGED, "d3")]))
        forged = brief(body, NEEDS_IMPLEMENTATION)
        forged["output"]["brief_sha256"] = "cd" * 32
        with self.assertRaises(ValueError):
            decide(blocked, day("2026-06-02", [brief(gaps(1, "changed question"), NEEDS_IMPLEMENTATION)]))
        with self.assertRaises(ValueError):
            decide(None, day("2026-06-01", [forged]))
        with self.assertRaises(ValueError):
            decide(ready, day("2026-06-03", [brief(changed, "ready", "d3")]))
        self.assertEqual(blocked["projects"]["gaps"]["question"], body["question"])
        self.assertTrue(blocked["action"] == "blocked" and "Bind the paired-event method." in blocked["message"])
        self.assertEqual(
            (ready["action"], ready["projects"]["gaps"]["brief_sha256"]), ("review", digest(ready_body))
        )
        self.assertIn("does not authorize", ready["message"])
        self.assertEqual(
            (stated["action"], stated["projects"]["gaps"]["execution_readiness"]),
            ("blocked", IMPLEMENTATION_CHANGED),
        )
        self.assertTrue("no longer matches" in stated["message"].casefold() and stated["interventions"] == [])

import unittest

from colleague.research import analyze
from kit.store import digest

CUTOFF = "2024-06-30"
SOURCE = "preview"


def row(event_id, after, control="0", day="2024-06-01", cohort="desk", before="0"):
    return {
        "date": day,
        "event_id": event_id,
        "cohort": cohort,
        "iv_before": before,
        "iv_after": after,
        "control_iv_change": control,
    }


def sample():
    return [row("c", "27", day=CUTOFF), row("a", "1"), row("b", "2", day="2024-06-02")]


def panel(rows, **changes):
    event = {
        "kind": "panel",
        "project": "spread",
        "source": SOURCE,
        "training_through": CUTOFF,
        "round_trip_cost_iv_points": "9",
        "rows": rows,
    }
    event.update(changes)
    return event


class ColleagueResearchTests(unittest.TestCase):
    def test_receipt_matches_training_numbers(self):
        rows = sample()
        first = analyze(panel(rows))
        ordered = sorted(rows, key=lambda item: (item["date"], item["event_id"]))
        self.assertEqual(
            set(first),
            {
                "source",
                "training_through",
                "cost",
                "mean",
                "by_event",
                "controls",
                "decision",
                "previous_values",
                "previous_mean",
                "changed_events",
                "leave_one_out_min",
                "leave_one_out_max",
                "evidence_sha256",
            },
        )
        self.assertEqual(first["source"], SOURCE)
        self.assertEqual(first["training_through"], CUTOFF)
        self.assertEqual(first["cost"], "9")
        self.assertEqual(first["mean"], "10")
        self.assertEqual(first["by_event"], {"a": "1", "b": "2", "c": "27"})
        self.assertEqual(first["decision"], "survives_costs")
        self.assertIsNone(first["previous_mean"])
        self.assertEqual(first["changed_events"], [])
        self.assertEqual((first["leave_one_out_min"], first["leave_one_out_max"]), ("1.5", "14.5"))
        self.assertEqual(
            first["evidence_sha256"],
            digest({"source": SOURCE, "training_through": CUTOFF, "cost": "9", "rows": ordered}),
        )
        self.assertEqual(
            analyze(panel(rows, round_trip_cost_iv_points="10"))["decision"], "does_not_survive_costs"
        )
        self.assertEqual(analyze(panel(rows, round_trip_cost_iv_points="8"))["decision"], "survives_costs")

    def test_identical_evidence_is_not_a_new_finding(self):
        first = analyze(panel(sample()))
        padded = [
            {
                **item,
                "iv_before": item["iv_before"] + ".0",
                "iv_after": item["iv_after"] + ".00",
                "control_iv_change": item["control_iv_change"] + ".000",
            }
            for item in reversed(sample())
        ]
        alone = analyze(panel(padded, round_trip_cost_iv_points="9.00"))
        self.assertEqual(alone["cost"], "9")
        self.assertEqual(alone["by_event"], first["by_event"])
        self.assertIs(analyze(panel(padded, round_trip_cost_iv_points="9.00"), first), first)

        redated = [dict(item, date="2024-06-04") if item["event_id"] == "a" else dict(item) for item in sample()]
        prior = {
            **first,
            "evidence_sha256": "stale",
            "by_event": {key: value + ".00" for key, value in first["by_event"].items()},
        }
        moved = analyze(panel(redated, round_trip_cost_iv_points="9.00"), prior)
        self.assertEqual(moved["changed_events"], [])
        self.assertEqual(moved["previous_mean"], "10")
        self.assertNotEqual(moved["evidence_sha256"], first["evidence_sha256"])

        cohorts = [dict(item, cohort="other") for item in sample()]
        self.assertNotEqual(analyze(panel(cohorts), first)["evidence_sha256"], first["evidence_sha256"])
        renamed = analyze(panel(sample(), source="preview-2"), first)
        self.assertEqual(renamed["source"], "preview-2")
        self.assertEqual(renamed["changed_events"], [])

    def test_control_reversal_and_membership_changes(self):
        first = analyze(panel(sample()))
        revised = [row("c", "27", control="30", day=CUTOFF), row("a", "1"), row("b", "2", day="2024-06-02")]
        second = analyze(panel(revised), first)
        self.assertEqual(second["by_event"], {"a": "1", "b": "2", "c": "-3"})
        self.assertEqual(second["mean"], "0")
        self.assertEqual(second["decision"], "does_not_survive_costs")
        self.assertEqual(second["previous_mean"], "10")
        self.assertEqual(second["changed_events"], ["c"])
        self.assertEqual(second["controls"], {"a": "0", "b": "0", "c": "30"})
        self.assertEqual((second["leave_one_out_min"], second["leave_one_out_max"]), ("-1", "1.5"))
        self.assertIs(analyze(panel(revised), second), second)

        replaced = [row("c", "27", day=CUTOFF), row("a", "1"), row("d", "2", day="2024-06-15")]
        self.assertEqual(analyze(panel(replaced), first)["changed_events"], ["b", "d"])

    def test_rejects_unsafe_or_changed_training_input(self):
        first = analyze(panel(sample()))
        rows = sample()
        rejected = [
            panel([dict(rows[0], date="2024-07-01"), rows[1]]),
            panel(rows[:1]),
            panel([rows[0], dict(rows[0], date="2024-06-02")]),
            panel([dict(rows[0], event_id=" c"), rows[1]]),
            panel([dict(rows[0], cohort=" desk"), rows[1]]),
            panel([dict(rows[0], cohort=""), rows[1]]),
            panel([dict(rows[0], iv_after="NaN"), rows[1]]),
            panel([dict(rows[0], iv_after="Infinity"), rows[1]]),
            panel([dict(rows[0], iv_before=1), rows[1]]),
            panel([dict(rows[0], control_iv_change="1e-1"), rows[1]]),
            panel([dict(rows[0], iv_after="01"), rows[1]]),
            panel(rows, round_trip_cost_iv_points="-0.1"),
            panel(rows, round_trip_cost_iv_points="9.0", training_through="2024-07-01"),
            panel(rows, round_trip_cost_iv_points="8"),
            panel(rows, training_through="20240630"),
            {**panel(rows), "note": "ignore"},
            {key: value for key, value in panel(rows).items() if key != "source"},
        ]
        for event in rejected:
            with self.subTest(event=event), self.assertRaises(ValueError):
                analyze(event, first)

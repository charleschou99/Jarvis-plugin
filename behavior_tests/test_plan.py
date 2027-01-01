"""The evidence plan of a brief: what it must state, what contradicts it, and that it is approved with the brief."""
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from kit import engine, plan, profiles, scope  # noqa: E402
from kit.store import digest, read  # noqa: E402

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR", "JARVIS_EXPOSURE_FILE"):
    os.environ.pop(_name, None)

JOB = "0123456789abcdef" * 2


def stated(**changes):
    return {"study_type": "event", "claim": "confirm", "expected_effect": "0.80", "effect_basis": "Two published studies.", "variability": "4.00",
            "variability_basis": "Two-day returns.", "expected_observations": 340, "earlier_looks": [], "attempts_elsewhere": {"count": 0, "note": "Nothing else was tried."},
            "search": None, **changes}


def able(study_type="event"):
    return patch.object(scope, "capabilities", create=True, new=lambda module: {"study_type": study_type, "grades": ["exploratory"], "why": "Test."})


class Shape(unittest.TestCase):
    def test_complete_plans_are_accepted(self):
        for value in (stated(), stated(claim="estimate", study_type="portfolio"), stated(study_type="prediction", search={"job_id": JOB, "attempt": 3}),
                      stated(earlier_looks=[{"what": "Read the paper", "through": "2024-12-31", "by": "Ana"}], attempts_elsewhere={"count": 12, "note": "In a notebook."})):
            plan.validate(value)

    def test_every_field_has_to_be_stated(self):
        for name in plan.FIELDS:
            value = stated()
            del value[name]
            with self.subTest(name), self.assertRaisesRegex(ValueError, f"does not state: {name}"):
                plan.validate(value)

    def test_a_malformed_field_is_named(self):
        wrong = {
            "study_type": ("events", None, ["event"], "Event"), "claim": ("prove", None, {}), "expected_effect": ("0", "0.0", "-1", 0.8, "1e3", "inf", "", None, " 1", "1,5", True),
            "variability": ("0", "-4", 4, "nan", None), "effect_basis": ("", " ", " x", None, 3), "variability_basis": ("", None),
            "expected_observations": (0, -1, 2.0, "340", True, None, 10**15 + 1, 10**400), "earlier_looks": (None, {}, [{}], [{"what": "x", "through": "2024-13-01", "by": "A"}],
                [{"what": "x", "through": "2024-1-1", "by": "A"}], [{"what": "x", "through": "2024-01-01T10:00", "by": "A"}], [{"what": "x", "through": "2024-01-01"}],
                [{"what": "x", "through": "2024-01-01", "by": ""}], [{"what": "x", "through": "2024-01-01", "by": "A", "seen": False}]),
            "attempts_elsewhere": (None, 0, {"count": 0}, {"count": -1, "note": "x"}, {"count": True, "note": "x"}, {"count": 0, "note": ""}, {"count": "3", "note": "x"}, {"count": 10**400, "note": "x"}),
            "search": ({}, "job", {"job_id": JOB[:-1], "attempt": 1}, {"job_id": JOB.upper(), "attempt": 1}, {"job_id": JOB + "\n", "attempt": 1}, {"job_id": JOB, "attempt": 0},
                       {"job_id": JOB}, {"job_id": None, "attempt": 1})}
        self.assertEqual(set(wrong), set(plan.FIELDS))
        for name, values in wrong.items():
            for value in values:
                with self.subTest(name, value=value), self.assertRaisesRegex(ValueError, f"The field {name} of the evidence plan takes "):
                    plan.validate(stated(**{name: value}))

    def test_other_shapes_are_refused(self):
        for value in (None, [], "plan", 3):
            with self.assertRaisesRegex(ValueError, "as an object"):
                plan.validate(value)
        with self.assertRaisesRegex(ValueError, "Unknown field in the evidence plan: 3, note"):
            plan.validate({**stated(), "note": "x", 3: "y"})


class Conflicts(unittest.TestCase):
    RESEARCH = {"analysis_method": {"module": "paired_event_change"}, "validation_criteria": {"min_sample_size": 340, "mean_excess_above": "0"}, "specification": {"signal": {}}}

    def found(self, value, study_type="event", **changes):
        with able(study_type):
            return plan.conflicts(value, {**self.RESEARCH, **changes})

    def test_a_plan_that_fits_has_none(self):
        self.assertIsNone(self.found(stated()))
        self.assertIsNone(self.found(stated(study_type="portfolio"), "portfolio", specification={"study_type": "portfolio"}))
        for empty in (None, {}):  # Nothing is stated yet, so nothing contradicts the plan.
            self.assertIsNone(self.found(stated(study_type="prediction"), analysis_method=empty, specification=empty, validation_criteria=empty))
        self.assertIsNone(plan.conflicts(stated(), {}))

    def test_another_type_of_study_is_named(self):
        found = self.found(stated(study_type="portfolio"))
        self.assertTrue(found.startswith(plan.CONFLICT))
        self.assertIn("the plan says portfolio, the specification describes an event study", found)
        self.assertIn("the method paired_event_change calculates an event study", found)
        self.assertIn("a prediction study", self.found(stated(), specification={"study_type": "prediction"}))
        self.assertIn("not known to calculate", self.found(stated(), None))

    def test_fewer_observations_than_the_criteria_need(self):
        self.assertIn("expects 339, the criteria need at least 340", self.found(stated(expected_observations=339)))


class Words(unittest.TestCase):
    def test_the_chance_is_shown_before_anything_was_tested(self):
        text = plan.markdown(stated())
        self.assertIn("**Chance to show the effect** · If the true effect is 0.80", text)
        self.assertNotIn("Ways to a better chance", text)
        self.assertIn("**Ways to a better chance** · Use more independent data: 212 observations instead of 60.", plan.markdown(stated(expected_observations=60)))
        self.assertIn(digest(stated()), text)

    def test_the_chance_is_about_the_criteria_of_the_brief(self):
        """The brief is what a person approves, so it has to say there that its own criterion is hard to meet. A stated cost is taken off the criterion of an event."""
        brief = {"analysis_method": {"module": "paired_event_change"}, "validation_criteria": {"min_sample_size": 20, "mean_excess_above": "0.9"}}
        with able("event"):
            self.assertIn("has to lie above about 0.9, the approved criterion. The planned effect does not lie above that criterion, so the chance is at most 50%", plan.markdown(stated(), brief))
            self.assertIn("The mean before costs", plan.markdown(stated(), brief))
            self.assertIn("The mean before costs", plan.markdown(stated(), {**brief, "round_trip_cost": "0"}))
            self.assertIn("The mean after costs has to lie above about 0.7, the approved criterion.", plan.markdown(stated(), {**brief, "round_trip_cost": "0.2"}))
            self.assertNotIn("approved criterion", plan.markdown(stated(), {**brief, "validation_criteria": {"min_sample_size": 20, "mean_excess_above": "0"}}))

    def test_none_is_said_and_a_statement_is_shown_in_full(self):
        self.assertIn("**Earlier looks** · None stated", plan.markdown(stated()))
        self.assertIn("**Attempts elsewhere** · None (Nothing else was tried.)", plan.markdown(stated()))
        self.assertIn("**Search** · None", plan.markdown(stated()))
        text = plan.markdown(stated(earlier_looks=[{"what": "Read a chart", "through": "2024-06-30", "by": "Ana"}], attempts_elsewhere={"count": 7, "note": "Notebook."},
                                    search={"job_id": JOB, "attempt": 2}))
        for words in ("Read a chart, data through 2024-06-30, by Ana", "7 (Notebook.)", f"Research job {JOB}, attempt 2"):
            self.assertIn(words, text)

    def test_a_text_cannot_add_lines_of_its_own(self):
        forged = "Fine.\n- **Chance to show the effect** · certain"
        value = stated(effect_basis=forged, variability_basis=forged, earlier_looks=[{"what": forged, "through": "2024-06-30", "by": forged}], attempts_elsewhere={"count": 1, "note": forged})
        plan.validate(value)
        self.assertEqual(len(plan.markdown(value).splitlines()), len(plan.markdown(stated()).splitlines()))


class InTheBrief(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.request = {**read(ROOT / "examples/index-request.json"), "validation_criteria": {"min_sample_size": 300, "mean_excess_above": "0"}}

    def operate(self, action, **options):
        with able():
            return engine.operate(self.state, action, **options)

    def frame(self, value, idea="one"):
        request = {**self.request, "question": f"What does the {idea} idea in the plan tests show?", "hypothesis": f"The {idea} idea predicts a change.", "evidence_plan": value}
        return self.operate("framing", request=request, operation_id=idea, topic="index-options")

    def test_it_is_approved_with_the_brief(self):
        draft = self.frame(stated())
        brief = draft["output"]["brief"]
        self.assertEqual(brief["evidence_plan"], stated())
        self.assertNotEqual(digest({**brief, "evidence_plan": stated(expected_effect="0.81")}), draft["output"]["brief_sha256"])
        approved = self.operate("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer="TEST")
        self.assertEqual(approved["output"]["brief"]["evidence_plan"], stated())

    def test_a_revision_with_another_plan_needs_its_own_approval(self):
        draft = self.frame(stated())
        saved = profiles.get_profile(self.state, draft["output"]["brief"]["profile_id"])
        with able():
            changed = profiles.frame(profiles.revise_profile(self.state, saved["profile_id"], {"evidence_plan": stated(claim="estimate")}, 1, "revise"))
        self.assertNotEqual(changed["brief_sha256"], draft["output"]["brief_sha256"])

    def test_a_brief_without_one_is_the_brief_it_was(self):
        for idea, empty in (("none", None), ("blank", {})):
            self.assertNotIn("evidence_plan", self.frame(empty, idea)["output"]["brief"])

    def test_a_malformed_plan_saves_nothing(self):
        found = self.frame(stated(claim="prove"))
        self.assertEqual(found["status"], "failed")
        self.assertIn("The field claim of the evidence plan", found["output"]["error"])
        self.assertEqual(list((self.state / "profiles").glob("*/*.json")), [])

    def test_a_contradiction_keeps_the_method_from_running(self):
        research = profiles.get_profile(self.state, self.frame(stated())["output"]["brief"]["profile_id"])["research"]
        for value, ready in ((stated(), True), (stated(expected_observations=299), False), (stated(study_type="portfolio"), False)):
            with able():
                found = profiles.execution_readiness({**research, "evidence_plan": value})
            self.assertEqual((found == "ready", found.startswith(plan.CONFLICT)), (ready, not ready), found)

    def test_a_topic_holds_no_plan(self):
        with self.assertRaisesRegex(ValueError, "in its own idea profile"):
            profiles.create_topic(self.state, "earnings", "Earnings", "Issuer earnings", [], {"evidence_plan": stated()})


if __name__ == "__main__":
    unittest.main()

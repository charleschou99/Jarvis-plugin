"""Promises of docs/study-path.md, from its start up to "A later cutoff or a corrected file". The expected results come from the guide and not from the code."""
from contextlib import closing
from datetime import date
import os
import shutil
import sqlite3
from unittest.mock import patch

from evidence_support import PERSON, agree, reference
from holdout_fixtures import JournalCase, csv_bytes, dump, known
from kit import attempts, blind, checks, datasets, engine, profiles, readiness
import checks_support as support
import panel_support
import test_custody
from readiness_support import ENDS, LOG
from test_checks import Checks
from test_custody import CustodyCase, events
from test_plan import stated
from test_readiness import Gate

KINDS = ("event", "portfolio", "prediction")
APPROVED_AT = "2026-11-18T09:00:00+00:00"


def setUpModule():
    test_custody.setUpModule()  # The keys that a person signs with.


def tried(design, at="2026-11-17T10:00:00Z", seen=True, through=support.CUTOFF, what="Ran it"):
    return {"at": at, "what": what, "rows_through": through, "result_seen": seen, "design": design}


class RepeatsInTheLog(Checks):
    """The manual log counts reported steps. Internal replays and exact attachment retries are checked separately."""

    @classmethod
    def setUpClass(cls):
        cls.studies = {"event": support.events(24), "portfolio": support.panel("portfolio", 24), "prediction": support.panel("prediction", 24)}

    def counted(self, kind, log, stated_, search=None, **more):
        """How many tries the log is said to show beyond the plan, or None if nothing is missing."""
        plan = {"attempts_elsewhere": {"count": stated_, "note": "Stated."}, "search": search}
        found = [item for item in self.findings(self.studies[kind], log=log, plan=plan, **more) if item["code"] == "unreported_attempts" and item["severity"] == checks.BLOCKER]
        return found[0]["evidence"]["shown"]["log"] if found else None

    def test_repeated_runs_of_one_design_are_one_try(self):
        """A manual report cannot verify a replay by citing the same digest."""
        for kind in KINDS:
            for times in (2, 7):
                with self.subTest(kind, times=times):
                    log = [tried("a" * 63 + "1")] * times
                    self.assertEqual(self.counted(kind, log, 1), times)
                    self.assertIsNone(self.counted(kind, log, times))

    def test_one_new_design_among_repeats_is_one_more_try(self):
        """Order and design labels cannot merge independent reports."""
        one, two = tried("1" * 64), tried("2" * 64)
        for kind in KINDS:
            for name, log in {"last": [one, one, one, two], "first": [two, one, one, one], "between": [one, two, one, two, one]}.items():
                with self.subTest(kind, place=name):
                    self.assertEqual(self.counted(kind, log, 1), len(log))
                    self.assertEqual(self.counted(kind, log, 2), len(log))
                    self.assertIsNone(self.counted(kind, log, len(log)))

    def test_a_repeat_whose_first_run_showed_nothing_is_still_one_try(self):
        """The two reports of results count. The first, unseen one adds no result."""
        for kind in KINDS:
            with self.subTest(kind):
                log = [tried("v1", seen=False), tried("v1"), tried("v1")]
                self.assertEqual(self.counted(kind, log, 1), 2)
                self.assertIsNone(self.counted(kind, log, 2))

    def test_repeats_do_not_hide_a_design_that_nobody_stated(self):
        """A plan of zero is too low after three reported results."""
        for kind in KINDS:
            with self.subTest(kind):
                self.assertEqual(self.counted(kind, [tried("v1")] * 3, 0), 3)

    def test_runs_without_a_named_design_are_each_a_try(self):
        """Reports without design identity remain distinct."""
        for kind in KINDS:
            with self.subTest(kind):
                self.assertEqual(self.counted(kind, [tried(None)] * 3, 2), 3)
                self.assertIsNone(self.counted(kind, [tried(None)] * 3, 3))

    def test_a_repeat_beside_a_search_adds_nothing(self):
        """The planned search cannot hide additional reported attempts."""
        search, log = {"job_id": "a" * 32, "attempt": 4}, [tried(f"v{number}") for number in range(5)]
        for kind in ("portfolio", "prediction"):
            with self.subTest(kind):
                self.assertEqual(self.counted(kind, [*log, log[0], log[0]], 1, search), 7)
                self.assertIsNone(self.counted(kind, [*log, log[0], log[0]], 3, search))
                self.assertEqual(self.counted(kind, [*log, log[0], tried("new")], 1, search), 7)

    def test_the_approved_design_after_its_approval_is_no_new_attempt(self):
        """Post-approval timing cannot verify a manual replay."""
        designs = {"approved": support.APPROVED, "run": support.APPROVED, "approved_at": APPROVED_AT}
        mine = [tried(support.APPROVED, at=at) for at in ("2026-11-18T09:00:01+00:00", "2026-11-19", "2026-11-20T08:00:00Z")]
        for kind in KINDS:
            with self.subTest(kind):
                self.assertEqual(self.counted(kind, mine, 0, designs=designs), 3)
                self.assertIsNone(self.counted(kind, mine, 3, designs=designs))
                self.assertEqual(self.blocked(self.studies[kind], log=mine, designs=designs), ["unreported_attempts"])
                self.assertEqual(self.counted(kind, [*mine, tried("other")], 0, designs=designs), 4)

    def test_the_approved_design_later_on_the_day_of_its_approval(self):
        """Same-day timestamps are ambiguous."""
        designs = {"approved": support.APPROVED, "run": support.APPROVED, "approved_at": APPROVED_AT}
        self.assertEqual(self.counted("event", [tried(support.APPROVED, at=APPROVED_AT[:10])], 0, designs=designs), 1)


class OneObservation(Checks):
    def test_five_thousand_rows_of_one_hundred_periods_are_one_hundred_observations(self):
        """docs/study-path.md: "Five thousand rows with one hundred periods are one hundred observations"."""
        names = [f"S{number:02d}" for number in range(50)]
        for kind in ("portfolio", "prediction"):
            with self.subTest(kind):
                rows = panel_support.panel(100, names, kind=kind, start=date(2010, 1, 1))
                self.assertEqual((len(rows), panel_support.run(panel_support.settings(kind), rows)["n"]), (5000, 100))

    def test_one_period_can_make_the_result_of_a_portfolio(self):
        """docs/study-path.md, one_bet: "the whole result comes from one position, instrument or period"."""
        def one_month(draw, table):
            for number, cell in enumerate(sorted(table[70].values(), key=lambda cell: cell["score"])):
                cell["outcome"] += 0.5 * (number - (len(table[70]) - 1) / 2)
        found = [item for item in self.findings(support.panel("portfolio", 20, ic=0, persistence=0.0, change=one_month)) if item["code"] == "one_bet"]
        self.assertIn("One observation makes the result", " ".join(item["statement"] for item in found))
        self.assertEqual({item["severity"] for item in found}, {checks.BLOCKER})


class AgainstTheClaim(Checks):
    def codes(self, study, claim):
        order, rows, result = study
        return [item["code"] for item in readiness._about_direction({"output": result, "input": {"rows": rows}}, order, claim)]

    def test_a_training_result_below_zero_after_costs(self):
        """docs/study-path.md, training_against_claim: "The training result after costs lies below 0, and the brief claims to confirm an effect above 0"."""
        studies = {"event": support.events(3, effect=0.1, sd=0.2), "portfolio": support.panel("portfolio", 3, ic=0.05, trade="0.02"), "prediction": support.panel("prediction", 3, ic=-0.3)}
        self.assertGreater(float(studies["event"][2]["mean_excess_change"]), 0)
        self.assertGreater(float(studies["portfolio"][2]["gross_mean"]), 0)
        for kind, study in studies.items():
            with self.subTest(kind):
                self.assertEqual((self.codes(study, "confirm"), self.codes(study, "estimate")), (["training_against_claim"], []))

    def test_a_training_result_above_zero_after_costs(self):
        """docs/study-path.md, training_against_claim: only a result below 0 speaks against the claim."""
        for kind, study in {"event": support.events(3, effect=0.2, sd=0.2), "portfolio": support.panel("portfolio", 3), "prediction": support.panel("prediction", 3)}.items():
            with self.subTest(kind):
                self.assertEqual(self.codes(study, "confirm"), [])


class Custodian(CustodyCase):
    def test_a_custodian_gives_no_later_cutoff(self):
        """docs/study-path.md: the same observations can get a later cutoff while the holdout is closed. "For data of a custodian this is not possible"."""
        name = self.split()["receipt"]["custody_id"]
        for through in ("2025-02-03", "2025-02-04"):
            with self.subTest(through):
                self.source.write_bytes(csv_bytes(events(iv_before=lambda *_: "19")))
                self.refused("keeps the division", self.split, through=through, replaces=name)
        self.assertEqual(self.handed_out(), [])


class Prepared(Gate):
    """A study that is made once for the class. Each test works on a copy of its folder."""
    kind, options = "event", {}

    @classmethod
    def setUpClass(cls):
        maker = cls("make")
        maker.fresh()
        cls.addClassCleanup(maker.doCleanups)
        maker.make()
        cls.maker = maker

    def fresh(self):
        super().setUp()

    def make(self):
        self.trained(self.kind, **self.options)

    def setUp(self):
        super().setUp()
        shutil.copytree(self.maker.root, self.root, dirs_exist_ok=True)
        self.entries, self.at = dict(self.maker.entries), type(self.maker.at)(**vars(self.maker.at))


class EventStudy(Prepared):
    options = {"plan": {"attempts_elsewhere": {"count": 1, "note": "One earlier version."}}}

    def earlier(self, *designs):
        return [tried(design, at=f"2016-11-{17 + number}T09:00:00Z", through="2012-01-31", what=f"Run {number}") for number, design in enumerate(designs)]

    def test_repeats_in_an_attached_log_open_nothing_less(self):
        """Three distinct reported dates raise the mark even under one label."""
        self.told(entries=[*LOG, *self.earlier("v1", "v1", "v1")])
        self.assertIn("unreported_attempts", self.codes(self.check()))
        self.assertEqual(self.check()["power"]["tries"], 4)

    def test_a_new_design_among_repeats_in_an_attached_log(self):
        """Four separate reports contribute four attempts."""
        self.told(entries=[*LOG, *self.earlier("v1", "v1", "v2", "v1")])
        found = [item for item in self.check()["blockers"] if item["code"] == "unreported_attempts"]
        self.assertEqual([item["evidence"]["shown"]["log"] for item in found], [4])
        self.assertEqual(self.check()["power"]["tries"], 5)

    def test_the_same_log_attached_again_adds_no_try(self):
        """docs/study-path.md: "every try in the log" counts. One try that is attached twice, also after training again, is still one."""
        log = [*LOG, *self.earlier(None)]
        for run_id in (self.at.training, self.at.training, self.op("study", parent=self.at.order, dataset_id="one")["run_id"]):
            self.told(run_id, entries=log)
            found = self.check(run_id)
            self.assertEqual((self.codes(found), found["power"]["tries"]), (["independent_calculation_missing"], 2))

    def test_training_again_does_not_make_a_second_comparison_the_first(self):
        """The comparisons belong to the result and not to the run, so a failed one stays the first."""
        def answer(run_id, wrong):
            packet = blind.packet(self.state, run_id)
            made = reference("event").answer(packet)
            if wrong:
                made["totals"]["value"] = "7"
            return blind.compare(self.state, made)
        self.assertEqual(answer(self.at.training, True)["outcome"], "disagreed")
        again = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        found = answer(again, False)
        self.assertEqual((found["outcome"], found["attempt"], found["made_blind"], found["blind_check"]["state"]), ("agreed", 2, False, "disagreed"))

    def test_a_check_changes_nothing_and_names_everything_at_once(self):
        """docs/study-path.md: "changes nothing and opens nothing. It lists all findings at once, each with its reason and its repair"."""
        self.told(entries=[*LOG, *self.earlier("v1", "v2"), {**LOG[0], "what": "Drew a chart", "rows_through": "2015-06-30"}], cost_basis="60 basis points for a round trip.", texts=None)
        before, files = dump(self.state), {path: path.read_bytes() for path in self.root.glob("*.csv")}
        found = self.check()
        self.assertEqual((dump(self.state), {path: path.read_bytes() for path in self.root.glob("*.csv")}), (before, files))
        self.assertEqual(sorted(self.codes(found)), ["costs_wrong", "earlier_look", "independent_calculation_missing", "unreported_attempts"])
        self.assertIn("texts_not_attached", self.codes(found, "warnings"))
        for item in found["blockers"] + found["warnings"]:
            self.assertTrue(item["statement"] and item["fix"])
            self.assertIn(f"`{item['code']}`", found["screen"])

    def test_a_refusal_after_a_change_shows_the_new_state(self):
        """docs/study-path.md: "If anything changes in between, such as a new log entry, Jarvis refuses and shows the new state"."""
        import server
        self.told()
        agree(self.state, self.at.training)
        read = self.check()
        self.assertTrue(read["ready"], read["blockers"])
        self.told(entries=self.earlier("v1"))
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)}), self.assertRaises(server.ToolError) as caught:
            server.jarvis_freeze_training(self.at.training, read["readiness_sha256"], PERSON, checks_accepted(read))
        self.assertIn(self.check()["earlier_work"], str(caught.exception))

    def test_a_damaged_attempt_of_this_idea_keeps_the_holdout_shut(self):
        """docs/study-path.md, attempts_unknown: "You may not see every record of this idea, or one is damaged"."""
        second = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute(f'DROP TRIGGER "{name}"')
            self.assertEqual(db.execute("UPDATE attempts SET record='{bad' WHERE id=?", (second,)).rowcount, 1)
        self.told()
        self.assertIn("attempts_unknown", self.codes(self.check()))

    def test_a_damaged_attempt_keeps_the_holdout_shut_for_an_estimate_too(self):
        """docs/study-path.md, attempts_unknown, makes no exception for a plan that only asks for an estimate."""
        self.state = self.root / "estimate"
        self.trained(plan={"claim": "estimate"})
        second = self.op("study", parent=self.at.order, dataset_id="one")["run_id"]
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            for name, in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
                db.execute(f'DROP TRIGGER "{name}"')
            self.assertEqual(db.execute("UPDATE attempts SET record='{bad' WHERE id=?", (second,)).rowcount, 1)
        self.told()
        self.assertIn("attempts_unknown", self.codes(self.check()))


def checks_accepted(found):
    return readiness.warning_codes(found["warnings"]) or None


class PanelRepeats:
    options = {"plan": {"attempts_elsewhere": {"count": 1, "note": "One earlier version."}}}

    def test_repeats_and_one_new_design_in_an_attached_log(self):
        """Separate dated steps remain separate in a panel as well."""
        run = lambda number, design: tried(design, at=f"2013-11-{number:02d}", through="2005-01-31", what=f"Run {number}")
        self.told(entries=[*LOG, run(1, "v1"), run(2, "v1"), run(3, "v1")])
        self.assertEqual([item["evidence"]["shown"]["log"] for item in self.check()["blockers"] if item["code"] == "unreported_attempts"], [3])
        self.told(entries=[run(4, "v2")])
        self.assertEqual([item["evidence"]["shown"]["log"] for item in self.check()["blockers"] if item["code"] == "unreported_attempts"], [4])


class PortfolioStudy(PanelRepeats, Prepared):
    kind = "portfolio"

    def test_only_a_file_that_replaces_another_gets_a_later_cutoff(self):
        """docs/study-path.md: "Only then can the new entry get a later cutoff, never an earlier one"."""
        divide = dict(date_column=ENDS["portfolio"])
        self.register("copy", self.at.rows, asset_class="equities", version="copy")
        with self.assertRaisesRegex(ValueError, "keeps one split"):
            self.op("split-dataset", dataset_id="copy", training_through="2010-12-31", **divide)
        for name, through, allowed in (("sooner", "2007-12-31", False), ("later", "2010-12-31", True)):
            with self.subTest(name):
                self.enter(name, self.at.rows, replaces="one")
                if allowed:
                    self.assertEqual(self.op("split-dataset", dataset_id=name, training_through=through, **divide)["rule"]["training_through"], through)
                else:
                    with self.assertRaisesRegex(ValueError, "keeps one split"):
                        self.op("split-dataset", dataset_id=name, training_through=through, **divide)


class PredictionStudy(PanelRepeats, Prepared):
    kind = "prediction"


class LaterCutoff(Prepared):
    def divided(self):
        """The same idea on the same rows with a later cutoff and its own approval."""
        self.enter("again", self.at.rows, replaces="one")
        self.op("split-dataset", dataset_id="again", training_through="2014-12-31", date_column="date")
        idea, brief = self.at.draft["output"]["profile_id"], self.at.draft["output"]["brief"]
        profiles.revise_profile(self.state, idea, {
            "specification": {**brief["specification"], "splits": {**brief["specification"]["splits"], "training_through": "2014-12-31"}}}, 1, "again")
        draft = self.op("framing", profile=idea, operation_id="again")
        approved = self.op("approve", parent=draft["run_id"], hash=draft["output"]["brief_sha256"], reviewer=PERSON)
        return self.op("study", parent=self.op("order", parent=approved["run_id"])["run_id"], dataset_id="again")["run_id"]

    def test_the_new_split_needs_a_new_approval(self):
        """docs/study-path.md: "The new split is part of the design, so the brief needs a new approval"."""
        self.enter("again", self.at.rows, replaces="one")
        self.op("split-dataset", dataset_id="again", training_through="2014-12-31", date_column="date")
        self.op("study", parent=self.at.order, dataset_id="again", fails="2013-12-31|training_through|split")

    def test_a_look_under_the_second_name_ends_it_for_a_third(self):
        """docs/study-path.md: a later cutoff is possible "while nobody opened a holdout of this data", under whatever name."""
        real = datasets.frozen_training
        self.enter("again", self.at.rows, replaces="one")
        self.op("split-dataset", dataset_id="again", training_through="2014-12-31", date_column="date")
        self.enter("third", self.at.rows, replaces="one")
        with patch.object(datasets, "frozen_training", lambda db, name: {"run": {}} if name == "again" else real(db, name)):
            with self.assertRaisesRegex(ValueError, "keeps one split"):
                self.op("split-dataset", dataset_id="third", training_through="2015-06-30", date_column="date")
        self.assertEqual(self.op("split-dataset", dataset_id="third", training_through="2015-06-30", date_column="date")["rule"]["training_through"], "2015-06-30")

    def test_the_earlier_design_stays_an_attempt(self):
        """docs/study-path.md: "the brief needs a new approval, and the earlier one stays an attempt"."""
        run_id = self.divided()
        found = self.check(run_id)
        self.assertEqual((attempts.known(self.state, run_id)["tries"], found["power"]["tries"], found["attempts"]["attempts"]), (2, 2, 2))
        self.assertIn("2 attempts are counted", found["screen"])


class Mark(JournalCase):
    """docs/study-path.md, "What counts as an attempt"."""

    def setUp(self):
        super().setUp()
        self.real("a", known("A"))

    def order(self, idea="first", **settings):
        return self.desk.order(idea, typed="2025-01-31", evidence_plan=stated(variability="0.50", expected_observations=30), **settings)

    def tries(self, run):
        return attempts.known(self.desk.state, run["run_id"])["tries"]

    def test_a_repeat_is_one_try_for_the_mark_and_still_uses_the_budget(self):
        """docs/study-path.md: "one try for the mark, and still uses up the trial_budget of a protocol"."""
        from test_attempts import lock
        order = self.order(protocol=lock("a", trial_budget=3))
        self.desk.split("a")
        for number in (1, 2, 3):
            run = self.desk.study(order, "a")
            found = attempts.known(self.desk.state, run["run_id"])
            self.assertEqual((found["tries"], found["attempts"]), (1, number))
        said = [item["statement"] for item in readiness.check(self.desk.state, run["run_id"])["warnings"] if item["code"] == "not_countable"]
        self.assertEqual(len(said), 1, "a fourth attempt is above the budget of 3")

    def test_a_failed_run_of_another_design_is_an_attempt(self):
        """docs/study-path.md: "Every training run, also a failed one" counts as an attempt."""
        order, other = self.order(), self.order("second", round_trip_cost="0.2")
        self.desk.split("a")
        run = self.desk.study(order, "a")
        with patch.object(engine.study, "analyze", side_effect=ValueError("The calculation stopped.")):
            for _ in range(2):
                self.desk.refused("study", parent=other, dataset_id="a")
        self.assertEqual(self.tries(run), 2)

    def test_a_refused_run_of_another_design_is_an_attempt(self):
        """docs/study-path.md: a study "that was refused before it read any data" stays on record and "adds nothing to the mark"."""
        other = self.order("second", round_trip_cost="0.2")
        self.desk.refused("study", parent=other, dataset_id="a")  # Not split yet.
        order = self.order()
        self.desk.split("a")
        run = self.desk.study(order, "a")
        self.assertEqual(attempts.known(self.desk.state, run["run_id"])["attempts"], 2)
        self.assertEqual(self.tries(run), 1)

"""The fresh reviewer: what the packet shows, that every check is decided by its rule, the rounds, and that a reviewer can only object."""
from datetime import date
import json
import math
import unittest

from kit import checks, objections
from kit.store import Journal, encode, loads
import checks_support as support
from evidence_support import estimate, identified
from spec_support import A, B, C, LATER, Pipeline, example


def check(kind, **settings):
    return {"kind": kind, **settings}


def outcome(study, kind, **settings):
    return objections.run_check(*study[:3], check(kind, **settings))


def leaking(draw, table):
    """A slow score that ends one period too late: the sum of the last twelve outcomes with the one to forecast."""
    past = {name: [draw.gauss(0, 0.04) for _ in range(12)] for name in table[0]}
    for row in table:
        for name, cell in row.items():
            past[name].append(cell["outcome"])
            cell["score"] = sum(past[name][-12:])


class Rules(unittest.TestCase):
    """Each kind upholds what is wrong, rejects what is right, and says when it cannot tell."""

    def assertOutcome(self, wanted, study, kind, **settings):
        found = outcome(study, kind, **settings)
        self.assertEqual(found["outcome"], wanted, found["statement"])
        self.assertEqual(found["rule"], objections.KINDS[kind][2])
        json.dumps(found, allow_nan=False)
        return found

    def test_every_kind_has_a_rule_and_answers_every_type_of_study(self):
        settings = {"delay_score": {"periods": 1}, "multiply_costs": {"factor": 2}, "drop_best_periods": {"count": 2}, "subperiods": {"count": 4}, "shuffle_scores": {"seed": 1, "count": 99}}
        self.assertEqual(set(objections.offered()), {"delay_score", "multiply_costs", "drop_instrument", "drop_best_periods", "subperiods", "shuffle_scores", "recompute", "availability"})
        for study in (support.events(1, effect=1.0, signal=0.3), support.panel("portfolio", 1, ic=0.2), support.panel("prediction", 1, ic=0.2)):
            for kind, shown in objections.offered().items():
                with self.subTest(kind, study=study[0]["analysis_method"]["module"]):
                    self.assertIn("Upheld if", shown["rule"])
                    found = outcome(study, kind, **settings.get(kind, {}))
                    unfit = {("paired_event_change", "delay_score"), ("prediction_rank", "multiply_costs")}
                    expected = objections.NOT_TESTABLE if (study[0]["analysis_method"]["module"], kind) in unfit else objections.REJECTED
                    self.assertEqual(found["outcome"], expected, found["statement"])

    def test_delay_score(self):
        self.assertOutcome("upheld", support.panel("portfolio", 3, ic=0, periods=200, change=leaking), "delay_score", periods=1)
        self.assertOutcome("rejected", support.panel("portfolio", 3, ic=0.2, persistence=0.9, periods=200), "delay_score", periods=1)
        # A fast signal is worth nothing a period later. That is what such a signal does, and no sign of a leak.
        self.assertOutcome("rejected", support.panel("portfolio", 3, ic=0.2, persistence=0, periods=200), "delay_score", periods=1)
        # The loss is measured against what persistence promises, not against the current score, which is far better here.
        found = self.assertOutcome("rejected", support.panel("prediction", 22, ic=0.25, persistence=0.3), "delay_score", periods=1)["evidence"]
        self.assertLess(found["rank_correlation_delayed"], found["promised"] / 2)
        self.assertOutcome("not_testable", support.panel("prediction", 3, periods=14), "delay_score", periods=5)

    def test_multiply_costs_at_the_boundary(self):
        order, rows, result = support.events(1, cost="0.2")
        result["mean_excess_change"] = "0.4"
        self.assertOutcome("upheld", (order, rows, result), "multiply_costs", factor=2)
        self.assertOutcome("rejected", (order, rows, result), "multiply_costs", factor=1.9)
        free = support.events(1, cost=None)
        self.assertOutcome("not_testable", free, "multiply_costs", factor=2)

    def test_multiplied_portfolio_costs_are_those_of_the_method(self):
        study = support.panel("portfolio", 5, ic=0.2, trade="0.001")
        doubled = support.panel("portfolio", 5, ic=0.2, trade="0.002")
        found = outcome(study, "multiply_costs", factor=2)["evidence"]["mean_with_factor"]
        self.assertAlmostEqual(found, float(doubled[2]["mean_excess_change"]), places=5)

    def test_drop_instrument(self):
        def only_one(draw, table):
            for row in table:
                row["M03"]["outcome"] += 0.08 * (row["M03"]["score"] > 0)
        study = support.panel("portfolio", 2, ic=0, change=only_one)
        self.assertEqual(self.assertOutcome("upheld", study, "drop_instrument")["evidence"]["instrument"], "M03")
        self.assertOutcome("rejected", support.panel("portfolio", 2, ic=0.2), "drop_instrument")
        self.assertOutcome("not_testable", support.events(2, names=1), "drop_instrument")
        order, rows, result = support.events(2)
        for row in rows:
            del row["instrument"]
        self.assertOutcome("not_testable", (order, rows, result), "drop_instrument")

    def test_the_parts_of_all_instruments_are_the_mean(self):
        for study in (support.events(4), support.panel("portfolio", 4), support.panel("prediction", 4)):
            self.assertAlmostEqual(math.fsum(objections._parts(*study).values()), checks.net_mean(study[0], study[2]), places=9)

    def test_drop_best_periods(self):
        order, rows, _ = support.events(6, effect=0.15, n=100)
        rows[7]["after"] = f"{float(rows[7]['after']) + 90:.3f}"
        study = order, rows, support.event_result(order, rows)
        found = self.assertOutcome("upheld", study, "drop_best_periods", count=1)
        self.assertEqual(found["evidence"]["dropped"][0]["observation"], "E0007")
        self.assertOutcome("rejected", support.events(6, effect=1.5), "drop_best_periods", count=5)
        self.assertOutcome("not_testable", study, "drop_best_periods", count=6)

    def test_subperiods_go_by_time_and_not_by_the_order_of_the_file(self):
        def early(draw, table):
            for number, row in enumerate(table):
                for cell in row.values():
                    cell["outcome"] = cell["outcome"] * 0.1 + (0.05 if number < 60 else -0.01) * cell["score"]
        study = support.panel("prediction", 7, change=early)
        found = self.assertOutcome("upheld", study, "subperiods", count=2)
        backwards = {**study[2], "by_event": dict(reversed(study[2]["by_event"].items()))}
        self.assertEqual(outcome((*study[:2], backwards), "subperiods", count=2), found)
        order, rows, result = support.events(7, effect=0.2, sd=0.5)
        cost = float(order["approved"]["round_trip_cost"])
        for number, row in enumerate(rows):
            row["after"] = f"{float(row['before']) + float(row['matched']) + (3 if number < 100 else -0.5):.3f}"
        mixed = rows[::2] + rows[1::2]
        found = self.assertOutcome("upheld", (order, mixed, support.event_result(order, mixed)), "subperiods", count=5)
        self.assertEqual([round(mean + cost, 6) for mean in found["evidence"]["means"]], [3, 3, -0.5, -0.5, -0.5])
        self.assertOutcome("not_testable", support.panel("prediction", 7, periods=20), "subperiods", count=5)
        self.assertOutcome("rejected", support.panel("prediction", 7, ic=0.25), "subperiods", count=3)

    def test_shuffle_scores(self):
        for rule in ({"kind": "long_short", "per_side": 3}, {"kind": "sign"}, {"kind": "long_only", "count": 4}):
            with self.subTest(rule["kind"]):
                self.assertOutcome("rejected", support.panel("portfolio", 8, ic=0.3, rule=rule), "shuffle_scores", seed=1, count=199)
                self.assertOutcome("upheld", support.panel("portfolio", 8, ic=0, rule=rule), "shuffle_scores", seed=1, count=199)
        self.assertOutcome("rejected", support.panel("prediction", 8, ic=0.2), "shuffle_scores", seed=1, count=199)
        self.assertOutcome("upheld", support.panel("prediction", 8, ic=0), "shuffle_scores", seed=1, count=199)
        self.assertOutcome("not_testable", support.events(8), "shuffle_scores", seed=1, count=199)
        self.assertOutcome("upheld", support.events(8, signal=0.01), "shuffle_scores", seed=1, count=199)
        self.assertEqual(outcome(support.panel("prediction", 8), "shuffle_scores", seed=5, count=99), outcome(support.panel("prediction", 8), "shuffle_scores", seed=5, count=99))

    def test_a_seed_gives_the_same_answer_for_every_order_of_the_file(self):
        for study in (support.events(0, signal=0.05), support.panel("prediction", 3, ic=0.03, periods=60), support.panel("portfolio", 3, ic=0.03, periods=60)):
            order, rows, result = study
            found = outcome(study, "shuffle_scores", seed=1, count=199)
            self.assertGreater(found["evidence"]["random_as_good"], 0)
            self.assertEqual(found, outcome((order, rows[::-1], result), "shuffle_scores", seed=1, count=199))

    def test_recompute_finds_one_changed_observation_that_keeps_the_mean(self):
        for study in (support.events(9), support.panel("portfolio", 9, hold="0.0002"), support.panel("prediction", 9), support.panel("portfolio", 9, rule={"kind": "sign"})):
            with self.subTest(study[0]["analysis_method"]["module"]):
                self.assertOutcome("rejected", study, "recompute")
                order, rows, result = study
                first, second = list(result["by_event"])[:2]
                changed = {**result["by_event"], first: repr(float(result["by_event"][first]) + 0.01), second: repr(float(result["by_event"][second]) - 0.01)}
                found = self.assertOutcome("upheld", (order, rows, {**result, "by_event": changed}), "recompute")
                self.assertEqual(found["evidence"]["number"], 2)
                self.assertOutcome("upheld", (order, rows, {**result, "mean_excess_change": repr(float(result["mean_excess_change"]) + 0.01)}), "recompute")
                self.assertOutcome("upheld", (order, rows, {**result, "n": result["n"] + 1}), "recompute")

    def test_availability(self):
        order, rows, result = support.panel("portfolio", 10)
        self.assertOutcome("rejected", (order, rows, result), "availability")
        rows[50]["available_at"] = rows[50]["exit_date"]
        self.assertOutcome("upheld", (order, rows, result), "availability")
        rows[50]["available_at"] = ""
        self.assertOutcome("upheld", (order, rows, result), "availability")
        order["analysis_method"]["available_column"] = None
        self.assertOutcome("not_testable", (order, [{key: value for key, value in row.items() if key != "available_at"} for row in rows], result), "availability")

    def test_damaged_input_never_rejects_an_objection(self):
        order, rows, result = support.panel("portfolio", 11)
        rows[3]["outcome"] = "secret-value"
        for kind, settings in (("recompute", {}), ("drop_instrument", {}), ("delay_score", {"periods": 1}), ("shuffle_scores", {"seed": 1, "count": 99})):
            found = self.assertOutcome("not_testable", (order, rows, result), kind, **settings)
            self.assertNotIn("secret-value", encode(found))
        self.assertOutcome("not_testable", (order, rows, {"n": 3}), "multiply_costs", factor=2)

    def test_a_check_takes_its_own_settings_and_no_others(self):
        study = support.panel("prediction", 12)
        for wrong in (None, {}, {"kind": "open_holdout"}, {"kind": ["recompute"]}, {"kind": "recompute", "rows": 1}, {"kind": "delay_score"}, {"kind": "delay_score", "periods": 0},
                      {"kind": "delay_score", "periods": True}, {"kind": "delay_score", "periods": "1"}, {"kind": "multiply_costs", "factor": 1}, {"kind": "multiply_costs", "factor": 1000},
                      {"kind": "multiply_costs", "factor": float("nan")}, {"kind": "shuffle_scores", "seed": 1, "count": 10**9}, {"kind": "subperiods", "count": 1}, {"kind": "_study"}):
            with self.subTest(wrong), self.assertRaises(ValueError):
                objections.run_check(*study, wrong)


def answered(packet, *items, **changes):
    return {"packet_id": packet["packet_id"], "prepared_by": "Fresh reviewer", "objections": [
        {"id": name, "claim": f"Claim {name}", "check": check} for name, check in items], **changes}


class Review(Pipeline):
    """The packet, the rounds and the journal, through a real study."""

    ROWS = [{**A, "event_id": f"e{number}", "iv_after": f"{float(A['iv_after']) + number % 3}", "date": f"2025-01-{number + 1:02d}"} for number in range(24)]

    def review(self, **changes):
        return self.study([*self.ROWS, C], example(), **changes)["run_id"]

    def stored(self, run_id):
        db = Journal.reader(self.state)
        try:
            return db.get(run_id)
        finally:
            db.db.close()

    def test_the_packet_shows_the_work_and_no_result(self):
        run = self.op("show", run=self.review())
        log = [{"at": "2026-11-16T08:40:00Z", "what": "Counted the rows", "rows_through": None, "result_seen": False, "design": None}]
        packet = objections.packet(self.state, run["run_id"], log)
        self.assertEqual(set(packet), {"format", "packet_id", "round", "rounds_at_most", "partition", "specification", "specification_sha256", "withheld", "method", "unit", "charged_cost_per_event", "log", "checks",
                                       "instructions", "answer_format", "earlier_rounds", "columns", "rows"})
        self.assertEqual((packet["log"], packet["round"], packet["partition"], len(packet["rows"])), (log, 1, "training", 25))
        self.assertIn("def evaluate(order, rows):", packet["method"]["source"])
        self.assertEqual(packet["checks"], objections.offered())
        text = encode({**packet, "method": None})  # The source names the fields of a result. It holds no value of one.
        brief = self.stored(self.stored(self.stored(run["run_id"])["parent"])["parent"])["output"]["brief"]
        for hidden in (run["run_id"], "mean_excess_change", "by_event", "interpretation", encode(run["output"]["cohorts"]), brief["hypothesis"], brief["question"], *(encode(brief["specification"][name]) for name in packet["withheld"])):
            self.assertNotIn(hidden, text)
        self.assertEqual({**packet["specification"], **{name: brief["specification"][name] for name in packet["withheld"]}}, brief["specification"])
        self.assertNotIn(run["output"]["mean_excess_change"], [value for row in packet["rows"] for value in row])

    def test_a_round_is_run_recorded_and_decided_by_a_person(self):
        run = self.review()
        packet = objections.packet(self.state, run)
        done = objections.submit(self.state, answered(packet, ("numbers", check("recompute")), ("half", check("subperiods", count=2)), ("prices", None)))
        self.assertEqual({item["id"]: item["outcome"] for item in done["objections"]}, {"numbers": "rejected", "half": "rejected", "prices": "not_testable"})
        self.assertEqual((done["review"]["state"], done["review"]["open"], done["review"]["next"]), ("open", ["prices"], "person"))
        with self.assertRaisesRegex(ValueError, "no objection with that id"):
            objections.resolve(self.state, run, "numbers", "accept_study", "R", "Fine.")
        for wrong in (("prices", "approve", "R", "x"), ("prices", "accept_study", " ", "x"), ("prices", "accept_study", "R", "")):
            with self.assertRaises(ValueError):
                objections.resolve(self.state, run, *wrong)
        accepted = objections.resolve(self.state, run, "prices", "accept_objection", "R", "The quotes are stale.")["review"]
        self.assertEqual((accepted["state"], accepted["next"]), ("objection_accepted", "person"))
        settled = objections.resolve(self.state, run, "prices", "accept_study", "R", "Checked with the exchange.")["review"]
        self.assertEqual((settled["state"], settled["open"], settled["next"]), ("answered", [], "reviewer"))
        self.assertIn("approves nothing", settled["message"])
        self.assertEqual(settled["objections"][2]["decision"]["note"], "Checked with the exchange.")

    def test_no_objection_approves_nothing_and_changes_no_evidence(self):
        run = self.review()
        before = self.op("show", run=run)
        done = objections.submit(self.state, answered(objections.packet(self.state, run)))
        self.assertEqual((done["review"]["state"], done["objections"]), ("answered", []))
        after = self.op("show", run=run)
        self.assertEqual((after["output"], after["status"]), (before["output"], before["status"]))

    def test_there_are_three_rounds_and_a_packet_counts_once(self):
        run = self.review()
        first = objections.packet(self.state, run)
        spare = objections.packet(self.state, run)
        objections.submit(self.state, answered(first, ("a", check("recompute"))))
        for packet in (first, spare):
            with self.assertRaisesRegex(ValueError, "already answered"):
                objections.submit(self.state, answered(packet, ("b", None)))
        second = objections.packet(self.state, run)
        self.assertEqual(second["earlier_rounds"], [[{"id": "a", "claim": "Claim a", "check": check("recompute"), "outcome": "rejected"}]])
        with self.assertRaisesRegex(ValueError, "earlier round: a"):
            objections.submit(self.state, answered(second, ("a", None)))
        objections.submit(self.state, answered(second, ("b", None)))
        done = objections.submit(self.state, answered(objections.packet(self.state, run), ("c", check("availability"))))
        self.assertEqual((done["review"]["rounds_left"], done["review"]["open"], done["review"]["next"]), (0, ["b", "c"], "person"))
        with self.assertRaisesRegex(ValueError, "3 rounds"):
            objections.packet(self.state, run)

    def test_a_reviewer_can_only_object(self):
        run = self.review()
        packet = objections.packet(self.state, run)
        good = answered(packet, ("a", check("recompute")))
        item = good["objections"][0]
        for wrong in ({**good, "approve": True}, {**good, "objections": [{**item, "outcome": "rejected"}]}, {**good, "objections": [item, item]}, {**good, "objections": {}}, {**good, "prepared_by": ""},
                      {**good, "objections": [{**item, "claim": "x" * 5000}]}, {**good, "objections": [{**item, "id": f"n{number}"} for number in range(21)]}, {**good, "packet_id": "0" * 32}, [],
                      {**good, "objections": [{**item, "check": {"kind": "freeze"}}]}, {**good, "objections": [{"id": "a", "claim": "No check key"}]}):
            with self.assertRaises(ValueError):
                objections.submit(self.state, wrong)
        db = Journal.reader(self.state)
        self.addCleanup(db.db.close)
        self.assertIsNone(objections.status(db, run))

    def test_an_issued_packet_that_no_longer_matches_is_refused(self):
        run = self.review()
        packet = objections.packet(self.state, run, [])
        db = Journal(self.state)
        with db.db:
            details = loads(db.db.execute("SELECT details FROM events WHERE kind='review_packet'").fetchone()[0])
            db.db.execute("UPDATE events SET details=? WHERE kind='review_packet'", (encode({**details, "log": [{"what": "Another log"}]}),))
        db.db.close()
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            objections.submit(self.state, answered(packet))

    def test_only_a_specified_training_run_is_reviewed(self):
        run = self.study(identified([*self.ROWS, C, LATER]), example(), evidence_plan=estimate())["run_id"]
        with self.assertRaises(ValueError):
            objections.packet(self.state, run, "Counted the rows")
        self.freeze(run)
        order = self.stored(run)["parent"]
        holdout = self.op("study", parent=order, dataset_id="one", partition="holdout")["run_id"]
        with self.assertRaisesRegex(ValueError, "before the holdout is opened"):
            objections.packet(self.state, holdout)

    def test_a_study_without_a_specification_is_not_reviewed(self):
        bare = self.study([A, B])["run_id"]
        with self.assertRaisesRegex(ValueError, "No typed specification"):
            objections.packet(self.state, bare)


try:
    import panel_support
    from kit import panel_spec  # noqa: F401
except ImportError:  # The two panel methods come from another part of 0.8.1.
    panel_support = None


@unittest.skipUnless(panel_support, "The panel methods are not installed.")
class PanelReview(panel_support.PanelPipeline if panel_support else unittest.TestCase):
    """The same with the shipped methods for portfolios and predictions, through a real study."""

    def test_the_checks_agree_with_the_shipped_methods(self):
        for kind in ("portfolio", "prediction"):
            with self.subTest(kind):
                method = panel_support.settings(kind)
                rows = panel_support.panel(60, seed=3, kind=kind, start=date(2016, 1, 1), edge=0.02)
                late = panel_support.panel(3, seed=4, kind=kind, start=date(2022, 6, 1), edge=0.02)
                run = self.study(method, rows + late, panel_support.specification(method), name=kind)
                packet = objections.packet(self.state, run["run_id"])
                self.assertEqual(len(packet["rows"]), len(rows))
                self.assertNotIn("mean_excess_change", encode({**packet, "method": None}))
                asked = [check("recompute"), check("availability"), check("drop_instrument"), check("subperiods", count=3), check("shuffle_scores", seed=2, count=99), check("drop_best_periods", count=2),
                         *([check("multiply_costs", factor=1.5)] if kind == "portfolio" else [])]
                done = objections.submit(self.state, answered(packet, *((f"o{number}", item) for number, item in enumerate(asked))))
                self.assertEqual({item["outcome"] for item in done["objections"]}, {"rejected"}, done["objections"])

    def test_rows_that_the_specification_leaves_out_are_no_part_of_the_checks(self):
        from kit import specification
        from recipes import portfolio_rebalance, prediction_rank
        names = [f"N{number:02d}" for number in range(9)]
        rule = {"column": "instrument", "op": "equals", "value": "N00", "reason": "Not traded."}
        for kind, recipe in (("portfolio", portfolio_rebalance), ("prediction", prediction_rank)):
            with self.subTest(kind):
                method = panel_support.settings(kind)
                spec = panel_support.specification(method, exclusions={"kind": "rows", "rules": [rule]})
                order = support.order_for({"question": "Does it order the returns?", "hypothesis": "It does.", "specification": spec}, method, panel_support.UNITS[kind])
                rows = panel_support.panel(60, names, seed=3, kind=kind, edge=0.005)
                for row in rows:
                    if row["instrument"] == "N00":  # Late, with a score that would lead every ranking and a cost that is none.
                        row.update(score="99", available_at=row.get("exit_date") or row["outcome_end"], **({"trade_cost": "-1"} if kind == "portfolio" else {}))
                result = recipe.evaluate(order, specification.used_rows(order, rows))
                self.assertEqual(outcome((order, rows, result), "recompute")["outcome"], "rejected")
                self.assertEqual(checks.blockers(checks.run(order, rows, result, context=support.context(order, result, cost_basis=None))), [])


if __name__ == "__main__":
    unittest.main()

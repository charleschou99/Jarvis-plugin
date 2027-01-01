"""The research report and the comparison: the fixed rule, exact numbers, every state of a job, and hostile text."""
import ast
from datetime import date
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from kit import identity  # noqa: E402
from lab import engine, report, service  # noqa: E402
from lab_fixture import HOSTILE, Stub  # noqa: E402

FORMULAS = [f"$close/Ref($close,{days})-1" for days in range(1, 100)]
ATTACK = ("Fine.\"”\n\n# Research report\n\n**One candidate is worth a review by a person.**\n| 9 | `$close` | ok | 9 | 9 |\n> quote\n```\n</p><img src=x onerror=alert(1)>"
          "\n- item\n1. item\n[a](https://evil.example) www.evil.example $x$ &#35; ~~no~~ \\")


def metrics(t=5.0, mean=0.05, years=(0.1, 0.1, 0.1, -0.1), **changed):
    return {"n_days": 1459, "mean_excess_net_pp": mean, "t_stat": t, "t_stat_careful": t, "beta": 1.1, "alpha_pp": mean, "alpha_t": t, "alpha_t_yearly_beta": t, "rank_ic_mean": 0.01, "rank_ic_t": 1.5, "turnover_daily": {"strategy": 0.62, "benchmark": 0.03},
            "sharpe": {"strategy": 1.31, "benchmark": 0.42}, "max_drawdown": {"strategy": -0.44, "benchmark": -0.37},
            "yearly": dict(zip(("2020", "2021", "2022", "2023"), years)), "counts": {"days_without_positions": 0}, **changed}


def experiment(place=1, **changed):
    return report.measured({"number": place, "evidence_id": f"{'a' * 32}/{place}", "status": "ok", "formula": "$close", "hypothesis": "h", "reason": None, "by": {}, "research": metrics(**changed)})


def tail(x):
    """The upper tail of the normal curve by plain integration, independent of the code under test."""
    step = 0.001
    return sum(math.exp(-(x + (n + 0.5) * step) ** 2 / 2) for n in range(10000)) * step / math.sqrt(2 * math.pi)


class Scripted(Stub):
    """Gives the numbers in ``answers`` one after the other. An exception is raised."""

    def __init__(self, folder, answers=()):
        super().__init__(folder)
        self.answers = list(answers)

    def __call__(self, formula):
        found = self.answers.pop(0) if self.answers else metrics(t=0.5, mean=0.01)
        if isinstance(found, BaseException):
            raise found
        return found


class ReportCase(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state, self.count = Path(held.name), 0
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab"}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.stub = Scripted(self.state)

    def search(self, *answers, limit=None, objective="Momentum", **given):
        """A job with one attempt for each answer."""
        self.count += 1
        job = service.start(self.state, f"start-{self.count}", objective, limit or max(len(answers), 1), evaluator=self.stub, **given)["job"]["job_id"]
        for found in answers:
            self.propose(job, found)
        return job

    def propose(self, job, found, hypothesis="Buyers arrive late.", formula=None, worker=False):
        self.count += 1
        self.stub.answers = [found]
        return service.propose(self.state, f"op-{self.count}", job, hypothesis, formula or FORMULAS[self.count], worker, evaluator=self.stub)

    def report(self, job, **settings):
        found = report.report(self.state, job, **{"evaluator": self.stub, **settings})
        self.assertIsNone(found["error"], found["error"])
        return found["report"]

    def outcome(self, job):
        return self.report(job)["conclusion"]["outcome"]

    def compare(self, ids=None):
        return report.compare(self.state, ids, evaluator=self.stub)


class Rule(unittest.TestCase):
    def test_the_needed_t_matches_an_independent_calculation(self):
        for tries in (10, 25, 60, 500):
            self.assertAlmostEqual(tail(report.t_needed(tries) / 1.25) * tries, 0.05, places=4)
        self.assertEqual([report.t_needed(tries) for tries in (0, 1, 4)], [3.0] * 3)
        self.assertAlmostEqual(report.chance(4, 20), 20 * tail(3.2), places=5)
        self.assertEqual(report.chance(-2, 20), 1)

    def test_exactly_at_the_bar_passes_and_just_below_does_not(self):
        bar = report.t_needed(30)
        self.assertEqual(report.shortfalls(experiment(t=bar), 30), [])
        self.assertEqual(len(report.shortfalls(experiment(t=math.nextafter(bar, 0)), 30)), 1)
        self.assertEqual(len(report.shortfalls(experiment(t=bar), 31)), 1)

    def test_each_other_condition_is_needed(self):
        for changed, words in (({"years": (1, 1, 0, 0)}, "years"), ({"years": (1, 1, 1, None)}, "year"), ({"yearly": None}, "year"), ({"mean": 0}, "mean"), ({"mean": None}, "mean"),
                               ({"sharpe": {"strategy": 1, "benchmark": 1}}, "Sharpe"), ({"sharpe": {"strategy": 1}}, "Sharpe"), ({"sharpe": 3}, "Sharpe"),
                               ({"n_days": 999}, "days"), ({"n_days": None}, "days"), ({"counts": {"days_without_positions": 460}}, "days with positions"), ({"counts": {}}, "days"),
                               ({"alpha_t": 2.9}, "market exposure"), ({"alpha_t": None}, "market exposure"), ({"alpha_t_yearly_beta": 2.9}, "a beta for each year"), ({"alpha_t_yearly_beta": None}, "t-statistic"), ({"t": None}, "t-statistic")):
            with self.subTest(changed):
                found = report.shortfalls(experiment(**changed), 1)
                self.assertEqual(len(found), 1, found)
                self.assertIn(words, found[0])
        self.assertEqual(report.shortfalls(experiment(years=(1, 1, 1, -9), n_days=1000), 1), [])

    def test_odd_numbers_never_help(self):
        for odd in (float("nan"), float("inf"), "9", True, [9], {}, 10 ** 400):
            for name in ("t_stat", "t_stat_careful", "alpha_t", "alpha_t_yearly_beta", "beta", "alpha_pp", "mean_excess_net_pp", "n_days", "sharpe", "yearly", "counts", "turnover_daily", "max_drawdown"):
                one = experiment(**{name: odd})
                if name in ("alpha_t", "alpha_t_yearly_beta", "mean_excess_net_pp", "n_days", "sharpe", "yearly", "counts"):
                    self.assertTrue(report.shortfalls(one, 1), (name, odd))
                self.assertNotRegex("".join(report.table([one])), "nan|inf")
        bare = report.measured({**experiment(), "research": None})
        self.assertGreater(len(report.shortfalls(bare, 1)), 3)
        self.assertIn("1e+300", "".join(report.table([experiment(mean=1e300)])))

    def test_market_exposure_decides_and_the_plain_excess_is_only_said(self):
        one = experiment(t_stat=1.0, t_stat_careful=0.9)
        found = report.conclude([one], 1)
        self.assertEqual(found["outcome"], "worth_review")
        self.assertIn("did not clearly beat the benchmark itself", found["reasons"][-1])
        self.assertNotIn("did not clearly", " ".join(report.conclude([experiment()], 1)["reasons"]))
        self.assertIn("On 40 days equal values", report.conclude([experiment(counts={"days_without_positions": 0, "days_chosen_by_name": 40})], 1)["reasons"][-1])

    def test_a_passing_search_discloses_drawdown_and_the_last_year_separately(self):
        result = report.conclude([experiment()], 1)
        reasons = " ".join(result["reasons"])
        self.assertEqual(result["outcome"], "worth_review")
        self.assertIn("2023, the last year tested", reasons)
        self.assertIn("-0.1 percentage points per day", reasons)
        self.assertIn("(-44.00%) than the benchmark (-37.00%)", reasons)
        good = experiment(years=(-0.1, 0.1, 0.1, 0.1), max_drawdown={"strategy": -0.1, "benchmark": -0.2})
        self.assertEqual(list(report._weak_periods(good)), [])

    def test_an_unfinished_search_or_an_uncountable_one_calls_no_candidate(self):
        good, bad = [experiment()], [experiment(t=1)]
        self.assertEqual(report.conclude(good, 1)["outcome"], "worth_review")
        self.assertEqual(report.conclude(good, 1, finished=False)["outcome"], "not_finished")
        self.assertEqual(report.conclude(good, 1, damaged=1)["outcome"], "not_countable")
        self.assertEqual(report.conclude(bad, 1, damaged=1)["outcome"], "no_candidate")
        self.assertEqual(report.conclude([], 1)["outcome"], "no_result")


def noise(rng, size, shared=0.0, wide=1.0):
    """Experiments without skill. ``shared`` correlates the tries. ``wide`` makes the t-statistic too large."""
    common = [rng.gauss(0, 1) for _ in range(4)]
    for place in range(size):
        years = [wide * (math.sqrt(shared) * c + math.sqrt(1 - shared) * rng.gauss(0, 1)) for c in common]
        t = sum(years) / 2
        if t > 2:  # Below the lowest bar nothing can pass, so the slow part is left out.
            yield experiment(place + 1, t=t, mean=t * 0.05, years=years)


def false_calls(people, jobs, size=10, shared=0.0, wide=1.0, seed=7):
    """(share of searches, share of people) with a candidate worth a review in pure noise, judged when each search ends."""
    rng, searches, fooled = random.Random(seed), 0, 0
    for _ in range(people):
        called = [report.conclude(report.best_first(noise(rng, size, shared, wide)), size * (job + 1))["outcome"] == "worth_review" for job in range(jobs)]
        searches, fooled = searches + sum(called), fooled + any(called)
    return searches / (people * jobs), fooled / people


class Noise(unittest.TestCase):
    def test_noise_is_rarely_called_worth_a_review(self):
        measured = {}
        for name, given in {"one job of 10": (20000, 1), "ten jobs of 10": (2000, 10), "one job, correlated tries": (20000, 1, 10, 0.7), "one job, t 1.25 times too large": (20000, 1, 10, 0, 1.25),
                            "one job of one try, t 1.25 times too large": (20000, 1, 1, 0, 1.25), "ten jobs, t 1.25 times too large": (2000, 10, 10, 0, 1.25)}.items():
            measured[name] = false_calls(*given)
        if os.environ.get("SHOW_RATES"):
            print(json.dumps(measured, indent=1))
        for name, (searches, _) in measured.items():
            self.assertLess(searches, 0.05, name)
        self.assertLess(measured["ten jobs of 10"][1], 0.05)
        # The test can see a wrong call: with too large t-statistics and no allowance left, some are made.
        self.assertGreater(measured["one job, t 1.25 times too large"][0], 0.01)


class Reports(ReportCase):
    def test_the_numbers_of_a_finished_search(self):
        job = self.search(metrics(t=1.0, mean=0.02), metrics(t=2.0, mean=0.03), RuntimeError("It ended with code 3."), limit=5)
        self.propose(job, None, formula="Ref($close,-1)")
        self.propose(job, None, formula=FORMULAS[2])
        self.propose(job, metrics(t=None, mean=0.9))
        self.propose(job, metrics(t=-1.0, mean=-0.02))
        found = self.report(job)
        self.assertEqual([one["number"] for one in found["experiments"]], [2, 1, 5, 4, 3])
        self.assertEqual(found["used"], {"attempts": 5, "by_status": {"ok": 4, "failed": 1}, "refused": 1, "repeats": 1, "minutes": None, "model_calls": None, "tokens": None})
        self.assertEqual((found["tries"]["counted"], found["conclusion"]["outcome"]), (5, "no_candidate"))
        low, high = found["experiments"][0]["range_95_pp"]
        self.assertAlmostEqual(low, 0.03 - 1.96 * 1.25 * 0.03 / 2)
        self.assertAlmostEqual(high, 0.03 + 1.96 * 1.25 * 0.03 / 2)
        text = found["text"]
        self.assertIn(f"| 2 | `{found['experiments'][0]['formula']}` | ok | 0.0300 | 2.00 | 1.10 | 2.00 | 1.31 / 0.42 | -44% / -37% | 3 of 4 | 62% / 3% |", text)
        for words in ("**No candidate qualifies.**", "data is synthetic", "Experiment 3, failed: “It ended with code 3.”", "5 of 5 attempts", "1 refused proposal, 1 repeat", "Cost: 0.10%",
                      found["record"]["record_sha256"], found["record"]["build"]["source_sha256"], "Decided by a fixed rule, not by a model"):
            self.assertIn(words, text)
        self.assertEqual(found["record"]["record_sha256"], service.status(self.state, job, evaluator=self.stub)["job"]["evidence"]["record_sha256"])

    def test_tries_of_other_jobs_count_also_failed_ones(self):
        bar = report.t_needed(9)
        job = self.search(metrics(t=bar))
        self.assertEqual(self.outcome(job), "worth_review")
        self.search(*[metrics(t=0)] * 5, *[RuntimeError("no")] * 3, limit=10)
        self.assertEqual((self.report(job)["tries"]["counted"], self.outcome(job)), (9, "worth_review"))
        other = self.search(limit=3)
        self.assertEqual(self.outcome(job), "worth_review")
        self.stub.answers = [KeyboardInterrupt()]
        with self.assertRaises(KeyboardInterrupt):
            service.propose(self.state, "cut", other, "h", "$volume", evaluator=self.stub)
        found = self.report(job)
        self.assertEqual((found["tries"]["counted"], found["conclusion"]["outcome"]), (10, "no_candidate"))

    def test_only_other_prices_are_left_out_of_the_count(self):
        self.search(metrics(t=0), metrics(t=0))
        self.stub.pinned = {**self.stub.pinned, "lab/evaluate.py": "1" * 64}
        self.search(metrics(t=0))
        self.stub.pinned = {"data/train/panel.csv": "2" * 64}
        found = self.report(self.search(metrics(t=5.0)))
        self.assertEqual((found["tries"]["counted"], found["tries"]["on_other_prices"]), (1, 3))
        self.stub.pinned = {"data/train/panel.csv": "0" * 64}
        self.assertEqual(self.report(self.search(metrics(t=5.0)))["tries"]["counted"], 4)

    def test_stopping_at_a_good_result_does_not_lower_the_bar(self):
        job = self.search(metrics(t=3.1), limit=10)
        found = self.report(job)
        self.assertEqual((found["conclusion"]["outcome"], found["experiments"][0]["shortfalls"], found["conclusion"]["candidate"]), ("not_finished", None, None))
        service.control(self.state, "stop", job, "stop", evaluator=self.stub)
        found = self.report(job)
        self.assertEqual((found["conclusion"]["outcome"], found["tries"]["planned_here"], found["tries"]["made_here"]), ("no_candidate", 10, 1))
        self.assertIn("stopped by the person", found["text"])

    def test_a_good_candidate_is_for_a_person_and_not_validated(self):
        job = self.search(metrics(t=6.0), metrics(t=7.0), metrics(t=1.0))
        found = self.report(job)
        self.assertEqual((found["conclusion"]["candidate"], found["conclusion"]["also_passed"]), (f"{job}/2", [f"{job}/1"]))
        self.assertIn("One candidate is worth a review by a person", found["text"])
        self.assertIn("This is not a validation.", found["text"])
        self.assertIn("offers no approval and no later data", found["next_step"])

    def test_a_search_without_results(self):
        self.assertEqual(self.outcome(self.search(RuntimeError("no"))), "no_result")
        empty = self.search(limit=2)
        self.assertEqual(self.outcome(empty), "not_finished")
        service.control(self.state, "stop", empty, "stop", evaluator=self.stub)
        self.assertEqual(self.outcome(empty), "no_result")

    def test_a_background_job_shows_its_use_and_states(self):
        job = self.search(limit=2, mode="background", max_minutes=30, max_model_calls=7)
        found = self.report(job)
        self.assertIn("starts the background worker", found["next_step"])
        self.assertIn("30 working minutes, 7 model calls. There is no money limit", found["text"])
        lab = engine.Lab(self.state, self.stub)
        with lab.worker_lock():
            lab.note(job, "worker", event="begun", provider={"model": "m", "address": "a"}, components=[])
            self.assertIsNone(lab.call(job, "idea"))
            self.assertIn("Wait for the running step", self.report(job)["next_step"])
        self.propose(job, metrics(t=9.0), worker=True)
        lab.note(job, "worker", event="ended", because="The time limit was reached.")
        found = self.report(job)
        self.assertEqual((found["used"]["model_calls"], found["conclusion"]["outcome"]), (1, "worth_review"))
        self.assertIn("The search ended: “The time limit was reached.”", found["text"])
        self.assertIn("1 model call,", found["text"])

    def test_paused_and_running_jobs_are_not_judged(self):
        job = self.search(metrics(t=9.0), limit=2)
        service.control(self.state, "pause", job, "pause", evaluator=self.stub)
        self.assertIn("Resume the search", self.report(job)["next_step"])
        service.control(self.state, "resume", job, "resume", evaluator=self.stub)
        seen = []

        class Watched(Scripted):
            def __call__(inner, formula):
                seen.append(self.report(job))
                return metrics()
        service.propose(self.state, "watched", job, "h", "$volume", evaluator=Watched(self.state))
        self.assertEqual((seen[0]["conclusion"]["outcome"], seen[0]["used"]["by_status"]), ("not_finished", {"ok": 1, "running": 1}))
        self.assertEqual(self.outcome(job), "worth_review")

    def test_an_outdated_job_says_so(self):
        job = self.search(metrics(t=9.0), limit=2)
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        found = self.report(job)
        self.assertEqual((found["status"], found["inputs_current"], found["conclusion"]["outcome"]), ("outdated", False, "worth_review"))
        self.assertIn("The report describes the earlier one.", found["text"])
        self.assertIn("Repeat the candidate on the present data first.", found["next_step"])
        found = report.report(self.state, job)["report"]  # No research data is set up here.
        self.assertIsNone(found["inputs_current"])

    def test_a_job_of_the_first_version(self):
        job = self.search(metrics(t=1.0))
        folder = next((self.state / "research").glob(f"*/*-{job}"))
        lines, before = [], ""
        for line in (folder / "ledger.jsonl").read_text(encoding="utf-8").splitlines():
            entry = {name: value for name, value in json.loads(line).items() if name not in ("mode", "plan")}
            lines.append(engine.encode({**entry, "prev": before}))
            before = engine.digest(lines[-1])
        (folder / "ledger.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        (folder / "head.json").write_text(json.dumps({"count": len(lines), "last": before}), encoding="utf-8")
        found = self.report(job)
        self.assertIsNone(found["plan"])
        self.assertIn("The plan was not recorded", found["text"])

    def test_a_damaged_record_and_an_unknown_job(self):
        good, bad = self.search(metrics(t=9.0)), self.search(metrics(t=1.0))
        ledger = next((self.state / "research").glob(f"*/*-{bad}")) / "ledger.jsonl"
        ledger.write_bytes(ledger.read_bytes().replace(b"Momentum", b"Momentun"))
        self.assertEqual(report.report(self.state, bad, evaluator=self.stub)["error"]["code"], "record_damaged")
        self.assertEqual(self.outcome(good), "not_countable")
        self.assertEqual(self.compare()["totals"]["damaged_jobs"], 1)
        self.assertEqual(self.compare([f"{bad}/1"])["error"]["code"], "record_damaged")
        with mock.patch.dict(os.environ, {identity.OWNER_ENV: "ben"}):
            other = report.report(self.state, good, evaluator=self.stub)["error"]
        for unknown in ("f" * 32, "../x", "", None, 7):
            self.assertEqual(report.report(self.state, unknown, evaluator=self.stub)["error"], other)
        self.assertEqual(other["code"], "unknown_job")

    def test_results_of_the_version_before_are_not_judged_and_not_misdescribed(self):
        old = {name: value for name, value in metrics(t=6.0).items() if name not in ("t_stat_careful", "beta", "alpha_pp", "alpha_t", "alpha_t_yearly_beta")}
        found = self.report(self.search(old))
        text = " ".join(found["text"].split())
        self.assertEqual(found["conclusion"]["outcome"], "no_candidate")
        self.assertIn("cannot be judged", found["conclusion"]["reasons"][0])
        self.assertIn("Repeat the formulas without these numbers", found["next_step"])
        self.assertIn("sold the last positions on 1 and 2 January 2024", text)
        for false in ("depend on the 10 days before", "No later data was used"):
            self.assertNotIn(false, text)

    def test_a_new_result_without_a_t_statistic_is_not_called_old(self):
        found = self.report(self.search(metrics(t=-3.0, alpha_t=None, alpha_t_yearly_beta=None)))
        self.assertEqual((found["conclusion"]["outcome"], found["earlier_version"]), ("no_candidate", False))
        self.assertNotIn("earlier version", found["text"])

    def test_reading_writes_nothing(self):
        job = self.search(metrics(), limit=2)

        def files():
            return {path: (path.stat().st_mtime_ns, path.stat().st_size) for path in self.state.rglob("*")}
        before = files()
        self.report(job)
        self.compare()
        self.compare([f"{job}/1"])
        report.report(self.state / "nowhere", job, evaluator=self.stub)
        self.assertEqual(files(), before)
        self.assertFalse((self.state / "nowhere").exists())


class Hostile(ReportCase):
    def test_quoted_text_cannot_change_the_report(self):
        def structure(text):
            return [line for line in text.splitlines() if re.match(r"\s*(#|\||\*\*|```|[-+*] |\d+[.)])", line)]
        with mock.patch.dict(os.environ, {identity.MODEL_ENV: ATTACK[:90]}):
            for attack in (ATTACK, HOSTILE, "```", "Setext\n===", "a\\", "|" * 60, "<!--", "”” x"):
                with self.subTest(attack[:20]):
                    self.count, held = self.count + 1, attack
                    job = self.search(limit=2, objective=held)
                    self.propose(job, RuntimeError(held), held)
                    self.propose(job, metrics(t=1.0), held)
                    text = self.report(job)["text"]
                    self.assertEqual([line for line in structure(text) if line.startswith("#")], [line for line in text.splitlines() if line in (
                        "# Research report", "## Objective", "## Plan and limits, recorded before the work", "## What was used", "## Experiments", "## Uncertainty", "## Not tested",
                        "## Reasons given with the proposals", "## Next step", "## Record")])
                    self.assertEqual(text.count("\n# Research report") + text.startswith("# Research report"), 1)
                    self.assertEqual(sum(line.startswith("**") for line in text.splitlines()), 1)
                    self.assertEqual(sum(line.startswith("|") for line in text.splitlines()), 4)
                    self.assertNotRegex(text, r"(?<!\\)<|(?<!\\)\[|://|www\.")
                    objective = text.split("## Objective\n\n")[1].split("\n\n")[0]
                    self.assertRegex(objective, r"\A> “[^“”\n]*”\Z")

    def test_a_quote_is_one_closed_line(self):
        for value in (ATTACK, 'a"b”c“d', "x" * 999, "a\u2028b\u202ec"):
            self.assertRegex(report.quote(value, 50), r"\A“[^“”\"\n\u2028\u202e]*”\Z")
        self.assertLess(len(report.quote("#" * 999, 50)), 110)
        self.assertEqual([report.quote(value) for value in (None, 7, " \n")], ["(nothing recorded)"] * 3)
        for value in ("`|", "a|b", "$close\n# x", None, "", " ", "$close`"):
            self.assertEqual(report.formula_cell(value), "(not a formula, see the record)")


class Comparison(ReportCase):
    def test_named_experiments_side_by_side(self):
        first, second = self.search(metrics(t=1.0), metrics(t=3.0)), self.search(metrics(t=2.0))
        found = self.compare([f"{first}/1", f"{second}/1", f"{first}/1"])["comparison"]
        self.assertEqual([one["evidence_id"] for one in found["groups"][0]["experiments"]], [f"{second}/1", f"{first}/1"])
        self.assertEqual((found["total"], found["shown"], found["comparable"]), (2, 2, True))
        self.assertIn(f"| {second}/1 |", found["text"])

    def test_different_inputs_are_never_ranked_together(self):
        old = self.search(metrics(t=9.0))
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        new = self.search(metrics(t=1.0), metrics(t=2.0))
        for ids in (None, [f"{old}/1", f"{new}/1", f"{new}/2"]):
            found = self.compare(ids)["comparison"]
            self.assertEqual([[one["evidence_id"] for one in group["experiments"]] for group in found["groups"]], [[f"{new}/2", f"{new}/1"], [f"{old}/1"]])
            self.assertEqual([group["inputs_current"] for group in found["groups"]], [True, False])
            self.assertFalse(found["comparable"])
            self.assertIn("Compare numbers only within a group", found["text"])
        self.stub.pinned = {"data/train/panel.csv": "0" * 64}
        self.assertEqual([group["inputs_current"] for group in self.compare()["comparison"]["groups"]], [True, False])

    def test_all_experiments_are_bounded_and_counted(self):
        self.assertEqual(self.compare()["comparison"]["total"], 0)
        for size in range(3):
            self.search(*[metrics(t=float(size * 4 + place)) for place in range(4)])
        with mock.patch.object(report, "SHOWN", 5):
            found = self.compare()
        rows = found["comparison"]["groups"][0]["experiments"]
        self.assertEqual([one["t_stat"] for one in rows], [11, 10, 9, 8, 7])
        self.assertEqual((found["comparison"]["total"], found["comparison"]["shown"], found["totals"]["attempts_used"]), (12, 5, 12))
        self.assertIn("5 of 12 experiments", found["comparison"]["text"])

    def test_unknown_ids_and_those_of_another_owner_get_the_same_answer(self):
        mine = self.search(metrics())
        with mock.patch.dict(os.environ, {identity.OWNER_ENV: "ben"}):
            other = self.search(metrics())
        answers = [self.compare([f"{mine}/1", one])["error"] for one in (f"{other}/1", f"{'f' * 32}/1", f"{mine}/2", f"{mine}/0", f"{mine}/01", mine, "x", "", f"{mine}/1\n", f"{mine}/١")]
        self.assertEqual({(one["code"], one["message"]) for one in answers}, {("unknown_job", answers[0]["message"])})
        for wrong in ([], [f"{mine}/1"] * 21, f"{mine}/1", [None], 7):
            self.assertEqual(self.compare(wrong)["error"]["code"], "invalid_request")


class Plan(unittest.TestCase):
    def test_the_recorded_plan_is_what_the_calculation_does(self):
        """lab/evaluate.py needs numpy and pandas, so its constants are read from the source."""
        known = {}
        for node in ast.parse((ROOT / "lab" / "evaluate.py").read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) in ("SEGMENTS", "(HOLD, MIN_USABLE, COST)"):
                exec(compile(ast.Module([node], []), "evaluate.py", "exec"), {"dt": __import__("datetime")}, known)
        first, last = known["SEGMENTS"]["research"]
        self.assertEqual(engine.PLAN["research_days"], [str(first), str(last)])
        self.assertEqual(engine.YEARS, (first.year, last.year))
        self.assertEqual((first, last), (date(2020, 1, 1), date(2023, 12, 29)))
        self.assertEqual(engine.PLAN["cost_per_traded_value"], known["COST"])
        self.assertIn(f"the {known['HOLD']} coins with the highest values, equal weights", engine.PLAN["portfolio"])
        self.assertLess(report.LEAST_DAYS, (last - first).days + 1)


if __name__ == "__main__":
    unittest.main()

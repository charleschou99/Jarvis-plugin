"""Promises of the guides on memory, the morning briefing, the graph, research jobs and the offline preview.

Each test quotes the sentence it checks. The expected result comes from the guide and not from the code.
"""
from contextlib import redirect_stdout
from datetime import date, timedelta
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "behavior_tests")]
from colleague.__main__ import main as preview  # noqa: E402
from colleague.agenda import decide  # noqa: E402
from colleague.memory import append  # noqa: E402
from daily import lessons, memory, reflection, service as briefing  # noqa: E402
from graph import discovery, personal, query, service as graph  # noqa: E402
from kit import identity, interpretations, outcomes  # noqa: E402
from kit.profiles import NEEDS_IMPLEMENTATION, implementation  # noqa: E402
from kit.store import digest  # noqa: E402
from lab import service as jobs  # noqa: E402
from lab.engine import Ledger  # noqa: E402
from search_support import PORTFOLIO, SearchCase, panel, with_holdout  # noqa: E402
from tests import graph_fixture  # noqa: E402
from tests.lab_fixture import Stub  # noqa: E402
from tests.test_graph_service import edge, node, research  # noqa: E402

MOMENTUM = "$close/Ref($close,5)-1"
RUN = "{:032x}".format
TALK = {"chat": "Monday", "date": "2026-12-01"}


class Desk(unittest.TestCase):
    """An empty state folder of one person."""

    def setUp(self):
        held = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.state, self.count = Path(held.name) / "state", 0
        self.state.mkdir()
        clean = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
        patch = mock.patch.dict(os.environ, {**clean, identity.OWNER_ENV: "ana", identity.WORKSPACE_ENV: "lab"}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.stub = Stub(self.state)

    def op(self):
        self.count += 1
        return f"op-{self.count}"

    def files(self):
        return {path.relative_to(self.state).as_posix(): path.read_bytes() for path in self.state.rglob("*") if path.is_file()}


# ---------------------------------------------------------------- docs/research-jobs.md

class Jobs(Desk):
    def start(self, attempts=3, operation=None, **more):
        found = jobs.start(self.state, operation or self.op(), "Momentum", attempts, evaluator=self.stub, **more)
        self.assertIsNone(found["error"], found["error"])
        return found["job"]["job_id"]

    def propose(self, job, formula=MOMENTUM, operation=None):
        return jobs.propose(self.state, operation or self.op(), job, "h", formula, evaluator=self.stub)

    def control(self, job, action):
        found = jobs.control(self.state, self.op(), job, action, evaluator=self.stub)
        self.assertIsNone(found["error"], found["error"])
        return found

    def status(self, job=None):
        return jobs.status(self.state, job, evaluator=self.stub)

    def test_the_list_holds_the_newest_fifty_and_the_count_holds_all(self):
        """research-jobs.md: "the list of jobs, newest first and at most 50"; `totals` counts the jobs of the workspace."""
        first = self.start(1)
        self.control(first, "stop")
        folder = next((self.state / "research").glob("*/000001-*"))
        start = json.loads((folder / "ledger.jsonl").read_text(encoding="utf-8").splitlines()[0])
        keep = {name: value for name, value in start.items() if name not in ("seq", "at", "kind", "prev", "job_id", "operation_id")}
        for number in range(2, 53):
            Ledger(folder.with_name(f"{number:06d}-{RUN(number)}")).append("start", job_id=RUN(number), operation_id=f"made-{number}", **keep)
        found = self.status()
        self.assertEqual([job["job_id"] for job in found["jobs"]], [RUN(number) for number in range(52, 2, -1)])
        self.assertEqual(found["totals"]["jobs"], 52)

    def test_a_refusal_that_reports_a_condition_leaves_the_operation_id_free(self):
        """research-jobs.md: "Refusals that only report a condition ... are not recorded, so repeat them with the same ID"."""
        job = self.start()
        self.control(job, "pause")
        self.assertEqual(self.propose(job, operation="same")["error"]["code"], "job_paused")
        self.control(job, "resume")
        found = self.propose(job, operation="same")
        self.assertIsNone(found["error"])
        self.assertEqual((found["operation"]["outcome"], found["operation"]["replayed"], found["job"]["attempts"]["used"]), ("evaluated", False, 1))

    def test_a_repeated_proposal_or_start_shows_the_record_as_it_was_whatever_happened_since(self):
        """research-jobs.md: "A proposal or start of an interactive job returns the record as it was then, whatever happened since"."""
        begun = jobs.start(self.state, "begin", "Momentum", 2, evaluator=self.stub)
        job = begun["job"]["job_id"]
        first = {name: self.propose(job, formula, name) for name, formula in (("good", MOMENTUM), ("refused", "Ref($close,-1)"), ("duplicate", "$close / Ref($close, 5) - 1"))}
        self.assertEqual([found["operation"]["outcome"] for found in first.values()], ["evaluated", "refused", "duplicate"])
        self.control(job, "pause")
        self.control(job, "resume")
        self.propose(job, "$volume")
        self.stub.pinned = {"data/train/panel.csv": "1" * 64}
        calls = self.stub.calls()
        again = {"begin": jobs.start(self.state, "begin", "Momentum", 2, evaluator=self.stub),
                 "good": self.propose(job, MOMENTUM, "good"), "refused": self.propose(job, "Ref($close,-1)", "refused"), "duplicate": self.propose(job, "$close / Ref($close, 5) - 1", "duplicate")}
        for name, found in again.items():
            self.assertTrue(found["operation"]["replayed"], name)
            self.assertEqual(found["job"], {"begin": begun, **first}[name]["job"], name)
        self.assertEqual(self.stub.calls(), calls)

    def test_the_time_of_the_last_change_is_that_of_a_proposal_or_result(self):
        """research-jobs.md: "`updated_at` is the time of the last proposal or result. A pause or the worker's steps do not change it."."""
        job = self.start()
        self.propose(job)
        ledger = next((self.state / "research").glob("*/000001-*/ledger.jsonl"))
        last = json.loads(ledger.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(last["kind"], "result")
        later = "2031-01-01T00:00:00+00:00"
        with mock.patch("lab.engine.datetime", wraps=__import__("datetime").datetime) as clock:
            clock.now.return_value = __import__("datetime").datetime.fromisoformat(later)
            for action in ("pause", "resume", "stop"):
                found = self.control(job, action)["job"]
                self.assertEqual((found["controls"][-1]["at"], found["updated_at"]), (later, last["at"]))

    def test_a_background_job_without_limits_gets_the_normal_ones_and_the_borders_are_allowed(self):
        """research-jobs.md: "Attempts (1 to 10), working minutes (1 to 1440, normally 60) and model calls (1 to 500, normally 60...)"."""
        for attempts, given, wanted in ((1, {}, (60, 60)), (10, {"max_minutes": 1, "max_model_calls": 1}, (1, 1)), (10, {"max_minutes": 1440, "max_model_calls": 500}, (1440, 500)), (2, {"max_minutes": 5}, (5, 60))):
            found = self.status(self.start(attempts, mode="background", **given))["job"]
            self.assertEqual((found["attempts"]["limit"], found["limits"]["minutes"], found["limits"]["model_calls"]), (attempts, *wanted))
        for attempts in (0, 11):
            self.assertEqual(jobs.start(self.state, self.op(), "x", attempts, evaluator=self.stub)["error"]["code"], "invalid_request")

    def test_a_formula_with_a_result_in_an_ended_job_is_a_duplicate_and_no_try(self):
        """research-jobs.md: "One that has a result on the same data in any job of the workspace is a `duplicate`, and `same_as` names the experiment"; it is an uncounted proposal."""
        first = self.start(4)
        self.propose(first, "Std($close,5)")
        self.propose(first)
        self.control(first, "stop")
        second = self.start(2)
        found = self.propose(second)
        self.assertEqual((found["operation"]["outcome"], found["job"]["uncounted_proposals"][-1]["same_as"]), ("duplicate", {"job_id": first, "number": 2}))
        # One that failed has no result, so another try is a real one.
        self.assertEqual(self.propose(second, "Std($close,5)")["job"]["attempts"]["used"], 1)
        self.propose(second, "Ref($close,-1)")
        self.assertEqual((self.status()["totals"]["attempts_used"], jobs.compare(self.state, evaluator=self.stub)["totals"]["attempts_used"]), (3, 3))
        self.assertEqual(jobs.report(self.state, first, evaluator=self.stub)["report"]["tries"]["counted"], 4 + 1)  # The plan of this job and the one real try of the other.

    def test_a_refusal_on_the_command_line_is_an_answer(self):
        """research-jobs.md: "A refusal is an answer too, so only a usage error or an access policy gives an exit code other than 0"."""
        with mock.patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)}):
            for words in (["status", "--job", "f" * 32], ["report", "--job", "f" * 32], ["stop", "--job", "f" * 32, "--operation-id", "1"], ["compare", "--evidence", "f" * 32 + "/1"]):
                out = io.StringIO()
                out.reconfigure = lambda **_: None
                with redirect_stdout(out):
                    self.assertIsNone(jobs.main(words), words)
                self.assertIsNotNone(json.loads(out.getvalue())["error"], words)


class OwnData(SearchCase):
    def test_a_search_needs_ninety_periods_and_no_more_where_no_outcome_overlaps(self):
        """research-jobs.md: "The search needs at least 60 periods before it and 20 in it, so at least 90 in the training part"."""
        for count in (89, 90):
            rows = [{**row, "closed": str(date.fromisoformat(row["opened"]) + timedelta(days=5))} for row in panel(count)]
            rows, _ = with_holdout(rows)
            self.register(f"weeks-{count}", rows, rows[count * 8 - 1]["closed"])
            found = self.begin(f"weeks-{count}")
            self.assertEqual((found["error"] or {}).get("code"), "invalid_request" if count == 89 else None, found["error"])
        self.assertEqual(found["job"]["plan"]["research_periods"]["count"], 60)

    def test_the_same_calculation_with_other_words_beside_it_is_the_same_formula(self):
        """research-jobs.md: "One that has a result on the same data in any job of the workspace is a `duplicate`". A description changes neither the data nor the calculation."""
        self.register("made-up", panel())
        first = self.start(attempts=2)
        self.propose(first, "$close")
        second = self.start(method={**PORTFOLIO, "outputs": ["net mean of each period"]}, attempts=2)
        found = self.propose(second, "$close")
        self.assertEqual((found["operation"]["outcome"], found["job"]["attempts"]["used"]), ("duplicate", 0))
        self.assertEqual(self.report(first)["tries"]["counted"], 2)

    def test_a_copy_of_the_file_under_another_name_is_the_same_data(self):
        """research-jobs.md: "One that has a result on the same data in any job of the workspace is a `duplicate`"; copies of the file are the same data."""
        rows, through = with_holdout(panel())
        for name in ("made-up", "copy"):
            self.register(name, rows, through)
        first = self.start("made-up")
        self.propose(first, "$close")
        found = self.propose(self.start("copy"), "$close")
        self.assertEqual((found["operation"]["outcome"], found["job"]["uncounted_proposals"][-1]["same_as"]), ("duplicate", {"job_id": first, "number": 1}))

    def test_the_later_periods_are_in_the_report_only_and_the_brief_gets_every_try(self):
        """research-jobs.md: "They are shown in `later_periods` and never stored in the record"; "`for_brief` holds ... `search`, `tries`, `dataset_id` and `analysis_method`"."""
        self.register("made-up", panel(effect=0.02))
        job = self.start(attempts=3)
        self.propose(job, "$close")
        self.assertIsNone(self.report(job)["later_periods"])  # Nothing about them while the search runs.
        self.propose(job, "$volume")
        self.propose(job, "$close/($volume-$volume)")  # Fails, and counts.
        folder = self.state / "research"
        before = {path: path.read_bytes() for path in folder.rglob("*.json*")}
        found = self.report(job)
        self.assertEqual(found["conclusion"]["outcome"], "worth_review")
        self.assertGreater(found["later_periods"]["mean"], 0)
        self.assertEqual({path: path.read_bytes() for path in folder.rglob("*.json*")}, before)
        self.assertNotIn(str(found["later_periods"]["mean"]), "".join(content.decode() for content in before.values()) + json.dumps(self.status(job)))
        self.assertEqual({name: found["for_brief"][name] for name in ("search", "tries", "dataset_id")}, {"search": {"job_id": job, "attempt": 1}, "tries": 3, "dataset_id": "made-up"})
        self.assertEqual(found["for_brief"]["analysis_method"]["score"], {"kind": "formula", "formula": "$close"})


# ---------------------------------------------------------------- docs/research-graph.md

class Answers(unittest.TestCase):
    def chain(self, steps):
        names = [f"idea:n{number}" for number in range(steps + 1)]
        return query.Graph(research([node(name) for name in names], [edge(one, other, "derived_from") for one, other in zip(names, names[1:])])), names

    def test_a_chain_has_up_to_six_steps(self):
        """research-graph.md: "The shortest chains of up to 6 steps"."""
        for steps, wanted in ((6, 1), (7, 0)):
            records, names = self.chain(steps)
            self.assertEqual(len(query.connect(records, names[0], names[-1])[1]), wanted, steps)

    def test_neighbours_come_from_up_to_three_steps_away(self):
        """research-graph.md: "their neighbours up to 3 steps away"."""
        records, names = self.chain(5)
        found, *_ = query.expand(records, [names[0]], depth=3)
        self.assertEqual({one["id"] for one in found["nodes"]}, set(names[:4]))
        with self.assertRaises(query.QueryError) as caught:
            query.expand(records, [names[0]], depth=4)
        self.assertEqual(caught.exception.code, "invalid_request")

    def test_an_answer_holds_a_thousand_connections_and_says_if_there_were_more(self):
        """research-graph.md: "An answer holds at most 1000 edges, and `truncated` says if there were more"."""
        for count, more in ((45, False), (46, True)):  # 990 and 1035 pairs.
            names = [f"idea:n{number}" for number in range(count)]
            records = query.Graph(research([node(name) for name in names], [edge(one, other, "derived_from") for at, one in enumerate(names) for other in names[at + 1:]]))
            found, *_ = query.expand(records, [names[0]], limit=200)
            self.assertEqual((found["shown"], len(found["edges"]), found["truncated"]), (count, min(count * (count - 1) // 2, 1000), more))

    def gaps(self, state="current", unsure=False, **more):
        """Two studies of one idea that contradict each other."""
        study = ["study:" + RUN(1), "study:" + RUN(2)]
        records = research([node("idea:a", state=state, **more), *map(node, study)], [*(edge("idea:a", name, "tested_by") for name in study), edge(*study, "contradicts", "computed", "Signs differ.")])
        return [gap["kind"] for gap in query.gaps(query.Graph({**records, "unsure": ["idea:a"] if unsure else []}))[0]]

    def test_a_paused_idea_has_no_open_contradiction(self):
        """research-graph.md, on gaps: "Paused ideas ... are left out"."""
        self.assertIn("open_contradiction", self.gaps())
        self.assertEqual(self.gaps("paused"), [])

    def test_an_idea_outside_finance_has_no_open_contradiction(self):
        """research-graph.md, on gaps: "ideas that Jarvis refuses today as outside finance, are left out"."""
        self.assertEqual(self.gaps(outcome="refused"), [])

    def test_an_idea_that_may_be_paused_has_no_open_contradiction(self):
        """research-graph.md, on gaps: "So are ideas whose note about priority cannot be read"."""
        self.assertEqual(self.gaps(unsure=True), [])

    def test_only_eight_folders_of_an_agent_are_read(self):
        """research-graph.md: "until you name its folders at the computer, up to eight, separated by `;`"."""
        with tempfile.TemporaryDirectory() as held:
            for count, told in ((8, 0), (9, 1)):
                read = []
                with mock.patch.dict(os.environ, {discovery.SETTING: os.pathsep.join(str(Path(held) / str(number)) for number in range(count))}), \
                        mock.patch.object(discovery, "_mind", lambda place, *_: read.append(place.name) or (None, 0)):
                    missing = discovery.read("ana", "lab")[3]
                self.assertEqual((read, len(missing)), ([str(number) for number in range(8)], told))


class PausedIdea(unittest.TestCase):
    """Two studies of one idea in the shared workspace, with conclusions that oppose each other."""

    def test_a_pause_takes_every_gap_of_the_idea_away(self):
        """research-graph.md, on gaps: "Paused ideas ... are left out"."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as held, mock.patch.dict(os.environ):
            state = Path(held) / "state"
            state.mkdir()
            runs, _ = graph_fixture.workspace(state, Path(held) / "data")
            for run, said in ((runs[1], "unsupported"), (runs[0], "promising")):
                found, = outcomes.findings(state, run_id=run)
                with graph_fixture.as_08_recorded():
                    interpretations.record(state, operation_id="say-" + run, run_id=run, evidence_sha256=found["evidence_sha256"], conclusion=said, rationale="As read.", revisit="With more events.")
            idea = next(one["id"] for one in graph.expand(state, ["study:" + runs[0]])["graph"]["nodes"] if one["kind"] == "idea")
            about = {idea, *("study:" + run for run in runs)}

            def kinds():
                return {gap["kind"] for gap in graph.gaps(state)["gaps"] if about & set(gap["ids"])}
            self.assertIn("open_contradiction", kinds())
            briefing.remember(state, operation_id="pause", kind="priority", key="priority", value="paused", profile_id=idea.partition(":")[2])
            self.assertEqual(kinds(), set())


class Memory(Desk):
    def change(self, name, *given, **named):
        found = getattr(graph, name)(self.state, self.op(), *given, **named)
        self.assertIsNone(found["error"], found["error"])
        return found

    def items(self, **named):
        found = graph.items(self.state, **named)
        self.assertIsNone(found["error"], found["error"])
        return found

    def note(self, value, key="margin", kind="preference"):
        return briefing.remember(self.state, operation_id=self.op(), kind=kind, key=key, value=value)

    def test_saving_the_same_value_again_leaves_the_note_as_it_is(self):
        """daily.md: "Saving the same value again leaves the note as it is and counts as one more entry of its history"."""
        self.note("gross, not net")
        before = self.items()["items"]
        self.note("gross, not net")
        after = self.items()["items"]
        self.assertEqual([item["value"] for item in after], ["gross, not net"])
        self.assertEqual(after[0]["earlier"], before[0]["earlier"] + 1)

    def test_the_list_holds_fifty_items_and_goes_on_after_the_last_one_seen(self):
        """research-graph.md: "the last created first, up to 50 or `limit` ... `before` is the `item_id` of the last one seen"."""
        with mock.patch("daily.memory.now", side_effect=[f"2026-01-01T00:{number:02d}:00+00:00" for number in range(60)] * 3):
            for number in range(52):
                self.note(f"value {number}", f"key-{number}")
        first = self.items()
        rest = self.items(before=first["items"][-1]["item_id"])
        self.assertEqual((len(first["items"]), first["total"], len(rest["items"])), (50, 52, 2))
        self.assertEqual({item["value"] for part in (first, rest) for item in part["items"]}, {f"value {number}" for number in range(52)})

    def test_a_summary_waits_in_every_mode_that_takes_one(self):
        """research-graph.md: "A `summary` is always the words of a model ... So it waits also when the person asked for it, and in `manual` it is refused"."""
        for mode, code in (("suggest", None), ("automatic", None), ("manual", "mode_refuses"), ("temporary", "mode_refuses")):
            self.change("set_mode", mode, at_host=True, highest="automatic")
            found = graph.suggest(self.state, self.op(), "summary", mode, "We spoke about margins.", source=TALK)
            self.assertEqual((found["error"] or {}).get("code"), code, mode)
            if code is None:
                self.assertEqual((found["operation"]["outcome"], found["item"]["status"], found["item"]["said_by"]), ("suggested", "suggested", "model"), mode)
                self.assertEqual(graph.suggest(self.state, self.op(), "summary", mode, "Mine.", source=TALK, said_by="person")["error"]["code"], "invalid_request")

    def test_temporary_mode_does_not_tell_whether_something_is_saved(self):
        """research-graph.md: "In `temporary` an answer does not say whether something is saved"."""
        item = self.change("suggest", "question", "why", "Why margins?", said_by="person")["item"]
        self.change("save_layout", {}, "morning")
        self.change("set_mode", "temporary")
        never = "memory:" + "0" * 32

        def same(call, one, other):
            answers = [json.dumps({name: value for name, value in call(given).items() if name != "operation"}).replace(given, "X") for given in (one, other)]
            self.assertEqual(*answers)
        same(lambda name: graph.explain(self.state, name), item["item_id"], never)
        same(lambda name: graph.expand(self.state, [name]), item["item_id"], never)
        same(lambda name: graph.connect(self.state, name, "idea:a"), item["item_id"], never)
        same(lambda name: graph.items(self.state, before=name), item["item_id"], never)
        same(lambda name: graph.correct(self.state, "c-" + name[-4:], name, item["version"], "New."), item["item_id"], never)
        same(lambda name: graph.decide(self.state, "d-" + name[-4:], name, item["version"], "confirm"), item["item_id"], never)
        same(lambda name: graph.layout(self.state, name), "morning", "evening")
        self.assertEqual((graph.items(self.state)["total"], graph.layouts(self.state)["layout"]), (0, None))

    def test_lists_and_counts_in_temporary_mode_are_those_of_an_empty_memory(self):
        """research-graph.md, on `temporary`: "nothing personal is returned"; "`total` counts only what this person may see now"."""
        def seen():
            self.change("set_mode", "temporary")
            return [{name: value for name, value in call(self.state).items() if name != "operation"} for call in (graph.search, graph.gaps, graph.items, graph.view, graph.layouts, graph.settings)]
        before = seen()
        self.change("set_mode", "suggest")
        self.note("gross, not net")
        self.change("suggest", "question", "why", "Why margins?", said_by="person")
        self.change("suggest", "excerpt", "", "Margins fell.", source=TALK)
        self.change("save_layout", {}, "morning")
        self.assertEqual(self.items()["total"], 3)
        self.assertEqual(seen(), before)

    def test_a_text_of_five_hundred_characters_is_whole_and_a_longer_one_is_cut_without_a_version(self):
        """research-graph.md: "Texts in lists end after 500 characters with `…`"; "A text that was cut has no version"."""
        for length in (500, 501):
            item = self.change("suggest", "question", f"q{length}", "x" * length, said_by="person")["item"]
            shown = next(one for one in self.items()["items"] if one["item_id"] == item["item_id"])
            self.assertEqual((shown["value"], shown["version"]), ("x" * 500, item["version"]) if length == 500 else (shown["value"], None))
            self.assertEqual(shown["value"].endswith("…"), length > 500)
            whole = graph.explain(self.state, item["item_id"])["item"]["memory"]
            self.assertEqual((whole["value"], whole["version"]), ("x" * length, item["version"]))

    def test_excerpts_of_a_review_are_kept_in_manual_mode_and_can_be_forgotten(self):
        """research-graph.md: "`jarvis_review_research(conversations=...)` works in `manual` too ... They are listed and can be forgotten"."""
        self.change("set_mode", "manual")
        reflection.review(self.state, operation_id="r", conversations=[{"id": "talk", "date": "2026-12-01", "text": "Quagga margins matter."}])
        item, = self.items()["items"]
        self.assertIn("Quagga", item["value"])
        self.assertEqual(self.change("forget", item["item_id"], item["version"])["operation"]["outcome"], "forgotten")
        self.assertEqual(self.items()["items"], [])
        self.assertNotIn(b"Quagga", b"".join(self.files().values()))

    def test_a_lesson_trial_writes_nothing(self):
        """research-memory.md: "`jarvis_lesson_trial` returns the synthetic transfer case for a control or lesson arm and writes nothing"."""
        for idea in ("one", "two"):
            memory.remember(self.state, operation_id=self.op(), kind="correction", key="coverage", profile_id=idea,
                            value="Missing historical constituent membership; constituent data is unavailable.")
        lesson = reflection.review(self.state, operation_id="r")["proposed_lessons"][0]["lesson_id"]
        lessons.review(self.state, operation_id="d", lesson_id=lesson, reviewer="Ana", decision="approve", note="Checked.")
        before = self.files()
        found = {arm: lessons.trial(self.state, lesson_id=lesson, arm=arm) for arm in ("control", "lesson")}
        self.assertEqual(self.files(), before)
        self.assertEqual(found["lesson"].pop("lesson")["lesson_id"], lesson)
        self.assertEqual({**found["lesson"], "arm": "control"}, found["control"])  # The control arm is the same case and does not see the lesson.

    def test_the_settings_name_the_folder_of_the_records(self):
        """research-graph.md: "Without arguments, `note` also names the folder of the records"."""
        self.assertIn(str(self.state), graph.settings(self.state)["note"])


# ---------------------------------------------------------------- docs/colleague.md

def row(event, after, control="0", day="2026-06-01"):
    return {"date": day, "event_id": event, "cohort": "desk", "iv_before": "0", "iv_after": after, "control_iv_change": control}


def prices(project="iv", rows=None, **more):
    return {"kind": "panel", "project": project, "source": "packet-v1", "training_through": "2026-06-01", "round_trip_cost_iv_points": "1", "rows": rows or [row("e1", "2"), row("e2", "3")], **more}


def ask(project="margin", available=("sales",)):
    return {"kind": "question", "project": project, "question": "Can we measure gross margin?", "required_inputs": ["sales", "COGS"], "available_inputs": list(available)}


def brief(project="gaps", ready=True, **more):
    method = {"module": "paired_event_change", **implementation({"module": "paired_event_change"})}
    body = {"profile_id": project, "profile_sha256": "ab" * 32, "revision": 1, "question": "Do gaps fill?", "implementation_requirements": [], **({"analysis_method": method} if ready else {}), **more}
    return {"kind": "brief", "project": project, "draft_id": "d1", "output": {
        "brief": body, "brief_sha256": digest(body), **{name: body[name] for name in ("profile_id", "profile_sha256", "revision")},
        "readiness": "clarify" if body.get("open_questions") else "review", "execution_readiness": "ready" if ready else NEEDS_IMPLEMENTATION}}


def note(project, text="Mind the cost."):
    return {"kind": "note", "project": project, "text": text}


def focus(project):
    return {"kind": "focus", "project": project}


def days(*events):
    receipt, found = None, []
    for number, one in enumerate(events, 1):
        receipt = decide(receipt, {"date": f"2026-06-{number:02d}", "events": one})
        found.append(receipt)
    return found


class Preview(unittest.TestCase):
    def test_what_is_highlighted_when_several_projects_changed(self):
        """colleague.md: "Only one is highlighted: a changed focus project first, then blockers, analyses, review readiness and acknowledgements"."""
        kinds = [("blocked", lambda: ask("blocker")), ("analysis", lambda: prices("numbers")), ("review", lambda: brief("ready")), ("acknowledge", lambda: ask("answered", ("sales", "COGS")))]
        for place, (action, make) in enumerate(kinds):
            for turned in (1, -1):
                found = days([ask("quiet")], [make() for _, make in kinds[place:]][::turned])[-1]
                self.assertEqual((found["action"], found["message"].partition(":")[0], len(found["projects"])), (action, make()["project"], 1 + len(kinds) - place))
        # The focus project comes first, also when its change is the smallest.
        found = days([ask("quiet")], [ask("blocker"), prices("numbers"), note("quiet")])[-1]
        self.assertEqual((found["action"], found["message"].partition(":")[0]), ("acknowledge", "quiet"))

    def test_only_a_focus_changes_the_priority_after_the_first_project(self):
        """colleague.md: "Only an explicit `focus` changes priority after the first project"."""
        found = days([prices("iv"), ask()], [ask("other")], [note("other", "Please focus on other.")], [focus("margin")], [prices("iv", source="packet-v2")])
        self.assertEqual([one["focus"] for one in found], ["iv", "iv", "iv", "margin", "margin"])

    def test_events_apply_in_order_and_need_a_known_project(self):
        """colleague.md: "`focus` and `note` must refer to a known project. Today's events are applied in order"."""
        self.assertEqual(days([ask(), prices("iv"), focus("iv"), note("iv", "one"), note("iv", " two\n")])[0]["projects"]["iv"]["note"], " two\n")
        for events in ([focus("margin"), ask()], [note("margin"), ask()], [ask(), focus("nowhere")], [ask(), note("nowhere")]):
            with self.assertRaises(ValueError):
                days(events)

    def test_kinds_of_projects_stay_apart_and_labels_are_plain(self):
        """colleague.md: "A `panel` project and a `brief` are distinct"; "`project` is a local label (lowercase letters, digits and hyphen-separated words)"."""
        for first, second in ((prices("one"), brief("one")), (brief("one"), prices("one")), (ask("one"), prices("one"))):
            with self.assertRaises(ValueError):
                days([first], [second])
        self.assertIn("a-1-b", days([ask("a-1-b")])[0]["projects"])
        for label in ("Margin", "gross margin", "gross_margin", "", "../x"):
            with self.assertRaises(ValueError, msg=label):
                days([ask(label)])

    def test_a_receipt_has_the_named_fields(self):
        """colleague.md: the fields of a receipt and of each kind of project; "`note` (default null)"; "`interventions` (empty unless ...)"."""
        found = days([ask(), prices("iv"), brief()])[0]
        self.assertEqual(set(found), {"date", "focus", "projects", "action", "message", "interventions"})
        self.assertEqual(found["interventions"], [])
        self.assertEqual({name: set(project) for name, project in found["projects"].items()}, {
            "margin": {"kind", "note", "question", "missing_inputs"}, "iv": {"kind", "note", "analysis"},
            "gaps": {"kind", "note", "draft_id", "profile_id", "profile_sha256", "revision", "brief_sha256", "question", "execution_readiness", "readiness", "implementation_requirements"}})
        self.assertEqual([project["note"] for project in found["projects"].values()], [None] * 3)

    def test_a_note_stays_when_its_project_changes(self):
        """colleague.md: "`note` stores the researcher's latest `text` verbatim for that project"; "Each project retains its ... latest `note`"."""
        found = days([prices("iv"), brief(), ask()], [note(name, f"On {name}.") for name in ("iv", "gaps", "margin")],
                     [prices("iv", source="packet-v2"), brief(revision=2), ask(available=("sales", "COGS"))])[-1]
        self.assertEqual({name: project["note"] for name, project in found["projects"].items()}, {name: f"On {name}." for name in ("iv", "gaps", "margin")})

    def test_earlier_numbers_are_those_of_the_changed_events(self):
        """colleague.md: "`previous_values` (prior control and excess for changed IDs when available)", "`controls` (current matched control by ID)"."""
        found = days([prices()], [prices(rows=[row("e1", "2", "1.5"), row("e3", "3")])])
        self.assertEqual((found[0]["projects"]["iv"]["analysis"]["previous_values"], found[0]["projects"]["iv"]["analysis"]["previous_mean"]), ({}, None))
        after = found[1]["projects"]["iv"]["analysis"]
        self.assertEqual(after["changed_events"], ["e1", "e2", "e3"])
        self.assertEqual(after["previous_values"], {"e1": {"control": "0", "excess": "2"}, "e2": {"control": "0", "excess": "3"}})
        self.assertEqual((after["controls"], after["previous_mean"], after["mean"]), ({"e1": "1.5", "e3": "0"}, "2.5", "1.75"))

    def test_numbers_from_after_the_day_are_refused(self):
        """colleague.md: "`rows` (training observations only ...)"; "Reject late rows"."""
        with self.assertRaises(ValueError):
            decide(None, {"date": "2026-05-31", "events": [prices()]})
        with self.assertRaises(ValueError):
            days([prices(rows=[row("e1", "2"), row("e2", "3", day="2026-06-02")])])

    def test_open_questions_block_a_brief_whose_method_is_ready(self):
        """colleague.md: "A ready method is not authorization"; `action` is `review` only for a brief that can be reviewed."""
        found = days([brief(open_questions=["Which exit?"])])[0]
        self.assertEqual((found["action"], found["projects"]["gaps"]["execution_readiness"]), ("blocked", "ready"))

    def test_an_identical_day_returns_its_first_receipt_and_showing_writes_nothing(self):
        """colleague.md: "Replaying an identical date returns its original receipt"; "`show` is read-only"."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as held:
            state = Path(held)
            first = append(state, {"date": "2026-06-01", "events": [prices()]}, decide)
            append(state, {"date": "2026-06-02", "events": [prices(source="packet-v2", rows=[row("e1", "0"), row("e2", "0")]), ask(), focus("margin")]}, decide)
            self.assertEqual(append(state, {"date": "2026-06-01", "events": [prices()]}, decide), first)
            before = {path.name: path.read_bytes() for path in state.iterdir()}
            for words in (["show"], ["show", "iv"], ["--json", "show", "margin"]):
                out = io.StringIO()
                with redirect_stdout(out):
                    preview(["--state", str(state), *words])
                self.assertTrue(out.getvalue().strip())
            self.assertEqual({path.name: path.read_bytes() for path in state.iterdir()}, before)


if __name__ == "__main__":
    unittest.main()

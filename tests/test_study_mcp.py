"""One study of each type through the real server, as a client drives it: from the file to the opened holdout, and one that stays shut.

The client here knows only what a tool answers: it repairs what jarvis_check_study names with the tool that the answer names. The rows are made
up, and the independent program in behavior_tests/ makes the second calculation from the packet alone.
"""
import asyncio
from contextlib import closing
import csv
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "behavior_tests"))  # After tests, where a module of the same name exists.
from evidence_support import reference  # noqa: E402
from readiness_support import APPROVED, BASIS, CUTOFFS, ENDS, LOG, TOPICS, study_of, whole  # noqa: E402
from search_support import PORTFOLIO, panel, with_holdout  # noqa: E402
from spec_support import approve_earlier  # noqa: E402

PERSON = "Lea Brandt"
NEW = {"jarvis_check_study", "jarvis_attach_log", "jarvis_blind_packet", "jarvis_blind_compare", "jarvis_blind_resolve", "jarvis_review_packet", "jarvis_submit_objections",
       "jarvis_resolve_objection", "jarvis_register_dataset"}


def said(result):
    return "".join(getattr(block, "text", "") for block in result.content)


class Desk(unittest.TestCase):
    """A state folder, an import folder, a register of looks and servers that use them."""

    def setUp(self):
        held = TemporaryDirectory(prefix="jarvis-study-", ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.root = Path(held.name)
        self.state, self.incoming = self.root / "state", self.root / "incoming"
        self.incoming.mkdir()

    def server(self, **more):
        environment = {name: value for name, value in os.environ.items() if not name.startswith(("JARVIS_", "LAB_"))}
        environment |= {"JARVIS_STATE_DIR": str(self.state), "JARVIS_IMPORT_DIR": str(self.incoming), "JARVIS_DATASETS_FILE": str(self.root / "datasets.json"),
                        "JARVIS_EXPOSURE_FILE": str(self.root / "looks.sqlite3"), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", **more}
        return Client(stdio_client(StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")], env=environment)))

    async def get(self, client, tool, **arguments):
        found = await client.call_tool(tool, arguments)
        self.assertFalse(found.is_error, f"{tool}: {said(found)[:3000]}")
        return found.structured_content

    async def refused(self, client, tool, **arguments):
        found = await client.call_tool(tool, arguments)
        self.assertTrue(found.is_error, f"{tool} accepted it: {said(found)[:600]}")
        return said(found)

    def journal(self, query, values=()):
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db, db:
            return db.execute(query, values).fetchall()

    def file(self, name, rows):
        text = io.StringIO()
        writer = csv.DictWriter(text, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        (self.incoming / f"{name}.csv").write_text(text.getvalue(), encoding="utf-8", newline="")
        return f"{name}.csv"

    async def registered(self, client, name, rows, date_column):
        return await self.get(client, "jarvis_register_dataset", path=self.file(name, rows), meta={
            "dataset_id": name, "source": "Made-up panel", "version": "1", "asset_class": "equities", "date_column": date_column, "by": PERSON, "request": "The first idea"})

    async def trained(self, client, kind="event", *, earlier=False, plan=None, **changes):
        """From the file to the training result. Returns {"order", "training", "later", "rows"}."""
        base, rows, later = study_of(kind)
        added = await self.registered(client, "one", rows, ENDS[kind])
        self.assertIn("jarvis_split_dataset", added["next_action"])
        await self.get(client, "jarvis_split_dataset", dataset_id="one", date_column=ENDS[kind], training_through=CUTOFFS[kind])
        draft = await self.get(client, "jarvis_frame_brief", request=whole(kind, base, rows, plan=plan, **changes), topic=TOPICS[kind], operation_id="frame")
        self.assertEqual((draft["output"]["readiness"], draft["output"]["execution_readiness"]), ("review", "ready"), draft["output"])
        self.draft = draft
        done = await self.get(client, "jarvis_approve_brief", draft_id=draft["run_id"], brief_sha256=draft["output"]["brief_sha256"], reviewer=PERSON)
        if earlier:
            approve_earlier(self.state, {"run_id": done["approval_id"]}, APPROVED[kind])
        order = (await self.get(client, "jarvis_create_work_order", approval_id=done["approval_id"]))["run_id"]
        training = (await self.get(client, "jarvis_run_study", order_id=order, dataset_id="one"))["run_id"]
        return {"order": order, "training": training, "later": later, "rows": rows, "kind": kind}

    async def packet(self, client, tool, run_id):
        """A whole packet, put together from its parts as next_action says."""
        name = "run_id" if tool == "jarvis_blind_packet" else "training_run_id"
        whole_ = part = await self.get(client, tool, **{name: run_id})
        while (at := part["rows_in_this_part"])["last"] < at["of"]:
            self.assertIn(f"first_row {at['last'] + 1}", part["next_action"])
            part = await self.get(client, tool, **{name: run_id, "packet_id": whole_["packet_id"], "first_row": at["last"] + 1})
            self.assertEqual(part["rows"][0][0], at["last"] + 1)
            whole_["rows"] += part["rows"]
        self.assertEqual([row[0] for row in whole_["rows"]], list(range(1, at["of"] + 1)))
        return whole_

    async def second_opinion(self, client, at):
        packet = await self.packet(client, "jarvis_blind_packet", at["training"])
        self.assertNotIn("mean", json.dumps(sorted(packet)))
        return await self.get(client, "jarvis_blind_compare", run_id=at["training"], answer=reference(at["kind"]).answer(packet))

    async def until_ready(self, client, at):
        """Do what the answers say, and nothing else, until nothing stands against opening."""
        used = []
        for _ in range(5):
            found = await self.get(client, "jarvis_check_study", training_run_id=at["training"])
            if found["ready"]:
                return found, used
            tool = found["next_tool"]
            self.assertNotIn(tool, used, "the same repair was asked for twice")
            used.append(tool)
            if tool == "jarvis_attach_log":
                await self.get(client, tool, training_run_id=at["training"], entries=LOG, texts=["This is one historical test."],
                               **({"cost_basis": BASIS[at["kind"]]} if BASIS[at["kind"]] else {}))
            elif tool == "jarvis_blind_packet":
                self.assertEqual((await self.second_opinion(client, at))["outcome"], "agreed")
            else:
                self.fail(f"{tool}: {found['blockers']}")
        self.fail("never ready")


class HonestStudies(Desk):
    def study(self, kind, unit):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client, kind)
                self.assertIn("Chance to show the effect", self.draft["evidence_plan_markdown"])
                self.assertNotIn("notice", self.draft["output"])
                early = await self.refused(client, "jarvis_freeze_training", training_run_id=at["training"], readiness_sha256="0" * 64, person=PERSON)
                self.assertRegex(early, r"still sealed.*\(1\).*\(2\).*Next action: Repair every point, beginning with jarvis_")
                shut = await self.refused(client, "jarvis_run_study", order_id=at["order"], dataset_id="one", partition="holdout")
                self.assertRegex(shut, "Freeze .*Next action: Call jarvis_check_study")

                found, used = await self.until_ready(client, at)
                self.assertEqual(sorted(used), ["jarvis_attach_log", "jarvis_blind_packet"])
                self.assertEqual((found["stage"], found["next_tool"], found["study_type"], found["highest_grade"]["holdout"]), ("ready", "jarvis_freeze_training", kind, "historical_holdout"))
                for part in ("**Claim** · confirm:", "**Approved** · ", f"by {PERSON}", unit, "95% range", "**Chance of a clear answer** · If the true effect is", f"**Counts as shown if** · the holdout mean{'' if kind == 'prediction' else ' after costs'} lies above about ", "the approved criterion, and 1.96 standard errors above 0", "**Tried before** · ",
                             "**Highest grade** · The most this holdout can give is historical_holdout", "**Who could have read the holdout** · The holdout was not technically enforced", "**Keeps the holdout shut** · none", "**Warnings** · ", "**What you decide** · "):
                    self.assertIn(part, found["screen"])
                self.assertLess(len(found["screen"]), 3000, "more than one screen")

                opened = await self.get(client, "jarvis_freeze_training", training_run_id=at["training"], readiness_sha256=found["readiness_sha256"], person=PERSON)
                self.assertEqual((opened["opening"]["person"], opened["exposure"]["holdout_freshness"]), (PERSON, "fresh"))
                held = await self.get(client, "jarvis_run_study", order_id=at["order"], dataset_id="one", partition="holdout")
                read = await self.get(client, "jarvis_get_run", run_id=held["run_id"])
                self.assertEqual((read["opening"]["person"], read["opening"]["highest_grade"], read["output"]["n"]), (PERSON, "historical_holdout", found["holdout_observations"]))
                self.assertIn("evidence_plan_markdown", await self.get(client, "jarvis_get_run", run_id=self.draft["run_id"]))
                after = await self.get(client, "jarvis_check_study", training_run_id=at["training"])
                self.assertEqual((after["stage"], after["next_tool"], after["holdout_runs"]), ("open", "jarvis_record_conclusion", [held["run_id"]]))

                record = {"run_id": held["run_id"], "evidence_sha256": read["evidence_sha256"], "rationale": "The approved criteria.", "revisit": "New data."}
                never = await self.refused(client, "jarvis_record_conclusion", operation_id="1", conclusion="validated", **record)
                self.assertIn("historical", never)
                await self.get(client, "jarvis_record_conclusion", operation_id="2", conclusion="promising", **record)
        asyncio.run(walk())

    def test_an_event_study(self):
        self.study("event", "percentage points")

    def test_a_portfolio_study(self):
        self.study("portfolio", "percentage points per period")

    def test_a_prediction_study(self):
        self.study("prediction", "rank correlation")

    def test_later_data_confirms_the_frozen_design_once(self):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client, earlier=True)
                await self.registered(client, "later", at["later"], "date")
                ask = {"training_run_id": at["training"], "confirmation_dataset_id": "later"}
                found = await self.get(client, "jarvis_check_study", **ask)
                self.assertEqual(([item["code"] for item in found["blockers"]], found["blockers"][0]["tool"], found["ready"]), (["not_frozen"], "jarvis_freeze_training", False))
                use = {"order_id": at["order"], "dataset_id": "later", "partition": "confirmation"}
                self.assertRegex(await self.refused(client, "jarvis_run_study", **use), "This data was not used.*Next action: Ask jarvis_check_study with confirmation_dataset_id")

                found, _ = await self.until_ready(client, at)
                await self.get(client, "jarvis_freeze_training", training_run_id=at["training"], readiness_sha256=found["readiness_sha256"], person=PERSON)
                await self.get(client, "jarvis_run_study", order_id=at["order"], dataset_id="one", partition="holdout")
                before = self.journal("SELECT COUNT(*) FROM events")
                unknown = await self.get(client, "jarvis_check_study", training_run_id=at["training"], confirmation_dataset_id="nobody")
                self.assertEqual((unknown["blockers"][0]["code"], unknown["blockers"][0]["tool"]), ("dataset_unknown", "jarvis_register_dataset"))
                found = await self.get(client, "jarvis_check_study", **ask)
                self.assertEqual((found["ready"], found["next_tool"], found["blockers"], found["dataset_id"]), (True, "jarvis_run_study", [], "later"))
                self.assertEqual(self.journal("SELECT COUNT(*) FROM events"), before, "asking is free")
                self.assertIn("takes one dataset with observations. Next action: Leave out ledger_dataset_id", await self.refused(client, "jarvis_run_study", **use, ledger_dataset_id="one", marks_dataset_id="one"))

                done = await self.get(client, "jarvis_run_study", **use)
                read = await self.get(client, "jarvis_get_run", run_id=done["run_id"])
                self.assertIn("had its confirmation", await self.refused(client, "jarvis_run_study", **use))
                calculated = await self.packet(client, "jarvis_blind_packet", done["run_id"])
                await self.get(client, "jarvis_blind_compare", run_id=done["run_id"], answer=reference("event").answer(calculated))
                recorded = await self.get(client, "jarvis_record_conclusion", operation_id="1", run_id=done["run_id"], evidence_sha256=read["evidence_sha256"], conclusion="validated",
                                          rationale="The approved criteria.", revisit="New data.")
                self.assertEqual((recorded["conclusion"], recorded["grade"]["grade"]), ("validated", "confirmed"))
        asyncio.run(walk())


class OpenWarnings(Desk):
    """What the check warns about keeps the holdout and later data shut, until the client brings the answer of the person."""

    def test_each_warning_is_accepted_or_nothing_opens(self):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client, earlier=True, plan={"claim": "estimate"})
                run = {"training_run_id": at["training"]}
                await self.get(client, "jarvis_attach_log", **run, entries=LOG, cost_basis=BASIS["event"])
                found = await self.get(client, "jarvis_check_study", **run)
                codes = sorted(item["code"] for item in found["warnings"])
                self.assertEqual((found["ready"], codes), (True, ["independent_calculation_missing", "texts_not_attached"]))
                self.assertIn("Whether you accept these 2 warnings", found["screen"])
                self.assertIn("Never answer that for them", found["next_action"])
                given = {**run, "readiness_sha256": found["readiness_sha256"], "person": PERSON}
                for accepted in ({}, {"accepted_warnings": codes[:1]}, {"accepted_warnings": [*codes, "timing_not_shown"]}):
                    shut = await self.refused(client, "jarvis_freeze_training", **given, **accepted)
                    self.assertRegex(shut, "until the person accepts exactly these.*Next action: Call jarvis_check_study again, show the person")
                    for item in found["warnings"]:
                        self.assertIn(item["statement"], shut)
                self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_freezes"), [(0,)])
                opened = await self.get(client, "jarvis_freeze_training", **given, accepted_warnings=codes)
                self.assertEqual(opened["opening"]["accepted_warnings"], codes)
        asyncio.run(walk())

    def test_later_data_with_a_warning(self):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client, earlier=True)
                found, _ = await self.until_ready(client, at)
                await self.get(client, "jarvis_freeze_training", training_run_id=at["training"], readiness_sha256=found["readiness_sha256"], person=PERSON)
                study = {"order_id": at["order"], "dataset_id": "one", "partition": "holdout"}
                self.assertIn("belong to partition confirmation", await self.refused(client, "jarvis_run_study", **study, accepted_warnings=["too_little_data"]))
                await self.get(client, "jarvis_run_study", **study)
                await self.registered(client, "later", at["later"][:79], "date")
                found = await self.get(client, "jarvis_check_study", training_run_id=at["training"], confirmation_dataset_id="later")
                self.assertEqual((found["ready"], [item["code"] for item in found["warnings"]], found["next_tool"]), (True, ["too_little_data"], "jarvis_run_study"))
                use = {"order_id": at["order"], "dataset_id": "later", "partition": "confirmation"}
                self.assertRegex(await self.refused(client, "jarvis_run_study", **use), "nobody has decided.*Next action: Ask jarvis_check_study.*show the person its open warnings")
                read = {**use, "readiness_sha256": found["readiness_sha256"], "person": PERSON}
                self.assertIn(found["warnings"][0]["statement"], await self.refused(client, "jarvis_run_study", **read))
                self.assertEqual(self.journal("SELECT COUNT(*) FROM dataset_splits WHERE dataset_id='later'"), [(0,)])
                done = await self.get(client, "jarvis_run_study", **read, accepted_warnings=["too_little_data"])
                shown = await self.get(client, "jarvis_get_run", run_id=done["run_id"])
                self.assertEqual((shown["opening"]["later_data"]["person"], shown["opening"]["later_data"]["accepted_warnings"]), (PERSON, ["too_little_data"]))
        asyncio.run(walk())


class BlockedStudy(Desk):
    def test_a_holdout_that_somebody_saw_stays_shut(self):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client)
                await self.get(client, "jarvis_attach_log", training_run_id=at["training"], cost_basis=BASIS["event"], texts=["This will be validated and will earn money in the future."], entries=[
                    *LOG, {"at": "2016-11-17", "what": "Ran the whole file in a notebook", "rows_through": "2016-10-31", "result_seen": True, "design": None}])
                found = await self.get(client, "jarvis_check_study", training_run_id=at["training"])
                codes = {item["code"]: item for item in found["blockers"]}
                self.assertLessEqual({"earlier_look", "unreported_attempts", "false_capability", "independent_calculation_missing"}, set(codes))
                self.assertEqual((found["ready"], found["stage"]), (False, "blocked"))
                self.assertEqual((codes["unreported_attempts"].get("tool"), codes["independent_calculation_missing"].get("tool"), codes["earlier_look"].get("tool")),
                                 ("jarvis_revise_profile", "jarvis_blind_packet", "jarvis_register_dataset"))
                for item in found["blockers"]:
                    self.assertTrue(item["statement"] and item["fix"] and item["code"] in found["screen"])
                self.assertIn("Repair what stands against opening", found["next_action"])

                before = self.journal("SELECT (SELECT COUNT(*) FROM events), (SELECT COUNT(*) FROM dataset_freezes), (SELECT COUNT(*) FROM dataset_partitions)")[0]
                shut = await self.refused(client, "jarvis_freeze_training", training_run_id=at["training"], readiness_sha256=found["readiness_sha256"], person=PERSON)
                for number, item in enumerate(found["blockers"], 1):
                    self.assertIn(f"({number}) {item['statement']} {item['fix']}", shut)
                after = self.journal("SELECT (SELECT COUNT(*) FROM events), (SELECT COUNT(*) FROM dataset_freezes), (SELECT COUNT(*) FROM dataset_partitions)")[0]
                self.assertEqual(after, (before[0] + 1, 0, before[2]))
                await self.refused(client, "jarvis_run_study", order_id=at["order"], dataset_id="one", partition="holdout")
                last = next(row for row in reversed(at["rows"]) if row["date"] > CUTOFFS["event"])
                self.assertNotIn(last["return_after"], shut + json.dumps(found))
        asyncio.run(walk())

    def test_a_brief_without_a_plan_says_so_and_trains(self):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client, evidence_plan=None)
                self.assertIn("holdout stays shut", self.draft["output"]["notice"])
                self.assertNotIn("evidence_plan_markdown", self.draft)
                found = await self.get(client, "jarvis_check_study", training_run_id=at["training"])
                self.assertEqual(next(item["tool"] for item in found["blockers"] if item["code"] == "no_evidence_plan"), "jarvis_revise_profile")
        asyncio.run(walk())


class BetweenTheDecisions(Desk):
    """The other steps, their refusals, and two servers at once."""

    def test_disagreement_objections_and_a_stale_decision(self):
        async def walk():
            async with self.server() as client:
                at = await self.trained(client)
                run = {"training_run_id": at["training"]}
                packet = await self.packet(client, "jarvis_blind_packet", at["training"])
                answer = reference("event").answer(packet)
                unknown = await self.refused(client, "jarvis_blind_compare", run_id=at["order"], answer=answer)
                self.assertRegex(unknown, "handed out for this study.*Next action: Call jarvis_blind_packet without packet_id for a new packet")
                next(row for row in answer["rows"] if row["included"])["contribution"] = "77"
                wrong = await self.get(client, "jarvis_blind_compare", run_id=at["training"], answer=answer)
                self.assertEqual(wrong["outcome"], "disagreed")
                self.assertIn("jarvis_blind_resolve", wrong["next_action"])
                found = await self.get(client, "jarvis_check_study", **run)
                self.assertEqual(next(item["tool"] for item in found["blockers"] if item["code"] == "independent_calculation_disagrees"), "jarvis_blind_resolve")
                await self.refused(client, "jarvis_blind_resolve", run_id=at["training"], decision="accept_primary", reviewer="", note="x")
                solved = await self.get(client, "jarvis_blind_resolve", run_id=at["training"], decision="accept_primary", reviewer=PERSON, note="One value was typed wrong.")
                self.assertEqual((solved["blind_check"]["state"], solved["next_action"]), ("accept_primary", "Call jarvis_check_study."))
                self.assertEqual(sorted((await self.until_ready(client, at))[1]), ["jarvis_attach_log", "jarvis_blind_packet"])

                review = await self.packet(client, "jarvis_review_packet", at["training"])
                self.assertEqual(review["log"], LOG)
                objected = await self.get(client, "jarvis_submit_objections", **run, answer={"packet_id": review["packet_id"], "prepared_by": "Fresh reviewer", "objections": [
                    {"id": "one", "claim": "The reason is missing.", "check": None}, {"id": "two", "claim": "One share carries it.", "check": {"kind": "drop_instrument"}}]})
                self.assertEqual([item["outcome"] for item in objected["objections"]], ["not_testable", "rejected"])
                self.assertIn("jarvis_resolve_objection", objected["next_action"])
                found = await self.get(client, "jarvis_check_study", **run)
                self.assertEqual([(item["code"], item["tool"]) for item in found["blockers"]], [("objection_open", "jarvis_resolve_objection")])
                self.assertEqual(found["next_tool"], "jarvis_resolve_objection")
                self.assertRegex(await self.refused(client, "jarvis_resolve_objection", **run, objection_id="two", decision="accept_study", reviewer=PERSON, note="x"), "no objection with that id.*Next action: Call jarvis_check_study. It lists")
                await self.get(client, "jarvis_resolve_objection", **run, objection_id="one", decision="accept_study", reviewer=PERSON, note="The brief says it.")
                again = await self.get(client, "jarvis_check_study", **run)
                self.assertTrue(again["ready"], again["blockers"])

                stale = await self.refused(client, "jarvis_freeze_training", **run, readiness_sha256=found["readiness_sha256"], person=PERSON)
                self.assertRegex(stale, "Something changed.*Next action: Call jarvis_check_study again, show the person")
                nobody = await self.refused(client, "jarvis_freeze_training", **run, readiness_sha256=again["readiness_sha256"])
                self.assertRegex(nobody, "nobody has decided.*Next action: Call jarvis_check_study again")
        asyncio.run(walk())

    def test_two_servers_open_it_at_once(self):
        async def walk():
            async with self.server() as first, self.server(JARVIS_CLIENT="chatgpt") as second:
                at = await self.trained(first)
                found, _ = await self.until_ready(second, at)
                given = {"training_run_id": at["training"], "readiness_sha256": found["readiness_sha256"], "person": PERSON}
                one, two = await asyncio.gather(self.get(first, "jarvis_freeze_training", **given), self.get(second, "jarvis_freeze_training", **given))
                self.assertEqual(one["opening"], two["opening"])
                self.assertEqual(self.journal("SELECT COUNT(*) FROM events WHERE kind='holdout_opening'"), [(1,)])
                self.assertRegex(await self.refused(second, "jarvis_attach_log", training_run_id=at["training"], nothing_to_add=True, person=PERSON),
                                 "nothing can be added.*Next action: Call jarvis_record_conclusion")
        asyncio.run(walk())

    def test_a_wrong_request_changes_nothing(self):
        async def walk():
            async with self.server() as client:
                empty = await self.refused(client, "jarvis_check_study", training_run_id="f" * 32)
                self.assertRegex(empty, "Unknown run ID.*Next action")
                self.assertFalse((self.state / "journal.sqlite3").exists(), "a question created a journal")
                bad = [{"at": "2016-01-01", "what": "Looked", "rows_through": None, "result_seen": "no", "design": None}]
                rows = study_of("event")[1]
                meta = {"dataset_id": "x", "source": "s", "version": "1", "asset_class": "equities", "date_column": "date", "by": PERSON, "request": "r"}
                for wrong, words in (({"path": "../outside.csv", "meta": meta}, r"without .\.\."), ({"path": self.file("x", rows), "meta": {**meta, "asset_class": "houses", "note": "x"}}, r"\(1\).*\(2\)"),
                                     ({"path": "x.csv", "meta": {}}, "dataset_id is missing"), ({"path": "missing.csv", "meta": meta}, "Next action: Correct every point, then call jarvis_register_dataset again")):
                    with self.subTest(wrong["path"], meta=len(wrong["meta"])):
                        text = await self.refused(client, "jarvis_register_dataset", **wrong)
                        self.assertRegex(text, words)
                        self.assertRegex(text, "Nothing was registered.*Next action")
                        self.assertNotIn(rows[0]["return_after"], text)
                self.assertFalse((self.root / "datasets.json").exists())

                at = await self.trained(client)
                run, before = {"training_run_id": at["training"]}, self.journal("SELECT COUNT(*) FROM events")
                for tool, wrong, words in (
                        ("jarvis_attach_log", {}, "Nothing was given"), ("jarvis_attach_log", {"entries": bad}, "Next action: Correct that and call jarvis_attach_log again"),
                        ("jarvis_attach_log", {"nothing_to_add": True}, "name of the person"), ("jarvis_attach_log", {"nothing_to_add": "yes", "person": PERSON}, "nothing_to_add"),
                        ("jarvis_attach_log", {"nothing_to_add": True, "person": "  "}, "name of the person"),
                        ("jarvis_check_study", {"training_run_id": at["order"]}, "successful training study.*Next action"), ("jarvis_check_study", {"training_run_id": "f" * 32}, "(?i)run"),
                        ("jarvis_check_study", {"training_run_id": at["order"], "confirmation_dataset_id": "one"}, "successful training study"),
                        ("jarvis_review_packet", {"first_row": 5}, "Give its packet_id"), ("jarvis_review_packet", {"packet_id": "f" * 32}, "handed out for this study"), ("jarvis_review_packet", {"first_row": 0}, "first_row"),
                        ("jarvis_submit_objections", {"answer": {}}, "Next action"), ("jarvis_submit_objections", {"answer": {"packet_id": ["x"], "prepared_by": "x", "objections": []}}, "Next action"),
                        ("jarvis_resolve_objection", {"objection_id": "x", "decision": "accept_study", "reviewer": PERSON, "note": "x"}, "no objection"),
                        ("jarvis_freeze_training", {"readiness_sha256": "short", "person": PERSON}, "readiness_sha256")):
                    with self.subTest(tool, **{name: str(value)[:40] for name, value in wrong.items()}):
                        self.assertRegex(await self.refused(client, tool, **{**run, **wrong}), words)
                self.assertRegex(await self.refused(client, "jarvis_blind_compare", run_id=at["training"], answer={"packet_id": "x"}), "takes exactly.*Next action")
                self.assertEqual(self.journal("SELECT COUNT(*) FROM events"), before)

                handed = await self.get(client, "jarvis_review_packet", **run)
                rows, events = handed["rows_in_this_part"]["of"], self.journal("SELECT COUNT(*) FROM events")
                self.assertRegex(await self.refused(client, "jarvis_review_packet", **run, packet_id=handed["packet_id"], first_row=rows + 1), f"has {rows} rows.*Give first_row from 1 to {rows}")
                last = await self.get(client, "jarvis_review_packet", **run, packet_id=handed["packet_id"], first_row=rows)
                self.assertEqual((len(last["rows"]), last["rows_in_this_part"], "specification" in last), (1, {"first": rows, "last": rows, "of": rows}, False))
                self.assertEqual(self.journal("SELECT COUNT(*) FROM events"), events, "the rest of a packet is no new packet")
                for part in (handed, last):
                    self.assertLess(len(json.dumps(part["rows"], separators=(",", ":"))), 32_000)
        asyncio.run(walk())


class Searches(Desk):
    def test_a_search_on_a_registered_dataset(self):
        """The full client starts it. A client for research only can go on with the job, and can start none on a dataset."""
        async def walk():
            async with self.server() as full, self.server(JARVIS_TOOLSET="research") as research:
                rows, through = with_holdout(panel())
                await self.registered(full, "weekly", [{**row, "instrument": row["name"], "entry_date": row["opened"], "exit_date": row["closed"]} for row in rows], "closed")
                study = {"dataset_id": "weekly", "method": PORTFOLIO}
                begin = {"objective": "Find a score.", "max_attempts": 2, "study": study}
                early = await self.get(full, "jarvis_start_research", operation_id="s-0", **begin)
                self.assertRegex(early["error"]["message"], "(?i)split")
                await self.get(full, "jarvis_split_dataset", dataset_id="weekly", training_through=through, date_column="closed")
                self.assertEqual((await self.get(research, "jarvis_start_research", operation_id="r-1", **begin))["error"]["code"], "engine_unavailable")
                self.assertEqual((await self.get(full, "jarvis_start_research", operation_id="s-1", **{**begin, "study": {}}))["error"]["code"], "invalid_request")
                self.assertEqual((await self.get(full, "jarvis_research_status"))["jobs"], [])

                started = await self.get(full, "jarvis_start_research", operation_id="s-2", **begin)
                job = started["job"]
                self.assertEqual(sorted(name.strip("$") for name in job["plan"]["columns"]), ["close", "volume"])
                tried = await self.get(full, "jarvis_propose_experiment", operation_id="s-3", job_id=job["job_id"], hypothesis="A high close is followed by a gain.", formula="Rank($close)")
                self.assertIsNone(tried["error"])
                other = await self.get(research, "jarvis_propose_experiment", operation_id="r-2", job_id=job["job_id"], hypothesis="So is a high volume.", formula="Rank($volume)")
                self.assertEqual(other["job"]["attempts"]["used"], 2)
                self.assertNotIn("77777", json.dumps([started, tried, other]))
        asyncio.run(walk())


class Offered(Desk):
    def test_who_is_offered_the_way_to_a_holdout(self):
        async def walk():
            async with self.server() as full, self.server(JARVIS_TOOLSET="research") as research:
                tools = {tool.name: tool for tool in (await full.list_tools()).tools}
                fewer = {tool.name: tool for tool in (await research.list_tools()).tools}
                self.assertLessEqual(NEW, set(tools))
                self.assertEqual(set(fewer), {"jarvis_start_research", "jarvis_propose_experiment", "jarvis_research_status", "jarvis_remember", "jarvis_list_preferences"})
                for name in NEW | {"jarvis_freeze_training"}:
                    self.assertEqual(tools[name].annotations.read_only_hint, name == "jarvis_check_study", name)
                    self.assertTrue((await research.call_tool(name, {"training_run_id": "f" * 32, "run_id": "f" * 32})).is_error)
                    self.assertLess(len(tools[name].description), 1500, "a client cuts a longer one")
                self.assertIn("study", tools["jarvis_start_research"].input_schema["properties"])
                self.assertNotIn("study", fewer["jarvis_start_research"].input_schema["properties"])
                self.assertIn("job.plan.columns", tools["jarvis_propose_experiment"].description)
                hers = json.dumps([tool.model_dump(mode="json") for tool in fewer.values()]) + research.instructions
                for word in ("holdout_", "job.plan", "readiness", "evidence_plan", "dataset", *NEW):
                    self.assertNotIn(word, hers)
                request = json.dumps(tools["jarvis_frame_brief"].input_schema)
                for word in ("evidence_plan", "ColumnBenchmark", "attempts_elsewhere", "expected_observations"):
                    self.assertIn(word, request)
                self.assertIn("confirmation", tools["jarvis_run_study"].input_schema["properties"]["partition"]["enum"])
        asyncio.run(walk())


if __name__ == "__main__":
    unittest.main()

"""Under a policy no tool, resource or review page answers without a current permission.

The fund, its keys and its data come from behavior_tests/policy_support.py. The rules shared with the command line are
tested in behavior_tests/test_gate.py.
"""
import asyncio
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "behavior_tests"))  # After tests, where a module of the same name exists.
from policy_support import ANA, BEN, LEA, OPEN_DATA, FundCase, authority, engine, gate, known, stamp  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from review_http import LocalHTTPServer  # noqa: E402
import server  # noqa: E402
from evidence_support import reference  # noqa: E402
from spec_support import approve_earlier, specified  # noqa: E402

ORDER = {"order_id": "0" * 32, "dataset_id": "fomc"}
RUN = "0" * 32
SHA = "0" * 64
PROHIBITED = {"jarvis_review_recipe", "jarvis_start_research", "jarvis_propose_experiment", "jarvis_research_status", "jarvis_list_preferences",
              "jarvis_pause_research", "jarvis_resume_research", "jarvis_stop_research", "jarvis_research_report", "jarvis_compare_experiments",
              "jarvis_graph_search", "jarvis_graph_expand", "jarvis_graph_explain", "jarvis_graph_connect", "jarvis_research_gaps", "jarvis_list_memory", "jarvis_graph_view",
              "jarvis_suggest_memory", "jarvis_link_records", "jarvis_decide_memory", "jarvis_correct_memory", "jarvis_forget_memory", "jarvis_memory_settings"}
ITEM = {"operation_id": "o", "item_id": "memory:" + RUN, "version": "v"}
# Arguments that reach each tool. A policy that denies must stop every one before it looks at them.
ARGUMENTS = {
    "jarvis_graph_expand": {"ids": ["study:" + RUN]}, "jarvis_graph_explain": {"id": "study:" + RUN}, "jarvis_graph_connect": {"start": "study:" + RUN, "end": "market:fx"},
    "jarvis_suggest_memory": {"operation_id": "o", "kind": "question", "key": "k", "value": "v"},
    "jarvis_link_records": {"operation_id": "o", "start": "study:" + RUN, "end": "market:fx", "relation": "related_to", "said_by": "person"},
    "jarvis_decide_memory": {**ITEM, "decision": "confirm"}, "jarvis_correct_memory": {**ITEM, "value": "v"}, "jarvis_forget_memory": ITEM,
    "jarvis_start_research": {"operation_id": "o", "objective": "x", "max_attempts": 1},
    "jarvis_propose_experiment": {"operation_id": "o", "job_id": RUN, "hypothesis": "h", "formula": "$close"},
    **{f"jarvis_{action}_research": {"operation_id": "o", "job_id": RUN} for action in ("pause", "resume", "stop")}, "jarvis_research_report": {"job_id": RUN},
    "jarvis_submit_review": {"draft_id": RUN}, "jarvis_review_recipe": {"run_id": RUN}, "jarvis_review_status": {"draft_id": RUN},
    "jarvis_approve_brief": {"draft_id": RUN, "brief_sha256": SHA},
    "jarvis_request_changes": {"draft_id": RUN, "brief_sha256": SHA, "feedback": "f"},
    "jarvis_create_topic": {"topic_id": "t", "name": "n", "scope": "s", "market": ["equities"]},
    "jarvis_get_profile": {"profile_id": "p"}, "jarvis_create_profile": {"topic": "index-options", "request": {"question": "q"}, "operation_id": "o"},
    "jarvis_revise_profile": {"profile_id": "p", "changes": {}, "expected_revision": 1, "operation_id": "o"},
    "jarvis_get_skill": {"name": "study"}, "jarvis_search_studies": {"query": "q"},
    "jarvis_record_conclusion": {"operation_id": "o", "run_id": RUN, "evidence_sha256": SHA, "conclusion": "inconclusive",
                                 "rationale": "r", "revisit": "r"},
    "jarvis_daily": {"operation_id": "o"}, "jarvis_remember": {"operation_id": "o", "kind": "preference", "key": "k", "value": "v"},
    "jarvis_investigate": {"position": 1}, "jarvis_review_research": {"operation_id": "o"},
    "jarvis_restore_reflection": {"operation_id": "o", "revision": 1},
    "jarvis_review_lesson": {"operation_id": "o", "lesson_id": "l", "decision": "approve", "reviewer": "r", "note": "n"},
    "jarvis_lesson_trial": {"lesson_id": "l", "arm": "control"},
    "jarvis_record_lesson_attempt": {"operation_id": "o", "lesson_id": "l", "harness": "h", "arm": "control", "case_id": "c",
                                     "answer": {"steps": []}},
    "jarvis_discover": {"packet": json.loads((ROOT / "examples/packet.json").read_text(encoding="utf-8"))},
    "jarvis_frame_brief": {"request": {"question": "q"}, "topic": "index-options"},
    "jarvis_create_work_order": {"approval_id": RUN}, "jarvis_split_dataset": {"dataset_id": "fomc", "training_through": "2025-01-31"},
    "jarvis_freeze_training": {"training_run_id": RUN}, "jarvis_run_study": ORDER, "jarvis_get_run": {"run_id": RUN},
    "jarvis_check_study": {"training_run_id": RUN}, "jarvis_attach_log": {"training_run_id": RUN}, "jarvis_review_packet": {"training_run_id": RUN},
    "jarvis_blind_packet": {"run_id": RUN}, "jarvis_blind_compare": {"run_id": RUN, "answer": {}},
    "jarvis_blind_resolve": {"run_id": RUN, "decision": "accept_primary", "reviewer": "r", "note": "n"},
    "jarvis_submit_objections": {"training_run_id": RUN, "answer": {}},
    "jarvis_resolve_objection": {"training_run_id": RUN, "objection_id": "o", "decision": "accept_study", "reviewer": "r", "note": "n"},
    "jarvis_register_dataset": {"path": "p.csv", "meta": {}},
}


def tool(_name, **arguments):
    """Call a tool the way the MCP server does. Returns its structured answer."""
    result = asyncio.run(server.mcp.call_tool(_name, arguments))
    if getattr(result, "is_error", False):
        raise ToolError(result.content[0].text)
    content = getattr(result, "structured_content", None)
    return content if content is not None else json.loads(result.content[0].text)


class ToolTests(FundCase, unittest.TestCase):  # Named here, because the release gate reads this folder alone.
    def refused(self, code, _tool, **arguments):
        with self.assertRaises(ToolError) as caught:
            tool(_tool, **arguments)
        self.assertIn(f"Reason code: {code}.", str(caught.exception))
        self.clean(str(caught.exception))
        return str(caught.exception)

    def signed_tool(self, name, **arguments):
        for _ in range(3):
            try:
                return tool(name, **arguments)
            except ToolError as exc:
                self.decide(self.wanted(str(exc)))
        self.fail("still refused")

    def ordered(self):
        request = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
        request["validation_criteria"] = {"min_sample_size": 1, "mean_excess_above": "0.1"}
        draft = tool("jarvis_frame_brief", request=specified(request, "2025-01-31"), topic="index-options", operation_id="o")
        approved = tool("jarvis_approve_brief", draft_id=draft["run_id"], brief_sha256=draft["output"]["brief_sha256"], reviewer="Typed")
        self.assertEqual(approved["approval_identity"], "host_supplied")
        approve_earlier(self.state, {"run_id": approved["approval_id"]})
        return tool("jarvis_create_work_order", approval_id=approved["approval_id"])["run_id"]

    def test_every_tool_and_resource_is_registered_and_denied_without_a_grant(self):
        tools = {item.name for item in asyncio.run(server.mcp.list_tools())}
        self.assertEqual({"mcp:" + name for name in tools}, {name for name in authority.REGISTRY if name.startswith("mcp:")})
        self.revoke()
        with patch.object(engine, "run", side_effect=AssertionError("work started")):
            for name in sorted(tools):
                with self.subTest(name):
                    code = "action_prohibited" if name in PROHIBITED else "grant_missing"
                    self.refused(code, name, **ARGUMENTS.get(name, {}))
        self.assertEqual([path.name for path in self.state.iterdir()], [gate.HISTORY])
        with self.assertRaises(Exception) as caught:
            asyncio.run(server.mcp.read_resource(server.views.VIEW_RESOURCE_URI))
        self.assertNotIn("<html", str(caught.exception))
        with self.as_user(BEN):
            self.assertIn("index-options", tool("jarvis_list_topics"))
            self.assertIn("html", str(asyncio.run(server.mcp.read_resource(server.views.VIEW_RESOURCE_URI))))

    def test_a_tool_added_without_a_registry_entry_is_denied(self):
        extra = server.MCPServer("extra")

        @extra.tool()
        def jarvis_new_feature() -> str:
            return "answer"

        with self.assertRaises(ToolError) as caught:
            asyncio.run(extra.call_tool("jarvis_new_feature", {}))
        self.assertIn("action_unregistered", str(caught.exception))
        with self.without_policy():
            self.assertIn("answer", str(asyncio.run(extra.call_tool("jarvis_new_feature", {}))))

    def test_from_idea_to_holdout(self):
        del self.entries["fomc"]["evidence"]  # A synthetic result cannot be validated.
        self.registry.write_text(json.dumps(self.entries), encoding="utf-8")
        order = self.ordered()
        tool("jarvis_split_dataset", dataset_id="fomc", training_through="2025-01-31")
        study = {"order_id": order, "dataset_id": "fomc"}
        self.refused("authorisation_required", "jarvis_run_study", **study)
        training = self.signed_tool("jarvis_run_study", **study)
        self.refused("already_used", "jarvis_run_study", **study)
        tool("jarvis_attach_log", training_run_id=training["run_id"], nothing_to_add=True, person="Typed")
        tool("jarvis_blind_compare", run_id=training["run_id"], answer=reference("event").answer(tool("jarvis_blind_packet", run_id=training["run_id"])))
        checked = tool("jarvis_check_study", training_run_id=training["run_id"])
        self.assertEqual((checked["ready"], checked["blockers"]), (True, []))
        self.signed_tool("jarvis_freeze_training", training_run_id=training["run_id"], readiness_sha256=checked["readiness_sha256"], person="Typed")
        holdout = self.signed_tool("jarvis_run_study", **study, partition="holdout")
        self.assertEqual(holdout["output"]["exposure"]["holdout_freshness"], "fresh")
        shown = tool("jarvis_get_run", run_id=holdout["run_id"])
        self.assertEqual(len(tool("jarvis_recall")["findings"]), 2)
        evidence = {item["run_id"]: item["evidence_sha256"] for item in self.findings()}[holdout["run_id"]]
        concluded = tool("jarvis_record_conclusion", operation_id="c", run_id=holdout["run_id"], conclusion="validated",
                         evidence_sha256=evidence, rationale="Met.", revisit="New data.")
        self.assertEqual(concluded["conclusion"], "validated")
        self.assertEqual(shown["run_id"], holdout["run_id"])
        self.assertIn(holdout["run_id"], json.dumps(tool("jarvis_list_runs")))
        self.assertTrue(tool("jarvis_view_evidence", run_ids=[holdout["run_id"]]))
        self.assertTrue(tool("jarvis_daily", operation_id="d"))
        # A person without the data gets none of it from any reader.
        self.grant(BEN)["resources"].remove(OPEN_DATA)
        self.install()
        with self.as_user(BEN):
            self.assertEqual(tool("jarvis_recall")["findings"], [])
            runs = json.dumps(tool("jarvis_list_runs"))
            for run in (training["run_id"], holdout["run_id"]):
                self.assertNotIn(run, runs)
                self.assertEqual(self.refused("data_unavailable", "jarvis_get_run", run_id=run),
                                 self.refused("data_unavailable", "jarvis_get_run", run_id=RUN))
            self.refused("data_unavailable", "jarvis_run_study", **study)

    def test_a_review_says_the_same_with_and_without_a_hidden_study(self):
        self.allow_sealed()
        order = self.ordered()
        with closing(sqlite3.connect(self.state / "journal.sqlite3")) as db:
            draft = db.execute("SELECT a.parent FROM runs o JOIN runs a ON a.id=o.parent WHERE o.id=?", (order,)).fetchone()[0]
        with self.as_user(BEN):
            before = tool("jarvis_review_status", draft_id=draft)
        self.split("hidden")
        self.signed(*self.study(order, "hidden"))
        with self.as_user(BEN):
            self.assertEqual(tool("jarvis_review_status", draft_id=draft), before)

    def test_arguments_cannot_name_a_person_or_bring_rows(self):
        for name, value in (("principal", LEA), ("reviewer", LEA), ("destination", "file:reports")):
            with self.assertRaises(ToolError) as caught:
                tool("jarvis_run_study", **ORDER, **{name: value})
            self.assertIn("Denied", str(caught.exception))
        self.refused("data_unavailable", "jarvis_run_study", **ORDER, rows=known("AAA"))

    def test_a_read_in_progress_stops_when_the_grant_is_revoked(self):
        listing = server.profiles.list_topics

        def revoked(*arguments):
            self.revoke()
            return listing(*arguments)

        with patch.object(server.profiles, "list_topics", revoked):
            self.refused("grant_missing", "jarvis_list_topics")
        with self.as_user(BEN):
            tool("jarvis_list_topics")

    def test_over_stdio(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def ask(env):
            parameters = StdioServerParameters(command=sys.executable, args=["-B", str(ROOT / "server.py")], env=env, cwd=str(ROOT))
            async with stdio_client(parameters) as (reader, writer), ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.call_tool("jarvis_list_datasets", {})
                return result.is_error, result.content[0].text

        self.assertIn("fomc", asyncio.run(ask(self.local))[1])
        self.assertIn("fomc", asyncio.run(ask(self.host))[1])
        failed, text = asyncio.run(ask(self.local))
        self.assertTrue(failed)
        self.assertIn("policy_required", text)
        for name in ("JARVIS_PRINCIPAL", authority.SIGNERS_ENV):
            failed, text = asyncio.run(ask({key: value for key, value in self.host.items() if key != name}))
            self.assertTrue(failed)
            self.assertNotIn("fomc", text)
            self.assertIn("Denied", text)

    def test_a_lesson_that_someone_decided_on_is_labelled(self):
        found = [{"lesson_id": "a", "status": "proposed"}, {"lesson_id": "b", "status": "approved"}]
        with self.without_policy(), patch.object(server.lessons, "list_lessons", return_value=found):
            self.assertEqual(tool("jarvis_list_lessons")["lessons"], [found[0], {**found[1], "approval_identity": authority.LOCAL}])

    def test_without_a_policy_an_approval_is_labelled_as_a_typed_name(self):
        with self.without_policy():
            draft = tool("jarvis_frame_brief", topic="index-options",
                         request=json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8")))
            result = tool("jarvis_approve_brief", draft_id=draft["run_id"], brief_sha256=draft["output"]["brief_sha256"], reviewer="Ana")
            self.assertEqual(result["approval_identity"], authority.LOCAL)
            self.assertEqual(tool("jarvis_review_status", draft_id=draft["run_id"])["approval_identity"], authority.LOCAL)
            for name, arguments in (("jarvis_create_work_order", {"approval_id": result["approval_id"]}), ("jarvis_daily", {"operation_id": "d"}),
                                    ("jarvis_investigate", {"position": 1})):
                self.assertEqual(tool(name, **arguments)["approval_identity"], authority.LOCAL, name)


class CoverageTests(FundCase, unittest.TestCase):
    """Every tool that filters says so in the same words, whether or not something was left out."""

    def answers(self, idea, run):
        request = json.loads((ROOT / "examples/index-request.json").read_text(encoding="utf-8"))
        ideas = [{**request, "question": f"What does {idea} {n} show?", "hypothesis": f"The {idea} {n} idea."} for n in ("one", "two")]
        calls = {
            "list_runs": {}, "list_datasets": {}, "list_lessons": {}, "recall": {}, "search_studies": {"query": "Which idea predicts a change?"},
            "list_profiles": {}, "assess_family": {"run_id": run},
            "view_evidence": {"run_ids": [run]}, "daily": {"operation_id": idea}, "investigate": {"position": 1},
            "create_profile": {"topic": "index-options", "request": ideas[0], "operation_id": idea + "-one"},
            "frame_brief": {"topic": "index-options", "request": ideas[1], "operation_id": idea + "-two"},
            "monitoring": {}}
        self.assertEqual({"mcp:jarvis_" + name for name in calls}, {name for name in gate.FILTERED if name.startswith("mcp:")})
        return {name: asyncio.run(server.mcp.call_tool("jarvis_" + name, arguments)) for name, arguments in calls.items()}

    def test_every_filtering_tool_says_so_whether_or_not_something_is_hidden(self):
        run = self.trained()[1]["run_id"]
        with self.as_user(BEN):
            before = self.answers("early", run)
        self.allow_sealed()
        hidden = self.trained("sealed", "hidden")[1]["run_id"]
        with self.as_user(BEN):
            after = self.answers("late", run)
        for name in before:
            with self.subTest(name):
                first, second = (found[name].content[0].text for found in (before, after))
                self.assertEqual(self.note(first), self.note(second))
                self.assertEqual(len(self.note(second)), 1, second[-300:])
                self.assertIn(gate.COVERAGE, second)
                self.assertNotIn(hidden, second)
                for found in (before, after):
                    self.assertEqual((found[name].structured_content or json.loads(found[name].content[0].text))["coverage_note"], gate.COVERAGE)
        with self.without_policy():
            for name, found in self.answers("local", run).items():
                self.assertNotIn(gate.COVERAGE, found.model_dump_json(), name)
                self.assertNotIn("coverage_note", found.structured_content or {}, name)

    def test_an_error_says_so_too(self):
        """Asking for a view of a hidden result fails like asking for one that nobody ever had."""
        self.allow_sealed()
        run = self.trained("sealed", "hidden")[1]["run_id"]
        with self.as_user(BEN):
            errors = []
            for name in (run, "f" * 32):
                with self.assertRaises(ToolError) as caught:
                    tool("jarvis_view_evidence", run_ids=[name], view="event_study")
                errors.append(str(caught.exception).replace(name, "RUN"))
        self.assertEqual(errors[0], errors[1])
        self.assertTrue(errors[0].endswith(gate.COVERAGE), errors[0])


class ConfigurationTests(FundCase, unittest.TestCase):
    KEY = "sk-planted-key"

    def show(self):
        out = io.StringIO()
        env = {"JARVIS_API_KEY": self.KEY, "JARVIS_MODEL": "model-2026-01-01", "JARVIS_API_BASE_URL": "https://model.example/v1"}
        with patch.dict(os.environ, env), patch.object(sys, "argv", ["server.py", "configuration"]), redirect_stdout(out), redirect_stderr(out), \
                patch("urllib.request.urlopen", side_effect=AssertionError("sent")), patch("urllib.request.build_opener", side_effect=AssertionError("sent")):
            try:
                server.main()
            except SystemExit:
                pass
        self.assertNotIn(self.KEY, out.getvalue())
        return out.getvalue()

    def test_reading_the_configuration_is_not_calling_the_provider(self):
        self.assertIn("model-2026-01-01", self.show())
        self.revoke("server:configuration")
        text = self.show()
        self.assertIn("Reason code: grant_missing.", text)
        self.assertNotIn("model-2026-01-01", text)


class ReviewPageTests(FundCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.draft_id = self.draft()["run_id"]
        self.path = "/review/" + self.draft_id
        self.web = LocalHTTPServer(("127.0.0.1", 0), server.local_review_handler("Typed Name"))
        thread = Thread(target=self.web.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        tool("jarvis_submit_review", draft_id=self.draft_id)

    def request(self, path=None, form=None):
        connection = HTTPConnection("127.0.0.1", self.web.server_port, timeout=60)
        self.addCleanup(connection.close)
        headers = {"Origin": f"http://127.0.0.1:{self.web.server_port}", "Content-Type": "application/x-www-form-urlencoded"}
        connection.request("POST" if form else "GET", path or self.path, urlencode(form) if form else None, headers if form else {})
        response = connection.getresponse()
        return response.status, response.read().decode()

    def test_each_request_asks_again(self):
        status, page = self.request()
        self.assertEqual(status, 200, page)
        self.assertIn(f"Reviewer {ANA} (name supplied by the host)", page)
        self.assertEqual(self.request(self.path + "/brief.json")[0], 200)
        token = re.search(r'name="csrf" value="([a-f0-9]{64})"', page)[1]
        self.revoke("server:approve")
        status, page = self.request(form={"action": "approve", "csrf": token})
        self.assertEqual(status, 403)
        self.assertIn("grant_missing", page)
        self.assertEqual(self.request()[0], 200)
        with self.as_user(BEN):
            self.assertEqual(self.request(form={"action": "approve", "csrf": token})[0], 303)
        self.assertIn("Approval recorded", self.request()[1])
        self.revoke("server:review")
        for path in (self.path, self.path + "/brief.json", "/recipe-review/" + self.draft_id):
            status, page = self.request(path)
            self.assertEqual(status, 403)
            self.assertNotIn("hypothesis", page.casefold())

    def test_a_page_is_held_back_when_its_answer_is_refused(self):
        self.revoke("boundary:return_result")
        status, page = self.request()
        self.assertEqual(status, 403)
        self.assertNotIn("first idea", page)

    def test_a_page_server_without_the_policy_shows_nothing_of_a_governed_folder(self):
        with patch.dict(os.environ, self.local, clear=True):  # The draft was made under the policy, which left its mark.
            for form in (None, {"action": "approve", "csrf": "0" * 64}):
                status, page = self.request(form=form)
                self.assertEqual(status, 403)
                self.assertIn("policy_required", page)
                self.assertNotIn("first idea", page)

    def test_without_a_policy_the_page_says_the_name_is_typed(self):
        with self.without_policy():
            draft = self.draft("local")
            tool("jarvis_submit_review", draft_id=draft["run_id"])
            status, page = self.request("/review/" + draft["run_id"])
        self.assertEqual(status, 200, page)
        self.assertIn("(typed name, unauthenticated_local)", page)


class ServerCommandTests(FundCase, unittest.TestCase):
    def server(self, *arguments, env=None):
        return subprocess.run([sys.executable, "-B", "server.py", *map(str, arguments)], cwd=ROOT, env=env or self.host,
                              capture_output=True, text=True, timeout=120)

    def test_the_review_and_approve_commands(self):
        draft = self.draft()
        shown = self.server("review", draft["run_id"])
        self.assertEqual(json.loads(shown.stdout)["draft_id"], draft["run_id"], shown.stderr)
        target = self.reports / "brief.json"
        refused = self.server("review", draft["run_id"], "-o", target)
        self.assertEqual(refused.returncode, 1)
        self.assertFalse(target.exists())
        self.decide(self.wanted(refused.stderr))
        self.assertEqual(self.server("review", draft["run_id"], "-o", target).returncode, 0)
        self.assertTrue(target.is_file())
        approve = "approve", draft["run_id"], "--hash", draft["output"]["brief_sha256"], "--reviewer", "Typed"
        nobody = {name: value for name, value in self.host.items() if name != "JARVIS_PRINCIPAL"}
        for command in (approve, ("review", draft["run_id"]), ("review-ui", "--port", "0")):
            result = self.server(*command, env=nobody)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")
            self.assertIn("context_missing", result.stderr)
        self.assertEqual(json.loads(self.server(*approve).stdout)["status"], "approved")
        result = self.server("prepare-recipe", "--profile", "p", "--revision", 1, "--recipe", "r", "--dataset-id", "fomc", "--check", "[]")
        self.assertEqual(result.returncode, 1)
        self.assertIn("action_prohibited", result.stderr)


if __name__ == "__main__":
    unittest.main()

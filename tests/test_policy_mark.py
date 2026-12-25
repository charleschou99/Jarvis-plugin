"""A state folder that a policy governs stays closed to a program that was started without the policy.

The fund, its keys and its data come from behavior_tests/policy_support.py.
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from unittest.mock import patch
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "behavior_tests"))  # After tests, where a module of the same name exists.
from policy_support import ANA, FundCase, authority, gate, stamp  # noqa: E402
from tests.test_gate_mcp import ARGUMENTS, tool  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from graph import service as knowledge  # noqa: E402
from kit import engine, standing  # noqa: E402
from lab import service as jobs  # noqa: E402
import server  # noqa: E402

GRAPH = {"jarvis_graph_search", "jarvis_graph_expand", "jarvis_graph_explain", "jarvis_graph_connect", "jarvis_research_gaps", "jarvis_list_memory", "jarvis_graph_view",
         "jarvis_suggest_memory", "jarvis_link_records", "jarvis_decide_memory", "jarvis_correct_memory", "jarvis_forget_memory", "jarvis_memory_settings"}
ENVELOPED = GRAPH | {name.removeprefix("mcp:") for name in server.ENVELOPED}


def local(case):
    """The environment of a program that knows nothing of the policy. The mark stays."""
    return patch.dict(os.environ, case.local, clear=True)


def contents(folder):
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


class MarkCase(FundCase):
    def setUp(self):
        super().setUp()
        self.mark = self.state / gate.MARK

    def govern(self):
        tool("jarvis_list_topics")
        self.assertTrue(self.mark.is_file())
        return json.loads(self.mark.read_text(encoding="utf-8"))

    def program(self, *arguments, env=None, given=None):
        return subprocess.run([sys.executable, "-B", *map(str, arguments)], cwd=ROOT, env=env or self.local, capture_output=True, text=True, encoding="utf-8", timeout=120, input=given)


class LeavingTests(MarkCase, unittest.TestCase):
    def test_a_valid_policy_leaves_it_and_it_holds_nothing_of_the_policy(self):
        self.assertFalse(self.mark.exists())
        found = self.govern()
        self.assertEqual(set(found), {"note", "since", "policy_sha256"})
        self.assertEqual(found["policy_sha256"], authority.describe()["policy_sha256"])
        for word in (ANA, "macro", "fomc", "g-ana"):
            self.assertNotIn(word, self.mark.read_text(encoding="utf-8"))
        before = self.mark.stat().st_mtime_ns
        tool("jarvis_list_topics")
        self.assertEqual(self.mark.stat().st_mtime_ns, before)  # Written once, not with every call.
        self.assertEqual([path.name for path in self.state.glob(gate.MARK + "*")], [gate.MARK])

    def test_a_new_policy_changes_the_digest_and_keeps_the_time(self):
        first = self.govern()
        self.revoke("mcp:jarvis_daily")
        second = self.govern()
        self.assertEqual(second["since"], first["since"])
        self.assertNotEqual(second["policy_sha256"], first["policy_sha256"])

    def test_nothing_but_an_allowed_call_leaves_it(self):
        with local(self):
            tool("jarvis_list_topics")
            tool("jarvis_create_topic", topic_id="rates", name="Rates", scope="Rates", market=["rates"])
        self.revoke("mcp:jarvis_list_topics")
        broken = ({authority.POLICY_ENV: ""}, {authority.SIGNERS_ENV: ""}, {authority.POLICY_ENV: str(self.root / "none.json")}, {"JARVIS_PRINCIPAL": "nobody@fund.example"}, {})
        for change in broken:
            with self.subTest(change), patch.dict(os.environ, change), self.assertRaises(ToolError):
                tool("jarvis_list_topics")
        self.assertFalse(self.mark.exists())

    def test_a_policy_for_another_folder_does_not_close_this_one(self):
        other = self.root / "other"
        with self.without_policy():
            gate.setup(other)
        with patch.dict(os.environ, {"JARVIS_STATE_DIR": str(other)}), self.assertRaises(ToolError):
            tool("jarvis_list_topics")
        self.assertFalse((other / gate.MARK).exists())

    def test_an_expired_policy_keeps_it(self):
        self.govern()
        self.policy["expires"] = stamp(-1)
        self.install()
        with self.assertRaises(ToolError):
            tool("jarvis_list_topics")
        self.assertTrue(self.mark.is_file())
        with local(self), self.assertRaisesRegex(ToolError, "policy_required"):
            tool("jarvis_list_topics")

    def test_a_folder_that_cannot_be_marked_is_not_opened(self):
        with patch.object(gate.os, "replace", side_effect=PermissionError(13, "no")), self.assertRaisesRegex(ToolError, "mark_unavailable"):
            tool("jarvis_list_topics")
        self.assertEqual(list(self.state.glob(gate.MARK + "*")), [])
        first = self.govern()
        self.revoke("mcp:jarvis_daily")
        with patch.object(gate.os, "replace", side_effect=PermissionError(13, "no")):
            tool("jarvis_list_topics")  # The older mark closes the folder just as well.
        self.assertEqual(json.loads(self.mark.read_text(encoding="utf-8")), first)

    def test_many_at_once_leave_one_whole_mark(self):
        digests, problems = ["1" * 64, "2" * 64], []

        def leave(number):
            try:
                for _ in range(20):
                    gate._leave_mark(self.state, digests[number % 2])
            except BaseException as problem:
                problems.append(problem)
        threads = [Thread(target=leave, args=(number,)) for number in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(problems, [])
        self.assertIn(json.loads(self.mark.read_text(encoding="utf-8"))["policy_sha256"], digests)
        self.assertEqual([path.name for path in self.state.glob(gate.MARK + "*")], [gate.MARK])


class ClosedTests(MarkCase, unittest.TestCase):
    def test_every_tool_refuses_and_nothing_is_read_or_changed(self):
        self.govern()
        with local(self):
            before = contents(self.state)
            for name in sorted(item.name for item in asyncio.run(server.mcp.list_tools())):
                with self.subTest(name):
                    if name in ENVELOPED:
                        found = tool(name, **ARGUMENTS.get(name, {}))
                        self.assertEqual(found["error"]["code"], "policy_required")
                        self.assertIn("docs/authority.md", found["error"]["message"])
                        self.assertFalse(any(found.get(part) for part in ("job", "jobs", "graph", "items", "settings", "report", "gaps")))
                    else:
                        with self.assertRaises(ToolError) as caught:
                            tool(name, **ARGUMENTS.get(name, {}))
                        self.assertIn("Reason code: policy_required.", str(caught.exception))
            self.assertEqual(contents(self.state), before)

    def test_a_damaged_mark_still_closes_the_folder(self):
        self.govern()
        for content in (b"", b"{}", b"[" * 5000, b"\xff\xfe", b'{"since": 1, "policy_sha256": 2}'):
            with self.subTest(content[:10]):
                self.mark.write_bytes(content)
                with local(self), self.assertRaisesRegex(ToolError, "policy_required"):
                    tool("jarvis_list_topics")
                self.assertEqual(self.govern()["policy_sha256"], authority.describe()["policy_sha256"])  # The policy repairs it.
        self.mark.unlink()
        self.mark.mkdir()
        with local(self), self.assertRaisesRegex(ToolError, "policy_required"):
            tool("jarvis_list_topics")
        with patch.object(gate.os, "lstat", side_effect=PermissionError(13, "no")):
            self.assertTrue(gate.marked(self.state))

    def test_a_copy_of_the_folder_is_closed_too(self):
        self.govern()
        copy = self.root / "copy"
        copy.mkdir()
        for path in self.state.iterdir():
            if path.is_file():
                (copy / path.name).write_bytes(path.read_bytes())
        with local(self), patch.dict(os.environ, {"JARVIS_STATE_DIR": str(copy)}), self.assertRaisesRegex(ToolError, "policy_required"):
            tool("jarvis_list_topics")

    def test_the_mark_counts_from_the_next_call_on(self):
        with local(self):
            tool("jarvis_list_topics")
            lab = jobs.Lab(self.state)
            self.mark.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(ToolError, "policy_required"):
                tool("jarvis_list_topics")
            with self.assertRaises(jobs.LabError) as caught:
                lab.jobs()  # As a worker that was already running.
            self.assertEqual(caught.exception.code, "policy_required")

    def test_calls_inside_the_product(self):
        self.govern()
        with local(self):
            for call in (lambda: engine.operate(self.state, "list-datasets"), lambda: gate.run(self.state, "cli:show", lambda: self.fail("It ran."))):
                with self.assertRaisesRegex(ValueError, "policy_required"):
                    call()
            self.assertEqual(jobs.status(self.state)["error"]["code"], "policy_required")
            self.assertEqual(knowledge.search(self.state)["error"]["code"], "policy_required")
            self.assertEqual(knowledge.settings(self.state)["error"]["code"], "policy_required")

    def test_every_program(self):
        self.govern()
        before = contents(self.state)
        for command in (("run.py", "--state", self.state, "list-topics"), ("run.py", "--state", self.state, "journal"), ("server.py", "review", "0" * 32),
                        ("server.py", "review-ui", "--port", "0"), ("lab/service.py", "import-notes")):
            with self.subTest(command):
                result = self.program(*command)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(result.stdout, "")
                self.assertIn("policy_required", result.stderr)
        for command in (("lab/service.py", "status"), ("graph/service.py", "search")):
            result = self.program(*command, given="{}")
            self.assertEqual(json.loads(result.stdout)["error"]["code"], "policy_required", result.stderr)
        with patch.object(jobs, "state_dir", return_value=self.state), patch.object(sys, "stdout"), patch.object(sys, "stderr"), local(self):
            from lab import worker
            with patch.object(worker, "prepared"), patch.dict(os.environ, {worker.PYTHON_ENV: sys.executable}), self.assertRaisesRegex(SystemExit, "governed by an access policy"):
                worker.main(["--once"])
        self.assertEqual(contents(self.state), before)

    def test_setup_does_not_prepare_a_governed_folder(self):
        self.govern()
        before = contents(self.state)
        found = self.program("-m", "kit.gate", "setup", "--state", self.state)
        self.assertEqual(found.returncode, 1, found.stdout)
        self.assertIn("already governs this folder", found.stderr)
        self.assertEqual(contents(self.state), before)

    def test_the_folders_of_an_owner_are_governed_with_the_folder_above(self):
        self.govern()
        for name in ("personal", "research"):
            folder = self.state / name / ("0" * 32)
            folder.mkdir(parents=True)
            self.assertTrue(gate.marked(folder))
            result = self.program("run.py", "--state", folder, "journal")
            self.assertIn("policy_required", result.stderr)
            self.assertEqual(list(folder.iterdir()), [])
        self.assertFalse(gate.marked(self.state / "other" / ("0" * 32)))

    def test_a_running_worker_ends(self):
        from lab import worker
        with local(self):
            lab = jobs.Lab(self.state)
            self.mark.write_text("{}", encoding="utf-8")
            with patch.object(worker.time, "sleep", side_effect=AssertionError("It went on.")), self.assertRaises(jobs.LabError):
                worker.work(lab, sys.executable)


class RemovalTests(MarkCase, unittest.TestCase):
    REMOVE = "remove-policy-mark", "--by", "Ana Ortiz", "--reason", "The pilot is over."

    def test_the_person_removes_it_and_that_is_recorded(self):
        first = self.govern()
        with local(self):
            code, text = self.cli(*self.REMOVE)
            self.assertEqual(code, 0, text)
            self.assertFalse(self.mark.exists())
            db = gate.sqlite3.connect(self.state / "journal.sqlite3")
            self.addCleanup(db.close)
            (record,), = db.execute("SELECT record FROM standing_log WHERE kind='policy_mark_removed'").fetchall()
            record = json.loads(record)
            self.assertEqual((record["by"], record["reason"], record["since"], record["policy_sha256"]), ("Ana Ortiz", "The pilot is over.", first["since"], first["policy_sha256"]))
            tool("jarvis_list_topics")
            with standing.Standing(self.state) as found:
                self.assertFalse(found)  # The record of the removal is no withdrawal.
            self.assertEqual(self.cli(*self.REMOVE)[0], 1)  # Nothing is left to remove.
        self.govern()

    def test_it_is_refused_under_a_policy_and_without_a_name_or_reason(self):
        self.govern()
        code, text = self.cli(*self.REMOVE)
        self.assertEqual(code, 1)
        self.assertIn("action_prohibited", text)
        with self.assertRaisesRegex(ValueError, "A policy is configured"):
            gate.remove_mark(self.state, by="Ana", reason="r")
        with local(self):
            for by, reason in ((" ", "r"), ("Ana", " ")):
                self.assertEqual(self.cli("remove-policy-mark", "--by", by, "--reason", reason)[0], 1)
        self.assertTrue(self.mark.is_file())

    def test_a_mark_that_stays_keeps_the_folder_closed(self):
        self.govern()
        with local(self):
            with patch.object(gate.os, "unlink", side_effect=PermissionError(13, "no")):
                code, text = self.cli(*self.REMOVE)
            self.assertEqual(code, 1)
            self.assertIn("still needs a policy", text)
            with self.assertRaises(ToolError):
                tool("jarvis_list_topics")
            db = gate.sqlite3.connect(self.state / "journal.sqlite3")
            self.addCleanup(db.close)
            (removed, _), (kept, record) = db.execute("SELECT id, record FROM standing_log WHERE kind LIKE 'policy_mark_%' ORDER BY seq").fetchall()
            self.assertEqual((json.loads(record)["entry"], json.loads(record)["by"]), (removed, "Ana Ortiz"))
            with standing.Standing(self.state) as found:
                self.assertFalse(found)
            self.assertEqual(self.cli(*self.REMOVE)[0], 0)

    def test_no_tool_names_it(self):
        source = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertNotIn("remove_mark", source)
        self.assertNotIn("_leave_mark", source)


if __name__ == "__main__":
    unittest.main()

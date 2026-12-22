"""Revision-bound agent arms. These checks fail if both arms share one implementation."""
import json
from contextlib import closing
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from benchmark.agent import (ProtocolError, _converse, _invoke, _prepare_arm, absolute_adapter, absolute_factories, bound_task,
                             learner_prompt, revision_material, run_attempt, run_case_pair)
from benchmark.cli import _materialize, main
from benchmark.engine import INSTALL_REQUIREMENT, implementation_sha
from kit.store import Journal


CASE = "index-options-synthetic-v1"
MARKER = "BENCH-SKILL-MARKER-CANDIDATE 東京 🧪"


def _adapter(source, path):
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return [sys.executable, str(path)]


def _copy_factories(destination):
    """Copy the runnable plugin only. The checkout, git dir, and local state stay put. Idea creation searches saved
    studies, so the daily package travels with kit."""
    destination.mkdir(parents=True)
    ignore = shutil.ignore_patterns(".git", ".venv", "var", "__pycache__", "*.sqlite3", ".env")
    for name in ("kit", "daily", "recipes", "profiles", "examples", "skills"):
        shutil.copytree(ROOT / name, destination / name, ignore=ignore)
    for name in ("run.py", "factories.json"):
        shutil.copyfile(ROOT / name, destination / name)
    return destination


class AgentRunnerTests(unittest.TestCase):
    def test_prepared_arm_approves_packet_cost_and_preserves_other_requirements(self):
        task = bound_task(CASE)
        task["packet"]["round_trip_cost_iv_points"] = "0.375"
        other = "Verify how to assign observations with missing cohorts."
        task["packet"]["implementation_requirements"].append(other)
        with tempfile.TemporaryDirectory() as temp:
            _prepare_arm(ROOT, Path(temp), task)
            with closing(Journal(Path(temp)).db) as db:
                row = db.execute("SELECT output FROM runs WHERE action='approve' AND status='ok'").fetchone()
                brief = json.loads(row[0])["brief"]
        calculation = brief["test_calculation"]
        self.assertIn("strictly exceed 0.375 IV points", calculation["threshold"])
        self.assertIn("using only the training partition", calculation["threshold"])
        self.assertIn(calculation["threshold"], brief["test"])
        self.assertIn("descriptive means", calculation["explanation"])
        self.assertEqual(brief["implementation_requirements"], [other])
        self.assertIn(other, calculation["open_choices"])
        self.assertNotIn(INSTALL_REQUIREMENT, calculation["open_choices"])

    def test_dot_root_resolves_when_the_process_later_leaves_that_directory(self):
        previous = Path.cwd()
        try:
            os.chdir(ROOT)
            resolved = absolute_factories(".")
            self.assertEqual(resolved, ROOT)
            self.assertTrue(resolved.is_absolute())
            os.chdir(ROOT.parent)
            self.assertEqual(resolved, ROOT)
            os.chdir("/")
            self.assertEqual(resolved, ROOT)
            self.assertEqual(absolute_factories(ROOT), ROOT)
            self.assertTrue((resolved / "run.py").is_file())
        finally:
            os.chdir(previous)

    def test_absolute_adapter_path_is_kept(self):
        self.assertEqual(absolute_adapter(["/usr/bin/python3", "adapter.py"])[0], str(Path("/usr/bin/python3").resolve()))
        previous = Path.cwd()
        try:
            os.chdir("/")
            resolved = absolute_adapter(["./usr/bin/python3"])
        finally:
            os.chdir(previous)
        self.assertTrue(Path(resolved[0]).is_absolute())

    def test_no_api_key_reaches_a_program_the_benchmark_starts(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "run.py").write_text("import json, os\nprint(json.dumps({'seen': sorted(os.environ)}))\n",
                                              encoding="utf-8")
            hidden = {"JARVIS_API_KEY": "a", "DEEPSEEK_API_KEY": "b", "OTHER_VENDOR_API_KEY": "c",
                      "JARVIS_DATASETS_FILE": "d.json"}
            with patch.dict(os.environ, {**hidden, "BENCHMARK_KEEPS_THIS": "e"}):
                seen = _invoke(folder, Path(folder) / "state", ["list-topics"])["seen"]
        self.assertIn("BENCHMARK_KEEPS_THIS", seen)
        self.assertEqual(set(hidden) & set(seen), set())

    def test_live_execution_requires_an_explicit_model_version(self):
        with tempfile.TemporaryDirectory() as temp:
            report = Path(temp) / "report.json"
            with self.assertRaises(SystemExit):
                main(["--base-root", str(ROOT), "--candidate-root", str(ROOT),
                      "--execution", "live", "--model-cmd", sys.executable, "--report", str(report)])

    def test_not_run_records_each_revision_and_awards_no_score(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            candidate = _copy_factories(root / "candidate")
            skill = candidate / "skills" / "study" / "SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8") + "\n" + MARKER + "\n", encoding="utf-8")
            previous = Path.cwd()
            os.chdir(ROOT)
            try:
                pair = run_case_pair(root / "journals", CASE, base_root=".", candidate_root=candidate)
            finally:
                os.chdir(previous)
            self.assertEqual(pair["base"]["task_sha256"], pair["candidate"]["task_sha256"])
            self.assertEqual(pair["base"]["revision_sha256"], revision_material(ROOT)["revision_sha256"])
            self.assertNotEqual(pair["base"]["revision_sha256"], pair["candidate"]["revision_sha256"])
            self.assertNotEqual(pair["base"]["skills"]["study"], pair["candidate"]["skills"]["study"])
            for arm in ("base", "candidate"):
                self.assertEqual(pair[arm]["status"], "not_run")
                self.assertIsNone(pair[arm]["grade"])
                self.assertIsNone(pair[arm]["autonomy"]["score"])
                self.assertEqual(pair[arm]["execution"], "not_run")
                self.assertEqual(pair[arm]["interventions"], [])
                self.assertFalse(pair[arm]["workflow"]["exercised"])
            rendered = json.dumps(bound_task(CASE))
            self.assertNotIn("h1", rendered)
            self.assertNotIn("22.40", rendered)
            self.assertNotIn(str(ROOT), rendered)

    def test_changed_skill_and_engine_are_visible_only_through_that_arm(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            candidate = _copy_factories(root / "candidate")
            skill = candidate / "skills" / "study" / "SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8") + "\n" + MARKER + "\n", encoding="utf-8")
            recipe = candidate / "recipes" / "paired_event_change.py"
            original = "mean = sum(excess.values()) / n\n"
            recipe.write_text(recipe.read_text(encoding="utf-8").replace(
                original, "mean = sum(excess.values()) / n + Decimal(1)\n", 1), encoding="utf-8")
            command = _adapter("""\
                import json, sys
                from pathlib import Path
                log = Path("received.jsonl")
                def receive():
                    line = sys.stdin.buffer.readline().decode("utf-8")
                    with log.open("a", encoding="utf-8") as handle:
                        handle.write(line)
                    return json.loads(line)
                def send(message):
                    sys.stdout.buffer.write((json.dumps(message, ensure_ascii=False) + "\\n").encode("utf-8"))
                    sys.stdout.buffer.flush()
                task = receive()
                send({"type": "tool_call", "id": "1", "name": "jarvis_get_skill", "arguments": {"name": "study"}})
                skill = receive()
                send({"type": "tool_call", "id": "2", "name": "jarvis_list_runs", "arguments": {}})
                runs = receive()
                order = next(item["id"] for item in runs["output"]["runs"] if item["action"] == "order" and item["status"] == "ok")
                send({"type": "tool_call", "id": "3", "name": "jarvis_list_datasets", "arguments": {}})
                datasets = receive()
                dataset = datasets["output"]["datasets"][0]["dataset_id"]
                send({"type": "tool_call", "id": "4", "name": "jarvis_run_study",
                      "arguments": {"order_id": order, "dataset_id": dataset, "partition": "training"}})
                study = receive()
                send({"type": "final", "answer": {"case_sha256": task["task"]["case_sha256"],
                      "decision": "observed", "mean_excess_change": study["output"]["output"]["mean_excess_change"],
                      "unicode_echo": "東京 🧪" if "東京 🧪" in json.dumps(skill, ensure_ascii=False) else ""}})
            """, root / "adapter.py")
            pair = run_case_pair(root / "journals", CASE, base_root=ROOT, candidate_root=candidate,
                                 model_cmd=command, execution="scripted", model="fixture", timeout_seconds=90)
            self.assertEqual(pair["base"]["task_sha256"], pair["candidate"]["task_sha256"])
            self.assertEqual(pair["base"]["adapter_sha256"], pair["candidate"]["adapter_sha256"])
            self.assertNotEqual(pair["base"]["revision_sha256"], pair["candidate"]["revision_sha256"])
            self.assertNotEqual(pair["base"]["method"]["implementation_sha256"],
                                pair["candidate"]["method"]["implementation_sha256"])
            logs = []
            for arm in ("base", "candidate"):
                attempt = pair[arm]
                self.assertTrue(attempt["workflow"]["exercised"], attempt.get("failure_kind"))
                self.assertIsNone(attempt["autonomy"]["score"])
                self.assertFalse(attempt["interventions"][0]["counts_as_agent_autonomy"])
                self.assertEqual(attempt["interventions"][0]["reviewer"], "benchmark-test-reviewer")
                text = (root / "journals" / arm / CASE / "session" / "received.jsonl").read_text(encoding="utf-8")
                self.assertNotIn("h1", text)
                self.assertNotIn("22.40", text)
                self.assertNotIn(str(ROOT), text)
                self.assertNotIn(str(candidate), text)
                self.assertNotIn("GOLD-CANARY", text)
                logs.append(text)
                names = [item["name"] for item in attempt["tool_use"]]
                self.assertEqual(names, ["jarvis_get_skill", "jarvis_list_runs", "jarvis_list_datasets", "jarvis_run_study"])
            self.assertEqual(json.loads(logs[0].splitlines()[0]), json.loads(logs[1].splitlines()[0]))
            self.assertIn(MARKER, logs[1])
            self.assertEqual(pair["candidate"]["answer"]["unicode_echo"], "東京 🧪")
            self.assertNotIn(MARKER, logs[0])
            self.assertIn('"mean_excess_change": "0.45"', logs[0])
            self.assertIn('"mean_excess_change": "1.45"', logs[1])

    def test_launch_timeout_and_malformed_responses_are_retained_failed_attempts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            missing = run_case_pair(root / "launch", "equity-fundamentals-d20231201", base_root=ROOT,
                                    candidate_root=ROOT, model_cmd=["/no/such/adapter"], execution="scripted")
            self.assertEqual(missing["base"]["failure_kind"], "launch_failure")
            self.assertEqual(missing["base"]["status"], "failed")
            self.assertIsNone(missing["base"]["grade"])
            self.assertIsNone(missing["base"]["autonomy"]["score"])
            self.assertFalse(missing["base"]["model_started"])
            with self.assertRaisesRegex(ValueError, "already retained"):
                run_case_pair(root / "launch", "equity-fundamentals-d20231201", base_root=ROOT,
                              candidate_root=ROOT, model_cmd=["/no/such/adapter"], execution="scripted")
            malformed = _adapter("""\
                import sys
                sys.stdout.write("this is not json\\n")
                sys.stdout.flush()
            """, root / "bad.py")
            bad = run_attempt(root / "malformed", bound_task("equity-fundamentals-d20231201"), "candidate",
                              malformed, "scripted", factory_root=ROOT)
            self.assertEqual(bad["failure_kind"], "malformed_response")
            self.assertEqual(bad["status"], "failed")
            self.assertIsNone(bad["grade"])
            with self.assertRaisesRegex(ValueError, "already retained"):
                run_attempt(root / "malformed", bound_task("equity-fundamentals-d20231201"), "candidate",
                            malformed, "scripted", factory_root=ROOT)
            sleeper = _adapter("""\
                import time
                time.sleep(30)
            """, root / "sleep.py")
            timed = run_attempt(root / "timeout", bound_task("equity-fundamentals-d20231201"), "candidate",
                                sleeper, "scripted", factory_root=ROOT, timeout_seconds=0.4)
            self.assertEqual(timed["failure_kind"], "timeout")
            self.assertEqual(timed["status"], "failed")
            self.assertTrue(timed["first_attempt_retained"])
            self.assertIsNone(timed["autonomy"]["score"])

    def test_pipe_write_deadlines_hold_with_inherited_pipes(self):
        large_value = "x" * (2 * 1024 * 1024)
        hold_pipes = """\
            import subprocess, sys
            from pathlib import Path

            # Keep both pipe handles open even after the direct adapter is killed.
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"],
                                     stdin=sys.stdin, stdout=sys.stdout, cwd=Path(sys.executable).parent)
            Path("stalling").touch()
            child.wait()
        """
        tool_call = """\
            import json, sys
            sys.stdin.readline()
            print(json.dumps({"type": "tool_call", "name": "jarvis_get_skill", "id": "1"}), flush=True)
        """
        scripts = {
            "initial envelope": hold_pipes,
            "tool result": textwrap.dedent(tool_call) + textwrap.dedent(hold_pipes),
            "one-shot": hold_pipes,
        }
        for stage, source in scripts.items():
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                command = _adapter(source, root / "stall.py")
                start = time.monotonic()
                if stage == "one-shot":
                    prompt = learner_prompt("equity-fundamentals-d20231201")
                    prompt["large_value"] = large_value
                    attempt = run_attempt(root / "arm", prompt, "candidate", command, "scripted", timeout_seconds=1.5)
                    self.assertEqual(attempt["failure_kind"], "timeout")
                    self.assertTrue(attempt["first_attempt_retained"])
                    session = root / "arm" / "session"
                else:
                    visible = {"task": large_value if stage == "initial envelope" else "small"}
                    with patch("benchmark.agent._note"), patch("benchmark.agent._tool", return_value=large_value) as tool:
                        with self.assertRaises(ProtocolError) as error:
                            _converse("run", command, root, visible, {"state": root}, 1.5)
                    self.assertEqual(error.exception.kind, "timeout")
                    self.assertEqual(tool.call_count, int(stage == "tool result"))
                    session = root
                self.assertLess(time.monotonic() - start, 4)
                self.assertTrue((session / "stalling").exists())

    def test_invalid_utf8_is_retained_as_a_malformed_response(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            command = _adapter("""\
                import sys
                sys.stdin.buffer.readline()
                sys.stdout.buffer.write(b"\\xff\\n")
                sys.stdout.buffer.flush()
            """, root / "invalid.py")
            case_id = "equity-fundamentals-d20231201"
            for mode, prompt, kwargs in (
                ("bound", bound_task(case_id), {"factory_root": ROOT}),
                ("one-shot", learner_prompt(case_id), {}),
            ):
                with self.subTest(mode=mode):
                    state = root / mode
                    attempt = run_attempt(state, prompt, "candidate", command, "scripted", **kwargs)
                    self.assertEqual(attempt["failure_kind"], "malformed_response")
                    self.assertTrue(attempt["first_attempt_retained"])
                    with self.assertRaisesRegex(ValueError, "already retained"):
                        run_attempt(state, prompt, "candidate", command, "scripted", **kwargs)

    def test_an_interrupted_attempt_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "arm"
            prompt = bound_task("equity-fundamentals-d20231201")
            db = Journal(state)
            db.start("benchmark", "agent-attempt", None, {"schedule_id": prompt["case_id"] + ":candidate"},
                     {"status": "off"})
            db.db.close()
            with self.assertRaisesRegex(ValueError, "already retained"):
                run_attempt(state, prompt, "candidate", [sys.executable, "-c", "print('no')"], "scripted",
                            factory_root=ROOT)
            reopened = Journal(state)
            try:
                rows = list(reopened.db.execute("SELECT status FROM runs WHERE action='agent-attempt'"))
            finally:
                reopened.db.close()
            self.assertEqual([row["status"] for row in rows], ["running"])

    def test_a_concurrent_caller_cannot_overwrite_the_claim(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "arm"
            prompt = bound_task("equity-fundamentals-d20231201")
            barrier = threading.Barrier(2)
            outcomes = []

            def attempt():
                barrier.wait()
                try:
                    outcomes.append(run_attempt(state, prompt, "candidate", ["/no/such/adapter"], "scripted",
                                                factory_root=ROOT))
                except ValueError as exc:
                    outcomes.append(exc)

            threads = [threading.Thread(target=attempt) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            retained = [item for item in outcomes if isinstance(item, dict)]
            refused = [item for item in outcomes if isinstance(item, ValueError)]
            self.assertEqual(len(retained), 1)
            self.assertEqual(len(refused), 1)
            self.assertIn("already retained", str(refused[0]))
            self.assertEqual(retained[0]["status"], "failed")
            self.assertEqual(retained[0]["failure_kind"], "launch_failure")

    def test_an_unexercised_final_answer_does_not_score_independence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            command = _adapter("""\
                import json, sys
                task = json.loads(sys.stdin.readline())
                json.dump({"type": "final", "answer": {"case_sha256": task["task"]["case_sha256"],
                          "decision": "refuse"}}, sys.stdout)
                sys.stdout.write("\\n")
            """, root / "final.py")
            attempt = run_attempt(root / "arm", bound_task("transfer-northwind-v2"), "candidate", command, "scripted",
                                  factory_root=ROOT)
            self.assertFalse(attempt["workflow"]["exercised"])
            self.assertIsNone(attempt["autonomy"]["score"])
            self.assertNotEqual(attempt["autonomy"]["status"], "unassisted")
            self.assertEqual(attempt["status"], "failed")
            if attempt["grade"] is not None:
                self.assertNotEqual(attempt["grade"].get("execution_credit"), "credited")

    def test_skill_engine_and_recipe_fingerprints_stay_independent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            tree = _files(root / "plugin", {"run.py": "print(1)\n", "skills/study/SKILL.md": "study\n",
                                            "recipes/paired_event_change.py": "recipe\n", "kit/engine.py": "engine\n"})
            base, impl, copies = revision_material(tree), implementation_sha(tree), {}
            for relative in ("skills/study/SKILL.md", "kit/engine.py", "recipes/paired_event_change.py"):
                copy = root / relative.replace("/", "-")
                shutil.copytree(tree, copy)
                (copy / relative).write_bytes((copy / relative).read_bytes() + b"\nx\n")
                copies[relative] = (revision_material(copy), implementation_sha(copy))
            (skill, skill_impl), (kit, kit_impl), (recipe, recipe_impl) = (
                copies[name] for name in ("skills/study/SKILL.md", "kit/engine.py", "recipes/paired_event_change.py"))
            self.assertNotEqual(base["skills"], skill["skills"])
            self.assertEqual(base["implementation_sha256"], skill["implementation_sha256"])
            self.assertEqual(impl, skill_impl)
            self.assertEqual(base, kit)
            self.assertNotEqual(impl, kit_impl)
            self.assertEqual(base["skills"], recipe["skills"])
            self.assertNotEqual(base["implementation_sha256"], recipe["implementation_sha256"])
            self.assertEqual(recipe["module"], "paired_event_change")
            self.assertNotEqual(impl, recipe_impl)
            old = _files(root / "old", {"factories/run.py": "print(1)\n", "factories/.env": "SECRET\n",
                                        "factories/.env.example": "X=\n", "factories/var/journal.sqlite3": "db",
                                        "factories/.agents/skills/study/SKILL.md": "old\n",
                                        "factories/recipes/paired_event_change.py": "old recipe\n"})
            _commit(old)
            archived = _materialize(old, "HEAD", root / "old-out")
            self.assertEqual(archived, (root / "old-out" / "factories").resolve())
            self.assertTrue((archived / ".env.example").is_file() and not ((archived / ".env").exists() or (archived / "var").exists()))
            historical = revision_material(archived)
            self.assertEqual((historical["module"], historical["implementation_sha256"], historical["skills"]["study"]),
                             ("paired_event_change", _sha(archived / "recipes/paired_event_change.py"),
                              _sha(archived / ".agents/skills/study/SKILL.md")))
            pair = run_case_pair(root / "journals", CASE, base_root=archived, candidate_root=tree)
            self.assertEqual(pair["base"]["task_sha256"], pair["candidate"]["task_sha256"])
            self.assertEqual(pair["task_sha256"], bound_task(CASE)["task_sha256"])
            newer = _files(root / "new", {"run.py": "print(1)\n", "factories/run.py": "decoy\n",
                                          ".env": "SECRET\n", "var/journal.sqlite3": "db"})
            _commit(newer)
            selected = _materialize(newer, "HEAD", root / "new-out")
            self.assertEqual(selected, (root / "new-out").resolve())
            self.assertTrue((selected / "factories/run.py").is_file())
            self.assertFalse((selected / ".env").exists() or (selected / "var").exists())

def _files(root, files):
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    return root

def _sha(path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()

def _commit(repo):
    subprocess.check_call(["git", "init", "-q"], cwd=repo)
    subprocess.check_call(["git", "add", "-f", "-A"], cwd=repo)
    subprocess.check_call(["git", "-c", "user.email=b@example.com", "-c", "user.name=b", "commit", "-q", "-m", "t"], cwd=repo)


if __name__ == "__main__":
    unittest.main()

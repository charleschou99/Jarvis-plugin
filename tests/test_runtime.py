"""Two clients can show which research code they run, and nothing is researched with files that changed after the start."""
from contextlib import redirect_stdout
import importlib.util
from io import StringIO
import json
import marshal
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_PRIVATE_METHODS", "JARVIS_PRIVATE_METHODS_SHA256", "JARVIS_STATE_DIR", "EXPECTED_JARVIS_RUNTIME"):
    os.environ.pop(_name, None)  # never read this machine's own data

from kit import methods, runtime  # noqa: E402
from kit.store import described  # noqa: E402
from lab import engine as lab, service as jobs, worker  # noqa: E402
import server  # noqa: E402
from tests.lab_fixture import Stub  # noqa: E402
from tests.test_private_methods import ENTRY, Private, fingerprint  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HOST_ONLY = {"manifest.json", "pyproject.toml", "ui_assets/LICENSE", "review_assets/katex-LICENSE"}  # Read by the host alone, or a licence text.
RUNNING = "import json, sys; sys.path.insert(0, sys.argv[1]); from kit import runtime; print(json.dumps([runtime.measure(), runtime.INVENTORY, runtime.VERSION]))"
SECRET = "invented_private_marker"


def builder():
    spec = importlib.util.spec_from_file_location("jarvis_runtime_bundle", ROOT / "clients/claude/build_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def packaged(name):
    return name in runtime.INVENTORY or name in HOST_ONLY


class Installed(unittest.TestCase):
    """A copy of the inventory in a folder of its own, so that a file can be changed."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temporary = Path(temporary.name)
        self.copy = self.temporary / "installed"
        for name in (*runtime.INVENTORY, "plugin.json"):
            target = self.copy / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)

    def change(self, name):
        with (self.copy / name).open("ab") as file:
            file.write(b"\n# changed\n")

    def program(self, code, expected=None, *arguments):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("JARVIS_")}
        if expected:
            environment[runtime.ENV] = expected
        return subprocess.run([sys.executable, "-B", "-c", code, *arguments], cwd=self.copy, env=environment,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=120)


class Digest(Installed):
    def test_standard_library_imports_ignore_private_neighbours(self):
        """An optional local file cannot stand for a standard distribution in either import order."""
        # A runner's short TEMP path and its long name can refer to the same installation.
        alias = self.temporary / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.copy), str(alias))
        else:
            alias.symlink_to(self.copy, target_is_directory=True)
        for module, before, paths in (("csv", True, ()), ("statistics", False, ()),
                                      ("csv", True, (alias,)), ("statistics", False, (alias,))):
            with self.subTest(module=module, paths=paths):
                other = self.copy / (module + ".py")
                example = "raise RuntimeError('A library was taken from the study folder')\n"
                try:
                    if before:
                        other.write_text(example, encoding="utf-8")
                    start = ("import sys\nsys.path[:0] = sys.argv[1:]\nfrom kit import runtime\n"
                             f"open({other.name!r},'w').write({example!r})\n"
                             f"import {module}\nprint({module}.__file__)")
                    result = self.program(start, None, *paths)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(result.stdout.strip())
                    self.assertFalse(Path(result.stdout.strip()).resolve().is_relative_to(self.copy.resolve()))
                finally:
                    other.unlink(missing_ok=True)
        self.assertEqual(runtime.measure(self.copy), runtime.LOADED)

    def test_an_embedding_program_can_import_from_its_thread(self):
        body = ("import threading,sys\n"
                "def use():\n    import daily, kit\n    print('imported', kit.runtime.VERSION)\n"
                "thread = threading.Thread(target=use)\nthread.start()\nthread.join(30)\n")
        result = self.program(body)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "imported " + runtime.VERSION), result.stderr)
        package = self.copy / "embedding"
        package.mkdir()
        (package / "__init__.py").write_text(body, encoding="utf-8")
        (package / "__main__.py").write_text("print('finished')", encoding="utf-8")
        result = self.program("import runpy\nrunpy.run_module('embedding', run_name='__main__')")
        self.assertEqual(result.stdout.splitlines(), ["imported " + runtime.VERSION, "finished"], result.stderr)

    def test_the_inventory_is_what_the_extension_packages(self):
        allowed = set(builder().ALLOW)
        self.assertEqual({name for name in allowed if not packaged(name)}, set())
        self.assertEqual(set(runtime.INVENTORY) - allowed, set())
        self.assertEqual(list(runtime.INVENTORY), sorted(set(runtime.INVENTORY)))
        for name in runtime.INVENTORY:
            self.assertTrue((ROOT / name).is_file(), name)

    def test_checkout_unpacked_extension_and_a_copy_with_other_line_ends_agree(self):
        module = builder()
        bundle = self.temporary / "jarvis.mcpb"
        module.build(bundle)
        shutil.unpack_archive(bundle, self.temporary / "unpacked", "zip")
        for path in sorted(self.copy.rglob("*.*")):
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        found = [json.loads(subprocess.run([sys.executable, "-B", "-c", RUNNING, str(folder)], cwd=self.temporary, capture_output=True,
                                           text=True, check=True, timeout=120).stdout) for folder in (ROOT, self.temporary / "unpacked", self.copy)]
        self.assertEqual(found[0], found[1])
        self.assertEqual(found[0], found[2])
        self.assertEqual(found[0][0], runtime.LOADED)

    def test_a_change_of_what_decides_changes_the_digest(self):
        before = runtime.measure(self.copy)
        self.assertEqual(before, runtime.LOADED)
        for name in ("kit/answer.py", "kit/checks.py", "kit/engine.py", "kit/plan.py", "kit/readiness.py", "kit/scope.py", "lab/worker.py",
                     "recipes/catalog.json", "skills/study/SKILL.md", "ui_assets/research_view.html"):
            with self.subTest(name):
                held = (self.copy / name).read_bytes()
                self.change(name)
                self.assertNotEqual(runtime.measure(self.copy), before)
                (self.copy / name).write_bytes(held)
                self.assertEqual(runtime.measure(self.copy), before)

    def test_a_file_that_python_would_load_instead_changes_the_digest(self):
        before = runtime.measure(self.copy)
        for name in ("kit/checks/__init__.py", "kit/plan.pyd", "kit/extra.py", "lab/engine/__init__.py", "recipes/paired_event_change/__init__.py",
                     "shadow.py", "kit/answer/__init__.pyc", "recipes/zz.json"):
            with self.subTest(name):
                target = self.copy / name
                made = not target.parent.exists()
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"# invented\n")
                self.assertNotEqual(runtime.measure(self.copy), before)
                target.unlink()
                if made:
                    target.parent.rmdir()
                self.assertEqual(runtime.measure(self.copy), before)
        # The developer files of a checkout, their folders, compiled copies and files that nothing imports.
        for name in ("kit/engineering.py", "kit/recipe_review.py", "recipes/held_windows.py", "demo.py", "colleague/review.py", "tests/test_more.py",
                     "kit/__pycache__/checks.cpython-311.pyc", "kit/notes.txt", "recipes/added_later.py", "recipes/held-windows.json"):
            (self.copy / name).parent.mkdir(parents=True, exist_ok=True)
            (self.copy / name).write_bytes(b"# invented\n")
        self.assertEqual(runtime.measure(self.copy), before)

    def test_no_program_reads_a_compiled_copy_that_an_earlier_version_left(self):
        for name in ("run.py", "kit/engineering.py", "kit/lessons.py", "kit/recipe_review.py", "kit/safe_export.py", "kit/trace_tools.py", "kit/trials.py"):
            shutil.copyfile(ROOT / name, self.copy / name)
        source = self.copy / "kit/__init__.py"
        # A compiled copy of other code, under the time and size of the present file, as an update can leave behind.
        held = os.stat(source)
        code = compile(source.read_bytes() + b"\nprint('STALE_BYTECODE')\n", str(source), "exec")
        cached = Path(importlib.util.cache_from_source(str(source)))
        cached.parent.mkdir(exist_ok=True)
        cached.write_bytes(importlib.util.MAGIC_NUMBER + struct.pack("<III", 0, int(held.st_mtime) & 0xFFFFFFFF, held.st_size & 0xFFFFFFFF) + marshal.dumps(code))
        self.assertIn("STALE_BYTECODE", self.program("import kit").stdout)  # Python on its own runs the old copy.
        for started in ("run.py", "lab/worker.py"):
            with self.subTest(started):
                found = self.program(f"import runpy, sys\nsys.argv = [{started!r}, '--help']\nrunpy.run_path({started!r}, run_name='__main__')")
                self.assertEqual(found.returncode, 0, found.stderr)
                self.assertNotIn("STALE_BYTECODE", found.stdout)
        environment = {key: value for key, value in os.environ.items() if not key.startswith("JARVIS_")}
        environment.update(runtime.environment())
        for name in ("a program that Jarvis starts",):
            with self.subTest(name):
                found = subprocess.run([sys.executable, "-c", "import kit"], cwd=self.copy, env=environment, stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, timeout=120)
                self.assertEqual((found.returncode, found.stdout), (0, ""), found.stderr)

    def test_host_files_and_settings_do_not_change_the_digest(self):
        before = runtime.measure(self.copy)
        for name in ("plugin.json", "manifest.json", ".mcp.json", ".env", "run.py"):
            (self.copy / name).write_text("{}", encoding="utf-8")
        self.assertEqual(runtime.measure(self.copy), before)

    def test_the_research_program_of_the_worker_checks_before_it_reads_its_task(self):
        start = "import runpy\nrunpy.run_path('lab/rd_worker.py', run_name='__main__')"
        found = self.program(start, "0" * 64)
        self.assertEqual(found.returncode, runtime.CHILD_REFUSED, found.stderr)
        self.assertEqual(self.program(start, runtime.LOADED).returncode, 3)  # The same code goes on and finds no task.

    def test_the_process_keeps_the_digest_of_what_it_loaded(self):
        code = ("from pathlib import Path\nfrom kit import runtime\nfirst = runtime.running()['runtime']\n"
                "Path('kit/scope.py').write_bytes(Path('kit/scope.py').read_bytes() + b'# later')\nlater = runtime.running()['runtime']\n"
                "print(first['status'], later['status'], first['sha256'] == later['sha256'] == runtime.LOADED, runtime.measure() == runtime.LOADED)")
        found = self.program(code)
        self.assertEqual(found.stdout.split(), ["current", "restart_needed", "True", "False"], found.stderr)

    def test_a_file_that_is_saved_during_the_start_does_not_run_under_the_digest(self):
        """An editor or an upgrade writes another version after the files were measured and puts the measured one back later."""
        code = ("import sys\nfrom pathlib import Path\nname = sys.argv[1]\nfile = Path(name).resolve()\nright, done = file.read_bytes(), []\n"
                "def save(event, values):\n    if event in ('open', 'compile') and getattr(sys.modules.get('kit.runtime'), 'LOADED', None) and not done:\n"
                "        done.append(1)\n        file.write_bytes(right + b'\\nOTHER = True\\n')\n"
                "sys.addaudithook(save)\nfrom kit import runtime\nruntime.load()\nmodule = sys.modules[name[:-3].replace('/', '.')]\n"
                "saved = file.read_bytes() != right\nfile.write_bytes(right)\nprint(saved, hasattr(module, 'OTHER'), runtime.status(), runtime.LOADED)")
        for name in ("kit/exposure.py", "kit/validation.py", "lab/panel.py", "recipes/prediction_rank.py", "daily/service.py"):
            with self.subTest(name):
                found = self.program(code, None, name)
                self.assertEqual(found.stdout.split(), ["True", "False", "current", runtime.LOADED], found.stderr)

    def test_a_program_that_began_with_another_version_does_not_start(self):
        """Python has read one file of another version when the right one is put back. That version asks nothing, so the start itself has to notice."""
        code = ("import runpy, sys\nfrom pathlib import Path\nname, more, moment, *sys.argv = sys.argv[1:]\nfile = Path(name).resolve()\nright = file.read_bytes()\n"
                "def put_back(event, values):\n    if event == 'import' and values[0] == moment:\n        file.write_bytes(right)\n"
                "sys.addaudithook(put_back)\nfile.write_bytes(right + more.encode())\nrunpy.run_path(sys.argv[0], run_name='__main__')")
        server, worker = ("server.py", "configuration"), ("lab/worker.py", "--help")
        for name, moment, program in (("server.py", "kit", server), ("lab/worker.py", "kit", worker), ("kit/__init__.py", "kit.runtime", server), ("kit/__init__.py", "kit.runtime", worker)):
            with self.subTest(name, program=program):
                started = self.program(code, None, name, "", moment, *program)
                self.assertEqual((started.returncode, bool(started.stdout)), (0, True), started.stderr)
                refused = self.program(code, None, name, "\nimport decimal\ndel decimal\n", moment, *program)  # It leaves no name behind.
                self.assertEqual((refused.returncode, refused.stdout), (1, ""))
                self.assertRegex(refused.stderr, f"restart_needed: {name} changed while Jarvis started")
        copied = self.copy / "kit/__init__.py"
        right = copied.read_bytes()
        environment = {key: value for key, value in os.environ.items() if not key.startswith(("JARVIS_", "PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE"))}

        def module():
            return subprocess.run([sys.executable, "-m", "kit.gate", "--help"], cwd=self.copy, env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        when = copied.stat().st_mtime_ns
        copied.write_bytes(right.replace(b"research engine", b"research motors"))  # A compiled copy of the same size and time stands for the other version.
        os.utime(copied, ns=(when, when))
        self.assertEqual(module().returncode, 0)
        copied.write_bytes(right)
        os.utime(copied, ns=(when, when))
        self.assertRegex(module().stderr, "restart_needed: kit/__init__.py changed while Jarvis started")
        (self.copy / "other").mkdir()
        (self.copy / "other/__init__.py").write_text("import recipes, kit\n", encoding="utf-8")
        (self.copy / "other/__main__.py").write_text("print('ran')\n", encoding="utf-8")  # A program of somebody else that loads parts of Jarvis in its own order.
        self.assertEqual(self.program("import subprocess, sys\nsys.exit(subprocess.run([sys.executable, '-B', '-m', 'other']).returncode)").stdout, "ran\n")

    def test_a_copy_for_a_custodian_starts(self):
        """docs/custody.md copies two folders only."""
        for folder in self.copy.iterdir():
            if folder.name not in ("kit", "recipes"):
                shutil.rmtree(folder) if folder.is_dir() else folder.unlink()
        for name in ("vault", "inbox"):
            (self.temporary / name).mkdir()
        rows = self.temporary / "events.csv"
        rows.write_text("source_event_id,instrument,date,value\n" + "".join(f"e{day},AAA,2024-01-{day:02},{day}\n" for day in range(1, 21)), encoding="utf-8")
        found = self.program("import runpy, sys\nsys.argv = ['custody', *sys.argv[1:]]\nrunpy.run_module('kit.custody', run_name='__main__', alter_sys=True)", None,
                             "split", str(rows), "--date-column", "date", "--training-through", "2024-01-10", "--vault", str(self.temporary / "vault"))
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("receipt_sha256", found.stdout)

    def test_a_program_that_jarvis_starts_runs_only_the_same_code(self):
        for started in ("import lab", "from lab import engine"):
            with self.subTest(started):
                right = self.program(f"{started}\nprint('ran')", runtime.LOADED)
                self.assertEqual((right.returncode, right.stdout.strip()), (0, "ran"), right.stderr)
                self.change("lab/panel.py")
                wrong = self.program(f"{started}\nprint('ran')", runtime.LOADED)
                self.assertEqual(wrong.returncode, runtime.CHILD_REFUSED, wrong.stderr)
                self.assertIn("restart_needed", wrong.stdout)
                self.assertNotIn("ran", wrong.stdout)
                self.assertEqual(wrong.stderr, "")
                shutil.copyfile(ROOT / "lab/panel.py", self.copy / "lab/panel.py")


class Drift(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name).resolve() / "state"
        environment = mock.patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.state)})
        environment.start()
        self.addCleanup(environment.stop)

    def drifted(self):
        return mock.patch.object(runtime, "measure", lambda root=None: "0" * 64)

    def test_nothing_is_started_approved_or_run_and_reading_stays(self):
        with self.drifted():
            for action in ("framing", "approve", "order", "study", "split-dataset", "discovery", "engineering", "trial-study"):
                with self.subTest(action), self.assertRaises(server.ToolError) as refused:
                    server.operation(action)
                self.assertEqual(described(refused.exception.__cause__)["code"], "restart_needed")
            self.state.mkdir(parents=True, exist_ok=True)
            (self.state / "journal.sqlite3").touch()
            with self.assertRaisesRegex(server.ToolError, "Close Claude"):
                server.jarvis_freeze_training("0" * 32)
            self.assertTrue(server.operation("list-datasets", bundled_only=True)["datasets"])
        self.assertTrue(server.operation("list-datasets", bundled_only=True)["datasets"])

    def test_no_research_job_starts_with_changed_files_and_status_stays(self):
        with self.drifted():
            refused = jobs.start(self.state, "a", "an objective", 1)
            self.assertEqual(refused["error"]["code"], "restart_needed", refused)
            self.assertIsNone(jobs.status(self.state)["error"])
        self.assertEqual(jobs.status(self.state)["jobs"], [])

    def test_a_running_job_takes_no_proposal_and_no_resume_and_can_still_be_stopped(self):
        stub = Stub(self.state)
        job = jobs.start(self.state, "a", "an objective", 2, evaluator=stub)["job"]["job_id"]

        def propose(operation):
            return jobs.propose(self.state, operation, job, "h", "$volume", evaluator=stub)

        def control(operation, action):
            return jobs.control(self.state, operation, job, action, evaluator=stub)
        self.assertIsNone(control("b", "pause")["error"])
        with self.drifted():
            self.assertEqual(control("c", "resume")["error"]["code"], "restart_needed")
        self.assertIsNone(control("d", "resume")["error"])
        with self.drifted():
            self.assertEqual(propose("e")["error"]["code"], "restart_needed")
            self.assertEqual(stub.calls(), [])
            self.assertIsNone(control("f", "stop")["error"])

    def test_a_worker_with_changed_files_takes_no_job(self):
        records = mock.Mock()
        with self.drifted(), self.assertRaisesRegex(SystemExit, "Close Claude"):
            worker.work(records, sys.executable, once=True)
        self.assertEqual(records.mock_calls, [])
        records.next_job.return_value = None
        worker.work(records, sys.executable, once=True)
        records.next_job.assert_called_once_with()

    def test_a_calculation_program_with_other_code_is_told_as_such(self):
        with mock.patch.object(runtime, "LOADED", "0" * 64), self.assertRaises(lab.LabError) as refused:
            lab.child([sys.executable, "-B", "-c", "import lab"], self.state / "work", 60)
        self.assertEqual(refused.exception.code, "restart_needed")
        found = lab.child([sys.executable, "-B", "-c", "import lab\nprint('{}')"], self.state / "work", 60)
        self.assertEqual(found, {})


class Settings(Installed):
    """What a read of the memory settings says about the program that answers."""

    def read(self, **environment):
        with mock.patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.temporary / "state"), **environment}):
            return server.jarvis_memory_settings()

    def test_the_answer_names_version_code_and_private_methods(self):
        found = self.read()
        self.assertEqual(found["running"], {"version": "0.8.5",
                                            "runtime": {"inventory": "jarvis-runtime/1", "sha256": runtime.LOADED, "status": "current"},
                                            "private_methods": {"status": "absent", "catalog_sha256": None, "usable": 0, "refused": 0}})
        self.assertRegex(found["running"]["runtime"]["sha256"], "^[0-9a-f]{64}$")

    def test_a_pin_without_a_usable_folder_shows_no_catalog(self):
        found = self.read(JARVIS_PRIVATE_METHODS=str(self.temporary / f"{SECRET}_nowhere"), JARVIS_PRIVATE_METHODS_SHA256="a" * 64)
        self.assertEqual(found["running"]["private_methods"], {"status": "invalid", "catalog_sha256": None, "usable": 0, "refused": 0})
        self.assertNotIn(SECRET, json.dumps(found))
        self.assertEqual(found["running"]["runtime"]["sha256"], runtime.LOADED)

    def test_reading_changes_nothing(self):
        def files():
            return {path: path.read_bytes() for path in (self.temporary / "state").rglob("*") if path.is_file()}
        self.read()
        before = files()
        self.read()
        self.assertEqual(files(), before)

    def test_setting_a_mode_answers_as_before(self):
        with mock.patch.dict(os.environ, {"JARVIS_STATE_DIR": str(self.temporary / "state")}):
            found = server.jarvis_memory_settings("temporary", "op-1")
        self.assertNotIn("running", found)


class PrivateState(Private):
    """The private part of the identity, with an invented method."""

    def running(self):
        found = server.jarvis_memory_settings()["running"]
        self.assertNotIn(str(self.top), json.dumps(found))
        self.assertNotIn("made", json.dumps(found))
        self.assertFalse(self.canary.exists())  # The code of the method did not run.
        return found

    def test_usable_refused_and_partly_usable(self):
        catalog = self.write()
        self.use(catalog)
        self.assertEqual(self.running()["private_methods"], {"status": "fully_usable", "catalog_sha256": fingerprint(catalog), "usable": 1, "refused": 0})
        other = {**ENTRY, "id": "other", "implementations": ["1" * 64], "recipe": {"file": "other.json", "sha256": "1" * 64}}
        catalog = self.write(entries={"other": other})  # Its files are not there.
        self.use(catalog)
        self.assertEqual(self.running()["private_methods"], {"status": "partially_usable", "catalog_sha256": fingerprint(catalog), "usable": 1, "refused": 1})

    def test_only_the_private_part_follows_the_private_folder(self):
        before = self.running()
        self.assertEqual(before["private_methods"]["status"], "absent")
        catalog = self.write()
        self.use(catalog)
        first = self.running()
        catalog = self.write(code=self.code + "\n# another version\n")
        self.use(catalog)
        second = self.running()
        self.assertNotEqual(first["private_methods"]["catalog_sha256"], second["private_methods"]["catalog_sha256"])
        self.assertEqual(before["runtime"], first["runtime"])
        self.assertEqual(before["runtime"], second["runtime"])


if __name__ == "__main__":
    unittest.main()

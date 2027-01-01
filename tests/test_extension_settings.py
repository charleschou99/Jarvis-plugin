"""The settings of the packaged Claude extension, from the form that a person fills in to the running server."""
import asyncio
from contextlib import chdir
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from zipfile import ZipFile

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]
from kit import extension, methods
from lab import engine

MANIFEST = json.loads((ROOT / "clients/claude/manifest.json").read_text(encoding="utf-8"))
EMPTY = {"left out": lambda name: None, "empty": lambda name: "", "blank": lambda name: "  ", "placeholder": lambda name: "${user_config.%s}" % name}


class Case(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory(prefix="jarvis ünï 数据 ", ignore_cleanup_errors=True)
        self.addCleanup(held.cleanup)
        self.folder = Path(held.name).resolve()
        self.home, self.state = self.folder / "home", self.folder / "my records"
        self.home.mkdir()
        self.state.mkdir()

    def research(self):
        """Research data whose store counts as prepared, so a job can start without Qlib. Nothing can be calculated."""
        data = self.folder / "research data"
        (data / engine.STORE).mkdir(parents=True)
        for name, content in {**dict.fromkeys(engine.TRAINING, "x"), f"{engine.STORE}/a": "x", "manifest.json": '{"evidence": "synthetic"}'}.items():
            (data / name).write_text(content, encoding="utf-8")
        (data / engine.STORE_RECORD).write_text(json.dumps({"panel_sha256": engine.file_digest(data / engine.TRAINING[0]), "store_sha256": engine.tree_digest(data / engine.STORE)}), encoding="utf-8")
        return data

    def datasets(self, content="{}"):
        path = self.folder / "my datasets.json"
        path.write_text(content, encoding="utf-8")
        return path


class Values(Case):
    """``apply`` alone, in an environment of its own."""

    def apply(self, computer=None, **settings):
        environment = {"USERPROFILE": str(self.home), "HOME": str(self.home), **(computer or {}), **{extension.PREFIX + name.upper(): str(value) for name, value in settings.items()}}
        with mock.patch.dict(os.environ, environment, clear=True):
            extension.apply()
            return {name: value for name, value in os.environ.items() if name.startswith("JARVIS_")}

    def refused(self, title, *parts, computer=None, **settings):
        with self.assertRaises(SystemExit) as found:
            self.apply(computer, **settings)
        message = str(found.exception)
        self.assertIn(f"- {title}: ", message)
        self.assertIn("extension in Claude", message)
        for part in parts:
            self.assertIn(part, message)
        return message

    def test_the_manifest_declares_exactly_these_settings(self):
        self.assertEqual(MANIFEST["manifest_version"], "0.4")  # The first one with servers of the type uv.
        form = MANIFEST["user_config"]
        self.assertEqual(list(form), list(extension.SETTINGS))
        self.assertEqual({name: field["title"] for name, field in form.items()}, {name: title for name, (title, _, _) in extension.SETTINGS.items()})
        self.assertEqual({name: field["type"] for name, field in form.items()},
                         {name: {"name": "string", "digest": "string", "folder": "directory", "register": "directory"}.get(kind, "file") for name, (_, _, kind) in extension.SETTINGS.items()})
        for name, field in form.items():
            self.assertEqual((field["required"], "default" in field), (False, False), name)
            self.assertLess(len(field["description"]), 220, name)
        self.assertEqual(MANIFEST["server"]["mcp_config"]["env"], {extension.PREFIX + name.upper(): "${user_config.%s}" % name for name in form})

    def test_filled(self):
        data, datasets = self.research(), self.datasets()
        found = self.apply(state_dir=self.state, owner=" ana ", workspace="macro", research_data=data, research_python=sys.executable, datasets_file=datasets)
        self.assertEqual(found, {"JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": "ana", "JARVIS_WORKSPACE": "macro", "JARVIS_RESEARCH_DATA": str(data),
                                 "JARVIS_RESEARCH_PYTHON": str(Path(sys.executable)), "JARVIS_DATASETS_FILE": str(datasets)})
        self.assertEqual(self.apply(state_dir="~"), {"JARVIS_STATE_DIR": str(self.home)})

    def test_independent_history_uses_two_distinct_files_outside_the_record_folder(self):
        active = self.folder / extension.REGISTER
        checkpoint = self.folder / "witness.db"
        checkpoint.touch()
        fields = dict(state_dir=self.state, shared_register=self.folder)
        self.refused("Independent history checkpoint", "enrolled register", history_checkpoint=checkpoint, **fields)
        active.touch()
        self.refused("Independent history checkpoint", "separate", history_checkpoint=active, **fields)
        inside = self.state / "inside.db"
        inside.touch()
        self.refused("Independent history checkpoint", "outside", history_checkpoint=inside, **fields)
        self.assertEqual(self.apply(history_checkpoint=checkpoint, **fields)["JARVIS_EXPOSURE_AUTHORITY"], str(checkpoint))

    def test_the_shared_register_is_a_file_in_the_chosen_folder(self):
        there = str(self.state / extension.REGISTER)
        for computer, settings in (({}, {"state_dir": self.state}), ({"JARVIS_STATE_DIR": str(self.state)}, {}), ({"JARVIS_STATE_DIR": str(self.folder)}, {})):
            with self.subTest(settings, computer=computer):
                self.refused("Shared register of looks", "Choose one outside", computer=computer, shared_register=self.state, **settings)
        self.assertEqual(self.apply(shared_register=self.state), {"JARVIS_EXPOSURE_FILE": there})
        self.assertFalse(Path(there).exists())
        self.assertEqual(self.apply({"JARVIS_EXPOSURE_FILE": there}, shared_register=self.state), {"JARVIS_EXPOSURE_FILE": there})
        self.refused("Shared register of looks", "JARVIS_EXPOSURE_FILE", "another value", computer={"JARVIS_EXPOSURE_FILE": str(self.folder / "other.sqlite3")}, shared_register=self.state)
        self.refused("Shared register of looks", "does not exist", shared_register=self.folder / "missing")

    def test_an_empty_setting_changes_nothing(self):
        computers = {}, {"JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": "ana"}, {"JARVIS_STATE_DIR": "", "JARVIS_PRINCIPAL": "", "JARVIS_CLIENT": "${user_config.owner}"}
        for label, value in EMPTY.items():
            settings = {name: value(name) for name in extension.SETTINGS if value(name) is not None}
            for computer in computers:
                with self.subTest(label, computer=computer):
                    self.assertEqual(self.apply(computer, **settings), computer)

    def test_wrong_private_methods_do_not_stop_jarvis(self):
        missing = str(self.folder / "missing")
        found = self.apply(private_methods=missing, private_methods_sha256="latest")
        self.assertEqual(found, {methods.FOLDER_ENV: missing, methods.PIN_ENV: "latest"})
        with mock.patch.dict(os.environ, found):
            self.assertIn("no SHA-256", methods.private().problem)

    def test_a_wrong_value_names_the_setting(self):
        missing, file, own = self.folder / "missing", self.datasets(), Path.cwd()
        for settings, parts in (
                ({"state_dir": "records"}, ("Folder of the records", "full path")), ({"state_dir": f'"{self.state}"'}, ("Folder of the records", "quotation marks")),
                ({"state_dir": "."}, ("Folder of the records", "full path")), ({"state_dir": missing}, ("Folder of the records", "does not exist")),
                ({"state_dir": file}, ("Folder of the records", "does not exist")), ({"state_dir": "x${user_config.state_dir}"}, ("Folder of the records", "full path")),
                ({"owner": "Ana"}, ("Owner", "lowercase")), ({"owner": "ana maria"}, ("Owner", "lowercase")), ({"workspace": "../x"}, ("Workspace", "lowercase")),
                ({"research_data": missing}, ("Research data", "does not exist")), ({"research_data": self.state}, ("Research data", "manifest.json")),
                ({"research_python": self.state}, ("Python for the calculation", "does not exist")), ({"datasets_file": self.state}, ("List of datasets", "does not exist"))):
            with self.subTest(settings):
                self.refused(*parts, **settings)
        self.assertFalse(missing.exists())
        self.assertEqual(Path.cwd(), own)
        for content in ("date,price\n2020-01-01,1\n", "[]", "{", '{"a": NaN}', '{"a": ' + "[" * 100_000):
            with self.subTest(content[:20]):
                self.refused("List of datasets", "not the data itself", datasets_file=self.datasets(content))
        self.assertIn("JARVIS_DATASETS_FILE", self.apply(datasets_file=self.datasets("\ufeff {}")))

    def test_all_wrong_values_come_in_one_message_and_nothing_is_set(self):
        with mock.patch.dict(os.environ, {extension.PREFIX + "STATE_DIR": str(self.state), extension.PREFIX + "OWNER": "Ana", extension.PREFIX + "WORKSPACE": "A b"}, clear=True):
            with self.assertRaises(SystemExit) as found:
                extension.apply()
            self.assertEqual([name for name in os.environ if name.startswith("JARVIS_")], [])
        self.assertEqual(str(found.exception).count("\n- "), 2)

    def test_a_different_value_of_the_computer_stops_the_start(self):
        other = self.folder / "other"
        other.mkdir()
        data = self.research()
        for computer, settings, title in (
                ({"JARVIS_STATE_DIR": str(other)}, {"state_dir": self.state}, "Folder of the records"), ({"JARVIS_STATE_DIR": "relative"}, {"state_dir": self.state}, "Folder of the records"),
                ({"JARVIS_PRINCIPAL": "ben"}, {"owner": "ana"}, "Owner"), ({"JARVIS_WORKSPACE": "x"}, {"workspace": "y"}, "Workspace"),
                ({"JARVIS_RESEARCH_DATA": str(other)}, {"research_data": data}, "Research data"),
                ({"JARVIS_RESEARCH_PYTHON": str(other)}, {"research_python": sys.executable}, "Python for the calculation"),
                ({"JARVIS_DATASETS_FILE": str(other / "a.json")}, {"datasets_file": self.datasets()}, "List of datasets")):
            with self.subTest(title):
                self.refused(title, next(iter(computer)), "another value", computer=computer, **settings)

    def test_the_same_value_in_another_spelling_is_no_conflict(self):
        spelled = str(self.state / ".." / self.state.name) + os.sep
        self.assertEqual(self.apply({"JARVIS_STATE_DIR": spelled, "JARVIS_PRINCIPAL": "ana"}, state_dir=self.state, owner="ana"), {"JARVIS_STATE_DIR": spelled, "JARVIS_PRINCIPAL": "ana"})
        # An empty variable of the computer names nothing.
        self.assertEqual(self.apply({"JARVIS_STATE_DIR": "", "JARVIS_PRINCIPAL": ""}, state_dir=self.state, owner="ana"), {"JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": "ana"})
        program = str(Path(sys.executable).parent / "." / ".." / Path(sys.executable).parent.name / Path(sys.executable).name)
        self.assertEqual(self.apply({"JARVIS_RESEARCH_PYTHON": program}, research_python=sys.executable), {"JARVIS_RESEARCH_PYTHON": program})
        missing = str(self.folder / "missing")
        self.refused("Folder of the records", "does not exist", computer={"JARVIS_STATE_DIR": missing}, state_dir=missing)

    def test_two_names_of_one_place(self):
        path, other = self.datasets(), self.folder / "other name.json"
        os.link(path, other)
        self.assertEqual(self.apply({"JARVIS_DATASETS_FILE": str(other)}, datasets_file=path), {"JARVIS_DATASETS_FILE": str(other)})
        # Two Python environments can share one program file and still have different packages.
        self.refused("Python for the calculation", "another value", computer={"JARVIS_RESEARCH_PYTHON": str(other)}, research_python=path)
        # Jarvis refuses a relative folder of the computer later, so it is never the same.
        with chdir(self.folder):
            self.refused("Folder of the records", "another value", computer={"JARVIS_STATE_DIR": self.state.name}, state_dir=self.state)

    def test_large_data_chosen_as_the_list_is_not_read(self):
        path = self.datasets("date,price\n")
        with mock.patch.object(extension.store, "read", side_effect=AssertionError("read as a whole")):
            self.refused("List of datasets", "not the data itself", datasets_file=path)

    def test_under_an_access_policy_only_the_computer_counts(self):
        policy = {"JARVIS_POLICY_FILE": "", "JARVIS_PRINCIPAL": "user:Ana"}
        self.refused("Owner", "access policy", computer=policy, owner="ben")
        self.refused("Workspace", "access policy", computer=policy, workspace="macro")
        self.refused("Folder of the records", "access policy", computer=policy, state_dir=self.state)
        self.assertEqual(self.apply(policy, owner="user:Ana"), policy)


class Extension(Case):
    """The unpacked bundle, started as Claude Desktop starts it, with another Python in place of uv."""

    @classmethod
    def setUpClass(cls):
        held = tempfile.TemporaryDirectory(prefix="jarvis extension é ", ignore_cleanup_errors=True)
        cls.addClassCleanup(held.cleanup)
        spec = importlib.util.spec_from_file_location("jarvis_claude_bundle", ROOT / "clients/claude/build_bundle.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        cls.unpacked = Path(held.name) / "unpacked"
        with ZipFile(builder.build(Path(held.name) / "test.mcpb")) as archive:
            archive.extractall(cls.unpacked)

    def launch(self, value, computer=None):
        """(arguments, environment). ``value`` gives what the app puts in place of a setting, None for no variable at all."""
        manifest = json.loads((self.unpacked / "manifest.json").read_text(encoding="utf-8"))
        config = manifest["server"]["mcp_config"]
        self.assertEqual(config["args"], ["run", "--directory", "${__dirname}", "server.py"])
        environment = {name: text for name, text in os.environ.items() if not name.startswith("JARVIS_")}
        environment |= {"USERPROFILE": str(self.home), "HOME": str(self.home), "PYTHONDONTWRITEBYTECODE": "1", **(computer or {})}
        for variable, text in config["env"].items():
            name = text.removeprefix("${user_config.").removesuffix("}")
            self.assertIn(name, manifest["user_config"])
            if (given := value(name)) is not None:
                environment[variable] = str(given)
        return ["-B", "server.py"], environment

    def server(self, value, computer=None):
        arguments, environment = self.launch(value, computer)
        return Client(stdio_client(StdioServerParameters(command=sys.executable, args=arguments, env=environment, cwd=str(self.unpacked))))

    @staticmethod
    async def call(client, name, **arguments):
        found = await client.call_tool(name, arguments)
        if found.is_error:
            raise AssertionError(found.content[0].text)
        return found.structured_content or json.loads(found.content[0].text)

    def files(self):
        return {path.relative_to(self.unpacked).as_posix() for path in self.unpacked.rglob("*")}

    async def shown(self, client):
        found = await self.call(client, "jarvis_memory_settings")
        return found["binding"], found["note"]

    def test_filled(self):
        data = self.research()
        path = self.datasets(json.dumps({"mine": {"kind": "observations", "path": "mine.csv", "source": "test", "version": "1", "sha256": "0" * 64}}))
        settings = {"state_dir": self.state, "owner": "ana", "workspace": "macro", "research_data": data, "research_python": sys.executable, "datasets_file": path}
        before = self.files()

        async def walk():
            async with self.server(settings.get) as claude:
                binding, note = await self.shown(claude)
                self.assertEqual(binding, {"owner": "ana", "workspace": "macro"})
                self.assertIn(f"in the folder {self.state}.", note)
                await self.call(claude, "jarvis_remember", operation_id="1", kind="preference", key="volatility", value="S&P 500")
                self.assertIn("mine", json.dumps(await self.call(claude, "jarvis_list_datasets")))
                # Without both research settings the answer is engine_unavailable.
                self.assertIsNone((await self.call(claude, "jarvis_start_research", operation_id="2", objective="x", max_attempts=2))["error"])
            # ChatGPT gets the same values as variables, from the same folder.
            plain = {"JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": "ana", "JARVIS_WORKSPACE": "macro"}
            async with self.server(lambda name: None, plain) as chatgpt:
                self.assertEqual([item["value"] for item in (await self.call(chatgpt, "jarvis_list_preferences"))["preferences"]], ["S&P 500"])
                self.assertEqual(len((await self.call(chatgpt, "jarvis_research_status"))["jobs"]), 1)
        asyncio.run(walk())
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(self.files(), before)

    def test_empty_settings_use_the_records_of_an_earlier_installation(self):
        before = self.files()

        async def walk():
            async with self.server(lambda name: None) as earlier:
                await self.call(earlier, "jarvis_remember", operation_id="1", kind="preference", key="a", value="kept")
            for label, value in EMPTY.items():
                with self.subTest(label):
                    async with self.server(value) as claude:
                        binding, note = await self.shown(claude)
                        self.assertEqual(binding, {"owner": "local", "workspace": "default"})
                        self.assertIn(f"in the folder {self.home / '.jarvis-plugin'}.", note)
                        self.assertEqual([item["value"] for item in (await self.call(claude, "jarvis_list_preferences"))["preferences"]], ["kept"])
                        await self.call(claude, "jarvis_list_datasets")
        asyncio.run(walk())
        self.assertEqual([path.name for path in self.home.iterdir()], [".jarvis-plugin"])
        self.assertEqual(self.files(), before)

    def test_empty_settings_keep_the_variables_of_the_computer(self):
        async def walk():
            for value in EMPTY.values():
                async with self.server(value, {"JARVIS_STATE_DIR": str(self.state), "JARVIS_PRINCIPAL": "ana"}) as claude:
                    binding, note = await self.shown(claude)
                    self.assertEqual(binding, {"owner": "ana", "workspace": "default"})
                    self.assertIn(f"in the folder {self.state}.", note)
        asyncio.run(walk())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_a_wrong_setting_stops_the_start_with_one_message(self):
        for settings, computer, title in (({"state_dir": self.folder / "missing"}, {}, "Folder of the records"), ({"owner": "Ana"}, {}, "Owner"),
                                          ({"state_dir": self.state}, {"JARVIS_STATE_DIR": str(self.home)}, "Folder of the records")):
            with self.subTest(settings):
                arguments, environment = self.launch(settings.get, computer)
                done = subprocess.run([sys.executable, *arguments], cwd=self.unpacked, env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
                message = done.stderr.decode("utf-8", "replace")
                self.assertEqual((done.returncode, done.stdout), (1, b""), message)
                self.assertTrue(message.startswith("Jarvis cannot start."), message)
                self.assertIn(f"- {title}: ", message)
                self.assertNotIn("Traceback", message)
        self.assertEqual((list(self.home.iterdir()), list(self.state.iterdir()), (self.folder / "missing").exists()), ([], [], False))

    def test_the_settings_are_applied_before_other_modules_are_imported(self):
        lines = (self.unpacked / "server.py").read_text(encoding="utf-8").splitlines()
        first = next(number for number, line in enumerate(lines) if line.startswith("extension.apply()"))
        self.assertEqual([line for line in lines[:first] if line.startswith(("from daily", "from graph", "from kit", "from lab", "from mcp"))], ["from kit import extension"])


if __name__ == "__main__":
    unittest.main()

"""The read-only configuration command, through the real server program."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
KEY = "sk-configuration-probe"


def show(root, state, **extra):
    env = {name: value for name, value in os.environ.items() if not name.startswith("JARVIS_")}
    env.update(JARVIS_STATE_DIR=str(state), JARVIS_MODEL="gpt-5-2025-08-07", JARVIS_API_KEY=KEY, **extra)
    done = subprocess.run([sys.executable, "-B", str(root / "server.py"), "configuration"], env=env, capture_output=True,
                          encoding="utf-8", timeout=60)
    return done


class ConfigurationCommandTests(unittest.TestCase):
    def test_it_shows_both_configurations_and_changes_nothing(self):
        with TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            done = show(ROOT, state)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertFalse(state.exists())
        self.assertNotIn(KEY, done.stdout)
        found = json.loads(done.stdout)
        self.assertEqual(found["discovery"]["unknown"], ["routing", "fallback", "sampling"])
        client = found["chat_client"]
        for part in ("model", "model_revision", "system_prompts", "client", "client_version"):
            self.assertIn(part, client["unknown"])
        self.assertEqual(len(client["parts"]["tools"]["items"]), 63)
        self.assertEqual(client["parts"]["server_instructions"]["state"], "known")
        self.assertFalse(client["can_qualify"])

    def test_a_changed_tool_description_and_instruction_are_named(self):
        with TemporaryDirectory() as folder:
            copy = Path(folder) / "plugin"
            shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "var", ".env", "__pycache__", "tests"))
            before = json.loads(show(copy, Path(folder) / "state").stdout)["chat_client"]
            source = (copy / "server.py").read_text(encoding="utf-8")
            changed = source.replace("Read prior study findings and", "Read prior study finding and").replace(
                "Treat synthetic studies as demonstrations.", "Treat synthetic studies as demonstration.")
            (copy / "server.py").write_text(changed, encoding="utf-8")
            after = json.loads(show(copy, Path(folder) / "state").stdout)["chat_client"]
        self.assertNotEqual(before["sha256"], after["sha256"])
        differs = [name for name in before["parts"] if before["parts"][name] != after["parts"][name]]
        self.assertEqual(differs, ["tools", "server_instructions"])
        one, two = (found["parts"]["tools"]["items"] for found in (before, after))
        self.assertEqual([name for name in one if one[name] != two[name]], ["jarvis_recall"])


if __name__ == "__main__":
    unittest.main()

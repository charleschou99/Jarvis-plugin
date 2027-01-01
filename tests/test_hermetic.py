"""The suite gives the same result whatever this machine has configured for Jarvis."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

# Everything a host can set for Jarvis, access policy included. test_every_host_setting_is_cleared keeps this complete.
HOST = ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR", "JARVIS_EXPOSURE_FILE", "JARVIS_EXPOSURE_AUTHORITY", "JARVIS_POLICY_FILE", "JARVIS_POLICY_SIGNERS",
        "JARVIS_PRINCIPAL", "JARVIS_SERVICE", "JARVIS_DESK", "JARVIS_PURPOSE", "JARVIS_WORKSPACE", "JARVIS_WORKSPACE_DATA_CLASS",
        "JARVIS_DESTINATION", "JARVIS_EXPORT_DESTINATION", "JARVIS_DECISIONS_DIR", "JARVIS_EXPORT_DIR",
        "JARVIS_IMPORT_DIR", "JARVIS_APPROVED_BUILD", "JARVIS_LIMITS_FILE", "JARVIS_ALERT_DIR",
        "JARVIS_PRIVATE_METHODS", "JARVIS_PRIVATE_METHODS_SHA256", "JARVIS_PORTABLE_LATEST", "JARVIS_HISTORY_ANCHOR")
# Discovery imports every module before it runs a test, so this also covers the rest of the suite.
for _name in HOST:
    os.environ.pop(_name, None)

HERE = Path(__file__).resolve().parent
# Each of these read the researcher's own dataset file before.
READERS = ("test_bundle.py", "test_software_ab.py")


class Hermetic(unittest.TestCase):
    def test_a_poisoned_environment_changes_nothing(self):
        env = {**os.environ, "JARVIS_DATASETS_FILE": str(HERE / "no-such-datasets.json"), "JARVIS_STATE_DIR": str(HERE / "no-such-state"),
               "JARVIS_EXPOSURE_FILE": str(HERE / "no-such-register.sqlite3")}
        for name in READERS:
            with self.subTest(name):
                run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", str(HERE), "-p", name],
                                     cwd=HERE.parent, env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr[-1500:])
        self.assertFalse((HERE / "no-such-state").exists())
        self.assertFalse((HERE / "no-such-register.sqlite3").exists())

    def test_a_policy_on_this_machine_changes_nothing(self):
        """The whole suite is loaded, as in a normal run, and one file of it runs."""
        env = {**os.environ, **{name: str(HERE / "no-such-policy") for name in HOST}}
        run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", str(HERE), "-k", "test_software_ab."],
                             cwd=HERE.parent, env=env, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr[-1500:])
        self.assertNotIn("Ran 0 tests", run.stderr)
        self.assertFalse((HERE / "no-such-policy").exists())

    def test_every_host_setting_is_cleared(self):
        from kit.gate import HOST_NAMES
        self.assertEqual(set(HOST), set(HOST_NAMES) - {"PATH"})

    def test_a_settings_file_cannot_change_the_selected_history_marker(self):
        from unittest.mock import patch
        from kit.gate import host_settings
        name = "JARVIS_PORTABLE_LATEST"
        with patch.dict(os.environ):
            for previous in (None, "selected"):
                if previous is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = previous
                with host_settings():
                    os.environ[name] = "from-file"
                self.assertEqual(os.environ.get(name), previous)


if __name__ == "__main__":
    unittest.main()

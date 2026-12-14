"""The Claude bundle is the builder allowlist, unpacked away from the checkout."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {
    "kit/engineering.py", "kit/recipe_review.py",
    "run.py", "demo.py", "demo_factories.py", "export.py", "kit/lesson_experiment.py", "kit/lessons.py",
    "kit/safe_export.py", "kit/trace_tools.py", "kit/trials.py", "examples/index-events.csv",
    "examples/range-gap-request.json", "examples/trial-holdout-events.csv", "examples/trial-holdout-packet.json",
    "examples/trial-holdout-request.json",
}
DEV_ROOTS = {"behavior_tests", "benchmark", "demo", "demos", "dev", "docs", "factories", "tests"}
SNAPSHOTS = """
import os, sys
from pathlib import Path
os.environ.pop("JARVIS_DATASETS_FILE", None)
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
import kit.datasets as datasets
assert Path(datasets.__file__).resolve().parent.parent == root, "kit imported from outside the artifact"
catalog = datasets.registry(root)
assert set(catalog) == set(datasets.EXAMPLES), "registry drifted"
for name in datasets.EXAMPLES:
    assert catalog[name]["path"].resolve().parent == root / "examples", "snapshot escaped"
    datasets.snapshot(catalog, name)
print(len(datasets.EXAMPLES))
"""


class BundleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("jarvis_claude_bundle", ROOT / "clients/claude/build_bundle.py")
        cls.builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.builder)
        cls.tracked = ROOT / "clients/claude/jarvis.mcpb"
        cls.stamp = cls.tracked.stat().st_mtime_ns
        cls.temp = TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        folder = Path(cls.temp.name)
        cls.one, cls.two = folder / "one.mcpb", folder / "two.mcpb"
        cls.builder.build(cls.one)
        cls.builder.build(cls.two)
        cls.unpacked = folder / "unpacked"
        with ZipFile(cls.one) as archive:
            cls.names = archive.namelist()
            archive.extractall(cls.unpacked)

    def test_archive_matches_the_allowlist(self):
        self.assertEqual(self.names, list(self.builder.ALLOW))
        self.assertEqual(self.one.read_bytes(), self.two.read_bytes())
        self.assertEqual(self.tracked.stat().st_mtime_ns, self.stamp)
        self.assertTrue(EXCLUDED.isdisjoint(self.names))
        self.assertFalse(any(name.split("/", 1)[0] in DEV_ROOTS for name in self.names))

    def test_every_registered_snapshot_in_the_artifact(self):
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH" and not key.startswith("JARVIS_")}
        env["JARVIS_DATASETS_FILE"] = str(ROOT / "missing-local-registry.json")
        done = subprocess.run([sys.executable, "-B", "-c", SNAPSHOTS, str(self.unpacked)],
                              cwd=self.unpacked, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        bundled = sum(name.startswith("examples/") and name.endswith(".csv") for name in self.names)
        self.assertEqual(done.stdout, f"{bundled}\n")

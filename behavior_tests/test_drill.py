"""The recovery drill, run on a bundle built from this checkout."""
import hashlib
import io
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(Path(__file__).resolve().parent), str(ROOT)]
from release import drill  # noqa: E402


class DrillTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(prefix="jarvis-drill-")
        self.addCleanup(folder.cleanup)
        self.bundle = Path(folder.name) / "jarvis.mcpb"
        code = f"import sys; sys.path.insert(0, 'clients/claude'); import build_bundle; build_bundle.build({str(self.bundle)!r})"
        subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, check=True)
        self.digest = hashlib.sha256(self.bundle.read_bytes()).hexdigest()

    def test_the_drill_passes_and_times_every_step(self):
        report = drill.practise(self.bundle, self.digest, {"restore the approved bundle by its digest": 600})
        self.assertTrue(report["passed"], report.get("problem"))
        self.assertEqual(len(report["steps"]), 10)
        self.assertTrue(all(step["seconds"] >= 0 for step in report["steps"]))
        self.assertEqual([step["step"] for step in report["steps"] if "limit" in step], ["restore the approved bundle by its digest"])

    def test_another_bundle_is_never_restored(self):
        report = drill.practise(self.bundle, "0" * 64)
        self.assertFalse(report["passed"])
        self.assertEqual(report["steps"], [])
        self.assertIn("Nothing was restored", report["problem"])
        self.assertEqual(len(report["problem"].splitlines()), 1)

    def test_a_bundle_that_cannot_be_used_gets_one_plain_sentence(self):
        whole = self.bundle.read_bytes()
        empty = io.BytesIO()
        with ZipFile(empty, "w") as archive:
            archive.writestr("readme.txt", "x")
        # A zip whose entries are damaged still opens. Only unpacking finds it.
        for name, content, said in (("cut", whole[:len(whole) // 2], "cannot be unpacked"), ("text", b"not a zip", "cannot be unpacked"),
                                    ("damaged", whole[:200] + bytes(4000) + whole[4200:], "cannot be unpacked"), ("other", empty.getvalue(), "is no Jarvis bundle"),
                                    ("absent", None, "cannot be read")):
            with self.subTest(name):
                bundle = self.bundle.with_name(name)
                if content is not None:
                    bundle.write_bytes(content)
                report = drill.practise(bundle, hashlib.sha256(content or b"").hexdigest())
                self.assertEqual((report["passed"], report["steps"]), (False, []))
                self.assertIn(said, report["problem"])
                self.assertNotIn("Traceback", report["problem"])
                self.assertEqual(len(report["problem"].splitlines()), 1)


if __name__ == "__main__":
    unittest.main()

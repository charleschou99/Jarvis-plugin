"""Exercise a separately installed, benchmark-free market recipe that has been added to the catalog."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

os.environ.pop("JARVIS_EXPOSURE_FILE", None)  # The machine's own register must not be touched.

ROOT = Path(__file__).resolve().parents[1]


class GenericRecipeIntegration(unittest.TestCase):
    def test_generic_spread_recipe_and_verified_view(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("kit", "recipes", "profiles", "examples", "daily", "graph", "lab", "ui_assets", "skills"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy2(ROOT / "factories.json", root)
            for path in ROOT.glob("*.py"):
                shutil.copy2(path, root)
            script = root / "check_spread.py"
            shutil.copy2(ROOT / "tests" / "fixtures" / "spread_recipe_case.py", script)
            env = {**os.environ, "PYTHONPATH": str(root)}
            completed = subprocess.run([sys.executable, str(script)], cwd=root, env=env,
                                       capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()

"""Exercise a separately installed, benchmark-free generic recipe."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class GenericRecipeIntegration(unittest.TestCase):
    def test_generic_warehouse_recipe_and_verified_view(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("kit", "recipes", "profiles", "examples", "daily", "ui_assets", "skills"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copy2(ROOT / "factories.json", root)
            for path in ROOT.glob("*.py"):
                shutil.copy2(path, root)
            script = root / "check_warehouse.py"
            shutil.copy2(ROOT / "tests" / "fixtures" / "warehouse_recipe_case.py", script)
            env = {**os.environ, "PYTHONPATH": str(root)}
            completed = subprocess.run([sys.executable, str(script)], cwd=root, env=env,
                                       capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(completed.returncode, 0, completed.stderr)


if __name__ == "__main__":
    unittest.main()

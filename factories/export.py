"""Export a runnable starter without copying the desk's local state or credentials."""
import argparse
from pathlib import Path
import shutil
import tempfile

ROOT = Path(__file__).resolve().parent


def export(destination):
    dest = Path(destination).resolve()
    if dest.exists() or dest.is_relative_to(ROOT):
        raise ValueError("Choose a new destination outside the source directory.")
    # Keep state folders, local environments and extra files outside the starter.
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        draft = Path(temp) / "factories"
        draft.mkdir()
        for name in ("README.md", "HARNESS-TRIALS.md", ".gitignore", ".env.example", "requirements-live.txt", "run.py",
                     "demo_factories.py", "export.py", "factories.json"):
            shutil.copyfile(ROOT / name, draft / name)
        for directory, suffixes in (("kit", {".py"}), ("recipes", {".py", ".json"}), ("tests", {".py"}),
                                    ("profiles", {".json"}), ("examples", {".json", ".csv"})):
            (draft / directory).mkdir()
            for path in (ROOT / directory).iterdir():
                if path.is_file() and not path.is_symlink() and path.suffix in suffixes:
                    shutil.copyfile(path, draft / directory / path.name)
        for path in (ROOT / ".agents/skills").glob("*/SKILL.md"):
            target = draft / path.relative_to(ROOT)
            target.parent.mkdir(parents=True)
            shutil.copyfile(path, target)
        draft.rename(dest)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    try:
        print(export(parser.parse_args().destination))
    except (ValueError, OSError) as error:
        parser.exit(1, str(error) + "\n")

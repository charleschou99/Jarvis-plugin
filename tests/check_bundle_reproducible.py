"""Build the Claude extension again and require the same SHA-256 as the first build.

Run after `python clients/claude/build_bundle.py`. Prints the checksum a
maintainer attaches to the release.
"""
import hashlib
import importlib.util
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    built = ROOT / "clients/claude/jarvis.mcpb"
    if not built.is_file():
        sys.exit("Build the bundle first: python clients/claude/build_bundle.py")
    spec = importlib.util.spec_from_file_location("jarvis_claude_bundle", ROOT / "clients/claude/build_bundle.py")
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    with TemporaryDirectory() as folder:
        again = builder.build(Path(folder) / "jarvis.mcpb")
        first, second = sha256(built), sha256(again)
    if first != second:
        sys.exit(f"Two builds from the same source differ: {first} and {second}")
    print(f"{first}  jarvis.mcpb")


if __name__ == "__main__":
    main()

"""Build the Claude extension from an exact runtime allowlist."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EPOCH = (1980, 1, 1, 0, 0, 0)
ALLOW = tuple(sorted((
    "factories.json", "manifest.json", "pyproject.toml", "review_http.py", "review_queue.py", "server.py",
    *(f"kit/{name}" for name in (
        "__init__.py", "approval.py", "calculations.py", "cli_output.py", "datasets.py", "engine.py",
        "model.py", "profiles.py", "research.py", "store.py",
        "study.py", "telemetry.py")),
    *(f"recipes/{name}" for name in (
        "__init__.py", "daily-range-gap.json", "daily_range_gap.py", "equity-events.json",
        "index-options.json", "paired_event_change.py")),
    *(f"profiles/{name}" for name in ("equity-events.json", "index-options.json")),
    *(f"examples/{name}" for name in (
        "discovery-replay.json", "equity-events-split.csv", "equity-request.json", "index-events-split.csv",
        "index-request.json", "ledger-split.csv", "marks-split.csv", "packet.json", "range-gap.csv")),
    *(f"review_assets/{name}" for name in ("katex-LICENSE", "katex.min.js", "review-math.js")),
    *(f"skills/{name}/SKILL.md" for name in (
        "analysis-recipe", "engineering", "idea-discovery", "jarvis-create-profile", "jarvis-create-topic",
        "jarvis-start", "outsmart", "research-framing", "study")),
)))


def member(arc):
    if arc == "pyproject.toml":
        manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
        lines = (ROOT / "server.py").read_text(encoding="utf-8").splitlines()
        start = lines.index("# /// script") + 1
        meta = "\n".join(line.removeprefix("#").removeprefix(" ") for line in lines[start:lines.index("# ///", start)])
        return f'[project]\nname = "jarvis"\nversion = "{manifest["version"]}"\n{meta}\n'.encode()
    base = HERE if arc == "manifest.json" else ROOT
    path = base / arc
    if path.is_symlink() or not path.resolve().is_relative_to(base.resolve()):
        raise ValueError(f"Refusing to bundle {arc}")
    return path.read_bytes()


def build(destination=None):
    destination = Path(destination) if destination else HERE / "jarvis.mcpb"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as scratch:
        staged = Path(scratch) / "bundle.mcpb"
        with ZipFile(staged, "w") as archive:
            for name in ALLOW:
                info = ZipInfo(name, EPOCH)
                info.create_system = 0
                info.external_attr = 0o644 << 16
                archive.writestr(info, member(name), compress_type=ZIP_DEFLATED, compresslevel=9)
        staged.replace(destination)
    return destination


if __name__ == "__main__":
    print(build())

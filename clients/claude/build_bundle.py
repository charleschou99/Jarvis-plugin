"""Build jarvis.mcpb from this plugin's MCP server and clean factory export."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def build():
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    server = ROOT / manifest["server"]["entry_point"]
    lines = server.read_text(encoding="utf-8").splitlines()
    start = lines.index("# /// script") + 1
    end = lines.index("# ///", start)
    # The uv host requires a project file. Use the server's own PEP 723 metadata.
    metadata = "\n".join(line.removeprefix("#").removeprefix(" ") for line in lines[start:end])
    project = f'[project]\nname = "jarvis"\nversion = "{manifest["version"]}"\n{metadata}\n'
    destination = HERE / "jarvis.mcpb"
    with TemporaryDirectory(dir=HERE) as scratch:
        staging = Path(scratch)
        factory_copy = staging / "factories"
        subprocess.run(
            [sys.executable, str(ROOT / "factories" / "export.py"), str(factory_copy)],
            check=True, stdout=subprocess.DEVNULL,
        )
        bundle = staging / destination.name
        with ZipFile(bundle, "w", compression=ZIP_DEFLATED) as archive:
            archive.write(HERE / "manifest.json", "manifest.json")
            archive.write(server, manifest["server"]["entry_point"])
            for name in ("review_http.py", "review_queue.py"):
                archive.write(ROOT / name, name)
            for name in ("katex-LICENSE", "katex.min.js", "review-math.js"):
                path = ROOT / "review_assets" / name
                archive.write(path, path.relative_to(ROOT))
            archive.writestr("pyproject.toml", project)
            for path in sorted(factory_copy.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(staging))
        bundle.replace(destination)
    return destination


if __name__ == "__main__":
    print(build())

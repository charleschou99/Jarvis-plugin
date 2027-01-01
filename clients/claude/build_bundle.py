"""Build the Claude extension from an exact runtime allowlist.

Package the live daily modules with the server. The colleague preview stays in the checkout.
Text members are packed as UTF-8 with LF line endings so a CRLF checkout and an LF
checkout produce the same archive. Anything else is copied unchanged.
Members are stored without compression. Compressed bytes depend on the zlib build
(Python 3.14 on Windows uses zlib-ng), so a compressed archive would not be the same
file on every Python.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile, ZipInfo


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EPOCH = (1980, 1, 1, 0, 0, 0)
TEXT_SUFFIXES = frozenset({".py", ".json", ".md", ".toml", ".csv", ".html", ".js"})
# katex-LICENSE has no suffix. It is third-party text, same as katex.min.js.
TEXT_NAMES = frozenset({"katex-LICENSE"})
ALLOW = tuple(sorted((
    "factories.json", "manifest.json", "pyproject.toml", "review_http.py", "review_queue.py", "server.py",
    *(f"daily/{name}" for name in (
        "__init__.py", "agenda.py", "feasibility.py", "lessons.py", "memory.py", "reflection.py", "service.py")),
    *(f"kit/{name}" for name in ("charges.py", "history.py", "period_execution.py", "profit_identity.py", "revisions.py", "research_cycle.py")),
    *(f"kit/{name}" for name in (
        "__init__.py", "answer.py", "approval.py", "archive.py", "attempts.py", "authority.py", "blind.py", "calculations.py", "checks.py", "cli_output.py", "configuration.py", "cost_words.py", "custody.py", "datasets.py", "design.py", "engine.py", "exposure.py", "extension.py", "gate.py", "grades.py",
        "identity.py", "interpretations.py", "lesson_experiment.py", "methods.py", "model.py", "monitoring.py", "objections.py", "outcomes.py", "panel_spec.py", "panels.py", "plain_words.py", "plan.py", "power.py", "profiles.py", "protection_words.json", "protection_words.py", "protocol.py", "readiness.py", "register.py", "research.py", "retrieval.py", "runtime.py", "scope.py", "specification.py", "standing.py", "store.py",
        "study.py", "telemetry.py", "validation.py", "validity.py", "views.py", "warm.py")),
    *(f"graph/{name}" for name in ("__init__.py", "discovery.py", "discovery_format.py", "personal.py", "project.py", "query.py", "service.py")),
    *(f"lab/{name}" for name in ("__init__.py", "engine.py", "evaluate.py", "formula.py", "panel.py", "panel_formula.py", "rd_worker.py", "report.py", "service.py", "store.py", "worker.py")),
    *(f"recipes/{name}" for name in (
        "__init__.py", "catalog.json", "daily-range-gap.json", "daily_range_gap.py", "equity-events.json",
        "index-options.json", "paired_event_change.py", "portfolio_rebalance.json", "portfolio_rebalance.py", "prediction_rank.json", "prediction_rank.py", "software-ab.json", "software_ab.py")),
    *(f"profiles/{name}" for name in ("equity-events.json", "index-options.json", "general.json", "software-ab.json")),
    *(f"examples/{name}" for name in (
        "discovery-replay.json", "drift-events-split.csv", "drift-request.json", "equity-events-split.csv", "equity-request.json", "index-events-split.csv",
        "index-request.json", "software-ab-request.json", "software-ab.csv", "ledger-split.csv", "marks-split.csv", "packet.json", "range-gap.csv")),
    *(f"review_assets/{name}" for name in ("katex-LICENSE", "katex.min.js", "review-math.js")),
    "ui_assets/graph_view.html", "ui_assets/research_view.html",
    *(f"skills/{name}/SKILL.md" for name in (
        "analysis-recipe", "engineering", "idea-discovery", "jarvis-create-profile", "jarvis-create-topic",
        "jarvis-daily", "jarvis-start", "outsmart", "research-framing", "study")),
)))


def is_text(arc):
    path = Path(arc)
    return path.suffix.lower() in TEXT_SUFFIXES or path.name in TEXT_NAMES


def normalize_newlines(data):
    """Return LF bytes. A CR inside an otherwise LF file is also a line ending."""
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def pack_bytes(arc, data):
    if not is_text(arc):
        return data
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{arc} is bundled as text but is not valid UTF-8") from exc
    return normalize_newlines(data)


def _source(root):
    return ROOT if root is None else Path(root)


def _refuse(path, source, arc):
    if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
        raise ValueError(f"Refusing to bundle {arc}")


def member_path(arc, root=None):
    source = _source(root)
    if arc == "pyproject.toml":
        raise ValueError("pyproject.toml is generated")
    if arc == "manifest.json":
        return source / "clients" / "claude" / "manifest.json"
    return source / arc


def member(arc, root=None):
    source = _source(root)
    if arc == "pyproject.toml":
        manifest_path = source / "clients" / "claude" / "manifest.json"
        server_path = source / "server.py"
        for path in (manifest_path, server_path):
            _refuse(path, source, arc)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        lines = server_path.read_text(encoding="utf-8").splitlines()
        start = lines.index("# /// script") + 1
        meta = "\n".join(line.removeprefix("#").removeprefix(" ") for line in lines[start:lines.index("# ///", start)])
        payload = f'[project]\nname = "jarvis"\nversion = "{manifest["version"]}"\n{meta}\n'.encode()
        return pack_bytes(arc, payload)
    path = member_path(arc, source)
    _refuse(path, source, arc)
    return pack_bytes(arc, path.read_bytes())


def build(destination=None, *, root=None):
    destination = Path(destination) if destination else HERE / "jarvis.mcpb"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as scratch:
        staged = Path(scratch) / "bundle.mcpb"
        with ZipFile(staged, "w") as archive:
            for name in ALLOW:
                info = ZipInfo(name, EPOCH)
                info.create_system = 0
                info.external_attr = 0o644 << 16
                archive.writestr(info, member(name, root), compress_type=ZIP_STORED)
        staged.replace(destination)
    return destination


if __name__ == "__main__":
    print(build())

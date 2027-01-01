"""The Claude bundle is the builder allowlist, unpacked away from the checkout."""
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

for _name in ("JARVIS_DATASETS_FILE", "JARVIS_STATE_DIR"):
    os.environ.pop(_name, None)  # never read this machine's own data

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.8.5"
GUIDE_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
EXCLUDED = {
    "kit/engineering.py", "kit/recipe_review.py",
    "run.py", "demo.py", "demo_factories.py", "export.py", "kit/lessons.py",
    "kit/safe_export.py", "kit/trace_tools.py", "kit/trials.py", "examples/index-events.csv",
    "examples/range-gap-request.json", "examples/trial-holdout-events.csv", "examples/trial-holdout-packet.json",
    "examples/trial-holdout-request.json",
}
DEV_ROOTS = {"behavior_tests", "benchmark", "colleague", "demo", "demos", "dev", "docs", "factories", "tests"}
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


def launches_server(args):
    return any(str(arg).replace("\\", "/").rsplit("/", 1)[-1] == "server.py" for arg in args)


def first_prose(path):
    text = path.read_text(encoding="utf-8")
    for block in text.split("\n\n"):
        prose = " ".join(block.split())
        if prose and not prose.startswith("#"):
            return prose
    return ""


def guide_count(word):
    if word.isdigit():
        return int(word)
    return GUIDE_WORDS.get(word.lower())


def imported(arc, text):
    """The files of Jarvis that a file imports anywhere, also inside a function, where a missing one shows only in use."""
    package = arc.rpartition("/")[0].replace("/", ".")
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ImportFrom):
            base = ".".join(filter(None, [package if node.level else "", node.module or ""]))
            names = [base, *(f"{base}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        else:
            continue
        yield from (path for path in (name.replace(".", "/") + ".py" for name in names) if (ROOT / path).is_file())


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

    def test_whatever_a_bundled_file_imports_is_bundled(self):
        missing = {(arc, path) for arc in self.names if arc.endswith(".py")
                   for path in imported(arc, (self.unpacked / arc).read_text(encoding="utf-8")) if path not in self.names and path not in EXCLUDED}
        self.assertEqual(missing, set())
        # And whatever the catalog of methods offers with an approved version.
        methods = json.loads((self.unpacked / "recipes/catalog.json").read_text(encoding="utf-8"))["methods"]
        self.assertEqual([name for name, entry in methods.items() if entry["status"] == "approved" and f"recipes/{name}.py" not in self.names], [])

    def test_every_registered_snapshot_in_the_artifact(self):
        env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH" and not key.startswith("JARVIS_")}
        env["JARVIS_DATASETS_FILE"] = str(ROOT / "missing-local-registry.json")
        done = subprocess.run([sys.executable, "-B", "-c", SNAPSHOTS, str(self.unpacked)],
                              cwd=self.unpacked, env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        bundled = sum(name.startswith("examples/") and name.endswith(".csv") for name in self.names)
        self.assertEqual(done.stdout, f"{bundled}\n")

    def test_line_endings_do_not_change_the_bundle(self):
        expected = hashlib.sha256(self.one.read_bytes()).hexdigest()
        wrote_crlf = False
        wrote_lf = False
        for label, newline in (("crlf", b"\r\n"), ("lf", b"\n")):
            with TemporaryDirectory(prefix=f"jarvis-{label}-") as tmp:
                copy = Path(tmp)
                for arc in self.builder.ALLOW:
                    if arc == "pyproject.toml":
                        continue
                    src = self.builder.member_path(arc)
                    data = src.read_bytes()
                    if self.builder.is_text(arc):
                        lf = self.builder.normalize_newlines(data)
                        data = lf if newline == b"\n" else lf.replace(b"\n", b"\r\n")
                        if newline == b"\r\n" and b"\r\n" in data:
                            wrote_crlf = True
                        if newline == b"\n" and b"\n" in data and b"\r" not in data:
                            wrote_lf = True
                    dest = copy / src.relative_to(self.builder.ROOT)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                built = self.builder.build(copy / "dist" / "bundle.mcpb", root=copy)
                actual = hashlib.sha256(built.read_bytes()).hexdigest()
                self.assertEqual(actual, expected, label)
        self.assertTrue(wrote_crlf)
        self.assertTrue(wrote_lf)

    def test_tracked_bundle_matches_a_fresh_build(self):
        fresh = self.one.read_bytes()
        tracked = self.tracked.read_bytes()
        if tracked != fresh:
            self.fail(
                "clients/claude/jarvis.mcpb does not match a fresh build "
                f"(tracked {hashlib.sha256(tracked).hexdigest()}, "
                f"fresh {hashlib.sha256(fresh).hexdigest()}). "
                "Run: python clients/claude/build_bundle.py"
            )

    def test_release_identity(self):
        server = (ROOT / "server.py").read_text(encoding="utf-8")
        found = re.search(r'^mcp = MCPServer\("Jarvis", version="([^"]+)"', server, re.M)
        self.assertIsNotNone(found, "server.py does not declare MCPServer version")
        versions = {
            "server.py": found.group(1),
            "plugin.json": json.loads((ROOT / "plugin.json").read_text(encoding="utf-8"))["version"],
            ".codex-plugin/plugin.json": json.loads((ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"],
            ".cursor-plugin/plugin.json": json.loads((ROOT / ".cursor-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"],
            ".claude-plugin/plugin.json": json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"],
            "clients/claude/manifest.json": json.loads((ROOT / "clients/claude/manifest.json").read_text(encoding="utf-8"))["version"],
        }
        pyproject = (self.unpacked / "pyproject.toml").read_text(encoding="utf-8")
        bundled = re.search(r'(?m)^version = "([^"]+)"', pyproject)
        self.assertIsNotNone(bundled, pyproject)
        versions["bundle pyproject.toml"] = bundled.group(1)
        self.assertEqual(set(versions.values()), {VERSION}, versions)

        manifest = json.loads((ROOT / "clients/claude/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["server"]["entry_point"], "server.py")
        self.assertTrue(launches_server(manifest["server"]["mcp_config"]["args"]))
        portable = json.loads((ROOT / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["jarvis"]
        self.assertTrue(launches_server(portable["args"]))
        cursor_manifest = json.loads((ROOT / ".cursor-plugin" / "plugin.json").read_text(encoding="utf-8"))
        cursor = json.loads((ROOT / cursor_manifest["mcpServers"]).read_text(encoding="utf-8"))["mcpServers"]["jarvis"]
        self.assertTrue(launches_server(cursor["args"]))
        claude_manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        claude = json.loads((ROOT / claude_manifest["mcpServers"]).read_text(encoding="utf-8"))["mcpServers"]["jarvis"]
        self.assertTrue(launches_server(claude["args"]))
        # A root .mcp.json is loaded as a project config when the repo is opened
        # in Claude Code, where ${CLAUDE_PLUGIN_ROOT} is not expanded.
        self.assertFalse((ROOT / ".mcp.json").exists(), "root .mcp.json breaks opening the repo in Claude Code")

        prose = first_prose(ROOT / "README.md")
        tools = re.search(r"(\d+) MCP tools", prose)
        guides = re.search(r"(\d+|[A-Za-z]+) workflow guides", prose)
        self.assertIsNotNone(tools, prose)
        self.assertIsNotNone(guides, prose)
        server_tools = len(re.findall(r"(?m)^@mcp\.tool\(", server))
        self.assertEqual(int(tools.group(1)), server_tools)
        claimed = guide_count(guides.group(1))
        self.assertIsNotNone(claimed, guides.group(1))
        bundled_guides = [name for name in self.builder.ALLOW if re.fullmatch(r"skills/[^/]+/SKILL.md", name)]
        self.assertEqual(claimed, len(bundled_guides))

        self.assertEqual(self.names, list(self.builder.ALLOW))
        forbidden_roots = {"tests", "behavior_tests", "benchmark", "colleague", "docs"}
        for name in self.names:
            self.assertNotIn(name.split("/", 1)[0], forbidden_roots, name)
            lowered = name.lower()
            base = lowered.rsplit("/", 1)[-1]
            self.assertFalse(lowered.endswith(".sqlite3") or lowered.endswith(".sqlite"), name)
            self.assertFalse(base == ".env" or base.startswith(".env"), name)
            self.assertNotIn("handoff", lowered, name)
            self.assertNotIn("conversation", lowered, name)

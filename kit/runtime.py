"""Which research code this process runs, so that two clients can show that they run the same.

The digest ``jarvis-runtime/1`` covers ``INVENTORY``: every file of the Claude extension that runs or that steers or shows a decision. That is all of its
files except what only its host reads (the manifest, the generated project file) and a licence text. Every installation has each of these files, so
a Git checkout, the unpacked extension and the copy in a host's cache give one digest. The host's manifests and settings, and the pin of private
methods, are not in it: a host is checked by itself, and private methods have their own digest.

Files of a checkout that the extension lacks are tools for developers (``run.py``, ``demo.py``, ``colleague/``, the recipe review) and a method for
tests. ``DEVELOPER`` names them. They are not part of this digest, and whoever installs from a checkout checks them there.

Any other file that Python could import instead of a file of the inventory does change the digest, because it could replace one: a package beside a
module of the same name is loaded first. That is every such file in the plugin's folder itself, in a code folder and in a folder there that is a package.
The one exception is a single source file in ``recipes``: it is a recipe that somebody added, it can replace nothing, and it runs only if the catalog,
which the digest covers, names its hash. A settings file in ``recipes`` that the inventory lacks counts, because a split reads every one of them.

Every file of the inventory is read once, when this module is first loaded. The digest is taken of these bytes, and Python gets the code of Jarvis from
them alone, so one of them that is saved during the start cannot run under this digest. ``kit/__init__.py`` loads this module, so before it ran only the
program itself and what it loads from elsewhere. If a file of the inventory among them differs from what was read, the program ends here.
``running`` compares the digest with what lies on disk now.
Jarvis starts no research once they differ, and the programs that it starts for a calculation get the digest and refuse to run other code. Private
methods are read again at each use, and an approval is bound to the exact code, so they need no restart.

Only the standard library, because a program for a calculation loads this before anything else.
"""
from hashlib import sha256
from importlib import import_module
from importlib.machinery import SourceFileLoader
from importlib.util import spec_from_file_location
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
NAME = "jarvis-runtime/1"
ENV = "EXPECTED_JARVIS_RUNTIME"  # Set by Jarvis for a program that it starts. It is no setting, so it is not named like one.
CHILD_REFUSED = 86  # How such a program ends when its code is not the one that started it.
CHANGED = ("The files of Jarvis changed after this program started, so it no longer runs what is installed. Nothing was started. "
           "Close Claude, ChatGPT or the worker completely, open it again, then repeat the request.")


def _named(folder, names):
    return tuple(f"{folder}/{name}" for name in names.split())


# A new file of the extension belongs here too. tests/test_runtime.py compares this list with the files that are packaged.
INVENTORY = tuple(sorted((
    "factories.json", "review_http.py", "review_queue.py", "server.py",
    *_named("daily", "__init__.py agenda.py feasibility.py lessons.py memory.py reflection.py service.py"),
    *_named("kit", "charges.py history.py period_execution.py profit_identity.py revisions.py research_cycle.py"),
    *_named("kit", "__init__.py answer.py approval.py archive.py attempts.py authority.py blind.py calculations.py checks.py cli_output.py configuration.py "
                   "cost_words.py custody.py datasets.py design.py engine.py exposure.py extension.py gate.py grades.py identity.py interpretations.py "
                   "lesson_experiment.py methods.py model.py monitoring.py objections.py outcomes.py panel_spec.py panels.py plain_words.py plan.py power.py "
                   "profiles.py protection_words.json protection_words.py protocol.py readiness.py register.py research.py retrieval.py runtime.py scope.py "
                   "specification.py standing.py store.py study.py telemetry.py validation.py validity.py views.py warm.py"),
    *_named("graph", "__init__.py discovery.py discovery_format.py personal.py project.py query.py service.py"),
    *_named("lab", "__init__.py engine.py evaluate.py formula.py panel.py panel_formula.py rd_worker.py report.py service.py store.py worker.py"),
    *_named("recipes", "__init__.py catalog.json daily-range-gap.json daily_range_gap.py equity-events.json index-options.json paired_event_change.py "
                       "portfolio_rebalance.json portfolio_rebalance.py prediction_rank.json prediction_rank.py software-ab.json software_ab.py"),
    *_named("profiles", "equity-events.json index-options.json general.json software-ab.json"),
    *_named("examples", "discovery-replay.json drift-events-split.csv drift-request.json equity-events-split.csv equity-request.json index-events-split.csv "
                        "index-request.json ledger-split.csv marks-split.csv packet.json range-gap.csv software-ab-request.json software-ab.csv"),
    *_named("review_assets", "katex.min.js review-math.js"),
    *_named("ui_assets", "graph_view.html research_view.html"),
    *(f"skills/{name}/SKILL.md" for name in "analysis-recipe engineering idea-discovery jarvis-create-profile jarvis-create-topic jarvis-daily "
                                             "jarvis-start outsmart research-framing study".split()),
)))


CODE = ("daily", "graph", "kit", "lab", "recipes")
IMPORTED = (".py", ".pyw", ".pyc", ".pyd", ".so")
# Files of a checkout that the extension lacks, and folders whose files no server imports.
DEVELOPER = frozenset(("demo.py", "demo_factories.py", "export.py", "run.py", "kit/engineering.py", "kit/lessons.py", "kit/recipe_review.py",
                       "kit/safe_export.py", "kit/trace_tools.py", "kit/trials.py", "recipes/held-windows.json"))
ASIDE = frozenset(("behavior_tests", "benchmark", "clients", "colleague", "dev", "release", "tests"))


def unlisted(root=ROOT):
    """The files that Python could import although neither the inventory nor the list of developer files names them."""
    root, known, found = Path(root), {*INVENTORY, *DEVELOPER}, []

    def look(folder, deeper):
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for entry in entries:
            if entry.is_dir():
                # A compiled copy in __pycache__ is never read, and a name that is no identifier cannot be imported.
                if deeper and entry.name != "__pycache__" and entry.name.isidentifier():
                    look(entry.path, True)
            elif (os.path.splitext(entry.name)[1].lower() in IMPORTED
                  # A settings file in recipes decides which rows a split purges, also one that the catalog does not list.
                  or folder == root / "recipes" and entry.name.lower().endswith(".json")):
                name = Path(entry.path).relative_to(root).as_posix()
                if name not in known and not (name.startswith("recipes/") and name.count("/") == 1 and name.endswith(".py")):
                    found.append(name)

    look(root, False)
    for name in sorted({*CODE, *(entry.name for entry in os.scandir(root) if entry.is_dir() and entry.name.isidentifier() and entry.name not in ASIDE
                                 and Path(entry.path, "__init__.py").is_file())}):
        look(root / name, True)
    return sorted(found)


def _content(path):
    try:
        return path.read_bytes()
    except OSError:
        return None


def measure(root=ROOT, files=None):
    """The digest of the inventory as it lies in ``root`` now, with LF line endings, or of its ``files`` as they were read. One that cannot be read counts as missing."""
    found = [[NAME]]
    for name in INVENTORY:
        content = files[name] if files else _content(Path(root, name))
        found.append([name, None if content is None else sha256(content.replace(b"\r\n", b"\n").replace(b"\r", b"\n")).hexdigest()])
    for name in unlisted(root):
        try:
            found.append([name, "unlisted", sha256(Path(root, name).read_bytes()).hexdigest()])
        except OSError:
            found.append([name, "unlisted", None])
    return sha256(json.dumps(found, separators=(",", ":")).encode()).hexdigest()


FILES = {name: _content(ROOT / name) for name in INVENTORY}  # The copy of a custodian lacks most of them.
LOADED = measure(ROOT, FILES)
_MODULES = {name.removesuffix(".py").removesuffix("/__init__").replace("/", "."): name
            for name, content in FILES.items() if name.endswith(".py") and content is not None}


def resource(path):
    """The content of a file as it was measured. A file that is not in the inventory is read now."""
    path = Path(path)
    content = FILES.get(path.relative_to(ROOT).as_posix()) if path.is_relative_to(ROOT) else None
    return path.read_bytes() if content is None else content


def _compiled(name):
    return compile(FILES[name], str(ROOT / name), "exec", dont_inherit=True)


class _Measured(SourceFileLoader):
    """Python's own loader, but the code comes from the measured bytes and neither from the file as it is now nor from a compiled copy."""
    def get_code(self, fullname):
        return _compiled(_MODULES[fullname])


class _Finder:
    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if name := _MODULES.get(fullname):
            file = ROOT / name
            return spec_from_file_location(fullname, file, loader=_Measured(fullname, str(file)),
                                           submodule_search_locations=[str(file.parent)] if file.name == "__init__.py" else None)


def _early():
    """The files of Jarvis that ran before they were measured, except those whose running code is the measured one."""
    running, frame, found = {}, sys._getframe(), []
    while frame:
        if frame.f_code.co_name == "<module>":
            running[os.path.normcase(os.path.realpath(frame.f_code.co_filename))] = frame.f_code
        frame = frame.f_back
    for module, name in _MODULES.items():
        code = running.get(os.path.normcase(ROOT / name))  # The program itself, this file and what is importing it. Anything else that was loaded is through already.
        if code != _compiled(name) if code else module in sys.modules:
            found.append(name)
    return found


EARLY = _early()
sys.meta_path.insert(0, _Finder())


def load():
    """Load now every module that a server may need later. One that is loaded later still gets the code that was measured.

    A module whose libraries are not here runs only in a program that Jarvis starts, and that program compares the digest itself."""
    for name in INVENTORY:
        if name.endswith(".py") and name != "server.py":
            try:
                import_module(name.removesuffix(".py").removesuffix("/__init__").replace("/", "."))
            except ImportError:
                pass


def status():
    return "current" if measure() == LOADED else "restart_needed"


def require_current():
    """Refuse to start, approve or run research with other files than this process loaded."""
    if status() != "current":
        from .store import coded
        raise coded("restart_needed", CHANGED)


# No compiled copy lies under a file, so with this prefix Python compiles every module from its source.
NO_BYTECODE = str(ROOT / "server.py" / "no-bytecode")


def environment():
    """What a program that Jarvis starts gets, so that it can tell whether it runs the same code, and reads no compiled copy."""
    return {ENV: LOADED, "PYTHONPYCACHEPREFIX": NO_BYTECODE}


def _require_start():
    """End a program of this folder that began with other code than was measured. It is asked here, because an older program would not ask."""
    main, frame, first = getattr(sys.modules.get("__main__"), "__file__", None), sys._getframe(), None
    while frame:
        first, frame = frame.f_code.co_filename if frame.f_code.co_name == "<module>" else first, frame.f_back
    # While Python still looks for the module of ``-m``, the main program has no file, and the first file that runs is the one of its package.
    threads = sys.modules.get("threading")
    if main is None and threads and threads.current_thread() is not threads.main_thread():
        return  # The importing thread has no frame from the program which started it.
    ours = bool(main or first) and Path(os.path.realpath(main or first)) in {ROOT / name for name in (*INVENTORY, "run.py")}
    if EARLY and ours and not os.environ.get(ENV):  # A program with ENV asks ``child``.
        raise SystemExit(f"restart_needed: {', '.join(EARLY[:3])} changed while Jarvis started, or ran before its files were compared. Nothing shows which version "
                         "would run, so nothing was started. Start it again.")


_require_start()


def child():
    """The first thing of such a program: end it when its code is not the one of the program that started it."""
    expected = os.environ.get(ENV)
    if expected and (expected != LOADED or EARLY):
        print(f"restart_needed: {CHANGED}", flush=True)
        raise SystemExit(CHILD_REFUSED)


def _private_methods():
    """The private methods of this computer, as loading their folder shows them. No path, name or setting leaves here, and none of their code runs."""
    from . import methods
    own = methods.private()
    if not own.configured or own.problem:
        return {"status": "invalid" if own.configured else "absent", "catalog_sha256": None, "usable": 0, "refused": 0}
    refused = sum(own.problem_of(module) is not None for module in own.entries)
    return {"status": "partially_usable" if refused else "fully_usable", "catalog_sha256": own.pin, "usable": len(own.entries) - refused, "refused": refused}


def version():
    for name in ("plugin.json", "manifest.json"):  # The extension has a manifest instead of plugin.json.
        if (ROOT / name).is_file():
            return json.loads((ROOT / name).read_text(encoding="utf-8"))["version"]
    return "unknown"


VERSION = version()


def running():
    """What a client compares with another client: the version, the research code of this process and the private methods. Changes nothing."""
    return {"version": VERSION, "runtime": {"inventory": NAME, "sha256": LOADED, "status": status()}, "private_methods": _private_methods()}

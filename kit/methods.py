"""Where the code of an analysis method lies, and whether it may run.

The methods of Jarvis lie in ``recipes/``. A person can add reviewed methods of their own from one folder outside the plugin, so that an
upgrade of the plugin neither loses nor publishes them. Two settings of the computer name it, and both are needed:

    JARVIS_PRIVATE_METHODS         the folder, with catalog.json and, for each method, its code and its settings file
    JARVIS_PRIVATE_METHODS_SHA256  the SHA-256 of that catalog.json with LF line endings, set after a person has reviewed the folder

The second covers the catalog, and the catalog covers every file by its hash. A file is read once, compared, and exactly those bytes run. So a
file that somebody drops into the folder or changes there runs nothing, and neither does a tool argument or the current folder. A saved
result is checked with the code that was archived with it, as for every method, also when the folder is gone. The code itself is trusted like the plugin's own: it is no sandbox. All other rules are the same for both kinds of method.

A setting, a catalog or a name that is wrong refuses the whole folder. A file that is wrong refuses its method. The other methods go on.
"""
import ast
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys

from .store import coded, read

ROOT = Path(__file__).resolve().parents[1]
FOLDER_ENV, PIN_ENV = SETTINGS = "JARVIS_PRIVATE_METHODS", "JARVIS_PRIVATE_METHODS_SHA256"
CATALOG = "catalog.json"
MODULE = re.compile(r"[a-z][a-z0-9_]{0,63}")
SETTINGS_FILE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\.json")
SHA = re.compile(r"[0-9a-f]{64}")
# Where a method says between which two days one observation is open. kit/datasets.py reads the same names.
PERIODS = ("entry_column", "outcome_start_column", "exit_column", "session_column", "outcome_end_column")
# Windows takes these for devices, with any ending.
DEVICES = {"con", "prn", "aux", "nul", *(f"{name}{number}" for name in ("com", "lpt") for number in range(10))}
# In recipes/ without being in its catalog: read for old studies only.
_ALSO_SHIPPED = {"software_ab": "software-ab"}
_LINKS = (0xA000000C, 0xA0000003)  # A symbolic link and a junction. A file that a cloud drive keeps is neither.
FIX = "Earlier records stay readable. To see what is wrong, run: python server.py private-methods"


def lf(raw):
    """Git checkouts and archives deliver the same file with either line ending."""
    return raw.replace(b"\r\n", b"\n")


def _is_link(path):
    found = os.lstat(path)
    return stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) in _LINKS


def _read(folder, name):
    """The bytes of one file directly in the folder, or ValueError that says what is wrong with it."""
    try:
        alike = [found for found in os.listdir(folder) if found.casefold() == name.casefold()]
        if not alike:
            raise ValueError(f"{name} is missing")
        if alike != [name]:
            raise ValueError(f"{name} is spelled in another way there: {', '.join(sorted(alike))}")
        path = Path(folder, name)
        if _is_link(path) or not path.is_file():
            raise ValueError(f"{name} is a link or no file")
        return lf(path.read_bytes())
    except OSError as problem:
        raise ValueError(f"{name} cannot be read ({type(problem).__name__})") from None


def _shipped():
    from . import scope
    return {**{module: entry["id"] for module, entry in scope.METHODS.shipped().items()}, **_ALSO_SHIPPED}


@lru_cache(maxsize=256)
def _unsound(raw, shipped):
    """What is wrong with the code of a method, or None. It is read, not run."""
    try:
        raw.decode("utf-8")  # Python 3.11 lets other bytes pass in a comment, and the study would fail later.
        tree = ast.parse(raw)
    except (SyntaxError, ValueError, RecursionError):
        return "its code is no Python in UTF-8"
    if not ast.get_docstring(tree) or not any(isinstance(node, ast.FunctionDef) and node.name == "evaluate" for node in tree.body):
        return "its code needs a description at the top and a function evaluate"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(filter(None, ("recipes" if node.level == 1 else "." * node.level, node.module)))
            names = [f"{base}.{alias.name}" for alias in node.names] if base == "recipes" else [base]
        else:
            continue
        for name in names:
            first, _, rest = name.partition(".")
            if not (first in ("kit", "lab") or first in sys.stdlib_module_names or first == "recipes" and rest.partition(".")[0] in shipped):
                return f"its code imports {name}, which nobody reviewed with it. It can use Python's own modules, kit, lab and the methods of the plugin"
    return None


class Private:
    """The private methods as they are now. ``entries`` holds them as in a catalog, and is empty while the folder as a whole is refused."""

    def __init__(self, configured, folder=None, pin=None, entries=None, problem=None):
        self.configured, self.folder, self.pin, self.problem = configured, folder, pin, problem
        self._files = {module: entry["recipe"] for module, entry in (entries or {}).items()}
        self.entries = {module: {name: value for name, value in entry.items() if name != "recipe"} for module, entry in (entries or {}).items()}

    def source(self, module, root=None):
        """The code that may run, or ValueError with the reason."""
        entry, root = self.entries[module], Path(root or ROOT)
        for name in (f"{module}.py", self._files[module]["file"]):
            if os.path.lexists(root / "recipes" / name):
                raise ValueError(f"{name} also lies in the recipes folder of the plugin, so it is not clear which one counts. Take that copy out")
        raw = _read(self.folder, f"{module}.py")
        if sha256(raw).hexdigest() not in entry["implementations"]:
            raise ValueError(f"{module}.py is not the version that was reviewed")
        self.settings(module)
        if problem := _unsound(raw, frozenset(_shipped())):
            raise ValueError(problem)
        return raw

    def settings(self, module):
        """The settings file of a method, or ValueError with the reason."""
        name = self._files[module]["file"]
        raw = _read(self.folder, name)
        if sha256(raw).hexdigest() != self._files[module]["sha256"]:
            raise ValueError(f"{name} is not the version that was reviewed")
        try:
            value = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            raise ValueError(f"{name} is no readable JSON") from None
        if not isinstance(value, dict) or value.get("id") != self.entries[module]["id"] or value.get("module") != module:
            raise ValueError(f"{name} belongs to another method")
        # A brief must name every column that the catalog lists. One that it could leave out would hide a holding period from the split.
        if open_ := [role for role in PERIODS if value.get(role) and role not in self.entries[module]["column_roles"]]:
            raise ValueError(f"{name} names {', '.join(open_)}, and column_roles in {CATALOG} does not. A holding period could be missed")
        return value

    def problem_of(self, module, root=None):
        """Why a private method cannot run now, or None."""
        try:
            self.source(module, root)
        except ValueError as problem:
            return str(problem)
        return None


def _load(named, pin):
    """The folder that ``named`` gives, or ValueError. With ``pin`` None the pin is not compared, which only the status command does."""
    from . import scope
    folder = Path(named)
    elsewhere = "the folder is on a network drive or is written in a special way. Use a folder of this computer, such as D:\\my-methods"
    if named.startswith(("\\\\", "//")):
        raise ValueError(elsewhere)
    if not folder.is_absolute() or ".." in folder.parts:
        raise ValueError(f"{FOLDER_ENV} is no full path")
    try:
        if not folder.is_dir():
            raise ValueError("the folder is missing or cannot be reached")
        if _is_link(folder):
            raise ValueError("the folder is a link to another one. Name the folder itself")
        there, here = folder.resolve(strict=True), ROOT.resolve(strict=True)
    except OSError as problem:
        raise ValueError(f"the folder cannot be opened ({type(problem).__name__})") from None
    if str(there).startswith("\\\\"):
        raise ValueError(elsewhere)
    if there.is_relative_to(here) or here.is_relative_to(there):
        raise ValueError("the folder and the plugin lie in each other. An upgrade could replace it. Move it out")
    raw = _read(there, CATALOG)
    found = sha256(raw).hexdigest()
    if pin is not None and found != pin:
        raise ValueError(f"{CATALOG} is not the one that {PIN_ENV} names. Review the folder, then set that value again")
    try:
        entries = scope.read_catalog(raw, private=True)
    except (ValueError, RecursionError) as problem:
        raise ValueError(f"{CATALOG} cannot be used: " + (str(problem) if type(problem) is ValueError else "it is no readable JSON")) from None
    shipped, seen = _shipped(), set()
    taken = {name.casefold() for name in (*shipped, *shipped.values())}
    for module, entry in entries.items():
        file = entry["recipe"]["file"]
        if not MODULE.fullmatch(module) or module in DEVICES:
            raise ValueError("a method has a name that is not allowed: use lowercase letters, digits and _")
        if not SETTINGS_FILE.fullmatch(file) or file == CATALOG or file.partition(".")[0] in DEVICES:
            raise ValueError(f"the settings file of {module} has a name that is not allowed: use lowercase letters, digits, - and _, and the ending .json")
        for name in (module, str(entry["id"]).casefold()):
            if name in taken:
                raise ValueError(f"{name} is already the name of a method of the plugin")
        for name in (("module", module), ("ID", str(entry["id"]).casefold()), ("settings file", file)):
            if name in seen:
                raise ValueError(f"two methods have the same {name[0]} {name[1]}")
            seen.add(name)
    return Private(True, there, found, entries)


def private():
    """The private methods, read again on each call. A server needs no restart when the folder changes, but it does for the two settings."""
    named, pin = (os.environ.get(name, "").strip() for name in SETTINGS)
    if not named and not pin:
        return Private(False)
    try:
        if not named or not pin:
            raise ValueError(f"{FOLDER_ENV if pin else PIN_ENV} is not set. Both settings are needed")
        if not SHA.fullmatch(pin.lower()):
            raise ValueError(f"{PIN_ENV} is no SHA-256")
        return _load(named, pin.lower())
    except ValueError as problem:
        return Private(True, problem=str(problem), pin=pin.lower())


NOT_LOADED = "The private methods cannot be used now: "


def refused(why):
    return coded("method_not_loaded", f"{NOT_LOADED}{why}. {FIX}")


def source(module, root=None):
    """The code of a method that may run, with LF line endings.

    FileNotFoundError says that nobody installed it. ValueError with the code method_not_loaded says why a private one is refused.
    """
    if not isinstance(module, str) or not module.isidentifier():
        raise FileNotFoundError("No such method.")
    own = private()
    if module in own.entries:
        try:
            return own.source(module, root)
        except ValueError as problem:
            raise refused(problem) from None
    try:
        return lf(Path(root or ROOT, "recipes", f"{module}.py").read_bytes())
    except FileNotFoundError:
        if own.problem:
            raise refused(own.problem) from None
        raise


def installed(module, root=None):
    """The same, or None when there is no code that may run."""
    try:
        return source(module, root)
    except (OSError, ValueError):
        return None


def why_not(module, root=None):
    """The reason why the code of a private method does not run now, or None. Without it a method that only waits for its folder would look
    like one that nobody has written."""
    try:
        source(module, root)
    except OSError:
        return None
    except ValueError as problem:
        return str(problem)
    return None


def settings_files(root=None):
    """The settings of all methods, by file name. The holding periods that they name must not be missed, so a private one that cannot be
    read is a refusal. One of the plugin that cannot be read is left out, as before."""
    found = {}
    for path in (Path(root or ROOT) / "recipes").glob("*.json"):
        try:
            found[path.name, 0] = read(path)
        except (OSError, ValueError):
            continue
    own = private()
    if own.problem:
        raise refused(own.problem)
    for module in own.entries:
        try:
            found[own._files[module]["file"], 1] = own.settings(module)  # Beside one of the plugin with the same name, never in its place.
        except ValueError as problem:
            raise refused(problem) from None
    return [found[name] for name in sorted(found)]


def reviewed_settings(module):
    """The settings of a private method as they were reviewed, or None."""
    own = private()
    try:
        return own.settings(module) if module in own.entries else None
    except ValueError:
        return None


def candidate(name, root=None):
    """(folder, settings file) of a method that is prepared for review: one of the plugin, or one of the private methods that are set up."""
    recipes = Path(root or ROOT) / "recipes"
    path = (recipes / name).resolve()
    if path.parent == recipes.resolve() and path.suffix == ".json" and path.name != CATALOG:
        if path.is_file():
            return recipes, recipes / path.name
        own = private()
        for module in own.entries:
            if own._files[module]["file"] == name:
                if problem := own.problem_of(module, root):
                    raise refused(problem)
                return own.folder, own.folder / name
        if own.problem:
            raise refused(own.problem)
    raise coded("file_invalid", "Select a recipe JSON file under recipes, or the settings file of a private method that is set up on this computer.")


def check_settings(checkout):
    """The settings with which a check command finds the plugin, and the private methods as they are in its own copy of their folder."""
    return {FOLDER_ENV: str(checkout), PIN_ENV: sha256(lf(Path(checkout, CATALOG).read_bytes())).hexdigest(),
            "PYTHONPATH": os.pathsep.join(filter(None, (str(ROOT), os.environ.get("PYTHONPATH"))))}


def status(folder=None):
    """What a person sees before and after setting the two values. It runs no code of a method and changes nothing."""
    named, pin = (os.environ.get(name, "").strip() for name in SETTINGS)
    own = private()
    result = {"in_use": own.configured and own.problem is None, "folder": named or None, "pin": pin or None, "problem": own.problem}
    if folder or named:
        try:
            own = _load(str(folder or named), None)
            result.update(looked_at=str(own.folder), catalog_sha256=own.pin, methods=[
                {"module": module, "id": entry["id"], "name": entry["name"], "status": entry["status"], "implementations": list(entry["implementations"]),
                 "problem": own.problem_of(module)} for module, entry in own.entries.items()])
        except ValueError as problem:
            result.update(looked_at=str(folder or named), catalog_sha256=None, methods=[], problem_of_folder=str(problem))
    result["next"] = (f"Read every file in the folder. If you trust the code, set {FOLDER_ENV} to the folder and {PIN_ENV} to catalog_sha256 for your user, "
                      "then close Claude and ChatGPT completely and open them again." if not result["in_use"] else "Nothing. After a change in the folder, review it and set the new value.")
    return result

"""The settings that a person fills in for the packaged Claude extension. ``clients/claude/manifest.json`` declares them.

Claude passes each one in a variable of its own, JARVIS_EXTENSION_*. ``apply`` checks them and sets the JARVIS_ variables that
every part of Jarvis reads. A manifest that set those directly would hide a variable of the same name that the computer already
has, also with an empty setting, and the records would land in another folder without a word.

Claude may pass a setting that was left empty as an empty text, as the placeholder ``${user_config.NAME}``, or not at all.
All three leave everything as it is without the extension's settings.
"""
import os
from pathlib import Path
import re

from . import identity, methods, store

PREFIX = "JARVIS_EXTENSION_"
# Name in the manifest: (title that the person sees, variable, what it is). Titles and names repeat the manifest; a test compares them.
SETTINGS = {
    "state_dir": ("Folder of the records", "JARVIS_STATE_DIR", "folder"),
    "owner": ("Owner", identity.OWNER_ENV, "name"),
    "workspace": ("Workspace", identity.WORKSPACE_ENV, "name"),
    "research_data": ("Research data", "JARVIS_RESEARCH_DATA", "folder"),
    "research_python": ("Python for the calculation", "JARVIS_RESEARCH_PYTHON", "program"),
    "datasets_file": ("List of datasets", "JARVIS_DATASETS_FILE", "file"),
    "import_dir": ("Folder for new data files", "JARVIS_IMPORT_DIR", "folder"),
    "shared_register": ("Shared register of looks", "JARVIS_EXPOSURE_FILE", "register"),
    "history_checkpoint": ("Independent history checkpoint", "JARVIS_EXPOSURE_AUTHORITY", "file"),
    "private_methods": ("Folder of your own methods", methods.FOLDER_ENV, "folder"),
    "private_methods_sha256": ("Fingerprint of your own methods", methods.PIN_ENV, "digest"),
}
REGISTER = "jarvis-looks.sqlite3"  # In the chosen folder, because a file that does not exist yet cannot be chosen.
_PLACEHOLDER = re.compile(r"\$\{user_config\.[^{}]*\}")


def _checked(name, kind, value):
    """The value to set. Raise ValueError with what is wrong with it."""
    if kind == "name":
        if not identity._NAME.fullmatch(value):
            raise ValueError("use up to 128 lowercase letters, digits and . _ @ + - and begin with a letter or digit.")
        return value
    if name in ("private_methods", "private_methods_sha256"):
        return value  # What is wrong here refuses these methods only, and kit/methods.py says why. The rest of Jarvis goes on.
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("give the full path, without quotation marks.")
        # A missing folder is not created: a typing error or a missing drive would start a second, empty set of records.
        folder = kind in ("folder", "register")
        if not (path.is_dir() if folder else path.is_file()):
            raise ValueError(f"this {'folder' if folder else 'file'} does not exist. Create it first or choose another one.")
        if name == "research_data" and not (path / "manifest.json").is_file():
            raise ValueError("this folder holds no research data, because manifest.json is missing.")
        if name == "datasets_file":
            try:
                with path.open("rb") as file:  # The data itself can be large, so its start is looked at first.
                    usable = file.read(100).removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{") and isinstance(store.read(path), dict)
            except (ValueError, RecursionError):
                usable = False
            if not usable:
                raise ValueError("this file is no list of datasets. Choose the JSON file that names them, not the data itself.")
    except (OSError, RuntimeError) as problem:
        raise ValueError(f"it cannot be opened ({type(problem).__name__}).") from None
    return str(path / REGISTER if kind == "register" else path)


def _same(kind, value, there):
    if kind == "name":
        return value == there
    if kind == "digest":
        return value.lower() == there.lower()
    try:
        there = Path(there).expanduser()
        if not there.is_absolute():
            return False
        # Two Python environments can lead to one program file, so for a program only the path counts.
        return os.path.normcase(os.path.normpath(value)) == os.path.normcase(os.path.normpath(there)) or kind != "program" and os.path.samefile(value, there)
    except (OSError, RuntimeError, ValueError):
        return False


def apply():
    """Set the variables, once, before any other part of Jarvis reads them. With a wrong setting Jarvis does not start."""
    given = {name: os.environ.pop(PREFIX + name.upper(), "").strip() for name in SETTINGS}
    given = {name: value for name, value in given.items() if value and not _PLACEHOLDER.fullmatch(value)}
    if not given:
        return
    from .gate import configured
    problems, found = [], {}
    for name, value in given.items():
        title, variable, kind = SETTINGS[name]
        there = os.environ.get(variable, "").strip()
        try:
            if configured():  # Its names follow rules of their own.
                if there and _same(kind, str(Path(value, REGISTER)) if kind == "register" else value, there):
                    continue
                raise ValueError(f"an access policy governs this computer, so only the variable {variable} counts. Leave the setting empty.")
            value = _checked(name, kind, value)
            if there and not _same(kind, value, there):
                raise ValueError(f"this computer already has the variable {variable} with another value. Leave the setting empty to use that one, "
                                 "or make both the same.")
            if not there:
                found[variable] = value
        except ValueError as problem:
            problems.append(f"{title}: {problem}")
    if REGISTER in found.get("JARVIS_EXPOSURE_FILE", ""):
        records = Path(found.get("JARVIS_STATE_DIR") or os.environ.get("JARVIS_STATE_DIR", "").strip() or "~/.jarvis-plugin").expanduser()
        if Path(found["JARVIS_EXPOSURE_FILE"]).resolve().is_relative_to(records.resolve()):
            problems.append(f"{SETTINGS['shared_register'][0]}: this is the folder of the records or lies in it, so no other folder would be compared. Choose one outside.")
    if checkpoint := found.get("JARVIS_EXPOSURE_AUTHORITY"):
        records = Path(found.get("JARVIS_STATE_DIR") or os.environ.get("JARVIS_STATE_DIR", "").strip() or "~/.jarvis-plugin").expanduser()
        active = Path(found.get("JARVIS_EXPOSURE_FILE") or os.environ.get("JARVIS_EXPOSURE_FILE", "").strip())
        try:
            if (not active.is_absolute() or not active.is_file() or active.samefile(checkpoint)
                    or Path(checkpoint).resolve().is_relative_to(records.resolve())):
                problems.append("Independent history checkpoint: choose an existing enrolled register and its separate checkpoint outside the records folder.")
        except (OSError, RuntimeError):
            problems.append("Independent history checkpoint: reconnect the enrolled register and checkpoint.")
    if problems:
        raise SystemExit("Jarvis cannot start. Correct these settings of the Jarvis extension in Claude, then start it again.\n- " + "\n- ".join(problems))
    os.environ.update(found)

"""Who is asking and in which workspace. The host sets both before Jarvis starts, never a tool argument.

A binding separates people who use one state folder. It is no protection against someone who can open the files:
every process of the same Windows user can read them all.

Without JARVIS_PRINCIPAL and JARVIS_WORKSPACE the binding is local/default and personal memory stays in the state folder
itself, where earlier versions keep it. A named binding gets a folder of its own, so an earlier version never sees it.
"""
from contextlib import closing, suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import uuid

OWNER_ENV, WORKSPACE_ENV, CLIENT_ENV = "JARVIS_PRINCIPAL", "JARVIS_WORKSPACE", "JARVIS_CLIENT"
MODEL_ENV, CUTOFF_ENV = "JARVIS_MODEL", "JARVIS_MODEL_CUTOFF"
DEFAULT = ("local", "default")
PERSONAL = ("daily.sqlite3", "reflection.sqlite3", "lesson_decisions.sqlite3", "memory.sqlite3")
_NAME = re.compile(r"[a-z0-9][a-z0-9._@+-]{0,127}")


class IdentityError(ValueError):
    """The host's settings do not name a usable owner or workspace."""


def binding():
    """(owner, workspace) of this connection."""
    found = tuple(os.environ.get(name, default) for name, default in zip((OWNER_ENV, WORKSPACE_ENV), DEFAULT))
    for name, value in zip((OWNER_ENV, WORKSPACE_ENV), found):
        # An empty value is a broken setting. Falling back to the default owner would show that owner's records.
        if not _NAME.fullmatch(value):
            raise IdentityError(f"The host set {name} to an unusable value. Use up to 128 lowercase letters, digits and . _ @ + -")
    return found


def key(found=None):
    """The folder name of a binding. A digest, so that no name can be a path and no two names share one."""
    return sha256(json.dumps(found or binding(), separators=(",", ":")).encode()).hexdigest()[:32]


def personal(state):
    """The folder of this owner's personal memory. Under an access policy the workspace has one memory, which the policy guards."""
    from .gate import configured
    if configured():
        return Path(state)
    found = binding()
    return Path(state) if found == DEFAULT else Path(state) / "personal" / key(found)


def _decided(folder):
    """Whether this folder holds a note, a lesson decision or anything done in the personal memory: an item, a mode, a mark of something
    forgotten. Briefings and reviews are made by reading, so they do not count, except for conversations that a review was given."""
    for name, table in (("daily.sqlite3", "notes"), ("lesson_decisions.sqlite3", "events"), ("memory.sqlite3", "operations"),
                        ("reflection.sqlite3", "sources WHERE source_id LIKE 'conversation:%'")):
        if (folder / name).is_file():
            try:
                with closing(sqlite3.connect((folder / name).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
                    if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                        return True
            except sqlite3.Error as problem:
                if "no such table" not in str(problem):
                    return True  # Unknown content is treated as the person's.
    return False


def left_behind(state):
    """Files with personal memory of the unnamed owner, where a named owner has decided nothing yet. Such a host was upgraded, or is new."""
    folder = personal(state)
    names = [] if folder == Path(state) else [name for name in PERSONAL if (Path(state) / name).is_file()]
    return names if names and not _decided(folder) else []


def adopt(state):
    """Copy the unnamed owner's personal memory to the named owner. Only the person at the host decides whose notes these are.

    The originals stay where they are. Nothing is merged: an owner with a note or lesson decision keeps what is there.
    Briefings and reviews of an owner without either are set aside in a folder of their own.
    """
    folder = personal(state)
    if folder == Path(state):
        raise IdentityError(f"Set {OWNER_ENV} and {WORKSPACE_ENV} to the owner who gets the notes.")
    if not any((Path(state) / name).is_file() for name in PERSONAL):
        raise IdentityError("The state folder holds no notes of an unnamed owner.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    # SQLite's lock ends with the process, so a stopped import blocks nothing and its leftovers can go.
    with closing(sqlite3.connect(folder.parent / "import.lock", timeout=15, isolation_level=None)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        for left in folder.parent.glob(f"{folder.name}.new-*"):
            shutil.rmtree(left, ignore_errors=True)
        names = left_behind(state)
        if not names:
            raise IdentityError("This owner already has notes, reviewed conversations, lesson decisions or a chosen memory mode, or they cannot be read now. "
                                "Two histories are not merged, and an import would replace the mode without saying so.")
        mark = uuid.uuid4().hex
        fresh, aside = folder.with_name(f"{folder.name}.new-{mark}"), folder.with_name(f"{folder.name}.before-import-{mark}")
        fresh.mkdir()
        try:
            for name in names:
                with closing(sqlite3.connect((Path(state) / name).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as source, \
                        closing(sqlite3.connect(fresh / name)) as target:
                    source.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise IdentityError(f"{name} is damaged.")
            try:
                if folder.exists():
                    os.rename(folder, aside)
                    if _decided(aside):  # Saved while the copy was made.
                        raise IdentityError("This owner saved a note or lesson decision during the import.")
                os.rename(fresh, folder)  # All of it or nothing.
            except (OSError, IdentityError) as problem:
                if aside.exists():
                    os.rename(aside, folder)
                if isinstance(problem, OSError):
                    raise IdentityError("The notes are in use. Stop Jarvis in every client and try again.") from None
                raise
        finally:
            shutil.rmtree(fresh, ignore_errors=True)
    return names


def origin():
    """What the host says about the client and model. Null where it says nothing."""
    cutoff = os.environ.get(CUTOFF_ENV)
    with suppress(ValueError, TypeError):
        from datetime import date
        cutoff = date.fromisoformat(cutoff).isoformat()
    named = [(os.environ.get(name) or "").strip()[:100] or None for name in (CLIENT_ENV, MODEL_ENV)]
    return {"client": named[0], "model": named[1], "model_cutoff": cutoff or None}

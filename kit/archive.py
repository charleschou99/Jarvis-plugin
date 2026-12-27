"""The exact code behind a completed study, kept in the journal so that it can run again.

``method_archive`` holds content under its own SHA-256: each source file with LF newlines, and a
manifest that lists the files of one closure. The manifest's hash is the closure digest.
``method_archive_links`` ties a study to its closure. For a study archived when it completed, the
closure digest is also part of the evidence that its outcome receipt covers.

The closure is the recipe, ``kit.study`` (whose ``analyze`` wraps the recipe) and every plugin module
they import when they load, followed through each module. Imports inside functions are followed in
recipes and in ``kit.study``. Third-party packages, data files and modules imported by a computed
name are not archived. A replay that needs one of those does not complete.

What protects a replay, which executes code read from a data file: every byte must match its hash,
the recipe must match the hash in the approved brief, and the closure must be the one the receipt
covers. This stops damage and partial edits. It does not stop someone who can rewrite the whole
journal, because they can recompute every hash in it. The child process keeps the replay apart from
this process, its settings and its credentials. It is not a sandbox: archived code runs with the
user's own file and network access, as an installed recipe does. Set ``JARVIS_ARCHIVED_REPLAY=0``
when a journal comes from somebody you would not run code for.
"""
import ast
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic

from . import gate, warm

ROOT = Path(__file__).resolve().parents[1]
VERSION = 1
ENTRY = "kit.study"
# One study may take TIMEOUT seconds. One tool call may spend BUDGET seconds on replays, which leaves an
# answer inside the 60 seconds that many clients wait for.
TIMEOUT = 30
BUDGET = 45
# An existing record always wins, so INSERT OR REPLACE cannot replace one either.
SCHEMA = """
CREATE TABLE IF NOT EXISTS method_archive (
    sha256 TEXT PRIMARY KEY, kind TEXT NOT NULL, body BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS method_archive_links (
    run_id TEXT PRIMARY KEY REFERENCES runs(id), closure_sha256 TEXT NOT NULL REFERENCES method_archive(sha256),
    origin TEXT NOT NULL, at TEXT NOT NULL);
""" + "".join(f"""
CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()} BEFORE {action} ON {table}
BEGIN SELECT RAISE(ABORT, 'Archived methods are append-only.'); END;
""" for table in ("method_archive", "method_archive_links") for action in ("UPDATE", "DELETE")) + "".join(f"""
CREATE TRIGGER IF NOT EXISTS {table}_keep BEFORE INSERT ON {table}
WHEN EXISTS (SELECT 1 FROM {table} WHERE {key}=NEW.{key}) BEGIN SELECT RAISE(IGNORE); END;
""" for table, key in (("method_archive", "sha256"), ("method_archive_links", "run_id")))
# One child runs every study of a closure and writes one line for each, so a study that stops the child is
# known by its position. The recipe's own prints must not reach the pipe that carries the results.
CHILD = """
import decimal, json, os, sys
out = os.fdopen(os.dup(1), "wb")
os.dup2(2, 1)
sys.path.insert(0, os.path.join(sys.argv[1], "code"))
from kit.study import analyze
def say(line):
    out.write(line.encode() + b"\\n")
    out.flush()
say("ready")
with open(os.path.join(sys.argv[1], "requests"), "rb") as requests:
    for request in requests:
        try:
            with decimal.localcontext():
                line = json.dumps([analyze(**json.loads(request))], allow_nan=False)
        except Exception:
            line = "[]"
        say(line)
"""


class ArchiveError(ValueError):
    """The archive cannot be written, or a replay did not complete."""
    code = "evidence_not_verified"


class Altered(ArchiveError):
    """Archived bytes are present and are not the ones that were saved."""


class Unavailable(ArchiveError):
    """There is no archived method to run."""


class Waiting(ArchiveError):
    """The replay was requested and has not run yet."""


def _normal(raw):
    return raw.replace(b"\r\n", b"\n")


def _manifest(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


# A server keeps running the modules it loaded, even after an upgrade replaces the files. Read the
# sources when the process starts, so that a later study is archived with the code that ran it.
_LOADED = {path: _normal(path.read_bytes()) for path in (ROOT / "kit").glob("*.py")}
_CLOSURES = {}


def _module(name):
    """The plugin file behind a dotted name, or None for the standard library and other packages."""
    base = ROOT.joinpath(*name.split("."))
    return next((path for path in (base.with_name(base.name + ".py"), base / "__init__.py")
                 if path in _LOADED or path.is_file()), None)


def _imports(source, package, every_depth):
    tree = ast.parse(source)
    if every_depth:
        nodes = ast.walk(tree)
    else:
        nodes, pending = [], list(tree.body)
        while pending:
            node = pending.pop()
            nodes.append(node)
            # A module-level try, if or class body runs on import. A function body does not.
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                pending.extend(ast.iter_child_nodes(node))
    for node in nodes:
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parents = package.split(".")
            parents = parents[:len(parents) - node.level + 1] if node.level else []
            base = ".".join([*parents, *([node.module] if node.module else [])])
            yield base
            yield from (f"{base}.{alias.name}" for alias in node.names)


def closure(module, recipe):
    """Map each plugin file that ``recipe`` needs to its bytes. ``recipe`` is the approved source."""
    key = module, sha256(recipe).digest()
    if key not in _CLOSURES:
        entry = "recipes." + module
        found, pending = {}, [ENTRY, entry]
        while pending:
            parts = pending.pop().split(".")
            for size in range(1, len(parts) + 1):
                name = ".".join(parts[:size])
                path = ROOT / "recipes" / (module + ".py") if name == entry else _module(name)
                if path is None or path in found:
                    continue
                if name != entry and path not in _LOADED:
                    _LOADED[path] = _normal(path.read_bytes())
                found[path] = recipe if name == entry else _LOADED[path]
                package = name if path.name == "__init__.py" else name.rpartition(".")[0]
                pending.extend(_imports(found[path], package, name == ENTRY or name.startswith("recipes.")))
        _CLOSURES[key] = {path.relative_to(ROOT).as_posix(): source for path, source in sorted(found.items())}
    return _CLOSURES[key]


def save(db, run_id, module, approved_sha256, origin):
    """Archive the installed method for one study, inside the caller's transaction."""
    from .study import ROOT as installed
    try:
        recipe = _normal((installed / "recipes" / (module + ".py")).read_bytes())
        if sha256(recipe).hexdigest() != approved_sha256:
            raise ArchiveError("The analysis method changed while the study was running. Run the study again.")
        files = closure(module, recipe)
    except (OSError, SyntaxError) as exc:
        raise ArchiveError(f"The code behind this study could not be archived: {exc}") from exc
    hashes = {name: sha256(source).hexdigest() for name, source in files.items()}
    manifest = _manifest({"version": VERSION, "entry": ENTRY + ".analyze", "recipe": f"recipes/{module}.py",
                          "python": platform.python_version(), "files": hashes})
    digest = sha256(manifest).hexdigest()
    db.db.executemany("INSERT INTO method_archive VALUES (?,?,?)",
                      [*((hashes[name], "source", source) for name, source in files.items()), (digest, "manifest", manifest)])
    # Shared records may be older than this study. Never link a study to one that is already damaged.
    Archive(db).open(digest)
    db.db.execute("INSERT INTO method_archive_links VALUES (?,?,?,?)",
                  (run_id, digest, origin, datetime.now(timezone.utc).isoformat()))


def link(db, run_id):
    """The study's closure digest and origin, or None. Journals from older versions have no such table."""
    try:
        row = db.db.execute("SELECT closure_sha256, origin FROM method_archive_links WHERE run_id=?", (run_id,)).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return None
    return dict(row) if row else None


class Archive:
    """One read of the archive. Studies that share a closure share its check."""

    def __init__(self, db):
        self.db, self.checked = db, {}

    def open(self, digest):
        """Return the manifest and its files after checking every byte."""
        if digest not in self.checked:
            try:
                self.checked[digest] = self._open(digest)
            except ArchiveError as exc:
                self.checked[digest] = exc
        if isinstance(self.checked[digest], ArchiveError):
            raise self.checked[digest]
        return self.checked[digest]

    def _body(self, digest):
        try:
            row = self.db.db.execute("SELECT body FROM method_archive WHERE sha256=?", (digest,)).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            row = None
        if row is None:
            return None
        body = row["body"] if isinstance(row["body"], bytes) else str(row["body"]).encode()
        if sha256(body).hexdigest() != digest:
            raise Altered("The archived method was altered: its content does not match its hash.")
        return body

    def _open(self, digest):
        body = self._body(digest)
        if body is None:
            raise Unavailable("The archived method for this study is missing from the journal.")
        manifest = json.loads(body)
        if manifest["version"] != VERSION:
            raise ArchiveError("The archived method was saved by a newer version of Jarvis.")
        files = {name: self._body(expected) for name, expected in manifest["files"].items()}
        absent = sorted(name for name, source in files.items() if source is None)
        if absent:
            raise Unavailable("Part of the archived method is missing from the journal: " + ", ".join(absent) + ".")
        if any(not name.endswith(".py") or not all(part.isidentifier() for part in name[:-3].split("/")) for name in files):
            raise Altered("The archived method was altered: it names a file outside its own folder.")
        return manifest, files

    def replay(self, digest, arguments, *, alone=False):
        """Return an archived result and whether other studies ran before it in the same child."""
        if os.environ.get("JARVIS_ARCHIVED_REPLAY", "1") == "0":
            raise Unavailable("Replay of archived methods is unavailable because JARVIS_ARCHIVED_REPLAY=0.")
        if not gate.replay_allowed():
            raise Unavailable("The policy does not let this request run archived code, so the result cannot be checked.")
        _, files = self.open(digest)
        if self.db.replays is None:
            raise ArchiveError("The archived method was not run here.")
        return self.db.replays.result(digest, files, json.dumps(arguments).encode(), alone)


_INCOMPLETE = "The archived method could not complete verification."
_HUNG_REASON = ("The archived method did not finish and has not finished for any other study since Jarvis started. "
                "It is not tried again until Jarvis restarts.")
# What this process learned from replays that stopped: the reason by study input, closures that never
# finished anything, and closures that did. Results themselves are kept in ``warm``.
_STOPPED, _HUNG, _WORKED = {}, set(), set()


class Replays:
    """The replays that one read of the journal needs.

    The reader asks for results while it holds a snapshot, closes it, lets ``run`` start the child
    processes and then reads again. So no journal lock is held while a child runs, and a result is only
    ever used for a study whose stored code and inputs are exactly the ones that were replayed.
    """

    def __init__(self):
        # Several reads in one tool call share their results and one budget. The later reads may hold a snapshot.
        call = warm._SCOPE.get()
        self.waiting = {}
        self.done, self.budget = ({}, {}) if call is None else call.setdefault("replays", ({}, {}))

    def result(self, digest, files, request, alone):
        key = warm.digest("archived-replay", digest, sha256(request).digest(), alone)
        found = self.done.get(key) or (warm.get(key) if warm.enabled() else None)
        if found is None and key in _STOPPED:
            found = _STOPPED[key], None
        if found is None and digest in _HUNG:
            found = _HUNG_REASON, None
        if found is None:
            # A replay that must run alone gets a batch of its own.
            self.waiting.setdefault((digest, key if alone else None), (files, {}))[1][key] = request
            raise Waiting("The archived method has not been run yet.")
        reason, value = found
        if reason:
            raise ArchiveError(reason)
        return value

    def run(self):
        """Run what was asked for. Return whether there was anything, so that the caller reads again."""
        waiting, self.waiting = self.waiting, {}
        for (digest, _), (files, requests) in waiting.items():
            self._batch(digest, files, requests)
        return bool(waiting)

    def _batch(self, digest, files, requests):
        self.budget.setdefault("until", monotonic() + BUDGET)
        requests, suspect = dict(requests), False
        while requests:
            keys = list(requests)
            if self.budget["until"] <= monotonic():
                late = (f"This request reached its limit of {BUDGET} seconds for running archived methods before this study "
                        "was done. Ask again to continue."), None
                self.done.update(dict.fromkeys(keys, late))
                return
            # After one study hangs, the next one gets less time to show that the method can finish at all.
            job = Job(list(requests.values()), TIMEOUT / 4 if suspect else TIMEOUT, self.budget["until"])
            _run(files, job)
            for position, (key, result) in enumerate(zip(keys, job.results)):
                del requests[key]
                if result:
                    _WORKED.add(digest)
                    self.done[key] = None, (result[0], position > 0)
                    if warm.enabled():
                        warm.put(key, self.done[key])
                else:
                    self._stop(key, _INCOMPLETE)
            if not requests or job.stopped == "budget":
                continue
            culprit = keys[len(job.results)]
            if job.stopped == "timeout":
                if digest not in _WORKED and (suspect or not job.ready):
                    _HUNG.add(digest)
                    self.done.update(dict.fromkeys(requests, (_HUNG_REASON, None)))
                    return
                self._stop(culprit, f"The archived method did not finish within {TIMEOUT} seconds. "
                                    "It is not tried again until Jarvis restarts.")
                del requests[culprit]
                suspect = digest not in _WORKED
            else:
                # Without a ready line the method cannot even load, whatever the study.
                for key in [culprit] if job.ready else keys:
                    self._stop(key, _INCOMPLETE)
                    del requests[key]

    def _stop(self, key, reason):
        self.done[key] = reason, None
        _STOPPED[key] = reason
        while len(_STOPPED) > 10000:
            _STOPPED.pop(next(iter(_STOPPED)), None)


class Job:
    """The studies for one child, and how far it came."""

    def __init__(self, requests, patience, until):
        self.requests, self.patience, self.until = requests, patience, until
        self.ready, self.results, self.stopped = False, [], None


def _run(files, job):
    """Run the studies in order in one child until it is done, stops or takes too long."""
    with TemporaryDirectory(prefix="jarvis-replay-", ignore_cleanup_errors=True) as folder:
        for name, source in files.items():
            path = Path(folder, "code", name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source)
        Path(folder, "requests").write_bytes(b"\n".join(job.requests))
        # Windows needs SYSTEMROOT to start Python. Some Linux builds need their library path.
        env = {name: os.environ[name] for name in ("SYSTEMROOT", "LD_LIBRARY_PATH") if name in os.environ}
        env.update(dict.fromkeys(("HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR"), folder))
        try:
            child = subprocess.Popen([sys.executable, "-I", "-B", "-c", CHILD, folder], cwd=folder, env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            job.stopped = "crash"
            return
        lines = Queue()
        # A blocking read has no timeout on Windows, so a thread does the reading.
        reader = Thread(target=_pump, args=(child.stdout, lines), daemon=True)
        reader.start()
        try:
            while len(job.results) < len(job.requests):
                left = job.until - monotonic()
                patience = job.patience if job.ready and not job.results else TIMEOUT
                line = lines.get(timeout=max(0, min(patience, left)))
                if not line.endswith(b"\n"):
                    job.stopped = "crash"
                    return
                if job.ready:
                    job.results.append(json.loads(line))
                else:
                    job.ready = True
        except Empty:
            job.stopped = "budget" if left < patience else "timeout"
        finally:
            child.kill()
            child.wait()
            reader.join(5)
            if not reader.is_alive():
                child.stdout.close()


def _pump(stream, lines):
    for line in stream:
        lines.put(line)
    lines.put(b"")

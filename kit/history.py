"""Operator-enrolled exposure authority. See docs/history.md.

The register, witness, latest commit marker and participating positions
commit in one SQLite rollback-journal transaction.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Lock
import uuid

from .store import digest

ENV = "JARVIS_EXPOSURE_AUTHORITY"
ANCHOR = "JARVIS_HISTORY_ANCHOR"
OLD_ACTIVE, OLD_WITNESS, RETIRED = 4, 5, 6
ACTIVE, WITNESS = 7, 8  # A previous writer must not advance a history without its marker.
SMALL = ("looks", "study_receipts", "standing_marks", "participants", "reservations",
         "resolved_imports", "import_ranges", "prior_origins")
MEMBER_FILE = "jarvis-history-position.sqlite3"


def configured():
    return bool(os.environ.get(ENV, "").strip())


def stop(reason):
    from .exposure import Unavailable
    raise Unavailable(reason + " No holdout is opened without the selected history. See docs/history.md.")


def _exists(c, schema, table):
    return bool(c.execute(f"SELECT 1 FROM {schema}.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def _member(db):
    if db is None or db.db is None or not _exists(db.db, "main", "exposure_binding"):
        return None
    found = db.db.execute("SELECT authority, participant FROM exposure_binding").fetchall()
    if len(found) != 1:
        stop("This records folder's history binding is incomplete.")
    return tuple(found[0])


def ordinary_path(path):
    """A small, separate high water mark, next to a shared ordinary register."""
    path = Path(path).resolve()
    return path.with_name(path.name + ".checkpoint")


def _marker_exists(path):
    """An interrupted first attach can leave an empty file with no commit."""
    marker = Path(str(Path(path).resolve()) + ".latest")
    return marker.is_symlink() or marker.exists() and (not marker.is_file() or marker.stat().st_size > 0)


def _identity(c, schema="main"):
    if not _exists(c, schema, "register_identity"):
        return None
    rows = c.execute(f"SELECT token FROM {schema}.register_identity").fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str) or len(rows[0][0]) != 64:
        stop("The shared register identity is damaged.")
    return rows[0][0]


def _ordinary(db):
    if db is None or db.db is None or not _exists(db.db, "main", "shared_history"):
        return None
    rows = db.db.execute("SELECT token,look,part FROM shared_history ORDER BY slot DESC LIMIT 1").fetchall()
    if len(rows) != 1 or not all(isinstance(s, str) and len(s) == 64 for s in rows[0]):
        stop("The records of the shared register are incomplete.")
    return tuple(rows[0])


def _ordinary_marker(c):
    # Keep the original basename when the register and its checkpoint are
    # renamed. An ordinary history cannot direct a client to another directory.
    if "marker" not in {r[1] for r in c.execute("PRAGMA progress.table_info(last_commit)")}:
        return None
    rows = c.execute("SELECT marker FROM progress.last_commit").fetchall()
    if len(rows) != 1:
        stop("The shared checkpoint has lost its latest commit location.")
    name = rows[0][0]
    if not isinstance(name, str) or Path(name).name != name or ":" in name or not name.endswith(".latest"):
        stop("The shared checkpoint has an invalid latest commit location.")
    return _path_for(c, "main").with_name(name)


def ordinary_attach(c, path, db, shared, *, writing=False):
    """The independent operator-managed authority supersedes this small continuity check.
    Existing ordinary files without either marker may begin recording on their next write.
    """
    if not shared:
        if writing and _ordinary(db):
            stop("No shared register of looks is set. Reconnect the previous register before starting new work.")
        return False
    file = ordinary_path(path)
    if (file.exists() and (not file.is_file() or file.samefile(path))) or file.is_symlink():
        stop("The adjacent history checkpoint must be a separate regular file.")
    if not file.exists():
        if _ordinary(db) or _identity(c) or _marker_exists(path):
            stop("The adjacent checkpoint is missing. Restore it alongside the shared exposure register or reconnect both files.")
        if not writing:
            return False
        from . import exposure
        if exposure._format(c) not in (exposure.FORMAT, exposure.PROFIT_FORMAT) and not _empty(c, "main"):
            return False  # Let the caller report the unsuitable primary without creating another file.
    _attach(c, file, "progress", "rwc" if writing else "ro")
    marker = _ordinary_marker(c)
    if marker is not None:
        _attach_marker(c, marker, "rw" if writing else "ro")
    else:
        first = Path(str(path.resolve()) + ".latest")
        if writing:
            _attach_marker(c, first, "rwc")
        elif _marker_exists(path):
            stop("An older shared checkpoint may have replaced its current copy. Check for rollback.")
    return True


def _position(c):
    row = c.execute("SELECT seq,look,part FROM looks ORDER BY seq DESC LIMIT 1").fetchone()
    return tuple(row) if row else (0, "", "")


def _anchor(c, token, count=None):
    """Bind the history and its ordered, append-only reservations. Later appends are legitimate."""
    last = _position(c)[0]
    if count is None:
        count = last
    if not token or count > last:
        stop("The selected register lacks observations covered by the saved history anchor.")
    rows = c.execute("SELECT seq,look,part,role,data,status FROM main.looks WHERE seq<=? ORDER BY seq", (count,))
    return f"{count}." + digest(["jarvis-history-v1", token, rows.fetchall()])


def _check_anchor(c, token):
    expected = os.environ.get(ANCHOR)
    if expected is None:
        return
    number, _, proof = expected.partition(".")
    if (not 1 <= len(number) <= 19 or not number.isascii() or not number.isdecimal()
            or len(proof) != 64 or _anchor(c, token, int(number)) != expected):
        stop("The saved history anchor does not match. Reconcile the original registers and records before continuing.")


def _ranges(c, schema):
    c.execute(f"CREATE TABLE IF NOT EXISTS {schema}.import_ranges(first INTEGER PRIMARY KEY,last INTEGER NOT NULL)")


def _origins(c, schema):
    c.execute(f"CREATE TABLE IF NOT EXISTS {schema}.prior_origins(seq INTEGER PRIMARY KEY, token TEXT)")


def _earlier_ordinary(c, schema="main"):
    return _identity(c, schema) is not None and not _exists(c, schema, "history_head") and not _exists(c, schema, "prior_origins")


def imported(c, before):
    """A later reservation has known order. Newly disclosed history does not."""
    last = _position(c)[0]
    if last > before:
        _ranges(c, "main")
        c.execute("INSERT INTO main.import_ranges VALUES (?,?)", (before + 1, last))


def reconciled_imports(c, looks):
    """Earlier writers copied reservations without recording the import.

    A matching original register establishes their origin even on a zero-row
    reconciliation. Leave any intervening shared reservations in their own order.
    """
    if not looks:
        return
    _ranges(c, "main")
    c.execute("INSERT OR IGNORE INTO main.import_ranges "
              "SELECT min(seq), max(seq) FROM (SELECT seq, seq-row_number() OVER (ORDER BY seq) AS batch "
              "FROM main.looks WHERE look IN (SELECT value FROM json_each(?))) GROUP BY batch",
              (json.dumps(looks),))


def ordinary_check(c, db, *, writing=False):
    """Verify the same history after locking, even if the main database was restored."""
    token = _identity(c)
    previous = _ordinary(db)
    initialized = _exists(c, "progress", "last_commit")
    if not token and not previous and not initialized:
        if ANCHOR in os.environ and db is not None:
            stop("The selected register has no identity for the saved history anchor.")
        if c.execute("SELECT 1 FROM progress.sqlite_master").fetchone():
            stop("The adjacent checkpoint is another kind of file.")
        if not writing:
            return None
        token = digest(["shared", uuid.uuid4().hex])
        c.execute("CREATE TABLE register_identity(token TEXT PRIMARY KEY) WITHOUT ROWID")
        c.execute("INSERT INTO register_identity VALUES (?)", (token,))
        c.execute("CREATE TABLE progress.last_commit(slot INTEGER PRIMARY KEY CHECK(slot=1),token TEXT NOT NULL, "
                  "seq INTEGER NOT NULL, look TEXT NOT NULL, part TEXT NOT NULL)")
    elif not initialized or not token or previous and previous[0] != token:
        stop("The shared register and checkpoint belong to different histories. Restore the matching pair.")
    else:
        rows = c.execute("SELECT token,seq,look,part FROM progress.last_commit").fetchall()
        if len(rows) != 1 or rows[0][0] != token:
            stop("The shared register no longer matches its checkpoint. Restore the current pair.")
        _, seq, look, part = rows[0]
        if seq and not c.execute("SELECT 1 FROM looks WHERE seq=? AND look=? AND part=?", (seq, look, part)).fetchone():
            stop("The shared register is older than the last recorded observation. Restore its current copy.")
    if previous:
        _require_looks(c, db)
    marker = _ordinary_marker(c) if initialized else None
    if marker is not None:
        if not _exists(c, "main", "history_head"):
            stop("The shared register predates the latest commit. Restore the current copy.")
        _check_marker(c, marker, "progress.last_commit", "main.history_head")
    elif _exists(c, "main", "history_head"):
        stop("The shared checkpoint predates the latest commit. Restore the current copy.")
    elif writing:
        _new_marker(c, token)
        if initialized:
            _ranges(c, "main")
            _origins(c, "main")
            c.execute("INSERT INTO main.prior_origins(seq) SELECT seq FROM main.looks")
        c.execute("CREATE TABLE main.history_head(token TEXT PRIMARY KEY, revision TEXT NOT NULL) WITHOUT ROWID")
        c.execute("ALTER TABLE progress.last_commit ADD COLUMN marker TEXT")
        c.execute("ALTER TABLE progress.last_commit ADD COLUMN revision TEXT")
    if db is not None:
        _check_anchor(c, token)
    return token


def _require_looks(c, db, *, joining=False):
    for look, part in db.db.execute("SELECT look,part FROM shared_history"):
        if not c.execute("SELECT 1 FROM main.looks WHERE look=? AND part=?", (look, part)).fetchone():
            if joining:
                stop("Merge the previous shared register of this records folder before joining. Its recorded observations are missing.")
            stop("The shared register has lost a look recorded by this journal. Restore the current history.")


def begin_append(c):
    """Require a writer that advances the checkpoint. Older readers can still read.

    SQLite serializes writers. The permit is created and removed in one transaction
    and is never visible to a different process, even after an interrupted append.
    """
    c.execute("CREATE TABLE IF NOT EXISTS checkpoint_writer (slot INTEGER PRIMARY KEY CHECK(slot=1))")
    c.execute("CREATE TRIGGER IF NOT EXISTS checkpoint_required BEFORE INSERT ON looks "
              "WHEN NOT EXISTS (SELECT 1 FROM checkpoint_writer WHERE slot=1) "
              "BEGIN SELECT RAISE(ABORT, 'Use a Jarvis writer that updates the shared checkpoint.'); END")
    c.execute("INSERT INTO checkpoint_writer VALUES (1)")


def advance(c, token, *, changed):
    if token:
        if changed or not c.execute("SELECT 1 FROM progress.last_commit WHERE revision IS NOT NULL").fetchone():
            _atomic(c)
            revision = uuid.uuid4().hex
            c.execute("INSERT OR REPLACE INTO progress.last_commit VALUES (1,?,?,?,?,?,?)",
                      (token, *_position(c), _path_for(c, "latest").name, revision))
            c.execute("INSERT OR REPLACE INTO main.history_head VALUES (?,?)", (token, revision))
            c.execute("UPDATE latest.history_head SET revision=?", (revision,))
        c.execute("DELETE FROM checkpoint_writer")


def register_id(c):
    return _scope(c, "main", ACTIVE) if configured() else _identity(c)


def bind(db, identity, look, part):
    """Append the journal's reservation before a calculation can see rows."""
    if db.db is None:
        return
    def save():
        if member := _member(db):
            if identity != member[0]:
                stop("The enrollment changed before the journal could save the reservation.")
            db.db.execute("INSERT OR IGNORE INTO history_reservations VALUES (?,?)", (look, part))
            if not db.db.execute("SELECT 1 FROM history_reservations WHERE look=? AND part=?", (look, part)).fetchone():
                stop("The enrolled journal has a different reservation for this look.")
            return
        before = _ordinary(db)
        if before and before[0] != identity:
            stop("Another client used a different shared register for this folder. Reconcile both before continuing.")
        if not before:
            db.db.execute("CREATE TABLE shared_history (slot INTEGER PRIMARY KEY, token TEXT NOT NULL, look TEXT NOT NULL UNIQUE, part TEXT NOT NULL)")
            # Some legacy clients continued training after a refused register
            # append. Stop their study insert on this participating journal too.
            db.db.execute("CREATE TRIGGER shared_study_writer BEFORE INSERT ON runs WHEN new.action='study' "
                          "BEGIN SELECT CASE WHEN jarvis_history_writer_084()!=1 THEN RAISE(ABORT, 'The shared history requires Jarvis 0.8.4.') END; END")
        db.db.execute("INSERT OR IGNORE INTO shared_history(token,look,part) VALUES (?,?,?)", (identity, look, part))
        if not db.db.execute("SELECT 1 FROM shared_history WHERE look=? AND token=? AND part=?", (look, identity, part)).fetchone():
            stop("The journal and shared register disagree on the reserved observations.")
    if db.db.in_transaction:
        save()
    else:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            save()


def bind_import(state, token, links):
    """A successful explicit reconciliation joins this folder to the selected ordinary history.

    The register commits first. A failed journal step leaves a conservative reservation.
    Retrying imports only missing looks and completes the binding before reporting success.
    """
    from types import SimpleNamespace
    if not token or not links:
        return
    target = (Path(state) / "journal.sqlite3").resolve().as_uri() + "?mode=rw"
    try:
        with closing(sqlite3.connect(target, uri=True, timeout=30)) as c, c:
            c.execute("BEGIN IMMEDIATE")
            db = SimpleNamespace(db=c)
            if _member(db):
                stop("This journal joined an independent checkpoint. Reconnect its enrolled history.")
            for look, part in links:
                bind(db, token, look, part)
    except (sqlite3.Error, OSError):
        stop("The looks were reserved but the journal could not confirm them. Reconnect the original files and retry add-looks.")


def require(db, path, shared):
    """Never recreate an empty register when the host expected the managed pair."""
    member = _member(db)
    if ANCHOR in os.environ and (not shared or not path.is_file() or
                                not configured() and not ordinary_path(path).is_file()):
        stop("Reconnect the shared register and checkpoint covered by the saved history anchor.")
    if member and not configured():
        stop(f"This folder uses an enrolled register. Reconnect {ENV} and JARVIS_EXPOSURE_FILE.")
    if not configured():
        if not shared and _ordinary(db):
            stop("No shared register of looks is set. Reconnect the original shared register before continuing.")
        if shared and not path.is_file() and (ordinary_path(path).exists() or _marker_exists(path) or _ordinary(db)):
            stop("The selected shared register is missing or belongs to another version. Reconnect the current register and checkpoint instead of creating an empty replacement.")
        return
    if db.db is not None and not member:
        stop("This records folder has yet to join the history. Run python -m kit.history join for this folder.")
    witness = Path(os.environ[ENV].strip())
    if not shared or not path.is_file() or not witness.is_absolute() or not witness.is_file() or path.samefile(witness):
        stop(f"Name two separate, existing files with JARVIS_EXPOSURE_FILE and {ENV}.")
    if db.db is not None:
        from .exposure import _folder
        if witness.resolve().is_relative_to(_folder(db).resolve()):
            stop("Keep the exposure authority outside all records folders.")


def _attach(c, path, schema, mode):
    c.execute(f"ATTACH DATABASE ? AS {schema}", (path.resolve().as_uri() + "?mode=" + mode,))
    if mode != "ro":
        c.execute(f"PRAGMA {schema}.synchronous=FULL")


def _atomic(c):
    for _, name, _ in c.execute("PRAGMA database_list"):
        if name != "temp" and c.execute(f"PRAGMA {name}.journal_mode").fetchone()[0] != "delete":
            stop("A shared history write requires SQLite rollback journals. Close other clients and use verified copies in DELETE mode.")


def _position_path(db):
    from .exposure import _folder
    return _folder(db).resolve() / MEMBER_FILE


def _path_for(c, schema):
    return next(Path(f) for _, name, f in c.execute("PRAGMA database_list") if name == schema)


def _latest_path(c):
    """Only the operator's witness knows where an external marker lives."""
    if not _exists(c, "witness", "latest_location"):
        stop("This checkpoint has no latest commit marker. For a previous format, use history upgrade on verified copies.")
    rows = c.execute("SELECT path FROM witness.latest_location").fetchall()
    if len(rows) != 1 or not isinstance(rows[0][0], str):
        stop("The checkpoint has an invalid latest commit location.")
    location = rows[0][0]
    return Path(location) if location else Path(str(_path_for(c, "witness")) + ".latest")


def _attach_latest(c, mode, *, initial=False, latest=None):
    if initial:
        if _marker_exists(_path_for(c, "witness")):
            stop("A latest commit already exists for this checkpoint. Check for rollback before starting another history.")
        path = Path(latest) if latest is not None else Path(str(_path_for(c, "witness")) + ".latest")
    else:
        path = _latest_path(c)
        if latest is not None and Path(latest) != path:
            stop("Reconnect the original latest commit marker. Its location is fixed at enrollment.")
    _attach_marker(c, path, "rwc" if initial else "ro" if mode == "ro" else "rw")


def _attach_marker(c, path, mode, schema="latest"):
    expected = os.environ.get("JARVIS_PORTABLE_LATEST")
    if schema == "latest" and expected and path != Path(expected):
        stop("The latest commit marker differs from the portable selection.")
    others = [Path(file) for _, name, file in c.execute("PRAGMA database_list") if name != "temp"]
    _paths(*others, path)
    if (path.resolve() != path or path.is_symlink() or path.exists() and path.stat().st_nlink != 1
            or any(path == Path(str(other) + ext) or other == Path(str(path) + ext)
                   for other in others for ext in ("-journal", "-wal", "-shm"))):
        stop("Use a separate regular file for the latest commit marker.")
    if mode != "rwc" and not path.is_file():
        stop("The latest commit marker is missing. Reconnect the current independent copy.")
    _attach(c, path, schema, mode)


def _new_marker(c, token):
    if not _empty(c, "latest"):
        stop("The latest commit file already contains data. Check for rollback before using an earlier history.")
    c.execute("CREATE TABLE latest.history_head(token TEXT PRIMARY KEY, revision TEXT NOT NULL) WITHOUT ROWID")
    c.execute("INSERT INTO latest.history_head VALUES (?, '')", (token,))


def _enable_latest(c, latest, predecessor=None):
    _new_marker(c, c.execute("SELECT token FROM main.exposure_scope").fetchone()[0])
    c.execute("CREATE TABLE witness.latest_location(path TEXT NOT NULL, predecessor TEXT)")
    c.execute("INSERT INTO witness.latest_location VALUES (?,?)", (str(latest) if latest is not None else "", predecessor))
    for side, version in (("main", ACTIVE), ("witness", WITNESS)):
        c.execute(f"ALTER TABLE {side}.exposure_scope ADD COLUMN revision TEXT NOT NULL DEFAULT ''")
        c.execute(f"CREATE TABLE IF NOT EXISTS {side}.resolved_imports(look TEXT PRIMARY KEY) WITHOUT ROWID")
        _origins(c, side)
        _ranges(c, side)
        c.execute(f"PRAGMA {side}.user_version={version}")


def _advance_latest(c):
    # Branches can have exactly the same number of studies. Give each commit
    # its own identity, even if only the list of participants changed.
    revision = uuid.uuid4().hex
    for table in ("main.exposure_scope", "witness.exposure_scope", "latest.history_head"):
        c.execute(f"UPDATE {table} SET revision=?", (revision,))


def _check_marker(c, path, *tables):
    if path != _path_for(c, "latest") or not _exists(c, "latest", "history_head"):
        stop("Reconnect the original latest commit marker. The marker is missing or incomplete.")
    head = c.execute("SELECT token,revision FROM latest.history_head").fetchall()
    if (len(head) != 1 or not isinstance(head[0][1], str) or len(head[0][1]) != 32
            or any(head != c.execute(f"SELECT token,revision FROM {table}").fetchall() for table in tables)):
        stop("The history disagrees with its latest commit. Check for rollback and restore the current matching files.")


def _locator(c, path):
    # A complete portable layout can move together. Locations never go in the
    # shared register. Only the operator's private checkpoint carries this map.
    parent = _path_for(c, "witness").parent
    return str(path.relative_to(parent) if path.is_relative_to(parent) else path)


def _recorded_path(c, text):
    path = Path(text)
    if path.name != MEMBER_FILE or ".." in path.parts or (path.anchor and not path.is_absolute()):
        stop("A member receipt location is invalid. Restore the enrolled checkpoint.")
    return path if path.is_absolute() else _path_for(c, "witness").parent / path


def _receipt(c, schema):
    if not _exists(c, schema, "history_position"):
        stop("An enrolled folder is missing its history position. Restore the matching records and checkpoint.")
    rows = c.execute(f"SELECT token, participant, stamp FROM {schema}.history_position").fetchall()
    if len(rows) != 1 or any(not isinstance(x, str) or len(x) != 64 for x in rows[0]):
        stop("The enrolled history position is incomplete. Restore the matching records.")
    return tuple(rows[0])


def _require_position(path):
    if not path.is_file() or path.is_symlink() or path.resolve() != path or path.stat().st_nlink != 1:
        stop("An enrolled records folder is unavailable. Reconnect the current folders or confirm a move with history join.")


def _metadata_only(action, table, column, schema, source):
    if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION):
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and schema == "main" and not source and (
            table == "exposure_binding" and column in ("authority", "participant", "roster")
            or table == "history_reservations" and column in ("look", "part")):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _corroborate(c, token, participant, position, attached, ids):
    """Even with every external position restored, an enrolled journal can disprove freshness.

    The enrollment transaction sees its own uncommitted journal. Other connections
    may read only the two tables of enrollment and reservation digests.
    """
    def check(reader, schema):
        rows = reader.execute(f"SELECT authority,participant,roster FROM {schema}.exposure_binding").fetchall()
        if len(rows) != 1 or rows[0][:2] != (token, participant):
            stop("An enrolled journal and its position belong to different histories. Restore the current records.")
        try:
            roster = json.loads(rows[0][2])
            intact = isinstance(roster, list) and participant in roster and set(roster) <= ids
        except (ValueError, TypeError):
            intact = False
        if not intact:
            stop("An enrolled journal records a different group of folders. Check for rollback and restore the current history.")
        for ref in reader.execute(f"SELECT look,part FROM {schema}.history_reservations"):
            if not c.execute("SELECT 1 FROM main.looks WHERE look=? AND part=?", ref).fetchone():
                stop("An enrolled journal has an observation missing from this history. Check for rollback and restore the current files.")

    journal = position.with_name("journal.sqlite3")
    _require_position(journal)
    for schema in ("records", "peer_records"):
        if attached.get(schema) == journal:
            check(c, schema)
            return
    with closing(sqlite3.connect(journal.as_uri() + "?mode=ro", uri=True, timeout=5)) as reader:
        reader.set_authorizer(_metadata_only)
        reader.execute("BEGIN")
        check(reader, "main")


def _check_positions(c, token, member):
    """A different participant can invalidate a matching but old pair, even during read-only readiness.

    The main read lock (or write lease) serializes this check with a register commit.
    """
    if not _exists(c, "witness", "member_locations") or not all(
            _exists(c, side, "member_positions") for side in ("main", "witness")):
        stop("This checkpoint lacks participant receipts. Reconcile the current original histories before using it.")
    ids = {r[0] for r in c.execute("SELECT id FROM main.participants")}
    registered = dict(c.execute("SELECT participant, location FROM witness.member_locations"))
    entries = {p: (ref, mark) for p, ref, mark in c.execute("SELECT * FROM main.member_positions")}
    if (ids != set(registered) or ids != set(entries)
            or _count(c, "witness", "member_positions") != len(entries)
            or c.execute("SELECT * FROM main.member_positions EXCEPT SELECT * FROM witness.member_positions LIMIT 1").fetchone()):
        stop("The checkpoint and register disagree on history positions. Check for a rollback and reconnect the current files.")
    attached = {name: Path(file) for _, name, file in c.execute("PRAGMA database_list")}
    coordinator = _receipt(c, "coordinator")[1] if "coordinator" in attached else None
    if coordinator is not None and coordinator not in ids:
        stop("The enrollment changed before the member receipts could be checked. Retry the operation.")
    for participant, (reference, stamp) in entries.items():
        location = registered[participant]
        if not isinstance(location, str) or digest([token, participant, location]) != reference:
            stop("An enrolled member location has changed unexpectedly. Reconnect the original checkpoint.")
        path = _recorded_path(c, location)
        if participant == coordinator:
            if path != attached["coordinator"]:
                stop("The enrollment changed during the operation. Retry with the current folders.")
            _require_position(path)
            got = _receipt(c, "coordinator")
        elif "member" in attached and member and member[1] == participant:
            current = attached["member"]
            _require_position(current)
            if current != path and path.exists() and not current.samefile(path):
                stop("Two records folders claim the same enrollment. Keep the current original and join a new folder separately.")
            path = current
            got = _receipt(c, "member")
        else:
            _require_position(path)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as other:
                got = _receipt(other, "main")
        if got != (token, participant, stamp):
            stop("The register, checkpoint and enrolled records disagree on a history position. A rollback may have lost observations. "
                 "Restore the current matching files before continuing.")
        if attached["latest"].is_relative_to(path.parent):
            stop("Keep the latest commit marker outside every records folder.")
        _corroborate(c, token, participant, path, attached, ids)


def _advance_position(c, token, participant, schema="member"):
    path = _path_for(c, schema)
    location = _locator(c, path)
    prior = c.execute("SELECT location FROM witness.member_locations WHERE participant=?", (participant,)).fetchone()
    if prior and prior[0] == location and not c.total_changes:
        return
    stamp = digest([token, participant, uuid.uuid4().hex])
    c.execute(f"INSERT OR REPLACE INTO {schema}.history_position VALUES (1,?,?,?)", (token, participant, stamp))
    c.execute("INSERT OR REPLACE INTO witness.member_locations VALUES (?,?)", (participant, location))
    for schema in ("main", "witness"):
        c.execute(f"INSERT OR REPLACE INTO {schema}.member_positions VALUES (?,?,?)",
                  (participant, digest([token, participant, location]), stamp))


def _attach_peer(c, exclude=None, *, offline=False):
    """A different existing member witnesses additions, including changes to the list of members."""
    if not _exists(c, "witness", "member_locations"):
        stop("This checkpoint lacks member receipts. Restore the current independent history.")
    peer = c.execute("SELECT participant, location FROM witness.member_locations WHERE participant!=? "
                     "ORDER BY participant LIMIT 1", (exclude or "",)).fetchone()
    if peer:
        known = c.execute("SELECT reference FROM main.member_positions WHERE participant=?", (peer[0],)).fetchone()
        if not known or known[0] != digest([_scope(c, "main", ACTIVE), *peer]):
            stop("The enrolled locations disagree. Check for rollback and restore the current matching register and checkpoint.")
        previous = _recorded_path(c, peer[1])
        _require_position(previous)
        _attach(c, previous, "coordinator", "rw")
        if offline:
            from . import gate
            if gate.marked(previous.parent):
                stop("Prepare the exposure history on offline copies before policy activation.")
            journal = previous.with_name("journal.sqlite3")
            _require_position(journal)
            _attach(c, journal, "peer_records", "rw")


def attach(c, path, *, writing, db=None):
    """Open the existing witness. Ordinary registers have no witness."""
    if not configured():
        return False
    witness = Path(os.environ[ENV].strip())
    if not witness.is_absolute() or not witness.is_file() or path.samefile(witness):
        stop(f"Reconnect the separate history checkpoint named by {ENV}.")
    _attach(c, witness, "witness", "rw" if writing else "ro")
    _attach_latest(c, "rw" if writing else "ro")
    member = _member(db)
    if member:
        receipt = _position_path(db)
        _require_position(receipt)
        _attach(c, receipt, "member", "rw" if writing else "ro")
    if writing:
        _attach_peer(c, member[1] if member else None)
        _atomic(c)
    return True


def _scope(c, schema, version):
    from .exposure import APPLICATION_ID
    if (c.execute(f"PRAGMA {schema}.application_id").fetchone()[0] != APPLICATION_ID
            or c.execute(f"PRAGMA {schema}.user_version").fetchone()[0] != version
            or not _exists(c, schema, "exposure_scope")):
        stop("A register belongs to another reader or has not been enrolled.")
    entries = c.execute(f"SELECT token FROM {schema}.exposure_scope").fetchall()
    if len(entries) != 1 or not isinstance(entries[0][0], str) or len(entries[0][0]) != 64:
        stop("A register's history identifier is damaged.")
    return entries[0][0]


def _count(c, schema, table):
    return c.execute(f"SELECT count(*) FROM {schema}.{table}").fetchone()[0]


def _journal_claims(c, db, participant, *, add):
    """Track studies and jobs by digest. Keep an interrupted reservation even if no result was produced."""
    if not participant:
        return
    from .exposure import _own_looks
    owned = {key for key, _ in _own_looks(db)}
    saved = {row[0] for row in c.execute("SELECT look FROM main.reservations WHERE participant=?", (participant,))}
    if saved - owned:
        stop("This records folder lacks studies or jobs already known to the independent history. Restore the current records or start a separate new folder.")
    if not add and owned - saved:
        # A completed participant study must have been reserved. Also ask the
        # journal when its member receipt was restored along with both central files.
        from .exposure import _shared_studies
        registered = set(_shared_studies(db))
        if registered - saved:
            stop("This journal has a study missing from the enrolled history. Check for rollback and restore all current files.")
    if add:
        c.executemany("INSERT OR IGNORE INTO main.reservations SELECT ?,look FROM main.looks WHERE look=?",
                      ((participant, key) for key in sorted(owned - saved)))


_checked, _cache_lock = set(), Lock()


def _generation(c):
    """Identify a verified, committed pair under SQLite's read locks.

    Rollback mode ensures the database itself holds every committed page. The
    change counter or inode change time advances even with a restored modification time.
    Always recheck uncommitted work, WAL files and interrupted transactions.
    """
    from .exposure import _file_stamp
    if c.total_changes or not c.in_transaction:
        return None
    versions = []
    for _, name, path in c.execute("PRAGMA database_list"):
        if name in ("main", "witness"):
            if c.execute(f"PRAGMA {name}.journal_mode").fetchone()[0] != "delete" or os.path.exists(path + "-journal"):
                return None
            versions.append((name, path, _file_stamp(path)))
    return tuple(versions) if len(versions) == 2 else None


def verify(c, db=None, *, joining=None):
    """Check direction, content and membership before accepting even a preview."""
    from .exposure import damaged
    token = _scope(c, "main", ACTIVE)
    if token != _scope(c, "witness", WITNESS):
        stop("The selected register and independent history belong to different groups.")
    member = _member(db)
    if member:
        if member[0] != token or not c.execute("SELECT 1 FROM main.participants WHERE id=?", (member[1],)).fetchone():
            stop("This folder belongs to another exposure history. Reconnect its authority.")
        _journal_claims(c, db, member[1], add=False)
    for table in SMALL:
        if (_count(c, "main", table) != _count(c, "witness", table)
                or c.execute(f"SELECT * FROM main.{table} EXCEPT SELECT * FROM witness.{table} LIMIT 1").fetchone()):
            stop("The selected register and independent history differ. Check for a rollback and restore the current copy.")
    _check_positions(c, token, (token, joining) if joining else member)
    _check_marker(c, _latest_path(c), "main.exposure_scope", "witness.exposure_scope")
    _check_anchor(c, token)
    generation = _generation(c)
    with _cache_lock:
        checked = generation in _checked
    if not checked:
        if (_count(c, "main", "seen") != _count(c, "witness", "seen") or damaged(c)
                or c.execute("SELECT 1 FROM main.seen a WHERE NOT EXISTS (SELECT 1 FROM witness.seen b WHERE b.digest=a.digest AND b.part=a.part) LIMIT 1").fetchone()):
            stop("The history of used data is damaged or differs from its checkpoint.")
        if generation:
            with _cache_lock:
                if len(_checked) >= 16:
                    _checked.clear()
                _checked.add(generation)
    return _count(c, "main", "looks")


def replicate(c, last, db=None, participant=None):
    """Advance all participants and the latest marker under the same write lock."""
    member = _member(db)
    _journal_claims(c, db, participant or (member[1] if member else None), add=True)
    schemas = {name for _, name, _ in c.execute("PRAGMA database_list")}
    coordinated = "coordinator" in schemas
    if (member or participant) and _count(c, "main", "participants") > 1 and not coordinated and c.total_changes:
        stop("The set of enrolled folders changed during the operation. Check the locations and retry.")
    c.execute("INSERT INTO witness.looks SELECT * FROM main.looks WHERE seq>? ORDER BY seq", (last,))
    c.execute("INSERT OR IGNORE INTO witness.seen SELECT digest,part FROM main.seen WHERE part IN (SELECT part FROM main.looks WHERE seq>?)", (last,))
    for table in SMALL[1:]:
        c.execute(f"INSERT OR IGNORE INTO witness.{table} SELECT * FROM main.{table}")
    if participant or member:
        _advance_position(c, _scope(c, "main", ACTIVE), participant or member[1])
    if coordinated:
        token, peer, _ = _receipt(c, "coordinator")
        _advance_position(c, token, peer, "coordinator")
    # Only offline join and merge attach journals for writing. A surviving
    # member can then remember an entire missing folder or a retired register.
    for schema in ("records", "peer_records"):
        if schema in schemas:
            roster = c.execute("SELECT json_group_array(id) FROM main.participants").fetchone()[0]
            c.execute(f"UPDATE {schema}.exposure_binding SET roster=? WHERE roster<>?", (roster, roster))
            c.execute(f"INSERT OR IGNORE INTO {schema}.history_reservations SELECT look,part FROM main.looks WHERE seq>?", (last,))
    if c.total_changes:
        _advance_latest(c)


def retired_here(earlier, db):
    member = _member(db)
    return bool(member and member[0] == _scope(earlier, "main", RETIRED))


def _stamp(c, schema, token, version):
    c.execute(f"CREATE TABLE {schema}.exposure_scope (token TEXT NOT NULL PRIMARY KEY) WITHOUT ROWID")
    c.execute(f"INSERT INTO {schema}.exposure_scope VALUES (?)", (token,))
    c.execute(f"PRAGMA {schema}.user_version={version}")


def _managed_tables(c, schema, token, version):
    from .exposure import _receipts
    _stamp(c, schema, token, version)
    _receipts(c, schema)
    if version == ACTIVE:
        # The managed format itself now excludes all pre-enrollment writers.
        c.execute(f"DROP TRIGGER IF EXISTS {schema}.checkpoint_required")
        c.execute(f"DROP TABLE IF EXISTS {schema}.checkpoint_writer")
        c.execute(f"DROP TABLE IF EXISTS {schema}.history_head")
        c.execute(f"CREATE INDEX {schema}.parts_by_digest ON seen(part, digest)")
    c.execute(f"CREATE TABLE IF NOT EXISTS {schema}.standing_marks (id TEXT PRIMARY KEY, journal TEXT NOT NULL) WITHOUT ROWID")
    c.execute(f"CREATE TABLE {schema}.participants (id TEXT PRIMARY KEY) WITHOUT ROWID")
    c.execute(f"CREATE TABLE {schema}.reservations (participant TEXT NOT NULL, look TEXT NOT NULL, PRIMARY KEY(participant, look)) WITHOUT ROWID")
    c.execute(f"CREATE TABLE {schema}.member_positions (participant TEXT PRIMARY KEY, reference TEXT NOT NULL, stamp TEXT NOT NULL) WITHOUT ROWID")
    if version == WITNESS:
        c.execute("CREATE TABLE witness.member_locations (participant TEXT PRIMARY KEY, location TEXT NOT NULL) WITHOUT ROWID")


def _empty(c, schema):
    return (not c.execute(f"PRAGMA {schema}.application_id").fetchone()[0]
            and not c.execute(f"PRAGMA {schema}.user_version").fetchone()[0]
            and not c.execute(f"SELECT 1 FROM {schema}.sqlite_master").fetchone())


def _paths(*items):
    paths = [Path(item) for item in items]
    if any(not p.is_absolute() or not p.parent.is_dir() or p.exists() and not p.is_file() for p in paths):
        stop("Use absolute file paths in existing directories.")
    for n, path in enumerate(paths):
        if any(path.resolve() == p.resolve() or path.exists() and p.exists() and path.samefile(p) for p in paths[:n]):
            stop("The register, witness and any source or destination must be separate files.")
    return paths


def _match_checkpoint(file, expected):
    file.seek(0)
    if hashlib.file_digest(file, "sha256").hexdigest() != expected:
        stop("The checkpoint does not match the independently retained current fingerprint.")


@contextmanager
def _transaction(register, authority, *, action, journal=None, earlier=None, latest=None, prior=None, retire=None):
    from . import gate
    gate.entered()
    if gate.governed():
        stop("An operator must prepare the exposure history before policy activation.")
    extra = {name: Path(path) for name, path in (("records", journal), ("earlier", earlier)) if path is not None}
    active, witness, *_ = _paths(register, authority, *extra.values())
    if action == "create":
        if not witness.is_file() and _marker_exists(witness):
            stop("Reconnect the checkpoint for the surviving latest commit before creating a history.")
        if not active.is_file() and witness.is_file() and witness.stat().st_size:
            stop("Restore the active register from the current checkpoint into a new file.")
        if latest is not None:
            _paths(active, witness, latest)
    mode = "rwc" if action == "create" else "ro" if action == "status" else "rw"
    with closing(sqlite3.connect(active.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=30, isolation_level=None)) as c:
        c.execute("PRAGMA synchronous=FULL")
        if action == "create" and c.execute("PRAGMA main.user_version").fetchone()[0] in (ACTIVE, OLD_ACTIVE) and not witness.is_file():
            stop("Reconnect the existing independent checkpoint before continuing.")
        _attach(c, witness, "witness", mode)
        for schema, path in extra.items():
            _attach(c, path, schema, "rw")
        initial = (action == "create" and _empty(c, "witness")
                   or action == "upgrade" and c.execute("PRAGMA witness.user_version").fetchone()[0] == OLD_WITNESS)
        if initial and prior:
            _match_checkpoint(*prior)
        _attach_latest(c, mode, initial=initial, latest=latest)
        if initial and not retire:
            # A previously unused filename must not become an ordinary
            # register if the managed primary alone later disappears.
            reserved = Path(str(active.resolve()) + ".latest")
            if reserved not in (_path_for(c, "latest"), _path_for(c, "witness")):
                retire = reserved, None
        if retire:
            _attach_marker(c, retire[0], "rw" if retire[1] else "rwc", "former")
        enrolled = False
        if journal:
            if _path_for(c, "latest").is_relative_to(Path(journal).parent):
                stop("Keep the latest commit marker outside every records folder.")
            receipt = Path(journal).parent / MEMBER_FILE
            enrolled = _exists(c, "records", "exposure_binding")
            if receipt.is_symlink() or receipt.resolve() != receipt:
                stop("Use the original member receipt in the enrolled records folder.")
            if enrolled or receipt.exists():
                _require_position(receipt)
            _attach(c, receipt, "member", "rw" if enrolled else "rwc")
        # A preexisting member must witness a new enrollment or a merged
        # history. Otherwise an older pair could forget an entire participant
        # and have no reason to look for its newer receipt.
        coordinate = action in ("merge", "join")
        if coordinate:
            self_id = c.execute("SELECT participant FROM records.exposure_binding").fetchone()[0] if enrolled else None
            _attach_peer(c, self_id, offline=True)
        _atomic(c)
        c.execute("BEGIN" if mode == "ro" else "BEGIN IMMEDIATE")
        if coordinate and _count(c, "main", "participants") > int(enrolled) and not any(
                name == "coordinator" for _, name, _ in c.execute("PRAGMA database_list")):
            stop("The enrollment changed while the operation was being prepared. Retry with the current files.")
        yield c
        if retire:
            # Retire the ordinary writer in this very commit. Returning just
            # the old primary must not make its old checkpoint usable again.
            if retire[1]:
                result = c.execute("UPDATE former.history_head SET revision='retired' WHERE token=? AND revision=?", retire[1])
                if result.rowcount != 1:
                    stop("The earlier register changed during enrollment. Reconnect the current history.")
            elif not _empty(c, "former"):
                stop("The earlier register acquired another marker. Check for rollback before continuing.")
            c.execute("CREATE TABLE former.enrolled AS SELECT token FROM main.exposure_scope")
        c.execute("COMMIT")


def _summary(c):
    from .exposure import _incomplete_shared, _older
    return {"history_id": _scope(c, "main", ACTIVE), "folders": _count(c, "main", "participants"),
            "registered_looks": c.execute("SELECT count(*) FROM main.looks WHERE length(status)!=64").fetchone()[0],
            "incomplete_shared_history": _incomplete_shared(c),
            "unresolved_older_looks": len(_older(c, None)[1]),
            "receipts": _count(c, "main", "study_receipts")}


def create(register, authority, *, latest=None):
    """Explicitly enroll a new or existing sound ordinary register, preserving every original row."""
    from . import exposure as e
    retire = _preflight_ordinary(register)
    with _transaction(register, authority, action="create", latest=latest, retire=retire) as c:
        if e._format(c) == ACTIVE:
            verify(c)
            return _summary(c)
        if not _empty(c, "witness"):
            stop("The independent checkpoint already contains a history. To recover from it, use restore with an unused output file.")
        if _empty(c, "main"):
            e._initialize(c)
        elif e._format(c) not in (e.FORMAT, e.PROFIT_FORMAT) or e.damaged(c):
            stop("Only an intact, ordinary exposure register can be enrolled.")
        if _earlier_ordinary(c):
            _origins(c, "main")
            c.execute("INSERT INTO main.prior_origins(seq) SELECT seq FROM main.looks")
        token = digest(["history", uuid.uuid4().hex])
        _managed_tables(c, "main", token, ACTIVE)
        e._initialize(c, "witness")
        _managed_tables(c, "witness", token, WITNESS)
        _enable_latest(c, latest)
        replicate(c, 0)
        verify(c)
        return _summary(c)


def _identify_prior(c, records, *, managed=True):
    """Keep the original scope of each pre-upgrade reservation, even without a completed run."""
    for token, look, part in records:
        row = c.execute("SELECT l.seq,o.token FROM main.looks l LEFT JOIN main.prior_origins o USING(seq) "
                        "WHERE l.look=? AND l.part=?", (look, part)).fetchone()
        if (not row or not isinstance(token, str) or len(token) != 64
                or row[1] is not None and row[1] != token):
            stop("The original shared reservation disagrees with the enrolled history.")
        for side in (("main", "witness") if managed else ("main",)):
            c.execute(f"UPDATE {side}.prior_origins SET token=? WHERE seq=? AND token IS NULL", (token, row[0]))


def _earlier_origins(c):
    """Recover imports made before the managed register kept batch boundaries.

    The earlier enrollment retained each journal's original shared register ID.
    Read that metadata only during offline migration. Require the same member,
    reservation and partition in the verified pair before accepting an origin.
    """
    def metadata(action, table, column, schema, source):
        if (action == sqlite3.SQLITE_READ and schema == "main" and not source
                and table == "shared_history" and column in ("look", "part", "token")):
            return sqlite3.SQLITE_OK
        return _metadata_only(action, table, column, schema, source)

    for side in ("main", "witness"):
        c.execute(f"INSERT INTO {side}.prior_origins(seq) SELECT seq FROM {side}.looks")
    for participant, location in c.execute("SELECT participant,location FROM witness.member_locations"):
        path = _recorded_path(c, location).with_name("journal.sqlite3")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as journal:
            journal.execute("BEGIN")
            if not _exists(journal, "main", "shared_history"):
                continue
            journal.set_authorizer(metadata)
            if journal.execute("SELECT participant FROM exposure_binding").fetchall() != [(participant,)]:
                stop("An enrolled folder changed while the upgrade was reading its original reservations.")
            _identify_prior(c, journal.execute("SELECT token,look,part FROM shared_history"))


def upgrade(register, authority, expected_witness_sha256, *, latest=None):
    """Enroll a previous checkpoint only against an independently retained current fingerprint."""
    # Keep the descriptor open until COMMIT. On POSIX closing it earlier can
    # release SQLite's process-wide locks. Check before creating a marker and
    # again once the transaction has locked the selected files.
    with Path(authority).open("rb") as source, _transaction(
            register, authority, action="upgrade", latest=latest, prior=(source, expected_witness_sha256)) as c:
        if c.execute("PRAGMA main.user_version").fetchone()[0] == ACTIVE:
            verify(c)
            if c.execute("SELECT predecessor FROM witness.latest_location").fetchone()[0] != expected_witness_sha256:
                stop("This checkpoint was not upgraded from the specified fingerprint.")
            return _summary(c)
        if _scope(c, "main", OLD_ACTIVE) != _scope(c, "witness", OLD_WITNESS):
            stop("The previous history files belong to different groups.")
        if not os.path.samestat(os.fstat(source.fileno()), _path_for(c, "witness").stat()):
            stop("The checkpoint file changed during the upgrade.")
        _match_checkpoint(source, expected_witness_sha256)
        _enable_latest(c, latest, expected_witness_sha256)
        _advance_latest(c)
        verify(c)
        _earlier_origins(c)
        verify(c)
        return _summary(c)


def status(register, authority):
    with _transaction(register, authority, action="status") as c:
        verify(c)
        return _summary(c)


def anchor(register, authority=None):
    """Read a trusted history before backup. The host retains the returned value separately."""
    from . import exposure, gate
    if authority is not None:
        with _transaction(register, authority, action="status") as c:
            verify(c)
            return {"history_anchor": _anchor(c, _scope(c, "main", ACTIVE))}
    gate.entered()
    if gate.governed() or configured():
        stop("Check an ordinary register offline or supply its managed checkpoint with --authority.")
    path, = _paths(register)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        if exposure._format(c) not in (exposure.FORMAT, exposure.PROFIT_FORMAT) or not ordinary_attach(c, path, None, True):
            stop("Select a shared register with a checkpoint. For managed history supply --authority.")
        c.execute("BEGIN")
        token = ordinary_check(c, None)
        if not token or exposure.damaged(c):
            stop("The ordinary register is incomplete.")
        _check_anchor(c, token)
        return {"history_anchor": _anchor(c, token)}


def audit(register, authority, state, *, expected_commit=None):
    """Offline recovery check of the original records explicitly supplied by the operator.

    Normal comparisons consult only the member positions and receipt metadata.
    The operator also compares actual study and job records for each folder here.
    """
    from . import exposure, gate
    from .store import Journal
    with _transaction(register, authority, action="status") as c:
        verify(c)
        commit = c.execute("SELECT revision FROM main.exposure_scope").fetchone()[0]
        if expected_commit is not None and expected_commit != commit:
            stop("The current history differs from the independently recorded commit. Check for a restore or intervening work.")
        enrolled = dict(c.execute("SELECT participant, location FROM witness.member_locations"))
        checked = set()
        for folder in state:
            folder = Path(folder)
            if not folder.is_absolute() or not folder.is_dir() or gate.marked(folder):
                stop("Select the original ungoverned records copies with absolute paths before activation.")
            db = Journal.reader(folder)
            with closing(db.db):
                db.db.execute("BEGIN")
                member = _member(db)
                if not member or member[1] not in enrolled or member[1] in checked:
                    stop("Supply each enrolled records folder exactly once. An unknown or duplicate folder was named.")
                if _position_path(db) != _recorded_path(c, enrolled[member[1]]):
                    stop("The selected folder differs from its recorded location. Resolve the move with history join.")
                verify(c, db)
                saved = {row[0] for row in c.execute("SELECT look FROM reservations WHERE participant=?", (member[1],))}
                for key, path in exposure._own_looks(db, searches_only=True):
                    # A formula on simulated prices or a declaration of earlier tries
                    # has no study rows to reserve. Use the same distinction as join.
                    try:
                        panel = exposure._search_inputs(db, path) is not None
                    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
                        stop("An earlier research job cannot be verified. Restore its log and recorded training partition.")
                    if panel != (key in saved):
                        stop("An earlier research job disagrees with this history. Retry an interrupted start with its original operation ID, then check the current job folders.")
                checked.add(member[1])
        if not checked or checked != set(enrolled):
            stop("Supply each enrolled records folder exactly once. Some records were not checked.")
        return {**_summary(c), "journals_checked": len(checked), "commit_id": commit,
                "history_anchor": _anchor(c, _scope(c, "main", ACTIVE))}


def _check_import(c, state):
    """Only a provisional import may differ from an earlier, original reservation."""
    from . import exposure as e, gate
    from .store import Journal
    conflicts = {}
    for key, role, data, current, original, allowed in c.execute(
            "SELECT a.look,a.role,a.data,a.part,b.part, a.role=b.role AND a.data=b.data AND "
            "a.status IN ('earlier',?) AND b.status IN ('training','fresh','unknown','repeated') "
            "FROM main.looks a JOIN earlier.looks b USING(look) WHERE (a.role,a.data,a.part)!=(b.role,b.data,b.part)",
            (e.INCOMPLETE_SHARED,)):
        if not allowed:
            stop("The same look has conflicting observations or role in the two registers.")
        conflicts[key] = role, data, current, original
    for folder in state:
        folder = Path(folder)
        if not folder.is_absolute() or not folder.is_dir() or gate.marked(folder):
            stop("Supply only original offline records folders to verify older digest formats.")
        db = Journal.reader(folder)
        with closing(db.db):
            db.db.execute("BEGIN")
            e._prove_profiles(db, conflicts)
    if conflicts:
        stop("The same look has conflicting observations. For a different historical format supply its original journal with --state.")


def _import(c, earlier, state=(), *, local=False):
    """Merge selected registers once. A conflicting look or receipt aborts the entire transaction."""
    from . import exposure as e
    token = _scope(c, "main", ACTIVE)
    retired = c.execute("PRAGMA earlier.user_version").fetchone()[0] == RETIRED
    if retired:
        if _scope(c, "earlier", RETIRED) != token:
            stop("The old register already joined another history.")
    with closing(sqlite3.connect(Path(earlier).resolve().as_uri() + "?mode=ro", uri=True)) as source:
        if e._format(source) not in (e.FORMAT, e.PROFIT_FORMAT, RETIRED) or e.damaged(source):
            stop("The old register is damaged or already active. Resolve that before migration.")
    _check_import(c, state)
    reconciled_imports(c, [r[0] for r in c.execute(
        "SELECT a.look FROM main.looks a JOIN earlier.looks b USING(look) "
        "WHERE ? OR a.status IN ('earlier',?)", (local, e.INCOMPLETE_SHARED))])
    # Only an original reservation with the same identity, role, data and
    # observations resolves a provisional copy. Two imports prove no more than one.
    c.execute("INSERT OR IGNORE INTO main.resolved_imports "
              "SELECT a.look FROM main.looks a JOIN earlier.looks b USING(look) "
              "WHERE a.status IN ('earlier',?) AND b.status IN ('training','fresh','unknown','repeated')", (e.INCOMPLETE_SHARED,))
    before = _position(c)[0]
    c.execute("INSERT OR IGNORE INTO main.looks(look,role,data,part,status) SELECT look,role,data,part,status FROM earlier.looks ORDER BY seq")
    imported(c, before)
    if _exists(c, "earlier", "prior_origins"):
        c.execute("INSERT OR IGNORE INTO main.prior_origins SELECT m.seq, o.token FROM earlier.prior_origins o "
                  "JOIN earlier.looks e USING(seq) JOIN main.looks m ON m.look=e.look")
    elif _earlier_ordinary(c, "earlier"):
        c.execute("INSERT OR IGNORE INTO main.prior_origins(seq) SELECT m.seq FROM earlier.looks e JOIN main.looks m USING(look)")
    if _exists(c, "earlier", "import_ranges"):
        # Translate an earlier import through the actual look IDs. Duplicate
        # reservations in the destination can change the sequence numbers.
        c.execute("INSERT OR IGNORE INTO main.import_ranges SELECT min(m.seq), max(m.seq) "
                  "FROM earlier.import_ranges i JOIN earlier.looks e ON e.seq BETWEEN i.first AND i.last "
                  "JOIN main.looks m ON m.look=e.look WHERE m.seq>? GROUP BY i.first", (before,))
    c.execute("INSERT OR IGNORE INTO main.seen SELECT * FROM earlier.seen WHERE part IN (SELECT part FROM main.looks)")
    if _exists(c, "earlier", "resolved_imports"):
        c.execute("INSERT OR IGNORE INTO main.resolved_imports SELECT r.look FROM earlier.resolved_imports r "
                  "JOIN main.looks a USING(look) JOIN earlier.looks b USING(look) WHERE a.status='earlier' AND b.status='earlier'")
    for table, field in (("study_receipts", "look"), ("standing_marks", "id")):
        if _exists(c, "earlier", table):
            c.execute(f"INSERT OR IGNORE INTO main.{table} SELECT * FROM earlier.{table}")
            if c.execute(f"SELECT * FROM earlier.{table} EXCEPT SELECT * FROM main.{table} LIMIT 1").fetchone():
                stop(f"The two registers disagree on {field} in {table}. Keep both and review the difference.")
    if not retired:
        _stamp(c, "earlier", token, RETIRED)


def _preflight_ordinary(path):
    """Verify the ordinary source before enrollment. Keep its marker for atomic retirement."""
    path = Path(path)
    if not path.is_file():
        if ordinary_path(path).exists() or _marker_exists(path):
            stop("The original shared register is missing. Restore the current copy before enrollment.")
        return
    from . import exposure
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        if exposure._format(c) in (ACTIVE, WITNESS, RETIRED):
            return
        if ordinary_attach(c, path, None, True):
            c.execute("BEGIN")
            ordinary_check(c, None)
            if marker := _ordinary_marker(c):
                return marker, c.execute("SELECT token,revision FROM latest.history_head").fetchone()
        if exposure._format(c) in (exposure.FORMAT, exposure.PROFIT_FORMAT):
            return Path(str(path.resolve()) + ".latest"), None


def merge(register, authority, earlier, *, state=()):
    """Retire a previous writer and add all its observations atomically."""
    retire = _preflight_ordinary(earlier)
    with _transaction(register, authority, action="merge", earlier=earlier, retire=retire) as c:
        last = verify(c)
        _import(c, earlier, state)
        replicate(c, last)
        verify(c)
        return _summary(c)


def join(register, authority, state):
    """Make one records copy a member of the selected history. Moving the folder preserves the membership."""
    from . import exposure as e, gate
    from .store import Journal
    gate.entered()
    folder = Path(state)
    if not folder.is_absolute() or not folder.is_dir() or gate.marked(folder) or gate.governed():
        stop("Join an existing offline records folder before policy activation.")
    folder = folder.resolve()
    if any(path.resolve().is_relative_to(folder) for path in _paths(register, authority)):
        stop("Both register and checkpoint must be outside the records folder.")
    journal, own = folder / "journal.sqlite3", folder / e.FILE
    if not journal.exists():
        if not folder.is_dir() or any(folder.iterdir()):
            stop("This folder has files but no journal. Recover its records or choose a new empty folder.")
        Journal(folder).db.close()
    if not journal.resolve().is_relative_to(folder) or own.exists() and not own.resolve().is_relative_to(folder):
        stop("The local register and journal must belong to this records folder.")
    with _transaction(register, authority, action="join", journal=journal, earlier=own if own.exists() else None) as c:
        token = _scope(c, "main", ACTIVE)
        db = Journal.reader(folder)
        try:
            member = _member(db)
            last = verify(c, db)
            if member:
                participant = member[1]
            else:
                if not _empty(c, "member"):
                    stop("The records folder already contains a history position. Reconnect its original journal.")
                c.execute("CREATE TABLE member.history_position (slot INTEGER PRIMARY KEY CHECK(slot=1), "
                          "token TEXT NOT NULL, participant TEXT NOT NULL, stamp TEXT NOT NULL)")
                prior = _ordinary(db)
                if prior:
                    _require_looks(c, db, joining=True)
                    if c.execute("SELECT 1 FROM main.prior_origins LIMIT 1").fetchone():
                        _identify_prior(c, c.execute("SELECT token,look,part FROM records.shared_history"))
                else:
                    e._prior_present(c, e._shared_studies(db))
                participant = digest(["participant", uuid.uuid4().hex])
                c.execute("CREATE TABLE records.exposure_binding (authority TEXT NOT NULL, participant TEXT NOT NULL, roster TEXT NOT NULL)")
                c.execute("CREATE TABLE records.history_reservations (look TEXT PRIMARY KEY, part TEXT NOT NULL) WITHOUT ROWID")
                c.execute("INSERT INTO records.exposure_binding VALUES (?,?,'[]')", (token, participant))
                c.execute("INSERT INTO main.participants VALUES (?)", (participant,))
                # The old runtime does not register this connection capability. Its ordinary study insert fails.
                c.execute("CREATE TRIGGER records.enrolled_writer BEFORE INSERT ON runs WHEN new.action='study' "
                          "BEGIN SELECT CASE WHEN jarvis_history_writer_084()!=1 THEN RAISE(ABORT, 'The enrolled history requires Jarvis 0.8.4.') END; END")
            if own.exists():
                _import(c, own, local=True)
            if e._catch_up(c, db, None, include_local=False):
                stop("Some earlier observations could not be read. Recover the source records before joining.")
            e._complete(c, db)
            if e._older(c, db)[1].keys() & {look for look, _ in e._own_looks(db)}:
                stop("Some reservations have lost their original observations. Recover their study inputs before joining.")
            replicate(c, last, db, participant)
            c.execute("INSERT OR IGNORE INTO records.history_reservations SELECT r.look,l.part FROM main.reservations r "
                      "JOIN main.looks l ON l.look=r.look WHERE r.participant=?", (participant,))
            verify(c, db, joining=participant)
            return _summary(c)
        finally:
            db.db.close()


def _publish(staged, target):
    # Both operations refuse an existing destination.
    if os.name == "nt":
        staged.rename(target)
    else:
        os.link(staged, target)


def _reserve_restored(temp, target, token):
    """Reserve the output as managed before making the new primary visible."""
    guard = Path(str(target) + ".latest")
    if guard.is_symlink() or any(Path(str(guard) + ext).exists() for ext in ("-journal", "-wal", "-shm")):
        stop("Choose an unused output name and marker.")
    if guard.exists():
        # An interruption after the reservation can retry only this history.
        with closing(sqlite3.connect(guard.as_uri() + "?mode=ro", uri=True)) as c:
            if _exists(c, "main", "enrolled") and c.execute("SELECT token FROM enrolled").fetchall() == [(token,)]:
                return
        stop("The selected output name is already reserved.")
    staged = Path(temp) / "reserved.db"
    with closing(sqlite3.connect(staged)) as c, c:
        c.execute("CREATE TABLE enrolled(token TEXT NOT NULL)")
        c.execute("INSERT INTO enrolled VALUES (?)", (token,))
    _publish(staged, guard)


def restore(authority, output):
    """Make a new active copy from a surviving witness. Never overwrite an existing file."""
    from . import exposure as e, gate
    gate.entered()
    target, witness = _paths(output, authority)
    if gate.governed() or target.is_symlink() or any(Path(str(target) + ext).exists() for ext in ("", "-journal", "-wal", "-shm")):
        stop("Choose a new filename before policy activation. Existing records are never overwritten.")
    with closing(sqlite3.connect(witness.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as original:
        original.execute("BEGIN")
        _scope(original, "main", WITNESS)
        if e.damaged(original) or original.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            stop("The surviving checkpoint is damaged. Use a verified backup.")
        with tempfile.TemporaryDirectory(dir=target.parent) as temp:
            staged = Path(temp) / "recover.db"
            with closing(sqlite3.connect(staged)) as c:
                original.backup(c)
                with c:
                    c.execute("BEGIN IMMEDIATE")
                    c.execute("DROP TABLE IF EXISTS member_locations")
                    c.execute("DROP TABLE IF EXISTS latest_location")
                    c.execute("CREATE INDEX IF NOT EXISTS parts_by_digest ON seen(part, digest)")
                    c.execute(f"PRAGMA user_version={ACTIVE}")
            summary = status(staged, witness)
            _reserve_restored(temp, target, summary["history_id"])
            _publish(staged, target)
            return summary


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="python -m kit.history", description="Manage a separate checkpoint of used observations and study receipts.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("create", "upgrade", "join", "merge", "status", "audit", "restore", "anchor"):
        command = commands.add_parser(name)
        command.add_argument("--authority", type=Path, required=name != "anchor")
        if name != "restore":
            command.add_argument("--register", type=Path, required=True)
        extra = {"join": "state", "merge": "earlier", "restore": "output"}.get(name)
        if extra:
            command.add_argument("--" + extra, type=Path, required=True)
        if name in ("create", "upgrade"):
            command.add_argument("--latest", type=Path, help="Unused absolute path for the latest commit outside the usual restore set.")
        if name == "upgrade":
            command.add_argument("--expected-witness-sha256", required=True)
        if name == "merge":
            command.add_argument("--state", action="append", type=Path, default=[],
                                 help="Original records folder for a cross-version import. Repeat as needed.")
        if name == "audit":
            command.add_argument("--expected-commit", help="Compare with the last audit ID retained outside the backup.")
            command.add_argument("--state", action="append", type=Path, required=True,
                                 help="Repeat once for every enrolled records directory.")
    args = vars(parser.parse_args(argv))
    action = {"create": create, "upgrade": upgrade, "join": join, "merge": merge,
              "restore": restore, "status": status, "audit": audit, "anchor": anchor}[args.pop("command")]
    try:
        print(json.dumps(action(**args), sort_keys=True))
    except (OSError, ValueError, sqlite3.Error) as problem:
        parser.exit(2, f"History unavailable. {problem}\n")


if __name__ == "__main__":
    main()

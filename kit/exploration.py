"""Gated, journaled reads of recorded dataset partitions for exploration and receipts.

Owner: the exploration implementer. No other new module writes this module's state.

Exploration code never opens a dataset file. It asks for a partition of a dataset whose
split is already recorded (``kit/datasets.py`` tables ``dataset_splits`` and
``dataset_partitions``), and every successful read is journaled with an id. A computed
claim (``kit/receipts.py``) names the read ids it consumed; that is how a receipt proves
which partition it read.

Gates, in order:
  1. the dataset must be in the catalog                     -> unknown_dataset
  2. its split must be recorded                             -> split_missing
  3. the recorded split's source must equal the dataset's
     current catalog metadata (``datasets.require_split``)  -> source_changed
  4. holdout only after training is frozen: either a study
     freeze (``datasets.frozen_training``) or an exploration
     freeze recorded by ``freeze`` below                    -> holdout_not_frozen
  5. the stored partition rows must still hash to the
     recorded partition sha256                              -> partition_changed

``catalog`` arguments: every function takes an optional ``catalog`` (the dict shape
returned by ``datasets.registry``). When omitted, ``dataset_proposals.catalog(state)`` is
used, so operator-registered, bundled and approved datasets are all readable.

Storage: the module creates its own tables lazily with ``CREATE TABLE IF NOT EXISTS`` on
the journal connection (``kit.store.Journal``). It never modifies existing tables except
through the existing ``datasets.split``/``datasets.split_users`` functions.

Refusal reasons (``kit.refusals.Refused.reason``):
  unknown_dataset, split_missing, source_changed, holdout_not_frozen, partition_changed,
  invalid_role (role is not "training" or "holdout"), unknown_read, already_frozen,
  invalid_purpose (purpose is not a nonempty string of at most 200 characters),
  invalid_choices (``freeze`` choices do not commit to anything: see ``freeze``),
  invalid_freezer (``freeze`` frozen_by is not a nonempty string).

``freeze`` checks the dataset and split gates (1-3) first, so an unknown dataset or a missing
split is reported as such even when the choices are also bad; only then are ``choices`` and
``frozen_by`` validated. Nothing is recorded for a refused freeze.
"""
import json
from pathlib import Path
import sqlite3
import uuid

from . import datasets
from .refusals import Refused
from .store import Journal, digest, encode, now


ROLES = ("training", "holdout")

TABLES = """
CREATE TABLE IF NOT EXISTS exploration_reads (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, read_id TEXT NOT NULL UNIQUE,
    dataset_id TEXT NOT NULL, record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS exploration_freezes (dataset_id TEXT PRIMARY KEY, record TEXT NOT NULL);
"""


def _catalog(state, catalog):
    if catalog is not None:
        return catalog
    from . import dataset_proposals
    return dataset_proposals.catalog(state)


def _writer(state):
    db = Journal(state)
    try:
        db.db.executescript(TABLES)
    except sqlite3.Error:
        db.db.close()
        raise
    return db


def _reader(state):
    """Open the journal read-only, or return None when there is none."""
    if not (Path(state) / "journal.sqlite3").exists():
        return None
    return Journal.reader(state)


def _query(state, sql, params=()):
    """Rows for a read-only query; an absent journal or absent table yields no rows."""
    db = _reader(state)
    if db is None:
        return []
    try:
        return [json.loads(row["record"]) for row in db.db.execute(sql, params).fetchall()]
    except sqlite3.OperationalError:
        return []
    finally:
        db.db.close()


def _meaningful(value):
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, (list, tuple)):
        return any(_meaningful(item) for item in value)
    if isinstance(value, dict):
        return any(_meaningful(item) for item in value.values())
    return False


def _valid_choices(choices):
    if not isinstance(choices, dict) or not choices:
        return False
    if not all(isinstance(key, str) and key.strip() for key in choices):
        return False
    try:
        encode(choices)
    except (TypeError, ValueError):
        return False
    return _meaningful(choices)


def _preflight(state, gates):
    """Run ``gates(db)`` on the journal opened read-only; ``db`` is None when there is none.

    A request the gates refuse therefore leaves the state directory exactly as it was. The
    writer runs the same gates again inside its transaction. A journal from before a table
    the gates read gives no verdict here; the writer adds the tables and decides.
    """
    db = _reader(state)
    try:
        gates(db)
    except sqlite3.OperationalError:
        pass
    finally:
        if db is not None:
            db.db.close()


def _recorded(db, dataset_id, catalog):
    """Gates 1-3: the catalog entry, then the recorded split matching its current metadata."""
    entry = catalog.get(dataset_id)
    if entry is None:
        raise Refused("unknown_dataset", f"Unknown dataset ID: {dataset_id}.", subject=dataset_id)
    record = datasets.split_record(db, dataset_id) if db is not None else None
    if record is None:
        raise Refused("split_missing", f"Record a dataset split first: {dataset_id}.", subject=dataset_id)
    if record["source"] != datasets.metadata(dataset_id, entry):
        raise Refused("source_changed", f"Registered snapshot metadata changed after splitting {dataset_id}.",
                      subject=dataset_id)
    return record


def _stored_freeze(db, dataset_id):
    if db.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='exploration_freezes'").fetchone() is None:
        return None
    match = db.db.execute("SELECT record FROM exploration_freezes WHERE dataset_id=?", (dataset_id,)).fetchone()
    return json.loads(match["record"]) if match else None


def _read_gates(db, dataset_id, role, catalog):
    record = _recorded(db, dataset_id, catalog)
    if (role == "holdout" and datasets.frozen_training(db, dataset_id) is None
            and _stored_freeze(db, dataset_id) is None):
        raise Refused("holdout_not_frozen", "Freeze training choices before reading the holdout.",
                      subject=dataset_id)
    return record


def _freeze_gates(db, dataset_id, choices, frozen_by, catalog):
    record = _recorded(db, dataset_id, catalog)
    if not _valid_choices(choices):
        raise Refused("invalid_choices", "Freeze choices must commit to something: a nonempty dict.",
                      subject=dataset_id)
    if not isinstance(frozen_by, str) or not frozen_by.strip():
        raise Refused("invalid_freezer", "Name who froze the exploration choices.", subject=dataset_id)
    stored = _stored_freeze(db, dataset_id)
    if stored is not None and stored["choices_sha256"] != digest(choices):
        raise Refused("already_frozen", f"Exploration choices for {dataset_id} are already frozen.",
                      subject=dataset_id)
    return record, stored


def _partition_rows(db, partition, subject):
    try:
        return datasets.partition_rows(db, partition)
    except ValueError:
        raise Refused("partition_changed", "The stored partition no longer matches its recorded hash.",
                      subject=subject) from None


def split(state, dataset_id, *, training_through=None, date_column="date", user_column=None,
          training_percent=None, catalog=None):
    """Record (or return the existing identical) split for ``dataset_id``.

    Exactly one of ``training_through`` (chronological, via ``datasets.split``) or
    ``user_column`` (via ``datasets.split_users``, ``training_percent`` default 70) is
    given. Returns the ``datasets`` split record unchanged::

        {"source": {...dataset metadata...}, "rule": {...}, "created": str,
         "partitions": {"training": {"partition_id", "sha256", "row_count", ...},
                        "holdout": {...}}}

    Raises ``Refused("unknown_dataset")`` for an id not in the catalog; ``ValueError``
    from ``kit/datasets.py`` passes through for invalid split options.
    """
    catalog = _catalog(state, catalog)
    if dataset_id not in catalog:
        raise Refused("unknown_dataset", f"Unknown dataset ID: {dataset_id}.", subject=dataset_id)
    db = Journal(state)
    try:
        if user_column is not None:
            return datasets.split_users(db, catalog, dataset_id, user_column,
                                        70 if training_percent is None else training_percent)
        return datasets.split(db, catalog, dataset_id, date_column, training_through)
    finally:
        db.db.close()


def read_partition(state, dataset_id, role, *, purpose, catalog=None):
    """Read one recorded partition through the gates above and journal the read.

    Returns::

        {"read_id": str, "dataset_id": str, "role": "training" | "holdout",
         "partition_id": str, "sha256": str,   # the recorded partition sha256
         "row_count": int, "purpose": str, "at": str,
         "rows": [ {column: str, ...}, ... ]}  # exactly datasets.partition_rows(...)

    The journaled record is the same dict without ``rows``. A refused read is not
    journaled and leaves the state directory as it was. Raises ``Refused`` with the reasons
    listed in the module docstring; ``subject`` is the dataset id.
    """
    if role not in ROLES:
        raise Refused("invalid_role", "Role must be training or holdout.", subject=dataset_id)
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 200:
        raise Refused("invalid_purpose", "Purpose must be a nonempty string of at most 200 characters.",
                      subject=dataset_id)
    catalog = _catalog(state, catalog)
    _preflight(state, lambda db: _read_gates(db, dataset_id, role, catalog))
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            record = _read_gates(db, dataset_id, role, catalog)
            partition = record["partitions"][role]
            rows = _partition_rows(db, partition, dataset_id)
            read = {"read_id": uuid.uuid4().hex, "dataset_id": dataset_id, "role": role,
                    "partition_id": partition["partition_id"], "sha256": partition["sha256"],
                    "row_count": partition["row_count"], "purpose": purpose, "at": now()}
            db.db.execute("INSERT INTO exploration_reads(read_id, dataset_id, record) VALUES (?, ?, ?)",
                          (read["read_id"], dataset_id, encode(read)))
        return {**read, "rows": rows}
    finally:
        db.db.close()


def get_read(state, read_id):
    """Return the journaled read record (no ``rows``). Raises ``Refused("unknown_read")``."""
    found = _query(state, "SELECT record FROM exploration_reads WHERE read_id=?", (read_id,))
    if not found:
        raise Refused("unknown_read", f"Unknown read: {read_id}.", subject=read_id)
    return found[0]


def reads(state, dataset_id=None):
    """Return journaled read records (no ``rows``) in the order they happened, optionally
    only for one dataset. An empty or missing journal yields ``[]``."""
    if dataset_id is None:
        return _query(state, "SELECT record FROM exploration_reads ORDER BY seq")
    return _query(state, "SELECT record FROM exploration_reads WHERE dataset_id=? ORDER BY seq", (dataset_id,))


def first_read_at(state, dataset_id, role="holdout"):
    """When ``role`` of ``dataset_id`` was first read: the ``at`` of its earliest journaled
    read (ISO 8601, UTC), or None when it was never read."""
    return next((item["at"] for item in reads(state, dataset_id) if item.get("role") == role), None)


def read_rows(state, read_id):
    """Return the rows a journaled read served, re-checked against the recorded partition.

    Used by ``kit/receipts.py`` and ``kit/recompute.py`` to feed scripts. Raises
    ``Refused("unknown_read")`` or ``Refused("partition_changed")`` if the stored partition
    rows no longer hash to the sha256 recorded in the read.
    """
    read = get_read(state, read_id)
    db = Journal.reader(state)
    try:
        return _partition_rows(db, {"partition_id": read["partition_id"], "sha256": read["sha256"]}, read_id)
    finally:
        db.db.close()


def freeze(state, dataset_id, *, choices, frozen_by, catalog=None, channel=None):
    """Freeze exploration choices made on the training partition, unlocking holdout reads.

    ``choices`` is a JSON-serialisable dict (for example the script hashes or claim ids
    that will be applied to the holdout); ``frozen_by`` is a nonempty name. ``choices`` must
    commit to something: a dict whose keys are all nonempty strings and which holds at least
    one meaningful value (a nonblank string, a number, a boolean, or a list/dict containing
    one). ``{}``, ``None``, a bare string, blank keys, or only blank/empty values such as
    ``{"window": ""}`` or ``{"window": None}`` raise ``Refused("invalid_choices")``; a
    ``frozen_by`` that is not a nonempty string raises ``Refused("invalid_freezer")``.

    Returns::

        {"dataset_id": str, "training_partition_id": str, "choices": dict,
         "choices_sha256": str, "frozen_by": str, "frozen_at": str}

    Freezing again with identical ``choices`` returns the stored freeze; different choices
    raise ``Refused("already_frozen")``. Raises ``Refused("split_missing")`` before a
    split and ``Refused("unknown_dataset")`` for an unknown id. ``channel`` (``chat`` or
    ``command_line``, see ``receipts.who``) is stored with ``by`` when given.
    """
    caller = {}
    if channel is not None:
        from .receipts import who
        caller = who(channel)
    catalog = _catalog(state, catalog)
    _preflight(state, lambda db: _freeze_gates(db, dataset_id, choices, frozen_by, catalog))
    db = _writer(state)
    try:
        with db.db:
            db.db.execute("BEGIN IMMEDIATE")
            record, stored = _freeze_gates(db, dataset_id, choices, frozen_by, catalog)
            if stored is not None:
                return stored
            checksum = digest(choices)
            stored = {"dataset_id": dataset_id, "training_partition_id": record["partitions"]["training"]["partition_id"],
                      "choices": json.loads(encode(choices)), "choices_sha256": checksum,
                      "frozen_by": frozen_by, "frozen_at": now(), **caller}
            db.db.execute("INSERT INTO exploration_freezes VALUES (?, ?)", (dataset_id, encode(stored)))
        return stored
    finally:
        db.db.close()


def frozen(state, dataset_id):
    """Return the exploration freeze dict for ``dataset_id`` or ``None``."""
    found = _query(state, "SELECT record FROM exploration_freezes WHERE dataset_id=?", (dataset_id,))
    return found[0] if found else None

"""The held-out rows of a dataset, kept by a second account of the computer until a design is frozen.

Without custody a holdout is sealed by Jarvis alone: its rows lie in a file that the same account can open. With custody
the custodian, another account, divides the original file. Jarvis gets the training rows and a receipt. The later rows
stay in a vault that the Jarvis account cannot open, until a person signs for one frozen design.

The registry entry of such a dataset has the field ``custody``: the SHA-256 of the receipt. Its ``path`` and ``sha256``
are those of the training file. Everything else has its place beside the training file, in the inbox:

    <custody_id>.csv                training rows                             custodian, at the split
    <custody_id>.csv.custody.json   receipt: rule, counts and hashes          custodian, at the split
    <custody_id>.freeze.json        what is frozen, for a person to sign      Jarvis, ``request``
    <custody_id>.holdout.csv        held-out rows                             custodian, at the release
    <custody_id>.release.json       which frozen design they were given for   custodian, at the release

An entry without the field has no custody, and nothing here changes how it works. What Jarvis calls:

    of(entry) -> receipt or None                      None without custody. CustodyError if the receipt is not the pinned one.
    division(receipt, rows, rule) -> (intervals, holdout partition)     for the split record. ``rows`` are the training rows.
    request(entry, frozen, by=NAME) -> dict           writes the freeze request. ``next_action`` says what a person does.
    custody_rows(entry, frozen) -> bytes              the CSV with the held-out rows. NotReleased before the release, and
                                                      CustodyError if anything differs. Never anything but the exact rows.
    status(entry) -> {"enforced", "statement", "stage"}     stage: "none", "sealed", "released" or "unknown"

``frozen`` is the freeze receipt of kit/datasets.py with ``design_sha256`` added for these two calls: kit/validation.py compares the
stored receipt field by field. It must be the same at ``request`` and at ``custody_rows``, so it holds no time. What the custodian runs, as the other account: ``split_file`` and ``release``.

What the custodian can check without trusting Jarvis: the signature of a person's key that Jarvis does not have, that the
request names this receipt, and that nothing was given out for another frozen design. Before a row leaves, the vault
keeps the request for good. So Jarvis can never say later that another design was the frozen one.
What stays trust: that the design named by the hash is the one the person read, that the person signed what they checked,
and that nobody had the rows before the split. See docs/custody.md.
"""
import argparse
from contextlib import closing, contextmanager, suppress
import csv
import ctypes
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import time
import uuid

from . import authority, datasets, exposure
from .store import digest, encode, now

SCHEMA, FREEZE, RELEASE = "jarvis-custody/1", "jarvis-custody-freeze/1", "jarvis-custody-release/1"
NAMESPACE, SIGNERS, SIGNER = "jarvis-custody-release-v1", "signers", "holdout"
# A whole table is held in memory and in the journal. A file above this is refused, never cut off.
MAX_FILE, MAX_RECORD = 64 * 1024 * 1024, 4 * 1024 * 1024
ID, SHA = re.compile(r"[0-9a-f]{32}"), re.compile(r"[0-9a-f]{64}")
# The administrators and the backup operators, whose rights go past the permissions of every file.
ALL_FILES, SYSTEM = ("S-1-5-32-544", "S-1-5-32-551"), "S-1-5-18"
READ, WRITE = 0x1, 0x2
# Changing the permissions and taking the file over. Each of them leads to reading and writing.
TAKE_OVER = (0x40000, 0x80000)
# A prediction names its holding period by its outcome.
WINDOWS = (*exposure.WINDOWS, ("outcome_start", "outcome_end"))
OPEN = "The holdout was not technically enforced: "


class CustodyError(ValueError):
    """Custody cannot be shown or a step is not possible. The text says why and quotes no row."""
    code = "custody"


class NotReleased(CustodyError):
    """The custodian has not given out the rows yet."""
    code = "waiting_for_custodian"


# ---------------------------------------------------------------- files

def place(path, what):
    """A full local path that passes through no link. Links and network folders could lead elsewhere after the check."""
    text = os.fspath(path) if isinstance(path, (str, os.PathLike)) else ""
    if not text or "\0" in text:
        raise CustodyError(f"Give the full path of the {what}.")
    if text.startswith(("\\\\", "//")):
        raise CustodyError(f"The {what} is on a network or device path. Use a folder on a local drive of this computer.")
    path = Path(text)
    if not path.is_absolute() or ".." in path.parts:
        raise CustodyError(f"Give the full path of the {what}, without '..'.")
    if os.name == "nt":
        if any(":" in part for part in path.parts[1:]):
            raise CustodyError(f"The path of the {what} has a colon after the drive letter, so it names a hidden part of a file.")
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
            raise CustodyError(f"The {what} is on a network drive. Use a folder on a local drive of this computer.")
    try:
        for part in (path, *path.parents):
            found = os.lstat(part)
            if stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1):
                raise CustodyError(f"The path of the {what} passes through a link or junction. Give the real place.")
    except (FileNotFoundError, NotADirectoryError):
        raise CustodyError(f"The {what} does not exist. Check the path.") from None
    except OSError as problem:
        raise CustodyError(f"The {what} cannot be examined ({type(problem).__name__}). Check the permissions.") from None
    return path


def folder(path, what):
    path = place(path, what)
    if not path.is_dir():
        raise CustodyError(f"The {what} is not a folder.")
    return path


def take(path, what, limit=MAX_FILE):
    """Read an ordinary file once. Everything later uses these bytes, never the path again."""
    path = place(path, what)
    try:
        expected = os.lstat(path)
        if not stat.S_ISREG(expected.st_mode):
            raise CustodyError(f"The {what} is not an ordinary file.")
        with open(path, "rb") as source:
            before = os.fstat(source.fileno())
            if not os.path.samestat(before, expected):
                raise CustodyError(f"The {what} changed while it was read. Try again when no other program writes to it.")
            if before.st_nlink > 1:
                raise CustodyError(f"The {what} is also linked from another place, so it could be another file than it seems. Make a real copy.")
            if before.st_size > limit:
                raise CustodyError(f"The {what} is larger than the {limit // 1024} KiB that are allowed.")
            content = source.read(limit + 1)
            after = os.fstat(source.fileno())
    except OSError as problem:
        raise CustodyError(f"The {what} cannot be opened ({type(problem).__name__}). Check that it is there and that this account may read it.") from None
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or len(content) != after.st_size:
        raise CustodyError(f"The {what} changed while it was read. Try again when no other program writes to it.")
    place(path, what)
    return content


def _write(path, content, mode):
    """A complete file under a name of its own in the same folder, on disk before it gets its real name."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.new")
    try:
        with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), mode), "wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        if os.name != "nt":
            os.chmod(temporary, mode)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise
    return temporary


def publish(path, content, mode=0o600):
    """Create a file completely or not at all. Raises FileExistsError when the name is taken, also by a link."""
    temporary = _write(path, content, mode)
    try:
        # Windows never renames onto an existing file. Elsewhere rename would replace it, and a hard link does not.
        (os.rename if os.name == "nt" else os.link)(temporary, path)
    finally:
        with suppress(OSError):
            os.unlink(temporary)


def replace(path, content, mode=0o644):
    """Put a complete file in the place of an earlier one."""
    temporary = _write(path, content, mode)
    try:
        for wait in (0.02, 0.1, 0.3, 1, None):
            try:
                return os.replace(temporary, path)
            except PermissionError:  # Windows: another program has the file open for a moment.
                if wait is None:
                    raise
                time.sleep(wait)
    finally:
        with suppress(OSError):
            os.unlink(temporary)


def _deliver(path, content, what):
    """Put a file into the inbox, where Jarvis may write too. A file that is already there is never replaced."""
    try:
        publish(path, content, 0o644)
    except FileExistsError:
        if take(path, what) != content:
            raise CustodyError(f"Another file lies in the inbox under the name {path.name}. Move it away, then repeat the same command.") from None
    except OSError as problem:
        raise CustodyError(f"{path.name} cannot be written into the inbox ({type(problem).__name__}). Correct the permissions, then repeat "
                           "the same command.") from None


def _record(content, fields, schema, what):
    """A JSON object with exactly these fields, or a refusal."""
    try:
        value = authority._fields(authority._strict_json(content), fields, "")
        if value["schema"] != schema:
            raise ValueError
        return value
    except (ValueError, TypeError):
        raise CustodyError(f"The {what} is damaged or from another version.") from None


def _document(value):
    return (encode(value) + "\n").encode("utf-8")


# ---------------------------------------------------------------- the receipt

_PART = ("file_sha256", "rows_sha256", "row_count", "session_count", "bytes")


def _receipt(content):
    what = "custody receipt"
    value = _record(content, ("schema", "custody_id", "created", "source_sha256", "rule", "intervals", "training", "holdout", "vault", "replaces"), SCHEMA, what)
    try:
        rule = authority._fields(value["rule"], ("kind", "date_column", "training_through"), "")
        datasets.session_date(rule["training_through"])
        parts = [authority._fields(value[role], _PART, "") for role in ("training", "holdout")]
        hashes = [value["source_sha256"], *(part[name] for part in parts for name in _PART[:2])]
        right = (rule["kind"] == "chronological" and isinstance(rule["date_column"], str) and isinstance(value["vault"], str) and all(map(SHA.fullmatch, hashes))
                 and ID.fullmatch(value["custody_id"]) and (value["replaces"] is None or ID.fullmatch(value["replaces"]))
                 and all(type(part[name]) is int and part[name] > 0 for part in parts for name in _PART[2:])
                 and (value["intervals"] is None or set(value["intervals"]) == {"columns", "rule", "purged"}))
        authority._time(value["created"], "")
    except (ValueError, TypeError):
        right = False
    if not right:
        raise CustodyError(f"The {what} is damaged or from another version.")
    return value


def _beside(entry, receipt, ending):
    return Path(entry["path"]).with_name(receipt["custody_id"] + ending)


def of(entry):
    """The receipt behind a registry entry, or None when the dataset has no custody."""
    pinned = entry.get("custody")
    if pinned is None:
        return None
    content = take(f"{os.fspath(entry['path'])}.custody.json", "custody receipt", MAX_RECORD)
    if sha256(content).hexdigest() != pinned:
        raise CustodyError("The custody receipt is not the one that was registered. Put the original receipt back beside the training file.")
    receipt = _receipt(content)
    if receipt["training"]["file_sha256"] != entry["sha256"]:
        raise CustodyError("The custody receipt belongs to another training file.")
    return receipt


def division(receipt, rows, rule):
    """What the split record needs from the custodian's division: (intervals or None, holdout partition without its ID)."""
    if rule != receipt["rule"]:
        raise CustodyError(f"The custodian already divided this data. Use date_column={receipt['rule']['date_column']} and "
                           f"training_through={receipt['rule']['training_through']}.")
    if digest(rows) != receipt["training"]["rows_sha256"]:
        raise CustodyError("The training rows are not the ones that the custodian handed out.")
    held = receipt["holdout"]
    return receipt["intervals"], {"sha256": held["rows_sha256"], "row_count": held["row_count"], "session_count": held["session_count"]}


# ---------------------------------------------------------------- the custodian: dividing a file

def _csv(columns, rows):
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows([row[name] for name in columns] for row in rows)
    content = text.getvalue().encode("utf-8")
    if datasets.read_csv(content, "the copy") != (columns, rows):
        raise CustodyError("The table cannot be written again without a change. Save it as a plain CSV first.")
    return content


@contextmanager
def locked(path, refusal):
    """One process at a time. SQLite's lock ends with the process, so a stopped one blocks nothing."""
    lock = None
    try:
        lock = sqlite3.connect(path, timeout=30, isolation_level=None)
        lock.execute("BEGIN EXCLUSIVE")
    except sqlite3.Error:
        if lock:
            lock.close()
        raise CustodyError(refusal) from None
    with closing(lock):
        yield


def _alone(vault):
    return locked(vault / "lock.sqlite3", "The vault is in use or this account may not write to it. Run the command as the custodian, one at a time.")


def _kept(vault):
    """Every division in the vault: {custody_id: (receipt, whether its holdout was released, ID of its replacement or None)}."""
    found = {}
    for path in sorted(vault.iterdir()):
        if ID.fullmatch(path.name):
            receipt = _receipt(take(path / "receipt.json", "receipt in the vault", MAX_RECORD))
            if receipt["custody_id"] != path.name:
                raise CustodyError("A receipt in the vault lies in the wrong folder. Restore the vault from its backup.")
            found[path.name] = receipt, os.path.lexists(path / "released.json")
    later = {receipt["replaces"]: name for name, (receipt, _) in found.items() if receipt["replaces"]}
    return {name: (receipt, released, later.get(name)) for name, (receipt, released) in found.items()}


def _events(rows, session):
    """(digests that these rows leave, digests that recognise one of them again), by the rule of the exposure register."""
    keys = [exposure.event_keys(row, session) for row in rows]
    return {key for one in keys for key in one[0]}, {key for one in keys for key in one[1]}


def _require_new(vault, kept, grouped, rule, replaces):
    """No row may be handed out for training while it is held, and no row may be held that was handed out before."""
    column = rule["date_column"]
    training, holdout = (_events(grouped[role], column)[1] for role in ("training", "holdout"))
    if replaces is not None:
        if replaces not in kept:
            raise CustodyError("The vault has no division with the ID given as the one to replace.")
        before, released, later = kept[replaces]
        if released:
            raise CustodyError(f"The holdout of {replaces} was already given out, so a revised file cannot be a new holdout. Register the revised file "
                               "without custody as a new version. Its results stay exploratory.")
        if later:
            raise CustodyError(f"{replaces} was already replaced by {later}. Name that one.")
        if before["rule"] != rule:
            raise CustodyError(f"A replacement keeps the division of the file it replaces: date column {before['rule']['date_column']}, training through "
                               f"{before['rule']['training_through']}. Otherwise rows would change sides.")
    related = False
    for name, (receipt, released, later) in kept.items():
        def rows(role):
            content = take(vault / name / f"{role}.csv", f"{role} file in the vault")
            if sha256(content).hexdigest() != receipt[role]["file_sha256"]:
                raise CustodyError(f"The {role} file of {name} in the vault was changed. Restore the vault from its backup.")
            return _events(datasets.read_csv(content, "the vault")[1], receipt["rule"]["date_column"])[0]
        held, given = rows("holdout"), rows("training")
        if training & held and not released:
            raise CustodyError(f"Some rows on or before {rule['training_through']} are still held back under {name}, so they cannot be handed out "
                               f"for training. Use the division of {name}: training through {receipt['rule']['training_through']}.")
        if holdout & given or holdout & held and released:
            raise CustodyError(f"Some rows after {rule['training_through']} were already handed out under {name}, so they are no holdout any more. "
                               "Choose a file whose later rows nobody has seen.")
        if holdout & held and name != replaces:
            if later:  # Replaced earlier. Its replacement is compared as well and decides.
                continue
            raise CustodyError(f"These held-out rows are already in the vault under {name}, from {receipt['created'][:10]}. The same data is kept once. "
                               f"If this is a revised file of the same data, repeat the command with --replaces {name}.")
        related |= name == replaces and bool(holdout & held)
    if replaces is not None and not related:
        raise CustodyError(f"The file shares no held-out row with {replaces}, so it is no revision of it. Leave --replaces out.")


def _left_out(columns, rows, rule, entry_column):
    """(holding periods as (start, end) columns, numbers of the rows that are open across the cutoff). Such a row belongs to neither side.

    A file may be divided by another day than the end, such as the decision. Then a training row could hold an outcome from after the
    cutoff, so the time from that day to each end counts as a holding period too.
    """
    day, cutoff, by_name = rule["date_column"], datasets.session_date(rule["training_through"]), {exposure._name(column): column for column in columns}
    known = [(by_name[first], by_name[last]) for first, last in WINDOWS if first in by_name and last in by_name]
    known += [(day, by_name[last]) for _, last in WINDOWS if last in by_name and by_name[last] != day]
    if entry_column is not None:
        if entry_column not in columns or entry_column == day:
            raise CustodyError("The entry column is not a second column of this file. Check its name.")
        known.append((entry_column, day))
    # Only here the order of the times is checked, as at a split in Jarvis. The prices of an event may well begin before its news.
    checked = datasets._periods(datasets.ROOT, columns, rule)
    crossing = set(datasets._crossing(columns, rows, checked, rule["training_through"]))
    periods = list(dict.fromkeys((*known, *checked)))
    for first, last in periods:
        crossing.update(number for number, row in enumerate(rows, 1)
                        if datasets._moment(row[first].strip())[0] <= cutoff < datasets._moment(row[last].strip())[0])
    return periods, sorted(crossing)


def split_file(source, date_column, training_through, vault, *, inbox=None, entry_column=None, replaces=None):
    """Divide a file: training rows and a receipt go to the inbox, the later rows stay in the vault. For the custodian.

    ``inbox`` is the folder ``inbox`` beside the vault unless another one is named. Both folders must exist, because only a person
    can give them the right permissions. Repeating the same command changes nothing and puts missing files back into the inbox.
    """
    from . import register
    rule = {"kind": "chronological", "date_column": date_column, "training_through": training_through}
    datasets.session_date(training_through)
    vault = folder(vault, "vault")
    inbox = folder(vault.parent / "inbox" if inbox is None else inbox, "inbox")
    source = place(source, "data file")
    places = [path.resolve() for path in (vault, inbox, source)]
    if places[0].is_relative_to(places[1]) or places[1].is_relative_to(places[0]):
        raise CustodyError("The vault and the inbox must be separate folders. Jarvis can read everything in the inbox.")
    if places[2].is_relative_to(places[1]):
        raise CustodyError("The whole file lies in the inbox, where Jarvis can read it. Keep it in a folder that only the custodian can open.")
    if replaces is not None and not (isinstance(replaces, str) and ID.fullmatch(replaces)):
        raise CustodyError("Name the division to replace by its ID of 32 characters.")
    content = take(source, "data file")
    columns, rows = register.table(content, date_column)
    periods, crossing = _left_out(columns, rows, rule, entry_column)
    intervals = {"columns": [list(pair) for pair in periods], "rule": "start <= cutoff < end", "purged": [
        {"source_row": number, "reason": "The holding period crosses the cutoff."} for number in crossing]} if periods else None
    grouped = datasets._divide(columns, datasets._keep(rows, intervals), rule)
    files = {role: _csv(columns, chosen) for role, chosen in grouped.items()}
    source_sha = sha256(content).hexdigest()
    identifier = digest(["custody", source_sha, rule, intervals and intervals["columns"]])[:32]
    own = vault / identifier
    with _alone(vault):
        kept = _kept(vault)
        if identifier in kept:
            if kept[identifier][0]["replaces"] != replaces:
                raise CustodyError(f"This file was already divided in the same way under {identifier}. Repeat the command exactly as it was, or leave it.")
        else:
            _require_new(vault, kept, grouped, rule, replaces)
            receipt = {"schema": SCHEMA, "custody_id": identifier, "created": now(), "source_sha256": source_sha, "rule": rule, "intervals": intervals,
                       **{role: {"file_sha256": sha256(files[role]).hexdigest(), "rows_sha256": digest(chosen), "row_count": len(chosen),
                                 "session_count": len({row[date_column] for row in chosen}), "bytes": len(files[role])} for role, chosen in grouped.items()},
                       "vault": str(own / "holdout.csv"), "replaces": replaces}
            try:
                for left in vault.glob(".new-*"):
                    shutil.rmtree(left, ignore_errors=True)
                fresh = vault / f".new-{uuid.uuid4().hex}"
                os.mkdir(fresh, 0o711)  # Elsewhere than on Windows others may see that the file is there and whose it is, and not open it.
                for name, part in (("holdout.csv", files["holdout"]), ("training.csv", files["training"]), ("receipt.json", _document(receipt))):
                    publish(fresh / name, part)
                os.rename(fresh, own)  # All of it or nothing.
            except OSError as problem:
                raise CustodyError(f"The vault cannot be written ({type(problem).__name__}). Nothing was handed out. Correct the permissions, then "
                                   "repeat the same command.") from None
        signed = take(own / "receipt.json", "receipt in the vault", MAX_RECORD)
        receipt = _receipt(signed)
        training = take(own / "training.csv", "training file in the vault")
        if sha256(training).hexdigest() != receipt["training"]["file_sha256"]:
            raise CustodyError("The training file in the vault was changed. Restore the vault from its backup.")
        _deliver(inbox / f"{identifier}.csv", training, "training file in the inbox")
        _deliver(inbox / f"{identifier}.csv.custody.json", signed, "receipt in the inbox")
    return {"receipt": receipt, "receipt_sha256": sha256(signed).hexdigest(), "receipt_path": str(own / "receipt.json"), "training_path": str(inbox / f"{identifier}.csv"),
            "next_action": f"Register {identifier}.csv in Jarvis with custody. Then ask Jarvis for the custody status before you rely on it."}


# ---------------------------------------------------------------- the freeze request and the release

def _frozen(value):
    """The freeze receipt, checked for what makes it a commitment: the run, its result and the design."""
    try:
        right = (isinstance(value, dict) and ID.fullmatch(value["training_run_id"]) and SHA.fullmatch(value["training_output_sha256"])
                 and SHA.fullmatch(value["design_sha256"]) and len(encode(value)) <= authority.MAX_DECISION)
    except (ValueError, TypeError, KeyError):
        right = False
    if not right:
        raise CustodyError("The freeze receipt does not name the training run, its result and the design by their hashes, so nobody can release rows for it.")
    return value


def request(entry, frozen, *, by):
    """Write down what is frozen, for a person to sign and the custodian to check. It opens nothing."""
    receipt = of(entry)
    if receipt is None:
        raise CustodyError("This dataset has no custody, so there is nobody to ask.")
    if not isinstance(by, str) or not 1 <= len(by.strip()) <= 100:
        raise CustodyError("Enter the name of the person who decided to open the holdout, 1 to 100 characters.")
    fingerprint, path = digest(_frozen(frozen)), _beside(entry, receipt, ".freeze.json")
    given = _released(entry, receipt)
    if given and given["freeze_sha256"] != fingerprint:
        raise CustodyError(_other(given))
    value = {"schema": FREEZE, "custody_id": receipt["custody_id"], "receipt_sha256": entry["custody"], "freeze": frozen, "freeze_sha256": fingerprint,
             "requested": now(), "requested_by": by.strip()}
    with suppress(CustodyError):  # None yet, or one that nobody can use.
        known = _request(take(path, "freeze request", MAX_RECORD))
        if (known["freeze_sha256"], known["receipt_sha256"]) == (fingerprint, entry["custody"]):
            return _asked(known, path)  # It may be signed already.
    try:
        replace(path, _document(value))
    except OSError as problem:
        raise CustodyError(f"The freeze request cannot be written into the inbox ({type(problem).__name__}). Correct the permissions, then try again.") from None
    return _asked(value, path)


def _asked(value, path):
    return {"custody_id": value["custody_id"], "path": str(path), "design_sha256": value["freeze"]["design_sha256"], "freeze_sha256": value["freeze_sha256"],
            "requested": value["requested"], "next_action": f"The holdout is still sealed. Compare design_sha256 in {path.name} with the design you approved, sign the "
            "file and release the rows as the custodian: docs/custody.md, step 5. Then freeze again with the same choices."}


def _request(content):
    value = _record(content, ("schema", "custody_id", "receipt_sha256", "freeze", "freeze_sha256", "requested", "requested_by"), FREEZE, "freeze request")
    try:
        authority._time(value["requested"], "")
        right = digest(_frozen(value["freeze"])) == value["freeze_sha256"] and isinstance(value["requested_by"], str)
    except (ValueError, TypeError):
        right = False
    if not right:
        raise CustodyError("The freeze request is damaged, or it does not name the training run, its result and the design by their hashes.")
    return value


def _release_record(content):
    value = _record(content, ("schema", "custody_id", "receipt_sha256", "freeze_sha256", "design_sha256", "request_sha256", "holdout_sha256", "released"), RELEASE,
                    "release record")
    try:
        authority._time(value["released"], "")
        if not all(SHA.fullmatch(value[name]) for name in value if name.endswith("_sha256")):
            raise ValueError
    except (ValueError, TypeError):
        raise CustodyError("The release record is damaged or from another version.") from None
    return value


def _other(record):
    return (f"The holdout was already released on {record['released'][:10]} for another frozen design ({record['design_sha256'][:12]}). It is given out for one "
            "design only. A new design needs new data.")


def release(receipt, freeze_receipt, inbox):
    """Give out the held-out rows for one signed freeze request. For the custodian.

    ``receipt`` is the path of the receipt in the vault. ``freeze_receipt`` is the path of the freeze request, with its signature beside it
    as ``.sig``. The vault keeps both before a row leaves. The same request can be repeated, and any other one is refused for good.
    """
    path = place(receipt, "receipt in the vault")
    own, vault = path.parent, path.parent.parent
    if path.name != "receipt.json" or not os.path.lexists(own / "holdout.csv"):
        raise CustodyError("Give the receipt that lies in the vault beside holdout.csv. The copy in the inbox can be changed by Jarvis.")
    inbox = folder(inbox, "inbox")
    with _alone(vault):
        content = take(path, "receipt in the vault", MAX_RECORD)
        held = _receipt(content)
        identifier = held["custody_id"]
        kept = _kept(vault)
        if identifier not in kept or own.name != identifier:
            raise CustodyError("The receipt lies in the wrong folder of the vault. Restore the vault from its backup.")
        if kept[identifier][2]:
            raise CustodyError(f"This division was replaced by {kept[identifier][2]}. Its rows are not given out any more.")
        asked = take(freeze_receipt, "freeze request", MAX_RECORD)
        signature = take(os.fspath(freeze_receipt) + ".sig", "signature of the freeze request (the same name with .sig)", authority.MAX_SIGNATURE)
        signers = take(vault / SIGNERS, "list of keys that may sign, the file 'signers' in the vault", authority.MAX_POLICY)
        try:
            found = authority._signature_status(asked, signature, signers, SIGNER, NAMESPACE)
        except authority._Refused as problem:
            raise CustodyError(authority.REASONS[problem.code] + " Nothing was released.") from None
        if found != "valid":
            raise CustodyError("The signature of the freeze request does not come from a key in the vault's list, or it covers other content. Nothing was released.")
        value = _request(asked)
        if (value["custody_id"], value["receipt_sha256"]) != (identifier, sha256(content).hexdigest()):
            raise CustodyError("The freeze request is for another dataset or another receipt. Nothing was released.")
        moment, requested = datetime.now(timezone.utc), authority._time(value["requested"], "")
        if not authority._time(held["created"], "") <= requested <= moment + timedelta(minutes=5):
            raise CustodyError("The freeze request is dated before the division or in the future. Check the clock, then ask Jarvis for a new request.")
        rows = take(own / "holdout.csv", "holdout file in the vault")
        if sha256(rows).hexdigest() != held["holdout"]["file_sha256"]:
            raise CustodyError("The holdout file in the vault was changed. Nothing was released. Restore the vault from its backup.")
        record = {"schema": RELEASE, "custody_id": identifier, "receipt_sha256": value["receipt_sha256"], "freeze_sha256": value["freeze_sha256"],
                  "design_sha256": value["freeze"]["design_sha256"], "request_sha256": sha256(asked).hexdigest(), "holdout_sha256": held["holdout"]["file_sha256"],
                  "released": moment.isoformat()}
        try:
            # First the commitment, for good. Then the rows. Then the record that tells Jarvis that the rows are complete.
            publish(own / "released.json", _document({**record, "request": asked.decode("utf-8"), "signature": signature.decode("ascii")}))
        except FileExistsError:
            record = _committed(own)
            if record["freeze_sha256"] != value["freeze_sha256"]:
                raise CustodyError(_other(record)) from None
        except (OSError, UnicodeError) as problem:
            raise CustodyError(f"The release cannot be recorded in the vault ({type(problem).__name__}). Nothing was released.") from None
        _deliver(inbox / f"{identifier}.holdout.csv", rows, "holdout file in the inbox")
        _deliver(inbox / f"{identifier}.release.json", _document(record), "release record in the inbox")
    return {**record, "holdout_path": str(inbox / f"{identifier}.holdout.csv"), "next_action": "Freeze again in Jarvis with the same choices. It opens the holdout only for this design."}


def _committed(own):
    """The release that the vault remembers, without the request and signature that it keeps as proof."""
    try:
        value = authority._strict_json(take(own / "released.json", "release record in the vault", 2 * MAX_RECORD))
        return _release_record(_document({name: part for name, part in value.items() if name not in ("request", "signature")}))
    except (ValueError, TypeError, AttributeError):
        raise CustodyError("The release record in the vault is damaged. The holdout counts as given out, and nothing more is released.") from None


# ---------------------------------------------------------------- Jarvis: the rows and how they were kept

def _released(entry, receipt):
    """The custodian's release record in the inbox, or None. Raises when it does not belong to this receipt or this custodian."""
    path = _beside(entry, receipt, ".release.json")
    if not os.path.lexists(path):
        return None
    record = _release_record(take(path, "release record", MAX_RECORD))
    if (record["custody_id"], record["receipt_sha256"], record["holdout_sha256"]) != (receipt["custody_id"], entry["custody"], receipt["holdout"]["file_sha256"]):
        raise CustodyError("The release record belongs to another dataset or another receipt.")
    keeper, writer = _owner(receipt["vault"]), _owner(path)
    if keeper and writer and keeper != writer:
        raise CustodyError("The release record was not written by the account that keeps the vault, so it is no release.")
    return record


def custody_rows(entry, frozen):
    """The CSV with the held-out rows, exactly as the custodian pinned them at the division, for exactly this frozen design."""
    receipt = of(entry)
    if receipt is None:
        raise CustodyError("This dataset has no custody. Its holdout is read from its own file.")
    fingerprint, record = digest(_frozen(frozen)), _released(entry, receipt)
    if record is None:
        raise NotReleased("The custodian has not released the holdout yet, so nothing was opened. A person signs the freeze request and releases the rows as "
                          "the custodian: docs/custody.md, step 5.")
    if record["freeze_sha256"] != fingerprint:
        raise CustodyError(_other(record))
    content = take(_beside(entry, receipt, ".holdout.csv"), "released holdout file")
    if sha256(content).hexdigest() != receipt["holdout"]["file_sha256"]:
        raise CustodyError("The released holdout file is not the one that was held back at the division. Move it away and let the custodian repeat the same release.")
    return content


def _api(library, name, restype, *argtypes):
    function = getattr(ctypes.WinDLL(library, use_last_error=True), name)
    function.restype, function.argtypes = restype, argtypes
    return function


def _sid(pointer):
    text = ctypes.c_wchar_p()
    if not _api("advapi32", "ConvertSidToStringSidW", ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(pointer, ctypes.byref(text)):
        return None
    try:
        return text.value
    finally:
        _api("kernel32", "LocalFree", ctypes.c_void_p, ctypes.c_void_p)(text)


def _owner(path):
    """The account that owns a file, or None when this process may not know."""
    if os.name != "nt":
        try:
            return str(os.lstat(path).st_uid)
        except OSError:
            return None
    owner, descriptor = ctypes.c_void_p(), ctypes.c_void_p()
    ask = _api("advapi32", "GetNamedSecurityInfoW", ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32, *[ctypes.c_void_p] * 5)
    if ask(os.fspath(path), 1, 1, ctypes.byref(owner), None, None, None, ctypes.byref(descriptor)) != 0:
        return None
    try:
        return _sid(owner)
    finally:
        _api("kernel32", "LocalFree", ctypes.c_void_p, ctypes.c_void_p)(descriptor)


def _account():
    """(this account, {its groups: attributes}). A group that is switched off, such as the administrators before a consent, is in the list."""
    if os.name != "nt":
        return str(os.geteuid()), {}

    class Member(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", ctypes.c_uint32)]

    token, close = ctypes.c_void_p(), _api("kernel32", "CloseHandle", ctypes.c_int, ctypes.c_void_p)
    process = _api("kernel32", "GetCurrentProcess", ctypes.c_void_p)()
    if not _api("advapi32", "OpenProcessToken", ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)(process, 8, ctypes.byref(token)):
        raise OSError("no token")
    try:
        ask = _api("advapi32", "GetTokenInformation", ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)

        def read(kind):
            size = ctypes.c_uint32()
            ask(token, kind, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not ask(token, kind, buffer, size, ctypes.byref(size)):
                raise OSError("no token information")
            return buffer

        user, groups = read(1), read(2)
        members = (Member * ctypes.c_uint32.from_buffer(groups).value).from_buffer(groups, ctypes.sizeof(ctypes.c_void_p))
        return _sid(Member.from_buffer(user).sid), {_sid(member.sid): member.attributes for member in members}
    finally:
        close(token)


def _refused(path, way):
    """True if the system refuses this account this way to the file, False if it allows it, None if that cannot be tested.

    Nothing is read or changed. Python's own open() does not tell a refusal from a file that another program has locked.
    """
    if os.name != "nt":
        if way in TAKE_OVER:
            return True  # Only the owner and root can change the permissions, and both are asked about separately.
        try:
            os.close(os.open(path, (os.O_WRONLY if way == WRITE else os.O_RDONLY) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)))
            return False
        except PermissionError:
            return True
        except OSError:
            return None
    create = _api("kernel32", "CreateFileW", ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                           ctypes.c_uint32, ctypes.c_void_p)
    # Shared with everybody, an existing file only, with backup rights if the account has them, and never through a link.
    handle = create(os.fspath(path), way, 7, None, 3, 0x02200000, None)
    if handle == ctypes.c_void_p(-1).value:
        return True if ctypes.get_last_error() == 5 else None
    _api("kernel32", "CloseHandle", ctypes.c_int, ctypes.c_void_p)(handle)
    return False


def _fixed(path):
    """Whether this account cannot change a file. Its owner stays the same when somebody else writes into it, so the owner alone shows nothing."""
    return all(_refused(path, way) for way in (WRITE, *TAKE_OVER))


def _reach(entry, receipt):
    """Why it is not shown that this account cannot get at the rows, or None when it is."""
    path, size = receipt["vault"], receipt["holdout"]["bytes"]
    try:
        place(path, "vault file")
        found = os.lstat(path)
    except (CustodyError, OSError) as problem:
        # Also when the file is merely gone. A refusal proves nothing unless the file is known to be there.
        return f"it cannot be shown that the vault file is where the receipt says. {problem if isinstance(problem, CustodyError) else ''}".rstrip()
    if not stat.S_ISREG(found.st_mode) or found.st_size != size:
        return "the file at the place of the vault is not the one that the receipt describes."
    try:
        user, groups = _account()
    except OSError:
        return "the system does not say which account this is."
    if user in ("0", SYSTEM) or any(groups.get(name, 0) & 4 for name in ALL_FILES):
        return "Jarvis runs with administrator rights or as a backup operator, and those open every file. Start it without them."
    answers = [_refused(path, way) for way in (READ, *TAKE_OVER)]
    if answers[0] is False:
        return "this account can open the file with the held-out rows."
    owner = _owner(path)
    if owner is None:
        return "the system does not say who owns the vault file. Let the Jarvis account read the permissions of the vault: docs/custody.md, step 2."
    if owner == user or owner in groups:
        return "the vault file belongs to this account or to a group it is in, so it can give itself the permission."
    if False in answers:
        return "this account can change the permissions of the vault file."
    if None in answers:
        return "it could not be tested whether this account can open the vault file. Another program may be using it. Try again."
    shown = f"{os.fspath(entry['path'])}.custody.json"
    if _owner(shown) != owner:
        # Whoever writes a receipt could point it at any locked file. Windows writes down who made a file, and only an administrator can change that.
        return "the receipt in the inbox was not written by the account that keeps the vault. Do not copy it, let the custodian put it there."
    if not _fixed(shown):
        return "this account can change the receipt in the inbox. Correct the permissions of the inbox: docs/custody.md, step 2."
    return None


LIMITS = "An administrator of this computer can still open it, and nobody can show what a person or an AI knew about that time already."


def status(entry):
    """How the holdout of this dataset is kept, tried out now. ``enforced`` is true only for a file of another account that refused this one."""
    try:
        receipt = of(entry)
    except CustodyError as problem:
        return {"enforced": False, "stage": "unknown", "statement": f"{OPEN}its custody cannot be shown. {problem}"}
    if receipt is None:
        return {"enforced": False, "stage": "none", "statement": f"{OPEN}its rows lie in a file that this account can open. Jarvis did not show them before the freeze, "
                "and nobody can show from here that they were not looked at another way."}
    stage = "sealed"
    try:
        record = _released(entry, receipt)
        stage = "released" if record else "sealed"
        reason = _reach(entry, receipt)
        if not reason and record is None and os.path.lexists(_beside(entry, receipt, ".holdout.csv")):
            reason = "a file with the name of the released rows lies in the inbox, and there is no release."
        if not reason and record and _owner(_beside(entry, receipt, ".release.json")) is None:
            reason = "the system does not say who wrote the release record."
        if not reason and record and not _fixed(_beside(entry, receipt, ".release.json")):
            reason = "this account can change the release record in the inbox. Correct the permissions of the inbox: docs/custody.md, step 2."
    except CustodyError as problem:
        record, stage, reason = None, "unknown", str(problem)
    given = {"released": record["released"], "freeze_sha256": record["freeze_sha256"], "design_sha256": record["design_sha256"]} if record else {}
    if reason:
        return {"enforced": False, "stage": stage, "statement": OPEN + reason, **given}
    if record:
        return {"enforced": True, "stage": stage, **given, "statement": "The holdout was technically enforced until its release: another account of this computer kept the rows, "
                f"this account cannot open the vault, and the rows were given out on {record['released'][:10]} for the frozen design {record['design_sha256'][:12]}. {LIMITS}"}
    return {"enforced": True, "stage": stage, "statement": "The holdout is technically enforced: another account of this computer keeps the rows, and the system refused this "
            f"account just now when it tried to open them. {LIMITS}"}


# ---------------------------------------------------------------- commands

def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m kit.custody", description="Keep held-out rows with a second account. See docs/custody.md.")
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("split", help="As the custodian: divide a file into training rows and rows for the vault")
    one.add_argument("source")
    for name in ("date-column", "training-through", "vault"):
        one.add_argument("--" + name, required=True)
    one.add_argument("--inbox")
    one.add_argument("--entry-column", help="Column with the start of the holding period, when it is not named entry_date, entry_at, window_start or outcome_start")
    one.add_argument("--replaces", help="ID of the division that this revised file replaces")
    two = commands.add_parser("release", help="As the custodian: give out the rows for one signed freeze request")
    two.add_argument("receipt")
    two.add_argument("freeze_request")
    two.add_argument("--inbox", required=True)
    three = commands.add_parser("status", help="As the Jarvis account: try whether the vault is closed")
    three.add_argument("dataset_id")
    args = parser.parse_args(argv)
    try:
        if args.command == "split":
            answer = split_file(args.source, args.date_column, args.training_through, args.vault, inbox=args.inbox, entry_column=args.entry_column, replaces=args.replaces)
        elif args.command == "release":
            answer = release(args.receipt, args.freeze_request, args.inbox)
        else:
            from . import gate
            gate.entered()
            entry = datasets.registry(datasets.ROOT).get(args.dataset_id)
            if entry is None:
                raise CustodyError("No dataset with that ID is registered.")
            answer = status(entry)
    except (OSError, ValueError) as problem:
        parser.exit(1, f"{problem}\n")
    print(json.dumps(answer, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

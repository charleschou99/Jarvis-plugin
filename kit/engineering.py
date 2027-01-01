import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from . import gate
from .store import clean


def git(repo, *args, patch=None):
    # A repository can name a program that Git starts for each look at its files. No review needs it.
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(repo), *args], input=patch, capture_output=True)


class CheckoutDirectory(tempfile.TemporaryDirectory):
    def cleanup(self):
        # A recently exited child can leave a short-lived sharing lock on Windows.
        for delay in (0.05, 0.1, 0.2, 0.4):
            try:
                super().cleanup()
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (5, 32):
                    raise
                time.sleep(delay)
        super().cleanup()


def contents(root, base, paths):
    """Every version of a file that the diff of these paths can show: in the folder, staged and at the base commit.

    A path can name a removed or replaced folder. The diff then shows every file that was below it.
    """
    blobs = {}
    for command in (("ls-tree", "-r", "-z", base), ("ls-files", "--stage", "-z")):
        listed = git(root, "--literal-pathspecs", *command, "--", *paths)
        if listed.returncode:
            raise ValueError("Unable to read the selected files.")
        for entry in filter(None, listed.stdout.split(b"\0")):
            details, name = entry.split(b"\t", 1)
            mode, *ids = details.split()
            if mode != b"160000":  # A submodule holds no content of its own.
                blobs[ids[1] if command[0] == "ls-tree" else ids[0], name.decode("utf-8", errors="replace")] = None
    for name in dict.fromkeys([*paths, *(name for _, name in blobs)]):
        if (root / name).is_file():
            yield name, (root / name).read_bytes()
    stored = git(root, "cat-file", "--batch", patch=b"".join(blob + b"\n" for blob, _ in blobs)).stdout
    for _, name in blobs:
        header, _, stored = stored.partition(b"\n")
        if len(header.split()) != 3:
            raise ValueError("Unable to read the selected files.")
        size = int(header.split()[2])
        yield name, stored[:size]
        stored = stored[size + 1:]


def collect_change(repo, files, check, inspect=None):
    gate.unavailable("boundary:run_check_command")
    """Capture the requested change only; the caller supplies the local check command and may inspect the files first."""
    root = Path(repo).resolve(strict=True)
    location = git(root, "rev-parse", "--show-toplevel")
    if location.returncode or Path(location.stdout.decode("utf-8").strip()).resolve() != root:
        raise ValueError("Supply the root of a Git worktree with a base commit.")
    base = git(root, "rev-parse", "--verify", "HEAD")
    if base.returncode:
        raise ValueError("The worktree needs a base commit.")
    base_sha = base.stdout.decode("ascii").strip()
    paths = []
    for name in files:
        path = Path(os.path.abspath(root / name))
        rel = path.relative_to(root)
        if (not rel.parts or any(part.lower() in (".git", ".env")
                                 or (part.lower().startswith(".env.") and part.lower() != ".env.example")
                                 for part in rel.parts)
                or path.resolve() != path or path.is_dir()):
            raise ValueError("Choose individual source files.")
        paths.append(rel.as_posix())
    paths = list(dict.fromkeys(paths))
    if not paths:
        raise ValueError("Choose individual source files.")
    if inspect:
        inspect(contents(root, base_sha, paths))
    diff_options = ("--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames",
                    "--src-prefix=a/", "--dst-prefix=b/")
    diff = git(root, "--literal-pathspecs", "diff", *diff_options, base_sha, "--", *paths)
    if diff.returncode:
        raise ValueError("Unable to read the working diff.")
    patches = [diff.stdout]
    for path in paths:
        if git(root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", path).returncode and (root / path).is_file():
            untracked = git(root, "diff", "--no-index", *diff_options, "--", "/dev/null", path)
            if untracked.returncode != 1 or not untracked.stdout:
                raise ValueError("Unable to capture a selected untracked file.")
            patches.append(untracked.stdout)
    patch = b"".join(patches)
    if not patch:
        raise ValueError("No changes found in the selected files.")
    if not check or not isinstance(check, list) or not all(isinstance(arg, str) for arg in check):
        raise ValueError("Supply a trusted local verification command as a JSON array.")
    change = {"base": base_sha, "files": paths, "patch": patch.decode("utf-8"), "check": check}
    if clean(change) != change:
        raise ValueError("The selected change or check contains a configured credential.")
    return change


def verify_change(repo, change, settings=None):
    """Run the check in a copy with only this change. ``settings`` gives the variables that the check needs there, from the folder of the copy."""
    gate.unavailable("boundary:run_check_command")
    with CheckoutDirectory(prefix="jarvis-engineering-") as tmp:
        checkout = Path(tmp) / "checkout"
        steps = (
            (Path(tmp), ("clone", "--quiet", "--no-hardlinks", "--no-checkout", "--", str(Path(repo).resolve()),
                         str(checkout)), None),
            (checkout, ("checkout", "--quiet", "--detach", change["base"]), None),
            (checkout, ("apply", "--whitespace=nowarn", "--index", "-"), change["patch"].encode("utf-8")),
        )
        for cwd, args, patch in steps:
            result = git(cwd, *args, patch=patch)
            if result.returncode:
                detail = result.stderr.decode("utf-8", errors="replace")[-2000:].strip()
                raise ValueError(f"Engineering verification could not {args[0]} the isolated patch. {detail}")
        env = None if settings is None else {**os.environ, **settings(checkout)}
        checked = subprocess.run(change["check"], cwd=checkout, env=env, capture_output=True, encoding="utf-8",
                                 errors="replace", timeout=120)
        if checked.returncode:
            # The output can quote a file whose holdout is sealed. Show it to whoever ran the check and never save it.
            # Mask before cutting: a key cut in two would no longer be recognised.
            print(clean(checked.stdout + "\n" + checked.stderr)[-2000:], file=sys.stderr)
            raise ValueError(f"Engineering check exited {checked.returncode}. Its output was shown when it ran and is not saved.")
    if collect_change(repo, change["files"], change["check"]) != change:
        raise ValueError("The selected diff changed during verification. Review the current diff.")
    return {**change, "checks": "passed", "status": "awaiting human code review"}

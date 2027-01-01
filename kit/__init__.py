"""Shared Jarvis research engine."""
import os
import sys
from importlib.machinery import PathFinder


class _StandardLibrary:
    """A neighbouring file must never supply a standard-library import to a measured process.

    Limit the exclusion to the actual product search paths. Keep the interpreter's own
    built-in and frozen loaders, its standard library, and the normal third-party paths.
    This does not try to establish the identity of Python or of the installed dependencies.
    """
    _root = os.path.normcase(os.path.realpath(os.path.dirname(os.path.dirname(__file__))))

    @classmethod
    def find_spec(cls, fullname, path=None, target=None):
        if path is not None or fullname not in sys.stdlib_module_names:
            return None
        search = []
        for name in sys.path:
            if not isinstance(name, str):
                continue
            absolute = os.path.normcase(os.path.realpath(name or "."))
            if absolute != cls._root and not (os.path.dirname(absolute) == cls._root and
                    os.path.basename(absolute) in ("lab", "kit", "graph", "daily", "recipes")):
                search.append(name)
        found = PathFinder.find_spec(fullname, search, target)
        if found is None:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
        return found


if PathFinder in sys.meta_path:
    sys.meta_path.insert(sys.meta_path.index(PathFinder), _StandardLibrary)

from . import runtime  # First, see there: Python gets the code of everything that follows from what this module measured.

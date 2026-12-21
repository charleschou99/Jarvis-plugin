"""Calculation programs written in chat: a strict screen, a fixed wrapper and a store.

A researcher who works only in a chat window has no command line, so the assistant sends
the text of a calculation to Jarvis and Jarvis runs it. This module decides which program
text Jarvis is willing to run that way and turns it into a script that follows the
``kit/receipts.py`` script contract.

A calculation program is plain Python that defines one function::

    def compute(inputs):
        rows = inputs["contracts"]            # list of {column: str}, exactly as in the CSV
        return {"contract_count": len({row["contract_id"] for row in rows})}

``inputs`` maps each input name to the rows of its partition. The function returns a dict
of named values, each a finite number or a string. Jarvis reads the request, calls
``compute`` and writes the result; the program never touches a file.

The screen (``problems``) checks the exact bytes that will run, header and footer included,
with ``ast.parse`` on those bytes. It allows arithmetic on the rows and nothing else:

  * imports only from ``MODULES``, and only the listed members (``from statistics import
    mean``, or ``import statistics`` used as ``statistics.mean``). A name bound by
    ``import module`` may be used only as ``module.member``; it cannot be reassigned,
    passed around or aliased, because several standard modules expose ``sys`` or ``os``
    as attributes;
  * no identifier that starts with two underscores, and no use or rebinding of a builtin
    outside ``ALLOWED_BUILTINS`` (so no ``open``, ``eval``, ``exec``, ``compile``,
    ``__import__``, ``getattr``, ``globals``, ``vars``, ``type``, ``input``, ``print``).
    This covers every way a name can be bound, the ``as`` name of an import included:
    ``import statistics as __builtins__`` would replace the builtins of every function
    defined after it;
  * every name the program reads is an allowed builtin, a name the program itself binds,
    or an imported module used as ``module.member``. A name that would only resolve
    through the interpreter (``sys``, ``codecs``) is refused;
  * no attribute whose name starts with an underscore, and none of the introspection
    attributes that lead from a generator, frame, traceback or code object back to the
    interpreter (``gi_frame``, ``f_globals``, ``tb_frame``, ``co_consts``, ``mro`` ...);
  * ``.format`` only on a text literal whose ``{...}`` fields do not look inside a value
    (no ``.`` or ``[``), and never ``.format_map``: a format field follows attributes at
    run time, where the screen cannot see them;
  * no ``class``, ``match``, ``async`` or ``await``, no type-alias statement and no type
    parameters.

The fixed first two lines pin the source encoding, so an encoding cookie in the program
cannot make Python read different code from the code that was screened.

This is a screen, not a sandbox. It refuses every way known to this module of reaching a
file, the network, another process or the interpreter's internals, and
``behavior_tests/test_claim_programs.py`` keeps the known escapes as tests. It does not
prove that no other way exists. The program still runs under ``receipts.run_script``: a
separate process, isolated mode, a minimal environment, a temporary working directory and
a timeout that kills the process tree. The command line (``run.py record-computed``)
accepts any script and is not screened; it is the developer's surface.

Refusal reason (``kit.refusals.Refused.reason``): ``program_refused``; ``findings`` holds
one finding per problem with the 1-based ``line`` in the program as the assistant wrote it.

The screen does not know the claim's definition. The script-constant rule (every number
other than 0, 1 and 2 written in the definition) is applied to the wrapped bytes when they
run, by ``receipts.record_computed`` and ``recompute.submit``; its findings also give lines
in the program as the assistant wrote it.
"""
import ast
import builtins
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import re
import string
import threading

from .refusals import Refused, finding


ENTRY = "compute"
MAX_CHARS = 20_000
HEADER = ("# -*- coding: utf-8 -*-\n"
          "# Calculation program run by Jarvis. The compute function below was written in chat.\n")
FOOTER = '''

def _jarvis_main():
    import json
    import sys
    with open(sys.argv[1], encoding="utf-8") as stream:
        request = json.load(stream)
    values = compute(request["inputs"])
    with open(sys.argv[2], "w", encoding="utf-8") as stream:
        json.dump({"values": values}, stream)


if __name__ == "__main__":
    _jarvis_main()
'''
CONTRACT = """\
Write plain Python that defines one function, compute(inputs), from the claim's
plain-language definition alone. inputs maps each input name to that partition's rows: a
list of dicts, one per row, every value a string exactly as in the CSV. Return a dict of
named values; each value is a finite number or a string. The program does arithmetic on
the rows and nothing else: no files, no network, no other programs. It may import only
these standard modules: math, statistics, datetime, decimal, fractions, collections,
itertools, functools, operator, bisect, heapq, re, json, calendar. It may not print, define
a class, import typing, add an "if __name__" block or use a name that starts with two
underscores. Format text with an f-string. Every number in the program other than 0, 1
and 2, digits inside text included (a date, a cut-off, a rounding), must also be written
in the claim's definition, so the second calculation and the reader see it. Jarvis runs
it in a separate process."""

ALLOWED_BUILTINS = frozenset({
    "abs", "all", "any", "ascii", "bin", "bool", "callable", "chr", "complex", "dict", "divmod",
    "enumerate", "filter", "float", "format", "frozenset", "hex", "int", "isinstance", "iter", "len",
    "list", "map", "max", "min", "next", "oct", "ord", "pow", "range", "repr", "reversed",
    "round", "set", "slice", "sorted", "str", "sum", "tuple", "zip",
    "ArithmeticError", "AssertionError", "AttributeError", "Exception", "IndexError", "KeyError",
    "LookupError", "NotImplementedError", "OverflowError", "RuntimeError", "StopIteration", "TypeError",
    "ValueError", "ZeroDivisionError",
    "True", "False", "None",
})
# Names the ``site`` module adds to builtins at startup. They are listed by hand because the
# process that screens may have started without ``site`` while the process that runs has it.
SITE_NAMES = frozenset({"copyright", "credits", "exit", "help", "license", "quit"})
# None means every public member: these two are C modules whose members are functions,
# classes and numbers, with no route to another module.
MODULES = {
    "math": None,
    "itertools": None,
    "statistics": frozenset({
        "mean", "fmean", "geometric_mean", "harmonic_mean", "median", "median_low", "median_high",
        "median_grouped", "mode", "multimode", "pstdev", "pvariance", "stdev", "variance", "quantiles",
        "correlation", "covariance", "linear_regression", "NormalDist", "StatisticsError"}),
    "datetime": frozenset({"date", "datetime", "time", "timedelta", "timezone", "UTC"}),
    "decimal": frozenset({
        "Decimal", "InvalidOperation", "DivisionByZero", "ROUND_CEILING", "ROUND_DOWN", "ROUND_FLOOR",
        "ROUND_HALF_DOWN", "ROUND_HALF_EVEN", "ROUND_HALF_UP", "ROUND_UP"}),
    "fractions": frozenset({"Fraction"}),
    "collections": frozenset({"Counter", "defaultdict", "OrderedDict", "deque"}),
    "functools": frozenset({"reduce", "partial", "lru_cache", "cmp_to_key"}),
    "operator": frozenset({
        "itemgetter", "add", "sub", "mul", "truediv", "floordiv", "mod", "neg", "pos", "abs",
        "lt", "le", "eq", "ne", "ge", "gt"}),
    "bisect": frozenset({"bisect", "bisect_left", "bisect_right", "insort", "insort_left", "insort_right"}),
    "heapq": frozenset({
        "heapify", "heappop", "heappush", "heappushpop", "heapreplace", "merge", "nlargest", "nsmallest"}),
    "re": frozenset({
        "compile", "search", "match", "fullmatch", "findall", "finditer", "sub", "subn", "split", "escape",
        "IGNORECASE", "I", "MULTILINE", "M", "DOTALL", "S", "VERBOSE", "X", "ASCII", "A"}),
    "json": frozenset({"loads", "dumps"}),
    "calendar": frozenset({"monthrange", "isleap", "leapdays", "weekday"}),
}
FORBIDDEN_NAMES = frozenset(name for name in dir(builtins) if name not in ALLOWED_BUILTINS) | SITE_NAMES
_INTROSPECTION = re.compile(r"(?:gi|cr|ag|f|tb|co)_")
_FORBIDDEN_ATTRIBUTES = frozenset({"mro", "format_map"})
_REFUSED_NODES = tuple(node for node in (
    ast.ClassDef, ast.AsyncFunctionDef, ast.AsyncFor, ast.AsyncWith, ast.Await,
    *(getattr(ast, name, None) for name in ("Match", "TryStar", "TypeAlias", "TypeVar", "ParamSpec",
                                            "TypeVarTuple", "TemplateStr")),
) if node is not None)
_NODE_WORDS = {"ClassDef": "a class", "AsyncFunctionDef": "an async function", "AsyncFor": "an async loop",
               "AsyncWith": "an async with block", "Await": "await", "Match": "a match statement",
               "TryStar": "except*", "TypeAlias": "a type alias", "TypeVar": "type parameters",
               "ParamSpec": "type parameters", "TypeVarTuple": "type parameters",
               "TemplateStr": "a template string"}
_HEADER_LINES = HEADER.count("\n")
_FOOTER_DUMP = [ast.dump(node) for node in ast.parse(FOOTER).body]


def wrap(code):
    """Return the exact bytes Jarvis runs for program text ``code``: header, program, footer."""
    body = code.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    return (HEADER + body + "\n" + FOOTER).encode("utf-8")


def _name_problem(name):
    if name.startswith("__"):
        return f"The name {name} starts with two underscores."
    if name in FORBIDDEN_NAMES:
        return f"The built-in {name} is not available to a calculation."
    if name.startswith("_jarvis"):
        return f"Names that start with _jarvis are kept for Jarvis: {name}."
    return None


def _bindings(node):
    """Identifiers a node binds or declares other than through an ``ast.Name``."""
    if isinstance(node, (ast.FunctionDef, ast.Lambda)):
        spec = node.args
        names = [item.arg for item in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs)]
        names += [item.arg for item in (spec.vararg, spec.kwarg) if item is not None]
        if isinstance(node, ast.FunctionDef):
            names.append(node.name)
        return names
    if isinstance(node, ast.ExceptHandler):
        return [node.name] if node.name else []
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    if isinstance(node, ast.ImportFrom):
        return [item.asname or item.name for item in node.names if item.name != "*"]
    return []


def _plain_fields(text, depth=0):
    """True when no ``{...}`` field of a format string looks inside a value."""
    if depth > 2:
        return False
    try:
        for _, field, spec, _ in string.Formatter().parse(text):
            if field is not None and ("." in field or "[" in field):
                return False
            if spec and not _plain_fields(spec, depth + 1):
                return False
    except ValueError:
        return False
    return True


def _screen(tree):
    """Problems in the program part of a parsed, wrapped program, as (line, text) pairs."""
    statements = tree.body[:-len(_FOOTER_DUMP)]
    found = []

    def report(node, text):
        found.append((max(getattr(node, "lineno", _HEADER_LINES + 1) - _HEADER_LINES, 1), text))

    nodes = [node for statement in statements for node in ast.walk(statement)]

    # 1. Imports: allowed modules and members only. ``import module [as name]`` binds a module alias.
    aliases = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for item in node.names:
                bound = item.asname or item.name
                problem = _name_problem(bound)
                if item.name not in MODULES:
                    report(node, f"The module {item.name} is not available to a calculation.")
                elif problem:
                    report(node, problem)
                elif bound in ALLOWED_BUILTINS:
                    # An import that never runs would leave the name meaning the built-in.
                    report(node, f"{bound} is a built-in; give the module another name.")
                elif aliases.setdefault(bound, item.name) != item.name:
                    report(node, f"The name {bound} is used for two different modules.")
        elif isinstance(node, ast.ImportFrom):
            members = MODULES.get(node.module or "", ())
            if node.level or node.module not in MODULES:
                report(node, f"The module {node.module or '.'} is not available to a calculation.")
                continue
            for item in node.names:
                if item.name == "*" or item.name.startswith("_") or (members is not None
                                                                      and item.name not in members):
                    report(node, f"{node.module}.{item.name} is not available to a calculation.")

    # 2. Statements and attributes.
    module_uses = set()
    for node in nodes:
        if isinstance(node, _REFUSED_NODES):
            report(node, f"A calculation cannot use {_NODE_WORDS[type(node).__name__]}.")
        if getattr(node, "type_params", None):
            report(node, "A calculation cannot use type parameters.")
        if isinstance(node, ast.comprehension) and node.is_async:
            report(node.target, "A calculation cannot use an async comprehension.")
        if not isinstance(node, ast.Attribute):
            continue
        if (node.attr.startswith("_") or _INTROSPECTION.match(node.attr)
                or node.attr in _FORBIDDEN_ATTRIBUTES):
            report(node, f"The attribute .{node.attr} is not available to a calculation.")
        if node.attr == "format":
            literal = node.value.value if isinstance(node.value, ast.Constant) else None
            if not isinstance(literal, str):
                report(node, "Use .format only on a text literal, or use an f-string.")
            elif not _plain_fields(literal):
                report(node, "A format field may not look inside a value: no '.' or '[' between the braces.")
        if isinstance(node.value, ast.Name) and node.value.id in aliases:
            members = MODULES[aliases[node.value.id]]
            module_uses.add(id(node.value))
            if not (isinstance(node.ctx, ast.Load) and isinstance(node.value.ctx, ast.Load)
                    and (members is None or node.attr in members)):
                report(node, f"{aliases[node.value.id]}.{node.attr} is not available to a calculation.")

    # 3. Names. Everything the program binds is vetted; everything it reads must be an allowed
    #    builtin, something it binds itself, or a module alias used as alias.member.
    bound = set()
    for node in nodes:
        named = [node.id] if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) else _bindings(node)
        for name in named:
            problem = _name_problem(name)
            if not problem and name in aliases:
                problem = f"{name} is an imported module; use it only as {name}.member."
            if problem:
                report(node, problem)
            bound.add(name)
    for node in nodes:
        if not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Load) or id(node) in module_uses:
            continue
        problem = _name_problem(node.id)
        if not problem and node.id in aliases:
            problem = f"{node.id} is an imported module; use it only as {node.id}.member."
        if not problem and node.id not in ALLOWED_BUILTINS and node.id not in bound:
            problem = f"The name {node.id} is not defined in the program."
        if problem:
            report(node, problem)

    entry = [node for node in statements if isinstance(node, ast.FunctionDef) and node.name == ENTRY]
    spec = entry[0].args if len(entry) == 1 else None
    if spec is None or (len(spec.args) != 1 or spec.posonlyargs or spec.kwonlyargs or spec.vararg
                        or spec.kwarg or spec.defaults or entry[0].decorator_list):
        found.append((1, f"The program must define exactly one top-level function {ENTRY}(inputs)."))
    return found


def problems(code):
    """Return the reasons Jarvis will not run program text ``code``, as findings.

    Each finding is ``{"reason": "program_refused", "subject": None, "line": int,
    "detail": str}`` with the 1-based line in ``code``. An empty list means the program
    passed the screen.
    """
    def one(text, line=1):
        return [finding("program_refused", None, text, line)]

    if not isinstance(code, str) or not code.strip():
        return one("The program is empty.")
    if len(code) > MAX_CHARS:
        return one(f"The program is longer than {MAX_CHARS} characters.")
    try:
        ast.parse(code)
    except SyntaxError as error:
        return one(f"The program is not valid Python: {error.msg}.", error.lineno or 1)
    except (ValueError, RecursionError, MemoryError):
        return one("The program is not valid Python.")
    try:
        tree = ast.parse(wrap(code))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return one("The program does not end cleanly, so Jarvis cannot add its own last lines.")
    if (len(tree.body) < len(_FOOTER_DUMP)
            or [ast.dump(node) for node in tree.body[-len(_FOOTER_DUMP):]] != _FOOTER_DUMP):
        return one("The program does not end cleanly, so Jarvis cannot add its own last lines.")
    seen, found = set(), []
    for line, text in sorted(_screen(tree)):
        if (line, text) not in seen:
            seen.add((line, text))
            found.append(finding("program_refused", None, text, line))
    return found


_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _file(state, data):
    return (Path(state) / "claims" / "programs" / (sha256(data).hexdigest() + ".py")).absolute()


@contextmanager
def stored(state, code):
    """``store`` for the length of one request: a request that is refused leaves no file.

    Yields the script path. If the body raises and this call wrote the file, the file is
    removed again, so only programs behind a recorded claim or a recorded second-check
    attempt stay in the state directory. Requests for the same program wait for each other
    inside this process, so one that fails cannot remove the file another has just recorded.
    """
    data = wrap(code) if isinstance(code, str) else b""
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(sha256(data).digest(), threading.Lock())
    with lock:
        existed = _file(state, data).exists()
        path = store(state, code)
        try:
            yield path
        except BaseException:
            if not existed:
                try:
                    path.unlink()
                except OSError:
                    pass
            raise


def store(state, code):
    """Screen ``code`` and keep the script Jarvis will run; return its path.

    The script is written once under ``<state>/claims/programs/<sha256>.py`` (the sha256 of
    its bytes), so a recorded claim can be rerun from it later. Raises
    ``Refused("program_refused", findings=problems(code))`` when the screen refuses it.
    """
    found = problems(code)
    if found:
        raise Refused("program_refused", f"The screen found {len(found)} problem(s).", findings=found)
    data = wrap(code)
    path = _file(state, data)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(path, "xb") as handle:
            handle.write(data)
    except FileExistsError:
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            raise Refused("program_refused", "A stored program with this hash has changed.") from None
    return path

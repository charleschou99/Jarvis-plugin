"""Whether two programs are the same calculation apart from changes that cannot affect its result.

A pure function of program text: nothing is run, imported, read or written. ``identity``
parses the text with ``ast`` and reduces it to a canonical form; two programs with the same
canonical form compute the same values on every input on which both finish. Unparseable
text has no identity (``None``).

What the canonical form ignores (each step is sound under the model below):

* comments, layout, blank lines, parentheses, quote style and the spelling of a literal
  (``0x10``/``16``, ``u"a"``/``"a"``): the syntax tree does not contain them;
* the Jarvis chat wrapper (``calc_programs.wrap``): the header is comments, and the footer
  is removed when the program ends with it exactly; ``compute`` is then the entry point,
  so a wrapped program and the bare program have the same identity;
* identifiers: every name the program binds is renamed in order of first appearance,
  except names whose spelling can change a result (built-ins, names never bound,
  ``compute``, keyword-argument names, names bound in a class body, class names,
  functions used other than by a direct call, and every parameter once any call spreads
  a mapping with ``**``);
* docstrings, bare expressions that cannot raise or act (a constant, a bound name, a
  container of those, ``globals()``), ``pass``;
* assignments to a name that is never read (dropped when the value cannot raise or act,
  otherwise kept as a bare expression, so ``spare = len(rows)`` still differs);
* unused imports of listed standard modules, unused undecorated functions and plain
  classes, unreachable statements after ``return``/``raise``/``break``/``continue``, and
  branches of ``if``/``while`` on a constant, when what they remove binds only unread
  names;
* constant expressions written differently (``1 - 1`` and ``0``; ``int(5)`` and ``5``
  when ``int`` is the built-in), ``x += e`` and ``x = x + e`` when every value ``x`` can
  hold is an int, float or str, and no-op arithmetic on a value whose type is known
  (``n + 0``, ``n * 1``, ``int(n)`` for an int ``n``; ``f * 1``, ``f - 0`` for a float
  ``f``, but never ``f + 0``, which turns ``-0.0`` into ``0.0``);
* the order of consecutive assignments of constants to distinct names;
* annotations that cannot raise (``int``, ``list[str]``, ``"Row"``) on functions that are
  only called directly, and on assignments outside class bodies.

The model: a program's result depends on its input and its code, not on its own source
text. Programs that look at their own namespace or code (``globals()["x"]``, ``vars``,
``eval``, dunder attributes, ``inspect``, ``traceback``, an exception message bound with
``except ... as e``, a format string naming a dunder) are compared with renaming and every
removal that depends on names turned off; their identity is then never equal to that of a
program without such a feature. A program that reads its own file (``open(__file__)``)
is in that group; one that reads ``sys.argv[0]`` or the address in ``repr`` of its own
function is not detected and is outside the model.

Text nested more than about 240 levels deep (``1 + 1 + ... + 1`` with 250 terms) has no
identity either: the analysis would exceed Python's recursion limit. No calculation needs
that, and Python still runs it, so a caller must treat ``None`` as "cannot be checked",
never as "different".

This is a copy check, not proof of independent work: see ``same_calculation``.
"""
import ast
import builtins
import copy
import hashlib
import operator
import re

from .calc_programs import FOOTER

# Changes whenever a change here can change a digest. A stored digest is comparable only with
# one made by the same VERSION on the same Python minor version (``ast.dump`` differs between
# them): store both with it, or recompute from the script while its bytes still match.
VERSION = 1

# Canonical size (``identity(...)["size"]``) at or below which two independently written
# programs are expected to coincide: one formula over one input. See ``same_calculation``.
SMALL_PROGRAM_SIZE = 24

_BUILTINS = frozenset(dir(builtins))
_FOOTER = [ast.dump(node) for node in ast.parse(FOOTER).body]
_ROOTS = frozenset({"compute"})
_MAX_ROUNDS = 12

# Importing these has no effect a calculation can see other than binding the name.
_SAFE_MODULES = frozenset({
    "math", "cmath", "statistics", "datetime", "decimal", "fractions", "collections", "itertools",
    "functools", "operator", "bisect", "heapq", "re", "json", "calendar", "string", "random",
    "numbers", "copy", "csv", "sys", "os", "pathlib", "time", "typing", "textwrap", "unicodedata",
})
# ``from package import name`` loads a submodule when name is one; never removed.
_SUBMODULES = {"json": frozenset({"decoder", "encoder", "scanner", "tool"}),
               "collections": frozenset({"abc"}), "os": frozenset({"path"})}

# Features that let a program see its own names, code or namespace.
_REFLECTIVE_NAMES = frozenset({"globals", "locals", "vars", "dir", "eval", "exec", "compile",
                               "__import__", "breakpoint", "get_type_hints"})
_ATTRIBUTE_GETTERS = frozenset({"getattr", "setattr", "delattr", "hasattr"})
_REFLECTIVE_ATTRIBUTES = frozenset({"_getframe", "modules", "exc_info", "exception", "last_value",
                                    "last_exc", "last_traceback", "format_map", "mro", "get_type_hints",
                                    "settrace", "setprofile", "_current_frames"})
_INTROSPECTION = re.compile(r"(?:gi|cr|ag|f|tb|co)_")
_REFLECTIVE_MODULES = frozenset({
    "inspect", "traceback", "__main__", "gc", "ctypes", "dis", "code", "codeop", "pdb", "bdb",
    "importlib", "runpy", "linecache", "tracemalloc", "faulthandler", "logging", "warnings",
    "symtable", "ast", "tokenize", "pickle", "copyreg", "marshal", "annotationlib", "builtins",
})

_TOP = "?"                       # type not yet known during inference
_NUMERIC = ("int", "float")
_INERT_TYPES = frozenset({"int", "float", "str", "bool", "bytes", "complex", "list", "dict", "set",
                          "frozenset", "tuple", "type", "object"})
_GENERIC = frozenset({"list", "dict", "set", "frozenset", "tuple", "type"})
_PURE_CALLS = frozenset({"globals", "locals", "vars", "dir"})
_FOLDABLE_CALLS = {"int": int, "float": float, "str": str, "bool": bool, "abs": abs, "len": len,
                   "ord": ord, "chr": chr, "round": round, "min": min, "max": max}
_BINOPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
           ast.Pow: operator.pow, ast.LShift: operator.lshift, ast.RShift: operator.rshift,
           ast.BitOr: operator.or_, ast.BitXor: operator.xor, ast.BitAnd: operator.and_}
_CMPOPS = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
           ast.Gt: operator.gt, ast.GtE: operator.ge,
           ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}
_UNARY = {ast.USub: operator.neg, ast.UAdd: operator.pos, ast.Not: operator.not_, ast.Invert: operator.invert}
_CONSTANT_TYPES = (int, float, complex, str, bytes, bool, type(None))
_LIMIT = 4096                    # largest folded string, bytes or int bit length
_STOPS = (ast.Return, ast.Raise, ast.Continue, ast.Break)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


# ------------------------------------------------------------------------------ public

def identity(code):
    """Canonical identity of a program, or None when ``code`` (str or bytes) is not Python
    or is nested too deeply to analyse.

    Returns ``{"sha256": str, "size": int, "reflective": bool, "wrapped": bool}``:
    ``sha256`` is the digest of the canonical form; ``size`` counts the syntax nodes of its
    calculation, leaving out imports and the blocks that only read the request file or
    write ``{"values": name}`` to the result file (see ``_size``);
    ``reflective`` is True when the program can see its own names or code, so only
    layout, comments, docstrings, ``pass``, bare constants and constant folding were
    normalised; ``wrapped`` is True when the Jarvis chat footer was found and removed.
    Bytes are decoded as Python decodes a source file (BOM and coding cookie); text is
    parsed as it is.
    """
    tree = _parse(code)
    if tree is None:
        return None
    try:
        wrapped = _unwrap(tree)
        full = _reduce(copy.deepcopy(tree), full=True)
        reflective = _reflective(full)
        if reflective:
            canonical = _reduce(tree, full=False)
        else:
            canonical = _Renamer(full).visit(full)
        text = ("reflective\n" if reflective else "full\n") + ast.dump(
            canonical, annotate_fields=False, include_attributes=False)
        return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "size": _size(canonical),
                "reflective": reflective, "wrapped": wrapped}
    except (RecursionError, MemoryError):
        return None


def identity_sha256(code):
    """The canonical digest of ``identity(code)``, or None when ``code`` is not Python."""
    found = identity(code)
    return None if found is None else found["sha256"]


def same_calculation(first, second):
    """Compare two programs.

    Returns ``{"same": bool | None, "small": bool | None, "size": int | None,
    "first": identity | None, "second": identity | None}``. ``same`` is True when the
    canonical forms are equal, False when they differ, None when either has no identity
    (treat None as "cannot be checked", never as "different"). ``size`` is the larger
    calculation size and ``small`` is ``size <= SMALL_PROGRAM_SIZE``.

    ``same`` True means the second program is the first one up to changes that cannot
    affect the result; it is reliable for refusing a copy. ``same`` False does not show
    independent work: a copy with one real change (a reordered loop, a value computed in a
    helper, an extra call whose result is unused) is different. ``small`` True means two
    independent writers are expected to produce the same form, so ``same`` says nothing
    about copying either way.
    """
    a, b = identity(first), identity(second)
    if a is None or b is None:
        return {"same": None, "small": None, "size": None, "first": a, "second": b}
    size = max(a["size"], b["size"])
    return {"same": a["sha256"] == b["sha256"], "small": size <= SMALL_PROGRAM_SIZE, "size": size,
            "first": a, "second": b}


# ------------------------------------------------------------------------------ parsing

def _parse(code):
    if not isinstance(code, (str, bytes)):
        return None
    try:
        return ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError):
        return None


def _unwrap(tree):
    """Remove the chat wrapper footer when the module ends with it exactly."""
    tail = tree.body[-len(_FOOTER):]
    if len(tree.body) >= len(_FOOTER) and [ast.dump(node) for node in tail] == _FOOTER:
        tree.body = tree.body[:-len(_FOOTER)] or [ast.Pass()]
        return True
    return False


def _size(tree):
    """Syntax nodes of the calculation: the canonical program without its imports and without
    ``with open(sys.argv[i]) as h:`` blocks that only load the request or dump
    ``{"values": name}``. Any other shape is counted whole, so a change can only make a
    program look larger, never smaller."""
    statements = [statement for statement in tree.body if not _plumbing(statement)]
    return sum(1 for statement in statements for node in ast.walk(statement)
               if not isinstance(node, ast.expr_context))


def _plumbing(statement):
    if isinstance(statement, (ast.Import, ast.ImportFrom)):
        return True
    if not (isinstance(statement, ast.With) and len(statement.items) == 1 and len(statement.body) == 1):
        return False
    item, inner = statement.items[0], statement.body[0]
    opened = item.context_expr
    if not (isinstance(opened, ast.Call) and isinstance(opened.func, ast.Name) and opened.func.id == "open"
            and opened.args and _is_argv(opened.args[0])
            and all(isinstance(arg, ast.Constant) for arg in opened.args[1:])
            and all(isinstance(keyword.value, ast.Constant) for keyword in opened.keywords)
            and isinstance(item.optional_vars, ast.Name)):
        return False
    handle = item.optional_vars.id
    if isinstance(inner, ast.Assign) and len(inner.targets) == 1 and isinstance(inner.targets[0], ast.Name):
        value = inner.value
        while isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Constant):
            value = value.value
        return (_json_call(value, "load") and not value.keywords and len(value.args) == 1
                and isinstance(value.args[0], ast.Name) and value.args[0].id == handle)
    if (isinstance(inner, ast.Expr) and _json_call(inner.value, "dump") and len(inner.value.args) == 2
            and all(isinstance(keyword.value, ast.Constant) for keyword in inner.value.keywords)):
        dumped, target = inner.value.args
        return (isinstance(target, ast.Name) and target.id == handle and isinstance(dumped, ast.Dict)
                and len(dumped.keys) == 1 and isinstance(dumped.keys[0], ast.Constant)
                and dumped.keys[0].value == "values" and isinstance(dumped.values[0], ast.Name))
    return False


def _is_argv(node):
    return (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and isinstance(node.value, ast.Attribute) and node.value.attr == "argv"
            and isinstance(node.value.value, ast.Name))


def _json_call(node, attribute):
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == attribute
            and isinstance(node.func.value, ast.Name))


def _dump(node):
    return ast.dump(node, annotate_fields=False, include_attributes=False)


# ------------------------------------------------------------------------------ facts

def _target_names(target):
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        return [name for item in target.elts for name in _target_names(item)]
    if isinstance(target, ast.Starred):
        return _target_names(target.value)
    return []


def _alias_binding(alias):
    return alias.asname or alias.name.split(".")[0]


def _bindings(node):
    """Names bound or declared by one node other than through ``ast.Name``."""
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
        return [node.name]
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return [_alias_binding(alias) for alias in node.names if alias.name != "*"]
    if isinstance(node, ast.ExceptHandler):
        return [node.name] if node.name else []
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    if isinstance(node, (ast.MatchAs, ast.MatchStar)):
        return [node.name] if node.name else []
    if isinstance(node, ast.MatchMapping):
        return [node.rest] if node.rest else []
    if type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple"):
        return [node.name]
    return []


def _definite(statement):
    """Names a statement has bound once it completes normally."""
    if isinstance(statement, ast.Assign):
        return {name for target in statement.targets for name in _target_names(target)}
    if isinstance(statement, ast.AnnAssign) and statement.value is not None:
        return set(_target_names(statement.target))
    if isinstance(statement, (ast.Import, ast.ImportFrom, *_FUNCTIONS, ast.ClassDef)):
        return set(_bindings(statement))
    return set()


class _Facts:
    """Whole-program facts about names, recomputed after every change."""

    def __init__(self, tree):
        self.bound, self.deleted, self.declared, self.keywords = set(), set(), set(), set()
        self.class_bound, self.loaded_otherwise = set(), set()
        self.star = False
        call_funcs = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                call_funcs.add(id(node.func))
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Store):
                    self.bound.add(node.id)
                elif isinstance(node.ctx, ast.Del):
                    self.bound.add(node.id)
                    self.deleted.add(node.id)
            self.bound.update(_bindings(node))
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                self.declared.update(node.names)
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                self.star = True
            if isinstance(node, ast.keyword) and node.arg:
                self.keywords.add(node.arg)
            if isinstance(node, ast.ClassDef):
                for statement in node.body:
                    self.class_bound.update(_definite(statement))
                    if isinstance(statement, ast.AnnAssign):
                        self.class_bound.update(_target_names(statement.target))
                    for inner in ast.walk(statement):
                        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store):
                            self.class_bound.add(inner.id)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and id(node) not in call_funcs:
                self.loaded_otherwise.add(node.id)
        self.unsafe = self.deleted | self.declared
        self.safe_builtins = frozenset() if self.star else _BUILTINS - self.bound
        # functions whose object is used other than by a direct call, or handed to a decorator
        self.exposed = set()
        for node in ast.walk(tree):
            if isinstance(node, _FUNCTIONS) and (node.decorator_list or node.name in self.loaded_otherwise):
                self.exposed.add(node.name)


# ------------------------------------------------------------------------------ types

def _infer_types(tree, facts):
    """Map each name to "int", "float" or "str" when every value it can hold has that exact type."""
    events, recorded, unknown = {}, set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    events.setdefault(target.id, []).append((None, node.value))
                    recorded.add(id(target))
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            events.setdefault(node.target.id, []).append((type(node.op), node.value))
            recorded.add(id(node.target))
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and isinstance(node.target, ast.Name):
            if node.value is not None:
                events.setdefault(node.target.id, []).append((None, node.value))
            recorded.add(id(node.target))
        unknown.update(_bindings(node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and id(node) not in recorded:
            unknown.add(node.id)
    if facts.star:
        return {}
    types = {name: _TOP for name in events if name not in unknown and name not in _BUILTINS}

    def solve():
        changed = True
        while changed:
            changed = False
            for name in list(types):
                found = set()
                for op, value in events[name]:
                    kind = _type(value, types, facts)
                    if op is not None:
                        kind = _binop_type(op, types[name], kind, value)
                    found.add(kind)
                found.discard(_TOP)
                new = types[name] if not found else (found.pop() if len(found) == 1 else None)
                if new is None:
                    del types[name]
                    changed = True
                elif new != types[name]:
                    types[name] = new
                    changed = True

    solve()
    for name in [name for name, kind in types.items() if kind == _TOP]:
        del types[name]
    solve()
    return types


def _binop_type(op, left, right, right_node=None):
    if left is None or right is None:
        return None
    if _TOP in (left, right):
        return _TOP
    if left == right == "int":
        if op in (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.LShift, ast.RShift,
                  ast.BitAnd, ast.BitOr, ast.BitXor):
            return "int"
        if op is ast.Div:
            return "float"
        if (op is ast.Pow and isinstance(right_node, ast.Constant) and type(right_node.value) is int
                and right_node.value >= 0):
            return "int"
        return None
    if left in _NUMERIC and right in _NUMERIC:
        return "float" if op in (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod) else None
    if left == right == "str" and op is ast.Add:
        return "str"
    if {left, right} == {"str", "int"} and op is ast.Mult:
        return "str"
    return None


def _type(node, types, facts):
    if isinstance(node, ast.Constant):
        return {int: "int", float: "float", str: "str"}.get(type(node.value))
    if isinstance(node, ast.Name):
        return types.get(node.id)
    if isinstance(node, ast.BinOp):
        return _binop_type(type(node.op), _type(node.left, types, facts), _type(node.right, types, facts),
                           node.right)
    if isinstance(node, ast.UnaryOp):
        kind = _type(node.operand, types, facts)
        if kind == _TOP:
            return _TOP
        if isinstance(node.op, (ast.USub, ast.UAdd)) and kind in _NUMERIC:
            return kind
        if isinstance(node.op, ast.Invert) and kind == "int":
            return "int"
        return None
    if isinstance(node, ast.IfExp):
        left, right = _type(node.body, types, facts), _type(node.orelse, types, facts)
        if None in (left, right):
            return None
        return left if left == right or right == _TOP else (right if left == _TOP else None)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in facts.safe_builtins
            and not node.keywords and not any(isinstance(arg, ast.Starred) for arg in node.args)):
        return {"len": "int", "int": "int", "float": "float", "ord": "int", "chr": "str"}.get(node.func.id)
    return None


# ------------------------------------------------------------------------------ folding

def _constant_ok(value):
    if type(value) not in _CONSTANT_TYPES:
        return False
    if isinstance(value, (str, bytes)) and len(value) > _LIMIT:
        return False
    if type(value) is int and value.bit_length() > _LIMIT:
        return False
    return True


def _fold_binop(op, left, right):
    if type(left) not in _CONSTANT_TYPES or type(right) not in _CONSTANT_TYPES:
        return None
    if op is ast.Pow and isinstance(right, (int, float)) and abs(right) > 64 and isinstance(left, (int, float)) \
            and abs(left) > 1:
        return None
    if op is ast.LShift and isinstance(right, int) and right > _LIMIT:
        return None
    if op is ast.Mult:
        for seq, times in ((left, right), (right, left)):
            if isinstance(seq, (str, bytes)) and isinstance(times, int) and len(seq) * max(times, 0) > _LIMIT:
                return None
    function = _BINOPS.get(op)
    if function is None:
        return None
    try:
        value = function(left, right)
    except Exception:  # noqa: BLE001 - an expression that raises is left as written
        return None
    return (value,) if _constant_ok(value) else None


class _Fold(ast.NodeTransformer):
    """Fold constant expressions; with ``calls``, also calls of unshadowed built-ins on constants."""

    def __init__(self, facts, types, calls):
        self.facts, self.types, self.calls = facts, types, calls

    def visit_Constant(self, node):
        node.kind = None
        return node

    def visit_BinOp(self, node):
        self.generic_visit(node)
        if isinstance(node.left, ast.Constant) and isinstance(node.right, ast.Constant):
            folded = _fold_binop(type(node.op), node.left.value, node.right.value)
            if folded is not None:
                return ast.Constant(folded[0])
        return self._noop(node) if self.types is not None else node

    def _noop(self, node):
        """``n + 0``, ``n * 1`` and the like when the other operand's exact type makes them identities."""
        op = type(node.op)
        for value, other, right_side in ((node.left, node.right, True), (node.right, node.left, False)):
            if not isinstance(other, ast.Constant):
                continue
            kind, constant = _type(value, self.types, self.facts), other.value
            if kind == "int" and type(constant) is int:
                if constant == 0 and (op is ast.Add or (right_side and op in (
                        ast.Sub, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift))):
                    return value
                if constant == 0 and not right_side and op in (ast.BitOr, ast.BitXor):
                    return value
                if constant == 1 and (op is ast.Mult or (right_side and op is ast.FloorDiv)):
                    return value
            if kind == "float" and type(constant) in (int, float):
                if constant == 1 and (op is ast.Mult or (right_side and op is ast.Div)):
                    return value
                if constant == 0 and right_side and op is ast.Sub:
                    return value
            if kind == "str":
                if constant == "" and op is ast.Add:
                    return value
                if type(constant) is int and constant == 1 and op is ast.Mult:
                    return value
        return node

    def visit_UnaryOp(self, node):
        self.generic_visit(node)
        if isinstance(node.operand, ast.Constant):
            value = node.operand.value
            if type(value) in _CONSTANT_TYPES and not (isinstance(node.op, ast.Invert) and type(value) is not int):
                try:
                    result = _UNARY[type(node.op)](value)
                except Exception:  # noqa: BLE001
                    return node
                if _constant_ok(result):
                    return ast.Constant(result)
        if (self.types is not None and isinstance(node.op, ast.UAdd)
                and _type(node.operand, self.types, self.facts) in _NUMERIC):
            return node.operand
        return node

    def visit_BoolOp(self, node):
        self.generic_visit(node)
        values = list(node.values)
        stop_on = isinstance(node.op, ast.Or)            # ``or`` stops at a truthy value
        while len(values) > 1 and isinstance(values[0], ast.Constant) and \
                type(values[0].value) in _CONSTANT_TYPES:
            if bool(values[0].value) == stop_on:
                return values[0]
            values.pop(0)
        if len(values) == 1:
            return values[0]
        node.values = values
        return node

    def visit_Compare(self, node):
        self.generic_visit(node)
        operands = [node.left, *node.comparators]
        if not all(isinstance(item, ast.Constant) and type(item.value) in _CONSTANT_TYPES for item in operands):
            return node
        if not all(type(op) in _CMPOPS for op in node.ops):
            return node
        try:
            result = all(_CMPOPS[type(op)](a.value, b.value)
                         for op, a, b in zip(node.ops, operands, operands[1:]))
        except Exception:  # noqa: BLE001
            return node
        return ast.Constant(result)

    def visit_IfExp(self, node):
        self.generic_visit(node)
        if isinstance(node.test, ast.Constant) and type(node.test.value) in _CONSTANT_TYPES:
            return node.body if node.test.value else node.orelse
        return node

    def visit_Call(self, node):
        self.generic_visit(node)
        if not (self.calls and isinstance(node.func, ast.Name) and node.func.id in self.facts.safe_builtins
                and node.func.id in _FOLDABLE_CALLS and not node.keywords):
            return node
        if self.types is not None and len(node.args) == 1 and not isinstance(node.args[0], ast.Starred):
            wanted = {"int": "int", "float": "float", "str": "str"}.get(node.func.id)
            if wanted and _type(node.args[0], self.types, self.facts) == wanted:
                return node.args[0]
        if not all(isinstance(arg, ast.Constant) and type(arg.value) in _CONSTANT_TYPES for arg in node.args):
            return node
        if node.func.id == "str" and any(type(arg.value) is int and arg.value.bit_length() > 1000
                                         for arg in node.args):
            return node
        try:
            result = _FOLDABLE_CALLS[node.func.id](*(arg.value for arg in node.args))
        except Exception:  # noqa: BLE001
            return node
        return ast.Constant(result) if _constant_ok(result) else node


# ------------------------------------------------------------------------------ annotations

def _inert_annotation(node, facts):
    """True when evaluating the annotation can neither raise nor act."""
    if node is None:
        return True
    if isinstance(node, ast.Constant):
        return True
    return _inert_type(node, facts)


def _inert_type(node, facts):
    if isinstance(node, ast.Constant):
        return node.value is None or node.value is Ellipsis
    if isinstance(node, ast.Name):
        return node.id in _INERT_TYPES and node.id in facts.safe_builtins
    if isinstance(node, ast.Subscript):
        items = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
        return (isinstance(node.value, ast.Name) and node.value.id in _GENERIC
                and node.value.id in facts.safe_builtins and all(_inert_type(item, facts) for item in items))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        sides = (node.left, node.right)
        return (all(_inert_type(side, facts) for side in sides)
                and not all(isinstance(side, ast.Constant) for side in sides))
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(_inert_type(item, facts) for item in node.elts)
    return False


def _strip_annotations(tree, facts):
    """Drop inert annotations of functions only called directly, and of assignments outside
    class bodies (where dataclasses and similar read them)."""

    def visit(node, in_class):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _FUNCTIONS) and child.name not in facts.exposed:
                spec = child.args
                for arg in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs, spec.vararg, spec.kwarg):
                    if arg is not None and _inert_annotation(arg.annotation, facts):
                        arg.annotation = None
                if _inert_annotation(child.returns, facts):
                    child.returns = None
            visit(child, isinstance(child, ast.ClassDef))
        if in_class:
            return
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list):
                continue
            for index, statement in enumerate(body):
                if (isinstance(statement, ast.AnnAssign) and statement.value is not None
                        and _inert_annotation(statement.annotation, facts)):
                    body[index] = ast.Assign(targets=[statement.target], value=statement.value)

    visit(tree, False)


# ------------------------------------------------------------------------------ removal

class _Cleaner:
    """Remove statements that cannot affect a result: one analysis pass, then one rewrite pass."""

    def __init__(self, tree, facts, types):
        self.facts, self.types = facts, types
        self.pure_rhs = {}
        self.dead = None
        self._block(tree.body, "module", set())          # analysis: records pure_rhs
        self.dead = self._dead_names(tree)

    def run(self, tree):
        tree.body = self._block(tree.body, "module", set()) or [ast.Pass()]
        return tree

    # names never read: every load is in the pure right side of an assignment to the name itself
    def _dead_names(self, tree):
        read = set(self.facts.declared) | set(self.facts.deleted) | set(_ROOTS)

        def count(node, skip):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id != skip:
                read.add(node.id)
            if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                read.add(node.target.id)
            if (isinstance(node, ast.Assign) and self.pure_rhs.get(id(node)) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)):
                count(node.targets[0], skip)
                count(node.value, node.targets[0].id)
                return
            for child in ast.iter_child_nodes(node):
                count(child, skip)

        count(tree, None)
        return {name for name in self.facts.bound
                if name not in read and not (name.startswith("__") and name.endswith("__"))}

    def _pure(self, node, bound):
        """True when evaluating ``node`` can neither raise nor act."""
        facts = self.facts
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.Name):
            return isinstance(node.ctx, ast.Load) and (node.id in bound or node.id in facts.safe_builtins)
        if isinstance(node, (ast.Tuple, ast.List)):
            return all(not isinstance(item, ast.Starred) and self._pure(item, bound) for item in node.elts)
        if isinstance(node, ast.Set):
            return all(isinstance(item, ast.Constant) for item in node.elts)
        if isinstance(node, ast.Dict):
            return (all(isinstance(key, ast.Constant) for key in node.keys)
                    and all(self._pure(value, bound) for value in node.values))
        if isinstance(node, ast.Lambda):
            defaults = [*node.args.defaults, *(item for item in node.args.kw_defaults if item is not None)]
            return all(self._pure(item, bound) for item in defaults)
        if isinstance(node, ast.BinOp):
            # exact ints add, subtract, multiply and combine bits without raising; strs concatenate
            kinds = (_type(node.left, self.types, facts), _type(node.right, self.types, facts))
            return ((kinds == ("int", "int") and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.BitAnd,
                                                                       ast.BitOr, ast.BitXor)))
                    or (kinds == ("str", "str") and isinstance(node.op, ast.Add))) and (
                self._pure(node.left, bound) and self._pure(node.right, bound))
        if isinstance(node, ast.Call):
            return (isinstance(node.func, ast.Name) and node.func.id in _PURE_CALLS
                    and node.func.id in facts.safe_builtins and not node.args and not node.keywords)
        return False

    def _droppable(self, statements):
        """Statements that bind only unread names and do not change what the enclosing function is."""
        for statement in statements:
            for node in ast.walk(statement):
                if isinstance(node, (ast.Yield, ast.YieldFrom, ast.Await, ast.Global, ast.Nonlocal)):
                    return False
                names = list(_bindings(node))
                if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                    names.append(node.id)
                if any(name not in self.dead for name in names):
                    return False
        return True

    def _block(self, body, scope, bound):
        rewriting = self.dead is not None
        out, bound = [], set(bound)
        for index, statement in enumerate(body):
            out.extend(self._statement(statement, scope, bound))
            bound |= _definite(statement) - self.facts.unsafe
            rest = body[index + 1:]
            if rewriting and isinstance(statement, _STOPS) and rest and self._droppable(rest):
                break
        if not rewriting:
            return body
        kept = [statement for statement in out if not isinstance(statement, ast.Pass)]
        return kept or [ast.Pass()]

    def _statement(self, node, scope, bound):
        rewriting = self.dead is not None
        if scope == "class":
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                return []
            if isinstance(node, _FUNCTIONS):
                node.body = self._function_body(node)
            elif isinstance(node, ast.ClassDef):
                node.body = self._block(node.body, "class", set())
            return [node]
        if isinstance(node, ast.Assign):
            single = len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
            if not rewriting:
                if single:
                    self.pure_rhs[id(node)] = self._pure(node.value, bound)
                return [node]
            targets = [target for target in node.targets
                       if not (isinstance(target, ast.Name) and target.id in self.dead)]
            if targets:
                node.targets = targets
                return [node]
            return [] if self._pure(node.value, bound) else [ast.Expr(node.value)]
        if not rewriting:
            self._recurse(node, scope, bound)
            return [node]
        if isinstance(node, ast.Expr):
            return [] if self._pure(node.value, bound) else [node]
        if isinstance(node, ast.AnnAssign):
            if (node.value is None and isinstance(node.target, ast.Name)
                    and _inert_annotation(node.annotation, self.facts)
                    and (node.target.id in self.dead or scope == "module")):
                return []
            return [node]
        if isinstance(node, ast.Import):
            node.names = [alias for alias in node.names
                          if not (_alias_binding(alias) in self.dead and alias.name in _SAFE_MODULES)]
            return [node] if node.names else []
        if isinstance(node, ast.ImportFrom):
            if not node.level and node.module in _SAFE_MODULES:
                skip = _SUBMODULES.get(node.module, frozenset())
                node.names = [alias for alias in node.names
                              if not (alias.name != "*" and alias.name not in skip
                                      and _alias_binding(alias) in self.dead)]
            return [node] if node.names else []
        if isinstance(node, _FUNCTIONS):
            if node.name in self.dead and node.name not in _ROOTS and self._plain_function(node, bound):
                return []
            node.body = self._function_body(node)
            return [node]
        if isinstance(node, ast.ClassDef):
            if node.name in self.dead and self._plain_class(node):
                return []
            node.body = self._block(node.body, "class", set())
            return [node]
        if isinstance(node, ast.If) and isinstance(node.test, ast.Constant):
            chosen, dropped = (node.body, node.orelse) if node.test.value else (node.orelse, node.body)
            if self._droppable(dropped):
                return self._block(chosen, scope, bound) if chosen else []
        if isinstance(node, ast.While) and isinstance(node.test, ast.Constant) and not node.test.value:
            if self._droppable(node.body):
                return self._block(node.orelse, scope, bound) if node.orelse else []
        self._recurse(node, scope, bound)
        return [node]

    def _recurse(self, node, scope, bound):
        if isinstance(node, _FUNCTIONS):
            node.body = self._function_body(node)
            return
        if isinstance(node, ast.ClassDef):
            node.body = self._block(node.body, "class", set())
            return
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if isinstance(body, list) and body and isinstance(body[0], ast.stmt):
                new = self._block(body, scope, bound)
                if field != "body" and self.dead is not None and len(new) == 1 and isinstance(new[0], ast.Pass):
                    new = []                     # ``else: pass`` is no ``else``
                setattr(node, field, new)
        for handler in getattr(node, "handlers", []):
            handler.body = self._block(handler.body, scope, bound)
        for case in getattr(node, "cases", []):
            case.body = self._block(case.body, scope, bound)

    def _function_body(self, node):
        spec = node.args
        params = {arg.arg for arg in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs, spec.vararg, spec.kwarg)
                  if arg is not None}
        return self._block(node.body, "function", params - self.facts.unsafe)

    def _plain_function(self, node, bound):
        spec = node.args
        defaults = [*spec.defaults, *(item for item in spec.kw_defaults if item is not None)]
        annotations = [arg.annotation for arg in (*spec.posonlyargs, *spec.args, *spec.kwonlyargs,
                                                  spec.vararg, spec.kwarg) if arg is not None]
        return (not node.decorator_list and not getattr(node, "type_params", None)
                and all(self._pure(item, bound) for item in defaults)
                and all(item is None for item in (*annotations, node.returns)))

    def _plain_class(self, node):
        if node.decorator_list or node.bases or node.keywords or getattr(node, "type_params", None):
            return False
        for statement in node.body:
            if isinstance(statement, ast.Pass) or (
                    isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)):
                continue
            if isinstance(statement, _FUNCTIONS) and self._plain_function(statement, set()):
                continue
            if (isinstance(statement, ast.Assign) and all(isinstance(t, ast.Name) for t in statement.targets)
                    and self._pure(statement.value, set())):
                continue
            return False
        return True


# ------------------------------------------------------------------------------ reordering

def _constant_value(node):
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(not isinstance(item, ast.Starred) and _constant_value(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(key is not None and _constant_value(key) for key in node.keys) and all(
            _constant_value(value) for value in node.values)
    return False


def _first_uses(statements):
    order = {}
    for statement in statements:
        for node in _depth_first(statement):
            if isinstance(node, ast.Name):
                order.setdefault(node.id, len(order))
    return order


def _depth_first(node):
    yield node
    for child in ast.iter_child_nodes(node):
        yield from _depth_first(child)


def _reorder(tree):
    """Sort each run of consecutive ``name = constant`` statements (distinct names) by a key
    that does not depend on the names: the constant, then where the name is first used."""

    def is_constant_assignment(statement):
        return (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)
                and not statement.targets[0].id.startswith("__") and statement.targets[0].id not in _ROOTS
                and _constant_value(statement.value))

    def sort_body(body):
        index = 0
        while index < len(body):
            end = index
            names = set()
            while end < len(body) and is_constant_assignment(body[end]) and body[end].targets[0].id not in names:
                names.add(body[end].targets[0].id)
                end += 1
            if end - index > 1:
                uses = _first_uses(body[end:])
                run = body[index:end]
                run.sort(key=lambda item: (_dump(item.value), uses.get(item.targets[0].id, len(uses))))
                body[index:end] = run
            index = max(end, index + 1)

    def visit(node, in_class):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if isinstance(body, list) and body and isinstance(body[0], ast.stmt) and not in_class:
                sort_body(body)
        for child in ast.iter_child_nodes(node):
            visit(child, isinstance(child, ast.ClassDef))

    visit(tree, False)


# ------------------------------------------------------------------------------ pipeline

def _reduce(tree, *, full):
    """Apply the normalisations to a fixed point. ``full`` False keeps only those that hold
    even for a program that inspects its own names: folding, bare constants and ``pass``."""
    previous = None
    for _ in range(_MAX_ROUNDS):
        facts = _Facts(tree)
        if full:
            types = _infer_types(tree, facts)
            tree = _Fold(facts, types, calls=True).visit(tree)
            facts = _Facts(tree)
            _rewrite_augmented(tree, _infer_types(tree, facts))
            _strip_annotations(tree, facts)
            facts = _Facts(tree)
            tree = _Cleaner(tree, facts, _infer_types(tree, facts)).run(tree)
            _reorder(tree)
        else:
            tree = _Fold(facts, None, calls=False).visit(tree)
            _strip_inert(tree)
        current = _dump(tree)
        if current == previous:
            break
        previous = current
    return tree


def _rewrite_augmented(tree, types):
    """``x op= e`` becomes ``x = x op e`` when ``x`` only holds ints, floats or strs (no in-place form)."""
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list):
                continue
            for index, statement in enumerate(body):
                if (isinstance(statement, ast.AugAssign) and isinstance(statement.target, ast.Name)
                        and types.get(statement.target.id) in ("int", "float", "str")):
                    name = statement.target.id
                    body[index] = ast.Assign(
                        targets=[ast.Name(name, ast.Store())],
                        value=ast.BinOp(ast.Name(name, ast.Load()), statement.op, statement.value))


def _strip_inert(tree):
    """Reflective mode: drop ``pass`` and bare constants that are not docstrings."""
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            body = getattr(node, field, None)
            if not isinstance(body, list) or not body or not isinstance(body[0], ast.stmt):
                continue
            docstring = field == "body" and isinstance(node, (ast.Module, *_FUNCTIONS, ast.ClassDef))
            kept = [statement for index, statement in enumerate(body)
                    if (docstring and index == 0) or not (
                        isinstance(statement, ast.Pass)
                        or (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant)))]
            setattr(node, field, kept or [ast.Pass()])


def _reflective(tree):
    """True when the reduced program can see its own names, code or namespace."""
    getter_ok, handler_names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if (node.func.id in _ATTRIBUTE_GETTERS and len(node.args) >= 2 and not node.keywords
                    and not any(isinstance(arg, ast.Starred) for arg in node.args)
                    and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)
                    and not node.args[1].value.startswith("_")):
                getter_ok.add(id(node.func))
        if isinstance(node, ast.ExceptHandler) and node.name:
            handler_names.add(node.name)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            dunder = node.id.startswith("__") and node.id.endswith("__")
            if dunder and not (isinstance(node.ctx, ast.Load) and node.id in ("__name__", "__debug__")):
                return True
            if node.id in _REFLECTIVE_NAMES:
                return True
            if node.id in _ATTRIBUTE_GETTERS and id(node) not in getter_ok:
                return True
            if isinstance(node.ctx, ast.Load) and node.id in handler_names:
                return True
        elif isinstance(node, ast.Attribute):
            if (node.attr.startswith("__") or node.attr in _REFLECTIVE_ATTRIBUTES
                    or _INTROSPECTION.match(node.attr)):
                return True
        elif isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] in _REFLECTIVE_MODULES for alias in node.names):
                return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in _REFLECTIVE_MODULES or node.level:
                return True
            if any(alias.name == "*" for alias in node.names):
                return True
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value
              and node.value != "__main__"):
            return True
        elif isinstance(node, ast.MatchClass) and any(attr.startswith("_") for attr in node.kwd_attrs):
            return True
    return False


# ------------------------------------------------------------------------------ renaming

class _Renamer(ast.NodeTransformer):
    """Rename bound names in order of first appearance, keeping every name whose spelling can
    change a result. New names are not identifiers, so they cannot meet a kept name."""

    def __init__(self, tree):
        facts = _Facts(tree)
        keep = set(_BUILTINS) | set(_ROOTS) | facts.keywords | facts.class_bound | facts.exposed
        # ``f(**mapping)`` matches parameters by the spelling of the mapping's keys, which can
        # come from the data: no parameter name can be renamed then.
        spread = any(isinstance(node, ast.keyword) and node.arg is None for node in ast.walk(tree))
        for node in ast.walk(tree):
            if spread and isinstance(node, ast.arg):
                keep.add(node.arg)
            if isinstance(node, ast.ClassDef):
                keep.add(node.name)
            if isinstance(node, ast.Import):
                keep.update(alias.name.split(".")[0] for alias in node.names if alias.asname is None
                            and "." in alias.name)
            if type(node).__name__ in ("TypeVar", "ParamSpec", "TypeVarTuple"):
                keep.add(node.name)
        self.renamable = facts.bound - keep
        self.names = {}

    def _name(self, name):
        if name is None or name not in self.renamable:
            return name
        return self.names.setdefault(name, f"<{len(self.names)}>")

    def visit_Name(self, node):
        node.id = self._name(node.id)
        return node

    def visit_arg(self, node):
        node.arg = self._name(node.arg)
        return self.generic_visit(node)

    def _named(self, node):
        node.name = self._name(node.name)
        return self.generic_visit(node)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = visit_ExceptHandler = _named
    visit_MatchAs = visit_MatchStar = _named

    def visit_MatchMapping(self, node):
        node.rest = self._name(node.rest)
        return self.generic_visit(node)

    def visit_alias(self, node):
        if node.name != "*" and (node.asname is not None or "." not in node.name):
            node.asname = self._name(node.asname or node.name)
        return node

    def visit_Global(self, node):
        node.names = [self._name(name) for name in node.names]
        return node

    visit_Nonlocal = visit_Global

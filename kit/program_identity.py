"""The form of a calculation: its program text without comments, layout, docstrings,
annotations on arguments or the names its writer chose.

``form`` parses the text with ``ast`` (nothing is run) and returns the sha256 of the
canonical tree: docstrings dropped and every name the program binds renamed in order of
first appearance (built-ins and other names it only reads keep their spelling, so ``len``
and ``sum`` stay apart). Two programs with the same form are the same calculation written
with other names. When ``label`` is given, every text constant equal to it (the key a
result is written under) is replaced by one placeholder first, because that key cannot
change the value.

What it is used for, and what it is not:

* a note on a claim whose second calculation has the same form as the first
  (``same_form_as_first``), or whose first calculation has the same form as one already
  disputed on the same data (``same_form_as_disputed``). Two honest people often write the
  same plain program, so this is never a refusal; it tells the person who signs to look;
* ``kit/source_approvals.py``: a source whose text has the form of a recorded calculation
  is that calculation, not an outside source.

It does not prove that two programs are different calculations, nor that a second program
was written without seeing the first: one swapped operand or one added line changes the
form. Claims made before this module was reduced store a coarser ``program_sha256``
that renamed built-ins too; it is used only when their script is gone.
"""
import ast
from hashlib import sha256

_LABEL = "jarvis-result-label"


def _bound(tree):
    """Every name the program binds; names it only reads (built-ins) keep their spelling."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
    return names


class _Canonical(ast.NodeTransformer):
    """Docstrings dropped and every name the program binds renamed in order of first appearance."""

    def __init__(self, bound):
        self.names, self.bound = {}, bound

    def _name(self, name):
        if name is None or name not in self.bound:
            return name
        return self.names.setdefault(name, f"_v{len(self.names)}")

    def generic_visit(self, node):
        body = getattr(node, "body", None)
        if (isinstance(body, list) and body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str)):
            node.body = body[1:] or [ast.Pass()]
        return super().generic_visit(node)

    def visit_Name(self, node):
        node.id = self._name(node.id)
        return node

    def visit_arg(self, node):
        node.arg = self._name(node.arg)
        node.annotation = None
        return self.generic_visit(node)

    def _named(self, node):
        node.name = self._name(node.name)
        return self.generic_visit(node)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _named

    def visit_alias(self, node):
        if node.asname is not None:
            node.asname = self._name(node.asname)
        elif "." not in node.name:
            self._name(node.name)
        return node

    def visit_Global(self, node):
        node.names = [self._name(name) for name in node.names]
        return node

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node):
        node.name = self._name(node.name)
        return self.generic_visit(node)


class _Label(ast.NodeTransformer):
    def __init__(self, label):
        self.label = label

    def visit_Constant(self, node):
        if type(node.value) is str and node.value == self.label:
            return ast.copy_location(ast.Constant(_LABEL), node)
        return node


def form(code, label=None):
    """sha256 of the canonical form of ``code`` (str or bytes), or None if it is not valid
    Python or is nested too deeply to read."""
    if isinstance(code, str):
        code = code.encode("utf-8")
    try:
        tree = ast.parse(code)
        if isinstance(label, str):
            tree = _Label(label).visit(tree)
        tree = _Canonical(_bound(tree)).visit(tree)
        return sha256(ast.dump(tree, annotate_fields=False, include_attributes=False).encode()).hexdigest()
    except (SyntaxError, ValueError, RecursionError, MemoryError, OverflowError):
        return None

"""Whether a product function a walk calls writes anything, read from its code.

``effect(function)`` follows the function and what it calls through the
product's own modules. It answers ``writes``: True (a write was found), False
(everything was read and nothing writes: it only looks) or None (something
couldn't be read, so nothing is claimed). ``models`` are the mapped classes
written; ``whole`` says that every write named its class. No code is run.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import textwrap
from dataclasses import dataclass
from typing import Any

DEPTH = 12
OURS = ("dotmac_", "app.")
#: A session's methods that change what is stored.
SESSION_WRITES = frozenset(
    {"add", "add_all", "delete", "merge", "flush", "bulk_save_objects"}
)
#: Names a session goes by.
_SESSIONS = frozenset({"db", "session", "_db", "_session"})
#: The command road writes (the record, the audit line) by definition.
_RUNS = frozenset({"run_command", "_run_command"})
_STATEMENTS = frozenset({"insert", "update", "delete"})
#: Arguments that hand on the database or the person's work.
_CARRIES = frozenset({"db", "session", "ctx", "context", "_db", "_session"})


@dataclass(frozen=True)
class Effect:
    writes: bool | None
    models: frozenset[type] = frozenset()
    whole: bool = True


UNREAD = Effect(None, whole=False)
_seen: dict[Any, Effect] = {}
#: The functions being read, and for each the outermost of them it called back
#: into: an "only looks" that leans on an open one is not kept (a circle).
_open: list[Any] = []
_leans: list[int] = []
#: A session's methods that hand out stored rows.
_ROWS = frozenset({"get", "scalar", "scalars", "execute", "query"})


def is_session(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in _SESSIONS
    return isinstance(node, ast.Attribute) and node.attr in _SESSIONS


def _ours(value: Any) -> bool:
    return str(getattr(value, "__module__", "")).startswith(OURS)


def _mapped(value: Any) -> bool:
    return isinstance(value, type) and hasattr(value, "__table__")


class _Function:
    def __init__(self, func: Any, depth: int) -> None:
        self.func, self.depth = func, depth
        self.writes, self.unread, self.whole = False, False, True
        self.models: set[type] = set()
        self.names: dict[str, Any] = dict(getattr(func, "__globals__", {}))
        #: A local name to the product class that made it.
        self.made: dict[str, type] = {}
        #: Local names of objects the function built itself, and of stored rows.
        self.own: set[str] = {"self"}
        self.rows: set[str] = set()
        owner = getattr(func, "__qualname__", "").split(".")
        held = self.names.get(owner[0]) if len(owner) == 2 else None
        self.owner = held if isinstance(held, type) else None

    def resolve(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Call):
            # `Service(db).save`: the method of what our class made
            made = self.resolve(node.value.func)
            if isinstance(made, type) and _ours(made):
                return inspect.getattr_static(made, node.attr, None)
            return None
        if isinstance(node, ast.Name):
            return self.names.get(node.id)
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name):
                if node.value.id == "self" and self.owner is not None:
                    return inspect.getattr_static(self.owner, node.attr, None)
                if node.value.id in self.made:
                    return inspect.getattr_static(
                        self.made[node.value.id], node.attr, None
                    )
            held = self.resolve(node.value)
            if held is None:
                return None
            try:
                return getattr(held, node.attr)
            except Exception:
                return None
        return None

    def take(self, inner: Effect) -> None:
        if inner.writes:
            self.writes = True
            self.models |= inner.models
            self.whole = self.whole and inner.whole
        elif inner.writes is None:
            self.unread = True

    def written(self, node: ast.AST | None) -> None:
        self.writes = True
        model = None
        if isinstance(node, ast.Call):
            model = self.resolve(node.func)
        elif node is not None:
            model = self.resolve(node)
        if _mapped(model):
            self.models.add(model)
        else:
            self.whole = False

    def imports(self, node: ast.AST) -> None:
        package = str(getattr(self.func, "__module__", "")).rpartition(".")[0]
        if isinstance(node, ast.ImportFrom):
            try:
                said = importlib.import_module(
                    "." * node.level + (node.module or ""), package or None
                )
            except Exception:
                return
            for alias in node.names:
                found = getattr(said, alias.name, None)
                if found is None:
                    try:
                        found = importlib.import_module(f"{said.__name__}.{alias.name}")
                    except Exception:  # noqa: S112 - not a module: unread
                        continue
                self.names[alias.asname or alias.name] = found

    def call(self, n: ast.Call) -> None:
        name = (
            n.func.attr
            if isinstance(n.func, ast.Attribute)
            else n.func.id
            if isinstance(n.func, ast.Name)
            else ""
        )
        if isinstance(n.func, ast.Attribute) and is_session(n.func.value):
            if name in SESSION_WRITES:
                if name == "flush":
                    self.writes = True
                else:
                    self.written(n.args[0] if n.args else None)
            elif name == "execute":
                said = ast.dump(n)
                if "'text'" in said and any(
                    w in said.lower() for w in ("insert ", "update ", "delete ")
                ):
                    self.written(None)
            return
        if name in _RUNS:
            self.written(None)
            return
        found = self.resolve(n.func)
        module = str(getattr(found, "__module__", ""))
        if name in _STATEMENTS and module.startswith("sqlalchemy"):
            self.written(n.args[0] if n.args else None)
            return
        if isinstance(found, staticmethod | classmethod):
            found = found.__func__
        if inspect.isfunction(found) or inspect.ismethod(found):
            if _ours(found):
                self.take(effect(found, self.depth + 1))
            return
        if isinstance(found, type) or found is not None:
            # a value is built, or a library is called: neither stores
            return
        inner = n.func.value if isinstance(n.func, ast.Attribute) else None
        while isinstance(inner, ast.Call | ast.Attribute):
            if isinstance(inner, ast.Call):
                made = self.resolve(inner.func)
                if made is not None and _ours(made):
                    # a method of what our code returned, which isn't read
                    self.unread = True
                    return
                inner = inner.func
            else:
                inner = inner.value
        given = [*n.args, *(k.value for k in n.keywords)]
        if any(
            (isinstance(a, ast.Name) and a.id in _CARRIES)
            or (isinstance(a, ast.Attribute) and a.attr in _CARRIES)
            for a in given
        ):
            self.unread = True
        elif isinstance(n.func, ast.Attribute):
            held = n.func.value
            if isinstance(held, ast.Name) and held.id in self.made:
                self.unread = True

    def holds_rows(self, node: ast.AST) -> bool:
        """Whether the expression takes rows from the session."""
        return any(
            (
                isinstance(x, ast.Call)
                and isinstance(x.func, ast.Attribute)
                and x.func.attr in _ROWS
                and is_session(x.func.value)
            )
            or (isinstance(x, ast.Name) and x.id in self.rows)
            for x in ast.walk(node)
        )

    def names_bound(self, tree: ast.AST) -> None:
        bound: list[tuple[ast.AST, ast.AST]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                bound += [(t, node.value) for t in node.targets]
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                bound.append((node.target, node.value))
            elif isinstance(node, ast.For | ast.comprehension):
                bound.append((node.target, node.iter))
            elif isinstance(node, ast.withitem) and node.optional_vars is not None:
                bound.append((node.optional_vars, node.context_expr))
        for target, value in bound:
            names = [x.id for x in ast.walk(target) if isinstance(x, ast.Name)]
            if isinstance(value, ast.Call) and isinstance(
                self.resolve(value.func), type
            ):
                self.own |= set(names)
            elif isinstance(value, ast.Dict | ast.List | ast.Set):
                self.own |= set(names)
            elif self.holds_rows(value):
                self.rows |= set(names)

    def set_on(self, target: ast.AST) -> None:
        """A field set on an object: a write where it is a stored row, unknown
        where the function didn't make the object itself."""
        base = target
        while isinstance(base, ast.Attribute | ast.Subscript):
            base = base.value
        if isinstance(base, ast.Name) and base.id in self.rows:
            self.written(None)
        elif self.holds_rows(target):
            self.written(None)
        elif not (isinstance(base, ast.Name) and base.id in self.own):
            self.unread = True

    def assigned(self, node: ast.AST) -> None:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "setattr"
            and node.args
        ):
            targets = [ast.Attribute(value=node.args[0], attr="?")]
        else:
            return
        for target in targets:
            parts = target.elts if isinstance(target, ast.Tuple) else [target]
            for one in parts:
                if isinstance(one, ast.Attribute):
                    self.set_on(one)

    def read(self, tree: ast.AST) -> None:
        for node in ast.walk(tree):
            self.imports(node)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
            ):
                made = self.resolve(node.value.func)
                if isinstance(made, type) and _ours(made) and not _mapped(made):
                    self.made[node.targets[0].id] = made
        self.names_bound(tree)
        for node in ast.walk(tree):
            self.assigned(node)
            if isinstance(node, ast.Name):
                held = self.names.get(node.id)
                # a command says what it writes
                writes = getattr(held, "writes", None)
                if isinstance(writes, tuple) and all(_mapped(m) for m in writes):
                    self.models |= set(writes)
            if isinstance(node, ast.Call):
                self.call(node)

    def answer(self) -> Effect:
        if self.writes:
            whole = self.whole or bool(self.models)
            return Effect(True, frozenset(self.models), whole and not self.unread)
        if self.unread:
            return UNREAD
        return Effect(False)


def effect(func: Any, depth: int = 0) -> Effect:
    func = inspect.unwrap(getattr(func, "__func__", func))
    if func in _seen:
        return _seen[func]
    if func in _open:
        # a call back into one being read adds nothing yet
        if _leans:
            _leans[-1] = min(_leans[-1], _open.index(func))
        return Effect(False)
    if depth > DEPTH or not inspect.isfunction(func):
        return UNREAD
    at = len(_open)
    _open.append(func)
    _leans.append(at)
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
        held = _Function(func, depth)
        held.read(tree)
        answer = held.answer()
    except (OSError, TypeError, SyntaxError, RecursionError):
        answer = UNREAD
    finally:
        _open.pop()
        leans = _leans.pop()
    if answer.writes is not False or leans >= at:
        _seen[func] = answer
    elif _leans:
        _leans[-1] = min(_leans[-1], leans)
    return answer

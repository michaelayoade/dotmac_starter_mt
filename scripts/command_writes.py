#!/usr/bin/env python3
"""What each command of the composed apps writes, read from source, against what
it declares and locks. No database, no server, nothing pressed.

    python scripts/command_writes.py [tree]

The kernel refuses, at the press (`command_guard`): a money row the running
command did not declare; a changed or deleted one it did not lock or make; and a
statement that changes money rows round the session. Here the same is looked for
from the parts of each declaration, through every function they name: imports,
registries of listeners (`BOOKED`, `ON_...`) and, for a call on an object that
is not known and is handed the session, the givers of the extension points that
have a method of that name. `told()` is another module writing its own.

It reads; it can't tell everything. Not seen: the ledger and other bound ports,
a row whose class nothing on the way names (a query built elsewhere, a value
from a generic `db.get`), a method of an object no extension point or registry
gave (named as "not followed"), and whether the path is one this command takes.
A `no_autoflush` block only delays a save. It is a preview, whose own new rows
are no write, only where the function and all it calls add, merge, delete and
flush nothing and it returns no row. A loaded row changed there and an insert
statement still count. A "found" is a reason to read the code, not a proof.

It takes no list of exceptions. Exit 1 on a finding or an app that did not load.
"""

from __future__ import annotations

import ast
import builtins
import functools
import importlib
import inspect
import json
import os
import runpy
import subprocess
import sys
import types
import typing
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
_MARK = "COMMAND_WRITES "
#: Names of the session, or of what carries it, as handed to a port.
_SESSIONS = frozenset({"db", "session", "ctx"})
#: Calls on an object that are never another module's port.
_PLAIN = frozenset(
    {"add", "add_all", "execute", "flush", "get", "scalar", "scalars", "refresh"}
)


def _table(found: Any) -> tuple[str, str] | None:
    if isinstance(found, type):
        table = getattr(found, "__table__", None)
        if table is not None and hasattr(table, "name"):
            return (table.schema or "", table.name)
    return None


@functools.cache
def _tree(path: str) -> dict[int, list[Any]]:
    out: dict[int, list[Any]] = {}
    for node in ast.walk(ast.parse(Path(path).read_text())):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            first = min(
                [node.lineno] + [d.lineno for d in getattr(node, "decorator_list", ())]
            )
            out.setdefault(first, []).append(node)
    return out


@functools.cache
def _imports(body: Any) -> dict[str, tuple[Any, ast.alias]]:
    return {
        alias.asname or alias.name: (one, alias)
        for one in ast.walk(body)
        if isinstance(one, ast.ImportFrom | ast.Import)
        for alias in one.names
    }


def _parameters(node: Any) -> list[str]:
    a = node.args
    return [p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)]


def _source(func: types.FunctionType) -> Any:
    code = func.__code__
    names = list(code.co_varnames[: code.co_argcount + code.co_kwonlyargcount])
    try:
        found = _tree(code.co_filename).get(code.co_firstlineno, [])
    except (OSError, SyntaxError):
        return None
    return next((n for n in found if _parameters(n) == names), None)


#: A call that keeps what was built: the block or function is then no preview.
_SAVES = frozenset({"add", "add_all", "merge", "delete", "flush"})


def _saves(node: Any) -> bool:
    return any(
        isinstance(n, ast.Call) and getattr(n.func, "attr", "") in _SAVES
        for n in ast.walk(node)
    )


def _ours(found: Any) -> bool:
    name = str(getattr(found, "__module__", ""))
    return name.startswith("dotmac_") and not name.startswith("dotmac_kernel")


def _plain_function(found: Any) -> Any:
    while isinstance(found, functools.partial):
        found = found.func
    found = getattr(found, "__func__", found)
    try:
        found = inspect.unwrap(found)
    except Exception:
        return None
    return found if isinstance(found, types.FunctionType) else None


class _Found:
    """What one function does itself, and what it names."""

    def __init__(self) -> None:
        #: (verb, model, where, told)
        self.writes: set[tuple[str, type, str, bool]] = set()
        #: Rows locked late (`hold_under_root`).
        self.held: set[type] = set()
        #: Functions named: (key, function, told, given).
        self.next: dict[tuple[Any, ...], tuple[Any, bool, tuple]] = {}
        #: Calls on a handed-over object: (method, told, who may answer).
        self.ports: set[tuple[str, bool, tuple[Any, ...]]] = set()


class Walk:
    """Every function the parts of the commands name. Each is read once."""

    def __init__(self, money: set, pool: dict[str, list[Any]]) -> None:
        self.money = money
        #: Whether a function, or one it calls, keeps rows.
        self.kept: dict[Any, bool] = {}
        #: The parameters of the function being read that hold a new row.
        self.fresh: frozenset[str] = frozenset()
        #: Call targets followed with what they are handed, not again as a name.
        self.called: set[int] = set()
        #: The givers, by extension point.
        self.pool = pool
        #: Port calls whose point nothing on the way names.
        self.unnamed: set[str] = set()
        self.read: dict[tuple[Any, ...], _Found] = {}
        self.out = _Found()

    # ── what a name stands for ──

    def known(self, func: Any, body: Any, node: ast.expr) -> Any:
        if isinstance(node, ast.Name):
            code = func.__code__
            if node.id in code.co_freevars:
                try:
                    cell = (func.__closure__ or ())[code.co_freevars.index(node.id)]
                    return cell.cell_contents
                except (ValueError, IndexError):
                    return None
            if found := _imports(body).get(node.id):
                return self.imported(*found)
            if node.id in code.co_varnames or node.id in code.co_cellvars:
                return None
            return func.__globals__.get(node.id, getattr(builtins, node.id, None))
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                owner = func.__globals__.get(func.__qualname__.split(".")[0])
            else:
                owner = self.known(func, body, node.value)
            if owner is None:
                return None
            try:
                return inspect.getattr_static(owner, node.attr) and getattr(
                    owner, node.attr
                )
            except Exception:
                return None
        return None

    def imported(self, node: Any, alias: ast.alias) -> Any:
        try:
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                module = importlib.import_module(node.module)
                found = getattr(module, alias.name, None)
                return found or importlib.import_module(f"{node.module}.{alias.name}")
            return importlib.import_module(alias.name)
        except Exception:
            return None

    # ── the walk ──

    def keeps(self, func: Any, body: Any) -> bool:
        """``body`` or a function it calls adds, merges, deletes or flushes."""
        if func not in self.kept:
            self.kept[func] = False  # a circle adds nothing of its own
            self.kept[func] = _saves(body) or any(
                (plain := _plain_function(self.known(func, body, n.func)))
                and _ours(plain)
                and (inner := _source(plain)) is not None
                and self.keeps(plain, inner)
                for n in ast.walk(body)
                if isinstance(n, ast.Call)
            )
        return self.kept[func]

    def gives_a_row(self, func: Any, body: Any, env: dict) -> bool:
        return any(
            n.value is not None and self.rows(func, body, n.value, env)
            for n in ast.walk(body)
            if isinstance(n, ast.Return | ast.Yield)
        )

    def follow(
        self,
        found: Any,
        told: bool,
        given: tuple = (),
        fresh: frozenset[str] = frozenset(),
    ) -> None:
        if isinstance(found, list | tuple | set | frozenset | dict):
            members = found.values() if isinstance(found, dict) else found
            for one in list(members):
                if callable(one) or isinstance(one, list | tuple):
                    self.follow(one, told, given)
            return
        func = _plain_function(found)
        if func is None:
            return
        if not _ours(func):
            # the kernel's wrapper round a module's part: what it was handed
            if str(func.__module__).startswith("dotmac_kernel"):
                for cell in func.__closure__ or ():
                    try:
                        held = cell.cell_contents
                    except ValueError:
                        continue
                    if held is not found and (
                        _plain_function(held) or isinstance(held, list | tuple)
                    ):
                        self.follow(held, told)
            return
        # a builder of declarations: what its parts write is their commands'
        if "Command" in str(func.__annotations__.get("return", "")):
            return
        given = tuple(sorted(given, key=lambda g: g[0]))
        key = (
            func,
            told,
            tuple((n, tuple(sorted(map(id, m)))) for n, m in given),
            fresh,
        )
        self.out.next[key] = (func, told, given, fresh)

    def of(self, key: tuple[Any, ...], edge: tuple[Any, bool, tuple]) -> _Found:
        if key not in self.read:
            self.out = self.read[key] = _Found()
            func, told, given, self.fresh = edge
            body = _source(func)
            # a builder of declarations: what its parts write is their commands'
            if body is not None and not any(
                isinstance(n, ast.Call) and getattr(n.func, "id", "") == "Command"
                for n in ast.walk(body)
            ):
                env = self.typed(func, body, dict(given))
                self.visit(func, body, body, told, env)
        return self.read[key]

    def reach(self, parts: list[Any]) -> list[_Found]:
        """All that is named from ``parts``."""
        self.out = start = _Found()
        for part in parts:
            self.follow(part, False)
        seen: dict[tuple[Any, ...], _Found] = {}
        waiting = list(start.next.items())
        ports: set[tuple[str, bool]] = set()
        while True:
            while waiting:
                key, edge = waiting.pop()
                if key not in seen:
                    found = seen[key] = self.of(key, edge)
                    waiting += found.next.items()
                    ports |= found.ports
            self.out = more = _Found()
            for name, told, askers in ports:
                for giver in askers:
                    self.follow(getattr(giver, name, None), told)
            waiting = [(k, e) for k, e in more.next.items() if k not in seen]
            if not waiting:
                return list(seen.values())

    def said(self, func: Any, annotation: Any) -> set[type]:
        if isinstance(annotation, str):
            try:
                annotation = eval(annotation, func.__globals__)  # noqa: S307
            except Exception:
                return set()
        if _table(annotation):
            return {annotation}
        out: set[type] = set()
        for one in typing.get_args(annotation):
            out |= self.said(func, one)
        return out

    def rows(self, func: Any, body: Any, expr: Any, env: dict) -> set[type]:
        """The classes of the rows ``expr`` gives, as far as it names them."""
        if isinstance(expr, ast.Name):
            return env.get(expr.id, set())
        if isinstance(expr, ast.Subscript | ast.Starred | ast.Await):
            return self.rows(func, body, expr.value, env)
        if isinstance(expr, ast.IfExp):
            return self.rows(func, body, expr.body, env) | self.rows(
                func, body, expr.orelse, env
            )
        if isinstance(expr, ast.BoolOp | ast.Tuple | ast.List):
            values = expr.values if isinstance(expr, ast.BoolOp) else expr.elts
            return set().union(*[self.rows(func, body, v, env) for v in values])
        if isinstance(expr, ast.ListComp | ast.GeneratorExp):
            inner = self.inside(func, body, expr, env)
            return self.rows(func, body, expr.elt, inner)
        if not isinstance(expr, ast.Call):
            return set()
        called = expr.func
        name = getattr(called, "attr", getattr(called, "id", ""))
        target = self.known(func, body, called)
        if _table(target):
            return {target}
        if name == "select":
            found = {self.known(func, body, a) for a in expr.args}
            return {f for f in found if _table(f)}
        if name in ("get", "one", "all") and expr.args:
            first = self.known(func, body, expr.args[0])
            if _table(first):
                return {first}
        if plain := _plain_function(target):
            if said := self.said(plain, plain.__annotations__.get("return")):
                return said
        out: set[type] = set()
        if isinstance(called, ast.Attribute):
            out |= self.rows(func, body, called.value, env)
        if name in (
            "scalar",
            "scalars",
            "execute",
            "list",
            "sorted",
            "next",
            "iter",
            "reversed",
            "tuple",
        ):
            for a in expr.args[:1]:
                out |= self.rows(func, body, a, env)
        return out

    def inside(self, func: Any, body: Any, node: Any, env: dict) -> dict:
        inner = dict(env)
        for loop in node.generators:
            models = self.rows(func, body, loop.iter, inner)
            for name in ast.walk(loop.target):
                if isinstance(name, ast.Name):
                    inner.pop(name.id, None)
            self.bind(loop.target, models, inner)
        return inner

    def askers(
        self, func: Any, body: Any, expr: Any, seen: set, depth: int = 0
    ) -> list[Any]:
        """Who the object ``expr`` may be: the givers of the point named where it
        is got from, or the members of the registry it is taken out of."""
        out: list[Any] = []
        for node in ast.walk(expr):
            if not isinstance(node, ast.Name | ast.Attribute | ast.Constant):
                continue
            if isinstance(node, ast.Constant):
                if isinstance(node.value, str):
                    out += self.pool.get(node.value, [])
                continue
            found = self.known(func, body, node)
            if type(found).__name__ == "ExtensionPoint":
                out += self.pool.get(found.name, [])
            elif isinstance(found, str):
                out += self.pool.get(found, [])
            elif isinstance(found, list | tuple | dict | set):
                members = found.values() if isinstance(found, dict) else found
                for one in list(members):
                    for part in one if isinstance(one, tuple) else (one,):
                        if isinstance(part, types.ModuleType) or _ours(type(part)):
                            out.append(part)
            elif depth < 3 and (plain := _plain_function(found)) and _ours(plain):
                if (inner := _source(plain)) is not None and plain not in seen:
                    seen.add(plain)
                    for one in getattr(inner, "body", []):
                        out += self.askers(plain, inner, one, seen, depth + 1)
            if isinstance(node, ast.Name) and node.id not in seen:
                seen.add(node.id)
                for one in ast.walk(body):
                    value = None
                    if isinstance(one, ast.Assign | ast.AnnAssign | ast.NamedExpr):
                        targets = getattr(one, "targets", None) or [one.target]
                        value = one.value
                    elif isinstance(one, ast.For | ast.comprehension):
                        targets, value = [one.target], one.iter
                    if value is not None and any(
                        getattr(n, "id", "") == node.id
                        for t in targets
                        for n in ast.walk(t)
                    ):
                        out += self.askers(func, body, value, seen, depth)
        return out

    def bind(self, target: Any, models: set[type], env: dict) -> None:
        if isinstance(target, ast.Name) and models:
            env[target.id] = env.get(target.id, set()) | models
        elif isinstance(target, ast.Tuple | ast.List):
            for one in target.elts:
                self.bind(one, models, env)

    def typed(self, func: Any, body: Any, env: dict) -> dict:
        for name in _parameters(body):
            said = self.said(func, func.__annotations__.get(name))
            if said:
                env[name] = env.get(name, set()) | said
        for _ in range(3):  # a name may be built from a later one in a loop
            for node in ast.walk(body):
                if isinstance(node, ast.Assign | ast.AnnAssign) and node.value:
                    models = self.rows(func, body, node.value, env)
                    for t in getattr(node, "targets", [getattr(node, "target", None)]):
                        self.bind(t, models, env)
                elif isinstance(node, ast.For):
                    models = self.rows(func, body, node.iter, env)
                    self.bind(node.target, models, env)
                elif isinstance(node, ast.NamedExpr):
                    models = self.rows(func, body, node.value, env)
                    self.bind(node.target, models, env)
        return env

    def made(self, func: Any, body: Any, name: str) -> bool:
        """``name`` is only ever a row this function itself makes."""
        values = [
            n.value
            for n in ast.walk(body)
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
        ]
        return bool(values) and all(
            isinstance(v, ast.Call) and _table(self.known(func, body, v.func))
            for v in values
        )

    def wrote(self, verb: str, models: set[type], func: Any, told: bool) -> None:
        where = f"{func.__module__}:{func.__qualname__}"
        for model in models:
            if _table(model) in self.money:
                self.out.writes.add((verb, model, where, told))

    def visit(self, func: Any, body: Any, node: Any, told: bool, env: dict) -> None:
        if isinstance(node, ast.With):
            if any(
                isinstance(c := item.context_expr, ast.Call)
                and getattr(c.func, "attr", getattr(c.func, "id", "")) == "told"
                for item in node.items
            ):
                told = True
            elif (
                not told
                and any(
                    getattr(item.context_expr, "attr", "") == "no_autoflush"
                    for item in node.items
                )
                and not self.keeps(func, body)
                and not self.gives_a_row(func, body, env)
            ):
                # nothing keeps what is built here
                told = "preview"
        if isinstance(
            node, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp
        ):
            env = self.inside(func, body, node, env)
        if isinstance(node, ast.Assign | ast.AugAssign):
            targets = list(getattr(node, "targets", [getattr(node, "target", None)]))
            for t in targets:
                if isinstance(t, ast.Tuple | ast.List):
                    targets += t.elts
                if isinstance(t, ast.Attribute):
                    base = t.value
                    name = getattr(base, "id", "")
                    if name and self.made(func, body, name):
                        continue
                    # a preview's excuse is for its own new rows only
                    own = told == "preview" and name not in self.fresh
                    self.wrote(
                        "changes",
                        self.rows(func, body, base, env),
                        func,
                        False if own else told,
                    )
        if isinstance(node, ast.Call):
            self.call(func, body, node, told, env)
        elif (
            isinstance(node, ast.Name | ast.Attribute)
            and isinstance(node.ctx, ast.Load)
            and id(node) not in self.called
        ):
            found = self.known(func, body, node)
            if isinstance(found, list | tuple | set | dict) or _plain_function(found):
                self.follow(found, told)
        for child in ast.iter_child_nodes(node):
            self.visit(func, body, child, told, env)

    def call(self, func: Any, body: Any, node: ast.Call, told: bool, env: dict) -> None:
        name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        target = self.known(func, body, node.func)
        if _table(target):
            self.wrote("makes", {target}, func, told)
            return
        if name in ("update", "delete", "insert") and node.args:
            model = self.known(func, body, node.args[0])
            if _table(model):
                verb = "makes" if name == "insert" else "rewrites"
                # a statement is sent, also in a preview
                self.wrote(verb, {model}, func, False if told == "preview" else told)
            elif name == "delete":
                rows = self.rows(func, body, node.args[0], env)
                self.wrote("changes", rows, func, told)
            return
        if name == "hold_under_root" and len(node.args) > 1:
            self.out.held |= self.rows(func, body, node.args[1], env)
            return
        if plain := _plain_function(target):
            if _ours(plain) and (inner := _source(plain)) is not None:
                names = _parameters(inner)
                if inspect.ismethod(target) or names[:1] == ["self"]:
                    names = names[1:]
                given = [
                    (n, frozenset(self.rows(func, body, a, env)))
                    for n, a in zip(names, node.args, strict=False)
                ]
                given += [
                    (k.arg, frozenset(self.rows(func, body, k.value, env)))
                    for k in node.keywords
                    if k.arg in names
                ]
                handed = [*zip(names, node.args, strict=False)]
                handed += [(k.arg, k.value) for k in node.keywords if k.arg in names]
                fresh = frozenset(
                    n
                    for n, a in handed
                    if isinstance(a, ast.Name)
                    and (a.id in self.fresh or self.made(func, body, a.id))
                )
                self.follow(plain, told, tuple((n, m) for n, m in given if m), fresh)
                self.called.add(id(node.func))
            return
        if (
            target is None
            and isinstance(node.func, ast.Attribute)
            and name not in _PLAIN
            and any(
                getattr(a, "id", getattr(a, "attr", "")) in _SESSIONS for a in node.args
            )
        ):
            askers = {
                id(one): one
                for one in self.askers(func, body, node.func.value, set())
                if _plain_function(getattr(one, name, None))
            }
            if not askers:  # nothing names it: only where one point has the name
                points = [
                    found
                    for found in self.pool.values()
                    if any(_plain_function(getattr(o, name, None)) for o in found)
                ]
                if len(points) == 1:
                    askers = {id(one): one for one in points[0]}
                elif points:
                    self.unnamed.add(f"{func.__module__}:{func.__qualname__} {name}")
            if askers:
                self.out.ports.add((name, told, tuple(askers.values())))


def _parts(command: Any) -> list[Any]:
    out = [command.rule, command.consequence, command.blocked, command.ground_content]
    for booking in command.bookings():
        out += [booking.entry, booking.of]
    # an action of the record's page carried inside its own command
    actions = sys.modules.get("dotmac_kernel.record_actions")
    for (model, code), own in getattr(actions, "_OWN", {}).items():
        if model is command.record and command.name.endswith(f".{code}"):
            out += [own.run] if own.inside else []
    return [p for p in out if p is not None]


def _locks(command: Any, everything: Any) -> set[type]:
    """The classes of the rows the command says it locks."""
    found: set[type] = {command.root} if command.root is not None else set()
    done: set[Any] = set()

    def read(part: Any) -> None:
        func = _plain_function(part)
        if func is None or func in done or not _ours(func):
            return
        done.add(func)
        if (body := _source(func)) is None:
            return
        for node in ast.walk(body):
            if isinstance(node, ast.Name | ast.Attribute):
                value = everything.known(func, body, node)
                if _table(value):
                    found.add(value)
                else:
                    read(value)

    find = _plain_function(command.find)
    if find is not None and str(find.__module__).startswith("dotmac_kernel"):
        # the kernel's own find (a record's action): the record, what the
        # declaration handed it, and what its linked answers name
        found.add(command.record)
        for cell in find.__closure__ or ():
            held = cell.cell_contents
            if _table(held):
                found.add(held)
            else:  # an action's step: the other rows it says to lock
                read(getattr(held, "also", held))
    else:
        read(command.find)
    if command.root is None:  # what hangs under a locked, written record
        from dotmac_kernel.commands import _lines

        waiting = [m for m in found if m in command.writes]
        while waiting:
            for line, _ in _lines(command, waiting.pop()):
                if line not in found:
                    found.add(line)
                    waiting.append(line)
    return found


def judge(command: Any, walk: Walk) -> list[str]:
    """The findings of one command."""
    reached = walk.reach(_parts(command))
    writes = set().union(*[f.writes for f in reached])
    held = set().union(*[f.held for f in reached])
    declared = {_table(m) for m in command.writes}
    locked = _locks(command, walk) | held
    faults: set[str] = set()
    for verb, model, where, told in writes:
        key = _table(model)
        table = f"{key[0]}.{key[1]}"
        if verb == "rewrites":
            faults.add(f"a statement changes {table} round the session ({where})")
        elif told:
            continue
        elif key not in declared:
            faults.add(f"{verb} {table} and doesn't declare it ({where})")
        elif verb == "changes" and model not in locked:
            faults.add(f"changes {table} rows it doesn't lock ({where})")
    return sorted(faults)


def givers(manifests: Any) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for manifest in manifests:
        for said in getattr(manifest, "contributions", ()):
            entry = getattr(said, "entry", None)
            for one in (entry, getattr(entry, "target", None)):
                if one is not None and (
                    isinstance(one, types.ModuleType) or _ours(type(one))
                ):
                    out.setdefault(said.point, []).append(one)
    return out


# ── The apps ──


def one_app(app: str) -> None:
    import logging

    logging.disable(logging.CRITICAL)
    sys.path.append(str(Path(__file__).resolve().parent))
    from command_guards import _declared_actions, _record_commands, _stand_ins

    _stand_ins()
    try:
        from dotmac_kernel.module_choice import assume_released_when_unread
    except ImportError:
        pass
    else:
        assume_released_when_unread()
    made: list[tuple[Any, str, int]] = []
    _record_commands(made)
    served = importlib.import_module(app).app
    registry = served.state.module_registry
    composed = set(registry.codes())
    _declared_actions([])
    from dotmac_kernel import command_guard

    money = set(command_guard._money)
    walk = Walk(money, givers(registry.get(code) for code in sorted(composed)))
    faults: set[str] = set()
    names = set()
    for command in [c for c, _, _ in made if c.module.code in composed]:
        found = judge(command, walk)
        names.add(command.name)
        faults.update(f"{command.name}: {why}" for why in found)
    said = {
        "commands": len(names),
        "faults": sorted(faults),
        "unnamed": sorted(walk.unnamed),
    }
    print(_MARK + json.dumps(said))


def _run(app: str, root: Path) -> tuple[str, Any]:
    paths = [root, *sorted(root.glob("packages/*/src"))]
    env = {
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(map(str, paths)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "DATABASE_URL": "postgresql+psycopg://x:x@127.0.0.1:1/x",
    }
    done = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--app", app],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    for line in done.stdout.splitlines():
        if line.startswith(_MARK):
            return app, json.loads(line[len(_MARK) :])
    return app, "\n".join((done.stdout + done.stderr).splitlines()[-12:])


def main(argv: list[str]) -> int:
    if argv[:1] == ["--app"]:
        one_app(argv[1])
        return 0
    root = Path(argv[0] if argv else Path(__file__).parent.parent).resolve()
    apps = _composed("main", root)
    with ThreadPoolExecutor(len(apps)) as pool:
        results = list(pool.map(lambda app: _run(app, root), apps))
    faults: set[str] = set()
    failed = 0
    unnamed: set[str] = set()
    for app, found in results:
        if isinstance(found, str):
            print(f"== {app}: NOT checked\n{found}")
            failed += 1
            continue
        print(f"== {app}: {found['commands']} commands")
        faults.update(found["faults"])
        unnamed.update(found["unnamed"])
    for line in sorted(unnamed):
        print(f"not followed: {line}")
    for line in sorted(faults):
        print(f"FINDING: {line}")
    print(
        f"command_writes: {len(faults)} findings, {len(unnamed)} calls not "
        f"followed, {failed} apps not checked"
    )
    return 1 if faults or failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

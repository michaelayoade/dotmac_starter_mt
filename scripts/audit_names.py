#!/usr/bin/env python3
"""Every audit action a module writes is declared in the composed app.

``write_audit_event`` refuses an action no manifest declares, and the press
that wrote it is rolled back (D-1869). Nothing says so before somebody
presses. Here each app is loaded in its own process, as
``questions_build.py`` does, and the names its writes can give are compared
with the set the app installed.

A name is taken from the source: a text, or one built from texts, a module's
own constants and tables, a loop over a declared list, or what the callers of
a function hand to the writer. Judged by the writer called: another ledger's
names aren't ours. A name that can't be worked out is counted and listed,
never passed over.

Code no app loads or composes is judged too: its names against every
declaration of every manifest (one more process that imports it all).

Three kinds of finding:

- ``UNDECLARED``: a name no manifest declares where it is written;
- ``WORKED OUT``: a write whose name can't be read;
- ``WRITER REPLACED``: a case that puts something in the history writer's
  place (or in a function's that takes the name from its caller), so it passes
  with a name the history would refuse.

With ``--base`` only what the base doesn't have fails. The base tree must hold
``tests``, else every replaced writer counts as new.

    python scripts/audit_names.py [root] [--base FILE] [--out FILE]

Exit 0: none (none new). 1: some. 2: the check didn't complete.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import itertools
import json
import os
import runpy
import secrets
import subprocess
import sys
import traceback
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
#: The ledger's own writers; each takes ``action=``.
WRITERS: Final = frozenset(
    {
        "write_audit_event",
        "write_platform_audit_event",
        "insert_platform_audit_event",
        "_write_audit_event_on_connection",
    }
)
#: Built with the name, and handed to a recorder that writes it.
CARRIERS: Final = frozenset({"AuditEntry"})
#: The findings read by hand, each with its reason.
LIST: Final = "scripts/audit_names_known.tsv"
#: ``require_audit_writer()(...)`` hands out one of them.
HANDED: Final = "require_audit_writer"
#: The one place a writer may be handed over: ``require_audit_writer()`` gives
#: it back, and every call of what that gives is read.
_BINDING: Final = "configure_audit_writer"
_SEAM: Final = ("dotmac_settings_admin", "dotmac_settings_admin.audit_seam")
_KERNEL: Final = ("dotmac_kernel", "dotmac_kernel.audit")
_KERNELS_WRITER: Final = "write_audit_event"
_MARK: Final = "AUDIT-NAMES "
#: In the place of an app's name: the run over everything.
_ALL: Final = "everything"
_DEPTH: Final = 6
#: A command's own name: ``Command`` refuses one its manifest doesn't declare
#: when it is built, and the start check builds every command.
BUILT: Final = "a command's action, refused when the command is built"
_MOST: Final = 200


@dataclass(frozen=True)
class Said:
    """One name a write can give, or why it can't be worked out."""

    where: str
    value: str | None
    why: str = ""


@dataclass
class Function:
    module: str
    node: ast.FunctionDef | ast.AsyncFunctionDef
    outer: tuple[Function, ...]
    owner: str  # the class it is a method of, or ""

    @property
    def name(self) -> str:
        return self.node.name


@dataclass
class Call:
    module: str
    node: ast.Call
    inside: tuple[Function, ...]
    owner: str


class Sources:
    """The files judged, and every call and function in them."""

    def __init__(self, files: Mapping[str, tuple[str, str]]) -> None:
        """``module -> (file as shown, source)``."""
        self.files = {name: shown for name, (shown, _) in files.items()}
        self.trees = {name: ast.parse(text) for name, (_, text) in files.items()}
        self.calls: dict[str, list[Call]] = {}
        self.passed: dict[str, list[tuple[str, int]]] = {}
        #: per module, local name -> (module, name) of every ``from`` import
        self.brought = {name: self._brought(name) for name in self.trees}
        for module, tree in self.trees.items():
            self._walk(module, tree, (), "")

    def _brought(self, module: str) -> dict[str, tuple[str, str]]:
        parts = module.split(".")
        if self.files[module].endswith("__init__.py"):
            parts.append("")
        found = {}
        for node in ast.walk(self.trees[module]):
            if isinstance(node, ast.ImportFrom):
                before = parts[: -node.level] if node.level else []
                said = ".".join([*before, *([node.module] if node.module else [])])
                for alias in node.names:
                    found[alias.asname or alias.name] = (said, alias.name)
        return found

    def _first(self, module: str, node: ast.expr, name: str) -> str:
        """The name it has where it is made: ``from x import audit as note``."""
        if isinstance(node, ast.Name):
            return self.brought[module].get(name, ("", name))[1]
        return name

    def _walk(
        self,
        module: str,
        node: ast.AST,
        inside: tuple[Function, ...],
        owner: str,
    ) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                function = Function(module, child, inside, owner)
                self._walk(module, child, (*inside, function), "")
                continue
            if isinstance(child, ast.ClassDef):
                self._walk(module, child, inside, child.name)
                continue
            if isinstance(child, ast.Call):
                name = self._first(module, child.func, _called(child))
                if name:
                    self.calls.setdefault(name, []).append(
                        Call(module, child, inside, owner or _method_of(inside))
                    )
                bound = self._binds_the_writer(module, child)
                for given in (*child.args, *(k.value for k in child.keywords)):
                    if isinstance(given, ast.Name) and not bound:
                        self.passed.setdefault(
                            self._first(module, given, given.id), []
                        ).append((module, given.lineno))
            self._walk(module, child, inside, owner)

    def _binds_the_writer(self, module: str, call: ast.Call) -> bool:
        """``configure_audit_writer(write_audit_event)``, both of them nothing
        but what they are imported as: settings-admin's and the kernel's."""
        if len(call.args) != 1 or call.keywords:
            return False
        func, given = call.func, call.args[0]
        return (
            isinstance(func, ast.Name)
            and isinstance(given, ast.Name)
            and self._only_from(module, func.id, _SEAM, _BINDING)
            and self._only_from(module, given.id, _KERNEL, _KERNELS_WRITER)
        )

    def _only_from(
        self, module: str, local: str, homes: tuple[str, ...], name: str
    ) -> bool:
        """Whether every binding of ``local`` in the file is an import of
        ``name`` from one of ``homes``: a def, an assignment, a parameter or
        another import of that name and nobody can say which one is meant."""
        imports = 0
        for node in ast.walk(self.trees[module]):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "*":
                        return False
                    if (alias.asname or alias.name) != local:
                        continue
                    if node.level or node.module not in homes or alias.name != name:
                        return False
                    imports += 1
            elif isinstance(node, ast.Import):
                if any((a.asname or a.name) == local for a in node.names):
                    return False
            elif isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
            ):
                if node.name == local:
                    return False
            elif isinstance(node, ast.Name):
                if node.id == local and not isinstance(node.ctx, ast.Load):
                    return False
            elif isinstance(node, ast.arg) and node.arg == local:
                return False
        return imports > 0

    def where(self, module: str, node: ast.AST) -> str:
        return f"{self.files[module]}:{getattr(node, 'lineno', 0)}"


def _called(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Call) and _called(func) == HANDED:
        return "write_audit_event"
    return ""


def _kept_writers(tree: ast.AST) -> list[int]:
    """The lines that use ``require_audit_writer`` in any way but the two read:
    ``require_audit_writer()`` alone, and ``require_audit_writer()(...)``. A
    writer kept in a name, an alias or a hand-over writes names nobody reads."""
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            allowed.add(id(node.value.func))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Call):
            allowed.add(id(node.func.func))
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if any(
                a.name == HANDED and a.asname not in (None, HANDED) for a in node.names
            ):
                lines.append(node.lineno)
        elif isinstance(node, ast.Name | ast.Attribute):
            name = node.id if isinstance(node, ast.Name) else node.attr
            if name == HANDED and id(node) not in allowed:
                lines.append(node.lineno)
    return sorted(lines)


def _method_of(inside: tuple[Function, ...]) -> str:
    return next((f.owner for f in reversed(inside) if f.owner), "")


class Reader:
    def __init__(self, sources: Sources, namespaces: Mapping[str, Any]) -> None:
        self.sources = sources
        #: ``module -> the loaded module``; a module not loaded says nothing.
        self.namespaces = namespaces
        #: ``(module, name)`` of every function whose callers say a name.
        self.own: set[tuple[str, str]] = set()

    def read(self) -> list[Said]:
        said: list[Said] = []
        for writer in sorted(WRITERS | CARRIERS):
            for call in self.sources.calls.get(writer, []):
                given = _keyword(call.node, "action")
                if given is None and writer in CARRIERS and call.node.args:
                    given = call.node.args[0]
                if given is None:
                    spread = any(k.arg is None for k in call.node.keywords)
                    why = "the arguments are unpacked" if spread else "no action="
                    said.append(Said(self._where(call), None, why))
                    continue
                said.extend(self.values(given, call, {}, frozenset()))
            for module, line in self.sources.passed.get(writer, []):
                where = f"{self.sources.files[module]}:{line}"
                said.append(Said(where, None, f"{writer} is handed on, not called"))
        for module, tree in self.sources.trees.items():
            for line in _kept_writers(tree):
                where = f"{self.sources.files[module]}:{line}"
                said.append(Said(where, None, f"{HANDED} is not called at once"))
        return said

    def _where(self, call: Call) -> str:
        return self.sources.where(call.module, call.node)

    def values(
        self,
        node: ast.expr,
        at: Call,
        bound: Mapping[str, str],
        seen: frozenset[str],
    ) -> list[Said]:
        """Every text ``node`` can be, where ``at`` stands."""
        here = self._where(at)
        unknown = [Said(here, None, f"worked out while running: {_short(node)}")]
        if len(seen) > _DEPTH:
            return unknown
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                return [Said(here, node.value)]
            return [] if node.value is None else unknown
        if isinstance(node, ast.IfExp):
            return [
                *self.values(node.body, at, bound, seen),
                *self.values(node.orelse, at, bound, seen),
            ]
        if isinstance(node, ast.BoolOp):
            return [s for v in node.values for s in self.values(v, at, bound, seen)]
        if isinstance(node, ast.JoinedStr):
            parts = [
                (
                    self.values(part.value, at, bound, seen)
                    if isinstance(part, ast.FormattedValue)
                    else self.values(part, at, bound, seen)
                )
                for part in node.values
            ]
            return _joined(parts, unknown)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = [
                self.values(node.left, at, bound, seen),
                self.values(node.right, at, bound, seen),
            ]
            return _joined(parts, unknown)
        if _a_commands_action(node, at):
            return [Said(here, None, BUILT)]
        if isinstance(node, ast.Name):
            if node.id in bound:
                return [Said(here, bound[node.id])]
            found = self._local(node.id, at, bound, seen)
            if found is not None:
                return found
        texts = _texts(self._held(node, at.module))
        if texts is not None:
            return [Said(here, t) for t in texts]
        return unknown

    def _local(
        self,
        name: str,
        at: Call,
        bound: Mapping[str, str],
        seen: frozenset[str],
    ) -> list[Said] | None:
        """A name of the function, or of one around it: assigned, looped over,
        or a parameter that its callers say."""
        for function in reversed(at.inside):
            key = f"{function.module}.{function.name}.{name}"
            if key in seen:
                return []
            given = _assigned(function.node, name)
            if given:
                found: list[Said] = []
                for value, place in given:
                    if value is None:
                        held = self._looped(place, name, at.module)
                        if held is None:
                            why = f"worked out while running: {name}"
                            found.append(Said(self._where(at), None, why))
                        else:
                            found.extend(Said(self._where(at), t) for t in held)
                    else:
                        found.extend(self.values(value, at, bound, seen | {key}))
                return found
            if name in _parameters(function.node):
                return self._callers(function, name, bound, seen | {key})
        return None

    def _looped(self, loop: Any, name: str, module: str) -> list[str] | None:
        """``for code, label in DECLARED``: what ``name`` takes."""
        if loop is None:
            return None
        target, over = loop
        held = self._held(over, module)
        if held is None:
            if not isinstance(target, ast.Name):
                return None
            return _texts(self._written(over, module))
        if isinstance(target, ast.Name):
            return _texts(list(held))
        if isinstance(target, ast.Tuple):
            for index, part in enumerate(target.elts):
                if isinstance(part, ast.Name) and part.id == name:
                    rows = held.items() if isinstance(held, Mapping) else held
                    try:
                        return _texts([row[index] for row in rows])
                    except (TypeError, IndexError, KeyError):
                        return None
        return None

    def _written(self, node: ast.expr, module: str) -> list[Any] | None:
        """A written-out collection, also two added or a choice of two."""
        if isinstance(node, ast.Tuple | ast.List):
            return [
                e.value if isinstance(e, ast.Constant) else self._held(e, module)
                for e in node.elts
            ]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            parts = (node.left, node.right)
        elif isinstance(node, ast.IfExp):
            parts = (node.body, node.orelse)
        else:
            return None
        found = [self._written(part, module) for part in parts]
        if found[0] is None or found[1] is None:
            return None
        return [*found[0], *found[1]]

    def _held(self, node: ast.expr, module: str) -> Any:
        """What a module-level name, attribute or table entry holds now."""
        space = self.namespaces.get(module)
        if space is None:
            return None
        if isinstance(node, ast.Name):
            return getattr(space, node.id, None)
        if isinstance(node, ast.Attribute):
            owner = self._held(node.value, module)
            return None if owner is None else getattr(owner, node.attr, None)
        if isinstance(node, ast.Subscript):
            table = self._held(node.value, module)
            if not isinstance(table, Mapping):
                return None
            if isinstance(node.slice, ast.Constant):
                return table.get(node.slice.value)
            return list(table.values())
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
        ):
            table = self._held(node.func.value, module)
            if isinstance(table, Mapping):
                default = [getattr(a, "value", None) for a in node.args[1:]]
                return [*table.values(), *(d for d in default if d is not None)]
        return None

    def _means(self, call: Call, function: Function) -> bool:
        """Whether ``call`` calls ``function``."""
        func = call.node.func
        nested = bool(function.outer)
        brought = self.sources.brought[call.module]
        if isinstance(func, ast.Name):
            if nested:
                return call.module == function.module
            target = getattr(self.namespaces.get(call.module), func.id, None)
            if target is None:
                if brought.get(func.id) == (function.module, function.name):
                    return True
                return call.module == function.module and not function.owner
            return _is(target, function)
        if not isinstance(func, ast.Attribute) or nested:
            return False
        if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls"):
            return call.module == function.module and call.owner == function.owner
        owner = self._held(func.value, call.module)
        if owner is None:
            if isinstance(func.value, ast.Name) and func.value.id in brought:
                if ".".join(brought[func.value.id]) == function.module:
                    return not function.owner
            # an object nobody types: only a method can be meant
            return bool(function.owner) and call.module == function.module
        return _is(getattr(owner, function.name, None), function)

    def _handed(self, function: Function) -> list[int]:
        """Where its own module reads it other than by calling it."""
        tree = self.sources.trees[function.module]
        return sorted(set(_read_of(tree, function.name)))

    def _callers(
        self,
        function: Function,
        parameter: str,
        bound: Mapping[str, str],
        seen: frozenset[str],
    ) -> list[Said]:
        found: list[Said] = []
        self.own.add((function.module, function.name))
        callers = [
            c
            for c in self.sources.calls.get(function.name, [])
            if self._means(c, function)
        ]
        for call in callers:
            given = _argument(call, function, parameter)
            if given is None:
                why = f"{parameter} of {function.name} isn't said at the call"
                found.append(Said(self._where(call), None, why))
                continue
            value, default = given
            if default:
                at = Call(function.module, call.node, function.outer, function.owner)
                said = self.values(value, at, bound, seen)
                where = self._where(call)
                found.extend(Said(where, s.value, s.why) for s in said)
            else:
                found.extend(self.values(value, call, bound, seen))
        handed = [] if function.owner or function.outer else self._handed(function)
        for line in handed:
            where = f"{self.sources.files[function.module]}:{line}"
            found.append(Said(where, None, f"{function.name} is handed on, not called"))
        if not callers and not handed:
            where = self.sources.where(function.module, function.node)
            why = f"no caller of {function.name} found to say {parameter}"
            found.append(Said(where, None, why))
        return found


def _read_of(node: ast.AST, name: str) -> Iterator[int]:
    """The lines where ``name`` is read without being called."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        if name in _parameters(node) or _assigned(node, name):
            return  # that function's own ``name``
    for child in ast.iter_child_nodes(node):
        if isinstance(node, ast.Call) and child is node.func:
            if isinstance(child, ast.Name):
                continue
        if (
            isinstance(child, ast.Name)
            and child.id == name
            and isinstance(child.ctx, ast.Load)
        ):
            yield child.lineno
        yield from _read_of(child, name)


def _is(target: Any, function: Function) -> bool:
    if target is None:
        return False
    target = inspect.unwrap(getattr(target, "__func__", target))
    qualified = getattr(target, "__qualname__", "")
    expected = f"{function.owner}.{function.name}" if function.owner else function.name
    return qualified == expected and target.__module__ == function.module


def _short(node: ast.AST) -> str:
    return " ".join(ast.unparse(node).split())[:60]


def _a_commands_action(node: ast.expr, at: Call) -> bool:
    """``command.action`` where ``command`` is a parameter typed ``Command``."""
    if not isinstance(node, ast.Attribute) or node.attr != "action":
        return False
    if not isinstance(node.value, ast.Name) or not at.inside:
        return False
    a = at.inside[-1].node.args
    return any(
        p.arg == node.value.id
        and p.annotation is not None
        and _short(p.annotation).strip("'\"").partition("[")[0] == "Command"
        for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)
    )


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _texts(value: Any) -> list[str] | None:
    """``value`` as texts, or None when it isn't one or a list of them."""
    if isinstance(value, str):
        return [str(value)]
    if isinstance(value, Mapping):
        value = list(value)
    if isinstance(value, list | tuple | set | frozenset) and value:
        if all(isinstance(v, str) for v in value):
            return sorted({str(v) for v in value})
    return None


def _joined(parts: list[list[Said]], unknown: list[Said]) -> list[Said]:
    """Every name the readable values make, and beside them what couldn't be
    read: one unreadable value never takes the other names with it."""
    missing = [s for part in parts for s in part if s.value is None]
    known = [[s for s in part if s.value is not None] for part in parts]
    if not all(known):
        return missing or unknown
    many = 1
    for part in known:
        many *= len(part)
    if many > _MOST:
        return [*missing, *unknown]
    # the place of the part that varies says which write each name is
    varies = max(range(len(known)), key=lambda at: len(known[at]))
    return [
        *missing,
        *(
            Said(row[varies].where, "".join(s.value or "" for s in row))
            for row in itertools.product(*known)
        ),
    ]


def _own_statements(node: ast.AST) -> Iterator[ast.AST]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        yield child
        yield from _own_statements(child)


def _names_in(target: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(target) if isinstance(n, ast.Name)}


def _assigned(
    function: ast.FunctionDef | ast.AsyncFunctionDef, name: str
) -> list[tuple[ast.expr | None, Any]]:
    """``(value, loop)`` for each place the function gives ``name`` a value."""
    given: list[tuple[ast.expr | None, Any]] = []
    for node in _own_statements(function):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    given.append((node.value, None))
                elif isinstance(target, ast.Tuple) and name in _names_in(target):
                    paired = None
                    if isinstance(node.value, ast.Tuple):
                        for part, value in zip(
                            target.elts, node.value.elts, strict=False
                        ):
                            if isinstance(part, ast.Name) and part.id == name:
                                paired = value
                    given.append((paired, None))
        elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
            if name in _names_in(node.target) and node.value is not None:
                given.append((node.value, None))
        elif isinstance(node, ast.For | ast.AsyncFor | ast.comprehension):
            if name in _names_in(node.target):
                given.append((None, (node.target, node.iter)))
        elif isinstance(node, ast.withitem):
            if node.optional_vars and name in _names_in(node.optional_vars):
                given.append((None, None))
    return given


def _parameters(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    a = function.args
    return {p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs)}


def _argument(
    call: Call, function: Function, parameter: str
) -> tuple[ast.expr, bool] | None:
    """What the call hands ``parameter``; the flag: it is the default."""
    node = call.node
    named = _keyword(node, parameter)
    if named is not None:
        return named, False
    a = function.node.args
    positional = [p.arg for p in (*a.posonlyargs, *a.args)]
    if parameter in positional:
        index = positional.index(parameter)
        if positional[:1] in (["self"], ["cls"]):
            index -= 1
        if 0 <= index < len(node.args):
            if any(isinstance(x, ast.Starred) for x in node.args[: index + 1]):
                return None
            return node.args[index], False
    if any(k.arg is None for k in node.keywords):
        return None
    defaults = dict(zip(reversed(positional), reversed(a.defaults), strict=False))
    defaults.update(
        {
            p.arg: d
            for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True)
            if d is not None
        }
    )
    return (defaults[parameter], True) if parameter in defaults else None


def undeclared(said: list[Said], declared: frozenset[str]) -> list[tuple[str, str]]:
    """``(name, where)`` for each name the app never declared."""
    return sorted(
        {(s.value, s.where) for s in said if s.value and s.value not in declared}
    )


def replaced(
    root: Path, own: frozenset[tuple[str, str]] = frozenset()
) -> set[tuple[str, str, str]]:
    """``(path, function, name)`` of every case that puts something else in the
    history writer's place: a kernel writer wherever it is replaced, and a
    package's own writer (``own``: module and name) on its module."""
    words = {*WRITERS, *(name for _, name in own)}
    found: set[tuple[str, str, str]] = set()
    cases = [*root.glob("tests/**/*.py"), *root.glob("packages/*/tests/**/*.py")]
    for path in sorted(cases):
        text = path.read_text(encoding="utf-8")
        if not any(word in text for word in words):
            continue
        tree = ast.parse(text)
        imported: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    local = alias.asname or alias.name
                    imported[local] = f"{node.module}.{alias.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    imported[alias.asname or alias.name] = alias.name
        outer: dict[int, str] = {}
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                for node in ast.walk(function):
                    outer[id(node)] = function.name
        for node in ast.walk(tree):
            swapped: list[tuple[str, str]] = []  # module, name
            if isinstance(node, ast.Call) and _called(node) in (
                "setattr",
                "object",
                "patch",
            ):
                first, rest = node.args[:1], node.args[1:2]
                if first and isinstance(first[0], ast.Constant):
                    module, _, name = str(first[0].value).rpartition(".")
                    swapped = [(module, name)]
                elif first and isinstance(first[0], ast.Name) and rest:
                    if isinstance(rest[0], ast.Constant):
                        module = imported.get(first[0].id, "")
                        swapped = [(module, str(rest[0].value))]
            elif isinstance(node, ast.Assign):
                swapped = [
                    (imported.get(t.value.id, ""), t.attr)
                    for t in node.targets
                    if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                ]
            for module, name in swapped:
                if name in WRITERS or (module, name) in own:
                    where = outer.get(id(node), "<module>")
                    found.add((path.relative_to(root).as_posix(), where, name))
    return found


def known(root: Path) -> Counter[str]:
    """What was read by hand: the finding, a tab, and where its name comes from.
    An undeclared name can't be listed."""
    path = root / LIST
    rows: Counter[str] = Counter()
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        finding, _, reason = line.partition("\t")
        kinds = ("WORKED OUT ", "WRITER REPLACED ")
        if not finding.startswith(kinds) or not reason.strip():
            raise RuntimeError(f"{LIST}: a finding, a tab and a reason: {line[:80]}")
        rows[finding] += 1
    return rows


def _module_name(source: Path, path: Path) -> str:
    parts = list(path.relative_to(source).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _one_app(root: Path, name: str) -> None:
    from questions_build import _load

    app = _load(name)
    # What the app itself loaded, before anything is imported here to read names.
    loaded = set(sys.modules)
    from dotmac_kernel.audit_actions import active_audit_actions

    installed = list(app.state.module_registry.startup_order())
    # A package is composed when one of the app's manifests is its own.
    composed = {"dotmac_kernel"}
    for module_name, module in list(sys.modules.items()):
        if module_name.startswith("dotmac_") and module is not None:
            if any(v is m for v in vars(module).values() for m in installed):
                composed.add(module_name.partition(".")[0])
    files: dict[str, tuple[str, str]] = {}
    namespaces: dict[str, Any] = {}
    unloaded: list[str] = []
    every: set[str] = set()
    for source in sorted((root / "packages").glob("*/src")):
        for path in sorted(source.rglob("*.py")):
            module_name = _module_name(source, path)
            package = module_name.partition(".")[0]
            every.add(package)
            if package not in composed or "migrations" in path.parts:
                continue
            files[module_name] = (
                str(path.relative_to(root)),
                path.read_text(encoding="utf-8"),
            )
    # A feature of the reference app another app only imports from writes
    # nothing there: it counts where its manifest is installed.
    # (Features are adapted into manifests; their routers stay the same ones.)
    routers = [
        router
        for manifest in installed
        for router in (*manifest.routers, *manifest.web_routers)
    ]
    features: set[str] = set()
    for module_name, module in list(sys.modules.items()):
        if module_name.startswith("app.features.") and module is not None:
            if any(v is r for v in vars(module).values() for r in routers):
                features.add(module_name.split(".")[2])
    for module_name, module in list(sys.modules.items()):
        origin = getattr(module, "__file__", None)
        if module_name.startswith(("app", "example_control")) and origin:
            parts = module_name.split(".")
            of_a_feature = parts[:2] == ["app", "features"] and len(parts) > 2
            if of_a_feature:
                every.add(f"app.features.{parts[2]}")
                if parts[2] not in features:
                    continue
                composed.add(f"app.features.{parts[2]}")
            path = Path(origin).resolve()
            if path.is_relative_to(root):
                files[module_name] = (
                    str(path.relative_to(root)),
                    path.read_text(encoding="utf-8"),
                )
    for module_name, (shown, _) in sorted(files.items()):
        try:
            namespaces[module_name] = importlib.import_module(module_name)
        except Exception as fault:  # said, never passed over
            unloaded.append(f"{shown}: {type(fault).__name__}")
    read = Reader(Sources(files), namespaces).read()
    declared = active_audit_actions().actions()
    # A write in a file this app never loads is another app's to declare.
    theirs = {
        shown for module_name, (shown, _) in files.items() if module_name in loaded
    }
    here = [s for s in read if s.where.rsplit(":", 1)[0] in theirs]
    elsewhere = sorted({s.where for s in read} - {s.where for s in here})
    read = here
    print(
        _MARK
        + json.dumps(
            {
                "findings": undeclared(read, declared),
                "judged": sorted({(s.value, s.where) for s in read if s.value}),
                "not_judged": sorted({(s.where, s.why) for s in read if not s.value}),
                "declared": sorted(declared),
                "elsewhere": elsewhere,
                "unloaded": unloaded,
                "composed": sorted(composed),
                "every": sorted(every),
            }
        )
    )


def _declarations(held: Any) -> Iterator[str]:
    """The names a manifest, or the words one is made from, declares."""
    try:
        if type(held) is dict:
            names = held.get("audit_actions")
        else:
            names = getattr(held, "audit_actions", None)
    except Exception:  # a stand-in or proxy that answers no attribute
        return
    if isinstance(names, list | tuple | set | frozenset):
        yield from (str(n) for n in names if isinstance(n, str))


def _everything(root: Path) -> None:
    """Every file, whether an app loads it or not, against every declaration."""
    from questions_build import _load

    _load("app.example.main")  # the widest app first: its stand-ins and import order
    files: dict[str, tuple[str, str]] = {}
    tops = [(p, p) for p in sorted((root / "packages").glob("*/src"))]
    for source, folder in [
        *tops,
        (root, root / "app"),
        (root, root / "example_control"),
    ]:
        for path in sorted(folder.rglob("*.py")):
            if "migrations" not in path.parts:
                files[_module_name(source, path)] = (
                    str(path.relative_to(root)),
                    path.read_text(encoding="utf-8"),
                )
    namespaces: dict[str, Any] = {}
    unloaded: list[str] = []
    for module_name, (shown, _) in sorted(files.items()):
        if module_name.endswith(".__main__"):  # importing it would run it
            unloaded.append(f"{shown}: a command")
            continue
        try:
            namespaces[module_name] = importlib.import_module(module_name)
        except Exception as fault:  # said, never passed over
            unloaded.append(f"{shown}: {type(fault).__name__}")
    from dotmac_kernel.audit_actions import active_audit_actions

    declared = set(active_audit_actions().actions())
    for module in namespaces.values():
        for held in list(vars(module).values()):
            declared.update(_declarations(held))
    reader = Reader(Sources(files), namespaces)
    read = reader.read()
    print(
        _MARK
        + json.dumps(
            {
                "findings": undeclared(read, frozenset(declared)),
                "judged": sorted({(s.value, s.where) for s in read if s.value}),
                "not_judged": sorted({(s.where, s.why) for s in read if not s.value}),
                "declared": sorted(declared),
                "unloaded": unloaded,
                "own": sorted(reader.own),
            }
        )
    )


def check(root: Path) -> tuple[list[str], list[str]]:
    """``(findings, what to say)``; raises when an app wasn't judged."""
    paths = [str(root), *(str(p) for p in sorted((root / "packages").glob("*/src")))]
    env = {
        "GIT_NO_LAZY_FETCH": "1",
        "HOME": os.environ.get("HOME", ""),
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join(paths),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TRUSTED_PROXY_NETWORKS": "192.0.2.1/32",
        "DATABASE_URL": "postgresql+psycopg://x:x@localhost:1/x",
        "SESSION_HASH_SECRET": secrets.token_urlsafe(48),
    }
    running = [
        (
            app,
            subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    str(root),
                    "--app",
                    app,
                ],
                env=env,
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ),
        )
        for app in (*_composed("main", root), _ALL)
    ]
    findings: set[tuple[str, str]] = set()
    judged: set[tuple[str, str]] = set()
    not_judged: set[tuple[str, str]] = set()
    unloaded: set[str] = set()
    elsewhere: set[str] = set()
    composed: set[str] = set()
    every: set[str] = set()
    declared: set[str] = set()
    everything: dict[str, Any] = {}
    failed = []
    for app, process in running:
        out, err = process.communicate()
        line = next((x for x in out.splitlines() if x.startswith(_MARK)), "")
        if process.returncode or not line:
            failed.append(f"{app}: " + "\n".join(err.splitlines()[-12:]))
            continue
        said = json.loads(line[len(_MARK) :])
        declared.update(said["declared"])
        if app == _ALL:
            everything = said
            continue
        findings.update((a, b) for a, b in said["findings"])
        judged.update((a, b) for a, b in said["judged"])
        not_judged.update((a, b) for a, b in said["not_judged"])
        unloaded.update(said["unloaded"])
        elsewhere.update(said["elsewhere"])
        composed.update(said["composed"])
        every.update(said["every"])
    if failed or not judged:
        raise RuntimeError("\n".join(failed) or "no audit write was found")
    # What no app judged: a name no manifest anywhere declares is a finding.
    seen = {w for _, w in judged} | {w for w, _ in not_judged}
    findings.update(
        (name, where) for name, where in everything["findings"] if name not in declared
    )
    judged.update((a, b) for a, b in everything["judged"])
    not_judged.update((a, b) for a, b in everything["not_judged"] if a not in seen)
    unloaded.update(everything["unloaded"])
    elsewhere -= {w for _, w in judged} | {w for w, _ in not_judged}
    built = sorted(where for where, why in not_judged if why == BUILT)
    not_judged = {(where, why) for where, why in not_judged if why != BUILT}
    own = frozenset((a, b) for a, b in everything["own"])
    cases = replaced(root, own)
    lines = [f"judged elsewhere: {where}: {BUILT}" for where in built]
    lines += [f"not judged: {where}: {why}" for where, why in sorted(not_judged)]
    lines += [
        f"not loaded, names read from the source only: {u}" for u in sorted(unloaded)
    ]
    lines += [
        f"composed by no app, judged against every manifest: {p}"
        for p in sorted(every - composed)
    ]
    lines += [
        f"not loaded by any app that composes it, judged against every manifest: {w}"
        for w in sorted(elsewhere)
    ]
    lines.append(
        f"names judged: {len({a for a, _ in judged})} at {len(judged)} places; "
        f"not judged: {len(not_judged)} places; "
        f"places no app loads: {len(elsewhere)}; "
        f"packages composed by no app: {len(every - composed)}"
    )
    found = [
        f"UNDECLARED {where.rsplit(':', 1)[0]} writes {name}"
        for name, where in findings
    ]
    found += [
        f"WORKED OUT {where.rsplit(':', 1)[0]}: {why}" for where, why in not_judged
    ]
    found += [
        f"WRITER REPLACED {path}: {fn} replaces {name}" for path, fn, name in cases
    ]
    listed = known(root)
    lines.append(f"listed with a reason: {listed.total()}")
    return against(found, listed), lines


def against(found: list[str], listed: Counter[str]) -> list[str]:
    """What the list doesn't hold, and the rows of it that match nothing."""
    gone = [f"LISTED, GONE {line}" for line in (listed - Counter(found)).elements()]
    return sorted([*(Counter(found) - listed).elements(), *gone])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--app")
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.app:
        try:
            if args.app == _ALL:
                _everything(root)
            else:
                _one_app(root, args.app)
        except Exception:  # ``_load`` silences logging: say it here
            traceback.print_exc()
            return 2
        return 0
    try:
        base = None
        if args.base is not None:
            base = args.base.read_text(encoding="utf-8").splitlines()
        found, said = check(root)
        if args.out is not None:
            args.out.write_text("".join(f"{line}\n" for line in found), "utf-8")
    except (RuntimeError, OSError) as fault:
        print(f"audit names: NOT checked: {fault}")
        return 2
    shown = found
    if base is not None:
        shown = sorted((Counter(found) - Counter(base)).elements())
    for line in said:
        print(line)
    for line in shown:
        print(line)
    kinds = ("UNDECLARED ", "WORKED OUT ", "WRITER REPLACED ", "LISTED, GONE ")
    count = [sum(line.startswith(kind) for line in found) for kind in kinds]
    print(
        f"audit names undeclared: {count[0]}; worked out: {count[1]}; "
        f"cases replacing the writer: {count[2]}; listed, gone: {count[3]}"
        + ("" if base is None else f"; new {len(shown)}")
    )
    return 1 if shown else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

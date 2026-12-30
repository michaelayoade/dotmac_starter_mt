"""What a command's declaration and its source decide before any press.

`Command` refuses what is found here when it is declared, so an app with such a
command does not load (D-2144 to D-2146). Read without a database: the source of
the parts handed the locked rows and the input. What can't be read is named in
the second answer and never refused here; `scripts/command_guards.py` counts it.
"""

from __future__ import annotations

import ast
import builtins
import dataclasses
import functools
import inspect
import sys
import types
import typing
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

#: How a name a function imports for itself is found. At declaration only what
#: is loaded already: declaring a command imports nothing.
Load = Callable[[str], Any]
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


# ── Reading what a function does with one of its parameters ──────────────────


# few: a running app keeps the functions read, not every module's whole tree
@functools.lru_cache(maxsize=8)
def _tree(path: str) -> ast.Module:
    return ast.parse(Path(path).read_text())


def _parameters(node: Any) -> list[str]:
    said = node.args
    return [a.arg for a in (*said.posonlyargs, *said.args, *said.kwonlyargs)]


@functools.cache
def _node(code: types.CodeType) -> Any:
    """The function's own place in its source, or None."""
    try:
        tree = _tree(code.co_filename)
    except (OSError, SyntaxError):
        return None
    names = list(code.co_varnames[: code.co_argcount + code.co_kwonlyargcount])
    for node in ast.walk(tree):
        if not isinstance(node, _FUNCTION):
            continue
        first = min(
            [node.lineno, *(d.lineno for d in getattr(node, "decorator_list", ()))]
        )
        if first == code.co_firstlineno and _parameters(node) == names:
            return node
    return None


def _known(func: types.FunctionType, node: ast.expr) -> tuple[bool, Any]:
    """What a name or dotted name in ``func`` stands for."""
    if isinstance(node, ast.Name):
        if node.id in func.__code__.co_freevars:
            cell = (func.__closure__ or ())[func.__code__.co_freevars.index(node.id)]
            try:
                return True, cell.cell_contents
            except ValueError:
                return False, None
        if node.id in func.__code__.co_varnames:  # its own local
            return False, None
        if node.id in func.__globals__:
            return True, func.__globals__[node.id]
        if hasattr(builtins, node.id):
            return True, getattr(builtins, node.id)
    if isinstance(node, ast.Attribute):
        found, owner = _known(func, node.value)
        if found and hasattr(owner, node.attr):
            return True, getattr(owner, node.attr)
    return False, None


def _imported(body: Any, name: str, load: Load) -> tuple[bool, Any]:
    """A name the function imports for itself."""
    for node in ast.walk(body):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    if (module := load(node.module)) is None:
                        return False, None
                    return True, getattr(module, alias.name, None)
    return False, None


@dataclasses.dataclass
class _Read:
    """What following one parameter found."""

    load: Load
    #: The function that asks for the session.
    asks: str = ""
    #: The input's class, by the declaration's own part that names it.
    classes: dict[type, str] = dataclasses.field(default_factory=dict)
    #: Named by a helper only: it may be a base of what is really given.
    helped: set[type] = dataclasses.field(default_factory=set)
    unseen: set[str] = dataclasses.field(default_factory=set)
    done: set[tuple[Any, str]] = dataclasses.field(default_factory=set)


def _where(func: types.FunctionType) -> str:
    return f"{func.__module__}.{func.__qualname__}"


def _named_class(func: types.FunctionType, name: str, found: _Read, part: bool) -> None:
    said = func.__annotations__.get(name)
    if isinstance(said, str):
        try:
            said = eval(said, func.__globals__)  # noqa: S307 (our own source)
        except Exception:
            return
    several = isinstance(said, types.UnionType) or typing.get_origin(said) is (
        typing.Union
    )
    for one in typing.get_args(said) if several else (said,):
        if isinstance(one, type) and dataclasses.is_dataclass(one):
            if part:
                found.classes.setdefault(one, _where(func))
            else:
                found.helped.add(one)


def _follow(
    func: Any,
    position: int | str,
    found: _Read,
    skipped: int = 0,
    *,
    part: bool = False,
) -> None:
    """Read ``func`` for what it does with the argument at ``position``.
    ``part``: it is a part of the declaration itself."""
    while isinstance(func, functools.partial):
        skipped += len(func.args)
        func = func.func
    if inspect.ismethod(func):
        skipped += 1
        func = func.__func__
    if not isinstance(func, types.FunctionType):
        found.unseen.add(f"{func!r} is no function that can be read")
        return
    node = _node(func.__code__)
    if node is None:
        found.unseen.add(f"no source for {_where(func)}")
        return
    names = _parameters(node)
    if isinstance(position, int):
        at = position + skipped
        if at >= len(names):
            found.unseen.add(f"{_where(func)} takes it among other arguments")
            return
        name = names[at]
    else:
        name = position
    if name not in names:
        found.unseen.add(f"{_where(func)} takes it among other arguments")
        return
    if part:
        _named_class(func, name, found, part)
    # the function itself, not its code: two closures may hold different parts
    if (func, name) in found.done:
        return
    found.done.add((func, name))
    if not part:
        _named_class(func, name, found, part)
    _body(func, node, name, found)


def _body(func: types.FunctionType, node: Any, name: str, found: _Read) -> None:
    inner = list(ast.walk(node))
    held = {name}
    for one in inner:
        if isinstance(one, ast.Assign) and isinstance(one.value, ast.Name):
            if one.value.id in held:
                held.update(t.id for t in one.targets if isinstance(t, ast.Name))
    local = {
        n.name: n for n in inner if isinstance(n, ast.FunctionDef) and n is not node
    }
    used: set[int] = set()

    def is_it(expr: Any) -> bool:
        return isinstance(expr, ast.Name) and expr.id in held

    for one in inner:
        if isinstance(one, ast.Attribute) and is_it(one.value):
            used.add(id(one.value))
            if one.attr in ("session", "reader"):
                found.asks = found.asks or _where(func)
        elif isinstance(one, ast.Assign) and is_it(one.value):
            used.add(id(one.value))
        elif isinstance(one, ast.Call):
            passed: list[tuple[int | str, ast.expr]] = [
                (i, a) for i, a in enumerate(one.args) if is_it(a)
            ]
            passed += [(k.arg or "", k.value) for k in one.keywords if is_it(k.value)]
            for position, argument in passed:
                used.add(id(argument))
                _passed(func, node, local, one.func, position, found)
    for one in inner:
        if is_it(one) and isinstance(one.ctx, ast.Load) and id(one) not in used:
            found.unseen.add(f"{_where(func)} keeps or returns {one.id!r}")


def _passed(
    func: types.FunctionType,
    node: Any,
    local: dict[str, Any],
    called: ast.expr,
    position: int | str,
    found: _Read,
) -> None:
    if isinstance(called, ast.Name) and called.id in local:
        inner = local[called.id]
        names = _parameters(inner)
        if isinstance(position, str):
            _body(func, inner, position, found)
        elif position < len(names):
            _body(func, inner, names[position], found)
        return
    known, target = _known(func, called)
    if not known and isinstance(called, ast.Name):
        known, target = _imported(node, called.id, found.load)
    if known and target is None:
        return  # a part that isn't there is not called
    if known and isinstance(
        target, types.FunctionType | types.MethodType | functools.partial
    ):
        _follow(target, position, found)
    elif not (
        known and getattr(builtins, getattr(target, "__name__", ""), None) is target
    ):
        found.unseen.add(f"{_where(func)} hands it to {ast.unparse(called)}")


# ── One command ──────────────────────────────────────────────────────────────


def _handed(command: Any) -> Iterator[Callable[..., Any]]:
    """Every part of the declaration that is handed the locked rows and input."""
    yield command.rule
    for part in ("consequence", "blocked", "ground_content"):
        if (func := getattr(command, part)) is not None:
            yield func
    for booking in command.bookings():
        if booking.entry is not None:
            yield booking.entry
        if booking.of is not None:
            yield booking.of


def judge(
    command: Any, load: Load = sys.modules.get, *, whole: bool = False
) -> tuple[list[str], list[str], bool]:
    """(faults, not seen, asks for the session) of one declaration.

    ``whole``: read for the session also where a root or `no_root` is declared,
    so that the third answer counts every command that asks.
    """
    faults: list[str] = []
    reads = _Read(load)
    values = _Read(load)
    reverses = any(b.reverses for b in command.bookings())
    wanted = (["day"] if reverses else []) + (
        ["reason"] if reverses or command.needs_reason else []
    )
    unlocked = command.root is None and command.no_root is None
    for func in _handed(command):
        for position, found, asked in (
            (0, reads, unlocked or whole),
            (1, values, wanted),
        ):
            if not asked:
                continue
            try:
                _follow(func, position, found, part=True)
            except Exception as error:  # named, never a reason to stop a load
                found.unseen.add(f"{func!r}: not read: {type(error).__name__}")
    if unlocked and reads.asks:
        faults.append(
            f"{reads.asks} asks for the session and the command has no root and no "
            "no_root: give it a root, or no_root with keys or rows"
        )
    unseen = set(reads.unseen)
    if wanted and not values.classes:
        unseen.add(f"no class of the input is named: {', '.join(wanted)} unchecked")
    for said in sorted(values.classes, key=lambda c: c.__qualname__):
        have = {f.name for f in dataclasses.fields(said)}
        for name in wanted:
            if name not in have:
                faults.append(
                    f"{said.__name__}, named by {values.classes[said]}, has no "
                    f"{name!r}: refused at every press; add the field to the input"
                )
    for said in values.helped - set(values.classes):
        have = {f.name for f in dataclasses.fields(said)}
        unseen.update(
            f"{said.__name__}, named by a helper, has no {name!r}: unchecked"
            for name in wanted
            if name not in have
        )
    named = command.effect or command.move
    if named is not None and not hasattr(command.record, named.column):
        faults.append(f"the record has no column {named.column!r}")
    if command.person_only and command.job_only and not command.on_report:
        faults.append("only a job and only a person may ask it: nobody can")
    return faults, sorted(unseen), bool(reads.asks)

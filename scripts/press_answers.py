#!/usr/bin/env python3
"""What a press gives back, and what it does with what it asked.

A press on a record returns nothing: a returned value ends it in an error and
nothing is saved. A press that asks something and can't read the answer loses
it. Both are read from the loaded declarations and the source of the function
each press runs; nothing is pressed. There is no list of exceptions.

`faults()` is asked in a process that has composed an application
(``tools/starter-compose/app_commands.py``). An answer counts as read when
the function reads it by name or hands all the answers on: only a certain loss
is said.
"""

from __future__ import annotations

import ast
import gc
import importlib
import inspect
from collections.abc import Callable
from typing import Any


def _tree(function: Callable[..., Any]) -> ast.AST | None:
    """The function's own syntax: a ``def``, or a lambda."""
    try:
        lines, first = inspect.findsource(function)
    except (OSError, TypeError):
        return None
    code = function.__code__
    whole = ast.parse("".join(lines))
    for node in ast.walk(whole):
        if isinstance(node, ast.Lambda) and code.co_name == "<lambda>":
            if node.lineno == code.co_firstlineno and len(node.args.args) == (
                code.co_argcount
            ):
                return node
        elif isinstance(node, ast.FunctionDef) and node.name == code.co_name:
            starts = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            if starts == code.co_firstlineno:
                return node
    return None


def _behind(function: Callable[..., Any]) -> Callable[..., Any]:
    """The function a wrapper runs."""
    function = inspect.unwrap(function)
    if runs := function.__dict__.get("__runs__"):
        module, name = runs.split(":")
        return inspect.unwrap(getattr(importlib.import_module(module), name))
    return function


def _own(node: ast.AST) -> list[ast.AST]:
    """The nodes of a body, without those of functions written inside it."""
    found: list[ast.AST] = []
    waiting = list(ast.iter_child_nodes(node))
    while waiting:
        item = waiting.pop()
        found.append(item)
        if not isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            waiting.extend(ast.iter_child_nodes(item))
    return found


def _named(function: Callable[..., Any], node: ast.expr) -> Any:
    """What a called name stands for, from the closure or the module."""
    if isinstance(node, ast.Name):
        cells = dict(
            zip(function.__code__.co_freevars, function.__closure__ or (), strict=False)
        )
        if node.id in cells:
            return cells[node.id].cell_contents
        return function.__globals__.get(node.id)
    if isinstance(node, ast.Attribute):
        owner = _named(function, node.value)
        return None if owner is None else getattr(owner, node.attr, None)
    return None


def gives_back(function: Callable[..., Any], seen: frozenset[Any] = frozenset()) -> str:
    """The first value the function can return, as written; empty: none. A call
    of a function that can be found is followed."""
    function = _behind(function)
    if inspect.signature(function).return_annotation in (None, "None"):
        return ""
    tree = _tree(function)
    if tree is None:
        return ""
    if isinstance(tree, ast.Lambda):
        returned = [tree.body]
    else:
        returned = [
            item.value
            for item in _own(tree)
            if isinstance(item, ast.Return) and item.value is not None
        ]
    for value in returned:
        if isinstance(value, ast.Constant) and value.value is None:
            continue
        if isinstance(value, ast.Call):
            called = _named(function, value.func)
            if inspect.isfunction(called) or inspect.ismethod(called):
                called = inspect.unwrap(getattr(called, "__func__", called))
                if called in seen or not gives_back(called, seen | {function}):
                    continue
        return ast.unparse(value)[:80]
    return ""


def _key(node: ast.AST, name: str) -> str | None:
    """The one answer ``node`` reads of ``name``, where it says which."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("get", "pop")
        and getattr(node.func.value, "id", None) == name
        and node.args
    ):
        key = node.args[0]
    elif isinstance(node, ast.Subscript) and getattr(node.value, "id", None) == name:
        key = node.slice
    elif (
        isinstance(node, ast.Compare)
        and getattr(node.comparators[0], "id", None) == name
    ):
        key = node.left
    else:
        return None
    if isinstance(key, ast.Constant) and isinstance(key.value, str):
        return key.value
    return None


def dropped(function: Callable[..., Any], place: int, asked: list[str]) -> list[str]:
    """Of ``asked``, what the function can't read; ``place``: which of its
    arguments the answers are."""
    function = _behind(function)
    tree = _tree(function)
    if tree is None or not asked:
        return []
    arguments = tree.args  # type: ignore[attr-defined]
    names = [a.arg for a in (*arguments.posonlyargs, *arguments.args)]
    if len(names) <= place:
        return []
    name = names[place]
    nodes = list(ast.walk(tree))
    read: set[str] = set()
    taken: set[int] = set()
    for node in nodes:
        key = _key(node, name)
        if key is None:
            continue
        read.add(key)
        taken.update(id(child) for child in ast.walk(node))
    handed_on = any(
        isinstance(node, ast.Name)
        and node.id == name
        and isinstance(node.ctx, ast.Load)
        and id(node) not in taken
        for node in nodes
    )
    return [] if handed_on else [one for one in asked if one not in read]


def filled(function: Callable[..., Any]) -> set[str] | None:
    """The names an opening function fills; None where it can't be told."""
    function = _behind(function)
    tree = _tree(function)
    if tree is None:
        return None
    returned = (
        [tree.body]
        if isinstance(tree, ast.Lambda)
        else [i.value for i in _own(tree) if isinstance(i, ast.Return)]
    )
    names: set[str] = set()
    for value in returned:
        if not isinstance(value, ast.Dict):
            return None
        for key in value.keys:
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                return None
            names.add(key.value)
    return names


def judged(said: Any) -> list[str]:
    """What one press loses and gives back, in words."""
    out: list[str] = []
    on_list = said.spec.get("on") == "list" if hasattr(said, "spec") else False
    function = inspect.unwrap(said.run)
    if not inspect.isfunction(function):
        return out
    if not (on_list and said.opens) and (value := gives_back(function)):
        out.append(f"returns a value: {value}")
    asked = [
        item.name
        for item in said.ask
        if not (item.kind == "checkbox" and item.required)
    ]
    place = 1 if on_list else 2
    lost = dropped(function, place, asked)
    now = getattr(said, "now", None)
    if lost and now is not None:
        opened = filled(now)
        lost = [] if opened is None else [one for one in lost if one not in opened]
    preview = getattr(said, "spec", {}).get("works_out")
    if lost and preview is not None and inspect.isfunction(preview):
        lost = dropped(preview, place, lost)
    if lost:
        out.append(f"never reads: {', '.join(lost)}")
    return out


def faults() -> list[str]:
    """One line for each press that gives a value back where none may be, or
    can't read an answer it asked for."""
    from dotmac_kernel import record_kind

    forms = (record_kind._Action, record_kind._ChangeForm)
    out: set[str] = set()
    for one in gc.get_objects():
        if type(one) not in forms:
            continue
        said = one.said
        function = inspect.unwrap(said.run)
        for words in judged(said):
            out.add(f"press {said.run.__module__}.{function.__qualname__} {words}")
    return sorted(out)

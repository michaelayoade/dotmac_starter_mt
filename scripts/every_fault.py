"""Every fault of a registry, not only the first.

The kernel's validators stop at the first fault, which is right for a start. A
check that compares with a base would then not see a new fault behind a
standing one. Here, in the checker's own process and only after a registry has
refused, each ``raise`` of the loaded kernel is rewritten to note the fault and
go on (to the next item of its loop). A raise inside a ``try`` body is part of
the code's own course and stays. The product's files and its start are not
touched.

A fault noted after the first can follow from an earlier one. The first is
always the product's own.
"""

from __future__ import annotations

import ast
import inspect
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import CodeType
from typing import Any

#: A fault said this often, or this many faults: the run ends at the next one.
_SAME, _MOST = 20, 300

_OUTSIDE = "__fault__ = 0\nif not __noted__(__fault__):\n    raise __fault__"
_IN_A_LOOP = """__fault__ = 0
if __noted__(__fault__):
    continue
else:
    raise __fault__
"""


class _Notes:
    wanted: type | None = None

    def __init__(self) -> None:
        self.found: list[BaseException] = []
        self.said: dict[str, int] = {}

    def __call__(self, error: Any) -> bool:
        if self.wanted is None or not isinstance(error, BaseException):
            return False
        kernels = type(error).__module__.startswith("dotmac_kernel")
        if not (kernels or type(error) is self.wanted):
            return False
        text = str(error)
        self.said[text] = self.said.get(text, 0) + 1
        if self.said[text] > _SAME or len(self.found) >= _MOST:
            return False
        if self.said[text] == 1:
            self.found.append(error)
        return True


def _going_on(body: list[ast.stmt], loop: bool, tried: bool) -> list[ast.stmt]:
    out: list[ast.stmt] = []
    for node in body:
        if isinstance(node, ast.Raise) and node.exc is not None and not tried:
            made = ast.parse(_IN_A_LOOP if loop else _OUTSIDE).body
            assign, branch = made
            assert isinstance(assign, ast.Assign) and isinstance(branch, ast.If)
            assign.value = node.exc
            again = (branch.orelse or branch.body)[0]
            assert isinstance(again, ast.Raise)
            again.cause = node.cause
            for piece in made:
                for inner in ast.walk(piece):
                    if inner is not node.exc and inner is not node.cause:
                        ast.copy_location(inner, node)
            out.extend(made)
            continue
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            node.body = _going_on(node.body, False, False)
        elif isinstance(node, ast.For | ast.AsyncFor | ast.While):
            node.body = _going_on(node.body, True, tried)
            node.orelse = _going_on(node.orelse, loop, tried)
        elif isinstance(node, ast.If | ast.With | ast.AsyncWith):
            node.body = _going_on(node.body, loop, tried)
            if isinstance(node, ast.If):
                node.orelse = _going_on(node.orelse, loop, tried)
        elif isinstance(node, ast.Try):
            node.body = _going_on(node.body, loop, True)
            node.orelse = _going_on(node.orelse, loop, tried)
            node.finalbody = _going_on(node.finalbody, loop, tried)
            for handler in node.handlers:
                handler.body = _going_on(handler.body, loop, tried)
        elif isinstance(node, ast.Match):
            for case in node.cases:
                case.body = _going_on(case.body, loop, tried)
        out.append(node)
    return out


def _codes(code: CodeType) -> Iterator[CodeType]:
    for inner in code.co_consts:
        if isinstance(inner, CodeType):
            yield inner
            yield from _codes(inner)


def _functions(module: Any) -> Iterator[Any]:
    held = list(vars(module).values())
    for thing in list(held):
        if isinstance(thing, type) and thing.__module__ == module.__name__:
            held.extend(vars(thing).values())
    for thing in held:
        thing = getattr(thing, "__func__", getattr(thing, "fget", thing))
        if callable(thing):
            thing = inspect.unwrap(thing)
        if inspect.isfunction(thing) and thing.__module__ == module.__name__:
            yield thing


def _rewrite(notes: _Notes) -> list[tuple[Any, CodeType]]:
    """Give the loaded kernel functions their going-on form; returns the old."""
    before: list[tuple[Any, CodeType]] = []
    for name, module in list(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if not name.startswith("dotmac_kernel") or not str(file).endswith(".py"):
            continue
        tree = ast.parse(Path(str(file)).read_text(encoding="utf-8"))
        tree.body = _going_on(tree.body, False, False)
        made = compile(ast.fix_missing_locations(tree), str(file), "exec")
        new = {(c.co_qualname, c.co_firstlineno): c for c in _codes(made)}
        module.__dict__["__noted__"] = notes
        for function in _functions(module):
            old = function.__code__
            code = new.get((old.co_qualname, old.co_firstlineno))
            if code is not None and code.co_freevars == old.co_freevars:
                before.append((function, old))
                function.__code__ = code
    return before


def again(
    build: Callable[[], Any], first: BaseException
) -> tuple[list[BaseException], Any, BaseException | None]:
    """Build once more, going on past faults: (the further faults, what was
    built or None, what stopped the listing or None)."""
    notes = _Notes()
    notes.wanted = type(first)
    before = _rewrite(notes)
    made, stopped = None, None
    try:
        made = build()
    except BaseException as error:  # a skipped item can break what follows
        if str(error) != str(first) and all(str(error) != str(f) for f in notes.found):
            stopped = error
    finally:
        notes.wanted = None
        for function, old in before:
            function.__code__ = old
    return [f for f in notes.found if str(f) != str(first)], made, stopped

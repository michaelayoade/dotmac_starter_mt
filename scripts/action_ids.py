#!/usr/bin/env python3
"""A record's id is used as the type the kernel hands it over in.

The kernel gives a ``record_kind`` action's command, ``now=`` and ``covers=``
the key's own type (a UUID), its ``shows``, ``works_out``, ``lock`` and
``first`` the text of the address. A command that makes a UUID of a UUID fails
at every press, and nothing says so before somebody presses (D-1907). One that
compares a UUID with text never fails: it is just never equal.

Each app is loaded in its own process, as ``questions_build.py`` does. What
the kernel was handed is read from the loaded objects, not from the source,
and each function's use of the id is followed into the functions it calls.

Said as ``FAILS`` or ``SILENT``: found. ``LOOK``: the id is looked up in, or
compared with, something whose type the source doesn't say. ``not judged``: it
is handed to something that isn't read. Both are counted and listed, never
passed over. Not looked at: what is stored and read back, and functions the
kernel is handed by another road (sections, lists written by hand).

    python scripts/action_ids.py [root] [--base FILE] [--out FILE]

Exit 0: none (none new). 1: some. 2: the check didn't complete.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import functools
import gc
import importlib
import inspect
import json
import os
import runpy
import secrets
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[1]
#: Every application of a tree, read there: ``app/frame/listed.py``, by its path,
#: because this script also runs outside the environment.
_composed = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "app/frame/listed.py")
)["composed"]
_MARK: Final = "ACTION-IDS "
_DEPTH: Final = 8
FAILS: Final = "FAILS"
SILENT: Final = "SILENT"
LOOK: Final = "LOOK"
UNJUDGED: Final = "not judged"
_STR_ONLY: Final = frozenset(
    {
        "split",
        "rsplit",
        "partition",
        "rpartition",
        "strip",
        "lstrip",
        "rstrip",
        "lower",
        "upper",
        "startswith",
        "endswith",
        "replace",
        "encode",
        "isdigit",
        "casefold",
    }
)
_TEXT_ONLY: Final = frozenset({"str", "str | None", "<class 'str'>"})
_UUID_ONLY: Final = frozenset({"hex", "int", "version", "bytes", "urn"})
#: Built in calls that take either.
_EITHER: Final = frozenset(
    {"str", "repr", "format", "hash", "isinstance", "print", "bool", "type"}
)
_COLLECTIONS: Final = frozenset({"list", "tuple", "set", "frozenset", "sorted"})


class Judge:
    """One function's use of the name that holds the id, and what it calls."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.found: set[tuple[str, str, str]] = set()
        self.seen: set[tuple[Any, str, str]] = set()
        self.trees: dict[str, ast.Module] = {}

    def say(self, kind: str, path: str, node: ast.AST | None, what: str) -> None:
        shown = Path(path).resolve()
        if shown.is_relative_to(self.root):
            path = str(shown.relative_to(self.root))
        # no line numbers: a base's findings must match after lines move
        text = " ".join(ast.unparse(node).split())[:70] if node is not None else ""
        self.found.add((kind, path, f"{what}: {text}" if text else what))

    def node_of(self, function: Any) -> ast.AST | None:
        code = function.__code__
        path = code.co_filename
        if path not in self.trees:
            try:
                self.trees[path] = ast.parse(Path(path).read_text(encoding="utf-8"))
            except (OSError, SyntaxError):
                return None
        names = code.co_varnames[: code.co_argcount + code.co_kwonlyargcount]
        for node in ast.walk(self.trees[path]):
            if not isinstance(
                node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
            ):
                continue
            lines = [node.lineno]
            lines += [d.lineno for d in getattr(node, "decorator_list", [])]
            if code.co_firstlineno not in lines:
                continue
            args = node.args
            said = (*args.posonlyargs, *args.args, *args.kwonlyargs)
            if tuple(a.arg for a in said) == names:
                return node
        return None

    def function(self, function: Any, name: str, kind: str, depth: int = 0) -> None:
        """``name`` of ``function`` holds the id, as ``kind``: UUID or str."""
        key = (function, name, kind)
        if key in self.seen:
            return
        self.seen.add(key)
        node = self.node_of(function)
        path = function.__code__.co_filename
        if node is None:
            self.say(UNJUDGED, path, None, f"no source for {function.__qualname__}")
            return
        _Uses(self, function, node, {name: kind}, depth).read()


class _Uses:
    def __init__(
        self,
        judge: Judge,
        function: Any,
        node: ast.AST,
        held: dict[str, str],
        depth: int,
    ) -> None:
        self.judge = judge
        self.function = function
        self.node = node
        self.held = held
        self.depth = depth
        self.path = function.__code__.co_filename
        self.space = function.__globals__
        self.imports: dict[str, tuple[str, str]] = {}
        for child in ast.walk(node):
            if isinstance(child, ast.ImportFrom) and child.module:
                for alias in child.names:
                    said = (child.module, alias.name)
                    self.imports[alias.asname or alias.name] = said

    def kind(self, node: ast.AST | None) -> str | None:
        """``UUID`` or ``str`` when ``node`` is the id in that form."""
        if isinstance(node, ast.Name):
            return self.held.get(node.id)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            return self.held.get(f"{node.value.id}.{node.attr}")
        if isinstance(node, ast.Call) and len(node.args) == 1:
            if self.kind(node.args[0]) is None:
                return None
            name = _named(node.func)
            return {"str": "str", "UUID": "UUID"}.get(name)
        if isinstance(node, ast.JoinedStr) and len(node.values) == 1:
            part = node.values[0]
            if isinstance(part, ast.FormattedValue) and self.kind(part.value):
                return "str"
        return None

    def say(self, what: str, node: ast.AST, why: str) -> None:
        where = f"{why} (in {self.function.__name__})"
        self.judge.say(what, self.path, node, where)

    def read(self) -> None:
        # names given the id keep its type, however they are written
        for child in ast.walk(self.node):
            if isinstance(child, ast.Assign) and len(child.targets) == 1:
                target = child.targets[0]
                if isinstance(target, ast.Name):
                    found = self.kind(child.value)
                    if found:
                        self.held[target.id] = found
        for child in ast.walk(self.node):
            if isinstance(child, ast.Call):
                self.call(child)
            elif isinstance(child, ast.Compare):
                self.compare(child)
            elif isinstance(child, ast.Subscript):
                if self.kind(child.value) == "UUID":
                    self.say(FAILS, child, "a UUID is cut like text")
                elif self.kind(child.slice):
                    self.say(LOOK, child, f"a key, as {self.kind(child.slice)}")
            elif isinstance(child, ast.BinOp) and isinstance(child.op, ast.Add):
                if "UUID" in (self.kind(child.left), self.kind(child.right)):
                    self.say(FAILS, child, "a UUID is added to")

    def compare(self, node: ast.Compare) -> None:
        sides = (node.left, *node.comparators)
        for op, left, right in zip(node.ops, sides, sides[1:], strict=False):
            if isinstance(op, ast.In | ast.NotIn):
                kind = self.kind(left)
                if kind:
                    self.say(LOOK, node, f"looked for among values, as {kind}")
                elif self.kind(right) == "UUID":
                    self.say(FAILS, node, "a UUID is searched like text")
                continue
            if not isinstance(op, ast.Eq | ast.NotEq):
                continue
            for one, other in ((left, right), (right, left)):
                kind = self.kind(one)
                if kind and not self.kind(other):
                    self.equal(node, kind, other)

    def equal(self, node: ast.Compare, kind: str, other: ast.expr) -> None:
        text = isinstance(other, ast.JoinedStr) or (
            isinstance(other, ast.Constant) and isinstance(other.value, str)
        )
        if isinstance(other, ast.Call) and _named(other.func) == "str":
            text = True
        if text:
            if kind == "UUID":
                self.say(SILENT, node, "a UUID is compared with text")
            return
        column = self.column(other)
        if column is not None:
            wanted = _python_type(column)
            if wanted is str and kind == "UUID":
                self.say(FAILS, node, "a text column is asked for a UUID")
            return  # the database reads a UUID column's text
        if isinstance(other, ast.Call) and _named(other.func) == "UUID":
            if kind == "str":
                self.say(SILENT, node, "text is compared with a UUID")
            return
        if isinstance(other, ast.Constant):
            return
        self.say(LOOK, node, f"compared, as {kind}")

    def column(self, node: ast.expr) -> Any:
        """``Model.column`` of a mapped class this module names."""
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = self.lookup(node.value.id)
            if inspect.isclass(owner):
                return getattr(owner, node.attr, None)
        return None

    def lookup(self, name: str) -> Any:
        if name in self.imports:
            module, attribute = self.imports[name]
            try:
                return getattr(importlib.import_module(module), attribute, None)
            except ImportError:
                return None
        code = self.function.__code__
        if name in code.co_freevars:  # what a factory closed over
            cell = self.function.__closure__[code.co_freevars.index(name)]
            try:
                return cell.cell_contents
            except ValueError:
                return None
        return self.space.get(name, getattr(builtins, name, None))

    def targets(self, node: ast.expr) -> list[Any]:
        """What ``node`` names: a function, or each entry of a table filled
        while the app loaded. A call that hands one out isn't made here."""
        if isinstance(node, ast.Name):
            return [self.lookup(node.id)]
        if isinstance(node, ast.Attribute):
            return [
                getattr(owner, node.attr, None)
                for owner in self.targets(node.value)
                if owner is not None
            ] or [None]
        if not isinstance(node, ast.Subscript):
            return [None]
        out: list[Any] = []
        for table in self.targets(node.value):
            if isinstance(table, dict):
                values = list(table.values())
            elif isinstance(table, list | tuple):
                values = list(table)
            else:
                return [None]
            index = node.slice
            if isinstance(index, ast.Constant):
                try:
                    values = [table[index.value]]
                except (KeyError, IndexError, TypeError):
                    return [None]
            out.extend(values)
        return out or [None]

    def call(self, node: ast.Call) -> None:
        func = node.func
        name = _named(func)
        if isinstance(func, ast.Attribute) and self.kind(func.value):
            kind = self.kind(func.value)
            if kind == "UUID" and func.attr in _STR_ONLY:
                self.say(FAILS, node, "text's method on a UUID")
            if kind == "str" and func.attr in _UUID_ONLY:
                self.say(FAILS, node, "a UUID's method on text")
            return
        given = [
            (index, keyword, self.kind(value))
            for index, keyword, value in (
                *((i, None, a) for i, a in enumerate(node.args)),
                *((None, k.arg, k.value) for k in node.keywords),
            )
        ]
        given = [g for g in given if g[2]]
        if not given:
            return
        if name == "UUID":
            if given[0][2] == "UUID":
                self.say(FAILS, node, "a UUID is made into a UUID again")
            return
        if name in _EITHER or name in _COLLECTIONS:
            return
        if name in ("len", "int"):
            if given[0][2] == "UUID":
                self.say(FAILS, node, f"{name}() of a UUID")
            return
        if isinstance(func, ast.Attribute):
            if func.attr == "get" and given[0][0] == 0 and len(node.args) <= 2:
                base = ast.unparse(func.value)
                if not base.endswith(("db", "session")):
                    self.say(LOOK, node, f"a key, as {given[0][2]}")
                    return
        self.follow(node, given)

    def follow(
        self, node: ast.Call, given: list[tuple[int | None, str | None, str]]
    ) -> None:
        func = node.func
        # the database takes either
        if isinstance(func, ast.Attribute):
            base = ast.unparse(func.value)
            if base.endswith(("db", "session")):
                return
        for target in self.targets(func):
            self.one(node, target, given)

    def one(
        self,
        node: ast.Call,
        target: Any,
        given: list[tuple[int | None, str | None, str]],
    ) -> None:
        if inspect.isclass(target):
            # a record keeps what it is given: text kept from a UUID is looked at
            for _, keyword, kind in given:
                column = getattr(target, keyword, None) if keyword else None
                if kind == "UUID" and _python_type(column) is str:
                    self.say(LOOK, node, "a UUID stored in a text column")
            return
        bound: list[Any] = []
        if isinstance(target, functools.partial):
            bound, target = list(target.args), target.func
        offset = len(bound) + (1 if inspect.ismethod(target) else 0)
        target = _plain(target)
        called = ast.unparse(node.func)[:40]
        if target is None or not self.ours(target) or self.depth >= _DEPTH:
            self.say(UNJUDGED, node, f"handed to {called}")
            return
        try:
            signature = inspect.signature(target)
        except (TypeError, ValueError):
            self.say(UNJUDGED, node, "handed to what has no signature")
            return
        positional = list(signature.parameters)
        for index, keyword, kind in given:
            if keyword is None:
                if index is None or index + offset >= len(positional):
                    self.say(UNJUDGED, node, "handed to *args")
                    continue
                keyword = positional[index + offset]
            if keyword not in signature.parameters:
                self.say(UNJUDGED, node, "handed to **kwargs")
                continue
            said = str(signature.parameters[keyword].annotation).strip("'\"")
            if kind == "UUID" and said in _TEXT_ONLY and keyword != "record_id":
                self.say(LOOK, node, f"a UUID handed to {keyword}, which is text")
            self.judge.function(target, keyword, kind, self.depth + 1)

    def ours(self, target: Any) -> bool:
        path = Path(target.__code__.co_filename).resolve()
        return path.is_relative_to(self.judge.root)


def _named(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def _python_type(column: Any) -> type | None:
    try:
        return column.type.python_type
    except (AttributeError, NotImplementedError):
        return None


def _plain(target: Any) -> Any:
    """The function behind a bound method or a wrapper."""
    if target is None:
        return None
    target = getattr(target, "__func__", target)
    target = inspect.unwrap(target)
    return target if inspect.isfunction(target) else None


def handed() -> Iterator[tuple[str, Callable[..., Any], str, str]]:
    """``(road, function, the parameter that gets the id, its type)`` of every
    declaration the loaded app holds."""
    from dotmac_kernel import record_actions, record_kind, suggestions

    def at(road: str, function: Any, index: int, kind: str) -> Iterator[Any]:
        base, taken = function, []
        if isinstance(function, functools.partial):
            base = function.func
        try:
            taken = list(inspect.signature(function).parameters)
        except (TypeError, ValueError):
            pass
        plain = _plain(base)
        if plain is None or len(taken) <= index:
            yield road, base, "", kind
            return
        yield road, plain, taken[index], kind

    for item in gc.get_objects():
        if isinstance(item, record_kind._Action):
            said, key = item.said, item.key_type.__name__
            if said.spec.get("on") != "list":
                yield from at("action", said.run, 1, key)
            for road, function in (("now", said.now), ("covers", said.covers)):
                if function:
                    yield from at(road, function, 1, key)
            if said.shows:
                yield from at("shows", said.shows, 1, "str")
            for road in ("works_out", "first"):
                if said.spec.get(road):
                    yield from at(road, said.spec[road], 1, "str")
        elif isinstance(item, record_kind._ChangeForm):
            key = item.key_type.__name__
            yield from at("change", item.said.run, 1, key)
            if item.said.now:
                yield from at("change now", item.said.now, 1, key)
        elif isinstance(item, record_actions.Step) and item.also:
            yield from at("step also", item.also, 2, "UUID")
        elif isinstance(item, suggestions.Suggested):
            yield from at("suggested", item.of, 1, "UUID")
    for own in list(record_actions._OWN.values()):
        for road, function in (
            ("own command", own.run),
            ("own why not", own.why_not),
            ("own first", own.first),
        ):
            if function:
                yield from at(road, function, 1, "UUID")
    for function in list(record_actions._CHECKS.values()):
        yield from at("record check", function, 1, "UUID")


def _one_app(root: Path, name: str) -> None:
    from questions_build import _load

    _load(name)
    judge = Judge(root)
    judged: set[str] = set()
    for road, function, parameter, kind in list(handed()):
        said = f"{function.__module__}.{getattr(function, '__qualname__', '?')}"
        # the kernel's own wrappers convert; what they wrap is listed itself
        if kind not in ("UUID", "str"):
            continue
        if not parameter or not hasattr(function, "__code__"):
            judge.say(UNJUDGED, said, None, f"{road}: not a function that is read")
            continue
        judged.add(f"{road} {said}")
        judge.function(function, parameter, kind)
    print(_MARK + json.dumps({"found": sorted(judge.found), "judged": sorted(judged)}))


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
        for app in _composed("main", root)
    ]
    found: set[tuple[str, str, str]] = set()
    judged: set[str] = set()
    failed = []
    for app, process in running:
        out, err = process.communicate()
        line = next((x for x in out.splitlines() if x.startswith(_MARK)), "")
        if process.returncode or not line:
            failed.append(f"{app}: " + "\n".join(err.splitlines()[-12:]))
            continue
        said = json.loads(line[len(_MARK) :])
        found.update((a, b, c) for a, b, c in said["found"])
        judged.update(said["judged"])
    if failed or not judged:
        raise RuntimeError("\n".join(failed) or "no function with an id was found")
    counts = Counter(kind for kind, _, _ in found)
    lines = [
        f"{kind}: {path}: {what}"
        for kind, path, what in sorted(found)
        if kind in (LOOK, UNJUDGED)
    ]
    lines.append(
        f"functions handed an id: {len(judged)}; to look at: {counts[LOOK]}; "
        f"not judged: {counts[UNJUDGED]}"
    )
    wrong = sorted(
        f"{kind} {path}: {what}"
        for kind, path, what in found
        if kind in (FAILS, SILENT)
    )
    return wrong, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--app")
    parser.add_argument("--base", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.app:
        _one_app(root, args.app)
        return 0
    try:
        base = None
        if args.base is not None:
            base = args.base.read_text(encoding="utf-8").splitlines()
        found, said = check(root)
        if args.out is not None:
            args.out.write_text("".join(f"{line}\n" for line in found), "utf-8")
    except (RuntimeError, OSError) as fault:
        print(f"action ids: NOT checked: {fault}")
        return 2
    shown = found
    if base is not None:
        shown = sorted((Counter(found) - Counter(base)).elements())
    for line in said:
        print(line)
    for line in shown:
        print(line)
    counted = f"{len(found)}" if base is None else f"{len(found)}, new {len(shown)}"
    print(f"action ids of the wrong type: {counted}")
    return 1 if shown else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

#!/usr/bin/env python3
"""An opening answers every question of its button, on every return path.

The kernel refuses a ``now=`` that leaves a question out, or answers what is no
question (``record_kind._opening``). The version of a record asks every
opening, so one such answer fails the list and the page of the whole kind as
soon as one record is there (D-1953, D-1954), and nothing says so before.

It reads names only. It does not see an opening that refuses or only raises,
one that locks, a wrong value, a key taken out by ``del`` or under another
name, ``covers=``, or a module no app composes.

Each app is loaded in its own process, as ``questions_build.py`` does. The
functions and their questions are taken from the loaded objects; what a
function answers is read from its source, on every ``return``, into the
functions it calls. ``FAILS``: found. ``not judged``: the source doesn't say
the names; counted and listed, to be read by hand.

Only ``now=`` obeys the rule: of a record action (bulk ones and a kind's steps
among them) and of a change form. ``covers=`` answers what it likes, a list
form's own ``initial`` is cut to its fields, and a preview answers no question.

    python scripts/openings.py [root] [--base FILE] [--out FILE]

Exit 0: none (none new). 1: some. 2: the check didn't complete.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import functools
import gc
import importlib
import json
import os
import secrets
import subprocess
import sys
import traceback
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from action_ids import APPS, ROOT, Judge, _plain

_MARK: Final = "OPENINGS "
_DEPTH: Final = 6
FAILS: Final = "FAILS"
UNJUDGED: Final = "not judged"


@dataclass(frozen=True)
class Shape:
    """The names a mapping surely has, those it may have, and whether it may
    have others the source doesn't name."""

    must: frozenset[str] = frozenset()
    may: frozenset[str] = frozenset()
    open: bool = False

    def over(self, other: Shape) -> Shape:
        """This mapping with ``other`` written over it."""
        return Shape(
            self.must | other.must, self.may | other.may, self.open or other.open
        )

    def either(self, other: Shape) -> Shape:
        """One or the other, which the source doesn't say."""
        return Shape(
            self.must & other.must, self.may | other.may, self.open or other.open
        )


UNKNOWN: Final = Shape(open=True)


def _named(keys: Any) -> Shape:
    names = frozenset(keys)
    return Shape(names, names)


class Reader:
    """What one function answers: ``(shape, the return)`` of every path."""

    def __init__(self, judge: Judge, function: Any, depth: int = 0) -> None:
        self.judge = judge
        self.function = function
        self.depth = depth
        self.found: list[tuple[Shape, str]] = []
        self.imports: dict[str, tuple[str, str]] = {}

    def read(self) -> list[tuple[Shape, str]]:
        node: Any = self.judge.node_of(self.function)
        if node is None:
            return [(UNKNOWN, "no source")]
        for child in ast.walk(node):
            if isinstance(child, ast.ImportFrom) and child.module:
                for alias in child.names:
                    said = (child.module, alias.name)
                    self.imports[alias.asname or alias.name] = said
        if isinstance(node, ast.Lambda):
            return [(self.shape(node.body, {}), _short(node.body))]
        if self.block(node.body, {}) is not None:
            self.found.append((Shape(), "falls off its end: answers nothing"))
        return self.found

    # -- values the source names -------------------------------------------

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
        return self.function.__globals__.get(name, getattr(builtins, name, None))

    def value(self, node: ast.expr) -> Any:
        """The value of a constant, a name, or a tuple of them; else ``None``."""
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return self.lookup(node.id)
        if isinstance(node, ast.Attribute):
            owner = self.value(node.value)
            return None if owner is None else getattr(owner, node.attr, None)
        if isinstance(node, ast.Tuple | ast.List | ast.Set):
            return [self.value(item) for item in node.elts]
        return None

    def names(self, node: ast.expr) -> list[str] | None:
        found = self.value(node)
        if isinstance(found, tuple | list | set | frozenset | dict):
            if all(isinstance(item, str) for item in found):
                return list(found)
        return None

    def key(self, node: ast.expr) -> Shape:
        found = self.value(node)
        return _named((found,)) if isinstance(found, str) else UNKNOWN

    # -- mappings ------------------------------------------------------------

    def shape(self, node: ast.expr | None, env: Mapping[str, Shape]) -> Shape:
        if isinstance(node, ast.Dict):
            out = Shape()
            for key, value in zip(node.keys, node.values, strict=True):
                part = self.shape(value, env) if key is None else self.key(key)
                out = out.over(part)
            return out
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            found = self.lookup(node.id)
            if isinstance(found, dict) and all(isinstance(k, str) for k in found):
                return _named(found)
            return UNKNOWN
        if isinstance(node, ast.IfExp):
            return self.shape(node.body, env).either(self.shape(node.orelse, env))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self.shape(node.left, env).over(self.shape(node.right, env))
        if isinstance(node, ast.DictComp):
            one = node.generators[0]
            if (
                len(node.generators) == 1
                and not one.ifs
                and isinstance(one.target, ast.Name)
                and isinstance(node.key, ast.Name)
                and node.key.id == one.target.id
            ):
                named = self.names(one.iter)
                if named is not None:
                    return _named(named)
            return UNKNOWN
        if isinstance(node, ast.Call):
            return self.call(node, env)
        if isinstance(node, ast.Constant) and node.value is None:
            return Shape()  # no mapping at all: every question is left out
        return UNKNOWN

    def call(self, node: ast.Call, env: Mapping[str, Shape]) -> Shape:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "fromkeys" and node.args:
            named = self.names(node.args[0])
            return UNKNOWN if named is None else _named(named)
        if isinstance(func, ast.Name) and func.id in ("dict", "MappingProxyType"):
            out = self.shape(node.args[0], env) if node.args else Shape()
            for word in node.keywords:
                part = (
                    self.shape(word.value, env)
                    if word.arg is None
                    else _named((word.arg,))
                )
                out = out.over(part)
            return out
        target = _plain(self.value(func))
        if target is None or self.depth >= _DEPTH or not self.ours(target):
            return UNKNOWN
        found = Reader(self.judge, target, self.depth + 1).read()
        if not found:  # only raises
            return UNKNOWN
        return functools.reduce(Shape.either, (shape for shape, _ in found))

    def ours(self, target: Any) -> bool:
        path = Path(target.__code__.co_filename).resolve()
        return path.is_relative_to(self.judge.root)

    # -- statements ------------------------------------------------------------

    def block(
        self, body: list[ast.stmt], env: dict[str, Shape]
    ) -> dict[str, Shape] | None:
        """``env`` after ``body``; ``None`` where no path goes on."""
        for node in body:
            if isinstance(node, ast.Return):
                self.found.append((self.shape(node.value, env), _short(node)))
                return None
            if isinstance(node, ast.Raise):
                return None
            if isinstance(node, ast.Assign | ast.AnnAssign):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for target in targets:
                    self.assign(target, node.value, env)
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                if node.target.id in env:
                    env[node.target.id] = env[node.target.id].over(
                        self.shape(node.value, env)
                    )
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                self.grow(node.value, env)
            elif isinstance(node, ast.If):
                after = _merged(
                    self.block(node.body, dict(env)),
                    self.block(node.orelse, dict(env)),
                )
                if after is None:
                    return None
                env = after
            elif isinstance(node, ast.For | ast.While):
                looped = self.block(node.body, dict(env))
                env = _merged(env, looped) or env
                if node.orelse:
                    env = self.block(node.orelse, env) or env
            elif isinstance(node, ast.With):
                after = self.block(node.body, env)
                if after is None:
                    return None
                env = after
            elif isinstance(node, ast.Try):
                tried = self.block([*node.body, *node.orelse], dict(env))
                for handler in node.handlers:
                    tried = _merged(tried, self.block(handler.body, dict(env)))
                if node.finalbody:
                    tried = self.block(node.finalbody, tried or dict(env))
                if tried is None:
                    return None
                env = tried
            elif isinstance(node, ast.Match):
                after = dict(env)  # no case taken
                for case in node.cases:
                    after = _merged(after, self.block(case.body, dict(env))) or after
                env = after
        return env

    def assign(
        self, target: ast.expr, value: ast.expr | None, env: dict[str, Shape]
    ) -> None:
        if value is None:
            return
        if isinstance(target, ast.Name):
            env[target.id] = self.shape(value, env)
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            name = target.value.id
            if name in env:
                env[name] = env[name].over(self.key(target.slice))

    def grow(self, node: ast.Call, env: dict[str, Shape]) -> None:
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
            return
        name = func.value.id
        if name not in env:
            return
        if func.attr == "update":
            for given in node.args:
                env[name] = env[name].over(self.shape(given, env))
            for word in node.keywords:
                env[name] = env[name].over(_named((word.arg,)) if word.arg else UNKNOWN)
        elif func.attr in ("pop", "popitem", "clear"):
            env[name] = Shape(may=env[name].may, open=True)


def _merged(
    one: dict[str, Shape] | None, other: dict[str, Shape] | None
) -> dict[str, Shape] | None:
    if one is None or other is None:
        return one if other is None else other
    return {name: one[name].either(other[name]) for name in one.keys() & other.keys()}


def _short(node: ast.AST) -> str:
    return " ".join(ast.unparse(node).split())[:70]


def openings() -> Iterator[tuple[str, Any, tuple[str, ...]]]:
    """``(button, now=, its questions)`` of everything the loaded app holds."""
    from dotmac_kernel import record_kind

    for item in gc.get_objects():
        if isinstance(item, record_kind._Action):
            said, label = item.said, item.said.label
            button = f"{label.message_id} ({said.code})"
        elif isinstance(item, record_kind._ChangeForm):
            said, button = item.said, f"{item.data.code} (change)"
        else:
            continue
        if said.now is not None:
            yield button, said.now, tuple(a.name for a in said.ask)


def _step(function: Any) -> Mapping[str, Any] | None:
    """What a kind's step closed over: ``doctype_resource._start_of`` answers
    every name it was given, and the fields and settings it starts them with."""
    if function.__qualname__ != "_start_of.<locals>.now":
        return None
    cells = zip(function.__code__.co_freevars, function.__closure__, strict=True)
    return {name: cell.cell_contents for name, cell in cells}


def judge_one(
    judge: Judge, button: str, now: Any, questions: tuple[str, ...]
) -> list[tuple[str, str, str]]:
    target = now.func if isinstance(now, functools.partial) else now
    function = _plain(target)
    if function is None:
        said = f"{getattr(target, '__module__', '?')}.{type(target).__name__}"
        return [(UNJUDGED, said, f"{button}: not a function that is read")]
    said = f"{function.__module__}.{function.__qualname__} {button}"
    closed = _step(function)
    if closed is not None:
        out = []
        if stray := sorted(set(closed["start"]) - set(closed["names"])):
            out.append((FAILS, said, f"starts {stray}, which is not a question"))
        if lost := sorted(set(questions) - set(closed["names"])):
            out.append((FAILS, said, f"leaves out {lost}"))
        return out
    out = []
    asked = frozenset(questions)
    for shape, where in Reader(judge, function).read():
        if stray := sorted(shape.may - asked):
            out.append((FAILS, said, f"{where}: answers {stray}, no question"))
        lost = sorted(asked - shape.must)
        if shape.open:
            out.append((UNJUDGED, said, f"{where}: names not said by the source"))
        elif lost:
            out.append((FAILS, said, f"{where}: leaves out {lost}"))
    return out


def _one_app(root: Path, name: str) -> None:
    from questions_build import _load

    _load(name)
    judge = Judge(root)
    found: set[tuple[str, str, str]] = set()
    judged: set[str] = set()
    for button, now, questions in list(openings()):
        judged.add(button)
        found.update(judge_one(judge, button, now, questions))
    print(_MARK + json.dumps({"found": sorted(found), "judged": sorted(judged)}))


def check(root: Path) -> tuple[list[str], list[str]]:
    """``(findings, what to say)``; raises when an app wasn't judged."""
    paths = [
        str(root),
        str(root / "scripts"),
        *(str(p) for p in sorted((root / "packages").glob("*/src"))),
    ]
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
    me = str(Path(__file__).resolve())
    running = [
        (
            app,
            subprocess.Popen(
                [sys.executable, me, str(root), "--app", app],
                env=env,
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ),
        )
        for app in APPS
    ]
    found: set[tuple[str, str, str]] = set()
    judged: set[str] = set()
    failed = []
    for app, process in running:
        out, err = process.communicate()
        line = next((x for x in out.splitlines() if x.startswith(_MARK)), "")
        if process.returncode or not line:
            failed.append(f"{app}: " + "\n".join((out + err).splitlines()[-12:]))
            continue
        said = json.loads(line[len(_MARK) :])
        found.update((a, b, c) for a, b, c in said["found"])
        judged.update(said["judged"])
    if failed or not judged:
        raise RuntimeError("\n".join(failed) or "no opening was found")
    counts = Counter(kind for kind, _, _ in found)
    lines = [
        f"{kind}: {path}: {what}"
        for kind, path, what in sorted(found)
        if kind == UNJUDGED
    ]
    lines.append(f"buttons that open: {len(judged)}; not judged: {counts[UNJUDGED]}")
    wrong = sorted(
        f"{kind} {path}: {what}" for kind, path, what in found if kind == FAILS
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
        try:
            _one_app(root, args.app)
        except Exception:  # said on stdout: loading an app may take stderr
            print(traceback.format_exc())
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
        print(f"openings: NOT checked: {fault}")
        return 2
    shown = found
    if base is not None:
        shown = sorted((Counter(found) - Counter(base)).elements())
    for line in said:
        print(line)
    for line in shown:
        print(line)
    counted = f"{len(found)}" if base is None else f"{len(found)}, new {len(shown)}"
    print(f"openings that leave a question out or answer none: {counted}")
    return 1 if shown else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

#!/usr/bin/env python3
# script-kind: developer-check
"""Every program that can write a line of history says which application it is.

The kernel refuses a line without an application, and then everything the
program did is rolled back (D-2540). The web start says it for itself; a command
of its own has to. Read here, from the source alone: every file of
``packages/*/src`` and ``app`` with an ``if __name__ == "__main__"``, every
``__main__.py``, every console script and ``alembic/env.py``. From where such a
program starts, the functions it names are followed through the imports. One
that comes to a line of history and never to ``install_host_application`` is a
finding, with the way to the line. The cure is
``dotmac_kernel.app_factory.prepare_command``; a program with a start of its own
calls ``source_applications.declare_application``.

    python scripts/command_application.py [root]          the findings
    python scripts/command_application.py [root] --all    and every program

Exit 0: none. 1: some. 2: nothing could be judged. There is no list of
exceptions. Not followed: a method called on an object, what a module registers
when it is imported, and a program given as text. Not judged: that the name is
said before the line is written.
"""

from __future__ import annotations

import argparse
import ast
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]

Place = tuple[str, str]  # module, name in it
#: Where every line of history comes by, and what a recorded session begins with.
HISTORY: Final[frozenset[Place]] = frozenset(
    {
        ("dotmac_kernel.audit", "resolve_event_attribution"),
        ("dotmac_kernel.audit_record", "set_audit_actor"),
        ("dotmac_kernel.audit_record", "_migration_lines"),
    }
)
SAID: Final[Place] = (
    "dotmac_kernel.source_applications",
    "install_host_application",
)
_START: Final = "<start>"
_UPGRADE: Final = "alembic.env"
_MAKING: Final = frozenset({"__init__", "__new__", "__post_init__"})
_Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


@dataclass
class _Module:
    name: str
    package: str
    defined: dict[str, list[ast.AST]] = field(default_factory=dict)
    imported: dict[str, Place] = field(default_factory=dict)


@dataclass(frozen=True)
class Program:
    start: Place
    #: The way to a line of history; empty when there is none.
    way: tuple[Place, ...]
    says: bool

    @property
    def wrong(self) -> bool:
        return bool(self.way) and not self.says

    def __str__(self) -> str:
        name = self.start[0] + ("" if self.start[1] == _START else f":{self.start[1]}")
        if not self.way:
            return f"{name}: writes no history"
        if self.says:
            return f"{name}: says which application it is"
        way = " > ".join(".".join(place) for place in self.way[1:])
        return f"{name}: writes history and never says which application it is ({way})"


def _imports(tree: ast.AST, package: str) -> dict[str, Place]:
    """What each imported name stands for; a module is ``(module, "")``."""
    found: dict[str, Place] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    found[alias.asname] = (alias.name, "")
                else:
                    top = alias.name.split(".")[0]
                    found[top] = (top, "")
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - node.level + 1]
                base = ".".join([*parts, *([base] if base else [])])
            for alias in node.names:
                found[alias.asname or alias.name] = (base, alias.name)
    return found


def _runs(node: ast.AST) -> Iterator[ast.AST]:
    """What runs when this is used: no annotation, no decorator (they ran when
    the file was loaded)."""
    skipped = {"annotation", "returns", "decorator_list"}
    yield node
    if isinstance(node, ast.ClassDef):  # called: what making one runs
        for part in node.body:
            if isinstance(part, ast.FunctionDef) and part.name in _MAKING:
                yield from _runs(part)
        return
    for name, value in ast.iter_fields(node):
        if name not in skipped:
            for part in value if isinstance(value, list) else [value]:
                if isinstance(part, ast.AST):
                    yield from _runs(part)


def _is_start(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
        and any(
            isinstance(said, ast.Constant) and said.value == "__main__"
            for said in node.test.comparators
        )
    )


class Tree:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.files: dict[str, Path] = {}
        for source in [*sorted(root.glob("packages/*/src")), root]:
            tops = [root / "app"] if source == root else sorted(source.iterdir())
            for top in tops:
                for path in sorted(top.rglob("*.py")):
                    parts = path.relative_to(source).with_suffix("").parts
                    name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
                    self.files[name] = path
        if (upgrade := root / "alembic/env.py").exists():
            self.files[_UPGRADE] = upgrade
        self._read: dict[str, _Module] = {}

    def module(self, name: str) -> _Module:
        if name not in self._read:
            path = self.files[name]
            whole = path.name == "__init__.py"
            tree = ast.parse(path.read_text(encoding="utf-8"))
            package = name if whole else name.rpartition(".")[0]
            made = _Module(name, package, imported=_imports(tree, package))
            for node in tree.body:
                if isinstance(node, _Definition):
                    made.defined.setdefault(node.name, []).append(node)
                elif isinstance(node, ast.Assign):
                    for target in node.targets:
                        # a made object is not opened: see the text above
                        if isinstance(target, ast.Name) and not isinstance(
                            node.value, ast.Call
                        ):
                            made.defined.setdefault(target.id, []).append(node.value)
                elif _is_start(node):
                    made.defined.setdefault(_START, []).append(node)
            if path.name == "__main__.py" or name == _UPGRADE:
                made.defined[_START] = list(tree.body)
            self._read[name] = made
        return self._read[name]

    def _place(self, place: Place) -> Place | None:
        """Where a name is written, through what is imported on the way."""
        seen: set[Place] = set()
        while place not in seen:
            seen.add(place)
            module, name = place
            if f"{module}.{name}" in self.files:
                return (f"{module}.{name}", "")
            if module not in self.files:
                return None
            if not name:
                return place
            held = self.module(module)
            if name in held.defined:
                return place
            if name not in held.imported:
                return None
            place = held.imported[name]
        return None

    def _named(self, node: ast.expr, held: _Module) -> Place | None:
        if isinstance(node, ast.Name):
            if node.id in held.defined:
                return (held.name, node.id)
            if node.id in held.imported:
                return self._place(held.imported[node.id])
        elif isinstance(node, ast.Attribute):
            base = self._named(node.value, held)
            if base is not None and not base[1]:
                return self._place((base[0], node.attr))
        return None

    def names(self, place: Place) -> set[Place]:
        """Everything of this tree that what stands at ``place`` names. A class
        counts where it is called."""
        held = self.module(place[0])
        nodes = [
            node
            for definition in held.defined.get(place[1], ())
            for node in _runs(definition)
        ]
        called = {id(node.func) for node in nodes if isinstance(node, ast.Call)}
        found = set()
        for node in nodes:
            if not isinstance(node, ast.Name | ast.Attribute):
                continue
            named = self._named(node, held)
            if named is None or not named[1] or named == place:
                continue
            there = self.module(named[0]).defined.get(named[1], ())
            if id(node) in called or not any(
                isinstance(one, ast.ClassDef) for one in there
            ):
                found.add(named)
        return found

    def starts(self) -> Iterator[Place]:
        if _UPGRADE in self.files:
            yield (_UPGRADE, _START)
        for name, path in self.files.items():
            if path.name == "__main__.py" or "__main__" in path.read_text("utf-8"):
                if _START in self.module(name).defined:
                    yield (name, _START)
        for project in sorted(self.root.glob("packages/*/pyproject.toml")):
            said = tomllib.loads(project.read_text(encoding="utf-8"))
            for scripts in (
                said.get("project", {}).get("scripts", {}),
                said.get("tool", {}).get("poetry", {}).get("scripts", {}),
            ):
                for target in scripts.values():
                    module, _, name = str(target).partition(":")
                    if module in self.files:
                        yield (module, name)


def programs(root: Path) -> list[Program]:
    tree = Tree(root)
    for module, name in (*sorted(HISTORY), SAID):
        if module not in tree.files or name not in tree.module(module).defined:
            raise LookupError(f"{module}.{name} is not in this tree")
    found = []
    for start in sorted(set(tree.starts())):
        came: dict[Place, Place | None] = {start: None}
        waiting = [start]
        for place in waiting:  # the nearest first, so the way shown is a short one
            for named in sorted(tree.names(place)):
                if named not in came:
                    came[named] = place
                    waiting.append(named)
        lines = [place for place in came if place in HISTORY]
        way: list[Place] = []
        at: Place | None = lines[0] if lines else None
        while at is not None:
            way.insert(0, at)
            at = came[at]
        found.append(Program(start, tuple(way), SAID in came))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--all", action="store_true", help="every program, too")
    args = parser.parse_args(argv)
    try:
        found = programs(args.root.resolve())
    except (LookupError, OSError, SyntaxError) as error:
        print(f"not judged: {error}", file=sys.stderr)
        return 2
    if not found:
        print("not judged: no program in this tree", file=sys.stderr)
        return 2
    wrong = [program for program in found if program.wrong]
    for program in found if args.all else wrong:
        print(program)
    print(f"programs: {len(found)}; without their application's name: {len(wrong)}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())

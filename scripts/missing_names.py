#!/usr/bin/env python3
"""A name read from an imported module of ours has to exist there.

``models.Document`` where ``models`` has no ``Document`` loads fine and fails
only when that line runs. For every import that binds one of our own modules
(``from . import models``, ``from dotmac_x import screens``,
``import dotmac_x.y as z``), each ``z.name`` read must be defined, imported or
assigned at the module's own level, or be one of its submodules. A module with
``__getattr__`` or a ``*`` import is not judged. There is no list of
exceptions.

    python scripts/missing_names.py [root]     every one, exit 1

Source is read; nothing is run.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
FOLDERS: Final = ("app", "tests", "scripts", "tools", "alembic")
_SCOPES: Final = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def modules(root: Path) -> dict[str, Path]:
    """Dotted name to file, for every module of this repository."""
    found: dict[str, Path] = {}
    bases = [(p, p) for p in sorted(root.glob("packages/*/src"))]
    for base, folder in [*bases, *((root, root / name) for name in FOLDERS)]:
        for path in sorted(folder.rglob("*.py")):
            parts = list(path.relative_to(base).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            found[".".join(parts)] = path
    return found


def _bound(body: list[ast.stmt]) -> Iterator[str]:
    """Every name a module's own level binds, inside its blocks too."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                yield alias.asname or alias.name.split(".")[0]
            continue
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                yield child.id
            elif isinstance(child, ast.stmt):
                yield from _bound([child])
            elif not isinstance(child, ast.expr):
                yield from _bound(getattr(child, "body", []))
            else:
                for name in ast.walk(child):
                    if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store):
                        yield name.id


class Repository:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.modules = modules(root)
        self._trees: dict[str, ast.Module] = {}
        self._names: dict[str, set[str] | None] = {}

    def tree(self, module: str) -> ast.Module:
        if module not in self._trees:
            path = self.modules[module]
            self._trees[module] = ast.parse(path.read_text(encoding="utf-8"))
        return self._trees[module]

    def names(self, module: str) -> set[str] | None:
        """What can be read from ``module``; None when it can't be judged."""
        if module not in self._names:
            tree = self.tree(module)
            found = set(_bound(tree.body))
            found |= {
                name
                for node in ast.walk(tree)
                if isinstance(node, ast.Global)
                for name in node.names
            }
            prefix = f"{module}."
            found |= {
                other[len(prefix) :].split(".")[0]
                for other in self.modules
                if other.startswith(prefix)
            }
            open_ended = "__getattr__" in found or "*" in found
            self._names[module] = None if open_ended else found
        return self._names[module]


def _imports(node: ast.AST, module: str, package: str) -> Iterator[tuple[str, str]]:
    """(local name, module) of an import statement that binds a module."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.asname:
                yield alias.asname, alias.name
    elif isinstance(node, ast.ImportFrom):
        source = node.module or ""
        if node.level:
            parts = package.split(".")
            parts = parts[: len(parts) - node.level + 1]
            source = ".".join([*parts, *([source] if source else [])])
        for alias in node.names:
            yield alias.asname or alias.name, f"{source}.{alias.name}"


def _own(scope: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a scope, not those of the functions inside it."""
    stack = list(ast.iter_child_nodes(scope))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, _SCOPES):
            stack.extend(ast.iter_child_nodes(node))


def _missing(
    repository: Repository,
    scope: ast.AST,
    module: str,
    package: str,
    outer: dict[str, str],
) -> Iterator[tuple[int, str, str]]:
    """(line, module, name) of every read in ``scope`` that isn't there."""
    nodes = list(_own(scope))
    here = dict(outer)
    taken: set[str] = set()
    if isinstance(scope, _SCOPES):
        args = scope.args
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs):
            taken.add(arg.arg)
        taken.update(a.arg for a in (args.vararg, args.kwarg) if a is not None)
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            taken.add(node.id)
    for name in taken:
        here.pop(name, None)
    for node in nodes:
        for local, target in _imports(node, module, package):
            if target in repository.modules and local not in taken:
                here[local] = target
    for node in nodes:
        if isinstance(node, _SCOPES):
            yield from _missing(repository, node, module, package, here)
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id in here
            and not node.attr.startswith("__")
        ):
            target = here[node.value.id]
            names = repository.names(target)
            if names is not None and node.attr not in names:
                yield node.lineno, target, node.attr


def findings(root: Path = ROOT) -> list[str]:
    repository = Repository(root)
    found = []
    for module, path in sorted(repository.modules.items()):
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        for line, target, name in sorted(
            _missing(repository, repository.tree(module), module, package, {})
        ):
            found.append(f"{path.relative_to(root)}:{line} {target} has no {name}")
    return found


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    found = findings(Path(arguments[0]).resolve() if arguments else ROOT)
    for line in found:
        print(line)
    print(f"names that aren't there: {len(found)}")
    return 1 if found else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

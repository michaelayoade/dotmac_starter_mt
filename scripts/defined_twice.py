#!/usr/bin/env python3
"""Refuse a function or class defined twice in one module or class body.

The second definition takes the name: every later call, and every earlier one
that runs later, reaches it, and the first is lost without a word. Ruff's F811
misses it when the name is used between the two. Allowed: typing overloads and
the further parts of a property (setter, deleter, and SQLAlchemy's expression
and comparator), and the throw-away name ``_``. There is no list of exceptions.

And refuse a new class of words that is ``str`` and ``Enum`` by hand: ``str()`` of
its member is "State.OPEN", not "open", so a comparison or a text made of it is
wrong without a word (D-2470). A ``StrEnum`` says its word. Tests are not read for
this: some prove what the kernel does with such a class.

    python scripts/defined_twice.py [root]              every one; exit 1 for a
                                                        name defined twice
    python scripts/defined_twice.py --base <rev> [root] and exit 1 for a class the
        revision hadn't. Exit 2: <rev> can't be read.

Source is read; nothing is run.
"""

from __future__ import annotations

import argparse
import ast
import io
import subprocess
import tarfile
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

ROOT: Final = Path(__file__).resolve().parents[1]
FOLDERS: Final = ("packages", "app", "tests", "scripts", "tools", "alembic")
#: Last part of a decorator that adds to a name instead of taking it.
ADDS: Final = frozenset(
    {"overload", "setter", "deleter", "getter", "expression", "comparator"}
)


def _adds(decorator: ast.expr) -> bool:
    if isinstance(decorator, ast.Call):
        decorator = decorator.func
    name = getattr(decorator, "attr", None) or getattr(decorator, "id", "")
    return str(name).rsplit(".", 1)[-1] in ADDS or str(name).endswith("comparator")


def in_body(
    body: Sequence[ast.stmt], within: str = ""
) -> Iterator[tuple[int, str, int]]:
    """(line, name, first line) of every second definition in ``body``."""
    seen: dict[str, int] = {}
    for node in body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(node, ast.ClassDef):
            yield from in_body(node.body, f"{within}{node.name}.")
        if node.name == "_" or any(_adds(d) for d in node.decorator_list):
            continue
        if node.name in seen:
            yield node.lineno, within + node.name, seen[node.name]
        seen[node.name] = node.lineno


def findings(root: Path = ROOT) -> list[str]:
    found = []
    for folder in FOLDERS:
        for path in sorted((root / folder).rglob("*.py")):
            if {".venv", "node_modules"} & set(path.parts):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            found += [
                f"{path.relative_to(root)}:{line} {name} is defined at {first} too"
                for line, name, first in in_body(tree.body)
            ]
    return found


def mixed_words(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """(line, name) of every class that is ``str`` and ``Enum`` by hand."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            bases = {ast.unparse(base).rsplit(".", 1)[-1] for base in node.bases}
            if {"str", "Enum"} <= bases:
                yield node.lineno, node.name


def mixed(root: Path = ROOT) -> dict[tuple[str, str], int]:
    """Its line, by file and name."""
    found = {}
    for folder in FOLDERS:
        for path in sorted((root / folder).rglob("*.py")):
            file = path.relative_to(root)
            if {".venv", "node_modules", "tests"} & set(file.parts):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            found |= {(str(file), name): line for line, name in mixed_words(tree)}
    return found


def mixed_at(root: Path, revision: str) -> dict[tuple[str, str], int]:
    packed = subprocess.run(
        ["git", "-C", str(root), "archive", "--format=tar", revision],
        check=True,
        capture_output=True,
    ).stdout
    with tempfile.TemporaryDirectory() as folder:
        with tarfile.open(fileobj=io.BytesIO(packed)) as archive:
            archive.extractall(folder, filter="data")
        return mixed(Path(folder))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="definitions that mislead")
    parser.add_argument("root", nargs="?", type=Path, default=ROOT)
    parser.add_argument("--base", help="refuse a class str and Enum it hadn't")
    said = parser.parse_args(argv)
    root = said.root.resolve()
    found, words = findings(root), mixed(root)
    shown = words
    if said.base:
        try:
            before = mixed_at(root, said.base)
        except (OSError, subprocess.CalledProcessError, tarfile.TarError):
            print(f"the base {said.base!r} can't be read")
            return 2
        shown = {at: line for at, line in words.items() if at not in before}
    for line in found:
        print(line)
    for (file, name), number in shown.items():
        print(f"{file}:{number} {name} is str and Enum: make it a StrEnum")
    print(f"names defined twice: {len(found)}")
    print(f"classes that are str and Enum: {len(words)}")
    return 1 if found or (said.base and shown) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

#!/usr/bin/env python3
"""Deletes that go around `crud.delete`, and so around what it refuses.

`docs/inventories/direct_deletes.txt` says of each one whether it may stay
(``may``) or the record must be closed instead (``close``). This reads the
source and lists what is new (in the code, not in the list) and what is gone.
It changes nothing. Exit code 1 when something is new.

A delete is named by its file, its function and what it removes, so a moved
line is not a new delete. ORM deletes are calls of ``.delete(row)`` on a
session; statements are calls of ``delete(Model)``.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LISTED = ROOT / "docs/inventories/direct_deletes.txt"
_SESSIONS = {"db", "session", "conn", "connection", "_db"}
#: The one road itself.
_OWN = ("packages/dotmac-kernel/src/dotmac_kernel/crud.py",)


def _last(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _removes(call: ast.Call) -> str:
    """What the call removes; "" where it is no delete."""
    func = call.func
    if not call.args or isinstance(call.args[0], ast.Constant):
        return ""
    if isinstance(func, ast.Name):
        found = func.id == "delete"
    elif isinstance(func, ast.Attribute) and func.attr == "delete":
        found = _last(func.value) in _SESSIONS | {"sa", "sqlalchemy"}
    else:
        return ""
    return ast.unparse(call.args[0]) if found else ""


def _walk(node: ast.AST, where: str) -> Iterator[tuple[str, str]]:
    for child in ast.iter_child_nodes(node):
        inside = where
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            inside = f"{where}.{child.name}" if where else child.name
        if isinstance(child, ast.Call) and (what := _removes(child)):
            yield where or "<module>", what
        yield from _walk(child, inside)


def found(root: Path = ROOT) -> set[str]:
    """Each delete in the source as ``file::function::what``."""
    result = set()
    for top in ("packages", "app", "scripts"):
        for path in sorted((root / top).rglob("*.py")):
            name = path.relative_to(root).as_posix()
            if {"versions", "tests", "testing"} & set(path.parts) or name in _OWN:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            result |= {f"{name}::{at}::{what}" for at, what in _walk(tree, "")}
    return result


def listed(path: Path = LISTED) -> dict[str, str]:
    """``file::function::what`` to its verdict."""
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            verdict, key = line.split(" | ")[:2]
            result[key] = verdict.strip()
    return result


def main() -> int:
    here, said = found(), listed()
    new, gone = sorted(here - set(said)), sorted(set(said) - here)
    for key in new:
        print(f"new delete, say 'may' or 'close' in {LISTED.name}: {key}")
    for key in gone:
        print(f"listed but gone: {key}")
    print(f"direct deletes: {len(here)}, new {len(new)}, gone {len(gone)}")
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())

"""A table marked never to go outward is read only by the module that declares
it: no other source imports its model or names the table. By reading, with no
list of exceptions."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _sources() -> list[Path]:
    found = [ROOT / "app", ROOT / "example_control"]
    found += sorted(ROOT.glob("packages/*/src"))
    return [path for top in found if top.is_dir() for path in top.rglob("*.py")]


def _home(path: Path) -> str:
    parts = path.relative_to(ROOT).parts
    return "/".join(parts[:2]) if parts[0] == "packages" else parts[0]


def _marked(tree: ast.Module) -> list[tuple[str, str]]:
    """``(model, table)`` of the classes here whose kind says ``never_out``."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        said = [
            word
            for call in ast.walk(node)
            if isinstance(call, ast.Call)
            for word in call.keywords
            if word.arg == "never_out"
        ]
        table = [
            line.value.value
            for line in node.body
            if isinstance(line, ast.Assign)
            and isinstance(line.value, ast.Constant)
            and any(getattr(t, "id", "") == "__tablename__" for t in line.targets)
        ]
        if said and table:
            found.append((node.name, table[0]))
    return found


def test_only_the_declaring_module_reads_a_marked_table() -> None:
    trees = {path: ast.parse(path.read_text()) for path in _sources()}
    marked = [
        (model, table, _home(path))
        for path, tree in trees.items()
        for model, table in _marked(tree)
    ]
    assert marked, "discipline cases carry the mark"
    faults = []
    for path, tree in trees.items():
        home = _home(path)
        imported = {
            name.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for name in node.names
        }
        said = [
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        for model, table, owner in marked:
            # a migration names its own tables; the owner reads what it declares
            if home == owner:
                continue
            if model in imported or any(table in text.split() for text in said):
                faults.append(f"{path.relative_to(ROOT)}: reads {table}")
    assert faults == []

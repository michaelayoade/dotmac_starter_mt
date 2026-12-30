"""The module's own shape: flush only, no sibling imports, no product words in
the shared engine."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import dotmac_workforce

ROOT = Path(dotmac_workforce.__file__).parent
GENERIC = (
    "engine.py",
    "assignment.py",
    "_store.py",
    "reads.py",
    "ports.py",
    "candidates.py",
    "contracts.py",
)


def _calls(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    return [
        n.func.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    ]


def test_no_commit_rollback_savepoint_or_connection() -> None:
    banned = {
        "commit",
        "rollback",
        "begin_nested",
        "begin",
        "connect",
        "connection",
        "get_bind_connection",
    }
    for path in ROOT.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        assert not banned & set(_calls(path)), path.name
        assert "create_engine" not in path.read_text(), path.name


def test_imports_only_kernel_sqlalchemy_and_itself() -> None:
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else (
                    [node.module]
                    if isinstance(node, ast.ImportFrom) and node.module
                    else []
                )
            )
            for name in names:
                assert not (
                    name.startswith("dotmac_")
                    and not name.startswith(("dotmac_workforce", "dotmac_kernel"))
                ), (path.name, name)
                assert name != "app" and not name.startswith("app."), path.name


def test_no_product_words_in_the_shared_rules() -> None:
    for name in GENERIC:
        text = (ROOT / name).read_text().lower()
        code = re.sub(r'""".*?"""', "", text, flags=re.S)
        for word in ("ticket", "project", "subscriber", "ncc"):
            assert word not in code, (name, word)


def test_conditions_py_imports_only_the_standard_library() -> None:
    import sys

    tree = ast.parse((ROOT / "conditions.py").read_text())
    for node in ast.walk(tree):
        names = (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
        for name in names:
            assert name.split(".")[0] in sys.stdlib_module_names, name

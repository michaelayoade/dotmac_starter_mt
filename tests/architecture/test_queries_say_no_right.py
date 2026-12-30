"""A module's queries for other modules ask no right, and each says so: the
caller asks it (access, A1). No exceptions."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"
SENTENCE = (
    "Asks no right: the caller asks it, and gives nothing of it to a page without."
)


def _returns_a_select(node: ast.FunctionDef) -> bool:
    return node.returns is not None and any(
        (isinstance(part, ast.Name) and part.id == "Select")
        or (isinstance(part, ast.Attribute) and part.attr == "Select")
        for part in ast.walk(node.returns)
    )


def _unsaid(source: str) -> list[str]:
    return [
        node.name
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
        and not node.name.startswith("_")
        and _returns_a_select(node)
        and SENTENCE not in " ".join((ast.get_docstring(node) or "").split())
    ]


def test_every_query_at_a_door_says_it_asks_no_right() -> None:
    found = [
        f"{path.relative_to(PACKAGES)}: {name}"
        for path in sorted(PACKAGES.glob("*/src/*/queries.py"))
        for name in _unsaid(path.read_text(encoding="utf-8"))
    ]
    assert not found


def test_a_query_without_the_sentence_is_found() -> None:
    planted = "def seen(tenant_id: int) -> Select[tuple[int]]:\n    return None\n"
    assert _unsaid(planted) == ["seen"]

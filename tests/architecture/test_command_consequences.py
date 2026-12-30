"""Which commands may follow another module's command without their own right.

A new pair is a widening of who may do something: it needs a reviewer, who
changes the list here."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"

#: (module's command, the commands that may follow it)
PINNED: dict[str, tuple[str, ...]] = {}


def _declared() -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for path in PACKAGES.glob("*/src/**/*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.keyword)
                and node.arg == "consequences"
                and isinstance(node.value, ast.Dict)
            ):
                found |= ast.literal_eval(node.value)
    return found


def test_the_pairs_are_the_reviewed_ones() -> None:
    assert _declared() == PINNED

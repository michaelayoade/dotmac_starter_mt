"""A function of a module's ``queries.py`` that returns a query asks no right,
and says so: whoever calls it asks the right (access A1).
"""

from __future__ import annotations

import ast
from pathlib import Path

_PACKAGES = Path(__file__).resolve().parents[2] / "packages"
_SENTENCE = (
    "Asks no right: the caller asks it, and gives nothing of it to a page without."
)


def test_a_query_that_is_handed_out_says_it_asks_no_right() -> None:
    silent, seen = [], 0
    for path in sorted(_PACKAGES.glob("*/src/*/queries.py")):
        for node in ast.parse(path.read_text()).body:
            if (
                not isinstance(node, ast.FunctionDef)
                or node.name.startswith("_")
                or node.returns is None
                or "Select" not in ast.unparse(node.returns)
            ):
                continue
            seen += 1
            if _SENTENCE not in " ".join((ast.get_docstring(node) or "").split()):
                silent.append(f"{path.parent.name}.{node.name}")
    assert seen
    assert silent == []

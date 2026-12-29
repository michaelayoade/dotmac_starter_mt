"""No file of subscriptions imports money at its top, but the few that only an
app that charges loads; so the module loads without money flows and billing.

Not run: testing is off."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path("packages/dotmac-subscriptions/src/dotmac_subscriptions")
#: Loaded only where subscriptions charges.
CHARGING = {"manifest.py"}


def _at_the_top(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            found.update(name.name.split(".")[0] for name in node.names)
    return found


def test_only_the_charging_files_import_money_at_the_top() -> None:
    money = {"dotmac_money_flows", "dotmac_billing"}
    found = {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if "migrations" not in path.parts and money & _at_the_top(path)
    }

    assert found <= CHARGING


def test_only_the_charging_composition_names_money_flows_anywhere() -> None:
    """Inside a function or for type checking counts too."""
    named = set()
    for path in SRC.rglob("*.py"):
        if "migrations" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            modules = []
            if isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            elif isinstance(node, ast.Import):
                modules = [name.name for name in node.names]
            if any(m.split(".")[0] == "dotmac_money_flows" for m in modules):
                named.add(path.relative_to(SRC).as_posix())

    assert named == {"manifest.py"}

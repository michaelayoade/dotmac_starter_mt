"""The words for one module's run of another's command hold in the code."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def _asks_commands(source: Path) -> bool:
    text = "".join(p.read_text("utf-8") for p in source.rglob("*manifest*.py"))
    text += "".join(p.read_text("utf-8") for p in source.rglob("with_accounts.py"))
    text += "".join(p.read_text("utf-8") for p in source.rglob("billed.py"))
    return 'asks=(\n        "' in text or '["asks"] = (' in text


def test_a_module_that_asks_commands_never_runs_one_on_a_ground() -> None:
    asking = [p for p in PACKAGES.glob("dotmac-*/src") if _asks_commands(p)]
    assert {p.parent.name for p in asking} >= {"dotmac-money-flows", "dotmac-sales"}
    for package in asking:
        for path in package.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text("utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", getattr(node.func, "attr", ""))
                    == "run_command"
                ):
                    assert "ground" not in {k.arg for k in node.keywords}, path

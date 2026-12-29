"""Only the road starts a command: its guard's steps are used nowhere else.

Any code that could call itself a command would write money without being asked
for a right.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_STEPS = {
    "_running_command",
    "_hold",
    "_held_rows",
    "_road_open",
    "_outside",
    "_steps_by_action",
}
_HOMES = {"command_guard", "audit_record"}
_MAY = {"commands.py", "command_guard.py", "audit_record.py"}


def _uses(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr in _STEPS:
            base = node.value
            if isinstance(base, ast.Name) and base.id in _HOMES:
                found.add(node.attr)
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[-1] in _HOMES:
                found |= {a.name for a in node.names if a.name in _STEPS}
    return found


def test_no_module_calls_itself_a_command() -> None:
    offenders = {
        str(path.relative_to(ROOT)): sorted(used)
        for top in ("app", "packages", "scripts")
        for path in (ROOT / top).rglob("*.py")
        if not (path.name in _MAY and path.parent.name == "dotmac_kernel")
        and (used := _uses(path.read_text()))
    }
    assert offenders == {}


def test_the_rule_sees_an_import() -> None:
    planted = "from dotmac_kernel.command_guard import _running_command\n"
    assert _uses(planted) == {"_running_command"}

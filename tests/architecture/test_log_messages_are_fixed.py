"""A log call gives a fixed message and passes its values as arguments.

The set-up shows a message only when it is a constant of the calling function.

A message built with an f-string, `%`, `+` or `.format()` cannot be told apart
from its values, so the log set-up hides it. The calls that still build one are
counted per file. The counts may only go down.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("log_message_baseline.json")
_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
_RECEIVERS = {"logging", "log", "logger", "_log", "_logger", "LOG", "LOGGER"}


def _built(node: ast.expr) -> bool:
    """Anything but text written in the call: a built message, or one held in a
    variable, is not among the function's constants."""
    if isinstance(node, ast.Constant):
        return False
    return not (
        isinstance(node, ast.BinOp)
        and isinstance(node.left, ast.Constant)
        and isinstance(node.right, ast.Constant)
    )


def count_built_messages(source: str) -> int:
    total = 0
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        owner = node.func.value
        name = getattr(owner, "attr", getattr(owner, "id", None))
        if node.func.attr not in _METHODS or name not in _RECEIVERS:
            continue
        position = 1 if node.func.attr == "log" else 0
        if len(node.args) > position and _built(node.args[position]):
            total += 1
    return total


def _counts() -> dict[str, int]:
    found: dict[str, int] = {}
    for top in (ROOT / "packages", ROOT / "app"):
        for path in top.rglob("*.py"):
            if "tests" in path.parts or "node_modules" in path.parts:
                continue
            number = count_built_messages(path.read_text(encoding="utf-8"))
            if number:
                found[path.relative_to(ROOT).as_posix()] = number
    return found


def test_the_rule_sees_each_way_of_building_a_message() -> None:
    for line in (
        'logger.info(f"a {b}")',
        'log.error("a %s" % b)',
        'self.logger.warning("a " + b)',
        'logging.debug("a {}".format(b))',
        "logger.log(10, str(error))",
        "logger.info(MESSAGE)",
    ):
        assert count_built_messages(line) == 1, line
    assert count_built_messages('logger.info("a %s", b)') == 0
    assert count_built_messages('logger.info("a " "b")') == 0


def test_built_messages_only_shrink() -> None:
    baseline = json.loads(BASELINE.read_text())
    assert _counts() == baseline, (
        "pass values as arguments; if a count went down, lower it in "
        f"{BASELINE.name}"
    )

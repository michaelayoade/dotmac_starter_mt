"""Only ``list_action.py`` may touch ``ActionSpec.command``.

Every single run, bulk run and page form reaches a command through
``run_action`` / ``run_one`` in that one module, which check the viewer's
permissions, the field values, the one-time key and the version (read fresh,
under the row lock) before the command runs. Any other touch of the attribute
skips those checks: a call (positional or keyword arguments), an alias
(``fn = action.command``), ``getattr(action, "command")`` and the module's own
helper (``call_command``) all fail here.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOWED = {"packages/dotmac-kernel/src/dotmac_kernel/list_action.py"}
#: A file is checked when it can hold an action spec at all.
MARKERS = (
    "ActionSpec",
    "ListSpec",
    "list_bulk",
    "list_action",
    "dotmac_kernel.lists",
    "ListRegistry",
    ".actions",
)
HELPERS = {"call_command", "_call_command"}


def touches_command(source: str) -> list[int]:
    """Lines that read ``.command``, name the call helper, or look the
    attribute up by its name."""
    found: list[int] = []
    tree = ast.parse(source)
    # ``callable(spec.command)`` (the spec checking it was given something to
    # call) cannot call it, so it is the one use allowed outside list_action.
    checks = {
        id(arg)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "callable"
        for arg in node.args
    }
    for node in ast.walk(tree):
        if id(node) in checks:
            continue
        if isinstance(node, ast.Attribute) and node.attr in ({"command"} | HELPERS):
            found.append(node.lineno)
        elif isinstance(node, ast.Name) and node.id in HELPERS:
            found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(
            alias.name in HELPERS for alias in node.names
        ):
            found.append(node.lineno)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name | ast.Attribute)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            in {"getattr", "attrgetter", "hasattr"}
            and any(
                isinstance(a, ast.Constant) and a.value == "command" for a in node.args
            )
        ):
            found.append(node.lineno)
    return found


def test_the_detector_catches_each_planted_way_round() -> None:
    planted = {
        "positional": "action.command(ctx, rid, values, version)",
        "keyword arguments": "action.command(ctx=ctx, record_id=rid, values=v)",
        "aliased": "run = action.command\nrun(ctx, rid, v, 1)",
        "getattr": 'fn = getattr(action, "command")',
        "attrgetter": 'fn = operator.attrgetter("command")(action)',
        "direct helper": "call_command(ctx, spec, action, rid, v, 1)",
        "imported helper": "from dotmac_kernel.list_action import _call_command",
        "module helper": "list_action._call_command(ctx, spec, a, rid, v, 1)",
    }
    for name, code in planted.items():
        assert touches_command(code), f"missed: {name}"
    assert touches_command("payment.amount(x)") == []
    assert touches_command("callable(action.command)") == []
    assert touches_command("callable(a) and a.command(ctx, r, v, 1)")


def test_only_list_action_touches_an_action_command() -> None:
    seen: dict[str, list[int]] = {}
    scanned = 0
    for base in (ROOT / "packages", ROOT / "app"):
        for path in base.rglob("*.py"):
            rel = str(path.relative_to(ROOT))
            if "/tests/" in rel or "/migrations/" in rel:
                continue
            text = path.read_text(encoding="utf-8")
            if not any(m in text for m in MARKERS):
                continue
            scanned += 1
            lines = touches_command(text)
            if lines and rel not in ALLOWED:
                seen[rel] = lines
    assert scanned > 10, "the scan found nothing to look at"
    assert not seen, f"these touch ActionSpec.command: {seen}"
    assert (ROOT / next(iter(ALLOWED))).read_text().count(".command") >= 1


#: ``run_one`` runs one record of a bulk selection WITHOUT the one-time key and
#: the field checks of ``run_action``: only the bulk runner may call it.
RUN_ONE_ALLOWED = {
    "packages/dotmac-kernel/src/dotmac_kernel/list_action.py",  # defines it
    "packages/dotmac-kernel/src/dotmac_kernel/list_bulk.py",
}


def touches_run_one(source: str) -> list[int]:
    found: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and node.attr == "run_one":
            found.append(node.lineno)
        elif isinstance(node, ast.Name) and node.id == "run_one":
            found.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(
            alias.name == "run_one" for alias in node.names
        ):
            found.append(node.lineno)
        elif (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", getattr(node.func, "attr", ""))
            in {"getattr", "attrgetter"}
            and any(
                isinstance(a, ast.Constant) and a.value == "run_one" for a in node.args
            )
        ):
            found.append(node.lineno)
    return found


def test_the_run_one_detector_catches_each_planted_way_round() -> None:
    planted = {
        "call": "run_one(ctx, spec, action, rid, v, 1)",
        "qualified": "list_action.run_one(ctx, spec, action, rid, v, 1)",
        "imported": "from dotmac_kernel.list_action import run_one",
        "aliased": "go = list_action.run_one\ngo(ctx)",
        "getattr": 'go = getattr(list_action, "run_one")',
    }
    for name, code in planted.items():
        assert touches_run_one(code), f"missed: {name}"
    assert touches_run_one("run_action(ctx, spec)") == []


def test_only_the_bulk_runner_calls_run_one() -> None:
    seen: dict[str, list[int]] = {}
    for base in (ROOT / "packages", ROOT / "app"):
        for path in base.rglob("*.py"):
            rel = str(path.relative_to(ROOT))
            if "/tests/" in rel or "/migrations/" in rel:
                continue
            text = path.read_text(encoding="utf-8")
            if "run_one" not in text:
                continue
            lines = touches_run_one(text)
            if lines and rel not in RUN_ONE_ALLOWED:
                seen[rel] = lines
    assert not seen, f"these call run_one, which only list_bulk may: {seen}"
    bulk = (ROOT / "packages/dotmac-kernel/src/dotmac_kernel/list_bulk.py").read_text()
    assert "run_one(" in bulk

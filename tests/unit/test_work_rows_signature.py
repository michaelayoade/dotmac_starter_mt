"""D-1845: the kernel calls every ``WorkRows`` with four arguments (written, not
run)."""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

from dotmac_kernel.waiting import WorkRows

_PACKAGES = Path(__file__).resolve().parents[2] / "packages"


def _declaring() -> list[tuple[str, int]]:
    """``(module, WorkRows(...) calls in it)`` of every package."""
    found = []
    for path in sorted(_PACKAGES.glob("*/src/**/*.py")):
        calls = sum(
            isinstance(node, ast.Call) and getattr(node.func, "id", "") == "WorkRows"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
        if calls:
            inside = path.relative_to(_PACKAGES).parts[2:]
            found.append((".".join(inside).removesuffix(".py"), calls))
    return found


def test_every_work_rows_takes_the_four_arguments() -> None:
    seen = 0
    for name, calls in _declaring():
        module = importlib.import_module(name)
        sources = [v for v in vars(module).values() if isinstance(v, WorkRows)]
        assert len(sources) >= calls, f"{name}: one is not kept under a name"
        for source in sources:
            inspect.signature(source.rows).bind("ctx", "view", "holds", "team")
        seen += calls
    assert seen

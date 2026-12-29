"""Rules that stopped themselves show on the health page."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.app_health import NOT_WORKING, WORKING
from dotmac_workflow_runtime.health import SECTION


def _context(rows: list) -> SimpleNamespace:
    found = SimpleNamespace(all=lambda: rows)
    return SimpleNamespace(
        tenant_id=uuid4(), db=SimpleNamespace(execute=lambda _: found)
    )


def test_none_paused_is_working() -> None:
    assert [line.state for line in SECTION.read(_context([]))] == [WORKING]  # type: ignore[arg-type]


def test_each_paused_rule_says_why() -> None:
    row = SimpleNamespace(name="r", paused_reason="Why.")
    lines = SECTION.read(_context([row]))  # type: ignore[arg-type]
    assert [(x.name, x.value, x.state) for x in lines] == [("r", "Why.", NOT_WORKING)]

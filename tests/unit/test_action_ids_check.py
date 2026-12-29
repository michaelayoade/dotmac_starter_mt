"""``scripts/action_ids.py``: what it finds, what it lets be, what it counts."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "action_ids.py"
_SPEC = importlib.util.spec_from_file_location("action_ids", _PATH)
assert _SPEC and _SPEC.loader
action_ids = importlib.util.module_from_spec(_SPEC)
sys.modules["action_ids"] = action_ids
_SPEC.loader.exec_module(action_ids)


def _twice(ctx: Any, record_id: Any) -> None:
    UUID(record_id)


def _either(ctx: Any, record_id: Any) -> None:
    UUID(str(record_id))


def _through_a_helper(ctx: Any, record_id: Any) -> None:
    _twice(ctx, record_id)


def _cut(ctx: Any, record_id: Any) -> None:
    record_id.split(":")


def _never_equal(ctx: Any, record_id: Any) -> bool:
    return str(ctx.row.id) == record_id


def _looked_up(ctx: Any, record_id: Any) -> Any:
    return ctx.held.get(record_id)


def _handed_away(ctx: Any, record_id: Any) -> None:
    ctx.port.close(record_id)


_TABLE: list[Callable[..., None]] = [_twice]


def _through_a_table(ctx: Any, record_id: Any) -> None:
    _TABLE[0](ctx, record_id)


def _closed_over(run: Callable[..., None]) -> Callable[..., None]:
    def command(ctx: Any, record_id: Any) -> None:
        run(ctx, record_id)

    return command


def _kinds(function: Any, kind: str = "UUID") -> set[str]:
    judge = action_ids.Judge(Path(__file__).resolve().parents[2])
    judge.function(function, "record_id", kind)
    return {found[0] for found in judge.found}


@pytest.mark.parametrize(
    ("function", "found"),
    [
        (_twice, {"FAILS"}),
        (_either, set()),
        (_through_a_helper, {"FAILS"}),
        (_through_a_table, {"FAILS"}),
        (_closed_over(_twice), {"FAILS"}),
        (_closed_over(_either), set()),
        (_cut, {"FAILS"}),
        (_never_equal, {"SILENT"}),
        (_looked_up, {"LOOK"}),
        (_handed_away, {"not judged"}),
    ],
)
def test_a_uuid_handed_over(function: Any, found: set[str]) -> None:
    assert _kinds(function) == found


def test_text_handed_over_may_be_made_a_uuid() -> None:
    assert _kinds(_twice, "str") == set()

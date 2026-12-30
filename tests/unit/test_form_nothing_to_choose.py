"""An optional choice with nothing to choose is not drawn. Written, not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_staff_workspace.list_ops import _nothing_to_choose

_FIELD = SimpleNamespace(kind="select", required=False, always=False)
_EMPTY = {
    "needed": None,
    "options": [],
    "value": "",
    "error": "",
    "now": None,
    "narrow_url": "",
    "search_url": "",
}


def test_it_is_left_out() -> None:
    assert _nothing_to_choose(_FIELD, _EMPTY)


@pytest.mark.parametrize(
    "part", ["needed", "options", "value", "error", "narrow_url", "search_url"]
)
def test_it_is_drawn_when_there_is_something(part: str) -> None:
    assert not _nothing_to_choose(_FIELD, {**_EMPTY, part: "x"})


def test_a_needed_choice_is_drawn_empty() -> None:
    needed = SimpleNamespace(kind="select", required=True, always=False)
    assert not _nothing_to_choose(needed, _EMPTY)

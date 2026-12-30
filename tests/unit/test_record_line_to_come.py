"""Which rules are still to come for a record after they ran."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_workflow_runtime import record_line


@pytest.mark.parametrize(
    ("event", "once", "set_code", "again"),
    [
        ("schedule", False, None, True),
        ("schedule", True, None, False),
        ("schedule", False, "a.set", False),
        ("date", False, None, False),
        ("made", False, None, False),
    ],
)
def test_what_comes_again(
    event: str, once: bool, set_code: str | None, again: bool
) -> None:
    rule = SimpleNamespace(event=event, once=once, set_code=set_code)
    assert record_line._comes_again(rule) is again

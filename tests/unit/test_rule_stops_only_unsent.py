"""A rule stops a group change only while nothing of it was sent."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel.command_guard import by_rule, under_a_rule
from dotmac_kernel.exceptions import ConflictError
from dotmac_network_control import definitions


def test_the_kernel_says_when_a_rule_acts() -> None:
    assert not under_a_rule()
    with by_rule():
        assert under_a_rule()


def test_a_rule_is_refused_once_something_was_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(definitions, "_sent_any", lambda _: True)
    record = SimpleNamespace()
    with by_rule(), pytest.raises(ConflictError):
        definitions._stop(None, record, None, None)  # type: ignore[arg-type]

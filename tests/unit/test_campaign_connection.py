"""A mailing goes by the connection chosen for it, and waits when that is off
(not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_campaigns import sending


@pytest.mark.parametrize(
    ("on", "messages", "why"),
    [
        (True, True, ""),
        (False, True, "not set up"),
        (True, False, "This connection is off"),
    ],
)
def test_a_connection_that_is_off_is_said_and_nothing_takes_its_place(
    monkeypatch: pytest.MonkeyPatch, on: bool, messages: bool, why: str
) -> None:
    held = SimpleNamespace(on=on, messages=messages, why="" if messages else why)
    held.why = "not set up" if not on else ""
    monkeypatch.setattr(sending.channels, "chosen", lambda *a: [held])
    campaign = SimpleNamespace(connection_id=uuid4())
    assert sending._connection_off(None, uuid4(), campaign) == why


def test_a_mailing_without_a_connection_is_as_before() -> None:
    campaign = SimpleNamespace(connection_id=None)
    assert sending._connection_off(None, uuid4(), campaign) == ""

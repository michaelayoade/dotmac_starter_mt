"""A likely duplicate of the customer's own open ticket is shown, and stopped
where the organisation says to."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_ticketing.screens import commands


@pytest.mark.parametrize(
    ("block", "theirs", "likely", "stopped"),
    [
        (True, True, True, True),
        (False, True, True, False),
        (True, False, True, False),
        (True, True, False, False),
    ],
)
def test_only_the_same_customers_likely_match_stops_a_new_ticket(
    monkeypatch, block, theirs, likely, stopped
) -> None:
    customer = uuid4()
    monkeypatch.setattr(commands, "_scope", lambda ctx: None)
    monkeypatch.setattr(
        commands,
        "read_settings",
        lambda *a, **k: SimpleNamespace(duplicate_block=block),
    )
    found = SimpleNamespace(number="T-1", customer_id=customer if theirs else None)
    monkeypatch.setattr(
        commands.records,
        "alike",
        lambda *a: [(SimpleNamespace(likely=likely), found)],
    )
    ctx = SimpleNamespace(db=None)
    values = {"customer": str(customer), "title": "No link"}
    if stopped:
        with pytest.raises(ActionRefused):
            commands._stop_duplicate(ctx, values)
    else:
        commands._stop_duplicate(ctx, values)

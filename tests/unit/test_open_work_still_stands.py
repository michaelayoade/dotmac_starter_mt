"""Open tickets and conversations are named before a customer is closed."""

from __future__ import annotations

import pytest
from dotmac_inbox.screens import standing as inbox
from dotmac_inbox.screens.manifest import module as inbox_module
from dotmac_ticketing.screens import standing as tickets
from dotmac_ticketing.screens.manifest import module as ticket_module


@pytest.mark.parametrize(
    ("module", "source"),
    [(ticket_module, tickets.OPEN), (inbox_module, inbox.OPEN)],
)
def test_each_is_named_and_warns_unless_set_otherwise(module, source) -> None:
    named = [
        one.entry.target
        for one in module.contributions
        if one.point == "customers.still_stands"
    ]
    assert named == [source]
    assert source.level.default == "warn"
    assert source.level.allowed == {"nothing", "warn", "block"}

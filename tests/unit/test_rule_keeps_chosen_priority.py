"""A rule leaves a priority staff chose, unless it says it may."""

from __future__ import annotations

from dotmac_kernel.automation_port import effects
from dotmac_ticketing.contracts import TicketEdit
from dotmac_ticketing.screens.effects import offer


def test_the_tick_is_off_and_offered_on_the_priority_effect() -> None:
    offer()
    fields = {f.name: f for f in effects()["ticketing.priority"].fields}
    assert fields["also_chosen"].kind == "tick"
    assert not fields["also_chosen"].required
    assert TicketEdit().replace_chosen is False

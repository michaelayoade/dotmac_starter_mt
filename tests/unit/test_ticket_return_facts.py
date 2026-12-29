"""The facts a regulator's return asks: the company's own choices, and the
regulator's reference where the level needs it (written, not run)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_ticketing.screens import commands

_HELD = SimpleNamespace(
    return_levels="First, Second",
    return_reference_levels="Second",
    return_languages="",
    return_devices="Router",
)


def _world(monkeypatch):
    names = (*(n for n, _ in commands.RETURN_LISTS), *commands._RETURN_TEXTS)
    ticket = SimpleNamespace(version=1, **dict.fromkeys(names))
    monkeypatch.setattr(commands, "read_settings", lambda db, scope: _HELD)
    monkeypatch.setattr(commands.service, "get_ticket", lambda *a, **k: ticket)
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None), tenant_id=uuid4())
    return ctx, ticket


def test_only_the_companys_own_choices_are_taken(monkeypatch) -> None:
    ctx, ticket = _world(monkeypatch)
    with pytest.raises(ActionRefused):
        commands.set_return_facts(ctx, uuid4(), {"new_return_language": "Any"})
    commands.set_return_facts(ctx, uuid4(), {"new_return_device": "Router"})
    assert (ticket.return_device, ticket.version) == ("Router", 2)


def test_a_level_that_needs_the_reference_asks_it(monkeypatch) -> None:
    ctx, ticket = _world(monkeypatch)
    with pytest.raises(ActionRefused):
        commands.set_return_facts(ctx, uuid4(), {"new_return_level": "Second"})
    assert ticket.return_level is None
    commands.set_return_facts(
        ctx, uuid4(), {"new_return_level": "Second", "new_regulator_reference": "R-1"}
    )
    assert ticket.regulator_reference == "R-1"

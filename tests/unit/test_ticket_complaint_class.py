"""A sort that counts as a complaint needs its class before staff finish the
ticket (written, not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ActionRefused
from dotmac_ticketing import service
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.screens import commands

_NOW = datetime(2031, 3, 3, 12, tzinfo=UTC)


def _sorts(counts_above: bool, counts: bool = False):
    above = SimpleNamespace(
        id=uuid4(), parent_id=None, counts_as_complaint=counts_above
    )
    below = SimpleNamespace(id=uuid4(), parent_id=above.id, counts_as_complaint=counts)
    held = {above.id: above, below.id: below}
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda model, key: held.get(key)),
        tenant_id=uuid4(),
        now=_NOW,
    )
    return ctx, below.id


@pytest.mark.parametrize(
    ("above", "own", "needed"),
    [(False, False, False), (False, True, True), (True, False, True)],
)
def test_the_sort_or_the_sort_above_says(above, own, needed) -> None:
    ctx, sort = _sorts(above, own)
    ticket = SimpleNamespace(category_id=sort, complaint_class_id=None)
    assert commands._needs_class(ctx, ticket) is needed
    ticket.complaint_class_id = uuid4()
    assert commands._needs_class(ctx, ticket) is False


@pytest.mark.parametrize("target", [Status.RESOLVED, Status.CLOSED])
def test_staff_cannot_finish_without_one(monkeypatch, target) -> None:
    ctx, sort = _sorts(True)
    ticket = SimpleNamespace(
        category_id=sort, complaint_class_id=None, status="open", version=1
    )
    monkeypatch.setattr(service, "get_ticket", lambda *a, **k: ticket)
    with pytest.raises(ActionRefused):
        commands._move(target)(
            ctx,
            uuid4(),
            key=Key("form", "x"),
            reason="",
            day=None,
            values={},
        )

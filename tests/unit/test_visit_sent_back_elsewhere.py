"""A visit sent back: material stays with its installer, the ticket opens again."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.screens import visits
from dotmac_work_orders import wiring


@pytest.mark.parametrize(("own", "refused"), [(True, True), (False, False)])
def test_own_material_keeps_it_from_the_planner(monkeypatch, own, refused) -> None:
    monkeypatch.setattr(wiring, "holds_own_material", lambda row: own)
    assert bool(wiring._material_stays(None, SimpleNamespace())) is refused


@pytest.mark.parametrize(("hours", "opens"), [(-1, True), (1, False)])
def test_a_finished_ticket_opens_again(monkeypatch, hours, opens) -> None:
    sent_back = datetime(2026, 7, 10, tzinfo=UTC)
    moved: list[tuple[uuid.UUID, Status]] = []
    monkeypatch.setattr(visits, "acting", lambda *a, **k: nullcontext())
    monkeypatch.setattr(
        visits,
        "move_ticket",
        lambda db, **k: moved.append((k["ticket_id"], k["target"])),
    )
    ticket = SimpleNamespace(
        id=uuid.uuid4(),
        version=3,
        resolved_at=sent_back - timedelta(hours=2),
        closed_at=sent_back + timedelta(hours=hours),
    )
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(all=lambda: [ticket]))
    event = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        payload={
            "visit_id": str(uuid.uuid4()),
            "sent_back_at": sent_back.isoformat(),
        },
    )
    visits.visit_sent_back(event, db)
    assert moved == ([(ticket.id, Status.OPEN)] if opens else [])

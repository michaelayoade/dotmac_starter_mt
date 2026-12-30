"""A person's noted stop stands on "To put back by hand" until it is put back,
also where the server holds it off by the stop we sent."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_services import running
from dotmac_services.contracts import ServiceStatus


@pytest.mark.parametrize(("ours", "listed"), [(True, True), (False, True)])
def test_only_what_a_person_stopped_is_put_back_by_hand(
    monkeypatch: pytest.MonkeyPatch, ours: bool, listed: bool
) -> None:
    road = SimpleNamespace(
        hold=lambda *a, **k: "",
        stopped=lambda *a: ours,
        want=lambda *a, **k: "",
    )
    monkeypatch.setattr(running.ports, "network", lambda: road)
    now = datetime.now(UTC)
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        status=ServiceStatus.ACTIVE,
        activated_at=now,
        network_on=False,
        stopped_by_hand_at=now,
        put_back_done_at=None,
        stop_why=None,
    )
    db = SimpleNamespace(flush=lambda: None)
    running.tell_network(db, row, actor_ref="run", now=now)  # type: ignore[arg-type]
    assert row.put_back_due is listed
    assert row.stopped_by_hand_at == now


@pytest.mark.parametrize(("age", "listed"), [(1, True), (-1, False)])
def test_an_old_note_does_not_hide_the_next_session_to_end(
    monkeypatch: pytest.MonkeyPatch, age: int, listed: bool
) -> None:
    """The note of an earlier stop stays; unpaid again, it is listed again."""
    road = SimpleNamespace(
        hold=lambda *a, **k: "",
        stopped=lambda *a: True,
        want=lambda *a, **k: "",
        session_by_hand=lambda *a: True,
    )
    monkeypatch.setattr(running.ports, "network", lambda: road)
    now = datetime.now(UTC)
    noted = now - timedelta(days=age)
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        status=ServiceStatus.SUSPENDED,
        activated_at=now,
        off_since=now,
        network_on=True,
        network_problem=None,
        stopped_by_hand_at=noted,
        put_back_done_at=None,
    )
    db = SimpleNamespace(flush=lambda: None)
    running.tell_network(db, row, actor_ref="run", now=now)  # type: ignore[arg-type]
    assert row.stop_due is listed
    assert row.stopped_by_hand_at == noted

"""A customer hit while there was nobody to tell is told once there is."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_assurance import outages
from dotmac_network_assurance.ticket_link import module as tickets
from dotmac_network_assurance.visit_link import module as visits


def test_what_is_behind_a_thing_is_followed_to_the_end(monkeypatch) -> None:
    held = {"router": ["switch"], "switch": ["serial", "router"]}
    entry = type(
        "E", (), {"target": staticmethod(lambda db, t, ref: held.get(ref, []))}
    )
    monkeypatch.setattr(outages, "active_contributions", lambda point: (entry,))
    found = outages._with_what_is_behind(None, uuid4(), ["router"])
    assert found == ["router", "switch", "serial"]


def test_tickets_and_visits_come_each_on_their_own() -> None:
    assert set(tickets.joins) == {"network_assurance", "ticketing"}
    assert set(visits.joins) == {"network_assurance", "work_orders"}


@pytest.mark.parametrize("partners", [0, 1])
def test_nothing_found_behind_is_unknown_and_never_nobody(
    monkeypatch, partners
) -> None:
    nobody = SimpleNamespace(hit=lambda *a, **k: [], people=None)
    monkeypatch.setattr(outages, "_partners", lambda: [nobody] * partners)
    monkeypatch.setattr(outages, "_with_what_is_behind", lambda db, t, refs: refs)
    monkeypatch.setattr(outages, "_in_planned_work", lambda *a: False)
    monkeypatch.setattr(outages, "note_hit", lambda *a: None)
    monkeypatch.setattr(outages, "not_yet_told", lambda *a: [])
    monkeypatch.setattr(outages, "tell", stand_in(outages.tell, lambda *a, **k: set()))
    monkeypatch.setattr(outages, "note_told", lambda *a: None)
    incident = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        state="confirmed",
        resolved_at=None,
        detected_at=None,
        summary="made up",
        customers_hit=None,
        unknown_behind=None,
        resolution_code=None,
        told_at=None,
    )
    db = SimpleNamespace(scalars=lambda query: ["fibre-end-1"])
    outages.name_hit(db, tenant_id=incident.tenant_id, incident=incident)
    assert incident.customers_hit is None
    assert incident.unknown_behind == "fibre-end-1"

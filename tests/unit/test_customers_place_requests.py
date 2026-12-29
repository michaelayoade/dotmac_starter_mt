"""A visit asks, customers writes: a request to say what is wrong with a place
opens only for the person on a running visit while the link is on, and closes
with the visit also while it is off. Written new, not run."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_customers import place_changes
from dotmac_customers.place_changes import PlaceState
from dotmac_work_orders import visit_place_link
from dotmac_work_orders.lifecycle import Status

PERSON, OTHER = uuid4(), uuid4()
TENANT = uuid4()


def _visit(status: str, person: object) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=TENANT,
        public_id="V-1",
        status=status,
        customer_id=uuid4(),
        installer_id=person,
        current_assignee_id=None,
    )


@pytest.mark.parametrize(
    ("status", "person", "on", "opened"),
    [
        (Status.IN_PROGRESS.value, PERSON, True, 1),
        (Status.IN_PROGRESS.value, OTHER, True, 0),
        (Status.IN_PROGRESS.value, None, True, 0),
        (Status.COMPLETED.value, PERSON, True, 0),
        (Status.IN_PROGRESS.value, PERSON, False, 0),
    ],
)
def test_the_door_opens_only_what_the_visits_gate_allows(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    person: object,
    on: bool,
    opened: int,
) -> None:
    visit = _visit(status, person)
    address = SimpleNamespace(id=uuid4(), account_id=uuid4())
    monkeypatch.setattr(visit_place_link, "_visit", lambda *_: visit)
    monkeypatch.setattr(visit_place_link, "link_on", lambda *_: on)
    monkeypatch.setattr(
        place_changes,
        "active_contributions",
        lambda _point: [SimpleNamespace(target=visit_place_link.may_say)],
    )
    monkeypatch.setattr(place_changes, "_asking", lambda *_: [])
    monkeypatch.setattr(place_changes, "_address_of", lambda *_: address)
    added: list[object] = []
    db = SimpleNamespace(add=added.append, flush=lambda: None)
    # PERSON is named as holder whoever is on the visit: the gate must say no
    place_changes.open_place_request(
        db,  # type: ignore[arg-type]
        TENANT,
        party_id=visit.customer_id,
        visit_id=visit.id,
        reference=visit.public_id,
        holder=PERSON,
    )
    assert len(added) == opened


@pytest.mark.parametrize(
    ("status", "person", "stays"),
    [
        (Status.IN_PROGRESS.value, PERSON, True),
        (Status.IN_PROGRESS.value, OTHER, False),
        (Status.IN_PROGRESS.value, None, False),
        (Status.COMPLETED.value, PERSON, False),
    ],
)
def test_a_request_closes_also_while_the_link_is_off(
    monkeypatch: pytest.MonkeyPatch, status: str, person: object, stays: bool
) -> None:
    @contextmanager
    def _acting(*_given: object, **_said: object):  # type: ignore[no-untyped-def]
        yield

    visit = _visit(status, person)
    row = SimpleNamespace(status=PlaceState.ASKED, holder_party_id=PERSON)
    monkeypatch.setattr(visit_place_link, "_visit", lambda *_: visit)
    monkeypatch.setattr(visit_place_link, "link_on", lambda *_: False)
    monkeypatch.setattr(place_changes, "_asking", lambda *_: [row])
    monkeypatch.setattr(place_changes, "acting", _acting)
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None), tenant_id=TENANT)
    visit_place_link.close_requests(ctx, visit_place_link.WorkOrder, "", visit.id, None)
    assert row.status == (PlaceState.ASKED if stays else PlaceState.CLOSED)

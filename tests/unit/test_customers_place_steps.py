"""Every road that moves a change of place does it by a declared step, under a
cause the step follows. Written new, not run."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

from dotmac_customers import place_changes
from dotmac_customers.place_changes import CustomerPlaceChange, PlaceState
from dotmac_kernel.doctype import kind_of
from dotmac_work_orders import visit_place_link
from dotmac_work_orders.lifecycle import TERMINAL_STATUSES


def _recorded(monkeypatch, module):  # type: ignore[no-untyped-def]
    asked: list[tuple[str, str]] = []

    @contextmanager
    def _acting(db, module, model, step, *, cause):  # type: ignore[no-untyped-def]
        asked.append((step, cause))
        yield

    monkeypatch.setattr(module, "acting", _acting)
    return asked


def test_the_steps_follow_their_causes() -> None:
    found = kind_of(CustomerPlaceChange.__table__)
    assert found is not None
    follows = {a.code: set(a.follows) for a in found.lifecycle.actions}
    assert follows["accept"] == {"needs_nobody"}
    assert follows["propose"] == {"said_on_visit", "map_answered"}
    assert follows["drop"] == {"visit_over", "nothing_found"}
    assert found.lifecycle.may_start == ("asked",)


def test_a_change_that_needs_nobody_is_accepted_by_its_step(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    asked = _recorded(monkeypatch, place_changes)
    monkeypatch.setattr(place_changes, "waits", lambda *_: False)
    monkeypatch.setattr(place_changes, "_apply", lambda *_: None)
    row = SimpleNamespace(tenant_id=uuid4(), source="staff", status="proposed")
    place_changes._arrive(SimpleNamespace(flush=lambda: None), row, uuid4())
    assert asked == [("accept", "needs_nobody")]
    assert row.status == PlaceState.ACCEPTED


def test_a_request_closes_with_its_visit_by_its_step(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    asked = _recorded(monkeypatch, place_changes)
    ended = next(iter(TERMINAL_STATUSES)).value
    row = SimpleNamespace(status=PlaceState.ASKED, holder_party_id=uuid4())
    visit = SimpleNamespace(id=uuid4(), status=ended)
    monkeypatch.setattr(visit_place_link, "_visit", lambda *_: visit)
    monkeypatch.setattr(place_changes, "_asking", lambda *_: [row])
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None), tenant_id=uuid4())
    visit_place_link.close_requests(
        ctx, visit_place_link.WorkOrder, "complete", visit.id, None
    )
    assert asked == [("drop", "visit_over")]
    assert row.status == PlaceState.CLOSED

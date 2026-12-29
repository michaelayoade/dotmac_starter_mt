"""The architect's seven points on visits and returning logins: each of these
failed before its repair."""

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import dotmac_work_orders.definitions  # noqa: F401  the visit's declaration
import pytest
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_access import logins
from dotmac_network_access.contracts import OffCause
from dotmac_network_access.models import LoginState
from dotmac_work_orders import booking, field, ready
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder

from app.example.pages import VISIT_PLANNING


def test_the_planning_page_leaves_out_only_statuses_there_are() -> None:
    for filters in (*VISIT_PLANNING.left_out, *VISIT_PLANNING.waiting):
        assert filters["status"] in {status.value for status in Status}


def test_a_visit_nobody_is_chosen_for_still_takes_somebody(monkeypatch) -> None:
    start = datetime(2030, 1, 7, 9, tzinfo=UTC)
    end = start.replace(hour=10)
    visit = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), skills="", estimated_duration_minutes=60
    )
    one = [uuid4()]

    def said(probe, person):
        return []

    assert booking._room(said, visit, start, one, [])
    assert not booking._room(said, visit, start, one, [(start, end)])


def test_a_chosen_time_is_looked_at_again_under_the_lock(monkeypatch) -> None:
    order: list[str] = []
    crew = SimpleNamespace(
        people=lambda db, tenant: [], loaded=lambda *a: lambda probe, person: []
    )
    monkeypatch.setattr(booking, "crew", lambda: crew)
    monkeypatch.setattr(
        booking, "_one_at_a_time", lambda db, tenant, start: order.append("lock")
    )
    monkeypatch.setattr(
        booking, "_unassigned", lambda db, visit: order.append("look") or []
    )
    visit = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), skills="", estimated_duration_minutes=60
    )
    assert not booking.take_time(None, visit, datetime(2030, 1, 7, 9, tzinfo=UTC))
    assert order == ["lock", "look"]


def test_only_a_visit_offered_to_the_customer_can_be_chosen() -> None:
    actions = {one.code: one for one in WorkOrder.__kind__.lifecycle.actions}
    assert tuple(actions["choose_time"].from_states) == ("offered",)


def test_the_customer_keeps_seeing_the_visit_until_it_is_done() -> None:
    (theirs,) = (
        shown for shown in WorkOrder.__kind__.shown if shown.audience == "customer"
    )
    seen = set(dict(theirs.only)["status"])
    assert {"offered", "scheduled", "dispatched", "in_progress", "paused"} <= seen
    assert "draft" not in seen


def test_a_visit_with_material_is_not_handed_over(monkeypatch) -> None:
    store = uuid4()
    carried = SimpleNamespace(place_of=lambda db, tenant, person: store)
    monkeypatch.setattr(field, "_CARRIED", [carried])
    monkeypatch.setattr(field, "object_session", lambda row: object())
    row = SimpleNamespace(
        tenant_id=uuid4(),
        installer_id=uuid4(),
        warehouse_id=str(store),
        materials=[object()],
    )
    with pytest.raises(DomainError):
        field.hand_to(row, uuid4())
    assert row.warehouse_id == str(store)


@pytest.mark.parametrize(
    ("starts", "checked", "said"),
    [("done", False, 1), ("checked", False, 0), ("checked", True, 1)],
)
def test_checked_holds_back_the_start_of_the_service(
    monkeypatch, starts: str, checked: bool, said: int
) -> None:
    sent: list[object] = []
    monkeypatch.setattr(ready, "resolve_value", lambda *a, **k: starts)
    monkeypatch.setattr(ready, "said_ready", lambda *a: False)
    monkeypatch.setattr(ready, "keep", lambda *a, **k: None)
    monkeypatch.setattr(
        ready,
        "enqueue_event",
        stand_in(ready.enqueue_event, lambda db, **k: sent.append(k)),
    )
    row = SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        work_type="installation",
        service_ref="s",
        old_device=None,
        change_request_id=None,
    )
    ready.say_ready(SimpleNamespace(connection=lambda: None), row, checked=checked)
    assert len(sent) == said


@pytest.mark.parametrize(
    ("cause", "state"),
    [(OffCause.service_ended, LoginState.active), (OffCause.staff, LoginState.off)],
)
def test_a_login_staff_switched_off_stays_off(
    monkeypatch, cause: OffCause, state: LoginState
) -> None:
    row = SimpleNamespace(
        id=uuid4(),
        service_ref="old",
        retired_at=datetime.now(UTC),
        off_cause=cause,
        state=LoginState.off,
    )
    monkeypatch.setattr(
        logins, "put_secret", stand_in(logins.put_secret, lambda *a: None)
    )
    monkeypatch.setattr(logins, "acting", lambda *a, **k: nullcontext())
    added: list[object] = []
    db = SimpleNamespace(scalar=lambda query: row, flush=lambda: None, add=added.append)
    logins.revive(db, tenant_id=uuid4(), service_ref="new", former_refs=["old"])
    assert row.state is state and row.service_ref == "new"
    # what was used before stays the old service's
    assert [move.former_service_ref for move in added] == ["old"]


def test_a_handed_over_visit_is_not_accepted_and_the_former_is_told(
    monkeypatch,
) -> None:
    told: list[object] = []
    monkeypatch.setattr(field, "object_session", lambda row: None)
    monkeypatch.setattr(field, "from_own_place", lambda row: None)
    monkeypatch.setattr(field, "_HANDED", [lambda row, former: told.append(former)])
    former = uuid4()
    row = SimpleNamespace(installer_id=former, status="dispatched", accepted_at=1)
    field.hand_to(row, uuid4())
    assert row.accepted_at is None and told == [former]

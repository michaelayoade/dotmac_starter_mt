"""What holds the last handover up and what is only listed (D-1185 to D-1188).

Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_service_changes import charged
from dotmac_subscriptions import (
    change_over_health,
    handover,
    handover_file,
    pages,
    stop_open,
)

TENANT = uuid4()


def _last(monkeypatch, found: list) -> handover.Plan:
    for name, answer in (
        ("charged_here", True),
        ("_setting", True),
        ("_own_service", False),
        ("under_way", []),
        ("last_running", True),
        ("open_before_stop", found),
    ):
        monkeypatch.setattr(handover, name, lambda *a, _v=answer, **k: _v)
    contract = SimpleNamespace(id=uuid4(), charged_elsewhere=False, status="active")
    return handover.plan(
        SimpleNamespace(db=None, tenant_id=TENANT),
        contract,
        handover.Said("elsewhere", "moved"),
    )


def test_what_nobody_can_finish_holds_nothing_up(monkeypatch) -> None:
    stuck = stop_open.Open("Stuck", 1, "usage_month", "m", False)

    assert handover.LAST_OPEN not in _last(monkeypatch, [stuck]).problems


def test_what_somebody_can_finish_holds_it_up(monkeypatch) -> None:
    stuck = stop_open.Open("Stuck", 1, "usage_month", "m", False)
    waits = stop_open.Open("Credits", 2, "usage_credit", "c")
    plan = _last(monkeypatch, [stuck, waits])

    assert handover.LAST_OPEN in plan.problems
    assert plan.waiting == ["Credits: 2."]


def test_nothing_of_ended_services_is_read_with_nothing_open(monkeypatch) -> None:
    monkeypatch.setattr(
        stop_open, "open_charges", stand_in(stop_open.open_charges, lambda *a: [])
    )

    # no database at all: a read of a service or a charge would fail
    assert stop_open._waiting_charges(None, TENANT) == []


def test_used_days_and_moving_fees_still_open_are_counted(monkeypatch) -> None:
    """D-1231."""
    keys = {
        "money_flows": [SimpleNamespace(source_kind="used_days", source_fact_id="d")],
        "service_changes": [SimpleNamespace(source_fact_id="f")],
    }
    monkeypatch.setattr(stop_open, "open_charges", lambda d, t, s: keys[s])
    monkeypatch.setattr(charged, "open_charges", lambda d, t, s: keys[s])
    for where in (stop_open, charged):
        monkeypatch.setattr(where, "standing_charges", lambda d, t, found: found)

    (used,) = stop_open._used_days(None, TENANT)
    ((_, count, record, one, holds),) = charged.unfinished_fees(None, TENANT)

    assert (used.count, used.holds) == (1, True)
    assert (count, record, one, holds) == (1, "change_request", "f", True)


def test_a_file_takes_the_turn_before_any_service(monkeypatch) -> None:
    ids = [uuid4(), uuid4()]
    monkeypatch.setattr(
        handover_file, "_contract", lambda _c, record: SimpleNamespace(id=record)
    )
    names = handover_file._locks(None, ids)

    # the engine sorts them before it takes them
    assert sorted(set(names))[0] == handover_file._TURN and len(names) == 3


def test_a_press_takes_the_turn_before_the_service(monkeypatch) -> None:
    """D-1234."""
    taken: list = []
    monkeypatch.setattr(handover, "take_turn", lambda db, tenant: taken.append(tenant))
    (press,) = (
        one
        for one in pages.SUBSCRIPTION.kind.declared.spec.actions
        if one.code == "charged_by"
    )

    press.first(SimpleNamespace(db=None, tenant_id=TENANT), str(uuid4()))

    assert taken == [TENANT]


def test_where_it_is_counted_the_page_says_so(monkeypatch) -> None:
    monkeypatch.setattr(change_over_health, "charged_here", lambda: True)
    monkeypatch.setattr(
        stop_open,
        "open_before_stop",
        stand_in(stop_open.open_before_stop, lambda *a: []),
    )
    (line,) = change_over_health.CHANGE_OVER.read(
        SimpleNamespace(db=None, tenant_id=TENANT)
    )

    assert line.name == change_over_health.LOOKED_AT

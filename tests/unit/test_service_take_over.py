"""Another customer takes a service over: the same service goes to them."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused, FieldErrors
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_services import notices, running, take_over_link
from dotmac_services.contracts import CauseSource, ServiceStatus, SubscriptionFacts
from dotmac_subscriptions import actions, services_partner
from dotmac_usage_rating import month_use
from dotmac_work_orders import hand_over as visits

TENANT = uuid.uuid4()
NOW = datetime(2026, 7, 10, tzinfo=UTC)


def _facts(**said: object) -> SubscriptionFacts:
    held: dict = {
        "subscription_id": uuid.uuid4(),
        "customer_id": uuid.uuid4(),
        "status": "waiting",
        "causes": frozenset(),
        "billing_account_id": None,
        "specification_ref": "plan",
        "label": "Home 20",
    }
    return SubscriptionFacts(**{**held, **said})


def test_the_same_service_goes_over_and_their_stops_are_lifted(monkeypatch) -> None:
    told: list[str] = []
    monkeypatch.setattr(running, "settle", lambda *a, **k: told.append("settled"))
    monkeypatch.setattr(running, "replan", lambda *a, **k: told.append("told"))
    old = uuid.uuid4()
    row = SimpleNamespace(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subscription_id=old,
        status=ServiceStatus.SUSPENDED,
        device_ref="SERIAL-1",
        fixed_address="192.0.2.7",
        override_until=NOW,
        override_reason="kept on",
    )
    owed = SimpleNamespace(
        source=CauseSource.SUBSCRIPTIONS,
        source_ref="prepaid",
        lifted_at=None,
        lifted_by=None,
    )
    hit = SimpleNamespace(ended_at=None)
    answers = [[owed], [hit]]  # their money's causes, then the open outages
    db = SimpleNamespace(
        info={},
        scalar=lambda *a: row,
        scalars=lambda *a: SimpleNamespace(all=lambda: answers.pop(0)),
        flush=lambda: None,
    )
    facts = _facts(takes_over=old)
    moved = running._take_over(db, TENANT, facts, actor_ref="person:1", now=NOW)
    assert moved is row
    assert (row.customer_id, row.subscription_id) == (
        facts.customer_id,
        facts.subscription_id,
    )
    assert (row.device_ref, row.fixed_address) == ("SERIAL-1", "192.0.2.7")
    assert row.override_until is None
    assert hit.ended_at == NOW
    assert owed.lifted_at == NOW and owed.source_ref.startswith("before:")
    assert told == ["settled", "told"]


def test_with_no_running_service_nothing_is_moved() -> None:
    db = SimpleNamespace(scalar=lambda *a: None)
    facts = _facts(takes_over=uuid.uuid4())
    assert running._take_over(db, TENANT, facts, actor_ref="person:1", now=NOW) is None


@pytest.mark.parametrize(
    ("status", "started", "days", "held"),
    [
        ("waiting", True, 0, True),
        ("waiting", True, 5, False),
        ("waiting", False, 0, False),
        ("active", True, 0, False),
    ],
)
def test_it_runs_unpaid_only_as_long_as_the_company_says(
    monkeypatch, status, started, days, held
) -> None:
    monkeypatch.setattr(services_partner, "resolve_value", lambda *a, **k: days)
    row = SimpleNamespace(status=status, tenant_id=TENANT, created_at=datetime.now(UTC))
    old = SimpleNamespace(
        started_on=(datetime.now(UTC) - timedelta(days=30)).date() if started else None
    )
    assert services_partner._held_until_active(None, row, old) is held


@pytest.mark.parametrize(
    ("label", "named"),
    [("Home 20", "Home 50"), ("The shop's line", "The shop's line")],
)
def test_the_service_is_called_by_its_new_plan(label, named) -> None:
    facts = _facts(label="Home 50", former_labels=frozenset({"Home 20", "Home 50"}))
    assert running._named(label, facts) == named


def test_a_begun_visit_refuses_the_take_over(monkeypatch) -> None:
    monkeypatch.setattr(
        visits, "_visits", lambda *a: [SimpleNamespace(status="in_progress")]
    )
    with pytest.raises(ActionRefused):
        visits.HandOver().carry(
            None, uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), key="one"
        )


@pytest.mark.parametrize(("status", "said"), [("scheduled", True), ("draft", False)])
def test_only_a_visit_they_knew_of_is_told(monkeypatch, status, said) -> None:
    monkeypatch.setattr(visits, "_visits", lambda *a: [SimpleNamespace(status=status)])
    found = visits.HandOver().told(None, uuid.uuid4(), uuid.uuid4())
    assert bool(found) is said


def test_an_address_of_somebody_else_is_refused() -> None:
    row = SimpleNamespace(tenant_id=TENANT, account_id=uuid.uuid4(), in_use=True)
    ctx = SimpleNamespace(tenant_id=TENANT, db=SimpleNamespace(get=lambda *a: row))
    with pytest.raises(FieldErrors):
        take_over_link._address_for(
            ctx,
            row,
            uuid.uuid4(),
            {"address_from": "address_theirs", "their_address": str(uuid.uuid4())},
        )


def test_the_new_customer_is_not_counted_the_former_ones_days(monkeypatch) -> None:
    asked: list[date] = []

    def used(db, tenant_id, service_id, first, last):
        asked.append(first)
        return 5

    port = SimpleNamespace(
        others_days=lambda *a: [date(2026, 7, 3), date(2026, 7, 9)], used_bytes=used
    )
    monkeypatch.setattr(month_use, "use_port", lambda: port)
    row = SimpleNamespace(
        tenant_id=TENANT,
        service_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        included_bytes=10,
    )
    db = SimpleNamespace(scalar=lambda *a: 0)
    assert month_use.month_use(db, row, date(2026, 7, 20)).used == 5
    assert asked == [date(2026, 7, 10)]


@pytest.mark.parametrize(
    ("replaces", "account", "billing", "refused"),
    [
        (True, None, True, True),
        (True, uuid.uuid4(), True, False),
        (True, None, False, False),
        (False, None, True, False),
    ],
)
def test_activate_asks_the_new_customers_account(
    monkeypatch, replaces, account, billing, refused
) -> None:
    monkeypatch.setattr(actions, "billing_here", lambda: billing)
    record = SimpleNamespace(
        replaces_id=uuid.uuid4() if replaces else None,
        billing_account_id=account,
        held_for_payment=False,
        causes=None,
    )
    said = actions._not_approved(None, record)
    assert (said == actions.NO_ACCOUNT_YET) is refused


def test_each_of_the_two_is_told_at_a_take_over(monkeypatch) -> None:
    sent: list[tuple[str, object]] = []
    monkeypatch.setattr(notices.ports, "people_of", lambda db, t, who: [who])
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(
            notices.raise_notice,
            lambda db, t, notice, **k: sent.append(
                (notice.code, k["audiences"]["customer"][0])
            ),
        ),
    )
    row = SimpleNamespace(
        tenant_id=TENANT,
        id=uuid.uuid4(),
        subscription_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        label="Home 20",
    )
    former = uuid.uuid4()
    theirs = SimpleNamespace(**{**vars(row), "customer_id": former})
    notices._handing_over(None, theirs, ["The visit planned for it is cancelled."])
    notices._taken_over(None, row)
    assert sent == [
        ("services.handed_on", former),
        ("services.taken_over", row.customer_id),
    ]


def test_the_wait_of_a_take_over_is_not_said_as_switched_off(monkeypatch) -> None:
    sent: list[object] = []
    monkeypatch.setattr(notices, "handing_over", lambda db, row: False)
    monkeypatch.setattr(
        notices,
        "_waited_for_new_holder",
        lambda db, row: SimpleNamespace(lifted_at=None),
    )
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(notices.raise_notice, lambda *a, **k: sent.append(a)),
    )
    db = SimpleNamespace(flush=lambda: None)
    notices._status_said(
        db, SimpleNamespace(), ServiceStatus.ACTIVE, ServiceStatus.SUSPENDED
    )
    assert sent == []


@pytest.mark.parametrize(
    ("said", "told", "listed"),
    [
        ([], False, False),
        (["ends"], True, False),
        (["by_hand"], True, True),
        (["ends"], False, True),
    ],
)
def test_a_connection_nothing_can_end_is_listed_for_a_person(
    monkeypatch, said, told, listed
) -> None:
    monkeypatch.setattr(
        running,
        "followers",
        lambda on: (lambda db, t, ref, found: found.extend(said),),
    )
    road = SimpleNamespace(hold=lambda *a, **k: "" if told else "not told")
    monkeypatch.setattr(running.ports, "network", lambda: road)
    row = SimpleNamespace(id=uuid.uuid4(), stop_why=None, stop_due=False)
    running._former_connection(SimpleNamespace(flush=lambda: None), TENANT, row)
    assert row.stop_due is listed
    assert (row.stop_why == running.FORMER_HOLDER) is listed


@pytest.mark.parametrize(
    ("status", "stays"),
    [(ServiceStatus.ACTIVE, False), (ServiceStatus.SUSPENDED, True)],
)
def test_checking_the_former_connection_off_notes_no_stop(
    monkeypatch, status, stays
) -> None:
    row = SimpleNamespace(
        status=status,
        stop_why=running.FORMER_HOLDER,
        stop_due=True,
        stop_old=False,
        stopped_by_hand_at=None,
    )
    monkeypatch.setattr(running, "get_service", lambda *a: row)
    running.stopped_by_hand(
        SimpleNamespace(flush=lambda: None),
        tenant_id=TENANT,
        service_id=uuid.uuid4(),
        actor_ref="Ada",
        now=NOW,
    )
    assert row.stop_why is None and row.stopped_by_hand_at is None
    assert row.stop_due is stays


def test_an_address_in_another_area_is_refused() -> None:
    customer = uuid.uuid4()
    old = SimpleNamespace(area_id=uuid.uuid4())
    row = SimpleNamespace(
        tenant_id=TENANT, account_id=customer, in_use=True, area_id=uuid.uuid4()
    )
    ctx = SimpleNamespace(tenant_id=TENANT, db=SimpleNamespace(get=lambda *a: row))
    with pytest.raises(FieldErrors):
        take_over_link._address_for(
            ctx,
            old,
            customer,
            {"address_from": "address_theirs", "their_address": str(uuid.uuid4())},
        )

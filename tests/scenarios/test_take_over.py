"""Another customer takes a service over: the service goes to them, and the
former customer's connection is ended once the sign-in server has the new
password, or a person is told to end it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.service import record_accounting
from dotmac_services.models import ServiceInstance
from dotmac_services.running import FORMER_HOLDER, stopped_by_hand

from tests.scenarios.equipment import StandIn, login_for, on, run, sends_to
from tests.scenarios.journey import Held, act
from tests.scenarios.people import Cast
from tests.scenarios.roles import OFFICE, OPEN_ACCOUNT, OPEN_CUSTOMER, SETUP, of
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import _account, _customer

_TAKES_OVER = of(OFFICE, ("subscriptions.subscription.take_over",))


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _taken_over(cast: Cast, held: Held, key: str) -> None:
    """A second customer with an account takes the subscription over."""
    other = Held()
    for name, rights, step in (
        ("customer", OPEN_CUSTOMER, _customer),
        ("account", OPEN_ACCOUNT, _account),
    ):
        with cast.staff(f"walk {name}", frozenset(rights)) as ctx:
            step(ctx, other, f"{key}:other:{name}")
    held.ids["new_customer"] = other.ids["customer"]
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("subscriptions"),
            "take_over.allowed",
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("desk", _TAKES_OVER) as ctx:
        act(
            ctx,
            held,
            f"{key}:take_over",
            "subscription",
            "subscription",
            "take_over",
            values={"new_customer": other.ids["customer"], "why": "Sold the shop"},
        )


def _signed_in(cast: Cast, held: Held, name: str, number: str, *, seconds: int) -> None:
    """The server reports a session of ``name`` that began ``seconds`` ago."""
    record = RecordAccounting(
        name,
        "192.0.2.1",
        number,
        "interim",
        0,
        0,
        seconds,
        "walk",
        datetime.now(UTC),
        f"{held.run}:{number}",
    )
    with cast.staff("collector", frozenset()) as ctx:
        record_accounting(ctx.db, tenant_id=ctx.tenant_id, command=record)


def _ended(far: StandIn) -> list[str]:
    return [b["session_ref"] for _, op, b in far.sent if op == "session.end"]


def test_the_former_customer_is_ended_once_the_new_password_is_taken(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    far = StandIn()
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    name = login_for(cast, held, key, service)
    run(cast, far)
    assert far.logins(name) and on(far.logins(name)[-1]), "no line before"
    _signed_in(cast, held, name, "former-1", seconds=60)

    _taken_over(cast, held, key)
    assert _ended(far) == [], "ended at the press"
    with cast.staff("desk", OFFICE | {"services.service.read"}) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert str(row.customer_id) == held.ids["new_customer"]
        assert row.stop_why is None, "something here can end it"
    cast.run_job("services", "run_services")
    for _ in range(2):
        run(cast, far)
    assert _ended(far) == ["former-1"]

    # signed in before the new password was taken, reported only now; and one
    # begun afterwards, which is the new customer's
    _signed_in(cast, held, name, "former-2", seconds=3600)
    _signed_in(cast, held, name, "theirs-1", seconds=0)
    for _ in range(2):
        run(cast, far, later=timedelta(minutes=31))
    assert "former-2" in _ended(far)
    assert "theirs-1" not in _ended(far)


def test_what_nothing_can_end_is_listed_until_a_person_checks_it(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service: UUID = paying_customer(cast, held, key)
    cast.run_job("services", "run_services")
    login_for(cast, held, key, service)  # sending is off for every server
    cast.run_job("services", "run_services")

    _taken_over(cast, held, key)
    cast.run_job("services", "run_services")
    with cast.staff("desk", OFFICE | {"services.service.read"}) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert row.stop_due and row.stop_why == FORMER_HOLDER
        stopped_by_hand(
            ctx.db,
            tenant_id=ctx.tenant_id,
            service_id=service,
            actor_ref="walk",
            now=ctx.now,
        )
        assert row.stop_why is None and row.stopped_by_hand_at is None

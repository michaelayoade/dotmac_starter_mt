"""A month billed after use that a person stopped, then the periods after it
(D-1899): the two cases that need a database. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from contextvars import copy_context
from datetime import date, timedelta
from threading import Thread
from uuid import UUID

import pytest
from dotmac_billing import DocumentsRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows import charging
from dotmac_money_flows.waiting import WaitingCharge
from dotmac_subscriptions.charged import charges as subscription_charges
from dotmac_subscriptions.charges import charge_account
from dotmac_subscriptions.models import SubscriptionLineCharge
from dotmac_subscriptions.plan_change import change_plan
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, PRICE_PLAN, of

_STOP = of(CHARGE) | {"money_flows.waiting.read", "money_flows.waiting.stop"}
_DAY_ONE = date(2000, 1, 1)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _run(cast: Cast, held: Held, later: timedelta) -> None:
    with cast.staff("billing run", of(CHARGE)) as ctx:
        account = UUID(held.ids["account_of_customer"])
        charge_account(ctx, account, ctx.now + later, _DAY_ONE)


def _rows(cast: Cast, held: Held) -> list[SubscriptionLineCharge]:
    with cast.staff("billing run", of(CHARGE)) as ctx:
        found = ctx.db.scalars(
            select(SubscriptionLineCharge)
            .where(SubscriptionLineCharge.contract_id == UUID(held.ids["subscription"]))
            .order_by(SubscriptionLineCharge.number)
        ).all()
        ctx.db.expunge_all()
    return list(found)


def _first_month_stopped(
    cast: Cast, held: Held, key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    invoiced(cast, held, key, "postpaid", service=True, charged=False)

    def held_back(db, tenant_id, charge) -> None:
        refused = DocumentsRefused("after_restore", "It may have been billed.")
        refused.key = charge.key
        refused.billing_account_id = charge.billing_account_id
        raise refused

    with monkeypatch.context() as patched:
        patched.setattr(charging, "_held_after_restore", held_back)
        _run(cast, held, timedelta())
    with cast.staff("desk", _STOP) as ctx:
        waiting = ctx.db.scalars(select(WaitingCharge)).one()
        carry_out(
            ctx,
            WaitingCharge,
            "stop",
            waiting.id,
            key=f"{key}:stop",
            reason="It was billed",
        )


def test_after_a_plan_change_the_next_month_is_asked_once(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _first_month_stopped(cast, held, key, monkeypatch)
    with cast.staff("product", of(PRICE_PLAN)) as ctx:
        make(
            ctx,
            held,
            f"{key}:other",
            "other",
            "plan",
            given={
                "name": f"Made-up other {held.run[:8]}",
                "code": f"other-{held.run[:8]}",
                "price_is": "catalog_price",
                "amount": "200.00",
                "currency": "NGN",
                "down_kbps": "40000",
                "up_kbps": "20000",
                "on_sale_from": ctx.now.date().isoformat(),
            },
        )
    with cast.staff("desk", of(CHARGE)) as ctx:
        change_plan(
            ctx.db,
            ctx.tenant_id,
            UUID(held.ids["subscription"]),
            f"other-{held.run[:8]}",
            at_once=False,
            request=f"{key}:change",
            actor=ctx.actor_id,
            now=ctx.now,
            outside_family="The walk's own plan",
        )
    _run(cast, held, timedelta(days=32))
    _run(cast, held, timedelta(days=32))
    first, second = _rows(cast, held)
    assert (first.period_index, second.number) == (0, 2)
    assert second.contract_version_id != first.contract_version_id


def test_two_runs_together_ask_the_next_month_once(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _first_month_stopped(cast, held, key, monkeypatch)
    failed: list[BaseException] = []

    def other() -> None:
        try:
            _run(cast, held, timedelta(days=32))
        except BaseException as error:  # said by the case, not lost in a thread
            failed.append(error)

    second = Thread(target=copy_context().run, args=(other,))
    with cast.staff("billing run", of(CHARGE)) as ctx:
        account = UUID(held.ids["account_of_customer"])
        charge_account(ctx, account, ctx.now + timedelta(days=32), _DAY_ONE)
        # the first still holds the service: the second waits for it
        second.start()
        second.join(timeout=2)
    second.join(timeout=60)
    assert not second.is_alive() and not failed, failed
    assert [row.number for row in _rows(cast, held)] == [1, 2]


def test_an_account_that_now_pays_ahead_is_charged_from_the_stopped_months_end(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1920: the stopped month never, the next one once."""
    held = Held()
    key = f"walk:{held.run}"
    _first_month_stopped(cast, held, key, monkeypatch)
    [stopped] = _rows(cast, held)
    monkeypatch.setattr(subscription_charges, "needs_period", lambda *a: False)
    _run(cast, held, timedelta(days=32))
    _run(cast, held, timedelta(days=32))
    first, second = _rows(cast, held)
    assert first.id == stopped.id
    assert (second.period_index, second.due_at) == (None, stopped.ends_at)

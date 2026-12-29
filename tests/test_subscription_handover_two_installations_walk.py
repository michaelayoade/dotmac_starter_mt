# ruff: noqa: F811 - the imported fixture is the argument
"""A customer handed from one installation to another in the middle of a month:
two databases, each with its own books, of this same application. The old one
charges and hands away; what it says is carried to the new one by hand; the new
one says it, and runs its own month. Every month of extra use is charged once.

The new one must read the use of the days before the handover too: a month it
has not read whole is "not read" and nobody asks it. How much was used is a
stand-in for the usage module in each. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import ChargeV1, charge_state, charging_switch
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions import handover
from dotmac_subscriptions.charges import charge_account, company_midnight
from dotmac_subscriptions.handover import handover_preview
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionHandover,
    SubscriptionHandoverLine,
)
from dotmac_subscriptions.settings import HANDOVER_ALLOWED
from dotmac_usage_rating import jobs, settings
from dotmac_usage_rating import jobs as usage_jobs
from dotmac_usage_rating.contracts import CreateRatingRule
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    MonthState,
    UsageAllowance,
    UsageMonth,
)
from dotmac_usage_rating.periods import bind_use
from dotmac_usage_rating.service import create_rating_rule
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, of
from tests.scenarios.service_of import make_service
from tests.test_every_kind import (  # noqa: F401  (fixtures)
    database,
    made_database,
    made_world,
    world,
)
from tests.test_subscription_handover_use_walk import (
    _GB,
    _invoiced_months,
    _Used,
)
from tests.test_subscription_handover_walks import (
    SAYS,
    cast,  # noqa: F401  (fixture)
)


@pytest.fixture(scope="module")
def there_database() -> Iterator[dict[str, str]]:
    yield from made_database()


@pytest.fixture
def there(there_database: dict[str, str]) -> Iterator[Cast]:
    for new_world in made_world(there_database):
        made = Cast(new_world, there_database)
        yield made
        made.close()


class _ReadFrom(_Used):
    """An installation that began to read the service's use on a day: a month
    that began before it is not known whole."""

    def __init__(self, service: UUID, read_from: date) -> None:
        super().__init__(service)
        self.read_from = read_from

    def used_bytes(self, db, tenant_id, service_id, first, last) -> int | None:
        if first < self.read_from:
            return None
        return super().used_bytes(db, tenant_id, service_id, first, last)

    def first_read(self, db, tenant_id, service_id) -> date:
        return self.read_from


def _installation(cast: Cast, charged: bool) -> tuple[Held, str, UUID, UUID]:
    """One application with the same customer, plan and service."""
    held = Held()
    key = f"two:{held.run}"
    invoiced(cast, held, key, "postpaid", charged=charged)
    service = make_service(cast, held, key)
    with cast.staff("desk", SAYS) as ctx:
        upsert_by_key(
            ctx.db,
            HANDOVER_ALLOWED.domain,
            HANDOVER_ALLOWED.key,
            True,
            tenant_id=ctx.tenant_id,
        )
    return held, key, UUID(held.ids["subscription"]), service


def _says(cast: Cast, key: str, subscription: UUID, **values: str) -> None:
    with cast.staff("desk", SAYS) as ctx:
        carry_out(
            ctx,
            SubscriptionContract,
            "charged_by",
            subscription,
            key=f"{key}:{values['answer']}",
            values={"why": "moved", **values},
        )


def _charges_use(cast: Cast, service: UUID, since: date) -> None:
    with cast.staff("desk", SAYS) as ctx:
        for spec, value in (
            (settings.CHARGE_USAGE, True),
            (settings.CHARGE_FROM, since.isoformat()),
            (settings.GRACE_DAYS, 0),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"two-{service.hex[:8]}",
                "data",
                "GB",
                Decimal("1.00"),
                "NGN",
                datetime.now(UTC) - timedelta(days=90),
            ),
        )
        ctx.db.add(
            UsageAllowance(
                id=uuid4(),
                tenant_id=ctx.tenant_id,
                service_id=service,
                customer_id=ctx.db.get(ServiceInstance, service).customer_id,
                included_bytes=10 * _GB,
                rule_id=rule.id,
                effective_from=since,
                origin=AllowanceOrigin.service,
                price_per_gigabyte=Decimal(1),
                currency="NGN",
            )
        )


def _shown(cast: Cast, use: _Used, subscription: UUID, last_day: date) -> str:
    """The running month's line of the preview of "Who charges it"."""
    bind_use(use)
    try:
        with cast.staff("desk", SAYS) as ctx:
            shown = handover_preview(
                ctx,
                str(subscription),
                {"answer": "last_day", "why": "look", "last_day": str(last_day)},
            )
    finally:
        bind_use(None)
    (said_of,) = (row[-1] for row in shown.rows if row[0] == "Extra use this month")
    return said_of


def _asks(cast: Cast, subscription: UUID, when: datetime) -> list[ChargeV1]:
    """One installation's own charge run for the customer, on that day."""
    with cast.staff("billing run", of(CHARGE)) as ctx:
        contract = ctx.db.get(SubscriptionContract, subscription)
        report = charge_account(
            ctx, contract.billing_account_id, when, date(2000, 1, 1)
        )
        assert not report.unpriced and not report.too_old
        return [charge for _, charge in report.charges]


def _run(cast: Cast, use: _Used) -> list[date]:
    """One installation's own month run; the months its books now invoice."""
    bind_use(use)
    try:
        cast.run_job("usage_rating", "rate_usage")
    finally:
        bind_use(None)
    with cast.staff("desk", SAYS) as ctx:
        return _invoiced_months(ctx)


@pytest.mark.parametrize("read_the_whole_month", [True, False])
def test_from_one_installation_to_another(
    cast: Cast,
    there: Cast,
    monkeypatch: pytest.MonkeyPatch,
    read_the_whole_month: bool,
) -> None:
    this_month = datetime.now(UTC).date().replace(day=1)
    last_month = (this_month - timedelta(days=1)).replace(day=1)
    monkeypatch.setattr(
        charging_switch,
        "charging_from",
        stand_in(charging_switch.charging_from, lambda *a: date(2000, 1, 1)),
    )
    # no switch record stands behind it: nothing to ask again under a lock
    monkeypatch.setattr(
        usage_jobs,
        "still_charging",
        stand_in(usage_jobs.still_charging, lambda *a: None),
    )

    # ---- the old one: charges, then hands away
    _held, key, subscription, service = _installation(cast, charged=True)
    _charges_use(cast, service, last_month)
    old_use = _Used(service)
    assert _run(cast, old_use) == [last_month]
    bind_use(old_use)
    try:
        _says(cast, key, subscription, answer="elsewhere")
    finally:
        bind_use(None)

    # ---- what its record says, carried by hand
    with cast.staff("desk", SAYS) as ctx:
        lines = ctx.db.scalars(
            select(SubscriptionHandoverLine)
            .join(
                SubscriptionHandover,
                SubscriptionHandover.id == SubscriptionHandoverLine.handover_id,
            )
            .where(SubscriptionHandover.contract_id == subscription)
        ).all()
        (billed_to,) = (x.last_day for x in lines if x.part == "line")
        (use_to,) = (x.last_day for x in lines if x.part == "usage")
    assert billed_to is not None

    # ---- the new one: the same service, so far charged elsewhere
    _theirs, new_key, new_subscription, new_service = _installation(
        there, charged=False
    )
    _says(there, new_key, new_subscription, answer="elsewhere")
    _charges_use(there, new_service, last_month)
    began = last_month if read_the_whole_month else this_month + timedelta(days=1)
    new_use = _ReadFrom(new_service, began)
    # what "Who charges it" shows before the new one takes the charging
    said_of = _shown(there, new_use, new_subscription, billed_to)
    assert ("NOT read" not in said_of) is read_the_whole_month
    assert "read here from its first day" in said_of
    taking = {
        "answer": "last_day",
        "last_day": billed_to.isoformat(),
        "usage_day": use_to.isoformat(),
        "one_time": "elsewhere",
    }
    bind_use(new_use)
    try:
        if not read_the_whole_month:
            # D-1320: refused until somebody says nobody charges this month
            with pytest.raises(ActionRefused) as refused:
                _says(there, new_key, new_subscription, **taking)
            assert refused.value.word == handover.USE_GAP
            taking["use_gap"] = "nobody"
        _says(there, new_key + ":taken", new_subscription, **taking)
    finally:
        bind_use(None)
    assert _run(there, new_use) == []  # last month is the old one's

    class _Later(datetime):
        @classmethod
        def now(cls, tz=None):
            # the 2nd of the next month: 35 days on is, from the 28th,
            # the month after it
            first = datetime.now(tz).replace(day=1) + timedelta(days=32)
            return first.replace(day=2, hour=12, minute=0)

    monkeypatch.setattr(jobs, "datetime", _Later)
    expected = [this_month] if read_the_whole_month else []
    assert _run(there, new_use) == expected
    assert _run(there, new_use) == expected  # once
    assert _run(cast, old_use) == [last_month]  # the old one asks nothing more

    # ---- the line's own price (D-1300): the new one asks the next period, from
    # the day after the last billed one, once; the old one never again
    day_after = billed_to + timedelta(days=1)
    with there.staff("desk", SAYS) as ctx:
        when = company_midnight(ctx.db, ctx.tenant_id, day_after)
    when += timedelta(hours=12)
    (asked,) = _asks(there, new_subscription, when)
    with there.staff("desk", SAYS) as ctx:
        starts = company_day(ctx.db, ctx.tenant_id, asked.starts_at)
        assert starts == day_after
        answer = charge_state(ctx.db, ctx.tenant_id, asked.key)
        assert answer is not None and answer.invoice_id is not None
    assert _asks(there, new_subscription, when) == []
    assert _asks(cast, subscription, when) == []
    assert _asks(cast, subscription, when + timedelta(days=40)) == []
    if not read_the_whole_month:
        with there.staff("desk", SAYS) as ctx:
            state = ctx.db.scalar(
                select(UsageMonth.state).where(
                    UsageMonth.service_id == new_service,
                    UsageMonth.period_start == this_month,
                )
            )
        assert state == MonthState.not_read

"""A customer with extra use and a credit not yet given, handed to another
system in the middle of a month (D-1229 to D-1232): every month of use is
charged once, here or there, and the credit is given once. With a real
database, by what the pages offer.

The other system is not run: its books are what it is told by this one's record,
"theirs from the day after the last day of extra use". How much was used is a
stand-in for the usage module. Written new, not run.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charge_state, charging_switch
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions import handover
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
from dotmac_usage_rating.credits import key_of
from dotmac_usage_rating.definitions import APPROVE
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    CreditState,
    RatedUsageObligation,
    UsageAllowance,
    UsageCredit,
)
from dotmac_usage_rating.periods import bind_use
from dotmac_usage_rating.service import create_rating_rule
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, of
from tests.scenarios.service_of import make_service
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)
from tests.test_subscription_handover_walks import (
    SAYS,
    cast,  # noqa: F401  (fixture)
)

_GB = 1_000_000_000


class _Used:
    """13 GB every month, until a month is counted again."""

    def __init__(self, service: UUID) -> None:
        self.service = service
        self.counted: dict[date, int] = {}

    def used_bytes(self, db, tenant_id, service_id, first, last) -> int:
        return self.counted.get(first, 13 * _GB)

    def services(self, db, tenant_id) -> list[UUID]:
        return [self.service]

    def others_days(self, *said) -> list[date]:
        return []

    def countable_from(self, db, tenant_id) -> None:
        return None

    def first_read(self, db, tenant_id, service_id) -> date:
        return date.min

    def read_up_to(self, db, tenant_id) -> datetime:
        return datetime(9999, 1, 1, tzinfo=UTC)  # everything has been counted

    def unclear_bytes(self, *said) -> int:
        return 0

    def unread_days(self, *said) -> list:
        return []


def _invoiced_months(ctx) -> list[date]:
    """This system's books: each month of extra use it has an invoice for."""
    found = []
    for row in ctx.db.scalars(
        select(RatedUsageObligation).where(
            RatedUsageObligation.tenant_id == ctx.tenant_id
        )
    ):
        answer = charge_state(ctx.db, ctx.tenant_id, key_of(row.id))
        if answer is not None and answer.invoice_id is not None:
            found.append(date.fromisoformat(row.usage_reference.split(":")[1]))
    return sorted(found)


def test_handed_over_with_use_and_a_credit(
    cast: Cast,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = Held()
    key = f"use:{held.run}"
    invoiced(cast, held, key, "postpaid")
    service = make_service(cast, held, key)
    subscription = UUID(held.ids["subscription"])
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

    with cast.staff("desk", SAYS) as ctx:
        for spec, value in (
            (HANDOVER_ALLOWED, True),
            (settings.CHARGE_USAGE, True),
            (settings.CHARGE_FROM, last_month.isoformat()),
            (settings.GRACE_DAYS, 0),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"w-{held.run[:8]}",
                "data",
                "GB",
                Decimal("1.00"),
                "NGN",
                datetime.now(UTC) - timedelta(days=90),
            ),
        )
        allowance = uuid4()
        ctx.db.add(
            UsageAllowance(
                id=allowance,
                tenant_id=ctx.tenant_id,
                service_id=service,
                customer_id=ctx.db.get(ServiceInstance, service).customer_id,
                included_bytes=10 * _GB,
                rule_id=rule.id,
                effective_from=last_month,
                origin=AllowanceOrigin.service,
                price_per_gigabyte=Decimal(1),
                currency="NGN",
            )
        )
    used = _Used(service)
    bind_use(used)

    def hand_over(once: str) -> None:
        with cast.staff("desk", SAYS) as ctx:
            carry_out(
                ctx,
                SubscriptionContract,
                "charged_by",
                subscription,
                key=f"{key}:{once}",
                values={"answer": "elsewhere", "why": "moved"},
            )

    try:
        with pytest.raises(ActionRefused) as early:  # last month not worked out
            hand_over("too early")
        assert early.value.word == handover.LAST_OPEN
        cast.run_job("usage_rating", "rate_usage")
        with cast.staff("desk", SAYS) as ctx:
            assert _invoiced_months(ctx) == [last_month]

        # counted again, lower: a person gives the difference back
        used.counted[last_month] = 11 * _GB
        with cast.staff("desk", of(CHARGE) | {APPROVE}) as ctx:
            carry_out(
                ctx,
                UsageAllowance,
                "settle_difference",
                allowance,
                key=f"{key}:settle",
            )
        with cast.staff("desk", SAYS) as ctx:  # given at the press
            (credit,) = ctx.db.scalars(select(UsageCredit)).all()
            assert (credit.state, credit.gigabytes) == (CreditState.credited, 2)
            shown = handover_preview(
                ctx, str(subscription), {"answer": "elsewhere", "why": "moved"}
            )
        kept = this_month - timedelta(days=1)
        assert f"say {kept:%d %B %Y} there" in shown.rows[0][-1]
        hand_over("now")

        # the running month is over: nothing of it is asked here
        class _Later(datetime):
            @classmethod
            def now(cls, tz=None):
                # the 2nd of the next month: 35 days on is, from the 28th,
                # the month after it
                first = datetime.now(tz).replace(day=1) + timedelta(days=32)
                return first.replace(day=2, hour=12, minute=0)

        monkeypatch.setattr(jobs, "datetime", _Later)
        cast.run_job("usage_rating", "rate_usage")
        with cast.staff("desk", SAYS) as ctx:
            here = _invoiced_months(ctx)
            (usage_line,) = ctx.db.scalars(
                select(SubscriptionHandoverLine)
                .join(
                    SubscriptionHandover,
                    SubscriptionHandover.id == SubscriptionHandoverLine.handover_id,
                )
                .where(
                    SubscriptionHandover.contract_id == subscription,
                    SubscriptionHandoverLine.part == "usage",
                )
            ).all()
            assert len(ctx.db.scalars(select(UsageCredit)).all()) == 1
    finally:
        bind_use(None)
    theirs_from = usage_line.last_day + timedelta(days=1)
    there = [month for month in (last_month, this_month) if month >= theirs_from]
    assert here == [last_month] and there == [this_month]

"""Use is counted to the service that held the login when it was used: a
customer's service ends, the next one gets the same login, and what the server
reports before and after goes to each. The plan's allowance reaches the new
service, the customer reads what is used and is told once at the share the
company set.

The login server's records are written as its collector writes them; no server
is contacted. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.models import AccessLoginMove
from dotmac_network_access.service import record_accounting
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_template_studio.models import NoticeMessage
from dotmac_usage.models import UsageDay
from dotmac_usage_rating.models import UsageAllowance
from dotmac_usage_rating.month_use import used_column
from sqlalchemy import func, select

from tests.scenarios.internet_service import (
    another_service,
    internet_service,
    login_of,
)
from tests.scenarios.journey import Held, Missing, carry_out, gap, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import LEAVING

_GB = 1_000_000_000


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _reports(
    cast: Cast,
    held: Held,
    login: str,
    session: str,
    used: int,
    *,
    later: timedelta = timedelta(),
) -> None:
    """One session that stopped, with ``used`` bytes read, told twice."""
    seen = datetime.now(UTC) + later
    record = RecordAccounting(
        login,
        "nas-a",
        f"{session}-{held.run[:8]}",
        "stop",
        used,
        0,
        60,
        "walk",
        seen,
        f"{session}-{held.run}",
        # the row's own start: without it the start isn't established
        started_at=seen - timedelta(seconds=60),
    )
    for _ in range(2):
        with cast.staff("collector", frozenset()) as ctx:
            record_accounting(ctx.db, tenant_id=ctx.tenant_id, command=record)


def _used(cast: Cast, service: UUID) -> int:
    with cast.staff("collector", frozenset()) as ctx:
        return int(
            ctx.db.scalar(
                select(func.coalesce(func.sum(UsageDay.total_bytes), 0)).where(
                    UsageDay.tenant_id == ctx.tenant_id,
                    UsageDay.service_id == service,
                )
            )
        )


@pytest.mark.journey("J23")
def test_use_follows_who_held_the_login(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    old = internet_service(cast, held, key)

    # the price of extra data and what the plan includes: the administrator's
    # customer service sets no price
    with (
        pytest.raises(ActionForbidden, match=r"^create$"),
        cast.acting("agent", "agent") as ctx,
    ):
        make(ctx, held, f"{key}:agent", "refused", "usage_price", given=_price(held))
    with cast.acting("commercial", "commercial_manager") as ctx:
        make(ctx, held, f"{key}:price", "price", "usage_price", given=_price(held))
    with cast.acting("commercial", "commercial_manager") as ctx:
        make(
            ctx,
            held,
            f"{key}:includes",
            "includes",
            "plan_allowance",
            given={
                "plan_code": f"plan-{held.run[:8]}",
                "included_bytes": str(_GB),
                "most_extra_bytes": str(_GB),
                "price_code": f"extra-{held.run[:8]}",
                "effective_from": ctx.now.date().isoformat(),
            },
        )

    with cast.staff("office", frozenset()) as ctx:
        login = login_of(ctx, old)
        name, login_id = login.username, login.id
    _reports(cast, held, name, "before", 3 * _GB)

    # the service ends and the customer takes it again: the same login
    subscription = UUID(held.ids["subscription"])
    with cast.staff("front", LEAVING) as ctx:
        carry_out(
            ctx,
            SubscriptionContract,
            "end",
            subscription,
            key=f"{key}:end",
            reason="Moving plan",
        )
    cast.run_job("services", "run_services")
    new = another_service(cast, held, f"{key}:again")
    with cast.staff("office", frozenset()) as ctx:
        login = login_of(ctx, new)
        assert (login.id, login.username) == (login_id, name), "another login"
        (move,) = ctx.db.scalars(select(AccessLoginMove)).all()
        assert move.former_service_ref == str(old)
    # begun after the move: a session that began before it is nobody's
    after = timedelta(minutes=2)
    _reports(cast, held, name, "after", _GB * 9 // 10, later=after)

    # counted once each, to whoever held the login then
    for _ in range(2):
        cast.run_job("usage", "count_usage")
    assert _used(cast, old) == 3 * _GB, "use before the move left its service"
    assert _used(cast, new) == _GB * 9 // 10, "use after the move is not the new one's"

    # the allowance reaches the running service; the customer reads it
    cast.run_job("usage_rating", "settle_orders")
    with cast.staff("office", frozenset({"usage_rating.allowance.read"})) as ctx:
        (allowance,) = ctx.db.scalars(
            select(UsageAllowance).where(UsageAllowance.service_id == new)
        ).all()
        held.ids["allowance"] = str(allowance.id)
        (day,) = ctx.db.scalars(
            select(UsageDay.id).where(UsageDay.service_id == new)
        ).all()
        held.ids["day"] = str(day)
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
    with cast.outside("customer", party) as ctx:
        sees(ctx, "usage_allowance", held.ids["allowance"])
        sees(ctx, "usage_day", held.ids["day"])
        shown = used_column(ctx.db, TenantScope(ctx.tenant_id), [allowance.id], None)
        assert shown == {allowance.id: "0.9 GB"}

    # past 80 percent: told once, however often the job runs
    for _ in range(2):
        cast.run_job("usage_rating", "warn_usage")
    with cast.staff("office", frozenset()) as ctx:
        told = ctx.db.scalar(
            select(func.count())
            .select_from(NoticeMessage)
            .where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.dedupe_key.contains(f"usage:{new}:"),
            )
        )
        assert told == 1, told
    raise Missing(
        "usage and fair use, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "usage rating",
                    "fair-use rules that slow a line down and lift it again "
                    "(ruled: after the push)",
                ),
                gap("usage", "the customer's graphs of use"),
            )
        )
    )


def _price(held: Held) -> dict[str, str]:
    # a price starts today at the earliest
    start = datetime.now(UTC).replace(hour=0, minute=0)
    return {
        "code": f"extra-{held.run[:8]}",
        "unit_price": "1.00",
        "currency": "NGN",
        "effective_from": start.strftime("%Y-%m-%dT%H:%M"),
    }

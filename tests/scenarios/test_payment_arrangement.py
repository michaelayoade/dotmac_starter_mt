"""An overdue customer is given time: the invoice is split in two dated parts and
the stop does not come while the arrangement stands.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_collections.chasing_models import ChasingCase
from dotmac_collections.models import PaymentArrangement
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CHASER, RECEIVE, of
from tests.scenarios.selling import _pay
from tests.scenarios.test_overdue_and_cut_off import chase, chasing_on


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J39")
def test_time_to_pay_is_agreed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    chasing_on(cast)
    chase(cast, 4)
    today = datetime.now(UTC).date()
    parts = "\n".join(f"{today + timedelta(days=days)} 53.75" for days in (15, 30))
    # agreeing in parts asks the person's own grant
    cast.hired("arranger", "head_of_finance")
    with cast.staff("arranger", of(CHASER)) as ctx:
        case = ctx.db.scalars(
            select(ChasingCase).where(
                ChasingCase.tenant_id == ctx.tenant_id,
                ChasingCase.account_id == UUID(held.ids["account_of_customer"]),
            )
        ).one()
        case_id = case.id
        carry_out(
            ctx,
            ChasingCase,
            "arrange",
            case_id,
            key=f"{key}:arrange",
            values={"parts": parts, "invoices": ""},
        )
    chase(cast, 14)
    with cast.staff("chaser", of(CHASER)) as ctx:
        arrangement = ctx.db.scalars(
            select(PaymentArrangement).where(
                PaymentArrangement.tenant_id == ctx.tenant_id
            )
        ).one()
        assert arrangement, "no arrangement was kept"
        assert (
            ctx.db.get(ChasingCase, case_id).stopped_at is None
        ), "stopped while the arrangement stands"
    # the first part is paid; the second is not
    held.ids["pay_amount"] = "53.75"
    with cast.staff("desk", of(RECEIVE)) as ctx:
        _pay(ctx, held, f"{key}:first_part")
    for days, broken in ((20, False), (40, True)):
        chase(cast, days)
        with cast.staff("chaser", of(CHASER)) as ctx:
            row = ctx.db.scalars(select(PaymentArrangement)).one()
            assert (row.lifecycle == "defaulted") is broken, (days, row.lifecycle)
    with cast.staff("chaser", of(CHASER)) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("53.75")

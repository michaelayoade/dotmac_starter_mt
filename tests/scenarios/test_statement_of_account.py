"""A statement of account: a customer who paid and was charged is stated as
owing nothing, and the statement is made.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from uuid import UUID

import pytest
from dotmac_billing.account_statement import (
    GetAccountStatementV1,
    get_account_statement,
)
from dotmac_billing.models import BillingAccount
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Currency
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import STATEMENT, of
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E15")
def test_a_statement_of_account(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    account = UUID(held.ids["account_of_customer"])
    first = datetime.now(UTC).date() - timedelta(days=1)
    last = first + timedelta(days=2)
    with cast.staff("finance", of(STATEMENT)) as ctx:
        scope = TenantScope(ctx.tenant_id)
        said = get_account_statement(
            ctx.db,
            scope=scope,
            request=GetAccountStatementV1(
                scope,
                account,
                Currency("NGN", 2),
                datetime.combine(first, time.min, UTC),
                datetime.combine(last + timedelta(days=1), time.min, UTC),
            ),
        )
        assert said.lines, "the payment and the charge are not on it"
        assert said.opening.receivable.amount == 0
        assert said.closing.receivable.amount == 0, "a paid customer owes"
        assert said.closing.available_credit.amount == 0, "paid money is left over"
    with cast.staff("finance", of(STATEMENT)) as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "statement_pdf",
            account,
            key=f"{key}:statement",
            values={"first_day": first.isoformat(), "last_day": last.isoformat()},
        )

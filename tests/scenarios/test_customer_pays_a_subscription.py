"""A customer pays for a subscription: charging is switched on and the charge is
the run's. A postpaid customer owes one invoice a period; a prepaid one with too
little money owes nothing and the charge waits for the money. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from sqlalchemy import select

from tests.scenarios.books import HEAD, open_ahead
from tests.scenarios.charging_pressed import (
    charge_services,
    periods,
    run_charges,
    waiting_is_paid,
)
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, balance
from tests.scenarios.selling import _pay

#: The money checks this journey has to answer.
ANSWERED = {1, 2, 3, 4, 6, 7, 9, 12}
_CLERK = ("money clerk", "receivables_clerk")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _stands(cast: Cast, held: Held) -> tuple[set[UUID], Decimal, Decimal]:
    """The account's documents, what it owes, and its credit (a credit is
    negative)."""
    with cast.acting("accountant", "accountant") as ctx:
        documents = set(
            ctx.db.scalars(
                select(BillingDocument.id).where(
                    BillingDocument.tenant_id == ctx.tenant_id,
                    BillingDocument.billing_account_id
                    == UUID(held.ids["account_of_customer"]),
                )
            )
        )
        return (
            documents,
            balance(ctx, held.ids["account:receivable"]),
            balance(ctx, held.ids["account:customer_credit"]),
        )


def _whole(cast: Cast) -> None:
    with cast.acting("accountant", "accountant") as ctx:
        assert_money_whole(ctx.db, cast.organisation, expected=ANSWERED)


@pytest.mark.journey("J33")
def test_a_customer_pays_for_a_subscription(cast: Cast, reaches_nobody: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid", service=True, by_run=True)
    with cast.acting(*HEAD) as ctx:
        open_ahead(ctx, held, 33, f"{key}:ahead")
    owed = Decimal(TOTAL)
    [first] = periods(cast, held)
    one = ({first.invoice_id}, owed, 0)
    assert _stands(cast, held) == one
    run_charges(cast)
    assert _stands(cast, held) == one, "the same period was charged twice"

    run_charges(cast, later=timedelta(days=32))
    _, second = periods(cast, held)
    assert second.invoice_id and second.invoice_id != first.invoice_id, second
    two = ({first.invoice_id, second.invoice_id}, 2 * owed, 0)
    assert _stands(cast, held) == two
    run_charges(cast, later=timedelta(days=32))
    assert _stands(cast, held) == two, "the same period was charged twice"
    _whole(cast)


@pytest.mark.journey("J33")
@pytest.mark.journey("J35")
def test_a_prepaid_customer_with_too_little_money(
    cast: Cast, reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "prepaid", charged=False)

    def pays(amount: str, step: str) -> None:
        held.ids["pay_amount"] = amount
        with cast.acting(*_CLERK) as ctx:
            _pay(ctx, held, f"{key}:{step}")
        waiting_is_paid(cast)

    def waits() -> None:
        [only] = periods(cast, held)
        assert only.state == "waiting" and not only.invoice_id, only

    # no money
    charge_services(cast, held, key)
    run_charges(cast)
    waits()
    assert _stands(cast, held) == (set(), 0, 0)

    # not enough
    pays("50.00", "part")
    waits()
    assert _stands(cast, held) == (set(), 0, Decimal("-50.00"))

    # enough
    pays("57.50", "rest")
    [first] = periods(cast, held)
    assert first.invoice_id, first
    paid = ({first.invoice_id}, 0, 0)
    assert _stands(cast, held) == paid
    run_charges(cast)
    waiting_is_paid(cast)
    assert _stands(cast, held) == paid, "the same period was charged twice"
    _whole(cast)

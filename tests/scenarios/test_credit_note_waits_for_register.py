"""A prepaid payment bounces while nobody keeps the tax register, so the credit
note waits. Somebody credits part of the invoice before the job writes it, the
job writes the rest, and that person's note is then voided: the invoice is open
again for what the waiting note never held, and a money check says so.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import money_checks, tax_back
from dotmac_billing.models import CreditWait
from dotmac_billing.money_commands import CreditInvoice, GiveMoneyBack, VoidDocument
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select, text

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.providers import without
from tests.scenarios.selling import billing, money
from tests.scenarios.test_transfer_proof import invoice_of

RIGHTS = frozenset(
    {
        "billing.invoice.read",
        "billing.invoice.credit",
        "billing.invoice.void",
        "billing.payment.give_back",
        "billing.payment.bounce",
    }
)
_CHECK = "billing.smaller_credit_note_left_open"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_an_invoice_left_open_by_a_smaller_waiting_note_is_listed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "prepaid")

    def listed() -> list[Decimal]:
        check = next(c for c in money_checks.CHECKS if c.code == _CHECK)
        with cast.staff("finance", RIGHTS) as ctx:
            found = ctx.db.execute(text(check.sql), {"tenant_id": ctx.tenant_id})
            return [row.amount for row in found]

    with (
        without(tax_back, tax_back.SALE_TAX_POINT),
        cast.staff("finance", RIGHTS) as ctx,
    ):
        billing(
            ctx,
            "billing.payment.bounce",
            GiveMoneyBack(
                settlement_id=UUID(held.ids["settlement"]),
                amount=money(TOTAL),
                occurred_at=ctx.now,
                source_ref=f"{key}:bounce",
                reason="bounced",
                actor_ref=str(ctx.actor_id),
                never_came_in=True,
            ),
            f"{key}:bounce",
        )
    with cast.staff("finance", RIGHTS) as ctx:
        invoice = invoice_of(ctx, held)
        wait = ctx.db.scalars(select(CreditWait)).one()
        assert wait.amount == Decimal(TOTAL) and wait.ended_at is None
        by_hand = billing(
            ctx,
            "billing.invoice.credit",
            CreditInvoice(
                invoice_id=invoice,
                total=money("50.00"),
                occurred_at=ctx.now,
                source_ref=f"{key}:by-hand",
                reason="goodwill",
                actor_ref=str(ctx.actor_id),
            ),
            f"{key}:by-hand",
        )
    cast.run_job("billing", "credit_waits")
    assert listed() == [], "nothing is open: both notes stand"

    with cast.staff("finance", RIGHTS) as ctx:
        billing(
            ctx,
            "billing.invoice.void",
            VoidDocument(
                document_id=by_hand,
                actor_ref=str(ctx.actor_id),
                occurred_at=ctx.now,
                source_ref=f"{key}:void",
            ),
            f"{key}:void",
        )
    assert listed() == [Decimal("50.00")]

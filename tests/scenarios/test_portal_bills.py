"""A customer sees their bills: they download their own invoice and the receipt
of their own payment from their portal. Another customer's are not there, and a
payment that did not come in has no receipt. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.customer_view import PAYMENT as PAYMENT_RECORD
from dotmac_billing.invoice_page import INVOICE as INVOICE_RECORD
from dotmac_billing.models import BillingDocument, ConfirmedSettlement
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.doctype_resource import paper_of
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import page_of, take_paper
from tests.scenarios.roles import BOUNCE, FINANCE
from tests.scenarios.selling import _pay

INVOICE = "billing.billing_invoice"
PAYMENT = "billing.billing_payment"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J43")
def test_a_customer_takes_their_invoice_and_receipt(cast: Cast) -> None:
    mine, theirs = Held(), Held()
    invoices: list[UUID] = []
    for held in (mine, theirs):
        key = f"walk:{held.run}"
        invoiced(cast, held, key, "postpaid", beside=None if held is mine else mine)
        with cast.staff("finance", FINANCE) as ctx:
            _pay(ctx, held, f"{key}:pay")
            invoices.append(
                ctx.db.scalars(
                    select(BillingDocument.id).where(
                        BillingDocument.billing_account_id
                        == UUID(held.ids["account_of_customer"]),
                        BillingDocument.lifecycle == "issued",
                    )
                ).one()
            )
    with cast.staff("finance", FINANCE) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(mine.ids["customer"])).party_id
    own, other = UUID(mine.ids["settlement"]), UUID(theirs.ids["settlement"])

    with cast.outside("customer", party) as ctx:
        assert "Download receipt" in page_of(ctx, PAYMENT, own)
        for item, record, paper in (
            (INVOICE_RECORD, invoices[0], "download"),
            (PAYMENT_RECORD, own, "receipt_copy"),
        ):
            made = paper_of(ctx, item, paper, record)
            assert made.body.startswith(b"%PDF"), (paper, made.name)
        for code, record, paper in (
            (INVOICE, invoices[1], "download"),
            (PAYMENT, other, "receipt_copy"),
        ):
            with pytest.raises(NotFoundError):
                take_paper(ctx, code, record, paper)

    # part of it is taken back: no receipt by any road, and it says which part
    def bounce(back: str, name: str) -> None:
        with cast.staff("finance", BOUNCE) as ctx:
            carry_out(
                ctx,
                ConfirmedSettlement,
                "bounced",
                own,
                key=f"walk:{mine.run}:{name}",
                values={"back": back, "why": "Made-up: the bank returned it"},
            )

    def refused(word: str) -> None:
        with cast.outside("customer", party) as ctx:
            with pytest.raises(ActionRefused) as said:
                paper_of(ctx, PAYMENT_RECORD, "receipt_copy", own)
            assert word in str(said.value.word), said.value.word
        with cast.staff("finance", FINANCE) as ctx:
            for action in ("pdf", "send"):
                with pytest.raises(ActionRefused):
                    carry_out(
                        ctx,
                        ConfirmedSettlement,
                        action,
                        own,
                        key=f"walk:{mine.run}:{word}:{action}",
                    )

    bounce("40", "part")
    refused("Part of this payment")
    bounce("", "rest")
    refused("Nothing of this payment")

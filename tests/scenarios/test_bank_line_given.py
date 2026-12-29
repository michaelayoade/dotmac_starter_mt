"""A statement line given to a customer by hand, for an invoice (D-2240).

A postpaid invoice of 107.50 and one bank line of the same money. The receipt is
matched with the invoice's number: with the line left whole, and with a part
typed first. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows.bank_money import BankReceipt, ReceiptStatus
from sqlalchemy import select

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_transfer_proof import invoice_of, statement_line


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.parametrize("typed", [False, True])
def test_a_line_is_matched_to_an_invoice(cast: Cast, typed: bool) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    line_id = statement_line(cast, held, key)
    with cast.acting_first() as ctx:
        make(
            ctx,
            held,
            f"{key}:receipt",
            "receipt",
            "bank_receipt",
            given={
                "statement_line_id": str(line_id),
                "billing_account_id": held.ids["account_of_customer"],
            },
        )
        if typed:
            # the receipt's form has no lines: a part by its own New
            make(
                ctx,
                held,
                f"{key}:part",
                "part",
                "bank_receipt_part",
                given={
                    "receipt_id": held.ids["receipt"],
                    "amount": TOTAL,
                    "settlement_id": "",
                    "order_number": "",
                    "note": "",
                },
            )
        number = ctx.db.scalar(
            select(BillingDocument.document_number).where(
                BillingDocument.id == invoice_of(ctx, held)
            )
        )
    with cast.acting_first() as ctx:
        carry_out(
            ctx,
            BankReceipt,
            "match",
            UUID(held.ids["receipt"]),
            key=f"{key}:match",
            values={"invoice_number": number},
        )
    with cast.acting_first() as ctx:
        row = ctx.db.get(BankReceipt, UUID(held.ids["receipt"]))
        assert row.status == ReceiptStatus.MATCHED
        assert balance(ctx, held.ids["account:receivable"]) == 0, "not paid"

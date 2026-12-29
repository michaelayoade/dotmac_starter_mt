"""Billing case (finding F2): an invoice with VAT is voided while nobody keeps
the tax register. The void is refused, or the correction is kept and the
register has it afterwards. Expected to fail until repaired.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import tax_back
from dotmac_billing.models import BillingDocument
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import func, select

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.providers import switched_off, without
from tests.scenarios.roles import FINANCE
from tests.scenarios.test_transfer_proof import invoice_of

RIGHTS = frozenset({"billing.invoice.read", "billing.invoice.void"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
def test_the_tax_is_not_left_behind(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")

    def kept() -> int:
        with cast.staff("finance", RIGHTS) as ctx:
            return ctx.db.scalar(select(func.count()).select_from(TaxDeterminationSet))

    before = kept()
    refused = False
    try:
        with (
            without(tax_back, tax_back.SALE_TAX_POINT),
            cast.staff("finance", RIGHTS) as ctx,
        ):
            carry_out(
                ctx,
                BillingDocument,
                "void",
                invoice_of(ctx, held),
                key=f"{key}:void",
                values={"why": "Raised in error", "again": ""},
            )
    except ActionRefused as said:  # the register's absence, no other reason
        assert said.word is not None, said.reason
        assert said.word.message_id.endswith("tax_register_absent"), said.reason
        refused = True
    assert refused or kept() > before, "voided, and the sale's VAT still stands"


@pytest.mark.journey("J40")
def test_a_part_credit_and_its_cancelling_wait_for_the_register(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    head = ("head of finance", "head_of_finance")
    with cast.acting(*head) as ctx:
        invoice = invoice_of(ctx, held)

    def press(record: UUID, action: str, once: str, **values: str) -> None:
        with cast.acting(*head) as ctx:
            carry_out(
                ctx,
                BillingDocument,
                action,
                record,
                key=f"{key}:{once}",
                values=values,
            )

    def part(once: str) -> None:
        press(
            invoice,
            "credit",
            once,
            line="",
            amount="53.75",
            ticket="",
            why="Outage",
        )

    def owed() -> Decimal:
        with cast.staff("finance", FINANCE) as ctx:
            return balance(ctx, held.ids["account:receivable"])

    part("first")
    with cast.acting(*head) as ctx:
        note = ctx.db.scalars(
            select(BillingDocument.id).where(
                BillingDocument.credits_document_id == invoice
            )
        ).one()
    assert owed() == Decimal("53.75")

    with switched_off("tax"):
        for once, attempt in (
            ("second", lambda: part("second")),
            (
                "cancel",
                lambda: press(note, "void", "cancel", why="Given twice", again=""),
            ),
        ):
            with pytest.raises(ActionRefused) as said:
                attempt()
            assert said.value.word is not None, (once, said.value.reason)
            assert said.value.word.message_id.endswith("tax_register_absent"), once
    assert owed() == Decimal("53.75"), "refused, and something was booked"

    press(note, "void", "cancel again", why="Given twice", again="")
    assert owed() == Decimal(TOTAL), "the credit was not taken back"
    part("third")
    assert owed() == Decimal("53.75")

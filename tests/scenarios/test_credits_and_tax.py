"""Tax case: a taxed invoice is credited half, then half again, and one credit
is taken back. The receivable, the income and the return agree.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_tax import returns, service
from dotmac_tax.models import TaxReturn
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    BY_HAND,
    CREDIT,
    FINANCE,
    SETUP,
    TAX_OFFICER,
    of,
)
from tests.scenarios.test_invoice_by_hand import _draft
from tests.scenarios.test_transfer_proof import invoice_of
from tests.scenarios.test_vat_return import _by_side, _NextMonth, _sale


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
def test_register_receivable_and_ledger_agree(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    definition = _sale(cast, held, key, _by_side)
    today = datetime.now(UTC).date()
    rights = of(CREDIT, ("billing.invoice.void",))
    with cast.staff("finance", rights) as ctx:
        invoice = invoice_of(ctx, held)
    notes = []
    for number in ("first", "second"):
        with cast.staff("finance", rights) as ctx:
            carry_out(
                ctx,
                BillingDocument,
                "credit",
                invoice,
                key=f"{key}:{number}",
                values={"line": "", "amount": "53.75", "ticket": "", "why": "Outage"},
            )
            (note,) = set(
                ctx.db.scalars(
                    select(BillingDocument.id).where(
                        BillingDocument.credits_document_id == invoice
                    )
                )
            ) - set(notes)
            notes.append(note)
    with cast.staff("finance", rights) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "void",
            notes[1],
            key=f"{key}:back",
            values={"why": "Given twice", "again": ""},
        )
    end = _NextMonth.today() - timedelta(days=1)
    with cast.staff("setup", SETUP) as ctx:
        period = service.create_filing_obligation(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition_id=definition,
            obligation_ref=f"P-{held.run[:8]}",
            period_start=today.replace(day=1),
            period_end=end,
            due_on=end + timedelta(days=21),
            taxpayer_ref="made-up",
        ).id
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        with planted(returns, "date", _NextMonth):
            returns.make_return(ctx, period, {})
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal("53.75")
        assert balance(ctx, held.ids["account:revenue"]) == Decimal("-50.00")
    with cast.staff("tax officer", TAX_OFFICER) as ctx:
        made = ctx.db.scalars(
            select(TaxReturn).where(TaxReturn.obligation_id == period)
        ).one()
        # 3.75 still sold, less 3.00 on the purchase
        assert made.payable_amount == Decimal("0.75"), made.payable_amount


@pytest.mark.journey("J40")
def test_one_line_of_several_is_credited(cast: Cast) -> None:
    # by hand: the typed invoice is 200.00 (VAT 15.00) and 90.00 (VAT 6.75),
    # 311.75; the plan's 107.50 is owed beside it
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    _draft(cast, held, key)
    with cast.acting("desk", "receivables_clerk") as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    with cast.staff("desk", BY_HAND) as ctx:
        row = ctx.db.get(kind("invoice_draft").model, UUID(held.ids["draft"]))
        typed = row.invoice_id

    seen: set[UUID] = set()

    def credit(line: str, amount: str) -> BillingDocument:
        with cast.acting("head of finance", "head_of_finance") as ctx:
            carry_out(
                ctx,
                BillingDocument,
                "credit",
                typed,
                key=f"{key}:line:{line}",
                values={"line": line, "amount": amount, "ticket": "", "why": "Back"},
            )
            (note,) = [
                one
                for one in ctx.db.scalars(
                    select(BillingDocument).where(
                        BillingDocument.credits_document_id == typed
                    )
                )
                if one.id not in seen
            ]
            seen.add(note.id)
            return note

    def books() -> tuple[Decimal, Decimal]:
        with cast.staff("finance", FINANCE) as ctx:
            sold = balance(ctx, held.ids["account:revenue"]) + balance(
                ctx, held.ids["account:sales_discount"]
            )
            return balance(ctx, held.ids["account:receivable"]), sold

    # the second line, all of it
    note = credit("2", "")
    assert (note.grand_total, note.tax_total) == (Decimal("96.75"), Decimal("6.75"))
    assert books() == (Decimal("322.50"), Decimal("-300.00"))
    # half of the first: its own share of VAT, not the invoice's
    note = credit("1", "107.50")
    assert (note.grand_total, note.tax_total) == (Decimal("107.50"), Decimal("7.50"))
    assert books() == (Decimal("215.00"), Decimal("-200.00"))

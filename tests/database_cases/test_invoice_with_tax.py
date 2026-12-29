"""D-2183: an invoice with VAT is issued from its page, voided, credited, and the
credit taken back. Written, never run. Taking the credit back also needs D-2186.

The invoice is 100.00 and 7.50 VAT, typed and issued by a receivables clerk.
Modules: billing, tax, money_flows, accounting, customers.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import func, select

from tests.database_cases.shared import needs
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out, kind
from tests.scenarios.people import Cast

HEAD = ("head of finance", "head_of_finance")


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("billing", "tax", "money_flows", "accounting", "customers")


def _issued(cast: Cast) -> tuple[Held, UUID]:
    held = Held()
    key = f"case:{held.run}"
    invoiced(cast, held, key, contract="postpaid")
    with cast.staff("setup", frozenset()) as ctx:
        draft = kind("invoice_draft").model
        ident = UUID(held.ids[f"invoiced_draft:{key}"])
        invoice = ctx.db.get(draft, ident).invoice_id
    return held, invoice


def _sets(cast: Cast) -> int:
    with cast.staff("setup", frozenset()) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(TaxDeterminationSet)
            .where(TaxDeterminationSet.tenant_id == ctx.tenant_id)
        )


def _press(cast: Cast, held: Held, ident: UUID, action: str, **values: str) -> None:
    with cast.acting(*HEAD) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            action,
            ident,
            key=f"case:{held.run}:{action}:{ident}",
            values=values,
        )


def _notes(cast: Cast, invoice: UUID) -> list[tuple[UUID, Decimal]]:
    with cast.staff("setup", frozenset()) as ctx:
        row = BillingDocument
        return [
            (found.id, found.grand_total)
            for found in ctx.db.scalars(
                select(row).where(row.credits_document_id == invoice)
            )
        ]


def test_it_is_issued_and_its_tax_is_kept(cast: Cast) -> None:
    _, invoice = _issued(cast)
    assert invoice is not None and _sets(cast) == 1


def test_it_is_voided(cast: Cast) -> None:
    held, invoice = _issued(cast)
    _press(cast, held, invoice, "void", why="Raised in error", again="")


def test_it_is_credited_and_the_credit_taken_back(cast: Cast) -> None:
    held, invoice = _issued(cast)
    _press(cast, held, invoice, "credit", line="", amount="", why="Not delivered")
    ((note, total),) = _notes(cast, invoice)
    assert total == Decimal("107.50")
    _press(cast, held, note, "void", why="Raised in error", again="")

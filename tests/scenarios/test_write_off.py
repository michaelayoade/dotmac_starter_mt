"""An invoice that will not be paid is written off, and taken back when the
customer pays after all: what they owe goes to nothing and comes back.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_billing.invoice_page import _VAT
from dotmac_billing.models import BillingDocument
from dotmac_kernel.action_preview import PreviewAsked, asking
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_transfer_proof import invoice_of

RIGHTS = frozenset(
    {
        "billing.invoice.read",
        "billing.invoice.write_off",
        "billing.write_off.take_back",
        "accounting.account.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
def test_an_invoice_is_written_off_and_taken_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    said = {"amount_open": TOTAL, "vat": next(iter(_VAT)), "why": "Gone"}
    # shown first: the preview does nothing
    with (
        pytest.raises(PreviewAsked),
        cast.staff("finance", RIGHTS) as ctx,
        asking(""),
    ):
        carry_out(
            ctx,
            BillingDocument,
            "write_off",
            invoice_of(ctx, held),
            key=f"{key}:shown",
            values=said,
        )
    with cast.staff("finance", RIGHTS) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal(TOTAL)
    with cast.staff("finance", RIGHTS) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "write_off",
            invoice_of(ctx, held),
            key=f"{key}:off",
            values=said,
        )
    with cast.staff("finance", RIGHTS) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owed"
    with cast.staff("finance", RIGHTS) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "take_write_off_back",
            invoice_of(ctx, held),
            key=f"{key}:back",
            values={"why": "They paid"},
        )
    with cast.staff("finance", RIGHTS) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal(TOTAL)

"""A prepaid payment bounces while nobody keeps the tax register: the money is
taken back at once, the credit note waits, and a person can see that it does, on
the invoice's page and on the money check. With the register back the note is
written by itself and nothing is owed. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import money_checks, tax_back
from dotmac_billing.models import ConfirmedSettlement
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import text

from tests.scenarios.browser import browsers, said
from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.providers import without
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.test_transfer_proof import invoice_of

FINANCE = ("finance", "head_of_finance")
_WAITS = "Credit note waits for tax"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


@pytest.mark.journey("J40")
def test_the_waiting_credit_note_is_seen(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "prepaid")

    def waiting() -> list[Decimal]:
        code = "billing.credit_note_waits"
        check = next(c for c in money_checks.CHECKS if c.code == code)
        with cast.acting(*FINANCE) as ctx:
            found = ctx.db.execute(text(check.sql), {"tenant_id": ctx.tenant_id})
            return [row.amount for row in found]

    with cast.acting(*FINANCE) as ctx:
        income = balance(ctx, held.ids["account:revenue"])
        assert income == Decimal("-100.00")
        assert balance(ctx, held.ids["own:vat_due"]) == Decimal("-7.50")
    with (
        without(tax_back, tax_back.SALE_TAX_POINT),
        cast.acting(*FINANCE) as ctx,
    ):
        carry_out(
            ctx,
            ConfirmedSettlement,
            "bounced",
            UUID(held.ids["settlement"]),
            key=f"{key}:bounced",
            values={"back": "", "why": "The bank returned it"},
        )
    with cast.acting(*FINANCE) as ctx:
        invoice = invoice_of(ctx, held)
        assert balance(ctx, held.ids["account:cash"]) == 0, "the money still counts"
        assert balance(ctx, held.ids["account:revenue"]) == income, (
            "the income moved before a note was written"
        )
    assert waiting() == [Decimal(TOTAL)], "the check does not list what waits"

    with browsers(cast) as another:
        office = another()
        with mail_server(cast, database) as mail:
            reader = f"reader {held.run[:12]}"
            signs_in(cast, held, office, reader, "accountant", mail)
        address = f"/admin/records/billing_invoice/{invoice}"
        assert said(office.open(address), _WAITS), "nobody is shown that it waits"

        cast.run_job("billing", "credit_waits")

        assert not said(office.open(address), _WAITS), "written, and still waiting"
    assert waiting() == [], "written, and still listed"
    with cast.acting(*FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "a prepaid debt"
        assert balance(ctx, held.ids["account:revenue"]) == 0, "the income stands"
        assert balance(ctx, held.ids["account:cash"]) == 0
        assert balance(ctx, held.ids["own:vat_due"]) == 0, "the VAT did not come back"

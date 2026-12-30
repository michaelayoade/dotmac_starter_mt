"""An asset of 500,000 with two months not written off is said at month close;
then it is sold for 300,000: invoiced, seen by the money check while it waits,
and booked (D-2470). Written new, not run.

| Step | Code |
|---|---|
| the month's open items | month_end.standing, dotmac_assets.month |
| Make the sale invoice | sale._invoice, by the record's button |
| the money check | the registered check assets.sale_waiting |
| its VAT | the invoice, the ledger and the tax register |
| book | the disposal's step |
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting import month_end
from dotmac_billing.models import BillingDocument
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money_checks import money_checks
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import func, select

from tests.scenarios.books import open_account
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    ASSET_ACCOUNTANT,
    ASSET_APPROVER,
    ASSET_KEEPER,
    BY_HAND,
    CONTROLLER,
    FINANCE,
    SETUP,
)

COST, PRICE = Decimal("500000.00"), Decimal("300000.00")
VAT = Decimal("22500.00")  # 7.5% on top of the price
_SELLER = frozenset({*ASSET_ACCOUNTANT, *BY_HAND, "billing.account.read"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _waiting(ctx: ListContext) -> dict[str, Decimal]:
    """What the money check says of sales: the disposal, and the amount."""
    (check,) = (c for c in money_checks() if c.code == "assets.sale_waiting")
    return {row.record: row.amount for row in check.find(ctx.db, ctx.tenant_id)}


def _owed_and_vat(ctx: ListContext, held: Held) -> tuple[Decimal, ...]:
    """What customers owe and the VAT owed, in the ledger; then what the tax
    register holds of sales, before tax and the tax."""
    net, tax = ctx.db.execute(
        select(
            func.coalesce(func.sum(TaxDeterminationSet.net_amount), 0),
            func.coalesce(func.sum(TaxDeterminationSet.tax_amount), 0),
        ).where(
            TaxDeterminationSet.tenant_id == ctx.tenant_id,
            TaxDeterminationSet.transaction_side == "output",
        )
    ).one()
    return (
        balance(ctx, held.ids["account:receivable"]),
        -balance(ctx, held.ids["own:vat_due"]),
        Decimal(net),
        Decimal(tax),
    )


@pytest.mark.journey("E41")
def test_an_asset_in_use_is_sold(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    last = today.replace(day=1) - timedelta(days=1)
    month = last.replace(day=1)
    bought = (month - timedelta(days=1)).replace(day=1)
    invoiced(cast, held, key, "postpaid")

    with cast.staff("setup", SETUP) as ctx:
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
        sale = open_account(ctx, held, "asset_sales", "asset")
        upsert_by_key(
            ctx.db,
            SettingDomain("assets"),
            "disposal.sale_account_id",
            sale,
            tenant_id=ctx.tenant_id,
        )

    def press(who, rights, record, code, action, again="", **values):  # type: ignore[no-untyped-def]
        with cast.staff(who, rights) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}{again}",
                values=values,
            )

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Generators",
                "months": "50",
                "residual_percent": "0",
                **accounts,
            },
        )
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Generator", "acquired_on": bought.isoformat()},
        )
    press(
        "asset keeper",
        ASSET_KEEPER,
        "asset",
        "asset",
        "record_cost",
        category=held.ids["category"],
        cost=str(COST),
        currency="NGN",
    )
    press(
        "asset keeper",
        ASSET_KEEPER,
        "asset",
        "asset",
        "put_in_use",
        on=bought.isoformat(),
    )

    # two months of 10,000 not booked: last month's close says so
    with cast.staff("controller", CONTROLLER) as ctx:
        (open_,) = (
            item
            for item in month_end.standing(ctx.db, ctx.tenant_id, month, last)
            if item.code == "asset_write_off"
        )
        assert [words for words, *_ in open_.items] == [
            "Write-off not booked: 1 assets in NGN"
        ]

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:disposal",
            "disposal",
            "asset_disposal",
            given={
                "asset_id": held.ids["asset"],
                "method": "sale",
                "requested_on": today.isoformat(),
                "disposal_reason": "Sold",
                "proceeds": str(PRICE),
                "into": "sale",
            },
        )
    disposal = held.ids["disposal"]

    def draft() -> UUID | None:
        with cast.staff("asset accountant", ASSET_ACCOUNTANT) as ctx:
            return ctx.db.get(
                kind("asset_disposal").model, UUID(disposal)
            ).invoice_draft_id

    def invoice(again: str = "") -> None:
        press(
            "seller",
            _SELLER,
            "disposal",
            "asset_disposal",
            "make_invoice",
            again,
            buyer_account=held.ids["account_of_customer"],
            words="Sale of a generator",
            tax_category="std",
        )

    # not agreed yet: no invoice
    with pytest.raises(ActionRefused):
        invoice(":early")
    assert draft() is None
    press("asset approver", ASSET_APPROVER, "disposal", "asset_disposal", "approve")
    invoice()
    made = draft()
    # the same button once more: the one draft stays
    with pytest.raises(ActionRefused, match="invoice_made"):
        invoice(":again")
    assert draft() == made is not None
    with cast.staff("asset accountant", ASSET_ACCOUNTANT) as ctx:
        row = ctx.db.get(kind("asset_disposal").model, UUID(disposal))
        held.ids["draft"] = str(row.invoice_draft_id)
        assert disposal not in _waiting(ctx), "a draft carries no money yet"

    with cast.staff("finance", FINANCE) as ctx:
        before = _owed_and_vat(ctx, held)
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    with cast.staff("finance", FINANCE) as ctx:
        document = ctx.db.scalars(
            select(BillingDocument).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id
                == UUID(held.ids["account_of_customer"]),
                BillingDocument.subtotal == PRICE,
            )
        ).one()
        assert (document.tax_total, document.grand_total) == (VAT, PRICE + VAT)
        # the buyer owes the price and its VAT; ledger and register say the same
        sold = _owed_and_vat(ctx, held)
        moved = tuple(new - old for new, old in zip(sold, before, strict=True))
        assert moved == (PRICE + VAT, VAT, PRICE, VAT)
        assert balance(ctx, sale) == -PRICE
        assert _waiting(ctx)[disposal] == PRICE, "invoiced and not booked, not said"

    press("asset accountant", ASSET_ACCOUNTANT, "disposal", "asset_disposal", "book")
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, sale) == 0
        assert disposal not in _waiting(ctx), "a booked sale is said to be wrong"
        assert _owed_and_vat(ctx, held) == sold, "booking the sale moved its VAT"
        # the months written off and the loss together: what it cost, less the price
        lost = sum(
            balance(ctx, accounts[name])
            for name in ("expense_account_id", "gain_loss_account_id")
        )
        assert lost == COST - PRICE

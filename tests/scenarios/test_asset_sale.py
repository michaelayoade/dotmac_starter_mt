"""An asset sold on an invoice: the draft is made from its disposal, the
invoice is issued and the disposal booked, and the sale account is back to
nought, and the buyer pays. Made-up figures: cost 1,200.00, sold for 500.00
before VAT.
Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import FiscalPeriod
from dotmac_billing.invoice_draft import InvoiceDraft
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_kernel.booking import MonthRefused
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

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
from tests.scenarios.test_month_is_closed import _month

_SELLER = frozenset({*ASSET_ACCOUNTANT, *BY_HAND, "billing.account.read"})
_VOID = frozenset({"billing.invoice.read", "billing.invoice.void"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E41")
def test_a_sold_asset_leaves_the_sale_account_at_nought(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    bought = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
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

    def press(who, rights, record, code, action, **values):  # type: ignore[no-untyped-def]
        with cast.staff(who, rights) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}",
                reason=values.pop("reason", ""),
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
                "name": "Vehicles",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Van", "acquired_on": bought.isoformat()},
        )
    press(
        "asset keeper",
        ASSET_KEEPER,
        "asset",
        "asset",
        "record_cost",
        category=held.ids["category"],
        cost="1200.00",
        currency="NGN",
    )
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
                # early enough to be disposed of in the month before
                "requested_on": bought.isoformat(),
                "disposal_reason": "Sold",
                "proceeds": "500.00",
                "into": "sale",
            },
        )
    press("asset approver", ASSET_APPROVER, "disposal", "asset_disposal", "approve")
    press(
        "seller",
        _SELLER,
        "disposal",
        "asset_disposal",
        "make_invoice",
        buyer_account=held.ids["account_of_customer"],
        words="Sale of a van",
        tax_category="std",
    )
    with cast.staff("asset accountant", ASSET_ACCOUNTANT) as ctx:
        row = ctx.db.get(kind("asset_disposal").model, UUID(held.ids["disposal"]))
        held.ids["draft"] = str(row.invoice_draft_id)

    # not issued yet: the disposal can't be booked
    with pytest.raises(ConflictError, match="Issue the sale's invoice first"):
        press(
            "asset accountant", ASSET_ACCOUNTANT, "disposal", "asset_disposal", "book"
        )
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:issue", "draft", "invoice_draft", "issue")
    # an invoice that stands keeps the disposal from being cancelled
    with pytest.raises(ConflictError, match="Take the invoice back first"):
        press(
            "approver",
            ASSET_APPROVER,
            "disposal",
            "asset_disposal",
            "cancel",
            reason="The sale fell through",
        )

    # voided: the disposal reads it, and another invoice can be made
    with cast.staff("desk", BY_HAND) as ctx:
        invoice = ctx.db.get(InvoiceDraft, UUID(held.ids["draft"])).invoice_id
    with cast.staff("finance", _VOID) as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "void",
            invoice,
            key=f"{key}:void",
            values={"why": "Raised in error", "again": ""},
        )
    with pytest.raises(ConflictError, match="The sale's invoice was taken back"):
        press(
            "asset accountant", ASSET_ACCOUNTANT, "disposal", "asset_disposal", "book"
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, sale) == 0
    with cast.staff("seller", _SELLER) as ctx:
        carry_out(
            ctx,
            kind("asset_disposal").model,
            "make_invoice",
            UUID(held.ids["disposal"]),
            key=f"{key}:again",
            values={
                "buyer_account": held.ids["account_of_customer"],
                "words": "Sale of a van",
                "tax_category": "std",
            },
        )
        row = ctx.db.get(kind("asset_disposal").model, UUID(held.ids["disposal"]))
        held.ids["second"] = str(row.invoice_draft_id)
    assert held.ids["second"] != held.ids["draft"]
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:issue2", "second", "invoice_draft", "issue")
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, sale) == Decimal("-500.00"), "not on the sale account"

    # a closed month takes nothing: the disposal stays approved, nothing booked
    if bought.year == today.year:
        with cast.staff("controller", CONTROLLER) as ctx:
            month = UUID(str(ctx.db.scalars(_month(ctx.tenant_id, bought)).one().id))
            carry_out(ctx, FiscalPeriod, "close", month, key=f"{key}:close")
        # whatever says so
        with pytest.raises(MonthRefused):
            press(
                "asset accountant",
                ASSET_ACCOUNTANT,
                "disposal",
                "asset_disposal",
                "book",
                disposed_on=bought.isoformat(),
            )
        with cast.staff("finance", FINANCE) as ctx:
            assert balance(ctx, sale) == Decimal("-500.00")
            assert balance(ctx, accounts["gain_loss_account_id"]) == 0

    press("asset accountant", ASSET_ACCOUNTANT, "disposal", "asset_disposal", "book")
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, sale) == 0, "the proceeds count twice"
        # cost 1,200.00, nothing written off, 500.00 for it: a loss
        assert balance(ctx, accounts["gain_loss_account_id"]) == Decimal("700.00")

    # the money is received: the buyer's account is paid off
    with cast.staff("finance", FINANCE) as ctx:
        owed = balance(ctx, held.ids["account:receivable"])
        assert owed >= Decimal("500.00"), owed
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            UUID(held.ids["account_of_customer"]),
            key=f"{key}:received",
            values={
                "amount": str(owed),
                "paid_on": today.isoformat(),
                "reference": f"VAN-{held.run[:8]}",
            },
        )
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owed"
        assert balance(ctx, held.ids["account:cash"]) == owed

    # a copy of the invoice's draft leaves the asset's line out
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:copy", "draft", "invoice_draft", "copy")

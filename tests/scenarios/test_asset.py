"""An asset from its cost to being written off: registered, put in use, a month
written off, then scrapped by two more people and the loss booked.

Written from the definitions. Written new, not run.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

import pytest
from dotmac_assets.models import Asset, AssetBook
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company
from dotmac_payables import match
from sqlalchemy import select

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    open_account,
    open_books,
    open_books_hired,
)
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    ASSET_KEEPER,
    BOOK_BILL,
    SETUP,
    TYPE_BILL,
    of,
)

COST = Decimal("1200.00")

#: A second head of finance: who asked for a disposal doesn't approve it.
SECOND_HEAD = ("second head of finance", "head_of_finance")
STORES = ("storekeeper", "stores")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E39", "E40", "E41")
def test_an_asset_is_bought_written_down_and_scrapped(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    bought = (today.replace(day=1) - timedelta(days=1)).replace(day=1)

    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*ACCOUNTANT) as ctx:
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }

    def press(
        who, record: str, code: str, action: str, day=None, **values: str
    ) -> None:  # type: ignore[no-untyped-def]
        with cast.acting(*who) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}",
                day=day,
                values=values,
            )

    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Laptops",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Laptop", "acquired_on": bought.isoformat()},
        )
    press(
        ACCOUNTANT,
        "asset",
        "asset",
        "record_cost",
        category=held.ids["category"],
        cost=str(COST),
        currency="NGN",
    )
    # in use from last month: only a month that has ended is written off
    press(
        STORES,
        "asset",
        "asset",
        "put_in_use",
        on=bought.isoformat(),
    )

    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:run",
            "run",
            "write_off_run",
            given={
                "month": bought.isoformat(),
                "currency_code": "NGN",
            },
        )
    press(HEAD, "run", "write_off_run", "book")
    with cast.acting(*ACCOUNTANT) as ctx:
        written = balance(ctx, accounts["expense_account_id"])
        assert written > 0, "the month wrote nothing off"
        assert balance(ctx, accounts["written_off_account_id"]) == -written

    with cast.acting(*HEAD) as ctx:
        make(
            ctx,
            held,
            f"{key}:disposal",
            "disposal",
            "asset_disposal",
            given={
                "asset_id": held.ids["asset"],
                "method": "scrap",
                "requested_on": today.isoformat(),
                "disposal_reason": "Broken",
                "proceeds": "0",
                "into": "",
            },
        )
    press(SECOND_HEAD, "disposal", "asset_disposal", "approve")
    press(HEAD, "disposal", "asset_disposal", "book")

    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, accounts["written_off_account_id"]) == 0
        assert balance(ctx, accounts["gain_loss_account_id"]) == COST - balance(
            ctx, accounts["expense_account_id"]
        ), "the loss is not what was left of its cost"

        # the disposal took the month it left in, up to that day: a month's
        # share of the rest, by days
        def money(value: Decimal) -> Decimal:
            return value.quantize(Decimal("0.01"), ROUND_HALF_UP)

        days = monthrange(today.year, today.month)[1]
        part = money(money((COST - written) / 11) * today.day / days)
        assert balance(ctx, accounts["expense_account_id"]) == written + part


@pytest.mark.journey("E39")
def test_an_asset_is_made_by_the_suppliers_bill(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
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
        owed = open_account(ctx, held, "owed", "owed")
        upsert_by_key(
            ctx.db,
            match.ASSET_LINES.domain,
            match.ASSET_LINES.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
        supplier = str(
            make_company(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                company=NewCompany(f"Made-up {held.run[:8]}", confirmed_new=True),
            )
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
                "name": "Laptops",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )

    # the bill says what it buys; the cost is nobody's to type
    with cast.staff("accounts", of(TYPE_BILL)) as ctx:
        line = {
            "description": "Laptop",
            "billed": "1",
            "unit_price": str(COST),
            "tax": "",
            "expense_account": accounts["asset_account_id"],
            "asset_category_id": held.ids["category"],
        }
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={"supplier": supplier, "liability_account": owed},
            lines={"supplier_bill_line": [line]},
        )
    with cast.staff("booker", of(BOOK_BILL) | {"assets.asset.cost"}) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = ctx.db.scalars(
            select(Asset).where(
                Asset.tenant_id == ctx.tenant_id, Asset.bought_ref.is_not(None)
            )
        ).all()
        assert asset.name == "Laptop"
        book = ctx.db.scalars(
            select(AssetBook).where(
                AssetBook.tenant_id == ctx.tenant_id, AssetBook.asset_id == asset.id
            )
        ).one()
        assert book.booked_cost == COST
    with cast.staff("setup", SETUP) as ctx:
        assert balance(ctx, accounts["asset_account_id"]) == COST
        assert balance(ctx, owed) == -COST

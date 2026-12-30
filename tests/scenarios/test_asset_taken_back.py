"""What a delivery or a bill made is taken back with it (D-1314): the asset is
closed, its cost leaves the books with the document, and the line can make it
again. One in use stays, and so does its document.

Written from the rules. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_assets.models import Asset, AssetBook
from dotmac_kernel.audit_record import StatusByAction
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.contracts import Refused
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import approved_by
from tests.scenarios.journey import NO_RIGHT, Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    ASSET_KEEPER,
    BUYER,
    RETURN_SENDER,
    RETURNER,
    SETUP,
    STOCK_SETUP,
    STOREKEEPER,
    of,
)
from tests.scenarios.supplying import new_supplier
from tests.scenarios.test_equipment_is_installed import _stock_setup

PRICE = Decimal("1200.00")
#: Booking or handing in a bill that makes or prices an asset asks its cost
#: right. Receiving, sending back and reversing ask only their document's (D-1335).
_COSTS = {"assets.asset.cost"}
_GOODS_UNDOER = STOREKEEPER | {"procurement.goods_receipt.reverse"}
_BOOKER = frozenset(roles.BOOK_BILL) | _COSTS
_BILL_UNDOER = frozenset(
    {"payables.supplier_bill.read", "payables.supplier_bill.reverse"}
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _category(cast: Cast, held: Held, key: str) -> tuple[dict[str, str], str]:
    """The books, the category's accounts and the category; and a supplier."""
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        _stock_setup(ctx, held, f"{key}:stock")
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Computers")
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
    return accounts, supplier


def _assets(ctx: ListContext, held: Held) -> list[Asset]:
    return list(
        ctx.db.scalars(
            select(Asset)
            .where(
                Asset.tenant_id == ctx.tenant_id,
                Asset.category_id == UUID(held.ids["category"]),
            )
            .order_by(Asset.created_at, Asset.id)
        )
    )


def _closed(ctx: ListContext, asset: Asset) -> None:
    assert asset.state == "disposed"
    assert asset.bought_ref is None, "the line can't make it again"
    assert asset.serial_number is None
    statuses = ctx.db.scalars(
        select(AssetBook.status).where(
            AssetBook.tenant_id == ctx.tenant_id, AssetBook.asset_id == asset.id
        )
    ).all()
    assert statuses and set(statuses) == {"derecognized"}


def _press(  # type: ignore[no-untyped-def]
    cast: Cast,
    held: Held,
    key: str,
    who: str,
    rights,
    name: str,
    code: str,
    action: str,
    reason: str = "",
    **values: str,
) -> None:
    with cast.staff(who, frozenset(rights)) as ctx:
        carry_out(
            ctx,
            kind(code).model,
            action,
            UUID(held.ids[name]),
            key=f"{key}:{name}:{action}",
            reason=reason,
            values=values or None,
        )


def _order(cast: Cast, held: Held, key: str, supplier: str, pieces: int = 1) -> str:
    """An approved order for laptops that become assets; its line's id."""
    cast.hired("finance head", "head_of_finance")
    approved_by(cast, ASKED["purchase_order"].process, "head_of_finance")
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("buyer", BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:order",
            "order",
            "purchase_order",
            given={
                "supplier_party_id": supplier,
                "ordered_on": today,
                "currency_code": "NGN",
            },
            lines={
                "purchase_order_line": [
                    {
                        "description": "Made-up laptop",
                        "quantity_ordered": str(pieces),
                        "unit": "each",
                        "unit_price": str(PRICE),
                        "item_id": "",
                        "asset_category_id": held.ids["category"],
                    }
                ]
            },
        )
    _press(cast, held, key, "buyer", BUYER, "order", "purchase_order", "submit")
    with cast.acting("finance head", "head_of_finance") as ctx:
        carry_out(
            ctx,
            kind("purchase_order").model,
            "approve",
            UUID(held.ids["order"]),
            key=f"{key}:order:approve",
        )
    with cast.staff("buyer", BUYER) as ctx:
        model = kind("purchase_order_line").model
        return str(
            ctx.db.scalars(
                select(model.id).where(model.tenant_id == ctx.tenant_id)
            ).one()
        )


def _delivered(cast: Cast, held: Held, key: str, name: str, ordered: str) -> None:
    with cast.staff("store", STOREKEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "goods_receipt",
            given={
                "purchase_order": held.ids["order"],
                "received_on": datetime.now(UTC).date().isoformat(),
                "warehouse_id": held.ids["warehouse"],
            },
            lines={
                "goods_receipt_line": [
                    {"order_line": ordered, "received": "1", "refused": "0"}
                ]
            },
        )
    _press(cast, held, key, "store", STOREKEEPER, name, "goods_receipt", "accept")


@pytest.mark.journey("E39")
def test_a_delivery_with_an_asset_is_reversed_and_accepted_again(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    accounts, supplier = _category(cast, held, key)
    ordered = _order(cast, held, key, supplier)
    _delivered(cast, held, key, "receipt", ordered)

    _press(
        cast,
        held,
        key,
        "goods undoer",
        _GOODS_UNDOER,
        "receipt",
        "goods_receipt",
        "reverse",
        "Wrong delivery",
    )

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = _assets(ctx, held)
        _closed(ctx, asset)
        assert balance(ctx, accounts["asset_account_id"]) == 0

    _delivered(cast, held, key, "again", ordered)
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        states = sorted(a.state for a in _assets(ctx, held))
        assert states == ["disposed", "registered"]
        assert balance(ctx, accounts["asset_account_id"]) == PRICE


@pytest.mark.journey("E39")
def test_a_delivery_stays_while_its_asset_is_in_use(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    accounts, supplier = _category(cast, held, key)
    _delivered(cast, held, key, "receipt", _order(cast, held, key, supplier))
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = _assets(ctx, held)
        held.ids["asset"] = str(asset.id)
    _press(
        cast,
        held,
        key,
        "asset keeper",
        ASSET_KEEPER,
        "asset",
        "asset",
        "put_in_use",
        on=datetime.now(UTC).date().isoformat(),
    )

    with pytest.raises(Refused, match="has been in use"):
        _press(
            cast,
            held,
            key,
            "goods undoer",
            _GOODS_UNDOER,
            "receipt",
            "goods_receipt",
            "reverse",
            "Wrong delivery",
        )
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = _assets(ctx, held)
        assert asset.state == "in_service"
        assert balance(ctx, accounts["asset_account_id"]) == PRICE


@pytest.mark.journey("E39")
def test_goods_that_became_an_asset_go_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    accounts, supplier = _category(cast, held, key)
    _delivered(cast, held, key, "receipt", _order(cast, held, key, supplier))
    with cast.staff("returner", RETURNER) as ctx:
        model = kind("goods_receipt_line").model
        received = str(
            ctx.db.scalars(
                select(model.id).where(model.tenant_id == ctx.tenant_id)
            ).one()
        )
        make(
            ctx,
            held,
            f"{key}:return",
            "return",
            "supplier_return",
            given={
                "receipt": held.ids["receipt"],
                "returned_on": datetime.now(UTC).date().isoformat(),
                "explanation": "Faulty",
            },
            lines={
                "supplier_return_line": [{"receipt_line": received, "returned": "1"}]
            },
        )

    _press(
        cast, held, key, "sender", RETURN_SENDER, "return", "supplier_return", "send"
    )

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = _assets(ctx, held)
        _closed(ctx, asset)
        assert balance(ctx, accounts["asset_account_id"]) == 0


@pytest.mark.journey("E39")
def test_a_bill_with_an_asset_is_reversed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    accounts, supplier = _category(cast, held, key)
    with cast.staff("setup", SETUP) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
    with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={"supplier": supplier, "liability_account": owed},
            lines={
                "supplier_bill_line": [
                    {
                        "description": "Made-up laptop",
                        "billed": "1",
                        "unit_price": str(PRICE),
                        "tax": "",
                        "asset_category_id": held.ids["category"],
                    }
                ]
            },
        )
    with cast.staff("bill booker", _BOOKER) as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")

    _press(
        cast,
        held,
        key,
        "bill undoer",
        _BILL_UNDOER,
        "bill",
        "supplier_bill",
        "reverse",
        "Typed twice",
    )

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = _assets(ctx, held)
        _closed(ctx, asset)
        assert balance(ctx, accounts["asset_account_id"]) == 0
        assert balance(ctx, owed) == 0


_OPENER = ASSET_KEEPER | {
    "assets.book_opening.read",
    "assets.book_opening.change",
    "assets.book_opening.confirm",
    "assets.book_opening.reverse",
}


@pytest.mark.journey("E39")
def test_a_book_closed_by_its_step_opens_again_for_a_new_cost(cast: Cast) -> None:
    """An opening taken back closes the book; a cost recorded after it opens it
    again. Nothing else moves its status."""
    held = Held()
    key = f"walk:{held.run}"
    _category(cast, held, key)
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Running generator"},
        )
    with cast.staff("opener", _OPENER) as ctx:
        make(
            ctx,
            held,
            f"{key}:opening",
            "opening",
            "book_opening",
            given={
                "asset_id": held.ids["asset"],
                "book_kind_id": "",
                "category_id": held.ids["category"],
                "opened_on": datetime.now(UTC).date().isoformat(),
                "cost": str(PRICE),
                "written_off": "100.00",
                "months_taken": "1",
                "basis": "Old register",
            },
        )
    _press(cast, held, key, "opener", _OPENER, "opening", "book_opening", "confirm")
    _press(
        cast,
        held,
        key,
        "opener",
        _OPENER,
        "opening",
        "book_opening",
        "reverse",
        "Wrong figures",
    )

    def book(ctx: ListContext) -> AssetBook:
        return ctx.db.scalars(
            select(AssetBook).where(
                AssetBook.tenant_id == ctx.tenant_id,
                AssetBook.asset_id == UUID(held.ids["asset"]),
            )
        ).one()

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        assert book(ctx).status == "derecognized"
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        carry_out(
            ctx,
            kind("asset").model,
            "record_cost",
            UUID(held.ids["asset"]),
            key=f"{key}:asset:record_cost",
            values={
                "category": held.ids["category"],
                "cost": "900.00",
                "currency": "NGN",
            },
        )
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        row = book(ctx)
        assert (row.status, row.cost) == ("active", Decimal("900.00"))

    with pytest.raises(StatusByAction):
        with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
            book(ctx).status = "derecognized"
            ctx.db.flush()


def _as(cast: Cast, who: str, role: str, held: Held, key: str, *what: str) -> None:
    """One press by somebody who holds the standard pack's role and no more."""
    name, code, action, reason = what
    with cast.acting(who, role) as ctx:
        carry_out(
            ctx,
            kind(code).model,
            action,
            UUID(held.ids[name]),
            key=f"{key}:{name}:{action}",
            reason=reason,
        )


@pytest.mark.journey("E39")
def test_the_standard_roles_receive_and_take_back_what_becomes_an_asset(
    cast: Cast,
) -> None:
    """Stores, purchasing and the head of finance, none holding the cost right."""
    held = Held()
    key = f"walk:{held.run}"
    accounts, supplier = _category(cast, held, key)
    ordered = _order(cast, held, key, supplier)
    with cast.acting("stores clerk", "stores") as ctx:
        make(
            ctx,
            held,
            f"{key}:receipt",
            "receipt",
            "goods_receipt",
            given={
                "purchase_order": held.ids["order"],
                "received_on": datetime.now(UTC).date().isoformat(),
                "warehouse_id": held.ids["warehouse"],
            },
            lines={
                "goods_receipt_line": [
                    {"order_line": ordered, "received": "1", "refused": "0"}
                ]
            },
        )
    press = ("receipt", "goods_receipt", "accept", "")
    _as(cast, "stores clerk", "stores", held, key, *press)
    with cast.acting("purchaser", "purchasing") as ctx:
        model = kind("goods_receipt_line").model
        received = str(
            ctx.db.scalars(
                select(model.id).where(model.tenant_id == ctx.tenant_id)
            ).one()
        )
        make(
            ctx,
            held,
            f"{key}:return",
            "return",
            "supplier_return",
            given={
                "receipt": held.ids["receipt"],
                "returned_on": datetime.now(UTC).date().isoformat(),
                "explanation": "Faulty",
            },
            lines={
                "supplier_return_line": [{"receipt_line": received, "returned": "1"}]
            },
        )
    send = ("return", "supplier_return", "send", "")
    _as(cast, "purchaser", "purchasing", held, key, *send)
    head = ("finance head", "head_of_finance", held, key)
    _as(cast, *head, "return", "supplier_return", "reverse", "Sent by mistake")
    _as(cast, *head, "receipt", "goods_receipt", "reverse", "Wrong delivery")

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        assert {a.state for a in _assets(ctx, held)} == {"disposed"}
        assert balance(ctx, accounts["asset_account_id"]) == 0


@pytest.mark.journey("E39")
def test_a_cost_is_still_said_only_by_who_holds_its_right(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _, supplier = _category(cast, held, key)
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Loose laptop"},
        )
    with pytest.raises(ForbiddenError):
        with cast.acting("stores clerk", "stores") as ctx:
            carry_out(
                ctx,
                kind("asset").model,
                "record_cost",
                UUID(held.ids["asset"]),
                key=f"{key}:asset:record_cost",
                values={
                    "category": held.ids["category"],
                    "cost": str(PRICE),
                    "currency": "NGN",
                },
            )
    with cast.staff("setup", SETUP) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
    with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={"supplier": supplier, "liability_account": owed},
            lines={
                "supplier_bill_line": [
                    {
                        "description": "Made-up laptop",
                        "billed": "1",
                        "unit_price": str(PRICE),
                        "tax": "",
                        "asset_category_id": held.ids["category"],
                    }
                ]
            },
        )
    with pytest.raises(NO_RIGHT):
        with cast.staff("bill booker", frozenset(roles.BOOK_BILL)) as ctx:
            act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")


@pytest.mark.journey("E39")
def test_the_head_of_finance_approves_a_bill_that_prices_an_asset(
    cast: Cast,
) -> None:
    """Two ordered, one delivered, both billed dearer: it waits for the head of
    finance, who holds no cost right, and the asset takes the bill's price."""
    held = Held()
    key = f"walk:{held.run}"
    _, supplier = _category(cast, held, key)
    ordered = _order(cast, held, key, supplier, pieces=2)
    _delivered(cast, held, key, "receipt", ordered)
    dearer = PRICE + 100
    with cast.staff("setup", SETUP) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
    clerk = frozenset(roles.TYPE_BILL) | _BOOKER
    with cast.staff("bill clerk", clerk) as ctx:
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={
                "supplier": supplier,
                "liability_account": owed,
                "explanation": "The price went up",
            },
            lines={
                "supplier_bill_line": [
                    {
                        "description": "Made-up laptops",
                        "billed": "2",
                        "unit_price": str(dearer),
                        "tax": "",
                        "order_line": ordered,
                    }
                ]
            },
        )
        act(ctx, held, f"{key}:ask", "bill", "supplier_bill", "ask")

    head = ("finance head", "head_of_finance", held, key)
    _as(cast, *head, "bill", "supplier_bill", "approve", "")

    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        (asset,) = _assets(ctx, held)
        cost = ctx.db.scalars(
            select(AssetBook.booked_cost).where(
                AssetBook.tenant_id == ctx.tenant_id, AssetBook.asset_id == asset.id
            )
        ).one()
        assert cost == dearer

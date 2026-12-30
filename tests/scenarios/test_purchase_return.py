"""Goods go back to the supplier: ordered, received into stock, part returned and
the replacement received.

Written from the definitions; nobody wrote this walk. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.return_followup import AFTER_RETURN
from dotmac_procurement.settings import RETURN_APPROVAL
from sqlalchemy import select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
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


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E21")
def test_goods_go_back_to_the_supplier(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        _stock_setup(ctx, held, f"{key}:stock")
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Parts")

    def step(who, rights, record: str, code: str, action: str) -> None:  # type: ignore[no-untyped-def]
        with cast.staff(who, rights) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}",
            )

    def only(code: str) -> str:
        with cast.staff("reader", RETURNER | BUYER) as ctx:
            model = kind(code).model
            return str(
                ctx.db.scalars(
                    select(model.id).where(model.tenant_id == ctx.tenant_id)
                ).one()
            )

    cast.hired("finance head", "head_of_finance")
    approved_by(cast, ASKED["purchase_order"].process, "head_of_finance")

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
                        "description": "Router",
                        "quantity_ordered": "2",
                        "unit": "each",
                        "unit_price": "50.00",
                        "item_id": held.ids["item"],
                    }
                ]
            },
        )
    step("buyer", BUYER, "order", "purchase_order", "submit")
    with cast.acting("finance head", "head_of_finance") as ctx:
        carry_out(
            ctx,
            kind("purchase_order").model,
            "approve",
            UUID(held.ids["order"]),
            key=f"{key}:order:approve",
        )
    ordered = only("purchase_order_line")
    with cast.staff("store", STOREKEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:receipt",
            "receipt",
            "goods_receipt",
            given={
                "purchase_order": held.ids["order"],
                "received_on": today,
                "warehouse_id": held.ids["warehouse"],
            },
            lines={
                "goods_receipt_line": [
                    {"order_line": ordered, "received": "2", "refused": "0"}
                ]
            },
        )
    step("store", STOREKEEPER, "receipt", "goods_receipt", "accept")
    received = only("goods_receipt_line")

    # one of the two is faulty
    with cast.staff("returner", RETURNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:return",
            "return",
            "supplier_return",
            given={
                "receipt": held.ids["receipt"],
                "returned_on": today,
                "explanation": "One is faulty",
            },
            lines={
                "supplier_return_line": [{"receipt_line": received, "returned": "1"}]
            },
        )
    # the company has returns approved before they are sent
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            RETURN_APPROVAL.domain,
            RETURN_APPROVAL.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    # not approved yet
    # today ContractError, which the page shows as something failed
    with pytest.raises(ConflictError, match=r"Approve it first\."):
        step("sender", RETURN_SENDER, "return", "supplier_return", "send")
    approver = frozenset(
        {"procurement.supplier_return.read", "procurement.supplier_return.approve"}
    )
    step("return approver", approver, "return", "supplier_return", "approve")
    # the company names another "received, not yet billed" before it is sent:
    # the return still clears the account the goods were received on
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        later = open_account(ctx, held, "later_intake", "owed")
        posting = kind("stock_posting")
        row = str(
            ctx.db.scalars(
                select(posting.model.id).where(posting.model.tenant_id == ctx.tenant_id)
            ).one()
        )
        seen = posting.kind.declared.spec.version.read(ctx, row)
        save(
            ctx,
            posting,
            row,
            {"intake_account": later},
            {},
            seen,
            key=f"{key}:posting:later",
        )
    step("sender again", RETURN_SENDER, "return", "supplier_return", "send")

    with cast.staff("returner", RETURNER) as ctx:
        assert balance(ctx, held.ids["own:stock_account"]) == 50, (
            "the returned one is still in stock"
        )
        assert balance(ctx, held.ids["own:intake_account"]) == -50, (
            "what is not yet billed is not only the one kept"
        )
        assert balance(ctx, later) == 0, "the return cleared today's account"
        after = AFTER_RETURN.loader(ctx, held.ids["return"], limit=10, offset=0)
        assert len(after) == 1, "the order is not followed after the return"

    # the replacement comes in on the same order, as any delivery does
    with cast.staff("store", STOREKEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:replacement",
            "replacement",
            "goods_receipt",
            given={
                "purchase_order": held.ids["order"],
                "received_on": today,
                "warehouse_id": held.ids["warehouse"],
            },
            lines={
                "goods_receipt_line": [
                    {"order_line": ordered, "received": "1", "refused": "0"}
                ]
            },
        )
    step("store", STOREKEEPER, "replacement", "goods_receipt", "accept")
    with cast.staff("returner", RETURNER) as ctx:
        assert balance(ctx, held.ids["own:stock_account"]) == 100
        assert balance(ctx, held.ids["own:intake_account"]) == -100

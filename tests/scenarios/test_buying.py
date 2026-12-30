"""Buying: a request and its approval, an order, the goods received into stock,
the bill and the payment. Each step by somebody else; the request, and from the
supplier and the bill onward, by somebody hired with a role of the pack.

Written from the definitions: the owner of purchasing wrote no walk. Each step
is the command its page presses; no page is driven over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_payables.models import SupplierInvoice
from dotmac_procurement.approvals_link import ASKED
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import reports_for, run_report
from sqlalchemy import select

from tests.scenarios.books import ACCOUNTANT, HEAD, open_account, open_books
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.roles import (
    BUYER,
    SETUP,
    STOCK_SETUP,
    STOREKEEPER,
    of,
)
from tests.scenarios.supplying import CLERK, new_supplier, pay_by_two_heads
from tests.scenarios.test_equipment_is_installed import STORES, _stock_setup

TOTAL = Decimal("100.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E18", "E20", "E21", "E34")
@pytest.mark.journey("J56")
@pytest.mark.journey("E33", part=True)
def test_something_is_bought_and_paid(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        _stock_setup(ctx, held, f"{key}:stock")
        bank = open_account(ctx, held, "bank", "asset")
        owed = open_account(ctx, held, "owed", "owed")
    supplier = new_supplier(cast, held, f"{key}:supplier")

    def step(who, rights, record: str, code: str, action: str, **values: str) -> None:  # type: ignore[no-untyped-def]
        with cast.staff(who, rights) as ctx:
            sees(ctx, code, held.ids[record])
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}",
                values=values,
            )

    cast.hired("finance head", "head_of_finance")
    for asked in ("requisition", "purchase_order"):
        approved_by(cast, ASKED[asked].process, "head_of_finance")

    # 1. the request
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:request",
            "request",
            "purchase_request",
            given={
                "requested_on": today,
                "justification": "Stock is low",
                "currency_code": "NGN",
            },
            lines={
                "purchase_request_line": [
                    {
                        "description": "Router",
                        "quantity": "2",
                        "unit": "each",
                        "estimated_unit_cost": "50.00",
                        "item_id": held.ids["item"],
                    }
                ]
            },
        )
    with cast.acting(*STORES) as ctx:
        sees(ctx, "purchase_request", held.ids["request"])
        carry_out(
            ctx,
            kind("purchase_request").model,
            "submit",
            UUID(held.ids["request"]),
            key=f"{key}:request:submit",
        )
    with cast.acting("finance head", "head_of_finance") as ctx:
        carry_out(
            ctx,
            kind("purchase_request").model,
            "approve",
            UUID(held.ids["request"]),
            key=f"{key}:request:approve",
        )

    # 2. the order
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
                "source_requisition_id": held.ids["request"],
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

    # 3. the goods arrive and go into stock
    with cast.staff("store", STOREKEEPER) as ctx:
        model = kind("purchase_order_line").model
        ordered = ctx.db.scalars(
            select(model.id).where(model.tenant_id == ctx.tenant_id)
        ).one()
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
                    {"order_line": str(ordered), "received": "2", "refused": "0"}
                ]
            },
        )
    step("store", STOREKEEPER, "receipt", "goods_receipt", "accept")

    # the company names another "received, not yet billed" before the bill comes:
    # the bill still clears the account the goods were received on
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        later = open_account(ctx, held, "later_intake", "owed")
        posting = kind("stock_posting")
        row = ctx.db.scalars(
            select(posting.model.id).where(posting.model.tenant_id == ctx.tenant_id)
        ).one()
        seen = posting.kind.declared.spec.version.read(ctx, str(row))
        save(
            ctx,
            posting,
            str(row),
            {"intake_account": later},
            {},
            seen,
            key=f"{key}:posting:later",
        )

    # 4. the bill, from the order: the clerk makes it, the accountant books it
    with cast.acting(*CLERK) as ctx:
        sees(ctx, "purchase_order", held.ids["order"])
        carry_out(
            ctx,
            kind("purchase_order").model,
            "make_bill",
            UUID(held.ids["order"]),
            key=f"{key}:order:make_bill",
            values={
                "asked": {"payables.supplier_bill.create": {"liability_account": owed}}
            },
        )
    with cast.acting(*CLERK) as ctx:
        bill = kind("supplier_bill").model
        held.ids["bill"] = str(
            ctx.db.scalars(select(bill.id).where(bill.tenant_id == ctx.tenant_id)).one()
        )
    with cast.acting(*ACCOUNTANT) as ctx:
        sees(ctx, "supplier_bill", held.ids["bill"])
        act(ctx, held, f"{key}:bill:book", "bill", "supplier_bill", "book")

    # 5. prepared by the clerk, approved and paid by two heads of finance
    with cast.acting(*CLERK) as ctx:
        make(
            ctx,
            held,
            f"{key}:payment",
            "payment",
            "supplier_payment",
            given={
                "supplier": supplier,
                "currency_code": "NGN",
                "paid_from_account": bank,
            },
            lines={
                "supplier_payment_line": [{"bill": held.ids["bill"], "pay": str(TOTAL)}]
            },
        )
    pay_by_two_heads(cast, held, f"{key}:payment")

    # at the end: the money left once, stock is in, nothing is owed
    with cast.acting(*ACCOUNTANT) as ctx:
        owed_on = ctx.db.scalars(
            select(SupplierInvoice.liability_account_ref).where(
                SupplierInvoice.tenant_id == ctx.tenant_id,
                SupplierInvoice.id == UUID(held.ids["bill"]),
            )
        ).one()
        assert balance(ctx, str(owed_on)) == 0, "the supplier is still owed"
        assert balance(ctx, bank) == -TOTAL
        assert balance(ctx, held.ids["own:stock_account"]) == TOTAL
        assert balance(ctx, held.ids["own:intake_account"]) == 0, (
            "received and billed, still standing"
        )
        assert balance(ctx, later) == 0, "the bill cleared today's account"
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 8, 9})


def test_a_paid_bill_is_credited_and_a_wrong_one_reversed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date().isoformat()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        bank = open_account(ctx, held, "bank", "asset")
        cost = open_account(ctx, held, "cost", "cost")
        owed = open_account(ctx, held, "owed", "owed")
    supplier = new_supplier(cast, held, f"{key}:supplier")

    def typed_bill(name: str, price: str) -> None:
        with cast.acting(*CLERK) as ctx:
            line = {
                "description": name,
                "billed": "1",
                "unit_price": price,
                "tax": "",
                "expense_account": cost,
            }
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "supplier_bill",
                given={"supplier": supplier, "liability_account": owed},
                lines={"supplier_bill_line": [line]},
            )
        with cast.acting(*ACCOUNTANT) as ctx:
            act(ctx, held, f"{key}:{name}:book", name, "supplier_bill", "book")

    typed_bill("paid", "100.00")
    with cast.acting(*CLERK) as ctx:
        make(
            ctx,
            held,
            f"{key}:payment",
            "payment",
            "supplier_payment",
            given={
                "supplier": supplier,
                "currency_code": "NGN",
                "paid_from_account": bank,
            },
            lines={
                "supplier_payment_line": [{"bill": held.ids["paid"], "pay": "100.00"}]
            },
        )
    pay_by_two_heads(cast, held, f"{key}:payment")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, bank) == Decimal("-100.00"), "not paid once"
        assert balance(ctx, owed) == 0, "the supplier is still owed"

    # the supplier gives money back on paper after it was paid
    with cast.acting(*CLERK) as ctx:
        line = {
            "description": "Returned",
            "credited": "1",
            "unit_price": "30.00",
            "tax": "",
            "expense_account": cost,
        }
        make(
            ctx,
            held,
            f"{key}:credit",
            "credit",
            "supplier_credit",
            given={
                "supplier": supplier,
                "credited_on": today,
                "liability_account": owed,
                "explanation": "Returned",
                "bill": held.ids["paid"],
            },
            lines={"supplier_credit_line": [line]},
        )
    with cast.acting(*ACCOUNTANT) as ctx:
        act(ctx, held, f"{key}:credit:book", "credit", "supplier_credit", "book")
    with cast.acting(*ACCOUNTANT) as ctx:
        assert balance(ctx, owed) == Decimal("30.00"), "the supplier owes us nothing"

    # a wrong bill is taken back, and the ageing shows neither
    typed_bill("wrong", "40.00")
    with cast.acting(*HEAD) as ctx:
        carry_out(
            ctx,
            kind("supplier_bill").model,
            "reverse",
            UUID(held.ids["wrong"]),
            key=f"{key}:wrong:reverse",
            reason="Typed twice",
        )
    with cast.acting("report reader", "head_of_finance") as ctx:
        assert balance(ctx, owed) == Decimal("30.00")
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item for item in reports_for(viewer)}
        figures = run_report(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            viewer=viewer,
            shape=offered["payables.ageing"].shape,
            now=datetime.now(UTC),
        )
        assert "40.0" not in str(figures), "a reversed bill is still aged"

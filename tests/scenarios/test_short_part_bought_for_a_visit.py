"""A visit needs a part the store has not got: it is bought, delivered, taken to
the van, fitted and in the books. Everybody is hired with a role of the pack.

A second press of a done step with a new key is answered as done already, so
what is asked then is that nothing moved.

The technician asks the store for the part (D-1761); Stores approves it and gives
it out, and the technician is refused both. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    MaterialRequestLine,
    StockDocument,
    StockDocumentLine,
)
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_payables.models import PaymentObligation, SupplierInvoice
from dotmac_procurement.approvals_link import ASKED
from dotmac_procurement.models import PurchaseRequisition, PurchaseRequisitionLine
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import func, select

from tests.scenarios.books import ACCOUNTANT, open_account, open_books_hired
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.selling import new_customer, party_of
from tests.scenarios.supplying import CLERK, new_supplier
from tests.scenarios.teams import technician_in_a_team
from tests.scenarios.test_equipment_is_installed import STORES, stock_setup_hired
from tests.scenarios.test_material_request import _documents
from tests.scenarios.test_stock_transfer import _held_at

PLANNER = ("planner", "planner")
TECHNICIAN = ("technician", "field_technician")
BUYER = ("purchasing", "purchasing")
FINANCE_HEAD = ("finance head", "head_of_finance")
PRICE = Decimal("50.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J56", "E20", "E21", "E34", "E35")
def test_a_short_part_is_bought_for_a_visit(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    open_books_hired(cast, held, f"{key}:books")
    stock_setup_hired(cast, held, f"{key}:stock")
    with cast.acting(*ACCOUNTANT) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
    with cast.acting(*STORES) as ctx:
        make(ctx, held, f"{key}:van", "van", "warehouse")
        sku = ctx.db.get(Item, UUID(held.ids["item"])).sku
    with cast.acting("desk", "agent") as ctx:
        made = new_customer(ctx, "Walk", f"Part {held.run[:8]}")
        held.ids["customer"] = party_of(ctx, str(made.account.id))
    technician = technician_in_a_team(cast, held, key, TECHNICIAN[0])

    def record(who: tuple[str, str], name: str, action: str, once: str = "") -> None:
        code = {
            "request": "material_request",
            "receipt": "goods_receipt",
            "transfer": "stock_movement",
            "bill": "supplier_bill",
        }.get(name, name)
        with cast.acting(*who) as ctx:
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[name]),
                key=f"{key}:{name}:{action}{once}",
            )

    # 1. the visit is planned on the technician, the van its store
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "title": "Fit the made-up part",
                "customer_id": held.ids["customer"],
                "warehouse_id": held.ids["van"],
            },
        )
    with cast.acting(*PLANNER) as ctx:
        start = ctx.now
        act(
            ctx,
            held,
            f"{key}:plan",
            "visit",
            "visit",
            "plan",
            values={
                "installer": str(technician),
                "set_scheduled_start": start.isoformat(),
                "set_scheduled_end": (start + timedelta(hours=2)).isoformat(),
            },
        )
    with cast.acting(*PLANNER) as ctx:
        visit = ctx.db.get(WorkOrder, UUID(held.ids["visit"]))
        assert str(visit.status) == "scheduled"

    # 2. the technician asks for the part to be taken to the van: the store
    # has none
    def asked_for(who: tuple[str, str], name: str) -> None:
        with cast.acting(*who) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "material_request",
                given={
                    "warehouse": held.ids["warehouse"],
                    "to_warehouse": held.ids["van"],
                    "visit_id": held.ids["visit"],
                    "project_id": "",
                    "needed_by": ctx.now.date().isoformat(),
                },
                lines={
                    "material_request_line": [
                        {"item": held.ids["item"], "quantity": "1"}
                    ]
                },
            )

    asked_for(TECHNICIAN, "request")
    record(TECHNICIAN, "request", "submit")
    with pytest.raises(ForbiddenError):
        record(TECHNICIAN, "request", "approve")
    record(STORES, "request", "approve")
    request = UUID(held.ids["request"])

    def moved(ctx) -> int:  # type: ignore[no-untyped-def]
        return ctx.db.scalar(
            select(func.count())
            .select_from(StockDocument)
            .where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.status == "booked",
            )
        )

    with cast.acting(*STORES) as ctx:
        assert str(ctx.db.get(MaterialRequest, request).status) == "approved"
        assert moved(ctx) == 0, "stock moved on a request"

    # 3. what is short is asked to be bought
    with cast.acting(*STORES) as ctx:
        carry_out(
            ctx,
            MaterialRequest,
            "ask_to_buy",
            request,
            key=f"{key}:buy",
            values={
                "asked": {
                    "procurement.purchase_request.create": {
                        "requested_on": ctx.now.date().isoformat(),
                        "justification": "The store is short",
                        "currency_code": "NGN",
                    }
                }
            },
        )
    with cast.acting(*STORES) as ctx:
        asked = ctx.db.scalars(
            select(PurchaseRequisition).where(
                PurchaseRequisition.tenant_id == ctx.tenant_id,
                PurchaseRequisition.material_request_id == request,
            )
        ).one()
        held.ids["purchase_request"] = str(asked.id)
        short = ctx.db.scalars(
            select(PurchaseRequisitionLine.quantity).where(
                PurchaseRequisitionLine.tenant_id == ctx.tenant_id,
                PurchaseRequisitionLine.requisition_id == asked.id,
            )
        ).all()
        assert list(short) == [1]

    # 4. the head of finance approves what the store submits
    cast.hired(*FINANCE_HEAD)
    for name in ("requisition", "purchase_order"):
        approved_by(cast, ASKED[name].process, "head_of_finance")
    record(STORES, "purchase_request", "submit")
    record(FINANCE_HEAD, "purchase_request", "approve")
    with cast.acting(*BUYER) as ctx:
        asked = ctx.db.get(PurchaseRequisition, UUID(held.ids["purchase_request"]))
        assert str(asked.status) == "approved"

    # 5 and 6. the supplier and the order
    supplier = new_supplier(cast, held, f"{key}:supplier")
    with cast.acting(*BUYER) as ctx:
        make(
            ctx,
            held,
            f"{key}:order",
            "purchase_order",
            "purchase_order",
            given={
                "supplier_party_id": supplier,
                "ordered_on": ctx.now.date().isoformat(),
                "currency_code": "NGN",
                "source_requisition_id": held.ids["purchase_request"],
            },
            lines={
                "purchase_order_line": [
                    {
                        "description": "Part",
                        "quantity_ordered": "1",
                        "unit": "each",
                        "unit_price": str(PRICE),
                        "item_id": held.ids["item"],
                    }
                ]
            },
        )
    record(BUYER, "purchase_order", "submit")
    record(FINANCE_HEAD, "purchase_order", "approve")
    with cast.acting(*BUYER) as ctx:
        order = ctx.db.get(
            kind("purchase_order").model, UUID(held.ids["purchase_order"])
        )
        assert str(order.status) == "approved"
        line = kind("purchase_order_line").model
        ordered = ctx.db.scalars(
            select(line.id).where(line.tenant_id == ctx.tenant_id)
        ).one()

    # 7. the goods arrive: pressed twice with one key, then once more
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:receipt",
            "receipt",
            "goods_receipt",
            given={
                "purchase_order": held.ids["purchase_order"],
                "received_on": ctx.now.date().isoformat(),
                "warehouse_id": held.ids["warehouse"],
            },
            lines={
                "goods_receipt_line": [
                    {"order_line": str(ordered), "received": "1", "refused": "0"}
                ]
            },
        )
    for once in ("", "", ":again"):
        record(STORES, "receipt", "accept", once)

    def stands(
        store: int, van: int, stock: Decimal, intake: Decimal, cost: Decimal
    ) -> None:
        with cast.acting(*ACCOUNTANT) as ctx:
            assert _held_at(ctx, held, "warehouse") == store
            assert _held_at(ctx, held, "van") == van
            assert balance(ctx, held.ids["own:stock_account"]) == stock
            assert balance(ctx, held.ids["own:intake_account"]) == intake
            assert balance(ctx, held.ids["own:cost_account"]) == cost

    stands(1, 0, PRICE, -PRICE, Decimal(0))
    with cast.acting(*STORES) as ctx:
        assert moved(ctx) == 1, "not one movement"

    # 8. the job prepares the transfer to the van, once
    for _ in range(2):
        cast.run_job("inventory", "inventory.match_requests")
    with cast.acting(*STORES) as ctx:
        (draft,) = _documents(ctx, "transfer", "draft")
        held.ids["transfer"] = str(draft.id)
        causes = ctx.db.scalars(
            select(StockDocumentLine.cause_line).where(
                StockDocumentLine.tenant_id == ctx.tenant_id,
                StockDocumentLine.document == draft.id,
            )
        ).all()
        lines = ctx.db.scalars(
            select(MaterialRequestLine.id).where(
                MaterialRequestLine.tenant_id == ctx.tenant_id,
                MaterialRequestLine.request == request,
            )
        ).all()
        assert list(causes) == [str(one) for one in lines]

    # 9. the store books it, and only the store gives out: the part is in the
    # van, its value unchanged
    with pytest.raises(ForbiddenError):
        record(TECHNICIAN, "transfer", "book")
    with cast.acting(*STORES) as ctx:
        assert moved(ctx) == 1, "the technician gave the part out"
    for once in ("", "", ":again"):
        record(STORES, "transfer", "book", once)
    stands(0, 1, PRICE, -PRICE, Decimal(0))
    with cast.acting(*STORES) as ctx:
        assert moved(ctx) == 2
        assert str(ctx.db.get(MaterialRequest, request).status) == "issued"

    # 10. the technician fits it
    record(TECHNICIAN, "visit", "start")
    with cast.acting(*TECHNICIAN) as ctx:
        used = {"item_code": sku, "quantity": "1"}
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=used)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")
    stands(0, 1, PRICE, -PRICE, Decimal(0))

    # 11. the planner approves: the part leaves stock as a cost
    for once in ("", "", ":again"):
        record(PLANNER, "visit", "approve", once)
    stands(0, 0, Decimal(0), -PRICE, PRICE)
    with cast.acting(*STORES) as ctx:
        caused = ctx.db.scalar(
            select(func.count())
            .select_from(StockDocument)
            .where(
                StockDocument.tenant_id == ctx.tenant_id,
                StockDocument.caused_by_kind == "work_orders.visit",
                StockDocument.status == "booked",
            )
        )
        assert caused == 1, "not one movement for the visit"

    # 12. the bill from the order, booked; a second one is refused
    for _ in range(2):
        with cast.acting(*CLERK) as ctx:
            carry_out(
                ctx,
                kind("purchase_order").model,
                "make_bill",
                UUID(held.ids["purchase_order"]),
                key=f"{key}:make_bill",
                values={
                    "asked": {
                        "payables.supplier_bill.create": {"liability_account": owed}
                    }
                },
            )
    with cast.acting(*CLERK) as ctx:
        bill = kind("supplier_bill").model
        held.ids["bill"] = str(
            ctx.db.scalars(select(bill.id).where(bill.tenant_id == ctx.tenant_id)).one()
        )
    for once in ("", "", ":again"):
        record(ACCOUNTANT, "bill", "book", once)

    def owing() -> None:
        stands(0, 0, Decimal(0), Decimal(0), PRICE)
        with cast.acting(*ACCOUNTANT) as ctx:
            assert balance(ctx, owed) == -PRICE
            invoice = ctx.db.scalars(
                select(SupplierInvoice).where(
                    SupplierInvoice.tenant_id == ctx.tenant_id
                )
            ).one()
            assert invoice.supplier_ref == supplier
            left = ctx.db.scalars(
                select(PaymentObligation.outstanding_amount).where(
                    PaymentObligation.tenant_id == ctx.tenant_id,
                    PaymentObligation.invoice_id == invoice.id,
                )
            ).all()
            assert list(left) == [PRICE], "not one open item of 50"

    owing()
    with refused_saying("Nothing of it is left to bill."):
        with cast.acting(*CLERK) as ctx:
            carry_out(
                ctx,
                kind("purchase_order").model,
                "make_bill",
                UUID(held.ids["purchase_order"]),
                key=f"{key}:make_bill:again",
                values={
                    "asked": {
                        "payables.supplier_bill.create": {"liability_account": owed}
                    }
                },
            )
    owing()
    with cast.acting(*ACCOUNTANT) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 8, 9})

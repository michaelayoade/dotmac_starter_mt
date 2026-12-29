"""A movement a document makes is made on that document (D-1338, D-1344): the
people of the standard pack press the document with their own role and nothing
more, stock and ledger stay equal, and nobody gets to move stock by hand.

Written from the rules. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_inventory.contracts import SerialStatus
from dotmac_inventory.intake import RECORD_BOOK
from dotmac_inventory.models import (
    Item,
    Serial,
    StockBalance,
    StockDocument,
    StockPostingAccounts,
)
from dotmac_inventory.returns_in import RECORD_LOST
from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.commands import Ground, Key, run_command
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import Act
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access import service
from dotmac_pon_access.contracts import AssignOnt, OntState
from dotmac_procurement.approvals_link import ASKED
from dotmac_work_orders.settings import OTHERS_APPROVE_MATERIAL
from sqlalchemy import func, select

from tests.scenarios import roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import approved_by
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    BUYER,
    DO_VISIT,
    RECEIVE_STOCK,
    RETURNER,
    SETUP,
    STOCK_SETUP,
    STOREKEEPER,
    of,
)
from tests.scenarios.supplying import new_supplier
from tests.scenarios.test_equipment_is_installed import _receive, _stock_setup


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _today() -> str:
    return datetime.now(UTC).date().isoformat()


def _books(cast: Cast, held: Held, key: str) -> None:
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        _stock_setup(ctx, held, f"{key}:stock")


def _value(ctx: ListContext) -> Decimal:
    """What the stock is worth, as inventory holds it."""
    return Decimal(
        ctx.db.scalar(
            select(func.coalesce(func.sum(StockBalance.total_value), 0)).where(
                StockBalance.tenant_id == ctx.tenant_id
            )
        )
    )


def _equal(ctx: ListContext, held: Held, expected: int) -> None:
    assert _value(ctx) == expected
    assert balance(ctx, held.ids["own:stock_account"]) == expected


def _movements(ctx: ListContext, cause: str, status: str | None = None) -> int:
    where = [
        StockDocument.tenant_id == ctx.tenant_id,
        StockDocument.caused_by_kind == cause,
    ]
    if status is not None:
        where.append(StockDocument.status == status)
    return ctx.db.scalar(select(func.count(StockDocument.id)).where(*where))


def _by_hand_is_refused(cast: Cast, who: str, role: str, key: str) -> None:
    """The same person may not book a movement of their own."""
    with cast.acting(who, role) as ctx:
        found = ctx.db.scalars(
            select(StockDocument.id).where(StockDocument.tenant_id == ctx.tenant_id)
        ).first()
        with pytest.raises(ForbiddenError):
            carry_out(ctx, StockDocument, "book", found, key=f"{key}:by-hand")


def _delivered(cast: Cast, held: Held, key: str) -> tuple[str, str]:
    """Two routers ordered at 50 and accepted into stock by the pack's Stores;
    the supplier and the order line."""
    _books(cast, held, key)
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Parts")
    cast.hired("finance head", "head_of_finance")
    approved_by(cast, ASKED["purchase_order"].process, "head_of_finance")
    with cast.staff("buyer", BUYER) as ctx:
        line = {
            "description": "Router",
            "quantity_ordered": "2",
            "unit": "each",
            "unit_price": "50.00",
            "item_id": held.ids["item"],
        }
        make(
            ctx,
            held,
            f"{key}:order",
            "order",
            "purchase_order",
            given={
                "supplier_party_id": supplier,
                "ordered_on": _today(),
                "currency_code": "NGN",
            },
            lines={"purchase_order_line": [line]},
        )
        act(ctx, held, f"{key}:submit", "order", "purchase_order", "submit")
    with cast.acting("finance head", "head_of_finance") as ctx:
        act(ctx, held, f"{key}:approve", "order", "purchase_order", "approve")
    with cast.staff("store", STOREKEEPER) as ctx:
        model = kind("purchase_order_line").model
        ordered = str(
            ctx.db.scalars(
                select(model.id).where(model.tenant_id == ctx.tenant_id)
            ).one()
        )
        make(
            ctx,
            held,
            f"{key}:receipt",
            "receipt",
            "goods_receipt",
            given={
                "purchase_order": held.ids["order"],
                "received_on": _today(),
                "warehouse_id": held.ids["warehouse"],
            },
            lines={
                "goods_receipt_line": [
                    {"order_line": ordered, "received": "2", "refused": "0"}
                ]
            },
        )
    with cast.acting("stores", "stores") as ctx:
        act(ctx, held, f"{key}:accept", "receipt", "goods_receipt", "accept")
        _equal(ctx, held, 100)
    return supplier, ordered


def test_purchasing_sends_goods_back(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    _delivered(cast, held, key)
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
                "returned_on": _today(),
                "explanation": "One is faulty",
            },
            lines={
                "supplier_return_line": [{"receipt_line": received, "returned": "1"}]
            },
        )
    for _ in range(2):  # pressed twice: one movement
        with cast.acting("purchasing", "purchasing") as ctx:
            act(ctx, held, f"{key}:send", "return", "supplier_return", "send")
    with cast.acting("purchasing", "purchasing") as ctx:
        _equal(ctx, held, 50)
        assert _movements(ctx, "supplier_return") == 1
    _by_hand_is_refused(cast, "purchasing", "purchasing", key)


def test_the_accountant_books_a_dearer_bill(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    supplier, ordered = _delivered(cast, held, key)
    with cast.staff("setup", SETUP) as ctx:
        owed = open_account(ctx, held, "owed", "owed")
    with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
        line = {
            "description": "Router",
            "billed": "2",
            "unit_price": "60.00",
            "tax": "",
            "order_line": ordered,
        }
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
            lines={"supplier_bill_line": [line]},
        )
    with cast.acting("accountant", "accountant") as ctx:
        act(ctx, held, f"{key}:book", "bill", "supplier_bill", "book")
        _equal(ctx, held, 120)
        assert _movements(ctx, "bill_price", "booked") == 1
    _by_hand_is_refused(cast, "accountant", "accountant", key)


def _used_on_a_visit(cast: Cast, held: Held, key: str, installer: str | None) -> None:
    _books(cast, held, key)
    with cast.acting("stores", "stores") as ctx:
        _receive(ctx, held, f"{key}:receive")
    with cast.staff("field", of(DO_VISIT)) as ctx:
        given = {"warehouse_id": held.ids["warehouse"]}
        if installer is not None:
            given["installer_id"] = installer
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given=given,
        )
        when = {
            "set_scheduled_start": ctx.now.isoformat(),
            "set_scheduled_end": (ctx.now + timedelta(hours=2)).isoformat(),
        }
        act(ctx, held, f"{key}:plan", "visit", "visit", "plan", values=when)
        act(ctx, held, f"{key}:start", "visit", "visit", "start")
        # material is recorded once the visit is started
        used = {
            "item_code": ctx.db.get(Item, UUID(held.ids["item"])).sku,
            "quantity": "1",
        }
        act(ctx, held, f"{key}:used", "visit", "visit", "use_material", values=used)
        act(ctx, held, f"{key}:done", "visit", "visit", "complete")


def test_the_planner_approves_a_visit_that_used_material(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    _used_on_a_visit(cast, held, key, None)
    with cast.acting("planner", "planner") as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
        _equal(ctx, held, 50)
        assert _movements(ctx, "work_orders.visit", "booked") == 1
    _by_hand_is_refused(cast, "planner", "planner", key)


def test_no_ground_opens_a_movement_outside_its_press(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    _used_on_a_visit(cast, held, key, None)
    with cast.acting("planner", "planner") as ctx:
        draft = ctx.db.scalars(
            select(StockDocument.id).where(StockDocument.tenant_id == ctx.tenant_id)
        ).first()
        for name in (
            "work_orders.visit_approved",
            "work_orders.approval_taken_back",
            "procurement.document",
            "payables.document",
        ):
            with pytest.raises(ForbiddenError):
                run_command(
                    ctx,
                    RECORD_BOOK,
                    Act(draft),
                    Key("form", f"{key}:{name}"),
                    ground=Ground(name, UUID(held.ids["visit"])),
                )


def test_a_refused_approval_leaves_nothing(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    _used_on_a_visit(cast, held, key, None)
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        posting = ctx.db.scalars(
            select(StockPostingAccounts).where(
                StockPostingAccounts.tenant_id == ctx.tenant_id
            )
        ).one()
        item = kind("stock_posting")
        seen = item.kind.declared.spec.version.read(ctx, str(posting.id))
        save(
            ctx,
            item,
            str(posting.id),
            {"cost_account": ""},
            {},
            seen,
            key=f"{key}:no-cost-account",
        )
    with cast.acting("planner", "planner") as ctx:
        with pytest.raises(LedgerRefusal, match="account for stock"):
            act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
    with cast.acting("planner", "planner") as ctx:
        assert _movements(ctx, "work_orders.visit") == 0, "a draft was left"
        visit = ctx.db.get(kind("visit").model, UUID(held.ids["visit"]))
        assert visit.status == "completed"
        _equal(ctx, held, 100)


def test_whoever_did_the_visit_waits_for_somebody_else_where_said(cast: Cast) -> None:
    held = Held()
    key = f"case:{held.run}"
    technician = cast.hired("technician", "field_technician")
    _used_on_a_visit(cast, held, key, str(technician))
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            OTHERS_APPROVE_MATERIAL.domain,
            OTHERS_APPROVE_MATERIAL.key,
            "true",
            tenant_id=ctx.tenant_id,
        )
    with cast.acting("technician", "field_technician") as ctx:
        with refused_saying("You did this visit: somebody else approves it."):
            act(ctx, held, f"{key}:own", "visit", "visit", "approve")
    with cast.acting("planner", "planner") as ctx:
        act(ctx, held, f"{key}:approve", "visit", "visit", "approve")
        _equal(ctx, held, 50)


def test_a_network_operator_says_a_device_is_not_coming_back(cast: Cast) -> None:
    """D-1348: it went to cost when it was issued, so nothing is written off."""
    held = Held()
    key = f"case:{held.run}"
    serial = f"N-{held.run[:8]}".upper()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        _stock_setup(ctx, held, f"{key}:stock")
        make(
            ctx,
            held,
            f"{key}:tracked",
            "tracked",
            "item",
            given={"track_serials": "true"},
        )
    unused = dict.fromkeys(("lot", "lot_code", "serial", "place", "reservation"), "")
    for name, movement, source, target in (
        ("in", "receipt", "", held.ids["warehouse"]),
        ("out", "issue", held.ids["warehouse"], ""),
    ):
        with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
            line = {
                "item": held.ids["tracked"],
                "quantity": "1",
                "unit_cost": "50.00" if movement == "receipt" else "",
                "serial_numbers": serial,
                **unused,
            }
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "stock_movement",
                given={
                    "movement": movement,
                    "happened_on": _today(),
                    "from_warehouse": source,
                    "to_warehouse": target,
                },
                lines={"stock_movement_line": [line]},
            )
            act(ctx, held, f"{key}:{name}:book", name, "stock_movement", "book")
    with cast.staff("network", frozenset({"pon_access.customer_device.change"})) as ctx:
        device = service.add_customer_device(
            ctx.db,
            tenant_id=ctx.tenant_id,
            device_kind="router",
            serial_number=serial,
            vendor_family="Made",
            observed_at=ctx.now,
        )
        service.assign_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=AssignOnt(
                ont_id=device,
                expected=OntState.ADMITTED,
                service_subject_ref=str(uuid4()),
                assignment_ref=f"A-{serial}",
                assigned_at=ctx.now,
            ),
        )
        service.take_back_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=device,
            reason="Swapped",
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    held.ids["device"] = str(device)
    with cast.staff("reader", of(RECEIVE_STOCK)) as ctx:
        before = _value(ctx), balance(ctx, held.ids["own:stock_account"])
    # no ground opens the step outside the device's own press
    with cast.acting("operator", "network_operator") as ctx:
        piece = ctx.db.scalars(
            select(Serial.id).where(
                Serial.tenant_id == ctx.tenant_id, Serial.serial_number == serial
            )
        ).one()
        with pytest.raises(ForbiddenError):
            run_command(
                ctx,
                RECORD_LOST,
                Act(piece, values={"why": "Never returned"}),
                Key("form", f"{key}:outside"),
                ground=Ground("pon_access.not_coming_back", device),
            )
    with cast.acting("operator", "network_operator") as ctx:
        act(
            ctx,
            held,
            f"{key}:lost",
            "device",
            "customer_device",
            "not_coming_back",
            values={"why": "Never returned"},
        )
    with cast.staff("reader", of(RECEIVE_STOCK)) as ctx:
        status = ctx.db.scalars(
            select(Serial.status).where(
                Serial.tenant_id == ctx.tenant_id, Serial.serial_number == serial
            )
        ).one()
        assert status == SerialStatus.LOST.value
        assert (_value(ctx), balance(ctx, held.ids["own:stock_account"])) == before

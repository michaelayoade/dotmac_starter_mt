"""Stock movements and goods receipts on PostgreSQL, one test per known fault.

UNRUN: written with piece 8a, to be run in phase 13. The ledger is a stand-in
that keeps what it was asked and refuses a closed month.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_inventory import STOCK_INTAKE, module, on_hand
from dotmac_inventory.commands import CANCEL_RESERVATION, RESERVE_STOCK
from dotmac_inventory.contracts import (
    CostingMethod,
    DocumentKind,
    ReservationCancel,
    ReservationCreate,
)
from dotmac_inventory.counting import count_sheet
from dotmac_inventory.events import CancelledArgs, SoldLineArgs
from dotmac_inventory.migrations import versions_dir as inventory_versions
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    MaterialRequestLine,
    Serial,
    StockDemand,
    StockDocument,
    StockDocumentLine,
    StockPostingAccounts,
    Warehouse,
)
from dotmac_inventory.requests import return_to_store
from dotmac_inventory.service import InventoryError
from dotmac_inventory.sold import free_cancelled, take_sold
from dotmac_kernel import booking, command_guard
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.booking import LedgerRefusal
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Party, PartyRoleGrant, PartyType, Role
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.testing.commands import Actor, tenant_session, together
from dotmac_procurement import (
    accept_receipt,
    bind_bills,
    bind_stock,
    reverse_receipt,
)
from dotmac_procurement import module as procurement_module
from dotmac_procurement.contracts import PurchaseOrderStatus
from dotmac_procurement.migrations import versions_dir as procurement_versions
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseOrderChangeLine,
    PurchaseOrderLine,
    SupplierReturn,
    SupplierReturnLine,
)
from sqlalchemy import String, cast, create_engine, select, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from tests.test_inventory_isolation import (
    ASSEMBLY_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    _superuser_url,
    _url_for,
)

_DAY = date(2026, 12, 26)
_NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


class _Books:
    def __init__(self) -> None:
        self.standing: dict[tuple[str, uuid.UUID], Any] = {}
        self.closed = False

    def book(self, db, *, owner, kind, document_id, entry, **_: Any) -> str:
        if self.closed:
            raise LedgerRefusal("The month is closed.")
        self.standing[(kind, document_id)] = entry
        return f"E-{document_id.hex[:8]}"

    def reverse(self, db, *, kind, document_id, **_: Any) -> str | None:
        if self.closed:
            raise LedgerRefusal("The month is closed.")
        return "R" if self.standing.pop((kind, document_id), None) else None

    def booked(self, db, *, kind, document_id, **_: Any) -> str | None:
        return "E" if (kind, document_id) in self.standing else None


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[str, str]]:
    superuser = _superuser_url()
    name = f"stock_{uuid.uuid4().hex[:12]}"
    server = create_engine(superuser, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    setup = create_engine(_url_for(superuser, name), isolation_level="AUTOCOMMIT")
    with setup.connect() as connection:
        connection.execute(text("ALTER SCHEMA public OWNER TO app_admin"))
        connection.execute(text(f'GRANT CREATE ON DATABASE "{name}" TO app_admin'))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{name}" TO app_user'))
        connection.execute(text("GRANT USAGE ON SCHEMA public TO app_user"))
    setup.dispose()
    admin_url = _url_for(superuser, name, user="app_admin")
    previous = os.environ.get("MIGRATION_DATABASE_URL")
    try:
        from alembic.config import Config

        from alembic import command

        config = Config(str(REPO_ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(REPO_ROOT / "alembic"))
        config.set_main_option(
            "version_locations",
            f"{KERNEL_VERSIONS} {ASSEMBLY_VERSIONS} {inventory_versions()} "
            f"{procurement_versions()}",
        )
        os.environ["MIGRATION_DATABASE_URL"] = admin_url
        command.upgrade(config, "heads")
        yield admin_url, _url_for(superuser, name, user="app_user")
    finally:
        if previous is None:
            os.environ.pop("MIGRATION_DATABASE_URL", None)
        else:
            os.environ["MIGRATION_DATABASE_URL"] = previous
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" (FORCE)'))
        server.dispose()


@dataclass
class World:
    actor: Actor
    store: uuid.UUID
    other: uuid.UUID
    item: uuid.UUID
    books: _Books
    numbers: int = 0
    lots: uuid.UUID | None = field(default=None)

    def do(self, work: Any) -> Any:
        with tenant_session(self.actor.engine, self.actor.tenant_id) as db:
            self.actor.sign_in(db)
            return work(self.actor.context(db, _NOW))

    def movement(self, kind: DocumentKind, quantity: str, **more: Any) -> uuid.UUID:
        self.numbers += 1
        line = {
            "item": more.pop("item", self.item),
            "quantity": Decimal(quantity),
        }
        for name in ("unit_cost", "lot_code", "reservation", "serial_numbers"):
            if name in more:
                line[name] = more.pop(name)
        if "unit_cost" in line:
            line["currency_code"] = "NGN"
        if kind in (DocumentKind.RECEIPT,):
            more.setdefault("to_warehouse", self.store)
        else:
            more.setdefault("from_warehouse", self.store)

        def make(ctx: Any) -> uuid.UUID:
            document = StockDocument(
                id=uuid.uuid4(),
                tenant_id=ctx.tenant_id,
                number=f"SM-{self.numbers}-{uuid.uuid4().hex[:6]}",
                movement=kind,
                happened_on=_DAY,
                **more,
            )
            ctx.db.add(document)
            ctx.db.flush()
            ctx.db.add(
                StockDocumentLine(
                    tenant_id=ctx.tenant_id, document=document.id, line=1, **line
                )
            )
            return document.id

        return self.do(make)

    def act(self, document: uuid.UUID, code: str, **said: Any) -> Any:
        return self.do(
            lambda ctx: carry_out(
                ctx,
                StockDocument,
                code,
                document,
                key=Key("form", uuid.uuid4().hex),
                **said,
            )
        )

    def booked(self, kind: DocumentKind, quantity: str, **more: Any) -> uuid.UUID:
        document = self.movement(kind, quantity, **more)
        self.act(document, "book")
        return document

    def held(self) -> Decimal:
        return self.do(lambda ctx: on_hand(ctx.db, ctx.tenant_id, self.item))

    def order(self, quantity: str, price: str = "5") -> tuple[uuid.UUID, uuid.UUID]:
        def make(ctx: Any) -> tuple[uuid.UUID, uuid.UUID]:
            total = Decimal(quantity) * Decimal(price)
            order = PurchaseOrder(
                tenant_id=ctx.tenant_id,
                order_number=f"PO-{uuid.uuid4().hex[:8]}",
                supplier_ref=str(uuid.uuid4()),
                ordered_on=_DAY,
                currency_code="NGN",
                subtotal=total,
                tax_amount=0,
                total_amount=total,
                created_by_ref="test",
            )
            ctx.db.add(order)
            ctx.db.flush()
            line = PurchaseOrderLine(
                tenant_id=ctx.tenant_id,
                order_id=order.id,
                line_number=1,
                description="Cable",
                quantity_ordered=Decimal(quantity),
                unit="each",
                unit_price=Decimal(price),
                line_amount=total,
                tax_amount=0,
                item_ref=str(self.item),
            )
            ctx.db.add(line)
            ctx.db.flush()
            # lines are written while the order is a draft
            order.status = PurchaseOrderStatus.APPROVED
            return order.id, line.id

        return self.do(make)

    def receipt(
        self, order: tuple[uuid.UUID, uuid.UUID], received: str, store: bool = True
    ) -> uuid.UUID:
        def make(ctx: Any) -> uuid.UUID:
            receipt = GoodsReceipt(
                id=uuid.uuid4(),
                tenant_id=ctx.tenant_id,
                number=uuid.uuid4().hex[:8],
                purchase_order=order[0],
                received_on=_DAY,
                warehouse=str(self.store) if store else None,
            )
            ctx.db.add(receipt)
            ctx.db.flush()
            ctx.db.add(
                GoodsReceiptLine(
                    tenant_id=ctx.tenant_id,
                    receipt=receipt.id,
                    line=1,
                    order_line=order[1],
                    received=Decimal(received),
                )
            )
            return receipt.id

        return self.do(make)

    def accept(self, receipt: uuid.UUID) -> Any:
        return self.do(
            lambda ctx: accept_receipt(ctx, receipt, key=Key("form", uuid.uuid4().hex))
        )


@pytest.fixture
def world(database) -> Iterator[World]:
    admin, engine = create_engine(database[0]), create_engine(database[1])
    before = active_permissions()
    modules = [module, procurement_module]
    install_permissions(PermissionCatalogue.from_manifests(modules))
    install_audit_actions(AuditActionRegistry.from_manifests(modules))
    command_guard.guard(modules)
    books = _Books()
    booking.bind_ledger(books)
    bind_stock(STOCK_INTAKE)
    tenant_id, person = uuid.uuid4(), uuid.uuid4()
    with admin.begin() as connection:
        connection.execute(
            text("INSERT INTO public.tenants (id, slug, name) VALUES (:i, :s, 'T')"),
            {"i": tenant_id, "s": f"t-{tenant_id.hex[:10]}"},
        )
    with Session(admin) as db:
        role = Role(tenant_id=tenant_id, slug="admin", name="Admin")
        db.add_all(
            [
                role,
                Party(
                    id=person,
                    tenant_id=tenant_id,
                    party_type=PartyType.person,
                    display_name="Storekeeper",
                ),
            ]
        )
        db.flush()
        db.add(PartyRoleGrant(tenant_id=tenant_id, party_id=person, role_id=role.id))
        db.commit()
    actor = Actor(engine, tenant_id, str(person), frozenset())
    with tenant_session(engine, tenant_id) as db:
        actor.sign_in(db)
        store = Warehouse(tenant_id=tenant_id, code="A", name="Store")
        other = Warehouse(tenant_id=tenant_id, code="B", name="Van")
        item = Item(
            tenant_id=tenant_id,
            sku="CABLE",
            name="Cable",
            base_uom="each",
            currency_code="NGN",
        )
        accounts = StockPostingAccounts(
            tenant_id=tenant_id,
            name="Stock accounts",
            **{
                f"{kind}_account": str(uuid.uuid4())
                for kind in ("stock", "cost", "intake", "adjustment", "difference")
            },
        )
        db.add_all([store, other, item, accounts])
        db.flush()
        ids = store.id, other.id, item.id
    try:
        yield World(actor, *ids, books)
    finally:
        bind_stock(None)
        bind_bills(None)
        booking.bind_ledger(None)
        install_permissions(before)
        engine.dispose()
        admin.dispose()


# ── the road ──────────────────────────────────────────────────────────────


def test_never_below_zero_unless_the_warehouse_allows_it(world: World) -> None:
    short = world.movement(DocumentKind.ISSUE, "1")
    with pytest.raises(ConflictError):
        world.act(short, "book")

    def allow(ctx: Any) -> None:
        ctx.db.get(Warehouse, world.store).allow_negative = True

    world.do(allow)
    world.act(short, "book")
    assert world.held() == -1


def test_two_people_cannot_take_the_same_last_item(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "1", unit_cost=Decimal(5))
    first = world.movement(DocumentKind.ISSUE, "1")
    second = world.movement(DocumentKind.ISSUE, "1")
    one, two, waited = together(
        lambda: world.act(first, "book"), lambda: world.act(second, "book")
    )
    assert waited and one.error is None and two.error is not None
    assert world.held() == 0


def test_a_movement_is_reversed_once_and_the_books_end_at_nothing(
    world: World,
) -> None:
    receipt = world.booked(DocumentKind.RECEIPT, "10", unit_cost=Decimal(5))
    world.act(receipt, "reverse", reason="wrong", day=_DAY)
    world.act(receipt, "reverse", reason="wrong", day=_DAY)
    assert world.held() == 0 and not world.books.standing


def test_what_came_later_goes_first(world: World) -> None:
    receipt = world.booked(DocumentKind.RECEIPT, "2", unit_cost=Decimal(5))
    world.booked(DocumentKind.ISSUE, "2")
    with pytest.raises(ConflictError):
        world.act(receipt, "reverse", reason="wrong", day=_DAY)


def test_a_count_keeps_what_moved_after_it_was_counted(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "10", unit_cost=Decimal(5))
    count = world.movement(DocumentKind.COUNT, "9")
    world.booked(DocumentKind.ISSUE, "2")
    world.act(count, "book")
    assert world.held() == 7


def test_a_transfer_moves_the_value_and_books_nothing(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "3", unit_cost=Decimal(5))
    move = world.booked(DocumentKind.TRANSFER, "2", to_warehouse=world.other)
    assert world.held() == 3
    assert ("stock_movement", move) not in world.books.standing


# ── the known faults ──────────────────────────────────────────────────────


def test_d07_reserved_stock_is_issued_once(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "4", unit_cost=Decimal(5))
    held = world.do(
        lambda ctx: _run(
            ctx,
            RESERVE_STOCK,
            ReservationCreate(world.item, world.store, Decimal(4), "line-1"),
        )
    )
    world.booked(DocumentKind.ISSUE, "4", reservation=str(held.record_id))
    again = world.movement(DocumentKind.ISSUE, "4", reservation=str(held.record_id))
    with pytest.raises(InventoryError, match="reservation"):
        world.act(again, "book")


def test_d08_what_is_on_hand_is_the_sum_of_the_movements(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "10", unit_cost=Decimal(5))
    first = world.movement(DocumentKind.ISSUE, "3")
    second = world.movement(DocumentKind.ISSUE, "4")
    together(lambda: world.act(first, "book"), lambda: world.act(second, "book"))
    stored = world.do(
        lambda ctx: ctx.db.scalar(
            text(
                "SELECT quantity_on_hand FROM mod_inventory.stock_balances "
                "WHERE item_id = :i"
            ),
            {"i": world.item},
        )
    )
    assert stored == world.held() == 3


def test_d55_one_goods_receipt_is_booked_once(world: World) -> None:
    receipt = world.receipt(world.order("5"), "5")
    world.accept(receipt)
    world.accept(receipt)
    assert world.held() == 5
    assert len(world.books.standing) == 1


def test_d56_issue_and_cancel_of_a_reservation_do_not_deadlock(
    world: World,
) -> None:
    world.booked(DocumentKind.RECEIPT, "4", unit_cost=Decimal(5))
    held = world.do(
        lambda ctx: _run(
            ctx,
            RESERVE_STOCK,
            ReservationCreate(world.item, world.store, Decimal(4), "line-2"),
        )
    )
    issue = world.movement(DocumentKind.ISSUE, "4", reservation=str(held.record_id))
    one, two, waited = together(
        lambda: world.act(issue, "book"),
        lambda: world.do(
            lambda ctx: _run(
                ctx, CANCEL_RESERVATION, ReservationCancel(held.record_id, "no")
            )
        ),
    )
    assert waited and one.error is None
    assert "deadlock" not in str(two.error).lower()


def test_d57_one_lot_never_holds_two_costs(world: World) -> None:
    def by_lot(ctx: Any) -> uuid.UUID:
        item = Item(
            tenant_id=ctx.tenant_id,
            sku="SFP",
            name="SFP",
            base_uom="each",
            currency_code="NGN",
            costing_method=CostingMethod.FIFO,
            track_lots=True,
        )
        ctx.db.add(item)
        ctx.db.flush()
        return item.id

    item = world.do(by_lot)
    world.booked(
        DocumentKind.RECEIPT, "1", item=item, unit_cost=Decimal(5), lot_code="L1"
    )
    second = world.movement(
        DocumentKind.RECEIPT, "1", item=item, unit_cost=Decimal(9), lot_code="L1"
    )
    with pytest.raises(InventoryError, match="another cost"):
        world.act(second, "book")


def test_d58_reserving_again_after_a_cancellation_reserves(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "4", unit_cost=Decimal(5))
    line = ReservationCreate(world.item, world.store, Decimal(4), "line-3")
    first = world.do(lambda ctx: _run(ctx, RESERVE_STOCK, line))
    world.do(
        lambda ctx: _run(
            ctx, CANCEL_RESERVATION, ReservationCancel(first.record_id, "no")
        )
    )
    second = world.do(lambda ctx: _run(ctx, RESERVE_STOCK, line))
    assert second.record_id != first.record_id


def test_d208_goods_that_left_for_an_invoice_come_back(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "2", unit_cost=Decimal(5))
    sold = world.booked(
        DocumentKind.ISSUE, "1", reference="invoice", explanation="returned"
    )
    world.act(sold, "reverse", reason="returned", day=_DAY)
    assert world.held() == 2
    assert ("stock_movement", sold) not in world.books.standing


def test_d246_accepted_goods_are_in_stock_or_nothing_is_saved(
    world: World,
) -> None:
    order = world.order("5")
    nowhere = world.receipt(order, "5", store=False)
    # today ContractError, which the page shows as something failed
    with pytest.raises(ConflictError, match="warehouse"):
        world.accept(nowhere)
    assert world.held() == 0
    receipt = world.receipt(order, "5")
    world.accept(receipt)
    world.do(
        lambda ctx: reverse_receipt(
            ctx,
            receipt,
            key=Key("form", uuid.uuid4().hex),
            day=_DAY,
            reason="sent back",
        )
    )
    assert world.held() == 0 and not world.books.standing


def test_d266_a_bill_moves_no_stock_and_holds_its_receipt(world: World) -> None:
    receipt = world.receipt(world.order("2"), "2")
    world.accept(receipt)
    bind_bills(lambda db, tenant_id, receipt_id: ["BILL-1"])
    # today ContractError, which the page shows as something failed
    with pytest.raises(ConflictError, match="BILL-1"):
        world.do(
            lambda ctx: reverse_receipt(
                ctx,
                receipt,
                key=Key("form", uuid.uuid4().hex),
                day=_DAY,
                reason="rejected",
            )
        )
    assert world.held() == 2


def test_d269_nothing_is_accepted_into_a_closed_month(world: World) -> None:
    order = world.order("5")
    receipt = world.receipt(order, "5")
    world.books.closed = True
    with pytest.raises(LedgerRefusal):
        world.accept(receipt)
    assert world.held() == 0
    status = world.do(
        lambda ctx: ctx.db.scalar(
            select(GoodsReceipt.status).where(GoodsReceipt.id == receipt)
        )
    )
    assert str(status) == "draft"


def test_receiving_above_the_order_needs_the_setting(world: World) -> None:
    order = world.order("5")
    with pytest.raises(ConflictError, match="More would come in than was ordered"):
        world.accept(world.receipt(order, "6"))
    assert world.held() == 0


def _run(ctx: Any, command: Any, value: Any) -> Any:
    from dotmac_kernel.commands import run_command

    return run_command(ctx, command, value, Key("form", uuid.uuid4().hex))


def test_d318_value_left_by_a_reversal_goes_to_the_difference(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "10", unit_cost=Decimal(100))
    second = world.booked(DocumentKind.RECEIPT, "10", unit_cost=Decimal(200))
    world.booked(DocumentKind.ISSUE, "10", explanation="used")
    world.act(second, "reverse", reason="wrong price", day=_DAY)
    assert world.held() == 0
    entry = world.books.standing[("stock_difference", second)]
    assert sorted((line.debit, line.credit) for line in entry.lines) == [
        (Decimal(0), Decimal(500)),
        (Decimal(500), Decimal(0)),
    ]


def test_an_approved_order_is_not_edited(world: World) -> None:
    order_id, line_id = world.order("5")

    def edit(ctx: Any) -> None:
        ctx.db.get(PurchaseOrderLine, line_id).unit_price = Decimal(1)
        ctx.db.flush()

    with pytest.raises(ProgrammingError, match=r"submitted purchase order .*immutable"):
        world.do(edit)


def _change(world: World, order: tuple[uuid.UUID, uuid.UUID], ordered: str) -> Any:
    def make(ctx: Any) -> uuid.UUID:
        change = PurchaseOrderChange(
            id=uuid.uuid4(),
            tenant_id=ctx.tenant_id,
            number=uuid.uuid4().hex[:8],
            purchase_order=order[0],
            explanation="less",
        )
        ctx.db.add(change)
        ctx.db.flush()
        ctx.db.add(
            PurchaseOrderChangeLine(
                tenant_id=ctx.tenant_id,
                change_order=change.id,
                line=1,
                order_line=order[1],
                ordered=Decimal(ordered),
                unit_price=Decimal(5),
            )
        )
        return change.id

    return world.do(make)


def _carry(world: World, model: type, record: uuid.UUID, code: str) -> Any:
    return world.do(
        lambda ctx: carry_out(
            ctx, model, code, record, key=Key("form", uuid.uuid4().hex)
        )
    )


def test_a_change_order_never_goes_below_what_came_in(world: World) -> None:
    order = world.order("5")
    world.accept(world.receipt(order, "3"))
    # today ContractError, which the page shows as something failed
    with pytest.raises(ConflictError, match="received"):
        _carry(world, PurchaseOrderChange, _change(world, order, "2"), "submit")


def test_an_approved_change_order_changes_the_order(world: World) -> None:
    order = world.order("5")
    change = _change(world, order, "4")
    _carry(world, PurchaseOrderChange, change, "submit")
    _carry(world, PurchaseOrderChange, change, "approve")
    found = world.do(lambda ctx: ctx.db.get(PurchaseOrder, order[0]))
    assert (found.version, found.total_amount) == (2, Decimal(20))


def test_part_of_a_receipt_goes_back_once(world: World) -> None:
    order = world.order("5")
    receipt = world.receipt(order, "5")
    world.accept(receipt)

    def send(returned: str) -> Any:
        def make(ctx: Any) -> uuid.UUID:
            source = ctx.db.scalar(
                select(GoodsReceiptLine.id).where(GoodsReceiptLine.receipt == receipt)
            )
            document = SupplierReturn(
                id=uuid.uuid4(),
                tenant_id=ctx.tenant_id,
                number=uuid.uuid4().hex[:8],
                receipt=receipt,
                returned_on=_DAY,
                explanation="faulty",
            )
            ctx.db.add(document)
            ctx.db.flush()
            ctx.db.add(
                SupplierReturnLine(
                    tenant_id=ctx.tenant_id,
                    supplier_return=document.id,
                    line=1,
                    receipt_line=source,
                    returned=Decimal(returned),
                )
            )
            return document.id

        return _carry(world, SupplierReturn, world.do(make), "send")

    send("2")
    assert world.held() == 3
    with pytest.raises(ConflictError, match="More would go back"):
        send("4")
    assert world.held() == 3


# ── material requests ─────────────────────────────────────────────────────


def _request(world: World, quantity: str) -> uuid.UUID:
    def make(ctx: Any) -> uuid.UUID:
        request = MaterialRequest(tenant_id=ctx.tenant_id, warehouse=world.store)
        ctx.db.add(request)
        ctx.db.flush()
        ctx.db.add(
            MaterialRequestLine(
                tenant_id=ctx.tenant_id,
                request=request.id,
                line=1,
                item=world.item,
                quantity=Decimal(quantity),
            )
        )
        return request.id

    request = world.do(make)
    for code in ("submit", "approve"):
        _carry(world, MaterialRequest, request, code)
    return request


def _drafts(world: World, request: uuid.UUID) -> list[uuid.UUID]:
    return world.do(
        lambda ctx: list(
            ctx.db.scalars(
                select(StockDocument.id)
                .join(
                    StockDocumentLine,
                    StockDocumentLine.document == StockDocument.id,
                )
                .join(
                    MaterialRequestLine,
                    cast(MaterialRequestLine.id, String)
                    == StockDocumentLine.cause_line,
                )
                .where(
                    MaterialRequestLine.request == request,
                    StockDocument.status == "draft",
                )
            )
        )
    )


def _status(world: World, request: uuid.UUID) -> str:
    return world.do(lambda ctx: ctx.db.get(MaterialRequest, request).status.value)


def test_a_request_waits_and_is_prepared_when_stock_arrives(world: World) -> None:
    request = _request(world, "3")
    assert not _drafts(world, request) and world.held() == 0
    world.booked(DocumentKind.RECEIPT, "5", unit_cost=Decimal(5))
    (issue,) = _drafts(world, request)
    assert world.held() == 5  # prepared, not moved
    world.act(issue, "book")
    assert world.held() == 2 and _status(world, request) == "issued"


def test_no_more_is_issued_than_was_asked(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "5", unit_cost=Decimal(5))
    request = _request(world, "2")
    (issue,) = _drafts(world, request)

    def more(ctx: Any) -> None:
        line = ctx.db.scalar(
            select(StockDocumentLine).where(StockDocumentLine.document == issue)
        )
        line.quantity = Decimal(3)

    world.do(more)
    with pytest.raises(ConflictError):
        world.act(issue, "book")


def test_a_return_names_the_issue_and_takes_the_cost_back(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "5", unit_cost=Decimal(5))
    issue = world.booked(DocumentKind.ISSUE, "4")
    world.do(lambda ctx: return_to_store(ctx, issue, {}))
    back = world.do(
        lambda ctx: ctx.db.scalar(
            select(StockDocument.id).where(
                StockDocument.caused_by_kind == "material_return"
            )
        )
    )
    world.act(back, "book")
    assert world.held() == 5
    with pytest.raises(ConflictError):  # nothing is left to give back
        world.do(lambda ctx: return_to_store(ctx, issue, {}))


# ── sold lines ────────────────────────────────────────────────────────────


def test_a_line_sold_twice_is_noted_once(world: World) -> None:
    args = SoldLineArgs(
        order_id=uuid.uuid4(),
        line_id=uuid.uuid4(),
        catalogue_ref="CABLE",
        quantity=Decimal(3),
    )
    context = SimpleNamespace(tenant_id=world.actor.tenant_id)

    def twice(ctx: Any) -> int:
        take_sold(ctx.db, args, context)
        take_sold(ctx.db, args, context)
        return len(ctx.db.scalars(select(StockDemand)).all())

    assert world.do(twice) == 1  # nothing is in the store: noted, and short


def test_a_sale_that_arrives_after_its_cancel_reserves_nothing(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "5", unit_cost=Decimal(5))
    order, line = uuid.uuid4(), uuid.uuid4()
    context = SimpleNamespace(tenant_id=world.actor.tenant_id)

    def cancelled_then_sold(ctx: Any) -> int:
        free_cancelled(ctx.db, CancelledArgs(order_id=order), context)
        sold = SoldLineArgs(
            order_id=order, line_id=line, catalogue_ref="CABLE", quantity=Decimal(3)
        )
        take_sold(ctx.db, sold, context)
        return len(ctx.db.scalars(select(StockDemand)).all())

    assert world.do(cancelled_then_sold) == 0


def test_an_untouched_count_sheet_changes_nothing(world: World) -> None:
    world.booked(DocumentKind.RECEIPT, "5", unit_cost=Decimal(5))
    world.do(lambda ctx: count_sheet(ctx, world.store, {}))
    sheet = world.do(
        lambda ctx: ctx.db.scalar(
            select(StockDocument.id).where(StockDocument.movement == "count")
        )
    )
    world.booked(DocumentKind.ISSUE, "2")
    world.act(sheet, "book")
    assert world.held() == 3


def test_a_device_not_scanned_is_written_off(world: World) -> None:
    def piece_item(ctx: Any) -> uuid.UUID:
        item = Item(
            tenant_id=ctx.tenant_id,
            sku="ONT",
            name="ONT",
            base_uom="each",
            currency_code="NGN",
            costing_method=CostingMethod.WEIGHTED_AVERAGE,
            track_serials=True,
        )
        ctx.db.add(item)
        ctx.db.flush()
        return item.id

    item = world.do(piece_item)
    world.booked(
        DocumentKind.RECEIPT,
        "3",
        item=item,
        unit_cost=Decimal(5),
        serial_numbers="A\nB\nC",
    )
    unscanned = world.movement(DocumentKind.COUNT, "3", item=item)
    with pytest.raises(InventoryError, match="scan each number"):
        world.act(unscanned, "book")
    world.booked(DocumentKind.COUNT, "0", item=item, serial_numbers="A\nC\nD")
    held = world.do(
        lambda ctx: {
            row.serial_number: row.status
            for row in ctx.db.scalars(select(Serial).where(Serial.item_id == item))
        }
    )
    assert held == {"A": "available", "B": "issued", "C": "available", "D": "available"}

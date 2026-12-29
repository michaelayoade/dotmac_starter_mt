"""What this application says to purchasing and to payables: who bills whom,
and who approves a change order. Neither module imports the other."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import NAMESPACE_OID, UUID, uuid5

from dotmac_accounting.receipt_booking import same_type
from dotmac_assets.books import (
    asset_from_purchase,
    correct_bought_cost,
    ledger_book_of,
    why_not_withdrawn,
    withdraw_bought_asset,
)
from dotmac_assets.contracts import BoughtAsset
from dotmac_assets.models import Asset, AssetCategory
from dotmac_assets.settings import values_on
from dotmac_inventory.free import free_stock
from dotmac_inventory.holding import held
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    RequestStatus,
    StockLevel,
)
from dotmac_inventory.requests import available, outstanding
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_payables import (
    bind_goods,
    bind_project_lines,
    procurement_link,  # binds what the two bring
)
from dotmac_payables import require_bound as payables_bound
from dotmac_payables.capitalise import piece_cost
from dotmac_payables.match import (
    billed_parts,
    bind_line_account,
    bind_price_books,
)
from dotmac_payables.records import AdvanceStatus, SupplierAdvance, advance_left
from dotmac_payables.returns import held_dearer, returned_worth
from dotmac_people.leaving import LEAVER_DUES, LeaverDues
from dotmac_people.models import Employee
from dotmac_procurement import (
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    approvals_link,  # binds who approves
    bind_bills,
    bind_stock,
)
from dotmac_procurement import require_bound as procurement_bound
from dotmac_procurement.contracts import ContractError
from dotmac_procurement.dues_point import CONTRACT_DUES, ContractDues
from dotmac_procurement.models import VendorPerson
from dotmac_procurement.ports import (
    ShortLine,
    bind_asker,
    bind_asset_accounts,
    bind_billed_parts,
    bind_held_dearer,
    bind_intake_account,
    bind_level_short,
    bind_piece_cost,
    bind_return_rate,
    bind_returned_worth,
    bind_shortage,
    stock_item,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.example import intake_accounts
from app.example.prices import (
    bills_holding,
    book_return_rate,
    difference_account,
    price_books,
    unbook_return_rate,
)


class _Assets:
    """What buying hands to assets; neither module imports the other.

    No right of its own: the caller's document asked its right, and another
    price on a bill or credit is asked in prices.py ``gate``."""

    def is_asset_line(self, ctx: ListContext, order_line: UUID) -> bool:
        line = ctx.db.get(PurchaseOrderLine, order_line)
        return line is not None and line.asset_category_id is not None

    def make(
        self,
        ctx: ListContext,
        *,
        ref: str,
        name: str,
        category_id: UUID,
        cost: Decimal | None,
        currency: str,
        day: date,
        serial: str | None,
        supplier: str | None,
    ) -> None:
        asset_from_purchase(
            ctx.db,
            tenant_id=ctx.tenant_id,
            bought=BoughtAsset(
                bought_ref=ref,
                code=f"P-{uuid5(NAMESPACE_OID, ref).hex[:10].upper()}",
                name=name,
                category_id=category_id,
                cost=cost,
                currency=currency,
                acquired_on=day,
                supplier_ref=supplier,
                actor_id=None if ctx.actor is None else UUID(ctx.actor_id),
                serial_number=serial,
            ),
        )

    def rate_of(
        self, ctx: ListContext, order_line: UUID, number: int
    ) -> Decimal | None:
        for said, rate in ctx.db.execute(
            select(GoodsReceiptLine.asset_pieces, GoodsReceipt.rate)
            .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
            .where(
                GoodsReceiptLine.tenant_id == ctx.tenant_id,
                GoodsReceiptLine.order_line == order_line,
                GoodsReceipt.status == "accepted",
            )
        ):
            if str(number) in (said or "").split(","):
                return Decimal(rate or 1)
        return None

    def gone(self, ctx: ListContext, ref: str) -> str:
        asset = ctx.db.scalar(
            select(Asset).where(
                Asset.tenant_id == ctx.tenant_id, Asset.bought_ref == ref
            )
        )
        book = (
            None if asset is None else ledger_book_of(ctx.db, ctx.tenant_id, asset.id)
        )
        if book is None:
            return ""
        if book.status != "active":
            return "is no longer held"
        if book.start_on is not None and book.months_taken >= book.months:
            return "is written off in full"
        return ""

    def made(self, ctx: ListContext, prefix: str) -> dict[str, Decimal | None]:
        found = ctx.db.scalars(
            select(Asset).where(
                Asset.tenant_id == ctx.tenant_id,
                Asset.bought_ref.startswith(prefix),
            )
        )
        out: dict[str, Decimal | None] = {}
        for asset in found:
            book = ledger_book_of(ctx.db, ctx.tenant_id, asset.id)
            out[str(asset.bought_ref)] = None if book is None else book.booked_cost
        return out

    def serials(self, ctx: ListContext, prefix: str) -> dict[str, str | None]:
        rows = ctx.db.execute(
            select(Asset.bought_ref, Asset.serial_number).where(
                Asset.tenant_id == ctx.tenant_id, Asset.bought_ref.startswith(prefix)
            )
        )
        return {str(ref): serial for ref, serial in rows}

    def why_not(self, ctx: ListContext, ref: str) -> str | None:
        return why_not_withdrawn(ctx.db, tenant_id=ctx.tenant_id, bought_ref=ref)

    def withdraw(self, ctx: ListContext, ref: str, reason: str) -> None:
        withdraw_bought_asset(
            ctx.db,
            tenant_id=ctx.tenant_id,
            bought_ref=ref,
            reason=reason,
            actor_id=None if ctx.actor is None else UUID(ctx.actor_id),
        )

    def correct(
        self,
        ctx: ListContext,
        *,
        order_line: UUID | None,
        ref: str,
        difference: Decimal,
        correction_ref: str,
        day: date,
    ) -> str:
        parked = None
        if order_line is not None:
            parked = _piece_account(ctx.db, ctx.tenant_id, ref) or _line_account(
                ctx.db, ctx.tenant_id, order_line, None
            )
        return correct_bought_cost(
            ctx.db,
            tenant_id=ctx.tenant_id,
            bought_ref=ref,
            difference=difference,
            correction_ref=correction_ref,
            day=day,
            actor_id=None if ctx.actor is None else UUID(ctx.actor_id),
            parked_account_id=None if parked is None else UUID(str(parked)),
        )


_ASSET_MAKER = _Assets()


def _stock_held(ctx: ListContext, party_id: UUID) -> list[str]:
    """What a leaver still has of the stores' goods."""
    db, tenant_id = ctx.db, ctx.tenant_id
    employee = db.scalar(
        select(Employee.id).where(
            Employee.tenant_id == tenant_id, Employee.party_id == party_id
        )
    )
    return [] if employee is None else held(db, tenant_id, "employee", employee)


def _contractor_stock(db: Session, tenant_id: UUID, supplier: UUID) -> list[str]:
    """Our stock in the places held by the contractor's people, those already
    ended too: they may still have it. A place is held by the vendor person's
    record, not by their party."""
    people = db.scalars(
        select(VendorPerson.id).where(
            VendorPerson.tenant_id == tenant_id,
            VendorPerson.supplier_id == supplier,
        )
    ).all()
    return [
        f"Our stock: {line}"
        for person in people
        for line in held(db, tenant_id, "installer", person)
    ]


def _advances_left(db: Session, tenant_id: UUID, supplier: UUID) -> list[str]:
    found = db.scalars(
        select(SupplierAdvance)
        .where(
            SupplierAdvance.tenant_id == tenant_id,
            SupplierAdvance.supplier == supplier,
            SupplierAdvance.status == AdvanceStatus.PAID,
        )
        .order_by(SupplierAdvance.paid_on)
    )
    return [
        f"Advance {row.number} not used up: {row.currency_code} {left:,.2f}"
        for row in found
        if (left := advance_left(row)) > 0
    ]


module = ModuleManifest(
    code="example_buying",
    version="0.1.0",
    core=False,
    dependencies=(
        "approvals",
        "assets",
        "inventory",
        "payables",
        "people",
        "procurement",
    ),
    contributions=(
        Contribution("procurement.assets", Partner("assets", _ASSET_MAKER)),
        Contribution("payables.assets", Partner("assets", _ASSET_MAKER)),
        Contribution(LEAVER_DUES, LeaverDues("stock_held", _stock_held)),
        Contribution(CONTRACT_DUES, ContractDues("stock_held", _contractor_stock)),
        Contribution(
            CONTRACT_DUES,
            ContractDues(
                "advances",
                _advances_left,
                permission="payables.supplier_advance.read",
                without="There are advances not used up.",
            ),
        ),
    ),
)


def _goods(db: Session, tenant_id: UUID, ids: Sequence[UUID]) -> frozenset[UUID]:
    """The order lines for goods the store keeps."""
    return frozenset(
        line.id
        for line in db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.id.in_(ids),
            )
        )
        if stock_item(line) is not None and line.asset_category_id is None
    )


def _project_lines(db: Session, tenant_id: UUID, project_id: UUID) -> frozenset[UUID]:
    """The order lines that are a project's: by their own, else their order's."""
    return frozenset(
        db.scalars(
            select(PurchaseOrderLine.id)
            .join(PurchaseOrder, PurchaseOrder.id == PurchaseOrderLine.order_id)
            .where(
                PurchaseOrder.tenant_id == tenant_id,
                func.coalesce(PurchaseOrderLine.project_id, PurchaseOrder.project_id)
                == project_id,
            )
        )
    )


def _short(
    db: Session, tenant_id: UUID, request_id: UUID
) -> tuple[UUID | None, list[ShortLine]]:
    """What an approved material request asks that its store cannot give."""
    request = db.get(MaterialRequest, request_id)
    if request is None or request.tenant_id != tenant_id:
        raise ContractError("the material request was not found")
    if request.status != RequestStatus.APPROVED:
        raise ContractError("the material request is not approved")
    wanted: dict[UUID, Decimal] = {}
    for line, left in outstanding(db, tenant_id, request.id):
        wanted[line.item] = wanted.get(line.item, Decimal(0)) + left
    out = []
    for item_id, quantity in wanted.items():
        short = quantity - available(db, tenant_id, item_id, request.warehouse)
        item = db.get(Item, item_id)
        if short > 0 and item is not None:
            out.append(ShortLine(item.id, item.name, short, item.base_uom))
    return _asker(db, tenant_id, request_id), out


def _level_short(
    db: Session, tenant_id: UUID, level_id: UUID, percent: int
) -> ShortLine:
    """What brings a low level up to ``percent`` of its low mark."""
    level = db.get(StockLevel, level_id)
    if level is None or level.tenant_id != tenant_id:
        raise ContractError("the stock level was not found")
    item = db.get(Item, level.item)
    free = free_stock(db, tenant_id, level.item, level.warehouse)
    wanted = level.reorder_at * percent / 100 - free
    if item is None or free > level.reorder_at or wanted <= 0:
        raise ContractError("this stock is not low")
    return ShortLine(item.id, item.name, wanted, item.base_uom)


def _asker(db: Session, tenant_id: UUID, request_id: UUID) -> UUID | None:
    request = db.get(MaterialRequest, request_id)
    if request is None or request.tenant_id != tenant_id:
        return None
    return UUID(request.asked_by_ref) if request.asked_by_ref else None


def _received_account(
    db: Session, tenant_id: UUID, order_line: UUID, before: Decimal, quantity: Decimal
) -> UUID | None:
    """The account a delivery is booked on: what a bill that came first was
    booked on, else the one set today. Only goods take a bill's account: an
    ordinary cost billed first says nothing about what is received."""
    now = intake_accounts.today(db, tenant_id)
    if now is None:
        return None
    line = db.get(PurchaseOrderLine, order_line)
    if line is None or (line.asset_category_id is None and not stock_item(line)):
        return now
    ahead = intake_accounts.billed_ahead(db, tenant_id, order_line, before, quantity)
    if len(ahead) > 1:
        raise ContractError(
            "Bills that came first booked these goods on two accounts: accept "
            "them as two deliveries, one for each bill."
        )
    found = next(iter(ahead), now)
    if not same_type(db, tenant_id, [found], now) and intake_accounts.billed(
        db, tenant_id, order_line
    ) < (before + quantity):
        raise ContractError(
            "Bills that came first booked part of these goods as a cost: accept "
            "what they billed as one delivery and the rest as another."
        )
    return found


def _piece_account(db: Session, tenant_id: UUID, ref: str) -> UUID | None:
    """The account the delivery of this asset piece was booked on."""
    _, _, rest = ref.partition("order_line:")
    order_line, _, number = rest.partition(":")
    if not number:
        return None
    for said, account in db.execute(
        select(GoodsReceiptLine.asset_pieces, GoodsReceiptLine.intake_account)
        .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
        .where(
            GoodsReceiptLine.tenant_id == tenant_id,
            GoodsReceiptLine.order_line == UUID(order_line),
            GoodsReceipt.status == "accepted",
        )
    ):
        if number in (said or "").split(","):
            return account
    return None


def _category_account(
    db: Session, tenant_id: UUID, category_id: UUID, expensed: bool = False
) -> UUID:
    """Where a bought asset is booked: the category's asset account, or its
    expense account where no value is kept (values off, or ``expensed``)."""
    category = db.get(AssetCategory, category_id)
    if category is None or category.tenant_id != tenant_id:
        raise ConflictError("The asset category was not found.")
    if expensed or not values_on(db, tenant_id):
        if category.expense_account_id is None:
            raise ConflictError("Set the accounts of the asset category first.")
        return category.expense_account_id
    if category.asset_account_id is None:
        raise ConflictError("Set the accounts of the asset category first.")
    return category.asset_account_id


def _asset_accounts(
    db: Session,
    tenant_id: UUID,
    category_id: UUID,
    currency: str,
    expensed: bool = False,
) -> tuple[UUID, UUID] | None:
    """In company money whatever the order is in: the receipt has the rate."""
    intake = intake_accounts.today(db, tenant_id)
    if intake is None:
        return None
    return _category_account(db, tenant_id, category_id, expensed), intake


def _line_account(
    db: Session, tenant_id: UUID, order_line: UUID | None, category_id: UUID | None
) -> str | None:
    if order_line is None:
        assert category_id is not None
        return str(_category_account(db, tenant_id, category_id))
    line = db.get(PurchaseOrderLine, order_line)
    if line is None or line.tenant_id != tenant_id:
        return None
    if line.asset_category_id is not None:
        order = db.get(PurchaseOrder, line.order_id)
        assert order is not None
        booked = _asset_accounts(
            db, tenant_id, line.asset_category_id, order.currency_code
        )
        if booked is not None:
            return str(
                intake_accounts.first_open(db, tenant_id, order_line) or booked[1]
            )
        return str(_category_account(db, tenant_id, line.asset_category_id))
    intake = intake_accounts.today(db, tenant_id) if stock_item(line) else None
    if intake is None:
        return None
    return str(intake_accounts.first_open(db, tenant_id, order_line) or intake)


PRICE_BOOKS = price_books(_ASSET_MAKER)


def install(stock: Any) -> None:
    """Connect the two; the start is refused while one side is missing."""
    bind_stock(stock)
    bind_shortage(_short if stock is not None else None)
    bind_level_short(_level_short if stock is not None else None)
    bind_asker(_asker if stock is not None else None)
    bind_bills(bills_holding)
    bind_line_account(_line_account)
    bind_price_books(PRICE_BOOKS)
    bind_billed_parts(billed_parts)
    bind_returned_worth(returned_worth, difference_account)
    bind_held_dearer(held_dearer)
    bind_return_rate(book_return_rate, unbook_return_rate)
    bind_piece_cost(piece_cost)
    bind_asset_accounts(_asset_accounts)
    bind_intake_account(_received_account)
    bind_goods(_goods if stock is not None else None)
    bind_project_lines(_project_lines)
    # imported above, so the check finds what they bind
    assert procurement_link.module and approvals_link.module
    procurement_bound()
    payables_bound()


__all__ = ["install", "module"]

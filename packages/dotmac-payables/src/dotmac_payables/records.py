"""Supplier bank details, advances and their use, said as definitions."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    choice,
    currency,
    day,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    moved_by_facts,
    must,
    named_by,
    none,
    quantity,
    reference,
    removed_only,
    reverse,
    secret,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import holds, says
from dotmac_kernel.record_numbers import numbered
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_party import models as _party  # noqa: F401  (declares "party")
from dotmac_tax import ListTaxRuleHistoryV1, list_tax_rule_history
from sqlalchemy import (
    CheckConstraint,
    ColumnDefault,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    event,
    func,
)
from sqlalchemy import select as sql_select
from sqlalchemy import text as sql
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_payables.bank_questions import (
    ADVANCE_LEFT,
    ADVANCE_WHICH,
    REFUND_ARRIVES,
    REFUND_LEFT,
    SHEET_LEFT,
    SHEET_WHICH,
)

SCHEMA = module_schema("payables")
_SHOWN = Use.LIST | Use.FORM | Use.FILE


def _supplier(uses: Use = _SHOWN | Use.FILTER) -> Any:
    return link_outside(
        "kernel",
        "party",
        "Supplier",
        prerequisite="party_person_catalog.v1",
        uses=uses,
    )


class SupplierTerms(Record):
    """What holds for one supplier: when a bill falls due and which accounts it
    goes to unless the bill says otherwise."""

    __tablename__ = "supplier_terms"
    __kind__ = kind(
        "supplier",
        "Supplier",
        read="payables.supplier.read",
        change="payables.supplier.change",
        lifecycle=none("kept while the party is a supplier"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="supplier",
        ends=kept("kept while the party is a supplier"),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "supplier", name="uq_supplier_terms_supplier"),
        {"schema": SCHEMA},
    )

    # asked on the new-supplier form as a question: one already known, or a
    # name (`new_supplier`)
    supplier: Mapped[UUID] = _supplier(
        Use.LIST | Use.PAGE | Use.CHANGE | Use.FILE | Use.FILTER
    )
    payment_days: Mapped[int] = whole("Days to pay", uses=_SHOWN)
    currency_code: Mapped[str | None] = currency("Usual currency", uses=_SHOWN)
    tax_code: Mapped[UUID | None] = reference(
        "Usual tax",
        why="tax codes are the tax module's; kept for the person entering",
        of="tax.tax_code",
        kept="tax_code_name",
        uses=_SHOWN,
    )
    tax_code_name: Mapped[str | None] = text("Tax name", 200, uses=Use.FILE)
    expense_account: Mapped[UUID | None] = reference(
        "Usual cost account",
        why="accounts are optional",
        of="accounting.account",
        kept="expense_account_name",
        uses=_SHOWN,
    )
    expense_account_name: Mapped[str | None] = text("Cost name", 200, uses=Use.FILE)
    liability_account: Mapped[UUID | None] = reference(
        "Owed on account",
        why="accounts are optional",
        of="accounting.account",
        kept="liability_account_name",
        uses=_SHOWN,
    )
    liability_account_name: Mapped[str | None] = text("Owed name", 200, uses=Use.FILE)
    tax_account: Mapped[UUID | None] = reference(
        "Tax account",
        why="accounts are optional",
        of="accounting.account",
        kept="tax_account_name",
        uses=_SHOWN,
    )
    tax_account_name: Mapped[str | None] = text("Tax account name", 200, uses=Use.FILE)
    #: Off: a number of this supplier is held in every year (D-1047).
    number_restarts_yearly: Mapped[bool] = flag(
        "Starts its numbers again each year", False, uses=_SHOWN
    )
    #: Only stricter than the company's setting: never opens what it shut.
    needs_invoice: Mapped[bool] = flag(
        "Their own invoice is needed before a visit sheet is booked",
        False,
        uses=_SHOWN,
    )


class OfferStanding(enum.StrEnum):
    WAITING = "waiting"
    ACCEPTED = "accepted"
    CHANGED = "changed"


class SupplierOffer(Record):
    """A supplier another application sent: nothing is made of it until a person
    says whether it is new or one already kept. No bank details ever come."""

    __tablename__ = "supplier_offers"
    __kind__ = kind(
        "supplier_offer",
        "Supplier from another system",
        read="payables.supplier_offer.read",
        change="payables.supplier_offer.change",
        lifecycle=moved_by_facts(
            "standing",
            "waiting, taken or changed: set by its actions and by what arrives",
            start=OfferStanding.WAITING,
            moves={
                OfferStanding.WAITING: (OfferStanding.ACCEPTED,),
                OfferStanding.ACCEPTED: (OfferStanding.CHANGED, OfferStanding.WAITING),
                OfferStanding.CHANGED: (OfferStanding.ACCEPTED, OfferStanding.WAITING),
            },
            movers={
                OfferStanding.ACCEPTED: (
                    "dotmac_payables.supplier_offers:_link",
                    "dotmac_payables.supplier_offers:noted",
                ),
                OfferStanding.CHANGED: ("dotmac_payables.supplier_feed:take",),
                OfferStanding.WAITING: ("dotmac_payables.supplier_offers:undo",),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("what another application sent is kept"),
        no_import="only the other application adds these",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "other_id",
            name="uq_supplier_offers_sender",
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    other_id: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = text("Name", 200, uses=Use.LIST | Use.SEARCH)
    email: Mapped[str | None] = text("E-mail", 320, uses=Use.LIST)
    phone: Mapped[str | None] = text("Phone", 80, uses=Use.LIST)
    standing: Mapped[OfferStanding] = choice(
        "Standing",
        OfferStanding,
        default=OfferStanding.WAITING,
        uses=Use.LIST | Use.FILTER,
    )
    supplier: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Supplier here",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST,
    )


class SupplierBankAccount(Record):
    """Where a supplier is paid. The number is sealed; seeing it and changing it
    are rights of their own, and a change is recorded."""

    __tablename__ = "supplier_bank_accounts"
    __kind__ = kind(
        "supplier_bank_account",
        "Supplier bank account",
        no_own_fields="where money is paid to",
        read="payables.supplier_bank_account.read",
        change="payables.supplier_bank_account.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="account_name",
        ends="active",
        unrecorded=("account_name", "bank_code"),
    )
    __table_args__ = (
        Index(
            "uq_supplier_bank_accounts_active",
            "tenant_id",
            "supplier",
            unique=True,
            postgresql_where=sql("active"),
            sqlite_where=sql("active"),
        ),
        {"schema": SCHEMA},
    )

    supplier: Mapped[UUID] = _supplier()
    account_name: Mapped[str] = text("Account name", 160, uses=_SHOWN | Use.SEARCH)
    bank_code: Mapped[str] = text("Bank code", 20, uses=_SHOWN)
    number_secret_sealed: Mapped[str | None] = secret(
        "Account number",
        changed="number_changed_at",
        show="payables.supplier_bank_account.show",
    )
    number_changed_at: Mapped[datetime | None] = moment("Number changed", uses=Use.LIST)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)


def _paid_steps(
    prefix: str,
    verb: str,
    label: str,
    done: str,
    *,
    pay_asks: Mapping[str, Any] | None = None,
    reverse_asks: Mapping[str, Any] | None = None,
) -> Any:
    return steps(
        "status",
        start="draft",
        running=("draft",),
        actions=(
            action(
                verb,
                label,
                right=f"{prefix}.{verb}",
                from_states=("draft",),
                to=done,
                ask=pay_asks,
                optional=tuple(pay_asks or ()),
                undone_by="reverse",
            ),
            lets_go(
                action(
                    "cancel",
                    "Cancel",
                    right=f"{prefix}.cancel",
                    from_states=("draft",),
                    to="cancelled",
                    undone_by="can't be undone: nothing was booked; make a new one",
                )
            ),
            reverse(
                right=f"{prefix}.reverse",
                from_states=(done,),
                to="reversed",
                ask=reverse_asks,
                optional=tuple(reverse_asks or ()),
            ),
        ),
    )


def _bill_steps() -> Any:
    right = "payables.supplier_bill"
    return steps(
        "status",
        start="draft",
        running=("draft", "waiting"),
        actions=(
            action(
                "book",
                "Book",
                right=f"{right}.book",
                from_states=("draft",),
                to="booked",
                undone_by="reverse",
            ),
            action(
                "ask",
                "Ask for approval",
                right=f"{right}.book",
                from_states=("draft",),
                to="waiting",
                undone_by="send_back",
            ),
            action(
                "approve",
                "Approve and book",
                right=f"{right}.approve_excess",
                from_states=("waiting",),
                to="booked",
                decides=True,
                undone_by="reverse",
            ),
            lets_go(
                action(
                    "send_back",
                    "Send back",
                    right=f"{right}.approve_excess",
                    from_states=("waiting",),
                    to="draft",
                    decides=True,
                    undone_by="ask",
                )
            ),
            lets_go(
                action(
                    "cancel",
                    "Cancel",
                    right=f"{right}.cancel",
                    from_states=("draft", "waiting"),
                    to="cancelled",
                    undone_by="can't be undone: nothing was booked; make a new one",
                )
            ),
            reverse(right=f"{right}.reverse", from_states=("booked",), to="reversed"),
        ),
    )


class AdvanceStatus(enum.StrEnum):
    DRAFT = "draft"
    PAID = "paid"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class UseStatus(enum.StrEnum):
    DRAFT = "draft"
    APPLIED = "applied"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class SupplierAdvance(Record):
    """Money paid to a supplier before a bill."""

    __tablename__ = "supplier_advances"
    __kind__ = kind(
        "supplier_advance",
        "Advance to a supplier",
        read="payables.supplier_advance.read",
        change="payables.supplier_advance.change",
        lifecycle=_paid_steps(
            "payables.supplier_advance",
            "pay",
            "Pay",
            "paid",
            pay_asks=ADVANCE_WHICH,
            reverse_asks=ADVANCE_LEFT,
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        plural="Advances to suppliers",
        ends=kept("An advance is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_supplier_advances_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_advance", prefix="ADV", length=40
    )
    supplier: Mapped[UUID] = _supplier()
    paid_on: Mapped[date] = day("Date", uses=_SHOWN | Use.FILTER)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    paid: Mapped[Decimal] = amount("Amount", currency="currency_code", uses=_SHOWN)
    used: Mapped[Decimal | None] = amount(
        "Used", currency="currency_code", uses=Use.LIST
    )
    refunded: Mapped[Decimal | None] = amount(
        "Paid back", currency="currency_code", uses=Use.LIST
    )
    purchase_order: Mapped[UUID | None] = reference(
        "Purchase order",
        why="buying is optional: the order paid ahead for",
        of="procurement.purchase_order",
        uses=Use.CREATE | Use.CHANGE | Use.PAGE,
    )
    paid_from_account: Mapped[str] = text("Paid from account", 36, uses=Use.FORM)
    advance_account: Mapped[str] = text("Advance account", 36, uses=Use.FORM)
    reference: Mapped[str | None] = text("Bank reference", 120, uses=_SHOWN)
    before_tax: Mapped[Decimal | None] = amount(
        "Part without VAT (where there is no order)",
        currency="currency_code",
        uses=_SHOWN,
    )
    #: Set when it is paid: what was kept back, and the account it is owed on.
    withheld: Mapped[Decimal | None] = amount(
        "Tax kept back", currency="currency_code", uses=Use.LIST
    )
    withheld_account: Mapped[str | None] = text("Owed on", 36, uses=Use.FILE)
    #: Of that, what the refunds that stand have given back.
    refunded_tax: Mapped[Decimal | None] = amount(
        "Tax paid back", currency="currency_code", uses=Use.FILE
    )
    status: Mapped[AdvanceStatus] = choice(
        "Status", AdvanceStatus, default=AdvanceStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


def advance_left(advance: Any) -> Decimal:
    """What is neither taken off a bill nor paid back."""
    used, back = advance.used or Decimal(0), advance.refunded or Decimal(0)
    return advance.paid - used - back


class SupplierAdvanceUse(Record):
    """An advance taken off what is owed on a bill."""

    __tablename__ = "supplier_advance_uses"
    __kind__ = kind(
        "supplier_advance_use",
        "Advance settlement",
        read="payables.supplier_advance_use.read",
        change="payables.supplier_advance_use.change",
        lifecycle=_paid_steps(
            "payables.supplier_advance_use",
            "apply",
            "Take off",
            "applied",
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="obligation",
        ends=kept("A use is cancelled or reversed; it stays."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    advance: Mapped[UUID] = link(
        "supplier_advance", "Advance", uses=_SHOWN | Use.FILTER
    )
    obligation: Mapped[str] = text("Amount due on a bill", 36, uses=_SHOWN)
    used_on: Mapped[date] = day("Date", uses=_SHOWN)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    taken: Mapped[Decimal] = amount("Amount", currency="currency_code", uses=_SHOWN)
    status: Mapped[UseStatus] = choice(
        "Status", UseStatus, default=UseStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class RefundStatus(enum.StrEnum):
    DRAFT = "draft"
    RECORDED = "recorded"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


def _refund_steps() -> Any:
    pay = "payables.supplier_payment.pay"
    return steps(
        "status",
        start="draft",
        running=("draft",),
        actions=(
            action(
                "record",
                "Record",
                right=pay,
                from_states=("draft",),
                to="recorded",
                ask=REFUND_ARRIVES,
                optional=("reaches_bank",),
                undone_by="reverse",
            ),
            lets_go(
                action(
                    "cancel",
                    "Cancel",
                    right=pay,
                    from_states=("draft",),
                    to="cancelled",
                    undone_by="can't be undone: nothing was booked; make a new one",
                )
            ),
            reverse(
                right="payables.supplier_refund.reverse",
                from_states=("recorded",),
                to="reversed",
                ask=REFUND_LEFT,
                optional=("money_left",),
            ),
        ),
    )


class SupplierRefund(Record):
    """Money a supplier pays back: of a credit's unused amount, or of an
    advance. Exactly one of the two."""

    __tablename__ = "supplier_refunds"
    __kind__ = kind(
        "supplier_refund",
        "Refund from a supplier",
        read="payables.supplier_refund.read",
        change="payables.supplier_payment.pay",
        lifecycle=_refund_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        plural="Refunds from suppliers",
        must=(must("credit", "advance", at="record", checked_in_code=True),),
        ends=kept("A refund is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_supplier_refunds_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_refund", prefix="SREF", length=40
    )
    supplier: Mapped[UUID] = _supplier()
    credit: Mapped[UUID | None] = link(
        "supplier_credit",
        "Of credit",
        uses=_SHOWN | Use.FILTER,
        only={"status": "booked"},
    )
    advance: Mapped[UUID | None] = link(
        "supplier_advance",
        "Of advance",
        uses=_SHOWN | Use.FILTER,
        only={"status": "paid"},
    )
    refunded_on: Mapped[date] = day("Date", uses=_SHOWN | Use.FILTER)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    refunded: Mapped[Decimal] = amount(
        "Amount (of an advance: tax included)",
        currency="currency_code",
        uses=_SHOWN,
    )
    received_into: Mapped[UUID | None] = reference(
        "Received into",
        why="the company's bank accounts are banking's",
        of="banking.bank_account",
        kept="received_into_name",
        only={"status": "active"},
        uses=_SHOWN,
    )
    received_into_name: Mapped[str | None] = text(
        "Bank account name", 200, uses=Use.FILE
    )
    #: The books' account of that bank account, kept when it is recorded.
    received_account: Mapped[str | None] = text("Booked to", 240, uses=Use.FILE)
    rate: Mapped[Decimal | None] = quantity("Exchange rate", uses=Use.FORM)
    rate_reason: Mapped[str | None] = text(
        "Why another rate than the day's", 240, uses=Use.FORM
    )
    reference: Mapped[str | None] = text("Bank reference", 120, uses=_SHOWN)
    #: Of the amount, the part that was tax kept back and never sent.
    withheld: Mapped[Decimal | None] = amount(
        "Of which tax", currency="currency_code", uses=Use.LIST
    )
    status: Mapped[RefundStatus] = choice(
        "Status", RefundStatus, default=RefundStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class BillStatus(enum.StrEnum):
    DRAFT = "draft"
    WAITING = "waiting"
    BOOKED = "booked"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class SupplierBill(Record):
    """A supplier's bill as it is typed in. Book makes the invoice, meets it
    with the order and receipt, and books it, all in one save."""

    __tablename__ = "supplier_bills"
    __kind__ = kind(
        "supplier_bill",
        "Supplier bill",
        from_file="A draft: people ask, approve and book it.",
        same_record=("supplier", "supplier_number#"),
        read="payables.supplier_bill.read",
        change="payables.supplier_bill.change",
        lifecycle=_bill_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=("draft", "waiting", "booked", "reversed"),
        title="number",
        # a vendor's person who may bill reads their own, and whether paid
        shown=(
            shown_to(
                INSTALLER,
                fields=(
                    "number",
                    "supplier_number",
                    "billed_on",
                    "due_on",
                    "currency_code",
                    "status",
                    "amount",
                    "paid",
                ),
                through=named_by(
                    "procurement.vendor_person",
                    account="person_id",
                    record="supplier_id",
                    column="supplier",
                    while_={
                        "status": ("active",),
                        "portal": (True,),
                        "may_bill": (True,),
                    },
                    signed_in=True,
                ),
                only={
                    "status": ("waiting", "booked", "reversed"),
                    "visit_sheet": (False,),
                },
                named="My bills",
            ),
        ),
        must=(
            must(
                "lines:supplier_bill_line",
                at=("book", "ask", "approve"),
                checked_in_code=True,
            ),
        ),
        ends=kept("A bill is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_supplier_bills_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_bill", prefix="BILL", length=40
    )
    supplier: Mapped[UUID] = _supplier()
    supplier_number: Mapped[str] = text(
        "Supplier's number", 120, uses=_SHOWN | Use.SEARCH
    )
    billed_on: Mapped[date] = day("Bill date", uses=_SHOWN | Use.FILTER)
    received_on: Mapped[date] = day("Received on", uses=_SHOWN)
    due_on: Mapped[date] = day("Due on", uses=_SHOWN | Use.FILTER)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    rate: Mapped[Decimal | None] = quantity("Exchange rate", uses=Use.FORM)
    rate_reason: Mapped[str | None] = text(
        "Why another rate than the day's", 240, uses=Use.FORM
    )
    liability_account: Mapped[str] = text(
        "Owed on account", 36, uses=Use.FORM, kept_filled=True
    )
    explanation: Mapped[str | None] = text("Explanation", 500, uses=Use.FORM)
    #: Named, the bill opens with what of it is still unbilled.
    purchase_order_id: Mapped[UUID | None] = reference(
        "Purchase order",
        why="buying is optional: what this bill was made from",
        of="procurement.purchase_order",
        uses=Use.CREATE | Use.PAGE | Use.FILTER,
    )
    goods_receipt_id: Mapped[UUID | None] = reference(
        "Goods receipt",
        why="buying is optional: what this bill was made from",
        of="procurement.goods_receipt",
        uses=Use.CREATE | Use.PAGE | Use.FILTER,
    )
    approval_run: Mapped[str | None] = text("Approval", 36, uses=Use.LIST)
    #: The order's prices the bill was handed in against.
    order_prices: Mapped[str | None] = text("Order prices", uses=Use.FILE)
    #: Our own sheet of a contractor's approved visits, until their invoice
    #: takes its place. Written only by those commands.
    visit_sheet: Mapped[bool] = flag("Our own visit sheet", False, uses=Use.LIST)
    #: The number of our sheet, kept when theirs replaces it.
    sheet_number: Mapped[str | None] = text("Our sheet number", 60, uses=Use.LIST)
    #: Set when the bill could not correct what its goods cost as assets.
    asset_note: Mapped[str | None] = text("Note", 200, uses=Use.LIST)
    status: Mapped[BillStatus] = choice(
        "Status", BillStatus, default=BillStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class SupplierBillLine(Record):
    __tablename__ = "supplier_bill_lines"
    __kind__ = kind(
        "supplier_bill_line",
        "Supplier bill line",
        read="payables.supplier_bill_line.read",
        change="payables.supplier_bill_line.change",
        lifecycle=none("moves with its bill"),
        sees=THROUGH_PARENT,
        parent="bill",
        numbered=True,
        title="line",
        ends=removed_only("when its bill is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    bill: Mapped[UUID] = link("supplier_bill", "Supplier bill", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    description: Mapped[str] = text("Description", 500, uses=_SHOWN)
    billed: Mapped[Decimal] = quantity("Quantity", uses=_SHOWN)
    currency_code: Mapped[str | None] = currency("Currency", uses=Use.LIST)
    unit_price: Mapped[Decimal] = amount(
        "Unit price", currency="currency_code", uses=_SHOWN
    )
    tax: Mapped[Decimal | None] = amount("Tax", currency="currency_code", uses=_SHOWN)
    expense_account: Mapped[str] = text("Account", 36, uses=Use.FORM, kept_filled=True)
    tax_account: Mapped[str | None] = text("Tax account", 36, uses=Use.FORM)
    tax_code: Mapped[UUID | None] = reference(
        "Tax code",
        why="tax codes are the tax module's; the register is told by it",
        of="tax.tax_code",
        kept="tax_code_name",
        uses=_SHOWN,
    )
    tax_code_name: Mapped[str | None] = text("Tax name", 200, uses=Use.FILE)
    tax_not_deductible: Mapped[bool] = flag("Tax not deductible", False, uses=_SHOWN)
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional; the line is its cost",
        of="projects.project",
        kept="project_name",
        uses=_SHOWN,
    )
    project_name: Mapped[str | None] = text("Project name", 200, uses=Use.FILE)
    vehicle_id: Mapped[UUID | None] = reference(
        "Vehicle",
        why="assets are optional; the line is its cost",
        of="assets.vehicle",
        kept="vehicle_name",
        uses=_SHOWN,
    )
    vehicle_name: Mapped[str | None] = text("Vehicle name", 200, uses=Use.FILE)
    order_line: Mapped[UUID | None] = reference(
        "Order line",
        why="buying is optional: the ordered line this pays",
        of="procurement.purchase_order_line",
        uses=_SHOWN,
    )
    receipt: Mapped[UUID | None] = reference(
        "Goods receipt",
        why="buying is optional: the delivery this pays",
        of="procurement.goods_receipt",
        uses=_SHOWN,
    )
    #: Only without an order; with one, the order line says it.
    asset_category_id: Mapped[UUID | None] = reference(
        "Becomes an asset in",
        why="assets are optional: the category's name is kept beside it",
        of="assets.asset_category",
        kept="asset_category_name",
        uses=_SHOWN,
    )
    asset_category_name: Mapped[str | None] = text("Asset category", 200, uses=Use.FILE)
    #: Which pieces of its order line this bill pays for, set when booked.
    asset_pieces: Mapped[str | None] = text("Pieces", 4000, uses=Use.PAGE)


class SheetStatus(enum.StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    PAID = "paid"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


def _sheet_steps() -> Any:
    right = "payables.supplier_payment"
    return steps(
        "status",
        start="draft",
        running=("draft", "approved"),
        actions=(
            action(
                "approve",
                "Approve",
                right=f"{right}.approve",
                from_states=("draft",),
                to="approved",
                decides=True,
                undone_by="cancel",
            ),
            action(
                "pay",
                "Paid by hand",
                right=f"{right}.pay",
                from_states=("approved",),
                to="paid",
                ask=SHEET_WHICH,
                optional=("bank_account",),
                undone_by="reverse",
            ),
            lets_go(
                action(
                    "cancel",
                    "Cancel",
                    right=f"{right}.cancel",
                    from_states=("draft", "approved"),
                    to="cancelled",
                    undone_by="can't be undone: nothing was booked; make a new one",
                )
            ),
            reverse(
                right=f"{right}.reverse",
                from_states=("paid",),
                to="reversed",
                ask=SHEET_LEFT,
                optional=("money_left",),
            ),
        ),
    )


class SupplierPaymentSheet(Record):
    """A payment as it is prepared on a page. Approve makes the payment, with
    the tax withheld; it is paid in a bank file or by hand, once."""

    __tablename__ = "supplier_payment_sheets"
    __kind__ = kind(
        "supplier_payment",
        "Supplier payment",
        read="payables.supplier_payment.read",
        change="payables.supplier_payment.change",
        lifecycle=_sheet_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        must=(must("lines:supplier_payment_line", at="approve", checked_in_code=True),),
        ends=kept("A payment is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "number", name="uq_supplier_payment_sheets_number"
        ),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_payment", prefix="SPAY", length=40
    )
    supplier: Mapped[UUID] = _supplier()
    value_date: Mapped[date] = day("Date", uses=_SHOWN | Use.FILTER)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    paid_from_account: Mapped[str] = text("Paid from account", 36, uses=Use.FORM)
    paid_from: Mapped[str] = text("Paid from (bank or till)", 120, uses=_SHOWN)
    reference: Mapped[str | None] = text("Bank reference", 120, uses=_SHOWN)
    payment: Mapped[str | None] = text("Payment", 36, uses=Use.LIST)
    paid_by: Mapped[str | None] = text("Paid by", 8, uses=Use.LIST)
    status: Mapped[SheetStatus] = choice(
        "Status", SheetStatus, default=SheetStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class SupplierPaymentSheetLine(Record):
    __tablename__ = "supplier_payment_sheet_lines"
    __kind__ = kind(
        "supplier_payment_line",
        "Payment line",
        read="payables.supplier_payment_line.read",
        change="payables.supplier_payment_line.change",
        lifecycle=none("moves with its payment"),
        sees=THROUGH_PARENT,
        parent="sheet",
        numbered=True,
        title="line",
        ends=removed_only("when its payment sheet is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    sheet: Mapped[UUID] = link("supplier_payment", "Payment", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    bill: Mapped[UUID] = link("supplier_bill", "Bill", uses=_SHOWN)
    currency_code: Mapped[str | None] = currency("Currency", uses=Use.LIST)
    pay: Mapped[Decimal] = amount("Amount", currency="currency_code", uses=_SHOWN)


class CreditStatus(enum.StrEnum):
    DRAFT = "draft"
    BOOKED = "booked"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


def _credit_steps() -> Any:
    right = "payables.supplier_credit"
    return steps(
        "status",
        start="draft",
        running=("draft",),
        actions=(
            action(
                "book",
                "Book",
                right=f"{right}.book",
                from_states=("draft",),
                to="booked",
                undone_by="reverse",
            ),
            lets_go(
                action(
                    "cancel",
                    "Cancel",
                    right=f"{right}.cancel",
                    from_states=("draft",),
                    to="cancelled",
                    undone_by="can't be undone: nothing was booked; make a new one",
                )
            ),
            reverse(right=f"{right}.reverse", from_states=("booked",), to="reversed"),
        ),
    )


class SupplierCredit(Record):
    """A supplier's credit note typed in by hand. Booking it lowers what is
    owed: on the named bill first, the rest stays as unused credit."""

    __tablename__ = "supplier_credits"
    __kind__ = kind(
        "supplier_credit",
        "Credit from a supplier",
        read="payables.supplier_credit.read",
        change="payables.supplier_credit.change",
        lifecycle=_credit_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        plural="Credits from suppliers",
        must=(must("lines:supplier_credit_line", at="book", checked_in_code=True),),
        ends=kept("A credit note is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_supplier_credits_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_credit", prefix="SCN", length=40
    )
    supplier: Mapped[UUID] = _supplier()
    supplier_number: Mapped[str] = text(
        "Supplier's number", 120, uses=_SHOWN | Use.SEARCH
    )
    credited_on: Mapped[date] = day("Date", uses=_SHOWN | Use.FILTER)
    bill: Mapped[UUID | None] = link(
        "supplier_bill", "Against bill", uses=_SHOWN | Use.FILTER
    )
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    rate: Mapped[Decimal | None] = quantity("Exchange rate", uses=Use.FORM)
    rate_reason: Mapped[str | None] = text(
        "Why another rate than the day's", 240, uses=Use.FORM
    )
    liability_account: Mapped[str] = text(
        "Owed on account", 36, uses=Use.FORM, kept_filled=True
    )
    explanation: Mapped[str] = text("Explanation", 500, uses=Use.FORM)
    #: The return to the supplier that drafted it.
    return_number: Mapped[str | None] = text("Return", 60, uses=Use.LIST | Use.FILE)
    status: Mapped[CreditStatus] = choice(
        "Status", CreditStatus, default=CreditStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class SupplierCreditLine(Record):
    __tablename__ = "supplier_credit_lines"
    __kind__ = kind(
        "supplier_credit_line",
        "Supplier credit line",
        read="payables.supplier_credit_line.read",
        change="payables.supplier_credit_line.change",
        lifecycle=none("moves with its credit"),
        sees=THROUGH_PARENT,
        parent="credit",
        numbered=True,
        title="line",
        ends=removed_only("when its credit note is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    credit: Mapped[UUID] = link("supplier_credit", "Credit", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    #: A price credit of goods or assets names the line it lowers.
    bill_line: Mapped[UUID | None] = link(
        "supplier_bill_line", "Bill line lowered", uses=_SHOWN
    )
    description: Mapped[str] = text("Description", 500, uses=_SHOWN)
    credited: Mapped[Decimal] = quantity("Quantity", uses=_SHOWN)
    currency_code: Mapped[str | None] = currency("Currency", uses=Use.LIST)
    unit_price: Mapped[Decimal] = amount(
        "Unit price", currency="currency_code", uses=_SHOWN
    )
    tax: Mapped[Decimal | None] = amount("Tax", currency="currency_code", uses=_SHOWN)
    expense_account: Mapped[str] = text("Account", 36, uses=Use.FORM, kept_filled=True)
    tax_account: Mapped[str | None] = text("Tax account", 36, uses=Use.FORM)
    #: Where a price credit's asset pieces went, to undo them the same way.
    asset_ways: Mapped[str | None] = text("Assets", 4000, uses=Use.FILE)
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional; the credit lowers its cost",
        of="projects.project",
        kept="project_name",
        uses=_SHOWN,
    )
    project_name: Mapped[str | None] = text("Project name", 200, uses=Use.FILE)
    vehicle_id: Mapped[UUID | None] = reference(
        "Vehicle",
        why="assets are optional; the credit lowers its cost",
        of="assets.vehicle",
        kept="vehicle_name",
        uses=_SHOWN,
    )
    vehicle_name: Mapped[str | None] = text("Vehicle name", 200, uses=Use.FILE)


class SupplierCreditUse(Record):
    """A booked credit set against another bill, later than its booking."""

    __tablename__ = "supplier_credit_uses"
    __kind__ = kind(
        "supplier_credit_use",
        "Credit set against a bill",
        read="payables.supplier_credit_use.read",
        change="payables.supplier_credit_use.change",
        lifecycle=_paid_steps(
            "payables.supplier_credit_use",
            "apply",
            "Apply",
            "applied",
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="credit",
        plural="Credits set against bills",
        ends=kept("A use is cancelled or reversed; it stays."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    credit: Mapped[UUID] = link("supplier_credit", "Credit", uses=_SHOWN | Use.FILTER)
    bill: Mapped[UUID] = link("supplier_bill", "Bill", uses=_SHOWN | Use.FILTER)
    used_on: Mapped[date] = day("Date", uses=_SHOWN)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    taken: Mapped[Decimal] = amount("Amount", currency="currency_code", uses=_SHOWN)
    status: Mapped[UseStatus] = choice(
        "Status", UseStatus, default=UseStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )
    #: The applications made, to take back exactly these.
    applications: Mapped[str | None] = text("Applications", uses=Use.FILE)


# So a page offers the form: the number is given by the server.
SupplierAdvance.__table__.c.number.default = ColumnDefault("")
# Left empty on a form, these are filled from the supplier before the save.
SupplierBill.__table__.c.due_on.default = ColumnDefault(None)
SupplierBill.__table__.c.liability_account.default = ColumnDefault("")
SupplierBillLine.__table__.c.expense_account.default = ColumnDefault("")
SupplierBill.__table__.c.number.default = ColumnDefault("")
SupplierPaymentSheet.__table__.c.number.default = ColumnDefault("")
SupplierCredit.__table__.c.number.default = ColumnDefault("")
SupplierCredit.__table__.c.liability_account.default = ColumnDefault("")
SupplierCreditLine.__table__.c.expense_account.default = ColumnDefault("")


def _terms(session: Session, tenant_id: UUID, supplier: UUID) -> Any:
    return session.scalar(
        sql_select(SupplierTerms).where(
            SupplierTerms.tenant_id == tenant_id, SupplierTerms.supplier == supplier
        )
    )


def _propose_tax(session: Session, line: Any, bill: Any, terms: Any) -> None:
    """The supplier's usual tax as a first figure on a new line that says none.
    Only when exactly one published rate of it is a plain share of the price on
    the bill's day; anything else is left for a person."""
    if terms.tax_code is None or terms.tax_account is None:
        return
    if line.billed is None or line.unit_price is None:
        return
    rate = _usual_rate(session, bill.tenant_id, terms.tax_code, bill.billed_on)
    if rate is None:
        return
    line.tax = (line.billed * line.unit_price * rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    line.tax_account = str(terms.tax_account)


def _usual_code(session: Session, line: Any, bill: Any, terms: Any) -> None:
    """The supplier's usual tax as the first tax code of a taxed line."""
    if not line.tax or line.tax_code is not None or line.tax_not_deductible:
        return
    if terms is None:
        terms = bill and _terms(session, bill.tenant_id, bill.supplier)
    if terms is not None and terms.tax_code is not None:
        line.tax_code = terms.tax_code
        line.tax_code_name = terms.tax_code_name


def _usual_rate(
    session: Session, tenant_id: UUID, code_id: UUID, on: date
) -> Decimal | None:
    found: list[Decimal] = []
    cursor = None
    while True:
        page = list_tax_rule_history(
            session,
            tenant_id=tenant_id,
            request=ListTaxRuleHistoryV1(tax_code_id=code_id, cursor=cursor),
        )
        for entry in page.items:
            rule, over = entry.rule, entry.supersession
            if (
                rule.transaction_side == "input"
                and rule.calculation_method == "percentage"
                and not rule.inclusive
                and rule.rate is not None
                and rule.effective_from <= on
                and (rule.effective_to is None or on <= rule.effective_to)
                and (over is None or on < over.effective_from)
            ):
                found.append(rule.rate)
        cursor = page.next_cursor
        if cursor is None:
            return found[0] if len(found) == 1 else None


def _parent(session: Session, model: Any, record_id: UUID) -> Any:
    return session.get(model, record_id) or next(
        (x for x in session.new if isinstance(x, model) and x.id == record_id), None
    )


def _from_terms(session: Session) -> None:
    for row in list(session.new):
        if isinstance(row, SupplierBill):
            terms = None
            if row.due_on is None or not row.liability_account:
                terms = _terms(session, row.tenant_id, row.supplier)
            if row.due_on is None:
                # without terms a bill is due when it is made
                days = terms.payment_days if terms else 0
                row.due_on = row.billed_on + timedelta(days=days)
            if not row.liability_account:
                if terms is None or terms.liability_account is None:
                    raise ConflictError("Say which account this is owed on.")
                row.liability_account = str(terms.liability_account)
        elif isinstance(row, SupplierCredit) and not row.liability_account:
            terms = _terms(session, row.tenant_id, row.supplier)
            if terms is None or terms.liability_account is None:
                raise ConflictError("Say which account this is owed on.")
            row.liability_account = str(terms.liability_account)
        elif isinstance(row, SupplierCreditLine) and not row.expense_account:
            credit: Any = _parent(session, SupplierCredit, row.credit)
            terms = credit and _terms(session, credit.tenant_id, credit.supplier)
            if terms is None or terms.expense_account is None:
                raise ConflictError("Say which account the line is booked to.")
            row.expense_account = str(terms.expense_account)
        elif isinstance(row, SupplierBillLine) and (
            not row.expense_account
            or (row.tax is None and not row.tax_account)
            or (row.tax and row.tax_code is None)
        ):
            bill: Any = session.get(SupplierBill, row.bill) or next(
                (
                    x
                    for x in session.new
                    if isinstance(x, SupplierBill) and x.id == row.bill
                ),
                None,
            )
            terms = bill and _terms(session, bill.tenant_id, bill.supplier)
            if not row.expense_account:
                if terms is None or terms.expense_account is None:
                    raise ConflictError("Say which account the line is booked to.")
                row.expense_account = str(terms.expense_account)
            if row.tax is None and not row.tax_account and terms is not None:
                _propose_tax(session, row, bill, terms)
            _usual_code(session, row, bill, terms)


def _server_accounts(session: Session) -> None:
    """Goods and assets are booked where the server says, whatever was typed:
    otherwise the cost is expensed and written off again."""
    from dotmac_payables import match

    for row in (*session.new, *session.dirty):
        if not isinstance(row, SupplierBillLine):
            continue
        bill: Any = _parent(session, SupplierBill, row.bill)
        # a booked bill is what was booked, whatever is saved on its lines later
        if bill is None or bill.status in (
            BillStatus.BOOKED,
            BillStatus.CANCELLED,
            BillStatus.REVERSED,
        ):
            continue
        account = match.line_account(
            session, bill.tenant_id, row.order_line, row.asset_category_id
        )
        if account and row.expense_account != account:
            row.expense_account = account


def _from_source(session: Session) -> None:
    """A bill that names a receipt or an order takes what is not yet billed."""
    # the matching imports these records
    from dotmac_payables import match

    for bill in list(session.new):
        if not isinstance(bill, SupplierBill):
            continue
        if not (bill.purchase_order_id or bill.goods_receipt_id):
            continue
        bill.id = bill.id or uuid4()
        if any(
            isinstance(x, SupplierBillLine) and x.bill == bill.id for x in session.new
        ):
            continue
        found = match.billable(
            session,
            bill.tenant_id,
            order_id=bill.purchase_order_id,
            receipt_id=bill.goods_receipt_id,
        )
        number = 0
        for line in found:
            left = line.quantity - _drafted(session, bill, line)
            if left <= 0:
                continue
            number += 1
            session.add(
                SupplierBillLine(
                    tenant_id=bill.tenant_id,
                    bill=bill.id,
                    line=number,
                    description=line.description[:500],
                    billed=left,
                    unit_price=line.unit_price,
                    expense_account="",
                    order_line=line.order_line_id,
                    receipt=line.receipt_id,
                )
            )
        if not number:
            raise ConflictError("Nothing of it is left to bill.")


def _drafted(session: Session, bill: Any, line: Any) -> Decimal:
    """What bills not yet booked already hold of this order line or delivery."""
    where = [
        SupplierBillLine.tenant_id == bill.tenant_id,
        SupplierBillLine.order_line == line.order_line_id,
        SupplierBill.status.in_(("draft", "waiting")),
        SupplierBill.id != bill.id,
    ]
    if line.receipt_id is not None:
        where.append(SupplierBillLine.receipt == line.receipt_id)
    found = session.scalar(
        sql_select(func.sum(SupplierBillLine.billed))
        .join(SupplierBill, SupplierBill.id == SupplierBillLine.bill)
        .where(*where)
    )
    return Decimal(found or 0)


@event.listens_for(Session, "before_flush")
def _bill_lines(session: Session, flush_context: object, instances: object) -> None:
    """Lines of a bill or payment are in its currency, on every road; a new bill
    takes what it leaves empty from its supplier's terms."""
    with session.no_autoflush:
        _from_source(session)
        _server_accounts(session)
        _from_terms(session)
        for row in (*session.new, *session.dirty, *session.deleted):
            if isinstance(row, SupplierBillLine):
                header, parent = SupplierBill, row.bill
            elif isinstance(row, SupplierPaymentSheetLine):
                header, parent = SupplierPaymentSheet, row.sheet
            elif isinstance(row, SupplierCreditLine):
                header, parent = SupplierCredit, row.credit
            else:
                continue
            if row in session.dirty and not session.is_modified(row):
                continue
            bill: Any = session.get(header, parent) or next(
                (x for x in session.new if isinstance(x, header) and x.id == parent),
                None,
            )
            if bill is None:
                raise ConflictError("The record of this line was not found.")
            if row not in session.deleted:
                row.currency_code = bill.currency_code


class VisitStanding(enum.StrEnum):
    #: Approved, not billed.
    WAITING = "waiting"
    #: Approved, not billed, and nobody could say which company is paid.
    NO_PAYEE = "no_payee"
    #: Its bill was cancelled or reversed: a person decides.
    SET_ASIDE = "set_aside"
    DRAFTED = "drafted"
    BILLED = "billed"
    #: Our own employee: never billed.
    SALARY = "salary"
    #: The approval was taken back, or the visit sent back.
    NOT_APPROVED = "not_approved"


#: Billed by nobody yet, and a person may put them on a bill.
FREE_STANDINGS = ("waiting", "no_payee", "set_aside")


class SupplierVisit(Record):
    """One approved visit, once: the register of work billed. The database
    holds one row for a visit and the row names at most one bill, so a visit is
    on one live line at most."""

    __tablename__ = "supplier_visits"
    __kind__ = kind(
        "supplier_visit",
        "Visit to bill",
        plural="Visits to bill",
        read="payables.supplier_visit.read",
        change="payables.supplier_visit.change",
        lifecycle=moved_by_facts(
            "standing",
            "follows its bill",
            start=VisitStanding.WAITING,
            moves={
                VisitStanding.WAITING: (
                    VisitStanding.NO_PAYEE,
                    VisitStanding.DRAFTED,
                    VisitStanding.BILLED,
                    VisitStanding.SALARY,
                    VisitStanding.NOT_APPROVED,
                ),
                VisitStanding.NO_PAYEE: (
                    VisitStanding.WAITING,
                    VisitStanding.SALARY,
                    VisitStanding.NOT_APPROVED,
                ),
                VisitStanding.SET_ASIDE: (
                    VisitStanding.DRAFTED,
                    VisitStanding.BILLED,
                    VisitStanding.SALARY,
                    VisitStanding.NOT_APPROVED,
                ),
                VisitStanding.DRAFTED: (
                    VisitStanding.BILLED,
                    VisitStanding.SET_ASIDE,
                    VisitStanding.NOT_APPROVED,
                ),
                VisitStanding.BILLED: (VisitStanding.SET_ASIDE,),
                VisitStanding.SALARY: (
                    VisitStanding.WAITING,
                    VisitStanding.NO_PAYEE,
                    VisitStanding.NOT_APPROVED,
                ),
                VisitStanding.NOT_APPROVED: (
                    VisitStanding.WAITING,
                    VisitStanding.NO_PAYEE,
                    VisitStanding.SALARY,
                ),
            },
            movers={
                VisitStanding.WAITING: (
                    "dotmac_payables.visits:_bring_up",
                    "dotmac_payables.visit_actions:who_is_paid",
                ),
                VisitStanding.NO_PAYEE: ("dotmac_payables.visits:_bring_up",),
                VisitStanding.SALARY: ("dotmac_payables.visits:_bring_up",),
                VisitStanding.NOT_APPROVED: (
                    "dotmac_payables.visits:_bring_up",
                    "dotmac_payables.visits:BilledRoad.release",
                ),
                VisitStanding.SET_ASIDE: ("dotmac_payables.visits:free",),
                VisitStanding.DRAFTED: (
                    "dotmac_payables.visits:_follow_the_bill",
                    "dotmac_payables.visits:draft",
                    "dotmac_payables.visit_actions:on_invoice",
                ),
                VisitStanding.BILLED: (
                    "dotmac_payables.visits:_follow_the_bill",
                    "dotmac_payables.visit_actions:this_booked_bill",
                ),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="visit_number",
        ends=kept("what was billed once is kept"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "visit_id", name="uq_supplier_visits_visit"),
        Index(
            "uq_supplier_visits_line",
            "tenant_id",
            "line_id",
            unique=True,
            postgresql_where=sql("line_id IS NOT NULL"),
            sqlite_where=sql("line_id IS NOT NULL"),
        ),
        Index("ix_supplier_visits_bill", "tenant_id", "bill_id"),
        CheckConstraint(
            "installer IS NOT NULL OR application IS NOT NULL",
            name="ck_supplier_visits_installer",
        ),
        {"schema": SCHEMA},
    )

    visit_id: Mapped[UUID] = mapped_column(Uuid())
    visit_number: Mapped[str] = text("Visit", 60, uses=Use.LIST | Use.SEARCH)
    standing: Mapped[VisitStanding] = choice(
        "Standing",
        VisitStanding,
        default=VisitStanding.WAITING,
        uses=Use.LIST | Use.FILTER,
    )
    supplier: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Supplier",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILTER,
    )
    installer: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Installer",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILTER,
    )
    #: The application a received visit's installer is in; empty: our own.
    application: Mapped[str | None] = text(
        "Installer in", 120, uses=Use.LIST | Use.FILTER
    )
    visit_day: Mapped[date] = day("Visit date", uses=Use.LIST | Use.FILTER)
    approved_at: Mapped[datetime] = moment("Amount approved", uses=Use.LIST | Use.SORT)
    #: When this approval became known here; empty: when it was given.
    known_at: Mapped[datetime | None] = moment("Approval known here", uses=Use.LIST)
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST)
    approved: Mapped[Decimal] = amount(
        "Amount before tax", currency="currency_code", uses=Use.LIST
    )
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional; the bill line is its cost",
        of="projects.project",
        uses=Use.LIST,
    )
    #: Billed only when a person ticks it: approved before visit billing was
    #: switched on, or once on a bill that no longer stands.
    by_hand: Mapped[bool] = flag("Only when ticked", False, uses=Use.LIST)
    bill_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The line of our own draft; empty on a typed invoice.
    line_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The line of the bill that carries this work, where it has no line of its
    #: own: said by whoever books, never reckoned from amounts.
    carried_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: The booked bill a person said had paid it: only that is taken back by
    #: "It was not this bill". Who, when and why hold the last word either way.
    said_bill: Mapped[UUID | None] = mapped_column(Uuid())
    said_by: Mapped[str | None] = mapped_column(String(64))
    said_at: Mapped[datetime | None] = moment("Bill said or taken back", uses=Use.LIST)
    said_why: Mapped[str | None] = text("Why", 250, uses=Use.LIST)


says(SupplierVisit.supplier, holds("supplier"))
# only here is the installer still needed: the company is found through them.
# Everything else is history under the old name (D-1306).
says(
    SupplierVisit.installer,
    holds("visit with no company said yet", "standing = 'no_payee'"),
)


class WorkState(enum.StrEnum):
    APPROVED = "approved"
    ASKED_BACK = "asked_back"
    ENDED = "ended"


class AfterRelease(enum.StrEnum):
    """What became of a press kept while finance had the visit."""

    BEING_FINISHED = "released_being_finished"
    NOT_FINISHED = "not_finished"


class ContractorWork(Record):
    """One thing a contractor is to be paid for by the finance application, as
    this application stands by it now. Written in the save that approves it;
    from then on it comes back only when finance releases it. Not a second
    register: it has no bill and no standing of its own."""

    __tablename__ = "contractor_work"
    __kind__ = kind(
        "contractor_work",
        "Contractor work in finance",
        plural="Contractors' work in finance",
        read="payables.contractor_work.read",
        change="payables.contractor_work.change",
        lifecycle=moved_by_facts(
            "state",
            "follows the approval and what finance answers",
            start=WorkState.APPROVED,
            moves={
                WorkState.APPROVED: (WorkState.ASKED_BACK, WorkState.ENDED),
                WorkState.ASKED_BACK: (WorkState.APPROVED, WorkState.ENDED),
                WorkState.ENDED: (WorkState.APPROVED,),
            },
            movers={
                WorkState.APPROVED: (
                    "dotmac_payables.contractor_work:stands_there",
                    "dotmac_payables.contractor_work:_write",
                    "dotmac_payables.contractor_work:leave",
                    "dotmac_payables.contractor_work:leave_there",
                ),
                WorkState.ASKED_BACK: ("dotmac_payables.contractor_work:ask_back",),
                WorkState.ENDED: (
                    "dotmac_payables.contractor_work:finance_gone",
                    "dotmac_payables.contractor_answers:_on_line",
                ),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("what was sent to another application is kept"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "visit_id", name="uq_contractor_work_visit"),
        {"schema": SCHEMA},
    )

    visit_id: Mapped[UUID] = mapped_column(Uuid())
    number: Mapped[str] = text("Visit", 60, uses=Use.LIST | Use.SEARCH)
    #: The application it was sent to; only that one reads it.
    application: Mapped[str] = text("Paid by", 120, uses=Use.LIST | Use.FILTER)
    supplier: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Contractor",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILTER,
    )
    #: The contractor's id in the published suppliers list.
    terms_id: Mapped[UUID] = mapped_column(Uuid())
    visit_day: Mapped[date] = day("Visit date", uses=Use.LIST | Use.FILTER)
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional",
        of="projects.project",
        uses=Use.LIST,
    )
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST)
    net: Mapped[Decimal] = amount(
        "Amount before tax", currency="currency_code", uses=Use.LIST
    )
    #: Which approval this is.
    approved_at: Mapped[datetime] = moment("Amount approved", uses=Use.LIST | Use.SORT)
    state: Mapped[WorkState] = choice(
        "Standing here",
        WorkState,
        default=WorkState.APPROVED,
        uses=Use.LIST | Use.FILTER,
    )
    #: Approved before supplier money left from there: may have been paid.
    tick_only: Mapped[bool] = flag("Only when ticked", False, uses=Use.LIST)
    #: Paid there in part and ended by a person: the rest is billed here, so
    #: finance is told it has ended.
    rest_here: Mapped[bool] = flag("Rest billed here", False, uses=Use.LIST)
    #: Which asking back this is; a release of an earlier one says nothing.
    asked: Mapped[int] = mapped_column(Integer(), default=0)
    asked_at: Mapped[datetime | None] = moment("Asked back", uses=Use.LIST | Use.SORT)
    asked_by: Mapped[UUID | None] = mapped_column(Uuid())
    why: Mapped[str | None] = text("Why", 500, uses=Use.LIST)
    #: The press to finish when finance releases it; empty: none.
    press: Mapped[str | None] = mapped_column(String(40))
    #: What finance last said; empty: nothing yet.
    answer: Mapped[str | None] = text("Finance says", 20, uses=Use.LIST | Use.FILTER)
    booked_on: Mapped[str | None] = text("On booked bill", 60, uses=Use.LIST)
    #: A fixed reason code, worded here.
    answer_why: Mapped[str | None] = text("Why not billed", 40, uses=Use.LIST)
    #: Released, and the press that asked is still to be made: by the job, or by
    #: a person before it.
    press_again: Mapped[bool] = flag("Released with a press kept", False, uses=Use.PAGE)
    #: The same said for people: being finished, or given up after the last try.
    after_release: Mapped[AfterRelease | None] = choice(
        "After the release", AfterRelease, uses=Use.LIST | Use.FILTER
    )
    #: The job's tries at the kept press; after the last, the reason stays.
    press_tries: Mapped[int | None] = whole("Tries", uses=Use.PAGE)
    press_after: Mapped[datetime | None] = moment("Next try", uses=Use.PAGE)
    press_failed: Mapped[str | None] = text(
        "Why the last try failed", 500, uses=Use.LIST
    )
    #: Finance's restore mark the answer came under.
    answer_mark: Mapped[str | None] = mapped_column(String(128))


class ContractorMoney(Record):
    """Where supplier money leaves from: here while ``application`` is empty.
    One row for a company, made by the first switch and kept."""

    __tablename__ = "contractor_money"
    # named after the kind it reads under, so it has a list of its own
    __kind__ = kind(
        "contractor_work_money",
        "Where supplier money leaves from",
        read="payables.contractor_work.read",
        change="payables.contractor_work.change",
        lifecycle=none("changed by its two presses"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="application",
        ends=kept("when the money moved is kept"),
        no_export="one line that says where the money leaves from",
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_contractor_money_one"),
        {"schema": SCHEMA},
    )

    application: Mapped[str | None] = text(
        "Supplier money leaves from", 120, uses=Use.LIST
    )
    switched_at: Mapped[datetime | None] = moment("Switched", uses=Use.LIST)
    switched_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: Set while everything is being asked back, before it comes back here.
    returning_since: Mapped[datetime | None] = moment(
        "Coming back since", uses=Use.LIST
    )
    #: At "Finance is gone": lines it said it paid, left billed there.
    left_paid: Mapped[int | None] = whole("Left there as paid", uses=Use.LIST)
    #: When it last came back here: what was approved before is ticked.
    back_at: Mapped[datetime | None] = moment("Came back", uses=Use.LIST)
    #: Where visits are received: this database's restore mark when a person
    #: last compared with the bank; empty: none received yet.
    bank_mark: Mapped[str | None] = mapped_column(String(128))
    bank_compared_at: Mapped[datetime | None] = moment(
        "Compared with the bank", uses=Use.LIST
    )
    bank_compared_by: Mapped[UUID | None] = mapped_column(Uuid())


class ContractorReceived(Record):
    """One line another application sends of a contractor it wants paid from
    here. Only the source the register of visits reads: it has no bill of its
    own. ``id`` is this application's name for the visit."""

    __tablename__ = "contractor_received"
    # named after the kind it reads under, so it has a list of its own
    __kind__ = kind(
        "supplier_visit_received",
        "Visit received from another application",
        plural="Visits received from other applications",
        read="payables.supplier_visit.read",
        change="payables.contractor_received.change",
        lifecycle=none("follows what the other application says"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("what another application sent is kept"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "application",
            "other_id",
            name="uq_contractor_received_sender",
        ),
        {"schema": SCHEMA},
    )

    application: Mapped[str] = text("Sent by", 120, uses=Use.LIST | Use.FILTER)
    other_id: Mapped[str] = mapped_column(String(80))
    number: Mapped[str] = text("Visit", 60, uses=Use.LIST | Use.SEARCH)
    visit_day: Mapped[date] = day("Visit date", uses=Use.LIST | Use.FILTER)
    #: The contractor and project by the sender's ids; matched live.
    contractor: Mapped[str] = mapped_column(String(80))
    project: Mapped[str | None] = mapped_column(String(80))
    supplier: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Contractor",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILTER,
    )
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST)
    net: Mapped[Decimal] = amount(
        "Amount before tax", currency="currency_code", uses=Use.LIST
    )
    approved_at: Mapped[datetime] = moment("Amount approved", uses=Use.LIST | Use.SORT)
    known_at: Mapped[datetime] = moment("Approval known here", uses=Use.LIST)
    state: Mapped[WorkState] = choice(
        "Standing there",
        WorkState,
        default=WorkState.APPROVED,
        uses=Use.LIST | Use.FILTER,
    )
    request: Mapped[int] = mapped_column(Integer(), default=0)
    tick_only: Mapped[bool] = flag("Only when ticked", False, uses=Use.LIST)
    #: The bill the sender holds it to have been booked on.
    booked_on: Mapped[str | None] = text("They say booked on", 60, uses=Use.LIST)
    #: The sender's restore mark it was last said under.
    mark: Mapped[str] = mapped_column(String(128), default="")
    #: The bill we took it off again ourselves.
    unbooked: Mapped[str | None] = mapped_column(String(60))
    waits: Mapped[str | None] = text("Waits", 40, uses=Use.LIST | Use.FILTER)
    gone: Mapped[bool] = flag("No longer named there", False, uses=Use.LIST)
    conflict: Mapped[bool] = flag(
        "Booked there, no such bill here", False, uses=Use.LIST
    )
    todo: Mapped[str | None] = text("What to do", 300, uses=Use.LIST)
    #: A person has dealt with "no longer named" or "no such bill here".
    settled_at: Mapped[datetime | None] = moment("Dealt with", uses=Use.LIST)
    settled_by: Mapped[UUID | None] = mapped_column(Uuid())
    settled_why: Mapped[str | None] = text("How it was dealt with", 300, uses=Use.LIST)


class ContractorUnknown(Record):
    """Something finance holds money against for a visit this application does
    not have (after a restore here)."""

    __tablename__ = "contractor_unknown"
    # named after the kind it reads under, so it has a list of its own
    __kind__ = kind(
        "contractor_work_unknown",
        "Visit only finance has",
        plural="Visits only finance has",
        read="payables.contractor_work.read",
        change="payables.contractor_work.change",
        lifecycle=none("follows what finance answers"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("what only the other application has is kept on record"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "application", "work", name="uq_contractor_unknown_work"
        ),
        {"schema": SCHEMA},
    )

    application: Mapped[str] = text("Finance", 120, uses=Use.LIST | Use.FILTER)
    work: Mapped[str] = mapped_column(String(80))
    number: Mapped[str] = text("Visit", 60, uses=Use.LIST | Use.SEARCH)
    answer: Mapped[str] = text("Finance says", 20, uses=Use.LIST | Use.FILTER)
    bill: Mapped[str | None] = text("On bill", 60, uses=Use.LIST)


says(ContractorWork.supplier, holds("supplier"))
says(ContractorReceived.supplier, holds("supplier"))


RECORDS = (
    SupplierVisit,
    ContractorWork,
    ContractorMoney,
    ContractorReceived,
    ContractorUnknown,
    SupplierTerms,
    SupplierOffer,
    SupplierBankAccount,
    SupplierBill,
    SupplierBillLine,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierCreditUse,
)


# who these name when two are put together or one is retired (party_held)
says(SupplierTerms.supplier, holds("supplier"))


# what a merge and a retiring do with each column that may name a person
says(SupplierAdvance.supplier, holds("supplier advance", "status IN ('draft', 'paid')"))
says(SupplierBankAccount.supplier, holds("supplier bank account", "active"))
says(
    SupplierBill.supplier,
    holds("supplier bill not booked", "status IN ('draft', 'waiting')"),
)
says(SupplierCredit.supplier, holds("supplier credit not booked", "status = 'draft'"))
says(
    SupplierPaymentSheet.supplier,
    holds("supplier payment sheet not paid", "status IN ('draft', 'approved')"),
)
says(SupplierRefund.supplier, holds("supplier refund not recorded", "status = 'draft'"))
says(SupplierOffer.supplier, holds("supplier link from another system"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ContractorMoney,
        "switched_by",
        reference(
            "Switched by",
            why=(
                "Who last switched where supplier money leaves from, over or "
                "back."
            ),
        ),
    ),
    (
        ContractorMoney,
        "bank_compared_by",
        reference(
            "Bank compared by",
            why=(
                "Who said, after this database was put back from a backup, that "
                "what was received was compared with the bank; until somebody "
                "has, what was received is not paid."
            ),
        ),
    ),
    (
        ContractorReceived,
        "settled_by",
        reference("Settled by", why="Who settled the line."),
    ),
    (
        ContractorWork,
        "visit_id",
        reference(
            "Visit",
            why=(
                "The approved visit, where work orders are on; its approval is "
                "taken back only once finance has released this row. No database "
                "key."
            ),
        ),
    ),
    (
        ContractorWork,
        "terms_id",
        reference(
            "Terms",
            why=(
                "The contractor's id in the suppliers list published to that "
                "application."
            ),
        ),
    ),
    (
        ContractorWork,
        "asked_by",
        reference(
            "Asked back by",
            why="Who asked the work back; kept for the job that makes their press.",
        ),
    ),
    (
        SupplierOffer,
        "installation_id",
        reference(
            "Sent from",
            why=(
                "The connected application that sent the supplier, as the "
                "integrator names it."
            ),
        ),
    ),
    (
        SupplierVisit,
        "carried_by",
        reference(
            "Carrying line",
            why=(
                "The line of the bill that carries this work, of this module; "
                "no database key."
            ),
        ),
    ),
    (
        SupplierVisit,
        "said_bill",
        reference(
            "Paid by bill",
            why=(
                "The booked bill a person said had paid the visit; no database " "key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

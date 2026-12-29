"""A contractor's own invoice between two applications, said as definitions.

Where supplier money leaves from another application, the paper is entered and
approved here and travels there (``ContractorInvoice``). The paying side keeps
what it received as an offer a person puts on a bill (``InvoiceOffer``).
"""

from __future__ import annotations

import enum
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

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
    link,
    link_outside,
    moved_by_facts,
    named_by,
    none,
    reference,
    removed_only,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.party_held import holds, says
from dotmac_kernel.web_surfaces import INSTALLER
from sqlalchemy import JSON, Boolean, Index, String, UniqueConstraint, Uuid
from sqlalchemy import text as sql
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_payables.records import SCHEMA, _supplier

_SHOWN = Use.LIST | Use.FORM | Use.FILE

#: On the paying side, on a paper already made something of there.
REFUSED_THERE: Final = (
    "The sender now says it is refused: compare with the bank and pay nothing "
    "until it is approved there anew, or refuse it so that they can"
)


class InvoiceStatus(enum.StrEnum):
    DRAFT = "draft"
    #: The contractor handed it in: theirs to change no more.
    HANDED_IN = "handed_in"
    APPROVED = "approved"
    CANCELLED = "cancelled"


class InvoiceWhat(enum.StrEnum):
    INVOICE = "invoice"
    #: Asked ahead on an order; finance makes an advance of it, never a bill.
    ADVANCE = "advance"


class OfferState(enum.StrEnum):
    WAITING = "waiting"
    ON_BILL = "on_bill"
    #: An advance was made of it.
    ADVANCE = "advance"
    REFUSED = "refused"


#: The full name a contractor's invoice's files hang under.
RECORD_TYPE: Final = "payables.contractor_invoice"


def _invoice_steps() -> Any:
    right = "payables.contractor_invoice"
    return steps(
        "status",
        start="draft",
        running=("draft", "handed_in", "approved"),
        open={
            # written by the steps, the approval and what finance answers
            **dict.fromkeys(
                (
                    "contractor_sees",
                    "number_key",
                    "approval",
                    "application",
                    "answer",
                    "answer_why",
                    "bill_number",
                    "billed",
                    "tax_billed",
                    "paid",
                    "withheld",
                    "open_amount",
                    "ahead_left",
                    "said_here",
                    "paid_on",
                ),
                ("*",),
            ),
            # what staff still set while they check what was handed in
            "over_reason": ("handed_in",),
            "purchase_order_id": ("handed_in",),
            "lines:contractor_invoice_work": ("handed_in",),
        },
        actions=(
            # the contractor's own; no staff role takes it
            action(
                "hand_in",
                "Hand in",
                right=f"{right}.hand_in",
                from_states=("draft",),
                to="handed_in",
                undone_by="send_back",
                warns="After this you can't change it. Hand it in?",
            ),
            action(
                "send_back",
                "Send back",
                right=f"{right}.change",
                from_states=("handed_in",),
                to="draft",
                sets=("sent_back_why",),
                undone_by="can't be undone, because they hand it in again",
            ),
            action(
                "approve",
                "Approve for payment",
                right=f"{right}.approve",
                from_states=("draft", "handed_in"),
                to="approved",
                undone_by="take_back",
                decides=True,
                warns=(
                    "It goes to finance with every file on it: take off what is "
                    "not meant for them first. Approve it?"
                ),
            ),
            action(
                "take_back",
                "Take back",
                right=f"{right}.change",
                from_states=("approved",),
                to="draft",
                # a contractor who finds a draft again reads why
                sets=("sent_back_why",),
                optional=("sent_back_why",),
            ),
            action(
                "cancel",
                "Cancel",
                right=f"{right}.cancel",
                from_states=("draft",),
                to="cancelled",
                undone_by="can't be undone: nothing was booked; make a new one",
            ),
        ),
    )


class ContractorInvoice(Record):
    """A contractor's own invoice, entered where the work is, for the
    application that pays. Nothing is booked or paid from it here."""

    __tablename__ = "contractor_invoices"
    __kind__ = kind(
        "contractor_invoice",
        "Contractor's invoice for finance",
        plural="Contractors' invoices for finance",
        read="payables.contractor_invoice.read",
        change="payables.contractor_invoice.change",
        lifecycle=_invoice_steps(),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=("draft",),
        title="their_number",
        # a vendor's person who may bill: their firm's own, never our notes
        shown=(
            shown_to(
                INSTALLER,
                fields=(
                    "their_number",
                    "what",
                    "billed_on",
                    "due_on",
                    "currency_code",
                    "net",
                    "tax",
                    "what_for",
                    "status",
                    "sent_back_why",
                    "bill_number",
                    "billed",
                    "paid",
                    "withheld",
                    "open_amount",
                    "paid_on",
                ),
                changes=(
                    "their_number",
                    "billed_on",
                    "due_on",
                    "net",
                    "tax",
                    "what_for",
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
                only={"contractor_sees": (True,)},
                actions=("hand_in",),
                attaches=("draft",),
                title="their_number",
                named="My invoices",
            ),
        ),
        ends=kept("An invoice is cancelled; it stays."),
    )
    __table_args__ = (
        # one contractor and number once, while it lives
        Index(
            "uq_contractor_invoices_number",
            "tenant_id",
            "supplier",
            "what",
            "number_key",
            unique=True,
            postgresql_where=sql("status <> 'cancelled'"),
            sqlite_where=sql("status <> 'cancelled'"),
        ),
        {"schema": SCHEMA},
    )

    supplier: Mapped[UUID] = _supplier()
    what: Mapped[InvoiceWhat] = choice(
        "What",
        InvoiceWhat,
        default=InvoiceWhat.INVOICE,
        uses=_SHOWN | Use.FILTER,
    )
    purchase_order_id: Mapped[UUID | None] = reference(
        "Order",
        why="buying is optional: the order this is for",
        of="procurement.purchase_order",
        only={"status": ("approved", "partially_received", "received")},
        uses=_SHOWN,
    )
    #: Made in the portal: what it says is the contractor's alone.
    from_portal: Mapped[bool] = flag("Made by the contractor", False, uses=Use.PAGE)
    contractor_sees: Mapped[bool] = flag("Contractor sees it", False, uses=Use.PAGE)
    sent_back_why: Mapped[str | None] = text(
        "Why it is sent back (the contractor reads this)", 300, uses=Use.PAGE
    )
    their_number: Mapped[str] = text("Their number", 120, uses=_SHOWN | Use.SEARCH)
    #: ``match.document_key`` of the number, written before a save.
    number_key: Mapped[str] = mapped_column(String(125), default="")
    billed_on: Mapped[date] = day("Their invoice date", uses=_SHOWN | Use.FILTER)
    due_on: Mapped[date] = day("Their due date", uses=_SHOWN)
    currency_code: Mapped[str] = currency("Currency", uses=_SHOWN)
    net: Mapped[Decimal] = amount(
        "Amount before tax", currency="currency_code", uses=_SHOWN
    )
    tax: Mapped[Decimal | None] = amount("Tax", currency="currency_code", uses=_SHOWN)
    what_for: Mapped[str] = text("What for", 500, uses=_SHOWN)
    project_id: Mapped[UUID | None] = reference(
        "Project",
        why="projects are optional",
        of="projects.project",
        uses=_SHOWN,
    )
    over_reason: Mapped[str | None] = text(
        "Why it is more than was approved", 300, uses=Use.FORM | Use.FILE
    )
    status: Mapped[InvoiceStatus] = choice(
        "Status",
        InvoiceStatus,
        default=InvoiceStatus.DRAFT,
        uses=Use.LIST | Use.FILTER,
    )
    #: Counts each approval; an answer names the one it is about.
    approval: Mapped[int] = mapped_column(default=0)
    #: The application it was sent to; only that one reads it.
    application: Mapped[str | None] = text("Paid by", 120, uses=Use.LIST)
    #: What finance says, never typed here.
    answer: Mapped[str | None] = text("Finance", 12, uses=Use.LIST | Use.FILTER)
    answer_why: Mapped[str | None] = text("Why", 300, uses=Use.LIST)
    bill_number: Mapped[str | None] = text("Their bill", 60, uses=Use.LIST)
    billed: Mapped[Decimal | None] = amount(
        "Billed before tax", currency="currency_code", uses=Use.LIST
    )
    tax_billed: Mapped[Decimal | None] = amount(
        "Tax billed", currency="currency_code", uses=Use.PAGE
    )
    paid: Mapped[Decimal | None] = amount(
        "Paid", currency="currency_code", uses=Use.LIST
    )
    withheld: Mapped[Decimal | None] = amount(
        "Tax withheld", currency="currency_code", uses=Use.PAGE
    )
    open_amount: Mapped[Decimal | None] = amount(
        "Still open", currency="currency_code", uses=Use.LIST
    )
    #: What stands here was said by a person, not by finance.
    said_here: Mapped[bool] = flag("Ended here by a person", False, uses=Use.PAGE)
    #: Of an advance: what finance holds that no bill has taken off yet.
    ahead_left: Mapped[Decimal | None] = amount(
        "Paid ahead, not taken off", currency="currency_code", uses=Use.PAGE
    )
    paid_on: Mapped[date | None] = day("Paid on", uses=Use.LIST)


class ContractorInvoiceWork(Record):
    """One approved visit the invoice is for."""

    __tablename__ = "contractor_invoice_work"
    __kind__ = kind(
        "contractor_invoice_work",
        "Visit on a contractor's invoice",
        read="payables.contractor_invoice.read",
        change="payables.contractor_invoice.change",
        lifecycle=none("moves with its invoice"),
        sees=THROUGH_PARENT,
        parent="invoice",
        numbered=True,
        title="line",
        ends=removed_only("when its invoice is still a draft"),
    )
    __table_args__ = (
        # on one live invoice only
        Index(
            "uq_contractor_invoice_work_live",
            "tenant_id",
            "work",
            unique=True,
            postgresql_where=sql("live"),
            sqlite_where=sql("live"),
        ),
        {"schema": SCHEMA},
    )

    invoice: Mapped[UUID] = link("contractor_invoice", "Invoice", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    work: Mapped[UUID] = link("contractor_work", "Visit", uses=_SHOWN)
    #: False once the invoice is cancelled.
    live: Mapped[bool] = mapped_column(Boolean(), default=True)


class InvoiceOffer(Record):
    """A contractor's invoice another application sent: nothing is made of it
    until a person says which bill it is."""

    __tablename__ = "invoice_offers"
    __kind__ = kind(
        "invoice_offer",
        "Contractor's invoice from another system",
        plural="Contractors' invoices from another system",
        read="payables.invoice_offer.read",
        change="payables.invoice_offer.change",
        lifecycle=moved_by_facts(
            "standing",
            "waiting, on a bill, an advance or refused: set by its actions and by "
            "what arrives",
            start=OfferState.WAITING,
            moves={
                OfferState.WAITING: (
                    OfferState.ON_BILL,
                    OfferState.ADVANCE,
                    OfferState.REFUSED,
                ),
                OfferState.ON_BILL: (OfferState.WAITING,),
                OfferState.ADVANCE: (OfferState.WAITING,),
                # approved there anew
                OfferState.REFUSED: (OfferState.WAITING,),
            },
            movers={
                OfferState.ON_BILL: ("dotmac_payables.invoice_offers:_now_on",),
                OfferState.ADVANCE: ("dotmac_payables.invoice_offers:make_advance",),
                OfferState.REFUSED: ("dotmac_payables.invoice_offers:refuse",),
                OfferState.WAITING: (
                    "dotmac_payables.invoice_offers:take",
                    "dotmac_payables.invoice_offers:undo",
                ),
            },
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=True,
        title="their_number",
        ends=kept("what another application sent is kept"),
        written_by="command",
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "application", "other_id", name="uq_invoice_offers_sender"
        ),
        {"schema": SCHEMA},
    )

    installation_id: Mapped[UUID] = mapped_column(Uuid())
    #: The sender's restore mark when it was last read.
    mark: Mapped[str] = mapped_column(String(128), default="")
    application: Mapped[str] = text("Sent by", 120, uses=Use.LIST | Use.FILTER)
    other_id: Mapped[str] = mapped_column(String(80))
    their_number: Mapped[str] = text("Their number", 120, uses=Use.LIST | Use.SEARCH)
    #: The contractor, project and visits by the sender's ids.
    contractor: Mapped[str] = mapped_column(String(80))
    project: Mapped[str | None] = mapped_column(String(80))
    works: Mapped[list[str]] = mapped_column(JSON(), default=list)
    supplier: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Contractor",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILTER,
    )
    billed_on: Mapped[date] = day("Their invoice date", uses=Use.LIST | Use.FILTER)
    due_on: Mapped[date] = day("Their due date", uses=Use.LIST)
    currency_code: Mapped[str] = currency("Currency", uses=Use.LIST)
    net: Mapped[Decimal] = amount(
        "Amount before tax", currency="currency_code", uses=Use.LIST
    )
    tax: Mapped[Decimal] = amount("Tax", currency="currency_code", uses=Use.LIST)
    what_for: Mapped[str] = text("What for", 500, uses=Use.LIST)
    over_reason: Mapped[str | None] = text(
        "Why it is more than was approved there", 300, uses=Use.LIST
    )
    approval: Mapped[int] = whole("Approval there", uses=Use.PAGE)
    what: Mapped[InvoiceWhat] = choice(
        "What",
        InvoiceWhat,
        default=InvoiceWhat.INVOICE,
        uses=Use.LIST | Use.FILTER,
    )
    advance_id: Mapped[UUID | None] = mapped_column(Uuid())
    advance_number: Mapped[str | None] = text("Advance", 60, uses=Use.LIST)
    standing: Mapped[OfferState] = choice(
        "Standing",
        OfferState,
        default=OfferState.WAITING,
        uses=Use.LIST | Use.FILTER,
    )
    #: The reason it was refused with.
    why: Mapped[str | None] = text("Why refused", 300, uses=Use.LIST)
    #: Why nothing can be pressed yet, else empty.
    waits: Mapped[str | None] = text("Waits", 300, uses=Use.LIST)
    #: What the person should know before pressing (amounts, a newer approval).
    note: Mapped[str | None] = text("Note", 300, uses=Use.LIST)
    #: A file that did not come or was not accepted, in words.
    file_note: Mapped[str | None] = text("Files", 300, uses=Use.LIST)
    bill_id: Mapped[UUID | None] = mapped_column(Uuid())
    bill_number: Mapped[str | None] = text("Bill", 60, uses=Use.LIST)
    #: The ids of the files the list names now, and ``{their id: our file id}``
    #: of those settled ("" for one refused for good).
    files_named: Mapped[list[str]] = mapped_column(JSON(), default=list)
    files_taken: Mapped[dict[str, str]] = mapped_column(JSON(), default=dict)


says(
    ContractorInvoice.supplier,
    holds("contractor's invoice not sent", "status IN ('draft', 'handed_in')"),
)
says(
    InvoiceOffer.supplier, holds("contractor's invoice waiting", "standing = 'waiting'")
)

RECORDS = (ContractorInvoice, ContractorInvoiceWork, InvoiceOffer)

__all__ = [
    "RECORDS",
    "RECORD_TYPE",
    "REFUSED_THERE",
    "ContractorInvoice",
    "ContractorInvoiceWork",
    "InvoiceOffer",
    "InvoiceStatus",
    "InvoiceWhat",
    "OfferState",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        InvoiceOffer,
        "installation_id",
        reference(
            "Sent from",
            why=(
                "The connected application that sent the invoice; only its files "
                "are taken for it."
            ),
        ),
    ),
    (
        InvoiceOffer,
        "advance_id",
        reference(
            "Advance",
            why=(
                "The supplier advance made of this invoice, of this module; no "
                "database key."
            ),
        ),
    ),
    (
        InvoiceOffer,
        "bill_id",
        reference(
            "Bill",
            why=(
                "The supplier bill made of this invoice, of this module; no "
                "database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

"""A contractor's own invoice where the work is: entered, approved, and told to
the application that pays (D-1363).

Offered only while supplier money leaves from another application; otherwise it
is a supplier bill here. Nothing is booked, no tax is claimed and nothing is
paid here. Once approved it is finance's: only their refusal brings it back.
What finance answers is read, never typed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.command_guard import told
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    SentFile,
    publish_router,
)
from sqlalchemy import event, false, or_, select
from sqlalchemy.orm import Session

from dotmac_payables import contractor_portal, contractor_work, match
from dotmac_payables.invoice_records import (
    RECORD_TYPE,
    ContractorInvoice,
    ContractorInvoiceWork,
    InvoiceStatus,
    InvoiceWhat,
)
from dotmac_payables.models import (
    ContractorInvoiceShare,
    starts_numbers_yearly,
)
from dotmac_payables.records import ContractorUnknown, SupplierBill

#: The list, and the key scopes that read it and its files.
RESOURCE: Final = "contractor_invoices"
READ_SCOPE: Final = "payables.contractor_invoice.share"
FILES_SCOPE: Final = "payables.contractor_invoice.files"
APPROVE: Final = "payables.contractor_invoice.approve"
#: The flow that reads what finance answers, and the list it reads.
ANSWERS_FLOW: Final = "contractor_invoice_answers"
_HELD_THERE: Final = ("on_bill", "made", "booked", "part_paid", "paid")

#: ``(person_id) -> the suppliers they belong to``, where procurement knows.
_PEOPLE_OF: list[Callable[[UUID], Any]] = []


def install_supplier_people(suppliers_of: Callable[[UUID], Any]) -> None:
    _PEOPLE_OF[:] = [suppliers_of]


def own_supplier(column: Any, person_id: UUID) -> Any:
    """The rows whose contractor is this person, or one they belong to."""
    found = column == person_id
    if _PEOPLE_OF:
        found = or_(found, column.in_(_PEOPLE_OF[0](person_id)))
    return found


def is_their_own(
    db: Session, tenant_id: UUID, person_id: UUID | None, supplier: UUID | None
) -> bool:
    if person_id is None or supplier is None:
        return False
    if person_id == supplier:
        return True
    if not _PEOPLE_OF:
        return False  # without procurement nobody is listed as its people
    mine = _PEOPLE_OF[0](person_id).subquery()
    return db.scalar(select(mine).where(mine.c.supplier_id == supplier)) is not None


def offered(ctx: Any) -> bool:
    """New only while supplier money leaves from another application."""
    return contractor_work._sends_to(ctx.db, ctx.tenant_id) is not None


def bill_here(
    db: Session, tenant_id: UUID, supplier: UUID, number: str, billed_on: date
) -> str:
    """The number of a live bill here that carries this paper, else ""."""
    key = match.document_key(number)
    yearly = starts_numbers_yearly(db, tenant_id, str(supplier))
    for held, theirs, dated in db.execute(
        select(
            SupplierBill.number, SupplierBill.supplier_number, SupplierBill.billed_on
        ).where(
            SupplierBill.tenant_id == tenant_id,
            SupplierBill.supplier == supplier,
            SupplierBill.status.not_in(("cancelled", "reversed")),
        )
    ):
        if match.document_key(theirs) == key and (
            not yearly or dated.year == billed_on.year
        ):
            return str(held)
    return ""


def someone_else_must(
    db: Session,
    tenant_id: UUID,
    person_id: UUID | None,
    supplier: UUID | None,
    right: str,
) -> str:
    """Nobody presses on their own firm's invoice while somebody else can."""
    if not is_their_own(db, tenant_id, person_id, supplier):
        return ""
    if any(x.id != person_id for x in holders(db, tenant_id, right)):
        return "This is your own firm's invoice: somebody else does this."
    return ""


def _others_decide(db: Session, tenant_id: UUID, person_id: UUID) -> Any:
    if person_id is None:
        return false()
    return own_supplier(ContractorInvoice.supplier, person_id)


OTHERS_DECIDE: Final = {"approve": _others_decide}


def totals(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """Net and tax together, as the paper says it."""
    return {
        row_id: f"{currency} {Decimal(net) + Decimal(tax or 0):,.2f}"
        for row_id, currency, net, tax in db.execute(
            select(
                ContractorInvoice.id,
                ContractorInvoice.currency_code,
                ContractorInvoice.net,
                ContractorInvoice.tax,
            ).where(
                ContractorInvoice.tenant_id == scope.tenant_id,
                ContractorInvoice.id.in_(ids),
            )
        )
    }


# ------------------------------------------------------------ the number, once


@event.listens_for(Session, "before_flush")
def _number_once(session: Session, flush_context: object, instances: object) -> None:
    for row in [*session.new, *session.dirty]:
        if not isinstance(row, ContractorInvoice):
            continue
        key = match.document_key(row.their_number or "")
        with session.no_autoflush:
            yearly = row.billed_on is not None and starts_numbers_yearly(
                session, row.tenant_id, str(row.supplier)
            )
        if yearly:  # their numbers start again: once a year
            key = f"{row.billed_on.year}:{key}"
        # an advance has its own numbers
        if row.number_key == key and row not in session.new:
            continue
        row.number_key = key
        with session.no_autoflush:
            other = session.scalar(
                select(ContractorInvoice.id)
                .where(
                    ContractorInvoice.tenant_id == row.tenant_id,
                    ContractorInvoice.supplier == row.supplier,
                    ContractorInvoice.what == (row.what or InvoiceWhat.INVOICE),
                    ContractorInvoice.number_key == key,
                    ContractorInvoice.status != InvoiceStatus.CANCELLED,
                    ContractorInvoice.id != row.id,
                )
                .limit(1)
            )
        if other is not None:
            raise ConflictError(
                f"Invoice {row.their_number} of this contractor is here already."
            )


# ------------------------------------------------------------------- the list


def _money(value: Any) -> str:
    return str(Decimal(value or 0))


def lines_of(db: Session, tenant_id: UUID, invoice_id: UUID) -> list[Any]:
    return list(
        db.scalars(
            select(ContractorInvoiceWork)
            .where(
                ContractorInvoiceWork.tenant_id == tenant_id,
                ContractorInvoiceWork.invoice == invoice_id,
            )
            .order_by(ContractorInvoiceWork.line)
        )
    )


def _what_for(db: Session, row: ContractorInvoice) -> str:
    """With the order's number, which finance has no other way to read."""
    facts = contractor_portal.facts_of(db, row.tenant_id, row.purchase_order_id)
    said = row.what_for
    return said if facts is None else f"Order {facts.number}: {said}"[:500]


def publish(db: Session, row: ContractorInvoice) -> None:
    """The list follows the approval. An unchanged value is not written, so the
    version stays."""
    works = [str(x.work) for x in lines_of(db, row.tenant_id, row.id)]
    terms = contractor_work._terms(db, row.tenant_id, row.supplier)
    shared = db.get(ContractorInvoiceShare, row.id)
    if shared is None:
        shared = ContractorInvoiceShare(id=row.id, tenant_id=row.tenant_id)
        db.add(shared)
    contractor_work.moved_on(db, shared, row.application)
    now = {
        "application": row.application,
        "number": row.their_number,
        "contractor": terms,
        "billed_on": row.billed_on,
        "due_on": row.due_on,
        "currency_code": row.currency_code,
        "net": row.net,
        "tax": row.tax or Decimal(0),
        "what_for": _what_for(db, row),
        "what": str(row.what or InvoiceWhat.INVOICE),
        "project": row.project_id,
        "works": works,
        "approval": row.approval,
        "over_reason": row.over_reason,
        # ended here by a person: the sender pays nothing of it any more
        "answered": "refused" if row.said_here else row.answer,
    }
    write_fields(
        ContractorInvoiceShare,
        shared,
        {name: value for name, value in now.items() if getattr(shared, name) != value},
    )
    db.flush()


# ----------------------------------------------------------- what they answer


def _decimal(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def take_answer(db: Any, record: Any) -> None:
    """The flow's ``apply``. An answer about an earlier approval is ignored; one
    about an invoice this application does not have is listed, not guessed."""
    said = record.payload
    if said.get("deleted"):
        return
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("an answer names the application that sends it")
    sent = said["record"]
    state = str(sent["state"])
    with told(db, "payables", "payables_services"):
        row = db.scalar(
            select(ContractorInvoice)
            .where(
                ContractorInvoice.tenant_id == record.tenant_id,
                ContractorInvoice.id == UUID(str(sent["invoice"])),
            )
            .with_for_update()
        )
        if row is None:
            _only_theirs(db, record.tenant_id, application, sent)
            return
        if row.application != application or int(sent["approval"]) != row.approval:
            return
        if row.said_here:
            _come_back(db, row, application, sent)
            return
        row.answer = state
        row.answer_why = str(sent.get("why") or "")[:300] or None
        row.bill_number = sent.get("bill") or None
        row.billed = _decimal(sent.get("billed"))
        row.tax_billed = _decimal(sent.get("tax"))
        row.paid = _decimal(sent.get("paid"))
        row.withheld = _decimal(sent.get("withheld"))
        row.open_amount = _decimal(sent.get("open"))
        row.ahead_left = _decimal(sent.get("ahead_left"))
        row.paid_on = (
            date.fromisoformat(sent["paid_on"]) if sent.get("paid_on") else None
        )
        db.flush()
        publish(db, row)


def _come_back(db: Session, row: Any, application: str, sent: Any) -> None:
    """Finance answers again after a person ended it here (D-1481). The number
    may be billed here by now, so only the note says what it says."""
    state = str(sent["state"])
    paid = (_decimal(sent.get("paid")), _decimal(sent.get("withheld")))
    if state == row.answer and (
        state != "part_paid" or paid == (row.paid, row.withheld)
    ):
        return
    bill = f", bill {sent['bill']}" if sent.get("bill") else ""
    row.answer_why = (
        f"{application} answers again and says: {state}{bill}. Compare with the "
        "bank before anything more is paid"
    )[:300]
    db.flush()


def _only_theirs(db: Session, tenant_id: UUID, application: str, sent: Any) -> None:
    """An invoice finance holds and we no longer have (after our restore)."""
    work = str(sent["invoice"])
    state = str(sent["state"])
    found = db.scalar(
        select(ContractorUnknown)
        .where(
            ContractorUnknown.tenant_id == tenant_id,
            ContractorUnknown.application == application,
            ContractorUnknown.work == work,
        )
        .with_for_update()
    )
    if found is None:
        if state not in _HELD_THERE:
            return
        found = ContractorUnknown(
            id=uuid4(), tenant_id=tenant_id, application=application, work=work
        )
        db.add(found)
    now = {
        "number": "contractor's invoice",
        "answer": state,
        "bill": sent.get("bill") or None,
    }
    write_fields(
        ContractorUnknown,
        found,
        {name: value for name, value in now.items() if getattr(found, name) != value},
    )


# ---------------------------------------------------------- the published list


_FIELDS: Final = (
    "number",
    "contractor",
    "billed_on",
    "due_on",
    "currency",
    "net",
    "tax",
    "what_for",
    "project",
    "works",
    "approval",
    "over_reason",
    "answered",
    "what",
)


def _said(row: Any) -> Mapping[str, Any]:
    return {
        "number": row.number,
        "contractor": str(row.contractor),
        "billed_on": row.billed_on.isoformat(),
        "due_on": row.due_on.isoformat(),
        "currency": row.currency_code,
        "net": _money(row.net),
        "tax": _money(row.tax),
        "what_for": row.what_for,
        "project": None if row.project is None else str(row.project),
        "works": list(row.works),
        "approval": row.approval,
        "over_reason": row.over_reason,
        "answered": row.answered,
        "what": row.what,
    }


def _rows_for(db: Any, principal: Any) -> Any:
    """Only the application an invoice was sent to reads it."""
    return ContractorInvoiceShare.application == principal.application


def _left_out(db: Any, principal: Any) -> Any:
    return contractor_work.once_sent_here(ContractorInvoiceShare, principal)


def _leaves(db: Session, tenant_id: UUID, shared: Any) -> bool:
    """Only while it stands approved, under the number that was sent: a draft
    taken back or a cancelled one sends no file."""
    return (
        db.scalar(
            select(ContractorInvoice.id).where(
                ContractorInvoice.tenant_id == tenant_id,
                ContractorInvoice.id == shared.id,
                ContractorInvoice.status == InvoiceStatus.APPROVED,
                ContractorInvoice.approval == shared.approval,
            )
        )
        is not None
    )


def _files(db: Session, principal: Any, row: Any) -> Sequence[SentFile]:
    road = record_files_road()
    if (
        road is None
        or road.sendable is None
        or not _leaves(db, principal.tenant_id, row)
    ):
        return ()
    return [
        SentFile(str(file_id), name, size, sha256)
        for file_id, name, size, sha256 in road.sendable(
            db, principal.tenant_id, RECORD_TYPE, row.id
        )
    ]


def _file_bytes(db: Session, principal: Any, row: Any, file_id: str) -> Iterator[bytes]:
    road = record_files_road()
    content = (
        None
        if road is None
        or road.sent_read is None
        or not _leaves(db, principal.tenant_id, row)
        else road.sent_read(db, principal.tenant_id, RECORD_TYPE, row.id, UUID(file_id))
    )
    return iter(() if content is None else (content,))


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=ContractorInvoiceShare,
    scopes=ResourceScopes(read=READ_SCOPE, file_read=FILES_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # an invoice is refused or cancelled, not removed
    rows_for=_rows_for,
    left_out=_left_out,
    files=_files,
    file_bytes=_file_bytes,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


__all__ = [
    "ANSWERS_FLOW",
    "APPROVE",
    "DECLARATION",
    "FILES_SCOPE",
    "OTHERS_DECIDE",
    "READ_SCOPE",
    "RECORD_TYPE",
    "RESOURCE",
    "install_supplier_people",
    "is_their_own",
    "lines_of",
    "own_supplier",
    "publish",
    "router",
    "someone_else_must",
    "take_answer",
    "totals",
]

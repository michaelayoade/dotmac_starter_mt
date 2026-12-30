"""The presses of a contractor's invoice where the work is: the contractor's hand
in; send back, approve, take back (only after finance refused it) and cancel."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.record_actions import Step, actions_of
from dotmac_kernel.web_surfaces import INSTALLER
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_payables import contractor_portal, contractor_work
from dotmac_payables.contractor_invoice import (
    APPROVE,
    bill_here,
    lines_of,
    publish,
    someone_else_must,
)
from dotmac_payables.invoice_records import (
    ContractorInvoice,
    ContractorInvoiceWork,
    InvoiceWhat,
)
from dotmac_payables.manifest import module
from dotmac_payables.models import ContractorFormerRecipient, ContractorInvoiceShare
from dotmac_payables.records import ContractorWork, WorkState

# ------------------------------------------------------------------ the steps


def _also(
    db: Session, tenant_id: UUID, invoice_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {ContractorInvoiceWork: [x.id for x in lines_of(db, tenant_id, invoice_id)]}


def _with_order(
    db: Session, tenant_id: UUID, invoice_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    """The order too, so that two on one order can't pass together.

    A named exception to the declared lock order (money, 27 December): the
    invoice is locked before its order. No road holds an order and waits for an
    existing contractor's invoice, and a command that locks an order must never
    lock one."""
    order = db.scalar(
        select(ContractorInvoice.purchase_order_id).where(
            ContractorInvoice.tenant_id == tenant_id,
            ContractorInvoice.id == invoice_id,
        )
    )
    return {
        **_also(db, tenant_id, invoice_id),
        **contractor_portal.order_rows(order),
    }


def _approvable(locked: Any, row: ContractorInvoice) -> str | None:
    if row.from_portal and str(row.status) == "draft":
        return "The contractor hasn't handed it in yet."
    db = object_session(row)
    assert db is not None
    on = contractor_work._sends_to(db, row.tenant_id, lock="share")
    if on is None:
        return "Supplier money leaves from here: enter it as a supplier bill."
    if contractor_work._terms(db, row.tenant_id, row.supplier) is None:
        return "Make the contractor a supplier first."
    if row.net <= 0 or (row.tax or 0) < 0:
        return "Say the amount before tax, and tax that is not below zero."
    advance = row.what == InvoiceWhat.ADVANCE
    if not advance and (
        held := bill_here(
            db, row.tenant_id, row.supplier, row.their_number, row.billed_on
        )
    ):
        return f"It is on bill {held} here already."
    person = None if locked.actor_id is None else UUID(str(locked.actor_id))
    if why := someone_else_must(db, row.tenant_id, person, row.supplier, APPROVE):
        return why
    approved = Decimal(0)
    lines = locked.all(ContractorInvoiceWork)
    if advance and lines:
        return "An advance names no visits."
    for line in lines:
        work = db.scalar(
            select(ContractorWork)
            .where(
                ContractorWork.tenant_id == row.tenant_id,
                ContractorWork.id == line.work,
            )
            .with_for_update()
        )
        if (
            work is None
            or work.supplier != row.supplier
            or work.application != str(on.application)
            or work.currency_code != row.currency_code
            or work.state == WorkState.ENDED
        ):
            number = "a visit" if work is None else f"visit {work.number}"
            return f"Take {number} off: it is not with finance for this contractor."
        approved += work.net
    if lines and row.net > approved and not (row.over_reason or "").strip():
        return f"It is more than was approved ({approved}): say why."
    return contractor_portal.order_why(db, row, person, approving=True)


def _handable(locked: Any, row: ContractorInvoice) -> str | None:
    """Only who may; why this paper can't go is said at the press."""
    db = object_session(row)
    assert db is not None
    person: Any = signed_in_person(db)
    if person is not None and getattr(person, "audience", STAFF) in (STAFF, None):
        return "Only the contractor does this."
    if (
        person is None
        or person.audience != INSTALLER
        or not row.from_portal
        or not contractor_portal.may_hand_in(db, row.tenant_id, person.id, row.supplier)
    ):
        return "There is no such record."
    return None


def _hand_in(
    locked: Any, row: ContractorInvoice, value: Any, now: datetime
) -> list[Any]:
    db = object_session(row)
    assert db is not None
    if row.net <= 0 or (row.tax or 0) < 0:
        raise SaidRefusal("Say an amount above zero, and tax not below zero.")
    if why := contractor_portal.order_why(db, row, None, approving=False):
        raise SaidRefusal(why)
    row.sent_back_why = None
    return []


def _approve(
    locked: Any, row: ContractorInvoice, value: Any, now: datetime
) -> list[Any]:
    db = object_session(row)
    assert db is not None
    on = contractor_work._sends_to(db, row.tenant_id)
    assert on is not None  # checked, and the switch row is held
    row.approval = (row.approval or 0) + 1
    row.application = str(on.application)
    row.answer = row.answer_why = row.bill_number = row.paid_on = None
    row.billed = row.tax_billed = row.paid = row.withheld = row.open_amount = None
    row.ahead_left = None
    row.said_here = False
    # a draft typed by staff is theirs to see only once it is switched on
    if contractor_portal.switched_on(db, row.tenant_id):
        row.contractor_sees = True
    publish(db, row)
    return []


def _refused_there(locked: Any, row: ContractorInvoice) -> str | None:
    if row.answer != "refused":
        return f"It is with {row.application}: ask them to refuse it."
    return None


def _cancel(
    locked: Any, row: ContractorInvoice, value: Any, now: datetime
) -> list[Any]:
    for line in locked.all(ContractorInvoiceWork):
        line.live = False
    return []


INVOICE_ACTIONS = actions_of(
    ContractorInvoice,
    module=module,
    steps={
        "hand_in": Step(
            also=_with_order,
            blocked=_handable,
            rule=_hand_in,
            person_only=True,
        ),
        "approve": Step(
            writes=(ContractorInvoiceShare, ContractorFormerRecipient),
            also=_with_order,
            blocked=_approvable,
            rule=_approve,
            person_only=True,
        ),
        "take_back": Step(blocked=_refused_there, person_only=True),
        "cancel": Step(writes=(ContractorInvoiceWork,), also=_also, rule=_cancel),
    },
)


__all__ = ["INVOICE_ACTIONS"]

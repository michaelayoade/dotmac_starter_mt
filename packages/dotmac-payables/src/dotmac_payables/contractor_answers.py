"""What finance answers about each line this application sent: the Ops side.

An answer is a fact read, never a press. A release ends an asking back only for
the approval and the asking it names. The press that asked is finished by the
work orders' own job; the visit is listed as being finished meanwhile. What
finance holds money against and this application does not have is listed.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.command_guard import told
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables.records import (
    AfterRelease,
    ContractorUnknown,
    ContractorWork,
    SupplierVisit,
    WorkState,
)

#: The flow that reads the answers, and the list it reads.
FLOW: Final = "contractor_answers"
_HELD_THERE: Final = ("on_bill", "booked", "part_paid", "paid")
_BOOKED: Final = ("booked", "part_paid", "paid")
#: Money went for it there, all of it or some.
_PAID: Final = ("part_paid", "paid")


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def take_answer(db: Any, record: Any) -> None:
    """The flow's ``apply``. An answer for a line that is not here is kept on a
    list of its own: it is never a failure."""
    said = record.payload
    if said.get("deleted"):
        return
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("an answer names the application that sends it")
    sent = said["record"]
    mark = str(said.get("restore") or "")
    with told(db, "payables", "payables_services"):
        if str(sent["state"]) in _PAID:
            # the visit's row before the line, the order drafting and the
            # presses take: no draft takes the visit while we decide
            _on_our_bill(db, record.tenant_id, application, UUID(str(sent["work"])))
        row = db.scalar(
            select(ContractorWork)
            .where(
                ContractorWork.tenant_id == record.tenant_id,
                ContractorWork.id == UUID(str(sent["work"])),
                ContractorWork.application == application,
            )
            .with_for_update()
        )
        if row is None:
            _only_theirs(db, record.tenant_id, application, sent)
        else:
            _on_line(db, row, sent, mark)
        db.flush()


def _on_our_bill(db: Session, tenant_id: UUID, application: str, work: UUID) -> bool:
    """Whether the line's visit is on a bill here; its row stays held."""
    visit_id = db.scalar(
        select(ContractorWork.visit_id).where(
            ContractorWork.tenant_id == tenant_id,
            ContractorWork.id == work,
            ContractorWork.application == application,
        )
    )
    if visit_id is None:
        return False
    held = db.scalar(
        select(SupplierVisit)
        .where(SupplierVisit.tenant_id == tenant_id, SupplierVisit.visit_id == visit_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return held is not None and held.bill_id is not None


def _on_line(db: Session, row: ContractorWork, sent: Any, mark: str) -> None:
    from dotmac_payables.contractor_work import _publish, stands_there

    state = str(sent["state"])
    if row.rest_here:
        # the rest is billed here: what was paid there is not wiped by what
        # finance says now (restored, it may say "released")
        row.answer_mark = mark
        if state != row.answer:
            row.answer_why = f"Says {state} again: compare bank"[:40]
        db.flush()
        return
    row.answer = state
    row.answer_why = sent.get("why") or None
    row.answer_mark = mark
    bill = sent.get("bill") or None
    if state in _BOOKED:
        row.booked_on = bill
    elif state == "released" or (
        row.booked_on and sent.get("reversed_bill") == row.booked_on
    ):
        # else kept: after their restore it is the only word that it was booked
        row.booked_on = None
    approval = _aware(row.approved_at) == _aware(
        datetime.fromisoformat(sent["approved_at"])
    )
    same = approval and int(sent["request"]) == row.asked
    if (
        state in _PAID
        and approval
        and row.state == WorkState.ENDED
        and not _on_our_bill(db, row.tenant_id, row.application, row.id)
    ):
        # they paid it after it ended here (D-1214): never offered here again.
        # On a bill of ours instead, that bill's payment is held (received).
        stands_there(row)
    if state == "released" and same and row.state == WorkState.ASKED_BACK:
        row.state = WorkState.ENDED
        # the press that asked is the job's to finish
        row.press_again = bool(row.press)
        row.after_release = AfterRelease.BEING_FINISHED if row.press else None
    db.flush()
    _publish(db, row)


def _only_theirs(db: Session, tenant_id: UUID, application: str, sent: Any) -> None:
    """A visit we no longer have (after our restore) that finance has on a
    bill."""
    work = str(sent["work"])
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
        "number": str(sent.get("number") or "")[:60],
        "answer": state,
        "bill": sent.get("bill") or None,
    }
    write_fields(
        ContractorUnknown,
        found,
        {name: value for name, value in now.items() if getattr(found, name) != value},
    )


__all__ = ["FLOW", "take_answer"]

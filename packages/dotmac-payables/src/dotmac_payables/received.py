"""Contractors' visits another application sends here to be paid: the finance
side.

A line it sends is kept as it is said and read as a second *source* of the
register of visits, beside this application's own. Nothing here books or
approves anything. What the register makes of each line is answered back, one
line each, written only when a fact changes.

Silence is never a release: "released" is answered only to an asking, and only
while nothing here holds the visit on a bill. After a restore of this database
no money for these visits is approved or sent until a person has compared with
the bank.

One lock order: the received lines, then a bill, then the visit rows.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.command_guard import told
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import and_, event, inspect, select
from sqlalchemy.orm import Session

from dotmac_payables import contractor_port, visits
from dotmac_payables.contracts import SupplierPaymentStatus
from dotmac_payables.invoice_records import REFUSED_THERE, InvoiceOffer
from dotmac_payables.models import (
    ContractorAnswerShare,
    PaymentObligation,
    SupplierInvoice,
    SupplierPayment,
    SupplierPaymentAllocation,
)
from dotmac_payables.records import (
    ContractorMoney,
    ContractorReceived,
    ContractorWork,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBill,
    SupplierOffer,
    SupplierVisit,
    WorkState,
)

#: The list of this application's answers, and the key scope that reads it.
RESOURCE: Final = "contractor_answers"
READ_SCOPE: Final = "payables.contractor_answer.share"
COMPARE: Final = "payables.contractor_work.compare"

_PROJECT_KIND: Final = "project"
_BOOKED: Final = ("booked", "part_paid", "paid")
_FIELDS: Final = (
    "work",
    "number",
    "approved_at",
    "request",
    "state",
    "why",
    "bill",
    "reversed_bill",
)


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


# ----------------------------------------------------------------- the match


def _theirs(db: Session, tenant_id: UUID, application: str) -> list[UUID]:
    """Every connection that reads from that application, replaced ones too."""
    link = contractor_port.integrator()
    return [] if link is None else link.reading_from(db, tenant_id, application)


def supplier_of(
    db: Session, tenant_id: UUID, application: str, contractor: str
) -> tuple[UUID | None, str]:
    """The supplier a sender's contractor is here, asked every time; else why
    not. Two connections that say two different suppliers say none."""
    theirs = _theirs(db, tenant_id, application)
    found = set(
        db.scalars(
            select(SupplierOffer.supplier).where(
                SupplierOffer.tenant_id == tenant_id,
                SupplierOffer.installation_id.in_(theirs),
                SupplierOffer.other_id == contractor,
                SupplierOffer.supplier.is_not(None),
            )
        )
    )
    if len(found) > 1:
        return None, "contractor_matched_twice"
    supplier = next(iter(found), None)
    if supplier is None or not visits._is_supplier(db, tenant_id, supplier):
        return None, "contractor_not_accepted"
    return supplier, ""


def project_of(
    db: Session, tenant_id: UUID, application: str, project: str | None
) -> tuple[UUID | None, str]:
    """The project here for a sender's project; a visit without one waits for
    nothing."""
    if not project:
        return None, ""
    link = contractor_port.integrator()
    found = (
        set()
        if link is None
        else link.matched_to(
            db,
            tenant_id,
            _theirs(db, tenant_id, application),
            _PROJECT_KIND,
            project,
        )
    )
    if len(found) > 1:
        return None, "project_matched_twice"
    one = next(iter(found), None)
    return (UUID(str(one)), "") if one else (None, "project_not_here")


# ------------------------------------------------------------------ restores


def _money_row(
    db: Session, tenant_id: UUID, *, lock: bool = False
) -> ContractorMoney | None:
    query = select(ContractorMoney).where(ContractorMoney.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def _database_mark(db: Session, tenant_id: UUID) -> tuple[str, bool]:
    """``(restore mark beside the database, a restore is not confirmed yet)``."""
    link = contractor_port.integrator()
    if link is None:  # nothing can say there was no restore
        return contractor_port.NO_LINK_MARK, True
    return link.restore_state(db, tenant_id)


def restored(db: Session, tenant_id: UUID) -> bool:
    """This database was restored and nobody has compared with the bank since."""
    money = _money_row(db, tenant_id)
    if money is None or money.bank_mark is None:
        return False  # nothing was ever received
    mark, stopped = _database_mark(db, tenant_id)
    return stopped or mark != money.bank_mark


def _watch_for_restores(db: Session, tenant_id: UUID) -> None:
    """The first line received takes the mark this database has now. While a
    restore of it is not confirmed it takes none, so the comparison is asked."""
    money = _money_row(db, tenant_id)
    if money is not None and money.bank_mark is not None:
        return
    money = _money_row(db, tenant_id, lock=True)
    if money is None:
        money = ContractorMoney(id=uuid4(), tenant_id=tenant_id)
        db.add(money)
    if money.bank_mark is None:
        mark, stopped = _database_mark(db, tenant_id)
        # a word no mark can be: after the restore is confirmed, the mark
        # (also an empty one) differs and the comparison is asked (D-1218)
        money.bank_mark = "unconfirmed" if stopped else mark
        db.flush()


def _sender(db: Session, tenant_id: UUID, application: str) -> Any:
    link = contractor_port.integrator()
    return None if link is None else link.source_mark(db, tenant_id, application)


def _gone(line: ContractorReceived, sender: Any) -> bool:
    """The sender was restored and has not named this line since."""
    return sender is not None and sender.mark != line.mark


def _visit_row(
    db: Session, tenant_id: UUID, line_id: UUID, *, lock: bool = False
) -> SupplierVisit | None:
    return visits._row(db, tenant_id, line_id, lock=lock)


def _bill_of(db: Session, row: SupplierVisit | None) -> SupplierBill | None:
    if row is None or row.bill_id is None:
        return None
    return db.get(SupplierBill, row.bill_id)


def _conflicting(db: Session, line: ContractorReceived) -> bool:
    """The sender holds it booked on a bill this database does not have, and we
    did not take it off that bill ourselves."""
    if not line.booked_on or line.settled_at is not None:
        return False
    if line.unbooked == line.booked_on:
        return False
    said = db.get(ContractorAnswerShare, line.id)
    # answered booked and not yet answered otherwise: we know of that bill
    if said is not None and said.bill == line.booked_on and said.state in _BOOKED:
        return False
    bill = _bill_of(db, _visit_row(db, line.tenant_id, line.id))
    return bill is None or str(bill.status) != "booked"


def _doubted(db: Session, tenant_id: UUID, application: str) -> set[str]:
    """Contractors with a line only one side has: their new visits are billed
    only when ticked."""
    sender = _sender(db, tenant_id, application)
    found: set[str] = set()
    for line in db.scalars(
        select(ContractorReceived).where(
            ContractorReceived.tenant_id == tenant_id,
            ContractorReceived.application == application,
            ContractorReceived.settled_at.is_(None),
        )
    ):
        if _gone(line, sender):
            row = _visit_row(db, tenant_id, line.id)
            if row is not None and row.bill_id is not None:
                found.add(line.contractor)
        elif _conflicting(db, line):
            found.add(line.contractor)
    return found


# ------------------------------------------------------------- taking a line


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``: kept as said. An unmatched contractor or project is
    no failure; the line waits with its reason."""
    said = record.payload
    if said.get("deleted"):
        return  # a line ends, it is not removed
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("a line names the application that sends it")
    sent = said["record"]
    tenant_id = record.tenant_id
    approved_at = _aware(datetime.fromisoformat(sent["approved_at"]))
    now = datetime.now(UTC)
    with told(db, "payables", "payables_services"):
        _watch_for_restores(db, tenant_id)
        line = db.scalar(
            select(ContractorReceived)
            .where(
                ContractorReceived.tenant_id == tenant_id,
                ContractorReceived.application == application,
                ContractorReceived.other_id == str(said["id"]),
            )
            .with_for_update()
        )
        if line is not None:
            # a draft holds this row while it reads the line: wait for it
            _visit_row(db, tenant_id, line.id, lock=True)
            if _aware(line.approved_at) != approved_at:
                line.known_at = now
        booked_on = str(sent["booked_on"]) if sent.get("booked_on") else None
        if line is not None and booked_on != line.booked_on:
            line.settled_at = line.settled_by = line.settled_why = None
        # what the sender says of its line, written whole; our own columns
        # are not named and so stay
        theirs = {
            "number": str(sent["number"])[:60],
            "visit_day": date.fromisoformat(sent["day"]),
            "contractor": str(sent["contractor"]),
            "project": str(sent["project"]) if sent.get("project") else None,
            "currency_code": str(sent["currency"]),
            "net": Decimal(str(sent["net"])),
            "approved_at": approved_at,
            "state": WorkState(sent["state"]),
            "request": int(sent.get("request") or 0),
            "tick_only": bool(sent.get("tick_only")),
            "booked_on": booked_on,
            "mark": str(said.get("restore") or ""),
        }
        if line is None:
            line = ContractorReceived(
                id=uuid4(),
                tenant_id=tenant_id,
                application=application,
                other_id=str(said["id"]),
                known_at=now,
                **theirs,
            )
            db.add(line)
        elif any(getattr(line, name) != value for name, value in theirs.items()):
            db.merge(ContractorReceived(id=line.id, tenant_id=tenant_id, **theirs))
        supplier, why = supplier_of(db, tenant_id, application, line.contractor)
        _, project_why = project_of(db, tenant_id, application, line.project)
        line.supplier = supplier
        line.waits = why or project_why or None
        db.flush()


# ------------------------------------------------- the source of the register


@dataclass(frozen=True, slots=True)
class ReceivedVisit:
    """A received line as the register reads a visit."""

    id: UUID
    number: str
    day: date
    amount: Decimal
    currency: str
    approved_at: datetime
    payee_id: UUID | None
    project_id: UUID | None
    application: str
    known_at: datetime
    #: Why it can't be billed yet, else "".
    waits: str
    #: Billed only when a person ticks it.
    tick: bool
    installer_id: UUID | None = None
    own_staff: bool = False


def received_visits(
    db: Session, tenant_id: UUID, ids: Sequence[UUID] | None = None
) -> list[ReceivedVisit]:
    """The lines that stand approved there, matched as matters stand now. One
    the sender no longer names is not among them."""
    where = [
        ContractorReceived.tenant_id == tenant_id,
        ContractorReceived.state == WorkState.APPROVED,
    ]
    if ids is not None:
        where.append(ContractorReceived.id.in_(ids))
    lines = list(
        db.scalars(
            select(ContractorReceived)
            .where(*where)
            .order_by(ContractorReceived.approved_at, ContractorReceived.number)
        )
    )
    if not lines:
        return []
    held = restored(db, tenant_id)
    money = _money_row(db, tenant_id)
    compared = None if money is None else money.bank_compared_at
    senders: dict[str, Any] = {}
    doubts: dict[str, set[str]] = {}
    found = []
    for line in lines:
        application = line.application
        if application not in senders:
            senders[application] = _sender(db, tenant_id, application)
            doubts[application] = _doubted(db, tenant_id, application)
        sender = senders[application]
        if _gone(line, sender):
            continue
        supplier, why = supplier_of(db, tenant_id, application, line.contractor)
        project, project_why = project_of(db, tenant_id, application, line.project)
        confirmed = None if sender is None else sender.confirmed_at
        # their restore waits for a person: what came before it is in doubt too
        waiting = sender is not None and sender.stopped_at is not None
        approved_at = _aware(line.approved_at)
        tick = (
            line.tick_only
            or held
            or waiting
            or line.contractor in doubts[application]
            or any(
                at is not None and approved_at < _aware(at)
                for at in (confirmed, compared)
            )
        )
        found.append(
            ReceivedVisit(
                id=line.id,
                number=line.number,
                day=line.visit_day,
                amount=line.net,
                currency=line.currency_code,
                approved_at=approved_at,
                payee_id=supplier,
                project_id=project,
                application=application,
                known_at=_aware(line.known_at),
                waits=why or project_why,
                tick=tick,
            )
        )
    return found


class Sources:
    """This application's own visits and the received ones, as one source: an
    application with both has both."""

    def __init__(self, own: Any) -> None:
        self.own = own

    def approved(
        self, db: Session, tenant_id: UUID, ids: Sequence[UUID] | None = None
    ) -> list[Any]:
        found = [] if self.own is None else list(self.own.approved(db, tenant_id, ids))
        return found + received_visits(db, tenant_id, ids)


def any_received(db: Session, tenant_id: UUID) -> bool:
    return (
        db.scalar(
            select(ContractorReceived.id)
            .where(ContractorReceived.tenant_id == tenant_id)
            .limit(1)
        )
        is not None
    )


# --------------------------------------------------------------- the answers


def _owed_on(db: Session, tenant_id: UUID, bill_id: UUID) -> list[PaymentObligation]:
    return list(
        db.scalars(
            select(PaymentObligation)
            .join(SupplierInvoice, SupplierInvoice.id == PaymentObligation.invoice_id)
            .where(
                PaymentObligation.tenant_id == tenant_id,
                SupplierInvoice.procurement_ref == f"supplier_bill:{bill_id}",
            )
        )
    )


def _paid(db: Session, tenant_id: UUID, bill_id: UUID) -> bool:
    """Nothing is left to pay and money did go: a bill only credited is booked,
    not paid."""
    due = _owed_on(db, tenant_id, bill_id)
    if not due or any(x.outstanding_amount > 0 for x in due):
        return False
    return _moved(db, tenant_id, bill_id)


def _moved(db: Session, tenant_id: UUID, bill_id: UUID) -> bool:
    """A recorded payment or an applied advance stands on it. Their invoice in
    place of our sheet is paid off by the sheet's credit, so what was paid on the
    sheet counts too (D-1394)."""
    due = _owed_on(db, tenant_id, bill_id)
    ids = [x.id for x in due]
    said = visits.note_of(db, tenant_id, bill_id)
    if said is not None and said.difference_of is not None:
        ids += [x.id for x in _owed_on(db, tenant_id, said.difference_of)]
    money = db.scalar(
        select(SupplierPaymentAllocation.id)
        .join(
            SupplierPayment, SupplierPayment.id == SupplierPaymentAllocation.payment_id
        )
        .where(
            SupplierPaymentAllocation.tenant_id == tenant_id,
            SupplierPaymentAllocation.obligation_id.in_(ids),
            SupplierPayment.status == SupplierPaymentStatus.RECORDED,
        )
        .limit(1)
    )
    ahead = db.scalar(
        select(SupplierAdvanceUse.id)
        .where(
            SupplierAdvanceUse.tenant_id == tenant_id,
            SupplierAdvanceUse.obligation.in_([str(x) for x in ids]),
            SupplierAdvanceUse.status == "applied",
        )
        .limit(1)
    )
    return money is not None or ahead is not None


def _release_untouched(
    db: Session, tenant_id: UUID, lines: Sequence[ContractorReceived]
) -> None:
    """A visit that is asked back, ended or approved anew comes off our own
    untouched draft. A draft a person changed stays: its booking is refused.
    A line the sender no longer names never counts as asked back."""
    road = visits.BilledRoad()
    for line in lines:
        if _gone(line, _sender(db, tenant_id, line.application)):
            continue
        row = _visit_row(db, tenant_id, line.id)
        bill = _bill_of(db, row)
        if row is None or bill is None or str(bill.status) != "draft":
            continue
        if line.state == WorkState.APPROVED and (
            _aware(line.approved_at) == _aware(row.approved_at)
            and line.net == row.approved
        ):
            continue
        if road.why_held(db, tenant_id, line.id):
            continue
        road.release(db, tenant_id, line.id)


_TODO: Final[Mapping[str, str]] = {
    "contractor_not_accepted": (
        "Accept the contractor under Suppliers from another system."
    ),
    "contractor_matched_twice": (
        "Two connections match this contractor to different suppliers: undo the "
        "wrong match."
    ),
    "project_not_here": "Accept the project under Projects from another system.",
    "project_matched_twice": (
        "Two connections match this project to different projects: undo the "
        "wrong match."
    ),
    "billing_off": "Billing contractors' approved visits is switched off.",
    "compare_first": (
        "Asked back, but this database was restored: compare with the bank first."
    ),
    "booked_there": (
        "They say this is booked on bill {bill}; there is no such booked bill "
        "here. Compare with the bank; bill it ticked if unpaid, or Dealt with."
    ),
    "not_named": (
        "The other application no longer names this visit. Check what was paid, "
        "then Dealt with."
    ),
}


def _judged(
    db: Session,
    line: ContractorReceived,
    bill: SupplierBill | None,
    *,
    held: bool,
    gone: bool,
    billing: bool,
) -> tuple[str, str, str | None]:
    """``(state, why, bill number)`` from what stands now."""
    if bill is not None:
        if str(bill.status) != "booked":
            return "on_bill", "", bill.number
        if _paid(db, line.tenant_id, bill.id):
            return "paid", "", bill.number
        moved = _moved(db, line.tenant_id, bill.id)
        return ("part_paid" if moved else "booked"), "", bill.number
    if line.state == WorkState.ENDED:
        return "released", "", None
    conflict = bool(line.conflict)
    if line.state == WorkState.ASKED_BACK:
        why = (
            "not_named"
            if gone
            else "compare_first"
            if held
            else "booked_there"
            if conflict
            else ""
        )
        return ("refused" if why else "released"), why, None
    why = (
        "not_named"
        if gone
        else "booked_there"
        if conflict
        else line.waits or ("" if billing else "billing_off")
    )
    return ("refused" if why else "taken"), why, None


def _ended_said(application: str, number: str, bill: str) -> str:
    """The sender ended a visit this application holds on a bill: only they can
    say whether they billed it themselves (D-1215)."""
    return (
        f"{application} ended visit {number} on bill {bill} and may have billed it "
        "itself. Ask them: if they did not, they press Leave it billed there on "
        f"that visit; if they did, reverse bill {bill} here."
    )


def _what_to_do(
    line: ContractorReceived, state: str, why: str, bill: SupplierBill | None
) -> str | None:
    ours = state in ("booked", "part_paid")
    if line.state == WorkState.ENDED and bill is not None and ours:
        return _ended_said(line.application, line.number, bill.number)
    if line.state == WorkState.ASKED_BACK and bill is not None:
        if state in _BOOKED:
            return (
                f"Asked back, already booked on bill {bill.number}: whoever may "
                f"reverse bills reverses {bill.number}, or it is left approved there."
            )
        back = "sends it back, then " if str(bill.status) == "waiting" else ""
        return (
            f"Asked back, on bill {bill.number} which a person changed: whoever "
            f"handles it {back}takes the visit off."
        )
    if why in ("booked_there", "not_named") and line.settled_at is not None:
        return None
    said = _TODO.get(why)
    return None if said is None else said.format(bill=line.booked_on or "")


def _write_answer(
    db: Session,
    line: ContractorReceived,
    state: str,
    why: str,
    number: str | None,
) -> None:
    share = db.get(ContractorAnswerShare, line.id)
    reversed_bill = line.unbooked if line.unbooked != number else None
    answered = {
        "application": line.application,
        "work": line.other_id,
        "number": line.number,
        "approved_at": _aware(line.approved_at),
        "request": line.request,
        "state": state,
        "why": why or None,
        "bill": number,
        "reversed_bill": reversed_bill,
    }
    now = ContractorAnswerShare(id=line.id, tenant_id=line.tenant_id, **answered)
    if share is None:
        db.add(now)
        return
    for name, value in answered.items():
        held = getattr(share, name)
        if isinstance(value, datetime) and held is not None:
            held = _aware(held)
        if held != value:
            db.merge(now)  # a row that is the same keeps its version
            return


def answer(db: Session, tenant_id: UUID) -> int:
    """Bring every answer up to what stands. Said again, nothing is written."""
    lines = list(
        db.scalars(
            select(ContractorReceived)
            .where(ContractorReceived.tenant_id == tenant_id)
            .order_by(ContractorReceived.application, ContractorReceived.other_id)
            .with_for_update()
        )
    )
    if not lines:
        return 0
    _release_untouched(db, tenant_id, lines)
    held = restored(db, tenant_id)
    billing = visits.billing_on(db, tenant_id)
    senders: dict[str, Any] = {}
    for line in lines:
        if line.application not in senders:
            senders[line.application] = _sender(db, tenant_id, line.application)
        gone = _gone(line, senders[line.application])
        # the visit row is held, so no draft takes it while "released" is said
        row = _visit_row(db, tenant_id, line.id, lock=True)
        bill = _bill_of(db, row)
        share = db.get(ContractorAnswerShare, line.id)
        supplier, why = supplier_of(db, tenant_id, line.application, line.contractor)
        _, project_why = project_of(db, tenant_id, line.application, line.project)
        # did we take it off a booked bill ourselves?
        if (
            share is not None
            and share.state in _BOOKED
            and share.bill
            and (bill is None or bill.number != share.bill)
        ):
            line.unbooked = share.bill
        waits = why or project_why or None
        conflict = _conflicting(db, line)
        now = {"supplier": supplier, "waits": waits, "gone": gone}
        now["conflict"] = conflict
        write_fields(
            ContractorReceived,
            line,
            {k: v for k, v in now.items() if getattr(line, k) != v},
        )
        state, reason, number = _judged(
            db, line, bill, held=held, gone=gone, billing=billing
        )
        todo = _what_to_do(line, state, reason, bill)
        if line.todo != todo:
            line.todo = todo
        _write_answer(db, line, state, reason, number)
    db.flush()
    return len(lines)


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    with told(db, "payables", "payables_services"):
        count = answer(db, scope.tenant_id)
    return outcome(counters={"received_visits": count})


# ----------------------------------------------- no money goes meanwhile


_RESTORED_SAID: Final = (
    "This database was restored: compare the bank with the visit bills, then "
    "press Compared with the bank"
)


def _bills_paid_by(db: Session, tenant_id: UUID, payment_id: UUID) -> list[UUID]:
    """The supplier bills this payment pays."""
    refs = db.scalars(
        select(SupplierInvoice.procurement_ref)
        .join(PaymentObligation, PaymentObligation.invoice_id == SupplierInvoice.id)
        .join(
            SupplierPaymentAllocation,
            SupplierPaymentAllocation.obligation_id == PaymentObligation.id,
        )
        .where(
            SupplierPaymentAllocation.tenant_id == tenant_id,
            SupplierPaymentAllocation.payment_id == payment_id,
        )
    )
    return [
        UUID(ref.removeprefix("supplier_bill:"))
        for ref in refs
        if str(ref or "").startswith("supplier_bill:")
    ]


def _paid_there(db: Session, tenant_id: UUID, bills: list[UUID]) -> str:
    """Our own visit on one of these bills that the finance application says it
    has paid (D-1214): paying it here would pay it twice."""
    if not bills:
        return ""
    found = db.execute(
        select(SupplierVisit, SupplierBill, ContractorWork)
        .join(SupplierBill, SupplierBill.id == SupplierVisit.bill_id)
        .join(
            ContractorWork,
            and_(
                ContractorWork.tenant_id == SupplierVisit.tenant_id,
                ContractorWork.visit_id == SupplierVisit.visit_id,
            ),
        )
        .where(
            SupplierVisit.tenant_id == tenant_id,
            SupplierBill.id.in_(bills),
            ContractorWork.answer.in_(("part_paid", "paid")),
        )
    )
    for visit, bill, line in found:
        # whichever approval it paid: approved anew is still the same visit
        part = " in part" if line.answer == "part_paid" else ""
        return (
            f"{line.application} says it paid visit {visit.visit_number}{part} on "
            f"bill {line.booked_on}: reverse {bill.number} here"
        )
    return ""


def _visits_paid_by(
    db: Session, tenant_id: UUID, bills: list[UUID]
) -> list[tuple[SupplierVisit, SupplierBill]]:
    """The received visits on these bills."""
    if not bills:
        return []
    rows = db.execute(
        select(SupplierVisit, SupplierBill)
        .join(SupplierBill, SupplierBill.id == SupplierVisit.bill_id)
        .where(
            SupplierVisit.tenant_id == tenant_id,
            SupplierVisit.application.is_not(None),
            SupplierBill.id.in_(bills),
        )
    )
    return [(row[0], row[1]) for row in rows]


def _received_invoice(db: Session, tenant_id: UUID, bills: list[UUID]) -> bool:
    """One of these bills is a contractor's invoice another application sent."""
    if not bills:
        return False
    return (
        db.scalar(
            select(InvoiceOffer.id)
            .where(InvoiceOffer.tenant_id == tenant_id, InvoiceOffer.bill_id.in_(bills))
            .limit(1)
        )
        is not None
    )


def _refused_there(db: Session, tenant_id: UUID, column: Any, made: list[UUID]) -> str:
    """A sent invoice something here was made of, and that its sender has since
    refused by hand (D-1481): named, and nothing of it is paid."""
    offer = db.scalar(
        select(InvoiceOffer)
        .where(
            InvoiceOffer.tenant_id == tenant_id,
            column.in_(made),
            InvoiceOffer.waits == REFUSED_THERE,
        )
        .limit(1)
    )
    if offer is None:
        return ""
    return (
        f"{offer.application} now says it refused invoice {offer.their_number}: "
        "compare with the bank before anything of it is paid"
    )


def payment_held(db: Session, tenant_id: UUID, payment_id: UUID) -> str:
    """Why money of this payment may not be approved or sent now, else "". The
    match to the supplier is asked again here."""
    bills = _bills_paid_by(db, tenant_id, payment_id)
    if bills and (why := _refused_there(db, tenant_id, InvoiceOffer.bill_id, bills)):
        return why
    if why := _paid_there(db, tenant_id, bills):
        return why
    paid = _visits_paid_by(db, tenant_id, bills)
    if not paid:
        held = _received_invoice(db, tenant_id, bills) and restored(db, tenant_id)
        return _RESTORED_SAID if held else ""
    if restored(db, tenant_id):
        return _RESTORED_SAID
    for row, bill in paid:
        line = db.get(ContractorReceived, row.visit_id)
        if line is None:
            continue
        # ended there while on a bill here: it was not released by us, and may
        # be billed there again
        if line.state == WorkState.ENDED:
            return _ended_said(line.application, line.number, bill.number)
        supplier, _ = supplier_of(db, tenant_id, line.application, line.contractor)
        if supplier != bill.supplier:
            return (
                f"Visit {row.visit_number} on bill {bill.number} is now matched to "
                "another company, or to none: put the match right first"
            )
    return ""


def _advance_held(db: Session, tenant_id: UUID, supplier: UUID) -> str:
    """Money paid ahead to a contractor whose visits are received."""
    received = db.scalar(
        select(ContractorReceived.id)
        .where(
            ContractorReceived.tenant_id == tenant_id,
            ContractorReceived.supplier == supplier,
        )
        .limit(1)
    )
    if received is not None and restored(db, tenant_id):
        return _RESTORED_SAID
    return ""


@event.listens_for(Session, "before_flush")
def _waits_for_a_person(
    session: Session, flush_context: object, instances: object
) -> None:
    """On every road: a payment is approved, or an advance paid, only where
    nothing above holds it. A bank's word that a line was paid is a fact and is
    recorded."""
    moved: list[Any] = []
    for row in [*session.new, *session.dirty]:
        if isinstance(row, SupplierPayment | SupplierAdvance):
            history = inspect(row).attrs.status.history
            if history.has_changes():
                moved.append(row)
    if not moved:
        return
    with session.no_autoflush:
        for row in moved:
            if isinstance(row, SupplierPayment):
                if row.status != SupplierPaymentStatus.APPROVED:
                    continue
                why = payment_held(session, row.tenant_id, row.id)
            else:
                if str(row.status) != "paid":
                    continue
                why = _refused_there(
                    session, row.tenant_id, InvoiceOffer.advance_id, [row.id]
                ) or _advance_held(session, row.tenant_id, row.supplier)
            if why:
                raise ConflictError(why)


# --------------------------------------------------------- a person's presses


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"payables.received.{name}", said)


_NOTHING_TO_COMPARE: Final = _words("nothing", "Nothing waits to be compared")
_CONFIRM_FIRST: Final = _words(
    "confirm_first",
    "Confirm the restore on the offered data page first, then compare",
)
_NO_LINK: Final = _words(
    "no_link", "The link to the other application isn't there, so it can't be compared"
)
_NOTHING_OPEN: Final = _words("not_open", "Nothing is open to deal with on this line")
_REASON: Final = _words("reason", "Say how it was dealt with")


def compared(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """ "Compared with the bank". What is approved before now is ticked."""
    money = _money_row(ctx.db, ctx.tenant_id, lock=True)
    if money is None or money.bank_mark is None:
        raise ActionRefused(_NOTHING_TO_COMPARE)
    mark, stopped = _database_mark(ctx.db, ctx.tenant_id)
    if mark == contractor_port.NO_LINK_MARK:
        raise ActionRefused(_NO_LINK)
    if stopped:
        raise ActionRefused(_CONFIRM_FIRST)
    if mark == money.bank_mark:
        raise ActionRefused(_NOTHING_TO_COMPARE)
    money.bank_mark = mark
    money.bank_compared_at, money.bank_compared_by = ctx.now, ctx.actor.id
    ctx.db.flush()


def dealt_with(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A line only one side has: a person says what became of it."""
    line = ctx.db.get(ContractorReceived, record_id, with_for_update=True)
    if (
        line is None
        or line.tenant_id != ctx.tenant_id
        or line.settled_at is not None
        or not (line.gone or line.conflict)
    ):
        raise ActionRefused(_NOTHING_OPEN)
    why = str(values.get("how") or "").strip()
    if not why:
        raise ActionRefused(_REASON)
    line.settled_at, line.settled_by = ctx.now, ctx.actor.id
    line.settled_why = why[:300]
    line.conflict = False
    ctx.db.flush()


COMPARED: Final = action(
    "compared",
    _words("compared", "Compared with the bank"),
    COMPARE,
    compared,
    refusals=(_NOTHING_TO_COMPARE, _CONFIRM_FIRST, _NO_LINK),
    confirm=_words(
        "compared_confirm",
        "Have you compared the bank statement with the visit bills that show as "
        "not paid? Visit money can be paid again after this.",
    ),
)
DEALT_WITH: Final = action(
    "dealt_with",
    _words("dealt_with", "Dealt with"),
    COMPARE,
    dealt_with,
    ask=(
        ActionField(
            "how",
            _words("how", "What became of it"),
            required=True,
            max_length=300,
        ),
    ),
    applies_to=lambda row: bool(row.get("gone") or row.get("conflict")),
    unavailable=_NOTHING_OPEN,
    refusals=(_NOTHING_OPEN, _REASON),
)


# ---------------------------------------------------------- the published list


def _said(row: Any) -> Mapping[str, Any]:
    said = {name: getattr(row, name) for name in _FIELDS}
    said["approved_at"] = _aware(row.approved_at).isoformat()
    return said


def _rows_for(db: Any, principal: Any) -> Any:
    """Only the application that sent a line reads its answer."""
    return ContractorAnswerShare.application == principal.application


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=ContractorAnswerShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,
    rows_for=_rows_for,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


__all__ = [
    "COMPARE",
    "COMPARED",
    "DEALT_WITH",
    "DECLARATION",
    "READ_SCOPE",
    "RESOURCE",
    "ReceivedVisit",
    "Sources",
    "answer",
    "any_received",
    "job",
    "payment_held",
    "project_of",
    "received_visits",
    "restored",
    "router",
    "supplier_of",
    "take",
]

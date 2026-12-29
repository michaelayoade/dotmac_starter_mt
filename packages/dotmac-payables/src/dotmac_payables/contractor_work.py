"""Contractors paid by the finance application: what this application tells it.

While supplier money leaves from another application, the approval of a
contractor's visit writes one line in the same save, and that application reads
the lines through the integrator. From then on nothing takes the approval back
here alone: it is asked back and waits for their answer, however long. Silence is
never a release. Their answers are read by ``contractor_answers``; the switch
is offered only for an application whose answers have been read.

Nothing is booked, approved or paid by a job; the job only says a fact that was
not said. A message carries no customer, address, phone, notes or person's name.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.command_guard import told
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.record_kind import action
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import event, inspect, or_, select
from sqlalchemy.orm import Session

from dotmac_payables import contractor_port, supplier_port, visits
from dotmac_payables.contracts import ObligationStatus, SupplierPaymentStatus
from dotmac_payables.models import (
    ContractorFormerRecipient,
    ContractorWorkShare,
    PaymentObligation,
    SupplierPayment,
)
from dotmac_payables.records import (
    AfterRelease,
    ContractorMoney,
    ContractorWork,
    SupplierAdvance,
    SupplierBill,
    SupplierOffer,
    SupplierTerms,
    SupplierVisit,
    WorkState,
    advance_left,
)

#: ``applications(db, tenant_id) -> set[str]``: the applications whose answers
#: are received here. Nothing composes it until the answers are built.
ANSWERS_POINT: Final = "payables.contractor_answers"
RESOURCE: Final = "contractor_work"
READ_SCOPE: Final = "payables.contractor_work.share"
SWITCH: Final = "payables.contractor_work.switch"
_FIELDS: Final = (
    "number",
    "day",
    "contractor",
    "project",
    "currency",
    "net",
    "approved_at",
    "state",
    "request",
    "tick_only",
    "booked_on",
)


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"payables.contractor_work.{name}", said)


_NO_ANSWERS: Final = _words(
    "no_answers",
    "This application can't receive finance's answers yet, so supplier money "
    "can't leave from there",
)
_PROJECTS_BACK: Final = (
    "Projects from {name} are matched here. Projects go one way, from here to "
    "{name}: undo those matches first"
)
_RETURNING: Final = "Supplier money comes back here"
_NOT_APPROVED: Final = "Its amount no longer stands approved here"
_NOT_RETURNING: Final = _words("not_returning", "Nothing is coming back here")
_COMPARE_AND_SAY: Final = _words(
    "compare_and_say", "Compare with the bank first, tick that, and say why"
)
_STILL_ANSWERS: Final = _words(
    "still_answers",
    "Its answers are still read: switch off that connection first, or wait",
)
_SAY_NOT_BILLED: Final = _words(
    "say_not_billed", "Tick that it was not billed or paid here, and say why"
)
_NOT_ENDED: Final = _words("not_ended", "It has not ended here")
_APPROVE_AGAIN: Final = (
    "Its amount is not approved: approve it again once it is released"
)
_ALREADY: Final = _words("already", "Supplier money already leaves from there")
_HERE: Final = _words("here", "Supplier money already leaves from here")
_SUPPLIERS_BACK: Final = (
    "Suppliers from {name} are matched here. Suppliers go one way, from here to "
    "{name}: undo those matches first"
)
_INVOICES_THERE: Final = (
    "Contractors' invoices still with {name}: {numbers}. Ask them to refuse or "
    "book them."
)
_AHEAD: Final = (
    "Advances paid in {name} and not yet taken off a bill: {numbers}. Take each "
    "off a bill there, or have it given back"
)
_OPEN: Final = "Finish these here first: {what}"
_UNNAMED: Final = (
    "No company is named for the approved amounts of: {numbers}. Make the "
    "contractor a supplier, or take the amount back and approve it again"
)
_ELSEWHERE: Final = (
    "Supplier money leaves from {name}: this is booked and paid there, not here"
)


_FIRST_WAIT: Final = timedelta(minutes=5)
_LONGEST_WAIT: Final = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class KeptPress:
    """A press a person made, waiting for the job."""

    visit_id: UUID
    press: str
    why: str
    asked_by: UUID | None
    asked_at: datetime
    approved_at: datetime
    asked: int


class WorkRoad(visits.BilledRoad):
    """``work_orders.billed``, with what another application has."""

    def stands(self, db: Session, tenant_id: UUID, visit_id: UUID) -> bool:
        # held first: the job can't write this visit's line while we look
        switch(db, tenant_id, lock="update")
        if open_in_finance(db, tenant_id, visit_id):
            return True
        return super().stands(db, tenant_id, visit_id)

    def release(self, db: Session, tenant_id: UUID, visit_id: UUID) -> None:
        switch(db, tenant_id, lock="update")
        if name := open_in_finance(db, tenant_id, visit_id):
            raise ConflictError(
                f"It was sent to {name}: it comes back only when they release it. "
                "Ask it back."
            )
        _pressed_again(db, tenant_id, visit_id)
        super().release(db, tenant_id, visit_id)

    def elsewhere(self, db: Session, tenant_id: UUID) -> str:
        return visits.money_away(db, tenant_id)

    def approved(self, db: Session, tenant_id: UUID, visit: Any) -> None:
        approved(db, tenant_id, visit)

    def sent(self, db: Session, tenant_id: UUID, visit_id: UUID) -> str:
        return open_in_finance(db, tenant_id, visit_id)

    def waiting(self, db: Session, tenant_id: UUID, visit_id: UUID) -> str:
        return waiting_for(db, tenant_id, visit_id)

    def ask_back(
        self,
        db: Session,
        tenant_id: UUID,
        visit_id: UUID,
        press: str,
        why: str,
        by: UUID,
        now: datetime,
    ) -> None:
        ask_back(db, tenant_id, visit_id, press, why, by, now)

    def leave(self, db: Session, tenant_id: UUID, visit_id: UUID) -> None:
        leave(db, tenant_id, visit_id)

    def kept(self, db: Session, tenant_id: UUID, visit_id: UUID) -> bool:
        row = line(db, tenant_id, visit_id)
        return row is not None and (
            row.state == WorkState.ASKED_BACK or bool(row.press_again)
        )

    def to_finish(
        self, db: Session, tenant_id: UUID, now: datetime, limit: int
    ) -> list[KeptPress]:
        """Released, with a press a person made, and due for a try."""
        rows = db.scalars(
            select(ContractorWork)
            .where(
                ContractorWork.tenant_id == tenant_id,
                ContractorWork.state == WorkState.ENDED,
                ContractorWork.press_again.is_(True),
                ContractorWork.press.is_not(None),
            )
            .order_by(ContractorWork.asked_at, ContractorWork.number)
        )
        return [
            KeptPress(
                row.visit_id,
                str(row.press),
                row.why or "",
                row.asked_by,
                row.asked_at,
                row.approved_at,
                row.asked or 0,
            )
            for row in rows
            if (row.press_tries or 0) < limit
            and (row.press_after is None or _aware(row.press_after) <= now)
        ]

    def finished(self, db: Session, tenant_id: UUID, visit_id: UUID) -> None:
        _pressed_again(db, tenant_id, visit_id)

    def finishing_failed(
        self,
        db: Session,
        tenant_id: UUID,
        visit_id: UUID,
        why: str,
        now: datetime,
        limit: int,
        for_good: bool,
    ) -> None:
        with told(db, "payables", "payables_services"):
            row = line(db, tenant_id, visit_id, lock=True)
            if row is None or not row.press_again:
                return
            row.press_tries = limit if for_good else (row.press_tries or 0) + 1
            row.press_failed = why[:500]
            # the power is bounded: a high number of tries is a setting
            doubled = 2 ** min(row.press_tries - 1, 10)
            wait = min(_FIRST_WAIT * doubled, _LONGEST_WAIT)
            used_up = row.press_tries >= limit
            row.press_after = None if used_up else now + wait
            row.after_release = (
                AfterRelease.NOT_FINISHED if used_up else AfterRelease.BEING_FINISHED
            )
            db.flush()

    def asking(self, db: Session, tenant_id: UUID) -> bool:
        """Something is asked back or waits to be pressed again, also after the
        money came back."""
        return (
            db.scalar(
                select(ContractorWork.id)
                .where(
                    ContractorWork.tenant_id == tenant_id,
                    or_(
                        ContractorWork.state == WorkState.ASKED_BACK,
                        ContractorWork.press_again.is_(True),
                    ),
                )
                .limit(1)
            )
            is not None
        )


def stands_there(row: ContractorWork) -> None:
    """A line that ended is approved there again, so it is billed there: nobody
    asks any more and no press waits."""
    row.state = WorkState.APPROVED
    row.rest_here = False
    row.press = None
    row.press_again = False
    _no_tries(row)
    row.asked_at = row.asked_by = row.why = None


def _pressed_again(db: Session, tenant_id: UUID, visit_id: UUID) -> None:
    """The press that asked is being made now: it leaves the list."""
    row = line(db, tenant_id, visit_id)
    if row is not None and row.press_again:
        with told(db, "payables", "payables_services"):
            row.press_again = False
            _no_tries(row)
            db.flush()


def _no_tries(row: ContractorWork) -> None:
    row.press_tries = row.press_after = row.press_failed = None
    row.after_release = None


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def switch(db: Session, tenant_id: UUID, *, lock: str = "") -> ContractorMoney | None:
    """``lock``: "share" for who writes a line, "update" for a switch press, so
    that no approval slips between a press's look and what it decides."""
    query = select(ContractorMoney).where(ContractorMoney.tenant_id == tenant_id)
    if lock:
        query = query.with_for_update(read=lock == "share").execution_options(
            populate_existing=True
        )
    return db.scalar(query)


def line(
    db: Session, tenant_id: UUID, visit_id: UUID, *, lock: bool = False
) -> ContractorWork | None:
    query = select(ContractorWork).where(
        ContractorWork.tenant_id == tenant_id, ContractorWork.visit_id == visit_id
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


def moved_on(db: Session, shared: Any, application: str) -> None:
    """Keep the application a published record was sent to before, in the save
    that names another one."""
    before = shared.application
    if not before or before == application:
        return
    kept = db.scalar(
        select(ContractorFormerRecipient.id).where(
            ContractorFormerRecipient.tenant_id == shared.tenant_id,
            ContractorFormerRecipient.record_id == shared.id,
            ContractorFormerRecipient.application == before,
        )
    )
    if kept is None:
        db.add(
            ContractorFormerRecipient(
                tenant_id=shared.tenant_id, record_id=shared.id, application=before
            )
        )


def once_sent_here(model: Any, principal: Any) -> Any:
    """The ids of ``model`` records the caller was sent and another application
    is sent now. One that came back to the caller is not among them."""
    return select(ContractorFormerRecipient.record_id).where(
        ContractorFormerRecipient.tenant_id == principal.tenant_id,
        ContractorFormerRecipient.application == principal.application,
        ContractorFormerRecipient.record_id.in_(
            select(model.id).where(
                model.tenant_id == principal.tenant_id,
                model.application != principal.application,
            )
        ),
    )


def _publish(db: Session, row: ContractorWork) -> None:
    """The list another application reads follows the line. An unchanged value
    is not written, so the version stays."""
    shared = db.get(ContractorWorkShare, row.id)
    if shared is not None:
        moved_on(db, shared, row.application)
    said = {
        "application": row.application,
        "number": row.number,
        "day": row.visit_day,
        "contractor": row.terms_id,
        "project": row.project_id,
        "currency_code": row.currency_code,
        "net": row.net,
        "approved_at": row.approved_at,
        "state": str(WorkState.ENDED if row.rest_here else row.state),
        "request": row.asked or 0,
        "tick_only": bool(row.tick_only),
        "booked_on": row.booked_on,
    }
    now = ContractorWorkShare(id=row.id, tenant_id=row.tenant_id, **said)
    if shared is None:
        db.add(now)
    else:
        for name, value in said.items():
            held = getattr(shared, name)
            if isinstance(value, datetime) and held is not None:
                held, value = _aware(held), _aware(value)
            if held != value:
                db.merge(now)  # a row that is the same keeps its version
                break
    db.flush()


def _terms(db: Session, tenant_id: UUID, supplier: UUID) -> UUID | None:
    return db.scalar(
        select(SupplierTerms.id).where(
            SupplierTerms.tenant_id == tenant_id, SupplierTerms.supplier == supplier
        )
    )


def _write(
    db: Session,
    tenant_id: UUID,
    visit: Any,
    supplier: UUID,
    terms_id: UUID,
    application: str,
    *,
    tick_only: bool,
) -> None:
    row = line(db, tenant_id, visit.id, lock=True)
    if row is None:
        row = ContractorWork(
            id=uuid4(), tenant_id=tenant_id, visit_id=visit.id, asked=0
        )
        db.add(row)
    elif row.state != WorkState.ENDED:
        if _aware(row.approved_at) == _aware(visit.approved_at):
            return  # this approval is said already
        raise ConflictError(f"It is still with {row.application}: ask it back first.")
    row.number = visit.number
    row.application = application
    row.supplier, row.terms_id = supplier, terms_id
    row.visit_day = visit.day
    row.project_id = visit.project_id
    row.currency_code = visit.currency
    row.net = visit.amount
    row.approved_at = visit.approved_at
    row.state = WorkState.APPROVED
    row.rest_here = False
    # once a visit may have been paid it stays one a person ticks
    billed_by_hand = db.scalar(
        select(SupplierVisit.by_hand).where(
            SupplierVisit.tenant_id == tenant_id, SupplierVisit.visit_id == visit.id
        )
    )
    row.tick_only = tick_only or bool(row.tick_only) or bool(billed_by_hand)
    row.press_again = False
    _no_tries(row)
    row.asked_at = row.asked_by = row.why = row.press = None
    row.answer = row.booked_on = None
    db.flush()
    _publish(db, row)


def _sends_to(
    db: Session, tenant_id: UUID, *, lock: str = ""
) -> ContractorMoney | None:
    """The switch, while new approvals are sent."""
    found = switch(db, tenant_id, lock=lock)
    if found is None or not found.application or found.returning_since:
        return None
    return found


def approved(db: Session, tenant_id: UUID, visit: Any) -> None:
    """In the save that approves the amount. Refused where nobody can be named:
    an unnamed contractor never leaves."""
    on = _sends_to(db, tenant_id, lock="share")
    if on is None or visit.own_staff or visit.amount <= 0:
        return
    if visit.payee_id is None:
        choice = visits.candidates(db, tenant_id, visit.installer_id, visit.day)
        raise ConflictError(
            "Say which company is paid."
            if len(choice) > 1
            else "Make the contractor a supplier first."
        )
    held = db.scalar(
        select(SupplierVisit)
        .where(SupplierVisit.tenant_id == tenant_id, SupplierVisit.visit_id == visit.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if held is not None and held.bill_id is not None:
        raise ConflictError("It is on a bill here: take it off that bill first.")
    terms_id = _terms(db, tenant_id, visit.payee_id)
    if terms_id is None:
        raise ConflictError("Make the contractor a supplier first.")
    with told(db, "payables", "payables_services"):
        _write(
            db,
            tenant_id,
            visit,
            visit.payee_id,
            terms_id,
            str(on.application),
            tick_only=False,
        )


def open_in_finance(db: Session, tenant_id: UUID, visit_id: UUID) -> str:
    """The application that has this visit and has not released it, else ""."""
    row = line(db, tenant_id, visit_id)
    if row is None or row.state == WorkState.ENDED:
        return ""
    return str(row.application)


def waiting_for(db: Session, tenant_id: UUID, visit_id: UUID) -> str:
    """The sentence of a visit asked back and not yet answered, else ""."""
    row = line(db, tenant_id, visit_id)
    if row is None or row.state != WorkState.ASKED_BACK or row.asked_at is None:
        return ""
    since = f"{company_day(db, tenant_id, row.asked_at):%Y-%m-%d}"
    if row.booked_on:
        return (
            f"Asked back on {since}. It is on booked bill {row.booked_on} in "
            f"{row.application}: leave it approved, or wait until that bill is "
            "reversed."
        )
    return f"Asked back from {row.application} on {since}: waiting for their answer."


def ask_back(
    db: Session,
    tenant_id: UUID,
    visit_id: UUID,
    press: str,
    why: str,
    by: UUID | None,
    now: datetime,
) -> None:
    """Saying it again changes nothing."""
    with told(db, "payables", "payables_services"):
        row = line(db, tenant_id, visit_id, lock=True)
        if row is None or row.state != WorkState.APPROVED:
            if row is not None and row.state == WorkState.ASKED_BACK:
                if (press or None) != row.press:
                    raise ConflictError(waiting_for(db, tenant_id, visit_id))
                return
            raise ConflictError("The finance application does not have this visit.")
        row.state = WorkState.ASKED_BACK
        row.asked = (row.asked or 0) + 1
        row.asked_at, row.asked_by = now, by
        row.why, row.press = why.strip()[:500], press or None
        db.flush()
        _publish(db, row)


def leave(db: Session, tenant_id: UUID, visit_id: UUID) -> None:
    """ "Leave it approved": the asking ends, a release still on its way too."""
    with told(db, "payables", "payables_services"):
        found = switch(db, tenant_id, lock="share")
        if found is not None and found.returning_since:
            raise ConflictError("Supplier money is coming back here: it stays asked.")
        row = line(db, tenant_id, visit_id, lock=True)
        if row is not None and row.press_again:
            # released and not pressed: it goes to finance again
            if found is None or not found.application:
                row.press_again = False
                _no_tries(row)
                db.flush()
                return
            if not _stands_approved(db, tenant_id, row):
                raise ConflictError(_APPROVE_AGAIN)
            row.asked = (row.asked or 0) + 1
            row.answer = None
        elif row is None or row.state != WorkState.ASKED_BACK:
            raise ConflictError("It was not asked back.")
        elif (
            row.answer != "paid"
            and not row.rest_here  # it never ends by itself: the asking must
            and not _stands_approved(db, tenant_id, row)
        ):
            raise ConflictError(_APPROVE_AGAIN)
        row.press_again = False
        _no_tries(row)
        row.state = WorkState.APPROVED
        row.asked_at = row.asked_by = row.why = row.press = None
        db.flush()
        _publish(db, row)


def _on_bill_here(db: Session, tenant_id: UUID) -> set[UUID]:
    return set(
        db.scalars(
            select(SupplierVisit.visit_id).where(
                SupplierVisit.tenant_id == tenant_id,
                SupplierVisit.bill_id.is_not(None),
            )
        )
    )


def catch_up(
    db: Session, tenant_id: UUID, *, again: bool = False
) -> tuple[int, list[str]]:
    """Say what stands approved and was not said (what was approved before the
    switch, to be ticked there), and ask back a line whose approval no longer
    stands. A visit on a bill here is never sent. Returns how many were written
    and the numbers nobody is named for.

    ``again``: the switch is being put on anew, so an approval finance released
    earlier and that still stands is said again, to be ticked there."""
    source = visits._asked(visits.VISIT_SOURCE)
    on = _sends_to(db, tenant_id, lock="share")
    if source is None or on is None or on.switched_at is None:
        return 0, []
    billed = _on_bill_here(db, tenant_id)
    lines = {
        row.visit_id: row
        for row in db.scalars(
            select(ContractorWork).where(ContractorWork.tenant_id == tenant_id)
        )
    }
    chosen = dict(
        db.execute(
            select(SupplierVisit.visit_id, SupplierVisit.supplier).where(
                SupplierVisit.tenant_id == tenant_id,
                SupplierVisit.supplier.is_not(None),
            )
        ).tuples()
    )
    written, unnamed = 0, []
    # read after the lines: a line in them was written with its approval
    standing = list(source.approved(db, tenant_id))
    _ask_back_unapproved(db, tenant_id, str(on.application), lines, standing)
    for visit in standing:
        if visit.own_staff or visit.id in billed:
            continue
        row = lines.get(visit.id)
        if row is not None:
            if row.state != WorkState.ENDED:
                if row.project_id != visit.project_id:
                    row.project_id = visit.project_id
                    db.flush()
                    _publish(db, row)
                continue
            if not again and _aware(row.approved_at) == _aware(visit.approved_at):
                continue  # released: whoever asked is still to press
        supplier = visit.payee_id or chosen.get(visit.id)
        if supplier is None:
            if visits.own_staff(db, tenant_id, visit.installer_id, visit.day):
                continue
            found = visits.candidates(db, tenant_id, visit.installer_id, visit.day)
            supplier = found[0] if len(found) == 1 else None
        terms_id = None if supplier is None else _terms(db, tenant_id, supplier)
        if supplier is None or terms_id is None:
            unnamed.append(visit.number)
            continue
        _write(
            db,
            tenant_id,
            visit,
            supplier,
            terms_id,
            str(on.application),
            tick_only=_aware(visit.approved_at) < _aware(on.switched_at),
        )
        written += 1
    return written, unnamed


def _ask_back_unapproved(
    db: Session,
    tenant_id: UUID,
    application: str,
    lines: Mapping[UUID, ContractorWork],
    standing: list[Any],
) -> None:
    """A line that says "approved" for an approval that no longer stands (taken
    back in the second the switch went on, or by any other road) is asked back.
    No press is kept and nobody is named: whoever wants one presses."""
    approvals = {visit.id: _aware(visit.approved_at) for visit in standing}
    for row in lines.values():
        if row.application != application or row.state != WorkState.APPROVED:
            continue
        if row.answer == "paid":
            continue  # nothing to ask: finance says it paid it (D-1217)
        if approvals.get(row.visit_id) != _aware(row.approved_at):
            ask_back(
                db,
                tenant_id,
                row.visit_id,
                "",
                _NOT_APPROVED,
                None,
                datetime.now(UTC),
            )


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    with told(db, "payables", "payables_services"):
        written, unnamed = catch_up(db, scope.tenant_id)
        _not_seen(db, scope.tenant_id)
    return outcome(counters={"contractor_work": written, "unnamed": len(unnamed)})


def _not_seen(db: Session, tenant_id: UUID) -> None:
    """Finance was restored: a line it has not answered since is only here."""
    rows = list(
        db.scalars(
            select(ContractorWork).where(
                ContractorWork.tenant_id == tenant_id,
                ContractorWork.state != WorkState.ENDED,
                ContractorWork.answer_mark.is_not(None),
                # what a person ended there is still known here
                ContractorWork.rest_here.is_(False),
            )
        )
    )
    link = contractor_port.integrator()
    if not rows or link is None:
        return
    marks: dict[str, str | None] = {}
    for row in rows:
        if row.application not in marks:
            found = link.source_mark(db, tenant_id, row.application)
            marks[row.application] = None if found is None else found.mark
        mark = marks[row.application]
        if mark is not None and row.answer_mark != mark and row.answer != "not_seen":
            row.answer = "not_seen"
    db.flush()


# ------------------------------------------------------------------ the switch


def _applications(db: Session, tenant_id: UUID) -> set[str]:
    road = visits._asked(ANSWERS_POINT)
    return set() if road is None else set(road.applications(db, tenant_id))


def _offered(ctx: ListContext) -> list[tuple[str, str]]:
    return [(name, name) for name in sorted(_applications(ctx.db, ctx.tenant_id))]


def _matched_from(db: Session, tenant_id: UUID, application: str) -> bool:
    """A supplier that came from that application is matched here."""
    matched = select(SupplierOffer.installation_id).where(
        SupplierOffer.tenant_id == tenant_id, SupplierOffer.supplier.is_not(None)
    )
    held = set(db.scalars(matched))
    link = contractor_port.integrator()
    if not held or link is None:
        return False
    return bool(held & set(link.reading_from(db, tenant_id, application)))


def _projects_matched_from(db: Session, tenant_id: UUID, application: str) -> bool:
    """A project that came from that application is matched here."""
    link = contractor_port.integrator()
    if link is None:
        return False
    theirs = link.reading_from(db, tenant_id, application)
    return link.any_matched(db, tenant_id, theirs, "project")


def suppliers_one_way(db: Session, tenant_id: UUID, installation_id: UUID) -> str:
    """Why a supplier of this connection is not taken here, else ""."""
    found = switch(db, tenant_id)
    link = supplier_port.integrator()  # a supplier is taken only through it
    if found is None or not found.application or link is None:
        return ""
    if installation_id not in link.reading_from(db, tenant_id, found.application):
        return ""
    return (
        f"Supplier money leaves from {found.application}: suppliers go from here "
        "to there, not back."
    )


def _still_open(db: Session, tenant_id: UUID) -> list[str]:
    """What is still to be finished here before the money moves."""
    said: list[str] = []

    def named(what: str, found: list[str]) -> None:
        if found:
            more = f" and {len(found) - 10} more" if len(found) > 10 else ""
            said.append(f"{what} {', '.join(found[:10])}{more}")

    named(
        "bills not booked",
        list(
            db.scalars(
                select(SupplierBill.number)
                .where(
                    SupplierBill.tenant_id == tenant_id,
                    SupplierBill.status.in_(("draft", "waiting")),
                )
                .order_by(SupplierBill.number)
            )
        ),
    )
    owed = db.scalars(
        select(PaymentObligation.id).where(
            PaymentObligation.tenant_id == tenant_id,
            PaymentObligation.status != ObligationStatus.SETTLED,
            PaymentObligation.outstanding_amount > 0,
        )
    ).all()
    if owed:
        said.append(f"{len(owed)} booked amounts not paid")
    named(
        "advances not paid or not used",
        [
            str(row.number)
            for row in db.scalars(
                select(SupplierAdvance)
                .where(SupplierAdvance.tenant_id == tenant_id)
                .order_by(SupplierAdvance.number)
            )
            if str(row.status) == "draft"
            or (str(row.status) == "paid" and advance_left(row) > Decimal(0))
        ],
    )
    named(
        "payments not finished",
        list(
            db.scalars(
                select(SupplierPayment.number).where(
                    SupplierPayment.tenant_id == tenant_id,
                    SupplierPayment.status.in_(
                        (SupplierPaymentStatus.DRAFT, SupplierPaymentStatus.APPROVED)
                    ),
                )
            )
        ),
    )
    return said


def _row(ctx: ListContext) -> ContractorMoney:
    found = switch(ctx.db, ctx.tenant_id, lock="update")
    if found is None:
        found = ContractorMoney(id=uuid4(), tenant_id=ctx.tenant_id)
        ctx.db.add(found)
        ctx.db.flush()
    return found


def _invoices_there(
    db: Session, tenant_id: UUID, application: str | None = None, *, lock: bool = False
) -> list[Any]:
    """Contractors' invoices approved for another application and not said paid,
    booked or refused: theirs, also where they name no visit."""
    from dotmac_payables.invoice_records import ContractorInvoice, InvoiceStatus

    query = (
        select(ContractorInvoice)
        .where(
            ContractorInvoice.tenant_id == tenant_id,
            ContractorInvoice.status == InvoiceStatus.APPROVED,
        )
        .order_by(ContractorInvoice.their_number, ContractorInvoice.id)
    )
    if application is not None:
        query = query.where(ContractorInvoice.application == application)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def send_to(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    """ "Supplier money leaves from <application>"."""
    offered = _applications(ctx.db, ctx.tenant_id)
    name = str(values.get("paid_from") or "")
    if not offered or name not in offered:
        raise ActionRefused(_NO_ANSWERS)
    found = _row(ctx)
    if found.application:
        raise ActionRefused(_ALREADY)
    if _matched_from(ctx.db, ctx.tenant_id, name):
        raise SaidRefusal(_SUPPLIERS_BACK.format(name=name))
    if _projects_matched_from(ctx.db, ctx.tenant_id, name):
        raise SaidRefusal(_PROJECTS_BACK.format(name=name))
    if left := _still_open(ctx.db, ctx.tenant_id):
        raise SaidRefusal(_OPEN.format(what="; ".join(left)))
    found.application = name
    found.switched_at, found.switched_by = ctx.now, ctx.actor.id
    found.returning_since = None
    found.left_paid = None
    ctx.db.flush()
    _, unnamed = catch_up(ctx.db, ctx.tenant_id, again=True)
    if unnamed:  # the refusal takes the switch and its lines back
        raise SaidRefusal(_UNNAMED.format(numbers=", ".join(unnamed[:20])))
    return found.id


def _paid_ahead(invoices: list[Any]) -> list[Any]:
    """Advances finance paid and no bill has taken off yet."""
    return [
        x
        for x in invoices
        if x.what == "advance" and x.answer == "paid" and (x.ahead_left or 0) > 0
    ]


def _say_ahead(invoice: Any, why: str) -> None:
    """Nothing there takes it off now: a person does, on the next bill."""
    figures = (
        f" {invoice.currency_code} {invoice.ahead_left:,.2f} paid ahead there was "
        "not taken off: take it off the next bill by hand"
    )
    said = f"Finance is gone: {why}"[: 299 - len(figures)]
    invoice.answer_why = f"{said}.{figures}"


def bring_back(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """ "Bring supplier money back here". Everything finance has not booked is
    asked back first; it comes back once all of it is released, by this press
    again."""
    found = _row(ctx)
    if not found.application:
        raise ActionRefused(_HERE)
    # before anything is asked back: afterwards nothing more is sent there, so
    # an advance could never be used up, and the bill here would pay it again
    if ahead := _paid_ahead(_invoices_there(ctx.db, ctx.tenant_id, found.application)):
        named = ", ".join(x.their_number for x in ahead[:20])
        raise SaidRefusal(_AHEAD.format(name=found.application, numbers=named))
    open_lines = list(
        ctx.db.scalars(
            select(ContractorWork)
            .where(
                ContractorWork.tenant_id == ctx.tenant_id,
                ContractorWork.state != WorkState.ENDED,
            )
            .order_by(ContractorWork.visit_day, ContractorWork.number)
            .with_for_update()
        )
    )
    # what finance booked stays billed there
    open_lines = [
        row
        for row in open_lines
        if row.answer not in ("booked", "part_paid", "paid") and not row.booked_on
    ]
    # read, not locked: invoices come before the switch in the lock order
    invoices = [
        row.their_number
        for row in _invoices_there(ctx.db, ctx.tenant_id, found.application)
        if row.answer not in ("booked", "part_paid", "paid", "refused")
    ]
    if not open_lines and not invoices:
        found.application = None
        found.returning_since = None
        found.back_at, found.switched_by = ctx.now, ctx.actor.id
        return
    if not open_lines and found.returning_since:
        raise SaidRefusal(
            _INVOICES_THERE.format(
                name=found.application, numbers=", ".join(invoices[:20])
            )
        )
    found.returning_since = found.returning_since or ctx.now
    ctx.db.flush()
    for row in open_lines:
        if row.state == WorkState.APPROVED:
            ask_back(
                ctx.db,
                ctx.tenant_id,
                row.visit_id,
                "",
                _RETURNING,
                ctx.actor.id,
                ctx.now,
            )


def leave_there(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """ "Leave it there": the return is stopped. What it asked is approved there
    again; what it got back is sent again, as a new asking."""
    found = _row(ctx)
    if not found.application or not found.returning_since:
        raise ActionRefused(_NOT_RETURNING)
    found.returning_since = None
    ctx.db.flush()
    source = visits._asked(visits.VISIT_SOURCE)
    standing = (
        {}
        if source is None
        else {v.id: v for v in source.approved(ctx.db, ctx.tenant_id)}
    )
    billed = _on_bill_here(ctx.db, ctx.tenant_id)
    for row in ctx.db.scalars(
        select(ContractorWork)
        .where(
            ContractorWork.tenant_id == ctx.tenant_id,
            ContractorWork.application == found.application,
            ContractorWork.why == _RETURNING,
            ContractorWork.press.is_(None),
        )
        .order_by(ContractorWork.visit_day, ContractorWork.number)
        .with_for_update()
    ):
        if row.state == WorkState.ENDED:
            visit = standing.get(row.visit_id)
            if (
                visit is None
                or row.visit_id in billed
                or _aware(visit.approved_at) != _aware(row.approved_at)
            ):
                continue  # billed here or taken back meanwhile: it stays
            row.asked = (row.asked or 0) + 1
        row.state = WorkState.APPROVED
        row.asked_at = row.asked_by = row.why = None
        if row.answer == "released":
            row.answer = None
        ctx.db.flush()
        _publish(ctx.db, row)


def _stands_approved(db: Session, tenant_id: UUID, row: ContractorWork) -> bool:
    """Whether the approval the line was written for still stands here. Where
    nothing can say, it does not."""
    source = visits._asked(visits.VISIT_SOURCE)
    if source is None:
        return False
    return any(
        visit.id == row.visit_id
        and _aware(visit.approved_at) == _aware(row.approved_at)
        for visit in source.approved(db, tenant_id, [row.visit_id])
    )


def leave_billed_there(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """ "Leave it billed there": a line that ended here while finance holds it on
    a booked bill stands as approved there again, so finance's payment of it can
    be approved. Only the sender can say it: it was not billed or paid here. It
    pays nothing."""
    why = str(values.get("because") or "").strip()
    if not values.get("not_billed") or not why:
        raise ActionRefused(_SAY_NOT_BILLED)
    _row(ctx)  # the switch's row, then the visit's, then the line
    seen = ctx.db.get(ContractorWork, record_id)
    if seen is None or seen.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_ENDED)
    held = ctx.db.scalar(
        select(SupplierVisit)
        .where(
            SupplierVisit.tenant_id == ctx.tenant_id,
            SupplierVisit.visit_id == seen.visit_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    row = line(ctx.db, ctx.tenant_id, seen.visit_id, lock=True)
    if row is None or not (row.state == WorkState.ENDED or row.rest_here):
        raise ActionRefused(_NOT_ENDED)
    name = row.application
    if row.answer not in ("booked", "part_paid", "paid"):
        raise SaidRefusal(f"{name} does not say it is on a booked bill")
    if name not in _applications(ctx.db, ctx.tenant_id):
        raise SaidRefusal(f"{name} does not answer yet: wait for its answers")
    if held is not None and held.bill_id is not None:
        bill = ctx.db.get_one(SupplierBill, held.bill_id)
        raise SaidRefusal(
            f"It is on bill {bill.number} here: {name} reverses its bill "
            f"{row.booked_on}"
        )
    if not _stands_approved(ctx.db, ctx.tenant_id, row):
        raise SaidRefusal("Its amount is not approved any more")
    stands_there(row)
    # a new asking number: an older release says nothing
    row.asked = (row.asked or 0) + 1
    row.why = f"Left billed there: {why}"[:500]
    ctx.db.flush()
    _publish(ctx.db, row)


def _rest_to_bill(invoice: Any, why: str) -> None:
    """What was paid there and what was not. It keeps its answer, so its number
    stays taken here."""
    code = invoice.currency_code
    settled = (invoice.paid or 0) + (invoice.withheld or 0)
    figures = (
        f" {code} {settled:,.2f} was paid there, {code} "
        f"{invoice.open_amount or 0:,.2f} was not: enter a bill for the rest under "
        "a number of its own"
    )
    said = f"Finance is gone: {why}"[: 299 - len(figures)]
    invoice.answer_why = f"{said}.{figures}"


def finance_gone(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """For an application that is gone and will not answer: after comparing with
    the bank, a person ends what it has. All of it is billed here only when
    ticked. What it already said it paid stays billed there, and how many is
    shown on the switch's line."""
    why = str(values.get("why") or "").strip()
    if not values.get("compared") or not why:
        raise ActionRefused(_COMPARE_AND_SAY)
    theirs = _invoices_there(ctx.db, ctx.tenant_id, lock=True)  # before the switch
    found = _row(ctx)
    rows = list(
        ctx.db.scalars(
            select(ContractorWork)
            .where(
                ContractorWork.tenant_id == ctx.tenant_id,
                ContractorWork.state != WorkState.ENDED,
            )
            .order_by(ContractorWork.visit_day, ContractorWork.number)
            .with_for_update()
        )
    )
    there = _applications(ctx.db, ctx.tenant_id)
    part = [x for x in theirs if x.answer == "part_paid" and x.application not in there]
    # the visits a kept part-paid invoice names: its note says to bill only the
    # rest, so they are not billed here whole either
    from dotmac_payables.contractor_invoice import lines_of

    kept = {
        line.work
        for invoice in part
        for line in lines_of(ctx.db, ctx.tenant_id, invoice.id)
    }
    # a line paid there, wholly or in part, keeps the old name for ever: it
    # names nothing
    named = {
        row.application
        for row in rows
        if row.answer not in ("paid", "part_paid") and row.id not in kept
    }
    named.add(found.application)
    # one paid in part is never refused: its number would be free here, and the
    # whole would be paid again
    named |= {
        x.application
        for x in theirs
        if x.answer not in ("paid", "part_paid", "refused")
    }
    gone = {n for n in named if n} - there
    ahead = [x for x in _paid_ahead(theirs) if x.application not in there]
    if not gone:
        raise ActionRefused(_STILL_ANSWERS)
    paid = 0
    for found_line in rows:
        ending: ContractorWork = found_line
        if ending.application not in gone:
            continue
        if ending.answer == "paid" or ending.rest_here:
            paid += 1  # said at an earlier press, where it has the rest here
            continue
        if ending.answer == "part_paid" or ending.id in kept:
            paid += 1
            ending.why = (
                "On an invoice there that was paid in part: see that invoice"
                if ending.id in kept
                else f"Bill {ending.booked_on} there was paid in part: compare with "
                "the bank and enter a bill for the rest under a number of its own"
            )[:500]
            ending.answer = "part_paid"
            ending.rest_here = True
            ctx.db.flush()
            _publish(ctx.db, ending)
            continue
        ending.state = WorkState.ENDED
        ending.press, ending.press_again, ending.tick_only = None, False, True
        _no_tries(ending)
        ending.asked_at, ending.asked_by = ctx.now, ctx.actor.id
        ending.why = f"Finance is gone: {why}"[:500]
        ctx.db.flush()
        _publish(ctx.db, ending)
    refused = [
        x
        for x in theirs
        if x.application in gone and x.answer not in ("paid", "part_paid", "refused")
    ]
    from dotmac_payables.contractor_invoice import publish

    if refused:
        with told(ctx.db, "payables", "payables_services"):
            for invoice in refused:
                invoice.answer = "refused"
                invoice.answer_why = f"Finance is gone: {why}"[:300]
                invoice.said_here = True
                ctx.db.flush()
                publish(ctx.db, invoice)
    if part or ahead:
        with told(ctx.db, "payables", "payables_services"):
            for invoice in part:
                if invoice.said_here:
                    continue  # said at an earlier press
                _rest_to_bill(invoice, why)
                invoice.said_here = True
                ctx.db.flush()
                publish(ctx.db, invoice)
            for invoice in ahead:
                _say_ahead(invoice, why)
            ctx.db.flush()
    if found.application in gone:
        found.application = found.returning_since = None
    found.left_paid = paid or None
    # everything approved before now is billed here only when ticked
    found.back_at, found.switched_by = ctx.now, ctx.actor.id
    ctx.db.flush()


SEND_TO = action(
    "send_to",
    _words("send_to", "Supplier money leaves from another application"),
    SWITCH,
    send_to,
    on="list",
    ask=(
        ActionField(
            "paid_from",
            _words("application", "Application"),
            kind="select",
            options=_offered,
        ),
    ),
    refusals=(_NO_ANSWERS, _ALREADY),
    confirm=_words(
        "send_to_confirm",
        "From now on supplier bills and advances are booked and paid there, not "
        "here. Visits already approved are sent, to be ticked there.",
    ),
)
BRING_BACK = action(
    "bring_back",
    _words("bring_back", "Bring supplier money back here"),
    SWITCH,
    bring_back,
    applies_to=lambda row: bool(row.get("application")),
    unavailable=_HERE,
    refusals=(_HERE,),
    confirm=_words(
        "bring_back_confirm",
        "Ask back everything finance has not booked? Press again once it is all "
        "released.",
    ),
)


LEAVE_THERE = action(
    "leave_there",
    _words("leave_there", "Leave it there"),
    SWITCH,
    leave_there,
    applies_to=lambda row: bool(row.get("returning_since")),
    unavailable=_NOT_RETURNING,
    refusals=(_NOT_RETURNING,),
    confirm=_words(
        "leave_there_confirm",
        "Stop bringing supplier money back, and leave it with finance?",
    ),
)
FINANCE_GONE = action(
    "finance_gone",
    _words("finance_gone", "Finance is gone: end what it has"),
    SWITCH,
    finance_gone,
    ask=(
        ActionField(
            "compared",
            _words("compared", "Each line was compared with the bank"),
            "checkbox",
            required=True,
        ),
        ActionField(
            "why",
            _words("gone_why", "What became of the application"),
            required=True,
            max_length=300,
        ),
    ),
    refusals=(_COMPARE_AND_SAY, _STILL_ANSWERS),
)


def _held_there(record: Mapping[str, Any]) -> bool:
    state = record.get("state")
    ended = str(getattr(state, "value", state)).lower() == WorkState.ENDED
    return bool(record.get("rest_here")) or (
        ended and record.get("answer") in ("booked", "part_paid", "paid")
    )


LEAVE_BILLED_THERE = action(
    "leave_billed_there",
    _words("leave_billed_there", "Leave it billed there"),
    SWITCH,
    leave_billed_there,
    ask=(
        ActionField(
            "not_billed",
            _words("not_billed", "It was not billed or paid here"),
            "checkbox",
            required=True,
        ),
        ActionField(
            "because",
            _words("left_why", "Why it is left there"),
            required=True,
            max_length=300,
        ),
    ),
    applies_to=_held_there,
    unavailable=_NOT_ENDED,
    refusals=(_SAY_NOT_BILLED, _NOT_ENDED),
    confirm=_words(
        "leave_billed_there_confirm",
        "Leave it billed and paid there, not here? Nothing is paid by this.",
    ),
    bulk=True,
)


# ------------------------------------------------- nothing is paid here meanwhile


@event.listens_for(Session, "before_flush")
def _money_leaves_elsewhere(
    session: Session, flush_context: object, instances: object
) -> None:
    """On every road: while supplier money leaves from another application no
    bill is asked or booked here, and no payment or advance is made."""
    touched: set[UUID] = {
        row.tenant_id
        for row in session.new
        if isinstance(row, SupplierPayment | SupplierAdvance)
    }
    for row in [*session.new, *session.dirty]:
        if isinstance(row, SupplierBill):
            history = inspect(row).attrs.status.history
            if history.has_changes() and str(row.status) in ("waiting", "booked"):
                touched.add(row.tenant_id)
    if not touched:
        return
    with session.no_autoflush:
        for tenant_id in touched:
            found = switch(session, tenant_id)
            if found is not None and found.application:
                raise ConflictError(_ELSEWHERE.format(name=found.application))


# ---------------------------------------------------------- the published list


def _said(row: Any) -> Mapping[str, Any]:
    return {
        "number": row.number,
        "day": row.day.isoformat(),
        "contractor": str(row.contractor),
        "project": None if row.project is None else str(row.project),
        "currency": row.currency_code,
        "net": str(row.net),
        "approved_at": _aware(row.approved_at).isoformat(),
        "state": row.state,
        "request": row.request,
        "tick_only": row.tick_only,
        "booked_on": row.booked_on,
    }


def _rows_for(db: Any, principal: Any) -> Any:
    """Only the application a line was sent to reads it."""
    return ContractorWorkShare.application == principal.application


def _left_out(db: Any, principal: Any) -> Any:
    return once_sent_here(ContractorWorkShare, principal)


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=ContractorWorkShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,  # a line ends, it is not removed
    rows_for=_rows_for,
    left_out=_left_out,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


__all__ = [
    "ANSWERS_POINT",
    "BRING_BACK",
    "FINANCE_GONE",
    "LEAVE_BILLED_THERE",
    "LEAVE_THERE",
    "DECLARATION",
    "READ_SCOPE",
    "RESOURCE",
    "SEND_TO",
    "SWITCH",
    "WorkRoad",
    "approved",
    "ask_back",
    "catch_up",
    "leave",
    "leave_billed_there",
    "open_in_finance",
    "router",
    "stands_there",
    "suppliers_one_way",
    "switch",
    "waiting_for",
]

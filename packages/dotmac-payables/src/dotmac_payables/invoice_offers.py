"""Contractors' own invoices another application sends here to be paid: the
finance side (D-1363).

An invoice is kept as an offer. A person says which bill it is: the bill of its
visits, a new draft, one already here, or none. No job makes, books or pays a
bill. What stands is answered back, written only when a fact changes; "refused"
is never said of an invoice that is on a bill.

One lock order: the offer, then bills, then the visit rows.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.command_guard import told
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.record_kind import action
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables import match, received, visit_actions, visits
from dotmac_payables.contractor_invoice import someone_else_must
from dotmac_payables.contracts import SupplierPaymentStatus
from dotmac_payables.invoice_records import (
    REFUSED_THERE,
    InvoiceOffer,
    InvoiceWhat,
    OfferState,
)
from dotmac_payables.models import (
    InvoiceAnswerShare,
    SupplierPayment,
    SupplierPaymentAllocation,
    SupplierVisitBill,
    starts_numbers_yearly,
)
from dotmac_payables.records import (
    ContractorReceived,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBill,
    SupplierBillLine,
    SupplierVisit,
    advance_left,
)

#: The list of this application's answers, and the key scope that reads it.
RESOURCE: Final = "contractor_invoice_answers"
READ_SCOPE: Final = "payables.contractor_invoice_answer.share"
#: The list the offers are read from, and the full names their files hang under.
SOURCE: Final = "contractor_invoices"
OFFER_TYPE: Final = "payables.invoice_offer"
BILL_TYPE: Final = "payables.supplier_bill"
RIGHT: Final = "payables.invoice_offer.change"
_BILL_RIGHT: Final = "payables.supplier_bill.change"
_ADVANCE_RIGHT: Final = "payables.supplier_advance.change"
_HELD_THERE: Final = ("on_bill", "made", "booked", "part_paid", "paid")
_OVER: Final = ("cancelled", "reversed")
_CENT: Final = Decimal("0.01")

BILLED_BEFORE: Final = (
    "It was billed before this database was restored: compare, then press Not "
    "billed here"
)


def _words(name: str, said: str) -> LocalizedText:
    return LocalizedText(f"payables.invoice_offer.{name}", said)


_NOT_WAITING: Final = _words("not_waiting", "It is not waiting")
_NOT_ON_BILL: Final = _words("not_on_bill", "It is not on a bill")


# ------------------------------------------------------------- taking a record


def _approved_of(
    db: Session, tenant_id: UUID, application: str, works: Sequence[str]
) -> Decimal | None:
    """What was approved for the visits it names, else None."""
    if not works:
        return None
    nets = list(
        db.scalars(
            select(ContractorReceived.net).where(
                ContractorReceived.tenant_id == tenant_id,
                ContractorReceived.application == application,
                ContractorReceived.other_id.in_(list(works)),
            )
        )
    )
    return sum(nets, Decimal(0)) if len(nets) == len(set(works)) else None


def _match(db: Session, offer: InvoiceOffer) -> None:
    """The contractor and project here, asked every time."""
    supplier, why = received.supplier_of(
        db, offer.tenant_id, offer.application, offer.contractor
    )
    _, project_why = received.project_of(
        db, offer.tenant_id, offer.application, offer.project
    )
    if offer.supplier != supplier:
        offer.supplier = supplier
    waits = (
        offer.waits
        if offer.waits in (BILLED_BEFORE, REFUSED_THERE)
        else (received._TODO.get(why or project_why) or None)
    )
    if offer.waits != waits:
        offer.waits = waits
    if offer.standing != OfferState.WAITING:
        return
    # said anew while it waits: visits may arrive after their invoice
    approved = _approved_of(db, offer.tenant_id, offer.application, offer.works)
    note = None
    if approved is not None and offer.net < approved:
        code = offer.currency_code
        note = (
            f"Approved {code} {approved:.2f}, this invoice {code} {offer.net:.2f}: "
            "the rest is not billed any more."
        )
    if offer.note != note:
        offer.note = note


def take(db: Any, record: Any) -> InvoiceOffer | None:
    """Keeps what was sent. A newer approval puts a refused one back to waiting;
    on one that is on a bill it is only said."""
    said = record.payload
    if said.get("deleted"):
        return None
    application = str(said.get("source_application") or "")
    if not application:
        raise ValueError("an invoice names the application that sends it")
    sent = said["record"]
    tenant_id = record.tenant_id
    approval = int(sent["approval"])
    mark = str(said.get("restore") or "")
    with told(db, "payables", "payables_services"):
        received._watch_for_restores(db, tenant_id)
        offer = db.scalar(
            select(InvoiceOffer)
            .where(
                InvoiceOffer.tenant_id == tenant_id,
                InvoiceOffer.application == application,
                InvoiceOffer.other_id == str(said["id"]),
            )
            .with_for_update()
        )
        new = offer is None
        # the sender was restored: what it sends now counts, whatever its number
        restored = offer is not None and offer.mark != mark
        if offer is None:
            offer = InvoiceOffer(
                id=uuid4(),
                tenant_id=tenant_id,
                application=application,
                other_id=str(said["id"]),
                files_taken={},
                standing="waiting",  # the first state, which the kernel holds
                waits=(BILLED_BEFORE if sent.get("answered") in _HELD_THERE else None),
            )
        elif approval < offer.approval and not restored:
            return offer
        newer = new or restored or approval > offer.approval
        if not new and approval > offer.approval and offer.waits == REFUSED_THERE:
            offer.waits = None  # they approved it anew
        if (
            not new
            and offer.standing != OfferState.WAITING
            and offer.standing != (OfferState.REFUSED)
        ):
            if newer:
                offer.note = (
                    f"They approved it anew ({sent['net']} before tax): what was "
                    "made of it here is as it was."
                )
                # or they would never hear that it is on a bill, or paid
                offer.approval = approval
        elif newer:
            offer.standing = OfferState.WAITING
            offer.why = None
            # a file that was "gone" while they had it in draft is asked again
            offer.files_taken = {k: v for k, v in offer.files_taken.items() if v}
            offer.file_note = None
            write_fields(
                InvoiceOffer,
                offer,
                {
                    "their_number": str(sent["number"])[:120],
                    "contractor": str(sent["contractor"]),
                    "project": str(sent["project"]) if sent.get("project") else None,
                    "works": [str(x) for x in sent.get("works") or ()],
                    "billed_on": date.fromisoformat(sent["billed_on"]),
                    "due_on": date.fromisoformat(sent["due_on"]),
                    "currency_code": str(sent["currency"]),
                    "net": Decimal(str(sent["net"])),
                    "tax": Decimal(str(sent.get("tax") or 0)),
                    "what_for": str(sent["what_for"])[:500],
                    "over_reason": sent.get("over_reason") or None,
                    "approval": approval,
                    "what": InvoiceWhat(sent.get("what") or "invoice"),
                },
            )
            offer.note = None
        offer.installation_id = record.installation_id
        offer.mark = mark
        named = [str(f["id"]) for f in sent.get("files") or ()]
        if new or offer.files_named != named:
            offer.files_named = named
        # ended there by a person, whatever stands here, unless it was refused
        # here: they may pay it from their own bill (D-1481)
        if sent.get("answered") == "refused" and offer.standing != OfferState.REFUSED:
            offer.waits = REFUSED_THERE
        _match(db, offer)
        if new:
            db.add(offer)
        db.flush()
        _answer_one(db, offer)
    return offer


# --------------------------------------------------------------- the answers


def _figure(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _amounts(db: Session, tenant_id: UUID, bill: SupplierBill) -> dict[str, Any]:
    """What a booked bill says, over the bill and the sheet it took the place
    of. A payment that came back is no longer recorded, so it is not counted."""
    lines = list(
        db.scalars(
            select(SupplierBillLine).where(
                SupplierBillLine.tenant_id == tenant_id,
                SupplierBillLine.bill == bill.id,
            )
        )
    )
    due = received._owed_on(db, tenant_id, bill.id)
    said = visits.note_of(db, tenant_id, bill.id)
    if said is not None and said.difference_of is not None:
        due = [*due, *received._owed_on(db, tenant_id, said.difference_of)]
    ids = [x.id for x in due]
    paid = withheld = Decimal(0)
    days: list[date] = []
    for share, gross, tax, day in db.execute(
        select(
            SupplierPaymentAllocation.amount,
            SupplierPayment.gross_amount,
            SupplierPayment.wht_amount,
            SupplierPayment.value_date,
        )
        .join(
            SupplierPayment, SupplierPayment.id == SupplierPaymentAllocation.payment_id
        )
        .where(
            SupplierPaymentAllocation.tenant_id == tenant_id,
            SupplierPaymentAllocation.obligation_id.in_(ids),
            SupplierPayment.status == SupplierPaymentStatus.RECORDED,
        )
    ):
        part = _figure(tax * share / gross) if gross else Decimal(0)
        withheld += part
        paid += share - part
        days.append(day)
    for taken, used_on, kept, ahead in db.execute(
        select(
            SupplierAdvanceUse.taken,
            SupplierAdvanceUse.used_on,
            SupplierAdvance.withheld,
            SupplierAdvance.paid,
        )
        .join(SupplierAdvance, SupplierAdvance.id == SupplierAdvanceUse.advance)
        .where(
            SupplierAdvanceUse.tenant_id == tenant_id,
            SupplierAdvanceUse.obligation.in_([str(x) for x in ids]),
            SupplierAdvanceUse.status == "applied",
        )
    ):
        part = _figure((kept or Decimal(0)) * taken / ahead) if ahead else Decimal(0)
        withheld += part
        paid += taken - part
        days.append(used_on)
    open_amount = sum((x.outstanding_amount for x in due), Decimal(0))
    moved = paid + withheld > 0
    state = "booked"
    if moved:
        state = "paid" if due and open_amount <= 0 else "part_paid"
    return {
        "state": state,
        "billed": sum((x.billed * x.unit_price for x in lines), Decimal(0)),
        "tax": sum((x.tax or Decimal(0) for x in lines), Decimal(0)),
        "paid": paid,
        "withheld": withheld,
        "open_amount": open_amount,
        "paid_on": max(days, default=None),
    }


def _advance_said(db: Session, offer: InvoiceOffer) -> dict[str, Any]:
    """Made while it waits for payment, paid once it is; a cancelled or reversed
    one is waiting again. Money paid back is not told as paid."""
    advance = (
        None if offer.advance_id is None else db.get(SupplierAdvance, offer.advance_id)
    )
    if advance is None or str(advance.status) in _OVER:
        return {"state": "waiting"}
    if str(advance.status) != "paid":
        return {"state": "made", "bill": advance.number}
    zero = Decimal(0)
    withheld = (advance.withheld or zero) - (advance.refunded_tax or zero)
    return {
        "state": "paid",
        "bill": advance.number,
        "paid": advance.paid - (advance.refunded or zero) - withheld,
        "withheld": withheld,
        "open_amount": zero,
        "ahead_left": advance_left(advance),
        "paid_on": advance.paid_on,
    }


def _answer_one(db: Session, offer: InvoiceOffer) -> None:
    if offer.waits == BILLED_BEFORE:
        return  # silence is never a release
    bill = None if offer.bill_id is None else db.get(SupplierBill, offer.bill_id)
    said: dict[str, Any] = {
        "state": str(offer.standing),
        "why": offer.why if offer.standing == OfferState.REFUSED else offer.waits,
        "bill": None,
        "billed": None,
        "tax": None,
        "paid": None,
        "withheld": None,
        "open_amount": None,
        "ahead_left": None,
        "paid_on": None,
    }
    if offer.standing == OfferState.ON_BILL:
        if bill is None or str(bill.status) in _OVER:
            said["state"] = "waiting"
        else:
            said["bill"] = bill.number
            if str(bill.status) == "booked":
                said.update(_amounts(db, offer.tenant_id, bill))
    if offer.standing == OfferState.ADVANCE:
        said.update(_advance_said(db, offer))
    share = db.get(InvoiceAnswerShare, offer.id)
    answered = {
        "application": offer.application,
        "invoice": offer.other_id,
        "approval": offer.approval,
        **said,
    }
    now = InvoiceAnswerShare(id=offer.id, tenant_id=offer.tenant_id, **answered)
    if share is None:
        db.add(now)
    elif any(getattr(share, name) != value for name, value in answered.items()):
        db.merge(now)  # a row that is the same keeps its version


def answer(db: Session, tenant_id: UUID) -> int:
    offers = list(
        db.scalars(
            select(InvoiceOffer)
            .where(
                InvoiceOffer.tenant_id == tenant_id,
                # a refused one was answered at the press and changes no more
                InvoiceOffer.standing != OfferState.REFUSED,
            )
            .order_by(InvoiceOffer.application, InvoiceOffer.other_id)
            .with_for_update()
        )
    )
    for offer in offers:
        _match(db, offer)
        _answer_one(db, offer)
    db.flush()
    return len(offers)


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    with told(db, "payables", "payables_services"):
        count = answer(db, scope.tenant_id)
    return outcome(counters={"invoice_offers": count})


# ----------------------------------------------------------- a person's presses


def _offer(ctx: ListContext, record_id: UUID, standing: OfferState) -> InvoiceOffer:
    # the page may have read the row before the lock was had
    offer = ctx.db.get(
        InvoiceOffer, record_id, with_for_update=True, populate_existing=True
    )
    if offer is None or offer.tenant_id != ctx.tenant_id or offer.standing != standing:
        raise ActionRefused(
            _NOT_WAITING if standing == OfferState.WAITING else _NOT_ON_BILL
        )
    return offer


def _ready(
    ctx: ListContext,
    record_id: UUID,
    right: str,
    what: InvoiceWhat = InvoiceWhat.INVOICE,
) -> InvoiceOffer:
    """A waiting offer that this person may make something of, now. An advance
    is never put on a bill, nor an invoice made an advance."""
    offer = _offer(ctx, record_id, OfferState.WAITING)
    if not ctx.can(right):
        raise SaidRefusal("You may not do what this button runs.")
    if offer.what != what:
        raise SaidRefusal(
            "It asks an advance: make an advance of it."
            if offer.what == InvoiceWhat.ADVANCE
            else "It is an invoice: put it on a bill."
        )
    _match(ctx.db, offer)
    if offer.waits:
        raise SaidRefusal(offer.waits)
    # "somebody else can" is counted by the right of this very press
    if why := someone_else_must(
        ctx.db, ctx.tenant_id, ctx.actor.id, offer.supplier, right
    ):
        raise SaidRefusal(why)
    if set(offer.files_named) - set(offer.files_taken):
        raise SaidRefusal("Its files have not arrived yet.")
    return offer


def _same_year(ctx: ListContext, offer: InvoiceOffer, dated: date) -> bool:
    """True unless their numbers start again each year and this is another's."""
    return dated.year == offer.billed_on.year or not starts_numbers_yearly(
        ctx.db, ctx.tenant_id, str(offer.supplier)
    )


def _not_here_already(
    ctx: ListContext, offer: InvoiceOffer, but: UUID | None = None
) -> None:
    key = match.document_key(offer.their_number)
    for bill_id, number, theirs, status, dated in ctx.db.execute(
        select(
            SupplierBill.id,
            SupplierBill.number,
            SupplierBill.supplier_number,
            SupplierBill.status,
            SupplierBill.billed_on,
        ).where(
            SupplierBill.tenant_id == ctx.tenant_id,
            SupplierBill.supplier == offer.supplier,
        )
    ):
        if (
            bill_id != but
            and str(status) not in _OVER
            and match.document_key(theirs) == key
            and _same_year(ctx, offer, dated)
        ):
            raise SaidRefusal(
                f"Their number is on bill {number} already: choose It is this bill."
            )


def _move_files(
    ctx: ListContext,
    offer: InvoiceOffer,
    source: tuple[str, UUID],
    target: tuple[str, UUID],
) -> None:
    road = record_files_road()
    held = [UUID(x) for x in offer.files_taken.values() if x]
    if not held:
        return
    if road is None or road.move is None:
        raise SaidRefusal("Its files can't be moved: files are switched off.")
    for file_id in held:
        try:
            road.move(ctx.db, ctx.tenant_id, file_id, source, target)
        except ConflictError as refused:
            # removed for good meanwhile: nothing to take along
            if refused.code != "file_refused":
                raise


def _now_on(ctx: ListContext, offer: InvoiceOffer, bill: SupplierBill) -> None:
    _move_files(ctx, offer, (OFFER_TYPE, offer.id), (BILL_TYPE, bill.id))
    offer.standing = OfferState.ON_BILL
    offer.bill_id, offer.bill_number = bill.id, bill.number
    ctx.db.flush()
    _answer_one(ctx.db, offer)


def _lines_of(ctx: ListContext, offer: InvoiceOffer) -> list[ContractorReceived]:
    lines = list(
        ctx.db.scalars(
            select(ContractorReceived).where(
                ContractorReceived.tenant_id == ctx.tenant_id,
                ContractorReceived.application == offer.application,
                ContractorReceived.other_id.in_(list(offer.works)),
            )
        )
    )
    if len(lines) != len(set(offer.works)):
        raise SaidRefusal("Bill these visits first.")
    return lines


def _due(ctx: ListContext, offer: InvoiceOffer, bill: SupplierBill) -> None:
    """Ours from the supplier's terms; theirs where the terms say no days."""
    terms = visit_actions._terms(ctx, bill.supplier)
    days = 0 if terms is None else terms.payment_days
    bill.due_on = bill.billed_on + timedelta(days=days) if days else offer.due_on


def use_for_visits(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Exactly the visits it names are on the bill, or it is refused."""
    offer = _ready(ctx, record_id, visits.BILL_VISITS)
    if not offer.works:
        raise SaidRefusal("It names no visits: make a draft bill.")
    wanted = {line.id for line in _lines_of(ctx, offer)}
    stood = list(
        ctx.db.execute(
            select(SupplierVisit.visit_id, SupplierVisit.bill_id).where(
                SupplierVisit.tenant_id == ctx.tenant_id,
                SupplierVisit.visit_id.in_(wanted),
            )
        )
    )
    bills = {bill_id for _, bill_id in stood if bill_id is not None}
    if len(stood) != len(wanted) or any(b is None for _, b in stood):
        raise SaidRefusal("Bill these visits first.")
    if len(bills) > 1:
        numbers = sorted(
            ctx.db.scalars(
                select(SupplierBill.number).where(SupplierBill.id.in_(bills))
            )
        )
        raise SaidRefusal(f"Its visits are on more than one bill: {numbers}.")
    bill = ctx.db.get(SupplierBill, next(iter(bills)), with_for_update=True)
    if bill is None or bill.tenant_id != ctx.tenant_id:
        raise SaidRefusal("Bill these visits first.")
    on_it = {
        row.visit_id: row.visit_number
        for row in visits.rows_of(ctx.db, ctx.tenant_id, bill.id)
    }
    if not wanted <= set(on_it):
        raise SaidRefusal("A visit moved meanwhile: press again.")
    status = str(bill.status)
    if not bill.visit_sheet or status not in ("draft", "booked"):
        raise SaidRefusal(
            f"Bill {bill.number} is not our own sheet of these visits: choose It "
            "is this bill."
        )
    if extra := sorted(str(on_it[x]) for x in set(on_it) - wanted):
        named = ", ".join(extra)
        if status == "draft":
            raise SaidRefusal(
                f"The bill also has visits {named}. Take them off it first."
            )
        raise SaidRefusal(
            f"Bill {bill.number} also pays visits {named}, which this invoice "
            "doesn't name. Ask for one invoice for all of it, or reverse the bill "
            "and bill these visits alone."
        )
    if bill.supplier != offer.supplier or bill.currency_code != offer.currency_code:
        raise SaidRefusal("The bill is another contractor's or another currency.")
    _not_here_already(ctx, offer, bill.id)
    theirs = {
        "their_number": offer.their_number,
        "their_date": offer.billed_on,
        "their_net": offer.net,
        "their_tax": offer.tax,
        "their_tax_code": values.get("their_tax_code"),
    }
    if status == "draft":
        visit_actions.their_invoice(ctx, bill.id, theirs)
        target = bill
    else:
        visit_actions.bill_difference(ctx, bill.id, theirs)
        found = ctx.db.scalar(
            select(SupplierBill)
            .join(SupplierVisitBill, SupplierVisitBill.bill_id == SupplierBill.id)
            .where(
                SupplierVisitBill.tenant_id == ctx.tenant_id,
                SupplierVisitBill.difference_of == bill.id,
                SupplierBill.status == "draft",
            )
        )
        assert found is not None  # just made, under the sheet's lock
        target = found
    if offer.over_reason:  # whoever decides the excess reads why
        said = f"More than approved: {offer.over_reason}"
        before = f"{target.explanation}. " if target.explanation else ""
        target.explanation = f"{before}{said}"[:500]
    _due(ctx, offer, target)
    _now_on(ctx, offer, target)


def draft_bill(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """One draft with one line, for an invoice that names no visits."""
    offer = _ready(ctx, record_id, _BILL_RIGHT)
    if offer.works:
        raise SaidRefusal("It names visits: use it for the bill of its visits.")
    _not_here_already(ctx, offer)
    supplier = offer.supplier
    assert supplier is not None  # or it would wait
    terms = visit_actions._terms(ctx, supplier)
    account = values.get("account") or (terms.expense_account if terms else None)
    if not account:
        raise SaidRefusal("Say which account this is a cost on.")
    parts = visit_actions._tax_parts(ctx, terms, values) if offer.tax > 0 else None
    project, _ = received.project_of(
        ctx.db, ctx.tenant_id, offer.application, offer.project
    )
    days = 0 if terms is None else terms.payment_days
    bill = SupplierBill(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        supplier=supplier,
        supplier_number=offer.their_number,
        billed_on=offer.billed_on,
        received_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        due_on=(offer.billed_on + timedelta(days=days) if days else offer.due_on),
        currency_code=offer.currency_code,
        explanation=offer.what_for[:500],
    )
    ctx.db.add(bill)
    ctx.db.flush()
    line = SupplierBillLine(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        bill=bill.id,
        line=1,
        description=offer.what_for[:500],
        billed=Decimal(1),
        unit_price=offer.net,
        tax=offer.tax,
        expense_account=str(account),
        project_id=project,
    )
    if parts is not None:
        line.tax_code, line.tax_account = parts
    ctx.db.add(line)
    ctx.db.flush()
    _now_on(ctx, offer, bill)


def this_bill(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The bill is here already: linked, and nothing on it changes."""
    offer = _ready(ctx, record_id, RIGHT)
    bill = ctx.db.get(SupplierBill, UUID(str(values["bill"])), with_for_update=True)
    if (
        bill is None
        or bill.tenant_id != ctx.tenant_id
        or bill.supplier != offer.supplier
        or bill.currency_code != offer.currency_code
        or str(bill.status) in _OVER
        or match.document_key(bill.supplier_number)
        != match.document_key(offer.their_number)
        or not _same_year(ctx, offer, bill.billed_on)
    ):
        raise SaidRefusal(
            "Choose a bill of this contractor with their number and currency."
        )
    if offer.works:
        on_it = {x.visit_id for x in visits.rows_of(ctx.db, ctx.tenant_id, bill.id)}
        missing = sorted(
            str(x.number) for x in _lines_of(ctx, offer) if x.id not in on_it
        )
        if missing:
            raise SaidRefusal(
                f"Visits {', '.join(missing)} are not on bill {bill.number}: say so "
                "first under Visits to bill."
            )
    _now_on(ctx, offer, bill)


def make_advance(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A draft advance, before tax. Paying it stays its own press with its own
    right, and keeps back the tax the supplier's terms say."""
    offer = _ready(ctx, record_id, _ADVANCE_RIGHT, InvoiceWhat.ADVANCE)
    supplier = offer.supplier
    assert supplier is not None  # or it would wait
    advance = SupplierAdvance(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        supplier=supplier,
        paid_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        currency_code=offer.currency_code,
        paid=offer.net,
        before_tax=offer.net,
        paid_from_account=str(values["paid_from"]),
        advance_account=str(values["advance_account"]),
    )
    ctx.db.add(advance)
    ctx.db.flush()
    offer.standing = OfferState.ADVANCE
    offer.advance_id, offer.advance_number = advance.id, advance.number
    ctx.db.flush()
    _answer_one(ctx.db, offer)


def refuse(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    offer: InvoiceOffer = _offer(ctx, record_id, OfferState.WAITING)
    if offer.waits == BILLED_BEFORE:
        raise SaidRefusal(BILLED_BEFORE)
    why = str(values.get("refused_because") or "").strip()
    if not why:
        raise SaidRefusal("Say why it is refused.")
    offer.standing, offer.why = OfferState.REFUSED, why[:300]
    ctx.db.flush()
    _answer_one(ctx.db, offer)


def undo(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Its bill, or its advance, was cancelled or reversed: it waits again."""
    held = ctx.db.get(InvoiceOffer, record_id)
    if held is not None and held.standing == OfferState.ADVANCE:
        advanced: InvoiceOffer = _offer(ctx, record_id, OfferState.ADVANCE)
        advance = (
            None
            if advanced.advance_id is None
            else ctx.db.get(SupplierAdvance, advanced.advance_id, with_for_update=True)
        )
        if advance is not None and str(advance.status) not in _OVER:
            raise SaidRefusal(f"Cancel or reverse advance {advance.number} first.")
        advanced.standing = OfferState.WAITING
        advanced.advance_id = advanced.advance_number = None
        ctx.db.flush()
        _answer_one(ctx.db, advanced)
        return
    offer: InvoiceOffer = _offer(ctx, record_id, OfferState.ON_BILL)
    bill = (
        None
        if offer.bill_id is None
        else ctx.db.get(SupplierBill, offer.bill_id, with_for_update=True)
    )
    if bill is not None:
        if str(bill.status) not in _OVER:
            raise SaidRefusal(f"Cancel or reverse bill {bill.number} first.")
        _move_files(ctx, offer, (BILL_TYPE, bill.id), (OFFER_TYPE, offer.id))
    offer.standing = OfferState.WAITING
    offer.bill_id = offer.bill_number = None
    ctx.db.flush()
    _answer_one(ctx.db, offer)


def not_billed_here(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """After a restore: a person compared and it is on no bill here."""
    offer = _offer(ctx, record_id, OfferState.WAITING)
    if offer.waits != BILLED_BEFORE:
        raise SaidRefusal("Nothing is to be compared for this invoice.")
    if received.restored(ctx.db, ctx.tenant_id):
        raise SaidRefusal("Press Compared with the bank first.")
    offer.waits = None
    _match(ctx.db, offer)
    ctx.db.flush()
    _answer_one(ctx.db, offer)


def _standing(record: Mapping[str, Any]) -> str:
    held = record.get("standing")
    return str(getattr(held, "value", held)).lower()


def _waiting(record: Mapping[str, Any]) -> bool:
    return _standing(record) == "waiting"


def _on_bill(record: Mapping[str, Any]) -> bool:
    return _standing(record) in ("on_bill", "advance")


def _of(record: Mapping[str, Any], what: str) -> bool:
    held = record.get("what")
    return str(getattr(held, "value", held)).lower() == what


def _waiting_invoice(record: Mapping[str, Any]) -> bool:
    return _waiting(record) and not _of(record, "advance")


def _waiting_advance(record: Mapping[str, Any]) -> bool:
    return _waiting(record) and _of(record, "advance")


def _code_field() -> ActionField:
    return ActionField(
        "their_tax_code",
        _words("code", "Tax code"),
        kind="record",
        record="tax_code",
    )


def _press(code: str, said: str, run: Any, **more: Any) -> Any:
    more.setdefault("applies_to", _waiting)
    more.setdefault("unavailable", _NOT_WAITING)
    return action(code, _words(code, said), more.pop("right", RIGHT), run, **more)


ACTIONS: Final = (
    _press(
        "use_for_visits",
        "Use it for the bill of its visits",
        use_for_visits,
        applies_to=_waiting_invoice,
        ask=(_code_field(),),
    ),
    _press(
        "draft_bill",
        "Make a draft bill",
        draft_bill,
        applies_to=_waiting_invoice,
        ask=(
            ActionField(
                "account",
                _words("account", "Cost account"),
                kind="record",
                record="account",
            ),
            _code_field(),
        ),
    ),
    _press(
        "this_bill",
        "It is this bill",
        this_bill,
        applies_to=_waiting_invoice,
        ask=(
            ActionField(
                "bill",
                _words("bill", "Bill"),
                kind="record",
                record="supplier_bill",
                required=True,
            ),
        ),
    ),
    _press(
        "make_advance",
        "Make an advance",
        make_advance,
        applies_to=_waiting_advance,
        ask=(
            ActionField(
                "paid_from",
                _words("paid_from", "Paid from"),
                kind="record",
                record="account",
                required=True,
            ),
            ActionField(
                "advance_account",
                _words("advance_account", "Advance account"),
                kind="record",
                record="account",
                required=True,
            ),
        ),
    ),
    _press(
        "refuse",
        "Refuse it",
        refuse,
        ask=(
            ActionField(
                "refused_because",
                _words("refused_because", "Why"),
                required=True,
                max_length=300,
            ),
        ),
    ),
    _press(
        "undo",
        "Undo",
        undo,
        applies_to=_on_bill,
        unavailable=_NOT_ON_BILL,
        confirm=_words("undo_confirm", "What was made of it is gone: wait again?"),
    ),
    _press(
        "not_billed_here",
        "Not billed here",
        not_billed_here,
        right=received.COMPARE,
        confirm=_words(
            "not_billed_here_confirm",
            "Have you compared with the bank: it is on no bill here?",
        ),
    ),
)

#: What a button runs besides its own right (the page asks them).
ASKED_RIGHTS: Final = (
    visits.BILL_VISITS,
    _BILL_RIGHT,
    received.COMPARE,
    _ADVANCE_RIGHT,
)


# ---------------------------------------------------------- the published list


_FIELDS: Final = (
    "invoice",
    "approval",
    "state",
    "why",
    "bill",
    "billed",
    "tax",
    "paid",
    "withheld",
    "open",
    "paid_on",
    "ahead_left",
)


def _amount(value: Any) -> str | None:
    return None if value is None else str(value)


def _said(row: Any) -> Mapping[str, Any]:
    return {
        "invoice": row.invoice,
        "approval": row.approval,
        "state": row.state,
        "why": row.why,
        "bill": row.bill,
        "billed": _amount(row.billed),
        "tax": _amount(row.tax),
        "paid": _amount(row.paid),
        "withheld": _amount(row.withheld),
        "open": _amount(row.open_amount),
        "paid_on": None if row.paid_on is None else row.paid_on.isoformat(),
        "ahead_left": _amount(row.ahead_left),
    }


def _rows_for(db: Any, principal: Any) -> Any:
    """Only the application that sent an invoice reads its answer."""
    return InvoiceAnswerShare.application == principal.application


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=InvoiceAnswerShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    deleted_at_column=None,
    rows_for=_rows_for,
)
router = publish_router(DECLARATION, fields=lambda db, principal: frozenset(_FIELDS))


__all__ = [
    "ACTIONS",
    "ASKED_RIGHTS",
    "BILLED_BEFORE",
    "DECLARATION",
    "OFFER_TYPE",
    "READ_SCOPE",
    "RESOURCE",
    "SOURCE",
    "answer",
    "job",
    "router",
    "take",
]

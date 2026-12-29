"""Work asked of vendors: a request with lines, the vendors asked, their quotes,
one chosen, the choice approved and a draft purchase order made of it. The check
that the work is done is the goods receipt; the bill is payables'.

Until a quote is chosen nothing is promised: the order goes its usual way.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer, Key, Locked, run_command
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING, Money, currency
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.record_numbers import give_numbers
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import Table, event, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session, object_session

from dotmac_procurement import documents, ports, service
from dotmac_procurement.commitments import move_with_sourcing
from dotmac_procurement.contracts import (
    STAFF_SOURCE,
    ApprovalFact,
    BidScoreInput,
    BidStatus,
    CompleteEvaluation,
    CreatePurchaseOrder,
    EvaluationCriterion,
    InvitationStatus,
    PurchaseLineInput,
    Refused,
    SourcingMethod,
    SourcingStatus,
    VendorPersonStatus,
    digest_document,
)
from dotmac_procurement.documents import record_evidence
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    BidEvaluation,
    BidLine,
    BidSubmission,
    ProcurementEvidence,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
    SourcingEventLine,
    SourcingInvitation,
    VendorPerson,
)
from dotmac_procurement.settings import OVER_ESTIMATE_PERCENT, QUOTES_SEALED
from dotmac_procurement.supplier_rules import unapproved
from dotmac_procurement.vendor_people import OWN_VENDOR, own_vendor, requests_of

_PRICE = "price"
_STAFF_SOURCE = STAFF_SOURCE
_VENDOR_SOURCE = "procurement.vendor"
#: The word the application's approval is asked under (``ports.Approval``).
AWARD = "award"
AWARD_ABOVE = "award_above_estimate"


def _session(row: Any) -> Session:
    db = object_session(row)
    assert db is not None
    return db


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _takes_quotes(request: SourcingEvent | None) -> SourcingEvent:
    """By the server's clock: after closing nothing of a quote changes."""
    if request is None or request.status != SourcingStatus.PUBLISHED:
        raise Refused("quotes are no longer taken")
    if not _aware(request.opens_at) <= datetime.now(UTC) <= _aware(request.closes_at):
        raise Refused("quotes are not being taken now")
    return request


# -- what holds on every road that writes these records -----------------------


def _quoting(db: Session, request: Any, supplier: UUID | None, person: Any) -> None:
    """Somebody from outside: a vendor of theirs that may quote, asked and not
    withdrawn."""
    found = db.scalar(
        select(VendorPerson.id)
        .join(
            SourcingInvitation,
            (SourcingInvitation.tenant_id == VendorPerson.tenant_id)
            & (SourcingInvitation.supplier_party_id == VendorPerson.supplier_id),
        )
        .where(
            VendorPerson.tenant_id == request.tenant_id,
            VendorPerson.supplier_id == supplier,
            VendorPerson.person_id == person.id,
            VendorPerson.status == VendorPersonStatus.ACTIVE,
            VendorPerson.portal,
            VendorPerson.may_quote,
            SourcingInvitation.event_id == request.id,
            SourcingInvitation.status == InvitationStatus.ASKED,
        )
        # neither ends while what they let through is being saved
        .with_for_update(read=True)
    )
    if found is None:
        raise Refused("you may not quote for this request")


def _outside(person: Any) -> bool:
    return getattr(person, "audience", STAFF) != STAFF


def _closed_request(db: Session, request_id: UUID) -> SourcingEvent | None:
    """Held, then read again: the clock is asked while nobody else can move."""
    return db.execute(
        select(SourcingEvent)
        .where(SourcingEvent.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _no_stake(db: Session, row: Any, person: Any) -> None:
    """Somebody of the staff changes nothing of a request their vendor was
    asked for, and asks no vendor of their own."""
    if isinstance(row, SourcingEvent):
        event_id = row.id
    elif isinstance(row, BidLine) and row.event_id is None:
        bid = db.get(BidSubmission, row.bid_id) or next(
            (x for x in db.new if isinstance(x, BidSubmission) and x.id == row.bid_id),
            None,
        )
        event_id = None if bid is None else bid.event_id
    else:
        event_id = row.event_id
    mine = requests_of(person.id)
    if event_id is not None and db.scalar(
        mine.where(mine.selected_columns[0] == event_id).limit(1)
    ):
        raise Refused(OWN_VENDOR)
    if isinstance(row, SourcingInvitation) and (
        why := own_vendor(db, row.tenant_id, person.id, row.supplier_party_id)
    ):
        raise Refused(why)


def _theirs_untouched(row: Any, person: Any, new: bool, gone: bool) -> None:
    """A vendor's own quote is never changed by the staff: chosen, sent back,
    awarded or withdrawn with a reason, and nothing else."""
    if new or _outside(person) or row.source_owner != _VENDOR_SOURCE:
        return
    state: Any = sa_inspect(row)
    changed = {a.key for a in state.attrs if a.history.has_changes()}
    before = state.attrs.status.history.deleted
    sent = (
        "status" in changed
        and row.status == BidStatus.SUBMITTED
        and list(before) != [BidStatus.UNDER_EVALUATION]
    )
    if (
        gone
        or changed - {"status", "withdrawn_reason"}
        or sent
        or ("status" in changed and row.status == BidStatus.DRAFT)
    ):
        raise Refused("only the vendor changes their quote; you may withdraw it")


def _status_only(row: Any) -> bool:
    """Sent out or withdrawn: its own steps, also once the request is fixed."""
    state = sa_inspect(row)
    changed = {a.key for a in state.attrs if a.history.has_changes()}
    return changed == {"status"}


def _fill(db: Session, row: Any, person: Any, new: bool, gone: bool) -> None:
    if isinstance(row, SourcingEvent):
        if new:
            row.created_by_ref = row.created_by_ref or str(person.id)
            row.method = row.method or SourcingMethod.SELECTIVE
            row.criteria_json = row.criteria_json or documents.canonical(
                [EvaluationCriterion(_PRICE, "Price", Decimal(100)).document()]
            )
            row.estimated_amount = row.estimated_amount or Decimal(0)
        return
    if isinstance(row, SourcingInvitation) and not (new or gone):
        if _status_only(row):
            return
    if isinstance(row, SourcingEventLine | SourcingInvitation):
        # a request made in this save, with lines taken from what it names
        request = db.get(SourcingEvent, row.event_id) or next(
            (
                x
                for x in db.new
                if isinstance(x, SourcingEvent) and x.id == row.event_id
            ),
            None,
        )
        if request is None or (request.status or SourcingStatus.DRAFT) != (
            SourcingStatus.DRAFT
        ):
            raise Refused("a request is fixed once it is sent out")
        if isinstance(row, SourcingInvitation) and new:
            row.supplier_ref = str(row.supplier_party_id)
            row.invited_at = datetime.now(UTC)
            row.invited_by_ref = str(person.id)
            row.request_number = request.event_number
            row.request_title = request.title
        return
    if isinstance(row, BidSubmission):
        _theirs_untouched(row, person, new, gone)
        if _outside(person):
            _quoting(
                db, db.get(SourcingEvent, row.event_id), row.supplier_party_id, person
            )
            row.source_owner = _VENDOR_SOURCE
        if not new:
            state = sa_inspect(row)
            if any(state.attrs[n].history.has_changes() for n in _GIVEN):
                _takes_quotes(db.get(SourcingEvent, row.event_id))
            return
        request = _takes_quotes(db.get(SourcingEvent, row.event_id))
        now = datetime.now(UTC)
        asked = db.scalar(
            select(SourcingInvitation.id).where(
                SourcingInvitation.tenant_id == request.tenant_id,
                SourcingInvitation.event_id == request.id,
                SourcingInvitation.supplier_party_id == row.supplier_party_id,
                SourcingInvitation.status != InvitationStatus.WITHDRAWN,
            )
        )
        if asked is None:
            raise Refused("that vendor was not asked")
        row.id = row.id or uuid4()
        row.supplier_ref = str(row.supplier_party_id)
        row.currency_code = request.currency_code
        row.request_title = request.title
        row.received_at = now
        row.total_amount = Decimal(0)
        row.source_owner = _VENDOR_SOURCE if _outside(person) else _STAFF_SOURCE
        row.typed_by = None if _outside(person) else person.id
        row.source_event_id = str(row.id)
        row.content_sha256 = digest_document({})
        return
    if isinstance(row, BidLine):
        bid = db.get(BidSubmission, row.bid_id) or next(
            (x for x in db.new if isinstance(x, BidSubmission) and x.id == row.bid_id),
            None,
        )
        if bid is None or bid.status not in (None, BidStatus.DRAFT):
            raise Refused("a quote that is sent in is fixed")
        if not _outside(person) and bid.source_owner == _VENDOR_SOURCE:
            raise Refused("only the vendor prices their quote")
        request = _takes_quotes(db.get(SourcingEvent, bid.event_id))
        if _outside(person):
            _quoting(db, request, bid.supplier_party_id, person)
            bid.source_owner = _VENDOR_SOURCE
        if gone:
            return
        line = db.get(SourcingEventLine, row.sourcing_line_id)
        if line is None or line.event_id != bid.event_id:
            raise Refused("that line is not part of this request")
        if Decimal(row.unit_price) < 0:
            raise Refused("a price cannot be negative")
        row.event_id = bid.event_id
        row.line_number = line.line_number
        row.description = line.description
        row.quantity = line.quantity
        row.line_total = (
            Money.of(Decimal(row.unit_price), currency(bid.currency_code))
            .multiply(Decimal(line.quantity))
            .amount
        )


#: What a person gives on a quote, beside its lines.
_GIVEN = ("delivery_period_days", "validity_days", "technical_proposal", "terms")

_KINDS = (
    SourcingEvent,
    SourcingEventLine,
    SourcingInvitation,
    BidSubmission,
    BidLine,
)


def _sum(db: Session, model: Any, link: str, header: Any, value: Any) -> Decimal:
    stored = db.scalars(select(model).where(getattr(model, link) == header.id))
    found = {id(x): x for x in stored}
    found.update(
        (id(x), x)
        for x in db.new
        if isinstance(x, model) and getattr(x, link) == header.id
    )
    return sum((value(x) for x in found.values() if x not in db.deleted), Decimal(0))


@event.listens_for(Session, "before_flush")
def _vendor_work(session: Session, flush_context: object, instances: object) -> None:
    """Fills what a person does not type and keeps the two totals. Only rows a
    signed-in person writes: the module's own commands write these records too."""
    rows = (*session.new, *session.dirty, *session.deleted)
    mine = sorted(
        (x for x in rows if isinstance(x, _KINDS)),
        key=lambda x: _KINDS.index(type(x)),
    )
    if not mine:
        return
    person: Any = signed_in_person(session)
    if person is None:
        return
    totals: dict[tuple[type, UUID], None] = {}
    with session.no_autoflush:
        for row in mine:
            new, gone = row in session.new, row in session.deleted
            if not (new or gone or session.is_modified(row)):
                continue
            if not _outside(person):
                _no_stake(session, row, person)
            typed = isinstance(row, SourcingEventLine | SourcingInvitation | BidLine)
            if typed or new or isinstance(row, BidSubmission):
                _fill(session, row, person, new, gone)
            if isinstance(row, SourcingEventLine):
                totals[(SourcingEvent, row.event_id)] = None
            elif isinstance(row, BidLine):
                totals[(BidSubmission, row.bid_id)] = None
        for model, record_id in totals:
            header: Any = session.get(model, record_id) or next(
                (
                    x
                    for x in session.new
                    if type(x) is model and getattr(x, "id", None) == record_id
                ),
                None,
            )
            if header is None:
                continue
            if model is SourcingEvent:
                header.estimated_amount = _sum(
                    session,
                    SourcingEventLine,
                    "event_id",
                    header,
                    lambda x: Decimal(x.target_unit_cost or 0) * Decimal(x.quantity),
                )
            else:
                header.total_amount = _sum(
                    session,
                    BidLine,
                    "bid_id",
                    header,
                    lambda x: Decimal(x.line_total or 0),
                )


# -- the steps ----------------------------------------------------------------


def _say(
    db: Session,
    row: SourcingEvent,
    what: str,
    actor: str,
    now: datetime,
    **details: Any,
) -> None:
    record_evidence(
        db,
        tenant_id=row.tenant_id,
        aggregate_kind="sourcing_event",
        aggregate_id=row.id,
        event_type=f"procurement.{what}.v1",
        occurred_at=now,
        actor_ref=actor,
        details=details,
    )


def _count(db: Session, model: Any, row: SourcingEvent, *more: Any) -> int:
    return int(
        db.scalar(
            select(func.count())
            .select_from(model)
            .where(model.tenant_id == row.tenant_id, model.event_id == row.id, *more)
        )
        or 0
    )


def _asks_the_whole_request(db: Session, row: SourcingEvent) -> None:
    """The chosen quote becomes the request's order, so every line of the
    request is asked for once, as it stands."""
    request = db.get(PurchaseRequisition, row.source_requisition_id)
    assert request is not None
    if row.currency_code != request.currency_code:
        raise Refused("quotes are asked in the request's currency")
    wanted = {
        x.id: (x.quantity, x.unit, x.item_ref)
        for x in db.scalars(
            select(PurchaseRequisitionLine).where(
                PurchaseRequisitionLine.tenant_id == row.tenant_id,
                PurchaseRequisitionLine.requisition_id == request.id,
            )
        )
    }
    asked = service._sourcing_lines(db, row.tenant_id, row.id)
    if len(asked) != len(wanted) or any(
        wanted.pop(x.source_requisition_line_id, None)
        != (x.quantity, x.unit, x.item_ref)
        for x in asked
    ):
        raise Refused("ask for the purchase request's lines, as they stand")


def _publish(locked: Locked, row: SourcingEvent, act: Act, now: datetime) -> list[Any]:
    db = _session(row)
    if not _count(db, SourcingEventLine, row):
        raise Refused("say what is asked for")
    if not _count(db, SourcingInvitation, row):
        raise Refused("say which vendors are asked")
    if row.source_requisition_id is not None:
        _asks_the_whole_request(db, row)
    row.content_sha256 = digest_document(service._event_document(db, row))
    row.amounts_sealed = bool(resolve(db, QUOTES_SEALED, tenant_id=row.tenant_id))
    row.published_at = now
    service.mark_asked(db, row)
    _say(db, row, "sourcing_event_published", locked.actor_id, now)
    return []


def _close(locked: Locked, row: SourcingEvent, act: Act, now: datetime) -> list[Any]:
    db = _session(row)
    if now < _aware(row.closes_at):
        raise Refused("quotes are taken until the closing time")
    if not _count(db, BidSubmission, row, BidSubmission.status == BidStatus.SUBMITTED):
        raise Refused("no quote was sent in")
    row.closed_at = now
    _say(db, row, "sourcing_event_closed", locked.actor_id, now)
    return []


def _cancel(locked: Locked, row: SourcingEvent, act: Act, now: datetime) -> list[Any]:
    db = _session(row)
    if _count(db, BidSubmission, row, BidSubmission.status != BidStatus.DRAFT):
        raise Refused("quotes have come in: choose one or leave it closed")
    row.closed_at = now
    _say(db, row, "sourcing_event_cancelled", locked.actor_id, now, reason=act.reason)
    return []


def _start_quote(
    locked: Locked, row: SourcingInvitation, act: Act, now: datetime
) -> list[Any]:
    """The vendor's draft with a line for each asked, waiting for its prices."""
    db = _session(row)
    request = _takes_quotes(db.get(SourcingEvent, row.event_id))
    person = signed_in_person(db)
    if person is None:
        raise Refused("a vendor's person prepares their quote")
    _quoting(db, request, row.supplier_party_id, person)
    if db.scalar(
        select(BidSubmission.id).where(
            BidSubmission.tenant_id == row.tenant_id,
            BidSubmission.event_id == request.id,
            BidSubmission.supplier_party_id == row.supplier_party_id,
        )
    ):
        raise Refused("your quote is already prepared")
    bid = BidSubmission(
        id=uuid4(),
        tenant_id=row.tenant_id,
        event_id=request.id,
        supplier_party_id=row.supplier_party_id,
    )
    bid.response_number = give_numbers(
        db, row.tenant_id, cast(Table, BidSubmission.__table__), bid.id
    )["response_number"]
    db.add(bid)
    db.flush()
    for line in db.scalars(
        select(SourcingEventLine)
        .where(
            SourcingEventLine.tenant_id == row.tenant_id,
            SourcingEventLine.event_id == request.id,
        )
        .order_by(SourcingEventLine.line_number)
    ):
        db.add(
            BidLine(
                id=uuid4(),
                tenant_id=row.tenant_id,
                bid_id=bid.id,
                sourcing_line_id=line.id,
                unit_price=Decimal(0),
            )
        )
    db.flush()
    return []


def _submit(locked: Locked, row: BidSubmission, act: Act, now: datetime) -> list[Any]:
    db = _session(row)
    request = _closed_request(db, row.event_id)
    if request is None or request.status != SourcingStatus.PUBLISHED:
        raise Refused("quotes are no longer taken")
    if datetime.now(UTC) > _aware(request.closes_at):
        raise Refused("the closing time has passed")
    asked = set(
        db.scalars(
            select(SourcingEventLine.id).where(
                SourcingEventLine.tenant_id == row.tenant_id,
                SourcingEventLine.event_id == request.id,
            )
        )
    )
    lines = db.scalars(
        select(BidLine)
        .where(BidLine.tenant_id == row.tenant_id, BidLine.bid_id == row.id)
        .order_by(BidLine.line_number)
    ).all()
    if (
        {x.sourcing_line_id for x in lines} != asked
        or len(lines) != len(asked)
        or any(not x.unit_price for x in lines)
    ):
        raise Refused("price every line that is asked, once")
    row.submitted_at = now
    row.content_sha256 = digest_document(
        [
            str(row.supplier_party_id),
            row.currency_code,
            [[str(x.sourcing_line_id), str(x.unit_price)] for x in lines],
        ]
    )
    # what was sent stays, however often it is taken back and sent again
    _say(
        db,
        request,
        "quote_sent",
        locked.actor_id,
        now,
        quote_id=row.id,
        vendor_id=row.supplier_party_id,
        currency=row.currency_code,
        total=str(row.total_amount),
        lines=[[x.line_number, str(x.unit_price)] for x in lines],
    )
    return []


def _take_back(
    locked: Locked, row: BidSubmission, act: Act, now: datetime
) -> list[Any]:
    """Until closing it may be changed and sent in again; history keeps both."""
    _takes_quotes(_closed_request(_session(row), row.event_id))
    row.submitted_at = None
    row.withdrawn_reason = None  # history keeps it
    return []


def _withdraw(locked: Locked, row: BidSubmission, act: Act, now: datetime) -> list[Any]:
    """Out of the running; the vendor reads why."""
    row.withdrawn_reason = act.reason[:1000]
    request = _session(row).get(SourcingEvent, row.event_id)
    assert request is not None
    _say(
        _session(row),
        request,
        "quote_withdrawn",
        locked.actor_id,
        now,
        quote_id=row.id,
        reason=act.reason,
    )
    return []


def _went_out(db: Session, request_id: UUID) -> datetime | None:
    request = db.get(SourcingEvent, request_id)
    return None if request is None else request.opens_at or request.created_at


def _choose(locked: Locked, row: BidSubmission, act: Act, now: datetime) -> list[Any]:
    """Scored on price; the reason says why this one."""
    db = _session(row)
    if why := own_vendor(
        db,
        row.tenant_id,
        locked.actor_id,
        row.supplier_party_id,
        _went_out(db, row.event_id),
    ):
        raise Refused(why)
    if why := unapproved(db, row.tenant_id, row.supplier_party_id):
        raise Refused(why)
    request = db.get(SourcingEvent, row.event_id)
    if request is not None and request.status == SourcingStatus.PUBLISHED:
        raise Refused("Close the request for quotes first, then choose.")
    if request is not None and request.status != SourcingStatus.CLOSED:
        raise Refused(
            "This request for quotes is not waiting for a choice. "
            "Open it to see where it stands."
        )
    bids = db.scalars(
        select(BidSubmission).where(
            BidSubmission.tenant_id == row.tenant_id,
            BidSubmission.event_id == row.event_id,
            BidSubmission.status == BidStatus.SUBMITTED,
        )
    ).all()
    lowest = min(Decimal(x.total_amount) for x in bids)
    scores = tuple(
        BidScoreInput(
            x.id,
            {
                _PRICE: Decimal(100)
                if not x.total_amount
                else (lowest * 100 / Decimal(x.total_amount)).quantize(
                    Decimal("0.0001"), rounding=DEFAULT_ROUNDING
                )
            },
        )
        for x in bids
    )
    service.complete_evaluation(
        db,
        scope=TenantScope(row.tenant_id),
        event_id=row.event_id,
        command=CompleteEvaluation(
            selected_bid_id=row.id,
            bid_scores=scores,
            evaluated_by_ref=locked.actor_id,
            evaluated_at=now,
            report=act.reason,
        ),
    )
    return []


def _evaluation(db: Session, request: SourcingEvent) -> BidEvaluation:
    found = db.scalar(
        select(BidEvaluation)
        .where(
            BidEvaluation.tenant_id == request.tenant_id,
            BidEvaluation.event_id == request.id,
            BidEvaluation.set_aside_at.is_(None),
        )
        .with_for_update()
    )
    if found is None:
        raise Refused("no quote is chosen")
    return found


def _award(locked: Locked, row: SourcingEvent, act: Act, now: datetime) -> list[Any]:
    """The approved choice, and the draft purchase order of it."""
    db = _session(row)
    scope = TenantScope(row.tenant_id)
    evaluation = _evaluation(db, row)
    award = service.apply_award_approval(
        db,
        scope=scope,
        evaluation_id=evaluation.id,
        fact=ApprovalFact(
            decision_ref=evaluation.approval_decision_ref or str(row.id),
            subject_type="procurement.sourcing_award",
            subject_id=evaluation.id,
            content_sha256=evaluation.content_sha256,
            approved_at=now,
        ),
    )
    bid = db.get(BidSubmission, award.bid_id)
    assert bid is not None
    money = currency(bid.currency_code)
    asked = {x.id: x for x in service._sourcing_lines(db, row.tenant_id, row.id)}
    lines = db.scalars(
        select(BidLine)
        .where(BidLine.tenant_id == row.tenant_id, BidLine.bid_id == bid.id)
        .order_by(BidLine.line_number)
    ).all()
    number = give_numbers(
        db, row.tenant_id, cast(Table, PurchaseOrder.__table__), row.id
    )
    wanted = {}
    if row.source_requisition_id is not None:
        wanted = {
            x.id: x
            for x in db.scalars(
                select(PurchaseRequisitionLine).where(
                    PurchaseRequisitionLine.tenant_id == row.tenant_id,
                    PurchaseRequisitionLine.requisition_id == row.source_requisition_id,
                )
            )
        }
    of_request = [
        wanted.get(asked[x.sourcing_line_id].source_requisition_line_id) for x in lines
    ]
    order = service.create_purchase_order(
        db,
        scope=scope,
        command=CreatePurchaseOrder(
            order_number=number["order_number"],
            supplier_ref=bid.supplier_ref,
            ordered_on=company_day(db, row.tenant_id, now),
            currency_code=bid.currency_code,
            lines=tuple(
                PurchaseLineInput(
                    description=x.description,
                    quantity=x.quantity,
                    unit=asked[x.sourcing_line_id].unit,
                    unit_price=Money.of(x.unit_price, money),
                    tax=Money.zero(money),
                    item_ref=asked[x.sourcing_line_id].item_ref,
                    expense_ref=None if from_ is None else from_.expense_ref,
                    cost_center_ref=None if from_ is None else from_.cost_center_ref,
                    subject_ref=None if from_ is None else from_.subject_ref,
                )
                for x, from_ in zip(lines, of_request, strict=True)
            ),
            source_requisition_id=row.source_requisition_id,
            created_by_ref=locked.actor_id,
            source_evaluation_id=evaluation.id,
            terms=row.terms,
        ),
        recorded_at=now,
    )
    order.supplier_party_id = bid.supplier_party_id
    if row.project_id is not None:
        # without one, the order keeps the purchase request's
        order.project_id, order.project_name = row.project_id, row.project_name
    made = db.scalars(
        select(PurchaseOrderLine)
        .where(
            PurchaseOrderLine.tenant_id == row.tenant_id,
            PurchaseOrderLine.order_id == order.id,
        )
        .order_by(PurchaseOrderLine.line_number)
    ).all()
    for ordered, quoted in zip(made, lines, strict=True):
        source = asked[quoted.sourcing_line_id]
        ordered.item_id = source.item_id
        ordered.asset_category_id = source.asset_category_id
        ordered.asset_category_name = source.asset_category_name
    db.flush()
    return []


def _again(locked: Locked, row: SourcingEvent, act: Act, now: datetime) -> list[Any]:
    db = _session(row)
    _evaluation(db, row).set_aside_at = now
    for bid in db.scalars(
        select(BidSubmission).where(
            BidSubmission.tenant_id == row.tenant_id,
            BidSubmission.event_id == row.id,
            BidSubmission.status == BidStatus.UNDER_EVALUATION,
        )
    ):
        bid.status = BidStatus.SUBMITTED
    _say(db, row, "bid_choice_sent_back", locked.actor_id, now, reason=act.reason)
    return []


_LOG = (ProcurementEvidence,)
REQUEST_ACTIONS = actions_of(
    SourcingEvent,
    module=module,
    steps={
        "publish": Step(
            rule=_publish, writes=(SourcingInvitation, *_LOG), person_only=True
        ),
        "close": Step(rule=_close, writes=_LOG),
        "cancel": Step(rule=_cancel, writes=_LOG),
        "approve": Step(
            rule=_award,
            writes=(
                BidEvaluation,
                BidSubmission,
                PurchaseOrder,
                PurchaseOrderLine,
                ProcurementEvidence,
            ),
            person_only=True,
        ),
        "send_back": Step(rule=_again, writes=(BidEvaluation, BidSubmission, *_LOG)),
    },
)
INVITATION_ACTIONS = actions_of(
    SourcingInvitation,
    module=module,
    steps={"start_quote": Step(rule=_start_quote, writes=(BidSubmission, BidLine))},
)


def _request_of(db: Session, tenant_id: UUID, quote_id: UUID) -> dict[type, Any]:
    """The quote's request is held before the quote, on every step."""
    event = db.scalar(
        select(BidSubmission.event_id).where(
            BidSubmission.tenant_id == tenant_id, BidSubmission.id == quote_id
        )
    )
    return {} if event is None else {SourcingEvent: [event]}


QUOTE_ACTIONS = actions_of(
    BidSubmission,
    module=module,
    steps={
        "submit": Step(rule=_submit, also=_request_of, writes=_LOG),
        "take_back": Step(rule=_take_back, also=_request_of),
        "withdraw": Step(rule=_withdraw, also=_request_of, writes=_LOG),
        "choose": Step(
            rule=_choose,
            also=_request_of,
            writes=(SourcingEvent, BidEvaluation, *_LOG),
            person_only=True,
        ),
    },
)


def _asked_as(db: Session, request: SourcingEvent, bid: Any) -> tuple[str, str]:
    """What the choice is asked as: above the purchase request's estimate, or
    without one, it says both amounts."""
    if request.source_requisition_id is None:
        return AWARD, ""
    wanted = db.get(PurchaseRequisition, request.source_requisition_id)
    assert wanted is not None
    quoted = f"quote {bid.total_amount:,.2f} {bid.currency_code}"
    unpriced = db.scalar(
        select(PurchaseRequisitionLine.id)
        .where(
            PurchaseRequisitionLine.tenant_id == request.tenant_id,
            PurchaseRequisitionLine.requisition_id == wanted.id,
            PurchaseRequisitionLine.estimated_unit_cost == 0,
        )
        .limit(1)
    )
    if unpriced is not None:
        return AWARD_ABOVE, f"{quoted}, no estimate"
    percent = resolve(db, OVER_ESTIMATE_PERCENT, tenant_id=request.tenant_id)
    estimate = wanted.total_estimated_amount
    if bid.total_amount * 100 <= estimate * (100 + percent):
        return AWARD, ""
    return AWARD_ABOVE, f"{quoted}, estimate {estimate:,.2f}"


def _choose_and_ask(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, QUOTE_ACTIONS["choose"], Act(record_id, reason), key)
        if answer.outcome == DONE:
            bid = ctx.db.get(BidSubmission, record_id)
            assert bid is not None
            request = ctx.db.get(SourcingEvent, bid.event_id)
            assert request is not None
            evaluation = _evaluation(ctx.db, request)
            subject, note = _asked_as(ctx.db, request, bid)
            evaluation.approval_decision_ref = ports.approval().ask(
                ctx,
                subject,
                request.id,
                evaluation.content_sha256,
                key.value,
                note,
            )
            ctx.db.flush()
    return answer


def _approve(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    with conflict_savepoint(ctx.db):
        if not ctx.can(REQUEST_ACTIONS["approve"].permission):
            raise Refused("you may not approve this choice")
        request = ctx.db.get(SourcingEvent, record_id)
        if request is None or request.tenant_id != ctx.tenant_id:
            raise Refused("the quote request was not found")
        evaluation = _evaluation(ctx.db, request)
        # before the vote is taken, not only when the last one is in
        if why := _own_choice(ctx, record_id):
            raise Refused(why)
        if not ports.approval().approved(
            ctx,
            AWARD,
            record_id,
            evaluation.approval_decision_ref,
            evaluation.content_sha256,
            key.value,
        ):
            # the vote is kept; others are still to decide
            return Answer(DONE, record_id, None, None, SourcingStatus.EVALUATED)
        return run_command(ctx, REQUEST_ACTIONS["approve"], Act(record_id, reason), key)


def _own_choice(ctx: ListContext, record_id: UUID) -> str | None:
    supplier = ctx.db.scalar(
        select(BidSubmission.supplier_party_id)
        .join(BidEvaluation, BidEvaluation.selected_bid_id == BidSubmission.id)
        .where(
            BidEvaluation.tenant_id == ctx.tenant_id,
            BidEvaluation.event_id == record_id,
            # a round set aside chose nobody
            BidEvaluation.set_aside_at.is_(None),
        )
    )
    since = _went_out(ctx.db, record_id)
    return own_vendor(ctx.db, ctx.tenant_id, ctx.actor_id, supplier, since)


def _not_choose(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    bid = ctx.db.get(BidSubmission, record_id)
    supplier = None if bid is None else bid.supplier_party_id
    since = None if bid is None else _went_out(ctx.db, bid.event_id)
    return own_vendor(ctx.db, ctx.tenant_id, ctx.actor_id, supplier, since) or plain()


def _not_approve(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return _own_choice(ctx, record_id) or plain()


def _with_its_request(
    ctx: ListContext,
    action: str,
    record_id: UUID,
    key: Key,
    reason: str,
) -> Answer:
    """Asking for quotes marks the purchase request as being sourced, and
    cancelling gives it back, in the same save."""
    request = ctx.db.get(SourcingEvent, record_id)
    if request is None or request.tenant_id != ctx.tenant_id:
        raise Refused("the quote request was not found")
    source = request.source_requisition_id
    sourced = request.status == SourcingStatus.PUBLISHED
    move = {"publish": "source", "cancel": "reopen"}[action]
    moves = source is not None and (action == "publish" or sourced)
    right = f"procurement.purchase_request.{move}"
    if moves and not ctx.can(right):
        raise Refused(
            "Nothing was changed. You also need the right to move the purchase "
            "request this asks for."
        )
    with conflict_savepoint(ctx.db):
        answer = run_command(ctx, REQUEST_ACTIONS[action], Act(record_id, reason), key)
        if answer.outcome == DONE and moves:
            assert source is not None
            move_with_sourcing(
                ctx, move, source, record_id, Key(key.kind, f"{key.value}:request")
            )
    return answer


def _publish_road(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    return _with_its_request(ctx, "publish", record_id, key, reason)


def _cancel_road(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    return _with_its_request(ctx, "cancel", record_id, key, reason)


carried_by(SourcingEvent, "publish", _publish_road)
carried_by(SourcingEvent, "cancel", _cancel_road)
carried_by(BidSubmission, "choose", _choose_and_ask, why_not=_not_choose)
carried_by(SourcingEvent, "approve", _approve, why_not=_not_approve)

__all__ = ["AWARD", "QUOTE_ACTIONS", "REQUEST_ACTIONS"]


@event.listens_for(VendorPerson.status, "set")
def _ending(row: VendorPerson, value: Any, before: Any, initiator: Any) -> None:
    """When somebody stopped belonging, on whatever road."""
    if value == VendorPersonStatus.ENDED and before != value:
        row.ended_at = datetime.now(UTC)

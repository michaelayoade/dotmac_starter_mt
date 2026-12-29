"""Requests and orders: every change of their status, one road each.

A person's steps (submit, approve, send back, reject, close, cancel) are
commands of this module; page, API, bulk and the approvals inbox go by them.
What other records do to them is done inside those records' own commands: a
receipt or a return counts goods on the order here, a sourcing event moves its
request, and an approved change order rewrites its order.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import DONE, Answer, Key, Locked, run_command
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_procurement import budget, documents, ports
from dotmac_procurement.contracts import (
    ORDERS_STILL_COMING,
    BudgetAuthorizationFact,
    ContractError,
    PurchaseOrderStatus,
    Refused,
    SourcingStatus,
    digest_document,
)
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    MaterialRelease,
    ProcurementEvidence,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    ReceiptObservationRecord,
    SourcingEvent,
)
from dotmac_procurement.releases import ask_release
from dotmac_procurement.settings import OVER_RECEIPT_PERCENT
from dotmac_procurement.supplier_rules import check_order
from dotmac_procurement.vendor_people import own_vendor

_budget: ContextVar[BudgetAuthorizationFact | None] = ContextVar(
    "dotmac_procurement_budget", default=None
)
#: The key of the press of "Authorise budget": the reference of what it records.
_press: ContextVar[str] = ContextVar("dotmac_procurement_budget_press", default="")
_event: ContextVar[UUID | None] = ContextVar(
    "dotmac_procurement_sourcing", default=None
)
#: How far above the order goods may come in, read before the command locks.
#: Nothing above it unless a caller has read the setting.
_allowance: ContextVar[Decimal] = ContextVar(
    "dotmac_procurement_over", default=Decimal(0)
)


@contextmanager
def _held(variable: ContextVar[Any], value: Any) -> Iterator[None]:
    token = variable.set(value)
    try:
        yield
    finally:
        variable.reset(token)


@contextmanager
def receiving_within(ctx: ListContext) -> Iterator[None]:
    over = Decimal(resolve(ctx.db, OVER_RECEIPT_PERCENT, tenant_id=ctx.tenant_id))
    with _held(_allowance, over):
        yield


# ---------------------------------------------------------------- what is locked


def _ids(db: Session, model: Any, tenant_id: UUID, *where: Any) -> list[UUID]:
    return list(
        db.scalars(select(model.id).where(model.tenant_id == tenant_id, *where))
    )


def _request_also(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        PurchaseRequisitionLine: _ids(
            db,
            PurchaseRequisitionLine,
            tenant_id,
            PurchaseRequisitionLine.requisition_id == record_id,
        ),
        SourcingEvent: _ids(
            db,
            SourcingEvent,
            tenant_id,
            SourcingEvent.source_requisition_id == record_id,
        ),
        PurchaseOrder: _ids(
            db,
            PurchaseOrder,
            tenant_id,
            PurchaseOrder.source_requisition_id == record_id,
        ),
        ProcurementEvidence: documents.evidence_ids(db, tenant_id, record_id),
    }


def _order_also(
    db: Session, tenant_id: UUID, record_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    return {
        PurchaseOrderLine: _ids(
            db,
            PurchaseOrderLine,
            tenant_id,
            PurchaseOrderLine.order_id == record_id,
        ),
        ProcurementEvidence: documents.evidence_ids(db, tenant_id, record_id),
    }


def _evidence(
    locked: Locked,
    kind: str,
    record: Any,
    event: str,
    now: datetime,
    details: dict[str, object],
    *,
    source_ref: str | None = None,
) -> ProcurementEvidence:
    return documents.next_evidence(
        locked.all(ProcurementEvidence),
        tenant_id=locked.tenant_id,
        aggregate_kind=kind,
        aggregate_id=record.id,
        event_type=f"procurement.{event}.v1",
        occurred_at=now,
        actor_ref=locked.actor_id,
        source_ref=source_ref,
        details=details,
    )


# ---------------------------------------------------------------- purchase request


def _has_lines(model: type) -> Any:
    def blocked(locked: Locked, record: Any) -> str | None:
        return None if locked.all(model) else "Add a line."

    return blocked


def _submit_request(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    row.content_sha256 = digest_document(
        documents.requisition_document(row, locked.all(PurchaseRequisitionLine))
    )
    row.submitted_at = now
    said = {"content_sha256": row.content_sha256}
    said |= _budgeted(locked, row, PurchaseRequisitionLine, budget.request_said)
    return [_evidence(locked, "requisition", row, "requisition_submitted", now, said)]


def _budget_judge(locked: Locked, row: Any) -> str | None:
    fact = _budget.get()
    if fact is None:
        # a person's press says it itself; nothing else may say nothing
        return None if _press.get() else "The budget's owner records this."
    try:
        fact.require_matches(
            subject_id=row.id,
            content_sha256=row.content_sha256 or "",
            required_amount=Money.of(
                row.total_estimated_amount, currency(row.currency_code)
            ),
        )
    except ContractError as refused:
        return str(refused)
    return None


def _authorize(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    # a budget's keeper brought a fact, or the press is the fact: for what was
    # sent and its amount, which only a send back can change (it clears this)
    fact = _budget.get() or BudgetAuthorizationFact(
        authorization_ref=f"press:{_press.get()}"[:255],
        subject_id=row.id,
        content_sha256=row.content_sha256,
        authorized_amount=Money.of(
            row.total_estimated_amount, currency(row.currency_code)
        ),
        authorized_at=now,
    )
    row.budget_authorization_ref = fact.authorization_ref
    row.budget_authorized_at = fact.authorized_at
    return [
        _evidence(
            locked,
            "requisition",
            row,
            "requisition_budget_authorized",
            now,
            {"content_sha256": fact.content_sha256},
            source_ref=fact.authorization_ref,
        )
    ]


def _budgeted(locked: Locked, row: Any, lines: type, judge: Any) -> dict[str, object]:
    """Over budget refuses or warns, as the budget's keeper is set; the warning
    stays with the step's evidence."""
    db = object_session(row)
    assert db is not None
    budget.one_at_a_time(db, locked.tenant_id)
    warning = judge(db, row, locked.all(lines))
    return {"budget": warning} if warning else {}


def _said(event: str, kind: str, more: Mapping[str, object] | None = None) -> Any:
    """A step that only leaves its evidence, with the reason if one was given."""

    def rule(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
        said: dict[str, object] = {"content_sha256": row.content_sha256}
        said.update(more or {})
        if act.reason:
            said["reason"] = act.reason
        return [_evidence(locked, kind, row, event, now, said)]

    return rule


def _approve_request(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    row.approved_at = now
    warned = _budgeted(locked, row, PurchaseRequisitionLine, budget.request_said)
    return _said("requisition_approved", "requisition", warned)(locked, row, act, now)


def _send_request_back(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    added = _said("requisition_sent_back", "requisition")(locked, row, act, now)
    # asked again at the next submit
    row.approval_decision_ref = None
    row.budget_authorization_ref = None
    row.budget_authorized_at = None
    return added


def _request_in_use(locked: Locked, row: Any) -> str | None:
    over = (SourcingStatus.AWARDED, SourcingStatus.CANCELLED)
    if any(x.status not in over for x in locked.all(SourcingEvent)):
        return "A sourcing event of this request is running."
    # received and closed orders don't: what was left off them can be ended
    if any(x.status in ORDERS_STILL_COMING for x in locked.all(PurchaseOrder)):
        return "A purchase order of this request stands."
    return None


def _from_sourcing(locked: Locked, row: Any) -> str | None:
    named = _event.get()
    if any(
        x.id == named and x.source_requisition_id == row.id
        for x in locked.all(SourcingEvent)
    ):
        return None
    return "This goes with the sourcing event."


_WRITES = (ProcurementEvidence,)

REQUISITION_ACTIONS = actions_of(
    PurchaseRequisition,
    module=module,
    steps={
        "submit": Step(
            writes=_WRITES,
            also=_request_also,
            blocked=_has_lines(PurchaseRequisitionLine),
            rule=_submit_request,
        ),
        "authorize_budget": Step(
            writes=_WRITES,
            also=_request_also,
            blocked=_budget_judge,
            rule=_authorize,
            person_only=True,
        ),
        "approve": Step(
            writes=_WRITES,
            also=_request_also,
            rule=_approve_request,
            person_only=True,
        ),
        "send_back": Step(writes=_WRITES, also=_request_also, rule=_send_request_back),
        "reject": Step(
            writes=_WRITES,
            also=_request_also,
            rule=_said("requisition_rejected", "requisition"),
        ),
        "cancel": Step(
            writes=_WRITES,
            also=_request_also,
            blocked=_request_in_use,
            rule=_said("requisition_cancelled", "requisition"),
        ),
        # the sourcing event moves these: no person is shown a button
        "source": Step(also=_request_also, blocked=_from_sourcing, ground_only=True),
        "reopen": Step(also=_request_also, blocked=_from_sourcing, ground_only=True),
    },
)


# ---------------------------------------------------------------- purchase order


def _submit_order(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    db = object_session(row)
    assert db is not None
    # an approval or a contract may have ended since the draft was made
    check_order(db, row)
    row.content_sha256 = digest_document(
        documents.order_document(row, locked.all(PurchaseOrderLine))
    )
    row.submitted_at = now
    said = {"content_sha256": row.content_sha256}
    said |= _budgeted(locked, row, PurchaseOrderLine, budget.order_said)
    return [
        _evidence(locked, "purchase_order", row, "purchase_order_submitted", now, said)
    ]


def _approve_order(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    db = object_session(row)
    assert db is not None
    if why := own_vendor(
        db, row.tenant_id, locked.actor_id, row.supplier_party_id, row.created_at
    ):
        raise Refused(why)
    # approving is what makes the order count: asked again
    check_order(db, row)
    row.approved_at = now
    warned = _budgeted(locked, row, PurchaseOrderLine, budget.order_said)
    return _said("purchase_order_approved", "purchase_order", warned)(
        locked, row, act, now
    )


def _send_order_back(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    added = _said("purchase_order_sent_back", "purchase_order")(locked, row, act, now)
    row.approval_decision_ref = None
    return added


def _nothing_received(locked: Locked, row: Any) -> str | None:
    if any(x.quantity_received > 0 for x in locked.all(PurchaseOrderLine)):
        return "Goods of this order are received."
    return None


def _not_cancellable(locked: Locked, row: Any) -> str | None:
    """Goods received, or money that stands on it: a bill, an advance, a
    contractor's paper. Read only: the order is held, their records never."""
    if said := _nothing_received(locked, row):
        return said
    if not ports.holders_known():
        return None
    db = object_session(row)
    assert db is not None
    held = ports.holders(db, row.tenant_id, row.id)
    if not held:
        return None
    if len(held) == 1:
        said = f"{held[0]} stands on this order: take it back first."
    else:
        named = f"{', '.join(held[:-1])} and {held[-1]}"
        said = f"{named} stand on this order: take them back first."
    # the first letter only: a number keeps its own capitals
    return said[0].upper() + said[1:]


def _close_order(locked: Locked, row: Any, act: Act, now: datetime) -> list[Any]:
    row.closed_at = now
    return _said("purchase_order_closed", "purchase_order")(locked, row, act, now)


ORDER_ACTIONS = actions_of(
    PurchaseOrder,
    module=module,
    steps={
        "ask_release": Step(writes=(MaterialRelease,), rule=ask_release),
        "submit": Step(
            writes=_WRITES,
            also=_order_also,
            blocked=_has_lines(PurchaseOrderLine),
            rule=_submit_order,
        ),
        "approve": Step(
            writes=_WRITES,
            also=_order_also,
            rule=_approve_order,
            person_only=True,
        ),
        "send_back": Step(writes=_WRITES, also=_order_also, rule=_send_order_back),
        "cancel": Step(
            writes=_WRITES,
            also=_order_also,
            blocked=_not_cancellable,
            rule=_said("purchase_order_cancelled", "purchase_order"),
        ),
        "close": Step(writes=_WRITES, also=_order_also, rule=_close_order),
    },
)


# ---------------------------------------------------- goods counted on the order
# Used inside a receipt's or a return's own command, on the rows it locked.


def received_status(lines: Iterable[Any]) -> PurchaseOrderStatus:
    lines = list(lines)
    if not any(x.quantity_received for x in lines):
        return PurchaseOrderStatus.APPROVED
    if all(x.quantity_received >= x.quantity_ordered for x in lines):
        return PurchaseOrderStatus.RECEIVED
    return PurchaseOrderStatus.PARTIALLY_RECEIVED


def why_not_in(locked: Locked, quantities: Mapping[UUID, Decimal]) -> str | None:
    """Why these may not come in: more than ordered, within the percentage."""
    lines = {x.id: x for x in locked.all(PurchaseOrderLine)}
    over = _allowance.get()
    for line_id, quantity in quantities.items():
        line = lines.get(line_id)
        if line is None:
            return "A line belongs to another order."
        total = line.quantity_received + quantity
        if total > line.quantity_ordered and total * 100 > line.quantity_ordered * (
            100 + over
        ):
            return "More would come in than was ordered."
    return None


def why_not_out(locked: Locked, quantities: Mapping[UUID, Decimal]) -> str | None:
    order = locked.one(PurchaseOrder)
    if order is None or order.status == PurchaseOrderStatus.CLOSED:
        return "The order is closed."
    lines = {x.id: x for x in locked.all(PurchaseOrderLine)}
    for line_id, quantity in quantities.items():
        line = lines.get(line_id)
        if line is None or line.quantity_received < quantity:
            return "More would be taken back than was received."
    return None


def count_goods(
    locked: Locked,
    quantities: Mapping[UUID, Decimal],
    now: datetime,
    *,
    source_owner: str,
    source_event_id: str,
) -> list[Any]:
    """Goods came in: on the lines, on the order's status, and on record."""
    order = locked.one(PurchaseOrder)
    lines = {x.id: x for x in locked.all(PurchaseOrderLine)}
    assert order is not None
    for line_id, quantity in quantities.items():
        lines[line_id].quantity_received += quantity
    order.status = received_status(lines.values())
    said = [
        {"order_line_id": str(line), "quantity_received": str(quantity)}
        for line, quantity in sorted(quantities.items(), key=lambda x: str(x[0]))
    ]
    digest = digest_document(
        {"source": f"{source_owner}:{source_event_id}", "lines": said}
    )
    return [
        ReceiptObservationRecord(
            tenant_id=locked.tenant_id,
            order_id=order.id,
            source_owner=source_owner,
            source_event_id=source_event_id,
            observed_at=now,
            payload_sha256=digest,
            lines_json=documents.canonical(said),
        ),
        _evidence(
            locked,
            "purchase_order",
            order,
            "purchase_receipt_observed",
            now,
            {"payload_sha256": digest, "status": order.status.value},
            source_ref=f"{source_owner}:{source_event_id}",
        ),
    ]


def take_goods_back(
    locked: Locked, quantities: Mapping[UUID, Decimal], now: datetime, reason: str
) -> list[Any]:
    order = locked.one(PurchaseOrder)
    lines = {x.id: x for x in locked.all(PurchaseOrderLine)}
    assert order is not None
    for line_id, quantity in quantities.items():
        lines[line_id].quantity_received -= quantity
    order.status = received_status(lines.values())
    return [
        _evidence(
            locked,
            "purchase_order",
            order,
            "purchase_receipt_withdrawn",
            now,
            {"reason": reason},
        )
    ]


# ---------------------------------------------------- submit, approve, outsiders


def _record(ctx: ListContext, model: type, record_id: UUID) -> Any:
    row: Any = ctx.db.get(model, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise Refused("the record was not found")
    return row


def _own_order(ctx: ListContext, record_id: UUID) -> str | None:
    row = _record(ctx, PurchaseOrder, record_id)
    return own_vendor(
        ctx.db, ctx.tenant_id, ctx.actor_id, row.supplier_party_id, row.created_at
    )


def _not_approve_order(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return _own_order(ctx, record_id) or plain()


def _asking(model: type, subject: str, command: Any) -> Any:
    """Submit and ask the approval of exactly what was submitted, in one save."""

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        with conflict_savepoint(ctx.db):
            answer = run_command(ctx, command, Act(record_id), key)
            if answer.outcome == DONE:
                row = _record(ctx, model, record_id)
                row.approval_decision_ref = ports.approval().ask(
                    ctx,
                    subject,
                    record_id,
                    f"sha256:{row.content_sha256}",
                    key.value,
                )
                ctx.db.flush()
        return answer

    return run


def _deciding(model: type, subject: str, command: Any, waiting: tuple[str, ...]) -> Any:
    """This person's yes; the step happens once everyone asked has said it."""

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        row = _record(ctx, model, record_id)
        # before the vote is taken, not only when the last one is in
        if why := _own_order(ctx, record_id) if model is PurchaseOrder else None:
            raise Refused(why)
        with conflict_savepoint(ctx.db):
            if row.status.value in waiting and not ports.approval().approved(
                ctx,
                subject,
                record_id,
                row.approval_decision_ref,
                f"sha256:{row.content_sha256}",
                key.value,
            ):
                # the vote is kept; others are still to decide
                return Answer(DONE, record_id, None, None, row.status)
            return run_command(ctx, command, Act(record_id), key)

    return run


# ---------------------------------------------------- "Authorise budget"

_SOMEBODY_ELSE = "Somebody else must authorise the budget of your own request."


def _own_budget(ctx: ListContext, record_id: UUID) -> str | None:
    """Why this person may not: the request is their own (they sent it) and a
    second person is asked for, as for approving it."""
    if not ports.second_person(ctx, "requisition"):
        return None
    sent = ctx.db.scalar(
        select(ProcurementEvidence.actor_ref)
        .where(
            ProcurementEvidence.tenant_id == ctx.tenant_id,
            ProcurementEvidence.aggregate_id == record_id,
            ProcurementEvidence.event_type == "procurement.requisition_submitted.v1",
        )
        .order_by(ProcurementEvidence.sequence.desc())
        .limit(1)
    )
    return _SOMEBODY_ELSE if sent == ctx.actor_id else None


def _not_authorize_budget(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    if why := _own_budget(ctx, record_id):
        return why
    with _held(_press, "offered"):
        return plain()


def _authorizing(command: Any) -> Any:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        if why := _own_budget(ctx, record_id):
            raise Refused(why)
        with _held(_press, key.value):
            return run_command(ctx, command, Act(record_id), key)

    return run


carried_by(
    PurchaseRequisition,
    "authorize_budget",
    _authorizing(REQUISITION_ACTIONS["authorize_budget"]),
    why_not=_not_authorize_budget,
    moves_value=False,
)
carried_by(
    PurchaseRequisition,
    "submit",
    _asking(PurchaseRequisition, "requisition", REQUISITION_ACTIONS["submit"]),
    moves_value=False,
)
carried_by(
    PurchaseRequisition,
    "approve",
    _deciding(
        PurchaseRequisition,
        "requisition",
        REQUISITION_ACTIONS["approve"],
        ("submitted", "budget_verified"),
    ),
    moves_value=False,
)
carried_by(
    PurchaseOrder,
    "submit",
    _asking(PurchaseOrder, "purchase_order", ORDER_ACTIONS["submit"]),
    moves_value=False,
)
carried_by(
    PurchaseOrder,
    "approve",
    _deciding(
        PurchaseOrder,
        "purchase_order",
        ORDER_ACTIONS["approve"],
        ("pending_approval",),
    ),
    moves_value=False,
    why_not=_not_approve_order,
)


def authorize_budget(
    ctx: ListContext,
    requisition_id: UUID,
    fact: BudgetAuthorizationFact,
    *,
    key: Key,
) -> Answer:
    """The budget's owner says the money is there, for exactly this content."""
    with _held(_budget, fact):
        return run_command(
            ctx,
            REQUISITION_ACTIONS["authorize_budget"],
            Act(requisition_id),
            key,
        )


def move_with_sourcing(
    ctx: ListContext, code: str, requisition_id: UUID, event_id: UUID, key: Key
) -> Answer:
    """``source`` or ``reopen``, from the sourcing event's own save."""
    with _held(_event, event_id):
        return run_command(ctx, REQUISITION_ACTIONS[code], Act(requisition_id), key)


__all__ = [
    "ORDER_ACTIONS",
    "REQUISITION_ACTIONS",
    "authorize_budget",
    "count_goods",
    "move_with_sourcing",
    "receiving_within",
    "take_goods_back",
    "why_not_in",
    "why_not_out",
]

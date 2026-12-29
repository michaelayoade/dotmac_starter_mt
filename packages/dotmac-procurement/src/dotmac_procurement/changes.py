"""Change orders: an approved order changes only by one, and only when the change
is approved. What was received, waits in a receipt or is billed stays."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid5

from dotmac_kernel.commands import DONE, Answer, Key, Locked, run_command
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import Act, Step, actions_of, carried_by
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from dotmac_procurement import budget, documents, ports
from dotmac_procurement.commitments import received_status
from dotmac_procurement.contracts import (
    ChangeStatus,
    PurchaseOrderStatus,
    ReceiptStatus,
    Refused,
    digest_document,
)
from dotmac_procurement.forms import applying_change
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    ProcurementEvidence,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseOrderChangeLine,
    PurchaseOrderLine,
)
from dotmac_procurement.supplier_rules import check_order
from dotmac_procurement.vendor_people import own_vendor

#: What the order's database guard is told while a change is written.
_SETTING = "dotmac.purchase_order_change"


def _content(ctx: ListContext, change_id: UUID) -> str:
    """What an approver decides: every line of the change."""
    lines = ctx.db.scalars(
        select(PurchaseOrderChangeLine)
        .where(
            PurchaseOrderChangeLine.tenant_id == ctx.tenant_id,
            PurchaseOrderChangeLine.change_order == change_id,
        )
        .order_by(PurchaseOrderChangeLine.line)
    )
    said = [
        str(change_id),
        *(
            [
                x.order_line,
                x.description,
                x.ordered,
                x.unit_price,
                x.tax,
                x.item_ref,
                x.item_id,
            ]
            for x in lines
        ),
    ]
    held = json.dumps(said, default=str)
    return f"sha256:{hashlib.sha256(held.encode()).hexdigest()}"


def _checked(
    ctx: ListContext, change_id: UUID
) -> tuple[PurchaseOrder, dict[UUID, PurchaseOrderLine], list[Any]]:
    """The order, its lines and the changes, all locked, or the refusal."""
    db, tenant_id = ctx.db, ctx.tenant_id
    change = db.get(PurchaseOrderChange, change_id)
    if change is None or change.tenant_id != tenant_id:
        raise Refused("the change order was not found")
    order = db.get(PurchaseOrder, change.purchase_order, with_for_update=True)
    if order is None or order.status not in (
        PurchaseOrderStatus.APPROVED,
        PurchaseOrderStatus.PARTIALLY_RECEIVED,
        PurchaseOrderStatus.RECEIVED,
    ):
        raise Refused("only an approved, open order changes")
    lines = {
        row.id: row
        for row in db.scalars(
            select(PurchaseOrderLine)
            .where(
                PurchaseOrderLine.tenant_id == tenant_id,
                PurchaseOrderLine.order_id == order.id,
            )
            .with_for_update()
        )
    }
    wanted = list(
        db.scalars(
            select(PurchaseOrderChangeLine)
            .where(
                PurchaseOrderChangeLine.tenant_id == tenant_id,
                PurchaseOrderChangeLine.change_order == change_id,
            )
            .order_by(PurchaseOrderChangeLine.line)
        )
    )
    if not wanted:
        raise Refused("say what changes")
    waiting: dict[UUID, Decimal] = {}
    for line in db.scalars(
        select(GoodsReceiptLine)
        .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt)
        .where(
            GoodsReceiptLine.tenant_id == tenant_id,
            GoodsReceipt.purchase_order == order.id,
            GoodsReceipt.status == ReceiptStatus.DRAFT,
        )
    ):
        waiting[line.order_line] = waiting.get(line.order_line, 0) + line.received
    held = ports.billed(db, tenant_id, order.id)
    unit = currency(order.currency_code)
    total = {
        i: Decimal(x.line_amount) + Decimal(x.tax_amount) for i, x in lines.items()
    }
    seen: set[UUID] = set()
    added = Decimal(0)
    for change_line in wanted:
        quantity = Decimal(change_line.ordered)
        price = Money.of(Decimal(change_line.unit_price), unit)
        amount = price.multiply(quantity).amount
        if change_line.order_line is None:
            if not change_line.description or quantity <= 0:
                raise Refused("a new line needs a description and a quantity")
            added += amount + Decimal(change_line.tax or 0)
            continue
        line = lines.get(change_line.order_line)
        if line is None or line.id in seen:
            raise Refused("a line is of this order, and named once")
        seen.add(line.id)
        billed_quantity, billed_amount = held.lines.get(line.id, (0, 0))
        floor = max(
            Decimal(line.quantity_received) + waiting.get(line.id, Decimal(0)),
            Decimal(billed_quantity),
        )
        if quantity < floor:
            raise Refused(
                f"line {line.line_number}: {floor} is received, waiting or billed"
            )
        if amount < Decimal(billed_amount):
            raise Refused(f"line {line.line_number}: more is billed already")
        tax = line.tax_amount if change_line.tax is None else change_line.tax
        total[line.id] = amount + Decimal(tax)
    if sum(total.values(), added) < held.least_total:
        raise Refused("the total would fall below what is billed or paid")
    return order, lines, wanted


def _apply(locked: Locked, change: Any, act: Act, now: datetime) -> list[Any]:
    """The approved change, written on the order's locked rows."""
    order = locked.one(PurchaseOrder)
    assert order is not None
    db = object_session(order)
    assert db is not None
    if why := own_vendor(
        db,
        order.tenant_id,
        locked.actor_id,
        order.supplier_party_id,
        order.created_at,
    ):
        raise Refused(why)
    lines = {row.id: row for row in locked.all(PurchaseOrderLine)}
    wanted = sorted(
        (x for x in locked.all(PurchaseOrderChangeLine) if x.change_order == change.id),
        key=lambda x: x.line,
    )
    added: list[Any] = [
        documents.next_evidence(
            locked.all(ProcurementEvidence),
            tenant_id=locked.tenant_id,
            aggregate_kind="purchase_order",
            aggregate_id=order.id,
            event_type="procurement.purchase_order_replaced.v1",
            occurred_at=now,
            actor_ref=locked.actor_id,
            source_ref=f"change_order:{change.id}",
            # the version being replaced stays readable
            details={
                "version": order.version,
                "document": documents.order_document(order, lines.values()),
            },
        )
    ]
    before = Decimal(order.total_amount or 0)
    unit = currency(order.currency_code)
    number = max((x.line_number for x in lines.values()), default=0)
    every = list(lines.values())
    for change_line in wanted:
        if change_line.order_line is None:
            number += 1
            line = PurchaseOrderLine(
                # previewed: the same line on every run
                id=uuid5(change_line.id, "order_line"),
                tenant_id=locked.tenant_id,
                order_id=order.id,
                line_number=number,
                description=change_line.description,
                quantity_ordered=change_line.ordered,
                quantity_received=Decimal(0),
                unit=change_line.unit or "",
                unit_price=change_line.unit_price,
                tax_amount=change_line.tax or Decimal(0),
                item_ref=change_line.item_ref,
                item_id=change_line.item_id,
            )
            every.append(line)
            added.append(line)
        else:
            line = lines[change_line.order_line]
            line.quantity_ordered = change_line.ordered
            line.unit_price = change_line.unit_price
            if change_line.tax is not None:
                line.tax_amount = change_line.tax
            if change_line.description:
                line.description = change_line.description
        price = Money.of(Decimal(line.unit_price), unit)
        line.line_amount = price.multiply(Decimal(line.quantity_ordered)).amount
    order.subtotal = sum((Decimal(x.line_amount) for x in every), Decimal(0))
    order.tax_amount = sum((Decimal(x.tax_amount) for x in every), Decimal(0))
    order.total_amount = order.subtotal + order.tax_amount
    if order.total_amount > before:  # lowering stays free
        db = object_session(order)
        assert db is not None
        # the added lines are not in the session yet, and nothing is flushed
        with db.no_autoflush:
            check_order(db, order, every)
    order.version += 1
    order.status = received_status(every)
    db = object_session(order)
    assert db is not None
    budget.one_at_a_time(db, locked.tenant_id)
    budget.order_said(db, order, every)  # refuses where the budget is set to
    order.content_sha256 = digest_document(documents.order_document(order, every))
    return added


def _also(
    db: Session, tenant_id: UUID, change_id: UUID
) -> Mapping[type, Iterable[UUID]]:
    order_id = db.scalar(
        select(PurchaseOrderChange.purchase_order).where(
            PurchaseOrderChange.tenant_id == tenant_id,
            PurchaseOrderChange.id == change_id,
        )
    )
    if order_id is None:
        return {}
    return {
        PurchaseOrder: [order_id],
        PurchaseOrderLine: list(
            db.scalars(
                select(PurchaseOrderLine.id).where(
                    PurchaseOrderLine.tenant_id == tenant_id,
                    PurchaseOrderLine.order_id == order_id,
                )
            )
        ),
        PurchaseOrderChangeLine: list(
            db.scalars(
                select(PurchaseOrderChangeLine.id).where(
                    PurchaseOrderChangeLine.tenant_id == tenant_id,
                    PurchaseOrderChangeLine.change_order == change_id,
                )
            )
        ),
        ProcurementEvidence: documents.evidence_ids(db, tenant_id, order_id),
    }


CHANGE_ACTIONS = actions_of(
    PurchaseOrderChange,
    module=module,
    steps={
        "approve": Step(
            writes=(PurchaseOrder, PurchaseOrderLine, ProcurementEvidence),
            also=_also,
            rule=_apply,
            person_only=True,
        ),
    },
)


@contextmanager
def _changing_order(db: Session, order_id: UUID) -> Iterator[None]:
    """The database takes a change to an order that left draft only from here:
    it is told which order, for this transaction, and told again that no longer."""
    told = db.get_bind().dialect.name == "postgresql"
    if told:
        db.execute(select(func.set_config(_SETTING, str(order_id), True)))
    with applying_change():
        yield
    if told:
        db.execute(select(func.set_config(_SETTING, "", True)))


def _own_change(ctx: ListContext, change_id: UUID) -> str | None:
    found = ctx.db.execute(
        select(PurchaseOrder.supplier_party_id, PurchaseOrder.created_at)
        .join(
            PurchaseOrderChange,
            PurchaseOrderChange.purchase_order == PurchaseOrder.id,
        )
        .where(
            PurchaseOrderChange.tenant_id == ctx.tenant_id,
            PurchaseOrderChange.id == change_id,
        )
    ).one_or_none()
    supplier, since = found if found else (None, None)
    return own_vendor(ctx.db, ctx.tenant_id, ctx.actor_id, supplier, since)


def _not_approve(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    return _own_change(ctx, record_id) or plain()


def _run(code: str) -> Any:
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
            change = ctx.db.get(PurchaseOrderChange, record_id)
            if change is None or change.tenant_id != ctx.tenant_id:
                raise Refused("the change order was not found")
            if code == "approve" and (why := _own_change(ctx, record_id)):
                raise Refused(why)
            if code == "approve" and not ports.approval().approved(
                ctx,
                "change_order",
                record_id,
                change.approval_run,
                _content(ctx, record_id),
                key.value,
            ):
                # the vote is kept; others are still to decide
                return Answer(DONE, record_id, None, None, ChangeStatus.WAITING)
            act = Act(record_id, reason)
            if code == "approve":
                # refused here if billed or received figures no longer allow it
                order = _checked(ctx, record_id)[0]
                with _changing_order(ctx.db, order.id):
                    answer = run_command(ctx, CHANGE_ACTIONS[code], act, key)
                return answer
            answer = run_command(ctx, CHANGE_ACTIONS[code], act, key)
            if answer.outcome == DONE:
                _checked(ctx, record_id)
                change.approval_run = ports.approval().ask(
                    ctx,
                    "change_order",
                    record_id,
                    _content(ctx, record_id),
                    key.value,
                )
                ctx.db.flush()
        return answer

    return run


for _code in ("submit", "approve"):
    carried_by(
        PurchaseOrderChange,
        _code,
        _run(_code),
        why_not=_not_approve if _code == "approve" else None,
    )

__all__ = ["CHANGE_ACTIONS"]

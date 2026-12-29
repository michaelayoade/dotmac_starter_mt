"""Telling somebody that stock is low, by the messages road.

An application that has the templates module composes ``module_with_notices``
in place of ``module``. Who is told is the notice's rule, which an
administrator sets. One shortage is told once: the key names the day it began.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.record_actions import after_action
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.free import free_stock
from dotmac_inventory.levels import check_levels
from dotmac_inventory.manifest import LEVELS_JOB, module
from dotmac_inventory.models import (
    Item,
    MaterialRequest,
    RequestStatus,
    StockDocument,
    Warehouse,
)
from dotmac_inventory.requests import cancelled_lines, outstanding, requests_job
from dotmac_inventory.sold import reserve_job, seller_of

LOW_STOCK: Final = NoticeType(
    code="inventory.low_stock",
    label="Stock is low",
    variables=("item", "warehouse", "quantity", "level"),
    sample={"item": "Cable", "warehouse": "Main", "quantity": "3", "level": "5"},
)


def tell_low(db: Session, tenant_id: UUID, today: date) -> int:
    made = 0
    for level in check_levels(db, tenant_id, today):
        item = db.get(Item, level.item)
        warehouse = level.warehouse and db.get(Warehouse, level.warehouse)
        assert item is not None
        made += raise_notice(
            db,
            tenant_id,
            LOW_STOCK,
            key=f"inventory.low:{level.id}:{level.low_since}",
            values={
                "item": item.name,
                "warehouse": warehouse.name if warehouse else "all warehouses",
                "quantity": str(free_stock(db, tenant_id, level.item, level.warehouse)),
                "level": str(level.reorder_at),
            },
            about=("item", item.id),
        )
    return made


HOLD_LAPSED: Final = NoticeType(
    code="inventory.hold_lapsed",
    label="Stock held for an order lapsed",
    variables=("item", "quantity", "day"),
    sample={"item": "Cable", "quantity": "3", "day": "2027-01-05"},
    audiences=("seller",),
    outside=(),
)


def _tell_lapsed(db: Session, tenant_id: UUID, demand: Any, row: Any) -> None:
    item = db.get(Item, demand.item)
    assert item is not None
    seller = seller_of(db, tenant_id, demand.order_id)
    raise_notice(
        db,
        tenant_id,
        HOLD_LAPSED,
        key=f"inventory.lapsed:{row.id}",
        values={
            "item": item.name,
            "quantity": str(row.quantity_released),
            "day": company_day(db, tenant_id, row.expires_at),
        },
        audiences={"seller": [seller] if seller else []},
        about=("order", demand.order_id),
    )


def reserve_notices_job(db: Session, scope: Any, run_context: Any) -> Any:
    return reserve_job(db, scope, run_context, tell=_tell_lapsed)


REQUEST_WAITING: Final = NoticeType(
    code="inventory.material_request_waiting",
    label="A material request waits for approval",
    variables=("number", "store"),
    sample={"number": "MR-1", "store": "Main"},
)
REQUEST_ANSWERED: Final = NoticeType(
    code="inventory.material_request_answered",
    label="Your material request was answered",
    variables=("number", "answer"),
    sample={"number": "MR-1", "answer": "approved"},
    audiences=("asker",),
    outside=(),
)
REQUEST_CANCELLED: Final = NoticeType(
    code="inventory.material_request_cancelled_issue",
    label="Stock arrived for a request whose issue was cancelled",
    variables=("number", "store"),
    sample={"number": "MR-1", "store": "Main"},
)
ISSUE_REFUSED: Final = NoticeType(
    code="inventory.issue_refused",
    label="A prepared issue could not be booked",
    variables=("number", "why"),
    sample={"number": "ST-1", "why": "Not enough stock."},
    audiences=("confirmer",),
    outside=(),
    else_right="inventory.stock_movement.change",
)
TEXTS: Final = (
    MessageText(
        LOW_STOCK.code,
        "Stock is low: {item}",
        "{item} at {warehouse}: {quantity} left, reorder level {level}.",
    ),
    MessageText(
        HOLD_LAPSED.code,
        "Stock no longer held: {item}",
        "{quantity} of {item} held for your order was released on {day}.",
    ),
    MessageText(
        ISSUE_REFUSED.code,
        "Issue {number} was not booked",
        "The issue {number} you confirmed could not be booked: {why}",
    ),
    MessageText(
        REQUEST_CANCELLED.code,
        "Material request {number}: issue it by hand",
        "Stock arrived at {store}. The prepared issue of material request "
        "{number} was cancelled: no new one is made.",
    ),
    MessageText(
        REQUEST_WAITING.code,
        "Material request {number} waits for approval",
        "Material request {number} from {store} waits for approval.",
    ),
    MessageText(
        REQUEST_ANSWERED.code,
        "Material request {number}: {answer}",
        "Your material request {number} was {answer}.",
    ),
)
_ANSWERS: Final = {
    "approve": "approved",
    "send_back": "sent back",
    "cancel": "cancelled",
}


def _tell_request(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    if model is not MaterialRequest or code not in {"submit", *_ANSWERS}:
        return
    request = ctx.db.get(MaterialRequest, record_id)
    if request is None:
        return
    occurrence = f"inventory.request:{request.id}:{code}:{key.value}"[:200]
    if code == "submit":
        store = ctx.db.get(Warehouse, request.warehouse)
        raise_notice(
            ctx.db,
            ctx.tenant_id,
            REQUEST_WAITING,
            key=occurrence,
            values={"number": request.number, "store": store.name if store else ""},
            about=("material_request", request.id),
        )
        return
    asker = request.asked_by_ref
    # who answers their own request is not told what they did
    if not asker or asker == ctx.actor_id:
        return
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        REQUEST_ANSWERED,
        key=occurrence,
        values={"number": request.number, "answer": _ANSWERS[code]},
        audiences={"asker": [UUID(asker)]},
        about=("material_request", request.id),
    )


after_action(_tell_request)


def _tell_cancelled(
    ctx: Any, model: type, code: str, record_id: UUID, key: Any
) -> None:
    """Something arrived for a request the program prepares no more for."""
    if model is not StockDocument or code != "book":
        return
    document = ctx.db.get(StockDocument, record_id)
    if document is None or document.to_warehouse is None:
        return
    for request in ctx.db.scalars(
        select(MaterialRequest).where(
            MaterialRequest.tenant_id == ctx.tenant_id,
            MaterialRequest.warehouse == document.to_warehouse,
            MaterialRequest.status == RequestStatus.APPROVED,
        )
    ).all():
        left = outstanding(ctx.db, ctx.tenant_id, request.id)
        if not cancelled_lines(ctx.db, ctx.tenant_id, [x.id for x, _ in left]):
            continue
        _say_cancelled(ctx.db, ctx.tenant_id, request, record_id)


def _say_cancelled(db: Session, tenant_id: UUID, request: Any, movement: UUID) -> None:
    """Once for a request and the movement that brought the stock, whether the
    press or the job saw it."""
    store = db.get(Warehouse, request.warehouse)
    raise_notice(
        db,
        tenant_id,
        REQUEST_CANCELLED,
        key=f"inventory.request_cancelled:{request.id}:{movement}",
        values={"number": request.number, "store": store.name if store else ""},
        about=("material_request", request.id),
    )


after_action(_tell_cancelled)

_HANDLERS: Final = {
    LEVELS_JOB: "dotmac_inventory.notices:notices_job",
    "inventory.reserve_sold": "dotmac_inventory.notices:reserve_notices_job",
    "inventory.match_requests": "dotmac_inventory.notices:requests_notices_job",
}


def _tell_refused(db: Session, tenant_id: UUID, draft: Any) -> None:
    """The person who confirmed it: once for the draft as they confirmed it.
    Confirmed again unchanged and refused again, the draft says why; no second
    message."""
    who = draft.approved_by_ref
    raise_notice(
        db,
        tenant_id,
        ISSUE_REFUSED,
        key=f"inventory.issue_refused:{draft.id}:{draft.approved_digest}",
        values={"number": draft.number, "why": draft.refused_why},
        audiences={"confirmer": [UUID(who)] if who else []},
        about=("stock_movement", draft.id),
    )


def requests_notices_job(db: Session, scope: Any, run_context: Any) -> Any:
    return requests_job(
        db, scope, run_context, tell=_tell_refused, arrived=_say_cancelled
    )


def notices_job(db: Session, scope: Any, run_context: Any) -> Any:
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    made = tell_low(db, scope.tenant_id, today)
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="checked", counters={"messages": made})


module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, LOW_STOCK),
        Contribution(NOTICE_POINT, HOLD_LAPSED),
        Contribution(NOTICE_POINT, REQUEST_WAITING),
        Contribution(NOTICE_POINT, REQUEST_ANSWERED),
        Contribution(NOTICE_POINT, REQUEST_CANCELLED),
        Contribution(NOTICE_POINT, ISSUE_REFUSED),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in TEXTS),
    ),
    jobs=tuple(
        replace(job, handler=_HANDLERS.get(job.code, job.handler))
        for job in module.jobs
    ),
)

__all__ = ["HOLD_LAPSED", "LOW_STOCK", "module_with_notices", "tell_low"]

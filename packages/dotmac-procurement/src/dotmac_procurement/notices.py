"""Who asked hears how it went: yes, no, sent back, ordered, arrived.

The messages road of the application that composes ``papers.module``. The person
asked of is who made the purchase request and, where it answers a material
request, who made that one.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_actions import after_action
from dotmac_template_studio import NoticeType, raise_notice
from sqlalchemy import select

from dotmac_procurement import ports
from dotmac_procurement.models import (
    GoodsReceipt,
    MaterialRelease,
    PurchaseOrder,
    PurchaseRequisition,
    ReleaseStatus,
)
from dotmac_procurement.releases import REFUSED_WHY

ANSWERED: Final = NoticeType(
    code="procurement.request_answered",
    label="Your purchase request was answered",
    variables=("number", "answer"),
    sample={"number": "PR-1", "answer": "approved"},
    audiences=("asker",),
    outside=(),
)
ORDERED: Final = NoticeType(
    code="procurement.ordered",
    label="What you asked for is ordered",
    variables=("number", "request"),
    sample={"number": "PO-1", "request": "PR-1"},
    audiences=("asker",),
    outside=(),
)
ARRIVED: Final = NoticeType(
    code="procurement.arrived",
    label="What you asked for arrived",
    variables=("number", "request"),
    sample={"number": "PO-1", "request": "PR-1"},
    audiences=("asker",),
    outside=(),
)
ASKED_FOR_MATERIAL: Final = NoticeType(
    code="procurement.material_asked",
    label="A contractor asks for material",
    variables=("order", "what"),
    sample={"order": "PO-1", "what": "200 m of cable"},
    audiences=("store",),
    outside=(),
)
MATERIAL_ANSWERED: Final = NoticeType(
    code="procurement.material_answered",
    label="The material you asked for was answered",
    variables=("what", "answer"),
    sample={"what": "200 m of cable", "answer": "released: 200 m"},
    audiences=("asker",),
    outside=("asker",),
)
TYPES: Final = (ANSWERED, ORDERED, ARRIVED, ASKED_FOR_MATERIAL, MATERIAL_ANSWERED)
TEXTS: Final = (
    MessageText(
        ANSWERED.code,
        "Purchase request {number}: {answer}",
        "Your purchase request {number} was {answer}.",
    ),
    MessageText(
        ORDERED.code,
        "Ordered: request {request}",
        "What you asked for in {request} is ordered, on order {number}.",
    ),
    MessageText(
        ARRIVED.code,
        "Arrived: request {request}",
        "Goods of order {number}, for your request {request}, have arrived.",
    ),
    MessageText(
        ASKED_FOR_MATERIAL.code,
        "Material asked for, order {order}",
        "A contractor asks for material for order {order}: {what}",
    ),
    MessageText(
        MATERIAL_ANSWERED.code,
        "Your material: {answer}",
        "You asked for: {what}. The answer: {answer}",
    ),
)
_RELEASE_RIGHT: Final = "procurement.material_release.release"
_ANSWERS: Final = {
    "approve": "approved",
    "send_back": "sent back",
    "reject": "rejected",
}


def _askers(ctx: Any, request: Any) -> list[UUID]:
    found: list[UUID] = []
    try:
        found.append(UUID(request.requester_ref))
    except (TypeError, ValueError):
        pass  # made by the server
    if request.material_request_id:
        first = ports.asked_by(ctx.db, ctx.tenant_id, request.material_request_id)
        if first is not None and first not in found:
            found.append(first)
    # nobody is told what they did themselves
    return [x for x in found if str(x) != ctx.actor_id]


def _asked_for(ctx: Any, order_id: UUID) -> None:
    asked = ctx.db.scalars(
        select(MaterialRelease)
        .where(
            MaterialRelease.tenant_id == ctx.tenant_id,
            MaterialRelease.order_id == order_id,
            MaterialRelease.status == ReleaseStatus.ASKED,
        )
        .order_by(MaterialRelease.created_at.desc())
        .limit(1)
    ).first()
    order = ctx.db.get(PurchaseOrder, order_id)
    keepers = [p.id for p in holders(ctx.db, ctx.tenant_id, _RELEASE_RIGHT)]
    if asked is None or order is None or not keepers:
        return
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        ASKED_FOR_MATERIAL,
        key=f"{ASKED_FOR_MATERIAL.code}:{asked.id}",
        values={"order": order.order_number, "what": asked.what},
        audiences={"store": keepers},
        about=("purchase_order", order.id),
    )


def _answered_material(ctx: Any, code: str, record_id: UUID) -> None:
    row = ctx.db.get(MaterialRelease, record_id)
    if row is None:
        return
    answer = f"released: {row.released or row.what}"
    if code == "refuse":
        why = ctx.db.info.get(REFUSED_WHY, {}).get(row.id, "")
        answer = f"refused: {why}" if why else "refused"
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        MATERIAL_ANSWERED,
        key=f"{MATERIAL_ANSWERED.code}:{row.id}",
        values={"what": row.what, "answer": answer},
        audiences={"asker": [row.asked_by_id]},
        about=("purchase_order", row.order_id),
    )


def _tell(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    if model is PurchaseOrder and code == "ask_release":
        _asked_for(ctx, record_id)
        return
    if model is MaterialRelease and code in ("release", "refuse"):
        _answered_material(ctx, code, record_id)
        return
    if model is PurchaseRequisition and code in _ANSWERS:
        request = ctx.db.get(PurchaseRequisition, record_id)
        notice, values = ANSWERED, {}
        if request is not None:
            values = {
                "number": request.requisition_number,
                "answer": _ANSWERS[code],
            }
    elif (model is PurchaseOrder and code == "approve") or (
        model is GoodsReceipt and code == "accept"
    ):
        notice = ORDERED if model is PurchaseOrder else ARRIVED
        order_id = record_id
        if model is GoodsReceipt:
            receipt = ctx.db.get(GoodsReceipt, record_id)
            order_id = None if receipt is None else receipt.purchase_order
        order = None if order_id is None else ctx.db.get(PurchaseOrder, order_id)
        if order is None or order.source_requisition_id is None:
            return
        request = ctx.db.get(PurchaseRequisition, order.source_requisition_id)
        values = {}
        if request is not None:
            values = {
                "number": order.order_number,
                "request": request.requisition_number,
            }
    else:
        return
    if request is None or not (askers := _askers(ctx, request)):
        return
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        notice,
        key=f"{notice.code}:{record_id}:{code}:{key.value}"[:200],
        values=values,
        audiences={"asker": askers},
        about=("purchase_request", request.id),
    )


after_action(_tell)

__all__ = ["ANSWERED", "ARRIVED", "ORDERED", "TEXTS", "TYPES"]

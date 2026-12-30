"""Purchase orders as a list another application reads through the integrator:
for each order made for a project that application gave us, its number, how far
it is, the ordered and the expected day, and that application's own id of the
project. Never a supplier, price, amount or line. An order is told from its
approval on. A job keeps the list; a key with the right is the switch.

A key reads only the rows told to the application it names; one that names
none reads nothing.

Which projects are whose is the integrator's to say (``install_matches``, by
``order_told_link``). Without it nothing is listed.
"""

from __future__ import annotations

import sys
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.resource_api import (
    ResourceDeclaration,
    ResourceScopes,
    publish_router,
)
from sqlalchemy import select

from dotmac_procurement.contracts import PurchaseOrderStatus
from dotmac_procurement.models import OrderShare, PurchaseOrder, PurchaseOrderLine

RESOURCE: Final = "purchase_orders"
READ_SCOPE: Final = "procurement.order_share.read"
_DAYS: Final = ("ordered_on", "expected_on")
_FIELDS: Final = frozenset({"number", "status", "project", *_DAYS})
#: What a job may change on a row that is there.
_KEPT: Final = (*sorted(_FIELDS), "deleted_at")
_ORDERED: Final = (
    PurchaseOrderStatus.APPROVED,
    PurchaseOrderStatus.PARTIALLY_RECEIVED,
    PurchaseOrderStatus.RECEIVED,
    PurchaseOrderStatus.CLOSED,
)

#: ``(db, tenant_id, project ids) -> {project: {(application, their id)}}``.
Matches = Callable[[Any, UUID, set[UUID]], Mapping[UUID, set[tuple[str, str]]]]
_MATCHES: list[Matches] = []


def install_matches(matches: Matches) -> None:
    _MATCHES[:] = [matches]


def _said(row: Any) -> Mapping[str, Any]:
    days = {name: getattr(row, name) for name in _DAYS}
    return {
        "number": row.number,
        "status": row.status,
        "project": row.project,
        **{name: day.isoformat() if day else None for name, day in days.items()},
    }


# The list another application reads. A job keeps it, and no page shows it.
existing(
    OrderShare,
    kind(
        "order_share",
        "Purchase order told to another application",
        read=READ_SCOPE,
        change=READ_SCOPE,
        lifecycle=none("kept by a job from the purchase orders"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        ends=kept("The other application is told what has gone."),
        no_import="only the program writes these",
        screen_only="the other application reads these through its own list",
        made_by=("procurement.order_share",),
    ),
    number=text("Number", 80, uses=Use.LIST),
)


DECLARATION: Final = ResourceDeclaration(
    name=RESOURCE,
    model=OrderShare,
    scopes=ResourceScopes(read=READ_SCOPE),
    serialize=_said,
    stamped_by_trigger=True,
    rows_for=lambda db, principal: OrderShare.application == principal.application,
)
router = publish_router(DECLARATION, fields=lambda db, principal: _FIELDS)


def refresh(db: Any, tenant_id: UUID) -> int:
    """Bring the list up to the orders; how many rows are told."""
    orders = db.scalars(
        select(PurchaseOrder).where(
            PurchaseOrder.tenant_id == tenant_id,
            PurchaseOrder.status.in_((*_ORDERED, PurchaseOrderStatus.CANCELLED)),
        )
    ).all()
    lines: dict[UUID, list[UUID | None]] = {}
    for order_id, project_id in db.execute(
        select(PurchaseOrderLine.order_id, PurchaseOrderLine.project_id).where(
            PurchaseOrderLine.tenant_id == tenant_id,
            PurchaseOrderLine.order_id.in_([order.id for order in orders]),
        )
    ):
        lines.setdefault(order_id, []).append(project_id)
    # a line without a project of its own has the order's
    projects = {
        order.id: {
            own
            for line in lines.get(order.id, [None])
            if (own := line or order.project_id) is not None
        }
        for order in orders
    }
    wanted_of = set().union(*projects.values()) if projects else set()
    matched = _MATCHES[0](db, tenant_id, wanted_of) if _MATCHES and wanted_of else {}
    held = {
        row.id: row
        for row in db.scalars(
            select(OrderShare).where(OrderShare.tenant_id == tenant_id)
        ).all()
    }
    told: set[UUID] = set()
    for order in orders:
        for own in projects[order.id]:
            for application, theirs in matched.get(own, ()):
                row_id = uuid.uuid5(
                    tenant_id, f"order_share:{application}:{order.id}:{theirs}"
                )
                row = held.get(row_id)
                # cancelled before it was ever told: it was never ordered
                if row is None and order.status == PurchaseOrderStatus.CANCELLED:
                    continue
                told.add(row_id)
                now = OrderShare(
                    id=row_id,
                    tenant_id=tenant_id,
                    application=application,
                    order_id=order.id,
                    number=order.order_number,
                    status=str(order.status.value),
                    ordered_on=order.ordered_on,
                    expected_on=order.expected_delivery_date,
                    project=theirs,
                    deleted_at=None,
                )
                if row is None:
                    held[row_id] = now
                    db.add(now)
                # an unchanged row is not written, so the version stays
                elif any(getattr(row, n) != getattr(now, n) for n in _KEPT):
                    db.merge(now)
    # sent back, moved to another project or unmatched: told as gone
    for row_id, row in held.items():
        if row_id not in told and row.deleted_at is None:
            row.deleted_at = datetime.now(UTC)
    db.flush()
    return len(told)


def job(db: Any, scope: Any, run_context: Any) -> Any:
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(counters={"purchase_orders": refresh(db, scope.tenant_id)})


__all__ = [
    "DECLARATION",
    "READ_SCOPE",
    "RESOURCE",
    "install_matches",
    "refresh",
    "router",
]

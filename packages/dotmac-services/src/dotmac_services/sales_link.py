"""The service of a sold line: what an installation of that line installs. Runs
exactly when services, sales and subscriptions all run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_sales.handover import installs
from dotmac_sales.models import SalesOrderLine
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.pages import SALE_SOURCE
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.ports import LINE_SERVICE_POINT


def service_of_line(db: Session, tenant_id: UUID, line_id: UUID) -> UUID | None:
    """The service of the subscription of a sold line's plan, or that
    subscription where it has no service yet. Which plan an installation line
    belongs to is sales' to say; with a choice still open, none."""
    line = db.scalar(
        select(SalesOrderLine).where(
            SalesOrderLine.tenant_id == tenant_id, SalesOrderLine.id == line_id
        )
    )
    if line is None:
        return None
    lines = db.scalars(
        select(SalesOrderLine).where(
            SalesOrderLine.tenant_id == tenant_id,
            SalesOrderLine.order_id == line.order_id,
        )
    ).all()
    plan = installs(lines, line)
    subscription = db.scalar(
        select(SubscriptionContract.id).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.source_code == SALE_SOURCE,
            SubscriptionContract.source_id == (line if plan is None else plan).id,
        )
    )
    if subscription is None:
        return None
    service = db.scalar(
        select(ServiceInstance.id).where(
            ServiceInstance.tenant_id == tenant_id,
            ServiceInstance.subscription_id == subscription,
            ServiceInstance.status != ServiceStatus.TERMINATED,
        )
    )
    return service or subscription


module = ModuleManifest(
    code="services_sales",
    version="0.1.0",
    joins=("services", "sales", "subscriptions"),
    effects=("none",),
    contributions=(
        Contribution(LINE_SERVICE_POINT, Partner("services_sales", service_of_line)),
    ),
)

__all__ = ["module", "service_of_line"]

"""Customer care reads whether the project's step is done. Runs exactly when
services, sales, subscriptions and projects all run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_projects.caught_up import done_for
from dotmac_sales.models import SalesOrderLine
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_subscriptions.pages import SALE_SOURCE
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.acceptance import BEFORE_ACCEPTANCE_POINT
from dotmac_services.sales_link import service_of_line


def _sold_lines(db: Session, tenant_id: UUID, refs: tuple[str, ...]) -> list[UUID]:
    """The lines of the order this service's subscription was sold on."""
    sold = select(SubscriptionContract.source_id).where(
        SubscriptionContract.tenant_id == tenant_id,
        SubscriptionContract.source_code == SALE_SOURCE,
        SubscriptionContract.id.in_([UUID(ref) for ref in refs]),
    )
    orders = select(SalesOrderLine.order_id).where(
        SalesOrderLine.tenant_id == tenant_id, SalesOrderLine.id.in_(sold)
    )
    return list(
        db.scalars(
            select(SalesOrderLine.id).where(
                SalesOrderLine.tenant_id == tenant_id,
                SalesOrderLine.order_id.in_(orders),
            )
        )
    )


class _Projects:
    def lines(
        self, db: Session, tenant_id: UUID, service_id: UUID, refs: tuple[str, ...]
    ) -> list[tuple[str, str]]:
        done = any(
            str(service_of_line(db, tenant_id, line)) in refs
            for line in done_for(db, tenant_id, _sold_lines(db, tenant_id, refs))
        )
        return [("Project", "finished" if done else "none recorded finished")]


module = ModuleManifest(
    code="services_acceptance_projects",
    version="0.1.0",
    joins=("services", "sales", "subscriptions", "projects"),
    effects=("none",),
    contributions=(
        Contribution(
            BEFORE_ACCEPTANCE_POINT, Partner("services.before_project", _Projects())
        ),
    ),
)

__all__ = ["module"]

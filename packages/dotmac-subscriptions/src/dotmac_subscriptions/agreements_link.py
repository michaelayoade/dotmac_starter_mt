"""What a contract asks about the services it covers. Runs exactly when
subscriptions and commercial agreements run."""

from __future__ import annotations

from uuid import UUID

from dotmac_commercial_agreements import contracts
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import SubscriptionContract


def _service(
    db: Session, tenant_id: UUID, service_id: UUID
) -> tuple[UUID | None, bool] | None:
    found = db.execute(
        select(SubscriptionContract.customer_id, SubscriptionContract.ended_on).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == service_id,
        )
    ).first()
    return None if found is None else (found[0], found[1] is not None)


def _ends_planned(db: Session, tenant_id: UUID, service_ids: list[UUID]) -> int:
    return db.scalar(
        select(func.count())
        .select_from(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id.in_(service_ids),
            SubscriptionContract.planned_step == "end",
            SubscriptionContract.ended_on.is_(None),
        )
    )


contracts.SERVICE[:] = [_service]
contracts.ENDS_PLANNED[:] = [_ends_planned]

module = ModuleManifest(
    code="subscriptions_agreements",
    version="0.1.0",
    joins=("subscriptions", "commercial_agreements"),
    effects=("none",),
)

__all__ = ["module"]

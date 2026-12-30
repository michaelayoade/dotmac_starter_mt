"""Customer care reads whether the visit was done. Runs exactly when services
and work orders both run."""

from __future__ import annotations

from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_work_orders.caught_up import installed_for
from sqlalchemy.orm import Session

from dotmac_services.acceptance import BEFORE_ACCEPTANCE_POINT


class _Visits:
    def lines(
        self, db: Session, tenant_id: UUID, service_id: UUID, refs: tuple[str, ...]
    ) -> list[tuple[str, str]]:
        done = installed_for(db, tenant_id, refs)
        return [("Installation visit", "done" if done else "none recorded done")]


module = ModuleManifest(
    code="services_acceptance_visits",
    version="0.1.0",
    joins=("services", "work_orders"),
    effects=("none",),
    contributions=(
        Contribution(
            BEFORE_ACCEPTANCE_POINT, Partner("services.before_visit", _Visits())
        ),
    ),
)

__all__ = ["module"]

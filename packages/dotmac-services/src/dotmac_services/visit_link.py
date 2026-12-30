"""A visit drafted from a sold line installs what that line became. Runs exactly
when services, sales, subscriptions and work orders all run."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_work_orders.sold import LINE_SERVICE_POINT

from dotmac_services.sales_link import service_of_line


def _reference(db: Any, tenant_id: UUID, line_id: UUID) -> str | None:
    found = service_of_line(db, tenant_id, line_id)
    return str(found) if found else None


module = ModuleManifest(
    code="services_visits",
    version="0.1.0",
    joins=("services", "sales", "subscriptions", "work_orders"),
    effects=("none",),
    contributions=(
        Contribution(LINE_SERVICE_POINT, Partner("services_visits", _reference)),
    ),
)

__all__ = ["module"]

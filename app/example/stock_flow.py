"""The stock of another application, received: the flow this app composes.

Here and not in Inventory, so that Inventory loads and builds without the
integrator. ``dotmac_inventory.other_stock.take`` is what saves each row.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.local import connections_of
from dotmac_inventory.other_stock import SOURCES_POINT, take
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.web_surfaces import LocalizedText

STOCK: Final = FlowSpec(
    code="other_stock",
    label=LocalizedText("inventory.flow.other_stock", "Items, stock and serials"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="stock",
    source_application="",
    apply=take,
    record_kinds=(),
)


class _Sources:
    def current(self, db: Any, tenant_id: UUID) -> set[UUID]:
        return connections_of(db, tenant_id, STOCK.code)


def with_other_stock(base: Any) -> Any:
    """``base`` is the inventory module as the application composes it."""
    return replace(
        base,
        dependencies=(*base.dependencies, "integration"),
        works_with=tuple(m for m in base.works_with if m != "integration"),
        contributions=(
            *base.contributions,
            Contribution(FLOW_POINT, STOCK),
            Contribution(SOURCES_POINT, Partner("app.other_stock", _Sources())),
        ),
    )

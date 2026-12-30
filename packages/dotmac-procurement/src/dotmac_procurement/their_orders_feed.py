"""The flow of the other application's purchases, for an application that
composes ``with_their_purchasing(module)`` (``their_orders_composed``). Off until
a person turns it on."""

from __future__ import annotations

from typing import Any, Final

from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_procurement import their_orders
from dotmac_procurement.their_orders_composed import with_their_purchasing


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``."""
    their_orders.take(db, record)


THEIR_PURCHASING: Final = FlowSpec(
    code="their_purchasing",
    label=LocalizedText("procurement.flow.their_purchasing", "Purchasing"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="purchase_orders",
    source_application="",
    apply=take,
    record_kinds=(),
    one_connection=True,
)


module: Final = ModuleManifest(
    code="procurement_their_purchasing",
    version="0.1.0",
    joins=("procurement", "integration"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, THEIR_PURCHASING),),
)

__all__ = ["THEIR_PURCHASING", "module", "with_their_purchasing"]

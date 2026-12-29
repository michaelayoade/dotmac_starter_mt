"""The definitions of service orders's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_service_orders.models import ServiceOrder

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("service_orders.order.read", "See service orders.", ("admin",)),
    PermissionSpec("service_orders.order.change", "Change service orders.", ("admin",)),
)

existing(
    ServiceOrder,
    kind(
        "service_order",
        "Service order",
        read="service_orders.order.read",
        change="service_orders.order.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="customer_reference",
        ends=kept("An order, and what became of " "it."),
    ),
    customer_reference=text("Customer", 160),
)

"""The definitions of usage rating's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    moment,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_usage_rating.models import RatedUsageObligation

_SHOWN = Use.LIST | Use.PAGE | Use.FILE

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "usage_rating.rated_usage.read", "See rated usage records.", ("admin",)
    ),
    PermissionSpec(
        "usage_rating.rated_usage.change", "Change rated usage records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(RatedUsageObligation)
existing(
    RatedUsageObligation,
    kind(
        "rated_usage",
        "Rated usage",
        read="usage_rating.rated_usage.read",
        change="usage_rating.rated_usage.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="usage_reference",
        ends=kept("Money: what usage was charged."),
    ),
    usage_reference=text("Usage reference", 180, uses=_SHOWN | Use.SORT),
    service_reference=text("Service reference", 160, uses=_SHOWN),
    set_aside_at=moment("Not to be charged since", uses=_SHOWN),
    set_aside_why=text("Why not charged", 400, uses=Use.PAGE),
)

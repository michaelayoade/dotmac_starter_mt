"""The definitions of web analytics's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_web_analytics.models import AnalyticsProperty, FunnelDefinitionRow

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "web_analytics.property.read", "See websites and their funnels.", ("admin",)
    ),
    PermissionSpec(
        "web_analytics.property.change",
        "Change websites and their funnels.",
        ("admin",),
    ),
)

existing(
    AnalyticsProperty,
    kind(
        "web_property",
        "Website",
        read="web_analytics.property.read",
        change="web_analytics.property.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="display_name",
        ends="retired_on",
    ),
    display_name=text("Display name", 120, uses=Use.LIST | Use.SEARCH),
    retired_on=day("Retired on", uses=Use.LIST | Use.FILTER),
)

existing(
    FunnelDefinitionRow,
    kind(
        "web_funnel",
        "Funnel",
        read="web_analytics.property.read",
        change="web_analytics.property.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        ends=kept("What one version of a funnel meant; results name it."),
        made_note="No website visit is taken in yet (P5, later).",
    ),
    code=text("Code", 96),
)

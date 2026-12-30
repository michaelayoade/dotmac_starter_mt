"""The definitions of fx policy's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    kind,
    text,
)

from dotmac_fx_policy.models import FXRateType, FXSelectionPolicy

existing(
    FXRateType,
    kind(
        "fx_rate_type",
        "Rate type",
        read="fx_policy.rate_type.read",
        change="fx_policy.rate_type.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="retired_on",
    ),
    name=text("Name", 80, uses=Use.LIST | Use.SEARCH),
    retired_on=day("Retired on", uses=Use.LIST | Use.FILTER),
)

existing(
    FXSelectionPolicy,
    kind(
        "fx_selection_policy",
        "Rate choice",
        read="fx_policy.rate_choice.read",
        change="fx_policy.rate_choice.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="base_currency",
        ends="active",
    ),
    base_currency=text("Base currency", 3, uses=Use.LIST | Use.SEARCH),
)

#: Rights of these two lists.
RIGHTS = (
    PermissionSpec("fx_policy.rate_type.read", "See rate types.", ("admin",)),
    PermissionSpec("fx_policy.rate_type.change", "Change rate types.", ("admin",)),
    PermissionSpec("fx_policy.rate_choice.read", "See rate choices.", ("admin",)),
    PermissionSpec("fx_policy.rate_choice.change", "Change rate choices.", ("admin",)),
)

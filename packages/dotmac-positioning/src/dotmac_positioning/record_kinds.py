"""The definitions of positioning's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    flag,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_positioning.models import CollectionGrant, Geofence, TrackedUnit

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("positioning.unit.read", "See tracked unit records.", ("admin",)),
    PermissionSpec(
        "positioning.unit.change", "Change tracked unit records.", ("admin",)
    ),
    PermissionSpec("positioning.geofence.read", "See geofence records.", ("admin",)),
    PermissionSpec(
        "positioning.geofence.change", "Change geofence records.", ("admin",)
    ),
    PermissionSpec(
        "positioning.grant.read", "See collection grant records.", ("admin",)
    ),
    PermissionSpec(
        "positioning.grant.change", "Change collection grant records.", ("admin",)
    ),
)

existing(
    TrackedUnit,
    kind(
        "tracked_unit",
        "Tracked unit",
        read="positioning.unit.read",
        change="positioning.unit.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="device_name",
        ends="is_active",
    ),
    device_name=text("Device", 128, uses=Use.LIST | Use.SEARCH),
    is_active=flag("In use", True, uses=Use.LIST | Use.FILTER),
)

existing(
    Geofence,
    kind(
        "geofence",
        "Geofence",
        read="positioning.geofence.read",
        change="positioning.geofence.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="id",
        ends="is_active",
        made_note=(
            "The team map is for later (J52); check-in measures a distance "
            "and needs no area."
        ),
    ),
)

existing(
    CollectionGrant,
    kind(
        "collection_grant",
        "Collection grant",
        read="positioning.grant.read",
        change="positioning.grant.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="id",
        ends="revoked_at",
        made_by=("assets_tracking.read_vehicle_positions",),
    ),
)

"""The definitions of fiber plant's records that no list is made from: what
each is, how it ends and what refuses removal. Nothing is made, changed, taken out or
listed from these; no change history."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    existing,
    kept,
    kind,
    none,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_fiber_plant.models import FieldObservation

#: Rights these definitions need. Nobody holds the change right: the records
#: change by the module's own calls only.
_RIGHT = "fiber_plant.field_observation"
RIGHTS = (
    PermissionSpec(f"{_RIGHT}.read", "See field observation records.", ("admin",)),
    PermissionSpec(
        f"{_RIGHT}.change", "Change field observation records.", held_by_nobody=True
    ),
)

audited(record=False)(FieldObservation)
existing(
    FieldObservation,
    kind(
        "field_observation",
        "Field observation",
        read="fiber_plant.field_observation.read",
        change="fiber_plant.field_observation.change",
        lifecycle=none("said once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="observation_kind",
        screen_only="The module's own calls write it.",
        ends=kept("What was seen stays; a later look is another record."),
        made_note="A technician correcting a map point is for later (J30).",
    ),
    observation_kind=text("Seen", 80),
)

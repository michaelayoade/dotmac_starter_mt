"""The definitions of media observations's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_media_observations.models import (
    MetricDefinition,
    NodeDefinition,
    ReconciliationEvidence,
)

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "media_observations.definitions.change",
        "Change what an advert figure or node means.",
        ("admin",),
    ),
)

existing(
    MetricDefinition,
    kind(
        "media_metric",
        "Metric definition",
        read="media_observations.advert.read",
        change="media_observations.definitions.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        fixed="a published version is never changed",
        ends=kept("A published version stays; figures were read by it."),
        made_by=("integration.adverts",),
    ),
    label=text("Label", 200),
)

existing(
    NodeDefinition,
    kind(
        "media_node",
        "Node definition",
        read="media_observations.advert.read",
        change="media_observations.definitions.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        fixed="a published version is never changed",
        ends=kept("A published version stays; reports were read by it."),
        made_by=("integration.adverts",),
    ),
    label=text("Label", 200),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(ReconciliationEvidence)

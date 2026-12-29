"""The definitions of analytics's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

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

from dotmac_analytics.models import MetricIngestReceipt, MetricProjectionRebuild

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "analytics.ingest.read", "See metric batch received records.", ("admin",)
    ),
    PermissionSpec(
        "analytics.ingest.change", "Change metric batch received records.", ("admin",)
    ),
    PermissionSpec("analytics.rebuild.read", "See metric rebuild records.", ("admin",)),
    PermissionSpec(
        "analytics.rebuild.change", "Change metric rebuild records.", ("admin",)
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(MetricIngestReceipt)
existing(
    MetricIngestReceipt,
    kind(
        "metric_batch",
        "Metric batch received",
        read="analytics.ingest.read",
        change="analytics.ingest.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="source_reference",
        ends=kept("Evidence of an accepted batch."),
        made_note="Business figures from outside are taken in later (J66, E73).",
    ),
    source_reference=text("Source reference", 255),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(MetricProjectionRebuild)
existing(
    MetricProjectionRebuild,
    kind(
        "metric_rebuild",
        "Metric rebuild",
        read="analytics.rebuild.read",
        change="analytics.rebuild.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="rebuilt_by",
        ends=kept("What was rebuilt, and when."),
        made_note="Business figures from outside are taken in later (J66, E73).",
    ),
    rebuilt_by=text("Rebuilt by", 255),
)

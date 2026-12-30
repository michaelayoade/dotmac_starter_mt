"""Details and evidence of media observations: each is seen through its parent with the
parent's rights, so that its links say who reads, writes and sees. No list,
page or export comes with it."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited, declaration_of
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Kept,
    Lifecycle,
    existing,
    kept,
    kind,
    link,
    removed_only,
)

from dotmac_media_observations.models import (
    CurrentHierarchy,
    CurrentMetric,
    EntityFact,
    HierarchyFact,
    MetricFact,
    MetricPeriod,
    ObservationEnvelope,
    ObservationReceipt,
)


def _part(
    model: type,
    code: str,
    name: str,
    read: str,
    change: str,
    title: str,
    column: str = "",
    parent: str = "",
    said: str = "",
    ends: str | Kept = "",
    made_by: tuple[str, ...] = (),
) -> None:
    """``column``: the key to the parent; without one, a record of its own."""
    # no change history: nothing was recorded before, and none is added here
    if declaration_of(model.__table__) is None:  # type: ignore[attr-defined]
        audited(record=False)(model)
    existing(
        model,
        kind(
            code,
            name,
            read=read,
            change=change,
            lifecycle=Lifecycle(),
            sees=THROUGH_PARENT if column else EVERYONE_WITH_THE_RIGHT,
            parent=column,
            title=title,
            ends=ends,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    ObservationEnvelope,
    "media_observation",
    "Network report",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "kind",
    ends=kept("What a provider reported, as it came."),
    made_by=("integration.adverts",),
)
_part(
    MetricPeriod,
    "media_metric_period",
    "Reporting period",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "id",
    ends=kept("A period a provider reported figures for."),
    made_by=("integration.adverts",),
)
_part(
    CurrentHierarchy,
    "media_current_hierarchy",
    "Current structure",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "source_system",
    "observation_id",
    "media_observation",
    "Report",
    ends=kept("Where a thing stands now; a newer report replaces it."),
    made_by=("integration.adverts",),
)
_part(
    CurrentMetric,
    "media_current_metric",
    "Current figure",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "projection_fingerprint",
    "observation_id",
    "media_observation",
    "Report",
    ends=removed_only("when the current figures are built again from the reports"),
    made_by=("integration.adverts",),
)
_part(
    EntityFact,
    "media_entity_observation",
    "Reported item",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "name",
    "observation_id",
    "media_observation",
    "Report",
    ends=kept("What a report said."),
    made_by=("integration.adverts",),
)
_part(
    HierarchyFact,
    "media_hierarchy_observation",
    "Reported structure",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "child_entity_ref",
    "observation_id",
    "media_observation",
    "Report",
    ends=kept("What a report said."),
    made_by=("integration.adverts",),
)
_part(
    MetricFact,
    "media_metric_observation",
    "Reported figure",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "value_type",
    "observation_id",
    "media_observation",
    "Report",
    ends=kept("What a report said."),
    made_by=("integration.adverts",),
)
_part(
    ObservationReceipt,
    "media_observation_receipt",
    "Receipt",
    "media_observations.advert.read",
    "media_observations.definitions.change",
    "transport_receipt_ref",
    "observation_id",
    "media_observation",
    "Report",
    ends=kept("That a report arrived."),
    made_by=("integration.adverts",),
)

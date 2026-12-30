"""Details and evidence of web analytics: each is seen through its parent with the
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

from dotmac_web_analytics.models import (
    AnalyticsStream,
    EventClassificationEvidence,
    EventObservation,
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
    made_note: str = "",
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
            made_note=made_note,
        ),
        **({column: link(parent, said)} if column else {}),
    )


_part(
    AnalyticsStream,
    "web_stream",
    "Stream",
    "web_analytics.property.read",
    "web_analytics.property.change",
    "code",
    "property_id",
    "web_property",
    "Property",
    ends=kept("Where events came from; they stay."),
    made_note="No website visit is taken in yet (P5, later).",
)
_part(
    EventObservation,
    "web_event",
    "Reported event",
    "web_analytics.property.read",
    "web_analytics.property.change",
    "event_code",
    "property_id",
    "web_property",
    "Property",
    ends=removed_only("when its keeping time is over or the person asks for it"),
    made_note="No website visit is taken in yet (P5, later).",
)
_part(
    EventClassificationEvidence,
    "web_event_classification",
    "Classification",
    "web_analytics.property.read",
    "web_analytics.property.change",
    "classifier_code",
    "observation_id",
    "web_event",
    "Event",
    ends=removed_only("when its keeping time is over or the person asks for it"),
    made_note="No website visit is taken in yet (P5, later).",
)

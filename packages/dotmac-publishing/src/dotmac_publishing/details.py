"""Details and evidence of publishing: each is seen through its parent with the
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
    moved_by_facts,
)

from dotmac_publishing.lifecycle import DeliveryState, delivery_moves
from dotmac_publishing.models import (
    PublicationAttempt,
    PublicationDelivery,
    PublicationObservation,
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
    born: str = "",
    movers: dict[str, tuple[str, ...]] | None = None,
) -> None:
    """``column``: the key to the parent; without one, a record of its own.
    ``born``: the first status, for a record whose state follows the delivery
    table of moves."""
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
            lifecycle=Lifecycle()
            if not born
            else moved_by_facts(
                "state",
                "follows what is sent and what the outlet reports",
                start=born,
                moves=delivery_moves(),
                movers=movers or {},
            ),
            sees=THROUGH_PARENT if column else EVERYONE_WITH_THE_RIGHT,
            parent=column,
            title=title,
            ends=ends,
            made_by=made_by,
        ),
        **({column: link(parent, said)} if column else {}),
    )


def _writers(*cancels: str) -> dict[str, tuple[str, ...]]:
    """Which functions of the service write each status; a delivery and its
    attempt differ only in who takes one back."""
    at = "dotmac_publishing.service:"
    reported = (f"{at}record_delivery_observation",)
    return {
        DeliveryState.INTENT_PUBLISHED.value: (f"{at}_create_attempt",),
        DeliveryState.ACCEPTED.value: reported,
        DeliveryState.PUBLISHED.value: reported,
        DeliveryState.FAILED.value: reported,
        # a report may say the outlet cancelled it, beside our own cancels
        DeliveryState.CANCELLED.value: reported + tuple(at + name for name in cancels),
    }


_part(
    PublicationDelivery,
    "publication_delivery",
    "Delivery",
    "publishing.release.read",
    "publishing.release.change",
    "variant_key",
    "publication_release_id",
    "publication_release",
    "Release",
    ends=kept("Where a publication was sent."),
    made_by=("publishing.release.publish",),
    born=DeliveryState.PENDING.value,
    movers=_writers("cancel_unsent", "cancel_publication"),
)
_part(
    PublicationAttempt,
    "publication_attempt",
    "Attempt",
    "publishing.release.read",
    "publishing.release.change",
    "outbox_event_ref",
    "publication_delivery_id",
    "publication_delivery",
    "Delivery",
    ends=kept("An attempt to publish."),
    made_by=("publishing.release.retry", "publishing.send_due"),
    born=DeliveryState.INTENT_PUBLISHED.value,
    movers=_writers("cancel_unsent"),
)
_part(
    PublicationObservation,
    "publication_observation",
    "Report",
    "publishing.release.read",
    "publishing.release.change",
    "receipt_ref",
    "publication_attempt_id",
    "publication_attempt",
    "Attempt",
    ends=kept("What the outlet reported."),
    made_by=(
        "publishing.release.was_published",
        "publishing.release.was_not",
        "integration.delivery_outcomes",
    ),
)

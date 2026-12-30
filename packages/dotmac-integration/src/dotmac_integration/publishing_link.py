"""The integrator's link with publishing: where a post can go, the hand-over of
a publication, and the answer coming back.

A connector that can publish claims ``social.post.publish.v1``; nothing here
names a network. With no such connection switched on there is nowhere to choose,
so nothing is published. An answer nobody can be sure of is left as handed over
and never sent again by itself.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.delivery import DeliveryDeferred
from dotmac_kernel.modules import EventHandlerSpec, ModuleManifest
from dotmac_publishing import service
from dotmac_publishing.contracts import (
    DeliveryObservationV1,
    DeliveryOutcome,
    PublishingError,
)
from dotmac_publishing.lifecycle import TransitionError
from dotmac_publishing.models import PublicationAttempt, PublicationDelivery
from dotmac_publishing.waiting import TARGETS_POINT, still_due

from dotmac_integration.execution import enqueue_delivery
from dotmac_integration.operations import record_operation
from dotmac_integration.outcome_told import OUTCOMES_POINT, Answers
from dotmac_integration.outstanding import NOT_SENT
from dotmac_integration.planes import bindings, deliveries, installations
from dotmac_integration.tasks import queue_delivery

__all__ = ["CAPABILITY_ID", "EVENT", "hand_over", "module"]

CAPABILITY_ID: Final = "social.post.publish.v1"
#: ``delivery.event_type`` of a post on its way.
EVENT: Final = "publishing.post.v1"


def _open(db: Any, tenant_id: UUID) -> list[tuple[UUID, UUID, str]]:
    """``(connection, binding, name)`` of every connection that publishes now."""
    held, made = bindings(tenant_id), installations(tenant_id)
    return [
        (row[0], row[1], row[2])
        for row in db.execute(
            sa.select(made.id, held.id, made.name)
            .join(held, held.installation_id == made.id)
            .where(
                made.tenant_id == tenant_id,
                made.state == "enabled",
                held.capability_id == CAPABILITY_ID,
                held.state == "enabled",
            )
            .order_by(made.name)
        )
    ]


def offered(db: Any, tenant_id: UUID) -> list[tuple[str, str]]:
    return [(str(one[0]), str(one[2])) for one in _open(db, tenant_id)]


def waits_for_person(db: Any, tenant_id: UUID, attempt_id: UUID) -> bool:
    """The send of this attempt ended unknown: nothing tries it again."""
    sent = deliveries(tenant_id)
    return (
        db.scalar(
            sa.select(sent.id).where(
                sent.tenant_id == tenant_id,
                sent.idempotency_key == f"publication:{attempt_id}",
                sent.state == "reconciliation_required",
            )
        )
        is not None
    )


def _sent(db: Any, tenant_id: UUID, attempt_id: UUID) -> Any:
    """The send of this attempt, held."""
    held = deliveries(tenant_id)
    return db.execute(
        sa.select(held)
        .where(
            held.tenant_id == tenant_id,
            held.idempotency_key == f"publication:{attempt_id}",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()


def going(db: Any, tenant_id: UUID, attempt_id: UUID) -> bool:
    """It is being sent this moment."""
    row = _sent(db, tenant_id, attempt_id)
    return row is not None and row.state == "in_flight"


def _shut(
    db: Any, tenant_id: UUID, row: Any, published: bool, actor_id: UUID | None
) -> None:
    """Delivered, or closed as not sent, which nothing sends again."""
    was = str(row.state)
    now = datetime.now(UTC)
    if published:
        row.state = "delivered"
        row.delivered_at = now
        row.error_code = None
    else:
        row.state = "dead_letter"
        row.error_code = NOT_SENT
    row.terminal_at = now
    row.next_attempt_at = None
    row.leased_until = None
    record_operation(
        db,
        action="delivery.reconciled" if actor_id else "delivery.not_sent",
        entity_type="delivery_attempt",
        entity_id=str(row.id),
        actor_admin_id=actor_id,
        tenant_id=tenant_id,
        details={"was": was, "published": published},
    )
    db.flush()


def close(
    db: Any, tenant_id: UUID, attempt_id: UUID, published: bool, actor_id: UUID
) -> bool:
    """A person looked at the channel, or tries again: the old send is closed
    here too. False while it is being sent."""
    row = _sent(db, tenant_id, attempt_id)
    if row is None or row.state == "delivered" or row.error_code == NOT_SENT:
        return True
    if row.state == "in_flight":
        return False
    _shut(db, tenant_id, row, published, actor_id)
    return True


def take_back(
    db: Any, tenant_id: UUID, attempt_id: UUID, actor_id: UUID | None = None
) -> bool:
    """True: the connection hasn't had it and now never will from here."""
    row = _sent(db, tenant_id, attempt_id)
    if row is None or row.error_code == NOT_SENT:
        return True
    if row.state not in ("pending", "retryable", "dead_letter"):
        return False
    _shut(db, tenant_id, row, False, actor_id)
    return True


def hand_over(event: Any, db: Any) -> None:
    """The relay's handler for ``publishing.dispatch.v1``: one delivery and its
    task, in the handler's own save. Safe to run again."""
    tenant_id = event.tenant_id
    said = event.payload
    attempt = str(said["publication_attempt_id"])
    if not still_due(db, tenant_id, UUID(attempt), datetime.now(UTC)):
        return  # cancelled, settled or too late: it never goes out by itself
    found = next(
        (one for one in _open(db, tenant_id) if str(one[0]) == str(said["target_ref"])),
        None,
    )
    if found is None:
        # waits without using up a try; the relay gives up loudly in the end
        raise DeliveryDeferred("that connection is not on", retry_after=900)
    snapshot = said["snapshot"]
    delivery, new = enqueue_delivery(
        db,
        tenant_id=tenant_id,
        installation_id=found[0],
        capability_binding_id=found[1],
        event_type=EVENT,
        idempotency_key=f"publication:{attempt}",
        payload={
            "publication_attempt_id": attempt,
            "title": snapshot["title"],
            "body": snapshot["body"],
            "creative_refs": list(snapshot["creative_refs"]),
        },
    )
    if new:
        queue_delivery(db, tenant_id=tenant_id, delivery_id=delivery.id)


def heard(db: Any, delivery: Any, outcome: Any) -> None:
    """The connector's answer, taken only from the connection that was given
    this attempt, and only for this contract."""
    state = str(delivery.state)
    remote = str(getattr(outcome, "provider_reference", "") or "") or None
    if state == "delivered":
        said = DeliveryOutcome.PUBLISHED if remote else DeliveryOutcome.ACCEPTED
    elif state == "dead_letter":
        said = DeliveryOutcome.FAILED
    else:
        return  # tried again later, or unknown: it stays handed over
    tenant_id = delivery.tenant_id
    held = bindings(tenant_id)
    capability = db.scalar(
        sa.select(held.capability_id).where(held.id == delivery.capability_binding_id)
    )
    if capability != CAPABILITY_ID:
        return
    attempt = str(delivery.payload_json["publication_attempt_id"])
    target = db.scalar(
        sa.select(PublicationDelivery.target_ref)
        .join(
            PublicationAttempt,
            PublicationAttempt.publication_delivery_id == PublicationDelivery.id,
        )
        .where(
            PublicationAttempt.tenant_id == tenant_id,
            PublicationAttempt.id == UUID(attempt),
        )
    )
    if target != str(delivery.installation_id):
        return
    now = datetime.now(UTC)
    try:
        service.record_delivery_observation(
            db,
            scope=TenantScope(tenant_id),
            command=DeliveryObservationV1(
                # a later failure of the same send is its own receipt
                receipt_ref=(
                    f"integration:{delivery.id}:{delivery.attempt_count}:{said.value}"
                ),
                attempt_ref=attempt,
                outcome=said,
                observed_at=now,
                remote_ref=remote,
                error_detail=(
                    str(getattr(outcome, "error_code", "") or "refused")
                    if said == DeliveryOutcome.FAILED
                    else None
                ),
            ),
            recorded_at=now,
        )
    except (TransitionError, PublishingError):
        return  # a person settled it before the answer came, or it was heard


module: Final = ModuleManifest(
    code="integration_publishing",
    version="0.1.0a1",
    core=False,
    joins=("integration", "publishing"),
    job_package="dotmac_integration",
    effects=("none",),
    event_handlers=(
        EventHandlerSpec(
            event_type="publishing.dispatch.v1",
            name="integration_publishing.hand_over",
            handler="dotmac_integration.publishing_link:hand_over",
        ),
    ),
    contributions=(
        Contribution(
            TARGETS_POINT,
            Partner(
                "integration",
                SimpleNamespace(
                    offered=offered,
                    waits_for_person=waits_for_person,
                    close=close,
                    take_back=take_back,
                    going=going,
                ),
            ),
        ),
        Contribution(
            OUTCOMES_POINT, Partner(EVENT, Answers(heard, owner_repeats=True))
        ),
    ),
)

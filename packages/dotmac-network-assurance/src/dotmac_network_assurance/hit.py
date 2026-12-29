"""Three facts about a customer and an outage, kept apart: hit (an affected
item of the outage), with somebody to tell or not (its reason), and told (the
notice's evidence). A customer with nobody to tell yet is asked about again."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_assurance.contracts import ClassifyImpact, ImpactSeverity
from dotmac_network_assurance.models import Impact, Incident, NotificationEvidence
from dotmac_network_assurance.notices import key_of
from dotmac_network_assurance.service import classify_impact

#: The kind of an affected item that is a customer, found, not named by anyone.
CUSTOMER: Final = "customer"
HIT: Final = "hit"
NOBODY: Final = "nobody_to_tell"


def note_hit(
    db: Session,
    tenant_id: UUID,
    incident: Incident,
    customer_ids: Iterable[UUID],
    now: datetime,
) -> None:
    for customer_id in set(customer_ids):
        classify_impact(
            db,
            tenant_id=tenant_id,
            command=ClassifyImpact(
                incident_id=incident.id,
                subject_ref=str(customer_id),
                subject_kind=CUSTOMER,
                severity=ImpactSeverity(incident.severity),
                topology_path_ref=None,
                reason_code=HIT,
                evaluated_at=now,
            ),
        )


def _evidence(db: Session, tenant_id: UUID, incident_id: UUID) -> set[str]:
    return set(
        db.scalars(
            select(NotificationEvidence.delivery_ref).where(
                NotificationEvidence.tenant_id == tenant_id,
                NotificationEvidence.incident_id == incident_id,
            )
        )
    )


def told_of(db: Session, tenant_id: UUID, incident_id: UUID) -> set[UUID]:
    """Customers who have had a message that this outage began."""
    opening = f"outage:{incident_id}:"
    return {
        UUID(key.removeprefix(opening).removesuffix(":open"))
        for key in _evidence(db, tenant_id, incident_id)
        if key.startswith(opening) and key.endswith(":open")
    }


def note_heard(
    db: Session,
    tenant_id: UUID,
    incident: Incident,
    customer_id: UUID,
    reason: str,
) -> None:
    """Why a customer hit is sent nothing for this one."""
    row = db.scalar(
        select(Impact).where(
            Impact.tenant_id == tenant_id,
            Impact.incident_id == incident.id,
            Impact.subject_ref == str(customer_id),
        )
    )
    if row is not None:
        row.reason_code = reason[:120]


def carry_told(
    db: Session, tenant_id: UUID, source: Incident, target: Incident, now: datetime
) -> None:
    """Who heard of the one has heard of the other: not told again."""
    said = _evidence(db, tenant_id, target.id)
    for customer_id in told_of(db, tenant_id, source.id):
        key = key_of(target.id, customer_id, solved=False)
        if key in said:
            continue
        db.add(
            NotificationEvidence(
                tenant_id=tenant_id,
                incident_id=target.id,
                subject_ref=str(customer_id),
                channel="notice",
                delivery_ref=key,
                delivered_at=now,
            )
        )
    db.flush()


def not_yet_told(db: Session, tenant_id: UUID, incident: Incident) -> list[UUID]:
    """Customers hit by this outage who have had no message about its start."""
    said = _evidence(db, tenant_id, incident.id)
    held = db.scalars(
        select(Impact.subject_ref).where(
            Impact.tenant_id == tenant_id,
            Impact.incident_id == incident.id,
            Impact.subject_kind == CUSTOMER,
        )
    )
    return [
        UUID(ref)
        for ref in held
        if key_of(incident.id, UUID(ref), solved=False) not in said
    ]


def note_told(
    db: Session,
    tenant_id: UUID,
    incident: Incident,
    asked: Iterable[UUID],
    told: set[UUID],
    now: datetime,
    why: dict[UUID, str] | None = None,
) -> None:
    said = _evidence(db, tenant_id, incident.id)
    for customer_id in set(asked):
        key = key_of(incident.id, customer_id, solved=False)
        row = db.scalar(
            select(Impact).where(
                Impact.tenant_id == tenant_id,
                Impact.incident_id == incident.id,
                Impact.subject_ref == str(customer_id),
            )
        )
        if row is not None:
            reason = (why or {}).get(customer_id)
            nobody = f"{NOBODY}: {reason}" if reason else NOBODY
            row.reason_code = HIT if customer_id in told or key in said else nobody
        if customer_id in told and key not in said:
            db.add(
                NotificationEvidence(
                    tenant_id=tenant_id,
                    incident_id=incident.id,
                    subject_ref=str(customer_id),
                    channel="notice",
                    delivery_ref=key,
                    delivered_at=now,
                )
            )
    db.flush()

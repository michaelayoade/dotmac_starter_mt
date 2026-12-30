"""What a person does with outages and maintenance: each is one command of this
module, and naming the services and telling their customers go in the same
save."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_assurance.contracts import (
    ClassifyImpact,
    ImpactSeverity,
    IncidentState,
    MaintenanceState,
    OpenIncident,
    ResolveIncident,
    ScheduleMaintenance,
    UpdateIncident,
)
from dotmac_network_assurance.hit import CUSTOMER, carry_told
from dotmac_network_assurance.models import Impact, Incident, MaintenanceWindow
from dotmac_network_assurance.outages import (
    JOINED,
    device_names,
    name_hit,
    names_a_device,
)
from dotmac_network_assurance.service import (
    AssuranceConflict,
    AssuranceNotFound,
    classify_impact,
    note_times,
    open_incident,
    resolve_incident,
    schedule_maintenance,
    update_incident,
)

#: Its entry's target has ``choices(ctx)`` -> ``[(kind, label)]`` and
#: ``open(ctx, kind, incident_id, title)``.
FOLLOW_UP: Final = "network_assurance.follow_up"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _held(db: Session, tenant_id: UUID, incident_id: UUID) -> Incident:
    row = db.scalar(
        select(Incident)
        .where(Incident.tenant_id == tenant_id, Incident.id == incident_id)
        .with_for_update()
    )
    if row is None:
        raise AssuranceNotFound("incident not found")
    return row


def add_affected(
    db: Session,
    *,
    tenant_id: UUID,
    incident_id: UUID,
    affected: str,
    now: datetime,
    summary: str = "",
) -> None:
    """A device, site or service the outage touches. More customers will read
    the words, so they are looked at again; ``summary`` replaces them."""
    row = _held(db, tenant_id, incident_id)
    if row.resolved_at is not None:
        raise AssuranceConflict("this outage is over")
    if row.state != IncidentState.PROPOSED:
        words = summary.strip()[:240] or row.summary
        named = [*named_refs(db, tenant_id, incident_id), affected.strip()]
        if names_a_device(words, device_names(db, tenant_id, named)):
            raise Unnamed("say what happened without naming a device")
        row.summary = words
    classify_impact(
        db,
        tenant_id=tenant_id,
        command=ClassifyImpact(
            incident_id=incident_id,
            subject_ref=affected.strip(),
            subject_kind="declared",
            severity=ImpactSeverity(row.severity),
            topology_path_ref=None,
            reason_code="declared",
            evaluated_at=now,
        ),
    )
    name_hit(db, tenant_id=tenant_id, incident=row)


def declare(
    db: Session,
    *,
    tenant_id: UUID,
    record_id: UUID,
    summary: str,
    severity: str,
    affected: str,
    actor_ref: str,
    now: datetime,
    began: datetime | None = None,
    why: str = "",
) -> UUID:
    made = open_incident(
        db,
        tenant_id=tenant_id,
        command=OpenIncident(
            code=f"INC-{record_id.hex[:10].upper()}",
            summary=summary,
            severity=ImpactSeverity(severity),
            detected_at=began or now,
            detection_ref=f"declared:{actor_ref}"[:240],
            source_observation_refs=(),
        ),
    )
    row = _held(db, tenant_id, made.id)
    if began is not None:
        row.confirmed_at = now  # a person said it now, whenever it began
    _said(
        db,
        row,
        began=began,
        ended=None,
        why=why,
        actor_ref=actor_ref,
        now=now,
    )
    if affected.strip():
        add_affected(
            db,
            tenant_id=tenant_id,
            incident_id=made.id,
            affected=affected,
            now=now,
        )
    return made.id


def move(
    db: Session,
    *,
    tenant_id: UUID,
    incident_id: UUID,
    to: IncidentState,
    actor_ref: str,
) -> None:
    row = _held(db, tenant_id, incident_id)
    update_incident(
        db,
        tenant_id=tenant_id,
        command=UpdateIncident(
            incident_id=incident_id,
            expected=IncidentState(row.state),
            requested=to,
            evidence_ref=actor_ref,
        ),
    )


def solve(
    db: Session,
    *,
    tenant_id: UUID,
    incident_id: UUID,
    what: str,
    actor_ref: str,
    now: datetime,
    cause: str = "",
    ended: datetime | None = None,
    why: str = "",
) -> None:
    row = _held(db, tenant_id, incident_id)
    if ended is not None and ended < _aware(row.detected_at):
        raise TimeRefused("it can't end before it began")
    _said(
        db,
        row,
        began=None,
        ended=ended,
        why=why,
        actor_ref=actor_ref,
        now=now,
    )
    row.cause = cause.strip()[:200] or None
    resolve_incident(
        db,
        tenant_id=tenant_id,
        command=ResolveIncident(
            incident_id=incident_id,
            expected=IncidentState(row.state),
            resolution_code="solved",
            resolution_summary=what,
            resolved_at=ended or now,
            evidence_ref=actor_ref,
        ),
    )
    name_hit(db, tenant_id=tenant_id, incident=row)


def join_into(
    db: Session,
    *,
    tenant_id: UUID,
    incident_id: UUID,
    target_id: UUID,
    actor_ref: str,
    now: datetime,
) -> None:
    """One fault recorded twice: what the first names goes into the second, who
    heard of it is not told again, and nothing is said to be solved."""
    if incident_id == target_id:
        raise AssuranceConflict("an outage is not joined into itself")
    row = _held(db, tenant_id, incident_id)
    target = _held(db, tenant_id, target_id)
    if row.resolved_at is not None or target.resolved_at is not None:
        raise AssuranceConflict("this outage is over")
    if target.state == IncidentState.PROPOSED and row.state != IncidentState.PROPOSED:
        raise AssuranceConflict("a declared outage does not go into a proposal")
    for item in db.scalars(
        select(Impact).where(
            Impact.tenant_id == tenant_id,
            Impact.incident_id == row.id,
            Impact.subject_kind != CUSTOMER,
        )
    ).all():
        classify_impact(
            db,
            tenant_id=tenant_id,
            command=ClassifyImpact(
                incident_id=target.id,
                subject_ref=item.subject_ref,
                subject_kind=item.subject_kind,
                severity=ImpactSeverity(target.severity),
                topology_path_ref=item.topology_path_ref,
                reason_code="joined",
                evaluated_at=now,
            ),
        )
    target.source_observation_refs = list(
        dict.fromkeys([*target.source_observation_refs, *row.source_observation_refs])
    )
    carry_told(db, tenant_id, row, target, now)
    resolve_incident(
        db,
        tenant_id=tenant_id,
        command=ResolveIncident(
            incident_id=row.id,
            expected=IncidentState(row.state),
            resolution_code=JOINED,
            resolution_summary=f"Joined into {target.code}",
            resolved_at=now,
            evidence_ref=actor_ref,
        ),
    )
    name_hit(db, tenant_id=tenant_id, incident=row)
    name_hit(db, tenant_id=tenant_id, incident=target)


class TimeRefused(AssuranceConflict):
    """A said moment is in the future, ends before it began, or has no reason."""


def _said(
    db: Session,
    row: Incident,
    *,
    began: datetime | None,
    ended: datetime | None,
    why: str,
    actor_ref: str,
    now: datetime,
) -> None:
    """A moment a person says instead of now: never ahead of now, with its
    reason, and kept with who said it and when."""
    said = {k: v for k, v in (("began", began), ("ended", ended)) if v}
    if not said:
        return
    if not why.strip() or any(v > now for v in said.values()):
        raise TimeRefused("a past moment, with its reason")
    note_times(
        db,
        row,
        actor_ref,
        {**{k: v.isoformat() for k, v in said.items()}, "reason": why.strip()[:240]},
        now,
    )


class Unnamed(AssuranceConflict):
    """The words customers would read are empty or name a device."""


def named_refs(db: Session, tenant_id: UUID, incident_id: UUID) -> list[str]:
    return list(
        db.scalars(
            select(Impact.subject_ref).where(
                Impact.tenant_id == tenant_id,
                Impact.incident_id == incident_id,
                Impact.subject_kind != CUSTOMER,
            )
        )
    )


def confirm(
    db: Session,
    *,
    tenant_id: UUID,
    incident_id: UUID,
    summary: str,
    actor_ref: str,
) -> None:
    """A proposed outage is one: who is hit is named and told."""
    row = _held(db, tenant_id, incident_id)
    if row.state != IncidentState.PROPOSED:
        raise AssuranceConflict("this outage is not a proposal")
    words = summary.strip()[:240]
    named = device_names(db, tenant_id, named_refs(db, tenant_id, incident_id))
    if not words or names_a_device(words, named):
        raise Unnamed("say what happened without naming a device")
    row.summary = words
    move(
        db,
        tenant_id=tenant_id,
        incident_id=incident_id,
        to=IncidentState.OPEN,
        actor_ref=actor_ref,
    )
    name_hit(db, tenant_id=tenant_id, incident=row)


def plan_maintenance(
    db: Session,
    *,
    tenant_id: UUID,
    record_id: UUID,
    summary: str,
    starts_at: datetime,
    ends_at: datetime,
    affected: str,
) -> UUID:
    """Planned work. Its words may reach customers: they name no device."""
    if names_a_device(summary, device_names(db, tenant_id, [affected.strip()])):
        raise Unnamed("say what the work is without naming a device")
    return schedule_maintenance(
        db,
        tenant_id=tenant_id,
        command=ScheduleMaintenance(
            code=f"MNT-{record_id.hex[:10].upper()}",
            summary=summary,
            starts_at=starts_at,
            ends_at=ends_at,
            scope_refs=(affected.strip(),) if affected.strip() else (),
        ),
    ).id


def cancel_maintenance(db: Session, *, tenant_id: UUID, window_id: UUID) -> None:
    row = db.scalar(
        select(MaintenanceWindow)
        .where(
            MaintenanceWindow.tenant_id == tenant_id,
            MaintenanceWindow.id == window_id,
        )
        .with_for_update()
    )
    if row is None or row.state != MaintenanceState.SCHEDULED.value:
        raise AssuranceConflict("only a scheduled window is cancelled")
    row.state = MaintenanceState.CANCELLED.value
    db.flush()


__all__ = [
    "FOLLOW_UP",
    "add_affected",
    "cancel_maintenance",
    "declare",
    "move",
    "plan_maintenance",
    "solve",
]

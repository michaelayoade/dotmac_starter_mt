"""Delegation records: from whom, to whom, from date, to date.

A delegation grants nothing by itself. It is checked at the vote, it cannot be
passed on (only the direct record counts), and it never lets anyone approve
their own item. Dates are inclusive and compared with today's date in the
organisation's time zone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_approvals.contracts import (
    DelegationRefused,
    PermissionCheck,
    PermissionRefused,
)
from dotmac_approvals.models import ApprovalDelegation
from dotmac_approvals.organisation_time import organisation_today
from dotmac_approvals.process_contracts import MANAGE_DELEGATIONS_PERMISSION


@dataclass(frozen=True, slots=True)
class DelegationView:
    id: UUID
    from_person: UUID
    to_person: UUID
    starts_on: date
    ends_on: date
    revoked_at: datetime | None


def _view(row: ApprovalDelegation) -> DelegationView:
    return DelegationView(
        id=row.id,
        from_person=row.from_person,
        to_person=row.to_person,
        starts_on=row.starts_on,
        ends_on=row.ends_on,
        revoked_at=row.revoked_at,
    )


def _audit(
    db: Session, tenant_id: UUID, actor: UUID, action: str, row: ApprovalDelegation
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=str(actor),
        action=action,
        entity_type="approvals.delegation",
        entity_id=str(row.id),
        details={
            "from_person": str(row.from_person),
            "to_person": str(row.to_person),
            "starts_on": row.starts_on.isoformat(),
            "ends_on": row.ends_on.isoformat(),
        },
    )


def create_delegation(
    db: Session,
    *,
    tenant_id: UUID,
    created_by: UUID,
    from_person: UUID,
    to_person: UUID,
    starts_on: date,
    ends_on: date,
    permissions: PermissionCheck,
) -> DelegationView:
    """Record a delegation. People record their own; recording one for somebody
    else needs the delegation permission."""
    if created_by != from_person and not permissions.holds(
        created_by, MANAGE_DELEGATIONS_PERMISSION
    ):
        raise PermissionRefused("only a permitted person may delegate for another")
    if created_by == to_person:
        raise DelegationRefused("nobody may hand a right to themselves")
    if from_person == to_person:
        raise DelegationRefused("a delegation needs two different people")
    if ends_on < starts_on:
        raise DelegationRefused("a delegation cannot end before it starts")
    row = ApprovalDelegation(
        tenant_id=tenant_id,
        from_person=from_person,
        to_person=to_person,
        starts_on=starts_on,
        ends_on=ends_on,
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    _audit(db, tenant_id, created_by, "approvals.delegation_created", row)
    return _view(row)


def revoke_delegation(
    db: Session,
    *,
    tenant_id: UUID,
    delegation_id: UUID,
    revoked_by: UUID,
    permissions: PermissionCheck,
) -> DelegationView:
    row = db.execute(
        select(ApprovalDelegation)
        .where(
            ApprovalDelegation.tenant_id == tenant_id,
            ApprovalDelegation.id == delegation_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise DelegationRefused(f"no delegation {delegation_id}")
    if revoked_by != row.from_person and not permissions.holds(
        revoked_by, MANAGE_DELEGATIONS_PERMISSION
    ):
        raise PermissionRefused("only the delegator or a permitted person may revoke")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        db.flush()
        _audit(db, tenant_id, revoked_by, "approvals.delegation_revoked", row)
    return _view(row)


def list_delegations(
    db: Session, *, tenant_id: UUID, from_person: UUID | None = None
) -> tuple[DelegationView, ...]:
    query = select(ApprovalDelegation).where(ApprovalDelegation.tenant_id == tenant_id)
    if from_person is not None:
        query = query.where(ApprovalDelegation.from_person == from_person)
    query = query.order_by(ApprovalDelegation.starts_on, ApprovalDelegation.id)
    return tuple(_view(row) for row in db.scalars(query))


def active_delegators(
    db: Session, *, tenant_id: UUID, to_person: UUID
) -> frozenset[UUID]:
    """Everyone who has delegated to this person today."""
    today = organisation_today(db, tenant_id)
    return frozenset(
        db.scalars(
            select(ApprovalDelegation.from_person).where(
                ApprovalDelegation.tenant_id == tenant_id,
                ApprovalDelegation.to_person == to_person,
                ApprovalDelegation.revoked_at.is_(None),
                ApprovalDelegation.starts_on <= today,
                ApprovalDelegation.ends_on >= today,
            )
        )
    )


def stand_ins(db: Session, *, tenant_id: UUID, from_person: UUID) -> frozenset[UUID]:
    """Who acts for this person today."""
    today = organisation_today(db, tenant_id)
    return frozenset(
        db.scalars(
            select(ApprovalDelegation.to_person).where(
                ApprovalDelegation.tenant_id == tenant_id,
                ApprovalDelegation.from_person == from_person,
                ApprovalDelegation.revoked_at.is_(None),
                ApprovalDelegation.starts_on <= today,
                ApprovalDelegation.ends_on >= today,
            )
        )
    )


def delegation_is_recorded(
    db: Session, *, tenant_id: UUID, from_person: UUID, to_person: UUID
) -> bool:
    """Used at the vote: the matching rows are locked FOR SHARE, so a revocation
    either committed first or waits for the vote."""
    today = organisation_today(db, tenant_id)
    found = db.scalars(
        select(ApprovalDelegation.id)
        .where(
            ApprovalDelegation.tenant_id == tenant_id,
            ApprovalDelegation.from_person == from_person,
            ApprovalDelegation.to_person == to_person,
            ApprovalDelegation.revoked_at.is_(None),
            ApprovalDelegation.starts_on <= today,
            ApprovalDelegation.ends_on >= today,
        )
        .with_for_update(read=True)
    ).all()
    return bool(found)


__all__ = [
    "MANAGE_DELEGATIONS_PERMISSION",
    "DelegationView",
    "active_delegators",
    "create_delegation",
    "delegation_is_recorded",
    "list_delegations",
    "revoke_delegation",
]

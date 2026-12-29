"""Alarms for what another module says is failing far more than usual."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.permissions import SUPER_ROLE
from sqlalchemy import select

from dotmac_network_observability import service
from dotmac_network_observability.contracts import (
    AlertState,
    OpenAlertEvidence,
    ResolveAlertEvidence,
)
from dotmac_network_observability.models import Alert

#: A Partner's target has ``rising(db, tenant_id) -> list[str]``: what is
#: failing now, each named as the alarm should say it. It may also have
#: ``quiet(db, tenant_id) -> bool``: its alarms are listed and nobody is told.
TROUBLES: Final = "network_observability.troubles"


def held(db: Any, tenant_id: UUID, role: str) -> bool:
    """Whether an active person holds the role."""
    return (
        db.scalar(
            select(Party.id)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.party_id == Party.id)
                & (PartyRoleGrant.tenant_id == Party.tenant_id),
            )
            .join(
                Role,
                (Role.id == PartyRoleGrant.role_id)
                & (Role.tenant_id == PartyRoleGrant.tenant_id),
            )
            .where(
                Party.tenant_id == tenant_id,
                Party.is_active.is_(True),
                Role.slug == role,
            )
            .limit(1)
        )
        is not None
    )


def reached(db: Any, tenant_id: UUID, roles: set[str]) -> set[str]:
    """The roles an alarm is told to: the super administrators where the named
    ones are nobody."""
    if any(role and held(db, tenant_id, role) for role in roles):
        return roles
    return {SUPER_ROLE}


def quiet(db: Any, tenant_id: UUID) -> set[str]:
    """The alarm rules whose alarms are listed only, as their source says now."""
    try:
        sources = active_contributions(TROUBLES)
    except ContributionError:
        return set()
    found = set()
    for source in sources:
        asked = getattr(source.target, "quiet", None)  # type: ignore[attr-defined]
        if asked is not None and asked(db, tenant_id):
            found.add(f"troubles:{source.code}")  # type: ignore[attr-defined]
    return found


def watch(db: Any, tenant_id: UUID, now: datetime) -> None:
    """Open an alarm for each thing rising; close those that have stopped."""
    try:
        sources = active_contributions(TROUBLES)
    except ContributionError:
        return
    for source in sources:
        rule = f"troubles:{source.code}"  # type: ignore[attr-defined]
        rising = {s[:200] for s in source.target.rising(db, tenant_id)}  # type: ignore[attr-defined]
        standing = {
            alert.subject_ref: alert
            for alert in db.scalars(
                select(Alert).where(
                    Alert.tenant_id == tenant_id,
                    Alert.rule_ref == rule,
                    Alert.state == AlertState.OPEN.value,
                )
            )
        }
        evidence = f"troubles:{now.isoformat()}"
        for subject in sorted(rising - set(standing)):
            service.open_alert_evidence(
                db,
                tenant_id=tenant_id,
                command=OpenAlertEvidence(subject, rule, "warning", evidence, now),
            )
        for subject in sorted(set(standing) - rising):
            service.resolve_alert_evidence(
                db,
                tenant_id=tenant_id,
                command=ResolveAlertEvidence(
                    standing[subject].id, AlertState.OPEN, evidence, now
                ),
            )

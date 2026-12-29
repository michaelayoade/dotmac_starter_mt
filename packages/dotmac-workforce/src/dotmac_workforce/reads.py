"""Assignment-rule reads: typed views, never ORM rows."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workforce._store import (
    decision_view,
    load_rules,
    load_settings,
    member_view,
    team_view,
    tenant_of,
)
from dotmac_workforce.contracts import (
    AssignmentSettingsView,
    DecisionView,
    MemberView,
    OutcomeView,
    RuleView,
    TeamView,
)
from dotmac_workforce.models import (
    AssignmentDecision,
    AssignmentOutcome,
    TeamMembership,
    WorkforceTeam,
)


def rules(
    db: Session,
    *,
    scope: TenantScope,
    subject_type: str | None = None,
    active: bool | None = None,
) -> Sequence[RuleView]:
    """Rules in the order they are tried (priority high to low, then oldest)."""
    return load_rules(db, tenant_of(scope), subject_type=subject_type, active=active)


def rule(db: Session, *, scope: TenantScope, rule_id: UUID) -> RuleView | None:
    return next((r for r in rules(db, scope=scope) if r.id == rule_id), None)


def settings(
    db: Session, *, scope: TenantScope, subject_type: str
) -> AssignmentSettingsView:
    """The saved settings, or the defaults (off, 'first', no limit) when none."""
    return load_settings(db, tenant_of(scope), subject_type)


def decisions_for(
    db: Session,
    *,
    scope: TenantScope,
    subject_type: str,
    subject_reference: str,
    limit: int = 50,
) -> Sequence[DecisionView]:
    rows = db.scalars(
        select(AssignmentDecision)
        .where(
            AssignmentDecision.tenant_id == tenant_of(scope),
            AssignmentDecision.subject_type == subject_type,
            AssignmentDecision.subject_reference == subject_reference,
        )
        .order_by(AssignmentDecision.at.desc(), AssignmentDecision.id.desc())
        .limit(limit)
    )
    decisions = list(rows)
    found: dict[UUID, list[OutcomeView]] = {}
    if decisions:
        for line in db.scalars(
            select(AssignmentOutcome)
            .where(
                AssignmentOutcome.tenant_id == tenant_of(scope),
                AssignmentOutcome.decision_id.in_([d.id for d in decisions]),
            )
            .order_by(
                AssignmentOutcome.at, AssignmentOutcome.created_at, AssignmentOutcome.id
            )
        ):
            found.setdefault(line.decision_id, []).append(
                OutcomeView(line.person_id, line.code, line.at, line.team_id)
            )
    return [decision_view(r, found.get(r.id, ())) for r in decisions]


def teams(db: Session, *, scope: TenantScope) -> Sequence[TeamView]:
    rows = db.scalars(
        select(WorkforceTeam)
        .where(WorkforceTeam.tenant_id == tenant_of(scope))
        .order_by(WorkforceTeam.name, WorkforceTeam.id)
    )
    return [team_view(r) for r in rows]


def members(db: Session, *, scope: TenantScope, team_id: UUID) -> Sequence[MemberView]:
    """Active members of a team."""
    rows = db.scalars(
        select(TeamMembership)
        .where(
            TeamMembership.tenant_id == tenant_of(scope),
            TeamMembership.team_id == team_id,
            TeamMembership.active.is_(True),
            TeamMembership.left_at.is_(None),
        )
        .order_by(TeamMembership.worker_reference)
    )
    return [member_view(r) for r in rows]


def should_rerun(
    settings: AssignmentSettingsView, changed_facts: Sequence[str]
) -> bool:
    """True when a changed fact is one the subject kind asked to re-run on
    (the application also re-runs on request)."""
    return bool(set(settings.rerun_facts) & set(changed_facts))


__all__ = [
    "decisions_for",
    "members",
    "rule",
    "rules",
    "settings",
    "should_rerun",
    "teams",
]

"""Rows to typed views, and the small database helpers the commands share."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import insert as generic_insert
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_workforce.contracts import (
    AssignmentSettingsView,
    DecisionView,
    MemberView,
    OutcomeView,
    PersonRole,
    RulePerson,
    RuleView,
    TeamView,
)
from dotmac_workforce.models import (
    AssignmentDecision,
    AssignmentRule,
    AssignmentRulePerson,
    AssignmentSetting,
    TeamMembership,
    WorkforceTeam,
)


def tenant_of(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-workforce requires TenantScope")
    return scope.tenant_id


def dialect_insert(db: Session, model: type) -> Any:
    """An INSERT that supports ON CONFLICT on the connected dialect."""
    name = db.get_bind().dialect.name
    if name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert

        return insert(model)
    if name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        return sqlite_insert(model)
    return generic_insert(model)


def rule_view(row: AssignmentRule, people: list[AssignmentRulePerson]) -> RuleView:
    return RuleView(
        id=row.id,
        name=row.name,
        subject_types=tuple(row.subject_types or ()),
        priority=row.priority,
        conditions=tuple(dict(c) for c in (row.conditions or ())),
        team_id=row.team_id,
        strategy=row.strategy,
        everyone_on_team=row.everyone_on_team,
        clear_earlier=row.clear_earlier,
        max_open=row.max_open,
        active=row.active,
        version=row.version,
        pick_role=row.pick_role,
        people=tuple(
            RulePerson(p.role, p.person_id, p.position)
            for p in sorted(people, key=lambda p: (p.position, str(p.person_id)))
        ),
        created_at=row.created_at,
    )


def load_rules(
    db: Session,
    tenant_id: UUID,
    *,
    subject_type: str | None = None,
    active: bool | None = None,
) -> list[RuleView]:
    stmt = select(AssignmentRule).where(AssignmentRule.tenant_id == tenant_id)
    if active is not None:
        stmt = stmt.where(AssignmentRule.active.is_(active))
    rows = db.scalars(
        stmt.order_by(
            AssignmentRule.priority.desc(),
            AssignmentRule.created_at.asc(),
            AssignmentRule.id.asc(),
        )
    ).all()
    if not rows:
        return []
    by_rule: dict[UUID, list[AssignmentRulePerson]] = {r.id: [] for r in rows}
    for person in db.scalars(
        select(AssignmentRulePerson).where(
            AssignmentRulePerson.tenant_id == tenant_id,
            AssignmentRulePerson.rule_id.in_(list(by_rule)),
        )
    ):
        by_rule[person.rule_id].append(person)
    views = [rule_view(r, by_rule[r.id]) for r in rows]
    if subject_type is not None:
        views = [
            v for v in views if not v.subject_types or subject_type in v.subject_types
        ]
    return views


def load_settings(
    db: Session, tenant_id: UUID, subject_type: str
) -> AssignmentSettingsView:
    row = db.scalar(
        select(AssignmentSetting).where(
            AssignmentSetting.tenant_id == tenant_id,
            AssignmentSetting.subject_type == subject_type,
        )
    )
    if row is None:
        return AssignmentSettingsView(subject_type, False, "first", None, (), 0)
    return AssignmentSettingsView(
        row.subject_type,
        row.enabled,
        row.apply,
        row.max_open,
        tuple(row.rerun_facts or ()),
        row.version,
    )


def decision_view(
    row: AssignmentDecision, results: Sequence[OutcomeView] = ()
) -> DecisionView:
    return DecisionView(
        id=row.id,
        subject_type=row.subject_type,
        subject_reference=row.subject_reference,
        outcome=row.outcome,
        rule_id=row.rule_id,
        rule_version=row.rule_version,
        team_id=row.team_id,
        people=tuple(
            PersonRole(p["role"], UUID(p["person_id"])) for p in (row.people or ())
        ),
        candidates=tuple(row.candidates or ()),
        trace=tuple(row.trace or ()),
        facts=dict(row.facts or {}),
        at=row.at,
        actor_reference=row.actor_reference,
        rules=tuple(row.rules or ()),
        results=tuple(results),
    )


def team_view(row: WorkforceTeam) -> TeamView:
    return TeamView(
        row.id,
        row.code,
        row.name,
        row.description,
        row.lead_reference,
        row.auto_assign,
        row.active,
        row.version,
    )


def member_view(row: TeamMembership) -> MemberView:
    return MemberView(
        row.team_id,
        row.worker_reference,
        row.role,
        row.available,
        row.weight,
        row.joined_at,
        row.left_at,
    )


def json_safe(value: Any) -> Any:
    """Plain JSON for the decision record (UUIDs and datetimes as text)."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(v) for v in value]
    return value

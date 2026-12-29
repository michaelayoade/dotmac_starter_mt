"""Workforce persistence contract."""

from __future__ import annotations

from datetime import date, datetime
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, ignored, moves, says
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("workforce")
_JSON = JSON().with_variant(JSONB(), "postgresql")


class WorkforceTeam(Base, TimestampMixin):
    __tablename__ = "workforce_teams"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_workforce_teams_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_workforce_teams_tenant_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    lead_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    auto_assign: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    version: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default="1"
    )
    # The database removes these with a team; said here so that history sees it.
    members: Mapped[list[TeamMembership]] = relationship(cascade="all, delete-orphan")
    shifts: Mapped[list[WorkforceShift]] = relationship(cascade="all, delete-orphan")


class WorkforceSkill(Base, TimestampMixin):
    __tablename__ = "workforce_skills"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_workforce_skills_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_workforce_skills_tenant_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    ended_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    held: Mapped[list[WorkerSkill]] = relationship(cascade="all, delete-orphan")


class TeamMembership(Base, TimestampMixin):
    __tablename__ = "team_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_team_memberships_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "team_id",
            "worker_reference",
            name="uq_team_memberships_tenant_team_worker",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "team_id"],
            [f"{SCHEMA}.workforce_teams.tenant_id", f"{SCHEMA}.workforce_teams.id"],
            ondelete="CASCADE",
            name="fk_team_memberships_tenant_team",
        ),
        Index("ix_team_memberships_tenant_worker", "tenant_id", "worker_reference"),
        CheckConstraint("weight BETWEEN 0 AND 100", name="ck_team_memberships_weight"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    team_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    worker_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    role: Mapped[str | None] = mapped_column(String(40), nullable=True)
    available: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    weight: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default="1"
    )
    left_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WorkerSkill(Base, TimestampMixin):
    __tablename__ = "worker_skills"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_worker_skills_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "worker_reference",
            "skill_id",
            name="uq_worker_skills_tenant_worker_skill",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "skill_id"],
            [f"{SCHEMA}.workforce_skills.tenant_id", f"{SCHEMA}.workforce_skills.id"],
            ondelete="CASCADE",
            name="fk_worker_skills_tenant_skill",
        ),
        CheckConstraint(
            "proficiency BETWEEN 1 AND 5", name="ck_worker_skills_proficiency"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    worker_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    skill_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    proficiency: Mapped[int] = mapped_column(Integer(), nullable=False)
    verified_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)


class WorkforceShift(Base, TimestampMixin):
    __tablename__ = "workforce_shifts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_workforce_shifts_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "team_id"],
            [f"{SCHEMA}.workforce_teams.tenant_id", f"{SCHEMA}.workforce_teams.id"],
            ondelete="CASCADE",
            name="fk_workforce_shifts_tenant_team",
        ),
        Index(
            "ix_workforce_shifts_tenant_team_start",
            "tenant_id",
            "team_id",
            "starts_at",
        ),
        CheckConstraint("ends_at > starts_at", name="ck_workforce_shifts_window"),
        CheckConstraint("capacity > 0", name="ck_workforce_shifts_capacity"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    team_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    capacity: Mapped[int] = mapped_column(Integer(), nullable=False)
    ended_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)


class WorkforceAvailability(Base, TimestampMixin):
    __tablename__ = "workforce_availability"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_workforce_availability_tenant_id_id"
        ),
        # Among standing rows: a withdrawn one is history.
        Index(
            "uq_workforce_availability_tenant_worker_window",
            "tenant_id",
            "worker_reference",
            "starts_at",
            "ends_at",
            unique=True,
            postgresql_where=sa.text("withdrawn_at IS NULL"),
            sqlite_where=sa.text("withdrawn_at IS NULL"),
        ),
        Index(
            "ix_workforce_availability_tenant_worker_start",
            "tenant_id",
            "worker_reference",
            "starts_at",
        ),
        CheckConstraint("ends_at > starts_at", name="ck_workforce_availability_window"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    worker_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    available: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    source_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DispatchDecision(Base, TimestampMixin):
    __tablename__ = "dispatch_decisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_dispatch_decisions_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "work_reference",
            name="uq_dispatch_decisions_tenant_work",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "team_id"],
            [f"{SCHEMA}.workforce_teams.tenant_id", f"{SCHEMA}.workforce_teams.id"],
            name="fk_dispatch_decisions_tenant_team",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "shift_id"],
            [f"{SCHEMA}.workforce_shifts.tenant_id", f"{SCHEMA}.workforce_shifts.id"],
            name="fk_dispatch_decisions_tenant_shift",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "required_skill_id"],
            [f"{SCHEMA}.workforce_skills.tenant_id", f"{SCHEMA}.workforce_skills.id"],
            name="fk_dispatch_decisions_tenant_skill",
        ),
        Index(
            "ix_dispatch_decisions_tenant_worker_time",
            "tenant_id",
            "worker_reference",
            "scheduled_for",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    work_reference: Mapped[str] = mapped_column(String(180), nullable=False)
    team_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    worker_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    required_skill_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    shift_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rationale: Mapped[str] = mapped_column(Text, nullable=False)


# Kept as evidence; nothing shows it.
table_words.say(
    DispatchDecision,
    written_by=("dotmac_workforce.service:dispatch_work",),
    shown=False,
)


def _tenant_fk() -> sa.Column[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class AssignmentSetting(Base, TimestampMixin):
    __tablename__ = "assignment_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assignment_settings_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "subject_type", name="uq_assignment_settings_tenant_subject"
        ),
        CheckConstraint(
            "apply IN ('first', 'all')", name="ck_assignment_settings_apply"
        ),
        CheckConstraint(
            "max_open IS NULL OR max_open >= 0", name="ck_assignment_settings_max_open"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    subject_type: Mapped[str] = mapped_column(String(60), nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    apply: Mapped[str] = mapped_column(
        String(10), nullable=False, default="first", server_default="first"
    )
    max_open: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    rerun_facts: Mapped[list[str]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    version: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default="1"
    )


class AssignmentRule(Base, TimestampMixin):
    __tablename__ = "assignment_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assignment_rules_tenant_id_id"),
        CheckConstraint(
            "strategy IN ('team_only', 'direct', 'round_robin', 'least_loaded')",
            name="ck_assignment_rules_strategy",
        ),
        CheckConstraint(
            "max_open IS NULL OR max_open >= 0", name="ck_assignment_rules_max_open"
        ),
        Index(
            "ix_assignment_rules_tenant_order",
            "tenant_id",
            "active",
            "priority",
            "created_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    subject_types: Mapped[list[str]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    priority: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )
    conditions: Mapped[list[dict[str, object]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    # No key on team_id: Sub's teams stay in Sub in journey 1.
    team_id: Mapped[UUID | None] = reference("Team", why="a team as it was then")
    strategy: Mapped[str] = mapped_column(String(20), nullable=False)
    everyone_on_team: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    clear_earlier: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    max_open: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    active: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    version: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default="1"
    )
    # The role a person chosen from the team takes; no default (not in the draft spec).
    pick_role: Mapped[str | None] = mapped_column(String(40), nullable=True)


class AssignmentRulePerson(Base, TimestampMixin):
    __tablename__ = "assignment_rule_people"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_rule_people_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "rule_id",
            "role",
            "person_id",
            name="uq_assignment_rule_people_rule_role_person",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.assignment_rules.tenant_id", f"{SCHEMA}.assignment_rules.id"],
            ondelete="CASCADE",
            name="fk_assignment_rule_people_tenant_rule",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    person_id: Mapped[UUID] = reference(
        "Person", why="a person in Party; kept as history"
    )
    position: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )


class AssignmentRuleTurn(Base, TimestampMixin):
    __tablename__ = "assignment_rule_turns"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_rule_turns_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "rule_id", name="uq_assignment_rule_turns_tenant_rule"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.assignment_rules.tenant_id", f"{SCHEMA}.assignment_rules.id"],
            ondelete="CASCADE",
            name="fk_assignment_rule_turns_tenant_rule",
        ),
        CheckConstraint("given >= 0", name="ck_assignment_rule_turns_given"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    last_person_id: Mapped[UUID | None] = reference(
        "Last person", why="a person in Party; kept as history"
    )
    given: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )


# Whose turn is next.
table_words.say(
    AssignmentRuleTurn,
    written_by=(
        "dotmac_workforce.assignment:_LockedTurns.read",
        "dotmac_workforce.assignment:_LockedTurns.record",
    ),
    shown=False,
)


class AssignmentDecision(Base, TimestampMixin):
    __tablename__ = "assignment_decisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_assignment_decisions_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [f"{SCHEMA}.assignment_rules.tenant_id", f"{SCHEMA}.assignment_rules.id"],
            name="fk_assignment_decisions_tenant_rule",
        ),
        Index(
            "ix_assignment_decisions_tenant_subject",
            "tenant_id",
            "subject_type",
            "subject_reference",
            "at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    subject_type: Mapped[str] = mapped_column(String(60), nullable=False)
    subject_reference: Mapped[str] = mapped_column(String(180), nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    rule_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    rule_version: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    team_id: Mapped[UUID | None] = reference("Team", why="a team as it was then")
    people: Mapped[list[dict[str, str]]] = mapped_column(
        _JSON, nullable=False, default=list
    )
    candidates: Mapped[list[dict[str, object]]] = mapped_column(
        _JSON, nullable=False, default=list
    )
    # The per-rule explanation (not in the draft spec): why each rule acted or not.
    trace: Mapped[list[dict[str, object]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    # Exactly as sent, in the order sent: plain JSON, which keeps key order.
    facts: Mapped[dict[str, object]] = mapped_column(
        JSON(), nullable=False, default=dict
    )
    # A copy of every rule that acted, as it was then.
    rules: Mapped[list[dict[str, object]]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)


class AssignmentOutcome(Base, TimestampMixin):
    """What really happened to one person after a decision was applied. Written
    once per attempt, never changed (a trigger refuses it, the owner included);
    a tenant's own removal takes it along."""

    __tablename__ = "assignment_outcomes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assignment_outcomes_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "decision_id"],
            [
                f"{SCHEMA}.assignment_decisions.tenant_id",
                f"{SCHEMA}.assignment_decisions.id",
            ],
            name="fk_assignment_outcomes_tenant_decision",
        ),
        CheckConstraint(
            "(person_id IS NULL) <> (team_id IS NULL)",
            name="ck_assignment_outcomes_one_subject",
        ),
        Index(
            "ix_assignment_outcomes_tenant_decision",
            "tenant_id",
            "decision_id",
            "at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    decision_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    person_id: Mapped[UUID | None] = reference(
        "Person", why="a person in Party; kept as history"
    )
    team_id: Mapped[UUID | None] = reference("Team", why="a team as it was then")
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SkillOffer(Base, TimestampMixin):
    """A skill a finished course says somebody has now. It counts once whoever
    keeps skills confirms it."""

    __tablename__ = "skill_offers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_skill_offers_tenant_id_id"),
        UniqueConstraint("tenant_id", "proof", name="uq_skill_offers_proof"),
        ForeignKeyConstraint(
            ["tenant_id", "skill_id"],
            [f"{SCHEMA}.workforce_skills.tenant_id", f"{SCHEMA}.workforce_skills.id"],
            name="fk_skill_offers_tenant_skill",
        ),
        CheckConstraint(
            "status IN ('proposed', 'confirmed', 'declined', 'withdrawn')",
            name="ck_skill_offers_status",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    worker_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    skill_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: the course completion it came from: the same one is offered once
    proof: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    course: Mapped[str] = mapped_column(String(200), nullable=False)
    earned_on: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="proposed")
    #: the held skill its confirmation made or brought back, and when
    gave_skill_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


TENANT_TABLES = (
    "workforce_teams",
    "workforce_skills",
    "team_memberships",
    "worker_skills",
    "skill_offers",
    "workforce_shifts",
    "workforce_availability",
    "dispatch_decisions",
    "assignment_settings",
    "assignment_rules",
    "assignment_rule_people",
    "assignment_rule_turns",
    "assignment_decisions",
    "assignment_outcomes",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        WorkforceTeam,
        WorkforceSkill,
        TeamMembership,
        WorkerSkill,
        WorkforceShift,
        WorkforceAvailability,
        DispatchDecision,
        AssignmentSetting,
        AssignmentRule,
        AssignmentRulePerson,
        AssignmentRuleTurn,
        AssignmentDecision,
        AssignmentOutcome,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


table_words.say(
    AssignmentRulePerson,
    read=("workforce.assignment_rule.read",),
    written_by=("dotmac_workforce.assignment:_write_people",),
    sees=table_words.STAFF,
)
# what the rules chose is shown on the rule, the visit and the ticket
_CHOSEN_READ = (
    "workforce.assignment_rule.read",
    "work_orders.visit.read",
    "ticketing.read",
)
_CHOSEN_SEES = "whoever may open the rule, the visit or the ticket it is listed on"
table_words.say(
    AssignmentDecision,
    read=_CHOSEN_READ,
    written_by=("dotmac_workforce.assignment:propose",),
    sees=_CHOSEN_SEES,
)
table_words.say(
    AssignmentOutcome,
    read=_CHOSEN_READ,
    written_by=("dotmac_workforce.assignment:record_outcome",),
    sees=_CHOSEN_SEES,
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        SkillOffer,
        "proof",
        reference(
            "Course completion",
            why=(
                "The course completion the skill came from; the same one is offered"
                " once."
            ),
        ),
    ),
    (
        SkillOffer,
        "gave_skill_id",
        reference(
            "Skill given",
            why="The held skill that confirming the offer made or brought back.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "AssignmentDecision",
    "AssignmentOutcome",
    "AssignmentRule",
    "AssignmentRulePerson",
    "AssignmentRuleTurn",
    "AssignmentSetting",
    "DispatchDecision",
    "TeamMembership",
    "SkillOffer",
    "WorkerSkill",
    "WorkforceAvailability",
    "WorkforceShift",
    "WorkforceSkill",
    "WorkforceTeam",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(AssignmentDecision.subject_reference, ignored("another record, not a person"))
says(AssignmentOutcome.person_id, ignored("history, kept in the name it was made in"))
says(
    AssignmentRulePerson.person_id,
    moves("place in an assignment rule", "false", keeps_one=True),
)
says(
    AssignmentRuleTurn.last_person_id,
    ignored("history, kept in the name it was made in"),
)
says(
    DispatchDecision.worker_reference,
    ignored("history, kept in the name it was made in"),
)
says(
    TeamMembership.worker_reference,
    moves("team membership", "active", in_merge="active", keeps_one=True),
)
says(
    WorkerSkill.worker_reference,
    moves("skill", "ended_on IS NULL", in_merge="ended_on IS NULL", keeps_one=True),
)
says(
    WorkforceAvailability.worker_reference,
    moves(
        "time they are free",
        "ends_at > CURRENT_TIMESTAMP",
        in_merge="ends_at > CURRENT_TIMESTAMP",
        keeps_one=True,
    ),
)

# who these name when two are put together or one is retired (party_held)
says(WorkforceTeam.lead_reference, holds("team they lead", "active"))


says(
    SkillOffer.worker_reference,
    moves(
        "skill offered to them", "status = 'proposed'", in_merge="status = 'proposed'"
    ),
)

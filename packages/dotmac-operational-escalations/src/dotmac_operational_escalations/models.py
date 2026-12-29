"""Operational escalation persistence contract.

Sub's `operational_escalation_policies` is a MUTABLE row: editing it silently
rewrites the terms every already-open escalation was raised under, and there is
no way to read back what the policy said at the time. Here a policy is a stable
identity plus IMMUTABLE versions, and an instance binds the exact version it was
raised under — so an escalation stays auditable after the policy moves on.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference as unguarded
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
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
    event,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_operational_escalations.contracts import (
    PARTS,
    EscalationStatus,
    PolicyVersionState,
)

SCHEMA = module_schema("escalations")

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")


def _enum(python_type: type[enum.StrEnum], name: str) -> sa.Enum:
    return sa.Enum(
        python_type,
        name=name,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        create_constraint=True,
    )


class EscalationPolicy(Base, TimestampMixin):
    __tablename__ = "escalation_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_escalation_policies_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "code", name="uq_escalation_policies_tenant_code"
        ),
        Index(
            "ix_escalation_policies_tenant_subject_trigger",
            "tenant_id",
            "subject_type",
            "trigger",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    #: Since when it has been on; a case older than that is told in one summary.
    on_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    summary_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    # Empty means any subject.
    subject_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    # Empty means any trigger; the escalation keeps the event's own trigger.
    trigger: Mapped[str | None] = mapped_column(String(120), nullable=True)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=sa.text("1")
    )
    # A switched-off policy raises nothing; its versions and history stay.
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class EscalationPolicyVersion(Base, TimestampMixin):
    __tablename__ = "escalation_policy_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_escalation_policy_versions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "policy_id",
            "version",
            name="uq_escalation_policy_versions_tenant_policy_version",
        ),
        UniqueConstraint(
            "tenant_id",
            "policy_id",
            "id",
            name="uq_escalation_policy_versions_tenant_policy_id",
        ),
        CheckConstraint("version >= 1", name="ck_escalation_policy_versions_version"),
        CheckConstraint(
            "minimum_affected IS NULL OR minimum_affected >= 0",
            name="ck_escalation_policy_versions_affected",
        ),
        CheckConstraint("level >= 1", name="ck_escalation_policy_versions_level"),
        CheckConstraint(
            "cooldown_seconds >= 0", name="ck_escalation_policy_versions_cooldown"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [
                f"{SCHEMA}.escalation_policies.tenant_id",
                f"{SCHEMA}.escalation_policies.id",
            ],
            ondelete="CASCADE",
            name="fk_escalation_policy_versions_tenant_policy",
        ),
        Index(
            "ix_escalation_policy_versions_tenant_policy_state",
            "tenant_id",
            "policy_id",
            "state",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    policy_id: Mapped[UUID] = unguarded(
        "Policy",
        why="guarded by the database key to escalation_policies, which is no record "
        "kind",
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    channels: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    minimum_severity: Mapped[str | None] = mapped_column(String(40), nullable=True)
    unowned_after_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unresolved_after_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    minimum_affected: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flagged_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # [{"channel": ..., "who": [...], "roles": [...]}]: typed by the service.
    channel_rules: Mapped[list[Any]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    state: Mapped[PolicyVersionState] = mapped_column(
        _enum(PolicyVersionState, "escalation_policy_version_state"), nullable=False
    )
    # [{"after_hours": ..., "roles": [...], "people": [...]}]; empty: the start.
    levels: Mapped[list[Any]] = mapped_column(
        _JSON, nullable=False, default=list, server_default=sa.text("'[]'")
    )
    repeat_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, default=24, server_default=sa.text("24")
    )
    after_taken: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    clock: Mapped[str | None] = mapped_column(String(8), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class EscalationInstance(Base, TimestampMixin):
    __tablename__ = "escalation_instances"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_escalation_instances_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "dedup_key", name="uq_escalation_instances_tenant_dedup_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_version_id"],
            [
                f"{SCHEMA}.escalation_policy_versions.tenant_id",
                f"{SCHEMA}.escalation_policy_versions.id",
            ],
            ondelete="RESTRICT",
            name="fk_escalation_instances_tenant_policy_version",
        ),
        Index(
            "ix_escalation_instances_tenant_subject_status",
            "tenant_id",
            "subject_reference",
            "status",
        ),
        # The policy the bound version belongs to, kept consistent with it by
        # this key. It exists so "one live escalation per policy, subject and
        # trigger" can be a database rule; the instance still binds a VERSION.
        ForeignKeyConstraint(
            ["tenant_id", "policy_id", "policy_version_id"],
            [
                f"{SCHEMA}.escalation_policy_versions.tenant_id",
                f"{SCHEMA}.escalation_policy_versions.policy_id",
                f"{SCHEMA}.escalation_policy_versions.id",
            ],
            ondelete="RESTRICT",
            name="fk_escalation_instances_tenant_policy_of_version",
        ),
        Index(
            "uq_escalation_instances_one_live",
            "tenant_id",
            "policy_id",
            "subject_type",
            "subject_reference",
            "trigger",
            unique=True,
            postgresql_where=sa.text("status IN ('OPEN', 'ACKNOWLEDGED')"),
            sqlite_where=sa.text("status IN ('OPEN', 'ACKNOWLEDGED')"),
        ),
        Index(
            "ix_escalation_instances_send_after",
            "tenant_id",
            "send_after",
            postgresql_where=sa.text(
                "send_after IS NOT NULL AND status IN ('OPEN', 'ACKNOWLEDGED')"
            ),
            sqlite_where=sa.text(
                "send_after IS NOT NULL AND status IN ('OPEN', 'ACKNOWLEDGED')"
            ),
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    policy_version_id: Mapped[UUID] = unguarded(
        "Policy version",
        why="guarded by the database key to escalation_policy_versions, which is no "
        "record kind",
    )
    subject_type: Mapped[str] = mapped_column(String(80), nullable=False)
    subject_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    trigger: Mapped[str] = mapped_column(String(120), nullable=False)
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    severity: Mapped[str | None] = mapped_column(String(40), nullable=True)
    dedup_key: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[EscalationStatus] = mapped_column(
        _enum(EscalationStatus, "escalation_status"), nullable=False
    )
    #: How far the telling has come, how often it has told, and whether the
    #: last one found nobody.
    told_level: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=sa.text("0")
    )
    told_round: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=sa.text("0")
    )
    told_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    nobody: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: Why the last run could not tell of it; empty once it could.
    fault: Mapped[str | None] = mapped_column(String(200), nullable=True)
    raised_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    acknowledged_by_reference: Mapped[str | None] = mapped_column(
        String(160), nullable=True
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    settlement_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    policy_id: Mapped[UUID | None] = unguarded(
        "Policy",
        why="guarded by the database key to escalation_policy_versions, which is no "
        "record kind",
    )
    affected: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flagged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # The event time plus the version's `unresolved_after_seconds`.
    send_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Ids and codes only (checked by the service).
    context: Mapped[dict[str, Any]] = mapped_column(
        _JSON, nullable=False, default=dict, server_default=sa.text("'{}'")
    )


class EscalationParticipant(Base, TimestampMixin):
    """Who a subject's escalations are about: its main owner and its watchers.

    A POINTER only: a kind and a reference in the application's own words. The
    module stores no person, address or account, and sends nothing to anyone.
    """

    __tablename__ = "escalation_participants"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_escalation_participants_tenant_id_id"
        ),
        CheckConstraint(
            "part IN (" + ", ".join(f"'{p}'" for p in PARTS) + ")",
            name="ck_escalation_participants_part",
        ),
        CheckConstraint(
            "left_at IS NULL OR left_at >= added_at",
            name="ck_escalation_participants_ordered",
        ),
        CheckConstraint(
            "NOT active OR left_at IS NULL",
            name="ck_escalation_participants_active_left",
        ),
        Index(
            "uq_escalation_participants_one_main_owner",
            "tenant_id",
            "subject_type",
            "subject_reference",
            unique=True,
            postgresql_where=sa.text("part = 'owner' AND role = 'main' AND active"),
            sqlite_where=sa.text("part = 'owner' AND role = 'main' AND active"),
        ),
        Index(
            "uq_escalation_participants_live_watcher",
            "tenant_id",
            "subject_type",
            "subject_reference",
            "target_kind",
            "target_ref",
            unique=True,
            postgresql_where=sa.text("part = 'watcher' AND active"),
            sqlite_where=sa.text("part = 'watcher' AND active"),
        ),
        Index(
            "ix_escalation_participants_subject",
            "tenant_id",
            "subject_type",
            "subject_reference",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_type: Mapped[str] = mapped_column(String(80), nullable=False)
    subject_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    part: Mapped[str] = mapped_column(String(10), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    target_kind: Mapped[str] = mapped_column(String(20), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(180), nullable=False)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    left_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class EscalationRoom(Base, TimestampMixin):
    """A room (a thread, a channel) the application opened for a subject: a
    provider word and a reference. The module never opens, reads or posts to it.
    """

    __tablename__ = "escalation_rooms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_escalation_rooms_tenant_id_id"),
        Index(
            "uq_escalation_rooms_live",
            "tenant_id",
            "subject_type",
            "subject_reference",
            "provider",
            "room_ref",
            unique=True,
            postgresql_where=sa.text("active"),
            sqlite_where=sa.text("active"),
        ),
        Index(
            "ix_escalation_rooms_subject",
            "tenant_id",
            "subject_type",
            "subject_reference",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_type: Mapped[str] = mapped_column(String(80), nullable=False)
    subject_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    room_ref: Mapped[str] = mapped_column(String(180), nullable=False)
    label: Mapped[str | None] = mapped_column(String(160), nullable=True)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class EscalationSeverity(Base, TimestampMixin):
    """The tenant's severity words and ranks (several words may share a rank).
    A policy's minimum severity must be one of these words."""

    __tablename__ = "escalation_severities"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_escalation_severities_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "word", name="uq_escalation_severities_tenant_word"
        ),
        CheckConstraint("rank >= 0", name="ck_escalation_severities_rank"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    word: Mapped[str] = mapped_column(String(40), nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)


class PolicyVersionImmutableError(RuntimeError):
    """Raised when a published escalation policy version's terms are rewritten."""


_MUTABLE_VERSION_FIELDS = frozenset({"state", "activated_at", "retired_at"})


@event.listens_for(EscalationPolicyVersion, "before_update")
def _reject_published_version_rewrite(
    _mapper: object, _connection: object, target: EscalationPolicyVersion
) -> None:
    """Lifecycle may move; terms may not.

    Only `state`/`activated_at`/`retired_at` are writable after the row exists.
    A change to a level, channel set, threshold or cooldown must be a NEW
    version, or every open escalation silently changes meaning.
    """
    state = sa.inspect(target)
    changed = {
        attribute.key
        for attribute in state.attrs
        if attribute.history.has_changes() and attribute.key != "updated_at"
    }
    if changed - _MUTABLE_VERSION_FIELDS:
        raise PolicyVersionImmutableError(
            "escalation policy version terms are immutable; publish a new version "
            f"(attempted to change {sorted(changed - _MUTABLE_VERSION_FIELDS)})"
        )


TENANT_TABLES = (
    "escalation_policies",
    "escalation_policy_versions",
    "escalation_instances",
    "escalation_participants",
    "escalation_rooms",
    "escalation_severities",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        EscalationPolicy,
        EscalationPolicyVersion,
        EscalationInstance,
        EscalationParticipant,
        EscalationRoom,
        EscalationSeverity,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    EscalationPolicyVersion,
    read=("operational_escalations.policies.manage",),
    written_by=(
        "dotmac_operational_escalations.service:draft_policy_version",
        "dotmac_operational_escalations.service:activate_policy_version",
        "dotmac_operational_escalations.service:import_policy",
    ),
    sees=table_words.STAFF,
)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "EscalationInstance",
    "EscalationParticipant",
    "EscalationPolicy",
    "EscalationPolicyVersion",
    "EscalationRoom",
    "EscalationSeverity",
    "PolicyVersionImmutableError",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(EscalationInstance.subject_reference, ignored("another record, not a person"))
says(EscalationParticipant.subject_reference, ignored("another record, not a person"))
says(EscalationRoom.subject_reference, ignored("another record, not a person"))

table_words.say(
    EscalationParticipant,
    written_by=(
        "dotmac_operational_escalations.service:set_owner",
        "dotmac_operational_escalations.service:add_watcher",
        "dotmac_operational_escalations.service:import_participant",
    ),
    shown=False,
    goes=(
        "with the organisation; one who leaves is marked, and the program "
        "may not delete the row"
    ),
)

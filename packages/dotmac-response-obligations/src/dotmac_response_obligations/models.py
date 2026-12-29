"""Response-obligation persistence contract.

Five tables on one tenant-only forced-RLS plane. The source (Sub's
`sla_policies`/`sla_targets`/`sla_clocks`/`sla_breaches`) had no tenant column
at all — it is a single-schema application — so tenancy, composite parent keys
and forced RLS exist here from revision 1 rather than being retrofitted.

Two deliberate departures from the source, both about answering questions the
source cannot:

* **Paused time is itemised, not just totalled.** Sub keeps
  `total_paused_seconds` and nothing else, so "why was this clock stopped for
  fourteen hours" has no answer. `sla_clock_pauses` records each interval with
  its reason.
* **A breach is an observation, not a record with a lifecycle.** Sub's
  `sla_breaches` carries open/acknowledged/resolved — which is the escalation
  decision `dotmac-operational-escalations` owns. Here the observation is
  append-only and has no status.
"""

from __future__ import annotations

from datetime import datetime
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    Boolean,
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
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_response_obligations.contracts import (
    DEFAULT_MATCH_ORDER,
    TARGET_MATCH_KINDS,
    ClockStatus,
    ObligationKind,
    ObservationKind,
)

SCHEMA = module_schema("sla")

_JSON = sa.JSON().with_variant(JSONB(), "postgresql")
_DEFAULT_ORDER_SQL = "'" + str(list(DEFAULT_MATCH_ORDER)).replace("'", '"') + "'"


def _enum(python_type: type, name: str) -> sa.Enum:
    return sa.Enum(
        python_type,
        name=name,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        create_constraint=True,
    )


def _tenant_column() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class ResponsePolicy(Base, TimestampMixin):
    """A named promise set for one open, product-declared subject type."""

    __tablename__ = "sla_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sla_policies_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_sla_policies_tenant_code"),
        Index("ix_sla_policies_tenant_subject_type", "tenant_id", "subject_type"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(60), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    # The steps tried, in order, to choose a target. Data, not code.
    match_order: Mapped[list[str]] = mapped_column(
        _JSON,
        nullable=False,
        default=lambda: list(DEFAULT_MATCH_ORDER),
        server_default=sa.text(_DEFAULT_ORDER_SQL),
    )
    # A warning for a target that has none of its own.
    warning_seconds: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    measure_without_target: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    retarget_on_change: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    first_response_enabled: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    # A typed due time already past still counts when a later round starts
    # (the clock is late at once). Off: only one still ahead counts.
    typed_due_past_counts: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    version: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default=sa.text("1")
    )


class ResponsePolicyStop(Base, TimestampMixin):
    """Whether one stop code (`status` or `status:reason`) stops the clock."""

    __tablename__ = "sla_policy_stops"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sla_policy_stops_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "policy_id",
            "stop_code",
            name="uq_sla_policy_stops_tenant_policy_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [f"{SCHEMA}.sla_policies.tenant_id", f"{SCHEMA}.sla_policies.id"],
            ondelete="CASCADE",
            name="fk_sla_policy_stops_tenant_policy",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    stop_code: Mapped[str] = mapped_column(String(130), nullable=False)
    stops: Mapped[bool] = mapped_column(Boolean(), nullable=False)


class ResponseTarget(Base, TimestampMixin):
    """One promise: this kind of response, at this priority, within this long.

    A target is chosen by `match_kind` (`subcategory`, `category`, `team`,
    `priority`, `default`) with `list_code` and `match_ref` naming the value. A
    plain UNIQUE over nullable columns permits many NULLs in PostgreSQL, so the
    live-row rule is a partial unique index over the values with empty counted
    as equal. A row is never edited in place: setting it again retires it
    (`active` false) and adds a new one.
    """

    __tablename__ = "sla_targets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sla_targets_tenant_id_id"),
        Index(
            "uq_sla_targets_live_match",
            "tenant_id",
            "policy_id",
            "kind",
            "match_kind",
            sa.text("coalesce(list_code, '')"),
            sa.text("coalesce(match_ref, '')"),
            unique=True,
            postgresql_where=sa.text("active"),
            sqlite_where=sa.text("active"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [f"{SCHEMA}.sla_policies.tenant_id", f"{SCHEMA}.sla_policies.id"],
            ondelete="CASCADE",
            name="fk_sla_targets_tenant_policy",
        ),
        sa.CheckConstraint(
            "(no_target AND target_seconds IS NULL) OR "
            "(NOT no_target AND target_seconds IS NOT NULL AND target_seconds > 0)",
            name="ck_sla_targets_target_or_none",
        ),
        sa.CheckConstraint(
            "warning_seconds IS NULL OR "
            "(warning_seconds > 0 AND warning_seconds < target_seconds)",
            name="ck_sla_targets_warning_inside_target",
        ),
        sa.CheckConstraint(
            "match_kind IN (" + ", ".join(f"'{v}'" for v in TARGET_MATCH_KINDS) + ")",
            name="ck_sla_targets_match_kind",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[ObligationKind] = mapped_column(
        _enum(ObligationKind, "sla_obligation_kind"), nullable=False
    )
    # Kept for the `priority` match: it holds the same value as `match_ref`.
    priority: Mapped[str | None] = mapped_column(String(40), nullable=True)
    target_seconds: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    # Measured BACK from due_at, so it keeps meaning when the target changes.
    warning_seconds: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    list_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    match_kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="default", server_default="default"
    )
    match_ref: Mapped[str | None] = mapped_column(String(180), nullable=True)
    no_target: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )


class ResponseClock(Base, TimestampMixin):
    """One running promise against one opaque subject.

    `due_at` is a stored instant, not a computation over `started_at`: pausing
    moves it, and a due time derived at read time would silently disagree with
    the timer the assembly already scheduled against it.
    """

    __tablename__ = "sla_clocks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sla_clocks_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "dedup_key", name="uq_sla_clocks_tenant_dedup_key"
        ),
        UniqueConstraint(
            "tenant_id",
            "subject_type",
            "subject_reference",
            "kind",
            "round",
            name="uq_sla_clocks_subject_round",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            [f"{SCHEMA}.sla_policies.tenant_id", f"{SCHEMA}.sla_policies.id"],
            name="fk_sla_clocks_tenant_policy",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "target_id"],
            [f"{SCHEMA}.sla_targets.tenant_id", f"{SCHEMA}.sla_targets.id"],
            name="fk_sla_clocks_tenant_target",
        ),
        # One live clock per subject (of one type) per kind. A second one would
        # be measured from the wrong instant and breach on its own.
        Index(
            "uq_sla_clocks_live_subject_kind",
            "tenant_id",
            "subject_type",
            "subject_reference",
            "kind",
            unique=True,
            postgresql_where=sa.text("status IN ('RUNNING', 'PAUSED')"),
            sqlite_where=sa.text("status IN ('RUNNING', 'PAUSED')"),
        ),
        # The run reads the front of this, never the table.
        Index(
            "ix_sla_clocks_next_check",
            "tenant_id",
            "next_check_at",
            postgresql_where=sa.text(
                "next_check_at IS NOT NULL AND status IN ('RUNNING', 'PAUSED')"
            ),
            sqlite_where=sa.text(
                "next_check_at IS NOT NULL AND status IN ('RUNNING', 'PAUSED')"
            ),
        ),
        Index("ix_sla_clocks_tenant_status_due", "tenant_id", "status", "due_at"),
        Index(
            "ix_sla_clocks_tenant_subject_started",
            "tenant_id",
            "subject_reference",
            "started_at",
        ),
        sa.CheckConstraint(
            "total_paused_seconds >= 0", name="ck_sla_clocks_paused_not_negative"
        ),
        sa.CheckConstraint(
            "(status = 'PAUSED') = (paused_at IS NOT NULL)",
            name="ck_sla_clocks_paused_coherence",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    policy_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    # Empty for a clock that is only measured (no target applied).
    target_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    subject_type: Mapped[str] = mapped_column(String(60), nullable=False)
    subject_reference: Mapped[str] = mapped_column(String(180), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(180), nullable=False)
    kind: Mapped[ObligationKind] = mapped_column(
        _enum(ObligationKind, "sla_clock_kind"), nullable=False
    )
    priority: Mapped[str | None] = mapped_column(String(40), nullable=True)
    status: Mapped[ClockStatus] = mapped_column(
        _enum(ClockStatus, "sla_clock_status"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    warn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paused_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    total_paused_seconds: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    settlement_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    breached_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    round: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default=sa.text("1")
    )
    # `target`, `typed`, `changed` or `imported`: where the due time came from.
    due_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    #: The team and the deepest category code the subject had (kept at the
    #: end; empty on rows from before it was kept).
    team_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    category_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: When those facts (team, category, priority) were kept. Empty on a row from
    #: before they were kept, so "had no team" and "old row" are told apart.
    facts_kept_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # What the clock was promised, copied when it started: a later change to a
    # target row cannot move a clock that already runs.
    target_seconds: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    warning_seconds: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    due_revision: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default=sa.text("0")
    )
    # When the module next needs to look at this clock; empty once nothing is
    # left to tell (paused, late already told, finished).
    next_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    due_set_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    wait_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paused_carry_us: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default=sa.text("0")
    )


class ResponseClockPause(Base, TimestampMixin):
    """One interval a clock did not count, and why.

    Append-only except for `resumed_at`, which is written exactly once when the
    interval closes. A pause with no recorded reason cannot answer the first
    question asked about any disputed breach.
    """

    __tablename__ = "sla_clock_pauses"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sla_clock_pauses_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "clock_id"],
            [f"{SCHEMA}.sla_clocks.tenant_id", f"{SCHEMA}.sla_clocks.id"],
            ondelete="CASCADE",
            name="fk_sla_clock_pauses_tenant_clock",
        ),
        Index(
            "uq_sla_clock_pauses_open_clock",
            "tenant_id",
            "clock_id",
            unique=True,
            postgresql_where=sa.text("resumed_at IS NULL"),
            sqlite_where=sa.text("resumed_at IS NULL"),
        ),
        sa.CheckConstraint(
            "resumed_at IS NULL OR resumed_at >= paused_at",
            name="ck_sla_clock_pauses_ordered",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    clock_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    # A free code (`status` or `status:reason`, or one of `PauseReason`).
    reason: Mapped[str] = mapped_column(String(130), nullable=False)
    paused_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    actor_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resumed_by_settlement: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )


class ResponseObservation(Base, TimestampMixin):
    """A threshold the clock crossed — a fact, with no lifecycle.

    The source gave breaches open/acknowledged/resolved, which is the
    escalation decision `dotmac-operational-escalations` owns for every
    subject. There is no status column here, and nothing to settle: whether
    this deserves an escalation, at what level, and who answered it is that
    module's answer, reached through the request this module returns.
    """

    __tablename__ = "sla_observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sla_observations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "dedup_key", name="uq_sla_observations_tenant_dedup_key"
        ),
        UniqueConstraint(
            "tenant_id",
            "clock_id",
            "kind",
            "due_revision",
            name="uq_sla_observations_clock_kind_revision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "clock_id"],
            [f"{SCHEMA}.sla_clocks.tenant_id", f"{SCHEMA}.sla_clocks.id"],
            ondelete="CASCADE",
            name="fk_sla_observations_tenant_clock",
        ),
        Index(
            "ix_sla_observations_tenant_clock_time",
            "tenant_id",
            "clock_id",
            "observed_at",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    clock_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[ObservationKind] = mapped_column(
        _enum(ObservationKind, "sla_observation_kind"), nullable=False
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    due_revision: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default=sa.text("0")
    )


TENANT_TABLES = (
    "sla_policies",
    "sla_policy_stops",
    "sla_targets",
    "sla_clocks",
    "sla_clock_pauses",
    "sla_observations",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        ResponsePolicy,
        ResponsePolicyStop,
        ResponseTarget,
        ResponseClock,
        ResponseClockPause,
        ResponseObservation,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "ResponseClock",
    "ResponseClockPause",
    "ResponseObservation",
    "ResponsePolicy",
    "ResponsePolicyStop",
    "ResponseTarget",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(ResponseClock.subject_reference, ignored("another record, not a person"))

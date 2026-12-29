"""Append-only timer generations and trigger-acceptance evidence.

The two planes share a lifecycle but never a row. Tenant tables carry a
non-null tenant id and composite keys; platform tables carry no tenant column.
Status remains a string so the module can extend its own vocabulary without a
database enum migration.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel import file_origin, table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference as unguarded
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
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
    UniqueConstraint,
    Uuid,
    false,
    literal,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, column_property, declared_attr, mapped_column

SCHEMA = module_schema("timers")
_JSON = JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")

TENANT_TABLES: tuple[str, ...] = (
    "timers",
    "timer_acceptances",
    "timer_rejections",
    "job_states",
    "task_runs",
    "task_schedules",
)
PLATFORM_TABLES: tuple[str, ...] = (
    "platform_timers",
    "platform_timer_acceptances",
    "platform_timer_rejections",
    "platform_job_states",
    "platform_task_runs",
)

#: Stands where an organisation's id would, for the deployment's own work.
PLATFORM: Final = UUID(int=0)


class _TimerColumns:
    @declared_attr
    def owner(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def entity_kind(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def entity_id(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    @declared_attr
    def purpose(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def generation(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False)

    @declared_attr
    def status(cls) -> Mapped[str]:
        return mapped_column(String(20), nullable=False)

    @declared_attr
    def due_at(cls) -> Mapped[datetime]:
        return mapped_column(DateTime(timezone=True), nullable=False)

    @declared_attr
    def output_event_type(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def expected_source_version(cls) -> Mapped[int | None]:
        return mapped_column(Integer)

    @declared_attr
    def outbox_event_id(cls) -> Mapped[UUID]:
        return unguarded("Outbox event", why="an event of the outbox")

    @declared_attr
    def recorded_at(cls) -> Mapped[datetime]:
        return mapped_column(DateTime(timezone=True), nullable=False)

    @declared_attr
    def superseded_at(cls) -> Mapped[datetime | None]:
        return mapped_column(DateTime(timezone=True))

    @declared_attr
    def canceled_at(cls) -> Mapped[datetime | None]:
        return mapped_column(DateTime(timezone=True))

    @declared_attr
    def fired_at(cls) -> Mapped[datetime | None]:
        return mapped_column(DateTime(timezone=True))

    @declared_attr
    def expires_at(cls) -> Mapped[datetime | None]:
        return mapped_column(DateTime(timezone=True))


class _AcceptanceColumns:
    @declared_attr
    def timer_id(cls) -> Mapped[UUID]:
        return unguarded(
            "Timer",
            why="guarded by the database key to timers, which is no record kind",
        )

    @declared_attr
    def accepted_at(cls) -> Mapped[datetime]:
        return mapped_column(DateTime(timezone=True), nullable=False)


class _RejectionColumns:
    @declared_attr
    def timer_id(cls) -> Mapped[UUID]:
        return unguarded("Timer", why="kept as history; names no one record kind")

    @declared_attr
    def owner(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def entity_kind(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def entity_id(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    @declared_attr
    def purpose(cls) -> Mapped[str]:
        return mapped_column(String(120), nullable=False)

    @declared_attr
    def observed_generation(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False)

    @declared_attr
    def current_generation(cls) -> Mapped[int | None]:
        return mapped_column(Integer)

    @declared_attr
    def expected_source_version(cls) -> Mapped[int | None]:
        return mapped_column(Integer)

    @declared_attr
    def rejected_at(cls) -> Mapped[datetime]:
        return mapped_column(DateTime(timezone=True), nullable=False)


class Timer(Base, _TimerColumns):
    """One tenant timer generation."""

    __tablename__ = "timers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_timers_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "entity_kind",
            "entity_id",
            "purpose",
            "generation",
            name="uq_timers_identity_generation",
        ),
        Index(
            "uq_timers_current_identity",
            "tenant_id",
            "owner",
            "entity_kind",
            "entity_id",
            "purpose",
            unique=True,
            postgresql_where=text("status = 'scheduled'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class TimerAcceptance(Base, _AcceptanceColumns):
    """Append-only evidence that a tenant timer generation was accepted."""

    __tablename__ = "timer_acceptances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "timer_id"],
            [f"{SCHEMA}.timers.tenant_id", f"{SCHEMA}.timers.id"],
            ondelete="CASCADE",
            name="fk_timer_acceptances_timer",
        ),
        UniqueConstraint(
            "tenant_id", "timer_id", name="uq_timer_acceptances_tenant_timer"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class TimerRejection(Base, _RejectionColumns):
    """Append-only evidence that a tenant trigger was stale when observed."""

    __tablename__ = "timer_rejections"
    __table_args__ = (
        Index(
            "uq_timer_rejections_observed_current",
            "tenant_id",
            "timer_id",
            text("COALESCE(current_generation, 0)"),
            unique=True,
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class PlatformTimer(Base, _TimerColumns):
    """One platform timer generation."""

    __tablename__ = "platform_timers"
    __table_args__ = (
        UniqueConstraint(
            "owner",
            "entity_kind",
            "entity_id",
            "purpose",
            "generation",
            name="uq_platform_timers_identity_generation",
        ),
        Index(
            "uq_platform_timers_current_identity",
            "owner",
            "entity_kind",
            "entity_id",
            "purpose",
            unique=True,
            postgresql_where=text("status = 'scheduled'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformTimerAcceptance(Base, _AcceptanceColumns):
    """Append-only evidence that a platform timer generation was accepted."""

    __tablename__ = "platform_timer_acceptances"
    __table_args__ = (
        ForeignKeyConstraint(
            ["timer_id"],
            [f"{SCHEMA}.platform_timers.id"],
            ondelete="CASCADE",
            name="fk_platform_timer_acceptances_timer",
        ),
        UniqueConstraint("timer_id", name="uq_platform_timer_acceptances_timer"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformTimerRejection(Base, _RejectionColumns):
    """Append-only evidence that a platform trigger was stale when observed."""

    __tablename__ = "platform_timer_rejections"
    __table_args__ = (
        Index(
            "uq_platform_timer_rejections_observed_current",
            "timer_id",
            text("COALESCE(current_generation, 0)"),
            unique=True,
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class _JobStateColumns:
    id: Mapped[UUID] = uuid_pk()
    module_code: Mapped[str] = mapped_column(String(120), nullable=False)
    job_code: Mapped[str] = mapped_column(String(120), nullable=False)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_by: Mapped[str | None] = mapped_column(String(255))
    #: An administrator's schedule in place of the declared one; none is set
    #: while both are null.
    override_interval_seconds: Mapped[int | None] = mapped_column(Integer)
    override_cron: Mapped[str | None] = mapped_column(String(120))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_generation: Mapped[int | None] = mapped_column(Integer)
    last_outcome: Mapped[str | None] = mapped_column(String(20))
    last_detail: Mapped[str | None] = mapped_column(String(500))
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    #: The event whose final attempt failed (committed with the failure record,
    #: before the dead-letter hook runs): a re-delivery never runs the handler.
    exhausted_event_id: Mapped[UUID | None] = unguarded(
        "Exhausted event", why="an event of the outbox"
    )
    dead_letter_event_id: Mapped[UUID | None] = unguarded(
        "Dead letter event", why="an event of the outbox"
    )
    dead_letter_generation: Mapped[int | None] = mapped_column(Integer)
    dead_lettered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class JobState(Base, _JobStateColumns):
    """Operator and outcome state of one declared job in one tenant.

    The timer rows own the SCHEDULE (generation, due instant). This row owns
    what a timer cannot: whether staff paused the job, and the outcome of its
    last run, so the staff surface never has to infer either from outbox rows
    (the dispatcher credential cannot read them and staff should not need to).
    It is state, not identity: a deleted row means "never run, not paused".
    """

    __tablename__ = "job_states"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "module_code", "job_code", name="uq_job_states_tenant_job"
        ),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class PlatformJobState(Base, _JobStateColumns):
    """``JobState`` of one platform job."""

    __tablename__ = "platform_job_states"
    __table_args__ = (
        UniqueConstraint("module_code", "job_code", name="uq_platform_job_states_job"),
        schema_table_args(SCHEMA),
    )


PlatformJobState.tenant_id = column_property(literal(PLATFORM, Uuid()))


class _RunColumns:
    id: Mapped[UUID] = uuid_pk()
    #: ``task`` (queued on demand) or ``job`` (queued by its cadence).
    kind: Mapped[str] = mapped_column(String(10), nullable=False, default="task")
    module_code: Mapped[str] = mapped_column(String(120), nullable=False)
    task_code: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Which runner holds or last held the run; for operators only.
    runner: Mapped[str | None] = mapped_column(String(200))
    lane: Mapped[str] = mapped_column(String(40), nullable=False)
    args: Mapped[dict[str, object]] = mapped_column(_JSON, nullable=False)
    requested_by: Mapped[str | None] = mapped_column(String(255))
    correlation_id: Mapped[str | None] = mapped_column(String(255))
    schedule_id: Mapped[UUID | None] = unguarded(
        "Schedule", why="kept as history; names no one record kind"
    )
    parent_run_id: Mapped[UUID | None] = unguarded(
        "Parent run", why="kept as history; names no one record kind"
    )
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    concurrency_key: Mapped[str | None] = mapped_column(String(200))
    #: Its key keeps queue order (``TaskSpec.strict_key_order``). Kept on the
    #: run, for a runner that does not know the task.
    holds_key: Mapped[bool] = mapped_column(
        default=False, server_default=false(), nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    crash_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    step_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    postponed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cursor: Mapped[object | None] = mapped_column(_JSON)
    progress_done: Mapped[int | None] = mapped_column(Integer)
    progress_total: Mapped[int | None] = mapped_column(Integer)
    #: The task's ``on_failed`` and its lane as declared when the run was queued:
    #: what is owed does not depend on who ends the run.
    on_failed: Mapped[str | None] = mapped_column(String(80))
    on_failed_lane: Mapped[str | None] = mapped_column(String(40))
    run_token: Mapped[UUID | None] = unguarded(
        "Run token", why="tells one run's claim from another's; no record"
    )
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    wake_event_id: Mapped[UUID | None] = unguarded(
        "Wake event", why="an event of the outbox"
    )
    result: Mapped[object | None] = mapped_column(_JSON)
    #: The error's class only: its message can carry customer data.
    last_error_type: Mapped[str | None] = mapped_column(String(120))
    cancel_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    refused_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Failed work that may not be repeated: its effect may have happened.
    effect_unknown: Mapped[bool] = mapped_column(
        default=False, server_default=false(), nullable=False
    )
    # A person has looked at the unknown outcome; until then it is not purged.
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_by: Mapped[str | None] = mapped_column(String(255))
    # A failed job run whose job state and audit row are still to be written.
    settling: Mapped[bool] = mapped_column(
        default=False, server_default=false(), nullable=False
    )


def _run_table(table: str, *scope: str) -> tuple[object, ...]:
    """The keys of one plane's run table; ``scope`` leads each of them."""
    prefix = f"{table}"
    lead = list(scope)
    return (
        # One run per key that has not started. A started run that waits
        # (retry, step, handed back) is `waiting`, never `queued`.
        Index(
            f"uq_{prefix}_queued_dedupe",
            *lead,
            "module_code",
            "task_code",
            "dedupe_key",
            unique=True,
            postgresql_where=text("dedupe_key IS NOT NULL AND status = 'queued'"),
        ),
        Index(
            f"uq_{prefix}_running_concurrency",
            *lead,
            "concurrency_key",
            unique=True,
            postgresql_where=text("concurrency_key IS NOT NULL AND status = 'running'"),
        ),
        Index(
            f"ix_{prefix}_tenant_queued" if lead else f"ix_{prefix}_queued",
            *lead,
            "queued_at",
        ),
        Index(
            f"ix_{prefix}_leased",
            *lead,
            "lease_until",
            postgresql_where=text("status = 'running'"),
        ),
        Index(
            f"ix_{prefix}_lane_due",
            *lead,
            "lane",
            "due_at",
            postgresql_where=text("status IN ('queued', 'waiting')"),
        ),
        Index(
            f"ix_{prefix}_key_waiting",
            *lead,
            "concurrency_key",
            "due_at",
            postgresql_where=text(
                "concurrency_key IS NOT NULL AND status IN ('queued', 'waiting')"
            ),
        ),
        Index(
            f"ix_{prefix}_finished",
            *lead,
            "finished_at",
            postgresql_where=text("finished_at IS NOT NULL"),
        ),
        Index(
            f"ix_{prefix}_settling",
            *(lead or ["id"]),
            postgresql_where=text("settling"),
        ),
        CheckConstraint(
            "(checked_at IS NULL) = (checked_by IS NULL)",
            name=f"ck_{prefix}_checked",
        ),
        schema_table_args(SCHEMA),
    )


@audited(record=False, private=("run_token",))
class TaskRun(Base, _RunColumns):
    """One run of a declared task. This row decides what happens; the outbox
    event it names only wakes a runner."""

    __tablename__ = "task_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_task_runs_tenant_id_id"),
        *_run_table("task_runs", "tenant_id"),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: As whom ``requested_by`` asked; only the organisations' runs have one.
    requested_audience: Mapped[str | None] = mapped_column(String(40))
    #: Queued by a load from a file: what it does starts no automation either.
    from_a_file: Mapped[bool] = mapped_column(
        default=file_origin.from_a_file, server_default=false()
    )


@audited(record=False, private=("run_token",))
class PlatformTaskRun(Base, _RunColumns):
    """``TaskRun`` of platform work."""

    __tablename__ = "platform_task_runs"
    __table_args__ = _run_table("platform_task_runs")


PlatformTaskRun.tenant_id = column_property(literal(PLATFORM, Uuid()))


class TaskSchedule(Base):
    """An administrator's schedule of a declared task."""

    __tablename__ = "task_schedules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_task_schedules_tenant_name"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    module_code: Mapped[str] = mapped_column(String(120), nullable=False)
    task_code: Mapped[str] = mapped_column(String(80), nullable=False)
    args: Mapped[dict[str, object]] = mapped_column(_JSON, nullable=False)
    interval_seconds: Mapped[int | None] = mapped_column(Integer)
    cron: Mapped[str | None] = mapped_column(String(120))
    timezone: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    overrides: Mapped[dict[str, object]] = mapped_column(
        _JSON, nullable=False, default=dict
    )
    last_run_id: Mapped[UUID | None] = unguarded(
        "Last run", why="kept as history; names no one record kind"
    )
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


ALL_MODELS = (
    TaskRun,
    PlatformTaskRun,
    PlatformJobState,
    TaskSchedule,
    Timer,
    TimerAcceptance,
    TimerRejection,
    JobState,
    PlatformTimer,
    PlatformTimerAcceptance,
    PlatformTimerRejection,
)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    TimerAcceptance,
    written_by=("dotmac_durable_timers.service:accept_trigger",),
    shown=False,
)

__all__ = [
    "ALL_MODELS",
    "PLATFORM",
    "PlatformJobState",
    "PlatformTaskRun",
    "PLATFORM_TABLES",
    "SCHEMA",
    "TENANT_TABLES",
    "JobState",
    "PlatformTimer",
    "PlatformTimerAcceptance",
    "PlatformTimerRejection",
    "TaskRun",
    "TaskSchedule",
    "Timer",
    "TimerAcceptance",
    "TimerRejection",
]

table_words.say(
    TaskSchedule,
    written_by=(table_words.NOTHING,),
    shown=False,
    goes=("with the organisation; nothing writes or removes a schedule any " "more"),
)

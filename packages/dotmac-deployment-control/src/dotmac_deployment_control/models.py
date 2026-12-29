"""Deployment Control's mapped tables.

`deployment_targets` is the ENVIRONMENT record and keeps its name and ids:
licence delivery reads it. `servers`, `deployments` and `deployment_steps`
arrive in `dc_0017`.

The other tables `dc_0001` to `dc_0016` created are deliberately unmapped: no
code writes them any more, and `dc_0018` drops them once their rows are
exported. `RETIRED_PLATFORM_TABLES` names them so the manifest still declares
every table this lineage owns.

No `CHECK` on `status` or `operation` vocabularies (ADR-0008). The constraints
here are structural.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.models import Base, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

#: JSONB in production, portable `JSON` on the SQLite unit lane. The migration
#: names `JSONB` unconditionally.
_JSON_DOC = JSON().with_variant(JSONB(), "postgresql")

#: Derived from the allocated short code — never a literal here.
SCHEMA: str = module_schema("deploy")

RETIRED_PLATFORM_TABLES: Final[tuple[str, ...]] = (
    "target_credentials",
    "deployment_plans",
    "rollouts",
    "rollout_attempts",
    "rollout_attempt_settlements",
    "observation_receipts",
    "observation_attempts",
    "recovery_grants",
    "rehearsal_grants",
    "rehearsal_issuer_authorizations",
    "attestation_enrolments",
    "attestation_fingerprint_closures",
    "attestation_current_roots",
    "attestation_subject_locks",
    "attestation_root_descriptors",
    "target_host_associations",
    "target_host_association_closures",
    "target_current_hosts",
    "target_admission_policies",
    "target_admission_policy_closures",
    "target_current_admission_policies",
)


class TargetStatus(StrEnum):
    """An environment's standing. Deliberately not a health status."""

    REGISTERED = "registered"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DECOMMISSIONED = "decommissioned"


class ServerStatus(StrEnum):
    """`PENDING` has no confirmed key yet; only `ACTIVE` receives orders."""

    PENDING = "pending"
    ACTIVE = "active"
    REMOVED = "removed"


class Operation(StrEnum):
    REPORT = "report"
    PREPARE = "prepare"
    DEPLOY = "deploy"
    TRY_AGAIN = "try_again"
    GO_BACK = "go_back"
    RESTORE = "restore"
    BACK_UP = "back_up"
    REHEARSE_BACKUP = "rehearse_backup"
    CONFIRM = "confirm"
    #: Of a server, not of an environment: no target.
    UPDATE_AGENT = "update_agent"


class DeploymentStatus(StrEnum):
    """`ORDERED` and `RUNNING` are the active states; one per environment."""

    PROPOSED = "proposed"
    ORDERED = "ordered"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED_UNCHANGED = "failed_unchanged"
    WENT_BACK = "went_back"
    NEEDS_CHOICE = "needs_choice"
    REFUSED = "refused"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    ABANDONED = "abandoned"


ACTIVE_DEPLOYMENT_STATUSES: Final[tuple[str, ...]] = (
    DeploymentStatus.ORDERED.value,
    DeploymentStatus.RUNNING.value,
)
_ACTIVE_SQL = "status IN ('ordered', 'running')"
_ACTIVE_PREDICATE = text(_ACTIVE_SQL)


class StepState(StrEnum):
    STARTED = "started"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class Server(Base, TimestampMixin):
    """A machine running the deploy agent. Never deleted, only removed."""

    __tablename__ = "servers"
    __table_args__ = (
        UniqueConstraint("key_fingerprint", name="uq_servers_key_fingerprint"),
        CheckConstraint("last_order_number >= 0", name="ck_servers_order_number"),
        CheckConstraint("record_version >= 1", name="ck_servers_record_version"),
        CheckConstraint(
            "status <> 'active' OR public_key IS NOT NULL",
            name="ck_servers_active_needs_key",
        ),
        Index(
            "uq_servers_live_name",
            "name",
            unique=True,
            postgresql_where=text("status <> 'removed'"),
            sqlite_where=text("status <> 'removed'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    #: The agent's PUBLIC key. Its private half never leaves the server.
    public_key: Mapped[str | None] = mapped_column(String(512))
    key_fingerprint: Mapped[str | None] = mapped_column(String(80))
    #: The highest order number this server has been given. It only rises.
    last_order_number: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    #: What the agent last said about itself. Shown to people; nothing decides
    #: on it (ruling A4 keeps health elsewhere).
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    agent_version: Mapped[str | None] = mapped_column(String(60))
    free_disk_bytes: Mapped[int | None] = mapped_column(BigInteger)
    free_memory_bytes: Mapped[int | None] = mapped_column(BigInteger)
    running_images: Mapped[dict[str, str] | None] = mapped_column(_JSON_DOC)
    #: Environment name to what the server's backup check last found.
    backup_state: Mapped[dict[str, Any] | None] = mapped_column(_JSON_DOC)
    backup_reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    record_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class ServerEnrolment(Base):
    """A server that is being added: its one-time code, then the key it showed."""

    __tablename__ = "server_enrolments"
    __table_args__ = (
        UniqueConstraint("code_hash", name="uq_server_enrolments_code"),
        schema_table_args(SCHEMA),
    )

    server_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.servers.id", ondelete="RESTRICT"),
        primary_key=True,
    )
    #: SHA-256 of the code; emptied when it is used.
    code_hash: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    #: What the server presented. A person's compare moves it to the server.
    public_key: Mapped[str | None] = mapped_column(String(512))


class DeploymentTarget(Base, TimestampMixin):
    """One environment: an app, somewhere, and what it should be running."""

    __tablename__ = "deployment_targets"
    __table_args__ = (
        UniqueConstraint("target_ref", name="uq_deployment_targets_ref"),
        CheckConstraint("desired_revision >= 0", name="ck_targets_desired_revision"),
        CheckConstraint("record_version >= 1", name="ck_targets_record_version"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    #: The stable identity an operator quotes, and the name the server's own
    #: allow list carries.
    target_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    #: Opaque. The counterparty as the assembly identifies it (ADR-0019 § 1).
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    product_code: Mapped[str] = mapped_column(String(120), nullable=False)
    #: An open registered string, not an enum (ADR-0008).
    environment: Mapped[str] = mapped_column(String(60), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default=TargetStatus.REGISTERED.value, index=True
    )
    server_id: Mapped[UUID | None] = mapped_column(
        Uuid(), ForeignKey(f"{SCHEMA}.servers.id", ondelete="RESTRICT")
    )

    # Opaque references; no foreign key leaves this schema.
    desired_release_ref: Mapped[str | None] = mapped_column(String(200))
    desired_spec: Mapped[dict[str, Any] | None] = mapped_column(_JSON_DOC)
    licence_ref: Mapped[str | None] = mapped_column(String(200))
    brand_profile_ref: Mapped[str | None] = mapped_column(String(200))
    #: NULL means no image set was declared; `[]` means it authorizes none.
    desired_images: Mapped[list[dict[str, Any]] | None] = mapped_column(_JSON_DOC)
    desired_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Whoever asks for a change may not also give the go. Off unless chosen.
    second_person: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Minutes a person has to say a deploy works; 0: nobody has to.
    confirm_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    record_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class Deployment(Base, TimestampMixin):
    """One order to one server for one environment, and how it ended.

    Everything the order says is fixed when the row is written: the order is the
    plan. Only its progress changes.
    """

    __tablename__ = "deployments"
    __table_args__ = (
        UniqueConstraint(
            "server_id", "order_number", name="uq_deployments_server_order"
        ),
        CheckConstraint(
            "(target_id IS NULL) = (operation = 'update_agent')",
            name="ck_deployments_target_or_agent",
        ),
        Index(
            "uq_deployments_active_agent",
            "server_id",
            unique=True,
            postgresql_where=text("target_id IS NULL AND " + _ACTIVE_SQL),
            sqlite_where=text("target_id IS NULL AND " + _ACTIVE_SQL),
        ),
        CheckConstraint(
            "order_number IS NULL OR order_number >= 1",
            name="ck_deployments_order_number",
        ),
        CheckConstraint(
            "status NOT IN ('ordered', 'running') OR order_number IS NOT NULL",
            name="ck_deployments_active_is_numbered",
        ),
        CheckConstraint("record_version >= 1", name="ck_deployments_record_version"),
        Index(
            "uq_deployments_active_target",
            "target_id",
            unique=True,
            postgresql_where=_ACTIVE_PREDICATE,
            sqlite_where=_ACTIVE_PREDICATE,
        ),
        Index("ix_deployments_target_created", "target_id", "created_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    target_id: Mapped[UUID | None] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.deployment_targets.id", ondelete="RESTRICT"),
        nullable=True,
    )
    server_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.servers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    operation: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    order_number: Mapped[int | None] = mapped_column(BigInteger)
    image: Mapped[str | None] = mapped_column(String(500))
    expected_running_image: Mapped[str | None] = mapped_column(String(500))
    desired_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    desired_spec: Mapped[dict[str, Any]] = mapped_column(_JSON_DOC, nullable=False)
    #: The deployment a go-back or restore undoes.
    source_deployment_id: Mapped[UUID | None] = mapped_column(
        Uuid(), ForeignKey(f"{SCHEMA}.deployments.id", ondelete="RESTRICT")
    )
    #: Measured by `prepare`: `None` is unknown and is never read as "open".
    closes_app: Mapped[bool | None] = mapped_column(Boolean)
    #: The commit the control plane expects the image to be built from.
    source_commit: Mapped[str | None] = mapped_column(String(40))
    #: The prepare whose summary the person saw, as the server named it.
    prepare_id: Mapped[str | None] = mapped_column(String(64))
    backup_ref: Mapped[str | None] = mapped_column(String(200))
    running_image: Mapped[str | None] = mapped_column(String(500))
    result_code: Mapped[str | None] = mapped_column(String(60))
    database_changed: Mapped[bool | None] = mapped_column(Boolean)
    backup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Seconds per part, measured by `prepare`.
    measured: Mapped[dict[str, float] | None] = mapped_column(_JSON_DOC)
    free_bytes: Mapped[int | None] = mapped_column(BigInteger)
    requested_by: Mapped[str | None] = mapped_column(String(200))
    ordered_by: Mapped[str | None] = mapped_column(String(200))
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    not_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When the server was first handed the order. Until then it can be withdrawn.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: `unchanged`, `changed` or `cannot_tell`, as the server said it.
    database_state: Mapped[str | None] = mapped_column(String(20))
    restore_loses_work_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    confirm_seconds: Mapped[int | None] = mapped_column(Integer)
    #: The server goes back by itself unless confirmed before this.
    confirm_by: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: What the signer signed, and its signature; written once.
    signed_payload: Mapped[str | None] = mapped_column(Text)
    signature: Mapped[str | None] = mapped_column(String(120))
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    record_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class DeploymentStep(Base, TimestampMixin):
    """One step a server reported. Append-only."""

    __tablename__ = "deployment_steps"
    __table_args__ = (
        UniqueConstraint(
            "deployment_id", "name", "state", name="uq_deployment_steps_report"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    deployment_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.deployments.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


__all__ = [
    "ACTIVE_DEPLOYMENT_STATUSES",
    "RETIRED_PLATFORM_TABLES",
    "SCHEMA",
    "Deployment",
    "DeploymentStatus",
    "DeploymentStep",
    "DeploymentTarget",
    "Operation",
    "Server",
    "ServerEnrolment",
    "ServerStatus",
    "StepState",
    "TargetStatus",
]

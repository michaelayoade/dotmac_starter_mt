"""Tenant-only request, grant and execution-observation evidence."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, says
from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("remoteaccess")


def tenant_id_column() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class GrantState(StrEnum):
    """What the device is known to be, not what was asked for: access counts as
    open or closed only once the device said so."""

    OPENING = "opening"
    OPEN = "open"
    #: Ended or run out, and the device hasn't confirmed it is shut.
    NOT_CONFIRMED_CLOSED = "not_confirmed_closed"
    CLOSED = "closed"
    #: A person gave up waiting for a device that can't be reached. It was
    #: never confirmed shut, and stays shown so.
    ENDED_BY_HAND = "ended_by_hand"


#: A grant somebody was given and that has not been ended.
GIVEN: tuple[GrantState, ...] = (GrantState.OPENING, GrantState.OPEN)


class RemoteAccessRequest(Base, TimestampMixin):
    __tablename__ = "remote_access_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_remote_requests_tenant_id_id"),
        UniqueConstraint("tenant_id", "request_key", name="uq_remote_requests_key"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    request_key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    purpose: Mapped[str] = mapped_column(String(2000), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    requester_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    approval_evidence_ref: Mapped[str | None] = mapped_column(String(200))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RemoteAccessGrant(Base, TimestampMixin):
    __tablename__ = "remote_access_grants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_remote_grants_tenant_id_id"),
        UniqueConstraint("tenant_id", "request_id", name="uq_remote_grants_request"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            [
                f"{SCHEMA}.remote_access_requests.tenant_id",
                f"{SCHEMA}.remote_access_requests.id",
            ],
            name="fk_remote_grants_request",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    request_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    target_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    status: Mapped[GrantState] = mapped_column(
        Enum(
            GrantState,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=24,
        ),
        nullable=False,
        default=GrantState.OPENING,
    )
    admitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revocation_reason: Mapped[str | None] = mapped_column(String(2000))
    #: When the device confirmed it was open, and confirmed it was shut.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When a person was told that shutting it is not confirmed.
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Why nothing can be sent to shut it, while that is so.
    closing_blocked: Mapped[str | None] = mapped_column(String(200))


class RemoteAccessObservation(Base):
    __tablename__ = "remote_access_observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_remote_observations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "observation_key", name="uq_remote_observations_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "grant_id"],
            [
                f"{SCHEMA}.remote_access_grants.tenant_id",
                f"{SCHEMA}.remote_access_grants.id",
            ],
            name="fk_remote_observations_grant",
            ondelete="RESTRICT",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    grant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    observation_key: Mapped[str] = mapped_column(String(200), nullable=False)
    observation_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    outcome: Mapped[str] = mapped_column(String(40), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)


TENANT_MODELS = (RemoteAccessRequest, RemoteAccessGrant, RemoteAccessObservation)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    RemoteAccessObservation,
    written_by=("dotmac_remote_access.service:record_observation",),
    shown=False,
)

__all__ = [
    "GIVEN",
    "GrantState",
    "RemoteAccessGrant",
    "RemoteAccessObservation",
    "RemoteAccessRequest",
    "SCHEMA",
    "TENANT_MODELS",
    "TENANT_TABLES",
]

# who these name when two are put together or one is retired (party_held)
says(
    RemoteAccessRequest.requester_ref,
    holds("remote access request waiting", "status = 'pending'"),
)

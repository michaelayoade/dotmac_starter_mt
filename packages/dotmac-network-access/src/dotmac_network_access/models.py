"""Provider-neutral access projection and session persistence in ``mod_netaccess``."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import sqlalchemy as sa
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.record_secrets import Secret
from sqlalchemy import (
    JSON,
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_network_access.contracts import LoginKind, LoginState

SCHEMA = module_schema("netaccess")


class NasAttachment(Base):
    __tablename__ = "nas_attachments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_nas_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "nas_ref",
            "access_server_ref",
            name="uq_netaccess_nas_attachment",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    nas_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    access_server_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    capability_code: Mapped[str] = mapped_column(String(160), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    retired_on: Mapped[date | None] = mapped_column(Date)


class AccessProjectionRow(Base):
    __tablename__ = "access_projections"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_netaccess_projections_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "subject_ref", name="uq_netaccess_projection_subject"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    desired_state: Mapped[str] = mapped_column(String(24), nullable=False)
    policy_code: Mapped[str] = mapped_column(String(120), nullable=False)
    policy_version: Mapped[str] = mapped_column(String(80), nullable=False)
    attributes: Mapped[list[list[str]]] = mapped_column(JSON, nullable=False)
    decision_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    desired_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    observed_fingerprint: Mapped[str | None] = mapped_column(String(128))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    projected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class AuthenticationObservation(Base):
    __tablename__ = "authentication_observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_auth_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "fingerprint",
            name="uq_netaccess_auth_fingerprint",
        ),
        Index("ix_netaccess_auth_subject", "tenant_id", "subject_ref", "observed_at"),
        Index(
            "ix_netaccess_auth_refused",
            "tenant_id",
            "observed_at",
            postgresql_where=sa.text("outcome = 'rejected'"),
            sqlite_where=sa.text("outcome = 'rejected'"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    nas_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    session_ref: Mapped[str | None] = mapped_column(String(200))
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(120))
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)


class AccountingObservation(Base):
    __tablename__ = "accounting_observations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_netaccess_accounting_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_ref",
            "fingerprint",
            name="uq_netaccess_accounting_fingerprint",
        ),
        Index(
            "ix_netaccess_accounting_session", "tenant_id", "session_ref", "observed_at"
        ),
        Index(
            "ix_netaccess_accounting_unmatched",
            "tenant_id",
            "observed_at",
            postgresql_where=sa.text(
                "session_id IS NULL AND connection_ref IS NOT NULL"
            ),
            sqlite_where=sa.text("session_id IS NULL AND connection_ref IS NOT NULL"),
        ),
        Index("ix_netaccess_accounting_of_session", "tenant_id", "session_id"),
        # old rows carry no moment of keeping: they need no place here
        Index(
            "ix_netaccess_accounting_kept",
            "tenant_id",
            "kept_at",
            "id",
            postgresql_where=sa.text("kept_at IS NOT NULL"),
            sqlite_where=sa.text("kept_at IS NOT NULL"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    nas_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    session_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    event_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    input_octets: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_octets: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Which connection to a sign-in server reported it; empty: from before.
    connection_ref: Mapped[str | None] = mapped_column(String(64))
    #: The session the report belongs to; empty: from before, or of none.
    session_id: Mapped[uuid.UUID | None] = mapped_column()
    #: The start the sign-in server's row said then; empty: it said none.
    row_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When it was kept here; empty: from before.
    #: Why usage may not count it: "clock" (left out) or "start" (raises the
    #: highest counter and counts nobody). Empty: counted as usual.
    withheld: Mapped[str | None] = mapped_column(String(16))
    kept_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)


class AccessLogin(Base):
    """The one login of a service. ``password_secret_sealed`` and the older
    imported form are sealed and never listed, exported or searched."""

    __tablename__ = "access_logins"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_logins_tenant_id_id"),
        UniqueConstraint("tenant_id", "service_ref", name="uq_netaccess_login_service"),
        UniqueConstraint("tenant_id", "username", name="uq_netaccess_login_name"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: What the customer reads while a change has not reached the network.
    pending_note: Mapped[str | None] = mapped_column(String(255))
    #: When the login was made: reports kept before it are read again for usage.
    #: Empty: from before.
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    service_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    username: Mapped[str] = mapped_column(String(160), nullable=False)
    password_secret_sealed: Mapped[str | None] = mapped_column(Secret(), nullable=True)
    login_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    old_form_secret_sealed: Mapped[str | None] = mapped_column(Secret(), nullable=True)
    old_form_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    kind: Mapped[LoginKind] = mapped_column(
        sa.Enum(
            LoginKind,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=16,
        ),
        nullable=False,
        default=LoginKind.login,
    )
    hardware_address: Mapped[str | None] = mapped_column(String(64))
    #: While off: ``staff``, or what of the system switched it off. Only the
    #: system's own reason going switches it on again.
    off_cause: Mapped[str | None] = mapped_column(sa.String(20), nullable=True)
    off_why: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    off_by: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid(), nullable=True)
    #: When its service ended: it never signs in again.
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[LoginState] = mapped_column(
        sa.Enum(
            LoginState,
            native_enum=False,
            values_callable=lambda cls: [item.value for item in cls],
            length=8,
        ),
        nullable=False,
        default=LoginState.active,
    )
    #: The last request the connector fetched the password for.
    fetched_ref: Mapped[str | None] = mapped_column(String(240))


class AccessLoginMove(Base):
    """The service a login was before, and until when: what was used then is
    that service's, whenever it is counted. Never changed."""

    __tablename__ = "access_login_moves"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_login_moves_id"),
        Index("ix_netaccess_login_moves_login", "tenant_id", "login_id", "until"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    login_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    former_service_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AccessSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_sessions_tenant_id_id"),
        # one open session for one number of one server; never the start,
        # which is worked out and moves by seconds from report to report
        Index(
            "uq_netaccess_open_session",
            "tenant_id",
            sa.text("coalesce(connection_ref, '')"),
            "nas_ref",
            "session_ref",
            unique=True,
            postgresql_where=sa.text("state = 'active'"),
            sqlite_where=sa.text("state = 'active'"),
        ),
        Index("ix_netaccess_sessions_number", "tenant_id", "nas_ref", "session_ref"),
        Index(
            "ix_netaccess_sessions_subject_state", "tenant_id", "subject_ref", "state"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    nas_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    session_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    #: Which connection to a sign-in server reported it; empty: from before.
    connection_ref: Mapped[str | None] = mapped_column(String(64))
    #: The sign-in server's own id of the session, where it sends one.
    unique_ref: Mapped[str | None] = mapped_column(String(128))
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Silent past the days set while its server said nothing at all: not ended
    #: by itself. A person can.
    silent_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_by: Mapped[str | None] = mapped_column(String(160))
    ended_why: Mapped[str | None] = mapped_column(String(255))
    closed_reason_code: Mapped[str | None] = mapped_column(String(120))
    close_source_ref: Mapped[str | None] = mapped_column(String(240))
    input_octets: Mapped[int] = mapped_column(BigInteger, nullable=False)
    output_octets: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Another worked-out start of the same session, where the clock moved.
    also_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The longest duration reported.
    seconds: Mapped[int | None] = mapped_column(BigInteger)
    #: When a counter last rose.
    rose_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: What may be counted of it (``sessions.PROVEN``, ...); empty: kept from
    #: before this was said, counted as it was.
    use_state: Mapped[str | None] = mapped_column(String(16))


class AccessCounting(Base):
    """Which sign-in connection counts an access server, and from when to when.
    One row is current; a move ends it and adds the next."""

    __tablename__ = "counting_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_counting_tenant_id_id"),
        Index(
            "uq_netaccess_counting_current",
            "tenant_id",
            "nas_ref",
            unique=True,
            postgresql_where=sa.text("until_at IS NULL"),
            sqlite_where=sa.text("until_at IS NULL"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    nas_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    connection_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    from_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: After a move: nothing dated before this is counted; empty: the first.
    counts_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    until_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: ``first report``, or the person who moved it.
    chosen_by: Mapped[str] = mapped_column(String(160), nullable=False)


class AccessReconciliation(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_netaccess_reconciliation_tenant_id_id"
        ),
        Index(
            "ix_netaccess_reconciliation_subject",
            "tenant_id",
            "subject_ref",
            "reconciled_at",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    expected_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    observed_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    drifted: Mapped[bool] = mapped_column(nullable=False)
    reason_code: Mapped[str | None] = mapped_column(String(120))
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reconciled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class AccessEvent(Base):
    __tablename__ = "access_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_netaccess_events_tenant_id_id"),
        Index(
            "ix_netaccess_events_aggregate",
            "tenant_id",
            "aggregate_ref",
            "occurred_at",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    aggregate_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    payload: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


ALL_MODELS = (
    AccessLogin,
    AccessLoginMove,
    NasAttachment,
    AccessProjectionRow,
    AuthenticationObservation,
    AccountingObservation,
    AccessSession,
    AccessCounting,
    AccessReconciliation,
    AccessEvent,
)
TENANT_TABLES = tuple(model.__tablename__ for model in ALL_MODELS)
__all__ = [
    "ALL_MODELS",
    "AccessCounting",
    "AccessEvent",
    "AccessLogin",
    "AccessLoginMove",
    "AccessProjectionRow",
    "AccessReconciliation",
    "AccessSession",
    "AccountingObservation",
    "AuthenticationObservation",
    "NasAttachment",
    "SCHEMA",
    "TENANT_TABLES",
]


# what a merge and a retiring do with each column that may name a person
says(AccessProjectionRow.subject_ref, ignored("a service or a device, not a person"))
says(AccountingObservation.subject_ref, ignored("a service or a device, not a person"))
says(
    AuthenticationObservation.subject_ref,
    ignored("a service or a device, not a person"),
)
says(AccessReconciliation.subject_ref, ignored("a service or a device, not a person"))
says(AccessSession.subject_ref, ignored("a service or a device, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        AccessLoginMove,
        "login_id",
        reference(
            "Login",
            why=(
                "The login that moved: what it used before then is counted to the "
                "service it had then. No database key."
            ),
        ),
    ),
    (
        AccountingObservation,
        "session_id",
        reference(
            "Session",
            why=(
                "The sign-in session the report was counted into, empty where none; no "
                "database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

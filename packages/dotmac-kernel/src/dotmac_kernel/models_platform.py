"""Platform-actor identity models (control-plane security Task 1).

`PlatformAdmin`/`PlatformSession` are the platform control plane's OWN
identity tables — deliberately NOT tenant `Party`/`AuthSession` rows, which
are tenant-bound by design (composite `(tenant_id, ...)` FKs, tenant-claim
JWT). A platform actor exists with no tenant context at all, so reusing the
tenant identity model would either fabricate a fake "platform tenant" row or
punch holes in the tenant-claim checks; see ADR-0004.

These are PLATFORM catalog tables, like `tenants`/`tenant_domains`:
- NO `tenant_id` column and NO RLS (there is no tenant to scope by).
- GRANTed to `platform_api` + `app_admin` ONLY — explicitly REVOKEd from
  `app_user` in the same migration that creates them, so a tenant-scoped
  application session can never even SELECT a platform credential row. The
  RLS catalog test (control-plane security Task 3) encodes this as the
  platform-table allowlist with grant assertions.

They live in `dotmac_kernel/` (not a feature) for the same reason the guard does:
`dotmac_kernel.platform_auth.require_platform_admin` queries them, and the
platform surface must exist even with every feature disabled.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.models import Base, TimestampMixin, uuid_pk

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

#: ``Table.info`` key of a platform-wide catalogue table that no application
#: login may read or write.
PLATFORM_CATALOGUE = "platform_catalogue"
_PRIVATE_CATALOGUE = {"info": {PLATFORM_CATALOGUE: "private"}}


def _private() -> dict:
    """A dict of its own: a table keeps the `info` dict it is given."""
    return {"info": {PLATFORM_CATALOGUE: "private"}}


@audited(record=False, private=("password_hash",))
class PlatformAdmin(Base, TimestampMixin):
    """A platform-control-plane actor. Bootstrapped ONLY via
    `scripts/create_platform_admin.py` (same trust boundary as migrations) —
    there is deliberately no HTTP self-registration path."""

    __tablename__ = "platform_admins"
    __table_args__ = (
        # Case-insensitive uniqueness, mirroring `parties`' email semantics.
        Index(
            "uq_platform_admins_lower_email",
            sa.text("lower(email)"),
            unique=True,
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


@audited(record=False, private=("token_hash", "previous_token_hash"))
class PlatformSession(Base, TimestampMixin):
    """Server-side session row backing a platform bearer token — same
    revocable-session shape as the tenant `AuthSession` (`token_hash` is the
    HMAC from `dotmac_kernel.security.hash_token`; the raw token is never stored).
    """

    __tablename__ = "platform_sessions"
    __table_args__ = (
        sa.UniqueConstraint("token_hash", name="uq_platform_sessions_token_hash"),
    )

    id: Mapped[UUID] = uuid_pk()
    admin_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("platform_admins.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idle_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_token_hash: Mapped[str | None] = mapped_column(String(64))
    token_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When this session's second step was proved. NULL: not signed in.
    second_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def _admin_id() -> Mapped[UUID]:
    return mapped_column(
        Uuid(),
        ForeignKey("platform_admins.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


@audited(record=False, private=("sealed_value",))
class PlatformSecondFactor(Base, TimestampMixin):
    """An operator's authenticator (``platform_second_factor``)."""

    __tablename__ = "platform_second_factors"
    __table_args__ = (
        sa.UniqueConstraint("admin_id", name="uq_platform_second_factors_admin"),
        _private(),
    )

    id: Mapped[UUID] = uuid_pk()
    admin_id: Mapped[UUID] = _admin_id()
    sealed_value: Mapped[str | None] = mapped_column(sa.Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_step: Mapped[int | None] = mapped_column(sa.BigInteger)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    failed_attempts: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False, private=("code_hash",))
class PlatformSecondFactorRecoveryCode(Base, TimestampMixin):
    __tablename__ = "platform_second_factor_recovery_codes"
    __table_args__ = (_private(),)

    id: Mapped[UUID] = uuid_pk()
    factor_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("platform_second_factors.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False, private=("token_hash", "sealed_value"))
class PlatformSecondStepTicket(Base, TimestampMixin):
    """A single-use value: a pending sign-in or an enrolment code."""

    __tablename__ = "platform_second_step_tickets"
    __table_args__ = (
        sa.UniqueConstraint("token_hash", name="uq_platform_second_step_tickets_hash"),
        _private(),
    )

    id: Mapped[UUID] = uuid_pk()
    admin_id: Mapped[UUID] = _admin_id()
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sealed_value: Mapped[str | None] = mapped_column(sa.Text)


class PlatformAuditEvent(Base):
    """The PLATFORM-level audit trail — the platform-scoped counterpart to the
    tenant-scoped `AuditEvent`. A platform actor (`PlatformAdmin`) operating on
    platform-level resources has no tenant context, so those actions cannot be
    recorded in `audit_events` (which requires a `tenant_id` and is RLS-scoped).
    A platform catalog table like the others here: NO `tenant_id`, NO RLS,
    GRANTed to `platform_api`/`app_admin` and REVOKEd from `app_user`. Immutable
    (no `updated_at`)."""

    __tablename__ = "platform_audit_events"

    id: Mapped[UUID] = uuid_pk()
    actor_admin_id: Mapped[UUID | None] = mapped_column(
        Uuid(),
        ForeignKey("platform_admins.id", ondelete="SET NULL"),
        index=True,
    )
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(120))
    details: Mapped[dict[str, object]] = mapped_column(
        _JSON, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class RateLimitBucket(Base):
    """One fixed-window counter of the shared anonymous-route rate limit.

    A platform catalog table: NO `tenant_id`, NO RLS, GRANTed to
    `platform_api`/`app_admin` and REVOKEd from `app_user` (migration 0031). The
    tenant is part of the hashed key, not a column: a bucket is the shared
    counter that makes N workers behave as one, written before any
    tenant-scoped session exists. `key_hash` is the HMAC-SHA256 of the limiter key,
    never the key -- the key contains the client address, and a counter table has
    no reason to retain it in the clear. Rows are transient (`expires_at`).
    """

    __tablename__ = "rate_limit_buckets"
    __table_args__ = (
        sa.PrimaryKeyConstraint(
            "key_hash", "window_start", name="pk_rate_limit_buckets"
        ),
        sa.CheckConstraint("hit_count >= 1", name="ck_rate_limit_buckets_hit_count"),
        Index("ix_rate_limit_buckets_expires_at", "expires_at"),
    )

    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    hit_count: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class RecordRemovalTable(Base):
    """What goes with a record when the recycle bin removes it for good.

    Names of schemas, tables and columns only: no organisation's data. Written
    by migrations; read only by ``public.remove_binned_record``, which runs as
    its owner (migration 0043)."""

    __tablename__ = "record_removal_tables"
    __table_args__ = (
        sa.PrimaryKeyConstraint(
            "record_schema",
            "record_table",
            "child_schema",
            "child_table",
            "child_column",
        ),
        sa.CheckConstraint("(via_table IS NULL) = (via_column IS NULL)"),
        _PRIVATE_CATALOGUE,
    )

    record_schema: Mapped[str] = mapped_column(sa.Text, nullable=False)
    record_table: Mapped[str] = mapped_column(sa.Text, nullable=False)
    child_schema: Mapped[str] = mapped_column(sa.Text, nullable=False)
    child_table: Mapped[str] = mapped_column(sa.Text, nullable=False)
    child_column: Mapped[str] = mapped_column(sa.Text, nullable=False)
    via_table: Mapped[str | None] = mapped_column(sa.Text)
    via_column: Mapped[str | None] = mapped_column(sa.Text)
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    number_column: Mapped[str | None] = mapped_column(sa.Text)


class RecordRemovalGuard(Base):
    """The functions that answer for the recycle bin before a removal. Function
    names only; written by migrations (0043)."""

    __tablename__ = "record_removal_guards"
    __table_args__ = (
        sa.PrimaryKeyConstraint("guard_schema", "guard_function"),
        _PRIVATE_CATALOGUE,
    )

    guard_schema: Mapped[str] = mapped_column(sa.Text, nullable=False)
    guard_function: Mapped[str] = mapped_column(sa.Text, nullable=False)


class ClaimedEventPrefix(Base):
    """Outbox event families that only a claim naming them takes (kernel 0045).
    Names only; written by migrations."""

    __tablename__ = "claimed_event_prefixes"
    __table_args__ = (
        sa.PrimaryKeyConstraint("prefix"),
        sa.CheckConstraint("prefix <> ''"),
        _PRIVATE_CATALOGUE,
    )

    prefix: Mapped[str] = mapped_column(sa.Text, nullable=False)


class AppKeyCheck(Base):
    """What a process compares its app key files with at start (kernel 0042).

    No key material: an HMAC check value and the PUBLIC half of the sealing
    pair. See `dotmac_kernel.app_keys`.
    """

    __tablename__ = "app_key_checks"
    __table_args__ = (
        sa.PrimaryKeyConstraint("key_id", name="pk_app_key_checks"),
        sa.CheckConstraint(
            "status IN ('active', 'retired')", name="ck_app_key_checks_status"
        ),
        sa.Index(
            "uq_app_key_checks_one_active",
            "status",
            unique=True,
            postgresql_where=sa.text("status = 'active'"),
            sqlite_where=sa.text("status = 'active'"),
        ),
    )

    key_id: Mapped[str] = mapped_column(sa.String(64))
    app: Mapped[str] = mapped_column(sa.String(40), nullable=False)
    installation: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    exported_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    settings_check: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    outside_public: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    database_mark: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


class AppRestore(Base):
    """One restore of this database (kernel 0080), until the database itself is
    put back from before it. See `dotmac_kernel.app_keys`.

    The key is the pause's own mark. At most one row is open (not confirmed).
    Written by the offline `dotmac-app-key` command; the application only reads.
    """

    __tablename__ = "app_restores"
    __table_args__ = (
        sa.PrimaryKeyConstraint("mark", name="pk_app_restores"),
        sa.Index(
            "uq_app_restores_one_open",
            sa.text("(confirmed_at IS NULL)"),
            unique=True,
            postgresql_where=sa.text("confirmed_at IS NULL"),
            sqlite_where=sa.text("confirmed_at IS NULL"),
        ),
    )

    mark: Mapped[str] = mapped_column(sa.String(64))
    #: The backup's time; empty where it isn't known: all of it up to the pause.
    restored_from: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    restored_until: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    #: `{"read": bool, "series": [...]}`; empty where no number is known.
    numbers: Mapped[dict | None] = mapped_column(
        sa.JSON(none_as_null=True).with_variant(
            postgresql.JSONB(none_as_null=True), "postgresql"
        )
    )
    #: Restores since that backup, this one among them.
    times: Mapped[int] = mapped_column(sa.Integer, nullable=False)


table_words.say(
    AppRestore,
    written_by=(
        "dotmac_kernel.app_keys:_open_restore",
        "dotmac_kernel.app_keys:_close_restore",
        "dotmac_kernel.app_keys:detach_copy",
    ),
    shown=False,
    goes="all of them, only where a separate test copy of the database is detached",
)


__all__ = [
    "AppKeyCheck",
    "AppRestore",
    "ClaimedEventPrefix",
    "PLATFORM_CATALOGUE",
    "RecordRemovalGuard",
    "RecordRemovalTable",
    "PlatformAdmin",
    "PlatformAuditEvent",
    "PlatformSession",
    "RateLimitBucket",
]

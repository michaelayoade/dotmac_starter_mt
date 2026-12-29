"""Normalized usage persistence contract."""

from __future__ import annotations

from datetime import date, datetime
from typing import cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.write_rules import never_deleted
from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("usage")

#: The keys to customers' tables below are by this prerequisite.
CUSTOMER_CATALOG = "customer_catalog.v1"


class UsageSessionReport(Base, TimestampMixin):
    """The counters of one session at one moment. ``used_in`` and ``used_out``
    are what was used since the report before it, worked out from all reports
    of the session."""

    __tablename__ = "usage_session_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_reports_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source",
            "session_ref",
            "reported_at",
            name="uq_usage_reports_once",
        ),
        Index("ix_usage_reports_day", "tenant_id", "service_id", "day"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    session_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    #: Whose use this report's is counted as.
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: Who held the login at the report, and when its session started.
    holder_service_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    began_service_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    ended: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    #: The session was taken as over after this report, with no stop seen.
    no_stop: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: When the session says it started.
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Set on a session's first report whose counter isn't counted: the days
    #: from here to the report are not read.
    #: Counted by the rule from before the upgrade: nothing of its months is
    #: charged by use.
    carried: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    unread_since: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: Why the stretch up to this report counts nobody, and how much it was.
    withheld: Mapped[str | None] = mapped_column(String(16), nullable=True)
    held_in: Mapped[int] = mapped_column(
        BigInteger(), nullable=False, default=0, server_default="0"
    )
    held_out: Mapped[int] = mapped_column(
        BigInteger(), nullable=False, default=0, server_default="0"
    )
    #: Whose customer held the service at the report, to tell a change of holder.
    holder_customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The last moment before the report at which its login or its service
    #: changed hands; empty: none known.
    holder_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    in_total: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    out_total: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    used_in: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    used_out: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    day: Mapped[date] = mapped_column(Date(), nullable=False)


class UsageDay(Base, TimestampMixin):
    """One service's use on one of the company's days."""

    __tablename__ = "usage_days"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_days_customer",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_usage_days_tenant_id_id"),
        UniqueConstraint("tenant_id", "service_id", "day", name="uq_usage_days_once"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: By ``customer_catalog.v1``; the key is added by us_0002.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    day: Mapped[date] = mapped_column(Date(), nullable=False)
    in_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    out_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    correction_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    total_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    #: Use of this day that is nobody's, and why.
    unclear_bytes: Mapped[int] = mapped_column(
        BigInteger(), nullable=False, default=0, server_default="0"
    )
    unclear_why: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Sessions that ended on this day with no stop: what they did after their
    #: last report was not read.
    unread_stretches: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=0, server_default="0"
    )


class UsageDayCorrection(Base, TimestampMixin):
    __tablename__ = "usage_day_corrections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_day_fixes_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "day_id"],
            [f"{SCHEMA}.usage_days.tenant_id", f"{SCHEMA}.usage_days.id"],
            ondelete="CASCADE",
            name="fk_usage_day_fixes_day",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    day_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    delta_bytes: Mapped[int] = mapped_column(BigInteger(), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    corrected_by: Mapped[str] = mapped_column(String(160), nullable=False)
    corrected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class UsageMeter(Base, TimestampMixin):
    """When a service was last counted, and since when it is not known."""

    __tablename__ = "usage_meters"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_meters_customer",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_usage_meters_tenant_id_id"),
        UniqueConstraint("tenant_id", "service_id", name="uq_usage_meters_service"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    last_report_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    not_known_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class UsageAcceptedMonth(Base, TimestampMixin):
    """A month a person accepted with days not read: what is charged for it is
    what was read, and the days stay named. Never an estimate."""

    __tablename__ = "usage_accepted_months"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                "mod_customers.customer_accounts.tenant_id",
                "mod_customers.customer_accounts.id",
            ],
            name="fk_usage_accepted_customer",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_usage_accepted_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "service_id", "period_start", name="uq_usage_accepted_once"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    period_start: Mapped[date] = mapped_column(Date(), nullable=False)
    #: The days not read, as ISO days with a comma between.
    unread_days: Mapped[str] = mapped_column(String(500), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_by: Mapped[str] = mapped_column(String(160), nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class UsageFeedPlace(Base, TimestampMixin):
    """How far the kept session reports have been read. Saved with what they
    counted."""

    __tablename__ = "usage_feed_places"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_usage_places_tenant_id_id"),
        UniqueConstraint("tenant_id", name="uq_usage_places_once"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Where usage held reports when this row was made: the first month that may
    #: be charged, the one after. Empty: every month.
    countable_from: Mapped[date | None] = mapped_column(Date(), nullable=True)
    #: Reports kept from this moment on are still to be read; empty: all of them.
    read_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


TENANT_TABLES = (
    "usage_session_reports",
    "usage_days",
    "usage_day_corrections",
    "usage_meters",
    "usage_accepted_months",
    "usage_feed_places",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        UsageSessionReport,
        UsageDay,
        UsageDayCorrection,
        UsageMeter,
        UsageAcceptedMonth,
        UsageFeedPlace,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    UsageFeedPlace,
    written_by=("dotmac_usage.jobs:read_group",),
    shown=False,
)
never_deleted(
    "usage_feed_places",
    "one for each organisation: how far the reports were read, and which month "
    "may first be charged",
)

table_words.say(
    UsageDayCorrection,
    written_by=("dotmac_usage.counting:correct_day",),
    shown=False,
)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "UsageAcceptedMonth",
    "UsageDay",
    "UsageDayCorrection",
    "UsageFeedPlace",
    "UsageMeter",
    "UsageSessionReport",
    "metadata_table",
]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        UsageAcceptedMonth,
        "service_id",
        reference(
            "Service",
            why=("The service used, where a services module is on; no database key."),
        ),
    ),
    (
        UsageMeter,
        "service_id",
        reference(
            "Service",
            why=("The service used, where a services module is on; no database key."),
        ),
    ),
    (
        UsageSessionReport,
        "service_id",
        reference(
            "Counted for",
            why=("The service used, where a services module is on; no database key."),
        ),
    ),
    (
        UsageSessionReport,
        "holder_service_id",
        reference(
            "Held by",
            why=(
                "The service that held the login when the report came; the use is "
                "counted to a holder by this."
            ),
        ),
    ),
    (
        UsageSessionReport,
        "holder_customer_id",
        reference(
            "Customer then",
            why=(
                "The customer of the service when the report came; kept to tell "
                "a change of holder."
            ),
        ),
    ),
    (
        UsageSessionReport,
        "began_service_id",
        reference(
            "Session began as",
            why=(
                "The service that held the login when the session began; by the "
                "handover setting the first stretch of use is counted to it."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

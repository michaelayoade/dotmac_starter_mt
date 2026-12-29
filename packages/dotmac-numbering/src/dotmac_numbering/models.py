"""Series configuration, per-period counters, receipts and repair evidence.

The later formats of a series, collision domains and claims have tables of their
own. Both planes are DECLARED (ADR-0023): a tenant allocates its own document
series, and the control plane allocates vendor-side series no tenant may read.

## Why the counter is per PERIOD, not per series

A resetting series does not have one counter — it has one per period, and
collapsing them is unsound in two separate ways.

The obvious way: with a single counter, yearly reset hands out `1` again in
2027, so a receipt unique on `(scope, series, value)` collides with the 2026
row that already holds `1`.

The subtle way, which survives naively adding the period to that unique key: a
counter that has already advanced into 2027 still answers a *backdated* 2026
allocation. The number is formatted `…-2026-…` from the 2027 counter, so it can
collide with a 2026 number already issued — and no constraint keyed on the
counter's own period would see it, because the row says 2027 while the printed
number says 2026.

One counter per `(scope, series_code, period_key)` removes both. A 2026
allocation reads the 2026 counter whenever it arrives, and the receipt's
`period_key` is the period the NUMBER belongs to, not the period the clock was
in.

`period_key` is `NOT NULL` on every table. A non-resetting series uses the
literal `*`, so there is no nullable column to reason about and every unique
key is total.

## Why receipts are structurally immutable

`updated_at` is deliberately absent: a column that records a change to an
immutable row is either dead or a lie. The migration additionally grants only
`SELECT, INSERT` to the online roles and installs a trigger that refuses
`UPDATE` and `DELETE`, so immutability is a property of the database rather
than a convention the service is trusted to keep.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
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
    func,
)
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

SCHEMA = module_schema("numbering")

#: Reset policies, validated by the service. An open tuple rather than a
#: PostgreSQL enum: a product needing `weekly` adds it here, not in a migration
#: against a shared schema (ADR-0008).
RESET_POLICIES: tuple[str, ...] = ("never", "yearly", "monthly")

#: The period key of a series that never resets. A literal, so `period_key` is
#: NOT NULL everywhere and no unique constraint has a nullable member.
NO_PERIOD: str = "*"


class _LookColumns:
    """How a number looks, when its counter restarts and where that begins."""

    @declared_attr
    def prefix(cls) -> Mapped[str]:
        return mapped_column(String(32), nullable=False, default="")

    @declared_attr
    def suffix(cls) -> Mapped[str]:
        return mapped_column(String(32), nullable=False, default="")

    @declared_attr
    def separator(cls) -> Mapped[str]:
        return mapped_column(String(8), nullable=False, default="-")

    @declared_attr
    def min_digits(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False, default=6)

    @declared_attr
    def include_year(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False, default=0)

    @declared_attr
    def year_digits(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False, default=4)

    @declared_attr
    def include_month(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False, default=0)

    @declared_attr
    def join_year_month(cls) -> Mapped[int]:
        """Year and month written together, ``202612``."""
        return mapped_column(Integer, nullable=False, default=0, server_default="0")

    @declared_attr
    def reset_policy(cls) -> Mapped[str]:
        return mapped_column(String(16), nullable=False, default="never")

    @declared_attr
    def start_value(cls) -> Mapped[int]:
        return mapped_column(BigInteger, nullable=False, default=1)


class _SeriesColumns(_LookColumns):
    """Configuration. Supplied by the installing product, never resolved here.

    Note what is absent: `next_value` and `current_period`. Counter state lives
    on the per-period counter row, so reconfiguring a series cannot move a
    counter and advancing a counter cannot reconfigure a series.
    """

    @declared_attr
    def series_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def strict_identity(cls) -> Mapped[bool]:
        return mapped_column(
            Boolean, nullable=False, default=False, server_default="false"
        )

    @declared_attr
    def domain_code(cls) -> Mapped[str | None]:
        return mapped_column(String(80))


class _CounterColumns:
    """One counter per period. The only mutable state in the module."""

    @declared_attr
    def series_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def period_key(cls) -> Mapped[str]:
        return mapped_column(String(7), nullable=False)

    @declared_attr
    def next_value(cls) -> Mapped[int]:
        return mapped_column(BigInteger, nullable=False)

    #: The restore this counter has moved past (``restore.past_restore``).
    @declared_attr
    def restored_for(cls) -> Mapped[str | None]:
        return mapped_column(String(64))


class _ReceiptColumns:
    """Immutable evidence of one allocation. No `updated_at` by design."""

    @declared_attr
    def series_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    #: The period the NUMBER belongs to — derived from `reference_date`, never
    #: from the counter's own state.
    @declared_attr
    def period_key(cls) -> Mapped[str]:
        return mapped_column(String(7), nullable=False)

    @declared_attr
    def allocated_value(cls) -> Mapped[int]:
        return mapped_column(BigInteger, nullable=False)

    @declared_attr
    def formatted_number(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    @declared_attr
    def reference_date(cls) -> Mapped[date]:
        return mapped_column(Date, nullable=False)

    #: Carried for operator traceability only. Replay and conflict are the
    #: kernel ledger's job (hard rule 23); this is domain evidence, not a
    #: second idempotency mechanism.
    @declared_attr
    def idempotency_key(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    #: Populated by PostgreSQL. Transaction time records evidence; it never
    #: influences the period, the formatting, or any allocation decision — all
    #: of those come from the caller's `reference_date`. Keeping it a server
    #: default is what makes "this module reads no clock" checkable rather
    #: than merely intended.
    @declared_attr
    def allocated_at(cls) -> Mapped[datetime]:
        return mapped_column(
            DateTime(timezone=True), nullable=False, server_default=func.now()
        )

    @declared_attr
    def allocated_by(cls) -> Mapped[str | None]:
        return mapped_column(String(255))


class _RepairColumns:
    """Immutable evidence of one counter repair.

    A repair moves a number that will be printed on a document, so it is a
    decision and needs the same durability as an allocation: which period, from
    what, to what, on whose authority and why.
    """

    @declared_attr
    def series_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def period_key(cls) -> Mapped[str]:
        return mapped_column(String(7), nullable=False)

    @declared_attr
    def previous_next_value(cls) -> Mapped[int]:
        return mapped_column(BigInteger, nullable=False)

    @declared_attr
    def new_next_value(cls) -> Mapped[int]:
        return mapped_column(BigInteger, nullable=False)

    @declared_attr
    def proven_minimum(cls) -> Mapped[int]:
        return mapped_column(BigInteger, nullable=False)

    @declared_attr
    def reason(cls) -> Mapped[str]:
        return mapped_column(Text, nullable=False)

    @declared_attr
    def repaired_by(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    #: The person's name when they did it. Empty for the allocator's own moves.
    @declared_attr
    def repaired_by_name(cls) -> Mapped[str | None]:
        return mapped_column(String(255))

    #: Server-populated, for the same reason as `allocated_at`.
    @declared_attr
    def repaired_at(cls) -> Mapped[datetime]:
        return mapped_column(
            DateTime(timezone=True), nullable=False, server_default=func.now()
        )


class _FormatColumns(_LookColumns):
    """One later format of a series, or the withdrawal of one. Append-only.

    The series row keeps the format it began with. For a document's date the
    newest revision that has begun by then decides; without a date it begins
    with the next number, whatever the document's date. The counter goes on.
    """

    @declared_attr
    def series_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def revision(cls) -> Mapped[int]:
        return mapped_column(Integer, nullable=False)

    @declared_attr
    def effective_from(cls) -> Mapped[date | None]:
        return mapped_column(Date)

    #: The planned revision this row takes back. Such a row is no format itself.
    @declared_attr
    def withdraws(cls) -> Mapped[int | None]:
        return mapped_column(Integer)

    @declared_attr
    def changed_by(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    @declared_attr
    def changed_by_name(cls) -> Mapped[str]:
        return mapped_column(String(255), nullable=False)

    @declared_attr
    def changed_at(cls) -> Mapped[datetime]:
        return mapped_column(
            DateTime(timezone=True), nullable=False, server_default=func.now()
        )


# ── Tenant plane ────────────────────────────────────────────────────────────


class NumberSeries(Base, _SeriesColumns, TimestampMixin):
    """A tenant's configured series. Configuration only — no counter state."""

    __tablename__ = "number_series"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_number_series_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "series_code", name="uq_number_series_tenant_code"
        ),
        UniqueConstraint(
            "tenant_id",
            "series_code",
            "domain_code",
            name="uq_number_series_domain_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "domain_code"],
            [
                f"{SCHEMA}.number_domains.tenant_id",
                f"{SCHEMA}.number_domains.domain_code",
            ],
            name="fk_number_series_domain",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class SeriesCounter(Base, _CounterColumns, TimestampMixin):
    """One counter per (tenant, series, period)."""

    __tablename__ = "series_counters"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "series_code",
            "period_key",
            name="uq_series_counters_identity",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class AllocationReceipt(Base, _ReceiptColumns):
    """Immutable evidence of one tenant allocation.

    Not `TimestampMixin`: `allocated_at` is the instant, and an `updated_at` on
    a row that cannot be updated is either dead or a lie.
    """

    __tablename__ = "allocation_receipts"
    __table_args__ = (
        # A value is handed out once per (series, PERIOD) — the period is part
        # of the identity because a resetting series legitimately reuses values
        # across periods.
        UniqueConstraint(
            "tenant_id",
            "series_code",
            "period_key",
            "allocated_value",
            name="uq_allocation_receipts_value",
        ),
        # The rendered string itself, not just the counter value. A
        # configuration change can alter the period scheme or the format and
        # restart at 1, which would reproduce a number already issued — the
        # value-and-period key cannot see that, and this can.
        UniqueConstraint(
            "tenant_id",
            "series_code",
            "formatted_number",
            name="uq_allocation_receipts_rendered",
        ),
        Index("ix_allocation_receipts_tenant_series", "tenant_id", "series_code"),
        Index(
            "ix_allocation_receipts_last", "tenant_id", "series_code", "allocated_at"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class SeriesRepair(Base, _RepairColumns):
    """Immutable evidence of one tenant counter repair."""

    __tablename__ = "series_repairs"
    __table_args__ = (
        Index("ix_series_repairs_tenant_series", "tenant_id", "series_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class SeriesFormat(Base, _FormatColumns):
    """A later format of one tenant series."""

    __tablename__ = "series_formats"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "series_code", "revision", name="uq_series_formats_revision"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "series_code"],
            [
                f"{SCHEMA}.number_series.tenant_id",
                f"{SCHEMA}.number_series.series_code",
            ],
            name="fk_series_formats_series",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


# ── Platform plane ──────────────────────────────────────────────────────────


class PlatformNumberSeries(Base, _SeriesColumns, TimestampMixin):
    """A control-plane configured series."""

    __tablename__ = "platform_number_series"
    __table_args__ = (
        UniqueConstraint("series_code", name="uq_platform_number_series_code"),
        UniqueConstraint(
            "series_code",
            "domain_code",
            name="uq_platform_number_series_domain_identity",
        ),
        ForeignKeyConstraint(
            ["domain_code"],
            [f"{SCHEMA}.platform_number_domains.domain_code"],
            name="fk_platform_number_series_domain",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformSeriesCounter(Base, _CounterColumns, TimestampMixin):
    """One control-plane counter per (series, period)."""

    __tablename__ = "platform_series_counters"
    __table_args__ = (
        UniqueConstraint(
            "series_code", "period_key", name="uq_platform_series_counters_identity"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformAllocationReceipt(Base, _ReceiptColumns):
    """Immutable evidence of one control-plane allocation."""

    __tablename__ = "platform_allocation_receipts"
    __table_args__ = (
        UniqueConstraint(
            "series_code",
            "period_key",
            "allocated_value",
            name="uq_platform_allocation_receipts_value",
        ),
        UniqueConstraint(
            "series_code",
            "formatted_number",
            name="uq_platform_allocation_receipts_rendered",
        ),
        Index("ix_platform_allocation_receipts_series", "series_code"),
        Index("ix_platform_allocation_receipts_last", "series_code", "allocated_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformSeriesRepair(Base, _RepairColumns):
    """Immutable evidence of one control-plane counter repair."""

    __tablename__ = "platform_series_repairs"
    __table_args__ = (
        Index("ix_platform_series_repairs_series", "series_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformSeriesFormat(Base, _FormatColumns):
    """A later format of one control-plane series."""

    __tablename__ = "platform_series_formats"
    __table_args__ = (
        UniqueConstraint(
            "series_code", "revision", name="uq_platform_series_formats_revision"
        ),
        ForeignKeyConstraint(
            ["series_code"],
            [f"{SCHEMA}.platform_number_series.series_code"],
            name="fk_platform_series_formats_series",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class _DomainColumns:
    @declared_attr
    def domain_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def partitioned(cls) -> Mapped[bool]:
        return mapped_column(Boolean, nullable=False)


class _ClaimColumns:
    @declared_attr
    def domain_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def partition_key(cls) -> Mapped[str]:
        return mapped_column(
            String(128, collation="C").with_variant(
                String(128, collation="BINARY"), "sqlite"
            ),
            nullable=False,
        )

    @declared_attr
    def formatted_number(cls) -> Mapped[str]:
        return mapped_column(
            String(255, collation="C").with_variant(
                String(255, collation="BINARY"), "sqlite"
            ),
            nullable=False,
        )

    @declared_attr
    def document_reference(cls) -> Mapped[str]:
        return mapped_column(
            String(255, collation="C").with_variant(
                String(255, collation="BINARY"), "sqlite"
            ),
            nullable=False,
        )

    @declared_attr
    def series_code(cls) -> Mapped[str]:
        return mapped_column(String(80), nullable=False)

    @declared_attr
    def origin(cls) -> Mapped[str]:
        return mapped_column(String(16), nullable=False)

    @declared_attr
    def provenance(cls) -> Mapped[str]:
        return mapped_column(Text, nullable=False)

    @declared_attr
    def claimed_at(cls) -> Mapped[datetime]:
        return mapped_column(
            DateTime(timezone=True), nullable=False, server_default=func.now()
        )


class NumberDomain(Base, _DomainColumns):
    __tablename__ = "number_domains"
    __table_args__ = (
        UniqueConstraint("tenant_id", "domain_code", name="uq_number_domains_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class PlatformNumberDomain(Base, _DomainColumns):
    __tablename__ = "platform_number_domains"
    __table_args__ = (
        UniqueConstraint("domain_code", name="uq_platform_number_domains_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()


class NumberClaim(Base, _ClaimColumns):
    __tablename__ = "number_claims"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "domain_code",
            "partition_key",
            "formatted_number",
            name="uq_number_claims_rendered",
        ),
        UniqueConstraint(
            "tenant_id",
            "domain_code",
            "partition_key",
            "document_reference",
            name="uq_number_claims_document",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "domain_code"],
            [
                f"{SCHEMA}.number_domains.tenant_id",
                f"{SCHEMA}.number_domains.domain_code",
            ],
            name="fk_number_claims_domain",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "series_code", "domain_code"],
            [
                f"{SCHEMA}.number_series.tenant_id",
                f"{SCHEMA}.number_series.series_code",
                f"{SCHEMA}.number_series.domain_code",
            ],
            name="fk_number_claims_series",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class PlatformNumberClaim(Base, _ClaimColumns):
    __tablename__ = "platform_number_claims"
    __table_args__ = (
        UniqueConstraint(
            "domain_code",
            "partition_key",
            "formatted_number",
            name="uq_platform_number_claims_rendered",
        ),
        UniqueConstraint(
            "domain_code",
            "partition_key",
            "document_reference",
            name="uq_platform_number_claims_document",
        ),
        ForeignKeyConstraint(
            ["domain_code"],
            [f"{SCHEMA}.platform_number_domains.domain_code"],
            name="fk_platform_number_claims_domain",
        ),
        ForeignKeyConstraint(
            ["series_code", "domain_code"],
            [
                f"{SCHEMA}.platform_number_series.series_code",
                f"{SCHEMA}.platform_number_series.domain_code",
            ],
            name="fk_platform_number_claims_series",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()


TENANT_TABLES: tuple[str, ...] = (
    "number_domains",
    "number_claims",
    "number_series",
    "series_counters",
    "allocation_receipts",
    "series_repairs",
    "series_formats",
)
PLATFORM_TABLES: tuple[str, ...] = (
    "platform_number_domains",
    "platform_number_claims",
    "platform_number_series",
    "platform_series_counters",
    "platform_allocation_receipts",
    "platform_series_repairs",
    "platform_series_formats",
)

#: The append-only tables. Named once so the migration, the service and the
#: canaries cannot disagree about which rows may never change.
IMMUTABLE_TABLES: tuple[str, ...] = (
    "number_domains",
    "number_claims",
    "platform_number_domains",
    "platform_number_claims",
    "allocation_receipts",
    "series_repairs",
    "platform_allocation_receipts",
    "platform_series_repairs",
    "series_formats",
    "platform_series_formats",
)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    NumberClaim,
    written_by=(
        "dotmac_numbering.replacement:_allocation_claim",
        "dotmac_numbering.replacement:reserve_number",
    ),
    shown=False,
)

table_words.say(
    SeriesFormat,
    read=("numbering.series.read",),
    written_by=("dotmac_numbering.formats:_add",),
    sees=table_words.STAFF,
)

__all__ = [
    "IMMUTABLE_TABLES",
    "NO_PERIOD",
    "PLATFORM_TABLES",
    "RESET_POLICIES",
    "SCHEMA",
    "TENANT_TABLES",
    "NumberDomain",
    "PlatformNumberDomain",
    "NumberClaim",
    "PlatformNumberClaim",
    "AllocationReceipt",
    "NumberSeries",
    "PlatformAllocationReceipt",
    "PlatformNumberSeries",
    "PlatformSeriesCounter",
    "PlatformSeriesRepair",
    "PlatformSeriesFormat",
    "SeriesCounter",
    "SeriesFormat",
    "SeriesRepair",
]

"""How much was used is kept once: session reports, days and counters.

Observations and their corrections are carried as day corrections, counted and
summed before and after; every aggregate is checked against them first. Only
byte units can be carried. Anything that cannot be carried faithfully stops the
upgrade with nothing changed. The downgrade refuses once anything was carried.

Revision ID: us_0003_one_record
Revises: us_0002_days_and_counters
Create Date: 2026-12-26
"""

# Every identifier in the statements is a constant of this file.
# ruff: noqa: S608
from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel.display import settings_display
from sqlalchemy.orm import Session

from alembic import op

revision = "us_0003_one_record"
down_revision = "us_0002_days_and_counters"
branch_labels = None
depends_on = None

_SCHEMA = "mod_usage"
_OLD = ("usage_observations", "usage_corrections", "usage_aggregates")
_BY = "migration:us_0003"
_UNITS = {
    "byte": 1,
    "bytes": 1,
    "kb": 10**3,
    "mb": 10**6,
    "gb": 10**9,
    "tb": 10**12,
}
_log = logging.getLogger(__name__)


def _refuse(why: str) -> RuntimeError:
    return RuntimeError(f"us_0003: {why}; nothing was changed")


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _rows(bind: Any, query: str, **values: Any) -> list[Any]:
    return list(bind.execute(sa.text(query), values).mappings())


def _customer_of(bind: Any) -> Any:
    """Customers come from the service's record where that module is there."""
    held = bind.execute(
        sa.text(
            "SELECT count(*) FROM information_schema.columns WHERE table_schema ="
            " 'mod_services' AND table_name = 'service_instances'"
            " AND column_name = 'customer_id'"
        )
    ).scalar_one()

    def find(tenant_id: UUID, service_id: UUID) -> UUID | None:
        if not held:
            return None
        return bind.execute(
            sa.text(
                "SELECT customer_id FROM mod_services.service_instances"
                " WHERE tenant_id = :tenant AND id = :service"
            ),
            {"tenant": tenant_id, "service": service_id},
        ).scalar()

    return find


def _check_aggregates(
    observations: list[Any], fixed: dict[UUID, Decimal], aggregates: list[Any]
) -> None:
    for total in aggregates:
        found = sum(
            (
                row["quantity"] + fixed.get(row["id"], Decimal(0))
                for row in observations
                if row["tenant_id"] == total["tenant_id"]
                and row["service_reference"] == total["service_reference"]
                and row["meter_code"] == total["meter_code"]
                and row["period_start"] >= total["window_start"]
                and row["period_end"] <= total["window_end"]
            ),
            Decimal(0),
        )
        if found != total["quantity"]:
            raise _refuse("an aggregate differs from what was observed")


def _carry(bind: Any) -> tuple[int, int]:
    """``(entries, bytes)`` carried."""
    observations = _rows(bind, f"SELECT * FROM {_SCHEMA}.usage_observations")
    corrections = _rows(bind, f"SELECT * FROM {_SCHEMA}.usage_corrections")
    aggregates = _rows(bind, f"SELECT * FROM {_SCHEMA}.usage_aggregates")
    fixed: dict[UUID, Decimal] = {}
    for row in corrections:
        fixed[row["observation_id"]] = (
            fixed.get(row["observation_id"], Decimal(0)) + row["delta_quantity"]
        )
    _check_aggregates(observations, fixed, aggregates)

    session = Session(bind=bind)
    zones: dict[UUID, Any] = {}
    entries: list[tuple[UUID, UUID, date, int, str, datetime]] = []
    by_id: dict[UUID, tuple[UUID, UUID, date, int]] = {}
    for row in observations:
        factor = _UNITS.get(str(row["unit"]).strip().lower())
        if factor is None:
            raise _refuse("an observation is not counted in bytes")
        try:
            service_id = UUID(str(row["service_reference"]))
        except ValueError:
            raise _refuse("an observation names no service id") from None
        tenant_id = row["tenant_id"]
        if tenant_id not in zones:
            zones[tenant_id] = settings_display(session, tenant_id).timezone
        zone = zones[tenant_id]
        first = _aware(row["period_start"]).astimezone(zone).date()
        last = _aware(row["period_end"]) - timedelta(microseconds=1)
        day = last.astimezone(zone).date()
        if (first.year, first.month) != (day.year, day.month):
            raise _refuse("an observation runs over two months")
        by_id[row["id"]] = (tenant_id, service_id, day, factor)
        entries.append(
            (
                tenant_id,
                service_id,
                day,
                int(round(row["quantity"] * factor)),
                f"carried {row['meter_code']} {row['source_reference']}/"
                f"{row['source_event_id']}",
                _aware(row["period_end"]),
            )
        )
    for row in corrections:
        tenant_id, service_id, day, factor = by_id[row["observation_id"]]
        entries.append(
            (
                tenant_id,
                service_id,
                day,
                int(round(row["delta_quantity"] * factor)),
                f"carried correction: {row['reason']}",
                _aware(row["corrected_at"]),
            )
        )

    customer_of = _customer_of(bind)
    for tenant_id, service_id, day, amount, reason, at in entries:
        key = {"tenant": tenant_id, "service": service_id, "day": day}
        bind.execute(
            sa.text(
                f"INSERT INTO {_SCHEMA}.usage_days (id, tenant_id, service_id,"
                " customer_id, day, in_bytes, out_bytes, correction_bytes,"
                " total_bytes) VALUES (:id, :tenant, :service, :customer, :day,"
                " 0, 0, 0, 0) ON CONFLICT (tenant_id, service_id, day) DO NOTHING"
            ),
            {**key, "id": uuid4(), "customer": customer_of(tenant_id, service_id)},
        )
        day_id = bind.execute(
            sa.text(
                f"UPDATE {_SCHEMA}.usage_days SET correction_bytes ="
                " correction_bytes + :amount, total_bytes = total_bytes + :amount"
                " WHERE tenant_id = :tenant AND service_id = :service AND day = :day"
                " RETURNING id"
            ),
            {**key, "amount": amount},
        ).scalar_one()
        bind.execute(
            sa.text(
                f"INSERT INTO {_SCHEMA}.usage_day_corrections (id, tenant_id,"
                " day_id, delta_bytes, reason, corrected_by, corrected_at)"
                " VALUES (:id, :tenant, :day_id, :amount, :reason, :by, :at)"
            ),
            {
                "id": uuid4(),
                "tenant": tenant_id,
                "day_id": day_id,
                "amount": amount,
                "reason": reason,
                "by": _BY,
                "at": at,
            },
        )
    return len(entries), sum(entry[3] for entry in entries)


def upgrade() -> None:
    bind = op.get_bind()
    # A role that cannot see every row must fail here, never count none.
    bind.execute(sa.text("SET LOCAL row_security = off"))
    op.execute(
        "LOCK TABLE "
        + ", ".join(f"{_SCHEMA}.{table}" for table in _OLD)
        + " IN ACCESS EXCLUSIVE MODE"
    )
    entries, amount = _carry(bind)
    after = bind.execute(
        sa.text(
            "SELECT count(*), coalesce(sum(delta_bytes), 0)"
            f" FROM {_SCHEMA}.usage_day_corrections WHERE corrected_by = :by"
        ),
        {"by": _BY},
    ).one()
    if (int(after[0]), int(after[1])) != (entries, amount):
        raise _refuse(
            f"{entries} entries of {amount} bytes before, {tuple(after)} after"
        )
    if bind.execute(
        sa.text(f"SELECT count(*) FROM {_SCHEMA}.usage_days WHERE total_bytes < 0")
    ).scalar_one():
        raise _refuse("a day would hold less than no use")
    _log.info("us_0003: %s entries, %s bytes carried", entries, amount)
    for table in ("usage_aggregates", "usage_corrections", "usage_observations"):
        op.drop_table(table, schema=_SCHEMA)


def _timestamps() -> tuple[sa.Column[Any], sa.Column[Any]]:
    at = sa.DateTime(timezone=True)
    return (
        sa.Column("created_at", at, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", at, nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("SET LOCAL row_security = off"))
    if bind.execute(
        sa.text(
            f"SELECT count(*) FROM {_SCHEMA}.usage_day_corrections"
            " WHERE corrected_by = :by"
        ),
        {"by": _BY},
    ).scalar_one():
        raise RuntimeError("us_0003: usage was carried into days; no way back")
    op.create_table(
        "usage_observations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_reference", sa.String(160), nullable=False),
        sa.Column("meter_code", sa.String(80), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quantity", sa.Numeric(24, 6), nullable=False),
        sa.Column("unit", sa.String(40), nullable=False),
        sa.Column("source_reference", sa.String(120), nullable=False),
        sa.Column("source_event_id", sa.String(180), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_usage_observations_tenant",
        ),
        sa.CheckConstraint(
            "period_end > period_start", name="ck_usage_observations_period"
        ),
        sa.CheckConstraint("quantity >= 0", name="ck_usage_observations_quantity"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_usage_observations_tenant_id_id"
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "source_reference",
            "source_event_id",
            name="uq_usage_observations_tenant_source_event",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_usage_observations_tenant_service_period",
        "usage_observations",
        ["tenant_id", "service_reference", "period_start"],
        schema=_SCHEMA,
    )
    op.create_table(
        "usage_corrections",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("observation_id", sa.Uuid(), nullable=False),
        sa.Column("delta_quantity", sa.Numeric(24, 6), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_usage_corrections_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "observation_id"],
            [
                "mod_usage.usage_observations.tenant_id",
                "mod_usage.usage_observations.id",
            ],
            ondelete="CASCADE",
            name="fk_usage_corrections_tenant_observation",
        ),
        sa.CheckConstraint("delta_quantity <> 0", name="ck_usage_corrections_nonzero"),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_usage_corrections_tenant_id_id"
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_usage_corrections_tenant_observation",
        "usage_corrections",
        ["tenant_id", "observation_id"],
        schema=_SCHEMA,
    )
    op.create_table(
        "usage_aggregates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("service_reference", sa.String(160), nullable=False),
        sa.Column("meter_code", sa.String(80), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("quantity", sa.Numeric(24, 6), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_usage_aggregates_tenant",
        ),
        sa.CheckConstraint(
            "window_end > window_start", name="ck_usage_aggregates_window"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_usage_aggregates_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "service_reference",
            "meter_code",
            "window_start",
            "window_end",
            name="uq_usage_aggregates_tenant_window",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_usage_aggregates_tenant_service_window",
        "usage_aggregates",
        ["tenant_id", "service_reference", "window_start"],
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_usage.usage_observations ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_usage.usage_observations FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY usage_observations_tenant_isolation ON mod_usage.usage_observations USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_usage.usage_observations TO app_user;"
    )
    op.execute("ALTER TABLE mod_usage.usage_corrections ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_usage.usage_corrections FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY usage_corrections_tenant_isolation ON mod_usage.usage_corrections USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_usage.usage_corrections TO app_user;"
    )
    op.execute("ALTER TABLE mod_usage.usage_aggregates ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_usage.usage_aggregates FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY usage_aggregates_tenant_isolation ON mod_usage.usage_aggregates USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_usage.usage_aggregates TO app_user;"
    )

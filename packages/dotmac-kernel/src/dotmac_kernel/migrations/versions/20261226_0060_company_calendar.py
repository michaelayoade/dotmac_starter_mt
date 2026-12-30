"""The company calendar: working days and hours, and dated days off
(``work_calendar.py``).

Two new tables, the company's own rows under forced row security. Downgrade is
refused while either holds a row.

Revision ID: 0060_company_calendar
Revises: 0059_booking_orders
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0060_company_calendar"
down_revision = "0059_booking_orders"
branch_labels = None
depends_on = None

_TABLES = ("company_calendars", "company_days_off")


def _create(name: str, *columns: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        *columns,
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
    )
    op.execute(f"ALTER TABLE public.{name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE public.{name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON public.{name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON public.{name} TO app_user")


def upgrade() -> None:
    _create(
        "company_calendars",
        sa.Column("code", sa.String(60), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("working_days", sa.String(20), nullable=False),
        sa.Column("day_start", sa.Integer(), nullable=False),
        sa.Column("day_end", sa.Integer(), nullable=False),
        sa.Column("holidays_off", sa.Boolean(), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.CheckConstraint(
            "day_start >= 0 AND day_start < day_end AND day_end <= 1440",
            name="ck_company_calendars_hours",
        ),
        sa.UniqueConstraint("tenant_id", "code", name="uq_company_calendars_code"),
    )
    _create(
        "company_days_off",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.UniqueConstraint("tenant_id", "day", name="uq_company_days_off_day"),
    )
    op.create_index(
        "uq_company_calendars_default",
        "company_calendars",
        ["tenant_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )


def downgrade() -> None:
    for name in _TABLES:
        op.execute(f"ALTER TABLE public.{name} NO FORCE ROW LEVEL SECURITY")
        held = op.get_bind().exec_driver_sql(f"SELECT EXISTS (SELECT 1 FROM public.{name})")  # noqa: S608
        if held.scalar():
            raise RuntimeError(f"refusing to downgrade: {name} still holds rows")
    for name in _TABLES:
        op.drop_table(name)

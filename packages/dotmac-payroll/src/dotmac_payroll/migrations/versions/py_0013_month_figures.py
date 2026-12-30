"""py_0013_month_figures: a person's month of days and hours, proposed,
confirmed and then used by a payslip; and the component source "hours".

Revision ID: py_0013_month_figures
Revises: py_0012_run_checked
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "py_0013_month_figures"
down_revision = "py_0012_run_checked"
branch_labels = None
depends_on = None

_SCHEMA = "mod_payroll"
_TABLE = "month_figures"
_CHECK = "ck_component_sources_source"
_TENANT = "tenant_id = public.app_current_tenant_id()"


def _sources(*values: str) -> None:
    op.drop_constraint(_CHECK, "component_sources", schema=_SCHEMA, type_="check")
    listed = ", ".join(f"'{value}'" for value in values)
    op.create_check_constraint(
        _CHECK, "component_sources", f"source IN ({listed})", schema=_SCHEMA
    )


def upgrade() -> None:
    days = sa.Numeric(20, 6)
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("public.tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("employee_ref", sa.String(240), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("counted_days", sa.Integer(), nullable=False),
        sa.Column("present_days", days, nullable=False),
        sa.Column("absent_days", days, nullable=False),
        sa.Column("unpaid_days", days, nullable=False),
        sa.Column("hours", days, nullable=False),
        sa.Column("reasons", sa.String(1000)),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("confirmed_by", sa.Uuid()),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("payslip_id", sa.Uuid()),
        sa.UniqueConstraint("tenant_id", "id", name="uq_month_figures_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "employee_ref",
            "period_start",
            name="uq_month_figures_person",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payslip_id"],
            [f"{_SCHEMA}.payslips.tenant_id", f"{_SCHEMA}.payslips.id"],
            name="fk_month_figures_tenant_payslip",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('proposed','confirmed','used')",
            name="ck_month_figures_status",
        ),
        sa.CheckConstraint(
            "hours >= 0 AND absent_days >= 0", name="ck_month_figures_amounts"
        ),
        schema=_SCHEMA,
    )
    table = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {table} "
        f"USING ({_TENANT}) WITH CHECK ({_TENANT})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {table} TO app_user")
    _sources("rate", "loans", "unused_leave", "leave_paid", "hours")


def downgrade() -> None:
    _sources("rate", "loans", "unused_leave", "leave_paid")
    op.drop_table(_TABLE, schema=_SCHEMA)

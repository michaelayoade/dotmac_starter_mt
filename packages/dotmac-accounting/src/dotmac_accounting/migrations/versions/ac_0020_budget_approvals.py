"""A budget line can be taken out; a year's budget can be approved, in versions.

Revision ID: ac_0020_budget_approvals
Revises: ac_0019_percentage_lines
Create Date: 2026-12-27

One new column and two new tables; no row changes.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0020_budget_approvals"
down_revision = "ac_0019_percentage_lines"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def _of(table: str, column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{parent}.tenant_id", f"{_SCHEMA}.{parent}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def _table(name: str, *columns: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    op.execute(
        f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;"
        f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;"
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        f"GRANT SELECT, INSERT ON {where} TO app_user;"
    )


def upgrade() -> None:
    op.add_column(
        "budgets",
        sa.Column("removed", sa.Boolean(), nullable=False, server_default=sa.false()),
        schema=_SCHEMA,
    )
    _table(
        "budget_approvals",
        sa.Column("fiscal_year_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by", sa.String(80), nullable=False),
        sa.Column("counts_from", sa.Date(), nullable=False),
        sa.Column("set_back", sa.Boolean(), nullable=False),
        _of("budget_approvals", "fiscal_year_id", "fiscal_years"),
        sa.UniqueConstraint(
            "tenant_id",
            "fiscal_year_id",
            "version",
            name="uq_budget_approvals_version",
        ),
    )
    _table(
        "budget_figures",
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("dimension_value_id", sa.Uuid()),
        sa.Column("amount", sa.Numeric(20, 6), nullable=False),
        _of("budget_figures", "approval_id", "budget_approvals"),
        _of("budget_figures", "account_id", "accounts"),
        _of("budget_figures", "dimension_value_id", "accounting_dimension_values"),
        sa.UniqueConstraint(
            "tenant_id", "approval_id", "line", name="uq_budget_figures_line"
        ),
    )


def downgrade() -> None:
    op.drop_table("budget_figures", schema=_SCHEMA)
    op.drop_table("budget_approvals", schema=_SCHEMA)
    op.drop_column("budgets", "removed", schema=_SCHEMA)

"""Budgets by year, account and department.

Revision ID: ac_0014_budgets
Revises: ac_0013_statement_layouts
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0014_budgets"
down_revision = "ac_0013_statement_layouts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_WHERE = f"{_SCHEMA}.budgets"


def _column(name: str, kind: sa.types.TypeEngine, **more: object) -> sa.Column:
    return sa.Column(name, kind, nullable=False, **more)


def _of(column: str, parent: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{parent}.tenant_id", f"{_SCHEMA}.{parent}.id"],
        name=f"fk_budgets_{column}",
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    op.create_table(
        "budgets",
        _column("id", sa.Uuid()),
        _column("tenant_id", sa.Uuid()),
        _column("fiscal_year_id", sa.Uuid()),
        _column("account_id", sa.Uuid()),
        sa.Column("dimension_value_id", sa.Uuid()),
        _column("amount", sa.Numeric(20, 6)),
        *(
            _column(at, sa.DateTime(timezone=True), server_default=sa.text("now()"))
            for at in ("created_at", "updated_at")
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_budgets_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_budgets_tenant",
            ondelete="CASCADE",
        ),
        _of("fiscal_year_id", "fiscal_years"),
        _of("account_id", "accounts"),
        _of("dimension_value_id", "accounting_dimension_values"),
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY budgets_tenant_isolation ON {_WHERE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_WHERE} TO app_user")


def downgrade() -> None:
    op.drop_table("budgets", schema=_SCHEMA)

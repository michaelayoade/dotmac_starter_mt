"""Who signed a closed month's reports, and files of a month replaced.

Revision ID: ac_0018_month_signatures
Revises: ac_0017_month_left_open
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0018_month_signatures"
down_revision = "ac_0017_month_left_open"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"


def _moment(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False)


def _of_a_month(table: str, *columns: sa.Column) -> None:
    where = f"{_SCHEMA}.{table}"
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("period_id", sa.Uuid(), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "period_id"],
            [f"{_SCHEMA}.fiscal_periods.tenant_id", f"{_SCHEMA}.fiscal_periods.id"],
            ondelete="RESTRICT",
            name=f"fk_{table}_period",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{table}_period", table, ["tenant_id", "period_id"], schema=_SCHEMA
    )
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    # added and never changed
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def upgrade() -> None:
    _of_a_month(
        "month_signatures",
        sa.Column("signed_by_id", sa.Uuid(), nullable=False),
        _moment("signed_at"),
        sa.Column("files", sa.JSON(), nullable=False),
    )
    _of_a_month(
        "month_file_replacements",
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("by_file_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("replaced_by_id", sa.Uuid(), nullable=False),
        _moment("replaced_at"),
    )


def downgrade() -> None:
    op.drop_table("month_file_replacements", schema=_SCHEMA)
    op.drop_table("month_signatures", schema=_SCHEMA)

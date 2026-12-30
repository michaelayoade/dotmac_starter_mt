"""Foreign payments booked without naming the document they pay off.

Revision ID: ac_0011_unsettled_payments
Revises: ac_0010_money_checks
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ac_0011_unsettled_payments"
down_revision = "ac_0010_money_checks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_accounting"
_NAME = "unsettled_payments"


def _column(name: str, kind: sa.types.TypeEngine, **more: object) -> sa.Column:
    return sa.Column(name, kind, nullable=False, **more)


def upgrade() -> None:
    op.create_table(
        _NAME,
        _column("id", sa.Uuid()),
        _column("tenant_id", sa.Uuid()),
        _column("journal_id", sa.Uuid()),
        _column("day", sa.Date()),
        _column("amount", sa.Numeric(20, 6)),
        *(
            _column(at, sa.DateTime(timezone=True), server_default=sa.text("now()"))
            for at in ("created_at", "updated_at")
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_NAME}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_NAME}_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "journal_id"],
            [f"{_SCHEMA}.journal_entries.tenant_id", f"{_SCHEMA}.journal_entries.id"],
            name=f"fk_{_NAME}_journal_id",
            ondelete="RESTRICT",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_NAME}"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_NAME}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_NAME, schema=_SCHEMA)

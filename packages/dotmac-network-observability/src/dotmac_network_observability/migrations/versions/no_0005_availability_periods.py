"""What was measured, and by that what was not.

One new table; going back drops it.

Revision ID: no_0005_availability_periods
Revises: no_0004_alarm_telling
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "no_0005_availability_periods"
down_revision = "no_0004_alarm_telling"
branch_labels = None
depends_on = None

_SCHEMA = "mod_netobs"
_TABLE = "availability_periods"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_netobs_period_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_netobs_period_tenant_id_id"),
        sa.Column("subject_ref", sa.String(200), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("from_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("until_at", sa.DateTime(timezone=True), nullable=False),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_netobs_periods_subject",
        _TABLE,
        ["tenant_id", "subject_ref", "from_at"],
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

"""ONTs the OLTs see and have not registered.

Revision ID: pn_0004_found_onts
Revises: pn_0003_device_came_from
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pn_0004_found_onts"
down_revision = "pn_0003_device_came_from"
branch_labels = None
depends_on = None
_SCHEMA = "mod_pon"


def upgrade() -> None:
    op.create_table(
        "found_onts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_pon_found_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pon_found_onts_tenant_id_id"),
        sa.Column("olt_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "olt_id"],
            [f"{_SCHEMA}.olts.tenant_id", f"{_SCHEMA}.olts.id"],
            name="fk_pon_found_olt",
            ondelete="CASCADE",
        ),
        sa.Column("serial_number", sa.String(160), nullable=False),
        sa.Column("port", sa.String(40), nullable=False),
        sa.Column("maker", sa.String(120), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.UniqueConstraint("tenant_id", "serial_number", name="uq_pon_found_serial"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.found_onts"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY found_onts_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def downgrade() -> None:
    op.drop_table("found_onts", schema=_SCHEMA)

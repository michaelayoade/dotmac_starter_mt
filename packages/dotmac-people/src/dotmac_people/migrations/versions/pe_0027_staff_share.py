"""What another application may read of the staff.

Revision ID: pe_0027_staff_share
Revises: pe_0026_did_not_start
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.resource_api import stamping_trigger_ddl

from alembic import op

revision = "pe_0027_staff_share"
down_revision = "pe_0026_did_not_start"
branch_labels = None
depends_on = None

_S = "mod_people"


def upgrade() -> None:
    op.create_table(
        "staff_shares",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("standing", sa.String(12), nullable=False),
        sa.Column("period", sa.Date(), nullable=True),
        sa.Column("last_day", sa.Date(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_staff_shares_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_staff_shares_id"),
        schema=_S,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_S}.staff_shares ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_S}.staff_shares FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY staff_shares_tenant_isolation ON {_S}.staff_shares "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {_S}.staff_shares TO app_user")
    for statement in stamping_trigger_ddl("staff_shares", schema=_S):
        op.execute(statement)


def downgrade() -> None:
    op.drop_table("staff_shares", schema=_S)

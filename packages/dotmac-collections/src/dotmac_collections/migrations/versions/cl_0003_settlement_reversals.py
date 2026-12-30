"""A settlement receipt whose money was taken back no longer counts (D-154).

Revision ID: cl_0003_settlement_reversals
Revises: cl_0002_collection_holds
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cl_0003_settlement_reversals"
down_revision = "cl_0002_collection_holds"
branch_labels = None
depends_on = None

MODULE_CODE = "collections"
TENANT_TABLES = ("payment_arrangement_settlement_reversals",)
PLATFORM_TABLES = ("platform_payment_arrangement_settlement_reversals",)
_SCHEMA = "mod_coll"


def _facts() -> list[sa.Column[object]]:
    return [
        sa.Column("receipt_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_ref", sa.String(255), nullable=False),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    ]


def upgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    if ModulePlane.TENANT in planes:
        table = TENANT_TABLES[0]
        op.create_table(
            table,
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("tenant_id", sa.Uuid(), nullable=False),
            *_facts(),
            sa.ForeignKeyConstraint(
                ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
            ),
            sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
            sa.UniqueConstraint("tenant_id", "receipt_id", name=f"uq_{table}_receipt"),
            schema=_SCHEMA,
        )
        op.execute(f"ALTER TABLE mod_coll.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_coll.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_coll.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(f"REVOKE ALL ON mod_coll.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON mod_coll.{table} FROM platform_api;")
        op.execute(f"GRANT SELECT, INSERT ON mod_coll.{table} TO app_user;")
    if ModulePlane.PLATFORM in planes:
        table = PLATFORM_TABLES[0]
        op.create_table(
            table,
            sa.Column("id", sa.Uuid(), primary_key=True),
            *_facts(),
            sa.UniqueConstraint("receipt_id", name=f"uq_{table}_receipt"),
            schema=_SCHEMA,
        )
        op.execute(f"REVOKE ALL ON mod_coll.{table} FROM PUBLIC;")
        op.execute(f"REVOKE ALL ON mod_coll.{table} FROM app_user;")
        op.execute(f"GRANT SELECT, INSERT ON mod_coll.{table} TO platform_api;")
    for table in (
        *(TENANT_TABLES if ModulePlane.TENANT in planes else ()),
        *(PLATFORM_TABLES if ModulePlane.PLATFORM in planes else ()),
    ):
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE "
            f"ON mod_coll.{table} FOR EACH ROW "
            "EXECUTE FUNCTION mod_coll.refuse_fact_mutation();"
        )


def downgrade() -> None:
    planes = selected_module_planes(MODULE_CODE)
    if ModulePlane.PLATFORM in planes:
        op.drop_table(PLATFORM_TABLES[0], schema=_SCHEMA)
    if ModulePlane.TENANT in planes:
        op.drop_table(TENANT_TABLES[0], schema=_SCHEMA)

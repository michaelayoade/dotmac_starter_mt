"""Splitter ports, and places on the map.

Revision ID: fp_0002_splitter_ports
Revises: fp_0001_fiber_plant
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0002_splitter_ports"
down_revision = "fp_0001_fiber_plant"
branch_labels = None
depends_on = None
_SCHEMA = "mod_fiber"
_TABLE = "mod_fiber.splitter_ports"


def upgrade() -> None:
    op.add_column("structures", sa.Column("position", sa.String(40)), schema=_SCHEMA)
    op.add_column("cables", sa.Column("route_path", sa.Text()), schema=_SCHEMA)
    op.create_table(
        "splitter_ports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("structure_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(8), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_fiber_splitter_ports_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "structure_id"],
            ["mod_fiber.structures.tenant_id", "mod_fiber.structures.id"],
            name="fk_fiber_splitter_ports_structure",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_fiber_splitter_ports_id"),
        sa.UniqueConstraint(
            "tenant_id",
            "structure_id",
            "role",
            "number",
            name="uq_fiber_splitter_port_place",
        ),
        sa.CheckConstraint(
            "role IN ('input', 'output') AND number > 0",
            name="ck_fiber_splitter_port_shape",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_fiber_splitter_one_input",
        "splitter_ports",
        ["tenant_id", "structure_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("role = 'input'"),
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY fiber_splitter_ports_tenant_isolation ON {_TABLE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO {role}")


def downgrade() -> None:
    op.drop_table("splitter_ports", schema=_SCHEMA)
    op.drop_column("cables", "route_path", schema=_SCHEMA)
    op.drop_column("structures", "position", schema=_SCHEMA)

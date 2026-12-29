"""Coverage areas with a border, checks of a place, building requests.

Revision ID: qu_0002_coverage
Revises: qu_0001_qualification_evidence
"""

import sqlalchemy as sa

from alembic import op

revision = "qu_0002_coverage"
down_revision = "qu_0001_qualification_evidence"
branch_labels = None
depends_on = None

_SCHEMA = "mod_qual"
#: What the application may do; a check is never changed or removed.
_GRANTS = {
    "coverage_areas": "SELECT, INSERT, UPDATE",
    "coverage_checks": "SELECT, INSERT",
    "building_requests": "SELECT, INSERT, UPDATE",
}


def upgrade() -> None:
    op.create_table(
        "coverage_areas",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_coverage_areas_tenant_id_id"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("code", sa.String(60), nullable=True),
        sa.Column("zone", sa.String(60), nullable=True),
        sa.Column("border", sa.JSON(), nullable=False),
        sa.Column("serviceable", sa.Boolean(), nullable=False),
        sa.Column("network", sa.String(32), nullable=False),
        sa.Column("expected_installation", sa.String(160), nullable=True),
        sa.Column("technologies", sa.String(500), nullable=True),
        sa.Column("has_room", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("max_km", sa.Numeric(9, 3), nullable=True),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("tenant_id", "code", name="uq_coverage_areas_tenant_code"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_coverage_areas_active_name",
        "coverage_areas",
        ["tenant_id", "name"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("is_active"),
    )
    op.create_table(
        "coverage_checks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_coverage_checks_tenant_id_id"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=False),
        sa.Column("technology", sa.String(80), nullable=True),
        sa.Column("area_id", sa.Uuid(), nullable=True),
        sa.Column("answer", sa.String(32), nullable=False),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column("expected_installation", sa.String(160), nullable=True),
        sa.Column("address_id", sa.Uuid(), nullable=True),
        sa.Column("fibre_distance_m", sa.Integer(), nullable=True),
        sa.Column("fibre_reachable", sa.Boolean(), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "area_id"],
            ["mod_qual.coverage_areas.tenant_id", "mod_qual.coverage_areas.id"],
            ondelete="RESTRICT",
            name="fk_coverage_checks_area",
        ),
        schema=_SCHEMA,
    )
    op.create_table(
        "building_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_building_requests_tenant_id_id"
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("check_id", sa.Uuid(), nullable=True),
        sa.Column("area_id", sa.Uuid(), nullable=True),
        sa.Column("address_id", sa.Uuid(), nullable=True),
        sa.Column("asked_by", sa.String(200), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False, server_default="asked"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "area_id"],
            ["mod_qual.coverage_areas.tenant_id", "mod_qual.coverage_areas.id"],
            ondelete="RESTRICT",
            name="fk_building_requests_area",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "check_id"],
            ["mod_qual.coverage_checks.tenant_id", "mod_qual.coverage_checks.id"],
            ondelete="RESTRICT",
            name="fk_building_requests_check",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_building_requests_open",
        "building_requests",
        ["tenant_id", "area_id", "address_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status IN ('asked', 'approved')"),
    )
    for table, grants in _GRANTS.items():
        op.execute(f"ALTER TABLE mod_qual.{table} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE mod_qual.{table} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON mod_qual.{table} "
            "USING (tenant_id = public.app_current_tenant_id()) "
            "WITH CHECK (tenant_id = public.app_current_tenant_id());"
        )
        op.execute(f"GRANT {grants} ON mod_qual.{table} TO app_user;")


def downgrade() -> None:
    for table in reversed(tuple(_GRANTS)):
        op.drop_table(table, schema=_SCHEMA)

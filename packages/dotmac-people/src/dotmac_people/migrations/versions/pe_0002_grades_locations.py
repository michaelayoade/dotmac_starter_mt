"""Add tenant grades and work locations, and let an employee point to one of each.

Revision ID: pe_0002_grades_locations
Revises: pe_0001_people_directory
Create Date: 2026-12-19

Two new tenant tables, ``grades`` and ``locations``, each with forced row-level
security and the module's tenant policy.  ``app_user`` receives SELECT, INSERT
and UPDATE only: neither table can be deleted from by the request role.
No PUBLIC grant is made and no function is created.

``employees`` gains two nullable columns, ``grade_id`` and ``location_id``.  Each
is a composite ``(tenant_id, ...)`` foreign key, so an employee can only point
to a grade or location of the same tenant, and the database proves it
independently of row-level security.  Both columns start empty, so existing
rows are unchanged and PostgreSQL does not rewrite the table.

No pay amount is stored here.  Payroll owns the minimum and maximum salary of a
grade, keyed by the grade's id.

Every CHECK is written so that it cannot evaluate to NULL (PostgreSQL accepts a
row whose CHECK is unknown).
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from alembic import op

revision = "pe_0002_grades_locations"
down_revision = "pe_0001_people_directory"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"

_CODE_NAME_CHECKS = (
    "length(code) > 0 AND code = trim(code)",
    "length(name) > 0 AND name = trim(name)",
)


def _timestamps() -> list[sa.Column[Any]]:
    return [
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
    ]


def _secure(table: str) -> None:
    op.execute(f"ALTER TABLE mod_people.{table} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE mod_people.{table} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON mod_people.{table} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    # Start from nothing so "no DELETE" holds even where the database has
    # default privileges for every schema.
    op.execute(f"REVOKE ALL ON mod_people.{table} FROM PUBLIC, app_user, platform_api;")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON mod_people.{table} TO app_user;")


def upgrade() -> None:
    bind = op.get_bind()
    previous = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))

    op.create_table(
        "grades",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("rank", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_grades_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_grades_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_grades_tenant_code"),
        sa.CheckConstraint(_CODE_NAME_CHECKS[0], name="ck_grades_code_trimmed"),
        sa.CheckConstraint(_CODE_NAME_CHECKS[1], name="ck_grades_name_trimmed"),
        schema=_SCHEMA,
    )

    op.create_table(
        "locations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=True),
        sa.Column("address_line_1", sa.String(255), nullable=True),
        sa.Column("address_line_2", sa.String(255), nullable=True),
        sa.Column("city", sa.String(100), nullable=True),
        sa.Column("region", sa.String(100), nullable=True),
        sa.Column("postal_code", sa.String(20), nullable=True),
        sa.Column("country_code", sa.String(2), nullable=True),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("boundary_kind", sa.String(16), nullable=True),
        sa.Column("boundary_radius_m", sa.Integer(), nullable=True),
        sa.Column("boundary_points", sa.JSON(none_as_null=True), nullable=True),
        sa.Column(
            "boundary_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_locations_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_locations_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_locations_tenant_code"),
        sa.CheckConstraint(_CODE_NAME_CHECKS[0], name="ck_locations_code_trimmed"),
        sa.CheckConstraint(_CODE_NAME_CHECKS[1], name="ck_locations_name_trimmed"),
        sa.CheckConstraint(
            "kind IS NULL OR kind IN "
            "('HEAD_OFFICE', 'BRANCH', 'WAREHOUSE', 'PLANT', 'REMOTE')",
            name="ck_locations_kind",
        ),
        sa.CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'",
            name="ck_locations_country_code",
        ),
        sa.CheckConstraint(
            "(latitude IS NULL AND longitude IS NULL) OR "
            "(latitude IS NOT NULL AND longitude IS NOT NULL "
            "AND latitude >= -90 AND latitude <= 90 "
            "AND longitude >= -180 AND longitude <= 180)",
            name="ck_locations_position",
        ),
        sa.CheckConstraint(
            "boundary_kind IS NULL OR boundary_kind IN ('circle', 'polygon')",
            name="ck_locations_boundary_kind",
        ),
        sa.CheckConstraint(
            "(boundary_kind IS NULL AND boundary_radius_m IS NULL "
            "AND boundary_points IS NULL) OR "
            "(boundary_kind IS NOT NULL AND boundary_kind = 'circle' "
            "AND latitude IS NOT NULL AND longitude IS NOT NULL "
            "AND boundary_radius_m IS NOT NULL AND boundary_radius_m > 0 "
            "AND boundary_points IS NULL) OR "
            "(boundary_kind IS NOT NULL AND boundary_kind = 'polygon' "
            "AND boundary_radius_m IS NULL AND boundary_points IS NOT NULL)",
            name="ck_locations_boundary_shape",
        ),
        # A polygon needs a JSON array of at least three points.  The CASE
        # keeps json_array_length away from a scalar (which would raise) and
        # never yields NULL.
        sa.CheckConstraint(
            "CASE WHEN boundary_kind IS NOT NULL AND boundary_kind = 'polygon' "
            "THEN (CASE WHEN boundary_points IS NOT NULL "
            "AND json_typeof(boundary_points) = 'array' "
            "THEN json_array_length(boundary_points) >= 3 ELSE false END) "
            "ELSE true END",
            name="ck_locations_polygon_points",
        ),
        sa.CheckConstraint(
            "NOT boundary_enabled OR boundary_kind IS NOT NULL",
            name="ck_locations_boundary_enabled",
        ),
        schema=_SCHEMA,
    )

    op.add_column(
        "employees", sa.Column("grade_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.add_column(
        "employees", sa.Column("location_id", sa.Uuid(), nullable=True), schema=_SCHEMA
    )
    op.create_foreign_key(
        "fk_employees_tenant_grade",
        "employees",
        "grades",
        ["tenant_id", "grade_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_employees_tenant_location",
        "employees",
        "locations",
        ["tenant_id", "location_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_employees_tenant_grade",
        "employees",
        ["tenant_id", "grade_id"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_employees_tenant_location",
        "employees",
        ["tenant_id", "location_id"],
        schema=_SCHEMA,
    )

    _secure("grades")
    _secure("locations")

    # Restore explicitly so later migration owners inherit no timeout change.
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous},
    )


def downgrade() -> None:
    bind = op.get_bind()
    previous_lock = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('lock_timeout')"))
    )
    previous_rls = str(
        bind.scalar(sa.text("SELECT pg_catalog.current_setting('row_security')"))
    )
    bind.execute(sa.text("SELECT pg_catalog.set_config('lock_timeout', '5s', true)"))
    # FORCE RLS filters a table owner without BYPASSRLS to zero rows when the
    # tenant setting is unset, which would make the probes below read "empty".
    # With row_security off PostgreSQL errors instead of filtering, so the
    # probes fail closed.
    bind.execute(sa.text("SELECT pg_catalog.set_config('row_security', 'off', true)"))
    op.execute(
        "LOCK TABLE mod_people.employees, mod_people.grades, mod_people.locations "
        "IN ACCESS EXCLUSIVE MODE"
    )
    for table, probe in (
        ("grades", "SELECT EXISTS (SELECT 1 FROM mod_people.grades)"),
        ("locations", "SELECT EXISTS (SELECT 1 FROM mod_people.locations)"),
        (
            "employees.grade_id/location_id",
            "SELECT EXISTS (SELECT 1 FROM mod_people.employees "
            "WHERE grade_id IS NOT NULL OR location_id IS NOT NULL)",
        ),
    ):
        if bind.scalar(sa.text(probe)):
            raise RuntimeError(f"cannot downgrade pe_0002: {table} holds data")

    op.drop_index("ix_employees_tenant_location", "employees", schema=_SCHEMA)
    op.drop_index("ix_employees_tenant_grade", "employees", schema=_SCHEMA)
    op.drop_constraint(
        "fk_employees_tenant_location", "employees", schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_constraint(
        "fk_employees_tenant_grade", "employees", schema=_SCHEMA, type_="foreignkey"
    )
    op.drop_column("employees", "location_id", schema=_SCHEMA)
    op.drop_column("employees", "grade_id", schema=_SCHEMA)
    op.drop_table("locations", schema=_SCHEMA)
    op.drop_table("grades", schema=_SCHEMA)

    bind.execute(
        sa.text("SELECT pg_catalog.set_config('row_security', :previous, true)"),
        {"previous": previous_rls},
    )
    bind.execute(
        sa.text("SELECT pg_catalog.set_config('lock_timeout', :previous, true)"),
        {"previous": previous_lock},
    )

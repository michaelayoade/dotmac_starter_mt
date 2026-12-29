"""Design versions, fibre tests, and the design a plant change was built to.

Revision ID: fp_0008_designs_tests
Revises: fp_0007_port_use
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "fp_0008_designs_tests"
down_revision = "fp_0007_port_use"
branch_labels = None
depends_on = None
_SCHEMA = "mod_fiber"


def _table(name: str, short: str, *columns: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_fiber_{short}_tenant",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_fiber_{short}_tenant_id_id"),
        *columns,
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    for role in ("app_user", "platform_api"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO {role}")


def upgrade() -> None:
    _table(
        "designs",
        "designs",
        sa.Column("code", sa.String(80), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("for_ref", sa.String(200), nullable=False),
        sa.Column("summary", sa.String(2000)),
        sa.Column("route_path", sa.Text()),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("drawn_by_ref", sa.String(200), nullable=False),
        sa.Column("issued_by_ref", sa.String(200)),
        sa.Column("issued_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "tenant_id", "code", "version", name="uq_fiber_design_version"
        ),
    )
    _table(
        "fibre_tests",
        "tests",
        sa.Column("end_id", sa.Uuid(), nullable=False),
        sa.Column("job_ref", sa.String(200), nullable=False),
        sa.Column("wavelength_nm", sa.Integer()),
        sa.Column("power_dbm", sa.Numeric(18, 6)),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column("tested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tested_by_ref", sa.String(200), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "end_id"],
            [f"{_SCHEMA}.terminations.tenant_id", f"{_SCHEMA}.terminations.id"],
            name="fk_fiber_tests_end",
            ondelete="RESTRICT",
        ),
    )
    op.add_column("changes", sa.Column("design_id", sa.Uuid()), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_fiber_changes_design",
        "changes",
        "designs",
        ["tenant_id", "design_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("changes", "design_id", schema=_SCHEMA)
    op.drop_table("fibre_tests", schema=_SCHEMA)
    op.drop_table("designs", schema=_SCHEMA)

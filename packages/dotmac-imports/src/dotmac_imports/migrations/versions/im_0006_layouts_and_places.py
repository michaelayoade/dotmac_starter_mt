"""Saved column layouts, and each row's own sheet and row.

Revision ID: im_0006_layouts_and_places
Revises: im_0005_file_choices
Create Date: 2026-12-26

A file joined from records and their lines keeps where each row stood, so a
refusal names that sheet and row. Existing runs keep their rows untouched.
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "im_0006_layouts_and_places"
down_revision = "im_0005_file_choices"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tenant_settings.v1",
    "tenant_audit_log.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_S = "mod_imports"


def _record(name: str, *parts: Any) -> None:
    op.create_table(
        name,
        *parts,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{name}_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        schema=_S,
    )
    where = f"{_S}.{name}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)

    _record(
        "import_layouts",
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("import_kind", sa.String(60), nullable=False),
        sa.Column("date_order", sa.String(3), nullable=False, server_default="iso"),
        sa.Column("decimal_sign", sa.String(5), nullable=False, server_default="point"),
        sa.Column("skip_rows", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "date_order IN ('iso', 'dmy', 'mdy')",
            name="ck_import_layouts_date_order",
        ),
        sa.CheckConstraint(
            "decimal_sign IN ('point', 'comma')",
            name="ck_import_layouts_decimal_sign",
        ),
        sa.CheckConstraint("skip_rows >= 0", name="ck_import_layouts_skip_rows"),
        sa.UniqueConstraint(
            "tenant_id", "import_kind", "name", name="uq_import_layouts_name"
        ),
    )
    _record(
        "import_layout_columns",
        sa.Column("layout", sa.Uuid(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("field", sa.String(120), nullable=False),
        sa.Column("heading", sa.String(200), nullable=False),
    )
    op.create_foreign_key(
        "fk_import_layout_columns_layout",
        "import_layout_columns",
        "import_layouts",
        ["tenant_id", "layout"],
        ["tenant_id", "id"],
        source_schema=_S,
        referent_schema=_S,
        ondelete="CASCADE",
    )
    op.add_column(
        "import_runs",
        sa.Column("row_places", postgresql.JSONB(), nullable=True),
        schema=_S,
    )
    for column in (
        sa.Column("source_part", sa.String(120), nullable=True),
        sa.Column("source_part_row", sa.Integer(), nullable=True),
    ):
        op.add_column("import_run_rows", column, schema=_S)


def downgrade() -> None:
    """Saved layouts are preferences and go with their tables; a run's places
    only word its refusals."""
    op.drop_column("import_run_rows", "source_part_row", schema=_S)
    op.drop_column("import_run_rows", "source_part", schema=_S)
    op.drop_column("import_runs", "row_places", schema=_S)
    op.drop_table("import_layout_columns", schema=_S)
    op.drop_table("import_layouts", schema=_S)

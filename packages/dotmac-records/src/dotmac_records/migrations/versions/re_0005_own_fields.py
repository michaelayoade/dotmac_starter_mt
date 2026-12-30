"""The fields and pick lists an organisation makes itself.

Revision ID: re_0005_own_fields
Revises: re_0004_comments
Create Date: 2026-12-27
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "re_0005_own_fields"
down_revision = "re_0004_comments"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_records"


def _table(name: str, *columns: Any, grants: str) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
        *columns,
        schema=_SCHEMA,
    )
    op.create_index(f"ix_{name}_tenant_id", name, ["tenant_id"], schema=_SCHEMA)
    table = f"{_SCHEMA}.{name}"
    own = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {table} "
        f"USING ({own}) WITH CHECK ({own});"
    )
    op.execute(f"GRANT {grants} ON {table} TO app_user;")


def _to(table: str, column: str, name: str) -> Any:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{table}.tenant_id", f"{_SCHEMA}.{table}.id"],
        name=name,
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _table(
        "pick_lists",
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.UniqueConstraint("tenant_id", "name", name="uq_pick_lists_name"),
        _to("pick_lists", "parent_id", "fk_pick_lists_parent"),
        grants="SELECT, INSERT, UPDATE",
    )
    # A value is deleted only while nothing holds it: the database refuses else.
    _table(
        "pick_values",
        sa.Column("list_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("former_names", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("shown_id", sa.String(36), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        _to("pick_values", "parent_id", "fk_pick_values_parent"),
        sa.UniqueConstraint("tenant_id", "list_id", "name", name="uq_pick_values_name"),
        _to("pick_lists", "list_id", "fk_pick_values_list"),
        grants="SELECT, INSERT, UPDATE, DELETE",
    )
    _table(
        "record_fields",
        sa.Column("record_type", sa.String(120), nullable=False),
        sa.Column("name", sa.String(60), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("list_id", sa.Uuid(), nullable=True),
        sa.Column("required", sa.Boolean(), nullable=False),
        sa.Column("private", sa.Boolean(), nullable=False),
        sa.Column("section", sa.String(80), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("audiences", sa.String(120), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "record_type", "name", name="uq_record_fields_name"
        ),
        _to("pick_lists", "list_id", "fk_record_fields_list"),
        grants="SELECT, INSERT, UPDATE",
    )
    # An emptied field is no row.
    _table(
        "record_field_values",
        sa.Column("field_id", sa.Uuid(), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("value_text", sa.String(1000), nullable=True),
        sa.Column("value_number", sa.Numeric(20, 4), nullable=True),
        sa.Column("value_date", sa.Date(), nullable=True),
        sa.Column("value_bool", sa.Boolean(), nullable=True),
        sa.Column("value_id", sa.Uuid(), nullable=True),
        sa.UniqueConstraint(
            "tenant_id", "field_id", "record_id", name="uq_record_field_values_one"
        ),
        _to("record_fields", "field_id", "fk_record_field_values_field"),
        _to("pick_values", "value_id", "fk_record_field_values_value"),
        sa.CheckConstraint(
            "(CASE WHEN value_text IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_number IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_date IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_bool IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_id IS NULL THEN 0 ELSE 1 END) = 1",
            name="ck_record_field_values_one_kind",
        ),
        grants="SELECT, INSERT, UPDATE, DELETE",
    )
    op.create_index(
        "ix_record_field_values_choice",
        "record_field_values",
        ["tenant_id", "field_id", "value_id"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_record_field_values_record",
        "record_field_values",
        ["tenant_id", "record_id"],
        schema=_SCHEMA,
    )


def downgrade() -> None:
    for name in ("record_field_values", "record_fields", "pick_values", "pick_lists"):
        op.drop_table(name, schema=_SCHEMA)

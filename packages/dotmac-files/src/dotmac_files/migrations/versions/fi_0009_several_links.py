"""One file may belong to several records, and a replaced file is kept.

The one-link-per-file index goes: a file now has at most one current link per
record. A link may carry the record's own name for the file and who attached
it, and a replaced one is marked superseded while it keeps holding its file.

Revision ID: fi_0009_several_links
Revises: fi_0008_record_files
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "fi_0009_several_links"
down_revision = "fi_0008_record_files"
branch_labels = None
depends_on = None

MODULE_CODE = "files"
_SCHEMA = "mod_files"
_CURRENT = "released_at IS NULL AND superseded_at IS NULL"
_HELD = "released_at IS NULL"

# table, old unique index, new unique index, held index, leading columns, roles
_TENANT = (
    "file_links",
    "uq_file_links_active_file",
    "uq_file_links_current_record",
    "ix_file_links_held",
    ["tenant_id", "file_id"],
    ("app_user", "platform_api"),
)
_PLATFORM = (
    "platform_file_links",
    "uq_platform_file_links_active_file",
    "uq_platform_file_links_current_record",
    "ix_platform_file_links_held",
    ["file_id"],
    ("platform_api", "app_admin"),
)


def _columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("linked_by", sa.Uuid(), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replaces_link_id", sa.Uuid(), nullable=True),
    ]


def _planes() -> list[tuple[Any, ...]]:
    chosen = [_TENANT]
    if ModulePlane.PLATFORM in selected_module_planes(MODULE_CODE):
        chosen.append(_PLATFORM)
    return chosen


def upgrade() -> None:
    for table, old, new, held, leading, roles in _planes():
        for column in _columns():
            op.add_column(table, column, schema=_SCHEMA)
        op.drop_index(old, table_name=table, schema=_SCHEMA)
        op.create_index(
            new,
            table,
            [*leading, "record_type", "record_id"],
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text(_CURRENT),
        )
        op.create_index(
            held, table, leading, schema=_SCHEMA, postgresql_where=sa.text(_HELD)
        )
        for role in roles:
            op.execute(f"GRANT UPDATE (superseded_at) ON {_SCHEMA}.{table} TO {role};")


def downgrade() -> None:
    planes = _planes()
    # The older shape knows one link per file and no earlier versions.
    for table, *_ in planes:
        op.execute(
            f"""
            DO $guard$
            BEGIN
                IF EXISTS (SELECT 1 FROM {_SCHEMA}.{table}
                            WHERE released_at IS NULL
                            GROUP BY file_id HAVING count(*) > 1)
                   OR EXISTS (SELECT 1 FROM {_SCHEMA}.{table}
                               WHERE released_at IS NULL
                                 AND superseded_at IS NOT NULL)
                THEN
                    RAISE EXCEPTION
                        'refusing to downgrade: shared or replaced files exist'
                        USING ERRCODE = 'feature_not_supported';
                END IF;
            END
            $guard$;
            """
        )
    for table, old, new, held, leading, _ in planes:
        op.drop_index(held, table_name=table, schema=_SCHEMA)
        op.drop_index(new, table_name=table, schema=_SCHEMA)
        op.create_index(
            old,
            table,
            leading,
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text(_HELD),
        )
        for column in reversed(_columns()):
            op.drop_column(table, column.name, schema=_SCHEMA)

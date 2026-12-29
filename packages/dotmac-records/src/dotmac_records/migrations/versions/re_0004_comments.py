"""Comments on any record, and the earlier texts of changed ones.

Revision ID: re_0004_comments
Revises: re_0003_hold_guard
Create Date: 2026-12-26
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "re_0004_comments"
down_revision = "re_0003_hold_guard"
branch_labels = None

REQUIRES = ("tenant_scope_catalog.v1", "module_database_roles.v1")
depends_on = resolve_depends_on(REQUIRES)


def _identity(name: str) -> tuple[Any, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{name}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{name}_tenant_id_id"),
    )


def _guard(name: str, grants: str) -> None:
    table = f"mod_records.{name}"
    own = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {name}_tenant_isolation ON {table} "
        f"USING ({own}) WITH CHECK ({own});"
    )
    op.execute(f"GRANT {grants} ON {table} TO app_user;")


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.create_table(
        "record_comments",
        *_identity("record_comments"),
        sa.Column("record_type", sa.String(120), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("shown_to", sa.String(120), nullable=False),
        sa.Column("written_by", sa.Uuid(), nullable=False),
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        schema="mod_records",
    )
    op.create_index(
        "ix_record_comments_tenant_id",
        "record_comments",
        ["tenant_id"],
        schema="mod_records",
    )
    op.create_index(
        "ix_record_comments_record",
        "record_comments",
        ["tenant_id", "record_type", "record_id"],
        schema="mod_records",
    )
    op.create_table(
        "record_comment_revisions",
        *_identity("record_comment_revisions"),
        sa.Column("comment_id", sa.Uuid(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("replaced_by", sa.Uuid(), nullable=False),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "comment_id"],
            [
                "mod_records.record_comments.tenant_id",
                "mod_records.record_comments.id",
            ],
            name="fk_record_comment_revisions_comment",
        ),
        schema="mod_records",
    )
    op.create_index(
        "ix_record_comment_revisions_tenant_id",
        "record_comment_revisions",
        ["tenant_id"],
        schema="mod_records",
    )
    # A comment is marked removed; both go only with their record, removed for
    # good from the recycle bin.
    _guard("record_comments", "SELECT, INSERT, UPDATE, DELETE")
    _guard("record_comment_revisions", "SELECT, INSERT, DELETE")


def downgrade() -> None:
    op.drop_table("record_comment_revisions", schema="mod_records")
    op.drop_table("record_comments", schema="mod_records")

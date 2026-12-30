"""Who was mentioned on which record.

ADDS ONLY.

Revision ID: re_0006_mentions
Revises: re_0005_own_fields
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "re_0006_mentions"
down_revision = "re_0005_own_fields"
branch_labels = None
depends_on = None

_SCHEMA = "mod_records"
_WHERE = f"{_SCHEMA}.record_mentions"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.create_table(
        "record_mentions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("record_type", sa.String(120), nullable=False),
        sa.Column("record_id", sa.Uuid(), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=False),
        sa.Column("mentioned_by", sa.Uuid(), nullable=False),
        sa.Column("mentioned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_record_mentions_tenant",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_record_mentions_person",
        "record_mentions",
        ["tenant_id", "person_id", "seen_at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_record_mentions_record",
        "record_mentions",
        ["tenant_id", "record_type", "record_id"],
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY record_mentions_tenant_isolation ON {_WHERE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_WHERE} TO app_user")


def downgrade() -> None:
    op.drop_table("record_mentions", schema=_SCHEMA)

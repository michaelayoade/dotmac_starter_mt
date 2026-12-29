"""What is measured, written when it happens: `conversation_facts`.

ADDS ONLY.

Revision ID: ib_0011_facts
Revises: ib_0010_saved_steps
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "ib_0011_facts"
down_revision = "ib_0010_saved_steps"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox"
_WHERE = f"{_SCHEMA}.conversation_facts"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.create_table(
        "conversation_facts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("fact", sa.String(16), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("hours", sa.Numeric(12, 2), nullable=True),
        sa.Column("waiting_hours", sa.Numeric(12, 2), nullable=True),
        sa.Column("score", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_conversation_facts_tenant",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_conversation_facts_when",
        "conversation_facts",
        ["tenant_id", "fact", "at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_conversation_facts_of",
        "conversation_facts",
        ["tenant_id", "conversation_id"],
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY conversation_facts_tenant_isolation ON {_WHERE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_WHERE} TO app_user")


def downgrade() -> None:
    op.drop_table("conversation_facts", schema=_SCHEMA)

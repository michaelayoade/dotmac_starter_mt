"""Every change of a conversation's status, as a fact for the measures.

ADDS ONLY. `conversation_moves`: from, to, when, who (empty: nobody did it).
No key to the conversation: the figures stay when the chat is removed.

Revision ID: ib_0008_conversation_moves
Revises: ib_0007_advert_ref
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "ib_0008_conversation_moves"
down_revision = "ib_0007_advert_ref"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox"
_WHERE = f"{_SCHEMA}.conversation_moves"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.create_table(
        "conversation_moves",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(40), nullable=False),
        sa.Column("from_status", sa.String(16), nullable=False),
        sa.Column("to_status", sa.String(16), nullable=False),
        sa.Column("moved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        sa.Column("cause", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(120), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_conversation_moves_tenant",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_conversation_moves_when",
        "conversation_moves",
        ["tenant_id", "moved_at"],
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY conversation_moves_tenant_isolation ON {_WHERE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_WHERE} TO app_user")


def downgrade() -> None:
    op.drop_table("conversation_moves", schema=_SCHEMA)

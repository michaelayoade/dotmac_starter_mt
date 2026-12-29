"""Saved sets of steps on a conversation: a company's own list, empty at start.

ADDS ONLY: `saved_steps`.

Revision ID: ib_0010_saved_steps
Revises: ib_0009_outcome
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "ib_0010_saved_steps"
down_revision = "ib_0009_outcome"
branch_labels = None
depends_on = None

_SCHEMA = "mod_inbox"
_WHERE = f"{_SCHEMA}.saved_steps"


def _moment(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.create_table(
        "saved_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("answer_id", sa.Uuid(), nullable=True),
        sa.Column("labels", sa.String(500), nullable=True),
        sa.Column("priority", sa.String(16), nullable=True),
        sa.Column("team", sa.String(160), nullable=True),
        sa.Column("closing", sa.String(16), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_saved_steps_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "answer_id"],
            [f"{_SCHEMA}.ready_answers.tenant_id", f"{_SCHEMA}.ready_answers.id"],
            name="fk_saved_steps_answer",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_saved_steps_tenant_id_id"),
        schema=_SCHEMA,
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY saved_steps_tenant_isolation ON {_WHERE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_WHERE} TO app_user")


def downgrade() -> None:
    op.drop_table("saved_steps", schema=_SCHEMA)

"""Questions asked of the assistant, with what was sent out.

Revision ID: ao_0004_questions
Revises: ao_0003_ack_attribution
"""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "ao_0004_questions"
down_revision = "ao_0003_ack_attribution"
branch_labels = None
depends_on = None

_SCHEMA = "mod_aiops"
_TABLE = "ai_questions"


def _column(name: str, kind: Any) -> sa.Column[Any]:
    return sa.Column(name, kind, nullable=False)


def _moment(name: str) -> sa.Column[Any]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        _TABLE,
        sa.Column("id", uuid, primary_key=True),
        _column("tenant_id", uuid),
        _column("person_id", uuid),
        _column("use", sa.String(20)),
        _column("status", sa.String(20)),
        _column("record_code", sa.String(120)),
        sa.Column("record_id", uuid, nullable=True),
        _column("question", sa.Text()),
        _column("connection", sa.String(120)),
        _column("sent", postgresql.JSONB()),
        _column("calls", postgresql.JSONB()),
        _column("proposals", postgresql.JSONB()),
        _column("looked_at", postgresql.JSONB()),
        _column("answer", sa.Text()),
        _column("problem", sa.String(60)),
        _column("model", sa.String(120)),
        _column("rounds", sa.Integer()),
        _column("input_tokens", sa.Integer()),
        _column("output_tokens", sa.Integer()),
        _moment("created_at"),
        _moment("updated_at"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_ai_questions_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ai_questions_person",
        _TABLE,
        ["tenant_id", "person_id", "created_at"],
        schema=_SCHEMA,
    )
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_SCHEMA}.{_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {_SCHEMA}.{_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_SCHEMA}.{_TABLE} "
        "TO app_user, app_admin;"
    )


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

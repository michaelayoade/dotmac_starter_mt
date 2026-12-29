"""What is measured, written when it happens: `ticket_facts`.

ADDS ONLY.

Revision ID: tk_0026_facts
Revises: tk_0025_regulator_facts
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites

from alembic import op

revision = "tk_0026_facts"
down_revision = "tk_0025_regulator_facts"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tkt"
_WHERE = f"{_SCHEMA}.ticket_facts"


def upgrade() -> None:
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.create_table(
        "ticket_facts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("ticket_id", sa.Uuid(), nullable=False),
        sa.Column("fact", sa.String(16), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        sa.Column("team_id", sa.Uuid(), nullable=True),
        sa.Column("hours", sa.Numeric(12, 2), nullable=True),
        sa.Column("waiting_hours", sa.Numeric(12, 2), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_ticket_facts_tenant",
        ),
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_facts_when",
        "ticket_facts",
        ["tenant_id", "fact", "at"],
        schema=_SCHEMA,
    )
    op.create_index(
        "ix_ticket_facts_of", "ticket_facts", ["tenant_id", "ticket_id"], schema=_SCHEMA
    )
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {_WHERE} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {_WHERE} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY ticket_facts_tenant_isolation ON {_WHERE} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT ON {_WHERE} TO app_user")


def downgrade() -> None:
    op.drop_table("ticket_facts", schema=_SCHEMA)

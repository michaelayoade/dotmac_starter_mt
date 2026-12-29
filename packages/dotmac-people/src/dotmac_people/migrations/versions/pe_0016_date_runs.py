"""pe_0016_date_runs: the last day whose dated messages were raised, a row a
company, under forced row security.

Revision ID: pe_0016_date_runs
Revises: pe_0014_competencies
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "pe_0016_date_runs"
down_revision = "pe_0014_competencies"
branch_labels = None
depends_on = None

_SCHEMA = "mod_people"
_TABLE = "date_runs"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                stamp,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for stamp in ("created_at", "updated_at")
        ),
        sa.Column("done_on", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", name=f"uq_{_TABLE}_tenant"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name=f"fk_{_TABLE}_tenant",
            ondelete="CASCADE",
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

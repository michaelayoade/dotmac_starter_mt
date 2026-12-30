"""Which resellers see how the leads they brought stand.

Revision ID: rm_0004_sees_leads
Revises: rm_0003_request_answer
"""

import sqlalchemy as sa

from alembic import op

revision = "rm_0004_sees_leads"
down_revision = "rm_0003_request_answer"
branch_labels = None
depends_on = None

_SCHEMA = "mod_reseller"
_TABLE = "reseller_lead_sight"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("sees", sa.String(24), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{_SCHEMA}.reseller_accounts.tenant_id",
                f"{_SCHEMA}.reseller_accounts.id",
            ],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_account",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "account_id", name=f"uq_{_TABLE}_account"),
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
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

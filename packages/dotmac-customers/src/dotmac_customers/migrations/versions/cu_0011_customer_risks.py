"""Which facts put a customer at risk: worked out by a job.

Revision ID: cu_0011_customer_risks
Revises: cu_0010_retention
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0011_customer_risks"
down_revision = "cu_0010_retention"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_risks"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("fact", sa.String(80), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("detail", sa.String(300), nullable=False),
        sa.Column("right_code", sa.String(120), nullable=False),
        sa.Column("since", sa.Date()),
        sa.Column("found_on", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{_SCHEMA}.customer_accounts.tenant_id",
                f"{_SCHEMA}.customer_accounts.id",
            ],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_account_id",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "account_id", "fact", name=f"uq_{_TABLE}_fact"
        ),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

"""A change of name a customer asks for.

Revision ID: cu_0017_name_change
Revises: cu_0015_pays_for
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0017_name_change"
down_revision = "cu_0015_pays_for"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_name_changes"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("new_name", sa.String(200), nullable=False),
        sa.Column("old_name", sa.String(200)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(200)),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            [
                f"{_SCHEMA}.customer_accounts.tenant_id",
                f"{_SCHEMA}.customer_accounts.id",
            ],
            ondelete="RESTRICT",
            name=f"fk_{_TABLE}_customer_id",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_customer_name_changes_open",
        _TABLE,
        ["tenant_id", "customer_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status = 'asked'"),
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

"""Who pays for whom.

Revision ID: cu_0015_pays_for
Revises: cu_0013_legal_public
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0015_pays_for"
down_revision = "cu_0013_legal_public"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_pays_for"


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
        sa.Column("payer_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("payer_name", sa.String(200)),
        sa.Column("payer_word", sa.String(80)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("starts_on", sa.Date()),
        sa.Column("ends_on", sa.Date()),
        sa.Column("agreed_by", sa.String(200)),
        sa.Column("agreed_how", sa.String(200)),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        *(
            sa.ForeignKeyConstraint(
                ["tenant_id", column],
                [
                    f"{_SCHEMA}.customer_accounts.tenant_id",
                    f"{_SCHEMA}.customer_accounts.id",
                ],
                ondelete="RESTRICT",
                name=f"fk_{_TABLE}_{column}",
            )
            for column in ("payer_id", "customer_id")
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.CheckConstraint("payer_id <> customer_id", name=f"ck_{_TABLE}_two"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_customer_pays_for_live",
        _TABLE,
        ["tenant_id", "payer_id", "customer_id"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status <> 'ended'"),
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    # ended, never deleted
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

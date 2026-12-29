"""The payer's list of numbers asked to pay for.

Revision ID: cu_0021_paying_for
Revises: cu_0019_closed_unused
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0021_paying_for"
down_revision = "cu_0019_closed_unused"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_pays_for"
_PAYER = "customer_paying_for"
_ACCOUNTS = "customer_accounts"


def upgrade() -> None:
    _paying_for()
    _rows_of_what_stands()
    where = f"{_SCHEMA}.{_PAYER}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_PAYER}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    # ended, never deleted
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;")


def _rows_of_what_stands() -> None:
    """A payer sees, and can stop, every agreement that stands already."""
    read = (f"{_SCHEMA}.{_TABLE}", f"{_SCHEMA}.{_ACCOUNTS}")
    # the upgrade sets no organisation: without this the owner reads no row
    for table in read:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"INSERT INTO {_SCHEMA}.{_PAYER} "  # noqa: S608 - constants only
        "(id, tenant_id, payer_id, number, payer_word, status, pays_for_id, looked) "
        "SELECT gen_random_uuid(), p.tenant_id, p.payer_id, a.account_number, "
        "p.payer_word, p.status, p.id, true "
        f"FROM {read[0]} p JOIN {read[1]} a "
        "ON a.tenant_id = p.tenant_id AND a.id = p.customer_id "
        "WHERE p.status <> 'ended'"
    )
    for table in read:
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")


def _paying_for() -> None:
    op.create_table(
        _PAYER,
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
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("payer_word", sa.String(80)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("ends_on", sa.Date()),
        sa.Column("pays_for_id", sa.Uuid()),
        sa.Column("looked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_PAYER}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payer_id"],
            [f"{_SCHEMA}.{_ACCOUNTS}.tenant_id", f"{_SCHEMA}.{_ACCOUNTS}.id"],
            ondelete="RESTRICT",
            name=f"fk_{_PAYER}_payer_id",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "pays_for_id"],
            [f"{_SCHEMA}.{_TABLE}.tenant_id", f"{_SCHEMA}.{_TABLE}.id"],
            ondelete="RESTRICT",
            name=f"fk_{_PAYER}_pays_for_id",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_PAYER}_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        "uq_customer_paying_for_live",
        _PAYER,
        ["tenant_id", "payer_id", "number"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status <> 'ended'"),
    )


def downgrade() -> None:
    op.drop_table(_PAYER, schema=_SCHEMA)

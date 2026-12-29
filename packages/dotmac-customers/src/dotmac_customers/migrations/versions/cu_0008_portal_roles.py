"""Who of a company may see what in the portal.

Revision ID: cu_0008_portal_roles
Revises: cu_0007_legal_pages
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0008_portal_roles"
down_revision = "cu_0007_legal_pages"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_portal_roles"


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
        sa.Column("person_party_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(24), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_by", sa.Uuid(), nullable=True),
        sa.Column("ended_why", sa.String(500), nullable=True),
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
            ondelete="RESTRICT",
            name=f"fk_{_TABLE}_account_id",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"uq_{_TABLE}_once",
        _TABLE,
        ["tenant_id", "account_id", "person_party_id", "role"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_person",
        _TABLE,
        ["tenant_id", "person_party_id"],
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
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)

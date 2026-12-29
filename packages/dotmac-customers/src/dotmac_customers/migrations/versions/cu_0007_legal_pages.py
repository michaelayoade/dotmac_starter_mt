"""Legal pages: their versions and who accepted which.

Revision ID: cu_0007_legal_pages
Revises: cu_0006_closed_on
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0007_legal_pages"
down_revision = "cu_0006_closed_on"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_VERSIONS = "customer_legal_versions"
_ACCEPTED = "customer_legal_acceptances"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _record(table: str, *items: sa.schema.SchemaItem) -> None:
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        *items,
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def _key(column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{_SCHEMA}.{target}.tenant_id", f"{_SCHEMA}.{target}.id"],
        ondelete="RESTRICT",
        name=f"fk_{_ACCEPTED}_{column}",
    )


def upgrade() -> None:
    _record(
        _VERSIONS,
        sa.Column("page", sa.String(60), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column(
            "asks_acceptance", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
    )
    _record(
        _ACCEPTED,
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("read_at", sa.String(80), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="waiting"),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reminded_at", sa.DateTime(timezone=True), nullable=True),
        _key("account_id", "customer_accounts"),
        _key("version_id", _VERSIONS),
    )
    op.create_index(
        f"ix_{_ACCEPTED}_account_id",
        _ACCEPTED,
        ["tenant_id", "account_id", "version_id"],
        unique=True,
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.drop_table(_ACCEPTED, schema=_SCHEMA)
    op.drop_table(_VERSIONS, schema=_SCHEMA)

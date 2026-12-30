"""Customers who are offline now, and who was told.

Revision ID: cu_0012_offline
Revises: cu_0011_customer_risks
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0012_offline"
down_revision = "cu_0011_customer_risks"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_OFFLINE = "customer_offline"
_TOLD = "customer_offline_messages"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _common(table: str) -> tuple[object, ...]:
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{table}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{_SCHEMA}.customer_accounts.tenant_id",
                f"{_SCHEMA}.customer_accounts.id",
            ],
            ondelete="CASCADE",
            name=f"fk_{table}_account_id",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
    )


def _guard(table: str) -> None:
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def upgrade() -> None:
    op.create_table(
        _OFFLINE,
        *_common(_OFFLINE),
        sa.Column("service_id", sa.Uuid()),
        sa.Column("service_name", sa.String(200), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("area_id", sa.Uuid()),
        sa.Column("plan_id", sa.Uuid()),
        sa.Column("plan_name", sa.String(200), nullable=False),
        sa.Column("outage", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "area_id"],
            ["public.places.tenant_id", "public.places.id"],
            ondelete="RESTRICT",
            name=f"fk_{_OFFLINE}_area_id",
        ),
        sa.UniqueConstraint("tenant_id", "service_id", name=f"uq_{_OFFLINE}_service"),
        schema=_SCHEMA,
    )
    _guard(_OFFLINE)
    op.create_table(
        _TOLD,
        *_common(_TOLD),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TOLD}_account", _TOLD, ["tenant_id", "account_id"], schema=_SCHEMA
    )
    _guard(_TOLD)


def downgrade() -> None:
    op.drop_table(_TOLD, schema=_SCHEMA)
    op.drop_table(_OFFLINE, schema=_SCHEMA)
